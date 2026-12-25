"""Finding the study behind a page, following papers, shared data, certainty and plain questions."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.agents import origins, researcher, tools
from src.agents.capacity import simple, source_limit
from src.agents.certainty import Grade, judge_certainty, level_of
from src.agents.origins import (
    independent,
    leads,
    prefer_originals,
    relate,
    same_study,
    trace_originals,
)
from src.agents.planner import planner_node
from src.agents.state import default_state
from src.agents.verifier import corroborate, plan_follow_ups
from src.agents.writer import ledger_view


def reply(value):
    return SimpleNamespace(content=json.dumps(value), response_metadata={})


def model(*values):
    return SimpleNamespace(ainvoke=AsyncMock(side_effect=[reply(value) for value in values]))


STUDY = dict(
    title="Calcium, vitamin D, or combined supplementation to prevent fractures and falls",
    snippet="We pooled 69 trials with 153 902 participants.",
    url="https://pubmed.ncbi.nlm.nih.gov/1/",
    doi="10.1136/bmj-1",
    authors=["Olivier Massé"],
    journal="BMJ",
    published_date="2026",
    source_type="pubmed",
)


def page(**changes):
    return dict(
        source_id="S-01",
        source_type="web",
        title="Calcium and vitamin D supplements offer little against fractures and falls",
        passage="A BMJ study of 153,902 adults found that supplementation, combined or not, did not prevent falls.",
        url="https://news.example/a",
        published_date="2026-06-17",
        **changes,
    )


def test_a_page_and_its_study_must_share_more_than_a_topic():
    assert same_study(page(), STUDY)
    other = {**STUDY, "snippet": "We pooled 31 trials with 57 867 participants.", "doi": "10.1/x"}
    assert not same_study(page(), other)
    named = page() | {"passage": page()["passage"].replace("153,902", "many") + " Lead: Massé."}
    assert same_study(named, other), "the author and the journal are both named"
    assert not same_study(named, {**other, "published_date": "2027"}), "a page cannot retell it yet"
    assert same_study(page(stated_doi="10.1/X"), {**other, "title": "Something else"})


@pytest.mark.asyncio
async def test_the_study_behind_a_page_is_found_once_and_linked(monkeypatch):
    news = [page(), page() | {"source_id": "S-02", "url": "https://news.example/b"}]
    stray = {**STUDY, "doi": "10.1/y", "url": "u", "snippet": "A protocol.", "authors": []}
    search = AsyncMock(return_value=[stray, STUDY])
    monkeypatch.setattr(origins, "crossref_search", search)
    monkeypatch.setattr(origins, "pubmed_search", AsyncMock(return_value=[]))
    asked = dict(
        studies=[
            dict(
                page=n,
                title="Calcium and vitamin D supplementation to prevent fractures and falls",
                only_subject=True,
            )
            for n in (1, 2, 9)
        ]
    )
    with patch("src.agents.origins.create_llm", return_value=model(asked)):
        found = await trace_originals(default_state("q", "j"), news, news)
    assert [study["doi"] for study in found] == ["10.1136/bmj-1"]
    assert {row["original"] for row in news} == {STUDY["url"]}
    asked["studies"] = [asked["studies"][0] | {"only_subject": False}]
    guide = [page()]
    with patch("src.agents.origins.create_llm", return_value=model(asked)):
        assert await trace_originals(default_state("q", "j"), guide, guide)
    assert "original" not in guide[0], "guidance that names a study does not retell it"
    asked["studies"][0]["only_subject"] = True
    held = {**STUDY, "source_id": "S-03"}
    news = [page()]
    with patch("src.agents.origins.create_llm", return_value=model(asked)):
        assert await trace_originals(default_state("q", "j"), news, [*news, held]) == []
    assert news[0]["original"] == "S-03", "a study already in hand is not added again"
    earlier = page(reports="Supplements")
    assert await trace_originals(default_state("q", "j"), [], [earlier, held]) == []
    assert earlier["original"] == "S-03", "a study found in a later round is linked too"


@pytest.mark.asyncio
async def test_a_run_adds_the_original_and_drops_what_was_retracted(monkeypatch):
    rows = [
        page() | {"snippet": page()["passage"]},
        dict(title="Withdrawn vitamin trial", snippet="Falls fell.", url="r", doi="10.1/bad"),
    ]
    monkeypatch.setattr(researcher, "tavily_search", AsyncMock(return_value=rows))
    monkeypatch.setattr(origins, "crossref_search", AsyncMock(return_value=[dict(STUDY)]))
    monkeypatch.setattr(origins, "pubmed_search", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        origins, "crossref_notices", AsyncMock(return_value={"10.1/bad": {"retracted": True}})
    )
    monkeypatch.setattr(researcher, "open_full_texts", AsyncMock(return_value={}))
    plan = {"vectors": [dict(lane="primary", search_query="vitamin falls", target_engine="web")]}
    state = default_state("q", "j", depth="quick", plan=plan)
    asked = dict(
        studies=[
            dict(
                page=1,
                title="Calcium and vitamin D supplementation to prevent fractures and falls",
                only_subject=True,
            )
        ]
    )
    with (
        patch("src.agents.researcher.create_llm", return_value=model({"keep": [1, 2]})),
        patch("src.agents.origins.create_llm", return_value=model(asked)),
    ):
        result = await researcher.researcher_node(state)
    news, study = result["sources"]
    assert news["original"] == study["source_id"] == "S-02" and study["traced"]
    assert news["shares"] == [{"source_id": "S-02", "how": "retells"}]
    log = result["step_logs"][-1]
    assert log["retracted"][0]["title"] == "Withdrawn vitamin trial"
    assert "original studies" in log["detail"] and "retracted" in log["detail"]


@pytest.mark.asyncio
async def test_works_cited_by_several_papers_and_later_work_come_first(monkeypatch):
    def cites(*names):
        return [dict(doi=f"10.1/{name}", title=title) for name, title in names]

    seeds = [
        dict(doi="10.1/A", cites=cites(("both", "Landmark"), ("off", "Statistics handbook"))),
        dict(doi="10.1/b", cites=cites(("both", ""), ("on", "Vitamin D and falls"))),
    ]
    asked = []

    async def by_doi(dois):
        asked.extend(dois)
        merged = dict(doi="10.1/another", title="another", snippet="Text.")
        return [dict(doi=doi, title=doi, snippet="Text.") for doi in dois] + [merged]

    later = dict(doi="10.1/new", title="new", snippet="Text.")
    monkeypatch.setattr(origins, "works_by_doi", by_doi)
    monkeypatch.setattr(origins, "works_citing", AsyncMock(return_value=[later]))
    found = await leads(seeds, {"vitamin", "fall"}, "vitamin falls")
    assert [work["doi"] for work in found] == [
        "10.1/new",
        "10.1/both",
        "10.1/on",
        "10.1/another",
    ], "an index may answer with the DOI of a merged record"
    assert "10.1/off" not in asked


@pytest.mark.asyncio
async def test_a_failed_extra_search_is_named_and_the_run_goes_on(monkeypatch):
    rows = [paper_row(n) for n in range(12)]
    monkeypatch.setattr(researcher, "crossref_search", AsyncMock(return_value=rows))
    monkeypatch.setattr(researcher, "leads", AsyncMock(side_effect=KeyError("x")))
    monkeypatch.setattr(researcher, "open_full_texts", AsyncMock(return_value={}))
    monkeypatch.setattr(origins, "crossref_notices", AsyncMock(return_value={}))
    plan = {"vectors": [dict(lane="primary", search_query="falls", target_engine="crossref")]}
    kept = {"keep": [1, 2], "left": {"off_topic": [3]}}
    with patch("src.agents.researcher.create_llm", return_value=model(kept)):
        result = await researcher.researcher_node(default_state("q", "j", plan=plan))
    log = result["step_logs"][-1]
    assert len(result["sources"]) == 2 and "Reference lists could not be searched" in log["detail"]
    assert log["left_out"][0]["why"] == "off_topic" and len(log["left_out"]) == 10


def paper_row(n):
    return dict(title=f"Falls paper {n}", snippet="Falls fell.", url=f"u{n}", doi=f"10.1/{n}")


def test_papers_on_the_same_data_count_once():
    shared = [dict(doi=f"10.1/{n}", title="") for n in range(8)]
    sources = [
        dict(source_id="S-01", title="Falls: a meta-analysis", cites=shared),
        dict(source_id="S-02", title="Vitamin D: systematic review", cites=shared[:6]),
        dict(source_id="S-03", title="A trial", doi="10.1/1", passage="NCT01234567"),
        dict(source_id="S-04", title="Its follow-up of adults", passage="See NCT01234567."),
        dict(source_id="S-05", title="Another cohort", doi="10.9/z"),
    ]
    relate(sources)
    assert {row["how"] for row in sources[0]["shares"]} == {"overlap", "pools"}
    assert sources[2]["shares"][-1] == {"source_id": "S-04", "how": "trial"}
    assert independent({"S-01", "S-02"}, sources) == 1
    assert independent({"S-01", "S-02", "S-03", "S-04", "S-05"}, sources) == 3
    assert independent({"S-05", "S-09"}, sources) == 2


def test_shared_people_and_vague_pages_are_noticed_and_only_lower_the_count():
    def paper(n, title, snippet="", **more):
        return dict(source_id=n, title=title, snippet=snippet, source_type="pubmed", **more)

    def linked(*rows):
        relate(list(rows))
        return [row["how"] for row in rows[0]["shares"]], independent(
            {row["source_id"] for row in rows}, list(rows)
        )

    heart = "Results from the Framingham Heart Study."
    assert linked(paper("A", "Salt and stroke", heart), paper("B", "Sleep and falls", heart)) == (
        ["cohort"],
        1,
    )
    plain = "This Cohort Study and the Global Burden of Disease Study differ."
    assert linked(paper("A", "Salt", plain), paper("B", "Sleep", plain)) == ([], 2)
    count, ana = "We followed 12,734 adults.", {"authors": ["Ana Li"]}
    assert linked(paper("A", "Salt", count, **ana), paper("B", "Sleep", count, **ana))[1] == 1
    assert linked(paper("A", "Salt", count, **ana), paper("B", "Sleep", count))[1] == 2

    def told(n, study, **more):
        return dict(source_id=n, title="News", source_type="web", passage="", reports=study, **more)

    study = paper("S", "Calcium, vitamin D and fractures and falls: a meta-analysis")
    vague = "Meta-analysis of calcium, vitamin D and risk of fractures and falls in adults"
    assert linked(told("A", vague), study) == (["likely"], 1)
    assert linked(told("A", "A trial of calcium, vitamin D, fractures and falls"), study)[1] == 2
    assert linked(told("A", vague), told("B", vague)) == (["likely_sibling"], 1)
    both = {"original": "S"}
    assert linked(told("A", "x", **both), told("B", "y", **both)) == (["sibling"], 1)


def test_a_retelling_is_not_quoted_beside_its_study():
    sources = [dict(source_id="S-01", original="S-02"), dict(source_id="S-02")]

    def entry(name, stance="supports"):
        return dict(source_id=name, stance=stance)

    ledger = [
        dict(evidence=[entry("S-01"), entry("S-02")]),
        dict(evidence=[entry("S-01")]),
        dict(evidence=[entry("S-01"), entry("S-02", "weakens")]),
    ]
    prefer_originals(ledger, sources)
    assert [len(claim["evidence"]) for claim in ledger] == [1, 1, 2]


def test_code_turns_concerns_into_a_level():
    trial = dict(source_id="S-01", title="Trial", read="full text")
    review = dict(source_id="S-02", title="A meta-analysis", read="full text", details=["d"])

    def level(design, *concerns, status="supported", count=2, source=review):
        rows = [dict(domain=d, weight=w, why=y) for d, w, y in concerns]
        claim = dict(
            status=status,
            independent=count,
            evidence=[dict(source_id=source["source_id"], stance="supports")],
        )
        grade = Grade(claim="C-01", design=design, concerns=rows)
        return level_of(grade, claim, [trial, review])["level"]

    assert level("randomized") == "high"
    assert level("randomised", ("Imprecision", "serious", "Wide interval")) == "moderate"
    assert level("randomised", ("risk_of_bias", "Very serious", "Open label")) == "low"
    assert level("randomised", ("imprecision", "serious", "")) == "high", "no reason, no concern"
    assert level("randomised", ("vibes", "serious", "x")) == "high"
    assert level("randomised", status="contested") == "moderate"
    assert level("randomised", count=1, source=trial) == "moderate"
    assert level("randomised", count=1) == "high", "a review pools many studies"
    assert level("randomised", source={**review, "source_id": "S-09"}) == "moderate"
    unknown = {**review, "details": []}
    review["details"] = []
    assert level("randomised", source=unknown) == "moderate", "no concern named is not no concern"
    review["details"] = ["d"]
    assert level("observational") == "low"
    assert level("observational", ("large effect", "serious", "Risk tripled")) == "moderate"
    assert level("opinion", ("indirectness", "very serious", "Mice")) == "very low"
    assert level("record") == ""

    passage = "Vitamin D probably lowers falls (low-certainty evidence)."
    claim = dict(
        status="supported",
        independent=1,
        evidence=[dict(source_id="S-02", stance="supports", passage=passage)],
    )
    rated = Grade(claim="C-01", design="randomised", rated="low-certainty evidence")
    assert level_of(rated, claim, [review])["level"] == "low"
    invented = Grade(claim="C-01", design="randomised", rated="very low certainty")
    assert level_of(invented, claim, [review])["level"] == "high", "only the authors' words count"


@pytest.mark.asyncio
async def test_certainty_reaches_the_writer_and_a_failure_is_reported():
    source = dict(source_id="S-01", title="Trial", read="full text", details=["d"])
    entry = dict(source_id="S-01", stance="supports", passage="Falls fell.")
    ledger = [
        dict(
            claim_id="C-01", claim="It helps.", status="supported", independent=1, evidence=[entry]
        ),
        dict(claim_id="C-02", claim="It harms.", status="unverified", independent=0, evidence=[]),
    ]
    answer = dict(
        grades=[dict(claim="C-01", design="randomised"), dict(claim="C-9", design="record")]
    )
    with patch("src.agents.certainty.create_llm", return_value=model(answer)):
        assert await judge_certainty(default_state("q", "j"), ledger, [source])
    first, second = ledger_view(ledger, {"S-01": 1}, 100)
    assert first["certainty"] == "moderate" and first["independent_sources"] == 1
    assert first["why_not_higher"] == ["It rests on a single study."]
    assert "certainty" not in second
    with patch("src.agents.certainty.create_llm", side_effect=RuntimeError):
        assert not await judge_certainty(default_state("q", "j"), ledger, [source])
    assert "certainty" not in ledger[0]


@pytest.mark.asyncio
async def test_claims_on_one_source_are_searched_for_again():
    claim = dict(
        claim_id="C-01",
        claim="It helps.",
        question=1,
        status="supported",
        evidence=[dict(source_id="S-01", stance="supports")],
    )
    checks = [
        dict(claim="C-01", search_query="vitamin falls trial", target_engine="pubmed"),
        dict(claim="C-07", search_query="made up"),
    ]
    state = default_state("q", "j")
    with patch("src.agents.verifier.create_llm", return_value=model(dict(checks=checks))):
        found = await corroborate(state, [claim], [dict(source_id="S-01", title="T")])
    (search,) = plan_follow_ups(state, ["Does it help?"], set(), found, {1})
    assert (search["search_query"], search["target_engine"]) == ("vitamin falls trial", "pubmed")
    with patch("src.agents.verifier.create_llm", side_effect=RuntimeError):
        assert await corroborate(state, [claim], []) == []


@pytest.mark.asyncio
async def test_a_question_of_fact_gets_a_small_plan_and_deep_research_does_not():
    vectors = [
        dict(lane=lane, title=str(n), search_query=f"tax rate {n}", target_engine="web")
        for n, lane in enumerate(("primary", "primary", "independent", "counter", "counter"))
    ]
    contract = dict(question="Rate?", as_of="2026-01-01", kind="Fact", must_resolve=["a", "b", "c"])
    answer = dict(contract=contract, vectors=vectors)
    for depth, searches, questions in (("standard", 3, 2), ("deep", 5, 3)):
        state = default_state("What is the tax rate?", "j", depth=depth)
        with patch("src.agents.planner.create_llm", return_value=model(answer)):
            result = await planner_node(state)
        assert len(result["plan"]) == searches
        assert len(result["contract"]["must_resolve"]) == questions
        assert simple({**state, **result}) is (depth == "standard")
    assert source_limit({"contract": {"kind": "fact"}, "documents": ["d"]}) == 7
    assert source_limit({"sources": [{"traced": True}]}) == 21


@pytest.mark.asyncio
async def test_no_index_offers_retracted_work(monkeypatch):
    record = "<PubmedArticle><PMID>7</PMID><ArticleTitle>A</ArticleTitle>{}</PubmedArticle>"
    kind = '<PublicationType UI="D016441">Retracted Publication</PublicationType>'
    assert tools._parse_pubmed(record.format(kind)) == []
    assert len(tools._parse_pubmed(record.format(""))) == 1
    entry = "<entry><title>T</title><summary>S</summary><arxiv:comment>{}</arxiv:comment></entry>"
    assert tools._parse_arxiv_atom(entry.format("This paper has been withdrawn")) == []
    assert len(tools._parse_arxiv_atom(entry.format("12 pages"))) == 1

    items = [
        dict(DOI="10.1000/A", title=["Fine"], reference=[dict(DOI="10.1000/C"), dict(year="1")]),
        dict(DOI="10.1000/b", title=["Bad"], **{"updated-by": [dict(type="retraction")]}),
        dict(DOI="10.1000/c", title=["RETRACTED: Worse"]),
        dict(DOI="10.1000/d", title=["Fixed"], **{"updated-by": [dict(type="correction")]}),
    ]

    async def get(_client, _url, **_options):
        return httpx.Response(200, json={"message": {"items": items}})

    monkeypatch.setattr(tools, "_get", get)
    notices = await tools.crossref_notices(["10.1000/A", "not a doi"])
    assert [notices[f"10.1000/{n}"]["retracted"] for n in "abcd"] == [False, True, True, False]
    assert notices["10.1000/a"]["cites"] == [{"doi": "10.1000/c", "title": ""}]
    assert [row["title"] for row in await tools.crossref_search("q")] == ["Fine", "Fixed"]


@pytest.mark.asyncio
async def test_europe_pmc_answers_when_openalex_does_not(monkeypatch):
    urls = []

    async def get(_client, url, **options):
        urls.append(url)
        if "openalex" in url:
            raise tools.SearchUnavailable("busy")
        row = dict(
            title="T.", abstractText="<h4>Aim</h4>Text", pmid="5", doi="10.1/a", pubYear="2020"
        )
        return httpx.Response(200, json={"resultList": {"result": [row]}})

    monkeypatch.setattr(tools, "_get", get)
    (work,) = await tools.works_by_doi(["10.1000/a"])
    assert work["snippet"] == "Aim: Text" and work["pmid"] == "5"
    assert await tools.works_citing([work], "falls") == [work]
    assert len(urls) == 3


@pytest.mark.parametrize(
    "text,doi",
    [
        (
            "https://www.bmj.com/content/10.1136/bmj-2025-088050.full",
            "10.1136/bmj-2025-088050",
        ),
        ("See https://doi.org/10.1000/xyz123.", "10.1000/xyz123"),
        ("https://x.org/doi/pdf/10.1000/a.b/full", "10.1000/a.b"),
        ("no identifier", ""),
    ],
)
def test_a_doi_is_read_from_an_address_or_a_text(text, doi):
    assert tools.doi_in(text) == doi

"""The agentic loop: read passages faithfully, search again for gaps, repair drafts."""

import json
from contextlib import ExitStack
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.agents.audit import second_reading, whole_sentence
from src.agents.calls import ResearchError, ask, retry_delay
from src.agents.evidence import coverage, locate
from src.agents.reading import excerpt, page_text, terms
from src.agents.references import cited_numbers, format_reference, normalise_citations
from src.agents.state import default_state
from src.agents.supervisor import build_supervisor_graph
from src.agents.tools import _abstract_from_index, _arxiv_query, _parse_pubmed
from src.agents.verifier import merge
from src.agents.writer import ASIDE, ledger_view, opening_problem, without_codes
from src.services.bibliography import to_bibtex
from src.services.report_service import ReportService


def reply(value):
    text = value if isinstance(value, str) else json.dumps(value)
    return SimpleNamespace(content=text, response_metadata={})


def test_quote_keeps_source_wording_and_rejects_rewording():
    source = {"passage": "Risk fell by 12 – 15% in the “green” group.", "excerpts": ["Later text."]}
    assert locate('risk fell by 12 - 15% in the "green" group', source) == (
        "Risk fell by 12 – 15% in the “green” group"
    )
    assert locate("Later text.", source) == "Later text."
    assert locate("Risk fell sharply in the green group", source) == ""


def test_excerpt_is_contiguous_source_text():
    text = "Filler sentence about nothing at all. " * 40 + "Sleep improved by 20 minutes. " * 2
    found = excerpt(text, terms("sleep improvement minutes"), 200)
    assert "Sleep improved" in found and found in " ".join(text.split())


def test_page_text_drops_navigation_and_reference_lists():
    body = "The trial enrolled four hundred adults and followed each of them for two full years."
    page = f"<nav>Menu</nav><main><p>{body}</p><ol class='references'><li>{body} CrossRef</li></ol></main>"
    assert page_text(page) == body


def test_citation_markers_become_plain_numbers():
    assert (
        normalise_citations("A 【3†L1-L2】, b [1, 4], c [2–4].") == "A [3], b [1][4], c [2][3][4]."
    )
    assert cited_numbers("x [2][5] and [text](https://e.org) [1](https://e.org)") == {2, 5}


@pytest.mark.parametrize(
    "style,expected",
    [
        ("ieee", "J. A. Doe and L. Roe, “Green cities,” *Nature*, 2024. https://doi.org/10.1/x"),
        ("apa", "Doe, J. A. & Roe, L. (2024). Green cities. *Nature*. https://doi.org/10.1/x"),
        ("nature", "Doe, J. A. & Roe, L. Green cities. *Nature* (2024). https://doi.org/10.1/x"),
        (
            "harvard",
            "Doe, J. A. and Roe, L. (2024) ‘Green cities’, *Nature*. Available at: https://doi.org/10.1/x (Accessed: 2026-01-02).",
        ),
    ],
)
def test_reference_styles_differ(style, expected):
    source = dict(
        title="Green cities.",
        authors=["Jane Ann Doe", "Lee Roe"],
        journal="Nature",
        published_date="2024-03",
        doi="10.1/x",
        accessed_at="2026-01-02",
    )
    assert format_reference(source, style) == expected


def test_bibtex_never_invents_a_year_and_keys_are_unique():
    text = to_bibtex([{"title": "Cost & benefit", "authors": ["Ana Li"]}] * 2)
    assert "2024" not in text and "Anonymous" not in text
    assert r"Cost \& benefit" in text
    assert "@misc{licost," in text and "@misc{licost2," in text


def test_pubmed_records_carry_abstract_and_own_doi():
    record = """<PubmedArticle><PMID Version="1">7</PMID><Journal><ISOAbbreviation>J Test</ISOAbbreviation>
    <PubDate><Year>2021</Year></PubDate></Journal><ArticleTitle>A trial.</ArticleTitle>
    <Abstract><AbstractText Label="A">Risk was &lt;5%.</AbstractText></Abstract>
    <Author><LastName>Doe</LastName><ForeName>Jo</ForeName></Author>
    <ArticleId IdType="doi">10.1/own</ArticleId><ReferenceList><ArticleId IdType="doi">10.1/cited</ArticleId></ReferenceList></PubmedArticle>"""
    (paper,) = _parse_pubmed(record)
    assert paper["snippet"] == "Risk was <5%." and paper["doi"] == "10.1/own"
    assert paper["authors"] == ["Jo Doe"] and paper["read"] == "abstract"


def test_index_queries_are_well_formed():
    assert _abstract_from_index({"cells": [1], "Solar": [0], "work.": [2]}) == "Solar cells work."
    assert _arxiv_query("the effect of sparse attention") == "all:sparse AND all:attention"


def test_retry_delay_reads_provider_messages():
    assert retry_delay(Exception("Please try again in 1m2.5s.")) == 62.5
    assert retry_delay(Exception("try again in 14h24m0s")) == 14 * 3600 + 24 * 60
    assert retry_delay(Exception("boom")) is None


@pytest.mark.asyncio
async def test_small_request_limit_shrinks_the_prompt_and_daily_limit_is_explained():
    class ProviderError(Exception):
        def __init__(self, status, message):
            super().__init__(message)
            self.status_code = status

    model = AsyncMock()
    model.ainvoke.side_effect = [ProviderError(413, "Request too large"), reply("ok")]
    result = await ask(lambda **_: model, {}, "system", lambda level: f"level {level}")
    assert result.content == "ok"
    assert model.ainvoke.await_args.args[0][1].content == "level 1"

    model.ainvoke.side_effect = ProviderError(429, "Limit reached, try again in 3h0m0s")
    with pytest.raises(ResearchError, match="about 3 hours"):
        await ask(lambda **_: model, {}, "system", "prompt")
    model.ainvoke.side_effect = ProviderError(401, "bad key sk-secret")
    with pytest.raises(ResearchError) as failure:
        await ask(lambda **_: model, {}, "system", "prompt")
    assert "sk-secret" not in str(failure.value)


def test_coverage_reports_open_questions():
    ledger = [
        {"claim_id": "C-01", "question": 1, "status": "supported"},
        {"claim_id": "C-02", "question": 2, "status": "unverified"},
    ]
    assert [row["status"] for row in coverage(["a", "b"], ledger)] == ["supported", "open"]


async def run_graph(models, search, **options):
    """Run the real graph with scripted models and one scripted index."""
    calls = {stage: 0 for stage in models}
    prompts = []

    def model(stage):
        async def invoke(messages):
            answers = models[stage]
            value = answers[min(calls[stage], len(answers) - 1)]
            calls[stage] += 1
            prompts.append((stage, messages[1].content))
            return reply(value)

        return SimpleNamespace(ainvoke=invoke)

    with ExitStack() as stack:
        for stage in models:
            stack.enter_context(patch(f"src.agents.{stage}.create_llm", return_value=model(stage)))
        for engine in ("openalex", "crossref", "tavily"):
            stack.enter_context(patch(f"src.agents.researcher.{engine}_search", new=search))
        result = await build_supervisor_graph().ainvoke(
            default_state("Do parks improve sleep?", "loop", **options)
        )
    return result, calls, prompts


PLAN = {
    "contract": {
        "question": "Do parks improve sleep?",
        "as_of": "2026-01-01",
        "must_resolve": ["Sleep?", "Harm?"],
    },
    "vectors": [
        dict(lane=lane, title=lane, search_query=f"parks {lane}", target_engine="openalex")
        for lane in ("primary", "independent", "counter")
    ],
}


def paper(name, text):
    return dict(title=name, url=f"https://example.org/{name}", snippet=text, source_type="journal")


@pytest.mark.asyncio
async def test_open_sub_question_triggers_a_targeted_second_search():
    queries = []

    async def search(query, max_results):
        queries.append(query)
        if "harm" in query:
            return [paper("harm", "Pollen harmed sleep in spring.")]
        return [paper("sleep", "Sleep improved near parks.")]

    def ledger(question, source, quote, claim):
        return dict(
            evidence_ledger=[
                dict(
                    claim=claim,
                    question=question,
                    status="supported",
                    evidence=[dict(source_id=source, passage=quote, stance="supports")],
                )
            ],
            follow_ups=[dict(question=2, search_query="parks harm sleep")],
        )

    report = "# T\n\n## Answer\nSleep improved [1]. Pollen harmed it [2]. " + "Detail. " * 130
    result, calls, _ = await run_graph(
        dict(
            planner=[PLAN],
            verifier=[
                ledger(1, "S-01", "Sleep improved near parks.", "Parks help sleep."),
                ledger(2, "S-02", "Pollen harmed sleep in spring.", "Pollen harms sleep."),
            ],
            writer=[report],
            reviewer=[dict(overall_score=8, verdict="ACCEPTED")],
        ),
        search,
    )
    assert queries.count("parks harm sleep") == 1 and calls["verifier"] == 2
    assert [row["status"] for row in result["coverage"]] == ["supported", "supported"]
    assert [claim["claim_id"] for claim in result["evidence_matrix"]] == ["C-01", "C-02"]
    assert result["status"] == "done" and "## References" in result["draft"]


@pytest.mark.asyncio
async def test_bad_citation_is_repaired_and_review_returns_wording_to_the_writer():
    async def search(query, max_results):
        return [paper("sleep", "Sleep improved near parks.")]

    claim = dict(
        claim="Parks help sleep.",
        question=1,
        status="supported",
        evidence=[dict(source_id="S-01", passage="Sleep improved near parks.", stance="supports")],
    )
    good = "# T\n\n## Answer\nSleep improved [1]. " + "Detail. " * 130
    result, calls, prompts = await run_graph(
        dict(
            planner=[PLAN],
            verifier=[
                dict(evidence_ledger=[claim, {**claim, "claim": "Harm none.", "question": 2}])
            ],
            writer=[good.replace("[1]", "[9]"), good, good.replace("improved", "rose")],
            reviewer=[
                dict(overall_score=5, verdict="REVISE", needs="writing", actionable_gaps="Fix it"),
                dict(overall_score=8, verdict="ACCEPTED"),
            ],
        ),
        search,
    )
    writer_prompts = [text for stage, text in prompts if stage == "writer"]
    assert calls["writer"] == 3 and calls["reviewer"] == 2 and calls["verifier"] == 1
    assert "It cites 9" in writer_prompts[1] and "Fix this: Fix it" in writer_prompts[2]
    assert "Sleep rose [1]" in result["draft"]


@pytest.mark.asyncio
async def test_approved_plan_is_used_without_replanning():
    async def search(query, max_results):
        return [paper("sleep", "Sleep improved near parks.")]

    result, calls, _ = await run_graph(
        dict(
            planner=["must not be called"],
            verifier=[{}],
            writer=["unused"],
            reviewer=["unused"],
        ),
        search,
        plan=PLAN,
        depth="quick",
    )
    assert calls["planner"] == 0
    assert result["contract"]["must_resolve"] == ["Sleep?", "Harm?"]
    assert result["review_critique"]["verdict"] == "UNAVAILABLE"


def test_pdf_typesets_tables_and_emphasis_without_markup():
    from pypdf import PdfReader

    pdf = ReportService().markdown_to_pdf(
        "# Title\n\n## Part\n**Bold** and *soft* text [1].\n\n| A | B |\n|---|---|\n| x \\| y | 2 |\n\n- item\n\n> quoted"
    )
    text = " ".join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages)
    assert "Bold" in text and "x | y" in text and "item" in text
    assert "**" not in text and "---" not in text


@pytest.mark.asyncio
async def test_second_reading_overrules_the_stance_the_verifier_proposed():
    sources = [
        dict(source_id="S-01", title="A", snippet="Parks were linked to better sleep in elders."),
        dict(source_id="S-02", title="B", snippet="We aim to show that parks help sleep."),
        dict(source_id="S-03", title="C", snippet="Sleep was unchanged near parks."),
    ]

    def claim(number, text, *evidence):
        rows = [
            dict(source_id=f"S-{n:02d}", passage=sources[n - 1]["snippet"], stance=stance)
            for n, stance in evidence
        ]
        return dict(claim_id=f"C-{number:02d}", claim=text, status="supported", evidence=rows)

    ledger = [
        claim(1, "Parks do not help elders sleep.", (1, "supports")),
        claim(2, "Parks help sleep.", (1, "supports"), (2, "supports"), (3, "supports")),
        claim(3, "Parks help elders sleep.", (1, "weakens")),
    ]
    verdicts = ["contradicts", "states", "states", "contradicts", "states"]
    answer = dict(verdicts=[dict(pair=i, verdict=v) for i, v in enumerate(verdicts, 1)])
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=reply(answer)))
    state = default_state("q", "j")
    with patch("src.agents.audit.create_llm", return_value=model):
        result, complete = await second_reading(state, ledger, sources, "2026-01-01")
        assert complete and [c["status"] for c in result] == [
            "unverified",
            "contested",
            "supported",
        ]
        assert "argue against" in result[0]["reason"]
        assert [e["stance"] for e in result[1]["evidence"]] == ["supports", "neutral", "weakens"]
        await second_reading(state, result, sources, "2026-01-01")
        assert model.ainvoke.await_count == 1, "passages already judged are not judged again"
    with patch("src.agents.audit.create_llm", side_effect=RuntimeError):
        assert await second_reading(state, [ledger[1]], sources, "x") == ([ledger[1]], True)


@pytest.mark.asyncio
async def test_a_passage_decides_even_when_the_first_reading_called_the_claim_unverified():
    source = dict(source_id="S-01", title="A", snippet="Parks were linked to better sleep.")
    row = dict(source_id="S-01", passage=source["snippet"], stance="supports")
    ledger = [
        dict(claim_id="C-01", claim="Parks help.", status="unverified", evidence=[row]),
        dict(claim_id="C-02", claim="Old.", status="stale", evidence=[dict(row)]),
        dict(claim_id="C-03", claim="Nothing found.", status="unverified", evidence=[]),
    ]
    answer = dict(verdicts=[dict(pair=1, verdict="states")])
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=reply(answer)))
    with patch("src.agents.audit.create_llm", return_value=model):
        result, complete = await second_reading(default_state("q", "j"), ledger, [source], "x")
    assert complete and [c["status"] for c in result] == ["supported", "stale", "unverified"]


def test_what_the_sources_lack_is_not_a_claim():
    source = dict(source_id="S-01", title="A", snippet="Prices rose 3.01 percent in November.")
    row = dict(source_id="S-01", passage=source["snippet"], stance="supports")
    rows = [
        dict(claim=text, status="supported", evidence=[row])
        for text in (
            "Tidak ada data dalam sumber ini tentang sasaran.",
            "These sources do not say whether prices fell.",
            "Prices did not fall in November.",
            "This document sets the target at 3 percent.",
        )
    ]
    kept = [claim["claim"] for claim in merge([], rows, [source], "x", set())]
    assert kept == [rows[2]["claim"], rows[3]["claim"]]


def test_remarks_about_the_draft_never_reach_the_report():
    kept = "Notes of caution apply to this result [1].\nIts authors revised it.\n\nNotable gains followed."
    for aside in (
        "**Note on the revision:** The dates agree with yours\nand I have no tool to check.",
        "*Catatan revisi:* angka telah diperbaiki.",
        "Changes made: two sentences were cut.",
        "I have revised the opening.",
        "Here is the revised report:",
    ):
        assert ASIDE.sub("", f"{kept}\n{aside}\n").strip() == kept


def test_opening_answer_must_be_checkable_by_itself():
    assert opening_problem("# T\n\n## Answer\nYes.\n\n## Why\nBecause [1].")
    assert not opening_problem("# T\n\n## Answer\nYes [1].")


@pytest.mark.asyncio
async def test_an_index_that_does_not_answer_is_named_and_replaced():
    from src.agents.researcher import researcher_node
    from src.agents.tools import SearchUnavailable

    async def refuse(query, max_results):
        raise SearchUnavailable("busy")

    async def answer(query, max_results):
        return [paper(query, f"Findings on {query}.")]

    async def nothing(query, max_results):
        return []

    state = default_state("Do parks improve sleep?", "job", depth="quick", plan=PLAN)
    with (
        patch("src.agents.researcher.openalex_search", new=refuse),
        patch("src.agents.researcher.crossref_search", new=answer),
        patch("src.agents.researcher.pubmed_search", new=nothing),
    ):
        result = await researcher_node(state)
    log = result["step_logs"][-1]
    assert {s["lane"] for s in result["sources"]} == {"primary", "independent", "counter"}
    assert log["unanswered"] == {"OpenAlex": 3}
    assert "OpenAlex did not answer every search; Crossref filled in." in log["detail"]


def test_working_codes_never_reach_the_reader():
    assert (
        without_codes("Unclear. [C-03] Seen twice (C-01, S-02) [4].") == "Unclear. Seen twice [4]."
    )


def test_papers_that_only_share_method_words_are_not_on_the_subject():
    from src.agents.researcher import on_subject, subject_of

    plan = [
        dict(search_query="four day work week productivity"),
        dict(search_query="four day work week systematic review"),
        dict(search_query="four day work week criticism"),
    ]
    subject = subject_of(plan)
    assert subject == {"four", "day", "work", "week"}
    assert on_subject(dict(title="The 4-Day Work Week and Productivity"), subject)
    assert not on_subject(dict(title="Probiotics for colic: a systematic review"), subject)
    assert on_subject(dict(title="Anything"), subject_of(plan[:1]))


def test_figures_of_an_unconfirmed_claim_never_reach_the_writer():
    entry = dict(source_id="S-01", passage="A was 1.69 kg below B.", stance="neutral")
    ledger = [
        dict(claim="A loses 1.69 kg more than C.", status="unverified", evidence=[entry]),
        dict(claim="A is easier to keep to.", status="unverified", evidence=[]),
        dict(claim="A loses 1.3 kg more.", status="supported", evidence=[]),
    ]
    view = ledger_view(ledger, {"S-01": 1}, 400)
    assert [row["claim"] for row in view] == [None, ledger[1]["claim"], ledger[2]["claim"]]
    assert "1.69" not in json.dumps(view)


def test_a_cut_passage_is_judged_with_the_sentence_it_came_from():
    text = "Diets were compared. Against daily restriction, fasting cut weight (1.3 kg). More work is due."
    source = {"passage": text}
    assert whole_sentence("fasting cut weight", source) == (
        "Against daily restriction, fasting cut weight (1.3 kg)."
    )
    assert whole_sentence("More work is due.", source) == ""
    assert whole_sentence("not there", source) == whole_sentence("x", None) == ""


def test_source_codes_in_running_text_become_citations():
    text = without_codes(
        "Pada studi S‑04, skor naik (S-01; C-02). Lihat C-03.", {"S-01": 1, "S-04": 4}
    )
    assert text == "Pada studi [4], skor naik [1]. Lihat."

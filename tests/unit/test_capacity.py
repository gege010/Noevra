"""Each model gets the reading and the brief it can carry, under the same rules of evidence."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.agents.capacity import SMALL, WIDE, capacity, effort, time_for_more, time_limit
from src.agents.evidence import locate
from src.agents.proofread import Headings, proofread
from src.agents.reading import portions, terms
from src.agents.researcher import choose
from src.agents.state import default_state
from src.agents.subscription import SubscriptionChatModel
from src.agents.verifier import in_batches, keep_details, source_view, thin_questions
from src.agents.writer import compose, left_out
from tests.unit.test_research_loop import PLAN, paper, reply, run_graph


def test_metered_connections_keep_the_compact_profile():
    for provider in ("groq", "ollama", "custom"):
        assert capacity({"provider": provider, "model": "any"}) is SMALL
    assert capacity({"provider": "openrouter", "model": "a/b:free"}) is SMALL
    for provider in ("claude_code", "codex", "openai", "openrouter"):
        assert capacity({"provider": provider, "model": "a/b"}) is WIDE


def test_writing_and_deep_research_get_more_thought_and_it_reaches_the_program():
    assert effort({"depth": "quick"}) == "medium" and effort({"depth": "deep"}) == "high"
    assert effort({"depth": "quick"}, demanding=True) == "high"
    for provider in ("codex", "claude_code"):
        model = SubscriptionChatModel(provider=provider, model="m", effort="high")
        assert any("high" in part for part in model.command(["program"], "system"))


def test_a_long_run_stops_opening_new_rounds():
    assert time_for_more({}, 0.5)
    with patch("src.agents.capacity.time.monotonic", return_value=100.0):
        assert time_for_more({"started_at": 60.0, "time_limit": 100}, 0.5)
        assert not time_for_more({"started_at": 40.0, "time_limit": 100}, 0.5)
    assert time_limit("deep", 900) == 1800 and time_limit("quick", 900) == 900


def test_a_long_paper_keeps_its_methods_and_the_results_that_matter():
    methods = "We randomised adults to two diets for a year. " * 60
    filler = "The history of the topic is long and varied. " * 400
    results = "Lean mass fell by 1.2 kg with fasting and 1.8 kg with restriction. "
    text = methods + filler + results + filler
    found = portions(text, terms("lean mass fasting restriction"), 9000)
    assert sum(map(len, found)) <= 9000
    assert found[0].startswith("We randomised adults") and any("1.8 kg" in row for row in found)
    assert all(row in " ".join(text.split()) for row in found), "stretches stay word for word"
    assert portions("Short paper.", set(), 9000) == ["Short paper."]


def test_wide_models_see_whole_papers_in_batches_they_can_read():
    source = dict(source_id="S-01", passage="Abstract.", excerpts=["Lean mass fell. " * 700])
    wide, small = (
        sum(map(len, source_view(source, set(), room, 0)["text"])) for room in (WIDE, SMALL)
    )
    assert wide > 11000 and 1500 < small < 3600
    papers = [dict(source_id=str(n), excerpts=["x" * 24000]) for n in range(7)]
    assert [len(batch) for batch in in_batches(papers, WIDE)] == [3, 3, 1]
    assert [len(batch) for batch in in_batches(papers, SMALL)] == [1] * 7


def test_study_details_are_kept_only_in_the_words_of_the_study():
    source = dict(source_id="S-01", passage="We randomised 54 adults for 24 weeks.")
    said, invented = "We randomised 54 adults for 24 weeks.", "The trial was double blind."
    keep_details([source], [dict(source_id="S-01", passages=[said, invented, said]), "noise"], 6)
    assert len(source["details"]) == 1 and locate(source["details"][0], source)


def test_one_source_is_a_thin_answer():
    def claim(name, *ids):
        return dict(claim_id=name, evidence=[dict(source_id=i, stance="supports") for i in ids])

    covered = [dict(claim_ids=["C-01"]), dict(claim_ids=["C-02"]), dict(claim_ids=[])]
    assert thin_questions(covered, [claim("C-01", "S-01"), claim("C-02", "S-01", "S-02")], []) == {
        1
    }


@pytest.mark.asyncio
async def test_a_capable_model_chooses_what_to_read_and_a_failure_keeps_the_ranking():
    found = [({}, paper(str(n), "Text.")) for n in range(1, 6)]
    state = default_state("q", "j", provider="codex", model="m")
    model = SimpleNamespace(
        ainvoke=AsyncMock(
            return_value=reply(
                {"keep": [4, 99, 2, 4], "left": {"weaker": [1, "x"], "rude": [3], "repeats": 5}}
            )
        )
    )
    left = []
    with patch("src.agents.researcher.create_llm", return_value=model):
        assert [row["title"] for _, row in await choose(state, found, 3, left=left)] == ["4", "2"]
    # Only known reasons are shown, and a paper without one says so by staying empty.
    assert [(row["title"], row["why"]) for row in left] == [("1", "weaker"), ("3", ""), ("5", "")]
    with patch("src.agents.researcher.create_llm", side_effect=RuntimeError):
        assert await choose(state, found, 3) == found[:3]


@pytest.mark.asyncio
async def test_a_wide_run_writes_from_study_details_and_revises_its_own_draft():
    text = "Sleep improved near parks. We followed 90 adults for a year."

    async def search(query, max_results):
        return [paper("sleep", text)]

    claim = dict(
        claim="Parks help sleep.",
        question=1,
        status="supported",
        evidence=[dict(source_id="S-01", passage="Sleep improved near parks.", stance="supports")],
    )
    details = [dict(source_id="S-01", passages=["We followed 90 adults for a year."])]
    draft = "# T\n\n## Answer\nSleep improved [1]. " + "Detail. " * 130
    result, calls, prompts = await run_graph(
        dict(
            planner=[PLAN],
            researcher=[{"keep": [1]}],
            verifier=[dict(evidence_ledger=[claim], study_details=details)],
            writer=[draft, draft.replace("improved", "rose")],
            reviewer=[
                dict(overall_score=5, verdict="REVISE", weaknesses=["Too sure."], needs="evidence"),
                dict(overall_score=8, verdict="ACCEPTED"),
            ],
        ),
        search,
        provider="claude_code",
        model="sonnet",
        depth="quick",
    )
    first, second = [text for stage, text in prompts if stage == "writer"]
    assert "We followed 90 adults for a year." in first and "How strong the evidence is" in first
    assert "Too sure." in second and "Earlier draft:\n# T" in second
    assert "## References" not in second, "the reference list is not the model's to edit"
    assert calls["researcher"] == 1 and "Sleep rose [1]" in result["draft"]


@pytest.mark.asyncio
async def test_a_sentence_that_points_at_removed_text_goes_with_it():
    draft = "# T?\n\n## Answer\nSleep improved near parks [1]. Mice slept for two days [1]. This was seen in every group [1]."
    verdicts = [
        dict(n=1, verdict="stated"),
        dict(n=2, verdict="absent"),
        dict(n=3, verdict="stated"),
    ]
    model = SimpleNamespace(
        ainvoke=AsyncMock(
            return_value=SimpleNamespace(
                content=json.dumps({"readings": verdicts}), response_metadata={}
            )
        )
    )
    sources = [dict(source_id="S-01", title="Trial", passage="Sleep improved near parks.")]
    with patch("src.agents.proofread.create_llm", return_value=model):
        text, _ = await proofread(
            {"query": "q"}, draft, sources, [], Headings("Answer", "Disagree", "Open")
        )
    assert text.endswith("Sleep improved near parks [1].")


def test_a_finding_nobody_cites_is_named_to_the_reviewer():
    ledger = [
        dict(claim="Muscle fell after a year.", passages=[dict(source=7)]),
        dict(claim="Short trials agree.", passages=[dict(source=1), dict(source=2)]),
        dict(claim="Unsettled.", passages=[]),
    ]
    assert left_out(ledger, {2}) == ["Muscle fell after a year."]


@pytest.mark.asyncio
async def test_markers_stand_once_and_inside_the_full_stop():
    text = "# T\n\nIt fell. [1] [1][2] [ ] It rose [3] [3]. See 1.5 kg [2]."
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=reply(text)))
    with patch("src.agents.writer.create_llm", return_value=model):
        draft = await compose(default_state("q", "j"), "prompt", {})
    assert draft == "# T\n\nIt fell [1][2]. It rose [3]. See 1.5 kg [2]."


@pytest.mark.asyncio
async def test_a_section_the_writer_left_empty_says_so():
    draft = "# T?\n\n## Answer\nSleep improved near parks [1].\n\n## Was anyone harmed?\n\n## Open\n- Nights."
    answer = reply({"readings": [dict(n=1, verdict="stated")]})
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=answer))
    sources = [dict(source_id="S-01", title="Trial", passage="Sleep improved near parks.")]
    state = {"query": "q", "contract": {"must_resolve": ["Harm?"]}}
    with patch("src.agents.proofread.create_llm", return_value=model):
        text, _ = await proofread(state, draft, sources, [], Headings("Answer", "Disagree", "Open"))
    assert "## Was anyone harmed?\nThe evidence found does not settle this." in text

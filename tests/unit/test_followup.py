"""Questions to a finished report are answered from its sources or not at all."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.agents.followup import answer_question
from src.agents.state import default_state
from src.agents.verifier import line_up, merge
from tests.unit.test_research_loop import reply

SOURCES = [
    dict(source_id="S-01", title="Parks and sleep", passage="Sleep rose by 21 minutes in elders."),
    dict(source_id="S-02", title="Pollen", passage="Pollen harmed sleep in spring."),
]


async def ask(answer, verdicts, question="How much did sleep rise in elders?", asked=()):
    prompts = []

    def model(value):
        async def invoke(messages):
            prompts.append(messages[1].content)
            return reply(value)

        return SimpleNamespace(ainvoke=invoke)

    proof = dict(readings=[dict(n=n, verdict=v) for n, v in enumerate(verdicts, 1)])
    with (
        patch("src.agents.followup.create_llm", return_value=model(answer)),
        patch("src.agents.proofread.create_llm", return_value=model(proof)),
        patch("src.agents.followup.read_sources", new=AsyncMock(return_value=0)),
    ):
        result = await answer_question(
            default_state("Do parks improve sleep?", "job"),
            question,
            "# T\n\n## Answer\nSleep rose [1].\n\n## References\n[1] Parks",
            SOURCES,
            [],
            list(asked),
        )
    return result, prompts


@pytest.mark.asyncio
async def test_an_answer_keeps_only_what_its_sources_state():
    text = "Sleep rose by 21 minutes in elders [1]. It cured insomnia for good [1]."
    earlier = [dict(question="Was it a trial?", answer="Yes [1].")]
    result, prompts = await ask(
        dict(answer=text, covered=True), ["stated", "absent"], asked=earlier
    )
    assert result["answer"] == "Sleep rose by 21 minutes in elders [1]."
    assert result["covered"] and result["checked"] and len(result["changes"]) == 1
    assert "Was it a trial?" in prompts[0] and "## References" not in prompts[0]


@pytest.mark.asyncio
async def test_an_answer_without_a_real_source_is_not_an_answer():
    result, prompts = await ask(dict(answer="It rose a lot [9].", covered=True), ["stated"])
    assert result["answer"] == "" and not result["covered"] and len(prompts) == 1
    result, _ = await ask(
        dict(answer="No source here measured children.", covered=False), ["stated"]
    )
    assert "children" in result["answer"] and not result["covered"]
    result, _ = await ask(dict(answer="It cured insomnia for good [1].", covered=True), ["absent"])
    assert result["answer"] == "" and not result["covered"]


def claim(text, source):
    passage = SOURCES[source - 1]["passage"]
    return dict(
        claim=text,
        question=1,
        status="supported",
        evidence=[dict(source_id=f"S-0{source}", passage=passage, stance="supports")],
    )


@pytest.mark.asyncio
async def test_claims_from_batches_read_side_by_side_are_lined_up():
    # Both batches numbered their own first claim C-01. That does not make them one claim.
    ledger = merge([], [{**claim("Sleep rises.", 1), "claim_id": "C-01"}], SOURCES, "today", set())
    ledger = merge(
        ledger, [{**claim("Sleep falls.", 2), "claim_id": "C-01"}], SOURCES, "today", set()
    )
    assert [row["claim_id"] for row in ledger] == ["C-01", "C-02"]

    async def lined(matches):
        model = SimpleNamespace(ainvoke=AsyncMock(return_value=reply(dict(matches=matches))))
        with patch("src.agents.verifier.create_llm", return_value=model):
            rows = json.loads(json.dumps(ledger))
            return await line_up(default_state("q", "job"), rows, SOURCES, "today")

    (one,) = await lined([dict(claim="C-01", opposite=["C-02"])])
    assert one["status"] == "contested"
    assert [entry["stance"] for entry in one["evidence"]] == ["supports", "weakens"]
    (one,) = await lined([dict(claim="C-01", same=["C-02"])])
    assert one["status"] == "supported" and one["supporting_source_indices"] == [1, 2]
    assert len(await lined([dict(claim="C-09", same=["C-02", "C-07"])])) == 2

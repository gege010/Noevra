"""Reviewer: check the draft against the ledger and send it back to the right place."""

from __future__ import annotations

import json

import structlog

from src.agents.calls import ask_json
from src.agents.capacity import capacity, simple, source_limit, time_for_more
from src.agents.contracts import ReviewOutput
from src.agents.evidence import UNTRUSTED_DATA
from src.agents.llm_factory import create_llm
from src.agents.references import cited_numbers
from src.agents.writer import without_references
from src.agents.state import AgentState
from src.agents.writer import ledger_view, left_out, studies_view
from src.config import get_settings

logger = structlog.get_logger()

MINIMUM_WORDS = 120

REVIEWER_SYSTEM = """You review a research report before its reader relies on it. You did not write it.

Check, in this order:
1. Support: does each cited source's passage say what the sentence says? Look for overstated size, for wording surer than the ledger's "certainty", and for a place or population that is not that source's.
   Judge by the passage, never by the title or year alone: a title rarely says everything a source reports.
2. Answer: does the opening answer the question that was asked, and does its confidence match the ledger?
3. Disagreement: are contested claims shown with both sides?
4. Gaps: does it admit what the evidence does not settle?

Accept with a score of 7.5 or more when a careful reader would not be misled.
Otherwise ask for a revision and name the exact sentence and what is wrong with it."""


REVIEWER_WIDE = """
5. Reasoning: does the draft weigh the studies by design, size and directness, and explain why results differ, or does it only list them? Is a finding that matters most to the question missing or buried although the ledger has it?
6. Prose: name any passage a senior editor would send back: a paragraph that reports papers one by one, a hedge repeated, a sentence that says nothing, a number without its comparison.

Points 5 and 6 justify a revision only when fixing them would clearly serve the reader. Put the most serious weakness first."""


async def reviewer_node(state: AgentState) -> dict:
    draft = state.get("draft", "")
    logs = state.get("step_logs", [])
    revisions = state.get("revision_count", 0)
    room = capacity(state)
    allowed_revisions = min(
        room.redrafts.get(state.get("depth", "standard"), 1) if time_for_more(state, 0.65) else 0,
        get_settings().revision_max,
        max(0, state.get("max_iterations", 3) - 1),
    )

    def finish(critique: dict, detail: str, score: float = 0.0, **changes) -> dict:
        return {
            "review_score": score,
            "review_critique": critique,
            "status": "done",
            **changes,
            "step_logs": logs
            + [
                {
                    "node": "reviewer",
                    "title": "Reviewed the draft",
                    "detail": detail,
                    "critique": critique,
                }
            ],
        }

    if logs and logs[-1].get("evidence_only"):
        weakness = "There is no synthesis to review. Read the passages and judge them yourself."
        return finish({"verdict": "UNAVAILABLE", "weaknesses": [weakness]}, weakness)

    brief = simple(state)
    if len(draft.split()) < (MINIMUM_WORDS // 3 if brief else MINIMUM_WORDS):
        weakness = "The draft is too short to answer the question."
        critique = {"verdict": "REJECT", "overall_score": None, "weaknesses": [weakness]}
        if revisions < allowed_revisions:
            return finish(
                critique,
                "Sent back: " + weakness,
                status="writing",
                gap_analysis=weakness,
                revision_count=revisions + 1,
            )
        return finish(critique, weakness)

    numbers = {s.get("source_id"): i for i, s in enumerate(state.get("sources", []), 1)}

    cited = cited_numbers(draft)

    def prompt(level: int) -> str:
        ledger = ledger_view(state.get("evidence_matrix", []), numbers, room.quotes[level] * 3 // 4)
        titles = "\n".join(
            f"[{i}] {s.get('title', '')[:160]}"
            for i, s in enumerate(state.get("sources", []), 1)
            if i in cited
        )
        return f"""Question: {state["query"]}
{"It is a plain question of fact, so a short report is right. Fault it only for what is wrong, unclear or missing from the answer." if brief else ""}
Sub-questions and coverage: {json.dumps([{"question": row.get("question"), "status": row.get("status")} for row in state.get("coverage", [])], ensure_ascii=False)}

Claim ledger with the passages behind each source number:
{json.dumps(ledger, ensure_ascii=False)}

Established findings from sources the draft never cites. Most may be minor. If one changes or limits the answer, leaving it out misleads: {json.dumps(left_out(ledger, cited), ensure_ascii=False)}

Titles of the cited sources:
{titles}
{studies_view(state.get("sources", []), cited) if room.wide else ""}

Draft:
{without_references(draft)[: room.draft_text[level]]}

Return only this JSON:
{{
  "overall_score": 0.0,
  "verdict": "ACCEPTED | REVISE",
  "strengths": ["specific"],
  "weaknesses": ["the sentence and what is wrong with it"],
  "needs": "writing if rewording fixes it, evidence if a new search is needed",
  "actionable_gaps": "if REVISE: the exact correction, or the 3 to 7 English keywords to search for",
  "unverified_claims": [],
  "contested_claims": []
}}"""

    try:
        review = await ask_json(
            create_llm,
            state,
            REVIEWER_SYSTEM + (REVIEWER_WIDE if room.wide and not brief else "") + UNTRUSTED_DATA,
            prompt,
            ReviewOutput,
            max_tokens=2000,
        )
    except Exception as exc:
        logger.error("reviewer_evaluation_failed", error_type=type(exc).__name__)
        weakness = "The automated review did not complete. Check the citations yourself."
        return finish(
            {
                "verdict": "UNAVAILABLE",
                "overall_score": None,
                "strengths": [],
                "weaknesses": [weakness],
            },
            weakness,
        )

    critique, score = review.model_dump(), review.overall_score
    passed = score >= 7.5 and review.verdict == "ACCEPTED"
    logger.info("reviewer_decision", job_id=state.get("job_id"), score=score, passed=passed)
    if passed:
        return finish(critique, "Accepted. Citations match the ledger's passages.", score)
    if revisions >= allowed_revisions:
        return finish(
            critique,
            "Finished with reservations. The remaining weaknesses are listed for you.",
            score,
        )
    can_search = (
        state.get("depth") != "quick"
        and (state.get("include_academic", True) or state.get("include_web", True))
        and len(state.get("sources", [])) < source_limit(state)
        and state.get("current_iteration", 0) < state.get("max_iterations", 10)
    )
    search = review.needs == "evidence" and can_search
    return finish(
        critique,
        "Sent back to search for missing evidence."
        if search
        else "Sent back to correct the wording.",
        score,
        status="researching" if search else "writing",
        # Search needs the missing keywords; the writer needs every fault that was found.
        gap_analysis=review.actionable_gaps or "; ".join(review.weaknesses)[:600]
        if search
        else "\n".join(
            [*review.weaknesses, *([review.actionable_gaps] if review.needs == "writing" else [])]
        )[:4000],
        revision_count=revisions + 1,
    )

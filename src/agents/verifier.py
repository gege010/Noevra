"""Verifier: build the claim ledger from exact passages, then decide what is missing."""

from __future__ import annotations

from datetime import date
import json

import structlog

from src.agents.audit import second_reading
from src.agents.calls import ResearchError, ask_json
from src.agents.contracts import FollowUp, VerificationOutput
from src.agents.evidence import (
    UNTRUSTED_DATA,
    compact_claims,
    coverage,
    has_text,
    validate_claim,
)
from src.agents.llm_factory import create_llm
from src.agents.reading import excerpt, terms
from src.agents.state import AgentState

logger = structlog.get_logger()

BATCH = 7
# Rounds of searching each depth may spend before writing with what it has.
ROUNDS = {"quick": 1, "standard": 2, "deep": 3}
TEXT_LIMITS = (900, 550, 320)

VERIFIER_SYSTEM = """You check what sources actually say. You build a ledger of claims, each tied to exact passages.

Rules:
1. A claim is one narrow, testable statement that helps answer a sub-question. Keep the population, setting and size of the effect. In a comparison, name exactly the two things the passage compares, in the same direction. Never write a claim about what a paper "discusses". Never claim that evidence does not exist because these sources lack it; leave that sub-question open.
2. Copy each passage word for word from the source text, one sentence or less. A passage that is reworded or shortened with "..." is discarded.
3. Stance is about the claim: "supports" if the passage backs it, "weakens" if it contradicts it or limits when it holds, otherwise "neutral".
4. When sources disagree, write one claim and attach passages from both sides with their stances. Never average a disagreement away.
5. If a source bears on a claim already in the ledger, reuse that claim_id and add the new passage instead of writing a second claim.
6. Prefer claims that several sources bear on. Ignore sources that are off topic.
7. "unverified" means the text only hints at it. "stale" means newer evidence replaces it."""


def source_view(source: dict, wanted: set[str], limit: int) -> dict:
    texts = [excerpt(source.get("passage") or source.get("snippet", ""), wanted, limit)]
    texts += [excerpt(text, wanted, limit // 2) for text in source.get("excerpts") or []]
    return {
        "source_id": source["source_id"],
        "title": source.get("title", "")[:200],
        "year": str(source.get("published_date", ""))[:4],
        "lane": source.get("lane", "primary"),
        "text": texts,
    }


def merge(ledger: list[dict], rows: list, sources: list[dict], today: str) -> list[dict]:
    """Fold a batch into the ledger: known claims gain evidence, new ones are added."""
    by_id = {claim["claim_id"]: claim for claim in ledger}
    by_text = {claim["claim"].casefold(): claim for claim in ledger}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("claim"), str):
            continue
        text = " ".join(row["claim"].split())
        known = by_id.get(str(row.get("claim_id"))) or by_text.get(text.casefold())
        if not text and not known:
            continue
        if known:
            extra = row.get("evidence") if isinstance(row.get("evidence"), list) else []
            merged = {**known, "evidence": known["evidence"] + extra, "status": "supported"}
            merged = validate_claim(merged, sources, ledger.index(known), today)
            if merged["evidence"]:
                ledger[ledger.index(known)] = by_id[known["claim_id"]] = merged
            continue
        question = row.get("question")
        claim = validate_claim(
            {**row, "claim": text, "question": question if isinstance(question, int) else 0},
            sources,
            len(ledger),
            today,
        )
        ledger.append(claim)
        by_text[text.casefold()] = claim
    return ledger


def unread_ledger(sources: list[dict], today: str) -> list[dict]:
    """Records for a failed check: every one explicitly unverified."""
    return [
        {
            "claim_id": f"C-{index:02d}",
            "claim": source.get("title", ""),
            "status": "unverified",
            "evidence": [],
            "last_checked": today,
            "open_question": "",
            "reason": "The evidence check did not complete, so nothing here is confirmed.",
            "supporting_source_indices": [],
            "question": 0,
        }
        for index, source in enumerate(sources[:8], 1)
    ]


async def verifier_node(state: AgentState) -> dict:
    today = date.today().isoformat()
    sources = [
        {**s, "source_id": s.get("source_id") or f"S-{i:02d}"}
        for i, s in enumerate(state.get("sources", []), 1)
    ]
    if not sources:
        return {
            "evidence_matrix": [],
            "verification_report": {"status": "insufficient_sources", "supported_count": 0},
            "unverified_claims": [],
            "contested_claims": [],
            "status": "writing",
        }
    contract = state.get("contract") or {}
    questions = contract.get("must_resolve") or [state["query"]]
    wanted = terms(" ".join([state["query"], *questions]))
    ledger = [dict(claim) for claim in state.get("evidence_matrix", []) if claim.get("evidence")]
    checked = {
        source_id
        for log in state.get("step_logs", [])
        if log.get("node") == "verifier"
        for source_id in log.get("checked", [])
    }
    pending = [s for s in sources if s["source_id"] not in checked]
    # A title alone can never support a claim, so do not spend model calls on it.
    pending = [s for s in pending if has_text(s)] or pending[:BATCH]
    batches = [pending[i : i + BATCH] for i in range(0, len(pending), BATCH)]

    follow_ups, contradictions, read, failure = [], [], [], None
    for batch in batches:

        def prompt(level: int) -> str:
            view = [source_view(s, wanted, TEXT_LIMITS[level]) for s in batch]
            known = [
                {"claim_id": c["claim_id"], "claim": c["claim"], "status": c["status"]}
                for c in ledger
            ]
            numbered = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
            return f"""Question: {state["query"]}
Sub-questions:
{numbered}

Ledger so far: {json.dumps(known, ensure_ascii=False) if known else "empty"}

Sources to check:
{json.dumps(view, ensure_ascii=False)}

Write claims in {"Bahasa Indonesia" if state.get("language") == "id" else "English"}; passages stay in the source's language.
Return only this JSON, with at most 6 claims:
{{
  "evidence_ledger": [
    {{
      "claim_id": "an id from the ledger when adding evidence to it, otherwise empty",
      "claim": "one narrow, testable statement",
      "question": 1,
      "status": "supported | contested | unverified | stale",
      "evidence": [{{"source_id": "{batch[0]["source_id"]}", "passage": "exact words from its text", "stance": "supports | weakens | neutral"}}],
      "open_question": "what this evidence leaves unsettled, or empty",
      "methodological_caveats": "design or sample limits, or empty"
    }}
  ],
  "cross_study_contradictions": [{{"conflict": "what disagrees", "methodological_divergence": "why the studies may differ"}}],
  "follow_ups": [{{"question": 1, "search_query": "3 to 7 English keywords that could settle a sub-question still open", "target_engine": "openalex | pubmed | arxiv | crossref | web"}}]
}}"""

        try:
            result = await ask_json(
                create_llm,
                state,
                VERIFIER_SYSTEM + UNTRUSTED_DATA,
                prompt,
                VerificationOutput,
                max_tokens=4000,
            )
        except ResearchError as exc:
            # Keep what earlier batches established rather than losing the run.
            failure = exc
            break
        except Exception as exc:
            logger.error("verifier_analysis_failed", error_type=type(exc).__name__)
            continue
        ledger = merge(ledger, result.evidence_ledger, sources, today)
        follow_ups += result.follow_ups
        contradictions += result.cross_study_contradictions
        read += [s["source_id"] for s in batch]
    if failure and not any(c["status"] in ("supported", "contested") for c in ledger):
        raise failure
    if not read and not ledger:
        ledger = unread_ledger(sources, today)

    reread = False
    if read and not failure:
        ledger, reread = await second_reading(state, ledger, sources, today)
    covered = coverage(questions, ledger)
    open_questions = {i for i, row in enumerate(covered, 1) if row["status"] == "open"}
    rounds = min(ROUNDS.get(state.get("depth", "standard"), 2), state.get("max_iterations", 1))
    next_searches = []
    if (
        read
        and not failure
        and open_questions
        and state.get("current_iteration", 0) < rounds
        and len(sources) < state.get("sources_limit", 20)
    ):
        next_searches = plan_follow_ups(state, questions, open_questions, follow_ups)

    unverified = [c for c in ledger if c["status"] == "unverified"]
    contested = [c for c in ledger if c["status"] == "contested"]
    supported = sum(c["status"] == "supported" for c in ledger)
    logger.info("verifier_done", job_id=state.get("job_id"), claims=len(ledger))
    settled = len(questions) - len(open_questions)
    return {
        "evidence_matrix": ledger,
        "coverage": covered,
        "follow_ups": next_searches,
        "verification_report": {
            "cross_study_contradictions": contradictions[:12],
            "sources_reviewed": len(checked | set(read)),
            "sources_retrieved": len(sources),
            "supported_count": supported,
            "contested_count": len(contested),
            "unverified_count": len(unverified),
            "second_reading": reread,
        },
        "unverified_claims": unverified,
        "contested_claims": contested,
        "status": "researching" if next_searches else "writing",
        "step_logs": state.get("step_logs", [])
        + [
            {
                "node": "verifier",
                "title": "Checked claims against passages",
                "detail": f"{supported} supported, {len(contested)} contested, {len(unverified)} unverified. Evidence reaches {settled} of {len(questions)} sub-questions."
                + ("" if reread else " The second reading of each claim did not finish.")
                + (" Searching again for the rest." if next_searches else ""),
                "second_reading": reread,
                "checked": read,
                "claims": compact_claims(ledger),
                "coverage": covered,
            }
        ],
    }


def plan_follow_ups(
    state: AgentState, questions: list[str], open_questions: set[int], suggested: list
) -> list[dict]:
    """Searches for the open sub-questions only, never one that already ran."""
    done = {
        " ".join(str(v.get("search_query", "")).casefold().split())
        for log in state.get("step_logs", [])
        for v in log.get("vectors") or []
    }
    rows, answered = [], set()
    for item in suggested:
        try:
            search = FollowUp.model_validate(item)
        except ValueError:
            continue
        query = " ".join(search.search_query.split())
        if search.question not in open_questions or query.casefold() in done:
            continue
        done.add(query.casefold())
        answered.add(search.question)
        rows.append((search.question, query, search.target_engine))
    for number in sorted(open_questions - answered):
        query = " ".join(questions[number - 1].split()[:14])
        if query.casefold() not in done:
            rows.append((number, query, "openalex"))
    return [
        {
            "lane": "independent",
            "title": questions[number - 1],
            "search_query": query,
            "target_engine": engine,
            "rationale": "Still open after the first round of evidence.",
        }
        for number, query, engine in rows[:4]
    ]

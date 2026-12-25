"""Verifier: build the claim ledger from exact passages, then decide what is missing."""

from __future__ import annotations

import asyncio
from datetime import date
import json
import re

import structlog
from pydantic import BaseModel

from src.agents.audit import second_reading
from src.agents.calls import ResearchError, ask_json
from src.agents.capacity import Capacity, capacity, simple, source_limit, time_for_more
from src.agents.certainty import count_independent, judge_certainty
from src.agents.contracts import FollowUp, VerificationOutput
from src.agents.evidence import (
    UNTRUSTED_DATA,
    compact_claims,
    coverage,
    dated,
    has_text,
    locate,
    validate_claim,
)
from src.agents.llm_factory import create_llm
from src.agents.origins import independent, prefer_originals
from src.agents.reading import excerpt, terms
from src.agents.state import AgentState

logger = structlog.get_logger()

# Batches a wide connection reads at the same time.
AT_ONCE = 3
# Rounds of searching each depth may spend before writing with what it has.
ROUNDS = {"quick": 1, "standard": 2, "deep": 3}

VERIFIER_SYSTEM = """You check what sources actually say. You build a ledger of claims, each tied to exact passages.

Rules:
1. A claim is one narrow, testable statement that helps answer a sub-question. Keep the population, setting and size of the effect. In a comparison, name exactly the two things the passage compares, in the same direction. A group on its usual habits, a placebo or no treatment is not the alternative the question asks about; call it what the study calls it. Never write a claim about what a paper "discusses". Never claim that evidence does not exist because these sources lack it; leave that sub-question open.
2. Copy each passage word for word from the source text, one sentence or less. A passage that is reworded or shortened with "..." is discarded.
3. Stance is about the claim: "supports" if the passage backs it, "weakens" if it contradicts it or limits when it holds, otherwise "neutral".
4. When sources disagree, write one claim and attach passages from both sides with their stances. Never average a disagreement away.
5. If a source bears on a claim already in the ledger, reuse that claim_id and add the new passage instead of writing a second claim.
6. Prefer claims that several sources bear on. Ignore sources that are off topic.
7. Say when a dated fact holds, using the source's date. When a newer source here replaces an older rule, figure or plan, claim the newer state and mark the older claim "stale". A proposal is not yet a rule. When the question is about the latest or present state, your first claim gives the most recent figure or state in these sources with its date. Look in the source with the newest date, its title and first lines included, and never offer an older figure as the latest.
8. "unverified" means the text only hints at it. "stale" means newer evidence replaces it.
9. A source with "retells" is a page about that other source. Take the finding, its figures and its publication date from the study itself, and use the page only for what it alone adds."""


VERIFIER_WIDE = """

You are given papers nearly whole. Read them as a specialist reviewer would:
- Go to the results, not only the abstract. Record the main finding of every paper that bears on a sub-question with its size, its interval or uncertainty, the comparison, the population and the time point.
- Also record results that qualify the main finding: subgroups, secondary outcomes, sensitivity analyses, dose or duration, and null results the abstract passes over.
- Attach passages from every paper here that bears on the same claim, so that agreement and conflict between studies show in one place.
- A pooled estimate and one of its component trials are not independent. Say so in "methodological_caveats".
- In "study_details" copy, word for word, up to five sentences from each paper you used that tell a reader how far to trust it: design, participants, duration, what was measured and how, funding, and the limits its authors admit.
- If none of these papers bears on the question, return an empty ledger."""


VERIFIER_STEPS = """

Work through the sources one at a time:
- Read its results first. Write its main finding with the number, the comparison, who was studied and for how long, if the text gives them.
- Then check whether another source here says the same or the opposite, and attach that passage to the same claim.
- In "study_details" copy word for word one or two sentences per source that say how the study was done: its design, number of people and length."""


def source_view(source: dict, wanted: set[str], room: Capacity, level: int) -> dict:
    texts = [
        excerpt(source.get("passage") or source.get("snippet", ""), wanted, room.abstract[level])
    ]
    left = room.full_text[level]
    for text in source.get("excerpts") or []:
        if left > 200:
            texts.append(excerpt(text, wanted, left))
            left -= len(texts[-1])
    return {
        "source_id": source["source_id"],
        "title": source.get("title", "")[:200],
        "date": dated(source),
        "lane": source.get("lane", "primary"),
        **({"retells": source["original"]} if source.get("original") else {}),
        "text": texts,
    }


# "These sources do not say ..." is about the search, not the subject. No passage can state it.
ABOUT_THE_SEARCH = re.compile(
    r"^(?=.*\b(?:no|not|none|nothing|neither|cannot|tidak|belum)\b).*(?:\b(?:these|the (?:supplied|provided|given|available|retrieved|collected)|this) (?:source|text|document|excerpt|passage)s?\b"
    r"|\bsumber(?:-sumber)? (?:ini|tersebut|yang (?:tersedia|diberikan))\b)",
    re.IGNORECASE,
)


def merge(
    ledger: list[dict], rows: list, sources: list[dict], today: str, known_ids: set[str]
) -> list[dict]:
    """Fold a batch into the ledger: known claims gain evidence, new ones are added.

    Only identifiers the model was shown count. Any other is its own numbering.
    """
    by_id = {claim["claim_id"]: claim for claim in ledger if claim["claim_id"] in known_ids}
    by_text = {claim["claim"].casefold(): claim for claim in ledger}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("claim"), str):
            continue
        text = " ".join(row["claim"].split())
        known = by_id.get(str(row.get("claim_id"))) or by_text.get(text.casefold())
        if (not text and not known) or ABOUT_THE_SEARCH.search(text):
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


LINE_UP_SYSTEM = """You compare claims drawn from different groups of papers, to find where they speak about the same thing.

- "same": another claim that states the same finding about the same population, comparison and outcome, though its figures or wording may differ.
- "opposite": another claim that denies it for the same population, comparison and outcome, for example an effect against no effect.
A different outcome, population, comparison, dose or time point is a different claim, not a match. Leave out every claim that has no match. When in doubt, leave it out."""


class Match(BaseModel):
    claim: str
    same: list[str] = []
    opposite: list[str] = []


class Matches(BaseModel):
    matches: list[Match] = []


TURNED = {"supports": "weakens", "weakens": "supports"}


async def line_up(
    state: AgentState, ledger: list[dict], sources: list[dict], today: str
) -> list[dict]:
    """Bring evidence on one claim together. The second reading then judges every passage anew."""
    rows = [
        {"id": claim["claim_id"], "claim": claim["claim"]}
        for claim in ledger
        if claim["status"] in ("supported", "contested")
    ]
    if len(rows) < 2:
        return ledger
    try:
        found = await ask_json(
            create_llm,
            state,
            LINE_UP_SYSTEM + UNTRUSTED_DATA,
            f"""Claims:
{json.dumps(rows, ensure_ascii=False)}

Return only this JSON:
{{"matches": [{{"claim": "{rows[0]["id"]}", "same": ["{rows[1]["id"]}"], "opposite": []}}]}}""",
            Matches,
            max_tokens=1500,
        )
    except Exception as exc:
        # The claims still stand, each with the evidence its own batch gave it.
        logger.warning("claims_not_lined_up", error_type=type(exc).__name__)
        return ledger
    by_id = {claim["claim_id"]: claim for claim in ledger}
    offered, gone = {row["id"] for row in rows}, set()
    for match in found.matches:
        target = by_id.get(match.claim)
        if match.claim not in offered or match.claim in gone or not target:
            continue
        for names, turned in ((match.same, False), (match.opposite, True)):
            for name in names:
                if name not in offered or name in gone or name == match.claim:
                    continue
                moved = [
                    {
                        **{key: value for key, value in entry.items() if key != "audited"},
                        "stance": TURNED.get(entry["stance"], "neutral")
                        if turned
                        else entry["stance"],
                    }
                    for entry in by_id[name]["evidence"]
                ]
                target["evidence"] = target["evidence"] + moved
                target["status"] = "supported"
                gone.add(name)
    if not gone:
        return ledger
    kept = [claim for claim in ledger if claim["claim_id"] not in gone]
    return [validate_claim(claim, sources, index, today) for index, claim in enumerate(kept)]


def in_batches(sources: list[dict], room: Capacity) -> list[list[dict]]:
    """Groups small enough to read closely."""
    batches: list[list[dict]] = []
    size = 0
    for source in sources:
        length = sum(map(len, [source.get("passage") or "", *(source.get("excerpts") or [])]))
        full = batches and (
            len(batches[-1]) >= room.batch_sources
            or (room.batch_text and size + length > room.batch_text)
        )
        if not batches or full:
            batches.append([])
            size = 0
        batches[-1].append(source)
        size += length
    return batches


def keep_details(sources: list[dict], rows: list, limit: int) -> None:
    """How each study was done, kept only in the study's own words."""
    by_id = {source["source_id"]: source for source in sources}
    for row in rows:
        source = by_id.get(row.get("source_id")) if isinstance(row, dict) else None
        passages = (row.get("passages") or row.get("passage")) if source else None
        for quote in [passages] if isinstance(passages, str) else passages or []:
            found = locate(quote, source) if isinstance(quote, str) else ""
            details = source.setdefault("details", [])
            if found and found not in details and len(details) < limit:
                details.append(found[:600])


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
    room = capacity(state)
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
    pending = [s for s in pending if has_text(s)] or pending[: room.batch_sources]
    # A page that retells a study is read beside it.
    place = {source["source_id"]: n for n, source in enumerate(pending)}
    pending.sort(key=lambda s: place.get(s.get("original"), place[s["source_id"]]))
    batches = in_batches(pending, room)

    follow_ups, contradictions, read, failure = [], [], [], None
    known_ids = {claim["claim_id"] for claim in ledger}

    async def check(batch: list[dict]) -> VerificationOutput:
        def prompt(level: int) -> str:
            view = [source_view(s, wanted, room, level) for s in batch]
            known = [
                {"claim_id": c["claim_id"], "claim": c["claim"], "status": c["status"]}
                for c in ledger
            ]
            details = f'  "study_details": [{{"source_id": "{batch[0]["source_id"]}", "passages": ["exact sentence"]}}],\n'
            numbered = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
            return f"""Question: {state["query"]}
Today: {today}
Sub-questions:
{numbered}

Ledger so far: {json.dumps(known, ensure_ascii=False) if known else "empty"}

Sources to check:
{json.dumps(view, ensure_ascii=False)}

Write claims in {"Bahasa Indonesia" if state.get("language") == "id" else "English"}; passages stay in the source's language.
Give each claim the number of the sub-question it answers best, 1 to {len(questions)}. Look for evidence on every one of them.
Return only this JSON, with at most {room.claims} claims:
{{
  "evidence_ledger": [
    {{
      "claim_id": "an id from the ledger when adding evidence to it, otherwise empty",
      "claim": "one narrow, testable statement",
      "question": 1,
      "status": "supported | contested | unverified | stale",
      "evidence": [{{"source_id": "{batch[0]["source_id"]}", "passage": "exact words from its text", "stance": "supports | weakens | neutral"}}],
      "open_question": "one question a reader could research next because these studies leave it unsettled, never a remark about the text you were given, or empty",
      "methodological_caveats": "design or sample limits, or empty"
    }}
  ],
{details}  "cross_study_contradictions": [{{"conflict": "what disagrees", "methodological_divergence": "why the studies may differ"}}],
  "follow_ups": [{{"question": 1, "search_query": "3 to 7 English keywords that could settle a sub-question still open", "target_engine": "openalex | pubmed | arxiv | crossref | web"}}]
}}"""

        async with turns:
            return await ask_json(
                create_llm,
                state,
                VERIFIER_SYSTEM + (VERIFIER_WIDE if room.wide else VERIFIER_STEPS) + UNTRUSTED_DATA,
                prompt,
                VerificationOutput,
                max_tokens=4000,
            )

    turns = asyncio.Semaphore(AT_ONCE if room.wide else 1)
    # Wide connections read their batches side by side and line the claims up afterwards.
    # The others go one by one, each seeing what the batches before it established.
    groups = [batches] if room.wide else [[batch] for batch in batches]
    for group in groups:
        results = await asyncio.gather(*(check(batch) for batch in group), return_exceptions=True)
        for batch, result in zip(group, results):
            if isinstance(result, ResearchError):
                # Keep what other batches established rather than losing the run.
                failure = result
            elif isinstance(result, Exception):
                logger.error("verifier_analysis_failed", error_type=type(result).__name__)
            elif isinstance(result, BaseException):
                raise result
            else:
                ledger = merge(ledger, result.evidence_ledger, sources, today, known_ids)
                keep_details(sources, result.study_details, room.details)
                follow_ups += result.follow_ups
                contradictions += result.cross_study_contradictions
                read += [s["source_id"] for s in batch]
        if failure:
            break
        if not room.wide:
            known_ids = {claim["claim_id"] for claim in ledger}
    if room.wide and len(batches) > 1 and not failure:
        ledger = await line_up(state, ledger, sources, today)
    if failure and not any(c["status"] in ("supported", "contested") for c in ledger):
        raise failure
    if not read and not ledger:
        ledger = unread_ledger(sources, today)

    reread = False
    if read and not failure:
        ledger, reread = await second_reading(state, ledger, sources, today)
    prefer_originals(ledger, sources)
    count_independent(ledger, sources)
    covered = coverage(questions, ledger)
    open_questions = {i for i, row in enumerate(covered, 1) if row["status"] == "open"}
    # One study is an answer, not yet a finding that holds from more than one direction.
    brief, deep = simple(state), state.get("depth") == "deep"
    thin = thin_questions(covered, ledger, sources) if (room.wide or deep) and not brief else set()
    lone = [
        claim
        for claim in ledger
        if (room.wide or deep)
        and not brief
        and claim["status"] in ("supported", "contested")
        and claim["question"]
        and claim["independent"] < 2
    ]
    rounds = min(ROUNDS.get(state.get("depth", "standard"), 2), state.get("max_iterations", 1))
    next_searches = []
    if (
        read
        and not failure
        and (open_questions or lone)
        and time_for_more(state, 0.45)
        and state.get("current_iteration", 0) < rounds
        and (state.get("include_academic", True) or state.get("include_web", True))
        and len(sources) < source_limit({**state, "sources": sources})
    ):
        if lone:
            checks = await corroborate(state, lone, sources)
            follow_ups = checks + follow_ups
            thin = thin | {check["question"] for check in checks}
        next_searches = plan_follow_ups(state, questions, open_questions, follow_ups, thin)
    graded = True
    if read and not failure and not next_searches and not brief:
        graded = await judge_certainty(state, ledger, sources)

    unverified = [c for c in ledger if c["status"] == "unverified"]
    contested = [c for c in ledger if c["status"] == "contested"]
    supported = sum(c["status"] == "supported" for c in ledger)
    logger.info("verifier_done", job_id=state.get("job_id"), claims=len(ledger))
    settled = len(questions) - len(open_questions)
    return {
        "sources": sources,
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
                + ("" if graded else " The certainty of some claims was not judged.")
                + (
                    " Searching again for what is open or rests on one independent source."
                    if next_searches and lone
                    else " Searching again for the rest."
                    if next_searches
                    else ""
                ),
                "second_reading": reread,
                "checked": read,
                "claims": compact_claims(ledger),
                "coverage": covered,
            }
        ],
    }


def thin_questions(covered: list[dict], ledger: list[dict], sources: list[dict]) -> set[int]:
    """Sub-questions with an answer, but none that two independent sources give."""
    by_id = {claim["claim_id"]: claim for claim in ledger}
    result = set()
    for number, row in enumerate(covered, 1):
        behind = [
            independent(
                {
                    entry["source_id"]
                    for entry in by_id[claim_id]["evidence"]
                    if entry.get("stance") in ("supports", "weakens")
                },
                sources,
            )
            for claim_id in row["claim_ids"]
        ]
        if behind and max(behind) < 2:
            result.add(number)
    return result


CORROBORATE_SYSTEM = """You decide what a careful researcher should check next. Each claim below rests on one independent source.

Choose the claims that carry the answer: if one were wrong, the conclusion would change. Leave out side findings, official records that no second source could confirm better, and claims that a large review already settles. An empty list is right when nothing important is left to check.
For each, give a search of 3 to 7 plain English keywords that would find other evidence on the same point: another trial, a newer review, a different dataset, or work that disagrees. Describe the finding's subject, not the paper already held."""


class Check(BaseModel):
    claim: str
    search_query: str = ""
    target_engine: str = "openalex"


class Checks(BaseModel):
    checks: list[Check]


async def corroborate(state: AgentState, lone: list[dict], sources: list[dict]) -> list[dict]:
    """Searches for a second, independent source behind the claims that matter most."""
    by_id = {source["source_id"]: source for source in sources}
    rows = [
        {
            "claim": claim["claim_id"],
            "text": claim["claim"],
            "rests_on": [
                by_id[name].get("title", "")[:160]
                for name in dict.fromkeys(entry["source_id"] for entry in claim["evidence"])
                if name in by_id
            ],
        }
        for claim in lone[:40]
    ]
    numbers = {claim["claim_id"]: claim["question"] for claim in lone}
    try:
        answer = await ask_json(
            create_llm,
            state,
            CORROBORATE_SYSTEM + UNTRUSTED_DATA,
            f"""Question: {state["query"]}

Claims:
{json.dumps(rows, ensure_ascii=False)}

Choose at most 3. Return only this JSON:
{{"checks": [{{"claim": "{rows[0]["claim"]}", "search_query": "keywords", "target_engine": "openalex | pubmed | arxiv | crossref | web"}}]}}""",
            Checks,
            max_tokens=800,
        )
    except Exception as exc:
        logger.warning("corroboration_not_planned", error_type=type(exc).__name__)
        return []
    return [
        {
            "question": numbers[check.claim],
            "search_query": check.search_query,
            "target_engine": check.target_engine,
        }
        for check in answer.checks[:3]
        if check.claim in numbers
    ]


def plan_follow_ups(
    state: AgentState,
    questions: list[str],
    open_questions: set[int],
    suggested: list,
    thin: set[int] = frozenset(),
) -> list[dict]:
    """Searches for sub-questions that are open or thinly supported, never one that already ran."""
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
        if search.question not in open_questions | thin or query.casefold() in done:
            continue
        done.add(query.casefold())
        answered.add(search.question)
        rows.append((search.question, query, search.target_engine))
    for number in sorted(open_questions - answered):
        query = " ".join(questions[number - 1].split()[:14])
        if query.casefold() not in done:
            rows.append((number, query, "openalex"))
    rows.sort(key=lambda row: row[0] not in open_questions)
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

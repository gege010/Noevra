"""Second reading: judge each claim against its passages alone, apart from whoever wrote it.

An exact quote proves the words exist, not that they back the claim. The verifier
proposes both together and tends to agree with itself, so stances are decided here again.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Literal

import structlog
from pydantic import BaseModel, Field, field_validator

from src.agents.calls import ask_json
from src.agents.capacity import capacity
from src.agents.evidence import UNTRUSTED_DATA, validate_claim
from src.agents.llm_factory import create_llm

logger = structlog.get_logger()

PAIRS = 24
AT_ONCE = 3
# A study's aim is a question, not a finding.
AIM = re.compile(
    r"^(?:(?:objectives?|aims?|purpose)\b|(?:we|this (?:study|paper|review)) (?:aim|aims|aimed|seek|seeks|sought) to\b)",
    re.IGNORECASE,
)
STANCES = {"states": "supports", "contradicts": "weakens", "unrelated": "neutral"}

AUDIT_SYSTEM = """You compare claims with quoted passages. Judge only what the passage says. Where "sentence" is given, it is the whole sentence the passage was cut from; use it to see what the passage refers to.

For every pair, first name the two things the claim compares and the two things the passage compares, or "" where none is named. If both name a comparison and they are not the same two things, the verdict is "unrelated", even when the figures match. A passage that names no comparison is judged on the rest of what it says. Then choose one verdict:
- "states": a careful reader who had only this passage would agree the claim, or a clear part of it, is what it reports. Direction, population and size must match. A result between two versions of a treatment says nothing about that treatment against something else.
- "contradicts": the passage reports the opposite, or finds no effect where the claim says there is one.
- "unrelated": anything else. A study aim, a topic in common, a different population, outcome or comparison, or a passage about something the claim does not say.

A claim that something has NO effect is contradicted by a passage reporting an effect."""


def whole_sentence(passage: str, source: dict | None) -> str:
    """The sentence a passage was cut from, when the cut left something out."""
    for text in [(source or {}).get("passage") or "", *((source or {}).get("excerpts") or [])]:
        at = text.find(passage)
        if at < 0:
            continue
        before = re.split(r"(?<=[.!?])\s+(?=[A-Z]|$)", text[:at])[-1][-300:]
        after = re.split(r"(?<=[.!?])\s", text[at + len(passage) :] + " ", maxsplit=1)[0][:300]
        cut = passage[-1:] not in ".!?"
        full = " ".join(f"{before}{passage}{after if cut else ''}".split())
        return full if len(full) > len(passage) + 2 else ""
    return ""


class Verdict(BaseModel):
    pair: int
    verdict: Literal["states", "contradicts", "unrelated"]

    @field_validator("verdict", mode="before")
    @classmethod
    def lower(cls, value):
        return str(value).strip().lower()


class Audit(BaseModel):
    verdicts: list[Verdict] = Field(min_length=1)


async def second_reading(
    state: dict, ledger: list[dict], sources: list[dict], today: str
) -> tuple[list[dict], bool]:
    """Return the ledger with re-judged stances, and whether the reading completed."""
    # Also claims the first reading called unverified: with an exact passage that may state
    # them, the passage decides, not the label.
    fresh = [
        (claim, entry)
        for claim in ledger
        if claim["status"] != "stale"
        and any(e.get("stance") in ("supports", "weakens") for e in claim["evidence"])
        for entry in claim["evidence"]
        if not entry.get("audited")
    ]
    verdicts: dict[int, str] = {}
    by_id = {source.get("source_id"): source for source in sources}

    def pair(number: int, claim: dict, entry: dict) -> dict:
        row = {"pair": number, "claim": claim["claim"], "passage": entry["passage"][:1000]}
        sentence = whole_sentence(entry["passage"], by_id.get(entry.get("source_id")))
        return row | ({"sentence": sentence} if sentence else {})

    turns = asyncio.Semaphore(AT_ONCE if capacity(state).wide else 1)

    async def judge(start: int) -> list[Verdict]:
        pairs = [
            pair(start + i, claim, entry)
            for i, (claim, entry) in enumerate(fresh[start : start + PAIRS], 1)
        ]
        async with turns:
            result = await ask_json(
                create_llm,
                state,
                AUDIT_SYSTEM + UNTRUSTED_DATA,
                f"""Pairs:
{json.dumps(pairs, ensure_ascii=False)}

Return only this JSON, with one entry per pair:
{{"verdicts": [{{"pair": {pairs[0]["pair"]}, "claim_compares": "A with B", "passage_compares": "A with B", "verdict": "states | contradicts | unrelated"}}]}}""",
                Audit,
                max_tokens=3500,
            )
        return result.verdicts

    try:
        for rows in await asyncio.gather(*(judge(at) for at in range(0, len(fresh), PAIRS))):
            verdicts |= {row.pair: row.verdict for row in rows}
    except Exception as exc:
        # The first reading still stands; the caller tells the reader this one is missing.
        logger.error("second_reading_failed", error_type=type(exc).__name__)
        return ledger, False

    touched = set()
    for number, (claim, entry) in enumerate(fresh, 1):
        if number in verdicts:
            verdict = "unrelated" if AIM.match(entry["passage"]) else verdicts[number]
            entry.update(stance=STANCES[verdict], audited=True)
            touched.add(claim["claim_id"])
    result = []
    for index, claim in enumerate(ledger):
        if claim["claim_id"] not in touched or claim["status"] == "stale":
            result.append(claim)
            continue
        stances = {entry.get("stance") for entry in claim["evidence"]}
        claim = {k: v for k, v in claim.items() if k != "reason"}
        claim["status"] = "contested" if "weakens" in stances else "supported"
        claim = validate_claim(claim, sources, index, today)
        if "supports" not in stances:
            claim["reason"] = (
                "The passages found argue against this claim."
                if "weakens" in stances
                else "On a second reading, the passages found do not state this claim."
            )
        result.append(claim)
    return result, len(verdicts) >= len(fresh)

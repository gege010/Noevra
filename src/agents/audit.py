"""Second reading: judge each claim against its passages alone, apart from whoever wrote it.

An exact quote proves the words exist, not that they back the claim. The verifier
proposes both together and tends to agree with itself, so stances are decided here again.
"""

from __future__ import annotations

import json
import re
from typing import Literal

import structlog
from pydantic import BaseModel, Field, field_validator

from src.agents.calls import ask_json
from src.agents.evidence import UNTRUSTED_DATA, validate_claim
from src.agents.llm_factory import create_llm

logger = structlog.get_logger()

PAIRS = 24
# A study's aim is a question, not a finding.
AIM = re.compile(
    r"^(?:(?:objectives?|aims?|purpose)\b|(?:we|this (?:study|paper|review)) (?:aim|aims|aimed|seek|seeks|sought) to\b)",
    re.IGNORECASE,
)
STANCES = {"states": "supports", "contradicts": "weakens", "unrelated": "neutral"}

AUDIT_SYSTEM = """You compare claims with quoted passages. You see only the quote, so judge only what it says.

For every pair choose one verdict:
- "states": a careful reader who had only this passage would agree the claim, or a clear part of it, is what it reports. Direction and population must match.
- "contradicts": the passage reports the opposite, or finds no effect where the claim says there is one.
- "unrelated": anything else. A study aim, a topic in common, a different population or outcome, or a passage about something the claim does not say.

A claim that something has NO effect is contradicted by a passage reporting an effect."""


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
    fresh = [
        (claim, entry)
        for claim in ledger
        if claim["status"] in ("supported", "contested")
        or any(e.get("stance") == "weakens" for e in claim["evidence"])
        for entry in claim["evidence"]
        if not entry.get("audited")
    ]
    verdicts: dict[int, str] = {}
    try:
        for start in range(0, len(fresh), PAIRS):
            pairs = [
                {"pair": start + i, "claim": claim["claim"], "passage": entry["passage"][:600]}
                for i, (claim, entry) in enumerate(fresh[start : start + PAIRS], 1)
            ]
            result = await ask_json(
                create_llm,
                state,
                AUDIT_SYSTEM + UNTRUSTED_DATA,
                f"""Pairs:
{json.dumps(pairs, ensure_ascii=False)}

Return only this JSON, with one entry per pair:
{{"verdicts": [{{"pair": {pairs[0]["pair"]}, "verdict": "states | contradicts | unrelated"}}]}}""",
                Audit,
                max_tokens=2500,
            )
            verdicts |= {row.pair: row.verdict for row in result.verdicts}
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

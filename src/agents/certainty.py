"""How sure each finding is, by the criteria of GRADE.

A model reads how the studies were done and names concerns, each with its reason. Code turns
them into a level, so that the same concerns always give the same certainty. GRADE starts
randomised evidence at high and observational evidence at low. It lowers the level for risk
of bias, inconsistency, indirectness, imprecision and publication bias, and may raise
observational evidence for a large effect or a dose response.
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
from src.agents.evidence import UNTRUSTED_DATA, dated
from src.agents.llm_factory import create_llm
from src.agents.origins import independent, is_review

logger = structlog.get_logger()

LEVELS = {4: "high", 3: "moderate", 2: "low", 1: "very low"}
START = {"randomised": 4, "experiment": 4, "observational": 2, "opinion": 1}
DOMAINS = ("risk of bias", "inconsistency", "indirectness", "imprecision", "publication bias")
RAISING = ("large effect", "dose response")
ESTABLISHED = ("supported", "contested")

GRADE_SYSTEM = """You judge how certain findings are, by the criteria of GRADE. Judge the evidence quoted for a claim as an answer to the question, not whether you believe the claim.

First name the "design" behind the claim:
- "randomised": randomised trials, or a review that pools them.
- "observational": cohort, case-control, cross-sectional or before-and-after studies, or a review of them.
- "experiment": controlled measurements outside human trials, such as laboratory work or computing benchmarks.
- "record": an official document, law, statistic or stated fact that needs no study.
- "opinion": expert opinion, a narrative overview, or a page that gives no study.

Then list only the concerns that the material shows, each with "serious" or "very serious" and one short reason that names the fact behind it:
- "risk of bias": flaws in design or conduct, such as no blinding for a judged outcome, many dropouts or confounding left open.
- "inconsistency": results differ between studies without a good explanation.
- "indirectness": the people, treatment, comparison or outcome differ from those in the question.
- "imprecision": few people or events, or an interval that includes both a benefit that matters and none.
- "publication bias": signs that unfavourable results are missing, or that a sponsor had a stake.
For observational evidence without such concerns you may also list "large effect" or "dose response".
"pooled" is true when the claim comes from a review that combines several studies.
When the quoted words themselves rate the certainty of exactly this finding, such as "moderate-certainty evidence", copy those words into "rated". Otherwise leave it empty.
Name no concern that rests on something you were not shown. Many claims have none or one."""


class Concern(BaseModel):
    domain: str
    weight: Literal["serious", "very serious"] = "serious"
    why: str = ""

    @field_validator("domain", mode="before")
    @classmethod
    def plain(cls, value):
        return str(value).strip().lower().replace("_", " ").replace("-", " ")

    @field_validator("weight", mode="before")
    @classmethod
    def read_weight(cls, value):
        return "very serious" if "very" in str(value).lower() else "serious"


class Grade(BaseModel):
    claim: str
    design: Literal["randomised", "observational", "experiment", "record", "opinion"]
    concerns: list[Concern] = []
    pooled: bool = False
    rated: str = ""

    @field_validator("design", mode="before")
    @classmethod
    def read_design(cls, value):
        return str(value).strip().lower().replace("randomized", "randomised")


class Grades(BaseModel):
    grades: list[Grade] = Field(min_length=1)


RATED = re.compile(
    r"\b(very low|low|moderate|high)\b[^.;]{0,25}\bcertainty|\bcertainty\b[^.;]{0,20}\b(very low|low|moderate|high)\b",
    re.I,
)


def authors_level(rated: str, claim: dict, sources: list[dict]) -> int:
    """The level the authors gave by GRADE themselves, if their own words are in the evidence."""
    found = RATED.search(rated)
    shown = [
        entry.get("passage", "") for entry in claim["evidence"] if entry.get("stance") == "supports"
    ]
    shown += [text for source in sources for text in source.get("details") or []]
    if not found or not any(rated.strip(" .\"'").casefold() in text.casefold() for text in shown):
        return 0
    name = (found[1] or found[2]).lower()
    return next(level for level, label in LEVELS.items() if label == name)


def level_of(grade: Grade, claim: dict, sources: list[dict]) -> dict:
    """The certainty that follows from the design and the concerns."""
    if grade.design == "record":
        return {"level": "", "design": "record", "concerns": []}
    by_id = {source.get("source_id"): source for source in sources}
    behind = [
        by_id[name]
        for name in {e["source_id"] for e in claim["evidence"] if e.get("stance") == "supports"}
        if name in by_id
    ]
    concerns = {}
    for concern in grade.concerns:
        if concern.domain in DOMAINS and concern.why.strip():
            concerns.setdefault(concern.domain, concern.model_dump())
    if claim["status"] == "contested" and "inconsistency" not in concerns:
        concerns["inconsistency"] = {
            "domain": "inconsistency",
            "weight": "serious",
            "why": "Sources report opposite results.",
        }
    level = START[grade.design] - sum(
        2 if concern["weight"] == "very serious" else 1 for concern in concerns.values()
    )
    if grade.design == "observational" and not concerns:
        raising = {
            c.domain: c.model_dump() for c in grade.concerns if c.domain in RAISING and c.why
        }
        level += len(raising)
        concerns = raising
    own = authors_level(grade.rated, claim, behind)
    if own:
        # Specialists who saw every trial judged this finding; only a conflict lowers it further.
        level = own - (claim["status"] == "contested")
        given = {"why": f"Its authors rate the certainty as {LEVELS[own]}."}
        concerns = {"rated": {"domain": "authors' rating", "weight": "serious", **given}} | {
            name: concern
            for name, concern in concerns.items()
            if claim["status"] == "contested" and name == "inconsistency"
        }
        return {
            "level": LEVELS[max(1, level)],
            "design": grade.design,
            "concerns": list(concerns.values()),
            "limits": [],
        }
    limits = []
    pooled = grade.pooled or any(is_review(source) for source in behind)
    if not pooled and claim.get("independent", 1) < 2:
        limits.append("It rests on a single study.")
    if not any(source.get("read") == "full text" for source in behind):
        limits.append("Only abstracts could be read, so the conduct of the studies is unknown.")
    elif not any(source.get("details") for source in behind):
        limits.append("How the studies were done was not established.")
    if limits:
        level = min(level, 3)
    return {
        "level": LEVELS[max(1, min(4, level))],
        "design": grade.design,
        "concerns": list(concerns.values()),
        "limits": limits,
    }


async def judge_certainty(state: dict, ledger: list[dict], sources: list[dict]) -> bool:
    """Give every established claim its certainty. Returns whether the judging finished."""
    room = capacity(state)
    size, most = (14, 56) if room.wide else (6, 12)
    claims = [claim for claim in ledger if claim["status"] in ESTABLISHED]
    for claim in claims:
        claim.pop("certainty", None)
    claims = claims[:most]
    if not claims:
        return True
    by_id = {source.get("source_id"): source for source in sources}
    turns = asyncio.Semaphore(3 if room.wide else 1)

    async def judge(rows: list[dict]) -> list[Grade]:
        used = {entry["source_id"] for claim in rows for entry in claim["evidence"]}
        studies = {
            name: {
                "title": by_id[name].get("title", "")[:200],
                "date": dated(by_id[name]),
                "in_its_words": [
                    text[: 400 if room.wide else 200] for text in by_id[name].get("details") or []
                ],
            }
            for name in sorted(used)
            if name in by_id
        }
        listed = [
            {
                "claim": claim["claim_id"],
                "text": claim["claim"],
                "independent_sources": claim.get("independent", 1),
                "evidence": [
                    {
                        "source": entry["source_id"],
                        "stance": entry["stance"],
                        "quote": entry["passage"][: 400 if room.wide else 200],
                    }
                    for entry in claim["evidence"]
                    if entry.get("stance") in ("supports", "weakens")
                ],
            }
            for claim in rows
        ]
        async with turns:
            answer = await ask_json(
                create_llm,
                state,
                GRADE_SYSTEM + UNTRUSTED_DATA,
                f"""Question: {state["query"]}

Studies:
{json.dumps(studies, ensure_ascii=False)}

Claims:
{json.dumps(listed, ensure_ascii=False)}

Write each "why" in {"Bahasa Indonesia" if state.get("language") == "id" else "English"}, at most 20 words.
Return only this JSON, with one entry per claim:
{{"grades": [{{"claim": "{rows[0]["claim_id"]}", "design": "randomised | observational | experiment | record | opinion", "pooled": false, "rated": "", "concerns": [{{"domain": "imprecision", "weight": "serious | very serious", "why": "the fact behind it"}}]}}]}}""",
                Grades,
                max_tokens=3500,
            )
        return answer.grades

    named = {claim["claim_id"]: claim for claim in claims}
    finished = True
    results = await asyncio.gather(
        *(judge(claims[at : at + size]) for at in range(0, len(claims), size)),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, Exception):
            # The findings stand without a level; the reader is told it is missing.
            logger.warning("certainty_not_judged", error_type=type(result).__name__)
            finished = False
        elif isinstance(result, BaseException):
            raise result
        else:
            for grade in result:
                if grade.claim in named:
                    claim = named[grade.claim]
                    claim["certainty"] = level_of(grade, claim, sources)
    return finished


def count_independent(ledger: list[dict], sources: list[dict]) -> None:
    """How many sources with data of their own stand behind each established claim."""
    for claim in ledger:
        behind = {e["source_id"] for e in claim["evidence"] if e.get("stance") == "supports"}
        claim["independent"] = independent(behind, sources)

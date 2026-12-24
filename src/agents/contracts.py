"""Validate model output before it becomes research state or a quality verdict."""

from __future__ import annotations

from datetime import date
import json
import re
from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, Field, field_validator


def json_object(content: str | list) -> dict:
    if isinstance(content, list):
        content = " ".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    if not isinstance(content, str):
        raise ValueError("Expected textual structured output")
    text = content.strip()
    fence = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", text, flags=re.IGNORECASE)
    text = fence.group(1) if fence else text
    if not text.startswith("{") and "{" in text:
        # Some models introduce the object with a sentence despite instructions.
        text = text[text.index("{") : text.rfind("}") + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object")
    return parsed


Engine = Literal["openalex", "crossref", "arxiv", "pubmed", "web"]
Lane = Literal["primary", "independent", "counter"]


class ResearchVector(BaseModel):
    lane: Lane
    title: str = Field(min_length=1, max_length=300)
    search_query: str = Field(min_length=3, max_length=1500)
    target_engine: Engine
    rationale: str = Field(default="", max_length=2000)


class ResearchContract(BaseModel):
    question: str = Field(min_length=3, max_length=1500)
    as_of: date
    decision_context: str = Field(default="", max_length=3000)
    scope: str = Field(default="", max_length=3000)
    must_resolve: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(max_length=12)
    stop_when: str = Field(default="", max_length=3000)


class ResearchPlan(BaseModel):
    vectors: list[ResearchVector] = Field(min_length=1, max_length=12)
    contract: ResearchContract | None = None


class FollowUp(BaseModel):
    question: int = 0
    search_query: str = Field(min_length=3, max_length=300)
    target_engine: Engine = "openalex"


class VerificationOutput(BaseModel):
    # Required, but it may be empty: papers can turn out to have no bearing on the question.
    evidence_ledger: list[dict] = Field(
        max_length=60,
        validation_alias=AliasChoices("evidence_ledger", "evidence_matrix"),
    )
    credibility_overview: dict = Field(default_factory=dict)
    cross_study_contradictions: list[dict | str] = Field(default_factory=list, max_length=30)
    follow_ups: list[dict] = Field(default_factory=list, max_length=12)
    study_details: list[dict] = Field(default_factory=list)


class Selection(BaseModel):
    keep: list[int]


class ReviewOutput(BaseModel):
    overall_score: float = Field(ge=0, le=10, allow_inf_nan=False)
    verdict: Literal["ACCEPTED", "REVISE"]
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    actionable_gaps: str = ""
    # What would fix the draft: different wording, or evidence nobody has found yet.
    needs: Literal["writing", "evidence"] = "evidence"
    unverified_claims: list[str | dict] = Field(default_factory=list)
    contested_claims: list[str | dict] = Field(default_factory=list)

    # The verdict and score stay strict. Commentary may be omitted without voiding them.
    @field_validator("needs", mode="before")
    @classmethod
    def read_needs(cls, value):
        return "evidence" if str(value or "").strip().lower().startswith("evidence") else "writing"

    @field_validator(
        "strengths", "weaknesses", "unverified_claims", "contested_claims", mode="before"
    )
    @classmethod
    def read_list(cls, value):
        return [value] if isinstance(value, str) and value else value or []

    @field_validator("actionable_gaps", mode="before")
    @classmethod
    def read_text(cls, value):
        return "; ".join(map(str, value)) if isinstance(value, list) else str(value or "")

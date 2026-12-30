"""Pydantic request schemas for autonomous research."""

from __future__ import annotations
from typing import Annotated, Literal
from src.agents.contracts import ResearchPlan
from src.config import get_settings
from pydantic import BaseModel, Field, model_validator


class ModelConnection(BaseModel):
    """Which model works on a request, and how it is reached."""

    provider: str = Field(
        default_factory=lambda: get_settings().default_provider,
        description="LLM provider (claude_code, codex, groq, openai, anthropic, gemini, deepseek, openrouter, ollama, custom)",
    )
    model: str = Field(
        default_factory=lambda: get_settings().llm_model,
        min_length=1,
        max_length=256,
        description="Model identifier",
    )
    auth_type: Literal["api_key", "oauth"] = "api_key"
    api_key: str | None = Field(
        default=None,
        repr=False,
        max_length=16384,
        description="Optional client-provided API key override",
    )
    base_url: str | None = Field(
        default=None, description="Optional custom base URL for local LLMs or custom gateway"
    )

    @model_validator(mode="before")
    @classmethod
    def require_model_for_other_providers(cls, data):
        if isinstance(data, dict) and "provider" in data and "model" not in data:
            if data["provider"] != get_settings().default_provider:
                raise ValueError("Choose a model for the selected provider")
        return data

    @model_validator(mode="after")
    def validate_connection(self):
        self.model = self.model.strip()
        if not self.model:
            raise ValueError("Choose a non-empty model identifier")
        from src.services.provider_service import NAMES

        if self.provider not in NAMES:
            raise ValueError("Unsupported LLM provider")
        if self.auth_type == "oauth" and self.provider not in {"openai", "gemini", "openrouter"}:
            raise ValueError(
                "This provider does not support OAuth model access in this application"
            )
        if self.base_url and self.provider in {"ollama", "custom"}:
            from src.services.provider_service import validate_endpoint

            validate_endpoint(self.base_url)
        return self


class ResearchRequest(ModelConnection):
    query: str = Field(
        ..., min_length=3, max_length=1500, description="Research topic, hypothesis, or inquiry"
    )
    guidance: str = Field(
        default="",
        max_length=1500,
        description="What the agents should check: studies, dates, competing explanations",
    )
    plan: ResearchPlan | None = Field(
        default=None, description="An approved plan. Without one the planner writes it."
    )
    depth: Literal["quick", "standard", "deep"] = Field(
        default="standard", description="Research depth level"
    )
    domain_focus: Literal["general", "cs_ai", "biomedical", "economics", "physics", "policy"] = (
        Field(default="general", description="Disciplinary domain")
    )
    citation_style: Literal["ieee", "apa", "nature", "harvard"] = Field(
        default="ieee", description="Academic citation format"
    )
    language: Literal["en", "id"] = Field(
        default="en", description="Monograph language (English or Indonesian)"
    )
    max_iterations: int = Field(
        default=10, ge=1, le=25, description="Maximum agent execution cycles"
    )
    sources_limit: int = Field(
        default=0, ge=0, le=100, description="Most sources to read; 0 suits it to the depth"
    )
    include_academic: bool = Field(default=True)
    include_web: bool = Field(default=True)
    documents: list[Annotated[str, Field(pattern="^[0-9a-f]{20}$")]] = Field(
        default_factory=list, max_length=10, description="Your own files, added through /documents"
    )
    output_format: str = Field(default="both", pattern="^(markdown|pdf|both)$")

    @model_validator(mode="after")
    def validate_sources(self):
        self.query = self.query.strip()
        self.guidance = self.guidance.strip()
        if len(self.query) < 3:
            raise ValueError(
                "Research question must contain at least three non-whitespace characters"
            )
        self.documents = list(dict.fromkeys(self.documents))
        if not (self.include_academic or self.include_web or self.documents):
            raise ValueError("Enable at least one source collection, or add a document")
        return self

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "query": "Impact of transformer architecture on modern NLP",
                    "provider": "groq",
                    "model": "openai/gpt-oss-20b",
                    "depth": "standard",
                    "domain_focus": "cs_ai",
                    "citation_style": "ieee",
                    "language": "en",
                }
            ]
        }
    }

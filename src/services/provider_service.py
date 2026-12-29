"""Provider capabilities and live, account-specific model discovery."""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlsplit
import re
import os

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from typing import Literal
from src.agents import subscription
from src.config import get_settings

Provider = Literal[
    "claude_code",
    "codex",
    "groq",
    "openai",
    "anthropic",
    "gemini",
    "deepseek",
    "openrouter",
    "ollama",
    "custom",
]


class ProviderConnection(BaseModel):
    api_key: str | None = Field(default=None, max_length=16384, repr=False)
    base_url: str | None = Field(default=None, max_length=2048)
    auth_type: Literal["api_key", "oauth"] = "api_key"


NAMES = {
    **{key: account.name for key, account in subscription.ACCOUNTS.items()},
    "anthropic": "Claude API",
    "openai": "OpenAI API",
    "gemini": "Gemini API",
    "deepseek": "DeepSeek API",
    "groq": "Groq API",
    "openrouter": "OpenRouter",
    "ollama": "Ollama",
    "custom": "LM Studio or another server",
}
# What each one is, for someone who does not know the company behind it.
ABOUT = {
    "claude_code": "Uses your Claude subscription",
    "codex": "Uses your ChatGPT subscription",
    "anthropic": "Claude models with a key from Anthropic",
    "openai": "GPT models with a key from OpenAI",
    "gemini": "Gemini models with a key from Google",
    "deepseek": "DeepSeek models with a key from DeepSeek",
    "groq": "Open models such as GPT OSS and Qwen, answered fast",
    "openrouter": "Models from many companies with one account",
    "ollama": "Models you downloaded with Ollama",
    "custom": "Any server that speaks the OpenAI format",
}
# Where a person creates a key, or gets the program that runs the models.
GET = {
    "anthropic": "https://platform.claude.com/settings/keys",
    "openai": "https://platform.openai.com/api-keys",
    "gemini": "https://aistudio.google.com/apikey",
    "deepseek": "https://platform.deepseek.com/api_keys",
    "groq": "https://console.groq.com/keys",
    "openrouter": "https://openrouter.ai/settings/keys",
    "ollama": "https://ollama.com/download",
    "custom": "https://lmstudio.ai/download",
}
URLS = {
    "groq": "https://api.groq.com/openai/v1/models",
    "openai": "https://api.openai.com/v1/models",
    "anthropic": "https://api.anthropic.com/v1/models",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
    "deepseek": "https://api.deepseek.com/models",
    "openrouter": "https://openrouter.ai/api/v1/models/user",
}
AUTH_DOCS = {
    "openai": "https://developers.openai.com/siwc/token-sharing-open-source/sign-in",
    "anthropic": "https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use",
    "gemini": "https://ai.google.dev/gemini-api/docs/oauth",
    "openrouter": "https://openrouter.ai/docs/guides/overview/auth/oauth",
}


def configured_key(provider: str) -> str:
    return getattr(get_settings(), f"{provider}_api_key", "") or (
        os.getenv("GOOGLE_API_KEY", "") if provider == "gemini" else ""
    )


def validate_endpoint(value: str) -> str:
    parts = urlsplit(value)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise HTTPException(
            422, "Use an HTTP(S) endpoint without credentials, query parameters or fragments."
        )
    settings = get_settings()
    origin = f"{parts.scheme}://{parts.netloc}".lower()
    if settings.is_production and origin not in [
        s.lower().rstrip("/") for s in settings.custom_llm_allowed_origins
    ]:
        raise HTTPException(
            422, "This endpoint origin must be explicitly allowed by the server administrator."
        )
    if (
        parts.scheme == "http"
        and parts.hostname not in ("localhost", "127.0.0.1", "::1")
        and origin not in settings.custom_llm_allowed_origins
    ):
        raise HTTPException(
            422,
            "Remote endpoints must use HTTPS unless the server administrator explicitly allows this origin.",
        )
    return value.rstrip("/")


def account_metadata(key: str) -> dict:
    """A plan the owner already has, reached through the vendor's program on this computer."""
    account = subscription.ACCOUNTS[key]
    return {
        "name": account.name,
        "about": ABOUT[key],
        "models": [],
        "default_model": "",
        "requires_key": False,
        "configured_in_backend": subscription.available(key),
        "auth_methods": ["account"],
        "account": {
            "plan": account.plan,
            "allowed": subscription.allowed(),
            "sign_in": account.sign_in,
            "install": account.install,
            "docs": account.docs,
        },
    }


async def discover_account(provider: str) -> dict:
    if not subscription.allowed():
        raise HTTPException(422, "Plans can only be used when Noevra runs on your own computer.")
    state = await subscription.sign_in_state(provider)
    if state["state"] != "ready":
        raise HTTPException(409, state["message"])
    try:
        models = await subscription.list_models(provider)
    except (OSError, ValueError, KeyError, TypeError, TimeoutError):
        raise HTTPException(
            502, f"{NAMES[provider]} could not list its models. Update it and check again."
        ) from None
    return {
        "provider": provider,
        "models": models,
        "plan": state["plan"],
        "source": "program",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "note": "Listed for the program on this computer. Your plan decides which models answer.",
    }


def provider_metadata() -> dict:
    settings = get_settings()
    result = {}
    for key, name in NAMES.items():
        if key in subscription.ACCOUNTS:
            result[key] = account_metadata(key)
            continue
        oauth = key in ("openai", "openrouter", "gemini")
        configured = key != "gemini" or bool(
            settings.google_oauth_client_id
            and settings.google_oauth_client_secret
            and settings.google_project_id
        )
        note = {
            "openai": "Uses your ChatGPT subscription instead of a key. You sign in again whenever this page reloads; Codex stays signed in.",
            "gemini": "Uses your Google account. You sign in again whenever this page reloads.",
            "openrouter": "Approve Noevra in your OpenRouter account. Usage is billed to your credits there.",
        }.get(key, "")
        result[key] = {
            "name": name,
            "about": ABOUT[key],
            "get": GET[key],
            "env": f"{key.upper()}_API_KEY",
            "models": [],
            "default_model": settings.llm_model if key == settings.default_provider else "",
            "requires_key": key not in ("ollama", "custom"),
            "configured_in_backend": bool(configured_key(key)),
            "auth_methods": ["api_key"] + (["oauth"] if oauth else []),
            "oauth": {
                "supported": oauth,
                "configured": oauth and configured,
                "note": note,
                "docs": AUTH_DOCS.get(key),
            },
        }
    return result


def normalize_models(provider: str, payload: dict, auth_type: str) -> list[dict]:
    rows = (
        payload.get("models", [])
        if provider == "gemini" or (provider == "openai" and auth_type == "oauth")
        else payload.get("data", [])
    )
    output, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or row.get("active") is False:
            continue
        if provider == "gemini" and "generateContent" not in row.get(
            "supportedGenerationMethods", []
        ):
            continue
        if provider == "openai" and auth_type == "oauth" and row.get("visibility") != "list":
            continue
        identifier = row.get("slug") or row.get("id") or row.get("name", "").removeprefix("models/")
        if not identifier or identifier in seen:
            continue
        if (
            provider in ("openai", "groq")
            and auth_type != "oauth"
            and re.search(
                r"embedding|whisper|orpheus|tts|dall-e|sora|transcrib|image-|moderation|realtime|audio|babbage|davinci|guard",
                identifier,
            )
        ):
            continue
        architecture = row.get("architecture") or {}
        if (
            architecture.get("output_modalities")
            and "text" not in architecture["output_modalities"]
        ):
            continue
        seen.add(identifier)
        output.append(
            {
                "id": identifier,
                "name": row.get("display_name")
                or row.get("displayName")
                or row.get("name")
                or identifier,
                "context": row.get("context_length") or row.get("inputTokenLimit"),
                "created": row.get("created"),
            }
        )
    return output


async def discover_models(provider: str, connection: ProviderConnection) -> dict:
    if provider in subscription.ACCOUNTS:
        return await discover_account(provider)
    if connection.auth_type == "oauth" and not connection.api_key:
        raise HTTPException(
            401, "Reconnect this account. An OAuth token is required for this connection."
        )
    key = connection.api_key or configured_key(provider)
    if connection.auth_type == "oauth" and provider not in ("openai", "gemini", "openrouter"):
        raise HTTPException(422, "OAuth model access is not supported for this provider.")
    if not key and provider not in ("ollama", "custom"):
        raise HTTPException(401, "Add an API key first.")
    headers, params = {}, {}
    if provider in ("ollama", "custom"):
        url = (
            validate_endpoint(
                connection.base_url
                or (
                    get_settings().ollama_base_url
                    if provider == "ollama"
                    else "http://localhost:1234/v1"
                )
            )
            + "/models"
        )
    else:
        url = URLS[provider]
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if provider == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        params["limit"] = 1000
    if provider == "gemini":
        if connection.auth_type == "oauth":
            headers["x-goog-user-project"] = get_settings().google_project_id
        else:
            headers = {"x-goog-api-key": key}
        params["pageSize"] = 1000
    models = []
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            for _ in range(10):
                response = await client.get(url, headers=headers, params=params)
                if response.status_code in (401, 403):
                    raise HTTPException(
                        401,
                        "The provider did not accept this. Check that the whole key was copied, or sign in again.",
                    )
                if response.status_code == 429:
                    raise HTTPException(
                        429, "The provider is rate limiting model discovery. Try again shortly."
                    )
                if response.status_code != 200:
                    raise HTTPException(
                        502,
                        "The provider could not list models. Check the connection and try again.",
                    )
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("invalid catalog")
                models.extend(normalize_models(provider, payload, connection.auth_type))
                if provider == "anthropic" and payload.get("has_more") and payload.get("last_id"):
                    params["after_id"] = payload["last_id"]
                elif provider == "gemini" and payload.get("nextPageToken"):
                    params["pageToken"] = payload["nextPageToken"]
                else:
                    break
    except (httpx.HTTPError, ValueError, TypeError):
        raise HTTPException(
            502,
            "Model discovery could not reach the provider. No cached model list was substituted.",
        ) from None
    unique = list({m["id"]: m for m in models}.values())
    if provider in ("groq", "openai", "deepseek") and connection.auth_type != "oauth":
        unique.sort(
            key=lambda m: m.get("created") if isinstance(m.get("created"), (int, float)) else 0,
            reverse=True,
        )
    return {
        "provider": provider,
        "models": unique,
        "source": "live",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "note": "Listed by the provider for this connection. Runtime quotas and model capabilities may still limit a request.",
    }

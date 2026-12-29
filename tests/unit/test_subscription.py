"""Plans reached through Claude Code and Codex, with stand-ins for both programs."""

import asyncio
import json
import sys
import time
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from src.agents import subscription
from src.agents.calls import ResearchError, ask
from src.agents.llm_factory import create_llm
from src.agents.subscription import find_program
from src.main import app

client = TestClient(app)
CLOSED = {"type": "error", "message": "Code mode will fail closed; enable it."}


def lines(*rows):
    return "\n".join(json.dumps(row) for row in rows)


def codex(*items, done=True):
    rows = [{"type": "item.completed", "item": item} for item in items]
    return lines(*rows, *([{"type": "turn.completed"}] if done else []))


async def answer(provider, out, err="", model="some-model"):
    ran = AsyncMock(return_value=(0, out, err))
    with (
        patch.object(subscription, "find_program", return_value=["program"]),
        patch.object(subscription, "run", ran),
        patch.object(subscription, "PAUSES", ()),
    ):
        reply = await ask(create_llm, dict(provider=provider, model=model), "Rules", "Question é")
    return reply.content, ran.call_args.args


@pytest.mark.asyncio
async def test_both_programs_answer_without_tools_and_get_the_prompt_as_input():
    text, (command, prompt, _) = await answer(
        "claude_code", lines({"type": "result", "result": "Yes", "stop_reason": "end_turn"})
    )
    assert text == "Yes" and prompt == "Question é" and prompt not in command
    assert command[command.index("--tools") + 1] == ""
    assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(command)

    text, (command, prompt, _) = await answer(
        "codex", codex({"type": "agent_message", "text": "Ya"})
    )
    assert text == "Ya" and prompt == "Question é"
    assert command[command.index("--sandbox") + 1] == "read-only"
    for name in ("shell_tool", "code_mode_host", "browser_use", "computer_use"):
        assert f"features.{name}=false" in command


@pytest.mark.asyncio
async def test_an_answer_made_with_a_tool_is_discarded():
    said, tool = {"type": "agent_message", "text": "x"}, {"type": "tool_call", "tool": "exec"}
    for item in (tool, {"type": "command_execution"}, {"type": "mcp_tool_call"}):
        with pytest.raises(ResearchError, match="discarded"):
            await answer("codex", codex(item, said))
    # With every tool closed an attempt reaches nothing.
    assert (await answer("codex", codex(CLOSED, tool, said)))[0] == "x"
    with pytest.raises(ResearchError, match="discarded"):
        await answer("codex", codex(CLOSED, {"type": "command_execution"}, said))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "said, status, expected",
    [
        ("You've hit your session limit · resets 3pm (Asia/Jakarta)", 429, "resets 3pm"),
        ("Not logged in · Please run /login", None, "claude auth login"),
        ("Fable 5.2 requires usage credits.", None, "does not offer this model"),
        ("secret-internal-detail", 500, "could not finish"),
    ],
)
async def test_failures_say_what_to_do(said, status, expected):
    out = lines({"type": "result", "is_error": True, "result": said, "api_error_status": status})
    with pytest.raises(ResearchError, match=expected) as caught:
        await answer("claude_code", out)
    assert "secret" not in str(caught.value)


@pytest.mark.asyncio
async def test_codex_failure_and_silence_are_reported():
    failed = lines({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}})
    with pytest.raises(ResearchError, match="ChatGPT plan is reached"):
        await answer("codex", failed)
    with pytest.raises(ResearchError, match="codex login"):
        await answer("codex", "", "401 Unauthorized")


def test_model_names_cannot_become_options():
    for name in ("--dangerously-skip-permissions", "a b", "", "x&calc"):
        with pytest.raises(ValueError):
            create_llm(provider="codex", model=name)


def test_keys_and_other_sessions_stay_out_of_the_program(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "CLAUDECODE", "GROQ_API_KEY"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("CODEX_HOME", "kept")
    environment = {key.upper() for key in subscription.program_environment()}
    assert "CODEX_HOME" in environment and "PATH" in environment
    assert not environment & {"ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "CLAUDECODE", "GROQ_API_KEY"}


def test_npm_batch_file_is_never_run_itself(tmp_path):
    script = tmp_path / "node_modules" / "codex.js"
    script.parent.mkdir()
    script.write_text("")
    shim = tmp_path / "codex.cmd"
    shim.write_text('IF EXIST "%dp0%\\node.exe" (\n) "%_prog%" "%dp0%\\node_modules\\codex.js" %*')
    with patch.object(
        subscription.shutil, "which", side_effect=lambda n: str(shim) if n == "codex" else "node"
    ):
        assert find_program("codex") == ["node", str(script)]


@pytest.mark.asyncio
async def test_stopping_research_stops_the_program():
    assert (await subscription.run([sys.executable, "-c", "print(input())"], "hé"))[0] == 0
    started = time.monotonic()
    with pytest.raises(asyncio.TimeoutError):
        await subscription.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)
    assert time.monotonic() - started < 10


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider, out, state",
    [
        ("claude_code", '{"loggedIn": true, "subscriptionType": "pro"}', "ready"),
        ("claude_code", '{"loggedIn": true, "authMethod": "api_key"}', "other"),
        ("claude_code", '{"loggedIn": false}', "signed_out"),
        ("codex", "Logged in using ChatGPT", "ready"),
        ("codex", "Logged in using an API key", "other"),
        ("codex", "Not logged in", "signed_out"),
    ],
)
async def test_sign_in_state(provider, out, state):
    with (
        patch.object(subscription, "find_program", return_value=["program"]),
        patch.object(subscription, "run", AsyncMock(return_value=(0, out, ""))),
    ):
        assert (await subscription.sign_in_state(provider))["state"] == state


def test_connection_endpoint_reports_plan_and_missing_program():
    with (
        patch.object(subscription, "find_program", return_value=["program"]),
        patch.object(
            subscription, "sign_in_state", AsyncMock(return_value=dict(state="ready", plan="P"))
        ),
    ):
        body = client.post("/api/v1/providers/claude_code/models", json={}).json()
    assert body["plan"] == "P" and body["models"][0]["id"] == "claude-sonnet-5-6"
    with patch.object(subscription, "find_program", return_value=None):
        assert client.post("/api/v1/providers/codex/models", json={}).status_code == 409
        started = client.post(
            "/api/v1/research", json={"query": "A question", "provider": "codex", "model": "m"}
        )
    assert started.status_code == 422


@pytest.mark.asyncio
async def test_a_server_for_others_never_spends_the_owners_plan():
    with patch.object(subscription, "allowed", return_value=False):
        assert client.post("/api/v1/providers/codex/models", json={}).status_code == 422
        assert not subscription.available("claude_code")
        with pytest.raises(ResearchError, match="own computer"):
            await answer("codex", codex({"type": "agent_message", "text": "x"}))


@pytest.mark.asyncio
async def test_a_brief_interruption_is_tried_again(monkeypatch):
    broken = json.dumps(
        {"type": "result", "is_error": True, "result": "x", "api_error_status": 529}
    )
    good = json.dumps({"type": "result", "result": "fine"})
    program = AsyncMock(side_effect=[(1, broken, ""), (0, good, "")])
    monkeypatch.setattr(subscription, "PAUSES", (0, 0))
    monkeypatch.setattr(subscription, "find_program", lambda _provider: ["claude"])
    monkeypatch.setattr(subscription, "allowed", lambda: True)
    monkeypatch.setattr(subscription, "run", program)
    answer = await subscription.create("claude_code", "sonnet").ainvoke("hello")
    assert answer.content == "fine" and program.await_count == 2


def test_every_claude_model_is_named_by_its_exact_version():
    for model, name in subscription.CLAUDE_MODELS:
        family, major, minor = model.removeprefix("claude-").split("-")
        assert name.startswith(f"Claude {family.title()} {major}.{minor}")

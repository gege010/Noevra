"""Models reached through a plan the owner already pays for.

Noevra runs the vendor's own program, unmodified, as the person signed in on this
computer. It never sees, stores or forwards a sign-in token: signing in happens in the
vendor's program. The program is started without tools, because prompts carry text from
the web and nothing in that text may reach this computer.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys

import structlog
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from src.agents.calls import ResearchError
from src.config import get_settings

logger = structlog.get_logger()
CALL_TIMEOUT = 420
CHECK_TIMEOUT = 25
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,127}")
# What Codex could otherwise do on its own. Its current models reach every tool through
# the code mode host; without it Codex announces that tool calls "fail closed".
CODEX_FEATURES = (
    "code_mode_host",
    "code_mode",
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "multi_agent",
    "hooks",
    "browser_use",
    "computer_use",
    "in_app_browser",
    "image_generation",
    "view_image",
)
CODEX_ITEMS = {"agent_message", "reasoning", "error"}


@dataclass(frozen=True)
class Account:
    program: str
    name: str
    plan: str
    install: str
    sign_in: str
    docs: str


ACCOUNTS = {
    "claude_code": Account(
        program="claude",
        name="Claude Code",
        plan="Claude plan",
        install="https://code.claude.com/docs/en/setup",
        sign_in="claude auth login",
        docs="https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use",
    ),
    "codex": Account(
        program="codex",
        name="Codex",
        plan="ChatGPT plan",
        install="https://developers.openai.com/codex/cli",
        sign_in="codex login",
        docs="https://developers.openai.com/codex/auth",
    ),
}
# Claude Code has no command that lists models. Each is named by its exact version, so a
# report always says which model wrote it; add new versions here as they come out.
CLAUDE_MODELS = (
    ("claude-sonnet-5-6", "Claude Sonnet 5.6"),
    ("claude-opus-5-6", "Claude Opus 5.6"),
    ("claude-haiku-5-5", "Claude Haiku 5.5"),
    ("claude-fable-5-2", "Claude Fable 5.2 (may need usage credits)"),
)


def find_program(provider: str) -> list[str] | None:
    """The command that starts the program, never through a shell that would re-read arguments."""
    name = ACCOUNTS[provider].program
    found = shutil.which(name)
    if not found:
        local = Path.home() / ".local" / "bin" / (f"{name}.exe" if os.name == "nt" else name)
        return [str(local)] if local.is_file() else None
    if Path(found).suffix.lower() not in (".cmd", ".bat"):
        return [found]
    # npm on Windows installs a batch file; run the script it points to instead.
    try:
        text = Path(found).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    targets = re.findall(r"%(?:~dp0|dp0%)\\([^\"%]+\.(?:exe|[cm]?js))\"", text, re.IGNORECASE)
    scripts = [Path(found).parent / target.replace("\\", "/") for target in targets]
    script = next((s for s in scripts if s.name.lower() != "node.exe" and s.is_file()), None)
    if not script:
        return None
    if script.suffix.lower() == ".exe":
        return [str(script)]
    node = shutil.which("node")
    return [node, str(script)] if node else None


def allowed() -> bool:
    """A plan belongs to one person, so a server for others never spends it."""
    return not get_settings().is_production


def available(provider: str) -> bool:
    return allowed() and find_program(provider) is not None


def program_environment() -> dict[str, str]:
    """Without API keys or another session's settings, so only the person's own sign-in counts."""
    kept = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_HOME"}
    dropped = ("CLAUDE", "ANTHROPIC_", "OPENAI_", "CODEX_")
    return {
        key: value
        for key, value in os.environ.items()
        if key.upper() in kept
        or not (key.upper().startswith(dropped) or key.upper().endswith("_API_KEY"))
    }


def workplace() -> Path:
    """An empty folder of our own, so the programs find no project to read."""
    folder = get_settings().data_dir / "accounts"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def stop(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        process.kill()


async def run(command: list[str], text: str = "", timeout: float = CHECK_TIMEOUT) -> tuple:
    """Run a program to its end; stopping the research stops the program too."""
    options = (
        {"creationflags": subprocess.CREATE_NO_WINDOW}
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=workplace(),
        env=program_environment(),
        **options,
    )
    # A thread, because not every event loop on Windows can wait for a program.
    waiting = asyncio.ensure_future(asyncio.to_thread(process.communicate, text.encode("utf-8")))
    try:
        out, err = await asyncio.wait_for(asyncio.shield(waiting), timeout)
    except BaseException:
        stop(process)
        waiting.add_done_callback(lambda done: done.cancelled() or done.exception())
        raise
    return process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def sign_in_state(provider: str) -> dict:
    """Whether the program is here and signed in with a plan. Costs nothing from the plan."""
    account, command = ACCOUNTS[provider], find_program(provider)
    if not command:
        return {
            "state": "missing",
            "message": f"{account.name} was not found on this computer. If you just installed it, restart Noevra.",
        }
    signed_out = {"state": "signed_out", "message": f"{account.name} is not signed in."}
    other = {
        "state": "other",
        "message": f"{account.name} is signed in with an API key, not with a {account.plan}.",
    }
    check = ["auth", "status"] if provider == "claude_code" else ["login", "status"]
    try:
        _, out, err = await run([*command, *check])
    except (OSError, asyncio.TimeoutError):
        return {"state": "failed", "message": f"{account.name} did not answer. Try again."}
    if provider == "claude_code":
        try:
            answer = json.loads(out)
        except ValueError:
            return signed_out
        if not answer.get("loggedIn"):
            return signed_out
        plan = answer.get("subscriptionType")
        if not plan and answer.get("authMethod") not in ("claude.ai", "oauth_token"):
            return other
        return {
            "state": "ready",
            "plan": f"Claude {str(plan).title()} plan" if plan else account.plan,
        }
    text = (out + err).lower()
    if "logged in using chatgpt" in text or "access token" in text:
        return {"state": "ready", "plan": account.plan}
    return other if "logged in using" in text else signed_out


async def list_models(provider: str) -> list[dict]:
    if provider == "claude_code":
        return [{"id": key, "name": name} for key, name in CLAUDE_MODELS]
    _, out, _ = await run([*(find_program(provider) or []), "debug", "models"])
    rows = [row for row in json.loads(out)["models"] if row.get("visibility") == "list"]
    rows.sort(key=lambda row: row.get("priority", 999))
    return [
        {
            "id": row["slug"],
            "name": row.get("display_name") or row["slug"],
            "context": row.get("context_window"),
        }
        for row in rows
    ]


class Interrupted(ResearchError):
    """The program stopped for no reason the person could act on, so it is worth another try."""


PAUSES = (4, 20)


def explain(provider: str, detail: str, status: int | None = None) -> Exception:
    """Turn what the program said into something the researcher can act on."""
    account, text = ACCOUNTS[provider], detail.lower()
    if re.search(r"not logged in|/login|unauthorized|log ?in again|sign in again", text) or (
        status == 401
    ):
        return ResearchError(
            f"{account.name} is not signed in. Run {account.sign_in} in a terminal, then start again."
        )
    if re.search(r"usage credits|not supported when|may not have access", text) or status == 404:
        return ResearchError(
            f"Your {account.plan} does not offer this model. Choose another model."
        )
    if status == 413 or re.search(r"too long|context (?:window|length)|too large", text):
        # Worded so that `ask` retries with less text.
        return RuntimeError("request too large")
    if status == 429 or re.search(r"\blimit\b|out of credits", text):
        when = re.search(r"(?:resets?|try again) (?:at |in |on )?[\w:,. ]{2,40}", detail, re.I)
        again = f" The program says: {when[0].strip(' .')}." if when else ""
        return ResearchError(
            f"The usage limit of your {account.plan} is reached.{again} Wait for it, or choose another model."
        )
    logger.warning("program_interrupted", provider=provider, status=status)
    return Interrupted(f"{account.name} could not finish this step. Try again in a moment.")


class SubscriptionChatModel(BaseChatModel):
    provider: str
    model: str
    effort: str = "medium"

    @property
    def _llm_type(self):
        return "subscription-program"

    @property
    def _identifying_params(self):
        return {"provider": self.provider, "model": self.model}

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise RuntimeError("This adapter supports async inference only.")

    def command(self, program: list[str], system: str) -> list[str]:
        if self.provider == "claude_code":
            return [
                *program,
                "-p",
                "--model",
                self.model,
                "--effort",
                self.effort,
                "--tools",
                "",
                "--strict-mcp-config",
                "--safe-mode",
                "--disable-slash-commands",
                "--no-session-persistence",
                "--system-prompt",
                system,
                "--output-format",
                "json",
            ]
        # Codex reads its instructions from a file. The name follows the text, so the few
        # prompts Noevra has are each written once.
        path = workplace() / f"{hashlib.sha256(system.encode()).hexdigest()[:16]}.md"
        if not path.is_file():
            path.write_text(system, encoding="utf-8")
        settings = [
            *(f"features.{name}=false" for name in CODEX_FEATURES),
            f'model_reasoning_effort="{self.effort}"',
            'approval_policy="never"',
            'web_search="disabled"',
            "project_doc_max_bytes=0",
            "skills.include_instructions=false",
            f"model_instructions_file={json.dumps(path.as_posix())}",
        ]
        return [
            *program,
            "exec",
            "-",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--ignore-rules",
            "--sandbox",
            "read-only",
            "--model",
            self.model,
            *(part for setting in settings for part in ("-c", setting)),
        ]

    def read(self, out: str) -> tuple[str, dict]:
        rows = []
        for line in out.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        if self.provider == "claude_code":
            result = next((row for row in reversed(rows) if row.get("type") == "result"), None)
            if not result:
                raise explain(self.provider, "")
            if result.get("is_error"):
                raise explain(
                    self.provider, str(result.get("result", "")), result.get("api_error_status")
                )
            return str(result.get("result") or ""), {"stop_reason": result.get("stop_reason")}
        text, problem, complete = "", "", False
        closed = any(
            "fail closed" in str((row.get("item") or {}).get("message", "")) for row in rows
        )
        for row in rows:
            item = row.get("item") or {}
            harmless = closed and item.get("type") == "tool_call"
            if item and item.get("type") not in CODEX_ITEMS and not harmless:
                raise ResearchError(
                    "Codex tried to use a tool during research, so its answer was discarded. Update Codex or choose another model."
                )
            if row.get("type") == "item.completed" and item.get("type") == "agent_message":
                text = item.get("text", "")
            elif row.get("type") == "turn.completed":
                complete = True
            elif row.get("type") in ("error", "turn.failed"):
                problem = row.get("message") or (row.get("error") or {}).get("message") or problem
        if not complete:
            raise explain(self.provider, problem)
        return text, {}

    async def _agenerate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs):
        for pause in PAUSES:
            try:
                return await self.answer(messages)
            except Interrupted:
                await asyncio.sleep(pause)
        return await self.answer(messages)

    async def answer(self, messages: list[BaseMessage]) -> ChatResult:
        account = ACCOUNTS[self.provider]
        if not allowed():
            raise ResearchError("Plans can only be used when Noevra runs on your own computer.")
        program = find_program(self.provider)
        if not program:
            raise ResearchError(f"{account.name} is not installed on this computer.")
        system = "\n\n".join(str(m.content) for m in messages if m.type == "system")
        prompt = "\n\n".join(str(m.content) for m in messages if m.type != "system")
        try:
            _, out, err = await run(self.command(program, system), prompt, CALL_TIMEOUT)
        except asyncio.TimeoutError:
            raise ResearchError(
                f"{account.name} took too long to answer. Try again or choose a faster model."
            ) from None
        except OSError:
            raise ResearchError(f"{account.name} could not be started.") from None
        if not out.strip():
            raise explain(self.provider, err)
        text, metadata = self.read(out)
        if not text.strip():
            raise ResearchError(f"{account.name} returned an empty answer. Try again.")
        message = AIMessage(content=text, response_metadata=metadata)
        return ChatResult(generations=[ChatGeneration(message=message)])


def create(provider: str, model: str, effort: str = "medium") -> SubscriptionChatModel:
    if not MODEL_NAME.fullmatch(model or ""):
        raise ValueError("Choose a model from the list")
    return SubscriptionChatModel(provider=provider, model=model, effort=effort)

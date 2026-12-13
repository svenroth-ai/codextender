"""Where auto mode verdicts come from: the classifier model and its route.

Three routes, chosen by the classifier model's prefix:

- a plain Codex slug: the Codex backend (default).
- ``openrouter/<slug>``: OpenRouter, with ``OPENROUTER_API_KEY``.
- ``claude-cli/<alias>``: a ``claude -p`` child process that uses the user's
  own Claude Code login. It is registered through LiteLLM's custom provider
  extension point, so no LiteLLM code is patched.

Every route keeps LiteLLM's verdict handling: a judge that fails, times out
or answers something unreadable yields ``unavailable``, which Claude Code
blocks. There is no fallback to another judge.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from litellm import APIConnectionError, CustomLLM, Timeout, Usage

logger = logging.getLogger("codextender.judge")

CODEX = "codex"
OPENROUTER = "openrouter"
CLAUDE_CLI = "claude-cli"

OPENROUTER_API_BASE = "https://openrouter.ai/api/v1"
OPENROUTER_KEY_VAR = "OPENROUTER_API_KEY"

# Provider name of the deployment inside LiteLLM, distinct from any built-in one.
CLI_PROVIDER = "codextender-cli"
CLI_TIMEOUT_SECONDS = 30.0  # LiteLLM gives up on a classifier call after 30 s
CLI_MAX_PARALLEL = 4
_AUTH_CHECK_TIMEOUT_SECONDS = 30.0

# The child inherits no gateway, provider or Claude Code session settings. These
# only say where the user's own login and shell live.
_KEPT_CLAUDE_VARS = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GIT_BASH_PATH"}
_DROPPED_PREFIXES = ("ANTHROPIC_", "CLAUDE", "CODEXTENDER_")


class JudgeError(Exception):
    """The configured judge cannot be used. The message is meant for the user."""


@dataclass(frozen=True)
class Judge:
    route: str
    model: str  # slug or alias, without the route prefix

    def describe(self) -> str:
        where = {
            CODEX: "the Codex backend (your Codex plan)",
            OPENROUTER: f"OpenRouter ({OPENROUTER_API_BASE}, billed to {OPENROUTER_KEY_VAR})",
            CLAUDE_CLI: "the local claude CLI (your Claude Code login)",
        }[self.route]
        return f"{self.model} via {where}"


def parse_judge(value: str) -> Judge | None:
    """``off`` -> None, else the judge named by ``value``."""
    value = value.strip()
    if value == "off":
        return None
    prefix, slash, rest = value.partition("/")
    if slash and prefix == OPENROUTER:
        if not re.fullmatch(r"[A-Za-z0-9._:~-]+(/[A-Za-z0-9._:~-]+)*", rest):
            raise JudgeError(f"classifier model {value!r}: expected openrouter/<slug>")
        return Judge(OPENROUTER, rest)
    if slash and prefix == CLAUDE_CLI:
        # The alias ends up on a command line, so it is restricted to id characters.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", rest):
            raise JudgeError(f"classifier model {value!r}: expected claude-cli/<model alias>")
        return Judge(CLAUDE_CLI, rest)
    # No Codex slug has a slash, so this is a mistyped route or "off".
    if slash or value.lower() == "off":
        raise JudgeError(f"classifier model {value!r}: expected a Codex slug, openrouter/, claude-cli/ or off")
    return Judge(CODEX, value)


def check_judge(judge: Judge, env: Mapping[str, str] = os.environ) -> str | None:
    """Fail at startup rather than block every tool call later.

    Returns the path of the ``claude`` binary for the CLI route, else None.
    """
    if judge.route == OPENROUTER and not env.get(OPENROUTER_KEY_VAR, "").strip():
        raise JudgeError(
            f"classifier model openrouter/{judge.model} needs {OPENROUTER_KEY_VAR}, which is not set. "
            "Set it, or pick another --classifier-model."
        )
    if judge.route != CLAUDE_CLI:
        return None
    binary = shutil.which("claude")
    if binary is None:
        raise JudgeError(f"classifier model claude-cli/{judge.model} needs Claude Code, but `claude` is not on PATH.")
    try:
        result = subprocess.run(
            [binary, "--setting-sources", "", "auth", "status"],
            env=child_env(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=_AUTH_CHECK_TIMEOUT_SECONDS,
        )
        logged_in = json.loads(result.stdout.decode("utf-8", "replace")).get("loggedIn") is True
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError) as exc:
        raise JudgeError(f"could not check the Claude Code login ({type(exc).__name__}).") from exc
    if not logged_in:
        raise JudgeError("`claude` is not logged in. Run `claude auth login`, then restart codextender.")
    return binary


def child_env(env: Mapping[str, str]) -> dict[str, str]:
    """The environment of the ``claude`` child: it must never route back here."""
    child = {
        name: value
        for name, value in env.items()
        if name.upper() in _KEPT_CLAUDE_VARS
        or not (name.upper().startswith(_DROPPED_PREFIXES) or name.upper() == OPENROUTER_KEY_VAR)
    }
    child["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    # On a safety refusal the CLI would otherwise ask another model.
    child["CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"] = "1"
    child["CLAUDE_CODE_DISABLE_REFUSAL_RETRY"] = "1"
    return child


def cli_command(binary: str, alias: str, system_file: str, settings_file: str) -> list[str]:
    """A plain text judge: no tools, hooks, MCP, instructions or saved session."""
    return [
        binary,
        "--print",
        "--model", alias,
        "--system-prompt-file", system_file,
        "--tools", "",
        "--safe-mode",
        "--setting-sources", "",
        "--settings", settings_file,
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--output-format", "json",
    ]  # fmt: skip


def _kill_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        # An npm install runs claude through a .cmd shim: kill its children too.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    process.kill()


class ClaudeCliJudge(CustomLLM):
    """One ``claude -p`` call per classifier request, transcript on stdin."""

    def __init__(self, binary: str, workdir: Path) -> None:
        super().__init__()
        self._binary = binary
        self._workdir = workdir  # empty, so the child finds no project files
        self._slots = asyncio.Semaphore(CLI_MAX_PARALLEL)
        self._settings = workdir / "settings.json"
        self._settings.write_text(json.dumps({"disableAllHooks": True, "switchModelsOnFlag": False}), encoding="utf-8")

    async def acompletion(self, *, model, messages, model_response, **_ignored):
        alias = model.removeprefix(f"{CLI_PROVIDER}/")
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        prompt = "\n\n".join(m["content"] for m in messages if m["role"] != "system")
        async with self._slots:
            try:
                answer = await self._run(alias, system, prompt)
            except subprocess.TimeoutExpired as exc:
                raise Timeout(message="claude CLI timed out", model=alias, llm_provider=CLI_PROVIDER) from exc
            except (OSError, RuntimeError) as exc:
                # A LiteLLM error type, so LiteLLM does not log it as its own bug.
                raise APIConnectionError(message=str(exc), llm_provider=CLI_PROVIDER, model=alias) from exc
        model_response.choices[0].message.content = answer["result"]
        model_response.model = model
        usage = answer.get("usage") or {}
        input_tokens = sum(
            usage.get(key) or 0
            for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        output_tokens = usage.get("output_tokens") or 0
        model_response.usage = Usage(
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
        )
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- token counts, not credentials
        logger.info(
            "claude-cli/%s: %s ms, %d input (%d from cache, %d written to it) and %d output tokens, "
            "API list price %s USD",
            alias, answer.get("duration_ms"), input_tokens, usage.get("cache_read_input_tokens") or 0,
            usage.get("cache_creation_input_tokens") or 0, output_tokens, answer.get("total_cost_usd"),
        )  # fmt: skip
        return model_response

    async def _run(self, alias: str, system: str, prompt: str) -> dict:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=".txt", dir=self._workdir, delete=False
        ) as handle:
            handle.write(system)
        process = None
        try:
            process = subprocess.Popen(  # noqa: ASYNC220  # returns at once, the wait is in a thread
                cli_command(self._binary, alias, handle.name, str(self._settings)),
                cwd=self._workdir,
                env=child_env(os.environ),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            # A thread, so this does not depend on the event loop supporting subprocesses.
            stdout, stderr = await asyncio.to_thread(
                process.communicate, prompt.encode("utf-8"), CLI_TIMEOUT_SECONDS
            )
        finally:
            if process is not None:
                _kill_tree(process)  # also covers a cancelled request
            Path(handle.name).unlink(missing_ok=True)
        return _read_answer(process.returncode, stdout, stderr)


def _read_answer(returncode: int, stdout: bytes, stderr: bytes) -> dict:
    try:
        answer = json.loads(stdout.decode("utf-8", "replace"))
    except ValueError:
        answer = None
    if (
        returncode != 0
        or not isinstance(answer, dict)
        or answer.get("is_error") is not False
        or not isinstance(answer.get("result"), str)
    ):
        detail = answer.get("result") or answer.get("subtype") if isinstance(answer, dict) else None
        detail = detail or stderr.decode("utf-8", "replace")
        raise RuntimeError(f"claude CLI failed (exit {returncode}): {str(detail).strip()[:200]}")
    models = answer.get("modelUsage") or {}
    if answer.get("num_turns") != 1 or len(models) > 1:
        # A retry or a second model wrote the answer: not the configured judge.
        raise RuntimeError(f"claude CLI did not answer in one turn with one model: {', '.join(models)}")
    return answer


def register_cli_judge(binary: str, workdir: Path) -> None:
    import litellm

    handler = ClaudeCliJudge(binary, workdir)
    litellm.custom_provider_map = [
        *(e for e in litellm.custom_provider_map if e["provider"] != CLI_PROVIDER),
        {"provider": CLI_PROVIDER, "custom_handler": handler},
    ]
    litellm.utils.custom_llm_setup()

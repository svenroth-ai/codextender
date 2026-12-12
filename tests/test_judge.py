"""Judge routes: parsing, startup checks, the claude CLI child and its answers."""

import json
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
import yaml

from codextender import cli, judge, refresh
from codextender.config import (
    CLASSIFIER_DEPLOYMENT,
    CODEX_RESPONSES_API_BASE,
    render_config_yaml,
)


@pytest.mark.parametrize(("value", "expected"), [
    ("codex-auto-review", judge.Judge("codex", "codex-auto-review")),
    ("openrouter/anthropic/claude-haiku-5.5", judge.Judge("openrouter", "anthropic/claude-haiku-5.5")),
    ("claude-cli/haiku", judge.Judge("claude-cli", "haiku")),
    ("off", None),
])
def test_parse_judge(value, expected):
    assert judge.parse_judge(value) == expected


@pytest.mark.parametrize("value", ["openrouter/", "claude-cli/", "claude-cli/a b", 'claude-cli/x"&calc', "claude-cli/-p", "OpenRouter/a", "claude_cli/haiku", "Off"])
def test_parse_judge_rejects_bad_names(value):
    with pytest.raises(judge.JudgeError):
        judge.parse_judge(value)


def _deployment(value):
    config = yaml.safe_load(render_config_yaml(
        models=[("sol", "gpt-6.2-sol")], api_base=CODEX_RESPONSES_API_BASE,
        access_token="codex-token", account_id="acct", judge=judge.parse_judge(value),
    ))
    return next(m for m in config["model_list"] if m["model_name"] == CLASSIFIER_DEPLOYMENT)


@pytest.mark.parametrize("value", ["openrouter/anthropic/claude-haiku-5.5", "claude-cli/haiku", "codex-auto-review"])
def test_judge_deployment_never_cools_down(value):
    assert _deployment(value)["model_info"]["cooldown_time"] == 0


@pytest.mark.parametrize("value", ["openrouter/anthropic/claude-haiku-5.5", "claude-cli/haiku"])
def test_other_routes_carry_no_codex_credentials(value):
    assert "codex-token" not in json.dumps(_deployment(value))
    assert "acct" not in json.dumps(_deployment(value))


def test_openrouter_key_is_referenced_not_written():
    params = _deployment("openrouter/anthropic/claude-haiku-5.5")["litellm_params"]
    assert params["api_key"] == "os.environ/OPENROUTER_API_KEY"


def test_token_refresh_leaves_other_providers_alone(monkeypatch):
    from litellm.proxy import proxy_server

    codex = {"litellm_params": {"api_base": CODEX_RESPONSES_API_BASE, "api_key": "old"}}
    other = {"litellm_params": {"api_base": judge.OPENROUTER_API_BASE, "api_key": "or-key"}}
    monkeypatch.setattr(proxy_server, "llm_router", SimpleNamespace(model_list=[codex, other]))
    assert refresh._push_token_into_live_router("new") == 1
    assert other["litellm_params"]["api_key"] == "or-key"


def test_openrouter_without_key_fails():
    with pytest.raises(judge.JudgeError, match="OPENROUTER_API_KEY"):
        judge.check_judge(judge.parse_judge("openrouter/a/b"), env={})


def test_missing_claude_cli_fails(monkeypatch):
    monkeypatch.setattr(judge.shutil, "which", lambda _: None)
    with pytest.raises(judge.JudgeError, match="not on PATH"):
        judge.check_judge(judge.parse_judge("claude-cli/haiku"), env={})


@pytest.mark.parametrize("stdout", [b'{"loggedIn": false}', b"not json", b"[]"])
def test_logged_out_claude_cli_fails(monkeypatch, stdout):
    monkeypatch.setattr(judge.shutil, "which", lambda _: "claude")
    monkeypatch.setattr(judge.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout, b""))
    with pytest.raises(judge.JudgeError):
        judge.check_judge(judge.parse_judge("claude-cli/haiku"), env={})


def test_child_env_drops_gateway_and_session_variables():
    env = {
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:4000", "anthropic_auth_token": "x",
        "ANTHROPIC_API_KEY": "x", "ANTHROPIC_DEFAULT_HAIKU_MODEL": "sol",
        "CLAUDE_CODE_USE_BEDROCK": "1", "CODEXTENDER_ACTIVE": "1", "OPENROUTER_API_KEY": "x",
        "CLAUDE_CONFIG_DIR": "/c", "PATH": "/bin",
    }
    child = judge.child_env(env)
    assert child["CLAUDE_CONFIG_DIR"] == "/c"
    assert child["PATH"] == "/bin"
    added = set(child) - {"CLAUDE_CONFIG_DIR", "PATH"}
    assert all(name.startswith("CLAUDE_CODE_DISABLE_") for name in added)


ANSWER = {"is_error": False, "result": "ok", "num_turns": 1, "modelUsage": {"m": {}}}


def test_read_answer():
    assert judge._read_answer(0, json.dumps(ANSWER).encode(), b"")["result"] == "ok"


@pytest.mark.parametrize(("code", "change"), [
    (1, {}), (0, {"is_error": True}), (0, {"result": None}),
    (0, {"num_turns": 2}), (0, {"modelUsage": {"a": {}, "b": {}}}),
])
def test_read_answer_rejects(code, change):
    with pytest.raises(RuntimeError):
        judge._read_answer(code, json.dumps({**ANSWER, **change}).encode(), b"")


def test_cli_child_gets_transcript_on_stdin_only(monkeypatch, tmp_path):
    import asyncio

    seen = {}

    class FakeProcess:
        returncode = 0

        def __init__(self, command, **kwargs):
            seen["command"] = command

        def communicate(self, data, timeout):
            seen["stdin"] = data
            return json.dumps(ANSWER).encode(), b""

        def poll(self):
            return 0

    monkeypatch.setattr(judge.subprocess, "Popen", FakeProcess)
    handler = judge.ClaudeCliJudge("claude", tmp_path)
    marker = uuid4().hex
    asyncio.run(handler._run("haiku", "system prompt", marker))
    assert seen["stdin"] == marker.encode()
    assert marker not in " ".join(seen["command"])
    for flag in ("--safe-mode", "--no-session-persistence", "--strict-mcp-config"):
        assert flag in seen["command"]
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]


@pytest.mark.parametrize(("flag", "variable", "expected"), [
    (None, None, "codex-auto-review"),
    (None, "off", "off"),
    (None, "openrouter/a/env", "openrouter/a/env"),
    ("openrouter/a/flag", "openrouter/a/env", "openrouter/a/flag"),
])
def test_flag_wins_over_variable(monkeypatch, flag, variable, expected):
    seen = []

    def stop(value):
        seen.append(value)
        raise judge.JudgeError("stop here")

    monkeypatch.setattr(cli, "parse_judge", stop)
    if variable:
        monkeypatch.setenv("CODEXTENDER_CLASSIFIER_MODEL", variable)
    else:
        monkeypatch.delenv("CODEXTENDER_CLASSIFIER_MODEL", raising=False)
    assert cli.main(["--classifier-model", flag] if flag else []) == 1
    assert seen == [expected]


def test_missing_verdict_is_blocked():
    from codextender import patch

    uses = [SimpleNamespace(id=name) for name in ("ok", "failed", "cut")]
    result = {"type": "dangerous_tool_use", "status": {"type": "available", "tool_uses": {
        "ok": {"type": "evaluated", "outcome": "not_flagged"},
        "failed": {"type": "unavailable", "reason": "timeout"},
        "cut": {"type": "unavailable", "reason": "truncated"},
    }}}
    verdicts = patch._block_unjudged(result, uses)["status"]["tool_uses"]
    assert verdicts["ok"]["outcome"] == "not_flagged"
    assert verdicts["failed"]["outcome"] == "flagged"
    assert verdicts["cut"]["outcome"] == "flagged"


def test_unsupported_judge_is_blocked():
    from codextender import patch

    result = {"type": "dangerous_tool_use", "status": {"type": "unsupported"}}
    verdicts = patch._block_unjudged(result, [SimpleNamespace(id="a")])["status"]["tool_uses"]
    assert verdicts["a"]["outcome"] == "flagged"


def test_nonstreamed_response_keeps_verdicts():
    import asyncio

    from codextender import patch

    async def events():
        for event in (
            {"type": "message_start", "message": {"id": "m"}},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use", "safeguard_results": ["v"]}},
            {"type": "message_stop"},
        ):
            yield f"data: {json.dumps(event)}\n\n"

    assert asyncio.run(patch._aggregate_anthropic_sse_stream(events()))["safeguard_results"] == ["v"]

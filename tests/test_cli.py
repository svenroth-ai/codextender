"""The CLI starts LiteLLM with a loopback-only listener."""

from uuid import uuid4

import pytest
from litellm.proxy.proxy_cli import run_server

from codextender import cli
from codextender.auth import CodexCredentials


class _Rules:
    def current(self):
        return None


def test_cli_binds_loopback_even_when_host_env_is_set(monkeypatch, tmp_path):
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setenv("NUM_WORKERS", "2")
    monkeypatch.setattr(cli.tempfile, "tempdir", str(tmp_path))
    patch_settings = []

    def capture_patch(**kwargs):
        patch_settings.append(kwargs)
        return True

    monkeypatch.setattr(cli.patch, "apply", capture_patch)
    rule_source = _Rules()
    monkeypatch.setattr(cli, "RuleSource", lambda: rule_source)
    monkeypatch.setattr(cli.patch, "install_unknown_model_hint", lambda _aliases: None)
    monkeypatch.setattr(cli, "load_credentials", lambda: CodexCredentials(uuid4().hex, None))
    launches = []

    def capture_launch(*, args, standalone_mode):
        launches.append(args)

    monkeypatch.setattr(run_server, "main", capture_launch)

    assert cli.main([
        "--port", "4409", "--no-token-refresh",
        "--classifier-transcript-line-char-limit", "3000",
        "--classifier-transcript-char-budget", "26000",
    ]) == 0
    (args,) = launches
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "4409"
    assert args[args.index("--num_workers") + 1] == "1"
    assert patch_settings == [{
        "classifier_transcript_line_char_limit": 3000,
        "classifier_transcript_char_budget": 26000,
        "block_without_verdict": False,
        "rules": rule_source,
    }]


def test_cli_refuses_to_start_without_readable_rules(monkeypatch, caplog):
    class Unreadable:
        def current(self):
            raise cli.RulesError("settings.json is not valid JSON")

    monkeypatch.setattr(cli, "RuleSource", Unreadable)
    assert cli.main([]) == 1
    assert "settings.json is not valid JSON" in caplog.text


@pytest.mark.parametrize("flag", [
    "--classifier-transcript-line-char-limit",
    "--classifier-transcript-char-budget",
])
def test_cli_rejects_nonpositive_transcript_limits(flag):
    with pytest.raises(SystemExit) as exit_info:
        cli.main([flag, "0"])
    assert exit_info.value.code == 2


@pytest.mark.parametrize(("line_limit", "budget"), [(1, 1), (25_000, 20_000)])
def test_cli_rejects_transcript_budget_too_small_for_line_limit(line_limit, budget, capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main([
            "--classifier-transcript-line-char-limit", str(line_limit),
            "--classifier-transcript-char-budget", str(budget),
        ])
    assert exit_info.value.code == 2
    assert "--classifier-transcript-char-budget must be at least" in capsys.readouterr().err

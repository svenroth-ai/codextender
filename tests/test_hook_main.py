"""Permission hook: stdin/stdout protocol, unknown log, policy loading, check mode."""

import json

import pytest

from codextender.hook.main import main, run_hook


@pytest.fixture(autouse=True)
def _log(tmp_path, monkeypatch):
    monkeypatch.setattr("codextender.hook.main.log_path", lambda: tmp_path / "hook-log.jsonl")
    return tmp_path / "hook-log.jsonl"


def call(capsys, payload, policy=None):
    code = run_hook(json.dumps(payload), policy)
    out = capsys.readouterr().out.strip()
    return code, (json.loads(out)["hookSpecificOutput"] if out else None)


def bash(command, cwd="/proj"):
    return {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": command}}


def test_allow_and_deny_output(capsys):
    code, out = call(capsys, bash("git status"))
    assert code == 0 and out["permissionDecision"] == "allow"
    assert out["hookEventName"] == "PreToolUse"
    code, out = call(capsys, bash("gh pr merge 3"))
    assert out["permissionDecision"] == "deny" and "gh pr merge" in out["permissionDecisionReason"]


def _lines(log):
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_unknown_is_denied_and_logged(capsys, _log):
    _, out = call(capsys, bash("python -c 'print(1)'"))
    assert out["permissionDecision"] == "deny" and "logged" in out["permissionDecisionReason"]
    row = _lines(_log)[0]
    assert row["verdict"] == "unknown" and row["tool"] == "Bash" and "python" in row["command"] and row["reasons"]


def test_deny_is_logged_and_allow_is_not(capsys, _log):
    call(capsys, bash("git status"))
    assert not _log.exists()
    call(capsys, bash("git push --force"))
    assert [r["verdict"] for r in _lines(_log)] == ["deny"]


def test_file_tool_denies_are_logged(capsys, _log):
    call(capsys, {"tool_name": "Read", "tool_input": {"file_path": "/proj/.env"}})
    assert _lines(_log)[0]["command"] == "/proj/.env"


def test_summary_groups_the_log(capsys, _log):
    call(capsys, bash("python -c 1"))
    call(capsys, bash("python -c 2"))
    call(capsys, bash("gh pr merge 3"))
    assert main(["--summary"]) == 0
    text = capsys.readouterr().out
    assert "3 entries (1 denied, 2 unknown" in text
    assert "Not on the allow list" in text and "python -c" in text
    assert "Denied by a rule" in text and "gh pr merge" in text


def test_summary_without_a_log(capsys):
    assert main(["--summary"]) == 0
    assert "No hook log yet" in capsys.readouterr().out


def test_non_ascii_stdin_is_decoded_as_utf8(capsys, monkeypatch):
    import io
    payload = json.dumps(bash("echo \u0451x; gh pr merge 5; echo \u0451y"), ensure_ascii=False).encode("utf-8")
    monkeypatch.setattr("sys.stdin", type("S", (), {"buffer": io.BytesIO(payload)})())
    assert main([]) == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"


def test_other_tools_have_no_opinion(capsys):
    code, out = call(capsys, {"tool_name": "Grep", "tool_input": {"pattern": "x"}})
    assert code == 0 and out is None


def test_file_tools_guard_secrets_and_policy(capsys):
    _, out = call(capsys, {"tool_name": "Read", "tool_input": {"file_path": "/proj/.env"}})
    assert out["permissionDecision"] == "deny"
    _, out = call(capsys, {"tool_name": "Edit", "tool_input": {"file_path": "/proj/.codextender/policy.json"}})
    assert out["permissionDecision"] == "deny"
    _, out = call(capsys, {"tool_name": "Write", "tool_input": {"file_path": "/proj/.claude/settings.json"}})
    assert out["permissionDecision"] == "deny"
    _, out = call(capsys, {"tool_name": "Read", "tool_input": {"file_path": "/proj/.codextender/policy.json"}})
    assert out is None  # reading the policy is fine
    _, out = call(capsys, {"tool_name": "Edit", "tool_input": {"file_path": "/proj/src/a.py"}})
    assert out is None


def test_broken_input_fails_closed(capsys):
    code = run_hook("not json", None)
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert code == 0 and out["permissionDecision"] == "deny"


def test_project_policy_is_loaded_relative_to_cwd(capsys, tmp_path):
    work = tmp_path / "main" / "w1"
    (work / ".codextender").mkdir(parents=True)
    (work / ".codextender" / "policy.json").write_text(
        json.dumps({"version": 1, "script_roots": [str(tmp_path / "plugins")]}), encoding="utf-8")
    cmd = bash(f"uv run {(tmp_path / 'plugins' / 'x.py').as_posix()}", cwd=str(work))
    assert call(capsys, cmd)[1]["permissionDecision"] == "deny"  # no --policy: default policy
    assert call(capsys, cmd, ".codextender/policy.json")[1]["permissionDecision"] == "allow"


def test_invalid_policy_denies_everything(capsys, tmp_path):
    (tmp_path / "p.json").write_text("{", encoding="utf-8")
    _, out = call(capsys, bash("git status", cwd=str(tmp_path)), "p.json")
    assert out["permissionDecision"] == "deny" and "invalid policy" in out["permissionDecisionReason"]


def test_check_mode(capsys):
    assert main(["--check", "--shell", "bash", "--command", "git status"]) == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "allow"
    assert main(["--check", "--shell", "bash", "--command", "gh pr merge 1"]) == 2


def test_check_file(capsys, tmp_path):
    f = tmp_path / "cases.json"
    f.write_text(json.dumps([
        {"shell": "bash", "command": "git status", "expect": "allow"},
        {"shell": "bash", "command": "python -c 1", "expect": "deny"},
    ]), encoding="utf-8")
    assert main(["--check-file", str(f)]) == 0
    f.write_text(json.dumps([{"shell": "bash", "command": "git status", "expect": "deny"}]), encoding="utf-8")
    assert main(["--check-file", str(f)]) == 1
    assert "MISMATCH" in capsys.readouterr().out


def test_policy_and_root_come_from_the_project_dir_not_the_moved_cwd(capsys, tmp_path, monkeypatch):
    work = tmp_path / "main" / "w1"
    (work / "src").mkdir(parents=True)
    (work / ".codextender").mkdir()
    (work / ".codextender" / "policy.json").write_text(
        json.dumps({"version": 1, "script_roots": [str(tmp_path / "plugins")]}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(work))
    cmd = bash(f"uv run {(tmp_path / 'plugins' / 'x.py').as_posix()}", cwd=str(work / "src"))
    assert call(capsys, cmd, ".codextender/policy.json")[1]["permissionDecision"] == "allow"


def test_check_resolves_a_relative_cwd(capsys):
    assert main(["--check", "--cwd", ".", "--command", "echo x > out.txt"]) == 0

"""Permission hook: stdin/stdout protocol, unknown log, policy loading, check mode."""

import json

from codextender.hook.main import main, run_hook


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


def test_unknown_is_denied_and_logged(capsys, tmp_path, monkeypatch):
    log = tmp_path / "unknown.log"
    monkeypatch.setenv("CODEXTENDER_HOOK_LOG", str(log))
    _, out = call(capsys, bash("python -c 'print(1)'"))
    assert out["permissionDecision"] == "deny" and "logged" in out["permissionDecisionReason"]
    line = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert line["tool"] == "Bash" and "python" in line["command"] and line["reasons"]


def test_deny_and_allow_are_not_logged(capsys, tmp_path, monkeypatch):
    log = tmp_path / "unknown.log"
    monkeypatch.setenv("CODEXTENDER_HOOK_LOG", str(log))
    call(capsys, bash("git status"))
    call(capsys, bash("git push --force"))
    assert not log.exists()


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
    (tmp_path / ".codextender").mkdir()
    (tmp_path / ".codextender" / "policy.json").write_text(
        json.dumps({"version": 1, "script_roots": ["${CWD}"]}), encoding="utf-8")
    cmd = bash("uv run scripts/x.py", cwd=str(tmp_path))
    assert call(capsys, cmd)[1]["permissionDecision"] == "deny"  # inactive without --policy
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

"""The bundled Claude Code settings file stays small and wired to the hook."""

import json

from codextender.cli import main
from codextender.settings_file import TEMPLATE_PATH, render


def _template():
    return json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))


def test_default_mode_is_accept_edits():
    assert _template()["permissions"]["defaultMode"] == "acceptEdits"


def test_no_ask_rules_because_they_beat_a_hook_allow():
    assert "ask" not in _template()["permissions"]
    assert "deny" not in _template()["permissions"]


def test_allow_list_is_small_and_has_no_broad_rule():
    allow = _template()["permissions"]["allow"]
    assert len(allow) <= 12
    for rule in allow:
        assert rule not in ("Bash", "Bash(*)", "PowerShell", "PowerShell(*)")


def test_worktree_edit_rule_is_shipped():
    assert "Edit(//**/.worktrees/**)" in _template()["permissions"]["allow"]
    assert "Edit(./**)" in _template()["permissions"]["allow"]


def test_bash_and_powershell_rules_are_twins():
    allow = _template()["permissions"]["allow"]
    bash = {r[5:-1] for r in allow if r.startswith("Bash(")}
    ps = {r[11:-1] for r in allow if r.startswith("PowerShell(")}
    assert bash == ps


def test_hook_covers_shell_and_file_tools():
    hook = _template()["hooks"]["PreToolUse"][0]
    for tool in ("Bash", "PowerShell", "Read", "Edit", "Write"):
        assert tool in hook["matcher"].split("|")
    assert "codextender.hook" in hook["hooks"][0]["command"]


def test_render_fills_in_the_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr("codextender.settings_file.rendered_path", lambda: tmp_path / "s.json")
    out = render(python="C:\\Py thon\\python.exe")
    data = json.loads(out.read_text(encoding="utf-8"))
    cmd = data["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert cmd == '"C:/Py thon/python.exe" -m codextender.hook --policy .codextender/policy.json'
    assert "{{" not in out.read_text(encoding="utf-8")


def test_print_settings_path(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr("codextender.settings_file.rendered_path", lambda: tmp_path / "s.json")
    assert main(["--print-settings-path"]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed == str(tmp_path / "s.json")
    assert json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["permissions"]

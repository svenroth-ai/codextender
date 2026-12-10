"""The bundled Claude Code settings file stays well-formed and consistent."""

import json

from codextender.cli import CLAUDE_SETTINGS_PATH, main


def _permissions():
    return json.loads(CLAUDE_SETTINGS_PATH.read_text(encoding="utf-8"))["permissions"]


def test_default_mode_is_accept_edits():
    assert _permissions()["defaultMode"] == "acceptEdits"


def test_every_rule_exists_for_bash_and_powershell():
    for key in ("allow", "ask"):
        rules = _permissions()[key]
        bodies = {r.split("(", 1)[1] for r in rules if r.startswith(("Bash(", "PowerShell("))}
        for body in bodies:
            assert f"Bash({body}" in rules and f"PowerShell({body}" in rules


def test_no_rule_is_both_allowed_and_asked():
    p = _permissions()
    assert not set(p["allow"]) & set(p["ask"])


def test_no_broad_allow_rule():
    for rule in _permissions()["allow"]:
        assert rule not in ("Bash", "Bash(*)", "PowerShell", "PowerShell(*)")


def test_print_settings_path(capsys):
    assert main(["--print-settings-path"]) == 0
    assert capsys.readouterr().out.strip() == str(CLAUDE_SETTINGS_PATH)

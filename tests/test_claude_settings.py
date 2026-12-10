"""The bundled Claude Code settings file stays well-formed and consistent."""

import json

from codextender.cli import CLAUDE_SETTINGS_PATH, main


def _permissions():
    return json.loads(CLAUDE_SETTINGS_PATH.read_text(encoding="utf-8"))["permissions"]


def test_default_mode_is_accept_edits():
    assert _permissions()["defaultMode"] == "acceptEdits"


def test_every_bash_rule_has_a_powershell_twin():
    for key in ("allow", "ask"):
        rules = _permissions()[key]
        for rule in rules:
            if rule.startswith("Bash("):
                assert "PowerShell(" + rule[5:] in rules


def test_no_rule_is_both_allowed_and_asked():
    p = _permissions()
    assert not set(p["allow"]) & set(p["ask"])


def test_no_broad_allow_rule():
    for rule in _permissions()["allow"]:
        assert rule not in ("Bash", "Bash(*)", "PowerShell", "PowerShell(*)")


def test_print_settings_path(capsys):
    assert main(["--print-settings-path"]) == 0
    assert capsys.readouterr().out.strip() == str(CLAUDE_SETTINGS_PATH)

"""The bundled Claude Code settings file stays well-formed and consistent."""

import json

from codextender.cli import CLAUDE_SETTINGS_PATH, main


def _permissions():
    return json.loads(CLAUDE_SETTINGS_PATH.read_text(encoding="utf-8"))["permissions"]


def test_default_mode_is_accept_edits():
    assert _permissions()["defaultMode"] == "acceptEdits"


# Rules whose meaning depends on letter case (-c vs -C, -d vs -D, -b vs -B).
# PowerShell rules match case-insensitively, so these exist for Bash only.
CASE_SENSITIVE_BASH_ONLY = {"git -c *", "git -C * -c *", "git switch -C*", "git branch -d*", "git checkout -b*"}


def test_bash_and_powershell_rules_match_except_case_sensitive_ones():
    for key in ("allow", "ask"):
        rules = _permissions()[key]
        bash = {r[5:-1] for r in rules if r.startswith("Bash(")}
        ps = {r[11:-1] for r in rules if r.startswith("PowerShell(")}
        assert bash - ps == CASE_SENSITIVE_BASH_ONLY & bash
        # PowerShell-only rules are listed here on purpose
        assert ps - bash <= {"Remove-Item *-r*"}


def test_no_rule_is_both_allowed_and_asked():
    p = _permissions()
    assert not set(p["allow"]) & set(p["ask"])


def test_no_broad_allow_rule():
    for rule in _permissions()["allow"]:
        assert rule not in ("Bash", "Bash(*)", "PowerShell", "PowerShell(*)")


def test_print_settings_path(capsys):
    assert main(["--print-settings-path"]) == 0
    assert capsys.readouterr().out.strip() == str(CLAUDE_SETTINGS_PATH)

"""The bundled Claude Code settings file stays well-formed and consistent."""

import json

from codextender.cli import CLAUDE_SETTINGS_PATH, main


def _permissions():
    return json.loads(CLAUDE_SETTINGS_PATH.read_text(encoding="utf-8"))["permissions"]


def test_default_mode_is_accept_edits():
    assert _permissions()["defaultMode"] == "acceptEdits"


# PowerShell rules match case-insensitively. Rules that depend on letter case
# (-c vs -C, -d vs -D, -b vs -B) exist for Bash only, and so does every allow
# rule starting with `git -C` (it would also free `git -c <program> ...`) and
# `git switch *` (it would also free `git switch -C main`).
BASH_ONLY = {"git -c *", "git -C * -c *", "git switch -C*", "git branch -d*", "git checkout -b*",
             "git -C * checkout -b*", "git switch *"}


def _bash_only(body, kind):
    return body in BASH_ONLY or (kind == "allow" and body.startswith("git -C "))


def test_bash_and_powershell_rules_match_except_bash_only_ones():
    for key in ("allow", "ask"):
        rules = _permissions()[key]
        bash = {r[5:-1] for r in rules if r.startswith("Bash(")}
        ps = {r[11:-1] for r in rules if r.startswith("PowerShell(")}
        assert bash - ps == {b for b in bash if _bash_only(b, key)}
        assert not {b for b in ps if _bash_only(b, key)}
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

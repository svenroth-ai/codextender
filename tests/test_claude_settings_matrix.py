"""Command -> expected verdict table for the bundled settings file.

A small glob matcher (`*` matches anything, a trailing ` *` also matches the
bare command) is enough to catch regressions in the file. It does not replace
Claude Code's own matcher; the real behavior is checked by running claude.
"""

import fnmatch
import json

import pytest

from codextender.cli import CLAUDE_SETTINGS_PATH

PERMS = json.loads(CLAUDE_SETTINGS_PATH.read_text(encoding="utf-8"))["permissions"]


def _bodies(kind, shell):
    prefix = "Bash(" if shell == "bash" else "PowerShell("
    return [r[len(prefix):-1] for r in PERMS[kind] if r.startswith(prefix)]


def _matches(body, command, shell):
    # PowerShell rules match case-insensitively (documented), Bash rules do not.
    if shell == "powershell":
        body, command = body.lower(), command.lower()
    if fnmatch.fnmatchcase(command, body):
        return True
    return body.endswith(" *") and command == body[:-2]


def verdict(command, shell="bash"):
    if any(_matches(b, command, shell) for b in _bodies("ask", shell)):
        return "ask"
    if any(_matches(b, command, shell) for b in _bodies("allow", shell)):
        return "allow"
    return "none"


CASES = [
    ("git status", "allow"),
    ("git add -A", "allow"),
    ("git commit -m x", "allow"),
    ("git -C /repo add -A", "allow"),
    ("git -C /repo push -u origin iterate/x", "allow"),
    ("git push -u origin iterate/x", "allow"),
    ("git push origin iterate/x", "allow"),
    ("git push origin iterate/x:main", "ask"),
    ("git push origin iterate/x:refs/heads/main", "ask"),
    ("git push --force origin iterate/x", "ask"),
    ("git push origin iterate/x --force-with-lease", "ask"),
    ("git push origin main", "ask"),
    ("git -C /repo push --force origin x", "ask"),
    ("git -C . -c core.fsmonitor=evil status", "ask"),
    ("git reset --hard", "ask"),
    ("git clean -fdx", "ask"),
    ("git branch -D x", "none"),
    ("git branch -d x", "allow"),
    ("git switch -f x", "ask"),
    ("git worktree remove --force x", "ask"),
    ("gh pr merge 5 --admin", "ask"),
    ("gh pr merge 5 --squash --auto", "allow"),
    ("gh pr merge 5", "none"),
    ("rm -fr build", "ask"),
    ("rm -rf build", "ask"),
    ("rm --recursive build", "ask"),
    ("wsl --shutdown", "ask"),
    ("make", "allow"),
    ("make deploy", "allow"),
    ("makecab x", "none"),
    ("npx vitest run", "allow"),
    ("npx vitest-foo", "none"),
    ("curl https://example.com", "none"),
    ("git switch iterate/add-feature", "allow"),
    ("git switch -c iterate/2026-12-09-wf-f16-grade", "allow"),
    ("git switch -f main", "ask"),
    ("git push origin iterate/x +main", "ask"),
    ("git push origin --tags", "ask"),
    ("git push --mirror", "ask"),
    ("git push origin iterate/x refs/heads/main", "ask"),
    ("git worktree remove -f x", "ask"),
    ("git worktree remove x", "allow"),
    ("git -C /repo push origin --tags", "ask"),
    ("git worktree remove .worktrees/add-feature", "allow"),
    ("git worktree remove .worktrees/campaign-x--f1", "allow"),
    ("git worktree add -B main ../wt origin/x", "ask"),
    ("git -C /repo checkout -b iterate/x main", "allow"),
]

# PowerShell matches case-insensitively: the Bash-only rules must not exist there,
# and ordinary git -C use must not hit the `git -c` ask rule.
PS_CASES = [
    ("git -c core.hooksPath=/dev/null commit -m x", "none"),
    ("git -c core.sshCommand=evil push", "none"),
    ("git switch -C main origin/iterate/x", "none"),
    ("git status --short", "allow"),
    ("git add -A", "allow"),
    ("git branch -D x", "none"),
    ("git switch -c iterate/x", "none"),
    ("git push origin iterate/x +main", "ask"),
    ("git push --force origin x", "ask"),
]


@pytest.mark.parametrize("command,expected", CASES)
def test_verdict(command, expected):
    assert verdict(command) == expected


@pytest.mark.parametrize("command,expected", PS_CASES)
def test_powershell_verdict(command, expected):
    assert verdict(command, "powershell") == expected

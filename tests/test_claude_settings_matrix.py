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


def _bodies(kind):
    return [r[5:-1] for r in PERMS[kind] if r.startswith("Bash(")]


def _matches(body, command):
    if fnmatch.fnmatchcase(command, body):
        return True
    return body.endswith(" *") and command == body[:-2]


def verdict(command):
    if any(_matches(b, command) for b in _bodies("ask")):
        return "ask"
    if any(_matches(b, command) for b in _bodies("allow")):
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
]


@pytest.mark.parametrize("command,expected", CASES)
def test_verdict(command, expected):
    assert verdict(command) == expected

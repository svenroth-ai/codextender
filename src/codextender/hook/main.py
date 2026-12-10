"""Hook entry point: PreToolUse JSON on stdin, decision JSON on stdout.

Also a check mode for tests and policy authors:
    python -m codextender.hook --check --shell bash --command "git status"
    python -m codextender.hook --check-file cases.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import evaluate
from .policy import Policy, PolicyError, load_policy
from .rules import is_protected_text, is_secret_text

_SHELLS = {"Bash": "bash", "PowerShell": "powershell"}
_WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_FILE_TOOLS = _WRITE_TOOLS | {"Read"}
DEFAULT_POLICY = ".codextender/policy.json"


def log_path() -> Path:
    return Path(os.environ.get("CODEXTENDER_HOOK_LOG") or Path.home() / ".codextender" / "hook-unknown.log")


def log_unknown(tool: str, cwd: str, command: str, reasons: list[str]) -> None:
    """One JSON line per unknown call, for the weekly review. Never raises."""
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": tool, "cwd": cwd,
                "command": command[:2000], "reasons": reasons}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _emit(decision: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason[:500],
    }}))


def _file_tool(tool: str, tool_input: dict) -> tuple[str, str] | None:
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if not path:
        return None
    if is_secret_text(path):
        return "deny", f"codextender hook: {path} looks like a secret file"
    if tool in _WRITE_TOOLS and is_protected_text(path):
        return "deny", f"codextender hook: {path} is a policy or settings file"
    return None  # no opinion: the permission rules decide


def decide_call(payload: dict, policy_arg: str | None) -> tuple[str, str, list[str]] | None:
    """(decision, reason, unknown reasons) or None when the hook has no opinion."""
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()
    if tool in _FILE_TOOLS:
        res = _file_tool(tool, tool_input)
        return (res[0], res[1], []) if res else None
    shell = _SHELLS.get(tool)
    command = tool_input.get("command")
    if not shell or not isinstance(command, str):
        return None
    policy = Policy()
    if policy_arg:
        try:
            policy = load_policy(Path(cwd) / policy_arg, cwd, os.environ)
        except PolicyError as exc:
            return "deny", f"codextender hook: invalid policy file: {exc}", []
    result = evaluate(command, shell, cwd, policy)
    why = "; ".join(result.reasons)
    if result.verdict == "allow":
        return "allow", "codextender hook: allowed", []
    if result.verdict == "deny":
        return "deny", f"codextender hook: {why}", []
    return "deny", f"codextender hook: not covered by the policy ({why}); logged for review", result.reasons


def run_hook(stdin: str, policy_arg: str | None) -> int:
    try:
        payload = json.loads(stdin)
        res = decide_call(payload, policy_arg)
    except Exception as exc:  # noqa: BLE001  fail closed on any hook error
        _emit("deny", f"codextender hook error: {type(exc).__name__}")
        return 0
    if res is None:
        return 0
    decision, reason, unknown = res
    if unknown:
        log_unknown(payload.get("tool_name", ""), payload.get("cwd", ""),
                    (payload.get("tool_input") or {}).get("command", ""), unknown)
    _emit(decision, reason)
    return 0


def _check(shell: str, command: str, cwd: str, policy: Policy):
    return evaluate(command, shell, cwd, policy)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m codextender.hook")
    ap.add_argument("--policy", help=f"project policy file, relative to the session cwd (e.g. {DEFAULT_POLICY})")
    ap.add_argument("--check", action="store_true", help="judge one command and exit")
    ap.add_argument("--check-file", help="JSON list of {shell, command, expect}")
    ap.add_argument("--shell", choices=["bash", "powershell"], default="bash")
    ap.add_argument("--command")
    ap.add_argument("--cwd", default=os.getcwd())
    args = ap.parse_args(argv)

    if not (args.check or args.check_file):
        return run_hook(sys.stdin.read(), args.policy)

    try:
        policy = load_policy(Path(args.cwd) / args.policy, args.cwd, os.environ) if args.policy else Policy()
    except PolicyError as exc:
        print(json.dumps({"decision": "deny", "reasons": [f"invalid policy: {exc}"]}))
        return 2
    if args.check:
        if args.command is None:
            ap.error("--check needs --command")
        d = _check(args.shell, args.command, args.cwd, policy)
        print(json.dumps({"decision": d.verdict, "reasons": d.reasons}))
        return 0 if d.verdict == "allow" else 2
    cases = json.loads(Path(args.check_file).read_text(encoding="utf-8"))
    bad = 0
    for case in cases:
        d = _check(case.get("shell", "bash"), case["command"], args.cwd, policy)
        got = "allow" if d.verdict == "allow" else "deny"
        if got != case["expect"]:
            bad += 1
            print(f"MISMATCH expected {case['expect']}, got {d.verdict} ({'; '.join(d.reasons)}): {case['command']}")
    print(f"{len(cases) - bad}/{len(cases)} as expected")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

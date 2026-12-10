"""Hook entry point: PreToolUse JSON on stdin, decision JSON on stdout.

The hook is a control and a guardrail, not protection. Every deny and every
unknown call is logged to one fixed file; `--summary` reads it back.

Also a check mode for tests and policy authors:
    python -m codextender.hook --check --shell bash --command "git status"
    python -m codextender.hook --check-file cases.json
    python -m codextender.hook --summary [--days 7]
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import time
from pathlib import Path

from . import evaluate
from .paths import is_control_file, is_secret_text
from .policy import Policy, PolicyError, load_policy

_SHELLS = {"Bash": "bash", "PowerShell": "powershell"}
_WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_FILE_TOOLS = _WRITE_TOOLS | {"Read"}
DEFAULT_POLICY = ".codextender/policy.json"


def log_path() -> Path:
    """The one place the hook logs to. Not configurable on purpose."""
    return Path.home() / ".codextender" / "hook-log.jsonl"


def write_log(verdict: str, tool: str, cwd: str, command: str, reasons: list[str]) -> None:
    """One JSON line per denied or unknown call. Never raises."""
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "verdict": verdict, "tool": tool,
                "cwd": cwd, "command": command[:2000], "reasons": reasons}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    except Exception:  # noqa: BLE001, S110  logging must never break the hook
        pass


def _emit(decision: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason[:500],
    }}))


def _file_tool(tool: str, tool_input: dict) -> tuple[str, str, str] | None:
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if not path:
        return None
    if is_secret_text(path):
        return "deny", f"codextender hook: {path} looks like a secret file", "secret file"
    if tool in _WRITE_TOOLS and is_control_file(path):
        return "deny", f"codextender hook: {path} is a policy or settings file", "control file"
    return None  # no opinion: the permission rules decide


def decide_call(payload: dict, policy_arg: str | None) -> tuple[str, str, str, list[str]] | None:
    """(decision, reason, verdict to log, reasons) or None when the hook has no opinion."""
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()
    # Claude Code's `cwd` follows `cd` between calls; the session root does not.
    root = os.environ.get("CLAUDE_PROJECT_DIR") or cwd
    if tool in _FILE_TOOLS:
        res = _file_tool(tool, tool_input)
        return (res[0], res[1], "deny", [res[2]]) if res else None
    shell = _SHELLS.get(tool)
    command = tool_input.get("command")
    if not shell or not isinstance(command, str):
        return None
    policy = Policy()
    if policy_arg:
        try:
            policy = load_policy(Path(root) / policy_arg, root, os.environ)
        except PolicyError as exc:
            return "deny", f"codextender hook: invalid policy file: {exc}", "deny", [f"invalid policy: {exc}"]
    result = evaluate(command, shell, cwd, policy, root=root)
    why = "; ".join(result.reasons)
    if result.verdict == "allow":
        return "allow", "codextender hook: allowed", "allow", []
    if result.verdict == "deny":
        return "deny", f"codextender hook: {why}", "deny", result.reasons
    reason = f"codextender hook: not on the allow list ({why}); logged for review"
    return "deny", reason, "unknown", result.reasons


def run_hook(stdin: str, policy_arg: str | None) -> int:
    try:
        payload = json.loads(stdin)
        res = decide_call(payload, policy_arg)
    except Exception as exc:  # noqa: BLE001  fail closed on any hook error
        _emit("deny", f"codextender hook error: {type(exc).__name__}")
        write_log("error", "", "", "", [type(exc).__name__])
        return 0
    if res is None:
        return 0
    decision, reason, verdict, reasons = res
    if verdict != "allow":
        tool_input = payload.get("tool_input") or {}
        subject = tool_input.get("command") or tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        write_log(verdict, payload.get("tool_name", ""), payload.get("cwd", ""), str(subject), reasons)
    _emit(decision, reason)
    return 0


def _form(command: str) -> str:
    """The first words of a command, for grouping in the summary."""
    words = [w for w in command.replace("\n", " ").split(" ") if w and "=" not in w.split("/")[0][:20]]
    return " ".join(words[:3]) or "(empty)"


def summary(days: int = 7, path: Path | None = None) -> str:
    path = path or log_path()
    if not path.exists():
        return f"No hook log yet ({path})."
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400))
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("ts", "") >= cutoff:
            rows.append(row)
    counts = collections.Counter(r.get("verdict", "?") for r in rows)
    head = f"Hook log {path}, last {days} days: {len(rows)} entries"
    tally = f"{counts.get('deny', 0)} denied, {counts.get('unknown', 0)} unknown, {counts.get('error', 0)} errors"
    out = [f"{head} ({tally})"]
    for verdict, title in (("unknown", "Not on the allow list (review these: add a form or leave denied)"),
                           ("deny", "Denied by a rule")):
        groups = collections.Counter((_form(r.get("command", "")), (r.get("reasons") or [""])[0])
                                     for r in rows if r.get("verdict") == verdict)
        if groups:
            out.append(f"\n{title}:")
            for (form, reason), n in groups.most_common(15):
                out.append(f"  {n:4}  {form}  ({reason})")
    out.append("\nLast 5:")
    for r in rows[-5:]:
        out.append(f"  {r['ts']} {r.get('verdict')} {r.get('tool')}: {r.get('command', '')[:100]}")
    return "\n".join(out)


def _check(shell: str, command: str, cwd: str, policy: Policy):
    return evaluate(command, shell, cwd, policy)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m codextender.hook")
    ap.add_argument("--policy", help=f"project policy file, relative to the session cwd (e.g. {DEFAULT_POLICY})")
    ap.add_argument("--check", action="store_true", help="judge one command and exit")
    ap.add_argument("--check-file", help="JSON list of {shell, command, expect}")
    ap.add_argument("--summary", action="store_true", help="summarise the deny and unknown log and exit")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--shell", choices=["bash", "powershell"], default="bash")
    ap.add_argument("--command")
    ap.add_argument("--cwd", default=os.getcwd())
    args = ap.parse_args(argv)
    args.cwd = os.path.abspath(args.cwd)

    if args.summary:
        print(summary(args.days))
        return 0
    if not (args.check or args.check_file):
        return run_hook(sys.stdin.buffer.read().decode("utf-8", errors="replace"), args.policy)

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

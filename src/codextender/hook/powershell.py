"""PowerShell front end: the real PowerShell parser (no execution) -> Unit list."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from .model import Assign, Redirect, Unit, Word

SCRIPT = Path(__file__).with_name("ps_ast.ps1")
TIMEOUT = 20


def _binary() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


def _list(x) -> list:
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def _word(d: dict) -> Word:
    # PowerShell wraps a single group as a flat list of units; normalise.
    norm = []
    for group in _list(d.get("s")):
        norm.append([_unit(u) for u in _list(group)] if isinstance(group, list) else [_unit(group)])
    return Word(d.get("t", ""), bool(d.get("d")), tuple(_list(d.get("v"))), tuple(norm), bool(d.get("g")))


def _unit(d: dict) -> Unit:
    if d.get("u"):
        return Unit(unsupported=d["u"])
    u = Unit(argv=[_word(w) for w in _list(d.get("argv"))])
    for a in _list(d.get("assigns")):
        u.assigns.append(Assign(a["name"], bool(a["env"]), _word(a["value"])))
    for r in _list(d.get("redirects")):
        u.redirects.append(Redirect(r["op"], _word(r["target"])))
    if d.get("expr"):
        u.expr = _word(d["expr"])
    return u


def parse(command: str) -> list[Unit]:
    exe = _binary()
    if not exe:
        return [Unit(unsupported="no PowerShell binary to parse with")]
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)],
            input=command.encode("utf-8"), capture_output=True, timeout=TIMEOUT, check=False,
        )
        data = json.loads(proc.stdout.decode("utf-8-sig"))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return [Unit(unsupported=f"PowerShell parser failed: {type(exc).__name__}")]
    return [_unit(u) for u in _list(data)]

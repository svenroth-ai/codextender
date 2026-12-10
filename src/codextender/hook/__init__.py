"""Permission hook for Codextender sessions in dontAsk mode."""

from __future__ import annotations

import os
from collections.abc import Mapping

from . import bash, powershell
from .policy import Policy
from .rules import decide
from .verdict import Ctx, Decision


def evaluate(command: str, shell: str, cwd: str, policy: Policy | None = None,
             env: Mapping[str, str] | None = None, root: str | None = None) -> Decision:
    """Judge one command line. `shell` is "bash" or "powershell". `cwd` is where the
    command runs; `root` is the session directory (default: `cwd`)."""
    ctx = Ctx(root=root or cwd, base=cwd, policy=policy or Policy(),
              env=env if env is not None else os.environ)
    units = powershell.parse(command) if shell == "powershell" else bash.parse(command)
    return decide(units, ctx)


__all__ = ["Decision", "Policy", "evaluate"]

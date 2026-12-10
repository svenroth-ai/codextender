"""Shell-neutral command model shared by the Bash and PowerShell parsers."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Word:
    """One argument. `text` is the best-effort literal, variables stay as `$name`."""

    text: str
    dynamic: bool = False  # contains an expansion whose value is unknown
    vars: tuple[str, ...] = ()  # referenced variables: "name" or "env:NAME"
    subs: tuple[list, ...] = ()  # nested substitutions, each a list[Unit]
    glob: bool = False  # unquoted wildcard characters


@dataclass
class Assign:
    name: str
    env: bool
    value: Word


@dataclass
class Redirect:
    op: str
    target: Word | None


@dataclass
class Unit:
    """One simple command, or an assignment when `argv` is empty."""

    argv: list[Word] = field(default_factory=list)
    assigns: list[Assign] = field(default_factory=list)
    redirects: list[Redirect] = field(default_factory=list)
    expr: Word | None = None  # a bare value expression such as (Get-Location).Path
    unsupported: str = ""  # reason; the unit cannot be judged

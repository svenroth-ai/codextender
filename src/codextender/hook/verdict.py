"""Verdicts and the evaluation context."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from .policy import Policy

_RANK = {"allow": 0, "unknown": 1, "deny": 2}


@dataclass
class Decision:
    verdict: str = "allow"
    reasons: list[str] = field(default_factory=list)

    def merge(self, other: Decision) -> Decision:
        if _RANK[other.verdict] > _RANK[self.verdict]:
            self.verdict = other.verdict
        self.reasons += other.reasons
        return self


def allow() -> Decision:
    return Decision("allow")


def deny(why: str) -> Decision:
    return Decision("deny", [why])


def unknown(why: str) -> Decision:
    return Decision("unknown", [why])


@dataclass
class Ctx:
    """`root` is the session directory (the worktree); `base` is where a relative
    path resolves right now (it moves with `cd`). `lost` means a `cd` we cannot
    follow happened, so later commands that depend on the directory are unknown."""

    root: str
    policy: Policy
    env: Mapping[str, str]
    base: str = ""
    lost: bool = False

    def __post_init__(self) -> None:
        if not self.base:
            self.base = self.root

    def fork(self) -> Ctx:
        return replace(self)

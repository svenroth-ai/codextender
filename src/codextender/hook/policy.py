"""Project policy: the optional JSON file that widens the built-in default."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .paths import norm, under

KEYS = {"version", "script_roots", "worktree_scripts", "root_variables", "assignments", "env_names"}
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class PolicyError(ValueError):
    pass


@dataclass
class Policy:
    script_roots: list[str] = field(default_factory=list)  # already expanded
    worktree_scripts: list[str] = field(default_factory=list)  # exact files, already expanded
    root_variables: list[str] = field(default_factory=list)
    assignments: list[str] = field(default_factory=list)
    env_names: list[str] = field(default_factory=list)


def _strings(data: dict, key: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise PolicyError(f"{key} must be a list of non-empty strings")
    return value


def _expand(root: str, cwd: str, env: Mapping[str, str]) -> str | None:
    def repl(m: re.Match) -> str:
        token = m.group(1)
        if token == "CWD":
            return cwd
        if token == "HOME":
            return env.get("USERPROFILE") or env.get("HOME") or str(Path.home())
        if token.startswith("ENV:"):
            value = env.get(token[4:])
            if not value:
                raise KeyError(token)
            return value
        raise PolicyError(f"unknown placeholder ${{{token}}} in script_roots")

    try:
        return re.sub(r"\$\{([^}]+)\}", repl, root)
    except KeyError:
        return None  # unset variable: the root is dropped


def load_policy(path: str | os.PathLike, cwd: str, env: Mapping[str, str]) -> Policy:
    """Load a policy file. A missing file is the default policy; a bad one raises."""
    p = Path(path)
    if not p.is_file():
        return Policy()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PolicyError(f"cannot read policy: {exc}") from exc
    if not isinstance(data, dict):
        raise PolicyError("policy must be a JSON object")
    if data.get("version") != 1:
        raise PolicyError("version must be 1")
    unknown = set(data) - KEYS
    if unknown:
        raise PolicyError(f"unknown keys: {sorted(unknown)}")
    roots = [r for r in (_expand(x, cwd, env) for x in _strings(data, "script_roots")) if r]
    for root in roots:
        if under(norm(root, cwd), norm(cwd, cwd)):
            raise PolicyError(f"script root {root} is inside the worktree; roots must lie outside it")
    exact = [r for r in (_expand(x, cwd, env) for x in _strings(data, "worktree_scripts")) if r]
    if any(re.search(r"[*?\[]", e) for e in exact):
        raise PolicyError("worktree_scripts takes exact file paths, no wildcards")
    out = Policy(
        script_roots=roots,
        worktree_scripts=exact,
        root_variables=_strings(data, "root_variables"),
        assignments=_strings(data, "assignments"),
        env_names=_strings(data, "env_names"),
    )
    for key in ("root_variables", "assignments", "env_names"):
        for name in getattr(out, key):
            if not _NAME.match(name):
                raise PolicyError(f"{key}: {name!r} is not an exact variable name")
    return out

"""The Claude Code settings file Codextender ships.

`claude-settings.json` is a template: the hook command carries a `{{PYTHON}}`
placeholder. `render()` fills in the interpreter that runs this package, so
the hook finds `codextender` however it was installed (pip, npx venv), and
writes the result to `~/.codextender/claude-settings.json`.
"""

from __future__ import annotations

import sys
from pathlib import Path

TEMPLATE_PATH = Path(__file__).with_name("claude-settings.json")


def rendered_path() -> Path:
    return Path.home() / ".codextender" / "claude-settings.json"


def render(python: str | None = None) -> Path:
    exe = (python or sys.executable).replace("\\", "/")
    text = TEMPLATE_PATH.read_text(encoding="utf-8").replace("{{PYTHON}}", f'\\"{exe}\\"')
    out = rendered_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.exists() or out.read_text(encoding="utf-8") != text:
        out.write_text(text, encoding="utf-8", newline="\n")
    return out

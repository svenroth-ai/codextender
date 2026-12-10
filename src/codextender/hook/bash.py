"""Bash tokeniser: command line -> list of Unit. Anything it cannot judge is `unsupported`."""

from __future__ import annotations

import re

from .model import Assign, Redirect, Unit, Word

_RESERVED = {"if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done",
             "case", "esac", "function", "select", "{", "}", "!", "[[", "coproc"}
_REDIR = re.compile(r"(\d*)(&>>|&>|>>|>&|>\||<<<|<<-|<<|<&|<>|>|<)")
_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
_VAR = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)[^}]*\}|([A-Za-z_][A-Za-z0-9_]*))")
_MAX_DEPTH = 8


class _Unsupported(Exception):
    pass


def parse(command: str, _depth: int = 0) -> list[Unit]:
    if _depth > _MAX_DEPTH:
        return [Unit(unsupported="nesting too deep")]
    try:
        tokens = _tokenize(command, _depth)
    except _Unsupported as exc:
        return [Unit(unsupported=str(exc))]
    return _group(tokens)


def _heredoc_end(s: str, i: int, delim: str, strip_tabs: bool) -> int:
    """Index after the heredoc body whose first line starts at s[i]."""
    pos = i
    while pos <= len(s):
        nl = s.find("\n", pos)
        line = s[pos:nl if nl != -1 else len(s)]
        if (line.lstrip("\t") if strip_tabs else line) == delim:
            return nl + 1 if nl != -1 else len(s)
        if nl == -1:
            break
        pos = nl + 1
    raise _Unsupported("unterminated heredoc")


def _read_delim(s: str, i: int) -> tuple[str, bool, int]:
    """Heredoc delimiter at s[i:]: (text, quoted, next index)."""
    while i < len(s) and s[i] in " \t":
        i += 1
    quoted = False
    out = []
    while i < len(s) and s[i] not in " \t\n;|&<>()":
        c = s[i]
        if c in "'\"":
            j = s.find(c, i + 1)
            if j == -1:
                raise _Unsupported("bad heredoc delimiter")
            out.append(s[i + 1:j])
            quoted = True
            i = j + 1
            continue
        if c == "\\":
            quoted = True
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out), quoted, i


def _find_close(s: str, i: int, opener: str) -> int:
    """Index of the `)` (or closing backtick) matching the opener at s[i-1]."""
    depth = 1
    n = len(s)
    while i < n:
        c = s[i]
        if opener == "`":
            if c == "\\":
                i += 2
                continue
            if c == "`":
                return i
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j == -1:
                break
            i = j + 1
            continue
        if c == '"':
            i = _skip_dq(s, i + 1)
            continue
        m = re.compile(r"<<(-?)").match(s, i)
        if m and not s.startswith("<<<", i):
            delim, _, j = _read_delim(s, m.end())
            nl = s.find("\n", j)
            if nl == -1:
                break
            i = _heredoc_end(s, nl + 1, delim, bool(m.group(1)))
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise _Unsupported("unterminated substitution")


def _skip_dq(s: str, i: int) -> int:
    """Index after the closing quote of a double-quoted string starting at s[i]."""
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i + 1
        if s.startswith("$(", i):
            i = _find_close(s, i + 2, "(") + 1
            continue
        if c == "`":
            i = _find_close(s, i + 1, "`") + 1
            continue
        i += 1
    raise _Unsupported("unterminated quote")


class _Scan:
    def __init__(self, s: str, depth: int):
        self.s, self.depth = s, depth
        self.pending: list[tuple[Redirect, str, bool, bool]] = []  # heredocs awaiting body

    def sub(self, inner: str) -> list[Unit]:
        return parse(inner, self.depth + 1)


def _tokenize(s: str, depth: int) -> list:
    sc = _Scan(s, depth)
    toks: list = []
    i, n = 0, len(s)
    heredocs: list[tuple[Redirect, str, bool, bool]] = []
    while i < n:
        c = s[i]
        if c in " \t":
            i += 1
            continue
        if c == "\n":
            toks.append(("op", ";"))
            i += 1
            for redir, delim, strip, quoted in heredocs:
                end = _heredoc_end(s, i, delim, strip)
                body = s[i:end]
                if not quoted and ("$(" in body or "`" in body):
                    raise _Unsupported("heredoc with substitution")
                if not quoted and redir.target is not None:
                    names = tuple(m.group(1) or m.group(2) for m in _VAR.finditer(body))
                    redir.target.vars = redir.target.vars + names
                i = end
            heredocs = []
            continue
        if c == "#" and (not toks or toks[-1][0] == "op"):
            while i < n and s[i] != "\n":
                i += 1
            continue
        if c == "\\" and s.startswith("\\\n", i):
            i += 2
            continue
        if s.startswith("&&", i) or s.startswith("||", i):
            toks.append(("op", s[i:i + 2]))
            i += 2
            continue
        if c == "|":
            if s.startswith("|&", i):
                raise _Unsupported("|& pipe")
            toks.append(("op", "|"))
            i += 1
            continue
        if c == ";":
            if s.startswith(";;", i) or s.startswith(";&", i):
                raise _Unsupported("case terminator")
            toks.append(("op", ";"))
            i += 1
            continue
        if c == "&" and not s.startswith("&>", i):
            raise _Unsupported("background job")
        if c in "()":
            raise _Unsupported("subshell or grouping")
        m = _REDIR.match(s, i)
        if m and (m.group(1) == "" or i == 0 or s[i - 1] in " \t\n;|&("):
            op = m.group(2)
            i = m.end()
            if op in ("<<", "<<-"):
                delim, quoted, i = _read_delim(s, i)
                r = Redirect(op, Word(delim))
                heredocs.append((r, delim, op == "<<-", quoted))
                toks.append(("redir", r))
                continue
            if op in (">&", "<&") and i < n and (s[i].isdigit() or s[i] == "-"):
                j = i
                while j < n and (s[j].isdigit() or s[j] == "-"):
                    j += 1
                toks.append(("redir", Redirect(op, Word(s[i:j]))))
                i = j
                continue
            while i < n and s[i] in " \t":
                i += 1
            word, i = _read_word(sc, i)
            toks.append(("redir", Redirect(op, word)))
            continue
        word, i = _read_word(sc, i)
        toks.append(("word", word))
    if heredocs:
        raise _Unsupported("heredoc without body")
    return toks


def _read_word(sc: _Scan, i: int) -> tuple[Word, int]:
    s, n = sc.s, len(sc.s)
    text: list[str] = []
    vars_: list[str] = []
    subs: list = []
    dynamic = glob = False
    start = i
    while i < n:
        c = s[i]
        if c in " \t\n;|&<>()":
            break
        if c == "\\":
            if i + 1 < n and s[i + 1] != "\n":
                text.append(s[i + 1])
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j == -1:
                raise _Unsupported("unterminated quote")
            text.append(s[i + 1:j])
            i = j + 1
            continue
        if c == '"':
            end = _skip_dq(s, i + 1)
            body = s[i + 1:end - 1]
            t, v, sb, dy = _expand(sc, body)
            text.append(t)
            vars_ += v
            subs += sb
            dynamic = dynamic or dy
            i = end
            continue
        if c == "$" and s.startswith("$'", i):
            j = s.find("'", i + 2)
            if j == -1:
                raise _Unsupported("unterminated quote")
            text.append(s[i + 2:j])
            dynamic = True
            i = j + 1
            continue
        if c in "$`":
            j = i
            t, v, sb, dy, j = _expansion(sc, i)
            text.append(t)
            vars_ += v
            subs += sb
            dynamic = dynamic or dy
            i = j
            continue
        if c in "*?[":
            glob = True
        if c == "{":
            dynamic = True  # brace expansion
        text.append(c)
        i += 1
    if i == start:
        raise _Unsupported("unparsable token")
    return Word("".join(text), dynamic, tuple(vars_), tuple(subs), glob), i


def _expansion(sc: _Scan, i: int):
    """Expansion at s[i] (`$...` or backtick): text, vars, subs, dynamic, next index."""
    s = sc.s
    if s.startswith("$((", i):
        raise _Unsupported("arithmetic expansion")
    if s.startswith("$(", i):
        j = _find_close(s, i + 2, "(")
        return "", [], [sc.sub(s[i + 2:j])], True, j + 1
    if s[i] == "`":
        j = _find_close(s, i + 1, "`")
        return "", [], [sc.sub(s[i + 1:j])], True, j + 1
    m = _VAR.match(s, i)
    if m:
        name = m.group(1) or m.group(2)
        if m.group(1) and not s[i:m.end()].endswith(name + "}"):
            raise _Unsupported("parameter expansion")
        return s[i:m.end()], [name], [], True, m.end()
    if s.startswith("${", i):
        raise _Unsupported("parameter expansion")
    if i + 1 < len(s) and s[i + 1] in "?$!#@*0123456789-":
        return s[i:i + 2], [], [], True, i + 2
    return "$", [], [], False, i + 1


def _expand(sc: _Scan, body: str):
    """Expansions inside a double-quoted body."""
    inner = _Scan(body, sc.depth)
    text, vars_, subs, dynamic = [], [], [], False
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            text.append(body[i + 1] if body[i + 1] in '"\\$`' else body[i:i + 2])
            i += 2
            continue
        if c in "$`":
            t, v, sb, dy, i = _expansion(inner, i)
            text.append(t)
            vars_ += v
            subs += sb
            dynamic = dynamic or dy
            continue
        text.append(c)
        i += 1
    return "".join(text), vars_, subs, dynamic


def _group(tokens: list) -> list[Unit]:
    units: list[Unit] = []
    cur = Unit()
    for kind, val in tokens:
        if kind == "op":
            _close(cur, units)
            cur = Unit()
        elif kind == "redir":
            cur.redirects.append(val)
        else:
            m = _ASSIGN.match(val.text)
            if not cur.argv and m and not val.glob:
                cur.assigns.append(Assign(m.group(1), False, Word(
                    val.text[m.end():], val.dynamic, val.vars, val.subs)))
            else:
                cur.argv.append(val)
    _close(cur, units)
    return units


def _close(unit: Unit, units: list[Unit]) -> None:
    if not (unit.argv or unit.assigns or unit.redirects):
        return
    if unit.argv:
        for a in unit.assigns:
            a.env = True
        first = unit.argv[0].text
        if not unit.argv[0].dynamic and first in _RESERVED:
            unit = Unit(unsupported=f"shell keyword {first!r}")
    units.append(unit)

"""Decision rules: Unit list -> allow / deny / unknown.

This is a control, not protection: it decides by an allow list of exact command
forms, denies a short list of known-bad forms with a reason, and treats
everything else as unknown (denied and logged). Order of strength: deny >
unknown > allow. A command is allowed only if every sub-command is.
"""

from __future__ import annotations

import posixpath
import re

from . import gitrules
from .model import Unit, Word
from .paths import (
    SECRET_VAR,
    glob_hits_secret,
    is_claude_dir,
    is_control_file,
    is_secret_text,
    norm,
    nt,
    under,
)
from .verdict import Ctx, Decision, allow, deny, unknown

_ALIAS = {
    "ri": "remove-item", "del": "remove-item", "erase": "remove-item", "rd": "remove-item",
    "gc": "get-content", "type": "get-content", "gci": "get-childitem", "dir": "get-childitem",
    "sl": "set-location", "chdir": "set-location", "cpi": "copy-item", "copy": "copy-item",
    "mi": "move-item", "move": "move-item", "sc": "set-content", "ac": "add-content",
    "ni": "new-item", "md": "mkdir", "sls": "select-string", "iex": "invoke-expression",
    "saps": "start-process", "start": "start-process", "gl": "get-location", "gi": "get-item",
    "echo": "write-output", "write": "write-output", "gcm": "get-command", "rvpa": "resolve-path",
    "select": "select-object", "measure": "measure-object", "fl": "format-list",
    "ft": "format-table", "ren": "rename-item",
}
# Commands that only read or print. Flags that run a program are in _reader_flags.
_READERS = {
    "ls", "get-childitem", "cat", "get-content", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg",
    "select-string", "findstr", "test-path", "resolve-path", "get-location", "pwd", "split-path",
    "join-path", "basename", "dirname", "realpath", "which", "get-command", "write-output",
    "write-host", "printf", "true", "false", "date", "get-date", "measure-object", "select-object",
    "sort-object", "format-list", "format-table", "out-string", "convertto-json", "convertfrom-json",
    "get-item", "diff", "compare-object", "hostname", "whoami", "out-null", "write-error",
    "write-verbose", "get-unique", "group-object", "test", "[",
}
_CD = {"cd", "set-location", "pushd", "popd"}
_WRITERS = {"cp", "mv", "copy-item", "move-item", "mkdir", "new-item", "touch", "set-content",
            "add-content", "out-file", "tee", "tee-object", "rm", "remove-item", "rmdir", "unlink",
            "rename-item", "clear-content"}
_COPIERS = {"cp", "mv", "copy-item", "move-item"}
_RM = {"rm", "remove-item", "rmdir", "unlink"}
_PUBLISH = {("npm", "publish"), ("npm", "unpublish"), ("pnpm", "publish"), ("yarn", "publish"),
            ("twine", "upload"), ("uv", "publish"), ("cargo", "publish"), ("docker", "push"),
            ("gem", "push"), ("poetry", "publish"), ("hatch", "publish"), ("flit", "publish"),
            ("vsce", "publish"), ("ovsx", "publish"), ("npm", "deploy")}
_PY_TOOLS = {"pytest", "ruff", "pyright", "mypy", "black", "isort", "coverage", "diff-cover",
             "flake8", "pylint", "bandit", "pre-commit"}
_NPX_TOOLS = {"vitest", "oxlint", "playwright", "tsc", "eslint", "prettier", "jest"}
_NPM_RUN = {"test", "build", "lint", "typecheck", "dev", "format", "check", "e2e", "start",
            "test:unit", "test:e2e", "lint:fix", "preview"}
_PY_MODULES = {"pytest", "unittest", "ruff", "pyright", "mypy", "build", "black"}
_FIND_OK = {"-name", "-iname", "-type", "-maxdepth", "-mindepth", "-path", "-ipath", "-not", "-o", "-a",
            "-print", "-newer", "-size", "-mtime", "-empty", "-regex"}
_CURL_OK = {"-s", "-S", "-f", "-sS", "-sf", "-fs", "-sSf", "-fsS", "-Ss", "-L", "-I", "-i", "-v",
            "--silent", "--show-error", "--fail", "--location", "--head", "--include", "--verbose"}
_UV_VALUE_OPTS = {"--python", "-p", "--project", "--directory", "--extra", "--group", "--env-file",
                  "--index", "--index-url", "--no-group", "--only-group", "--package", "-w"}


def _name(w: Word) -> str:
    n = re.split(r"[\\/]", w.text.strip("\"'"))[-1].lower()
    n = re.sub(r"\.(exe|cmd|bat|ps1)$", "", n)
    return _ALIAS.get(n, n)


def _is_flag(t: str) -> bool:
    return t.startswith("-") and len(t) > 1


def _abs(t: str) -> bool:
    return bool(re.match(r"^([A-Za-z]:)?[/\\]", t))


def _recursive_flag(t: str) -> bool:
    low = t.lower()
    if low == "/s" or gitrules.long_prefix(low, ("--recursive",)):
        return True
    if re.fullmatch(r"-[rRfdivIx]*[rR][rRfdivIx]*", t):
        return True  # -r -R -rf -fR
    return low.startswith("-") and len(low) >= 2 and "recurse".startswith(low[1:])  # PowerShell -Rec


# ---------------------------------------------------------------- tools


def _gh(args: list[Word]) -> Decision:
    texts = [w.text for w in args]
    pos = [t for t in texts if not _is_flag(t)]
    if "--admin" in texts:
        return deny("gh --admin bypasses branch protection")
    group = pos[0] if pos else ""
    verb = pos[1] if len(pos) > 1 else ""
    if group == "pr":
        if verb == "merge":
            return deny("gh pr merge")
        ok = ("view", "checks", "list", "diff", "status", "create", "edit", "comment", "ready", "checkout")
        return allow() if verb in ok else unknown(f"gh pr {verb}")
    if group == "repo":
        if verb == "delete":
            return deny("gh repo delete")
        return allow() if verb in ("view", "list") else unknown(f"gh repo {verb}")
    if group == "release":
        return deny("gh release publishes")
    if group == "workflow":
        if verb == "run":
            return deny("gh workflow run can publish")
        return allow() if verb in ("list", "view") else unknown(f"gh workflow {verb}")
    if group == "run":
        return allow() if verb in ("view", "list", "watch") else unknown(f"gh run {verb}")
    if group == "issue":
        return allow() if verb in ("view", "list", "status") else unknown(f"gh issue {verb}")
    if group == "auth":
        if any(t == "-t" or gitrules.long_prefix(t, ("--show-token",)) for t in texts):
            return deny("gh auth status prints the token")
        return allow() if verb == "status" else unknown("gh auth")
    if group == "search":
        return allow()
    if group == "api":
        method = "GET"
        for i, t in enumerate(texts):
            if t in ("-X", "--method") and i + 1 < len(texts):
                method = texts[i + 1].upper()
            elif t.upper().startswith("-X") and len(t) > 2:
                method = t[2:].upper()
            elif t.startswith("--method="):
                method = t.split("=", 1)[1].upper()
            elif t in ("-f", "-F", "--field", "--raw-field", "--input") or t.startswith(
                    ("--field=", "--raw-field=", "--input=")):
                return unknown("gh api with a request body")
        return allow() if method == "GET" else unknown(f"gh api {method}")
    return unknown(f"gh {group}")


def _script(w: Word, ctx: Ctx) -> Decision:
    """A script must lie below a trusted root and outside the worktree."""
    text = w.text
    if w.subs:
        return unknown("script path built from a substitution")
    if w.dynamic:
        m = re.match(r"^\$\{?(?:env:)?([A-Za-z_]\w*)\}?([/\\].*)$", text)
        if not m or "$" in m.group(2) or "`" in m.group(2):
            return unknown("script path with an unknown variable")
        name = m.group(1)
        if name not in ctx.policy.root_variables:
            return unknown(f"variable {name} is not a root variable")
        value = ctx.env.get(name) or (ctx.env.get(name.upper()) if nt() else None)
        if not value:
            return unknown(f"variable {name} is not set")
        text = value + m.group(2)
    elif ctx.lost and not _abs(text):
        return unknown("relative script path after an untracked cd")
    path = norm(text, ctx.base)
    if path in {norm(s, ctx.root) for s in ctx.policy.worktree_scripts}:
        return allow()
    if not any(under(path, r) for r in ctx.policy.script_roots):
        return unknown("script outside the trusted roots")
    if under(path, ctx.root):
        return unknown("script inside the worktree")
    return allow()


def _python_args(args: list[Word], ctx: Ctx) -> Decision:
    i = 0
    while i < len(args) and _is_flag(args[i].text):
        t = args[i].text
        if t == "-m" and i + 1 < len(args):
            return allow() if args[i + 1].text in _PY_MODULES else unknown(f"python -m {args[i + 1].text}")
        if t in ("-c", "-"):
            return unknown("python runs inline code")
        i += 2 if t in ("-X", "-W") else 1
    if i >= len(args):
        return unknown("python without a script")
    return _script(args[i], ctx)


def _pytest_args(args: list[Word]) -> Decision:
    for w in args:
        if w.text == "-p" or (w.text.startswith("-p") and not w.text.startswith("--") and len(w.text) > 2):
            return unknown("pytest -p loads a plugin")
    return allow()


def _uv(args: list[Word], ctx: Ctx) -> Decision:
    texts = [w.text for w in args]
    pos = [t for t in texts if not _is_flag(t)]
    if not pos:
        return unknown("uv without a command")
    if pos[0] == "publish":
        return deny("uv publish")
    if pos[0] in ("sync", "build", "lock", "tree", "version"):
        return allow()
    if pos[0] != "run":
        return unknown(f"uv {pos[0]}")
    if any(t.startswith("--with") for t in texts):
        return unknown("uv run --with installs a package")
    i = texts.index("run") + 1
    while i < len(args):
        t = args[i].text
        if t == "--":
            i += 1
            break
        if _is_flag(t):
            i += 2 if t in _UV_VALUE_OPTS else 1
            continue
        break
    if i >= len(args):
        return unknown("uv run without a target")
    target = args[i]
    name = _name(target)
    if name == "pytest":
        return _pytest_args(args[i + 1:])
    if name in _PY_TOOLS:
        return allow()
    if name in ("python", "python3", "py"):
        return _python_args(args[i + 1:], ctx)
    if re.search(r"\.(py|pyw)$", target.text, re.IGNORECASE) or target.dynamic:
        return _script(target, ctx)
    return unknown(f"uv run {target.text}")


def _npm(name: str, args: list[Word]) -> Decision:
    flags = [w.text for w in args if _is_flag(w.text)]
    pos = [w.text for w in args if not _is_flag(w.text)]
    verb = pos[0] if pos else ""
    if verb in ("publish", "unpublish", "deploy", "login", "adduser", "token", "owner", "access", "dist-tag"):
        return deny(f"{name} {verb}")
    if any(f in ("-g", "--global", "--prefix") or f.startswith("--prefix=") for f in flags):
        return unknown(f"{name} outside the project")
    if verb in ("run", "run-script") and len(pos) > 1:
        return allow() if pos[1] in _NPM_RUN else unknown(f"{name} run {pos[1]}")
    if verb in ("install", "i", "add") and len(pos) > 1:
        return unknown(f"{name} {verb} adds a package")
    if verb in ("test", "t", "ci", "install", "i", "ls", "outdated", "audit", "start", "build", "lint"):
        return allow()
    return unknown(f"{name} {verb}")


def _curl(args: list[Word]) -> Decision:
    urls = []
    for w in args:
        t = w.text
        if _is_flag(t):
            if t not in _CURL_OK:
                return unknown(f"curl option {t}")
        else:
            urls.append(t)
    if urls and all(re.match(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(/|$)", u) for u in urls):
        return allow()
    return unknown("curl to a non-local address")


def _find(args: list[Word]) -> Decision:
    for w in args:
        if _is_flag(w.text) and w.text not in _FIND_OK:
            return unknown(f"find predicate {w.text}")
    return allow()


def _reader_flags(name: str, args: list[Word]) -> Decision:
    if name in ("grep", "egrep", "fgrep"):
        texts = [w.text for w in args]
        recursive = any(t in ("-R", "--recursive", "--dereference-recursive") or
                        (re.fullmatch(r"-[a-zA-Z]+", t) and ("r" in t[1:] or "R" in t[1:])) for t in texts)
        if recursive and not any(t.startswith("--exclude=.env") for t in texts):
            return unknown("grep -r reads .env files; use rg or add --exclude=.env*")
    if name in ("rg", "grep", "egrep", "fgrep"):
        for w in args:
            if re.match(r"^--(pre|hostname-bin|pre-glob)\b", w.text):
                return unknown(f"{name} {w.text} runs a program")
    return allow()


def _composed_targets(name: str, args: list[Word]) -> list[str]:
    """Targets built from two arguments: New-Item -Path d -Name f, Rename-Item p -NewName n."""
    if name not in ("new-item", "rename-item"):
        return []
    params: dict[str, str] = {}
    pos: list[str] = []
    i = 0
    while i < len(args):
        t = args[i].text
        if t.startswith("-") and i + 1 < len(args) and t.lower() in ("-path", "-literalpath", "-name", "-newname"):
            params[t.lower()] = args[i + 1].text
            i += 2
        elif _is_flag(t):
            i += 1
        else:
            pos.append(t)
            i += 1
    path = params.get("-path") or params.get("-literalpath") or (pos[0] if pos else "")
    if name == "new-item":
        child = params.get("-name") or (pos[1] if len(pos) > 1 else "")
        return [path.rstrip("/\\") + "/" + child] if path and child else []
    new = params.get("-newname") or (pos[1] if len(pos) > 1 else "")
    return [posixpath.dirname(path.replace("\\", "/")) + "/" + new] if path and new else []


def _writer(name: str, args: list[Word], ctx: Ctx) -> Decision:
    texts = [w.text for w in args]
    if name in _RM and any(_recursive_flag(t) for t in texts):
        return deny("recursive delete")
    out = allow()
    if name in _COPIERS and any(t.startswith("--target-directory") or
                                (t.startswith("-t") and not t.startswith("--")) for t in texts):
        return unknown(f"{name} with a target-directory option")
    for target in _composed_targets(name, args):
        if is_control_file(target) or is_claude_dir(norm(target, ctx.base)):
            return deny("write to a policy or settings file")
    for w in args:
        t = w.text
        if _is_flag(t) or (name in _RM and re.fullmatch(r"/[a-zA-Z]", t)):
            continue
        if w.dynamic or w.subs or w.glob:
            out.merge(unknown("write target is dynamic or a wildcard"))
            continue
        if ctx.lost and not _abs(t):
            out.merge(unknown("relative write target after an untracked cd"))
            continue
        p = norm(t, ctx.base)
        if is_control_file(t) or is_control_file(p):
            return deny("write to a policy or settings file")
        if name in _COPIERS and is_claude_dir(p):
            return deny("copy into the .claude directory")
        if "/.git/" in p + "/" and not p.endswith("/.gitignore"):
            return deny("write inside .git")
        if not under(p, ctx.root):
            out.merge(unknown("write outside the working directory"))
    return out


# ---------------------------------------------------------------- units


def _word(w: Word, ctx: Ctx) -> Decision:
    out = allow()
    if any(SECRET_VAR.search(v.removeprefix("env:")) for v in w.vars):
        out.merge(deny("reads a secret-looking variable"))
    if is_secret_text(w.text) or (w.glob and glob_hits_secret(w.text)):
        out.merge(deny(f"secret path {w.text}"))
    for group in w.subs:
        out.merge(decide(group, ctx))
        if any(u.argv and _name(u.argv[0]) in _CD for u in group):
            ctx.lost = True  # in PowerShell a cd in $( ) or ( ) stays in effect
    return out


def _constant(w: Word) -> bool:
    return not w.dynamic and not w.subs and not w.vars


def _assign(u: Unit, ctx: Ctx) -> Decision:
    out = allow()
    for a in u.assigns:
        names = ctx.policy.env_names if a.env else ctx.policy.assignments
        listed = any((n.casefold() == a.name.casefold()) if nt() else n == a.name for n in names)
        if not listed:
            out.merge(unknown(f"assignment to {'environment variable ' if a.env else ''}{a.name} is not allowed"))
        elif not _constant(a.value):
            out.merge(unknown(f"{a.name} is assigned a non-constant value"))
        else:
            out.merge(_word(a.value, ctx))
    return out


def _redirects(u: Unit, ctx: Ctx) -> Decision:
    out = allow()
    for r in u.redirects:
        if r.target is None:
            continue
        out.merge(_word(r.target, ctx))
        if r.op in ("<", "<<", "<<<", "<<-", "<&", ">&"):
            continue
        t = r.target.text
        if t.lower() in ("/dev/null", "nul", "$null"):
            continue
        if r.target.dynamic or r.target.subs or r.target.glob:
            out.merge(unknown("redirect to a dynamic target"))
            continue
        if ctx.lost and not _abs(t):
            out.merge(unknown("relative redirect after an untracked cd"))
            continue
        p = norm(t, ctx.base)
        if is_control_file(t) or is_control_file(p):
            return deny("write to a policy or settings file")
        if "/.git/" in p + "/" or not under(p, ctx.root):
            out.merge(unknown("redirect outside the working directory"))
    return out


def _command(u: Unit, ctx: Ctx) -> Decision:
    head = u.argv[0]
    if head.dynamic or head.subs:
        return unknown("command name is dynamic")
    name = _name(head)
    args = u.argv[1:]
    texts = [w.text for w in args]
    pos = [t for t in texts if not _is_flag(t)]

    for tool, verb in _PUBLISH:
        if name == tool and verb in pos[:2]:
            return deny(f"{name} {verb} publishes")
    if (name in ("printenv", "env") and not any("=" in t for t in texts)) or (name == "set" and not texts):
        return deny("prints the environment")
    if name in ("get-childitem", "get-item", "get-content", "ls", "get-itemproperty") and any(
            re.match(r"^env:", t, re.IGNORECASE) for t in texts):
        return deny("reads the environment drive")
    if any(w.dynamic and "{" in w.text and "$" not in w.text for w in args):
        return unknown("brace expansion in an argument")

    control = any(is_control_file(t) for t in texts)

    if name == "git":
        verdict, sub = gitrules.decide(args, ctx)
        if verdict.verdict == "allow" and control and sub not in gitrules.CONTROL_OK:
            return deny("git touches a policy or settings file")
        return verdict
    if name == "gh":
        return _gh(args)
    if name == "uvx":
        tool = re.sub(r"@.*$", "", pos[0]) if pos else ""
        return allow() if tool in _PY_TOOLS else unknown(f"uvx {tool}")
    if name == "uv":
        return _uv(args, ctx)
    if name in ("python", "python3", "py"):
        return _python_args(args, ctx)
    if name in ("npm", "pnpm", "yarn"):
        return _npm(name, args)
    if name == "npx":
        if any(t in ("-p", "--package") or t.startswith("--package=") for t in texts):
            return unknown("npx --package installs a package")
        tool = re.sub(r"@.*$", "", pos[0]) if pos else ""
        return allow() if tool in _NPX_TOOLS else unknown(f"npx {tool}")
    if name == "pytest":
        return deny("write to a policy or settings file") if control else _pytest_args(args)
    if name in ("ruff", "pyright", "mypy", "tsc", "vitest", "oxlint"):
        return deny("write to a policy or settings file") if control else allow()
    if name == "make":
        if any(t in ("-f", "--file", "-C", "--directory", "--makefile") or t.startswith(("--file=", "-f"))
               for t in texts):
            return unknown("make with another makefile")
        return allow()
    if name in ("bash", "sh") and pos and not any(t in ("-c", "-lc") for t in texts):
        return _script(args[texts.index(pos[0])], ctx)
    if name == "curl":
        return _curl(args)
    if name in _CD:
        return allow()
    if name == "find":
        return _find(args)
    if name in _WRITERS:
        return _writer(name, args, ctx)
    if name in _READERS:
        return _reader_flags(name, args)
    if head.text.startswith(("./", ".\\")):
        return _script(head, ctx)
    return unknown(f"command {name}")


def _track_cd(u: Unit, ctx: Ctx) -> None:
    """Follow `cd` so later relative paths and `git push` use the right directory."""
    if not u.argv or u.unsupported:
        return
    name = _name(u.argv[0])
    if name not in _CD:
        return
    args = [w for w in u.argv[1:] if not _is_flag(w.text)]
    if name == "popd" or (args and (args[0].dynamic or args[0].subs or args[0].text == "-")):
        ctx.lost = True
        return
    ctx.base = norm(args[0].text if args else "~", ctx.base)


def _unit(u: Unit, ctx: Ctx) -> Decision:
    if u.unsupported:
        return unknown(u.unsupported)
    out = allow()
    for w in u.argv:
        out.merge(_word(w, ctx))
    if u.expr is not None:
        out.merge(_word(u.expr, ctx))
    out.merge(_redirects(u, ctx))
    if u.assigns:
        out.merge(_assign(u, ctx))
    if u.argv:
        out.merge(_command(u, ctx))
    return out


def decide(units: list[Unit], ctx: Ctx) -> Decision:
    if not units:
        return unknown("empty command")
    ctx = ctx.fork()
    out = allow()
    for u in units:
        out.merge(_unit(u, ctx))
        _track_cd(u, ctx)
    return out

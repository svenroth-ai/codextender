"""Decision rules: Unit list -> allow / deny / unknown.

Order of strength: deny > unknown > allow. A command is allowed only if every
sub-command is. `unknown` is denied by the hook and logged for review.
"""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field

from .model import Unit, Word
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
    cwd: str
    policy: Policy
    env: Mapping[str, str]


# ---------------------------------------------------------------- paths


def _nt() -> bool:
    return os.name == "nt"


def norm(path: str, cwd: str) -> str:
    p = path.strip().strip("\"'")
    if p.startswith("~"):
        home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
        p = home + p[1:]
    p = p.replace("\\", "/")
    if _nt():
        m = re.match(r"^/([A-Za-z])/", p)
        if m:
            p = f"{m.group(1)}:/" + p[3:]
    if not (p.startswith("/") or re.match(r"^[A-Za-z]:/", p)):
        p = cwd.replace("\\", "/").rstrip("/") + "/" + p
    p = posixpath.normpath(p)
    return p.lower() if _nt() else p


def under(path: str, root: str) -> bool:
    root = root.replace("\\", "/").rstrip("/")
    root = root.lower() if _nt() else root
    return path == root or path.startswith(root + "/")


# ---------------------------------------------------------------- secrets and protected files

_SECRET_BASENAME = re.compile(
    r"^(\.env|\.env\.(?!example$|sample$|template$|dist$).+|.+\.(pem|key|p12|pfx|jks|keystore|ppk)"
    r"|id_(rsa|dsa|ecdsa|ed25519)|\.(npmrc|pypirc|netrc|git-credentials|pgpass)"
    r"|credentials(\.json)?|\.credentials\.json|secrets?(\.(json|ya?ml|env|txt|toml))?"
    r"|service-account.*\.json|auth\.json)$",
    re.IGNORECASE,
)
_SECRET_SEGMENT = {".ssh", ".aws", ".gnupg", ".kube", ".azure", ".gcloud", ".codex", "secrets"}
_SECRET_VAR = re.compile(r"(TOKEN|SECRET|PASSW(OR)?D|API_?KEY|AUTH|CREDENTIAL|PRIVATE|SESSION_KEY)", re.IGNORECASE)


def is_secret_text(text: str) -> bool:
    t = text.strip().strip("\"'")
    if not t:
        return False
    for part in {t, t.split("=", 1)[-1]}:
        segs = [s for s in part.replace("\\", "/").split("/") if s]
        if segs and _SECRET_BASENAME.match(segs[-1]):
            return True
        if any(s.lower() in _SECRET_SEGMENT for s in segs):
            return True
    return False


def is_protected_text(text: str) -> bool:
    """Policy file, settings files and the shipped settings: never written by a command."""
    t = text.replace("\\", "/").strip("\"'").lower()
    return bool(re.search(r"(^|/)\.codextender(/|$)|(^|/)\.claude/settings[^/]*\.json$"
                          r"|(^|/)claude-settings\.json$|(^|/)\.git/(hooks|config)", t))


# ---------------------------------------------------------------- command tables

_ALIAS = {
    "ri": "remove-item", "del": "remove-item", "erase": "remove-item", "rd": "remove-item",
    "gc": "get-content", "type": "get-content", "gci": "get-childitem", "dir": "get-childitem",
    "sl": "set-location", "chdir": "set-location", "cpi": "copy-item", "copy": "copy-item",
    "mi": "move-item", "move": "move-item", "sc": "set-content", "ac": "add-content",
    "ni": "new-item", "md": "mkdir", "sls": "select-string", "iex": "invoke-expression",
    "saps": "start-process", "start": "start-process", "gl": "get-location", "gi": "get-item",
    "echo": "write-output", "write": "write-output", "gcm": "get-command", "rvpa": "resolve-path",
    "sort": "sort-object", "select": "select-object", "measure": "measure-object",
    "fl": "format-list", "ft": "format-table", "ren": "rename-item",
}
_READERS = {
    "ls", "get-childitem", "cat", "get-content", "head", "tail", "wc", "uniq", "grep", "egrep",
    "fgrep", "rg", "select-string", "findstr", "test-path", "resolve-path", "get-location", "pwd",
    "split-path", "join-path", "basename", "dirname", "realpath", "which", "where", "get-command",
    "write-output", "write-host", "printf", "true", "false", "date", "get-date", "measure-object",
    "select-object", "sort-object", "format-list", "format-table", "out-string", "convertto-json",
    "convertfrom-json", "jq", "get-item", "stat", "file", "diff", "compare-object", "tree",
    "get-filehash", "set-location", "pushd", "popd", "test", "[", "nl", "cut", "tr",
    "hostname", "whoami", "get-process", "get-itemproperty", "out-null", "write-error",
    "write-verbose", "format-hex", "get-unique", "group-object",
}
_WRITERS = {"cp", "mv", "copy-item", "move-item", "mkdir", "new-item", "touch", "set-content",
            "add-content", "out-file", "tee", "tee-object", "rm", "remove-item", "rmdir", "unlink",
            "rename-item", "clear-content"}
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
_PY_MODULES = {"pytest", "unittest", "ruff", "pyright", "mypy", "build", "coverage", "black"}


def _name(w: Word) -> str:
    n = re.split(r"[\\/]", w.text.strip("\"'"))[-1].lower()
    n = re.sub(r"\.(exe|cmd|bat|ps1)$", "", n)
    return _ALIAS.get(n, n)


def _is_flag(t: str) -> bool:
    return t.startswith("-") and len(t) > 1


def _recursive_flag(t: str) -> bool:
    low = t.lower()
    if low in ("--recursive", "/s"):
        return True
    # -r -R -rf -fR, and PowerShell's -Rec -Recurse
    return bool(re.fullmatch(r"-[a-z]*r[a-z]*", t, re.IGNORECASE))


# ---------------------------------------------------------------- git


def current_branch(directory: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", directory, "rev-parse", "--abbrev-ref", "HEAD"],
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    name = out.stdout.strip()
    return name if out.returncode == 0 and name else None


_GIT_READ = {"status", "diff", "log", "show", "rev-parse", "rev-list", "merge-base", "symbolic-ref",
             "ls-files", "ls-tree", "ls-remote", "blame", "describe", "shortlog", "grep", "cat-file",
             "check-ignore", "name-rev", "for-each-ref", "show-ref", "diff-tree", "diff-index",
             "fetch", "pull", "add", "commit", "cherry-pick", "revert", "merge", "version", "help"}
# Subcommands that may name a protected file without writing it.
_GIT_PROTECTED_OK = {"status", "diff", "log", "show", "rev-parse", "ls-files", "blame", "add",
                     "commit", "check-ignore", "cat-file", "grep", "shortlog", "diff-tree"}
_VERSION_TAG = re.compile(r"^v?\d+\.\d+")
_PROTECTED_BRANCH = {"main", "master"}


def _git(args: list[Word], ctx: Ctx) -> tuple[Decision, str]:
    directory = ctx.cwd
    dyn_dir = False
    i = 0
    while i < len(args):
        t = args[i].text
        if t == "-C" and i + 1 < len(args):
            dyn_dir = dyn_dir or args[i + 1].dynamic
            if not args[i + 1].dynamic:
                directory = norm(args[i + 1].text, directory)
            i += 2
        elif t == "-c" or (t.startswith("-c") and not t.startswith("--") and len(t) > 2):
            return deny("git -c injects configuration"), ""
        elif t in ("--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs"):
            i += 1
        elif t.startswith("-"):
            return unknown(f"git option {t}"), ""
        else:
            break
    if i >= len(args):
        return allow(), ""
    sub = args[i].text
    rest = args[i + 1:]
    texts = [w.text for w in rest]
    flags = [t for t in texts if _is_flag(t)]
    short = "".join(t[1:] for t in flags if not t.startswith("--"))

    def has(*names: str) -> bool:
        return any(t == n or t.startswith(n + "=") for t in flags for n in names)

    if sub == "commit" and (has("--no-verify") or any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", t) for t in flags)):
        return deny("git commit --no-verify skips hooks"), sub
    if sub == "add" and (has("--force") or "f" in short):
        return deny("git add --force"), sub
    if sub == "push":
        return _git_push(rest, directory, dyn_dir), sub
    if sub == "reset":
        return (deny("git reset --hard") if has("--hard", "--merge") else allow()), sub
    if sub == "clean":
        return deny("git clean deletes untracked files"), sub
    if sub in ("checkout", "switch"):
        if has("--force", "--discard-changes", "--force-create") or set(short) & set("fBC"):
            return deny(f"git {sub} with force"), sub
        return allow(), sub
    if sub == "branch":
        if (has("--delete") and has("--force")) or "D" in short:
            return deny("git branch -D"), sub
        return allow(), sub
    if sub == "worktree":
        verb = texts[0] if texts else ""
        if verb == "remove" and (has("--force") or "f" in short):
            return deny("git worktree remove --force"), sub
        if verb == "add" and (has("--force") or set(short) & set("fB")):
            return deny("git worktree add with force"), sub
        return (allow() if verb in ("add", "list", "remove", "prune") else unknown(f"git worktree {verb}")), sub
    if sub == "tag":
        return (deny("git tag delete or force") if has("--delete", "--force") or set(short) & set("df") else allow()), sub
    if sub == "stash":
        return (allow() if (texts[:1] in (["list"], ["show"], ["push"], ["pop"], ["apply"], [])) else
                unknown("git stash subcommand")), sub
    if sub == "remote":
        return (allow() if (not texts or texts[0] in ("-v", "show", "get-url")) else unknown("git remote edit")), sub
    if sub == "config":
        return (allow() if has("--get", "--get-all", "--list", "--get-regexp") or "l" in short
                else unknown("git config write")), sub
    if sub == "rebase":
        return (unknown("interactive or exec rebase") if has("--interactive", "--exec") or set(short) & set("ix")
                else allow()), sub
    if sub == "restore":
        return unknown("git restore discards changes"), sub
    if sub in _GIT_READ:
        return allow(), sub
    return unknown(f"git {sub}"), sub


def _git_push(args: list[Word], directory: str, dyn_dir: bool) -> Decision:
    positional: list[Word] = []
    for w in args:
        t = w.text
        if t.startswith("--"):
            name = t.split("=", 1)[0]
            if name in ("--force", "--force-with-lease", "--force-if-includes", "--mirror", "--all",
                        "--tags", "--delete", "--prune", "--follow-tags", "--no-verify"):
                return deny(f"git push {name}")
            if name in ("--set-upstream", "--verbose", "--quiet", "--dry-run", "--porcelain", "--atomic",
                        "--progress", "--no-thin", "--thin"):
                continue
            return unknown(f"git push option {name}")
        if _is_flag(t):
            cluster = set(t[1:])
            if cluster & set("fd"):
                return deny(f"git push {t}")
            if cluster <= set("unqv"):
                continue
            return unknown(f"git push option {t}")
        positional.append(w)
    if any(w.dynamic or w.subs for w in positional):
        return unknown("git push with a dynamic remote or refspec")
    specs = [w.text for w in positional[1:]] or ["HEAD"]
    for spec in specs:
        if spec.startswith("+"):
            return deny("git push +refspec forces")
        src, dst = (spec.split(":", 1) + [""])[:2] if ":" in spec else (spec, "")
        if ":" in spec and (not src or not dst):
            return deny("git push deletes a remote ref")
        target = dst or src
        if target in ("HEAD", "@"):
            if dyn_dir:
                return unknown("git push of HEAD in a dynamic directory")
            branch = current_branch(directory)
            if not branch or branch == "HEAD":
                return unknown("cannot resolve the current branch")
            target = branch
        target = target.removeprefix("refs/heads/")
        if target in _PROTECTED_BRANCH:
            return deny(f"git push to {target}")
        if target.startswith("refs/") or "*" in target:
            return deny("git push to a ref outside refs/heads")
        if _VERSION_TAG.match(target):
            return deny("git push of a version tag triggers publishing")
    return allow()


# ---------------------------------------------------------------- gh, uv, npm, curl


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
    """A script path must lie below a policy script root."""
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
        value = ctx.env.get(name) or (ctx.env.get(name.upper()) if _nt() else None)
        if not value:
            return unknown(f"variable {name} is not set")
        text = value + m.group(2)
    path = norm(text, ctx.cwd)
    if any(under(path, r) for r in ctx.policy.script_roots):
        return allow()
    return unknown("script outside the allowed roots")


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


_UV_VALUE_OPTS = {"--with", "--with-requirements", "--with-editable", "--python", "-p", "--project",
                  "--directory", "--extra", "--group", "--env-file", "--index", "--index-url",
                  "--no-group", "--only-group", "--package", "-w"}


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
    if name in _PY_TOOLS:
        return allow()
    if name in ("python", "python3", "py"):
        return _python_args(args[i + 1:], ctx)
    if re.search(r"\.(py|pyw)$", target.text, re.IGNORECASE) or target.dynamic:
        return _script(target, ctx)
    return unknown(f"uv run {target.text}")


def _npm(name: str, args: list[Word]) -> Decision:
    pos = [w.text for w in args if not _is_flag(w.text)]
    verb = pos[0] if pos else ""
    if verb in ("publish", "unpublish", "deploy", "login", "adduser", "token", "owner", "access", "dist-tag"):
        return deny(f"{name} {verb}")
    if verb in ("run", "run-script") and len(pos) > 1:
        return allow() if pos[1] in _NPM_RUN else unknown(f"{name} run {pos[1]}")
    if verb in ("test", "t", "ci", "install", "i", "ls", "outdated", "audit", "start", "build", "lint"):
        return allow()
    return unknown(f"{name} {verb}")


def _curl(args: list[Word]) -> Decision:
    urls = []
    for i, w in enumerate(args):
        t = w.text
        if t in ("-X", "--request") and i + 1 < len(args) and args[i + 1].text.upper() != "GET":
            return unknown("curl with a non-GET method")
        if t in ("-d", "--data", "--data-raw", "--data-binary", "-F", "--form", "-T", "--upload-file",
                 "-o", "-O", "--output", "--remote-name", "-K", "--config"):
            return unknown("curl with a body or output file")
        if re.match(r"^https?://", t):
            urls.append(t)
    if urls and all(re.match(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(/|$)", u) for u in urls):
        return allow()
    return unknown("curl to a non-local address")


def _cwd_root(ctx: Ctx) -> str:
    root = ctx.cwd.replace("\\", "/").rstrip("/")
    return root.lower() if _nt() else root


def _writer(name: str, args: list[Word], ctx: Ctx) -> Decision:
    texts = [w.text for w in args]
    if name in _RM and any(_recursive_flag(t) for t in texts):
        return deny("recursive delete")
    out = allow()
    for w in args:
        t = w.text
        if _is_flag(t) or (name in _RM and re.fullmatch(r"/[a-zA-Z]", t)):
            continue
        if w.dynamic or w.subs or w.glob:
            out.merge(unknown("write target is dynamic or a wildcard"))
            continue
        p = norm(t, ctx.cwd)
        if is_protected_text(t) or is_protected_text(p):
            return deny("write to a policy or settings file")
        if "/.git/" in p + "/" and not p.endswith("/.gitignore"):
            return deny("write inside .git")
        if not under(p, _cwd_root(ctx)):
            out.merge(unknown("write outside the working directory"))
    return out


# ---------------------------------------------------------------- units


def _word(w: Word, ctx: Ctx) -> Decision:
    out = allow()
    if any(_SECRET_VAR.search(v.removeprefix("env:")) for v in w.vars):
        out.merge(deny("reads a secret-looking variable"))
    if is_secret_text(w.text):
        out.merge(deny(f"secret path {w.text}"))
    for group in w.subs:
        out.merge(decide(group, ctx))
    return out


def _constant(w: Word) -> bool:
    return not w.dynamic and not w.subs and not w.vars


def _assign(u: Unit, ctx: Ctx) -> Decision:
    out = allow()
    for a in u.assigns:
        names = ctx.policy.env_names if a.env else ctx.policy.assignments
        listed = any((n.casefold() == a.name.casefold()) if _nt() else n == a.name for n in names)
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
        if r.target.dynamic or r.target.subs:
            out.merge(unknown("redirect to a dynamic target"))
            continue
        if is_protected_text(t):
            return deny("write to a policy or settings file")
        p = norm(t, ctx.cwd)
        if "/.git/" in p + "/" or not under(p, _cwd_root(ctx)):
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

    protected = any(is_protected_text(t) for t in texts)

    if name == "git":
        verdict, sub = _git(args, ctx)
        if verdict.verdict == "allow" and protected and sub not in _GIT_PROTECTED_OK:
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
        tool = re.sub(r"@.*$", "", pos[0]) if pos else ""
        return allow() if tool in _NPX_TOOLS else unknown(f"npx {tool}")
    if name in ("pytest", "ruff", "pyright", "mypy", "make", "tsc", "vitest", "oxlint"):
        return deny("write to a policy or settings file") if protected else allow()
    if name in ("bash", "sh") and pos and not any(t in ("-c", "-lc") for t in texts):
        return _script(args[texts.index(pos[0])], ctx)
    if name == "curl":
        return _curl(args)
    if name == "cd":
        return allow()
    if name == "find":
        return unknown("find with actions") if any(t in ("-delete", "-exec", "-ok", "-fprint") for t in texts) else allow()
    if name == "sed":
        if any(t == "-i" or t.startswith("-i") or t == "--in-place" for t in texts):
            return _writer("set-content", [w for w in args if not _is_flag(w.text)][1:], ctx)
        return allow()
    if name in _WRITERS:
        return _writer(name, args, ctx)
    if name in _READERS:
        return allow()
    if head.text.startswith(("./", ".\\")):
        return _script(head, ctx)
    return unknown(f"command {name}")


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
    out = allow()
    for u in units:
        out.merge(_unit(u, ctx))
    return out

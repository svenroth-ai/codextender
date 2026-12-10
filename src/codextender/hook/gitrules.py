"""git: which forms are allowed. Anything not listed is unknown."""

from __future__ import annotations

import re
import subprocess

from .model import Word
from .paths import norm
from .verdict import Ctx, Decision, allow, deny, unknown

PROTECTED_BRANCH = {"main", "master"}
_VERSION_TAG = re.compile(r"^v?\d+\.\d+")
# Subcommands that only read, fetch or build local history.
_PLAIN = {"status", "diff", "log", "show", "rev-parse", "rev-list", "merge-base", "symbolic-ref",
          "ls-files", "ls-tree", "ls-remote", "blame", "describe", "shortlog", "grep", "cat-file",
          "check-ignore", "name-rev", "for-each-ref", "show-ref", "diff-tree", "diff-index",
          "fetch", "pull", "cherry-pick", "revert", "merge", "version", "help"}
# Subcommands that may name a control file without writing it.
CONTROL_OK = {"status", "diff", "log", "show", "rev-parse", "ls-files", "blame", "add", "commit",
              "check-ignore", "cat-file", "grep", "shortlog", "diff-tree"}
# Options that run a program or write a file, also when abbreviated (`--exe`).
_DANGEROUS = ("--upload-pack", "--receive-pack", "--exec", "--output", "--ext-diff", "--textconv",
              "--open-files-in-pager", "--config", "--git-dir", "--work-tree", "--exec-path",
              "--ssh-command", "--cc-cmd", "--to-cmd")
_FORCE_PUSH = ("--force", "--force-with-lease", "--force-if-includes", "--mirror", "--all", "--tags",
               "--delete", "--prune", "--follow-tags", "--no-verify")


def long_prefix(flag: str, names: tuple[str, ...] | list[str]) -> bool:
    """`flag` is a long option that names or abbreviates one of `names`."""
    if not flag.startswith("--"):
        return False
    given = flag.split("=", 1)[0]
    return len(given) >= 4 and any(n.startswith(given) for n in names)


def current_branch(directory: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", directory, "rev-parse", "--abbrev-ref", "HEAD"],
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    name = out.stdout.strip()
    return name if out.returncode == 0 and name else None


def _is_flag(t: str) -> bool:
    return t.startswith("-") and len(t) > 1


def decide(args: list[Word], ctx: Ctx) -> tuple[Decision, str]:
    """(decision, subcommand) for the words after `git`."""
    directory = ctx.base
    dyn_dir = ctx.lost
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
    pos = [t for t in texts if not _is_flag(t)]
    short = "".join(t[1:] for t in flags if not t.startswith("--"))

    def has(*names: str) -> bool:
        long_names = [n for n in names if n.startswith("--")]
        return any(t in names or long_prefix(t, long_names) for t in flags)

    if any(long_prefix(t, _DANGEROUS) for t in flags) or (sub == "grep" and "O" in short):
        return unknown(f"git {sub} option that runs a program or writes a file"), sub
    if sub == "commit":
        if has("--no-verify") or any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", t) for t in flags):
            return deny("git commit --no-verify skips hooks"), sub
        return allow(), sub
    if sub == "add":
        return (deny("git add --force") if has("--force") or "f" in short else allow()), sub
    if sub == "push":
        return _push(rest, directory, dyn_dir), sub
    if sub == "reset":
        return (deny("git reset --hard") if has("--hard", "--merge") else allow()), sub
    if sub == "clean":
        return deny("git clean deletes untracked files"), sub
    if sub in ("checkout", "switch"):
        if has("--force", "--discard-changes", "--force-create") or set(short) & set("fBC"):
            return deny(f"git {sub} with force"), sub
        creates = bool(set(short) & set("bc")) or "--create" in flags
        if "--" in texts or "." in pos or len(pos) > (2 if creates else 1) or not set(short) <= set("bcqd") or any(
                t not in ("--quiet", "--create", "--detach", "--track", "--no-track") for t in flags
                if t.startswith("--")):
            return unknown(f"git {sub} form not in the allow list"), sub
        return allow(), sub
    if sub == "branch":
        return _branch(flags, pos, short, has), sub
    if sub == "worktree":
        verb = texts[0] if texts else ""
        if verb == "remove" and (has("--force") or "f" in short):
            return deny("git worktree remove --force"), sub
        if verb == "add" and (has("--force") or set(short) & set("fB")):
            return deny("git worktree add with force"), sub
        return (allow() if verb in ("add", "list", "remove", "prune") else unknown(f"git worktree {verb}")), sub
    if sub == "tag":
        if has("--delete", "--force") or set(short) & set("df"):
            return deny("git tag delete or force"), sub
        return allow(), sub
    if sub == "stash":
        return (allow() if texts[:1] in (["list"], ["show"], ["push"], ["pop"], ["apply"], [])
                else unknown("git stash subcommand")), sub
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
    if sub in _PLAIN:
        return allow(), sub
    return unknown(f"git {sub}"), sub


def _branch(flags: list[str], pos: list[str], short: str, has) -> Decision:
    if (has("--delete") and has("--force")) or "D" in short or ("d" in short and "f" in short):
        return deny("git branch force delete")
    touches_main = any(p in PROTECTED_BRANCH for p in pos)
    rewrites = has("--force", "--move", "--copy", "--delete") or set(short) & set("fmMcCd")
    if touches_main and rewrites:
        return deny("git branch rewrites main or master")
    listing = {"-a", "-r", "-v", "-vv", "-l", "-d", "-q", "--list", "--show-current", "--contains", "--merged",
               "--no-merged", "--all", "--remotes", "--verbose", "--delete", "--quiet", "--points-at", "--sort"}
    if all(t in listing or t.split("=", 1)[0] in listing for t in flags):
        return allow()
    return unknown("git branch form not in the allow list")


def _push(args: list[Word], directory: str, dyn_dir: bool) -> Decision:
    positional: list[Word] = []
    for w in args:
        t = w.text
        if t.startswith("--"):
            if long_prefix(t, _FORCE_PUSH):
                return deny(f"git push {t.split('=', 1)[0]}")
            if long_prefix(t, ("--set-upstream", "--verbose", "--quiet", "--dry-run", "--porcelain",
                               "--atomic", "--progress", "--no-thin", "--thin")):
                continue
            return unknown(f"git push option {t}")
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
                return unknown("git push of HEAD in an unknown directory")
            branch = current_branch(directory)
            if not branch or branch == "HEAD":
                return unknown("cannot resolve the current branch")
            target = branch
        target = re.sub(r"^(refs/)?heads/", "", target)
        if target in PROTECTED_BRANCH:
            return deny(f"git push to {target}")
        if target.startswith("refs/") or "*" in target:
            return deny("git push to a ref outside refs/heads")
        if _VERSION_TAG.match(target):
            return deny("git push of a version tag triggers publishing")
    return allow()

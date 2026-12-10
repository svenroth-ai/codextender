"""Path helpers and the lists of secret and control files."""

from __future__ import annotations

import fnmatch
import os
import posixpath
import re


def nt() -> bool:
    return os.name == "nt"


def norm(path: str, base: str) -> str:
    p = path.strip().strip("\"'")
    if p.startswith("~"):
        home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
        p = home + p[1:]
    p = p.replace("\\", "/")
    if nt():
        m = re.match(r"^/([A-Za-z])/", p)
        if m:
            p = f"{m.group(1)}:/" + p[3:]
    if not (p.startswith("/") or re.match(r"^[A-Za-z]:/", p)):
        p = base.replace("\\", "/").rstrip("/") + "/" + p
    p = posixpath.normpath(p)
    return p.lower() if nt() else p


def under(path: str, root: str) -> bool:
    root = root.replace("\\", "/").rstrip("/")
    root = root.lower() if nt() else root
    return path == root or path.startswith(root + "/")


_SECRET_BASENAME = re.compile(
    r"^(\.env|\.env\.(?!(?:example|sample|template|dist)\Z).+|.+\.(pem|key|p12|pfx|jks|keystore|ppk)"
    r"|id_(rsa|dsa|ecdsa|ed25519)|\.(npmrc|pypirc|netrc|git-credentials|pgpass)"
    r"|credentials(\.json)?|\.credentials\.json|secrets?(\.(json|ya?ml|env|txt|toml))?"
    r"|service-account.*\.json|auth\.json|hosts\.yml|environ)$",
    re.IGNORECASE,
)
_SECRET_SEGMENT = {".ssh", ".aws", ".gnupg", ".kube", ".azure", ".gcloud", ".codex", "secrets"}
_SECRET_TAIL = re.compile(r"(^|/)(\.docker/config\.json|\.config/gh/[^/]*|proc/[^/]+/environ)$")
SECRET_VAR = re.compile(r"(TOKEN|SECRET|PASSW(OR)?D|API_?KEY|AUTH|CREDENTIAL|PRIVATE|SESSION_KEY)",
                        re.IGNORECASE)
_GLOB_PROBES = [".env", ".env.local", ".env.production", "id_rsa", "id_ed25519", "credentials",
                "credentials.json", "secrets", "secret.json", "server.pem", "private.key", ".npmrc",
                ".pypirc", ".netrc", "auth.json", "hosts.yml"]


def is_secret_text(text: str) -> bool:
    t = text.strip().strip("\"'")
    if not t:
        return False
    for part in {t, t.split("=", 1)[-1]}:
        flat = part.replace("\\", "/")
        segs = [s for s in flat.split("/") if s]
        if segs and _SECRET_BASENAME.match(segs[-1]):
            return True
        if any(s.lower() in _SECRET_SEGMENT for s in segs) or _SECRET_TAIL.search(flat.lower()):
            return True
    return False


def glob_hits_secret(pattern: str) -> bool:
    """A wildcard word that could name a secret file (`.env*`, `*.pem`, `.e*`)."""
    last = pattern.replace("\\", "/").rstrip("/").split("/")[-1]
    literal = re.sub(r"[*?\[\]]", "", last)
    if len(literal) < 2:
        return False
    return any(fnmatch.fnmatchcase(p.lower(), last.lower()) for p in _GLOB_PROBES)


_CONTROL = re.compile(r"(^|/)\.codextender(/|$)|(^|/)\.claude/settings[^/]*\.json$"
                      r"|(^|/)claude-settings\.json$|(^|/)\.git/(hooks|config)")


def is_control_file(text: str) -> bool:
    """The policy, the settings files and git hooks: a command never writes them."""
    t = posixpath.normpath(text.replace("\\", "/").strip("\"'").lower()) if text.strip("\"'") else ""
    return bool(_CONTROL.search(t.split("=", 1)[-1]) or _CONTROL.search(t))


def is_claude_dir(path: str) -> bool:
    return posixpath.basename(path.rstrip("/")).lower() == ".claude"

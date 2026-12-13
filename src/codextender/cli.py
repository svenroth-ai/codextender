"""codextender CLI entrypoint.

Applies the stop_reason patch, resolves your local Codex CLI credentials,
writes a LiteLLM proxy config pointed at Codex's internal Responses-API
endpoint, and runs the LiteLLM proxy **in this same process** (not as a
subprocess) — the patch only takes effect in the process that actually
serves requests, so codextender must launch LiteLLM in-process rather than
shelling out to the `litellm` CLI as a separate binary.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from pathlib import Path

from . import patch
from .auth import CodexAuthError, load_credentials, resolve_codex_binary
from .config import (
    CODEX_RESPONSES_API_BASE,
    DEFAULT_CLASSIFIER_MODEL,
    DEFAULT_CLASSIFIER_TRANSCRIPT_CHAR_BUDGET,
    DEFAULT_CLASSIFIER_TRANSCRIPT_LINE_CHAR_LIMIT,
    render_config_yaml,
)
from .judge import (
    CLAUDE_CLI,
    CODEX,
    JudgeError,
    check_judge,
    parse_judge,
    register_cli_judge,
)
from .refresh import DEFAULT_REFRESH_INTERVAL_SECONDS, start_background_refresh
from .rules import RulesError, RuleSource

logger = logging.getLogger("codextender")

BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 4000
CLASSIFIER_MODEL_VAR = "CODEXTENDER_CLASSIFIER_MODEL"


def _force_utf8_streams() -> None:
    """Windows defaults stdout/stderr to the system ANSI codepage (e.g.
    cp1252), not UTF-8 — this bites hardest when output is redirected to a
    file/pipe (no console to fall back on), which is exactly the autostart
    and `Start-Process -RedirectStandardOutput` cases this tool is meant to
    support. LiteLLM's own startup banner uses box-drawing characters that
    cp1252 can't encode at all, crashing the whole proxy's startup with an
    unhandled UnicodeEncodeError before it ever binds the port — not a
    cosmetic issue, a hard failure to start. Reconfiguring here, as early as
    possible, fixes it for anything this process prints afterward,
    including LiteLLM's own internals since the proxy runs in this same
    process (see module docstring).
    """
    for stream in (sys.stdout, sys.stderr):
        encoding = getattr(stream, "encoding", None)
        reconfigure = getattr(stream, "reconfigure", None)
        if encoding is not None and encoding.lower() not in ("utf-8", "utf8") and callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass  # best-effort — an exotic stream type just keeps its own encoding


def main(argv: list[str] | None = None) -> int:
    _force_utf8_streams()
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")

    parser = argparse.ArgumentParser(prog="codextender")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--model",
        action="append",
        dest="models",
        metavar="SLUG[:ALIAS]",
        help="Codex model slug to expose, optionally with :alias (the name "
        "Claude Code calls it as via ANTHROPIC_MODEL or "
        "ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL). Repeatable: pass "
        "multiple times to serve several models from one running proxy, "
        "e.g. --model gpt-6.2-sol:sol --model gpt-6.2-astra:astra. Alias "
        "defaults to the slug itself when omitted. Default if unset: "
        "gpt-6.2-sol:sol. No catalog is maintained here on purpose — see "
        "README for why.",
    )
    parser.add_argument(
        "--no-token-refresh",
        action="store_true",
        help="Background OAuth-token refresh is ON by default (a long-running "
        "proxy — e.g. via the Windows autostart script — would otherwise "
        "start failing every request once the token baked in at startup "
        "expires). Pass this flag to turn it off.",
    )
    parser.add_argument(
        "--token-refresh-interval",
        type=int,
        default=DEFAULT_REFRESH_INTERVAL_SECONDS,
        metavar="SECONDS",
        help="Override the token-refresh interval (default: "
        f"{DEFAULT_REFRESH_INTERVAL_SECONDS}s / 20 min). Mainly for testing "
        "the refresh cycle without waiting the full default interval — e.g. "
        "--token-refresh-interval 60 to see it fire within roughly a minute.",
    )
    parser.add_argument(
        "--classifier-model",
        metavar="MODEL",
        help="Model that judges every tool call for Claude Code's auto mode: a "
        "Codex slug, openrouter/<slug> (needs OPENROUTER_API_KEY) or "
        "claude-cli/<model alias> (uses your Claude Code login). Pass 'off' to "
        f"disable the server-side classifier. Default: ${CLASSIFIER_MODEL_VAR}, "
        f"else {DEFAULT_CLASSIFIER_MODEL}.",
    )
    parser.add_argument(
        "--classifier-transcript-line-char-limit",
        type=_positive_int,
        metavar="CHARS",
        default=DEFAULT_CLASSIFIER_TRANSCRIPT_LINE_CHAR_LIMIT,
        help="Server-side classifier transcript cap per text block. Default: %(default)s.",
    )
    parser.add_argument(
        "--classifier-transcript-char-budget",
        type=_positive_int,
        metavar="CHARS",
        default=DEFAULT_CLASSIFIER_TRANSCRIPT_CHAR_BUDGET,
        help="Total rendered transcript budget for the server-side classifier. Default: %(default)s.",
    )
    args = parser.parse_args(argv)
    minimum_budget = max(100, 2 * args.classifier_transcript_line_char_limit)
    if args.classifier_transcript_char_budget < minimum_budget:
        parser.error(f"--classifier-transcript-char-budget must be at least {minimum_budget} for this line limit")

    model_pairs = _parse_model_args(args.models or ["gpt-6.2-sol:sol"])

    try:
        judge = parse_judge(
            args.classifier_model or os.environ.get(CLASSIFIER_MODEL_VAR, "").strip() or DEFAULT_CLASSIFIER_MODEL
        )
        claude_binary = check_judge(judge) if judge else None
        rules = RuleSource() if judge else None
        if rules:
            rules.current()
    except (JudgeError, RulesError) as exc:
        logger.error(str(exc))
        return 1

    if not patch.apply(
        classifier_transcript_line_char_limit=args.classifier_transcript_line_char_limit,
        classifier_transcript_char_budget=args.classifier_transcript_char_budget,
        block_without_verdict=judge is not None and judge.route != CODEX,
        rules=rules,
    ):
        logger.error("Refusing to start because a required LiteLLM patch failed.")
        return 1
    patch.install_unknown_model_hint([alias for alias, _ in model_pairs])

    try:
        creds = load_credentials()
    except CodexAuthError as exc:
        logger.error(str(exc))
        return 1

    config_yaml = render_config_yaml(
        models=model_pairs,
        api_base=CODEX_RESPONSES_API_BASE,
        access_token=creds.access_token,
        account_id=creds.account_id,
        judge=judge,
    )

    with tempfile.TemporaryDirectory(prefix="codextender-") as tmp_dir:
        config_path = Path(tmp_dir) / "config.yaml"
        config_path.write_text(config_yaml, encoding="utf-8")

        if judge and judge.route == CLAUDE_CLI:
            workdir = Path(tmp_dir) / "judge"
            workdir.mkdir()
            register_cli_judge(claude_binary, workdir)

        logger.info("Auto mode classifier: %s", judge.describe() if judge else "off")
        aliases = ", ".join(alias for alias, _ in model_pairs)
        local_url = f"http://{BIND_HOST}:{args.port}"
        logger.info("Starting proxy on %s (model aliases: %s)", local_url, aliases)
        logger.info(
            "Point Claude Code at it with: ANTHROPIC_BASE_URL=%s ANTHROPIC_AUTH_TOKEN=<see README>",
            local_url,
        )
        logger.info(
            "Set ANTHROPIC_MODEL and ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL "
            "to one of: %s (an unmapped tier alias fails with a 400)",
            aliases,
        )

        if not args.no_token_refresh:
            if resolve_codex_binary() is None:
                logger.error(
                    "`codex` was not found on PATH — background token refresh "
                    "disabled. A long-running proxy will need a restart once "
                    "its token expires. Fix PATH and restart codextender to "
                    "enable it, or pass --no-token-refresh to silence this."
                )
            else:
                start_background_refresh(interval_seconds=args.token_refresh_interval)
                logger.info(
                    "background token refresh enabled (checks every 30s, "
                    "refreshes roughly every %ds or on an approaching token "
                    "expiry)",
                    args.token_refresh_interval,
                )

        # Imported here, after patch.apply(), so the patched class is what
        # actually gets used when the proxy app is constructed.
        from litellm.proxy.proxy_cli import run_server

        # Keep serving on loopback and in the process that owns the patches.
        run_server.main(
            args=["--config", str(config_path), "--host", BIND_HOST, "--port", str(args.port), "--num_workers", "1"],
            standalone_mode=False,
        )

    return 0


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _parse_model_args(raw: list[str]) -> list[tuple[str, str]]:
    """``["gpt-6.2-sol:sol", "gpt-6.2-astra"]`` -> ``[("sol","gpt-6.2-sol"),
    ("gpt-6.2-astra","gpt-6.2-astra")]`` — alias defaults to the slug itself.
    """
    pairs: list[tuple[str, str]] = []
    for entry in raw:
        slug, _, alias = entry.partition(":")
        pairs.append((alias or slug, slug))
    return pairs


if __name__ == "__main__":
    sys.exit(main())

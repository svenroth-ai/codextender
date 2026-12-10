# Architecture

## What this is

codextender runs as a single local Python process: an in-process, patched
LiteLLM proxy that translates between the Anthropic Messages API (what
Claude Code speaks) and Codex's Responses API (what the Codex backend
speaks), while reusing the Codex CLI's own OAuth credentials instead of
implementing a separate login. This document describes how that's built —
the process layout, the request path, and the two ways it's installed. See
`docs/requirements.md` for *why* each piece exists, and `docs/spec.md` for
the concrete interface contract.

## Components

```mermaid
flowchart TB
    subgraph client["Client machine"]
        CC["Claude Code<br/>(claude)"]
    end

    subgraph npmwrap["npx wrapper (Node, optional)"]
        BIN["bin/codextender.mjs"]
        PY["lib/python.mjs<br/>resolve Python 3.11+"]
        VENV["lib/venv.mjs<br/>~/.codextender/venv"]
    end

    subgraph proxyproc["codextender process (single Python process)"]
        CLI["cli.py<br/>argparse, orchestration"]
        PATCH["patch.py<br/>4 monkeypatches"]
        AUTH["auth.py<br/>read/refresh Codex OAuth"]
        REFRESH["refresh.py<br/>background thread"]
        CONFIG["config.py<br/>render LiteLLM YAML"]
        LITELLM["litellm proxy<br/>(in-process, not subprocess)"]
    end

    CODEXCLI["codex CLI<br/>(app-server subprocess)"]
    AUTHJSON["~/.codex/auth.json"]
    CODEX["Codex backend<br/>chatgpt.com/backend-api/codex"]

    BIN --> PY
    BIN --> VENV
    VENV -->|"exec venv's codextender"| CLI

    CLI --> PATCH
    CLI --> AUTH
    CLI --> CONFIG
    CLI --> REFRESH
    CLI -->|"run_server.main(...)"| LITELLM

    AUTH -->|read| AUTHJSON
    AUTH -->|"JSON-RPC over stdio"| CODEXCLI
    CODEXCLI -->|writes fresh token| AUTHJSON
    REFRESH -->|"refresh_via_app_server()"| AUTH
    REFRESH -->|"mutate live api_key"| LITELLM

    CC -->|"Anthropic Messages API<br/>127.0.0.1:port"| LITELLM
    LITELLM -->|"OpenAI Responses API<br/>(patched dialect)"| CODEX

    PATCH -.->|monkeypatches applied<br/>before LITELLM constructed| LITELLM
```

**Single process, not client-server-plus-sidecar.** `cli.py` runs LiteLLM's
proxy server *in the same Python process* that applied the four
`patch.py` monkeypatches — not as a subprocess via the `litellm` CLI binary.
This is load-bearing: a patch only affects the process it was applied in, so
shelling out to a separate `litellm` process would silently run unpatched.

**No static config file.** `config.render_config_yaml()` is called fresh on
every launch and written to a `tempfile.TemporaryDirectory` that's deleted
when the process exits — nothing sensitive (the OAuth access token baked
into it) is ever left on disk after a restart.

## Request flow (a normal Claude Code turn)

```mermaid
sequenceDiagram
    participant CC as Claude Code
    participant LL as LiteLLM (patched, in-process)
    participant Codex as Codex backend

    CC->>LL: POST /v1/messages<br/>(Anthropic Messages shape)
    Note over LL: translate_request()<br/>+ patch: fold system/developer<br/>role items into `instructions`
    LL->>Codex: POST .../responses<br/>(stream: true forced via extra_body)
    Codex-->>LL: SSE stream<br/>(response.output_item.*, response.completed)
    Note over LL: patch: fix stop_reason<br/>end_turn -> tool_use<br/>when a tool call was seen
    alt caller asked for stream: true
        LL-->>CC: SSE stream, unchanged
    else caller asked for stream: false<br/>(e.g. auto-mode classifier request)
        Note over LL: patch: force upstream stream=true<br/>regardless, then aggregate the<br/>SSE events into one response
        LL-->>CC: plain AnthropicMessagesResponse JSON
    end
```

The four `patch.py` patches all sit on this one path, each closing a gap
where Codex's Responses-API dialect diverges from what LiteLLM (correctly,
per the documented standard) assumes. See `docs/requirements.md` FR-03/04/05
and `patch.py`'s own module docstring for the verified root cause of each.

The system-prompt fold (FR-04) also strips Claude Code's
`x-anthropic-billing-header:` line, whose content changes on every request,
before the text reaches `instructions`. Left in, it would put a different
prefix in front of Codex on every turn and defeat prefix-based prompt
caching on the backend. See `_strip_billing_header_line` in `patch.py`.

Only system/developer items before the first conversation turn are folded.
Claude Code also sends `role: system` items mid-conversation (task
notifications, hook context, skill lists), each meant for one turn. Folded
into `instructions`, a notice like "this is not user input" would become a
standing rule and the model would treat every later user message as
automated. Those items stay at their position and go to Codex as `user`
items.

The cache-key patch (FR-13) wraps the same handler as the force-streaming
patch. It reads `session_id` from `metadata.user_id`, hashes it together
with the billing-line-free system prompt (a subagent has its own system
prompt, so each agent type gets its own key), and sets the result as the body field
`prompt_cache_key` and as a `session_id` header. The header is merged into
the deployment's own `extra_headers`, because LiteLLM would otherwise drop
`originator` and `chatgpt-account-id`. Verified live: Codex ignores the body
field on its own and caches by the header.

## Background token refresh

```mermaid
sequenceDiagram
    participant Refresh as refresh.py<br/>(daemon thread)
    participant Auth as auth.py
    participant App as codex app-server<br/>(subprocess)
    participant File as ~/.codex/auth.json
    participant Router as live LiteLLM Router

    loop every 30s
        Refresh->>Refresh: interval elapsed, OR<br/>JWT exp approaching, OR<br/>wall/monotonic gap (suspend/resume)?
        alt refresh due
            Refresh->>Auth: refresh_via_app_server()
            Auth->>App: spawn, JSON-RPC:<br/>initialize, account/read(refreshToken=true)
            App->>File: writes refreshed token
            Auth->>File: re-read
            Auth-->>Refresh: fresh CodexCredentials
            Refresh->>Router: mutate each deployment's<br/>litellm_params.api_key in place
        end
    end
```

Runs concurrently with request serving (started before the blocking proxy
call, not after). A refresh failure logs a warning and keeps using the
existing token — never crashes the proxy (FR-08).

## Windows autostart

```mermaid
flowchart LR
    Logon["Windows logon"] --> Startup["Startup folder shortcut<br/>(hidden VBS wrapper)"]
    Startup --> Proxy["codextender process<br/>(same interactive logon session)"]
    Proxy --> Log["%LOCALAPPDATA%/codextender/logs/codextender.log"]
```

Deliberately a **Startup-folder entry, not a Scheduled Task**: on an
AzureAD/corporate-managed machine, `Register-ScheduledTask` can need
elevation just to register, and even once registered the task can silently
fail to launch anything (`LastTaskResult=1`, no process, no log line) while
the identical binary launches fine from an interactive PowerShell session —
confirmed live, 2026-09-26. A Startup-folder entry runs in that same
interactive logon session, sidestepping whatever policy distinguishes the
two. No crash-restart loop yet (the Scheduled Task version had one via
`-RestartCount`) — not replaced here.

## Distribution: two independent install paths

```mermaid
flowchart LR
    subgraph pip["pip (source repo)"]
        A["pip install -e ."] --> B["codextender --port 4000"]
    end
    subgraph npx["npx (end-user)"]
        C["npx @svenroth-ai/codextender@latest"] --> D["resolve Python 3.11+"]
        D --> E["~/.codextender/venv<br/>(created if missing)"]
        E --> F["pip install --upgrade<br/>git+github.com/.../codextender"]
        F --> G["exec venv's codextender binary"]
    end
    pip ~~~ npx
```

No PyPI package exists — GitHub is the only source for the Python package,
whether installed directly (`pip install -e .`) or indirectly through the
npm wrapper's `pip install --upgrade git+...`.

## Claude Code settings file and permission hook

Auto mode's classifier is a Claude Code feature that cannot be served by the
proxy (the server-side review needs Anthropic's own endpoint). Codextender
therefore ships `claude-settings.json`, which a launcher passes to Claude Code
with `--settings`, and a `PreToolUse` hook (`src/codextender/hook/`) that makes
the permission decisions a static rule list cannot (commands with variables,
`$env:` prefixes, `$( )`, `git -C` in PowerShell). The proxy never reads either;
only `cli.py` exposes the rendered file's path (`--print-settings-path`). The hook is a
separate process per tool call and imports nothing from the proxy.
Rules, hook behaviour and limits: see docs/spec.md and docs/hook-policy.md.

## Why litellm is pinned to an exact version

All five `patch.py` monkeypatches target specific classes/methods inside
LiteLLM's Anthropic-Responses translation internals (the fifth, on the chat to Responses bridge, serves the auto mode classifier) — not LiteLLM's public
API. Pinning (`pyproject.toml`) means a future LiteLLM release can't
silently change those internals out from under the patches; a version bump
here is a deliberate act that must re-verify each patch still applies
correctly, not an accident of `pip install --upgrade` picking up something
newer.

`patch.py` also carries one diagnostic hook, `install_unknown_model_hint`,
which appends an actionable sentence to LiteLLM's "Invalid model name" 400
(the served aliases and the env var to set). It is not one of the four
Codex-compatibility patches: it only changes an error message, and a failure
to install it logs a warning instead of stopping startup. It targets
`ProxyModelNotFoundError` and needs the same re-verification on a version
bump.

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
        PATCH["patch.py<br/>Codex compatibility patches"]
        AUTH["auth.py<br/>read/refresh Codex OAuth"]
        REFRESH["refresh.py<br/>background thread"]
        CONFIG["config.py<br/>render LiteLLM YAML"]
        LITELLM["LiteLLM proxy"]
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

**Single process, not client-server-plus-sidecar.** `cli.py` applies the
compatibility patches, then calls LiteLLM's CLI entry point in the same
Python process. A separate `litellm` process would not inherit the patches.
The CLI passes `--host 127.0.0.1` explicitly, overriding LiteLLM's default
and any inherited `HOST` value. The port is configurable. The CLI also
passes `--num_workers 1` so request handling cannot move into an unpatched
worker process through an inherited `NUM_WORKERS` value.

**No static config file.** `config.render_config_yaml()` generates a fresh
config on every launch. It contains the OAuth access token and is written to
`tempfile.TemporaryDirectory`. Normal shutdown cleans it up; a forced stop
can leave it behind.

## Request flow (a normal Claude Code turn)

```mermaid
sequenceDiagram
    participant CC as Claude Code
    participant LL as Codextender (LiteLLM proxy)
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

The Messages path keeps requests with `stop_sequences` on Responses
instead of routing them to Chat Completions. It also translates unfiltered
web searches to Codex's native `web_search` tool on that same path. The
server-side auto-mode classifier enters through a separate Chat
Completions-to-Responses bridge. See `patch.py` for these compatibility
changes. At startup the same patch layer sets LiteLLM's two transcript
limits. LiteLLM still renders and trims the transcript and makes the
classifier request; Codextender does not change the verdict handling.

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

## Auto mode judge

`judge.py` resolves the classifier model into one of three routes and checks
the route's requirement at startup. `config.py` renders one classifier
deployment for it. OpenRouter is a built-in LiteLLM provider. The `claude` CLI
is a custom provider registered through `litellm.custom_provider_map`, so
LiteLLM's classifier, transcript and verdict parsing stay unchanged. For the
two non-Codex routes a patch on `SafeguardsEvaluator.evaluate` turns a missing
verdict into a block.

For every route a second patch (`rules.py`, `_patch_classifier_rules`) puts the
operator's auto mode rules into LiteLLM's `CLASSIFIER_SYSTEM_PROMPT` and removes
repository-sourced entries from the context before `render_classifier_context`
renders it. LiteLLM still builds the call and reads the verdict. Token refresh only updates deployments that point at the
Codex backend, so the Codex token never reaches another provider.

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
        A["pip install -e ."] --> B["Start codextender on localhost"]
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

## Why litellm is pinned to an exact version

The patches target specific LiteLLM classes and methods on the Messages
and Chat Completions paths. `pyproject.toml` pins the exact version so
an install or upgrade cannot change those dependencies silently. Verify
all patches again when changing the pin.

`patch.py` also carries one diagnostic hook, `install_unknown_model_hint`,
which appends an actionable sentence to LiteLLM's "Invalid model name" 400
(the served aliases and the env var to set). It only changes an error
message, and a failure to install it does not stop startup. It targets
`ProxyModelNotFoundError` and needs the same re-verification on a version
bump.

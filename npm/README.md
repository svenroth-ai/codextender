# @svenroth-ai/codextender

`npx @svenroth-ai/codextender@latest` — run Claude Code on your OpenAI/ChatGPT
Codex-plan subscription models. See the main
[codextender README](https://github.com/svenroth-ai/codextender) for what it
does and why.

This package is a thin Node wrapper, not the proxy itself: it finds a Python
3.11+ interpreter, keeps a dedicated venv at `~/.codextender/venv` up to date
via `pip install --upgrade git+https://github.com/svenroth-ai/codextender.git`,
then execs the real `codextender` command with your arguments. There is no
PyPI package — this is the only distribution channel.

```bash
npx @svenroth-ai/codextender@latest --port 4000
```

The proxy listens only on `127.0.0.1`.

The wrapper passes all arguments except `--no-upgrade` to `codextender`.
That flag skips the update check only if codextender is already installed.

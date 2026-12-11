"""The CLI starts LiteLLM with a loopback-only listener."""

from uuid import uuid4

from litellm.proxy.proxy_cli import run_server

from codextender import cli
from codextender.auth import CodexCredentials


def test_cli_binds_loopback_even_when_host_env_is_set(monkeypatch, tmp_path):
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setattr(cli.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(cli.patch, "apply", lambda: True)
    monkeypatch.setattr(cli.patch, "install_unknown_model_hint", lambda _aliases: None)
    monkeypatch.setattr(cli, "load_credentials", lambda: CodexCredentials(uuid4().hex, None))
    launches = []

    def capture_launch(*, args, standalone_mode):
        launches.append(args)

    monkeypatch.setattr(run_server, "main", capture_launch)

    assert cli.main(["--port", "4409", "--no-token-refresh"]) == 0
    (args,) = launches
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "4409"

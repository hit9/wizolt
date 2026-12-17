"""Offline contracts of the standalone MCP management commands."""

import asyncio
import json
import os
import pty
import sys
import termios
import tomllib

import pytest

from wizolt.__main__ import main
from wizolt.ui.mcp_commands import read_callback


def test_manage_without_provider_preserves_comments_and_does_not_start_stdio(tmp_path, capsys, monkeypatch):
    path = tmp_path / "custom.toml"
    path.write_text('# keep\n[runtime]\nyolo = false # existing\n[mcp.old]\nurl = "https://example.com"\n\n# next section\n[other]\nkeep = 1\n')
    command = ["mcp", "--config", str(path)]
    marker = tmp_path / "started"
    args = ["-c", f"open({str(marker)!r}, 'w').close()", "--config", "--help", "sensitive-arg"]
    local = [*command, "add", "local", "--", sys.executable, *args]
    assert main(local) == 0
    assert main([*command, "add", "example", "--url", "https://example.com/mcp", "--bearer-token-env-var", "EXAMPLE_TOKEN"]) == 0
    before = path.read_bytes()
    assert main(local) == 0 and path.read_bytes() == before
    assert main([*command, "add", "local", "--url", "https://other.example"]) != 0
    assert path.read_bytes() == before
    assert main([*command, "remove", "old"]) == 0
    before = path.read_text()
    assert main([*command, "remove", "old"]) == 0 and path.read_text() == before
    for comment in ("# keep", "# existing", "# next section"):
        assert comment in before
    parsed = tomllib.loads(before)
    assert parsed["other"] == {"keep": 1}
    assert parsed["mcp"] == {
        "local": {"command": sys.executable, "args": args},
        "example": {"url": "https://example.com/mcp", "bearer_token_env_var": "EXAMPLE_TOKEN"},
    }
    first = capsys.readouterr()
    assert "sensitive-arg" not in first.out + first.err
    monkeypatch.delenv("EXAMPLE_TOKEN", raising=False)
    assert main(["--config", str(path), "mcp", "get", "example", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["auth_status"] == "missing_env"
    monkeypatch.setenv("EXAMPLE_TOKEN", "secret-value")
    assert main(["mcp", "list", "--json", "--config", str(path)]) == 0
    captured = capsys.readouterr()
    assert "secret-value" not in captured.out + captured.err + before
    assert "sensitive-arg" not in captured.out
    rows = {row["name"]: row for row in json.loads(captured.out)["servers"]}
    assert rows["example"]["auth"] == "bearer" and rows["example"]["auth_status"] == "available"
    assert rows["local"]["transport"] == "stdio"
    assert not marker.exists()


def test_add_creates_default_config_and_roundtrips_stdio(isolate_home, capsys):
    assert main(["mcp", "add", "example", "--", "npx", "-y", "example-mcp"]) == 0
    path = isolate_home / ".wizolt/config.toml"
    assert tomllib.loads(path.read_text())["mcp"]["example"] == {"command": "npx", "args": ["-y", "example-mcp"]}
    assert path.stat().st_mode & 0o077 == 0
    assert main(["mcp", "get", "example"]) == 0
    assert "stdio" in capsys.readouterr().out
    assert main(["mcp", "get", "missing"]) != 0


@pytest.mark.parametrize(
    "options",
    [
        [],
        ["--url", "invalid"],
        ["--url", "https://user:secret@example.com/mcp"],
        ["--url", "https://example.com", "--", "npx"],
        ["--bearer-token-env-var", "TOKEN", "--", "npx"],
        ["--url", "https://example.com", "--bearer-token-env-var", "invalid name"],
    ],
)
def test_invalid_add_writes_nothing(tmp_path, capsys, options):
    path = tmp_path / "config.toml"
    assert main(["mcp", "add", "server", "--config", str(path), *options]) != 0
    assert not path.exists()
    captured = capsys.readouterr()
    assert "secret" not in captured.out + captured.err


def test_credentials_never_render_and_login_rejects_incompatible_transports(tmp_path, capsys):
    path = tmp_path / "config.toml"
    path.write_text(
        '[provider]\nkey = "secret-key"\n[mcp.web]\nurl = "https://user:secret-password@example.com/secret-path?token=secret-query"\n'
        'env_http_headers = {Authorization = "AUTH"}\n[mcp.local]\ncommand = "nope"\nenv = {API = "secret-env"}\n'
        '[mcp.bearer]\nurl = "https://example.com"\nbearer_token_env_var = "EXAMPLE_TOKEN"\n'
    )
    command = ["mcp", "--config", str(path)]
    assert main([*command, "list"]) == 0
    for name in ("web", "local", "bearer"):
        assert main([*command, "get", name, "--json"]) == 0
        assert main([*command, "login", name, "--no-browser"]) != 0
    captured = capsys.readouterr()
    assert "secret-" not in captured.out + captured.err


def test_status_probes_only_selected_servers_and_suppresses_child_stderr(tmp_path, capfd, monkeypatch):
    monkeypatch.delenv("NOT_SET", raising=False)
    path = tmp_path / "config.toml"
    path.write_text('[mcp.missing]\nurl="https://example.com"\nbearer_token_env_var="NOT_SET"\n')
    command = ["mcp", "--config", str(path)]
    marker = tmp_path / "started"
    script = tmp_path / "stdio.py"
    script.write_text(f"""
import sys
from pathlib import Path
print("secret-child-output", file=sys.stderr)
Path({str(marker)!r}).touch()
from mcp.server.mcpserver import MCPServer
server = MCPServer("local")
server.run()
""")
    assert main([*command, "add", "local", "--", sys.executable, str(script)]) == 0
    assert main([*command, "status", "missing"]) == 1
    assert "missing_env" in capfd.readouterr().out
    assert not marker.exists()
    assert main([*command, "status", "--json"]) == 1
    captured = capfd.readouterr()
    assert marker.exists() and "secret-child-output" not in captured.out + captured.err
    rows = {row["name"]: row for row in json.loads(captured.out)["servers"]}
    assert rows["missing"]["reason"] == "missing_env" and rows["local"]["status"] == "connected"


@pytest.mark.parametrize("cancel", [False, True])
async def test_callback_paste_hides_input_and_restores_terminal(monkeypatch, cancel):
    master, slave = pty.openpty()
    with os.fdopen(master, "rb+", buffering=0) as terminal, os.fdopen(slave) as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)
        original = termios.tcgetattr(slave)
        reading = asyncio.create_task(read_callback())
        await asyncio.sleep(0)
        assert not termios.tcgetattr(slave)[3] & termios.ECHO
        if cancel:
            reading.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reading
        else:
            # Signed authorization codes can exceed the terminal's canonical line limit.
            url = "http://localhost/callback?code=" + "x" * 5000 + "&state=hidden"
            await asyncio.to_thread(terminal.write, (url + "\n").encode())
            assert await asyncio.wait_for(reading, 2) == url
        assert termios.tcgetattr(slave) == original


def test_add_beside_dotted_keys_keeps_root_settings_at_the_root(tmp_path):
    path = tmp_path / "config.toml"
    original = 'mcp.a.url = "https://example.com/a"\nother = 1 # top level\n[paths]\ndata_dir = "data"\n'
    path.write_text(original)
    command = ["mcp", "--config", str(path)]
    assert main([*command, "add", "b", "--url", "https://example.com/b"]) == 0
    expected = tomllib.loads(original)
    expected["mcp"]["b"] = {"url": "https://example.com/b"}
    assert tomllib.loads(path.read_text()) == expected
    assert main([*command, "remove", "b"]) == 0
    assert tomllib.loads(path.read_text()) == tomllib.loads(original)
    assert "# top level" in path.read_text()


def test_remove_keeps_following_server_comment_in_place(tmp_path):
    path = tmp_path / "config.toml"
    following = '# about b\n[mcp.b]\ncommand = "server"\n'
    path.write_text('[mcp.a]\nurl = "https://example.com/a"\n\n' + following)
    assert main(["mcp", "--config", str(path), "remove", "a"]) == 0
    assert following in path.read_text()

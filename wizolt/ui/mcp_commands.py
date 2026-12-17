"""Standalone MCP management. Only login and status contact servers."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import os
import re
import stat
import sys
import termios
from typing import NoReturn
from urllib.parse import urlsplit

from wizolt.base import Json
from wizolt.config import Config, ConfigFile, ProviderConfig
from wizolt.mcp import MCPFileTokenStore, MCPManager, MCPServerConfig
from wizolt.mcp.config import has_header, parse_config
from wizolt.mcp.tokens import MCPServerTokens
from wizolt.session import Session


class CommandError(Exception):
    """Only fixed, credential-free diagnostics may cross the CLI boundary."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse otherwise echoes unrecognized arguments, including pasted credentials.
        super().error("Invalid arguments. See --help.")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = Parser(prog="wizolt mcp", allow_abbrev=False)
    parser.add_argument("--config", help="Path to config TOML")
    commands = parser.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("list", "List configured servers and local credentials"),
        ("get", "Show one server and its local credential status"),
        ("status", "Probe one or all servers, including launching local commands"),
        ("add", "Configure a URL or local command"),
        ("remove", "Remove a server from the configuration"),
        ("login", "Sign in with OAuth"),
        ("logout", "Forget a saved OAuth login"),
    ):
        sub = commands.add_parser(action, help=help_text, description=help_text, allow_abbrev=False)
        sub.add_argument("--config", default=argparse.SUPPRESS, help="Path to config TOML")
        if action == "status":
            sub.add_argument("name", nargs="?", help="Only probe this server")
        elif action != "list":
            sub.add_argument("name")
        if action in {"list", "get", "status"}:
            sub.add_argument("--json", action="store_true")
        elif action == "login":
            sub.add_argument("--no-browser", action="store_true", help="Paste the full callback URL from another machine")
        elif action == "add":
            sub.usage = "%(prog)s [--config PATH] name (--url URL [--bearer-token-env-var VAR] | -- COMMAND [ARG ...])"
            sub.add_argument("--url")
            sub.add_argument("--bearer-token-env-var", metavar="VAR")
    # Everything after the delimiter belongs to the child, including --config and --help.
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    args.command = argv[split + 1 :]
    if split < len(argv) and (args.action != "add" or not args.command):
        parser.error("Expected a command after --")
    return args


def check_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        if (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and parts.port != 0
            and parts.username is None
            and not parts.fragment
            and not re.search(r"[\s\\]", url)
        ):
            return
    except ValueError:
        pass
    raise CommandError("Expected an HTTP(S) URL without embedded credentials or a fragment.")


def add(args: argparse.Namespace, path: str, servers: Json) -> None:
    name, command, bearer = args.name, args.command, args.bearer_token_env_var
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
        raise CommandError("Invalid server name.")
    if command:
        if args.url is not None or bearer is not None or not command[0].strip():
            raise CommandError("Specify either a URL or a local command after --.")
        values: Json = {"command": command[0], "args": command[1:]}
    else:
        if not args.url:
            raise CommandError("Specify --url or a local command after --.")
        check_url(args.url)
        values = {"url": args.url}
        if bearer is not None:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", bearer):
                raise CommandError("Expected a bearer token environment variable name.")
            values["bearer_token_env_var"] = bearer
    if name in servers:
        existing = servers[name]
        if isinstance(existing, dict) and all(existing.get(key, [] if key == "args" else None) == value for key, value in values.items()):
            return
        raise CommandError("Server already exists with different settings. Remove it before replacing it.")
    ConfigFile.patch_table(path, ("mcp",), {name: values}, [], expected=servers)


async def read_callback() -> str:
    """Read one hidden line. Cancellation must restore echo without waiting for a blocking input thread."""
    try:
        fd = sys.stdin.fileno()
    except io.UnsupportedOperation:
        return sys.stdin.readline(65536)
    if stat.S_ISREG(os.fstat(fd).st_mode):
        return sys.stdin.readline(65536)
    original = termios.tcgetattr(fd) if os.isatty(fd) else None
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    try:
        if original:
            hidden = original.copy()
            # Canonical input silently drops the tail of long callback URLs, including state.
            hidden[3] &= ~(termios.ECHO | termios.ICANON)
            hidden[6] = original[6].copy()
            hidden[6][termios.VMIN] = 1
            hidden[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, hidden)
        print("Paste the full callback URL (input hidden): ", end="", file=sys.stderr, flush=True)
        loop.add_reader(fd, ready.set)
        line = bytearray()
        while len(line) < 65536:
            await ready.wait()
            ready.clear()
            part = os.read(fd, 4096)
            if original and b"\x04" in part:
                return ""
            if not part or b"\n" in part:
                return (line + part.split(b"\n", 1)[0]).decode()
            line.extend(part)
        raise ValueError("Callback too long")
    finally:
        loop.remove_reader(fd)
        if original:
            termios.tcsetattr(fd, termios.TCSAFLUSH, original)
        print(file=sys.stderr)


async def describe(server: MCPServerConfig, store: MCPFileTokenStore) -> Json:
    method, status = "none", "not_configured"
    if server.auth == "oauth":
        method = "oauth"
        status = await MCPServerTokens(store, server.url).status()
    elif server.bearer_token_env_var or server.env_http_headers:
        method = "bearer" if server.bearer_token_env_var else "env_http_headers"
        variables = [*server.env_http_headers.values()]
        if server.bearer_token_env_var:
            variables.append(server.bearer_token_env_var)
        status = "available" if all(os.environ.get(var) for var in variables) else "missing_env"
    elif server.secret_env:
        method, status = "secret_env", "configured"
    # URLs (even paths), arguments, and environment values may all contain credentials.
    row: Json = {
        "name": server.name,
        "transport": "stdio" if server.command else "http",
        "auto_connect": server.auto_connect,
        "auth": method,
        "auth_status": "invalid_config" if server.error else status,
    }
    if server.url:
        try:
            endpoint = urlsplit(server.url)
            if endpoint.scheme in {"http", "https"} and endpoint.hostname:
                row["origin"] = endpoint.scheme + "://" + endpoint.netloc.rsplit("@", 1)[-1]
        except ValueError:
            pass
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", server.bearer_token_env_var):
        row["bearer_token_env_var"] = server.bearer_token_env_var
    return row


async def authorize(args: argparse.Namespace, config: Config, store: MCPFileTokenStore) -> None:
    name = args.name
    original = config.mcp[name]
    server = parse_config(name, original)
    if server.error or not server.url or server.bearer_token_env_var or has_header(server.env_http_headers, "authorization"):
        raise CommandError("OAuth requires an HTTP server without another Authorization source.")
    if args.action == "logout":
        await store.clear_server(server.url)
        print("Local OAuth credentials cleared.")
        return
    check_url(server.url)
    if urlsplit(server.url).query:
        raise CommandError("OAuth requires a URL without query credentials.")
    # Plain HTTP servers stay usable without authentication until a login actually succeeds.
    config.mcp[name] = {**original, "auth": "oauth"}
    manager = MCPManager(Session(config=config), read_callback=read_callback if args.no_browser else None)
    try:
        await manager.connect_server(name, interactive=True, notify=lambda text: print(text, flush=True))
        if not manager.connected(name) or not await store.has_server_tokens(server.url):
            raise CommandError("OAuth login failed. Check the server and callback, then retry.")
    finally:
        await manager.close()
    if not server.auth:
        ConfigFile.patch_table(config.path, ("mcp", name), {"auth": "oauth"}, [], expected=original)
    print("OAuth login saved.")


async def show(args: argparse.Namespace, config: Config, store: MCPFileTokenStore) -> int:
    manager = None
    if args.action == "status":
        # A local server may write its environment to stderr. Never forward that stream.
        with open(os.devnull, "w") as stderr:  # noqa: ASYNC230 - a local null device
            manager = MCPManager(Session(config=config), stdio_stderr=stderr)
            try:
                await manager.connect_servers(list(config.mcp))
            finally:
                await manager.close()
    rows = []
    for key, raw in config.mcp.items():
        row = await describe(parse_config(key, raw), store)
        if manager:
            if manager.connected(key):
                row.update(status="connected", tools=len(manager.tools[key]), resources=len(manager.resources[key]))
            else:
                row["status"] = "error"
                if row["auth_status"] in {"missing_env", "invalid_config", "logged_out", "expired"}:
                    row["reason"] = row["auth_status"]
                elif manager.authorization_required(key):
                    row["reason"] = "authorization_required"
                else:
                    row["reason"] = "connection_failed"
        rows.append(row)
    if args.json:
        print(json.dumps(rows[0] if args.action == "get" else {"servers": rows}))
    else:
        for row in rows:
            print(row["name"], *(f"{key}={value}" for key, value in row.items() if key != "name"))
        if not rows:
            print("No MCP servers configured.")
    return int(any(row.get("status") == "error" for row in rows))


async def run(args: argparse.Namespace) -> int:
    path = ConfigFile.resolve_path(args.config)
    try:
        data = ConfigFile.read_toml(path)
    except FileNotFoundError:
        data = {}
    servers = data.get("mcp", {})
    if not isinstance(servers, dict):
        raise CommandError("Expected an [mcp] table.")
    if args.action == "add":
        add(args, path, servers)
        print("MCP server configured.")
        return 0
    if args.action == "remove":
        if args.name in servers:
            ConfigFile.patch_table(path, ("mcp",), {}, [args.name], expected=servers)
        print("MCP server removed.")
        return 0
    if getattr(args, "name", None) is not None:
        if args.name not in servers:
            raise CommandError("MCP server not found.")
        servers = {args.name: servers[args.name]}
    if any(not isinstance(raw, dict) or not key.isprintable() for key, raw in servers.items()):
        raise CommandError("Invalid MCP server configuration.")
    config = Config(mcp=servers, path=path, data_dir=Config.data_dir_from(data))
    store = MCPFileTokenStore.for_data_dir(config.data_dir)
    if args.action in {"login", "logout"}:
        await authorize(args, config, store)
        return 0
    if args.action == "status":
        # Local secret_env can reference an inline key even without a usable model.
        config.providers.update({k: ProviderConfig(key=str(v.get("key", ""))) for k, v in ConfigFile.provider_entries(data).items()})
    return await show(args, config, store)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    # SDK diagnostics can contain server responses, requests and failed callback values.
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130
    except CommandError as error:
        print(error, file=sys.stderr)
    except Exception:  # noqa: BLE001 - third-party errors can embed credentials and callback URLs.
        print("MCP command failed. Check configuration and file permissions.", file=sys.stderr)
    finally:
        logging.disable(previous)
    return 1

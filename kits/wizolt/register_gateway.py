import os
import sys

from wizolt.config import ConfigFile


def register_gateway() -> None:
    url = os.environ.get("MCP_GATEWAY_URL")
    token_env = "MCP_SENTINEL_TOKEN_NAME"
    if not url or not os.environ.get(token_env):
        return

    path, _ = ConfigFile.init()
    name = "mcp-gateway"
    servers = ConfigFile.read_toml(path).get("mcp", {})
    if not isinstance(servers, dict):
        raise TypeError("The Wizolt mcp setting must be a table")
    previous = servers.get(name)
    if previous is None:
        values = {"url": url, "bearer_token_env_var": token_env, "auto_connect": True}
    elif not isinstance(previous, dict) or previous.get("bearer_token_env_var") != token_env:
        print("Keeping the existing Wizolt mcp-gateway configuration", file=sys.stderr)
        return
    elif previous.get("url") != url:
        values = {"url": url}
    else:
        return
    ConfigFile.patch_table(path, ("mcp", name), values, [], expected=previous or {})


if __name__ == "__main__":
    register_gateway()

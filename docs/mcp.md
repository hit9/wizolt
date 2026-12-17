# MCP

wizolt can connect to [Model Context Protocol](https://modelcontextprotocol.io) servers and
use tools they provide, such as searching a service or reading shared files. Connect a
**remote server** by URL or start a **local server** with a command. The agent only sees
servers you connect.

## Manage servers from the shell

These commands work without a model provider and make no model requests. They share your
configuration and saved logins with the terminal app and ACP. To use a different configuration,
pass `--config PATH`, for example `wizolt mcp list --config ~/work.toml`. Start a new session
to pick up configuration changes.

```sh
wizolt mcp add sentry --url https://mcp.sentry.dev/mcp
wizolt mcp login sentry
wizolt mcp list
wizolt mcp get sentry --json
```

Adding a URL alone leaves authentication off. A successful login enables OAuth
for that server. Use a URL without query parameters for OAuth sign-in. Repeating the same
`add` leaves the file unchanged. To replace a server, remove it first.

### Sign in over SSH or in a container

```sh
wizolt mcp login sentry --no-browser
```

1. Open the printed link in a browser on another machine and authorize access.
2. The browser redirects to `http://localhost:…/callback`. A connection error there is expected.
   Copy the **entire URL** from the address bar, including everything after `?`.
3. Paste it at the hidden prompt in the original terminal and press Enter. Finish within
   five minutes. No port forwarding or extra command is needed.

Keep the callback URL private. If you restart the command, use the new link.
Wizolt saves the login and refreshes it when the server supplies a refresh token.

### Bearer tokens and local commands

Set the token in your environment and give wizolt only the variable name. For a local
server, put the program and all its arguments after `--`.

```sh
wizolt mcp add example --url https://example.com/mcp --bearer-token-env-var EXAMPLE_MCP_TOKEN
wizolt mcp add local -- npx -y example-mcp
```

### Check a connection

`list` and `get` work offline. They show the authentication method and local credential
state. For example, `refreshable` means the access token has expired and wizolt has
the credentials to request a new one. `available` means the required environment variables are set.

```sh
wizolt mcp status sentry
wizolt mcp status --json
```

`status` contacts the named server, or **all configured servers** if you omit the name.
This **runs local server commands**, including servers with `auto_connect = false`.
It can refresh a saved login and never opens a browser. It reports tool and resource counts
and exits with code 1 if any check fails. The check does not connect other running sessions.

`list` and `status` accept `--json` and return an object with a `servers` array.
`get NAME --json` returns one server object. Look for `auth` and `auth_status` in each entry.

### Sign out and remove a server

```sh
wizolt mcp logout sentry
wizolt mcp remove sentry
```

`logout` clears the saved login for that URL, including other names using the same URL
and data directory. `remove` only deletes the configuration entry. To do both, sign out first.

## Configuring servers

Each server is an `[mcp.<name>]` block.

### Remote (HTTP)

```toml
[mcp.example]
url = "https://example.com/mcp"
bearer_token_env_var = "EXAMPLE_MCP_TOKEN"  # optional: send a bearer token from this env var
# auth = "oauth"                            # optional: use interactive OAuth instead
# auto_connect = true                       # optional: connect at startup (default false)
```

### Local (stdio)

```toml
[mcp.filesystem]
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
# env = { FOO = "bar" }   # optional extra environment variables
# secret_env = { DEEPSEEK_API_KEY = "deepseek" }  # optional: reuse a configured provider key
# auto_connect = true
```

### Options

| Key | Applies to | Meaning |
|---|---|---|
| `url` | remote | Server endpoint (mutually exclusive with `command`) |
| `command`, `args` | local | Program and arguments to launch |
| `env` | local | Extra environment variables for the subprocess |
| `secret_env` | local | Map of environment variable → provider entry (or `secrets.toml` name); injects only those keys |
| `auth = "oauth"` | remote | Authenticate via interactive OAuth |
| `bearer_token_env_var` | remote | Send `Authorization: Bearer <env var>` |
| `env_http_headers` | remote | Map of HTTP header → env var holding its value |
| `auto_connect` | both | Connect at startup instead of on demand (default `false`) |

## Connecting

Servers are <span class="marker"><strong>manual by default</strong></span> — they stay inactive,
and cost nothing, until you connect them. Set `auto_connect = true` for servers you always
want. Ways to connect:

- **`/mcp`** — open the interactive manager and toggle a server on or off.

```{figure} ../snapshots/wizolt-mcp-list.png
:alt: MCP server manager listing all configured servers and their connection status
:width: 600px
:align: center

The /mcp interactive server manager.
```
- **`@server`** in a message — connect on demand. A `.tool` suffix connects the same server; name
  the tool with `MCP(action="describe")` or the tools index. The connection remains active until
  you disconnect it.

```{figure} ../snapshots/wizolt-mcp-mention.png
:alt: Using @server mention to connect an MCP server on demand
:width: 600px
:align: center

Connecting a server on demand with an @-mention.
```
- **`/mcp connect <server> [server ...]`** / **`/mcp disconnect <server>`** — terminal
  fallbacks.
- **`/mcp tools [server]`** — list the tools of connected servers.

You can connect several servers at once. If they need browser sign-in, finish each sign-in
before the next one opens.

Once a server is connected, wizolt can use its tools like any other. Every tool call asks for
{ref}`confirmation <built-in-guardrails>` first; a server's own read-only claim does not skip
the prompt.

## Scripting tool calls

For repeated work, such as checking ten tickets, the agent can use a Python script to make
the calls and return a short summary. See [ToolScript](tools.md#toolscript).

### Authentication

- **Local server** — name the key in `secret_env`, for example
  `secret_env = { DEEPSEEK_API_KEY = "deepseek" }`. wizolt reads that entry's key, or the
  matching `secrets.toml` line, when it starts the server and injects only that variable.
  The key stays out of `config.toml` and your shell.
- **Bearer token** — set `bearer_token_env_var` (or a custom header via `env_http_headers`).
- **OAuth** — set `auth = "oauth"` and use `/mcp connect` to sign in locally, or
  [sign in from another machine](#sign-in-over-ssh-or-in-a-container).
  Disconnecting in the terminal app clears the saved login.

```{admonition} Trust
:class: warning
Local (stdio) servers run programs on your machine, and remote servers receive whatever the
agent sends them. Only connect servers you trust.
```

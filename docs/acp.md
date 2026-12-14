# Editor integration (ACP)

wizolt can run as an [Agent Client Protocol](https://agentclientprotocol.com) agent, so an
editor drives it instead of the terminal. You get the same agent — streaming answers, tool
cards, approval prompts and cancel — rendered inside the editor. Clients that speak ACP
include Zed, T3 Code, JetBrains, Neovim and Emacs.

## Running it

```sh
wizolt acp
```

This speaks JSON-RPC over stdin/stdout; it is not a mode you type into. Point your editor's
ACP agent command at `wizolt acp` (with `--config <path>` to use a specific config, or
`--yolo` to skip approvals). The editor launches it as a subprocess and owns the window.

wizolt reads the same `config.toml` and `secrets.toml` as the terminal, so your providers,
keys and MCP servers are already there. Sign in once on the machine running wizolt; the
editor never needs the keys.

## Docker Sandbox

From the repository root, create an isolated environment with the bundled
[Docker Sandbox workload kit](https://docs.docker.com/ai/sandboxes/customize/author/):

```sh
sbx create --name wizolt-agent ./kits/wizolt
sbx run --name wizolt-agent
```

To connect an ACP client, configure it to launch the following command over stdio:

```sh
sbx exec -i --no-progress wizolt-agent wizolt acp
```

The kit installs Wizolt from a pinned release commit using that commit’s
`uv.lock`. Configure your provider and its access inside the sandbox before
sending the first prompt.

The kit connects the default Wizolt profile to Docker’s MCP gateway at startup.
To give the sandbox a registered server, run `sbx mcp load <server> --sandbox wizolt-agent`
on the host. In an existing terminal session, run `/mcp connect mcp-gateway` to
refresh the tool list. In ACP, open or resume a session to discover the changes.
The gateway handles the upstream service credentials.

## What this release does

- One conversation per session, in the directory the editor opens.
- Text prompts, streamed answers and reasoning, a card per tool call, and an approval prompt
  before a mutating tool runs. Choose **Always allow** to remember an approval for this tool in the current session.
  Calls that require individual approval, including spawning or archiving an agent, ask each time.
- Cancel from the editor stops the turn.
- Send a follow-up while it is working. If the final model request has already started, wizolt
  runs the follow-up in a new turn.
- Clients can also target only the running turn: the `_session/steering` extension (advertised
  as `_meta.steering` in the initialize response) appends one text note to the current turn and
  answers `injected` immediately. If the turn has ended or is cancelling, the note comes back
  undelivered (`promptRequired`) and nothing starts — sending it as the next prompt stays your
  choice. The note is plain text: it runs no commands and answers no approvals.
- List saved sessions and resume one: the editor can load a past session (its history replays
  into the window) or resume it without replay, and close it when done.
- Switch approval mode (Default asks before a mutating tool; YOLO auto-approves) and pick the
  model, provider, reasoning effort and API wire from the editor. The model list offers the
  provider's remote models alongside your configured ones, already in the reply that opens or
  resumes a session or switches provider. Fetching that list can add up to 10 seconds to those
  replies. Sessions share the listing when their endpoint, credentials, API wire and request headers
  match. Use `/models` to refresh the picker. If the refresh fails, your last listing stays available.
- Prompt commands: `/model`, `/provider`, `/reason`, `/api`, `/yolo`, `/strict`, `/status`,
  `/name`, `/language`, `/set`, `/ps`, `/mcp` (status or `tools`), `/skills`, `/config`, `/catalog`
  (status), `/models` (remote discovery), and `/compact` (compacts at the next turn).
- Image prompts: attach an image and wizolt sees it, stored as a session asset.
- The editor shows your context usage and the agent's plan (from `Note`) as it works, plus
  compaction progress and image-routing notices when the editor supports them.
- Editors that support subagents show each child session with its own tool cards, approvals and
  answers. In other editors, children run in the background and tools that need a new approval
  are unavailable to them.
- Delete a saved conversation along with its child sessions, history and attachments. Close the
  session in every editor and terminal first.
- Attach embedded context to a prompt: text or image resources, and resource links.

## What it does not do yet

- The terminal's picker-based commands (`/agents`, `/sessions`, `/theme`, …) and MCP
  connect/disconnect are not exposed; use the editor's selectors or the terminal for those.
- Editors that support form elicitation show `Ask` questions as forms. In other editors,
  answer clarification questions by sending a normal reply. Tool approvals remain available.
- MCP servers come from your wizolt config. Servers the editor passes in are ignored.

## Safety

The same boundary as the terminal applies: wizolt edits files and runs commands where it
starts, with **no sandbox of its own**. Approvals gate mutating tools unless you pass
`--yolo`. See [Safety](safety.md).

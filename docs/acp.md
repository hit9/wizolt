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

## What this release does

- One conversation per session, in the directory the editor opens.
- Text prompts, streamed answers and reasoning, a card per tool call, and an approval prompt
  before a mutating tool runs. Approve once, or always-allow that tool for the session.
- Cancel from the editor stops the turn.
- Send a follow-up while it is working: the message joins the running turn instead of being rejected.
- List saved sessions and resume one: the editor can load a past session (its history replays
  into the window) or resume it without replay, and close it when done.
- Switch approval mode (Default asks before a mutating tool; YOLO auto-approves) and pick the
  model, provider, reasoning effort and API wire from the editor.
- Prompt commands: `/model`, `/provider`, `/reason`, `/api`, `/yolo`, `/strict`, `/status`,
  `/name`, `/language`, `/set`, `/ps`, `/mcp` (status or `tools`), `/skills`, `/config`, `/catalog`
  (status), `/models` (remote discovery), and `/compact` (compacts at the next turn).
- Image prompts: attach an image and wizolt sees it, stored as a session asset.
- The editor shows your context usage and the agent's plan (from `Note`) as it works, plus
  compaction progress and image-routing notices when the editor supports them.
- Subagents the agent spawns appear as child sessions, each with its own live tool cards and answer.
- Delete a saved session from the editor (an open session must be closed first).
- Attach embedded context to a prompt: text or image resources, and resource links.

## What it does not do yet

- The terminal's picker-based commands (`/agents`, `/sessions`, `/theme`, …) and MCP
  connect/disconnect are not exposed; use the editor's selectors or the terminal for those.
- An `Ask` question becomes a form you answer in the editor when the editor supports elicitation;
  otherwise it is dismissed.
- MCP servers come from your wizolt config. Servers the editor passes in are ignored.

## Safety

The same boundary as the terminal applies: wizolt edits files and runs commands where it
starts, with **no sandbox of its own**. Approvals gate mutating tools unless you pass
`--yolo`. See [Safety](safety.md).

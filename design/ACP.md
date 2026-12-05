# ACP agent boundary

How wizolt acts as an [Agent Client Protocol](https://agentclientprotocol.com) agent: an editor
launches `wizolt acp` as a subprocess and drives one turn loop over JSON-RPC stdio. This records
the boundary and the decisions that are easy to lose; the user-facing surface is `docs/acp.md`.

## Where it sits

`ui/acp/` is a frontend sibling of `ui/cli/`, not a reuse of `CommandLoop`. `CommandLoop` owns the
terminal stack (Presentation, View, themes, prompt-toolkit); an ACP peer renders from structured
events and has no terminal. The server therefore drives `Agent.run` directly on its own loop —
the embedding boundary [One loop owns the session](DESIGN.md#one-loop-owns-the-session) already
permits — and never imports `ui/cli`. `__main__` dispatches `acp` before the interactive CLI
loads, the way `plugin` is dispatched, so the mode pays none of the terminal import cost.

Three modules, each one job:

- `transport.py` — JSON-RPC 2.0 over newline-delimited stdio. Framing, dispatch, request
  correlation. No wizolt knowledge.
- `server.py` — protocol methods, one wizolt session per `sessionId`, session assembly and the
  fixed shutdown order. Declares capabilities honestly.
- `bridge.py` — one agent's `UiHooks` reports → `session/update`; the approval seam →
  `session/request_permission`. Presentation only; it never touches session state or the turn.

## Timelines

Full-duplex, three kinds per connection: a stdin reader that parses and dispatches (each request
its own task, so `session/cancel` arrives while a prompt turn is parked), one stdout writer that
serializes frames from a queue, and one turn task per active session. A synchronous hook callback
only enqueues — it never blocks on the peer. This is the Communication principle: separate send
and receive timelines, never wait on the other side before reading the next frame.

## The two seams (protocol-neutral, not ACP-shaped)

The engine already reports through `UiHooks`; ACP needed two facts it did not yet carry:

- `on_tool_event(ToolEvent)` — a structured tool-call lifecycle (`pending` / `in_progress` /
  `completed` / `failed` / `refused`). Every dispatched call reports `pending` exactly once and one
  terminal phase; `in_progress` fires only when core execution begins, so a refused call never
  claims to have run. The runner fires `pending` at the batch dispatch points (`_run_batch`,
  `run_nested`), `in_progress` at the execution sites, and the terminal phase in
  `finish`/`reject`/`skip_message`/`builtin_echo_message`/the plugin-produced branch. The textual
  log through `output_fn` is independent: an embedding may want either without the other.
- `permission_request(call, tool, remember) -> (confirmed, reason)` — `confirm()` consults it after
  shell-hook permissions settle, instead of drawing the typed/form prompt. It returns `confirm()`'s
  own contract; a cancelled prompt is `(False, "")`. `None` keeps the interactive prompt, so the
  CLI is unchanged.

Both default to `None`. They are general embedding seams, not ACP specialization: a test or another
structured frontend uses them the same way.

## Decisions worth keeping

- **The answer is streamed, with a fallback.** `on_stream("output")` becomes message chunks and
  `reasoning` becomes thought chunks; `output_done` is the CLI's internal promotion signal and is
  ignored. Each settled assistant message reaches the bridge through the engine's output callbacks.
  It publishes any text still missing from that message's stream, including narration before tool calls.
- **Closed cards are the bridge's job.** Cancellation settles unanswered calls into history
  without a runner event, so the bridge tracks announced-but-unsettled calls and closes any left
  open as `failed` when the turn ends. No spinner is stranded in the editor.
- **`sessionId` is `session.uid`.** `create_session` gained a `cwd` parameter because ACP's
  `session/new` carries an absolute working directory; `Session.cwd` already drives path
  resolution and the persistence partition, so no `chdir` is needed and several sessions can
  share one process.
- **Capabilities are declared, not assumed.** `loadSession` and `sessionCapabilities`
  (`list`/`resume`/`close`) are advertised, plus image prompts, approval modes, model switching and a
  small command set. Elicitation is used only when the client advertises it; client `fs`/`terminal`
  stay deferred, not silently half-done. Editor-provided `mcpServers` are accepted and ignored:
  wizolt uses its own configured servers rather than merging a second config model.
- **Commands are ACP-native, not the CLI's.** The terminal command handlers need a `CommandLoop`
  (pickers, modals) that `ui/acp` must not import, so the server runs a small non-interactive set
  (`/model`, `/provider`, `/reason`, `/api`, `/yolo`, `/strict`, `/status`, `/compact`) itself, invoked
  as a `/name args` prompt. Model, provider, reasoning and API are also `select` config options
  (`session/set_config_option`), so the editor can offer dropdowns; a switch refreshes the whole option
  group. The pure provider-override
  bookkeeping (`record_provider_override`, `realign_reasoning`) sank to `session/overrides.py` so both
  frontends record a runtime switch identically and a later resume restores it. `/compact` sets the
  existing manual-compaction flag (spent at the next request) rather than duplicating the CLI's
  compaction stack. Modes map to the runtime `yolo` toggle the runner already reads per tool call.
- **Images ride the existing pipeline.** An `image` block's base64 is decoded to a temporary file
  that `ImageInputs.load` inspects and copies into the session's content-addressed assets; the prompt
  becomes a `UserInput` with one marker per image, and `Agent.run` admits it as the terminal does. No
  second image store.
- **Ask maps to one elicitation form.** When the client advertises `elicitation.form`, `question_fn` sends
  `elicitation/create` with a string property per question (an `enum` for choices); an accept returns
  the answers, a decline or cancel returns `DISMISSED`, exactly the CLI's dismissal. Without the
  capability the question is dismissed as before.
- **Steering reuses the terminal queue.** v1's prompt turn is sequential, but a prompt that arrives
  mid-turn is not rejected: it is enqueued via `session.enqueue_user_input` (the typed-ahead path the
  engine claims at the next request boundary), and its response stays pending until the running
  turn has settled. A follow-up that missed the final request starts another turn before the reply.
  Slash commands still run immediately.
- **Usage and plan are read-only projections.** `usage_update` reads `session.context_fill()` (the
  status bar's own source) at turn end; the basic `plan` checklist projects `session.state.plan` when
  a `Note` call completes. Both reuse existing state through the bridge's own wiring — the terminal's
  hooks stay untouched, so TUI behavior is unchanged.
- **Notices and compaction are capability-gated.** `notice` (image routing) and `compaction_update`
  go out only when the client advertises `session.notices` / `session.compaction`; without the notice
  capability an image notice falls back to an agent message. `allow_always` is an ACP-scoped per-tool
  memory in the bridge, never the terminal's. `/set` shares `apply_set_value` (sunk to
  `session/overrides.py` with the key map); `session_info_update` carries the title on `/name`.
- **Read-only reports are shared, not duplicated.** `/skills`, `/config` and `/catalog status` call
  `ui/reports.py` (terminal-free); `markdown_table` sank to `ui/tables.py`. The terminal commands
  delegate to the same cores. Only the local terminal includes configured header values. Mutating actions (skill
  trust/reload, catalog sync) stay terminal-only.
- **Remote discovery feeds the model picker.** `session/new`, `session/load`/`resume` and provider
  switches call `model/discovery.py` (terminal-free, shared with the terminal picker) before
  replying and merge its listing with the configured models: a client must be able to pick a
  discovered model from the receipt itself, before its first prompt — a later `config_option_update`
  would race the client's immediate `set_config_option`. The listing is cached per provider identity
  (endpoint, key, wire and effective request headers, hashed) for the connection's lifetime and concurrent callers
  share one in-flight listing. A late listing is stored under the identity it was fetched for, so it
  never surfaces under another provider even if the originating session already switched away.
  Discovery stays best-effort: a lookup has a ten-second deadline, failures leave the cache intact, and
  only opening a session or changing provider/api retries it. `/models` forces a fresh listing and
  announces the updated picker, including when a successful empty listing clears retired models.
- **Subagents reuse the group's seams.** When the client advertises `subagents`, `AcpSubagents`
  wires the existing `on_created`/`on_changed`/`on_archived`/`driver` callbacks: announce each child via `subagent_update` on its parent, route the
  child's events through its own `AcpBridge`, and drive child turns with `Agent.run`. The subagent core
  is unchanged; the terminal wires the same seams.
- **History replay is structured, not terminal.** `session/load` streams the durable transcript
  back through `bridge.replay_history` — user/assistant chunks and tool cards paired with their
  stored results — reusing the same low-level helpers as `cli/resume.py` (image labels, reaction
  split, codec internals) without importing the terminal stack. `session/resume` restores context
  without replay; both share `load_session`'s writable lease and skill reload.

## Error and shutdown strategy

Standard JSON-RPC codes (`-32700` parse, `-32601` unknown method, `-32602` bad params, `-32603`
turn failure). A cancelled turn returns `stopReason: cancelled`, not an error frame — the prompt
handler catches `CancelledError` itself. EOF closes the connection, which cancels and awaits the
turn tasks; `server.close()` then runs the fixed order from DESIGN.md: close agent resources
(joins subagents, jobs, model, MCP) and release each session's lease. A session that fails assembly
releases its own lease before the error propagates.

## Phased plan

1. **Done:** baseline chat, structured tool cards, allow-once/reject approval, cancel.
2. **Done:** session load/list/resume/close from the snapshot store; structured transcript replay.
3. **Done:** approval modes (Default/YOLO), model switching as a `select` config option, and
   `/model` `/reason` `/compact` as `available_commands`. Plan updates from Note remain deferred.
4. **Done:** image prompts through `image.py` and elicitation for Ask (when the client supports it).
   Client `fs`/`terminal` remain deferred — wizolt does its own IO, so these stay optional.

## Deferred

- **Next-turn queueing.** wizolt can hold an input for a fresh turn (`enqueue_user_input(next_turn=True)`,
  which `claim_user_inputs` skips and the terminal loop drains after the current turn). Over ACP this
  needs a client signal v1 does not standardize (a `_meta` extension, or v2's prompt-lifecycle) plus a
  server drain that runs each held input as its own turn, resolving that prompt's response at its own
  turn end — unlike steering, which joins the live turn. Low value before v2 (no real client triggers
  it), so it waits for the standard rather than a private extension.
- **Client `fs`/`terminal` delegation**: route IO through the editor only on a demonstrated need.
- **`authenticate`/`logout`, audio prompts**: not advertised. `session/delete` (rejects an open
  session; the snapshot store holds the family lease while removing logs, sidecars and assets) and
  embeddedContext (text/image resources, resource links) are done.

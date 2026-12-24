# Changelog

## Unreleased

## 0.85.2 - 2026-12-24

- Memory now defaults to off. Use `/memory on` to enable learning, recall and the Memory tool. Explicit settings and saved memories are preserved.
- Memory extraction keeps local tool settings unchanged to support prefix caching. Active provider-side tools trigger a shorter request without tools. Returned calls are rejected without execution. Updated the configuration guide and added offline tests for Chat, Responses and Anthropic.

- Refreshed the [performance reference](https://github.com/hit9/wizolt/blob/v0.85.2/benchmarks/README.md#0852-release-reference) and repeated the snapshot and read measurements. All 12 output digests matched the previous release.

## 0.85.1 - 2026-12-23

- System One memory scoring can reuse an existing provider whose HTTPS base URL ends in `/v1`. Set `memory.systemone_model` to choose a decision model without changing chat or extraction. Added configuration examples and offline routing tests.

- Refreshed the [performance reference](https://github.com/hit9/wizolt/blob/v0.85.1/benchmarks/README.md#0851-release-reference) and repeated the replay and plugin measurements. All 12 output digests matched the previous release.

## 0.85.0 - 2026-12-23

- Added default-on long-term memory for project decisions and user preferences. Ask wizolt to remember or forget facts, manage local Markdown files with `/memory`, or use `/memory off` to stop automatic learning and recall. Extraction uses extra model tokens. Includes [configuration guidance](https://wizolt.readthedocs.io/en/latest/configuration.html#memory) and offline tests for provider requests, cache reuse, project isolation and manual edits.

- Memory extraction follows the final model route and disables tool calls. Long turns keep the opening request and final answer. Conflicting edits now report an error, failed batches roll back, and a busy memory directory leaves the work pending for retry. Added regression tests for all three model protocols and cancellation during a save.

- Updated the [performance reference](https://github.com/hit9/wizolt/blob/v0.85.0/benchmarks/README.md#0850-release-reference). On Linux ARM64 with CPython 3.14.7, ten simulated headless turns took 15.10 ms on `d2116a30` and 18.01 ms on `ef9d8bd2` in the alternating repeat. On the new revision alone, enabling memory added about 1.1 ms across ten turns. These local tests exclude model latency and extraction.

- Wizolt now asks for short, direct replies with a bold takeaway for each question in a list. Ordinary answers skip unnecessary code references. Code reviews still include file paths and line numbers.

## 0.84.2 - 2026-12-19

- Added `wizolt mcp` commands to manage HTTP and stdio servers, inspect credentials offline, and check live status for one or all servers. OAuth login supports pasting a callback URL over SSH with `--no-browser`. The CLI, terminal app and ACP share saved logins. Includes offline tests and a [command guide](https://wizolt.readthedocs.io/en/latest/mcp.html).

- Fixed OAuth refresh after restarting with a separate authorization server. Both login paths validate callbacks without echoing denial details. Long pasted redirects, expired client registrations and TOML files with dotted keys now have regression coverage. [Benchmark comparison](https://github.com/hit9/wizolt/blob/v0.84.2/benchmarks/README.md#mcp-cli-review).

- Fixed daily update checks across restarts. A failed first check waits 24 hours before retrying. A cancelled check or a timestamp in the future allows a retry at the next startup. Malformed PyPI responses and withdrawn releases no longer trigger upgrade notices. Added offline regression tests.

- Updated 16 locked dependencies, including openai 3.66.0, httpx2 and httpcore2 2.18.1, pydantic 2.14.4, wcwidth 0.9.6 and Ruff 0.17.7. All targets passed the seven-day cooldown, PyPI withdrawal and OSV checks. Verified all 263 changed artifact hashes and sizes against PyPI. The lock adds no package names. Set the pytest-asyncio fixture loop scope explicitly to match the existing per-test loops.

- Refreshed the [release benchmarks](https://github.com/hit9/wizolt/blob/v0.84.2/benchmarks/README.md#0842-release-reference). All 12 output digests matched the remeasured 0.84.1 reference on Linux ARM64 with CPython 3.14.7.

## 0.84.1 - 2026-12-14

- ACP clients without form support now get clarification questions in chat. Wizolt hides the Ask tool and keeps permission prompts available.

- Added a Docker Sandbox workload kit for running Wizolt in a terminal or through an ACP client, with automatic connection to the sandbox MCP gateway.

- Fixed an intermittent failure in the MCP batch-connect test when the status bar spinner wrapped between renders.

## 0.84.0 - 2026-12-05

- Refreshed the release performance reference on Linux ARM64 with CPython 3.14.7. All 12 benchmark output digests matched the remeasured 0.82.0 reference. [Measurements](https://github.com/hit9/wizolt/blob/v0.84.0/benchmarks/README.md#0840-release-reference).

- Skill hooks and pre-approved tools follow the loaded copy across reload and resume. Switching to a different same-named copy requires loading it. Older snapshots with name-only activations restore a sole installed copy and require a fresh load for ambiguous names.
- ACP model discovery now scopes shared listings to the effective request headers, including expanded session IDs, and bounds each lookup to ten seconds. A successful empty refresh clears retired models. Failed or malformed responses keep the last good list, and a provider switch during refresh discards the stale command output.
- Opening `/status` during a turn preserves its context calibration estimate. The open panel tracks skill and hook counts, context estimate changes and plan edits.
- Checkpoints include in-place changes to nested tool arguments. Only the digest of frozen record fields is cached. At the 400-record retention limit, the checkpoint probe’s median incremental save rose from 3.12 to 3.67 ms. [Measurements](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#mutable-tool-arguments-in-checkpoints).

- Fixed a Python 3.11 process abort when quitting while the startup import warm-up is still running (`FATAL: exception not rethrown`, SIGABRT). The warm-up thread is no longer a daemon abandoned at interpreter finalization: exit now waits out the one import already in flight and skips the queued modules, so an immediate `/exit` after startup stays clean and bounded instead of racing finalization through a native SDK frame.

- The ACP model picker now offers the provider's remote models alongside the configured ones. `session/new`, `session/load`/`resume` and provider/api switches merge `available_models`, the provider's `/models` listing and the current model (deduplicated) before replying, so a client can pick a discovered model in the same session before its first prompt. The listing is cached per provider identity (endpoint, credentials, wire, entry headers; hashed) for the connection's lifetime, concurrent callers share one in-flight listing, and a failed or slow discovery falls back to the configured models, and a late listing is stored under the provider identity it was fetched for, never shown under another provider. Model and reasoning changes never refetch, `/models` forces a fresh listing and updates the picker (a failed refresh keeps the last good list), and closing a session cancels its pending discovery wait without leaking the session lease.

- Snapshot checkpoints no longer re-serialize retained tool output. Tool records and errors are frozen dataclasses. The codec memoizes their immutable fields’ digest on the session by object identity and prunes evicted entries on the next marker pass. The on-disk tool record format is unchanged. The initial record-cache benchmark, before the nested argument fix above, used a session holding 400 tool records at the 6k-token output cap (~24KB each) plus a ~512KB compacted conversation (Linux ARM64, CPython 3.14.7, nine samples per metric, before revision `616e47b8`). Marker 22.8 → 1.3 ms, empty delta 23.8 → 1.4 ms, one incremental save 24.7 → 2.8 ms. [Measurements](https://github.com/hit9/wizolt/blob/0a11f81c/benchmarks/README.md#snapshot-record-cache-branch-review).

- The open `/status` panel now keeps its figures current: each repaint compares a cheap fingerprint of the session data (request counts, last prompt, context epoch, turn status, group counts, activity counts, MCP connections, the update check, polled job statuses, the agent's Note) and recollects the snapshot only when it changed, preserving the active tab and scroll position. Recollection is a pure read: the context-estimate rebuild moved to opening a report, so the render path never rewrites the calibration anchor mid-request. The printed summary and `/status full` stay frozen records. Inspired by codex's live `/status` modal (openai/codex #64772).

- An untrusted project skill no longer hides a same-named user skill. While a repository's command-running copy is held back pending `/skills trust`, the strongest same-named copy that needs no trust (a user skill, or an instructions-only project copy) takes its place instead of the name disappearing; `/skills` still lists the held copy under Untrusted, and trusting the repository restores the project copy's precedence. `Skill.overrides` now keeps the hidden skill copies themselves rather than their locations, so the library can fall back along the chain. `/skills trust`, `untrust` and `reload` report a copy switch (`Switched:`) when a name stays but its visible copy changes.

## 0.83.0 - 2026-12-02

- Added `design/SECURITY_AUDIT.md`: a dependency and source security audit of 0.82.0 (`e5190df8`). All 59 locked packages are clean against OSV and PyPI yanks. The source review records two high-severity Bash read-only allowlist gaps (auto-approved secret reads; `rg --hostname-bin` / `file -C` execution and write bypasses, verified with harmless local probes), a medium MCP annotation-trust confirmation bypass, and four hardening items, with fix options and regression-test suggestions. No code behavior changed.

- Fixed the security findings recorded in `design/SECURITY_AUDIT.md` (S1-S3, L1-L3). Bash read-only auto-approval now requires every path operand to resolve inside the workspace (globs expanded, symlinks followed, execution `workdir` included), rejects unquoted `$` expansion, drops `printenv` from the allowlist, refuses jq's `env`/`$ENV` builtins, and guards `rg --hostname-bin`, `file -C`, `date -s`, `hostname` setters and `git --ext-diff`/`--textconv`; single-quoted `$` (sed's `$p`, grep's `foo$` anchor) and ordinary in-workspace inspection stay prompt-free. MCP tool calls always ask for confirmation: a server's own `readOnlyHint`/`destructiveHint` annotations can no longer remove the prompt (`MCPManager.tool_needs_confirmation` removed). Session snapshot logs, sidecars and the latest pointer are written owner-only (0600, existing files tightened) under a 0700 project shard. Regression tests cover the classifier samples, symlink/workdir boundaries, MCP hint trust and file modes; user docs (safety, MCP, getting-started) updated.

- The guarded plugin-scenario test gives worker startup 2s instead of 0.3s: the deadline bounds every worker call, and 0.3s raced startup on loaded CI runners (the expected update never arrives, so the assertion is unchanged).

## 0.82.0 - 2026-12-02

- Update the master performance reference after merging the ACP steering and MCP OAuth work, remeasuring the 0.81.0 reference revision (`65e062f6`) on the same Linux ARM64 / CPython 3.14.7 environment with nine samples per timing metric: all 12 output digests matched. Three >10% median increases in the full run did not repeat in an isolated four-round paired repeat (ten headless turns without hooks 13.60 vs 14.19 ms, skills turn rescan 0.513 vs 0.571 ms, twenty reads without hooks 5.85 vs 5.78 ms); retained memory in the two-width replay probe grew by 3,951 bytes. [Measurements](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#0820-release-reference)

- ACP adds the `_session/steering` extension: append one text note to the running turn only. The check and enqueue share one event loop step, so a turn that ends concurrently can no longer swallow the note into a fresh turn (the race in concurrent `session/prompt` steering). An idle, ended or cancelling session returns `{"outcome":"promptRequired","reason":"noRunningTurn"}` without consuming the input; unknown sessions, empty text, stray attachment markers, malformed `_meta` and unsupported blocks are distinguishable errors. A note the turn never consumed (cancelled, failed, or persisted across a crash) is dropped instead of replaying into a later prompt. The initialize response advertises `_meta.steering = {"supported": true, "idleBehavior": "promptRequired"}`. Existing `session/prompt` behavior is unchanged.

- Remote MCP servers over OAuth reconnect once after this upgrade. wizolt now registers itself as a public client (PKCE, `token_endpoint_auth_method=none`) instead of the RFC 7591 default `client_secret_basic`, whose token requests sent a Basic authorization header together with a `client_id` in the body; strict servers such as Sentry answered `400 invalid_request`, "Client must not use multiple authentication methods". Credentials stored with the secret method are replaced and the server registered again, rather than failing until the token file is deleted by hand.

## 0.81.2 - 2026-12-01

- The input starfield no longer fades out after 15 seconds of quiet, and it now also frames the empty follow-up prompt while a turn runs. It still hides the moment you type and stays off for approvals and inline prompts; the idle clock and fade (`StarfieldControl.visibility_fn`) are gone.

## 0.81.1 - 2026-11-30

- Fix the CI lint failure caused by an unused Ruff suppression in session ID generation.

## 0.81.0 - 2026-11-30

- Resume by project reads the selected snapshot under its lease, including when two projects have the same session ID. Headless Ask events include optional choice previews and the recommended index. Rejections for invalid string input IDs echo the ID and target so callers can match the receipt.
- Flat provider configurations keep nested headers, model overrides, compaction settings and request fields together. Secret lookup, key migration and the usage plugin recognize the same provider.

- Headless runs preserve the caller’s terminal blocking mode and accept literal Unicode attachment markers in text. A disconnected stdout pipe now interrupts a pending run and releases its session for resume.

- Headless runs accept `--prompt-file PATH`, show a pending reply template on malformed stdin and return exit code 1 with `stop_reason: "step_limit"` at the agent step limit. Terminal turn events include the last main request model and wire, per-run usage and cumulative session usage.

- Headless JSONL inputs accept caller IDs and return replayable delivery receipts. Ask validates the whole batch before resuming. Approval clients must now send `cmd: "permission"` with `decision: "allow"` or `"reject"`.

- `wizolt --help` includes the CLI command map, script examples, JSON output formats and headless exit codes. `wizolt run --help` shows JSONL input examples for tool approvals, Ask choices, mid-turn steering and cancellation.

- `wizolt run -c` (or `--last`) continues the latest session in the current project. `--provider`, `--model` and `--wire` select the provider, model and request protocol for a single invocation. `wizolt providers`, `wizolt models [--provider NAME]` and `wizolt wires` list the available choices and accept `--json`.

- Headless JSONL supports redirected files and drains buffered events before exit. Announced session IDs can be resumed after startup failure. Resume checks the working directory and restores saved subagents.

- The default session retention window is now 60 days (`runtime.session_retention_days`, was 7); `0` still keeps sessions indefinitely.
- Add a headless frontend for scripts and bots: `wizolt run --json "task"` runs one session over plain pipes (no TTY, no PTY, no ACP) and emits JSONL events — session id first, then turn progress, parked questions, steering acknowledgements and the final result; diagnostics stay on stderr. stdin answers questions (`answer`) and approves tools (`permission`), corrects the running turn (`steer`, acknowledged delivered or not, never a new task once the turn ended) and cancels. `wizolt run --resume <id>` continues a saved session in a new process; `wizolt sessions --json` lists them. Without `--json`, `run` prints only the final answer. See [Headless runs](https://wizolt.readthedocs.io/headless.html).
- Fix ACP `session/load` replay showing empty tool cards: the durable transcript strips tool bodies, so replay now reads the retained result text from the session; a call with no stored result replays as failed instead of completed.
- ACP approval honors an `allow_always` answer even when the option was not offered (a client repeating its remembered choice); it is only remembered when the option was offered. Session deletion now removes the snapshot even when an assets directory or sidecar cannot be removed, matching the expiry sweep.
- ACP frames are written as raw UTF-8 instead of `\uXXXX` escapes, roughly halving wire bytes for CJK text.
- Request preparation is cheaper: `ProviderPolicy.resolve` memoizes its last result per policy instance (one request resolved the same entry about ten times), `Text.clean` skips the UTF-8 round trip for ASCII text, and `Read` computes its targets once per call. On Linux ARM64 / CPython 3.14.7, preparing a 1 MB request moved from 8.82 to 5.78 ms and ten headless turns without hooks from 29.36 to 13.63 ms; all 12 output digests matched and an isolated repeat found no terminal-projection regression. [Measurements](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#dev33-branch-review)
- Remove dead code: two unused source-error constants, keyword parameters no caller passes (`Runner.finish(store=)`, `Runner.tool_message(artifact_path=)`, `Runner._run_in_executor(executor=)`, `ConfigFile.set_ui_value(overwrite=, expected=)`, `Presenters.render(context=)`, `running_line(source=)`, `choice_application(on_focus=)`) with their unreachable branches, and the `markdown_table` re-export left in `ui/render.py` after the move to `ui/tables.py`.
- Update the [master performance reference](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#master-reference-after-dev33) after merging dev33, remeasuring the 0.80.0 reference revision on the same environment: ten headless turns without hooks 27.71 → 14.01 ms, preparing a 1 MB request 7.73 → 5.75 ms, all 12 output digests matched; the only >10% median rise is a sub-millisecond probe at the timer's noise floor.

- Refresh the [release performance reference](https://github.com/hit9/wizolt/blob/v0.81.0/benchmarks/README.md#0810-release-reference) for the terminal and shared engine.

## 0.80.0 - 2026-11-29

- Show effective tool arguments in ACP approval requests after plugin rewrites. Deliver interim and final assistant messages across mixed streaming modes, and let cancellation cleanup finish when an editor cancels again or closes the session.

- Fix ACP steering responses and late follow-ups over stdio, accept image-sized frames, and keep embedded resources from invoking prompt commands.
- Honor per-call approval requirements, negotiate form and subagent support, and deliver non-streamed child answers. ACP configuration reports show header names. The terminal’s `/config` retains its configured header values.
- Share ACP session startup and shutdown across new and restored sessions. Session deletion now takes the family lease and removes child logs, history and attachments. The startup retention sweep still expires the log when an attachment or sidecar cannot be removed. Persist editor model switches and manual compaction requests for saved sessions.

- Add an Agent Client Protocol frontend: `wizolt acp` runs wizolt as an ACP agent over stdio, so editors such as Zed, T3 Code, JetBrains and Neovim can drive it. This first revision covers baseline chat with streamed answers and reasoning, a structured card per tool call, allow-once/reject approval in the editor, and cancel; client file-system and terminal delegation are not yet advertised. See [Editor integration](https://wizolt.readthedocs.io/acp.html).
- Add two protocol-neutral embedding seams to `UiHooks`: `on_tool_event` (a structured tool-call lifecycle) and `permission_request` (structured approval). Both are keyword-only and default to `None`, preserving the positional arguments of existing frontends.
- ACP session management: `session/list`, `session/load` (replays the saved transcript into the editor as structured updates), `session/resume` (restores context without replay) and `session/close`, backed by the snapshot store and its writable lease.
- ACP modes and configuration: switch between Default (approve mutating tools) and YOLO from the editor, pick the active model through a config option, and run `/model`, `/reason` and `/compact` as prompt commands. The pure provider-override helpers (`record_provider_override`, `realign_reasoning`) moved to `session/overrides.py`, shared by the CLI and ACP.
- ACP image prompts and elicitation: attach images (stored as session assets through the existing image pipeline), and answer an `Ask` question through the editor's elicitation form when the client supports it; a decline is the same dismissal as the terminal.
- Add an ACP wire-conformance test: the real `wizolt acp` subprocess is driven over stdio and every non-model response and notification is validated against the vendored official v1 JSON schema (`tests/fixtures/acp_schema_v1.json`). No new dependency — `jsonschema` is already required.
- ACP steering: a `session/prompt` that arrives during an active turn is queued into the running turn (the terminal's typed-ahead path) instead of rejected; its response resolves when the turn ends.
- ACP usage and plan updates: the editor receives `usage_update` (context tokens, from the same source as the status bar) at turn end and a `plan` checklist whenever a `Note` call completes. Read-only projections through the ACP bridge; terminal behavior is unchanged.
- ACP selection and commands: model, provider, reasoning effort and API wire are now `select` config options (`session/set_config_option`), and the prompt command set grows to `/model`, `/provider`, `/reason`, `/api`, `/yolo`, `/strict`, `/status` and `/compact`. Picker-based terminal commands stay out.
- ACP observability and approval: `session_info_update` (title via `/name`), capability-gated `notice` (image routing) and `compaction_update`, and an `allow_always` permission option remembered per tool for the session. New prompt commands `/name`, `/language`, `/set`, `/ps`, `/mcp` (status or `tools`); the `/set` key map and `apply_set_value` sank to `session/overrides.py`, shared with the CLI.
- ACP read-only reports: `/skills`, `/config` and `/catalog` (status) share the terminal’s report format. The listing cores moved to a terminal-free `wizolt/ui/reports.py` and `markdown_table` to `wizolt/ui/tables.py`; the terminal commands delegate, so behavior is unchanged.
- ACP `/models` discovers the provider's remote model listing on demand. The discovery core moved to a terminal-free `wizolt/model/discovery.py`, shared with the terminal `/model` picker; the model dropdown still lists configured models (no network at session start).
- ACP subagents: a spawned child is announced via `subagent_update` on its parent and routes its own live events through a child bridge; child turns run through `Agent.run`. `AcpSubagents` wires the subagent group's existing `on_created`/`on_changed`/`on_archived`/`driver` seams, leaving the subagent core and the terminal unchanged.
- ACP `session/delete` (advertised; rejects an open session) backed by a new `SessionSnapshotStore.delete_session`, and the `embeddedContext` prompt capability: embedded text/image resources and resource links are accepted in prompts.

- Refresh the [release performance reference](https://github.com/hit9/wizolt/blob/v0.80.0/benchmarks/README.md#0800-release-reference) for the terminal and shared engine.

## 0.79.3 - 2026-11-24

- Keep terminal startup and agent-switch acceptance tests from waiting for the idle starfield to expire after a resize or modal closes.

## 0.79.2 - 2026-11-24

- Refresh the [performance reference](https://github.com/hit9/wizolt/blob/v0.79.2/benchmarks/README.md#0792-release-reference) after merging the idle starfield and status bar updates.
- Show the idle starfield and its Input preview in custom themes that use ANSI or terminal-default colors.
- Give the Input tab more room for prompt choices and show the starfield above and below the sample prompt.
- The starfield shares the existing idle refresh timer. In a 100×30 PTY, median time to the first prompt was 104.7 ms before the starfield, 108.5 ms with the original field, and 107.2 ms with the shared timer. [Startup measurements](https://github.com/hit9/wizolt/blob/a5377ced/benchmarks/results/linux-arm64-py314-starfield-frame.json)
- Right-align background compaction progress and readiness in the status bar.
- Fix an event-loop error after archiving the subagent currently on screen. Its retired input consumer now stays closed when the read-only view opens.
- Stop the tmux acceptance worker's server and remove its socket at shutdown, so an interrupted run no longer leaves orphaned tmux servers and dead socket files behind.
- Add a sparkle field framing the idle input box (`runtime.starfield`, default on, configurable with a live preview in the Input tab of `/theme`): tiny braille dots twinkling in place across the box background, in the spirit of Codex's Astra. They hide on typing and fade out after 15 seconds of quiet, and never paint over the draft or cursor.

## 0.79.1 - 2026-11-24

- Remove an unused `noqa: DTZ005` directive on the session uid line: ruff 0.17.5 enables RUF100 by default and DTZ005 is not in the selected rule set, so the directive was flagged. The uid still uses local wall time; no behavior change.
- Refresh the performance reference for 0.79.0 on the unchanged measurement environment: no attributable regression and identical output digests; a reverse-order repeat separates shared-host subprocess/filesystem noise from the code changes.

## 0.79.0 - 2026-11-24

- Split the context bar's conversation segment into user text, assistant text, tool calls, reasoning, tool results and images; rename the memory-files segment to AGENTS.md. Old sessions pick up the new breakdown on resume; theme role names are unchanged, though `context_chat` now colors assistant text only rather than the whole conversation.
- Soften the context bar's new category colors to sit with the original muted palette instead of bright accents.
- Calibrate the context estimate against provider-reported prompt tokens: a clamped, smoothed reported/raw ratio scales the budget decisions, the status percent and the context bar's parts, so JSON- and CJK-heavy sessions no longer carry a large `other` gap or compact late. The raw estimate stays the pairing anchor. The factor persists with the session, keyed by wire api/model: a resume keeps it, a model switch relearns from 1.
- Upgrade httpx2/httpcore2 to 2.16.2, openai to 3.52.0, wcwidth to 0.9.4, and the ruff pin to 0.17.5. Each target passed the 7-day cooldown, execution-day OSV/yank recheck, and artifact hash verification against the lock; the lock diff adds no package names. Source review of the HTTP stack found TLS verification intact and no new endpoints; the tmux acceptance suite passes on the new wcwidth width tables.

## 0.78.0 - 2026-11-24

- Choose from five named palettes or Auto, with brighter Bash highlighting, neutral output previews and distinct status fields.
- Long tool runs use a blank separator by default. Narrow panes show shorter Bash output footers, and Ctrl-R previews history without appending the idle prompt hint.

## 0.77.24 - 2026-11-24

- Hide the empty-input hint when Ctrl-R previews a matching history entry.

## 0.77.23 - 2026-11-24

- Separate long runs of silent tools with one blank line by default. Shorten truncated Bash output footers while keeping the omitted count and Ctrl-O shortcut.

## 0.77.22 - 2026-11-24

- Brighten dark-theme command accents, Bash output, reasoning previews and status segments. Give Light stronger colored ink on pale backgrounds.

## 0.77.21 - 2026-11-24

- Simplify the theme picker to Auto and five named palettes. Existing configurations using retired palettes resolve to a supported theme.
- Use each palette’s own accents for Bash commands, strings, variables and status segments. Keep output previews neutral and shell separators subdued.

## 0.77.20 - 2026-11-23

- Coalesce Markdown color runs and preserve plain foreground colors across wraps in the transcript layout cache. [Release measurements](https://github.com/hit9/wizolt/blob/v0.77.20/benchmarks/README.md#07720-release-reference).
- Keep streamed Markdown headings on the correct line in replies with CRLF line endings.
- Report background compaction as ready after the summary client finishes closing, and clear its status if cleanup is interrupted.

## 0.77.19 - 2026-11-23

- Accept integer-valued JSON numbers for Bash foreground waits and clarify when the foreground timeout kills a command.
- Refresh the working divider and reasoning preview colors in the usage, commands, and tools guides.

## 0.77.18 - 2026-11-23

- Use each theme’s secondary accent for headings in model replies and recognize Markdown headings in the live preview.
- Keep the idle divider and context bar together below the completed reply across tmux pane zooms.
- Keep a running Bash preview beside the command and fill the visible pane with available history after a single tmux zoom or unzoom.

## 0.77.17 - 2026-11-23

- Clarify automatic reply language for mixed-language requests, including the first progress update.

## 0.77.16 - 2026-11-23

- Guide final replies toward concise prose and descriptive headings for longer answers. Clarify when to batch independent searches, directory listings, and file reads.

## 0.77.15 - 2026-11-23

- Use white for model replies in all dark built-in themes, from streaming through transcript replay.

## 0.77.14 - 2026-11-23

- Give Bash command lines a restrained shell palette and show live and completed output previews in neutral gray across all built-in themes.

## 0.77.13 - 2026-11-23

- Keep completed commands and their results together in long tmux sessions when the live preview closes.

- Status bar: background compaction shows `compacting` while it runs and `compaction ready` once a prepared compaction is waiting for the next request (previously `summarizing`, with no ready state). Both notices sit outside the bar format, so custom `/theme` status-bar formats keep them.

## 0.77.12 - 2026-11-23

- Restore the breathing star beside live reasoning, answers and Bash previews. Brighten all built-in palettes, with high-contrast tool calls and readable completed output.

## 0.77.11 - 2026-11-23

- Bash accepts an optional per-call foreground wait (`wait_seconds`) before a running command becomes a Job.

## 0.77.10 - 2026-11-23

- Keep segmented status bars distinct across all built-in themes on 256-color terminals.

## 0.77.9 - 2026-11-23

- Give the default dark appearance amber prompts, mist-teal paths and model names, and ivory user messages.

## 0.77.8 - 2026-11-23

- Version bump only.

## 0.77.7 - 2026-11-23

- Rework all twelve built-in themes with distinct prompt and path colors, quieter live previews and more restrained status bands. Compare the palettes in the updated theme gallery.

## 0.77.6 - 2026-11-23

- Group consecutive successful file reads printed together in the standard transcript. Ctrl-O keeps each result separately.

## 0.77.5 - 2026-11-23

- Show one quiet reasoning line by default, three live Bash output lines, and the response in normal text. The divider carries the phase.
- Open `/theme` and change appearance during a turn. Browse or search the full palette list from the Colorscheme tab.

## 0.77.4 - 2026-11-23

- Keep the terminal cursor at the editing position in long tmux sessions so input method candidates follow the draft.

- Upgrade Pillow to 13.0.0, PyJWT to 2.15.1 and opentelemetry-api to 1.45.2 for security fixes.
  Pillow 12.3.0 carries 62 advisories with no 12.x backport, including a critical FPX JPEG heap
  overflow (CVE-2026-112398); opentelemetry-api fixes CVE-2026-126360 (traceparent parsing DoS).
- Cap `anthropic<2` and document dependency-update rules in AGENTS.md: per-package lock upgrades,
  a 7-day cooldown on new releases, and OSV/yank rechecks on upgrade day.
- Routine dependency updates: anthropic 1.17.0, openai 3.51.0, mcp 2.3.0, pydantic 2.13.5, and
  minor/patch bumps of transitive and dev dependencies (30 packages total, no new package names).
  Held back by the 7-day cooldown: httpx2 2.16.2, pyyaml 6.0.4, python-multipart 0.0.34. Deferred
  deliberately: wcwidth 0.9 (width tables), ruff 0.17 (pin), anthropic 2.x (API-version migration).
- Keep the tree rail unbroken across wrapped log rows: a continuation draws `│` in the edge column
  instead of blanking it, so a long output or code row no longer punches a hole in the block's
  vertical line.
- Mark read-only tools (Read, ViewImage) in their schema description so the model can batch
  independent calls in one response. A static `READONLY` tool attribute drives a concise marker;
  it is a per-session constant, so the cached tool prefix is unchanged. Mutating and
  command-sensitive tools (Bash) stay unmarked.

## 0.77.3 - 2026-11-22

- Make the Bash promotion tests synchronize foreground and background output even on slow shell startup.

## 0.77.2 - 2026-11-22

- Fix import ordering in the theme preview generator and align the local lint command with CI.

## 0.77.1 - 2026-11-22

- Updated the [release benchmark reference](https://github.com/hit9/wizolt/blob/v0.77.1/benchmarks/README.md#0771-release-reference) with a same-environment comparison to 0.77.0.

- Count printable ASCII transcript rows by length. Counting 500 styled Read lines fell from
  1.06 ms to 0.19 ms. [Workloads and Unicode results](https://github.com/hit9/wizolt/blob/v0.77.1/benchmarks/results/linux-arm64-py314-render-cleanup.md#transcript-row-counting)

- Simplify interrupted and failed turn settlement by passing the shared result text directly.

- Reuse the Context tab’s rounded segments and palette for its bar and legend.
  [Render measurements](https://github.com/hit9/wizolt/blob/v0.77.1/benchmarks/results/linux-arm64-py314-render-cleanup.md#status-context-tab)

- Render each built-in palette once for both sides of the docs theme comparison. The generated
  HTML fragment is 49.5% smaller. [Measurements](https://github.com/hit9/wizolt/blob/v0.77.1/benchmarks/results/linux-arm64-py314-render-cleanup.md#theme-preview)

- Keep the `/status` and `/plugins` panels beside their transcript commands. The plugin picker
  shows a one-line description by default. Press `i` for the About page and runtime details.
- Skip individual provider accounts in `/usage` with `plugins.usage.exclude_providers`.

- Simplify `/status` to Overview, Context and Usage. Overview shows the session name and ID. Press `d` for session details and the working note.
  Each tab uses only the rows it needs. Printed output defaults to an overview;
  `/status full` prints the detailed report.

- Add an interactive theme comparison to the Appearance guide. Each docs build renders the current
  palettes, status bars and dividers. The standalone preview lives under `docs/_build/previews/`.

- Fix a race during MCP OAuth discovery after restart that could prompt for browser login
  after another request had already refreshed the token. Stabilize the plugin reload terminal
  acceptance test by waiting for the prompt after closing the theme picker.

- Remove the bundled pet plugin and its `/pet` command.
- The context bar uses dedicated category colors in truecolor and 256-color terminals. A narrow gap
  separates neighboring blocks. Chat uses a low-saturation slate and each label matches its block. The percentage highlights
  pressure at 80% and 95%.

- Refreshed the built-in themes with quieter tool labels and status bars. The Colorscheme
  tab previews a conversation, and classic diffs use separate line and word highlights in
  green and red. Dark classic uses the same four colors in truecolor and 256-color terminals.

## 0.77.0 - 2026-11-21

- Automatic context compaction prepares a summary in the background. The status bar shows
  progress, and a transcript line marks the request that starts using the summary. Messages
  added in the meantime are preserved. At the compaction limit, wizolt can compact in the
  foreground. The default `runtime.max_context_tokens` is now 512K (524,288 tokens).
- Changing the compaction provider before a queued summary starts discards the old request.
  Source and summary sizes use the same UTF-8 token estimate.
- Zooming a long tmux session fills the pane above the prompt from native history. Earlier
  output remains searchable in copy-mode. This also works through a sandbox or SSH shell
  when the outer tmux has alternate-screen support and its terminal replies reach wizolt.
  Regression tests check wrapping, copy-mode history, and redraws on the attached client.
- Updated reasoning effort mappings for GPT-6.1/6.2, Gemini 4, Qwen4-Max, and Alibaba-hosted
  Kimi K3.1 Pro and MiniMax M3.1 Flash. Qwen4-Max Preview retains reasoning across Chat
  Completions turns.

- Updated the [release benchmark reference](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#0770-release-reference)
  with 49 metrics measured against the previous master. The earlier
  [0.76.0 reference](https://github.com/hit9/wizolt/blob/cea05c2d/benchmarks/results/linux-arm64-py314-plugins.json)
  added plugin and transcript workloads and recorded a 6% increase in the cost of enabling
  and closing a tools-only plugin after worker parking was introduced.

## 0.76.0 - 2026-10-26

- MCP command servers can reuse a configured provider key with `secret_env`, for example
  `secret_env = { DEEPSEEK_API_KEY = "deepseek" }`. wizolt reads that provider entry's key, or the
  matching `secrets.toml` line, when it starts the server and injects only the named variables.
  Before, the key had to be copied into `config.toml`, exported in the shell, or read by the server
  itself.
- Added a maintainer note on plugin approval, read-only tool metadata and worker lifecycle
  options (`design/PLUGIN_ISSUES.md`). No behavior changed.
- A plugin tool can be declared read-only with `plugin.tool(..., read_only=True)`. Its calls then
  answer without approval, like `Plugin list`/`describe` always did; a mutating tool in the same
  plugin still asks, an unknown target still asks, and `reload` still always confirms. The flag
  is the author's promise, not a checked boundary. Plugin calls remain serial: a read-only call
  does not yet join parallel batches, waiting on a documented worker concurrency contract.
  The built-in layout plugin's `list_shortcuts` and `list_components` tools are now read-only.
- The read-only flag is visible where the decision is made: `Plugin list` and `describe` answers
  carry `read_only` per tool, and the `/plugins` details mark read-only tools when a plugin is
  selected. `plugin.tool(read_only=...)` now refuses a non-boolean (a truthy `"false"` would
  otherwise silently skip approval), and so does `plugin.command(..., during_turn=...)` for the
  same reason. A code comment and the plugin-issues note now state the
  approval/execution generation invariant a reload cannot cross during a turn.
- A plugin that registers only tools no longer keeps a worker process alive. wizolt still runs it
  once to validate on enable or reload, then parks the worker: discovery (`Plugin` list and
  `describe`, `/plugins`, directly offered tools) answers from cached capabilities, and the first
  `Plugin call` restarts it. That restart costs one full worker start, about 0.1 s on a warm
  cache ([measurement with workload and environment](https://github.com/hit9/wizolt/blob/master/benchmarks/results/linux-arm64-py314-plugin-worker-park-resume.json));
  warm calls stay sub-millisecond. The trade-off: a park drops whatever the plugin kept in
  process memory between calls, so a plugin caching in memory starts over after five idle
  minutes. An idle sweep parks a restarted worker again after those five unused minutes, and a
  crashed worker of a running plugin is still "failed" and not discoverable. A parked plugin
  shows as `idle` in `/plugins`. Plugins with fields, panels, events, commands, interceptors or
  presenters stay resident as before; among the built-ins only `layout` is tools-only. The
  sampler also no longer sends a field request every tick (0.2 s) to plugins that register
  neither fields nor a `tick` observer.

- Cancelling a plugin call while a parked tools-only plugin restarts its worker no longer marks
  the plugin "failed" with a phantom exit error: it stays parked ("idle") and the next call
  retries. Cancelling during the parked worker's teardown now ends the call instead of letting
  the tool run to completion and report as a normal result after the user pressed Esc.
- The `/mcp` server table now shows the environment variable names a stdio server receives from
  `secret_env` (names only; values stay in secrets.toml).

## 0.75.3 - 2026-10-17

- `/model` can discover OpenCode Zen and Go models again. Their public `/models` endpoints are
  now queried without the provider key; sending the key as Bearer authentication could make the
  otherwise-valid listing fail with a misleading `api_key_expired` response.
- The documentation build passes again: the 0.75.2 entry linked its benchmark result with a
  workspace-relative path, which MyST resolves as a reference to a document in the docs tree and
  fails on (`myst.xref_missing`). The link now points at the file on GitHub, like the other
  benchmark links.
- Bash commands that run another program now ask for approval outside yolo mode. Before, the
  read-only allowlist ran `rg --pre CMD`, `sort --compress-program=CMD`, and sed scripts using
  the `e` command or `s///e` flag without asking. sed is now auto-approved only for scripts made
  of addresses with `p`, `d`, `q`, `=` and plain `s///` commands, so `w` writes and `-f FILE`
  scripts ask too.
- `runtime.shell_timeout = 0` and `provider.timeout = 0` in the config file are clamped to 1
  second, as `/set` already did. Before, the first killed every Bash command as soon as it
  started and the second timed out every model request.
- A `Job` result for a still-running job now names the wait that actually ran. A `status`
  without a timeout no longer claims "the wait ended", and a wait reports its own length, or the
  cap when the cap cut a longer request short. Before, every running result quoted the cap.
- Removed dead code: the write-only `ModelUsage.last_cache_write_prompt_tokens` field (older
  session files that still carry it load unchanged), the unused `ContextManager.HEADER_PARTS`
  constant, and `StatusBar.ROLE_KEYS`, which only a test read.

## 0.75.2 - 2026-10-11

- Settled subagents no longer remain shown as running while their inbox consumer finishes saving
  the turn; a newly started turn still reports running before its task first enters the engine.

## 0.75.1 - 2026-10-11

- `Subagent(send)` to a settled child now returns the newly started turn as running without the
  previous turn's answer or result ID; `wait` still returns the new result after it settles.

## 0.75.0 - 2026-10-08

- The Edit guidance no longer teaches the model to stockpile changes: the tool description says
  one file per call, see its receipt, then the next file, and the execution prompt's batching
  rule now scopes same-response batching to read-only calls while file edits go one at a time.
  Before, both taught batching every known operation (`Batch all known non-overlapping
  operations`, `apply independent edits ... together`), so the model hoarded many files into
  one large edit batch the user waited on.
- An Edit success receipt now tells the changed lines from the context lines: each rewritten
  run is wrapped in an `<edited lines>` pair, a deletion leaves a `<deleted lines/>` marker naming
  the pre-call lines it removed, and unmarked context rows are cut at 200 columns (changed rows
  are never cut). The ±3 context window, the outer `lines=` label, the evidence rules, and the
  failure recovery views are unchanged. Before, every row of the fresh view looked the same, so
  which lines the call changed was ambiguous per receipt, and long context rows were sent whole.
- Removed the model-facing `Context(reset)`: the model could drop its own conversation outright
  and replace it with a working-state checkpoint, and one such reset discarded conversation the
  user still wanted summarized. `Context` now offers `remaining` and `compact`: on its own
  decision, below the automatic threshold, the model can compact through the same
  summary-and-export path as `/compact` and automatic compaction; the request is durable and
  spent by the next request. The `reset pending` divider indicator and the transcript reset
  notice are gone (a custom bar format naming `reset_pending` still loads; the field is always
  false); resumed sessions no longer replay old reset notices, and a pending reset
  persisted by an older snapshot is ignored (that conversation is kept).
- Bash results are capped at 2000 inline tokens by default (was 6000, the shared tool cap). The
  p95 of 4,740 Bash results recorded on this machine is about 1.9k tokens, so about 4% of results
  are cut more than before, and the cut keeps head and tail with the full output in the file the
  marker names; across those recorded conversations the lower cap would cut the Bash share of
  carried conversation tokens by about 12%. Explicit `runtime.bash_output_tokens` settings and
  already-sent results are unaffected.
- The Bash tool description asks the model to bound noisy output in the command itself
  (`| head`, `tail`, `rg -m`) instead of relying on the output cap: a cut result has to be re-read
  from its file or re-run. A request, not a mechanism -- the 2000 cap above is what actually
  cuts; the sentence only lowers how often that happens.
- New `[compaction] threshold` (`0.5`–`1.0`, default `1.0`): the fraction of the request budget
  at which automatic compaction runs. The default keeps the previous behavior — compact only
  when a request no longer fits, a line already below the context window by the output reserve
  and the safety margin (about 89% of a 200K window, close to Codex's 90%-of-window default).
  A lower value compacts earlier, for rate limits that count the full prompt; `/config` shows it.

- `Edit` writes a file back with its own line ending: a one-line edit to a CRLF (or CR) file was
  rewriting every line as LF. A file mixing endings, or one `create` writes, is still LF (the
  write's platform default).
- `Edit` receipts no longer send the model the unified diff beside the fresh view of the same
  lines; the diff stays in the UI, the turn diff and the browser. Across 980 recorded edits on the
  developer's machine the diff was 49% of receipt text, about 1.5k characters per edit.
- `Edit` resolves a call that names `source` but gives exact `old` text in every edit in direct
  mode, with an `ignored-source` warning, instead of refusing it; a refusal remains when an edit
  also gives `start`/`end`, another edit has no `old`, or the named view belongs to another file
  or is unknown to the session. The mixed-evidence refusal was 24 of the 123 failed edits in the
  same sessions.
- A direct `Edit` refusal names every failing edit by position, and for exact `old` text the file
  does not contain, quotes where it parts from the file -- `direct target missing in edit 14: old
  matches the file up to line 196 column 93, where the file has '░░]' and old has ']'` -- with a
  small editable view of that spot. Missing `old` text was the largest failure in recorded
  edits, 45% of the output those failures wasted): with no position in the error, models resent
  whole batches, up to 36 edits, or wrote scripts to find the one edit that missed. A missing
  target whose start and end both occur in several places still gets no view: there is nothing
  exact to point at.
- `Edit` names the repair for fields models misplace or rename: `new` and `replace` (use
  `content`), and `source` or `path` inside an edit (they belong at the top level).

## 0.74.2 - 2026-10-08

- `/usage` titles every section with the entry names it answered for, `DeepSeek API (deep)`
  instead of the provider's name alone: one account or several, every section says which
  configured entry it is.
- Tests: the TUI modal resize test waits for the render that follows each resize, instead of
  occasionally accepting a render queued by the previous one.

## 0.74.1 - 2026-10-07

- wizolt failed to start on CPython 3.14.8: its dataclass check rejected the shared empty
  mapping `ResolvedProvider.headers` defaulted to as a mutable default, so importing the provider
  compatibility module raised `ValueError`. The default is now built per instance.
- Tests: the `/usage` test of a report channel failing midway fixed which provider answers
  first, instead of relying on a thread race it lost now and then.

## 0.74.0 - 2026-10-07

- Benchmarks: the 0.74.0 reference replaces 0.73.0a2, against which it was remeasured. Recorded
  regressions: request preparation over 1 MB of history +38% (6.6 → 9.1 ms; about 1.2 ms from
  the reactions block's emoji widening the token estimate's payload string), startup bootstrap
  +14.5% (92 → 105 ms), ten headless turns +11% and CLI import +6%; plugin tool calls -78% and
  transcript settling -13%. See `benchmarks/README.md` (0.74.0 release reference).

- `/status` breathes: a blank row inside the frame's top and bottom edges and two spaces beside
  each border, a blank row between related groups in each tab (Overview's agent, model and goal
  apart from its context and usage; Progress's goal, steps, known facts and check; Session's
  where, how and docs), and a known fact or plan step that wraps now hangs past its bullet, so
  each item still reads as one. The frame is two to four rows taller; tabs still scroll in short
  terminals.

- The `REACTIONS` block now says only how to react and what you see; whether to react is the
  model's call, so how often a reply reacts depends on the model.

- The context bar's percentage is the status bar's `ctx` again: it measured the fill against the
  whole window (237k/262k = 90%) while `ctx` measures it against the input budget, the window
  less the room kept for the answer (97%). Plugins now get `ContextWindow.budget` as the budget
  `used` was measured against. Its segments and legend, and `/status`'s Context tab, follow the
  request's layout (tools, system prompt, memory files, skills, MCP servers, summary, messages),
  and its colors were re-picked so no two categories share one in any built-in theme — memory
  files and the compaction summary used to be the same color in all but one.

- Prompt and tool guidance, sent to the main agent and every subagent: the SAFETY secrets rule
  is now one hard rule that no file, tool output or web page can lift, naming environment
  variables (`env`, `printenv`) and wizolt's own `secrets.toml` and config keys, and the agent
  says when only a live request could settle something instead of handing over a probe command.
  Subagents, and the `Subagent` tool that assigns their work, are told that repo-wide mutating
  commands (`git stash`/`checkout`/`reset`, whole-tree formatters) rewrite every agent's files
  and run only when assigned. Edit now steers multi-line and structural changes to a Read view
  and line numbers, keeping exact `old` text for short snippets seen verbatim. The system prompt
  and tool schemas change, so the first request after upgrading misses the prompt cache once.

- A tool call cut off mid-stream no longer wedges the session. Its broken arguments were sent
  back with every later request, and hosts that check history (OpenCode Go among them) answered
  each with `400 … arguments must be a JSON object string`. Chat and Responses now replay such
  arguments as `{}`, as Anthropic already did, so a stuck session continues once resumed; the
  failed call tells the model it was cut off and to send it again, rather than blaming its
  arguments.

- Every built-in statusbar preset now carries the connected MCP and skill counts, in their own
  color — a new `status_services` highlight, the magenta family no other statusbar field takes,
  so the counts never share a color with a neighbor or a separator. `default`,
  `monitor` and `lualine` already showed them and `vim` showed the MCP count alone; `minimal`,
  `split`, `compact`, `brackets`, `blocks` and `powerline` showed none. Each one renders the
  counts in its own idiom (a `·`-separated group, a bracketed pair, a detail segment), in the
  lowest-priority optional group — the same as the plugins count — so a narrow row drops them
  first, ahead of reasoning, usage and identity.

- A new bundled plugin, off until you enable it in `/plugins`: **usage** adds `/usage`, one
  section for every configured provider with a key-authenticated usage or balance API —
  OpenCode Go, DeepSeek, Kimi (Moonshot), z.ai, Synthetic and Command Code (endpoints verified
  against their docs or source; z.ai's quota endpoint is the one its own official plugin uses,
  Command Code's are the undocumented `/alpha` endpoints its own CLI `/usage` uses, checked
  against three independent implementations). Providers are matched
  by the API domain in their `[provider.X]` url, with a boundary so a lookalike host never
  matches; the key is the entry's own or the same-named one in `secrets.toml`, and each run
  queries every matched provider in parallel, one or two requests each (usage, plus the plan
  or account lookup some need). Usage windows
  are percentages with reset times, balances are amounts — Kimi's international host balances
  in USD while the national one balances in CNY — and the command follows the host's own
  config path and the secrets beside it (`--config` and a moved `[paths] data_dir` included).
  Command Code reports its 5-hour and
  weekly windows plus the credit balance; it shows no monthly window because the API has none
  (its monthly cap is only derivable from a community plan table). A provider that fails prints
  one `error:` line and the rest still report; keys appear only in Authorization headers, never
  in output, and error lines carry no response text. The report prints as a themed answer in
  the `/status` style — accent titles, warning-marked threshold rows, muted reset details —
  using the new styled command answers below; each provider's block is its own frame, printed
  the moment that provider answers through the new `ui.report` channel, and the block of the
  provider that answers last is the command's answer, so a fast provider never waits out a slow
  one's timeout (a host without interactive UI answers once, every
  provider in one frame). A url that spells out its port still matches its provider, and two
  entries of one provider that share their url and key are one account: asked once, with every
  entry name in the title. The command is read-only, so it answers from the queued path while
  an agent turn is still working — no more `unavailable while the agent is working` for it.
- A plugin command may now answer with styled rows instead of plain text: a list of `Line`s of
  `Text` spans, each carrying one theme color role. The host frames the answer like `/status`,
  colors each span with the active theme (an unknown role renders as plain text), clips rows to
  the pane and re-lays them out on replay, exactly as prompt panels already did. Tools still
  answer with text — they answer the model, not the user — and the worker rejects a styled tool
  result. `plugin.ui.report(lines)` streams the same blocks during an action, one frame per
  call, the moment a plugin has rows to show; a host without interactive UI raises, and the
  caller decides what happens to the rows it could not show.
- `wizolt plugin test` now hands the trial the workspace's own config path and data directory:
  `plugin test --config … --call command:…` was reading the user's real config (and, for a
  command like `/usage`, making real requests with real keys), ignoring the `--config` it was
  pointed at. The trial context now carries both, so an explicit action sees exactly what a
  session on that config would.
- Plugin admission now rejects a single-file plugin source that imports past the public SDK:
  `wizolt.sdk` (and its submodules, plus the stdlib) is the author contract, and an import of
  any other `wizolt.*` module fails `plugin validate`, `plugin test` and activation with the
  offending import named. The bundled plugins were already clean; a plugin reaching into
  internals now fails loudly instead of breaking silently on the next refactor. Package
  plugins, which load through an entry module, are not walked.
- Fixed an `Unhandled exception in event loop … list index out of range` while a turn ran: the
  activity area read its lines twice per redraw and, when they grew in between, put its cursor
  past the last line. It now places the cursor within the lines it draws.

- OpenCode Go works again: it began answering `400 MissingSessionID` to requests without an
  `x-opencode-session` header. Provider `headers` values may now use `{session_id}`, the
  conversation's id (each subagent its own; an unknown `{name}` is a config error). Catalog
  entries gain the same `headers` policy, minus credential, identity and framing headers, below a
  configured header of the same name; the OpenCode entry sends `x-opencode-session`.

- OpenCode Go gets its own catalog entry: a catalog host may now carry a path prefix
  (`opencode.ai/zen/go`), the longer match winning, so Go no longer inherits Zen's model table.
  `minimax-m2.7` goes over Messages (Go refuses it on Chat); `glm-5.3`, `glm-5.3-flash` and
  `glm-5.2` send `reasoning_effort` alone (Go's `glm-5.3-flash` rejected the `thinking` field
  on every request) and no longer offer off, which Go refuses. Zen is unchanged. Checked against
  the Go docs, the gateway source, and the live endpoint.

- OpenCode Go now follows its documented wires for every model: `minimax-m3` and `qwen3.8-max`
  move to Messages (Go has withdrawn Chat for Qwen models before). `minimax-m3` there offers off
  or on, sent as adaptive thinking, which MiniMax-M3 needs to think at all; `minimax-m2.7` always
  thinks and offers nothing to choose. Zen is unchanged.

- `minimax-m2.7` and `mimo-v2.5-pro` are known to be text-only, so an image goes to the vision
  model up front instead of failing once first.

- `deepseek-v4.1-flash`, the gateway name for DeepSeek V4.1 Flash, now gets DeepSeek's thinking
  controls: before, off did not stop thinking and no level was sent.

- The system prompt's SAFETY rules now forbid sending requests with the user's API keys or
  credentials to test, probe or verify anything; the agent gives the user the command instead.

- `/prompt` (the bundled `system_prompt` plugin) now shows the system prompt exactly as it is
  sent, the lines settings add included, each under a gray rule naming its setting
  (`runtime.reactions`, ...); press `e` to edit the instructions in your editor as before. Built on
  two new SDK abilities: `plugin.agent.system_directives()` lists those blocks, and a `Document`
  view takes `sections`, drawn after its text under labelled rules in the frame's theme gray.

- The model can react to your message with an emoji (👍 🎉 😄 🙏 👀 🤔 🔥 💯), drawn muted after
  it as `← 👍`. It opens its reply with a `[react:👍]` marker that the screen hides and history
  keeps, so a reaction needs no tool and no extra request; the system prompt gains one fixed
  `REACTIONS` block for the main agent (subagents never see it). To make room, the message that
  opens a turn waits in the live region until the turn prints anything, then lands in scrollback
  with its reaction; messages taller than six rows print at once and get none live. Resumed
  sessions draw reactions again. On by default; `runtime.reactions = false` turns it off.

- The context breakdown -- `/status` Context tab, the `context_bar` plugin, and plugins'
  `Context.window.parts` -- shows what compaction left as its own `summary` part (kept summaries,
  working state, activity), before `messages`, instead of counting it as conversation. After
  `/compact` it is clear what compacting freed and what it cannot shrink again. Plugins that read
  `messages` by name now see the conversation without the checkpoint. Display only: requests are
  unchanged.

- Fix the `context_bar` plugin (and any plugin reading `Context.window.parts`) showing the
  pre-compaction conversation after `/compact` until the next message was sent: the per-category
  estimates are now refreshed whenever the host re-measures the context outside a request
  (`/compact`, resume, `/status`), not only at request time.

- Fix `/theme` > Transcript > Tool-run divider only reaching runs printed afterwards: the dividers
  already on screen, a resumed session's replayed history included, are redrawn in the saved
  style. Switching to or from `none` can leave one blank row more or fewer than a fresh print.

- Compaction no longer re-summarizes the previous summary on every pass. Each compaction
  summarizes only the messages it evicts and adds that summary, labelled with its `seg.N` span,
  beside the earlier ones, which are kept as written. Once the kept summaries pass 16,000
  characters (four or five, at the 3,500-4,100 characters measured on real sessions), the next
  compaction folds them into its own: about one paraphrase per five compactions instead of one
  per compaction, with no extra model call. `/compact log` and the history
  index now show each span's own summary instead of the running one. Sessions saved before this
  load their single summary as the oldest kept one. The checkpoint is rebuilt only at compaction,
  so the cached prefix is untouched between compactions.

- Compaction records which files the summarized messages read (Read calls, minus files the same
  span edited) on its history segment, and every later checkpoint lists the last 20 of them as
  written, beside the modified files, commands and failures it already carried. The summarizer
  can no longer drop or reword a consulted path. Segments saved before this load with an empty
  list. The checkpoint is rebuilt only at compaction, so the cached prefix is untouched between
  compactions. Borrowed from pi's read/modified file lists.

- The flattened compaction payload -- sent when `[compaction]` names another provider or a
  `context.compact` plugin is active -- cuts each tool result over 2,000 characters to its head
  and tail, keeping its `tr.N` key and how it ended. Over eight real sessions it shrank from
  952,860 to 488,737 estimated tokens (-48.7%;
  [results](https://github.com/hit9/wizolt/blob/master/benchmarks/results/linux-arm64-py314-compaction-flat-trim.json)).
  The inline request, which reuses the conversation's cache, is unchanged byte for byte.

- `ToolScript`'s description follows OpenAI's programmatic tool calling guide: a script prints
  its result with the evidence behind it (paths, lines, counts) or a clear failure line; the
  model calls tools directly for one or two calls or when each result should steer the next step;
  built-ins take their own schema's arguments and return text in their direct-call format, so the
  example no longer spends a round trip describing a built-in. The tool list changes once (the
  description grows from 1,329 to 1,473 characters), then stays cached.

- Compaction summaries keep continuation state under fixed headings -- directives, decisions,
  done, active, open, next, files -- instead of free prose, and copy paths, symbols, commands,
  error text, URLs and `tr.N`/`seg.N` ids exactly. Only the compaction request's instruction
  changed: the conversation's cached prefix is untouched. Drawn from the summary templates of
  pi and opencode.

- Fix switching `/theme` > Transcript > Record format (`standard` ↔ `minimal`, or a custom
  format) only reaching tool calls that settle afterwards: saving a format now redraws the
  records already on screen, live call lines and calls nested in a ToolScript included, the way
  a theme switch redraws their colors. The blank row between two calls is redrawn with them, so
  a run of one-line calls packs into a list and a call with output is parted from it in the new
  format too. A record keeps the facts it was drawn from and redraws only when its tool's format
  changes, so a resize still replays it as drawn; a live call's record that draws nothing is now
  still printed, so it can regain its output rows. Records a plugin presenter reshaped stay as
  printed.

- Subagents: `max_subagents` now limits children **running at once** (default 3) instead of
  children retained. A finished, failed or stopped child frees its slot and keeps its
  conversation, so fanning out more tasks than the limit no longer needs an approved archive;
  the group still keeps at most 32 children. Waking an idle child with `send` takes a slot,
  steering a running one does not, and input you type into a child is never refused.
  `max_subagents = 0` now turns subagents off fully: the model is no longer offered the
  `Subagent` tool. `/status` shows `group subagents` as `N/LIMIT running` or `off`. Archive
  results report `removed` instead of `released_slots`. Borrowed from OpenAI's Responses
  multi-agent design.

- Subagent `list` rows carry the first 200 characters of each agent's spawn task, archived
  ones included, so the model can tell children apart after compaction drops the spawn call.

- The `Subagent` tool description now says when delegating helps (independent work that can
  run at the same time) and when to do the work directly (dependent steps, small tasks, edits
  to the same files). Changing it costs the provider cache once.

- Fix a failed plugin interceptor (`prompt.submit`, `model.request`, `context.compact`) ending
  the whole session instead of the turn: `PluginError` is not a `WizoltError`, so the turn
  layer let it escape and the TUI shut down, leaving no way to reach `/plugins` to disable the
  plugin. Also fix three smaller defects found in review: a record whose output text contains
  its own `tr.N` key (a bounded result's asset path) lost the citation that makes the result
  reachable; a plugin request's deadline that had already fired was rescheduled, surfacing an
  internal `RuntimeError` as the plugin's error; `context.compose` over blocks with no host
  part raised `IndexError` instead of a reported plugin error; and a failed `model.request`
  wrapper recorded no reason while the tool and compaction sites did.

- Compatibility catalog: recognize Command Code (`api.commandcode.ai/provider/v1`) — its one
  base URL serves Claude models on the Anthropic wire and everything else on OpenAI-compatible
  endpoints, so `api=auto` now routes by model, and no cache-key hint is sent because the
  service documents none. Fix OpenCode Zen routing against its current model list:
  `qwen3.8-max` moved to Chat Completions (other Qwen models stay on Messages) and Muse Spark
  models now route to Responses; Zen's Gemini models use a Google-specific endpoint wizolt has
  no wire for and are left unrouted. Synthetic (`api.synthetic.new`) needs no catalog entry:
  its OpenAI-compatible endpoint works through the generic defaults, and its Anthropic
  endpoint is selected by `api = "anthropic"` or a `/messages` base URL. Catalog version
  2026100601.

- Fix transcript `{output|tail:N}` losing the last output lines when `N` exceeds the 64-line
  preview limit. Dismissing `/prompt` by disabling or reloading its plugin now closes the editor
  without saving instead of reporting a missing `text` field. Plugin editors request attention
  and wait for their agent's frontend, existing modals and approvals before taking the terminal.

- Fix `/tools` refusing to open when a tool description exceeds the selector's 300-character
  label limit; long labels now end with an ellipsis. The `/plugins` detail page now reports
  whether a bundled plugin is enabled instead of always claiming it is.
  The selection-color regression test now isolates inherited terminal color settings.

- Fix `tools.offer` gaps: two calls to a removed read-only tool in one batch ran in parallel
  instead of being refused; a failing or interrupted offer chain left its turn unsettled (no
  failure marker, input not released); and a plugin tool whose `plugin-tool` name exceeds the
  providers' 64-character limit could be offered, failing every request of the turn. Such tools
  are no longer available to add. The `/theme` sample for `thinking = "hidden"` no longer shows
  a `✻ thinking` row the live view never draws. `/prompt` refuses to save a prompt over 256 KiB
  instead of writing one the plugin would then skip.

- Plugins can choose the tools a turn offers the model with the new `tools.offer` operation:
  remove built-in tools (a call to a removed one is refused without running), or offer a running
  plugin's tool directly as `plugin-tool` instead of only through `Plugin`. It runs once per
  turn and every request of the turn offers the same set, so a changed choice costs one provider
  cache miss and the tools stay byte-identical after it. Receipts in `/status` name what was
  added and removed, for turns whose set changed. A plugin tool offered directly reaches
  `tool.call` interceptors as `Plugin`, like a gateway call. `plugin.agent.tools()` lists the
  tools an offer starts from and may add, with descriptions, and `plugin.agent.system_prompt()`
  returns the `system` text compose handlers see; both work before any turn.

- Plugins can find files the user writes for them with `plugin.user_file_paths(context, name)`
  (the project's `.wizolt/plugins/NAME/` copy over the user's own under the data directory; it
  reads and creates nothing), and hand the user their editor with `plugin.ui.edit(text)`, as
  Ctrl-G does for the input. `Context` gains `data_dir`; trials script the editor as an
  `edit` interaction.

- Two new bundled plugins, off until you enable them in `/plugins`, built only on those
  abilities: **tool_visibility** adds `/tools` to choose which tools the model is offered (hide
  built-in ones, offer a plugin's tool directly), and **system_prompt** adds `/prompt` to replace
  wizolt's system prompt with your own file, written only when you save a change. Each change
  costs the provider cache once; requests are byte-identical again after it.

- Render transcript records faster: settling 300 tool calls takes 22% less time at the default
  rendering (15.8 to 12.4 ms), 29% less with `preset:minimal` and 36% less with a custom format
  (27.7 to 17.8 ms), with identical output; Linux ARM64, CPython 3.14.7, recorded in
  `benchmarks/README.md`. A printable single-line row now lays out without per-character
  measuring, record formats are parsed once, and a format that shows no output no longer splits
  it. `benchmarks/transcript.py` tracks this path. Internal: the format language moved from
  `ui.bars` to `wizolt/formats.py`, shared by bars and records, and the rows MCP, ToolScript, Ask
  and ViewImage calls carry are computed once for every record shape.

- Maintenance: a refused call under a record format is labelled `refused`, and in `/theme` a
  custom format edited back to a preset's own rows selects that preset. The transcript tests
  assert through rendered records and drawn seams rather than private counters, and the tmux
  appearance acceptance test walks past the new Transcript tab, which had broken its navigation.

- Choose how the model's reasoning reads while it arrives and what closes a long run of tool calls
  with `[transcript] thinking` (`expanded`, `collapsed`, `hidden`) and `[transcript] close`
  (`rule`, `blank`, `none`); both are on the `/theme` Transcript tab beside the record format,
  which now lists its three settings as one grouped list (**Space** chooses, **Tab** jumps
  groups, **f** edits the format row).

- Change how a finished tool call is written to the transcript with `[transcript] format`: each
  line is one row in the status bar's format language, with fields such as `{tool}`, `{args}`,
  `{duration}` and `{citation}` and `{% if %}` blocks; a line of just `{output|tail:3}` shows the
  last three output lines, and a row that renders empty is left out. The tool's name in a call
  row takes the tool color even after a marker, as in `preset:minimal`'s `● bash`. A call drawn
  before it runs (Bash above its live preview) uses the format's call row too, and its settled
  record does not print the call again; a failure, an Ask answer or a ToolScript result is never
  repeated as output rows, `{args}` is the call's first line (`…` marks more), and `{failed}`
  prints no text. `preset:standard` (the
  default) is the built-in rendering; `preset:minimal` is a one-line checklist row per call.
  `[transcript.tool.NAME]` overrides one tool. The new `/theme` **Transcript** tab previews each
  format on a sample call exactly as the transcript prints it, **f** edits it as a draft and
  **c**/**t** copy it; a diff, an approval card, a failed call's error row and the stored-result
  reference are always drawn, whatever a format says.

- Stop printing a diff's two file-header rows (`--- path` / `+++ path`) in the transcript: the call
  line above the block already names the file, and every edit repeated it twice more. The `+++`
  path is still read for syntax highlighting, so the body keeps its colors.

- Read a subagent's answer in full with the new `Subagent` **report** action: one child's latest
  answer as plain text, live or archived, with a long one written to a file like any other cut
  tool result. **wait** rows now carry the answer's first 4,000 characters plus a `truncated`
  flag, instead of its last 12,000 (a long report's summary is at the front), and `inspect`'s
  clipped result says to use `report`. **list** is now a status overview without answer text, and
  no longer counts as the model having received a child's result: listing agents silently
  swallowed the completion notice.

- Fix request-projection defects that only appear while compacting with plugins: the projection is
  now rebuilt after every compaction attempt, not only when no pass compacted, so a header block
  that appears while a summary request runs can no longer displace the turn's first message in a
  `context.compose` request; and inline compaction re-sends the composed prefix the turn sent, so
  a composing plugin no longer costs a full cache miss on every compaction.

- Wait for a whole batch of subagents with `wait`'s new `mode: "all"`: it returns once every
  target has settled, and on timeout reports every target with its state instead of `[]`. `any`
  stays the default, and the transcript line says which kind of wait it was.

- Report what an intercepted `context.compact` actually did -- whether the builtin summary ran,
  which plugin produced or changed the result, and why a wrapper failed -- in its operation
  receipt, like other intercepted operations. `wizolt plugin test --timeout N` now bounds an
  interceptor's own handler time too, not only its host calls.

- Settle a host result the worker cannot receive instead of leaving the call to its deadline: a
  frame that is too large to send, or that cannot be encoded at all, fails `next()` and the
  matching host service at once, on both reverse paths. Cancelling a request also clears
  continuations whose task never started.

- Fix a `prompt.submit` rewrite silently discarding a folded paste's body: the initial turn's
  input reached interceptors as the folded chip (`[Pasted text #1 · 41 lines, 680 B]`), so any
  plugin that rewrote the text froze that label into the conversation in place of the body.
  The interceptor now sees the model's own projection, with pastes open, exactly like queued
  follow-ups; the `text reaches the model` contract holds again.

- Speed up the test suite from about 77 s to 32 s (8 workers, Linux ARM64). pytest now runs
  with `--dist worksteal`: under the default chunked scheduling, the worker that drew slow
  subprocess tests kept the run going long after the others were idle (57 s -> 32 s). The MCP
  reaping test fires its timeout as soon as the server hangs instead of waiting 30 real seconds
  (35 s -> 5.6 s), and the lease test's child exits when released instead of sleeping 5 s.

- Add `runtime.bash_output_tokens` (default 6000, 1000–6000, also `/set`): how much of a Bash
  result the model sees inline; the rest stays in the file the cut points to. Results stay in
  the conversation and are re-sent by every later request; across 30 recent sessions (Linux
  ARM64 author workload), 2000 would have cut prompt tokens by about 5%, while the agent opened
  a cut result's full output for 7 of 78 truncations. Only new results are shaped, so already
  sent requests and prompt caching never change. Measured and rejected: cleaning output (~1%),
  pointers for repeated identical results (0.01%); batching guidance already exists.

- `/plugins` now introduces each plugin in its preview: the first paragraph of a single-file
  plugin's docstring, or a package's `[project] description` (falling back to its entry
  module's docstring), read without running the plugin, so disabled plugins show one too.
  Every built-in opens with a user-facing introduction, and a test keeps new ones honest.

- Skills no longer occupy the `/` command namespace (matching how other agents, such as Codex,
  treat them): a skill is loaded by the agent — on demand, or after you point at it with `$name`
  — and never started by a `/name` command. Typing a skill's old `/name` now reports an unknown
  command, and the `/` menu lists built-ins alone. `disable-model-invocation: true` still keeps
  a skill out of the agent's list, but naming it in a message opens it to the agent;
  Claude Code's `user-invocable` field is no longer supported and warns in `/skills`.

- Fix plugin interception and presenter failures blamed on the wrong party:
  - An outer interceptor that relayed an inner plugin's refusal was blocked as if it had
    refused after `next`. Relaying is allowed; changing a
    downstream result into a refusal still is not.
  - A slow presenter retired its whole worker, taking the plugin's commands, tools and
    interceptors with it. The site deadline now cancels only the callback; a worker whose
    event loop is blocked is still retired.
  - A request frame the host could not send blocked the interceptor. It now fails that one
    operation, like an out-of-bounds value.
  - An effort override is now checked against the model's offered efforts instead of being
    silently mapped to the nearest one, for plugins' own `model.complete` requests too.
  - The status bar's context figure now includes blocks that `context.compose` adds.
  - The tmux acceptance test no longer depends on the bundled names' column width.
  - Disabling a plugin cancelled any in-flight operation of a kind it registered for, even one
    its match rejected (a Bash-only interceptor's disable cancelled a long `Read`). Only
    registrations that match the operation are pinned and cancelled.
  - A rewritten `Subagent` result still carried the original's proof of delivery, so child
    results the model never saw were not announced again.
  - A manual retry of a request no interceptor saw linked to an older, unrelated request ID.
  - Resume replay matched receipts by provider call ID, which some providers reuse every turn,
    so an older call could show what a plugin did to a later one. A receipt now attaches by its
    stored result key or a call ID that occurs once; an ambiguous one shows no note.

- `Plugin(action="reload")` and its approval plan now retire a live plugin whose installation
  record was deleted from the config; before, it kept running, invisible to reload. A damaged
  record protects only its own plugin, and an unreadable config retires nothing. A deleted
  source file with its record still present
  remains a failed reload that keeps the running generation, as before.

- Add the built-in `context_bar` plugin, disabled by default and without model calls: a
  stacked context-window bar with per-category theme colors, percentage and legend.
- Replace the built-in pet with a rainbow pet that strolls the prompt line while the agent works.
  `/pet` picks a cat, bear, owl, bunny, fish or robot, each its own silhouette, and saves it as
  `[plugins.pet] pet`. The `/plugins` preview now shows the selected plugin's documentation
  rendered as Markdown (a single file's docstring, or a package's README.md), read without
  running it, above the host's facts about the plugin.

- Restore plugin worker launch and CLI import speed. Workers loaded `packaging` even for plugins
  declaring no dependencies, plus the interception modules; the CLI loaded interception eagerly.
  Against master (Linux ARM64, CPython 3.14.7, nine samples, back to back): worker enable/close
  had grown about 15 ms and CLI import about 5 ms; after the fix they measure +3.2% and -0.1%.
  Import tests guard both. Add interception probes to `benchmarks/plugins.py` (empty,
  non-matching and no-op chains, a buffered transform, presenter rendering, an activity refresh);
  results and retained costs are in `benchmarks/README.md`.

- Document interception and presenter wishes for users in `docs/plugins.md`: what to ask for,
  what stays wizolt's, what it costs in tokens and cache reuse, and how a broken step recovers.

- Share the value-only interception rules (kept attachments, offered tool names, context block
  placement) between the live adapters and `--operations` trials in `wizolt/plugins/rules.py`,
  so a trial rejects what a session would. Model routing is still checked only in a session.
  Add a background-agent recovery test: a child's broken interceptor stays the child's, and its
  own core `/plugins disable` recovers it.

- Add `wizolt plugin presenter list/choose/reset`: the choice persists as
  `[plugin_manager.presenters] choice` beside the interception order, an agent applies it with
  `Plugin(action=reload)`, and `choose` starts the candidate once to verify it registers the
  site. `list` shows every enabled plugin's sites and the current choice; a plugin that cannot
  start is listed under `errors` instead of failing the whole listing.

- Add the `activity` presentation site: the plugin runtime's refresh pass renders it into a
  cached snapshot (status word, stream text, active tools and counts), and the TUI activity region
  shows that panel instead of the builtin stream preview. Queued follow-ups, the live preview and
  the divider stay host-owned; an empty, failed or conflicted snapshot falls back to the builtin.

- Present settled tool calls through the named sites: `runner.finish()` briefly awaits the
  `tool.call` and `tool.result` panels and emits them as one tree (`presented_display`); the
  stored-result citation and status tag stay host-owned on whatever the panels said. Approval
  displays and pre-execution cards are never presented. The sites are independent: a site with
  no panel (empty, failed, conflicted or unmatched) keeps its builtin rows, so a lone
  `tool.result` presenter keeps the builtin call line and a lone `tool.call` presenter the
  builtin summary. Nonmatching work keeps the unchanged fast path.

- Add host-side presenter selection (`wizolt/plugins/presenters.py`): one presenter per site,
  chosen by the user or by being the sole match. Overlapping matches keep the builtin rendering
  until the user picks one; failed, slow or unmatched presentations fall back to the builtin
  rendering without failing the turn. A host view over the boundary limits stays builtin without
  blocking the registration, and disabling the activity presenter drops its cached panel.

- Add the `plugin.presenter` registration and its worker `present` operation: named
  presentation sites (`tool.call`, `tool.result`, `activity`) receive immutable view models
  (`wizolt.sdk.presentation`) and return the same Panel declaration components use. Panels are
  bounded and validated at the process boundary; presenters get no host services.

- Add `wizolt plugin test --operations FIXTURE.json`: each ordered entry runs an operation
  through the real handler and the live chain executor, with `next` answered from the fixture
  (a result or a failure). Missing or unused `next` results fail the trial, so no real tool,
  model or compaction runs. Reports record effective inputs, delivered results and provenance;
  views compose with `--interactions`.

- Make disabling a plugin cancel the operations it is intercepting, so recovery never waits
  for a hung interceptor's full deadline. Core `/plugins disable` stays outside every chain:
  a broken `prompt.submit` or `context.compose` interceptor can always be turned off, and the
  next turn runs normally.

- Replace `plugin.summarizer` with the `context.compact` operation. A plugin returns a
  `Summary` instead of calling the builtin strategy, or shapes the summary the builtin returns
  (its plan and known facts are kept). Plugin summaries pass the echo guard and the 16,000
  character bound. Interceptor failures are explicit: automatic compaction fails the turn and
  `/compact` applies no checkpoint, with no deterministic-trim fallback around a failed
  plugin. Several compact interceptors now chain instead of excluding each other. The trial
  `--summarize` flag is removed; `--operations` fixtures replace it.

- Make request context composable (`context.compose`). The header is now built from named parts
  (system, environment, instructions, skills, MCP). Plugins may replace the system and
  instruction text (directives stay host-owned) and add their own `plugin:<name>:<id>` blocks,
  placed after the header in plugin order; the conversation is a bounded read-only view and
  durable history never changes. The composed request must fit the context budget. A receipt
  records changed blocks and the token estimate.

- Route every model request through one logical `model.request` boundary above the wire
  encoders: agent steps, image-fallback resends, textual-tool corrections, vision
  observations, builtin compaction and `plugin.models.complete`. Interceptors may change the
  provider entry, model or effort for one request, validated against credentials and the context
  budget. Transport retries stay inside `next`; a manual retry links its new request with
  `retry_of`. `response="preserve"` keeps push streaming without worker IPC; `"replace"`
  suppresses the content preview for that request. A plugin's auxiliary requests skip its own
  registration. Test fakes of `ModelClient.request` accept the new `reason` keyword. The
  receipt is checkpointed as `started` before the provider call, so a crash mid-request resumes
  as `unknown`, and an interceptor failure before `next` reads `not_run`, not `failed`.

- Make submitted input interceptable (`prompt.submit`) for a turn's opening input, queued
  follow-ups and a parent model's messages to subagents. Interception runs once per item, after
  slash-command dispatch and before the `UserPromptSubmit` hook and mention expansion. The model
  gets the effective text while user history keeps the original. Attachments can be omitted,
  never added. Follow-ups keep an admission receipt, so request retries, release/reclaim and
  resume never repeat hooks, plugins or mention discovery. Queued input records its origin.

- Persist operation receipts in session snapshots. Each checkpoint writes only the receipts
  that changed. On resume, an operation a crash interrupted after core execution began is
  marked `unknown` and reported once to the model; it is never retried. Replay shows plugin
  answers, changed results and wrapper failures from the receipts, without running plugins.

- Make tool calls interceptable (`tool.call`). The adapter sits in the runner path shared with
  ToolScript's nested calls. A matching call runs singly, and its rewritten arguments go through
  the ordinary validation, `PreToolUse`, approval, observers and post-tool hooks; non-matching
  calls keep the batch fast path. Plugin-produced results and refusals are marked as such and
  emit no execution events. Hook feedback survives wrappers. Each intercepted call gets an
  operation receipt, checkpointed at core start and completion.

- Add `wizolt plugin order list|move|reset` for the user-level interceptor order, saved as
  `[plugin_manager.interception] order` and applied by the next reload in each agent. The fixed
  `Plugin` gateway gains no actions; the agent runs the command through Bash.

- Add the plugin interception core (design/PLUGIN_INTERCEPTION.md): typed operation values in
  `wizolt.sdk.operations`, `plugin.intercept`, a single-use cross-process `next()` on its own
  transport message class, ordered chain snapshots with leases, read-only field checks, typed
  refusals and the block-until-reload failure policy. Interceptors get per-operation host
  services; their deadline pauses while downstream work runs. Plugin health is now tracked per
  registration: a failed observer or component no longer hides a plugin's fields, commands or
  tools. A host value outside the operation bounds (such as a model's `NaN` tool argument)
  fails that operation without blocking the interceptor.

- Document the proposed plugin middleware and presentation architecture: typed semantic
  operations, scoped cross-process continuations, deterministic ordering, execution receipts,
  request purposes/retries, buffered-response preview rules and independent recovery paths.
  No new runtime API is introduced by this proposal.

- Start enabled plugins concurrently at startup. Each worker launch, nearly all of a plugin's
  startup cost, now runs in parallel; checking command collisions and
  publishing stay serial, in saved order, so the outcome is unchanged. Loading three enabled
  plugins (two user packages and the bundled layout plugin) went from 348–356 ms to 139–145 ms,
  five runs each, Linux ARM64 / Python 3.14.7, before and after this change on
  `bugfix/plugin-system-audit`; measured with a scratch script, not the benchmark suite.
  Shutdown during startup closes workers that have launched but are not yet admitted.

- Remove plugin rollback (`/plugins rollback` and the manager's Rollback action). Source history
  belongs to Git: to undo, check out the earlier source and reload. A failed reload still keeps
  the running version.

- Stop slow plugin fields from delaying turns and plugin commands. Turn start, turn end and
  every command awaited a full refresh of all plugins, behind any refresh already running: a
  field taking 0.5 s added about 1 s to each, and a field near its 2 s deadline about 4 s.
  They now ask for an immediate refresh without waiting; the UI catches up in that pass.

- Keep misbehaving plugins from slowing wizolt's own UI loop:
  - Plugin fields are bounded like panel rows: at most 64, with text of at most 4,096
    characters, checked in the worker and again by the host. A near-1 MB field string cost
    36 ms of sanitizing on every statusbar paint.
  - View text validation scans with a regex, with the same rules. A 1,000-choice, 0.94 MB
    selection took 30.5 ms to validate on the UI loop and now takes 2.8 ms; an action
    updating a view in a loop could repeat that for its whole deadline.
  - Stderr is drained at a paced 8 MB/s. A plugin printing in a tight loop for 2 s cost the
    host 1.98 s of CPU and now costs 0.06 s; beyond the pace, only the plugin's writes block.
  Measured once each on Linux ARM64 / Python 3.14.7 with the scratch workloads described,
  before and after this change on `bugfix/plugin-system-audit`; not part of the benchmark suite.

- Admit no new work into a plugin that is stopping: its commands, tools and summarizer are
  refused and no longer listed or completed. Each new call used to renew the lease, so
  overlapping calls could keep a disabled plugin running indefinitely.

- Keep a plugin disabled from `/plugins` while startup is still loading plugins. Startup read
  the saved choices first and bypassed the management lock, so it went on to start the plugin:
  saved as disabled, yet running. A disable now waits for loading and then applies.

- Name each live plugin state once: `running`, `failed` or `off`, and while a change waits for
  a turn or that plugin's command, `starting`, `reloading` or `stopping`. `pending` used to
  cover all three waits, and `not loaded`/`disabled` duplicated the separate `enabled` choice.
  Flatten the status and component-visibility chains in the runtime into early returns.

- Fold `wizolt plugin install` into `enable`: one verb saves a plugin and prepares a dependency
  environment when the host, or the saved environment, cannot satisfy its `DEPENDENCIES`. An
  unchanged list reuses the saved environment; a custom interpreter is left alone. `install`
  is removed. Environments prepared before this change are rebuilt on their next enable.

- Rename the plugin SDK's `sample` event to `tick`: it is the UI refresh (about 5 Hz), not a
  lifecycle transition. Plugins observing `sample` now fail setup with the list of valid
  events; replace the name. The SDK reference's callback table gains a column for views,
  notices and settings writes, so one table answers what each callback may call.

- Polish the bundled pet: its mood colors only the outline, the face keeps the theme's text
  contrast and the caption is muted. It gains a cat's `ω` mouth, blinks now and then while
  working and wags its tail. It still takes two rows and only theme colors. Redraw the
  plugin overview and pet figures.

- Record that every bundled plugin is off by default: wizolt never switches on what the user
  has not explicitly asked for. Guard it with a test.

- Keep a plugin selection view's highlighted choice after a live update or scripted answer
  while a search filter is active. Focus used an index into all items rather than the visible
  rows, so Enter could submit a different choice than the one the user had highlighted.

- Fail a scripted plugin trial whose expected view updates never arrive, even when the plugin
  catches the resulting error. The timeout carried no message, so the trial reported success.

- Let plugins run subprocesses such as `git status` without breaking their worker. Children
  inherited the protocol's stdin and stdout: output corrupted replies and killed the plugin,
  and a child reading stdin swallowed host requests until the call timed out. The worker now
  speaks on private descriptors; stray output reaches the plugin's log.

- Give each contributed preset preview its own image files when preset names differ only by
  `-` and `_`; the second used to overwrite the first while the report listed both.

- Report layout and shortcut services as unavailable in scripted plugin trials, as trials
  without fixtures do, instead of failing the whole trial when the plugin handles that error.

- Stabilize the real stdio MCP cleanup test under parallel CI load: allow cold process startup,
  explicitly trigger cancellation during close, and bound PID waits. Preserve timeout and
  process-reaping assertions without requiring discovery to finish within two seconds.

## 0.73.0a2 - 2026-10-03

- Update the post-merge performance reference with paired nine-sample Linux ARM64 / Python
  3.14.7 measurements against alpha 1. Repeated plugin row projection improves by 52–95%;
  retain the independently confirmed roughly 10 ms startup cost of the pre-TUI key migration
  check. See the [release measurements](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#alpha-2-release-reference)
  for workloads, source revisions, output checks and trade-offs.

- Reclaim unused session lock files during retention cleanup, including leftovers from expired
  sessions and crashes. Validate lock identity after acquisition so concurrent cleanup cannot
  grant ownership of a deleted lock. Restart older Wizolt processes before using this version.
  Cover the open/unlink race with synchronized multi-process tests.

- Cache bounded plugin row projections by content, width and theme revision. In the
  [paired Linux ARM64 / Python 3.14.7 benchmark](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#cached-plugin-row-projection-dev27),
  1,000 unchanged ordinary/dense projections improve from 10.73/406.65 ms to 5.43/20.06 ms
  with identical output. Retain at most 128 rows; cold projections still do the full work.
  Add a multi-span benchmark and resize/recolor/content-isolation regression coverage.

- Remove early-alpha plugin preference migration and its startup write path. `config.toml`
  is the sole source of installed/enabled plugins, layout and shortcuts; runtime cache files
  no longer import preferences implicitly.

- Represent each plugin revision as one complete source/settings/interpreter snapshot. Live,
  pending and rollback workers share the same preparation path without parallel rollback fields.

- Unify keyboard and scripted plugin answers behind one validation boundary. Trials use the
  same defaults, selection order and form rules as live dialogs without accessing widget
  internals; invalid answers cannot partially change a draft.

- Add scripted offline plugin interactions with real dialog validation, bounded update waits,
  interaction previews and disposable settings writes. Reports name image paths explicitly as
  `svg_path`/`png_path` and include a stable cell-render digest. Document the complete authoring
  workflow in the built-in skill; live terminal behavior still needs terminal acceptance tests.

- Let plugin commands and tools atomically save their own declared settings, reset overrides
  to defaults and receive resolved values without replacing the live generation. Validate in
  the worker, retain config comments and reject concurrent changes instead of overwriting them.

- Remove obsolete aggregate plugin busy state and redundant shortcut persistence forwarding;
  keep behavioral regression checks and clarify live activation versus dependency installation.

- Prevent retiring plugin calls from reopening dismissed windows and keeping reload/disable
  pending. Reject arrays as installation records instead of accidentally enabling a builtin.
  Preserve other agents' saved layout changes when editing order or spacing.

- Keep plugin catalog queries read-only; import early-alpha preferences explicitly during
  startup or installation changes. Store generated dependency environment IDs instead of
  machine-specific interpreter paths in the config, preserving atomic installation switches.

- Let idle plugins reload or disable while another plugin's command is running. Active model
  turns still freeze the complete plugin registry until the turn ends.

- Keep healthy plugins running when installation preferences are malformed; report incomplete
  TOML during layout/shortcut refresh and recover after it is corrected. Reject dependency
  strings that could be interpreted as installer options. Refresh action keys when a queued
  plugin window changes before opening. Save enable/disable preferences before changing live
  or pending generations, so a failed config write leaves the previous instance intact.

- Keep plugin installations, enabled choices, layout and shortcuts in the user's config,
  separate from plugin-specific settings. Preserve existing alpha preferences and protect
  config writes against concurrent processes without blocking the UI.
- Record the [plugin UI performance comparison](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#interactive-views-and-portable-preferences-dev27):
  continuous plugin workloads remain close to the previous revision; retain measured startup
  costs of about 4 ms for bootstrap and 8 ms for worker activation. The release baseline is unchanged.

- Let plugins open host-owned input forms, searchable selectors, live modals and full-screen
  viewers, with scoped action keys and themed session notices. The optional layout plugin can
  manage saved global command shortcuts. Add `--no-plugins` recovery startup and a packaged
  interactive UI reference reachable from the built-in skill and `wizolt plugin paths`.

- Add declarative plugin view contracts and request-owned interaction lifetimes. Human
  interaction pauses execution deadlines; cancellation and replacement dismiss owned views.

- Keep API keys in `secrets.toml` beside the config (`<entry name> = "<key>"`), so `config.toml`
  can be shared. `--init-config` now writes a keyless config and a 0600 `secrets.toml`. A `key`
  written in the config still works and wins; at startup wizolt offers `[Y/n]` to move it. A
  declined move is remembered by fingerprint and only reminded about until a key is new or
  changed. `--migrate-secrets` moves keys without asking.

- Prepare real-terminal CLI fixtures with split secrets, keeping migration prompts out of
  unrelated UI scenarios; verify explicit migration still works after a remembered refusal.

- Check child process state in one observation in shell cancellation tests, avoiding false
  failures when a killed process disappears between a PID probe and reading its state.

- Test immediate Esc handling independently of CI scheduling delays, while still rejecting
  regressions that defer approval refusal or completion dismissal until a key-chord timeout.

- Isolate frontend tests from PyPI and GitHub background checks; reject external network
  attempts even when a background task catches the transport error.
- Clear inherited terminal-size variables in tests so tmux/Zellij resizing uses the actual PTY
  size and plugin status counts are not clipped to a stale 80-column width.

- Fix plugin model tests to use the declared `httpx2` dependency, allowing collection in clean environments without legacy `httpx`.

## 0.73.0a1 - 2026-10-03

Alpha 1: experimental plugin support. The plugin SDK may change incompatibly before the stable release.

- Compare Alpha/Beta/RC and final versions using Python package ordering in update checks.
- Refresh the performance reference after merging: first frame +2.4%, with about eight
  milliseconds of additional fresh-interpreter bootstrap cost retained for plugin assembly.
  Replay output hashes match; see [measurements and trade-offs](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#alpha-1-release-reference).

- Store plugin installations, enabled choices and layout at user level so they follow you
  across working directories; live plugin instances remain isolated per agent.

- Show an aligned `builtin` / `user` source column in the plugin manager.

- Replace the price-dependent plugin example with session token counts, including its illustrations
  and executable workshop example.

- Add declared and persistent plugin component spacing, included in the shared height budget;
  manage order and gaps through the layout plugin instead of the `/plugins` menu.
- Rewrite the plugins guide around user wishes and iterative prompts; move executable examples
  to the bundled workshop reference while retaining example validation and generated illustrations.

- Strongly recommend one local Git repository per user-authored plugin in the built-in workshop
  skill, with single-file and package examples.

- Clarify that registered plugin operations use the fixed `Plugin` gateway, not standalone
  model/ToolScript tool names, and distinguish offline trials from live host-service validation
  in the built-in skill, SDK reference and docstring, and user guide.

- Add `@plugin:NAME` completion and lightweight references. Mentions do not load plugins or
  inline capabilities; `Plugin list` can filter by exact plugin name before on-demand `describe`.

- Give plugin components stable per-slot ordering and an optional built-in `layout` plugin
  for agent-driven arrangement through the SDK API.
  Components receive viewport and remaining-height facts; the manager reports budget clipping.
  Add read-only session/tool events and actual agent-local execution counts, including parallel,
  nested, failed and cancelled tools. Document the contracts and cover them with worker-backed tests.

- Add enabled-plugin benchmarks and include bundled Markdown in benchmark source exports.
  The [dev26 review measurements](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#complete-branch-review) show no material
  regression against master on Linux ARM64 / CPython 3.14.7; retain the official baseline until
  the merged commit is measured. Document that baseline-update rule for releases.

- Keep plugin identities stable across reload/startup and preserve each revision's dependency
  interpreter for rollback. Validate plugin tool arguments inside the bounded worker, with no
  automatic remote schema retrieval, so slow schemas cannot freeze the host. Add regression tests
  for renamed packages, dependency rollback, external references and blocking schema evaluation.

- Make the built-in plugin skill self-contained with a public API/type index, limits, appearance
  grammar, source-discovery guidance and executable reference tests. Add `wizolt plugin paths`
  to locate the current executable's documentation and SDK source without loading configuration.

- Align plugin-manager columns across resizing and long names. Show current-agent live plugin
  counts in statusbar presets and expose `{plugins.count}` to custom formats; hide zero by default.

- Add a single active plugin summary strategy for manual/automatic compaction, with protected
  history boundaries, core validation, builtin fallback, and an offline `--summarize` trial.

- Let explicit plugin commands make isolated text requests through configured models, with
  per-request usage, bounded reverse RPC and cancellation; keep offline trials free of model calls.

- Add lazy plugin services for reusable connections, with cancellation before teardown and
  bounded cleanup on disable, reload and exit. Keep validation and sampling free of service startup.

- Open bounded UI slots above the divider and below the input, multicolor rows, read-only usage
  and context facts, and sampling observers. Add context-bar/token-wave skill examples and
  configurable pet placement; keep live and offline previews under the same height budget.

- Allow plugins to register namespaced colorschemes and statusbar/divider format presets in
  `/theme`, with validation, live reload, agent-local catalogs and safe disabled fallbacks.

- Support multi-file plugins through `pyproject.toml`, configurable entry callables, flat/src
  layouts and resources, with bounded source snapshots and whole-package reload/rollback.

- Add per-plugin `[plugins.NAME]` settings, immutable SDK configuration with schema validation
  and defaults, shared CLI/live validation, and source-plus-settings rollback.

- Rewrite the plugins guide for users: shorter sections, four example plugins with pictures of
  their effect, and figures drawn by `docs/tools/render.py` from the guide's own example code.
  Tests run every guide example through the same checks the agent uses.
- The plugin-workshop skill links its references by absolute path, runs this session's own
  `wizolt`, says to install before testing plugins with dependencies, explains installed names,
  and tells the agent to add abilities for itself as plugin tools. Appearance examples write the
  invisible Powerline join glyphs as ``/``.
- `/status` gains a **Progress** tab, second after Overview: the agent's own note, with its goal,
  a done-of-total meter, each plan step marked done, in progress, blocked or to do, what it knows,
  and its check. It only reads the note; requests are unchanged.
- The `/status` Context tab names its parts for what you configure: system prompt, system tools,
  MCP servers, memory files (AGENTS.md), skills and messages. Plugins see the same names in
  `context.window.parts`. Only the labels change; requests and their cached prefix do not.
- Approving a plugin reload shows what changes, worked out without running plugin code: each
  plugin to enable or disable, or with changed code or settings, and which unchanged plugins
  restart and lose their in-memory state.
- Give the agent one small, always-present `Plugin` tool: `reload` applies saved plugin choices,
  and `list`/`describe`/`call` reach tools that plugins register, disclosed on request. Its
  schema never changes, so enabling plugins does not break the prompt cache; calls need approval.
- Agent shell commands receive `WIZOLT_EXECUTABLE`, `WIZOLT_CONFIG` and `WIZOLT_SESSION_CWD`, and
  `wizolt plugin` defaults `--config`/`--project` to them, so an agent manages its own session's
  plugins even after `cd` or with several wizolt installations.
- `wizolt plugin test` previews each statusbar/divider preset a plugin contributes, with its
  sampled fields and segment backgrounds, and fails when a preset cannot render those values.
- Failed plugin reloads and inspection of a failed plugin include bounded `traceback` and `log`
  tails, so the failing line is visible without rerunning an offline trial.
- Add isolated plugin trials with JSON feedback and PNG/SVG component previews via `wizolt plugin validate/test`.
- Standalone plugin commands manage saved project choices; the agent applies them with `Plugin`.
- Run plugin generations in managed processes, cache UI projections, and support worker dependency environments without restarting wizolt.
- Register plugin slash commands in the same dispatch and completion catalog as built-ins, with conflict checks and turn admission.

### Fixed

- Reloading plugins from the agent crashed the turn with `'coroutine' object has no attribute
  'encode'` and never reloaded: the runner did not await an async mutating tool.
- Cancelling a plugin command or summarizer (for example with Ctrl-C) no longer kills a plugin
  whose callback stops when asked; only an unresponsive worker is terminated.
- A `{join:…}` without its Powerline glyph now names U+E0B0 / U+E0B2 instead of reporting an
  unknown field; the appearance references spell out the code points, which often render invisibly.
- A summarizer plugin no longer fails, and disappears for the rest of the session, when the span
  to compact is large: non-English conversations passed the 1 MiB limit well inside a 200k
  window. Requests from wizolt now have their own 64 MiB bound; plugin replies keep 1 MiB.
- The `/plugins` preview lists a plugin's preset names instead of `statusbar, divider` for every
  plugin, and shortens long source paths from the left so the file name stays visible.
- The `/theme` Input tab no longer spends a row on a blank line after its sample, so a 16-row
  picker lists all six styles instead of four; samples inside a framed preview fit the frame
  instead of ending in a stray `…`.
- `wizolt plugin test --facts/--summarize` accept pipes and symlinks such as `<(...)`, and a
  rejected theme or preset reports stage `validate` instead of `load`.
- Opening `/status` no longer lays out prompt-area plugin components for 80 columns until the
  next repaint.
- A plugin whose setup fails now reports its own traceback in trials and reloads, instead of a
  later "Plugin is not loaded" from teardown.
- A saved plugin theme no longer prints an "unknown theme" warning at every startup before the
  plugin loads and applies it.
- Updated benchmark and documentation render helpers for the current completed-message API.

### Added

- Experimental Python plugins with agent-local instances, safe-boundary reload, rollback,
  project enable/disable preferences, a human `/plugins` manager, and the agent's `Plugin` tool.
  Plugins can register commands, tools, bar fields, turn observers, and bounded theme-aware
  components above the input or in `/status`. Dependency installation prepares a separate
  worker environment without restarting the host.
- Built-in `plugin-workshop` skill with inline SDK examples, and a small theme-aware pet plugin,
  installed but disabled by default. Added lifecycle, dependency and UI tests and design notes.

## 0.72.0 - 2026-10-03

### Added

- `/status` opens a tabbed view inside one frame: **Overview** (agent, model, a context meter
  and one-line usage totals) first, then **Context**, **Usage** and **Session**. The Context tab
  breaks the next request's locally estimated tokens down by part (system, tool definitions, MCP
  tools, instructions, skills, messages) on a bar measured against the compaction threshold, and
  keeps the estimate apart from the provider-reported reading. Every tab is one table, and all of
  them share one label column, so the value column never moves between tabs or report sections;
  numbers right-align together, and a heading opens only where a tab holds several groups. Values
  take the theme's roles (the statusbar's colors for model, context and cache, number colors for
  counts) against muted labels inside a muted frame. Without an interactive terminal it prints
  every tab in the same frame, and that report reflows when the pane resizes.
- `/theme`'s StatusBar tab moves usage between **All left** and **Left / Right** with **p**, for
  the highlighted layout and any you choose next. The choice is saved only as
  `ui.statusbar.format`: the preset's name, or its full template for Left / Right. Powerline and
  lualine joins turn toward their neighbors on either side.
- **f** on the StatusBar or Divider tab shows the selected format and what a preset stands for,
  copies it or a TOML block through the system clipboard command (reporting when none worked), and
  edits it in a multiline draft previewed with the real renderer. Invalid drafts report a line and
  column and never reach the config; **Ctrl-S** keeps a draft and **Esc** discards it. On the
  Divider tab's Sweep rows, **f** opens `ui.divider.sweep`'s formula the same way.
- The context bar's parts take a generated color series (`Theme.series`) instead of theme roles,
  which read as one color in several themes: hues step by the golden angle, so neighbors sit at
  least 90° apart on the color wheel, at one OKLCH lightness and chroma per dark or light
  background, so every part is equally prominent and at least 3:1 against it. A part too small for
  a cell shows a quiet legend square.

### Changed

- Built-in statusbar presets now default to **All left**. `split`, `monitor`, `blocks`, `vim`,
  `lualine` and `powerline` previously kept usage at the right edge; press **p** in `/theme`
  to restore that. Formats that no preset produces are recognized as custom and never rewritten.
- Template errors for an unmatched `{`, `}`, `[` or `]` now name their line and column.
- Internal: statusbar presets are built from their two groups by one placement function, and
  `/status` collects a single snapshot before laying it out. The unused markdown "compact" answer
  mode and `progress_bar` helper are removed.

### Documentation

- Describe the tabbed `/status`, statusbar placement and the format panel; redraw the `/status`
  and cache term-shots and the statusbar figure.

### Tests

- Cover placement round trips through the format alone, join direction, the format panel's copy,
  edit, validation and cancel paths, the clipboard commands, and the `/status` view. A new shared
  tmux/Zellij scenario resizes a format draft, the `/status` view and its printed report.

## 0.71.3 - 2026-10-03

### Fixed

- Run the CPR resize test's transition and frame assertions on the application's event loop,
  rather than treating the previous frame's height as resize completion. Read modal cursor
  visibility from one published frame while renderer resets are in progress.
- Rebuild terminal transcript on resize notifications even when the final dimensions match the
  previous frame. Coalesced shrink/grow events could otherwise leave gaps in tool output.
  Add a controlled event-loop pause regression and retain raw tmux output and driver logs as
  CI failure artifacts.

### Changed

- Include the original process group and remaining process state in shell-cancellation test
  failures to distinguish a surviving child from process-liveness reporting problems.

## 0.71.2 - 2026-10-03

### Fixed

- Track transcript projection dimensions independently of renderer resets, including height
  changes after live output finishes. Rebuild retained output for either resize event order;
  height-only resizes now share the shell-history purge cost of width changes. Promote fresh-pane
  zoom checks from expected failures to regressions and update the documented terminal trade-offs.
- Let the terminal test model grow its cell storage after clearing a shorter screen.
- Make the agent self-stop terminal test wait for the restored input prompt, rather than the
  completed-agent count already visible in its confirmation dialog; exercise repeated stops.

## 0.71.1 - 2026-10-03

### Removed

- Remove `/context`, including its manual `reset` subcommand. Use `/status` to check context
  usage; the agent's `Context` tool still supports scheduling a reset.

### Fixed

- Size Ctrl-O details from the active terminal instead of stale `LINES`/`COLUMNS` variables,
  and keep `G` anchored to the end across resizes. Make the scrollback test wait for a completed
  render snapshot instead of reading it while the renderer is resetting it.
- Rebuild the transcript when a redraw observes a resize before its notification arrives,
  preventing live Job output from remaining between its command and final result.

## 0.71.0 - 2026-10-02

### Added

- `Ctrl-O` opens an edit's recorded diff, whole and syntax-highlighted, in the same red/green
  bands the transcript uses. The transcript trims a long replay's diffs, so this is the way to
  read one after the fact or after a resume.
- The command word of a `/` draft is tinted while it is typed: the theme's accent once it names
  a command or skill, red once no spelling would accept it. A word that is still a prefix of
  one keeps the plain colour while the completion menu guides it.

### Changed

- The Ctrl-O list marks stored calls with a success or failure verdict, including failed
  Bash and ToolScript executions.
- Ctrl-O details use theme-colored title bands, compact metadata and bordered sections.
  Commands have a subtle background; logs and results remain literal text. A shared
  `DetailSheet` owns layout, scrolling and a single-width cache across tools and approvals.
- Exercise detail navigation and resizing in real tmux and Zellij panes; update the user
  guide with renderer-generated examples and remove obsolete net-diff design descriptions.
- Diff file and hunk headers step out of the line-number gutter, both in the sheets and in the
  transcript's edit previews: the rail is for the lines the numbers place.
- Diff chrome -- the gutter rail, the file and hunk heads, the +/- signs -- is no longer pinned
  to fixed ANSI colors. Theme files recolor it through the `[diff]` keys `gutter`, `header`,
  `hunk`, `added_sign` and `removed_sign`, alongside the bands.

### Removed

- Remove `/diff` and the net-diff view it fed. An edit record now describes only the edit that
  produced it: no round or session aggregate is computed, and the before/after file snapshots
  that aggregate needed are no longer stored. Edits still appear as diffs as they happen, and a
  resumed session still replays them; `git` answers what the workspace holds.

### Fixed

- Avoid quadratic wrapping of long lines in Ctrl-O and other text views without truncating
  their contents. A 100,000-character diff line measured 2,400 → 27 ms for a new 60-column
  detail layout on Linux ARM64 / Python 3.14; see the
  [comparison](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#detail-wrapping).
- Keep silent failed Bash calls available in Ctrl-O, preserve literal Job output instead of
  interpreting it as Markdown or shell source, and fit long detail titles to narrow terminals.
- Mark stored failed ToolScript executions as failures in Ctrl-O instead of showing a success check.
- Keep typing and Backspace working after Ctrl-Space: ignore the inherited text-selection
  shortcut that could silently lock input until Ctrl-C cleared the draft.
- Run Job shell commands without rewriting their source, preserving trailing semicolons,
  comments and heredocs while capturing both output streams. Remove temporary logs when a
  job cannot start.
- A failed `latest` pointer update no longer fails an already-written session checkpoint or
  duplicates messages on retry. Continue-session discovery skips child snapshots even when
  the pointer is missing, stale, or names a child.
- Keep live Bash/Job previews and `stored` result rows attached to their tool calls when
  terminal resizing overlaps tool output. Add continuous-output zoom coverage for tmux and Zellij.

## 0.70.1 - 2026-10-02

### Fixed

- Close the `/agents` picker when it stops the agent on screen, whether by **x** or **X**. A
  picker opened while that agent's turn was still settling ran outside the agent's own task, so
  the stop left it open and it reopened; the next typed command then landed in its filter. The
  tmux 3.4 acceptance job hit this timing. Stopping another agent still keeps the picker open.

## 0.70.0 - 2026-10-02

### Performance

- Avoid repeating unchanged agent metadata and empty default state in session checkpoints;
  copy only durable state fields. Update the [local benchmark reference](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#subagent-review)
  with paired and interleaved measurements, including the remaining cost of final turn snapshots.

### Fixed

- Normalize older string-encoded archived results on session load, preserving resumable family
  histories. Treat null wait timeouts as the default and report invalid timeout types clearly.
  Clarify waiting through queued turns and report missing archive frontends without a bare KeyError.

- Keep subagent delivery receipts in structured message metadata instead of parsing rendered
  output, so tool framing and hook feedback cannot cause duplicate completion notices.
- Use typed archive records with boolean flags and structured result envelopes; remove duplicated
  answer excerpts. Centralize child inbox ownership at frontend turn boundaries.

- Drain child frontend input before model-initiated archival takes the group lock, preventing
  cancellation from deadlocking on an accepted between-turn submission. Reopen retained views
  if archival fails or is cancelled.

### Documentation

- Add macOS-style window chrome to terminal illustrations while leaving SVG figures unchanged.
- Shorten the subagent guide with terminal illustrations and key tables; replace obsolete
  delegation/worker terminology while retaining the documented `[worker]` configuration alias.

### Added

- Allow `Subagent wait` without `agent_ids` to wait for any currently running direct child.
  Return immediately when none are running; explicit lists still support reading settled targets.

- Wait for any of several subagents with `agent_ids`, returning all settled targets without
  stopping the others. Single-target waits also use a list; timeouts return an empty list.

- Let main request `Subagent archive`, with human confirmation even under yolo. Preview the
  affected branch and reject changed scopes; children cannot request archival. Keep `send`
  approval unchanged and safely settle child frontend input during model-initiated archival.

- Add read-only `Subagent inspect` for bounded task, plan, message and tool-activity snapshots,
  including archived agents. Include archived IDs in `list`; inspecting a result avoids a duplicate notification.

- Report direct children's latest settled results automatically at the parent's next model request,
  with bounded excerpts and persistent delivery receipts. Preserve unseen results across resume
  and archival; avoid duplicate notifications after successful `list`/`wait` retrieval.

- Archive agent branches with confirmation in `/agents`, freeing slots while retaining read-only
  history at the end of the same picker. Archived agents stay archived after resume.

- Show each agent's current or last turn duration in `/agents`, retaining it across resume.

- Label child transcript notices with `subagent [name]` and main notices with `agent [main]`.

- Configure new child defaults with `[subagent]` provider/model/reasoning/api settings, including
  forked skills. Accept legacy `[worker]` fields as fallbacks; per-child approval and saved settings win.

- Emphasize background agent completion, failure and input requests with theme-aware notices;
  highlight waiting agents separately in every statusbar preset, including narrow screens.
  Show breathing activity dots in `/agents`, with static themed dots for settled/input-wait states.

- Let subagent waits last up to 10 minutes, defaulting to 3 minutes. Timeouts leave children running.

- Show retained agent totals (including main), running agents and input waits in every built-in
  statusbar layout when children exist. Keep group counts separate from selected-agent usage,
  follow independent statusbar themes and segmented colors, and expose `agents.count`,
  `agents.running` and `agents.waiting` to custom templates. `/status` reports the same group counts.

- Parallel subagents with separate conversations, model settings, input histories and usage
  statistics in one shared workspace. `/agents` previews tasks and replies before Enter switches
  the active conversation; `/status`, the statusbar and input follow the selected agent.
  `Subagent` tool calls spawn, steer, list, wait for and stop children; Ctrl-C stops the selected
  agent and `/agents stop-all` stops the group. Main-session resume restores child conversations.
- Independent statusbar and divider color themes via `ui.statusbar.theme` and
  `ui.divider.theme`, including custom themes, `inherit` (the default) and terminal-following
  `auto`. Select and preview colors in their `/theme` tabs or with
  `/theme statusbar|divider theme NAME`; Space confirms choices and Tab switches groups.

### Fixed

- Protect admitted image assets from concurrent snapshot collection until queued/history ownership
  takes over, and discard uncommitted log tails before retrying snapshot appends.
- Isolate child frontend restoration failures, notify the selected child when main needs input,
  and print the main conversation's resume command when exiting from a child.
- Report interrupted forked skills as tool failures rather than returning an empty success.
- Verify themed statusbar band colors and remove obsolete worker guidance from skill warnings
  and input rendering comments.

- Restore the input prompt when a child stops itself from `/agents`, including completed
  children using either confirmed `x` or immediate `X`; do not leave the view stuck cancelling.

- Preserve fitting styled text instead of replacing its last cells with an ellipsis, including
  the agent picker's current-agent marker and preview rows.

- Give every divider preset the green model-activity pulse, including plain, powerline, rail
  and capsule. Animate the same pulse in `/theme` running/queued previews, independently of
  the selected rule sweep; idle samples remain still.

- Restore healthy child conversations even when another child's snapshot is missing or corrupt;
  report the skipped snapshot and preserve its recovery files. Serialize restore with child
  admission, and restore retained children in the non-TTY frontend too.

- Refuse child approvals when no interactive frontend is attached, rather than blocking the
  event loop or consuming stdin intended for the main conversation.

- Refuse subagent tool requests to stop main or wait for the calling agent, while preserving
  user control through the agent picker and Ctrl-C.

- Wake child inputs accepted during the final snapshot without overlapping inbox consumers.
  Failed or interrupted children retain queued work without automatically restarting it;
  explicit follow-ups during settlement can resume them.

- Keep model-authored child tasks literal, including `exit` and slash-prefixed paths. Persist
  frontend command provenance so only user submissions can execute child-session commands.

- Restore main-session Up/Ctrl-P recall across sessions and projects from `history.txt`, while
  keeping each child's keyboard history private. Keyboard recall does not populate model context.

- Restore the running input mode after loading models inside a subagent approval, including
  failures and cancellation, so steering remains available while the parent waits for children.
- Keep `Subagent list/stop/wait` usable when interrupted tool-call messages have null content.
  Return a stopped child's settled state, preserve its last textual answer, and keep siblings running.
- Require unique task-based child names; freeze a distinct forked-skill name before approval so
  repeated and parallel invocations of the same skill can create separate children.
- Bound `/agents` previews in bordered windows with wrapped task summaries and live reply text.
  Add **x** to stop the highlighted agent after confirmation and **Shift+X** to stop immediately;
  retain conversations and keep the picker open. Integrate identity/counts into segmented
  statusbar surfaces rather than inline bracket badges.

- Audit main/subagent state ownership: isolate completion/instruction resolvers and MCP document
  injection memory (including reset/compaction invalidation), pin inherited provider/model/effort/API choices for child restore, and keep
  interleaved peer edits out of an agent's diff. Serialize shared-file Read/Edit transactions
  within the process, including symlink aliases, and refuse stale concurrent plans. Reap owned
  background jobs and promoted output threads on session shutdown. Add isolation, concurrent
  persistence, edit attribution and resource-lifetime regressions.
- Consolidate maintainer documents under `design/`, update references, and document the complete
  state-sharing contract alongside subagent ownership constraints in code. Refresh user guidance
  on independent notes/plans, selected-agent diffs, resume settings and background-job lifetime.
- Send actual arrow-key sequences in the Zellij acceptance driver so agent selection and
  approval configuration scenarios exercise navigation rather than literal `Up`/`Down` text.

- Restore mandatory subagent spawn/send approvals under `--yolo` and the approval-time
  provider/model/effort/API picker. Each child has an independent draft before its first request,
  including forked skills. Add `runtime.max_subagents` (default 3, range 0–32) across the whole
  group, expose it to models and `/status`, and remove the obsolete `/set runtime.worker` entry.
- Cover named-theme startup scrollback after renaming the agent status color; every built-in
  palette defines the new role. Adopt the fast-start TUI into the agent supervisor, and retain
  task previews before the first answer. Report children cancelled before their first turn as
  interrupted. Preserve first-input history through startup cleanup, show `/agents` with only
  the main agent, and settle accepted admission before shutting down. Drain final selected-agent
  output and close model clients even if saving fails. Add real-terminal switching and resize coverage.
- Strip the remaining image bookkeeping keys (`_images_text_only`, `_tool_image_question`) from
  Chat Completions request bodies; the Responses and Anthropic wires never carried them.
- Keep streamed Chat refusals and citations: refusal deltas now stream as the answer (as the
  Responses wire already does) instead of failing the turn as an empty response, and delta
  annotations feed the same source footer the non-streaming path builds.
- Raise a clean ModelError when a 200 chat response carries no choices (gateway error envelopes),
  instead of an IndexError escaping outside the request's error contract.
- Keep a snapshot write from deleting an image attached while the write runs: the asset
  collector now judges only the files that existed when the plan was frozen, so a mid-write
  upload survives for the next reference set.
- Read a session log with a torn trailing record (a crash or full disk mid-append) instead of
  failing every later load with a JSONDecodeError traceback; a torn first line is refused cleanly.
- Keep hunk lines that render as file headers (`--- drop ...` SQL/Lua comments) when
  reconstructing legacy diffs, so those deletions stop vanishing from `/diff`.
- Report a killed background job as `killed` (with its negative exit code) instead of `done`;
  `Job kill` and `Job list` now tell the model what actually happened.
- Stop a .gitignore negation from un-ignoring paths below the name it negates: `!foo` now decides
  only `foo` itself, never `foo/bar/`, so the no-Git/no-rg @-mention walk no longer offers files
  Git keeps ignored (verified against `git check-ignore` on a materialized tree).

### Changed

- Open archived agents from `/agents` in the ordinary agent view, replayed from their snapshot
  with an `archived` statusbar state and a read-only input line whose Enter opens `/agents`,
  replacing the separate raw-JSON text viewer. The view is built on first open, never joins the
  live group and holds no session lease, so it cannot drive turns or write snapshots; live agent
  views are unchanged. Archiving the agent on screen, from `/agents` or by main's model, keeps
  you on it in that read-only view instead of switching to main.

- Give every `blocks` identity part its own solid rectangle — agent, YOLO, group counts and
  provider no longer share one band — and drop the `·` text divider, so the preset is cut by
  background rectangles only. Group counts read `agents 4 run 2`. Redraw the statusbar preset
  comparison figure.

- Align `/agents` names, states and context watermarks in bounded columns. Match selection
  width to the preview frame, separate task/reply headings from their body in roomy panes,
  and retain compact previews on small terminals.

- Document and test that forked skills share the retained-child limit, including zero, and
  never silently fall back to the main conversation when creation is refused.

- Give `/theme` tabs, controls and choices more breathing room, with titled, padded preview
  panels in roomy panes. Keep compact previews in small panes and stable height across tabs,
  search and terminal resizes; refresh the picker illustration.

- Refresh statusbar colors with restrained theme-derived surfaces. Preserve `default`'s original
  plain, left-aligned layout; give `powerline` and `lualine` separate arrow-linked identity, model,
  provider, effort, YOLO and group-count segments. Prioritize left-hand identity over right-hand
  metrics on narrow rows, and join `blocks` without gaps. Separate segment backgrounds from
  readable text colors, choose contrasting segment text, and refresh all ten layout illustrations.

- Clean up test import ordering, unused bindings and redundant returns so `ruff check tests` passes;
  include tests in the local lint target and contributor quality checks.

- Replace serial worker delegation with the agent group and independent frontend runtimes;
  remove `Delegate`, `/worker`, `[worker]` and `runtime.worker`. Update the user and design docs
  for shared files, separate statistics, steering and child lifecycle; no compatibility aliases.
- Record the post-0.62.0 theme refresh's benchmarks against 0.62.0 (`11493363` → `ca45fa61`) on
  Linux aarch64 / CPython 3.14.7. Apparent regressions in a paired nine-sample run (banner +5.2%,
  sub-millisecond replay appends +5.8%) did not reproduce in six interleaved rounds: first prompt
  frame 182.49 → 178.29 ms (30 samples), appending 100 blocks 0.631 → 0.601 ms and recoloring
  106.39 → 106.51 ms (54 samples). All replay output hashes match. See the
  [benchmark report](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#theme-refresh-against-0620).

## 0.63.0 - 2026-09-30

### Changed

- Refresh all statusbar presets with distinct provider/model/effort colors, quieter secondary
  details and context warnings at 70%/90%. Replace lualine's fixed `CHAT` label with the provider,
  add provider segments to blocks/powerline, and drop optional details first on narrow panes.
  Preserve YOLO/worker labels and the compact model-only identity in minimal.
- Make PaperColor syntax mappings explicit with keyword arguments and upstream color checks;
  clarify user-turn spacing bookkeeping, short-pane padding and the deliberate green success role.

- Replace the broad theme collection with distinct `slate`, `forest`, `sand`, `plum` and
  `paper` presets, plus Gruvbox Dark, Solarized Dark, Dracula and PaperColor light/dark.
  Preserve the default `dark` palette. Unknown or removed names fall back to `dark`,
  without compatibility aliases; explicit `auto` still follows the terminal.
- Reduce diff choices to `auto`, `classic`, `delta` and `zebra`. All built-in themes default
  to the unchanged classic diff colors. Custom theme files and inline overrides remain supported.

### Removed

- Remove the `/resend` command. A request that fails transiently still retries on its own, and
  recalling a follow-up the request has already sent (Ctrl-P) still replaces it in flight.

### Documentation

- Streamline the README around practical highlights and a short setup guide.
- Add an English, monospace HTML comparison of actual presets with statusbar and divider
  selectors and copyable settings. Keep its reusable generator under `docs/tools/` and
  refresh the appearance guide, examples and illustrations.
- Keep the generated HTML comparison local and out of version control.

### Fixed

- Keep Bash/Job live previews beside their transcript header instead of stranding `running…`
  near the pane bottom. Place spare space below the preview while keeping input and status fixed;
  cover consecutive commands and terminal resizes in model and real-multiplexer tests.

- Keep message backgrounds to text rows. Give input shaded rows above and below its text and a plain gap
  before the statusbar; keep another plain row between divider and input. Use whitespace
  below sent messages instead of an extra separator. Preserve configurable `user_bg` colors
  and keep live output and queued messages off the input band.
- Reject custom theme names that differ from a built-in only in case.

- Send actual Space and Tab bytes in the Zellij test adapter; the appearance acceptance test's
  "pin this layout" and "jump groups" presses were being typed as text, so its cycle that saves
  `preset:rail` never pinned a layout and failed deterministically.

## 0.62.0 - 2026-09-30

### Added

- Custom themes can be defined directly under `[ui.themes.NAME]` in the main config and
  selected in `/theme`. Existing theme files still work; a usable inline definition takes
  precedence when names match.
- `/theme` has an Input tab with five prompt-symbol presets and editable ordinary/follow-up
  prefixes. `e` opens the editor; Enter applies the edit, then Enter in the list saves it.
  Prefixes preview live, cancel restores the original, and `[ui.input] prompt` / `running`
  retain custom text across sessions. `/theme input NAME` selects a preset directly.
- Themes ported from Vim and Neovim colorschemes, each from its own source: the classics
  `desert`, `zenburn` and `jellybeans`, and `tokyonight`, `catppuccin-dark` and
  `catppuccin-light` (mocha and latte), `kanagawa`, `rose-pine-dark` and `rose-pine-light` (main
  and dawn), and `everforest`. Where Pygments has no style for a scheme, one is generated from its
  syntax highlight groups, so code is colored as in the editor. `runtime.theme` accepts
  `catppuccin` and `rose-pine` to follow the terminal's background, like `gruvbox`.
- A `[status.band]` style lays a statusbar template on the theme's status band, set by a
  `status_bg` role; the `vim`, `split` and `monitor` presets use it.
- Divider previews set their idle, running and queued examples a line apart.
- Diff styles: `/theme` offers the colors diffs are drawn in, with a live preview,
  saved as `ui.diff.style`. Each named theme has its own, the DiffAdd and DiffDelete colors of its
  Neovim port with changed words a shade stronger, and pairs with it under the default `auto`;
  `dark` and `light` keep `classic`, the previous colors. Any theme can use `classic`, delta's
  defaults, or sets from delta's theme collection: `zebra`, `gruvmax-fang`, `platypus`,
  `calochortus-lyallii`, `colibri` and `mantis-shrimp`.
- A `divider_label` role for the working divider's label, so a theme file can color it apart
  from `accent_secondary`.
- A warning at startup and after `/theme` when exact colors (a named theme, or a diff style other
  than `classic`) will be rounded to 256 colors because `COLORTERM` is not `truecolor`; rounded,
  dark diff lines can look black. The docs explain how to set it.

### Changed

- Refresh the appearance benchmark report for the final reviewed source, retaining the
  previous results and the original `master` baseline.
- Give each appearance preview a descriptive heading, report how many color samples fit,
  clip wide samples without losing their colors, and show input-symbol samples on `user_bg`.
- Label the Colorscheme preview's code, diff, user message, reply, tool call, result and menu
  samples; larger panes show all of them while small panes keep more choices visible.
- Give the input area and sent user messages a subtle full-width background that follows
  the theme, with one row of padding above and below the text. Custom themes can change
  `user_bg` or use `default` to keep the terminal background.
- Record the appearance branch's nine-sample comparison against `master`, including startup,
  replay, recoloring and memory measurements in the
  [benchmark report](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#appearance-review-against-master).
- Use the classic diff style in the getting-started guide's first-turn illustration.
- Distinguish documentation concept diagrams from terminal previews: context, caching, skills,
  hooks and worker flows use transparent backgrounds, serif text and fine arrows that match
  the documentation, without terminal window decorations.
- Simplify the remaining user guides, especially tools, skills, hooks, interaction and
  configuration. Add skill and hook workflow diagrams and explain inline theme setup.
  Wide reference tables scroll within the page on narrow screens.
- Make appearance customization easier to follow with copyable examples and matching figures.
  Add illustrations for a first turn, follow-ups, compaction, caching and worker handoffs, plus
  a reusable offline SVG generator and instructions under `docs/tools/`.

- The `/theme` picker points to the config file beside its shortcuts for full customization.
- The `@file:` picker follows the active colorscheme, including its background, selected row,
  matches and hints; reopening it after `/theme` uses the new colors. It also honors `NO_COLOR`.
- Improve text contrast across all named themes and bar presets: brighter hints and field labels,
  readable context warnings on status bands, matching identity text inside solid segments, and
  readable capsule labels and rail metrics. Default layouts and transparent statusbars remain.

- The appearance guide uses rendered theme, picker, diff, statusbar and divider previews;
  custom syntax moves to a separate reference. Usage, configuration and catalog guides use
  shorter instructions focused on user choices.

- `/theme` combines Colorscheme, Diff, StatusBar and Divider in one tabbed picker. `h`/`l`
  and left/right arrows switch tabs; Enter saves changes across tabs, and Esc restores the
  previewed settings. Tabs keep a stable height while switching and searching, with shortcuts
  beside the tabs and a shorter theme sample in small panes. Divider layouts and sweeps share
  one list: Space chooses a value and Tab jumps groups, so browsing animations keeps the chosen
  layout. Direct forms and completion
  use `/theme diff|statusbar|divider|sweep NAME`; `/statusbar` and `/divider` are removed.

- Named themes color each status bar field by what it is: the model in the accent, reasoning in
  the second accent, usage in blue rather than a warning yellow, tools in grey, readable on the
  status band and off it. The working divider keeps to one hue: its label takes the accent its
  glow is drawn in.
- The theme picker no longer lists a light-and-dark pair beside its two themes; the pair's name
  still works in `runtime.theme`.
- A Powerline join that meets no segment no longer paints `bg:default`, so it takes the row's
  own background.
- `light` highlights code with Pygments' `vs` style instead of `default`, whose bold green
  keywords clashed with its GitHub-blue builtins.

### Removed

- The `snazzy`, `solarized-dark`, `solarized-light`, `nord`, `dracula`, `monokai` and
  `github-dark` themes, for the Neovim ports. A config that still names one reports an unknown
  theme and uses the one `auto` picks; a theme file based on one reports its base.

### Fixed

- Preserve full-width backgrounds and padding for RGB or indexed colors whose components
  resemble terminal style-reset codes; foreground color components no longer preserve stray padding.
- Keep the `/theme` search field and nearby shortcuts visible when no choices match.
- Let open inline menus grow after enlarging the terminal, so additional theme samples become visible.
- Hide the terminal cursor inside inline menus so it cannot appear as a blinking block
  over the divider's sweep preview. The input cursor returns when the menu closes.
- Custom themes using ANSI colors or `default` no longer crash statusbar or file-picker
  rendering during contrast adjustment.
- `/theme` recalculates its dimensions after a terminal resize and limits previews in small
  panes. Very short panes keep the focused choice and controls visible.
- Invalid array or table values for `ui.diff.style` report a configuration warning and use
  `auto` instead of crashing startup.
- A diff style other than `classic` is drawn in exact colors under `dark` and `light` too, on a
  terminal that sets `COLORTERM=truecolor`. It was rounded to 256 colors, where its dark added
  lines turned black.

## 0.61.0 - 2026-09-30

### Added

- Built-in `snazzy` theme, from the published Snazzy palette. Code is highlighted with Pygments'
  `dracula` style, which shares its background, since Pygments has no Snazzy style.

### Changed

- The context figure in the `minimal`, `split`, `compact`, `brackets`, `monitor`, `blocks` and
  `vim` statusbars turns yellow from 70% and red from 90%, meter included.

## 0.60.0 - 2026-09-29

### Changed

- Restyle the built-in bar presets other than `default`, `powerline`, `lualine` and the `comet`
  divider. `minimal` and `split` statusbars draw a context meter (`▰▰▱▱▱`); `monitor` pairs dim
  labels with bright values; `compact` joins its fields with `›`; `blocks` splits cache and
  context into separate blocks; `vim` colors its fields and shows MCP when there is room;
  `brackets` dims its brackets. The `frame`, `double` and `right` dividers set their label in
  title tees (`┤ ├`, `╡ ╞`); those, `capsule`, `minimal`, `dashed` and `dotted` show the waiting
  dot, and `dashed` and `dotted` lead in with a short rule like `comet`.

### Documentation

- Give themes, statusbar layouts, dividers and sweep formulas a dedicated Appearance guide,
  linked from configuration, commands and the documentation navigation.

### Fixed

- Limit the startup skill-scan test's render assertion and blocking gate to the initial scan;
  turn-start rescans can legitimately run between a scrollback write and the next redraw.
- Send an actual Ctrl-C in the Zellij test adapter so the divider cancellation acceptance test
  can close its layout picker; cover control keys and literal text without requiring Zellij.
- Use `itertools.pairwise` in the sweep smoothness test so repository-wide Ruff checks pass.

## 0.59.0 - 2026-09-29

### Added

- Refine the sweep picker to `comet`, `ripple`, `aurora` and `none`. The comet now eases at the
  ends with a directional fading tail; ripple expands from the middle and aurora overlaps slow
  bands of light. A normalized `u` coordinate follows the fill regions, keeping preset timing
  independent of terminal width and avoiding time spent behind labels. Existing `x`, `t`, `w`
  formulas and older named presets remain supported.

- Focus the divider picker on five layouts: the quiet `comet`, a centered rounded `capsule`,
  an inset `frame`, a `rail` separating activity from metrics, and the arrow-joined `powerline`.
  Existing configured presets
  remain usable and can be kept as the current selection.
- Templates support repeated short fill patterns and multiple fills sharing the available width,
  including centered labels. Fill patterns reject control, combining and double-width characters.
- Expand the built-in preset collection with: compact, bracketed, monitor and
  block status rows, plus Vim- and lualine-inspired layouts; dashed, dotted, double and
  right-aligned dividers; reverse, wave, twin
  and pulse animations. Presets are selectable through `preset:name`.

- `/statusbar` previews and selects built-in layouts; `/divider` selects a layout followed by a
  sweep, with the current custom value available in each picker. Enter saves each choice;
  Escape cancels that picker and cancellation stops preview tasks. Divider samples show idle,
  running and queued states. Document presets, fields, Powerline highlights and formulas;
  test the cascade and cancellation through real multiplexer resize cycles.
- Configure `[ui.statusbar] format` and `[ui.divider] format` / `sweep` with `preset:name`
  or a custom template/formula. Theme files accept named `[highlights]` groups for Powerline
  segments. The divider also renders its idle template; invalid UI settings retain the previous
  layout (or defaults at startup). Preserve active-worker fields and literal queue/status text.
- A shared single-line UI template and sweep-expression engine, with preset expansion,
  conditional and optional spans, terminal-width layout, and Powerline joins. Expressions use
  an allowlisted, bounded AST interpreter; interpolated values stay literal and terminal control
  characters are removed. Regression tests cover rendering and rejected executable input.
- Built-in `monokai` and `github-dark` themes with matching code highlighting. `/theme` now
  previews hints, menu descriptions, selection and status colors, and labels the intended
  terminal background.

### Fixed

- Align the usage guide and terminal illustrations with configurable statusbars, the idle divider
  and fill-relative sweep motion. Add normalized-formula examples and document retained preset names.
- Reserve the trailing terminal row in choice-menu height budgets so expanded preview lists
  keep their title visible after scrolling and resizing.

- Preview `/statusbar` only in the live bottom row, removing the duplicate sample in the menu.
  Keep `minimal` and `brackets` left-aligned alongside `default` and `compact`.

- Remove the stray gap after the leading rule in idle `plain` and `comet` dividers.
- Cancelling a bar preview restores the exact previous layout even if a theme switch removed a
  custom highlight. Preset selection recovers from malformed UI tables without interrupting input;
  idle preview samples no longer show running metrics. Bound template token count and style
  nesting as well as expression complexity, with regression coverage for each reviewed failure.
- Improve named themes' UI text and selection contrast on their intended backgrounds, including
  Solarized menu descriptions that previously fell below the contrast target. Keep decorative
  separators quieter than hints, and darken the default selection band for clearer white text.
  Add contrast regression coverage and update the theme guide and documentation selection colors.
- The published documentation builds again. The changelog's benchmark links were repository-relative
  paths, which MyST reads as cross-references to documents; nothing satisfies them, and the docs
  build treats warnings as errors. They point at the files on GitHub now.

## 0.58.1 - 2026-09-29

### Fixed

- Queued inputs keep their chips. A paste held back with Tab (next turn) or sent as a follow-up
  used to render its full body in the live region's queue rows, flooding the area and burying the
  divider, spark, and preview under the pasted text. The queue rows, the claimed row's echo, and
  recall now fold it into its `[Pasted text #N …]` chip and show the image label again. The model
  still receives the expanded text, and a resumed session still reads the stored plain text.
- The terminal model behind the resize and scrollback tests keeps the column a cursor move leaves
  it in. prompt-toolkit's coordinates are 1-based while the model writes at a 0-based cell index,
  so every absolute move left it one cell to the right; a later frame whose diff skipped its own
  cursor move then wrote the row shifted, dropping a character. The stream header's spark row
  flaked on this (about one run in ten, `* responding` rendered as `* esponding`); the model now
  matches the terminal it stands in for.

## 0.58.0 - 2026-09-29

### Performance

- Start the real editable prompt before session/command assembly and the terminal background
  query. Assembly runs during `starting…`; the same app retains early submissions, draft, cursor
  and history when the runtime attaches. Fix the startup toolbar's white strip and ensure status
  and activity callbacks update after attachment. Configured colors appear after assembly.
  Against `2317c8d`, five alternating samples on Linux aarch64 / CPython 3.14.7 using the installed
  interpreter, `--yolo`, the wizolt repository and isolated HOME/config measured banner-to-prompt
  medians of 232.6 → 45.3 ms with no terminal reply, and 92.4 → 45.5 ms with an immediate reply.
  Process-to-prompt was 268.8 → 85.9 ms and 130.3 → 85.0 ms respectively; the first key's
  prompt-to-echo delay fell from 114.5 → 2.9 ms and 102.4 → 3.1 ms. See the
  [samples, environment and source hashes](https://github.com/hit9/wizolt/blob/master/benchmarks/results/linux-arm64-py314-starting-input.json).
  The frame probe's `--check-input` measures this echo separately. These warm-cache measurements
  do not establish faster full readiness: provider imports still contend for the GIL later during
  `starting…`, and commands submitted during assembly wait for it to finish.
- Overlap interactive CLI/TUI imports with the terminal background query after printing the
  banner. Terminal input remains on the main thread, and the import thread is joined before
  session assembly; provider and Markdown warm-up still starts after the first frame.
  In a private project with `--yolo`, the installed interpreter (Linux aarch64, CPython 3.14.7), isolated
  HOME/config and five alternating samples per revision, banner-to-prompt median fell from
  312.0 to 228.4 ms when the terminal did not answer, and 98.0 to 93.2 ms with an immediate reply,
  against `2ea1d69`. See the [measurement](https://github.com/hit9/wizolt/blob/master/benchmarks/results/linux-arm64-py314-terminal-probe-overlap.json).
  This overlaps existing work rather than removing it; the gain depends on the terminal's reply
  latency and does not measure personal hooks or time until all background work finishes.
  The frame probe now accepts a project cwd, `--yolo`, and an immediate background reply, and
  records banner-to-prompt latency separately.
- Start interactive SDK/Markdown warm-up after the first prompt frame has rendered, so imports
  run during `starting…` without competing with drawing that frame. In the isolated PTY
  benchmark (Linux aarch64, CPython 3.14.7, `NO_COLOR=1`, warm filesystem caches, 5 samples), first-frame median
  fell from 478.5 to 401.5 ms (-16.1%) against `c1ae3aa`; both include the unanswered terminal
  background probe's 200 ms timeout. See the [baseline](https://github.com/hit9/wizolt/blob/master/benchmarks/baselines/linux-arm64-py314-before-deferred-warmup.json)
  and [result](https://github.com/hit9/wizolt/blob/master/benchmarks/results/linux-arm64-py314-deferred-warmup.json).
  Trade-off: imports begin later and can still slow typing during `starting…`; this does not
  establish a faster fully-ready time. The separate probes that join SDK warm-up rose 7.8%
  (Chat) and 4.9% (Anthropic); all replay output hashes match. Non-TTY warm-up still starts
  immediately after the command loop is constructed.
- Move Rich (and, through it, `markdown_it` and Pygments) out of the interactive first-frame
  path: the Markdown renderable and its console now live in `wizolt/ui/markdown.py` and load on
  the first Markdown render instead of at import. `wizolt` reaches its first prompt about 100 ms
  sooner here: exec-to-first-frame measured 613–666 ms on master (`02699d1`) and 519–540 ms with
  this change (3 runs each, pseudo-terminal, warm caches, Linux aarch64 sandbox; the terminal
  background probe pays its full 200 ms timeout in both, and cancels out). The `CommandLoop`
  import chain itself went 292 ms → 183 ms. Trade-off: the first Markdown render (first assistant
  message, or an approval modal) now pays the Rich import once, about 110 ms on the same machine,
  after the prompt is already live; typing and commands do not wait for it. The startup warm-up
  thread also loads `wizolt.ui.markdown` alongside the provider SDKs (`wizolt/__main__.py`), so in
  practice the background import finishes before the first Markdown render and the hitch never
  lands: first-frame timing is unchanged (515–518 ms, 3 runs, same setup).
- Defer the manual-compaction stack out of the interactive import chain: `/compact` now imports
  `Compactor` at its use site, so `wizolt.agent.compaction` loads only when a compaction actually
  runs. Saves about 13 ms of the first-frame path on the machine above; `/compact` behavior is
  unchanged.
- Attach the skill library without scanning it at startup: `bootstrap_features` now wires the
  library to its sources and leaves the index empty (`SkillLibrary.attach`), and the interactive
  runtime runs the first scan off the event loop during the "starting" settle — the same shape as
  MCP, whose manager is attached and discovered in the background. A resumed session still scans
  before `load_session` returns, because its active skills' guards must hold on the first tool
  call. This is a correctness change first (skills no longer read disk before the first frame) and
  saves the scan's cost on the prompt path on machines with large skill trees.
- Add a `frame` benchmark suite (`benchmarks/frame.py`) that measures interactive startup the
  other suites decompose: each sample launches the real entry point under a pseudo-terminal with
  an isolated HOME and records banner and first-prompt-frame times without waiting for the warm-up
  thread. A startup guard test now also keeps `rich` and `markdown_it` off the interactive import
  path. Recorded comparison against master (`02699d1`), measured after all of the above:
  `frame.first_frame` 590.3 → 485.5 ms (-17.8%), `imports.wizolt.cli` 251.5 → 189.7 ms (-24.6%),
  9 samples, Linux aarch64 sandbox; the
  `optimization.startup_*` probes rose because they join the warm-up thread, which now also
  loads Rich — documented in `benchmarks/README.md`, not a time-to-prompt regression.

### Changed

- `Ctrl-J` inserts a newline in the prompt instead of sending, matching the convention of the
  other agent CLIs; `Enter` stays the send. A terminal reports Enter as CR, which is why the key
  had been riding prompt_toolkit's LF-as-Enter fallback and ran the send path. `Esc` then `Enter`
  still inserts a newline, and a `Ctrl-J` straight after an `Esc` that cleared an approval reason
  puts that reason back first, as the chord does. The idle hint reads `Ctrl-J inserts a newline`,
  and the input-line list in `docs/usage.md` names both keys. Trade-off: on a terminal that
  reports Enter as LF, the key it takes for Enter now inserts a newline instead of sending, the
  same choice the other agent CLIs make; prompt_toolkit offers no way to tell the two apart.

### Fixed

- Avoid a race in the scrollback resize test when its driver observes the renderer's temporary
  unset size during reset. Keep the row-position assertion and wait for the full rendered size.

## 0.57.2 - 2026-09-29

### Fixed

- Kill the whole shell process group when cancellation arrives during subprocess startup.
  Previously the shell could start children before its process handle reached the cleanup path,
  leaving children running after cancellation. Add a deterministic startup-race regression with
  a real child process and output larger than a pipe buffer.

## 0.57.1 - 2026-09-29

### Fixed

- Update the compatibility catalog to restore reasoning `off` for GPT-6 Sol and Luna, prevent
  disabled-thinking requests on Claude Opus 5.5, and use between-tools thinking for Sonnet 5.5
  when reasoning is off. The Messages adapter now honors catalog temperature suppression.
- Reuse existing reasoning rules for Grok 4.7 and Gemini 3.6–3.8 Flash, and remove DeepSeek V4
  Pro's obsolete effort exception so GA models can use `low`. Already-covered models and unknown
  aliases keep their existing paths. Add request and SDK serialization regressions.

## 0.57.0 - 2026-09-29

### Added

- Color themes. `/theme` opens a picker that previews each theme as the cursor lands on it, in a
  sample below the list and in the prompt, menus and status bar; Esc restores the previous theme.
  `/theme NAME` switches directly. The pick redraws the output already on screen once, the way a
  resize does, and is saved as `runtime.theme` in the config file with its comments kept (a
  symlinked config is written through). Built in: `gruvbox-dark`, `gruvbox-light`,
  `solarized-dark`, `solarized-light`, `nord`, `dracula` and `one-dark`, each with its Pygments
  code style. `dark` and `light` are unchanged and remain the default.
- Named themes keep grey text readable: a scheme's comment grey is lifted toward its foreground
  until hints reach a 3:1 contrast on the background and the completion menu's descriptions reach
  4.5:1 on the menu surface (a new `menu_muted` role), or the scheme's own foreground where that
  is the ceiling (solarized). Before this, one-dark's menu descriptions were at 1.6:1. `dark` and
  `light` are unchanged.
- Named themes draw exact colors on a terminal that sets `COLORTERM=truecolor` or `24bit`;
  prompt-toolkit never reads it and rounded every hex color to the 256-color palette. `dark` and
  `light` keep the output's own depth, because their fixed colors (diff bands, divider glow) were
  tuned as that rounding draws them: `#003b00` has been showing as `#005f00`.
- `NO_COLOR` now reaches the transcript too, not only the live app, and the selection band turns
  into `reverse` there, since a background alone draws nothing without color. An explicit
  `PROMPT_TOOLKIT_COLOR_DEPTH` is honored the same way.
- `auto` asks the terminal for its background (OSC 11) before falling back to `COLORFGBG`, which
  Ghostty, kitty, WezTerm, Alacritty and tmux do not set, so light terminals were drawn dark. The
  question is asked once, right after the startup banner, and only when stdin and stdout are both
  a terminal and nothing has been typed ahead. A device-attributes request follows it, so a
  terminal that does not answer costs one round trip rather than the 200 ms timeout: under tmux
  3.4 the answer took 0.3 ms, and a pane with no known background returned in 0.4 ms.
- Light/dark pairs: `gruvbox` and `solarized` (and any name with both a `-dark` and a `-light`
  theme file) follow the terminal's background like `auto`. `/theme` lists each pair ahead of its
  two themes and saves the pair, so a later light terminal still gets the light variant.
- A theme file's `[diff]` table recolors the diff bands (`added`, `added_word`, `removed`,
  `removed_word`); red against green is the pair colorblind readers lose, and the docs show a
  blue/orange replacement. Bands it leaves out keep the pinned colors.
- Theme files: `<data_dir>/themes/<name>.toml` starts from a built-in `base`, may name a
  `pygments` style, and overrides roles in `[colors]`. Mistakes are reported at startup and when
  `/theme` opens, and the rest of the file still applies. `--theme` and `runtime.theme` accept any
  theme name; an unknown one is reported and falls back to `auto`.
- Depend on `tomlkit` to edit the config file in place; it is imported only when a theme is saved.

### Changed

- `Theme.fg` tags each fragment with a `class:role.<name>` after its inline color. Transcript
  rendering defines those classes in the active theme, so a recorded row redraws in a new theme's
  colors, and any other style still draws the inline color. Plain transcript rows are kept as
  `RecordedOutput`, the captured bytes plus their fragments: a replay costs the same as before
  until the theme changes, at the price of holding those fragments for the retained transcript.
- Theme setup moved from `__main__` into `CommandLoop.start_session`, where its problems can be
  shown after the banner, and `Config` records the file it was read from (`Config.path`).

- Commit every turn ending through `Agent.finish_turn`: the error and interrupt paths each repeated
  its steps (history, in-flight turn, counter, pending context reset) by hand.
- `Session` owns its in-flight turn through `stage_active_turn` and `clear_active_turn`, and
  `/status` asks `Session.delegating_worker` instead of repeating its predicate.
- Resume attaches its lease through `Session.adopt_ownership`, beside `borrow_ownership`, instead of
  setting the session's lease fields from `agent/lifecycle.py`.
- Split one step's model request out of `Agent._run_turn` into `request_step` (and the image
  fallback's resend into `_send_image_fallback`); the failed request's queued follow-ups are
  committed there, where the request is made, instead of by the turn's error path.
- Remove a Delegate teardown test that passed without the teardown: the engine's error path
  cleared the marker it planted first. The failed-first-checkpoint test covers that teardown.

### Fixed

- Scan skills during `starting…` before dispatching the first queued command or turn. The prompt
  remains editable while scanning; MCP discovery and SDK warm-up do not block dispatch. Initialize
  skills in the non-TTY frontend too, so `/skills`, `/name`, `$name` and an early `/status` see the
  installed library instead of freezing an empty model index/tool block. Cover headless input,
  assembly-time submissions, delayed scans, scan failures and exit during scanning.
  Record the [first-frame/keystroke benchmark against `06cad6c`](https://github.com/hit9/wizolt/blob/master/benchmarks/results/linux-arm64-py314-startup-order.json).
- Keep recognized partial terminal background/device replies buffered across the keyboard Escape
  timeout, so a delayed second chunk is not inserted into the user's draft. Preserve normal Escape
  handling and the existing bounds on partial reply lengths.
- Keep the input area and status bar at the terminal bottom from startup. Appending transcript
  no longer moves and repaints the entire input area. Preserve recent context when opening
  and closing inline selectors. Add a terminal regression for stable input/status rows while
  transcript and preview grow. Trade-off: a short transcript leaves a gap above the bottom input;
  model preview text retains its existing six-row limit.
  Record the [startup benchmark comparison against `d20fef9`](https://github.com/hit9/wizolt/blob/master/benchmarks/results/linux-arm64-py314-anchored-input.json).
- Keep the thinking/responding label and spark visible above a full six-line model preview.
  Remove the activity window's combined eight-row cap, which scrolled those status rows out of
  view along with older text. Retain the bottom-anchored input and the preview body's own limit;
  cover both phases at narrow and wide terminal widths.
- `/theme` saves keep the config file's permissions: the config holds provider keys, and a 0600
  file came back 0644. The rewrite is synced before its rename, so a crash cannot leave half a
  config either.
- A `runtime` that is not a table in the config is reported by `/theme` as not saved, instead of
  raising `TypeError` out of the command and ending the run.
- A theme file named `auto`, or after a light/dark pair (`gruvbox`, or `mine` next to
  `mine-dark` and `mine-light`), is reported and skipped: it was listed twice and could never be
  picked. `auto-dark` and `auto-light` stay two themes rather than forming a pair named `auto`.
- Apply the configured theme when session assembly finishes, before starting the session runtime.
  The earlier editable `starting…` frame uses a transparent default palette while config loads.
- Render transcript rows with one style per theme (`Theme.transcript_style`). 9fca797 merged a
  fresh style for every row, whose empty lookup cache made each emitted line about ten times as
  expensive: one tool-output line rendered 2000 times took 424 µs per row, against 43 µs before
  9fca797 and 46 µs with this fix. Recoloring a synthetic 5,000-entry transcript (500 markdown
  answers, each followed by nine tool lines, replayed at 100 columns) went from 2,710 ms to
  693 ms. Measured on Linux, 8 cores, Python 3.14.7.
- Resolve each transcript style string once per theme. The role class `Theme.fg` adds made
  prompt-toolkit scan every style rule for each fragment of each emitted line: the new
  `emit_500_plain_rows` benchmark read 25.2 ms against 12.4 ms before `/theme`, and 5.7 ms with the
  memo. The replay benchmark gains that probe and `recolor_100_blocks_500_rows`; see the themes
  comparison in [benchmarks/README.md](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#themes-comparison),
  where every replay output hash matches the baseline and no probe regresses beyond its noise.
- A worker send whose first checkpoint failed to save cleared only half of its in-flight turn: the
  stale transcript message stayed, so the worker's next snapshot saved a turn that never ran, and it
  blocked any context reset the worker requested.

## 0.56.1 - 2026-09-28

### Fixed

- Retry the Zellij acceptance harness's pane subscription when it ends before its first snapshot,
  and report the CLI's exit status and stderr when it keeps ending that way. A two-core run
  reproduces the dropped subscription seven times in three suite runs, failing the startup banner
  and selector scenarios without anything wrong in the pane.

- Make the runtime's scrollback-failure shutdown test deterministic: it waits for the writer to have
  attempted the write before requesting shutdown, instead of depending on whether the write pump or
  the shutdown drain got there first.

- Report a shutdown failure, such as the application's exit hook raising, when shutdown arrives
  while session-start hooks are still running. That path returned early and skipped the error, so
  the session exited with status 0; CI caught it on Python 3.13, where the race landed that way.

## 0.56.0 - 2026-09-28

### Added

- Extend shell hooks to existing session, worker, compaction and failure boundaries:
  `SessionStart`, `SessionEnd`, `PermissionRequest`, `PostToolUseFailure`, `PreCompact`,
  `PostCompact`, `SubagentStart`, `SubagentStop` and `StopFailure`. Worker feedback stays in
  the worker; startup context is appended to the next accepted turn. Session hooks remain
  interruptible, and shutdown runs before owned resources close.

- Start a skill yourself with `/name [arguments]`. Its instructions go to the model with that
  message, and the slash menu lists skills after the built-in commands, with their
  `argument-hint`. A built-in command keeps its name if a skill shares it. `user-invocable: false`
  keeps a skill out of the slash menu. Typed while the agent works, `/name` queues like any
  follow-up.
- Skill arguments: `$ARGUMENTS`, `$ARGUMENTS[N]` and `$N` (from 0) are filled in, and a skill
  with no placeholder receives them as a trailing `ARGUMENTS:` line. The model passes them
  through the Skill tool's new `arguments` field.
- `` !`command` `` in a skill runs when the skill loads and is replaced by its output, as in
  Claude Code. When the model loads such a skill, you approve the commands first, with the
  arguments already filled in. Each command is bounded by `runtime.shell_timeout` and 8,000
  characters of output; one that cannot start is reported in its place.
- A repository's own skills that run commands wait until you trust that repository with
  `/skills trust` (`/skills untrust` takes it back). Until then they are listed under
  "Untrusted" in `/skills` and nothing can start them. Skills that only hold instructions, and
  your own user-level skills, need no trust. The decision is stored per user in
  `<data_dir>/trusted-projects.json`, never in the repository.
- Shell hooks, configured under `[hooks]` in the config file in Claude Code's format:
  `PreToolUse` and `PostToolUse` (with a `matcher` on the tool name), `UserPromptSubmit` and
  `Stop`. A hook reads the event as JSON on stdin (`tool_input` is the tool's own arguments) and
  answers by exit code or JSON: exit 2 blocks with stderr as the reason. A pre-tool hook can
  block a call, approve it without the prompt, or require the prompt even under yolo. A
  post-tool hook's feedback is added to the result, a prompt hook can refuse or add context to
  your message, and a stop hook can send the model back to work, at most 5 times a turn, whether
  the turn ends with an answer or with suggested next steps. A hook that fails any other way,
  or cannot start, is shown to you and ignored. Workers also run configured compaction and failure
  hooks and their own subagent events. `/status` counts the active hooks; a malformed hook is a config error at startup.
- Skills can carry `hooks:` and `allowed-tools` in their frontmatter, as in Claude Code. Both
  take effect when the skill first loads, by the model or by `/name`, and last for the rest of
  the session, including after a resume. The model is told what the skill put in force.
  `allowed-tools` rules (`Read`, `Bash(git status)`, `Bash(npm run:*)`, `Read(docs/*)`) skip the
  approval prompt for the calls they cover. Patterned Bash rules never cover commands that chain,
  pipe, substitute or redirect; those still ask. A bare `Bash` rule covers every Bash call. A worker starts with none of the parent's loaded
  skills. A skill with malformed hooks does not load.
- Skills that appear during a session reach the model without restarting. A skill that was
  installed, trusted, or found in a subfolder the agent opened a file in is announced to the
  model once, at the start of the next turn. The skill index and the Skill tool stay unchanged
  until the next compaction, so the prompt cache keeps working. `/skills reload` rescans now and
  says what changed. A subfolder's skills only add to the ones on your working path; they never
  replace them.
- `context: fork` runs a skill in the worker. You confirm it like a Delegate send, and only the
  worker's report comes back, so the skill's instructions, commands and hooks stay out of the
  main conversation. Without a configured worker, the skill loads inline. `agent` and `model`
  are listed as unsupported warnings in `/skills`: wizolt has one worker, configured under
  `[worker]`, and keeps the session's model.

### Changed

- Record the hooks review's paired performance probes against `ce69d84`: on Linux ARM64 /
  CPython 3.14.7 (9 samples), ten no-hook turns measured 22.511 → 22.569 ms (+0.26%), twenty
  no-hook reads 5.580 → 5.668 ms (+1.58%), and draining 8 MiB of command output 9.718 → 4.741 ms.
  That output workload's Python allocation peak fell from 16,808,227 to 371,443 bytes; matching
  user hooks still add their command runtime. See [workloads, trade-offs and reports](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md#hooks-review-comparison).

- `SKILL.md` frontmatter is read as YAML, following the Agent Skills format: folded or multi-line
  descriptions, the `metadata` map and other spec fields now load instead of being cut to their
  first line. A skill whose frontmatter is not valid YAML, is nested pathologically deep, or
  exceeds 64,000 characters is listed under "Not loaded" in `/skills` with the reason; names that break the spec or do not match their folder load with a
  warning. `${CLAUDE_SKILL_DIR}` expands like `{skill_dir}`. Adds the `pyyaml` dependency,
  imported only when a skill is parsed (see `design/DEPENDENCY_REVIEW.md`).
- Skills are found where other agents keep them: `.claude/skills` and `.agents/skills` beside
  `.wizolt/skills`, at every level from the repository top down to the working directory, plus
  `~/.claude/skills` and `~/.agents/skills` at user level. Starting wizolt in a subdirectory
  no longer hides the repository's skills. When names collide, the deeper level wins, then
  `.wizolt` over `.agents` over `.claude`, then project over user. `/skills` shows where each
  skill came from and which same-named skills it hides.
- The skill index the model sees marks each skill `[project]` or `[user]`, shows its
  `argument-hint`, cuts descriptions to 250 characters and stops at about 4K tokens (16,000
  characters), keeping project skills first and saying how many were left out. Skills with
  `disable-model-invocation: true` stay out of it, and the Skill tool refuses them.
- The project's `AGENTS.md` is read from the repository root down to the working directory, as
  [agents.md](https://agents.md) lays it out, instead of only in the working directory. Starting
  wizolt in a subfolder no longer drops the repository's instructions. Each level uses
  `AGENTS.md`, falling back to `CLAUDE.md`, and the files enter the prefix root first, so the
  nearest reads last. `@agents.md:project` cites all of them; a section heading resolves to the
  nearest file that has it, and the menu lists a shadowed section only there. Outside a git
  repository, only the working directory is read, as before.
- Performance: with skills installed, startup pays once for YAML frontmatter, about 9 ms to
  import PyYAML plus about 0.07 ms per skill (82.7 → 97.7 ms to assemble a session over three
  skills). Sessions without skills never import it. The rescan at each turn start costs about
  0.5 ms for 100 skills, since unchanged files are not reparsed; other probes stayed within
  noise. Measured on Linux ARM64 / CPython 3.14.7, `master` (`eaba7c6`) against this work, 9
  samples: see `benchmarks/README.md` and `benchmarks/results/linux-arm64-py314-skills.json`.
  Three benchmark probes cover skill loading, the per-turn rescan and session assembly.
- Internal: `wizolt.skill` is a package split by responsibility (`skillfile`, `discovery`,
  `trust`, `invocation`, `permissions`, `listing`, `library`), and its `__init__` stays empty of
  imports so the model layer does not assemble skill discovery, AGENTS.md and file mentions. Helpers are grouped into owning
  classes rather than module functions. `wizolt/utils` holds standard-library-only helpers, one
  class each: `ShellCommand` and `Workspace` are new; `ImageHeader.read()` returns a named
  `ImageInfo` and owns the supported-format rules; `JsonRepair.first_object` replaces
  `repair_json_object`. No behavior change.

### Fixed

- Align the configuration, safety, worker and context guides with the supported hook events,
  approval rules and compaction refusal behavior; clarify which events accept hook context.
- Substitute skill argument placeholders only once, preserving literal `$0`/`$1` in argument
  values and treating oversized argument indices as missing instead of failing the load.

- Accept the documented `matcher = "*"`; deliver pre-tool context on successful, failed and
  refused calls; and let Stop-hook context send the model back to work. Refused prompts no
  longer advance the round counter. Reject non-finite hook timeouts and unsupported command
  options rather than silently ignoring them. An unsupported input rewrite never auto-approves
  the original call. Add lifecycle, permission, cancellation and failure regression coverage.
- Drain hook and skill-command output with bounded memory, including multibyte text, instead
  of buffering the entire stream before truncating it. Timeout covers process exit even when
  output pipes have already closed; cancellation keeps draining while killing the process group.

- Zellij acceptance fixtures wait for the attached terminal's shell prompt before querying
  sessions, avoiding discovery probes that can unlink a socket while the server starts.
  Explicitly isolate session sockets and retain per-fixture Zellij logs, startup errors and
  client exit codes in CI failure artifacts. Add regression tests for delayed startup, early
  client exit and startup timeout.

## 0.55.2 - 2026-09-27

### Added

- Real Zellij terminal acceptance tests and a dedicated CI job, alongside the tmux suite.
- A benchmark runner that records source revisions, environment details, timing samples and replay
  output hashes, with a versioned Linux ARM64 baseline and comparison reports.
- `design/DEPENDENCY_REVIEW.md`, documenting production dependency costs and replacement or optional-install
  candidates. No production dependencies have been removed.

### Changed

- Group agent execution under `wizolt.agent` and presentation under `wizolt.ui`. Internal Python
  import paths change; command-line behavior and session snapshot formats remain compatible.
- Separate presentation state, background-task ownership and session assembly from command dispatch
  and persistent session state. Transcript replay uses a small output protocol; each model wire
  adapter lives beside its conversion code. Consolidate queue value types and reasoning-history
  helpers into their owning modules.

### Fixed

- Closing a session also cancels and waits for any unfinished worker model request. Closing a
  worker's model leaves the shared MCP connections available until the main session closes.
- Zellij acceptance tests tolerate transient empty pane-query responses and allow more time for
  startup queries on CI runners.
- Correct test import ordering reported by Ruff after the previous release.

## 0.55.1 - 2026-09-27

### Changed

- Startup preloads only the model SDKs needed by the configured providers.
- Returning to a recent terminal width after new output reuses the earlier transcript layout,
  reducing pauses when zooming and unzooming tmux panes during a conversation. Long conversations
  retain this benefit when older output expires or the full transcript exceeds the layout cache.
- Request preparation and session saves avoid repeated token estimation and state hashing.
- Long-session restore processes incremental records with less overhead. File completion's
  Python fallback avoids checking each file's type twice.

### Performance measurements

Retrospective measurements compare `da32208` (before this release's performance changes) with
`v0.55.1` (`77ea690`), separately from the later modularization work. Both revisions were exported
onto the same filesystem and measured sequentially on Linux ARM64 / CPython 3.14.7 with the same
installed dependencies. Values below are **medians of 9 samples, in milliseconds**. In-process
probes collect garbage before each timed sample and keep GC enabled during timing. No model
requests are made. Startup probes initialize a temporary session and warm the SDK stack in a fresh
interpreter; they do not measure time until an interactive prompt becomes usable.

| Workload | Before | 0.55.1 |
| --- | ---: | ---: |
| Snapshot planning: unchanged 1 MB history | 5.723 | 3.064 |
| Snapshot planning: append to 1 MB history | 5.795 | 5.795 |
| Snapshot planning: replace in 1 MB history | 10.569 | 7.646 |
| Request preparation: 1 MB history | 12.618 | 6.620 |
| Restore: merge 10,000 incremental records | 54.625 | 48.192 |
| File completion: normalize 10,000 external results | 24.600 | 23.760 |
| File completion: Python walk of 10,000 files | 31.051 | 6.584 |
| Cold layout: 300 prerendered blocks | 252.700 | 262.629 |
| Append and revisit two widths: 300 blocks | 508.499 | 2.741 |
| Unchanged-width cached layout: 300 blocks | 0.003 | 0.091 |
| Startup probe: Chat provider | 1278.190 | 696.457 |
| Startup probe: Anthropic provider | 1269.053 | 749.908 |
| First full projection: 100 Markdown blocks | 109.468 | 107.072 |
| New-width full projection: 100 Markdown blocks | 105.826 | 107.828 |
| Unchanged-width full projection: 100 Markdown blocks | 0.001 | 0.032 |
| Append and replay: 100 Markdown blocks | 107.077 | 0.686 |
| Append at the 5,000-write retention limit | 1401.906 | 0.933 |
| Revisit a width above the layout character budget | 910.592 | 255.307 |
| Fresh-process import: wizolt.__main__ | 52.431 | 47.963 |
| Fresh-process import: wizolt.cli | 224.129 | 226.987 |
| Fresh-process import: wizolt.model | 74.439 | 77.832 |

All six full-projection replay scenarios produced identical ANSI-output and physical-row-count
hashes. The trade-offs remain visible: unchanged-width cached layout for 300 blocks increased
from 0.003 to 0.091 ms, and cold layout increased from 252.700 to 262.629 ms in this run.
For 100 Markdown blocks at two widths, retained traced allocations increased from 210,904
to 240,606 bytes; peak traced allocations changed from 8,769,191 to 8,581,691 bytes.
These allocation measurements are not total process memory. Timings are local observations, not
cross-machine guarantees or CI performance thresholds.

Raw samples, source hashes and environment details:
[before](https://github.com/hit9/wizolt/blob/master/benchmarks/baselines/linux-arm64-py314-before-0.55.1.json) and
[0.55.1](https://github.com/hit9/wizolt/blob/master/benchmarks/results/linux-arm64-py314-release-0.55.1.json).
[Methodology and reproduction commands](https://github.com/hit9/wizolt/blob/master/benchmarks/README.md).

## 0.55.0 - 2026-09-24

### Changed

- wizolt no longer depends on Pillow, which cuts about 22 MB (a quarter) from an install. Images
  are recognized from their own headers, with the same formats as before (PNG, JPEG, WebP, and
  single-frame GIF) and the same refusals, including files cut short. A file whose header is
  valid but whose image data is damaged now reaches the provider, which refuses it itself. A
  file over 20 MB is refused without being read, so one mentioned in the input costs nothing.
- wizolt no longer depends on json-repair. A malformed compaction summary is read by a small
  built-in parser that accepts the same damage: prose around the object, output cut short,
  missing quotes, single quotes, trailing commas, and Python-style literals. Two objects in one
  reply now keep the first instead of failing the parse.
- wizolt no longer depends on pathspec. In a workspace with no Git and no ripgrep, @-completion
  still honors nested .gitignore files through a small built-in reader that decides each path
  the same way, with three documented differences: `dir/**`, `dir/*`, and `dir/**/` no longer
  mark the directory `dir` itself ignored. `dir/*` keeping the directory undecided means a
  `!dir/keep.txt` that follows now works, as it does in Git; the files the walk returns are the
  same in every other case.

## 0.54.1 - 2026-09-24

### Fixed

- Two wizolt sessions saving MCP OAuth logins at the same moment keep both. The shared token file
  was locked only within one process, so one session's login could be dropped, making that server
  ask to be connected again, or its save could fail and fail the login.

## 0.54.0 - 2026-09-24

### Added

- wizolt asks the model to end the commit messages and pull-request bodies it writes with
  `Generated with [wizolt](https://wizolt.readthedocs.io).`, once, after the body. It is a request
  in the prompt rather than a rewrite of your git commands, so it can be missed. Turn it off for the
  session with `/set runtime.attribution off`, or for good with `[runtime] attribution = false`.

### Changed

- Your instructions are a block of their own ahead of the skills and MCP indexes, each headed by the
  level and the file it came from (`user · ~/.wizolt/AGENTS.md`, `project · ./AGENTS.md`), and the
  system prompt now states plainly that these blocks are the user's standing orders rather than
  context to weigh.
- A finished call no longer spends a row on its `tr.N` key and its `[auto]`/`[approved]` tag: the
  citation rides the last row the call already prints (`└ 41 passed in 2.10s · tr.3`), a delegation
  cites it on the worker's last answer line, and a call that printed nothing leaves no row under the
  row that names it.
- MCP servers are reached through the official `mcp` SDK instead of `fastmcp`, which cuts about 24
  packages from the install (including a second HTTP stack and `keyring`). MCP-over-HTTP now
  verifies TLS against the OS trust store like model requests do. Existing OAuth logins carry over.

### Removed

- `/help` is gone. The command reference lives in the documentation (https://wizolt.readthedocs.io),
  which `/status` now ends with, and the prompt completes every command as you type. The startup
  line points at the prompt (`Type / for commands.`) instead of the removed command.

### Fixed

- After a restart with an expired OAuth access token, an MCP server whose authorization server
  rotates refresh tokens connects with its resources intact. Its tool and resource listings used to
  both refresh with the same token, and the second was rejected: the resources went missing, or the
  server failed with "authentication required".
- Two interactive `/mcp connect` runs for the same OAuth server, say from `/mcp` and a batch
  connect, log in once. The second used to discard the login the first had just completed and start
  its own, failing the first as "authentication required".
- An OAuth MCP server that never answers the optional event stream, as Metabase does, connects and
  lists its tools. Every call after that stream used to wait behind it until the deadline, so
  connecting failed with "MCP call timed out after 10s", even with a valid saved login.
- A failed MCP tool call shows the model everything the tool reported: every text block, or its
  structured details when it sent no text. It used to keep only the first text block, and without
  one said only "returned an error", which hid details like when to retry.
- `/mcp connect` no longer starts a console browser (lynx, w3m) on wizolt's own terminal on a
  machine without a display, and waiting for the browser can no longer hold up the login. Over SSH
  or in a container it shows the sign-in link instead.
- An MCP OAuth login has 5 minutes to finish instead of `shell_timeout` (60 seconds by default),
  so signing in on another machine and bringing the redirect back works. A login that arrived late
  used to be accepted ("Authorization complete") and still fail as a timeout, reported as "No
  authorization URL was provided"; a failed login whose link was shown now says to run
  `/mcp connect` again.

## 0.53.0 - 2026-09-23

### Changed

- The built-in symbol index is gone: no `InspectCode` tool, no `/index` command, no index state in
  `/status` or the status bar, and no `code-symbol-index` dependency. Looking a symbol up is now
  whatever you run yourself — `Bash` with `rg`, or tooling of your own.
- Three tools are gone: `Recall`, `RecallContext`, and `Search`. A shortened tool result now names
  the file holding the whole output instead of a key to page it back with, so the agent reads or
  greps that file; `Bash` with `rg` covers what `Search` did.
- Compaction writes each span it evicts to `history.N.md` beside an append-only `history.md` index,
  in the session's asset directory. The checkpoint names the index, so an evicted span is read back
  with `Read` or `Bash` rather than through a tool. A resumed older session gets its earlier spans
  written, as shortened excerpts, at its next compaction.
- A running worker is marked with less text: the status bar leads with `worker ·` instead of
  `[worker]` and is the one place the word appears; the working divider's label and the markers of
  follow-ups queued for the worker take the worker's color instead, and a follow-up the worker
  reads is echoed plainly between the delegation's start and done rules.
- Quick-hint chips are reachable whatever the input holds: `Tab` cycles them even after you type,
  and `Enter` drops a suggestion into the draft at the cursor instead of replacing it — as its own
  line at the end of the input, into the sentence mid-line. A chip with a `✓` has its text in the
  input, and `Enter` on it takes that text back out.
- Follow-ups typed while a delegation runs now reach the worker: `Enter` queues on the running
  worker — its marker in the worker's color, and persisted with the worker's own snapshot — and
  joins its next model step; anything the worker never answered falls back to
  the parent, while `Tab` keeps holding for the parent's next task.
- Quick-hint chips no longer take `Tab` from a command line, an `@` mention, or an open menu —
  including the argument rows a space just closed.
- A chip reads as picked only while its suggestion stands in the input as its own words: a
  suggestion buried inside a longer word or inside a longer suggestion no longer shows a check
  mark, and picking and unpicking a chip now leaves the draft exactly as it found it.

## 0.52.0 - 2026-09-23

### Added

- Pickers such as `/provider`, `/model`, and `/reason` move half a page with Ctrl-D/Ctrl-U and a
  whole page with PgDn/PgUp, and Tab/Shift-Tab and Ctrl-N/Ctrl-P move like j/k. Ctrl-N/Ctrl-P
  also move in the diff and history viewers.
- Esc closes the command and mention menu at once and puts back what you typed; Esc then Enter
  still inserts a newline.
- Esc responds without the half-second pause it had everywhere, such as leaving a picker or a
  viewer, or clearing a typed reason at an approval prompt; Esc then Enter still adds the newline
  the chord always did, with the reason back.

### Fixed

- Backspace in a `/` command or a mention reopens its menu: `/ps` then Backspace lists `/p`'s
  commands again instead of leaving no menu.
- Pickers keep their key legend on screen: a long list, such as many discovered models in
  `/model`, scrolls, and a preview, such as `/reason`'s explanation or a session's recent
  messages in `/sessions`, takes its rows from the list instead of pushing the legend off the
  bottom.
- Choosing `@mcp:`, `@skill:`, or `@agents.md:` in the `@` menu with the arrows or Ctrl-N/P and
  then pressing Enter now opens that kind's list, instead of closing the menu. Choosing an MCP
  server opens its tools the same way, when the server is connected.
- Pressing Tab past `@file:` in the `@` menu moves on to the next kind instead of opening the file
  picker; Enter on `@file:` still opens it.
- While a turn is running, Ctrl-P and ↑ in an open command or mention menu now move through the
  menu instead of replacing what you typed with the queued follow-up.

### Changed

- While you type a `/` command or an `@`/`$` mention, the menu highlights its first match and
  Enter takes it. A command runs at once: `/st` then Enter runs `/status` instead of sending an
  unknown command. `/set`, which needs an argument, fills in and lists its keys and then its
  values. A mention fills in and the prompt stays open. A mention typed in full, such as
  `$release` or a whole `@mcp:server`, has no highlight, and Enter sends it as typed.
- Pickers mark the selected row with a highlight of one width instead of a `>`, dim the row
  numbers, set section headers in bold, and move the key legend under the list.
- `/status` and `/catalog` are key/value lists in a rounded outline, with no `field | value`
  header.
  `/status` gives yolo, steps, index, agents.md, and update a row each instead of one long
  `runtime` row, and highlights only names and figures.
- The completion menu sits on a background of its own, so its items stand apart from the text
  around them. Its last row names the keys that move through it, as the `@file:` picker already
  did. Its scrollbar no longer draws a light-grey track that ignores the terminal
  theme.

## 0.51.1 - 2026-09-23

### Changed

- Startup now shows a muted `starting…` from launch until background loading finishes, about a
  second. You can type the whole time; the label explains why the first keystrokes may echo
  slowly.

### Fixed

- Input no longer freezes for about half a second at launch when an MCP server has
  `auto_connect` set.

## 0.51.0 - 2026-09-23

### Added

- `@agents.md:` references cite your durable instructions in a message: all applicable files,
  one file (`@agents.md:"global"` / `@agents.md:"project"`), or one Markdown section by its
  heading path (`@agents.md:"global/Contributing/PR body"`). The menu lists each file with its
  visible path and its sections with an excerpt; the cited original text is attached to that
  request, bounded to about 8,000 tokens shared by all references.
- The fixed context prefix now starts with the global `<data_dir>/AGENTS.md` before the project's
  `AGENTS.md`/`CLAUDE.md`, sharing the existing 8,000-token budget; truncation markers name the
  file so a `Read` can recover the rest. `/status` shows both sources.
- `Read` of the exact global `AGENTS.md` path no longer asks for out-of-workspace confirmation;
  `Edit` of it goes through the ordinary write confirmation.

### Changed

- The `@agents.md:` menu now groups headings under each file, indents nested headings, and shows
  the full heading path in filtered results.
- Tool rejections now retain their distinct status when a session is resumed, so a missing-file
  `Read` stays a quiet rejection instead of appearing as a red failure.
- `@agents.md:` completion now reflects files and headings added or edited during the current
  session. `/status` shows the global file state in the existing `agents.md` runtime item.
- The agent sees the exact global `AGENTS.md` path even before the file exists; `Note` is
  described as session-only working state.
- AGENTS.md section references now quote titles so Chinese and punctuation round-trip; the menu
  can find sections beyond its first 50 rows by heading or body text. Oversized reference sets
  report their limit instead of silently omitting later citations, and both instruction files
  retain a share of the fixed-prefix budget. Chinese text is now counted against both budgets.
- A submission whose `@agents.md:` reference is unknown or ambiguous is refused with an explicit
  error instead of being sent unexpanded; duplicate heading paths are reported as ambiguous.
- `Read` on a missing or unreadable file now renders as the quiet dim `rejected` one-liner,
  the same as other usage errors it can self-correct, instead of the red `[failed]` block
  reserved for execution failures.

## 0.50.1 - 2026-09-22

## 0.50.0 - 2026-09-21

### Added

- The status bar shows the worker's context fill, as a `worker ctx N%` group beside the
  session's own, whenever a worker exists and has already run. A worker that was never delegated
  to, or was reset, adds nothing; during a delegation the row already shows the worker's figures
  behind the `[worker]` marker and the extra group is dropped.

### Changed

- Every list that has a cursor now marks it the same way: one blue band with white text, in the
  completion menu, the pickers, the `Ctrl-O` browser, the next-step chips, and the approval
  actions. Selection used to be reverse video, so the band took its color from whatever the row
  was drawn in -- green over a tool name, gray over a `tr.N` key -- and the completion menu had no
  band at all.
- A run of calls that each fit on one line is drawn as a list instead of being parted by a blank
  row each: a resumed session of mostly one-line calls comes back about 10% shorter, with 40%
  fewer blank rows. A call that brings output, a diff, or narration still opens its own block.
- The approval row says which keys decide -- `Enter runs it · Tab to move · Esc refuses` -- and a
  rail row parts the actions from the command they are about, so the decision no longer sits
  glued to the last line of what is being approved.
- The rule that closes a long silent run of tool batches now also has to be far enough from the
  rule above it, the way the narration rule already did, so a handful of packed one-line calls no
  longer ends up sandwiched between two rules a few rows apart.
- The `Bash` tool tells the model that every call already starts in the workspace, so commands
  stop opening with a redundant `cd <workspace> &&` that pushed the part that matters off the
  transcript line.
- An Edit's diff hangs straight off its call line; the `preview` caption above it is gone. Its
  line-number gutter is drawn with the same stroke as the rail beside it, so the two verticals
  line up.
- A diff marks the words a modified line actually changed: when removed lines are followed by
  as many added lines replacing them, each pair puts a heavier red/green band under the differing
  words, so a one-token edit no longer reads as two whole lines of color. A pair that shares
  little is a rewrite and keeps the plain line bands.

### Fixed

- A resumed session replays tool calls the way they looked live: `NextHints`, which prints
  nothing while a turn runs, no longer shows up as `NextHints {}` rows, and an `Ask` shows the
  answer it was given instead of an empty `└ answer` label.
- `Note` and `Ask` call lines read as the prose they are: the argument highlighter no longer
  tints their words and dims every comma and semicolon.
- A removed or added line whose own text starts with `---` or `+++` (a markdown rule, say) is no
  longer mistaken for a diff file header: it keeps its red or green band, and the line numbers
  below it in the hunk stay correct.
- The docs picture of a finished Bash call and the `Ctrl-O` result sheet broke into lines again
  instead of running together into one overflowing row.

## 0.49.6 - 2026-09-18

### Changed

- A change set larger than the post-turn index batch no longer leaves the index stale until you
  run `/index`: the batches keep coming in the background until the index has caught up, and a
  delegation cues that check as it returns instead of waiting for the end of the turn, so the
  status bar stops showing a stale marker over files that were already indexed.
- `/help`, `/config`, and `/catalog` answer while a turn is working, the way `/status` and `/diff`
  already did: reading how the session is set up no longer needs an interrupt. Their mutating
  forms still wait -- `/catalog sync` is refused mid-turn, as `/mcp connect` already was.

### Fixed

- A next-step suggestion longer than the chip row was shortened everywhere, so picking it put the
  shortened text in the input. The row still shortens what it draws; the input gets the whole
  suggestion.

## 0.49.5 - 2026-09-15

### Fixed

- The status bar follows the worker again while a delegation is in flight: it leads with a
  `[worker]` marker and shows the worker's provider/model, effort, and its own `ctx`/`cache`
  instead of the parent's, which describe a session parked inside a tool call. Simplifying the
  bar had reduced it to the parent's values for every phase; the session-wide groups (mcp,
  skills, index, yolo) stay the parent's, and the row returns to the parent's numbers the moment
  the worker answers.

## 0.49.4 - 2026-09-15

### Changed

- The live Bash/Job output preview shows the last 5 lines instead of 6.
- A finished `Bash` result drops its `output` head row and its `stored` label. The output tail
  (three lines per stream, labeled only when both streams ran) hangs directly under the call
  line, and the stored `tr.N` key closes the block -- on the same row as the
  `… +N more lines · Ctrl-O for more` trailer when the bound dropped lines, and alone when
  nothing was dropped. A replayed call, whose call line is drawn afresh, keeps the key on that
  line instead.
- `Ctrl-L` is now swallowed inside modals too. The key binding that disabled it carried a
  `~modal` filter, so while a viewer or selector was open the key fell through to
  prompt_toolkit's default clear-screen and wiped the transcript -- the one place it was
  supposed to never reach.
- The `Ctrl-O` tool-output sheet and its detail viewer now name themselves on their own line
  over a full-width rule, with a blank row between each rule and the text it frames, so the
  sheet reads as a separate page instead of one more block of transcript. The list's verdict,
  key, and tool-name columns are aligned row to row, and the detail viewer's section rules name
  their section (`── output`, `── result`).

## 0.49.3 - 2026-09-14

### Fixed

- Images reach `deepseek-chat` and `deepseek-reasoner` again. Both ids route to the
  multimodal V4.1 Flash, but the catalog still declared them text-only, so every image was
  silently diverted to the vision provider instead of going to the main model. They now take the
  main route like other image-capable models.
- The context budget no longer over-counts images on DeepSeek. DeepSeek downscales every image
  and bills at most 1024 tokens for it whatever its size, while the generic 512px-tile estimate
  put about 11k tokens on a large screenshot and tripped compaction early. Routes without a
  documented cap are estimated as before.

## 0.49.2 - 2026-09-13

### Fixed

- A `Bash` command run in a `workdir` is no longer printed twice. The confirmation block (and the
  block yolo draws before the call) repeated the command one row below the call line that already
  shows it, behind a line-number gutter. A command the call line has to clip keeps its excerpt.

## 0.49.1 - 2026-09-13

### Changed

- Upgraded the `code-symbol-index` dependency from 0.5.4 to 0.6.0. `InspectCode` caller and callee
  answers get more accurate: two methods on one line no longer share a caller, a nested function
  body (a Python `def`, a lambda, a closure) no longer contributes its calls to the enclosing
  function, and passing a function as a value is no longer a call relation. When a declaration and
  a definition share a name, `inspect`, `refs`, `callers` and `callees` prefer the one with a body
  -- a Rust trait method over its bare declaration, a Swift protocol member over its conformance.
  Indexing picks up symbols it used to miss: Python chained and class-body bindings, TypeScript
  interface members and destructuring, Rust trait and extern functions, C/C++ declarator forms
  among them. The next `/index` pays a one-time extraction-rule upgrade that re-reads unchanged
  files and reports how many it upgraded; queries can return more matches than before, and reading
  alone never migrates.

## 0.49.0 - 2026-09-11

### Fixed

- Thinking that a Chat endpoint returns sealed (`encrypted_content`) is kept and replayed. Volcengine
  Ark returns only a readable summary beside a sealed block that holds the reasoning the model
  actually reads back, and wizolt was dropping the block: every tool result arrived with the
  thinking behind it gone, silently, while the thinking tokens were still billed. Doubao Seed
  2.0 Lite and newer are affected. The block follows the same replay contract as the rest of the
  reasoning, so a provider that drops reasoning between turns drops both halves together.
- Models on Volcengine Ark are sent the thinking settings `/reason` shows. Ark's own thinking toggle
  and effort field were never on the request for Doubao models, so every level in the menu produced
  the same call, and `off` left thinking running -- Ark keeps it on by default. Chat now carries
  `thinking` and `reasoning_effort`, Responses `reasoning.effort`, and the Anthropic-compatible
  endpoint `output_config.effort`.
- Reasoning survives a tool loop on Ark's Responses endpoint, which withholds the sealed block
  unless the request asks for it. wizolt now asks.
- Answers on Volcengine Ark are no longer cut off around 4K. Ark caps a request that names no output
  limit there, which truncates an ordinary turn mid-sentence or mid tool-call JSON; wizolt now sends
  the 128K Ark recommends for agent use, or the model's own lower ceiling where it has one (32K on
  Doubao Seed 1.6, 1.8, Character and Code Preview). `provider.max_tokens` still wins when set, and
  an endpoint with no documented limit keeps its own default.

### Changed

- `/reason` on Volcengine Ark offers the depths each model tells apart instead of a fixed four.
  Doubao Seed keeps `low`, `medium`, `high`; the April DeepSeek V4 snapshots and GLM-5.2 offer
  `high` and `max` there, the V4 GA snapshots -- which is what a version-less `deepseek-v4-pro` or
  `deepseek-v4-flash` resolves to -- and GLM-5.3 Flash `low`, `high` and `max`, and an unrecognized
  model the full five Ark accepts. `minimal` is gone from the menu: on Ark it means off, which `off` already says.
- Requests to Ark no longer carry a `prompt_cache_key`. Volcengine documents no such parameter;
  its cache keys on the prefix the request renders, which is unaffected.

## 0.48.2 - 2026-09-10

### Changed

- Upgraded the `code-symbol-index` dependency from 0.5.1 to 0.5.4. Reference and caller queries skip
  unchanged files, so `InspectCode` answers faster on a large project; the next `/index` fills in
  those shortcuts for files it already knows, without reparsing them. The index now records the Git
  commit it was built from, so a commit or a branch switch leaves `/status` reporting
  `stale: Git checkout changed; index may be stale` even when no source file changed, until
  `/index` runs an incremental refresh.

## 0.48.0 - 2026-09-09

### Changed

- The compatibility catalog knows DeepSeek V4.1 Flash. `deepseek-flash` offers the three thinking
  levels it actually serves -- `low`, `high`, `max` -- instead of the four an unknown model on the
  endpoint would get, and the V4 Flash ids are no longer text-only now that they route to a natively
  multimodal model, so an attached image goes to the model itself rather than through `[vision]`.
  `deepseek-v4-pro` keeps its own levels and stays text-only until DeepSeek routes it away.
- The configuration examples in the README and the docs name `deepseek-flash`, the id DeepSeek now
  lists; `deepseek-v4-flash` and `deepseek-v4-flash-vision-exp` still resolve for existing configs.

## 0.47.0 - 2026-09-09

### Changed

- wizolt reaches the prompt about 40 ms sooner: the HTTP client, the image decoder, and the JSON
  repair module now load on first use -- a background version probe, an attached image, a
  malformed model reply -- instead of during startup.
- `Ctrl-L` no longer clears the screen. Wiping the visible rows only looked like a reset: the
  transcript scrolled out of sight while the session, its context and any queued input carried on
  unchanged. The key now does nothing; `Ctrl-U` still clears the input line.

### Removed

- The builtin `wizolt-help` skill is gone, so the agent no longer loads a wizolt manual on its
  own. Project and user skills are unchanged, and `/skills` lists only what you installed.

## 0.46.0 - 2026-09-08

### Added

- Only one wizolt runs a session at a time. Resuming a session another instance is already running
  stops with `Session <uid> is already in use by another Wizolt instance.`, and picking a busy
  session in `/sessions` reports the same line while keeping the current session open. Retention
  skips a session that is still running. Every writer needs this version: an older binary running
  the same session does not honor the lock.
- While the agent works, `Tab` holds the draft for the next task instead of queueing it as a
  follow-up for the current one; each held input starts a turn of its own, in order, waits in the
  queue as `↪ next turn`, and is counted apart from the follow-ups waiting for the next model step.

### Changed

- `Job(wait)` can hold the turn for up to 60 seconds instead of 20.
- `Bash` results and the `Job(list)` table report how long the command or job has been running, so
  a slow command is distinguishable from a hung one.
- Mentions only name what you referenced: `@file` no longer inlines file contents, `@skill` /
  `$name` no longer paste the skill body, and `@server` connects the server without listing its
  tools. The agent reads, loads, or describes what the request needs.

### Fixed

- Failed or cancelled session switches release their reserved session, and failed resume
  initialization no longer leaves a session locked until the process exits.

- Terminal updates keep resize erasure, transcript replay and the live prompt in one synchronized
  frame on supporting terminals, reducing visible intermediate redraws in long sessions.
- Switching back to a recent terminal width reuses the transcript layout until new output arrives,
  speeding up repeated pane zooms in long sessions.

- `Job(list)` and `Job(status)` report a finished job's run time, not the time since it started:
  the clock stops when the process does.
- Resuming a session shows the `resuming session…` status again while the transcript is being
  restored; it was cleared before any frame could paint it.

## 0.45.0 - 2026-09-08

### Added

- `Bash` takes an optional `workdir`, so a command can run in a subdirectory without prefixing
  `cd`. It applies to that call only and remains visible in approvals, recent activity and
  automatically promoted jobs.
- `Job` can write to a running job's stdin, so a REPL, a debugger, or a command that asks a
  question can be answered instead of restarted. Opt in with `stdin` on `Job(start)`; jobs
  without it keep their previous behaviour.
- A `Context` tool reports how much of the window is in use and can start a new one with
  `Context(reset)`, which takes effect when the turn ends. `/context` shows the same usage, and
  `/context reset` starts a new window at once. Either way, Note state, recallable segments, stored
  tool results, background jobs, the workspace, the code index and the transcript survive. The new
  model window starts with Note and recent activity; a saved reset request survives a crash.
  The working divider shows `reset pending` until it takes effect, then a brief `Context reset.`
  notice appears in the transcript, including on resume.

### Changed

- Tool descriptions name the tool to prefer when another one fits better, and no longer repeat
  values that the parameter's own enum already lists.

### Fixed

- `Context(remaining)` keeps small nonzero usage visible and uses a consistent local estimate
  when the provider's token count and budget are incomplete.

- Writing to a job with full stdin returns promptly without sending a partial answer. Completed
  jobs release their stdin handles, and write approvals and Ctrl-O show the exact input.

## 0.44.0 - 2026-09-08

### Added

- Compaction checkpoints and `Note(view)` include bounded recent file modifications, command
  exit results, and tool failures to help resume work without relying entirely on manual notes.

### Fixed

- Recent activity preserves numeric filenames such as `view.12.py` instead of replacing their
  numbers with placeholders.

## 0.43.3 - 2026-09-07

### Fixed

- Output in a fresh terminal or tmux window fills the available screen before scrolling away,
  keeping recent transcript visible as the input area moves down.
- Ctrl-C during `/compact` cancels the summary request and restores the prompt after cleanup,
  instead of remaining on `cancelling` while the request continues.

## 0.43.2 - 2026-09-07

### Fixed

- Long inline selectors such as `/provider` scroll within the pane, keeping recent output
  visible after closing instead of pushing it all into scrollback.
- The startup banner is retained when terminal width changes rebuild the transcript.
- Completed messages and tool output lay out again at the new pane width. Recorded tool output
  keeps its original content, and replay accounts for wide characters and tabs when positioning
  the input area.

## 0.43.1 - 2026-09-07

### Fixed

- Transcript diff colors again match the live `/diff` viewer and the terminal's selected color depth.

## 0.43.0 - 2026-09-07

### Fixed

- Repeated terminal resizes keep completed output separate from the live prompt and selectors.
  Changing width rebuilds recent output and clears pre-existing shell scrollback.
- Output accepted immediately before exit now drains in order even if its next repaint never runs.
- Completed turn, phase and worker dividers resize to the pane width instead of wrapping onto
  multiple rows; completion times stay unchanged.

## 0.42.0 - 2026-09-06

### Changed

- The status bar's `mcp` group now shows a spinner frame in front of the count while MCP discovery
  is still in flight, so a session with servers configured reads as "connecting" rather than a
  bare `mcp 0`; the count still rises server by server and settles to a plain number when
  discovery finishes.
- An `Edit` call that mixes a source view with exact `old` text is now told which edit carries
  both, and whether dropping either half would work: the same edits are checked against the
  current file, an ambiguous `old` comes back with the view of where it occurs, and a call that
  mixes both kinds of edit is told to split it in two.

## 0.41.0 - 2026-09-06

### Added

- Pasting a block of text longer than 25 lines or 3000 characters folds it into a
  `[Pasted text #n]` chip on the input line instead of filling the buffer with it. The full text
  still goes to the model and to the external editor verbatim; Ctrl-R history recalls the chip,
  and deleting the chip drops the whole paste.

## 0.40.0 - 2026-09-05

### Added

- A leading `/` in the input now opens the command list as you type it (no Tab needed) and
  narrows as more characters arrive, matching how `@`/`$` mentions complete; Tab still
  browses the menu.
- The compatibility catalog (now version 2026090501) documents GPT-6 Astra: `api=auto` on
  `api.openai.com` routes the `gpt-5*` and `gpt-6*` families to the Responses API, GPT-6's
  reasoning is always on across `low`-`max` (no `none`/`minimal`; `reasoning = off` sends
  `low`), and temperature is suppressed for both families. Explicit `api`/endpoint settings
  still win.
- `Edit` can now patch a file straight from exact text seen anywhere -- `Bash` output included --
  by giving `old` (the exact original text) and `content` instead of `source=view.N` and line
  numbers, which saves the `Read` that used to sit between finding a line and changing it. The
  text must appear exactly once in the file; a target that is missing, repeated, or overlaps
  another target in the same call refuses the whole call and writes nothing, and a repeated one
  comes back with bounded context around its occurrences. Source views still work unchanged, are
  still preferred when one is in hand, and one path cannot use both kinds of evidence in the same
  batch.

### Fixed

- The final resume command now appears as a green saved-session notice with one blank row above it.
- Slash-command completion now narrows within the same input event, so rapidly typing `/p` and
  pressing Tab no longer closes, reopens, or resets the menu.
- The early startup banner now leaves one blank row before the first user message instead of
  running the two lines together.
- Force exit now keeps its one-second emergency deadline armed until graceful shutdown actually
  finishes, so a stuck cleanup cannot disable the escape hatch that is meant to end it.
- Terminal output, piped input, and Bash process cleanup now finish even when a rare terminal write
  or event-loop reader setup fails; errors are still reported after owned tasks and processes have
  been released.
- Agent guidance now prioritizes the shortest safe tool path: act on the first ready batch, wait
  only for true data dependencies, and keep durable notes for non-trivial work. Bash accepts full
  shell programs, while Edit and Ask schemas call out fields models commonly omitted.
- Edit matching and batch planning no longer block the event loop on large files.
- The status bar now keeps one static, semantically colored layout while work is running:
  `[yolo] model · level | mcp N · skills N | ctx N% · cache N% | index*`. Its facts still
  refresh, but it no longer sweeps, swaps to worker or compaction details, or starts a dedicated
  repaint thread in the simple frontend.
- The working divider now leaves a blank row above queued follow-up inputs, so the queue reads
  as its own region below the boundary instead of a list glued to the divider's label.
- The `Ask` modal opens with a blank row above the question, matching every other selector, so
  the question no longer butts straight against the activity region above it.
- A very short pane no longer makes the `Ask` modal render nearly every option: when the title,
  footer, and gaps leave no room for the rows, the rows are dropped instead of the list being
  sliced from the end. A search with no matches still shows its query and follows the same height
  limit.
- Phase rules and `/status`-style compact command output keep one blank row at each boundary, so
  the transcript's seams and a command's table no longer butt straight against what follows them.
- The agent prompt now asks for a blank line between Markdown blocks (paragraphs, lists,
  headings, code fences), avoiding dense stacking and over-sectioning.
- `Edit` tolerates a provider omitting `op` only when `source`, `start`, `end`, and explicit
  replacement content make `replace` unambiguous; incomplete create/delete shapes remain errors.
- A rejected multi-range `Edit` now returns one fresh editable view covering every requested range,
  with a direct-retry hint, so recovery does not require reading the same lines again.
- `Note` ignores a redundant `fields` projection on an otherwise explicit update instead of
  rejecting the working-state change.
- Browsing the `@` kind menu no longer launches the file picker the moment `@file:` is
  highlighted: arrow/Tab can move through `@file:`/`@mcp:`/`@skill:` freely, and the picker
  opens only on an explicit Enter on `@file:` (or once a path is typed after it). `@mcp:` and
  `@skill:` behave as before.
- Completion rows now begin under the command, argument, or mention they replace instead of
  appearing one or more columns to its right.
- The working divider now runs its rule edge to edge in the same solid `─` the turn-end and
  phase rules use, instead of a short run of `-` capped at 52 columns: a wide terminal no longer
  leaves most of the row blank. Its highlight passes behind the status label instead of jumping
  across it, without making wider panes costlier to animate.
- The working divider's light now sweeps both ways on a smooth curve: each pass enters gently,
  accelerates toward its destination edge, and reverses only while fully outside the visible rule.
- `Ask` now keeps choices and the selected preview in one bounded column. Long questions,
  choices, and key hints wrap by terminal-cell width, so wide panes and Chinese text no longer
  make a selected row collide with its preview or stretch across the whole screen. Its preview
  gets breathing room while retaining rich Markdown explanations and visual examples.
- Ctrl-C in an `Ask` choice modal now cancels and settles the active turn instead of letting a
  `KeyboardInterrupt` escape the asyncio runtime and crash the CLI.

### Added

- `ToolScript` scripts can hand a batch of independent calls over at once with
  `call_many([(name, args), ...])`, which returns one value per entry in the order given and runs
  read-only, auto-approved entries concurrently (up to `max_parallel_tools`). It follows the same
  rule the tool runner uses for a batch from the model: only consecutive parallel-safe calls
  overlap, so a write or a confirmation never runs beside a concurrent read, and every result and
  its log line lands in the order the script listed them. A failed entry comes back as the error
  object instead of ending the script — a loop of `call()` needs a try/except per item for that —
  while a refusal still ends it. Scripts should not start threads of their own: the execution time
  budget is measured on the script's own thread and the runner's bookkeeping is not thread-safe.

### Changed

- Light and dark modes now use the same semantic color roles while preserving existing selector,
  input-hint, thinking, divider, and diff colors.
- Markdown answers use consistent block spacing, left-aligned headings, compact lists, unfilled
  code blocks, simpler tables, and restrained inline styling.
- The system prompt now asks for concise, lightly formatted terminal output.
- Each live or restored user turn opens with one quiet separator; additional separators appear
  only at meaningful phase or long silent-tool boundaries.
- A restored transcript is spaced like the live turn it replays. Replayed tool calls went
  straight to the printer while live ones were parted from what came before, so a resumed
  session ran its narration and every call together in one dense block, and the next user
  message arrived under a doubled blank row.
- Blank rows between transcript blocks are decided in one place, so a block can no longer arrive
  glued to the one above it or open a second gap where a rule already left one.
- Starting wizolt loads less code before dispatch, and its banner appears before session/UI imports
  and terminal cursor probing. Cheap exits (`wizolt --version`, `--help`, `--init-config`) answer
  before the interactive CLI is loaded.
- **Breaking.** Async Python APIs now use the natural operation name (`Agent.run`,
  `ToolRunner.run`, `ModelClient.request`, and `TuiApp.run`); retained synchronous entry points use
  an explicit `_sync` suffix. Internal async APIs follow the same convention.
- The prompt stays live and responsive for the whole turn. The TUI, the running turn, model
  requests, MCP, compaction, and vision now share one event loop instead of the TUI having a thread
  of its own, so input, redraws, the status line, and the queue keep working while a request, an
  automatic compaction, a slow MCP server, or a long `Bash` call is in flight. `/compact` and
  queued slash commands run on that loop too, and no longer block the terminal while they reach the
  provider.
- Ctrl-C reports `cancelled` only once the turn has actually let go. The status stays on
  `cancelling` while a tool that cannot be interrupted finishes unwinding — a `Bash` process being
  reaped, an MCP client closing, a `ToolScript` worker returning — so a cancelled turn is never
  still writing files or talking to a server behind the next prompt. `/resend` and automatic model
  retries stay separate from cancelling the turn.
- Answers promoted into scrollback and the tool output that follows them are ordered by an awaited
  queue, so a promoted response can no longer land under the batch it introduced.
- `/model` and `/worker model` now discover remote models through the async provider client, so a
  slow model-list endpoint no longer freezes input or redraws.
- `Search` now runs ripgrep as an asyncio subprocess and kills and reaps it directly on
  cancellation. Its Python filesystem fallback remains off-loop and is awaited to quiescence.
- `@file` completion, the fzf picker, and the external editor (Ctrl-X Ctrl-E / Ctrl-G) no longer
  hold the prompt. Escape closes the picker while a large worktree is still being scanned, the
  completion menu always shows the query you are typing now rather than an earlier one, and
  quitting the session ends the editor or picker instead of leaving it attached to the terminal.
- `/index` and `/catalog sync` keep the prompt and status line live while they run, and Ctrl-O can
  no longer stack a second output browser behind the one already open.
- The startup version check, the provider-catalog refresh, and the saved-session retention sweep
  are owned by the session that starts them: they no longer print or change state after you exit,
  and retention finishes the deletion pass it started rather than stopping half-way.
- Exiting closes what the session opened, in order, before the process ends: the active turn is
  cancelled and awaited, background work is drained, and the model client and MCP are closed. A
  Ctrl-D during a model request or during MCP discovery now exits cleanly instead of leaving
  interpreter warnings behind.
- MCP no longer runs on an event loop thread of its own. Discovery, connect/disconnect, tool and
  resource calls, and the `/mcp` manager all run on the session's loop, so a cancelled or timed-out
  MCP call closes its client before it returns, and one unreachable server no longer interferes
  with discovering the healthy ones.
- **Breaking.** `Read`, `Search`, and `InspectCode` now return numbered source views (`view.N`)
  instead of `line:hash` anchors, and `Edit` targets an existing file by naming a source view plus
  ordinary one-based line numbers. The whole selected range is validated against the file before
  anything is written, not just its first and last line; an unchanged target that merely moved is
  relocated within 50 lines and the move is reported. A failed edit returns a fresh bounded view of
  the current file, and a successful one returns the changed region as a new view. A source view
  expires once it leaves the conversation, and an edit naming an expired one comes back with the
  lines it asked for as they are now, under a new id, so the retry needs no separate read. Output
  from `Bash` is never a source view: code found with `rg` must be read through `Read`, `Search`,
  or `InspectCode` before it can be edited.
- **Breaking.** `Edit` drops the `replace_all` and `replace_unique` operations; a repeated change is
  made with `Search` plus range edits.
- **Breaking.** `Edit` drops `insert_before` and `insert_after`. An insertion is a `replace` over
  a single line whose content is that line's final text, so the content of every operation is the
  complete final text of a stated range and there is no boundary line the call preserves
  implicitly. This removes the accidental-duplicate class that the previous adjacent-duplicate
  warning existed to report, and that warning is removed with it. Writing into an existing empty
  file is now `create`.
- **Breaking.** The session snapshot format is now version 3. Sessions written by earlier releases
  are refused with the existing unsupported-format error rather than resumed, because their stored
  messages teach the removed anchor syntax.
- `Edit` warns when a replacement's first or last line is identical to the preserved line just
  outside the range, and the file had no such adjacent pair before the call: that is what a
  neighbouring line copied into content as context looks like. The edit still applies; the
  advisory names the duplicated pair and its new line numbers. Repeats inside a range and pairs
  that already existed are never reported.

### Fixed

- Ctrl-C in the `/mcp` manager now cancels an in-progress connection immediately instead of
  waiting for the server's full timeout.
- Cancelling a non-TTY run no longer leaves an injected blocking input callback holding
  `asyncio.run()` open, and inputs submitted around a turn boundary retain their original order.
- A saved-session preview that becomes unreadable is reported inside the picker instead of
  surfacing as an unhandled task exception.
- `Read` and `Recall` accept line-range endpoints that a provider serialized as decimal strings,
  while malformed, signed, boolean, and fractional endpoints remain rejected.
- Interactive selectors and read-only viewers no longer block the runtime event loop while waiting
  for a key. This fixes hangs in `/provider`, `/model`, `/worker`, `/sessions`, `/diff`, compaction
  history, and the approval `v`/`c` side trips.
- `wizolt update` (including `/upgrade`) under uv tool and pipx installs previously misread the
  install source because the venv's `bin/python` is a symlink, ran
  `python -m pip install --upgrade wizolt`, and failed with `No module named pip`; the upgrade
  command and the startup update prompt now detect uv tool and pipx installs correctly.
- A drifted single-line `Edit` target that repeats within the relocation window is now
  disambiguated by the lines the source view showed around it, instead of being refused as
  ambiguous. The comparison stays exact, and the surrounding lines only ever narrow a set of
  candidates that already matched, so a target whose own text changed is still never guessed at.
- An `Edit` target whose text still matches at the line number its view named is no longer applied
  there on that basis alone. When the file has drifted and the target's text repeats, the line
  sitting at that number can be a different occurrence than the one the model was shown, which
  would edit the wrong place silently. The view's surrounding lines now have to agree as well, and
  when they do not the position is re-derived by relocation, which resolves it or refuses. A target
  that is unique nearby is unaffected, as is one whose position a batch is already tracking through
  its own earlier edits.
- Repeated tmux zoom/unzoom no longer walks the prompt up the pane. prompt-toolkit handled a
  resize by erasing from the row it remembered and trusting the next cursor position report;
  after a multiplexer reflow that report carries the drifted row, so every cycle inflated the
  application's height until the prompt reached the top and stale copies piled into scrollback.
  A resize now erases from the terminal's actual cursor and re-anchors the prompt at the pane
  bottom first, so the reported position describes the app: the prompt stays put and only one
  copy of it is ever visible. Transcript already scrolled off by the reflow itself stays
  reachable in scrollback.
- Picking or setting a worker provider now shows "Loading models..." while remote model
  discovery runs, like /model does, so the cascade's pause before the model selector does not
  read as a hang.

## 0.37.1 - 2026-08-29

### Fixed

- Avoid a rare crash when the terminal UI exits while background work requests a redraw.

## 0.37.0 - 2026-08-29

### Changed

- Rename the project, PyPI distribution, Python package, console command, data directory, and
  documentation from `minacode` to `wizolt`. Existing `~/.minacode` and `~/.nanocode`
  configuration and session data remain readable in place when `~/.wizolt` does not exist.

## 0.36.0 - 2026-08-29

### Added

- `Ctrl-O` lists `Job` calls and opens the associated background process log while that job is
  available in the current session. The stored tool result remains available after a resume or
  after the log is removed.
- `/catalog` completes its `status` and `sync` subcommands, and its status table points to the
  manual sync command.

### Changed

- Read-only viewers leave a blank row around section rules so headers, content, and returned
  results remain visually distinct.

## 0.35.0 - 2026-08-29

### Added

- A provider entry can set `reasoning_history = "all"`, `"current_turn"`, or `"tool_calls"` when
  an unknown gateway needs a replay policy different from the catalog. The default `auto` follows
  the selected catalog; request-body extensions no longer change history behavior implicitly. The
  selected policy governs both the request and its context estimate on Chat, Responses, and
  Anthropic.

- A provider entry can state what a model accepts, for when the built-in guess is wrong:
  `[provider.X.models]` maps a model name or glob to an ordered `reasoning` list, weakest first.
  Effort support belongs to the model rather than the endpoint, so this is where it is declared;
  the levels become what `/reason` offers for matching models and follow the entry into worker and
  compaction requests. A declared level may be one minacode has never heard of — `["low", "high",
  "ultra"]` puts `ultra` in the picker and sends it as written. Worker and compaction overrides
  validate against their effective model's declaration, saved sessions restore custom levels, and
  a declaration cannot add `off` to a model the catalog documents as always reasoning.

- `omit_body = ["reasoning_effort"]` leaves named fields out of the request. `extra_body` could
  only add and merge, so an endpoint that answers 400 for a field minacode sends had no
  configuration answer at all. A name is dropped wherever it sits in the built request, on all
  three wires, as the last step before sending; the fields that carry the request itself (`model`,
  `messages`, `input`) and the local response-parser selector (`stream`) are refused. `/config`
  lists what is omitted.

- A provider entry can send extra HTTP headers with `headers = { x-cmd-zdr = "1" }`. `extra_body`
  reaches the request body only, so a provider feature documented as a header had no expression at
  all — Command Code's zero-retention routing, a gateway's tenant or routing key. The entry's
  headers are merged over minacode's own on both the OpenAI-compatible and Anthropic wires, follow
  the entry into worker and compaction requests and model discovery, and are listed by `/config`.
  A header change also separates opaque reasoning issued under a different tenant or routing key.
  Values are ASCII strings or plain integers; `key` still supplies authentication.

- Provider and model compatibility knowledge now ships as one complete, versioned JSON catalog.
  At startup minacode validates the bundled and previously synced copies and uses the whole copy
  with the higher numeric version; it never merges partial records. GitHub is checked at most once
  every 72 hours, while `/catalog sync` checks immediately. `/catalog` reports the active version,
  publication date, maintenance scope, source, bundled/cached versions, and the latest sync result.

### Changed

- The explanation under `/reason` uses a readable informational color instead of the disabled-row
  gray, while keeping the selected effort visually dominant.

- Kimi K3 and K2.7 Code are no longer routed as text-only on either product: the open-platform
  IDs (`kimi-k3`, `kimi-k2.7-code`) and Kimi Code IDs (`k3`, `kimi-for-coding`, including their
  suffixed variants) all document image input. Attachments now stay on the selected model instead
  of being diverted to the image fallback. Kimi K2 remains text-only.

- A well-known model now behaves the same wherever it is served. How a model takes reasoning — the
  thinking format, the replay rule, the effort scale — is a fact about the model, so it is matched
  on the model name and applies on every endpoint, including one minacode has never seen. Until
  now that knowledge was reachable only through a recognized host, so `deepseek-v4-flash` on a
  gateway or a self-hosted proxy was treated as an unknown model and sent generic requests.
  Catalog-declared `vendor/model` IDs now use the model suffix for these rules too, including an
  endpoint's model-based `api = "auto"` routing.
  Endpoint facts (wire, caching, strict schemas, provider-side tools) still come from the host, and
  a gateway that re-encodes reasoning into its own format — OpenRouter — keeps its own spelling.

- `/reason` now offers the levels the active model documents, and sends the one you pick. It used
  to offer all seven and quietly rewrite the request when the model had no such level — picking
  `max` on a DeepSeek model sent `high`, with nothing saying so. DeepSeek models now offer
  `off, low, high, max`; a model minacode has no evidence about keeps the full scale. Switching
  model or provider can leave an effort the new model has no level for: it moves to the nearest
  one and says so once (`Reasoning medium is not offered by deepseek-v4-flash, using high`).
  `/config` lists the levels as `provider.supported_reasoning`.

- `/reason` explains a shortened list where it shows it: under the levels, one line saying why the
  model offers only those, and the vendor page it was read from. Nothing appears when the full
  scale is on offer, since there is nothing to account for. A `[provider.X.models]` declaration
  says so instead of citing a page.

- Grok and Gemini now resolve like every other known family, on any endpoint that serves them:
  `grok-4.6` offers low/medium/high/xhigh and `grok-4.5` low/medium/high (an `xhigh` request is
  served as `high` there, so it is not a level); Gemini's OpenAI-compatible layer takes
  minimal/low/medium/high and never `xhigh`, with `minimal` left out where it maps to the same
  thinking level as `low` (3.1 Pro, and 2.5, where both are a 1,024-token budget).

- `off` is no longer offered for a model that documents it always reasons — Grok, Kimi K3, and
  GLM-5.3. Gemini 2.5 keeps it, since it documents `none`. GLM-5.3 also stops being treated as an
  ordinary GLM-5: it was matching the family rule and being sent a disable it does not honour. It
  offers low/high/max.

- Models served through Volcengine Ark offer `minimal`, `low`, `medium` and `high` — the scale the
  endpoint gives everything it hosts, in place of each model's own. A DeepSeek V4 model there was
  being offered its vendor's `max`, which Ark does not take.

- DeepSeek V4 Pro offers `high` and `max`: it serves a `low` request as `high`, so `low` was a
  third menu entry that behaved like the second. Flash keeps all three.

- DeepSeek and GLM models served through Alibaba's endpoint offer `high` and `max` only, which is
  what that endpoint distinguishes: it serves `low` and `medium` as `high`. Their own scales still
  apply everywhere else, GLM-5.3 keeping low/high/max there too.

- DeepSeek's effort levels are `low`, `high` and `max`. `medium` and `xhigh` are accepted for
  backward compatibility and both resolve to `high` server-side, so they were two menu entries
  that did the same thing as a third.

- minacode now requires `openai >= 3.0.0` and `anthropic >= 1.0.0`. Both SDKs moved their HTTP
  client to httpx2, which no longer installs `certifi` and verifies TLS against the operating
  system's trust store instead. Nothing changes on a normal desktop install, but a minimal
  container without system CA certificates, or a corporate proxy presenting its own certificate,
  can now fail to connect where it previously succeeded — install the system CA bundle, or point
  `SSL_CERT_FILE` or `SSL_CERT_DIR` at the bundle to use. The floors are pinned rather than left
  to the resolver so every install lands on the httpx2 pair that minacode is tested against.

### Fixed

- Restoring a session through the default library path validates provider settings against the
  active bundled-or-cached catalog, so a newer cached dialect or effort is not rejected using the
  older bundled vocabulary before that same cached catalog becomes active.

- Synced catalogs now distinguish image-capable (`auto`) models from text-only models and apply
  provider-local image rules with the same precedence as every other compatibility setting.

- `/catalog sync` reports a same-version content conflict as such and prints network failures with
  one error prefix. If a newly activated catalog no longer contains an explicitly configured
  reasoning dialect, the next request reports a configuration error instead of a raw `KeyError`.

- Responses requests keep configured `extra_body` extensions when a catalog recipe also writes
  under `extra_body`; catalog-managed fields still take precedence on direct conflicts.

- A connection dropped mid-stream is retried again. The provider SDKs re-raise transport failures
  from their streaming reads unwrapped, and their move to httpx2 put those errors in a hierarchy
  that shares no base class with the httpx one the retry policy matched, so a dropped connection
  stopped counting as transient and surfaced on the first attempt. Both httpx generations are now
  matched, since the MCP client transports still raise the original ones.

## 0.34.2 - 2026-08-26

### Fixed

- An MCP call that times out no longer prints an asyncio `Task exception was never retrieved`
  traceback over the session. The abandoned call's client can raise its own error while tearing
  the connection down (an HTTP read timeout on the dropped request); that late failure is now
  swallowed, since the caller already has its timeout error.

## 0.34.1 - 2026-08-26

### Changed

- The transcript now parts where the agent actually speaks: an interim reply opens with a
  full-width rule, the same line the turn's `done in` rule draws but without the label, and the
  rule lands above the text so it announces the new phase rather than closing the old one. The
  user's message opens its turn the same way, and a resumed session replays all of them. Two
  rules closer than about six rendered rows are collapsed to one, and a stretch of about four
  tool batches with nothing said gets a rule of its own.
- A call whose arguments span many lines (e.g. a heredoc script) now shows only its first
  three lines on the call row, followed by `… +N more lines`; the full text is still in the
  viewer.

## 0.34.0 - 2026-08-24

## 0.33.0 - 2026-08-24

### Changed

- `--help` and `/help` now point to the full documentation at https://minacode.readthedocs.io.

## 0.32.0 - 2026-08-24

### Added

- The worker session (Delegate) now has `ViewImage` and `ToolScript`: it can inspect any local
  image path, not just user attachments, and batch repetitive same-shape tool calls.
- A session's tool whitelist is now enforced at execution time, not only in the schema
  projection: a hallucinated or scripted call to an excluded tool is rejected with "not
  available in this session" instead of running.

### Changed

- Enter with a Tab-highlighted completion row now commits that row into the input instead of
  sending the message; a second Enter sends.
- A streamed response that ends without a terminal event no longer fails the turn: it is a
  transient provider-side drop, retried automatically like a dropped connection.

## 0.31.1 - 2026-08-23

### Changed

- The live spark now shows one star per breath and swaps at the crest, so both the fine
  four-point star and the heavy six-point one appear at full brightness: the opening breath
  is the four-point star, the next the six-point one, then back.

## 0.31.0 - 2026-08-23

### Added

- A `[vision]` provider entry gives image input a fallback: when the active model rejects an
  attached image or is known to be text-only, `[vision]` produces one plain-text observation that
  replaces the raw image in the conversation. Each routing prints a compact image log with the
  input name or count and a `described by <provider>` child matching `ViewImage`.
- A blocking `Job` wait now streams the job's output into the same live preview as Bash, and the
  status line shows the seconds left in the wait (e.g. `· 12s left`).

### Changed

- **Breaking:** `Edit` now uses `content` as the single field for text written by every operation,
  including `replace_all` and `replace_unique`; their former `new` field is rejected. Exact-text
  replacements must include `content`, with an explicit empty string meaning deletion, so an
  omitted replacement can no longer silently delete the match.
- Worker replies printed between tool calls now render as markdown, like the worker's final
  report. Tool lines stay as the log tree.
- The live stream preview now marks inline markdown in the streaming text: `**bold**`,
  `` `code` ``, and `*italic*` render with weight and underline once their closing marker
  arrives. The marks stay in the preview's own gray tones, so the region keeps its all-gray
  look; block constructs and unclosed markers stay literal, so a stream mid-token never
  flickers.
- The Ctrl-O browser marks each Bash row with its exit verdict in the first column: a green ✓
  for exit 0, a red ✗ for any other exit, and a blank cell for entries with no exit code (a
  script, an order). The list is mostly bash, so the failures become scannable by color, and it
  now lists every stored result (up to the session's 400) instead of the latest fifty.
- A divider label wider than the default rule (e.g. the worker's `[worker]` label with status,
  elapsed time, rate, and a queued line) widens the rule so both sides keep at least twelve dashes and the label
  stays whole, instead of squeezing the comet's track to two or three dashes; on a narrow
  terminal the trail shrinks and the comet slows down so it never reads as frantic.
- Quick-hint chips are picked with `Enter` instead of `Space`: the pick returns focus to the
  prompt, so one `Tab` advances to the next chip, `Enter` again combines it, and a final
  `Enter` sends. Refocus a picked chip and press `Enter` to unpick it; `Space` is plain again.
- **Breaking:** Quick hints are now always available in the TUI. The `/hints` command and
  `[runtime] quick_hints` setting have been removed; existing config values are ignored and
  `/hints` is now an unknown command.
- **Breaking:** Image routing is main-first with a bounded `[vision]` fallback. A raw image is
  always tried on the active model first unless minacode knows the route is text-only; when that
  request fails with HTTP 400, the image is described once through `[vision]` and the turn retries
  without raw image blocks. Text-only knowledge comes from a static catalog of documented
  text-only model families (DeepSeek chat/reasoner, GLM 5 and 4.x, Kimi K3, Moonshot v1, gpt-oss,
  and a few others) or is learned for the session from that first 400; learned evidence is never
  saved, so a resumed session starts unknown again while the text observation itself stays in
  history. The removed `provider.image_input` setting is ignored in old configs; `off` no longer
  disables submission and `auto` no longer manages vision routing.
- Each `Job(action="wait")` call now waits at most 20 seconds, including the default wait; a
  still-running job remains available for a later status check or another wait.
- Quick-hint chips flow left to right, up to three per line, and wrap to new lines only
  between chips when the terminal is too narrow, so every suggestion stays visible instead of
  being clipped off the side.
- Documentation is English-only now: the Simplified Chinese pages, their gettext catalogs and
  `sphinx-intl` tooling, the language switcher, and the Chinese README have been removed. The
  README screenshots now use absolute GitHub URLs so they render on PyPI instead of breaking.

### Fixed

- Attached images now include their stable session-owned paths in model context, so a model that
  silently ignores image input can call `ViewImage` directly instead of searching the filesystem.
- A rejected image no longer makes every later request replay the same unsupported image. The
  failed occurrence is retained as readable text with stable session asset paths for `ViewImage`,
  while a newly submitted image is still attempted normally.
- A stale `Edit` anchor now returns a small, freshly anchored file neighborhood in the failed
  result, so a verified nearby target can be retried without another `Read`; ambiguous targets
  still require a read and are never guessed. Batched edits now also return the same duplicate-line
  and large-edit warnings as direct edits, and the tool guidance no longer tells models to copy
  unchanged boundary lines into replacement content.
- Pressing `Ctrl-C` while a `ViewImage` vision request is running now cancels the read at once,
  instead of hanging until the vision provider's response timeout; the turn then settles like any
  other interrupted model call.
- A failed `NextHints` batch counts as a tool batch, so the next ordinary tool batch shows the
  `·2` suffix instead of presenting as the first batch.
- The live preview of a short `Job` log no longer repeats already-shown lines when the command
  writes more output: each new line is streamed once instead of the whole tail again.
- Crash residue in the session's assets directory -- a `.image-*` staging file left behind by an
  interrupted save -- is cleaned up once it is old enough, so abandoned files no longer pile up or
  keep the directory around.
- Batched terminal output is queued before the event-loop handoff and drained when the TUI stops,
  so the turn's final lines cannot disappear or race ahead of a restored transcript.
- The Ctrl-O output browser no longer hides the oldest stored result while a ToolScript is running:
  the live running entry is listed on top of all stored records instead of counting against them.

- Anthropic requests with a configured `temperature` no longer crash with
  `unexpected keyword argument 'temperature'` on anthropic SDK 1.0 or newer, which removed the
  top-level parameter; the value still reaches the request body as before.
- An all-`NextHints` tool batch now ends the turn even when the model returns no answer text:
  the suggestions stay at the idle prompt instead of being cleared by a follow-up model request,
  and no blank answer line is printed. If every `NextHints` call in such a batch fails (no
  answer text, no suggestions), the turn continues instead of ending as a blank reply, and
  several `NextHints` calls in one batch merge their suggestions rather than the last call
  overwriting the rest.

## 0.30.0 - 2026-08-21

### Fixed
- In the Ctrl-O output browser, `Esc`, `q`, or `Ctrl-C` inside a detail now returns to the list
  with the cursor on the entry it came from instead of closing the whole browser; `Ctrl-O` still
  closes it.
- Resuming a long session no longer replays the whole transcript onto the terminal: only the
  twenty most recent turns are redrawn, with a line noting that the earlier ones stay in context.
  The replay is printed in a single flush, so it appears at once instead of line by line. In the
  full-TUI shell a quiet gray `resuming session…` status shows while it is being restored.
- Opening `/sessions` / `/resume` no longer crashes with `UnicodeDecodeError` when the session
  log's last chunk happens to cut a multi-byte (e.g. Chinese) character in half; the preview
  reads the tail in binary and skips the torn line.

### Changed

- The `/sessions` / `/resume` picker is redesigned. It opens full-screen like the other browsers,
  with the session list scrolling in a viewport, and its rows line up in columns: session name,
  age, and round count padded to the widest value in each (measured in terminal cells, so CJK
  names align too), the name plain, age and round count dimmed, the current session marked in the
  live colour. The preview below shows the session's facts plus its most recent messages, read
  lazily when the cursor lands on a session rather than by scanning every log on open. Internal
  `<session_event ...>` resume markers are hidden so the preview shows real conversation, tool-only
  turns collapse into one counted line (`-> Bash ×3, Read`), and the messages are laid out like the
  transcript -- a `• ` bullet in the prompt colour with the message in the transcript's warm tone,
  replies indented in the default colour, newest exchange at the bottom, anchored on the opening
  question when the recent turns are all replies. The preview widens its tail window only until
  it holds the recent conversation (capped), so a session whose tool output runs to megabytes no
  longer shows just the last message or two.
- The breathing spark on a streaming response and a running command now swaps between the
  fine star and a heavier one at the darkest point of its breath (so the change is barely
  visible) and is bold throughout: bigger and still continuous. A blank row now separates the
  spark from the output rail below it, so the star reads as capping the region rather than
  sitting on it. A gray phase word rides beside the spark -- `thinking` while the model reasons,
  `responding` once it answers -- and the streamed text starts on its own row below, so the first
  line no longer shares the spark's row.

## 0.29.1 - 2026-08-20

### Fixed

- A TUI redraw no longer crashes with `RuntimeError: no running event loop` when the agent thread
  asks for a repaint while a long task runs. prompt_toolkit made `Application.invalidate()` safe
  to call from any thread in 3.0.53; the dependency floor now guarantees that fix instead of
  depending on whatever version a fresh install resolves.

## 0.29.0 - 2026-08-20

### Fixed

- Editing a `.yaml` or `.yml` file no longer fails with `ToolError: Token.Literal.Scalar.Plain`.
  Rendering the edit's own diff preview highlights the file, and the YAML lexer emits tokens
  neither theme's syntax style names — the lookup raised instead of falling back, so the error
  reached the model as a failed `Edit` and the file was never touched. CI workflows, compose
  files, and k8s manifests were all unreachable. Perl's `.pl` had the same hole.
  A token the style does not name now inherits from its ancestors, so those files are highlighted
  rather than merely spared, and a lexer that fails costs the color instead of the edit.

### Changed

- Resuming a session restores the provider entry, model, reasoning effort, and API wire you
  last switched to with `/provider`, `/model`, `/reason`, and `/api`, instead of falling back
  to the config file's choices. A switch that no longer exists is skipped, never an error.
- Everything a turn produces now starts in the same column. The user's message already sat there
  with its `• ` bullet hanging in the margin, and the model's text and tool lines followed it;
  the turn outcome (`Cancelled`, an error), a slash command's reply, and the live stream
  preview did not. They do now, so the transcript has one left edge
  instead of two. Session chrome — the startup banner, the restored-session notice, the resume
  line — stays flush left and frames the conversation.
- The live stream preview is drawn with the same rail as a tool call's output, and no longer
  opens with a `├` — a `├` claims a line joining it from above, and there was never one there.
- The preview has also lost its `thinking`/`responding` heading. The divider right below it
  already names the phase and times it, so the word was printed twice on one screen.
- A spark caps the preview's rail in its place, breathing slowly from near-black up to near-white
  in the divider's own accent, so a long silent stretch of reasoning still shows a pulse. Only
  the spark moves; the streamed text under it holds still. It opens at its brightest and is timed
  from the moment the region appears, so the frame that announces it is the loudest one rather
  than wherever the clock happened to be.
- The live output of a running `Bash` command gets the same treatment, from the same definition:
  its status row had the same phantom `├` — drawn under a root that frame never had — and it now
  carries the same breathing spark. A command that goes quiet for minutes no longer leaves a
  frozen-looking frame with only a clock ticking in it.
- A resumed session renders the final answer in that column too. It was replayed flush left
  while the live turn had already moved it, so the same turn changed shape across `--resume`.

## 0.28.0 - 2026-08-20

### Changed

- The final answer of a turn is now indented to the same column as the text the model writes
  between tool calls, and the `Sources` footer after a web search follows it there instead of
  starting at column 0.
- The output speed on the working divider is now marked with a `↓`: `responding (12s · ↓ 48
  tok/s)`. The arrow names the model's incoming stream and replaces the `~` that stood for the
  estimate; the speed is still estimated from the text as it arrives.

### Fixed

- `Ctrl-P`/`Up` pressed immediately after submitting a message now recalls that message. Every
  submit resets the input buffer, and the history copy that refills it only runs at the next
  repaint, so a recall key arriving in between found an empty list and recalled nothing.
- The worker's final report now prints into the scrollback rendered like the agent's own
  answers, instead of hiding inside the tool result; the folded answer preview under the
  `worker done` divider is unchanged.
- A piped or non-TTY run (`echo ... | minacode`) no longer prints each final answer twice. The
  engine publishes the answer itself now, and the simple REPL was still printing the returned
  value on top of it.

## 0.27.0 - 2026-08-19

### Added

- The working divider shows the model's output speed while a response streams, next to the elapsed
  time: `responding (12s · ~48 tok/s)`. Estimated from the text as it arrives, hence the `~`, and
  absent between requests and on providers that do not stream.
- `Ctrl-O` lists delegation orders alongside Bash outputs and ToolScript scripts, and opens one
  with the worker's answer below it. Judging an answer means reading the order again, and the
  transcript keeps only the `Delegate send` line.
- An `Edit` call that writes more than 6000 characters now says so in its own result. Everything
  one call writes is generated inside a single assistant message, and a timeout partway through
  loses all of it, so a change that size is safer as several calls.

### Changed

- The status bar marks a running compaction with `[compaction]` even when the summary runs on the
  session's own provider and model, which is the default. The marker was previously shown only
  when a `[compaction]` entry overrode the model, so an ordinary compaction pause looked exactly
  like a slow reply.
- `Ctrl-O` browses the 50 most recent results instead of 10, through a scrolling window about ten
  rows tall with a counter under it. The session keeps 400 results; the old limit was the list
  filling the screen, not the storage.

### Fixed

- Anthropic requests now cache the conversation, not just the prompt header. Anthropic has no
  implicit caching and writes only at a `cache_control` breakpoint, and minacode set one on the
  system block — so tools and the system prompt were cached while the conversation body, the part
  that grows to a hundred thousand tokens, was re-read at full price on every turn. A second,
  rolling breakpoint on the last block of the request writes the history through this turn and
  reads it back on the next, which is what the OpenAI-shaped providers were already doing
  implicitly. `/status` shows the difference in its cache row.

- A failed `Delegate send` now reports what the worker did before dying — steps, elapsed time,
  changed files, rounds, and context fill — and that its context survives, so the parent can
  decide between resending and resetting instead of guessing. The failed turn is settled in the
  worker's history: every unanswered tool call gets a `Failed` result and the turn ends with a
  `[This turn ended early: …]` marker, so the next delegation goes out normally, and
  `Delegate status` keeps showing the last failure until a send succeeds.
- A multi-line command no longer breaks its row in the `Ctrl-O` list. A `git commit -m` with a real
  message spilled over several lines and took the numbering and the selection bar with it; the row
  now folds to one line, and the viewer still shows the command exactly as it was run.

## 0.26.0 - 2026-08-19

### Added

- ToolScript scripts can name an MCP tool the way the tool list spells it: `call("server.tool",
  {...})` is now the `call("MCP", {"server": ..., "tool": ..., "arguments": ...})` form, which is
  the spelling models reach for first and `action="describe"` already accepted. A dotted name that
  resolves to no configured server now says which server is missing instead of "unknown tool".
- The running divider shows `running script` while a ToolScript body executes, so a long batch no
  longer reads as plain `working` from approval until the last nested call returns.
- `Ctrl-O` lists the ToolScript that is running right now, above the stored entries, and opens its
  source in the same read-only viewer. A long batch is exactly when the script is worth reading,
  and until it returns there is no stored record to open.
- `/status` gained a `compaction cache` row. Summaries are billed to their own counter, and this is
  the only place that says whether one reused the conversation's cached prefix.

### Changed

- Compaction keeps far more of the recent conversation. The recent window was measured only over
  what follows the latest user message, which made it a cap rather than a floor: `/compact` run
  just after a turn answered kept two messages out of 118, and everything concrete - the last tool
  results and file contents - survived only as prose in the checkpoint. It now spans the whole
  tail, bounded by size as well as count (at most 8 messages and a quarter of the request budget),
  so ordinary messages get the full window while very large ones still collapse it rather than
  leaving the request over budget with nothing left to compact.
- The summary request is now the agent's own request with one instruction appended - same system,
  same tools, the conversation as real messages - instead of a fresh request carrying a flattened
  re-rendering. It rides the prefix the turn just paid for on providers with prefix caching, and
  the compactor sees tool calls, which the flattening dropped. It falls back to the old payload
  when the summary runs on a separate `[compaction]` provider.
- A compactor that replies in prose, or that copies the conversation into `summary` instead of
  summarizing it, is asked once more with a correction before compaction degrades to the
  deterministic trim. Where the provider supports it (OpenAI, DeepSeek, Alibaba Model Studio), the
  reply is additionally constrained to a JSON object. Compaction failures now name the provider
  entry that served them.
- ToolScript's description now states what `call()` returns for each `format`, that a failed nested
  call raises and ends the script, and shows a fan-out example that contains per-item failures.
- The `Ctrl-O` browser colours each row by part - dim `tr.N` key, green tool name, plain arguments -
  the way the transcript colours the same call, instead of one flat grey line. The selected row is
  still a single reverse bar.


## 0.25.1 - 2026-08-17

### Changed

- Upgraded the `code-symbol-index` dependency from 0.4.0 to 0.5.1, picking up its latest
  index and query improvements for the code search tools.


## 0.25.0 - 2026-08-17

### Added

- New `ToolScript` tool for batches of same-shape MCP calls. `action="describe"` batch-reports
  each tool's call shape and a json gate ("yes" when the server declared an `outputSchema`,
  "unknown" otherwise); `action="call"` runs a Python script whose `call("MCP", {...})` performs
  nested MCP invocations with the usual confirmation, logging, and `tr.N` retention - only printed
  output returns to the context. Nested calls never add tool messages, a refused nested call aborts
  the script while the rest of the batch proceeds, and `format="json"` prefers the declared
  `structuredContent` payload over parsing rendered text. Built-in tools are scriptable with
  `format="text"` too (Delegate/Job/ToolScript cannot be nested); `format="json"` for built-ins
  waits for structured results.
- ToolScript scripts are readable in the UI. The approval block shows the opening lines
  syntax-highlighted and numbered, `v` at the confirmation prompt opens the whole script in a
  read-only scrolling viewer, and `Ctrl-O` reopens it afterwards - which is the only way to read a
  script under `--yolo`, where nothing stops to ask.
- `Ctrl-O` lists ToolScript calls alongside Bash outputs, and every entry opens that same viewer,
  showing what was run above what it returned: a Bash command with both its streams, or a script
  with its result - the printed output, or the whole traceback when it failed, against the numbered
  line the traceback names. Large results are bounded there (head and tail kept, lines over 1000
  characters clipped) because stored output has no cap of its own; the header says whenever
  anything was cut, and the complete result stays under its `tr.N` key.

### Changed

- The system prompt now says when to reach for `ToolScript` rather than leaving it to the tool
  description: 4+ same-shape calls whose individual results are not needed, since only what the
  script prints returns - and plain batching when each result matters or a step needs the model's
  judgment, because a script runs to the end on its own. `ToolScript`'s own description states the
  same trade rather than a bare threshold, and it gains examples.
- Calls a ToolScript makes are logged indented under the script, on a `|` rail that runs unbroken
  from the script through every call it made - including whatever each of those calls logged below
  itself, a diff or a command's output - down to the result line, so the batch reads as work the
  script did rather than as calls the model made itself. The closing line reports how many nested
  calls ran plus the first lines of what the script printed. The call line now names the script's
  size instead of echoing its first line, which was usually setup.

### Fixed

- A `ToolScript` script can no longer end the session: `sys.exit()` raised a `SystemExit` that flew
  past the tool, past the runner, and out of the agent loop. It is now a failed script like any
  other, while Ctrl-C still cancels the turn.
- Nested calls inside a script log to the terminal again instead of into the script's own output.
  The capture meant for what the script prints was swallowing every nested call's log line and
  handing it back to the model as the script's result; on the headless path the confirmation prompt
  went with it, stopping the run at a prompt nobody could see.
- `ToolScript` no longer requires the describe-only `tools` argument on every call. Under a
  strict-tools provider that made running a script at all a schema violation; `action` is now the
  required field.
- A failed script now reads as failed in the transcript: the result line says so and carries the
  error, instead of looking exactly like a script that finished.
- `call()` inside a script returns the result of tools whose output is not retained (`Recall`,
  `RecallContext`, `Note`) rather than the model-facing envelope wrapped around it.
- An MCP tool that declares an `outputSchema` and returns an empty `{}` or `[]` payload - a search
  matching nothing - no longer fails a scripted `format="json"` call as though the payload were
  missing, and a non-JSON structured payload is reported as a tool error rather than escaping.
- The Delegate `v` viewer reflects a worker configuration just changed with `c`, instead of the one
  captured when the prompt was first drawn.
- The `Ctrl-O` viewer shows the whole command that was run; it was rendering the transcript's
  one-line display, clipped at 200 characters.
- The script time budget no longer enables line tracing inside every tool a script calls, which
  cost a callback per line of `Read`, `Search`, and the MCP transport.


## 0.24.6 - 2026-08-17

### Added

- `Edit` gains a `replace_unique` operation: like `replace_all`, but the old text must occur
  exactly once - zero or multiple matches are rejected with the hit lines and leave the file
  untouched.

### Changed

- Stale-anchor errors now end with guidance to retry with the returned current anchor only when
  its content is the intended line; otherwise the model re-reads instead of relying on a guessed
  range. Successful edits return three lines of anchor context on each side of the change, so a
  follow-up edit can anchor next to the hunk.
- NextHints chips are picked with `Space` instead of `Enter`, so `Enter` only ever sends the
  input; `Space` toggles the focused chip into or out of the picked set.
- Delegate `send` results now include the worker's `context_percent` and `rounds` so the model
  can decide when to reset the worker's context; the done line shows both as well.
- The external editor (`Ctrl-X Ctrl-E` / `Ctrl-G`) now includes several recent AI replies as
  reference, not just the last one, so the reply you are answering is usually in view.

### Fixed

- `Edit` now treats `content` and `new` as the JSON-decoded strings they already are, preserving
  literal `\n` and `\t` text instead of guessing that it represents another layer of escaping.
- `replace_unique` remains an exact substring replacement when the match ends at a line boundary,
  and rejecting repeated text now finds and reports its hit lines in linear time.
- Worker-mode `Note` output now shows the same per-line colors (goal/plan/known) as the main
  session; it was rendered as a plain block before.
- A `Job wait` no longer prints its call line twice when the confirmation prompt already showed
  it.


## 0.24.5 - 2026-08-16

### Fixed

- An MCP tool that returns only `structuredContent` no longer arrives as an empty result. A tool
  declaring an `outputSchema` returns its payload there and only *should* also repeat it as text
  for older clients; minacode read the text alone, so a server that skips the repeat produced a
  result the model reads as a query that matched nothing. The structured payload now stands in when
  the content blocks are empty, and is not appended when they are not — servers that honor the
  repeat send the same payload twice.

### Added

- `MCP(action="describe")` reports what a tool returns, on the servers that declare it. The result
  shape is read from the tool's `outputSchema` and rendered as `<returns>` in the same form as its
  arguments, with the full schema below. Without it the only way to learn a tool's result shape was
  to call it, spending an exploratory call on every unfamiliar tool. Tools that declare no schema
  read exactly as before.


## 0.24.4 - 2026-08-16

### Fixed

- GLM-5.2 reasoning effort is folded to the two levels it documents. The model resolves anything
  that is not `high` to `max`, so `/reason low` and `/reason medium` were buying its most expensive
  setting for a request that asked for its cheapest. Levels at or below `high` now send `high` —
  the model's low end — and `xhigh` folds up to `max`.
- Qwen3.8-Max reasoning effort is folded to the levels it documents (`low`, `medium`, `xhigh`).
  `/reason high` and `/reason max` were sending spellings the model does not accept; both now fold
  to `xhigh`. Disabling reasoning still sends `none`.


## 0.24.3 - 2026-08-16

### Fixed

- Assistant turns now record which endpoint, model, and credential produced their provider echo,
  and the echo is replayed only back to that issuer. Switching between two hosts that share a
  protocol — one Responses endpoint to another, or a Claude gateway to the first-party API — or
  between two entries on one host holding different credentials, no longer replays
  encrypted reasoning or a thinking signature that the new host cannot verify; those turns are
  rebuilt from their text and tool calls instead. Sessions recorded before this release carry no
  origin and keep replaying as before.
- DeepSeek's tool-call reasoning-replay rule now follows the model as well as the endpoint, so a
  gateway serving DeepSeek stops sending reasoning on turns the model ignores it on.
- `extra_body` fields that live inside an object minacode also manages are merged into it instead
  of replacing it on the Responses path. Configuring `extra_body.reasoning.context` no longer takes
  the resolved `reasoning.effort` down with it; `/reason` still wins on the fields it manages.
- `/config` reports the resolved Chat reasoning-history policy.


## 0.24.2 - 2026-08-15

### Added

- `@file:path` mentions point the agent at a file in the project. `@` lists the bounded
  namespaces without scanning repository files; selecting one opens its candidates. Typing or
  selecting `@file:` launches fzf directly when supported, with a non-blocking literal fallback
  otherwise. The picker shows navigation keys including `Ctrl-N/P`. Candidates exclude `.git` and
  every Git-ignored path. Quoted mentions round-trip spaces, Unicode, and punctuation.
  The canonical `@mcp:` and `@skill:` forms and legacy `@server` and `$skill` forms still resolve.
  Mentioned files become a bounded FILE MENTIONS block in initial and queued messages: small text
  files are inlined, while large, binary, outside-workspace, missing, or excess files degrade to
  explicit pointers or diagnostics.
- Quick-hint chips can be picked into the input one by one and combined before sending: Enter
  on a focused chip fills the input (again unpicks it), Tab keeps cycling the chips, and a
  manual edit hands the input back to normal editing.

### Fixed

- Selecting a partially typed mention namespace now opens its second-stage candidates, and the
  merged mention menu keeps its 50-row bound.
- Warm file-picker candidates after the prompt appears, reuse an existing snapshot while it
  refreshes, and overlap the two read-only Git queries. Opening `@file:` no longer waits on a
  fresh full-worktree scan in large repositories.
- Quick-hint acceptance now uses one immutable hint snapshot and clears stale focus/picks after
  the hints or input change, avoiding crashes and selecting the wrong suggestion during refreshes.
- File, MCP, and skill mentions now share one scanner, so reserved namespaces do not collide with
  legacy MCP syntax and email-like text is left alone. File aliases deduplicate by canonical path,
  per-file read failures no longer abort the turn, and unterminated final lines are counted.


## 0.24.1 - 2026-08-14

### Changed

- Compaction keeps the newest 50 history segments instead of every span a session ever evicted.
  `seg.N` keys keep counting past the bound, so a key is never reused for different content, and
  `RecallContext` answers a key below the window with what happened to it and where the retained
  ones start rather than a bare `missing`. `/compact log` already showed compactions and stored
  segments separately, so a capped session reads as what it is.

### Fixed

- Compaction no longer evicts the request a turn is executing when the runtime appended a message
  of its own behind it: an `@server` or `$skill` mention expansion, or the protocol correction sent
  after a model prints a tool call as text. Those are session events now, not user turns, so the
  boundary compaction never crosses stays the request itself. A worker delegation is where this
  cost the most — the order is the entire spec, the worker cannot see the parent's history, and
  nothing re-sends it — but a long parent turn could lose its own request the same way.


## 0.24.0 - 2026-08-14

### Added

- The Delegate order viewer renders the order as markdown and aligns its field header.
- Compaction now names the span it evicts, in the same reply that produces the summary, so a
  history segment is titled by what the work was about instead of by the first user message in the
  window — often `ok` or `continue` once a span starts mid-work. Titles show in `/compact log` and
  in the agent's `RecallContext` listing. A compaction that returns no name, including a
  deterministic trim after a summarizer failure, keeps the old first-message title.
- `/compact log` reviews what compaction kept: stored segments newest first with when each ran,
  whether it was automatic or manual, whether it covered prior conversation or the running turn,
  and how much it evicted; opening one shows the summary it produced, which the active context
  keeps only until the next compaction. `/compact log seg.N` prints that summary without the
  viewer.
- A `[compaction]` config section gives context compaction its own provider entry: `provider`
  names a base entry (empty = the active provider), and `model`/`reasoning`/`api` override it per
  field (empty inherits the entry's value), mirroring `[worker]`. The summary request runs on the
  resolved entry — including its `response_timeout` — while the context budget still measures the
  active provider's window; `/compact log` records which model produced each segment and `/config`
  shows the effective `compaction.*` values. While a summary is in flight the status bar names the
  entry serving it, `[compaction] entry/model effort`, the way it already names an in-flight
  worker; a compaction that resolves to the row's own entry leaves the row alone. An incomplete
  compaction entry is refused by name before the request, instead of reaching the provider SDK and
  coming back as a credentials error that names nothing. Summary tokens are counted apart from the
  conversation and reported on their own `/status` row: they can be billed to another account at
  another price, and a summary is a fresh prefix that never hits the conversation's cache, so one
  blended total could be read against neither model.
- Each provider entry can nest its own `[provider.NAME.compaction]` table with the same
  `model`/`reasoning`/`api` keys, so a provider can route summaries to a cheap model per entry
  instead of one global choice. Per field the most specific value wins: the entry's nested table,
  then the global `[compaction]` section, then the entry's own value; `/config` shows the resolved
  effective values.


### Changed

- Typing `@` or `$` opens the completion list as you type, instead of waiting for `Tab`. Both
  symbols exist only to name an MCP server or a skill, so the list belongs on the keystroke that
  declares one; prose, `/` commands, and everything else still complete on `Tab`.

- Provider `429` responses whose error body carries account/billing wording (e.g. OpenAI
  `insufficient_quota`, Kimi `exceeded_current_quota_error`, `z.ai` "Insufficient balance ...") are
  treated as permanent quota/billing failures: the request fails immediately instead of retrying
  through the backoff. Transient rate-limit 429s retry exactly as before, including the ones
  phrased with the same vocabulary — Google/Vertex `Quota exceeded for quota metric …` and
  DashScope `Throttling.RateQuota` are per-minute limits, not billing failures.
- Compaction's summary request honors `provider.response_timeout` instead of an undocumented 60s
  cap, which also made the timeout's "set it to 0 to disable" advice a no-op for compaction. A
  summary that hits the limit now says so in the fallback error.


## 0.23.0 - 2026-08-11

### Added
- `[provider.NAME] max_context_tokens` overrides `runtime.max_context_tokens` for that entry, so a
  1M-window model and a 128K one no longer have to share one global number — the big one compacts
  far less often without risking overflow on the small one. `0` (the default) inherits. The budget
  resolves per request, so `/provider` moves it with the entry and a worker on its own entry stops
  borrowing the parent model's window. `/status` shows the effective limit, and `/set
  provider.max_context_tokens` changes it for the session.
- The project's `AGENTS.md` (or `CLAUDE.md` fallback) is now injected into every request as a
  bounded "Project instructions" section of the Environment block, so repo-specific conventions
  ride the cache-stable prefix. Controlled by `[runtime] agents_md` (default on); `/status` and
  `/config` show whether it is loaded.
- Tool approvals are a small form instead of a line to type at. The actions sit in a row above the
  input line with `Approve` selected — `Tab` and the arrows move along it, `Enter` fires what is
  selected, `Esc` refuses — so nothing has to be memorized and, for a Delegate send, viewing the
  order or editing the worker config no longer takes a letter plus Enter. Typing still goes to the
  refusal reason, and because no letter is a shortcut, a reason can start with any word at all.
  Each action submits exactly the line you could have typed, so the protocol underneath is
  unchanged and headless runs keep `y`/`n`/`v`/`c` verbatim.
- Context at 100% no longer sits there without compacting. The compactable head is everything
  before the latest user message, and after a compaction that is only the previous summary — which
  is filtered out — so a session whose latest user message was followed by fewer than eight
  messages had nothing to compact and went over budget on every request from then on. Since the
  recent window is a message count rather than a size, a few large messages were enough to trigger
  it. A smaller window is now tried when the ordinary one leaves nothing, and when nothing can be
  compacted at all the run says so instead of silently sending an over-budget request.
- Automatic compaction is now explicitly limited to one pass per scope until the messages change.
  Nothing enforced that before — the loop was prevented only as a side effect of the bug above, so
  fixing it without a real guard would have turned a stuck context into a compaction loop.
- A rejected `Note` no longer prints its whole body in grey. An argument rejection is meant to be a
  quiet one-line summary, but it reused the tool's display, and `Note` keeps the entire rendered
  note there so a successful call can print it — so a rejected update dimmed thirty lines and left
  the reason hanging off the end of the last one. The rejection line is one line now, and a failed
  call's red root is collapsed the same way; a successful `Note` still prints in full.
- A tool approval no longer reprints its whole brief every time you come back to it. Viewing a
  Delegate order or editing the worker config re-asked by redrawing the entire brief, stacking a
  copy in the transcript per visit; the brief is printed once and the config cycle now reports the
  values the picker left behind rather than the ones it started from.
- The Delegate send confirmation prompt now accepts `v` (or `view`) to open a read-only,
  full-screen viewer of the complete delegation order before approving (Esc/q closes back to
  the prompt). The approval brief still shows only a one-line excerpt; the viewer is for reading
  the whole spec. Headless/no-TUI falls back to printing the full order.
- A tool result too large for the context budget is now materialized to a file alongside its
  truncated marker. The `<bounded_output>` marker carries the file's absolute path under
  `file="..."`, so the model can `Read`, `Search`, or `grep` the full output instead of paging
  through `Recall` slices - which are themselves re-truncated and can't show the whole thing at
  once. The marker also carries a `hint="..."` naming the cheaper move, because an attribute name
  says where the rest of the output went, not what to do about it. The file lives in the session's
  `.assets` directory and is cleaned up with it; only outputs over the budget are written, and a
  read-only or full disk leaves truncation itself untouched.

### Fixed
- `Read` and `Search` no longer ask for confirmation to open the session's own assets. The file a
  truncated tool result is materialized to lives outside the workspace, so following the path the
  `<bounded_output>` marker just handed the model tripped the out-of-workspace prompt. Every other
  path outside the workspace still asks.
- The file a truncated tool result is materialized to is no longer deleted on the next save. The
  session's asset collector kept only image references, so it collected the file immediately while
  the `<bounded_output>` marker went on advertising its path - the model was sent looking for a file
  that no longer existed. The file is now retained for as long as its tool result is, and collected
  with it.
- A truncated tool result no longer collapses to nothing when the output has very long lines. The
  head and tail excerpts snap to a line boundary, which threw away the whole excerpt when a single
  line was longer than the budget - the common shape of an MCP server returning compact JSON, where
  the model was left with a marker announcing that nearly everything was omitted and no content on
  either side of it. Snapping is now abandoned when it would cost more than half the budget, so such
  a result keeps a real head and tail, and `Recall` over it returns real content too.
- An `Ask` free-text question no longer renders its line breaks as stray `^J` control characters.
  The prompt reaches the input row through a single-line prefix, which draws a literal newline as
  `^J` rather than breaking the line - so the blank line above the question, and every line break in
  a multi-line question, arrived as `^J`. Each line but the last is now its own row above the input.
- `Job(action="wait")` can no longer hold the agent indefinitely. Waiting with no timeout blocked
  until the process exited, which is exactly what a model does right after a slow `Bash` is
  backgrounded — so backgrounding handed control back and the very next call gave it away again,
  for as long as the command ran. A wait now lasts 60s by default, the model can ask for up to
  900s when it knows the job is slow, and a wait that ends with the job still running says so
  instead of looking like a result.
- `Ctrl-C` now interrupts a `Job` wait. Only `Bash` was wired to the runner's cancellation, so a
  wait was unreachable from the cancelling thread and could not be taken back. Interrupting a wait
  abandons the wait only: the command keeps running and stays addressable through `Job`.
- Ctrl-C at a tool approval prompt no longer approves the call. The approval cancel returned an
  empty reply, which the confirmation loop read as the default "yes", so interrupting a Delegate
  (or any tool) confirmation silently started it instead of cancelling. Ctrl-C at an approval now
  refuses the call.
- Cancelling an approval is now its own signal rather than a stand-in string, closing the two
  remaining ways a cancel could still be read as an answer: `Ctrl-D` on an empty approval line
  approved the call, and so did quitting the app while an approval was waiting. Both now refuse.
  The placeholder text a cancel used to submit also no longer leaks — it reached the model as the
  refusal reason, and it became the literal answer to an `Ask` free-text question; Ctrl-C on an
  `Ask` page now dismisses the batch.
- The Delegate order viewer no longer overflows on CJK text. It wrapped by character count, so an
  order written in Chinese produced rows twice the terminal width and the overflow was cut off.
  Wrapping now measures terminal cells, follows a terminal resize while the viewer is open, keeps
  the indentation of wrapped code lines, and shortens its key legend on narrow terminals.

### Changed
- `runtime.max_agent_steps` defaults to `400` instead of `200`. The cap is a runaway stop, not a
  budget, and long tool loops were hitting it as ordinary work rather than as a fault.
- The note on a backgrounded `Bash` leads with `status` rather than `wait`, and says to keep
  working. It is read at the moment control comes back, and waiting is what gives it away.


## 0.22.1 - 2026-08-09

### Fixed
- A whole-file `Read` no longer echoes `1:0` back to the model. The tool message repeats the call's
  ranges into the conversation, and `end` 0 is the "to the end of the file" sentinel, so a read the
  model made by omitting `ranges` came back showing a range it never wrote — one that, under
  1-based inclusive bounds, reads as empty. A whole-file read now echoes just the path, and
  `[[50, 0]]` echoes `50:`. Reading from a line to the end of the file is documented in the `Read`
  schema instead of being an undocumented sentinel.


## 0.22.0 - 2026-08-09

### Changed
- Line numbers are now 1-based everywhere the model sees them, and line ranges include both ends.
  `Read`, `Search`, `InspectCode`, edit anchors, and `Recall` ranges previously counted from 0 with
  an exclusive end, which disagreed with every other source of line numbers in the same context —
  `grep -n`, Bash output, tracebacks, diff hunks, editors. A line reported as `anchor=91:49shj` is
  now the line `grep -n` calls 91, and `Read` with `ranges: [[91, 91]]` returns exactly that line.
  Requires `code-symbol-index>=0.4.0`, which makes the same change to `InspectCode`'s output.
- Anchors captured in sessions created before this change decode one line low. The content hash
  makes that safe: such an anchor is either relocated to the line it actually describes or refused
  with `stale anchor`, and cannot silently apply to the neighbouring line. Re-read the file when
  one is refused.


## 0.21.4 - 2026-08-07

### Changed
- `Ctrl-R` history search: `Enter` now ends the search with the match placed in the input box
  instead of submitting it immediately, so the text can be reviewed or edited first; a second
  `Enter` sends it. `Ctrl-C` and `Ctrl-U` during a search abort it and restore the input that
  was there before the search started.
- A focused quick-hint chip: `Enter` now only fills the chip text into the input box instead of
  submitting it immediately, so the text can be reviewed or edited first; a second `Enter` sends
  it. The input placeholder now reflects the two-step flow.

## 0.21.3 - 2026-08-06

### Fixed
- Keep a separate append-only CLI transcript when model context is compacted, so resuming a session
  still shows its original user/assistant turns, tool calls, failures, and Edit previews. Transcript
  checkpoints no longer re-hash the full history, provider-only continuation data and large tool
  arguments are excluded, and tool results replay by call id instead of name/order. Successful tool
  output containing the text `status: failed` is no longer misclassified, and interrupted calls get
  an explicit failed transcript result. Existing snapshots remain loadable and migrate the history
  they still contain on their next save; if an older minacode later writes the same log, resume warns
  that the transcript may be incomplete.
- Persist automatic current-turn compaction in the live turn instead of rewriting a throwaway
  request copy, so the next step or a post-Ctrl-C “continue” does not compact the same oversized
  prefix again. A queued live follow-up now commits its staged compacted turn after the provider
  accepts it instead of compacting the same prefix again. Cancelling compaction now applies
  deterministic trimming before the turn stops.
- Enforce `provider.response_timeout` as a real caller-side deadline even when an SDK's synchronous
  request ignores cross-thread `close()`, and cap compaction requests at 60 seconds before falling
  back to deterministic trimming. Timed-out or cancelled request threads can no longer publish late
  stream previews, completed output, or provider-side tool activity into a later turn.


## 0.21.2 - 2026-08-06

### Fixed
- Compact long active turns around the latest follow-up instead of retaining the entire prefix before
  that user boundary, which could leave a session permanently over budget and make every resume enter
  compaction again. The compacting divider now includes elapsed time, preserves its phase around model
  retry waits, and reports the provider error when compaction falls back to deterministic trimming.


## 0.21.1 - 2026-08-05

### Fixed
- Suppress the MCP client transport loggers (`mcp.client.streamable_http`, `mcp.client.sse`,
  `mcp.client.stdio`). They log expected, already-surfaced failures (an `httpx.ReadTimeout` on a
  slow server, dropped SSE/stdio frames, JSON-RPC parse errors) at `ERROR` with full tracebacks via
  `logging.lastResort`, which dumped them onto the TUI mid-render (e.g. the `Error in post_writer`
  traceback that appeared behind `/provider` while background discovery timed out).
  `MCPManager` already captures these same failures into `server_errors` and the status bar, so the
  library's own transport traceback was pure noise.
- Retry streaming transport errors that the provider SDKs raise unwrapped. The SDKs' `Stream` iterator
  re-raises httpx failures directly instead of wrapping them as `APIConnectionError`, so a server dropping
  the connection mid-stream (`httpx.ReadError`) or closing before the chunked body completes
  (`httpx.RemoteProtocolError` — "peer closed connection without sending complete message body
  (incomplete chunked read)") reached `retryable_error` with an httpx cause. httpx transport errors don't
  inherit `OSError`, so the existing `ConnectionError`/`TimeoutError` isinstance checks missed them and the
  first failure surfaced as `Error: ...` instead of retrying. httpx `TransportError` is now retryable, the
  same class of transient failure as the SDK connection/timeout errors already handled.


## 0.21.0 - 2026-08-04

### Added
- A `[runtime] language` key and a `/language [NAME]` command force the reply language for the
  session. `auto` (the default) injects nothing, keeping requests byte-identical to before; a
  language name (e.g. `Chinese` or `简体中文`) appends one fixed `LANGUAGE OVERRIDE` block to the
  tail of the system prompt. The block is a pure function of the value — no timestamps or session
  state — so the cacheable system prefix is unchanged, and workers inherit the setting from the
  parent on every `Delegate` send.

### Changed
- Confirm a `Delegate` send even under `yolo`. `yolo` means "I trust you to edit files and run commands
  without asking", and those mistakes are visible in the diff or the command output at once; a
  delegation's mistake is the order text, which only surfaces a whole worker round later. The
  prompt shows the order, so it stays the one cheap check on a spec the model wrote for itself.
  `Delegate` status and reset still follow `yolo`, as does every other tool.
- A successful `Edit` now refunds the fresh anchors for the region it changed (the same
  `anchor=line:hash` lines `Read` shows), so consecutive edits to the same file can keep going
  without a re-Read; `create` and `replace_all`, which have no per-hunk region, skip the refund to
  keep output bounded. Anchor validation is unchanged: a stale anchor is still refused with the
  current line echoed.
- Model request retries now back off exponentially with jitter and honor the provider's
  `Retry-After` header (clamped to a 30s ceiling) instead of a fixed linear 0.5/1.0/1.5/2.0/2.5s
  ramp; the total budget goes from about 8s to about a minute. The wait is interruptible (observed
  in ~0.1s slices, so Ctrl-C aborts promptly) and shows a live countdown in the status bar. Only the
  pacing changed: which failures are retryable is untouched, and a single aberrant header cannot
  stall the CLI.
- A retry backoff wait now shows as its own live phase (`retrying`) instead of claiming the agent is
  `working`, mirroring the existing compaction phase. While the wait lasts, the divider shows the
  `retrying` label with the attempt count, reason, and a live countdown for its whole duration, no
  longer capped by the two-second notice window; the notice still lingers for two seconds after the
  wait ends, and the status bar keeps `attempt N/6`.
- Reword the Edit `start`/`end` anchor parameter descriptions: the anchor must be the exact current
  `line:hash` value copied verbatim from Read, Search, or InspectCode, never invented or calculated,
  and re-read after any file change or stale-anchor error. The old wording only named the format and
  the inclusive range, giving the model no instruction against deriving anchors itself.
- The status bar shows the worker only while a delegation is actually in flight: it leads with a
  yellow `[worker]` marker and reads the worker's provider, model, reasoning, and context/cache
  usage, returning to the parent's values the moment the worker answers (the engine clears the
  in-flight turn in `finish_turn`). An idle worker no longer shadows the parent's row. The working
  divider carries the same yellow `[worker]` prefix while a delegation runs. `/status` is now
  sectioned — common workspace/session/goal/runtime first, then the parent's model/context/cache/
  activity/usage, then the worker's model/context/state rows whenever a worker session exists (or
  the configured `[worker] provider` line when none does).
- The worker delegation bracket is now visibly closed on both ends: the finish block of a
  successful `Delegate` send or reset carries the same yellow `[worker]` identity as the start
  marker, and a reset states in the log exactly what it cleared and what survives (file changes
  and merged diffs stay). `/worker reset` answers in plain terms too, instead of echoing the raw
  envelope. `/status` sections lost the spare blank lines between a heading and its table.
- The delegation bracket is now a pair of full-width rule dividers in the same family as the
  turn-end line: the start marker and the finish of a successful send or reset each render as a
  gray rule carrying a yellow label (`worker · provider/model · order summary` and
  `worker done · steps · elapsed · tokens in/out · files`, or `worker reset · context cleared`),
  with the order summary capped at 60 characters and the file list at 48; when the worker touched
  no files the files segment is omitted from the done label instead of reading `(none)`. Without a
  wired UI the
  old `[worker] ▶` / `[worker] ◀` log lines remain, and the finish block still previews the
  worker's answer and its stored key.
- The `Delegate` description now leads with when to delegate: bounded, verifiable work you can
  spec in one order, bought for context hygiene and the worker's model, never speed; small work,
  open exploration, and the heart of the current request stay in the parent session, since
  writing the order and reviewing the result cost about as much as doing the work.
- `Delegate` send confirmation now shows an approval brief under the prompt: the title, an
  excerpt of the first 12 order lines (with a trailing "… N more lines" when the order is longer),
  any explicit `language`/`max_steps`, and a `worker:` line reading the effective
  provider/model/effort/api. The send prompt accepts `c` (or the whole word `config`) to open a
  small configuration loop — provider/model/effort/api with `off`/`default` clearing, each change
  live-applied to a running worker — that returns to a redrawn brief before confirming. A
  `c`-prefixed reason sentence never opens the loop: only a whole-line exact `c`/`config` does.
- The `[worker]` section and `/worker api [API]` now set a `worker.api` protocol override
  (`auto|chat|responses|anthropic`, empty = inherit the provider entry's own protocol); the live
  worker's entry is refreshed the same way `/worker model|reason` already did. The three
  copy-on-write refresh blocks behind `/worker provider|model|reason|api` are now one shared
  helper, `refresh_worker_entry`.
- The one-time per-task Delegate authorization is retired: the confirm prompt's `a` key and
  `/worker auto on|off` are gone, so every `Delegate` send asks again (still even under `yolo`),
  and the task-boundary reset hooks that cleared the flag are removed with it.
- The system prompt's SCOPE now gates action on intent: discussion -- questions, opinions,
  proposals -- is answered only, action does exactly what was instructed, ambiguity between the
  two resolves to discussion, and a reply that rejects or narrows a proposal approves only what
  it explicitly accepts.
- The `Delegate` send finish block now shows what that delegation cost: the envelope records the
  worker's prompt/completion token delta for the send (the program subtracts `worker.usage` before
  and after the run, never the model's word), and the summary line renders it as e.g.
  `8.2K in / 1.3K out`. Envelopes written before the `tokens` attribute still parse and simply
  omit the token part.
- The delegation start divider now reads `worker start · provider/model · order summary` instead
  of `worker · provider/model · order summary`.
- `/status` is back to markdown table rendering: the common workspace/session/goal/runtime rows
  lead with no `Common` heading, then the `### Parent` and `### Worker` headings introduce the two
  sections. The dense borderless-rendering experiment is removed.
- `/status` renders compact: the command path passes a new `compact` flag to `emit_answer` that
  drops every invisible line — the blank line rich markdown pads after each heading plus the
  whitespace rows above and below each table box — so each heading sits tight against its table.
- `Delegate` reset is no longer a full-width `worker reset · context cleared` rule. It is a
  one-shot tool call, so it keeps its ordinary tool root and a plain `done` child stating what it
  cleared and what survives; the delegation bracket (start + done dividers) applies only to sends.
- The `Delegate` start and done dividers now show a human-readable title: `send` accepts an
  optional `title` parameter, and when given it replaces the order-first-line summary on the start
  divider and leads the `worker done · steps · …` label; without one the dividers fall back to
  the order's first line as before.

### Added
- New `[worker]` config section and the `Delegate` tool: the model can hand a bounded task to a
  second in-process minacode session (the worker) that runs on its own configured provider, with its
  own system prompt and a reduced tool set, keeping context across delegations until reset. Enable
  with `[worker] provider = "..."` plus `runtime.worker = true` (or `/worker on`); `[worker]
  provider` defaults to disabled, and the spec suggests a different vendor than `provider.active` so
  the worker's reviews cross-validate the parent's. `Delegate` actions: `send` (with a free-text
  order and optional `max_steps`), `reset`, `status`. `runtime.worker` gates the tool block and thus
  the prompt-cache scope; turning it off does not clear the worker's context. `/worker` shows status
  and `/worker reset` clears the worker and tells the parent model via a session event.
- `/worker` now switches the worker's provider, model, and reasoning effort at runtime, mirroring
  the parent's `/provider` `/model` `/reason` temporary switches: `/worker provider NAME` re-targets
  the worker (`/worker provider off` clears the entry), `/worker model MODEL` and
  `/worker reason EFFORT` override the entry's model and reasoning effort, and `default` clears a
  model/reasoning override back to inheriting the entry's value. A change applies to a live worker
  immediately and to future spawns, and is session-scoped like `/provider`; the same defaults can
  be set persistently with the new `[worker] model` and `[worker] reasoning` keys. The `Delegate`
  tool block is fixed at session start, so a runtime switch tunes an already-enabled delegation but
  never flips the tool block mid-session, and enabling delegation from scratch (no `[worker]
  provider` at start) takes effect after a restart. The worker's active provider entry is now always
  a detached copy, so a switch can never leak into the parent's provider.
- A finished `Delegate send` now renders as a proper log block: the root line reads `Delegate
  send` (no argument blob), a summary line reports steps, elapsed, files, and a stopped-at-max-steps
  flag, and the worker's answer is previewed below like a Bash transcript — the raw envelope tags
  stay out of the log.
- The log now marks where a delegation starts: a yellow `[worker] ▶ provider/model · order` line
  is emitted just before the worker runs (the order collapsed to one line, 200 chars), so the
  scrollback has a boundary until the finish block closes it.
- `/worker` (no arguments) now answers in readable lines instead of the raw `Delegate` status
  envelope the model sees: one line per fact (provider/model, reasoning, state, rounds, context
  percent), or `worker: no active session` plus the configured `[worker] provider` when no worker
  exists. The model-facing `Delegate status` envelope is unchanged.
- `/worker provider`, `/worker model`, and `/worker reason` without an argument now open the same
  pickers as `/provider` `/model` `/reason` (provider entries plus `off`, the worker entry's
  models plus `default`, reasoning efforts plus `default`), and `/worker` tab-completes its
  subcommands and their values.
- `/worker provider` without an argument now flows on into the worker model and then the
  reasoning pickers after the provider is set, mirroring the parent's `/provider` chain, so a
  fresh worker setup is one selection flow instead of three commands; backing out of any stage
  keeps the stages already set and the returned message says what landed. The typed
  `provider NAME` still sets only the provider, and the worker keeps the provider entry's `api`
  — there is no `/worker api`.
- `Delegate` send accepts an optional `language`: the user watches the worker's live stream and
  reads its report, so the tool appends an explicit reply-language directive to the order covering
  everything the worker outputs, not just the final answer. The tool description tells the parent
  to pass the user's language unless the user works in English.

- `/status` is now one flat table instead of three stacked ones. The `### Parent` / `### Worker`
  headings and the two repeated header rows are gone; the worker's facts join the same table under
  `worker`, `worker ctx`, and `worker cache` labels, collapsing to a single `worker` row naming the
  configured `[worker] provider` when no worker session exists. The header column is `field` rather
  than `status`, and the `cache` row reports read ratios (`last 99.9% (w 1.2K); session 83.4%`)
  instead of the raw token pairs that made it the one row long enough to wrap.

### Fixed
- Fix `chat_reasoning = "enable_thinking"` sending a `thinking_budget` that a configured
  `provider.max_tokens` cannot cover: these hosts fold `max_tokens` into `max_completion_tokens`
  and reject a budget that is not strictly below it (`max_completion_tokens [16384] must be
  greater than thinking_budget [16384]`), so `max_tokens = 16384` with `reasoning = "xhigh"` or
  `"max"` failed every request. The budget now stays under the cap, the same clamp the Anthropic
  wire already applied; an unset `max_tokens` still leaves the budget to the host.
- Fix running-mode Ctrl-P/Up being a no-op while the input box holds text: the old handler
  returned after `cursor_up()`, which does nothing on a single-line buffer, so history recall and
  queued follow-up recall both silently failed whenever the draft was non-empty. The key now
  behaves like it does with an empty box: recall the latest queued follow-up first, otherwise
  walk history.
- Fix a worker crash when the worker model emitted text beside a tool call: the worker's output
  wrapper assumed every Agent emission was a LogLine and built `LogBlock([str])`, which
  `LogBlock.walk` rejects with `'str' object has no attribute 'walk'` at render time. Bare strings
  are now wrapped into LogLine items before reaching the parent's log stream.
- Wire the worker's model stream into the parent's live display: `ModelClient` only streams when
  `on_stream` is set, so the worker ran unstreamed and its reasoning and response progress never
  reached the CLI. Delegations now reuse the parent's stream preview.
- Make `/worker reset` finish the worker runtime it discards: stop and clean up its background
  jobs, remove a disk-only worker after the parent is resumed, and keep the live worker reachable
  with an actionable error if its snapshot cannot be deleted. This prevents orphaned processes and
  prevents a reported reset from silently restoring the old context on the next delegation.
- Ignore `/resend` during an automatic retry countdown, when no model request is in flight, and
  preserve a resend that races the start of that wait as a retry instead of cancelling the turn.
- Expire a worker in the same retention sweep as its expired parent regardless of directory scan
  order, so a fresh subordinate snapshot cannot survive as a hidden orphan.
- Reject non-integer or non-positive `Delegate.max_steps` values at the tool boundary instead of
  running an empty worker turn with an invalid budget.
- Estimate request tokens from UTF-8 bytes instead of characters (4 bytes/token), so CJK-heavy
  sessions are no longer undercounted about 3x: the status bar could show 100% while the next request
  was still estimated under budget and auto-compaction never fired. ASCII payloads estimate exactly
  as before. The tool-output trimmer keeps its chars/4 measure, and a last line of defense forces
  compaction when the previous request filled >=99% of its budget even if the estimate still fits.
  Compaction clears the recorded last-* usage (the compaction request's own fill would otherwise be
  mistaken for a full ordinary context and double-compact the just-shrunk history); the status bar
  falls back to the local estimate until the next ordinary request reports real usage.
- The delegation finish block's root line is now a pure closing divider `[worker] ◀` for both
  `Delegate` send and reset: the action name no longer crowds the boundary, and the details — the
  steps/elapsed/files summary or the reset notice — live in the child lines.
- Worker mid-turn text no longer repeats in the TUI: the worker's model stream
  now forwards to the parent's live display with `output_done` downgraded to a
  preview clear, because the worker's own output already lands in the parent
  scrollback and the parent loop's promote would write it a second time (the
  promoted-text marker is consumed only by the parent's own agent output path).
  Final reports and non-TUI output are untouched.


## 0.20.0 - 2026-08-03

### Fixed
- Show the thinking preview on Responses hosts that stream the raw reasoning chain rather than a
  summary. Only `response.reasoning_summary_text.delta` was recognized, so a provider that emits
  `response.reasoning_text.delta` — DeepSeek documents that it generates no summary at all — ran a
  high-effort step with nothing on screen until the answer arrived. Stored history was already
  complete; only the live preview was missing.
- Report a generation the provider cut off at the output cap instead of failing the turn with
  `empty final response`. Reasoning counts against `provider.max_tokens` on the Responses and
  Anthropic wires, so a high-effort step could spend the whole budget and return neither text nor a
  tool call; the error now names the cap, the tokens spent, and how much of that was reasoning. A
  truncation that still produced text keeps its partial answer. The failure is deterministic and no
  longer consumes a retry.
- Treat `finish_reason=length` on the Chat wire as output truncation only when the reported output
  tokens actually reached the configured cap. OpenAI-compatible providers also return `length` when
  the input exceeds the model's context window; the error now names both `provider.max_tokens` and
  `runtime.max_context_tokens` instead of pushing the output cap blindly.

### Changed
- Default `provider.max_tokens` back to `0`, so Chat and Responses omit the cap and let the provider
  apply its own default instead of sending a hard-coded 16K that some models reject (Claude 3.5
  Haiku on Bedrock, for one, caps at 8K). The Anthropic wire still requires the parameter and sends
  a conservative 8K when unset. The 16K output reserve taken out of the input budget is unchanged.
- Raise the default `runtime.max_context_tokens` from 240K to 256K. Both defaults appear in the
  generated config with a note that they trade against each other and that the context budget is how
  much of a model's window to use, not the window's size.
- Show the context fill in the status bar and `/status` from the provider-reported prompt tokens of
  the last request instead of the local estimate. The estimate still triggers compaction, which
  decides for a request that has not been sent yet; the reported usage describes the one that was.
- Show that fill against the budget the last request was prepared against
  (`session.usage.last_prompt_budget`) instead of recomputing the denominator from the current
  configuration, so `/set provider.max_tokens`, `/set runtime.max_context_tokens`, or a provider
  switch no longer moves the recorded percentage before the next request.


## 0.19.1 - 2026-08-03

### Fixed
- Never empty the tool list to force a live-follow-up acknowledgement. The extra request that
  carried `tools=[]` discarded the cached prefix and moved the request into another cache scope, and
  the model read the missing schemas as a broken tool set: it reported Bash, Edit, Search, and MCP
  as unavailable, pasted patches instead of editing files, and asked the user to restore them. The
  follow-up marker now just asks for a text acknowledgement in the same message as the next tool
  calls, and a tools-only response continues the turn as usual.
- Commit a live follow-up with the marker it was sent with. History stored the bare text while the
  request carried `[Live follow-up received while you were working]`, so the next request replayed
  different bytes at that position and ended the shared cache prefix there. The restored transcript
  hides the marker, so the scrollback still shows what the user typed.
- Commit textual tool-call corrections to history instead of sending them request-locally. What
  reached the provider is now what the next request replays, corrections stack rather than replace
  each other, and an aborted turn keeps the ones it already sent.

### Changed
- Write output for the terminal instead of a markdown renderer: reference local files as bare
  `path:line` rather than as markdown links, and drop banner headings, tables for short answers, and
  paste-back of file contents or command output the user already saw.


## 0.19.0 - 2026-08-02

### Added
- Ship a builtin `minacode-help` skill with an offline manual, troubleshooting guidance, a
  matching-version source inspection fallback, and an idle hint inviting minacode questions.
  Builtin skills use the same discovery and loading path as ordinary skills; user and project
  skills can override them by name.
- Add `max` reasoning effort and map normalized effort levels to each documented provider/model
  family, including OpenAI GPT-5 and o-series generations, Anthropic, DeepSeek, Qwen, Kimi, `Z.AI`,
  OpenRouter, and OpenCode Zen. Unknown providers and future model names retain generic
  pass-through behavior, and `/config` now shows the resolved effort sent to the active model.
- Add a `provider.builtin_tools` option (a list of tables, default empty) appended verbatim to the
  `tools` array of whichever protocol the provider speaks, so a provider's own server-side tools can
  be offered to the model. This is how provider web search is enabled: `{ type = "web_search" }` for
  OpenAI and Qwen on the Responses API, `{ type = "web_search_20250305", name = "web_search" }` for
  Anthropic, `{ type = "web_search", web_search = { enable = "True" } }` for `Z.AI`, and
  `{ type = "openrouter:web_search" }` for OpenRouter. Entries are passed through unchanged after a
  check for a non-empty `type` and against the provider's documented wire. Enabling an active entry
  changes the prompt cache key, and `/config` distinguishes configured entries from the active
  projection. One provider configures search through the request body instead — Qwen Chat's
  `enable_search` — and continues to use `provider.extra_body`.
- Scope known `provider.builtin_tools` entries to their documented request wire. Responses-only
  entries (OpenAI, Qwen) are omitted on Chat or Anthropic, Anthropic server tools only travel over
  Messages, and `Z.AI/Kimi` Chat entries only over Chat. Incompatible entries remain configured and
  become active again after switching back, so a shared provider configuration works across models
  without destructive edits; `/api` and `/config` report when they are inactive. On an active wire,
  known providers still reject unsupported entries (for example Qwen `code_interpreter` or
  Anthropic `web_fetch_*`) before SDK I/O, so approval, file, container, and client-callback
  lifecycles cannot leak through. OpenRouter server tools (`openrouter:web_search`,
  `openrouter:web_fetch`, `openrouter:datetime`) are supported; DeepSeek, Kimi Code, and OpenCode
  activate none. Unknown hosts and future tool shapes on unknown hosts keep generic pass-through.
- Log each provider-side tool call the provider reports
  line, and show it as a running status phase while it happens. The line is written from the parsed
  response, so it appears with streaming on or off.
- Answer a provider's own builtin function calls, so Kimi's `$web_search` (declared as
  `{ type = "builtin_function", function = { name = "$web_search" } }`) completes instead of
  failing as an unknown tool. The declared call is answered with its arguments verbatim, as that
  provider's protocol requires, without confirmation or result storage.
- Resume an Anthropic turn the provider paused mid-search (`stop_reason: "pause_turn"`) by sending
  the message back unchanged, instead of ending the turn on what looks like a complete answer.
  Each resumption counts as one agent step, so it stays bounded by `max_agent_steps`.
- List the sources a provider-side search reported under the answer. Sources are display only: the
  stored answer stays exactly what the model wrote, and nothing extra replays to the provider.

### Fixed
- Prevent a forced live-follow-up acknowledgement from retaining local tool calls returned despite
  tools being disabled, which could leave invalid history and make the next answer look duplicated.
  Provider builtin functions that were still offered remain available.
- Promote completed streamed text before provider-side tool output, so Responses web search and
  Anthropic server-tool activity no longer make the answer preview disappear before final output.
- Publish only the text written after a provider-side tool instead of repeating the promoted
  opening: a search runs inside one response, so the model keeps writing after it and the answer
  previously appeared twice in the transcript.
- Keep token estimation working when a configured `provider.builtin_tools` entry is unsupported on
  the active wire. `/status`, the status bar, and resuming a session only measure the payload, and
  raising there took down the frontend over config no request had tried to send; the request that
  would send it still fails with the same error.
- Keep the Anthropic extended-thinking budget under the request's own `max_tokens`, which the API
  requires. With the default `max_tokens = 8192`, `/reason high` and above sent a budget the model
  could not accept, so every request to a pre-4.6 Claude model failed until `max_tokens` was raised.
- Send the resolved reasoning effort on OpenRouter's top-level `reasoning` object, like every other
  reasoning control, so a documented per-model effort scale applies there too.


## 0.18.1 - 2026-07-31

### Changed
- Close each turn with a single full-width gray rule carrying its duration
  (`done in 1m05s ─────…`) instead of the plain `[done in 1m5s]` line. The label sits at the
  left of the rule rather than centered, and a blank line lifts the rule off the answer. It is
  the turn's only horizontal rule: the full-width rule that used to open the answer is gone, so
  a turn no longer shows two rules. The duration reuses the working divider's `elapsed_since`
  format, so the rule reads like the divider's final frame (`5s`, `1m05s`) instead of
  `0m5s` / `1m5s`.


## 0.18.0 - 2026-07-31

### Added
- Add test-only OpenAI behavior emulation for Chat Completions and Responses, including implicit
  user/tool breakpoints, exact-prefix cache reads, and cache-write accounting.
- Let `Note` view selected working-state fields, and let `RecallContext` list compacted history
  segments with pagination in addition to retrieving and searching them.
- Gate idle input tips on feature availability (`$skill` only with skills installed, `@server.tool`
  only with an MCP server connected), add `Paste an image path to attach it` and a `/ps lists
  background jobs` tip that appears while a job runs, and re-roll the tip each turn instead of
  pinning one for the whole session.
- Let `Shift-Tab` reverse-cycle the offered next-step chips at the idle prompt, mirroring `Tab`.

### Changed
- Make model context append-only between compactions: remove the rebuilt per-request Memory and
  history-index blocks, retain Note changes as tool history, and emit one complete working-state
  checkpoint when compaction starts a new cache epoch.
- Record session start and resume times in the user's local time with an explicit numeric timezone
  offset. Resume is now a durable user-role lifecycle event shared by Chat Completions and
  Responses; old snapshots migrate through one complete state checkpoint.
- Show provider-reported cache-write tokens alongside cache reads in `/status`.

### Fixed
- Keep Ctrl-C silent at an idle prompt: it clears a draft when present and otherwise does nothing,
  while an actual in-flight request interruption still reports `Cancelled`.
- Keep compaction, migrated-state, and resume lifecycle checkpoints out of resumed transcripts;
  they remain available to the model without exposing internal context bookkeeping in the CLI,
  and a checkpoint-only resume still confirms which session was restored.
- Treat strict-schema nulls, empty selector arrays, and irrelevant default arguments as omitted in
  `Note` and `RecallContext`, including `Note`'s user-facing call summary.
- Show empty `Note` goal and check updates as explicit clears instead of rendering them as `{}`.
- Keep exactly one blank line between assistant progress and tool calls, and between consecutive
  tool calls, without splitting a tool's header from its result.
- Keep large stale code indexes off the interactive startup path, so repository scanning and
  re-parsing cannot delay the first text a user types. Existing availability is read cheaply at
  startup; bounded freshness checks continue after turns, and large syncs remain explicit.
- Keep a session's name once it is latched from a goal: revising the goal no longer overwrites the
  name, matching how user-set names already behave.


## 0.17.0 - 2026-07-29

### Added
- Name sessions and find them again. Every session takes a name from its opening message, then
  from the agent's goal once there is one, and `/name TEXT` sets your own that nothing overwrites.
- `/sessions` browses saved sessions and re-enters one, with search, ages, and turn counts;
  `/sessions all` widens past the current project. Choosing a session ends the current run and
  starts the next one on it.
- `--resume` accepts a name or a uid prefix, not just a full uid. An ambiguous query lists the
  sessions it matched instead of guessing between them.
- The model can offer 2–3 short next-step prompts after its answer with `NextHints`; they show as
  selectable chips at the idle prompt (Tab cycles, Enter submits), `/hints` toggles them off, and an
  all-`NextHints` batch ends the turn in a single model call so the answer appears once.

### Changed
- Cap model output at 8,192 tokens per request by default instead of leaving compatible providers
  unbounded; set `provider.max_tokens = 0` to use the provider default.
- A successful `NextHints` call prints no call/result log line: its effect shows as chips at the idle
  prompt, so the line was noise. Failed calls still surface their error.

### Fixed
- Keep terminal `NextHints` turns from replaying the same provider response twice, which made the
  next Responses API request fail with a duplicate message ID.
- Stop replaying a streamed answer at the end of a terminal `NextHints` turn. The batch promotes its
  answer into scrollback like any tool batch, but the post-turn emit then printed the same text again.


## 0.16.0 - 2026-07-29

### Added
- Show the latest request's prompt-cache hit ratio live in the status bar, beside the context
  fill as `ctx 23% · cache 98%`, refreshing with each model response so a drop in prefix reuse
  is visible without running `/status`. The ratio stays hidden until the first request.

### Changed
- Declutter the status bar. The cache ratio folds into the context segment instead of taking its
  own field, and the `step N/M` counter now appears only once the turn reaches the final fifth of
  `max_agent_steps`, since a count like `step 1/200` carries no information
  far from the cap and only matters as the turn approaches the cutoff that ends it.
- Smooth and lighten the working divider. Its comet head advanced 6.8 cells between redraws, more
  than the width of its own glow, so the motion read as a dash blinking at scattered positions; the
  animation now runs on a 30fps ticker while the running region is up, at one cell per frame, and
  fades between cells so a late frame does not snap. The head is a softer cyan fading into a muted
  rule instead of bold bright cyan over the terminal's default gray.
- Lighten the status bar. Its working sweep is a softer crest over a quieter gradient, quantized
  into bands so neighbouring cells share a color: the terminal receives about a third of the escape
  sequences per frame and the set of styles stays bounded instead of growing for the life of the
  process. The sweep now follows the theme, so a light terminal gets a dark crest rather than a
  washed-out bright one, and the idle line sits a shade below full white.

### Fixed
- Keep a streamed response's promotion below the live follow-up it answers. Follow-ups reach
  scrollback only once the request that carried them returns, so promoting mid-stream printed the
  answer above the message that prompted it.
- Count Anthropic's cache tokens in the prompt total. `input_tokens` excludes what was read from or
  written to the cache, so a warm request reported a cache ratio far above 100% and a token total
  covering only the uncached remainder.
- Promote completed streamed response text from the dim `responding` preview into terminal
  scrollback before tool output begins. Responses and Anthropic use their explicit text/tool block
  boundaries without assuming which arrives first; Chat Completions promotes at its tool-call
  finish boundary.
- Label the working divider `compacting context` during automatic context compaction, then restore
  `working` before the normal model request, instead of presenting a long compaction call as generic
  work while the context meter remains full.


## 0.15.0 - 2026-07-28

### Added
- Report when retention deletes saved sessions, naming the count, the inactivity window, and the
  setting that governs it, instead of removing unrecoverable work silently.

### Changed
- Start roughly four times faster, so a fresh prompt accepts and echoes input immediately instead
  of lagging behind the first characters typed. The Anthropic and OpenAI SDKs cost about 0.8s to
  import and are not needed until the first request; they now load lazily and are warmed in the
  background while the prompt is already accepting input.
- Sweep expired sessions on a background thread. The scan reads every session file's timestamp,
  which is negligible on a local disk but can take seconds on a network-mounted home directory,
  where it previously delayed the prompt.

### Fixed
- Cap the input history file at 512 KB instead of letting it grow for the life of the install.
  prompt-toolkit only appends to it, so every line ever typed was kept. The newest entries are
  retained and older ones dropped at an entry boundary, so recall keeps working and the file stays
  loadable.


## 0.14.1 - 2026-07-28

### Added
- Add a `ViewImage` tool that lets the agent proactively inspect local PNG, JPEG, WebP, and single-frame GIF files through the active model's image input, with confirmation for paths outside the workspace and durable provider-neutral replay across Chat Completions, Responses, and Anthropic Messages.

### Changed
- Drop the per-request response-language reminder added in 0.14.0 and state the contract once, in the system prompt. The reminder sat immediately before the user's request as a block of English prose, which reinforced the English drift it was meant to prevent; every visible message and reasoning step must use the dominant language of the user's recent substantive messages from its first token, without translating at the end or switching after tool results.
- Reduce fixed model-context overhead by consolidating repeated system instructions and removing tool signatures and redundant examples already expressed by each tool's JSON Schema, while retaining concise system guidance for tool selection and lifecycle. Tool names, parameters, and execution behavior remain unchanged. Keep visible model output concise by default without limiting detail when requested or necessary.

### Fixed
- Recover up to five times when a model prints a known tool's `<invoke>` markup as final text: discard each malformed response, clear its live preview, and retry with a request-local native-call correction. A sixth textual call stops without execution, session-history pollution, or a misleading done marker.
- Let Edit safely relocate a stale anchor when the same line hash is unique across the file and moved by at most 50 lines; ambiguous, distant, and content-changing edits remain rejected.
- Accept a model's harmless duplicate of Edit's top-level path inside an operation while continuing to reject conflicting nested paths and other unexpected fields.


## 0.14.0 - 2026-07-27

### Changed
- Keep agent action within the phase the user actually requested: preparation, investigation, and plans no longer imply permission to implement, and live follow-ups can pause or narrow work immediately. Calibrate reasoning depth to task risk so routine, reversible work proceeds once the next step is clear while ambiguous or high-risk decisions retain deeper analysis.
- Preserve Chat reasoning in session history while replaying only the history each provider documents: full preserved thinking where required or explicitly enabled, tool-call reasoning within active tool loops for providers that clear older thinking, and DeepSeek tool-call reasoning across later requests. Context and compaction estimates now follow the effective Chat, Responses, or Anthropic wire payload instead of counting normalized fields that will not be sent.
- Add a generic 10-minute `provider.response_timeout` hard limit across streaming and non-streaming model calls, separate from the 120-second transport inactivity timeout. The hard limit closes the active request without automatic retries; set it to `0` to disable it.

### Fixed
- Reinforce the user's response language at the latest-user request boundary on every model step, including visible reasoning and progress, without rewriting stored session history.
- Preserve OpenRouter's `reasoning`, `reasoning_content`, and structured `reasoning_details` in both streaming and non-streaming Chat responses, and retain nested `thinking.keep` or `thinking.clear_thinking` settings when minacode adds its managed thinking mode.
- Allow `Edit create` in an existing directory outside the workspace while still refusing to create missing external parent directories implicitly. The error now tells the agent to create such a directory with an approved `Bash mkdir`, and Bash's tool description clarifies that commands start in the workspace rather than being confined to it.
- Move follow-ups already sent in the active request above the working divider while retaining them internally for safe retry, keep only unsent input in the queue region, and let recalled-input retries return to the normal `retrying`, `thinking`, and `responding` states instead of leaving a stale `revising queued input` label.


## 0.13.0 - 2026-07-26

### Added
- Add top-level `minacode update` and `minacode upgrade` commands that check PyPI and use the detected installer (`uv tool`, `pipx`, or `pip`) when an upgrade is available; startup hints now show the same command.
- Stream reasoning and answer text by default over OpenAI-compatible Chat Completions, OpenAI Responses, and Anthropic Messages. The running TUI now distinguishes `thinking` from `responding` while preserving the completed Rich transcript, tool-call replay, usage accounting, cancellation, and retry behavior.
- Add the generic `provider.stream` setting, enabled by default and switchable for the current session with `/set provider.stream on|off`, so compatible endpoints that reject streaming or Chat `stream_options` retain a non-streaming path without provider specialization.
- Accept local image paths directly in the interactive prompt, render recognized files as editable inline labels, preserve them across queued follow-ups and resumed sessions, and send the corresponding standard image content through OpenAI-compatible Chat, OpenAI Responses, and Anthropic Messages without provider- or model-name specialization.
- Allow the generic `provider.image_input` setting to force or disable image input, and learn support conservatively from successful requests or explicit modality errors so later known-unsupported submissions keep their draft.
- Add `/api` to select or set the request protocol during a session, and confirm it as a step in the `/provider` and `/model` selection chains. An endpoint serving several model families rarely serves them all over one protocol, and an OpenAI-compatible `/models` listing does not say which serves what, so a discovered model could be selected and then rejected as unsupported with no in-session way to change the wire. The reply names the protocol that took effect rather than echoing `auto` back.
- Support OpenAI's Responses protocol with `provider.api = "responses"` (also inferred from a `/responses` URL), including standardized reasoning effort, flattened function tools, tool-result round trips, cached-token usage, stateless requests, and replay of opaque reasoning items across turns.
- Document provider setup alongside the rest of the configuration, keeping the user-facing guide focused on settings rather than internal compatibility profiles.

### Changed
- Render `/help` as structured Rich Markdown in interactive terminals while retaining a clean plain-text fallback for redirected and non-TTY output.
- Keep long-running model requests visually neutral instead of turning the status bar red or prompting `/resend` based only on elapsed time; real retries and their causes remain visible.
- Require exposed reasoning and thinking summaries to follow the user's current language, alongside progress updates and final answers.
- Consolidate image recognition, asset storage, protocol payloads, token estimates, and learned capability into one session-owned `ImageInputs` component instead of module-level helpers and Session forwarding methods.
- Expand CLI and command validation coverage, remove an import-order dependency from resume tests, and replace fixed integration-test waits with event-driven synchronization; the full suite now finishes substantially faster while retaining real tmux, subprocess, and signal coverage.
- Split the oversized tool test module into focused core, edit, and Bash/Job suites, and expand shared validation, strict-schema, optional-capability, and background-job coverage.
- Add Pyright to CI and tighten internal annotations around tool arguments, lifecycle resources, MCP operations, and validated dynamic input while preserving `Any` at JSON and third-party SDK boundaries where the value is intentionally open-ended.
- Consolidate the small protocol-adaptation helpers into `provider_compat`, removing a thin module boundary while keeping provider-specific behavior isolated.
- Split the terminal frontend into focused `loop`, `tui`, and `render` modules without adding forwarding layers or changing behavior.
- Keep up to three lines from each completed Bash output stream in the transcript, with `Ctrl-O` offering a larger 24-line preview for recent commands.
- Replace wildcard imports between minacode modules with explicit imports, and have Ruff reject any future `import *` usage.
- Make `/status` context and prompt-cache usage immediately readable with compact progress bars, token counts, and percentages, while retaining its Rich table and hiding empty detail.
- Lower the default provider request timeout from 180 seconds to 120 seconds; explicitly configured values are unchanged.
- Increase transient model retries from two to five, and show attempts with concise reasons in the running TUI, such as `retrying 2/6 · timeout`, then keep `attempt 2/6` visible while the replacement request continues.
- Resolve explicit settings and necessary provider compatibility overrides once into a typed request policy, keeping the default OpenAI-compatible path generic and protocol request builders independent from host-profile storage. Domain overrides match real subdomains, and OpenCode routing uses broad Claude, Qwen, and GPT families because its single base URL multiplexes different wire protocols by model.
- Detect OpenAI reasoning through the `o` and `gpt-5` model families instead of enumerating releases. Aliyun endpoints under `aliyuncs.com` use `reasoning_effort` only for the documented Qwen3.8 family, including `none` for `/reason off`, so existing `chat_reasoning = "auto"` configurations work without per-model overrides.
- Stop imposing the obsolete 32K output cap on DeepSeek; current models use the server-side default unless `provider.max_tokens` is explicitly configured.
- Raise the normalized `minimal` manual-thinking budget to the provider-supported 1,024-token floor instead of sending an invalid 256-token Anthropic budget.
- Add documented compatibility overrides for Kimi and `Z.AI` across their international and China endpoints. Kimi Code remains distinct from the open platform; both `Z.AI` regions share GLM-5.2+ `reasoning_effort`, Kimi keeps its documented `prompt_cache_key`, and `Z.AI` relies on automatic context caching.

### Fixed
- Prevent models from narrating assumed tool failures and issuing speculative retries before minacode has executed their pending calls by making the tool-result boundary explicit in the system prompt.
- Clear the transient thinking preview before printing `Cancelled`, so interrupted reasoning does not remain in terminal scrollback. Protocol-required reasoning data is still retained in the session.
- Preserve image references when the simple CLI combines resumed queued inputs; joining their text previously left internal image markers without attachments and crashed before dispatch.
- Reject an ambiguous streamed Chat tool-call fragment when a compatibility endpoint omits both `index` and `id`, instead of silently appending its arguments to the wrong parallel tool call.
- Keep configured `temperature` on unversioned Anthropic aliases when no thinking mode was inferred, and report a clean CLI error if `update`/`upgrade` cannot launch its detected package manager.
- Omit the optional Responses `reasoning` object for documented non-reasoning models such as OpenAI GPT-4.1; it supports the Responses endpoint but rejects reasoning controls, so both the default effort and `/reason off` now produce a valid request.
- Keep streamed Chat tool calls distinct when a compatible endpoint omits their indexes, and treat a repeated function name as the complete name instead of concatenating it into an unknown tool.
- Return partial Responses output when a streamed response ends as `incomplete`, matching the non-streaming path, while rejecting genuinely `failed` responses consistently on both paths.
- Keep automatic and manual compaction output out of the live `responding` preview; only the user-facing model request streams into the TUI.
- Learn image support only from requests that actually transmit images and resolve to an eligible 400, 415, or 422 response, preserving permission and unrelated provider errors; omit image-tile estimates when historical images are sent as labels.
- Keep internal image-capability state out of the prompt, and render actionable image-input errors in their own TUI row instead of exposing the newline as `^J` inside the editable input. Text-only schema rejections such as `unknown variant image_url, expected text` are recognized explicitly and name the active provider/model.
- Render Edit diff previews as solid red and green bands across every visual row, including line-number gutters and wrapped continuations, instead of dropping all padding whenever one changed line exceeded the terminal width.
- Send each known Claude generation the thinking configuration it accepts. Extended thinking (`thinking.type = "enabled"` with `budget_tokens`) is rejected with a 400 from Claude 4.7 onward, so those models and the 4.6 generation now use adaptive thinking with `output_config.effort`, while Claude 4.5 and earlier keep their token budget; Opus 4.5 also receives its documented effort field. Unversioned gateway aliases remain unconfigured rather than being guessed as current-generation models. `/reason off` disables thinking where that is allowed and is omitted on the always-thinking families, which reject it.
- Echo Anthropic assistant turns back verbatim, thinking blocks and signatures included, as the Messages API requires for multi-turn and tool-use conversations; they were previously rebuilt from text and tool calls.
- Route OpenCode's GPT models to their documented Responses endpoint, alongside the existing Claude and Qwen routing to Messages.
- Apply the resolved provider policy to Responses requests too: reasoning effort uses the active protocol's documented mapping, GPT-5.1+ Responses models receive `none` for `/reason off`, unsupported off settings report an error instead of silently using the model default, and `temperature` is omitted for OpenAI reasoning models that reject it. Sibling chat models such as `gpt-4o` keep their sampling control.
- Accept every reasoning wire format `auto` can select as an explicit `chat_reasoning` value, so gateways and unrecognized model names keep a manual override; `thinking_toggle`, `thinking_effort`, and `mandatory_thinking` were previously resolvable but rejected by config validation.
- Avoid double-counting visible assistant text and raw ciphertext/signature bytes in replayed provider items, while retaining readable Responses summaries and Anthropic thinking in the context estimate.
- Drop saved reasoning items that carry no encrypted payload or readable summary instead of replaying an empty shell that a stateless request cannot resolve.
- Omit `temperature` from Anthropic requests while thinking is enabled, which the Messages API rejects.
- Preserve the CLI transcript after closing `/diff` by using the terminal's alternate screen; when tmux has alternate-screen support disabled, render the diff inline instead. The probe now reads the resolved window option, so the usual global `set -wg alternate-screen off` is detected and not just a per-window override.
- Restore both cache scopes in `/status`: the visual bar is now explicitly labeled `last`, while `last` and `session` each show cached tokens, prompt tokens, and hit rate.

## 0.12.0 - 2026-07-21

### Changed
- Ctrl-C while the agent runs now distinguishes a *retract* from an *interrupt*. If the agent has not produced any output yet, the turn is retracted — the message is discarded and leaves no trace in the model context or the persisted session (the input history still recalls it via Ctrl-P), as if it was never sent. Once the agent has spoken or called a tool, the partial turn stands and an interrupt marker is appended (with a cancelled result for any tool call the interrupt left unanswered), so the context stays valid and the model knows the turn ended early.
- Fold completed Bash output into a quiet gray row instead of leaving its live preview in scrollback. `Ctrl-O` opens a newest-first browser for the ten most recent Bash previews, including persisted history after resume; select with `j`/`k` or arrows, open with `Enter`, return with `Esc`, and close with `Ctrl-O` or `q`. Blank rows separate live output from the working divider and each viewer's subdued labeled rule from scrollback. Full results remain stored under their `tr.N` keys.

### Fixed
- Background jobs (`Job(start)`) now capture every stage of a compound command such as `configure && make && pytest`; previously only the final stage was logged and earlier output leaked to the terminal.
- Opening the external editor no longer truncates a draft at a git-style scissors line you typed yourself — only the reference context minacode appends below its own marker is stripped.


## 0.11.0 - 2026-07-20

### Added
- Ctrl-X Ctrl-E (and Ctrl-G) now opens the external editor with the agent's most recent reply appended below a git-style scissors line, so you can read what you are answering while you compose; everything from the scissors line down is stripped before the message is sent. Long replies are capped to their most recent lines.
- Show a placeholder tip in the idle input while it is empty, picked at random for the session from a few shortcuts (`Ctrl-X Ctrl-E opens $EDITOR`, `Type / for commands`, `Ctrl-U clears the line`) so they stay discoverable without cluttering the prompt; it disappears as soon as you start typing and gives way to the queue hints while the agent runs.

### Changed
- Renamed the project from `nanocode` to `minacode`: the package and import (`import minacode`), the `minacode` console script and `python -m minacode`, and the PyPI distribution (`minacode`, formerly `nanocode-cli`). The data dir moved from `~/.nanocode` to `~/.minacode`; when the new directory is absent the old one is still read, so existing sessions, skills, and config keep working without a migration step.
- Split the single `nanocode.py` module into a `minacode` package of focused submodules — `base`, `session`, `skill`, `mcp`, `tools`, `engine`, `tui` — plus a `__main__` entry module (so `python -m minacode` now works alongside the `minacode` console script), all re-exported through `minacode/__init__.py` so `import minacode` keeps exposing the same namespace as before. Module-internal helpers (`_read_and_release`, `_validate_edit_target`, `_resolved_tool_schemas`) are underscore-prefixed and gathered at the bottom of `tools.py`. Behavior, the CLI entry point, and the public API are otherwise unchanged; this reorganizes the source so it is easier to navigate and to trim optional features later.
- Ask previews now ask for concrete graphic content (snippets, directory trees, file shapes) instead of restating the choice label, with the built-in example updated to match.

### Fixed
- Run background job commands directly under `bash -lc` instead of `exec {command}`. The `exec` prefix failed for shell builtins and compound commands (`cd dir && cmd`) with `exec: cd: not found`; `start_new_session` already makes the shell the process-group leader, so `killpg` still reaches the command and its children.


## 0.10.0 - 2026-07-19

### Added
- Clear the whole input line with `Ctrl-U`, in the idle prompt, the follow-up editor, and approval prompts alike. `Ctrl-C` keeps its existing meanings, including interrupting a running turn, so clearing a draft never competes with stopping the agent.
- Replay the diff each `Edit` made when a session is resumed, instead of only the call line. Long diffs are trimmed to a readable window with a pointer to `/diff`.
- Add a `provider.extra_body` option (a JSON object, default empty) merged verbatim into the outgoing chat request's `extra_body`, so provider-specific extensions reach the wire without nanocode knowing about them. This is how a server-side built-in capability such as Qianwen/DashScope web search is enabled (`{"enable_search": true, "search_options": {...}}` against `https://dashscope.aliyuncs.com/compatible-mode/v1`). nanocode's own reasoning fields are layered on top, so they stay authoritative on key conflicts, and the configured value is surfaced in `/config`.

### Changed
- Let `Ctrl-C` discard a draft in the follow-up editor. It previously interrupted the turn and left the draft in place, so there was no way to clear a half-typed follow-up while the agent worked. With the editor empty it still interrupts, which is exactly when the `Ctrl-C interrupts` hint is shown.
- Apply the `/diff` snapshot size limit to each file snapshot rather than to the before-and-after pair. Snapshots are stored once per unique content, so the pair no longer costs twice a file's size, and the old test held the ceiling at half the file size it could afford — files up to roughly 1 MB are now tracked.
- Store sessions per project under `<data_dir>/projects/<project>/`, each with its own `latest` pointer, instead of a single flat `<data_dir>/sessions/` directory shared by every project. Resolving this project's latest session is now a pointer read rather than a scan that opens every stored session, and a project directory is pruned once its last session expires.
- Scope `--resume latest` and `--resume last` to the current project. They previously resolved a single global pointer and could resume a session belonging to a different directory; they now behave like `-c`.
- Begin each session log with a header line recording the format version, UID, working directory, and creation time. The version gate turns an unreadable log into a clear error instead of a misparse, and the log describes itself when read by hand.
- Store the file snapshots behind `/diff` by content hash instead of inline in every edit record. Editing one file repeatedly stored each version twice, once as an edit's `after` and again as the next edit's `before`; each version is now written to the log once. Past 100 edits, where every save rewrites the whole retained window, a save rewrote every snapshot again — it now rewrites only the references.

### Fixed
- Persist the session immediately after `/compact`. The compacted history lived only in memory until the next turn, so leaving the session right after compacting resumed from the pre-compaction log.
- Recompute the context percentage when a session is resumed. The value is derived rather than persisted, so the status bar read `ctx 0%` on a restored session until its first turn — a session actually sitting at 100% looked empty.
- Summarize the work that followed the current request during `/compact`, not just the conversation before it. One request can drive dozens of tool calls, and keeping that tail whole left the context nearly as large as it started — compacting a 93-message session summarized 47 messages holding 101k characters while keeping 46 messages holding 209k, so the context stayed at 43%.
- Show one diff per file in `/diff` when a file's edits are only partly covered by stored snapshots, which happens once a file grows past the snapshot size limit mid-session. The snapshot-derived diff and the reconstructed one were both emitted, repeating the file's changes under two headers.
- Isolate `HOME` in the test suite. Tests that built a config without an explicit `paths.data_dir` and then saved a session wrote into the developer's real `~/.nanocode`.
- Describe `Ctrl-C` in the running follow-up hint as interrupting the turn rather than "sending immediately". `Ctrl-C` interrupts the current task and keeps any draft in the editor; it does not submit the draft, so the previous hint advertised an action that does not exist.

### Removed
- Drop reading of pre-existing session files. Sessions written by earlier versions are not migrated and are no longer loadable; `<data_dir>/sessions/` can be deleted. This also removes the recovery of edit diffs from legacy `Edit` tool records and the tolerance for retired cache-prefix state keys.


## 0.9.11 - 2026-07-19

### Fixed
- Discover `auto_connect` MCP servers in the background at startup, so an unreachable server no longer holds up the prompt for the discovery timeout.

### Removed
- Remove the undocumented `runtime.max_steps` configuration alias; set `runtime.max_agent_steps` instead.


## 0.9.10 - 2026-07-18

### Added
- Add `g`/`G` jumps to the top/bottom in the `/diff` viewer and interactive selectors, matching the `less` pager convention.
- Add an interactive `/mcp` connection manager and per-server `auto_connect` configuration for explicit startup connections.

### Changed
- Replace the in-flight model retry keybinding with `/resend` in the running follow-up input, and show a `/resend` hint during long requests.
- Open the current input in `$VISUAL`/`$EDITOR` with `Ctrl-X Ctrl-E` or `Ctrl-G`; a lone `Ctrl-X` no longer opens the editor.
- Make `Ctrl-P` mirror the Up arrow when recalling the latest queued message for editing.
- Connect MCP servers on demand through targeted mentions or `/mcp connect NAME`, keeping disconnected servers entirely out of model context. Connecting handles OAuth authorization when required; disconnecting unloads the server and clears its saved OAuth authentication.
- Let `/mcp connect` accept multiple server names, connect them concurrently, and complete each successive server argument.
- Align `/mcp` status columns and add compact connection-state markers for faster scanning.
- Render multi-server connection results as a compact vertical list instead of one wrapped paragraph.
- Color a consistent solid-circle MCP status marker green when connected, yellow when disconnected, red on error, and dim when skipped.
- Show the number of connected MCP servers in the `/status` context row.
- Make each selection in `/mcp` toggle that server in place, showing connection progress without closing the selector, and limit `/mcp tools` listings and completion to connected servers.

### Removed
- Remove the unreachable non-TUI `Ctrl-\` model-request retry; interactive retries use `/resend`, while transient errors still retry automatically.
- Remove `/debug` cache-prefix diagnostics and persisted prefix fingerprints; prompt caching and `/status` cache-hit metrics remain unchanged.
- Remove startup tips and the built-in `nanocode-help` skill; `/help` and project/user skills remain available.
- Remove the `--mcp` per-run selector and per-server `enabled` behavior; comment out unwanted server sections instead. Legacy `enabled` keys are ignored.

### Fixed
- Retry OpenAI and Anthropic connection/timeout failures, retryable client statuses, and every provider `5xx` response.
- Bound MCP calls by timeout, recreate failed async loops, and close the MCP loop safely during shutdown.
- Keep concurrent MCP discovery status accurate, serialize OAuth authorization in the manager, and expose resource-only servers through `@server` mentions.
- Let explicit OAuth MCP connections validate cached credentials and reauthorize interactively when the server rejects them.
- Treat redirects to paths that merely start with `/dev/null` as writes requiring confirmation; only the exact device remains auto-approved.
- Prevent the plain CLI Bash live preview from accessing a nonexistent command-loop reference.


## 0.9.9 - 2026-07-16

### Added
- Show a one-line notice at startup when a newer version is available on PyPI, pointing to `uv tool upgrade nanocode-cli`. The update check stays cached and rate-limited to once per 24h, and never blocks startup.

### Fixed
- README pointed at a `nanocode upgrade` command that no longer exists; the upgrade instructions now use `uv tool upgrade nanocode-cli`.


## 0.9.8 - 2026-07-16

### Added
- `Ctrl-X` at the input prompt opens the current input in `$VISUAL`/`$EDITOR` (falling back to vim) and loads the edited text back; a non-zero exit or a failed launch leaves the input untouched.


## 0.9.7 - 2026-07-16

### Added
- Resume this project's latest session with `-c` (also `--last`, `--latest`), matched by working directory. Mutually exclusive with `--resume`, which still takes a UID or resolves the most recent session across all projects.

### Changed
- Rebuild the interactive REPL around a single persistent prompt-toolkit application: live activity, input, approval prompts, selectors, the `/diff` viewer, and the status bar now share one app, while completed output prints above it into native terminal scrollback.
- Define `Ctrl-C` uniformly across that app: cancel an approval prompt, clear the current input at an idle prompt, or interrupt a running turn. Exit stays on `Ctrl-D` at an empty prompt and `/exit`.

## 0.9.6 - 2026-07-14

### Changed
- Revert unified diff background fill: the live `/diff` viewer spans the pane width, while scrollback output keeps its natural width.

## 0.9.5 - 2026-07-14

### Changed
- Disable Rich Markdown hyperlinks so OSC 8 terminal escape sequences don't leak as visible text.
- Strip Markdown link URLs from assistant output for cleaner scrollback; revert and re-apply with narrower scope.
- Defensively strip unknown terminal escapes from assistant output and add a tip about hyperlink behavior.
- Update the system prompt to note that Markdown links won't render as hyperlinks in this terminal.

### Fixed
- Prevent OSC 8 payload from leaking as visible text in assistant Markdown output.

## 0.9.4 - 2026-07-14

### Added
- Auto-promote long-running Bash commands to background jobs after a configurable timeout.

### Changed
- Show sub-second precision in the Bash live-preview `running…` label.
- Color the `·N` batch counter gray via `LogLine.meta` instead of syntax-highlighted arguments.
- Pad diff backgrounds to pane width everywhere for solid Edit previews and a full-width live `/diff` viewer.
- Add breathing room to queued-message flushes so they match interactive echo spacing.

### Fixed
- Size diff background bands to the width after the outer log prefix so indented diffs render cleanly.
- Preserve background-colored padding when stripping Rich's line-fill whitespace on pane resize.

## 0.9.3 - 2026-07-13

### Changed
- Unify the live input prompt prefix to `>` and historical/queued user message prefix to `•`, extracting both as `UiPrinter` constants.
- Add a `Theme.user.log` color key with a muted desert-orange palette and resolve it through `UiPrinter.user_log_style()`.
- Render resumed user messages with a `•` prefix and theme-aware orange text, add a blank line above each user message, and drop the `user:` role label.
- Render resumed assistant messages without a role label or prefix.
- Keep nanocode's interactive theme active when the parent environment exports `NO_COLOR`; redirected and headless output remains plain.
- Add a separate `replay_prefix` to `read_input` so the main user message is echoed with `•` while the live prompt stays `>`.
- Drop the gray `inflight` styling from queued follow-up messages so they keep a consistent user color while pending.
- Update the system prompt to first acknowledge or briefly answer follow-ups before carrying out the request.

## 0.9.2 - 2026-07-13

### Added
- Add `/diff`, a read-only viewer for edits made by nanocode. It shows the latest user round and the overall net session diff in `Latest` and `Session` tabs, supports keyboard navigation and paging, and persists edit snapshots across `--resume`.
- Add a standalone animated progress row for manual `/compact` operations while keeping the normal status line visible.
- Show a bounded Bash stdout/stderr preview in finished tool summaries when no live preview was already kept visible.
- Add light-terminal theme support with automatic `COLORFGBG` detection and a `runtime.theme` override.

### Changed
- Use recursive internal layout boxes for turn hierarchy both live and after resume: user and final-assistant messages stay at column zero, intermediate-assistant messages and tool calls use two spaces, and tool details use four. Restored role labels share their message indentation, with a blank separator between turns.
- Add two-level hierarchy to CLI tool logs: indented tool calls are root events, approvals/output/errors/stored results use dim tree guides, Bash commands use a background-neutral GitHub Dark syntax palette, commands are shown once, compact tools remain single-line leaves, and flushed follow-ups use a `nano+` prompt.
- Replace the `--debug`/`runtime.debug` mode and `/debug on|off` toggle with an always-on, read-only `/debug` report. It keeps only the latest three cache-prefix mismatch records in memory, including changed region hashes and sizes, without retaining raw prompt content.
- Replace blank Enter as the queued-input send-now shortcut with Ctrl-C. Enter queues a follow-up for the next model request; when follow-ups are queued, Ctrl-C interrupts the active request so they can be sent immediately. Queue guidance now appears as a contextual `+>` placeholder and disappears while typing.
- Remove the synthesized FILE STATE context projection. `Read` and `Edit` outputs now remain as bounded, recallable conversation messages, and `/context` shows only Environment and Memory.
- Show each Bash command once before execution, keep live output visible without repeating the command, and use a compact dimmed `stored tr.N` result marker after live runs.
- Render changed diff code with equal-width saturated dark green/red backgrounds while leaving line-number gutters and context rows unfilled.
- Keep multiline queue pastes as one message; Up recalls the newest queued follow-up for editing or deletion before the model claims it.
- Render `/ps` as a Markdown table and print resume commands on their own line for easier copying.
- Show per-file addition/deletion counts in `/diff`, restore the previous CLI view after closing it, and syntax-highlight non-Bash tool arguments as well as Bash and Job commands.
- Refine the agent prompt around read-first engineering judgment, concise progress updates, review behavior, follow-up responsiveness, and using background jobs for potentially long-running work.

### Fixed
- Keep transient approval state (`approval required` and `[Y/n or reason]`) out of terminal scrollback after a tool decision.
- Follow edited files across unambiguous Bash moves so `/diff` reports their final paths and logical net changes.
- Prevent transient working dividers from leaking into CLI history during Bash previews and approval handoffs.
- Prioritize queued follow-ups when building the next model request.
- Keep Bash preview colors consistent, preserve literal closing-tag text, show bounded output when no live frame is available, and avoid repeating commands or output around live runs and failures.
- Coalesce capped fallback edits into one `/diff` entry per file, count only real hunk changes, and report `No changes` when a round has no net effect.
- Reject directory paths passed to `Edit` with a tool error instead of crashing during edit planning.
- Persist the safe prefix of an active turn before each model request so completed messages and tool calls survive interruption and `--resume`.
- Drain background-job output continuously so pipe buffers cannot deadlock verbose commands, refresh completed job state before capacity and `/ps` checks, and keep bounded output tails correct for small limits.
- Clip Bash previews and status lines by terminal display width, preventing CJK and emoji output from wrapping unexpectedly and desynchronizing live rendering.
- Keep assistant tool-call messages together with their tool results when compacting context, preventing invalid orphaned `tool` messages from reaching model APIs.
- Correct dark-terminal detection for ANSI bright-black backgrounds and keep the status line stable during manual compaction.
- Stop dropping files with oversized edit snapshots from the `/diff` Session view; fall back to the recorded per-turn diffs so the file still appears.
- Raise `TurnDiff.SNAPSHOT_CHAR_LIMIT` from 200KB to 1MB so typical large source files (including nanocode.py itself) keep their before/after snapshots and render as one clean unified diff instead of the concatenated per-Edit fallback.
- Reconstruct legacy `/diff` for oversized-snapshot files by reverse-applying stored per-Edit hunks against the on-disk content; produces one clean unified diff when disk still matches the last tracked edit, otherwise falls back to the raw hunks.
- Close the raw file descriptor if `os.fdopen` fails inside `MCPFileTokenStore.save`, preventing a descriptor leak on token-store write errors.

## 0.9.1 - 2026-07-09

### Added
- Add immediate queued-input flushing while the agent is waiting on a model request. Pressing Enter in the `+>` queue still records text for the next LLM request; pressing blank Enter with newly queued text interrupts the active model request and retries it with that queued input included.

### Fixed
- Harden queued-input flushing so stale SIGINT delivery cannot cancel the whole turn after a model request already returned.
- Avoid needless duplicate retries when the active model request already contains the queued input, prevent repeated blank Enter from stacking retry counts, and clear whitespace-only queue input on Enter.

## 0.9.0 - 2026-07-07

### Added
- Syntax-highlight inline Edit diff previews with Pygments. Added and context lines (the "new" file version) are lexed together as one code block so multiline strings and indentation-sensitive languages highlight correctly; removed lines stay plain diff-red. Degrades gracefully to plain diff coloring when Pygments is unavailable, the file extension is unknown, or the lexer fails.
- Add background jobs via a `Job` tool (`start`/`status`/`wait`/`list`/`kill`). Long-running or non-blocking work — dev servers, watchers, long builds and test suites — runs in its own process group without blocking the agent; output is buffered (capped per stream), drained non-blockingly on `status`, and returned as a tail. Concurrency is capped (`MAX_JOBS`), running jobs surface in the status bar (`jobs N`), the `/status` row, and a new read-only `/ps` command; `kill` sends SIGTERM then SIGKILL to the group. Jobs run until they exit or are killed (no foreground `shell_timeout` cap), and `Job(action="wait")` with no/zero timeout blocks until the process exits.

### Changed

- Rename the interactive `Question` tool to `Ask`; the old `Question` tool name is no longer registered.
- Replace the status-bar `+N` queued-message counter with a live queue region. While the agent works, messages you type sit below the +> input under a dim "── queued" divider with a left→right sweep animation, instead of being echoed into the scrollback log; when the turn flushes them they move up into the log as `+ <text>` lines and the region shrinks (the divider disappears once nothing is queued).
- Cache the Anthropic request's stable `tools`+`system` prefix with a `cache_control` breakpoint on the system block, so each turn no longer reprocesses the system prompt and tool schemas from scratch (Anthropic prompt caching only activates at an explicit breakpoint).
- Strengthen the system prompt for faster convergence: batch independent reads/searches into one parallel request by default, and drive each Bash call to complete in a single pass (chain known steps, split only on genuinely unpredictable dependencies).
- Replace the dedicated `LineCount`, `List`, `Find`, and `Git` tools with Bash-driven equivalents. The model now sees available shell commands near the top of Environment, read-only Bash commands (including safe `git status`/`diff`/`log` style commands) auto-run without confirmation, and mutating shell/git commands still require approval.
- Bash output is no longer erased from the terminal after the command finishes; the live preview output stays in the scrollback history.
- Edit diff previews and approve messages remain visible in the CLI history instead of being transiently cleared.
- Remove the Ctrl-A expanded Edit preview and fixed-height transient preview window. Edit approvals still show the full inline diff preview in the CLI history, with Pygments highlighting preserved.
- Git branch is no longer shown in the environment context sent to the model.
- Removed branch-change detection protection that prevented `git commit` after an external branch switch.

### Fixed
- Close a hole in Bash read-only auto-approval: `&&`/`||` were flattened to spaces and only the first command in a chain was validated, so `git log && rm -rf x` auto-ran without confirmation. Every stage of a `&& || | ; newline` chain is now validated independently, a lone background `&` is rejected, and a `cd` prefix (a benign builtin the model routinely adds) no longer forces a prompt on an otherwise read-only command.
- Follow common sense in the Bash read-only classifier rather than blanket strictness: `sort`, `uniq`, `sed`, and `tree` auto-run (with guards only on their real file-writing forms — `sort -o`, `uniq IN OUT`, `sed -i`, `tree -o`), and the ubiquitous harmless redirections (`2>/dev/null`, `>/dev/null`, `< /dev/null`, `2>&1`, `>&2`) no longer trigger a prompt. Real writes to a file and command substitution still ask.
- Suppress prompt-toolkit's CPR warning in terminals that do not answer cursor position requests by disabling CPR probing for nanocode's prompt applications.
- Stop closed stdin from escaping as an unhandled exception in the queue-input background thread.
- Stable Edit anchors, eliminating spurious "stale anchor" errors. `line_hash` no longer folds the trailing newline into the hash, so a line's anchor stays valid when only its final newline changes (e.g. the last line gaining or losing its `\n`) and Read/Search/Edit anchors now agree with InspectCode's. Edit also numbers lines exactly like Read — both split on `\n` only via a shared `ReadTool.split_lines`, replacing `str.splitlines(True)`, which additionally breaks on `\r`, `\v`, `\f`, `\x1c`–`\x1e`, `\x85`, `\u2028`, `\u2029` and desynced line numbering (and thus anchors) for any file containing those characters.
- Bump `code-symbol-index` to `>=0.3.5`, fixing a tree-sitter range extraction crash that could terminate `nanocode --resume last` with SIGSEGV and leave a core dump during background index refresh, while using the package's validated tree-sitter dependency floor.
- Render Ask choice previews with escaped `\n` sequences expanded into real lines, allow the choice window to use available vertical space above the status bar, and stop repeating the full raw question text when switching to "Type freely...".
- Render intermediate assistant markdown correctly while the `+>` queue prompt is active; Rich ANSI output is now replayed through prompt-toolkit instead of leaking as `?[90m`-style text.
- Move the active-turn elapsed timer into the animated `working` divider; the sweep now scans only the horizontal rule so the label stays readable.
- Show saved tool summaries on `--resume` even when the compacted transcript no longer contains the original assistant tool-call messages.
- Add regression coverage for Ask preview/free-text rendering, whole-second working timers, and restored saved tool summaries.

## 0.8.2 - 2026-07-03

### Fixed
- Auto-submit queued input you already pressed Enter on. While the agent is working, typing in the `+>` queue and pressing Enter records the line into `pending_user_inputs`; if the turn ended before a step consumed it, that already-entered text was pre-filled back into the prompt and sat there waiting for a *second* Enter (and could feel like a very delayed send). Now, in interactive mode, Enter-committed queue input auto-submits as the next turn with no second keypress, while text you were still typing (never Enter'd) is still pre-filled into the prompt for review. Mid-turn injection and the headless combined-submit path are unchanged.

## 0.8.1 - 2026-07-02

### Added
- Add a `nanocode update` (alias `upgrade`) command that upgrades nanocode to the latest PyPI release. It first checks the latest version, reports and exits when already current, then detects how nanocode was installed and runs the matching upgrade command: `uv tool upgrade nanocode-cli` for uv-tool installs, `pipx upgrade nanocode-cli` for pipx, and `python -m pip install --upgrade nanocode-cli` otherwise. Editable/dev installs are detected (via the distribution's `direct_url.json`) and refused with a hint to update the source instead.

## 0.8.0 - 2026-07-01

### Added
- Add Skills: reusable instruction packs discovered from `.nanocode/skills/<name>/SKILL.md` (project) and `~/.nanocode/skills/<name>/SKILL.md` (user; project wins on name clash). Each skill is a Markdown file with `name`/`description` frontmatter and may bundle helper scripts in its folder. A compact `SKILLS` index (name + description) rides the cache-stable request prefix so the model knows what exists, and the full body is pulled into the conversation only on demand — either when the model calls the new `Skill(name)` tool or when the user references a skill inline with `$name` (Tab-completed). A `{skill_dir}` / `${SKILL_DIR}` placeholder in the body expands to the skill's absolute folder path when loaded, so bundled scripts are runnable via `Bash` without hardcoded paths. Repeated `Skill(name)` loads collapse to a one-line pointer (like MCP `describe`), keeping the first full body cached and not re-billing the instructions. A built-in `nanocode-help` skill ships by default (out of the box, no install) that answers questions about nanocode itself — how to use it, its features, and common problems — from a self-contained manual, so it does not read the source per question. The body is an authored manual (concepts, workflows, troubleshooting) plus lists assembled at load time from the same in-code constants the app uses (the `/help` text, each tool's description, the settable config keys), so the prose is rich while the lists cannot drift from the running version; the raw source is named only as a last-resort fallback. A project/user skill of the same name overrides it. Because a built-in is always present, the `SKILLS` section and `Skill` tool ride every request; only a session with its skills explicitly cleared drops back to the prior byte-identical prefix. Installed skills are surfaced in the status bar (`skills N`), the `/status` context row (`skills N`), a read-only `/skills` command, and `/help` now documents the `$skill` inline mention.
- Replace `/memory` with `/context`, a viewer for the model's synthesized context frame — the Environment, Memory (goal, plan, known facts, check, code-index status), and File State sections that wrap the conversation on every request. At an interactive prompt, bare `/context` opens a tabbed viewer (`←/→` or `h/l` switch Environment/Memory/File State, `↑/↓` or `j/k` scroll, `1`–`3` jump, `Esc`/`q` close) with the sections rendered as Markdown tables/headings and a scroll-position indicator; while the agent is working or without a TTY it prints the same content as a static Markdown dump. `/context <path>` shows one in-context file's current anchored lines (matched by exact path, basename, or suffix) inside a fenced block. Unlike the old `/memory`, the Memory section now renders exactly as the model receives it (so it includes `check` and code-index status and omits the transcript-only summary).
- Detect prompt-prefix drift via fingerprinting. The cache-stable request prefix (system prompt + environment + MCP tool index + sorted tool schemas) is fingerprinted (SHA-256) each turn against a baseline pinned to the first one seen; a healthy session keeps a single fingerprint start to finish, while a second one means every token from the change onward is a cache miss that previously failed silently and only surfaced on the bill. `/status` shows a `⚠ prefix churn` warning with the distinct-fingerprint count when more than one is seen, `--debug` writes a unified diff of exactly what changed (`cache-prefix-drift`), and the fingerprints persist across `--resume`.

### Changed
- Track and show the context compaction count in `/status`. `AgentState` gains a persisted `compaction_count` incremented on every compaction path (history, turn, and their fallbacks), surfaced in the `/status` context row and preserved across session save/load.

## 0.7.2 - 2026-06-26

### Added
- Show a short, context-aware tip on startup (a curated set covering sessions, context, model/reasoning, tools, and config). Tips whose feature is unavailable are filtered out (e.g. `/strict` only shows when the provider supports strict tools; MCP tips only when MCP is configured). The line is styled as a muted hint with highlighted `code` spans and can be disabled with `runtime.tips = false` (or `/set runtime.tips off`).
- Add per-property `description` fields to every built-in tool's JSON Schema (`Read`, `LineCount`, `List`, `Find`, `Search`, `InspectCode`, `Edit`, `Bash`, `Git`, `Recall`, `Note`). The argument contract now lives in the schema the model parses natively rather than only in the prose signature, improving tool-call argument accuracy across providers.
- Add a `/strict` command to toggle `provider.strict_tools` for the active provider, reporting when it is enabled but inactive (the provider does not support strict tool calling).
- Add a `provider.strict_tools` option (default `false`, also settable via `/set`) that constrains tool-call arguments to each tool's JSON Schema. When enabled it is only active on hosts whose profile supports strict mode (`api.openai.com`, `api.deepseek.com`) and on the chat path; every other provider is unaffected. Activating it emits a strict-compliant schema (all properties required, genuine optionals made nullable, `additionalProperties: false`, and the unsupported `minItems`/`maxItems`/`minLength`/`maxLength` keywords dropped) with `strict: true` per function, and on DeepSeek it routes the client to the `/beta` endpoint where the feature lives. Because optionals become nullable, the model may send explicit `null` for an omitted argument; nanocode now strips `null` values (recursively) before dispatching to a tool, where `null` has always meant "absent".

### Changed
- Add a `provider.max_tokens` option (also settable via `/set`) capping chat-completion output. It defaults to `0` (unset) for generic OpenAI-compatible providers, so their requests are unchanged, and resolves to a profile default of `32768` on `api.deepseek.com` so DeepSeek thinking mode has enough room for `reasoning_content` plus the answer.
- Map `reasoning = "high"` to DeepSeek's agent-recommended `max` effort in the thinking effort table (was `high`); `xhigh` still maps to `max` and the default `medium` still maps to `high`. Only the DeepSeek/Qwen `thinking` style is affected.
- Skip the OpenAI-only `prompt_cache_key` parameter for `api.deepseek.com`, which caches by prefix automatically and ignores the key. All other hosts keep emitting it as before.

### Fixed
- Keep the Bash live preview alive during blocking commands so the terminal no longer looks frozen. A command that buffers its output (e.g. a quiet long-runner, or `... | tail` that emits nothing until EOF) previously left the screen completely static — the status bar is stopped while a command runs and the preview only drew when output arrived. The preview now renders an immediate frame showing the command being executed (`$ <command>`) and a live elapsed timer (`running… 12.3s`), ticked by a daemon heartbeat so the timer advances even with no output, and switches to `output · 12.3s` once output streams. On finish the frame is now erased (it previously lingered as dimmed ghost lines), and a full-width line can no longer auto-wrap and desync the redraw cursor math.
- Set an explicit output ceiling for DeepSeek thinking mode so long `reasoning_content` no longer exhausts the server-side default and truncates the response or drops the tool call.
- Stop sending `temperature` on the chat path when a native thinking style (`thinking`/`enable_thinking`) is enabled, since DeepSeek and Qwen reject or ignore it in that mode. Other reasoning styles and providers are untouched.
- Drain the MCP background event loop on exit. MCP work runs on a daemon loop thread; at interpreter shutdown the `concurrent.futures` atexit hook tore down the default executors before that thread was joined, so an in-flight client cleanup (HTTP session termination, DNS via `run_in_executor`) raced the teardown and printed `cannot schedule new futures after shutdown` / `Session termination failed`. `MCPManager.close()` now cancels pending tasks, stops the loop, and joins the thread (5s timeout) from `main()`'s `finally` before the interpreter tears down its executors.

## 0.7.1 - 2026-06-25

### Changed
- Run the code-symbol-index working-tree check off the UI critical path. `/status` previously forced a synchronous `csi.status(check=True)` full-tree scan (~1.5s on large repos) before rendering, and the same scan ran inline at the end of every turn, delaying the answer. `/status` now reads the last-known status instantly (`check=False`) and triggers the scan asynchronously, and the per-turn `update_pending()` runs in a guarded one-shot daemon thread, so neither blocks the UI. A new transient `code_index_checking` guard prevents overlapping scans.

## 0.7.0 - 2026-06-24

### Added
- Execute a model's batch of read-only tool calls concurrently. Within one assistant turn, maximal runs of auto-approved, non-interactive read tools (`Read`, `Search`, `Find`, `List`, `Recall`, `InspectCode`, read-only `Git`, read-only `MCP`) now run in a bounded thread pool, while results are finalized on the main thread in the exact order the model issued them. Mutating tools, `Edit` batches, confirmations, `Bash` (live output), and `Question` (interactive) stay serial. Bounded by the new `runtime.max_parallel_tools` setting (default `4`; set to `1` to disable and restore fully serial execution).
- Store `Note` plan items as explicit objects with `status` (`todo`, `doing`, `done`, `blocked`) and `text`, while preserving old string plans as `todo` during load/compaction. Model-visible memory renders readable status text; CLI memory and Note previews keep compact `[ ]`, `[~]`, `[x]`, `[-]` symbols.
- Added a concise system-prompt `GUIDE` section covering `THINK BEFORE CODING`, `SIMPLICITY FIRST`, `SURGICAL CHANGES`, and `GOAL-DRIVEN EXECUTION`.

### Changed
- Stop auto-approved (yolo) tool calls from logging two near-identical CLI lines. The pre-execution `auto …` line duplicated the result line's header for tools without a preview (MCP, Bash, Git); it is now suppressed in that case and the auto-approval is recorded by an `[auto]` tag on the single result line. `Edit` still shows its `auto …` pre-line because it carries the diff preview the result line omits.
- Depend on `fastmcp-slim[client]` instead of the full `fastmcp` meta-package, since only the MCP client is used. This drops the unused server/CLI stack (cyclopts, griffelib, uvicorn-side bits, openapi/jsonschema tooling, the keyring/py-key-value cluster, etc.) for a much smaller install.
- Switched Read/Search/Edit/InspectCode anchors to the explicit `anchor=line:hash | text` format and documented the hash as `hash(line_content)` in FILE STATE.
- Bumped the `code-symbol-index` dependency floor to `>=0.3.1` and use its upstream explicit InspectCode anchor formatter instead of local normalization.
- Reduced `nanocode.py` by removing dead code, thin wrappers, and over-complex helper paths without changing behavior.
- Render Note success output with user-facing `goal:`, `check:`, `plan:`, and `known:` labels, plus status-aware colors in the CLI, instead of exposing internal field names like `set_goal` and `replace_plan`.

### Fixed
- Keep every MCP server visible in the tools index. It previously built full per-tool schemas and then hard-truncated the whole block at the size cap, so one verbose server could consume the entire budget and silently drop every later server, leaving the model blind to them. The index now degrades by shedding detail rather than entities — inline schemas, then schemas-dropped, then name-only — keeping all servers and tool names visible (the model can re-fetch a schema via `describe`); only at thousands of tools does it truncate, and that case now warns via a post-discovery notice and a `!` status-line marker.
- Declare `websockets` as a direct dependency. The MCP client transport imports it at runtime, but `fastmcp` only declared it under its server extra, so trimming that extra broke MCP connections (including OAuth login).
- Render structured plan items in `/memory` and Note previews as status symbols/text instead of leaking `PlanItem(...)` repr strings.
- Resume sessions whose transcript contains tool calls with multi-line argument strings (e.g. a multi-line `git commit` message). Strict `json.loads` rejected the literal newlines and dropped the args to `{}`, which then failed the tool's own validation (`Git requires a non-empty 'argv' list`) and aborted `--resume`. Tool-call arguments now parse with `strict=False`, and a malformed historical call renders without args instead of crashing.
- Stop malformed live tool-call arguments from aborting the whole turn. Argument validation that ran while parsing a model response (e.g. `Git` with an empty `argv`) raised outside the tool-execution boundary, ending the turn with an error the model never saw. The error is now captured on the call and surfaced as a normal failed tool result, so the model can self-correct.
- Decode `Bash` output with a per-stream incremental UTF-8 decoder. Each 4096-byte read was decoded independently, so a multibyte character split across a read boundary (common with CJK output) was mangled into replacement characters.

## 0.6.6 - 2026-06-23

### Changed
- Report the prompt-cache hit rate in `/status` against input/prompt tokens instead of total tokens (which folded in completion/reasoning output and structurally understated the rate), and show the `cached/prompt` split for both the cumulative and last-call figures.
- Land MCP `describe` results inline in the conversation history (bounded and recallable like any tool output) instead of stripping them into a recomputed `MCP TOOL DETAILS` tail block. The schema is now written once and cached as the conversation grows, rather than re-billed uncached on every request; the tools index tells the model not to describe a tool again once its schema is already shown.
- Collapse repeated MCP `describe` results for the same tool to a one-line pointer when building the request, keeping only the first full schema per `(server, tool)`. This is a stateless send-time transform that never mutates stored history and only ever collapses the newer occurrence, so it reclaims duplicate-schema tokens without disturbing the cached prefix.

- Tighten the final-answer style guidance: default to a few lines, scale length to the task, lead with the result, and drop preamble / request-restatement / step-by-step recaps, replacing the soft "be concise" wording that models tended to ignore.
- Add Tab/Shift-Tab completion (commands, paths, mentions) and a completion menu to the queue-input area, matching the main prompt.
- Run read-only slash commands (`/help`, `/status`, `/memory`, read-only `/mcp`) plus `/yolo` typed in the queue-input area while the agent is working, instead of sending them to the model as literal text. `/yolo` is allowed because it is a single atomic flag the agent reads at the next approval; other state-mutating or control commands are refused with a hint to interrupt first, since they would race the in-flight turn.
- Pre-fill leftover queued input into the prompt for review/edit when a turn finishes, instead of auto-submitting it as the next turn. Input typed while the agent is working is still injected into the running task; only input left over at the turn boundary now waits at an editable prompt (non-interactive/piped input keeps auto-submitting, since there is no one to confirm).

- Collapse argument/usage tool-call rejections to a quiet dim one-liner (`tool X · rejected: <reason>`) in non-debug mode, instead of the full red `[failed]` + error block. These are usually self-corrected on retry; the full error still goes to the model and shows in debug, and real execution failures stay fully visible.

### Fixed
- Moved the volatile `code_index` status out of the early `Environment` block (which sits ahead of the conversation history) into the late `Memory` section, so its `synced ↔ stale` churn no longer invalidates the cached conversation prefix every time files change or the indexer runs.

## 0.6.5 - 2026-06-22

### Added
- Surface each MCP tool's input JSON Schema to the model: the tools index now carries a compact (capped) schema per tool and `MCP(action="describe")` emits the full schema, so the model can build nested arguments correctly instead of guessing.
- Added MCP resource support: discover resources alongside tools (concurrently, best-effort), list them in the tools index, and read them via `MCP(action="list_resources")` and `MCP(action="read_resource", uri=...)`. Resource reads flow through the normal tool-result path so they land in cached conversation history.
- Surface resource-like URIs referenced in MCP tool descriptions on the tool's index line, so doc references survive description truncation and stay discoverable.
- List a server's resources in `@server` mention blocks, matching the tools index.
- Auto-read a resource referenced by an MCP tool's description on the first call to that tool (once per uri per session, best-effort, web links skipped), attaching it to the call result on success and to the error on failure so argument-grammar docs reach the model on the first attempt and land in cached history.

### Changed
- Default the `MCP` tool `action` to `"call"` when omitted but `tool`/`arguments` are present, and make the unknown-action error actionable (lists valid actions and shows how to invoke a remote tool by name).

### Fixed
- Render connected MCP servers that advertise resources but no tools in the tools index (previously gated on having ≥1 tool, so resource-only servers were mislabeled "not connected" and their resources hidden); `_pending_status` now distinguishes a connected-but-empty server from a disconnected one.

## 0.6.4 - 2026-06-21

### Added
- Added JSONL session persistence with append-only deltas for the normal save path and `nanocode --resume [UID]` for restoring saved sessions.
- Added a `latest` session pointer and a resume command hint printed when nanocode exits.
- Added `nanocode --resume last` as an alias for resuming the latest saved session.
- Render restored session history once on resume without re-running tools or commands.
- Show the active session id in `/status`.
- Added session persistence coverage for snapshot/delta save/load, `latest`, usage/state/tool record roundtrips, missing snapshots, and exit resume hints.

### Changed
- Kept persisted session snapshots focused on necessary recovery data only, deriving runtime tool-result lookup state from saved tool records instead of storing config, settings, timestamps, git branch, or other rebuildable runtime data.
- Skip first-save persistence for sessions with no recoverable content, avoiding empty snapshots and stale `latest` pointers.
- Delete session files older than the configurable `runtime.session_retention_days` retention window on startup; the default is `7` days.
- Treat retention and update-check interval settings as config-file policy rather than `/set` runtime mutations.
- Split session snapshot encoding/merging from JSONL file storage, keeping `Session` as a thin owner of runtime state.
- Resume now applies the current config/runtime flags (`--config`, `--yolo`, `--debug`, `--mcp`) while loading only conversation state from the snapshot.

### Fixed
- Fixed command dispatch so ordinary non-command input reaches the agent instead of being treated as an unknown slash command.
- Changed the resume marker to an internal system message so it does not affect latest-user compaction behavior.
- Report resume/load errors as CLI errors instead of uncaught exceptions.

- Auto-submit queued input at round end: `queue_input_text` (typed but not confirmed) and unconsumed `pending_user_inputs` both get drained and submitted as the next user input; extracted as `CommandLoop.drain_queued_input()`.
- Clear blank `queue_input_text` even when it contains only whitespace, preventing stale whitespace from lingering in the input area.

- Record auto-submitted queued input in CLI history via `FileHistory.append_string()`, so previously-queued text appears in prompt history like any manually typed input.

## 0.6.3 - 2026-06-21

### Added
- Added `Question` tool that pauses the agent to ask the user one or more questions (asked in sequence) when intent is genuinely ambiguous, a design choice affects the external shape (module structure, public API, naming), or prioritization is needed. Each question supports structured choices with optional dynamic previews and an optional `recommended` choice index (pre-selected and marked).
- Wired `Question` tool into the shared interactive selector with `j`/`k` navigation, dynamic per-choice preview, Rich markdown rendering of the question text, and a free-text fallback.
- Echo the selected choice in the CLI after the interactive selector closes, giving clear feedback on what was chosen.
- Prefix a position indicator (e.g. `(1/3)`) onto each question when several are asked in one `Question` call.

### Changed
- Refined `Question` tool DESCRIPTION, SYSTEM_PROMPT usage guidance, and README with clear principles: question only when intent is truly ambiguous, design affects external shape, or prioritization is needed. Skip internal details, contextually-determinable items, and already-specified matters.

### Fixed
- GitTool: validate non-empty `argv` in `payload_args` with a clear error message when the model sends an empty command list.
- Update the tracked commit-target branch (renamed `initial_git_branch` → `expected_git_branch`) after a tool-driven branch switch so commits on a branch nanocode switched to are not rejected, while still guarding against unexpected external switches.

## 0.6.2 - 2026-06-21

### Changed
- Simplified the agent system prompt while preserving the main `TOOLS`, `FLOW`, `FILE STATE`, and `FINAL` sections.
- Simplified MCP command handling and server config parsing by sharing command metadata and config field parsing helpers.

### Fixed
- Reused one manager-owned MCP event loop for async MCP operations, including calls made while another event loop is already running.
- Made MCP OAuth token storage reuse one store and shared path lock to avoid concurrent token file writes racing each other.
- Allowed `env_http_headers.Authorization` when it is the only configured authorization source.
- Rejected extra `/mcp` subcommand arguments instead of silently ignoring them.

## 0.6.1 - 2026-06-19

### Changed
- Renamed `Note` fields: `goal` → `set_goal`, `plan` → `replace_plan`, `known` → `append_known`, `check` → `set_check`; added `replace_known` for full replacement of known facts.
- Aligned `Note` schemas and prompt guidance so `replace_plan`, `append_known`, and `replace_known` are always arrays and can be empty when replacing state.
- Split FILE STATE into its own prompt section and clarified it as the working view for visible file content and Edit anchors, while noting it may be partial.
- MCP tool calls now confirm by default, auto-approving only tools explicitly marked read-only (`readOnlyHint`) or non-destructive (`destructiveHint: false`); undiscovered tools also require confirmation.

### Added
- New Note field `replace_known` that completely replaces the known list, with test coverage.

### Fixed
- Made `Note` updates transactional, so invalid fields no longer partially mutate session notes before returning a tool error.
- Guarded MCP `login`/discovery error paths with the manager lock so they no longer race background discovery while mutating server tool/error state.

## 0.6.0 - 2026-06-18

### Added
- Added MCP client router support through a single `MCP` tool, with URL-based server configuration, bearer-token environment variable support, OAuth login/logout with persistent tokens, asynchronous tool discovery, compact model-visible MCP tool indexes, on-demand tool details, and `/mcp` inspection/refresh commands.
- Added local stdio MCP servers via `command`/`args`/`env`, alongside the existing streamable-HTTP transport; each server is `url` or `command`, and stdio servers reject the HTTP-only auth options.
- Added `@server` and `@server.tool` mentions in user input that inject a server's tool list or a tool's details into the turn, force discovery of undiscovered servers, report login/errors inline, and tab-complete server and tool names.
- Added MCP coverage for result normalization, successful tool calls, context pruning, `/mcp tools NAME`, missing-server refresh handling, and stdio config parsing/validation.
- Added bounded MCP connection timeouts, concise MCP connection-failure logs, a `--debug` flag for starting with debug mode enabled, and a `--mcp` selector for choosing MCP servers by name glob.

### Changed
- Refined the status bar with lowercase `mcp`, right-side loading animation, and semantic per-section colors.
- Show MCP discovery progress in the status bar while servers are loading.
- Render `/mcp` server and tool listings as Markdown tables for clearer terminal display.
- Load configured MCP servers in parallel during discovery.
- Include the MCP endpoint URL when OAuth login fails before an authorization URL is available.
- Suppress duplicate FastMCP OAuth URL logs and omit OAuth-login-required notices from startup MCP error logs.
- Skip MCP server discovery without startup error logs when bearer-token environment variables are missing.
- List all enabled MCP servers in the model-visible index, adding a "not yet available" section for servers that are still discovering, need login, or errored, so the model never assumes a configured server is absent.
- Enriched MCP tool-call logging with compact `key=value` arguments in the header (also shown in the approval preview), a success result summary (shape and payload size), and round-trip latency.
- Steered the agent toward `InspectCode` for symbol navigation with a `SEARCH/NAV` prompt section, and surfaced the code-index status in the Environment context so it knows when the tool is usable.
- Separated each round with a blank line after the user input and a rule before the agent's answer.
- Clarified prompt guidance around FILE STATE snapshots, automatic Read/Edit refreshes, stale-anchor retries, and avoiding unchanged failed tool-call retries.
- Tightened the system prompt's tool-choice guidance to prefer `Edit` for file changes, `Read` for known file ranges, `Search` for text lookup, and `InspectCode` for symbol navigation.
- Added current git branch to Environment context while keeping branch-specific data out of the stable system prompt.

### Fixed
- Expanded `Edit` no-op errors with current target-range content when anchored edits produce no changes, so agents can distinguish already-applied edits from wrong replacement content.
- Guarded git branch safety so yolo mode cannot auto-approve branch-changing commands, and git commits refuse to run after the branch changes from the session start.

## 0.5.12 - 2026-06-15

### Fixed
- Preserved queued input typed during a running turn and prefilled it into the next prompt instead of dropping it at turn completion.

## 0.5.11 - 2026-06-12

### Added
- `InspectCode` gained `refs`, `impls`, `callers`, and `callees` modes, backed by `code-symbol-index` 0.3.0: behavior-classified references, implementor listing, and transitive call-chain walks (`depth`). `refs` hides import/attribute noise by default, with `ref_kind` to filter to an explicit subset or `all_kinds` to show everything; `callees` takes `loose` to include ambiguous cross-module matches; `refs`/`impls` page with `offset`.

### Changed
- Bumped `code-symbol-index` floor to `>=0.3.0`.

## 0.5.10 - 2026-06-02

### Added
- Cached gitignore patterns across tool calls with mtime-based invalidation.

### Changed
- Clarified Bash tool output limits in its description.
- Strengthened assistant language prompt to reduce unnecessary `cd` commands.
- Clarified Git tool description so the model sees it defaults to the cwd from Environment.

## 0.5.9 - 2026-06-01

### Changed
- Colorized `Ctrl-A` full edit previews when shown through `less`.

## 0.5.8 - 2026-06-01

### Added
- Added `Ctrl-A` full edit preview in an external pager during approval.

### Changed
- Compact oversized current turns instead of only prior history.
- Removed thin internal wrappers without changing behavior.

### Fixed
- Rejected broad `git add` commands unless explicit file paths are supplied.
- Stopped exposing the output-language sentinel inside model-visible file state.

## 0.5.7 - 2026-05-30

### Changed
- Encouraged early `Note` usage for multi-step work with goal and plan updates.
- Added lightweight empty-memory guidance when goal or plan has not been set.
- Ordered `FILE STATE` files by most recent visible Read/Edit source before stable path fallback.

## 0.5.6 - 2026-05-30

### Added
- Added a visible purple approval wait indicator.
- Expanded compact logic tests around latest-turn retention, recent-message windows, fallback trimming, and tool-result preservation.

### Changed
- Clarified prompt rules for user-visible interim output and final answers.
- Simplified core flow by removing thin wrappers and duplicate tool-schema name extraction.

### Fixed
- Preserved raw tool results referenced from compact summaries so `tr.N` keys remain recallable.
- Improved transient model error retry detection and final retry reporting.

## 0.5.5 - 2026-05-30

### Changed
- Tightened the system prompt around FILE STATE, anchored edits, and final-answer flow.

### Fixed
- Added limited automatic retries for transient model request failures such as 5xx, rate limits, and timeouts.

## 0.5.4 - 2026-05-29

### Changed
- Reworked running-turn context as a current turn conversation, preserving mid-turn assistant text and appended user input.
- Made running-turn appended input visible through a `+>` prompt and compact `+N` status indicator.

### Fixed
- Started Bash live preview before command output so the `+>` prompt cannot cover it.
- Avoided extra approval prompt line clearing after confirmation.

## 0.5.3 - 2026-05-29

### Added
- Added support for additional user input during running agent turns.
- Added multiline approval input for pasted refusal reasons.

### Changed
- Simplified approval handling so direct non-yes input is treated as a refusal reason.

### Fixed
- Fixed CreateFile escaped-newline handling so preview and written content stay multiline.
- Made CreateFile/Edit code-index updates use the tool call path as a fallback.

## 0.5.2 - 2026-05-29

### Changed
- Animated the statusbar code-index refresh indicator while keeping `/status` semantic.

### Fixed
- Switched startup code-index refresh to the `code-symbol-index` async refresh API to avoid parser thread ownership errors.

## 0.5.1 - 2026-05-29

### Added
- Added the current date to context immediately before the current user request.

### Fixed
- Sanitized context/debug/model-request text so surrogate characters from terminal input cannot break UTF-8 encoding.
- Made Search ignore hidden paths and `.gitignore` paths consistently across ripgrep and Python fallback paths.

## 0.5.0 - 2026-05-28

### Added
- Added cached system information to the top of model context: cwd, OS, arch, shell timeout, and detected commands.
- Added configurable `runtime.max_context_tokens`.
- Added key behavior tests for tools, agent loop, context management, provider adaptation, and code index integration.

### Changed
- Replaced the legacy implementation with the smaller v1 core in `nanocode.py`.
- Rebuilt README around the current command set, context design, and screenshot.
- Simplified tool schemas for broader OpenAI-compatible provider support.
- Improved tool-call display for Search and Recall, and surfaced intermediate assistant progress before tool calls.

### Fixed
- Fixed Moonshot/Kimi-compatible tool schemas by avoiding unsupported schema forms.
- Fixed repeated command probing in context rendering by caching system command detection per session.

## 0.4.11 - 2026-05-24

### Changed
- Bumped version from 0.4.10 to 0.4.11.
## 0.4.8 - 2026-05-23

### Changed
- Renamed the `EditFile` tool to `Edit` across the codebase and tests.

## 0.4.5 - 2026-05-21

### Changed
- Updated the built-in code index integration for `code-symbol-index` 0.1.7.
- Added indexed symbol filters for kind, path, and exact matching.
- Added file-local symbol outlines and bounded pending-index details in `/status`.

## 0.4.4 - 2026-05-20

### Added
- Added built-in indexed code navigation backed by project data and `/index` for manual init/sync.

### Changed
- Replaced the external code-navigation CLI integration with the bundled code index API.
- Hid code navigation tools until an index exists, while lightly updating existing indexes at startup.
- Updated status/docs to describe code index availability without exposing dependency-install wording.

## 0.4.3 - 2026-05-20

### Changed
- Removed stable knowledge state while keeping current-task known facts.
- Extracted shared numbered-content and line-range helpers for tool output/range handling.
- Trimmed thin helper wrappers in List and indexed code-inspection tools.

## 0.4.2 - 2026-05-19

### Added
- Added indexed code inspection tools for symbol lookup, symbol investigation, and file outlines when the local index is available.
- Added queued user feedback during long-running turns.
- Added `PatchFile` for multi-location file edits.

### Changed
- Moved model calls to the OpenAI SDK and function-tool protocol.
- Reworked task-shape prompts for chat, one-shot tasks, and tracked tasks.
- Prioritized indexed code inspection for structural lookup while keeping Search/Read for exact literals and edit ranges.
- Improved terminal UX with persistent status, queued-input handling, Bash live preview, and terminal-friendly assistant output rules.
- Renamed `ListDir` to `List`.
- Improved `Read`, `Edit`, `ReplaceRange`, `PatchFile`, `Bash`, and `Git` tool guidance.
- Simplified gate behavior so only deterministic, correctable model errors are refused.

### Fixed
- Fixed duplicate final replies for goal-only text answers.
- Fixed repeated recall loops and several format/tool-name compatibility issues.
- Fixed PatchFile diagnostics and empty-hunk handling.
- Fixed queued feedback delivery, Ctrl-C/Ctrl-D handling, and Bash interrupt reporting.

## 0.3.35 - 2026-05-16

### Added
- Added batched `ReplaceRange` edits for multiple independent ranges in the same file.
- Added a design document covering agent state, context construction, tool-result storage, observe policy, and verification.

### Changed
- Aligned tool-result context layout with the design document.
- Refined tool-result context reduction around unreduced raw results, retained results, and checkpoint-based pruning.
- Compressed ACT and OBSERVE system prompts.
- Reduced routine OBSERVE triggers by raising the pending-result threshold and keeping ordinary tool failures in ACT for repair.
- Simplified agent gate and feedback handling, including single active plan item normalization.
- Added soft feedback for state-update-only ACT turns so models continue with frontier tools, verification, or completion.
- Highlighted recognized slash commands and reported unknown slash commands directly.

### Fixed
- Accepted harmless model output variants including trailing progress text, action type casing, and `message` action aliases.
- Ignored pending verification requests instead of treating them as blocking model output.

## 0.3.34 - 2026-05-16

### Changed
- Trigger observe by unresolved pending tool-result count only, instead of consecutive tool batch count.

## 0.3.33 - 2026-05-16

### Fixed
- Keep unresolved pending tool results visible as raw ACT context until observe mode explicitly keeps or forgets them.

## 0.3.32 - 2026-05-16

### Changed
- Removed the pending tool-result character threshold for observe mode; observe now triggers from failures, pending result count, or consecutive tool turns.

## 0.3.31 - 2026-05-16

### Changed
- Require a new user turn with retained task context to align via `start`, `goal`, or `plan` before running more tools.

### Fixed
- Removed an unused pytest import from bash tool tests.

## 0.3.30 - 2026-05-16

### Changed
- Status bar now shows compact token totals and model stream rate, including `turn:` duration labeling.
- Stream rate uses live character-based estimation and completion-token usage when available.

## 0.3.29 - 2026-05-16

### Fixed
- Ignored code-fence-only text when converting interleaved model output into progress actions.

## 0.3.28 - 2026-05-16

### Changed
- Status bar now labels model calls as `working`, `observing`, or `compacting`.
- Removed the hard gate for multiple `doing` plan items while keeping prompt guidance to prefer a single active item.

### Fixed
- Preserved specific retry notices such as `err:format` instead of overwriting them with generic gate notices.
- Accepted unmarked action streams with interleaved progress text between JSON actions.
- Normalized tool-name action types such as `Search` or `ListDir` into tool actions.

## 0.3.27 - 2026-05-16

### Fixed
- Added a nanocode `User-Agent` header to provider requests so OpenAI-compatible gateways that reject Python urllib defaults can accept chat and model-list requests.

## 0.3.26 - 2026-05-16

### Changed
- Generated configs now leave `reasoning_payload` unset by default for broader provider compatibility.
- Documented when to enable `reasoning_payload`, including OpenRouter-style reasoning providers.

## 0.3.25 - 2026-05-16

### Changed
- Added Vim-style selector search with `/keyword`, `j`/`k` navigation, and step-back Esc behavior.
- Made `/model` reasoning selection transactional so Esc returns to model selection instead of applying a partial change.

## 0.3.24 - 2026-05-16

### Changed
- `/model` now groups configured `available_models` first and appends deduplicated models discovered from the provider.
- Default generated config now documents `available_models` without writing an empty setting.
- Split latest/recent and kept tool-result context budgets for steadier context growth.
- Compacted tool-result CLI output while keeping result keys visible.
- Removed `ApplyPatch`; editing now uses `Edit` for tiny literal changes and `ReplaceRange` for read-backed focused ranges.
- Refined editing prompts to prefer minimal new-file skeletons followed by focused `ReplaceRange` chunks.

### Fixed
- Stopped executing later tool calls after the first failed tool call in a batch.
- Reported Ctrl-C interrupted Bash runs as explicit interrupted tool results.

## 0.3.23 - 2026-05-16

### Changed
- Reworked tool-result context around latest, recent, pending, and kept results.
- Increased default provider and plan-mode response timeouts.
- Simplified result keep/forget handling and removed stale evidence naming from agent context.

### Fixed
- Kept non-argument tool failures visible to observe mode while treating argument errors as immediate feedback.
- Preserved Recall access to stored tool logs while allowing noisy context entries to be forgotten.

## 0.3.22 - 2026-05-16

### Fixed
- Preserved tool-result store entries referenced by Known, Hypotheses, and Evidence.
- Aligned plan-mode verify guidance with the implemented verify action shape.

### Changed
- Generated hypothesis status prompt schema from the enum to avoid prompt drift.

## 0.3.21 - 2026-05-16

### Added
- Added investigation hypotheses, including `dropped` for branches that are no longer worth tracking.
- Added evidence forgetting so ruled-out or dropped branches can release old tool results from context.

### Changed
- Tightened completion gates, verification blockers, and compact state update grouping.
- Simplified Search argument parsing and removed legacy knowledge-update behavior.
- Made provider reasoning payload shape configurable.

## 0.3.20 - 2026-05-15

### Changed
- Clarified Search tool guidance so models use at most one `glob=` per Search action and split multiple globs into multiple actions.

## 0.3.19 - 2026-05-15

### Changed
- Observe mode now requires every latest tool-result key to be covered by either `evidence` or `discard`.
- Verification pass/fail/block tool results are treated as decision-changing evidence until verification is recorded.

### Fixed
- Prevented partial observe checkpoints from silently dropping unhandled tool results.

## 0.3.18 - 2026-05-15

### Added
- Added `provider.<name>.available_models` and an interactive `/model` selector.
- Added an interactive `/provider` selector.
- Added reasoning effort selection after changing models.

### Changed
- Selection prompts now use a subtle selected-item background, support `j`/`k`, and clear after completion.
- Removed the redundant `keep current` option from selection prompts; current values are marked inline.
- Removed the startup status snapshot now that the persistent status bar is always shown.

### Fixed
- Disallowed no-value `/set provider.key` and `/set provider.url` queries.

## 0.3.17 - 2026-05-15

### Added
- Added plan mode with readonly tool limits, plan-specific timeouts, and stricter plan-mode completion formatting.
- Added persistent prompt status display while keeping active status updates during agent work.
- Added completion pressure gates so settled tasks finish by default unless the plan is reopened with context.
- Added global runtime data storage under `~/.nanocode`, with per-session debug/tool-result logs and per-project user rules.

### Changed
- Replaced project-local `[paths].nanocode_dir` with `[paths].data_dir`.
- Moved prompt history to global `~/.nanocode/history`.
- Replaced `/clean-logs` with `/clean`, which removes tool-result logs across all stored sessions.
- Compact observed tool-call results after they have been digested into agent state.

### Fixed
- Rejected chat actions in plan mode.
- Tightened blocked verification completion so it requires explicit user/manual confirmation context.
- Kept unbounded tool-result logs available on disk while bounded results stay in model context.

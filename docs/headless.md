# Headless runs

Run wizolt from a script, a bot, or a headless machine — no terminal, no PTY, no editor
integration. `wizolt run` starts a session, works on one task, and reports progress as JSON lines
on stdout. Your script reads stdout, writes answers and corrections to stdin, and stops the
process when it wants to. Run `wizolt --help` for a command overview and examples, or
`wizolt run --help` for the options available to one run.

```bash
wizolt run --json "check why the tests fail"
wizolt providers --json
wizolt models --provider work --json
wizolt wires --json
wizolt run --provider work --model my-model --wire chat "review the change"
wizolt sessions --json
wizolt run --resume <session-id> --json "fix it the way you described"
```

Use `--provider NAME` to select a configured provider, `--model MODEL` to select its model,
and `--wire PROTOCOL` to select the request protocol. Run `wizolt wires` to see the choices.
These options apply to this invocation, including when resuming. The next run uses the session’s saved
choices or the defaults in your config.

`wizolt providers` lists the names in your configuration. `wizolt models` lists models for the
active provider, or for the one named by `--provider`. It includes the configured model,
`available_models`, and any models the endpoint reports. When remote discovery is unavailable,
you still get the configured names. Both commands accept `--config PATH`. All three lists print
one name per line or, with `--json`, an object keyed by `providers`, `models`, or `wires`.

Without `--json`, `run` prints only the final answer — handy for a quick pipe. Questions then
dismiss themselves and mutating tools are refused unless you pass `--yolo`, so use `--json`
whenever the task may need a decision from you.

## Reading progress

Every stdout line is one JSON object with an `event` field. Diagnostics go to stderr, so stdout
stays safe to parse.

| Event | Meaning |
| --- | --- |
| `session` | First line. `session_id` (save it for `--resume`), `cwd`, `resumed`. |
| `turn_started` | The task is running; `turn_id` names it for corrections. |
| `message` | A settled assistant message (`text`). |
| `tool` | One tool call's lifecycle: `name`, `call_id`, `phase` (`pending`, `in_progress`, `completed`, `failed`, `refused`); terminal phases carry the bounded `output`. |
| `question` | wizolt needs your input; see below. |
| `steer_ack` | Whether your correction was delivered. |
| `turn_completed` | The task ended: `stop_reason` (`end_turn` or `cancelled`) and `result`, the final answer. |
| `turn_failed` | The task failed: `error`. |
| `error` | The session could not be opened (unknown id, busy, bad config). |

The process exits after the terminal event: 0 on success or cancellation, 1 on failure, 2 on a
usage error. The `session` line arrives before any model work, so you can resume by id even if
the run later fails.

## Answering and correcting

Write one JSON object per line to stdin while the process runs.

A `question` event carries a `question_id` and either `kind: "ask"` (a `questions` list, each
with `question` and optional `choices`) or `kind: "permission"` (a mutating tool wants approval,
choices `allow` / `reject`). A permission carries the tool's `arguments` — the command about to
run — and a `detail` view where the tool has one, so you can decide per command rather than
blindly. Answer it:

```json
{"cmd": "answer", "question_id": "…", "answers": ["yes"]}
```

`answers` is a list aligned with the questions; a single string works for one question. A
reject, a cancel, or closing stdin refuses the tool — wizolt never approves by default.
`--yolo` skips routine approvals. Actions that require explicit permission, such as spawning a subagent, still ask.

To correct the task mid-flight, send the `turn_id` from `turn_started`:

```json
{"cmd": "steer", "turn_id": "…", "text": "also check the lint errors"}
```

wizolt replies with `steer_ack`: `delivered: true` means the correction joined the running turn;
`delivered: false` means that turn had already ended, and the text is **not** started as a new
task. `{"cmd": "cancel"}` stops the current turn (`stop_reason: "cancelled"`).

Closing stdin does not cancel the run: parked questions dismiss and the task finishes, so a
script that writes its commands and closes stdin still gets a result. SIGTERM and Ctrl-C settle
the turn and release the session, leaving it resumable.

## Resuming and listing

`wizolt run --resume <session-id> --json "…"` continues the saved conversation in a new process,
from the same working directory. To continue the latest session in this project, use
`wizolt run -c "…"` or `wizolt run --last "…"`. If this project has no previous session,
the command exits with an error. A session another process holds open is reported as busy.
`wizolt sessions --json` lists this project's saved sessions (`session_id`, `cwd`, `title`,
`updated_at`); `--all` lists every project.

## What you trade

Progress is reported per settled message and per tool call, not per streamed token — a retried
model request cannot leave half a sentence in your transcript. One invocation runs one task;
for a long-lived multi-turn peer, use the [ACP frontend](acp.md) instead.

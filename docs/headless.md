# Headless runs

Run wizolt from a script, a bot, or a headless machine — no terminal, no PTY, no editor
integration. `wizolt run` starts a session, works on one task, and reports progress as JSON lines
on stdout. Your script reads stdout, writes answers and corrections to stdin, and stops the
process when it wants to. Run `wizolt --help` for a command overview and examples, or
`wizolt run --help` for the options available to one run.

```bash
wizolt run --json "check why the tests fail"
wizolt run --json --prompt-file task.md
wizolt providers --json
wizolt models --provider work --json
wizolt wires --json
wizolt run --provider work --model my-model --wire chat "review the change"
wizolt sessions --json
wizolt run --resume <session-id> --json "fix it the way you described"
```

Pass the initial task as a positional argument or use `--prompt-file PATH` for a UTF-8 text file.
With either form, stdin stays available for approvals, answers and corrections.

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
| `turn_started` | The task is running. Carries `session_id` and `turn_id`. |
| `message` | A settled assistant message (`text`). |
| `tool` | One tool call's lifecycle: `name`, `call_id`, `phase` (`pending`, `in_progress`, `completed`, `failed`, `refused`); terminal phases carry the bounded `output`. |
| `question` | wizolt needs your input; see below. |
| `input_accepted` / `input_rejected` | Receipt for an input. Echoes its `id` and target. Rejections include a `reason`. |
| `steer_ack` | Delivery status for an older client sending a steer without an `id`. |
| `turn_completed` | The task ended: `stop_reason` (`end_turn`, `cancelled` or `step_limit`) and `result`, the final answer. |
| `turn_failed` | The task failed: `error`. |
| `error` | The session could not be opened (unknown id, busy, bad config). |

Both `turn_completed` and `turn_failed` report the `model` and `wire` of the last main-model
request attempted, or `null` if none was attempted. `usage` counts this invocation and
`session_usage` includes earlier saved turns. Both report calls, prompt, completion, total
and cached prompt tokens, and cache-write prompt tokens. They include usage reported for the
main session’s vision and compaction requests. Subagents have separate counters.

The process exits with 0 on success or cancellation, 1 on failure or `step_limit`, and 2 on a
usage error. A step limit keeps the partial work resumable. The `session` line arrives before any model work, so you can resume by id even if
the run later fails.

## Answering and correcting

Start `wizolt run --json "task"` with stdin and stdout piped. Leave stdin open and read
stdout as the process runs. Write one UTF-8 JSON object plus a newline per input, and flush
your writer. If you enter a malformed line while exactly one question is waiting, stderr prints
a reply template with its question ID. Fill in its values and resend. Use a unique string `id` for each new input.

To steer, copy the `turn_id` from `turn_started`:

```json
{"cmd":"steer","id":"i1","turn_id":"t1","text":"Explain the cause before editing files"}
```

Wait for the matching stdout receipt before reporting delivery:

```json
{"event":"input_accepted","id":"i1","turn_id":"t1"}
```

Acceptance means the correction joined the turn's queue. Earlier actions may already have
finished. A steer received for an inactive turn returns `input_rejected` with
`reason: "turn_not_active"`. If the process exits or the pipe breaks before you read a receipt,
delivery is **unconfirmed**.

For a `question` with `kind: "ask"`, copy its `question_id` and answer each item by its
`id`. An item with choices takes one of the advertised strings. An item with no choices
takes free text. A question can include Markdown `previews` in choice order and a zero-based
`recommended` index. Send the choice text in your answer. An ordered list of answers, or a
string for a single question, also works.

```json
{"cmd":"answer","id":"i2","question_id":"a1","answers":{"q0":"yes","q1":"the last two versions"}}
```

An invalid batch leaves the Ask open. Correct the answer and send it with a fresh input ID.
Rejection reasons include `invalid_answers`, `invalid_choice`, `unknown_question`,
`already_answered` and `question_cancelled`.

For `kind: "permission"`, review the tool's `arguments` and optional `detail`, then send a
`permission` command with `decision` set to `allow` or `reject`:

```json
{"cmd":"permission","id":"i3","question_id":"p1","decision":"allow"}
```

Clients that previously sent `answer` for approvals must switch to `permission`.
Sending either command to the other question kind returns `wrong_question_kind`.
To cancel the run, send `{"cmd":"cancel","id":"i4","turn_id":"t1"}`.

Within the same process, retry the original JSON object with the same input ID to receive
the original receipt. Reusing its ID with changed content returns `id_conflict`.
A run retains up to 4,096 distinct input IDs of up to 128 characters. Further new IDs receive
`input_limit`. Receipts expire on process exit. Inputs without an ID retain single-send
semantics and cannot be retried reliably.

Closing stdin does not cancel the run: parked questions dismiss and the task finishes, so a
script that writes its commands and closes stdin still gets a result. If the caller closes its
stdout pipe while a question is pending, Wizolt interrupts the run, releases the session and
exits with code 1. SIGTERM and Ctrl-C also leave the session resumable.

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

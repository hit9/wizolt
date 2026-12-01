# Headless run boundary

How a script or bot drives wizolt without a terminal: `wizolt run --json "task"` starts one
session, runs one turn, and speaks line-oriented JSON over stdio. This records the boundary and
the decisions that are easy to lose; the user-facing surface is `docs/headless.md`.

## Where it sits

`ui/headless/` is a frontend sibling of `ui/cli/` and `ui/acp/`. It drives `Agent.run` directly on
its own loop — the same embedding boundary ACP uses — and never imports the terminal stack.
`__main__` dispatches `run` and `sessions` before the interactive CLI loads, so the mode pays
none of the terminal import cost and needs no TTY.

`__init__.py` parses the command line, handles signals and lists sessions. `stdio.py` frames JSONL
on pipes and redirected files, and drains output before exit. `driver.py` owns one
invocation — session assembly under the store's lease, the `UiHooks` wiring, the stdin command
reader, the turn task, and the fixed shutdown order (stop the reader, cancel discovery, close
agent resources, release the lease).

It reuses the engine's own semantics rather than re-implementing them: steering is
`session.enqueue_user_input` (the terminal's typed-ahead queue), questions are `hooks.question_fn`,
approvals are `hooks.permission_request`, resume is `load_session` under the writable lease.

## Wire contract

stdout is JSONL events only; diagnostics go to stderr. `session` (with `session_id`) is emitted
after the initial snapshot is durable and before any model or discovery work, so a caller can resume by id even if the run later fails.
Then `turn_started`, `message` / `tool` progress, parked `question`s, `steer_ack`s, and exactly
one terminal event: `turn_completed` (with `result` and `stop_reason`) or `turn_failed`.
`error` reports assembly failures. Exit codes: 0 end_turn/cancelled, 1 failure, 2 usage.

stdin is JSONL commands while the process lives: `answer` (resolves a parked question by
`question_id`), `steer` (joins the running turn by `turn_id`), `cancel`. Blank lines are ignored;
malformed lines, oversized lines (drained exactly one, as the ACP transport does) and unknown
commands are diagnosed on stderr, never fatal — the command channel survives all of them.

## Decisions

- **One turn per process.** The prompt is an argument; the process exits when the turn settles.
  A steer aimed at the running turn is enqueued and acknowledged `delivered: true`; a steer with
  a stale or wrong `turn_id` is acknowledged `delivered: false` and never starts a new task. A
  steer that arrives after the terminal event races shutdown and may see EOF instead of an ack —
  the guarantee that matters is "never a new task", and the process exiting provides it.
- **Approvals share the question channel.** A mutating tool parks a `question` with
  `kind: "permission"`, choices `allow`/`reject`, the call's `arguments` and the tool's approval
  view where it has one — a caller decides per command, not blind. A reject, a cancel, or a
  closed stdin is a plain refusal — never a default approve. `--yolo` auto-approves routine tools. Headless
  keeps no approval memory: one invocation is one trust decision.
- **Closed stdin dismisses, it does not cancel.** EOF sets a flag: questions already parked
  resolve as dismissed, and any question parked *after* EOF dismisses immediately instead of
  waiting for an answer that can never come. The turn runs to its end, so a caller that writes
  its commands and closes stdin still gets a result.
- **Cancel is honored from the moment the session exists.** A signal or `cancel` command during
  skills reload / `start_session` sets a flag checked before the turn starts; the run then ends
  `cancelled` without any model work. A second cancel never re-cancels a turn already unwinding
  (the ACP guard): its cleanup must finish. Shutdown joins the turn task before closing resources
  and releasing the lease, and a failed `session.close()` is diagnosed on stderr, not swallowed.
- **Settled messages only, no stream deltas.** The engine publishes each settled message; a
  retried wire request therefore cannot leave a partial fragment in the caller's transcript
  (the residue ACP's streaming preview has). Progress granularity is the tool lifecycle plus
  settled messages.
- **Plain mode is for humans and simple pipes.** Without `--json`, stdout carries only the final
  answer; there is no stdin channel, so questions dismiss and approvals refuse unless `--yolo`.
- **Signals settle, they do not abandon.** SIGTERM/SIGINT cancel the turn, then the fixed
  shutdown order releases the lease, so a killed run leaves a resumable session.

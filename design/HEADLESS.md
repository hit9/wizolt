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
on pipes and redirected files, and drains output before exit. `inputs.py` owns per-process input
receipts, Ask validation and permission decisions. `driver.py` owns one
invocation — session assembly under the store's lease, the `UiHooks` wiring, the stdin command
reader, the turn task, and the fixed shutdown order (stop the reader, cancel discovery, close
agent resources, release the lease).

It reuses the engine's own semantics rather than re-implementing them: steering is
`session.enqueue_user_input` (the terminal's typed-ahead queue), questions are `hooks.question_fn`,
approvals are `hooks.permission_request`, resume is `load_session` under the writable lease.

## Wire contract

stdout is JSONL events only; diagnostics go to stderr. `session` (with `session_id`) is emitted
after the initial snapshot is durable and before any model or discovery work, so a caller can resume by id even if the run later fails.
Then `turn_started`, `message` / `tool` progress, parked `question`s, input receipts, and exactly
one terminal event: `turn_completed` (with `result` and `stop_reason`) or `turn_failed`.
`error` reports assembly failures. Exit codes: 0 end_turn/cancelled, 1 step_limit/failure, 2 usage. The engine marks a step-limit stop at the loop boundary.

stdin receives `answer`, `permission`, `steer` and `cancel`. Framing errors go to stderr.
Parsed commands receive a receipt. For an identified command, admission and receipt recording
happen synchronously on the owning loop. Hashing the canonical JSON keeps receipt size independent
of the command body. At capacity, new IDs are refused so accepted IDs remain replayable for
the lifetime of the process.

## Decisions

- **One turn per process.** The prompt comes from an argument or a UTF-8 file; the process exits when the turn settles.
  A steer accepted for the active turn joins its queue. Admission checks the turn ID and task
  state. A writer racing shutdown can see EOF before a receipt and must report an unconfirmed delivery.
- **Ask and permission share pending-request IDs, with distinct reply commands.** The command
  kind and the entire answer batch are checked before resolving any future. Only an explicit
  permission decision can authorize the tool. Settled IDs retain the reason a later answer
  cannot be accepted. Replaying the original input ID checks its receipt before any of these
  current-state checks.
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

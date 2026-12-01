"""Headless run: JSONL events, stdin answers/steering/cancel and resume, over real pipes.

No PTY is allocated: the driver wires os.pipe fds exactly as a bot's subprocess would see them.
The model is the external uncertainty, so ModelClient.request is faked (the seam
tests/test_acp_server.py uses); session assembly, the engine, the driver and the stdio wiring
are the real behavior under test.
"""

import asyncio
import contextlib
import json
import os
import sys
from types import SimpleNamespace

from wizolt.base import DISMISSED, ToolCall
from wizolt.ui.headless.driver import HeadlessRun


class FakeModel:
    """Scripted (tool_calls, answer) per request; records the messages each request saw."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.seen = []

    async def request(self, messages, tools=None, *, reason="normal"):
        self.seen.append(messages)
        calls, answer = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return {"role": "assistant", "content": answer}, calls, answer


class Harness:
    def __init__(self, task, in_w, reader, read_transport, model, orig_in, orig_out):
        self.task = task
        self.model = model
        self._in_w = in_w
        self._reader = reader
        self._read_transport = read_transport
        self._orig_in, self._orig_out = orig_in, orig_out

    def send(self, command):
        os.write(self._in_w, (json.dumps(command) + "\n").encode())

    def eof(self):
        if self._in_w is not None:
            os.close(self._in_w)
            self._in_w = None

    async def event(self, kind, timeout=10):
        while True:
            line = await asyncio.wait_for(self._reader.readline(), timeout)
            assert line, f"EOF waiting for {kind}"
            event = json.loads(line)
            if event.get("event") == kind:
                return event

    async def finish(self, expected=0):
        assert await asyncio.wait_for(self.task, 15) == expected
        self.eof()
        self._read_transport.close()
        sys.stdin, sys.stdout = self._orig_in, self._orig_out


async def make_run(monkeypatch, tmp_path, turns, prompt="go", cwd=None, **kwargs):
    data = {"paths": {"data_dir": str(tmp_path / "data")}}
    monkeypatch.setattr("wizolt.config.ConfigFile.load", lambda path=None: data)
    model = FakeModel(turns)
    monkeypatch.setattr("wizolt.model.client.ModelClient.request", model.request)
    orig_in, orig_out = sys.stdin, sys.stdout
    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=os.fdopen(in_r, "rb", buffering=0)))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=os.fdopen(out_w, "wb", buffering=0)))
    run = HeadlessRun(prompt, cwd=cwd or str(tmp_path), **kwargs)
    task = asyncio.create_task(run.run())
    reader = asyncio.StreamReader()
    read_transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(out_r, "rb", buffering=0))
    return Harness(task, in_w, reader, read_transport, model, orig_in, orig_out)


def ask_call():
    questions = [{"question": "Proceed?", "choices": ["yes", "no"]}]
    return ToolCall("ask-1", "Ask", [{"questions": questions}], payload={"questions": questions})


def bash_call(command, call_id="bash-1"):
    return ToolCall(call_id, "Bash", [command], payload={"command": command})


async def test_session_id_first_question_answer_and_result(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([ask_call()], ""), ([], "all done")])
    session = await harness.event("session")
    assert session["session_id"] and session["resumed"] is False
    turn = await harness.event("turn_started")
    question = await harness.event("question")
    assert question["kind"] == "ask"
    assert question["questions"] == [{"id": "q0", "question": "Proceed?", "choices": ["yes", "no"]}]
    harness.send({"cmd": "answer", "question_id": question["question_id"], "answers": ["yes"]})
    completed = await harness.event("turn_completed")
    assert completed["turn_id"] == turn["turn_id"]
    assert completed["stop_reason"] == "end_turn"
    assert completed["result"] == "all done"
    assert "yes" in str(harness.model.seen[1])
    await harness.finish()


async def test_steering_joins_the_running_turn(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([bash_call("sleep 0.4")], ""), ([], "done")], yolo=True)
    turn = await harness.event("turn_started")
    await harness.event("tool")  # bash-1 pending: the turn is provably running
    harness.send({"cmd": "steer", "turn_id": turn["turn_id"], "text": "also check lint"})
    ack = await harness.event("steer_ack")
    assert ack == {"event": "steer_ack", "turn_id": turn["turn_id"], "delivered": True}
    await harness.event("turn_completed")
    assert "also check lint" in str(harness.model.seen[1])  # delivered inside the same turn
    await harness.finish()


async def test_steer_with_wrong_turn_id_is_not_delivered(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([bash_call("sleep 0.4")], ""), ([], "done")], yolo=True)
    await harness.event("turn_started")
    await harness.event("tool")
    harness.send({"cmd": "steer", "turn_id": "stale", "text": "never enqueued"})
    ack = await harness.event("steer_ack")
    assert ack["delivered"] is False
    await harness.event("turn_completed")
    assert "never enqueued" not in str(harness.model.seen)
    await harness.finish()


async def test_late_steer_never_starts_a_new_turn(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([], "done")])
    await harness.event("turn_started")
    await harness.event("turn_completed")
    with contextlib.suppress(BrokenPipeError):  # the terminal event may already have closed stdin
        harness.send({"cmd": "steer", "turn_id": "stale", "text": "too late"})
    await harness.finish()  # exits without a second turn; a late steer is not a new task
    assert harness.model.calls == 1


async def test_text_steered_during_final_request_reaches_next_request_verbatim(tmp_path, monkeypatch):
    requested, release = asyncio.Event(), asyncio.Event()
    request = FakeModel.request

    async def wait_for_steer(self, *args, **kwargs):
        requested.set()
        await release.wait()
        return await request(self, *args, **kwargs)

    monkeypatch.setattr(FakeModel, "request", wait_for_steer)
    harness = await make_run(monkeypatch, tmp_path, [([], "first"), ([], "second")])
    turn = await harness.event("turn_started")
    await asyncio.wait_for(requested.wait(), 5)
    text = "explain the literal characters \ufffc and \ufffb"
    harness.send({"cmd": "steer", "turn_id": turn["turn_id"], "id": "s", "text": text})
    assert (await harness.event("input_accepted"))["id"] == "s"
    release.set()
    assert (await harness.event("turn_completed"))["result"] == "second"
    await harness.finish()
    assert any(m.get("content") == text for m in harness.model.seen[1])


async def test_permission_allow_runs_the_tool(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([bash_call("touch allowed")], ""), ([], "done")])
    question = await harness.event("question")
    assert question["kind"] == "permission" and question["tool"] == "Bash"
    assert question["choices"] == ["allow", "reject"]
    assert question["arguments"] == {"command": "touch allowed"}  # no blind approvals
    harness.send({"cmd": "permission", "question_id": question["question_id"], "decision": "allow"})
    await harness.event("turn_completed")
    assert (tmp_path / "allowed").exists()
    await harness.finish()


async def test_permission_reject_refuses_the_tool(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([bash_call("touch refused")], ""), ([], "done")])
    question = await harness.event("question")
    harness.send({"cmd": "permission", "question_id": question["question_id"], "decision": "reject"})
    refused = await harness.event("tool")
    while refused["phase"] != "refused":
        refused = await harness.event("tool")
    await harness.event("turn_completed")
    assert not (tmp_path / "refused").exists()
    await harness.finish()


async def test_cancel_settles_the_turn(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([bash_call("sleep 30")], ""), ([], "done")])
    await harness.event("tool")
    harness.send({"cmd": "cancel"})
    completed = await harness.event("turn_completed")
    assert completed["stop_reason"] == "cancelled"
    await harness.finish()


async def test_closed_stdin_dismisses_a_parked_question(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([ask_call()], ""), ([], "done")])
    await harness.event("question")
    harness.eof()
    await harness.event("turn_completed")
    assert DISMISSED in str(harness.model.seen[1])
    await harness.finish()


async def test_resume_continues_the_saved_session(tmp_path, monkeypatch):
    first = await make_run(monkeypatch, tmp_path, [([], "first answer")], prompt="original task")
    session = await first.event("session")
    await first.event("turn_completed")
    await first.finish()
    second = await make_run(monkeypatch, tmp_path, [([], "second answer")], prompt="continue", resume=session["session_id"])
    resumed = await second.event("session")
    assert resumed["session_id"] == session["session_id"]
    assert resumed["resumed"] is True
    completed = await second.event("turn_completed")
    assert completed["result"] == "second answer"
    history = str(second.model.seen[0])
    assert "original task" in history and "first answer" in history
    await second.finish()

    elsewhere = tmp_path / "other-project"
    elsewhere.mkdir()
    wrong_project = await make_run(monkeypatch, tmp_path, [([], "unexpected")], resume=session["session_id"], cwd=str(elsewhere))
    assert (await wrong_project.event("error"))["message"]
    await wrong_project.finish(expected=1)
    assert wrong_project.model.calls == 0


async def test_startup_failure_is_reported_on_the_wire(tmp_path, monkeypatch):
    async def broken(self):
        raise RuntimeError("session hook exploded")

    with monkeypatch.context() as patch:
        patch.setattr("wizolt.agent.engine.Agent.start_session", broken)
        harness = await make_run(patch, tmp_path, [([], "done")])
        sid = (await harness.event("session"))["session_id"]
        failed = await harness.event("turn_failed")
        assert "session hook exploded" in failed["error"]
        await harness.finish(expected=1)

    resumed = await make_run(monkeypatch, tmp_path, [([], "recovered")], resume=sid)
    assert (await resumed.event("turn_completed"))["result"] == "recovered"
    await resumed.finish()


async def test_oversized_stdin_line_is_ignored_and_the_channel_lives(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([ask_call()], ""), ([], "done")])
    question = await harness.event("question")
    os.write(harness._in_w, b"[" * 1500 + b"]" * 1500 + b"\n")
    os.set_blocking(harness._in_w, False)
    payload = b"x" * 70000 + b"\n"  # past the stream reader's limit, drained like the ACP transport
    sent = 0
    while sent < len(payload):
        try:
            sent += os.write(harness._in_w, payload[sent:])
        except BlockingIOError:
            await asyncio.sleep(0.01)
    harness.send({"cmd": "answer", "question_id": question["question_id"], "answers": ["yes"]})
    await harness.event("turn_completed")
    assert "yes" in str(harness.model.seen[1])
    await harness.finish()


async def test_question_after_stdin_eof_dismisses(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([bash_call("touch never")], ""), ([], "done")])
    harness.eof()  # closed before any question parks; a later park must not hang
    refused = await harness.event("tool")
    while refused["phase"] != "refused":
        refused = await harness.event("tool")
    await harness.event("turn_completed")
    assert not (tmp_path / "never").exists()
    await harness.finish()


async def test_cancel_during_startup_skips_the_turn(tmp_path, monkeypatch):
    async def slow_start(self):
        await asyncio.sleep(0.3)

    monkeypatch.setattr("wizolt.agent.engine.Agent.start_session", slow_start)
    harness = await make_run(monkeypatch, tmp_path, [([], "should not run")])
    await harness.event("session")
    harness.send({"cmd": "cancel"})
    completed = await harness.event("turn_completed")
    assert completed["stop_reason"] == "cancelled"
    assert harness.model.calls == 0
    await harness.finish()


async def test_busy_session_reports_an_error(tmp_path, monkeypatch):
    first = await make_run(monkeypatch, tmp_path, [([ask_call()], ""), ([], "done")])
    sid = (await first.event("session"))["session_id"]
    await first.event("question")  # parked on the user: the writable lease is held
    second = await make_run(monkeypatch, tmp_path, [([], "done")], resume=sid)
    error = await second.event("error")
    assert error["message"]
    await second.finish(expected=1)
    first.eof()
    await first.event("turn_completed")
    await first.finish()


async def test_unknown_session_reports_an_error(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([], "done")], resume="20260101000000-000000000000")
    error = await harness.event("error")
    assert error["message"]
    await harness.finish(expected=1)


async def test_plain_mode_prints_only_the_final_answer(tmp_path, monkeypatch, capsys):
    data = {"paths": {"data_dir": str(tmp_path / "data")}}
    monkeypatch.setattr("wizolt.config.ConfigFile.load", lambda path=None: data)
    model = FakeModel([([ask_call()], ""), ([], "plain result")])
    monkeypatch.setattr("wizolt.model.client.ModelClient.request", model.request)
    run = HeadlessRun("go", cwd=str(tmp_path), json_mode=False)
    assert await run.run() == 0
    assert capsys.readouterr().out == "plain result\n"
    assert DISMISSED in str(model.seen[1])  # no stdin channel: questions dismiss, never block


async def test_sessions_lists_saved_sessions(tmp_path, monkeypatch, capsys):
    from wizolt.ui.headless import main

    first = await make_run(monkeypatch, tmp_path, [([], "answer")])
    session = await first.event("session")
    await first.event("turn_completed")
    await first.finish()
    monkeypatch.chdir(tmp_path)
    assert main(["sessions", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert session["session_id"] in [entry["session_id"] for entry in listed["sessions"]]


async def test_resume_exposes_retained_subagent_to_tools(tmp_path, monkeypatch):
    from wizolt.agent.engine import Agent
    from wizolt.agent.lifecycle import close_agent_resources, create_session

    monkeypatch.setattr("wizolt.config.ConfigFile.load", lambda path=None: {"paths": {"data_dir": str(tmp_path / "data")}})
    monkeypatch.setattr("wizolt.model.client.ModelClient.request", FakeModel([([], "child result")]).request)
    root = Agent(create_session(cwd=str(tmp_path)))
    try:
        entry = await root.session.subagents.spawn(root.session, "worker", "child task")
        await entry.task
        child_uid = entry.agent.session.uid
    finally:
        await close_agent_resources(root)
        root.session.close()

    payload = {"action": "report", "agent_id": child_uid}
    report = ToolCall("report", "Subagent", [payload], payload=payload)
    resumed = await make_run(monkeypatch, tmp_path, [([report], ""), ([], "done")], resume=root.session.uid)
    await resumed.event("turn_completed")
    assert any("child result" in str(message["content"]) for message in resumed.model.seen[-1] if message.get("tool_call_id") == "report")
    await resumed.finish()


def test_wires_prints_supported_protocols(capsys):
    from wizolt.__main__ import main
    from wizolt.config import PROVIDER_API_CHOICES

    assert main(["wires"]) == 0
    assert capsys.readouterr().out.splitlines() == list(PROVIDER_API_CHOICES)
    assert main(["wires", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"wires": list(PROVIDER_API_CHOICES)}


async def test_cancelled_ask_and_turn_refuse_further_input(tmp_path, monkeypatch):
    harness = await make_run(monkeypatch, tmp_path, [([ask_call()], ""), ([], "unexpected")])
    question = await harness.event("question")
    turn = question["turn_id"]
    harness.send({"id": "cancel", "cmd": "cancel", "turn_id": turn})
    harness.send({"id": "late-answer", "cmd": "answer", "question_id": question["question_id"], "answers": ["yes"]})
    harness.send({"id": "late-steer", "cmd": "steer", "turn_id": turn, "text": "new task"})
    assert (await harness.event("input_accepted"))["id"] == "cancel"
    assert (await harness.event("input_rejected"))["reason"] == "question_cancelled"
    assert (await harness.event("input_rejected"))["reason"] == "turn_not_active"
    assert (await harness.event("turn_completed"))["stop_reason"] == "cancelled"
    await harness.finish()
    assert harness.model.calls == 1


async def test_receipts_survive_capacity_without_reapplying_input(tmp_path, monkeypatch):
    monkeypatch.setattr("wizolt.ui.headless.inputs.RunInput.MAX_RECEIPTS", 1)
    harness = await make_run(monkeypatch, tmp_path, [([ask_call()], ""), ([], "done")])
    question = await harness.event("question")
    steer = {"cmd": "steer", "turn_id": question["turn_id"], "text": "keep the diff small", "id": "one"}
    harness.send(steer)
    accepted = await harness.event("input_accepted")
    harness.send({**steer, "id": "two", "text": "discard this input"})
    assert (await harness.event("input_rejected"))["reason"] == "input_limit"
    harness.send(steer)
    assert await harness.event("input_accepted") == accepted
    harness.eof()
    await harness.event("turn_completed")
    await harness.finish()
    messages = str(harness.model.seen[-1])
    assert messages.count("keep the diff small") == 1 and "discard this input" not in messages

async def test_resume_uses_current_project_when_session_ids_collide(tmp_path, monkeypatch):
    from pathlib import Path

    from wizolt.config import Config
    from wizolt.session import Session, SessionSnapshotStore

    data = str(tmp_path / "data")
    paths = {}
    for name in ("first", "second"):
        cwd = tmp_path / name
        cwd.mkdir()
        session = Session(uid="saved-session", cwd=str(cwd), config=Config(data_dir=data))
        try:
            session.messages.append({"role": "user", "content": f"history from {name}"})
            await session.save_snapshot()
        finally:
            session.close()
        paths[name] = Path(SessionSnapshotStore.session_path(data, str(cwd), session.uid))

    first_match = Path(SessionSnapshotStore.find_session_path(data, "saved-session"))
    target = next(name for name, path in paths.items() if path != first_match)
    untouched = first_match.read_bytes()
    for options in ({"resume": "saved-session"}, {"last": True}):
        run = await make_run(monkeypatch, tmp_path, [([], "ok")], cwd=str(tmp_path / target), **options)
        event = await run.event("session")
        await run.event("turn_completed")
        await run.finish()
        assert event["cwd"] == str(tmp_path / target)
        assert f"history from {target}" in str(run.model.seen)
        assert first_match.read_bytes() == untouched

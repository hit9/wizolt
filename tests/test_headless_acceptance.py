"""Headless acceptance: a plain script drives `wizolt run` over pipes -- no PTY, no ACP, no TUI.

The real subprocess is started exactly as a bot would start it. The model's external boundary is
a local stub chat-completions server (non-streaming), so the full turn -- approval, steering,
question, result, resume in a second process -- runs deterministically without any provider API.
"""

import asyncio
import json
import os
import pty
import signal
import sys

_PIPE = asyncio.subprocess.PIPE


class StubModel:
    """Scripted chat completions over localhost HTTP; records every request body it served."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.paths = []

    async def handle(self, reader, writer):
        self.paths.append((await reader.readline()).decode().split()[1])
        headers = {}
        while True:
            line = await reader.readline()
            if line in (b"\r\n", b"\n", b""):
                break
            name, _, value = line.decode().partition(":")
            headers[name.lower()] = value.strip()
        body = await reader.readexactly(int(headers.get("content-length", "0")))
        self.requests.append(json.loads(body))
        scripted = self.responses.pop(0) if self.responses else {"content": "(fallback)"}
        message = {"role": "assistant", "content": scripted.get("content")}
        if scripted.get("tool_calls"):
            message["tool_calls"] = scripted["tool_calls"]
        payload = {
            "id": "chatcmpl-stub",
            "object": "chat.completion",
            "created": 0,
            "model": "stub-model",
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if scripted.get("tool_calls") else "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        data = json.dumps(payload).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(data)).encode() + b"\r\nConnection: close\r\n\r\n" + data)
        await writer.drain()
        writer.close()


def stub_config(tmp_path, server):
    port = server.sockets[0].getsockname()[1]
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'[paths]\ndata_dir = "{tmp_path / "data"}"\n'
        f'[provider]\nurl = "http://127.0.0.1:{port}/v1"\nkey = "stub-key"\nmodel = "stub-model"\napi = "chat"\nstream = false\n'
    )
    return cfg


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


async def read_event(proc, kind, timeout=30):
    while True:
        line = await asyncio.wait_for(proc.stdout.readline(), timeout)
        assert line, f"EOF waiting for {kind}"
        event = json.loads(line)
        if event.get("event") == kind:
            return event


def send(proc, command):
    proc.stdin.write((json.dumps(command) + "\n").encode())


async def test_script_drives_a_full_turn_and_resumes(tmp_path):
    stub = StubModel(
        [
            {"tool_calls": [tool_call("bash-1", "Bash", {"command": "sleep 0.6"})]},
            {"tool_calls": [tool_call("ask-1", "Ask", {"questions": [{"question": "Proceed?", "choices": ["yes", "no"], "previews": ["Apply the fix", "Explain only"], "recommended": 0}, {"question": "Which versions?"}]})]},
            {"content": "fixed it"},
            {"content": '{"operations":[]}'},
            {"content": "continued"},
            {"content": '{"operations":[]}'},
        ]
    )
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)
    cfg = stub_config(tmp_path, server)
    with cfg.open("a") as config:
        config.write("\n[memory]\nenabled = true\n")

    async def start(*extra):
        return await asyncio.create_subprocess_exec(
            sys.executable, "-m", "wizolt", "run", "--json", "--config", str(cfg), *extra,
            stdin=_PIPE, stdout=_PIPE, stderr=_PIPE, cwd=str(tmp_path),
        )

    try:
        task = tmp_path / "task with spaces.md"
        task.write_text("排查失败的测试\n保留文字 \ufffc 和 \ufffb", encoding="utf-8")
        proc = await start("--prompt-file", str(task))
        stderr1 = asyncio.create_task(proc.stderr.read())  # keep the pipe drained so diagnostics never block the child
        session = await read_event(proc, "session")
        sid = session["session_id"]
        assert sid and session["resumed"] is False
        turn = await read_event(proc, "turn_started")
        await read_event(proc, "tool")  # bash-1 pending
        approval = await read_event(proc, "question")
        assert approval["kind"] == "permission"
        assert approval["arguments"] == {"command": "sleep 0.6"}
        assert turn["session_id"] == sid and approval["turn_id"] == turn["turn_id"]
        proc.stdin.write(b"allow\n")

        async def receipt(command, reason=None):
            send(proc, command)
            reply = await read_event(proc, "input_rejected" if reason else "input_accepted")
            assert reply["id"] == command["id"]
            assert reply.get("reason") == reason
            return reply

        # Keep the turn parked while we exercise retries. A business answer cannot run Bash.
        wrong = {"id": "business", "cmd": "answer", "question_id": approval["question_id"], "answers": ["allow"]}
        await receipt(wrong, "wrong_question_kind")
        steer = {"id": "s1", "cmd": "steer", "turn_id": turn["turn_id"], "text": "先解释原因"}
        invalid = await receipt({**steer, "id": "x" * 129}, "invalid_id")
        assert invalid["turn_id"] == turn["turn_id"]
        await receipt({**steer, "id": "stale", "turn_id": "old"}, "turn_not_active")
        accepted = await receipt(steer)
        assert accepted["turn_id"] == turn["turn_id"]
        assert await receipt(dict(reversed(steer.items()))) == accepted
        await receipt({**steer, "text": "different"}, "id_conflict")
        permission = {"id": "p1", "cmd": "permission", "question_id": approval["question_id"], "decision": "allow"}
        await receipt({**permission, "id": "bad", "decision": "yes"}, "invalid_decision")
        await receipt(permission)

        question = await read_event(proc, "question")
        assert question["kind"] == "ask" and question["turn_id"] == turn["turn_id"]
        assert question["questions"][0]["recommended"] == 0
        assert question["questions"][0]["previews"] == ["Apply the fix", "Explain only"]
        proc.stdin.write(b"yes\n")
        q0, q1 = (q["id"] for q in question["questions"])
        # Retry an earlier rejection after its question has already settled.
        await receipt(wrong, "wrong_question_kind")
        await receipt({**permission, "id": "p2"}, "already_answered")
        answer = {"id": "a1", "cmd": "answer", "question_id": question["question_id"], "answers": {q1: "最近两个版本", q0: "yes"}}
        await receipt({**answer, "id": "bad-shape", "answers": {q0: "yes"}}, "invalid_answers")
        await receipt({**answer, "id": "bad-choice", "answers": {q0: "maybe", q1: "two"}}, "invalid_choice")
        await receipt({**permission, "id": "wrong-target", "question_id": question["question_id"]}, "wrong_question_kind")
        await receipt({**answer, "id": "unknown", "question_id": "unissued"}, "unknown_question")
        # Both copies arrive before the child can exit. Each must get the original receipt.
        send(proc, answer)
        send(proc, answer)
        ack = await read_event(proc, "input_accepted")
        assert ack["id"] == "a1" and ack["question_id"] == question["question_id"]
        assert await read_event(proc, "input_accepted") == ack
        completed = await read_event(proc, "turn_completed")
        assert completed["stop_reason"] == "end_turn"
        assert completed["result"] == "fixed it"
        assert await asyncio.wait_for(proc.wait(), 15) == 0
        hints = [json.loads(line) for line in (await stderr1).splitlines() if line.startswith(b"{")]
        assert [(h["cmd"], h["question_id"]) for h in hints] == [("permission", approval["question_id"]), ("answer", question["question_id"])]
        assert hints[0]["decision"] not in ("allow", "reject")
        assert set(hints[1]["answers"]) == {q0, q1}
        assert completed["model"] == "stub-model" and completed["wire"] == "chat"
        assert completed["usage"] == completed["session_usage"]
        assert completed["usage"]["total_tokens"] == 6
        assert len(stub.requests) == 4
        assert stub.requests[3]["messages"][:-2] == stub.requests[2]["messages"]
        assert "operations" in stub.requests[3]["messages"][-1]["content"]
        assert any(m.get("content") == task.read_text() for m in stub.requests[0]["messages"])
        assert json.dumps(stub.requests[1]["messages"], ensure_ascii=False).count("先解释原因") == 1
        answers_seen = json.dumps(stub.requests[2]["messages"], ensure_ascii=False)
        assert "最近两个版本" in answers_seen and "yes" in answers_seen

        # After the process exited, the same session id continues in a fresh process.
        proc2 = await start("--resume", sid, "continue")
        stderr2 = asyncio.create_task(proc2.stderr.read())
        resumed = await read_event(proc2, "session")
        assert resumed["session_id"] == sid and resumed["resumed"] is True
        completed2 = await read_event(proc2, "turn_completed")
        assert completed2["result"] == "continued"
        assert completed2["usage"]["total_tokens"] == 2 and completed2["session_usage"]["total_tokens"] == 8
        assert await asyncio.wait_for(proc2.wait(), 15) == 0
        await stderr2
        assert "fixed it" in json.dumps(stub.requests[4])

        listing = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "wizolt", "sessions", "--json", "--config", str(cfg),
            stdin=_PIPE, stdout=_PIPE, stderr=_PIPE, cwd=str(tmp_path),
        )
        out, _ = await asyncio.wait_for(listing.communicate(), 15)
        assert sid in [entry["session_id"] for entry in json.loads(out)["sessions"]]
    finally:
        server.close()
        await server.wait_closed()


async def test_sigterm_settles_the_turn_and_leaves_it_resumable(tmp_path):
    stub = StubModel(
        [
            {"tool_calls": [tool_call("bash-1", "Bash", {"command": "sleep 30"})]},
            {"content": "after the signal"},
        ]
    )
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)
    cfg = stub_config(tmp_path, server)

    async def start(*extra):
        return await asyncio.create_subprocess_exec(
            sys.executable, "-m", "wizolt", "run", "--json", "--yolo", "--config", str(cfg), *extra,
            stdin=_PIPE, stdout=_PIPE, stderr=_PIPE, cwd=str(tmp_path),
        )

    try:
        proc = await start("a long task")
        stderr1 = asyncio.create_task(proc.stderr.read())
        sid = (await read_event(proc, "session"))["session_id"]
        await read_event(proc, "tool")  # the sleep is running
        proc.send_signal(signal.SIGTERM)
        completed = await read_event(proc, "turn_completed")
        assert completed["stop_reason"] == "cancelled"
        assert await asyncio.wait_for(proc.wait(), 15) == 0
        await stderr1

        # The lease was released: the same session continues in a fresh process.
        proc2 = await start("--resume", sid, "continue")
        stderr2 = asyncio.create_task(proc2.stderr.read())
        assert (await read_event(proc2, "session"))["resumed"] is True
        assert (await read_event(proc2, "turn_completed"))["result"] == "after the signal"
        assert await asyncio.wait_for(proc2.wait(), 15) == 0
        await stderr2
    finally:
        server.close()
        await server.wait_closed()


async def test_redirected_stdio_dismisses_questions_and_flushes_result(tmp_path):
    stub = StubModel([
        {"tool_calls": [tool_call("ask-1", "Ask", {"questions": [{"question": "Continue?"}]})]},
        {"content": "done"},
    ])
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)
    async with server:
        cfg = stub_config(tmp_path, server)
        commands = tmp_path / "commands.jsonl"
        commands.write_text('{"cmd":"steer","turn_id":"stale","text":"ignore"}')
        events = tmp_path / "events.jsonl"
        with commands.open("rb") as source, events.open("wb") as target:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "wizolt", "run", "--json", "--config", str(cfg), "go",
                stdin=source, stdout=target, stderr=_PIPE, cwd=tmp_path,
            )
            _, errors = await asyncio.wait_for(proc.communicate(), 30)
        assert proc.returncode == 0, errors
        lines = [json.loads(line) for line in events.read_text().splitlines()]
        assert lines[0]["event"] == "session"
        assert any(line["event"] == "steer_ack" and not line["delivered"] for line in lines)
        assert lines[-1]["result"] == "done"


async def test_slow_pipe_consumer_gets_complete_terminal_event(tmp_path):
    answer = "large result " * 40_000
    stub = StubModel([{"content": answer}])
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)
    async with server:
        cfg = stub_config(tmp_path, server)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "wizolt", "run", "--json", "--config", str(cfg), "go",
            stdin=asyncio.subprocess.DEVNULL, stdout=_PIPE, stderr=_PIPE, cwd=tmp_path,
        )
        await read_event(proc, "turn_started")
        # Leave the writer with more data than fits in the kernel pipe and asyncio's read buffer.
        await asyncio.wait_for(proc.stdout.readexactly(1024), 15)
        await asyncio.sleep(0.1)
        out, errors = await asyncio.wait_for(proc.communicate(), 30)
        assert proc.returncode == 0, errors
        completed = json.loads(out.splitlines()[-1])
        assert completed["event"] == "turn_completed" and completed["result"] == answer.strip()


async def test_run_uses_selected_route_and_preserves_saved_choices(tmp_path):
    from wizolt.agent.lifecycle import load_session
    from wizolt.config import Config, ConfigFile
    from wizolt.session.overrides import record_provider_override

    default, work = StubModel([]), StubModel([])
    default_server = await asyncio.start_server(default.handle, "127.0.0.1", 0)
    work_server = await asyncio.start_server(work.handle, "127.0.0.1", 0)
    async with default_server, work_server:
        cfg = tmp_path / "config.toml"
        entries = []
        for name, server in (("default", default_server), ("work", work_server)):
            port = server.sockets[0].getsockname()[1]
            api = "responses" if name == "default" else "chat"
            entries.append(
                f'[provider.{name}]\nurl = "http://127.0.0.1:{port}/v1"\n'
                f'key = "stub"\nmodel = "{name}-model"\napi = "{api}"\nstream = false\n'
            )
        data_dir = str(tmp_path / "data")
        cfg.write_text(f'[paths]\ndata_dir = "{data_dir}"\n[memory]\nenabled = false\n' + "".join(entries))

        async def run(*args, cwd=tmp_path, expected=0):
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "wizolt", "run", "--json", "--config", str(cfg), *args, "go",
                stdin=asyncio.subprocess.DEVNULL, stdout=_PIPE, stderr=_PIPE, cwd=cwd,
            )
            out, errors = await asyncio.wait_for(proc.communicate(), 30)
            assert proc.returncode == expected, errors
            return [json.loads(line) for line in out.splitlines()]

        assert (await run("--provider", "missing", expected=1))[0]["event"] == "error"
        assert (await run("-c", expected=1))[0]["event"] == "error"
        assert await run("--wire", "missing", expected=2) == []
        first = await run("--provider", "work", "--model", "fresh-override")
        sid = first[0]["session_id"]
        assert [req["model"] for req in work.requests] == ["fresh-override"]

        # Record the same durable choices as an interactive /provider and /model switch.
        config = Config.from_dict(ConfigFile.load(str(cfg)))
        session = load_session(sid, config=config, cwd=str(tmp_path))
        try:
            config.active_provider = "work"
            record_provider_override(session, "active_provider", "work")
            record_provider_override(session, "model", "saved-model")
            await session.save_snapshot()
        finally:
            session.close()

        other_project = tmp_path / "other"
        other_project.mkdir()
        assert (await run("--last", cwd=other_project, expected=1))[0]["event"] == "error"
        assert await run("-c", "--resume", sid, expected=2) == []
        overridden = await run("-c", "--provider", "default", "--model", "temporary-model", "--wire", "chat")
        assert overridden[0]["session_id"] == sid and overridden[0]["resumed"]
        assert [req["model"] for req in default.requests] == ["temporary-model"]
        assert default.paths == ["/v1/chat/completions"]
        assert (await run("--last"))[0]["session_id"] == sid
        assert work.requests[-1]["model"] == "saved-model"


async def test_provider_and_model_listings(tmp_path):
    paths = []

    async def list_models(reader, writer):
        paths.append((await reader.readline()).split()[1])
        await reader.readuntil(b"\r\n\r\n")
        body = json.dumps({"object": "list", "data": [{"id": "extra"}, {"id": "remote"}]}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(list_models, "127.0.0.1", 0)
    async with server:
        cfg = tmp_path / "config.toml"
        port = server.sockets[0].getsockname()[1]
        cfg.write_text(
            f'[paths]\ndata_dir = "{tmp_path / "data"}"\n'
            '[provider]\nactive = "offline"\n[provider.offline]\nmodel = "local-model"\n'
            f'[provider.work]\nurl = "http://127.0.0.1:{port}/v1"\nkey = "stub-key"\n'
            'model = "work-model"\navailable_models = ["extra", "work-model"]\n'
        )

        async def run(*args, expected=0):
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "wizolt", *args, "--config", str(cfg),
                stdin=asyncio.subprocess.DEVNULL, stdout=_PIPE, stderr=_PIPE, cwd=tmp_path,
            )
            out, err = await asyncio.wait_for(proc.communicate(), 15)
            assert proc.returncode == expected, err
            return out.decode()

        assert json.loads(await run("providers", "--json")) == {"providers": ["offline", "work"]}
        assert (await run("models")).splitlines() == ["local-model"]
        assert await run("models", "--provider", "missing", expected=1) == ""
        assert paths == []
        assert json.loads(await run("models", "--provider", "work", "--json")) == {"models": ["work-model", "extra", "remote"]}
        assert paths == [b"/v1/models"]
        assert not list((tmp_path / "data").rglob("*.jsonl"))


async def test_step_limit_exit_and_resume(tmp_path):
    limit_text = "Stopped after max_agent_steps=1"
    stub = StubModel([{"tool_calls": [tool_call("ask-1", "Ask", {"questions": [{"question": "Which file?"}]})]}, {"content": limit_text}])
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)
    async with server:
        cfg = stub_config(tmp_path, server)
        with cfg.open("a") as config:
            config.write("\n[runtime]\nmax_agent_steps = 1\n")
        async def start(*args):
            return await asyncio.create_subprocess_exec(
                sys.executable, "-m", "wizolt", "run", "--json", "--config", str(cfg), *args,
                stdin=_PIPE, stdout=_PIPE, stderr=_PIPE, cwd=tmp_path,
            )

        proc = await start("review the file")
        question = await read_event(proc, "question")
        send(proc, {"cmd": "steer", "id": "s", "turn_id": question["turn_id"], "text": "explain the cause first"})
        assert (await read_event(proc, "input_accepted"))["id"] == "s"
        send(proc, {"cmd": "answer", "id": "a", "question_id": question["question_id"], "answers": {"q0": "file.txt"}})
        stopped = await read_event(proc, "turn_completed")
        assert await asyncio.wait_for(proc.wait(), 15) == 1
        assert (stopped["event"], stopped["stop_reason"], stopped["result"]) == ("turn_completed", "step_limit", limit_text)
        resumed = await start("-c", "summarize")
        completed = await read_event(resumed, "turn_completed")
        assert await asyncio.wait_for(resumed.wait(), 15) == 0
        assert (completed["stop_reason"], completed["result"]) == ("end_turn", limit_text)
        assert "explain the cause first" in json.dumps(stub.requests[-1]["messages"])


async def test_closing_event_pipe_while_asking_releases_session(tmp_path):
    stub = StubModel([
        {"tool_calls": [tool_call("ask", "Ask", {"questions": [{"question": "Which file?"}]})]},
        {"content": "resumed"},
    ])
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)
    async with server:
        cfg = stub_config(tmp_path, server)
        cmd = (sys.executable, "-m", "wizolt", "run", "--config", str(cfg), "--json")
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, "wb") as sink:
            proc = await asyncio.create_subprocess_exec(*cmd, "ask", stdin=_PIPE, stdout=sink, stderr=_PIPE, cwd=tmp_path)
        reader = asyncio.StreamReader()
        transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(read_fd, "rb"))
        try:
            sid = json.loads(await asyncio.wait_for(reader.readline(), 10))["session_id"]
            while json.loads(await asyncio.wait_for(reader.readline(), 10))["event"] != "question":
                pass
            # The caller still owns stdin. A question whose output is gone cannot be answered.
            transport.close()
            assert await asyncio.wait_for(proc.wait(), 3) == 1
        finally:
            transport.close()
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            proc.stdin.close()
        resumed = await asyncio.create_subprocess_exec(*cmd, "--resume", sid, "continue", stdin=asyncio.subprocess.DEVNULL, stdout=_PIPE, stderr=_PIPE, cwd=tmp_path)
        out, errors = await asyncio.wait_for(resumed.communicate(), 10)
        assert resumed.returncode == 0, errors
        assert json.loads(out.splitlines()[-1])["result"] == "resumed"


async def test_json_run_preserves_callers_terminal_mode(tmp_path):
    stub = StubModel([{"content": "done"}])
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)
    async with server:
        cfg = stub_config(tmp_path, server)
        master, terminal = pty.openpty()
        try:
            assert os.get_blocking(terminal)
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "wizolt", "run", "--json", "--config", str(cfg), "go",
                stdin=terminal, stdout=terminal, stderr=_PIPE, cwd=tmp_path,
            )
            _, errors = await asyncio.wait_for(proc.communicate(), 10)
            assert proc.returncode == 0, errors
            assert os.get_blocking(terminal)
        finally:
            os.close(terminal)
            os.close(master)

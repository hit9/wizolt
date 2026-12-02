import asyncio
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from agent_harness import promote_bash_between_writes

import wizolt.ui.render as render_module
from wizolt.agent.context import ContextManager
from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import close_agent_resources
from wizolt.agent.runner import ToolRunner
from wizolt.base import LogBlock, LogLine, LogRole, ToolCall, ToolError
from wizolt.session import Session
from wizolt.session.jobs import BackgroundJob
from wizolt.tools import BashTool, JobTool, Tool, tool_payload, toolblocks, tooloutput
from wizolt.tools.toolblocks import ToolDisplay
from wizolt.ui.cli import CommandLoop
from wizolt.ui.cli.commands import ps_command
from wizolt.ui.render import BashLivePreview, LiveSpark, Theme, UiPrinter


def session(tmp_path):
    return Session(cwd=str(tmp_path))


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({}, "unknown action"),
        ({"action": "unknown"}, "unknown action"),
        ({"action": "start", "command": "  "}, "non-empty command"),
        ({"action": "status"}, "job id required"),
        ({"action": "status", "job": "job.99"}, "unknown job"),
    ],
)
async def test_job_validation_errors_are_actionable(tmp_path, payload, message):
    with pytest.raises(ToolError, match=message):
        await JobTool(session(tmp_path), [payload]).call()


async def test_job_wait_and_list_report_completed_output(tmp_path):
    s = session(tmp_path)
    assert await JobTool(s, [{"action": "list"}]).call() == "No jobs."
    await JobTool(s, [{"action": "start", "command": "printf completed"}]).call()

    waited = await JobTool(s, [{"action": "wait", "job": "job.1", "timeout": 2}]).call()
    listed = await JobTool(s, [{"action": "list"}]).call()

    assert "Status: done" in waited
    assert "Exit code: 0" in waited
    assert "--- output ---\ncompleted" in waited
    assert "| id | status | exit | elapsed | command |" in listed
    assert "| job.1 | done | 0 |" in listed and "printf completed |" in listed


def test_finished_job_reports_a_frozen_elapsed():
    """`Job(list)` and `Job(status)` show how long the job ran, not how long ago it started: the
    clock stops when the process does."""
    job = BackgroundJob(
        id="job.1",
        command="true",
        process=SimpleNamespace(poll=lambda: 0, stdin=None),
        log_path="",
        started_at=time.monotonic(),
    )
    job.update_status()

    first = job.elapsed()
    time.sleep(0.05)

    assert job.status == "done"
    assert job.elapsed() == first


async def test_job_wait_is_bounded_and_says_the_job_is_still_running(tmp_path, monkeypatch):
    """Backgrounding hands control back to the agent; waiting must not take it away for good.
    A wait ends at the model's timeout or at MAX_WAIT, whichever is shorter, and a job that
    outlives it is reported as still running rather than looking like it finished."""
    s = session(tmp_path)
    # Sub-second budgets keep the waits real but fast: each wait parks for 0.2s (the poll
    # interval is 0.1s), and the ceiling clamps even an absurd requested timeout.
    monkeypatch.setattr(JobTool, "DEFAULT_WAIT", 0.2)
    monkeypatch.setattr(JobTool, "MAX_WAIT", 0.2)
    await JobTool(s, [{"action": "start", "command": "sleep 30"}]).call()

    for payload, reason in (
        ({}, "(the 0.2s wait ended)"),
        ({"timeout": 0}, "(the 0.2s wait ended)"),
        ({"timeout": 3600}, "(the wait ended at the 0.2s cap)"),
    ):
        started = time.monotonic()
        waited = await JobTool(s, [{"action": "wait", "job": "job.1", **payload}]).call()
        elapsed = time.monotonic() - started

        assert elapsed < 2, f"wait with {payload} blocked for {elapsed:.1f}s"
        assert elapsed >= 0.15  # the budget was actually spent, not skipped
        assert "Status: running" in waited
        assert f"Still running {reason};" in waited
        assert "Exit code:" not in waited

    # A status without a timeout never waited, so it must not say a wait ended.
    polled = await JobTool(s, [{"action": "status", "job": "job.1"}]).call()
    assert "Still running; any output above is partial" in polled
    assert "wait ended" not in polled

    # status with a timeout goes through the same budget.
    started = time.monotonic()
    assert "Still running" in await JobTool(s, [{"action": "status", "job": "job.1", "timeout": 3600}]).call()
    assert time.monotonic() - started < 2

    await JobTool(s, [{"action": "kill", "job": "job.1"}]).call()


async def test_job_wait_honours_a_longer_model_timeout_up_to_the_ceiling(tmp_path, monkeypatch):
    s = session(tmp_path)
    # The job outlives the default budget by a wide margin, so only a longer timeout sees it
    # through; the elapsed-time range pins that the wait really parked.
    monkeypatch.setattr(JobTool, "DEFAULT_WAIT", 0.1)
    monkeypatch.setattr(JobTool, "MAX_WAIT", 900)
    await JobTool(s, [{"action": "start", "command": "sleep 0.5; printf slow-done"}]).call()

    # The default would have given up at 0.1s; asking for 30 sees the job through to the end.
    started = time.monotonic()
    waited = await JobTool(s, [{"action": "wait", "job": "job.1", "timeout": 30}]).call()

    assert 0.3 < time.monotonic() - started < 5
    assert "Status: done" in waited
    assert "--- output ---\nslow-done" in waited
    assert JobTool(s, [{"action": "wait", "job": "job.1"}]).wait_budget({}) == 0.1  # DEFAULT_WAIT
    assert JobTool(s, [{"action": "wait", "job": "job.1"}]).wait_budget({"timeout": 3600}) == 900  # MAX_WAIT
    # A non-numeric timeout is named in the error rather than surfacing as a bare int() ValueError.
    with pytest.raises(ToolError, match="whole number of seconds"):
        await JobTool(s, [{"action": "wait", "job": "job.1", "timeout": "1m"}]).call()
    # The same call reports itself as non-blocking, so the runner's pre-block never raises on it.
    assert JobTool(s, [{"action": "wait", "job": "job.1", "timeout": "1m"}]).blocks_agent() is False


def test_job_wait_budget_is_always_capped_at_sixty_seconds(tmp_path):
    tool = JobTool(session(tmp_path), [{"action": "wait", "job": "job.1"}])

    assert tool.wait_budget({}) == 20
    assert tool.wait_budget({"timeout": 0}) == 20
    assert tool.wait_budget({"timeout": 19}) == 19
    assert tool.wait_budget({"timeout": 20}) == 20
    assert tool.wait_budget({"timeout": 61}) == 60
    assert tool.wait_budget({"timeout": 3600}) == 60
    assert "capped at 60s" in JobTool.params_schema()["properties"]["timeout"]["description"]


def test_bash_schema_guides_composition_and_tool_choice_without_assuming_ripgrep():
    text = BashTool.DESCRIPTION

    assert "dependent steps with &&, ||, or |" in text
    assert "unrelated work as separate tool calls in the same response" in text
    assert "Use Read when editable numbered source is useful" in text
    assert "Write source with Edit, not shell redirection" in text
    assert "continues as a Job" in text
    assert "prefer rg" not in text.lower()


async def test_job_wait_is_interruptible_and_leaves_the_job_running(tmp_path, monkeypatch):
    """Cancelling the turn abandons a Job wait and nothing else: the command keeps running and
    stays addressable, which is the whole point of having backgrounded it.

    The runner does not report cancellation until the wait has actually unwound -- the awaited
    invocation is the proof, not the request to stop."""
    s = session(tmp_path)
    monkeypatch.setattr(JobTool, "MAX_WAIT", 900)
    runner = ToolRunner(s, ContextManager(s), output_fn=lambda text: None)
    await JobTool(s, [{"action": "start", "command": "sleep 60"}]).call()
    tool = JobTool(s, [{"action": "wait", "job": "job.1", "timeout": 900}])
    waiting = asyncio.Event()
    await_process = tool._await_process

    async def mark_waiting(job, payload):
        waiting.set()
        return await await_process(job, payload)

    monkeypatch.setattr(tool, "_await_process", mark_waiting)

    call = asyncio.ensure_future(runner.call_tool(tool))
    await asyncio.wait_for(waiting.wait(), timeout=2)
    started = time.monotonic()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert time.monotonic() - started < 3
    assert s.jobs["job.1"].process.poll() is None  # the job itself survives the interrupt
    await JobTool(s, [{"action": "kill", "job": "job.1"}]).call()


async def test_job_wait_streams_log_tail_to_live_output(tmp_path, monkeypatch):
    """A wait streams the job's log tail into the live preview in increments, and closes the
    region when the wait ends.

    The child outlives its own output and exits only once the wait has seen it: a job that merely
    sleeps for a fixed spell can finish before the poll loop takes its first look on a loaded
    runner, and the wait would then stream nothing through no fault of the code under test.
    """
    s = session(tmp_path)
    monkeypatch.setattr(JobTool, "POLL_INTERVAL", 0.01)
    command = "printf 'line one\\nline two\\n'; while [ ! -f seen ]; do sleep 0.01; done"
    await JobTool(s, [{"action": "start", "command": command}]).call()
    events = []
    tool = JobTool(s, [{"action": "wait", "job": "job.1", "timeout": 5}])

    def observe(stream, text):
        events.append((stream, text))
        if stream == "output":
            (tmp_path / "seen").touch()  # release the child, ending the wait

    tool.live_output = observe

    await tool.call()

    assert events[-1] == ("", "")
    deltas = [text for stream, text in events if stream == "output"]
    assert deltas, "no output was streamed into the live preview"
    assert "".join(deltas) == "line one\nline two\n"  # 增量拼接后恰好是全部输出
    await JobTool(s, [{"action": "kill", "job": "job.1"}]).call()


async def test_job_wait_streams_short_log_incrementally_without_duplicates(tmp_path, monkeypatch):
    """A short log appended in two phases spaced past the live interval streams each increment
    exactly once: the second tail is a continuation of the first, never a repeat of the whole
    frame."""
    s = session(tmp_path)
    monkeypatch.setattr(JobTool, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(JobTool, "LIVE_INTERVAL", 0.01)
    # Each phase waits to be observed rather than sleeping a fixed spell: that is what makes the
    # two increments separate reads of the log, instead of one read that happened to catch both.
    command = "printf 'one\\n'; while [ ! -f seen-0 ]; do sleep 0.01; done; printf 'two\\n'; while [ ! -f seen-1 ]; do sleep 0.01; done"
    await JobTool(s, [{"action": "start", "command": command}]).call()
    events = []
    tool = JobTool(s, [{"action": "wait", "job": "job.1", "timeout": 5}])
    prefix = ""

    def observe(stream, text):
        nonlocal prefix
        events.append((stream, text))
        if stream != "output":
            return
        prefix += text
        if prefix == "one\n":
            (tmp_path / "seen-0").touch()
        if prefix == "one\ntwo\n":
            (tmp_path / "seen-1").touch()

    tool.live_output = observe

    await tool.call()

    deltas = [text for stream, text in events if stream == "output"]
    assert deltas == ["one\n", "two\n"]  # each increment exactly once, never a repeated frame
    await JobTool(s, [{"action": "kill", "job": "job.1"}]).call()


async def test_job_wait_keeps_streaming_after_log_outgrows_tail_window(tmp_path, monkeypatch):
    """Partial writes stream incrementally, then overflow replaces the visible tail.

    The child waits for each phase to be observed: neither callback chunk sizes nor CI scheduling
    are guaranteed, so a fixed sleep cannot establish which log contents the wait has seen.
    """
    s = session(tmp_path)
    monkeypatch.setattr(JobTool, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(JobTool, "LIVE_INTERVAL", 0.01)
    script = """import sys, time
from pathlib import Path
for index, text in enumerate(('a' * 4096, 'a' * 1904, 'b' * 4000)):
    sys.stdout.write(text)
    sys.stdout.flush()
    while not Path(f'seen-{index}').exists():
        time.sleep(0.01)
"""
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
    await JobTool(s, [{"action": "start", "command": command}]).call()
    events = []
    tool = JobTool(s, [{"action": "wait", "job": "job.1", "timeout": 10}])
    expected_tail = "..." + "a" * 3997 + "b" * 4000
    prefix = ""

    def observe(stream, text):
        nonlocal prefix
        events.append((stream, text))
        if stream != "output":
            return
        prefix += text
        if prefix == "a" * 4096:
            (tmp_path / "seen-0").touch()
        if prefix == "a" * 6000:
            (tmp_path / "seen-1").touch()
        if text == expected_tail:
            (tmp_path / "seen-2").touch()

    tool.live_output = observe
    try:
        result = await tool.call()
    finally:
        await JobTool(s, [{"action": "kill", "job": "job.1"}]).call()

    deltas = [text for stream, text in events if stream == "output"]
    assert events[-1] == ("", "")
    assert "".join(text for text in deltas if set(text) == {"a"}) == "a" * 6000
    assert deltas[-1] == expected_tail
    assert "Status: done" in result and "Exit code: 0" in result


async def test_job_wait_stream_clears_when_budget_is_exhausted(tmp_path, monkeypatch):
    """The live region is closed even when the wait ends by running out of budget."""
    s = session(tmp_path)
    monkeypatch.setattr(JobTool, "DEFAULT_WAIT", 0.2)
    monkeypatch.setattr(JobTool, "MAX_WAIT", 0.2)
    monkeypatch.setattr(JobTool, "POLL_INTERVAL", 0.01)
    await JobTool(s, [{"action": "start", "command": "sleep 30"}]).call()
    events = []
    tool = JobTool(s, [{"action": "wait", "job": "job.1"}])
    tool.live_output = lambda stream, text: events.append((stream, text))

    await tool.call()

    assert "Still running" in tool._format(s.jobs["job.1"], {"action": "wait", "job": "job.1"})
    assert events[-1] == ("", "")
    await JobTool(s, [{"action": "kill", "job": "job.1"}]).call()


async def test_job_wait_stream_clears_on_cancel(tmp_path, monkeypatch):
    """Ctrl-C abandons the wait and still closes the live region; the job keeps running."""
    s = session(tmp_path)
    monkeypatch.setattr(JobTool, "MAX_WAIT", 900)
    monkeypatch.setattr(JobTool, "POLL_INTERVAL", 0.01)
    # One line of output so the first poll pushes an event and the cancel fires right away,
    # instead of the loop below waiting out its whole deadline on a silent job.
    await JobTool(s, [{"action": "start", "command": "printf 'x\\n'; sleep 30"}]).call()
    tool = JobTool(s, [{"action": "wait", "job": "job.1", "timeout": 900}])
    events = []
    tool.live_output = lambda stream, text: events.append((stream, text))
    task = asyncio.create_task(tool.call())
    deadline = time.monotonic() + 2
    while not events and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    tool.request_stop()
    await asyncio.wait_for(task, timeout=5)

    assert ("output", "x\n") in events  # 流式输出在 cancel 前已到达
    assert s.jobs["job.1"].process.poll() is None  # 中断只放弃 wait,不杀 job
    assert events[-1] == ("", "")
    await JobTool(s, [{"action": "kill", "job": "job.1"}]).call()


async def test_job_wait_stream_clears_when_job_resolution_fails(tmp_path):
    """A wait on an unknown job raises ToolError and still closes the live region the runner
    already opened."""
    s = session(tmp_path)
    events = []
    tool = JobTool(s, [{"action": "wait", "job": "job.99"}])
    tool.live_output = lambda stream, text: events.append((stream, text))

    with pytest.raises(ToolError, match="unknown job"):
        await tool.call()

    assert events == [("", "")]


def _job_call_lines(blocks) -> list[str]:
    """The `Job ...` root lines among the emitted blocks, in order."""
    return [line[0].text for block in blocks if isinstance(block, LogBlock) for line in block.walk() if line[0].label == "Job"]


async def test_job_wait_prints_call_line_before_blocking(tmp_path, monkeypatch):
    """A Job wait blocks the agent with no live stream, so under yolo the runner prints the call
    line as soon as the wait starts -- before the result lands -- so the user can see the agent is
    waiting instead of a blank screen. The finish block then hangs its children under that root."""
    monkeypatch.setattr(JobTool, "DEFAULT_WAIT", 30)
    monkeypatch.setattr(JobTool, "POLL_INTERVAL", 0.01)
    s = session(tmp_path)
    s.settings.yolo = True  # no approval block, so the pre-block is the only thing drawing the root
    blocks: list[LogBlock | str] = []
    runner = ToolRunner(s, ContextManager(s), input_fn=lambda _prompt: "y", output_fn=blocks.append)
    await JobTool(s, [{"action": "start", "command": "sleep 0.3; printf done"}]).call()

    await runner.run([ToolCall("call_1", "Job", [{"action": "wait", "job": "job.1", "timeout": 30}])])

    # The first output is the call line printed before the block: a leaf LogBlock whose root is a
    # LogLine carrying the tool name and args, with no children yet.
    first = blocks[0]
    assert isinstance(first, LogBlock)
    root = next(first.walk())[0]
    assert root.label == "Job"
    assert "wait" in root.text and "job.1" in root.text
    # The finish block comes after, with no root of its own (the pre-block already drew it) and a
    # stored/done child hanging underneath.
    finish_blocks = [
        block for block in blocks[1:] if isinstance(block, LogBlock) and not any(isinstance(item, LogLine) and item.label == "Job" for item in block.items)
    ]
    assert finish_blocks, "no rootless finish block after the pre-block call line"
    assert any(line[0].label in {"stored", "done"} for block in finish_blocks for line in block.walk())
    # A non-blocking action (list) prints no pre-block call line: only the finish block appears.
    blocks.clear()
    await runner.run([ToolCall("call_2", "Job", [{"action": "list"}])])
    assert len(blocks) == 1


async def test_job_wait_call_line_is_not_repeated_after_an_approval(tmp_path, monkeypatch):
    """A Job wait needs confirmation, and the approval block already drew the call line before the
    block starts. The pre-block must stand down there, or the same line lands twice in a row."""
    monkeypatch.setattr(JobTool, "DEFAULT_WAIT", 30)
    monkeypatch.setattr(JobTool, "POLL_INTERVAL", 0.01)
    s = session(tmp_path)
    assert s.settings.yolo is False  # the approval path is the default one
    blocks: list[LogBlock | str] = []
    runner = ToolRunner(s, ContextManager(s), input_fn=lambda _prompt: "y", output_fn=blocks.append)
    await JobTool(s, [{"action": "start", "command": "sleep 0.3; printf done"}]).call()

    await runner.run([ToolCall("call_1", "Job", [{"action": "wait", "job": "job.1", "timeout": 30}])])

    call_lines = _job_call_lines(blocks)
    assert len(call_lines) == 1, f"the call line was drawn {len(call_lines)} times: {call_lines}"
    assert "wait" in call_lines[0] and "job.1" in call_lines[0]


async def test_bash_behaviors(tmp_path):
    s = session(tmp_path)
    bash = await BashTool(s, ["printf out; printf err >&2; exit 3"]).call()
    assert "* exit_code: 3" in bash
    assert "* elapsed: " in bash
    assert "<stdout>\nout\n</stdout>" in bash
    assert "<stderr>\nerr\n</stderr>" in bash

    # Multibyte UTF-8 output large enough to span 4096-byte read boundaries must decode cleanly
    # (regression: per-chunk decoding mangled split characters into replacement chars).
    wide = await BashTool(s, ['python3 -c "print(chr(0x4e2d)*3000)"']).call()
    assert "�" not in wide
    assert wide.count(chr(0x4E2D)) == 3000


async def test_bash_starts_in_workspace_but_can_create_external_directory_after_approval(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    s = session(workspace)
    prompts = []
    runner = ToolRunner(s, ContextManager(s), input_fn=lambda prompt: prompts.append(prompt) or "y", output_fn=lambda text: None)

    await runner.run([ToolCall("mkdir", "Bash", ["mkdir ../external"])])

    assert (tmp_path / "external").is_dir()
    assert len(prompts) == 1


async def test_bash_cancel_kills_active_process(tmp_path):
    tool = BashTool(session(tmp_path), ["sleep 30"])
    task = asyncio.create_task(tool.call())
    deadline = time.monotonic() + 1
    while tool._process is None and time.monotonic() < deadline:
        await asyncio.sleep(0.01)

    tool.request_stop()

    await asyncio.wait_for(task, timeout=1)


async def test_bash_coroutine_cancellation_kills_and_reaps_process(tmp_path):
    s = session(tmp_path)
    s.settings.bash_wait_timeout = 0
    tool = BashTool(s, ["sleep 30"])

    call = asyncio.create_task(tool.call())
    deadline = time.monotonic() + 1
    while tool._process is None and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    proc = tool._process
    assert proc is not None

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert proc.poll() is not None
    assert tool._process is None


async def test_bash_reader_registration_failure_kills_and_reaps_process(tmp_path, monkeypatch):
    """A loop that cannot watch a pipe must not leave the already-started command behind."""
    proc = subprocess.Popen(  # noqa: ASYNC220 - constructing the Popen handle is the boundary under test.
        ["bash", "-lc", "sleep 30"],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    event_loop = asyncio.get_running_loop()

    def fail_add_reader(*_args):
        raise RuntimeError("pipe readers unsupported")

    monkeypatch.setattr(event_loop, "add_reader", fail_add_reader)

    with pytest.raises(RuntimeError, match="pipe readers unsupported"):
        await BashTool(session(tmp_path), ["unused"]).stream_process(proc)

    assert proc.poll() is not None


async def test_bash_fast_command_does_not_promote(tmp_path):
    s = session(tmp_path)
    s.settings.bash_wait_timeout = 5
    s.settings.shell_timeout = 30

    output = await BashTool(s, ["printf hi"]).call()

    assert "* exit_code: 0" in output
    assert "hi" in output
    assert "backgrounded" not in output
    assert not s.jobs


async def test_bash_call_can_wait_for_a_result_past_the_session_default(tmp_path):
    s = session(tmp_path)
    s.settings.bash_wait_timeout = 0.01
    (tmp_path / "sub").mkdir()
    args = tool_payload("Bash", {"command": "sleep 0.1; pwd; exit 3", "workdir": "sub", "wait_seconds": 30})
    result = await BashTool(s, args).call()
    assert "* exit_code: 3" in result and str(tmp_path / "sub") in result
    assert not s.jobs and s.settings.bash_wait_timeout == 0.01


async def test_bash_promotes_once_at_the_requested_wait(tmp_path):
    s = session(tmp_path)
    s.settings.bash_wait_timeout = 0
    agent = Agent(s, output_fn=lambda _: None)
    try:
        args = tool_payload("Bash", {"command": "sleep 60", "wait_seconds": 1})
        result = await BashTool(s, args).call()
        assert "backgrounded after 1s; still running as job.1" in result
        assert list(s.jobs) == ["job.1"]
        assert s.jobs["job.1"].elapsed() >= 1
        assert s.settings.bash_wait_timeout == 0
    finally:
        await close_agent_resources(agent)
        s.close()


@pytest.mark.parametrize("shell_timeout", [1, 0.1], ids=["equal", "above"])
async def test_bash_long_wait_respects_shell_timeout(tmp_path, shell_timeout):
    s = session(tmp_path)
    s.settings.shell_timeout = shell_timeout
    result = await BashTool(s, tool_payload("Bash", {"command": "sleep 60", "wait_seconds": 1})).call()
    assert "<stderr>\ntimeout\n</stderr>" in result and not s.jobs


def test_bash_accepts_integer_valued_json_numbers():
    args = tool_payload("Bash", {"command": "true", "wait_seconds": 30.0})
    assert args == ["true", "", 30]
    assert type(args[2]) is int


@pytest.mark.parametrize("value", [0, -1, True, False, 1.5, "30"])
def test_bash_rejects_invalid_wait_seconds(value):
    with pytest.raises(ToolError, match="wait_seconds"):
        tool_payload("Bash", {"command": "true", "wait_seconds": value})


async def test_session_shutdown_reaps_promoted_process_and_output_thread(tmp_path):
    s = session(tmp_path)
    s.settings.bash_wait_timeout = 0.05
    agent = Agent(s, output_fn=lambda _: None)
    try:
        result = await BashTool(s, ["printf started; sleep 30"]).call()
        assert "backgrounded" in result
        job = s.jobs["job.1"]
        assert job.stream_thread is not None and job.stream_thread.is_alive()
        await close_agent_resources(agent)
        assert job.process.poll() is not None
        assert not job.stream_thread.is_alive()
    finally:
        await close_agent_resources(agent)
        s.close()


def test_bash_live_preview_skips_unchanged_redraws(monkeypatch):
    printed = []
    now = [100.4]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(render_module, "print_formatted_text", lambda ft, **kw: printed.append("".join(t for _, t in ft)))

    class FakeOut:
        def write_raw(self, s=""):
            pass

        def erase_end_of_line(self):
            pass

        def flush(self):
            pass

    p = BashLivePreview()
    p.output = FakeOut()
    p.active = True
    p.started_at = 100.0

    p.render()
    first = len(printed)
    p.render()
    assert len(printed) == first

    now[0] = 101.1
    p.render()
    assert len(printed) > first
    # BashLivePreview uses sub-second precision (`1.1s`) so the ticker feels live.
    assert any(LiveSpark.GLYPH + "running… 1.1s" in line for line in printed[first:])


async def test_bash_promoted_job_is_killable(tmp_path):
    s = session(tmp_path)
    s.settings.bash_wait_timeout = 0.2
    s.settings.shell_timeout = 5

    await BashTool(s, ["sleep 60"]).call()
    assert "job.1" in s.jobs
    job = s.jobs["job.1"]
    job.kill()
    assert job.status == "killed"  # update_status() reaps the signal as an ordinary exit; kill reports it as its own
    assert job.exit_code < 0
    assert job.process.poll() is not None


async def test_bash_promotion_disabled_when_wait_timeout_zero(tmp_path):
    s = session(tmp_path)
    s.settings.bash_wait_timeout = 0
    s.settings.shell_timeout = 0.2

    output = await BashTool(s, ["sleep 5"]).call()

    assert "* exit_code: -1" in output
    assert "timeout" in output
    assert "backgrounded" not in output
    assert not s.jobs


def test_bash_readonly_auto_approval_classification(tmp_path):
    s = session(tmp_path)

    def readonly(command):
        return not BashTool(s, [command]).needs_confirmation()

    # Safe read-only commands auto-run (no confirmation prompt in non-yolo mode).
    assert readonly("ls -la")
    assert readonly("cat file.txt")
    assert readonly("wc -l wizolt.py")
    assert readonly("find . -name '*.py'")
    assert readonly("rg needle src")
    assert readonly("git status --short")
    assert readonly("git --no-pager status --short")
    assert readonly("git diff HEAD~1")
    assert readonly("cat a | grep foo | wc -l")  # pipeline of safe commands
    assert readonly("ls && cat README.md")  # sequence of safe commands
    assert readonly("cd sub && git log --oneline -10")  # cd inside the workspace stays prompt-free
    assert readonly("cd a; ls")
    assert readonly("ls -la && find . -maxdepth 2 -type f | grep -v .git | sort | head -80")
    assert readonly("cat f | sort -u | uniq -c")  # sort/uniq are read-only in pipelines
    assert readonly("grep foo f 2>/dev/null")  # discarding stderr is not a file write
    assert readonly("ls -la >/dev/null 2>&1")  # /dev/null + stderr-merge
    assert readonly("cat f | sed -n '1,20p'")  # sed for read-only filtering
    assert readonly("tree -L 2 src")
    assert readonly("sed -n -e 10,20p -e '/def /p' f")
    assert readonly("sed -E 's/(a+)b/\\1/g' f")
    assert readonly("sed --quiet '$p' f")

    # Anything that writes, executes code, mutates git, or hides execution still asks.
    assert not readonly("rm -rf build")
    # Every stage of a chain is validated — a safe first command must not whitelist a mutating one.
    assert not readonly("git log && rm -rf x")
    assert not readonly("ls ; rm x")
    assert not readonly("cat f && python3 evil.py")
    assert not readonly("git log & rm x")  # backgrounding
    assert not readonly("git commit -m x")
    assert not readonly("git checkout main")
    assert not readonly("echo hi > out.txt")  # redirection
    assert not readonly("cat >/dev/nullx")  # /dev/null is only a prefix; writes real file /dev/nullx
    assert not readonly("echo x >/dev/null.bak")  # /dev/null prefix of a real file
    assert not readonly("cat 2>/dev/nullish")  # /dev/null prefix on a stderr redirect
    assert not readonly("cat >/dev/null2>&1")  # writes /dev/null2, not the null device
    assert not readonly("cat $(cmd)")  # command substitution
    assert not readonly("python3 script.py")  # arbitrary code
    assert not readonly("find . -delete")  # destructive flag
    assert not readonly("find . -name x -fprint0 out")  # file-writing flag
    assert not readonly("cat f > g")  # redirection to a real file
    assert not readonly("sed -i s/a/b/ f")  # in-place edit
    assert not readonly("sort -o out.txt f")  # sort output file
    assert not readonly("tree -o out.txt")  # tree output file
    assert not readonly("sed -i s/a/b/ f")  # in-place edit
    assert not readonly("git diff --output=patch.txt")  # file-writing git option
    assert not readonly("git grep -O needle")  # opens files via pager/editor
    assert not readonly("git --paginate log")  # can invoke configured pager
    assert not readonly("ls & rm x")  # backgrounding
    assert not readonly("ls; rm x")  # unsafe stage in a sequence
    assert not readonly("FOO=1 env")  # env assignment / wrapper
    # Options and scripts of read-only commands that run another program.
    assert not readonly("rg --pre=sh needle .")
    assert not readonly("rg --pre sh needle .")
    assert not readonly("sort --compress-program=sh -S1 f")
    assert not readonly("sed -n '1e touch pwned' f")  # `e` runs a shell command
    assert not readonly("sed 's/x/touch pwned/e' f")  # so does the `e` flag
    assert not readonly("sed -ne 's/x/y/w out' f")  # `w` writes a file
    assert not readonly("sed -f script.sed f")  # a script we cannot see
    # Secrets: the inherited environment and out-of-workspace files are not the model's to read
    # without a prompt (design/SECURITY_AUDIT.md S1). Read's boundary applies to Bash reads too.
    assert not readonly("printenv")
    assert not readonly("echo $ANTHROPIC_API_KEY")
    assert not readonly('echo "$SECRET"')
    assert not readonly("cat ~/.wizolt/secrets.toml")
    assert not readonly("sed -n '1,10p' ~/.wizolt/secrets.toml")
    assert not readonly("tail -n 50 ~/.aws/credentials")
    assert not readonly("grep -r password ~/.wizolt")
    assert not readonly("jq -n env")
    assert not readonly("jq -n '$ENV'")
    assert not readonly("jq '.x' /etc/passwd")
    assert not readonly("jq --rawfile x /etc/passwd '.x'")
    assert not readonly("cat /etc/passwd")
    assert not readonly("ls ..")
    assert not readonly("cat ../secret")
    assert not readonly("cd /Users/x/proj && git log --oneline -10")  # cd outside the workspace
    assert not readonly("grep -f /etc/pats f")
    assert not readonly("sort --files0-from=/etc/list")
    assert not readonly("find /usr -name x")
    assert not readonly("cat -- /etc/passwd")
    # Single-quoted `$` is literal: sed's last-line address and grep's end anchor stay prompt-free.
    assert readonly("sed --quiet '$p' f")
    assert readonly("grep 'foo$' f")
    # Program-running and writer flags of otherwise read-only commands (SECURITY_AUDIT S2/L1/L2).
    assert not readonly("rg --hostname-bin=/tmp/evil pattern")
    assert not readonly("rg --hostname-bin /tmp/evil pattern")
    assert not readonly("file -C -m /tmp/magic")
    assert not readonly("file -Cm /tmp/magic")
    assert not readonly("date -s '2026-01-01'")
    assert not readonly("date --set=now")
    assert not readonly("hostname evil.example")
    assert not readonly("hostname -F /tmp/x")
    assert not readonly("git log --ext-diff")
    assert not readonly("git diff --textconv")


def test_bash_readonly_boundary_follows_symlinks_and_workdir(tmp_path):
    s = session(tmp_path)
    (tmp_path / "inside.txt").write_text("ok")
    outside = tmp_path.parent / f"outside-{tmp_path.name}.txt"
    outside.write_text("secret")
    (tmp_path / "link").symlink_to(outside)
    try:
        # A bare name or a glob that resolves outside the workspace asks, like Read does.
        assert BashTool(s, ["cat link"]).needs_confirmation()
        assert BashTool(s, ["cat *"]).needs_confirmation()
        assert not BashTool(s, ["cat *.txt"]).needs_confirmation()
        assert not BashTool(s, ["cat inside.txt"]).needs_confirmation()
        # The execution workdir must stay inside the workspace for auto-approval, and operands
        # resolve against it: an inside-workdir relative read is fine, an outside workdir asks.
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "f.txt").write_text("ok")
        assert not BashTool(s, ["cat f.txt", str(sub)]).needs_confirmation()
        assert BashTool(s, ["ls", str(tmp_path.parent)]).needs_confirmation()
    finally:
        outside.unlink()


async def test_bash_slow_command_promotes_to_job(tmp_path, monkeypatch):
    s = session(tmp_path)
    output = await promote_bash_between_writes(s, monkeypatch)

    assert "* exit_code: -1" in output
    assert "<stdout>\nearly\n</stdout>" in output
    assert "backgrounded after 1s" in output
    assert "job.1" in output
    job = s.jobs["job.1"]
    assert job.tail(4096) == "earlylate"
    job.process.wait(timeout=5)
    job.update_status()
    assert job.status == "done"
    assert job.exit_code == 0


async def test_bash_timeout_and_live_output(tmp_path):
    s = session(tmp_path)
    s.settings.shell_timeout = 0.2
    events = []
    tool = BashTool(s, ["printf live; sleep 5"])
    tool.live_output = lambda stream, text: events.append((stream, text))

    output = await tool.call()

    assert "* exit_code: -1" in output
    assert "live" in output
    assert "timeout" in output
    assert ("stdout", "live") in events
    assert events[-1] == ("", "")


async def test_bash_timeout_applies_after_output_streams_close(tmp_path):
    s = session(tmp_path)
    s.settings.shell_timeout = 0.05

    output = await BashTool(s, ["exec 1>&- 2>&-; sleep 1"]).call()

    assert "* exit_code: -1" in output
    assert "timeout" in output


async def test_job_captures_large_output_via_log_file(tmp_path):
    s = session(tmp_path)
    code = 'import sys; sys.stdout.write("x" * 1000000)'
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
    await JobTool(s, [{"action": "start", "command": command}]).call()
    job = s.jobs["job.1"]

    try:
        job.process.wait(timeout=2)
    finally:
        if job.process.poll() is None:
            job.kill(grace=0.1)

    job.update_status()
    assert job.status == "done"
    assert job.exit_code == 0
    assert job.tail(100) == "..." + "x" * 97


async def test_job_start_captures_every_stage_of_a_compound_command(tmp_path):
    """Output from every stage reaches the job log rather than the terminal."""
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "printf first; printf second && printf third"}]).call()
    job = s.jobs["job.1"]

    try:
        job.process.wait(timeout=2)
    finally:
        if job.process.poll() is None:
            job.kill(grace=0.1)

    job.update_status()
    assert job.status == "done"
    log = job.tail(1000)
    assert "first" in log and "second" in log and "third" in log

@pytest.mark.parametrize("command", ["printf marker;", "printf marker # trailing comment", "cat <<'EOF'\nmarker\nEOF", "printf marker >&2;"])
async def test_job_runs_valid_shell_source_without_rewriting_it(tmp_path, command):
    s = session(tmp_path)
    try:
        await JobTool(s, [{"action": "start", "command": command}]).call()
        result = await JobTool(s, [{"action": "wait", "job": "1", "timeout": 5}]).call()
        assert "Exit code: 0" in result
        assert s.jobs["job.1"].tail(100).strip() == "marker"
    finally:
        for job in s.jobs.values():
            job.kill(grace=0.1)
        s.close()

async def test_job_spawn_failure_cleans_up_its_log(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    s = Session(cwd=str(tmp_path / "missing-directory"))
    try:
        with pytest.raises(FileNotFoundError):
            await JobTool(s, [{"action": "start", "command": "printf marker"}]).call()
        assert not s.jobs
        assert not list(tmp_path.glob("nc-job.*.log"))
    finally:
        s.close()


async def test_job_start_reclaims_finished_capacity(tmp_path, monkeypatch):
    s = session(tmp_path)
    monkeypatch.setattr(JobTool, "MAX_JOBS", 1)
    await JobTool(s, [{"action": "start", "command": "true", "stdin": True}]).call()
    s.jobs["job.1"].process.wait(timeout=2)

    result = await JobTool(s, [{"action": "start", "command": "true"}]).call()

    assert s.jobs["job.1"].process.stdin.closed
    assert result.startswith("Started job.2")
    s.jobs["job.2"].process.wait(timeout=2)


async def test_job_start_runs_shell_builtins_and_compound_commands(tmp_path):
    """`Job(start)` must run commands through the shell rather than `exec` the first word, or
    builtins like `cd` and compound commands like `cd dir && cmd` fail with `exec: cd: not found`."""
    s = session(tmp_path)
    sub = tmp_path / "sub"
    sub.mkdir()
    await JobTool(s, [{"action": "start", "command": f"cd {shlex.quote(str(sub))} && printf marker"}]).call()
    job = s.jobs["job.1"]

    try:
        job.process.wait(timeout=2)
    finally:
        if job.process.poll() is None:
            job.kill(grace=0.1)

    job.update_status()
    assert job.status == "done"
    assert job.exit_code == 0
    assert "marker" in job.tail(100)


def test_job_start_uses_bash_highlighting(tmp_path):
    s = session(tmp_path)
    start = ToolCall("j1", "Job", [{"action": "start", "command": "pytest -q"}])
    wait = ToolCall("j2", "Job", [{"action": "wait", "job": "job.1"}])

    start_line = toolblocks.log_root(tooloutput.short_call(s, start), call=start)
    wait_line = toolblocks.log_root(tooloutput.short_call(s, wait), call=wait)

    assert start_line.syntax == "bash"
    assert wait_line.syntax == "tool-args"
    wait_segments = UiPrinter(output_fn=lambda text: None).log_segments(LogBlock([wait_line]))
    assert (Theme.fg("syntax_number"), "job.1") in wait_segments


async def test_job_status_accepts_bare_numeric_id(tmp_path):
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "true", "stdin": True}]).call()
    s.jobs["job.1"].process.wait(timeout=2)

    result = await JobTool(s, [{"action": "status", "job": "1"}]).call()

    assert "Status: done" in result
    assert "Exit code: 0" in result
    assert s.jobs["job.1"].process.stdin.closed


async def test_job_tail_respects_limits_smaller_than_ellipsis(tmp_path):
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "printf abcdef"}]).call()
    job = s.jobs["job.1"]
    job.process.wait(timeout=2)

    assert job.tail(1) == "."
    assert job.tail(2) == ".."
    assert job.tail(3) == "..."


async def test_kill_finished_job_does_not_signal_stale_process(tmp_path):
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "true", "stdin": True}]).call()
    s.jobs["job.1"].process.wait(timeout=2)

    result = await JobTool(s, [{"action": "kill", "job": "job.1"}]).call()

    assert "status=done" in result
    assert "exit_code=0" in result
    assert s.jobs["job.1"].process.stdin.closed


async def test_ps_hides_jobs_that_finished_without_polling(tmp_path):
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "true", "stdin": True}]).call()
    s.jobs["job.1"].process.wait(timeout=2)
    command_loop = CommandLoop(Agent(s), input_fn=lambda prompt="": "", output_fn=lambda text: None)

    assert ps_command(command_loop, "") == "No active jobs (1 total)."
    assert s.jobs["job.1"].process.stdin.closed


async def test_tool_runner_approved_live_bash_does_not_repeat_command(tmp_path):
    s = session(tmp_path)
    events = []
    runner = ToolRunner(s, ContextManager(s), input_fn=lambda prompt: "", output_fn=lambda text: events.append(("display", str(text))))
    runner.hooks.live_start = lambda: events.append(("start", ""))
    runner.hooks.live_output = lambda stream, text: events.append((stream, text))

    await runner.run([ToolCall("bash", "Bash", ["bash -lc 'printf approved'"])])

    display = [text for kind, text in events if kind == "display"]
    assert display[0].startswith("  Bash  ")
    assert "approval required" not in display[0]
    # Nested: the runner already drew the call line, so the body cites the key on its own row.
    assert display[-1] == "    └ approved · tr.1 [approved]"
    assert sum(text.startswith("  Bash  ") for text in display) == 1
    assert sum("printf approved" in text for text in display) == 1


def test_tool_runner_bash_preview_keeps_literal_closing_tags(tmp_path):
    output = Tool.process_result("BashToolResult", 0, "before </stdout> after", "before </stderr> after")

    preview = tooloutput.bash_result_preview(output, tooloutput.BASH_TRANSCRIPT_PREVIEW_LINES)

    assert "before </stdout> after" in preview
    assert "before </stderr> after" in preview


def test_tool_runner_bash_preview_omits_past_limit(tmp_path):
    limit = 24
    lines = [f"line {index}" for index in range(limit + 1)]

    preview = tooloutput.preview_lines("\n".join(lines), limit)

    assert len(preview) == limit + 1
    assert preview[0] == "line 0"
    assert preview[limit // 2] == "... 1 line omitted ..."
    assert preview[-1] == lines[-1]


def test_bash_tail_preview_keeps_the_tail_and_reports_elided(tmp_path):
    stdout = "\n".join(f"line {index}" for index in range(10))
    output = Tool.process_result("BashToolResult", 0, stdout, "")

    rows, elided = tooloutput.bash_tail_preview(output, 3)

    assert rows == ["line 7", "line 8", "line 9"]  # the tail, with no marker row inside
    assert elided == 7


def test_bash_tail_preview_labels_streams_only_when_both_ran(tmp_path):
    single = Tool.process_result("BashToolResult", 0, "out", "")
    both = Tool.process_result("BashToolResult", 0, "out", "err")

    assert tooloutput.bash_tail_preview(single, 3) == (["out"], 0)
    assert tooloutput.bash_tail_preview(both, 3) == (["stdout:", "out", "stderr:", "err"], 0)


def test_tool_runner_compact_bash_result_keeps_bounded_output_without_live_frame(tmp_path):
    s = session(tmp_path)
    output = Tool.process_result("BashToolResult", 0, "visible output", "")

    display = str(
        toolblocks.finish_display(
            s,
            ToolCall("bash", "Bash", ["printf visible"]),
            "tr.1",
            output,
            failed=False,
            d=ToolDisplay(nested_display=True),
        )
    )

    # Nested: the call line is the runner's, so the output's own row closes the block.
    assert display == "    └ visible output · tr.1"


async def test_tool_runner_silent_bash_leaves_no_row_under_its_call_line(tmp_path):
    s = session(tmp_path)
    events = []
    # Through a plain printer: the empty record under the call line is still handed on (a record
    # format switched later can give it rows), and drawing it must not cost a row.
    printer = UiPrinter(output_fn=lambda text: events.append(("display", text)))
    printer.color = False
    runner = ToolRunner(s, ContextManager(s), input_fn=lambda prompt: "", output_fn=printer.emit)
    runner.hooks.live_start = lambda: events.append(("start", ""))
    runner.hooks.live_output = lambda stream, text: events.append((stream, text))

    await runner.run([ToolCall("bash", "Bash", ["true"])])

    # The call line is the whole block: nothing under it, not even a blank row.
    assert [text for kind, text in events if kind == "display"] == ["  Bash  true"]


def test_tool_runner_a_silent_bash_call_prints_no_row_at_all(tmp_path):
    s = session(tmp_path)
    output = Tool.process_result("BashToolResult", 1, "", "")  # `rg` with no match prints nothing

    display = str(
        toolblocks.finish_display(
            s,
            ToolCall("bash", "Bash", ["rg nope"]),
            "tr.1",
            output,
            failed=False,
            d=ToolDisplay(nested_display=True),
        )
    )

    # Nothing is printed: the call line above already says the call ran, and a citation row of its
    # own would point at an empty result.
    assert display == ""


async def test_tool_runner_failed_live_bash_does_not_repeat_command(tmp_path, monkeypatch):
    s = session(tmp_path)
    output = []
    runner = ToolRunner(s, ContextManager(s), output_fn=lambda text: output.append(str(text)))
    runner.hooks.live_start = lambda: None
    runner.hooks.live_output = lambda _stream, _text: None
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("spawn failed")))

    await runner.run([ToolCall("bash", "Bash", ["printf duplicate"])])

    assert output[0] == "  Bash  printf duplicate"
    assert output[1].startswith("    └ error ")
    assert "printf duplicate" not in output[1]
    assert "spawn failed" in output[1]


def test_tool_runner_finish_display_bounds_bash_output(tmp_path):
    s = session(tmp_path)
    stdout = "\n".join(f"out {index}" for index in range(20))
    output = Tool.process_result("BashToolResult", 0, stdout, "err")

    display = str(toolblocks.finish_display(s, ToolCall("bash", "Bash", ["printf lots"]), "tr.1", output, failed=False))

    assert display.startswith("  Bash  printf lots → tr.1\n")
    assert "out 0" not in display  # the head of the output is elided, not kept
    assert "stdout:" in display and "stderr:" in display  # both streams ran, so both are labeled
    assert "out 18" in display and "out 19" in display
    assert "err" in display
    assert display.endswith("    └ +17 lines · Ctrl-O")  # the trailer only exists because lines were dropped
    assert "stored" not in display


@pytest.mark.parametrize(("total", "label"), [(4, "+1 line"), (201, "+198 lines")])
def test_truncated_bash_preview_fits_a_narrow_pane(tmp_path, total, label):
    output = Tool.process_result("BashToolResult", 0, "\n".join(map(str, range(total))), "")
    block = toolblocks.finish_display(session(tmp_path), ToolCall("b", "Bash", ["seq"]), "tr.1", output, failed=False)
    assert isinstance(block, LogBlock)
    rows = "".join(text for _, text in UiPrinter().log_segments(block, 32)).splitlines()
    assert len(rows) == 5  # Command, three output lines, one footer.
    assert rows[-1] == f"    └ {label} · Ctrl-O"


def test_tool_runner_finish_display_keeps_bounded_bash_output_after_live_preview(tmp_path):
    s = session(tmp_path)
    output = Tool.process_result("BashToolResult", 0, "live output", "")

    display = str(toolblocks.finish_display(s, ToolCall("bash", "Bash", ["printf live"]), "tr.1", output, failed=False))

    assert "  Bash  printf live → tr.1\n" in display
    assert display.endswith("    └ live output")  # nothing was dropped, so the body itself closes the block


async def test_tool_runner_prints_bash_header_before_live_output(tmp_path):
    s = session(tmp_path)
    events = []
    runner = ToolRunner(
        s,
        ContextManager(s),
        input_fn=lambda prompt: (_ for _ in ()).throw(AssertionError("unexpected prompt")),
        output_fn=lambda text: events.append(("display", str(text))),
    )
    runner.hooks.live_start = lambda: events.append(("start", ""))
    runner.hooks.live_output = lambda stream, text: events.append((stream, text))

    await runner.run([ToolCall("bash", "Bash", ["printf live"])])

    assert events[0] == ("display", "  Bash  printf live")
    assert events[1] == ("start", "")
    assert ("stdout", "live") in events
    assert events[-1][0] == "display"
    assert events[-1][1] == "    └ live · tr.1"  # nested: the output row closes the block, citing the key
    assert sum("printf live" in text for kind, text in events if kind == "display") == 1
    assert sum("Bash" in text for kind, text in events if kind == "display") == 1
    assert "live" in s.tool_records[-1].output


async def test_tool_runner_yolo_bash_with_workdir_prints_the_command_once(tmp_path):
    """Under yolo the runner draws the call line before the call runs and hangs the output under it.
    Bash's approval block used to be drawn in between for a preview it did not have: it carried a
    second copy of the command the call line already shows, so the command landed twice in a row."""
    (tmp_path / "sub").mkdir()
    s = session(tmp_path)
    s.settings.yolo = True
    events = []
    runner = ToolRunner(
        s,
        ContextManager(s),
        input_fn=lambda prompt: (_ for _ in ()).throw(AssertionError("unexpected prompt")),
        output_fn=lambda text: events.append(("display", str(text))),
    )
    runner.hooks.live_start = lambda: events.append(("start", ""))
    runner.hooks.live_output = lambda stream, text: events.append((stream, text))

    await runner.run([ToolCall("bash", "Bash", ["mkdir made", "sub"])])

    assert events[0] == ("display", '  Bash  in "sub" mkdir made')
    assert sum("mkdir made" in text for kind, text in events if kind == "display") == 1
    assert sum("Bash" in text for kind, text in events if kind == "display") == 1
    assert (tmp_path / "sub" / "made").is_dir()


async def test_tool_runner_starts_bash_live_preview_before_output(tmp_path):
    s = session(tmp_path)
    s.settings.yolo = True
    events = []
    runner = ToolRunner(s, ContextManager(s), input_fn=lambda prompt: (_ for _ in ()).throw(AssertionError("unexpected prompt")), output_fn=lambda text: None)
    runner.hooks.live_start = lambda: events.append(("start", ""))
    runner.hooks.live_output = lambda stream, text: events.append((stream, text))

    await runner.run([ToolCall("bash", "Bash", ["printf live"])])

    assert events[0] == ("start", "")
    assert ("stdout", "live") in events
    assert events[-1] == ("", "")


async def test_tool_runner_job_wait_starts_live_preview_with_budget(tmp_path, monkeypatch):
    """A blocking Job wait opens the same live preview as Bash, handing it the wait budget for
    the countdown; a non-blocking status opens nothing."""
    monkeypatch.setattr(JobTool, "POLL_INTERVAL", 0.01)
    s = session(tmp_path)
    s.settings.yolo = True
    events = []
    runner = ToolRunner(
        s,
        ContextManager(s),
        input_fn=lambda prompt: (_ for _ in ()).throw(AssertionError("unexpected prompt")),
        output_fn=lambda text: None,
    )
    runner.hooks.live_start = lambda budget=None: events.append(("start", budget))
    runner.hooks.live_output = lambda stream, text: events.append((stream, text))
    await JobTool(s, [{"action": "start", "command": "sleep 0.2; printf done"}]).call()

    await runner.run([ToolCall("call_1", "Job", [{"action": "wait", "job": "job.1", "timeout": 5}])])

    assert events[0] == ("start", 5)
    assert events[-1] == ("", "")

    # A status without a timeout holds nothing and opens no live region.
    events.clear()
    await runner.run([ToolCall("call_2", "Job", [{"action": "status", "job": "job.1"}])])
    assert not any(kind == "start" for kind, _ in events)


def test_bash_live_and_completed_output_share_the_preview_color(tmp_path):
    s = session(tmp_path)
    output = Tool.process_result("BashToolResult", 0, "done", "")
    block = toolblocks.finish_display(s, ToolCall("bash", "Bash", ["echo done"]), "tr.1", output, failed=False)
    assert isinstance(block, LogBlock)
    style = Theme.fg("shell_output")
    assert (style, "done") in UiPrinter().log_segments(block)
    preview = BashLivePreview()
    preview.text = "done"
    assert (style, "done") in preview.frame_rows()[-1]


def test_uiprinter_syntax_highlights_bash_arguments(tmp_path):
    session(tmp_path)
    line = toolblocks.log_root("""Bash git status && printf '%s' "$branch" | grep git""")
    segments = UiPrinter().log_segments(LogBlock([line]))
    words = [(style, text.strip()) for style, text in segments if text.strip()]
    command = Theme.fg("shell_command")
    for token in ("git", "printf", "grep"):
        assert (command, token) in words
    for token in ("&&", "|"):
        assert (Theme.fg("muted"), token) in words
    assert (Theme.fg("text"), "git") in words  # Argument of grep.
    assert (Theme.fg("shell_string"), "'%s'") in words
    assert (Theme.fg("shell_variable"), "$branch") in words


def test_a_multi_line_command_is_clipped_on_its_call_line(tmp_path):
    """A heredoc script used to go into the transcript whole, burying everything the turn did
    around it: a single-line call was bounded to 200 characters, a multi-line one to nothing. The
    call line keeps what identifies the call; the full text is what the viewer opens."""
    s = session(tmp_path)
    command = "python3 - <<'PYEOF'\n" + "\n".join(f"line_{index} = {index}" for index in range(40)) + "\nPYEOF"
    output = Tool.process_result("BashToolResult", 0, "", "")

    display = str(toolblocks.finish_display(s, ToolCall("bash", "Bash", [command]), "tr.1", output, failed=False))

    rows = display.split("\n")
    assert rows[0] == "  Bash  python3 - <<'PYEOF'"
    assert [row.strip() for row in rows[1:3]] == ["line_0 = 0", "line_1 = 1"]
    assert rows[3].strip().startswith("… +39 more lines → tr.1")
    assert len(rows) == 4  # the clipped call line with the key on it, and no row after it


def test_a_command_just_over_the_line_budget_is_left_whole(tmp_path):
    """Clipping one line would trade a line of the command for a line saying a line was hidden."""
    s = session(tmp_path)
    command = "\n".join(f"line_{index}" for index in range(4))
    output = Tool.process_result("BashToolResult", 0, "", "")

    display = str(toolblocks.finish_display(s, ToolCall("bash", "Bash", [command]), "tr.1", output, failed=False))

    assert "more lines" not in display
    assert "line_3" in display


async def test_job_write_drives_a_program_that_reads_stdin(tmp_path):
    """A job that can be answered is the point of stdin: without it a prompting program is a
    dead end, and the model can only re-run a script to guess what it wanted."""
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "read first; read second; echo got:$first:$second", "stdin": True}]).call()

    assert await JobTool(s, [{"action": "write", "job": "job.1", "chars": "alpha\n"}]).call() == "Wrote 6 characters to job.1 stdin"
    await JobTool(s, [{"action": "write", "job": "1", "chars": "beta\n"}]).call()
    finished = await JobTool(s, [{"action": "wait", "job": "job.1"}]).call()

    assert "got:alpha:beta" in finished


async def test_job_write_drives_a_repl_across_calls(tmp_path):
    """State persists between writes, which is what a fresh `bash -lc` per Bash call cannot do."""
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": f"{shlex.quote(sys.executable)} -u -i 2>&1", "stdin": True}]).call()

    await JobTool(s, [{"action": "write", "job": "job.1", "chars": "carried = 6 * 7\n"}]).call()
    await JobTool(s, [{"action": "write", "job": "job.1", "chars": "print('answer', carried)\n"}]).call()
    await JobTool(s, [{"action": "write", "job": "job.1", "chars": "exit()\n"}]).call()
    finished = await JobTool(s, [{"action": "wait", "job": "job.1"}]).call()

    assert "answer 42" in finished


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"action": "write", "job": "job.1"}, "non-empty chars"),
        ({"action": "write", "job": "job.1", "chars": ""}, "non-empty chars"),
        ({"action": "write", "job": "job.1", "chars": "x" * (JobTool.MAX_WRITE_BYTES + 1)}, "limit is"),
        ({"action": "write"}, "job id required"),
        ({"action": "write", "job": "job.99", "chars": "x"}, "unknown job"),
    ],
)
async def test_job_write_validation_is_actionable(tmp_path, payload, message):
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "read ignored", "stdin": True}]).call()

    try:
        with pytest.raises(ToolError, match=message):
            await JobTool(s, [payload]).call()
    finally:
        s.jobs["job.1"].kill()


async def test_job_write_to_a_finished_job_says_so(tmp_path):
    """ "Wrote to a dead job" and "this program ignores stdin" need different next moves, so the
    error names which one happened rather than surfacing a bare BrokenPipeError."""
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "true", "stdin": True}]).call()
    await JobTool(s, [{"action": "wait", "job": "job.1"}]).call()

    with pytest.raises(ToolError, match="already exited with code 0"):
        await JobTool(s, [{"action": "write", "job": "job.1", "chars": "late\n"}]).call()


def test_job_write_approval_exposes_the_exact_input_without_expanding_the_title(tmp_path):
    tool = JobTool(session(tmp_path), [{"action": "write", "job": "job.1", "chars": "sudo-password\n"}])

    assert tool.needs_confirmation()
    assert tool.short_args() == ["write", "job.1"]
    assert "sudo-password" not in " ".join(tool.short_args())
    view = tool.approval_view()
    assert view is not None and view.lexer == "json"
    assert json.loads(view.text) == "sudo-password\n"


async def test_job_stdin_is_opt_in_so_a_stray_read_still_finishes(tmp_path):
    """The default must stay /dev/null. On a pipe, a command that reads stdin without anyone
    intending to answer it waits forever and holds one of MAX_JOBS slots; on /dev/null it sees
    EOF and finishes. Asking for stdin is asking for that wait."""
    s = session(tmp_path)
    # Reads stdin and would wait forever on a pipe; on /dev/null it sees EOF and finishes.
    await JobTool(s, [{"action": "start", "command": "cat; echo done-anyway"}]).call()
    finished = await JobTool(s, [{"action": "wait", "job": "job.1"}]).call()
    assert "done-anyway" in finished

    # A job still running without stdin says which mistake was made, and how to avoid it.
    await JobTool(s, [{"action": "start", "command": "sleep 30"}]).call()
    try:
        with pytest.raises(ToolError, match="no open stdin; start it with stdin=true"):
            await JobTool(s, [{"action": "write", "job": "job.2", "chars": "late\n"}]).call()
    finally:
        await JobTool(s, [{"action": "kill", "job": "job.2"}]).call()


async def test_job_write_full_pipe_rejects_atomically_and_recovers(tmp_path):
    s = session(tmp_path)
    # The reader waits for a file handshake, so the pipe stays full until explicitly drained.
    code = (
        "import pathlib, sys, time; p = pathlib.Path('drain'); "
        "\nwhile not p.exists(): time.sleep(.005)"
        "\nsys.stdin.buffer.read(int(p.read_text())); print('drained', flush=True)"
        "\nprint(sys.stdin.buffer.readline().decode(), end='', flush=True)"
    )
    await JobTool(s, [{"action": "start", "command": f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}", "stdin": True}]).call()
    job = s.jobs["job.1"]
    # A regression must fail instead of hanging the test worker inside a blocking write.
    watchdog = threading.Timer(5, job.kill)
    watchdog.start()
    try:
        fd = job.process.stdin.fileno()
        blocking = os.get_blocking(fd)
        os.set_blocking(fd, False)
        filled = 0
        try:
            while True:
                filled += os.write(fd, b"x" * 4096)
        except BlockingIOError:
            pass
        finally:
            os.set_blocking(fd, blocking)
        with pytest.raises(ToolError, match="stdin is full; nothing written"):
            await JobTool(s, [{"action": "write", "job": "1", "chars": "answer\n"}]).call()
        (tmp_path / "drain").write_text(str(filled))
        deadline = time.monotonic() + 3
        while "drained" not in job.tail(100):
            assert time.monotonic() < deadline, "reader did not drain the pipe"
            await asyncio.sleep(0.01)
        result = await JobTool(s, [{"action": "write", "job": "1", "chars": "你好\n"}]).call()
        assert "Wrote 3 characters" in result
        await JobTool(s, [{"action": "wait", "job": "1"}]).call()
        assert job.tail(100) == "drained\n你好\n"
        assert job.process.stdin.closed
    finally:
        watchdog.cancel()
        job.kill()
        watchdog.join()


async def test_job_write_bounds_utf8_bytes_before_sending_any_input(tmp_path):
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "read answer; echo got:$answer", "stdin": True}]).call()
    job = s.jobs["job.1"]
    try:
        limit = min(JobTool.MAX_WRITE_BYTES, os.fpathconf(job.process.stdin.fileno(), "PC_PIPE_BUF"))
        with pytest.raises(ToolError, match="UTF-8 bytes; limit is"):
            await JobTool(s, [{"action": "write", "job": "1", "chars": "中" * (limit // 3 + 1)}]).call()
        await JobTool(s, [{"action": "write", "job": "1", "chars": "ok\n"}]).call()
        await JobTool(s, [{"action": "wait", "job": "1"}]).call()
        assert job.tail(100) == "got:ok\n"
    finally:
        job.kill()


async def test_job_write_closed_stdin_is_rejected_while_process_still_runs(tmp_path):
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "exec 0<&-; echo ready; sleep 30", "stdin": True}]).call()
    job = s.jobs["job.1"]
    try:
        deadline = time.monotonic() + 3
        while "ready" not in job.tail(100):
            assert time.monotonic() < deadline
            await asyncio.sleep(0.01)
        with pytest.raises(ToolError, match="closed its stdin"):
            await JobTool(s, [{"action": "write", "job": "1", "chars": "answer\n"}]).call()
        assert job.process.poll() is None
    finally:
        await JobTool(s, [{"action": "kill", "job": "1"}]).call()
    assert job.process.stdin.closed


async def test_refused_job_write_can_be_inspected_and_sends_nothing(tmp_path):
    s = session(tmp_path)
    await JobTool(s, [{"action": "start", "command": "read answer; echo got:$answer", "stdin": True}]).call()
    replies = iter(["v", "n"])
    viewed = []
    runner = ToolRunner(s, ContextManager(s), input_fn=lambda _: next(replies), output_fn=lambda _: None)
    runner.hooks.text_viewer = lambda view: viewed.append(view)
    try:
        await runner.run([ToolCall("answer", "Job", [{"action": "write", "job": "1", "chars": "refused\n"}])])
        assert len(viewed) == 1 and json.loads(viewed[0].text) == "refused\n"
        await JobTool(s, [{"action": "write", "job": "1", "chars": "accepted\n"}]).call()
        await JobTool(s, [{"action": "wait", "job": "1"}]).call()
        assert s.jobs["job.1"].tail(100) == "got:accepted\n"
    finally:
        s.jobs["job.1"].kill()


async def test_bash_workdir_runs_where_the_call_says(tmp_path):
    (tmp_path / "sub" / "deep").mkdir(parents=True)
    s = session(tmp_path)

    assert tooloutput.tagged_output(await BashTool(s, ["pwd"]).call(), "stdout").strip() == str(tmp_path)
    assert tooloutput.tagged_output(await BashTool(s, ["pwd", "sub"]).call(), "stdout").strip() == str(tmp_path / "sub")
    assert tooloutput.tagged_output(await BashTool(s, ["pwd", str(tmp_path / "sub" / "deep")]).call(), "stdout").strip() == str(tmp_path / "sub" / "deep")
    # The directory does not persist: the next call is back in the workspace.
    assert tooloutput.tagged_output(await BashTool(s, ["pwd"]).call(), "stdout").strip() == str(tmp_path)


@pytest.mark.parametrize(
    ("workdir", "message"),
    [
        ("nowhere", "does not exist"),
        ("file.txt", "is not a directory"),
    ],
)
async def test_bash_workdir_errors_say_what_was_resolved(tmp_path, workdir, message):
    """The resolved path and the relative-to-workspace rule are both in the message, because a
    path that resolved somewhere unexpected is the likely mistake."""
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")

    with pytest.raises(ToolError, match=message) as caught:
        await BashTool(session(tmp_path), ["touch executed", workdir]).call()
    assert not (tmp_path / "executed").exists()

    assert str(tmp_path / workdir) in str(caught.value)
    assert "relative paths are taken from the workspace" in str(caught.value)


def test_bash_workdir_is_visible_in_the_preview(tmp_path):
    """The same command means different things in different trees, so approval has to show which."""
    s = session(tmp_path)
    (tmp_path / "sub").mkdir()

    assert BashTool(s, ["rm -rf build", "sub"]).short_args() == ['in "sub"', "rm -rf build"]
    assert BashTool(s, ["rm -rf build"]).short_args() == ["rm -rf build"]


def test_bash_payload_keeps_its_single_argument_form_without_a_workdir():
    """Stored results, ToolScript's `call("Bash", [cmd])` and every existing caller pass one
    argument; adding an optional second must not change that shape."""
    assert tool_payload("Bash", {"command": "ls", "wait_seconds": None}) == ["ls"]
    assert BashTool.payload_args({"command": "ls"}) == ["ls"]
    assert BashTool.payload_args({"command": "ls", "workdir": "  "}) == ["ls"]
    assert BashTool.payload_args({"command": "ls", "workdir": "sub"}) == ["ls", "sub"]


async def test_bash_workdir_preserves_spaces_in_directory_names(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / " sub ").mkdir()
    args = BashTool.payload_args({"command": "printf '<%s>' \"$PWD\"", "workdir": " sub "})
    output = await BashTool(session(tmp_path), args).call()
    assert tooloutput.tagged_output(output, "stdout") == f"<{tmp_path / ' sub '}>"


def test_long_bash_approval_keeps_workdir_visible_and_command_inspectable(tmp_path):
    s = session(tmp_path)
    command = "echo " + "x" * 300
    tool = BashTool(s, [command, "sub"])
    display = tooloutput.short_call(s, ToolCall("bash", "Bash", tool.args))
    assert 'in "sub"' in display
    assert tool.approval_view().text == command
    assert ("workdir", '"sub"') in tool.approval_view().rows


def _bash_approval_lines(tmp_path, args: list[str], status: str = "confirm") -> list[LogLine]:
    """The rows of this call's approval block, before the renderer paints them."""
    s = session(tmp_path)
    block = toolblocks.approval_display(s, ToolCall("bash", "Bash", args), BashTool(s, args), status)
    return [line for line, _ in block.walk()]


def test_bash_approval_does_not_repeat_a_command_its_call_line_shows(tmp_path):
    """The call line for Bash *is* the command (`Bash in "<workdir>" <command>`), so excerpting
    the approval view under it printed the same command twice, one row apart."""
    args = ["uv run pytest -q 2>&1 | tail -8", "sub"]

    lines = _bash_approval_lines(tmp_path, args)

    assert [line.text for line in lines] == ['in "sub" uv run pytest -q 2>&1 | tail -8']
    # The view is untouched: `v` and the Ctrl-O browser still open the command in full.
    assert BashTool(session(tmp_path), args).approval_view().text == args[0]


def test_bash_approval_does_not_repeat_a_command_the_call_line_collapsed(tmp_path):
    """`short_call` collapses a one-line command's whitespace, so `echo  hi` reaches the call line
    as `echo hi`; the excerpt would have answered with the raw form of the same words."""
    lines = _bash_approval_lines(tmp_path, ["echo  hi", "sub"])

    assert [line.text for line in lines] == ['in "sub" echo hi']


def test_bash_approval_does_not_repeat_a_multi_line_command_the_call_line_printed(tmp_path):
    """A command within the call line's own row budget is already on screen in full, so the
    numbered excerpt was a second copy of it."""
    command = "set -e\ncd sub\nmake test"

    lines = _bash_approval_lines(tmp_path, [command, "sub"])

    assert [line.text for line in lines] == [f'in "sub" {command}']


@pytest.mark.parametrize(
    "command",
    ["echo " + "x" * 300, "\n".join(f"echo {index}" for index in range(6))],
    ids=["one unreasonably long line", "more lines than the call line shows"],
)
def test_bash_approval_still_excerpts_a_command_its_call_line_had_to_clip(tmp_path, command):
    """The other side of the rule: a command the call line could not show in full is exactly what
    the excerpt and `v` are for, so clipping the call line must not clip the excerpt away."""
    lines = _bash_approval_lines(tmp_path, [command, "sub"])

    # CODE rows are the excerpt's own (the viewer's rows are not in the block); the call line
    # carries the command as part of its own longer text, so an exact match means the excerpt.
    assert [line.text for line in lines if line.role is LogRole.CODE] == command.splitlines()[: toolblocks.VIEW_EXCERPT_LINES]


async def test_bash_promoted_job_retains_its_workdir(tmp_path):
    (tmp_path / "sub").mkdir()
    s = session(tmp_path)
    s.settings.bash_wait_timeout = 0.05
    try:
        await BashTool(s, ["sleep 30", "sub"]).call()
        assert s.jobs["job.1"].workdir == str(tmp_path / "sub")
        status = await JobTool(s, [{"action": "status", "job": "1"}]).call()
        assert f'Workdir: "{tmp_path / "sub"}"' in status
    finally:
        for job in s.jobs.values():
            job.kill()

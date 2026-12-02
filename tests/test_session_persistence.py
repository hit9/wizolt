import asyncio
import builtins
import json
import os
import stat
import threading

import pytest

from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import load_session
from wizolt.config import (
    Config,
)
from wizolt.session import Session, SessionSnapshotCodec, SessionSnapshotStore
from wizolt.session.store import SnapshotWritePlan
from wizolt.ui.cli import CommandLoop


def session_with_data_dir(tmp_path):
    """Session targeting tmp_path as data_dir (avoids touching ~/.wizolt)."""
    return Session(
        cwd=str(tmp_path),
        config=Config(data_dir=str(tmp_path)),
    )


def log_path(s):
    """Path of a session's log inside its project shard."""
    return SessionSnapshotStore.session_path(s.config.data_dir, s.cwd, s.uid)


def project_dir(s):
    return SessionSnapshotStore.project_dir(s.config.data_dir, s.cwd)


def write_log(path, data, *, mode):
    """Write one JSON record to a log fixture, in the store's own log format."""
    with open(path, mode, encoding="utf-8") as file:
        file.write(json.dumps(data, ensure_ascii=False) + "\n")


def rewrite_log(path, lines):
    """Rewrite a whole log fixture in place (tests tamper with stored lines before reloading)."""
    with open(path, "w", encoding="utf-8") as file:
        file.write("\n".join(json.dumps(line) for line in lines) + "\n")


def read_jsonl(path) -> list[dict]:
    """Snapshot and delta lines, with the header line dropped."""
    return read_lines(path)[1:]


def visible_contents(messages):
    return [message["content"] for message in messages if not SessionSnapshotCodec.is_internal_message(message)]


def read_lines(path) -> list[dict]:
    """Every JSON line, header included."""
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def read_text(path) -> str:
    """Raw log text, for assertions about what is not on disk."""
    with open(path, encoding="utf-8") as file:
        return file.read()

async def test_latest_pointer_failure_does_not_repeat_committed_messages(tmp_path, monkeypatch):
    s = session_with_data_dir(tmp_path)
    first = {"role": "user", "content": "first"}
    second = {"role": "assistant", "content": "second"}
    s.messages.append(first)
    s.transcript_messages.append(first)
    try:
        await s.save_snapshot()
        original_open = builtins.open

        def fail_pointer(path, mode="r", *args, **kwargs):
            if os.fspath(path) == os.path.join(project_dir(s), "latest") and mode == "w":
                raise OSError("pointer write failed")
            return original_open(path, mode, *args, **kwargs)

        s.messages.append(second)
        s.transcript_messages.append(second)
        with monkeypatch.context() as patch:
            patch.setattr(builtins, "open", fail_pointer)
            await s.save_snapshot()
        await s.save_snapshot()
        merged, _, _ = SessionSnapshotStore.read_merged(log_path(s))
        assert merged["messages"] == merged["transcript_messages"] == [first, second]
    finally:
        s.close()


async def test_snapshot_files_are_owner_only(tmp_path):
    """Transcripts can hold sensitive tool output: the log, sidecar and latest pointer are 0600
    and the project shard 0700, like the ownership locks (design/SECURITY_AUDIT.md L3)."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})
    await s.save_snapshot()
    path = log_path(s)
    directory = project_dir(s)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(os.path.join(directory, "latest")).st_mode) == 0o600
    meta = SessionSnapshotStore.meta_path(s.config.data_dir, s.cwd, s.uid)
    assert stat.S_IMODE(os.stat(meta).st_mode) == 0o600
    # A later save tightens a log an older version left group/world-readable.
    os.chmod(path, 0o644)
    await s.save_snapshot(allow_empty=True)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


async def test_first_save_writes_init_line(tmp_path):
    """First save writes a single init line with full snapshot data."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})
    s.store_tool_result("Read", ["foo.py"], "# content")
    await s.save_snapshot()

    lines = read_jsonl(log_path(s))
    assert len(lines) == 1
    init = lines[0]
    assert init["uid"] == s.uid
    assert init["messages"] == [{"role": "user", "content": "hello"}]
    assert init["tool_counter"] == 1
    assert init["tool_records"][0]["output"] == "# content"
    assert "usage" in init
    assert "state" in init
    # Runtime/config and derivable data are NOT stored in the snapshot
    assert "config" not in init
    assert "settings" not in init
    assert "tool_results" not in init






































































































































async def _resumed_transcript(tmp_path, diff_text, *, lines_cap=None):
    """Save a session holding one Edit call plus its diff, resume it, and capture the replay."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "change it"})
    s.messages.append(
        {
            "role": "assistant",
            "content": "Updating.",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "Edit", "arguments": '{"path": "x.py"}'}}],
        }
    )
    s.store_tool_result("Edit", ["x.py"], '<Edit path="x.py"/>')
    s.store_turn_diff("tr.1", 1, "x.py", diff_text, round=1)
    await s.save_snapshot()

    s.close()  # release the writer before reloading
    restored = load_session(s.uid, config=s.config, cwd=str(tmp_path))
    output = []
    loop = CommandLoop(Agent(restored, output_fn=output.append), output_fn=output.append)
    if lines_cap is not None:
        loop.resume.TRANSCRIPT_DIFF_LINES = lines_cap
    loop.resume.render_resumed_session()
    return "\n".join(str(item) for item in output)




















# ---------------------------------------------------------------------------
# Transcript replay resilience (regression: multi-line tool arguments such as
# a Bash command with embedded newlines must not crash --resume rendering)
# ---------------------------------------------------------------------------






































# --- the write boundary ------------------------------------------------------------------------


async def test_a_blocked_snapshot_write_does_not_stop_the_loop(tmp_path, monkeypatch):
    """The write is a worker's, so a slow disk costs the reader a save, not a prompt."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})
    release = threading.Event()
    real_execute = SnapshotWritePlan.execute

    def slow_execute(plan):
        release.wait(5)
        return real_execute(plan)

    monkeypatch.setattr(SnapshotWritePlan, "execute", slow_execute)
    beats = 0

    async def heartbeat():
        nonlocal beats
        while True:
            beats += 1
            await asyncio.sleep(0.001)

    pulse = asyncio.ensure_future(heartbeat())
    save = asyncio.ensure_future(s.save_snapshot())
    await asyncio.sleep(0.05)
    assert beats > 5
    release.set()
    assert await save == s.uid
    pulse.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pulse


async def test_concurrent_saves_write_in_capture_order_and_stay_resumable(tmp_path):
    """Two saves in flight are serialized by the session's own gate, so the second computes its
    delta from what the first actually wrote rather than from whatever is current when it lands."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "first"})
    first = asyncio.ensure_future(s.save_snapshot())
    s.messages.append({"role": "user", "content": "second"})
    second = asyncio.ensure_future(s.save_snapshot())

    assert await asyncio.gather(first, second) == [s.uid, s.uid]

    s.close()  # a reload needs the writer's lease released
    restored = load_session(s.uid, config=s.config)
    assert visible_contents(restored.messages) == ["first", "second"]


async def test_input_queued_during_a_save_lands_in_the_next_delta(tmp_path, monkeypatch):
    """The plan is frozen before the worker starts, so a keystroke that arrives mid-write is newer
    than the captured marker: it is neither half-written into this record nor lost."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})
    entered, release = threading.Event(), threading.Event()
    real_execute = SnapshotWritePlan.execute

    def slow_execute(plan):
        entered.set()
        release.wait(5)
        return real_execute(plan)

    monkeypatch.setattr(SnapshotWritePlan, "execute", slow_execute)

    save = asyncio.ensure_future(s.save_snapshot())
    await asyncio.to_thread(entered.wait, 5)
    s.enqueue_user_input("typed while saving")
    release.set()
    await save

    monkeypatch.undo()
    # The mid-write keystroke was not in the record the worker captured, so it is not on disk yet.
    assert "typed while saving" not in await asyncio.to_thread(read_text, log_path(s))
    await s.save_snapshot()
    s.close()
    assert [item.text for item in load_session(s.uid, config=s.config).pending_user_inputs] == ["typed while saving"]


async def test_cancelling_a_save_commits_the_marker_it_captured(tmp_path, monkeypatch):
    """The bytes reached disk, so the marker has to advance: leaving it behind would make the next
    save append the same records a second time."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_execute = SnapshotWritePlan.execute

    def slow_execute(plan):
        entered.set()
        release.wait(5)
        try:
            return real_execute(plan)
        finally:
            finished.set()

    monkeypatch.setattr(SnapshotWritePlan, "execute", slow_execute)

    save = asyncio.ensure_future(s.save_snapshot())
    await asyncio.to_thread(entered.wait, 5)
    save.cancel()
    await asyncio.sleep(0.05)
    assert not finished.is_set()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await save

    assert finished.is_set()
    assert s._snapshot_saved  # the captured marker was installed even though cancellation won
    monkeypatch.undo()
    s.messages.append({"role": "user", "content": "after"})
    await s.save_snapshot()
    s.close()
    assert visible_contents(load_session(s.uid, config=s.config).messages) == ["hello", "after"]


async def test_a_failed_write_leaves_the_markers_alone_and_the_next_save_retries(tmp_path, monkeypatch):
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})

    def boom(_plan):
        raise OSError("disk went away")

    monkeypatch.setattr(SnapshotWritePlan, "execute", boom)

    with pytest.raises(OSError, match="disk went away"):
        await s.save_snapshot()

    assert s._snapshot_saved == {}
    monkeypatch.undo()

    await s.save_snapshot()
    s.close()

    assert visible_contents(load_session(s.uid, config=s.config).messages) == ["hello"]


def test_the_save_gate_is_rebound_for_a_later_loop(tmp_path):
    """A `Session` outlives loops; a lock created on a closed one is not a lock.

    Synchronous on purpose: the contract is behavior across two separate `asyncio.run` calls."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})

    asyncio.run(s.save_snapshot())
    first = s._snapshot_gate
    s.messages.append({"role": "user", "content": "second run"})
    asyncio.run(s.save_snapshot())

    assert s._snapshot_gate is not first
    s.close()
    assert visible_contents(load_session(s.uid, config=s.config).messages) == ["hello", "second run"]

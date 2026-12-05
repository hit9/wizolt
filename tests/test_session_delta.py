"""session delta (split from tests/test_session_persistence.py)."""
import asyncio
import os
from pathlib import Path

import pytest
from test_session_persistence import log_path, project_dir, read_jsonl, session_with_data_dir

from wizolt.agent.context import ContextManager
from wizolt.agent.lifecycle import load_session
from wizolt.base import SESSION_EVENT_KEY
from wizolt.session import SessionSnapshotStore


@pytest.mark.parametrize("mutation", ["unchanged", "append", "replace", "edit_then_append", "shorten", "clear"])
async def test_snapshot_digest_reuse_preserves_sequence_changes(tmp_path, mutation):
    from copy import deepcopy

    from wizolt.session import SessionSnapshotStore

    s = session_with_data_dir(tmp_path)
    s.messages = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "second"}]
    await s.save_snapshot()
    if mutation in ("replace", "edit_then_append"):
        s.messages[0]["content"] = "changed in place"
    if mutation in ("append", "edit_then_append"):
        s.messages.append({"role": "user", "content": "third"})
    if mutation == "shorten":
        s.messages.pop()
    if mutation == "clear":
        s.messages.clear()
    expected = deepcopy(s.messages)
    await s.save_snapshot()
    restored, _, _ = SessionSnapshotStore.read_merged(log_path(s))
    assert restored["messages"] == expected
    delta = read_jsonl(log_path(s))[-1]
    if mutation == "unchanged":
        assert "messages" not in delta and "messages_replace" not in delta
    elif mutation == "append":
        assert delta["messages"] == expected[-1:]
    else:
        assert delta["messages_replace"] == expected
    s.close()


async def test_latest_pointer_created_on_first_save(tmp_path):
    """First save creates the latest pointer file."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})
    await s.save_snapshot()

    latest_path = os.path.join(project_dir(s), "latest")
    assert os.path.exists(latest_path)
    latest = await asyncio.to_thread(Path(latest_path).read_text)
    assert latest.strip() == s.uid

async def test_second_save_writes_delta_with_only_new_data(tmp_path):
    """Second save appends a delta line containing only new messages and tool records."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "first"})
    s.store_tool_result("Read", ["a.py"], "# a")
    await s.save_snapshot()  # init

    s.messages.append({"role": "assistant", "content": "reply"})
    s.store_tool_result("Bash", ["rg pat"], "result")
    await s.save_snapshot()  # delta

    lines = read_jsonl(log_path(s))
    assert len(lines) == 2
    delta = lines[1]
    # Only new data in delta
    assert delta["messages"] == [{"role": "assistant", "content": "reply"}]
    assert [record["key"] for record in delta["tool_records"]] == ["tr.2"]
    assert delta["tool_records"][0]["output"] == "result"
    assert delta["tool_counter"] == 2

async def test_transcript_appends_when_model_messages_are_replaced(tmp_path):
    s = session_with_data_dir(tmp_path)
    first = {"role": "user", "content": "original request"}
    s.messages.append(first)
    s.transcript_messages.append(first)
    await s.save_snapshot()

    s.messages[:] = [{"role": "user", "content": "compacted context", SESSION_EVENT_KEY: "compaction_checkpoint"}]
    s.transcript_messages.append({"role": "assistant", "content": "original answer"})
    await s.save_snapshot()

    delta = read_jsonl(log_path(s))[1]
    assert delta["messages_replace"] == s.messages
    assert delta["transcript_messages"] == [{"role": "assistant", "content": "original answer"}]

    s.close()  # release the writer before reloading
    restored = load_session(s.uid, config=s.config, cwd=str(tmp_path))
    assert restored.messages[0]["content"] == "compacted context"
    assert [message["content"] for message in restored.transcript_messages] == ["original request", "original answer"]

async def test_transcript_tool_metadata_does_not_duplicate_retained_output_or_file_snapshots(tmp_path):
    s = session_with_data_dir(tmp_path)
    key = s.store_tool_result("Edit", ["x.py"], "full retained output")
    s.store_turn_diff(key, 1, "x.py", "-old\n+new\n")
    await s.save_snapshot()

    snapshot = next(line for line in read_jsonl(log_path(s)) if "uid" in line)
    assert "transcript_tool_records" not in snapshot
    assert snapshot["transcript_turn_diffs"] == [{"key": key, "turn": 1, "path": "x.py", "diff": "-old\n+new\n", "round": 0}]
    assert "before_blob" not in snapshot["transcript_turn_diffs"][0]

async def test_materialized_tool_output_survives_the_asset_collector(tmp_path):
    """The reported failure: the asset collector kept only image refs, so the file a truncated tool
    result was materialized to was deleted on the very next save -- while the marker in the
    conversation went on advertising its path, sending the model hunting for a file that was gone."""
    s = session_with_data_dir(tmp_path)
    large = "\n".join(f"line {index}" for index in range(20000))
    key = s.store_tool_result("Bash", ["big"], large)
    marker = ContextManager(s).bound_output(large, path=await ContextManager(s).materialize_output(key, large))
    path = os.path.join(s.images.assets_dir(), key + ".txt")
    assert f'file="{path}"' in marker

    s.messages.append({"role": "user", "content": marker})
    await s.save_snapshot()
    await s.save_snapshot()  # the collector runs on every save, not only the first

    assert await asyncio.to_thread(Path(path).read_text, encoding="utf-8") == large

async def test_snapshot_write_does_not_collect_an_asset_that_arrives_mid_write(tmp_path):
    """The write runs on a worker while the loop keeps accepting input, and an image attached in
    that window is not in the plan's reference set. Collecting everything unreferenced deleted the
    user's upload before any later request could reference it, failing the turn with "stored
    image is missing" instead of sending it."""
    s = session_with_data_dir(tmp_path)
    s.messages.append({"role": "user", "content": "hello"})
    assets = s.images.assets_dir()
    os.makedirs(assets, exist_ok=True)
    stale = os.path.join(assets, "stale-hash.png")
    Path(stale).write_bytes(b"stale")  # unreferenced and present when the plan is frozen

    s.ensure_ownership()
    store = SessionSnapshotStore(s)
    plan = store.plan()
    assert plan is not None

    # the input the loop accepted while the worker was running: newer than this plan
    Path(os.path.join(assets, "fresh-hash.png")).write_bytes(b"fresh")

    receipt = await asyncio.to_thread(plan.execute)
    store.commit(plan, receipt)

    assert not os.path.exists(stale)
    assert os.path.exists(os.path.join(assets, "fresh-hash.png"))


def test_owns_asset_covers_the_assets_directory_and_nothing_else(tmp_path):
    """The predicate that waives the out-of-workspace approval, so its edges are a permission
    boundary: a sibling whose name merely starts the same way is not inside it, and neither is a
    parent reached back through it."""
    s = session_with_data_dir(tmp_path)
    assets = s.images.assets_dir()
    os.makedirs(assets, exist_ok=True)
    parent = os.path.dirname(assets)

    assert s.owns_asset(os.path.join(assets, "tr.1.txt")) is True
    assert s.owns_asset(os.path.join(assets, "nested", "deep.txt")) is True
    assert s.owns_asset(assets) is True
    assert s.owns_asset(assets + "-sibling/secret.txt") is False  # prefix match is not containment
    assert s.owns_asset(os.path.join(assets, "..", "other.jsonl")) is False  # normalized, not textual
    assert s.owns_asset(parent) is False
    assert s.owns_asset(str(tmp_path / "elsewhere.txt")) is False

async def test_materialized_tool_output_expires_with_its_tool_result(tmp_path):
    """It is retained by its result, not forever: once the result is pruned the file is collected,
    so a long session cannot accumulate an asset for every large output it ever saw."""
    s = session_with_data_dir(tmp_path)
    large = "\n".join(f"line {index}" for index in range(20000))
    key = s.store_tool_result("Bash", ["big"], large)
    await ContextManager(s).materialize_output(key, large)
    path = os.path.join(s.images.assets_dir(), key + ".txt")
    assert os.path.exists(path)

    s.tool_results.pop(key)
    await s.save_snapshot()

    assert not os.path.exists(path)


@pytest.mark.parametrize("mutation", ["unchanged", "append", "replace", "replace_then_append", "evict", "prune", "clear"])
async def test_record_cache_preserves_sequence_changes(tmp_path, mutation):
    """Cached record encodings must not change what a delta writes: appended records append,
    rebound or shortened lists replace, and the memo never outlives the records it describes."""
    from dataclasses import asdict

    from wizolt.session import ToolResultRecord

    s = session_with_data_dir(tmp_path)
    s.store_tool_result("Bash", ["one"], "first output")
    s.store_tool_result("Bash", ["two"], "second output")
    s.record_tool_error("tr.1", "Bash", ["one"], "boom")
    await s.save_snapshot()
    if mutation == "append":
        s.store_tool_result("Bash", ["three"], "third output")
    if mutation == "replace":
        s.tool_records = [ToolResultRecord(r.key, r.name, r.args, r.output + " changed") for r in s.tool_records]
    if mutation == "replace_then_append":
        s.tool_records = [ToolResultRecord(r.key, r.name, r.args, r.output + " changed") for r in s.tool_records]
        s.store_tool_result("Bash", ["three"], "third output")
    if mutation == "clear":
        s.tool_records = []
    if mutation == "evict":
        s.tool_records.pop(0)
    if mutation == "prune":
        s.tool_records = s.tool_records[-1:]
    expected = [asdict(r) for r in s.tool_records]
    await s.save_snapshot()
    restored, _, _ = SessionSnapshotStore.read_merged(log_path(s))
    assert restored["tool_records"] == expected
    delta = read_jsonl(log_path(s))[-1]
    if mutation == "unchanged":
        assert "tool_records" not in delta and "tool_records_replace" not in delta
    elif mutation == "append":
        assert delta["tool_records"] == expected[-1:]
    else:
        assert delta["tool_records_replace"] == expected
    assert len(s._record_cache) == len(s.tool_records) + len(s.tool_errors)
    s.close()


def test_tool_records_are_frozen():
    """The cached fields cannot be rebound after their first checkpoint."""
    from dataclasses import FrozenInstanceError

    from wizolt.session import ToolErrorRecord, ToolResultRecord

    record = ToolResultRecord("tr.1", "Bash", [], "out")
    with pytest.raises(FrozenInstanceError):
        record.output = "changed"
    error = ToolErrorRecord("tr.1", "Bash", [], "boom")
    with pytest.raises(FrozenInstanceError):
        error.error = "changed"


async def test_resumed_session_first_delta_does_not_replace_records(tmp_path):
    s = session_with_data_dir(tmp_path)
    s.store_tool_result("Bash", ["pwd"], "/home")
    await s.save_snapshot()
    s.close()
    restored = load_session(s.uid, config=s.config, cwd=str(tmp_path))
    restored.messages.append({"role": "user", "content": "next"})
    await restored.save_snapshot()
    delta = read_jsonl(log_path(restored))[-1]
    assert "tool_records" not in delta and "tool_records_replace" not in delta
    restored.close()


async def test_record_cache_follows_real_eviction_paths(tmp_path):
    s = session_with_data_dir(tmp_path)
    for i in range(401):
        s.store_tool_result("Bash", [f"cmd {i}"], f"out {i}")
    for i in range(6):
        s.record_tool_error(f"tr.{i + 1}", "Bash", [], f"err {i}")
    await s.save_snapshot()
    assert len(s.tool_records) == 400 and len(s.tool_errors) == 5
    assert len(s._record_cache) == 405
    restored, _, _ = SessionSnapshotStore.read_merged(log_path(s))
    assert [r["key"] for r in restored["tool_records"]] == [r.key for r in s.tool_records]
    assert [e["key"] for e in restored["tool_errors"]] == [e.key for e in s.tool_errors]
    s.close()


async def test_checkpoint_tracks_nested_argument_changes(tmp_path):
    s = session_with_data_dir(tmp_path)
    args = [{"options": [1]}]
    key = s.store_tool_result("Read", args, "output")
    s.record_tool_error(key, "Read", args, "detail")
    await s.save_snapshot()
    for record in (s.tool_records[0], s.tool_errors[0]):
        record.args[0]["options"][0] = True
    await s.save_snapshot()
    restored, _, _ = SessionSnapshotStore.read_merged(log_path(s))
    for field in ("tool_records", "tool_errors"):
        assert restored[field][0]["args"][0]["options"][0] is True
    s.close()

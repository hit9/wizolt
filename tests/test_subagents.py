"""Exercise separate engines, shared files and durable inboxes at the agent-group boundary."""

import asyncio
import json
import threading
from copy import deepcopy
from pathlib import Path

import pytest
from agent_harness import call, session_with_provider

from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import bootstrap_features, close_agent_resources
from wizolt.base import ConfigError, ModelError, ToolError, WizoltError
from wizolt.config import ProviderConfig, RuntimeSettings, SubagentDefaults
from wizolt.model.client import ModelClient
from wizolt.session import Session, SessionSnapshotStore
from wizolt.shellhooks import HookCommand, ShellHooks
from wizolt.tools import SkillTool, SubagentTool, Tool, toolblocks
from wizolt.ui.cli import CommandLoop, commands
from wizolt.ui.cli.agents import ModelSettingsEditor


@pytest.fixture
async def group(tmp_path):
    root = Agent(session_with_provider(tmp_path), output_fn=lambda _: None)
    yield root.session.subagents
    await close_agent_resources(root)
    root.session.close()


async def finished(group, entry):
    while (task := entry.task) is not None:
        await asyncio.wait_for(asyncio.shield(task), 3)
    return entry


@pytest.mark.parametrize("yolo", [False, True])
@pytest.mark.parametrize("approve", [False, True])
async def test_main_archive_always_confirms_affected_branch(group, monkeypatch, yolo, approve):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    parent = await finished(group, await group.spawn(root, "review", "work"))
    nested = await finished(group, await group.spawn(parent.agent.session, "nested", "work"))
    root.settings.yolo = yolo
    prompts = []
    CommandLoop(group.root, input_fn=lambda prompt: prompts.append(prompt) or ("y" if approve else "n"), output_fn=lambda _: None)
    payload = {"action": "archive", "agent_id": parent.agent.session.uid}
    view = SubagentTool(root, [payload]).approval_view()
    assert "review: completed" in view.text and "nested: completed" in view.text
    assert ("agents removed", "2") in view.rows
    await group.root.tools.run([call("Subagent", [payload])])
    assert len(prompts) == 1
    if approve:
        result = json.loads(root.tool_records[-1].output)
        assert result["removed"] == 2
        assert {row["agent_id"] for row in result["archived"]} == {parent.agent.session.uid, nested.agent.session.uid}
        assert set(group.entries) == {root.uid}
        assert (await group.inspect(parent.agent.session.uid))["status"] == "archived"
    else:
        assert len(group.entries) == 3
        assert not any(item.get("archived") for item in root.subagent_entries)


async def test_archive_rejects_child_caller_main_target_and_new_unapproved_descendants(group, monkeypatch):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    parent = await finished(group, await group.spawn(root, "review", "work"))
    with pytest.raises(ToolError, match="Only main"):
        await SubagentTool(parent.agent.session, [{"action": "archive", "agent_id": parent.agent.session.uid}]).call()
    with pytest.raises(ToolError, match="Cannot archive main"):
        await SubagentTool(root, [{"action": "archive", "agent_id": root.uid}]).call()
    for strict in (False, True):
        assert "archive" not in SubagentTool.session_schema(parent.agent.session, strict)["function"]["parameters"]["properties"]["action"]["enum"]
        assert "archive" in SubagentTool.session_schema(root, strict)["function"]["parameters"]["properties"]["action"]["enum"]
    tool = SubagentTool(root, [{"action": "archive", "agent_id": parent.agent.session.uid}])
    tool.approval_view()
    nested = await finished(group, await group.spawn(parent.agent.session, "new-child", "work"))
    with pytest.raises(ToolError, match="changed since approval"):
        await tool.call()
    assert group.entry(nested.agent.session.uid).status == "completed"
    assert len(group.entries) == 3
    assert not any(item.get("archived") for item in root.subagent_entries)


async def test_send_to_archived_agent_is_rejected_before_asking_for_approval(group, monkeypatch):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "work"))
    await group.archive(entry.agent.session.uid)
    prompts = []
    CommandLoop(group.root, input_fn=lambda prompt: prompts.append(prompt) or "y", output_fn=lambda _: None)
    await group.root.tools.run([call("Subagent", [{"action": "send", "agent_id": entry.agent.session.uid, "message": "more work"}])])
    assert not prompts
    assert "Unknown agent" in root.tool_errors[-1].error
    assert set(group.entries) == {root.uid}


async def test_inspect_is_bounded_readonly_and_includes_archived_history(group, monkeypatch):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "reply " * 500}, [], "reply " * 500

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "inspect task"))
    child = entry.agent.session
    child.state.plan = ["check API", "check tests"]
    child.store_tool_result("Read", [], "body " * 500)
    child.config.provider.key = "secret-never-project"
    child.messages.append({"role": "assistant", "content": "answer", "reasoning_content": "hidden-never-project"})
    root.settings.yolo = False
    prompts = []
    CommandLoop(group.root, input_fn=lambda prompt: prompts.append(prompt) or "n", output_fn=lambda _: None)
    before = deepcopy(child.messages)
    await group.root.tools.run([call("Subagent", [{"action": "inspect", "agent_id": child.uid}])])
    result = json.loads(root.tool_records[-1].output)
    assert not prompts
    assert result["task"] == "inspect task"
    assert "check API" in str(result["plan"])
    assert len(result["recent_messages"]) <= 8
    assert all(len(message["text"]) <= 1000 for message in result["recent_messages"])
    assert len(result["recent_tools"][0]["output"]) == 1000
    assert "secret-never-project" not in str(result)
    assert "hidden-never-project" not in str(result)
    assert child.messages == before
    assert result["model"] == child.config.provider.model
    live = {row["agent_id"]: row for row in json.loads(await SubagentTool(root, [{"action": "list"}]).call())}
    assert live[child.uid]["task"] == "inspect task" and "answer" not in live[child.uid]
    await group.archive(child.uid)
    archived = json.loads(await SubagentTool(root, [{"action": "inspect", "agent_id": child.uid}]).call())
    assert archived["status"] == "archived"
    assert archived["task"] == "inspect task"
    assert child.uid not in group.entries
    listing = json.loads(await SubagentTool(root, [{"action": "list"}]).call())
    assert listing[-1]["agent_id"] == child.uid and listing[-1]["status"] == "archived"
    assert listing[-1]["task"] == "inspect task"  # Which child did what survives archival.
    with pytest.raises(ToolError, match="Unknown agent"):
        await group.inspect("not-in-this-family")


async def test_inspect_reads_running_tool_batch_and_clears_it_after_cancel(group, monkeypatch):
    entered = asyncio.Event()

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": None}, [call("Read", [{"path": "pending.txt", "ranges": [[0, 0]]}])], ""

    async def batch(runner, calls, batch_suffix=""):
        entered.set()
        await asyncio.Event().wait()

    from wizolt.agent.runner import ToolRunner

    monkeypatch.setattr(ModelClient, "request", request)
    monkeypatch.setattr(ToolRunner, "_run_batch", batch)
    entry = await group.spawn(group.root.session, "review", "work")
    await entered.wait()
    inspected = await group.inspect(entry.agent.session.uid)
    assert inspected["status"] == "running"
    assert inspected["current_tool_batch"][0]["name"] == "Read"
    assert "pending.txt" in inspected["current_tool_batch"][0]["arguments"]
    group.stop(entry.agent.session.uid)
    await finished(group, entry)
    assert (await group.inspect(entry.agent.session.uid))["current_tool_batch"] == []


async def test_inspect_result_suppresses_duplicate_completion_notification(group, monkeypatch):
    from wizolt.agent.results import receive_results

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await finished(group, await group.spawn(group.root.session, "review", "work"))
    turn = await group.root.tools.run([call("Subagent", [{"action": "inspect", "agent_id": entry.agent.session.uid}])])
    receive_results(group.root.session, turn, group.results_for(group.root.session.uid))
    assert len(turn) == 1
    assert group.root.session.state.child_results_seen[entry.agent.session.uid] == entry.result["result_id"]


@pytest.mark.parametrize("archived", [False, True])
async def test_report_returns_the_whole_answer_for_live_and_archived_children(group, monkeypatch, archived):
    answer = "SUMMARY\n" + "detail line\n" * 700 + "END"

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": answer}, [], answer

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "work"))
    uid = entry.agent.session.uid
    if archived:
        await group.archive(uid)
        assert uid not in group.entries
    tool = SubagentTool(root, [{"action": "report", "agent_id": uid}])
    assert tool.needs_confirmation() is False
    assert await tool.call() == answer
    assert await group.report(uid) == answer  # The snapshot's answer follows the live rule.


async def test_report_keeps_its_plain_text_through_the_runner_and_claims_no_delivery(group, monkeypatch):
    from wizolt.agent.results import receive_results
    from wizolt.base import SUBAGENT_RECEIPTS_KEY

    answer = "The whole answer, verbatim: 100% " + "x" * 200

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": answer}, [], answer

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "work"))
    turn = await group.root.tools.run([call("Subagent", [{"action": "report", "agent_id": entry.agent.session.uid}])])
    assert answer in turn[0]["content"]
    assert SUBAGENT_RECEIPTS_KEY not in turn[0]
    # Reading the text by hand is not the result envelope; the child is still announced once.
    receive_results(root, turn, group.results_for(root.uid))
    assert len(turn) == 2


async def test_report_states_status_and_error_when_the_child_produced_no_text(group, monkeypatch):
    async def request(client, messages, tools=None):
        raise ModelError("quota exhausted")

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await finished(group, await group.spawn(group.root.session, "review", "work"))
    text = await SubagentTool(group.root.session, [{"action": "report", "agent_id": entry.agent.session.uid}]).call()
    assert "no answer text" in text and "failed" in text and "quota exhausted" in text


async def test_list_is_a_status_overview_that_does_not_claim_a_result(group, monkeypatch):
    from wizolt.agent.results import receive_results
    from wizolt.base import SUBAGENT_RECEIPTS_KEY

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    await finished(group, await group.spawn(root, "review", "work"))
    turn = await group.root.tools.run([call("Subagent", [{"action": "list"}])])
    rows = json.loads(root.tool_records[-1].output)
    assert [row["status"] for row in rows] == ["idle", "completed"]
    assert all("answer" not in row and "result_id" not in row for row in rows)
    assert SUBAGENT_RECEIPTS_KEY not in turn[0]
    # Nothing was shown, so the child's result still has to be announced to the parent.
    receive_results(root, turn, group.results_for(root.uid))
    assert len(turn) == 2


@pytest.mark.parametrize("long", [False, True])
async def test_inspect_points_at_report_only_when_the_result_was_clipped(group, monkeypatch, long):
    answer = "summary " * (400 if long else 4)

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": answer}, [], answer

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await finished(group, await group.spawn(group.root.session, "review", "work"))
    inspected = await group.inspect(entry.agent.session.uid)
    assert inspected["result"]["truncated"] is long
    assert ("report" in inspected["result"].get("hint", "")) is long


async def test_turn_clock_is_live_then_frozen_and_restored(group, monkeypatch):
    from wizolt.session import types

    now = [100.0]
    monkeypatch.setattr(types.time, "monotonic", lambda: now[0])

    async def request(client, messages, tools=None):
        now[0] += 192
        assert client.session.state.elapsed == 192
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    await group.root.run("work")
    state = group.root.session.state
    assert state.turn_started_at == 0
    assert state.elapsed == 192
    now[0] += 40
    assert state.elapsed == 192
    loaded = SessionSnapshotStore.load(group.root.session.uid, config=group.root.session.config, settings=group.root.session.settings)
    assert loaded.state.elapsed == 192


@pytest.mark.parametrize("action", ["inspect", "wait"])
@pytest.mark.parametrize("truncated", [False, True])
async def test_result_receipts_are_independent_of_tool_framing_and_survive_snapshot(group, monkeypatch, action, truncated):
    from wizolt.agent.results import receive_results
    from wizolt.base import SUBAGENT_RECEIPTS_KEY

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "answer"}, [], "answer"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await finished(group, await group.spawn(group.root.session, "review", "work"))
    runner = group.root.tools
    if truncated:
        monkeypatch.setattr("wizolt.agent.context.MAX_TOOL_OUTPUT_TOKENS", 1)
    monkeypatch.setattr(runner, "tool_message", lambda call, key, output, **kwargs: "New framing: " + runner.context.bound_output(output) + "\nHook feedback")
    payload = {"action": action, "agent_ids": [entry.agent.session.uid]} if action == "wait" else {"action": action, "agent_id": entry.agent.session.uid}
    turn = await runner.run([call("Subagent", [payload])])
    assert bool(turn[0].get(SUBAGENT_RECEIPTS_KEY)) is not truncated
    root = group.root.session
    root.stage_active_turn(turn)
    await root.save_snapshot()
    loaded = SessionSnapshotStore.load(root.uid, config=root.config, settings=root.settings)
    try:
        restored = [message for message in loaded.messages if message.get("role") == "tool"]
        assert len(restored) == 1
        receive_results(loaded, restored, group.results_for(root.uid))
        assert len(restored) == (2 if truncated else 1)
    finally:
        loaded.close()


@pytest.mark.parametrize("encoding", ["legacy", "current", "invalid-json", "invalid-shape"])
async def test_loaded_archive_normalizes_results_for_model_and_preview(group, monkeypatch, encoding):
    from wizolt.agent.results import receive_results
    from wizolt.ui.cli.agents import AgentPreview

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "saved answer"}, [], "saved answer"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "original task"))
    await group.archive(entry.agent.session.uid)
    manifest = dict(root.subagent_entries[0])
    if encoding != "current":
        manifest.update(archived="true", answer="obsolete duplicate")
        manifest["result"] = json.dumps(entry.result) if encoding == "legacy" else "{" if encoding == "invalid-json" else '"not an envelope"'
    # Write the historical on-disk shape, then use the real loader and both runtime consumers.
    root.subagent_entries = [manifest]
    await root.save_snapshot()
    loaded = SessionSnapshotStore.load(root.uid, config=deepcopy(root.config), settings=deepcopy(root.settings))
    loaded.borrow_ownership(root)
    agent = Agent(loaded, output_fn=lambda _: None)
    try:
        item = loaded.subagent_entries[0]
        assert item["archived"] is True and "answer" not in item
        assert isinstance(item["result"], dict)
        turn = []
        receive_results(loaded, turn, loaded.subagents.results_for(root.uid))
        expected = encoding in {"legacy", "current"}
        assert bool(turn) == expected
        preview = AgentPreview(item["instruction"], item["result"].get("text", ""), name="review")
        assert ("saved answer" in "".join(text for _, text in preview.fragments(80, 16))) == expected
        await loaded.save_snapshot()
        again = SessionSnapshotStore.load(root.uid, config=loaded.config, settings=loaded.settings)
        assert again.subagent_entries == loaded.subagent_entries
        again.close()
    finally:
        await close_agent_resources(agent)
        loaded.close()


async def test_archive_releases_branch_slots_preserves_history_and_survives_resume(group, monkeypatch):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "saved answer"}, [], "saved answer"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    root.settings.max_subagents = 2
    first = await finished(group, await group.spawn(root, "review", "original task"))
    nested = await finished(group, await group.spawn(first.agent.session, "nested", "nested task"))
    await group.archive(first.agent.session.uid)
    assert set(group.entries) == {root.uid}
    assert group.counts.total == 1
    assert all(item["archived"] is True and isinstance(item["result"], dict) and "answer" not in item for item in root.subagent_entries)
    for entry in (first, nested):
        saved = SessionSnapshotStore.load(entry.agent.session.uid, config=root.config, settings=root.settings)
        assert any(message.get("content") == "saved answer" for message in saved.messages)
        assert saved.pending_user_inputs == []
        saved.close()
    with pytest.raises(ToolError, match="Unknown agent"):
        await group.send(first.agent.session.uid, "must not restart")
    with pytest.raises(ToolError, match="Cannot archive main"):
        await group.archive(root.uid)
    replacement = await finished(group, await group.spawn(root, "review", "new task"))
    assert replacement.agent.session.uid != first.agent.session.uid
    loaded = SessionSnapshotStore.load(root.uid, config=deepcopy(root.config), settings=deepcopy(root.settings))
    loaded.borrow_ownership(root)
    agent = Agent(loaded, output_fn=lambda _: None)
    try:
        await loaded.subagents.restore()
        assert set(loaded.subagents.entries) == {root.uid, replacement.agent.session.uid}
    finally:
        await close_agent_resources(agent)
        loaded.close()


async def test_archive_cancels_running_child_without_closing_shared_mcp(group, monkeypatch):
    started = asyncio.Event()

    async def request(client, messages, tools=None):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(ModelClient, "request", request)
    closed = []

    async def close():
        closed.append(True)

    monkeypatch.setattr(group.root.session.mcp, "close", close)
    entry = await group.spawn(group.root.session, "busy", "work")
    await started.wait()
    await asyncio.wait_for(group.archive(entry.agent.session.uid), 3)
    assert entry.task is None
    assert entry.status == "interrupted"
    assert not closed


async def test_child_results_are_delivered_once_without_starting_parent_or_polluting_transcript(group, monkeypatch):
    from wizolt.agent.results import RESULT_EVENT
    from wizolt.base import SESSION_EVENT_KEY

    requests = []

    async def request(client, messages, tools=None):
        requests.append((client.session.uid, str(messages)))
        text = "parent answer" if client.session is group.root.session else "child conclusion"
        return {"role": "assistant", "content": text}, [], text

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "inspect"))
    assert all(uid != root.uid for uid, _ in requests)
    assert root.messages == []
    await group.root.run("continue")
    assert "child conclusion" in requests[-1][1]
    events = [message for message in root.messages if message.get(SESSION_EVENT_KEY) == RESULT_EVENT]
    assert len(events) == 1
    assert not any(message.get(SESSION_EVENT_KEY) == RESULT_EVENT for message in root.transcript_messages)
    assert root.state.child_results_seen[entry.agent.session.uid] == entry.result["result_id"]
    await group.root.run("next")
    assert len([message for message in root.messages if message.get(SESSION_EVENT_KEY) == RESULT_EVENT]) == 1


@pytest.mark.parametrize("archive", [False, True])
async def test_unseen_result_survives_resume_and_archive(group, monkeypatch, archive):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "durable result"}, [], "durable result"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "inspect"))
    if archive:
        await group.archive(entry.agent.session.uid)
    loaded = SessionSnapshotStore.load(root.uid, config=deepcopy(root.config), settings=deepcopy(root.settings))
    loaded.borrow_ownership(root)
    agent = Agent(loaded, output_fn=lambda _: None)
    try:
        await loaded.subagents.restore()
        await agent.run("continue")
        assert loaded.state.child_results_seen[entry.agent.session.uid] == entry.result["result_id"]
    finally:
        await close_agent_resources(agent)
        loaded.close()


@pytest.mark.parametrize("wait", [False, True])
async def test_busy_parent_receives_result_at_next_request_and_wait_deduplicates(group, monkeypatch, wait):
    from wizolt.agent.results import RESULT_EVENT
    from wizolt.base import SESSION_EVENT_KEY

    started, release = asyncio.Event(), asyncio.Event()
    parent_requests = []
    entry = None

    async def request(client, messages, tools=None):
        if client.session is not group.root.session:
            started.set()
            await release.wait()
            return {"role": "assistant", "content": "review complete"}, [], "review complete"
        parent_requests.append(str(messages))
        if len(parent_requests) == 1:
            release.set()
            if wait:
                action = call("Subagent", [{"action": "wait", "agent_ids": [entry.agent.session.uid]}])
            else:
                await finished(group, entry)
                action = call("Read", [{"path": "missing.txt", "ranges": [[0, 0]]}])
            return {"role": "assistant", "content": None}, [action], ""
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "review", "inspect")
    await started.wait()
    await group.root.run("other work")
    assert len(parent_requests) == 2
    assert "review complete" not in parent_requests[0]
    assert "review complete" in parent_requests[1]
    events = [message for message in group.root.session.messages if message.get(SESSION_EVENT_KEY) == RESULT_EVENT]
    assert len(events) == (0 if wait else 1)


async def test_failed_child_result_never_reuses_previous_answer_and_routes_only_to_parent(group, monkeypatch):
    async def request(client, messages, tools=None):
        if messages[-1].get("content") == "fail":
            raise ModelError("provider failed")
        return {"role": "assistant", "content": "previous success"}, [], "previous success"

    monkeypatch.setattr(ModelClient, "request", request)
    parent = await finished(group, await group.spawn(group.root.session, "parent", "work"))
    child = await finished(group, await group.spawn(parent.agent.session, "nested", "work"))
    await group.send(child.agent.session.uid, "fail")
    await finished(group, child)
    assert child.result["status"] == "failed"
    assert child.result["text"] == "provider failed"
    assert child.result not in group.results_for(group.root.session.uid)
    assert group.results_for(parent.agent.session.uid) == [child.result]


async def test_interrupting_parent_before_first_answer_keeps_delivered_result(group, monkeypatch):
    from wizolt.agent.results import RESULT_EVENT
    from wizolt.base import SESSION_EVENT_KEY

    entered = asyncio.Event()

    async def request(client, messages, tools=None):
        if client.session is group.root.session:
            entered.set()
            await asyncio.Event().wait()
        return {"role": "assistant", "content": "child result"}, [], "child result"

    monkeypatch.setattr(ModelClient, "request", request)
    await finished(group, await group.spawn(group.root.session, "review", "work"))
    task = asyncio.create_task(group.root.run("retracted input"))
    await entered.wait()
    group.root.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(group.root.session.messages) == 1
    assert group.root.session.messages[0][SESSION_EVENT_KEY] == RESULT_EVENT
    assert group.root.session.transcript_messages == []


async def test_crashed_turn_restores_an_interruption_result_and_receipt_survives_resume(group, monkeypatch):
    from wizolt.agent.results import RESULT_EVENT
    from wizolt.base import SESSION_EVENT_KEY

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "old success"}, [], "old success"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "inspect"))
    old_receipt = entry.result["result_id"]
    entry.agent.session.state.last_turn_status = "running"
    await entry.agent.session.save_snapshot()
    for iteration in range(2):
        loaded = SessionSnapshotStore.load(root.uid, config=deepcopy(root.config), settings=deepcopy(root.settings))
        loaded.borrow_ownership(root)
        agent = Agent(loaded, output_fn=lambda _: None)
        try:
            await loaded.subagents.restore()
            result = loaded.subagents.entry(entry.agent.session.uid).result
            assert result["status"] == "interrupted"
            assert result["result_id"] != old_receipt
            assert "old success" not in result["text"]
            await agent.run(f"continue {iteration}")
            assert sum(message.get(SESSION_EVENT_KEY) == RESULT_EVENT for message in loaded.messages) == 1
        finally:
            await close_agent_resources(agent)
            loaded.close()


async def test_old_tool_receipt_cannot_reannounce_a_newer_result(group):
    from wizolt.agent.results import receive_results
    from wizolt.base import SUBAGENT_RECEIPTS_KEY

    root = group.root.session
    tool = {"role": "tool", "content": "old result", SUBAGENT_RECEIPTS_KEY: {"child": "old"}}
    result = {"agent_id": "child", "result_id": "new", "status": "completed", "text": "new answer"}
    turn = [tool]
    receive_results(root, turn, [result])
    receive_results(root, turn, [result])
    assert len(turn) == 2
    assert root.state.child_results_seen == {"child": "new"}


async def test_failure_before_child_admits_input_still_persists_its_result(group, monkeypatch):
    async def start(agent):
        raise RuntimeError("startup failed")

    monkeypatch.setattr(Agent, "start_session", start)
    entry = await finished(group, await group.spawn(group.root.session, "review", "work"))
    root = group.root.session
    saved = SessionSnapshotStore.load(entry.agent.session.uid, config=deepcopy(root.config), settings=deepcopy(root.settings))
    assert saved.state.turn_result["status"] == "failed"
    assert saved.state.turn_result["text"] == "startup failed"
    assert saved.pending_user_inputs == []
    saved.close()


async def test_archive_manifest_save_failure_keeps_agent_recoverable(group, monkeypatch):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "answer"}, [], "answer"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await finished(group, await group.spawn(group.root.session, "review", "inspect"))
    save = Session.save_snapshot

    async def fail(session):
        if session is group.root.session:
            raise OSError("disk full")
        return await save(session)

    with monkeypatch.context() as patch:
        patch.setattr(Session, "save_snapshot", fail)
        with pytest.raises(OSError, match="disk full"):
            await group.archive(entry.agent.session.uid)
    assert group.entry(entry.agent.session.uid) is entry
    assert not group.root.session.subagent_entries[0].get("archived")
    await group.send(entry.agent.session.uid, "continue")
    await finished(group, entry)
    assert entry.status == "completed"


async def test_subagent_defaults_seed_independent_approvals_and_survive_resume(group, monkeypatch):
    root = group.root.session
    root.config.providers["deepseek"] = ProviderConfig(url="http://test", key="test", model="base")
    root.config.subagent = SubagentDefaults(provider="deepseek", model="child-default", reasoning="high", api="responses")
    root.provider_overrides = {"active_provider": root.config.active_provider}
    one = SubagentTool(root, [{"action": "spawn", "name": "one", "message": "task"}])
    two = SubagentTool(root, [{"action": "spawn", "name": "two", "message": "task"}])
    first, second = one.approval_config(), two.approval_config()
    assert first.config.active_provider == second.config.active_provider == "deepseek"
    assert first.config.provider.model == second.config.provider.model == "child-default"
    first.config.active_provider = root.config.active_provider
    first.config.provider.model = "approved-model"
    assert second.config.provider.model == "child-default"

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    await one.call()
    await two.call()
    direct = await group.spawn(root, "direct", "task")
    for entry in tuple(group.entries.values())[1:]:
        await finished(group, entry)
    assert direct.agent.session.config.active_provider == "deepseek"
    children = {entry.agent.session.agent_name: entry.agent.session for entry in group.entries.values() if entry.parent}
    assert children["one"].config.provider.model == "approved-model"
    assert children["two"].config.provider.model == "child-default"
    assert root.config.provider.model != "approved-model"
    root.config.subagent = SubagentDefaults(provider="deepseek", model="changed-after-spawn")
    loaded = SessionSnapshotStore.load(children["one"].uid, config=deepcopy(root.config), settings=deepcopy(root.settings), cwd=root.cwd)
    assert loaded.config.provider.model == "approved-model"


async def test_second_turn_on_same_agent_is_rejected_without_touching_first(group, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def request(client, messages, tools=None):
        entered.set()
        await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    task = asyncio.create_task(group.root.run("first"))
    await asyncio.wait_for(entered.wait(), 3)
    try:
        with pytest.raises(WizoltError, match="already has a turn"):
            await group.root.run("second")
        assert not task.done() and not task.cancelling()
        assert not any(m.get("content") == "second" for m in group.root.session.messages)
    finally:
        release.set()
        await task


@pytest.mark.parametrize("tool,yolo", [("Bash", False), ("Subagent", True)])
async def test_headless_child_approval_refuses_without_reading_process_stdin(group, monkeypatch, tool, yolo):
    def forbidden_input(*_args):
        pytest.fail("background child read process stdin")

    monkeypatch.setattr("builtins.input", forbidden_input)
    group.root.session.settings.yolo = yolo
    requests = []

    async def request(client, messages, tools=None):
        requests.append(deepcopy(messages))
        if len(requests) == 1:
            args = ["touch child-approval-sentinel"] if tool == "Bash" else [{"action": "spawn", "name": "nested", "message": "task"}]
            return {}, [call(tool, args)], ""
        return {"role": "assistant", "content": "approval unavailable"}, [], "approval unavailable"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "headless", "task")
    await finished(group, entry)
    assert entry.status == "completed"
    assert "Subagent approval requires an interactive frontend" in str(requests[-1])
    assert len(group.entries) == 2
    assert not Path(group.root.session.cwd, "child-approval-sentinel").exists()


async def test_child_tool_cannot_stop_main_or_wait_for_itself(group, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def request(client, messages, tools=None):
        if client.session is group.root.session:
            entered.set()
            await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    child = await group.spawn(group.root.session, "child", "task")
    await finished(group, child)
    main_turn = asyncio.create_task(group.root.run("main work"))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        with pytest.raises(ToolError, match="Cannot stop the main"):
            await SubagentTool(child.agent.session, [{"action": "stop", "agent_id": group.root.session.uid}]).call()
        for action in ("stop", "wait"):
            with pytest.raises(ToolError, match="calling agent"):
                target = {"agent_ids": [child.agent.session.uid]} if action == "wait" else {"agent_id": child.agent.session.uid}
                await SubagentTool(child.agent.session, [{"action": action, **target}]).call()
        assert not main_turn.done() and not main_turn.cancelling()
    finally:
        release.set()
        await main_turn


async def test_two_spawns_have_independent_approval_settings_before_first_request_and_on_resume(group, monkeypatch):
    root = group.root.session
    root.settings.yolo = True
    root.config.providers["alternate"] = ProviderConfig(url="http://alternate", key="sk-test", model="gpt-4", reasoning="low")
    replies = iter(["c", "v", "", "config", "view", ""])
    command_loop = CommandLoop(group.root, input_fn=lambda _: next(replies), output_fn=lambda _: None)
    settings_seen, views, requests = [], [], {}

    async def configure(settings):
        assert len(group.entries) == 1 + len(settings_seen)
        assert settings is not root
        editor = ModelSettingsEditor(settings, command_loop.presentation, False)
        if not settings_seen:
            commands.set_provider(editor, "alternate")
        await commands.set_model(editor, "o3" if not settings_seen else "o4-mini")
        commands.set_reasoning(editor, "high" if not settings_seen else "low")
        commands.set_api(editor, "responses")
        settings_seen.append(settings)

    async def view(task):
        views.append(dict(task.rows))

    async def request(client, messages, tools=None):
        s = client.session
        requests[s.agent_name] = (s.config.active_provider, s.config.provider.model, s.config.provider.reasoning, s.config.provider.api)
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    group.root.hooks.approval_config = configure
    group.root.hooks.text_viewer = view
    await group.root.tools.run([
        call("Subagent", [{"action": "spawn", "name": "one", "message": "task one"}]),
        call("Subagent", [{"action": "spawn", "name": "two", "message": "task two"}]),
    ])
    assert not root.tool_errors
    children = [entry for entry in group.entries.values() if entry.parent]
    assert len(children) == 2
    for entry in children:
        await finished(group, entry)
        restored = SessionSnapshotStore.load(entry.agent.session.uid, config=deepcopy(root.config), settings=deepcopy(root.settings), cwd=root.cwd)
        assert restored.config.active_provider == entry.agent.session.config.active_provider
        assert restored.config.provider.model == entry.agent.session.config.provider.model
        assert restored.config.provider.reasoning == entry.agent.session.config.provider.reasoning
        assert restored.config.provider.api == "responses"
    assert requests == {"one": ("alternate", "o3", "high", "responses"), "two": ("default", "o4-mini", "low", "responses")}
    assert settings_seen[0] is not settings_seen[1]
    assert [view["model"] for view in views] == ["o3", "o4-mini"]
    assert root.config.active_provider == "default"
    assert root.config.provider.model == "gpt-4"
    assert root.provider_overrides == {}


@pytest.mark.parametrize("reply", ["n", None, "cost too high"])
async def test_yolo_spawn_refusal_after_configuration_leaves_no_child_or_parent_changes(group, reply):
    root = group.root.session
    root.settings.yolo = True
    replies = iter(["c", reply])
    CommandLoop(group.root, input_fn=lambda _: next(replies), output_fn=lambda _: None)

    async def configure(settings):
        settings.config.provider.model = "different"

    group.root.hooks.approval_config = configure
    await group.root.tools.run([call("Subagent", [{"action": "spawn", "name": "child", "message": "task"}])])
    assert len(group.entries) == 1
    assert root.subagent_entries == []
    assert root.config.provider.model == "gpt-4"
    assert "Cancelled" in root.tool_errors[-1].error


async def test_yolo_send_requires_approval_and_does_not_change_child_settings(group):
    root = group.root.session
    root.settings.yolo = True
    child = await group.spawn(root, "child", "initial")
    task = child.task
    group.stop(child.agent.session.uid)
    await asyncio.gather(task, return_exceptions=True)
    pending = list(child.agent.session.pending_user_inputs)
    prompts = []
    CommandLoop(group.root, input_fn=lambda prompt: prompts.append(prompt) or "n", output_fn=lambda _: None)
    await group.root.tools.run([call("Subagent", [{"action": "send", "agent_id": child.agent.session.uid, "message": "extra"}])])
    assert len(prompts) == 1
    assert child.agent.session.pending_user_inputs == pending
    assert "Cancelled" in root.tool_errors[-1].error


@pytest.mark.parametrize("limit", [1, 3])
async def test_running_limit_is_group_wide_and_settled_children_free_their_slots(group, monkeypatch, limit):
    release = asyncio.Event()

    async def request(client, messages, tools=None):
        await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    root.settings.max_subagents = limit
    root_schema = next(s for s in Tool.resolved_schemas(root) if s["function"]["name"] == "Subagent")
    assert f"Maximum running child agents: {limit} (excluding main)" in root_schema["function"]["description"]
    parent, entries = root, []
    for index in range(limit):
        entries.append(await group.spawn(parent, f"child {index}", "task"))
        parent = entries[-1].agent.session
        parent.settings.max_subagents = 32  # child settings cannot increase group admission.
    with pytest.raises(ToolError, match=f"Subagent limit reached: {limit} of {limit} agents running"):
        await group.spawn(parent, "overflow", "task")
    child_schema = next(s for s in Tool.resolved_schemas(parent) if s["function"]["name"] == "Subagent")
    assert f"Maximum running child agents: {limit} (excluding main)" in child_schema["function"]["description"]
    # Steering an agent that already holds a slot needs no new one.
    await group.send(entries[0].agent.session.uid, "steer")
    release.set()
    for entry in entries:
        await finished(group, entry)
    assert group.active == 0
    # Settled children keep their place in the group while new work fits again.
    await finished(group, await group.spawn(root, "after", "task"))
    await group.send(entries[0].agent.session.uid, "follow-up")
    await finished(group, entries[0])
    assert len(group.entries) == limit + 2


async def test_waking_an_idle_child_needs_a_slot_but_queueing_and_user_input_do_not(group, monkeypatch):
    release = asyncio.Event()
    release.set()

    async def request(client, messages, tools=None):
        await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    group.root.session.settings.max_subagents = 1
    idle = await finished(group, await group.spawn(group.root.session, "idle", "task"))
    release.clear()
    busy = await group.spawn(group.root.session, "busy", "task")
    uid = idle.agent.session.uid
    with pytest.raises(ToolError, match="Subagent limit reached: 1 of 1"):
        await group.send(uid, "wake")
    assert idle.agent.session.pending_user_inputs == [] and idle.task is None
    await group.send(uid, "queued", start=False)
    assert idle.task is None and [item.text for item in idle.agent.session.pending_user_inputs] == ["queued"]
    # The user typing into a child's frontend is never refused by the model's limit.
    await group.send(uid, "from the user", commands=True)
    assert idle.task is not None
    release.set()
    await finished(group, busy)
    await finished(group, idle)
    assert idle.agent.session.pending_user_inputs == []


async def test_zero_limit_turns_subagents_off_for_the_model(group):
    root = group.root.session
    assert any(s["function"]["name"] == "Subagent" for s in Tool.resolved_schemas(root))
    root.settings.max_subagents = 0
    assert not any(s["function"]["name"] == "Subagent" for s in Tool.resolved_schemas(root))
    with pytest.raises(ToolError, match=r"Subagents are off \(runtime.max_subagents = 0\)"):
        await group.spawn(root, "child", "task")
    assert set(group.entries) == {root.uid}


@pytest.mark.parametrize("value", [-1, 33, True, "3", 1.5])
def test_invalid_subagent_limit_config_is_rejected(value):
    with pytest.raises(ConfigError):
        RuntimeSettings.from_dict({"runtime": {"max_subagents": value}})


@pytest.mark.parametrize("value", [0, 3, 32])
def test_valid_subagent_limit_config(value):
    assert RuntimeSettings.from_dict({"runtime": {"max_subagents": value}}).max_subagents == value


async def test_parallel_engines_isolate_context_config_and_statistics(group, monkeypatch):
    root = group.root.session
    root.messages.append({"role": "user", "content": "parent secret"})
    entered = asyncio.Event()
    release = asyncio.Event()
    requests = {}

    async def request(client, messages, tools=None):
        requests[client.session.agent_name] = deepcopy(messages)
        if len(requests) == 2:
            entered.set()
        await release.wait()
        tokens = 100 if client.session.agent_name == "one" else 200
        client.session.usage.add({"prompt_tokens": tokens, "completion_tokens": 10}, budget=1000)
        return {"role": "assistant", "content": client.session.agent_name}, [], client.session.agent_name

    monkeypatch.setattr(ModelClient, "request", request)
    one = await group.spawn(root, "one", "task one")
    two = await group.spawn(root, "two", "task two")
    await asyncio.wait_for(entered.wait(), 3)
    assert one.status == two.status == "running"
    assert one.agent.session.cwd == two.agent.session.cwd == root.cwd
    assert all("parent secret" not in str(messages) for messages in requests.values())
    assert "task two" not in str(requests["one"])
    assert "task one" not in str(requests["two"])
    one.agent.session.config.provider.model = "changed"
    assert two.agent.session.config.provider.model == root.config.provider.model == "gpt-4"
    release.set()
    await finished(group, one)
    await finished(group, two)
    assert root.usage.calls == 0
    assert one.agent.session.usage.prompt_tokens == 100
    assert two.agent.session.usage.prompt_tokens == 200
    assert one.agent.session.usage.context_percent() == 10
    assert two.agent.session.usage.context_percent() == 20
    assert one.agent.session.messages[-1]["content"] == "one"
    assert two.agent.session.messages[-1]["content"] == "two"


async def test_steering_is_claimed_once_by_the_running_agent(group, monkeypatch, tmp_path):
    (tmp_path / "a.txt").write_text("shared file")
    entered, release = asyncio.Event(), asyncio.Event()
    requests = []

    async def request(client, messages, tools=None):
        requests.append(deepcopy(messages))
        if len(requests) == 1:
            entered.set()
            await release.wait()
            return {}, [call("Read", [{"path": "a.txt", "ranges": [[0, 0]]}])], ""
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "reader", "read the shared file")
    await asyncio.wait_for(entered.wait(), 3)
    await group.send(entry.agent.session.uid, "also inspect the end")
    release.set()
    await finished(group, entry)
    assert len(requests) == 2
    assert sum("also inspect the end" in str(message) for message in requests[1]) == 1
    assert entry.agent.session.state.round_count == 1
    assert entry.agent.session.pending_user_inputs == []
    assert entry.agent.session.tool_records[0].name == "Read"
    assert group.root.session.tool_records == []


async def test_followup_reuses_child_history_and_queue_only_does_not_wake_it(group, monkeypatch):
    requests = []

    async def request(client, messages, tools=None):
        requests.append(deepcopy(messages))
        return {"role": "assistant", "content": "answer"}, [], "answer"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "child", "first task")
    await finished(group, entry)
    uid = entry.agent.session.uid
    await group.send(uid, "queued instruction", start=False)
    assert entry.task is None
    assert len(requests) == 1
    await group.send(uid, "second task")
    await finished(group, entry)
    assert "first task" in str(requests[1])
    assert "queued instruction" in str(requests[1])
    assert "second task" in str(requests[1])
    assert entry.agent.session.state.round_count == 2


async def test_send_to_settled_child_returns_new_turn_without_stale_result(group, monkeypatch):
    second_started, release_second = asyncio.Event(), asyncio.Event()
    requests = 0

    async def request(client, messages, tools=None):
        nonlocal requests
        requests += 1
        if requests == 2:
            second_started.set()
            await release_second.wait()
        answer = f"answer {requests}"
        return {"role": "assistant", "content": answer}, [], answer

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await finished(group, await group.spawn(group.root.session, "child", "first task"))
    old_result_id = entry.result["result_id"]

    rows = json.loads(
        await SubagentTool(
            group.root.session,
            [{"action": "send", "agent_id": entry.agent.session.uid, "message": "second task", "start": True}],
        ).call()
    )

    assert rows[0]["status"] == "running"
    assert rows[0]["answer"] == ""
    assert rows[0]["result_id"] == ""
    await asyncio.wait_for(second_started.wait(), 3)
    release_second.set()
    waited = json.loads(
        await SubagentTool(group.root.session, [{"action": "wait", "agent_ids": [entry.agent.session.uid]}]).call()
    )
    assert waited[0]["answer"] == "answer 2"
    assert waited[0]["result_id"] != old_result_id


@pytest.mark.parametrize("outcome", ["completed", "failed", "interrupted"])
@pytest.mark.parametrize("start", [False, True])
@pytest.mark.parametrize("boundary", ["turn", "consumer"])
async def test_send_during_final_snapshot_hands_off_to_a_new_consumer(group, monkeypatch, outcome, start, boundary):
    saving, release = asyncio.Event(), asyncio.Event()
    original = Session.save_snapshot
    gated = False

    async def save(session):
        nonlocal gated
        if session.agent_parent and session.state.last_turn_status == outcome and bool(session._active_runs) == (boundary == "turn") and not gated:
            gated = True
            saving.set()
            await release.wait()
        return await original(session)

    async def request(client, messages, tools=None):
        if not gated:
            if outcome == "failed":
                raise ModelError("provider failed")
            if outcome == "interrupted":
                raise asyncio.CancelledError
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(Session, "save_snapshot", save)
    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "handoff", "first")
    await asyncio.wait_for(saving.wait(), 3)
    if boundary == "consumer":
        assert entry.status == outcome
    await group.send(entry.agent.session.uid, "second", start=start)
    release.set()
    await finished(group, entry)
    resumed = start or outcome == "completed"
    assert entry.agent.session.state.round_count == (2 if resumed else 1)
    assert entry.status == ("completed" if resumed else outcome)
    assert [item.text for item in entry.agent.session.pending_user_inputs] == ([] if resumed else ["second"])
    assert sum(item.get("content") == "second" for item in entry.agent.session.messages) == int(resumed)


@pytest.mark.parametrize("failure", [False, True])
async def test_interrupted_or_failed_child_keeps_held_work_paused(group, monkeypatch, failure):
    entered, release = asyncio.Event(), asyncio.Event()

    async def request(client, messages, tools=None):
        entered.set()
        await release.wait()
        raise ModelError("provider failed")

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "paused", "first")
    await asyncio.wait_for(entered.wait(), 3)
    entry.agent.session.enqueue_user_input("held work", next_turn=True)
    if failure:
        release.set()
    else:
        group.stop(entry.agent.session.uid)
    await finished(group, entry)
    assert entry.status == ("failed" if failure else "interrupted")
    assert [item.text for item in entry.agent.session.pending_user_inputs] == ["held work"]
    assert entry.task is None


async def test_timeout_and_stop_do_not_cancel_siblings(group, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    count = 0

    async def request(client, messages, tools=None):
        nonlocal count
        count += 1
        if count == 2:
            started.set()
        await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    one = await group.spawn(group.root.session, "one", "one")
    two = await group.spawn(group.root.session, "two", "two")
    await asyncio.wait_for(started.wait(), 3)
    await group.wait([one.agent.session.uid], 0)
    assert one.status == two.status == "running"
    group.stop(one.agent.session.uid)
    await finished(group, one)
    assert one.status == "interrupted"
    assert two.status == "running"
    release.set()
    await finished(group, two)
    assert two.status == "completed"


@pytest.mark.parametrize("timeout,expected", [(None, 180), ("omitted", 180), (0, 0), (180, 180), (600, 600), (900, 600)])
async def test_wait_timeout_defaults_and_bounds_leave_child_running(group, monkeypatch, timeout, expected):
    entered, release = asyncio.Event(), asyncio.Event()

    async def request(client, messages, tools=None):
        entered.set()
        await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "long-task", "task")
    await asyncio.wait_for(entered.wait(), 3)
    real_wait = asyncio.wait
    timeouts = []

    async def immediate_wait(tasks, *, timeout, return_when):
        timeouts.append(timeout)
        assert return_when == asyncio.FIRST_COMPLETED
        return await real_wait(tasks, timeout=0, return_when=return_when)

    payload = {"action": "wait", "agent_ids": [entry.agent.session.uid]}
    if timeout != "omitted":
        payload["timeout"] = timeout
    with monkeypatch.context() as clock:
        clock.setattr(asyncio, "wait", immediate_wait)
        result = json.loads(await SubagentTool(group.root.session, [payload]).call())
    assert timeouts == [expected]
    assert result == []
    assert entry.status == "running"
    assert not entry.task.cancelling()
    release.set()
    await finished(group, entry)


@pytest.mark.parametrize("outcome", ["completed", "failed", "interrupted"])
async def test_wait_any_returns_first_settled_target_and_keeps_others_running(group, monkeypatch, outcome):
    release = {name: asyncio.Event() for name in ("first", "second", "outside")}

    async def request(client, messages, tools=None):
        name = client.session.agent_name
        await release[name].wait()
        if name == "second" and outcome == "failed":
            raise ModelError("test failure")
        return {"role": "assistant", "content": name}, [], name

    monkeypatch.setattr(ModelClient, "request", request)
    first, second, outside = [await group.spawn(group.root.session, name, "task") for name in release]
    ids = [first.agent.session.uid, second.agent.session.uid]
    waiter = asyncio.create_task(SubagentTool(group.root.session, [{"action": "wait", "agent_ids": ids}]).call())
    release["outside"].set()
    await finished(group, outside)
    assert not waiter.done()
    if outcome == "interrupted":
        group.stop(ids[1])
    else:
        release["second"].set()
    rows = json.loads(await asyncio.wait_for(waiter, 3))
    assert [(row["agent_id"], row["status"]) for row in rows] == [(ids[1], outcome)]
    assert first.task is not None and not first.task.done() and not first.task.cancelling()
    release["first"].set()
    await finished(group, first)
    settled = await group.wait([ids[1], ids[0], ids[1]], 0)
    assert settled == [second, first]


async def test_wait_all_returns_once_every_target_settles(group, monkeypatch):
    release = {name: asyncio.Event() for name in ("first", "second")}

    async def request(client, messages, tools=None):
        await release[client.session.agent_name].wait()
        return {"role": "assistant", "content": client.session.agent_name}, [], client.session.agent_name

    monkeypatch.setattr(ModelClient, "request", request)
    first, second = [await group.spawn(group.root.session, name, "task") for name in release]
    ids = [first.agent.session.uid, second.agent.session.uid]
    tool = SubagentTool(group.root.session, [{"action": "wait", "agent_ids": ids, "mode": "all"}])
    assert tool.short_args()[0] == "wait all"  # The transcript names the mode.
    waiter = asyncio.create_task(tool.call())
    release["second"].set()
    await finished(group, second)
    await asyncio.sleep(0.05)
    assert not waiter.done()  # One settled is not all.
    release["first"].set()
    rows = json.loads(await asyncio.wait_for(waiter, 3))
    assert sorted((row["agent_id"], row["status"]) for row in rows) == sorted([(ids[0], "completed"), (ids[1], "completed")])


async def test_wait_all_timeout_reports_every_target_with_its_state(group, monkeypatch):
    release = asyncio.Event()

    async def request(client, messages, tools=None):
        if client.session.agent_name == "slow":
            await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    quick, slow = [await group.spawn(group.root.session, name, "task") for name in ("quick", "slow")]
    await finished(group, quick)
    rows = json.loads(await SubagentTool(group.root.session, [{"action": "wait", "mode": "all", "agent_ids": [quick.agent.session.uid, slow.agent.session.uid], "timeout": 0}]).call())
    assert {row["agent_id"]: row["status"] for row in rows} == {quick.agent.session.uid: "completed", slow.agent.session.uid: "running"}
    with pytest.raises(ToolError, match='mode must be "any" or "all"'):
        await group.wait([quick.agent.session.uid], 0, mode="some")
    release.set()
    await finished(group, slow)


@pytest.mark.parametrize("length", [60, 5_000])
async def test_wait_rows_show_the_answer_head_and_flag_the_cut(group, monkeypatch, length):
    answer = "HEAD " + "x" * (length - 5)

    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": answer}, [], answer

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await finished(group, await group.spawn(group.root.session, "review", "work"))
    row = json.loads(await SubagentTool(group.root.session, [{"action": "wait", "timeout": 0, "agent_ids": [entry.agent.session.uid]}]).call())[0]
    assert row["truncated"] is (length > 4_000)
    assert row["answer"] == answer[:4_000]
    assert (row["answer"] == answer) is (length <= 4_000)  # The head, never the tail.


async def test_cancel_wait_does_not_cancel_children(group, monkeypatch):
    async def request(client, messages, tools=None):
        await asyncio.Event().wait()

    monkeypatch.setattr(ModelClient, "request", request)
    entries = [await group.spawn(group.root.session, name, "task") for name in ("first", "second")]
    waiter = asyncio.create_task(group.wait([entry.agent.session.uid for entry in entries]))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert all(entry.task is not None and not entry.task.cancelling() for entry in entries)


async def test_wait_follows_consumer_handoff(group, monkeypatch):
    saving, release_save, resumed, release_turn = (asyncio.Event() for _ in range(4))
    original = Session.save_snapshot
    gated = False

    async def save(session):
        nonlocal gated
        if session.agent_parent and session.state.last_turn_status == "completed" and not session._active_runs and not gated:
            gated = True
            saving.set()
            await release_save.wait()
        return await original(session)

    async def request(client, messages, tools=None):
        if gated:
            resumed.set()
            await release_turn.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(Session, "save_snapshot", save)
    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "handoff", "first")
    await asyncio.wait_for(saving.wait(), 3)
    waiter = asyncio.create_task(group.wait([entry.agent.session.uid]))
    await group.send(entry.agent.session.uid, "second")
    release_save.set()
    await asyncio.wait_for(resumed.wait(), 3)
    assert not waiter.done()
    release_turn.set()
    assert await asyncio.wait_for(waiter, 3) == [entry]
    assert entry.task is None
    with pytest.raises(ToolError):
        await group.wait([entry.agent.session.uid, "missing"], 0)
    with pytest.raises(ToolError, match="main"):
        await group.wait([entry.agent.session.uid, group.root.session.uid], 0)


@pytest.mark.parametrize("ids", [[], "one", [None], [1], [""], ["missing"]])
async def test_wait_rejects_invalid_targets(group, ids):
    with pytest.raises(ToolError):
        await SubagentTool(group.root.session, [{"action": "wait", "agent_ids": ids}]).call()


@pytest.mark.parametrize("optional_fields", [{}, {"agent_ids": None}])
async def test_default_wait_selects_only_running_direct_children(group, monkeypatch, optional_fields):
    release = {name: asyncio.Event() for name in ("parent", "nested")}

    async def request(client, messages, tools=None):
        if client.session.agent_name in release:
            await release[client.session.agent_name].wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    payload = {"action": "wait", **optional_fields}
    assert json.loads(await SubagentTool(root, [payload]).call()) == []
    await finished(group, await group.spawn(root, "old-result", "work"))
    parent = await group.spawn(root, "parent", "work")
    nested = await group.spawn(parent.agent.session, "nested", "work")
    assert not SubagentTool(root, [payload]).needs_confirmation()
    assert json.loads(await SubagentTool(nested.agent.session, [payload]).call()) == []
    main_wait = asyncio.create_task(SubagentTool(root, [payload]).call())
    parent_wait = asyncio.create_task(SubagentTool(parent.agent.session, [payload]).call())
    await asyncio.sleep(0)
    assert not main_wait.done() and not parent_wait.done()
    release["nested"].set()
    rows = json.loads(await asyncio.wait_for(parent_wait, 3))
    assert [row["agent_id"] for row in rows] == [nested.agent.session.uid]
    assert not main_wait.done()
    release["parent"].set()
    rows = json.loads(await asyncio.wait_for(main_wait, 3))
    assert [row["agent_id"] for row in rows] == [parent.agent.session.uid]
    assert json.loads(await SubagentTool(root, [payload]).call()) == []
    with pytest.raises(ToolError, match="uses agent_ids"):
        await SubagentTool(root, [{"action": "wait", "agent_id": parent.agent.session.uid}]).call()


@pytest.mark.parametrize("timeout", ["60", True, [], {}, 0.5])
async def test_wait_rejects_invalid_timeout_even_for_settled_or_empty_targets(group, monkeypatch, timeout):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    entry = await finished(group, await group.spawn(root, "review", "work"))
    for selection in ({}, {"agent_ids": [entry.agent.session.uid]}):
        with pytest.raises(ToolError, match="timeout must be an integer"):
            await SubagentTool(root, [{"action": "wait", "timeout": timeout, **selection}]).call()
    rows = json.loads(await SubagentTool(root, [{"action": "wait", "timeout": None, "agent_ids": [entry.agent.session.uid]}]).call())
    assert rows[0]["status"] == "completed"


def test_wait_schema_exposes_long_wait_limit_and_default():
    schema = SubagentTool.params_schema()["properties"]["timeout"]
    assert schema["minimum"] == 0 and schema["maximum"] == 600
    assert "180" in schema["description"]


@pytest.mark.parametrize("previous", ["", "earlier answer"])
async def test_stop_and_list_survive_interrupted_tool_call_only_history(group, monkeypatch, previous):
    entered, release = asyncio.Event(), asyncio.Event()
    requests = {}
    blocked = 0

    async def request(client, messages, tools=None):
        nonlocal blocked
        uid = client.session.uid
        requests[uid] = requests.get(uid, 0) + 1
        if requests[uid] == 1:
            return {"role": "assistant", "content": None}, [call("Read", [{"path": "missing.txt", "ranges": [[0, 0]]}])], ""
        blocked += 1
        if blocked == 2:
            entered.set()
        await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    root.messages.append({"role": "assistant", "content": None})
    one = await group.spawn(root, "api-review", "inspect API")
    if previous:
        one.agent.session.messages.append({"role": "assistant", "content": previous})
    two = await group.spawn(root, "ui-review", "inspect UI")
    await asyncio.wait_for(entered.wait(), 3)
    stop = SubagentTool(root, [{"action": "stop", "agent_id": one.agent.session.uid}])
    result = json.loads(await stop.call())[0]
    assert result["status"] == "interrupted"
    assert result["answer"] == previous
    assert one.task is None and one.agent._active_task is None
    assert two.status == "running"
    assert any(
        m.get("role") == "assistant" and m.get("content") is None for m in one.agent.session.messages
    )
    assert json.loads(await stop.call())[0]["status"] == "interrupted"  # repeated stops are safe.
    listing = json.loads(await SubagentTool(root, [{"action": "list"}]).call())
    assert [row["status"] for row in listing] == ["idle", "interrupted", "running"]
    assert all("answer" not in row for row in listing)
    release.set()
    await finished(group, two)


@pytest.mark.parametrize("name", ["main", "MAIN", "api-review", " API-review "])
async def test_agent_names_are_required_and_unique_across_the_group(group, name):
    entry = await group.spawn(group.root.session, "api-review", "review")
    group.stop(entry.agent.session.uid)
    await group.wait([entry.agent.session.uid], 3)
    with pytest.raises(ToolError, match="name already in use"):
        await group.spawn(entry.agent.session, name, "nested review")
    assert len(group.entries) == 2


async def test_failed_child_can_be_followed_up_without_losing_context(group, monkeypatch):
    failed = True

    async def request(client, messages, tools=None):
        if failed:
            raise ModelError("provider failed")
        return {"role": "assistant", "content": "recovered"}, [], "recovered"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "child", "task")
    await finished(group, entry)
    assert entry.status == "failed"
    assert "provider failed" in entry.error
    failed = False
    await group.send(entry.agent.session.uid, "retry")
    await finished(group, entry)
    assert entry.status == "completed"


async def test_child_references_and_queued_inputs_survive_snapshot_deltas(group, monkeypatch):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "saved"}, [], "saved"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    root.messages.append({"role": "user", "content": "main"})
    await root.save_snapshot()  # references are added by subsequent deltas, not the first snapshot.
    entry = await group.spawn(root, "saved child", "task")
    await finished(group, entry)
    await group.send(entry.agent.session.uid, "pending", start=False)
    restored = SessionSnapshotStore.load(root.uid, config=deepcopy(root.config), settings=deepcopy(root.settings), cwd=root.cwd)
    assert restored.subagent_entries == root.subagent_entries
    assert [item.uid for item in SessionSnapshotStore.list_sessions(root.config.data_dir, root.cwd)] == [root.uid]
    child = SessionSnapshotStore.load(entry.agent.session.uid, config=deepcopy(root.config), settings=deepcopy(root.settings), cwd=root.cwd)
    assert child.agent_name == "saved child"
    assert child.agent_parent == root.uid
    assert child.pending_user_inputs[0].text == "pending"
    assert any(message.get("content") == "saved" for message in child.messages)


async def test_restored_group_keeps_child_context_usage_and_queue_without_running(group, monkeypatch):
    async def request(client, messages, tools=None):
        client.session.usage.add({"prompt_tokens": 320, "completion_tokens": 10}, budget=1000)
        return {"role": "assistant", "content": "child history"}, [], "child history"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    root.messages.append({"role": "user", "content": "main history"})
    entry = await group.spawn(root, "child", "original task")
    await finished(group, entry)
    await group.send(entry.agent.session.uid, "held input", start=False)
    restored = SessionSnapshotStore.load(root.uid, config=deepcopy(root.config), settings=deepcopy(root.settings), cwd=root.cwd)
    bootstrap_features(restored)
    restored.borrow_ownership(root)
    agent = Agent(restored, output_fn=lambda _: None)
    try:
        await restored.subagents.restore()
        child = restored.subagents.entry(entry.agent.session.uid)
        assert child.task is None
        assert child.instruction == "original task"
        assert child.agent.session.pending_user_inputs[0].text == "held input"
        assert child.agent.session.usage.prompt_tokens == 320
        assert "child history" in str(child.agent.session.messages)
        assert "main history" not in str(child.agent.session.messages)
        assert "child history" not in str(restored.messages)
        assert restored.usage.calls == 0
    finally:
        await close_agent_resources(agent)
        restored.close()


@pytest.mark.parametrize("damage", ["missing", "header", "record", "attach"])
async def test_bad_child_snapshot_does_not_block_healthy_family_restore(group, monkeypatch, damage):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "retained answer"}, [], "retained answer"

    monkeypatch.setattr(ModelClient, "request", request)
    root = group.root.session
    bad = await group.spawn(root, "bad", "bad task")
    healthy = await group.spawn(root, "healthy", "healthy task")
    descendant = await group.spawn(bad.agent.session, "descendant", "descendant task")
    for entry in (bad, healthy, descendant):
        await finished(group, entry)
    await close_agent_resources(group.root)
    path = Path(SessionSnapshotStore.find_session_path(root.config.data_dir, bad.agent.session.uid))
    if damage == "missing":
        path.unlink()
    elif damage == "header":
        path.write_text("not json\n")
    elif damage == "record":
        path.write_text(path.read_text() + "not json\n")
    restored = SessionSnapshotStore.load(root.uid, config=deepcopy(root.config), settings=deepcopy(root.settings), cwd=root.cwd)
    bootstrap_features(restored)
    restored.borrow_ownership(root)
    agent = Agent(restored, output_fn=lambda _: None)
    try:
        if damage == "attach":
            async def created(child):
                if child.session.uid == bad.agent.session.uid:
                    raise ValueError("bad restored frontend")
            restored.subagents.on_created = created
        problems = await restored.subagents.restore()
        assert len(problems) == 1 and bad.agent.session.uid in problems[0]
        assert set(restored.subagents.entries) == {root.uid, healthy.agent.session.uid, descendant.agent.session.uid}
        for original in (healthy, descendant):
            loaded = restored.subagents.entry(original.agent.session.uid)
            assert loaded.answer == "retained answer" and loaded.task is None
        assert len(restored.subagent_entries) == 3  # keep the damaged log recoverable
    finally:
        await close_agent_resources(agent)
        restored.close()


@pytest.mark.parametrize("retained,name,error", [(1, "new", "1 agents retained"), (32, "existing", "name already in use")])
async def test_restore_serializes_admission_before_retention_and_name_checks(group, monkeypatch, retained, name, error):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "existing", "task")
    await finished(group, entry)
    root = group.root.session
    restored = SessionSnapshotStore.load(root.uid, config=deepcopy(root.config), settings=deepcopy(root.settings), cwd=root.cwd)
    monkeypatch.setattr("wizolt.agent.subagents.MAX_SUBAGENTS", retained)
    bootstrap_features(restored)
    restored.borrow_ownership(root)
    agent = Agent(restored, output_fn=lambda _: None)
    loading, release = threading.Event(), threading.Event()
    original = SessionSnapshotStore.load

    def load(*args, **kwargs):
        loading.set()
        assert release.wait(3)
        return original(*args, **kwargs)

    monkeypatch.setattr(SessionSnapshotStore, "load", load)
    restoring = asyncio.create_task(restored.subagents.restore())
    spawning = None
    try:
        assert await asyncio.to_thread(loading.wait, 3)
        spawning = asyncio.create_task(restored.subagents.spawn(restored, name, "new task"))
        await asyncio.sleep(0)
        assert not spawning.done()
        release.set()
        assert await restoring == []
        with pytest.raises(ToolError, match=error):
            await spawning
    finally:
        release.set()
        await asyncio.gather(restoring, *([spawning] if spawning else []), return_exceptions=True)
        await close_agent_resources(agent)
        restored.close()


async def test_rejected_operations_do_not_create_or_wake_agents(group):
    with pytest.raises(ToolError, match="Unknown agent"):
        await group.send("missing", "hello")
    with pytest.raises(ToolError, match="name and message"):
        await group.spawn(group.root.session, "", "task")
    with pytest.raises(ToolError, match="main agent"):
        await group.send(group.root.session.uid, "loop")
    await group.close()
    with pytest.raises(ToolError, match="closed"):
        await group.spawn(group.root.session, "new", "task")
    assert len(group.entries) == 1


async def test_nested_agent_inherits_its_immediate_parents_hooks_and_sanitizes_name(group, monkeypatch):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    parent = await group.spawn(group.root.session, "parent", "task")
    await finished(group, parent)
    hook = HookCommand("PreToolUse", "true")
    parent.agent.session.shell_hooks = ShellHooks((hook,), parent.agent.session.cwd)
    nested = await group.spawn(parent.agent.session, "\x1b\n" + "very long child name " * 10, "nested task")
    await finished(group, nested)
    assert nested.parent == parent.agent.session.uid
    assert nested.agent.session.shell_hooks.configured == (hook,)
    assert "\x1b" not in nested.agent.session.agent_name and "\n" not in nested.agent.session.agent_name
    assert len(nested.agent.session.agent_name) <= 40


async def test_stopping_before_the_child_starts_reports_interruption(group):
    entry = await group.spawn(group.root.session, "child", "task")
    task = entry.task
    group.stop(entry.agent.session.uid)
    await asyncio.gather(task, return_exceptions=True)
    assert entry.status == "interrupted"
    assert entry.task is None
    assert entry.agent.session.pending_user_inputs[0].text == "task"


async def test_root_lease_cannot_be_released_before_child_shutdown(group):
    entry = await group.spawn(group.root.session, "child", "task")
    with pytest.raises(WizoltError, match="subagents are closed"):
        group.root.session.close()
    assert entry.agent.session.assert_ownership() is not None
    group.stop(entry.agent.session.uid)
    await group.close()
    assert entry.status == "interrupted"


async def test_shutdown_waits_for_accepted_spawn_before_stopping_children(group, monkeypatch):
    saving, release = asyncio.Event(), asyncio.Event()
    original = Session.save_snapshot

    async def save(session):
        if session.agent_parent and not saving.is_set():
            saving.set()
            await release.wait()
        return await original(session)

    monkeypatch.setattr(Session, "save_snapshot", save)
    spawning = asyncio.create_task(group.spawn(group.root.session, "child", "task"))
    await asyncio.wait_for(saving.wait(), 3)
    closing = asyncio.create_task(group.close())
    await asyncio.sleep(0)
    assert not closing.done()
    release.set()
    entry, _ = await asyncio.wait_for(asyncio.gather(spawning, closing), 3)
    assert group.closed and group.quiescent
    assert entry.task is None
    with pytest.raises(ToolError, match="closed"):
        await group.send(entry.agent.session.uid, "late input")


async def test_failed_shutdown_save_still_closes_clients_and_is_idempotent(group, monkeypatch):
    async def request(client, messages, tools=None):
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    entry = await group.spawn(group.root.session, "child", "task")
    await finished(group, entry)
    closed = []

    async def close(client):
        closed.append(client.session.uid)

    async def fail_save():
        raise OSError("disk full")

    monkeypatch.setattr(ModelClient, "close", close)
    monkeypatch.setattr(entry.agent.session, "save_snapshot", fail_save)
    with pytest.raises(OSError, match="disk full"):
        await close_agent_resources(group.root)
    assert set(closed) == {group.root.session.uid, entry.agent.session.uid}
    assert group.closed and group.quiescent
    await group.close()  # completed shutdown never attempts to save released child sessions again.


@pytest.mark.parametrize("name,message", [(None, "task"), ("child", None), ([], "task"), ("child", {})])
async def test_invalid_spawn_fields_are_tool_errors_without_partial_children(group, name, message):
    with pytest.raises(ToolError, match="name and message"):
        await group.spawn(group.root.session, name, message)
    assert len(group.entries) == 1


async def test_tool_is_available_by_default_and_returns_agent_state(group, monkeypatch):
    names = [schema["function"]["name"] for schema in Tool.resolved_schemas(group.root.session)]
    assert "Subagent" in names
    assert "Delegate" not in names
    description = next(schema["function"]["description"] for schema in Tool.resolved_schemas(group.root.session) if schema["function"]["name"] == "Subagent")
    assert "SAME working directory and filesystem" in description
    assert "immediately visible" in description
    assert "Do not overwrite or revert" in description
    payload = json.loads(await SubagentTool(group.root.session, [{"action": "list"}]).call())
    assert payload[0]["name"] == "main"
    assert payload[0]["agent_id"] == group.root.session.uid


def test_spawn_approval_shows_settings_and_config_action_without_repeating_task(tmp_path):
    root = session_with_provider(tmp_path)
    invocation = call("Subagent", [{"action": "spawn", "name": "child", "message": "TASK-ONCE"}])
    tool = SubagentTool(root, invocation.args)
    block = toolblocks.approval_display(root, invocation, tool, "confirm")
    fields = {row.label.strip(): row.text for row, _ in block.walk()}
    assert fields["provider"] == "default"
    assert fields["model"] == "gpt-4"
    assert fields["effort"] == "medium"
    assert fields["files"] == "shared with all agents"
    assert str(block).count("TASK-ONCE") == 1
    assert toolblocks.approval_actions(tool) == [("Approve", ""), ("View agent task", "v"), ("Config", "c"), ("Refuse", "n")]


async def test_forked_skill_uses_a_child_without_forking_again(group, isolate_home, monkeypatch):
    folder = isolate_home / ".claude" / "skills" / "inspect"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: inspect\ndescription: inspect\ncontext: fork\n---\nCheck the parser carefully.\n")
    root = group.root.session
    root.skills.reload()
    root.config.subagent = SubagentDefaults(model="fork-default")
    root.settings.yolo = True
    requests = []

    async def request(client, messages, tools=None):
        requests.append(deepcopy(messages))
        if len(requests) == 1:
            return {}, [call("Skill", ["inspect"])], ""
        return {"role": "assistant", "content": "parser checked"}, [], "parser checked"

    monkeypatch.setattr(ModelClient, "request", request)
    skill = SkillTool(root, ["inspect"])
    assert skill.always_confirms()
    draft = skill.approval_config()
    assert draft.config.provider.model == "fork-default"
    draft.config.provider.model = "o3"
    assert dict(skill.approval_view().rows)["model"] == "o3"
    assert await skill.call() == "parser checked"
    assert len(group.entries) == 2
    entry = next(entry for entry in group.entries.values() if entry.agent is not group.root)
    assert entry.agent.session.config.provider.model == "o3"
    assert root.config.provider.model == "gpt-4"
    assert list(entry.agent.session.active_skills) == ["inspect"]
    assert not root.active_skills
    assert "Check the parser carefully" in str(requests[1])
    assert not SkillTool(entry.agent.session, ["inspect"]).fork_order
    assert entry.agent.session.agent_name == dict(skill.approval_view().rows)["agent"]
    repeats = [SkillTool(root, ["inspect"]), SkillTool(root, ["inspect"])]
    names = [dict(repeat.approval_view().rows)["agent"] for repeat in repeats]
    assert len(set(names)) == 2 and all(name.startswith("skill-inspect-") for name in names)
    assert await asyncio.gather(*(repeat.call() for repeat in repeats)) == ["parser checked", "parser checked"]
    assert {entry.agent.session.agent_name for entry in group.entries.values() if entry.parent} == {skill.fork_name, *names}


@pytest.mark.parametrize("limit,error", [(0, "Subagents are off"), (1, "Subagent limit reached")])
async def test_forked_skills_respect_running_limit_without_falling_back_inline(group, isolate_home, monkeypatch, limit, error):
    folder = isolate_home / ".claude" / "skills" / "inspect"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: inspect\ndescription: inspect\ncontext: fork\n---\nInspect in isolation.\n")
    root = group.root.session
    root.skills.reload()
    root.settings.max_subagents = limit
    release = asyncio.Event()
    release.set()

    async def request(client, messages, tools=None):
        await release.wait()
        return {"role": "assistant", "content": "done"}, [], "done"

    monkeypatch.setattr(ModelClient, "request", request)
    busy = None
    if limit:
        # A finished fork frees its slot; one still running holds it.
        assert await SkillTool(root, ["inspect"]).call() == "done"
        release.clear()
        busy = await group.spawn(root, "busy", "task")
    # Model invocation preserves the fork boundary: it never falls back to running inline.
    with pytest.raises(ToolError, match=error):
        await SkillTool(root, ["inspect"]).call()
    assert len(group.entries) == 2 * limit + 1
    assert not root.active_skills and root.messages == []
    release.set()
    if busy is not None:
        await finished(group, busy)


@pytest.mark.parametrize("stop", [False, True])
async def test_forked_skill_reports_failure_or_interruption(group, isolate_home, monkeypatch, stop):
    folder = isolate_home / ".claude" / "skills" / "inspect"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: inspect\ndescription: inspect\ncontext: fork\n---\nInspect.\n")
    group.root.session.skills.reload()
    entered = asyncio.Event()

    async def request(client, messages, tools=None):
        entered.set()
        if stop:
            await asyncio.Future()
        raise ModelError("skill request failed")

    monkeypatch.setattr(ModelClient, "request", request)
    task = asyncio.create_task(SkillTool(group.root.session, ["inspect"]).call())
    await asyncio.wait_for(entered.wait(), 3)
    if stop:
        entry = next(entry for entry in group.entries.values() if entry.parent)
        group.stop(entry.agent.session.uid)
    with pytest.raises(ToolError, match="interrupted" if stop else "skill request failed"):
        await asyncio.wait_for(task, 3)

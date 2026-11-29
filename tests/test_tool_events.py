"""The structured tool-event contract at the runner boundary: every dispatched call reports
pending exactly once and one terminal phase, including the refusal and skip rejection paths.
"""

from agent_harness import session

from wizolt.agent.engine import Agent
from wizolt.base import ToolCall


def _agent(tmp_path):
    agent = Agent(session(tmp_path), output_fn=lambda *_: None)
    events = []
    agent.hooks.on_tool_event = events.append
    return agent, events


def _phases(events):
    by = {}
    for event in events:
        by.setdefault(event.call_id, []).append(event.phase)
    return by


async def test_read_reports_pending_progress_completed(tmp_path):
    (tmp_path / "f.txt").write_text("hello")
    agent, events = _agent(tmp_path)
    call = ToolCall("r1", "Read", [{"path": "f.txt", "ranges": [[1, 0]]}], payload={"path": "f.txt"})
    await agent.tools.run([call])
    assert _phases(events) == {"r1": ["pending", "in_progress", "completed"]}
    assert events[-1].output  # the settled event carries the model's bounded result


async def test_unknown_tool_reports_pending_then_failed(tmp_path):
    agent, events = _agent(tmp_path)
    await agent.tools.run([ToolCall("u1", "NoSuchTool", {})])
    assert _phases(events) == {"u1": ["pending", "failed"]}


async def test_refusal_reports_refused_and_skips_the_rest(tmp_path):
    agent, events = _agent(tmp_path)

    async def deny(call, tool, remember):
        return False, ""

    agent.hooks.permission_request = deny
    bash = ToolCall("b1", "Bash", ["touch marker"], payload={"command": "touch marker"})
    read = ToolCall("r1", "Read", [{"path": "x", "ranges": [[1, 0]]}], payload={"path": "x"})
    await agent.tools.run([bash, read])
    assert _phases(events) == {"b1": ["pending", "refused"], "r1": ["pending", "failed"]}


async def test_no_hook_means_no_events(tmp_path):
    agent, events = _agent(tmp_path)
    agent.hooks.on_tool_event = None
    (tmp_path / "f.txt").write_text("hello")
    call = ToolCall("r1", "Read", [{"path": "f.txt", "ranges": [[1, 0]]}], payload={"path": "f.txt"})
    await agent.tools.run([call])
    assert events == []

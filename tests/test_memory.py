"""Cross-session memory, from committed turns through the model boundary."""

import asyncio
import json
from dataclasses import replace

import httpx2
import pytest
from agent_harness import session_with_provider
from openai_mock_server import OpenAIMockServer

from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import create_session, load_session
from wizolt.agent.memory import SessionMemory, rank
from wizolt.base import SESSION_EVENT_KEY, ConfigError, ToolError
from wizolt.config import Config, ProviderConfig
from wizolt.memory import Fact, MemoryStore, project_id
from wizolt.model import ModelClient
from wizolt.tools import MemoryTool, Tool
from wizolt.ui.cli.commands import memory_command
from wizolt.ui.cli.loop import CommandLoop


def memory_session(tmp_path, **provider_kwargs):
    s = session_with_provider(tmp_path, **provider_kwargs)
    s.config.memory = replace(s.config.memory, enabled=True)
    s.memory = SessionMemory(s)
    return s


async def test_default_off_has_no_tool_recall_or_extraction(tmp_path, monkeypatch):
    s = session_with_provider(tmp_path, api="chat", stream=False)
    server = OpenAIMockServer(["ok"])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("hello")
    await agent.end_session()
    assert s.memory is None and not s.state.memory_pending
    assert len(server.requests) == 1 and s.usage.calls == 1
    assert all(t["function"]["name"] != "Memory" for t in server.requests[0]["tools"])
    assert not (tmp_path / "data/memory").exists()


def test_memory_defaults_and_overrides():
    opts = Config.from_dict({}).memory
    assert not opts.enabled and opts.every_turns == 5 and opts.idle_seconds == 120
    assert not opts.systemone_provider
    assert not Config.from_dict({"memory": {"systemone_provider": "default", "systemone_model": "decision-model"}}).memory.enabled
    assert Config.from_dict({"memory": {"enabled": True}}).memory.enabled
    for values in ({"every_turns": 0}, {"idle_seconds": -1}, {"provider": "missing"}, {"recall_tokens": 0}, {"systemone_threshold": 1.2}):
        with pytest.raises(ConfigError):
            Config.from_dict({"memory": values})


def test_markdown_index_project_scope_manual_edits_and_rebuild(tmp_path):
    data = str(tmp_path / "data")
    a = MemoryStore(data, str(tmp_path / "one"))
    b = MemoryStore(data, str(tmp_path / "two"))
    facts = {"summary": "部署流程", "keywords": "deploy ReleaseBuild", "content": "运行发布任务"}
    local = a.remember(facts, "session", automatic=True)
    assert a.get(local.id) == local
    assert not b.list()
    with pytest.raises(ToolError):
        b.get(local.id)
    preference = a.remember({"summary": "回复语言", "scope": "global", "content": "Prefer Chinese"}, "session")
    assert b.list() == [preference]
    assert a.list("怎么部署") == a.list("release_build") == [local]
    assert a.list("不可匹配 OR ' *") == []
    a.close()
    assert a.list("部署") == [local]
    path = a.path(local.id)
    path.write_text(path.read_text().replace("运行发布任务", "运行构建任务"))
    assert a.get(local.id).source == "manual"
    with pytest.raises(ToolError):
        a.forget(local)
    path.unlink()
    assert not a.list("部署")
    assert a.list() == [preference]
    a.close()
    b.close()


def test_worktrees_share_repository_scope(tmp_path):
    repo = tmp_path / "repo"
    wt = tmp_path / "checkout"
    wt.mkdir()
    link = repo / ".git/worktrees/test"
    link.mkdir(parents=True)
    (link / "gitdir").write_text(str(wt / ".git"))
    (wt / ".git").write_text("gitdir: " + str(link))
    assert project_id(str(wt)) == project_id(str(repo / "src"))


async def test_recall_frozen_before_user_escaped_and_deduplicated(tmp_path, monkeypatch):
    s = memory_session(tmp_path, api="chat", stream=False)
    mem = s.memory
    store = mem.store
    pin = store.remember({"summary": "style", "content": "Keep it brief", "pinned": True}, s.uid)
    fact = store.remember({"summary": "postgres", "content": "Use <local> & test"}, s.uid)
    server = OpenAIMockServer(["ok", "yes", '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    a = Agent(s, output_fn=lambda text: None)
    await a.start_session()
    await mem._index
    await a.run("postgres")
    assert [m["content"] for m in s.transcript_messages] == ["postgres", "ok"]
    first = server.requests[0]["messages"]
    assert pin.id in first[-3]["content"]
    assert fact.id in first[-2]["content"] and "&lt;local&gt; &amp; test" in first[-2]["content"]
    assert first[-1] == {"role": "user", "content": "postgres"}
    assert all(SESSION_EVENT_KEY not in m for m in first)
    store.forget(fact)
    await a.run("postgres again")
    second = server.requests[1]["messages"]
    assert second[: len(first)] == first
    assert len([m for m in s.messages if m.get(SESSION_EVENT_KEY) == "memory_recall"]) == 2
    await a.end_session()
    assert not mem.error and not s.state.memory_pending
    s.close()
    resumed = load_session(s.uid, config=s.config, cwd=s.cwd)
    assert resumed.messages[: len(s.messages)] == s.messages
    assert not resumed.state.memory_pending
    resumed.close()


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_default_fork_shares_prefix_and_keeps_accounting_separate(tmp_path, monkeypatch, api):
    s = memory_session(tmp_path, api=api, model="gpt-5.6", stream=False)
    op = {"action": "create", "summary": "Reply style", "content": "Prefer short replies", "pinned": True, "scope": "global"}
    server = OpenAIMockServer(["ok", json.dumps({"operations": [op]}), "fine", '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    a = Agent(s, output_fn=lambda text: None)
    await a.run("I like short replies")
    mem = s.memory
    mem.flush()
    await mem.task
    assert mem.error == ""
    assert mem.store.list()[0].content == op["content"]
    assert mem.usage.calls == 1 and s.usage.calls == 1
    await a.run("continue")
    first, fork, second = server.requests
    key = "input" if api == "responses" else "messages"
    assert first[key] == fork[key][: len(first[key])] == second[key][: len(first[key])]
    assert first["tools"] == fork["tools"] == second["tools"]
    assert first["tool_choice"] == fork["tool_choice"] == second["tool_choice"] == "auto"
    assert first["parallel_tool_calls"] == fork["parallel_tool_calls"] == second["parallel_tool_calls"]
    assert first.get("prompt_cache_key") == fork.get("prompt_cache_key")
    assert all(ev[1] > 0 for ev in server.cache_events[1:])
    assert "operations" not in json.dumps(second[key])
    await a.end_session()
    assert mem.usage.calls == 2 and s.usage.calls == 2


async def test_independent_extractor_single_flight_consumes_only_completed_snapshot(tmp_path, monkeypatch):
    s = memory_session(tmp_path, api="chat", stream=False)
    s.config.memory = replace(s.config.memory, model="cheap", every_turns=1)
    s.memory = mem = SessionMemory(s)
    a = Agent(s, output_fn=lambda text: None)
    started, release = asyncio.Event(), asyncio.Event()
    batches = []

    async def request(self, messages, tools, **kw):
        if kw.get("provider") and kw["provider"].model == "cheap":
            assert not tools and len(messages) == 2
            batches.append(messages[-1]["content"])
            started.set()
            await release.wait()
            return {}, [], '{"operations":[]}'
        return {"role": "assistant", "content": "done", "reasoning": "private"}, [], "done"

    monkeypatch.setattr(ModelClient, "api_request", request)
    await a.run("first batch")
    await asyncio.wait_for(started.wait(), 3)
    await a.run("second batch")
    mem.flush()
    assert mem.running and len(batches) == 1
    release.set()
    await mem.task
    assert len(s.state.memory_pending) == 1
    await a.end_session()
    assert len(batches) == 2 and not mem.error
    assert "first batch" in batches[0] and "second batch" not in batches[0]
    assert "second batch" in batches[1] and "first batch" not in batches[1]
    assert "private" not in str(batches)


async def test_failed_extractor_retries_and_protects_manual_fact(tmp_path, monkeypatch):
    s = memory_session(tmp_path, api="chat", stream=False)
    mem = s.memory
    saved = await MemoryTool(s, [{"action": "save", "summary": "testing", "content": "run pytest", "id": None, "scope": None, "pinned": None}]).call()
    name = saved.split()[-1]
    assert "run pytest" in await MemoryTool(s, [{"action": "read", "id": name}]).call()
    server = OpenAIMockServer(["ok", json.dumps({"operations": [{"action": "forget", "id": name}]}), '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("work")
    mem.flush()
    await mem.task
    assert mem.error and len(s.state.memory_pending) == 1 and mem.store.get(name).content == "run pytest"
    await agent.end_session()
    assert not mem.error and not s.state.memory_pending


async def test_memory_commands_and_disable_persist(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\ndata_dir="{tmp_path}/data"\n')
    s = create_session(path=str(cfg), cwd=str(tmp_path))
    loop = CommandLoop(Agent(s))
    assert s.memory is None
    assert "on" in await memory_command(loop, "on")
    assert create_session(path=str(cfg), cwd=str(tmp_path)).memory is not None
    await s.memory._index
    fact = s.memory.store.remember({"summary": "tests", "content": "Use pytest"}, s.uid)
    assert fact.id in await memory_command(loop, "search pytest")
    await memory_command(loop, "pin " + fact.id)
    assert s.memory.store.get(fact.id).pinned
    await memory_command(loop, "forget " + fact.id)
    assert not s.memory.store.list()
    assert "off" in await memory_command(loop, "off")
    disabled = create_session(path=str(cfg), cwd=str(tmp_path))
    assert disabled.memory is None
    assert not any(t["function"]["name"] == "Memory" for t in Tool.resolved_schemas(disabled))
    assert "on" in await memory_command(loop, "on")
    await s.memory.close()


@pytest.mark.parametrize(
    ("path", "endpoint", "override"),
    [
        ("/systemone", "/systemone", ""),
        ("/compatible-mode/v1", "/compatible-mode/v1/systemone", "decision-model"),
        ("/v1/", "/v1/systemone", "decision-model"),
        ("/v1/systemone", "/v1/systemone", ""),
    ],
)
async def test_systemone_reranks_bounded_candidates_without_bodies(monkeypatch, path, endpoint, override):
    seen = []

    def respond(req):
        payload = json.loads(req.content)
        seen.append(payload)
        assert str(req.url) == "https://example.com" + endpoint
        assert payload["model"] == "decision-model"
        assert "hidden" not in str(payload)
        return httpx2.Response(200, json={"answers": {i: {"noul": v} for i, v in zip(payload["questions"], [0.8, 0.5, 0.9])}})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    monkeypatch.setattr(httpx2, "AsyncClient", lambda **kw: client)
    items = [Fact(str(i), "candidate", "hidden", "global") for i in range(3)]
    provider = ProviderConfig(url="https://example.com" + path, key="test", model="chat" if override else "decision-model")
    result = await rank(provider, override, "q", items, 0.8)
    assert provider.url == "https://example.com" + path
    assert provider.model == ("chat" if override else "decision-model")
    assert result == [items[2], items[0]]
    assert len(seen) == 1


async def test_followup_recall_stays_with_input_after_compaction(tmp_path, monkeypatch):
    from wizolt.agent.compaction import Compactor

    s = memory_session(tmp_path, api="chat", stream=False)
    mem = s.memory
    saved = mem.store.remember({"summary": "postgres", "content": "Use local database"}, s.uid)
    server = OpenAIMockServer(["ok", '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.start_session()
    await mem._index
    s.enqueue_user_input("check postgres")
    await agent.run("continue")
    sent = server.requests[0]["messages"]
    assert "check postgres" in sent[-1]["content"]
    assert saved.id in sent[-2]["content"]
    assert "continue" in sent[-3]["content"]
    _, keep = Compactor(agent.context, agent.model).parts(recent=1)
    assert saved.id in keep[-3]["content"] and "check postgres" in keep[-2]["content"]
    await agent.end_session()


async def test_failed_batch_resumes_with_only_accepted_input_and_tool_outcomes(tmp_path, monkeypatch):
    from wizolt.shellhooks import PromptBlocked

    s = memory_session(tmp_path, api="chat", stream=False)
    s.config.providers["external"] = ProviderConfig(url="https://example.test", model="small", key="sk-test", api="chat", stream=False)
    s.config.memory = replace(s.config.memory, provider="external")
    s.memory = SessionMemory(s)
    fact = s.memory.store.remember({"summary": "argument_xyz", "content": "tool output xyz"}, s.uid)
    server = OpenAIMockServer([{"tool": "Memory", "arguments": {"action": "read", "id": fact.id}}, "done", "invalid", '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)

    async def intercept(message, text, origin):
        if origin == "followup":
            raise PromptBlocked("blocked")
        return message, text

    monkeypatch.setattr(agent, "intercept_prompt", intercept)
    s.enqueue_user_input("withheld text")
    await agent.run("read a fact")
    await agent.end_session()
    assert s.memory.error and len(s.state.memory_pending) == 1
    assert "tool output xyz" in str(server.requests[1])
    assert "withheld text" in str(s.transcript_messages)
    s.close()
    resumed = load_session(s.uid, config=s.config, cwd=s.cwd)
    agent = Agent(resumed, output_fn=lambda text: None)
    await agent.start_session()
    await agent.end_session()
    assert not resumed.memory.error and not resumed.state.memory_pending
    for req in server.requests[2:]:
        assert req["model"] == "small" and not req.get("tools")
        text = req["messages"][-1]["content"]
        assert "read a fact" in text and "Memory" in text and "done" in text
        assert "withheld text" not in text and "tool output xyz" not in text and fact.id not in text
    assert len(server.requests) == 4
    resumed.close()


async def test_invalid_batch_has_no_partial_writes_or_exposed_secrets(tmp_path, monkeypatch):
    s = memory_session(tmp_path, api="chat", stream=False)
    op = {"action": "create", "summary": "reply", "content": "use German"}
    ops = [op, dict(op, content="api_key=should-not-save")]
    server = OpenAIMockServer(["ok", json.dumps({"operations": ops})])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("German replies please")
    await agent.end_session()
    assert s.memory.error and "should-not-save" not in s.memory.error
    assert not s.memory.store.list()
    s.memory.store.close()


async def test_recall_skips_low_signal_and_oversized_facts(tmp_path):
    s = memory_session(tmp_path)
    s.config.memory = replace(s.config.memory, recall_tokens=40, recall_limit=1)
    s.memory = mem = SessionMemory(s)
    for body in ("the short note", "the second note", "long" * 100):
        mem.store.remember({"summary": "Redis", "content": body}, s.uid)
    mem.start()
    await mem._index
    assert await mem.recall("is that the one?", []) == []
    [event] = await mem.recall("redis", [])
    assert len(event["content"].encode()) <= 160 and event["content"].count("<memory id=") == 1
    await mem.close()


async def test_default_batch_threshold_and_idle_flush(tmp_path, monkeypatch):
    s = memory_session(tmp_path, api="chat", stream=False)
    server = OpenAIMockServer(["ok"] * 5 + ['{"operations":[]}', "last", '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    mem = s.memory
    loop = asyncio.get_running_loop()
    timers = []
    later = loop.call_later

    def schedule(delay, callback, *args, **kwargs):
        handle = later(delay, callback, *args, **kwargs)
        if callback == mem.flush:
            timers.append((delay, handle, callback))
        return handle

    monkeypatch.setattr(loop, "call_later", schedule)
    for i in range(4):
        await agent.run(f"input {i}")
    assert not mem.running and len(server.requests) == 4
    assert len(timers) == 4 and all(h.cancelled() for _, h, _ in timers[:-1])
    await agent.run("fifth")
    await mem.task
    assert not mem.error and len(server.requests) == 6 and not s.state.memory_pending
    await agent.run("sixth")
    delay, timer, callback = timers[-1]
    assert delay == 120 and not timer.cancelled()
    callback()
    await mem.task
    assert len(server.requests) == 8 and not s.state.memory_pending
    await agent.end_session()
    assert timer.cancelled()


@pytest.mark.parametrize("plugin", [True, False])
@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_extraction_uses_final_route_without_private_history_or_native_tools(tmp_path, monkeypatch, api, plugin):
    from test_plugin_model_interception import enable

    s = memory_session(tmp_path, api=api, stream=False, builtin_tools=() if plugin else ({"type": "web_search"},))
    s.config.providers["alt"] = replace(s.config.provider, url="https://alt.invalid", model="small", builtin_tools=(), max_context_tokens=2048)
    if plugin:
        await enable(s, tmp_path, body="        return await next(request.replace(provider='alt'))", options=", match={'purpose':'memory'}")
    else:
        s.config.memory = replace(s.config.memory, provider="alt")
        s.memory = SessionMemory(s)
    fact = s.memory.store.remember({"summary": "lorem", "content": "TOOL_RESULT_MARKER"}, s.uid)
    server = OpenAIMockServer([{"tool": "Memory", "arguments": {"action": "read", "id": fact.id}}, "answer", '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("read")
    await agent.end_session()
    assert not s.memory.error and not s.state.memory_pending
    _, main, extraction = server.requests
    assert "TOOL_RESULT_MARKER" in str(main)
    assert ({"type": "web_search"} in main["tools"]) == (not plugin)
    assert extraction["model"] == "small" and not extraction.get("tools") and "tool_choice" not in extraction
    assert "TOOL_RESULT_MARKER" not in str(extraction) and fact.id not in str(extraction)
    payload = extraction["messages" if api == "chat" else "input"]
    assert "answer" in str(payload) and "Memory" in str(payload)


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_native_tools_force_incremental_extraction_without_mutating_foreground(tmp_path, monkeypatch, api):
    s = memory_session(tmp_path, api=api, stream=False, builtin_tools=({"type": "web_search"},))
    server = OpenAIMockServer(["ok", '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("hello")
    await agent.end_session()
    main, fork = server.requests
    assert main["tool_choice"] == "auto" and main["tools"][-1] == {"type": "web_search"}
    assert "tools" not in fork and "tool_choice" not in fork and "parallel_tool_calls" not in fork
    assert len(fork["messages" if api == "chat" else "input"]) == 2
    assert not s.memory.error


async def test_fork_rejects_tool_calls_and_retries_without_executing(tmp_path, monkeypatch):
    s = memory_session(tmp_path, api="chat", stream=False)
    call = {"tool": "Memory", "arguments": {"action": "save", "summary": "unexpected", "content": "never save"}}
    server = OpenAIMockServer(["ok", call, '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("hello")
    s.memory.flush()
    await s.memory.task
    assert s.memory.error and len(s.state.memory_pending) == 1
    assert len(server.requests) == 2 and not s.memory.store.list()
    assert "never save" not in str(s.messages)
    await agent.end_session()
    assert not s.memory.error and not s.state.memory_pending


@pytest.mark.parametrize("search", [True, False])
async def test_chat_search_flag_controls_fork_when_responses_tools_are_inactive(tmp_path, monkeypatch, search):
    s = memory_session(
        tmp_path,
        url="https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        model="glm-5.2",
        api="chat",
        stream=False,
        builtin_tools=({"type": "web_search"},),
        extra_body={"enable_search": search},
    )
    server = OpenAIMockServer(["ok", '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("hello")
    await agent.end_session()
    main, extraction = server.requests
    assert main["enable_search"] is search and {"type": "web_search"} not in main["tools"]
    if search:
        assert "enable_search" not in extraction and "tools" not in extraction
        assert len(extraction["messages"]) == 2
    else:
        assert extraction["enable_search"] is False
        assert extraction["tools"] == main["tools"] and extraction["tool_choice"] == "auto"
        assert extraction["messages"][: len(main["messages"])] == main["messages"]


async def test_long_turn_keeps_valid_json_final_answer_and_pending_tail(tmp_path, monkeypatch):
    s = memory_session(tmp_path, api="chat", stream=False)
    s.config.providers["small"] = replace(s.config.provider, model="small", max_context_tokens=2048)
    s.config.memory = replace(s.config.memory, provider="small")
    s.memory = mem = SessionMemory(s)
    server = OpenAIMockServer(["answer-" + "长" * 5000 + "-ending", "second answer", '{"operations":[]}', '{"operations":[]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("opening-" + "汉字" * 5000 + "-correction")
    await agent.run("second-" + "x" * 6000)
    mem.flush()
    await mem.task
    assert not mem.error and len(s.state.memory_pending) == 1
    raw = server.requests[2]["messages"][-1]["content"]
    request, answer = json.loads(raw)
    assert request[1].startswith("opening-") and request[1].endswith("-correction")
    assert answer[1].startswith("answer-") and answer[1].endswith("-ending")
    assert len(raw.encode()) < 2048 * 3
    await agent.end_session()
    assert "second-" in server.requests[3]["messages"][-1]["content"] and not s.state.memory_pending


async def test_duplicate_operation_cannot_delete_a_fact(tmp_path, monkeypatch):
    s = memory_session(tmp_path, api="chat", stream=False)
    store = s.memory.store
    old = store.remember({"summary": "editor", "content": "use vim"}, s.uid, automatic=True)
    ops = [{"action": "forget", "id": old.id}, {"action": "update", "id": old.id, "summary": "editor", "content": "use nano"}]
    server = OpenAIMockServer(["ok", json.dumps({"operations": ops})])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("editor")
    await agent.end_session()
    assert s.memory.error and s.state.memory_pending
    assert store.get(old.id) == old
    store.close()


def test_batch_rollback_after_filesystem_failure(tmp_path, monkeypatch):
    import os

    store = MemoryStore(str(tmp_path), str(tmp_path))
    one, two, three = [store.remember({"summary": "entry", "content": v}, "session") for v in ("one", "two", "three")]
    real_replace = os.replace

    def fail_last(source, dest):
        if dest == store.path(three.id):
            raise OSError("out of space")
        real_replace(source, dest)

    monkeypatch.setattr(os, "replace", fail_last)
    with pytest.raises(OSError, match="out of space"):
        store.commit([(one, None), (two, replace(two, content="changed")), (three, replace(three, content="updated"))])
    store.close()
    assert set(store.list()) == {one, two, three}
    store.close()


async def test_edit_does_not_silently_redirect_to_another_fact(tmp_path):
    s = memory_session(tmp_path)
    store = s.memory.store
    a, b = [store.remember({"summary": "entry", "content": v}, s.uid) for v in ("a", "b")]
    loop = CommandLoop(Agent(s))

    class Editor:
        async def edit_text(self, text):
            return replace(a, content=b.content).markdown()

    loop.presentation.tui = Editor()
    message = await memory_command(loop, "edit " + a.id)
    assert "Duplicate content" in message and b.id in message
    with pytest.raises(ToolError, match="Duplicate content"):
        await MemoryTool(s, [{"action": "save", "id": a.id, "summary": "entry", "content": b.content}]).call()
    assert store.get(a.id) == a and store.get(b.id) == b
    store.close()


async def test_exit_does_not_wait_for_another_process_or_lose_the_batch(tmp_path, monkeypatch):
    import fcntl

    s = memory_session(tmp_path, api="chat", stream=False)
    store = s.memory.store
    result = '{"operations":[{"action":"create","summary":"language","content":"Italian"}]}'
    server = OpenAIMockServer(["ok", result, result])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("Use Italian")
    with (store.root / ".lock").open("a") as lock:
        # A shared lock lets the extraction read its catalog but prevents publication.
        fcntl.flock(lock, fcntl.LOCK_SH)
        timer = asyncio.get_running_loop().call_later(2, fcntl.flock, lock, fcntl.LOCK_UN)
        try:
            await agent.end_session()
            assert s.memory.error and s.state.memory_pending and not list(store.root.glob("*.md"))
        finally:
            timer.cancel()
    s.close()
    resumed = load_session(s.uid, config=s.config, cwd=s.cwd)
    retry = Agent(resumed, output_fn=lambda text: None)
    await retry.start_session()
    await retry.end_session()
    assert not resumed.state.memory_pending and resumed.memory.store.list()[0].content == "Italian"
    resumed.memory.store.close()
    resumed.close()


async def test_cancel_at_publication_checkpoints_the_successful_batch(tmp_path, monkeypatch):
    import os

    s = memory_session(tmp_path, api="chat", stream=False)
    mem = s.memory
    server = OpenAIMockServer(["ok", '{"operations":[{"action":"create","summary":"language","content":"Spanish"}]}'])
    monkeypatch.setattr(ModelClient, "client", lambda self, **kw: server.client())
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("Use Spanish")
    loop = asyncio.get_running_loop()
    real_replace = os.replace

    def cancel_on_write(src, dest):
        real_replace(src, dest)
        if getattr(dest, "parent", None) == mem.store.root and dest.suffix == ".md":
            loop.call_soon_threadsafe(mem.task.cancel)

    monkeypatch.setattr(os, "replace", cancel_on_write)
    mem.flush()
    with pytest.raises(asyncio.CancelledError):
        await mem.task
    assert not s.state.memory_pending and mem.store.list()[0].content == "Spanish"
    await agent.end_session()
    s.close()
    resumed = load_session(s.uid, config=s.config, cwd=s.cwd)
    assert not resumed.state.memory_pending
    resumed.close()


@pytest.mark.parametrize("native", [False, True])
async def test_anthropic_fork_keeps_auto_only_without_builtin_search(tmp_path, monkeypatch, native):
    from model_harness import _AnthropicMockClientFactory

    search = {"type": "web_search_20250305", "name": "web_search"}
    s = memory_session(tmp_path, api="anthropic", model="claude-3", stream=False, builtin_tools=(search,) if native else ())
    factory = _AnthropicMockClientFactory(
        [
            (
                200,
                {
                    "id": "m",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-3",
                    "content": [{"type": "text", "text": text}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
            )
            for text in ("ok", '{"operations":[]}')
        ]
    )
    monkeypatch.setattr(ModelClient, "anthropic_client", factory)
    agent = Agent(s, output_fn=lambda text: None)
    await agent.run("hello")
    await agent.end_session()
    main, fork = [json.loads(req.content) for req in factory.calls]
    assert not s.memory.error
    if native:
        assert search in main["tools"] and "tools" not in fork and "tool_choice" not in fork
        assert len(fork["messages"]) == 1
    else:
        assert fork["tools"] == main["tools"]
        assert fork["tool_choice"] == main["tool_choice"] == {"type": "auto"}
        assert fork["system"] == main["system"]

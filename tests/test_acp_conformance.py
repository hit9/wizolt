"""ACP wire conformance: the real `wizolt acp` subprocess, checked against the official v1 schema.

Only non-model methods are driven, so no provider request is made. The schema is vendored from
agentclientprotocol/agent-client-protocol `schema/v1/schema.json` (commit 927e318, 2026-11-26);
`jsonschema` is already a runtime dependency, so this test adds none. It validates the wire shape a
real client parses -- field names and required keys -- which the in-process pipe test (both ends our
own code) cannot catch.
"""

import asyncio
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

_SCHEMA = json.loads((Path(__file__).parent / "fixtures" / "acp_schema_v1.json").read_text())
_PIPE = asyncio.subprocess.PIPE


def _validate(name: str, instance: object) -> None:
    sub = dict(_SCHEMA["$defs"][name])
    sub["$defs"] = _SCHEMA["$defs"]
    Draft202012Validator(sub).validate(instance)


async def test_non_model_surface_conforms_to_official_schema(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\ndata_dir = "{tmp_path / "data"}"\n')
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "wizolt",
        "acp",
        "--config",
        str(cfg),
        stdin=_PIPE,
        stdout=_PIPE,
        stderr=_PIPE,
        cwd=str(tmp_path),
    )
    assert proc.stdin is not None and proc.stdout is not None
    stdin, stdout = proc.stdin, proc.stdout
    errors: list[str] = []
    notifications: list[dict] = []

    def check(name: str, instance: object) -> None:
        try:
            _validate(name, instance)
        except Exception as error:  # noqa: BLE001 - collect every conformance failure, not just the first.
            errors.append(f"{name}: {str(error).splitlines()[0]}")

    async def call(rid: int, method: str, params: dict, name: str) -> dict:
        stdin.write((json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n").encode())
        await stdin.drain()
        while True:
            line = await asyncio.wait_for(stdout.readline(), 15)
            assert line, f"EOF waiting for {method}"
            frame = json.loads(line)
            if frame.get("id") == rid and ("result" in frame or "error" in frame):
                assert "error" not in frame, f"{method}: {frame.get('error')}"
                check(name, frame["result"])
                return frame["result"]
            if "method" in frame and "id" not in frame:
                notifications.append(frame)
                if frame["method"] == "session/update":
                    check("SessionNotification", frame["params"])

    try:
        init = await call(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {"elicitation": {}}}, "InitializeResponse")
        assert init["agentCapabilities"]["promptCapabilities"]["image"] is True
        stdin.write((json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode())
        await stdin.drain()
        new = await call(2, "session/new", {"cwd": str(tmp_path), "mcpServers": []}, "NewSessionResponse")
        sid = new["sessionId"]
        await call(3, "session/list", {"cwd": str(tmp_path)}, "ListSessionsResponse")
        await call(4, "session/set_mode", {"sessionId": sid, "modeId": "yolo"}, "SetSessionModeResponse")
        await call(5, "session/set_config_option", {"sessionId": sid, "configId": "model", "value": "conformance-model"}, "SetSessionConfigOptionResponse")
        await call(6, "session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/model another"}]}, "PromptResponse")
        await call(7, "session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/compact"}]}, "PromptResponse")
        await call(8, "session/close", {"sessionId": sid}, "CloseSessionResponse")
    finally:
        stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 10)
        except TimeoutError:
            proc.kill()

    assert not errors, errors
    kinds = {n["params"]["update"].get("sessionUpdate") for n in notifications if n["method"] == "session/update"}
    assert {"available_commands_update", "current_mode_update", "config_option_update", "agent_message_chunk"} <= kinds

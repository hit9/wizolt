"""wizolt tools: the built-in tool set exposed to the model."""

from __future__ import annotations

from wizolt.base import ToolArgs, drop_nulls
from wizolt.tools.ask import AskSpec, AskTool
from wizolt.tools.base import Tool
from wizolt.tools.files import Edit, EditApplyResult, EditTool, ReadTool, ViewImageTool
from wizolt.tools.mcp import MCPTool
from wizolt.tools.memory import ContextTool, MemoryTool, NextHintsTool, NoteTool
from wizolt.tools.plugin import PluginTool
from wizolt.tools.shell import BashTool, JobTool
from wizolt.tools.skill import SkillTool
from wizolt.tools.subagent import SubagentTool
from wizolt.tools.toolscript import ToolScript

TOOLS: tuple[type[Tool], ...] = (
    MCPTool,
    ToolScript,
    SkillTool,
    ReadTool,
    ViewImageTool,
    EditTool,
    BashTool,
    JobTool,
    NoteTool,
    MemoryTool,
    ContextTool,
    NextHintsTool,
    AskTool,
    SubagentTool,
    PluginTool,
)
TOOL_REGISTRY: dict[str, type[Tool]] = {tool.NAME: tool for tool in TOOLS}


def tool_payload(name: str, payload: object) -> ToolArgs:
    """Shape a raw provider argument payload into the tool's canonical positional args."""
    if isinstance(payload, dict) and (tool := TOOL_REGISTRY.get(name)):
        cleaned = drop_nulls(payload)
        assert isinstance(cleaned, dict)
        return tool.payload_args(cleaned)
    return [payload]


__all__ = [
    "TOOLS",
    "TOOL_REGISTRY",
    "AskSpec",
    "AskTool",
    "BashTool",
    "ContextTool",
    "Edit",
    "EditApplyResult",
    "EditTool",
    "JobTool",
    "MCPTool",
    "MemoryTool",
    "NextHintsTool",
    "NoteTool",
    "ReadTool",
    "SkillTool",
    "SubagentTool",
    "Tool",
    "ToolScript",
    "ViewImageTool",
    "tool_payload",
]

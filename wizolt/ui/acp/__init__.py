"""The `wizolt acp` frontend: an Agent Client Protocol agent over stdio.

A dedicated mode, dispatched before the interactive CLI loads, so an editor driving wizolt over
ACP never imports the terminal stack. stdout carries only JSON-RPC frames; diagnostics go to
stderr. See design/ACP.md for the boundary and the phased capability plan.
"""

from __future__ import annotations

import argparse
import asyncio
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wizolt acp", description="Run wizolt as an Agent Client Protocol agent over stdio")
    parser.add_argument("--config", default=None, help="Path to config TOML")
    parser.add_argument("--yolo", action="store_true", help="Skip confirmations for mutating tools")
    args = parser.parse_args(argv)

    from wizolt.__main__ import configure_logging
    from wizolt.base import ConfigError, WizoltError

    configure_logging()
    try:
        return asyncio.run(_run(args.config, args.yolo))
    except (ConfigError, WizoltError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


async def _run(config_path: str | None, yolo: bool) -> int:
    from wizolt.ui.acp.server import AcpServer

    await AcpServer(config_path=config_path, yolo=yolo).serve()
    return 0

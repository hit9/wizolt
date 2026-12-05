"""Headless commands for running tasks and listing sessions, providers, models and wires.

Dispatched before the interactive CLI loads, so a bot driving wizolt over pipes never imports
the terminal stack. In `--json` mode stdout carries only JSONL events; diagnostics go to stderr.
See design/HEADLESS.md for the wire contract.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

RUN_INPUT_HELP = """Reply or add instructions while wizolt run --json is running
  Paste one complete JSON object into the running terminal and press Enter.
  Scripts write each object plus a newline to stdin and flush.

  For a question with kind "permission", review the tool arguments. Copy its
  question_id in place of QUESTION_ID and set decision to "allow" or "reject".
  {"cmd":"permission","id":"i1","question_id":"QUESTION_ID","decision":"allow"}

  For kind "ask", answer every item using its id (such as q0). Copy the exact
  choice text, or enter free text for an item with no choices.
  {"cmd":"answer","id":"i2","question_id":"QUESTION_ID","answers":{"q0":"yes"}}

  To add an instruction mid-turn, copy turn_id from the turn_started event.
  {"cmd":"steer","id":"i3","turn_id":"TURN_ID","text":"Explain before editing."}

  To cancel that turn, send the following line.
  {"cmd":"cancel","id":"i4","turn_id":"TURN_ID"}

  Choose a fresh id for each new input. Delivery is confirmed by input_accepted
  with that id. On input_rejected, read reason. To retry an unconfirmed input
  in the same process, resend the same object with the same id.
  If one question is pending, malformed input prints a reply template on stderr.

  Read turn_completed for result and stop_reason. A step_limit exits with code 1
  and you can continue with --resume SESSION_ID. Both turn_completed and
  turn_failed include model, wire, usage for this run, and session_usage."""


def _nonempty(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("expected a non-empty value")
    return value.strip()


def main(argv: list[str] | None = None) -> int:
    from wizolt.config import PROVIDER_API_CHOICES

    arguments = list(sys.argv[1:] if argv is None else argv)
    command, rest = arguments[0], arguments[1:]
    parser = argparse.ArgumentParser(
        prog=f"wizolt {command}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=RUN_INPUT_HELP if command == "run" else None,
    )
    parser.add_argument("--json", action="store_true", help="Emit one JSON event per line" if command == "run" else "Print one JSON object on stdout")
    if command == "wires":
        args = parser.parse_args(rest)
        return _print_names(command, PROVIDER_API_CHOICES, args.json)
    parser.add_argument("--config", default=None, help="Path to config TOML")
    if command in {"providers", "models"}:
        if command == "models":
            parser.add_argument("--provider", type=_nonempty, help="List models for this provider (defaults to the active one)")
        args = parser.parse_args(rest)
        return _provider_names(command, args.config, getattr(args, "provider", None), args.json)
    if command == "sessions":
        parser.add_argument("--all", action="store_true", help="List sessions across all projects")
        args = parser.parse_args(rest)
        return _sessions(args.config, args.json, args.all)
    parser.add_argument("--yolo", action="store_true", help="Skip routine tool confirmations")
    resume = parser.add_mutually_exclusive_group()
    resume.add_argument("--resume", type=_nonempty, metavar="SESSION_ID", help="Continue a stored session by id")
    resume.add_argument("-c", "--last", action="store_true", help="Continue the latest session in the current project")
    parser.add_argument("--provider", type=_nonempty, help="Use this configured provider for this run")
    parser.add_argument("--model", type=_nonempty, help="Use this model for this run")
    parser.add_argument("--wire", choices=PROVIDER_API_CHOICES, help="Use this request protocol for this run")
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("prompt", nargs="?", help="Task text")
    task.add_argument("--prompt-file", type=Path, metavar="PATH", help="Read the task from a UTF-8 file")
    args = parser.parse_args(rest)
    try:
        prompt = args.prompt_file.read_text(encoding="utf-8") if args.prompt_file is not None else args.prompt
    except (OSError, UnicodeError) as error:
        parser.error(f"cannot read prompt file {args.prompt_file}: {error}")
    if not prompt.strip():
        print("Error: a prompt is required", file=sys.stderr)
        return 2
    from wizolt.__main__ import configure_logging
    from wizolt.base import WizoltError

    configure_logging()
    from wizolt.ui.headless.driver import HeadlessRun

    run = HeadlessRun(
        prompt,
        config_path=args.config,
        yolo=args.yolo,
        resume=args.resume,
        last=args.last,
        provider=args.provider,
        model=args.model,
        wire=args.wire,
        json_mode=args.json,
    )

    async def drive() -> int:
        loop = asyncio.get_running_loop()
        with contextlib.ExitStack() as handlers:
            for sig in (signal.SIGTERM, signal.SIGINT):
                with contextlib.suppress(ValueError):  # signals belong to the main thread
                    previous = signal.signal(sig, lambda *_: loop.call_soon_threadsafe(run.cancel))
                    handlers.callback(signal.signal, sig, previous)
            return await run.run()

    try:
        return asyncio.run(drive())
    except (WizoltError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


def _print_names(resource: str, names: tuple[str, ...], json_mode: bool) -> int:
    if json_mode:
        print(json.dumps({resource: names}, ensure_ascii=False))
    else:
        for name in names:
            print(name)
    return 0


def _provider_names(command: str, config_path: str | None, name: str | None, json_mode: bool) -> int:
    from wizolt.base import WizoltError
    from wizolt.config import Config, ConfigFile
    from wizolt.providers.schema import CatalogError
    from wizolt.providers.sync import CatalogRuntime

    try:
        data = ConfigFile.load(config_path)
        policy = CatalogRuntime(Config.data_dir_from(data)).policy
        config = Config.from_dict(data, policy=policy, path=ConfigFile.resolve_path(config_path))
        if command == "providers":
            return _print_names(command, tuple(sorted(config.providers)), json_mode)

        from wizolt.model.discovery import discover_models

        name = name or config.active_provider
        if name not in config.providers:
            raise WizoltError(f"Unknown provider: {name}")
        provider = config.providers[name]
        remote = asyncio.run(discover_models(policy, uuid.uuid4().hex, provider)) or ()
        names = dict.fromkeys((provider.model, *provider.available_models, *remote))
        return _print_names(command, tuple(model for model in names if model), json_mode)
    except (WizoltError, CatalogError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


def _sessions(config_path: str | None, json_mode: bool, all_projects: bool) -> int:
    from wizolt.base import WizoltError
    from wizolt.config import Config, ConfigFile
    from wizolt.session import SessionSnapshotStore

    try:
        data = ConfigFile.load(config_path)
        data_dir = Config.data_dir_from(data)
        cwd = "" if all_projects else os.getcwd()
        entries = SessionSnapshotStore.list_sessions(data_dir, cwd, all_projects=all_projects)
    except (WizoltError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    if json_mode:
        sessions = [
            {
                "session_id": entry.uid,
                "cwd": entry.cwd,
                "title": entry.label(),
                "updated_at": datetime.fromtimestamp(entry.updated_at, tz=UTC).isoformat(),
            }
            for entry in entries
        ]
        print(json.dumps({"sessions": sessions}, ensure_ascii=False))
    else:
        for entry in entries:
            print(f"{entry.uid}  {entry.label()}")
    return 0

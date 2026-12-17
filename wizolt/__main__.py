"""wizolt entry point: command-line argument parsing and dispatch.

Invoked through the ``wizolt`` console script or ``python -m wizolt``.

Deliberately imports nothing from the wizolt package at module level: argparse, help, version, and
config initialization should answer before the interactive CLI — prompt_toolkit, the tools, the
TUI, the session machinery — is imported. The interactive-CLI names `main` needs are reached
through the lazy `_cli` namespace below: reading `_cli.Session` imports it on first use and caches
it on this module, so tests can keep substituting fakes here without importing wizolt at module
load time.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import os
import subprocess
import sys
import threading

# Every interactive-CLI name `main` needs, as (module, attribute). Loaded on first use and cached
# on this module, so tests can keep substituting fakes here without `import wizolt.__main__`
# paying for the interactive CLI.
_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "__version__": ("wizolt.base", "__version__"),
    "Agent": ("wizolt.agent.engine", "Agent"),
    "CatalogError": ("wizolt.providers.schema", "CatalogError"),
    "CatalogRuntime": ("wizolt.providers.sync", "CatalogRuntime"),
    "CommandLoop": ("wizolt.ui.cli", "CommandLoop"),
    "run_startup": ("wizolt.ui.startup", "run_startup"),
    "Config": ("wizolt.config", "Config"),
    "ConfigError": ("wizolt.base", "ConfigError"),
    "ConfigFile": ("wizolt.config", "ConfigFile"),
    "RuntimeSettings": ("wizolt.config", "RuntimeSettings"),
    "create_session": ("wizolt.agent.lifecycle", "create_session"),
    "load_session": ("wizolt.agent.lifecycle", "load_session"),
    "SessionBusyError": ("wizolt.session", "SessionBusyError"),
    "UpdateChecker": ("wizolt.ui.cli.update", "UpdateChecker"),
    "UpdateStatus": ("wizolt.ui.cli.update", "UpdateStatus"),
    "WizoltError": ("wizolt.base", "WizoltError"),
}


def _import_lazy(name: str):
    """Import one interactive-CLI name and cache it on this module (PEP 562)."""
    spec = _LAZY_IMPORTS[name]
    value = getattr(importlib.import_module(spec[0]), spec[1])
    globals()[name] = value
    return value


def __getattr__(name: str):
    """Import a lazy interactive-CLI name on first attribute read (PEP 562)."""
    if name not in _LAZY_IMPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return _import_lazy(name)


class _EntryCli:
    """The entry point's handle on the interactive CLI. Reading an attribute (`_cli.Session`)
    imports that name on first use and caches it on this module, so later reads are plain
    attribute lookups; a name a test has already bound here (a fake) is returned as-is. This is
    the seam that keeps `wizolt.__main__` importable without the interactive CLI while `main`
    still resolves the real classes through module attributes the way it always has."""

    def __getattr__(self, name: str):
        bound = globals().get(name)
        if bound is not None:
            return bound
        if name not in _LAZY_IMPORTS:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        return _import_lazy(name)


_cli = _EntryCli()


def configure_logging() -> None:
    """Quiet third-party loggers whose expected failures wizolt already surfaces itself.

    Refresh failures / re-auth fall back to wizolt's own handling, which surfaces an
    actionable "authentication required" message; suppress this logger's ERROR-level
    traceback spam (incl. the RuntimeError wizolt raises as control flow).
    """
    import logging  # logging policy runs after the lightweight entry/banner path

    logging.getLogger("mcp.client.auth.oauth2").setLevel(logging.CRITICAL)
    # MCP client transports log expected-and-already-surfaced failures (httpx ReadTimeout on a
    # slow server, dropped SSE/stdio frames, JSON-RPC parse errors) at ERROR with full
    # tracebacks via logging.lastResort, which dumps them onto the TUI mid-render.
    # MCPManager captures these same failures into server_errors and the status bar, so the
    # library's own transport traceback is pure noise. Raise it out of the ERROR band.
    for _transport_logger in ("mcp.client.streamable_http", "mcp.client.sse", "mcp.client.stdio"):
        logging.getLogger(_transport_logger).setLevel(logging.CRITICAL)


def run_update() -> int:
    """Check PyPI for a newer wizolt and upgrade it via the detected package manager."""
    print(f"wizolt {_cli.__version__}")
    try:
        latest = _cli.UpdateChecker.fetch_latest_sync()
    except Exception as error:  # noqa: BLE001 - update failures from any network/backend layer are reported uniformly.
        print(f"Error: could not check the latest version: {error}", file=sys.stderr)
        return 1
    if not _cli.UpdateStatus(latest=latest).newer_than(_cli.__version__):
        print(f"already up to date ({_cli.__version__})")
        return 0
    command = _cli.UpdateChecker.upgrade_command()
    print(f"updating {_cli.__version__} -> {latest}: {' '.join(command)}")
    try:
        return subprocess.call(command)
    except OSError as error:
        print(f"Error: could not run the upgrade command: {error}", file=sys.stderr)
        return 1


# Muted (bright black, the theme's `muted` role in both palettes) and followed by a carriage
# return: the app's first frame starts at column 0 and erases below it, so it replaces this line.
STARTING_LINE = "\x1b[90mstarting…\x1b[0m\r"
# Removes the line above when startup fails before the app draws a frame.
ERASE_STARTING_LINE = "\r\x1b[K"


def warm_imports(modules: list[str], *, start: bool = True) -> threading.Thread:
    """Import heavy modules off the main thread so the prompt accepts input immediately.

    ModelClient imports the provider SDKs lazily because they cost ~0.8s, which was the whole of the
    delay before a fresh prompt echoed keystrokes; `MCPManager` does the same with the MCP SDK. Loading
    them here in the background keeps the prompt instant without moving that cost onto the first
    request: the user's first message takes far longer to type than the import takes to finish.
    The modules load one after another, so the warm-up competes with the prompt on one thread only.
    With start=False, the interactive runtime starts the returned thread after its first frame,
    so imports cannot compete with drawing it. It shows "starting…" until the thread finishes.

    Racing this thread against the request path is safe, and deliberately so:

    - CPython locks imports per module (`importlib._bootstrap._ModuleLock`), so a request-path
      `from openai import OpenAI` that lands mid-warm-up blocks on that module's lock and then
      reads the finished module from `sys.modules`. It cannot observe a half-initialized module,
      and both threads therefore bind the same class object.
    - Per-module locks can deadlock only on an import cycle entered from two threads at once.
      `anthropic` and `openai` do not import each other, and their shared dependencies form a DAG,
      so the lock-wait graph has no cycle. `_DeadlockError` detection is the backstop if that ever
      stops being true.
    - The thread is non-daemon and stops between modules once exit begins. A daemon thread
      still importing at finalization is killed mid-GIL-acquisition on Python 3.11
      (`PyThread_exit_thread` from `take_gil`), and that forced unwind through a native SDK
      frame can abort the whole process ("FATAL: exception not rethrown"); 3.13+ freezes
      daemon threads instead, but 3.11 is supported. `threading._shutdown` joins this thread
      before finalization, and the threading-atexit stop below runs before that join, so an
      immediate exit waits out only the import already in flight, never the whole list.

    Verified by stress test: a barrier-synchronized four-way race and repeated immediate-exit runs
    produce no deadlock, no exception, and no stderr noise.
    """

    stop = threading.Event()

    def load() -> None:
        # Warming is only an optimization, and an uncaught failure here would print a thread
        # traceback over the live prompt. Any real problem resurfaces on the request path, which
        # imports the same modules and reports the failure to the user.
        for name in modules:
            if stop.is_set():
                return
            with contextlib.suppress(Exception):
                importlib.import_module(name)

    thread = threading.Thread(target=load, name="import-warmup")
    # Threading's own atexit hooks run before _shutdown joins non-daemon threads, so this
    # bounds the exit wait to the one import already in flight.
    threading._register_atexit(stop.set)  # type: ignore[attr-defined] - private, but the only hook that runs before the join
    if start:
        thread.start()
    return thread


def startup_imports(session) -> list[str]:
    """Warm the configured request routes, leaving unused SDKs on their lazy request path."""
    from wizolt.config import compaction_provider_config

    config = session.config
    providers = [config.provider, compaction_provider_config(config)]
    if config.vision_provider:
        providers.append(config.providers[config.vision_provider])
    modules = list(dict.fromkeys("anthropic" if session.policy.resolve(provider).api == "anthropic" else "openai" for provider in providers))
    if session.mcp is not None and any(entry.auto_connect for entry in session.mcp.parse_configs()):
        modules.append("mcp.client")
    # Last, because the first request needs the SDKs first and Markdown waits for its first
    # response: Rich renders it on the lazy path now (`wizolt.ui.markdown`), and warming it here
    # keeps the first rendered message from paying the import instead of the prompt.
    modules.append("wizolt.ui.markdown")
    return modules


CLI_HELP = """Run wizolt interactively, drive it from a script, or connect an editor.

Commands
  wizolt                                  Open the interactive terminal. Type / for commands.
  wizolt run [OPTIONS] "PROMPT"           Run one task and exit. Pass the prompt as an argument.
  wizolt sessions [--all] [--json]        List saved sessions, by default in the current project.
  wizolt providers [--json]               List configured provider names.
  wizolt models [--provider NAME]          List configured and discovered model IDs.
  wizolt wires [--json]                   List request protocol choices for run --wire.
  wizolt acp                              Serve Agent Client Protocol over stdio for editors.
  wizolt mcp ACTION                       Manage MCP servers and logins. See wizolt mcp --help.
  wizolt plugin ACTION                    Inspect and manage plugins. See wizolt plugin --help.
  wizolt update                           Upgrade wizolt (alias: upgrade).

Examples for scripts
  wizolt providers --json
  wizolt models --provider work --json
  wizolt run --provider work --model MODEL_ID --wire chat "Review this diff"
  wizolt run --json "Summarize the changes"
  wizolt run --prompt-file task.md --json
  wizolt run -c "Continue the latest task in this project"
  wizolt run --resume SESSION_ID "Continue this saved task"

Put command options after the command name.
The --provider, --model and --wire choices apply to one run.
Run prints the final answer to stdout. With --json it emits one event per line
(JSONL). To reply or add instructions, send one JSON object per line on stdin.
For a permission question, replace QUESTION_ID and choose "allow" or "reject".
  {"cmd":"permission","id":"i1","question_id":"QUESTION_ID","decision":"allow"}
See wizolt run --help for Ask choices, mid-turn steering and cancellation.
Send an input id and wait for its input_accepted or input_rejected receipt.
The session event gives the session_id for --resume. Read turn_completed for
the result and stop_reason. turn_completed and turn_failed include model, wire,
usage for this run, and session_usage. Startup errors emit error. Diagnostics
go to stderr.
Run exit codes: 0 completed or cancelled, 1 failed or hit the step limit,
2 invalid arguments.
sessions, providers, models and wires each print one JSON object with --json."""


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["--config"] and arguments[2:3] == ["mcp"]:
        arguments = ["mcp", *arguments[:2], *arguments[3:]]
    elif arguments and arguments[0].startswith("--config=") and arguments[1:2] == ["mcp"]:
        arguments = ["mcp", arguments[0], *arguments[2:]]
    if arguments[:1] == ["mcp"]:
        from wizolt.ui.mcp_commands import main as mcp_main

        return mcp_main(arguments[1:])
    if arguments[:1] == ["plugin"]:
        from wizolt.ui.cli.plugin_commands import main as plugin_main

        return plugin_main(arguments[1:])
    if arguments[:1] == ["acp"]:
        from wizolt.ui.acp import main as acp_main

        return acp_main(arguments[1:])
    if arguments and arguments[0] in {"run", "sessions", "providers", "models", "wires"}:
        from wizolt.ui.headless import main as headless_main

        return headless_main(arguments)
    parser = argparse.ArgumentParser(
        prog="wizolt",
        usage="%(prog)s [OPTIONS]  |  %(prog)s COMMAND [OPTIONS] [ARGS]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=CLI_HELP,
        epilog="Documentation: https://wizolt.readthedocs.io",
    )
    parser.add_argument("--config", default=None, help="Path to config TOML")
    parser.add_argument("--init-config", action="store_true", help="Create a default config file")
    parser.add_argument("--migrate-secrets", action="store_true", help="Move API keys written in the config into secrets.toml beside it")
    parser.add_argument("--yolo", action="store_true", help="Skip routine tool confirmations")
    parser.add_argument("--no-plugins", action="store_true", help="Start without plugins; keep saved installation and enabled preferences")
    parser.add_argument("--theme", default="", help="Color theme: auto, dark, light, or a named theme (defaults to runtime.theme, then auto)")
    resume = parser.add_mutually_exclusive_group()
    resume.add_argument(
        "--resume",
        default="",
        nargs="?",
        const="latest",
        help='Resume a session by UID, uid prefix, or name, or "latest"/"last" for this project\'s most recent',
    )
    resume.add_argument("-c", "--last", "--latest", dest="continue_project", action="store_true", help="Resume the latest session in the current project")
    parser.add_argument("-v", "--version", action="store_true", help="Show version")
    parser.add_argument("command", nargs="?", choices=["update", "upgrade"], default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.no_plugins:
        os.environ["WIZOLT_NO_PLUGINS"] = "1"
    if sys.platform == "win32":
        print("Error: wizolt does not support native Windows; use WSL instead.", file=sys.stderr)
        return 1
    # Cheap exits answer before the interactive CLI is loaded. The explicit update
    # command loads its HTTP/update implementation here, but still never starts a session.
    if args.version:
        print(_cli.__version__)
        return 0
    if args.command in {"update", "upgrade"}:
        return run_update()
    if args.init_config:
        path, created = _cli.ConfigFile.init(args.config)
        print(("Created" if created else "Exists") + " config: " + path)
        return 0
    if args.migrate_secrets:
        path = _cli.ConfigFile.resolve_path(args.config)
        try:
            moved = _cli.ConfigFile.migrate_keys(path)
        except _cli.ConfigError as error:
            print("ConfigError: " + str(error), file=sys.stderr)
            return 2
        except OSError as error:
            print("Error: " + str(error), file=sys.stderr)
            return 1
        print(f"Moved keys for {', '.join(moved)} to {_cli.ConfigFile.secrets_path(path)}" if moved else f"No keys to move in {path}")
        return 0
    # Asked before the banner: the TUI owns the terminal from then on.
    offer_key_migration(args.config)

    # This line needs only the lightweight version module. Put it on screen before importing the
    # session and rendering stacks; the first CommandLoop consumes the handoff, while a session
    # selected later through /resume prints its own banner normally.
    banner_preprinted = sys.stdin.isatty() and sys.stdout.isatty()
    preprinted_output = ""
    if banner_preprinted:
        preprinted_output = f"wizolt {_cli.__version__}. Type / for commands.\n\n"
        # Only the banner is recorded: the starting line lives where the app will draw, and a
        # width-change replay must never bring it back.
        print(preprinted_output + STARTING_LINE, end="", flush=True)

    _cli.configure_logging()
    try:
        # Switching sessions ends one run and starts the next rather than re-pointing a live
        # object graph at another Session: everything below is built around one, and this is the
        # only moment nothing is running. Teardown stays in the `finally` that already does it.
        resume = args.resume or ("latest" if args.continue_project else "")
        # A lease reserved by `/resume` in the previous run: the target is already owned when the
        # next run opens it, so a handoff never has a window in which another runtime could take it.
        reserved = None
        current = None
        try:

            def assemble():
                nonlocal current, reserved
                if resume:
                    data = _cli.ConfigFile.load(args.config)
                    catalog = _cli.CatalogRuntime(_cli.Config.data_dir_from(data))
                    config = _cli.Config.from_dict(data, policy=catalog.policy, path=_cli.ConfigFile.resolve_path(args.config))
                    current = _cli.load_session(
                        resume,
                        config=config,
                        settings=_cli.RuntimeSettings.from_dict(data, yolo=args.yolo, theme=args.theme),
                        cwd=os.getcwd(),
                        catalog=catalog,
                        lease=reserved,
                    )
                    reserved = None
                else:
                    current = _cli.create_session(path=args.config, yolo=args.yolo, theme=args.theme)
                    # Ownership before any runtime is exposed: tools, model requests, and the first
                    # save all happen under this lease.
                    current.ensure_ownership()
                command_loop = _cli.CommandLoop(_cli.Agent(current))
                command_loop.startup_warmup = warm_imports(startup_imports(current), start=not sys.stdin.isatty())
                return command_loop

            while True:
                command_loop = None
                try:
                    if banner_preprinted:
                        code, command_loop = _cli.run_startup(assemble, preprinted_output)
                        banner_preprinted = False
                    else:
                        command_loop = assemble()
                        code = command_loop.run()
                finally:
                    # The runtime closes what the session opened, on the loop that opened it; all that
                    # is left here is the terminal-output gate, in case the runtime never got that far.
                    if command_loop is not None:
                        reserved = command_loop.resume_lease
                        command_loop.presentation.close_background_output()
                        # The final save and teardown are done. Carry a reserved target forward instead of
                        # releasing it; release this session's own lease only now.
                        assert current is not None
                        current.close()
                        current = None
                if command_loop is None:
                    return code
                resume = command_loop.resume_request
                if not resume:
                    return code
        finally:
            # An abandoned handoff or a startup failure -- a session built but never run, a target
            # that never opened -- must not leak ownership.
            try:
                if current is not None:
                    current.close()
            finally:
                if reserved is not None:
                    reserved.close()
    except _cli.SessionBusyError as error:
        erase_starting_line()
        print(str(error), file=sys.stderr)
        return 1
    except _cli.ConfigError as error:
        erase_starting_line()
        print("ConfigError: " + str(error), file=sys.stderr)
        return 2
    except (_cli.WizoltError, _cli.CatalogError) as error:
        erase_starting_line()
        print("Error: " + str(error), file=sys.stderr)
        return 1


def offer_key_migration(path: str | None) -> None:
    """Offer to move keys written in the config into secrets.toml, once per new or changed key.

    A declined move is remembered and afterwards only reminded about, as it is without a terminal
    to ask on. Keys work from either file, so a failed move or record never stops the start.
    """
    try:
        inline = _cli.ConfigFile.inline_keys(path)
    except _cli.ConfigError:
        return  # the session load reports a broken config, with its own exit code
    if not inline.keys:
        return
    names, secrets = ", ".join(inline.keys), _cli.ConfigFile.secrets_path(inline.config_path)
    if inline.declined or not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(f"Warning: {inline.config_path} holds API keys for {names}; run `wizolt --migrate-secrets` to move them to {secrets}", file=sys.stderr)
        return
    print(f"{inline.config_path} holds API keys for {names}; with them in {secrets}, the config can be shared.")
    try:
        answer = input(f"Move them to {secrets}? [Y/n] ").strip().lower()
    except EOFError:
        print()
        return
    except KeyboardInterrupt:
        print()
        raise SystemExit(130) from None
    try:
        if answer in ("", "y", "yes"):
            _cli.ConfigFile.migrate_keys(path)
            print(f"Moved keys for {names} to {secrets}")
        else:
            inline.decline()
    except (OSError, _cli.ConfigError) as error:
        print(f"Warning: {error}", file=sys.stderr)


def erase_starting_line() -> None:
    """Clear a starting line no frame replaced, so an error message does not print over it.

    Harmless once the app has run: its exit leaves the cursor at the start of an empty line."""

    if sys.stdin.isatty() and sys.stdout.isatty():
        print(ERASE_STARTING_LINE, end="", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

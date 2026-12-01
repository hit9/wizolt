import json
import os
import subprocess
import sys
from io import StringIO
from types import SimpleNamespace

import pytest

import wizolt
import wizolt.__main__ as cli
from wizolt.config import Config
from wizolt.providers.compat import bundled_policy


def test_package_root_exposes_only_version():
    assert wizolt.__all__ == ["__version__"]
    assert all(not hasattr(wizolt, name) for name in ("Agent", "Session", "TuiApp", "main"))


def test_cli_rejects_native_windows(monkeypatch, capsys):
    monkeypatch.setattr(cli.sys, "platform", "win32")

    assert cli.main([]) == 1
    assert "use WSL instead" in capsys.readouterr().err


def test_cli_prints_version(capsys):
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == cli.__version__


def test_cli_help_surfaces_commands_script_examples_and_docs(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    help_text = capsys.readouterr().out
    for command in ("run", "sessions", "providers", "models", "wires", "acp", "plugin", "update"):
        assert f"wizolt {command}" in help_text
    assert "wizolt run --json" in help_text
    assert "wizolt run --resume SESSION_ID" in help_text
    assert "wizolt run --help" in help_text
    assert "JSONL" in help_text
    assert "https://wizolt.readthedocs.io" in help_text


def test_run_help_examples_are_single_json_lines(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "50")
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["run", "--help"])
    assert exit_info.value.code == 0
    lines = capsys.readouterr().out.splitlines()
    commands = [json.loads(line) for line in lines if line.lstrip().startswith("{")]
    examples = {command["cmd"]: command for command in commands}
    assert examples["permission"]["decision"] in ("allow", "reject")
    assert examples["answer"]["answers"]["q0"]
    assert examples["steer"]["text"] and examples["steer"]["turn_id"]
    assert examples["cancel"]["turn_id"]
    assert len({example["id"] for example in examples.values()}) == len(examples)


@pytest.mark.parametrize(("created", "prefix"), [(True, "Created"), (False, "Exists")])
def test_cli_initializes_config(monkeypatch, capsys, created, prefix):
    monkeypatch.setattr(cli.ConfigFile, "init", lambda path: (path, created))

    assert cli.main(["--init-config", "--config", "/tmp/wizolt.toml"]) == 0
    assert capsys.readouterr().out.strip() == f"{prefix} config: /tmp/wizolt.toml"


def test_cli_runs_session_and_closes_resources(monkeypatch):
    """The entry point owns only the terminal-output gate now.

    Everything the session opened -- the model client, MCP -- is closed by the runtime, on the loop
    that opened it. Closing MCP here would mean closing it after that loop was already gone."""
    closed = []
    mcp = SimpleNamespace(close=lambda: closed.append("mcp"), parse_configs=list)
    session = SimpleNamespace(config=Config(), policy=bundled_policy(), settings=SimpleNamespace(theme="dark"), mcp=mcp, ensure_ownership=lambda: None, close=lambda: None)
    monkeypatch.setattr(cli, "create_session", lambda **kwargs: session)
    monkeypatch.setattr(cli, "Agent", lambda value: ("agent", value))

    class FakeLoop:
        @property
        def presentation(self):
            return SimpleNamespace(close_background_output=self.close_background_output)

        resume_request = ""
        resume_lease = None

        def __init__(self, agent):
            assert agent == ("agent", session)

        def run(self):
            return 7

        def close_background_output(self):
            closed.append("background")

    monkeypatch.setattr(cli, "CommandLoop", FakeLoop)

    assert cli.main(["--config", "custom.toml", "--yolo", "--theme", "light"]) == 7
    assert closed == ["background"]


def test_interactive_banner_precedes_session_and_ui_imports(monkeypatch):
    """The early banner stays immediate and leaves one row before the first user message."""

    class Tty(StringIO):
        def isatty(self):
            return True

    stdin = Tty()
    stdout = Tty()
    monkeypatch.setattr(cli.sys, "stdin", stdin)
    monkeypatch.setattr(cli.sys, "stdout", stdout)
    calls = []

    def configure_logging():
        calls.append(("configure", stdout.getvalue()))

    session = SimpleNamespace(config=Config(), policy=bundled_policy(), settings=SimpleNamespace(theme="dark"), mcp=None, ensure_ownership=lambda: None, close=lambda: None)
    monkeypatch.setattr(cli, "configure_logging", configure_logging)
    monkeypatch.setattr(cli, "create_session", lambda **_kwargs: session)
    monkeypatch.setattr(cli, "Agent", lambda value: value)
    def warm_imports(_modules, *, start=True):
        assert not start, "provider imports must wait for the first frame"

    monkeypatch.setattr(cli, "warm_imports", warm_imports)

    def startup(assemble, banner):
        calls.append(("startup", stdout.getvalue()))
        command_loop = assemble()
        command_loop.preprinted_output = banner
        return command_loop.run(show_banner=False), command_loop

    monkeypatch.setattr(cli, "run_startup", startup)

    class FakeLoop:
        @property
        def presentation(self):
            return SimpleNamespace(close_background_output=self.close_background_output)

        resume_request = ""
        resume_lease = None

        def __init__(self, _agent):
            pass

        def run(self, *, show_banner=True):
            calls.append(("run", show_banner, self.preprinted_output))
            return 0

        def close_background_output(self):
            pass

    monkeypatch.setattr(cli, "CommandLoop", FakeLoop)

    assert cli.main([]) == 0
    banner = f"wizolt {cli.__version__}. Type / for commands.\n\n"
    # The starting line is on screen at once, but only the banner is handed over for recording.
    assert calls == [("configure", banner + cli.STARTING_LINE), ("startup", banner + cli.STARTING_LINE), ("run", False, banner)]
    assert stdout.getvalue() == banner + cli.STARTING_LINE


def test_interactive_startup_failure_erases_the_starting_line(monkeypatch):
    class Tty(StringIO):
        def isatty(self):
            return True

    stdout = Tty()
    stderr = StringIO()
    monkeypatch.setattr(cli.sys, "stdin", Tty())
    monkeypatch.setattr(cli.sys, "stdout", stdout)
    monkeypatch.setattr(cli.sys, "stderr", stderr)
    monkeypatch.setattr(cli, "configure_logging", lambda: None)

    def broken(**_kwargs):
        raise cli.ConfigError("broken config")

    monkeypatch.setattr(cli, "create_session", broken)

    monkeypatch.setattr(cli, "run_startup", lambda assemble, _banner: assemble())

    assert cli.main([]) == 2
    assert stdout.getvalue().endswith(cli.STARTING_LINE + cli.ERASE_STARTING_LINE)
    assert stderr.getvalue() == "ConfigError: broken config\n"


def test_cli_loads_resumed_session_with_runtime_overrides(monkeypatch):
    loaded = {}
    session = SimpleNamespace(config=Config(), policy=bundled_policy(), settings=SimpleNamespace(theme="auto"), mcp=None, close=lambda: None)
    catalog = SimpleNamespace(policy="selected-policy")
    monkeypatch.setattr(cli.ConfigFile, "load", lambda path: {"runtime": {"theme": "dark"}})
    monkeypatch.setattr(cli.Config, "data_dir_from", lambda data: "data-dir")
    monkeypatch.setattr(cli, "CatalogRuntime", lambda data_dir: catalog)
    monkeypatch.setattr(cli.Config, "from_dict", lambda data, **kwargs: ("config", data, kwargs))
    monkeypatch.setattr(cli.RuntimeSettings, "from_dict", lambda data, **kwargs: ("settings", data, kwargs))

    def load_snapshot(uid, **kwargs):
        loaded.update(uid=uid, **kwargs)
        return session

    monkeypatch.setattr(cli, "load_session", load_snapshot)
    monkeypatch.setattr(cli, "Agent", lambda value: value)
    monkeypatch.setattr(
        cli, "CommandLoop", lambda _agent: SimpleNamespace(presentation=SimpleNamespace(close_background_output=lambda: None), run=lambda: 0, resume_request="", resume_lease=None)
    )
    monkeypatch.setattr(cli.os, "getcwd", lambda: "/workspace")

    assert cli.main(["--resume", "saved", "--config", "custom.toml", "--yolo", "--theme", "light"]) == 0
    assert loaded == {
        "uid": "saved",
        "config": ("config", {"runtime": {"theme": "dark"}}, {"policy": "selected-policy", "path": "custom.toml"}),
        "settings": ("settings", {"runtime": {"theme": "dark"}}, {"yolo": True, "theme": "light"}),
        "cwd": "/workspace",
        "catalog": catalog,
        "lease": None,
    }


@pytest.mark.parametrize(
    ("error", "return_code", "message"),
    [
        (cli.ConfigError("bad config"), 2, "ConfigError: bad config"),
        (cli.WizoltError("bad session"), 1, "Error: bad session"),
    ],
)
def test_cli_reports_domain_errors(monkeypatch, capsys, error, return_code, message):
    def fail(**_kwargs):
        raise error

    monkeypatch.setattr(cli, "create_session", fail)

    assert cli.main([]) == return_code
    assert capsys.readouterr().err.strip() == message


def test_cli_update_already_current(monkeypatch, capsys):
    monkeypatch.setattr(cli.UpdateChecker, "fetch_latest_sync", lambda: cli.__version__)
    called = []
    monkeypatch.setattr(cli.subprocess, "call", lambda command: called.append(command) or 0)

    assert cli.main(["update"]) == 0
    assert "already up to date" in capsys.readouterr().out
    assert called == []


def test_cli_upgrade_runs_package_manager(monkeypatch, capsys):
    monkeypatch.setattr(cli.UpdateChecker, "fetch_latest_sync", lambda: "999.0.0")
    monkeypatch.setattr(cli.UpdateChecker, "upgrade_command", lambda: ["uv", "tool", "upgrade", "wizolt"])
    called = []
    monkeypatch.setattr(cli.subprocess, "call", lambda command: called.append(command) or 3)

    assert cli.main(["upgrade"]) == 3
    out = capsys.readouterr().out
    assert f"{cli.__version__} -> 999.0.0" in out
    assert called == [["uv", "tool", "upgrade", "wizolt"]]


def test_cli_update_reports_fetch_error(monkeypatch, capsys):
    def boom():
        raise cli.WizoltError("network down")

    monkeypatch.setattr(cli.UpdateChecker, "fetch_latest_sync", boom)

    assert cli.main(["update"]) == 1
    assert "network down" in capsys.readouterr().err


def test_cli_update_reports_missing_package_manager(monkeypatch, capsys):
    monkeypatch.setattr(cli.UpdateChecker, "fetch_latest_sync", lambda: "999.0.0")
    monkeypatch.setattr(cli.UpdateChecker, "upgrade_command", lambda: ["missing-installer"])

    def missing(_command):
        raise FileNotFoundError("installer not found")

    monkeypatch.setattr(cli.subprocess, "call", missing)

    assert cli.main(["update"]) == 1
    assert "could not run the upgrade command: installer not found" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("/home/u/.local/share/uv/tools/wizolt", ["uv", "tool", "upgrade", "wizolt"]),
        ("/home/u/.local/pipx/venvs/wizolt", ["pipx", "upgrade", "wizolt"]),
    ],
)
def test_upgrade_command_detects_installer(monkeypatch, prefix, expected):
    monkeypatch.setattr(cli.sys, "prefix", prefix)

    assert cli.UpdateChecker.upgrade_command() == expected


def test_upgrade_command_falls_back_to_pip(monkeypatch):
    executable = "/home/u/venvs/foo/bin/python"
    monkeypatch.setattr(cli.sys, "prefix", "/home/u/venvs/foo")
    monkeypatch.setattr(cli.sys, "executable", executable)

    assert cli.UpdateChecker.upgrade_command() == [executable, "-m", "pip", "install", "--upgrade", "wizolt"]


def test_upgrade_command_detects_uv_tool_venv_symlink(monkeypatch, tmp_path):
    """uv tool venvs symlink bin/python to the base interpreter; realpath escapes the venv.

    The venv marker must therefore come from sys.prefix, which stays inside the venv.
    """
    base = tmp_path / "base"
    base.mkdir()
    venv_bin = tmp_path / "uv" / "tools" / "wizolt" / "bin"
    venv_bin.mkdir(parents=True)
    python_link = venv_bin / "python"
    python_link.symlink_to(base / "python")

    monkeypatch.setattr(cli.sys, "executable", str(python_link))
    monkeypatch.setattr(cli.sys, "prefix", str(tmp_path / "uv" / "tools" / "wizolt"))

    assert "/uv/tools/" not in os.path.realpath(str(python_link))
    assert cli.UpdateChecker.upgrade_command() == ["uv", "tool", "upgrade", "wizolt"]


def test_startup_does_not_import_the_provider_sdks():
    """The prompt must accept input immediately, so the ~0.8s SDK imports stay off the startup path.

    A fresh interpreter is used because the test session has already imported both SDKs.
    """
    probe = "import wizolt.__main__, sys; print(int(any(m in sys.modules for m in ('anthropic', 'openai'))))"
    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)

    assert result.stdout.strip() == "0"


def test_warm_imports_loads_them_in_the_background():
    thread = cli.warm_imports(["anthropic", "openai", "wizolt.no_such_module"])
    thread.join(timeout=10)

    assert not thread.is_alive()
    assert {"anthropic", "openai"} <= sys.modules.keys()


def test_py_compile():
    """Package compiles without errors."""
    import py_compile
    from pathlib import Path

    for source in sorted(Path("wizolt").glob("*.py")):
        py_compile.compile(str(source), doraise=True)


@pytest.mark.parametrize("contents", [None, b" \n", b"\xff"])
def test_headless_unreadable_or_blank_prompt_file_is_a_usage_error(tmp_path, capsys, contents):
    path = tmp_path / "task"
    if contents is not None:
        path.write_bytes(contents)
    assert_code = None
    try:
        assert_code = cli.main(["run", "--json", "--prompt-file", str(path)])
    except SystemExit as exc:
        assert_code = exc.code
    assert assert_code == 2
    output = capsys.readouterr()
    assert output.err and not output.out


def test_headless_requires_one_prompt_source(tmp_path):
    with pytest.raises(SystemExit) as rejected:
        cli.main(["run", "--prompt-file", str(tmp_path / "task"), "second task"])
    assert rejected.value.code == 2

"""The entry point stays light before it dispatches an interactive session."""

import subprocess
import sys

import pytest


def test_deferred_warmup_imports_nothing_until_started(monkeypatch):
    from wizolt import __main__ as cli

    loaded = []
    monkeypatch.setattr(cli.importlib, "import_module", loaded.append)
    thread = cli.warm_imports(["openai", "wizolt.ui.markdown"], start=False)
    assert thread.ident is None
    assert loaded == []
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert loaded == ["openai", "wizolt.ui.markdown"]


@pytest.mark.parametrize("url,api,expected", [
    ("https://example.test/v1", "chat", "openai"),
    ("https://example.test/v1", "responses", "openai"),
    ("https://example.test/v1", "anthropic", "anthropic"),
    ("https://example.test/v1/messages", "auto", "anthropic"),
])
def test_startup_prewarms_only_the_resolved_protocol(tmp_path, url, api, expected):
    from wizolt.__main__ import startup_imports
    from wizolt.config import Config, ProviderConfig
    from wizolt.session import Session

    config = Config(data_dir=str(tmp_path), providers={"default": ProviderConfig(url=url, api=api)})
    assert startup_imports(Session(config=config, cwd=str(tmp_path))) == [expected, "wizolt.ui.markdown"]


@pytest.mark.parametrize("route", ["compaction", "vision"])
def test_startup_includes_configured_auxiliary_protocols(tmp_path, route):
    from wizolt.__main__ import startup_imports
    from wizolt.config import Config, ProviderConfig
    from wizolt.session import Session

    config = Config(data_dir=str(tmp_path), providers={
        "default": ProviderConfig(api="chat"), "other": ProviderConfig(api="anthropic"),
        "unused": ProviderConfig(api="responses"),
    })
    setattr(config, route + "_provider", "other")
    assert startup_imports(Session(config=config, cwd=str(tmp_path))) == ["openai", "anthropic", "wizolt.ui.markdown"]


def test_startup_resolves_compaction_override_and_mcp_autoconnect(tmp_path):
    from types import SimpleNamespace

    from wizolt.__main__ import startup_imports
    from wizolt.config import Config
    from wizolt.session import Session

    config = Config(data_dir=str(tmp_path), compaction_api="anthropic")
    session = Session(config=config, cwd=str(tmp_path))
    session.mcp = SimpleNamespace(parse_configs=lambda: [SimpleNamespace(auto_connect=False)])
    assert startup_imports(session) == ["openai", "anthropic", "wizolt.ui.markdown"]
    session.mcp = SimpleNamespace(parse_configs=lambda: [SimpleNamespace(auto_connect=True)])
    assert startup_imports(session) == ["openai", "anthropic", "mcp.client", "wizolt.ui.markdown"]


def test_fresh_interpreter_import_chain_stays_light():
    """Heavy UI and provider dependencies do not return to the entry import path."""
    probe = (
        "import sys;"
        "import wizolt.base;"
        "import wizolt.__main__;"
        "assert 'prompt_toolkit' not in sys.modules, 'base must not import prompt_toolkit';"
        "heavy = {'anthropic', 'openai', 'mcp'} & set(sys.modules);"
        "assert not heavy, heavy"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, capture_output=True)


def test_cli_import_chain_defers_markdown_rendering():
    """Rich renders completed Markdown only, so the interactive import path must not load it.

    Rich, `markdown_it`, and Pygments' Rich bridge cost about a sixth of the first-frame path
    here; they moved to `wizolt.ui.markdown` and the render-time imports that reach it, so the
    first frame does not pay for output that does not exist yet."""
    probe = (
        "import sys;import wizolt.ui.cli;"
        "heavy = {'rich', 'markdown_it'} & set(sys.modules);"
        "assert not heavy, heavy"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, capture_output=True)


def test_cli_import_chain_defers_plugin_interception():
    """Interception and presentation load once a registration matches, never at CLI import.

    Without interceptors or presenters an agent never uses them; eagerly they added about 5 ms
    to every launch."""
    probe = (
        "import sys;import wizolt.ui.cli;"
        "eager = {'wizolt.sdk.operations', 'wizolt.sdk.presentation', 'wizolt.plugins.interception', 'wizolt.plugins.rules'} & set(sys.modules);"
        "assert not eager, eager"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, capture_output=True)


def test_plugin_worker_launch_stays_light():
    """A worker for a plain plugin skips dependency parsing and the interception machinery.

    `packaging` alone cost about 9 ms of every worker launch when it loaded for plugins that
    declare no dependencies."""
    probe = (
        "import sys;import wizolt.plugins.worker;"
        "from wizolt.plugins.loading import unmet_dependencies;"
        "assert unmet_dependencies(()) == [];"
        "eager = {'packaging.requirements', 'wizolt.sdk.operations', 'wizolt.sdk.presentation'} & set(sys.modules);"
        "assert not eager, eager"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, capture_output=True)


def test_cli_import_chain_defers_request_path_stacks():
    """The interactive CLI's import path carries no HTTP client or image decoder.

    Those first run on the request path -- a background version probe, an admitted image -- where
    their import cost hides behind a turn instead of delaying the prompt."""
    probe = "import sys;import wizolt.ui.cli;heavy = {'httpx2', 'PIL'} & set(sys.modules);assert not heavy, heavy"
    subprocess.run([sys.executable, "-c", probe], check=True, capture_output=True)


@pytest.mark.parametrize("module", ["wizolt.agent.hooks", "wizolt.ui", "wizolt.model.protocol", "wizolt.session"])
def test_lower_layer_imports_do_not_assemble_an_application(module):
    probe = (
        "import importlib, sys;"
        f"importlib.import_module({module!r});"
        "forbidden = {'wizolt.agent.lifecycle', 'wizolt.agent.engine', 'wizolt.ui.cli', "
        "'wizolt.ui.tui', 'openai', 'anthropic', 'mcp', 'httpx2'} & set(sys.modules);"
        "assert not forbidden, forbidden"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, capture_output=True)


def test_immediate_exit_joins_the_inflight_warmup_import_and_skips_the_rest(tmp_path):
    """Quitting mid-warm-up exits cleanly, waiting out only the import already in flight.

    A daemon warm-up thread abandoned at finalization is killed mid-GIL-acquisition on Python
    3.11, and the forced unwind through a native SDK frame can abort the process
    ("FATAL: exception not rethrown"). The join before finalization is what removes the race;
    the stop flag keeps an immediate exit from waiting out the whole module list."""
    script = (
        "import importlib.abc, importlib.machinery, sys, threading, time\n"
        "from pathlib import Path\n"
        "tmp = Path(sys.argv[1])\n"
        "started = threading.Event()\n"
        "class Loader(importlib.abc.Loader):\n"
        "    def create_module(self, spec): return None\n"
        "    def exec_module(self, module):\n"
        "        if module.__name__ == 'warm_first':\n"
        "            started.set()\n"
        "            time.sleep(0.2)\n"
        "            (tmp / 'first').touch()\n"
        "        else:\n"
        "            (tmp / 'second').touch()\n"
        "class Finder(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname in ('warm_first', 'warm_second'):\n"
        "            return importlib.machinery.ModuleSpec(fullname, Loader())\n"
        "sys.meta_path.insert(0, Finder())\n"
        "from wizolt.__main__ import warm_imports\n"
        "warm_imports(['warm_first', 'warm_second'], start=True)\n"
        "assert started.wait(5)\n"
    )
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=False, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "FATAL" not in result.stderr
    # The in-flight import ran to completion before exit; the queued one was skipped.
    assert (tmp_path / "first").exists()
    assert not (tmp_path / "second").exists()

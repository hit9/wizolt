"""Shell tools: foreground commands and background jobs."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import functools
import glob
import json
import os
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from typing import Any, ClassVar, cast

from wizolt.base import ApprovalView, Json, ToolArgs, ToolError, run_blocking
from wizolt.session import BackgroundJob, Session
from wizolt.tools.base import Tool


@functools.cache
def wizolt_executable() -> str:
    """This process's `wizolt` launcher, or "" when it was not started through one.

    Several installations can coexist (a release on PATH, a checkout's virtualenv); a command
    the agent runs to manage this session must reach this one, not whichever PATH finds first.
    """
    for candidate in (sys.argv[0], os.path.join(os.path.dirname(sys.executable), "wizolt")):
        if os.path.basename(candidate) == "wizolt" and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return os.path.abspath(candidate)
    return ""


def session_environment(session: Session) -> dict[str, str]:
    """The inherited environment plus which wizolt, config and session directory the agent has.

    `wizolt plugin` defaults to these, so its saved choices reach this session even after a
    `cd`. An unset value removes an inherited one rather than pointing at an outer session.
    Not WIZOLT_PROJECT_DIR: hooks set that to the repository root, Claude Code's meaning, while
    plugin choices are saved per session directory, which differs when started in a subfolder.
    """
    env = dict(os.environ)
    for key, value in (("WIZOLT_EXECUTABLE", wizolt_executable()), ("WIZOLT_CONFIG", session.config.path), ("WIZOLT_SESSION_CWD", session.cwd)):
        if value:
            env[key] = value
        else:
            env.pop(key, None)
    return env


class BashTool(Tool):
    """Run one bash invocation in the workspace, streaming its output as it arrives.

    Confirmation is the default, and the read-only allowlist is the narrow exception — it exists
    because this tool replaced the dedicated listing and search tools, and prompting for every `ls`
    would be unusable. Auto-approval must hold for the whole command, not its first word: every stage
    of a pipeline or `&&` chain must independently be read-only, redirection to a real path or command
    substitution disqualifies it, and wrappers that can hide execution are never approved. This is a
    prompting heuristic, not a sandbox; confirmation remains the real boundary.

    The process gets its own session, so cancelling kills the whole group instead of orphaning
    children of an already-exited shell. Output is decoded incrementally per stream, so a multibyte
    character split across reads survives. If it remains active past the foreground wait timeout,
    the same process is registered as a background job and its bounded output tail remains available
    through `Job`.
    """

    NAME = "Bash"
    _DEV_NULL_REDIRECT_RE: ClassVar[re.Pattern] = re.compile(r"(?:\d*>>?|&>|<)\s*/dev/null(?![\w./])")
    _BACKGROUND_AMP_RE: ClassVar[re.Pattern] = re.compile(r"(?<!&)&(?!&)")
    _CONTROL_OPERATOR_RE: ClassVar[re.Pattern] = re.compile(r"&&|\|\||[|;\n]")
    # A sed script of `[addr[,addr]][!]p|d|q|=` and `s/re/text/[gpiI0-9]` commands; see _sed_readonly.
    _SED_ADDRESS: ClassVar[str] = r"(?:\d+|\$|/(?:[^/\\]|\\.)*/)"
    _SED_COMMAND: ClassVar[str] = rf"(?:{_SED_ADDRESS}(?:,{_SED_ADDRESS})?)?!?(?:[pdq=]|s/(?:[^/\\]|\\.)*/(?:[^/\\]|\\.)*/[gpiI0-9]*)"
    _SED_READONLY_SCRIPT_RE: ClassVar[re.Pattern] = re.compile(rf"\s*{_SED_COMMAND}(?:\s*;\s*{_SED_COMMAND})*\s*;?\s*")
    _SED_SHORT_FLAGS: ClassVar[frozenset[str]] = frozenset("nErsuz")
    _SED_LONG_FLAGS: ClassVar[frozenset[str]] = frozenset(
        {"--quiet", "--silent", "--regexp-extended", "--separate", "--unbuffered", "--null-data", "--posix", "--sandbox"}
    )
    LOG_LEXER = "bash"
    DESCRIPTION = (
        "Run any Bash program with live output and an exit code; conditionals, loops, functions, pipelines, and multiline scripts are valid. "
        "Each call starts in cwd: never `cd` there first. "
        "Combine dependent steps with &&, ||, or |; emit unrelated work as separate tool calls in the same response. "
        "Bound noisy output in the command itself (`| head`, `tail`, `rg -m`): a result the output limit cuts has to be re-read from its file or re-run. "
        "Use Read when editable numbered source is useful. Write source with Edit, not shell redirection. "
        "Exact output works as Edit old without Read, but is never source=view.N. A long command continues as a Job. Never expose secrets or `.env`."
    )
    MUTATES = True
    live_output: Callable[[str, str], None] | None = None

    def __init__(self, session: Session, args: ToolArgs):
        super().__init__(session, args)
        self._process_lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self.exit_code: int | None = None
        self.execution_workdir: str | None = None
        # Set by `call`, so the receipt can report how long the command took. A direct
        # stream_process call (tests) leaves it at 0 and the receipt omits the line.
        self.started_at = 0.0

    def elapsed(self) -> float | None:
        return time.monotonic() - self.started_at if self.started_at else None

    def request_stop(self) -> None:
        """Kill the command's whole process group; the runner then waits for `call()` to reap it."""
        with self._process_lock:
            proc = self._process
        if proc is not None and proc.poll() is None:
            self.kill_process_group(proc)

    # Read-only executables that only inspect the filesystem/repo. A command built solely from these
    # (and safe git subcommands) auto-runs without a confirmation prompt in non-yolo mode, replacing
    # the dedicated List/Find/LineCount/read-only-Git tools that were removed in favour of Bash.
    # Auto-approval additionally requires every path operand to stay inside the workspace (the Read
    # tool's boundary) and no unquoted `$` expansion: `cat`, `sed` and friends read any file they are
    # pointed at, and `printenv` or `jq -n env` would disclose the inherited environment's secrets.
    # fmt: off
    SAFE_COMMANDS: ClassVar[frozenset[str]] = frozenset(
        {
            # Common read-only inspection commands. The obvious file-writing and program-running
            # forms (`sort -o`, `uniq IN OUT`, `sed -i`, `tree -o`, `rg --pre`, `rg --hostname-bin`,
            # `file -C`, `date -s`) are guarded below; sed scripts are allowlisted because their `e`
            # and `w` commands can sit anywhere.
            "ls", "cat", "head", "tail", "wc", "find", "grep", "egrep", "fgrep", "rg", "sort", "uniq",
            "sed", "tree", "cut", "tr", "nl", "comm", "column", "fold", "paste", "join", "echo", "printf", "pwd",
            "stat", "file", "basename", "dirname", "realpath", "readlink", "which", "type",
            "diff", "cmp", "date", "du", "df", "jq", "true", "test", "uname", "hostname",
            # Benign builtin the model routinely prefixes (cd changes the subshell dir only).
            "cd",
        }
    )
    SAFE_GIT_SUBCOMMANDS: ClassVar[frozenset[str]] = frozenset(
        {"status", "diff", "log", "show", "rev-parse", "ls-files", "grep", "blame", "describe",
         "shortlog", "cat-file", "ls-tree", "rev-list", "for-each-ref", "diff-tree"}
    )
    # Commands whose operands are data they print or name, never files they open.
    _DATA_ONLY_COMMANDS: ClassVar[frozenset[str]] = frozenset(
        {"echo", "printf", "basename", "dirname", "which", "type", "pwd", "true", "uname", "hostname", "tr"}
    )
    # Flags whose following value is data (a pattern, delimiter, date string or find expression),
    # not a path. Unmodeled numeric/enum values are harmless: they resolve inside the workspace.
    _DATA_VALUE_FLAGS: ClassVar[dict[str, frozenset[str]]] = {
        "grep": frozenset({"-e", "--regexp"}),
        "egrep": frozenset({"-e", "--regexp"}),
        "fgrep": frozenset({"-e", "--regexp"}),
        "rg": frozenset({"-e", "--regexp"}),
        "cut": frozenset({"-d", "--delimiter"}),
        "date": frozenset({"-d", "--date"}),
        "sort": frozenset({"-t", "--field-separator"}),
        "column": frozenset({"-s", "--separator", "-o", "--output-separator"}),
        "paste": frozenset({"-d", "--delimiters"}),
        "join": frozenset({"-t"}),
        "find": frozenset({"-name", "-iname", "-path", "-wholename", "-regex", "-iregex", "-lname", "-ilname",
                           "-printf", "-type", "-size", "-perm", "-maxdepth", "-mindepth"}),
    }
    # Flags whose following value names a file the command reads.
    _PATH_VALUE_FLAGS: ClassVar[dict[str, frozenset[str]]] = {
        "grep": frozenset({"-f", "--file"}),
        "egrep": frozenset({"-f", "--file"}),
        "fgrep": frozenset({"-f", "--file"}),
        "rg": frozenset({"-f", "--file"}),
        "date": frozenset({"-f", "--file", "-r", "--reference"}),
        "sort": frozenset({"--files0-from", "-T", "--temporary-directory"}),
        "file": frozenset({"-m", "--magic-file", "-f", "--files-from"}),
        "find": frozenset({"-newer", "-anewer", "-cnewer"}),
    }
    # fmt: on

    def needs_confirmation(self) -> bool:
        try:
            workdir = self.workdir()
            return not (self.session.in_cwd(workdir) and self.is_readonly(self.command(), workdir, self.session.cwd))
        except ToolError:
            return True

    @classmethod
    def is_readonly(cls, command: str, workdir: str, workspace: str) -> bool:
        """Conservatively classify a command as safe to auto-run. Bias hard toward False: a false
        'safe' would run a mutating command without consent, while a false 'unsafe' only costs a
        confirmation prompt. Rejects anything that can write, execute arbitrary code, background,
        expand a variable, or read outside the workspace."""
        command = command.strip()
        if not command:
            return False
        # Normalize away the ubiquitous harmless redirections — discarding output to /dev/null and
        # merging stderr/stdout — so the common `cmd 2>/dev/null` / `cmd >/dev/null 2>&1` forms are
        # not treated as file writes.
        scan = cls._DEV_NULL_REDIRECT_RE.sub(" ", command)
        scan = scan.replace("2>&1", " ").replace(">&2", " ")
        # Anything still redirecting to/from a real path, or substituting a command, can write or
        # run arbitrary code.
        if any(ch in scan for ch in (">", "<", "`")) or "$(" in scan:
            return False
        # An unquoted `$` expands a variable the shell inherited — `echo $API_KEY` would disclose a
        # secret without a prompt. Single-quoted `$` is literal (sed's `$p`, grep's `foo$` anchor).
        if cls._has_unquoted_dollar(scan):
            return False
        # Reject a lone background & (detaches a process); && and || are allowed sequence operators.
        if cls._BACKGROUND_AMP_RE.search(scan):
            return False
        # Split on every control operator (&& || | ; newline) and require EVERY stage to be a safe
        # read-only command — so `git log && rm x` is not auto-approved on the strength of `git log`.
        return all(cls._safe_segment(part, workdir, workspace) for part in cls._CONTROL_OPERATOR_RE.split(scan) if part.strip())

    @staticmethod
    def _has_unquoted_dollar(scan: str) -> bool:
        """Whether a `$` survives shell quoting: outside single quotes and unescaped it expands.
        Inside double quotes it still expands; a backslash escapes it anywhere but single quotes."""
        in_single = in_double = False
        index = 0
        while index < len(scan):
            char = scan[index]
            if char == "\\" and not in_single:
                index += 2
                continue
            if char == "'" and not in_double:
                in_single = not in_single
            elif char == '"' and not in_single:
                in_double = not in_double
            elif char == "$" and not in_single:
                return True
            index += 1
        return False

    @classmethod
    def _safe_segment(cls, segment: str, workdir: str, workspace: str) -> bool:
        try:
            tokens = shlex.split(segment)
        except ValueError:
            return False
        if not tokens:
            return False
        cmd = tokens[0]
        # Env assignments and wrapper commands can hide arbitrary execution — never auto-approve.
        # fmt: off
        if "=" in cmd or cmd in {"env", "sudo", "eval", "exec", "command", "xargs", "nohup", "time",
                                 "watch", "bash", "sh", "zsh", "tee", "awk", "python", "python3"}:
            return False
        # fmt: on
        if cmd == "git":
            if not cls._safe_git(tokens):
                return False
        elif cmd not in cls.SAFE_COMMANDS:
            return False
        # Flags/args that turn a read-only command into a writer or a program runner.
        if cmd == "find" and any(t in {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"} for t in tokens):
            return False
        if cmd == "sed":
            parsed = cls._sed_scripts_and_files(tokens)
            if parsed is None or not parsed[0] or not all(cls._SED_READONLY_SCRIPT_RE.fullmatch(script) for script in parsed[0]):
                return False
        if cmd == "rg" and any(t in {"--pre", "--hostname-bin"} or t.startswith(("--pre=", "--hostname-bin=")) for t in tokens):
            return False  # both run a program: --pre per searched file, --hostname-bin for the hostname
        if cmd == "file" and any(t in {"-C", "--compile"} or (t.startswith("-") and not t.startswith("--") and "C" in t[1:]) for t in tokens):
            return False  # `file -C -m FILE` writes the compiled magic to FILE.mgc
        if cmd == "tree" and any(t.startswith(("-o", "--output")) for t in tokens):
            return False  # `tree -o FILE` writes the listing to a file
        if cmd == "sort" and any(t.startswith(("-o", "--output", "--compress-program")) for t in tokens):
            return False  # `sort -o FILE` writes to a file; `--compress-program=CMD` runs CMD
        if cmd == "date" and any(
            t in {"-s", "--set"} or t.startswith("--set=") or (t.startswith("-") and not t.startswith("--") and "s" in t[1:]) for t in tokens
        ):
            return False  # `date -s` sets the system clock
        if cmd == "hostname" and any(
            not t.startswith("-")
            or t in {"-F", "--file", "-b", "--boot"}
            or t.startswith("--file=")
            or (t.startswith("-") and not t.startswith("--") and ("F" in t[1:] or "b" in t[1:]))
            for t in tokens[1:]
        ):
            return False  # an operand (or -F/-b) sets the hostname; only the read forms are safe
        if cmd == "jq" and any(re.search(r"\benv\b", t, re.IGNORECASE) for t in tokens[1:] if not t.startswith("-")):
            return False  # jq's `env`/`$ENV` builtins disclose the inherited environment
        # `uniq INPUT OUTPUT` writes the second file operand.
        if cmd == "uniq" and cls._uniq_writes(tokens):
            return False
        # Every file the command reads must stay inside the workspace — the Read tool's boundary.
        # `cat ~/.wizolt/secrets.toml` is read-only and still not the model's to read without a prompt.
        return all(cls._resolves_inside(path, workdir, workspace) for path in cls._path_operands(cmd, tokens))

    @classmethod
    def _path_operands(cls, cmd: str, tokens: list[str]) -> list[str]:
        """The tokens that name files the command will read. Patterns, scripts, delimiters and
        date strings are data, not paths; the common shapes are modeled so ordinary inspection
        stays prompt-free, and anything unmodeled is treated as a path (a false prompt is cheap)."""
        if cmd in cls._DATA_ONLY_COMMANDS:
            return []
        if cmd == "sed":
            parsed = cls._sed_scripts_and_files(tokens)
            return parsed[1] if parsed else []
        if cmd == "jq":
            return cls._jq_path_operands(tokens)
        if cmd == "git":
            index = 1
            while index < len(tokens) and tokens[index] == "--no-pager":
                index += 1
            sub = tokens[index] if index < len(tokens) else ""
            return cls._operand_paths("grep" if sub == "grep" else "_git", tokens[index + 1 :])
        return cls._operand_paths(cmd, tokens[1:])

    @classmethod
    def _operand_paths(cls, cmd: str, args: list[str]) -> list[str]:
        data_flags = cls._DATA_VALUE_FLAGS.get(cmd, frozenset())
        path_flags = cls._PATH_VALUE_FLAGS.get(cmd, frozenset())
        data_short = {f[1] for f in data_flags if len(f) == 2 and f.startswith("-")}
        path_short = {f[1] for f in path_flags if len(f) == 2 and f.startswith("-")}
        # grep/rg take the pattern as the first bare operand unless -e/-f supplied it.
        pattern_pending = cmd in {"grep", "egrep", "fgrep", "rg"}
        paths: list[str] = []
        rest = iter(args)
        for token in rest:
            if token == "--":
                paths.extend(rest)
                break
            if token in data_flags:
                next(rest, None)
                continue
            if token in path_flags:
                pattern_pending = False
                value = next(rest, None)
                if value is not None:
                    paths.append(value)
                continue
            if token.startswith("--") and "=" in token:
                flag, _, value = token.partition("=")
                if flag in data_flags:
                    continue
                if flag in path_flags:
                    pattern_pending = False
                # An unmodeled --flag=value is conservatively a path: its value is checked.
                paths.append(value)
                continue
            if token.startswith("-") and len(token) > 1:
                for position, char in enumerate(token[1:]):
                    if char in data_short:
                        break  # the attached remainder is data
                    if char in path_short:
                        pattern_pending = False
                        value = token[position + 2 :] or next(rest, None)
                        if value:
                            paths.append(value)
                        break
                continue
            if pattern_pending:
                pattern_pending = False
                continue
            paths.append(token)
        return paths

    @classmethod
    def _jq_path_operands(cls, tokens: list[str]) -> list[str]:
        """jq reads files only through -f/--rawfile/--slurpfile/-L and the operands after the
        program; --arg/--argjson values and --args/--jsonargs positionals are data."""
        paths: list[str] = []
        rest = iter(tokens[1:])
        program_seen = False
        data_mode = False
        for token in rest:
            if token in {"--args", "--jsonargs"}:
                data_mode = True
                continue
            if token in {"--arg", "--argjson"}:
                next(rest, None)
                next(rest, None)
                continue
            if token in {"--rawfile", "--slurpfile"}:
                next(rest, None)
                value = next(rest, None)
                if value is not None:
                    paths.append(value)
                continue
            if token in {"-f", "--from-file", "-L"}:
                value = next(rest, None)
                if value is not None:
                    paths.append(value)
                continue
            if token.startswith("--from-file="):
                paths.append(token.partition("=")[2])
                continue
            if token.startswith("-"):
                continue
            if data_mode or not program_seen:
                program_seen = True
                continue
            paths.append(token)
        return paths

    @staticmethod
    def _resolves_inside(token: str, workdir: str, workspace: str) -> bool:
        """Whether a path operand stays inside the workspace after expansion, like Read's boundary.
        Globs are expanded so `cat *` cannot follow a symlink out of the workspace unnoticed."""
        absolute = os.path.abspath(os.path.join(workdir, os.path.expanduser(token)))
        candidates = glob.glob(absolute) if any(ch in absolute for ch in "*?[") else []
        root = os.path.realpath(workspace)
        for candidate in candidates or [absolute]:
            try:
                if os.path.commonpath([root, os.path.realpath(candidate)]) != root:
                    return False
            except ValueError:
                return False
        return True

    @classmethod
    def _sed_scripts_and_files(cls, tokens: list[str]) -> tuple[list[str], list[str]] | None:
        # sed's `e` command and `s///e` flag run shell commands, and `w` writes files, anywhere in a
        # script. Rather than hunt for them, approve only scripts made of print/delete/quit and plain
        # `s///` commands; `-i`, `-f FILE`, and any option not listed here ask. Scripts and file
        # operands are returned separately so the boundary check reads files, not script text.
        scripts: list[str] = []
        operands: list[str] = []
        rest = iter(tokens[1:])
        for token in rest:
            if token.startswith("--expression="):
                scripts.append(token.partition("=")[2])
            elif token == "--expression":
                scripts.append(next(rest, ""))
            elif token.startswith("--"):
                if token not in cls._SED_LONG_FLAGS:
                    return None
            elif token.startswith("-") and len(token) > 1:
                flags, _, script = token[1:].partition("e")
                if not set(flags) <= cls._SED_SHORT_FLAGS:
                    return None
                if "e" in token[1:]:
                    scripts.append(script or next(rest, ""))
            else:
                operands.append(token)
        if not scripts and operands:
            return [operands[0]], operands[1:]
        return scripts, operands

    @staticmethod
    def _uniq_writes(tokens: list[str]) -> bool:
        # uniq writes only in the two-operand form `uniq [OPTS] INPUT OUTPUT`. Count positional
        # operands, skipping the numeric argument that follows a value-taking short flag.
        value_flags = {"-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"}
        operands = 0
        skip_next = False
        for token in tokens[1:]:
            if skip_next:
                skip_next = False
            elif token in value_flags:
                skip_next = True
            elif not token.startswith("-"):
                operands += 1
        return operands >= 2

    @classmethod
    def _safe_git(cls, tokens: list[str]) -> bool:
        index = 1
        while index < len(tokens) and tokens[index] == "--no-pager":
            index += 1
        if index >= len(tokens):
            return False
        sub = tokens[index]
        if sub not in cls.SAFE_GIT_SUBCOMMANDS:
            return False
        args = tokens[index + 1 :]
        # --ext-diff/--textconv run the configured external diff or textconv driver; a repository's
        # .gitattributes can route files through a driver the user already configured.
        if any(t in {"--output", "--ext-diff", "--textconv"} or t.startswith("--output=") for t in args):
            return False
        return not (sub == "grep" and any(t.startswith(("-O", "--open-files-in-pager")) for t in args))

    @classmethod
    def params_schema(cls) -> Json:
        # fmt: off
        return cls.object_schema({
            "command": {"type": "string", "minLength": 1, "pattern": "^[\\s\\S]*\\S[\\s\\S]*$", "description": "Bash program"},
            "workdir": {"type": "string", "description": "Directory to run in; defaults to the workspace"},
            "wait_seconds": {"type": "integer", "minimum": 1, "description": "Foreground wait before promotion. At or above the shell timeout, an unfinished command times out. Omit for the session default."},
        }, ["command"])
        # fmt: on

    @classmethod
    def payload_args(cls, payload: Json) -> ToolArgs:
        command = str(payload.get("command") or "")
        if not command.strip():
            raise ToolError("Bash command must be non-empty")
        workdir = str(payload.get("workdir") or "")
        if (wait := payload.get("wait_seconds")) is not None:
            return [command, workdir, cls.validate_wait(wait)]
        return [command, workdir] if workdir.strip() else [command]

    @staticmethod
    def validate_wait(value: object) -> int:
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ToolError("Bash wait_seconds must be a positive whole number")
        return value

    def command(self) -> str:
        # Stored calls and ToolScript positional calls use [command, workdir?, wait_seconds?].
        if not 1 <= len(self.args) <= 3 or not all(isinstance(arg, str) for arg in self.args[:2]):
            raise ToolError("Bash requires a command string and an optional workdir string and wait_seconds")
        if len(self.args) == 3:
            self.validate_wait(self.args[2])
        command = self.args[0]
        if not command.strip():
            raise ToolError("Bash command must be non-empty")
        return command

    def requested_workdir(self) -> str:
        return self.args[1] if len(self.args) > 1 else ""

    def workdir(self) -> str:
        """Resolve this call's directory without changing the session's working directory."""
        requested = self.requested_workdir()
        if not requested.strip():
            return self.session.cwd
        resolved = os.path.abspath(os.path.join(self.session.cwd, os.path.expanduser(requested)))
        if not os.path.isdir(resolved):
            what = "is not a directory" if os.path.exists(resolved) else "does not exist"
            raise ToolError(f"workdir {requested!r} {what} (resolved to {resolved}); relative paths are taken from the workspace")
        return resolved

    def short_args(self) -> list[str]:
        command = self.command()
        directory = self.requested_workdir()
        if directory.strip():
            return [f"in {json.dumps(directory, ensure_ascii=False)}", command]
        return [command]

    def approval_view(self) -> ApprovalView | None:
        command = self.command()
        directory = self.requested_workdir()
        if directory.strip():
            return ApprovalView("command", command, "bash", [("workdir", json.dumps(directory, ensure_ascii=False))])
        return None

    async def call(self) -> str:
        command = self.command()
        bash = shutil.which("bash") or "bash"
        proc = None
        self.started_at = time.monotonic()
        try:
            cwd = self.workdir()
            # Freeze before execution: the command may remove or rename its own directory.
            self.execution_workdir = cwd if self.requested_workdir().strip() else None
            # Keep a Popen handle because an auto-promoted command must outlive this event loop;
            # all potentially blocking pipe I/O below is event-loop driven.
            proc = subprocess.Popen(  # noqa: ASYNC220
                [bash, "-lc", command],
                cwd=cwd,
                env=session_environment(self.session),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            with self._process_lock:
                self._process = proc
            assert proc.stdout is not None and proc.stderr is not None
            return await self.stream_process(proc)
        finally:
            with self._process_lock:
                if self._process is proc:
                    self._process = None
            if self.live_output is not None:
                self.live_output("", "")

    async def stream_process(self, proc: subprocess.Popen[bytes]) -> str:
        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        # Per-stream incremental decoders so a multibyte UTF-8 character split across two 4096-byte
        # reads is decoded once it is complete, instead of being mangled into replacement chars.
        self._decoders = {"stdout": codecs.getincrementaldecoder("utf-8")("replace"), "stderr": codecs.getincrementaldecoder("utf-8")("replace")}
        stdout, stderr = proc.stdout, proc.stderr
        assert stdout is not None and stderr is not None
        loop = asyncio.get_running_loop()
        pipes: dict[str, Any] = {"stdout": stdout, "stderr": stderr}
        changed = asyncio.Event()

        def read_ready(stream: str) -> None:
            pipe = pipes.get(stream)
            if pipe is None:
                return
            try:
                data = os.read(pipe.fileno(), 4096)
            except BlockingIOError:
                return
            except OSError:
                data = b""
            eof = not data
            if eof:
                with contextlib.suppress(Exception):
                    loop.remove_reader(pipe.fileno())
                pipes.pop(stream, None)
                with contextlib.suppress(Exception):
                    pipe.close()
            text = self._decoders[stream].decode(data, final=eof)
            if text:
                (stdout_parts if stream == "stdout" else stderr_parts).append(text)
                if self.live_output is not None:
                    self.live_output(stream, text)
            changed.set()

        timed_out = False
        promoted = False
        started = time.monotonic()
        shell_deadline = started + self.session.settings.shell_timeout
        wait_budget = self.args[2] if len(self.args) == 3 else self.session.settings.bash_wait_timeout
        # Auto-promotion: if the command hasn't exited within bash_wait_timeout, hand the still-
        # running proc to the background jobs registry and return control to the model with a
        # partial-output payload. Disabled when the setting is 0 or the wait budget is already
        # >= shell_timeout (in which case we would kill on the same deadline anyway).
        promote_deadline = started + wait_budget if wait_budget and wait_budget < self.session.settings.shell_timeout else None
        try:
            for stream, pipe in pipes.items():
                os.set_blocking(pipe.fileno(), False)
                loop.add_reader(pipe.fileno(), read_ready, stream)
            while pipes or proc.poll() is None:
                now = time.monotonic()
                if promote_deadline is not None and now >= promote_deadline and proc.poll() is None:
                    # Detach the loop readers without closing their pipes. The persistent job's
                    # drainer takes over those same descriptors and can outlive this event loop.
                    pending = {stream: cast(bytes, self._decoders[stream].getstate()[0]) for stream in pipes}
                    for pipe in pipes.values():
                        loop.remove_reader(pipe.fileno())
                    promoted = True
                    return self.promote_to_job(proc, pipes, stdout_parts, stderr_parts, pending, wait_budget, started)
                remaining = shell_deadline - now
                if remaining <= 0:
                    timed_out = True
                    self.kill_process_group(proc)
                    # The normal loop keeps draining until both pipes reach EOF and poll() reaps
                    # the killed child. Disable the deadline so this branch runs only once.
                    shell_deadline = float("inf")
                    promote_deadline = None
                wait = min(0.2, remaining, promote_deadline - now if promote_deadline is not None else remaining)
                changed.clear()
                try:
                    await asyncio.wait_for(changed.wait(), timeout=max(0.0, wait))
                except TimeoutError:
                    pass
        except BaseException:
            self.kill_process_group(proc)
            while proc.poll() is None:
                await asyncio.sleep(0.01)
            raise
        finally:
            if not promoted:
                for pipe in pipes.values():
                    with contextlib.suppress(Exception):
                        loop.remove_reader(pipe.fileno())
                    with contextlib.suppress(Exception):
                        pipe.close()
        stdout, stderr = "".join(stdout_parts), "".join(stderr_parts)
        # exit_code feeds the activity receipt, so it records what the result boundary settled
        # on: a timed-out command never exited on its own and settles at the reported -1, not at
        # the signal number the kill produced.
        if timed_out:
            self.exit_code = -1
            stderr += ("\n" if stderr else "") + "timeout"
            return self.process_result("BashToolResult", -1, stdout, stderr, elapsed=self.elapsed())
        self.exit_code = proc.returncode or 0
        return self.process_result("BashToolResult", proc.returncode or 0, stdout, stderr, elapsed=self.elapsed())

    def promote_to_job(
        self,
        proc: subprocess.Popen[bytes],
        pipes: dict[str, Any],
        stdout_parts: list[str],
        stderr_parts: list[str],
        pending: dict[str, bytes],
        wait_budget: float,
        started: float,
    ) -> str:
        """Hand a live Bash process and its pipes to the persistent background-job registry."""
        self.session.job_counter += 1
        job_id = f"job.{self.session.job_counter}"
        partial_stdout = "".join(stdout_parts)
        partial_stderr = "".join(stderr_parts)
        buffer: list[str] = []
        buffer_lock = threading.Lock()
        job = BackgroundJob(
            id=job_id,
            command=self.command(),
            workdir=self.execution_workdir or "",
            process=proc,
            log_path="",
            started_at=self.started_at or started,
            stream_buffer=buffer,
            stream_lock=buffer_lock,
        )
        self.session.jobs[job_id] = job
        # Output already consumed by the event-loop readers belongs to the same job history as
        # bytes drained after promotion. Seed it before the drainer thread starts so Ctrl-O and
        # later Job calls do not begin halfway through the command.
        job.append_stream(partial_stdout)
        job.append_stream(partial_stderr)

        def drain_pipes() -> None:
            selector = selectors.DefaultSelector()
            decoders = {stream: codecs.getincrementaldecoder("utf-8")("replace") for stream in pipes}
            try:
                for stream, pipe in pipes.items():
                    selector.register(pipe, selectors.EVENT_READ, stream)
                while selector.get_map() and not job.stream_stop.is_set():
                    for key, _ in selector.select(timeout=0.1):
                        try:
                            data = os.read(cast(Any, key.fileobj).fileno(), 4096)
                        except OSError:
                            data = b""
                        eof = not data
                        stream = cast(str, key.data)
                        initial = pending.pop(stream, b"")
                        text = decoders[stream].decode(initial + data, final=eof)
                        if text:
                            job.append_stream(text)
                        if eof:
                            with contextlib.suppress(Exception):
                                selector.unregister(key.fileobj)
                            with contextlib.suppress(Exception):
                                cast(Any, key.fileobj).close()
            finally:
                for pipe in pipes.values():
                    with contextlib.suppress(Exception):
                        pipe.close()
                selector.close()

        # A promoted process intentionally outlives the turn and its event loop.
        # One daemon owns both pipes; ordinary foreground Bash execution creates no worker thread.
        job.stream_thread = threading.Thread(target=drain_pipes, daemon=True)
        job.stream_thread.start()
        # Leads with status, not wait: this note is read right after backgrounding handed control
        # back, and waiting is what gives it away again. Getting on with other work is the point.
        note = (
            f"backgrounded after {wait_budget:g}s; still running as {job_id}. "
            f'Keep working; check it later with Job(action="status"|"wait"|"kill", job="{job_id}").'
        )
        partial_stderr = partial_stderr + ("\n" if partial_stderr else "") + note
        return self.process_result("BashToolResult", -1, partial_stdout, partial_stderr, elapsed=self.elapsed())

    @staticmethod
    def kill_process_group(proc: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            with contextlib.suppress(OSError):
                proc.kill()


class JobTool(Tool):
    NAME = "Job"
    DESCRIPTION = "Start, inspect, wait for, list, kill, or write stdin to background shell jobs. Writing drives a REPL or answers a prompt across calls."
    MUTATES = True
    ACTIONS: ClassVar[tuple[str, ...]] = ("start", "status", "wait", "list", "kill", "write")
    # Atomic nonblocking writes either accept all input or reject it without a partial answer.
    # The actual byte limit is also bounded by the platform's PIPE_BUF.
    MAX_WRITE_BYTES: ClassVar[int] = 4096
    MAX_JOBS: ClassVar[int] = 8
    DEFAULT_LIMIT: ClassVar[int] = 4096
    # How long one wait may hold the agent. Backgrounding hands control back and waiting is the one
    # way to give it away again, so a wait always ends: at the model's timeout, at MAX_WAIT, or at
    # Ctrl-C. Keep every individual wait short; a still-running job remains addressable and can be
    # checked again later without parking the agent for minutes at a time.
    DEFAULT_WAIT: ClassVar[int] = 20
    MAX_WAIT: ClassVar[int] = 60
    POLL_INTERVAL: ClassVar[float] = 0.1
    # How often the job's log tail is streamed into the live preview while a wait polls. Aligned
    # with the preview's own TICK so the two repaint together; the poll slices stay finer because
    # only the interrupt response needs POLL_INTERVAL resolution.
    LIVE_INTERVAL: ClassVar[float] = 0.3
    live_output: Callable[[str, str], None] | None = None

    def __init__(self, session: Session, args: ToolArgs):
        super().__init__(session, args)
        self._interrupted = threading.Event()

    def request_stop(self) -> None:
        """Ctrl-C during a wait. This abandons the wait, not the job: the command keeps running and
        stays addressable through `Job`, which is the whole point of having backgrounded it."""
        self._interrupted.set()

    @classmethod
    def params_schema(cls) -> Json:
        # fmt: off
        return cls.object_schema({
            "action": {"type": "string", "enum": list(cls.ACTIONS)},
            "command": {"type": "string", "minLength": 1, "description": "Command to run for start"},
            "job": {"type": "string", "description": "Job id"},
            "stdin": {"type": "boolean", "description": "Open stdin on start so write can answer it"},
            "chars": {"type": "string", "description": "stdin text for write; end with a newline"},
            "timeout": {"type": "integer", "minimum": 0, "description": f"Wait seconds; default {cls.DEFAULT_WAIT}s, capped at {cls.MAX_WAIT}s"},
            "limit": {"type": "integer", "minimum": 1, "description": "Output character limit; default 4096"},
        }, ["action"])
        # fmt: on

    def payload(self) -> Json:
        return self.single_dict_arg("Job requires a single object argument")

    def resolved_action(self, payload: Json) -> str:
        action = str(payload.get("action") or "").strip()
        if action not in self.ACTIONS:
            raise ToolError(f"unknown action: {action!r}")
        return action

    def blocks_agent(self) -> bool:
        """A `wait`, or a `status` with a positive timeout: the two actions that hold the agent in
        _await_process. A malformed call blocks nothing -- it is rejected before it runs."""
        try:
            payload = self.payload()
            action = self.resolved_action(payload)
            timeout = self.requested_timeout(payload)
        except ToolError:
            return False
        return action == "wait" or (action == "status" and timeout > 0)

    def needs_confirmation(self) -> bool:
        # Answering a program's prompt can authorize the same side effects as starting it.
        return self.resolved_action(self.payload()) in {"start", "kill", "wait", "write"}

    def approval_view(self) -> ApprovalView | None:
        payload = self.payload()
        if self.resolved_action(payload) != "write":
            return None
        chars = payload.get("chars")
        if not isinstance(chars, str) or not chars:
            return None
        # Quote control characters so the approval shows exactly what will be sent.
        return ApprovalView("stdin", json.dumps(chars, ensure_ascii=False), "json", [("job", str(payload.get("job") or ""))])

    def short_args(self) -> list[str]:
        payload = self.payload()
        action = self.resolved_action(payload)
        if action == "start":
            return [str(payload.get("command") or "")]
        if action == "list":
            return ["list"]
        return [action, str(payload.get("job") or "")]

    @classmethod
    def log_lexer(cls, args: ToolArgs) -> str:
        payload = args[0] if len(args) == 1 and isinstance(args[0], dict) else {}
        return "bash" if payload.get("action") == "start" else cls.LOG_LEXER

    async def call(self) -> str:
        payload = self.payload()
        action = self.resolved_action(payload)
        if action == "start":
            return self._start(payload)
        if action == "status":
            return await self._status(payload)
        if action == "wait":
            return await self._wait(payload)
        if action == "list":
            return self._list()
        if action == "kill":
            return await self._kill(payload)
        if action == "write":
            return self._write(payload)
        raise ToolError(f"unhandled action: {action!r}")

    def _start(self, payload: Json) -> str:
        command = str(payload.get("command") or "").strip()
        if not command:
            raise ToolError("start requires a non-empty command")
        active = len(self.session.running_jobs())
        if active >= self.MAX_JOBS:
            raise ToolError(f"too many active jobs ({active}/{self.MAX_JOBS}); kill or wait for one first")
        self.session.job_counter += 1
        job_id = f"job.{self.session.job_counter}"
        # Redirect descriptors, not shell source: wrapping commands in `{ ...; }` breaks
        # trailing comments, semicolons and heredoc terminators. Both streams from every
        # stage still reach the log without a pipe that could fill while unattended.
        # `start_new_session` makes this shell its own process-group leader and the command inherits
        # that group, so killpg(pid) reaches the command and its children; running it directly (no
        # `exec`) keeps builtins like `cd` working.
        fd, log_path = tempfile.mkstemp(prefix=f"nc-{job_id}-", suffix=".log")
        try:
            with os.fdopen(fd, "wb") as log:
                proc = subprocess.Popen(
                    ["bash", "-lc", command],
                    cwd=self.session.cwd,
                    env=session_environment(self.session),
                    # Default EOF keeps unattended readers from waiting forever for an answer.
                    stdin=subprocess.PIPE if payload.get("stdin") else subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    bufsize=0,
                    start_new_session=True,
                )
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(log_path)
            raise
        if proc.stdin is not None:
            os.set_blocking(proc.stdin.fileno(), False)
        self.session.jobs[job_id] = BackgroundJob(id=job_id, command=command, process=proc, log_path=log_path, started_at=time.monotonic())
        return f"Started {job_id}: {command}"

    def _write(self, payload: Json) -> str:
        """Write one atomic answer; output remains available through status/wait."""
        job = self._resolve_job(payload)
        chars = payload.get("chars")
        if not isinstance(chars, str) or not chars:
            raise ToolError("write requires non-empty chars; use status to read output without writing")
        if job.status != "running":
            raise ToolError(f"{job.id} already exited with code {job.exit_code}; nothing reads its stdin")
        stream = job.process.stdin
        if stream is None or stream.closed:
            raise ToolError(f"{job.id} has no open stdin; start it with stdin=true to answer it")
        data = chars.encode()
        limit = min(self.MAX_WRITE_BYTES, os.fpathconf(stream.fileno(), "PC_PIPE_BUF"))
        if len(data) > limit:
            raise ToolError(f"chars is {len(data)} UTF-8 bytes; limit is {limit}; split the input into smaller writes")
        try:
            os.write(stream.fileno(), data)
        except BlockingIOError:
            raise ToolError(f"{job.id} stdin is full; nothing written. Check the job before retrying.") from None
        except (BrokenPipeError, OSError) as error:
            job.update_status()
            detail = f"exited with code {job.exit_code}" if job.status != "running" else "closed its stdin"
            raise ToolError(f"{job.id} {detail}; write failed ({error.__class__.__name__})") from None
        return f"Wrote {len(chars)} characters to {job.id} stdin"

    @staticmethod
    def requested_timeout(payload: Json) -> int:
        """The `timeout` the model asked for, 0 when it asked for none. A `status` waits only when
        this is positive; a `wait` always waits, falling back to DEFAULT_WAIT. Non-numeric text is
        rejected by name rather than raised as a bare int() ValueError the model has to decode."""
        raw = payload.get("timeout")
        try:
            return max(0, int(raw or 0))
        except (TypeError, ValueError):
            raise ToolError(f"timeout must be a whole number of seconds, got {raw!r}") from None

    def wait_budget(self, payload: Json) -> int:
        """The seconds one wait may hold the agent: what was asked for, clamped to MAX_WAIT, or
        DEFAULT_WAIT when nothing was asked for."""
        timeout = self.requested_timeout(payload)
        return self.DEFAULT_WAIT if timeout <= 0 else min(timeout, self.MAX_WAIT)

    async def _await_process(self, job: BackgroundJob, payload: Json) -> bool:
        """Wait for the job, in slices, so Ctrl-C lands within POLL_INTERVAL instead of after the
        whole budget. Returns whether the wait was interrupted. A single blocking process.wait()
        would be simpler but unreachable from the cancelling thread. While polling, the job's log
        tail is streamed into the live preview on LIVE_INTERVAL slices; the throttle keeps the
        disk re-read in `tail` from fighting the poll loop."""
        deadline = time.monotonic() + self.wait_budget(payload)
        baseline = ""
        last_stream = 0.0
        while job.process.poll() is None and time.monotonic() < deadline:
            if self._interrupted.is_set():
                break
            await asyncio.sleep(self.POLL_INTERVAL)
            if self.live_output is None or time.monotonic() - last_stream < self.LIVE_INTERVAL:
                continue
            last_stream = time.monotonic()
            # The tail is the diff source for the preview; 8000 matches BashLivePreview.MAX_CHARS.
            text = job.tail(8000)
            if text.startswith(baseline):
                if len(text) > len(baseline):
                    self.live_output("output", text[len(baseline) :])
                    baseline = text
            elif text:
                # The prefix relation broke: the log outgrew the tail window, so `...` shifted the
                # whole frame and the delta is not recoverable by prefix matching. Push the entire
                # visible tail -- the preview keeps only its own last MAX_CHARS, so the overlap
                # with what was already pushed falls off and the rolling window stays correct.
                self.live_output("output", text)
                baseline = text
        job.update_status()
        return self._interrupted.is_set()

    async def _status(self, payload: Json) -> str:
        try:
            job = self._resolve_job(payload)
            if not self.requested_timeout(payload):
                return self._format(job, payload)
            interrupted = await self._await_process(job, payload)
            return self._format(job, payload, waited=True, interrupted=interrupted)
        finally:
            # Close the live region on every exit path (done, budget exhausted, Ctrl-C, a ToolError
            # from _resolve_job): the runner has already started it, and leaving it open would leak
            # a preview that keeps ticking. A non-blocking status never opened it, so this is a no-op.
            if self.live_output is not None:
                self.live_output("", "")

    async def _wait(self, payload: Json) -> str:
        try:
            job = self._resolve_job(payload)
            interrupted = await self._await_process(job, payload)
            return self._format(job, payload, waited=True, interrupted=interrupted)
        finally:
            if self.live_output is not None:
                self.live_output("", "")

    def _list(self) -> str:
        if not self.session.jobs:
            return "No jobs."
        self.session.running_jobs()
        rows = []
        for job in self.session.jobs.values():
            exit_code = job.exit_code if job.status != "running" else "-"
            rows.append(f"| {job.id} | {job.status} | {exit_code} | {job.elapsed():.1f}s | {job.command[:60]} |")
        return "Jobs:\n| id | status | exit | elapsed | command |\n|---|---|---|---|---|\n" + "\n".join(rows)

    async def _kill(self, payload: Json) -> str:
        job = self._resolve_job(payload)
        # BackgroundJob intentionally owns a Popen handle that can outlive this event loop. Its
        # bounded TERM/wait/KILL sequence therefore uses the process API's synchronous wait on a
        # worker, while ordinary status/wait operations remain native coroutines. `run_blocking`
        # rather than `to_thread`: cancelling this call must not return while the escalation is
        # still mid-sequence, leaving a half-signalled process behind.
        await run_blocking(job.kill)
        return f"Killed {job.id} (status={job.status}, exit_code={job.exit_code})"

    def _resolve_job(self, payload: Json) -> BackgroundJob:
        job_id = BackgroundJob.normalize_id(payload.get("job"))
        if not job_id:
            raise ToolError("job id required")
        job = self.session.jobs.get(job_id)
        if job is None:
            raise ToolError(f"unknown job: {job_id!r}")
        job.update_status()
        return job

    def _format(self, job: BackgroundJob, payload: Json, *, waited: bool = False, interrupted: bool = False) -> str:
        limit = max(1, int(payload.get("limit") or self.DEFAULT_LIMIT))
        output = job.tail(limit)
        lines = [
            f"Job: {job.id}",
            f"Status: {job.status}",
            f"Command: {job.command}",
            f"Elapsed: {job.elapsed():.1f}s",
        ]
        if job.exit_code is not None:
            lines.append(f"Exit code: {job.exit_code}")
        if job.workdir:
            lines.append(f"Workdir: {json.dumps(job.workdir, ensure_ascii=False)}")
        if job.status == "running":
            # A wait that comes back while the job runs returns the same shape as one that comes
            # back because it finished. Without this the output below reads as the final result.
            # The reason names the wait that actually ran: none for a non-blocking status, and the
            # cap only when it cut a longer request short.
            if interrupted:
                reason = " (the user interrupted the wait)"
            elif not waited:
                reason = ""
            elif self.requested_timeout(payload) > self.MAX_WAIT:
                reason = f" (the wait ended at the {self.MAX_WAIT:g}s cap)"
            else:
                reason = f" (the {self.wait_budget(payload):g}s wait ended)"
            lines.append(f"Still running{reason}; any output above is partial. Do other work and check back, or wait again.")
        if output:
            lines.extend(["--- output ---", output])
        return "\n".join(lines)

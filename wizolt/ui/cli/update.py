"""wizolt update check: the background PyPI version probe and its cached status."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from packaging.version import Version

from wizolt.base import (
    HTTP_USER_AGENT,
    Text,
    WizoltError,
    __version__,
    run_blocking,
)


@dataclass
class UpdateStatus:
    latest: str = ""
    checking: bool = False
    error: str = ""

    def newer_than(self, current: str) -> bool:
        current_version = self.parse_version(current)
        latest_version = self.parse_version(self.latest)
        return current_version is not None and latest_version is not None and latest_version > current_version

    @staticmethod
    def parse_version(value: str) -> Version | None:
        """Use Python package ordering so an alpha can upgrade to its final release."""
        from packaging.version import InvalidVersion, Version

        try:
            return Version(value)
        except InvalidVersion:
            return None


class UpdateChecker:
    PYPI_URL = "https://pypi.org/pypi/wizolt/json"
    CACHE_FILE = "update.json"
    TIMEOUT = 5
    INTERVAL_SECONDS = 24 * 3600
    HEADERS: ClassVar[dict[str, str]] = {"Accept": "application/json", "User-Agent": HTTP_USER_AGENT}

    def __init__(self, data_dir: str, status: UpdateStatus):
        """Use the caller's resolved data directory and frontend-owned status."""
        self.status = status
        self.cache_path = os.path.join(data_dir, self.CACHE_FILE)

    def load_cached(self) -> bool:
        """Publish the cached version, and say whether a remote check is due.

        Split from `check` on purpose: this is small, local, bounded data the first status display
        needs, so startup reads it directly. Only the network half is scheduled, and only when the
        interval says it is due -- so a session opened twice in a minute makes no request at all."""

        cached_at, cached_latest = self._load()
        self.status.latest = cached_latest
        if self.status.checking or 0 <= time.time() - cached_at < self.INTERVAL_SECONDS:
            return False
        self.status.checking = True
        return True

    async def check(self) -> None:
        """Ask PyPI what the latest version is, and record the answer or why there is none.

        Every ending is contained here: an unreachable index, a proxy returning HTML, a timeout --
        none of them are the session's problem, and all of them leave a concise status behind. The
        status fields are written on the loop this coroutine runs on, never from a worker."""

        try:
            self.status.latest = await self.fetch_latest()
            self.status.error = ""
        except Exception as error:  # noqa: BLE001 - an expected maintenance failure; the status is the report.
            if isinstance(error, WizoltError):
                # An invalid or withdrawn release must not renew an old upgrade notice.
                self.status.latest = ""
            self.status.error = Text.clean(str(error))
        finally:
            self.status.checking = False

        # Cancellation during shutdown leaves the previous timestamp due for a retry.
        cache_path = self.cache_path
        latest = self.status.latest
        checked_at = time.time()
        await run_blocking(lambda: UpdateChecker._save(cache_path, latest, checked_at))

    def _load(self) -> tuple[float, str]:
        with contextlib.suppress(Exception):
            with open(self.cache_path, encoding="utf-8") as file:
                data = json.load(file)
            latest = data.get("latest")
            # A completed but failed first probe has a timestamp and no known version.
            if isinstance(latest, str) and (not latest or UpdateStatus.parse_version(latest) is not None):
                return float(data.get("checked_at") or 0), latest
        return 0.0, ""

    @staticmethod
    def _save(cache_path: str, latest: str, checked_at: float) -> None:
        with contextlib.suppress(Exception):
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "w", encoding="utf-8") as file:
                json.dump({"checked_at": checked_at, "latest": latest}, file)

    @staticmethod
    async def fetch_latest() -> str:
        """The PyPI probe, on the caller's loop. Cancelling it closes the client and the request."""
        import httpx2  # deferred import: the probe runs in the background, off the startup path

        # `async with`, which is how HTTPX documents the async client: the connection pool has to be
        # closed, and a cancellation here must not leave a socket to a finalizer. httpx2 rather
        # than httpx: it is the continuation of the same project, and it is already the client the
        # provider SDKs in this process speak, so the tree keeps one HTTP stack.
        async with httpx2.AsyncClient(timeout=UpdateChecker.TIMEOUT, headers=UpdateChecker.HEADERS) as client:
            response = await client.get(UpdateChecker.PYPI_URL)
            response.raise_for_status()
            return UpdateChecker.parse_latest(response.content)

    @staticmethod
    def fetch_latest_sync() -> str:
        """The same probe for `wizolt update`, which is a standalone synchronous command."""
        import httpx2  # deferred import: only the update command ever reaches this probe

        with httpx2.Client(timeout=UpdateChecker.TIMEOUT, headers=UpdateChecker.HEADERS) as client:
            response = client.get(UpdateChecker.PYPI_URL)
            response.raise_for_status()
            return UpdateChecker.parse_latest(response.content)

    @staticmethod
    def parse_latest(payload: bytes) -> str:
        """The version in a PyPI JSON body. Pure, so both transports agree on what is acceptable."""
        with contextlib.suppress(ValueError):
            data = json.loads(payload.decode("utf-8", "replace"))
            info = data.get("info") if isinstance(data, dict) else None
            if isinstance(info, dict) and not info.get("yanked"):
                version = info.get("version")
                if isinstance(version, str) and UpdateStatus.parse_version(version) is not None:
                    return version
        raise WizoltError("invalid PyPI version response")

    def status_line(self) -> str:
        update = self.status
        if update.checking:
            return "update: checking"
        if update.newer_than(__version__):
            return f"update: {__version__} -> {update.latest}"
        if update.error:
            return "update: error"
        return "update: current" if update.latest else "update: unknown"

    @staticmethod
    def upgrade_command() -> list[str]:
        """Best-effort package-manager command to upgrade wizolt, based on how it was installed."""
        # Match on sys.prefix, not realpath(sys.executable): in uv tool and pipx venvs,
        # bin/python is a symlink to the base interpreter, and realpath escapes the venv
        # that identifies the install source.
        prefix = sys.prefix.replace(os.sep, "/")
        if "/uv/tools/" in prefix:
            return ["uv", "tool", "upgrade", "wizolt"]
        if "/pipx/venvs/" in prefix:
            return ["pipx", "upgrade", "wizolt"]
        return [sys.executable, "-m", "pip", "install", "--upgrade", "wizolt"]

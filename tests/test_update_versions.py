"""Update notices and the daily PyPI check across sessions."""

import asyncio
import json
import time

import pytest

from wizolt.base import WizoltError
from wizolt.ui.cli.update import UpdateChecker, UpdateStatus


@pytest.mark.parametrize(("current", "latest", "newer"), [
    ("0.73.0a1", "0.73.0a2", True),
    ("0.73.0a1", "0.73.0", True),
    ("0.73.0rc1", "0.73.0", True),
    ("0.73.0", "0.73.0a1", False),
    ("0.73.0a1", "0.72.0", False),
    ("0.73.0a1", "0.73.0a1", False),
    ("0.73.0", "0.73.1", True),
    ("0.73.0", "0.74.0 garbage", False),
    ("invalid", "0.74.0", False),
])
def test_update_version_order(current, latest, newer):
    assert UpdateStatus(latest=latest).newer_than(current) is newer


def test_pypi_version_accepts_prereleases():
    assert UpdateChecker.parse_latest(b'{"info":{"version":"0.73.0a1"}}') == "0.73.0a1"


@pytest.mark.parametrize("info", [None, {"version": "0.73.0 garbage"}, {"version": "0.74.0", "yanked": True}])
def test_pypi_version_rejects_invalid_or_withdrawn_releases(info):
    with pytest.raises(WizoltError, match="invalid PyPI"):
        UpdateChecker.parse_latest(json.dumps({"info": info}).encode())


async def test_first_failed_check_still_observes_daily_interval(tmp_path, monkeypatch):
    async def offline():
        raise OSError("offline")

    monkeypatch.setattr(UpdateChecker, "fetch_latest", staticmethod(offline))
    checker = UpdateChecker(str(tmp_path), UpdateStatus())
    assert checker.load_cached()
    await checker.check()
    assert checker.status_line() == "update: error"

    reopened = UpdateChecker(str(tmp_path), UpdateStatus())
    assert not reopened.load_cached()
    assert reopened.status_line() == "update: unknown"
    tomorrow = time.time() + UpdateChecker.INTERVAL_SECONDS
    monkeypatch.setattr(time, "time", lambda: tomorrow)
    assert reopened.load_cached()


async def test_cancelled_check_keeps_previous_result_due_for_retry(tmp_path, monkeypatch):
    async def cancelled():
        raise asyncio.CancelledError

    monkeypatch.setattr(UpdateChecker, "fetch_latest", staticmethod(cancelled))
    (tmp_path / UpdateChecker.CACHE_FILE).write_text(json.dumps({"latest": "0.73.0", "checked_at": 1}))
    checker = UpdateChecker(str(tmp_path), UpdateStatus())
    assert checker.load_cached()
    with pytest.raises(asyncio.CancelledError):
        await checker.check()
    assert not checker.status.checking

    reopened = UpdateChecker(str(tmp_path), UpdateStatus())
    assert reopened.load_cached()
    assert reopened.status.latest == "0.73.0"


async def test_withdrawn_release_clears_previous_notice(tmp_path, monkeypatch):
    async def withdrawn():
        return UpdateChecker.parse_latest(b'{"info":{"version":"999.0","yanked":true}}')

    monkeypatch.setattr(UpdateChecker, "fetch_latest", staticmethod(withdrawn))
    (tmp_path / UpdateChecker.CACHE_FILE).write_text(json.dumps({"latest": "999.0", "checked_at": 1}))
    checker = UpdateChecker(str(tmp_path), UpdateStatus())
    assert checker.load_cached()
    await checker.check()
    assert checker.status_line() == "update: error"
    reopened = UpdateChecker(str(tmp_path), UpdateStatus())
    assert not reopened.load_cached()
    assert not reopened.status.latest


def test_future_cache_timestamp_does_not_block_checks(tmp_path):
    future = time.time() + 86400
    (tmp_path / UpdateChecker.CACHE_FILE).write_text(json.dumps({"latest": "0.73.0", "checked_at": future}))
    assert UpdateChecker(str(tmp_path), UpdateStatus()).load_cached()

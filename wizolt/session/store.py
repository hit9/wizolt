"""wizolt session store: where snapshots live on disk and how they are written.

File handling only -- paths, the append-only log, blob dedup, windowing, listing, GC. The schema
those lines carry belongs to `SessionSnapshotCodec` in codec.py, which this calls and never
reimplements.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import IO, TYPE_CHECKING, Any, BinaryIO, ClassVar, Literal, TextIO, overload

from wizolt.base import HISTORY_INDEX_ASSET, SESSION_EVENT_KEY, TOOL_OUTPUT_ASSET_SUFFIX, Json, WizoltError
from wizolt.image import IMAGE_REFS_KEY, ImageRef
from wizolt.session.codec import SessionSnapshotCodec
from wizolt.session.ownership import SessionLease, SessionOwnershipError, subagent_root_uid

if TYPE_CHECKING:
    from wizolt.config import Config, RuntimeSettings
    from wizolt.session import Session


CONTEXT_LAYOUT_VERSION = 2
# A ".image-*" staging file older than this is crash residue, not an in-flight write: the
# copy+replace window in ImageInputs._store is milliseconds, so GC may collect it (and clear
# the way for the assets directory's removal) without racing a real save.
IMAGE_STAGING_MAX_AGE = 60.0


@overload
def _private_open(path: str, mode: Literal["w"]) -> TextIO: ...
@overload
def _private_open(path: str, mode: Literal["a+b"]) -> BinaryIO: ...
def _private_open(path: str, mode: str) -> IO[Any]:
    """Open a session file owner-only (0600), tightening an existing file's mode too: transcripts
    can hold sensitive tool output, so on a shared host they are private like the ownership locks
    (design/SECURITY_AUDIT.md L3)."""
    flags = os.O_CREAT | (os.O_RDWR if "+" in mode else os.O_WRONLY)
    if "w" in mode:
        flags |= os.O_TRUNC
    elif "a" in mode:
        flags |= os.O_APPEND
    fd = os.open(path, flags, 0o600)
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, mode, encoding=None if mode.endswith("b") else "utf-8")


def local_timestamp(value: float | None = None) -> str:
    """A user-readable local wall-clock timestamp with its numeric UTC offset."""
    current = datetime.now().astimezone() if value is None else datetime.fromtimestamp(value).astimezone()
    return current.isoformat(timespec="seconds")


@dataclass(frozen=True)
class SessionEntry:
    """One stored session as a listing sees it: labels and facts, no conversation."""

    uid: str
    name: str
    opening: str
    rounds: int
    cwd: str
    updated_at: float
    path: str

    def matches(self, query: str) -> bool:
        needle = query.strip().lower()
        return bool(needle) and (self.uid.lower().startswith(needle) or needle in (self.name + " " + self.opening).lower())

    def label(self) -> str:
        return self.name or self.opening or self.uid


@dataclass(frozen=True)
class SnapshotWriteReceipt:
    """What one completed snapshot write reports back to the loop."""

    uid: str
    meta_written: bool


@dataclass(frozen=True)
class SnapshotWritePlan:
    """One snapshot write, frozen: every line already serialized, every path already resolved.

    The worker executes this and nothing else. It holds no reference to the `Session`, so the loop
    is free to keep accepting input while the write runs without any of it half-appearing in a
    record that was captured before it arrived."""

    uid: str
    log_path: str
    header_line: str  # "" on a delta save: the log already has its header
    blob_lines: tuple[str, ...]
    record_line: str
    meta_path: str  # "" when the listing sidecar is already current, or this session is unlisted
    meta_line: str
    latest_dir: str  # "" when this session must not claim the project's latest pointer
    assets_dir: str
    asset_refs: frozenset[str]
    # The files that existed in the assets directory when the plan was frozen. The write runs on a
    # worker while the loop keeps accepting input, so a file that arrives during the write is newer
    # than this plan and may only be judged by a later one; collecting it here would delete a
    # just-attached image the next reference set has not seen yet.
    asset_names: frozenset[str]
    # Installed by `SessionSnapshotStore.commit` once the write succeeds; never written by a worker.
    snapshot_saved: Json
    blobs_written: frozenset[str]
    meta_written: Json
    # The family identity this plan belongs to and the live capability that authorized it. Both are
    # transient: a plan retained after its runtime closed must not write, so `execute` revalidates.
    ownership_root: str = ""
    lease: SessionLease | None = None

    def execute(self) -> SnapshotWriteReceipt:
        """Write the log, the pointer, the sidecar, and collect assets. Runs on a worker.

        Append order is the format: the header opens the file, new blob lines precede the record
        that references them, and the record closes the write. A failure here leaves the markers
        alone, so the next save recomputes the same delta rather than skipping it. Ownership is
        checked here, on the executing side, so a plan cannot outlive the capability that made it."""

        if self.lease is None:
            raise SessionOwnershipError("snapshot write plan carries no session ownership")
        self.lease.assert_owned(self.ownership_root)
        self.lease.assert_owned(self.log_path)
        directory = os.path.dirname(self.log_path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(directory, 0o700)
        if self.header_line:
            with _private_open(self.log_path, "w") as file:
                file.write(self.header_line)
        with _private_open(self.log_path, "a+b") as file:
            # A failed append does not advance markers. Remove its uncommitted tail before
            # retrying, or the new JSON record would be glued to a partial previous record.
            end = file.tell()
            while end:
                start = max(0, end - 8192)
                file.seek(start)
                block = file.read(end - start)
                newline = block.rfind(b"\n")
                if newline >= 0:
                    file.truncate(start + newline + 1)
                    break
                end = start
            else:
                file.truncate(0)
            file.write(("".join(self.blob_lines) + self.record_line).encode("utf-8"))
        meta_written = False
        if self.latest_dir:
            # The log is committed. A discovery-cache failure must not make its append look
            # uncommitted: retrying the same delta would duplicate conversation messages.
            with contextlib.suppress(OSError), _private_open(os.path.join(self.latest_dir, "latest"), "w") as file:
                file.write(self.uid)
        if self.meta_line:
            with contextlib.suppress(OSError):
                with _private_open(self.meta_path, "w") as file:
                    file.write(self.meta_line)
                meta_written = True
        self._collect_assets()
        return SnapshotWriteReceipt(self.uid, meta_written)

    def _collect_assets(self) -> None:
        if not os.path.isdir(self.assets_dir):
            return
        with contextlib.suppress(OSError):
            for entry in os.scandir(self.assets_dir):
                if entry.name.startswith("."):
                    # ImageInputs._store stages uploads as ".image-*" (mkstemp in this dir) before
                    # os.replace; deleting one mid-flight breaks the rename, so a recent staging
                    # file is spared. One older than IMAGE_STAGING_MAX_AGE is crash residue -- the
                    # copy+replace window is milliseconds -- and is collected so it cannot pile up
                    # or block the assets directory's removal.
                    if entry.name.startswith(".image-") and entry.is_file() and time.time() - entry.stat().st_mtime > IMAGE_STAGING_MAX_AGE:
                        os.unlink(entry.path)
                    continue
                if entry.is_file() and entry.name in self.asset_names and entry.name not in self.asset_refs:
                    os.unlink(entry.path)
            if not any(os.scandir(self.assets_dir)):
                os.rmdir(self.assets_dir)


class SessionSnapshotStore:
    """Session logs live at `<data_dir>/projects/<project>/<uid>.jsonl`, one directory per working
    directory, each holding its own `latest` pointer. Sharding keeps a resume scoped to the project
    it belongs to and makes per-project listing and deletion a directory operation.

    Each log starts with a header line (`{"v": 2, "uid", "cwd", "created_at"}`) that gates the
    format version and makes a log self-describing when read by hand. The full snapshot is line 2;
    `blob` lines and deltas append from line 3."""

    # v3: source views (view.N) replaced content-hashed line anchors; older sessions are refused
    # because their assistant messages and tool results teach the removed anchor schema.
    FORMAT_VERSION: ClassVar[int] = 3
    PROJECTS_DIR: ClassVar[str] = "projects"
    META_SUFFIX: ClassVar[str] = ".meta.json"
    _SLUG_RE: ClassVar[re.Pattern] = re.compile(r"[^A-Za-z0-9._-]+")
    # A session preview reads only the tail of the log, starting from a small window and widening
    # it geometrically until it holds enough text or hits the budget: most sessions are fully
    # covered by the first small read, and only a log whose newest turns are megabytes of tool
    # output costs the bigger reads.
    TAIL_START: ClassVar[int] = 64 * 1024
    TAIL_BUDGET: ClassVar[int] = 8 * 1024 * 1024

    def __init__(self, session: Session):
        self.session = session

    def plan(self, *, allow_empty: bool = False) -> SnapshotWritePlan | None:
        """Freeze one save on the loop. None when there is nothing worth writing yet.

        Everything the write needs is serialized here -- the lines, the paths, the asset-reference
        set, and the markers the session will carry afterwards -- so the worker never dereferences
        the live session. That matters because the loop is free to accept queued input while the
        write runs: whatever arrives is newer than the captured marker and lands in the next delta,
        rather than half-appearing in this one."""

        session = self.session
        if not allow_empty and not session._snapshot_saved and not SessionSnapshotCodec.has_content(session):
            return None
        lease = session.assert_ownership()
        blobs: dict[str, str] = {}
        marker = SessionSnapshotCodec.marker(session)
        if not session._snapshot_saved:
            header_line = self._jsonl(self.header(session))
            record = SessionSnapshotCodec.snapshot(session, blobs)
        else:
            header_line = ""
            record = SessionSnapshotCodec.delta(session, session._snapshot_saved, blobs, current=marker)
        new_blobs = {ref: text for ref, text in blobs.items() if ref not in session._blobs_written}
        assets_dir = session.images.assets_dir()
        asset_names: frozenset[str] = frozenset()
        with contextlib.suppress(OSError):
            if os.path.isdir(assets_dir):
                # Frozen with the reference set: only what is on disk now may be collected by this
                # write. An image the loop accepts while the worker runs is not in this snapshot and
                # is not this write's to judge.
                asset_names = frozenset(entry.name for entry in os.scandir(assets_dir) if entry.is_file())
        meta_line, meta_path, meta = "", "", session._meta_written
        latest_dir = ""
        if session.listed:
            # Workers never claim the latest pointer: `-c` must keep landing on the parent session.
            latest_dir = self.project_dir(session.config.data_dir, session.cwd)
            meta = self._meta(session)
            if meta != session._meta_written:
                meta_line = self._jsonl(meta)
                meta_path = self.meta_path(session.config.data_dir, session.cwd, session.uid)
        return SnapshotWritePlan(
            uid=session.uid,
            log_path=self.session_path(session.config.data_dir, session.cwd, session.uid),
            header_line=header_line,
            blob_lines=tuple(self._jsonl({"blob": ref, "text": text}) for ref, text in new_blobs.items()),
            record_line=self._jsonl(record),
            meta_path=meta_path,
            meta_line=meta_line,
            latest_dir=latest_dir,
            assets_dir=assets_dir,
            asset_refs=frozenset(self._asset_refs(session)),
            asset_names=asset_names,
            snapshot_saved=marker,
            blobs_written=frozenset(session._blobs_written | new_blobs.keys()),
            meta_written=meta,
            ownership_root=session.ownership_root_path(),
            lease=lease,
        )

    def commit(self, plan: SnapshotWritePlan, receipt: SnapshotWriteReceipt) -> None:
        """Install exactly the markers this write captured. Runs on the loop, bounded, no I/O.

        Exactly the captured ones, not the current state: session mutations that happened while the
        worker ran are newer than this marker by construction, so they are still pending and the
        next delta carries them."""

        session = self.session
        session._snapshot_saved = plan.snapshot_saved
        session._blobs_written = set(plan.blobs_written)
        if receipt.meta_written:
            session._meta_written = plan.meta_written

    @classmethod
    def _meta(cls, session: Session) -> Json:
        """What a listing shows, kept beside the log so browsing sessions never parses one.

        The log stays the source of truth; this is a cache of values derived from it, rewritten only
        when one of them changes. A missing or unreadable file costs a listing its labels for that
        session and nothing else, which is why it is never read back into a resumed session.
        """
        return {
            "name": session.name,
            "opening": session.clip_name(session.opening_text()),
            "rounds": session.state.round_count,
            "cwd": session.cwd,
        }

    @staticmethod
    def _asset_refs(session: Session) -> set[str]:
        refs: set[str] = set()
        for message in SessionSnapshotCodec.snapshot_messages(session):
            raw_images = message.get(IMAGE_REFS_KEY)
            if not isinstance(raw_images, list):
                continue
            refs.update(image.ref for raw in raw_images if (image := ImageRef.from_json(raw)) is not None)
        refs.update(image.ref for item in session.pending_user_inputs for image in item.images)
        refs.update(session.images.retained_refs)
        # Images are not the only thing in here: ContextManager.materialize_output writes a
        # truncated tool result's full text as "<key>.txt", and the marker in the conversation
        # promises that path. Retain one for as long as its tool result is retained, so the two
        # expire together and the promise is never left pointing at a deleted file.
        refs.update(key + TOOL_OUTPUT_ASSET_SUFFIX for key in session.tool_results)
        # Compacted-history exports live in the same directory. `history.md` is the append-only
        # index and is kept for the session's whole life; each `history.N.md` is kept only while its
        # segment is, so a segment dropped by the retention bound takes its export with it.
        refs.add(HISTORY_INDEX_ASSET)
        refs.update(name for segment in session.history if (name := segment.export_name))
        return refs

    @staticmethod
    def _jsonl(data: Json) -> str:
        return json.dumps(data, ensure_ascii=False) + "\n"

    @classmethod
    def header(cls, session: Session) -> Json:
        return {"v": cls.FORMAT_VERSION, "uid": session.uid, "cwd": session.cwd, "created_at": session.created_at}

    @classmethod
    def project_slug(cls, cwd: str) -> str:
        """Readable basename plus a hash of the real path: browsable, and still unique across
        same-named directories."""
        real = os.path.realpath(cwd)
        name = SessionSnapshotStore._SLUG_RE.sub("-", os.path.basename(real)).strip("-") or "root"
        return name + "-" + hashlib.sha256(real.encode("utf-8")).hexdigest()[:10]

    @classmethod
    def project_dir(cls, data_dir: str, cwd: str) -> str:
        return cls.path_for(data_dir, cls.PROJECTS_DIR, cls.project_slug(cwd))

    @classmethod
    def session_path(cls, data_dir: str, cwd: str, uid: str) -> str:
        return os.path.join(cls.project_dir(data_dir, cwd), uid + ".jsonl")

    @classmethod
    def meta_path(cls, data_dir: str, cwd: str, uid: str) -> str:
        return os.path.join(cls.project_dir(data_dir, cwd), uid + cls.META_SUFFIX)

    @classmethod
    def read_meta(cls, directory: str, uid: str) -> Json:
        try:
            with open(os.path.join(directory, uid + cls.META_SUFFIX), encoding="utf-8") as file:
                data = json.loads(file.read())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @classmethod
    def delete_session(cls, data_dir: str, uid: str) -> bool:
        """Remove a root and its child snapshots under the same lease used by writable resume."""
        if not uid or os.path.basename(uid) != uid or subagent_root_uid(uid) != uid:
            return False
        path = cls.find_session_path(data_dir, uid)
        if not path:
            return False
        directory = os.path.dirname(path)
        with contextlib.closing(SessionLease.acquire(data_dir, path)):
            if not os.path.isfile(path):
                return False
            # Remove the root last so a partial deletion can be retried by its public ID.
            for name in os.listdir(directory):
                child = name.removesuffix(".jsonl")
                if name.endswith(".jsonl") and child != uid and subagent_root_uid(child) == uid:
                    cls._remove_snapshot(directory, child)
            cls._remove_snapshot(directory, uid)
        # latest_uid already falls back to the newest surviving log for a stale pointer.
        cls.prune_empty(directory)
        return True

    @classmethod
    def _remove_snapshot(cls, directory: str, uid: str) -> None:
        cls._remove_sidecars(directory, uid)
        os.unlink(os.path.join(directory, uid + ".jsonl"))

    @classmethod
    def _remove_sidecars(cls, directory: str, uid: str) -> None:
        # Best-effort, like expiry cleanup: a corrupt assets directory or an unreadable sidecar
        # must not keep the snapshot itself from being removed.
        with contextlib.suppress(OSError):
            shutil.rmtree(os.path.join(directory, uid + ".assets"))
        for suffix in (cls.META_SUFFIX, ".history"):
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(directory, uid + suffix))

    @classmethod
    def list_sessions(cls, data_dir: str, cwd: str = "", *, all_projects: bool = False) -> list[SessionEntry]:
        """Every stored session, newest first, without opening a single log.

        One directory scan plus one small sidecar read per session. A session whose sidecar is
        missing still lists — under its uid — because the log on disk is what makes it real.
        """
        directories = cls.project_dirs(data_dir) if all_projects else [cls.project_dir(data_dir, cwd)]
        entries: list[SessionEntry] = []
        for directory in directories:
            try:
                found = list(os.scandir(directory))
            except OSError:
                continue
            for entry in found:
                if not entry.name.endswith(".jsonl") or not entry.is_file():
                    continue
                uid = entry.name[:-6]
                if subagent_root_uid(uid) != uid:
                    # Worker sessions are subordinates, not resumable sessions: hidden from listings.
                    continue
                meta = cls.read_meta(directory, uid)
                try:
                    rounds = int(meta.get("rounds") or 0)
                except (TypeError, ValueError):
                    # A sidecar is a cache, never the record; a malformed one loses its turn count,
                    # not the whole listing (str() already shields the text fields above).
                    rounds = 0
                with contextlib.suppress(OSError):
                    entries.append(
                        SessionEntry(
                            uid=uid,
                            name=str(meta.get("name") or ""),
                            opening=str(meta.get("opening") or ""),
                            rounds=rounds,
                            cwd=str(meta.get("cwd") or ""),
                            updated_at=entry.stat().st_mtime,
                            path=entry.path,
                        )
                    )
        return sorted(entries, key=lambda item: item.updated_at, reverse=True)

    @classmethod
    def search_sessions(cls, query: str, data_dir: str, cwd: str = "") -> list[SessionEntry]:
        """Sessions matching a uid prefix or a word in the name, this project before the rest.

        Searching only the current project would hide the session the user means whenever they have
        moved directories, so a miss here widens rather than fails.
        """
        matches = [entry for entry in cls.list_sessions(data_dir, cwd) if entry.matches(query)]
        if matches:
            return matches
        # Widen only on a miss: the tuple form scanned every project even when this one matched.
        return [entry for entry in cls.list_sessions(data_dir, all_projects=True) if entry.matches(query)]

    @classmethod
    def project_dirs(cls, data_dir: str) -> list[str]:
        try:
            return [entry.path for entry in os.scandir(cls.path_for(data_dir, cls.PROJECTS_DIR)) if entry.is_dir()]
        except OSError:
            return []

    @classmethod
    def find_session_path(cls, data_dir: str, uid: str) -> str:
        """Locate a session by UID alone. Projects are few, so a scan beats an index file that can
        drift out of sync with the directories it describes."""
        for directory in cls.project_dirs(data_dir):
            path = os.path.join(directory, uid + ".jsonl")
            if os.path.isfile(path):
                return path
        return ""

    @classmethod
    def clean_expired(cls, data_dir: str, current_uid: str, days: int) -> int:
        if days <= 0:
            SessionLease.reclaim_unused(data_dir)
            return 0
        cutoff = time.time() - days * 86400
        removed = 0
        for directory in cls.project_dirs(data_dir):
            try:
                entries = list(os.scandir(directory))
            except OSError:
                continue
            families: dict[str, list[os.DirEntry[str]]] = {}
            for entry in entries:
                if not entry.name.endswith(".jsonl") or not entry.is_file():
                    continue
                uid = entry.name[:-6]
                families.setdefault(subagent_root_uid(uid), []).append(entry)
            stale_latest = False
            for parent_uid, members in families.items():
                # An idle but live session is protected even when its log looks old, so the family
                # lease is taken before anything is removed and eligibility is re-read under it.
                if parent_uid == current_uid:
                    continue
                parent_path = os.path.join(directory, parent_uid + ".jsonl")
                try:
                    lease = SessionLease.acquire(data_dir, parent_path)
                except WizoltError:
                    continue
                try:
                    parent_exists = os.path.isfile(parent_path)
                    parent_expired = False
                    if parent_exists:
                        with contextlib.suppress(OSError):
                            parent_expired = os.stat(parent_path).st_mtime < cutoff
                    for entry in members:
                        uid = entry.name[:-6]
                        try:
                            # A child outlives its root only by accident: once the root log is
                            # gone the child is an orphan and expires even if its own mtime is fresh.
                            if subagent_root_uid(uid) != uid:
                                expired = not parent_exists or parent_expired
                            else:
                                expired = parent_expired
                            if not expired:
                                continue
                            os.unlink(entry.path)
                            cls._remove_sidecars(directory, uid)
                            removed += 1
                            stale_latest = stale_latest or cls.read_latest(directory) == uid
                        except OSError:
                            continue
                finally:
                    # Release before the sweep; it only reclaims locks without a live owner.
                    lease.close()
            if stale_latest:
                cls.clear_latest_dir(directory)
            cls.prune_empty(directory)
        SessionLease.reclaim_unused(data_dir)
        return removed

    @classmethod
    def prune_empty(cls, directory: str) -> None:
        """Drop a project directory once its last session expires, so the store does not accumulate
        an entry for every directory wizolt was ever started in."""
        with contextlib.suppress(OSError):
            if not any(entry.name.endswith(".jsonl") for entry in os.scandir(directory)):
                cls.clear_latest_dir(directory)
                os.rmdir(directory)

    @classmethod
    def read_latest(cls, directory: str) -> str:
        try:
            with open(os.path.join(directory, "latest"), encoding="utf-8") as file:
                return file.read().strip()
        except OSError:
            return ""

    @classmethod
    def latest_uid(cls, data_dir: str, cwd: str) -> str:
        """The most recent session for `cwd`. A single pointer read: no directory scan, and a
        resume can never cross into another project."""
        directory = cls.project_dir(data_dir, cwd)
        uid = cls.read_latest(directory)
        if uid and subagent_root_uid(uid) == uid and os.path.isfile(os.path.join(directory, uid + ".jsonl")):
            return uid
        return cls.newest_uid(directory)

    @classmethod
    def newest_uid(cls, directory: str) -> str:
        """Fallback for a missing or stale pointer: newest log in the project by mtime."""
        try:
            entries = [
                entry
                for entry in os.scandir(directory)
                if entry.name.endswith(".jsonl")
                and entry.is_file()
                and not entry.name.endswith(".w.jsonl")
                and subagent_root_uid(entry.name[:-6]) == entry.name[:-6]
            ]
        except OSError:
            return ""
        newest = max(entries, key=lambda entry: entry.stat().st_mtime, default=None)
        return newest.name[:-6] if newest else ""

    @classmethod
    def clear_latest_dir(cls, directory: str) -> None:
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(directory, "latest"))

    @classmethod
    def settle_interrupted_operations(cls, session: Session) -> str:
        """Settle receipts a crash left undelivered, and tell the model once; never retry them.

        A started core may or may not have run before the process died: it becomes ``unknown``.
        Its result never reached the model, because the crash also lost that turn's tool batch.
        """
        rows = []
        for receipt in session.operation_receipts:
            if receipt.delivered:
                continue
            if receipt.core == "started":
                receipt.core = "unknown"
            receipt.delivered = True
            result = f", result {receipt.actual}" if receipt.actual else ""
            rows.append(f"- {receipt.operation} {receipt.target} {receipt.effective or receipt.original}: outcome {receipt.core}{result}")
        if not rows:
            return ""
        return "\n".join(
            [
                '<session_event type="interrupted_operations">',
                "wizolt stopped while these plugin-intercepted operations were in progress. They are not retried;",
                "check their effects before repeating any of them.",
                *rows,
                "</session_event>",
            ]
        )

    @classmethod
    def resolve_path(cls, uid: str, data_dir: str, cwd: str, *, project_only: bool) -> str:
        """Resolve an exact project ID or an interactive search to its concrete log."""
        resolved = uid if project_only else cls.resolve_uid(uid, data_dir, cwd)
        if resolved and os.path.basename(resolved) == resolved:
            local = cls.session_path(data_dir, cwd, resolved)
            if os.path.isfile(local):
                return local
        if project_only or uid in {"latest", "last"}:
            raise WizoltError(f"Unknown session for this working directory: {uid}")
        path = cls.find_session_path(data_dir, resolved)
        if not path:
            raise WizoltError(f"Session snapshot not found: {resolved} under {cls.path_for(data_dir, cls.PROJECTS_DIR)}")
        return path

    @classmethod
    def load(cls, uid: str, config: Config, settings: RuntimeSettings, cwd: str = "", *, project_only: bool = False) -> Session:
        """Read an inspection snapshot. Use agent.lifecycle.load_session for writable resume."""
        cwd = cwd or os.getcwd()
        path = cls.resolve_path(uid, config.data_dir, cwd, project_only=project_only)
        return cls.load_path(path, config, settings, cwd)

    @classmethod
    def load_path(cls, path: str, config: Config, settings: RuntimeSettings, cwd: str) -> Session:
        """Decode this exact log. Writable callers hold its family lease throughout the read."""
        from wizolt.session import QueuedInput, Session, local_timestamp

        uid = os.path.basename(path).removesuffix(".jsonl")
        data, blobs, header = cls.read_merged(path)
        messages = SessionSnapshotCodec.persistable_messages(data.get("messages", []))
        tool_records = SessionSnapshotCodec.tool_records(data.get("tool_records", []))
        turn_diffs = SessionSnapshotCodec.turn_diffs(data.get("turn_diffs", []))
        source_views = SessionSnapshotCodec.source_views(data.get("source_views", []), blobs)
        raw_transcript_messages = data.get("transcript_messages", [])
        raw_active_transcript_messages = data.get("active_transcript_messages", [])
        has_transcript = any(key in data for key in ("transcript_messages", "active_transcript_messages", "transcript_turn_diffs", "transcript_sync"))
        if has_transcript:
            committed_transcript_messages = SessionSnapshotCodec.transcript_messages(raw_transcript_messages)
            active_transcript_messages = SessionSnapshotCodec.transcript_messages(raw_active_transcript_messages)
            transcript_messages = [*committed_transcript_messages, *active_transcript_messages]
            # Read-only bridge for the first transcript snapshot shape; new semantic tool events
            # carry their own call id/status/key and never write this duplicate metadata.
            transcript_tool_records = SessionSnapshotCodec.tool_records(data.get("transcript_tool_records", []))
            transcript_turn_diffs = SessionSnapshotCodec.turn_diffs(data.get("transcript_turn_diffs", []))
        else:
            # Older snapshots used model context as their only transcript. Preserve what still
            # exists there; conversation already removed by an old compaction cannot be recovered.
            committed_transcript_messages = []
            active_transcript_messages = []
            transcript_messages = SessionSnapshotCodec.transcript_messages(messages)
            transcript_tool_records = list(tool_records)
            transcript_turn_diffs = list(turn_diffs)
        raw_created_at = data.get("created_at", header.get("created_at"))
        if isinstance(raw_created_at, (int, float)):
            created_at = local_timestamp(float(raw_created_at))
        elif isinstance(raw_created_at, str) and raw_created_at.strip():
            created_at = raw_created_at.strip()
        else:
            created_at = local_timestamp()
        max_source_view_number = max((int(view.key.split(".", 1)[1]) for view in source_views), default=0)
        session = Session(
            cwd=data.get("cwd", cwd),
            config=config,
            settings=settings,
            provider_overrides=data.get("provider_overrides") or {},
            agent_name=str(data.get("agent_name", "main")),
            agent_parent=str(data.get("agent_parent", "")),
            subagent_entries=SessionSnapshotCodec.subagent_entries(data.get("subagent_entries") or []),
            active_skills=[name for name in data.get("active_skills") or [] if isinstance(name, str)],
            messages=messages,
            transcript_messages=transcript_messages,
            state=SessionSnapshotCodec.agent_state(data.get("state", {})),
            usage=SessionSnapshotCodec.model_usage(data.get("usage", {})),
            compaction_usage=SessionSnapshotCodec.model_usage(data.get("compaction_usage", {})),
            tool_counter=data.get("tool_counter", 0),
            tool_results={record.key: record.output for record in tool_records},
            tool_records=tool_records,
            transcript_tool_records=transcript_tool_records,
            tool_errors=SessionSnapshotCodec.tool_errors(data.get("tool_errors", [])),
            operation_receipts=SessionSnapshotCodec.operation_receipts(data.get("operation_receipts", [])),
            recent_commands=data.get("recent_commands", [])[-10:],
            context_compact_requested=bool(data.get("context_compact_requested", False)),
            turn_diffs=turn_diffs,
            transcript_turn_diffs=transcript_turn_diffs,
            transcript_incomplete=bool(data.get("_transcript_incomplete")),
            history=SessionSnapshotCodec.history(data.get("history", []), blobs),
            source_views={view.key: view for view in source_views},
            # The counter is durable independently of the live view set. Compaction may prune the
            # highest (or every) view before a restart; deriving the next id only from survivors
            # would then reuse an expired public id for different evidence.
            source_view_counter=max(int(data.get("source_view_counter", 0) or 0), max_source_view_number),
            pending_user_inputs=[item for value in data.get("pending_user_inputs", []) if (item := QueuedInput.from_json(value)) is not None],
            uid=data.get("uid", uid),
            resumed=True,
            created_at=created_at,
            context_layout_version=int(data.get("context_layout_version", 1) or 1),
        )
        # Mark the loaded prefix before appending durable lifecycle/checkpoint events, so the next
        # snapshot writes them as an append-only delta.
        session._snapshot_saved = SessionSnapshotCodec.marker(session)
        # Active transcript data is flattened into committed memory on load. Keep the marker at
        # the on-disk boundary so the next save appends that partial turn once, then clears active.
        session._snapshot_saved.update(
            {
                "transcript_messages_len": len(committed_transcript_messages),
                "transcript_messages_tail_digest": SessionSnapshotCodec.tail_digest(committed_transcript_messages),
                "active_transcript_messages_digest": SessionSnapshotCodec.digest(active_transcript_messages),
            }
        )
        if not has_transcript:
            session._snapshot_saved.update(
                {
                    "transcript_messages_len": 0,
                    "transcript_messages_tail_digest": SessionSnapshotCodec.digest(None),
                    "transcript_turn_diffs_len": 0,
                    "transcript_turn_diffs_tail_digest": SessionSnapshotCodec.digest(None),
                }
            )
        if session.context_layout_version < CONTEXT_LAYOUT_VERSION:
            if session.state.goal or session.state.plan or session.state.known or session.state.check or session.state.summary:
                session.messages.append(session.state_checkpoint_event())
            session.context_layout_version = CONTEXT_LAYOUT_VERSION
        if notice := cls.settle_interrupted_operations(session):
            session.messages.append({"role": "user", "content": notice, SESSION_EVENT_KEY: "interrupted_operations"})
        resumed_at = local_timestamp()
        session.messages.append(
            {
                "role": "user",
                "content": f'<session_event type="resumed" at="{resumed_at}" />',
                SESSION_EVENT_KEY: "resumed",
            }
        )
        session._blobs_written = set(blobs)
        session._snapshot_path = path
        # Raw decoding is inspection, not writable resume. A caller must attach an already-held
        # lease (or borrow its parent's) rather than acquire later against a stale baseline.
        session._ownership_released = True
        return session

    @classmethod
    def resolve_uid(cls, uid: str, data_dir: str, cwd: str) -> str:
        """`latest`/`last` mean the latest session *in this project*, never one from elsewhere.

        Anything else is a uid, or failing that a search: nobody retypes a uid they can describe.
        An ambiguous search names its candidates rather than picking one of them.
        """
        if uid in {"latest", "last"}:
            resolved = cls.latest_uid(data_dir, cwd)
            if not resolved:
                raise WizoltError(f"No previous session for this project: {cwd}")
            return resolved
        if cls.find_session_path(data_dir, uid):
            return uid
        matches = cls.search_sessions(uid, data_dir, cwd)
        if len(matches) == 1:
            return matches[0].uid
        if matches:
            listed = "\n".join(f"  {entry.uid}  {entry.label()}" for entry in matches[:5])
            more = f"\n  ... and {len(matches) - 5} more" if len(matches) > 5 else ""
            raise WizoltError(f"{len(matches)} sessions match {uid!r}:\n{listed}{more}")
        return uid

    @classmethod
    def read_merged(cls, path: str) -> tuple[Json, dict[str, str], Json]:
        merged: Json | None = None
        blobs: dict[str, str] = {}
        header: Json = {}
        transcript_sync_seen = False
        transcript_incomplete = False
        with open(path, encoding="utf-8") as file:
            for index, raw_line in enumerate(file):
                torn = not raw_line.endswith("\n")  # a committed record always ends with a newline
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    if torn:
                        # A torn record (a crash or a full disk mid-append) was never committed:
                        # the write markers do not advance on a failed append, and the next save
                        # appends the same record again -- it merges there. Skip the fragment
                        # instead of failing every later read of the log.
                        continue
                    if index == 0:
                        raise WizoltError(f"Corrupt session file header: {path}") from None
                    raise
                if not isinstance(parsed, dict):
                    if index == 0:
                        raise WizoltError(f"Corrupt session file header: {path}")
                    if torn:
                        continue
                    raise ValueError(f"corrupt session record in {path}: not a JSON object")
                if index == 0:
                    cls.check_header(parsed, path)
                    header = parsed
                elif "blob" in parsed:
                    blobs[parsed["blob"]] = parsed.get("text", "")
                elif merged is None:
                    merged = parsed
                    transcript_sync_seen = "transcript_sync" in parsed
                else:
                    if transcript_sync_seen and "transcript_sync" not in parsed:
                        transcript_incomplete = True
                    SessionSnapshotCodec.merge(merged, parsed)
                    transcript_sync_seen = transcript_sync_seen or "transcript_sync" in parsed
        if header == {}:
            raise WizoltError(f"Corrupt session file header: {path}")
        if merged is None:
            raise WizoltError(f"Empty session file: {path}")
        if transcript_incomplete:
            merged["_transcript_incomplete"] = True
        return merged, blobs, header

    @classmethod
    def check_header(cls, header: Json, path: str) -> None:
        version = header.get("v")
        if version != cls.FORMAT_VERSION:
            raise WizoltError(f"Unsupported session format v{version} (expected v{cls.FORMAT_VERSION}): {path}")

    @staticmethod
    def path_for(data_dir: str, *parts: str) -> str:
        return os.path.abspath(os.path.join(os.path.expanduser(data_dir), *parts))

    @staticmethod
    def _summary_from_tail(path: str, size: int, window: int, limit: int) -> tuple[list[tuple[str, str]], Counter[str]]:
        """Parse the log's last `window` bytes into text messages and tool counts. The window may start
        mid-record or inside a multi-byte character; the binary read and the dropped first slice make
        that harmless."""
        start = max(0, size - window)
        try:
            with open(path, "rb") as file:
                file.seek(start)
                chunk = file.read()
        except OSError:
            return [], Counter()
        lines = chunk.split(b"\n")
        if not lines:
            return [], Counter()
        # The first slice may start mid-record (the seek point, or a line cut by it); the rest are
        # whole JSON lines.
        lines = lines[1:]
        picked: list[tuple[str, str]] = []
        tool_counts: Counter[str] = Counter()
        for line in reversed(lines):
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            messages = parsed.get("messages")
            if not isinstance(messages, list):
                continue
            for message in reversed(messages):
                if message.get("role") not in {"user", "assistant"}:
                    continue
                if SessionSnapshotCodec.is_internal_message(message):
                    continue
                content = message.get("content")
                if isinstance(content, str) and content:
                    picked.append((str(message.get("role")), content))
                    if len(picked) >= limit:
                        break
                elif message.get("role") == "assistant":
                    # A turn that only ran tools has no text; count its tools and let one merged line
                    # summarise them, without crowding out the conversation.
                    calls = message.get("tool_calls")
                    if isinstance(calls, list):
                        for call in calls:
                            if isinstance(call, dict):
                                name = str(call.get("function", {}).get("name") or "")
                                if name:
                                    tool_counts[name] += 1
            if len(picked) >= limit:
                break
        return picked, tool_counts

    @classmethod
    def tail_summary(cls, path: str, limit: int = 5) -> list[tuple[str, str]]:
        """The most recent messages as `(role, text)` pairs, newest first, read from the tail of the
        log. A full decode of the session is never needed; the tail window starts small and widens
        until it holds enough text or hits `TAIL_BUDGET`, so a tool-heavy log whose newest turns run
        to megabytes still yields the conversation. A line that does not parse is skipped. Tool-only
        turns collapse into a single counted line (role `"tool"`), so a tool-heavy session stays
        identifiable instead of reading as a wall of names."""
        try:
            size = os.path.getsize(path)
        except OSError:
            return []
        if size <= 0:
            return []
        window = min(size, cls.TAIL_START)
        while True:
            picked, tool_counts = cls._summary_from_tail(path, size, window, limit)
            if len(picked) >= limit or window >= size or window >= cls.TAIL_BUDGET:
                break
            window = min(cls.TAIL_BUDGET, window * 4)
        if len(picked) < limit and tool_counts:
            tools = ", ".join(name if count == 1 else f"{name} ×{count}" for name, count in tool_counts.most_common())
            picked.append(("tool", "→ " + tools))
        return picked

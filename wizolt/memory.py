"""Local, scope-filtered Markdown facts and their disposable search index."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from wizolt.base import Json, ToolError
from wizolt.utils.workspace import Workspace

if TYPE_CHECKING:
    from sqlite3 import Connection

ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}")
MAX_FILE = 32_768
WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+")
STOP_WORDS = frozenset(
    "an and are as at be by can do for from how in is it me my of ok on or please so that the this to we what with yes you your "  # noqa: SIM905
    "一下 一个 什么 怎么 这个 可以 现在 还是 我们 好的 继续".split()
)
SECRET = re.compile(
    r"(?i)-----BEGIN [^\n]*PRIVATE KEY|\b(?:sk-|gh[pousr]_|github_pat_|AKIA)[\w-]{12,}|\b(?:password|secret|api[_-]?key|token)\s*[:=]\s*\S+|\bBearer\s+\S+"
)


def tokens(text: str) -> list[str]:
    parts = []
    for word in WORDS.findall(text):
        if "\u3400" <= word[0] <= "\u9fff":
            parts.extend(word[i : i + 2] for i in range(max(1, len(word) - 1)))
        else:
            parts.append(word.casefold())
            split = re.sub("([a-z0-9])([A-Z])", r"\1 \2", word).split()
            if len(split) > 1:
                parts.extend(w.casefold() for w in split)
    return parts


def project_id(cwd: str) -> str:
    root = Path(Workspace(cwd).root).resolve()
    git = root / ".git"
    if git.is_file():
        # Follow only a linked worktree with a matching back-reference.
        try:
            ref = git.read_text().strip().removeprefix("gitdir: ")
            link = (root / ref).resolve()
            if link.parent.name == "worktrees" and (link / "gitdir").read_text().strip() == str(git):
                root = link.parent.parent.parent
        except (OSError, ValueError):
            pass
    return hashlib.sha256(os.fsencode(root)).hexdigest()[:24]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Fact:
    id: str
    summary: str
    content: str
    project: str
    keywords: str = ""
    pinned: bool = False
    source: str = "manual"
    session_id: str = ""
    created_at: str = ""
    updated_at: str = ""

    def markdown(self) -> str:
        meta = asdict(self)
        for key in ("id", "content"):
            del meta[key]
        if self.source == "auto":
            meta["checksum"] = digest(json.dumps([self.id, meta, self.content], ensure_ascii=False))
        fields = "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in meta.items())
        return f"---\n{fields}\n---\n\n{self.content}\n"

    @classmethod
    def parse(cls, name: str, text: str) -> Fact:
        import yaml

        header, sep, body = text.removeprefix("---\n").partition("\n---\n")
        if not text.startswith("---\n") or not sep:
            raise ValueError("Expected Markdown with YAML frontmatter")
        try:
            raw = yaml.safe_load(header)
        except yaml.YAMLError as exc:
            raise ValueError("Invalid memory frontmatter") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("pinned", False), bool) or any(not isinstance(v, str) for k, v in raw.items() if k != "pinned"):
            raise ValueError("Invalid memory fields")
        raw.pop("checksum", None)
        fact = cls(id=name, content=body.strip(), **raw)
        fact.validate()
        # A direct edit outside wizolt must stop subsequent automatic overwrites.
        if fact.source == "auto" and fact.markdown() != text:
            fact = replace(fact, source="manual")
        return fact

    def validate(self) -> None:
        if not ID.fullmatch(self.id) or not self.summary.strip() or not self.content.strip() or not self.project:
            raise ValueError("Missing memory ID, project, summary or body")
        if len(self.summary) > 240 or len(self.keywords) > 500 or len(self.content) > 6000 or "\n" in self.summary:
            raise ValueError("Memory is too large or has a multiline summary")
        if SECRET.search(self.markdown()):
            raise ValueError("Possible credentials in memory")


class MemoryStore:
    """Synchronous operations run on workers. Never keep a SQLite lock across model IO."""

    def __init__(self, data_dir: str, cwd: str):
        self.root = Path(data_dir) / "memory"
        self.cwd = cwd
        self.project = ""
        self._lock = threading.RLock()
        self._index: Connection | None = None
        self._facts: dict[str, Fact] = {}
        self._stats: dict[str, tuple[int, int, int]] = {}
        self.invalid = 0

    def close(self) -> None:
        with self._lock:
            if self._index is not None:
                self._index.close()
                self._index = None
            self._stats.clear()
            self._facts.clear()

    def path(self, name: str) -> Path:
        if not ID.fullmatch(name):
            raise ToolError("Invalid memory ID")
        return self.root / (name + ".md")

    @contextmanager
    def access(self, *, write: bool = False) -> Iterator[None]:
        import fcntl

        with self._lock:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (self.root / ".lock").open("a") as handle:
                # Never strand a shutdown worker behind another session's file lock.
                try:
                    fcntl.flock(handle, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise ToolError("Memory is busy, retry shortly") from exc
                self._refresh()
                yield

    def _refresh(self) -> None:
        import sqlite3

        if self._index is None:
            self.project = project_id(self.cwd)
            db = sqlite3.connect(":memory:", check_same_thread=False)
            db.execute("CREATE VIRTUAL TABLE facts USING fts5(id UNINDEXED,summary,keywords,body)")
            self._index = db
        current = {}
        self.invalid = 0
        for file in self.root.glob("*.md"):
            if not ID.fullmatch(file.stem) or file.is_symlink() or not file.is_file():
                continue
            try:
                stat = file.stat()
                key = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
                if key != self._stats.get(file.stem):
                    if stat.st_size > MAX_FILE:
                        raise ValueError
                    fact = Fact.parse(file.stem, file.read_text(encoding="utf-8"))
                    if fact.project not in (self.project, "global"):
                        if self._facts.pop(file.stem, None):
                            self._index.execute("DELETE FROM facts WHERE id=?", (file.stem,))
                    else:
                        self._put(fact)
                current[file.stem] = key
            except (OSError, ValueError, TypeError, RecursionError):
                self.invalid += 1
        for name in self._facts.keys() - current.keys():
            del self._facts[name]
            self._index.execute("DELETE FROM facts WHERE id=?", (name,))
        self._stats = current
        self._index.commit()

    def _put(self, fact: Fact) -> None:
        assert self._index is not None
        self._index.execute("DELETE FROM facts WHERE id=?", (fact.id,))
        fields = [" ".join(tokens(v)) for v in (fact.summary, fact.keywords, fact.content)]
        self._index.execute("INSERT INTO facts VALUES(?,?,?,?)", (fact.id, *fields))
        self._facts[fact.id] = fact

    def list(self, query: str = "", limit: int = 100, *, automatic: bool = False) -> list[Fact]:
        with self.access():
            if limit == 0:
                return []
            if not query:
                ordered = sorted(self._facts.values(), key=lambda f: (f.pinned, f.source != "auto", f.updated_at, f.id), reverse=True)
                return ordered if limit < 0 else ordered[:limit]
            words = list(dict.fromkeys(tokens(query[:4096])))[:96]
            if automatic:
                words = [word for word in words if len(word) > 1 and word not in STOP_WORDS]
            if not words:
                return []
            assert self._index is not None
            match = " OR ".join(f'"{word}"' for word in words)
            rows = self._index.execute("SELECT id FROM facts WHERE facts MATCH ? ORDER BY bm25(facts,0,5,3,1),id LIMIT ?", (match, limit))
            return [self._facts[name] for (name,) in rows]

    def recall(self, text: str, pins: list[Fact], limit: int) -> tuple[list[Fact], list[Fact]]:
        with self._lock:
            results = self.list(text, limit if text.strip() else 0, automatic=True)
            # After compaction, only reintroduce pins that still exist unchanged.
            return results, [f for f in pins if self._facts.get(f.id) == f]

    def get(self, name: str) -> Fact:
        with self.access():
            if name not in self._facts:
                raise ToolError("Unknown memory ID")
            return self._facts[name]

    def save(self, fact: Fact, previous: Fact | None = None) -> Fact:
        return self.commit([(previous, fact)])[0]

    def forget(self, previous: Fact) -> None:
        self.commit([(previous, None)])

    def commit(self, changes: list[tuple[Fact | None, Fact | None]]) -> list[Fact]:
        """Check all observed versions under one lock, then publish or roll back the batch."""
        if not changes:
            return []
        with self.access(write=True):
            saved = []
            writes: dict[str, Fact | None] = {}
            contents = {(f.project, f.content): f for f in self._facts.values()}
            for old, fact in changes:
                if old and self._facts.get(old.id) != old:
                    raise ToolError("Memory changed")
                if old:
                    contents.pop((old.project, old.content), None)
                if fact is None:
                    if not old or old.id in writes:
                        raise ToolError("Conflicting memory operations")
                    writes[old.id] = None
                    continue
                fact.validate()
                if fact.project not in ("global", self.project) or (old and (old.project, old.id) != (fact.project, fact.id)):
                    raise ToolError("Invalid memory scope or ID")
                if not old and os.path.lexists(self.path(fact.id)):
                    raise ToolError("Memory ID unavailable")
                key = (fact.project, fact.content)
                existing = contents.get(key)
                if existing and existing.id != fact.id:
                    if old:
                        raise ToolError(f"Duplicate content in memory {existing.id}")
                    if fact.source == "manual" and existing.source == "auto":
                        old = existing
                        fact = replace(fact, id=old.id)
                    else:
                        saved.append(existing)
                        continue
                if fact.id in writes:
                    raise ToolError("Conflicting memory operations")
                fact = replace(fact, created_at=old.created_at if old else now(), updated_at=now())
                writes[fact.id] = contents[key] = fact
                saved.append(fact)
            if writes:
                self._publish(writes)
            return saved

    def _publish(self, writes: dict[str, Fact | None]) -> None:
        # Keep staging and backups on the target filesystem. Readers take the
        # shared side of the same lock, so they cannot see a partial batch.
        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            stage = Path(directory)
            for name, fact in writes.items():
                if name in self._facts:
                    os.link(self.path(name), stage / (name + ".old"))
                if fact:
                    path = stage / name
                    path.touch(mode=0o600)
                    path.write_text(fact.markdown(), encoding="utf-8")
            published = []
            try:
                for name, fact in writes.items():
                    target = self.path(name)
                    if fact:
                        os.replace(stage / name, target)
                    else:
                        target.unlink()
                    published.append(name)
            except OSError:
                for name in reversed(published):
                    if name in self._facts:
                        os.replace(stage / (name + ".old"), self.path(name))
                    else:
                        self.path(name).unlink()
                raise

    def remember(self, data: Json, session_id: str, *, automatic: bool = False, previous: Fact | None = None) -> Fact:
        if not self.project:
            self.project = project_id(self.cwd)
        return self.save(self.prepare(data, session_id, automatic=automatic, previous=previous), previous)

    def prepare(self, data: Json, session_id: str, *, automatic: bool, previous: Fact | None) -> Fact:
        def value(key: str) -> str:
            v = data.get(key, "")
            if not isinstance(v, str):
                raise TypeError("Expected text in " + key)
            return v.strip()

        scope = value("scope") or "project"
        if scope not in ("global", "project") or not isinstance(data.get("pinned", False), bool):
            raise ValueError("Invalid memory scope or pin")
        project = previous.project if previous else "global" if scope == "global" else self.project
        name = previous.id if previous else uuid.uuid4().hex[:12]
        fact = Fact(
            name, value("summary"), value("content"), project, value("keywords"), data.get("pinned", False), "auto" if automatic else "manual", session_id
        )
        fact.validate()
        return fact

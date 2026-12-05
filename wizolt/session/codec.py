"""wizolt session snapshot codec: what is durable, and how it is encoded.

Translation between a `Session` and the JSON a log line carries -- no filesystem, no
process state; the only state it writes is the session-owned record memo
(`Session._record_cache`). Every method is a `@staticmethod` or `@classmethod`.
`SessionSnapshotStore` owns the writing; keeping the two apart means the encoding can be
reasoned about and tested without a directory, and the store can be read as file handling
without the schema in the way.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, fields
from typing import TYPE_CHECKING, Any, ClassVar, cast

from wizolt.base import SESSION_EVENT_KEY, Json, ModelUsage, Text, oneline, split_lines
from wizolt.image import ImageInputs

if TYPE_CHECKING:
    from wizolt.session import (
        AgentState,
        HistorySegment,
        Session,
        ToolErrorRecord,
        ToolResultRecord,
    )
    from wizolt.session import (
        TurnDiff as TurnDiffT,
    )
    from wizolt.session.types import OperationReceipt, SubagentRecord
    from wizolt.source import SourceView


TRANSCRIPT_SYNC_VERSION = 1


class SessionSnapshotCodec:
    """Decide what is durable, and encode it so saving stays cheap as the session grows.

    A session is snapshotted after every response and tool batch, so rewriting all of it each time
    would make saving cost more the longer the session runs. Bounded model state uses prefix digests;
    the unbounded visible transcript uses an append-only length and tail sentinel, while the active
    turn is replaced separately. The loader replays those deltas onto the last full snapshot.

    Large repeated text — message text evicted by compaction, tool output retained under a key — is
    stored once per unique content and referenced by hash, so a re-serialized window stays small.
    Tool records and errors are immutable once stored: their encodings and digests are memoized per
    object on the session, and a checkpoint combines the per-item digests instead of re-serializing
    retained output it already encoded.

    Legacy system-role resume markers are filtered during migration. New lifecycle events are
    append-only user messages: durable model context with protocol-neutral metadata hidden from UI.
    """

    TRANSCRIPT_TOOL_ARGUMENT_CHAR_LIMIT: ClassVar[int] = 64 * 1024

    @staticmethod
    def digest(value: object) -> str:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @classmethod
    def marker(cls, session: Session) -> Json:
        messages = cls.snapshot_messages(session)
        transcript_messages = cls.snapshot_transcript_messages(session)
        active_transcript_messages = cls.active_transcript_messages(session)
        records, record_digests = cls._cached_tool_records(session)
        errors, error_digests = cls._cached_tool_errors(session)
        cls._prune_record_cache(session)
        receipts = {receipt.id: cls.digest(cls.operation_receipt(receipt)) for receipt in session.operation_receipts}
        turn_diff_keys = [diff.key for diff in session.turn_diffs]
        transcript_diff_len = len(session.transcript_turn_diffs)
        transcript_diff_tail = cls.transcript_turn_diff(session.transcript_turn_diffs[-1]) if session.transcript_turn_diffs else None
        # fmt: off
        return {
            "messages_len": len(messages), "messages_digest": cls.digest(messages), "tool_counter": session.tool_counter,
            "transcript_messages_len": len(transcript_messages), "transcript_messages_tail_digest": cls.tail_digest(transcript_messages),
            "active_transcript_messages_digest": cls.digest(active_transcript_messages),
            "pending_user_inputs_digest": cls.digest([item.to_json() for item in session.pending_user_inputs]),
            "tool_records_len": len(records), "tool_records_digest": cls.digest(record_digests),
            "tool_errors_len": len(errors), "tool_errors_digest": cls.digest(error_digests),
            "operation_receipts_digests": receipts,
            "recent_commands_len": len(session.recent_commands), "recent_commands_digest": cls.digest(session.recent_commands),
            "turn_diffs_len": len(turn_diff_keys), "turn_diffs_keys_digest": cls.digest(turn_diff_keys),
            "transcript_turn_diffs_len": transcript_diff_len, "transcript_turn_diffs_tail_digest": cls.digest(transcript_diff_tail),
            "history_len": len(session.history), "history_keys_digest": cls.digest([seg.key for seg in session.history]),
            "provider_overrides_digest": cls.digest(session.provider_overrides),
            "active_skills_digest": cls.digest(session.active_skills),
            "agent_metadata_digest": cls.digest([session.agent_name, session.agent_parent, session.subagent_entries]),
            "source_views_len": len(session.source_views), "source_views_keys_digest": cls.digest([view.key for view in cls.ordered_views(session.source_views)]),
        }
        # fmt: on

    @classmethod
    def tail_digest(cls, values: list[Json]) -> str:
        return cls.digest(values[-1] if values else None)

    @staticmethod
    def turn_diff(diff: TurnDiffT) -> Json:
        return {"key": diff.key, "turn": diff.turn, "path": diff.path, "diff": diff.diff, "round": diff.round}

    @staticmethod
    def blob_ref(text: str, blobs: dict[str, str]) -> str:
        if not text:
            return ""
        ref = hashlib.sha256(text.encode("utf-8")).hexdigest()
        blobs[ref] = text
        return ref

    @staticmethod
    def tool_record(record: ToolResultRecord) -> Json:
        return asdict(record)

    @staticmethod
    def tool_error(error: ToolErrorRecord) -> Json:
        return asdict(error)

    @classmethod
    def _cached_encoding(cls, session: Session, record: object, encode: Callable[[Any], Json]) -> tuple[Json, str]:
        """One record's encoded dict and its digest, memoized by object identity.

        Tool records and errors are immutable once stored -- their lists only append, rebind or
        prune -- so the encoding is computed once per record instead of once per checkpoint. The
        entry keeps the record itself, so an id cannot be reused while cached, and `marker` drops
        entries whose record left the session. The encoded dict is shared across saves: treat it
        as read-only.
        """
        cache = session._record_cache
        key = (id(record), encode)
        hit = cache.get(key)
        if hit is not None and hit[0] is record:
            return hit[1], hit[2]
        encoded = encode(record)
        digest = cls.digest(encoded)
        cache[key] = (record, encoded, digest)
        return encoded, digest

    @classmethod
    def _cached_tool_records(cls, session: Session) -> tuple[list[Json], list[str]]:
        pairs = [cls._cached_encoding(session, record, cls.tool_record) for record in session.tool_records]
        return [encoded for encoded, _ in pairs], [digest for _, digest in pairs]

    @classmethod
    def _cached_tool_errors(cls, session: Session) -> tuple[list[Json], list[str]]:
        pairs = [cls._cached_encoding(session, error, cls.tool_error) for error in session.tool_errors]
        return [encoded for encoded, _ in pairs], [digest for _, digest in pairs]

    @classmethod
    def _prune_record_cache(cls, session: Session) -> None:
        """Drop memo entries for records the session no longer holds (eviction, pruning, reload)."""
        live = {id(record) for record in session.tool_records} | {id(error) for error in session.tool_errors}
        cache = session._record_cache
        for key in list(cache):
            if key[0] not in live:
                del cache[key]

    @staticmethod
    def turn_diffs(data: list[Json]) -> list[TurnDiffT]:
        from wizolt.session import TurnDiff

        # A recording written before the net-diff view was removed still carries `before_blob` and
        # `after_blob`; nothing reads them, so the state it restores is the receipt itself.
        return [TurnDiff(key=d["key"], turn=d["turn"], path=d["path"], diff=d["diff"], round=d.get("round", 0)) for d in data]

    @classmethod
    def history_segment(cls, segment: HistorySegment, blobs: dict[str, str]) -> Json:
        """The evicted-message text is a content-addressed blob, written once per unique content,
        so appending a segment never re-serializes prior ones. The compaction metadata is small and
        stays inline; a snapshot written before it existed decodes with the defaults, and every
        reader treats an empty field as "not recorded" rather than a value."""
        return {
            "key": segment.key,
            "title": segment.title,
            "blob": cls.blob_ref(segment.text, blobs),
            "created_at": segment.created_at,
            "scope": segment.scope,
            "trigger": segment.trigger,
            "fallback": segment.fallback,
            "messages": segment.messages,
            "summary": segment.summary,
            "model": segment.model,
            "files_read": list(segment.files_read),
        }

    @staticmethod
    def history(data: list[Json], blobs: dict[str, str]) -> list[HistorySegment]:
        from wizolt.session import HistorySegment

        return [
            HistorySegment(
                key=d["key"],
                title=d.get("title", ""),
                text=blobs.get(d.get("blob", ""), ""),
                created_at=str(d.get("created_at", "") or ""),
                scope=str(d.get("scope", "") or ""),
                trigger=str(d.get("trigger", "") or ""),
                fallback=bool(d.get("fallback", False)),
                messages=int(d.get("messages", 0) or 0),
                summary=str(d.get("summary", "") or ""),
                model=str(d.get("model", "") or ""),
                files_read=[path for path in d.get("files_read") or [] if isinstance(path, str)],
            )
            for d in data
        ]

    @classmethod
    def has_content(cls, session: Session) -> bool:
        state = session.state
        return any(
            (
                bool(cls.snapshot_messages(session)),
                bool(cls.snapshot_transcript_messages(session) or cls.active_transcript_messages(session)),
                bool(session.pending_user_inputs),
                bool(session.subagent_entries),
                bool(state.turn_result),
                session.context_compact_requested,
                bool(session.tool_records),
                bool(session.tool_errors),
                bool(session.operation_receipts),
                bool(session.recent_commands),
                bool(session.turn_diffs),
                bool(session.history),
                bool(session.source_views),
                bool(state.goal or state.plan or state.known or state.check or state.summary),
            )
        )

    @staticmethod
    def is_internal_message(message: Json) -> bool:
        return SessionSnapshotCodec.is_legacy_internal_message(message) or bool(message.get(SESSION_EVENT_KEY))

    @staticmethod
    def is_legacy_internal_message(message: Json) -> bool:
        return message.get("role") == "system" and str(message.get("content") or "").startswith("[Session resumed:")

    @classmethod
    def persistable_messages(cls, messages: list[Json]) -> list[Json]:
        return [message for message in messages if not cls.is_legacy_internal_message(message)]

    @classmethod
    def transcript_message(cls, message: Json) -> Json | None:
        """Project a model message into visible, provider-neutral resume history."""
        if cls.is_internal_message(message) or ImageInputs.is_tool_observation(message):
            return None
        role = str(message.get("role") or "")
        if role == "notice":
            return {"role": "notice", "content": ImageInputs.label_text(message)}
        if role == "user":
            return {"role": "user", "content": ImageInputs.label_text(message)}
        if role == "assistant":
            projected: Json = {"role": "assistant", "content": message.get("content")}
            calls: list[Json] = []
            for raw in message.get("tool_calls") or []:
                if not isinstance(raw, dict):
                    continue
                raw_function = raw.get("function")
                if not isinstance(raw_function, dict):
                    continue
                arguments = raw_function.get("arguments", "")
                serialized_arguments = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
                arguments_truncated = len(serialized_arguments) > cls.TRANSCRIPT_TOOL_ARGUMENT_CHAR_LIMIT
                function = {
                    "name": str(raw_function.get("name") or ""),
                    "arguments": "{}" if arguments_truncated else arguments,
                }
                call = {"id": str(raw.get("id") or ""), "type": "function", "function": function}
                if arguments_truncated:
                    call["arguments_truncated"] = True
                calls.append(call)
            if calls:
                projected["tool_calls"] = calls
            return Text.value(projected)
        if role == "tool":
            projected = {"role": "tool", "tool_call_id": str(message.get("tool_call_id") or "")}
            if "status" in message:
                projected["result_key"] = str(message.get("result_key") or "")
                projected["status"] = str(message.get("status") or "unknown")
                if projected["status"] == "rejected" and message.get("reason"):
                    projected["reason"] = oneline(str(message["reason"]), 160)
                return projected
            content = str(message.get("content") or "")
            if content.startswith("tool "):
                lines = content.splitlines()
                first_line = lines[0]
                key_match = re.match(r"tool (tr\.\d+)\b", first_line)
                projected["result_key"] = key_match.group(1) if key_match else ""
                if first_line.startswith("tool - "):
                    projected["status"] = "rejected" if len(lines) > 1 and lines[1] == "status: rejected" else "failed"
                else:
                    projected["status"] = "ok"
                if projected["status"] == "rejected":
                    reason = content.partition("\noutput:\n")[2].removeprefix("ToolError:").splitlines()
                    if reason:
                        projected["reason"] = oneline(reason[0].strip(), 160)
            return projected
        return None

    @classmethod
    def transcript_messages(cls, messages: list[Json]) -> list[Json]:
        return [projected for message in messages if (projected := cls.transcript_message(message)) is not None]

    @classmethod
    def snapshot_messages(cls, session: Session) -> list[Json]:
        return cls.persistable_messages([*session.messages, *session._active_turn_messages])

    @classmethod
    def snapshot_transcript_messages(cls, session: Session) -> list[Json]:
        # Runtime transcript messages are already semantic projections and never internal events.
        # Returning the append-only list directly keeps checkpoint bookkeeping O(1).
        return session.transcript_messages

    @classmethod
    def active_transcript_messages(cls, session: Session) -> list[Json]:
        return cls.persistable_messages(session._active_transcript_messages)

    @staticmethod
    def state(state: AgentState) -> Json:
        from wizolt.session.types import PlanItem

        # Project only durable fields. asdict(state) also recursively copies every runtime
        # counter/stream/retry field, only for this boundary to discard them again.
        data = {
            "goal": state.goal,
            "plan": [asdict(item) if isinstance(item, PlanItem) else deepcopy(item) for item in state.plan],
            "known": list(state.known),
            "check": state.check,
            "summaries": list(state.summaries),
            "name": state.name,
            "name_source": state.name_source,
            "compaction_count": state.compaction_count,
            "context_factor": state.context_factor,
            "context_factor_for": state.context_factor_for,
            "round_count": state.round_count,
            "last_turn_status": state.last_turn_status,
            "last_turn_error": state.last_turn_error,
            "turn_elapsed": state.elapsed,
            "turn_result": deepcopy(state.turn_result),
            "child_results_seen": dict(state.child_results_seen),
        }
        # State is replaced as a whole, not merged field by field. Omitted defaults therefore
        # clear an earlier error/result just as explicit empty values would, without repeating
        # empty subagent envelopes in every checkpoint of a main-only conversation.
        return {key: value for key, value in data.items() if value and (key != "last_turn_status" or value != "idle")}

    @staticmethod
    def subagent_entries(value: list[Json]) -> list[SubagentRecord]:
        """Normalize the development-era string archive format at the load boundary.

        Keep obsolete encoding out of runtime consumers. A damaged optional result must not
        prevent opening the family; the child's own snapshot still retains its conversation.
        """
        entries = []
        for item in value:
            if not isinstance(item, dict):
                continue
            record = dict(item)
            if "archived" in record:
                record["archived"] = record["archived"] in (True, "true")
            result = record.get("result", {})
            if isinstance(result, str):
                try:
                    result = json.loads(result)
                except ValueError:
                    result = {}
            if not isinstance(result, dict) or not all(isinstance(result.get(key), str) for key in ("agent_id", "result_id", "status", "text")):
                result = {}
            if "result" in record:
                record["result"] = result
            record.pop("answer", None)
            entries.append(cast("SubagentRecord", record))
        return entries

    @staticmethod
    def agent_state(value: object) -> AgentState:
        """Decode known state fields and ignore fields retired by newer versions."""

        from wizolt.session import AgentState

        data = value if isinstance(value, dict) else {}
        known = {item.name for item in fields(AgentState)}
        state = AgentState(**{key: item for key, item in data.items() if key in known})
        state.summaries = [item for item in state.summaries if isinstance(item, str) and item] if isinstance(state.summaries, list) else []
        if not state.summaries and isinstance(legacy := data.get("summary"), str) and legacy:
            # A snapshot from before summaries were kept one per compaction: its single rolling
            # summary is the oldest kept one.
            state.summaries = [legacy]
        if state.last_turn_status == "running":
            state.last_turn_status = "interrupted"
            # Restore publishes an interruption for this unfinished turn, not the previous
            # turn's successful result. The group supplies its agent identity on attachment.
            state.turn_result = {}
        return state

    @staticmethod
    def usage(usage: ModelUsage) -> Json:
        return asdict(usage)

    @classmethod
    def snapshot(cls, session: Session, blobs: dict[str, str]) -> Json:
        records, _ = cls._cached_tool_records(session)
        errors, _ = cls._cached_tool_errors(session)
        # fmt: off
        return {
            "uid": session.uid, "cwd": session.cwd, "created_at": session.created_at,
            "context_layout_version": session.context_layout_version, "messages": cls.snapshot_messages(session),
            "transcript_messages": cls.snapshot_transcript_messages(session),
            "active_transcript_messages": cls.active_transcript_messages(session), "transcript_sync": TRANSCRIPT_SYNC_VERSION,
            "context_compact_requested": session.context_compact_requested,
            "agent_name": session.agent_name, "agent_parent": session.agent_parent,
            "subagent_entries": list(session.subagent_entries),
            "pending_user_inputs": [item.to_json() for item in session.pending_user_inputs],
            "state": cls.state(session.state), "usage": cls.usage(session.usage), "tool_counter": session.tool_counter,
            "source_view_counter": session.source_view_counter,
            "compaction_usage": cls.usage(session.compaction_usage),
            "tool_records": records, "tool_errors": errors,
            "operation_receipts": [cls.operation_receipt(receipt) for receipt in session.operation_receipts],
            "recent_commands": list(session.recent_commands),
            "turn_diffs": [cls.turn_diff(diff) for diff in session.turn_diffs],
            "transcript_turn_diffs": [cls.transcript_turn_diff(diff) for diff in session.transcript_turn_diffs],
            "history": [cls.history_segment(segment, blobs) for segment in session.history],
            "source_views": [cls.source_view(view, blobs) for view in cls.ordered_views(session.source_views)],
            "provider_overrides": dict(session.provider_overrides),
            "active_skills": list(session.active_skills),
        }
        # fmt: on

    @classmethod
    def delta(cls, session: Session, saved: Json, blobs: dict[str, str], *, current: Json | None = None) -> Json:
        # This marker describes the same frozen state as the delta. Reuse whole-sequence hashes
        # rather than serializing unchanged history again merely to recognize an empty suffix.
        current = cls.marker(session) if current is None else current
        delta: Json = {
            "tool_counter": session.tool_counter,
            "source_view_counter": session.source_view_counter,
            "usage": cls.usage(session.usage),
            "compaction_usage": cls.usage(session.compaction_usage),
            "state": cls.state(session.state),
            "created_at": session.created_at,
            "context_layout_version": session.context_layout_version,
            "transcript_sync": TRANSCRIPT_SYNC_VERSION,
            "context_compact_requested": session.context_compact_requested,
        }
        if current["agent_metadata_digest"] != saved.get("agent_metadata_digest"):
            delta.update(agent_name=session.agent_name, agent_parent=session.agent_parent, subagent_entries=list(session.subagent_entries))
        cls.add_sequence_delta(delta, "messages", cls.snapshot_messages(session), saved, "messages_len", "messages_digest", current["messages_digest"])
        cls.add_append_only_delta(delta, "transcript_messages", cls.snapshot_transcript_messages(session), saved)
        active_transcript_messages = cls.active_transcript_messages(session)
        if current["active_transcript_messages_digest"] != saved.get("active_transcript_messages_digest", cls.digest([])):
            delta["active_transcript_messages_replace"] = active_transcript_messages
        pending_user_inputs = [item.to_json() for item in session.pending_user_inputs]
        if current["pending_user_inputs_digest"] != saved.get("pending_user_inputs_digest", cls.digest([])):
            delta["pending_user_inputs"] = pending_user_inputs
        records, record_digests = cls._cached_tool_records(session)
        cls.add_sequence_delta(
            delta,
            "tool_records",
            records,
            saved,
            "tool_records_len",
            "tool_records_digest",
            current["tool_records_digest"],
            item_digests=record_digests,
        )
        errors, error_digests = cls._cached_tool_errors(session)
        cls.add_sequence_delta(
            delta,
            "tool_errors",
            errors,
            saved,
            "tool_errors_len",
            "tool_errors_digest",
            current["tool_errors_digest"],
            item_digests=error_digests,
        )
        # Receipts change state in place (started, completed, delivered): write only those that
        # changed since the last checkpoint, never the whole bounded list again.
        saved_receipts = saved.get("operation_receipts_digests", {})
        if changed := [
            cls.operation_receipt(item) for item in session.operation_receipts if current["operation_receipts_digests"][item.id] != saved_receipts.get(item.id)
        ]:
            delta["operation_receipts_upsert"] = changed
        cls.add_sequence_delta(
            delta, "recent_commands", session.recent_commands, saved, "recent_commands_len", "recent_commands_digest", current["recent_commands_digest"]
        )
        cls.add_turn_diffs_delta(delta, session.turn_diffs, saved)
        cls.add_transcript_turn_diffs_delta(delta, session.transcript_turn_diffs, saved)
        cls.add_history_delta(delta, session.history, saved, blobs)
        cls.add_source_views_delta(delta, session.source_views, saved, blobs)
        if current["provider_overrides_digest"] != saved.get("provider_overrides_digest", cls.digest({})):
            delta["provider_overrides"] = dict(session.provider_overrides)
        if current["active_skills_digest"] != saved.get("active_skills_digest", cls.digest([])):
            delta["active_skills"] = list(session.active_skills)
        return delta

    @classmethod
    def add_sequence_delta(
        cls, delta: Json, key: str, current: list[Json], saved: Json, len_key: str, digest_key: str, digest: str, *, item_digests: list[str] | None = None
    ) -> None:
        last_len = saved.get(len_key, 0)
        # Cached sequences combine per-item digests, so the prefix check hashes those digests
        # instead of re-serializing the saved items.
        prefix = item_digests[:last_len] if item_digests is not None else current[:last_len]
        prefix_digest = digest if len(current) <= last_len else cls.digest(prefix)
        if prefix_digest == saved.get(digest_key):
            if len(current) > last_len:
                delta[key] = current[last_len:]
        elif digest != saved.get(digest_key):
            delta[key + "_replace"] = current

    @classmethod
    def add_append_only_delta(cls, delta: Json, key: str, current: list[Json], saved: Json) -> None:
        last_len = int(saved.get(key + "_len", 0) or 0)
        saved_tail = saved.get(key + "_tail_digest", cls.digest(None))
        prefix_is_saved = len(current) >= last_len and (last_len == 0 or cls.digest(current[last_len - 1]) == saved_tail)
        if prefix_is_saved:
            if len(current) > last_len:
                delta[key] = current[last_len:]
        else:
            delta[key + "_replace"] = current

    @classmethod
    def add_turn_diffs_delta(cls, delta: Json, current: list[TurnDiffT], saved: Json) -> None:
        keys = [diff.key for diff in current]
        last_len = int(saved.get("turn_diffs_len", 0) or 0)
        saved_digest = saved.get("turn_diffs_keys_digest")
        if cls.digest(keys[:last_len]) == saved_digest:
            if len(current) > last_len:
                delta["turn_diffs"] = [cls.turn_diff(diff) for diff in current[last_len:]]
        elif cls.digest(keys) != saved_digest:
            delta["turn_diffs_replace"] = [cls.turn_diff(diff) for diff in current]

    @staticmethod
    def transcript_turn_diff(diff: TurnDiffT) -> Json:
        from wizolt.session import TurnDiff

        return {"key": diff.key, "turn": diff.turn, "path": diff.path, "diff": TurnDiff.bounded_transcript(diff.diff), "round": diff.round}

    @classmethod
    def add_transcript_turn_diffs_delta(cls, delta: Json, current: list[TurnDiffT], saved: Json) -> None:
        key = "transcript_turn_diffs"
        last_len = int(saved.get(key + "_len", 0) or 0)
        saved_tail = saved.get(key + "_tail_digest", cls.digest(None))
        prefix_is_saved = len(current) >= last_len and (last_len == 0 or cls.digest(cls.transcript_turn_diff(current[last_len - 1])) == saved_tail)
        if prefix_is_saved:
            if len(current) > last_len:
                delta[key] = [cls.transcript_turn_diff(diff) for diff in current[last_len:]]
        else:
            delta[key + "_replace"] = [cls.transcript_turn_diff(diff) for diff in current]

    @classmethod
    def add_history_delta(cls, delta: Json, current: list[HistorySegment], saved: Json, blobs: dict[str, str]) -> None:
        keys = [segment.key for segment in current]
        last_len = int(saved.get("history_len", 0) or 0)
        saved_digest = saved.get("history_keys_digest")
        if cls.digest(keys[:last_len]) == saved_digest:
            if len(current) > last_len:
                delta["history"] = [cls.history_segment(segment, blobs) for segment in current[last_len:]]
        elif cls.digest(keys) != saved_digest:
            delta["history_replace"] = [cls.history_segment(segment, blobs) for segment in current]

    @staticmethod
    def ordered_views(source_views: dict[str, SourceView]) -> list[SourceView]:
        """Live views in ascending key order, so encoding is deterministic."""
        return [source_views[key] for key in sorted(source_views, key=lambda key: int(key.split(".", 1)[1]))]

    @classmethod
    def source_view(cls, view: SourceView, blobs: dict[str, str]) -> Json:
        """View metadata inline, span text as content-addressed blobs. Equal span text is written
        once per unique content, like the TurnDiff snapshots beside it."""
        return {
            "key": view.key,
            "path": view.path,
            "display_path": view.display_path,
            "total_lines": view.total_lines,
            "producer": view.producer,
            "round": view.round,
            "step": view.step,
            "spans": [{"start": span.start, "blob": cls.blob_ref("".join(span.lines), blobs)} for span in view.spans],
        }

    @staticmethod
    def source_views(data: list[Json], blobs: dict[str, str]) -> list[SourceView]:
        """Decode and validate persisted views. Malformed data is dropped, never repaired: a
        missing or malformed span blob drops that view, and load never invents content."""
        from wizolt.source import SourceSpan, SourceView

        views: list[SourceView] = []
        for raw in data or []:
            if not isinstance(raw, dict):
                continue
            key = str(raw.get("key") or "")
            if SourceView.parse_key(key) is None:
                continue
            path = str(raw.get("path") or "")
            if not path:
                continue
            display_path = str(raw.get("display_path") or path)
            try:
                total_lines = int(raw.get("total_lines") or 0)
                round_no = int(raw.get("round") or 0)
                step = int(raw.get("step") or 0)
            except (TypeError, ValueError):
                continue
            if total_lines < 0:
                continue
            producer = str(raw.get("producer") or "")
            spans: list[SourceSpan] = []
            valid = True
            for raw_span in raw.get("spans") or []:
                if not isinstance(raw_span, dict):
                    valid = False
                    break
                try:
                    start = int(raw_span.get("start") or 0)
                except (TypeError, ValueError):
                    valid = False
                    break
                ref = str(raw_span.get("blob") or "")
                text = blobs.get(ref)
                if start < 1 or text is None:
                    valid = False
                    break
                lines = tuple(split_lines(text))
                if not lines:
                    valid = False
                    break
                span = SourceSpan(start, lines)
                if spans and span.start <= spans[-1].end + 1:
                    valid = False  # overlapping or touching spans
                    break
                if span.end > total_lines:
                    valid = False
                    break
                spans.append(span)
            if not valid:
                continue
            views.append(SourceView(key, path, display_path, total_lines, tuple(spans), producer, round_no, step))
        return views

    @classmethod
    def add_source_views_delta(cls, delta: Json, current: dict[str, SourceView], saved: Json, blobs: dict[str, str]) -> None:
        views = cls.ordered_views(current)
        keys = [view.key for view in views]
        last_len = int(saved.get("source_views_len", 0) or 0)
        saved_digest = saved.get("source_views_keys_digest")
        if cls.digest(keys[:last_len]) == saved_digest:
            if len(views) > last_len:
                delta["source_views"] = [cls.source_view(view, blobs) for view in views[last_len:]]
        elif cls.digest(keys) != saved_digest:
            # Pruning changed the bounded sequence: replace it wholesale, like the history window.
            delta["source_views_replace"] = [cls.source_view(view, blobs) for view in views]

    # Only fields owned by the snapshot format may be restored. Iterate the delta's fields,
    # not every possible sequence: most checkpoints append to just one or two streams.
    SEQUENCE_FIELDS: ClassVar[frozenset[str]] = frozenset(
        {
            "messages",
            "transcript_messages",
            "active_transcript_messages",
            "tool_records",
            "tool_errors",
            "recent_commands",
            "turn_diffs",
            "transcript_turn_diffs",
            "history",
            "source_views",
        }
    )
    REPLACED_FIELDS: ClassVar[frozenset[str]] = frozenset(
        {
            "tool_counter",
            "source_view_counter",
            "usage",
            "compaction_usage",
            "state",
            "pending_user_inputs",
            "provider_overrides",
            "active_skills",
            "created_at",
            "context_layout_version",
            "transcript_sync",
            "context_compact_requested",
            "agent_name",
            "agent_parent",
            "subagent_entries",
        }
    )

    @classmethod
    def merge(cls, data: Json, delta: Json) -> None:
        for key, value in delta.items():
            if key == "operation_receipts_upsert":
                from wizolt.session.types import OperationReceipt

                # Last state per receipt ID, in first-seen order, within the session's bound.
                receipts = {item.get("id"): item for item in data.get("operation_receipts", []) if isinstance(item, dict)}
                receipts.update((item.get("id"), item) for item in value if isinstance(item, dict))
                data["operation_receipts"] = list(receipts.values())[-OperationReceipt.LIMIT :]
            elif key in cls.REPLACED_FIELDS:
                data[key] = value
            elif key in cls.SEQUENCE_FIELDS:
                if key + "_replace" not in delta:
                    data.setdefault(key, []).extend(value)
            elif key.endswith("_replace") and (name := key[:-8]) in cls.SEQUENCE_FIELDS:
                data[name] = value
                # Replacement precedes append even if the JSON fields arrive in reverse order.
                if name in delta:
                    data[name].extend(delta[name])

    @staticmethod
    def model_usage(data: Json) -> ModelUsage:
        usage = ModelUsage()
        usage.calls = data.get("calls", 0)
        usage.prompt_tokens = data.get("prompt_tokens", 0)
        usage.completion_tokens = data.get("completion_tokens", 0)
        usage.total_tokens = data.get("total_tokens", 0)
        usage.cached_prompt_tokens = data.get("cached_prompt_tokens", 0)
        usage.cache_write_prompt_tokens = data.get("cache_write_prompt_tokens", 0)
        usage.last_cached_prompt_tokens = data.get("last_cached_prompt_tokens", 0)
        usage.last_prompt_tokens = data.get("last_prompt_tokens", 0)
        usage.last_prompt_budget = data.get("last_prompt_budget", 0)
        return usage

    @staticmethod
    def tool_records(data: list[Json]) -> list[ToolResultRecord]:
        from wizolt.session import ToolResultRecord

        # fmt: off
        return [ToolResultRecord(key=rec["key"], name=rec["name"], args=rec.get("args", []), output=rec.get("output", ""), note=rec.get("note", "")) for rec in data]
        # fmt: on

    @staticmethod
    def operation_receipt(receipt: OperationReceipt) -> Json:
        return {**asdict(receipt), "shaped": list(receipt.shaped)}

    @staticmethod
    def operation_receipts(data: list[Json]) -> list[OperationReceipt]:
        """Decode tolerantly: a malformed receipt is dropped, never allowed to block resume."""
        from wizolt.session.types import OperationReceipt

        names = {item.name for item in fields(OperationReceipt)}
        receipts = []
        for item in data if isinstance(data, list) else []:
            try:
                values = {key: value for key, value in item.items() if key in names}
                values["shaped"] = tuple(values.get("shaped", ()))
                receipts.append(OperationReceipt(**values))
            except (AttributeError, TypeError):
                continue
        return receipts[-OperationReceipt.LIMIT :]

    @staticmethod
    def tool_errors(data: list[Json]) -> list[ToolErrorRecord]:
        from wizolt.session import ToolErrorRecord

        return [ToolErrorRecord(key=err["key"], name=err["name"], args=err.get("args", []), error=err.get("error", "")) for err in data]

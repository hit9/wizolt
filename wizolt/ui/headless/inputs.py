"""Input receipts and pending interactions for one headless process."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _Pending:
    event: dict
    future: asyncio.Future[list[str] | None]


class RunInput:
    # Never evict a receipt and accidentally apply a retry as new input.
    MAX_RECEIPTS = 4096

    def __init__(self, turn_id: str, emit: Callable[[dict], None], steer: Callable[[str], bool], cancel: Callable[[], None]):
        self.turn_id = turn_id
        self.emit = emit
        self.steer = steer
        self.cancel = cancel
        self._receipts: dict[str, tuple[bytes, str]] = {}
        self._pending: dict[str, _Pending] = {}
        self._finished: dict[str, str] = {}
        self._closed = False

    def handle(self, command: dict) -> None:
        # Admission, recording the receipt and publishing it happen on the turn's loop
        # with no intervening await, including when the command wakes a parked future.
        if "id" in command:
            key = command["id"]
            if not isinstance(key, str) or not key.strip() or len(key) > 128:
                self.emit({"event": "input_rejected", "reason": "invalid_id"})
                return
            reason = self._once(key, command)
        else:
            reason = self._apply(command)
            if command.get("cmd") == "steer":
                self.emit({"event": "steer_ack", "turn_id": command.get("turn_id"), "delivered": not reason})
                return
        reply = {"event": "input_rejected" if reason else "input_accepted"}
        for field in ("id", "turn_id", "question_id"):
            if isinstance(command.get(field), str):
                reply[field] = command[field]
        if reason:
            reply["reason"] = reason
        self.emit(reply)

    def _once(self, key: str, command: dict) -> str:
        canonical = json.dumps(command, sort_keys=True, separators=(",", ":")).encode("ascii")
        digest = hashlib.sha256(canonical).digest()
        previous = self._receipts.get(key)
        if previous is not None:
            return previous[1] if digest == previous[0] else "id_conflict"
        if len(self._receipts) >= self.MAX_RECEIPTS:
            return "input_limit"
        reason = self._apply(command)
        self._receipts[key] = (digest, reason)
        return reason

    def _apply(self, command: dict) -> str:
        kind = command.get("cmd")
        if "turn_id" in command and command["turn_id"] != self.turn_id:
            return "turn_not_active"
        if kind == "steer":
            if command.get("turn_id") != self.turn_id:
                return "turn_not_active"
            text = command.get("text")
            if not isinstance(text, str) or not text.strip():
                return "invalid_text"
            return "" if self.steer(text.strip()) else "turn_not_active"
        if kind == "cancel":
            self.cancel()
            return ""
        if kind not in ("answer", "permission"):
            return "unknown_command"

        key = command.get("question_id")
        if not isinstance(key, str):
            return "unknown_question"
        pending = self._pending.get(key)
        if pending is None:
            return self._finished.get(key, "unknown_question")
        if pending.future.done():
            return "question_cancelled"
        permission = pending.event["kind"] == "permission"
        if permission != (kind == "permission"):
            return "wrong_question_kind"
        if permission:
            decision = command.get("decision")
            if decision not in ("allow", "reject"):
                return "invalid_decision"
            answers = [decision]
        else:
            answers = command.get("answers")
            questions = pending.event["questions"]
            if isinstance(answers, dict):
                if answers.keys() != {q["id"] for q in questions}:
                    return "invalid_answers"
                answers = [answers[q["id"]] for q in questions]
            if isinstance(answers, str):
                answers = [answers]
            if not isinstance(answers, list) or len(answers) != len(questions):
                return "invalid_answers"
            for value, question in zip(answers, questions):
                if not isinstance(value, str) or not value.strip():
                    return "invalid_answers"
                if question["choices"] and value not in question["choices"]:
                    return "invalid_choice"
        self._finished[key] = "already_answered"
        del self._pending[key]
        pending.future.set_result(answers)
        return ""

    def reply_template(self) -> dict | None:
        if len(self._pending) != 1:
            return None
        key, pending = next(iter(self._pending.items()))
        if pending.future.done():
            return None
        target = {"id": uuid.uuid4().hex, "question_id": key}
        if pending.event["kind"] == "permission":
            return {"cmd": "permission", **target, "decision": "<allow or reject>"}
        answers = {q["id"]: "COPY_CHOICE" if q["choices"] else "YOUR_ANSWER" for q in pending.event["questions"]}
        return {"cmd": "answer", **target, "answers": answers}

    async def park(self, event: dict) -> list[str] | None:
        if self._closed:
            return None
        key = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self._pending[key] = _Pending(event, future)
        try:
            self.emit({"event": "question", "turn_id": self.turn_id, "question_id": key, **event})
            return await future
        finally:
            self._pending.pop(key, None)
            self._finished.setdefault(key, "question_cancelled")

    def close(self) -> None:
        self._closed = True
        for key, pending in self._pending.items():
            self._finished[key] = "question_cancelled"
            if not pending.future.done():
                pending.future.set_result(None)
        self._pending.clear()

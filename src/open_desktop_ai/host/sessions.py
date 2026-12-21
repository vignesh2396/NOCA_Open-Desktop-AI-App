"""Session and task manager preserving conversation continuity across turns."""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class TaskRecord:
    task_id: str
    session_id: str
    runtime_id: str
    model: str | None
    instruction: str
    status: str = "queued"  # queued | running | completed | failed | cancelled
    final_text: str = ""
    error: str | None = None
    steps: int = 0
    actions: list[dict[str, Any]] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    @property
    def elapsed_ms(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0.0, (end - self.started_at) * 1000.0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "runtime_id": self.runtime_id,
            "model": self.model,
            "instruction": self.instruction,
            "status": self.status,
            "final_text": self.final_text,
            "error": self.error,
            "steps": self.steps,
            "actions": self.actions,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_ms": round(self.elapsed_ms, 2),
        }


@dataclass
class ConversationSession:
    session_id: str
    created_at: float = field(default_factory=time.time)
    messages: list[dict[str, str]] = field(default_factory=list)
    task_ids: list[str] = field(default_factory=list)


class SessionManager:
    """In-memory session history and execution timeline for the running desktop app."""

    def __init__(self, *, max_tasks: int = 200) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, ConversationSession] = {}
        self._tasks: dict[str, TaskRecord] = {}
        self._task_order: list[str] = []
        self._max_tasks = max_tasks
        self._default_session_id = self.create_session().session_id

    @property
    def default_session_id(self) -> str:
        return self._default_session_id

    def create_session(self) -> ConversationSession:
        sid = f"ses_{uuid.uuid4().hex[:10]}"
        session = ConversationSession(session_id=sid)
        with self._lock:
            self._sessions[sid] = session
        return session

    def get_or_create_session(self, session_id: str | None = None) -> ConversationSession:
        with self._lock:
            if session_id and session_id in self._sessions:
                return self._sessions[session_id]
            sid = session_id or self._default_session_id
            if sid not in self._sessions:
                self._sessions[sid] = ConversationSession(session_id=sid)
            return self._sessions[sid]

    def history_for(self, session_id: str) -> tuple[dict[str, str], ...]:
        with self._lock:
            sess = self._sessions.get(session_id)
            return tuple(dict(m) for m in sess.messages) if sess else ()

    def create_task(
        self,
        *,
        session_id: str | None,
        runtime_id: str,
        model: str | None,
        instruction: str,
    ) -> TaskRecord:
        sess = self.get_or_create_session(session_id)
        tid = f"tsk_{uuid.uuid4().hex[:10]}"
        task = TaskRecord(
            task_id=tid,
            session_id=sess.session_id,
            runtime_id=runtime_id,
            model=model,
            instruction=instruction,
            status="running",
        )
        with self._lock:
            self._tasks[tid] = task
            self._task_order.append(tid)
            sess.task_ids.append(tid)
            sess.messages.append({"role": "user", "content": instruction})
            while len(self._task_order) > self._max_tasks:
                old_id = self._task_order.pop(0)
                self._tasks.pop(old_id, None)
        return task

    def complete_task(
        self,
        task_id: str,
        *,
        status: str,
        final_text: str = "",
        error: str | None = None,
        steps: int = 0,
        actions: list[dict[str, Any]] | None = None,
    ) -> TaskRecord | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            task.status = status
            task.final_text = final_text
            task.error = error
            task.steps = steps
            task.actions = list(actions or [])
            task.finished_at = time.time()
            sess = self._sessions.get(task.session_id)
            if sess is not None and final_text:
                sess.messages.append({"role": "assistant", "content": final_text})
            return task

    def list_tasks(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            ids = list(self._task_order[-limit:])
            items = [self._tasks[i].to_dict() for i in reversed(ids) if i in self._tasks]
        return items

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return task.to_dict() if task else None

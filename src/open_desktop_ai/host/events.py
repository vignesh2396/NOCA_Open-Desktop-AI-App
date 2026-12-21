"""Thread-safe event bus with bounded history and asyncio subscriber fan-out."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from open_desktop_ai.safety import redact_value


@dataclass(frozen=True)
class HostEvent:
    seq: int
    kind: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    timestamp_s: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "kind": self.kind,
            "message": self.message,
            "data": self.data,
            "timestamp_s": self.timestamp_s,
        }


class EventBus:
    """Broadcasts redacted host/runtime/lifecycle events to SSE subscribers."""

    def __init__(self, *, max_history: int = 300) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._history: deque[HostEvent] = deque(maxlen=max_history)
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[HostEvent]]] = []

    def publish(self, kind: str, message: str, data: dict[str, Any] | None = None) -> HostEvent:
        safe_data = redact_value(dict(data or {}))
        assert isinstance(safe_data, dict)
        with self._lock:
            self._seq += 1
            event = HostEvent(seq=self._seq, kind=kind, message=redact_value(message) if isinstance(message, str) else str(message), data=safe_data)  # type: ignore[arg-type]
            self._history.append(event)
            subs = list(self._subscribers)
        for loop, queue in subs:
            try:
                loop.call_soon_threadsafe(self._safe_put, queue, event)
            except RuntimeError:
                pass
        return event

    @staticmethod
    def _safe_put(queue: asyncio.Queue[HostEvent], event: HostEvent) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            pass

    def recent(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._history)[-limit:]
        return [e.to_dict() for e in items]

    async def subscribe(self) -> AsyncIterator[HostEvent]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[HostEvent] = asyncio.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append((loop, queue))
        try:
            while True:
                event = await queue.get()
                yield event
        finally:
            with self._lock:
                self._subscribers = [(lp, q) for lp, q in self._subscribers if q is not queue]

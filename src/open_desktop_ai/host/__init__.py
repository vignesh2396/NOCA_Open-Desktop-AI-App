"""Loopback-only authenticated application host for Open Desktop AI."""

from .events import EventBus, HostEvent
from .service import AUTH_HEADER, OpenDesktopHost
from .sessions import ConversationSession, SessionManager, TaskRecord

__all__ = [
    "AUTH_HEADER",
    "ConversationSession",
    "EventBus",
    "HostEvent",
    "OpenDesktopHost",
    "SessionManager",
    "TaskRecord",
]

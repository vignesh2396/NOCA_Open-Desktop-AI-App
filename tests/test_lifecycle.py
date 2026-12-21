"""Unit tests for ControllerLifecycleManager."""

from __future__ import annotations

from pathlib import Path

import pytest

from open_desktop_ai.automation import (
    ControllerConnection,
    ControllerLifecycleManager,
    LifecycleState,
)
from open_desktop_ai.safety import SafetyGuard


class _FakeProc:
    def __init__(self, pid: int = 12345) -> None:
        self.pid = pid
        self.alive = True

    def poll(self) -> int | None:
        return None if self.alive else 1


class _FakeHost:
    def __init__(self, **kwargs) -> None:
        self.starts = 0
        self.stops = 0
        self._proc: _FakeProc | None = None
        self.port = 50000 + kwargs.get("offset", 0)

    def start(self) -> ControllerConnection:
        self.starts += 1
        self._proc = _FakeProc(pid=10000 + self.starts)
        return ControllerConnection(
            base_url=f"https://127.0.0.1:{self.port}",
            ca_file=Path("dummy-ca.pem"),
            bearer_token="fake-token",
            host="127.0.0.1",
            port=self.port,
            startup_ms=12.5,
        )

    def stop(self) -> None:
        self.stops += 1
        if self._proc is not None:
            self._proc.alive = False
            self._proc = None


class _FakeClient:
    def __init__(self, **kwargs) -> None:
        self._closed = False
        self.health_calls = 0

    def health_ready(self) -> dict:
        self.health_calls += 1
        return {"ready": True}

    def close(self) -> None:
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def test_lifecycle_reuses_warm_controller_without_restart():
    created_hosts: list[_FakeHost] = []

    def host_factory(**kwargs):
        h = _FakeHost(offset=len(created_hosts))
        created_hosts.append(h)
        return h

    mgr = ControllerLifecycleManager(
        safety=SafetyGuard(enabled=True),
        host_factory=host_factory,
        client_factory=_FakeClient,
        health_interval_s=60.0,
    )
    assert mgr.state == LifecycleState.STOPPED

    c1 = mgr.ensure_started(start_monitor=False)
    c2 = mgr.ensure_started(start_monitor=False)
    assert c1.base_url == c2.base_url
    assert len(created_hosts) == 1
    assert mgr.state == LifecycleState.READY

    mgr.enter_busy()
    assert mgr.state == LifecycleState.BUSY
    mgr.exit_busy()
    assert mgr.state == LifecycleState.READY

    mgr.shutdown()
    assert mgr.state == LifecycleState.STOPPED
    assert created_hosts[0].stops == 1


def test_lifecycle_detects_unexpected_crash_and_increments_epoch():
    hosts: list[_FakeHost] = []

    def host_factory(**kwargs):
        h = _FakeHost(offset=len(hosts))
        hosts.append(h)
        return h

    mgr = ControllerLifecycleManager(
        safety=SafetyGuard(enabled=True),
        host_factory=host_factory,
        client_factory=_FakeClient,
    )
    mgr.ensure_started(start_monitor=False)
    epoch_before = mgr.observation_epoch

    # Simulate unexpected process crash.
    assert hosts[0]._proc is not None
    hosts[0]._proc.alive = False

    health = mgr.check_health()
    assert health["ok"] is False
    assert mgr.state == LifecycleState.FAILED
    assert mgr.observation_epoch > epoch_before

    # Recovery restarts cleanly and bumps epoch again (never replays stale state).
    mgr.recover()
    assert mgr.state == LifecycleState.READY
    assert len(hosts) == 2
    assert mgr.observation_epoch > epoch_before + 1
    mgr.shutdown()


def test_lifecycle_refuses_non_loopback():
    with pytest.raises(ValueError, match="non-loopback"):
        ControllerLifecycleManager(host="0.0.0.0")

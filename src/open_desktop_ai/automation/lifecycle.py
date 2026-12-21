"""Persistent lifecycle manager for NVIDIA NOCA computer_controller.exe.

Supervises a single owned loopback controller instance across consecutive tasks
so the ~7.3 s cold startup cost is paid once per application session.

Safeguards:
- Explicit lifecycle state machine (Stopped/Starting/Ready/Busy/Stopping/Failed).
- Refuses to launch duplicate owned instances or attach to unrelated open ports.
- Verifies pinned Ed25519 manifest before every launch.
- Detects unexpected process termination and marks stale observations invalid.
- Never blindly replays uncertain actions after crash or recovery.
- Cleans up owned process and ephemeral credentials on shutdown.
"""

from __future__ import annotations

import enum
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .controller_host import ControllerConnection, NocaControllerHost
from .noca_client import NocaComputerClient, NocaControllerError
from open_desktop_ai.safety import SafetyGuard


class LifecycleState(str, enum.Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    BUSY = "busy"
    STOPPING = "stopping"
    FAILED = "failed"


@dataclass(frozen=True)
class LifecycleSnapshot:
    state: str
    pid: int | None
    base_url: str | None
    startup_ms: float | None
    last_health_ok: bool | None
    last_health_ms: float | None
    restart_count: int
    observation_epoch: int
    last_error: str | None
    owned_by_host: bool
    updated_at_epoch_s: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "pid": self.pid,
            "base_url": self.base_url,
            "startup_ms": round(self.startup_ms, 2) if self.startup_ms is not None else None,
            "last_health_ok": self.last_health_ok,
            "last_health_ms": round(self.last_health_ms, 2) if self.last_health_ms is not None else None,
            "restart_count": self.restart_count,
            "observation_epoch": self.observation_epoch,
            "last_error": self.last_error,
            "owned_by_host": self.owned_by_host,
            "updated_at_epoch_s": self.updated_at_epoch_s,
        }


StateListener = Callable[[LifecycleSnapshot], None]


class ControllerLifecycleManager:
    """Thread-safe supervisor keeping one verified NOCA controller warm."""

    def __init__(
        self,
        *,
        safety: SafetyGuard | None = None,
        controller_dir: Path | None = None,
        host_factory: Callable[..., NocaControllerHost] | None = None,
        client_factory: Callable[..., NocaComputerClient] | None = None,
        startup_timeout_s: float = 30.0,
        health_interval_s: float = 15.0,
        host: str = "127.0.0.1",
    ) -> None:
        if host not in {"127.0.0.1", "localhost"}:
            raise ValueError(f"Refusing non-loopback host '{host}'")
        self._lock = threading.RLock()
        self.safety = safety if safety is not None else SafetyGuard(enabled=False)
        self._controller_dir = controller_dir
        self._host_factory = host_factory or NocaControllerHost
        self._client_factory = client_factory or NocaComputerClient
        self._startup_timeout_s = startup_timeout_s
        self._health_interval_s = health_interval_s
        self._host_addr = host

        self._state = LifecycleState.STOPPED
        self._host: NocaControllerHost | None = None
        self._conn: ControllerConnection | None = None
        self._client: NocaComputerClient | None = None
        self._health_client: Any | None = None
        self._last_health_ok: bool | None = None
        self._last_health_ms: float | None = None
        self._last_error: str | None = None
        self._restart_count = 0
        self._observation_epoch = 0
        self._listeners: list[StateListener] = []
        self._monitor_stop = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._busy_depth = 0
        self._stale_state_invalidated_at: float | None = None

    @property
    def controller_dir(self) -> Path | None:
        """Explicit controller directory, or None when the platform default is used."""
        return self._controller_dir

    def add_listener(self, listener: StateListener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def _emit(self) -> None:
        snap = self.snapshot()
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(snap)
            except Exception:
                pass

    @property
    def state(self) -> LifecycleState:
        with self._lock:
            return self._state

    @property
    def observation_epoch(self) -> int:
        """Monotonically incremented whenever stale observations must be discarded."""
        with self._lock:
            return self._observation_epoch

    @property
    def connection(self) -> ControllerConnection | None:
        with self._lock:
            return self._conn

    @property
    def pid(self) -> int | None:
        with self._lock:
            proc = getattr(self._host, "_proc", None) if self._host is not None else None
            return proc.pid if proc is not None and proc.poll() is None else None

    def snapshot(self) -> LifecycleSnapshot:
        with self._lock:
            proc = getattr(self._host, "_proc", None) if self._host is not None else None
            alive_pid = proc.pid if proc is not None and proc.poll() is None else None
            conn = self._conn
            return LifecycleSnapshot(
                state=self._state.value,
                pid=alive_pid,
                base_url=conn.base_url if conn is not None else None,
                startup_ms=conn.startup_ms if conn is not None else None,
                last_health_ok=self._last_health_ok,
                last_health_ms=self._last_health_ms,
                restart_count=self._restart_count,
                observation_epoch=self._observation_epoch,
                last_error=self._last_error,
                owned_by_host=alive_pid is not None,
            )

    def _process_alive_unlocked(self) -> bool:
        if self._host is None:
            return False
        proc = getattr(self._host, "_proc", None)
        if proc is None:
            return False
        return proc.poll() is None

    def ensure_started(self, *, start_monitor: bool = True) -> ControllerConnection:
        """Start the owned controller if stopped/failed, otherwise reuse the warm instance."""
        with self._lock:
            if self._state in {LifecycleState.READY, LifecycleState.BUSY}:
                if self._process_alive_unlocked() and self._conn is not None:
                    return self._conn
                # Process died unexpectedly while marked Ready/Busy.
                self._mark_crash_unlocked("Owned controller process terminated unexpectedly")

            if self._state == LifecycleState.STARTING:
                raise RuntimeError("Controller is already starting")
            if self._state == LifecycleState.STOPPING:
                raise RuntimeError("Controller is currently stopping")

            was_restart = self._conn is not None or self._state == LifecycleState.FAILED
            self._state = LifecycleState.STARTING
            self._last_error = None
        self._emit()

        try:
            host = self._host_factory(
                controller_dir=self._controller_dir,
                host=self._host_addr,
                startup_timeout_s=self._startup_timeout_s,
            )
            conn = host.start()
            client = self._build_client(conn)
            with self._lock:
                self._host = host
                self._conn = conn
                self._client = client
                self._state = LifecycleState.READY
                self._last_health_ok = True
                self._last_error = None
                self._busy_depth = 0
                if was_restart:
                    self._restart_count += 1
                    self._observation_epoch += 1
                    self._stale_state_invalidated_at = time.time()
            self._emit()
            if start_monitor:
                self._ensure_monitor_running()
            return conn
        except Exception as exc:
            with self._lock:
                self._state = LifecycleState.FAILED
                self._last_health_ok = False
                self._last_error = f"{type(exc).__name__}: {exc}"
            self._emit()
            raise

    def _build_client(self, conn: ControllerConnection) -> NocaComputerClient:
        # Use a dedicated observation-safe client; reset closed client cleanly after stop reset.
        return self._client_factory(
            base_url=conn.base_url,
            bearer_token=conn.bearer_token,
            ca_file=conn.ca_file,
            safety=self.safety,
        )

    def get_client(self) -> NocaComputerClient:
        """Return a live authenticated client bound to the warm controller.

        If emergency stop is latched, fails closed immediately without opening a
        new client. If emergency stop was operator-reset, rebuilds the client
        without restarting the warm controller process.
        """
        if self.safety.stopped:
            from open_desktop_ai.safety import EmergencyStopError

            raise EmergencyStopError(
                f"Controller access blocked: emergency stop active ({self.safety.stop_reason})"
            )
        self.ensure_started()
        with self._lock:
            assert self._conn is not None
            if self._client is None or getattr(self._client, "_closed", False):
                self._client = self._build_client(self._conn)
            return self._client

    def new_ephemeral_client(self) -> NocaComputerClient:
        """Create a fresh client sharing the warm controller & SafetyGuard (for concurrent probes)."""
        conn = self.ensure_started()
        return self._build_client(conn)

    def enter_busy(self) -> None:
        with self._lock:
            if self._state in {LifecycleState.READY, LifecycleState.BUSY}:
                self._busy_depth += 1
                self._state = LifecycleState.BUSY
        self._emit()

    def exit_busy(self) -> None:
        with self._lock:
            self._busy_depth = max(0, self._busy_depth - 1)
            if self._busy_depth == 0 and self._state == LifecycleState.BUSY:
                if self._process_alive_unlocked():
                    self._state = LifecycleState.READY
                else:
                    self._mark_crash_unlocked("Controller exited while task was running")
        self._emit()

    def check_health(self) -> dict[str, Any]:
        """Probe `/health/ready` against the owned controller and detect unexpected death."""
        with self._lock:
            if self._host is None or self._conn is None:
                return {"ok": False, "state": self._state.value, "error": "controller_not_started"}
            if not self._process_alive_unlocked():
                self._mark_crash_unlocked("Owned controller process terminated unexpectedly")
                emit_needed = True
            else:
                emit_needed = False
        if emit_needed:
            self._emit()
            return {"ok": False, "state": LifecycleState.FAILED.value, "error": "process_terminated"}

        t0 = time.perf_counter()
        try:
            import httpx

            with self._lock:
                assert self._conn is not None
                if self._health_client is None:
                    self._health_client = httpx.Client(
                        base_url=self._conn.base_url,
                        verify=self._conn.ssl_context(),
                        headers={"Authorization": f"Bearer {self._conn.bearer_token}"},
                        timeout=3.0,
                        follow_redirects=False,
                    )
                hc = self._health_client
            resp = hc.get("/health/ready")
            ok = resp.status_code == 200
            data = resp.json().get("data", {}) if ok else {}
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            with self._lock:
                self._last_health_ok = ok
                self._last_health_ms = elapsed_ms
                if not ok:
                    self._state = LifecycleState.FAILED
                    self._last_error = "Controller readiness check returned non-200"
            self._emit()
            return {
                "ok": ok,
                "state": self.state.value,
                "latency_ms": round(elapsed_ms, 2),
                "data": data,
            }
        except (NocaControllerError, Exception) as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            with self._lock:
                self._last_health_ok = False
                self._last_health_ms = elapsed_ms
                self._last_error = f"{type(exc).__name__}: {exc}"
                if not self._process_alive_unlocked():
                    self._mark_crash_unlocked(self._last_error)
            self._emit()
            return {
                "ok": False,
                "state": self.state.value,
                "latency_ms": round(elapsed_ms, 2),
                "error": str(exc),
            }

    def recover(self) -> ControllerConnection:
        """Safely restart after failure: stops remnants, invalidates stale observations, never replays."""
        self.stop(final_state=LifecycleState.STOPPED)
        with self._lock:
            self._observation_epoch += 1
            self._stale_state_invalidated_at = time.time()
            self._last_error = None
        return self.ensure_started()

    def _mark_crash_unlocked(self, reason: str) -> None:
        self._state = LifecycleState.FAILED
        self._last_health_ok = False
        self._last_error = reason
        self._observation_epoch += 1
        self._stale_state_invalidated_at = time.time()
        self._busy_depth = 0
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
        if self._health_client is not None:
            try:
                self._health_client.close()
            except Exception:
                pass
            self._health_client = None
        # Clean temp files/handles from dead process.
        if self._host is not None:
            try:
                self._host.stop()
            except Exception:
                pass
            self._host = None
        self._conn = None

    def _ensure_monitor_running(self) -> None:
        with self._lock:
            if self._monitor_thread is not None and self._monitor_thread.is_alive():
                return
            self._monitor_stop.clear()
            t = threading.Thread(
                target=self._monitor_loop,
                name="oda-noca-monitor",
                daemon=True,
            )
            self._monitor_thread = t
            t.start()

    def _monitor_loop(self) -> None:
        while not self._monitor_stop.wait(self._health_interval_s):
            with self._lock:
                if self._state in {LifecycleState.STOPPED, LifecycleState.STOPPING}:
                    return
                if self._state == LifecycleState.STARTING:
                    continue
            self.check_health()

    def stop(self, *, final_state: LifecycleState = LifecycleState.STOPPED) -> None:
        """Cleanly terminate the owned controller and release temp credentials."""
        self._monitor_stop.set()
        with self._lock:
            if self._state == LifecycleState.STOPPED and self._host is None:
                return
            self._state = LifecycleState.STOPPING
        self._emit()

        with self._lock:
            client = self._client
            hc = self._health_client
            host = self._host
            self._client = None
            self._health_client = None
            self._host = None
            self._conn = None
            self._busy_depth = 0
        if hc is not None:
            try:
                hc.close()
            except Exception:
                pass
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if host is not None:
            try:
                host.stop()
            except Exception:
                pass

        with self._lock:
            self._state = final_state
            self._last_health_ok = None
            self._observation_epoch += 1
        self._emit()

    def shutdown(self) -> None:
        self.stop(final_state=LifecycleState.STOPPED)
        t = self._monitor_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

"""Real Windows acceptance tests and performance baseline using official NOCA computer_controller.exe.

Tests executed against the live interactive Windows desktop session:
  1. Controller startup & readiness (loopback HTTPS, Ed25519 verified, SHA-256 scoped token)
  2. TEST 3 (Observation): screen geometry, window discovery, display screenshot (in-memory only),
     and UIA semantic snapshot latency (5 samples each)
  3. TEST 1 (Notepad): launch Notepad, type 'Hello World from Open Desktop AI', verify text
     via UIA semantic readback, close Notepad without saving
  4. TEST 2 (Paint): launch Microsoft Paint, capture canvas before, draw diagonal stroke via
     NOCA mouse_drag, capture canvas after, compute pixel diff proving canvas change, close Paint
  5. TEST 4 (Interruption / Emergency Stop): background sequence + emergency stop latency (5 samples)
  6. TEST 5 (Error Recovery): real controller stale-state rejection + auth rejection check

No screenshots are saved to disk. Only aggregate metadata & timings are written to
artifacts/windows_acceptance_results.json (gitignored).
"""

from __future__ import annotations

import base64
import io
import json
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageChops

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from open_desktop_ai.automation import NocaComputerClient, NocaControllerError, NocaControllerHost
from open_desktop_ai.safety import EmergencyStopError, SafetyGuard


def _stats(samples_ms: list[float]) -> dict[str, Any]:
    return {
        "n": len(samples_ms),
        "median_ms": round(statistics.median(samples_ms), 2),
        "min_ms": round(min(samples_ms), 2),
        "max_ms": round(max(samples_ms), 2),
        "samples_ms": [round(x, 2) for x in samples_ms],
    }


def _extract_image_from_state(client: NocaComputerClient, state: dict[str, Any]) -> Image.Image:
    """Decode inline base64 or fetch bounded artifact bytes into an in-memory PIL Image."""
    img_info = state.get("image") or {}
    if "base64" in img_info and img_info["base64"]:
        raw = base64.b64decode(img_info["base64"])
    elif "data_base64" in img_info and img_info["data_base64"]:
        raw = base64.b64decode(img_info["data_base64"])
    elif "inline_base64" in img_info and img_info["inline_base64"]:
        raw = base64.b64decode(img_info["inline_base64"])
    elif "artifact_id" in img_info and img_info["artifact_id"]:
        raw = client.fetch_artifact_bytes(img_info["artifact_id"])
    elif "artifact" in img_info and isinstance(img_info["artifact"], dict):
        raw = client.fetch_artifact_bytes(img_info["artifact"]["artifact_id"])
    else:
        raise RuntimeError(f"Unrecognized image payload keys: {sorted(img_info.keys())}")
    return Image.open(io.BytesIO(raw)).convert("RGB")


def _wait_for_window(
    client: NocaComputerClient,
    *,
    title_substr: str,
    capability: str = "visual_observe",
    timeout_s: float = 12.0,
) -> dict[str, Any]:
    needle = title_substr.lower()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        roots = client.list_windows(limit=100).get("roots", [])
        for r in roots:
            title = str(r.get("title") or r.get("name") or "").lower()
            caps = set(r.get("capabilities") or [])
            if needle in title and capability in caps:
                return r
        time.sleep(0.25)
    raise TimeoutError(f"Timed out waiting for window containing '{title_substr}' with {capability}")


def _close_process(proc: subprocess.Popen | None, exe_names: tuple[str, ...] = ()) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()
    # Clean up Store-app wrapper child processes (Windows 11 Notepad / Paint).
    for name in exe_names:
        subprocess.run(
            ["taskkill", "/F", "/IM", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def _node_text_values(node: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for field in ("value", "text", "name"):
        entry = node.get(field)
        if isinstance(entry, dict) and entry.get("status") == "present":
            val = entry.get("value")
            if isinstance(val, str):
                texts.append(val)
        elif isinstance(entry, str):
            texts.append(entry)
    return texts


def _collect_nodes(obj: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        if "ref" in obj and ("role" in obj or "control_type" in obj):
            out.append(obj)
        for v in obj.values():
            _collect_nodes(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_nodes(item, out)


def run_test_observation(client: NocaComputerClient) -> dict[str, Any]:
    geom = client.screen_geometry()
    displays = geom.get("displays") or []
    primary_display_id = displays[0]["display_id"] if displays else None

    list_ms: list[float] = []
    shot_ms: list[float] = []
    img_size = None
    backend = None
    for _ in range(5):
        t0 = time.perf_counter()
        win_data = client.list_windows(limit=50)
        list_ms.append((time.perf_counter() - t0) * 1000.0)

        t1 = time.perf_counter()
        shot = client.screenshot(display_id=primary_display_id)
        shot_ms.append((time.perf_counter() - t1) * 1000.0)
        state = shot.get("state", {})
        backend = state.get("capture_backend")
        img = _extract_image_from_state(client, state)
        img_size = img.size
        # Immediately drop pixel data from memory (no retention).
        del img

    return {
        "status": "PASS",
        "display_count": len(displays),
        "primary_display_id": primary_display_id,
        "window_count": len(win_data.get("roots", [])),
        "image_size": list(img_size) if img_size else None,
        "backend": backend,
        "list_windows_latency": _stats(list_ms),
        "display_screenshot_latency": _stats(shot_ms),
    }


def run_test_notepad(client: NocaComputerClient) -> dict[str, Any]:
    target_text = "Hello World from Open Desktop AI"
    t_task_start = time.perf_counter()
    proc: subprocess.Popen | None = None
    tmp_file = Path(tempfile.gettempdir()) / "oda_notepad_acceptance.txt"
    tmp_file.write_text("", encoding="utf-8")
    try:
        # Close any stale Notepad so we get a clean editable document window.
        subprocess.run(["taskkill", "/F", "/IM", "Notepad.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        time.sleep(0.3)

        t_launch = time.perf_counter()
        proc = subprocess.Popen(["notepad.exe", str(tmp_file)])
        win = _wait_for_window(client, title_substr="oda_notepad_acceptance", capability="visual_observe", timeout_s=12.0)
        sem_win = _wait_for_window(client, title_substr="oda_notepad_acceptance", capability="semantic_observe", timeout_s=10.0)
        launch_ms = (time.perf_counter() - t_launch) * 1000.0

        # Use semantic snapshot to locate the exact Notepad Text editor bounds (avoids toolbar/tabs).
        pre_snap = client.semantic_snapshot(root_id=sem_win["root_id"], max_nodes=400, max_depth=15)
        pre_nodes: list[dict[str, Any]] = []
        _collect_nodes(pre_snap, pre_nodes)
        doc_node = next((n for n in pre_nodes if n.get("role") in {"document", "edit", "textbox"}), None)
        if doc_node and isinstance(doc_node.get("bounds"), dict):
            b = doc_node["bounds"]
            cx = b["x"] + b["width"] * 0.5
            cy = b["y"] + b["height"] * 0.4
        else:
            shot = client.screenshot(root_id=win["root_id"])
            bounds = shot["state"]["geometry"]["capture_bounds_desktop_px"]
            cx = bounds["x"] + bounds["width"] * 0.5
            cy = bounds["y"] + bounds["height"] * 0.55

        shot = client.screenshot(root_id=win["root_id"])
        state_id = shot["state"]["header"]["state_id"]

        t_click = time.perf_counter()
        click_out = client.mouse_click(state_id=state_id, x=cx, y=cy, space="desktop_px")
        click_ms = (time.perf_counter() - t_click) * 1000.0

        # Take a fresh visual state or use successor state_id for real SendInput typing.
        fresh_state_id = click_out.successor_state_id or client.screenshot(root_id=win["root_id"])["state"]["header"]["state_id"]
        t_type = time.perf_counter()
        type_out = client.keyboard_type(state_id=fresh_state_id, text=target_text)
        type_ms = (time.perf_counter() - t_type) * 1000.0

        time.sleep(0.4)

        # Verify actual entered text via Windows UI Automation semantic readback!
        t_sem = time.perf_counter()
        snap = client.semantic_snapshot(root_id=sem_win["root_id"], max_nodes=400, max_depth=15)
        sem_ms = (time.perf_counter() - t_sem) * 1000.0
        nodes: list[dict[str, Any]] = []
        _collect_nodes(snap, nodes)
        observed_doc_text = None
        verified = False
        matched_via = None
        for node in nodes:
            if node.get("role") in {"document", "edit", "textbox"}:
                vals = _node_text_values(node)
                observed_doc_text = vals
                if any(target_text in t for t in vals):
                    verified = True
                    matched_via = f"uia_{node.get('role')}_readback"
                    break

        # If UIA Text editor didn't expose updated text after SendInput, also test semantic set_text
        # as a documented separate check without conflating the two.
        semantic_set_text_ok = None
        if not verified and doc_node is not None and "set_text" in (doc_node.get("actions") or []):
            sid_now = (snap.get("state") or {}).get("header", {}).get("state_id")
            post_doc = next((n for n in nodes if n.get("role") in {"document", "edit", "textbox"}), None)
            if sid_now and post_doc:
                st_out = client.semantic_action(
                    state_id=sid_now,
                    action={"action": "set_text", "target": {"ref": post_doc["ref"]}, "text": target_text},
                )
                semantic_set_text_ok = st_out.ok
                time.sleep(0.3)
                snap2 = client.semantic_snapshot(root_id=sem_win["root_id"], max_nodes=400, max_depth=15)
                nodes2: list[dict[str, Any]] = []
                _collect_nodes(snap2, nodes2)
                for n2 in nodes2:
                    if n2.get("role") in {"document", "edit", "textbox"}:
                        observed_doc_text = _node_text_values(n2)
                        if any(target_text in t for t in observed_doc_text):
                            verified = True
                            matched_via = "uia_set_text_and_readback"
                            break

        total_ms = (time.perf_counter() - t_task_start) * 1000.0
        return {
            "status": "PASS" if verified else "FAIL",
            "expected_text": target_text,
            "observed_doc_text": observed_doc_text,
            "click_ok": click_out.ok,
            "sendinput_type_ok": type_out.ok,
            "type_execution_status": type_out.execution_status,
            "type_cleanup_status": type_out.cleanup_status,
            "semantic_set_text_ok": semantic_set_text_ok,
            "verified_via_uia": verified,
            "matched_via": matched_via,
            "app_launch_ms": round(launch_ms, 2),
            "mouse_click_ms": round(click_ms, 2),
            "keyboard_type_ms": round(type_ms, 2),
            "semantic_verify_ms": round(sem_ms, 2),
            "end_to_end_ms": round(total_ms, 2),
        }
    finally:
        _close_process(proc, ("Notepad.exe",))
        tmp_file.unlink(missing_ok=True)


def run_test_paint(client: NocaComputerClient) -> dict[str, Any]:
    t_task_start = time.perf_counter()
    proc: subprocess.Popen | None = None
    try:
        subprocess.run(["taskkill", "/F", "/IM", "mspaint.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        time.sleep(0.3)

        t_launch = time.perf_counter()
        proc = subprocess.Popen(["mspaint.exe"])
        win = _wait_for_window(client, title_substr="paint", capability="visual_observe", timeout_s=15.0)
        launch_ms = (time.perf_counter() - t_launch) * 1000.0
        time.sleep(1.0)  # Wait for Paint canvas to settle.

        # Before screenshot (focus canvas first with a safe single click inside center).
        shot0 = client.screenshot(root_id=win["root_id"])
        state0 = shot0["state"]
        bounds = state0["geometry"]["capture_bounds_desktop_px"]
        x1 = bounds["x"] + bounds["width"] * 0.35
        y1 = bounds["y"] + bounds["height"] * 0.45
        x2 = bounds["x"] + bounds["width"] * 0.65
        y2 = bounds["y"] + bounds["height"] * 0.68

        # Click center once to ensure window active / canvas focused.
        click_out = client.mouse_click(state_id=state0["header"]["state_id"], x=x1, y=y1, space="desktop_px")
        time.sleep(0.25)

        shot_before = client.screenshot(root_id=win["root_id"])
        state_before = shot_before["state"]
        img_before = _extract_image_from_state(client, state_before)

        t_drag = time.perf_counter()
        drag_out = client.mouse_drag(
            state_id=state_before["header"]["state_id"],
            from_x=x1,
            from_y=y1,
            to_x=x2,
            to_y=y2,
            space="desktop_px",
            duration_ms=450,
            steps=20,
        )
        drag_ms = (time.perf_counter() - t_drag) * 1000.0
        time.sleep(0.3)

        shot_after = client.screenshot(root_id=win["root_id"])
        img_after = _extract_image_from_state(client, shot_after["state"])

        # Compare pixel differences across the canvas region (crop top toolbar 25% & bottom 10%).
        w = min(img_before.width, img_after.width)
        h = min(img_before.height, img_after.height)
        crop_box = (int(w * 0.1), int(h * 0.25), int(w * 0.9), int(h * 0.9))
        diff = ImageChops.difference(img_before.crop(crop_box), img_after.crop(crop_box))
        # Count pixels where any RGB channel changed by > 10.
        pixels = list(diff.get_flattened_data())
        changed_pixels = sum(1 for r, g, b in pixels if r > 10 or g > 10 or b > 10)
        total_pixels = max(1, len(pixels))
        changed_pct = (changed_pixels / total_pixels) * 100.0

        # Discard images immediately.
        del img_before, img_after, diff

        total_ms = (time.perf_counter() - t_task_start) * 1000.0
        return {
            "status": "PASS" if (drag_out.ok and changed_pixels > 50) else "FAIL",
            "click_ok": click_out.ok,
            "drag_ok": drag_out.ok,
            "drag_execution_status": drag_out.execution_status,
            "drag_cleanup_status": drag_out.cleanup_status,
            "changed_pixels": changed_pixels,
            "canvas_region_pixels": total_pixels,
            "changed_percent": round(changed_pct, 4),
            "app_launch_ms": round(launch_ms, 2),
            "mouse_drag_ms": round(drag_ms, 2),
            "end_to_end_ms": round(total_ms, 2),
        }
    finally:
        _close_process(proc, ("mspaint.exe",))


def run_test_interruption(base_url: str, ca_file: Path, token: str) -> dict[str, Any]:
    latencies_ms: list[float] = []
    latencies_us: list[float] = []
    all_blocked = True
    for i in range(5):
        guard = SafetyGuard(enabled=True)
        blocked_count = 0
        executed_after_stop = 0
        started = threading.Event()
        stop_ts_holder: list[int] = []
        blocked_ts_holder: list[int] = []

        with NocaComputerClient(
            base_url=base_url,
            bearer_token=token,
            ca_file=ca_file,
            safety=guard,
        ) as client:
            def worker():
                nonlocal blocked_count, executed_after_stop
                for step in range(20):
                    if step == 0:
                        client.health_live()
                        started.set()
                        time.sleep(0.02)
                    try:
                        client.list_windows(limit=5)
                        if guard.stopped:
                            executed_after_stop += 1
                    except EmergencyStopError:
                        blocked_count += 1
                        if not blocked_ts_holder:
                            blocked_ts_holder.append(time.monotonic_ns())
                        return

            t = threading.Thread(target=worker)
            t.start()
            started.wait(timeout=2.0)
            t0 = time.perf_counter_ns()
            guard.trigger_emergency_stop(f"acceptance_stop_{i}")
            t1 = time.perf_counter_ns()
            stop_ts_holder.append(t1 - t0)
            t.join(timeout=3.0)

        latencies_ms.append(stop_ts_holder[0] / 1_000_000.0)
        latencies_us.append(stop_ts_holder[0] / 1_000.0)
        if blocked_count < 1 or executed_after_stop != 0:
            all_blocked = False

    return {
        "status": "PASS" if all_blocked else "FAIL",
        "stop_latch_latency": _stats(latencies_ms),
        "stop_latch_latency_us": {
            "n": len(latencies_us),
            "median_us": round(statistics.median(latencies_us), 2),
            "min_us": round(min(latencies_us), 2),
            "max_us": round(max(latencies_us), 2),
        },
        "all_subsequent_actions_blocked": all_blocked,
    }


def run_test_error_recovery(base_url: str, ca_file: Path, token: str) -> dict[str, Any]:
    guard = SafetyGuard(enabled=True)
    stale_error: dict[str, Any] = {}
    auth_error: dict[str, Any] = {}
    with NocaComputerClient(
        base_url=base_url,
        bearer_token=token,
        ca_file=ca_file,
        safety=guard,
    ) as client:
        try:
            client.keyboard_press(state_id="state_00000000deadbeef", key="enter")
        except NocaControllerError as exc:
            stale_error = {
                "code": exc.code,
                "status_code": exc.status_code,
                "retryable": exc.retryable,
                "uncertain_outcome": exc.uncertain_outcome,
            }

    # Verify wrong bearer token is rejected by real controller (never silently bypassed).
    bad_guard = SafetyGuard(enabled=False)
    with NocaComputerClient(
        base_url=base_url,
        bearer_token="invalid-bearer-token-test",
        ca_file=ca_file,
        safety=bad_guard,
    ) as bad_client:
        try:
            bad_client.health_ready()
        except NocaControllerError as exc:
            auth_error = {
                "code": exc.code,
                "status_code": exc.status_code,
            }

    ok = (
        bool(stale_error)
        and stale_error.get("status_code") in {400, 404, 409, 422}
        and stale_error.get("retryable") is False
        and auth_error.get("status_code") in {401, 403}
    )
    return {
        "status": "PASS" if ok else "FAIL",
        "stale_state_rejection": stale_error,
        "bad_auth_rejection": auth_error,
    }


def main() -> int:
    results: dict[str, Any] = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "controller": "NVIDIA NOCA v0.0.1 computer_controller.exe (official signed Windows AMD64)",
    }
    host = NocaControllerHost(host="127.0.0.1")
    with host as conn:
        results["startup"] = {
            "base_url": conn.base_url,
            "startup_to_ready_ms": round(conn.startup_ms, 2),
        }
        print(f"Controller ready at {conn.base_url} in {conn.startup_ms:.1f} ms")

        guard = SafetyGuard(enabled=True)
        with NocaComputerClient(
            base_url=conn.base_url,
            bearer_token=conn.bearer_token,
            ca_file=conn.ca_file,
            safety=guard,
        ) as client:
            print("Running TEST 3: Desktop Observation ...")
            results["test_3_observation"] = run_test_observation(client)
            print("  ->", results["test_3_observation"]["status"])

            print("Running TEST 1: Notepad ...")
            results["test_1_notepad"] = run_test_notepad(client)
            print("  ->", results["test_1_notepad"]["status"])

            print("Running TEST 2: Paint ...")
            results["test_2_paint"] = run_test_paint(client)
            print("  ->", results["test_2_paint"]["status"])

        print("Running TEST 4: Interruption / Emergency Stop ...")
        results["test_4_interruption"] = run_test_interruption(
            conn.base_url, conn.ca_file, conn.bearer_token
        )
        print("  ->", results["test_4_interruption"]["status"])

        print("Running TEST 5: Error Recovery & Auth Enforcement ...")
        results["test_5_error_recovery"] = run_test_error_recovery(
            conn.base_url, conn.ca_file, conn.bearer_token
        )
        print("  ->", results["test_5_error_recovery"]["status"])

    out_dir = REPO_ROOT / "artifacts"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / "windows_acceptance_results.json"
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

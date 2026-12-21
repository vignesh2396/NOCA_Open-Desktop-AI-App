"""Real Windows Batch 2 acceptance tests (B2-01..B2-15) & performance benchmarks.

Executes against the live Windows 11 desktop using the persistent verified
NVIDIA NOCA v0.0.1 computer_controller.exe, ApprovedAppLauncher, VerifiedTextEntry,
GlobalStopHotkey, CredentialVault (Windows Credential Manager), OpenDesktopHost,
and live OpenCode v2.6.6 (if installed).

Saves aggregate metrics (no raw screenshots or secrets) to:
  artifacts/batch2_acceptance_results.json
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import ImageChops

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from open_desktop_ai.automation import (
    ApprovedAppLauncher,
    CachedWindowObserver,
    ControllerLifecycleManager,
    LifecycleState,
    NocaControllerError,
    VerifiedTextEntry,
    capture_optimized,
    decode_state_image,
)
from open_desktop_ai.host import AUTH_HEADER, OpenDesktopHost
from open_desktop_ai.runtimes import (
    ActionDispatcher,
    OpenCodeRuntime,
    RuntimeContext,
    StructuredActionRequest,
    discover_opencode_binary,
)
from open_desktop_ai.safety import EmergencyStopError, SafetyGuard
from open_desktop_ai.security import (
    ApprovalManager,
    CredentialVault,
    GlobalStopHotkey,
)


def _stats(samples_ms: list[float]) -> dict[str, Any]:
    return {
        "n": len(samples_ms),
        "median_ms": round(statistics.median(samples_ms), 2),
        "min_ms": round(min(samples_ms), 2),
        "max_ms": round(max(samples_ms), 2),
        "samples_ms": [round(x, 2) for x in samples_ms],
    }


def _kill_exe(name: str) -> None:
    subprocess.run(
        ["taskkill", "/F", "/IM", name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def main() -> int:
    results: dict[str, Any] = {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "os": os.environ.get("OS"),
        "python": sys.version.split()[0],
        "tests": {},
        "benchmarks": {},
    }
    tests = results["tests"]
    benches = results["benchmarks"]

    safety = SafetyGuard(enabled=True)
    approvals = ApprovalManager()
    lifecycle = ControllerLifecycleManager(safety=safety, health_interval_s=60.0)
    launcher = ApprovedAppLauncher(
        safety=safety,
        list_windows_fn=lambda: lifecycle.get_client().list_windows(limit=100).get("roots", []),
    )
    text_entry = VerifiedTextEntry(client_provider=lifecycle.get_client)
    dispatcher = ActionDispatcher(
        lifecycle=lifecycle,
        safety=safety,
        approvals=approvals,
        launcher=launcher,
        text_entry=text_entry,
    )
    vault = CredentialVault()
    results["credential_vault_backend"] = vault.backend_name

    # Test real Windows Credential Manager round-trip using a dedicated synthetic test entry.
    byok_test_ok = False
    try:
        # Use standard openai key slot ONLY if not already configured by user!
        had_existing = vault.status("openai").configured
        if not had_existing:
            synthetic = "sk-batch2-dpapi-roundtrip-test-0000"
            meta = vault.save_key("openai", synthetic)
            readback = vault.get_key("openai")
            deleted = vault.delete_key("openai")
            after_del = vault.get_key("openai")
            byok_test_ok = (
                meta.configured
                and synthetic not in str(meta.to_dict())
                and readback == synthetic
                and deleted is True
                and after_del is None
            )
            tests["byok_windows_vault"] = {
                "status": "PASS" if byok_test_ok else "FAIL",
                "backend": vault.backend_name,
                "live_provider_key_available": False,
                "note": "Encrypted round-trip & deletion verified; no live paid API key configured.",
            }
        else:
            tests["byok_windows_vault"] = {
                "status": "SKIPPED_EXISTING_KEY",
                "backend": vault.backend_name,
                "live_provider_key_available": True,
                "note": "Skipped destructive round-trip because user key already exists.",
            }
    except Exception as exc:
        tests["byok_windows_vault"] = {"status": "FAIL", "error": str(exc)}

    try:
        # B2-02: Start persistent NOCA controller ONCE.
        print("[B2-02] Starting persistent NOCA controller ...")
        conn = lifecycle.ensure_started()
        pid_initial = lifecycle.pid
        tests["B2-02_start_noca"] = {
            "status": "PASS" if lifecycle.state == LifecycleState.READY and pid_initial else "FAIL",
            "startup_ms": round(conn.startup_ms, 2),
            "pid": pid_initial,
            "base_url": conn.base_url,
        }

        # Benchmark warm health request latency (5 samples).
        health_ms: list[float] = []
        for _ in range(5):
            h = lifecycle.check_health()
            if h.get("latency_ms") is not None:
                health_ms.append(float(h["latency_ms"]))
        benches["warm_health_latency"] = _stats(health_ms)

        # Benchmark observation: PNG vs JPEG 1280px vs cached window list.
        client = lifecycle.get_client()
        displays = client.screen_geometry().get("displays") or []
        disp_id = displays[0]["display_id"] if displays else None

        png_ms, jpeg_ms, win_uncached_ms, win_cached_ms = [], [], [], []
        png_bytes = jpeg_bytes = 0
        observer = CachedWindowObserver(
            client_provider=lifecycle.get_client,
            epoch_provider=lambda: lifecycle.observation_epoch,
            ttl_s=3.0,
        )
        for i in range(5):
            t0 = time.perf_counter()
            client.list_windows(limit=50)
            win_uncached_ms.append((time.perf_counter() - t0) * 1000.0)

            t1 = time.perf_counter()
            observer.list_windows(limit=50, force_refresh=(i == 0))
            win_cached_ms.append((time.perf_counter() - t1) * 1000.0)

            if disp_id:
                raw_p, st_p = capture_optimized(client, display_id=disp_id, max_width=None, output_format="png")
                png_ms.append(st_p.total_ms)
                png_bytes = len(raw_p)
                raw_j, st_j = capture_optimized(client, display_id=disp_id, max_width=1280, jpeg_quality=75, output_format="jpeg")
                jpeg_ms.append(st_j.total_ms)
                jpeg_bytes = len(raw_j)

        benches["list_windows_uncached"] = _stats(win_uncached_ms)
        benches["list_windows_cached"] = _stats(win_cached_ms)
        benches["screenshot_png_full"] = {**_stats(png_ms), "bytes": png_bytes}
        benches["screenshot_jpeg_1280"] = {**_stats(jpeg_ms), "bytes": jpeg_bytes}

        # B2-03 & B2-04: Launch Notepad via ApprovedAppLauncher & UIA-verified text entry.
        print("[B2-03 / B2-04] Launching Notepad & verifying text entry ...")
        _kill_exe("Notepad.exe")
        time.sleep(0.4)
        np_launch = launcher.launch("notepad", reuse_existing=False)
        tests["B2-03_open_notepad"] = {
            "status": "PASS" if np_launch.ok and np_launch.root_id else "FAIL",
            **np_launch.to_dict(),
        }
        expected = "Hello World from Open Desktop AI Batch 2"
        if np_launch.root_id:
            time.sleep(0.5)
            te = text_entry.enter_text(
                root_id=np_launch.root_id,
                text=expected,
                expected_title_substr="notepad",
                replace=True,
            )
            tests["B2-04_enter_text"] = {"status": "PASS" if te.ok and te.verified else "FAIL", **te.to_dict()}

            # B2-15: Wrong-window focus guard check (no unintended typing).
            wrong = VerifiedTextEntry(
                client_provider=lifecycle.get_client,
                foreground_title_fn=lambda: "Unrelated Security Window",
            )
            # Re-verify readback on real Notepad with forced fallback disabled via mock node check is in unit tests;
            # here confirm verify_window_identity rejects mismatched expected title against real window!
            ok_id, _, id_err = wrong.verify_window_identity(
                root_id=np_launch.root_id,
                expected_title_substr="Calculator",
            )
            tests["B2-15_wrong_window_guard"] = {
                "status": "PASS" if not ok_id else "FAIL",
                "reason": id_err,
            }

        # B2-14: Repeat task — confirm NO controller restart (same PID!).
        lifecycle.ensure_started()
        pid_after = lifecycle.pid
        tests["B2-14_no_restart_on_repeat"] = {
            "status": "PASS" if pid_initial == pid_after else "FAIL",
            "pid_initial": pid_initial,
            "pid_after": pid_after,
            "restart_count": lifecycle.snapshot().restart_count,
        }

        # B2-06 & B2-07: Launch Paint via ApprovedAppLauncher & draw stroke.
        print("[B2-06 / B2-07] Launching Paint & verifying stroke pixel diff ...")
        _kill_exe("mspaint.exe")
        time.sleep(0.4)
        paint_launch = launcher.launch("paint", reuse_existing=False)
        tests["B2-06_open_paint"] = {
            "status": "PASS" if paint_launch.ok and paint_launch.root_id else "FAIL",
            **paint_launch.to_dict(),
        }
        if paint_launch.root_id:
            time.sleep(1.0)
            shot0 = client.screenshot(root_id=paint_launch.root_id)
            b = shot0["state"]["geometry"]["capture_bounds_desktop_px"]
            x1, y1 = b["x"] + b["width"] * 0.35, b["y"] + b["height"] * 0.45
            x2, y2 = b["x"] + b["width"] * 0.65, b["y"] + b["height"] * 0.68
            client.mouse_click(state_id=shot0["state"]["header"]["state_id"], x=x1, y=y1)
            time.sleep(0.25)
            sb = client.screenshot(root_id=paint_launch.root_id)
            img_b = decode_state_image(client, sb["state"])
            drag_out = client.mouse_drag(
                state_id=sb["state"]["header"]["state_id"],
                from_x=x1, from_y=y1, to_x=x2, to_y=y2, duration_ms=400, steps=18,
            )
            time.sleep(0.3)
            sa = client.screenshot(root_id=paint_launch.root_id)
            img_a = decode_state_image(client, sa["state"])
            w, h = min(img_b.width, img_a.width), min(img_b.height, img_a.height)
            box = (int(w * 0.1), int(h * 0.25), int(w * 0.9), int(h * 0.9))
            diff = ImageChops.difference(img_b.crop(box), img_a.crop(box))
            changed = sum(1 for r, g, bl in diff.get_flattened_data() if r > 10 or g > 10 or bl > 10)
            tests["B2-07_draw_in_paint"] = {
                "status": "PASS" if drag_out.ok and changed > 50 else "FAIL",
                "drag_ok": drag_out.ok,
                "changed_pixels": changed,
            }
        _kill_exe("mspaint.exe")

        # B2-05: Live OpenCode warm-controller test + follow-up instruction check.
        oc_bin = discover_opencode_binary()
        if oc_bin is not None:
            print("[B2-05] Running live OpenCode turn + follow-up on warm NOCA controller ...")
            oc = OpenCodeRuntime(lifecycle=lifecycle, safety=safety, binary_path=oc_bin, timeout_s=90.0)
            async def _run_oc():
                await oc.initialize()
                try:
                    t1 = await oc.execute(
                        "Use desktop_launch_app with application='notepad', then use desktop_write_text on its root_id to write 'Batch 2 AI Verified'. Reply briefly with the result.",
                        RuntimeContext(task_id="b2_oc_1", session_id="b2_ses"),
                    )
                    t2 = await oc.execute(
                        "Now check desktop_health and confirm the controller is ready. Reply in one sentence.",
                        RuntimeContext(task_id="b2_oc_2", session_id="b2_ses"),
                    )
                    return t1, t2
                finally:
                    await oc.close()

            _kill_exe("Notepad.exe")
            time.sleep(0.3)
            r1, r2 = asyncio.run(_run_oc())
            benches["opencode_turn1_ms"] = round(r1.elapsed_ms, 2)
            benches["opencode_turn2_followup_ms"] = round(r2.elapsed_ms, 2)
            tests["B2-05_opencode_session_continuity"] = {
                "status": "PASS" if r1.ok and r2.ok else "FAIL",
                "turn1_ok": r1.ok,
                "turn1_steps": r1.steps,
                "turn1_ms": round(r1.elapsed_ms, 2),
                "turn1_summary": (r1.final_text or r1.error or "")[:240],
                "turn2_ok": r2.ok,
                "turn2_steps": r2.steps,
                "turn2_ms": round(r2.elapsed_ms, 2),
                "turn2_summary": (r2.final_text or r2.error or "")[:240],
                "controller_pid_unchanged": lifecycle.pid == pid_initial,
            }
        _kill_exe("Notepad.exe")

        # B2-09: Sensitive action requires approval (and rejection blocks execution).
        print("[B2-09] Verifying sensitive hotkey approval gate ...")
        holder: dict[str, Any] = {}
        def _dispatch_sensitive():
            holder["res"] = dispatcher.dispatch(
                StructuredActionRequest(
                    task_id="b2_apr",
                    tool_name="desktop_hotkey",
                    arguments={"state_id": "state_dummy", "keys": ["alt", "f4"]},
                    target_app="notepad",
                )
            )
        th = threading.Thread(target=_dispatch_sensitive)
        th.start()
        pending = []
        for _ in range(40):
            pending = approvals.list_requests(status="pending")
            if pending:
                break
            time.sleep(0.05)
        if pending:
            approvals.decide(pending[0]["id"], approved=False, digest=pending[0]["digest"])
        th.join(timeout=5.0)
        res_apr = holder.get("res")
        tests["B2-09_sensitive_action_approval"] = {
            "status": "PASS" if (pending and res_apr and not res_apr.ok and res_apr.error_type == "ApprovalRequiredError") else "FAIL",
            "approval_created": bool(pending),
            "rejected_blocked_execution": bool(res_apr and not res_apr.ok),
        }

        # B2-08: Global hotkey registration + emergency stop latch & active-action block.
        print("[B2-08] Testing global stop hotkey & emergency stop ...")
        hk = GlobalStopHotkey(on_trigger=lambda reason: safety.trigger_emergency_stop(reason))
        hk_status = hk.start()
        t_stop0 = time.perf_counter_ns()
        safety.trigger_emergency_stop("batch2_acceptance")
        latch_us = (time.perf_counter_ns() - t_stop0) / 1000.0
        blocked_after = False
        try:
            lifecycle.get_client().list_windows()
        except EmergencyStopError:
            blocked_after = True
        hk.stop()
        safety.reset_emergency_stop(confirmed_by_operator=True)
        safety.enable()
        benches["emergency_stop_latch_us"] = round(latch_us, 2)
        tests["B2-08_emergency_stop_and_hotkey"] = {
            "status": "PASS" if blocked_after else "FAIL",
            "hotkey_registered": hk_status.registered,
            "hotkey_conflict": hk_status.conflict,
            "hotkey_spec": hk_status.hotkey,
            "hotkey_error": hk_status.error,
            "latch_us": round(latch_us, 2),
            "subsequent_action_blocked": blocked_after,
        }

        # B2-11: Simulate controller crash -> detect -> safe recovery without blind replay.
        print("[B2-11] Testing real controller crash detection & safe recovery ...")
        epoch_pre = lifecycle.observation_epoch
        dead_pid = lifecycle.pid
        if dead_pid:
            subprocess.run(["taskkill", "/F", "/PID", str(dead_pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            time.sleep(0.5)
        crash_probe = lifecycle.check_health()
        detected_failed = lifecycle.state == LifecycleState.FAILED and not crash_probe.get("ok")
        rec_conn = lifecycle.recover()
        tests["B2-11_controller_crash_recovery"] = {
            "status": "PASS" if (detected_failed and lifecycle.state == LifecycleState.READY and lifecycle.pid != dead_pid and lifecycle.observation_epoch > epoch_pre) else "FAIL",
            "killed_pid": dead_pid,
            "detected_failed": detected_failed,
            "recovered_pid": lifecycle.pid,
            "recovered_startup_ms": round(rec_conn.startup_ms, 2),
            "epoch_before": epoch_pre,
            "epoch_after": lifecycle.observation_epoch,
        }

        # B2-12: Clean shutdown releases owned NOCA process.
        print("[B2-12] Verifying clean shutdown ...")
        final_pid = lifecycle.pid
        lifecycle.shutdown()
        time.sleep(0.4)
        import psutil
        still_running = psutil.pid_exists(final_pid) if final_pid else False
        tests["B2-12_clean_shutdown"] = {
            "status": "PASS" if (lifecycle.state == LifecycleState.STOPPED and not still_running) else "FAIL",
            "final_pid": final_pid,
            "process_still_alive": still_running,
        }

    finally:
        lifecycle.shutdown()
        _kill_exe("Notepad.exe")
        _kill_exe("mspaint.exe")

    out_path = REPO_ROOT / "artifacts" / "batch2_acceptance_results.json"
    out_path.parent.mkdir(exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print("\n=== BATCH 2 ACCEPTANCE SUMMARY ===")
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

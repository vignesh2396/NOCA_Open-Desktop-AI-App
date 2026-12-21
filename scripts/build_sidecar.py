"""Build the frozen host sidecar with PyInstaller and stage it for Tauri.

The onedir output is copied into desktop/src-tauri/resources/oda-host/ so the
Tauri bundler ships it next to the desktop executable.
"""

from __future__ import annotations

import argparse
import json
import queue
import secrets
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "oda-host.spec"
DIST = ROOT / "dist"
BUILD = ROOT / "build" / "pyinstaller"
STAGE = ROOT / "desktop" / "src-tauri" / "resources" / "oda-host"


def verify(exe: Path) -> bool:
    """Exercise the frozen artifact through the S2 sidecar contract."""
    token = "verify-" + secrets.token_hex(8)
    proc = subprocess.Popen(
        [str(exe), "serve", "--port", "0", "--token", token],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=lambda: lines.put(proc.stdout.readline()), daemon=True).start()
        ready = json.loads(lines.get(timeout=60))
        if ready.get("event") != "ready":
            raise RuntimeError(f"sidecar did not become ready: {ready}")
        url = ready["url"]
        ping = httpx.get(f"{url}/api/ping", timeout=10)
        shutdown = httpx.post(f"{url}/api/shutdown", headers={"X-ODA-Session-Token": token}, timeout=10)
        code = proc.wait(timeout=30)
        print(f"Verified {exe}: ping={ping.status_code} shutdown={shutdown.status_code} exit={code}")
        return ping.status_code == 200 and shutdown.status_code == 200 and code == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the host sidecar")
    parser.add_argument("--no-stage", action="store_true", help="Skip copying into the Tauri resources")
    parser.add_argument("--verify-only", action="store_true", help="Only verify the staged artifact")
    args = parser.parse_args()

    if args.verify_only:
        return 0 if verify(STAGE / "oda-host.exe") else 1

    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(DIST),
            "--workpath",
            str(BUILD),
            str(SPEC),
        ],
        cwd=str(ROOT),
        check=True,
    )

    built = DIST / "oda-host"
    exe = built / "oda-host.exe"
    if not exe.is_file():
        print(f"Build finished but {exe} is missing", file=sys.stderr)
        return 1
    if not args.no_stage:
        shutil.rmtree(STAGE, ignore_errors=True)
        shutil.copytree(built, STAGE)
        print(f"Staged sidecar at {STAGE}")
    print(f"Built {exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

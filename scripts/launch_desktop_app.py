"""Launch Open Desktop AI as a standalone Windows desktop application.

Preferred: run the compiled Tauri 2 executable
(`desktop/src-tauri/target/release/open-desktop-ai.exe`), which supervises its
own authenticated loopback host sidecar.

Fallback (no Tauri binary, or `--no-window`): start the authenticated,
loopback-only Python host (127.0.0.1 + random session token) serving the
compiled React/TypeScript UI (`desktop/dist`) and open a standalone chromeless
Microsoft Edge WebView/App window (`--app=...`, isolated temporary profile).
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from open_desktop_ai.host import OpenDesktopHost


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _find_edge_binary() -> Path | None:
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for p in candidates:
        if p.is_file():
            return p
    found = shutil.which("msedge")
    return Path(found) if found else None


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch Open Desktop AI standalone desktop app")
    parser.add_argument("--no-window", action="store_true", help="Run host backend only")
    parser.add_argument("--auto-start-noca", action="store_true", help="Start NOCA controller on launch")
    parser.add_argument("--port", type=int, default=0, help="Loopback port (0 = ephemeral)")
    parser.add_argument("--print-url-file", type=Path, default=None, help="Write authenticated URL to a private temp file")
    args = parser.parse_args()

    tauri_exe = REPO_ROOT / "desktop" / "src-tauri" / "target" / "release" / "open-desktop-ai.exe"

    # Preferred path: the Tauri shell supervises its own host sidecar, so no
    # Python host or authenticated URL is needed here.
    if not args.no_window and tauri_exe.is_file():
        cmd = [str(tauri_exe)]
        if args.auto_start_noca:
            cmd.append("--auto-start-noca")
        print(f"Launching {tauri_exe} (the shell starts its own host sidecar)")
        return subprocess.Popen(cmd).wait()

    # Fallback / backend-only path: serve the compiled UI from this process and
    # open it in a chromeless Edge app window when no Tauri binary exists.
    dist_dir = REPO_ROOT / "desktop" / "dist"
    if not (dist_dir / "index.html").is_file():
        print(f"UI build missing at {dist_dir}. Run: npm --prefix desktop run build", file=sys.stderr)
        return 1

    port = args.port or _pick_free_port()
    host = OpenDesktopHost(
        static_dir=dist_dir,
        enable_hotkey=True,
        auto_start_controller=args.auto_start_noca,
    )
    app = host.build_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, name="oda-host-uvicorn", daemon=True)
    server_thread.start()

    # Wait for loopback server readiness.
    import httpx
    deadline = time.monotonic() + 10.0
    base_url = f"http://127.0.0.1:{port}"
    ready = False
    while time.monotonic() < deadline:
        if not server_thread.is_alive():
            break
        try:
            if httpx.get(f"{base_url}/api/ping", timeout=1.0).status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    if not ready:
        # Never hand out a URL for a host that is not actually listening
        # (e.g. the port was already occupied by another process).
        print(f"Open Desktop AI host failed to start on {base_url}", file=sys.stderr)
        server.should_exit = True
        server_thread.join(timeout=8.0)
        return 1

    launch_url = f"{base_url}/#token={host.session_token}"
    host.public_url = base_url
    if args.print_url_file is not None:
        args.print_url_file.write_text(launch_url, encoding="utf-8")

    print(f"Open Desktop AI host running on {base_url} (loopback only)")

    if args.no_window:
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        server.should_exit = True
        server_thread.join(timeout=8.0)
        return 0

    edge = _find_edge_binary()
    profile_dir: Path | None = None

    try:
        if edge is not None:
            profile_dir = Path(tempfile.mkdtemp(prefix="oda-ui-"))
            proc = subprocess.Popen(
                [
                    str(edge),
                    f"--app={launch_url}",
                    f"--user-data-dir={profile_dir}",
                    "--window-size=1280,820",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-extensions",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            proc.wait()
        else:
            print("Neither compiled Tauri binary nor Microsoft Edge found.", file=sys.stderr)
            return 1
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        server_thread.join(timeout=10.0)
        if profile_dir is not None:
            shutil.rmtree(profile_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

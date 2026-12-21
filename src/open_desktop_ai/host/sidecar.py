"""Host sidecar entry point for the installed desktop app.

Subcommands:
    serve   Run the authenticated loopback FastAPI host and announce readiness
            on stdout as a single JSON line.
    mcp     Run the restricted MCP stdio server used by the OpenCode runtime.

The Tauri shell supervises ``serve``: it supplies the port and session token,
reads the ready line, and requests shutdown through ``POST /api/shutdown``.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import threading
import time
from pathlib import Path

import uvicorn

from open_desktop_ai.host.service import OpenDesktopHost


def _bound_port(server: uvicorn.Server) -> int:
    """Actual listening port (uvicorn may bind an ephemeral port for --port 0)."""
    for srv in server.servers:
        for sock in srv.sockets:
            return int(sock.getsockname()[1])
    return 0


def _serve(args: argparse.Namespace) -> int:
    token = args.token or secrets.token_urlsafe(32)
    generated_token = args.token is None
    host = OpenDesktopHost(
        session_token=token,
        static_dir=args.static_dir,
        enable_hotkey=args.hotkey,
        auto_start_controller=args.auto_start_noca,
    )
    app = host.build_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
    server = uvicorn.Server(config)
    host.shutdown_callback = lambda: setattr(server, "should_exit", True)

    thread = threading.Thread(target=server.run, name="oda-sidecar-uvicorn", daemon=True)
    thread.start()

    deadline = time.monotonic() + args.startup_timeout
    while time.monotonic() < deadline and not server.started and thread.is_alive():
        time.sleep(0.05)
    if not server.started:
        print(json.dumps({"event": "error", "message": "host failed to start"}), flush=True)
        server.should_exit = True
        thread.join(timeout=5.0)
        return 1

    ready: dict[str, object] = {
        "event": "ready",
        "url": f"http://127.0.0.1:{_bound_port(server)}",
        "pid": os.getpid(),
    }
    host.public_url = str(ready["url"])
    if generated_token:
        # Only echo a token we generated ourselves; a supervisor-supplied token
        # stays in memory and is never written to stdout.
        ready["token"] = token
    print(json.dumps(ready), flush=True)

    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        server.should_exit = True
        thread.join(timeout=10.0)
    return 0 if not thread.is_alive() else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oda-host", description="Open Desktop AI host sidecar")
    sub = parser.add_subparsers(dest="command", required=True)

    serve_p = sub.add_parser("serve", help="Run the authenticated loopback host")
    serve_p.add_argument("--port", type=int, default=0, help="Loopback port (0 = ephemeral)")
    serve_p.add_argument("--token", default=None, help="Session token (default: generate)")
    serve_p.add_argument("--static-dir", type=Path, default=None, help="Serve the compiled UI from here")
    serve_p.add_argument("--hotkey", action="store_true", help="Register the global stop hotkey")
    serve_p.add_argument("--auto-start-noca", action="store_true", help="Start the NOCA controller")
    serve_p.add_argument("--startup-timeout", type=float, default=20.0)

    sub.add_parser("mcp", help="Run the restricted MCP stdio server")

    args = parser.parse_args(argv)
    if args.command == "mcp":
        from open_desktop_ai.runtimes.mcp_server import main as mcp_main

        mcp_main()
        return 0
    return _serve(args)


if __name__ == "__main__":
    raise SystemExit(main())

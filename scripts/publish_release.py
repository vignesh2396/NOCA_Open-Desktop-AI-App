"""Build, sign, and publish an Open Desktop AI release for auto-updates.

The Tauri updater reads ``latest.json`` from the latest GitHub release. This
script builds the signed updater artifacts, writes ``latest.json``, and (unless
``--dry-run``) creates the GitHub release with ``gh``.

Signing material lives outside the repository:
    %USERPROFILE%\\.tauri\\oda-updater.key
    %USERPROFILE%\\.tauri\\oda-updater.key.pub
    %USERPROFILE%\\.tauri\\oda-updater.password
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
REPO = "vignesh2396/NOCA_Open-Desktop-AI-App"
TAURI_CONF = ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
BUNDLE_DIR = ROOT / "desktop" / "src-tauri" / "target" / "release" / "bundle" / "nsis"
KEY_DIR = Path.home() / ".tauri"


def _run(command: list[str], *, env: dict[str, str] | None = None) -> None:
    # Windows shims: npm is npm.cmd and cannot be exec'd directly by CreateProcess.
    resolved = shutil.which(command[0])
    if resolved and resolved.lower().endswith((".cmd", ".bat")):
        command = ["cmd", "/c", resolved, *command[1:]]
    elif resolved:
        command = [resolved, *command[1:]]
    print("+", " ".join(command))
    subprocess.run(command, cwd=str(ROOT), check=True, env=env)


def _signing_env() -> dict[str, str]:
    key = KEY_DIR / "oda-updater.key"
    password = KEY_DIR / "oda-updater.password"
    missing = [str(path) for path in (key, password) if not path.is_file()]
    if missing:
        raise SystemExit(f"Missing updater signing material: {', '.join(missing)}")
    env = os.environ.copy()
    env["TAURI_SIGNING_PRIVATE_KEY"] = str(key)
    env["TAURI_SIGNING_PRIVATE_KEY_PASSWORD"] = password.read_text(encoding="utf-8").strip()
    return env


def _artifact_paths(version: str) -> tuple[Path, Path]:
    setup = BUNDLE_DIR / f"Open Desktop AI_{version}_x64-setup.exe"
    # On Windows the updater artifact is the NSIS installer itself, signed
    # alongside it as <installer>.sig.
    signature = setup.with_name(setup.name + ".sig")
    for path in (setup, signature):
        if not path.is_file():
            raise SystemExit(f"Missing build artifact: {path}")
    return setup, signature


def _write_latest_json(version: str, notes: str, asset: Path, signature: Path) -> Path:
    # GitHub rewrites spaces to dots in uploaded asset names.
    asset_name = asset.name.replace(" ", ".")
    asset_url = f"https://github.com/{REPO}/releases/download/v{version}/{quote(asset_name)}"
    payload = {
        "version": version,
        "notes": notes,
        "pub_date": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": {
            "windows-x86_64": {
                "signature": signature.read_text(encoding="utf-8").strip(),
                "url": asset_url,
            }
        },
    }
    path = BUNDLE_DIR / "latest.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish a signed Open Desktop AI release")
    parser.add_argument("--version", required=True, help="Release version (must match tauri.conf.json)")
    parser.add_argument("--notes", default="", help="Release notes shown in the update prompt")
    parser.add_argument("--dry-run", action="store_true", help="Build and write latest.json without publishing")
    parser.add_argument("--skip-build", action="store_true", help="Reuse existing bundle artifacts")
    args = parser.parse_args()

    configured = json.loads(TAURI_CONF.read_text(encoding="utf-8"))["version"]
    if configured != args.version:
        raise SystemExit(
            f"tauri.conf.json version is {configured}, not {args.version}. "
            "Bump the version (tauri.conf.json, Cargo.toml, pyproject.toml, desktop/package.json) and commit first."
        )

    if not args.skip_build:
        env = _signing_env()
        _run(["npm", "--prefix", "desktop", "run", "build"])
        _run([sys.executable, "scripts/build_sidecar.py"])
        _run(["npm", "--prefix", "desktop", "run", "tauri", "build"], env=env)

    setup, signature = _artifact_paths(args.version)
    notes = args.notes or f"Open Desktop AI v{args.version}"
    latest = _write_latest_json(args.version, notes, setup, signature)
    print(f"Installer: {setup}")
    print(f"Signature: {signature}")
    print(f"Manifest:  {latest}")

    if args.dry_run:
        print("Dry run: not publishing.")
        return 0

    _run(
        [
            "gh",
            "release",
            "create",
            f"v{args.version}",
            "--repo",
            REPO,
            "--title",
            f"Open Desktop AI v{args.version}",
            "--notes",
            notes,
            "--latest",
            str(setup),
            str(signature),
            str(latest),
        ]
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

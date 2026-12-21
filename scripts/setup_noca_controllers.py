"""Download and cryptographically verify the pinned NVIDIA NOCA Windows controller bundle.

Usage:
    python scripts/setup_noca_controllers.py
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from open_desktop_ai.automation.controller_host import (
    PINNED_RELEASE_TAG,
    PINNED_WINDOWS_ASSET,
    PINNED_WINDOWS_SHA256,
    PINNED_WINDOWS_SIZE,
    verify_noca_manifest,
)

RELEASE_BASE_URL = f"https://github.com/NVIDIA/NOCA/releases/download/{PINNED_RELEASE_TAG}"
TARGET_DIR = REPO_ROOT / ".runtime" / f"noca-controllers-{PINNED_RELEASE_TAG}"


def main() -> int:
    exe = TARGET_DIR / "computer_controller.exe"
    manifest = TARGET_DIR / "manifest.json"
    if exe.exists() and manifest.exists():
        verify_noca_manifest(manifest)
        print(f"Already installed and verified: {TARGET_DIR}")
        return 0

    tmp_dir = Path(tempfile.mkdtemp(prefix="noca-dl-"))
    try:
        archive_path = tmp_dir / PINNED_WINDOWS_ASSET
        manifest_path = tmp_dir / f"{PINNED_WINDOWS_ASSET}.manifest.json"

        with httpx.Client(follow_redirects=True, timeout=120.0) as client:
            for name, dest in [
                (PINNED_WINDOWS_ASSET, archive_path),
                (f"{PINNED_WINDOWS_ASSET}.manifest.json", manifest_path),
            ]:
                url = f"{RELEASE_BASE_URL}/{name}"
                print(f"Downloading {url} ...")
                with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with dest.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                            fh.write(chunk)

        raw_sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        raw_size = archive_path.stat().st_size
        if raw_sha != PINNED_WINDOWS_SHA256 or raw_size != PINNED_WINDOWS_SIZE:
            raise ValueError(
                f"Pinned artifact mismatch: got sha={raw_sha} size={raw_size}, "
                f"expected sha={PINNED_WINDOWS_SHA256} size={PINNED_WINDOWS_SIZE}"
            )

        verify_noca_manifest(manifest_path, archive_path=archive_path)
        TARGET_DIR.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive_path, "r") as zf:
            zf.extractall(TARGET_DIR)
        shutil.copy2(manifest_path, TARGET_DIR / "manifest.json")
        print(f"Verified (Ed25519 + SHA-256) and extracted to {TARGET_DIR}")
        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

"""Runtime installer for the pinned NVIDIA NOCA Windows controller bundle.

Reuses the same pinned constants and Ed25519 manifest verification as
``scripts/setup_noca_controllers.py``, but targets the per-user data directory
in packaged builds and reports progress for the UI.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import httpx

from open_desktop_ai import paths
from open_desktop_ai.automation.controller_host import (
    PINNED_RELEASE_TAG,
    PINNED_WINDOWS_ASSET,
    PINNED_WINDOWS_SHA256,
    PINNED_WINDOWS_SIZE,
    verify_noca_manifest,
)

RELEASE_BASE_URL = f"https://github.com/NVIDIA/NOCA/releases/download/{PINNED_RELEASE_TAG}"

ProgressHook = Callable[[str], None]


def ensure_noca_controllers(
    target_dir: Path | None = None,
    *,
    progress: ProgressHook | None = None,
    client: httpx.Client | None = None,
) -> Path:
    """Download, verify (SHA-256 + Ed25519) and extract the pinned controllers.

    Idempotent: an existing verified install is returned untouched. Extraction
    is staged inside a temporary directory and moved into place, so a failed
    download never leaves a half-installed controller directory.
    """
    report: ProgressHook = progress or (lambda _message: None)
    target = target_dir or paths.default_noca_controller_dir()
    exe = target / "computer_controller.exe"
    manifest = target / "manifest.json"
    if exe.exists() and manifest.exists():
        verify_noca_manifest(manifest)
        report(f"NOCA controllers already installed and verified: {target}")
        return target

    report(f"Downloading NVIDIA NOCA {PINNED_RELEASE_TAG} controllers…")
    tmp_dir = Path(tempfile.mkdtemp(prefix="noca-dl-"))
    owns_client = client is None
    http = client or httpx.Client(follow_redirects=True, timeout=120.0)
    try:
        archive_path = tmp_dir / PINNED_WINDOWS_ASSET
        manifest_path = tmp_dir / f"{PINNED_WINDOWS_ASSET}.manifest.json"
        for name, dest in [
            (PINNED_WINDOWS_ASSET, archive_path),
            (f"{PINNED_WINDOWS_ASSET}.manifest.json", manifest_path),
        ]:
            url = f"{RELEASE_BASE_URL}/{name}"
            report(f"Fetching {name}…")
            with http.stream("GET", url) as resp:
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

        report("Verifying Ed25519 manifest signature…")
        verify_noca_manifest(manifest_path, archive_path=archive_path)

        staging = tmp_dir / "staging"
        staging.mkdir()
        with zipfile.ZipFile(archive_path, "r") as zf:
            zf.extractall(staging)
        shutil.copy2(manifest_path, staging / "manifest.json")

        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(staging), str(target))
        report(f"Installed and verified NOCA controllers at {target}")
        return target
    finally:
        if owns_client:
            http.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)

"""Observation efficiency helpers: short-TTL window cache and JPEG/resized ROI capture.

Preserves NOCA's GDI capture backend while reducing serialization/bandwidth cost
for interactive UI previews and observation benchmarks.
"""

from __future__ import annotations

import base64
import io
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from PIL import Image

from .noca_client import NocaComputerClient


@dataclass(frozen=True)
class ObservationStats:
    width: int
    height: int
    encoded_bytes: int
    image_format: str
    capture_ms: float
    encode_ms: float
    total_ms: float
    backend: str | None


class CachedWindowObserver:
    """Short-TTL cache for window metadata invalidated on controller epoch changes."""

    def __init__(
        self,
        *,
        client_provider: Callable[[], NocaComputerClient],
        epoch_provider: Callable[[], int] = lambda: 0,
        ttl_s: float = 1.5,
    ) -> None:
        self._client_provider = client_provider
        self._epoch_provider = epoch_provider
        self._ttl_s = ttl_s
        self._lock = threading.Lock()
        self._cached_at = 0.0
        self._cached_epoch = -1
        self._cached_roots: list[Mapping[str, Any]] = []

    def invalidate(self) -> None:
        with self._lock:
            self._cached_at = 0.0
            self._cached_roots = []

    def list_windows(self, *, limit: int = 100, force_refresh: bool = False) -> list[Mapping[str, Any]]:
        now = time.monotonic()
        epoch = self._epoch_provider()
        with self._lock:
            if (
                not force_refresh
                and self._cached_epoch == epoch
                and (now - self._cached_at) < self._ttl_s
                and self._cached_roots
            ):
                return list(self._cached_roots[:limit])
        roots = self._client_provider().list_windows(limit=limit).get("roots", [])
        with self._lock:
            self._cached_at = time.monotonic()
            self._cached_epoch = epoch
            self._cached_roots = list(roots)
        return list(roots)


def decode_state_image(client: NocaComputerClient, state: Mapping[str, Any]) -> Image.Image:
    """Decode inline base64 or artifact bytes from a NOCA screenshot state into RGB Image."""
    img_info = state.get("image") or {}
    raw: bytes | None = None
    for key in ("base64", "data_base64", "inline_base64"):
        if img_info.get(key):
            raw = base64.b64decode(img_info[key])
            break
    if raw is None:
        if img_info.get("artifact_id"):
            raw = client.fetch_artifact_bytes(img_info["artifact_id"])
        elif isinstance(img_info.get("artifact"), dict) and img_info["artifact"].get("artifact_id"):
            raw = client.fetch_artifact_bytes(img_info["artifact"]["artifact_id"])
    if raw is None:
        raise RuntimeError(f"Unrecognized image payload keys: {sorted(img_info.keys())}")
    return Image.open(io.BytesIO(raw)).convert("RGB")


def capture_optimized(
    client: NocaComputerClient,
    *,
    display_id: str | None = None,
    root_id: str | None = None,
    max_width: int | None = 1280,
    jpeg_quality: int = 75,
    output_format: str = "jpeg",
) -> tuple[bytes, ObservationStats]:
    """Capture via NOCA GDI and optionally downscale + JPEG-encode in memory."""
    t0 = time.perf_counter()
    shot = client.screenshot(root_id=root_id, display_id=display_id, image_format="png")
    state = shot.get("state", {})
    capture_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    img = decode_state_image(client, state)
    if max_width is not None and img.width > max_width:
        scale = max_width / img.width
        img = img.resize((max_width, max(1, int(img.height * scale))), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    fmt = output_format.lower()
    if fmt in {"jpg", "jpeg"}:
        img.save(buf, format="JPEG", quality=jpeg_quality, optimize=False)
        fmt_out = "jpeg"
    else:
        img.save(buf, format="PNG")
        fmt_out = "png"
    raw = buf.getvalue()
    encode_ms = (time.perf_counter() - t1) * 1000.0
    total_ms = (time.perf_counter() - t0) * 1000.0
    return raw, ObservationStats(
        width=img.width,
        height=img.height,
        encoded_bytes=len(raw),
        image_format=fmt_out,
        capture_ms=round(capture_ms, 2),
        encode_ms=round(encode_ms, 2),
        total_ms=round(total_ms, 2),
        backend=state.get("capture_backend"),
    )

"""Secure BYOK credential vault backed by Windows Credential Manager / DPAPI.

Security guarantees:
- API keys are encrypted at rest by Windows (Credential Manager or DPAPI).
- Zero plaintext API keys in config files, Git, logs, or API responses.
- UI receives only redacted metadata (`configured`, `masked_hint`, `provider`, `updated_at`).
- Supports save, replace, delete, and format validation.
- Never silently writes plaintext fallback secrets to disk.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

SUPPORTED_PROVIDERS = ("openai", "anthropic", "gemini")

_TARGET_PREFIX = "OpenDesktopAI/BYOK/"

_KEY_MIN_LENGTH = 10


def mask_api_key(secret: str) -> str:
    """Return a non-recoverable masked hint suitable for UI display."""
    cleaned = secret.strip()
    if len(cleaned) <= 8:
        return "••••••••"
    return f"{cleaned[:4]}••••{cleaned[-4:]}"


def validate_api_key_format(provider: str, api_key: str) -> None:
    """Validate basic non-empty key hygiene without rejecting valid future formats."""
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported BYOK provider '{provider}'. Expected one of {SUPPORTED_PROVIDERS}")
    cleaned = api_key.strip()
    if len(cleaned) < _KEY_MIN_LENGTH:
        raise ValueError("API key is too short or empty")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("API key must not contain whitespace")
    if re.search(r"[\x00-\x1f\x7f]", cleaned):
        raise ValueError("API key contains invalid control characters")


@dataclass(frozen=True)
class CredentialMetadata:
    provider: str
    configured: bool
    masked_hint: str | None
    backend: str
    updated_at: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "configured": self.configured,
            "masked_hint": self.masked_hint,
            "backend": self.backend,
            "updated_at": self.updated_at,
        }


class CredentialBackend(Protocol):
    name: str

    def set_secret(self, key: str, value: str) -> None: ...
    def get_secret(self, key: str) -> str | None: ...
    def delete_secret(self, key: str) -> bool: ...


class WindowsCredentialManagerBackend:
    """Stores BYOK secrets in Windows Credential Manager (encrypted by Windows OS)."""

    name = "windows_credential_manager"

    def __init__(self, target_prefix: str = _TARGET_PREFIX) -> None:
        import win32cred  # type: ignore[import-untyped]

        self._win32cred = win32cred
        self._prefix = target_prefix

    def _target(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def set_secret(self, key: str, value: str) -> None:
        cred = {
            "Type": self._win32cred.CRED_TYPE_GENERIC,
            "TargetName": self._target(key),
            "UserName": "open-desktop-ai",
            "CredentialBlob": value,
            "Persist": self._win32cred.CRED_PERSIST_LOCAL_MACHINE,
            "Comment": "Open Desktop AI BYOK credential (encrypted by Windows)",
        }
        self._win32cred.CredWrite(cred, 0)

    def get_secret(self, key: str) -> str | None:
        try:
            cred = self._win32cred.CredRead(self._target(key), self._win32cred.CRED_TYPE_GENERIC, 0)
            blob = cred.get("CredentialBlob")
            if isinstance(blob, bytes):
                return blob.decode("utf-16-le")
            return str(blob) if blob else None
        except Exception:
            return None

    def delete_secret(self, key: str) -> bool:
        try:
            self._win32cred.CredDelete(self._target(key), self._win32cred.CRED_TYPE_GENERIC, 0)
            return True
        except Exception:
            return False


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


class WindowsDpapiBackend:
    """DPAPI-encrypted per-user file backend (fallback if Credential Manager is unavailable)."""

    name = "windows_dpapi"

    def __init__(self, vault_path: Path | None = None) -> None:
        default_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "OpenDesktopAI"
        self.vault_path = vault_path or (default_dir / "vault.dpapi.json")
        self._lock = threading.Lock()
        self._crypt32 = ctypes.windll.crypt32
        self._kernel32 = ctypes.windll.kernel32

    def _protect(self, plaintext: bytes) -> str:
        buf = ctypes.create_string_buffer(plaintext, len(plaintext))
        in_blob = _DataBlob(len(plaintext), buf)
        out_blob = _DataBlob()
        ok = self._crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "OpenDesktopAI",
            None,
            None,
            None,
            0x1,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(out_blob),
        )
        if not ok:
            raise OSError("DPAPI CryptProtectData failed")
        try:
            raw = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return base64.b64encode(raw).decode("ascii")
        finally:
            self._kernel32.LocalFree(out_blob.pbData)

    def _unprotect(self, b64_cipher: str) -> bytes:
        cipher = base64.b64decode(b64_cipher)
        buf = ctypes.create_string_buffer(cipher, len(cipher))
        in_blob = _DataBlob(len(cipher), buf)
        out_blob = _DataBlob()
        ok = self._crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x1,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(out_blob),
        )
        if not ok:
            raise OSError("DPAPI CryptUnprotectData failed")
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            self._kernel32.LocalFree(out_blob.pbData)

    def _read_store(self) -> dict[str, str]:
        if not self.vault_path.exists():
            return {}
        try:
            data = json.loads(self.vault_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_store(self, data: dict[str, str]) -> None:
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        self.vault_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def set_secret(self, key: str, value: str) -> None:
        with self._lock:
            store = self._read_store()
            store[key] = self._protect(value.encode("utf-8"))
            self._write_store(store)

    def get_secret(self, key: str) -> str | None:
        with self._lock:
            enc = self._read_store().get(key)
            if not enc:
                return None
            return self._unprotect(enc).decode("utf-8")

    def delete_secret(self, key: str) -> bool:
        with self._lock:
            store = self._read_store()
            if key not in store:
                return False
            del store[key]
            self._write_store(store)
            return True


class InMemoryCredentialBackend:
    """Ephemeral in-memory backend for unit tests (never touches disk or OS store)."""

    name = "memory_test"

    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}
        self._lock = threading.Lock()

    def set_secret(self, key: str, value: str) -> None:
        with self._lock:
            self._secrets[key] = value

    def get_secret(self, key: str) -> str | None:
        with self._lock:
            return self._secrets.get(key)

    def delete_secret(self, key: str) -> bool:
        with self._lock:
            return self._secrets.pop(key, None) is not None


def select_default_backend() -> CredentialBackend:
    """Prefer Windows Credential Manager, falling back to DPAPI-encrypted storage."""
    if os.name == "nt":
        try:
            return WindowsCredentialManagerBackend()
        except Exception:
            return WindowsDpapiBackend()
    raise RuntimeError(
        "No supported OS credential store available on this platform. "
        "Refusing plaintext secret storage."
    )


class CredentialVault:
    """Safe API over encrypted BYOK credentials. Never returns plaintext keys to UI layers."""

    def __init__(self, backend: CredentialBackend | None = None) -> None:
        self._backend = backend if backend is not None else select_default_backend()
        self._updated_at: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def backend_name(self) -> str:
        return self._backend.name

    def save_key(self, provider: str, api_key: str) -> CredentialMetadata:
        validate_api_key_format(provider, api_key)
        cleaned = api_key.strip()
        self._backend.set_secret(provider, cleaned)
        ts = time.time()
        with self._lock:
            self._updated_at[provider] = ts
        return CredentialMetadata(
            provider=provider,
            configured=True,
            masked_hint=mask_api_key(cleaned),
            backend=self._backend.name,
            updated_at=ts,
        )

    def get_key(self, provider: str) -> str | None:
        """Internal trusted-backend method ONLY. Never call from frontend responses or logs."""
        if provider not in SUPPORTED_PROVIDERS:
            return None
        return self._backend.get_secret(provider)

    def delete_key(self, provider: str) -> bool:
        if provider not in SUPPORTED_PROVIDERS:
            raise ValueError(f"Unsupported BYOK provider '{provider}'")
        removed = self._backend.delete_secret(provider)
        with self._lock:
            self._updated_at.pop(provider, None)
        return removed

    def status(self, provider: str) -> CredentialMetadata:
        if provider not in SUPPORTED_PROVIDERS:
            raise ValueError(f"Unsupported BYOK provider '{provider}'")
        secret = self._backend.get_secret(provider)
        with self._lock:
            ts = self._updated_at.get(provider)
        return CredentialMetadata(
            provider=provider,
            configured=bool(secret),
            masked_hint=mask_api_key(secret) if secret else None,
            backend=self._backend.name,
            updated_at=ts,
        )

    def all_statuses(self) -> list[CredentialMetadata]:
        return [self.status(p) for p in SUPPORTED_PROVIDERS]

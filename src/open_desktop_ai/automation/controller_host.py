"""Lifecycle and credential manager for the official NOCA Windows computer controller.

Security guarantees:
- Binds strictly to loopback (127.0.0.1) by default.
- Generates an ephemeral self-signed X.509 server certificate (SAN: localhost, 127.0.0.1)
  and random bearer token per session inside a temporary directory cleaned up on stop.
- Never disables TLS or authentication.
- Supports verifying the pinned Ed25519 release manifest before launch.
- Never spawns browser_controller or terminal_controller unless explicitly requested.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import ipaddress
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from open_desktop_ai import paths
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.x509.oid import NameOID

# Pinned from NVIDIA/NOCA security/service-package-signing-public.pub
# at commit ccf20b80fa8633a611d3690a40a612aca763dc09 / tag v0.0.1.
PINNED_NOCA_SERVICE_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEA9TBbuQpfpaO2wdItqGfxe3Q88shqgPD0wSCEMd0DQyw=
-----END PUBLIC KEY-----
"""

PINNED_RELEASE_TAG = "v0.0.1"
PINNED_WINDOWS_ASSET = "noca-controllers-windows-v0.0.1.zip"
PINNED_WINDOWS_SHA256 = "a28ea8b74302e3c8bb3e8ecfc5b8b4ce4b81b47ebcf7926bd1fc136e9c2e03ac"
PINNED_WINDOWS_SIZE = 82456926

DEFAULT_SCOPES = (
    "computer.observe.visual",
    "computer.observe.semantic",
    "computer.act.visual",
    "computer.act.semantic",
)


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def verify_noca_manifest(
    manifest_path: Path,
    *,
    archive_path: Path | None = None,
    public_key_pem: bytes = PINNED_NOCA_SERVICE_PUBLIC_KEY_PEM,
) -> dict:
    """Verify NVIDIA NOCA Ed25519 JWS manifest (and optionally archive SHA-256 & size)."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    header = json.loads(_b64url_decode(manifest["protected"]))
    if header.get("alg") != "EdDSA" or header.get("typ") != "noca-service-package-manifest+jws":
        raise ValueError(f"Unexpected manifest header: {header}")

    pub_key = load_pem_public_key(public_key_pem)
    signing_input = f"{manifest['protected']}.{manifest['payload']}".encode("ascii")
    signature = _b64url_decode(manifest["signature"])
    pub_key.verify(signature, signing_input)

    payload = json.loads(_b64url_decode(manifest["payload"]))
    artifact = payload.get("artifact", {})
    if archive_path is not None:
        raw = archive_path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != artifact.get("sha256"):
            raise ValueError(f"Archive SHA-256 mismatch: {digest} != {artifact.get('sha256')}")
        if len(raw) != artifact.get("size"):
            raise ValueError(f"Archive size mismatch: {len(raw)} != {artifact.get('size')}")
    return payload


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def generate_ephemeral_credentials(
    target_dir: Path,
    *,
    scopes: tuple[str, ...] = DEFAULT_SCOPES,
) -> tuple[Path, Path, Path, str]:
    """Generate an ephemeral localhost TLS cert/key and scoped bearer token file.

    Returns (cert_path, key_path, token_file_path, token_value).
    Never prints or logs the token or private key.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )

    cert_path = target_dir / "server-cert.pem"
    key_path = target_dir / "server-key.pem"
    token_path = target_dir / "service-auth-token"

    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    token = secrets.token_urlsafe(32)
    scope_str = ",".join(scopes)
    # NOCA computer_controller accepts "sha256:<hex>\t<scopes>" so even the temp file
    # does not store the plaintext bearer token on disk.
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    token_path.write_text(f"sha256:{token_hash}\t{scope_str}\n", encoding="utf-8")
    try:
        os.chmod(key_path, 0o600)
        os.chmod(token_path, 0o600)
    except OSError:
        pass
    return cert_path, key_path, token_path, token


@dataclass(frozen=True)
class ControllerConnection:
    base_url: str
    ca_file: Path
    bearer_token: str
    host: str
    port: int
    startup_ms: float

    def ssl_context(self) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=str(self.ca_file))


class NocaControllerHost:
    """Supervises a local, authenticated, loopback-only NOCA computer_controller.exe."""

    def __init__(
        self,
        controller_dir: Path | None = None,
        *,
        host: str = "127.0.0.1",
        port: int | None = None,
        scopes: tuple[str, ...] = DEFAULT_SCOPES,
        startup_timeout_s: float = 30.0,
    ) -> None:
        if host not in {"127.0.0.1", "localhost"}:
            raise ValueError(
                f"Refusing non-loopback bind host '{host}'. "
                "Open Desktop AI binds controllers to loopback only."
            )
        self.controller_dir = controller_dir or paths.default_noca_controller_dir()
        self.exe_path = self.controller_dir / "computer_controller.exe"
        self.manifest_path = self.controller_dir / "manifest.json"
        self.host = host
        self.port = port
        self.scopes = scopes
        self.startup_timeout_s = startup_timeout_s

        self._temp_dir: Path | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._connection: ControllerConnection | None = None

    @property
    def connection(self) -> ControllerConnection | None:
        return self._connection

    def start(self) -> ControllerConnection:
        if self._proc is not None and self._proc.poll() is None and self._connection is not None:
            return self._connection

        if not self.exe_path.exists():
            hint = (
                "Use the app's 'Get NOCA' button to download and verify it."
                if paths.is_frozen()
                else "Run: python scripts/setup_noca_controllers.py"
            )
            raise FileNotFoundError(f"NOCA computer_controller.exe not found at {self.exe_path}. {hint}")
        if self.manifest_path.exists():
            verify_noca_manifest(self.manifest_path)

        t0 = time.perf_counter()
        self._temp_dir = Path(tempfile.mkdtemp(prefix="oda-noca-"))
        cert_path, key_path, token_path, token = generate_ephemeral_credentials(
            self._temp_dir, scopes=self.scopes
        )
        port = self.port if self.port is not None else _pick_free_loopback_port()

        env = os.environ.copy()
        env.update(
            {
                "COMPUTER_INTERACTION_HOST": self.host,
                "COMPUTER_INTERACTION_PORT": str(port),
                "NOCA_SERVICE_TLS_CERT_FILE": str(cert_path),
                "NOCA_SERVICE_TLS_KEY_FILE": str(key_path),
                "NOCA_SERVICE_AUTH_TOKEN_FILE": str(token_path),
                "NOCA_SERVICE_CREDENTIAL_FORMAT": "sha256-v1",
                "NOCA_SERVICE_AUTH_PUBLIC_DOCS": "false",
            }
        )

        # Keep controller working directory isolated to the temp dir so runtime logs
        # stay out of the Git working tree.
        log_path = self._temp_dir / "controller.stdout.log"
        self._log_file = log_path.open("wb")
        self._proc = subprocess.Popen(
            [str(self.exe_path)],
            cwd=str(self._temp_dir),
            env=env,
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        base_url = f"https://{self.host}:{port}"
        ssl_ctx = ssl.create_default_context(cafile=str(cert_path))
        headers = {"Authorization": f"Bearer {token}"}
        deadline = time.monotonic() + self.startup_timeout_s
        last_error: str | None = None

        with httpx.Client(
            base_url=base_url,
            verify=ssl_ctx,
            headers=headers,
            timeout=2.0,
            follow_redirects=False,
        ) as client:
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    self.stop()
                    raise RuntimeError(
                        f"computer_controller.exe exited early with code {self._proc.returncode if self._proc else '?'}"
                    )
                try:
                    resp = client.get("/health/ready")
                    if resp.status_code == 200:
                        startup_ms = (time.perf_counter() - t0) * 1000.0
                        self._connection = ControllerConnection(
                            base_url=base_url,
                            ca_file=cert_path,
                            bearer_token=token,
                            host=self.host,
                            port=port,
                            startup_ms=startup_ms,
                        )
                        return self._connection
                    last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                except httpx.HTTPError as exc:
                    last_error = str(exc)
                time.sleep(0.15)

        self.stop()
        raise TimeoutError(
            f"Timed out waiting for NOCA computer_controller readiness after {self.startup_timeout_s}s: {last_error}"
        )

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        self._connection = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
        log_file = getattr(self, "_log_file", None)
        if log_file is not None:
            try:
                log_file.close()
            except OSError:
                pass
            self._log_file = None
        if self._temp_dir is not None:
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None

    def __enter__(self) -> ControllerConnection:
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

"""NOCA controller integration for Open Desktop AI."""

from .app_launcher import (
    APPROVED_APPS,
    ApprovedAppLauncher,
    ApprovedAppSpec,
    LaunchResult,
    ResolvedApp,
    approved_app_or_none,
    resolve_approved_app,
    resolve_installed_app,
)
from .controller_host import (
    ControllerConnection,
    NocaControllerHost,
    verify_noca_manifest,
)
from .lifecycle import ControllerLifecycleManager, LifecycleSnapshot, LifecycleState
from .noca_client import ActionOutcome, NocaComputerClient, NocaControllerError
from .observation import CachedWindowObserver, ObservationStats, capture_optimized, decode_state_image
from .text_entry import TextEntryResult, VerifiedTextEntry, collect_uia_nodes, extract_node_texts

__all__ = [
    "APPROVED_APPS",
    "ActionOutcome",
    "ApprovedAppLauncher",
    "ApprovedAppSpec",
    "CachedWindowObserver",
    "ControllerConnection",
    "ControllerLifecycleManager",
    "LaunchResult",
    "ResolvedApp",
    "LifecycleSnapshot",
    "LifecycleState",
    "NocaComputerClient",
    "NocaControllerError",
    "NocaControllerHost",
    "ObservationStats",
    "TextEntryResult",
    "VerifiedTextEntry",
    "capture_optimized",
    "collect_uia_nodes",
    "decode_state_image",
    "extract_node_texts",
    "approved_app_or_none",
    "resolve_approved_app",
    "resolve_installed_app",
    "verify_noca_manifest",
]

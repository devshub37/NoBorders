"""Compatibility shim re-exporting Hub server symbols from `noborders.hub.server`."""

from __future__ import annotations

from ..hub.server import (
    PRINCIPAL_KEY,
    PROJECT_ROOT,
    WEB_STATIC_DIR,
    ConnectedPhonePeer,
    MacHubServer,
    _PendingStream,
)

__all__ = [
    "ConnectedPhonePeer",
    "MacHubServer",
    "PRINCIPAL_KEY",
    "PROJECT_ROOT",
    "WEB_STATIC_DIR",
    "_PendingStream",
]

"""Workspace view panels for the NoBorders Windows Desktop app."""

from __future__ import annotations

from .explorer import ClipboardView, PairingView
from .peers import PeersView
from .player import build_media_player_button, open_media_player

__all__ = [
    "ClipboardView",
    "PairingView",
    "PeersView",
    "build_media_player_button",
    "open_media_player",
]

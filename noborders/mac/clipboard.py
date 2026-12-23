"""Compatibility shim re-exporting clipboard symbols from `noborders.hub.clipboard`."""

from __future__ import annotations

from ..hub.clipboard import ClipboardEntry, ClipboardManager

__all__ = ["ClipboardEntry", "ClipboardManager"]

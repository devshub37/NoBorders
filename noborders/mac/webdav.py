"""Compatibility shim re-exporting WebDAV bridge symbols from `noborders.hub.webdav`."""

from __future__ import annotations

from ..hub.webdav import DAV_METHODS, WebDAVBridge

__all__ = ["DAV_METHODS", "WebDAVBridge"]

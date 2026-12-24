"""Health, version, and app update routes for the NoBorders Hub."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from ... import __version__
from ...core.updater import (
    current_platform_key,
    download_verified_asset,
    fetch_latest_release,
    is_newer_version,
    validate_github_release_url,
)

if TYPE_CHECKING:
    from ..server import MacHubServer


def register_updates_routes(app: web.Application, hub: "MacHubServer") -> None:
    from ..server import PRINCIPAL_KEY

    async def handle_health(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "service": "noborders-mac",
                "version": __version__,
                "device_id": hub.identity.device_id,
                "device_name": hub.identity.device_name,
                "platform": hub.identity.platform,
                "tls_port": hub.bound_tls_port,
                "tls_cert_sha256": hub.tls_cert_sha256,
                "relay_connected": bool(hub.relay_client and hub.relay_client.connected),
                "apk_available": hub._apk_path() is not None,
            }
        )

    async def handle_app_version(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "version": __version__,
                "platform": hub.identity.platform,
                "frozen": bool(getattr(sys, "frozen", False)),
            }
        )

    async def handle_app_update_check(request: web.Request) -> web.Response:
        force = request.query.get("force", "0") in {"1", "true"}
        plat = request.query.get("platform", "").strip().lower() or current_platform_key()
        cur_ver = request.query.get("current_version", "").strip().lstrip("vV") or __version__
        now = time.time()
        if force or hub._update_cache is None or (now - hub._update_cache_ts) >= 900:
            try:
                info = await fetch_latest_release()
            except Exception as exc:
                return web.json_response({"error": "update_check_failed", "message": str(exc)}, status=502)
            hub._update_cache = info.to_dict()
            hub._update_cache_ts = now
        raw = hub._update_cache
        assets = raw.get("assets") or {}
        return web.json_response(
            {
                "current_version": cur_ver,
                "latest_version": raw["version"],
                "tag": raw["tag"],
                "update_available": is_newer_version(cur_ver, raw["version"]),
                "release_notes_url": raw["release_notes_url"],
                "published_at": raw.get("published_at", ""),
                "platform": plat,
                "asset": assets.get(plat),
                "assets": assets,
                "checked_at": hub._update_cache_ts,
            }
        )

    async def handle_app_update_download(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin" or not hub._is_direct_loopback(request):
            return web.json_response(
                {"error": "forbidden", "message": "Only the local host device can download app updates"},
                status=403,
            )
        body = await request.json() if request.can_read_body else {}
        url = str(body.get("url") or "").strip()
        filename = Path(str(body.get("filename") or "update.bin")).name
        expected_sha = str(body.get("sha256") or "").strip().lower()
        if not url:
            return web.json_response({"error": "bad_request", "message": "Missing update download URL"}, status=400)
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
            return web.json_response(
                {"error": "bad_request", "message": "Missing or invalid 64-hex SHA-256 checksum"},
                status=400,
            )
        allowed_origin = os.environ.get("NOBORDERS_UPDATE_MANIFEST_URL") or None
        try:
            safe_url = validate_github_release_url(url, allowed_loopback_origin=allowed_origin)
        except ValueError as exc:
            return web.json_response({"error": "forbidden", "message": str(exc)}, status=403)
        dest = hub.config.state_dir / "updates" / filename
        try:
            meta = await download_verified_asset(
                safe_url,
                dest,
                expected_sha256=expected_sha,
                require_sha256=True,
            )
            return web.json_response(meta)
        except Exception as exc:
            return web.json_response({"error": "update_download_failed", "message": str(exc)}, status=400)

    app.router.add_get("/api/health", handle_health)
    app.router.add_get("/api/app/version", handle_app_version)
    app.router.add_get("/api/app/update/check", handle_app_update_check)
    app.router.add_post("/api/app/update/download", handle_app_update_download)

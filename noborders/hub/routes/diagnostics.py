"""Redacted diagnostics bundle route for the NoBorders Hub."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from aiohttp import web

from ... import __version__
from ...core.logging_setup import read_log_tail

if TYPE_CHECKING:
    from ..server import MacHubServer


def register_diagnostics_routes(app: web.Application, hub: "MacHubServer") -> None:
    from ..server import PRINCIPAL_KEY

    async def handle_diagnostics(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        role = principal.get("role")
        if role == "peer":
            pid = str(principal.get("id") or "")
            conn = hub.connected_peers.get(pid)
            return web.json_response(
                {
                    "role": "peer",
                    "service": "noborders-mac",
                    "version": __version__,
                    "platform": hub.identity.platform,
                    "peer_id": pid,
                    "connected": conn is not None,
                    "transport": conn.transport if conn else None,
                }
            )

        if role != "mac_admin":
            return web.json_response({"error": "forbidden"}, status=403)

        roots_raw = await asyncio.to_thread(hub.storage.list_roots_entries)
        redacted_roots = [
            {
                "root_id": r.get("root_id"),
                "name": r.get("name"),
                "readonly": bool(r.get("readonly", False)),
            }
            for r in roots_raw
        ]
        redacted_peers: list[dict[str, Any]] = []
        for p in hub._peers_payload():
            redacted_peers.append(
                {
                    "peer_id": p.get("peer_id"),
                    "name": p.get("name"),
                    "platform": p.get("platform"),
                    "connected": bool(p.get("connected")),
                    "transport": p.get("transport"),
                    "has_e2ee": bool(p.get("has_e2ee")),
                    "readonly": bool(p.get("readonly", True)),
                    "finder_mounted": bool(p.get("finder_mounted")),
                }
            )

        log_tail = await asyncio.to_thread(
            read_log_tail,
            name="hub",
            state_dir=hub.config.state_dir,
            max_lines=150,
        )

        return web.json_response(
            {
                "role": "mac_admin",
                "service": "noborders-mac",
                "version": __version__,
                "device_id": hub.identity.device_id,
                "device_name": hub.identity.device_name,
                "platform": hub.identity.platform,
                "port": hub.bound_port,
                "tls_port": hub.bound_tls_port,
                "tls_enabled": bool(hub.tls_cert_sha256),
                "webdav_port": hub.bound_webdav_port,
                "relay_configured": bool(hub.config.relay_url),
                "relay_connected": bool(hub.relay_client and hub.relay_client.connected),
                "auto_mount_finder": bool(hub.config.auto_mount_finder),
                "allow_permanent_delete": bool(hub.config.allow_permanent_delete),
                "roots": redacted_roots,
                "peers": redacted_peers,
                "log_tail": log_tail,
            }
        )

    app.router.add_get("/api/diagnostics", handle_diagnostics)

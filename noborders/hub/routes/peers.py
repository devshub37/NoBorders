"""Peer listing, revocation, and offline cleanup routes for the NoBorders Hub."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from ..server import MacHubServer


def register_peers_routes(app: web.Application, hub: "MacHubServer") -> None:
    from ..server import PRINCIPAL_KEY

    async def handle_peers_list(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        peers = hub._peers_payload()
        if principal.get("role") == "peer":
            pid = principal.get("id", "")
            peers = [p for p in peers if p.get("peer_id") == pid]
        return web.json_response({"peers": peers})

    async def handle_peer_revoke(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can unlink devices"},
                status=403,
            )
        peer_id = request.match_info["peer_id"]
        ok = await hub.disconnect_and_revoke_peer(peer_id, notify_peer=True)
        return web.json_response({"revoked": ok, "peer_id": peer_id})

    async def handle_peers_clear_offline(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can remove offline devices"},
                status=403,
            )
        online_ids = set(hub.connected_peers.keys())
        removed = 0
        for pid in list(hub.pair_store.peers.keys()):
            if pid not in online_ids:
                if hub.pair_store.delete_peer(pid):
                    removed += 1
        await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})
        return web.json_response({"removed": removed, "peers": hub._peers_payload()})

    app.router.add_get("/api/peers", handle_peers_list)
    app.router.add_delete("/api/peers/offline", handle_peers_clear_offline)
    app.router.add_delete("/api/peers/{peer_id}", handle_peer_revoke)

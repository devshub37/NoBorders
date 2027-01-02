"""Default and per-peer access policy routes for the NoBorders Hub."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from aiohttp import web

from ...core.identity import _UNSET

if TYPE_CHECKING:
    from ..server import MacHubServer


def _unwrap_policy_fields(
    body: dict[str, Any],
    *,
    primary_nested_key: str,
    secondary_nested_key: str,
) -> tuple[Any, Any, Any, Any]:
    """Extract policy fields from nested `access_policy` / `default_access_policy` or top-level keys."""
    nested: dict[str, Any] = {}
    if isinstance(body.get(primary_nested_key), dict):
        nested = body[primary_nested_key]
    elif isinstance(body.get(secondary_nested_key), dict):
        nested = body[secondary_nested_key]

    def _pick(key: str) -> Any:
        if key in nested:
            return nested[key]
        if key in body:
            return body[key]
        return _UNSET

    raw_ro = _pick("readonly")
    readonly = bool(raw_ro) if raw_ro is not _UNSET else _UNSET
    allowed_roots = _pick("allowed_roots")
    allowed_paths = _pick("allowed_paths")
    denied_paths = _pick("denied_paths")
    return readonly, allowed_roots, allowed_paths, denied_paths


def _canonical_access_changed_payload(pol: dict[str, Any]) -> dict[str, Any]:
    canonical = {
        "readonly": bool(pol.get("readonly", True)),
        "allowed_roots": list(pol["allowed_roots"]) if pol.get("allowed_roots") is not None else None,
        "allowed_paths": list(pol["allowed_paths"]) if pol.get("allowed_paths") is not None else None,
        "denied_paths": list(pol.get("denied_paths") or []),
    }
    return {
        **canonical,
        "access_policy": dict(canonical),
    }


def register_access_routes(app: web.Application, hub: "MacHubServer") -> None:
    from ..server import PRINCIPAL_KEY

    async def handle_access_default_get(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response({"error": "forbidden"}, status=403)
        pol = dict(hub.pair_store.default_access_policy)
        return web.json_response(
            {
                **pol,
                "default_access_policy": pol,
                "roots": await asyncio.to_thread(hub.storage.list_roots_entries),
            }
        )

    async def handle_access_default_post(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            body = await request.json() if request.can_read_body else {}
        except Exception:
            return web.json_response({"error": "invalid_json", "message": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "invalid_json", "message": "JSON object required"}, status=400)
        readonly, allowed_roots, allowed_paths, denied_paths = _unwrap_policy_fields(
            body,
            primary_nested_key="default_access_policy",
            secondary_nested_key="access_policy",
        )
        policy = hub.pair_store.set_default_access_policy(
            readonly=readonly,
            allowed_roots=allowed_roots,
            allowed_paths=allowed_paths,
            denied_paths=denied_paths,
        )
        if body.get("apply_to_existing"):
            for pid, p in list(hub.pair_store.peers.items()):
                if p.revoked:
                    continue
                hub.pair_store.set_peer_access(
                    pid,
                    readonly=bool(policy.get("readonly", True)),
                    allowed_roots=policy["allowed_roots"],
                    allowed_paths=policy["allowed_paths"],
                    denied_paths=policy["denied_paths"],
                )
                conn = hub.connected_peers.get(pid)
                if conn is not None:
                    peer_obj = hub.pair_store.get_peer(pid)
                    peer_pol = peer_obj.access_policy_dict() if peer_obj is not None else dict(policy)
                    try:
                        await conn.rpc.notify("peer.access_changed", _canonical_access_changed_payload(peer_pol))
                    except Exception:
                        pass
            await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})
        await hub._broadcast_browser_event("settings.changed", {"default_access_policy": policy}, admin_only=True)
        return web.json_response({"ok": True, **policy, "default_access_policy": policy})

    async def handle_peer_access_get(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response({"error": "forbidden"}, status=403)
        peer_id = request.match_info["peer_id"]
        peer = hub.pair_store.get_peer(peer_id)
        if peer is None:
            return web.json_response({"error": "not_found", "message": "Peer not found"}, status=404)
        pol = peer.access_policy_dict()
        return web.json_response(
            {
                "peer_id": peer.peer_id,
                "name": peer.name,
                **pol,
                "access_policy": pol,
                "roots": await asyncio.to_thread(hub.storage.list_roots_entries),
            }
        )

    async def handle_peer_access(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can change device access"},
                status=403,
            )
        peer_id = request.match_info["peer_id"]
        try:
            body = await request.json() if request.can_read_body else {}
        except Exception:
            return web.json_response({"error": "invalid_json", "message": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "invalid_json", "message": "JSON object required"}, status=400)
        readonly, allowed_roots, allowed_paths, denied_paths = _unwrap_policy_fields(
            body,
            primary_nested_key="access_policy",
            secondary_nested_key="default_access_policy",
        )
        ok = hub.pair_store.set_peer_access(
            peer_id,
            readonly=readonly,
            allowed_roots=allowed_roots,
            allowed_paths=allowed_paths,
            denied_paths=denied_paths,
        )
        if not ok:
            return web.json_response({"error": "not_found", "message": "Peer not found"}, status=404)
        peer = hub.pair_store.get_peer(peer_id)
        policy_payload = (
            peer.access_policy_dict()
            if peer is not None
            else {"readonly": True, "allowed_roots": None, "allowed_paths": None, "denied_paths": []}
        )
        conn = hub.connected_peers.get(peer_id)
        if conn is not None:
            try:
                await conn.rpc.notify("peer.access_changed", _canonical_access_changed_payload(policy_payload))
            except Exception:
                pass
        await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})
        return web.json_response(
            {
                "ok": True,
                "peer_id": peer_id,
                **policy_payload,
                "access_policy": policy_payload,
            }
        )

    app.router.add_get("/api/access/default", handle_access_default_get)
    app.router.add_post("/api/access/default", handle_access_default_post)
    app.router.add_get("/api/peers/{peer_id}/access", handle_peer_access_get)
    app.router.add_post("/api/peers/{peer_id}/access", handle_peer_access)

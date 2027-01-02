"""Pairing, local bootstrap, QR SVG, and network status routes for the NoBorders Hub."""

from __future__ import annotations

import asyncio
import io
import json
from typing import TYPE_CHECKING, Any

import qrcode
import qrcode.image.svg
from aiohttp import web

from ...core.discovery import get_local_ipv4_interfaces

if TYPE_CHECKING:
    from ..server import MacHubServer


def register_pair_routes(app: web.Application, hub: "MacHubServer") -> None:
    from ..server import PRINCIPAL_KEY

    async def handle_local_bootstrap(request: web.Request) -> web.Response:
        if not hub._is_direct_loopback(request):
            return web.json_response(
                {"error": "forbidden", "message": "Local bootstrap is only allowed directly on the Mac"},
                status=403,
            )
        return web.json_response(
            {
                "token": hub._local_admin_token,
                "device_id": hub.identity.device_id,
                "device_name": hub.identity.device_name,
                "role": "mac_admin",
            }
        )

    async def handle_pair_create(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can create pairing codes"},
                status=403,
            )
        ch = hub.pair_store.create_pairing_challenge(ttl_seconds=600)
        hub._active_challenge = ch
        return web.json_response(hub.get_pairing_payload(ch))

    async def handle_pair_qr_svg(request: web.Request) -> web.Response:
        principal = hub._authenticate(request)
        is_loopback = hub._is_direct_loopback(request)
        if principal is None:
            if not is_loopback:
                return web.json_response({"error": "unauthorized"}, status=401)
        elif principal.get("role") != "mac_admin" and not is_loopback:
            return web.json_response(
                {"error": "forbidden", "message": "Pairing QR is host-only"},
                status=403,
            )
        payload = await asyncio.to_thread(hub.get_pairing_payload)
        requested_base = request.query.get("base", "").strip().rstrip("/")
        mode = request.query.get("mode", "lan").lower()

        allowed_bases = set(u.rstrip("/") for u in payload.get("lan_urls") or [])
        if payload.get("relay_web_url"):
            allowed_bases.add(payload["relay_web_url"].rstrip("/"))

        if requested_base and requested_base in allowed_bases:
            qr_data = f"{requested_base}/?pair_token={payload['pair_token']}"
            if requested_base.startswith("https://") and payload.get("tls_cert_sha256"):
                qr_data += f"&tls_cert_sha256={payload['tls_cert_sha256']}"
        elif mode == "relay" and payload.get("qr_relay_url"):
            qr_data = payload["qr_relay_url"]
        elif payload.get("qr_lan_url"):
            qr_data = payload["qr_lan_url"]
        else:
            qr_data = payload.get("qr_relay_url") or json.dumps(
                {
                    "v": 1,
                    "mac_id": payload["mac_id"],
                    "mac_name": payload["mac_name"],
                    "pin": payload["pin"],
                    "pair_token": payload["pair_token"],
                },
                separators=(",", ":"),
            )

        def _render_qr_svg(data: str) -> bytes:
            img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
            buf = io.BytesIO()
            img.save(buf)
            return buf.getvalue()

        svg_bytes = await asyncio.to_thread(_render_qr_svg, qr_data)
        return web.Response(body=svg_bytes, content_type="image/svg+xml")

    async def handle_pair_complete(request: web.Request) -> web.Response:
        allowed, retry_after = hub.pair_rate_limiter.allow(hub._client_ip(request))
        if not allowed:
            return web.json_response(
                {"error": "rate_limited", "message": "Too many pairing attempts; try again later"},
                status=429,
                headers={"Retry-After": str(retry_after)},
            )
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json", "message": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "invalid_json", "message": "JSON object required"}, status=400)
        try:
            peer, auth_token = hub.pair_store.complete_pairing(
                pin=body.get("pin"),
                pair_token=body.get("pair_token"),
                peer_id=body.get("device_id"),
                peer_name=body.get("device_name", "Phone"),
                peer_platform=body.get("platform", "unknown"),
                peer_ecdh_public_b64=body.get("ecdh_public_b64"),
                hardware_id=body.get("hardware_id"),
                device_model=body.get("device_model"),
                client_type=body.get("client_type"),
                device_fingerprint=body.get("device_fingerprint"),
                remote_ip=request.remote,
                pop_sig_b64=body.get("pop_sig_b64"),
                pop_ts=body.get("pop_ts"),
            )
        except ValueError as exc:
            return web.json_response({"error": "invalid_pairing", "message": str(exc)}, status=403)

        await hub._close_duplicate_live_peers(peer.peer_id)
        hub._active_challenge = hub.pair_store.create_pairing_challenge(ttl_seconds=600)
        hub._finder_opened_once.discard(peer.peer_id)
        hub._last_mount_errors.pop(peer.peer_id, None)
        await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})

        lan_urls = await asyncio.to_thread(hub.get_lan_urls)
        return web.json_response(
            {
                "role": "peer",
                "peer": peer.public_dict(),
                "readonly": peer.readonly,
                "auth_token": auth_token,
                "mac_id": hub.identity.device_id,
                "mac_name": hub.identity.device_name,
                "mac_pub_b64": hub.identity.ecdh_public_b64,
                "lan_urls": lan_urls,
                "tls_cert_sha256": hub.tls_cert_sha256,
                "relay_url": hub._effective_relay_url(),
            }
        )

    async def handle_network_status(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        is_admin = principal.get("role") == "mac_admin"

        def _collect_admin_net():
            ifaces_list = [{"name": i.name, "ip": i.ip, "kind": i.kind} for i in get_local_ipv4_interfaces()]
            return ifaces_list, hub.get_pairing_payload(), hub.get_lan_urls()

        if is_admin:
            ifaces, pairing, lan_urls = await asyncio.to_thread(_collect_admin_net)
        else:
            ifaces = []
            pairing = None
            lan_urls = await asyncio.to_thread(hub.get_lan_urls)
        webdav_base = (
            f"http://{hub.config.webdav_host}:{hub.bound_webdav_port}/webdav"
            if (is_admin and hub.bound_webdav_port)
            else None
        )
        roots = await asyncio.to_thread(hub._storage_for_request(request).list_roots_entries)
        payload: dict[str, Any] = {
            "mac_id": hub.identity.device_id,
            "mac_name": hub.identity.device_name,
            "platform": hub.identity.platform,
            "port": hub.bound_port,
            "tls_port": hub.bound_tls_port,
            "webdav_base": webdav_base,
            "apk_available": hub._apk_path() is not None,
            "lan_urls": lan_urls,
            "relay_url": hub._effective_relay_url(),
            "relay_connected": bool(hub.relay_client and hub.relay_client.connected),
            "auto_mount_finder": hub.config.auto_mount_finder,
            "allow_permanent_delete": bool(hub.config.allow_permanent_delete),
            "roots": roots,
        }
        if is_admin:
            payload["interfaces"] = ifaces
            payload["finder_drives_dir"] = str(hub.config.finder_drives_dir)
            payload["default_access_policy"] = dict(hub.pair_store.default_access_policy)
            payload["pairing"] = pairing
        return web.json_response(payload)

    app.router.add_get("/api/local/bootstrap", handle_local_bootstrap)
    app.router.add_post("/api/pair/create", handle_pair_create)
    app.router.add_get("/api/pair/qr.svg", handle_pair_qr_svg)
    app.router.add_post("/api/pair/complete", handle_pair_complete)
    app.router.add_get("/api/network/status", handle_network_status)

"""Clipboard sync and history routes for the NoBorders Hub."""

from __future__ import annotations

import base64
import binascii
import json
from typing import TYPE_CHECKING

from aiohttp import web

from ..clipboard import MAX_CLIPBOARD_IMAGE_BYTES, MAX_CLIPBOARD_TEXT_CHARS

if TYPE_CHECKING:
    from ..server import MacHubServer

MAX_CLIPBOARD_BODY_BYTES = 2_500_000


def register_clipboard_routes(app: web.Application, hub: "MacHubServer") -> None:
    from ..server import PRINCIPAL_KEY

    async def handle_clipboard_get(request: web.Request) -> web.Response:
        latest = hub.clipboard.latest()
        return web.json_response(
            {
                "auto_sync": hub.clipboard.auto_sync,
                "latest": latest.to_dict() if latest else None,
                "history": hub.clipboard.list_history(),
            }
        )

    async def handle_clipboard_post(request: web.Request) -> web.Response:
        if request.content_length is not None and request.content_length > MAX_CLIPBOARD_BODY_BYTES:
            return web.json_response(
                {"error": "payload_too_large", "message": "Clipboard payload exceeds maximum size"},
                status=413,
            )
        chunks = bytearray()
        async for chunk in request.content.iter_chunked(65536):
            chunks.extend(chunk)
            if len(chunks) > MAX_CLIPBOARD_BODY_BYTES:
                return web.json_response(
                    {"error": "payload_too_large", "message": "Clipboard payload exceeds maximum size"},
                    status=413,
                )
        raw = bytes(chunks)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            return web.json_response({"error": "invalid_json", "message": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "invalid_json", "message": "JSON object required"}, status=400)

        kind = str(body.get("kind") or "text")
        image_b64 = body.get("image_b64")
        text = body.get("text")
        if kind == "image":
            if not image_b64 or not isinstance(image_b64, str):
                return web.json_response({"error": "bad_request", "message": "Missing image_b64"}, status=400)
            try:
                decoded_img = base64.b64decode(image_b64, validate=True)
            except (binascii.Error, ValueError):
                return web.json_response({"error": "bad_request", "message": "Invalid base64 image"}, status=400)
            if len(decoded_img) > MAX_CLIPBOARD_IMAGE_BYTES:
                return web.json_response(
                    {"error": "payload_too_large", "message": "Clipboard image exceeds maximum size"},
                    status=413,
                )
            if text is not None and len(str(text)) > MAX_CLIPBOARD_TEXT_CHARS:
                return web.json_response(
                    {"error": "payload_too_large", "message": "Clipboard text exceeds maximum length"},
                    status=413,
                )
        else:
            if text is None:
                return web.json_response({"error": "bad_request", "message": "Missing text"}, status=400)
            text_str = str(text)
            if len(text_str) > MAX_CLIPBOARD_TEXT_CHARS:
                return web.json_response(
                    {"error": "payload_too_large", "message": "Clipboard text exceeds maximum length"},
                    status=413,
                )

        principal = request[PRINCIPAL_KEY]
        entry = await hub.clipboard.set_clipboard(
            str(text or "[Image]"),
            kind=kind,
            image_b64=image_b64 if kind == "image" else None,
            source_id=principal["id"],
            source_name=principal["name"],
            update_system=True,
            broadcast=True,
        )
        return web.json_response({"entry": entry.to_dict()})

    async def handle_clipboard_settings(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can modify clipboard settings"},
                status=403,
            )
        try:
            body = await request.json() if request.can_read_body else {}
        except Exception:
            return web.json_response({"error": "invalid_json", "message": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "invalid_json", "message": "JSON object required"}, status=400)
        if "auto_sync" in body:
            hub.clipboard.auto_sync = bool(body["auto_sync"])
        return web.json_response({"auto_sync": hub.clipboard.auto_sync})

    app.router.add_get("/api/clipboard", handle_clipboard_get)
    app.router.add_post("/api/clipboard", handle_clipboard_post)
    app.router.add_post("/api/clipboard/settings", handle_clipboard_settings)

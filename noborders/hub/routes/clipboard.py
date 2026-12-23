"""Clipboard sync and history routes for the NoBorders Hub."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from ..server import MacHubServer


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
        body = await request.json()
        kind = str(body.get("kind") or "text")
        image_b64 = body.get("image_b64")
        text = body.get("text")
        if kind == "image":
            if not image_b64 or not isinstance(image_b64, str):
                return web.json_response({"error": "bad_request", "message": "Missing image_b64"}, status=400)
        elif text is None:
            return web.json_response({"error": "bad_request", "message": "Missing text"}, status=400)
        principal = request[PRINCIPAL_KEY]
        entry = await hub.clipboard.set_clipboard(
            str(text or "[Image]"),
            kind=kind,
            image_b64=image_b64 if kind == "image" else None,
            source_id=body.get("source_id") or principal["id"],
            source_name=body.get("source_name") or principal["name"],
            update_system=True,
            broadcast=True,
        )
        return web.json_response({"entry": entry.to_dict()})

    async def handle_clipboard_settings(request: web.Request) -> web.Response:
        body = await request.json()
        if "auto_sync" in body:
            hub.clipboard.auto_sync = bool(body["auto_sync"])
        return web.json_response({"auto_sync": hub.clipboard.auto_sync})

    app.router.add_get("/api/clipboard", handle_clipboard_get)
    app.router.add_post("/api/clipboard", handle_clipboard_post)
    app.router.add_post("/api/clipboard/settings", handle_clipboard_settings)

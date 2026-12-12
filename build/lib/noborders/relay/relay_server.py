"""Cross-network WebSocket + HTTP relay for NoBorders Mac Hubs and Phone clients."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from aiohttp import web

from ..core.config import RelayConfig


@dataclass
class RegisteredMac:
    device_id: str
    device_name: str
    ecdh_public_b64: str
    ws: web.WebSocketResponse
    connected_at: float = field(default_factory=time.time)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send_json(self, obj: dict[str, Any]) -> None:
        async with self.send_lock:
            await self.ws.send_str(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))


class RelayServer:
    """Routes E2EE peer RPC streams and tunneled Web UI requests across different networks."""

    def __init__(self, config: Optional[RelayConfig] = None) -> None:
        self.config = config or RelayConfig()
        self.macs: dict[str, RegisteredMac] = {}
        self.peer_sockets: dict[str, tuple[str, web.WebSocketResponse]] = {}
        self.browser_sockets: dict[str, tuple[str, web.WebSocketResponse]] = {}
        self.pending_http: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.pending_http_streams: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self.pending_pair: dict[str, asyncio.Future[dict[str, Any]]] = {}

        self.app = self._build_app()
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self.bound_port: int = self.config.port

    def _build_app(self) -> web.Application:
        app = web.Application(client_max_size=1024 * 1024 * 1024)
        app.router.add_get("/", self.handle_root)
        app.router.add_get("/api/relay/health", self.handle_health)
        app.router.add_get("/api/relay/mac/{mac_id}/online", self.handle_mac_online)
        app.router.add_post("/api/relay/pair", self.handle_relay_pair)
        app.router.add_get("/ws/relay", self.handle_mac_ws)
        app.router.add_get("/ws/peer/{mac_id}", self.handle_peer_ws)
        app.router.add_route("*", "/r/{mac_id}", self.handle_redirect_slash)
        app.router.add_route("*", "/r/{mac_id}/{tail:.*}", self.handle_tunnel_route)
        return app

    async def start(self) -> None:
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.config.host, self.config.port)
        await self._site.start()
        srv = getattr(self._site, "_server", None)
        if srv and getattr(srv, "sockets", None):
            self.bound_port = srv.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for fut in list(self.pending_http.values()):
            if not fut.done():
                fut.cancel()
        for fut in list(self.pending_pair.values()):
            if not fut.done():
                fut.cancel()
        for _, ws in list(self.peer_sockets.values()):
            await ws.close()
        for _, ws in list(self.browser_sockets.values()):
            await ws.close()
        for mac in list(self.macs.values()):
            await mac.ws.close()
        if self._runner is not None:
            await self._runner.cleanup()

    async def handle_health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "service": "noborders-relay",
                "connected_macs": len(self.macs),
            }
        )

    async def handle_mac_online(self, request: web.Request) -> web.Response:
        mac_id = request.match_info["mac_id"]
        mac = self.macs.get(mac_id)
        return web.json_response(
            {
                "online": mac is not None and not mac.ws.closed,
                "mac_id": mac_id,
                "mac_name": mac.device_name if mac else None,
            }
        )

    async def handle_relay_pair(self, request: web.Request) -> web.Response:
        body = await request.json()
        mac_id = (body.get("mac_id") or "").strip()
        mac = self.macs.get(mac_id)
        if mac is None or mac.ws.closed:
            return web.json_response({"error": "mac_offline", "message": "Target Mac is not connected to relay"}, status=404)

        req_id = uuid.uuid4().hex[:12]
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending_pair[req_id] = fut
        try:
            await mac.send_json(
                {
                    "type": "pair_lookup",
                    "req_id": req_id,
                    "pin": body.get("pin"),
                    "pair_token": body.get("pair_token"),
                    "device_id": body.get("device_id"),
                    "device_name": body.get("device_name", "Phone"),
                    "platform": body.get("platform", "unknown"),
                    "ecdh_public_b64": body.get("ecdh_public_b64"),
                }
            )
            res = await asyncio.wait_for(fut, timeout=15.0)
            if not res.get("ok"):
                return web.json_response({"error": "invalid_pairing", "message": res.get("error", "Invalid PIN")}, status=403)
            return web.json_response(res)
        except asyncio.TimeoutError:
            return web.json_response({"error": "timeout"}, status=504)
        finally:
            self.pending_pair.pop(req_id, None)

    async def handle_mac_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=64 * 1024 * 1024, heartbeat=20.0)
        await ws.prepare(request)

        registered: Optional[RegisteredMac] = None
        try:
            first = await asyncio.wait_for(ws.receive(), timeout=15.0)
            if first.type != web.WSMsgType.TEXT:
                await ws.close()
                return ws
            reg = json.loads(first.data)
            if reg.get("type") != "mac_register" or not reg.get("device_id"):
                await ws.close()
                return ws

            mac_id = reg["device_id"]
            old = self.macs.pop(mac_id, None)
            if old is not None and not old.ws.closed:
                await old.ws.close()

            registered = RegisteredMac(
                device_id=mac_id,
                device_name=reg.get("device_name", "Mac"),
                ecdh_public_b64=reg.get("ecdh_public_b64", ""),
                ws=ws,
            )
            self.macs[mac_id] = registered

            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    if msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                        break
                    continue
                data = json.loads(msg.data)
                mtype = data.get("type")

                if mtype == "peer_frame":
                    sid = data.get("session_id")
                    target = self.peer_sockets.get(sid)
                    if target is not None and not target[1].closed:
                        await target[1].send_str(data["payload"])

                elif mtype == "peer_close":
                    sid = data.get("session_id")
                    target = self.peer_sockets.pop(sid, None)
                    if target is not None and not target[1].closed:
                        await target[1].close()

                elif mtype == "http_res":
                    req_id = data.get("req_id")
                    fut = self.pending_http.get(req_id)
                    if fut and not fut.done():
                        fut.set_result(data)

                elif mtype in {"http_res_start", "http_res_chunk", "http_res_end"}:
                    req_id = data.get("req_id")
                    q = self.pending_http_streams.get(req_id)
                    if q is not None:
                        await q.put(data)

                elif mtype == "pair_lookup_res":
                    req_id = data.get("req_id")
                    fut = self.pending_pair.get(req_id)
                    if fut and not fut.done():
                        fut.set_result(data["result"])

                elif mtype == "browser_ws_frame":
                    sid = data.get("session_id")
                    btgt = self.browser_sockets.get(sid)
                    if btgt is not None and not btgt[1].closed:
                        await btgt[1].send_str(data["payload"])

                elif mtype == "browser_ws_close":
                    sid = data.get("session_id")
                    btgt = self.browser_sockets.pop(sid, None)
                    if btgt is not None and not btgt[1].closed:
                        await btgt[1].close()

        except Exception:
            pass
        finally:
            if registered is not None and self.macs.get(registered.device_id) is registered:
                del self.macs[registered.device_id]
                for sid, (mid, pws) in list(self.peer_sockets.items()):
                    if mid == registered.device_id:
                        self.peer_sockets.pop(sid, None)
                        await pws.close()
                for sid, (mid, bws) in list(self.browser_sockets.items()):
                    if mid == registered.device_id:
                        self.browser_sockets.pop(sid, None)
                        await bws.close()
        return ws

    async def handle_peer_ws(self, request: web.Request) -> web.WebSocketResponse:
        mac_id = request.match_info["mac_id"]
        mac = self.macs.get(mac_id)
        ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024, heartbeat=20.0)
        await ws.prepare(request)

        if mac is None or mac.ws.closed:
            await ws.send_str(json.dumps({"type": "peer_auth_error", "error": "mac_offline"}))
            await ws.close(code=4004, message=b"Mac offline")
            return ws

        session_id = uuid.uuid4().hex[:14]
        self.peer_sockets[session_id] = (mac_id, ws)
        try:
            await mac.send_json({"type": "peer_open", "session_id": session_id})
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    if mac.ws.closed:
                        break
                    await mac.send_json(
                        {
                            "type": "peer_frame",
                            "session_id": session_id,
                            "payload": msg.data,
                        }
                    )
                elif msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                    break
        except Exception:
            pass
        finally:
            self.peer_sockets.pop(session_id, None)
            if not mac.ws.closed:
                try:
                    await mac.send_json({"type": "peer_close", "session_id": session_id})
                except Exception:
                    pass
        return ws

    async def handle_redirect_slash(self, request: web.Request) -> web.Response:
        mac_id = request.match_info["mac_id"]
        qs = f"?{request.query_string}" if request.query_string else ""
        raise web.HTTPFound(location=f"/r/{mac_id}/{qs}")

    async def handle_tunnel_route(self, request: web.Request) -> web.StreamResponse:
        mac_id = request.match_info["mac_id"]
        mac = self.macs.get(mac_id)
        if mac is None or mac.ws.closed:
            return web.json_response(
                {"error": "mac_offline", "message": f"Mac '{mac_id}' is currently offline on relay"},
                status=503,
            )

        prefix = f"/r/{mac_id}"
        forwarded_path_qs = request.rel_url.path_qs
        if forwarded_path_qs.startswith(prefix):
            forwarded_path_qs = forwarded_path_qs[len(prefix) :] or "/"
        if not forwarded_path_qs.startswith("/"):
            forwarded_path_qs = "/" + forwarded_path_qs

        if request.headers.get("Upgrade", "").lower() == "websocket":
            ws = web.WebSocketResponse(max_msg_size=8 * 1024 * 1024, heartbeat=25.0)
            await ws.prepare(request)
            sid = uuid.uuid4().hex[:14]
            self.browser_sockets[sid] = (mac_id, ws)
            token = request.query.get("token")
            try:
                await mac.send_json(
                    {
                        "type": "browser_ws_open",
                        "session_id": sid,
                        "path": forwarded_path_qs,
                        "token": token,
                    }
                )
                async for msg in ws:
                    if msg.type == web.WSMsgType.TEXT:
                        await mac.send_json(
                            {
                                "type": "browser_ws_frame",
                                "session_id": sid,
                                "payload": msg.data,
                            }
                        )
                    elif msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                        break
            finally:
                self.browser_sockets.pop(sid, None)
                if not mac.ws.closed:
                    try:
                        await mac.send_json({"type": "browser_ws_close", "session_id": sid})
                    except Exception:
                        pass
            return ws

        req_id = uuid.uuid4().hex[:14]
        body = await request.read()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.pending_http_streams[req_id] = queue
        try:
            await mac.send_json(
                {
                    "type": "http_req",
                    "req_id": req_id,
                    "method": request.method,
                    "path": forwarded_path_qs,
                    "headers": dict(request.headers),
                    "body_b64": base64.b64encode(body).decode("ascii") if body else "",
                }
            )
            start_msg = await asyncio.wait_for(queue.get(), timeout=120.0)
            headers = dict(start_msg.get("headers") or {})
            headers.pop("Transfer-Encoding", None)
            headers.pop("transfer-encoding", None)
            resp = web.StreamResponse(
                status=int(start_msg.get("status", 200)),
                headers=headers,
            )
            await resp.prepare(request)
            while True:
                item = await asyncio.wait_for(queue.get(), timeout=120.0)
                if item.get("type") == "http_res_chunk":
                    chunk = base64.b64decode((item.get("chunk_b64") or "").encode("ascii"))
                    if chunk:
                        await resp.write(chunk)
                elif item.get("type") == "http_res_end":
                    break
            await resp.write_eof()
            return resp
        except asyncio.TimeoutError:
            return web.json_response({"error": "gateway_timeout"}, status=504)
        finally:
            self.pending_http_streams.pop(req_id, None)

    async def handle_root(self, request: web.Request) -> web.Response:
        html = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>NoBorders Relay</title>
  <style>
    :root { color-scheme: dark; }
    body { margin:0; font-family: -apple-system, BlinkMacSystemFont, "Inter", sans-serif;
      background:#0b0f14; color:#e6edf3; display:grid; place-items:center; min-height:100vh; padding:20px; }
    .card { width:100%; max-width:420px; background:#121821; border:1px solid #243041;
      border-radius:16px; padding:24px; box-shadow:0 24px 64px rgba(0,0,0,.45); }
    h1 { margin:0 0 8px; font-size:20px; }
    p { margin:0 0 18px; color:#93a4b8; font-size:14px; line-height:1.45; }
    label { display:block; font-size:12px; color:#93a4b8; margin-bottom:6px; }
    input { width:100%; box-sizing:border-box; padding:11px 12px; border-radius:10px;
      border:1px solid #2b394d; background:#0b0f14; color:#fff; font-size:15px; margin-bottom:14px; }
    button { width:100%; padding:12px; border:0; border-radius:10px; background:#0ea5e9;
      color:#04131c; font-weight:700; font-size:15px; cursor:pointer; }
    button:hover { background:#38bdf8; }
    .err { color:#fb7185; font-size:13px; margin-top:10px; min-height:18px; }
  </style>
</head>
<body>
  <div class="card">
    <h1>NoBorders Relay</h1>
    <p>Connect to your Mac from any Wi-Fi or cellular network. Enter the Mac ID shown in your NoBorders Mac dashboard.</p>
    <form id="f">
      <label for="macId">Mac ID</label>
      <input id="macId" placeholder="e.g. a1b2c3d4e5f67890" required autocomplete="off" />
      <button type="submit">Open Mac Workspace</button>
      <div class="err" id="err"></div>
    </form>
  </div>
  <script>
    document.getElementById('f').addEventListener('submit', async (e) => {
      e.preventDefault();
      const id = document.getElementById('macId').value.trim();
      const err = document.getElementById('err');
      err.textContent = '';
      if (!id) return;
      const r = await fetch('/api/relay/mac/' + encodeURIComponent(id) + '/online');
      const d = await r.json();
      if (!d.online) {
        err.textContent = 'That Mac is not connected to this relay right now.';
        return;
      }
      location.href = '/r/' + encodeURIComponent(id) + '/';
    });
  </script>
</body>
</html>"""
        return web.Response(text=html, content_type="text/html")

"""Cross-network WebSocket + HTTP relay for NoBorders Mac Hubs and Phone clients."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from aiohttp import web

from ..core.config import RelayConfig
from ..core.crypto import verify_p256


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
        self.pinned_mac_keys: dict[str, str] = self._load_pinned_mac_keys()

        self.app = self._build_app()
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self.bound_port: int = self.config.port

    def _build_app(self) -> web.Application:
        app = web.Application(client_max_size=0)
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
                    "hardware_id": body.get("hardware_id"),
                    "device_model": body.get("device_model"),
                    "client_type": body.get("client_type"),
                    "device_fingerprint": body.get("device_fingerprint"),
                    "remote_ip": request.remote,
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

    def _pinned_keys_path(self) -> Path:
        return Path(self.config.state_dir) / "pinned_hosts.json"

    def _load_pinned_mac_keys(self) -> dict[str, str]:
        try:
            path = self._pinned_keys_path()
            if path.exists():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {str(k): str(v) for k, v in raw.items() if k and v}
        except Exception:
            pass
        return {}

    def _save_pinned_mac_keys(self) -> None:
        try:
            path = self._pinned_keys_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self.pinned_mac_keys, indent=2), encoding="utf-8")
            os.chmod(path, 0o600)
        except Exception:
            pass

    async def handle_mac_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=64 * 1024 * 1024, heartbeat=20.0)
        await ws.prepare(request)

        registered: Optional[RegisteredMac] = None
        try:
            nonce = secrets.token_urlsafe(24)
            await ws.send_str(json.dumps({"type": "relay_challenge", "nonce": nonce}))
            first = await asyncio.wait_for(ws.receive(), timeout=15.0)
            if first.type != web.WSMsgType.TEXT:
                await ws.close()
                return ws
            reg = json.loads(first.data)
            mac_id = str(reg.get("device_id") or "").strip()
            pub_b64 = str(reg.get("ecdh_public_b64") or "").strip()
            sig_b64 = str(reg.get("sig_b64") or "").strip()
            try:
                ts = int(reg.get("ts") or 0)
            except (TypeError, ValueError):
                ts = 0
            if (
                reg.get("type") != "mac_register"
                or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", mac_id)
                or not pub_b64
                or abs(time.time() - ts) > 300
            ):
                await ws.close(code=4001, message=b"Invalid relay registration")
                return ws

            auth_msg = f"noborders-relay-register-v1:{mac_id}:{nonce}:{ts}".encode("utf-8")
            if not verify_p256(pub_b64, auth_msg, sig_b64):
                await ws.close(code=4001, message=b"Relay auth failed")
                return ws

            expected_pub = self.pinned_mac_keys.get(mac_id)
            if expected_pub is not None and expected_pub != pub_b64:
                await ws.close(code=4003, message=b"Device key mismatch")
                return ws
            if expected_pub is None:
                self.pinned_mac_keys[mac_id] = pub_b64
                self._save_pinned_mac_keys()

            old = self.macs.pop(mac_id, None)
            if old is not None and not old.ws.closed:
                await old.ws.close()

            registered = RegisteredMac(
                device_id=mac_id,
                device_name=reg.get("device_name", "Host"),
                ecdh_public_b64=pub_b64,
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
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.pending_http_streams[req_id] = queue
        try:
            req_headers = dict(request.headers)
            content_len = request.content_length
            stream_body = request.can_read_body and (content_len is None or content_len > 2 * 1024 * 1024)
            if stream_body:
                await mac.send_json(
                    {
                        "type": "http_req_start",
                        "req_id": req_id,
                        "method": request.method,
                        "path": forwarded_path_qs,
                        "headers": req_headers,
                    }
                )
                async for chunk in request.content.iter_chunked(524288):
                    await mac.send_json(
                        {
                            "type": "http_req_chunk",
                            "req_id": req_id,
                            "chunk_b64": base64.b64encode(chunk).decode("ascii"),
                        }
                    )
                await mac.send_json({"type": "http_req_end", "req_id": req_id})
            else:
                body = await request.read()
                await mac.send_json(
                    {
                        "type": "http_req",
                        "req_id": req_id,
                        "method": request.method,
                        "path": forwarded_path_qs,
                        "headers": req_headers,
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
    :root { color-scheme: light; }
    body { margin:0; font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
      background:#F8F5F0; color:#14110E; display:grid; place-items:center; min-height:100vh; padding:20px; }
    .card { width:100%; max-width:420px; background:#FFFFFF; border:1px solid #E4DDD3;
      border-radius:16px; padding:26px; box-shadow:0 18px 48px rgba(17,15,13,.08); }
    .brand { display:inline-block; font-size:11px; font-weight:700; letter-spacing:.08em; text-transform:uppercase;
      color:#7D4E2D; background:rgba(125,78,45,.1); border-radius:999px; padding:4px 10px; margin-bottom:10px; }
    h1 { margin:0 0 8px; font-size:21px; color:#110F0D; }
    p { margin:0 0 18px; color:#6F6256; font-size:14px; line-height:1.5; }
    label { display:block; font-size:12px; font-weight:600; color:#6F6256; margin-bottom:6px; }
    input { width:100%; box-sizing:border-box; padding:11px 12px; border-radius:10px;
      border:1px solid #CFC4B4; background:#F8F5F0; color:#14110E; font-size:15px; margin-bottom:14px; }
    input:focus { outline:none; border-color:#7D4E2D; background:#FFFFFF; }
    button { width:100%; padding:12px; border:0; border-radius:10px; background:#110F0D;
      color:#FFFFFF; font-weight:700; font-size:15px; cursor:pointer; }
    button:hover { background:#7D4E2D; }
    .err { color:#9B2C2C; font-size:13px; margin-top:10px; min-height:18px; }
  </style>
</head>
<body>
  <div class="card">
    <span class="brand">NoBorders</span>
    <h1>Private Relay</h1>
    <p>Connect to your Mac or Windows PC from any Wi-Fi or cellular network. Enter the Device ID shown in your NoBorders desktop hub.</p>
    <form id="f">
      <label for="macId">Device ID</label>
      <input id="macId" placeholder="e.g. a1b2c3d4e5f67890" required autocomplete="off" />
      <button type="submit">Open Device Workspace</button>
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
        err.textContent = 'That device is not connected to this relay right now.';
        return;
      }
      location.href = '/r/' + encodeURIComponent(id) + '/';
    });
  </script>
</body>
</html>"""
        return web.Response(text=html, content_type="text/html")

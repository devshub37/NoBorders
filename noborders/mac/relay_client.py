"""Outbound WebSocket tunnel connecting Mac Hub to a remote NoBorders Relay server."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any, Callable, Optional

import aiohttp

from ..core.crypto import sign_p256
from ..core.identity import DeviceIdentity


class RelayTunnelTransport:
    """Adapter exposing send(str) over a relayed session_id inside the Mac->Relay WS."""

    def __init__(self, send_fn: Callable[[dict[str, Any]], Any], session_id: str) -> None:
        self._send_fn = send_fn
        self.session_id = session_id

    async def send_text(self, text: str) -> None:
        await self._send_fn(
            {
                "type": "peer_frame",
                "session_id": self.session_id,
                "payload": text,
            }
        )

    async def close(self) -> None:
        try:
            await self._send_fn({"type": "peer_close", "session_id": self.session_id})
        except Exception:
            pass


class RelayTunnelClient:
    """Maintains an outbound tunnel to `noborders-relay` for cross-Wi-Fi access."""

    def __init__(
        self,
        *,
        relay_url: str,
        identity: DeviceIdentity,
        local_http_port: int,
        internal_relay_secret: str,
        on_peer_session_open: Callable[[str, RelayTunnelTransport], Any],
        on_peer_session_frame: Callable[[str, str], Any],
        on_peer_session_close: Callable[[str], Any],
        on_pair_code_request: Callable[[dict[str, Any]], Any],
        on_status_change: Optional[Callable[[bool], Any]] = None,
    ) -> None:
        self.relay_url = relay_url.rstrip("/")
        self.identity = identity
        self.local_http_port = local_http_port
        self.internal_relay_secret = internal_relay_secret
        self.on_peer_session_open = on_peer_session_open
        self.on_peer_session_frame = on_peer_session_frame
        self.on_peer_session_close = on_peer_session_close
        self.on_pair_code_request = on_pair_code_request
        self.on_status_change = on_status_change

        self.connected = False
        self._running = False
        self._task: Optional[asyncio.Task[None]] = None
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._send_lock = asyncio.Lock()
        self._browser_ws_tasks: dict[str, tuple[aiohttp.ClientWebSocketResponse, asyncio.Task[None]]] = {}
        self._incoming_http_streams: dict[str, asyncio.Queue[Optional[bytes]]] = {}

    def ws_endpoint(self) -> str:
        url = self.relay_url
        if url.startswith("https://"):
            url = "wss://" + url[len("https://") :]
        elif url.startswith("http://"):
            url = "ws://" + url[len("http://") :]
        if not url.endswith("/ws/relay"):
            url = f"{url}/ws/relay"
        return url

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._running = False
        for _, (bws, task) in list(self._browser_ws_tasks.items()):
            task.cancel()
            await bws.close()
        self._browser_ws_tasks.clear()
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _send_json(self, obj: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None or ws.closed:
            raise ConnectionError("Relay tunnel disconnected")
        async with self._send_lock:
            await ws.send_str(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))

    async def _run_loop(self) -> None:
        backoff = 1.0
        while self._running:
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(
                        self.ws_endpoint(),
                        heartbeat=20.0,
                        max_msg_size=64 * 1024 * 1024,
                    ) as ws:
                        self._ws = ws
                        chal = await asyncio.wait_for(ws.receive(), timeout=15.0)
                        if chal.type != aiohttp.WSMsgType.TEXT:
                            raise ConnectionError("Relay server did not send auth challenge")
                        chal_data = json.loads(chal.data)
                        if chal_data.get("type") != "relay_challenge" or not chal_data.get("nonce"):
                            raise ConnectionError("Invalid relay auth challenge")
                        nonce = str(chal_data["nonce"])
                        ts = int(time.time())
                        auth_msg = f"noborders-relay-register-v1:{self.identity.device_id}:{nonce}:{ts}".encode("utf-8")
                        sig_b64 = sign_p256(self.identity.private_key(), auth_msg)
                        await self._send_json(
                            {
                                "type": "mac_register",
                                "device_id": self.identity.device_id,
                                "device_name": self.identity.device_name,
                                "ecdh_public_b64": self.identity.ecdh_public_b64,
                                "ts": ts,
                                "sig_b64": sig_b64,
                            }
                        )
                        self.connected = True
                        backoff = 1.0
                        if self.on_status_change:
                            await self.on_status_change(True)

                        async for msg in ws:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                await self._handle_message(session, json.loads(msg.data))
                            elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                                break
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            finally:
                was_connected = self.connected
                self.connected = False
                self._ws = None
                for sid, (bws, task) in list(self._browser_ws_tasks.items()):
                    task.cancel()
                    try:
                        await bws.close()
                    except Exception:
                        pass
                self._browser_ws_tasks.clear()
                for q in list(self._incoming_http_streams.values()):
                    q.put_nowait(None)
                self._incoming_http_streams.clear()
                if was_connected and self.on_status_change:
                    try:
                        await self.on_status_change(False)
                    except Exception:
                        pass

            if self._running:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.8, 15.0)

    async def _handle_message(self, session: aiohttp.ClientSession, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")

        if mtype == "peer_open":
            sid = msg["session_id"]
            transport = RelayTunnelTransport(self._send_json, sid)
            await self.on_peer_session_open(sid, transport)

        elif mtype == "peer_frame":
            await self.on_peer_session_frame(msg["session_id"], msg["payload"])

        elif mtype == "peer_close":
            await self.on_peer_session_close(msg["session_id"])

        elif mtype == "http_req":
            asyncio.create_task(self._proxy_http_request(session, msg))

        elif mtype == "http_req_start":
            req_id = msg["req_id"]
            q: asyncio.Queue[Optional[bytes]] = asyncio.Queue()
            self._incoming_http_streams[req_id] = q
            asyncio.create_task(self._proxy_http_request(session, msg, stream_queue=q))

        elif mtype == "http_req_chunk":
            q = self._incoming_http_streams.get(msg.get("req_id", ""))
            if q is not None:
                raw = base64.b64decode((msg.get("chunk_b64") or "").encode("ascii"))
                if raw:
                    await q.put(raw)

        elif mtype == "http_req_end":
            q = self._incoming_http_streams.pop(msg.get("req_id", ""), None)
            if q is not None:
                await q.put(None)

        elif mtype == "browser_ws_open":
            asyncio.create_task(self._open_browser_ws(session, msg))

        elif mtype == "browser_ws_frame":
            sid = msg["session_id"]
            pair = self._browser_ws_tasks.get(sid)
            if pair is not None:
                bws, _ = pair
                if not bws.closed:
                    await bws.send_str(msg["payload"])

        elif mtype == "browser_ws_close":
            sid = msg["session_id"]
            pair = self._browser_ws_tasks.pop(sid, None)
            if pair is not None:
                bws, task = pair
                task.cancel()
                await bws.close()

        elif mtype == "pair_lookup":
            req_id = msg["req_id"]
            res = await self.on_pair_code_request(msg)
            await self._send_json({"type": "pair_lookup_res", "req_id": req_id, "result": res})

    async def _proxy_http_request(
        self,
        session: aiohttp.ClientSession,
        msg: dict[str, Any],
        stream_queue: Optional[asyncio.Queue[Optional[bytes]]] = None,
    ) -> None:
        req_id = msg["req_id"]
        method = msg.get("method", "GET")
        path = msg.get("path", "/")
        headers = dict(msg.get("headers") or {})
        for h in list(headers.keys()):
            if h.lower() in {"host", "connection", "transfer-encoding", "content-length", "x-noborders-via-relay"}:
                del headers[h]
        headers["X-NoBorders-Via-Relay"] = self.internal_relay_secret

        if stream_queue is not None:
            async def _iter_req_body():
                while True:
                    chunk = await stream_queue.get()
                    if chunk is None:
                        break
                    yield chunk

            body: Any = _iter_req_body()
        else:
            body_b64 = msg.get("body_b64")
            body = base64.b64decode(body_b64.encode("ascii")) if body_b64 else None
        target_url = f"http://127.0.0.1:{self.local_http_port}{path}"

        try:
            async with session.request(
                method,
                target_url,
                headers=headers,
                data=body,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=300),
            ) as resp:
                resp_headers = {
                    k: v
                    for k, v in resp.headers.items()
                    if k.lower() not in {"transfer-encoding", "content-encoding", "connection"}
                }
                await self._send_json(
                    {
                        "type": "http_res_start",
                        "req_id": req_id,
                        "status": resp.status,
                        "headers": resp_headers,
                    }
                )
                async for chunk in resp.content.iter_chunked(524288):
                    await self._send_json(
                        {
                            "type": "http_res_chunk",
                            "req_id": req_id,
                            "chunk_b64": base64.b64encode(chunk).decode("ascii"),
                        }
                    )
                await self._send_json({"type": "http_res_end", "req_id": req_id})
        except Exception as exc:
            await self._send_json(
                {
                    "type": "http_res_start",
                    "req_id": req_id,
                    "status": 502,
                    "headers": {"Content-Type": "application/json"},
                }
            )
            await self._send_json(
                {
                    "type": "http_res_chunk",
                    "req_id": req_id,
                    "chunk_b64": base64.b64encode(
                        json.dumps({"error": str(exc)}).encode("utf-8")
                    ).decode("ascii"),
                }
            )
            await self._send_json({"type": "http_res_end", "req_id": req_id})

    async def _open_browser_ws(self, session: aiohttp.ClientSession, msg: dict[str, Any]) -> None:
        sid = msg["session_id"]
        path = msg.get("path", "/ws/client")
        headers = {"X-NoBorders-Via-Relay": self.internal_relay_secret}
        token = msg.get("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        target_url = f"ws://127.0.0.1:{self.local_http_port}{path}"

        try:
            bws = await session.ws_connect(target_url, headers=headers, max_msg_size=8 * 1024 * 1024)

            async def _pump() -> None:
                try:
                    async for bmsg in bws:
                        if bmsg.type == aiohttp.WSMsgType.TEXT:
                            await self._send_json(
                                {
                                    "type": "browser_ws_frame",
                                    "session_id": sid,
                                    "payload": bmsg.data,
                                }
                            )
                        elif bmsg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                            break
                finally:
                    self._browser_ws_tasks.pop(sid, None)
                    try:
                        await self._send_json({"type": "browser_ws_close", "session_id": sid})
                    except Exception:
                        pass

            task = asyncio.create_task(_pump())
            self._browser_ws_tasks[sid] = (bws, task)
        except Exception:
            await self._send_json({"type": "browser_ws_close", "session_id": sid})

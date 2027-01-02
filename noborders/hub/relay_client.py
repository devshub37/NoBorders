"""Outbound WebSocket tunnel connecting Mac Hub to a remote NoBorders Relay server."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import posixpath
import time
import urllib.parse
from typing import Any, Callable, Optional

import aiohttp

from ..core.crypto import sign_p256
from ..core.identity import DeviceIdentity
from ..core.relay_framing import (
    FRAME_HTTP_REQ_CHUNK,
    FRAME_HTTP_RES_CHUNK,
    decode_http_chunk_frame,
    encode_http_chunk_frame,
)

logger = logging.getLogger(__name__)

MAX_INCOMING_HTTP_STREAMS = 128
MAX_INCOMING_HTTP_STREAM_QUEUE = 64
_STRIPPED_PROXY_HEADERS = {
    "host",
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "x-noborders-via-relay",
    "x-real-ip",
    "forwarded",
}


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
        except Exception as exc:
            logger.debug("RelayTunnelTransport close send failed for session=%s: %s", self.session_id, exc)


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
        auth_token: Optional[str] = None,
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
        self.auth_token = (auth_token or "").strip() or None

        self.connected = False
        self._running = False
        self._task: Optional[asyncio.Task[None]] = None
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._send_lock = asyncio.Lock()
        self._browser_ws_tasks: dict[str, tuple[aiohttp.ClientWebSocketResponse, asyncio.Task[None]]] = {}
        self._browser_ws_pending: dict[str, list[str]] = {}
        self._incoming_http_streams: dict[str, asyncio.Queue[Optional[bytes]]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def _spawn_bg_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task[Any]) -> None:
            self._bg_tasks.discard(t)
            if not t.cancelled():
                try:
                    exc = t.exception()
                    if exc is not None:
                        logger.debug("Relay background task error: %s", exc)
                except Exception:
                    pass

        task.add_done_callback(_done)
        return task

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
        self._browser_ws_pending.clear()
        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*list(self._bg_tasks), return_exceptions=True)
        self._bg_tasks.clear()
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

    async def _send_bytes(self, data: bytes) -> None:
        ws = self._ws
        if ws is None or ws.closed:
            raise ConnectionError("Relay tunnel disconnected")
        async with self._send_lock:
            await ws.send_bytes(data)

    async def _run_loop(self) -> None:
        backoff = 1.0
        while self._running:
            try:
                connect_headers: dict[str, str] = {}
                if self.auth_token:
                    connect_headers["Authorization"] = f"Bearer {self.auth_token}"
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(
                        self.ws_endpoint(),
                        headers=connect_headers or None,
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
                        register_payload: dict[str, Any] = {
                            "type": "mac_register",
                            "device_id": self.identity.device_id,
                            "device_name": self.identity.device_name,
                            "ecdh_public_b64": self.identity.ecdh_public_b64,
                            "ts": ts,
                            "sig_b64": sig_b64,
                        }
                        if self.auth_token:
                            register_payload["auth_token"] = self.auth_token
                        await self._send_json(register_payload)
                        self.connected = True
                        backoff = 1.0
                        logger.info("Connected to relay server at %s", self.ws_endpoint())
                        if self.on_status_change:
                            await self.on_status_change(True)

                        async for msg in ws:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    parsed = json.loads(msg.data)
                                except (json.JSONDecodeError, TypeError, ValueError) as exc:
                                    logger.warning("Ignoring malformed JSON text frame from relay: %s", exc)
                                    continue
                                if not isinstance(parsed, dict):
                                    logger.warning("Ignoring non-object JSON frame from relay")
                                    continue
                                try:
                                    await self._handle_message(session, parsed)
                                except asyncio.CancelledError:
                                    raise
                                except Exception as exc:
                                    logger.warning(
                                        "Error handling relay message type=%s: %s",
                                        parsed.get("type"),
                                        exc,
                                    )
                                    continue
                            elif msg.type == aiohttp.WSMsgType.BINARY:
                                try:
                                    kind, req_id, payload = decode_http_chunk_frame(msg.data)
                                except ValueError as exc:
                                    logger.warning("Ignoring malformed binary frame from relay: %s", exc)
                                    continue
                                if kind == FRAME_HTTP_REQ_CHUNK:
                                    q = self._incoming_http_streams.get(req_id)
                                    if q is not None and payload:
                                        try:
                                            q.put_nowait(payload)
                                        except asyncio.QueueFull:
                                            logger.warning(
                                                "Incoming HTTP stream req_id=%s queue full; dropping stream",
                                                req_id,
                                            )
                                            self._incoming_http_streams.pop(req_id, None)
                                            while not q.empty():
                                                try:
                                                    q.get_nowait()
                                                except asyncio.QueueEmpty:
                                                    break
                                            try:
                                                q.put_nowait(None)
                                            except asyncio.QueueFull:
                                                pass
                                else:
                                    logger.debug("Ignoring unknown binary frame kind=%s from relay", kind)
                            elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Relay tunnel connection error: %s", exc)
            finally:
                was_connected = self.connected
                self.connected = False
                self._ws = None
                for sid, (bws, task) in list(self._browser_ws_tasks.items()):
                    task.cancel()
                    try:
                        await bws.close()
                    except Exception as exc:
                        logger.debug("Error closing browser WS session=%s during relay teardown: %s", sid, exc)
                self._browser_ws_tasks.clear()
                self._browser_ws_pending.clear()
                for q in list(self._incoming_http_streams.values()):
                    q.put_nowait(None)
                self._incoming_http_streams.clear()
                if was_connected and self.on_status_change:
                    try:
                        await self.on_status_change(False)
                    except Exception as exc:
                        logger.warning("Relay status_change(False) callback failed: %s", exc)

            if self._running:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.8, 15.0)

    async def _handle_message(self, session: aiohttp.ClientSession, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")

        if mtype == "peer_open":
            sid = msg.get("session_id")
            if not isinstance(sid, str) or not sid:
                return
            transport = RelayTunnelTransport(self._send_json, sid)
            await self.on_peer_session_open(sid, transport)

        elif mtype == "peer_frame":
            sid = msg.get("session_id")
            payload = msg.get("payload")
            if not isinstance(sid, str) or not sid or not isinstance(payload, str):
                return
            try:
                await self.on_peer_session_frame(sid, payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Peer session=%s frame error over relay: %s", sid, exc)
                try:
                    await self.on_peer_session_close(sid)
                except Exception:
                    pass
                try:
                    await self._send_json({"type": "peer_close", "session_id": sid})
                except Exception:
                    pass

        elif mtype == "peer_close":
            sid = msg.get("session_id")
            if isinstance(sid, str) and sid:
                await self.on_peer_session_close(sid)

        elif mtype == "http_req":
            if not isinstance(msg.get("req_id"), str) or not msg.get("req_id"):
                return
            self._spawn_bg_task(self._proxy_http_request(session, msg))

        elif mtype == "http_req_start":
            req_id = msg.get("req_id")
            if not isinstance(req_id, str) or not req_id:
                return
            if len(self._incoming_http_streams) >= MAX_INCOMING_HTTP_STREAMS:
                await self._send_http_error_response(req_id, 503, "Too many concurrent incoming requests")
                return
            q: asyncio.Queue[Optional[bytes]] = asyncio.Queue(maxsize=MAX_INCOMING_HTTP_STREAM_QUEUE)
            self._incoming_http_streams[req_id] = q
            self._spawn_bg_task(self._proxy_http_request(session, msg, stream_queue=q))

        elif mtype == "http_req_chunk":
            req_id = msg.get("req_id")
            q = self._incoming_http_streams.get(req_id) if isinstance(req_id, str) else None
            if q is not None:
                try:
                    raw = base64.b64decode((msg.get("chunk_b64") or "").encode("ascii"), validate=True)
                except (binascii.Error, ValueError):
                    raw = b""
                if raw:
                    try:
                        q.put_nowait(raw)
                    except asyncio.QueueFull:
                        self._incoming_http_streams.pop(req_id, None)
                        try:
                            q.put_nowait(None)
                        except asyncio.QueueFull:
                            pass

        elif mtype == "http_req_end":
            req_id = msg.get("req_id")
            q = self._incoming_http_streams.pop(req_id, None) if isinstance(req_id, str) else None
            if q is not None:
                try:
                    q.put_nowait(None)
                except asyncio.QueueFull:
                    try:
                        q.get_nowait()
                        q.put_nowait(None)
                    except Exception:
                        pass

        elif mtype == "browser_ws_open":
            sid = msg.get("session_id")
            if not isinstance(sid, str) or not sid:
                return
            self._browser_ws_pending[sid] = []
            self._spawn_bg_task(self._open_browser_ws(session, msg))

        elif mtype == "browser_ws_frame":
            sid = msg.get("session_id")
            payload = msg.get("payload")
            if not isinstance(sid, str) or not isinstance(payload, str):
                return
            pair = self._browser_ws_tasks.get(sid)
            if pair is not None:
                bws, _ = pair
                if not bws.closed:
                    await bws.send_str(payload)
            elif sid in self._browser_ws_pending:
                pending = self._browser_ws_pending[sid]
                if len(pending) < 256:
                    pending.append(payload)

        elif mtype == "browser_ws_close":
            sid = msg.get("session_id")
            if not isinstance(sid, str):
                return
            self._browser_ws_pending.pop(sid, None)
            pair = self._browser_ws_tasks.pop(sid, None)
            if pair is not None:
                bws, task = pair
                task.cancel()
                await bws.close()

        elif mtype == "pair_lookup":
            req_id = msg.get("req_id")
            if not isinstance(req_id, str) or not req_id:
                return
            res = await self.on_pair_code_request(msg)
            await self._send_json({"type": "pair_lookup_res", "req_id": req_id, "result": res})

    async def _send_http_error_response(self, req_id: str, status: int, message: str) -> None:
        try:
            await self._send_json(
                {
                    "type": "http_res_start",
                    "req_id": req_id,
                    "status": status,
                    "headers": {"Content-Type": "application/json"},
                }
            )
            err_payload = json.dumps({"error": message}).encode("utf-8")
            await self._send_bytes(encode_http_chunk_frame(FRAME_HTTP_RES_CHUNK, req_id, err_payload))
            await self._send_json({"type": "http_res_end", "req_id": req_id})
        except Exception as send_exc:
            logger.debug("Failed to send %s relay response for req_id=%s: %s", status, req_id, send_exc)

    @staticmethod
    def _is_safe_proxy_path(path: Any) -> bool:
        if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
            return False
        if any(ch in path for ch in ("\r", "\n", "\x00")):
            return False
        try:
            parsed = urllib.parse.urlsplit(path)
        except ValueError:
            return False
        return not parsed.scheme and not parsed.netloc

    async def _proxy_http_request(
        self,
        session: aiohttp.ClientSession,
        msg: dict[str, Any],
        stream_queue: Optional[asyncio.Queue[Optional[bytes]]] = None,
    ) -> None:
        req_id = msg["req_id"]
        method = str(msg.get("method", "GET") or "GET").upper()
        path = msg.get("path", "/")
        if not self._is_safe_proxy_path(path):
            self._incoming_http_streams.pop(req_id, None)
            await self._send_http_error_response(req_id, 400, "Invalid request path")
            return
        raw_headers = msg.get("headers") if isinstance(msg.get("headers"), dict) else {}
        headers: dict[str, str] = {}
        for k, v in raw_headers.items():
            kl = str(k).lower()
            if kl in _STRIPPED_PROXY_HEADERS or kl.startswith("x-forwarded-"):
                continue
            headers[str(k)] = str(v)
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
            try:
                body = base64.b64decode(body_b64.encode("ascii"), validate=True) if body_b64 else None
            except (binascii.Error, ValueError):
                await self._send_http_error_response(req_id, 400, "Invalid base64 request body")
                return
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
                    await self._send_bytes(encode_http_chunk_frame(FRAME_HTTP_RES_CHUNK, req_id, chunk))
                await self._send_json({"type": "http_res_end", "req_id": req_id})
        except Exception as exc:
            logger.warning("Proxied relay HTTP request req_id=%s failed: %s", req_id, exc)
            await self._send_http_error_response(req_id, 502, str(exc))
        finally:
            self._incoming_http_streams.pop(req_id, None)

    @staticmethod
    def _validate_browser_ws_path(raw_path: Any) -> Optional[str]:
        if not isinstance(raw_path, str) or not raw_path.startswith("/") or raw_path.startswith("//"):
            return None
        if any(ch in raw_path for ch in ("\r", "\n", "\x00")):
            return None
        try:
            parsed = urllib.parse.urlsplit(raw_path)
        except ValueError:
            return None
        if parsed.scheme or parsed.netloc:
            return None
        clean = posixpath.normpath(parsed.path)
        if clean != parsed.path or clean not in {"/ws/client", "/ws/peer"}:
            return None
        return f"{clean}?{parsed.query}" if parsed.query else clean

    async def _open_browser_ws(self, session: aiohttp.ClientSession, msg: dict[str, Any]) -> None:
        sid = msg["session_id"]
        path = self._validate_browser_ws_path(msg.get("path", "/ws/client"))
        if path is None:
            logger.warning("Rejected invalid browser_ws_open path=%r for session=%s", msg.get("path"), sid)
            self._browser_ws_pending.pop(sid, None)
            try:
                await self._send_json({"type": "browser_ws_close", "session_id": sid})
            except Exception:
                pass
            return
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
                    except Exception as exc:
                        logger.debug("Failed to send browser_ws_close for session=%s: %s", sid, exc)

            # Flush any frames (such as peer_auth) that arrived while ws_connect() was opening,
            # preserving FIFO order and honoring early browser_ws_close.
            while True:
                pending = self._browser_ws_pending.get(sid)
                if pending is None:
                    await bws.close()
                    return
                if not pending:
                    self._browser_ws_pending.pop(sid, None)
                    task = asyncio.create_task(_pump())
                    self._browser_ws_tasks[sid] = (bws, task)
                    break
                batch = list(pending)
                pending.clear()
                for payload in batch:
                    if bws.closed:
                        self._browser_ws_pending.pop(sid, None)
                        return
                    await bws.send_str(payload)
        except Exception as exc:
            self._browser_ws_pending.pop(sid, None)
            logger.debug("Failed to open local browser WS session=%s: %s", sid, exc)
            try:
                await self._send_json({"type": "browser_ws_close", "session_id": sid})
            except Exception as send_exc:
                logger.debug("Failed to notify relay of browser_ws_close session=%s: %s", sid, send_exc)

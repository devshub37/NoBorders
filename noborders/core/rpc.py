"""Bidirectional multiplexed WebSocket RPC with optional AES-256-GCM E2EE."""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from typing import Any, Awaitable, Callable, Optional

from .crypto import decrypt_envelope, encrypt_envelope
from .storage import LocalStorageProvider, StorageError

RequestHandler = Callable[[dict[str, Any]], Awaitable[Any]]
NotifyHandler = Callable[[dict[str, Any]], Awaitable[None]]


class RpcError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class RpcPeer:
    """Multiplexes bidirectional RPC requests and notifications over one transport."""

    def __init__(
        self,
        send_raw: Callable[[str], Awaitable[None]],
        *,
        e2ee_key: Optional[bytes] = None,
        peer_id: str = "",
    ) -> None:
        self._send_raw = send_raw
        self.e2ee_key = e2ee_key
        self.peer_id = peer_id
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._request_handlers: dict[str, RequestHandler] = {}
        self._notify_handlers: dict[str, list[NotifyHandler]] = {}
        self._closed = False

    def on_request(self, method: str, handler: RequestHandler) -> None:
        self._request_handlers[method] = handler

    def on_notify(self, method: str, handler: NotifyHandler) -> None:
        self._notify_handlers.setdefault(method, []).append(handler)

    async def _send_msg(self, payload: dict[str, Any]) -> None:
        if self._closed:
            raise ConnectionError("RPC channel is closed")
        if self.e2ee_key is not None:
            wire = encrypt_envelope(self.e2ee_key, payload)
        else:
            wire = payload
        await self._send_raw(json.dumps(wire, separators=(",", ":"), ensure_ascii=False))

    def _decode_msg(self, raw_text: str) -> dict[str, Any]:
        msg = json.loads(raw_text)
        if isinstance(msg, dict) and msg.get("e2ee") == 1:
            if self.e2ee_key is None:
                raise ValueError("Received E2EE message without session key")
            return decrypt_envelope(self.e2ee_key, msg)
        if not isinstance(msg, dict):
            raise ValueError("Invalid RPC message")
        return msg

    async def call(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        timeout: float = 30.0,
    ) -> Any:
        req_id = uuid.uuid4().hex[:12]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._send_msg(
                {
                    "type": "req",
                    "id": req_id,
                    "method": method,
                    "params": params or {},
                }
            )
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)

    async def notify(self, method: str, params: Optional[dict[str, Any]] = None) -> None:
        await self._send_msg(
            {
                "type": "notify",
                "method": method,
                "params": params or {},
            }
        )

    async def handle_raw(self, raw_text: str) -> None:
        msg = self._decode_msg(raw_text)
        mtype = msg.get("type")

        if mtype == "res":
            req_id = msg.get("id")
            fut = self._pending.get(req_id)
            if fut and not fut.done():
                err = msg.get("error")
                if err:
                    fut.set_exception(
                        RpcError(
                            err.get("code", "rpc_error"),
                            err.get("message", "Unknown RPC error"),
                            int(err.get("status", 400)),
                        )
                    )
                else:
                    fut.set_result(msg.get("result"))
            return

        if mtype == "req":
            req_id = msg.get("id")
            method = msg.get("method", "")
            params = msg.get("params") or {}
            asyncio.create_task(self._dispatch_request(req_id, method, params))
            return

        if mtype == "notify":
            method = msg.get("method", "")
            params = msg.get("params") or {}
            for handler in self._notify_handlers.get(method, []):
                asyncio.create_task(handler(params))

    async def _dispatch_request(
        self,
        req_id: str,
        method: str,
        params: dict[str, Any],
    ) -> None:
        handler = self._request_handlers.get(method)
        if handler is None:
            await self._send_msg(
                {
                    "type": "res",
                    "id": req_id,
                    "error": {
                        "code": "method_not_found",
                        "message": f"Unknown RPC method: {method}",
                        "status": 404,
                    },
                }
            )
            return
        try:
            result = await handler(params)
            await self._send_msg({"type": "res", "id": req_id, "result": result})
        except StorageError as exc:
            await self._send_msg(
                {
                    "type": "res",
                    "id": req_id,
                    "error": {
                        "code": exc.code,
                        "message": str(exc),
                        "status": exc.status,
                    },
                }
            )
        except RpcError as exc:
            await self._send_msg(
                {
                    "type": "res",
                    "id": req_id,
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                        "status": exc.status,
                    },
                }
            )
        except Exception as exc:
            await self._send_msg(
                {
                    "type": "res",
                    "id": req_id,
                    "error": {
                        "code": "internal_error",
                        "message": str(exc),
                        "status": 500,
                    },
                }
            )

    def close(self) -> None:
        self._closed = True
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("RPC peer disconnected"))
        self._pending.clear()


def register_storage_handlers(rpc: RpcPeer, storage: LocalStorageProvider) -> None:
    """Bind standard NoBorders `fs.*` RPC handlers onto an RpcPeer."""

    async def fs_roots(params: dict[str, Any]) -> Any:
        return {"roots": storage.list_roots_entries()}

    async def fs_list(params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(
            storage.list_dir,
            params.get("path", ""),
            bool(params.get("include_hidden", False)),
        )

    async def fs_stat(params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(storage.stat, params.get("path", ""))

    async def fs_read_chunk(params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(
            storage.read_chunk,
            params["path"],
            int(params.get("offset", 0)),
            int(params.get("length", 262144)),
        )

    async def fs_write_chunk(params: dict[str, Any]) -> Any:
        data = base64.b64decode(params["data_b64"].encode("ascii"))
        return await asyncio.to_thread(
            storage.write_chunk,
            params["path"],
            data,
            int(params.get("offset", 0)),
            bool(params.get("truncate", False)),
            bool(params.get("create_parents", True)),
        )

    async def fs_write_text(params: dict[str, Any]) -> Any:
        text = params["text"]
        return await asyncio.to_thread(
            storage.write_bytes_atomic,
            params["path"],
            text.encode("utf-8"),
        )

    async def fs_read_text(params: dict[str, Any]) -> Any:
        raw = await asyncio.to_thread(storage.read_bytes, params["path"], 5 * 1024 * 1024)
        return {"path": params["path"], "text": raw.decode("utf-8", errors="replace")}

    async def fs_mkdir(params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(
            storage.mkdir,
            params["path"],
            bool(params.get("exist_ok", False)),
        )

    async def fs_rename(params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(
            storage.rename,
            params["path"],
            params["new_name"],
            bool(params.get("overwrite", False)),
        )

    async def fs_move(params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(
            storage.move,
            params["src"],
            params["dst"],
            bool(params.get("overwrite", False)),
        )

    async def fs_copy(params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(
            storage.copy,
            params["src"],
            params["dst"],
            bool(params.get("overwrite", False)),
        )

    async def fs_delete(params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(
            storage.delete,
            params["path"],
            bool(params.get("to_trash", True)),
        )

    async def fs_search(params: dict[str, Any]) -> Any:
        return {
            "entries": await asyncio.to_thread(
                storage.search,
                params.get("query", ""),
                params.get("root", ""),
                int(params.get("limit", 100)),
            )
        }

    async def fs_thumbnail(params: dict[str, Any]) -> Any:
        raw = await asyncio.to_thread(
            storage.thumbnail,
            params["path"],
            int(params.get("max_size", 320)),
        )
        return {"data_b64": base64.b64encode(raw).decode("ascii"), "mime": "image/jpeg"}

    rpc.on_request("fs.roots", fs_roots)
    rpc.on_request("fs.list", fs_list)
    rpc.on_request("fs.stat", fs_stat)
    rpc.on_request("fs.read_chunk", fs_read_chunk)
    rpc.on_request("fs.write_chunk", fs_write_chunk)
    rpc.on_request("fs.write_text", fs_write_text)
    rpc.on_request("fs.read_text", fs_read_text)
    rpc.on_request("fs.mkdir", fs_mkdir)
    rpc.on_request("fs.rename", fs_rename)
    rpc.on_request("fs.move", fs_move)
    rpc.on_request("fs.copy", fs_copy)
    rpc.on_request("fs.delete", fs_delete)
    rpc.on_request("fs.search", fs_search)
    rpc.on_request("fs.thumbnail", fs_thumbnail)


DEFAULT_CHUNK_SIZE = 1048576
PIPELINE_CONCURRENCY = 4


async def stream_remote_file_range(
    rpc: RpcPeer,
    vpath: str,
    start: int = 0,
    end: Optional[int] = None,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    concurrency: int = PIPELINE_CONCURRENCY,
):
    """Yield ordered bytes from a remote RpcPeer using pipelined concurrent chunk reads."""
    if end is not None and end < start:
        return

    offset = start
    if end is None:
        first = await rpc.call("fs.read_chunk", {"path": vpath, "offset": offset, "length": chunk_size})
        chunk0 = base64.b64decode(first["data_b64"].encode("ascii"))
        if chunk0:
            yield chunk0
        if first.get("eof") or not chunk0:
            return
        total = int(first.get("total_size") or 0)
        offset += len(chunk0)
        if total <= offset:
            return
        end = total - 1

    remaining = end - offset + 1
    if remaining <= 0:
        return

    offsets: list[tuple[int, int]] = []
    cur = offset
    while remaining > 0:
        req_len = min(chunk_size, remaining)
        offsets.append((cur, req_len))
        cur += req_len
        remaining -= req_len

    batch_size = max(1, concurrency)
    for i in range(0, len(offsets), batch_size):
        batch = offsets[i : i + batch_size]
        results = await asyncio.gather(
            *(
                rpc.call("fs.read_chunk", {"path": vpath, "offset": off, "length": ln})
                for off, ln in batch
            )
        )
        for res in results:
            chunk = base64.b64decode(res["data_b64"].encode("ascii"))
            if chunk:
                yield chunk
            if res.get("eof") or not chunk:
                return


async def read_remote_file_bytes(
    rpc: RpcPeer,
    vpath: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    concurrency: int = PIPELINE_CONCURRENCY,
) -> bytes:
    """Read a complete file from a remote RpcPeer using pipelined concurrent chunks."""
    out = bytearray()
    async for chunk in stream_remote_file_range(
        rpc, vpath, 0, None, chunk_size=chunk_size, concurrency=concurrency
    ):
        out.extend(chunk)
    return bytes(out)


async def write_remote_file_bytes(
    rpc: RpcPeer,
    vpath: str,
    data: bytes,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    concurrency: int = PIPELINE_CONCURRENCY,
) -> dict[str, Any]:
    """Upload bytes to a remote RpcPeer using 1MB chunks and concurrent pipelined writes."""
    if not data:
        return await rpc.call(
            "fs.write_chunk",
            {
                "path": vpath,
                "offset": 0,
                "truncate": True,
                "eof": True,
                "total_size": 0,
                "data_b64": "",
            },
        )
    total_size = len(data)
    slices: list[tuple[int, bytes, bool]] = []
    offset = 0
    while offset < total_size:
        part = data[offset : offset + chunk_size]
        is_eof = (offset + len(part)) >= total_size
        slices.append((offset, part, is_eof))
        offset += len(part)

    # First chunk truncates/creates the destination file cleanly before parallel writes.
    first_off, first_part, first_eof = slices[0]
    last_stat = await rpc.call(
        "fs.write_chunk",
        {
            "path": vpath,
            "offset": first_off,
            "truncate": True,
            "eof": first_eof,
            "total_size": total_size,
            "data_b64": base64.b64encode(first_part).decode("ascii"),
        },
    )

    batch_size = max(1, concurrency)
    for i in range(1, len(slices), batch_size):
        batch = slices[i : i + batch_size]
        results = await asyncio.gather(
            *(
                rpc.call(
                    "fs.write_chunk",
                    {
                        "path": vpath,
                        "offset": off,
                        "truncate": False,
                        "eof": is_eof,
                        "total_size": total_size,
                        "data_b64": base64.b64encode(part).decode("ascii"),
                    },
                )
                for off, part, is_eof in batch
            )
        )
        if results:
            last_stat = results[-1]
    return last_stat

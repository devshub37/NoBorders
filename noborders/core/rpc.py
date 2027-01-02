"""Bidirectional multiplexed WebSocket RPC with optional AES-256-GCM E2EE."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid
from collections import deque
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from .crypto import decrypt_envelope, encrypt_envelope
from .storage import LocalStorageProvider, PermissionDeniedError, StorageError

logger = logging.getLogger(__name__)

MAX_CONCURRENT_RPC_REQUESTS = 64
MAX_QUEUED_RPC_TASKS = 256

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
        e2ee_version: int = 1,
        direction: str = "h2p",
        send_dir: Optional[str] = None,
        recv_dir: Optional[str] = None,
    ) -> None:
        if e2ee_version not in (1, 2):
            raise ValueError(f"Unsupported E2EE version: {e2ee_version}")
        if direction not in ("h2p", "p2h"):
            raise ValueError(f"Invalid RPC direction: {direction!r}")
        resolved_send_dir = send_dir if send_dir is not None else direction
        resolved_recv_dir = (
            recv_dir if recv_dir is not None else ("p2h" if resolved_send_dir == "h2p" else "h2p")
        )
        if resolved_send_dir not in ("h2p", "p2h") or resolved_recv_dir not in ("h2p", "p2h"):
            raise ValueError("Invalid RPC send_dir/recv_dir")
        self._send_raw = send_raw
        self.e2ee_key = e2ee_key
        self.peer_id = peer_id
        self.e2ee_version = e2ee_version
        self.direction = resolved_send_dir
        self.send_dir = resolved_send_dir
        self.recv_dir = resolved_recv_dir
        self._send_seq = 0
        self._recv_seq = 0
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._request_handlers: dict[str, RequestHandler] = {}
        self._notify_handlers: dict[str, list[NotifyHandler]] = {}
        self._send_lock = asyncio.Lock()
        self._dispatch_sem = asyncio.Semaphore(MAX_CONCURRENT_RPC_REQUESTS)
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    def set_e2ee_key(
        self,
        e2ee_key: Optional[bytes],
        *,
        e2ee_version: int = 1,
        direction: Optional[str] = None,
        send_dir: Optional[str] = None,
        recv_dir: Optional[str] = None,
    ) -> None:
        if e2ee_version not in (1, 2):
            raise ValueError(f"Unsupported E2EE version: {e2ee_version}")
        self.e2ee_key = e2ee_key
        self.e2ee_version = e2ee_version
        if direction is not None:
            if direction not in ("h2p", "p2h"):
                raise ValueError(f"Invalid RPC direction: {direction!r}")
            self.direction = direction
            self.send_dir = send_dir if send_dir is not None else direction
            self.recv_dir = (
                recv_dir if recv_dir is not None else ("p2h" if self.send_dir == "h2p" else "h2p")
            )
        else:
            if send_dir is not None:
                if send_dir not in ("h2p", "p2h"):
                    raise ValueError(f"Invalid send_dir: {send_dir!r}")
                self.send_dir = send_dir
                self.direction = send_dir
            if recv_dir is not None:
                if recv_dir not in ("h2p", "p2h"):
                    raise ValueError(f"Invalid recv_dir: {recv_dir!r}")
                self.recv_dir = recv_dir
        self._send_seq = 0
        self._recv_seq = 0

    def on_request(self, method: str, handler: RequestHandler) -> None:
        self._request_handlers[method] = handler

    def on_notify(self, method: str, handler: NotifyHandler) -> None:
        self._notify_handlers.setdefault(method, []).append(handler)

    async def _send_msg(self, payload: dict[str, Any]) -> None:
        if self._closed:
            raise ConnectionError("RPC channel is closed")
        async with self._send_lock:
            if self._closed:
                raise ConnectionError("RPC channel is closed")
            if self.e2ee_key is not None:
                if self.e2ee_version == 2:
                    self._send_seq += 1
                    seq = self._send_seq
                    aad = f"noborders-rpc-v2:{self.send_dir}:{seq}".encode("utf-8")
                    wire = encrypt_envelope(self.e2ee_key, payload, aad=aad, version=2, seq=seq)
                else:
                    wire = encrypt_envelope(self.e2ee_key, payload)
            else:
                wire = payload
            serialized = json.dumps(wire, separators=(",", ":"), ensure_ascii=False)
            await self._send_raw(serialized)

    def _decode_msg(self, raw_text: str) -> dict[str, Any]:
        msg = json.loads(raw_text)
        if not isinstance(msg, dict):
            raise ValueError("Invalid RPC message")
        if self.e2ee_key is not None:
            ver = msg.get("e2ee")
            if type(ver) is not int or ver != self.e2ee_version:
                raise ValueError(
                    f"Expected E2EE v{self.e2ee_version} envelope, got e2ee={ver!r}"
                )
            if self.e2ee_version == 2:
                seq = msg.get("seq")
                if type(seq) is not int:
                    raise ValueError("E2EE v2 envelope missing integer seq")
                if seq <= self._recv_seq:
                    raise ValueError(
                        f"E2EE v2 replay/out-of-order seq={seq} (last={self._recv_seq})"
                    )
                aad = f"noborders-rpc-v2:{self.recv_dir}:{seq}".encode("utf-8")
                plain = decrypt_envelope(self.e2ee_key, msg, aad=aad, expected_version=2)
                self._recv_seq = seq
                return plain
            return decrypt_envelope(self.e2ee_key, msg, expected_version=1)
        if msg.get("e2ee") in (1, 2):
            raise ValueError("Received E2EE message without session key")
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
            if len(self._active_tasks) >= MAX_QUEUED_RPC_TASKS:
                try:
                    await self._send_msg(
                        {
                            "type": "res",
                            "id": req_id,
                            "error": {
                                "code": "busy",
                                "message": "Too many concurrent RPC requests",
                                "status": 429,
                            },
                        }
                    )
                except (ConnectionError, OSError):
                    pass
                return
            task = asyncio.create_task(self._dispatch_request(req_id, method, params))
            self._active_tasks.add(task)
            task.add_done_callback(self._active_tasks.discard)
            task.add_done_callback(_swallow_task_exception)
            return

        if mtype == "notify":
            method = msg.get("method", "")
            params = msg.get("params") or {}
            for handler in self._notify_handlers.get(method, []):
                task = asyncio.create_task(handler(params))
                self._active_tasks.add(task)
                task.add_done_callback(self._active_tasks.discard)
                task.add_done_callback(_swallow_task_exception)

    async def _dispatch_request(
        self,
        req_id: str,
        method: str,
        params: dict[str, Any],
    ) -> None:
        handler = self._request_handlers.get(method)
        if handler is None:
            try:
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
            except (ConnectionError, OSError):
                pass
            return
        try:
            async with self._dispatch_sem:
                result = await handler(params)
            await self._send_msg({"type": "res", "id": req_id, "result": result})
        except StorageError as exc:
            try:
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
            except (ConnectionError, OSError):
                pass
        except RpcError as exc:
            try:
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
            except (ConnectionError, OSError):
                pass
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        except Exception:
            logger.exception("Unhandled RPC handler error for method=%s", method)
            try:
                await self._send_msg(
                    {
                        "type": "res",
                        "id": req_id,
                        "error": {
                            "code": "internal_error",
                            "message": "Internal storage error",
                            "status": 500,
                        },
                    }
                )
            except (ConnectionError, OSError):
                pass

    def close(self) -> None:
        self._closed = True
        for task in list(self._active_tasks):
            if not task.done():
                task.cancel()
        self._active_tasks.clear()
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("RPC peer disconnected"))
        self._pending.clear()


def register_storage_handlers(
    rpc: RpcPeer,
    storage: LocalStorageProvider,
    *,
    is_readonly: Optional[Callable[[], bool]] = None,
    allow_permanent_delete: Optional[Callable[[], bool]] = None,
) -> None:
    """Bind standard NoBorders `fs.*` RPC handlers onto an RpcPeer."""

    def _require_writable() -> None:
        if is_readonly is not None and is_readonly():
            raise PermissionDeniedError("View-only access is enabled for this device")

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
        _require_writable()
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
        _require_writable()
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
        _require_writable()
        return await asyncio.to_thread(
            storage.mkdir,
            params["path"],
            bool(params.get("exist_ok", False)),
        )

    async def fs_rename(params: dict[str, Any]) -> Any:
        _require_writable()
        return await asyncio.to_thread(
            storage.rename,
            params["path"],
            params["new_name"],
            bool(params.get("overwrite", False)),
        )

    async def fs_move(params: dict[str, Any]) -> Any:
        _require_writable()
        return await asyncio.to_thread(
            storage.move,
            params["src"],
            params["dst"],
            bool(params.get("overwrite", False)),
        )

    async def fs_copy(params: dict[str, Any]) -> Any:
        _require_writable()
        return await asyncio.to_thread(
            storage.copy,
            params["src"],
            params["dst"],
            bool(params.get("overwrite", False)),
        )

    async def fs_delete(params: dict[str, Any]) -> Any:
        _require_writable()
        to_trash = bool(params.get("to_trash", True))
        if allow_permanent_delete is not None and not allow_permanent_delete():
            to_trash = True
        return await asyncio.to_thread(
            storage.delete,
            params["path"],
            to_trash,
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


DEFAULT_CHUNK_SIZE = 524288
PIPELINE_CONCURRENCY = 2
CHUNK_RPC_TIMEOUT = 60.0


def _swallow_task_exception(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except Exception:
        pass


async def _cancel_and_drain(tasks: list[asyncio.Task[Any]]) -> None:
    if not tasks:
        return
    for task in tasks:
        task.add_done_callback(_swallow_task_exception)
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def stream_remote_file_range(
    rpc: RpcPeer,
    vpath: str,
    start: int = 0,
    end: Optional[int] = None,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    concurrency: int = PIPELINE_CONCURRENCY,
):
    """Yield ordered bytes from a remote RpcPeer via continuous sliding-window pipelining."""
    if end is not None and end < start:
        return

    offset = start
    if end is None:
        first = await rpc.call(
            "fs.read_chunk",
            {"path": vpath, "offset": offset, "length": chunk_size},
            timeout=CHUNK_RPC_TIMEOUT,
        )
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

    offsets: deque[tuple[int, int]] = deque()
    cur = offset
    while remaining > 0:
        req_len = min(chunk_size, remaining)
        offsets.append((cur, req_len))
        cur += req_len
        remaining -= req_len

    window = max(1, concurrency)
    in_flight: deque[tuple[int, int, asyncio.Task[dict[str, Any]]]] = deque()
    try:
        while offsets and len(in_flight) < window:
            off, ln = offsets.popleft()
            task = asyncio.create_task(
                rpc.call(
                    "fs.read_chunk",
                    {"path": vpath, "offset": off, "length": ln},
                    timeout=CHUNK_RPC_TIMEOUT,
                )
            )
            task.add_done_callback(_swallow_task_exception)
            in_flight.append((off, ln, task))
        while in_flight:
            off, ln, head_task = in_flight.popleft()
            res = await head_task
            while offsets and len(in_flight) < window:
                noff, nln = offsets.popleft()
                task = asyncio.create_task(
                    rpc.call(
                        "fs.read_chunk",
                        {"path": vpath, "offset": noff, "length": nln},
                        timeout=CHUNK_RPC_TIMEOUT,
                    )
                )
                task.add_done_callback(_swallow_task_exception)
                in_flight.append((noff, nln, task))
            chunk = base64.b64decode(res["data_b64"].encode("ascii"))
            if chunk:
                yield chunk
            got = len(chunk)
            eof = bool(res.get("eof"))
            while got < ln and not eof and got > 0:
                tail_res = await rpc.call(
                    "fs.read_chunk",
                    {"path": vpath, "offset": off + got, "length": ln - got},
                    timeout=CHUNK_RPC_TIMEOUT,
                )
                tail_chunk = base64.b64decode(tail_res["data_b64"].encode("ascii"))
                if not tail_chunk:
                    eof = True
                    break
                yield tail_chunk
                got += len(tail_chunk)
                eof = bool(tail_res.get("eof"))
            if eof or not chunk:
                break
    finally:
        await _cancel_and_drain([t for _, _, t in in_flight])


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
    """Upload bytes to a remote RpcPeer using 512 KiB chunks and sliding-window pipelining."""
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
    slices: deque[tuple[int, bytes, bool]] = deque()
    offset = 0
    while offset < total_size:
        part = data[offset : offset + chunk_size]
        is_eof = (offset + len(part)) >= total_size
        slices.append((offset, part, is_eof))
        offset += len(part)

    # First chunk truncates/creates the destination file cleanly before parallel writes.
    first_off, first_part, first_eof = slices.popleft()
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
        timeout=CHUNK_RPC_TIMEOUT,
    )

    window = max(1, concurrency)
    in_flight: deque[asyncio.Task[dict[str, Any]]] = deque()
    try:
        while slices and len(in_flight) < window:
            off, part, is_eof = slices.popleft()
            task = asyncio.create_task(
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
                    timeout=CHUNK_RPC_TIMEOUT,
                )
            )
            task.add_done_callback(_swallow_task_exception)
            in_flight.append(task)
        while in_flight:
            last_stat = await in_flight.popleft()
            while slices and len(in_flight) < window:
                off, part, is_eof = slices.popleft()
                task = asyncio.create_task(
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
                        timeout=CHUNK_RPC_TIMEOUT,
                    )
                )
                task.add_done_callback(_swallow_task_exception)
                in_flight.append(task)
    finally:
        await _cancel_and_drain(list(in_flight))
    return last_stat


async def _iter_fixed_blocks(
    chunk_iter: AsyncIterator[bytes],
    block_size: int,
) -> AsyncIterator[bytes]:
    buf = bytearray()
    async for piece in chunk_iter:
        if not piece:
            continue
        buf.extend(piece)
        while len(buf) >= block_size:
            out = bytes(buf[:block_size])
            del buf[:block_size]
            yield out
    if buf:
        yield bytes(buf)


async def write_remote_file_stream(
    rpc: RpcPeer,
    vpath: str,
    chunk_iter: AsyncIterator[bytes],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    concurrency: int = PIPELINE_CONCURRENCY,
    *,
    known_total: Optional[int] = None,
    on_progress: Optional[Callable[[int, int, bool], Awaitable[None]]] = None,
) -> dict[str, Any]:
    """Stream arbitrary-size uploads to a remote RpcPeer with bounded RAM and sliding-window pipelining."""
    blocks = _iter_fixed_blocks(chunk_iter, max(65536, chunk_size)).__aiter__()
    try:
        cur = await blocks.__anext__()
    except StopAsyncIteration:
        res = await rpc.call(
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
        if on_progress is not None:
            await on_progress(0, 0, True)
        return res

    offset = 0
    try:
        nxt: Optional[bytes] = await blocks.__anext__()
    except StopAsyncIteration:
        nxt = None

    first_eof = nxt is None
    first_params: dict[str, Any] = {
        "path": vpath,
        "offset": 0,
        "truncate": True,
        "eof": first_eof,
        "data_b64": base64.b64encode(cur).decode("ascii"),
    }
    if first_eof:
        first_params["total_size"] = len(cur)
    last_stat = await rpc.call("fs.write_chunk", first_params, timeout=CHUNK_RPC_TIMEOUT)
    offset += len(cur)
    if on_progress is not None:
        await on_progress(offset, len(cur) if first_eof else (known_total or offset), first_eof)
    if first_eof:
        return last_stat

    window = max(1, concurrency)
    in_flight: deque[tuple[int, bool, asyncio.Task[dict[str, Any]]]] = deque()

    async def _flush_one() -> None:
        nonlocal last_stat
        end_off, done_flag, task = in_flight.popleft()
        last_stat = await task
        if on_progress is not None:
            tot = end_off if done_flag else (known_total or end_off)
            await on_progress(end_off, tot, done_flag)

    try:
        cur = nxt
        while cur is not None:
            try:
                nxt = await blocks.__anext__()
            except StopAsyncIteration:
                nxt = None
            is_eof = nxt is None
            chunk_off = offset
            offset += len(cur)
            params: dict[str, Any] = {
                "path": vpath,
                "offset": chunk_off,
                "truncate": False,
                "eof": is_eof,
                "data_b64": base64.b64encode(cur).decode("ascii"),
            }
            if is_eof:
                params["total_size"] = offset
            task = asyncio.create_task(rpc.call("fs.write_chunk", params, timeout=CHUNK_RPC_TIMEOUT))
            task.add_done_callback(_swallow_task_exception)
            in_flight.append((offset, is_eof, task))
            if len(in_flight) >= window:
                await _flush_one()
            cur = nxt

        while in_flight:
            await _flush_one()
    finally:
        await _cancel_and_drain([t for _, _, t in in_flight])
    return last_stat

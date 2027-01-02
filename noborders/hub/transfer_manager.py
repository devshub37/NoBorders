"""Streaming transfer orchestration, binary push streams, and multipart upload helpers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import secrets
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from ..core.rpc import DEFAULT_CHUNK_SIZE, RpcError, stream_remote_file_range, write_remote_file_stream
from ..core.storage import StorageError, normalize_vpath

if TYPE_CHECKING:
    from .server import MacHubServer


@dataclass
class _PendingStream:
    peer_id: str
    queue: asyncio.Queue[bytes | BaseException | None]
    expected_bytes: int
    received_bytes: int = 0
    started: bool = False
    aborted: bool = False


class TransferOrchestrator:
    """Coordinates cross-device file transfers, binary LAN stream pushes, and multipart uploads."""

    def __init__(self, hub: "MacHubServer") -> None:
        self._hub = hub
        self.pending_streams: dict[str, _PendingStream] = {}

    @staticmethod
    async def iter_multipart_parts(request: web.Request, target_dir: str):
        reader = await request.multipart()
        pending_relpath: str | None = None
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "relpath":
                # Read via read_chunk() because aiohttp 3.14 BodyPartReader.read()/text()
                # treats client_max_size=0 as a 0-byte limit and raises HTTP 413.
                chunks = bytearray()
                while True:
                    chunk = await part.read_chunk(4096)
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > 4096:
                        raise web.HTTPRequestEntityTooLarge(max_size=4096, actual_size=len(chunks))
                pending_relpath = chunks.decode("utf-8", errors="replace").strip()
                continue
            if part.name not in {"file", "files"}:
                pending_relpath = None
                continue
            raw_name = pending_relpath or part.filename or "upload.bin"
            pending_relpath = None
            if "%2F" in raw_name or "%2f" in raw_name or "%5C" in raw_name or "%5c" in raw_name:
                raw_name = urllib.parse.unquote(raw_name)
            rel_name = normalize_vpath(raw_name)
            if not rel_name:
                rel_name = "upload.bin"
            dest_vpath = f"{target_dir}/{rel_name}"
            yield dest_vpath, part

    @staticmethod
    def resumable_part_path(real_path: Path, vpath: str, total_size: int) -> Path:
        key = hashlib.sha256(f"{vpath}|{total_size}".encode("utf-8")).hexdigest()[:12]
        return real_path.parent / f".{real_path.name}.noborders.part.{key}"

    async def stream_peer_file_range(
        self,
        peer_id: str,
        vpath: str,
        start: int,
        end: int,
        *,
        use_binary_threshold: int = 262144,
        binary_slice_bytes: int = 16 * 1024 * 1024,
        reconnect_timeout: float = 25.0,
        max_stalled_retries: int = 8,
    ):
        """Stream bytes from a peer using bounded binary LAN HTTPS slices with auto-resume."""
        hub = self._hub
        if end < start:
            return
        pos = start
        stalled_retries = 0
        binary_disabled = False

        while pos <= end:
            peer = await hub._wait_for_peer(peer_id, timeout=reconnect_timeout)
            if peer is None:
                raise ConnectionError(f"Phone '{peer_id}' disconnected")

            remaining = end - pos + 1
            use_binary = (
                not binary_disabled
                and peer.transport == "lan"
                and bool(peer.device_info.get("binary_stream"))
                and remaining > use_binary_threshold
            )

            progressed = False
            try:
                if use_binary:
                    slice_end = min(end, pos + max(use_binary_threshold, binary_slice_bytes) - 1)
                    slice_bytes = slice_end - pos + 1
                    stream_id = secrets.token_urlsafe(16)
                    stream = _PendingStream(
                        peer_id=peer_id,
                        queue=asyncio.Queue(maxsize=16),
                        expected_bytes=slice_bytes,
                    )
                    self.pending_streams[stream_id] = stream
                    try:
                        ack = await peer.rpc.call(
                            "fs.stream_push",
                            {"stream_id": stream_id, "path": vpath, "start": pos, "end": slice_end},
                            timeout=15.0,
                        )
                        if not isinstance(ack, dict) or not ack.get("ok"):
                            binary_disabled = True
                            continue
                        while pos <= slice_end:
                            item = await asyncio.wait_for(stream.queue.get(), timeout=60.0)
                            if item is None:
                                break
                            if isinstance(item, BaseException):
                                raise item
                            need = slice_end - pos + 1
                            data = item if len(item) <= need else item[:need]
                            if data:
                                pos += len(data)
                                progressed = True
                                stalled_retries = 0
                                yield data
                        if pos <= slice_end:
                            raise ConnectionError(f"Stream slice ended early at {pos}/{slice_end + 1}")
                        if pos > end:
                            return
                        continue
                    except RpcError as exc:
                        if exc.code == "method_not_found" or (exc.status == 404 and "stream_push" in exc.message):
                            binary_disabled = True
                            continue
                        raise
                    finally:
                        stream.aborted = True
                        self.pending_streams.pop(stream_id, None)
                        while not stream.queue.empty():
                            try:
                                stream.queue.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                else:
                    async for chunk in stream_remote_file_range(
                        peer.rpc, vpath, pos, end, chunk_size=DEFAULT_CHUNK_SIZE
                    ):
                        if not chunk:
                            continue
                        pos += len(chunk)
                        progressed = True
                        stalled_retries = 0
                        yield chunk
                    if pos <= end:
                        raise ConnectionError(f"RPC stream ended early at {pos}/{end + 1}")
                    return
            except RpcError:
                raise
            except (ConnectionError, TimeoutError, asyncio.TimeoutError):
                if pos > end:
                    return
                if not progressed:
                    stalled_retries += 1
                    if stalled_retries > max_stalled_retries:
                        raise
                await asyncio.sleep(min(2.5, 0.4 * max(1, stalled_retries)))

    async def list_device_dir(self, device: str, vpath: str, mac_storage: Any = None) -> dict[str, Any]:
        hub = self._hub
        if device == "mac":
            return await asyncio.to_thread((mac_storage or hub.storage).list_dir, vpath)
        peer = hub._require_connected_peer(device)
        return await peer.rpc.call("fs.list", {"path": vpath})

    async def stat_device(self, device: str, vpath: str, mac_storage: Any = None) -> dict[str, Any]:
        hub = self._hub
        if device == "mac":
            return await asyncio.to_thread((mac_storage or hub.storage).stat, vpath)
        peer = hub._require_connected_peer(device)
        return await peer.rpc.call("fs.stat", {"path": vpath})

    async def mkdir_device(self, device: str, vpath: str, mac_storage: Any = None) -> None:
        hub = self._hub
        if device == "mac":
            await asyncio.to_thread((mac_storage or hub.storage).mkdir, vpath, True)
        else:
            peer = hub._require_connected_peer(device)
            await peer.rpc.call("fs.mkdir", {"path": vpath, "exist_ok": True})

    async def delete_device(self, device: str, vpath: str, mac_storage: Any = None) -> None:
        hub = self._hub
        if device == "mac":
            to_trash = True
            await asyncio.to_thread((mac_storage or hub.storage).delete, vpath, to_trash)
        else:
            peer = hub._require_connected_peer(device)
            to_trash = not hub.config.allow_permanent_delete
            await peer.rpc.call("fs.delete", {"path": vpath, "to_trash": to_trash})

    async def transfer_file(
        self,
        src_device: str,
        src_path: str,
        dst_device: str,
        dst_path: str,
        transfer_id: str,
        mac_storage: Any = None,
    ) -> None:
        hub = self._hub
        store = mac_storage or hub.storage
        chunk_size = DEFAULT_CHUNK_SIZE
        src_peer = None if src_device == "mac" else hub._require_connected_peer(src_device)
        dst_peer = None if dst_device == "mac" else hub._require_connected_peer(dst_device)

        if src_peer is None:
            meta = await asyncio.to_thread(store.stat, src_path)
        else:
            meta = await src_peer.rpc.call("fs.stat", {"path": src_path})
        total = int(meta.get("size") or 0)

        async def _emit_progress(sent: int, known_total: int, done: bool) -> None:
            await hub._broadcast_browser_event(
                "transfer.progress",
                {
                    "transfer_id": transfer_id,
                    "src": src_path,
                    "dst": dst_path,
                    "bytes": sent,
                    "total": known_total,
                    "done": done,
                },
                admin_only=True,
            )

        if total == 0:
            if dst_peer is None:
                await asyncio.to_thread(store.write_chunk, dst_path, b"", 0, True, True)
            else:
                await dst_peer.rpc.call(
                    "fs.write_chunk",
                    {
                        "path": dst_path,
                        "offset": 0,
                        "truncate": True,
                        "eof": True,
                        "total_size": 0,
                        "data_b64": "",
                    },
                )
            await _emit_progress(0, 0, True)
            return

        async def _iter_src():
            if src_peer is None:
                off = 0
                while off < total:
                    res = await asyncio.to_thread(store.read_chunk, src_path, off, chunk_size)
                    chunk = base64.b64decode(res["data_b64"].encode("ascii"))
                    if not chunk:
                        break
                    off += len(chunk)
                    yield chunk
                if off != total:
                    raise ConnectionError(f"Short read transferring {src_path} ({off}/{total} bytes)")
            else:
                got = 0
                async for chunk in self.stream_peer_file_range(src_peer.peer_id, src_path, 0, total - 1):
                    got += len(chunk)
                    yield chunk
                if got != total:
                    raise ConnectionError(f"Short read transferring {src_path} ({got}/{total} bytes)")

        if dst_peer is None:
            res = await asyncio.to_thread(store.resolve, dst_path, require_writable=True)
            if not res.rel_parts:
                raise StorageError("bad_request", "Cannot overwrite a root directory", status=400)
            if res.real_path.exists() and res.real_path.is_dir():
                raise StorageError("conflict", "Target path is a directory", status=409)
            await asyncio.to_thread(res.real_path.parent.mkdir, parents=True, exist_ok=True)
            tmp_path = res.real_path.parent / f".{res.real_path.name}.noborders.part.{uuid.uuid4().hex[:8]}"
            fh = await asyncio.to_thread(tmp_path.open, "wb")
            offset = 0
            last_progress_at = 0.0
            completed = False
            try:
                async for chunk in _iter_src():
                    await asyncio.to_thread(fh.write, chunk)
                    offset += len(chunk)
                    now = time.monotonic()
                    if offset >= total or (now - last_progress_at) >= 0.2:
                        last_progress_at = now
                        await _emit_progress(offset, total, offset >= total)
                if offset != total:
                    raise ConnectionError(f"Incomplete transfer to {dst_path} ({offset}/{total} bytes)")
                await asyncio.to_thread(fh.flush)
                await asyncio.to_thread(fh.close)
                fh = None
                await asyncio.to_thread(os.replace, tmp_path, res.real_path)
                completed = True
            finally:
                if fh is not None:
                    await asyncio.to_thread(fh.close)
                if not completed:
                    tmp_path.unlink(missing_ok=True)
        else:
            await write_remote_file_stream(
                dst_peer.rpc,
                dst_path,
                _iter_src(),
                chunk_size=chunk_size,
                known_total=total,
                on_progress=_emit_progress,
            )

    async def transfer_recursive(
        self,
        src_device: str,
        src_path: str,
        dst_device: str,
        dst_dir: str,
        transfer_id: str,
        mac_storage: Any = None,
    ) -> list[str]:
        meta = await self.stat_device(src_device, src_path, mac_storage=mac_storage)
        name = meta["name"]
        dst_target = f"{normalize_vpath(dst_dir)}/{name}"
        created: list[str] = []

        if meta.get("is_dir"):
            await self.mkdir_device(dst_device, dst_target, mac_storage=mac_storage)
            created.append(dst_target)
            listing = await self.list_device_dir(src_device, src_path, mac_storage=mac_storage)
            for child in listing.get("entries", []):
                sub = await self.transfer_recursive(
                    src_device, child["path"], dst_device, dst_target, transfer_id, mac_storage=mac_storage
                )
                created.extend(sub)
        else:
            await self.transfer_file(src_device, src_path, dst_device, dst_target, transfer_id, mac_storage=mac_storage)
            created.append(dst_target)
        return created

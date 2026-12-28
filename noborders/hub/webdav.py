"""macOS Finder-compatible WebDAV server bridging connected Phone peers and Mac roots."""

from __future__ import annotations

import asyncio
import email.utils
import hashlib
import hmac
import os
import posixpath
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Optional

from aiohttp import ClientConnectionResetError, web

from ..core.rpc import (
    DEFAULT_CHUNK_SIZE,
    RpcError,
    RpcPeer,
    read_remote_file_bytes,
    stream_remote_file_range,
    write_remote_file_bytes,
    write_remote_file_stream,
)
from ..core.storage import (
    LocalStorageProvider,
    StorageError,
    normalize_vpath,
    parse_http_byte_range,
)

DAV_METHODS = (
    "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, PROPPATCH, MKCOL, COPY, MOVE, LOCK, UNLOCK"
)

_APPLE_META_EXACT = {
    ".DS_Store",
    ".Spotlight-V100",
    ".Trashes",
    ".TemporaryItems",
    ".VolumeIcon.icns",
    ".metadata_never_index",
    ".fseventsd",
    ".ql_disablethumbnails",
    ".ql_disablecache",
    ".hidden",
    ".localized",
    "mach_kernel",
    "Backups.backupdb",
}


def _is_apple_metadata(vpath: str) -> bool:
    name = posixpath.basename(vpath.rstrip("/"))
    if name in _APPLE_META_EXACT or name.startswith("._"):
        return True
    parts = [p for p in vpath.split("/") if p]
    return any(p in _APPLE_META_EXACT or p.startswith("._") for p in parts)


def _http_date(ts: float) -> str:
    return email.utils.formatdate(ts or time.time(), usegmt=True)


def _iso_date(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts or time.time()))


def _etag(vpath: str, size: int, mtime: float) -> str:
    raw = f"{vpath}:{size}:{mtime}".encode("utf-8")
    return f'"{hashlib.md5(raw).hexdigest()}"'


@dataclass
class _LockEntry:
    token: str
    path: str
    owner: str
    created_at: float


class WebDAVBridge:
    """Exposes connected phone peers (and optional Mac roots) as Class-2 WebDAV shares."""

    _LOCK_TTL_SECONDS = 3600.0
    _MAX_LOCKS = 1024
    _MAX_META_FILES = 512
    _LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

    def __init__(
        self,
        *,
        mac_storage: LocalStorageProvider,
        get_peer: Callable[[str], Optional[Any]],
        list_peers: Callable[[], list[Any]],
        prefix: str = "/webdav",
        stream_peer_range: Optional[Callable[..., Any]] = None,
        wait_for_peer: Optional[Callable[[str, float], Any]] = None,
        auth_token: Optional[str] = None,
    ) -> None:
        self.mac_storage = mac_storage
        self.get_peer = get_peer
        self.list_peers = list_peers
        self.prefix = prefix.rstrip("/")
        self.stream_peer_range = stream_peer_range
        self.wait_for_peer = wait_for_peer
        self.auth_token = (auth_token or "").strip() or None
        self._locks: OrderedDict[str, _LockEntry] = OrderedDict()
        self._meta_files: OrderedDict[str, bytes] = OrderedDict()
        self._meta_mtimes: dict[str, float] = {}
        self._stat_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._stat_cache_ttl = 2.0

    def _evict_stale_locks(self, now: Optional[float] = None) -> None:
        cur = time.time() if now is None else now
        cutoff = cur - self._LOCK_TTL_SECONDS
        stale = [tok for tok, entry in self._locks.items() if entry.created_at <= cutoff]
        for tok in stale:
            self._locks.pop(tok, None)
        while len(self._locks) >= self._MAX_LOCKS:
            self._locks.popitem(last=False)

    def _store_meta_file(self, key: str, blob: bytes) -> None:
        if key in self._meta_files:
            self._meta_files.move_to_end(key)
        else:
            while len(self._meta_files) >= self._MAX_META_FILES:
                evicted_key, _ = self._meta_files.popitem(last=False)
                self._meta_mtimes.pop(evicted_key, None)
        self._meta_files[key] = blob
        self._meta_mtimes[key] = time.time()

    @classmethod
    def _is_loopback_host_header(cls, host_hdr: str) -> bool:
        clean = (host_hdr or "").strip()
        if not clean:
            return False
        try:
            hostname = urllib.parse.urlsplit(f"//{clean}").hostname
        except ValueError:
            return False
        return bool(hostname and hostname.lower() in cls._LOOPBACK_HOSTS)

    def _invalidate_cache(self, device_id: str) -> None:
        if not self._stat_cache:
            return
        for k in [k for k in self._stat_cache if k[0] == device_id]:
            self._stat_cache.pop(k, None)

    def _get_cached_stat(self, device_id: str, vpath: str) -> Optional[dict[str, Any]]:
        item = self._stat_cache.get((device_id, vpath))
        if item is None:
            return None
        expires_at, meta = item
        if time.monotonic() > expires_at:
            self._stat_cache.pop((device_id, vpath), None)
            return None
        return meta

    def _cache_stat(self, device_id: str, vpath: str, meta: dict[str, Any]) -> None:
        if len(self._stat_cache) > 2048:
            self._stat_cache.clear()
        self._stat_cache[(device_id, vpath)] = (time.monotonic() + self._stat_cache_ttl, meta)

    def _split_target(self, url_path: str) -> tuple[str, str]:
        decoded = urllib.parse.unquote(url_path)
        if not decoded.startswith(self.prefix):
            raise web.HTTPNotFound()
        rel = decoded[len(self.prefix) :].lstrip("/")
        if not rel:
            return "", ""
        parts = rel.split("/", 1)
        device_id = parts[0]
        vpath = normalize_vpath(parts[1]) if len(parts) > 1 else ""
        return device_id, vpath

    def _href(self, device_id: str, vpath: str, is_dir: bool) -> str:
        segments = [self.prefix.lstrip("/")]
        if device_id:
            segments.append(urllib.parse.quote(device_id))
        if vpath:
            for p in vpath.split("/"):
                if p:
                    segments.append(urllib.parse.quote(p))
        href = "/" + "/".join(segments)
        if is_dir and not href.endswith("/"):
            href += "/"
        return href

    async def _fs_call(self, device_id: str, method: str, params: dict[str, Any]) -> Any:
        if device_id == "mac":
            if method == "fs.list":
                return await asyncio.to_thread(self.mac_storage.list_dir, params.get("path", ""))
            if method == "fs.stat":
                return await asyncio.to_thread(self.mac_storage.stat, params.get("path", ""))
            if method == "fs.mkdir":
                return await asyncio.to_thread(self.mac_storage.mkdir, params["path"], True)
            if method == "fs.delete":
                return await asyncio.to_thread(self.mac_storage.delete, params["path"], True)
            if method == "fs.move":
                return await asyncio.to_thread(
                    self.mac_storage.move,
                    params["src"],
                    params["dst"],
                    bool(params.get("overwrite", False)),
                )
            if method == "fs.copy":
                return await asyncio.to_thread(
                    self.mac_storage.copy,
                    params["src"],
                    params["dst"],
                    bool(params.get("overwrite", False)),
                )
            raise web.HTTPMethodNotAllowed(method, ["GET", "PUT", "PROPFIND"])

        for attempt in range(2):
            peer = self.get_peer(device_id)
            if peer is None and self.wait_for_peer is not None:
                peer = await self.wait_for_peer(device_id, 4.0)
            if peer is None:
                raise web.HTTPServiceUnavailable(
                    text=f"Device '{device_id}' is temporarily reconnecting",
                    headers={"Retry-After": "1"},
                )
            rpc: RpcPeer = peer.rpc
            is_browser = bool(getattr(peer, "device_info", None) and peer.device_info.get("browser_bridge"))
            rpc_timeout = 10.0 if (is_browser and method in {"fs.list", "fs.stat"}) else 45.0
            try:
                return await rpc.call(method, params, timeout=rpc_timeout)
            except RpcError as exc:
                if exc.status == 404:
                    raise web.HTTPNotFound(text=exc.message)
                if exc.status == 403:
                    raise web.HTTPForbidden(text=exc.message)
                if exc.status == 409:
                    raise web.HTTPConflict(text=exc.message)
                raise web.HTTPBadRequest(text=exc.message)
            except ConnectionError:
                if attempt == 0 and self.wait_for_peer is not None:
                    await asyncio.sleep(0.3)
                    continue
                raise web.HTTPServiceUnavailable(
                    text="Device temporarily reconnecting",
                    headers={"Retry-After": "1"},
                )
            except TimeoutError:
                raise web.HTTPGatewayTimeout(
                    text=(
                        "Browser tab is paused or asleep — reopen NoBorders on your phone"
                        if is_browser
                        else "Device timed out"
                    )
                )
        raise web.HTTPServiceUnavailable(
            text="Device temporarily reconnecting",
            headers={"Retry-After": "1"},
        )

    async def _read_file_range(self, device_id: str, vpath: str, start: int, end: int) -> bytes:
        if end < start:
            return b""
        if device_id == "mac":
            def _read_local_range() -> bytes:
                buf = bytearray()
                for chunk in self.mac_storage.iter_file_range(vpath, start, end):
                    buf.extend(chunk)
                return bytes(buf)

            return await asyncio.to_thread(_read_local_range)
        peer = self.get_peer(device_id)
        if peer is None:
            raise web.HTTPNotFound(text=f"Device '{device_id}' is not connected")
        out = bytearray()
        try:
            async for chunk in stream_remote_file_range(
                peer.rpc, vpath, start, end, chunk_size=DEFAULT_CHUNK_SIZE
            ):
                out.extend(chunk)
        except RpcError as exc:
            if exc.status == 404:
                raise web.HTTPNotFound(text=exc.message)
            raise web.HTTPBadRequest(text=exc.message)
        return bytes(out)

    async def _stream_file_range(self, device_id: str, vpath: str, start: int, end: int):
        if end < start:
            return
        if device_id == "mac":
            it = self.mac_storage.iter_file_range(vpath, start, end, chunk_size=DEFAULT_CHUNK_SIZE)
            try:
                while True:
                    chunk = await asyncio.to_thread(next, it, None)
                    if chunk is None:
                        break
                    yield chunk
            finally:
                it.close()
            return
        if self.stream_peer_range is not None:
            gen = self.stream_peer_range(device_id, vpath, start, end)
            try:
                async for chunk in gen:
                    yield chunk
                return
            except RpcError as exc:
                if exc.status == 404:
                    raise web.HTTPNotFound(text=exc.message)
                raise web.HTTPBadRequest(text=exc.message)
            finally:
                await gen.aclose()
        peer = self.get_peer(device_id)
        if peer is None:
            raise web.HTTPNotFound(text=f"Device '{device_id}' is not connected")
        try:
            async for chunk in stream_remote_file_range(
                peer.rpc, vpath, start, end, chunk_size=DEFAULT_CHUNK_SIZE
            ):
                yield chunk
        except RpcError as exc:
            if exc.status == 404:
                raise web.HTTPNotFound(text=exc.message)
            raise web.HTTPBadRequest(text=exc.message)

    async def _read_file(self, device_id: str, vpath: str) -> bytes:
        if device_id == "mac":
            return await asyncio.to_thread(
                self.mac_storage.read_bytes, vpath, 512 * 1024 * 1024
            )
        peer = self.get_peer(device_id)
        if peer is None:
            raise web.HTTPNotFound(text=f"Device '{device_id}' is not connected")
        try:
            return await read_remote_file_bytes(peer.rpc, vpath)
        except RpcError as exc:
            if exc.status == 404:
                raise web.HTTPNotFound(text=exc.message)
            raise web.HTTPBadRequest(text=exc.message)

    async def _write_file(self, device_id: str, vpath: str, data: bytes) -> None:
        if device_id == "mac":
            await asyncio.to_thread(self.mac_storage.write_bytes_atomic, vpath, data)
            return
        peer = self.get_peer(device_id)
        if peer is None:
            raise web.HTTPNotFound(text=f"Device '{device_id}' is not connected")
        try:
            await write_remote_file_bytes(peer.rpc, vpath, data)
        except RpcError as exc:
            if exc.status == 403:
                raise web.HTTPForbidden(text=exc.message)
            raise web.HTTPBadRequest(text=exc.message)

    def _build_propfind_xml(self, responses: list[tuple[str, dict[str, Any]]]) -> bytes:
        ET.register_namespace("D", "DAV:")
        multistatus = ET.Element("{DAV:}multistatus")
        for href, meta in responses:
            resp_el = ET.SubElement(multistatus, "{DAV:}response")
            ET.SubElement(resp_el, "{DAV:}href").text = href
            propstat = ET.SubElement(resp_el, "{DAV:}propstat")
            prop = ET.SubElement(propstat, "{DAV:}prop")

            is_dir = bool(meta.get("is_dir"))
            res_type = ET.SubElement(prop, "{DAV:}resourcetype")
            if is_dir:
                ET.SubElement(res_type, "{DAV:}collection")
                du = meta.get("disk_usage")
                if isinstance(du, dict):
                    avail = max(0, int(du.get("free") or 0))
                    used = max(0, int(du.get("used") or 0))
                else:
                    avail = 64 * 1024 * 1024 * 1024
                    used = 1024 * 1024 * 1024
                ET.SubElement(prop, "{DAV:}quota-available-bytes").text = str(avail)
                ET.SubElement(prop, "{DAV:}quota-used-bytes").text = str(used)

            ET.SubElement(prop, "{DAV:}displayname").text = meta.get("name", "")
            mtime = float(meta.get("mtime") or time.time())
            ctime = float(meta.get("ctime") or mtime)
            ET.SubElement(prop, "{DAV:}getlastmodified").text = _http_date(mtime)
            ET.SubElement(prop, "{DAV:}creationdate").text = _iso_date(ctime)

            if not is_dir:
                size = int(meta.get("size") or 0)
                ET.SubElement(prop, "{DAV:}getcontentlength").text = str(size)
                ET.SubElement(prop, "{DAV:}getcontenttype").text = meta.get(
                    "mime", "application/octet-stream"
                )
                ET.SubElement(prop, "{DAV:}getetag").text = _etag(
                    meta.get("path", href), size, mtime
                )

            supported_lock = ET.SubElement(prop, "{DAV:}supportedlock")
            lock_entry = ET.SubElement(supported_lock, "{DAV:}lockentry")
            ls = ET.SubElement(lock_entry, "{DAV:}lockscope")
            ET.SubElement(ls, "{DAV:}exclusive")
            lt = ET.SubElement(lock_entry, "{DAV:}locktype")
            ET.SubElement(lt, "{DAV:}write")

            ET.SubElement(propstat, "{DAV:}status").text = "HTTP/1.1 200 OK"

        return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(
            multistatus, encoding="utf-8"
        )

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Origin"):
            raise web.HTTPForbidden(text="Cross-origin WebDAV requests are forbidden")
        if not self._is_loopback_host_header(request.headers.get("Host", "")):
            raise web.HTTPForbidden(text="WebDAV requires a loopback Host header")
        if self.auth_token is not None:
            auth_hdr = request.headers.get("Authorization", "")
            tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
            if not tok or not hmac.compare_digest(tok, self.auth_token):
                raise web.HTTPUnauthorized(
                    text="WebDAV authentication required",
                    headers={"WWW-Authenticate": 'Bearer realm="NoBordersWebDAV"'},
                )

        method = request.method.upper()
        if method == "OPTIONS":
            return web.Response(
                status=200,
                headers={
                    "DAV": "1, 2",
                    "Allow": DAV_METHODS,
                    "MS-Author-Via": "DAV",
                    "Accept-Ranges": "bytes",
                },
            )

        device_id, vpath = self._split_target(request.path)

        if device_id and vpath and _is_apple_metadata(vpath):
            key = f"{device_id}/{vpath}"
            if method == "PROPFIND":
                if key not in self._meta_files:
                    raise web.HTTPNotFound()
                meta = {
                    "name": posixpath.basename(vpath),
                    "path": vpath,
                    "is_dir": False,
                    "size": len(self._meta_files[key]),
                    "mtime": self._meta_mtimes.get(key, time.time()),
                    "mime": "application/octet-stream",
                }
                xml_bytes = self._build_propfind_xml([(self._href(device_id, vpath, False), meta)])
                return web.Response(
                    status=207,
                    body=xml_bytes,
                    content_type="application/xml",
                    charset="utf-8",
                )
            if method in {"GET", "HEAD"}:
                if key not in self._meta_files:
                    raise web.HTTPNotFound()
                blob = self._meta_files[key]
                return web.Response(
                    status=200,
                    body=b"" if method == "HEAD" else blob,
                    headers={"Content-Length": str(len(blob))},
                )
            if method == "PUT":
                blob = await request.read()
                existed = key in self._meta_files
                self._store_meta_file(key, blob)
                return web.Response(status=204 if existed else 201)
            if method == "DELETE":
                self._meta_files.pop(key, None)
                self._meta_mtimes.pop(key, None)
                return web.Response(status=204)
            if method == "LOCK":
                return self._handle_lock(request)
            if method == "UNLOCK":
                return self._handle_unlock(request)

        try:
            if method == "PROPFIND":
                return await self._handle_propfind(request, device_id, vpath)
            if method in {"GET", "HEAD"}:
                return await self._handle_get(request, device_id, vpath, head_only=(method == "HEAD"))
            if method == "PUT":
                self._invalidate_cache(device_id)
                return await self._handle_put(request, device_id, vpath)
            if method == "MKCOL":
                if not device_id or not vpath:
                    raise web.HTTPForbidden()
                self._invalidate_cache(device_id)
                await self._fs_call(device_id, "fs.mkdir", {"path": vpath, "exist_ok": True})
                return web.Response(status=201)
            if method == "DELETE":
                if not device_id or not vpath:
                    raise web.HTTPForbidden()
                self._invalidate_cache(device_id)
                await self._fs_call(device_id, "fs.delete", {"path": vpath, "to_trash": True})
                return web.Response(status=204)
            if method in {"MOVE", "COPY"}:
                self._invalidate_cache(device_id)
                return await self._handle_move_or_copy(request, device_id, vpath, is_move=(method == "MOVE"))
            if method == "PROPPATCH":
                xml_bytes = self._build_propfind_xml(
                    [(self._href(device_id, vpath, False), {"name": posixpath.basename(vpath), "is_dir": False, "size": 0})]
                )
                return web.Response(status=207, body=xml_bytes, content_type="application/xml", charset="utf-8")
            if method == "LOCK":
                return self._handle_lock(request)
            if method == "UNLOCK":
                return self._handle_unlock(request)
        except StorageError as exc:
            if exc.status == 404:
                raise web.HTTPNotFound(text=str(exc))
            if exc.status == 403:
                raise web.HTTPForbidden(text=str(exc))
            if exc.status == 409:
                raise web.HTTPConflict(text=str(exc))
            raise web.HTTPBadRequest(text=str(exc))

        raise web.HTTPMethodNotAllowed(method, DAV_METHODS.split(", "))

    async def _handle_propfind(
        self,
        request: web.Request,
        device_id: str,
        vpath: str,
    ) -> web.Response:
        depth = request.headers.get("Depth", "1").lower()
        if depth == "infinity":
            depth = "1"

        responses: list[tuple[str, dict[str, Any]]] = []

        if not device_id:
            responses.append(
                (
                    self._href("", "", True),
                    {"name": "NoBorders Devices", "is_dir": True, "mtime": time.time()},
                )
            )
            if depth != "0":
                for p in self.list_peers():
                    responses.append(
                        (
                            self._href(p.peer_id, "", True),
                            {"name": p.name, "is_dir": True, "mtime": p.connected_at},
                        )
                    )
                responses.append(
                    (
                        self._href("mac", "", True),
                        {"name": "Mac Storage", "is_dir": True, "mtime": time.time()},
                    )
                )
            body = self._build_propfind_xml(responses)
            return web.Response(status=207, body=body, content_type="application/xml", charset="utf-8")

        if not vpath:
            if device_id == "mac":
                dev_name = "Mac Storage"
            else:
                peer = self.get_peer(device_id)
                if peer is None:
                    raise web.HTTPNotFound(text=f"Device '{device_id}' is not connected")
                dev_name = peer.name
            listing = await self._fs_call(device_id, "fs.list", {"path": ""})
            entries = listing.get("entries", [])
            free_sum = sum(
                int(e["disk_usage"].get("free") or 0)
                for e in entries
                if isinstance(e.get("disk_usage"), dict)
            )
            used_sum = sum(
                int(e["disk_usage"].get("used") or 0)
                for e in entries
                if isinstance(e.get("disk_usage"), dict)
            )
            root_meta: dict[str, Any] = {"name": dev_name, "is_dir": True, "mtime": time.time()}
            if free_sum > 0 or used_sum > 0:
                root_meta["disk_usage"] = {"free": free_sum, "used": used_sum}
            responses.append((self._href(device_id, "", True), root_meta))
            if depth != "0":
                for entry in entries:
                    if entry.get("path"):
                        self._cache_stat(device_id, entry["path"], entry)
                    responses.append(
                        (
                            self._href(device_id, entry["path"], bool(entry.get("is_dir"))),
                            entry,
                        )
                    )
            body = self._build_propfind_xml(responses)
            return web.Response(status=207, body=body, content_type="application/xml", charset="utf-8")

        meta = self._get_cached_stat(device_id, vpath) if depth == "0" else None
        if meta is None:
            meta = await self._fs_call(device_id, "fs.stat", {"path": vpath})
            self._cache_stat(device_id, vpath, meta)
        is_dir = bool(meta.get("is_dir"))
        responses.append((self._href(device_id, vpath, is_dir), meta))
        if is_dir and depth != "0":
            listing = await self._fs_call(device_id, "fs.list", {"path": vpath})
            for entry in listing.get("entries", []):
                if entry.get("path"):
                    self._cache_stat(device_id, entry["path"], entry)
                responses.append(
                    (
                        self._href(device_id, entry["path"], bool(entry.get("is_dir"))),
                        entry,
                    )
                )
        body = self._build_propfind_xml(responses)
        return web.Response(status=207, body=body, content_type="application/xml", charset="utf-8")

    async def _handle_get(
        self,
        request: web.Request,
        device_id: str,
        vpath: str,
        *,
        head_only: bool,
    ) -> web.StreamResponse:
        if not device_id or not vpath:
            return web.Response(status=200, text="NoBorders WebDAV Endpoint\n")
        meta = self._get_cached_stat(device_id, vpath)
        if meta is None:
            meta = await self._fs_call(device_id, "fs.stat", {"path": vpath})
            self._cache_stat(device_id, vpath, meta)
        if meta.get("is_dir"):
            return web.Response(status=200, text=f"Collection: {meta.get('name')}\n")

        size = int(meta.get("size") or 0)
        mime = meta.get("mime") or "application/octet-stream"
        headers = {
            "Accept-Ranges": "bytes",
            "Last-Modified": _http_date(float(meta.get("mtime") or time.time())),
            "ETag": _etag(vpath, size, float(meta.get("mtime") or 0)),
        }
        if head_only:
            headers["Content-Length"] = str(size)
            return web.Response(status=200, headers=headers, content_type=mime)

        range_hdr = request.headers.get("Range")
        try:
            status, start, end, content_range = parse_http_byte_range(range_hdr, size)
        except ValueError:
            return web.Response(status=416, headers={"Content-Range": f"bytes */{size}"})
        if content_range:
            headers["Content-Range"] = content_range

        content_len = (end - start + 1) if (size > 0 and end >= start) else 0
        headers["Content-Length"] = str(content_len)
        resp = web.StreamResponse(status=status, headers=headers)
        resp.content_type = mime
        await resp.prepare(request)
        try:
            if content_len > 0:
                async for chunk in self._stream_file_range(device_id, vpath, start, end):
                    await resp.write(chunk)
            await resp.write_eof()
        except (ClientConnectionResetError, ConnectionResetError, BrokenPipeError, ConnectionError):
            pass
        return resp

    async def _handle_put(
        self,
        request: web.Request,
        device_id: str,
        vpath: str,
    ) -> web.Response:
        if not device_id or not vpath:
            raise web.HTTPForbidden()
        existed = False
        try:
            await self._fs_call(device_id, "fs.stat", {"path": vpath})
            existed = True
        except web.HTTPNotFound:
            existed = False
        except StorageError as exc:
            if exc.status != 404:
                raise
            existed = False
        if device_id == "mac":
            try:
                res = await asyncio.to_thread(self.mac_storage.resolve, vpath, require_writable=True)
            except StorageError as exc:
                if exc.status == 403:
                    raise web.HTTPForbidden(text=str(exc))
                raise web.HTTPBadRequest(text=str(exc))
            if not res.rel_parts:
                raise web.HTTPForbidden()
            if res.real_path.exists() and res.real_path.is_dir():
                raise web.HTTPConflict(text="Target path is a directory")
            res.real_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = res.real_path.parent / f".{res.real_path.name}.noborders.part.{uuid.uuid4().hex[:8]}"
            fh = await asyncio.to_thread(tmp_path.open, "wb")
            completed = False
            try:
                async for piece in request.content.iter_chunked(DEFAULT_CHUNK_SIZE):
                    if piece:
                        await asyncio.to_thread(fh.write, piece)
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
            return web.Response(status=204 if existed else 201)

        peer = self.get_peer(device_id)
        if peer is None:
            raise web.HTTPNotFound(text=f"Device '{device_id}' is not connected")
        try:
            await write_remote_file_stream(
                peer.rpc, vpath, request.content.iter_chunked(DEFAULT_CHUNK_SIZE)
            )
        except RpcError as exc:
            if exc.status == 403:
                raise web.HTTPForbidden(text=exc.message)
            raise web.HTTPBadRequest(text=exc.message)
        return web.Response(status=204 if existed else 201)

    async def _handle_move_or_copy(
        self,
        request: web.Request,
        device_id: str,
        src_vpath: str,
        *,
        is_move: bool,
    ) -> web.Response:
        dest_hdr = request.headers.get("Destination")
        if not dest_hdr:
            raise web.HTTPBadRequest(text="Missing Destination header")
        dest_path = urllib.parse.urlparse(dest_hdr).path
        dst_device_id, dst_vpath = self._split_target(dest_path)
        if dst_device_id != device_id or not dst_vpath or not src_vpath:
            raise web.HTTPForbidden(text="Cross-device MOVE/COPY via WebDAV is unsupported")
        overwrite = request.headers.get("Overwrite", "T").upper() != "F"

        existed = False
        try:
            await self._fs_call(device_id, "fs.stat", {"path": dst_vpath})
            existed = True
        except web.HTTPNotFound:
            existed = False
        except StorageError as exc:
            if exc.status != 404:
                raise
            existed = False

        if existed and not overwrite:
            raise web.HTTPPreconditionFailed()

        method = "fs.move" if is_move else "fs.copy"
        await self._fs_call(
            device_id,
            method,
            {"src": src_vpath, "dst": dst_vpath, "overwrite": overwrite},
        )
        return web.Response(status=204 if existed else 201)

    def _handle_lock(self, request: web.Request) -> web.Response:
        now = time.time()
        self._evict_stale_locks(now)
        token = f"opaquelocktoken:{uuid.uuid4()}"
        self._locks[token] = _LockEntry(
            token=token,
            path=request.path,
            owner="Finder",
            created_at=now,
        )
        ET.register_namespace("D", "DAV:")
        prop = ET.Element("{DAV:}prop")
        ld = ET.SubElement(prop, "{DAV:}lockdiscovery")
        al = ET.SubElement(ld, "{DAV:}activelock")
        lt = ET.SubElement(al, "{DAV:}locktype")
        ET.SubElement(lt, "{DAV:}write")
        ls = ET.SubElement(al, "{DAV:}lockscope")
        ET.SubElement(ls, "{DAV:}exclusive")
        ET.SubElement(al, "{DAV:}depth").text = "infinity"
        ET.SubElement(al, "{DAV:}timeout").text = "Second-3600"
        lkt = ET.SubElement(al, "{DAV:}locktoken")
        ET.SubElement(lkt, "{DAV:}href").text = token
        xml_bytes = b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(prop, encoding="utf-8")
        return web.Response(
            status=200,
            body=xml_bytes,
            content_type="application/xml",
            charset="utf-8",
            headers={"Lock-Token": f"<{token}>"},
        )

    def _handle_unlock(self, request: web.Request) -> web.Response:
        tok = request.headers.get("Lock-Token", "").strip("<> ")
        self._locks.pop(tok, None)
        return web.Response(status=204)

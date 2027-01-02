"""Filesystem, streaming, Finder/Explorer WebDAV, transfer, setup & static routes."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import mimetypes
import os
import re
import secrets
import shlex
import sys
import tarfile
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import ClientConnectionResetError, web

from ...core.config import RootSpec
from ...core.mkv_hls import UnsupportedMkvError, build_media_segment_m4s, render_hls_playlist
from ...core.rpc import DEFAULT_CHUNK_SIZE, write_remote_file_stream
from ...core.storage import normalize_vpath, parse_http_byte_range

if TYPE_CHECKING:
    from ..server import MacHubServer

_ACTIVE_MIME_TYPES = {
    "text/html",
    "image/svg+xml",
    "application/xhtml+xml",
    "application/javascript",
    "text/javascript",
    "application/xml",
    "text/xml",
}
_HOST_HEADER_RE = re.compile(r"^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(?::\d{1,5})?$")
_ALLOWED_THUMB_MIMES = {"image/jpeg", "image/png", "image/webp"}
_STALE_PART_TTL_SECONDS = 86400.0


def _prune_stale_part_files(directory: Path, ttl_seconds: float = _STALE_PART_TTL_SECONDS) -> None:
    cutoff = time.time() - ttl_seconds
    try:
        with os.scandir(directory) as it:
            for entry in it:
                try:
                    if not entry.name.startswith(".") or ".noborders.part." not in entry.name:
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                        Path(entry.path).unlink(missing_ok=True)
                except OSError:
                    continue
    except OSError:
        pass


async def _read_json_dict(
    request: web.Request,
    *,
    required: tuple[str, ...] = (),
    allow_empty: bool = False,
) -> tuple[dict[str, Any] | None, web.Response | None]:
    if allow_empty:
        raw = await request.read()
        if not raw.strip():
            body: Any = {}
        else:
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                return None, web.json_response({"error": "invalid_json", "message": "Invalid JSON body"}, status=400)
    else:
        try:
            body = await request.json()
        except Exception:
            return None, web.json_response({"error": "invalid_json", "message": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return None, web.json_response({"error": "invalid_json", "message": "JSON object required"}, status=400)
    for key in required:
        if key not in body or body[key] is None:
            return None, web.json_response(
                {"error": "bad_request", "message": f"Missing required field: {key}"},
                status=400,
            )
    return body, None


def register_fs_routes(app: web.Application, hub: "MacHubServer") -> None:
    from ..server import PRINCIPAL_KEY, PROJECT_ROOT, WEB_STATIC_DIR

    async def handle_finder_mount(request: web.Request) -> web.Response:
        if not hub.bound_webdav_port:
            return web.json_response({"error": "webdav_disabled"}, status=400)
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        assert body is not None
        device_id = body.get("device_id", "")
        open_window = bool(body.get("open", True)) and hub._is_direct_loopback(request)
        if sys.platform not in {"darwin", "win32"} or not hub._is_direct_loopback(request):
            if device_id and device_id != "mac" and device_id not in hub.connected_peers:
                return web.json_response({"error": "peer_offline", "message": "Phone is not connected"}, status=404)
            suffix = f"{device_id}/" if device_id else ""
            webdav_url = f"http://{hub.config.webdav_host}:{hub.bound_webdav_port}/webdav/{suffix}"
            return web.json_response(
                {
                    "webdav_url": webdav_url,
                    "mounted_path": str(hub._mounted_finder_paths[device_id]) if device_id in hub._mounted_finder_paths else None,
                    "instructions": (
                        f"In Windows File Explorer connect to: {hub._win32_unc_for_webdav(webdav_url) or webdav_url}"
                        if sys.platform == "win32"
                        else f"In macOS Finder press Cmd+K and connect to: {webdav_url}"
                    ),
                }
            )
        res = await hub.mount_peer_in_finder(device_id, open_window=open_window)
        await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})
        return web.json_response(res)

    async def handle_finder_unmount(request: web.Request) -> web.Response:
        if not hub._is_direct_loopback(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        assert body is not None
        device_id = body.get("device_id", "")
        if device_id:
            await hub.unmount_peer_from_finder(device_id)
            await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})
        return web.json_response({"unmounted": True, "device_id": device_id})

    async def handle_finder_settings(request: web.Request) -> web.Response:
        if not hub._is_direct_loopback(request):
            return web.json_response({"error": "forbidden"}, status=403)
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response({"error": "forbidden"}, status=403)
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        assert body is not None
        if "auto_mount_finder" in body:
            hub.config.auto_mount_finder = bool(body["auto_mount_finder"])
            if hub.config.auto_mount_finder and hub.bound_webdav_port and sys.platform in {"darwin", "win32"}:
                for pid in list(hub.connected_peers.keys()):
                    hub._spawn_bg_task(hub._auto_mount_peer_task(pid))
        if "allow_permanent_delete" in body:
            hub.config.allow_permanent_delete = bool(body["allow_permanent_delete"])
            hub._save_hub_settings()
        settings_payload = {
            "auto_mount_finder": hub.config.auto_mount_finder,
            "allow_permanent_delete": bool(hub.config.allow_permanent_delete),
        }
        await hub._broadcast_browser_event("settings.changed", settings_payload, admin_only=True)
        return web.json_response(settings_payload)

    async def handle_media_token_mint(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid_json", "message": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "bad_request", "message": "JSON object required"}, status=400)

        side = str(body.get("side") or "").strip().lower()
        peer_id = str(body.get("peer_id") or "").strip()
        raw_path = str(body.get("path") or "").strip()
        if side not in {"mac", "peer"}:
            return web.json_response({"error": "bad_request", "message": "Invalid side"}, status=400)
        norm_path = normalize_vpath(raw_path)
        if not norm_path:
            return web.json_response({"error": "bad_request", "message": "Missing path"}, status=400)
        if side == "peer" and not peer_id:
            return web.json_response({"error": "bad_request", "message": "Missing peer_id"}, status=400)

        role = str(principal.get("role") or "")
        pid = str(principal.get("id") or "")
        if role == "peer":
            if side == "peer" and peer_id != pid:
                return web.json_response(
                    {"error": "forbidden", "message": "Access restricted to your paired device"},
                    status=403,
                )
            if side == "mac":
                store = hub._storage_for_request(request)
                await asyncio.to_thread(store.resolve, norm_path)

        try:
            ttl_raw = int(body.get("ttl_seconds", 300))
        except (TypeError, ValueError):
            ttl_raw = 300

        token, expires_at = hub.mint_media_token(
            role=role,
            principal_id=pid,
            principal_name=str(principal.get("name") or ""),
            side=side,
            peer_id=peer_id if side == "peer" else "",
            path=norm_path,
            ttl_seconds=ttl_raw,
        )
        return web.json_response({"media_token": token, "expires_at": expires_at})

    async def handle_mac_roots(request: web.Request) -> web.Response:
        store = hub._storage_for_request(request)
        roots = await asyncio.to_thread(store.list_roots_entries)
        return web.json_response({"roots": roots})

    async def handle_mac_roots_update(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin" or not hub._is_direct_loopback(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body, err = await _read_json_dict(request, allow_empty=True)
        if err is not None:
            return err
        assert body is not None
        action = str(body.get("action", "add")).lower()
        changed = False
        if action == "add":
            raw_path = str(body.get("path", "")).strip()
            if not raw_path:
                return web.json_response({"error": "bad_request", "message": "Missing folder path"}, status=400)
            target = Path(raw_path).expanduser().resolve()
            if not target.exists() or not target.is_dir():
                return web.json_response({"error": "not_found", "message": "Folder does not exist"}, status=404)
            existing = next((r for r in hub.config.roots if r.path.resolve() == target), None)
            if existing is None:
                name = str(body.get("name") or target.name or "Shared").strip()
                base_id = "custom_" + ("".join(c.lower() if c.isalnum() else "_" for c in name).strip("_") or "folder")
                rid = base_id
                idx = 2
                used_ids = {r.id for r in hub.config.roots}
                while rid in used_ids:
                    rid = f"{base_id}_{idx}"
                    idx += 1
                hub.config.roots.append(RootSpec(id=rid, name=name, path=target))
                hub.storage.set_roots(hub.config.roots)
                changed = True
        elif action == "remove":
            rid = str(body.get("id", "")).strip()
            if not rid:
                return web.json_response({"error": "bad_request", "message": "Missing root id"}, status=400)
            if len(hub.config.roots) <= 1:
                return web.json_response({"error": "bad_request", "message": "At least one shared folder must remain"}, status=400)
            hub.config.roots = [r for r in hub.config.roots if r.id != rid]
            hub.storage.set_roots(hub.config.roots)
            changed = True
        else:
            return web.json_response({"error": "bad_request", "message": "Invalid action"}, status=400)

        if changed:
            hub._save_hub_settings()

        roots = await asyncio.to_thread(hub.storage.list_roots_entries)
        await hub._broadcast_browser_event("roots.changed", {"roots": roots}, admin_only=True)
        return web.json_response({"roots": roots})

    async def handle_mac_list(request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        hidden = request.query.get("hidden", "0") in {"1", "true", "yes"}
        store = hub._storage_for_request(request)
        data = await asyncio.to_thread(store.list_dir, vpath, hidden)
        return web.json_response(data)

    async def handle_mac_stat(request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        store = hub._storage_for_request(request)
        data = await asyncio.to_thread(store.stat, vpath)
        return web.json_response(data)

    async def handle_mac_search(request: web.Request) -> web.Response:
        q = request.query.get("q", "")
        root = request.query.get("root", "")
        store = hub._storage_for_request(request)
        entries = await asyncio.to_thread(store.search, q, root, 120)
        return web.json_response({"entries": entries})

    async def handle_mac_download(request: web.Request) -> web.StreamResponse:
        vpath = request.query.get("path", "")
        store = hub._storage_for_request(request)
        res = await asyncio.to_thread(store.resolve, vpath)
        def _stat_download():
            if not res.real_path.exists() or res.real_path.is_dir():
                return None
            return res.real_path.stat().st_size

        total = await asyncio.to_thread(_stat_download)
        if total is None:
            return web.json_response({"error": "not_found"}, status=404)
        mime, _ = mimetypes.guess_type(res.real_path.name)
        mime = mime or "application/octet-stream"
        base_mime = mime.split(";", 1)[0].strip().lower()
        is_active_mime = base_mime in _ACTIVE_MIME_TYPES
        as_download = request.query.get("download", "0") in {"1", "true"}
        disp = "attachment" if (as_download or is_active_mime) else "inline"
        filename_q = urllib.parse.quote(res.real_path.name)

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": f"{disp}; filename*=UTF-8''{filename_q}",
        }
        if is_active_mime:
            headers["Content-Security-Policy"] = "sandbox"

        range_hdr = request.headers.get("Range")
        try:
            status, start, end, content_range = parse_http_byte_range(range_hdr, total)
        except ValueError:
            return web.Response(status=416, headers={"Content-Range": f"bytes */{total}"})
        if content_range:
            headers["Content-Range"] = content_range

        content_len = (end - start + 1) if total > 0 else 0
        headers["Content-Length"] = str(content_len)
        resp = web.StreamResponse(status=status, headers=headers)
        resp.content_type = mime
        await resp.prepare(request)

        it = None
        try:
            if total > 0:
                it = store.iter_file_range(vpath, start, end, chunk_size=DEFAULT_CHUNK_SIZE)
                while True:
                    chunk = await asyncio.to_thread(next, it, None)
                    if chunk is None:
                        break
                    await resp.write(chunk)
            await resp.write_eof()
        except (ClientConnectionResetError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            if it is not None:
                it.close()
        return resp

    async def _serve_mkv_hls_asset(
        request: web.Request,
        *,
        asset: str,
        cache_key: tuple[str, str, int, float],
        file_size: int,
        read_range,
        vpath: str,
    ) -> web.Response:
        try:
            index, init_mp4 = await hub._mkv_hls_cache.get_or_build(cache_key, file_size, read_range)
        except UnsupportedMkvError as exc:
            return web.json_response({"error": "unsupported_media", "message": str(exc)}, status=415)
        except (ConnectionError, TimeoutError, asyncio.TimeoutError) as exc:
            return web.json_response({"error": "upstream_unavailable", "message": str(exc)}, status=502)

        q_params: dict[str, str] = {"path": vpath}
        mtok = request.query.get("media_token")
        if mtok:
            q_params["media_token"] = mtok
        query_suffix = "?" + urllib.parse.urlencode(q_params)

        if asset == "playlist.m3u8":
            body = render_hls_playlist(index, query_suffix)
            return web.Response(
                text=body,
                content_type="application/vnd.apple.mpegurl",
                headers={"Cache-Control": "no-store"},
            )
        if asset == "init.mp4":
            return web.Response(
                body=init_mp4,
                content_type="video/mp4",
                headers={"Cache-Control": "private, max-age=300"},
            )
        m = re.fullmatch(r"seg_(\d+)\.m4s", asset)
        if not m:
            return web.json_response({"error": "not_found"}, status=404)
        seg_idx = int(m.group(1))
        if seg_idx < 0 or seg_idx >= len(index.segments):
            return web.json_response({"error": "not_found"}, status=404)
        seg = index.segments[seg_idx]
        try:
            raw = await read_range(seg.start_off, seg.end_off - seg.start_off)
            m4s = await asyncio.to_thread(build_media_segment_m4s, index, seg_idx, raw)
        except UnsupportedMkvError as exc:
            return web.json_response({"error": "unsupported_media", "message": str(exc)}, status=415)
        except (ConnectionError, TimeoutError, asyncio.TimeoutError) as exc:
            return web.json_response({"error": "upstream_unavailable", "message": str(exc)}, status=502)
        return web.Response(
            body=m4s,
            content_type="video/iso.segment",
            headers={"Cache-Control": "private, max-age=300"},
        )

    async def handle_mac_hls(request: web.Request) -> web.Response:
        asset = request.match_info["asset"]
        vpath = request.query.get("path", "")
        store = hub._storage_for_request(request)
        res = await asyncio.to_thread(store.resolve, vpath)
        def _stat_hls():
            if not res.real_path.exists() or res.real_path.is_dir():
                return None
            return res.real_path.stat()

        st = await asyncio.to_thread(_stat_hls)
        if st is None:
            return web.json_response({"error": "not_found"}, status=404)
        total = int(st.st_size)

        async def _read_local(start: int, length: int) -> bytes:
            end = min(total - 1, start + length - 1)
            if end < start or total <= 0:
                return b""

            def _do_read() -> bytes:
                with open(res.real_path, "rb") as fh:
                    fh.seek(start)
                    return fh.read(end - start + 1)

            return await asyncio.to_thread(_do_read)

        return await _serve_mkv_hls_asset(
            request,
            asset=asset,
            cache_key=("mac", vpath, total, float(st.st_mtime)),
            file_size=total,
            read_range=_read_local,
            vpath=vpath,
        )

    async def handle_peer_fs_hls(request: web.Request) -> web.Response:
        asset = request.match_info["asset"]
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        vpath = request.query.get("path", "")
        meta = await peer.rpc.call("fs.stat", {"path": vpath})
        if meta.get("is_dir"):
            return web.json_response({"error": "bad_request", "message": "Cannot stream a directory"}, status=400)
        total = int(meta.get("size") or 0)
        mtime = float(meta.get("mtime") or 0.0)

        async def _read_peer(start: int, length: int) -> bytes:
            end = min(total - 1, start + length - 1)
            if end < start or total <= 0:
                return b""
            gen = hub.stream_peer_file_range(peer.peer_id, vpath, start, end)
            buf = bytearray()
            try:
                async for chunk in gen:
                    buf.extend(chunk)
            finally:
                await gen.aclose()
            return bytes(buf)

        return await _serve_mkv_hls_asset(
            request,
            asset=asset,
            cache_key=(f"peer:{peer.peer_id}", vpath, total, mtime),
            file_size=total,
            read_range=_read_peer,
            vpath=vpath,
        )

    async def handle_mac_thumbnail(request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        raw_max = request.query.get("max_size", "360")
        try:
            max_size = max(120, min(1600, int(raw_max)))
        except ValueError:
            max_size = 360
        store = hub._storage_for_request(request)
        raw = await asyncio.to_thread(store.thumbnail, vpath, max_size)
        return web.Response(body=raw, content_type="image/jpeg")

    async def handle_mac_preview(request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        store = hub._storage_for_request(request)
        data = await asyncio.to_thread(store.preview_archive, vpath, 120)
        return web.json_response(data)

    async def handle_mac_read_text(request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        store = hub._storage_for_request(request)
        raw = await asyncio.to_thread(store.read_bytes, vpath, 5 * 1024 * 1024)
        return web.json_response({"path": vpath, "text": raw.decode("utf-8", errors="replace")})

    async def handle_mac_write_text(request: web.Request) -> web.Response:
        body, err = await _read_json_dict(request, required=("path", "text"))
        if err is not None:
            return err
        assert body is not None
        store = hub._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.write_bytes_atomic,
            str(body["path"]),
            str(body["text"]).encode("utf-8"),
        )
        return web.json_response(meta)

    async def handle_mac_upload_status(request: web.Request) -> web.Response:
        target_dir = normalize_vpath(request.query.get("dir", ""))
        raw_name = request.query.get("name", "")
        if not target_dir or not raw_name:
            return web.json_response({"offset": 0})
        try:
            total_size = int(request.query.get("size", "-1"))
        except ValueError:
            return web.json_response({"error": "bad_request", "message": "Invalid size"}, status=400)
        if total_size < 0:
            return web.json_response({"offset": 0})
        rel_name = normalize_vpath(raw_name)
        if not rel_name:
            return web.json_response({"offset": 0})
        dest_vpath = f"{target_dir}/{rel_name}"
        store = hub._storage_for_request(request)
        res = await asyncio.to_thread(store.resolve, dest_vpath, require_writable=True)
        part_path = hub._resumable_part_path(res.real_path, res.vpath, total_size)

        def _check_part_offset() -> int:
            if not part_path.is_file():
                return 0
            sz = part_path.stat().st_size
            if 0 < sz <= total_size:
                return sz
            if sz > total_size:
                part_path.unlink(missing_ok=True)
            return 0

        offset = await asyncio.to_thread(_check_part_offset)
        return web.json_response({"offset": offset, "total_size": total_size})

    async def handle_mac_upload(request: web.Request) -> web.Response:
        target_dir = normalize_vpath(request.query.get("dir", ""))
        if not target_dir:
            return web.json_response({"error": "bad_request", "message": "Select a destination folder first"}, status=400)
        try:
            initial_start_offset = max(0, int(request.query.get("start_offset", "0")))
        except ValueError:
            return web.json_response({"error": "bad_request", "message": "Invalid start_offset"}, status=400)
        resumable = request.query.get("resumable", "0") in {"1", "true"}
        try:
            expected_total = int(request.query.get("total_size", "-1"))
        except ValueError:
            return web.json_response({"error": "bad_request", "message": "Invalid total_size"}, status=400)

        uploaded: list[dict[str, Any]] = []
        part_idx = 0
        store = hub._storage_for_request(request)
        async for dest_vpath, part in hub._iter_multipart_parts(request, target_dir):
            offset = initial_start_offset if part_idx == 0 else 0
            part_idx += 1
            res = await asyncio.to_thread(store.resolve, dest_vpath, require_writable=True)
            if not res.rel_parts:
                return web.json_response({"error": "bad_request", "message": "Cannot overwrite a root directory"}, status=400)

            def _prepare_target() -> bool:
                if res.real_path.exists() and res.real_path.is_dir():
                    return False
                res.real_path.parent.mkdir(parents=True, exist_ok=True)
                _prune_stale_part_files(res.real_path.parent)
                return True

            if not await asyncio.to_thread(_prepare_target):
                return web.json_response({"error": "conflict", "message": "Target path is a directory"}, status=409)
            use_resumable_part = resumable and expected_total >= 0 and part_idx == 1
            use_atomic_tmp = (offset == 0) and not use_resumable_part
            if use_resumable_part:
                write_path = hub._resumable_part_path(res.real_path, res.vpath, expected_total)
                if offset == 0:
                    mode = "wb"
                else:
                    def _stat_resumable() -> int | None:
                        if not write_path.exists():
                            return None
                        return write_path.stat().st_size

                    cur_sz = await asyncio.to_thread(_stat_resumable)
                    if cur_sz is None:
                        return web.json_response(
                            {"error": "part_missing", "message": "Upload staging file missing", "offset": 0},
                            status=409,
                        )
                    if offset > cur_sz:
                        return web.json_response(
                            {"error": "range_mismatch", "message": f"Expected offset <= {cur_sz}", "offset": cur_sz},
                            status=409,
                        )
                    mode = "r+b"
            elif use_atomic_tmp:
                write_path = res.real_path.parent / f".{res.real_path.name}.noborders.part.{uuid.uuid4().hex[:8]}"
                mode = "wb"
            else:
                write_path = res.real_path
                mode = "wb" if not await asyncio.to_thread(write_path.exists) else "r+b"

            fh = await asyncio.to_thread(write_path.open, mode)
            completed = False
            written_end = offset
            try:
                if offset > 0:
                    await asyncio.to_thread(fh.seek, offset)
                while True:
                    chunk = await part.read_chunk(DEFAULT_CHUNK_SIZE)
                    if not chunk:
                        break
                    await asyncio.to_thread(fh.write, chunk)
                    written_end += len(chunk)
                await asyncio.to_thread(fh.flush)
                await asyncio.to_thread(fh.close)
                fh = None
                if use_resumable_part:
                    if expected_total >= 0 and written_end < expected_total:
                        return web.json_response(
                            {
                                "error": "incomplete_upload",
                                "message": f"Incomplete upload ({written_end}/{expected_total})",
                                "saved_offset": written_end,
                                "expected_total": expected_total,
                            },
                            status=409,
                        )
                    if expected_total >= 0 and written_end > expected_total:
                        await asyncio.to_thread(write_path.unlink, missing_ok=True)
                        return web.json_response(
                            {"error": "size_mismatch", "message": "Uploaded bytes exceeded expected size"},
                            status=400,
                        )
                    await asyncio.to_thread(os.replace, write_path, res.real_path)
                elif use_atomic_tmp:
                    await asyncio.to_thread(os.replace, write_path, res.real_path)
                completed = True
            finally:
                if fh is not None:
                    await asyncio.to_thread(fh.close)
                if use_atomic_tmp and not completed:
                    await asyncio.to_thread(write_path.unlink, missing_ok=True)
            meta = await asyncio.to_thread(store.stat, res.vpath)
            uploaded.append(meta)
        return web.json_response({"uploaded": uploaded})

    async def handle_mac_mkdir(request: web.Request) -> web.Response:
        body, err = await _read_json_dict(request, required=("path",))
        if err is not None:
            return err
        assert body is not None
        store = hub._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.mkdir,
            str(body["path"]),
            bool(body.get("exist_ok", False)),
        )
        return web.json_response(meta)

    async def handle_mac_rename(request: web.Request) -> web.Response:
        body, err = await _read_json_dict(request, required=("path", "new_name"))
        if err is not None:
            return err
        assert body is not None
        store = hub._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.rename,
            str(body["path"]),
            str(body["new_name"]),
            bool(body.get("overwrite", False)),
        )
        return web.json_response(meta)

    async def handle_mac_move(request: web.Request) -> web.Response:
        body, err = await _read_json_dict(request, required=("src", "dst"))
        if err is not None:
            return err
        assert body is not None
        store = hub._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.move,
            str(body["src"]),
            str(body["dst"]),
            bool(body.get("overwrite", False)),
        )
        return web.json_response(meta)

    async def handle_mac_copy(request: web.Request) -> web.Response:
        body, err = await _read_json_dict(request, required=("src", "dst"))
        if err is not None:
            return err
        assert body is not None
        store = hub._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.copy,
            str(body["src"]),
            str(body["dst"]),
            bool(body.get("overwrite", False)),
        )
        return web.json_response(meta)

    async def handle_mac_delete(request: web.Request) -> web.Response:
        body, err = await _read_json_dict(request, required=("path",))
        if err is not None:
            return err
        assert body is not None
        to_trash = bool(body.get("to_trash", True))
        if not to_trash and not hub.config.allow_permanent_delete:
            to_trash = True
        store = hub._storage_for_request(request)
        res = await asyncio.to_thread(store.delete, str(body["path"]), to_trash)
        return web.json_response(res)

    async def handle_mac_zip(request: web.Request) -> web.StreamResponse:
        body, err = await _read_json_dict(request)
        if err is not None:
            return err
        assert body is not None
        paths = body.get("paths") or []
        if not paths or not isinstance(paths, list):
            return web.json_response({"error": "bad_request", "message": "No paths selected"}, status=400)
        store = hub._storage_for_request(request)
        tmp_path = await asyncio.to_thread(store.build_zip_tempfile, paths)
        resp = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "application/zip",
                "Content-Disposition": 'attachment; filename="noborders-bundle.zip"',
            },
        )
        prepared = False
        it = None
        try:
            resp.content_length = await asyncio.to_thread(lambda: tmp_path.stat().st_size)
            await resp.prepare(request)
            prepared = True
            it = hub.storage.iter_temp_file_chunks(tmp_path)
            while True:
                chunk = await asyncio.to_thread(next, it, None)
                if chunk is None:
                    break
                await resp.write(chunk)
            await resp.write_eof()
        except Exception:
            if not prepared:
                raise
        finally:
            if it is not None:
                it.close()
            await asyncio.to_thread(tmp_path.unlink, missing_ok=True)
        return resp

    async def handle_peer_stream_upload(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        stream_id = request.match_info["stream_id"]
        stream = hub._pending_streams.get(stream_id)
        if stream is None:
            return web.json_response({"error": "stream_not_found"}, status=404)
        if principal.get("role") != "peer" or not secrets.compare_digest(principal.get("id", ""), stream.peer_id):
            return web.json_response({"error": "forbidden"}, status=403)
        if stream.started:
            return web.json_response({"error": "stream_already_started"}, status=409)
        stream.started = True

        completed = False
        try:
            async for chunk in request.content.iter_chunked(262144):
                if stream.aborted:
                    return web.Response(status=499)
                if not chunk:
                    continue
                stream.received_bytes += len(chunk)
                if stream.expected_bytes >= 0 and stream.received_bytes > stream.expected_bytes:
                    stream.aborted = True
                    err = ConnectionError(
                        f"Binary stream exceeded expected size ({stream.received_bytes}/{stream.expected_bytes})"
                    )
                    if stream.queue.full():
                        try:
                            stream.queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        stream.queue.put_nowait(err)
                    except asyncio.QueueFull:
                        pass
                    return web.json_response(
                        {"error": "size_mismatch", "message": "Stream exceeded expected_bytes"},
                        status=400,
                    )
                while not stream.aborted:
                    try:
                        await asyncio.wait_for(stream.queue.put(chunk), timeout=2.0)
                        break
                    except asyncio.TimeoutError:
                        continue
            if stream.expected_bytes >= 0 and stream.received_bytes < stream.expected_bytes:
                raise ConnectionError(
                    f"Short binary stream ({stream.received_bytes}/{stream.expected_bytes})"
                )
            completed = True
            return web.json_response({"ok": True, "bytes": stream.received_bytes})
        except (ClientConnectionResetError, ConnectionResetError, BrokenPipeError, ConnectionError) as exc:
            if not stream.aborted:
                try:
                    stream.queue.put_nowait(ConnectionError(str(exc) or "Binary stream interrupted"))
                except asyncio.QueueFull:
                    pass
            return web.json_response({"error": "stream_interrupted"}, status=499)
        except Exception as exc:
            if not stream.aborted:
                try:
                    stream.queue.put_nowait(ConnectionError(str(exc)))
                except asyncio.QueueFull:
                    pass
            return web.json_response({"error": "stream_failed", "message": str(exc)}, status=500)
        finally:
            if completed and not stream.aborted:
                while not stream.aborted:
                    try:
                        await asyncio.wait_for(stream.queue.put(None), timeout=2.0)
                        break
                    except asyncio.TimeoutError:
                        continue

    async def handle_peer_fs_list(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        data = await peer.rpc.call(
            "fs.list",
            {
                "path": request.query.get("path", ""),
                "include_hidden": request.query.get("hidden", "0") in {"1", "true"},
            },
        )
        return web.json_response(data)

    async def handle_peer_fs_stat(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        data = await peer.rpc.call("fs.stat", {"path": request.query.get("path", "")})
        return web.json_response(data)

    async def handle_peer_fs_search(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        data = await peer.rpc.call(
            "fs.search",
            {"query": request.query.get("q", ""), "root": request.query.get("root", "")},
        )
        return web.json_response(data)

    async def handle_peer_fs_download(request: web.Request) -> web.StreamResponse:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        vpath = request.query.get("path", "")
        meta = await peer.rpc.call("fs.stat", {"path": vpath})
        if meta.get("is_dir"):
            return web.json_response({"error": "bad_request", "message": "Cannot download a directory directly"}, status=400)
        total = int(meta.get("size") or 0)
        mime = meta.get("mime") or "application/octet-stream"
        base_mime = mime.split(";", 1)[0].strip().lower()
        is_active_mime = base_mime in _ACTIVE_MIME_TYPES
        as_download = request.query.get("download", "0") in {"1", "true"}
        disp = "attachment" if (as_download or is_active_mime) else "inline"
        filename_q = urllib.parse.quote(meta.get("name", "file"))

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": f"{disp}; filename*=UTF-8''{filename_q}",
        }
        if is_active_mime:
            headers["Content-Security-Policy"] = "sandbox"
        range_hdr = request.headers.get("Range")
        try:
            status, start, end, content_range = parse_http_byte_range(range_hdr, total)
        except ValueError:
            return web.Response(status=416, headers={"Content-Range": f"bytes */{total}"})
        if content_range:
            headers["Content-Range"] = content_range

        headers["Content-Length"] = str((end - start + 1) if total > 0 else 0)
        resp = web.StreamResponse(status=status, headers=headers)
        resp.content_type = mime
        await resp.prepare(request)

        gen = None
        try:
            if total > 0:
                gen = hub.stream_peer_file_range(peer.peer_id, vpath, start, end)
                async for chunk in gen:
                    await resp.write(chunk)
            await resp.write_eof()
        except (ClientConnectionResetError, ConnectionResetError, BrokenPipeError, ConnectionError):
            pass
        finally:
            if gen is not None:
                await gen.aclose()
        return resp

    async def handle_peer_fs_thumbnail(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        res = await peer.rpc.call(
            "fs.thumbnail",
            {"path": request.query.get("path", ""), "max_size": 360},
        )
        raw = base64.b64decode(res["data_b64"].encode("ascii"))
        raw_mime = str(res.get("mime") or "image/jpeg").split(";", 1)[0].strip().lower()
        safe_mime = raw_mime if raw_mime in _ALLOWED_THUMB_MIMES else "image/jpeg"
        return web.Response(body=raw, content_type=safe_mime)

    async def handle_peer_fs_text(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        data = await peer.rpc.call("fs.read_text", {"path": request.query.get("path", "")})
        return web.json_response(data)

    async def handle_peer_fs_write_text(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        body, err = await _read_json_dict(request, required=("path", "text"))
        if err is not None:
            return err
        assert body is not None
        data = await peer.rpc.call("fs.write_text", {"path": body["path"], "text": body["text"]})
        return web.json_response(data)

    async def handle_peer_fs_upload(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        target_dir = normalize_vpath(request.query.get("dir", ""))
        if not target_dir:
            return web.json_response({"error": "bad_request", "message": "Select destination folder first"}, status=400)
        uploaded: list[dict[str, Any]] = []
        async for dest_vpath, part in hub._iter_multipart_parts(request, target_dir):
            async def _part_chunks(p=part):
                while True:
                    chunk = await p.read_chunk(DEFAULT_CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk

            meta = await write_remote_file_stream(peer.rpc, dest_vpath, _part_chunks())
            uploaded.append(meta)
        return web.json_response({"uploaded": uploaded})

    async def handle_peer_fs_mkdir(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        body, err = await _read_json_dict(request, required=("path",))
        if err is not None:
            return err
        assert body is not None
        data = await peer.rpc.call("fs.mkdir", body)
        return web.json_response(data)

    async def handle_peer_fs_rename(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        body, err = await _read_json_dict(request, required=("path", "new_name"))
        if err is not None:
            return err
        assert body is not None
        data = await peer.rpc.call("fs.rename", body)
        return web.json_response(data)

    async def handle_peer_fs_move(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        body, err = await _read_json_dict(request, required=("src", "dst"))
        if err is not None:
            return err
        assert body is not None
        data = await peer.rpc.call("fs.move", body)
        return web.json_response(data)

    async def handle_peer_fs_copy(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        body, err = await _read_json_dict(request, required=("src", "dst"))
        if err is not None:
            return err
        assert body is not None
        data = await peer.rpc.call("fs.copy", body)
        return web.json_response(data)

    async def handle_peer_fs_delete(request: web.Request) -> web.Response:
        peer = hub._require_connected_peer(request.match_info["peer_id"])
        body, err = await _read_json_dict(request, required=("path",))
        if err is not None:
            return err
        assert body is not None
        to_trash = bool(body.get("to_trash", True))
        if not to_trash and not hub.config.allow_permanent_delete:
            to_trash = True
        data = await peer.rpc.call("fs.delete", {**body, "to_trash": to_trash})
        return web.json_response(data)

    async def handle_transfer(request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        mac_storage = hub._storage_for_request(request)
        body, err = await _read_json_dict(request, required=("src_device", "dst_device", "dst_dir"))
        if err is not None:
            return err
        assert body is not None
        src_device = str(body["src_device"])
        src_paths = body.get("src_paths") or ([body["src_path"]] if body.get("src_path") else [])
        dst_device = str(body["dst_device"])
        dst_dir = normalize_vpath(str(body["dst_dir"]))
        move_mode = bool(body.get("move", False))

        if principal.get("role") == "peer":
            pid = principal.get("id", "")
            if src_device not in {"mac", pid} or dst_device not in {"mac", pid}:
                return web.json_response(
                    {"error": "forbidden", "message": "Transfer restricted to your paired device and host"},
                    status=403,
                )
            if hub._is_peer_readonly(pid) and (dst_device == "mac" or (move_mode and src_device == "mac")):
                return web.json_response(
                    {"error": "forbidden", "message": "This device has view-only access"},
                    status=403,
                )

        if not src_paths or not dst_dir:
            return web.json_response({"error": "bad_request", "message": "Missing src_paths or dst_dir"}, status=400)

        transfer_id = uuid.uuid4().hex[:10]
        transferred: list[str] = []
        for sp in src_paths:
            created = await hub._transfer_recursive(
                src_device, sp, dst_device, dst_dir, transfer_id, mac_storage=mac_storage
            )
            transferred.extend(created)
            if move_mode:
                await hub._delete_device(src_device, sp, mac_storage=mac_storage)

        return web.json_response(
            {"transfer_id": transfer_id, "transferred": transferred, "moved": move_mode}
        )

    async def handle_download_apk(request: web.Request) -> web.StreamResponse:
        apk = await asyncio.to_thread(hub._apk_path)
        if apk is None:
            return web.json_response(
                {"error": "apk_not_built", "message": "NoBorders.apk has not been built yet."},
                status=404,
            )
        return web.FileResponse(
            apk,
            headers={
                "Content-Type": "application/vnd.android.package-archive",
                "Content-Disposition": 'attachment; filename="NoBorders.apk"',
            },
        )

    def _build_setup_tarball_bytes() -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            pyproject = PROJECT_ROOT / "pyproject.toml"
            if pyproject.is_file() and not pyproject.is_symlink():
                tf.add(pyproject, arcname="pyproject.toml")
            pkg_init = PROJECT_ROOT / "noborders" / "__init__.py"
            if pkg_init.is_file() and not pkg_init.is_symlink():
                tf.add(pkg_init, arcname="noborders/__init__.py")
            for subdir in ("core", "phone"):
                sub_root = PROJECT_ROOT / "noborders" / subdir
                if not sub_root.is_dir():
                    continue
                for item in sorted(sub_root.rglob("*")):
                    if not item.is_file() or item.is_symlink():
                        continue
                    rel = item.relative_to(PROJECT_ROOT)
                    parts = rel.parts
                    if "__pycache__" in parts or item.suffix == ".pyc" or any(p.startswith(".") for p in parts):
                        continue
                    tf.add(item, arcname=rel.as_posix())
        return buf.getvalue()

    async def handle_setup_tarball(request: web.Request) -> web.Response:
        tar_bytes = await asyncio.to_thread(_build_setup_tarball_bytes)
        return web.Response(
            body=tar_bytes,
            content_type="application/gzip",
            headers={"Content-Disposition": 'attachment; filename="noborders.tar.gz"'},
        )

    async def handle_setup_termux_sh(request: web.Request) -> web.Response:
        scheme = "https" if request.secure else "http"
        raw_host = (request.host or f"127.0.0.1:{hub.bound_port}").strip()
        if not _HOST_HEADER_RE.fullmatch(raw_host):
            return web.json_response({"error": "bad_request", "message": "Invalid host header"}, status=400)
        base_url = f"{scheme}://{raw_host}"
        pin = request.query.get("pin", "").strip()
        if pin and not re.fullmatch(r"\d{6}", pin):
            return web.json_response({"error": "bad_request", "message": "PIN must be exactly 6 digits"}, status=400)
        relay_url = hub._effective_relay_url()
        relay_flag = (
            f"--relay {shlex.quote(relay_url)} --mac-id {shlex.quote(hub.identity.device_id)} "
            if relay_url
            else ""
        )
        pin_line = f'PIN="{shlex.quote(pin)}"' if pin else 'read -rp "Enter 6-digit PIN shown on your Mac: " PIN'
        tar_url_q = shlex.quote(f"{base_url}/setup/noborders.tar.gz")
        base_url_q = shlex.quote(base_url)
        script = f"""#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
echo "=== NoBorders Android Storage Agent Setup ==="
pkg update -y
pkg install -y python libjpeg-turbo zlib openssl termux-api curl tar
termux-setup-storage || true
mkdir -p "$HOME/noborders-agent"
cd "$HOME/noborders-agent"
curl -fsSL {tar_url_q} -o noborders.tar.gz
tar -xzf noborders.tar.gz
python3 -m pip install --upgrade pip
python3 -m pip install aiohttp cryptography pillow qrcode
{pin_line}
exec python3 -m noborders.phone.agent --name "$(getprop ro.product.model || echo Android)" --mac-url {base_url_q} {relay_flag}--pin "$PIN"
"""
        return web.Response(text=script, content_type="text/plain")

    _WEB_NO_CACHE_EXTS = {".html", ".js", ".mjs", ".css", ".json"}

    async def handle_index(request: web.Request) -> web.StreamResponse:
        active_dir = hub.active_web_dir()
        index_path = active_dir / "index.html"
        if not index_path.is_file():
            index_path = WEB_STATIC_DIR / "index.html"
        if not index_path.is_file():
            return web.Response(text="NoBorders Web UI not built yet.", content_type="text/plain")
        resp = web.FileResponse(index_path)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    def _resolve_static_file(base_dir: Path, rel_tail: str) -> Path | None:
        parts = [p for p in rel_tail.replace("\\", "/").split("/") if p]
        if not parts or any(p in {".", ".."} or p.startswith(".") for p in parts):
            return None
        root = base_dir.resolve()
        candidate = (root / "/".join(parts)).resolve()
        if candidate != root and root not in candidate.parents:
            return None
        if not candidate.is_file() or candidate.is_symlink():
            return None
        return candidate

    async def handle_static(request: web.Request) -> web.StreamResponse:
        tail = request.match_info.get("tail", "")
        active_dir = hub.active_web_dir()
        target = _resolve_static_file(active_dir, tail)
        if target is None and active_dir != WEB_STATIC_DIR:
            target = _resolve_static_file(WEB_STATIC_DIR, tail)
        if target is None:
            raise web.HTTPNotFound()
        resp = web.FileResponse(target)
        if target.suffix.lower() in _WEB_NO_CACHE_EXTS:
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    async def handle_manifest(request: web.Request) -> web.Response:
        manifest = {
            "name": f"NoBorders · {hub.identity.device_name}",
            "short_name": "NoBorders",
            "start_url": ".",
            "display": "standalone",
            "background_color": "#110F0D",
            "theme_color": "#7D4E2D",
            "icons": [
                {
                    "src": "static/icons/icon-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any",
                },
                {
                    "src": "static/icons/icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any",
                },
            ],
        }
        return web.json_response(manifest)

    async def handle_favicon(request: web.Request) -> web.Response:
        return web.Response(status=204)

    app.router.add_post("/api/finder/mount", handle_finder_mount)
    app.router.add_post("/api/finder/unmount", handle_finder_unmount)
    app.router.add_post("/api/finder/settings", handle_finder_settings)
    app.router.add_post("/api/host/settings", handle_finder_settings)
    app.router.add_post("/api/media/token", handle_media_token_mint)

    app.router.add_get("/api/mac/fs/roots", handle_mac_roots)
    app.router.add_post("/api/mac/roots", handle_mac_roots_update)
    app.router.add_get("/api/mac/fs/list", handle_mac_list)
    app.router.add_get("/api/mac/fs/stat", handle_mac_stat)
    app.router.add_get("/api/mac/fs/search", handle_mac_search)
    app.router.add_get("/api/mac/fs/download", handle_mac_download)
    app.router.add_get("/api/mac/fs/hls/{asset}", handle_mac_hls)
    app.router.add_get("/api/mac/fs/thumbnail", handle_mac_thumbnail)
    app.router.add_get("/api/mac/fs/preview", handle_mac_preview)
    app.router.add_get("/api/mac/fs/text", handle_mac_read_text)
    app.router.add_put("/api/mac/fs/text", handle_mac_write_text)
    app.router.add_post("/api/mac/fs/upload", handle_mac_upload)
    app.router.add_get("/api/mac/fs/upload/status", handle_mac_upload_status)
    app.router.add_post("/api/stream/{stream_id}", handle_peer_stream_upload)
    app.router.add_post("/api/mac/fs/mkdir", handle_mac_mkdir)
    app.router.add_post("/api/mac/fs/rename", handle_mac_rename)
    app.router.add_post("/api/mac/fs/move", handle_mac_move)
    app.router.add_post("/api/mac/fs/copy", handle_mac_copy)
    app.router.add_post("/api/mac/fs/delete", handle_mac_delete)
    app.router.add_post("/api/mac/fs/zip", handle_mac_zip)

    app.router.add_get("/api/peers/{peer_id}/fs/list", handle_peer_fs_list)
    app.router.add_get("/api/peers/{peer_id}/fs/stat", handle_peer_fs_stat)
    app.router.add_get("/api/peers/{peer_id}/fs/search", handle_peer_fs_search)
    app.router.add_get("/api/peers/{peer_id}/fs/download", handle_peer_fs_download)
    app.router.add_get("/api/peers/{peer_id}/fs/hls/{asset}", handle_peer_fs_hls)
    app.router.add_get("/api/peers/{peer_id}/fs/thumbnail", handle_peer_fs_thumbnail)
    app.router.add_get("/api/peers/{peer_id}/fs/text", handle_peer_fs_text)
    app.router.add_put("/api/peers/{peer_id}/fs/text", handle_peer_fs_write_text)
    app.router.add_post("/api/peers/{peer_id}/fs/upload", handle_peer_fs_upload)
    app.router.add_post("/api/peers/{peer_id}/fs/mkdir", handle_peer_fs_mkdir)
    app.router.add_post("/api/peers/{peer_id}/fs/rename", handle_peer_fs_rename)
    app.router.add_post("/api/peers/{peer_id}/fs/move", handle_peer_fs_move)
    app.router.add_post("/api/peers/{peer_id}/fs/copy", handle_peer_fs_copy)
    app.router.add_post("/api/peers/{peer_id}/fs/delete", handle_peer_fs_delete)

    app.router.add_post("/api/transfer", handle_transfer)

    app.router.add_get("/download/NoBorders.apk", handle_download_apk)
    app.router.add_get("/setup/termux.sh", handle_setup_termux_sh)
    app.router.add_get("/setup/noborders.tar.gz", handle_setup_tarball)
    app.router.add_get("/", handle_index)
    app.router.add_get("/manifest.json", handle_manifest)
    app.router.add_get("/favicon.ico", handle_favicon)
    if WEB_STATIC_DIR.exists():
        app.router.add_get("/static/{tail:.*}", handle_static)

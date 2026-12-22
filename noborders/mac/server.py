"""Unified NoBorders Mac Hub server (REST, WebSockets, TLS, Discovery, WebDAV, Relay)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import qrcode
import qrcode.image.svg
from aiohttp import ClientConnectionResetError, web

from .. import __version__
from ..core.config import MacConfig
from ..core.crypto import cert_sha256_fingerprint, ensure_local_tls_cert
from ..core.discovery import BonjourAdvertiser, UdpDiscoveryResponder, get_local_ipv4_interfaces
from ..core.identity import DeviceIdentity, PairedPeer, PairStore, _UNSET
from ..core.mkv_hls import (
    MkvHlsCache,
    UnsupportedMkvError,
    build_media_segment_m4s,
    render_hls_playlist,
)
from ..core.rpc import (
    DEFAULT_CHUNK_SIZE,
    RpcError,
    RpcPeer,
    register_storage_handlers,
    stream_remote_file_range,
    write_remote_file_stream,
)
from ..core.storage import (
    AccessPolicy,
    LocalStorageProvider,
    ScopedStorageProvider,
    StorageError,
    normalize_vpath,
    parse_http_byte_range,
)
from ..core.updater import (
    current_platform_key,
    download_verified_asset,
    fetch_latest_release,
    is_newer_version,
)
from .clipboard import ClipboardEntry, ClipboardManager
from .relay_client import RelayTunnelClient, RelayTunnelTransport
from .webdav import WebDAVBridge

_MEIPASS = getattr(sys, "_MEIPASS", None)
WEB_STATIC_DIR = (
    Path(_MEIPASS) / "noborders" / "web"
    if _MEIPASS and (Path(_MEIPASS) / "noborders" / "web").exists()
    else Path(__file__).resolve().parent.parent / "web"
)
PRINCIPAL_KEY: web.RequestKey[dict[str, Any]] = web.RequestKey("principal", dict)


@dataclass
class _PendingStream:
    peer_id: str
    queue: asyncio.Queue[bytes | BaseException | None]
    expected_bytes: int
    received_bytes: int = 0
    started: bool = False
    aborted: bool = False


@dataclass
class ConnectedPhonePeer:
    peer_id: str
    name: str
    platform: str
    transport: str
    rpc: RpcPeer
    connected_at: float = field(default_factory=time.time)
    device_info: dict[str, Any] = field(default_factory=dict)
    close_fn: Optional[Callable[[], Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "peer_id": self.peer_id,
            "name": self.name,
            "platform": self.platform,
            "transport": self.transport,
            "connected": True,
            "connected_at": self.connected_at,
            "device_info": self.device_info,
        }


class MacHubServer:
    """Central Mac Hub managing Mac storage, connected phone peers, clipboard, WebDAV & relay."""

    def __init__(self, config: Optional[MacConfig] = None) -> None:
        self.config = config or MacConfig()
        self.config.state_dir.mkdir(parents=True, exist_ok=True)
        self.identity = DeviceIdentity.load_or_create(
            self.config.state_dir,
            device_name=self.config.device_name,
            platform="windows" if sys.platform == "win32" else ("macos" if sys.platform == "darwin" else sys.platform),
        )
        self.pair_store = PairStore(self.config.state_dir, self.identity)
        self.storage = LocalStorageProvider(self.config.roots)
        self.clipboard = ClipboardManager(
            local_device_id=self.identity.device_id,
            local_device_name=self.identity.device_name,
            sync_system=self.config.enable_clipboard_sync,
            on_change=self._on_clipboard_change,
        )

        self._local_admin_token = secrets.token_urlsafe(32)
        self._internal_relay_secret = secrets.token_urlsafe(24)

        self.connected_peers: dict[str, ConnectedPhonePeer] = {}
        self._relay_sessions: dict[str, tuple[RelayTunnelTransport, RpcPeer, Optional[str]]] = {}
        self._browser_clients: set[web.WebSocketResponse] = set()
        self._active_challenge = self.pair_store.create_pairing_challenge(ttl_seconds=600)
        self._mounted_finder_paths: dict[str, Path] = {}
        self._finder_opened_once: set[str] = set()
        self._finder_unmount_tasks: dict[str, asyncio.Task[None]] = {}
        self._last_mount_errors: dict[str, str] = {}
        self._finder_mount_lock = asyncio.Lock()
        self._mount_status_cache: tuple[float, dict[str, str]] = (0.0, {})
        self._pending_streams: dict[str, _PendingStream] = {}
        self._mkv_hls_cache = MkvHlsCache(max_entries=16)
        self.tls_cert_sha256: Optional[str] = None

        self.webdav_bridge = WebDAVBridge(
            mac_storage=self.storage,
            get_peer=lambda pid: self.connected_peers.get(pid),
            list_peers=lambda: list(self.connected_peers.values()),
            stream_peer_range=self.stream_peer_file_range,
            wait_for_peer=self._wait_for_peer,
        )

        self.app = self._build_app()
        self.webdav_app = self._build_webdav_app()
        self._update_cache: Optional[dict[str, Any]] = None
        self._update_cache_ts: float = 0.0
        self._runner: Optional[web.AppRunner] = None
        self._tls_runner: Optional[web.AppRunner] = None
        self._webdav_runner: Optional[web.AppRunner] = None
        self._http_site: Optional[web.TCPSite] = None
        self._tls_site: Optional[web.TCPSite] = None
        self._webdav_site: Optional[web.TCPSite] = None
        self._bonjour: Optional[BonjourAdvertiser] = None
        self._udp_discovery: Optional[UdpDiscoveryResponder] = None
        self.relay_client: Optional[RelayTunnelClient] = None

        self.bound_port: int = self.config.port
        self.bound_tls_port: Optional[int] = None
        self.bound_webdav_port: Optional[int] = None

    async def start(self) -> None:
        await self.clipboard.start()

        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._http_site = web.TCPSite(self._runner, self.config.host, self.config.port)
        await self._http_site.start()
        self.bound_port = self._site_port(self._http_site, self.config.port)

        if self.config.enable_tls and self.config.tls_port >= 0:
            try:
                ips = [iface.ip for iface in get_local_ipv4_interfaces()]
                cert_path, key_path = ensure_local_tls_cert(
                    self.config.state_dir / "certs",
                    extra_ips=ips,
                    hostname=f"{self.identity.device_name}.local",
                )
                self.tls_cert_sha256 = cert_sha256_fingerprint(cert_path)
                ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
                ssl_ctx.load_cert_chain(str(cert_path), str(key_path))
                self._tls_runner = web.AppRunner(self.app)
                await self._tls_runner.setup()
                self._tls_site = web.TCPSite(
                    self._tls_runner,
                    self.config.host,
                    self.config.tls_port,
                    ssl_context=ssl_ctx,
                )
                await self._tls_site.start()
                self.bound_tls_port = self._site_port(self._tls_site, self.config.tls_port)
            except Exception:
                self.bound_tls_port = None
                self.tls_cert_sha256 = None

        if self.config.enable_webdav:
            self._webdav_runner = web.AppRunner(self.webdav_app)
            await self._webdav_runner.setup()
            self._webdav_site = web.TCPSite(
                self._webdav_runner,
                self.config.webdav_host,
                self.config.webdav_port,
            )
            await self._webdav_site.start()
            self.bound_webdav_port = self._site_port(self._webdav_site, self.config.webdav_port)
            if self.config.auto_mount_finder and self.bound_webdav_port:
                if sys.platform == "darwin":
                    await asyncio.to_thread(self._cleanup_stale_finder_mounts_sync, self.config.finder_drives_dir)
                elif sys.platform == "win32":
                    await asyncio.to_thread(self._cleanup_stale_windows_mounts_sync, self.bound_webdav_port)

        if self.config.enable_bonjour:
            self._bonjour = BonjourAdvertiser(
                service_name=f"NoBorders-{self.identity.device_name}",
                port=self.bound_port,
                txt_records={
                    "id": self.identity.device_id,
                    "v": "1",
                    "tls": str(self.bound_tls_port or 0),
                    "fp": (self.tls_cert_sha256 or "")[:16],
                },
            )
            self._bonjour.start()

        if self.config.discovery_port > 0:
            self._udp_discovery = UdpDiscoveryResponder(
                self.config.discovery_port,
                self._discovery_beacon_payload,
            )
            await self._udp_discovery.start()

        if self.config.relay_url:
            self.relay_client = RelayTunnelClient(
                relay_url=self.config.relay_url,
                identity=self.identity,
                local_http_port=self.bound_port,
                internal_relay_secret=self._internal_relay_secret,
                on_peer_session_open=self._on_relay_peer_open,
                on_peer_session_frame=self._on_relay_peer_frame,
                on_peer_session_close=self._on_relay_peer_close,
                on_pair_code_request=self._on_relay_pair_lookup,
                on_status_change=self._on_relay_status_change,
            )
            await self.relay_client.start()

    async def stop(self) -> None:
        if self.relay_client is not None:
            await self.relay_client.stop()
        if self._udp_discovery is not None:
            self._udp_discovery.stop()
        if self._bonjour is not None:
            self._bonjour.stop()

        for bws in list(self._browser_clients):
            await bws.close()
        self._browser_clients.clear()

        for task in list(self._finder_unmount_tasks.values()):
            task.cancel()
        self._finder_unmount_tasks.clear()
        for pid in list(self._mounted_finder_paths.keys()):
            await self.unmount_peer_from_finder(pid)

        for peer in list(self.connected_peers.values()):
            peer.rpc.close()
        self.connected_peers.clear()

        await self.clipboard.stop()

        if self._webdav_runner is not None:
            await self._webdav_runner.cleanup()
        if self._tls_runner is not None:
            await self._tls_runner.cleanup()
        if self._runner is not None:
            await self._runner.cleanup()

    @staticmethod
    def _site_port(site: web.TCPSite, fallback: int) -> int:
        srv = getattr(site, "_server", None)
        if srv and getattr(srv, "sockets", None):
            return srv.sockets[0].getsockname()[1]
        return fallback

    def _build_webdav_app(self) -> web.Application:
        app = web.Application(client_max_size=0)
        app.router.add_route("*", "/{tail:.*}", self.webdav_bridge.handle)
        return app

    def _build_app(self) -> web.Application:
        app = web.Application(
            middlewares=[self._auth_middleware],
            client_max_size=0,
        )
        app.router.add_get("/api/health", self.handle_health)
        app.router.add_get("/api/app/version", self.handle_app_version)
        app.router.add_get("/api/app/update/check", self.handle_app_update_check)
        app.router.add_post("/api/app/update/download", self.handle_app_update_download)
        app.router.add_get("/api/local/bootstrap", self.handle_local_bootstrap)
        app.router.add_post("/api/pair/create", self.handle_pair_create)
        app.router.add_get("/api/pair/qr.svg", self.handle_pair_qr_svg)
        app.router.add_post("/api/pair/complete", self.handle_pair_complete)

        app.router.add_get("/api/network/status", self.handle_network_status)
        app.router.add_post("/api/finder/mount", self.handle_finder_mount)
        app.router.add_post("/api/finder/unmount", self.handle_finder_unmount)
        app.router.add_post("/api/finder/settings", self.handle_finder_settings)

        app.router.add_get("/api/mac/fs/roots", self.handle_mac_roots)
        app.router.add_post("/api/mac/roots", self.handle_mac_roots_update)
        app.router.add_get("/api/mac/fs/list", self.handle_mac_list)
        app.router.add_get("/api/mac/fs/stat", self.handle_mac_stat)
        app.router.add_get("/api/mac/fs/search", self.handle_mac_search)
        app.router.add_get("/api/mac/fs/download", self.handle_mac_download)
        app.router.add_get("/api/mac/fs/hls/{asset}", self.handle_mac_hls)
        app.router.add_get("/api/mac/fs/thumbnail", self.handle_mac_thumbnail)
        app.router.add_get("/api/mac/fs/text", self.handle_mac_read_text)
        app.router.add_put("/api/mac/fs/text", self.handle_mac_write_text)
        app.router.add_post("/api/mac/fs/upload", self.handle_mac_upload)
        app.router.add_get("/api/mac/fs/upload/status", self.handle_mac_upload_status)
        app.router.add_post("/api/stream/{stream_id}", self.handle_peer_stream_upload)
        app.router.add_post("/api/mac/fs/mkdir", self.handle_mac_mkdir)
        app.router.add_post("/api/mac/fs/rename", self.handle_mac_rename)
        app.router.add_post("/api/mac/fs/move", self.handle_mac_move)
        app.router.add_post("/api/mac/fs/copy", self.handle_mac_copy)
        app.router.add_post("/api/mac/fs/delete", self.handle_mac_delete)
        app.router.add_post("/api/mac/fs/zip", self.handle_mac_zip)

        app.router.add_get("/api/access/default", self.handle_access_default_get)
        app.router.add_post("/api/access/default", self.handle_access_default_post)
        app.router.add_get("/api/peers", self.handle_peers_list)
        app.router.add_delete("/api/peers/offline", self.handle_peers_clear_offline)
        app.router.add_delete("/api/peers/{peer_id}", self.handle_peer_revoke)
        app.router.add_get("/api/peers/{peer_id}/access", self.handle_peer_access_get)
        app.router.add_post("/api/peers/{peer_id}/access", self.handle_peer_access)
        app.router.add_get("/api/peers/{peer_id}/fs/list", self.handle_peer_fs_list)
        app.router.add_get("/api/peers/{peer_id}/fs/stat", self.handle_peer_fs_stat)
        app.router.add_get("/api/peers/{peer_id}/fs/search", self.handle_peer_fs_search)
        app.router.add_get("/api/peers/{peer_id}/fs/download", self.handle_peer_fs_download)
        app.router.add_get("/api/peers/{peer_id}/fs/hls/{asset}", self.handle_peer_fs_hls)
        app.router.add_get("/api/peers/{peer_id}/fs/thumbnail", self.handle_peer_fs_thumbnail)
        app.router.add_get("/api/peers/{peer_id}/fs/text", self.handle_peer_fs_text)
        app.router.add_put("/api/peers/{peer_id}/fs/text", self.handle_peer_fs_write_text)
        app.router.add_post("/api/peers/{peer_id}/fs/upload", self.handle_peer_fs_upload)
        app.router.add_post("/api/peers/{peer_id}/fs/mkdir", self.handle_peer_fs_mkdir)
        app.router.add_post("/api/peers/{peer_id}/fs/rename", self.handle_peer_fs_rename)
        app.router.add_post("/api/peers/{peer_id}/fs/move", self.handle_peer_fs_move)
        app.router.add_post("/api/peers/{peer_id}/fs/copy", self.handle_peer_fs_copy)
        app.router.add_post("/api/peers/{peer_id}/fs/delete", self.handle_peer_fs_delete)

        app.router.add_post("/api/transfer", self.handle_transfer)

        app.router.add_get("/api/clipboard", self.handle_clipboard_get)
        app.router.add_post("/api/clipboard", self.handle_clipboard_post)
        app.router.add_post("/api/clipboard/settings", self.handle_clipboard_settings)

        app.router.add_get("/ws/peer", self.handle_ws_peer)
        app.router.add_get("/ws/client", self.handle_ws_client)

        app.router.add_get("/download/NoBorders.apk", self.handle_download_apk)
        app.router.add_get("/setup/termux.sh", self.handle_setup_termux_sh)
        app.router.add_get("/setup/noborders.tar.gz", self.handle_setup_tarball)
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/manifest.json", self.handle_manifest)
        app.router.add_get("/favicon.ico", self.handle_favicon)
        if WEB_STATIC_DIR.exists():
            app.router.add_static("/static", WEB_STATIC_DIR, show_index=False)

        return app

    def _is_direct_loopback(self, request: web.Request) -> bool:
        if request.headers.get("X-NoBorders-Via-Relay") == self._internal_relay_secret:
            return False
        if request.headers.get("X-NoBorders-Via-Relay"):
            return False
        remote = request.remote or ""
        return remote in {"127.0.0.1", "::1"}

    def _extract_token(self, request: web.Request) -> Optional[str]:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        if hdr := request.headers.get("X-NoBorders-Token"):
            return hdr.strip()
        if qtok := request.query.get("token"):
            return qtok.strip()
        return None

    def _authenticate(self, request: web.Request) -> Optional[dict[str, Any]]:
        token = self._extract_token(request)
        if token and secrets.compare_digest(token, self._local_admin_token):
            return {"role": "mac_admin", "id": self.identity.device_id, "name": self.identity.device_name}
        if token:
            peer = self.pair_store.verify_token(token)
            if peer is not None:
                return {"role": "peer", "id": peer.peer_id, "name": peer.name, "peer": peer}
        return None

    @web.middleware
    async def _auth_middleware(self, request: web.Request, handler):
        path = request.path
        public_paths = {
            "/",
            "/manifest.json",
            "/favicon.ico",
            "/api/health",
            "/api/local/bootstrap",
            "/api/pair/complete",
            "/api/pair/qr.svg",
            "/download/NoBorders.apk",
            "/setup/termux.sh",
            "/setup/noborders.tar.gz",
            "/ws/peer",
        }
        if path in public_paths or path.startswith("/static/"):
            return await handler(request)

        principal = self._authenticate(request)
        if principal is None:
            return web.json_response({"error": "unauthorized", "message": "Pairing required"}, status=401)
        request[PRINCIPAL_KEY] = principal
        if principal.get("role") == "peer":
            if path.startswith("/api/peers/"):
                target_peer = path[len("/api/peers/"):].split("/", 1)[0]
                if target_peer and target_peer != principal.get("id", ""):
                    return web.json_response(
                        {"error": "forbidden", "message": "Access restricted to your paired device"},
                        status=403,
                    )
            if self._is_peer_readonly(principal.get("id", "")):
                m = request.method
                if (path == "/api/mac/roots" and m == "POST") or (
                    path
                    in {
                        "/api/mac/fs/text",
                        "/api/mac/fs/upload",
                        "/api/mac/fs/mkdir",
                        "/api/mac/fs/rename",
                        "/api/mac/fs/move",
                        "/api/mac/fs/copy",
                        "/api/mac/fs/delete",
                    }
                    and m in {"POST", "PUT", "DELETE"}
                ):
                    return web.json_response(
                        {"error": "forbidden", "message": "This device has view-only access"},
                        status=403,
                    )
        try:
            return await handler(request)
        except StorageError as exc:
            return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)
        except RpcError as exc:
            return web.json_response({"error": exc.code, "message": str(exc)}, status=exc.status)

    def _apk_path(self) -> Optional[Path]:
        project_root = Path(__file__).resolve().parent.parent.parent
        candidates = [
            WEB_STATIC_DIR / "downloads" / "NoBorders.apk",
            project_root / "mobile" / "android" / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk",
        ]
        for p in candidates:
            if p.exists() and p.is_file():
                return p
        return None

    def get_lan_urls(self) -> list[str]:
        if self.config.host == "127.0.0.1":
            urls = [f"http://127.0.0.1:{self.bound_port}"]
            if self.bound_tls_port:
                urls.append(f"https://127.0.0.1:{self.bound_tls_port}")
            return urls
        urls: list[str] = []
        for iface in get_local_ipv4_interfaces():
            urls.append(f"http://{iface.ip}:{self.bound_port}")
            if self.bound_tls_port:
                urls.append(f"https://{iface.ip}:{self.bound_tls_port}")
        return urls

    def _effective_relay_url(self) -> Optional[str]:
        return self.config.public_relay_url or self.config.relay_url

    def _discovery_beacon_payload(self) -> dict[str, Any]:
        return {
            "service": "noborders",
            "version": 1,
            "device_id": self.identity.device_id,
            "device_name": self.identity.device_name,
            "port": self.bound_port,
            "tls_port": self.bound_tls_port,
            "tls_cert_sha256": self.tls_cert_sha256,
            "lan_urls": self.get_lan_urls(),
            "relay_url": self._effective_relay_url(),
        }

    def get_pairing_payload(self, challenge=None) -> dict[str, Any]:
        ch = challenge or self._active_challenge
        if ch.consumed or ch.expires_at < time.time():
            ch = self.pair_store.create_pairing_challenge(ttl_seconds=600)
            self._active_challenge = ch
        lan_urls = self.get_lan_urls()
        primary_http_lan = next((u for u in lan_urls if u.startswith("http://")), lan_urls[0] if lan_urls else None)
        relay_base = self._effective_relay_url()
        relay_web_url = f"{relay_base.rstrip('/')}/r/{self.identity.device_id}/" if relay_base else None
        qr_lan_url = f"{primary_http_lan}/?pair_token={ch.pair_token}" if primary_http_lan else None
        qr_relay_url = f"{relay_web_url}?pair_token={ch.pair_token}" if relay_web_url else None
        return {
            "v": 1,
            "mac_id": self.identity.device_id,
            "mac_name": self.identity.device_name,
            "mac_pub_b64": self.identity.ecdh_public_b64,
            "pin": ch.pin,
            "pair_token": ch.pair_token,
            "expires_at": ch.expires_at,
            "lan_urls": lan_urls,
            "tls_cert_sha256": self.tls_cert_sha256,
            "relay_url": relay_base,
            "relay_web_url": relay_web_url,
            "qr_url": qr_lan_url or qr_relay_url,
            "qr_lan_url": qr_lan_url,
            "qr_relay_url": qr_relay_url,
        }

    async def handle_health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "service": "noborders-mac",
                "version": __version__,
                "device_id": self.identity.device_id,
                "device_name": self.identity.device_name,
                "platform": self.identity.platform,
                "tls_port": self.bound_tls_port,
                "tls_cert_sha256": self.tls_cert_sha256,
                "relay_connected": bool(self.relay_client and self.relay_client.connected),
                "apk_available": self._apk_path() is not None,
            }
        )

    async def handle_app_version(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "version": __version__,
                "platform": self.identity.platform,
                "frozen": bool(getattr(sys, "frozen", False)),
            }
        )

    async def handle_app_update_check(self, request: web.Request) -> web.Response:
        force = request.query.get("force", "0") in {"1", "true"}
        plat = request.query.get("platform", "").strip().lower() or current_platform_key()
        cur_ver = request.query.get("current_version", "").strip().lstrip("vV") or __version__
        now = time.time()
        if force or self._update_cache is None or (now - self._update_cache_ts) >= 900:
            try:
                info = await fetch_latest_release()
            except Exception as exc:
                return web.json_response({"error": "update_check_failed", "message": str(exc)}, status=502)
            self._update_cache = info.to_dict()
            self._update_cache_ts = now
        raw = self._update_cache
        assets = raw.get("assets") or {}
        return web.json_response(
            {
                "current_version": cur_ver,
                "latest_version": raw["version"],
                "tag": raw["tag"],
                "update_available": is_newer_version(cur_ver, raw["version"]),
                "release_notes_url": raw["release_notes_url"],
                "published_at": raw.get("published_at", ""),
                "platform": plat,
                "asset": assets.get(plat),
                "assets": assets,
                "checked_at": self._update_cache_ts,
            }
        )

    async def handle_app_update_download(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin" or not self._is_direct_loopback(request):
            return web.json_response(
                {"error": "forbidden", "message": "Only the local host device can download app updates"},
                status=403,
            )
        body = await request.json() if request.can_read_body else {}
        url = str(body.get("url") or "").strip()
        filename = Path(str(body.get("filename") or "update.bin")).name
        expected_sha = str(body.get("sha256") or "").strip().lower()
        if not url:
            return web.json_response({"error": "bad_request", "message": "Missing update download URL"}, status=400)
        dest = self.config.state_dir / "updates" / filename
        try:
            meta = await download_verified_asset(url, dest, expected_sha256=expected_sha or None)
            return web.json_response(meta)
        except Exception as exc:
            return web.json_response({"error": "update_download_failed", "message": str(exc)}, status=400)

    async def handle_local_bootstrap(self, request: web.Request) -> web.Response:
        if not self._is_direct_loopback(request):
            return web.json_response(
                {"error": "forbidden", "message": "Local bootstrap is only allowed directly on the Mac"},
                status=403,
            )
        return web.json_response(
            {
                "token": self._local_admin_token,
                "device_id": self.identity.device_id,
                "device_name": self.identity.device_name,
                "role": "mac_admin",
            }
        )

    async def handle_pair_create(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can create pairing codes"},
                status=403,
            )
        ch = self.pair_store.create_pairing_challenge(ttl_seconds=600)
        self._active_challenge = ch
        return web.json_response(self.get_pairing_payload(ch))

    async def handle_pair_qr_svg(self, request: web.Request) -> web.Response:
        principal = self._authenticate(request)
        if principal is None and not self._is_direct_loopback(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        payload = self.get_pairing_payload()
        requested_base = request.query.get("base", "").strip().rstrip("/")
        mode = request.query.get("mode", "lan").lower()

        allowed_bases = set(u.rstrip("/") for u in payload.get("lan_urls") or [])
        if payload.get("relay_web_url"):
            allowed_bases.add(payload["relay_web_url"].rstrip("/"))

        if requested_base and requested_base in allowed_bases:
            qr_data = f"{requested_base}/?pair_token={payload['pair_token']}"
        elif mode == "relay" and payload.get("qr_relay_url"):
            qr_data = payload["qr_relay_url"]
        elif payload.get("qr_lan_url"):
            qr_data = payload["qr_lan_url"]
        else:
            qr_data = payload.get("qr_relay_url") or json.dumps(
                {
                    "v": 1,
                    "mac_id": payload["mac_id"],
                    "mac_name": payload["mac_name"],
                    "pin": payload["pin"],
                    "pair_token": payload["pair_token"],
                },
                separators=(",", ":"),
            )
        img = qrcode.make(qr_data, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
        buf = io.BytesIO()
        img.save(buf)
        return web.Response(body=buf.getvalue(), content_type="image/svg+xml")

    async def handle_pair_complete(self, request: web.Request) -> web.Response:
        body = await request.json()
        try:
            peer, auth_token = self.pair_store.complete_pairing(
                pin=body.get("pin"),
                pair_token=body.get("pair_token"),
                peer_id=body.get("device_id"),
                peer_name=body.get("device_name", "Phone"),
                peer_platform=body.get("platform", "unknown"),
                peer_ecdh_public_b64=body.get("ecdh_public_b64"),
                hardware_id=body.get("hardware_id"),
                device_model=body.get("device_model"),
                client_type=body.get("client_type"),
                device_fingerprint=body.get("device_fingerprint"),
                remote_ip=request.remote,
            )
        except ValueError as exc:
            return web.json_response({"error": "invalid_pairing", "message": str(exc)}, status=403)

        await self._close_duplicate_live_peers(peer.peer_id)
        self._active_challenge = self.pair_store.create_pairing_challenge(ttl_seconds=600)
        self._finder_opened_once.discard(peer.peer_id)
        self._last_mount_errors.pop(peer.peer_id, None)
        await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})

        return web.json_response(
            {
                "role": "peer",
                "peer": peer.public_dict(),
                "readonly": peer.readonly,
                "auth_token": auth_token,
                "mac_id": self.identity.device_id,
                "mac_name": self.identity.device_name,
                "mac_pub_b64": self.identity.ecdh_public_b64,
                "lan_urls": self.get_lan_urls(),
                "tls_cert_sha256": self.tls_cert_sha256,
                "relay_url": self._effective_relay_url(),
            }
        )

    async def handle_network_status(self, request: web.Request) -> web.Response:
        ifaces = [
            {"name": i.name, "ip": i.ip, "kind": i.kind}
            for i in get_local_ipv4_interfaces()
        ]
        pairing = self.get_pairing_payload()
        webdav_base = (
            f"http://{self.config.webdav_host}:{self.bound_webdav_port}/webdav"
            if self.bound_webdav_port
            else None
        )
        return web.json_response(
            {
                "mac_id": self.identity.device_id,
                "mac_name": self.identity.device_name,
                "platform": self.identity.platform,
                "port": self.bound_port,
                "tls_port": self.bound_tls_port,
                "webdav_base": webdav_base,
                "apk_available": self._apk_path() is not None,
                "interfaces": ifaces,
                "lan_urls": self.get_lan_urls(),
                "relay_url": self._effective_relay_url(),
                "relay_connected": bool(self.relay_client and self.relay_client.connected),
                "auto_mount_finder": self.config.auto_mount_finder,
                "finder_drives_dir": str(self.config.finder_drives_dir),
                "roots": self._storage_for_request(request).list_roots_entries(),
                "default_access_policy": dict(self.pair_store.default_access_policy),
                "pairing": pairing,
            }
        )

    @staticmethod
    def _win32_creation_flags() -> int:
        return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    @staticmethod
    def _extract_win32_drive(text: str) -> Optional[str]:
        m = re.search(r"(?<![A-Za-z0-9_])([A-Za-z]:)(?=$|[\s\\/.])", text)
        return m.group(1).upper() if m else None

    @staticmethod
    def _parse_windows_net_use(output: str) -> dict[str, str]:
        """Parse `net use` output into {drive_root: remote_target}."""
        mounts: dict[str, str] = {}
        pending_remote = ""
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            m = re.search(r"(?<![A-Za-z0-9_])([A-Za-z]:)\s+(\S+)", line)
            if m:
                drive = f"{m.group(1).upper()}\\"
                remote = m.group(2)
                if "webdav" in remote.lower() or "davwwwroot" in remote.lower():
                    mounts[drive] = remote
                    pending_remote = ""
                    continue
            low = line.lower()
            if (low.startswith("http://") or low.startswith("https://") or low.startswith("\\\\")) and (
                "webdav" in low or "davwwwroot" in low
            ):
                pending_remote = line.split()[0]
            elif pending_remote:
                drv = MacHubServer._extract_win32_drive(line)
                if drv:
                    mounts[f"{drv}\\"] = pending_remote
                pending_remote = ""
        return mounts

    @staticmethod
    def _win_remote_matches_url(remote: str, webdav_url: str) -> bool:
        parsed = urllib.parse.urlparse(webdav_url)
        target_path = parsed.path.rstrip("/").lower()
        norm_remote = remote.replace("\\", "/").rstrip("/").lower()
        if not target_path or target_path not in norm_remote:
            return False
        if parsed.port is not None:
            port_str = str(parsed.port)
            if f":{port_str}/" not in norm_remote and f"@{port_str}/" not in norm_remote:
                return False
        return norm_remote.endswith(target_path)

    @staticmethod
    def _win32_unc_for_webdav(webdav_url: str) -> Optional[str]:
        parsed = urllib.parse.urlparse(webdav_url)
        if not parsed.hostname or not parsed.port:
            return None
        tail = parsed.path.strip("/").replace("/", "\\")
        return f"\\\\{parsed.hostname}@{parsed.port}\\DavWWWRoot\\{tail}"

    @staticmethod
    def _parse_webdav_mounts() -> dict[str, str]:
        if sys.platform == "win32":
            try:
                res = subprocess.run(
                    ["net", "use"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                    creationflags=MacHubServer._win32_creation_flags(),
                )
                return MacHubServer._parse_windows_net_use(res.stdout)
            except Exception:
                return {}
        if sys.platform != "darwin":
            return {}
        try:
            res = subprocess.run(["mount"], capture_output=True, text=True, timeout=4, check=False)
            out: dict[str, str] = {}
            for line in res.stdout.splitlines():
                if " on " not in line or "webdav" not in line:
                    continue
                src, rest = line.split(" on ", 1)
                idx = rest.rfind(" (")
                if idx <= 0:
                    continue
                mnt_path = rest[:idx].strip()
                out[mnt_path] = src.strip()
            return out
        except Exception:
            return {}

    @staticmethod
    def _unmount_path_sync(mount_point: Path) -> None:
        if sys.platform == "win32":
            drive = str(mount_point).rstrip("\\")
            if drive:
                subprocess.run(
                    ["net", "use", drive, "/delete", "/yes"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                    creationflags=MacHubServer._win32_creation_flags(),
                )
            return
        if sys.platform != "darwin":
            return
        # Resolve symlinks on the parent directory only — calling resolve()/lstat() on a live
        # WebDAV mount point served by this same event loop deadlocks macOS VFS forever.
        resolved = MacHubServer._safe_mount_key(mount_point)
        mounts = MacHubServer._parse_webdav_mounts()
        if resolved in mounts or str(mount_point) in mounts:
            subprocess.run(["umount", "-f", str(mount_point)], capture_output=True, text=True, timeout=5, check=False)
            mounts_after = MacHubServer._parse_webdav_mounts()
            if resolved in mounts_after or str(mount_point) in mounts_after:
                subprocess.run(["diskutil", "unmount", "force", str(mount_point)], capture_output=True, text=True, timeout=5, check=False)
        if not (resolved in MacHubServer._parse_webdav_mounts() or str(mount_point) in MacHubServer._parse_webdav_mounts()):
            if mount_point.exists() and mount_point.is_dir():
                try:
                    if not any(mount_point.iterdir()):
                        mount_point.rmdir()
                except OSError:
                    pass

    def _finder_mount_name(self, device_id: str) -> str:
        if not device_id:
            return "NoBorders Devices"
        if device_id == "mac":
            host_tag = "Windows" if sys.platform == "win32" else "Mac"
            return f"{self.identity.device_name} ({host_tag})"
        peer = self.connected_peers.get(device_id)
        if peer is None:
            return device_id
        raw = peer.name or device_id
        if peer.device_info.get("browser_bridge") and "browser" not in raw.lower():
            raw = f"{raw} (Browser)"
        clean = "".join("_" if c in "/:\\" else c for c in raw).strip() or device_id
        dup = any(
            other.peer_id != device_id
            and (other.name or other.peer_id) == (peer.name or peer.peer_id)
            and bool(other.device_info.get("browser_bridge")) == bool(peer.device_info.get("browser_bridge"))
            for other in self.connected_peers.values()
        )
        return f"{clean} ({device_id[:4]})" if dup else clean

    @staticmethod
    def _safe_mount_key(mount_point: Path) -> str:
        """Normalize a mount path without calling lstat() on the mount itself (avoids WebDAV self-deadlock)."""
        try:
            return os.path.normpath(str(mount_point.parent.resolve() / mount_point.name))
        except OSError:
            return os.path.normpath(str(mount_point))

    @staticmethod
    def _is_path_webdav_mounted_sync(mount_point: Path) -> bool:
        if sys.platform == "win32":
            mounts = MacHubServer._parse_webdav_mounts()
            raw = str(mount_point).rstrip("\\").lower()
            for drv, remote in mounts.items():
                if drv.rstrip("\\").lower() == raw:
                    return True
                if remote.rstrip("\\").lower() == raw:
                    return True
            return False
        if sys.platform != "darwin":
            return False
        mounts = MacHubServer._parse_webdav_mounts()
        target_str = str(mount_point)
        resolved_str = MacHubServer._safe_mount_key(mount_point)
        return resolved_str in mounts or target_str in mounts

    @staticmethod
    def _cleanup_stale_windows_mounts_sync(webdav_port: int = 8769) -> None:
        if sys.platform != "win32":
            return
        for drv, remote in list(MacHubServer._parse_webdav_mounts().items()):
            norm_remote = remote.replace("\\", "/").lower()
            if (
                f":{webdav_port}/webdav" in norm_remote
                or f"@{webdav_port}/davwwwroot/webdav" in norm_remote
            ):
                MacHubServer._unmount_path_sync(Path(drv))

    @staticmethod
    def _cleanup_stale_finder_mounts_sync(drives_dir: Path) -> None:
        if sys.platform != "darwin":
            return
        prefixes = {str(drives_dir)}
        try:
            prefixes.add(str(drives_dir.resolve()))
        except OSError:
            pass
        for mnt_path in list(MacHubServer._parse_webdav_mounts().keys()):
            if any(mnt_path == p or mnt_path.startswith(p + "/") for p in prefixes):
                MacHubServer._unmount_path_sync(Path(mnt_path))

    async def unmount_peer_from_finder(self, device_id: str) -> None:
        self._finder_opened_once.discard(device_id)
        self._last_mount_errors.pop(device_id, None)
        mount_point = self._mounted_finder_paths.pop(device_id, None)
        if mount_point is None:
            return
        await asyncio.to_thread(self._unmount_path_sync, mount_point)

    @staticmethod
    def _mount_win32_webdav_sync(
        webdav_url: str,
        prev_path: Optional[Path],
    ) -> tuple[bool, Optional[Path], Optional[str]]:
        mounts = MacHubServer._parse_webdav_mounts()
        for drv, remote in mounts.items():
            if MacHubServer._win_remote_matches_url(remote, webdav_url):
                return True, Path(drv), None
        if prev_path is not None:
            MacHubServer._unmount_path_sync(prev_path)

        candidates = [webdav_url]
        unc = MacHubServer._win32_unc_for_webdav(webdav_url)
        if unc:
            candidates.append(unc)

        last_err = "Windows WebClient service unavailable"
        for target in candidates:
            try:
                res = subprocess.run(
                    ["net", "use", "*", target, "/persistent:no"],
                    capture_output=True,
                    text=True,
                    timeout=12,
                    creationflags=MacHubServer._win32_creation_flags(),
                )
                if res.returncode == 0:
                    drv_token = MacHubServer._extract_win32_drive(res.stdout)
                    if drv_token:
                        return True, Path(f"{drv_token}\\"), None
                    refreshed = MacHubServer._parse_webdav_mounts()
                    for drv, remote in refreshed.items():
                        if MacHubServer._win_remote_matches_url(remote, webdav_url):
                            return True, Path(drv), None
                    if unc:
                        return True, Path(unc), None
                err = (res.stderr or res.stdout or "").strip()
                if err:
                    last_err = err
            except Exception as exc:
                last_err = str(exc)
        return False, None, f"{last_err} (ensure Windows 'WebClient' service is running)"

    @staticmethod
    def _mount_webdav_sync(folder_name: str, webdav_url: str, mount_point: Path, prev_path: Optional[Path]) -> tuple[bool, Optional[str]]:
        mount_point.parent.mkdir(parents=True, exist_ok=True)
        mounts = MacHubServer._parse_webdav_mounts()
        target_str = str(mount_point)
        resolved_str = MacHubServer._safe_mount_key(mount_point)
        existing_src = mounts.get(resolved_str) or mounts.get(target_str)
        if existing_src == webdav_url:
            return True, None
        if existing_src is not None:
            MacHubServer._unmount_path_sync(mount_point)
        if prev_path and prev_path != mount_point:
            MacHubServer._unmount_path_sync(prev_path)
        mount_point.mkdir(parents=True, exist_ok=True)
        try:
            res = subprocess.run(
                ["mount_webdav", "-S", "-v", folder_name, webdav_url, str(mount_point)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0:
                return True, None
            err = (res.stderr or res.stdout or "").strip() or f"mount_webdav exited {res.returncode}"
            return False, err
        except Exception as exc:
            return False, str(exc)

    async def mount_peer_in_finder(self, device_id: str, *, open_window: bool = True) -> dict[str, Any]:
        if not self.bound_webdav_port:
            raise RpcError("webdav_disabled", "WebDAV is disabled", status=400)
        if device_id and device_id != "mac" and device_id not in self.connected_peers:
            raise RpcError("peer_offline", "Phone is not connected", status=404)

        suffix = f"{device_id}/" if device_id else ""
        webdav_url = f"http://{self.config.webdav_host}:{self.bound_webdav_port}/webdav/{suffix}"
        mounted_path: Optional[str] = None
        mount_error: Optional[str] = None

        if sys.platform == "darwin":
            async with self._finder_mount_lock:
                folder_name = self._finder_mount_name(device_id)
                mount_point = self.config.finder_drives_dir / folder_name
                prev_path = self._mounted_finder_paths.get(device_id)
                ok, mount_error = await asyncio.to_thread(
                    self._mount_webdav_sync,
                    folder_name,
                    webdav_url,
                    mount_point,
                    prev_path,
                )
                if ok:
                    self._mounted_finder_paths[device_id] = mount_point
                    self._last_mount_errors.pop(device_id, None)
                    mounted_path = str(mount_point)
                    if open_window:
                        await asyncio.to_thread(
                            subprocess.run,
                            ["open", "-a", "Finder", str(mount_point)],
                            check=False,
                        )
                elif mount_error:
                    self._last_mount_errors[device_id] = mount_error
        elif sys.platform == "win32":
            async with self._finder_mount_lock:
                prev_path = self._mounted_finder_paths.get(device_id)
                ok, mount_point, mount_error = await asyncio.to_thread(
                    self._mount_win32_webdav_sync,
                    webdav_url,
                    prev_path,
                )
                if ok and mount_point is not None:
                    self._mounted_finder_paths[device_id] = mount_point
                    self._last_mount_errors.pop(device_id, None)
                    mounted_path = str(mount_point)
                    if open_window:
                        explorer_bin = shutil.which("explorer.exe") or os.path.join(
                            os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe"
                        )
                        subprocess.Popen(
                            [explorer_bin, str(mount_point)],
                            creationflags=self._win32_creation_flags(),
                        )
                elif mount_error:
                    self._last_mount_errors[device_id] = mount_error

        if sys.platform == "win32":
            unc_hint = self._win32_unc_for_webdav(webdav_url) or webdav_url
            default_instructions = f"In Windows File Explorer press Ctrl+L and open: {unc_hint}"
            opened_label = f"Opened in File Explorer at {mounted_path}" if mounted_path else default_instructions
        else:
            opened_label = (
                f"Opened in Finder at {mounted_path}"
                if mounted_path
                else f"In macOS Finder press Cmd+K and connect to: {webdav_url}"
            )

        return {
            "webdav_url": webdav_url,
            "mounted_path": mounted_path,
            "error": mount_error,
            "instructions": opened_label,
        }

    async def _auto_mount_peer_task(self, peer_id: str) -> None:
        await asyncio.sleep(0.15)
        if peer_id not in self.connected_peers or not self.config.auto_mount_finder or not self.bound_webdav_port:
            return
        try:
            existing_path = self._mounted_finder_paths.get(peer_id)
            still_mounted = bool(
                existing_path is not None
                and await asyncio.to_thread(self._is_path_webdav_mounted_sync, existing_path)
            )
            should_open = (peer_id not in self._finder_opened_once) or (not still_mounted)
            res = await self.mount_peer_in_finder(peer_id, open_window=should_open)
            if res.get("mounted_path"):
                self._finder_opened_once.add(peer_id)
            await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        except Exception as exc:
            self._last_mount_errors[peer_id] = str(exc)
            await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})

    def _schedule_finder_unmount(self, peer_id: str) -> None:
        prev = self._finder_unmount_tasks.pop(peer_id, None)
        if prev:
            prev.cancel()

        async def _delayed():
            try:
                await asyncio.sleep(3.5)
                if peer_id not in self.connected_peers:
                    await self.unmount_peer_from_finder(peer_id)
                    await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
            except asyncio.CancelledError:
                pass

        self._finder_unmount_tasks[peer_id] = asyncio.create_task(_delayed())

    async def handle_finder_mount(self, request: web.Request) -> web.Response:
        if not self.bound_webdav_port:
            return web.json_response({"error": "webdav_disabled"}, status=400)
        body = await request.json() if request.can_read_body else {}
        device_id = body.get("device_id", "")
        open_window = bool(body.get("open", True)) and self._is_direct_loopback(request)
        if sys.platform not in {"darwin", "win32"} or not self._is_direct_loopback(request):
            if device_id and device_id != "mac" and device_id not in self.connected_peers:
                return web.json_response({"error": "peer_offline", "message": "Phone is not connected"}, status=404)
            suffix = f"{device_id}/" if device_id else ""
            webdav_url = f"http://{self.config.webdav_host}:{self.bound_webdav_port}/webdav/{suffix}"
            return web.json_response(
                {
                    "webdav_url": webdav_url,
                    "mounted_path": str(self._mounted_finder_paths[device_id]) if device_id in self._mounted_finder_paths else None,
                    "instructions": (
                        f"In Windows File Explorer connect to: {self._win32_unc_for_webdav(webdav_url) or webdav_url}"
                        if sys.platform == "win32"
                        else f"In macOS Finder press Cmd+K and connect to: {webdav_url}"
                    ),
                }
            )
        res = await self.mount_peer_in_finder(device_id, open_window=open_window)
        await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        return web.json_response(res)

    async def handle_finder_unmount(self, request: web.Request) -> web.Response:
        if not self._is_direct_loopback(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json() if request.can_read_body else {}
        device_id = body.get("device_id", "")
        if device_id:
            await self.unmount_peer_from_finder(device_id)
            await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        return web.json_response({"unmounted": True, "device_id": device_id})

    async def handle_finder_settings(self, request: web.Request) -> web.Response:
        if not self._is_direct_loopback(request):
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json() if request.can_read_body else {}
        if "auto_mount_finder" in body:
            self.config.auto_mount_finder = bool(body["auto_mount_finder"])
            if self.config.auto_mount_finder and self.bound_webdav_port and sys.platform in {"darwin", "win32"}:
                for pid in list(self.connected_peers.keys()):
                    asyncio.create_task(self._auto_mount_peer_task(pid))
        await self._broadcast_browser_event(
            "settings.changed",
            {"auto_mount_finder": self.config.auto_mount_finder},
        )
        return web.json_response({"auto_mount_finder": self.config.auto_mount_finder})

    def _scoped_storage_for_peer(self, peer_id: str) -> ScopedStorageProvider:
        def _get_policy() -> AccessPolicy:
            p = self.pair_store.get_peer(peer_id)
            if p is None:
                return AccessPolicy(allowed_roots=[], allowed_paths=[], denied_paths=[])
            return AccessPolicy(
                allowed_roots=p.allowed_roots,
                allowed_paths=p.allowed_paths,
                denied_paths=list(p.denied_paths),
            )

        return ScopedStorageProvider(self.storage, _get_policy)

    def _storage_for_request(self, request: web.Request):
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") == "peer":
            return self._scoped_storage_for_peer(str(principal.get("id") or ""))
        return self.storage

    async def handle_mac_roots(self, request: web.Request) -> web.Response:
        store = self._storage_for_request(request)
        roots = await asyncio.to_thread(store.list_roots_entries)
        return web.json_response({"roots": roots})

    async def handle_mac_roots_update(self, request: web.Request) -> web.Response:
        if not self._is_direct_loopback(request):
            return web.json_response({"error": "forbidden"}, status=403)
        from ..core.config import RootSpec

        body = await request.json() if request.can_read_body else {}
        action = str(body.get("action", "add")).lower()
        if action == "add":
            raw_path = str(body.get("path", "")).strip()
            if not raw_path:
                return web.json_response({"error": "bad_request", "message": "Missing folder path"}, status=400)
            target = Path(raw_path).expanduser().resolve()
            if not target.exists() or not target.is_dir():
                return web.json_response({"error": "not_found", "message": "Folder does not exist"}, status=404)
            existing = next((r for r in self.config.roots if r.path.resolve() == target), None)
            if existing is None:
                name = str(body.get("name") or target.name or "Shared").strip()
                base_id = "custom_" + ("".join(c.lower() if c.isalnum() else "_" for c in name).strip("_") or "folder")
                rid = base_id
                idx = 2
                used_ids = {r.id for r in self.config.roots}
                while rid in used_ids:
                    rid = f"{base_id}_{idx}"
                    idx += 1
                self.config.roots.append(RootSpec(id=rid, name=name, path=target))
                self.storage.set_roots(self.config.roots)
        elif action == "remove":
            rid = str(body.get("id", "")).strip()
            if not rid:
                return web.json_response({"error": "bad_request", "message": "Missing root id"}, status=400)
            if len(self.config.roots) <= 1:
                return web.json_response({"error": "bad_request", "message": "At least one shared folder must remain"}, status=400)
            self.config.roots = [r for r in self.config.roots if r.id != rid]
            self.storage.set_roots(self.config.roots)
        else:
            return web.json_response({"error": "bad_request", "message": "Invalid action"}, status=400)

        roots = await asyncio.to_thread(self.storage.list_roots_entries)
        await self._broadcast_browser_event("roots.changed", {"roots": roots})
        return web.json_response({"roots": roots})

    async def handle_mac_list(self, request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        hidden = request.query.get("hidden", "0") in {"1", "true", "yes"}
        store = self._storage_for_request(request)
        data = await asyncio.to_thread(store.list_dir, vpath, hidden)
        return web.json_response(data)

    async def handle_mac_stat(self, request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        store = self._storage_for_request(request)
        data = await asyncio.to_thread(store.stat, vpath)
        return web.json_response(data)

    async def handle_mac_search(self, request: web.Request) -> web.Response:
        q = request.query.get("q", "")
        root = request.query.get("root", "")
        store = self._storage_for_request(request)
        entries = await asyncio.to_thread(store.search, q, root, 120)
        return web.json_response({"entries": entries})

    async def handle_mac_download(self, request: web.Request) -> web.StreamResponse:
        vpath = request.query.get("path", "")
        store = self._storage_for_request(request)
        res = await asyncio.to_thread(store.resolve, vpath)
        if not res.real_path.exists() or res.real_path.is_dir():
            return web.json_response({"error": "not_found"}, status=404)

        total = res.real_path.stat().st_size
        mime, _ = mimetypes.guess_type(res.real_path.name)
        mime = mime or "application/octet-stream"
        as_download = request.query.get("download", "0") in {"1", "true"}
        disp = "attachment" if as_download else "inline"
        filename_q = urllib.parse.quote(res.real_path.name)

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": f"{disp}; filename*=UTF-8''{filename_q}",
        }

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
        self,
        request: web.Request,
        *,
        asset: str,
        cache_key: tuple[str, str, int, float],
        file_size: int,
        read_range,
        vpath: str,
    ) -> web.Response:
        try:
            index, init_mp4 = await self._mkv_hls_cache.get_or_build(cache_key, file_size, read_range)
        except UnsupportedMkvError as exc:
            return web.json_response({"error": "unsupported_media", "message": str(exc)}, status=415)
        except (ConnectionError, TimeoutError, asyncio.TimeoutError) as exc:
            return web.json_response({"error": "upstream_unavailable", "message": str(exc)}, status=502)

        q_params: dict[str, str] = {"path": vpath}
        tok = request.query.get("token")
        if tok:
            q_params["token"] = tok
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

    async def handle_mac_hls(self, request: web.Request) -> web.Response:
        asset = request.match_info["asset"]
        vpath = request.query.get("path", "")
        store = self._storage_for_request(request)
        res = await asyncio.to_thread(store.resolve, vpath)
        if not res.real_path.exists() or res.real_path.is_dir():
            return web.json_response({"error": "not_found"}, status=404)
        st = res.real_path.stat()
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

        return await self._serve_mkv_hls_asset(
            request,
            asset=asset,
            cache_key=("mac", vpath, total, float(st.st_mtime)),
            file_size=total,
            read_range=_read_local,
            vpath=vpath,
        )

    async def handle_peer_fs_hls(self, request: web.Request) -> web.Response:
        asset = request.match_info["asset"]
        peer = self._require_connected_peer(request.match_info["peer_id"])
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
            gen = self.stream_peer_file_range(peer.peer_id, vpath, start, end)
            buf = bytearray()
            try:
                async for chunk in gen:
                    buf.extend(chunk)
            finally:
                await gen.aclose()
            return bytes(buf)

        return await self._serve_mkv_hls_asset(
            request,
            asset=asset,
            cache_key=(f"peer:{peer.peer_id}", vpath, total, mtime),
            file_size=total,
            read_range=_read_peer,
            vpath=vpath,
        )

    async def handle_mac_thumbnail(self, request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        store = self._storage_for_request(request)
        raw = await asyncio.to_thread(store.thumbnail, vpath, 360)
        return web.Response(body=raw, content_type="image/jpeg")

    async def handle_mac_read_text(self, request: web.Request) -> web.Response:
        vpath = request.query.get("path", "")
        store = self._storage_for_request(request)
        raw = await asyncio.to_thread(store.read_bytes, vpath, 5 * 1024 * 1024)
        return web.json_response({"path": vpath, "text": raw.decode("utf-8", errors="replace")})

    async def handle_mac_write_text(self, request: web.Request) -> web.Response:
        body = await request.json()
        store = self._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.write_bytes_atomic,
            body["path"],
            body["text"].encode("utf-8"),
        )
        return web.json_response(meta)

    async def _iter_multipart_parts(self, request: web.Request, target_dir: str):
        reader = await request.multipart()
        pending_relpath: Optional[str] = None
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "relpath":
                pending_relpath = (await part.text()).strip()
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

    def _resumable_part_path(self, real_path: Path, vpath: str, total_size: int) -> Path:
        key = hashlib.sha256(f"{vpath}|{total_size}".encode("utf-8")).hexdigest()[:12]
        return real_path.parent / f".{real_path.name}.noborders.part.{key}"

    async def handle_mac_upload_status(self, request: web.Request) -> web.Response:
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
        store = self._storage_for_request(request)
        res = await asyncio.to_thread(store.resolve, dest_vpath, require_writable=True)
        part_path = self._resumable_part_path(res.real_path, res.vpath, total_size)
        offset = 0
        if part_path.is_file():
            sz = part_path.stat().st_size
            if 0 < sz <= total_size:
                offset = sz
            elif sz > total_size:
                part_path.unlink(missing_ok=True)
        return web.json_response({"offset": offset, "total_size": total_size})

    async def handle_mac_upload(self, request: web.Request) -> web.Response:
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
        store = self._storage_for_request(request)
        async for dest_vpath, part in self._iter_multipart_parts(request, target_dir):
            offset = initial_start_offset if part_idx == 0 else 0
            part_idx += 1
            res = await asyncio.to_thread(store.resolve, dest_vpath, require_writable=True)
            if not res.rel_parts:
                return web.json_response({"error": "bad_request", "message": "Cannot overwrite a root directory"}, status=400)
            if res.real_path.exists() and res.real_path.is_dir():
                return web.json_response({"error": "conflict", "message": "Target path is a directory"}, status=409)
            await asyncio.to_thread(res.real_path.parent.mkdir, parents=True, exist_ok=True)
            use_resumable_part = resumable and expected_total >= 0 and part_idx == 1
            use_atomic_tmp = (offset == 0) and not use_resumable_part
            if use_resumable_part:
                write_path = self._resumable_part_path(res.real_path, res.vpath, expected_total)
                if offset == 0:
                    mode = "wb"
                elif write_path.exists():
                    cur_sz = write_path.stat().st_size
                    if offset > cur_sz:
                        return web.json_response(
                            {"error": "range_mismatch", "message": f"Expected offset <= {cur_sz}", "offset": cur_sz},
                            status=409,
                        )
                    mode = "r+b"
                else:
                    return web.json_response(
                        {"error": "part_missing", "message": "Upload staging file missing", "offset": 0},
                        status=409,
                    )
            elif use_atomic_tmp:
                write_path = res.real_path.parent / f".{res.real_path.name}.noborders.part.{uuid.uuid4().hex[:8]}"
                mode = "wb"
            else:
                write_path = res.real_path
                mode = "wb" if not write_path.exists() else "r+b"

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
                        raise ConnectionError(f"Incomplete upload ({written_end}/{expected_total})")
                    if expected_total >= 0 and written_end > expected_total:
                        write_path.unlink(missing_ok=True)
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
                    write_path.unlink(missing_ok=True)
            meta = await asyncio.to_thread(store.stat, res.vpath)
            uploaded.append(meta)
        return web.json_response({"uploaded": uploaded})

    async def handle_mac_mkdir(self, request: web.Request) -> web.Response:
        body = await request.json()
        store = self._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.mkdir,
            body["path"],
            bool(body.get("exist_ok", False)),
        )
        return web.json_response(meta)

    async def handle_mac_rename(self, request: web.Request) -> web.Response:
        body = await request.json()
        store = self._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.rename,
            body["path"],
            body["new_name"],
            bool(body.get("overwrite", False)),
        )
        return web.json_response(meta)

    async def handle_mac_move(self, request: web.Request) -> web.Response:
        body = await request.json()
        store = self._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.move,
            body["src"],
            body["dst"],
            bool(body.get("overwrite", False)),
        )
        return web.json_response(meta)

    async def handle_mac_copy(self, request: web.Request) -> web.Response:
        body = await request.json()
        store = self._storage_for_request(request)
        meta = await asyncio.to_thread(
            store.copy,
            body["src"],
            body["dst"],
            bool(body.get("overwrite", False)),
        )
        return web.json_response(meta)

    async def handle_mac_delete(self, request: web.Request) -> web.Response:
        body = await request.json()
        to_trash = bool(body.get("to_trash", True))
        if not to_trash and not self.config.allow_permanent_delete:
            to_trash = True
        store = self._storage_for_request(request)
        res = await asyncio.to_thread(store.delete, body["path"], to_trash)
        return web.json_response(res)

    async def handle_mac_zip(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        paths = body.get("paths") or []
        if not paths:
            return web.json_response({"error": "bad_request", "message": "No paths selected"}, status=400)
        store = self._storage_for_request(request)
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
            resp.content_length = tmp_path.stat().st_size
            await resp.prepare(request)
            prepared = True
            it = self.storage.iter_temp_file_chunks(tmp_path)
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
            tmp_path.unlink(missing_ok=True)
        return resp

    def _require_connected_peer(self, peer_id: str) -> ConnectedPhonePeer:
        peer = self.connected_peers.get(peer_id)
        if peer is None:
            raise RpcError("peer_offline", f"Phone '{peer_id}' is not connected", status=404)
        return peer

    def _cached_webdav_mounts(self) -> dict[str, str]:
        now = time.monotonic()
        ts, mounts = self._mount_status_cache
        if now - ts < 2.0:
            return mounts
        mounts = self._parse_webdav_mounts()
        self._mount_status_cache = (now, mounts)
        return mounts

    def _is_mount_active_cached(self, mount_point: Path) -> bool:
        if sys.platform not in {"darwin", "win32"}:
            return False
        mounts = self._cached_webdav_mounts()
        if sys.platform == "win32":
            raw = str(mount_point).rstrip("\\").lower()
            return any(drv.rstrip("\\").lower() == raw or remote.rstrip("\\").lower() == raw for drv, remote in mounts.items())
        target_str = str(mount_point)
        resolved_str = MacHubServer._safe_mount_key(mount_point)
        return resolved_str in mounts or target_str in mounts

    async def _wait_for_peer(self, peer_id: str, timeout: float = 25.0) -> Optional[ConnectedPhonePeer]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            peer = self.connected_peers.get(peer_id)
            if peer is not None:
                return peer
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.25)

    async def handle_peer_stream_upload(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        stream_id = request.match_info["stream_id"]
        stream = self._pending_streams.get(stream_id)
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
                while not stream.aborted:
                    try:
                        await asyncio.wait_for(stream.queue.put(chunk), timeout=2.0)
                        break
                    except asyncio.TimeoutError:
                        continue
                stream.received_bytes += len(chunk)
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
        if end < start:
            return
        pos = start
        stalled_retries = 0
        binary_disabled = False

        while pos <= end:
            peer = await self._wait_for_peer(peer_id, timeout=reconnect_timeout)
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
                    self._pending_streams[stream_id] = stream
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
                        if exc.code == "method_not_found" or exc.status == 404 and "stream_push" in exc.message:
                            binary_disabled = True
                            continue
                        raise
                    finally:
                        stream.aborted = True
                        self._pending_streams.pop(stream_id, None)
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

    def _peers_payload(self) -> list[dict[str, Any]]:
        live = self.connected_peers
        out: list[dict[str, Any]] = []
        for p in self.pair_store.peers.values():
            if p.revoked:
                continue
            item = p.public_dict()
            conn = live.get(p.peer_id)
            item["connected"] = conn is not None
            item["transport"] = conn.transport if conn else p.last_transport
            item["device_info"] = conn.device_info if conn else {}
            mnt_path = self._mounted_finder_paths.get(p.peer_id)
            actually_mounted = bool(
                conn is not None
                and mnt_path is not None
                and self._is_mount_active_cached(mnt_path)
            )
            if conn is not None and mnt_path is not None and not actually_mounted:
                self._mounted_finder_paths.pop(p.peer_id, None)
            item["finder_mounted"] = actually_mounted
            item["mounted_path"] = str(mnt_path) if actually_mounted else None
            item["mount_error"] = self._last_mount_errors.get(p.peer_id) if conn is not None else None
            out.append(item)
        return out

    async def handle_peers_list(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        peers = self._peers_payload()
        if principal.get("role") == "peer":
            pid = principal.get("id", "")
            peers = [p for p in peers if p.get("peer_id") == pid]
        return web.json_response({"peers": peers})

    async def disconnect_and_revoke_peer(self, peer_id: str, *, notify_peer: bool = True) -> bool:
        """Revoke pairing token, notify peer, and immediately close its live transport."""
        ok = self.pair_store.revoke_peer(peer_id)
        conn = self.connected_peers.pop(peer_id, None)
        if conn is not None:
            if notify_peer and not conn.rpc._closed:
                try:
                    await asyncio.wait_for(
                        conn.rpc.notify("peer.unlinked", {"reason": "Unlinked by host"}),
                        timeout=1.0,
                    )
                except Exception:
                    pass
            conn.rpc.close()
            if conn.close_fn is not None:
                try:
                    res = conn.close_fn()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    pass
        self._finder_opened_once.discard(peer_id)
        await self.unmount_peer_from_finder(peer_id)
        await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        return ok

    def _is_peer_readonly(self, peer_id: str) -> bool:
        if not peer_id:
            return False
        peer = self.pair_store.get_peer(peer_id)
        return bool(peer and peer.readonly)

    async def handle_peer_revoke(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can unlink devices"},
                status=403,
            )
        peer_id = request.match_info["peer_id"]
        ok = await self.disconnect_and_revoke_peer(peer_id, notify_peer=True)
        return web.json_response({"revoked": ok, "peer_id": peer_id})

    async def _close_duplicate_live_peers(self, canonical_peer_id: str) -> None:
        dup_ids = self.pair_store.find_equivalent_peer_ids(canonical_peer_id)
        for dup_id in dup_ids:
            old_conn = self.connected_peers.pop(dup_id, None)
            if old_conn is not None:
                old_conn.rpc.close()
                if old_conn.close_fn is not None:
                    try:
                        res = old_conn.close_fn()
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception:
                        pass
                await self.unmount_peer_from_finder(dup_id)

    async def handle_peers_clear_offline(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can remove offline devices"},
                status=403,
            )
        online_ids = set(self.connected_peers.keys())
        removed = 0
        for pid in list(self.pair_store.peers.keys()):
            if pid not in online_ids:
                if self.pair_store.delete_peer(pid):
                    removed += 1
        await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        return web.json_response({"removed": removed, "peers": self._peers_payload()})

    async def handle_access_default_get(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response({"error": "forbidden"}, status=403)
        pol = dict(self.pair_store.default_access_policy)
        return web.json_response(
            {
                **pol,
                "default_access_policy": pol,
                "roots": await asyncio.to_thread(self.storage.list_roots_entries),
            }
        )

    async def handle_access_default_post(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response({"error": "forbidden"}, status=403)
        body = await request.json() if request.can_read_body else {}
        policy = self.pair_store.set_default_access_policy(
            readonly=bool(body["readonly"]) if "readonly" in body else _UNSET,
            allowed_roots=body["allowed_roots"] if "allowed_roots" in body else _UNSET,
            allowed_paths=body["allowed_paths"] if "allowed_paths" in body else _UNSET,
            denied_paths=body["denied_paths"] if "denied_paths" in body else _UNSET,
        )
        if body.get("apply_to_existing"):
            for pid, p in list(self.pair_store.peers.items()):
                if p.revoked:
                    continue
                self.pair_store.set_peer_access(
                    pid,
                    readonly=bool(policy.get("readonly", True)),
                    allowed_roots=policy["allowed_roots"],
                    allowed_paths=policy["allowed_paths"],
                    denied_paths=policy["denied_paths"],
                )
                conn = self.connected_peers.get(pid)
                if conn is not None:
                    try:
                        await conn.rpc.notify("peer.access_changed", policy)
                    except Exception:
                        pass
            await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        await self._broadcast_browser_event("settings.changed", {"default_access_policy": policy})
        return web.json_response({"ok": True, **policy, "default_access_policy": policy})

    async def handle_peer_access_get(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response({"error": "forbidden"}, status=403)
        peer_id = request.match_info["peer_id"]
        peer = self.pair_store.get_peer(peer_id)
        if peer is None:
            return web.json_response({"error": "not_found", "message": "Peer not found"}, status=404)
        pol = peer.access_policy_dict()
        return web.json_response(
            {
                "peer_id": peer.peer_id,
                "name": peer.name,
                **pol,
                "access_policy": pol,
                "roots": await asyncio.to_thread(self.storage.list_roots_entries),
            }
        )

    async def handle_peer_access(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        if principal.get("role") != "mac_admin":
            return web.json_response(
                {"error": "forbidden", "message": "Only the host device can change device access"},
                status=403,
            )
        peer_id = request.match_info["peer_id"]
        body = await request.json()
        ok = self.pair_store.set_peer_access(
            peer_id,
            readonly=bool(body["readonly"]) if "readonly" in body else _UNSET,
            allowed_roots=body["allowed_roots"] if "allowed_roots" in body else _UNSET,
            allowed_paths=body["allowed_paths"] if "allowed_paths" in body else _UNSET,
            denied_paths=body["denied_paths"] if "denied_paths" in body else _UNSET,
        )
        if not ok:
            return web.json_response({"error": "not_found", "message": "Peer not found"}, status=404)
        peer = self.pair_store.get_peer(peer_id)
        policy_payload = peer.access_policy_dict() if peer is not None else {"readonly": True}
        conn = self.connected_peers.get(peer_id)
        if conn is not None:
            try:
                await conn.rpc.notify("peer.access_changed", policy_payload)
            except Exception:
                pass
        await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        return web.json_response({"ok": True, "peer_id": peer_id, **policy_payload})

    async def handle_peer_fs_list(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        data = await peer.rpc.call(
            "fs.list",
            {
                "path": request.query.get("path", ""),
                "include_hidden": request.query.get("hidden", "0") in {"1", "true"},
            },
        )
        return web.json_response(data)

    async def handle_peer_fs_stat(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        data = await peer.rpc.call("fs.stat", {"path": request.query.get("path", "")})
        return web.json_response(data)

    async def handle_peer_fs_search(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        data = await peer.rpc.call(
            "fs.search",
            {"query": request.query.get("q", ""), "root": request.query.get("root", "")},
        )
        return web.json_response(data)

    async def handle_peer_fs_download(self, request: web.Request) -> web.StreamResponse:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        vpath = request.query.get("path", "")
        meta = await peer.rpc.call("fs.stat", {"path": vpath})
        if meta.get("is_dir"):
            return web.json_response({"error": "bad_request", "message": "Cannot download a directory directly"}, status=400)
        total = int(meta.get("size") or 0)
        mime = meta.get("mime") or "application/octet-stream"
        as_download = request.query.get("download", "0") in {"1", "true"}
        disp = "attachment" if as_download else "inline"
        filename_q = urllib.parse.quote(meta.get("name", "file"))

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": f"{disp}; filename*=UTF-8''{filename_q}",
        }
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
                gen = self.stream_peer_file_range(peer.peer_id, vpath, start, end)
                async for chunk in gen:
                    await resp.write(chunk)
            await resp.write_eof()
        except (ClientConnectionResetError, ConnectionResetError, BrokenPipeError, ConnectionError):
            pass
        finally:
            if gen is not None:
                await gen.aclose()
        return resp

    async def handle_peer_fs_thumbnail(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        res = await peer.rpc.call(
            "fs.thumbnail",
            {"path": request.query.get("path", ""), "max_size": 360},
        )
        raw = base64.b64decode(res["data_b64"].encode("ascii"))
        return web.Response(body=raw, content_type=res.get("mime", "image/jpeg"))

    async def handle_peer_fs_text(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        data = await peer.rpc.call("fs.read_text", {"path": request.query.get("path", "")})
        return web.json_response(data)

    async def handle_peer_fs_write_text(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        body = await request.json()
        data = await peer.rpc.call("fs.write_text", {"path": body["path"], "text": body["text"]})
        return web.json_response(data)

    async def handle_peer_fs_upload(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        target_dir = normalize_vpath(request.query.get("dir", ""))
        if not target_dir:
            return web.json_response({"error": "bad_request", "message": "Select destination folder first"}, status=400)
        uploaded: list[dict[str, Any]] = []
        async for dest_vpath, part in self._iter_multipart_parts(request, target_dir):
            async def _part_chunks(p=part):
                while True:
                    chunk = await p.read_chunk(DEFAULT_CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk

            meta = await write_remote_file_stream(peer.rpc, dest_vpath, _part_chunks())
            uploaded.append(meta)
        return web.json_response({"uploaded": uploaded})

    async def handle_peer_fs_mkdir(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        body = await request.json()
        data = await peer.rpc.call("fs.mkdir", body)
        return web.json_response(data)

    async def handle_peer_fs_rename(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        body = await request.json()
        data = await peer.rpc.call("fs.rename", body)
        return web.json_response(data)

    async def handle_peer_fs_move(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        body = await request.json()
        data = await peer.rpc.call("fs.move", body)
        return web.json_response(data)

    async def handle_peer_fs_copy(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        body = await request.json()
        data = await peer.rpc.call("fs.copy", body)
        return web.json_response(data)

    async def handle_peer_fs_delete(self, request: web.Request) -> web.Response:
        peer = self._require_connected_peer(request.match_info["peer_id"])
        body = await request.json()
        data = await peer.rpc.call("fs.delete", body)
        return web.json_response(data)

    async def _list_device_dir(self, device: str, vpath: str, mac_storage: Any = None) -> dict[str, Any]:
        if device == "mac":
            return await asyncio.to_thread((mac_storage or self.storage).list_dir, vpath)
        peer = self._require_connected_peer(device)
        return await peer.rpc.call("fs.list", {"path": vpath})

    async def _stat_device(self, device: str, vpath: str, mac_storage: Any = None) -> dict[str, Any]:
        if device == "mac":
            return await asyncio.to_thread((mac_storage or self.storage).stat, vpath)
        peer = self._require_connected_peer(device)
        return await peer.rpc.call("fs.stat", {"path": vpath})

    async def _mkdir_device(self, device: str, vpath: str, mac_storage: Any = None) -> None:
        if device == "mac":
            await asyncio.to_thread((mac_storage or self.storage).mkdir, vpath, True)
        else:
            peer = self._require_connected_peer(device)
            await peer.rpc.call("fs.mkdir", {"path": vpath, "exist_ok": True})

    async def _delete_device(self, device: str, vpath: str, mac_storage: Any = None) -> None:
        if device == "mac":
            await asyncio.to_thread((mac_storage or self.storage).delete, vpath, True)
        else:
            peer = self._require_connected_peer(device)
            await peer.rpc.call("fs.delete", {"path": vpath, "to_trash": False})

    async def _transfer_file(
        self,
        src_device: str,
        src_path: str,
        dst_device: str,
        dst_path: str,
        transfer_id: str,
        mac_storage: Any = None,
    ) -> None:
        store = mac_storage or self.storage
        chunk_size = DEFAULT_CHUNK_SIZE
        src_peer = None if src_device == "mac" else self._require_connected_peer(src_device)
        dst_peer = None if dst_device == "mac" else self._require_connected_peer(dst_device)

        if src_peer is None:
            meta = await asyncio.to_thread(store.stat, src_path)
        else:
            meta = await src_peer.rpc.call("fs.stat", {"path": src_path})
        total = int(meta.get("size") or 0)

        async def _emit_progress(sent: int, known_total: int, done: bool) -> None:
            await self._broadcast_browser_event(
                "transfer.progress",
                {
                    "transfer_id": transfer_id,
                    "src": src_path,
                    "dst": dst_path,
                    "bytes": sent,
                    "total": known_total,
                    "done": done,
                },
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
            else:
                async for chunk in self.stream_peer_file_range(src_peer.peer_id, src_path, 0, total - 1):
                    yield chunk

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

    async def _transfer_recursive(
        self,
        src_device: str,
        src_path: str,
        dst_device: str,
        dst_dir: str,
        transfer_id: str,
        mac_storage: Any = None,
    ) -> list[str]:
        meta = await self._stat_device(src_device, src_path, mac_storage=mac_storage)
        name = meta["name"]
        dst_target = f"{normalize_vpath(dst_dir)}/{name}"
        created: list[str] = []

        if meta.get("is_dir"):
            await self._mkdir_device(dst_device, dst_target, mac_storage=mac_storage)
            created.append(dst_target)
            listing = await self._list_device_dir(src_device, src_path, mac_storage=mac_storage)
            for child in listing.get("entries", []):
                sub = await self._transfer_recursive(
                    src_device, child["path"], dst_device, dst_target, transfer_id, mac_storage=mac_storage
                )
                created.extend(sub)
        else:
            await self._transfer_file(src_device, src_path, dst_device, dst_target, transfer_id, mac_storage=mac_storage)
            created.append(dst_target)
        return created

    async def handle_transfer(self, request: web.Request) -> web.Response:
        principal = request.get(PRINCIPAL_KEY) or {}
        mac_storage = self._storage_for_request(request)
        body = await request.json()
        src_device = body["src_device"]
        src_paths = body.get("src_paths") or ([body["src_path"]] if body.get("src_path") else [])
        dst_device = body["dst_device"]
        dst_dir = normalize_vpath(body["dst_dir"])
        move_mode = bool(body.get("move", False))

        if principal.get("role") == "peer":
            pid = principal.get("id", "")
            if src_device not in {"mac", pid} or dst_device not in {"mac", pid}:
                return web.json_response(
                    {"error": "forbidden", "message": "Transfer restricted to your paired device and host"},
                    status=403,
                )
            if self._is_peer_readonly(pid) and (dst_device == "mac" or (move_mode and src_device == "mac")):
                return web.json_response(
                    {"error": "forbidden", "message": "This device has view-only access"},
                    status=403,
                )

        if not src_paths or not dst_dir:
            return web.json_response({"error": "bad_request", "message": "Missing src_paths or dst_dir"}, status=400)

        transfer_id = uuid.uuid4().hex[:10]
        transferred: list[str] = []
        for sp in src_paths:
            created = await self._transfer_recursive(
                src_device, sp, dst_device, dst_dir, transfer_id, mac_storage=mac_storage
            )
            transferred.extend(created)
            if move_mode:
                await self._delete_device(src_device, sp, mac_storage=mac_storage)

        return web.json_response(
            {"transfer_id": transfer_id, "transferred": transferred, "moved": move_mode}
        )

    async def _on_clipboard_change(self, entry: ClipboardEntry) -> None:
        payload = {"entry": entry.to_dict(), "history": self.clipboard.list_history()[:15]}
        await self._broadcast_browser_event("clipboard.changed", payload)
        for peer in list(self.connected_peers.values()):
            if peer.peer_id == entry.source_id:
                continue
            try:
                await peer.rpc.notify("clipboard.changed", {"entry": entry.to_dict()})
            except Exception:
                pass

    async def handle_clipboard_get(self, request: web.Request) -> web.Response:
        latest = self.clipboard.latest()
        return web.json_response(
            {
                "auto_sync": self.clipboard.auto_sync,
                "latest": latest.to_dict() if latest else None,
                "history": self.clipboard.list_history(),
            }
        )

    async def handle_clipboard_post(self, request: web.Request) -> web.Response:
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
        entry = await self.clipboard.set_clipboard(
            str(text or "[Image]"),
            kind=kind,
            image_b64=image_b64 if kind == "image" else None,
            source_id=body.get("source_id") or principal["id"],
            source_name=body.get("source_name") or principal["name"],
            update_system=True,
            broadcast=True,
        )
        return web.json_response({"entry": entry.to_dict()})

    async def handle_clipboard_settings(self, request: web.Request) -> web.Response:
        body = await request.json()
        if "auto_sync" in body:
            self.clipboard.auto_sync = bool(body["auto_sync"])
        return web.json_response({"auto_sync": self.clipboard.auto_sync})

    def _register_mac_rpc_handlers(self, rpc: RpcPeer, peer: PairedPeer) -> None:
        scoped_storage = self._scoped_storage_for_peer(peer.peer_id)
        register_storage_handlers(rpc, scoped_storage, is_readonly=lambda: self._is_peer_readonly(peer.peer_id))

        async def device_info(params: dict[str, Any]) -> Any:
            return {
                "device_id": self.identity.device_id,
                "device_name": self.identity.device_name,
                "platform": self.identity.platform,
                "readonly": self._is_peer_readonly(peer.peer_id),
                "roots": scoped_storage.list_roots_entries(),
            }

        async def clip_get(params: dict[str, Any]) -> Any:
            latest = self.clipboard.latest()
            return {
                "latest": latest.to_dict() if latest else None,
                "history": self.clipboard.list_history()[:15],
            }

        async def clip_set(params: dict[str, Any]) -> Any:
            kind = str(params.get("kind") or "text")
            image_b64 = params.get("image_b64")
            entry = await self.clipboard.set_clipboard(
                str(params.get("text", "[Image]" if kind == "image" else "")),
                kind=kind,
                image_b64=image_b64 if isinstance(image_b64, str) and kind == "image" else None,
                source_id=peer.peer_id,
                source_name=peer.name,
                update_system=True,
                broadcast=True,
            )
            return {"entry": entry.to_dict()}

        async def on_clip_notify(params: dict[str, Any]) -> None:
            kind = str(params.get("kind") or "text")
            image_b64 = params.get("image_b64")
            text = params.get("text")
            if kind == "image" and isinstance(image_b64, str) and image_b64:
                await self.clipboard.set_clipboard(
                    str(text or "[Image]"),
                    kind="image",
                    image_b64=image_b64,
                    source_id=peer.peer_id,
                    source_name=peer.name,
                    update_system=True,
                    broadcast=True,
                )
            elif text is not None:
                await self.clipboard.set_clipboard(
                    str(text),
                    source_id=peer.peer_id,
                    source_name=peer.name,
                    update_system=True,
                    broadcast=True,
                )

        async def on_peer_unlinked(params: dict[str, Any]) -> None:
            _ = params
            await self.disconnect_and_revoke_peer(peer.peer_id, notify_peer=False)

        rpc.on_request("device.info", device_info)
        rpc.on_request("clipboard.get", clip_get)
        rpc.on_request("clipboard.set", clip_set)
        rpc.on_notify("clipboard.changed", on_clip_notify)
        rpc.on_notify("peer.unlinked", on_peer_unlinked)

    async def _activate_peer_connection(
        self,
        peer: PairedPeer,
        rpc: RpcPeer,
        transport: str,
        device_info: Optional[dict[str, Any]] = None,
        close_fn: Optional[Callable[[], Any]] = None,
    ) -> ConnectedPhonePeer:
        pending_unmount = self._finder_unmount_tasks.pop(peer.peer_id, None)
        if pending_unmount:
            pending_unmount.cancel()
        await self._close_duplicate_live_peers(peer.peer_id)
        old = self.connected_peers.pop(peer.peer_id, None)
        if old is not None and old.rpc is not rpc:
            old.rpc.close()
            if old.close_fn is not None:
                try:
                    res = old.close_fn()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    pass
        self.pair_store.touch_peer(peer.peer_id, transport)
        self._register_mac_rpc_handlers(rpc, peer)

        conn = ConnectedPhonePeer(
            peer_id=peer.peer_id,
            name=peer.name,
            platform=peer.platform,
            transport=transport,
            rpc=rpc,
            device_info=device_info or {},
            close_fn=close_fn,
        )
        self.connected_peers[peer.peer_id] = conn
        await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        if self.config.auto_mount_finder and self.bound_webdav_port and sys.platform in {"darwin", "win32"}:
            asyncio.create_task(self._auto_mount_peer_task(peer.peer_id))
        return conn

    async def handle_ws_peer(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024, heartbeat=60.0)
        await ws.prepare(request)

        peer_obj: Optional[PairedPeer] = None
        rpc: Optional[RpcPeer] = None

        try:
            first = await asyncio.wait_for(ws.receive(), timeout=15.0)
            if first.type != web.WSMsgType.TEXT:
                await ws.close(code=4001, message=b"Auth required")
                return ws
            auth_msg = json.loads(first.data)
            if auth_msg.get("type") != "peer_auth":
                await ws.close(code=4001, message=b"Expected peer_auth")
                return ws

            peer_obj = self.pair_store.verify_token(auth_msg.get("token"))
            if peer_obj is None:
                await ws.send_str(json.dumps({"type": "peer_auth_error", "error": "unauthorized"}))
                await ws.close(code=4003, message=b"Invalid token")
                return ws

            e2ee_key = peer_obj.shared_key() if auth_msg.get("e2ee", True) else None
            rpc = RpcPeer(ws.send_str, e2ee_key=e2ee_key, peer_id=peer_obj.peer_id)

            await ws.send_str(
                json.dumps(
                    {
                        "type": "peer_auth_ok",
                        "mac_id": self.identity.device_id,
                        "mac_name": self.identity.device_name,
                        "e2ee": e2ee_key is not None,
                        "readonly": peer_obj.readonly,
                        "tls_cert_sha256": self.tls_cert_sha256,
                    }
                )
            )
            async def _close_ws() -> None:
                if not ws.closed:
                    await ws.close(code=4003, message=b"Unlinked")

            dev_info = auth_msg.get("device_info") or {}
            self.pair_store.enrich_peer(
                peer_obj.peer_id,
                name=dev_info.get("device_name"),
                hardware_id=dev_info.get("hardware_id"),
                device_model=dev_info.get("device_model"),
                client_type=dev_info.get("client_type") or ("web" if dev_info.get("browser_bridge") else None),
                device_fingerprint=dev_info.get("device_fingerprint"),
                ip=request.remote,
            )
            await self._activate_peer_connection(
                peer_obj,
                rpc,
                transport="lan",
                device_info=dev_info,
                close_fn=_close_ws,
            )

            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    await rpc.handle_raw(msg.data)
                elif msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                    print(f"[ws] peer {peer_obj.peer_id} ended: type={msg.type} data={msg.data!r} close_code={ws.close_code}", flush=True)
                    break
        except Exception as exc:
            pid_label = peer_obj.peer_id if peer_obj is not None else "unknown"
            print(f"[ws] peer {pid_label} exception: {exc!r}", flush=True)
        finally:
            if rpc is not None:
                rpc.close()
            if peer_obj is not None:
                cur = self.connected_peers.get(peer_obj.peer_id)
                if cur is not None and cur.rpc is rpc:
                    del self.connected_peers[peer_obj.peer_id]
                    if self.config.auto_mount_finder:
                        self._schedule_finder_unmount(peer_obj.peer_id)
                    await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        return ws

    async def handle_ws_client(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=4 * 1024 * 1024, heartbeat=25.0)
        await ws.prepare(request)
        self._browser_clients.add(ws)
        try:
            latest = self.clipboard.latest()
            await ws.send_str(
                json.dumps(
                    {
                        "event": "init",
                        "data": {
                            "peers": self._peers_payload(),
                            "clipboard": {
                                "auto_sync": self.clipboard.auto_sync,
                                "latest": latest.to_dict() if latest else None,
                                "history": self.clipboard.list_history()[:15],
                            },
                            "relay_connected": bool(self.relay_client and self.relay_client.connected),
                            "auto_mount_finder": self.config.auto_mount_finder,
                            "roots": self.storage.list_roots_entries(),
                            "default_access_policy": dict(self.pair_store.default_access_policy),
                        },
                    }
                )
            )
            async for msg in ws:
                if msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                    break
        finally:
            self._browser_clients.discard(ws)
        return ws

    async def _broadcast_browser_event(self, event: str, data: dict[str, Any]) -> None:
        if not self._browser_clients:
            return
        payload = json.dumps({"event": event, "data": data})
        dead: list[web.WebSocketResponse] = []
        for ws in list(self._browser_clients):
            if ws.closed:
                dead.append(ws)
                continue
            try:
                await ws.send_str(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._browser_clients.discard(ws)

    async def _on_relay_peer_open(self, session_id: str, transport: RelayTunnelTransport) -> None:
        rpc = RpcPeer(transport.send_text, e2ee_key=None, peer_id="")
        self._relay_sessions[session_id] = (transport, rpc, None)

    async def _on_relay_peer_frame(self, session_id: str, raw_payload: str) -> None:
        entry = self._relay_sessions.get(session_id)
        if entry is None:
            return
        transport, rpc, active_peer_id = entry

        if active_peer_id is None:
            try:
                auth_msg = json.loads(raw_payload)
            except Exception:
                return
            if auth_msg.get("type") != "peer_auth":
                await transport.send_text(json.dumps({"type": "peer_auth_error", "error": "expected_peer_auth"}))
                return
            peer = self.pair_store.verify_token(auth_msg.get("token"))
            if peer is None:
                await transport.send_text(json.dumps({"type": "peer_auth_error", "error": "unauthorized"}))
                return
            e2ee_key = peer.shared_key() if auth_msg.get("e2ee", True) else None
            rpc.e2ee_key = e2ee_key
            rpc.peer_id = peer.peer_id
            self._relay_sessions[session_id] = (transport, rpc, peer.peer_id)

            await transport.send_text(
                json.dumps(
                    {
                        "type": "peer_auth_ok",
                        "mac_id": self.identity.device_id,
                        "mac_name": self.identity.device_name,
                        "e2ee": e2ee_key is not None,
                        "readonly": peer.readonly,
                        "tls_cert_sha256": self.tls_cert_sha256,
                    }
                )
            )
            dev_info = auth_msg.get("device_info") or {}
            self.pair_store.enrich_peer(
                peer.peer_id,
                name=dev_info.get("device_name"),
                hardware_id=dev_info.get("hardware_id"),
                device_model=dev_info.get("device_model"),
                client_type=dev_info.get("client_type") or ("web" if dev_info.get("browser_bridge") else None),
                device_fingerprint=dev_info.get("device_fingerprint"),
            )
            await self._activate_peer_connection(
                peer,
                rpc,
                transport="relay",
                device_info=dev_info,
                close_fn=transport.close,
            )
            return

        await rpc.handle_raw(raw_payload)

    async def _on_relay_peer_close(self, session_id: str) -> None:
        entry = self._relay_sessions.pop(session_id, None)
        if entry is None:
            return
        _, rpc, peer_id = entry
        rpc.close()
        if peer_id:
            cur = self.connected_peers.get(peer_id)
            if cur is not None and cur.rpc is rpc:
                del self.connected_peers[peer_id]
                if self.config.auto_mount_finder:
                    self._schedule_finder_unmount(peer_id)
                await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})

    async def _on_relay_pair_lookup(self, msg: dict[str, Any]) -> dict[str, Any]:
        try:
            peer, auth_token = self.pair_store.complete_pairing(
                pin=msg.get("pin"),
                pair_token=msg.get("pair_token"),
                peer_id=msg.get("device_id"),
                peer_name=msg.get("device_name", "Phone"),
                peer_platform=msg.get("platform", "unknown"),
                peer_ecdh_public_b64=msg.get("ecdh_public_b64"),
                hardware_id=msg.get("hardware_id"),
                device_model=msg.get("device_model"),
                client_type=msg.get("client_type"),
                device_fingerprint=msg.get("device_fingerprint"),
                remote_ip=msg.get("remote_ip"),
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        await self._close_duplicate_live_peers(peer.peer_id)
        self._active_challenge = self.pair_store.create_pairing_challenge(ttl_seconds=600)
        self._finder_opened_once.discard(peer.peer_id)
        self._last_mount_errors.pop(peer.peer_id, None)
        await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        return {
            "ok": True,
            "role": "peer",
            "peer": peer.public_dict(),
            "readonly": peer.readonly,
            "auth_token": auth_token,
            "mac_id": self.identity.device_id,
            "mac_name": self.identity.device_name,
            "mac_pub_b64": self.identity.ecdh_public_b64,
            "lan_urls": self.get_lan_urls(),
            "tls_cert_sha256": self.tls_cert_sha256,
            "relay_url": self._effective_relay_url(),
        }

    async def _on_relay_status_change(self, connected: bool) -> None:
        await self._broadcast_browser_event("relay.status", {"connected": connected})

    async def handle_download_apk(self, request: web.Request) -> web.StreamResponse:
        apk = self._apk_path()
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

    async def handle_setup_tarball(self, request: web.Request) -> web.Response:
        project_root = Path(__file__).resolve().parent.parent.parent
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            pyproject = project_root / "pyproject.toml"
            if pyproject.exists():
                tf.add(pyproject, arcname="pyproject.toml")
            pkg_dir = project_root / "noborders"
            for item in sorted(pkg_dir.rglob("*")):
                if item.is_dir():
                    continue
                rel = item.relative_to(project_root)
                parts = rel.parts
                if "__pycache__" in parts or item.suffix in {".pyc", ".apk"}:
                    continue
                rel_pos = rel.as_posix()
                if (
                    rel_pos.endswith("menubar/NoBordersMenu")
                    or rel_pos.startswith("noborders/mac/app/")
                    or rel_pos.startswith("noborders/windows/")
                ):
                    continue
                tf.add(item, arcname=rel_pos)
        return web.Response(
            body=buf.getvalue(),
            content_type="application/gzip",
            headers={"Content-Disposition": 'attachment; filename="noborders.tar.gz"'},
        )

    async def handle_setup_termux_sh(self, request: web.Request) -> web.Response:
        scheme = "https" if request.secure else "http"
        host = request.host or f"127.0.0.1:{self.bound_port}"
        base_url = f"{scheme}://{host}"
        pin = request.query.get("pin", "").strip()
        relay_flag = f'--relay "{self._effective_relay_url()}" --mac-id "{self.identity.device_id}" ' if self._effective_relay_url() else ""
        pin_line = f'PIN="{pin}"' if pin else 'read -rp "Enter 6-digit PIN shown on your Mac: " PIN'
        script = f"""#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
echo "=== NoBorders Android Storage Agent Setup ==="
pkg update -y
pkg install -y python libjpeg-turbo zlib openssl termux-api curl tar
termux-setup-storage || true
mkdir -p "$HOME/noborders-agent"
cd "$HOME/noborders-agent"
curl -fsSL "{base_url}/setup/noborders.tar.gz" -o noborders.tar.gz
tar -xzf noborders.tar.gz
python3 -m pip install --upgrade pip
python3 -m pip install aiohttp cryptography pillow qrcode
{pin_line}
exec python3 -m noborders.phone.agent --name "$(getprop ro.product.model || echo Android)" --mac-url "{base_url}" {relay_flag}--pin "$PIN"
"""
        return web.Response(text=script, content_type="text/plain")

    async def handle_index(self, request: web.Request) -> web.Response:
        index_path = WEB_STATIC_DIR / "index.html"
        if not index_path.exists():
            return web.Response(text="NoBorders Web UI not built yet.", content_type="text/plain")
        return web.FileResponse(index_path)

    async def handle_manifest(self, request: web.Request) -> web.Response:
        manifest = {
            "name": f"NoBorders · {self.identity.device_name}",
            "short_name": "NoBorders",
            "start_url": ".",
            "display": "standalone",
            "background_color": "#12100E",
            "theme_color": "#8B5A34",
            "icons": [],
        }
        return web.json_response(manifest)

    async def handle_favicon(self, request: web.Request) -> web.Response:
        return web.Response(status=204)

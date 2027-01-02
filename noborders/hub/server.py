"""Unified NoBorders Hub server (REST, WebSockets, TLS, Discovery, WebDAV, Relay)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import ssl
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

from aiohttp import web, web_fileresponse

from ..core.config import MacConfig, RootSpec
from ..core.crypto import (
    cert_sha256_fingerprint,
    derive_session_key,
    ensure_local_tls_cert,
    generate_ecdh_keypair,
)
from ..core.discovery import BonjourAdvertiser, UdpDiscoveryResponder, get_local_ipv4_interfaces
from ..core.identity import DeviceIdentity, PairedPeer, PairStore
from ..core.logging_setup import close_logging, configure_logging
from ..core.mkv_hls import MkvHlsCache
from ..core.ratelimit import SlidingWindowRateLimiter
from ..core.rpc import RpcError, RpcPeer
from ..core.storage import AccessPolicy, LocalStorageProvider, ScopedStorageProvider, StorageError, normalize_vpath
from ..core.updater import check_web_bundle_update, install_web_bundle_update, resolve_active_web_dir
from .clipboard import ClipboardEntry, ClipboardManager
from .peer_manager import ConnectedPhonePeer, PeerLifecycleManager
from .relay_client import RelayTunnelClient, RelayTunnelTransport
from .routes import register_all_routes
from .transfer_manager import TransferOrchestrator, _PendingStream
from .webdav import WebDAVBridge
from .webdav_mounts import WebDAVMountManager

for _ext, _mime in (
    (".js", "application/javascript"),
    (".mjs", "application/javascript"),
    (".css", "text/css"),
    (".svg", "image/svg+xml"),
    (".json", "application/json"),
):
    mimetypes.add_type(_mime, _ext)
    # aiohttp.web_fileresponse maintains its own MimeTypes instance separate from mimetypes._db;
    # without this, Windows registries mapping .js -> text/plain break ES modules under nosniff.
    web_fileresponse.CONTENT_TYPES.add_type(_mime, _ext)

logger = logging.getLogger("noborders.hub.server")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_MEIPASS = getattr(sys, "_MEIPASS", None)
WEB_STATIC_DIR = (
    Path(_MEIPASS) / "noborders" / "web"
    if _MEIPASS and (Path(_MEIPASS) / "noborders" / "web").exists()
    else Path(__file__).resolve().parent.parent / "web"
)
PRINCIPAL_KEY: web.RequestKey[dict[str, Any]] = web.RequestKey("principal", dict)

HUB_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "frame-src 'self' blob:; "
    "frame-ancestors 'self'; "
    "connect-src 'self' ws: wss:"
)

_PEER_MEDIA_ROUTE_RE = re.compile(r"^/api/peers/([^/]+)/fs/(?:download|thumbnail|hls/[^/]+)$")

__all__ = [
    "ConnectedPhonePeer",
    "HUB_CSP",
    "MacHubServer",
    "PRINCIPAL_KEY",
    "PROJECT_ROOT",
    "WEB_STATIC_DIR",
    "_PendingStream",
]


class MacHubServer:
    """Central Hub managing host storage, connected phone peers, clipboard, WebDAV & relay."""

    def __init__(self, config: Optional[MacConfig] = None) -> None:
        self.config = config or MacConfig()
        self.config.state_dir.mkdir(parents=True, exist_ok=True)
        configure_logging("hub", state_dir=self.config.state_dir)
        self._load_hub_settings()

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
        self._media_token_secret = secrets.token_bytes(32)

        self.pair_rate_limiter = SlidingWindowRateLimiter(
            max_requests=20,
            window_seconds=60.0,
            max_keys=4096,
            global_max_requests=100,
        )
        self.peer_ws_rate_limiter = SlidingWindowRateLimiter(
            max_requests=30,
            window_seconds=60.0,
            max_keys=4096,
            global_max_requests=200,
        )

        self._mount_manager = WebDAVMountManager(self)
        self._peer_manager = PeerLifecycleManager(self)
        self._transfer_manager = TransferOrchestrator(self)

        # Preserve direct attribute references for callers and test seams
        self.connected_peers = self._peer_manager.connected_peers
        self._relay_sessions = self._peer_manager.relay_sessions
        self._relay_auth_tasks: dict[str, asyncio.Task[None]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._logging_closed = False
        self._mounted_finder_paths = self._mount_manager.mounted_finder_paths
        self._finder_opened_once = self._mount_manager.finder_opened_once
        self._finder_unmount_tasks = self._mount_manager.finder_unmount_tasks
        self._last_mount_errors = self._mount_manager.last_mount_errors
        self._finder_mount_lock = self._mount_manager.finder_mount_lock
        self._pending_streams = self._transfer_manager.pending_streams

        self._browser_clients: dict[web.WebSocketResponse, dict[str, Any]] = {}
        self._active_challenge = self.pair_store.create_pairing_challenge(ttl_seconds=600)
        self._mkv_hls_cache = MkvHlsCache(max_entries=16)
        self.tls_cert_sha256: Optional[str] = None

        self.webdav_bridge = WebDAVBridge(
            mac_storage=self.storage,
            get_peer=lambda pid: self.connected_peers.get(pid),
            list_peers=lambda: list(self.connected_peers.values()),
            stream_peer_range=self.stream_peer_file_range,
            wait_for_peer=self._wait_for_peer,
            auth_token=None,
        )

        self.app = self._build_app()
        self.webdav_app = self._build_webdav_app()
        self._update_cache: Optional[dict[str, Any]] = None
        self._update_cache_ts: float = 0.0
        self._web_ota_last_check: Optional[dict[str, Any]] = None
        self._web_ota_last_check_ts: float = 0.0
        self._web_ota_bg_task: Optional[asyncio.Task[None]] = None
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

    @property
    def _mount_status_cache(self) -> tuple[float, dict[str, str]]:
        return self._mount_manager.mount_status_cache

    @_mount_status_cache.setter
    def _mount_status_cache(self, value: tuple[float, dict[str, str]]) -> None:
        self._mount_manager.mount_status_cache = value

    def active_web_dir(self) -> Path:
        active_dir, _ = resolve_active_web_dir(self.config.state_dir, WEB_STATIC_DIR)
        return active_dir

    def web_ota_info(self) -> dict[str, Any]:
        _, meta = resolve_active_web_dir(self.config.state_dir, WEB_STATIC_DIR)
        return meta

    async def _auto_check_web_ota(self) -> None:
        try:
            manifest_url = self.config.web_ota_manifest_url or os.environ.get("NOBORDERS_WEB_OTA_MANIFEST_URL") or None
            check = await check_web_bundle_update(
                self.config.state_dir,
                WEB_STATIC_DIR,
                manifest_url=manifest_url,
            )
            self._web_ota_last_check = check
            self._web_ota_last_check_ts = time.time()
            if check.get("update_available"):
                res = await install_web_bundle_update(
                    self.config.state_dir,
                    WEB_STATIC_DIR,
                    manifest_url=manifest_url,
                )
                self._web_ota_last_check = {**check, "update_available": False, "active": res["active"]}
                await self._broadcast_browser_event("web_ota.updated", {"active": res["active"]}, admin_only=True)
                logger.info("Applied Web OTA bundle version=%s", res["active"].get("version"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Web OTA auto-check skipped/failed: %s", exc)

    def _should_auto_check_web_ota(self) -> bool:
        if not getattr(self.config, "web_ota_enabled", True):
            return False
        if os.environ.get("NOBORDERS_WEB_OTA_AUTO") == "0":
            return False
        explicit_url = self.config.web_ota_manifest_url or os.environ.get("NOBORDERS_WEB_OTA_MANIFEST_URL")
        if self.config.host == "127.0.0.1" and self.config.port == 0 and not explicit_url:
            return False
        return True

    def _hub_settings_path(self) -> Path:
        return self.config.state_dir / "hub_settings.json"

    def _load_hub_settings(self) -> None:
        path = self._hub_settings_path()
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if "allow_permanent_delete" in raw:
                    if not self.config.allow_permanent_delete:
                        self.config.allow_permanent_delete = bool(raw["allow_permanent_delete"])
                roots_raw = raw.get("roots")
                if isinstance(roots_raw, list):
                    restored: list[RootSpec] = []
                    for entry in roots_raw:
                        if not isinstance(entry, dict):
                            continue
                        rid = str(entry.get("id") or "").strip()
                        name = str(entry.get("name") or rid or "Folder").strip()
                        p = entry.get("path")
                        if not rid or not p:
                            continue
                        target = Path(p).expanduser()
                        if target.exists() and target.is_dir():
                            restored.append(RootSpec(id=rid, name=name, path=target.resolve()))
                    if restored:
                        self.config.roots = restored
                        self.storage.set_roots(self.config.roots)
        except Exception as exc:
            logger.warning("Failed to load hub_settings.json: %s", exc)

    def _save_hub_settings(self) -> None:
        path = self._hub_settings_path()
        tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "allow_permanent_delete": bool(self.config.allow_permanent_delete),
                "roots": [
                    {"id": r.id, "name": r.name, "path": str(r.path)} for r in self.config.roots
                ],
            }
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
        except Exception as exc:
            logger.warning("Failed to persist hub_settings.json: %s", exc)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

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
            except Exception as exc:
                logger.warning("Failed to start local TLS listener: %s", exc)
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
            if self.bound_webdav_port:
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
                auth_token=self.config.relay_auth_token,
            )
            await self.relay_client.start()

        if self._should_auto_check_web_ota():
            self._web_ota_bg_task = asyncio.create_task(self._auto_check_web_ota())

    def _spawn_bg_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task[Any]) -> None:
            self._bg_tasks.discard(t)
            if not t.cancelled():
                try:
                    exc = t.exception()
                    if exc is not None:
                        logger.debug("Hub background task error: %s", exc)
                except Exception:
                    pass

        task.add_done_callback(_done)
        return task

    async def stop(self) -> None:
        if self._web_ota_bg_task is not None:
            self._web_ota_bg_task.cancel()
            try:
                await self._web_ota_bg_task
            except (asyncio.CancelledError, Exception):
                pass
            self._web_ota_bg_task = None
        auth_tasks = list(self._relay_auth_tasks.values())
        self._relay_auth_tasks.clear()
        for task in auth_tasks:
            if not task.done():
                task.cancel()
        if auth_tasks:
            await asyncio.gather(*auth_tasks, return_exceptions=True)
        bg_tasks = list(self._bg_tasks)
        self._bg_tasks.clear()
        for task in bg_tasks:
            if not task.done():
                task.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        if self.relay_client is not None:
            await self.relay_client.stop()
        if self._udp_discovery is not None:
            self._udp_discovery.stop()
        if self._bonjour is not None:
            self._bonjour.stop()

        for bws in list(self._browser_clients):
            await bws.close()
        self._browser_clients.clear()

        await self._mount_manager.stop()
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
        if not self._logging_closed:
            self._logging_closed = True
            close_logging("hub", state_dir=self.config.state_dir)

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
        app.on_response_prepare.append(self._on_response_prepare)
        app.router.add_get("/ws/peer", self.handle_ws_peer)
        app.router.add_get("/ws/client", self.handle_ws_client)
        register_all_routes(app, self)
        return app

    async def _on_response_prepare(
        self,
        request: web.Request,
        response: web.StreamResponse,
    ) -> None:
        _ = request
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Content-Security-Policy", HUB_CSP)

    @staticmethod
    def _client_ip(request: web.Request) -> str:
        return (request.remote or "unknown").strip() or "unknown"

    def _is_direct_loopback(self, request: web.Request) -> bool:
        if request.headers.get("X-NoBorders-Via-Relay") == self._internal_relay_secret:
            return False
        if request.headers.get("X-NoBorders-Via-Relay"):
            return False
        remote = request.remote or ""
        return remote in {"127.0.0.1", "::1"}

    def _extract_token(self, request: web.Request, *, allow_query: bool = True) -> Optional[str]:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        if hdr := request.headers.get("X-NoBorders-Token"):
            return hdr.strip()
        if allow_query:
            if qtok := request.query.get("token"):
                return qtok.strip()
        return None

    def _authenticate(self, request: web.Request, *, allow_query_token: bool = True) -> Optional[dict[str, Any]]:
        token = self._extract_token(request, allow_query=allow_query_token)
        if token and secrets.compare_digest(token, self._local_admin_token):
            return {"role": "mac_admin", "id": self.identity.device_id, "name": self.identity.device_name}
        if token:
            peer = self.pair_store.verify_token(token)
            if peer is not None:
                return {"role": "peer", "id": peer.peer_id, "name": peer.name, "peer": peer}
        return None

    @staticmethod
    def _match_media_route(path: str) -> Optional[tuple[str, str]]:
        if path in {"/api/mac/fs/download", "/api/mac/fs/thumbnail"} or path.startswith("/api/mac/fs/hls/"):
            return ("mac", "")
        m = _PEER_MEDIA_ROUTE_RE.fullmatch(path)
        if m:
            return ("peer", urllib.parse.unquote(m.group(1)))
        return None

    def mint_media_token(
        self,
        *,
        role: str,
        principal_id: str,
        principal_name: str,
        side: str,
        peer_id: str,
        path: str,
        ttl_seconds: int = 300,
    ) -> tuple[str, float]:
        ttl = max(30, min(int(ttl_seconds or 300), 3600))
        exp = time.time() + ttl
        payload = {
            "role": role,
            "id": principal_id,
            "name": principal_name,
            "side": side,
            "peer_id": peer_id or "",
            "path": normalize_vpath(path),
            "exp": exp,
        }
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        payload_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        sig = hmac.new(self._media_token_secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
        return f"m1.{payload_b64}.{sig_b64}", exp

    def verify_media_token(
        self,
        token: str,
        *,
        expected_side: str,
        expected_peer_id: str,
        expected_path: str,
    ) -> Optional[dict[str, Any]]:
        parts = (token or "").strip().split(".")
        if len(parts) != 3 or parts[0] != "m1":
            return None
        _, payload_b64, sig_b64 = parts
        expected_sig = hmac.new(self._media_token_secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        expected_sig_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
        if not hmac.compare_digest(sig_b64, expected_sig_b64):
            return None
        try:
            padded = payload_b64 + "=" * (-len(payload_b64) % 4)
            payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        try:
            exp = float(payload.get("exp") or 0.0)
        except (TypeError, ValueError):
            return None
        if exp < time.time():
            return None
        if payload.get("side") != expected_side:
            return None
        if (payload.get("peer_id") or "") != (expected_peer_id or ""):
            return None
        if normalize_vpath(str(payload.get("path") or "")) != normalize_vpath(expected_path):
            return None

        role = str(payload.get("role") or "")
        rid = str(payload.get("id") or "")
        rname = str(payload.get("name") or "")
        if role == "mac_admin":
            if rid != self.identity.device_id:
                return None
            return {"role": "mac_admin", "id": rid, "name": rname or self.identity.device_name}
        if role == "peer":
            peer = self.pair_store.get_peer(rid)
            if peer is None:
                return None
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
            if request.query.get("media_token"):
                return web.json_response(
                    {"error": "forbidden", "message": "Media tokens are not valid on this endpoint"},
                    status=403,
                )
            return await handler(request)

        media_target = self._match_media_route(path)
        if media_target is not None:
            if request.query.get("token"):
                return web.json_response(
                    {
                        "error": "bearer_query_forbidden",
                        "message": "Use Authorization header or media_token on media routes",
                    },
                    status=401,
                )
            mtok = (request.query.get("media_token") or "").strip()
            if mtok:
                expected_side, expected_peer_id = media_target
                principal = self.verify_media_token(
                    mtok,
                    expected_side=expected_side,
                    expected_peer_id=expected_peer_id,
                    expected_path=request.query.get("path", ""),
                )
                if principal is None:
                    return web.json_response(
                        {"error": "unauthorized", "message": "Invalid or expired media token"},
                        status=401,
                    )
            else:
                principal = self._authenticate(request, allow_query_token=False)
                if principal is None:
                    return web.json_response({"error": "unauthorized", "message": "Pairing required"}, status=401)
        else:
            if request.query.get("media_token"):
                return web.json_response(
                    {"error": "forbidden", "message": "Media tokens are only valid on media routes"},
                    status=403,
                )
            principal = self._authenticate(request, allow_query_token=True)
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
        dl_dir = WEB_STATIC_DIR / "downloads"
        gradle_rel_dir = PROJECT_ROOT / "mobile" / "android" / "app" / "build" / "outputs" / "apk" / "release"
        gradle_dbg_dir = PROJECT_ROOT / "mobile" / "android" / "app" / "build" / "outputs" / "apk" / "debug"
        fixed_candidates = [
            dl_dir / "NoBorders.apk",
            dl_dir / "app-universal-release.apk",
            dl_dir / "app-universal-debug.apk",
            gradle_rel_dir / "app-universal-release.apk",
            gradle_dbg_dir / "app-universal-debug.apk",
            gradle_dbg_dir / "app-debug.apk",
        ]
        for p in fixed_candidates:
            if p.exists() and p.is_file():
                return p
        for search_dir in (dl_dir, gradle_rel_dir, gradle_dbg_dir):
            if not search_dir.is_dir():
                continue
            for pattern in ("app-arm64-v8a-*.apk", "app-armeabi-v7a-*.apk"):
                matches = sorted(search_dir.glob(pattern))
                for m in matches:
                    if m.is_file():
                        return m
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
        primary_https = next((u for u in lan_urls if u.startswith("https://")), None)
        primary_http = next((u for u in lan_urls if u.startswith("http://")), None)
        if self.tls_cert_sha256 and primary_https:
            primary_lan = primary_https
        else:
            primary_lan = primary_http or (lan_urls[0] if lan_urls else None)
        relay_base = self._effective_relay_url()
        relay_web_url = f"{relay_base.rstrip('/')}/r/{self.identity.device_id}/" if relay_base else None
        if primary_lan:
            qr_lan_url = f"{primary_lan}/?pair_token={ch.pair_token}"
            if primary_lan.startswith("https://") and self.tls_cert_sha256:
                qr_lan_url += f"&tls_cert_sha256={self.tls_cert_sha256}"
        else:
            qr_lan_url = None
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

    # --- WebDAV mount hooks & delegates (preserved on MacHubServer for monkeypatching) ---

    @staticmethod
    def _win32_creation_flags() -> int:
        return WebDAVMountManager.win32_creation_flags()

    @staticmethod
    def _extract_win32_drive(text: str) -> Optional[str]:
        return WebDAVMountManager.extract_win32_drive(text)

    @staticmethod
    def _parse_windows_net_use(output: str) -> dict[str, str]:
        return WebDAVMountManager.parse_windows_net_use(output)

    @staticmethod
    def _win_remote_matches_url(remote: str, webdav_url: str) -> bool:
        return WebDAVMountManager.win_remote_matches_url(remote, webdav_url)

    @staticmethod
    def _win32_unc_for_webdav(webdav_url: str) -> Optional[str]:
        return WebDAVMountManager.win32_unc_for_webdav(webdav_url)

    @staticmethod
    def _parse_webdav_mounts() -> dict[str, str]:
        return WebDAVMountManager.parse_webdav_mounts()

    @staticmethod
    def _unmount_path_sync(mount_point: Path) -> None:
        WebDAVMountManager.unmount_path_sync(mount_point)

    @staticmethod
    def _safe_mount_key(mount_point: Path) -> str:
        return WebDAVMountManager.safe_mount_key(mount_point)

    @staticmethod
    def _is_path_webdav_mounted_sync(mount_point: Path) -> bool:
        return WebDAVMountManager.is_path_webdav_mounted_sync(mount_point)

    @staticmethod
    def _cleanup_stale_windows_mounts_sync(webdav_port: int = 8769) -> None:
        WebDAVMountManager.cleanup_stale_windows_mounts_sync(webdav_port)

    @staticmethod
    def _cleanup_stale_finder_mounts_sync(drives_dir: Path) -> None:
        WebDAVMountManager.cleanup_stale_finder_mounts_sync(drives_dir)

    @staticmethod
    def _mount_win32_webdav_sync(
        webdav_url: str,
        prev_path: Optional[Path],
    ) -> tuple[bool, Optional[Path], Optional[str]]:
        return WebDAVMountManager.mount_win32_webdav_sync(webdav_url, prev_path)

    @staticmethod
    def _mount_webdav_sync(
        folder_name: str,
        webdav_url: str,
        mount_point: Path,
        prev_path: Optional[Path],
    ) -> tuple[bool, Optional[str]]:
        return WebDAVMountManager.mount_webdav_sync(folder_name, webdav_url, mount_point, prev_path)

    def _finder_mount_name(self, device_id: str) -> str:
        return self._mount_manager.finder_mount_name(device_id)

    def _cached_webdav_mounts(self) -> dict[str, str]:
        return self._mount_manager.cached_webdav_mounts()

    def _is_mount_active_cached(self, mount_point: Path) -> bool:
        return self._mount_manager.is_mount_active_cached(mount_point)

    async def unmount_peer_from_finder(self, device_id: str) -> None:
        await self._mount_manager.unmount_peer_from_finder(device_id)

    async def mount_peer_in_finder(self, device_id: str, *, open_window: bool = True) -> dict[str, Any]:
        return await self._mount_manager.mount_peer_in_finder(device_id, open_window=open_window)

    async def _auto_mount_peer_task(self, peer_id: str) -> None:
        await self._mount_manager.auto_mount_peer_task(peer_id)

    def _schedule_finder_unmount(self, peer_id: str) -> None:
        self._mount_manager.schedule_finder_unmount(peer_id)

    # --- Storage scoping & Transfer delegates ---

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

    def _iter_multipart_parts(self, request: web.Request, target_dir: str):
        return self._transfer_manager.iter_multipart_parts(request, target_dir)

    def _resumable_part_path(self, real_path: Path, vpath: str, total_size: int) -> Path:
        return self._transfer_manager.resumable_part_path(real_path, vpath, total_size)

    def _require_connected_peer(self, peer_id: str) -> ConnectedPhonePeer:
        return self._peer_manager.require_connected_peer(peer_id)

    async def _wait_for_peer(self, peer_id: str, timeout: float = 25.0) -> Optional[ConnectedPhonePeer]:
        return await self._peer_manager.wait_for_peer(peer_id, timeout=timeout)

    def stream_peer_file_range(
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
        return self._transfer_manager.stream_peer_file_range(
            peer_id,
            vpath,
            start,
            end,
            use_binary_threshold=use_binary_threshold,
            binary_slice_bytes=binary_slice_bytes,
            reconnect_timeout=reconnect_timeout,
            max_stalled_retries=max_stalled_retries,
        )

    async def _list_device_dir(self, device: str, vpath: str, mac_storage: Any = None) -> dict[str, Any]:
        return await self._transfer_manager.list_device_dir(device, vpath, mac_storage=mac_storage)

    async def _stat_device(self, device: str, vpath: str, mac_storage: Any = None) -> dict[str, Any]:
        return await self._transfer_manager.stat_device(device, vpath, mac_storage=mac_storage)

    async def _mkdir_device(self, device: str, vpath: str, mac_storage: Any = None) -> None:
        await self._transfer_manager.mkdir_device(device, vpath, mac_storage=mac_storage)

    async def _delete_device(self, device: str, vpath: str, mac_storage: Any = None) -> None:
        await self._transfer_manager.delete_device(device, vpath, mac_storage=mac_storage)

    async def _transfer_file(
        self,
        src_device: str,
        src_path: str,
        dst_device: str,
        dst_path: str,
        transfer_id: str,
        mac_storage: Any = None,
    ) -> None:
        await self._transfer_manager.transfer_file(
            src_device, src_path, dst_device, dst_path, transfer_id, mac_storage=mac_storage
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
        return await self._transfer_manager.transfer_recursive(
            src_device, src_path, dst_device, dst_dir, transfer_id, mac_storage=mac_storage
        )

    # --- Peer lifecycle & Clipboard ---

    def _peers_payload(self) -> list[dict[str, Any]]:
        return self._peer_manager.peers_payload()

    async def disconnect_and_revoke_peer(self, peer_id: str, *, notify_peer: bool = True) -> bool:
        return await self._peer_manager.disconnect_and_revoke_peer(peer_id, notify_peer=notify_peer)

    def _is_peer_readonly(self, peer_id: str) -> bool:
        if not peer_id:
            return False
        peer = self.pair_store.get_peer(peer_id)
        return bool(peer and peer.readonly)

    async def _close_duplicate_live_peers(self, canonical_peer_id: str) -> None:
        await self._peer_manager.close_duplicate_live_peers(canonical_peer_id)

    async def _on_clipboard_change(self, entry: ClipboardEntry) -> None:
        payload = {"entry": entry.to_dict(), "history": self.clipboard.list_history()[:15]}
        await self._broadcast_browser_event("clipboard.changed", payload)
        for peer in list(self.connected_peers.values()):
            if peer.peer_id == entry.source_id:
                continue
            try:
                await peer.rpc.notify("clipboard.changed", {"entry": entry.to_dict()})
            except Exception as exc:
                logger.debug("Failed to push clipboard.changed to peer=%s: %s", peer.peer_id, exc)

    def _register_mac_rpc_handlers(self, rpc: RpcPeer, peer: PairedPeer) -> None:
        self._peer_manager.register_mac_rpc_handlers(rpc, peer)

    async def _activate_peer_connection(
        self,
        peer: PairedPeer,
        rpc: RpcPeer,
        transport: str,
        device_info: Optional[dict[str, Any]] = None,
        close_fn: Optional[Callable[[], Any]] = None,
        ack_payload: Optional[dict[str, Any]] = None,
        send_ack: Optional[Callable[[str], Any]] = None,
    ) -> ConnectedPhonePeer:
        return await self._peer_manager.activate_peer_connection(
            peer,
            rpc,
            transport,
            device_info=device_info,
            close_fn=close_fn,
            ack_payload=ack_payload,
            send_ack=send_ack,
        )

    def _negotiate_e2ee_rpc(
        self,
        peer_obj: PairedPeer,
        auth_msg: dict[str, Any],
        send_fn: Callable[[str], Any],
    ) -> tuple[RpcPeer, dict[str, Any]]:
        """Configure RpcPeer (E2EE v2 ephemeral or v1 static) and build peer_auth_ok."""
        static_key = peer_obj.shared_key()
        ack_payload: dict[str, Any] = {
            "type": "peer_auth_ok",
            "mac_id": self.identity.device_id,
            "mac_name": self.identity.device_name,
            "peer_id": peer_obj.peer_id,
            "e2ee": static_key is not None,
            "readonly": peer_obj.readonly,
            "tls_cert_sha256": self.tls_cert_sha256,
        }
        if static_key is None:
            rpc = RpcPeer(send_fn, e2ee_key=None, peer_id=peer_obj.peer_id)
            return rpc, ack_payload

        eph_pub_b64 = auth_msg.get("ephemeral_pub_b64")
        if isinstance(eph_pub_b64, str) and eph_pub_b64.strip():
            eph_priv, my_eph_pub_b64 = generate_ecdh_keypair()
            session_key = derive_session_key(
                static_key,
                eph_priv,
                eph_pub_b64.strip(),
                self.identity.device_id,
                peer_obj.peer_id,
            )
            rpc = RpcPeer(
                send_fn,
                e2ee_key=session_key,
                peer_id=peer_obj.peer_id,
                e2ee_version=2,
                send_dir="h2p",
                recv_dir="p2h",
            )
            ack_payload["e2ee_v"] = 2
            ack_payload["ephemeral_pub_b64"] = my_eph_pub_b64
        else:
            rpc = RpcPeer(send_fn, e2ee_key=static_key, peer_id=peer_obj.peer_id, e2ee_version=1)
        return rpc, ack_payload

    async def handle_ws_peer(self, request: web.Request) -> web.StreamResponse:
        allowed, retry_after = self.peer_ws_rate_limiter.allow(self._client_ip(request))
        if not allowed:
            return web.json_response(
                {"error": "rate_limited", "message": "Too many peer WebSocket connections"},
                status=429,
                headers={"Retry-After": str(retry_after)},
            )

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

            raw_dev_info = auth_msg.get("device_info")
            dev_info = raw_dev_info if isinstance(raw_dev_info, dict) else {}
            static_key = peer_obj.shared_key()
            e2ee_requested = auth_msg.get("e2ee", True) is True
            is_via_relay = bool(
                self._internal_relay_secret
                and hmac.compare_digest(
                    request.headers.get("X-NoBorders-Via-Relay", ""),
                    self._internal_relay_secret,
                )
            )

            if static_key is not None:
                if not e2ee_requested:
                    await ws.send_str(json.dumps({"type": "peer_auth_error", "error": "e2ee_required"}))
                    await ws.close(code=4003, message=b"E2EE required")
                    return ws
                if is_via_relay:
                    eph_pub_b64 = auth_msg.get("ephemeral_pub_b64")
                    if not isinstance(eph_pub_b64, str) or not eph_pub_b64.strip():
                        await ws.send_str(json.dumps({"type": "peer_auth_error", "error": "e2ee_v2_required"}))
                        await ws.close(code=4003, message=b"E2EE v2 required")
                        return ws
            else:
                stored_ct = (peer_obj.client_type or "").strip().lower()
                claimed_ct = str(dev_info.get("client_type") or "").strip().lower()
                is_web_bridge = stored_ct == "web" and claimed_ct in {"", "web"}
                if is_via_relay or request.secure or not is_web_bridge:
                    await ws.send_str(json.dumps({"type": "peer_auth_error", "error": "e2ee_required"}))
                    await ws.close(code=4003, message=b"E2EE required")
                    return ws

            try:
                rpc, ack_payload = self._negotiate_e2ee_rpc(peer_obj, auth_msg, ws.send_str)
            except Exception as exc:
                logger.warning("E2EE key negotiation failed for peer=%s: %s", peer_obj.peer_id, exc)
                await ws.send_str(json.dumps({"type": "peer_auth_error", "error": "invalid_ephemeral_key"}))
                await ws.close(code=4003, message=b"Invalid ephemeral key")
                return ws

            if is_via_relay and ack_payload.get("e2ee_v") != 2:
                await ws.send_str(json.dumps({"type": "peer_auth_error", "error": "e2ee_v2_required"}))
                await ws.close(code=4003, message=b"E2EE v2 required")
                return ws

            async def _close_ws() -> None:
                if not ws.closed:
                    await ws.close(code=4003, message=b"Unlinked")

            self.pair_store.enrich_peer(
                peer_obj.peer_id,
                name=dev_info.get("device_name"),
                platform=dev_info.get("platform"),
                hardware_id=dev_info.get("hardware_id"),
                device_model=dev_info.get("device_model"),
                client_type=dev_info.get("client_type") or ("web" if dev_info.get("browser_bridge") else None),
                device_fingerprint=dev_info.get("device_fingerprint"),
                ip=request.remote,
            )
            peer_obj = self.pair_store.get_peer(peer_obj.peer_id) or peer_obj
            await self._activate_peer_connection(
                peer_obj,
                rpc,
                transport="relay" if is_via_relay else "lan",
                device_info=dev_info,
                close_fn=_close_ws,
                ack_payload=ack_payload,
                send_ack=ws.send_str,
            )

            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    await rpc.handle_raw(msg.data)
                elif msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                    logger.debug(
                        "WS peer=%s ended: type=%s close_code=%s",
                        peer_obj.peer_id,
                        msg.type,
                        ws.close_code,
                    )
                    break
        except Exception as exc:
            pid_label = peer_obj.peer_id if peer_obj is not None else "unknown"
            logger.debug("WS peer=%s exception: %s", pid_label, exc)
        finally:
            if rpc is not None:
                rpc.close()
            if peer_obj is not None:
                cur = self.connected_peers.get(peer_obj.peer_id)
                if cur is not None and cur.rpc is rpc:
                    del self.connected_peers[peer_obj.peer_id]
                    if self.config.auto_mount_finder or peer_obj.peer_id in self._mounted_finder_paths:
                        self._schedule_finder_unmount(peer_obj.peer_id)
                    await self._broadcast_browser_event("peers.changed", {"peers": self._peers_payload()})
        return ws

    async def handle_ws_client(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=4 * 1024 * 1024, heartbeat=25.0)
        await ws.prepare(request)
        principal = request.get(PRINCIPAL_KEY) or {}
        self._browser_clients[ws] = principal
        try:
            latest = self.clipboard.latest()
            init_data: dict[str, Any] = {
                "clipboard": {
                    "auto_sync": self.clipboard.auto_sync,
                    "latest": latest.to_dict() if latest else None,
                    "history": self.clipboard.list_history()[:15],
                },
                "relay_connected": bool(self.relay_client and self.relay_client.connected),
            }
            if principal.get("role") == "mac_admin":
                init_data.update(
                    {
                        "peers": self._peers_payload(),
                        "auto_mount_finder": self.config.auto_mount_finder,
                        "allow_permanent_delete": bool(self.config.allow_permanent_delete),
                        "roots": self.storage.list_roots_entries(),
                        "default_access_policy": dict(self.pair_store.default_access_policy),
                    }
                )
            else:
                pid = str(principal.get("id") or "")
                init_data.update(
                    {
                        "peers": [p for p in self._peers_payload() if p.get("peer_id") == pid],
                        "roots": self._scoped_storage_for_peer(pid).list_roots_entries(),
                    }
                )
            await ws.send_str(json.dumps({"event": "init", "data": init_data}))
            async for msg in ws:
                if msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                    break
        finally:
            self._browser_clients.pop(ws, None)
        return ws

    async def _broadcast_browser_event(
        self,
        event: str,
        data: dict[str, Any],
        *,
        admin_only: bool = False,
        peer_id: Optional[str] = None,
    ) -> None:
        if not self._browser_clients:
            return
        base_payload = json.dumps({"event": event, "data": data})
        dead: list[web.WebSocketResponse] = []
        for ws, principal in list(self._browser_clients.items()):
            if ws.closed:
                dead.append(ws)
                continue
            role = principal.get("role")
            pid = str(principal.get("id") or "")
            if admin_only and role != "mac_admin":
                continue
            if peer_id is not None and role != "mac_admin" and pid != peer_id:
                continue
            payload = base_payload
            if event == "peers.changed" and role != "mac_admin":
                # Peer clients only ever see their own session; never omit entirely.
                scoped = {"peers": [p for p in data.get("peers", []) if p.get("peer_id") == pid]}
                payload = json.dumps({"event": event, "data": scoped})
            try:
                await ws.send_str(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._browser_clients.pop(ws, None)

    async def _on_relay_peer_open(self, session_id: str, transport: RelayTunnelTransport) -> None:
        # Cap total active relay sessions so one peer cannot exhaust the tunnel.
        if len(self._relay_sessions) >= 256:
            await transport.close()
            return
        rpc = RpcPeer(transport.send_text, e2ee_key=None, peer_id="")
        self._relay_sessions[session_id] = (transport, rpc, None)

        async def _auth_timeout() -> None:
            try:
                await asyncio.sleep(15.0)
            except asyncio.CancelledError:
                return
            entry = self._relay_sessions.get(session_id)
            if entry is None:
                return
            _, _, active_peer_id = entry
            if active_peer_id is None:
                logger.warning("Relay session %s did not authenticate in time; closing", session_id)
                await transport.close()
                self._relay_sessions.pop(session_id, None)

        task = asyncio.create_task(_auth_timeout())
        self._relay_auth_tasks[session_id] = task
        task.add_done_callback(lambda _t: self._relay_auth_tasks.pop(session_id, None))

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
                await transport.close()
                self._relay_sessions.pop(session_id, None)
                return
            if peer.shared_key() is None or auth_msg.get("e2ee", True) is not True:
                await transport.send_text(json.dumps({"type": "peer_auth_error", "error": "e2ee_required"}))
                await transport.close()
                self._relay_sessions.pop(session_id, None)
                return
            eph_pub_b64 = auth_msg.get("ephemeral_pub_b64")
            if not isinstance(eph_pub_b64, str) or not eph_pub_b64.strip():
                await transport.send_text(json.dumps({"type": "peer_auth_error", "error": "e2ee_v2_required"}))
                await transport.close()
                self._relay_sessions.pop(session_id, None)
                return

            try:
                negotiated_rpc, ack_payload = self._negotiate_e2ee_rpc(peer, auth_msg, transport.send_text)
            except Exception as exc:
                logger.warning("Relay E2EE key negotiation failed for peer=%s: %s", peer.peer_id, exc)
                await transport.send_text(json.dumps({"type": "peer_auth_error", "error": "invalid_ephemeral_key"}))
                await transport.close()
                self._relay_sessions.pop(session_id, None)
                return

            rpc.set_e2ee_key(
                negotiated_rpc.e2ee_key,
                e2ee_version=negotiated_rpc.e2ee_version,
                send_dir=negotiated_rpc.send_dir,
                recv_dir=negotiated_rpc.recv_dir,
            )
            rpc.peer_id = peer.peer_id
            self._relay_sessions[session_id] = (transport, rpc, peer.peer_id)
            auth_task = self._relay_auth_tasks.pop(session_id, None)
            if auth_task is not None:
                auth_task.cancel()

            raw_dev_info = auth_msg.get("device_info")
            dev_info = raw_dev_info if isinstance(raw_dev_info, dict) else {}
            self.pair_store.enrich_peer(
                peer.peer_id,
                name=dev_info.get("device_name"),
                platform=dev_info.get("platform"),
                hardware_id=dev_info.get("hardware_id"),
                device_model=dev_info.get("device_model"),
                client_type=dev_info.get("client_type") or ("web" if dev_info.get("browser_bridge") else None),
                device_fingerprint=dev_info.get("device_fingerprint"),
            )
            peer = self.pair_store.get_peer(peer.peer_id) or peer
            await self._activate_peer_connection(
                peer,
                rpc,
                transport="relay",
                device_info=dev_info,
                close_fn=transport.close,
                ack_payload=ack_payload,
                send_ack=transport.send_text,
            )
            return

        try:
            await rpc.handle_raw(raw_payload)
        except Exception as exc:
            logger.warning("Relay RPC frame error for peer=%s session=%s: %s", active_peer_id, session_id, exc)
            await self._on_relay_peer_close(session_id)
            await transport.close()

    async def _on_relay_peer_close(self, session_id: str) -> None:
        auth_task = self._relay_auth_tasks.pop(session_id, None)
        if auth_task is not None and not auth_task.done():
            auth_task.cancel()
        entry = self._relay_sessions.pop(session_id, None)
        if entry is None:
            return
        _, rpc, peer_id = entry
        rpc.close()
        if peer_id:
            cur = self.connected_peers.get(peer_id)
            if cur is not None and cur.rpc is rpc:
                del self.connected_peers[peer_id]
                if self.config.auto_mount_finder or peer_id in self._mounted_finder_paths:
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
                pop_sig_b64=msg.get("pop_sig_b64"),
                pop_ts=msg.get("pop_ts"),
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

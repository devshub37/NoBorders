"""Unified NoBorders Hub server (REST, WebSockets, TLS, Discovery, WebDAV, Relay)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from aiohttp import web

from ..core.config import MacConfig
from ..core.crypto import cert_sha256_fingerprint, ensure_local_tls_cert
from ..core.discovery import BonjourAdvertiser, UdpDiscoveryResponder, get_local_ipv4_interfaces
from ..core.identity import DeviceIdentity, PairedPeer, PairStore
from ..core.mkv_hls import MkvHlsCache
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
)
from .clipboard import ClipboardEntry, ClipboardManager
from .relay_client import RelayTunnelClient, RelayTunnelTransport
from .routes import register_all_routes
from .webdav import WebDAVBridge

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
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
    """Central Hub managing host storage, connected phone peers, clipboard, WebDAV & relay."""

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
        app.router.add_get("/ws/peer", self.handle_ws_peer)
        app.router.add_get("/ws/client", self.handle_ws_client)
        register_all_routes(app, self)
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
        candidates = [
            WEB_STATIC_DIR / "downloads" / "NoBorders.apk",
            PROJECT_ROOT / "mobile" / "android" / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk",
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
                        if exc.code == "method_not_found" or (exc.status == 404 and "stream_push" in exc.message):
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

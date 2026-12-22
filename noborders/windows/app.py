"""Native Windows Desktop Hub application for NoBorders (zero console window).

Runs ``MacHubServer`` in-process inside a background asyncio event loop thread
and renders a DPI-aware Obsidian / White / Saddle Brown Tkinter interface
with crisp full-quiet-zone QR pairing, 6-digit PIN, Explorer auto-mount controls,
folder sharing, relay settings, telemetry strip, and shared clipboard.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import importlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import webbrowser
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional

import qrcode
from PIL import Image, ImageDraw

from .. import __version__
from ..core.config import MacConfig, PhoneAgentConfig, RootSpec, default_host_roots, default_state_dir
from ..core.discovery import discover_lan_macs, get_local_ipv4_interfaces
from ..core.rpc import write_remote_file_bytes
from ..core.updater import (
    GITHUB_REPO,
    check_for_updates,
    download_verified_asset,
    launch_windows_updater,
    normalize_version_str,
    should_notify_update,
    should_prompt_update,
    stage_windows_update,
)
from ..mac.server import WEB_STATIC_DIR, MacHubServer
from ..phone.agent import PhonePeerAgent

THEME = {
    "obsidian": "#110F0D",
    "charcoal": "#241F1A",
    "charcoal_hover": "#352D26",
    "white": "#FFFFFF",
    "ivory": "#F8F5F0",
    "linen": "#EFEAE2",
    "linen_hover": "#E5DDD2",
    "border": "#E4DDD3",
    "border_strong": "#CFC4B4",
    "ink": "#14110E",
    "muted": "#6F6256",
    "brown": "#7D4E2D",
    "brown_hover": "#935C36",
    "brown_soft": "#F3EAE2",
    "green": "#1F6E43",
    "green_soft": "#E7F4EC",
    "danger": "#9B2C2C",
    "danger_soft": "#FCECEC",
    "amber": "#8A5300",
    "amber_soft": "#FDF4E3",
}


@dataclass
class CustomRootEntry:
    id: str
    name: str
    path: str


@dataclass
class DesktopSettings:
    relay_url: str = ""
    public_relay_url: str = ""
    device_name: str = ""
    auto_mount_finder: bool = True
    minimize_to_tray: bool = True
    run_at_startup: bool = False
    last_notified_update_version: str = ""
    dismissed_update_prompt_version: str = ""
    skipped_update_version: str = ""
    recent_options: list[str] = field(default_factory=list)
    custom_roots: list[CustomRootEntry] = field(default_factory=list)

    @classmethod
    def settings_path(cls, state_dir: Optional[Path] = None) -> Path:
        base = state_dir or default_state_dir()
        primary = base / "desktop_settings.json"
        legacy = base / "app_settings.json"
        if not primary.exists() and legacy.exists():
            return legacy
        return primary

    @classmethod
    def load(cls, state_dir: Optional[Path] = None) -> "DesktopSettings":
        path = cls.settings_path(state_dir)
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            roots = [
                CustomRootEntry(
                    id=str(item.get("id", "")),
                    name=str(item.get("name", "")),
                    path=str(item.get("path", "")),
                )
                for item in raw.get("custom_roots", [])
                if isinstance(item, dict) and item.get("path")
            ]
            recent = [
                str(item).strip()
                for item in (raw.get("recent_options") or [])
                if isinstance(item, str) and item.strip()
            ][:8]
            return cls(
                relay_url=str(raw.get("relay_url", "") or ""),
                public_relay_url=str(raw.get("public_relay_url", "") or ""),
                device_name=str(raw.get("device_name", "") or ""),
                auto_mount_finder=bool(raw.get("auto_mount_finder", True)),
                minimize_to_tray=bool(raw.get("minimize_to_tray", True)),
                run_at_startup=bool(raw.get("run_at_startup", False)),
                last_notified_update_version=str(raw.get("last_notified_update_version", "") or ""),
                dismissed_update_prompt_version=str(raw.get("dismissed_update_prompt_version", "") or ""),
                skipped_update_version=str(raw.get("skipped_update_version", "") or ""),
                recent_options=recent,
                custom_roots=roots,
            )
        except Exception:
            return cls()

    def record_recent(self, label: str, max_items: int = 8) -> None:
        clean = str(label or "").strip()
        if not clean:
            return
        self.recent_options = [clean] + [x for x in self.recent_options if x != clean]
        self.recent_options = self.recent_options[:max_items]

    def save(self, state_dir: Optional[Path] = None) -> Path:
        base = state_dir or default_state_dir()
        base.mkdir(parents=True, exist_ok=True)
        path = base / "desktop_settings.json"
        payload = asdict(self)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path


_WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def windows_startup_command(executable: Optional[str] = None, frozen: Optional[bool] = None) -> str:
    exe = executable or sys.executable
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if is_frozen:
        return f'"{exe}"'
    return f'"{exe}" -m noborders.windows.app'


def is_windows_startup_enabled(app_name: str = "NoBorders") -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, app_name)
            return bool(val)
    except OSError:
        return False


def set_windows_startup(
    enabled: bool,
    *,
    app_name: str = "NoBorders",
    command: Optional[str] = None,
) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, command or windows_startup_command())
            else:
                try:
                    winreg.DeleteValue(key, app_name)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def select_qr_lan_urls(lan_urls: list[str]) -> list[str]:
    http_urls = [u for u in lan_urls if str(u).startswith("http://")]
    return http_urls or list(lan_urls)


def build_media_player_url(port: int, *, peer_id: Optional[str] = None, browse: bool = False) -> str:
    """Return the local NoBorders Media Player URL served by the embedded hub."""
    from urllib.parse import urlencode

    base = f"http://127.0.0.1:{int(port)}/static/player.html"
    params: dict[str, str] = {}
    if peer_id:
        params["peer"] = str(peer_id)
    if browse:
        params["browse"] = "1"
    return f"{base}?{urlencode(params)}" if params else base


def launch_media_player_window(url: str) -> None:
    """Open the Media Player in a chromeless Edge/Chrome app window, or default browser."""
    import shutil
    import subprocess

    if sys.platform == "win32":
        candidates = [
            shutil.which("msedge"),
            shutil.which("chrome"),
            str(Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe"),
            str(Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe"),
            str(Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe"),
            str(Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe"),
        ]
        for exe in candidates:
            if exe and Path(exe).is_file():
                try:
                    subprocess.Popen(
                        [exe, f"--app={url}", "--window-size=1080,680"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
                except OSError:
                    pass
    webbrowser.open(url)


def build_qr_pil_image(text: str, size: int = 232) -> Image.Image:
    """Render an unclipped Obsidian-on-White QR code with exact integer module size."""
    qr = qrcode.QRCode(
        box_size=1,
        border=4,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
    )
    qr.add_data(text or "https://noborders.local")
    qr.make(fit=True)

    modules = len(qr.modules) + 8  # 4-module quiet zone on each side
    box = max(2, size // max(1, modules))
    qr.box_size = box
    rendered = qr.make_image(
        fill_color=THEME["obsidian"],
        back_color=THEME["white"],
    ).convert("RGB")

    rw, rh = rendered.size
    canvas_size = max(size, rw, rh)
    canvas = Image.new("RGB", (canvas_size, canvas_size), THEME["white"])
    offset = ((canvas_size - rw) // 2, (canvas_size - rh) // 2)
    canvas.paste(rendered, offset)
    if canvas_size != size:
        canvas = canvas.resize((size, size), Image.Resampling.NEAREST)
    return canvas


def build_app_icon_image(size: int = 128) -> Image.Image:
    """Render the NoBorders Obsidian/White/Brown bridge icon."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = max(2, int(size * 0.06))
    rad = max(6, int(size * 0.22))
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=rad,
        fill=(17, 15, 13, 255),
        outline=(125, 78, 45, 255),
        width=max(2, size // 32),
    )
    draw.rounded_rectangle(
        [int(size * 0.22), int(size * 0.30), int(size * 0.56), int(size * 0.66)],
        radius=max(3, size // 12),
        fill=(255, 255, 255, 255),
    )
    draw.rounded_rectangle(
        [int(size * 0.44), int(size * 0.34), int(size * 0.78), int(size * 0.70)],
        radius=max(3, size // 12),
        fill=(125, 78, 45, 255),
        outline=(17, 15, 13, 255),
        width=max(2, size // 36),
    )
    return img


def build_qr_target_url(
    mode: str,
    *,
    selected_lan_url: Optional[str],
    pairing: dict[str, Any],
    fallback_local_url: str,
) -> str:
    """Resolve the QR code payload URL for LAN, Relay, or Mobile App mode."""
    pair_token = str(pairing.get("pair_token") or "")
    if mode == "relay":
        relay_qr = pairing.get("qr_relay_url")
        if relay_qr:
            return str(relay_qr)
        return fallback_local_url
    if mode == "get_app":
        base = (selected_lan_url or pairing.get("relay_web_url") or fallback_local_url).rstrip("/")
        return f"{base}/?get_app=1"
    if selected_lan_url and pair_token:
        return f"{selected_lan_url.rstrip('/')}/?pair_token={pair_token}"
    return str(pairing.get("qr_lan_url") or pairing.get("qr_relay_url") or fallback_local_url)


def compute_dpi_layout(screen_w: int, screen_h: int, dpi: float) -> dict[str, int | float]:
    """Compute DPI-safe window, column, and QR sizes that never clip on laptop screens."""
    scale = max(1.0, min(2.25, dpi / 96.0 if dpi > 0 else 1.0))

    def s(px: int) -> int:
        return max(1, int(round(px * scale)))

    win_w = min(max(s(920), screen_w - s(64)), s(1140))
    win_h = min(max(s(640), screen_h - s(84)), s(790))
    win_w = min(win_w, max(640, screen_w - 24))
    win_h = min(win_h, max(540, screen_h - 48))

    min_w = min(s(840), max(700, win_w - 80))
    min_h = min(s(560), max(480, win_h - 80))
    left_w = min(s(368), max(310, int(win_w * 0.35)))
    # Leave generous room for title, tabs, URL, route chip, and PIN card inside left column
    qr_size = max(168, min(s(216), win_h - s(460), left_w - s(64)))

    return {
        "scale": scale,
        "win_w": win_w,
        "win_h": win_h,
        "min_w": min_w,
        "min_h": min_h,
        "left_w": left_w,
        "qr_size": qr_size,
    }


def _roots_from_settings(settings: DesktopSettings) -> list[RootSpec]:
    roots = default_host_roots()
    seen = {r.path.resolve() for r in roots}
    for idx, entry in enumerate(settings.custom_roots):
        p = Path(entry.path).expanduser()
        if not p.exists() or not p.is_dir():
            continue
        resolved = p.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        rid = entry.id or f"custom_{idx}"
        while any(r.id == rid for r in roots):
            rid = f"{rid}_{idx}"
        roots.append(RootSpec(id=rid, name=entry.name or resolved.name or "Shared", path=resolved))
    return roots


class HubController:
    """Manages an in-process ``MacHubServer`` in a dedicated asyncio thread."""

    def __init__(
        self,
        state_dir: Optional[Path] = None,
        *,
        port: int = 8765,
        tls_port: int = 8766,
        webdav_port: int = 8769,
        enable_bonjour: bool = True,
    ) -> None:
        self.state_dir = state_dir or default_state_dir()
        self.port = port
        self.tls_port = tls_port
        self.webdav_port = webdav_port
        self.enable_bonjour = enable_bonjour
        self.settings = DesktopSettings.load(self.state_dir)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._hub: Optional[MacHubServer] = None
        self._peer_agent: Optional[PhonePeerAgent] = None
        self._ready_ev = threading.Event()
        self._lock = threading.Lock()
        self.last_error: Optional[str] = None
        self.update_status: Optional[dict[str, Any]] = None
        self.update_error: Optional[str] = None
        self.update_checking: bool = False
        self.update_last_checked_at: float = 0.0
        self.update_poll_interval_sec: float = 15.0 * 60.0
        self._startup_update_checked: bool = False
        self._update_check_inflight: bool = False
        self.folder_permissions: list[dict[str, str]] = []

    def check_folder_permissions(self, roots: Optional[list[RootSpec]] = None) -> list[dict[str, str]]:
        """Probe all shareable folders upfront so blocked paths surface immediately."""
        target_roots = list(roots) if roots is not None else _roots_from_settings(self.settings)
        results: list[dict[str, str]] = []
        for spec in target_roots:
            path_obj = Path(spec.path)
            status = "granted"
            try:
                if not path_obj.exists():
                    status = "missing"
                else:
                    with os.scandir(path_obj) as it:
                        next(it, None)
            except PermissionError:
                status = "denied"
            except OSError:
                status = "denied"
            results.append(
                {
                    "id": str(spec.id),
                    "name": str(spec.name),
                    "path": str(path_obj),
                    "status": status,
                }
            )
        with self._lock:
            self.folder_permissions = results
        return results

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready_ev.clear()
        self.last_error = None
        self._thread = threading.Thread(target=self._run_thread, name="noborders-hub", daemon=True)
        self._thread.start()
        self._ready_ev.wait(timeout=8.0)

    def _build_config(self) -> MacConfig:
        cfg = MacConfig(
            host="0.0.0.0",
            port=self.port,
            tls_port=self.tls_port,
            enable_tls=self.tls_port >= 0,
            webdav_port=self.webdav_port,
            enable_webdav=self.webdav_port >= 0,
            auto_mount_finder=(sys.platform in {"darwin", "win32"} and self.settings.auto_mount_finder),
            relay_url=self.settings.relay_url.strip() or None,
            public_relay_url=(self.settings.public_relay_url or self.settings.relay_url).strip() or None,
            state_dir=self.state_dir,
            roots=_roots_from_settings(self.settings),
            enable_bonjour=self.enable_bonjour,
        )
        if self.settings.device_name.strip():
            cfg.device_name = self.settings.device_name.strip()
        return cfg

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        hub = MacHubServer(self._build_config())
        try:
            loop.run_until_complete(hub.start())
            client_dir = self.state_dir / "client"
            if (client_dir / "pairing.json").exists():
                agent = self._build_peer_agent(hub)
                if agent.pairing.get("auth_token"):
                    self._peer_agent = agent
                    loop.run_until_complete(agent.start())
            with self._lock:
                self._hub = hub
                self.last_error = None
            try:
                self.check_folder_permissions(list(hub.config.roots))
            except Exception:
                pass
            self._ready_ev.set()
            loop.run_forever()
        except Exception as exc:
            self.last_error = str(exc)
            self._ready_ev.set()
        finally:
            try:
                if self._peer_agent is not None:
                    loop.run_until_complete(self._peer_agent.stop())
            except Exception:
                pass
            try:
                if self._hub is not None:
                    loop.run_until_complete(self._hub.stop())
            except Exception:
                pass
            with self._lock:
                self._peer_agent = None
                self._hub = None
            loop.close()

    def _build_peer_agent(
        self,
        hub: Optional[MacHubServer] = None,
        *,
        mac_url: Optional[str] = None,
        relay_url: Optional[str] = None,
        mac_device_id: Optional[str] = None,
    ) -> PhonePeerAgent:
        async def _on_remote_clip(entry: dict[str, Any]) -> None:
            if hub is None or not entry:
                return
            kind = str(entry.get("kind") or "text")
            if kind == "image" and entry.get("image_b64"):
                await hub.clipboard.set_clipboard(
                    str(entry.get("text") or "[Image]"),
                    kind="image",
                    image_b64=str(entry["image_b64"]),
                    source_id=str(entry.get("source_id") or "remote"),
                    source_name=str(entry.get("source_name") or "Remote Device"),
                    update_system=True,
                    broadcast=False,
                )
            elif entry.get("text"):
                await hub.clipboard.set_clipboard(
                    str(entry["text"]),
                    source_id=str(entry.get("source_id") or "remote"),
                    source_name=str(entry.get("source_name") or "Remote Device"),
                    update_system=True,
                    broadcast=False,
                )

        cfg = PhoneAgentConfig(
            state_dir=self.state_dir / "client",
            roots=_roots_from_settings(self.settings),
            lan_urls=[mac_url] if mac_url else [],
            relay_url=(relay_url or self.settings.relay_url or "").strip() or None,
            mac_device_id=(mac_device_id or "").strip() or None,
        )
        if self.settings.device_name.strip():
            cfg.device_name = self.settings.device_name.strip()
        return PhonePeerAgent(cfg, on_clipboard=_on_remote_clip)

    def stop(self) -> None:
        loop = self._loop
        if loop and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=4.0)
        self._thread = None
        self._loop = None

    def restart(self) -> None:
        self.stop()
        self.start()

    def submit(self, coro_factory: Callable[[MacHubServer], Coroutine[Any, Any, Any]], timeout: float = 8.0) -> Any:
        loop = self._loop
        with self._lock:
            hub = self._hub
        if not loop or not loop.is_running() or hub is None:
            raise RuntimeError(self.last_error or "Hub is starting...")
        fut = asyncio.run_coroutine_threadsafe(coro_factory(hub), loop)
        return fut.result(timeout=timeout)

    def check_updates(
        self,
        *,
        force: bool = False,
        manifest_url: Optional[str] = None,
        api_url: Optional[str] = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Check for the latest Windows release and cache the result."""
        with self._lock:
            cached = self.update_status
            if not force and cached is not None:
                return dict(cached)
            self.update_checking = True
            self.update_error = None

        async def _check(h: MacHubServer) -> dict[str, Any]:
            info = await check_for_updates(
                current_version=__version__,
                platform_key="windows",
                manifest_url=manifest_url,
                api_url=api_url,
            )
            h._update_cache = {
                "version": info["latest_version"],
                "tag": info["tag"],
                "release_notes_url": info["release_notes_url"],
                "published_at": info.get("published_at", ""),
                "assets": info.get("assets") or {},
            }
            h._update_cache_ts = float(info.get("checked_at") or 0.0)
            return info

        try:
            info = self.submit(_check, timeout=timeout)
            with self._lock:
                self.update_status = info
                self.update_error = None
                self.update_checking = False
                self.update_last_checked_at = time.monotonic()
            return dict(info)
        except Exception as exc:
            with self._lock:
                self.update_error = str(exc)
                self.update_checking = False
                self.update_last_checked_at = time.monotonic()
            raise

    def mark_update_notified(self, version: str) -> None:
        clean = normalize_version_str(version)
        if not clean:
            return
        with self._lock:
            if normalize_version_str(self.settings.last_notified_update_version).lower() == clean.lower():
                return
            self.settings.last_notified_update_version = clean
            self.settings.save(self.state_dir)

    def dismiss_update_prompt(self, version: str, *, skip: bool = False) -> None:
        clean = normalize_version_str(version)
        if not clean:
            return
        with self._lock:
            self.settings.dismissed_update_prompt_version = clean
            if skip:
                self.settings.skipped_update_version = clean
            self.settings.save(self.state_dir)

    def clear_update_suppression(self, version: str) -> None:
        clean = normalize_version_str(version)
        if not clean:
            return
        changed = False
        with self._lock:
            if normalize_version_str(self.settings.skipped_update_version).lower() == clean.lower():
                self.settings.skipped_update_version = ""
                changed = True
            if normalize_version_str(self.settings.dismissed_update_prompt_version).lower() == clean.lower():
                self.settings.dismissed_update_prompt_version = ""
                changed = True
            if changed:
                self.settings.save(self.state_dir)

    def check_updates_if_stale(
        self,
        *,
        min_interval_sec: Optional[float] = None,
        on_done: Optional[Callable[[Optional[dict[str, Any]], Optional[str]], None]] = None,
    ) -> bool:
        interval = self.update_poll_interval_sec if min_interval_sec is None else max(5.0, float(min_interval_sec))
        with self._lock:
            if self._update_check_inflight or self.update_checking:
                return False
            if self.update_last_checked_at > 0.0 and (time.monotonic() - self.update_last_checked_at) < interval:
                return False
        return self.check_updates_async(force=True, on_done=on_done)

    def check_updates_async(
        self,
        *,
        force: bool = False,
        on_done: Optional[Callable[[Optional[dict[str, Any]], Optional[str]], None]] = None,
        manifest_url: Optional[str] = None,
        api_url: Optional[str] = None,
        timeout: float = 15.0,
    ) -> bool:
        """Check for updates on a background daemon thread (throttled once per launch unless forced)."""
        with self._lock:
            if not force and self._startup_update_checked:
                return False
            if self._update_check_inflight or self.update_checking:
                return False
            self._startup_update_checked = True
            self._update_check_inflight = True

        def _worker() -> None:
            info: Optional[dict[str, Any]] = None
            err: Optional[str] = None
            try:
                info = self.check_updates(
                    force=force,
                    manifest_url=manifest_url,
                    api_url=api_url,
                    timeout=timeout,
                )
            except Exception as exc:
                err = str(exc)
            finally:
                with self._lock:
                    self._update_check_inflight = False
            if on_done is not None:
                on_done(info, err)

        threading.Thread(target=_worker, name="noborders-update-check", daemon=True).start()
        return True

    def download_update_asset(
        self,
        asset: dict[str, Any],
        *,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        timeout: float = 300.0,
    ) -> dict[str, Any]:
        """Download and SHA-256 verify a release asset into ``state_dir/updates``."""
        url = str(asset.get("url") or "").strip()
        if not url:
            raise ValueError("Missing update download URL")
        filename = Path(str(asset.get("filename") or "NoBorders-Windows.zip")).name or "NoBorders-Windows.zip"
        expected_sha = str(asset.get("sha256") or "").strip().lower() or None
        dest_path = self.state_dir.expanduser().resolve() / "updates" / filename

        async def _download(_h: MacHubServer) -> dict[str, Any]:
            return await download_verified_asset(
                url,
                dest_path,
                expected_sha256=expected_sha,
                progress_cb=progress_cb,
            )

        return self.submit(_download, timeout=timeout)

    def stage_and_launch_windows_update(
        self,
        zip_path: Path,
        *,
        app_dir: Optional[Path] = None,
        target_exe: Optional[Path] = None,
        pid: Optional[int] = None,
        launch: bool = True,
    ) -> Path:
        """Stage a verified Windows zip and optionally spawn the detached PowerShell swapper."""
        exe_path = (target_exe or Path(sys.executable)).resolve()
        install_dir = (app_dir or exe_path.parent).resolve()
        ps_script = stage_windows_update(
            zip_path,
            install_dir,
            exe_path,
            os.getpid() if pid is None else int(pid),
            self.state_dir,
        )
        if launch:
            launch_windows_updater(ps_script)
        return ps_script

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            hub = self._hub
            upd = dict(self.update_status) if self.update_status is not None else None
            upd_err = self.update_error
            upd_checking = self.update_checking
        if hub is None or not self._loop or not self._loop.is_running():
            return {
                "online": False,
                "error": self.last_error,
                "version": __version__,
                "mac_name": self.settings.device_name or "This PC",
                "port": 8765,
                "webdav_port": None,
                "lan_urls": [],
                "interfaces": [],
                "pairing": {},
                "peers": [],
                "roots": [],
                "clipboard_history": [],
                "relay_url": self.settings.relay_url.strip() or None,
                "relay_connected": False,
                "auto_mount_finder": self.settings.auto_mount_finder,
                "linked_remote": None,
                "default_access_policy": {"readonly": True, "allowed_roots": None, "allowed_paths": None, "denied_paths": []},
                "folder_permissions": list(self.folder_permissions),
                "update": upd,
                "update_error": upd_err,
                "update_checking": upd_checking,
            }

        async def _collect(h: MacHubServer) -> dict[str, Any]:
            ifaces = [{"name": i.name, "ip": i.ip, "kind": i.kind} for i in get_local_ipv4_interfaces()]
            agent = self._peer_agent
            linked_remote = None
            if agent is not None and agent.pairing.get("auth_token"):
                linked_remote = {
                    "mac_id": agent.pairing.get("mac_id"),
                    "mac_name": agent.pairing.get("mac_name", "Remote PC/Mac"),
                    "connected": bool(agent.connected_event.is_set()),
                    "transport": agent.active_transport,
                    "readonly": bool(agent.readonly),
                }
            return {
                "online": True,
                "error": None,
                "version": __version__,
                "mac_id": h.identity.device_id,
                "mac_name": h.identity.device_name,
                "platform": h.identity.platform,
                "port": h.bound_port,
                "webdav_port": h.bound_webdav_port,
                "lan_urls": h.get_lan_urls(),
                "interfaces": ifaces,
                "pairing": h.get_pairing_payload(),
                "peers": h._peers_payload(),
                "roots": h.storage.list_roots_entries(),
                "clipboard_history": h.clipboard.list_history(),
                "relay_url": h._effective_relay_url(),
                "relay_connected": bool(h.relay_client and h.relay_client.connected),
                "auto_mount_finder": h.config.auto_mount_finder,
                "linked_remote": linked_remote,
                "default_access_policy": dict(h.pair_store.default_access_policy),
            }

        try:
            snap = self.submit(_collect, timeout=2.0)
            with self._lock:
                snap["folder_permissions"] = list(self.folder_permissions)
                snap["update"] = dict(self.update_status) if self.update_status is not None else None
                snap["update_error"] = self.update_error
                snap["update_checking"] = self.update_checking
            return snap
        except Exception as exc:
            return {
                "online": False,
                "error": str(exc),
                "version": __version__,
                "mac_name": self.settings.device_name or "This PC",
                "port": 8765,
                "webdav_port": None,
                "lan_urls": [],
                "interfaces": [],
                "pairing": {},
                "peers": [],
                "roots": [],
                "clipboard_history": [],
                "relay_url": self.settings.relay_url.strip() or None,
                "relay_connected": False,
                "auto_mount_finder": self.settings.auto_mount_finder,
                "linked_remote": None,
                "default_access_policy": {"readonly": True, "allowed_roots": None, "allowed_paths": None, "denied_paths": []},
                "folder_permissions": list(self.folder_permissions),
                "update": upd,
                "update_error": upd_err,
                "update_checking": upd_checking,
            }


def _redirect_headless_stdio() -> None:
    """Prevent crashes when pythonw / --windowed launches with None stdout/stderr."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        log_dir = default_state_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = (log_dir / "noborders-windows.log").open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh  # type: ignore[assignment]
        if sys.stderr is None:
            sys.stderr = fh  # type: ignore[assignment]
    except Exception:
        pass


def run_smoke_test(out_path: Optional[Path] = None) -> dict[str, Any]:
    """Verify bundled imports, web assets, PIL ImageTk, and in-process Hub startup."""
    for mod_name in ("tkinter", "PIL.ImageTk", "aiohttp", "cryptography", "qrcode"):
        importlib.import_module(mod_name)

    if not WEB_STATIC_DIR.exists() or not (WEB_STATIC_DIR / "index.html").exists():
        raise FileNotFoundError(f"Bundled web UI missing at {WEB_STATIC_DIR}")

    with tempfile.TemporaryDirectory() as tmp:
        ctrl = HubController(
            state_dir=Path(tmp),
            port=0,
            tls_port=0,
            webdav_port=-1,
            enable_bonjour=False,
        )
        ctrl.start()
        try:
            snap = ctrl.snapshot()
            if not snap.get("online"):
                raise RuntimeError(snap.get("error") or "Hub did not come online")
            pin = str((snap.get("pairing") or {}).get("pin") or "")
            if len(pin) != 6:
                raise RuntimeError(f"Invalid pairing PIN: {pin!r}")
            qr_img = build_qr_pil_image(f"http://127.0.0.1:{snap['port']}/?pin={pin}", 220)
            if qr_img.size != (220, 220):
                raise RuntimeError("Unexpected QR image size")
        finally:
            ctrl.stop()

    result = {
        "ok": True,
        "web_dir": str(WEB_STATIC_DIR),
        "port": snap["port"],
        "platform": snap.get("platform"),
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(f"OK {json.dumps(result)}\n", encoding="utf-8")
    return result


def launch_gui() -> None:
    """Start the DPI-aware Tkinter Windows Desktop Hub UI."""
    _redirect_headless_stdio()
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
        except Exception:
            pass

    import tkinter as tk
    from tkinter import filedialog, messagebox
    from PIL import ImageTk

    controller = HubController()
    controller.start()

    root = tk.Tk()
    root.title("NoBorders")

    dpi = float(root.winfo_fpixels("1i"))
    layout = compute_dpi_layout(root.winfo_screenwidth(), root.winfo_screenheight(), dpi)
    scale = float(layout["scale"])

    def s(px: int) -> int:
        return max(1, int(round(px * scale)))

    win_w = int(layout["win_w"])
    win_h = int(layout["win_h"])
    pos_x = max(0, (root.winfo_screenwidth() - win_w) // 2)
    pos_y = max(0, (root.winfo_screenheight() - win_h) // 2)
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
    root.minsize(int(layout["min_w"]), int(layout["min_h"]))
    root.configure(bg=THEME["ivory"])

    icon_img = build_app_icon_image(s(128))
    icon_tk = ImageTk.PhotoImage(icon_img)
    root.iconphoto(True, icon_tk)
    root._icon_ref = icon_tk  # type: ignore[attr-defined]

    badge_logo_tk = ImageTk.PhotoImage(build_app_icon_image(s(28)))
    root._badge_logo_ref = badge_logo_tk  # type: ignore[attr-defined]

    font_family = "Segoe UI" if sys.platform == "win32" else "Helvetica Neue"
    mono_family = "Consolas" if sys.platform == "win32" else "Menlo"
    mono_font = (mono_family, 10)

    state: dict[str, Any] = {
        "qr_mode": "lan",
        "selected_lan_idx": 0,
        "last_qr_text": "",
        "qr_photo": None,
        "qr_size": int(layout["qr_size"]),
        "snapshot": {},
        "toast_after": None,
        "toast_anim_after": None,
        "startup_update_triggered": False,
        "ui_freq": {},
    }
    update_dialog_ref: dict[str, Any] = {"dlg": None, "refresh": None}
    settings_update_refresh_ref: dict[str, Optional[Callable[[], None]]] = {"fn": None}

    def _bump_ui_freq(key: str, threshold: int = 3) -> bool:
        counts = state["ui_freq"]
        counts[key] = int(counts.get(key, 0)) + 1
        return counts[key] > threshold

    def styled_button(
        parent: tk.Misc,
        *,
        text: str,
        command: Callable[[], None],
        bg: str,
        fg: str,
        hover_bg: Optional[str] = None,
        font_size: int = 10,
        bold: bool = True,
        padx: int = 12,
        pady: int = 6,
    ) -> tk.Button:
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            font=(font_family, font_size, "bold" if bold else "normal"),
            fg=fg,
            bg=bg,
            activebackground=hover_bg or bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=s(padx),
            pady=s(pady),
            cursor="hand2",
            highlightthickness=0,
        )
        btn._nb_base_bg = bg  # type: ignore[attr-defined]
        btn._nb_base_fg = fg  # type: ignore[attr-defined]
        btn._nb_base_hover = hover_bg or bg  # type: ignore[attr-defined]
        btn._nb_base_text = text  # type: ignore[attr-defined]
        btn._nb_confirm_active = False  # type: ignore[attr-defined]
        if hover_bg:
            btn.bind("<Enter>", lambda _e: None if getattr(btn, "_nb_confirm_active", False) else btn.configure(bg=hover_bg))
            btn.bind("<Leave>", lambda _e: None if getattr(btn, "_nb_confirm_active", False) else btn.configure(bg=bg))
        return btn

    def pulse_confirm_button(btn: Optional[tk.Button], ok_text: str = "✓ Copied") -> None:
        """Tip 01 + 03: Transition button into emerald confirmation pulse with checkmark."""
        if btn is None:
            return
        try:
            if not btn.winfo_exists():
                return
        except Exception:
            return
        prior_after = getattr(btn, "_nb_confirm_after", None)
        if prior_after is not None:
            try:
                root.after_cancel(prior_after)
            except Exception:
                pass
        btn._nb_confirm_active = True  # type: ignore[attr-defined]
        ok_bg = THEME["ok"]
        btn.configure(
            text=ok_text,
            bg=ok_bg,
            fg=THEME["white"],
            activebackground=ok_bg,
            activeforeground=THEME["white"],
            highlightbackground=ok_bg,
            highlightthickness=2,
        )
        root.after(140, lambda: btn.winfo_exists() and getattr(btn, "_nb_confirm_active", False) and btn.configure(highlightthickness=0))

        def _restore() -> None:
            btn._nb_confirm_active = False  # type: ignore[attr-defined]
            btn._nb_confirm_after = None  # type: ignore[attr-defined]
            try:
                if btn.winfo_exists():
                    base_bg = getattr(btn, "_nb_base_bg", THEME["obsidian"])
                    base_fg = getattr(btn, "_nb_base_fg", THEME["white"])
                    base_hover = getattr(btn, "_nb_base_hover", base_bg)
                    base_text = getattr(btn, "_nb_base_text", "")
                    btn.configure(
                        text=base_text,
                        bg=base_bg,
                        fg=base_fg,
                        activebackground=base_hover,
                        activeforeground=base_fg,
                        highlightthickness=0,
                    )
            except Exception:
                pass

        btn._nb_confirm_after = root.after(1350, _restore)  # type: ignore[attr-defined]

    def copy_to_clipboard(text: str, label: str = "Copied", btn: Optional[tk.Button] = None) -> None:
        if not text:
            return
        root.clipboard_clear()
        root.clipboard_append(text)
        pulse_confirm_button(btn, "✓ Copied")
        show_toast(label)

    # --- Toast Notification Pill ---
    toast_lbl = tk.Label(
        root,
        text="",
        font=(font_family, 9, "bold"),
        fg=THEME["white"],
        bg=THEME["obsidian"],
        padx=s(14),
        pady=s(7),
    )

    def show_toast(msg: str) -> None:
        if state["toast_after"] is not None:
            root.after_cancel(state["toast_after"])
        if state["toast_anim_after"] is not None:
            try:
                root.after_cancel(state["toast_anim_after"])
            except Exception:
                pass
            state["toast_anim_after"] = None
        toast_lbl.configure(text=msg)
        # Tip 05 + 07: Slide-up reveal on infrequent toasts; instantaneous on rapid repeats.
        if _bump_ui_freq("toast", threshold=4):
            toast_lbl.place(relx=0.5, rely=0.96, anchor="s")
            toast_lbl.lift()
        else:
            steps = [0.992, 0.982, 0.972, 0.964, 0.960]

            def _step(idx: int = 0) -> None:
                toast_lbl.place(relx=0.5, rely=steps[idx], anchor="s")
                toast_lbl.lift()
                if idx + 1 < len(steps):
                    state["toast_anim_after"] = root.after(18, lambda: _step(idx + 1))
                else:
                    state["toast_anim_after"] = None

            _step(0)
        state["toast_after"] = root.after(2400, toast_lbl.place_forget)

    # --- Top Bar (no fixed height clipping) ---
    topbar = tk.Frame(root, bg=THEME["obsidian"], padx=s(18), pady=s(11))
    topbar.pack(fill="x", side="top")

    brand_frame = tk.Frame(topbar, bg=THEME["obsidian"])
    brand_frame.pack(side="left")

    tk.Label(
        brand_frame,
        image=badge_logo_tk,
        bg=THEME["obsidian"],
    ).pack(side="left", padx=(0, s(10)))

    title_stack = tk.Frame(brand_frame, bg=THEME["obsidian"])
    title_stack.pack(side="left")

    title_row = tk.Frame(title_stack, bg=THEME["obsidian"])
    title_row.pack(anchor="w")
    tk.Label(
        title_row,
        text="NoBorders",
        font=(font_family, 14, "bold"),
        fg=THEME["white"],
        bg=THEME["obsidian"],
    ).pack(side="left")

    status_pill = tk.Label(
        title_row,
        text="Starting...",
        font=(font_family, 8, "bold"),
        fg=THEME["white"],
        bg=THEME["brown"],
        padx=s(8),
        pady=s(2),
    )
    status_pill.pack(side="left", padx=(s(10), 0))

    version_pill = styled_button(
        title_row,
        text=f"v{__version__}",
        command=lambda: open_update_dialog(parent=root, auto_check=True),
        bg=THEME["charcoal"],
        fg="#D8CFC4",
        hover_bg=THEME["charcoal_hover"],
        font_size=8,
        bold=False,
        padx=8,
        pady=2,
    )
    version_pill.pack(side="left", padx=(s(6), 0))

    update_pill = styled_button(
        title_row,
        text="",
        command=lambda: open_update_dialog(parent=root, auto_check=False),
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        font_size=8,
        padx=8,
        pady=2,
    )

    device_lbl = tk.Label(
        title_stack,
        text="Starting Hub...",
        font=(font_family, 9),
        fg="#C8BFB3",
        bg=THEME["obsidian"],
    )
    device_lbl.pack(anchor="w")

    actions_frame = tk.Frame(topbar, bg=THEME["obsidian"])
    actions_frame.pack(side="right")

    auto_mount_var = tk.BooleanVar(value=controller.settings.auto_mount_finder)

    def on_toggle_auto_mount() -> None:
        val = bool(auto_mount_var.get())
        controller.settings.auto_mount_finder = val
        controller.settings.save(controller.state_dir)

        async def _apply(h: MacHubServer) -> None:
            h.config.auto_mount_finder = val
            if val and h.bound_webdav_port and sys.platform in {"darwin", "win32"}:
                for pid in list(h.connected_peers.keys()):
                    asyncio.create_task(h._auto_mount_peer_task(pid))

        try:
            controller.submit(_apply)
            show_toast("Explorer auto-open enabled" if val else "Explorer auto-open paused")
        except Exception as exc:
            messagebox.showerror("NoBorders", str(exc))

    tk.Checkbutton(
        actions_frame,
        text="Auto-Open Explorer",
        variable=auto_mount_var,
        command=on_toggle_auto_mount,
        font=(font_family, 9, "bold"),
        fg=THEME["white"],
        bg=THEME["obsidian"],
        activebackground=THEME["obsidian"],
        activeforeground=THEME["white"],
        selectcolor=THEME["brown"],
        highlightthickness=0,
        cursor="hand2",
    )

    def stage_dialog_focus(dlg: tk.Toplevel) -> None:
        """Tip 02 + 06: Step back the main window while staging focus on modal dialog."""
        try:
            root.attributes("-alpha", 0.93)
        except Exception:
            pass
        if not _bump_ui_freq("modal_reveal", threshold=4):
            try:
                dlg.attributes("-alpha", 0.86)
                for step_i, a in enumerate((0.91, 0.96, 1.0), start=1):
                    dlg.after(step_i * 20, lambda val=a: dlg.winfo_exists() and dlg.attributes("-alpha", val))
            except Exception:
                pass

        def _restore_root(event: Any = None) -> None:
            if event is not None and event.widget is not dlg:
                return
            try:
                root.attributes("-alpha", 1.0)
            except Exception:
                pass

        dlg.bind("<Destroy>", _restore_root, add="+")

    def center_dialog(dlg: tk.Toplevel, w: int, h: int) -> None:
        dlg.update_idletasks()
        dw, dh = s(w), s(h)
        dx = root.winfo_x() + max(0, (root.winfo_width() - dw) // 2)
        dy = root.winfo_y() + max(0, (root.winfo_height() - dh) // 2)
        dlg.geometry(f"{dw}x{dh}+{dx}+{dy}")
        stage_dialog_focus(dlg)

    def _default_releases_url() -> str:
        return f"https://github.com/{GITHUB_REPO}/releases/latest"

    def _open_releases_url(url: Optional[str]) -> None:
        target = str(url or "").strip()
        if not target.startswith(("https://", "http://")):
            target = _default_releases_url()
        webbrowser.open(target)

    def maybe_notify_and_prompt_update() -> None:
        with controller._lock:
            upd = dict(controller.update_status) if controller.update_status is not None else None
            skipped = controller.settings.skipped_update_version
            last_notified = controller.settings.last_notified_update_version
            dismissed = controller.settings.dismissed_update_prompt_version
        if not upd or not upd.get("update_available"):
            return
        latest = normalize_version_str(str(upd.get("latest_version") or ""))
        if not latest:
            return
        if should_notify_update(latest, skipped, last_notified):
            controller.mark_update_notified(latest)
            ic = tray_icon_ref.get("icon")
            if ic is not None:
                try:
                    ic.notify(
                        f"NoBorders v{latest} has been released (installed: v{__version__}). Click to update or dismiss.",
                        f"NoBorders Update Available · v{latest}",
                    )
                except Exception:
                    pass
        if should_prompt_update(latest, force=False, skipped_version=skipped, dismissed_version=dismissed):
            existing = update_dialog_ref.get("dlg")
            if existing is None:
                open_update_dialog(parent=root, auto_check=False)

    def refresh_update_ui() -> None:
        with controller._lock:
            upd = dict(controller.update_status) if controller.update_status is not None else None
        if upd and upd.get("update_available"):
            latest = str(upd.get("latest_version") or "").strip().lstrip("vV")
            update_pill.configure(text=f"Update v{latest}" if latest else "Update Available")
            if not update_pill.winfo_ismapped():
                update_pill.pack(side="left", padx=(s(8), 0), after=version_pill)
        else:
            if update_pill.winfo_ismapped():
                update_pill.pack_forget()

        settings_cb = settings_update_refresh_ref.get("fn")
        if settings_cb is not None:
            try:
                settings_cb()
            except Exception:
                pass

        dlg_refresh = update_dialog_ref.get("refresh")
        if dlg_refresh is not None:
            try:
                dlg_refresh()
            except Exception:
                pass

    def _schedule_update_ui_refresh(*, notify_user: bool = False) -> None:
        def _run() -> None:
            refresh_update_ui()
            if notify_user:
                maybe_notify_and_prompt_update()

        try:
            root.after(0, _run)
        except Exception:
            pass

    def trigger_update_check(*, force: bool = False, clear_suppression: bool = False) -> None:
        if clear_suppression:
            with controller._lock:
                cur_upd = dict(controller.update_status) if controller.update_status is not None else None
            if cur_upd and cur_upd.get("latest_version"):
                controller.clear_update_suppression(str(cur_upd["latest_version"]))
        started = controller.check_updates_async(
            force=force,
            on_done=lambda _info, _err: _schedule_update_ui_refresh(notify_user=True),
        )
        if started:
            refresh_update_ui()

    def open_update_dialog(
        parent: Optional[tk.Misc] = None,
        *,
        auto_check: bool = False,
    ) -> None:
        existing = update_dialog_ref.get("dlg")
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    if auto_check and not controller.update_checking:
                        trigger_update_check(force=True)
                    elif update_dialog_ref.get("refresh"):
                        update_dialog_ref["refresh"]()
                    return
            except Exception:
                pass
            update_dialog_ref["dlg"] = None
            update_dialog_ref["refresh"] = None

        parent_win = parent if parent is not None else root
        upd_dlg = tk.Toplevel(parent_win)
        upd_dlg.title("NoBorders Update")
        upd_dlg.configure(bg=THEME["ivory"])
        upd_dlg.transient(parent_win)
        upd_dlg.grab_set()
        center_dialog(upd_dlg, 500, 360)

        install_state: dict[str, Any] = {
            "busy": False,
            "status_text": "",
            "last_pct": -1,
            "last_bytes": 0,
            "btn_sig": None,
        }

        def dismiss_update_choice(*, skip: bool = False) -> None:
            with controller._lock:
                cur_upd = dict(controller.update_status) if controller.update_status is not None else None
            if cur_upd and cur_upd.get("update_available") and cur_upd.get("latest_version"):
                controller.dismiss_update_prompt(str(cur_upd["latest_version"]), skip=skip)
            close_update_dialog()
            refresh_update_ui()

        def close_update_dialog() -> None:
            if install_state["busy"]:
                return
            update_dialog_ref["dlg"] = None
            update_dialog_ref["refresh"] = None
            try:
                upd_dlg.destroy()
            except Exception:
                pass
            if parent_win is not root:
                try:
                    if parent_win.winfo_exists():
                        parent_win.grab_set()
                        parent_win.focus_set()
                except Exception:
                    pass

        upd_dlg.protocol("WM_DELETE_WINDOW", lambda: dismiss_update_choice(skip=False))
        upd_dlg.bind("<Escape>", lambda _e: dismiss_update_choice(skip=False))

        hdr = tk.Frame(upd_dlg, bg=THEME["ivory"])
        hdr.pack(fill="x", padx=s(18), pady=(s(16), s(10)))
        tk.Label(
            hdr,
            text="NoBorders Update",
            font=(font_family, 13, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(side="left")
        badge_lbl = tk.Label(
            hdr,
            text="Checking…",
            font=(font_family, 8, "bold"),
            fg=THEME["brown"],
            bg=THEME["brown_soft"],
            padx=s(9),
            pady=s(3),
        )
        badge_lbl.pack(side="right")

        ver_card = tk.Frame(
            upd_dlg,
            bg=THEME["white"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(14),
            pady=s(12),
        )
        ver_card.pack(fill="x", padx=s(18), pady=(0, s(10)))

        cur_row = tk.Frame(ver_card, bg=THEME["white"])
        cur_row.pack(fill="x", pady=(0, s(6)))
        tk.Label(
            cur_row,
            text="Current Version",
            font=(font_family, 9, "bold"),
            fg=THEME["muted"],
            bg=THEME["white"],
        ).pack(side="left")
        tk.Label(
            cur_row,
            text=f"v{__version__}",
            font=(mono_family, 10, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(side="right")

        lat_row = tk.Frame(ver_card, bg=THEME["white"])
        lat_row.pack(fill="x", pady=(0, s(6)))
        tk.Label(
            lat_row,
            text="Latest Version",
            font=(font_family, 9, "bold"),
            fg=THEME["muted"],
            bg=THEME["white"],
        ).pack(side="left")
        latest_lbl = tk.Label(
            lat_row,
            text="Checking…",
            font=(mono_family, 10, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        )
        latest_lbl.pack(side="right")

        asset_lbl = tk.Label(
            ver_card,
            text="",
            font=(font_family, 9),
            fg=THEME["muted"],
            bg=THEME["white"],
            anchor="w",
            justify="left",
            wraplength=s(430),
        )
        asset_lbl.pack(fill="x")

        note_box = tk.Frame(
            upd_dlg,
            bg=THEME["linen"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(12),
            pady=s(10),
        )
        note_box.pack(fill="x", padx=s(18), pady=(0, s(12)))
        note_lbl = tk.Label(
            note_box,
            text="",
            font=(font_family, 9, "bold"),
            fg=THEME["ink"],
            bg=THEME["linen"],
            anchor="w",
            justify="left",
            wraplength=s(436),
        )
        note_lbl.pack(fill="x")

        btn_row = tk.Frame(upd_dlg, bg=THEME["ivory"])
        btn_row.pack(fill="x", padx=s(18), pady=(s(2), s(16)))

        def do_install_and_restart() -> None:
            if install_state["busy"]:
                return
            with controller._lock:
                upd = dict(controller.update_status) if controller.update_status is not None else None
            asset = (upd or {}).get("asset") or {}
            asset_url = str(asset.get("url") or "").strip()
            if not getattr(sys, "frozen", False) or not asset_url:
                return

            filename = Path(str(asset.get("filename") or "NoBorders-Windows.zip")).name or "NoBorders-Windows.zip"
            install_state["busy"] = True
            install_state["last_pct"] = -1
            install_state["last_bytes"] = 0
            install_state["status_text"] = f"Downloading {filename}…"
            render_update_dialog()

            def _on_progress(written: int, total: int) -> None:
                pct = min(100, int(written * 100 / total)) if total > 0 else -1
                if pct >= 0 and pct == install_state["last_pct"] and written < total:
                    return
                if pct < 0 and (written - install_state["last_bytes"]) < 262_144 and written > 0:
                    return
                install_state["last_pct"] = pct
                install_state["last_bytes"] = written
                if total > 0:
                    msg = f"Downloading {filename}… {pct}% ({written / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB)"
                else:
                    msg = f"Downloading {filename}… {written / (1024 * 1024):.1f} MB"

                def _ui() -> None:
                    install_state["status_text"] = msg
                    if upd_dlg.winfo_exists():
                        render_update_dialog()

                try:
                    root.after(0, _ui)
                except Exception:
                    pass

            def _install_worker() -> None:
                try:
                    meta = controller.download_update_asset(asset, progress_cb=_on_progress)
                    zip_path = Path(meta["path"])

                    def _staging_ui() -> None:
                        install_state["status_text"] = "Verified SHA-256. Staging update…"
                        if upd_dlg.winfo_exists():
                            render_update_dialog()

                    try:
                        root.after(0, _staging_ui)
                    except Exception:
                        pass

                    controller.stage_and_launch_windows_update(zip_path, launch=True)

                    def _restart_ui() -> None:
                        install_state["status_text"] = "Restarting NoBorders…"
                        if upd_dlg.winfo_exists():
                            render_update_dialog()
                        quit_app()

                    root.after(150, _restart_ui)
                except Exception as exc:
                    err_msg = str(exc)

                    def _fail_ui() -> None:
                        install_state["busy"] = False
                        install_state["status_text"] = ""
                        if upd_dlg.winfo_exists():
                            render_update_dialog()
                            messagebox.showerror("NoBorders Update", err_msg, parent=upd_dlg)

                    try:
                        root.after(0, _fail_ui)
                    except Exception:
                        pass

            threading.Thread(target=_install_worker, name="noborders-update-install", daemon=True).start()

        def render_update_dialog() -> None:
            if not upd_dlg.winfo_exists():
                return
            with controller._lock:
                upd = dict(controller.update_status) if controller.update_status is not None else None
                err = controller.update_error
                checking = controller.update_checking

            is_frozen = bool(getattr(sys, "frozen", False))
            asset = (upd or {}).get("asset") if upd else None
            has_asset_url = bool(isinstance(asset, dict) and str(asset.get("url") or "").strip())
            avail = bool((upd or {}).get("update_available"))
            notes_url = str((upd or {}).get("release_notes_url") or _default_releases_url())

            if install_state["busy"]:
                badge_lbl.configure(text="Installing…", fg=THEME["white"], bg=THEME["brown"])
                tag_txt = str((upd or {}).get("tag") or f"v{__version__}")
                latest_lbl.configure(text=tag_txt, fg=THEME["brown"])
                note_box.configure(bg=THEME["brown_soft"])
                note_lbl.configure(
                    text=install_state["status_text"] or "Installing update…",
                    fg=THEME["ink"],
                    bg=THEME["brown_soft"],
                )
            elif checking:
                badge_lbl.configure(text="Checking…", fg=THEME["brown"], bg=THEME["brown_soft"])
                if upd is not None:
                    tag_txt = str(upd.get("tag") or f"v{upd.get('latest_version', __version__)}")
                    latest_lbl.configure(text=tag_txt, fg=THEME["muted"])
                else:
                    latest_lbl.configure(text="Checking…", fg=THEME["muted"])
                asset_lbl.configure(text="Checking GitHub Releases…")
            elif err and upd is None:
                badge_lbl.configure(text="Check Failed", fg=THEME["danger"], bg=THEME["danger_soft"])
                latest_lbl.configure(text="Unavailable", fg=THEME["danger"])
                asset_lbl.configure(text=err)
            elif upd is not None:
                tag_txt = str(upd.get("tag") or f"v{upd.get('latest_version', __version__)}")
                if avail:
                    badge_lbl.configure(text="Update Available", fg=THEME["white"], bg=THEME["brown"])
                    latest_lbl.configure(text=tag_txt, fg=THEME["brown"])
                else:
                    badge_lbl.configure(text="Up to Date", fg=THEME["green"], bg=THEME["green_soft"])
                    latest_lbl.configure(text=tag_txt, fg=THEME["green"])
                if isinstance(asset, dict) and asset.get("filename"):
                    size_bytes = int(asset.get("size") or 0)
                    size_txt = f" · {size_bytes / (1024 * 1024):.1f} MB" if size_bytes > 0 else ""
                    sha_txt = str(asset.get("sha256") or "")
                    sha_part = f" · SHA-256 {sha_txt[:10]}…" if sha_txt else ""
                    asset_lbl.configure(text=f"Package: {asset['filename']}{size_txt}{sha_part}")
                else:
                    asset_lbl.configure(text="No Windows package asset attached to this release.")

            if not install_state["busy"]:
                if not is_frozen:
                    note_box.configure(bg=THEME["amber_soft"])
                    note_txt = "Source checkout — run git pull"
                    if err and upd is None:
                        note_txt += f"\n({err})"
                    elif upd is not None and not avail:
                        note_txt += " · Currently on latest release."
                    note_lbl.configure(text=note_txt, fg=THEME["amber"], bg=THEME["amber_soft"])
                elif err and upd is None:
                    note_box.configure(bg=THEME["danger_soft"])
                    note_lbl.configure(text=f"Could not reach update server: {err}", fg=THEME["danger"], bg=THEME["danger_soft"])
                elif avail and has_asset_url:
                    note_box.configure(bg=THEME["brown_soft"])
                    note_lbl.configure(
                        text="Downloads verified NoBorders-Windows.zip and restarts in-place while preserving ~/.noborders and %APPDATA% data.",
                        fg=THEME["ink"],
                        bg=THEME["brown_soft"],
                    )
                elif avail:
                    note_box.configure(bg=THEME["amber_soft"])
                    note_lbl.configure(
                        text="Windows zip asset is not available for automatic install. Open Releases Page to download.",
                        fg=THEME["amber"],
                        bg=THEME["amber_soft"],
                    )
                elif upd is not None:
                    note_box.configure(bg=THEME["green_soft"])
                    note_lbl.configure(
                        text="You are running the latest version of NoBorders.",
                        fg=THEME["green"],
                        bg=THEME["green_soft"],
                    )
                else:
                    note_box.configure(bg=THEME["linen"])
                    note_lbl.configure(text="Checking for updates…", fg=THEME["muted"], bg=THEME["linen"])

            can_install = is_frozen and avail and has_asset_url and not install_state["busy"]
            latest_clean = normalize_version_str(str((upd or {}).get("latest_version") or ""))
            btn_sig = (install_state["busy"], checking, can_install, avail, latest_clean, notes_url)
            if btn_sig == install_state["btn_sig"]:
                return
            install_state["btn_sig"] = btn_sig

            for w in btn_row.winfo_children():
                w.destroy()

            styled_button(
                btn_row,
                text="Open Releases Page",
                command=lambda u=notes_url: _open_releases_url(u),
                bg=THEME["linen"],
                fg=THEME["ink"],
                hover_bg=THEME["linen_hover"],
                font_size=9,
                bold=False,
                padx=10,
                pady=5,
            ).pack(side="left")

            if not install_state["busy"] and not checking:
                styled_button(
                    btn_row,
                    text="Check for Updates",
                    command=lambda: trigger_update_check(force=True, clear_suppression=True),
                    bg=THEME["white"],
                    fg=THEME["ink"],
                    hover_bg=THEME["linen_hover"],
                    font_size=9,
                    bold=False,
                    padx=10,
                    pady=5,
                ).pack(side="left", padx=(s(6), 0))

            if can_install:
                styled_button(
                    btn_row,
                    text="Update Now",
                    command=do_install_and_restart,
                    bg=THEME["brown"],
                    fg=THEME["white"],
                    hover_bg=THEME["brown_hover"],
                    font_size=9,
                    padx=12,
                    pady=5,
                ).pack(side="right")

            if not install_state["busy"]:
                if avail:
                    styled_button(
                        btn_row,
                        text="Not Now",
                        command=lambda: dismiss_update_choice(skip=False),
                        bg=THEME["obsidian"] if not can_install else THEME["linen"],
                        fg=THEME["white"] if not can_install else THEME["ink"],
                        hover_bg=THEME["charcoal_hover"] if not can_install else THEME["linen_hover"],
                        font_size=9,
                        bold=not can_install,
                        padx=10,
                        pady=5,
                    ).pack(side="right", padx=(0, s(6) if can_install else 0))
                    styled_button(
                        btn_row,
                        text=f"Skip v{latest_clean}" if latest_clean else "Skip Version",
                        command=lambda: dismiss_update_choice(skip=True),
                        bg=THEME["linen"],
                        fg=THEME["muted"],
                        hover_bg=THEME["linen_hover"],
                        font_size=9,
                        bold=False,
                        padx=9,
                        pady=5,
                    ).pack(side="right", padx=(0, s(6)))
                else:
                    styled_button(
                        btn_row,
                        text="Close",
                        command=close_update_dialog,
                        bg=THEME["obsidian"],
                        fg=THEME["white"],
                        hover_bg=THEME["charcoal_hover"],
                        font_size=9,
                        bold=True,
                        padx=12,
                        pady=5,
                    ).pack(side="right")

        update_dialog_ref["dlg"] = upd_dlg
        update_dialog_ref["refresh"] = render_update_dialog
        render_update_dialog()
        if auto_check and not controller.update_checking:
            trigger_update_check(force=True)

    def open_folders_dialog() -> None:
        dlg = tk.Toplevel(root)
        dlg.title("Shared Folders")
        dlg.configure(bg=THEME["ivory"])
        dlg.transient(root)
        dlg.grab_set()
        center_dialog(dlg, 560, 440)

        tk.Label(
            dlg,
            text="Folders Shared With Linked Phones",
            font=(font_family, 13, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(s(16), s(4)))
        tk.Label(
            dlg,
            text="Phones can browse, upload, stream, and manage files inside these folders.",
            font=(font_family, 9),
            fg=THEME["muted"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(0, s(10)))

        listbox = tk.Listbox(
            dlg,
            font=(font_family, 10),
            bg=THEME["white"],
            fg=THEME["ink"],
            selectbackground=THEME["brown"],
            selectforeground=THEME["white"],
            bd=0,
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
        )
        listbox.pack(fill="both", expand=True, padx=s(18), pady=(0, s(12)))

        displayed_roots: list[dict[str, Any]] = []

        def reload_roots() -> None:
            listbox.delete(0, "end")
            displayed_roots.clear()
            snap = controller.snapshot()
            for r in snap.get("roots", []):
                displayed_roots.append(r)
                tag = "Custom" if str(r.get("id", "")).startswith("custom_") else "System"
                listbox.insert("end", f" [{tag}]  {r.get('name')}   —   {r.get('real_path')}")

        def add_folder() -> None:
            chosen = filedialog.askdirectory(parent=dlg, title="Choose Folder or Drive to Share")
            if not chosen:
                return
            path_obj = Path(chosen).resolve()
            name = path_obj.name or str(path_obj)
            rid = "custom_" + ("".join(c.lower() if c.isalnum() else "_" for c in name).strip("_") or "folder")

            async def _add(h: MacHubServer) -> None:
                used = {r.id for r in h.config.roots}
                unique_id = rid
                idx = 2
                while unique_id in used:
                    unique_id = f"{rid}_{idx}"
                    idx += 1
                if not any(r.path.resolve() == path_obj for r in h.config.roots):
                    h.config.roots.append(RootSpec(id=unique_id, name=name, path=path_obj))
                    h.storage.set_roots(h.config.roots)
                    controller.settings.custom_roots.append(
                        CustomRootEntry(id=unique_id, name=name, path=str(path_obj))
                    )
                    controller.settings.save(controller.state_dir)

            try:
                controller.submit(_add)
                reload_roots()
                show_toast(f"Added shared folder: {name}")
            except Exception as exc:
                messagebox.showerror("Shared Folders", str(exc), parent=dlg)

        def remove_selected() -> None:
            sel = listbox.curselection()
            if not sel:
                return
            item = displayed_roots[sel[0]]
            rid = str(item.get("id", ""))
            if not rid.startswith("custom_"):
                messagebox.showinfo("Shared Folders", "Only custom added folders can be removed here.", parent=dlg)
                return

            async def _rm(h: MacHubServer) -> None:
                if len(h.config.roots) <= 1:
                    raise RuntimeError("At least one shared folder must remain.")
                h.config.roots = [r for r in h.config.roots if r.id != rid]
                h.storage.set_roots(h.config.roots)
                controller.settings.custom_roots = [c for c in controller.settings.custom_roots if c.id != rid]
                controller.settings.save(controller.state_dir)

            try:
                controller.submit(_rm)
                reload_roots()
            except Exception as exc:
                messagebox.showerror("Shared Folders", str(exc), parent=dlg)

        btn_row = tk.Frame(dlg, bg=THEME["ivory"])
        btn_row.pack(fill="x", padx=s(18), pady=(0, s(16)))
        styled_button(
            btn_row,
            text="+ Add Folder",
            command=add_folder,
            bg=THEME["obsidian"],
            fg=THEME["white"],
            hover_bg=THEME["charcoal_hover"],
        ).pack(side="left")
        styled_button(
            btn_row,
            text="Remove Selected",
            command=remove_selected,
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            bold=False,
        ).pack(side="left", padx=(s(8), 0))
        styled_button(
            btn_row,
            text="Done",
            command=dlg.destroy,
            bg=THEME["brown"],
            fg=THEME["white"],
            hover_bg=THEME["brown_hover"],
        ).pack(side="right")
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        reload_roots()

    def record_recent_option(label: str) -> None:
        controller.settings.record_recent(label)
        try:
            controller.settings.save(controller.state_dir)
        except Exception:
            pass

    def _dedupe_peers(raw_peers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for p in raw_peers:
            hw = str(p.get("hardware_id") or "").strip().lower()
            pid = str(p.get("peer_id") or "").strip()
            key = f"hw:{hw}" if hw else f"id:{pid}"
            if key not in seen:
                seen[key] = p
                order.append(key)
            else:
                prev = seen[key]
                prev_score = (1 if prev.get("connected") else 0, float(prev.get("last_seen") or 0))
                cur_score = (1 if p.get("connected") else 0, float(p.get("last_seen") or 0))
                if cur_score >= prev_score:
                    seen[key] = p
        return [seen[k] for k in order]

    def _policy_summary(policy: Optional[dict[str, Any]], readonly: bool) -> str:
        pol = policy if isinstance(policy, dict) else {}
        ar = pol.get("allowed_roots")
        ap = pol.get("allowed_paths")
        dp = pol.get("denied_paths") or []
        parts: list[str] = []
        if readonly:
            parts.append("View Only")
        if ar == [] and (ap is None or ap == []):
            parts.append("Blocked")
        elif ar is not None or ap is not None or dp:
            parts.append("Custom Access")
        else:
            parts.append("Full Access" if not readonly else "All Folders")
        return " · ".join(parts)

    def _check_webclient_status() -> str:
        if sys.platform != "win32":
            return "Windows-only service"
        try:
            import subprocess

            proc = subprocess.run(
                ["sc", "query", "WebClient"],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            if "RUNNING" in out:
                return "Running"
            if "STOPPED" in out:
                return "Stopped (start WebClient for Explorer drive mounting)"
            return "Check services.msc (WebClient)"
        except Exception:
            return "Unknown"

    def _is_path_allowed_local(path: str, policy: dict[str, Any]) -> bool:
        clean = path.strip().strip("/")
        if not clean:
            return True
        root_id = clean.split("/", 1)[0]
        ar = policy.get("allowed_roots")
        ap = policy.get("allowed_paths")
        dp = policy.get("denied_paths") or []
        for d in dp:
            dc = str(d).strip().strip("/")
            if dc and (clean == dc or clean.startswith(dc + "/")):
                return False
        if ap is not None:
            for a in ap:
                ac = str(a).strip().strip("/")
                if ac and (clean == ac or clean.startswith(ac + "/")):
                    return True
        if ar is not None:
            return root_id in ar
        return True

    def _has_denied_descendant_local(path: str, policy: dict[str, Any]) -> bool:
        clean = path.strip().strip("/")
        dp = policy.get("denied_paths") or []
        for d in dp:
            dc = str(d).strip().strip("/")
            if dc.startswith(clean + "/"):
                return True
        return False

    def open_access_popover(
        anchor: Optional[tk.Widget],
        *,
        title: str,
        initial_policy: Optional[dict[str, Any]],
        readonly_initial: bool = True,
        show_readonly: bool = True,
        show_apply_existing: bool = False,
        on_save: Callable[[dict[str, Any], bool, bool], None],
    ) -> None:
        dlg = tk.Toplevel(root)
        dlg.title(title)
        dlg.configure(bg=THEME["ivory"])
        dlg.transient(root)
        dlg.grab_set()
        w, h = s(460), s(520)
        if anchor is not None and anchor.winfo_exists():
            try:
                ax = anchor.winfo_rootx()
                ay = anchor.winfo_rooty() + anchor.winfo_height() + 4
                sw = root.winfo_screenwidth()
                sh = root.winfo_screenheight()
                x = max(8, min(ax - w + anchor.winfo_width(), sw - w - 8))
                y = max(8, min(ay, sh - h - 24))
                dlg.geometry(f"{w}x{h}+{x}+{y}")
            except Exception:
                center_dialog(dlg, 460, 520)
        else:
            center_dialog(dlg, 460, 520)

        pol: dict[str, Any] = {
            "allowed_roots": list(initial_policy["allowed_roots"]) if isinstance(initial_policy, dict) and isinstance(initial_policy.get("allowed_roots"), list) else None,
            "allowed_paths": list(initial_policy["allowed_paths"]) if isinstance(initial_policy, dict) and isinstance(initial_policy.get("allowed_paths"), list) else None,
            "denied_paths": [str(x).strip().strip("/") for x in ((initial_policy or {}).get("denied_paths") or []) if str(x).strip()],
        }
        ro_var = tk.BooleanVar(value=bool(readonly_initial))
        apply_existing_var = tk.BooleanVar(value=False)
        expanded: set[str] = set()
        children_cache: dict[str, list[dict[str, Any]]] = {}

        tk.Label(
            dlg,
            text=title,
            font=(font_family, 12, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(14), pady=(s(12), s(2)))
        tk.Label(
            dlg,
            text="Choose which folders and individual files can be accessed.",
            font=(font_family, 9),
            fg=THEME["muted"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(14), pady=(0, s(8)))

        ctrl_row = tk.Frame(dlg, bg=THEME["ivory"])
        ctrl_row.pack(fill="x", padx=s(14), pady=(0, s(8)))
        if show_readonly:
            tk.Checkbutton(
                ctrl_row,
                text="View Only",
                variable=ro_var,
                font=(font_family, 9, "bold"),
                fg=THEME["ink"],
                bg=THEME["ivory"],
                activebackground=THEME["ivory"],
                selectcolor=THEME["white"],
                highlightthickness=0,
                cursor="hand2",
            ).pack(side="left")

        tree_outer = tk.Frame(
            dlg,
            bg=THEME["white"],
            highlightbackground=THEME["border_strong"],
            highlightthickness=1,
        )
        tree_outer.pack(fill="both", expand=True, padx=s(14), pady=(0, s(8)))
        tree_canvas = tk.Canvas(tree_outer, bg=THEME["white"], highlightthickness=0, bd=0)
        tree_sb = tk.Scrollbar(tree_outer, orient="vertical", command=tree_canvas.yview)
        tree_canvas.configure(yscrollcommand=tree_sb.set)
        tree_sb.pack(side="right", fill="y")
        tree_canvas.pack(side="left", fill="both", expand=True)
        tree_inner = tk.Frame(tree_canvas, bg=THEME["white"])
        tree_win = tree_canvas.create_window((0, 0), window=tree_inner, anchor="nw")
        tree_inner.bind("<Configure>", lambda _e: tree_canvas.configure(scrollregion=tree_canvas.bbox("all")))
        tree_canvas.bind("<Configure>", lambda e: tree_canvas.itemconfigure(tree_win, width=e.width))

        def load_children(path: str) -> list[dict[str, Any]]:
            if path in children_cache:
                return children_cache[path]
            try:
                async def _list(h: MacHubServer) -> list[dict[str, Any]]:
                    if not path:
                        return h.storage.list_roots_entries()
                    res = h.storage.list_dir(path, include_hidden=False)
                    return list(res.get("entries") or [])

                entries = controller.submit(_list, timeout=4.0)
            except Exception:
                entries = []
            children_cache[path] = entries
            return entries

        def set_allow_all() -> None:
            pol["allowed_roots"] = None
            pol["allowed_paths"] = None
            pol["denied_paths"] = []
            render_tree()

        def set_block_all() -> None:
            pol["allowed_roots"] = []
            pol["allowed_paths"] = []
            pol["denied_paths"] = []
            render_tree()

        def toggle_path(path: str, is_root: bool) -> None:
            clean = path.strip().strip("/")
            allowed_now = _is_path_allowed_local(clean, pol)
            if is_root:
                roots = load_children("")
                all_root_ids = [str(r.get("root_id") or r.get("path") or "").strip("/") for r in roots if (r.get("root_id") or r.get("path"))]
                if pol["allowed_roots"] is None:
                    pol["allowed_roots"] = list(all_root_ids)
                if allowed_now:
                    pol["allowed_roots"] = [r for r in pol["allowed_roots"] if r != clean]
                    pol["denied_paths"] = [d for d in pol["denied_paths"] if d != clean and not d.startswith(clean + "/")]
                    if pol["allowed_paths"] is not None:
                        pol["allowed_paths"] = [a for a in pol["allowed_paths"] if a != clean and not a.startswith(clean + "/")]
                else:
                    if clean not in pol["allowed_roots"]:
                        pol["allowed_roots"].append(clean)
                    pol["denied_paths"] = [d for d in pol["denied_paths"] if d != clean and not d.startswith(clean + "/")]
            else:
                if allowed_now:
                    if clean not in pol["denied_paths"]:
                        pol["denied_paths"].append(clean)
                    pol["denied_paths"] = [d for d in pol["denied_paths"] if d == clean or not d.startswith(clean + "/")]
                    if pol["allowed_paths"] is not None:
                        pol["allowed_paths"] = [a for a in pol["allowed_paths"] if a != clean and not a.startswith(clean + "/")]
                else:
                    pol["denied_paths"] = [d for d in pol["denied_paths"] if d != clean and not d.startswith(clean + "/")]
                    root_id = clean.split("/", 1)[0]
                    if pol["allowed_roots"] is not None and root_id not in pol["allowed_roots"]:
                        ap = list(pol["allowed_paths"] or [])
                        if clean not in ap:
                            ap.append(clean)
                        pol["allowed_paths"] = ap
            render_tree()

        def toggle_expand(path: str) -> None:
            if path in expanded:
                expanded.remove(path)
            else:
                expanded.add(path)
                load_children(path)
            render_tree()

        def render_node(entry: dict[str, Any], depth: int, is_root: bool) -> None:
            path = str(entry.get("root_id") if is_root and entry.get("root_id") else entry.get("path") or "").strip("/")
            name = str(entry.get("name") or path)
            is_dir = bool(entry.get("is_dir") or is_root)
            allowed = _is_path_allowed_local(path, pol)
            partial = allowed and is_dir and _has_denied_descendant_local(path, pol)
            mark = "◐" if partial else ("☑" if allowed else "☐")
            row = tk.Frame(tree_inner, bg=THEME["white"])
            row.pack(fill="x", padx=(s(6 + depth * 16), s(6)), pady=s(1))
            if is_dir:
                tk.Button(
                    row,
                    text="▾" if path in expanded else "▸",
                    command=lambda p=path: toggle_expand(p),
                    font=(font_family, 9),
                    fg=THEME["muted"],
                    bg=THEME["white"],
                    bd=0,
                    relief="flat",
                    width=2,
                    cursor="hand2",
                    activebackground=THEME["linen"],
                ).pack(side="left")
            else:
                tk.Label(row, text="  ", bg=THEME["white"], width=2).pack(side="left")
            tk.Button(
                row,
                text=f"{mark}  {name}",
                command=lambda p=path, ir=is_root: toggle_path(p, ir),
                font=(font_family, 9, "bold" if is_root else "normal"),
                fg=THEME["ink"] if allowed else THEME["muted"],
                bg=THEME["white"],
                bd=0,
                relief="flat",
                anchor="w",
                cursor="hand2",
                activebackground=THEME["linen"],
            ).pack(side="left", fill="x", expand=True)
            if is_dir and path in expanded:
                for child in load_children(path):
                    render_node(child, depth + 1, False)

        def render_tree() -> None:
            for w_child in tree_inner.winfo_children():
                w_child.destroy()
            roots = load_children("")
            if not roots:
                tk.Label(tree_inner, text="No shared folders available.", font=(font_family, 9), fg=THEME["muted"], bg=THEME["white"]).pack(anchor="w", padx=s(10), pady=s(10))
                return
            for r in roots:
                render_node(r, 0, True)

        styled_button(
            ctrl_row,
            text="Block All",
            command=set_block_all,
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            font_size=8,
            bold=False,
            padx=8,
            pady=3,
        ).pack(side="right")
        styled_button(
            ctrl_row,
            text="Allow All",
            command=set_allow_all,
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            font_size=8,
            bold=False,
            padx=8,
            pady=3,
        ).pack(side="right", padx=(0, s(6)))

        if show_apply_existing:
            tk.Checkbutton(
                dlg,
                text="Apply to all existing remembered devices",
                variable=apply_existing_var,
                font=(font_family, 9),
                fg=THEME["ink"],
                bg=THEME["ivory"],
                activebackground=THEME["ivory"],
                selectcolor=THEME["white"],
                highlightthickness=0,
                cursor="hand2",
            ).pack(anchor="w", padx=s(14), pady=(0, s(6)))

        btn_row = tk.Frame(dlg, bg=THEME["ivory"])
        btn_row.pack(fill="x", padx=s(14), pady=(0, s(12)))

        def _commit() -> None:
            out_pol = {
                "allowed_roots": list(pol["allowed_roots"]) if pol["allowed_roots"] is not None else None,
                "allowed_paths": list(pol["allowed_paths"]) if pol["allowed_paths"] is not None else None,
                "denied_paths": list(pol["denied_paths"]),
            }
            dlg.destroy()
            on_save(out_pol, bool(ro_var.get()), bool(apply_existing_var.get()))

        styled_button(
            btn_row,
            text="Save Access",
            command=_commit,
            bg=THEME["brown"],
            fg=THEME["white"],
            hover_bg=THEME["brown_hover"],
        ).pack(side="right")
        styled_button(
            btn_row,
            text="Cancel",
            command=dlg.destroy,
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            bold=False,
        ).pack(side="right", padx=(0, s(8)))
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        render_tree()

    def clear_offline_peers() -> None:
        async def _clear(h: MacHubServer) -> int:
            live_ids = set(h.connected_peers.keys())
            removed = 0
            for p in list(h.pair_store.peers.values()):
                if p.peer_id not in live_ids:
                    if h.pair_store.revoke(p.peer_id):
                        removed += 1
            if removed:
                await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})
            return removed

        try:
            removed = int(controller.submit(_clear))
            record_recent_option("Clear Offline Devices")
            refresh_ui_now()
            show_toast(f"Cleared {removed} offline device(s)" if removed else "No offline devices to clear")
        except Exception as exc:
            messagebox.showerror("Remembered Devices", str(exc))

    def open_default_access_popover(anchor: Optional[tk.Widget] = None) -> None:
        snap = controller.snapshot()
        cur_pol = snap.get("default_access_policy") or {}

        def _save_default(pol_out: dict[str, Any], default_ro: bool, apply_existing: bool) -> None:
            async def _apply(h: MacHubServer) -> None:
                updated = h.pair_store.set_default_access_policy(
                    readonly=bool(default_ro),
                    allowed_roots=pol_out["allowed_roots"],
                    allowed_paths=pol_out["allowed_paths"],
                    denied_paths=pol_out["denied_paths"],
                )
                if apply_existing:
                    for p in list(h.pair_store.peers.values()):
                        h.pair_store.set_peer_access(
                            p.peer_id,
                            readonly=bool(updated.get("readonly", True)),
                            allowed_roots=updated["allowed_roots"],
                            allowed_paths=updated["allowed_paths"],
                            denied_paths=updated["denied_paths"],
                        )
                        conn = h.connected_peers.get(p.peer_id)
                        if conn is not None:
                            await conn.rpc.notify(
                                "peer.access_changed",
                                {"readonly": bool(updated.get("readonly", True)), "access_policy": updated},
                            )
                await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})
                await h._broadcast_browser_event("settings.changed", {"default_access_policy": updated})

            try:
                controller.submit(_apply)
                record_recent_option("Default Device Access")
                refresh_ui_now()
                show_toast("Default device access updated")
            except Exception as exc:
                messagebox.showerror("Default Access", str(exc))

        open_access_popover(
            anchor,
            title="Default Access for New Devices",
            initial_policy=cur_pol,
            readonly_initial=bool(cur_pol.get("readonly", True)),
            show_readonly=True,
            show_apply_existing=True,
            on_save=_save_default,
        )

    def open_settings_dialog() -> None:
        dlg = tk.Toplevel(root)
        dlg.title("NoBorders Settings")
        dlg.configure(bg=THEME["ivory"])
        dlg.transient(root)
        dlg.grab_set()
        center_dialog(dlg, 580, 640)

        def close_settings() -> None:
            settings_update_refresh_ref["fn"] = None
            dlg.destroy()

        dlg.protocol("WM_DELETE_WINDOW", close_settings)

        scroll_host = tk.Frame(dlg, bg=THEME["ivory"])
        scroll_host.pack(fill="both", expand=True)
        sc_canvas = tk.Canvas(scroll_host, bg=THEME["ivory"], highlightthickness=0, bd=0)
        sc_bar = tk.Scrollbar(scroll_host, orient="vertical", command=sc_canvas.yview)
        sc_canvas.configure(yscrollcommand=sc_bar.set)
        sc_bar.pack(side="right", fill="y")
        sc_canvas.pack(side="left", fill="both", expand=True)
        body = tk.Frame(sc_canvas, bg=THEME["ivory"])
        body_win = sc_canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda _e: sc_canvas.configure(scrollregion=sc_canvas.bbox("all")))
        sc_canvas.bind("<Configure>", lambda e: sc_canvas.itemconfigure(body_win, width=e.width))

        # --- Recently Used ---
        recent_items = list(controller.settings.recent_options)
        if recent_items:
            tk.Label(
                body,
                text="Recently Used",
                font=(font_family, 10, "bold"),
                fg=THEME["ink"],
                bg=THEME["ivory"],
            ).pack(anchor="w", padx=s(18), pady=(s(14), s(4)))
            chips_row = tk.Frame(body, bg=THEME["ivory"])
            chips_row.pack(fill="x", padx=s(18), pady=(0, s(8)))

            def _run_recent(lbl: str) -> None:
                if lbl == "Shared Folders":
                    close_settings()
                    open_folders_dialog()
                elif lbl == "Link PC / Mac":
                    close_settings()
                    open_link_pc_dialog()
                elif lbl == "Default Device Access":
                    open_default_access_popover()
                elif lbl == "Clear Offline Devices":
                    clear_offline_peers()
                elif lbl == "Check Folder Permissions":
                    controller.check_folder_permissions()
                    refresh_perm_rows()
                    refresh_ui_now()
                elif lbl == "Check for Updates":
                    open_update_dialog(parent=dlg, auto_check=True)
                elif lbl == "Auto-Open Explorer":
                    dlg_auto_mount_var.set(not bool(dlg_auto_mount_var.get()))
                else:
                    show_toast(lbl)

            for idx, r_label in enumerate(recent_items[:6]):
                styled_button(
                    chips_row,
                    text=r_label,
                    command=lambda l=r_label: _run_recent(l),
                    bg=THEME["brown_soft"],
                    fg=THEME["brown"],
                    hover_bg=THEME["linen_hover"],
                    font_size=8,
                    padx=8,
                    pady=4,
                ).grid(row=idx // 3, column=idx % 3, padx=(0, s(6)), pady=(0, s(6)), sticky="w")

        tk.Label(
            body,
            text="Windows Setup & Automation",
            font=(font_family, 11, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(s(10), s(4)))

        tk.Label(
            body,
            text="PC Display Name (optional)",
            font=(font_family, 9, "bold"),
            fg=THEME["muted"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(s(4), s(2)))
        name_var = tk.StringVar(value=controller.settings.device_name)
        tk.Entry(
            body,
            textvariable=name_var,
            font=(font_family, 10),
            bg=THEME["white"],
            fg=THEME["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["brown"],
        ).pack(fill="x", padx=s(18), pady=(0, s(10)), ipady=s(4))

        tk.Label(
            body,
            text="Remote Relay URL (optional, for cross-network access)",
            font=(font_family, 9, "bold"),
            fg=THEME["muted"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(2, s(2)))
        relay_var = tk.StringVar(value=controller.settings.relay_url)
        tk.Entry(
            body,
            textvariable=relay_var,
            font=mono_font,
            bg=THEME["white"],
            fg=THEME["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["brown"],
        ).pack(fill="x", padx=s(18), pady=(0, s(10)), ipady=s(4))

        dlg_auto_mount_var = tk.BooleanVar(value=bool(auto_mount_var.get()))
        tray_var = tk.BooleanVar(value=controller.settings.minimize_to_tray)
        startup_val = is_windows_startup_enabled() if sys.platform == "win32" else controller.settings.run_at_startup
        startup_var = tk.BooleanVar(value=startup_val)

        for label_txt, var_obj in (
            ("Auto-open Windows File Explorer when a device links", dlg_auto_mount_var),
            ("Keep running in System Tray when window is closed", tray_var),
            ("Start NoBorders automatically when Windows starts", startup_var),
        ):
            tk.Checkbutton(
                body,
                text=label_txt,
                variable=var_obj,
                font=(font_family, 9, "bold"),
                fg=THEME["ink"],
                bg=THEME["ivory"],
                activebackground=THEME["ivory"],
                selectcolor=THEME["white"],
                highlightthickness=0,
                cursor="hand2",
            ).pack(anchor="w", padx=s(18), pady=(s(2), s(3)))

        quick_card = tk.Frame(
            body,
            bg=THEME["white"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(12),
            pady=s(10),
        )
        quick_card.pack(fill="x", padx=s(18), pady=(s(8), s(6)))
        tk.Label(
            quick_card,
            text="Quick Setup & Access Controls",
            font=(font_family, 9, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(anchor="w", pady=(0, s(6)))
        quick_btns = tk.Frame(quick_card, bg=THEME["white"])
        quick_btns.pack(fill="x")
        def_access_btn = styled_button(
            quick_btns,
            text="Default Access ▾",
            command=lambda: open_default_access_popover(def_access_btn),
            bg=THEME["obsidian"],
            fg=THEME["white"],
            hover_bg=THEME["charcoal_hover"],
            font_size=9,
            padx=10,
            pady=5,
        )
        def_access_btn.pack(side="left")
        styled_button(
            quick_btns,
            text="Shared Folders",
            command=lambda: (record_recent_option("Shared Folders"), close_settings(), open_folders_dialog()),
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            font_size=9,
            bold=False,
            padx=10,
            pady=5,
        ).pack(side="left", padx=(s(6), 0))
        styled_button(
            quick_btns,
            text="Link PC / Mac",
            command=lambda: (record_recent_option("Link PC / Mac"), close_settings(), open_link_pc_dialog()),
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            font_size=9,
            bold=False,
            padx=10,
            pady=5,
        ).pack(side="left", padx=(s(6), 0))
        wc_lbl = tk.Label(
            quick_card,
            text=f"Windows WebClient service: {_check_webclient_status()}",
            font=(font_family, 8),
            fg=THEME["muted"],
            bg=THEME["white"],
        )
        wc_lbl.pack(anchor="w", pady=(s(6), 0))

        # --- Shareable Folder Permissions ---
        perm_card = tk.Frame(
            body,
            bg=THEME["white"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(12),
            pady=s(10),
        )
        perm_card.pack(fill="x", padx=s(18), pady=(s(6), s(6)))
        perm_hdr = tk.Frame(perm_card, bg=THEME["white"])
        perm_hdr.pack(fill="x")
        tk.Label(
            perm_hdr,
            text="Shareable Folder Permissions",
            font=(font_family, 9, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(side="left")
        perm_rows_frame = tk.Frame(perm_card, bg=THEME["white"])
        perm_rows_frame.pack(fill="x", pady=(s(6), 0))

        def refresh_perm_rows() -> None:
            for wc in perm_rows_frame.winfo_children():
                wc.destroy()
            items = controller.folder_permissions or controller.check_folder_permissions()
            for item in items:
                st = item.get("status", "granted")
                badge = "Allowed" if st == "granted" else ("Blocked" if st == "denied" else "Missing")
                col = THEME["green"] if st == "granted" else (THEME["danger"] if st == "denied" else THEME["amber"])
                r_frame = tk.Frame(perm_rows_frame, bg=THEME["white"])
                r_frame.pack(fill="x", pady=s(1))
                tk.Label(
                    r_frame,
                    text=f"{item.get('name', 'Folder')} — {item.get('path', '')}",
                    font=(font_family, 8),
                    fg=THEME["muted"],
                    bg=THEME["white"],
                    anchor="w",
                ).pack(side="left", fill="x", expand=True)
                tk.Label(
                    r_frame,
                    text=badge,
                    font=(font_family, 8, "bold"),
                    fg=col,
                    bg=THEME["white"],
                ).pack(side="right")

        styled_button(
            perm_hdr,
            text="Re-check All",
            command=lambda: (record_recent_option("Check Folder Permissions"), controller.check_folder_permissions(), refresh_perm_rows(), refresh_ui_now()),
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            font_size=8,
            bold=False,
            padx=8,
            pady=3,
        ).pack(side="right")
        refresh_perm_rows()

        # --- Remembered Devices ---
        rem_card = tk.Frame(
            body,
            bg=THEME["white"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(12),
            pady=s(10),
        )
        rem_card.pack(fill="x", padx=s(18), pady=(s(6), s(6)))
        snap_now = controller.snapshot()
        peers_now = _dedupe_peers(snap_now.get("peers") or [])
        offline_cnt = sum(1 for p in peers_now if not p.get("connected"))
        rem_info = tk.Frame(rem_card, bg=THEME["white"])
        rem_info.pack(side="left", fill="x", expand=True)
        tk.Label(
            rem_info,
            text="Remembered Devices",
            font=(font_family, 9, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(anchor="w")
        rem_sub = tk.Label(
            rem_info,
            text=f"{len(peers_now)} remembered · {offline_cnt} offline",
            font=(font_family, 8),
            fg=THEME["muted"],
            bg=THEME["white"],
        )
        rem_sub.pack(anchor="w")
        styled_button(
            rem_card,
            text="Clear Offline",
            command=lambda: (clear_offline_peers(), rem_sub.configure(text=f"{len(_dedupe_peers(controller.snapshot().get('peers') or []))} remembered · 0 offline")),
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            font_size=8,
            bold=False,
            padx=9,
            pady=4,
        ).pack(side="right")

        def save_and_restart() -> None:
            new_relay = relay_var.get().strip()
            new_name = name_var.get().strip()
            restart_needed = (
                new_relay != controller.settings.relay_url.strip()
                or new_name != controller.settings.device_name.strip()
            )
            if new_relay != controller.settings.relay_url.strip():
                controller.settings.record_recent("Relay URL")
            if new_name != controller.settings.device_name.strip():
                controller.settings.record_recent("PC Display Name")
            new_auto_mount = bool(dlg_auto_mount_var.get())
            if new_auto_mount != bool(controller.settings.auto_mount_finder):
                controller.settings.record_recent("Auto-Open Explorer")
            controller.settings.relay_url = new_relay
            controller.settings.public_relay_url = new_relay
            controller.settings.device_name = new_name
            auto_mount_var.set(new_auto_mount)
            controller.settings.auto_mount_finder = new_auto_mount
            controller.settings.minimize_to_tray = bool(tray_var.get())
            controller.settings.run_at_startup = bool(startup_var.get())
            controller.settings.save(controller.state_dir)
            if sys.platform == "win32":
                set_windows_startup(controller.settings.run_at_startup)
            close_settings()
            if restart_needed:
                controller.restart()
                show_toast("Hub restarted with updated settings")
            else:
                on_toggle_auto_mount()
            refresh_ui_now()

        upd_card = tk.Frame(
            body,
            bg=THEME["white"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(12),
            pady=s(10),
        )
        upd_card.pack(fill="x", padx=s(18), pady=(s(6), s(10)))

        upd_info = tk.Frame(upd_card, bg=THEME["white"])
        upd_info.pack(side="left", fill="x", expand=True)
        tk.Label(
            upd_info,
            text=f"App Version · v{__version__}",
            font=(font_family, 9, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(anchor="w")
        settings_upd_lbl = tk.Label(
            upd_info,
            text="",
            font=(font_family, 8),
            fg=THEME["muted"],
            bg=THEME["white"],
        )
        settings_upd_lbl.pack(anchor="w")

        upd_btn_row = tk.Frame(upd_card, bg=THEME["white"])
        upd_btn_row.pack(side="right", padx=(s(8), 0))

        settings_upd_btn = styled_button(
            upd_btn_row,
            text="Check for Updates",
            command=lambda: (record_recent_option("Check for Updates"), open_update_dialog(parent=dlg, auto_check=True)),
            bg=THEME["obsidian"],
            fg=THEME["white"],
            hover_bg=THEME["charcoal_hover"],
            font_size=9,
            padx=10,
            pady=5,
        )
        settings_upd_btn.pack(side="left")

        settings_recheck_btn = styled_button(
            upd_btn_row,
            text="Check Again",
            command=lambda: trigger_update_check(force=True, clear_suppression=True),
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            font_size=9,
            bold=False,
            padx=9,
            pady=5,
        )

        def refresh_settings_update_row() -> None:
            if not dlg.winfo_exists():
                settings_update_refresh_ref["fn"] = None
                return
            with controller._lock:
                upd = dict(controller.update_status) if controller.update_status is not None else None
                checking = controller.update_checking
                skipped = controller.settings.skipped_update_version
            if checking:
                settings_upd_lbl.configure(text=f"Installed v{__version__} · Checking for updates…", fg=THEME["muted"])
                settings_upd_btn.configure(text="Checking…")
                if settings_recheck_btn.winfo_ismapped():
                    settings_recheck_btn.pack_forget()
            elif upd and upd.get("update_available"):
                latest = str(upd.get("latest_version") or "").strip().lstrip("vV")
                lbl_txt = f"Update v{latest}" if latest else "Update Available"
                skip_note = " (skipped)" if latest and skipped.lower() == latest.lower() else ""
                settings_upd_lbl.configure(text=f"New version {upd.get('tag', lbl_txt)} available{skip_note}", fg=THEME["brown"])
                settings_upd_btn.configure(text=lbl_txt, bg=THEME["brown"], activebackground=THEME["brown_hover"])
                settings_upd_btn.bind("<Enter>", lambda _e: settings_upd_btn.configure(bg=THEME["brown_hover"]))
                settings_upd_btn.bind("<Leave>", lambda _e: settings_upd_btn.configure(bg=THEME["brown"]))
                if not settings_recheck_btn.winfo_ismapped():
                    settings_recheck_btn.pack(side="left", padx=(s(6), 0))
            elif upd is not None:
                settings_upd_lbl.configure(text=f"Up to date ({upd.get('tag', 'v' + __version__)})", fg=THEME["green"])
                settings_upd_btn.configure(text="Check for Updates", bg=THEME["obsidian"], activebackground=THEME["charcoal_hover"])
                settings_upd_btn.bind("<Enter>", lambda _e: settings_upd_btn.configure(bg=THEME["charcoal_hover"]))
                settings_upd_btn.bind("<Leave>", lambda _e: settings_upd_btn.configure(bg=THEME["obsidian"]))
                if settings_recheck_btn.winfo_ismapped():
                    settings_recheck_btn.pack_forget()
            else:
                settings_upd_lbl.configure(text=f"Installed v{__version__} · Check GitHub Releases", fg=THEME["muted"])
                settings_upd_btn.configure(text="Check for Updates", bg=THEME["obsidian"], activebackground=THEME["charcoal_hover"])
                settings_upd_btn.bind("<Enter>", lambda _e: settings_upd_btn.configure(bg=THEME["charcoal_hover"]))
                settings_upd_btn.bind("<Leave>", lambda _e: settings_upd_btn.configure(bg=THEME["obsidian"]))
                if settings_recheck_btn.winfo_ismapped():
                    settings_recheck_btn.pack_forget()

        settings_update_refresh_ref["fn"] = refresh_settings_update_row
        refresh_settings_update_row()

        btns = tk.Frame(dlg, bg=THEME["ivory"])
        btns.pack(fill="x", padx=s(18), pady=(s(10), s(14)))
        styled_button(
            btns,
            text="Save Settings",
            command=save_and_restart,
            bg=THEME["brown"],
            fg=THEME["white"],
            hover_bg=THEME["brown_hover"],
        ).pack(side="right")
        styled_button(
            btns,
            text="Cancel",
            command=close_settings,
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            bold=False,
        ).pack(side="right", padx=(0, s(8)))
        dlg.bind("<Escape>", lambda _e: close_settings())

    def open_link_pc_dialog() -> None:
        dlg = tk.Toplevel(root)
        dlg.title("Link Another PC or Mac")
        dlg.configure(bg=THEME["ivory"])
        dlg.transient(root)
        dlg.grab_set()
        center_dialog(dlg, 520, 410)

        tk.Label(
            dlg,
            text="Connect this PC to another NoBorders Hub",
            font=(font_family, 12, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(s(16), s(4)))
        tk.Label(
            dlg,
            text="Both devices share folders and clipboard directly with end-to-end encryption.",
            font=(font_family, 9),
            fg=THEME["muted"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(0, s(10)))

        linked = state["snapshot"].get("linked_remote")
        if linked:
            card = tk.Frame(
                dlg,
                bg=THEME["white"],
                highlightbackground=THEME["border"],
                highlightthickness=1,
                padx=s(12),
                pady=s(10),
            )
            card.pack(fill="x", padx=s(18), pady=(0, s(10)))
            st_txt = f"Connected via {str(linked.get('transport') or 'LAN').upper()}" if linked.get("connected") else "Reconnecting..."
            if linked.get("readonly"):
                st_txt += " · View Only"
            tk.Label(
                card,
                text=f"Linked to {linked.get('mac_name', 'Hub')}  ({st_txt})",
                font=(font_family, 10, "bold"),
                fg=THEME["ink"],
                bg=THEME["white"],
            ).pack(side="left")

            def do_unlink_remote() -> None:
                async def _unlink(h: MacHubServer) -> None:
                    if controller._peer_agent is not None:
                        await controller._peer_agent.stop()
                        controller._peer_agent = None
                    pfile = controller.state_dir / "client" / "pairing.json"
                    if pfile.exists():
                        pfile.unlink(missing_ok=True)

                controller.submit(_unlink)
                dlg.destroy()
                refresh_ui_now()
                show_toast("Disconnected from remote Hub")

            styled_button(
                card,
                text="Disconnect",
                command=do_unlink_remote,
                bg=THEME["danger_soft"],
                fg=THEME["danger"],
                hover_bg=THEME["linen_hover"],
                font_size=9,
                padx=10,
                pady=4,
            ).pack(side="right")

        url_row = tk.Frame(dlg, bg=THEME["ivory"])
        url_row.pack(fill="x", padx=s(18), pady=(s(4), s(4)))
        tk.Label(
            url_row,
            text="Host URL (LAN IP or http://...)",
            font=(font_family, 9, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(side="left")

        url_var = tk.StringVar(value="")
        pin_var = tk.StringVar(value="")
        relay_peer_var = tk.StringVar(value=controller.settings.relay_url)
        mac_id_var = tk.StringVar(value="")

        def scan_nearby() -> None:
            my_id = state["snapshot"].get("mac_id")
            found = [h for h in discover_lan_macs(timeout=0.9) if h.get("device_id") != my_id]
            if not found:
                show_toast("No other NoBorders Hubs found on LAN")
                return
            hub0 = found[0]
            urls = hub0.get("lan_urls") or []
            pick = next((u for u in urls if u.startswith("http://")), urls[0] if urls else "")
            if not pick and hub0.get("responder_ip") and hub0.get("port"):
                pick = f"http://{hub0['responder_ip']}:{hub0['port']}"
            if pick:
                url_var.set(pick)
                show_toast(f"Found {hub0.get('device_name', 'Hub')}")

        styled_button(
            url_row,
            text="Scan Nearby",
            command=scan_nearby,
            bg=THEME["brown_soft"],
            fg=THEME["brown"],
            hover_bg=THEME["linen_hover"],
            font_size=8,
            padx=9,
            pady=3,
        ).pack(side="right")

        tk.Entry(
            dlg,
            textvariable=url_var,
            font=mono_font,
            bg=THEME["white"],
            fg=THEME["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["brown"],
        ).pack(fill="x", padx=s(18), pady=(0, s(8)), ipady=s(4))

        tk.Label(
            dlg,
            text="6-Digit PIN (from the other Hub)",
            font=(font_family, 9, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(2, s(4)))
        tk.Entry(
            dlg,
            textvariable=pin_var,
            font=mono_font,
            bg=THEME["white"],
            fg=THEME["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["brown"],
        ).pack(fill="x", padx=s(18), pady=(0, s(8)), ipady=s(4))

        tk.Label(
            dlg,
            text="Or Relay URL & Host ID (when on different Wi-Fi networks)",
            font=(font_family, 9, "bold"),
            fg=THEME["muted"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(4, s(4)))
        relay_pair_row = tk.Frame(dlg, bg=THEME["ivory"])
        relay_pair_row.pack(fill="x", padx=s(18), pady=(0, s(12)))
        tk.Entry(
            relay_pair_row,
            textvariable=relay_peer_var,
            font=mono_font,
            bg=THEME["white"],
            fg=THEME["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["brown"],
        ).pack(side="left", fill="x", expand=True, ipady=s(4))
        tk.Entry(
            relay_pair_row,
            textvariable=mac_id_var,
            width=14,
            font=mono_font,
            bg=THEME["white"],
            fg=THEME["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["brown"],
        ).pack(side="left", padx=(s(8), 0), ipady=s(4))

        def do_connect() -> None:
            pin_clean = pin_var.get().replace(" ", "").strip()
            mac_u = url_var.get().strip() or None
            rel_u = relay_peer_var.get().strip() or None
            mid = mac_id_var.get().strip() or None
            if not pin_clean:
                messagebox.showwarning("Link PC / Mac", "Enter the 6-digit pairing PIN.")
                return
            if not mac_u and not (rel_u and mid):
                messagebox.showwarning("Link PC / Mac", "Click Scan Nearby, enter Host URL, or enter Relay URL + Host ID.")
                return

            async def _pair(h: MacHubServer) -> dict[str, Any]:
                if controller._peer_agent is not None:
                    await controller._peer_agent.stop()
                agent = controller._build_peer_agent(h, mac_url=mac_u, relay_url=rel_u, mac_device_id=mid)
                saved = await agent.pair(
                    mac_url=mac_u,
                    relay_url=rel_u,
                    mac_id=mid,
                    pin=pin_clean,
                )
                controller._peer_agent = agent
                await agent.start()
                return saved

            try:
                saved = controller.submit(_pair, timeout=15.0)
                dlg.destroy()
                refresh_ui_now()
                show_toast(f"Linked to {saved.get('mac_name', 'Remote Hub')}")
            except Exception as exc:
                messagebox.showerror("Link PC / Mac", str(exc))

        btns = tk.Frame(dlg, bg=THEME["ivory"])
        btns.pack(fill="x", padx=s(18), pady=(s(4), s(14)))
        styled_button(
            btns,
            text="Connect",
            command=do_connect,
            bg=THEME["brown"],
            fg=THEME["white"],
            hover_bg=THEME["brown_hover"],
        ).pack(side="right")
        styled_button(
            btns,
            text="Close",
            command=dlg.destroy,
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            bold=False,
        ).pack(side="right", padx=(0, s(8)))
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def open_web_ui() -> None:
        port = state["snapshot"].get("port") or 8765
        webbrowser.open(f"http://127.0.0.1:{port}")

    def open_media_player(peer_id: Optional[str] = None, browse: bool = False) -> None:
        port = int(state["snapshot"].get("port") or 8765)
        url = build_media_player_url(port, peer_id=peer_id, browse=browse)
        launch_media_player_window(url)

    styled_button(
        actions_frame,
        text="Media Player",
        command=lambda: open_media_player(browse=True),
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=10,
        pady=5,
    ).pack(side="left", padx=(s(6), 0))
    styled_button(
        actions_frame,
        text="Shared Folders",
        command=lambda: (record_recent_option("Shared Folders"), open_folders_dialog()),
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=10,
        pady=5,
    ).pack(side="left", padx=(s(6), 0))
    styled_button(
        actions_frame,
        text="Settings",
        command=open_settings_dialog,
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=10,
        pady=5,
    ).pack(side="left", padx=(s(6), 0))
    styled_button(
        actions_frame,
        text="Open Web UI",
        command=open_web_ui,
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        font_size=9,
        padx=12,
        pady=5,
    ).pack(side="left", padx=(s(6), 0))

    # --- Error & Folder Permission Banners ---
    err_banner = tk.Label(
        root,
        text="",
        font=(font_family, 10, "bold"),
        fg=THEME["danger"],
        bg=THEME["danger_soft"],
        anchor="w",
        padx=s(16),
        pady=s(8),
    )
    perm_banner = tk.Frame(root, bg=THEME["amber_soft"], padx=s(16), pady=s(6))
    perm_banner_lbl = tk.Label(
        perm_banner,
        text="",
        font=(font_family, 9, "bold"),
        fg=THEME["amber"],
        bg=THEME["amber_soft"],
        anchor="w",
    )
    perm_banner_lbl.pack(side="left", fill="x", expand=True)
    styled_button(
        perm_banner,
        text="Review in Settings",
        command=open_settings_dialog,
        bg=THEME["amber"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        font_size=8,
        padx=8,
        pady=3,
    ).pack(side="right")

    # --- Main Workspace ---
    main = tk.Frame(root, bg=THEME["ivory"], padx=s(16), pady=s(16))
    main.pack(fill="both", expand=True)

    # Left Column: Scroll-safe card so QR + URL + Route + PIN NEVER clip on any DPI/screen!
    left_outer = tk.Frame(
        main,
        bg=THEME["white"],
        highlightbackground=THEME["border"],
        highlightthickness=1,
        width=int(layout["left_w"]),
    )
    left_outer.pack(side="left", fill="y")
    left_outer.pack_propagate(False)

    left_canvas = tk.Canvas(left_outer, bg=THEME["white"], highlightthickness=0, bd=0)
    left_scroll = tk.Scrollbar(left_outer, orient="vertical", command=left_canvas.yview)
    left_canvas.configure(yscrollcommand=left_scroll.set)
    left_canvas.pack(side="left", fill="both", expand=True)

    left_card = tk.Frame(left_canvas, bg=THEME["white"], padx=s(16), pady=s(16))
    left_window_id = left_canvas.create_window((0, 0), window=left_card, anchor="nw")

    def _sync_left_scroll(_event=None) -> None:
        left_canvas.configure(scrollregion=left_canvas.bbox("all"))
        cw = left_canvas.winfo_width()
        if cw > 10:
            left_canvas.itemconfigure(left_window_id, width=cw)
            qr_url_label.configure(wraplength=max(140, cw - s(130)))
        need_scroll = left_card.winfo_reqheight() > left_canvas.winfo_height() and left_canvas.winfo_height() > 10
        if need_scroll and not left_scroll.winfo_ismapped():
            left_scroll.pack(side="right", fill="y")
        elif not need_scroll and left_scroll.winfo_ismapped():
            left_scroll.pack_forget()

    left_rubber_state: dict[str, Any] = {"after": None, "base_pad": s(16)}

    def _on_left_mousewheel(event) -> None:
        if left_scroll.winfo_ismapped():
            lo, hi = left_canvas.yview()
            delta = -1 if event.delta > 0 else 1
            if (lo <= 0.0 and delta < 0) or (hi >= 1.0 and delta > 0):
                # Tip 04: Gentle rubber-band past scroll bounds then spring back
                pad_base = left_rubber_state["base_pad"]
                nudge = min(pad_base + s(5), pad_base + (5 if delta < 0 else -5))
                if delta > 0:
                    left_card.configure(pady=(max(s(8), pad_base - s(5)), pad_base + s(5)))
                else:
                    left_card.configure(pady=(max(s(8), nudge), pad_base))
                if left_rubber_state["after"] is not None:
                    try:
                        root.after_cancel(left_rubber_state["after"])
                    except Exception:
                        pass
                left_rubber_state["after"] = root.after(
                    95,
                    lambda: left_card.winfo_exists() and left_card.configure(pady=pad_base),
                )
                return
            left_canvas.yview_scroll(delta, "units")

    left_card.bind("<Configure>", _sync_left_scroll)
    left_canvas.bind("<Configure>", _sync_left_scroll)
    left_canvas.bind("<MouseWheel>", _on_left_mousewheel)
    left_card.bind("<MouseWheel>", _on_left_mousewheel)

    tk.Label(
        left_card,
        text="Pair a Phone",
        font=(font_family, 13, "bold"),
        fg=THEME["ink"],
        bg=THEME["white"],
    ).pack(anchor="w")
    tk.Label(
        left_card,
        text="Scan with NoBorders on Android or iPhone",
        font=(font_family, 9),
        fg=THEME["muted"],
        bg=THEME["white"],
    ).pack(anchor="w", pady=(s(2), s(10)))

    mode_row = tk.Frame(left_card, bg=THEME["linen"], padx=s(4), pady=s(4))
    mode_row.pack(fill="x", pady=(0, s(12)))
    mode_buttons: dict[str, tk.Button] = {}

    def set_qr_mode(m: str) -> None:
        state["qr_mode"] = m
        update_qr_display()

    for m_key, m_label in [("lan", "Wi-Fi / Hotspot"), ("relay", "Other Wi-Fi"), ("get_app", "Mobile Web")]:
        b = tk.Button(
            mode_row,
            text=m_label,
            command=lambda k=m_key: set_qr_mode(k),
            font=(font_family, 9, "bold"),
            relief="flat",
            bd=0,
            padx=s(6),
            pady=s(5),
            cursor="hand2",
            highlightthickness=0,
        )
        b.pack(side="left", fill="x", expand=True)
        mode_buttons[m_key] = b

    qr_size = int(state["qr_size"])
    qr_frame = tk.Frame(
        left_card,
        bg=THEME["white"],
        highlightbackground=THEME["border_strong"],
        highlightthickness=1,
        padx=s(8),
        pady=s(8),
    )
    qr_frame.pack(pady=(0, s(8)))
    qr_label = tk.Label(qr_frame, bg=THEME["white"], text="Generating QR...")
    qr_label.pack()

    url_card = tk.Frame(left_card, bg=THEME["ivory"], padx=s(10), pady=s(6))
    url_card.pack(fill="x", pady=(0, s(10)))
    qr_url_label = tk.Label(
        url_card,
        text="",
        font=(mono_family, 8),
        fg=THEME["muted"],
        bg=THEME["ivory"],
        wraplength=max(200, int(layout["left_w"]) - s(120)),
        justify="left",
        anchor="w",
    )
    qr_url_label.pack(side="left", fill="x", expand=True)
    styled_button(
        url_card,
        text="Copy URL",
        command=lambda: copy_to_clipboard(state["last_qr_text"], "Pairing URL copied"),
        bg=THEME["white"],
        fg=THEME["brown"],
        hover_bg=THEME["brown_soft"],
        font_size=8,
        padx=8,
        pady=4,
    ).pack(side="right", padx=(s(6), 0))

    iface_row = tk.Frame(left_card, bg=THEME["white"])
    iface_row.pack(fill="x", pady=(0, s(12)))
    iface_var = tk.StringVar(value="")

    def cycle_interface() -> None:
        lan_urls = select_qr_lan_urls(state["snapshot"].get("lan_urls") or [])
        if not lan_urls:
            return
        state["selected_lan_idx"] = (state["selected_lan_idx"] + 1) % len(lan_urls)
        update_qr_display()

    tk.Label(
        iface_row,
        text="Wi-Fi Address:",
        font=(font_family, 9, "bold"),
        fg=THEME["muted"],
        bg=THEME["white"],
    ).pack(side="left")
    iface_btn = styled_button(
        iface_row,
        text="",
        command=cycle_interface,
        bg=THEME["brown_soft"],
        fg=THEME["brown"],
        hover_bg=THEME["linen_hover"],
        font_size=8,
        padx=9,
        pady=4,
    )
    iface_btn.configure(textvariable=iface_var)
    iface_btn.pack(side="right")

    # PIN card packed cleanly in flow (never overlaps QR!)
    pin_box = tk.Frame(
        left_card,
        bg=THEME["linen"],
        highlightbackground=THEME["border"],
        highlightthickness=1,
        padx=s(14),
        pady=s(12),
    )
    pin_box.pack(fill="x", pady=(s(2), 0))
    tk.Label(
        pin_box,
        text="6-DIGIT PAIRING PIN",
        font=(font_family, 8, "bold"),
        fg=THEME["muted"],
        bg=THEME["linen"],
    ).pack(anchor="w")
    pin_val_lbl = tk.Label(
        pin_box,
        text="--- ---",
        font=(mono_family, 22, "bold"),
        fg=THEME["obsidian"],
        bg=THEME["linen"],
    )
    pin_val_lbl.pack(anchor="w", pady=(s(2), s(8)))

    pin_btn_row = tk.Frame(pin_box, bg=THEME["linen"])
    pin_btn_row.pack(fill="x")

    copy_pin_btn: Optional[tk.Button] = None
    new_pin_btn: Optional[tk.Button] = None

    def copy_pin() -> None:
        pin = str(state["snapshot"].get("pairing", {}).get("pin") or "")
        copy_to_clipboard(pin, f"Copied PIN {pin}", btn=copy_pin_btn)

    def refresh_pin() -> None:
        async def _regen(h: MacHubServer) -> None:
            h._active_challenge = h.pair_store.create_pairing_challenge(ttl_seconds=600)

        try:
            controller.submit(_regen)
            refresh_ui_now()
            pulse_confirm_button(new_pin_btn, "✓ Ready")
            show_toast("Generated new 6-digit PIN")
        except Exception as exc:
            messagebox.showerror("Pairing PIN", str(exc))

    copy_pin_btn = styled_button(
        pin_btn_row,
        text="Copy PIN",
        command=copy_pin,
        bg=THEME["obsidian"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=12,
        pady=5,
    )
    copy_pin_btn.pack(side="left")
    new_pin_btn = styled_button(
        pin_btn_row,
        text="New PIN",
        command=refresh_pin,
        bg=THEME["white"],
        fg=THEME["ink"],
        hover_bg=THEME["ivory"],
        font_size=9,
        padx=12,
        pady=5,
    )
    new_pin_btn.pack(side="left", padx=(s(8), 0))

    # --- Right Workspace Column ---
    right_col = tk.Frame(main, bg=THEME["ivory"])
    right_col.pack(side="left", fill="both", expand=True, padx=(s(16), 0))

    # Telemetry bar
    telemetry_bar = tk.Frame(
        right_col,
        bg=THEME["linen"],
        highlightbackground=THEME["border"],
        highlightthickness=1,
        padx=s(12),
        pady=s(7),
    )
    telemetry_bar.pack(fill="x", pady=(0, s(12)))
    telemetry_lbl = tk.Label(
        telemetry_bar,
        text="Ready — waiting for a device…",
        font=(font_family, 9),
        fg=THEME["muted"],
        bg=THEME["linen"],
        anchor="w",
    )
    telemetry_lbl.pack(side="left", fill="x", expand=True)

    # Card 1: Connected Devices
    peers_card = tk.Frame(
        right_col,
        bg=THEME["white"],
        highlightbackground=THEME["border"],
        highlightthickness=1,
        padx=s(16),
        pady=s(14),
    )
    peers_card.pack(fill="both", expand=True)

    peers_hdr = tk.Frame(peers_card, bg=THEME["white"])
    peers_hdr.pack(fill="x", pady=(0, s(8)))
    tk.Label(
        peers_hdr,
        text="Connected Devices",
        font=(font_family, 12, "bold"),
        fg=THEME["ink"],
        bg=THEME["white"],
    ).pack(side="left")
    peers_count_lbl = tk.Label(
        peers_hdr,
        text="0 online",
        font=(font_family, 9, "bold"),
        fg=THEME["brown"],
        bg=THEME["brown_soft"],
        padx=s(9),
        pady=s(3),
    )
    peers_count_lbl.pack(side="right")

    peers_list_frame = tk.Frame(peers_card, bg=THEME["white"])
    peers_list_frame.pack(fill="both", expand=True)

    # Card 2: Shared Clipboard
    clip_card = tk.Frame(
        right_col,
        bg=THEME["white"],
        highlightbackground=THEME["border"],
        highlightthickness=1,
        padx=s(16),
        pady=s(14),
    )
    clip_card.pack(fill="both", expand=True, pady=(s(12), 0))

    clip_hdr = tk.Frame(clip_card, bg=THEME["white"])
    clip_hdr.pack(fill="x", pady=(0, s(8)))
    tk.Label(
        clip_hdr,
        text="Shared Clipboard",
        font=(font_family, 12, "bold"),
        fg=THEME["ink"],
        bg=THEME["white"],
    ).pack(side="left")
    clip_source_lbl = tk.Label(
        clip_hdr,
        text="Synced with Windows clipboard",
        font=(font_family, 9),
        fg=THEME["muted"],
        bg=THEME["white"],
    )
    clip_source_lbl.pack(side="right")

    clip_entry = tk.Text(
        clip_card,
        height=3,
        font=(font_family, 10),
        bg=THEME["ivory"],
        fg=THEME["ink"],
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=THEME["border_strong"],
        highlightcolor=THEME["brown"],
        padx=s(8),
        pady=s(6),
        wrap="word",
    )
    clip_entry.pack(fill="x", pady=(0, s(8)))

    clip_btn_row = tk.Frame(clip_card, bg=THEME["white"])
    clip_btn_row.pack(fill="x", pady=(0, s(8)))

    send_clip_btn: Optional[tk.Button] = None
    paste_send_btn: Optional[tk.Button] = None
    copy_latest_btn: Optional[tk.Button] = None

    def send_text_value(text: str, btn: Optional[tk.Button] = None) -> None:
        if not text:
            return

        async def _push(h: MacHubServer) -> None:
            await h.clipboard.set_clipboard(
                text,
                source_id=h.identity.device_id,
                source_name=h.identity.device_name,
                update_system=True,
                broadcast=True,
            )

        try:
            controller.submit(_push)
            refresh_ui_now()
            pulse_confirm_button(btn, "✓ Sent")
            show_toast("Sent to linked devices")
        except Exception as exc:
            messagebox.showerror("Clipboard", str(exc))

    def send_clipboard_text() -> None:
        text = clip_entry.get("1.0", "end-1c")
        if not text:
            return
        clip_entry.delete("1.0", "end")
        send_text_value(text, btn=send_clip_btn)

    def paste_and_send() -> None:
        try:
            text = root.clipboard_get()
        except Exception:
            text = ""
        if not text:
            show_toast("Clipboard is empty")
            return
        send_text_value(text, btn=paste_send_btn)

    def copy_latest_clipboard() -> None:
        hist = state["snapshot"].get("clipboard_history") or []
        if not hist:
            return
        top = hist[0]
        if top.get("kind") == "image" and top.get("image_b64"):
            try:
                raw = base64.b64decode(top["image_b64"])

                async def _copy_img(h: MacHubServer) -> None:
                    await asyncio.to_thread(h.clipboard._write_system_clipboard_image, raw)

                controller.submit(_copy_img)
                pulse_confirm_button(copy_latest_btn, "✓ Copied")
                show_toast("Copied image to Windows clipboard")
            except Exception as exc:
                messagebox.showerror("Clipboard", str(exc))
            return
        copy_to_clipboard(str(top.get("text", "")), "Copied latest clip", btn=copy_latest_btn)

    def save_latest_clip_image() -> None:
        hist = state["snapshot"].get("clipboard_history") or []
        if not hist or not hist[0].get("image_b64"):
            return
        dest = filedialog.asksaveasfilename(
            title="Save Clipboard Image",
            defaultextension=".png",
            initialfile=f"noborders-clip-{hist[0].get('id', 'image')}.png",
            filetypes=[("PNG Image", "*.png"), ("All Files", "*.*")],
        )
        if not dest:
            return
        try:
            Path(dest).write_bytes(base64.b64decode(hist[0]["image_b64"]))
            show_toast(f"Saved {Path(dest).name}")
        except Exception as exc:
            messagebox.showerror("Save Image", str(exc))

    send_clip_btn = styled_button(
        clip_btn_row,
        text="Send to Devices",
        command=send_clipboard_text,
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        font_size=9,
        padx=12,
        pady=5,
    )
    send_clip_btn.pack(side="left")
    paste_send_btn = styled_button(
        clip_btn_row,
        text="Paste & Send",
        command=paste_and_send,
        bg=THEME["obsidian"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=12,
        pady=5,
    )
    paste_send_btn.pack(side="left", padx=(s(8), 0))
    copy_latest_btn = styled_button(
        clip_btn_row,
        text="Copy Latest",
        command=copy_latest_clipboard,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=9,
        padx=12,
        pady=5,
    )
    copy_latest_btn.pack(side="left", padx=(s(8), 0))

    clip_img_bar = tk.Frame(clip_card, bg=THEME["ivory"], highlightbackground=THEME["border"], highlightthickness=1, padx=s(8), pady=s(6))
    clip_img_preview = tk.Label(clip_img_bar, bg=THEME["ivory"])
    clip_img_preview.pack(side="left")
    styled_button(
        clip_img_bar,
        text="Save Image…",
        command=save_latest_clip_image,
        bg=THEME["brown_soft"],
        fg=THEME["brown"],
        hover_bg=THEME["linen_hover"],
        font_size=9,
        padx=10,
        pady=4,
    ).pack(side="right")

    clip_hist_list = tk.Listbox(
        clip_card,
        height=4,
        font=(font_family, 9),
        bg=THEME["ivory"],
        fg=THEME["ink"],
        selectbackground=THEME["brown"],
        selectforeground=THEME["white"],
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=THEME["border"],
    )
    clip_hist_list.pack(fill="both", expand=True)

    def on_hist_select(_event=None) -> None:
        sel = clip_hist_list.curselection()
        if not sel:
            return
        hist = state["snapshot"].get("clipboard_history") or []
        if sel[0] < len(hist):
            item = hist[sel[0]]
            if item.get("kind") == "image" and item.get("image_b64"):
                try:
                    raw = base64.b64decode(item["image_b64"])

                    async def _copy_img(h: MacHubServer) -> None:
                        await asyncio.to_thread(h.clipboard._write_system_clipboard_image, raw)

                    controller.submit(_copy_img)
                    show_toast("Copied image to Windows clipboard")
                except Exception:
                    pass
                return
            copy_to_clipboard(str(item.get("text", "")), "Copied clip from history")

    clip_hist_list.bind("<<ListboxSelect>>", on_hist_select)

    def open_peer_explorer(peer_id: str) -> None:
        async def _mount(h: MacHubServer) -> dict[str, Any]:
            return await h.mount_peer_in_finder(peer_id, open_window=True)

        try:
            res = controller.submit(_mount, timeout=15.0)
            if res.get("error"):
                messagebox.showwarning("Explorer Mount", str(res.get("error")))
            elif res.get("mounted_path"):
                show_toast(f"Opened in Explorer ({res['mounted_path']})")
            refresh_ui_now()
        except Exception as exc:
            messagebox.showerror("Explorer Mount", str(exc))

    def send_files_to_peer(peer_id: str, name: str) -> None:
        chosen = filedialog.askopenfilenames(title=f"Send Files to {name}")
        if not chosen:
            return
        paths = [Path(p) for p in chosen if Path(p).is_file()]
        if not paths:
            return

        async def _send_bg(h: MacHubServer) -> int:
            conn = h.connected_peers.get(peer_id)
            if conn is None:
                raise RuntimeError(f"{name} is not connected")
            roots_res = await conn.rpc.call("fs.list", {"path": ""})
            entries = roots_res.get("entries") or []
            writable = [e for e in entries if e.get("is_dir") and not e.get("readonly")]
            if not writable:
                raise RuntimeError(f"{name} has no writable shared folder")
            dest_root = str(writable[0].get("path") or "shared").strip("/") or "shared"
            sent = 0
            for fp in paths:
                raw = await asyncio.to_thread(fp.read_bytes)
                await write_remote_file_bytes(conn.rpc, f"{dest_root}/{fp.name}", raw)
                sent += 1
            return sent

        def _worker() -> None:
            try:
                cnt = controller.submit(_send_bg, timeout=300.0)
                root.after(0, lambda: show_toast(f"Sent {cnt} file(s) to {name}"))
            except Exception as exc:
                msg = str(exc)
                root.after(0, lambda: messagebox.showerror("Send Files", msg))

        show_toast(f"Sending {len(paths)} file(s) to {name}...")
        threading.Thread(target=_worker, daemon=True).start()

    def toggle_peer_access(peer_id: str, name: str, currently_readonly: bool) -> None:
        new_ro = not currently_readonly

        async def _set_access(h: MacHubServer) -> None:
            h.pair_store.set_peer_readonly(peer_id, new_ro)
            conn = h.connected_peers.get(peer_id)
            if conn is not None:
                await conn.rpc.notify("peer.access_changed", {"readonly": new_ro})
            await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})

        try:
            controller.submit(_set_access)
            refresh_ui_now()
            show_toast(f"{name}: {'View Only' if new_ro else 'Full Access'}")
        except Exception as exc:
            messagebox.showerror("Device Access", str(exc))

    def revoke_peer(peer_id: str, name: str) -> None:
        if not messagebox.askyesno("Disconnect Device", f"Unlink {name}?"):
            return

        async def _revoke(h: MacHubServer) -> None:
            await h.disconnect_and_revoke_peer(peer_id, notify_peer=True)

        try:
            controller.submit(_revoke)
            refresh_ui_now()
            show_toast(f"Unlinked {name}")
        except Exception as exc:
            messagebox.showerror("Disconnect", str(exc))

    def update_qr_display() -> None:
        snap = state["snapshot"]
        mode = state["qr_mode"]
        for k, btn in mode_buttons.items():
            active = k == mode
            btn.configure(
                bg=THEME["obsidian"] if active else THEME["linen"],
                fg=THEME["white"] if active else THEME["ink"],
            )

        lan_urls = select_qr_lan_urls(snap.get("lan_urls") or [])
        ifaces = snap.get("interfaces") or []
        selected_url: Optional[str] = None
        if lan_urls:
            idx = state["selected_lan_idx"] % len(lan_urls)
            selected_url = lan_urls[idx]
            if idx < len(ifaces):
                iface_var.set(f"{ifaces[idx]['name']} · {ifaces[idx]['ip']}")
            else:
                iface_var.set(selected_url)
        else:
            iface_var.set("No Wi-Fi IP detected")

        port = snap.get("port") or 8765
        target = build_qr_target_url(
            mode,
            selected_lan_url=selected_url,
            pairing=snap.get("pairing") or {},
            fallback_local_url=f"http://127.0.0.1:{port}",
        )
        qr_url_label.configure(text=target)
        if target != state["last_qr_text"]:
            state["last_qr_text"] = target
            pil_img = build_qr_pil_image(target, qr_size)
            photo = ImageTk.PhotoImage(pil_img)
            state["qr_photo"] = photo
            qr_label.configure(image=photo, text="")
        root.after_idle(_sync_left_scroll)

    def open_peer_access_popover(
        peer_id: str,
        name: str,
        policy: Optional[dict[str, Any]],
        readonly: bool,
        anchor: Optional[tk.Widget] = None,
    ) -> None:
        def _save_peer(pol_out: dict[str, Any], new_ro: bool, _apply_all: bool) -> None:
            async def _set_access(h: MacHubServer) -> None:
                h.pair_store.set_peer_access(
                    peer_id,
                    readonly=new_ro,
                    allowed_roots=pol_out["allowed_roots"],
                    allowed_paths=pol_out["allowed_paths"],
                    denied_paths=pol_out["denied_paths"],
                )
                conn = h.connected_peers.get(peer_id)
                if conn is not None:
                    await conn.rpc.notify(
                        "peer.access_changed",
                        {"readonly": new_ro, "access_policy": pol_out},
                    )
                await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})

            try:
                controller.submit(_set_access)
                record_recent_option("Device Access Control")
                refresh_ui_now()
                show_toast(f"{name}: {_policy_summary(pol_out, new_ro)}")
            except Exception as exc:
                messagebox.showerror("Device Access", str(exc))

        open_access_popover(
            anchor,
            title=f"Access for {name}",
            initial_policy=policy,
            readonly_initial=readonly,
            show_readonly=True,
            show_apply_existing=False,
            on_save=_save_peer,
        )

    def render_peers(peers: list[dict[str, Any]]) -> None:
        for w in peers_list_frame.winfo_children():
            w.destroy()

        deduped = _dedupe_peers(peers)
        online = [p for p in deduped if p.get("connected")]
        offline = [p for p in deduped if not p.get("connected")]
        peers_count_lbl.configure(
            text=f"{len(online)} online",
            fg=THEME["green"] if online else THEME["brown"],
            bg=THEME["green_soft"] if online else THEME["brown_soft"],
        )

        if not deduped:
            empty_box = tk.Frame(
                peers_list_frame,
                bg=THEME["ivory"],
                highlightbackground=THEME["border"],
                highlightthickness=1,
                padx=s(16),
                pady=s(18),
            )
            empty_box.pack(fill="x", pady=s(6))
            tk.Label(
                empty_box,
                text="Waiting for your Android or iPhone",
                font=(font_family, 10, "bold"),
                fg=THEME["ink"],
                bg=THEME["ivory"],
            ).pack(anchor="w")
            tk.Label(
                empty_box,
                text="Scan the QR code on the left or enter the 6-digit PIN in the NoBorders mobile app. Connected phones mount straight into Windows File Explorer.",
                font=(font_family, 9),
                fg=THEME["muted"],
                bg=THEME["ivory"],
                justify="left",
                wraplength=s(520),
            ).pack(anchor="w", pady=(s(4), 0))
            return

        for p in online + offline[:4]:
            connected = bool(p.get("connected"))
            row = tk.Frame(
                peers_list_frame,
                bg=THEME["ivory"] if connected else THEME["white"],
                highlightbackground=THEME["border"],
                highlightthickness=1,
                padx=s(12),
                pady=s(10),
            )
            row.pack(fill="x", pady=(0, s(8)))

            info = tk.Frame(row, bg=row["bg"])
            info.pack(side="left", fill="x", expand=True)
            title = f"{p.get('name', 'Phone')}  ·  {str(p.get('platform', 'phone')).upper()}"
            tk.Label(
                info,
                text=title,
                font=(font_family, 10, "bold"),
                fg=THEME["ink"],
                bg=row["bg"],
            ).pack(anchor="w")

            sub_parts = ["Online" if connected else "Offline"]
            if connected and p.get("transport"):
                sub_parts.append(str(p.get("transport")).upper())
            ro_flag = bool(p.get("readonly"))
            pol_obj = p.get("access_policy") if isinstance(p.get("access_policy"), dict) else {}
            sub_parts.append(_policy_summary(pol_obj, ro_flag))
            if p.get("finder_mounted") and p.get("mounted_path"):
                sub_parts.append(f"Mounted {p['mounted_path']}")
            elif p.get("mount_error"):
                sub_parts.append(str(p["mount_error"]))
            tk.Label(
                info,
                text=" · ".join(sub_parts),
                font=(font_family, 9),
                fg=THEME["green"] if p.get("finder_mounted") else (THEME["amber"] if p.get("mount_error") else THEME["muted"]),
                bg=row["bg"],
                wraplength=s(360),
                justify="left",
            ).pack(anchor="w")

            pid = str(p.get("peer_id", ""))
            pname = str(p.get("name", "Phone"))
            btn_box = tk.Frame(row, bg=row["bg"])
            btn_box.pack(side="right")
            if connected:
                styled_button(
                    btn_box,
                    text="Reveal" if p.get("finder_mounted") else "Explorer",
                    command=lambda d=pid: open_peer_explorer(d),
                    bg=THEME["obsidian"],
                    fg=THEME["white"],
                    hover_bg=THEME["charcoal_hover"],
                    font_size=9,
                    padx=9,
                    pady=4,
                ).pack(side="left")
                styled_button(
                    btn_box,
                    text="Play Media",
                    command=lambda d=pid: open_media_player(peer_id=d, browse=True),
                    bg=THEME["charcoal"],
                    fg=THEME["white"],
                    hover_bg=THEME["charcoal_hover"],
                    font_size=9,
                    padx=8,
                    pady=4,
                ).pack(side="left", padx=(s(6), 0))
                styled_button(
                    btn_box,
                    text="Send Files…",
                    command=lambda d=pid, n=pname: send_files_to_peer(d, n),
                    bg=THEME["brown"],
                    fg=THEME["white"],
                    hover_bg=THEME["brown_hover"],
                    font_size=9,
                    padx=9,
                    pady=4,
                ).pack(side="left", padx=(s(6), 0))
            access_btn_ref: dict[str, Any] = {}
            access_btn = styled_button(
                btn_box,
                text="Access ▾",
                command=lambda d=pid, n=pname, po=pol_obj, r=ro_flag, ref=access_btn_ref: open_peer_access_popover(d, n, po, r, ref.get("btn")),
                bg=THEME["amber_soft"] if (ro_flag or pol_obj.get("allowed_roots") is not None or pol_obj.get("denied_paths")) else THEME["linen"],
                fg=THEME["amber"] if (ro_flag or pol_obj.get("allowed_roots") is not None or pol_obj.get("denied_paths")) else THEME["ink"],
                hover_bg=THEME["linen_hover"],
                font_size=9,
                bold=False,
                padx=8,
                pady=4,
            )
            access_btn_ref["btn"] = access_btn
            access_btn.pack(side="left", padx=(s(6), 0))
            styled_button(
                btn_box,
                text="Unlink",
                command=lambda d=pid, n=pname: revoke_peer(d, n),
                bg=THEME["danger_soft"],
                fg=THEME["danger"],
                hover_bg=THEME["linen_hover"],
                font_size=9,
                bold=False,
                padx=9,
                pady=4,
            ).pack(side="left", padx=(s(6), 0))

    last_peer_sig = ""
    last_clip_sig = ""
    last_update_sig = ""
    state["clip_photo"] = None
    refresh_inflight = {"busy": False}

    def apply_snapshot(snap: dict[str, Any]) -> None:
        nonlocal last_peer_sig, last_clip_sig, last_update_sig
        state["snapshot"] = snap

        if snap.get("error"):
            err_banner.configure(text=f"Hub error: {snap['error']}")
            err_banner.pack(fill="x", side="top", before=main)
        else:
            err_banner.pack_forget()
        denied_folders = [fp.get("name", "Folder") for fp in (snap.get("folder_permissions") or []) if fp.get("status") == "denied"]
        if denied_folders:
            perm_banner_lbl.configure(text=f"Folder access blocked: {', '.join(denied_folders[:4])}")
            if not perm_banner.winfo_ismapped():
                perm_banner.pack(fill="x", side="top", before=main)
        else:
            perm_banner.pack_forget()
            err_banner.pack_forget()

        online = bool(snap.get("online"))
        if online and not state["startup_update_triggered"]:
            state["startup_update_triggered"] = True
            root.after(1200, lambda: trigger_update_check(force=False))
        upd_snap = snap.get("update") or {}
        upd_sig = json.dumps(
            [
                snap.get("update_checking"),
                snap.get("update_error"),
                upd_snap.get("latest_version"),
                upd_snap.get("update_available"),
                upd_snap.get("checked_at"),
            ],
            sort_keys=True,
        )
        if upd_sig != last_update_sig:
            last_update_sig = upd_sig
            refresh_update_ui()
        linked = snap.get("linked_remote")
        pill_txt = "Online" if online else "Starting..."
        if linked and linked.get("connected"):
            pill_txt = f"Online · Linked to {linked.get('mac_name', 'Hub')}"
        status_pill.configure(
            text=pill_txt,
            bg=THEME["green"] if online else THEME["brown"],
        )
        device_lbl.configure(text=f"{snap.get('mac_name', '')}  ·  http://127.0.0.1:{snap.get('port', 8765)}")

        roots_cnt = len(snap.get("roots") or [])
        wd_port = snap.get("webdav_port")
        relay_state = "Away-from-Home Active" if snap.get("relay_connected") else ("Relay Ready" if snap.get("relay_url") else "Same Wi-Fi / Hotspot")
        wd_text = f"Explorer Drive Ready (:{wd_port})" if wd_port else "Explorer Drive Off"
        telemetry_lbl.configure(text=f"{roots_cnt} Shared Folders   ·   {wd_text}   ·   {relay_state}")

        raw_pin = str((snap.get("pairing") or {}).get("pin") or "------")
        fmt_pin = f"{raw_pin[:3]} {raw_pin[3:]}" if len(raw_pin) == 6 else raw_pin
        pin_val_lbl.configure(text=fmt_pin)
        update_qr_display()

        peers = snap.get("peers") or []
        peer_sig = json.dumps(peers, sort_keys=True)
        if peer_sig != last_peer_sig:
            last_peer_sig = peer_sig
            render_peers(peers)

        hist = snap.get("clipboard_history") or []
        clip_sig = json.dumps([(h.get("id"), h.get("sha256"), h.get("kind")) for h in hist[:10]], sort_keys=True)
        if clip_sig != last_clip_sig:
            last_clip_sig = clip_sig
            if hist and hist[0].get("kind") == "image" and hist[0].get("image_b64"):
                try:
                    raw = base64.b64decode(hist[0]["image_b64"])
                    with Image.open(io.BytesIO(raw)) as im:
                        im_thumb = im.copy()
                        im_thumb.thumbnail((s(200), s(96)))
                        clip_photo = ImageTk.PhotoImage(im_thumb)
                    state["clip_photo"] = clip_photo
                    clip_img_preview.configure(image=clip_photo)
                    if not clip_img_bar.winfo_ismapped():
                        clip_img_bar.pack(fill="x", pady=(0, s(8)), before=clip_hist_list)
                except Exception:
                    clip_img_bar.pack_forget()
            else:
                clip_img_bar.pack_forget()

            clip_hist_list.delete(0, "end")
            for item in hist[:12]:
                preview = str(item.get("text", "")).replace("\n", " ")[:90]
                src = str(item.get("source_name", "Device"))
                prefix = "Image · " if item.get("kind") == "image" else ""
                clip_hist_list.insert("end", f" [{src}]  {prefix}{preview}")
            if hist:
                clip_source_lbl.configure(text=f"Latest from {hist[0].get('source_name', 'Device')} (click to copy)")

    def refresh_ui_now() -> None:
        apply_snapshot(controller.snapshot())

    def _poll_snapshot_worker() -> None:
        try:
            snap = controller.snapshot()
        except Exception:
            snap = None

        def _finish() -> None:
            refresh_inflight["busy"] = False
            if snap is not None:
                apply_snapshot(snap)

        try:
            root.after(0, _finish)
        except tk.TclError:
            refresh_inflight["busy"] = False

    def tick() -> None:
        if not refresh_inflight["busy"]:
            refresh_inflight["busy"] = True
            threading.Thread(target=_poll_snapshot_worker, name="noborders-ui-poll", daemon=True).start()
        root.after(700, tick)

    tray_icon_ref: dict[str, Any] = {"icon": None}

    def quit_app() -> None:
        ic = tray_icon_ref.get("icon")
        if ic is not None:
            try:
                ic.stop()
            except Exception:
                pass
            tray_icon_ref["icon"] = None
        controller.stop()
        try:
            root.destroy()
        except Exception:
            pass

    def restore_window() -> None:
        root.deiconify()
        root.lift()
        try:
            root.focus_force()
        except Exception:
            pass

    def setup_tray() -> None:
        if sys.platform != "win32":
            return
        try:
            import pystray  # type: ignore[import-not-found]
        except Exception:
            return

        menu = pystray.Menu(
            pystray.MenuItem("Open NoBorders", lambda _i, _m: root.after(0, restore_window), default=True),
            pystray.MenuItem(
                f"Check for Updates (v{__version__})",
                lambda _i, _m: root.after(0, lambda: (restore_window(), open_update_dialog(parent=root, auto_check=True))),
            ),
            pystray.MenuItem("Copy Pairing PIN", lambda _i, _m: root.after(0, copy_pin)),
            pystray.MenuItem("Quit NoBorders", lambda _i, _m: root.after(0, quit_app)),
        )
        icon = pystray.Icon("NoBorders", build_app_icon_image(64), f"NoBorders Hub v{__version__}", menu)
        tray_icon_ref["icon"] = icon
        threading.Thread(target=icon.run, name="noborders-tray", daemon=True).start()

    setup_tray()

    def periodic_update_poll() -> None:
        controller.check_updates_if_stale(
            on_done=lambda _info, _err: _schedule_update_ui_refresh(notify_user=True),
        )
        try:
            root.after(int(controller.update_poll_interval_sec * 1000), periodic_update_poll)
        except Exception:
            pass

    def on_close() -> None:
        if controller.settings.minimize_to_tray and tray_icon_ref.get("icon") is not None:
            root.withdraw()
            return
        quit_app()

    root.protocol("WM_DELETE_WINDOW", on_close)
    refresh_ui_now()
    root.after(700, tick)
    root.after(int(controller.update_poll_interval_sec * 1000), periodic_update_poll)
    root.mainloop()


def main(argv: list[str] | None = None) -> None:
    args = list(argv) if argv is not None else sys.argv[1:]
    _redirect_headless_stdio()
    if "--smoke-out" in args or "--smoke-test" in args:
        out_path: Optional[Path] = None
        if "--smoke-out" in args:
            idx = args.index("--smoke-out")
            if idx + 1 >= len(args):
                raise SystemExit("--smoke-out requires a file path")
            out_path = Path(args[idx + 1])
        try:
            run_smoke_test(out_path)
        except Exception as exc:
            import traceback

            if out_path is not None:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(f"FAIL {exc}\n{traceback.format_exc()}", encoding="utf-8")
            raise
        return
    if "--cli" in args:
        from ..mac.cli import main as cli_main

        cli_main([a for a in args if a != "--cli"])
        return
    launch_gui()


if __name__ == "__main__":
    main()

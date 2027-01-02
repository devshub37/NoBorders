"""Finder and Windows Explorer WebDAV mount lifecycle management."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from ..core.rpc import RpcError

if TYPE_CHECKING:
    from .server import MacHubServer

logger = logging.getLogger(__name__)


class WebDAVMountManager:
    """Manages Finder (macOS) and File Explorer (Windows) WebDAV drive mounts for peers."""

    def __init__(self, hub: "MacHubServer") -> None:
        self._hub = hub
        self.mounted_finder_paths: dict[str, Path] = {}
        self.finder_opened_once: set[str] = set()
        self.finder_unmount_tasks: dict[str, asyncio.Task[None]] = {}
        self.last_mount_errors: dict[str, str] = {}
        self.finder_mount_lock = asyncio.Lock()
        self.mount_status_cache: tuple[float, dict[str, str]] = (0.0, {})
        self._mount_refresh_task: Optional[asyncio.Task[dict[str, str]]] = None

    async def stop(self) -> None:
        for task in list(self.finder_unmount_tasks.values()):
            task.cancel()
        self.finder_unmount_tasks.clear()
        refresh_task = self._mount_refresh_task
        self._mount_refresh_task = None
        if refresh_task is not None and not refresh_task.done():
            refresh_task.cancel()
            try:
                await refresh_task
            except (asyncio.CancelledError, Exception):
                pass

    @staticmethod
    def win32_creation_flags() -> int:
        return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    @staticmethod
    def extract_win32_drive(text: str) -> Optional[str]:
        m = re.search(r"(?<![A-Za-z0-9_])([A-Za-z]:)(?=$|[\s\\/.])", text)
        return m.group(1).upper() if m else None

    @staticmethod
    def parse_windows_net_use(output: str) -> dict[str, str]:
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
                drv = WebDAVMountManager.extract_win32_drive(line)
                if drv:
                    mounts[f"{drv}\\"] = pending_remote
                pending_remote = ""
        return mounts

    @staticmethod
    def win_remote_matches_url(remote: str, webdav_url: str) -> bool:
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
    def win32_unc_for_webdav(webdav_url: str) -> Optional[str]:
        parsed = urllib.parse.urlparse(webdav_url)
        if not parsed.hostname or not parsed.port:
            return None
        tail = parsed.path.strip("/").replace("/", "\\")
        return f"\\\\{parsed.hostname}@{parsed.port}\\DavWWWRoot\\{tail}"

    @staticmethod
    def parse_webdav_mounts() -> dict[str, str]:
        if sys.platform == "win32":
            try:
                res = subprocess.run(
                    ["net", "use"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                    creationflags=WebDAVMountManager.win32_creation_flags(),
                )
                return WebDAVMountManager.parse_windows_net_use(res.stdout)
            except Exception as exc:
                logger.debug("Failed to list Windows WebDAV mounts: %s", exc)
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
        except Exception as exc:
            logger.debug("Failed to list macOS WebDAV mounts: %s", exc)
            return {}

    @staticmethod
    def safe_mount_key(mount_point: Path) -> str:
        """Normalize a mount path without calling lstat() on the mount itself (avoids WebDAV self-deadlock)."""
        try:
            return os.path.normpath(str(mount_point.parent.resolve() / mount_point.name))
        except OSError:
            return os.path.normpath(str(mount_point))

    @staticmethod
    def unmount_path_sync(mount_point: Path) -> None:
        if sys.platform == "win32":
            drive = str(mount_point).rstrip("\\")
            if drive:
                subprocess.run(
                    ["net", "use", drive, "/delete", "/yes"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                    creationflags=WebDAVMountManager.win32_creation_flags(),
                )
            return
        if sys.platform != "darwin":
            return
        resolved = WebDAVMountManager.safe_mount_key(mount_point)
        mounts = WebDAVMountManager.parse_webdav_mounts()
        if resolved in mounts or str(mount_point) in mounts:
            subprocess.run(["umount", "-f", str(mount_point)], capture_output=True, text=True, timeout=5, check=False)
            mounts_after = WebDAVMountManager.parse_webdav_mounts()
            if resolved in mounts_after or str(mount_point) in mounts_after:
                subprocess.run(["diskutil", "unmount", "force", str(mount_point)], capture_output=True, text=True, timeout=5, check=False)
        if not (resolved in WebDAVMountManager.parse_webdav_mounts() or str(mount_point) in WebDAVMountManager.parse_webdav_mounts()):
            if mount_point.exists() and mount_point.is_dir():
                try:
                    if not any(mount_point.iterdir()):
                        mount_point.rmdir()
                except OSError:
                    pass

    @staticmethod
    def is_path_webdav_mounted_sync(mount_point: Path) -> bool:
        if sys.platform == "win32":
            mounts = WebDAVMountManager.parse_webdav_mounts()
            raw = str(mount_point).rstrip("\\").lower()
            for drv, remote in mounts.items():
                if drv.rstrip("\\").lower() == raw:
                    return True
                if remote.rstrip("\\").lower() == raw:
                    return True
            return False
        if sys.platform != "darwin":
            return False
        mounts = WebDAVMountManager.parse_webdav_mounts()
        target_str = str(mount_point)
        resolved_str = WebDAVMountManager.safe_mount_key(mount_point)
        return resolved_str in mounts or target_str in mounts

    @staticmethod
    def cleanup_stale_windows_mounts_sync(webdav_port: int = 8769) -> None:
        if sys.platform != "win32":
            return
        for drv, remote in list(WebDAVMountManager.parse_webdav_mounts().items()):
            norm_remote = remote.replace("\\", "/").lower()
            if (
                f":{webdav_port}/webdav" in norm_remote
                or f"@{webdav_port}/davwwwroot/webdav" in norm_remote
            ):
                WebDAVMountManager.unmount_path_sync(Path(drv))

    @staticmethod
    def cleanup_stale_finder_mounts_sync(drives_dir: Path) -> None:
        if sys.platform != "darwin":
            return
        prefixes = {str(drives_dir)}
        try:
            prefixes.add(str(drives_dir.resolve()))
        except OSError:
            pass
        for mnt_path in list(WebDAVMountManager.parse_webdav_mounts().keys()):
            if any(mnt_path == p or mnt_path.startswith(p + "/") for p in prefixes):
                WebDAVMountManager.unmount_path_sync(Path(mnt_path))

    @staticmethod
    def mount_win32_webdav_sync(
        webdav_url: str,
        prev_path: Optional[Path],
    ) -> tuple[bool, Optional[Path], Optional[str]]:
        mounts = WebDAVMountManager.parse_webdav_mounts()
        for drv, remote in mounts.items():
            if WebDAVMountManager.win_remote_matches_url(remote, webdav_url):
                return True, Path(drv), None
        if prev_path is not None:
            WebDAVMountManager.unmount_path_sync(prev_path)

        candidates = [webdav_url]
        unc = WebDAVMountManager.win32_unc_for_webdav(webdav_url)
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
                    creationflags=WebDAVMountManager.win32_creation_flags(),
                )
                if res.returncode == 0:
                    drv_token = WebDAVMountManager.extract_win32_drive(res.stdout)
                    if drv_token:
                        return True, Path(f"{drv_token}\\"), None
                    refreshed = WebDAVMountManager.parse_webdav_mounts()
                    for drv, remote in refreshed.items():
                        if WebDAVMountManager.win_remote_matches_url(remote, webdav_url):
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
    def mount_webdav_sync(
        folder_name: str,
        webdav_url: str,
        mount_point: Path,
        prev_path: Optional[Path],
    ) -> tuple[bool, Optional[str]]:
        mount_point.parent.mkdir(parents=True, exist_ok=True)
        mounts = WebDAVMountManager.parse_webdav_mounts()
        target_str = str(mount_point)
        resolved_str = WebDAVMountManager.safe_mount_key(mount_point)
        existing_src = mounts.get(resolved_str) or mounts.get(target_str)
        if existing_src == webdav_url:
            return True, None
        if existing_src is not None:
            WebDAVMountManager.unmount_path_sync(mount_point)
        if prev_path and prev_path != mount_point:
            WebDAVMountManager.unmount_path_sync(prev_path)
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

    def finder_mount_name(self, device_id: str) -> str:
        if not device_id:
            return "NoBorders Devices"
        if device_id == "mac":
            host_tag = "Windows" if sys.platform == "win32" else "Mac"
            return f"{self._hub.identity.device_name} ({host_tag})"
        peer = self._hub.connected_peers.get(device_id)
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
            for other in self._hub.connected_peers.values()
        )
        return f"{clean} ({device_id[:4]})" if dup else clean

    async def _do_refresh_webdav_mounts(self) -> dict[str, str]:
        try:
            fresh = await asyncio.to_thread(self._hub._parse_webdav_mounts)
            self.mount_status_cache = (time.monotonic(), fresh)
            return fresh
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Async WebDAV mount refresh failed: %s", exc)
            return self.mount_status_cache[1]

    def _ensure_mount_refresh_task(self, loop: asyncio.AbstractEventLoop) -> asyncio.Task[dict[str, str]]:
        task = self._mount_refresh_task
        if task is not None and not task.done():
            return task
        task = loop.create_task(self._do_refresh_webdav_mounts())
        self._mount_refresh_task = task

        def _clear(t: asyncio.Task[dict[str, str]]) -> None:
            if self._mount_refresh_task is t:
                self._mount_refresh_task = None

        task.add_done_callback(_clear)
        return task

    async def refresh_webdav_mounts_async(self, *, force: bool = False) -> dict[str, str]:
        if sys.platform not in {"darwin", "win32"}:
            return {}
        now = time.monotonic()
        ts, mounts = self.mount_status_cache
        if not force and (now - ts < 2.0):
            return mounts
        if force:
            return await self._do_refresh_webdav_mounts()
        loop = asyncio.get_running_loop()
        task = self._ensure_mount_refresh_task(loop)
        return await asyncio.shield(task)

    def cached_webdav_mounts(self) -> dict[str, str]:
        if sys.platform not in {"darwin", "win32"}:
            return {}
        now = time.monotonic()
        ts, mounts = self.mount_status_cache
        if now - ts < 2.0:
            return mounts
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            self._ensure_mount_refresh_task(loop)
            return mounts
        mounts = self._hub._parse_webdav_mounts()
        self.mount_status_cache = (now, mounts)
        return mounts

    def is_mount_active_cached(self, mount_point: Path) -> bool:
        if sys.platform not in {"darwin", "win32"}:
            return False
        mounts = self.cached_webdav_mounts()
        if sys.platform == "win32":
            raw = str(mount_point).rstrip("\\").lower()
            return any(
                drv.rstrip("\\").lower() == raw or remote.rstrip("\\").lower() == raw
                for drv, remote in mounts.items()
            )
        target_str = str(mount_point)
        resolved_str = self._hub._safe_mount_key(mount_point)
        return resolved_str in mounts or target_str in mounts

    async def unmount_peer_from_finder(self, device_id: str) -> None:
        self.finder_opened_once.discard(device_id)
        self.last_mount_errors.pop(device_id, None)
        mount_point = self.mounted_finder_paths.pop(device_id, None)
        if mount_point is None:
            return
        await asyncio.to_thread(self._hub._unmount_path_sync, mount_point)
        await self.refresh_webdav_mounts_async(force=True)

    async def mount_peer_in_finder(self, device_id: str, *, open_window: bool = True) -> dict[str, Any]:
        hub = self._hub
        if not hub.bound_webdav_port:
            raise RpcError("webdav_disabled", "WebDAV is disabled", status=400)
        if device_id and device_id != "mac" and device_id not in hub.connected_peers:
            raise RpcError("peer_offline", "Phone is not connected", status=404)

        suffix = f"{device_id}/" if device_id else ""
        webdav_url = f"http://{hub.config.webdav_host}:{hub.bound_webdav_port}/webdav/{suffix}"
        mounted_path: Optional[str] = None
        mount_error: Optional[str] = None

        if sys.platform == "darwin":
            async with self.finder_mount_lock:
                folder_name = self.finder_mount_name(device_id)
                mount_point = hub.config.finder_drives_dir / folder_name
                prev_path = self.mounted_finder_paths.get(device_id)
                ok, mount_error = await asyncio.to_thread(
                    hub._mount_webdav_sync,
                    folder_name,
                    webdav_url,
                    mount_point,
                    prev_path,
                )
                if ok:
                    self.mounted_finder_paths[device_id] = mount_point
                    self.last_mount_errors.pop(device_id, None)
                    mounted_path = str(mount_point)
                    await self.refresh_webdav_mounts_async(force=True)
                    if open_window:
                        await asyncio.to_thread(
                            subprocess.run,
                            ["open", "-a", "Finder", str(mount_point)],
                            check=False,
                        )
                elif mount_error:
                    self.last_mount_errors[device_id] = mount_error
        elif sys.platform == "win32":
            async with self.finder_mount_lock:
                prev_path = self.mounted_finder_paths.get(device_id)
                ok, mount_point, mount_error = await asyncio.to_thread(
                    hub._mount_win32_webdav_sync,
                    webdav_url,
                    prev_path,
                )
                if ok and mount_point is not None:
                    self.mounted_finder_paths[device_id] = mount_point
                    self.last_mount_errors.pop(device_id, None)
                    mounted_path = str(mount_point)
                    await self.refresh_webdav_mounts_async(force=True)
                    if open_window:
                        def _open_win_explorer() -> None:
                            explorer_bin = shutil.which("explorer.exe") or os.path.join(
                                os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe"
                            )
                            subprocess.Popen(
                                [explorer_bin, str(mount_point)],
                                creationflags=hub._win32_creation_flags(),
                            )

                        await asyncio.to_thread(_open_win_explorer)
                elif mount_error:
                    self.last_mount_errors[device_id] = mount_error

        if sys.platform == "win32":
            unc_hint = hub._win32_unc_for_webdav(webdav_url) or webdav_url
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

    async def auto_mount_peer_task(self, peer_id: str) -> None:
        hub = self._hub
        await asyncio.sleep(0.15)
        if peer_id not in hub.connected_peers or not hub.config.auto_mount_finder or not hub.bound_webdav_port:
            return
        try:
            existing_path = self.mounted_finder_paths.get(peer_id)
            still_mounted = bool(
                existing_path is not None
                and await asyncio.to_thread(hub._is_path_webdav_mounted_sync, existing_path)
            )
            should_open = (peer_id not in self.finder_opened_once) or (not still_mounted)
            res = await hub.mount_peer_in_finder(peer_id, open_window=should_open)
            if res.get("mounted_path"):
                self.finder_opened_once.add(peer_id)
            await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})
        except Exception as exc:
            self.last_mount_errors[peer_id] = str(exc)
            await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})

    def schedule_finder_unmount(self, peer_id: str) -> None:
        hub = self._hub
        prev = self.finder_unmount_tasks.pop(peer_id, None)
        if prev:
            prev.cancel()

        async def _delayed() -> None:
            try:
                await asyncio.sleep(3.5)
                if peer_id not in hub.connected_peers:
                    await hub.unmount_peer_from_finder(peer_id)
                    await hub._broadcast_browser_event("peers.changed", {"peers": hub._peers_payload()})
            except asyncio.CancelledError:
                pass

        self.finder_unmount_tasks[peer_id] = asyncio.create_task(_delayed())

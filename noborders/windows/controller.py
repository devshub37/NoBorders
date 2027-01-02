"""Hub orchestration, settings persistence, canonical access helpers, and self-updater logic."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import platform
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Coroutine, Optional
from urllib.parse import urlsplit

from .. import __version__
from ..core.config import MacConfig, PhoneAgentConfig, RootSpec, default_host_roots, default_state_dir
from ..core.discovery import get_local_ipv4_interfaces
from ..core.logging_setup import read_log_tail
from ..core.rpc import write_remote_file_stream
from ..core.updater import (
    check_for_updates,
    download_verified_asset,
    normalize_version_str,
    stage_windows_update,
)
from ..hub.server import MacHubServer
from ..phone.agent import PhonePeerAgent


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
    allow_permanent_delete: bool = False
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
        return base / "desktop_settings.json"

    @classmethod
    def load(cls, state_dir: Optional[Path] = None) -> "DesktopSettings":
        base = state_dir or default_state_dir()
        primary = cls.settings_path(base)
        legacy = base / "app_settings.json"
        migrating = False
        if primary.exists():
            source = primary
        elif legacy.exists():
            source = legacy
            migrating = True
        else:
            return cls()
        try:
            raw = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return cls()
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
                for item in (raw.get("recent_options") or raw.get("recentlyUsedOptions") or [])
                if isinstance(item, str) and item.strip()
            ][:8]
            loaded = cls(
                relay_url=str(raw.get("relay_url", raw.get("relayURL", "")) or ""),
                public_relay_url=str(raw.get("public_relay_url", "") or ""),
                device_name=str(raw.get("device_name", raw.get("deviceName", "")) or ""),
                auto_mount_finder=bool(raw.get("auto_mount_finder", raw.get("autoMountFinder", True))),
                allow_permanent_delete=bool(raw.get("allow_permanent_delete", raw.get("allowPermanentDelete", False))),
                minimize_to_tray=bool(raw.get("minimize_to_tray", True)),
                run_at_startup=bool(raw.get("run_at_startup", False)),
                last_notified_update_version=str(raw.get("last_notified_update_version", "") or ""),
                dismissed_update_prompt_version=str(raw.get("dismissed_update_prompt_version", "") or ""),
                skipped_update_version=str(raw.get("skipped_update_version", "") or ""),
                recent_options=recent,
                custom_roots=roots,
            )
            if migrating:
                # Persist migrated copy to desktop_settings.json; NEVER delete app_settings.json
                # because macOS NoBordersHubClient shares ~/.noborders/app_settings.json.
                try:
                    loaded.save(base)
                except OSError:
                    pass
            return loaded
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
        path = self.settings_path(base)
        payload = json.dumps(asdict(self), indent=2)
        tmp = base / f".desktop_settings.{uuid.uuid4().hex[:8]}.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            os.replace(tmp, path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise
        return path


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


def canonical_access_policy(
    policy: Optional[dict[str, Any]] = None,
    *,
    readonly: Optional[bool] = None,
) -> dict[str, Any]:
    """Build a canonical `access_policy` dict preserving View Only (`readonly=True`) default."""
    pol = policy if isinstance(policy, dict) else {}
    ro = bool(readonly) if readonly is not None else bool(pol.get("readonly", True))
    ar = pol.get("allowed_roots")
    ap = pol.get("allowed_paths")
    dp = pol.get("denied_paths")
    return {
        "readonly": ro,
        "allowed_roots": [str(x).strip().strip("/") for x in ar if str(x).strip()] if isinstance(ar, list) else None,
        "allowed_paths": [str(x).strip().strip("/") for x in ap if str(x).strip()] if isinstance(ap, list) else None,
        "denied_paths": [str(x).strip().strip("/") for x in (dp or []) if str(x).strip()] if isinstance(dp, list) else [],
    }


def extract_peer_access_policy(peer: dict[str, Any]) -> dict[str, Any]:
    """Read canonical `access_policy` first, falling back to flat top-level keys only when absent."""
    nested = peer.get("access_policy") if isinstance(peer.get("access_policy"), dict) else {}

    def _pick(key: str, default: Any) -> Any:
        if key in nested:
            return nested[key]
        if key in peer:
            return peer[key]
        return default

    return canonical_access_policy(
        {
            "readonly": bool(_pick("readonly", True)),
            "allowed_roots": _pick("allowed_roots", None),
            "allowed_paths": _pick("allowed_paths", None),
            "denied_paths": _pick("denied_paths", []),
        }
    )


def canonical_access_changed_payload(
    policy: Optional[dict[str, Any]] = None,
    *,
    readonly: Optional[bool] = None,
) -> dict[str, Any]:
    """Return canonical `peer.access_changed` notification params matching docs/PROTOCOL.md."""
    canonical = canonical_access_policy(policy, readonly=readonly)
    return {
        "readonly": canonical["readonly"],
        "allowed_roots": list(canonical["allowed_roots"]) if canonical["allowed_roots"] is not None else None,
        "allowed_paths": list(canonical["allowed_paths"]) if canonical["allowed_paths"] is not None else None,
        "denied_paths": list(canonical["denied_paths"]),
        "access_policy": dict(canonical),
    }


def dedupe_peers(raw_peers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate peers by hardware_id, preferring active/most-recently-seen entries."""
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


def policy_summary(policy: Optional[dict[str, Any]], readonly: Optional[bool] = None) -> str:
    """Human-readable summary for a peer or default access policy."""
    pol = canonical_access_policy(policy, readonly=readonly)
    ro = bool(pol.get("readonly", True))
    ar = pol.get("allowed_roots")
    ap = pol.get("allowed_paths")
    dp = pol.get("denied_paths") or []
    parts: list[str] = []
    if ro:
        parts.append("View Only")
    if ar == [] and (ap is None or ap == []):
        parts.append("Blocked")
    elif ar is not None or ap is not None or dp:
        parts.append("Custom Access")
    else:
        parts.append("Full Access" if not ro else "All Folders")
    return " · ".join(parts)


def check_webclient_status() -> str:
    """Check whether the Windows WebClient service (required for WebDAV drives) is running."""
    if sys.platform != "win32":
        return "Windows-only service"
    try:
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
            except FileNotFoundError:
                status = "missing"
            except OSError as exc:
                if getattr(exc, "errno", None) in (errno.ENOENT, errno.ENOTDIR):
                    status = "missing"
                elif getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM):
                    status = "denied"
                else:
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
            allow_permanent_delete=bool(self.settings.allow_permanent_delete),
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

    def record_recent_option(self, label: str) -> None:
        self.settings.record_recent(label)
        try:
            self.settings.save(self.state_dir)
        except Exception:
            pass

    def set_auto_mount_finder(self, enabled: bool) -> None:
        val = bool(enabled)
        self.settings.auto_mount_finder = val
        self.settings.save(self.state_dir)

        async def _apply(h: MacHubServer) -> None:
            h.config.auto_mount_finder = val
            if val and h.bound_webdav_port and sys.platform in {"darwin", "win32"}:
                for pid in list(h.connected_peers.keys()):
                    asyncio.create_task(h._auto_mount_peer_task(pid))

        self.submit(_apply)

    def set_allow_permanent_delete(self, enabled: bool) -> None:
        val = bool(enabled)
        self.settings.allow_permanent_delete = val
        self.settings.save(self.state_dir)

        loop = self._loop
        with self._lock:
            hub = self._hub
        if not loop or not loop.is_running() or hub is None:
            return

        async def _apply(h: MacHubServer) -> None:
            h.config.allow_permanent_delete = val
            h._save_hub_settings()
            await h._broadcast_browser_event(
                "settings.changed",
                {
                    "auto_mount_finder": h.config.auto_mount_finder,
                    "allow_permanent_delete": bool(h.config.allow_permanent_delete),
                },
            )

        self.submit(_apply)

    def build_diagnostics_bundle(self) -> str:
        """Build a redacted diagnostic JSON bundle (safe offline/unpaired, no tokens/PINs/keys)."""
        snap = self.snapshot()
        raw_relay = str(snap.get("relay_url") or self.settings.relay_url or "").strip()
        relay_host: Optional[str] = None
        if raw_relay:
            try:
                relay_host = urlsplit(raw_relay).hostname
            except Exception:
                relay_host = None

        redacted_peers = [
            {
                "peer_id": p.get("peer_id"),
                "name": p.get("name"),
                "platform": p.get("platform"),
                "connected": bool(p.get("connected")),
                "transport": p.get("transport"),
                "readonly": bool(p.get("readonly", True)),
                "finder_mounted": bool(p.get("finder_mounted")),
            }
            for p in (snap.get("peers") or [])
        ]
        redacted_roots = [
            {
                "root_id": r.get("root_id"),
                "name": r.get("name"),
                "readonly": bool(r.get("readonly", False)),
            }
            for r in (snap.get("roots") or [])
        ]
        redacted_perms = [
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "status": item.get("status"),
            }
            for item in (snap.get("folder_permissions") or self.folder_permissions or [])
        ]
        log_tail = read_log_tail(name="hub", state_dir=self.state_dir, max_lines=100)

        bundle: dict[str, Any] = {
            "app": f"NoBorders-{sys.platform}",
            "version": __version__,
            "os": platform.platform(),
            "python": sys.version.split()[0],
            "online": bool(snap.get("online")),
            "error": snap.get("error"),
            "mac_id": snap.get("mac_id"),
            "mac_name": snap.get("mac_name"),
            "platform": snap.get("platform") or sys.platform,
            "port": snap.get("port"),
            "webdav_port": snap.get("webdav_port"),
            "lan_url_count": len(snap.get("lan_urls") or []),
            "relay_configured": bool(raw_relay),
            "relay_host": relay_host,
            "relay_connected": bool(snap.get("relay_connected")),
            "auto_mount_finder": bool(snap.get("auto_mount_finder", self.settings.auto_mount_finder)),
            "allow_permanent_delete": bool(
                snap.get("allow_permanent_delete", self.settings.allow_permanent_delete)
            ),
            "webclient_status": check_webclient_status(),
            "roots": redacted_roots,
            "peers": redacted_peers,
            "folder_permissions": redacted_perms,
            "log_tail": log_tail,
        }
        return json.dumps(bundle, indent=2, sort_keys=True)

    def regenerate_pin(self) -> None:
        async def _regen(h: MacHubServer) -> None:
            h._active_challenge = h.pair_store.create_pairing_challenge(ttl_seconds=600)

        self.submit(_regen)

    def push_clipboard_text(self, text: str) -> None:
        async def _push(h: MacHubServer) -> None:
            await h.clipboard.set_clipboard(
                text,
                source_id=h.identity.device_id,
                source_name=h.identity.device_name,
                update_system=True,
                broadcast=True,
            )

        self.submit(_push)

    def write_system_clipboard_image(self, raw: bytes) -> None:
        async def _copy_img(h: MacHubServer) -> None:
            await asyncio.to_thread(h.clipboard._write_system_clipboard_image, raw)

        self.submit(_copy_img)

    def list_storage_entries(self, path: str = "") -> list[dict[str, Any]]:
        async def _list(h: MacHubServer) -> list[dict[str, Any]]:
            if not path:
                return h.storage.list_roots_entries()
            res = h.storage.list_dir(path, include_hidden=False)
            return list(res.get("entries") or [])

        return self.submit(_list, timeout=4.0)

    def add_custom_root(self, chosen: Path) -> str:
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
                self.settings.custom_roots.append(
                    CustomRootEntry(id=unique_id, name=name, path=str(path_obj))
                )
                self.settings.save(self.state_dir)

        self.submit(_add)
        return name

    def remove_custom_root(self, root_id: str) -> None:
        async def _rm(h: MacHubServer) -> None:
            if len(h.config.roots) <= 1:
                raise RuntimeError("At least one shared folder must remain.")
            h.config.roots = [r for r in h.config.roots if r.id != root_id]
            h.storage.set_roots(h.config.roots)
            self.settings.custom_roots = [c for c in self.settings.custom_roots if c.id != root_id]
            self.settings.save(self.state_dir)

        self.submit(_rm)

    def set_default_access_policy(
        self,
        policy: dict[str, Any],
        *,
        readonly: Optional[bool] = None,
        apply_to_existing: bool = False,
    ) -> dict[str, Any]:
        pol = canonical_access_policy(policy, readonly=readonly)

        async def _apply(h: MacHubServer) -> dict[str, Any]:
            updated = h.pair_store.set_default_access_policy(
                readonly=bool(pol["readonly"]),
                allowed_roots=pol["allowed_roots"],
                allowed_paths=pol["allowed_paths"],
                denied_paths=pol["denied_paths"],
            )
            if apply_to_existing:
                for p in list(h.pair_store.peers.values()):
                    if p.revoked:
                        continue
                    h.pair_store.set_peer_access(
                        p.peer_id,
                        readonly=bool(updated.get("readonly", True)),
                        allowed_roots=updated["allowed_roots"],
                        allowed_paths=updated["allowed_paths"],
                        denied_paths=updated["denied_paths"],
                    )
                    conn = h.connected_peers.get(p.peer_id)
                    if conn is not None:
                        peer_obj = h.pair_store.get_peer(p.peer_id)
                        peer_pol = peer_obj.access_policy_dict() if peer_obj is not None else dict(updated)
                        await conn.rpc.notify("peer.access_changed", canonical_access_changed_payload(peer_pol))
                await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})
            await h._broadcast_browser_event("settings.changed", {"default_access_policy": updated})
            return updated

        return self.submit(_apply)

    def set_peer_access_policy(
        self,
        peer_id: str,
        policy: dict[str, Any],
        *,
        readonly: Optional[bool] = None,
    ) -> dict[str, Any]:
        pol = canonical_access_policy(policy, readonly=readonly)

        async def _set_access(h: MacHubServer) -> dict[str, Any]:
            h.pair_store.set_peer_access(
                peer_id,
                readonly=bool(pol["readonly"]),
                allowed_roots=pol["allowed_roots"],
                allowed_paths=pol["allowed_paths"],
                denied_paths=pol["denied_paths"],
            )
            peer = h.pair_store.get_peer(peer_id)
            effective_pol = peer.access_policy_dict() if peer is not None else dict(pol)
            conn = h.connected_peers.get(peer_id)
            if conn is not None:
                await conn.rpc.notify("peer.access_changed", canonical_access_changed_payload(effective_pol))
            await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})
            return effective_pol

        return self.submit(_set_access)

    def toggle_peer_readonly(self, peer_id: str, currently_readonly: bool) -> dict[str, Any]:
        new_ro = not bool(currently_readonly)

        async def _toggle(h: MacHubServer) -> dict[str, Any]:
            h.pair_store.set_peer_readonly(peer_id, new_ro)
            peer = h.pair_store.get_peer(peer_id)
            effective_pol = peer.access_policy_dict() if peer is not None else canonical_access_policy(readonly=new_ro)
            conn = h.connected_peers.get(peer_id)
            if conn is not None:
                await conn.rpc.notify("peer.access_changed", canonical_access_changed_payload(effective_pol))
            await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})
            return effective_pol

        return self.submit(_toggle)

    def clear_offline_peers(self) -> int:
        async def _clear(h: MacHubServer) -> int:
            live_ids = set(h.connected_peers.keys())
            removed = 0
            for p in list(h.pair_store.peers.values()):
                if p.peer_id not in live_ids:
                    if h.pair_store.delete_peer(p.peer_id):
                        removed += 1
            if removed:
                await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})
            return removed

        return int(self.submit(_clear))

    def mount_peer_explorer(self, peer_id: str) -> dict[str, Any]:
        async def _mount(h: MacHubServer) -> dict[str, Any]:
            return await h.mount_peer_in_finder(peer_id, open_window=True)

        return self.submit(_mount, timeout=15.0)

    def send_files_to_peer(self, peer_id: str, peer_name: str, paths: list[Path]) -> int:
        async def _iter_file(path_obj: Path, chunk_size: int = 512 * 1024) -> AsyncIterator[bytes]:
            fh = await asyncio.to_thread(path_obj.open, "rb")
            try:
                while True:
                    chunk = await asyncio.to_thread(fh.read, chunk_size)
                    if not chunk:
                        break
                    yield chunk
            finally:
                await asyncio.to_thread(fh.close)

        async def _send_bg(h: MacHubServer) -> int:
            conn = h.connected_peers.get(peer_id)
            if conn is None:
                raise RuntimeError(f"{peer_name} is not connected")
            roots_res = await conn.rpc.call("fs.list", {"path": ""})
            entries = roots_res.get("entries") or []
            writable = [e for e in entries if e.get("is_dir") and not e.get("readonly")]
            if not writable:
                raise RuntimeError(f"{peer_name} has no writable shared folder")
            dest_root = str(writable[0].get("path") or "shared").strip("/") or "shared"
            sent = 0
            for fp in paths:
                total_bytes = (await asyncio.to_thread(fp.stat)).st_size
                await write_remote_file_stream(
                    conn.rpc,
                    f"{dest_root}/{fp.name}",
                    _iter_file(fp),
                    known_total=total_bytes,
                )
                sent += 1
            return sent

        return int(self.submit(_send_bg, timeout=3600.0))

    def revoke_peer(self, peer_id: str) -> None:
        async def _revoke(h: MacHubServer) -> None:
            await h.disconnect_and_revoke_peer(peer_id, notify_peer=True)

        self.submit(_revoke)

    def pair_remote_hub(
        self,
        *,
        mac_url: Optional[str],
        relay_url: Optional[str],
        mac_id: Optional[str],
        pin: str,
    ) -> dict[str, Any]:
        async def _pair(h: MacHubServer) -> dict[str, Any]:
            if self._peer_agent is not None:
                await self._peer_agent.stop()
            agent = self._build_peer_agent(h, mac_url=mac_url, relay_url=relay_url, mac_device_id=mac_id)
            saved = await agent.pair(
                mac_url=mac_url,
                relay_url=relay_url,
                mac_id=mac_id,
                pin=pin,
            )
            self._peer_agent = agent
            await agent.start()
            return saved

        return self.submit(_pair, timeout=15.0)

    def unlink_remote_hub(self) -> None:
        async def _unlink(_h: MacHubServer) -> None:
            if self._peer_agent is not None:
                await self._peer_agent.stop()
                self._peer_agent = None
            pfile = self.state_dir / "client" / "pairing.json"
            if pfile.exists():
                pfile.unlink(missing_ok=True)

        self.submit(_unlink)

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
            # Resolve dynamically from noborders.windows.app so monkeypatching
            # `noborders.windows.app.launch_windows_updater` in tests intercepts here.
            import noborders.windows.app as _app_mod

            _app_mod.launch_windows_updater(ps_script)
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
                "allow_permanent_delete": self.settings.allow_permanent_delete,
                "linked_remote": None,
                "default_access_policy": canonical_access_policy(readonly=True),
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
                "allow_permanent_delete": bool(h.config.allow_permanent_delete),
                "linked_remote": linked_remote,
                "default_access_policy": canonical_access_policy(h.pair_store.default_access_policy),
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
                "allow_permanent_delete": self.settings.allow_permanent_delete,
                "linked_remote": None,
                "default_access_policy": canonical_access_policy(readonly=True),
                "folder_permissions": list(self.folder_permissions),
                "update": upd,
                "update_error": upd_err,
                "update_checking": upd_checking,
            }

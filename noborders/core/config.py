"""Configuration models and defaults for NoBorders components."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


def default_state_dir() -> Path:
    env = os.environ.get("NOBORDERS_STATE_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".noborders"


@dataclass
class RootSpec:
    """A virtual storage root exposed to paired devices."""

    id: str
    name: str
    path: Path
    readonly: bool = False


def default_mac_roots() -> list[RootSpec]:
    """Return sensible Mac user storage roots (Home shortcuts + external Volumes)."""
    home = Path.home()
    candidates = [
        ("home", "Home", home),
        ("desktop", "Desktop", home / "Desktop"),
        ("documents", "Documents", home / "Documents"),
        ("downloads", "Downloads", home / "Downloads"),
        ("pictures", "Pictures", home / "Pictures"),
        ("movies", "Movies", home / "Movies"),
        ("music", "Music", home / "Music"),
    ]
    roots: list[RootSpec] = []
    for rid, name, path in candidates:
        if path.exists() and path.is_dir():
            roots.append(RootSpec(id=rid, name=name, path=path.resolve()))

    volumes_dir = Path("/Volumes")
    if volumes_dir.exists() and volumes_dir.is_dir():
        try:
            for entry in sorted(volumes_dir.iterdir(), key=lambda p: p.name.lower()):
                if entry.is_dir() and not entry.is_symlink():
                    safe_id = "vol_" + "".join(
                        c.lower() if c.isalnum() else "_" for c in entry.name
                    ).strip("_")
                    if safe_id and all(r.id != safe_id for r in roots):
                        roots.append(
                            RootSpec(
                                id=safe_id,
                                name=f"Drive: {entry.name}",
                                path=entry.resolve(),
                            )
                        )
        except OSError:
            pass
    return roots


@dataclass
class MacConfig:
    host: str = "0.0.0.0"
    port: int = 8765
    tls_port: int = 8766
    discovery_port: int = 8767
    webdav_port: int = 8769
    webdav_host: str = "127.0.0.1"
    relay_url: Optional[str] = None
    public_relay_url: Optional[str] = None
    device_name: str = field(default_factory=lambda: socket.gethostname().removesuffix(".local"))
    state_dir: Path = field(default_factory=default_state_dir)
    roots: list[RootSpec] = field(default_factory=default_mac_roots)
    enable_tls: bool = True
    enable_webdav: bool = True
    auto_mount_finder: bool = False
    finder_drives_dir: Path = field(default_factory=lambda: Path.home() / "NoBorders Drives")
    enable_clipboard_sync: bool = True
    enable_bonjour: bool = True
    allow_permanent_delete: bool = True


@dataclass
class RelayConfig:
    host: str = "0.0.0.0"
    port: int = 8787
    state_dir: Path = field(default_factory=lambda: default_state_dir() / "relay")
    public_base_url: Optional[str] = None


@dataclass
class PhoneAgentConfig:
    device_name: str = field(default_factory=lambda: socket.gethostname().removesuffix(".local"))
    state_dir: Path = field(default_factory=lambda: default_state_dir() / "phone")
    roots: list[RootSpec] = field(default_factory=list)
    lan_urls: list[str] = field(default_factory=list)
    relay_url: Optional[str] = None
    mac_device_id: Optional[str] = None
    enable_clipboard_sync: bool = True

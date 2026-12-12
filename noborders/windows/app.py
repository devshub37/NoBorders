"""Native Windows Desktop Hub application for NoBorders (zero console window).

Runs ``MacHubServer`` in-process inside a background asyncio event loop thread
and renders a DPI-aware Obsidian / White / Saddle Brown Tkinter interface
with crisp full-quiet-zone QR pairing, 6-digit PIN, Explorer auto-mount controls,
folder sharing, relay settings, telemetry strip, and shared clipboard.
"""

from __future__ import annotations

import asyncio
import ctypes
import importlib
import json
import sys
import tempfile
import threading
import webbrowser
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional

import qrcode
from PIL import Image, ImageDraw

from ..core.config import MacConfig, RootSpec, default_host_roots, default_state_dir
from ..core.discovery import get_local_ipv4_interfaces
from ..mac.server import WEB_STATIC_DIR, MacHubServer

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
            return cls(
                relay_url=str(raw.get("relay_url", "") or ""),
                public_relay_url=str(raw.get("public_relay_url", "") or ""),
                device_name=str(raw.get("device_name", "") or ""),
                auto_mount_finder=bool(raw.get("auto_mount_finder", True)),
                custom_roots=roots,
            )
        except Exception:
            return cls()

    def save(self, state_dir: Optional[Path] = None) -> Path:
        base = state_dir or default_state_dir()
        base.mkdir(parents=True, exist_ok=True)
        path = base / "desktop_settings.json"
        payload = asdict(self)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path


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
        self._ready_ev = threading.Event()
        self._lock = threading.Lock()
        self.last_error: Optional[str] = None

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
            with self._lock:
                self._hub = hub
                self.last_error = None
            self._ready_ev.set()
            loop.run_forever()
        except Exception as exc:
            self.last_error = str(exc)
            self._ready_ev.set()
        finally:
            try:
                if self._hub is not None:
                    loop.run_until_complete(self._hub.stop())
            except Exception:
                pass
            with self._lock:
                self._hub = None
            loop.close()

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

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            hub = self._hub
        if hub is None or not self._loop or not self._loop.is_running():
            return {
                "online": False,
                "error": self.last_error,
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
            }

        async def _collect(h: MacHubServer) -> dict[str, Any]:
            ifaces = [{"name": i.name, "ip": i.ip, "kind": i.kind} for i in get_local_ipv4_interfaces()]
            return {
                "online": True,
                "error": None,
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
            }

        try:
            return self.submit(_collect, timeout=2.0)
        except Exception as exc:
            return {
                "online": False,
                "error": str(exc),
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
    }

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
        if hover_bg:
            btn.bind("<Enter>", lambda _e: btn.configure(bg=hover_bg))
            btn.bind("<Leave>", lambda _e: btn.configure(bg=bg))
        return btn

    def copy_to_clipboard(text: str, label: str = "Copied") -> None:
        if not text:
            return
        root.clipboard_clear()
        root.clipboard_append(text)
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
        toast_lbl.configure(text=msg)
        toast_lbl.place(relx=0.5, rely=0.96, anchor="s")
        toast_lbl.lift()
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
    ).pack(side="left", padx=(0, s(10)))

    def center_dialog(dlg: tk.Toplevel, w: int, h: int) -> None:
        dlg.update_idletasks()
        dw, dh = s(w), s(h)
        dx = root.winfo_x() + max(0, (root.winfo_width() - dw) // 2)
        dy = root.winfo_y() + max(0, (root.winfo_height() - dh) // 2)
        dlg.geometry(f"{dw}x{dh}+{dx}+{dy}")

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

    def open_relay_dialog() -> None:
        dlg = tk.Toplevel(root)
        dlg.title("Cross-Network Relay")
        dlg.configure(bg=THEME["ivory"])
        dlg.transient(root)
        dlg.grab_set()
        center_dialog(dlg, 500, 260)

        tk.Label(
            dlg,
            text="Remote Relay URL (different Wi-Fi / 5G networks)",
            font=(font_family, 11, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(s(16), s(6)))

        relay_var = tk.StringVar(value=controller.settings.relay_url)
        tk.Entry(
            dlg,
            textvariable=relay_var,
            font=mono_font,
            bg=THEME["white"],
            fg=THEME["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["brown"],
        ).pack(fill="x", padx=s(18), pady=(0, s(12)), ipady=s(4))

        tk.Label(
            dlg,
            text="PC Display Name (optional)",
            font=(font_family, 10, "bold"),
            fg=THEME["ink"],
            bg=THEME["ivory"],
        ).pack(anchor="w", padx=s(18), pady=(2, s(6)))
        name_var = tk.StringVar(value=controller.settings.device_name)
        tk.Entry(
            dlg,
            textvariable=name_var,
            font=(font_family, 10),
            bg=THEME["white"],
            fg=THEME["ink"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=THEME["border_strong"],
            highlightcolor=THEME["brown"],
        ).pack(fill="x", padx=s(18), pady=(0, s(16)), ipady=s(4))

        def save_and_restart() -> None:
            controller.settings.relay_url = relay_var.get().strip()
            controller.settings.public_relay_url = controller.settings.relay_url
            controller.settings.device_name = name_var.get().strip()
            controller.settings.save(controller.state_dir)
            dlg.destroy()
            controller.restart()
            refresh_ui_now()
            show_toast("Hub restarted with updated settings")

        btns = tk.Frame(dlg, bg=THEME["ivory"])
        btns.pack(fill="x", padx=s(18), pady=(0, s(14)))
        styled_button(
            btns,
            text="Save & Restart Hub",
            command=save_and_restart,
            bg=THEME["brown"],
            fg=THEME["white"],
            hover_bg=THEME["brown_hover"],
        ).pack(side="right")
        styled_button(
            btns,
            text="Cancel",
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

    styled_button(
        actions_frame,
        text="Relay",
        command=open_relay_dialog,
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=11,
        pady=5,
    ).pack(side="left", padx=(s(6), 0))
    styled_button(
        actions_frame,
        text="Shared Folders",
        command=open_folders_dialog,
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=11,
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

    # --- Error Banner ---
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

    def _on_left_mousewheel(event) -> None:
        if left_scroll.winfo_ismapped():
            delta = -1 if event.delta > 0 else 1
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

    for m_key, m_label in [("lan", "Wi-Fi / Hotspot"), ("relay", "Relay"), ("get_app", "Mobile Web")]:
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
        lan_urls = state["snapshot"].get("lan_urls") or []
        if not lan_urls:
            return
        state["selected_lan_idx"] = (state["selected_lan_idx"] + 1) % len(lan_urls)
        update_qr_display()

    tk.Label(
        iface_row,
        text="Network Route:",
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

    def copy_pin() -> None:
        pin = str(state["snapshot"].get("pairing", {}).get("pin") or "")
        copy_to_clipboard(pin, f"Copied PIN {pin}")

    def refresh_pin() -> None:
        async def _regen(h: MacHubServer) -> None:
            h._active_challenge = h.pair_store.create_pairing_challenge(ttl_seconds=600)

        try:
            controller.submit(_regen)
            refresh_ui_now()
            show_toast("Generated new 6-digit PIN")
        except Exception as exc:
            messagebox.showerror("Pairing PIN", str(exc))

    styled_button(
        pin_btn_row,
        text="Copy PIN",
        command=copy_pin,
        bg=THEME["obsidian"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=12,
        pady=5,
    ).pack(side="left")
    styled_button(
        pin_btn_row,
        text="New PIN",
        command=refresh_pin,
        bg=THEME["white"],
        fg=THEME["ink"],
        hover_bg=THEME["ivory"],
        font_size=9,
        padx=12,
        pady=5,
    ).pack(side="left", padx=(s(8), 0))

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
        text="Initializing local server...",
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

    def send_text_value(text: str) -> None:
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
            show_toast("Sent to linked devices")
        except Exception as exc:
            messagebox.showerror("Clipboard", str(exc))

    def send_clipboard_text() -> None:
        text = clip_entry.get("1.0", "end-1c")
        if not text:
            return
        clip_entry.delete("1.0", "end")
        send_text_value(text)

    def paste_and_send() -> None:
        try:
            text = root.clipboard_get()
        except Exception:
            text = ""
        if not text:
            show_toast("Clipboard is empty")
            return
        send_text_value(text)

    def copy_latest_clipboard() -> None:
        hist = state["snapshot"].get("clipboard_history") or []
        if not hist:
            return
        copy_to_clipboard(str(hist[0].get("text", "")), "Copied latest clip")

    styled_button(
        clip_btn_row,
        text="Send to Devices",
        command=send_clipboard_text,
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        font_size=9,
        padx=12,
        pady=5,
    ).pack(side="left")
    styled_button(
        clip_btn_row,
        text="Paste & Send",
        command=paste_and_send,
        bg=THEME["obsidian"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=12,
        pady=5,
    ).pack(side="left", padx=(s(8), 0))
    styled_button(
        clip_btn_row,
        text="Copy Latest",
        command=copy_latest_clipboard,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=9,
        padx=12,
        pady=5,
    ).pack(side="left", padx=(s(8), 0))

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
            copy_to_clipboard(str(hist[sel[0]].get("text", "")), "Copied clip from history")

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

    def revoke_peer(peer_id: str, name: str) -> None:
        if not messagebox.askyesno("Disconnect Device", f"Unlink {name}?"):
            return

        async def _revoke(h: MacHubServer) -> None:
            if peer_id in h.connected_peers:
                conn = h.connected_peers.pop(peer_id)
                conn.rpc.close()
            h.pair_store.revoke_peer(peer_id)
            await h.unmount_peer_from_finder(peer_id)
            await h._broadcast_browser_event("peers.changed", {"peers": h._peers_payload()})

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

        lan_urls = snap.get("lan_urls") or []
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
            iface_var.set("No LAN IP detected")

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

    def render_peers(peers: list[dict[str, Any]]) -> None:
        for w in peers_list_frame.winfo_children():
            w.destroy()

        online = [p for p in peers if p.get("connected")]
        offline = [p for p in peers if not p.get("connected")]
        peers_count_lbl.configure(
            text=f"{len(online)} online",
            fg=THEME["green"] if online else THEME["brown"],
            bg=THEME["green_soft"] if online else THEME["brown_soft"],
        )

        if not peers:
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
            if p.get("finder_mounted") and p.get("finder_path"):
                sub_parts.append(f"Mounted {p['finder_path']}")
            elif p.get("finder_error"):
                sub_parts.append(str(p["finder_error"]))
            tk.Label(
                info,
                text=" · ".join(sub_parts),
                font=(font_family, 9),
                fg=THEME["green"] if p.get("finder_mounted") else (THEME["amber"] if p.get("finder_error") else THEME["muted"]),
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
                    text="Reveal" if p.get("finder_mounted") else "Open in Explorer",
                    command=lambda d=pid: open_peer_explorer(d),
                    bg=THEME["obsidian"],
                    fg=THEME["white"],
                    hover_bg=THEME["charcoal_hover"],
                    font_size=9,
                    padx=10,
                    pady=4,
                ).pack(side="left")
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

    def refresh_ui_now() -> None:
        nonlocal last_peer_sig, last_clip_sig
        snap = controller.snapshot()
        state["snapshot"] = snap

        if snap.get("error"):
            err_banner.configure(text=f"Hub error: {snap['error']}")
            err_banner.pack(fill="x", side="top", before=main)
        else:
            err_banner.pack_forget()

        online = bool(snap.get("online"))
        status_pill.configure(
            text="Online" if online else "Starting...",
            bg=THEME["green"] if online else THEME["brown"],
        )
        device_lbl.configure(text=f"{snap.get('mac_name', '')}  ·  http://127.0.0.1:{snap.get('port', 8765)}")

        roots_cnt = len(snap.get("roots") or [])
        wd_port = snap.get("webdav_port")
        relay_state = "Relay Connected" if snap.get("relay_connected") else ("Relay Configured" if snap.get("relay_url") else "LAN / Hotspot")
        wd_text = f"WebDAV :{wd_port}" if wd_port else "WebDAV Off"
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
        clip_sig = json.dumps(hist[:10], sort_keys=True)
        if clip_sig != last_clip_sig:
            last_clip_sig = clip_sig
            clip_hist_list.delete(0, "end")
            for item in hist[:12]:
                preview = str(item.get("text", "")).replace("\n", " ")[:90]
                src = str(item.get("source_name", "Device"))
                clip_hist_list.insert("end", f" [{src}]  {preview}")
            if hist:
                clip_source_lbl.configure(text=f"Latest from {hist[0].get('source_name', 'Device')} (click to copy)")

    def tick() -> None:
        refresh_ui_now()
        root.after(700, tick)

    def on_close() -> None:
        controller.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    refresh_ui_now()
    root.after(700, tick)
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

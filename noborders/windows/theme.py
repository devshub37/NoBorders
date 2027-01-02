"""Visual theme, DPI scaling, QR/icon rendering, and Windows startup/player helpers."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional
from urllib.parse import urlencode

import qrcode
from PIL import Image, ImageDraw

if TYPE_CHECKING:
    import tkinter as tk

THEME: dict[str, str] = {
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
    "brown_light": "#C69A72",
    "brown_soft": "#F3EAE2",
    "green": "#1F6E43",
    "green_soft": "#E7F4EC",
    "danger": "#9B2C2C",
    "danger_soft": "#FCECEC",
    "amber": "#8A5300",
    "amber_soft": "#FDF4E3",
}

_WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def enable_windows_dpi_awareness() -> None:
    """Enable Per-Monitor v2 DPI awareness on Windows, with graceful fallback."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # type: ignore[attr-defined]
            return
    except Exception:
        pass
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # type: ignore[attr-defined]
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:
        pass


def resolve_fonts() -> tuple[str, str]:
    """Return `(ui_font_family, mono_font_family)` for the current OS."""
    font_family = "Segoe UI" if sys.platform == "win32" else "Helvetica Neue"
    mono_family = "Consolas" if sys.platform == "win32" else "Menlo"
    return font_family, mono_family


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
    base = f"http://127.0.0.1:{int(port)}/static/player.html"
    params: dict[str, str] = {}
    if peer_id:
        params["peer"] = str(peer_id)
    if browse:
        params["browse"] = "1"
    return f"{base}?{urlencode(params)}" if params else base


def launch_media_player_window(url: str) -> None:
    """Open the Media Player in a chromeless Edge/Chrome app window, or default browser."""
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


def _squircle_mask(size: int, n: float = 4.6) -> Image.Image:
    """Build a smooth supersampled Apple-style continuous squircle alpha mask."""
    import math

    ss = 4 if size <= 256 else 2
    sw = size * ss
    c = (sw - 1) / 2.0
    r = sw * 0.495
    steps = 360 if size <= 128 else 540
    pts = []
    for i in range(steps):
        t = 2.0 * math.pi * i / steps
        ct, st = math.cos(t), math.sin(t)
        pts.append(
            (
                c + math.copysign(abs(ct) ** (2.0 / n), ct) * r,
                c + math.copysign(abs(st) ** (2.0 / n), st) * r,
            )
        )
    mask = Image.new("L", (sw, sw), 0)
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    return mask.resize((size, size), Image.Resampling.LANCZOS)


def _find_brand_icon_source() -> Optional[Path]:
    """Locate the bundled Concept A brand artwork for runtime window/tray icons."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "noborders" / "web" / "icons" / "icon-512.png")
    repo_root = Path(__file__).resolve().parents[1]
    candidates.extend(
        [
            repo_root / "web" / "icons" / "icon-512.png",
            repo_root / "mac" / "app" / "icon_master.png",
        ]
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def build_app_icon_image(size: int = 128) -> Image.Image:
    """Render the NoBorders Obsidian/Ivory/Bronze Concept A bridge icon."""
    src_path = _find_brand_icon_source()
    if src_path is not None:
        raw = Image.open(src_path).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        out.paste(raw, (0, 0), _squircle_mask(size))
        return out

    # Fallback vector-like render matching Concept A if asset files are absent
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    s = size / 128.0
    draw.rounded_rectangle([0, 0, size - 1, size - 1], radius=max(6, int(round(28 * s))), fill=(17, 15, 13, 255))
    draw.rounded_rectangle([22 * s, 37 * s, 68 * s, 91 * s], radius=max(3, 11 * s), fill=(246, 240, 230, 255))
    draw.rounded_rectangle(
        [65 * s, 24 * s, 105 * s, 104 * s],
        radius=max(3, 13 * s),
        fill=(125, 78, 45, 255),
        outline=(198, 154, 114, 255),
        width=max(1, int(round(2 * s))),
    )
    draw.rounded_rectangle([46 * s, 56 * s, 82 * s, 72 * s], radius=max(2, 8 * s), fill=(251, 246, 238, 255))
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


def make_scaler(scale: float) -> Callable[[int], int]:
    """Return a DPI scaling helper `s(px)`."""
    def _scale(px: int) -> int:
        return max(1, int(round(px * scale)))

    return _scale


def styled_button(
    parent: "tk.Misc",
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
    scale: float = 1.0,
) -> "tk.Button":
    """Create a flat, hover-, press-, and focus-responsive NoBorders button (`press-down` #01)."""
    import tkinter as tk

    font_family, _ = resolve_fonts()
    s = make_scaler(scale)

    def _hover_border_for(base: str) -> str:
        return THEME["border_strong"] if base in (THEME["white"], THEME["ivory"], THEME["linen"]) else THEME["brown_soft"]

    def _focus_ring_for(base: str) -> str:
        if base in (THEME["obsidian"], THEME["charcoal"], THEME["brown"], THEME["brown_hover"]):
            return THEME["brown_light"]
        return THEME["brown"]

    focus_ring = _focus_ring_for(bg)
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
        takefocus=True,
        highlightthickness=2,
        highlightbackground=bg,
        highlightcolor=focus_ring,
    )
    btn._nb_base_bg = bg  # type: ignore[attr-defined]
    btn._nb_base_fg = fg  # type: ignore[attr-defined]
    btn._nb_base_hover = hover_bg or bg  # type: ignore[attr-defined]
    btn._nb_base_text = text  # type: ignore[attr-defined]
    btn._nb_hover_border = _hover_border_for(bg)  # type: ignore[attr-defined]
    btn._nb_focus_ring = focus_ring  # type: ignore[attr-defined]
    btn._nb_confirm_active = False  # type: ignore[attr-defined]
    btn._nb_hovered = False  # type: ignore[attr-defined]
    btn._nb_focused = False  # type: ignore[attr-defined]

    def _apply_idle_chrome() -> None:
        base_bg = getattr(btn, "_nb_base_bg", bg)
        base_hover = getattr(btn, "_nb_base_hover", base_bg)
        h_border = getattr(btn, "_nb_hover_border", _hover_border_for(base_bg))
        f_ring = getattr(btn, "_nb_focus_ring", _focus_ring_for(base_bg))
        hovered = bool(getattr(btn, "_nb_hovered", False))
        focused = bool(getattr(btn, "_nb_focused", False))
        cur_bg = base_hover if hovered else base_bg
        cur_border = f_ring if focused else (h_border if hovered else base_bg)
        btn.configure(
            bg=cur_bg,
            highlightbackground=cur_border,
            highlightcolor=f_ring,
            highlightthickness=2,
            relief="flat",
        )

    def _on_enter(_e: Any) -> None:
        btn._nb_hovered = True  # type: ignore[attr-defined]
        if getattr(btn, "_nb_confirm_active", False):
            return
        _apply_idle_chrome()

    def _on_leave(_e: Any) -> None:
        btn._nb_hovered = False  # type: ignore[attr-defined]
        if getattr(btn, "_nb_confirm_active", False):
            return
        _apply_idle_chrome()

    def _on_press(_e: Any) -> None:
        if getattr(btn, "_nb_confirm_active", False):
            return
        btn.configure(relief="sunken", highlightbackground=THEME["brown"])

    def _on_release(_e: Any) -> None:
        if getattr(btn, "_nb_confirm_active", False):
            return
        _apply_idle_chrome()

    def _on_focus_in(_e: Any) -> None:
        btn._nb_focused = True  # type: ignore[attr-defined]
        if getattr(btn, "_nb_confirm_active", False):
            return
        _apply_idle_chrome()

    def _on_focus_out(_e: Any) -> None:
        btn._nb_focused = False  # type: ignore[attr-defined]
        if getattr(btn, "_nb_confirm_active", False):
            return
        _apply_idle_chrome()

    def _on_return(_e: Any) -> str:
        try:
            if str(btn.cget("state")) != "disabled":
                btn.invoke()
        except Exception:
            pass
        return "break"

    btn.bind("<Enter>", _on_enter)
    btn.bind("<Leave>", _on_leave)
    btn.bind("<ButtonPress-1>", _on_press)
    btn.bind("<ButtonRelease-1>", _on_release)
    btn.bind("<FocusIn>", _on_focus_in)
    btn.bind("<FocusOut>", _on_focus_out)
    btn.bind("<Return>", _on_return)
    return btn


def restyle_button(
    btn: "tk.Button",
    *,
    text: Optional[str] = None,
    bg: Optional[str] = None,
    fg: Optional[str] = None,
    hover_bg: Optional[str] = None,
) -> None:
    """Safely update a `styled_button`'s base/hover colors and text without drift."""
    cur_bg = bg if bg is not None else getattr(btn, "_nb_base_bg", THEME["obsidian"])
    cur_fg = fg if fg is not None else getattr(btn, "_nb_base_fg", THEME["white"])
    if hover_bg is not None:
        cur_hover = hover_bg
    elif bg is None:
        cur_hover = getattr(btn, "_nb_base_hover", cur_bg)
    else:
        cur_hover = cur_bg
    cur_text = text if text is not None else getattr(btn, "_nb_base_text", "")
    hover_border = (
        THEME["border_strong"]
        if cur_bg in (THEME["white"], THEME["ivory"], THEME["linen"])
        else THEME["brown_soft"]
    )
    focus_ring = (
        THEME["brown_light"]
        if cur_bg in (THEME["obsidian"], THEME["charcoal"], THEME["brown"], THEME["brown_hover"])
        else THEME["brown"]
    )
    btn._nb_base_bg = cur_bg  # type: ignore[attr-defined]
    btn._nb_base_fg = cur_fg  # type: ignore[attr-defined]
    btn._nb_base_hover = cur_hover  # type: ignore[attr-defined]
    btn._nb_base_text = cur_text  # type: ignore[attr-defined]
    btn._nb_hover_border = hover_border  # type: ignore[attr-defined]
    btn._nb_focus_ring = focus_ring  # type: ignore[attr-defined]
    if getattr(btn, "_nb_confirm_active", False):
        return
    hovered = bool(getattr(btn, "_nb_hovered", False))
    focused = bool(getattr(btn, "_nb_focused", False))
    btn.configure(
        text=cur_text,
        bg=cur_hover if hovered else cur_bg,
        fg=cur_fg,
        activebackground=cur_hover,
        activeforeground=cur_fg,
        highlightbackground=focus_ring if focused else (hover_border if hovered else cur_bg),
        highlightcolor=focus_ring,
        highlightthickness=2,
    )


def pulse_confirm_button(root: "tk.Misc", btn: Optional["tk.Button"], ok_text: str = "✓ Copied") -> None:
    """Transition button into green confirmation pulse with checkmark."""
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
    ok_bg = THEME["green"]
    btn.configure(
        text=ok_text,
        bg=ok_bg,
        fg=THEME["white"],
        activebackground=ok_bg,
        activeforeground=THEME["white"],
        highlightbackground=ok_bg,
        highlightthickness=2,
        relief="flat",
    )
    try:
        root.after(
            140,
            lambda: btn.winfo_exists()
            and getattr(btn, "_nb_confirm_active", False)
            and btn.configure(highlightthickness=1),
        )
    except Exception:
        pass

    def _restore() -> None:
        btn._nb_confirm_active = False  # type: ignore[attr-defined]
        btn._nb_confirm_after = None  # type: ignore[attr-defined]
        try:
            if btn.winfo_exists():
                base_bg = getattr(btn, "_nb_base_bg", THEME["obsidian"])
                base_fg = getattr(btn, "_nb_base_fg", THEME["white"])
                base_hover = getattr(btn, "_nb_base_hover", base_bg)
                base_text = getattr(btn, "_nb_base_text", "")
                hover_border = getattr(btn, "_nb_hover_border", base_bg)
                focus_ring = getattr(btn, "_nb_focus_ring", THEME["brown"])
                hovered = bool(getattr(btn, "_nb_hovered", False))
                focused = bool(getattr(btn, "_nb_focused", False))
                btn.configure(
                    text=base_text,
                    bg=base_hover if hovered else base_bg,
                    fg=base_fg,
                    activebackground=base_hover,
                    activeforeground=base_fg,
                    highlightbackground=focus_ring if focused else (hover_border if hovered else base_bg),
                    highlightcolor=focus_ring,
                    highlightthickness=2,
                    relief="flat",
                )
        except Exception:
            pass

    try:
        btn._nb_confirm_after = root.after(1350, _restore)  # type: ignore[attr-defined]
    except Exception:
        btn._nb_confirm_active = False  # type: ignore[attr-defined]
        btn._nb_confirm_after = None  # type: ignore[attr-defined]


def _parse_hex_rgb(color: str) -> tuple[int, int, int]:
    c = color.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        return (31, 110, 67)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _blend_hex(fg_hex: str, bg_hex: str, alpha: float) -> str:
    a = max(0.0, min(1.0, float(alpha)))
    fr, fg, fb = _parse_hex_rgb(fg_hex)
    br, bg, bb = _parse_hex_rgb(bg_hex)
    r = int(round(br + (fr - br) * a))
    g = int(round(bg + (fg - bg) * a))
    b = int(round(bb + (fb - bb) * a))
    return f"#{r:02X}{g:02X}{b:02X}"


class LivePulseIndicator:
    """Canvas concentric `live-pulse` (#66/seq #64) indicator with strict `<Destroy>` cleanup."""

    def __init__(
        self,
        parent: "tk.Misc",
        *,
        bg: str,
        active: bool = False,
        size: int = 16,
        dot_color: str = THEME["green"],
        idle_color: str = THEME["border_strong"],
        scale: float = 1.0,
        reduce_motion: Optional[bool] = None,
    ) -> None:
        import tkinter as tk

        s = make_scaler(scale)
        self.px = max(12, s(size))
        self.bg = bg
        self.dot_color = dot_color
        self.idle_color = idle_color
        if reduce_motion is None:
            env_flag = os.environ.get("NOBORDERS_REDUCE_MOTION", "").strip().lower()
            reduce_motion = env_flag in ("1", "true", "yes", "on")
        self.reduce_motion = bool(reduce_motion)
        self._active = False
        self._destroyed = False
        self._after_id: Optional[str] = None
        self._phase = 0
        self._steps = 16

        self.canvas = tk.Canvas(
            parent,
            width=self.px,
            height=self.px,
            bg=bg,
            highlightthickness=0,
            bd=0,
        )
        cx = self.px / 2.0
        dot_r = max(2.5, self.px * 0.22)
        self._ring_id = self.canvas.create_oval(
            cx - dot_r,
            cx - dot_r,
            cx + dot_r,
            cx + dot_r,
            outline=bg,
            width=1.4,
        )
        self._dot_id = self.canvas.create_oval(
            cx - dot_r,
            cx - dot_r,
            cx + dot_r,
            cx + dot_r,
            fill=idle_color,
            outline="",
        )
        self.canvas.bind("<Destroy>", self._on_destroy)
        self.set_active(active)

    def pack(self, **kwargs: Any) -> None:
        self.canvas.pack(**kwargs)

    def set_active(self, active: bool) -> None:
        active_flag = bool(active)
        if self._destroyed:
            return
        if active_flag == self._active and (not active_flag or self._after_id is not None or self.reduce_motion):
            return
        self._active = active_flag
        self._cancel_after()
        try:
            if not self.canvas.winfo_exists():
                return
        except Exception:
            return
        if not self._active:
            cx = self.px / 2.0
            dot_r = max(2.5, self.px * 0.22)
            self.canvas.itemconfigure(self._dot_id, fill=self.idle_color)
            self.canvas.coords(self._ring_id, cx - dot_r, cx - dot_r, cx + dot_r, cx + dot_r)
            self.canvas.itemconfigure(self._ring_id, outline=self.bg)
            return

        self.canvas.itemconfigure(self._dot_id, fill=self.dot_color)
        if self.reduce_motion:
            return
        self._phase = 0
        self._tick()

    def _cancel_after(self) -> None:
        aid = self._after_id
        self._after_id = None
        if aid is not None:
            try:
                self.canvas.after_cancel(aid)
            except Exception:
                pass

    def _tick(self) -> None:
        if self._destroyed or not self._active:
            return
        try:
            if not self.canvas.winfo_exists():
                self._cancel_after()
                return
        except Exception:
            self._cancel_after()
            return

        t = (self._phase % self._steps) / float(self._steps)
        eased = 1.0 - (1.0 - t) ** 2
        cx = self.px / 2.0
        min_r = max(2.5, self.px * 0.22)
        max_r = max(min_r + 2.0, (self.px / 2.0) - 1.5)
        r = min_r + (max_r - min_r) * eased
        ring_color = _blend_hex(self.dot_color, self.bg, 0.72 * (1.0 - eased))

        try:
            self.canvas.coords(self._ring_id, cx - r, cx - r, cx + r, cx + r)
            self.canvas.itemconfigure(self._ring_id, outline=ring_color)
            self._phase = (self._phase + 1) % self._steps
            self._after_id = self.canvas.after(95, self._tick)
        except Exception:
            self._cancel_after()

    def _on_destroy(self, event: Any = None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.canvas:
            return
        self._destroyed = True
        self._active = False
        self._cancel_after()

    def destroy(self) -> None:
        self._destroyed = True
        self._active = False
        self._cancel_after()
        try:
            if self.canvas.winfo_exists():
                self.canvas.destroy()
        except Exception:
            pass

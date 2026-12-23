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
    "brown_soft": "#F3EAE2",
    "green": "#1F6E43",
    "green_soft": "#E7F4EC",
    "danger": "#9B2C2C",
    "danger_soft": "#FCECEC",
    "amber": "#8A5300",
    "amber_soft": "#FDF4E3",
}

_WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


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
    """Create a flat, hover-responsive NoBorders button."""
    import tkinter as tk

    font_family, _ = resolve_fonts()
    s = make_scaler(scale)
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
    )
    root.after(
        140,
        lambda: btn.winfo_exists() and getattr(btn, "_nb_confirm_active", False) and btn.configure(highlightthickness=0),
    )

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

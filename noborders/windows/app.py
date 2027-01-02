"""Native Windows Desktop Hub application entrypoint for NoBorders (zero console window).

Composes the modular `theme`, `controller`, `dialogs`, and `views` packages while
preserving all public symbols required by `scripts/windows_entry.py` and tests.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable, Optional

from .. import __version__
from ..core.config import default_state_dir
from ..core.updater import (
    launch_windows_updater,
    normalize_version_str,
    should_notify_update,
    should_prompt_update,
)
from ..hub.server import WEB_STATIC_DIR
from .controller import CustomRootEntry, DesktopSettings, HubController
from .dialogs import open_folders_dialog, open_guide_dialog, open_settings_dialog, open_update_dialog
from .theme import (
    LivePulseIndicator,
    THEME,
    build_app_icon_image,
    build_media_player_url,
    build_qr_pil_image,
    build_qr_target_url,
    compute_dpi_layout,
    enable_windows_dpi_awareness,
    make_scaler,
    pulse_confirm_button,
    resolve_fonts,
    select_qr_lan_urls,
    styled_button,
    windows_startup_command,
)
from .views import ClipboardView, PairingView, PeersView, build_media_player_button, open_media_player
from .views.splash import LaunchSplashOverlay

__all__ = [
    "CustomRootEntry",
    "DesktopSettings",
    "HubController",
    "THEME",
    "build_app_icon_image",
    "build_media_player_url",
    "build_qr_pil_image",
    "build_qr_target_url",
    "compute_dpi_layout",
    "launch_gui",
    "launch_windows_updater",
    "main",
    "run_smoke_test",
    "select_qr_lan_urls",
    "windows_startup_command",
]


_MAX_WINDOWS_LOG_BYTES = 2 * 1024 * 1024


def _redirect_headless_stdio() -> None:
    """Prevent crashes when pythonw / --windowed launches with None stdout/stderr."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        log_dir = default_state_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "noborders-windows.log"
        try:
            if log_path.exists() and log_path.stat().st_size > _MAX_WINDOWS_LOG_BYTES:
                backup = log_dir / "noborders-windows.log.1"
                os.replace(log_path, backup)
                try:
                    os.chmod(backup, 0o600)
                except OSError:
                    pass
        except OSError:
            pass
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass
        fh = os.fdopen(fd, "a", encoding="utf-8", buffering=1)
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
    enable_windows_dpi_awareness()

    import tkinter as tk
    from tkinter import messagebox
    from PIL import ImageTk

    controller = HubController()
    controller.start()

    root = tk.Tk()
    root.title("NoBorders")

    dpi = float(root.winfo_fpixels("1i"))
    layout = compute_dpi_layout(root.winfo_screenwidth(), root.winfo_screenheight(), dpi)
    scale = float(layout["scale"])
    s = make_scaler(scale)

    win_w = int(layout["win_w"])
    win_h = int(layout["win_h"])
    pos_x = max(0, (root.winfo_screenwidth() - win_w) // 2)
    pos_y = max(0, (root.winfo_screenheight() - win_h) // 2)
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
    root.minsize(int(layout["min_w"]), int(layout["min_h"]))
    root.configure(bg=THEME["ivory"])

    icon_tk = ImageTk.PhotoImage(build_app_icon_image(s(128)))
    root.iconphoto(True, icon_tk)
    root._icon_ref = icon_tk  # type: ignore[attr-defined]

    badge_logo_tk = ImageTk.PhotoImage(build_app_icon_image(s(28)))
    root._badge_logo_ref = badge_logo_tk  # type: ignore[attr-defined]

    font_family, _mono_family = resolve_fonts()

    state: dict[str, Any] = {
        "qr_mode": "lan",
        "selected_lan_idx": 0,
        "last_qr_text": "",
        "qr_photo": None,
        "clip_photo": None,
        "qr_size": int(layout["qr_size"]),
        "snapshot": {},
        "toast_after": None,
        "toast_anim_after": None,
        "tick_after": None,
        "update_poll_after": None,
        "startup_update_after": None,
        "closing": False,
        "startup_update_triggered": False,
        "ui_freq": {},
    }
    update_dialog_ref: dict[str, Any] = {"dlg": None, "refresh": None}
    settings_update_refresh_ref: dict[str, Optional[Callable[[], None]]] = {"fn": None}
    tray_icon_ref: dict[str, Any] = {"icon": None}

    def bump_ui_freq(key: str, threshold: int = 3) -> bool:
        counts = state["ui_freq"]
        counts[key] = int(counts.get(key, 0)) + 1
        return counts[key] > threshold

    toast_lbl = tk.Label(
        root,
        text="",
        font=(font_family, 9, "bold"),
        fg=THEME["white"],
        bg=THEME["obsidian"],
        highlightbackground="#C69A72",
        highlightthickness=1,
        padx=s(16),
        pady=s(8),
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
        if bump_ui_freq("toast", 4):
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

    def copy_to_clipboard(text: str, label: str = "Copied", btn: Optional[tk.Button] = None) -> None:
        if not text:
            return
        root.clipboard_clear()
        root.clipboard_append(text)
        pulse_confirm_button(root, btn, "✓ Copied")
        show_toast(label)

    def quit_app() -> None:
        state["closing"] = True
        for key in ("tick_after", "update_poll_after", "startup_update_after", "toast_after", "toast_anim_after"):
            aid = state.get(key)
            state[key] = None
            if aid is not None:
                try:
                    root.after_cancel(aid)
                except Exception:
                    pass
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
            if update_dialog_ref.get("dlg") is None:
                _open_updates(parent=root, auto_check=False)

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

    def _open_updates(*, parent: Optional[tk.Misc] = None, auto_check: bool = False) -> None:
        open_update_dialog(
            root=root,
            controller=controller,
            scale=scale,
            bump_ui_freq=bump_ui_freq,
            update_dialog_ref=update_dialog_ref,
            trigger_update_check=trigger_update_check,
            refresh_update_ui=refresh_update_ui,
            quit_app=quit_app,
            parent=parent,
            auto_check=auto_check,
        )

    # --- Top Bar ---
    topbar = tk.Frame(root, bg=THEME["obsidian"], padx=s(18), pady=s(11))
    topbar.pack(fill="x", side="top")

    brand_frame = tk.Frame(topbar, bg=THEME["obsidian"])
    brand_frame.pack(side="left")
    tk.Label(brand_frame, image=badge_logo_tk, bg=THEME["obsidian"]).pack(side="left", padx=(0, s(10)))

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

    hub_pulse = LivePulseIndicator(
        title_row,
        bg=THEME["obsidian"],
        active=False,
        size=14,
        dot_color="#4ADE80",
        idle_color=THEME["muted"],
        scale=scale,
    )
    hub_pulse.pack(side="left", padx=(s(8), 0))

    status_pill = tk.Label(
        title_row,
        text="Starting...",
        font=(font_family, 8, "bold"),
        fg=THEME["white"],
        bg=THEME["brown"],
        padx=s(8),
        pady=s(2),
    )
    status_pill.pack(side="left", padx=(s(4), 0))

    version_pill = styled_button(
        title_row,
        text=f"v{__version__}",
        command=lambda: _open_updates(parent=root, auto_check=True),
        bg=THEME["charcoal"],
        fg="#D8CFC4",
        hover_bg=THEME["charcoal_hover"],
        font_size=8,
        bold=False,
        padx=8,
        pady=2,
        scale=scale,
    )
    version_pill.pack(side="left", padx=(s(6), 0))

    update_pill = styled_button(
        title_row,
        text="",
        command=lambda: _open_updates(parent=root, auto_check=False),
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        font_size=8,
        padx=8,
        pady=2,
        scale=scale,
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
        try:
            controller.set_auto_mount_finder(val)
            show_toast("Explorer auto-open enabled" if val else "Explorer auto-open paused")
        except Exception as exc:
            messagebox.showerror("NoBorders", str(exc))

    def _open_settings() -> None:
        open_settings_dialog(
            root=root,
            controller=controller,
            state=state,
            scale=scale,
            auto_mount_var=auto_mount_var,
            on_toggle_auto_mount=on_toggle_auto_mount,
            bump_ui_freq=bump_ui_freq,
            refresh_ui_now=refresh_ui_now,
            show_toast=show_toast,
            settings_update_refresh_ref=settings_update_refresh_ref,
            update_dialog_ref=update_dialog_ref,
            trigger_update_check=trigger_update_check,
            refresh_update_ui=refresh_update_ui,
            quit_app=quit_app,
        )

    def _open_folders() -> None:
        controller.record_recent_option("Shared Folders")
        open_folders_dialog(
            root=root,
            controller=controller,
            scale=scale,
            bump_ui_freq=bump_ui_freq,
            show_toast=show_toast,
        )

    def _open_web_ui() -> None:
        port = state["snapshot"].get("port") or 8765
        webbrowser.open(f"http://127.0.0.1:{port}")

    build_media_player_button(actions_frame, state=state, scale=scale).pack(side="left", padx=(s(6), 0))
    styled_button(
        actions_frame,
        text="Shared Folders",
        command=_open_folders,
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=10,
        pady=5,
        scale=scale,
    ).pack(side="left", padx=(s(6), 0))
    def _open_guide() -> None:
        open_guide_dialog(root=root, scale=scale, bump_ui_freq=bump_ui_freq)

    styled_button(
        actions_frame,
        text="? Guide",
        command=_open_guide,
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=9,
        pady=5,
        scale=scale,
    ).pack(side="left", padx=(s(6), 0))
    styled_button(
        actions_frame,
        text="Settings",
        command=_open_settings,
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=10,
        pady=5,
        scale=scale,
    ).pack(side="left", padx=(s(6), 0))
    styled_button(
        actions_frame,
        text="Open Web UI",
        command=_open_web_ui,
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        font_size=9,
        padx=12,
        pady=5,
        scale=scale,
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
        command=_open_settings,
        bg=THEME["amber"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        font_size=8,
        padx=8,
        pady=3,
        scale=scale,
    ).pack(side="right")

    # --- Main Workspace ---
    main = tk.Frame(root, bg=THEME["ivory"], padx=s(16), pady=s(16))
    main.pack(fill="both", expand=True)

    last_peer_sig = ""
    last_clip_sig = ""
    last_update_sig = ""
    refresh_inflight = {"busy": False}

    def refresh_ui_now() -> None:
        apply_snapshot(controller.snapshot())

    pairing_view = PairingView(
        main,
        root=root,
        controller=controller,
        state=state,
        layout=layout,
        copy_to_clipboard=copy_to_clipboard,
        refresh_ui_now=refresh_ui_now,
        show_toast=show_toast,
    )

    right_col = tk.Frame(main, bg=THEME["ivory"])
    right_col.pack(side="left", fill="both", expand=True, padx=(s(16), 0))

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

    peers_view = PeersView(
        right_col,
        root=root,
        controller=controller,
        state=state,
        scale=scale,
        bump_ui_freq=bump_ui_freq,
        refresh_ui_now=refresh_ui_now,
        show_toast=show_toast,
    )

    clipboard_view = ClipboardView(
        right_col,
        root=root,
        controller=controller,
        state=state,
        scale=scale,
        copy_to_clipboard=copy_to_clipboard,
        refresh_ui_now=refresh_ui_now,
        show_toast=show_toast,
    )

    def apply_snapshot(snap: dict[str, Any]) -> None:
        nonlocal last_peer_sig, last_clip_sig, last_update_sig
        state["snapshot"] = snap

        if snap.get("error"):
            err_banner.configure(text=f"Hub error: {snap['error']}")
            err_banner.pack(fill="x", side="top", before=main)
        else:
            err_banner.pack_forget()
        denied_folders = [
            fp.get("name", "Folder")
            for fp in (snap.get("folder_permissions") or [])
            if fp.get("status") == "denied"
        ]
        if denied_folders:
            perm_banner_lbl.configure(text=f"Folder access blocked: {', '.join(denied_folders[:4])}")
            if not perm_banner.winfo_ismapped():
                perm_banner.pack(fill="x", side="top", before=main)
        else:
            perm_banner.pack_forget()

        online = bool(snap.get("online"))
        if online and not state["startup_update_triggered"]:
            state["startup_update_triggered"] = True
            try:
                state["startup_update_after"] = root.after(1200, lambda: trigger_update_check(force=False))
            except Exception:
                pass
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
        hub_pulse.set_active(online)
        device_lbl.configure(text=f"{snap.get('mac_name', '')}  ·  http://127.0.0.1:{snap.get('port', 8765)}")

        roots_cnt = len(snap.get("roots") or [])
        wd_port = snap.get("webdav_port")
        relay_state = (
            "Away-from-Home Active"
            if snap.get("relay_connected")
            else ("Relay Ready" if snap.get("relay_url") else "Same Wi-Fi / Hotspot")
        )
        wd_text = f"Explorer Drive Ready (:{wd_port})" if wd_port else "Explorer Drive Off"
        telemetry_lbl.configure(text=f"{roots_cnt} Shared Folders   ·   {wd_text}   ·   {relay_state}")

        raw_pin = str((snap.get("pairing") or {}).get("pin") or "------")
        pairing_view.update_pin(raw_pin)
        pairing_view.update_qr_display()

        peers = snap.get("peers") or []
        peer_sig = json.dumps(peers, sort_keys=True)
        if peer_sig != last_peer_sig:
            last_peer_sig = peer_sig
            peers_view.render(peers)

        hist = snap.get("clipboard_history") or []
        clip_sig = json.dumps([(h.get("id"), h.get("sha256"), h.get("kind")) for h in hist[:10]], sort_keys=True)
        if clip_sig != last_clip_sig:
            last_clip_sig = clip_sig
            clipboard_view.update_clipboard(hist)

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
        if state.get("closing"):
            return
        if not refresh_inflight["busy"]:
            refresh_inflight["busy"] = True
            threading.Thread(target=_poll_snapshot_worker, name="noborders-ui-poll", daemon=True).start()
        try:
            state["tick_after"] = root.after(700, tick)
        except Exception:
            state["tick_after"] = None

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
            pystray.MenuItem("Open Web UI", lambda _i, _m: root.after(0, _open_web_ui)),
            pystray.MenuItem(
                "Open Media Player",
                lambda _i, _m: root.after(0, lambda: open_media_player(state, browse=True)),
            ),
            pystray.MenuItem(
                f"Check for Updates (v{__version__})",
                lambda _i, _m: root.after(0, lambda: (restore_window(), _open_updates(parent=root, auto_check=True))),
            ),
            pystray.MenuItem("Copy Pairing PIN", lambda _i, _m: root.after(0, pairing_view.copy_pin)),
            pystray.MenuItem("Quit NoBorders", lambda _i, _m: root.after(0, quit_app)),
        )
        icon = pystray.Icon("NoBorders", build_app_icon_image(64), f"NoBorders Hub v{__version__}", menu)
        tray_icon_ref["icon"] = icon
        threading.Thread(target=icon.run, name="noborders-tray", daemon=True).start()

    setup_tray()

    def periodic_update_poll() -> None:
        if state.get("closing"):
            return
        controller.check_updates_if_stale(
            on_done=lambda _info, _err: _schedule_update_ui_refresh(notify_user=True),
        )
        try:
            state["update_poll_after"] = root.after(int(controller.update_poll_interval_sec * 1000), periodic_update_poll)
        except Exception:
            state["update_poll_after"] = None

    def on_close() -> None:
        if controller.settings.minimize_to_tray and tray_icon_ref.get("icon") is not None:
            root.withdraw()
            return
        quit_app()

    root.protocol("WM_DELETE_WINDOW", on_close)
    LaunchSplashOverlay(root, scale=scale)
    refresh_ui_now()
    state["tick_after"] = root.after(700, tick)
    state["update_poll_after"] = root.after(int(controller.update_poll_interval_sec * 1000), periodic_update_poll)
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
        from ..hub.cli import main as cli_main

        cli_main([a for a in args if a != "--cli"])
        return
    launch_gui()


if __name__ == "__main__":
    main()

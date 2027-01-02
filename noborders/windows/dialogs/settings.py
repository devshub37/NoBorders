"""Settings and self-update modal dialogs for Windows Desktop."""

from __future__ import annotations

import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from ... import __version__
from ...core.updater import GITHUB_REPO, normalize_version_str
from ..controller import (
    HubController,
    check_webclient_status,
    dedupe_peers,
)
from ..theme import (
    THEME,
    is_windows_startup_enabled,
    make_scaler,
    pulse_confirm_button,
    resolve_fonts,
    restyle_button,
    set_windows_startup,
    styled_button,
)
from .access import open_default_access_popover, open_folders_dialog
from .pairing import open_link_pc_dialog


def _default_releases_url() -> str:
    return f"https://github.com/{GITHUB_REPO}/releases/latest"


def _open_releases_url(url: Optional[str]) -> None:
    target = str(url or "").strip()
    if not target.startswith(("https://", "http://")):
        target = _default_releases_url()
    webbrowser.open(target)


def open_update_dialog(
    *,
    root: tk.Tk,
    controller: HubController,
    scale: float,
    bump_ui_freq: Callable[[str, int], bool],
    update_dialog_ref: dict[str, Any],
    trigger_update_check: Callable[..., None],
    refresh_update_ui: Callable[[], None],
    quit_app: Callable[[], None],
    parent: Optional[tk.Misc] = None,
    auto_check: bool = False,
) -> None:
    """Open the NoBorders software update dialog."""
    from . import center_dialog

    s = make_scaler(scale)
    font_family, mono_family = resolve_fonts()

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
    center_dialog(root, upd_dlg, 500, 360, scale, bump_ui_freq)

    install_state: dict[str, Any] = {
        "busy": False,
        "status_text": "",
        "last_pct": -1,
        "last_bytes": 0,
        "btn_sig": None,
    }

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

    def dismiss_update_choice(*, skip: bool = False) -> None:
        with controller._lock:
            cur_upd = dict(controller.update_status) if controller.update_status is not None else None
        if cur_upd and cur_upd.get("update_available") and cur_upd.get("latest_version"):
            controller.dismiss_update_prompt(str(cur_upd["latest_version"]), skip=skip)
        close_update_dialog()
        refresh_update_ui()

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
                msg = (
                    f"Downloading {filename}… {pct}% "
                    f"({written / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB)"
                )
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
                note_lbl.configure(
                    text=f"Could not reach update server: {err}",
                    fg=THEME["danger"],
                    bg=THEME["danger_soft"],
                )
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
            scale=scale,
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
                scale=scale,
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
                scale=scale,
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
                    scale=scale,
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
                    scale=scale,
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
                    scale=scale,
                ).pack(side="right")

    update_dialog_ref["dlg"] = upd_dlg
    update_dialog_ref["refresh"] = render_update_dialog
    render_update_dialog()
    if auto_check and not controller.update_checking:
        trigger_update_check(force=True)


def open_settings_dialog(
    *,
    root: tk.Tk,
    controller: HubController,
    state: dict[str, Any],
    scale: float,
    auto_mount_var: tk.BooleanVar,
    on_toggle_auto_mount: Callable[[], None],
    bump_ui_freq: Callable[[str, int], bool],
    refresh_ui_now: Callable[[], None],
    show_toast: Callable[[str], None],
    settings_update_refresh_ref: dict[str, Optional[Callable[[], None]]],
    update_dialog_ref: dict[str, Any],
    trigger_update_check: Callable[..., None],
    refresh_update_ui: Callable[[], None],
    quit_app: Callable[[], None],
) -> None:
    """Open the main NoBorders Windows Settings dialog."""
    from . import center_dialog

    s = make_scaler(scale)
    font_family, mono_family = resolve_fonts()
    mono_font = (mono_family, 10)

    dlg = tk.Toplevel(root)
    dlg.title("NoBorders Settings")
    dlg.configure(bg=THEME["ivory"])
    dlg.transient(root)
    dlg.grab_set()
    center_dialog(root, dlg, 580, 640, scale, bump_ui_freq)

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

    def _on_settings_mousewheel(event: Any) -> None:
        try:
            if not sc_canvas.winfo_exists():
                return
            bbox = sc_canvas.bbox("all")
            if not bbox or (bbox[3] - bbox[1]) <= sc_canvas.winfo_height():
                return
            delta = -1 if event.delta > 0 else 1
            sc_canvas.yview_scroll(delta, "units")
        except tk.TclError:
            pass

    def _bind_mousewheel_tree(widget: tk.Misc) -> None:
        widget.bind("<MouseWheel>", _on_settings_mousewheel, add="+")
        for child in widget.winfo_children():
            _bind_mousewheel_tree(child)

    sc_canvas.bind("<MouseWheel>", _on_settings_mousewheel, add="+")

    rem_sub: Optional[tk.Label] = None

    def _update_remembered_label() -> None:
        if rem_sub is None:
            return
        try:
            if not rem_sub.winfo_exists():
                return
            peers_after = dedupe_peers(controller.snapshot().get("peers") or [])
            offline_after = sum(1 for p in peers_after if not p.get("connected"))
            rem_sub.configure(text=f"{len(peers_after)} remembered · {offline_after} offline")
        except tk.TclError:
            pass

    def _clear_offline() -> None:
        try:
            removed = controller.clear_offline_peers()
            controller.record_recent_option("Clear Offline Devices")
            refresh_ui_now()
            _update_remembered_label()
            show_toast(f"Cleared {removed} offline device(s)" if removed else "No offline devices to clear")
        except Exception as exc:
            _update_remembered_label()
            messagebox.showerror("Remembered Devices", str(exc), parent=dlg)

    def _open_folders() -> None:
        open_folders_dialog(
            root=root,
            controller=controller,
            scale=scale,
            bump_ui_freq=bump_ui_freq,
            show_toast=show_toast,
        )

    def _open_link_pc() -> None:
        open_link_pc_dialog(
            root=root,
            controller=controller,
            state=state,
            scale=scale,
            bump_ui_freq=bump_ui_freq,
            refresh_ui_now=refresh_ui_now,
            show_toast=show_toast,
        )

    def _open_default_access(anchor: Optional[tk.Widget] = None) -> None:
        open_default_access_popover(
            root=root,
            controller=controller,
            scale=scale,
            bump_ui_freq=bump_ui_freq,
            refresh_ui_now=refresh_ui_now,
            show_toast=show_toast,
            anchor=anchor,
        )

    def _open_updates(parent_win: Optional[tk.Misc] = None, auto_chk: bool = True) -> None:
        open_update_dialog(
            root=root,
            controller=controller,
            scale=scale,
            bump_ui_freq=bump_ui_freq,
            update_dialog_ref=update_dialog_ref,
            trigger_update_check=trigger_update_check,
            refresh_update_ui=refresh_update_ui,
            quit_app=quit_app,
            parent=parent_win,
            auto_check=auto_chk,
        )

    dlg_auto_mount_var = tk.BooleanVar(value=bool(auto_mount_var.get()))
    snap_init = controller.snapshot()
    perm_del_var = tk.BooleanVar(
        value=bool(snap_init.get("allow_permanent_delete", controller.settings.allow_permanent_delete))
    )
    tray_var = tk.BooleanVar(value=controller.settings.minimize_to_tray)
    startup_val = is_windows_startup_enabled() if sys.platform == "win32" else controller.settings.run_at_startup
    startup_var = tk.BooleanVar(value=startup_val)

    perm_rows_frame: Optional[tk.Frame] = None

    def refresh_perm_rows() -> None:
        if perm_rows_frame is None:
            return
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
        _bind_mousewheel_tree(perm_rows_frame)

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
                _open_folders()
            elif lbl == "Link PC / Mac":
                close_settings()
                _open_link_pc()
            elif lbl == "Default Device Access":
                _open_default_access()
            elif lbl == "Device Access Control":
                _open_default_access()
            elif lbl == "Clear Offline Devices":
                _clear_offline()
            elif lbl == "Check Folder Permissions":
                controller.check_folder_permissions()
                refresh_perm_rows()
                refresh_ui_now()
            elif lbl == "Check for Updates":
                _open_updates(dlg, True)
            elif lbl == "Auto-Open Explorer":
                dlg_auto_mount_var.set(not bool(dlg_auto_mount_var.get()))
            elif lbl == "Allow Permanent Delete":
                perm_del_var.set(not bool(perm_del_var.get()))
            elif lbl == "Copy Debug Info":
                _copy_debug_info()
            elif lbl == "PC Display Name":
                try:
                    sc_canvas.yview_moveto(0.0)
                    name_entry.focus_set()
                    name_entry.icursor("end")
                except tk.TclError:
                    pass
            elif lbl == "Relay URL":
                try:
                    sc_canvas.yview_moveto(0.0)
                    relay_entry.focus_set()
                    relay_entry.icursor("end")
                except tk.TclError:
                    pass
            else:
                show_toast(lbl)

        for idx, r_label in enumerate(recent_items[:6]):
            styled_button(
                chips_row,
                text=r_label,
                command=lambda lbl=r_label: _run_recent(lbl),
                bg=THEME["brown_soft"],
                fg=THEME["brown"],
                hover_bg=THEME["linen_hover"],
                font_size=8,
                padx=8,
                pady=4,
                scale=scale,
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
    name_entry = tk.Entry(
        body,
        textvariable=name_var,
        font=(font_family, 10),
        bg=THEME["white"],
        fg=THEME["ink"],
        relief="flat",
        highlightthickness=1,
        highlightbackground=THEME["border_strong"],
        highlightcolor=THEME["brown"],
    )
    name_entry.pack(fill="x", padx=s(18), pady=(0, s(10)), ipady=s(4))

    tk.Label(
        body,
        text="Remote Relay URL (optional, for cross-network access)",
        font=(font_family, 9, "bold"),
        fg=THEME["muted"],
        bg=THEME["ivory"],
    ).pack(anchor="w", padx=s(18), pady=(2, s(2)))
    relay_var = tk.StringVar(value=controller.settings.relay_url)
    relay_entry = tk.Entry(
        body,
        textvariable=relay_var,
        font=mono_font,
        bg=THEME["white"],
        fg=THEME["ink"],
        relief="flat",
        highlightthickness=1,
        highlightbackground=THEME["border_strong"],
        highlightcolor=THEME["brown"],
    )
    relay_entry.pack(fill="x", padx=s(18), pady=(0, s(10)), ipady=s(4))

    for label_txt, var_obj in (
        ("Auto-open Windows File Explorer when a device links", dlg_auto_mount_var),
        ("Allow permanent delete (skip Recycle Bin)", perm_del_var),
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
        command=lambda: _open_default_access(def_access_btn),
        bg=THEME["obsidian"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=10,
        pady=5,
        scale=scale,
    )
    def_access_btn.pack(side="left")
    styled_button(
        quick_btns,
        text="Shared Folders",
        command=lambda: (controller.record_recent_option("Shared Folders"), close_settings(), _open_folders()),
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=9,
        bold=False,
        padx=10,
        pady=5,
        scale=scale,
    ).pack(side="left", padx=(s(6), 0))
    styled_button(
        quick_btns,
        text="Link PC / Mac",
        command=lambda: (controller.record_recent_option("Link PC / Mac"), close_settings(), _open_link_pc()),
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=9,
        bold=False,
        padx=10,
        pady=5,
        scale=scale,
    ).pack(side="left", padx=(s(6), 0))
    tk.Label(
        quick_card,
        text=f"Windows WebClient service: {check_webclient_status()}",
        font=(font_family, 8),
        fg=THEME["muted"],
        bg=THEME["white"],
    ).pack(anchor="w", pady=(s(6), 0))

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

    styled_button(
        perm_hdr,
        text="Re-check All",
        command=lambda: (
            controller.record_recent_option("Check Folder Permissions"),
            controller.check_folder_permissions(),
            refresh_perm_rows(),
            refresh_ui_now(),
        ),
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=8,
        bold=False,
        padx=8,
        pady=3,
        scale=scale,
    ).pack(side="right")
    refresh_perm_rows()

    # --- Remembered Devices & Diagnostics ---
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
    peers_now = dedupe_peers(snap_now.get("peers") or [])
    offline_cnt = sum(1 for p in peers_now if not p.get("connected"))
    rem_info = tk.Frame(rem_card, bg=THEME["white"])
    rem_info.pack(side="left", fill="x", expand=True)
    tk.Label(
        rem_info,
        text="Remembered Devices & Diagnostics",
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

    rem_btn_row = tk.Frame(rem_card, bg=THEME["white"])
    rem_btn_row.pack(side="right")

    debug_btn_ref: dict[str, Optional[tk.Button]] = {"btn": None}

    def _copy_debug_info() -> None:
        try:
            bundle_txt = controller.build_diagnostics_bundle()
            root.clipboard_clear()
            root.clipboard_append(bundle_txt)
            controller.record_recent_option("Copy Debug Info")
            pulse_confirm_button(root, debug_btn_ref.get("btn"), "✓ Copied")
            show_toast("Copied redacted debug info")
        except Exception as exc:
            messagebox.showerror("Copy Debug Info", str(exc), parent=dlg)

    debug_btn = styled_button(
        rem_btn_row,
        text="Copy Debug Info",
        command=_copy_debug_info,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=8,
        bold=False,
        padx=9,
        pady=4,
        scale=scale,
    )
    debug_btn_ref["btn"] = debug_btn
    debug_btn.pack(side="left", padx=(0, s(6)))

    styled_button(
        rem_btn_row,
        text="Clear Offline",
        command=_clear_offline,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        font_size=8,
        bold=False,
        padx=9,
        pady=4,
        scale=scale,
    ).pack(side="left")

    def save_and_restart() -> None:
        new_relay = relay_var.get().strip()
        if new_relay:
            parsed_relay = urlsplit(new_relay)
            if parsed_relay.scheme.lower() not in ("http", "https") or not parsed_relay.hostname:
                messagebox.showwarning(
                    "NoBorders Settings",
                    "Remote Relay URL must start with http:// or https:// and include a hostname.",
                    parent=dlg,
                )
                try:
                    relay_entry.focus_set()
                except tk.TclError:
                    pass
                return

        new_name = name_var.get().strip()
        prev_auto_mount = bool(controller.settings.auto_mount_finder)
        prev_perm_del = bool(controller.settings.allow_permanent_delete)
        restart_needed = (
            new_relay != controller.settings.relay_url.strip()
            or new_name != controller.settings.device_name.strip()
        )
        if new_relay != controller.settings.relay_url.strip():
            controller.settings.record_recent("Relay URL")
        if new_name != controller.settings.device_name.strip():
            controller.settings.record_recent("PC Display Name")
        new_auto_mount = bool(dlg_auto_mount_var.get())
        if new_auto_mount != prev_auto_mount:
            controller.settings.record_recent("Auto-Open Explorer")
        new_perm_del = bool(perm_del_var.get())
        if new_perm_del != prev_perm_del:
            controller.settings.record_recent("Allow Permanent Delete")
        controller.settings.relay_url = new_relay
        controller.settings.public_relay_url = new_relay
        controller.settings.device_name = new_name
        auto_mount_var.set(new_auto_mount)
        controller.settings.auto_mount_finder = new_auto_mount
        controller.settings.allow_permanent_delete = new_perm_del
        controller.settings.minimize_to_tray = bool(tray_var.get())
        controller.settings.run_at_startup = bool(startup_var.get())
        controller.settings.save(controller.state_dir)
        if sys.platform == "win32":
            set_windows_startup(controller.settings.run_at_startup)
        close_settings()
        if restart_needed:
            show_toast("Restarting Hub with updated settings…")

            def _restart_worker() -> None:
                err_msg: Optional[str] = None
                try:
                    controller.restart()
                    controller.set_allow_permanent_delete(new_perm_del)
                except Exception as exc:
                    err_msg = str(exc)

                def _finish_restart() -> None:
                    try:
                        refresh_ui_now()
                        if err_msg:
                            messagebox.showerror("NoBorders", err_msg)
                        else:
                            show_toast("Hub restarted with updated settings")
                    except tk.TclError:
                        pass

                try:
                    root.after(0, _finish_restart)
                except (tk.TclError, RuntimeError):
                    pass

            threading.Thread(target=_restart_worker, name="noborders-hub-restart", daemon=True).start()
        else:
            try:
                controller.set_allow_permanent_delete(new_perm_del)
            except Exception as exc:
                messagebox.showerror("NoBorders", str(exc))
            if new_auto_mount != prev_auto_mount:
                on_toggle_auto_mount()
            elif new_perm_del != prev_perm_del:
                show_toast("Settings saved")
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
        command=lambda: (controller.record_recent_option("Check for Updates"), _open_updates(dlg, True)),
        bg=THEME["obsidian"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=10,
        pady=5,
        scale=scale,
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
        scale=scale,
    )

    def refresh_settings_update_row() -> None:
        try:
            if not dlg.winfo_exists():
                settings_update_refresh_ref["fn"] = None
                return
            with controller._lock:
                upd = dict(controller.update_status) if controller.update_status is not None else None
                checking = controller.update_checking
                skipped = controller.settings.skipped_update_version
            if checking:
                settings_upd_lbl.configure(text=f"Installed v{__version__} · Checking for updates…", fg=THEME["muted"])
                restyle_button(
                    settings_upd_btn,
                    text="Checking…",
                    bg=THEME["obsidian"],
                    fg=THEME["white"],
                    hover_bg=THEME["charcoal_hover"],
                )
                if settings_recheck_btn.winfo_ismapped():
                    settings_recheck_btn.pack_forget()
            elif upd and upd.get("update_available"):
                latest = str(upd.get("latest_version") or "").strip().lstrip("vV")
                lbl_txt = f"Update v{latest}" if latest else "Update Available"
                skip_note = " (skipped)" if latest and skipped.lower() == latest.lower() else ""
                settings_upd_lbl.configure(
                    text=f"New version {upd.get('tag', lbl_txt)} available{skip_note}",
                    fg=THEME["brown"],
                )
                restyle_button(
                    settings_upd_btn,
                    text=lbl_txt,
                    bg=THEME["brown"],
                    fg=THEME["white"],
                    hover_bg=THEME["brown_hover"],
                )
                if not settings_recheck_btn.winfo_ismapped():
                    settings_recheck_btn.pack(side="left", padx=(s(6), 0))
            elif upd is not None:
                settings_upd_lbl.configure(text=f"Up to date ({upd.get('tag', 'v' + __version__)})", fg=THEME["green"])
                restyle_button(
                    settings_upd_btn,
                    text="Check for Updates",
                    bg=THEME["obsidian"],
                    fg=THEME["white"],
                    hover_bg=THEME["charcoal_hover"],
                )
                if settings_recheck_btn.winfo_ismapped():
                    settings_recheck_btn.pack_forget()
            else:
                settings_upd_lbl.configure(text=f"Installed v{__version__} · Check GitHub Releases", fg=THEME["muted"])
                restyle_button(
                    settings_upd_btn,
                    text="Check for Updates",
                    bg=THEME["obsidian"],
                    fg=THEME["white"],
                    hover_bg=THEME["charcoal_hover"],
                )
                if settings_recheck_btn.winfo_ismapped():
                    settings_recheck_btn.pack_forget()
        except tk.TclError:
            settings_update_refresh_ref["fn"] = None

    settings_update_refresh_ref["fn"] = refresh_settings_update_row
    refresh_settings_update_row()
    _bind_mousewheel_tree(body)

    btns = tk.Frame(dlg, bg=THEME["ivory"])
    btns.pack(fill="x", padx=s(18), pady=(s(10), s(14)))
    styled_button(
        btns,
        text="Save Settings",
        command=save_and_restart,
        bg=THEME["brown"],
        fg=THEME["white"],
        hover_bg=THEME["brown_hover"],
        scale=scale,
    ).pack(side="right")
    styled_button(
        btns,
        text="Cancel",
        command=close_settings,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        bold=False,
        scale=scale,
    ).pack(side="right", padx=(0, s(8)))
    dlg.bind("<Escape>", lambda _e: close_settings())

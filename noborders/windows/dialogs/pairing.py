"""Link-to-another-Hub pairing dialog for Windows Desktop."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox
from typing import Any, Callable

from ...core.discovery import discover_lan_macs
from ..controller import HubController
from ..theme import THEME, make_scaler, resolve_fonts, styled_button


def open_link_pc_dialog(
    *,
    root: tk.Tk,
    controller: HubController,
    state: dict[str, Any],
    scale: float,
    bump_ui_freq: Callable[[str, int], bool],
    refresh_ui_now: Callable[[], None],
    show_toast: Callable[[str], None],
) -> None:
    """Open dialog to pair this PC with another NoBorders Hub over LAN or Relay."""
    from . import center_dialog

    s = make_scaler(scale)
    font_family, mono_family = resolve_fonts()
    mono_font = (mono_family, 10)

    dlg = tk.Toplevel(root)
    dlg.title("Link Another PC or Mac")
    dlg.configure(bg=THEME["ivory"])
    dlg.transient(root)
    dlg.grab_set()
    center_dialog(root, dlg, 520, 410, scale, bump_ui_freq)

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
        st_txt = (
            f"Connected via {str(linked.get('transport') or 'LAN').upper()}"
            if linked.get("connected")
            else "Reconnecting..."
        )
        if linked.get("readonly", True):
            st_txt += " · View Only"
        tk.Label(
            card,
            text=f"Linked to {linked.get('mac_name', 'Hub')}  ({st_txt})",
            font=(font_family, 10, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(side="left")

        def do_unlink_remote() -> None:
            controller.unlink_remote_hub()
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
            scale=scale,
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
        scale=scale,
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
            messagebox.showwarning(
                "Link PC / Mac",
                "Click Scan Nearby, enter Host URL, or enter Relay URL + Host ID.",
            )
            return

        try:
            saved = controller.pair_remote_hub(
                mac_url=mac_u,
                relay_url=rel_u,
                mac_id=mid,
                pin=pin_clean,
            )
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
        scale=scale,
    ).pack(side="right")
    styled_button(
        btns,
        text="Close",
        command=dlg.destroy,
        bg=THEME["linen"],
        fg=THEME["ink"],
        hover_bg=THEME["linen_hover"],
        bold=False,
        scale=scale,
    ).pack(side="right", padx=(0, s(8)))
    dlg.bind("<Escape>", lambda _e: dlg.destroy())

"""Brief Quick Guide modal dialog for the NoBorders Windows Desktop app."""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from ..theme import THEME, make_scaler, resolve_fonts, styled_button
from . import center_dialog


def open_guide_dialog(
    *,
    root: tk.Tk,
    scale: float,
    bump_ui_freq: Callable[[str, int], bool],
) -> None:
    """Show a compact guide explaining how to connect, connection modes, and features."""
    s = make_scaler(scale)
    font_family, _ = resolve_fonts()

    dlg = tk.Toplevel(root)
    dlg.title("Quick Guide")
    dlg.configure(bg=THEME["ivory"])
    dlg.transient(root)
    dlg.grab_set()
    dlg.resizable(False, False)

    header = tk.Frame(dlg, bg=THEME["obsidian"], padx=s(18), pady=s(12))
    header.pack(fill="x")
    tk.Label(
        header,
        text="Quick Guide",
        font=(font_family, 13, "bold"),
        fg=THEME["white"],
        bg=THEME["obsidian"],
    ).pack(anchor="w")
    tk.Label(
        header,
        text="How to connect & what NoBorders can do",
        font=(font_family, 9),
        fg=THEME["brown_light"],
        bg=THEME["obsidian"],
    ).pack(anchor="w")

    body = tk.Frame(dlg, bg=THEME["ivory"], padx=s(16), pady=s(12))
    body.pack(fill="both", expand=True)

    def add_section(title: str, rows: list[tuple[str, str]]) -> None:
        card = tk.Frame(
            body,
            bg=THEME["white"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(12),
            pady=s(9),
        )
        card.pack(fill="x", pady=(0, s(8)))
        tk.Label(
            card,
            text=title,
            font=(font_family, 10, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(anchor="w", pady=(0, s(4)))
        for head, desc in rows:
            line = tk.Frame(card, bg=THEME["white"])
            line.pack(fill="x", pady=s(1))
            tk.Label(
                line,
                text=head,
                font=(font_family, 9, "bold"),
                fg=THEME["ink"],
                bg=THEME["white"],
                anchor="w",
            ).pack(anchor="w")
            if desc:
                tk.Label(
                    line,
                    text=desc,
                    font=(font_family, 8),
                    fg=THEME["muted"],
                    bg=THEME["white"],
                    anchor="w",
                    wraplength=s(400),
                    justify="left",
                ).pack(anchor="w")

    add_section(
        "How to Connect",
        [
            ("1. Keep NoBorders open on this PC", ""),
            ("2. Scan the QR code from your phone, or enter the 6-digit PIN", ""),
            ("3. Allow folder prompts once — it appears in Linked Devices", ""),
        ],
    )
    add_section(
        "Ways to Connect",
        [
            ("Same Wi-Fi / Hotspot", "Fastest direct local link, no internet needed."),
            ("Private Relay", "Encrypted tunnel across different networks."),
            ("Web Browser / Safari", "Open the host link — no app install needed."),
            ("Termux CLI", "Headless Android agent from Connect / QR."),
        ],
    )
    add_section(
        "Features",
        [
            ("Files & Streaming", "Browse, upload, download, ZIP & edit text."),
            ("View Only Default", "New devices are read-only; adjust via Access ▾."),
            ("Native Mount", "Opens in File Explorer, Finder, or Files app."),
            ("Clipboard Sync", "Instant text & image sharing across devices."),
            ("Media Player", "Built-in video & audio streaming player."),
            ("Devices & Updates", "One entry per device & optional update checks."),
        ],
    )

    footer = tk.Frame(body, bg=THEME["ivory"])
    footer.pack(fill="x", pady=(s(2), 0))
    styled_button(
        footer,
        text="Close",
        command=dlg.destroy,
        bg=THEME["obsidian"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=9,
        padx=14,
        pady=5,
        scale=scale,
    ).pack(side="right")

    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    center_dialog(root, dlg, 460, 560, scale, bump_ui_freq)

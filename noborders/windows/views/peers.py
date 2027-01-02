"""Connected devices list view for the Windows Desktop workspace."""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Callable, Optional

from ..controller import (
    HubController,
    dedupe_peers,
    extract_peer_access_policy,
    policy_summary,
)
from ..dialogs.access import open_peer_access_popover
from ..theme import LivePulseIndicator, THEME, make_scaler, resolve_fonts, styled_button
from .player import open_media_player


class PeersView:
    """Renders the Connected Devices card and handles per-peer actions."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        root: tk.Tk,
        controller: HubController,
        state: dict[str, Any],
        scale: float,
        bump_ui_freq: Callable[[str, int], bool],
        refresh_ui_now: Callable[[], None],
        show_toast: Callable[[str], None],
    ) -> None:
        self.root = root
        self.controller = controller
        self.state = state
        self.scale = scale
        self.s = make_scaler(scale)
        self.bump_ui_freq = bump_ui_freq
        self.refresh_ui_now = refresh_ui_now
        self.show_toast = show_toast
        self.font_family, _ = resolve_fonts()

        s = self.s
        self.card = tk.Frame(
            parent,
            bg=THEME["white"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(16),
            pady=s(14),
        )
        self.card.pack(fill="both", expand=True)

        hdr = tk.Frame(self.card, bg=THEME["white"])
        hdr.pack(fill="x", pady=(0, s(8)))
        tk.Label(
            hdr,
            text="Connected Devices",
            font=(self.font_family, 12, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(side="left")
        self.count_lbl = tk.Label(
            hdr,
            text="0 online",
            font=(self.font_family, 9, "bold"),
            fg=THEME["brown"],
            bg=THEME["brown_soft"],
            padx=s(9),
            pady=s(3),
        )
        self.count_lbl.pack(side="right")

        self.list_frame = tk.Frame(self.card, bg=THEME["white"])
        self.list_frame.pack(fill="both", expand=True)

    def open_peer_explorer(self, peer_id: str) -> None:
        try:
            res = self.controller.mount_peer_explorer(peer_id)
            if res.get("error"):
                messagebox.showwarning("Explorer Mount", str(res.get("error")))
            elif res.get("mounted_path"):
                self.show_toast(f"Opened in Explorer ({res['mounted_path']})")
            self.refresh_ui_now()
        except Exception as exc:
            messagebox.showerror("Explorer Mount", str(exc))

    def send_files_to_peer(self, peer_id: str, name: str) -> None:
        chosen = filedialog.askopenfilenames(title=f"Send Files to {name}")
        if not chosen:
            return
        paths = [Path(p) for p in chosen if Path(p).is_file()]
        if not paths:
            return

        def _worker() -> None:
            try:
                cnt = self.controller.send_files_to_peer(peer_id, name, paths)
                self.root.after(0, lambda: self.show_toast(f"Sent {cnt} file(s) to {name}"))
            except Exception as exc:
                msg = str(exc)
                self.root.after(0, lambda: messagebox.showerror("Send Files", msg))

        self.show_toast(f"Sending {len(paths)} file(s) to {name}...")
        threading.Thread(target=_worker, daemon=True).start()

    def revoke_peer(self, peer_id: str, name: str) -> None:
        if not messagebox.askyesno("Disconnect Device", f"Unlink {name}?"):
            return
        try:
            self.controller.revoke_peer(peer_id)
            self.refresh_ui_now()
            self.show_toast(f"Unlinked {name}")
        except Exception as exc:
            messagebox.showerror("Disconnect", str(exc))

    def _open_access(
        self,
        peer_id: str,
        name: str,
        policy: dict[str, Any],
        readonly: bool,
        anchor: Optional[tk.Widget],
    ) -> None:
        open_peer_access_popover(
            root=self.root,
            controller=self.controller,
            scale=self.scale,
            bump_ui_freq=self.bump_ui_freq,
            refresh_ui_now=self.refresh_ui_now,
            show_toast=self.show_toast,
            peer_id=peer_id,
            name=name,
            policy=policy,
            readonly=readonly,
            anchor=anchor,
        )

    def render(self, peers: list[dict[str, Any]]) -> None:
        s = self.s
        try:
            if not self.list_frame.winfo_exists():
                return
            for w in self.list_frame.winfo_children():
                try:
                    w.destroy()
                except tk.TclError:
                    pass

            deduped = dedupe_peers(peers)
            online = [p for p in deduped if p.get("connected")]
            offline = [p for p in deduped if not p.get("connected")]
            self.count_lbl.configure(
                text=f"{len(online)} online",
                fg=THEME["green"] if online else THEME["brown"],
                bg=THEME["green_soft"] if online else THEME["brown_soft"],
            )
        except tk.TclError:
            return

        if not deduped:
            empty_box = tk.Frame(
                self.list_frame,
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
                font=(self.font_family, 10, "bold"),
                fg=THEME["ink"],
                bg=THEME["ivory"],
            ).pack(anchor="w")
            tk.Label(
                empty_box,
                text="Scan the QR code on the left or enter the 6-digit PIN in the NoBorders mobile app. Connected phones mount straight into Windows File Explorer.",
                font=(self.font_family, 9),
                fg=THEME["muted"],
                bg=THEME["ivory"],
                justify="left",
                wraplength=s(520),
            ).pack(anchor="w", pady=(s(4), 0))
            return

        for p in online + offline[:4]:
            connected = bool(p.get("connected"))
            row_bg = THEME["ivory"] if connected else THEME["white"]
            row = tk.Frame(
                self.list_frame,
                bg=row_bg,
                highlightbackground=THEME["border"],
                highlightthickness=1,
                padx=s(12),
                pady=s(10),
            )
            row.pack(fill="x", pady=(0, s(8)))

            hover_border = THEME["brown"] if connected else THEME["border_strong"]

            def _bind_row_hover(card: tk.Frame, border_hi: str) -> None:
                def _on_enter(_e: Any) -> None:
                    try:
                        if card.winfo_exists():
                            card.configure(highlightbackground=border_hi)
                    except tk.TclError:
                        pass

                def _on_leave(e: Any) -> None:
                    try:
                        if not card.winfo_exists():
                            return
                        x0 = card.winfo_rootx()
                        y0 = card.winfo_rooty()
                        x1 = x0 + card.winfo_width()
                        y1 = y0 + card.winfo_height()
                        if x0 <= e.x_root < x1 and y0 <= e.y_root < y1:
                            return
                        card.configure(highlightbackground=THEME["border"])
                    except tk.TclError:
                        pass

                card.bind("<Enter>", _on_enter)
                card.bind("<Leave>", _on_leave)

            _bind_row_hover(row, hover_border)

            pulse = LivePulseIndicator(
                row,
                bg=row_bg,
                active=connected,
                size=16,
                dot_color=THEME["green"],
                idle_color=THEME["border_strong"],
                scale=self.scale,
            )
            pulse.pack(side="left", padx=(0, s(8)))

            info = tk.Frame(row, bg=row_bg)
            info.pack(side="left", fill="x", expand=True)
            title = f"{p.get('name', 'Phone')}  ·  {str(p.get('platform', 'phone')).upper()}"
            tk.Label(
                info,
                text=title,
                font=(self.font_family, 10, "bold"),
                fg=THEME["ink"],
                bg=row["bg"],
            ).pack(anchor="w")

            sub_parts = ["Online" if connected else "Offline"]
            if connected and p.get("transport"):
                sub_parts.append(str(p.get("transport")).upper())
            pol_obj = extract_peer_access_policy(p)
            ro_flag = bool(pol_obj.get("readonly", True))
            sub_parts.append(policy_summary(pol_obj, ro_flag))
            if p.get("finder_mounted") and p.get("mounted_path"):
                sub_parts.append(f"Mounted {p['mounted_path']}")
            elif p.get("mount_error"):
                sub_parts.append(str(p["mount_error"]))
            tk.Label(
                info,
                text=" · ".join(sub_parts),
                font=(self.font_family, 9),
                fg=THEME["green"] if p.get("finder_mounted") else (THEME["amber"] if p.get("mount_error") else THEME["muted"]),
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
                    text="Reveal" if p.get("finder_mounted") else "Explorer",
                    command=lambda d=pid: self.open_peer_explorer(d),
                    bg=THEME["obsidian"],
                    fg=THEME["white"],
                    hover_bg=THEME["charcoal_hover"],
                    font_size=9,
                    padx=9,
                    pady=4,
                    scale=self.scale,
                ).pack(side="left")
                styled_button(
                    btn_box,
                    text="Play Media",
                    command=lambda d=pid: open_media_player(self.state, peer_id=d, browse=True),
                    bg=THEME["charcoal"],
                    fg=THEME["white"],
                    hover_bg=THEME["charcoal_hover"],
                    font_size=9,
                    padx=8,
                    pady=4,
                    scale=self.scale,
                ).pack(side="left", padx=(s(6), 0))
                styled_button(
                    btn_box,
                    text="Send Files…",
                    command=lambda d=pid, n=pname: self.send_files_to_peer(d, n),
                    bg=THEME["brown"],
                    fg=THEME["white"],
                    hover_bg=THEME["brown_hover"],
                    font_size=9,
                    padx=9,
                    pady=4,
                    scale=self.scale,
                ).pack(side="left", padx=(s(6), 0))
            access_btn_ref: dict[str, Any] = {}
            is_restricted = (
                ro_flag
                or pol_obj.get("allowed_roots") is not None
                or pol_obj.get("allowed_paths") is not None
                or bool(pol_obj.get("denied_paths"))
            )
            access_btn = styled_button(
                btn_box,
                text="Access ▾",
                command=lambda d=pid, n=pname, po=pol_obj, r=ro_flag, ref=access_btn_ref: self._open_access(
                    d, n, po, r, ref.get("btn")
                ),
                bg=THEME["amber_soft"] if is_restricted else THEME["linen"],
                fg=THEME["amber"] if is_restricted else THEME["ink"],
                hover_bg=THEME["linen_hover"],
                font_size=9,
                bold=False,
                padx=8,
                pady=4,
                scale=self.scale,
            )
            access_btn_ref["btn"] = access_btn
            access_btn.pack(side="left", padx=(s(6), 0))
            styled_button(
                btn_box,
                text="Unlink",
                command=lambda d=pid, n=pname: self.revoke_peer(d, n),
                bg=THEME["danger_soft"],
                fg=THEME["danger"],
                hover_bg=THEME["linen_hover"],
                font_size=9,
                bold=False,
                padx=9,
                pady=4,
                scale=self.scale,
            ).pack(side="left", padx=(s(6), 0))

        extra_offline = len(offline) - 4
        if extra_offline > 0:
            tk.Label(
                self.list_frame,
                text=f"+{extra_offline} more offline (manage in Settings)",
                font=(self.font_family, 8),
                fg=THEME["muted"],
                bg=THEME["white"],
                anchor="w",
                padx=s(4),
                pady=s(2),
            ).pack(fill="x")

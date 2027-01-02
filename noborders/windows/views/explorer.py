"""Pairing QR/PIN column and Shared Clipboard workspace panels for Windows Desktop."""

from __future__ import annotations

import base64
import io
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Callable, Optional

from PIL import Image, ImageTk

from ..controller import HubController
from ..theme import (
    THEME,
    build_qr_pil_image,
    build_qr_target_url,
    make_scaler,
    pulse_confirm_button,
    resolve_fonts,
    select_qr_lan_urls,
    styled_button,
)


class PairingView:
    """Scroll-safe left pairing panel (QR modes, URL, Wi-Fi address, 6-digit PIN)."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        root: tk.Tk,
        controller: HubController,
        state: dict[str, Any],
        layout: dict[str, int | float],
        copy_to_clipboard: Callable[[str, str, Optional[tk.Button]], None],
        refresh_ui_now: Callable[[], None],
        show_toast: Callable[[str], None],
    ) -> None:
        self.root = root
        self.controller = controller
        self.state = state
        self.scale = float(layout["scale"])
        self.s = make_scaler(self.scale)
        self.copy_to_clipboard = copy_to_clipboard
        self.refresh_ui_now = refresh_ui_now
        self.show_toast = show_toast
        self.font_family, self.mono_family = resolve_fonts()

        s = self.s
        left_outer = tk.Frame(
            parent,
            bg=THEME["white"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            width=int(layout["left_w"]),
        )
        left_outer.pack(side="left", fill="y")
        left_outer.pack_propagate(False)

        self.left_canvas = tk.Canvas(left_outer, bg=THEME["white"], highlightthickness=0, bd=0)
        self.left_scroll = tk.Scrollbar(left_outer, orient="vertical", command=self.left_canvas.yview)
        self.left_canvas.configure(yscrollcommand=self.left_scroll.set)
        self.left_canvas.pack(side="left", fill="both", expand=True)

        self.left_card = tk.Frame(self.left_canvas, bg=THEME["white"], padx=s(16), pady=s(16))
        self.left_window_id = self.left_canvas.create_window((0, 0), window=self.left_card, anchor="nw")
        self._rubber_state: dict[str, Any] = {"after": None, "base_pad": s(16)}

        self.left_card.bind("<Configure>", self._sync_left_scroll)
        self.left_canvas.bind("<Configure>", self._sync_left_scroll)
        self.left_canvas.bind("<MouseWheel>", self._on_left_mousewheel)
        self.left_card.bind("<MouseWheel>", self._on_left_mousewheel)

        tk.Label(
            self.left_card,
            text="Pair a Phone",
            font=(self.font_family, 13, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(anchor="w")
        tk.Label(
            self.left_card,
            text="Scan with NoBorders on Android or iPhone",
            font=(self.font_family, 9),
            fg=THEME["muted"],
            bg=THEME["white"],
        ).pack(anchor="w", pady=(s(2), s(10)))

        mode_row = tk.Frame(self.left_card, bg=THEME["linen"], padx=s(4), pady=s(4))
        mode_row.pack(fill="x", pady=(0, s(12)))
        self.mode_buttons: dict[str, tk.Button] = {}

        for m_key, m_label in [("lan", "Wi-Fi / Hotspot"), ("relay", "Other Wi-Fi"), ("get_app", "Mobile Web")]:
            b = tk.Button(
                mode_row,
                text=m_label,
                command=lambda k=m_key: self._set_qr_mode(k),
                font=(self.font_family, 9, "bold"),
                relief="flat",
                bd=0,
                padx=s(6),
                pady=s(5),
                cursor="hand2",
                takefocus=True,
                highlightthickness=1,
                highlightcolor=THEME["brown"],
            )
            b.bind("<Return>", lambda _e, btn=b: btn.invoke() or "break")
            b.pack(side="left", fill="x", expand=True)
            self.mode_buttons[m_key] = b

        self.qr_size = int(state["qr_size"])
        qr_frame = tk.Frame(
            self.left_card,
            bg=THEME["white"],
            highlightbackground=THEME["border_strong"],
            highlightthickness=1,
            padx=s(8),
            pady=s(8),
        )
        qr_frame.pack(pady=(0, s(8)))
        self.qr_label = tk.Label(qr_frame, bg=THEME["white"], text="Generating QR...")
        self.qr_label.pack()

        url_card = tk.Frame(self.left_card, bg=THEME["ivory"], padx=s(10), pady=s(5))
        url_card.pack(fill="x", pady=(0, s(10)))
        self.qr_url_label = tk.Label(
            url_card,
            text="",
            font=(self.mono_family, 8),
            fg=THEME["muted"],
            bg=THEME["ivory"],
            wraplength=max(200, int(layout["left_w"]) - s(120)),
            justify="left",
            anchor="w",
        )
        self.qr_url_label.pack(side="left", fill="x", expand=True)
        self.copy_url_btn: Optional[tk.Button] = None
        self.copy_url_btn = styled_button(
            url_card,
            text="Copy URL",
            command=lambda: self.copy_to_clipboard(
                self.state["last_qr_text"],
                "Pairing URL copied",
                self.copy_url_btn,
            ),
            bg=THEME["white"],
            fg=THEME["brown"],
            hover_bg=THEME["brown_soft"],
            font_size=8,
            padx=8,
            pady=4,
            scale=self.scale,
        )
        self.copy_url_btn.pack(side="right", padx=(s(6), 0))

        iface_row = tk.Frame(self.left_card, bg=THEME["white"])
        iface_row.pack(fill="x", pady=(0, s(12)))
        self.iface_var = tk.StringVar(value="")

        tk.Label(
            iface_row,
            text="Wi-Fi Address:",
            font=(self.font_family, 9, "bold"),
            fg=THEME["muted"],
            bg=THEME["white"],
        ).pack(side="left")
        iface_btn = styled_button(
            iface_row,
            text="",
            command=self._cycle_interface,
            bg=THEME["brown_soft"],
            fg=THEME["brown"],
            hover_bg=THEME["linen_hover"],
            font_size=8,
            padx=9,
            pady=4,
            scale=self.scale,
        )
        iface_btn.configure(textvariable=self.iface_var)
        iface_btn.pack(side="right")

        pin_box = tk.Frame(
            self.left_card,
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
            font=(self.font_family, 8, "bold"),
            fg=THEME["muted"],
            bg=THEME["linen"],
        ).pack(anchor="w")
        self.pin_val_lbl = tk.Label(
            pin_box,
            text="--- ---",
            font=(self.mono_family, 22, "bold"),
            fg=THEME["obsidian"],
            bg=THEME["linen"],
        )
        self.pin_val_lbl.pack(anchor="w", pady=(s(2), s(8)))

        pin_btn_row = tk.Frame(pin_box, bg=THEME["linen"])
        pin_btn_row.pack(fill="x")

        self.copy_pin_btn: Optional[tk.Button] = None
        self.new_pin_btn: Optional[tk.Button] = None

        self.copy_pin_btn = styled_button(
            pin_btn_row,
            text="Copy PIN",
            command=self.copy_pin,
            bg=THEME["obsidian"],
            fg=THEME["white"],
            hover_bg=THEME["charcoal_hover"],
            font_size=9,
            padx=12,
            pady=5,
            scale=self.scale,
        )
        self.copy_pin_btn.pack(side="left")
        self.new_pin_btn = styled_button(
            pin_btn_row,
            text="New PIN",
            command=self._refresh_pin,
            bg=THEME["white"],
            fg=THEME["ink"],
            hover_bg=THEME["ivory"],
            font_size=9,
            padx=12,
            pady=5,
            scale=self.scale,
        )
        self.new_pin_btn.pack(side="left", padx=(s(8), 0))
        self._bind_mousewheel_tree(self.left_card)

    def _bind_mousewheel_tree(self, widget: tk.Misc) -> None:
        widget.bind("<MouseWheel>", self._on_left_mousewheel, add="+")
        for child in widget.winfo_children():
            self._bind_mousewheel_tree(child)

    def _sync_left_scroll(self, _event: Any = None) -> None:
        s = self.s
        self.left_canvas.configure(scrollregion=self.left_canvas.bbox("all"))
        cw = self.left_canvas.winfo_width()
        if cw > 10:
            self.left_canvas.itemconfigure(self.left_window_id, width=cw)
            self.qr_url_label.configure(wraplength=max(140, cw - s(130)))
        need_scroll = self.left_card.winfo_reqheight() > self.left_canvas.winfo_height() and self.left_canvas.winfo_height() > 10
        if need_scroll and not self.left_scroll.winfo_ismapped():
            self.left_scroll.pack(side="right", fill="y")
        elif not need_scroll and self.left_scroll.winfo_ismapped():
            self.left_scroll.pack_forget()

    def _on_left_mousewheel(self, event: Any) -> None:
        s = self.s
        try:
            if not self.left_canvas.winfo_exists() or not self.left_scroll.winfo_ismapped():
                return
            lo, hi = self.left_canvas.yview()
            delta = -1 if event.delta > 0 else 1
            if (lo <= 0.0 and delta < 0) or (hi >= 1.0 and delta > 0):
                pad_base = self._rubber_state["base_pad"]
                nudge = min(pad_base + s(5), pad_base + (s(5) if delta < 0 else -s(5)))
                if delta > 0:
                    self.left_card.configure(pady=(max(s(8), pad_base - s(5)), pad_base + s(5)))
                else:
                    self.left_card.configure(pady=(max(s(8), nudge), pad_base))
                if self._rubber_state["after"] is not None:
                    try:
                        self.root.after_cancel(self._rubber_state["after"])
                    except tk.TclError:
                        pass
                try:
                    self._rubber_state["after"] = self.root.after(
                        95,
                        lambda: self.left_card.winfo_exists() and self.left_card.configure(pady=pad_base),
                    )
                except tk.TclError:
                    self._rubber_state["after"] = None
                return
            self.left_canvas.yview_scroll(delta, "units")
        except tk.TclError:
            pass

    def _set_qr_mode(self, mode: str) -> None:
        self.state["qr_mode"] = mode
        self.update_qr_display()

    def _cycle_interface(self) -> None:
        lan_urls = select_qr_lan_urls(self.state["snapshot"].get("lan_urls") or [])
        if not lan_urls:
            return
        self.state["selected_lan_idx"] = (self.state["selected_lan_idx"] + 1) % len(lan_urls)
        self.update_qr_display()

    def copy_pin(self) -> None:
        pin = str(self.state["snapshot"].get("pairing", {}).get("pin") or "")
        self.copy_to_clipboard(pin, f"Copied PIN {pin}", self.copy_pin_btn)

    def _refresh_pin(self) -> None:
        try:
            self.controller.regenerate_pin()
            self.refresh_ui_now()
            pulse_confirm_button(self.root, self.new_pin_btn, "✓ Ready")
            self.show_toast("Generated new 6-digit PIN")
        except Exception as exc:
            messagebox.showerror("Pairing PIN", str(exc))

    def update_pin(self, raw_pin: str) -> None:
        fmt_pin = f"{raw_pin[:3]} {raw_pin[3:]}" if len(raw_pin) == 6 else raw_pin
        self.pin_val_lbl.configure(text=fmt_pin)

    def update_qr_display(self) -> None:
        snap = self.state["snapshot"]
        mode = self.state["qr_mode"]
        for k, btn in self.mode_buttons.items():
            active = k == mode
            btn.configure(
                bg=THEME["obsidian"] if active else THEME["linen"],
                fg=THEME["white"] if active else THEME["ink"],
                highlightbackground=THEME["obsidian"] if active else THEME["linen"],
            )

        lan_urls = select_qr_lan_urls(snap.get("lan_urls") or [])
        ifaces = snap.get("interfaces") or []
        selected_url: Optional[str] = None
        if lan_urls:
            idx = self.state["selected_lan_idx"] % len(lan_urls)
            selected_url = lan_urls[idx]
            if idx < len(ifaces):
                self.iface_var.set(f"{ifaces[idx]['name']} · {ifaces[idx]['ip']}")
            else:
                self.iface_var.set(selected_url)
        else:
            self.iface_var.set("No Wi-Fi IP detected")

        port = snap.get("port") or 8765
        pairing = snap.get("pairing") or {}
        if mode == "relay" and not pairing.get("qr_relay_url"):
            relay_configured = bool(snap.get("relay_url"))
            empty_msg = (
                "Connecting to Remote Relay…\nQR code appears once tunnel is online."
                if relay_configured
                else "Remote Relay not configured.\nOpen Settings → Remote Relay URL\nto pair across different Wi-Fi networks."
            )
            self.state["last_qr_text"] = ""
            self.state["qr_photo"] = None
            self.qr_label.configure(
                image="",
                text=empty_msg,
                font=(self.font_family, 9),
                fg=THEME["muted"],
                bg=THEME["white"],
                justify="center",
                padx=self.s(12),
                pady=self.s(28),
                wraplength=max(160, self.qr_size - self.s(12)),
            )
            self.qr_url_label.configure(
                text="Relay tunnel connecting…" if relay_configured else "Relay URL not configured"
            )
            if self.copy_url_btn is not None:
                try:
                    self.copy_url_btn.configure(state="disabled")
                except tk.TclError:
                    pass
            try:
                self.root.after_idle(self._sync_left_scroll)
            except tk.TclError:
                pass
            return

        if self.copy_url_btn is not None:
            try:
                self.copy_url_btn.configure(state="normal")
            except tk.TclError:
                pass

        target = build_qr_target_url(
            mode,
            selected_lan_url=selected_url,
            pairing=pairing,
            fallback_local_url=f"http://127.0.0.1:{port}",
        )
        self.qr_url_label.configure(text=target)
        if target != self.state["last_qr_text"]:
            self.state["last_qr_text"] = target
            pil_img = build_qr_pil_image(target, self.qr_size)
            photo = ImageTk.PhotoImage(pil_img)
            self.state["qr_photo"] = photo
            self.qr_label.configure(image=photo, text="", padx=0, pady=0)
        try:
            self.root.after_idle(self._sync_left_scroll)
        except tk.TclError:
            pass


class ClipboardView:
    """Shared Clipboard card (compose, paste & send, image preview, history)."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        root: tk.Tk,
        controller: HubController,
        state: dict[str, Any],
        scale: float,
        copy_to_clipboard: Callable[[str, str, Optional[tk.Button]], None],
        refresh_ui_now: Callable[[], None],
        show_toast: Callable[[str], None],
    ) -> None:
        self.root = root
        self.controller = controller
        self.state = state
        self.scale = scale
        self.s = make_scaler(scale)
        self.copy_to_clipboard = copy_to_clipboard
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
        self.card.pack(fill="both", expand=True, pady=(s(12), 0))

        clip_hdr = tk.Frame(self.card, bg=THEME["white"])
        clip_hdr.pack(fill="x", pady=(0, s(8)))
        tk.Label(
            clip_hdr,
            text="Shared Clipboard",
            font=(self.font_family, 12, "bold"),
            fg=THEME["ink"],
            bg=THEME["white"],
        ).pack(side="left")
        self.source_lbl = tk.Label(
            clip_hdr,
            text="Synced with Windows clipboard",
            font=(self.font_family, 9),
            fg=THEME["muted"],
            bg=THEME["white"],
        )
        self.source_lbl.pack(side="right")

        self.entry = tk.Text(
            self.card,
            height=3,
            font=(self.font_family, 10),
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
        self.entry.pack(fill="x", pady=(0, s(8)))
        self.entry.bind("<Control-Return>", self._on_ctrl_enter)

        clip_btn_row = tk.Frame(self.card, bg=THEME["white"])
        clip_btn_row.pack(fill="x", pady=(0, s(8)))

        self.send_clip_btn: Optional[tk.Button] = None
        self.paste_send_btn: Optional[tk.Button] = None
        self.copy_latest_btn: Optional[tk.Button] = None

        self.send_clip_btn = styled_button(
            clip_btn_row,
            text="Send to Devices",
            command=self._send_clipboard_text,
            bg=THEME["brown"],
            fg=THEME["white"],
            hover_bg=THEME["brown_hover"],
            font_size=9,
            padx=12,
            pady=5,
            scale=self.scale,
        )
        self.send_clip_btn.pack(side="left")
        self.paste_send_btn = styled_button(
            clip_btn_row,
            text="Paste & Send",
            command=self._paste_and_send,
            bg=THEME["obsidian"],
            fg=THEME["white"],
            hover_bg=THEME["charcoal_hover"],
            font_size=9,
            padx=12,
            pady=5,
            scale=self.scale,
        )
        self.paste_send_btn.pack(side="left", padx=(s(8), 0))
        self.copy_latest_btn = styled_button(
            clip_btn_row,
            text="Copy Latest",
            command=self._copy_latest_clipboard,
            bg=THEME["linen"],
            fg=THEME["ink"],
            hover_bg=THEME["linen_hover"],
            font_size=9,
            padx=12,
            pady=5,
            scale=self.scale,
        )
        self.copy_latest_btn.pack(side="left", padx=(s(8), 0))

        self.img_bar = tk.Frame(
            self.card,
            bg=THEME["ivory"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
            padx=s(8),
            pady=s(6),
        )
        self.img_preview = tk.Label(self.img_bar, bg=THEME["ivory"])
        self.img_preview.pack(side="left")
        styled_button(
            self.img_bar,
            text="Save Image…",
            command=self._save_latest_clip_image,
            bg=THEME["brown_soft"],
            fg=THEME["brown"],
            hover_bg=THEME["linen_hover"],
            font_size=9,
            padx=10,
            pady=4,
            scale=self.scale,
        ).pack(side="right")

        self.hist_list = tk.Listbox(
            self.card,
            height=4,
            font=(self.font_family, 9),
            bg=THEME["ivory"],
            fg=THEME["ink"],
            selectbackground=THEME["brown"],
            selectforeground=THEME["white"],
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        self.hist_list.pack(fill="both", expand=True)
        self.hist_list.bind("<<ListboxSelect>>", self._on_hist_select)
        self.hist_list.bind("<Return>", self._on_hist_select)

    def focus_compose(self) -> None:
        try:
            if self.entry.winfo_exists():
                self.entry.focus_set()
        except tk.TclError:
            pass

    def _on_ctrl_enter(self, _event: Any = None) -> str:
        self._send_clipboard_text()
        return "break"

    def _send_text_value(self, text: str, btn: Optional[tk.Button] = None) -> None:
        if not text:
            return
        try:
            self.controller.push_clipboard_text(text)
            self.refresh_ui_now()
            pulse_confirm_button(self.root, btn, "✓ Sent")
            self.show_toast("Sent to linked devices")
        except Exception as exc:
            messagebox.showerror("Clipboard", str(exc))

    def _send_clipboard_text(self) -> None:
        text = self.entry.get("1.0", "end-1c")
        if not text:
            return
        self.entry.delete("1.0", "end")
        self._send_text_value(text, btn=self.send_clip_btn)

    def _paste_and_send(self) -> None:
        try:
            text = self.root.clipboard_get()
        except Exception:
            text = ""
        if not text:
            self.show_toast("Clipboard is empty")
            return
        self._send_text_value(text, btn=self.paste_send_btn)

    def _copy_latest_clipboard(self) -> None:
        hist = self.state["snapshot"].get("clipboard_history") or []
        if not hist:
            return
        top = hist[0]
        if top.get("kind") == "image" and top.get("image_b64"):
            try:
                raw = base64.b64decode(top["image_b64"])
                self.controller.write_system_clipboard_image(raw)
                pulse_confirm_button(self.root, self.copy_latest_btn, "✓ Copied")
                self.show_toast("Copied image to Windows clipboard")
            except Exception as exc:
                messagebox.showerror("Clipboard", str(exc))
            return
        self.copy_to_clipboard(str(top.get("text", "")), "Copied latest clip", self.copy_latest_btn)

    def _save_latest_clip_image(self) -> None:
        hist = self.state["snapshot"].get("clipboard_history") or []
        if not hist or not hist[0].get("image_b64"):
            return
        dest = filedialog.asksaveasfilename(
            title="Save Clipboard Image",
            defaultextension=".png",
            initialfile=f"noborders-clip-{hist[0].get('id', 'image')}.png",
            filetypes=[("PNG Image", "*.png"), ("All Files", "*.*")],
        )
        if not dest:
            return
        try:
            Path(dest).write_bytes(base64.b64decode(hist[0]["image_b64"]))
            self.show_toast(f"Saved {Path(dest).name}")
        except Exception as exc:
            messagebox.showerror("Save Image", str(exc))

    def _on_hist_select(self, _event: Any = None) -> None:
        sel = self.hist_list.curselection()
        if not sel:
            return
        hist = self.state["snapshot"].get("clipboard_history") or []
        if sel[0] < len(hist):
            item = hist[sel[0]]
            if item.get("kind") == "image" and item.get("image_b64"):
                try:
                    raw = base64.b64decode(item["image_b64"])
                    self.controller.write_system_clipboard_image(raw)
                    self.show_toast("Copied image to Windows clipboard")
                except Exception:
                    pass
                return
            self.copy_to_clipboard(str(item.get("text", "")), "Copied clip from history", None)

    def update_clipboard(self, hist: list[dict[str, Any]]) -> None:
        s = self.s
        if hist and hist[0].get("kind") == "image" and hist[0].get("image_b64"):
            try:
                raw = base64.b64decode(hist[0]["image_b64"])
                with Image.open(io.BytesIO(raw)) as im:
                    im_thumb = im.copy()
                    im_thumb.thumbnail((s(200), s(96)))
                    clip_photo = ImageTk.PhotoImage(im_thumb)
                self.state["clip_photo"] = clip_photo
                self.img_preview.configure(image=clip_photo)
                if not self.img_bar.winfo_ismapped():
                    self.img_bar.pack(fill="x", pady=(0, s(8)), before=self.hist_list)
            except Exception:
                self.img_bar.pack_forget()
        else:
            self.img_bar.pack_forget()

        self.hist_list.delete(0, "end")
        for item in hist[:12]:
            preview = str(item.get("text", "")).replace("\n", " ")[:90]
            src = str(item.get("source_name", "Device"))
            prefix = "Image · " if item.get("kind") == "image" else ""
            self.hist_list.insert("end", f" [{src}]  {prefix}{preview}")
        if hist:
            self.source_lbl.configure(text=f"Latest from {hist[0].get('source_name', 'Device')} (click to copy)")

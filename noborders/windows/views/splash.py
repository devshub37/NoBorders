"""Obsidian launch splash overlay for the NoBorders Windows Desktop app.

Adapts `UI IMPRO` `split-text-reveal` (#47/seq #45) and `preloader-counter` (#50/seq #48)
with bounded ~520ms duration, click/key dismissal, motion-preference bypass, and strict
`root.after` cancellation on dismiss and `<Destroy>`.
"""

from __future__ import annotations

import ctypes
import os
import sys
import tkinter as tk
from typing import Callable, Optional

from PIL import ImageTk

from ..theme import THEME, build_app_icon_image, make_scaler, resolve_fonts


def detect_windows_reduced_motion() -> bool:
    """Return True when reduced motion is requested via env or Windows OS setting."""
    env_flag = os.environ.get("NOBORDERS_REDUCE_MOTION", "").strip().lower()
    if env_flag in ("1", "true", "yes", "on"):
        return True
    if sys.platform == "win32":
        try:
            enabled = ctypes.c_int(1)
            # SPI_GETCLIENTAREAANIMATION = 0x1042
            ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
            if ok and enabled.value == 0:
                return True
        except Exception:
            pass
    return False


class LaunchSplashOverlay:
    """Full-window Obsidian launch overlay with hairline progress sweep and clean teardown."""

    MAX_DURATION_MS = 800
    DEFAULT_DURATION_MS = 520

    def __init__(
        self,
        root: tk.Misc,
        *,
        scale: float = 1.0,
        duration_ms: int = DEFAULT_DURATION_MS,
        reduce_motion: Optional[bool] = None,
        on_complete: Optional[Callable[[], None]] = None,
    ) -> None:
        self.root = root
        self.scale = float(scale)
        self.s = make_scaler(self.scale)
        self.duration_ms = min(max(0, int(duration_ms)), self.MAX_DURATION_MS)
        self.reduce_motion = detect_windows_reduced_motion() if reduce_motion is None else bool(reduce_motion)
        self.on_complete = on_complete

        self._after_ids: set[str] = set()
        self._dismissed = False
        self._destroyed = False
        self._completed_notified = False
        self._root_key_bind_id: Optional[str] = None
        self._badge_ref: Optional[ImageTk.PhotoImage] = None
        self.progress: float = 0.0
        self.step_count: int = 16
        self.frame: Optional[tk.Frame] = None

        if self.reduce_motion or self.duration_ms <= 0:
            self.progress = 1.0
            self._dismissed = True
            self._notify_complete()
            return

        s = self.s
        font_family, mono_family = resolve_fonts()

        self.frame = tk.Frame(root, bg=THEME["obsidian"])
        self.frame.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.frame.lift()

        # Subtle centered hairline cross-rules echoing drafting blueprint aesthetic
        h_rule = tk.Frame(self.frame, bg="#2A211A", height=1)
        h_rule.place(relx=0.5, rely=0.48, anchor="center", relwidth=0.72)
        v_rule = tk.Frame(self.frame, bg="#2A211A", width=1)
        v_rule.place(relx=0.5, rely=0.48, anchor="center", relheight=0.68)

        center_box = tk.Frame(self.frame, bg=THEME["obsidian"], padx=s(20), pady=s(18))
        center_box.place(relx=0.5, rely=0.48, anchor="center")

        badge_wrap = tk.Frame(
            center_box,
            bg=THEME["charcoal"],
            highlightbackground="#C69A72",
            highlightthickness=1,
            padx=s(6),
            pady=s(6),
        )
        badge_wrap.pack(pady=(0, s(12)))

        badge_img = ImageTk.PhotoImage(build_app_icon_image(s(56)), master=root)
        self._badge_ref = badge_img
        self.frame._nb_badge_ref = badge_img  # type: ignore[attr-defined]
        badge_lbl = tk.Label(badge_wrap, image=badge_img, bg=THEME["charcoal"], bd=0)
        badge_lbl.pack()

        # Clipped split-text-reveal (#47 / seq #45)
        title_mask = tk.Frame(center_box, bg=THEME["obsidian"], width=s(260), height=s(32))
        title_mask.pack_propagate(False)
        title_mask.pack()
        self.title_lbl = tk.Label(
            title_mask,
            text="NoBorders",
            font=(font_family, 18, "bold"),
            fg=THEME["ivory"],
            bg=THEME["obsidian"],
        )
        self.title_lbl.place(relx=0.5, rely=1.35, anchor="center")

        sub_mask = tk.Frame(center_box, bg=THEME["obsidian"], width=s(260), height=s(20))
        sub_mask.pack_propagate(False)
        sub_mask.pack(pady=(s(2), s(12)))
        self.sub_lbl = tk.Label(
            sub_mask,
            text="Direct Wi-Fi Link",
            font=(font_family, 9, "bold"),
            fg="#C69A72",
            bg=THEME["obsidian"],
        )
        self.sub_lbl.place(relx=0.5, rely=1.45, anchor="center")

        # Preloader counter (#50 / seq #48) + #C69A72 hairline progress bar
        prog_row = tk.Frame(center_box, bg=THEME["obsidian"])
        prog_row.pack()
        self._track_w = s(176)
        self._track_h = max(2, s(2))
        self.track = tk.Canvas(
            prog_row,
            width=self._track_w,
            height=self._track_h,
            bg="#2C231B",
            highlightthickness=0,
            bd=0,
        )
        self.track.pack(side="left", pady=s(4))
        self._fill_rect = self.track.create_rectangle(0, 0, 2, self._track_h, fill="#C69A72", width=0)

        self.counter_lbl = tk.Label(
            prog_row,
            text="0%",
            width=4,
            anchor="e",
            font=(mono_family, 9, "bold"),
            fg="#C69A72",
            bg=THEME["obsidian"],
        )
        self.counter_lbl.pack(side="left", padx=(s(8), 0))

        for widget in (
            self.frame,
            h_rule,
            v_rule,
            center_box,
            badge_wrap,
            badge_lbl,
            title_mask,
            self.title_lbl,
            sub_mask,
            self.sub_lbl,
            prog_row,
            self.track,
            self.counter_lbl,
        ):
            widget.bind("<Button-1>", self._on_dismiss_event)

        self.frame.bind("<Key>", self._on_dismiss_event)
        self.frame.bind("<Escape>", self._on_dismiss_event)
        self.frame.bind("<Destroy>", self._on_destroy)
        try:
            self._root_key_bind_id = root.bind("<Key>", self._on_dismiss_event, add="+")
        except Exception:
            self._root_key_bind_id = None
        try:
            self.frame.focus_set()
        except Exception:
            pass

        self._step(0)

    @property
    def after_ids(self) -> set[str]:
        return set(self._after_ids)

    @property
    def is_active(self) -> bool:
        return not self._dismissed and not self._destroyed

    @property
    def dismissed(self) -> bool:
        return self._dismissed

    def _schedule_after(self, delay_ms: int, fn: Callable[[], None]) -> Optional[str]:
        if self._dismissed or self._destroyed:
            return None
        try:
            if not self.root.winfo_exists():
                return None
        except tk.TclError:
            return None

        holder: dict[str, Optional[str]] = {"id": None}

        def _wrapped() -> None:
            aid = holder["id"]
            if aid is not None:
                self._after_ids.discard(aid)
            if self._dismissed or self._destroyed:
                return
            try:
                fn()
            except tk.TclError:
                pass

        try:
            aid = self.root.after(delay_ms, _wrapped)
            holder["id"] = aid
            self._after_ids.add(aid)
            return aid
        except tk.TclError:
            return None

    def cancel_all_afters(self) -> None:
        pending = list(self._after_ids)
        self._after_ids.clear()
        for aid in pending:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass

    def _cleanup_bindings(self) -> None:
        if self._root_key_bind_id is not None:
            bind_id = self._root_key_bind_id
            self._root_key_bind_id = None
            try:
                if self.root.winfo_exists():
                    self.root.unbind("<Key>", bind_id)
            except Exception:
                pass

    def _notify_complete(self) -> None:
        if self._completed_notified:
            return
        self._completed_notified = True
        if self.on_complete is not None:
            try:
                self.on_complete()
            except Exception:
                pass

    def _step(self, step_idx: int) -> None:
        if self._dismissed or self._destroyed or self.frame is None:
            return
        try:
            if not self.frame.winfo_exists():
                self.cancel_all_afters()
                return
        except tk.TclError:
            self.cancel_all_afters()
            return

        raw = min(1.0, max(0.0, step_idx / float(self.step_count)))
        eased = 1.0 - (1.0 - raw) ** 3
        self.progress = eased

        pct = int(round(eased * 100))
        self.counter_lbl.configure(text=f"{pct}%")
        fill_w = max(2, int(round(self._track_w * eased)))
        self.track.coords(self._fill_rect, 0, 0, fill_w, self._track_h)

        # Split Text Reveal (#47 / seq #45) inside clipped frames
        t_frac = min(1.0, raw / 0.48)
        t_eased = 1.0 - (1.0 - t_frac) ** 3
        self.title_lbl.place_configure(rely=1.35 - (0.85 * t_eased))

        s_frac = max(0.0, min(1.0, (raw - 0.10) / 0.48))
        s_eased = 1.0 - (1.0 - s_frac) ** 3
        self.sub_lbl.place_configure(rely=1.45 - (0.95 * s_eased))

        if step_idx < self.step_count:
            step_delay = max(1, self.duration_ms // self.step_count)
            self._schedule_after(step_delay, lambda: self._step(step_idx + 1))
        else:
            self._schedule_after(32, self.dismiss)

    def _on_dismiss_event(self, _event: object = None) -> None:
        self.dismiss()

    def _on_destroy(self, event: object = None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.frame:
            return
        self._destroyed = True
        self.cancel_all_afters()
        self._cleanup_bindings()
        self._notify_complete()

    def dismiss(self) -> None:
        if self._dismissed:
            self.cancel_all_afters()
            self._cleanup_bindings()
            return
        self._dismissed = True
        self.progress = 1.0
        self.cancel_all_afters()
        self._cleanup_bindings()
        if self.frame is not None:
            try:
                if self.frame.winfo_exists():
                    self.frame.place_forget()
                    self.frame.destroy()
            except tk.TclError:
                pass
        self._notify_complete()

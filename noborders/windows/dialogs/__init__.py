"""Dialog helpers and modal windows for the NoBorders Windows Desktop app."""

from __future__ import annotations

import tkinter as tk
from typing import Any, Callable

from ..theme import make_scaler


def stage_dialog_focus(
    root: tk.Tk,
    dlg: tk.Toplevel,
    bump_ui_freq: Callable[[str, int], bool],
) -> None:
    """Step back the main window while staging focus on modal dialog."""
    try:
        root.attributes("-alpha", 0.93)
    except Exception:
        pass
    if not bump_ui_freq("modal_reveal", 4):
        try:
            dlg.attributes("-alpha", 0.86)
            for step_i, alpha in enumerate((0.91, 0.96, 1.0), start=1):
                dlg.after(step_i * 20, lambda val=alpha: dlg.winfo_exists() and dlg.attributes("-alpha", val))
        except Exception:
            pass

    def _restore_root(event: Any = None) -> None:
        if event is not None and event.widget is not dlg:
            return
        try:
            root.attributes("-alpha", 1.0)
        except Exception:
            pass

    dlg.bind("<Destroy>", _restore_root, add="+")


def center_dialog(
    root: tk.Tk,
    dlg: tk.Toplevel,
    w: int,
    h: int,
    scale: float,
    bump_ui_freq: Callable[[str, int], bool],
) -> None:
    """Center a Toplevel dialog over the root window and apply focus staging."""
    s = make_scaler(scale)
    dlg.update_idletasks()
    dw, dh = s(w), s(h)
    dx = root.winfo_x() + max(0, (root.winfo_width() - dw) // 2)
    dy = root.winfo_y() + max(0, (root.winfo_height() - dh) // 2)
    dlg.geometry(f"{dw}x{dh}+{dx}+{dy}")
    stage_dialog_focus(root, dlg, bump_ui_freq)


from .access import (  # noqa: E402
    open_access_popover,
    open_default_access_popover,
    open_folders_dialog,
    open_peer_access_popover,
)
from .guide import open_guide_dialog  # noqa: E402
from .pairing import open_link_pc_dialog  # noqa: E402
from .settings import open_settings_dialog, open_update_dialog  # noqa: E402

__all__ = [
    "center_dialog",
    "open_access_popover",
    "open_default_access_popover",
    "open_folders_dialog",
    "open_guide_dialog",
    "open_link_pc_dialog",
    "open_peer_access_popover",
    "open_settings_dialog",
    "open_update_dialog",
    "stage_dialog_focus",
]

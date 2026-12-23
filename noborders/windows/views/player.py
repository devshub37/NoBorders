"""Media player launcher helpers for the Windows Desktop workspace."""

from __future__ import annotations

import tkinter as tk
from typing import Any, Optional

from ..theme import THEME, build_media_player_url, launch_media_player_window, styled_button


def open_media_player(
    state: dict[str, Any],
    *,
    peer_id: Optional[str] = None,
    browse: bool = False,
) -> None:
    """Launch the NoBorders Media Player for the embedded Hub or a specific peer."""
    port = int((state.get("snapshot") or {}).get("port") or 8765)
    url = build_media_player_url(port, peer_id=peer_id, browse=browse)
    launch_media_player_window(url)


def build_media_player_button(
    parent: tk.Misc,
    *,
    state: dict[str, Any],
    scale: float,
    peer_id: Optional[str] = None,
    browse: bool = True,
    label: str = "Media Player",
    font_size: int = 9,
    padx: int = 10,
    pady: int = 5,
) -> tk.Button:
    """Create a styled button that opens the NoBorders Media Player."""
    return styled_button(
        parent,
        text=label,
        command=lambda: open_media_player(state, peer_id=peer_id, browse=browse),
        bg=THEME["charcoal"],
        fg=THEME["white"],
        hover_bg=THEME["charcoal_hover"],
        font_size=font_size,
        padx=padx,
        pady=pady,
        scale=scale,
    )

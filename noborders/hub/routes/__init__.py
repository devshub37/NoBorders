"""Modular HTTP route registration for the NoBorders Hub."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

from .access import register_access_routes
from .clipboard import register_clipboard_routes
from .diagnostics import register_diagnostics_routes
from .fs import register_fs_routes
from .pair import register_pair_routes
from .peers import register_peers_routes
from .updates import register_updates_routes

if TYPE_CHECKING:
    from ..server import MacHubServer


def register_all_routes(app: web.Application, hub: "MacHubServer") -> None:
    register_updates_routes(app, hub)
    register_pair_routes(app, hub)
    register_peers_routes(app, hub)
    register_access_routes(app, hub)
    register_clipboard_routes(app, hub)
    register_diagnostics_routes(app, hub)
    register_fs_routes(app, hub)


__all__ = [
    "register_access_routes",
    "register_all_routes",
    "register_clipboard_routes",
    "register_diagnostics_routes",
    "register_fs_routes",
    "register_pair_routes",
    "register_peers_routes",
    "register_updates_routes",
]

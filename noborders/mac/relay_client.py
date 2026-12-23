"""Compatibility shim re-exporting relay tunnel symbols from `noborders.hub.relay_client`."""

from __future__ import annotations

from ..hub.relay_client import RelayTunnelClient, RelayTunnelTransport

__all__ = ["RelayTunnelClient", "RelayTunnelTransport"]

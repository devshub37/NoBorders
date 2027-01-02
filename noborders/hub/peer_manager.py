"""Connected peer registry, RPC registration, and connection lifecycle management."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

from ..core.identity import PairedPeer
from ..core.rpc import RpcError, RpcPeer, register_storage_handlers
from .relay_client import RelayTunnelTransport
from .routes.access import _canonical_access_changed_payload

if TYPE_CHECKING:
    from .server import MacHubServer

logger = logging.getLogger(__name__)


@dataclass
class ConnectedPhonePeer:
    peer_id: str
    name: str
    platform: str
    transport: str
    rpc: RpcPeer
    connected_at: float = field(default_factory=time.time)
    device_info: dict[str, Any] = field(default_factory=dict)
    close_fn: Optional[Callable[[], Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "peer_id": self.peer_id,
            "name": self.name,
            "platform": self.platform,
            "transport": self.transport,
            "connected": True,
            "connected_at": self.connected_at,
            "device_info": self.device_info,
        }


class PeerLifecycleManager:
    """Manages active peer sessions, RPC handlers, deduplication, and revocation."""

    def __init__(self, hub: "MacHubServer") -> None:
        self._hub = hub
        self.connected_peers: dict[str, ConnectedPhonePeer] = {}
        self.relay_sessions: dict[str, tuple[RelayTunnelTransport, RpcPeer, Optional[str]]] = {}

    def require_connected_peer(self, peer_id: str) -> ConnectedPhonePeer:
        peer = self.connected_peers.get(peer_id)
        if peer is None:
            raise RpcError("peer_offline", f"Phone '{peer_id}' is not connected", status=404)
        return peer

    async def wait_for_peer(self, peer_id: str, timeout: float = 25.0) -> Optional[ConnectedPhonePeer]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            peer = self.connected_peers.get(peer_id)
            if peer is not None:
                return peer
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.25)

    def peers_payload(self) -> list[dict[str, Any]]:
        hub = self._hub
        live = self.connected_peers
        out: list[dict[str, Any]] = []
        for p in hub.pair_store.peers.values():
            if p.revoked:
                continue
            item = p.public_dict()
            conn = live.get(p.peer_id)
            item["connected"] = conn is not None
            item["transport"] = conn.transport if conn else p.last_transport
            item["device_info"] = conn.device_info if conn else {}
            mnt_path = hub._mounted_finder_paths.get(p.peer_id)
            actually_mounted = bool(
                conn is not None
                and mnt_path is not None
                and hub._is_mount_active_cached(mnt_path)
            )
            if conn is not None and mnt_path is not None and not actually_mounted:
                hub._mounted_finder_paths.pop(p.peer_id, None)
            item["finder_mounted"] = actually_mounted
            item["mounted_path"] = str(mnt_path) if actually_mounted else None
            item["mount_error"] = hub._last_mount_errors.get(p.peer_id) if conn is not None else None
            out.append(item)
        return out

    async def peers_payload_async(self) -> list[dict[str, Any]]:
        hub = self._hub
        if any(pid in hub._mounted_finder_paths for pid in self.connected_peers):
            await hub._mount_manager.refresh_webdav_mounts_async()
        return self.peers_payload()

    async def disconnect_and_revoke_peer(self, peer_id: str, *, notify_peer: bool = True) -> bool:
        """Revoke pairing token, notify peer, and immediately close its live transport."""
        hub = self._hub
        ok = hub.pair_store.revoke_peer(peer_id)
        conn = self.connected_peers.pop(peer_id, None)
        if conn is not None:
            if notify_peer and not conn.rpc._closed:
                try:
                    await asyncio.wait_for(
                        conn.rpc.notify("peer.unlinked", {"reason": "Unlinked by host"}),
                        timeout=1.0,
                    )
                except Exception as exc:
                    logger.debug("Failed to notify peer=%s of unlink: %s", peer_id, exc)
            conn.rpc.close()
            if conn.close_fn is not None:
                try:
                    res = conn.close_fn()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as exc:
                    logger.debug("Error closing transport for peer=%s: %s", peer_id, exc)
        hub._finder_opened_once.discard(peer_id)
        await hub.unmount_peer_from_finder(peer_id)
        await hub._broadcast_browser_event("peers.changed", {"peers": await self.peers_payload_async()})
        return ok

    async def close_duplicate_live_peers(self, canonical_peer_id: str) -> None:
        hub = self._hub
        dup_ids = hub.pair_store.find_equivalent_peer_ids(canonical_peer_id)
        for dup_id in dup_ids:
            old_conn = self.connected_peers.pop(dup_id, None)
            if old_conn is not None:
                old_conn.rpc.close()
                if old_conn.close_fn is not None:
                    try:
                        res = old_conn.close_fn()
                        if asyncio.iscoroutine(res):
                            await res
                    except Exception as exc:
                        logger.debug("Error closing duplicate peer=%s: %s", dup_id, exc)
                await hub.unmount_peer_from_finder(dup_id)

    def register_mac_rpc_handlers(self, rpc: RpcPeer, peer: PairedPeer) -> None:
        hub = self._hub
        scoped_storage = hub._scoped_storage_for_peer(peer.peer_id)
        register_storage_handlers(
            rpc,
            scoped_storage,
            is_readonly=lambda: hub._is_peer_readonly(peer.peer_id),
            allow_permanent_delete=lambda: hub.config.allow_permanent_delete,
        )

        async def device_info(params: dict[str, Any]) -> Any:
            _ = params
            return {
                "device_id": hub.identity.device_id,
                "device_name": hub.identity.device_name,
                "platform": hub.identity.platform,
                "readonly": hub._is_peer_readonly(peer.peer_id),
                "roots": scoped_storage.list_roots_entries(),
            }

        async def clip_get(params: dict[str, Any]) -> Any:
            _ = params
            latest = hub.clipboard.latest()
            return {
                "latest": latest.to_dict() if latest else None,
                "history": hub.clipboard.list_history()[:15],
            }

        async def clip_set(params: dict[str, Any]) -> Any:
            kind = str(params.get("kind") or "text")
            image_b64 = params.get("image_b64")
            try:
                entry = await hub.clipboard.set_clipboard(
                    str(params.get("text", "[Image]" if kind == "image" else "")),
                    kind=kind,
                    image_b64=image_b64 if isinstance(image_b64, str) and kind == "image" else None,
                    source_id=peer.peer_id,
                    source_name=peer.name,
                    update_system=True,
                    broadcast=True,
                )
            except ValueError as exc:
                raise RpcError("payload_too_large", str(exc), status=413) from exc
            return {"entry": entry.to_dict()}

        async def on_clip_notify(params: dict[str, Any]) -> None:
            kind = str(params.get("kind") or "text")
            image_b64 = params.get("image_b64")
            text = params.get("text")
            try:
                if kind == "image" and isinstance(image_b64, str) and image_b64:
                    await hub.clipboard.set_clipboard(
                        str(text or "[Image]"),
                        kind="image",
                        image_b64=image_b64,
                        source_id=peer.peer_id,
                        source_name=peer.name,
                        update_system=True,
                        broadcast=True,
                    )
                elif text is not None:
                    await hub.clipboard.set_clipboard(
                        str(text),
                        source_id=peer.peer_id,
                        source_name=peer.name,
                        update_system=True,
                        broadcast=True,
                    )
            except ValueError as exc:
                logger.warning("Rejected clipboard notify from peer=%s: %s", peer.peer_id, exc)

        async def peer_ping(params: dict[str, Any]) -> Any:
            _ = params
            return {"ok": True, "ts": time.time()}

        async def on_peer_files_changed(params: dict[str, Any]) -> None:
            _ = params
            hub.webdav_bridge._invalidate_cache(peer.peer_id)
            await hub._broadcast_browser_event("peer.files_changed", {"peer_id": peer.peer_id}, admin_only=True)

        async def on_peer_unlinked(params: dict[str, Any]) -> None:
            _ = params
            await self.disconnect_and_revoke_peer(peer.peer_id, notify_peer=False)

        rpc.on_request("device.info", device_info)
        rpc.on_request("peer.ping", peer_ping)
        rpc.on_request("clipboard.get", clip_get)
        rpc.on_request("clipboard.set", clip_set)
        rpc.on_notify("clipboard.changed", on_clip_notify)
        rpc.on_notify("peer.files_changed", on_peer_files_changed)
        rpc.on_notify("peer.unlinked", on_peer_unlinked)

    async def activate_peer_connection(
        self,
        peer: PairedPeer,
        rpc: RpcPeer,
        transport: str,
        device_info: Optional[dict[str, Any]] = None,
        close_fn: Optional[Callable[[], Any]] = None,
        ack_payload: Optional[dict[str, Any]] = None,
        send_ack: Optional[Callable[[str], Any]] = None,
    ) -> ConnectedPhonePeer:
        hub = self._hub
        pending_unmount = hub._finder_unmount_tasks.pop(peer.peer_id, None)
        if pending_unmount:
            pending_unmount.cancel()
        await self.close_duplicate_live_peers(peer.peer_id)
        old = self.connected_peers.pop(peer.peer_id, None)
        if old is not None and old.rpc is not rpc:
            old.rpc.close()
            if old.close_fn is not None:
                try:
                    res = old.close_fn()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as exc:
                    logger.debug("Error closing superseded connection for peer=%s: %s", peer.peer_id, exc)
        hub.pair_store.touch_peer(peer.peer_id, transport)
        self.register_mac_rpc_handlers(rpc, peer)

        sent_policy: Optional[dict[str, Any]] = None
        if ack_payload is not None and send_ack is not None:
            fresh_peer = hub.pair_store.get_peer(peer.peer_id) or peer
            sent_policy = fresh_peer.access_policy_dict()
            ack_out = dict(ack_payload)
            ack_out["readonly"] = bool(sent_policy["readonly"])
            ack_out["access_policy"] = dict(sent_policy)
            res = send_ack(json.dumps(ack_out))
            if asyncio.iscoroutine(res):
                await res

        conn = ConnectedPhonePeer(
            peer_id=peer.peer_id,
            name=peer.name,
            platform=peer.platform,
            transport=transport,
            rpc=rpc,
            device_info=device_info or {},
            close_fn=close_fn,
        )
        self.connected_peers[peer.peer_id] = conn
        if sent_policy is not None:
            latest_peer = hub.pair_store.get_peer(peer.peer_id)
            if latest_peer is not None:
                latest_policy = latest_peer.access_policy_dict()
                if latest_policy != sent_policy:
                    try:
                        await conn.rpc.notify(
                            "peer.access_changed",
                            _canonical_access_changed_payload(latest_policy),
                        )
                    except Exception as exc:
                        logger.debug(
                            "Failed to push post-auth access update to peer=%s: %s",
                            peer.peer_id,
                            exc,
                        )
        await hub._broadcast_browser_event("peers.changed", {"peers": await self.peers_payload_async()})
        if hub.config.auto_mount_finder and hub.bound_webdav_port and sys.platform in {"darwin", "win32"}:
            hub._spawn_bg_task(hub._auto_mount_peer_task(peer.peer_id))
        return conn

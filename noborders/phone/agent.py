"""Termux & headless Python peer agent (`noborders-phone`) with LAN/Hotspot + Relay auto-failover and E2EE.

Active roles:
- Termux Android CLI agent installed via `GET /setup/termux.sh` (`python3 -m noborders.phone.agent`)
- Standalone headless Python peer agent (`noborders-phone` console script)
- End-to-end integration test harness for Hub <-> Peer RPC, streaming, and relay failover
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import signal
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

import aiohttp

from ..core.config import PhoneAgentConfig, RootSpec, default_state_dir
from ..core.crypto import (
    b64e,
    derive_session_key,
    derive_shared_key,
    generate_ecdh_keypair,
    sign_p256,
)
from ..core.discovery import discover_lan_macs
from ..core.identity import DeviceIdentity
from ..core.rpc import RpcPeer, register_storage_handlers
from ..core.storage import LocalStorageProvider

logger = logging.getLogger(__name__)

MAX_CLIPBOARD_TEXT_CHARS = 2_000_000
MAX_CLIPBOARD_IMAGE_BYTES = 1_500_000


def default_phone_roots() -> list[RootSpec]:
    """Detect Android/Termux shared storage roots or fallback to ~/NoBordersPhone."""
    candidates: list[RootSpec] = []
    termux_shared = Path.home() / "storage" / "shared"
    sdcard = Path("/sdcard")
    if termux_shared.exists() and termux_shared.is_dir():
        candidates.append(RootSpec(id="internal", name="Phone Internal Storage", path=termux_shared.resolve()))
    elif sdcard.exists() and sdcard.is_dir() and os.access(sdcard, os.R_OK):
        candidates.append(RootSpec(id="internal", name="Phone Internal Storage", path=sdcard.resolve()))
    else:
        fallback = Path.home() / "NoBordersPhone"
        fallback.mkdir(parents=True, exist_ok=True)
        candidates.append(RootSpec(id="internal", name="Phone Shared Storage", path=fallback.resolve()))
    return candidates


class PhonePeerAgent:
    """Connects a phone's storage & clipboard bidirectionally to a paired Mac Hub."""

    def __init__(
        self,
        config: Optional[PhoneAgentConfig] = None,
        *,
        prefer_lan: bool = True,
        on_clipboard: Optional[Callable[[dict[str, Any]], Any]] = None,
    ) -> None:
        self.config = config or PhoneAgentConfig(roots=default_phone_roots())
        if not self.config.roots:
            self.config.roots = default_phone_roots()
        self.config.state_dir.mkdir(parents=True, exist_ok=True)

        self.identity = DeviceIdentity.load_or_create(
            self.config.state_dir,
            device_name=self.config.device_name,
            platform="android" if Path("/sdcard").exists() else platform.system().lower(),
        )
        self.storage = LocalStorageProvider(self.config.roots)
        self.prefer_lan = prefer_lan
        self.on_clipboard = on_clipboard

        self.pairing_path = self.config.state_dir / "pairing.json"
        self.pairing: dict[str, Any] = self._load_pairing()
        self.readonly: bool = self._extract_readonly(self.pairing, True)

        self.rpc: Optional[RpcPeer] = None
        self.active_transport: Optional[str] = None
        self.connected_event = asyncio.Event()
        self._running = False
        self._task: Optional[asyncio.Task[None]] = None
        self._clip_task: Optional[asyncio.Task[None]] = None
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._last_clip_hash: Optional[str] = None
        self._has_termux_clip = (
            shutil.which("termux-clipboard-get") is not None
            and shutil.which("termux-clipboard-set") is not None
        )

    @staticmethod
    def _extract_readonly(payload: Any, default: bool = True) -> bool:
        if not isinstance(payload, dict):
            return bool(default)
        ap = payload.get("access_policy")
        if isinstance(ap, dict) and "readonly" in ap and ap["readonly"] is not None:
            return bool(ap["readonly"])
        peer_obj = payload.get("peer")
        if isinstance(peer_obj, dict):
            peer_ap = peer_obj.get("access_policy")
            if isinstance(peer_ap, dict) and "readonly" in peer_ap and peer_ap["readonly"] is not None:
                return bool(peer_ap["readonly"])
        if "readonly" in payload and payload["readonly"] is not None:
            return bool(payload["readonly"])
        return bool(default)

    def _load_pairing(self) -> dict[str, Any]:
        if self.pairing_path.exists():
            return json.loads(self.pairing_path.read_text(encoding="utf-8"))
        return {}

    def _save_pairing(self, data: dict[str, Any]) -> None:
        self.pairing = data
        self.pairing_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.chmod(self.pairing_path, 0o600)

    def shared_key(self) -> Optional[bytes]:
        b64 = self.pairing.get("shared_key_b64")
        if not b64:
            return None
        import base64
        return base64.b64decode(b64.encode("ascii"))

    async def pair(
        self,
        *,
        pin: Optional[str] = None,
        pair_token: Optional[str] = None,
        mac_url: Optional[str] = None,
        relay_url: Optional[str] = None,
        mac_id: Optional[str] = None,
        tls_cert_sha256: Optional[str] = None,
    ) -> dict[str, Any]:
        """Pair this phone with the Mac Hub (either directly on LAN/Hotspot or via Relay)."""
        pin_or_pair_token = (pair_token or "").strip() or (pin or "").strip()
        pop_ts = int(time.time())
        pop_msg = (
            f"noborders-pair-pop-v1:{pin_or_pair_token}:"
            f"{self.identity.ecdh_public_b64}:{pop_ts}"
        ).encode("utf-8")
        pop_sig_b64 = sign_p256(self.identity.private_key(), pop_msg)

        payload = {
            "pin": pin,
            "pair_token": pair_token,
            "device_id": self.identity.device_id,
            "device_name": self.identity.device_name,
            "platform": self.identity.platform,
            "ecdh_public_b64": self.identity.ecdh_public_b64,
            "hardware_id": self.identity.hardware_id,
            "device_model": platform.node() or platform.machine(),
            "client_type": "agent",
            "pop_ts": pop_ts,
            "pop_sig_b64": pop_sig_b64,
        }
        clean_fp = (tls_cert_sha256 or "").strip().lower()
        pair_ssl: Any = True
        if mac_url and mac_url.startswith("https://"):
            if not re.fullmatch(r"[0-9a-f]{64}", clean_fp):
                raise ValueError("Missing or invalid 64-hex TLS certificate fingerprint for HTTPS pairing")
            pair_ssl = aiohttp.Fingerprint(bytes.fromhex(clean_fp))
        async with aiohttp.ClientSession() as session:
            if mac_url:
                url = mac_url.rstrip("/") + "/api/pair/complete"
                async with session.post(url, json=payload, ssl=pair_ssl, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    data = await resp.json()
                    if resp.status != 200:
                        raise RuntimeError(data.get("message") or data.get("error") or "Pairing failed")
            elif relay_url and mac_id:
                url = relay_url.rstrip("/") + "/api/relay/pair"
                async with session.post(
                    url,
                    json=dict(payload, mac_id=mac_id),
                    ssl=True if url.startswith("https://") else None,
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    data = await resp.json()
                    if resp.status != 200:
                        raise RuntimeError(data.get("message") or data.get("error") or "Relay pairing failed")
            else:
                raise ValueError("Provide either mac_url or (relay_url + mac_id)")

        shared_b64 = None
        if data.get("mac_pub_b64"):
            shared = derive_shared_key(self.identity.private_key(), data["mac_pub_b64"])
            shared_b64 = b64e(shared)

        lan_candidates: list[str] = []
        if mac_url:
            lan_candidates.append(mac_url.rstrip("/"))
        for u in data.get("lan_urls") or []:
            u = u.rstrip("/")
            if u and u not in lan_candidates:
                lan_candidates.append(u)

        ro = self._extract_readonly(data, True)
        peer_obj = data.get("peer") if isinstance(data.get("peer"), dict) else {}
        saved = {
            "mac_id": data["mac_id"],
            "mac_name": data["mac_name"],
            "peer_id": peer_obj.get("peer_id") or self.identity.device_id,
            "auth_token": data["auth_token"],
            "readonly": ro,
            "mac_pub_b64": data.get("mac_pub_b64"),
            "shared_key_b64": shared_b64,
            "lan_urls": lan_candidates,
            "tls_cert_sha256": data.get("tls_cert_sha256") or (clean_fp if len(clean_fp) == 64 else None),
            "relay_url": data.get("relay_url") or relay_url,
        }
        self.readonly = ro
        self._save_pairing(saved)
        return saved

    def _candidate_lan_urls(self, discovered: Optional[list[dict]] = None) -> list[str]:
        urls = list(self.config.lan_urls) + list(self.pairing.get("lan_urls") or [])
        target_mac_id = self.config.mac_device_id or self.pairing.get("mac_id")
        if discovered:
            for item in discovered:
                if not target_mac_id or item.get("device_id") == target_mac_id:
                    for u in item.get("lan_urls") or []:
                        urls.insert(0, u)
                    if item.get("responder_ip") and item.get("port"):
                        urls.insert(0, f"http://{item['responder_ip']}:{item['port']}")
                    if item.get("responder_ip") and item.get("tls_port"):
                        urls.insert(0, f"https://{item['responder_ip']}:{item['tls_port']}")
        dedup: list[str] = []
        for u in urls:
            u = u.rstrip("/")
            if u and u not in dedup:
                dedup.append(u)
        dedup.sort(key=lambda u: 0 if u.startswith("https://") else 1)
        return dedup

    @staticmethod
    def _to_ws_base(http_url: str) -> str:
        url = http_url.rstrip("/")
        if url.startswith("https://"):
            return "wss://" + url[len("https://") :]
        if url.startswith("http://"):
            return "ws://" + url[len("http://") :]
        return url

    async def _probe_one_lan(
        self,
        session: aiohttp.ClientSession,
        base: str,
        target_mac_id: Optional[str],
    ) -> Optional[str]:
        try:
            async with session.get(
                f"{base}/api/health",
                ssl=self._lan_ssl_arg(base),
                timeout=aiohttp.ClientTimeout(total=1.0),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if not target_mac_id or data.get("device_id") == target_mac_id:
                        return f"{self._to_ws_base(base)}/ws/peer"
        except Exception:
            return None
        return None

    async def _probe_lan_endpoint(self, session: aiohttp.ClientSession) -> Optional[str]:
        if not self.prefer_lan:
            return None
        target_mac_id = self.config.mac_device_id or self.pairing.get("mac_id")
        known = self._candidate_lan_urls()
        if known:
            results = await asyncio.gather(
                *(self._probe_one_lan(session, base, target_mac_id) for base in known)
            )
            for hit in results:
                if hit:
                    return hit

        discovered = await asyncio.to_thread(discover_lan_macs, 8767, 0.35)
        fresh = [u for u in self._candidate_lan_urls(discovered) if u not in known]
        if fresh:
            results = await asyncio.gather(
                *(self._probe_one_lan(session, base, target_mac_id) for base in fresh)
            )
            for hit in results:
                if hit:
                    return hit
        return None

    async def start(self) -> None:
        if not self.pairing.get("auth_token"):
            raise RuntimeError("Phone agent is not paired yet. Run pair() first.")
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._connection_loop())
        if self.config.enable_clipboard_sync and self._has_termux_clip:
            self._clip_task = asyncio.create_task(self._clipboard_poll_loop())

    async def stop(self) -> None:
        self._running = False
        self.connected_event.clear()
        if self._clip_task is not None:
            self._clip_task.cancel()
            try:
                await self._clip_task
            except asyncio.CancelledError:
                pass
            self._clip_task = None
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def _lan_ssl_arg(self, url: str) -> Any:
        if not url.startswith(("https://", "wss://")):
            return True
        fp = str(self.pairing.get("tls_cert_sha256") or "").strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", fp):
            return aiohttp.Fingerprint(bytes.fromhex(fp))
        raise ValueError("Missing or invalid 64-hex TLS certificate fingerprint for HTTPS/WSS")

    async def _connection_loop(self) -> None:
        backoff = 1.0
        while self._running:
            try:
                async with aiohttp.ClientSession() as session:
                    ws_url = await self._probe_lan_endpoint(session)
                    mode = "lan"
                    if ws_url is None:
                        relay_base = self.config.relay_url or self.pairing.get("relay_url")
                        mac_id = self.config.mac_device_id or self.pairing.get("mac_id")
                        if not relay_base or not mac_id:
                            await asyncio.sleep(backoff)
                            backoff = min(backoff * 1.5, 10.0)
                            continue
                        ws_url = f"{self._to_ws_base(relay_base)}/ws/peer/{mac_id}"
                        mode = "relay"

                    connect_ssl = self._lan_ssl_arg(ws_url) if mode == "lan" else True
                    async with session.ws_connect(
                        ws_url,
                        ssl=connect_ssl,
                        heartbeat=20.0,
                        max_msg_size=16 * 1024 * 1024,
                    ) as ws:
                        self._ws = ws
                        key = self.shared_key()
                        eph_priv = None
                        eph_pub_b64 = None
                        auth_payload: dict[str, Any] = {
                            "type": "peer_auth",
                            "token": self.pairing["auth_token"],
                            "e2ee": key is not None,
                            "device_info": {
                                "platform": self.identity.platform,
                                "device_name": self.identity.device_name,
                                "hardware_id": self.identity.hardware_id,
                                "device_model": platform.node() or platform.machine(),
                                "client_type": "agent",
                                "roots": self.storage.list_roots_entries(),
                            },
                        }
                        if key is not None:
                            eph_priv, eph_pub_b64 = generate_ecdh_keypair()
                            auth_payload["ephemeral_pub_b64"] = eph_pub_b64

                        await ws.send_str(json.dumps(auth_payload))
                        first = await asyncio.wait_for(ws.receive(), timeout=15.0)
                        if first.type != aiohttp.WSMsgType.TEXT:
                            raise ConnectionError("Unexpected auth response")
                        ack = json.loads(first.data)
                        if ack.get("type") != "peer_auth_ok":
                            raise PermissionError(ack.get("error", "Auth failed"))

                        fallback_ro = self._extract_readonly(self.pairing, True)
                        self.readonly = self._extract_readonly(ack, fallback_ro)
                        if ack.get("tls_cert_sha256") and not self.pairing.get("tls_cert_sha256"):
                            self.pairing["tls_cert_sha256"] = ack["tls_cert_sha256"]
                            self._save_pairing(self.pairing)

                        peer_id_fallback = str(
                            ack.get("peer_id")
                            or self.pairing.get("peer_id")
                            or self.identity.device_id
                        )
                        if key is not None:
                            if not ack.get("e2ee"):
                                raise PermissionError("Hub refused E2EE")
                            if ack.get("e2ee_v") == 2 and ack.get("ephemeral_pub_b64") and eph_priv is not None:
                                mac_id = str(ack.get("mac_id") or self.pairing.get("mac_id") or "")
                                session_key = derive_session_key(
                                    key,
                                    eph_priv,
                                    str(ack["ephemeral_pub_b64"]),
                                    mac_id,
                                    peer_id_fallback,
                                )
                                rpc = RpcPeer(
                                    ws.send_str,
                                    e2ee_key=session_key,
                                    peer_id=peer_id_fallback,
                                    e2ee_version=2,
                                    send_dir="p2h",
                                    recv_dir="h2p",
                                )
                            elif mode == "relay":
                                raise PermissionError("E2EE v2 is required over relay")
                            else:
                                rpc = RpcPeer(
                                    ws.send_str,
                                    e2ee_key=key,
                                    peer_id=peer_id_fallback,
                                    e2ee_version=1,
                                )
                        elif mode == "relay":
                            raise PermissionError("E2EE v2 is required over relay")
                        else:
                            rpc = RpcPeer(ws.send_str, e2ee_key=None, peer_id=peer_id_fallback)
                        self._register_phone_handlers(rpc)
                        self.rpc = rpc
                        self.active_transport = mode
                        self.connected_event.set()
                        backoff = 1.0

                        async for msg in ws:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                await rpc.handle_raw(msg.data)
                            elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Phone agent connection loop error: %s", exc)
            finally:
                self.connected_event.clear()
                self.active_transport = None
                if self.rpc is not None:
                    self.rpc.close()
                    self.rpc = None
                self._ws = None

            if self._running:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.6, 12.0)

    def _register_phone_handlers(self, rpc: RpcPeer) -> None:
        register_storage_handlers(rpc, self.storage)

        async def device_info(params: dict[str, Any]) -> Any:
            return {
                "device_id": self.identity.device_id,
                "device_name": self.identity.device_name,
                "platform": self.identity.platform,
                "roots": self.storage.list_roots_entries(),
            }

        async def clip_set(params: dict[str, Any]) -> Any:
            kind = str(params.get("kind") or "text")
            text = str(params.get("text", "[Image]" if kind == "image" else ""))
            if len(text) > MAX_CLIPBOARD_TEXT_CHARS:
                raise ValueError("Clipboard text exceeds maximum length")
            image_b64 = params.get("image_b64")
            if image_b64 is not None:
                if not isinstance(image_b64, str):
                    raise ValueError("Invalid image_b64 payload")
                if len(image_b64) > (MAX_CLIPBOARD_IMAGE_BYTES * 4 // 3) + 16:
                    raise ValueError(f"Clipboard image exceeds maximum size ({MAX_CLIPBOARD_IMAGE_BYTES} bytes)")
                if kind == "image" and image_b64:
                    try:
                        raw_img = base64.b64decode(image_b64, validate=True)
                    except (binascii.Error, ValueError) as exc:
                        raise ValueError("Invalid base64 image") from exc
                    if len(raw_img) > MAX_CLIPBOARD_IMAGE_BYTES:
                        raise ValueError(f"Clipboard image exceeds maximum size ({MAX_CLIPBOARD_IMAGE_BYTES} bytes)")
            if kind == "text":
                await self._apply_phone_clipboard(text)
            if self.on_clipboard is not None:
                res = self.on_clipboard({
                    "kind": kind,
                    "text": text,
                    "image_b64": image_b64 if kind == "image" else None,
                })
                if asyncio.iscoroutine(res):
                    await res
            return {"ok": True}

        async def on_clip_changed(params: dict[str, Any]) -> None:
            entry = params.get("entry") or params or {}
            kind = str(entry.get("kind") or "text")
            text = entry.get("text")
            if text is not None and len(str(text)) > MAX_CLIPBOARD_TEXT_CHARS:
                logger.warning("Ignoring oversized clipboard notification (%d chars)", len(str(text)))
                return
            image_b64 = entry.get("image_b64")
            if kind == "image" and image_b64 is not None:
                if not isinstance(image_b64, str) or len(image_b64) > (MAX_CLIPBOARD_IMAGE_BYTES * 4 // 3) + 16:
                    logger.warning("Ignoring oversized or invalid clipboard image notification")
                    return
                if image_b64:
                    try:
                        raw_img = base64.b64decode(image_b64, validate=True)
                    except (binascii.Error, ValueError):
                        logger.warning("Ignoring invalid base64 clipboard image notification")
                        return
                    if len(raw_img) > MAX_CLIPBOARD_IMAGE_BYTES:
                        logger.warning("Ignoring oversized clipboard image notification (%d bytes)", len(raw_img))
                        return
            if kind == "text" and text is not None:
                await self._apply_phone_clipboard(str(text))
            if self.on_clipboard is not None:
                res = self.on_clipboard(entry)
                if asyncio.iscoroutine(res):
                    await res

        async def on_access_changed(params: dict[str, Any]) -> None:
            self.readonly = self._extract_readonly(params, True)
            self.pairing["readonly"] = self.readonly
            self._save_pairing(self.pairing)

        async def on_unlinked(params: dict[str, Any]) -> None:
            self._running = False
            self.pairing = {}
            self._save_pairing({})
            if self._ws is not None:
                try:
                    await self._ws.close()
                except Exception as exc:
                    logger.debug("Error closing WebSocket on peer.unlinked: %s", exc)

        rpc.on_request("device.info", device_info)
        rpc.on_request("clipboard.set", clip_set)
        rpc.on_notify("clipboard.changed", on_clip_changed)
        rpc.on_notify("peer.access_changed", on_access_changed)
        rpc.on_notify("peer.unlinked", on_unlinked)

    async def _apply_phone_clipboard(self, text: str) -> None:
        if len(text) > MAX_CLIPBOARD_TEXT_CHARS:
            return
        self._last_clip_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if self._has_termux_clip:
            try:
                await asyncio.to_thread(
                    subprocess.run,
                    ["termux-clipboard-set"],
                    input=text,
                    text=True,
                    timeout=2,
                    check=False,
                )
            except Exception as exc:
                logger.debug("termux-clipboard-set failed: %s", exc)

    async def _clipboard_poll_loop(self) -> None:
        while self._running:
            try:
                if self.rpc is not None and self.connected_event.is_set():
                    res = await asyncio.to_thread(
                        subprocess.run,
                        ["termux-clipboard-get"],
                        capture_output=True,
                        text=True,
                        timeout=2,
                    )
                    if res.returncode == 0 and res.stdout and len(res.stdout) <= MAX_CLIPBOARD_TEXT_CHARS:
                        h = hashlib.sha256(res.stdout.encode("utf-8")).hexdigest()
                        if h != self._last_clip_hash:
                            self._last_clip_hash = h
                            await self.rpc.notify("clipboard.changed", {"text": res.stdout})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Phone clipboard poll iteration failed: %s", exc)
            await asyncio.sleep(1.0)

    async def list_mac(self, vpath: str = "") -> dict[str, Any]:
        if self.rpc is None:
            raise ConnectionError("Not connected to Mac Hub")
        return await self.rpc.call("fs.list", {"path": vpath})

    async def push_clipboard(
        self,
        text: str,
        *,
        kind: str = "text",
        image_b64: Optional[str] = None,
    ) -> dict[str, Any]:
        if self.rpc is None:
            raise ConnectionError("Not connected to Mac Hub")
        if len(text) > MAX_CLIPBOARD_TEXT_CHARS:
            raise ValueError("Clipboard text exceeds maximum length")
        if kind == "image" and image_b64 is not None:
            try:
                raw_img = base64.b64decode(image_b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("Invalid base64 clipboard image") from exc
            if len(raw_img) > MAX_CLIPBOARD_IMAGE_BYTES:
                raise ValueError("Clipboard image exceeds maximum size")
        payload: dict[str, Any] = {"text": text, "kind": kind}
        if image_b64 is not None:
            payload["image_b64"] = image_b64
        return await self.rpc.call("clipboard.set", payload)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="NoBorders Phone Peer Agent (Termux / Mobile)")
    p.add_argument("--name", default=None, help="Phone display name")
    p.add_argument("--root", action="append", default=[], help="Folder(s) to share with Mac")
    p.add_argument("--state-dir", default=None)
    p.add_argument("--mac-url", default=None, help="Direct Mac LAN/Hotspot URL for pairing")
    p.add_argument("--relay", default=None, help="Relay URL for cross-network pairing/fallback")
    p.add_argument("--mac-id", default=None, help="Mac ID when pairing through Relay")
    p.add_argument("--pin", default=None, help="6-digit pairing PIN from Mac Hub")
    p.add_argument("--qr-url", default=None, help="Scanned QR pairing URL containing pair_token")
    p.add_argument("--relay-only", action="store_true", help="Skip LAN probe and use Relay")
    return p.parse_args(argv)


async def _run(args: argparse.Namespace) -> None:
    roots: list[RootSpec] = []
    for idx, r in enumerate(args.root):
        p = Path(r).expanduser().resolve()
        if p.exists():
            roots.append(RootSpec(id=f"share_{idx}" if idx else "internal", name=p.name or "Phone", path=p))
    if not roots:
        roots = default_phone_roots()

    cfg = PhoneAgentConfig(
        state_dir=Path(args.state_dir).expanduser() if args.state_dir else (default_state_dir() / "phone"),
        roots=roots,
        lan_urls=[args.mac_url] if args.mac_url else [],
        relay_url=args.relay,
        mac_device_id=args.mac_id,
    )
    if args.name:
        cfg.device_name = args.name

    agent = PhonePeerAgent(cfg, prefer_lan=not args.relay_only)

    if args.qr_url:
        parsed = urllib.parse.urlparse(args.qr_url)
        qs = urllib.parse.parse_qs(parsed.query)
        pt = (qs.get("pair_token") or [None])[0]
        qr_fp = (qs.get("tls_cert_sha256") or qs.get("fp") or [None])[0]
        if qr_fp:
            qr_fp = qr_fp.strip().lower()
        base = f"{parsed.scheme}://{parsed.netloc}"
        if "/r/" in parsed.path:
            parts = parsed.path.strip("/").split("/")
            if len(parts) >= 2 and parts[0] == "r":
                saved = await agent.pair(pair_token=pt, relay_url=base, mac_id=parts[1], tls_cert_sha256=qr_fp)
            else:
                saved = await agent.pair(pair_token=pt, mac_url=base, tls_cert_sha256=qr_fp)
        else:
            saved = await agent.pair(pair_token=pt, mac_url=base, tls_cert_sha256=qr_fp)
        print(f"Paired via QR cleanly with Mac '{saved['mac_name']}' ({saved['mac_id']})")
    elif args.pin:
        mac_url = args.mac_url
        if not mac_url and not args.relay:
            found = discover_lan_macs(timeout=1.0)
            if found and found[0].get("lan_urls"):
                mac_url = found[0]["lan_urls"][0]
        saved = await agent.pair(
            pin=args.pin,
            mac_url=mac_url,
            relay_url=args.relay,
            mac_id=args.mac_id,
        )
        print(f"Paired cleanly with Mac '{saved['mac_name']}' ({saved['mac_id']})")

    await agent.start()
    print("Waiting for connection to Mac Hub...")
    await agent.connected_event.wait()
    print(f"Connected via {agent.active_transport.upper()}! Sharing {[r.name for r in roots]}")

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass
    await stop_ev.wait()
    await agent.stop()


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

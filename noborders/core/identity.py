"""Device identity, pairing sessions, and persistent paired peer registry."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from .crypto import (
    b64d,
    b64e,
    derive_shared_key,
    generate_ecdh_keypair,
    generate_token,
    load_private_key_pem,
    serialize_private_key_pem,
)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class DeviceIdentity:
    device_id: str
    device_name: str
    platform: str
    ecdh_private_pem: str
    ecdh_public_b64: str

    @classmethod
    def load_or_create(
        cls,
        state_dir: Path,
        device_name: str,
        platform: str,
    ) -> "DeviceIdentity":
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / "identity.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(
                device_id=data["device_id"],
                device_name=data.get("device_name") or device_name,
                platform=data.get("platform") or platform,
                ecdh_private_pem=data["ecdh_private_pem"],
                ecdh_public_b64=data["ecdh_public_b64"],
            )

        priv, pub_b64 = generate_ecdh_keypair()
        ident = cls(
            device_id=uuid.uuid4().hex[:16],
            device_name=device_name,
            platform=platform,
            ecdh_private_pem=serialize_private_key_pem(priv),
            ecdh_public_b64=pub_b64,
        )
        path.write_text(json.dumps(asdict(ident), indent=2), encoding="utf-8")
        os.chmod(path, 0o600)
        return ident

    def private_key(self):
        return load_private_key_pem(self.ecdh_private_pem)


@dataclass
class PairedPeer:
    peer_id: str
    name: str
    platform: str
    token_hash: str
    ecdh_public_b64: Optional[str] = None
    shared_key_b64: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    last_transport: str = "unknown"
    revoked: bool = False
    readonly: bool = False

    def shared_key(self) -> Optional[bytes]:
        if not self.shared_key_b64:
            return None
        return b64d(self.shared_key_b64)

    def public_dict(self) -> dict:
        return {
            "peer_id": self.peer_id,
            "name": self.name,
            "platform": self.platform,
            "has_e2ee": bool(self.shared_key_b64),
            "created_at": self.created_at,
            "last_seen": self.last_seen,
            "last_transport": self.last_transport,
            "revoked": self.revoked,
            "readonly": self.readonly,
        }


@dataclass
class PairingChallenge:
    pin: str
    pair_token: str
    created_at: float
    expires_at: float
    failed_attempts: int = 0
    consumed: bool = False


class PairStore:
    """Manages active pairing PINs/QR tokens and persistent paired devices."""

    def __init__(self, state_dir: Path, identity: DeviceIdentity) -> None:
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.identity = identity
        self.peers_path = state_dir / "peers.json"
        self.peers: dict[str, PairedPeer] = {}
        self.challenges: dict[str, PairingChallenge] = {}
        self._load()

    def _load(self) -> None:
        if not self.peers_path.exists():
            return
        raw = json.loads(self.peers_path.read_text(encoding="utf-8"))
        for pid, item in raw.items():
            self.peers[pid] = PairedPeer(**item)

    def _save(self) -> None:
        payload = {pid: asdict(peer) for pid, peer in self.peers.items()}
        self.peers_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.chmod(self.peers_path, 0o600)

    def create_pairing_challenge(self, ttl_seconds: int = 300) -> PairingChallenge:
        """Create a fresh 6-digit PIN and single-use QR pair token."""
        now = time.time()
        self._prune_challenges(now)
        pin = f"{secrets.randbelow(1_000_000):06d}"
        pair_token = generate_token(24)
        ch = PairingChallenge(
            pin=pin,
            pair_token=pair_token,
            created_at=now,
            expires_at=now + ttl_seconds,
        )
        self.challenges[pair_token] = ch
        return ch

    def _prune_challenges(self, now: float) -> None:
        expired = [k for k, v in self.challenges.items() if v.expires_at < now or v.consumed]
        for k in expired:
            del self.challenges[k]

    def complete_pairing(
        self,
        *,
        pin: Optional[str] = None,
        pair_token: Optional[str] = None,
        peer_id: Optional[str] = None,
        peer_name: str = "Phone",
        peer_platform: str = "unknown",
        peer_ecdh_public_b64: Optional[str] = None,
    ) -> tuple[PairedPeer, str]:
        """Validate a PIN or pair_token and register/update the paired peer."""
        now = time.time()
        self._prune_challenges(now)

        matched: Optional[PairingChallenge] = None
        if pair_token and pair_token in self.challenges:
            ch = self.challenges[pair_token]
            if not ch.consumed and ch.expires_at >= now:
                matched = ch
        elif pin:
            for ch in list(self.challenges.values()):
                if ch.consumed or ch.expires_at < now:
                    continue
                if ch.failed_attempts >= 5:
                    continue
                if hmac.compare_digest(ch.pin, pin.strip()):
                    matched = ch
                    break
                ch.failed_attempts += 1

        if matched is None:
            raise ValueError("Invalid or expired pairing code")

        matched.consumed = True

        assigned_id = (peer_id or uuid.uuid4().hex[:16]).strip()
        raw_auth_token = generate_token(32)
        shared_key_b64: Optional[str] = None
        if peer_ecdh_public_b64:
            shared = derive_shared_key(self.identity.private_key(), peer_ecdh_public_b64)
            shared_key_b64 = b64e(shared)

        peer = PairedPeer(
            peer_id=assigned_id,
            name=peer_name.strip() or "Phone",
            platform=peer_platform.strip() or "unknown",
            token_hash=_hash_token(raw_auth_token),
            ecdh_public_b64=peer_ecdh_public_b64,
            shared_key_b64=shared_key_b64,
            created_at=now,
            last_seen=now,
            revoked=False,
        )
        self.peers[assigned_id] = peer
        self._save()
        return peer, raw_auth_token

    def verify_token(self, token: Optional[str]) -> Optional[PairedPeer]:
        """Return matching active PairedPeer for a bearer token, else None."""
        if not token:
            return None
        candidate_hash = _hash_token(token)
        for peer in self.peers.values():
            if peer.revoked:
                continue
            if hmac.compare_digest(peer.token_hash, candidate_hash):
                peer.last_seen = time.time()
                return peer
        return None

    def get_peer(self, peer_id: str) -> Optional[PairedPeer]:
        peer = self.peers.get(peer_id)
        if peer and not peer.revoked:
            return peer
        return None

    def revoke_peer(self, peer_id: str) -> bool:
        peer = self.peers.get(peer_id)
        if not peer:
            return False
        peer.revoked = True
        self._save()
        return True

    def delete_peer(self, peer_id: str) -> bool:
        if peer_id in self.peers:
            del self.peers[peer_id]
            self._save()
            return True
        return False

    def touch_peer(self, peer_id: str, transport: str) -> None:
        peer = self.peers.get(peer_id)
        if peer:
            peer.last_seen = time.time()
            peer.last_transport = transport
            self._save()

    def set_peer_readonly(self, peer_id: str, readonly: bool) -> bool:
        peer = self.peers.get(peer_id)
        if not peer or peer.revoked:
            return False
        peer.readonly = bool(readonly)
        self._save()
        return True

    def list_peers(self, include_revoked: bool = False) -> list[dict]:
        return [
            p.public_dict()
            for p in self.peers.values()
            if include_revoked or not p.revoked
        ]

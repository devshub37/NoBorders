"""Device identity, pairing sessions, and persistent paired peer registry."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

from .crypto import (
    b64d,
    b64e,
    derive_shared_key,
    generate_ecdh_keypair,
    generate_token,
    load_private_key_pem,
    serialize_private_key_pem,
    verify_p256,
)

_UNSET: Any = object()
_GENERIC_PEER_NAMES = {"", "phone", "device", "iphone", "ipad", "android", "android phone", "web browser", "browser", "unknown"}
_PLATFORM_PLACEHOLDER_NAMES = {
    "linux armv81",
    "linux armv8l",
    "linux armv7l",
    "linux aarch64",
    "linux x86_64",
    "linux i686",
    "win32",
    "macintel",
}


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, payload: Any, *, backup: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2)
    if backup and path.exists():
        try:
            bak_path = path.with_suffix(path.suffix + ".bak")
            bak_tmp = path.with_suffix(path.suffix + ".bak.tmp")
            bak_tmp.write_bytes(path.read_bytes())
            os.chmod(bak_tmp, 0o600)
            os.replace(bak_tmp, bak_path)
        except OSError:
            pass
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def compute_host_hardware_id() -> str:
    """Return a privacy-preserving SHA-256 hardware fingerprint for this host."""
    raw = ""
    try:
        if sys.platform == "darwin":
            out = subprocess.check_output(
                ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            for line in out.splitlines():
                if "IOPlatformUUID" in line and "=" in line:
                    raw = line.split("=", 1)[1].strip().strip('"')
                    break
        elif sys.platform == "win32":
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                raw = str(val or "").strip()
        else:
            for cand in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
                p = Path(cand)
                if p.exists():
                    raw = p.read_text(encoding="utf-8").strip()
                    if raw:
                        break
    except Exception:
        raw = ""
    if not raw:
        raw = f"{sys.platform}:{uuid.getnode()}"
    return hashlib.sha256(f"noborders-hw:{raw}".encode("utf-8")).hexdigest()[:32]


def _normalize_str_list(values: Optional[list[str]]) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for v in values:
        s = str(v or "").replace("\\", "/").strip().strip("/")
        if not s:
            continue
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _is_generic_name(name: Optional[str]) -> bool:
    low = (name or "").strip().lower()
    return low in _GENERIC_PEER_NAMES or low in _PLATFORM_PLACEHOLDER_NAMES


def _is_placeholder_platform_name(name: Optional[str]) -> bool:
    return (name or "").strip().lower() in _PLATFORM_PLACEHOLDER_NAMES


@dataclass
class DeviceIdentity:
    device_id: str
    device_name: str
    platform: str
    ecdh_private_pem: str
    ecdh_public_b64: str
    hardware_id: Optional[str] = None

    @classmethod
    def load_or_create(
        cls,
        state_dir: Path,
        device_name: str,
        platform: str,
    ) -> "DeviceIdentity":
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / "identity.json"
        hw_id = compute_host_hardware_id()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                ident = cls(
                    device_id=data["device_id"],
                    device_name=data.get("device_name") or device_name,
                    platform=data.get("platform") or platform,
                    ecdh_private_pem=data["ecdh_private_pem"],
                    ecdh_public_b64=data["ecdh_public_b64"],
                    hardware_id=data.get("hardware_id") or hw_id,
                )
                if not data.get("hardware_id") and hw_id:
                    _atomic_write_json(path, asdict(ident))
                return ident
            except Exception:
                bak = path.with_suffix(".json.bak")
                if bak.exists():
                    data = json.loads(bak.read_text(encoding="utf-8"))
                    return cls(
                        device_id=data["device_id"],
                        device_name=data.get("device_name") or device_name,
                        platform=data.get("platform") or platform,
                        ecdh_private_pem=data["ecdh_private_pem"],
                        ecdh_public_b64=data["ecdh_public_b64"],
                        hardware_id=data.get("hardware_id") or hw_id,
                    )

        priv, pub_b64 = generate_ecdh_keypair()
        ident = cls(
            device_id=uuid.uuid4().hex[:16],
            device_name=device_name,
            platform=platform,
            ecdh_private_pem=serialize_private_key_pem(priv),
            ecdh_public_b64=pub_b64,
            hardware_id=hw_id,
        )
        _atomic_write_json(path, asdict(ident), backup=True)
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
    readonly: bool = True
    hardware_id: Optional[str] = None
    device_model: Optional[str] = None
    client_type: Optional[str] = None
    device_fingerprint: Optional[str] = None
    last_ip: Optional[str] = None
    known_ips: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    allowed_roots: Optional[list[str]] = None
    allowed_paths: Optional[list[str]] = None
    denied_paths: list[str] = field(default_factory=list)

    def shared_key(self) -> Optional[bytes]:
        if not self.shared_key_b64:
            return None
        return b64d(self.shared_key_b64)

    def access_policy_dict(self) -> dict[str, Any]:
        """Return the canonical access_policy object (View Only readonly=True by default)."""
        return {
            "readonly": bool(self.readonly),
            "allowed_roots": list(self.allowed_roots) if self.allowed_roots is not None else None,
            "allowed_paths": list(self.allowed_paths) if self.allowed_paths is not None else None,
            "denied_paths": list(self.denied_paths),
        }

    def public_dict(self) -> dict:
        """Serialize peer metadata with canonical `access_policy` and deprecated flat aliases."""
        policy = self.access_policy_dict()
        return {
            "peer_id": self.peer_id,
            "name": self.name,
            "platform": self.platform,
            "has_e2ee": bool(self.shared_key_b64),
            "created_at": self.created_at,
            "last_seen": self.last_seen,
            "last_transport": self.last_transport,
            "revoked": self.revoked,
            "hardware_id": self.hardware_id,
            "device_model": self.device_model,
            "client_type": self.client_type,
            "last_ip": self.last_ip,
            "aliases": list(self.aliases),
            "access_policy": policy,
            # Deprecated top-level compatibility aliases (prefer `access_policy`):
            "readonly": policy["readonly"],
            "allowed_roots": list(policy["allowed_roots"]) if policy["allowed_roots"] is not None else None,
            "allowed_paths": list(policy["allowed_paths"]) if policy["allowed_paths"] is not None else None,
            "denied_paths": list(policy["denied_paths"]),
        }


_PEER_FIELD_NAMES = {f.name for f in fields(PairedPeer)}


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
        self.default_policy_path = state_dir / "access_policy.json"
        self.peers: dict[str, PairedPeer] = {}
        self.challenges: dict[str, PairingChallenge] = {}
        self.default_access_policy: dict[str, Any] = {
            "readonly": True,
            "allowed_roots": None,
            "allowed_paths": None,
            "denied_paths": [],
        }
        self._load_default_policy()
        self._load()

    def _load_default_policy(self) -> None:
        if not self.default_policy_path.exists():
            return
        try:
            raw = json.loads(self.default_policy_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                ar = raw.get("allowed_roots")
                ap = raw.get("allowed_paths")
                dp = raw.get("denied_paths")
                self.default_access_policy = {
                    "readonly": bool(raw.get("readonly", True)),
                    "allowed_roots": _normalize_str_list(ar) if isinstance(ar, list) else None,
                    "allowed_paths": _normalize_str_list(ap) if isinstance(ap, list) else None,
                    "denied_paths": _normalize_str_list(dp) if isinstance(dp, list) else [],
                }
        except Exception:
            pass

    def set_default_access_policy(
        self,
        *,
        readonly: Any = _UNSET,
        allowed_roots: Any = _UNSET,
        allowed_paths: Any = _UNSET,
        denied_paths: Any = _UNSET,
    ) -> dict[str, Any]:
        if readonly is not _UNSET:
            self.default_access_policy["readonly"] = bool(readonly)
        if allowed_roots is not _UNSET:
            self.default_access_policy["allowed_roots"] = (
                _normalize_str_list(allowed_roots) if isinstance(allowed_roots, list) else None
            )
        if allowed_paths is not _UNSET:
            self.default_access_policy["allowed_paths"] = (
                _normalize_str_list(allowed_paths) if isinstance(allowed_paths, list) else None
            )
        if denied_paths is not _UNSET:
            self.default_access_policy["denied_paths"] = (
                _normalize_str_list(denied_paths) if isinstance(denied_paths, list) else []
            )
        _atomic_write_json(self.default_policy_path, self.default_access_policy)
        return dict(self.default_access_policy)

    def _parse_peers_raw(self, raw: dict[str, Any]) -> dict[str, PairedPeer]:
        parsed: dict[str, PairedPeer] = {}
        for pid, item in raw.items():
            if not isinstance(item, dict):
                continue
            nested_pol = item.get("access_policy") if isinstance(item.get("access_policy"), dict) else {}
            filtered = {k: v for k, v in item.items() if k in _PEER_FIELD_NAMES}
            filtered.setdefault("peer_id", pid)
            filtered.setdefault("name", "Phone")
            filtered.setdefault("platform", "unknown")
            filtered.setdefault("token_hash", "")
            for key in ("readonly", "allowed_roots", "allowed_paths", "denied_paths"):
                if key not in filtered and key in nested_pol:
                    filtered[key] = nested_pol[key]
            if "readonly" not in filtered:
                filtered["readonly"] = True
            else:
                filtered["readonly"] = bool(filtered["readonly"])
            if not isinstance(filtered.get("known_ips"), list):
                filtered["known_ips"] = []
            if not isinstance(filtered.get("aliases"), list):
                filtered["aliases"] = []
            if not isinstance(filtered.get("denied_paths"), list):
                filtered["denied_paths"] = []
            if filtered.get("allowed_roots") is not None and not isinstance(filtered.get("allowed_roots"), list):
                filtered["allowed_roots"] = None
            if filtered.get("allowed_paths") is not None and not isinstance(filtered.get("allowed_paths"), list):
                filtered["allowed_paths"] = None
            parsed[pid] = PairedPeer(**filtered)
        return parsed

    def _load(self) -> None:
        raw: Optional[dict[str, Any]] = None
        for cand in (self.peers_path, self.peers_path.with_suffix(".json.bak")):
            if not cand.exists():
                continue
            try:
                loaded = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
                    break
            except Exception:
                continue
        if raw is None:
            return
        self.peers = self._parse_peers_raw(raw)
        if self.deduplicate_peers():
            self._save()

    def _save(self) -> None:
        payload = {pid: asdict(peer) for pid, peer in self.peers.items()}
        _atomic_write_json(self.peers_path, payload, backup=True)

    @staticmethod
    def _merge_peer_into(target: PairedPeer, other: PairedPeer) -> None:
        """Merge identity traits and history from duplicate peer `other` into canonical `target`."""
        alias_set = list(dict.fromkeys(target.aliases + [other.peer_id] + other.aliases))
        alias_set = [a for a in alias_set if a and a != target.peer_id]
        target.aliases = alias_set[-24:]

        target.created_at = min(target.created_at, other.created_at)
        if other.last_seen > target.last_seen:
            target.last_seen = other.last_seen
            if other.last_transport and other.last_transport != "unknown":
                target.last_transport = other.last_transport
            if other.last_ip:
                target.last_ip = other.last_ip

        if _is_generic_name(target.name) and not _is_generic_name(other.name):
            target.name = other.name
        if (not target.platform or target.platform == "unknown") and other.platform:
            target.platform = other.platform
        target.hardware_id = target.hardware_id or other.hardware_id
        target.device_model = target.device_model or other.device_model
        target.client_type = target.client_type or other.client_type
        target.device_fingerprint = target.device_fingerprint or other.device_fingerprint

        ip_list = list(dict.fromkeys(target.known_ips + other.known_ips))
        if other.last_ip and other.last_ip not in ip_list:
            ip_list.append(other.last_ip)
        target.known_ips = ip_list[-16:]

        # Keep existing explicit restrictions so a re-pair/merge never weakens privacy
        if not target.readonly and other.readonly and other.last_seen >= target.last_seen:
            target.readonly = True
        if target.allowed_roots is None and other.allowed_roots is not None:
            target.allowed_roots = list(other.allowed_roots)
        if target.allowed_paths is None and other.allowed_paths is not None:
            target.allowed_paths = list(other.allowed_paths)
        if other.denied_paths:
            target.denied_paths = _normalize_str_list(target.denied_paths + other.denied_paths)

    def deduplicate_peers(self) -> bool:
        """Collapse existing duplicate peer entries sharing hardware_id or ECDH key."""
        changed = False
        ordered = sorted(
            self.peers.values(),
            key=lambda p: (not p.revoked, p.last_seen, p.created_at),
            reverse=True,
        )
        by_hw: dict[str, PairedPeer] = {}
        by_pub: dict[str, PairedPeer] = {}
        by_alias: dict[str, PairedPeer] = {}
        kept: dict[str, PairedPeer] = {}

        def _has_mismatched_ecdh(a: PairedPeer, b: PairedPeer) -> bool:
            pub_a = (a.ecdh_public_b64 or "").strip()
            pub_b = (b.ecdh_public_b64 or "").strip()
            return bool(pub_a and pub_b and pub_a != pub_b)

        def _distinct_agents(a: PairedPeer, b_id: Optional[str], b_name: str, b_pub: Optional[str], b_ct: Optional[str]) -> bool:
            if (a.client_type or "").lower() != "agent" or (b_ct or "").lower() != "agent":
                return False
            if b_id and b_id == a.peer_id:
                return False
            if a.ecdh_public_b64 and b_pub and a.ecdh_public_b64 != b_pub:
                if not _is_generic_name(a.name) and not _is_generic_name(b_name):
                    if a.name.strip().lower() != b_name.strip().lower():
                        return True
            return False

        for peer in ordered:
            canon: Optional[PairedPeer] = None
            if peer.peer_id in by_alias:
                cand = by_alias[peer.peer_id]
                if not _has_mismatched_ecdh(cand, peer):
                    canon = cand
            elif peer.hardware_id and peer.hardware_id in by_hw:
                cand = by_hw[peer.hardware_id]
                if not _has_mismatched_ecdh(cand, peer) and not _distinct_agents(
                    cand, peer.peer_id, peer.name, peer.ecdh_public_b64, peer.client_type
                ):
                    canon = cand
            elif peer.ecdh_public_b64 and peer.ecdh_public_b64 in by_pub:
                canon = by_pub[peer.ecdh_public_b64]

            if canon is not None and canon.peer_id != peer.peer_id:
                self._merge_peer_into(canon, peer)
                changed = True
                for a in peer.aliases:
                    by_alias[a] = canon
                by_alias[peer.peer_id] = canon
                if canon.hardware_id:
                    by_hw[canon.hardware_id] = canon
                if canon.ecdh_public_b64:
                    by_pub[canon.ecdh_public_b64] = canon
                continue

            kept[peer.peer_id] = peer
            if peer.hardware_id:
                by_hw[peer.hardware_id] = peer
            if peer.ecdh_public_b64:
                by_pub[peer.ecdh_public_b64] = peer
            for a in peer.aliases:
                if a:
                    by_alias[a] = peer

        if changed:
            self.peers = kept
        return changed

    def _find_matching_peer(
        self,
        *,
        peer_id: Optional[str],
        peer_name: str = "",
        hardware_id: Optional[str],
        ecdh_public_b64: Optional[str],
        device_fingerprint: Optional[str],
        platform: str,
        client_type: Optional[str],
    ) -> Optional[PairedPeer]:
        candidates = sorted(
            self.peers.values(),
            key=lambda p: (not p.revoked, p.last_seen),
            reverse=True,
        )
        clean_id = (peer_id or "").strip()
        if clean_id:
            if clean_id in self.peers:
                return self.peers[clean_id]
            for p in candidates:
                if clean_id in p.aliases:
                    return p

        clean_hw = (hardware_id or "").strip()
        clean_pub = (ecdh_public_b64 or "").strip()
        clean_ct = (client_type or "").strip().lower()
        if clean_hw:
            for p in candidates:
                if p.hardware_id and hmac.compare_digest(p.hardware_id, clean_hw):
                    if (
                        (p.client_type or "").lower() == "agent"
                        and clean_ct == "agent"
                        and clean_id != p.peer_id
                        and p.ecdh_public_b64
                        and clean_pub
                        and p.ecdh_public_b64 != clean_pub
                        and not _is_generic_name(p.name)
                        and not _is_generic_name(peer_name)
                        and p.name.strip().lower() != peer_name.strip().lower()
                    ):
                        continue
                    return p

        if clean_pub:
            for p in candidates:
                if p.ecdh_public_b64 and p.ecdh_public_b64 == clean_pub:
                    return p

        clean_fp = (device_fingerprint or "").strip()
        if clean_fp:
            norm_plat = platform.strip().lower()
            norm_ct = (client_type or "").strip().lower()
            for p in candidates:
                if not p.device_fingerprint or p.device_fingerprint != clean_fp:
                    continue
                if p.platform.strip().lower() != norm_plat:
                    continue
                if norm_ct and p.client_type and p.client_type.strip().lower() != norm_ct:
                    continue
                # Don't merge two devices with distinct verified hardware IDs
                if clean_hw and p.hardware_id and clean_hw != p.hardware_id:
                    continue
                return p
        return None

    def create_pairing_challenge(self, ttl_seconds: int = 300) -> PairingChallenge:
        """Create a fresh 6-digit PIN and single-use QR pair token, invalidating prior ones."""
        now = time.time()
        for prior in self.challenges.values():
            prior.consumed = True
        self.challenges.clear()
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
        hardware_id: Optional[str] = None,
        device_model: Optional[str] = None,
        client_type: Optional[str] = None,
        device_fingerprint: Optional[str] = None,
        remote_ip: Optional[str] = None,
        pop_sig_b64: Optional[str] = None,
        pop_ts: Optional[int] = None,
    ) -> tuple[PairedPeer, str]:
        """Validate a PIN or pair_token and register or update the canonical paired peer."""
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

        clean_name = (peer_name or "").strip() or "Phone"
        clean_plat = (peer_platform or "").strip() or "unknown"
        clean_id = (peer_id or "").strip()
        clean_hw = (hardware_id or "").strip() or None
        clean_model = (device_model or "").strip() or None
        clean_ct = (client_type or "").strip() or None
        clean_fp = (device_fingerprint or "").strip() or None
        clean_ip = (remote_ip or "").strip() or None
        pin_or_pair_token = (pair_token or "").strip() or (pin or "").strip()

        raw_auth_token = generate_token(32)
        shared_key_b64: Optional[str] = None
        if peer_ecdh_public_b64:
            shared = derive_shared_key(self.identity.private_key(), peer_ecdh_public_b64)
            shared_key_b64 = b64e(shared)

        existing = self._find_matching_peer(
            peer_id=clean_id or None,
            peer_name=clean_name,
            hardware_id=clean_hw,
            ecdh_public_b64=peer_ecdh_public_b64,
            device_fingerprint=clean_fp,
            platform=clean_plat,
            client_type=clean_ct,
        )

        def _verify_pop(existing_pub_b64: str) -> bool:
            if not pop_sig_b64 or pop_ts is None or isinstance(pop_ts, bool):
                return False
            try:
                ts_val = int(pop_ts)
            except (TypeError, ValueError):
                return False
            if abs(now - ts_val) > 300:
                return False
            pop_msg = (
                f"noborders-pair-pop-v1:{pin_or_pair_token}:"
                f"{peer_ecdh_public_b64 or ''}:{ts_val}"
            ).encode("utf-8")
            return verify_p256(existing_pub_b64, pop_msg, pop_sig_b64.strip())

        pop_rejected = False
        if existing is not None and existing.ecdh_public_b64:
            if not _verify_pop(existing.ecdh_public_b64):
                pop_rejected = True
                if clean_hw and existing.hardware_id and hmac.compare_digest(clean_hw, existing.hardware_id):
                    clean_hw = None
                if clean_fp and existing.device_fingerprint and clean_fp == existing.device_fingerprint:
                    clean_fp = None
                existing = None

        if existing is not None:
            # Update canonical entry in place — never create a duplicate copy
            if clean_id and clean_id != existing.peer_id and clean_id not in existing.aliases:
                existing.aliases = (existing.aliases + [clean_id])[-24:]
            if not _is_generic_name(clean_name) or _is_generic_name(existing.name):
                existing.name = clean_name
            if clean_plat and clean_plat != "unknown":
                existing.platform = clean_plat
            existing.token_hash = _hash_token(raw_auth_token)
            if peer_ecdh_public_b64:
                existing.ecdh_public_b64 = peer_ecdh_public_b64
                existing.shared_key_b64 = shared_key_b64
            if clean_hw:
                existing.hardware_id = clean_hw
            if clean_model:
                existing.device_model = clean_model
            if clean_ct:
                existing.client_type = clean_ct
            if clean_fp:
                existing.device_fingerprint = clean_fp
            if clean_ip:
                existing.last_ip = clean_ip
                if clean_ip not in existing.known_ips:
                    existing.known_ips = (existing.known_ips + [clean_ip])[-16:]
            existing.last_seen = now
            existing.revoked = False
            peer = existing
        else:
            if (
                pop_rejected
                or not clean_id
                or clean_id in self.peers
                or any(clean_id in p.aliases for p in self.peers.values())
            ):
                assigned_id = uuid.uuid4().hex[:16]
                while assigned_id in self.peers or any(
                    assigned_id in p.aliases for p in self.peers.values()
                ):
                    assigned_id = uuid.uuid4().hex[:16]
            else:
                assigned_id = clean_id
            def_ro = True if pop_rejected else bool(self.default_access_policy.get("readonly", True))
            def_ar = self.default_access_policy.get("allowed_roots")
            def_ap = self.default_access_policy.get("allowed_paths")
            def_dp = self.default_access_policy.get("denied_paths") or []
            known_ips = [clean_ip] if clean_ip else []
            peer = PairedPeer(
                peer_id=assigned_id,
                name=clean_name,
                platform=clean_plat,
                token_hash=_hash_token(raw_auth_token),
                ecdh_public_b64=peer_ecdh_public_b64,
                shared_key_b64=shared_key_b64,
                created_at=now,
                last_seen=now,
                revoked=False,
                readonly=def_ro,
                hardware_id=clean_hw,
                device_model=clean_model,
                client_type=clean_ct,
                device_fingerprint=clean_fp,
                last_ip=clean_ip,
                known_ips=known_ips,
                allowed_roots=list(def_ar) if isinstance(def_ar, list) else None,
                allowed_paths=list(def_ap) if isinstance(def_ap, list) else None,
                denied_paths=list(def_dp),
            )
            self.peers[assigned_id] = peer

        self.deduplicate_peers()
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
            if peer.token_hash and hmac.compare_digest(peer.token_hash, candidate_hash):
                peer.last_seen = time.time()
                return peer
        return None

    def get_peer(self, peer_id: str) -> Optional[PairedPeer]:
        peer = self.peers.get(peer_id)
        if peer and not peer.revoked:
            return peer
        return None

    def find_equivalent_peer_ids(self, peer_id: str) -> list[str]:
        """Return any other peer IDs (aliases or matching peers) representing the same device."""
        target = self.peers.get(peer_id)
        if target is None:
            for other in self.peers.values():
                if peer_id in other.aliases:
                    target = other
                    break
        if target is None:
            return []
        matches: list[str] = [target.peer_id] + list(target.aliases)
        for pid, other in self.peers.items():
            if pid == peer_id or pid == target.peer_id:
                continue
            if peer_id in other.aliases or pid in target.aliases:
                matches.append(pid)
            elif (
                target.hardware_id
                and other.hardware_id == target.hardware_id
                and not (
                    (target.client_type or "").lower() == "agent"
                    and (other.client_type or "").lower() == "agent"
                    and target.ecdh_public_b64
                    and other.ecdh_public_b64
                    and target.ecdh_public_b64 != other.ecdh_public_b64
                    and not _is_generic_name(target.name)
                    and not _is_generic_name(other.name)
                    and target.name.strip().lower() != other.name.strip().lower()
                )
            ):
                matches.append(pid)
        return list(dict.fromkeys(m for m in matches if m and m != peer_id))

    def enrich_peer(
        self,
        peer_id: str,
        *,
        name: Optional[str] = None,
        platform: Optional[str] = None,
        hardware_id: Optional[str] = None,
        device_model: Optional[str] = None,
        client_type: Optional[str] = None,
        device_fingerprint: Optional[str] = None,
        ip: Optional[str] = None,
    ) -> bool:
        """Persist fresh identity attributes learned during a live peer_auth handshake."""
        peer = self.peers.get(peer_id)
        if peer is None:
            return False
        changed = False
        clean_name = (name or "").strip()
        if clean_name and peer.name != clean_name:
            if not _is_generic_name(clean_name) or (
                _is_placeholder_platform_name(peer.name)
                and not _is_placeholder_platform_name(clean_name)
                and clean_name.lower() not in {"", "unknown"}
            ):
                peer.name = clean_name
                changed = True
        clean_plat = (platform or "").strip().lower()
        if (
            clean_plat
            and clean_plat not in {"unknown", "web"}
            and (not peer.platform or peer.platform.strip().lower() in {"unknown", "web"})
            and peer.platform != clean_plat
        ):
            peer.platform = clean_plat
            changed = True
        for attr, val in (
            ("hardware_id", hardware_id),
            ("device_model", device_model),
            ("client_type", client_type),
            ("device_fingerprint", device_fingerprint),
        ):
            clean = (val or "").strip()
            if clean and getattr(peer, attr) != clean:
                setattr(peer, attr, clean)
                changed = True
        clean_ip = (ip or "").strip()
        if clean_ip:
            if peer.last_ip != clean_ip:
                peer.last_ip = clean_ip
                changed = True
            if clean_ip not in peer.known_ips:
                peer.known_ips = (peer.known_ips + [clean_ip])[-16:]
                changed = True
        if changed:
            if self.deduplicate_peers():
                pass
            self._save()
        return changed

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
        return self.set_peer_access(peer_id, readonly=bool(readonly))

    def set_peer_access(
        self,
        peer_id: str,
        *,
        readonly: Any = _UNSET,
        allowed_roots: Any = _UNSET,
        allowed_paths: Any = _UNSET,
        denied_paths: Any = _UNSET,
    ) -> bool:
        peer = self.peers.get(peer_id)
        if not peer or peer.revoked:
            return False
        if readonly is not _UNSET:
            peer.readonly = bool(readonly)
        if allowed_roots is not _UNSET:
            peer.allowed_roots = (
                _normalize_str_list(allowed_roots) if isinstance(allowed_roots, list) else None
            )
        if allowed_paths is not _UNSET:
            peer.allowed_paths = (
                _normalize_str_list(allowed_paths) if isinstance(allowed_paths, list) else None
            )
        if denied_paths is not _UNSET:
            peer.denied_paths = (
                _normalize_str_list(denied_paths) if isinstance(denied_paths, list) else []
            )
        self._save()
        return True

    def list_peers(self, include_revoked: bool = False) -> list[dict]:
        return [
            p.public_dict()
            for p in self.peers.values()
            if include_revoked or not p.revoked
        ]

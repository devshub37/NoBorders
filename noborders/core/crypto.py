"""Cross-platform E2EE (ECDH P-256 + HKDF-SHA256 + AES-256-GCM) and local TLS certs."""

from __future__ import annotations

import base64
import datetime
import hashlib
import ipaddress
import json
import os
import secrets
from pathlib import Path
from typing import Any, Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.x509.oid import NameOID

_HKDF_SALT = b"noborders-salt-v1"
_HKDF_INFO = b"noborders-e2ee-v1"
_HKDF_SESSION_V2_SALT = b"noborders-session-v2"
_P256_SPKI_PREFIX = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")


def b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def generate_ecdh_keypair() -> tuple[ec.EllipticCurvePrivateKey, str]:
    """Generate a P-256 keypair and return (private_key, spki_base64)."""
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_der = priv.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv, b64e(pub_der)


def serialize_private_key_pem(priv: ec.EllipticCurvePrivateKey) -> str:
    return priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


def load_private_key_pem(pem_text: str) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(pem_text.encode("utf-8"), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError("Expected EllipticCurvePrivateKey")
    return key


def load_peer_public_key(pub_b64: str) -> ec.EllipticCurvePublicKey:
    """Load a P-256 public key from SPKI DER base64 or raw X9.63 (65-byte) base64."""
    raw = b64d(pub_b64)
    if len(raw) == 65 and raw[0] == 0x04:
        raw = _P256_SPKI_PREFIX + raw
    pub = serialization.load_der_public_key(raw)
    if not isinstance(pub, ec.EllipticCurvePublicKey):
        raise ValueError("Expected EC public key")
    return pub


def derive_shared_key(
    priv: ec.EllipticCurvePrivateKey,
    peer_pub_b64: str,
    info: bytes = _HKDF_INFO,
) -> bytes:
    """Derive a 32-byte AES-256-GCM key via ECDH P-256 + HKDF-SHA256."""
    peer_pub = load_peer_public_key(peer_pub_b64)
    shared_secret = priv.exchange(ec.ECDH(), peer_pub)
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SALT,
        info=info,
    ).derive(shared_secret)


def derive_session_key(
    static_shared_key: bytes,
    eph_private_key: ec.EllipticCurvePrivateKey,
    peer_eph_public_b64: str,
    mac_id: str,
    peer_id: str,
) -> bytes:
    """Derive a forward-secret 32-byte AES-256-GCM session key (E2EE v2)."""
    if not isinstance(static_shared_key, (bytes, bytearray)) or not static_shared_key:
        raise ValueError("static_shared_key must be non-empty bytes")
    peer_eph_pub = load_peer_public_key(peer_eph_public_b64)
    eph_secret = eph_private_key.exchange(ec.ECDH(), peer_eph_pub)
    ikm = bytes(static_shared_key) + eph_secret
    info = f"noborders-e2ee-v2:{mac_id}:{peer_id}".encode("utf-8")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SESSION_V2_SALT,
        info=info,
    ).derive(ikm)


def encrypt_bytes(key: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
    """Encrypt bytes returning nonce (12B) || ciphertext+tag."""
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext, aad)
    return nonce + ct


def decrypt_bytes(key: bytes, blob: bytes, aad: bytes = b"") -> bytes:
    """Decrypt nonce (12B) || ciphertext+tag."""
    if len(blob) < 28:
        raise ValueError("Encrypted payload too short")
    nonce, ct = blob[:12], blob[12:]
    return AESGCM(key).decrypt(nonce, ct, aad)


def encrypt_envelope(
    key: bytes,
    payload: dict[str, Any],
    aad: bytes = b"",
    *,
    version: int = 1,
    seq: Optional[int] = None,
) -> dict[str, Any]:
    """Seal a JSON-serializable object into an E2EE envelope (v1 or v2)."""
    if version not in (1, 2):
        raise ValueError(f"Unsupported E2EE envelope version: {version}")
    if version == 2 and (seq is None or isinstance(seq, bool) or not isinstance(seq, int) or seq < 1):
        raise ValueError("E2EE v2 envelope requires a positive integer seq")
    nonce = os.urandom(12)
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ct = AESGCM(key).encrypt(nonce, raw, aad)
    env: dict[str, Any] = {
        "e2ee": version,
        "nonce": b64e(nonce),
        "ct": b64e(ct),
    }
    if version == 2:
        env["seq"] = seq
    return env


def decrypt_envelope(
    key: bytes,
    envelope: dict[str, Any],
    aad: bytes = b"",
    *,
    expected_version: Optional[int] = None,
) -> dict[str, Any]:
    """Open an E2EE envelope (v1 or v2) back into a dict."""
    ver = envelope.get("e2ee")
    if isinstance(ver, bool) or ver not in (1, 2):
        raise ValueError("Invalid E2EE envelope version")
    if expected_version is not None and ver != expected_version:
        raise ValueError(f"Expected E2EE envelope version {expected_version}, got {ver}")
    nonce = b64d(envelope["nonce"])
    ct = b64d(envelope["ct"])
    raw = AESGCM(key).decrypt(nonce, ct, aad)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Envelope payload must be a JSON object")
    return data


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def _safe_dns_name(raw: str) -> Optional[x509.DNSName]:
    candidate = (raw or "").strip()
    if not candidate:
        return None
    try:
        return x509.DNSName(candidate)
    except ValueError:
        try:
            ascii_name = candidate.encode("idna").decode("ascii")
            return x509.DNSName(ascii_name)
        except Exception:
            return None


def ensure_local_tls_cert(
    cert_dir: Path,
    extra_ips: list[str] | None = None,
    hostname: str = "noborders.local",
) -> tuple[Path, Path]:
    """Create or refresh a self-signed TLS certificate for LAN/Hotspot HTTPS."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert_path = cert_dir / "lan-cert.pem"
    key_path = cert_dir / "lan-key.pem"
    san_meta = cert_dir / "lan-sans.json"

    desired_ips = sorted(set(["127.0.0.1"] + [ip for ip in (extra_ips or []) if ip]))
    desired_dns = sorted(set(["localhost", hostname, f"{hostname.split('.')[0]}.local"]))
    desired_state = {"ips": desired_ips, "dns": desired_dns}

    if cert_path.exists() and key_path.exists() and san_meta.exists():
        try:
            current = json.loads(san_meta.read_text(encoding="utf-8"))
            if current == desired_state:
                return cert_path, key_path
        except Exception:
            pass

    priv = ec.generate_private_key(ec.SECP256R1())
    common_name = (hostname or "noborders.local").strip()[:64] or "noborders.local"
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "NoBorders Local Hub"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    san_entries: list[x509.GeneralName] = []
    seen_dns: set[str] = set()
    for name in desired_dns:
        dns_obj = _safe_dns_name(name)
        if dns_obj is not None and dns_obj.value not in seen_dns:
            seen_dns.add(dns_obj.value)
            san_entries.append(dns_obj)
    for ip_str in desired_ips:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            pass

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(priv.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(priv, hashes.SHA256())
    )

    key_path.write_bytes(
        priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    san_meta.write_text(json.dumps(desired_state), encoding="utf-8")
    return cert_path, key_path


def cert_sha256_fingerprint(cert_path: Path) -> str:
    """Return lowercase hex SHA-256 fingerprint of a PEM certificate's DER bytes."""
    pem_bytes = cert_path.read_bytes()
    cert = x509.load_pem_x509_certificate(pem_bytes)
    der = cert.public_bytes(serialization.Encoding.DER)
    return hashlib.sha256(der).hexdigest()


def sign_p256(priv: ec.EllipticCurvePrivateKey, message: bytes) -> str:
    """Sign a payload with a P-256 private key and return a base64 DER signature."""
    return b64e(priv.sign(message, ec.ECDSA(hashes.SHA256())))


def verify_p256(pub_b64: str, message: bytes, sig_b64: str) -> bool:
    """Verify a P-256 ECDSA-SHA256 signature (ASN.1 DER or 64-byte IEEE P1363) against SPKI or raw X9.63 base64 public key."""
    if not pub_b64 or not sig_b64:
        return False
    try:
        pub = load_peer_public_key(pub_b64)
        sig = b64d(sig_b64)
        try:
            pub.verify(sig, message, ec.ECDSA(hashes.SHA256()))
            return True
        except Exception:
            if len(sig) == 64:
                r = int.from_bytes(sig[:32], "big")
                s = int.from_bytes(sig[32:], "big")
                der_sig = encode_dss_signature(r, s)
                pub.verify(der_sig, message, ec.ECDSA(hashes.SHA256()))
                return True
            return False
    except Exception:
        return False

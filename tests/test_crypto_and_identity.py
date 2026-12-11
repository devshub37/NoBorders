"""Tests for E2EE cryptography, device identity, pairing challenges, and TLS cert generation."""

from pathlib import Path

import pytest

from noborders.core.crypto import (
    b64d,
    b64e,
    decrypt_envelope,
    derive_shared_key,
    encrypt_envelope,
    ensure_local_tls_cert,
    generate_ecdh_keypair,
)
from noborders.core.identity import DeviceIdentity, PairStore


def test_ecdh_hkdf_aesgcm_roundtrip_and_tamper_rejection():
    mac_priv, mac_pub = generate_ecdh_keypair()
    phone_priv, phone_pub = generate_ecdh_keypair()

    k_mac = derive_shared_key(mac_priv, phone_pub)
    k_phone = derive_shared_key(phone_priv, mac_pub)
    assert k_mac == k_phone
    assert len(k_mac) == 32

    spki_raw = b64d(phone_pub)
    x963_b64 = b64e(spki_raw[-65:])
    assert derive_shared_key(mac_priv, x963_b64) == k_mac

    payload = {"type": "req", "method": "fs.list", "params": {"path": "internal/DCIM"}}
    env = encrypt_envelope(k_mac, payload)
    assert env["e2ee"] == 1
    assert decrypt_envelope(k_phone, env) == payload

    bad_env = dict(env, ct=b64e(b"tampered" + b64d(env["ct"])[8:]))
    with pytest.raises(Exception):
        decrypt_envelope(k_phone, bad_env)


def test_pairing_lifecycle_lockout_and_revocation(tmp_path: Path):
    ident = DeviceIdentity.load_or_create(tmp_path, "TestMac", "macos")
    store = PairStore(tmp_path, ident)

    ch = store.create_pairing_challenge(ttl_seconds=120)
    assert len(ch.pin) == 6 and ch.pin.isdigit()

    for _ in range(5):
        with pytest.raises(ValueError):
            store.complete_pairing(pin="000000", peer_name="Attacker")

    with pytest.raises(ValueError):
        store.complete_pairing(pin=ch.pin, peer_name="Late")

    ch2 = store.create_pairing_challenge(ttl_seconds=120)
    _, phone_pub = generate_ecdh_keypair()
    peer, token = store.complete_pairing(
        pin=ch2.pin,
        peer_id="phone_1",
        peer_name="Pixel",
        peer_platform="android",
        peer_ecdh_public_b64=phone_pub,
    )
    assert peer.peer_id == "phone_1"
    assert peer.shared_key() is not None
    assert store.verify_token(token) is not None

    with pytest.raises(ValueError):
        store.complete_pairing(pin=ch2.pin, peer_name="Replay")

    assert store.revoke_peer("phone_1") is True
    assert store.verify_token(token) is None


def test_local_tls_cert_creation(tmp_path: Path):
    cert, key = ensure_local_tls_cert(tmp_path, extra_ips=["192.168.1.42", "172.20.10.2"])
    assert cert.exists() and key.exists()
    mtime1 = cert.stat().st_mtime_ns
    cert2, _ = ensure_local_tls_cert(tmp_path, extra_ips=["192.168.1.42", "172.20.10.2"])
    assert cert2.stat().st_mtime_ns == mtime1

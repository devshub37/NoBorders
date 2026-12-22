"""Tests for E2EE cryptography, device identity, pairing challenges, and TLS cert generation."""

from pathlib import Path

import pytest

from noborders.core.crypto import (
    b64d,
    b64e,
    cert_sha256_fingerprint,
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
    fp = cert_sha256_fingerprint(cert)
    assert len(fp) == 64 and all(c in "0123456789abcdef" for c in fp)
    mtime1 = cert.stat().st_mtime_ns
    cert2, _ = ensure_local_tls_cert(tmp_path, extra_ips=["192.168.1.42", "172.20.10.2"])
    assert cert2.stat().st_mtime_ns == mtime1
    assert cert_sha256_fingerprint(cert2) == fp


def test_peer_readonly_persistence(tmp_path: Path):
    ident = DeviceIdentity.load_or_create(tmp_path, "TestMac", "macos")
    store = PairStore(tmp_path, ident)
    ch = store.create_pairing_challenge(ttl_seconds=120)
    _, phone_pub = generate_ecdh_keypair()
    peer, _ = store.complete_pairing(
        pin=ch.pin,
        peer_id="ro_phone",
        peer_name="Reader",
        peer_platform="ios",
        peer_ecdh_public_b64=phone_pub,
    )
    assert peer.readonly is True
    assert peer.public_dict()["readonly"] is True

    assert store.set_peer_readonly("ro_phone", False) is True
    assert store.set_peer_readonly("ro_phone", True) is True
    assert store.set_peer_readonly("missing_peer", True) is False

    reloaded = PairStore(tmp_path, ident)
    loaded_peer = reloaded.get_peer("ro_phone")
    assert loaded_peer is not None and loaded_peer.readonly is True
    assert loaded_peer.public_dict()["readonly"] is True


def test_peer_deduplication_backup_recovery_and_access_policy(tmp_path: Path):
    import json

    ident = DeviceIdentity.load_or_create(tmp_path, "TestMac", "macos")
    store = PairStore(tmp_path, ident)
    _, pub_a = generate_ecdh_keypair()
    _, pub_b = generate_ecdh_keypair()

    # Initial pairing sets custom name, readonly, and ACL
    ch1 = store.create_pairing_challenge(ttl_seconds=120)
    peer1, tok1 = store.complete_pairing(
        pin=ch1.pin,
        peer_id="old_id_1",
        peer_name="Subham's Pixel 9",
        peer_platform="android",
        peer_ecdh_public_b64=pub_a,
        hardware_id="hw_pixel_9_abc",
        device_model="Google Pixel 9",
        client_type="native",
    )
    created_orig = peer1.created_at
    assert store.set_peer_access(
        "old_id_1",
        readonly=True,
        allowed_roots=["docs"],
        allowed_paths=None,
        denied_paths=["docs/secret.txt"],
    ) is True

    # Re-pairing same hardware_id with generic name and new peer_id merges in-place (no copy!)
    ch2 = store.create_pairing_challenge(ttl_seconds=120)
    peer2, tok2 = store.complete_pairing(
        pin=ch2.pin,
        peer_id="new_id_2",
        peer_name="Android Phone",
        peer_platform="android",
        peer_ecdh_public_b64=pub_b,
        hardware_id="hw_pixel_9_abc",
        client_type="native",
    )
    assert len(store.list_peers()) == 1
    assert peer2.peer_id == "old_id_1"
    assert "new_id_2" in peer2.aliases
    assert peer2.name == "Subham's Pixel 9"
    assert peer2.created_at == created_orig
    assert peer2.readonly is True
    assert peer2.allowed_roots == ["docs"]
    assert peer2.denied_paths == ["docs/secret.txt"]
    assert store.verify_token(tok2) is not None
    assert store.find_equivalent_peer_ids("new_id_2") == ["old_id_1"]
    assert store.find_equivalent_peer_ids("old_id_1") == ["new_id_2"]

    # Distinct hardware_id MUST NOT merge even if name/platform match
    ch3 = store.create_pairing_challenge(ttl_seconds=120)
    store.complete_pairing(
        pin=ch3.pin,
        peer_id="other_pixel",
        peer_name="Subham's Pixel 9",
        peer_platform="android",
        hardware_id="hw_different_xyz",
        client_type="native",
    )
    assert len(store.list_peers()) == 2

    # Same (device_fingerprint, platform, client_type) without conflicting hardware_id merges
    ch4 = store.create_pairing_challenge(ttl_seconds=120)
    w1, _ = store.complete_pairing(
        pin=ch4.pin,
        peer_id="web_1",
        peer_name="iPhone Safari",
        peer_platform="ios",
        client_type="web",
        device_fingerprint="fp_12345678",
    )
    ch5 = store.create_pairing_challenge(ttl_seconds=120)
    w2, _ = store.complete_pairing(
        pin=ch5.pin,
        peer_id="web_2",
        peer_name="iPhone",
        peer_platform="ios",
        client_type="web",
        device_fingerprint="fp_12345678",
    )
    assert w2.peer_id == w1.peer_id
    assert len(store.list_peers()) == 3

    # Default access policy persists across reloads
    saved_def = store.set_default_access_policy(
        allowed_roots=["docs"], allowed_paths=None, denied_paths=["docs/private"]
    )
    assert saved_def == {"readonly": True, "allowed_roots": ["docs"], "allowed_paths": None, "denied_paths": ["docs/private"]}

    # Corrupt primary peers.json -> recovers cleanly from peers.json.bak
    peers_file = tmp_path / "peers.json"
    bak_file = tmp_path / "peers.json.bak"
    assert bak_file.exists()
    peers_file.write_text("{corrupt json", encoding="utf-8")
    recovered = PairStore(tmp_path, ident)
    assert len(recovered.list_peers()) >= 2
    assert recovered.default_access_policy == saved_def

    # Inject duplicate raw records sharing hardware_id -> deduplicate_peers merges on load
    raw_items = [dict(p) | {"auth_token_hash": "h1"} for p in recovered.list_peers()]
    dup = dict(raw_items[0])
    dup["peer_id"] = "dup_injected"
    dup["auth_token_hash"] = "h2"
    raw_items.append(dup)
    peers_file.write_text(json.dumps(raw_items), encoding="utf-8")
    migrated = PairStore(tmp_path, ident)
    assert len(migrated.list_peers()) == len(raw_items) - 1
    assert migrated.get_peer("old_id_1") is not None

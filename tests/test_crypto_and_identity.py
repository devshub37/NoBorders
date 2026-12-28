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
    derive_session_key,
    sign_p256,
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

    # Unicode punctuation in macOS computer names (e.g. Runner’s Mac) must not break TLS cert generation.
    uni_dir = tmp_path / "unicode_host"
    uni_cert, uni_key = ensure_local_tls_cert(uni_dir, extra_ips=["127.0.0.1"], hostname="Runner’s Mac.local")
    assert uni_cert.exists() and uni_key.exists()
    assert len(cert_sha256_fingerprint(uni_cert)) == 64

    # Hostnames > 64 chars (e.g. CI runner hostnames) must not violate X.509 CN max length (64).
    long_dir = tmp_path / "long_host"
    long_host = "r" * 62 + ".local"
    long_cert, long_key = ensure_local_tls_cert(long_dir, extra_ips=["127.0.0.1"], hostname=long_host)
    assert long_cert.exists() and long_key.exists()
    assert len(cert_sha256_fingerprint(long_cert)) == 64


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
    import time

    ident = DeviceIdentity.load_or_create(tmp_path, "TestMac", "macos")
    store = PairStore(tmp_path, ident)
    priv_a, pub_a = generate_ecdh_keypair()
    _, pub_b = generate_ecdh_keypair()
    _, pub_c = generate_ecdh_keypair()
    _, pub_d = generate_ecdh_keypair()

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

    # Re-pairing same hardware_id with a new key but WITHOUT valid PoP must NOT
    # hijack the existing peer: fresh random id, no hardware_id attachment, default policy.
    ch2 = store.create_pairing_challenge(ttl_seconds=120)
    peer_unverified, _ = store.complete_pairing(
        pin=ch2.pin,
        peer_id="new_id_2",
        peer_name="Android Phone",
        peer_platform="android",
        peer_ecdh_public_b64=pub_b,
        hardware_id="hw_pixel_9_abc",
        client_type="native",
    )
    assert len(store.list_peers()) == 2
    assert peer_unverified.peer_id not in {"old_id_1", "new_id_2"}
    assert len(peer_unverified.peer_id) == 16
    assert peer_unverified.hardware_id is None
    assert peer_unverified.readonly is True
    assert peer_unverified.allowed_roots is None
    old_after_failed_pop = store.get_peer("old_id_1")
    assert old_after_failed_pop is not None
    assert old_after_failed_pop.ecdh_public_b64 == pub_a
    assert old_after_failed_pop.allowed_roots == ["docs"]
    assert old_after_failed_pop.denied_paths == ["docs/secret.txt"]

    # Valid PoP signed by the old key merges in-place preserving peer_id, created_at & policy
    ch3 = store.create_pairing_challenge(ttl_seconds=120)
    pop_ts = int(time.time())
    pop_msg = f"noborders-pair-pop-v1:{ch3.pin}:{pub_c}:{pop_ts}".encode("utf-8")
    pop_sig = sign_p256(priv_a, pop_msg)
    peer3, tok3 = store.complete_pairing(
        pin=ch3.pin,
        peer_id="new_id_3",
        peer_name="Android Phone",
        peer_platform="android",
        peer_ecdh_public_b64=pub_c,
        hardware_id="hw_pixel_9_abc",
        client_type="native",
        pop_sig_b64=pop_sig,
        pop_ts=pop_ts,
    )
    assert len(store.list_peers()) == 2
    assert peer3.peer_id == "old_id_1"
    assert "new_id_3" in peer3.aliases
    assert peer3.name == "Subham's Pixel 9"
    assert peer3.created_at == created_orig
    assert peer3.readonly is True
    assert peer3.allowed_roots == ["docs"]
    assert peer3.denied_paths == ["docs/secret.txt"]
    assert peer3.ecdh_public_b64 == pub_c
    assert store.verify_token(tok3) is not None
    assert store.verify_token(tok1) is None
    assert store.find_equivalent_peer_ids("new_id_3") == ["old_id_1"] or "old_id_1" in store.find_equivalent_peer_ids("new_id_3")

    # Stale PoP timestamp is rejected and cannot merge into the old peer either
    ch3b = store.create_pairing_challenge(ttl_seconds=120)
    stale_ts = int(time.time()) - 301
    stale_sig = sign_p256(
        priv_a,
        f"noborders-pair-pop-v1:{ch3b.pin}:{pub_d}:{stale_ts}".encode("utf-8"),
    )
    stale_peer, _ = store.complete_pairing(
        pin=ch3b.pin,
        peer_id="stale_attempt",
        peer_name="Android Phone",
        peer_platform="android",
        peer_ecdh_public_b64=pub_d,
        hardware_id="hw_pixel_9_abc",
        client_type="native",
        pop_sig_b64=stale_sig,
        pop_ts=stale_ts,
    )
    assert stale_peer.peer_id != "old_id_1"
    assert stale_peer.peer_id != "stale_attempt"
    assert stale_peer.hardware_id is None
    assert stale_peer.allowed_roots is None
    assert len(store.list_peers()) == 3

    # Distinct hardware_id MUST NOT merge even if name/platform match
    ch4 = store.create_pairing_challenge(ttl_seconds=120)
    store.complete_pairing(
        pin=ch4.pin,
        peer_id="other_pixel",
        peer_name="Subham's Pixel 9",
        peer_platform="android",
        hardware_id="hw_different_xyz",
        client_type="native",
    )
    assert len(store.list_peers()) == 4

    # Same (device_fingerprint, platform, client_type) without conflicting hardware_id merges
    ch5 = store.create_pairing_challenge(ttl_seconds=120)
    w1, _ = store.complete_pairing(
        pin=ch5.pin,
        peer_id="web_1",
        peer_name="iPhone Safari",
        peer_platform="ios",
        client_type="web",
        device_fingerprint="fp_12345678",
    )
    ch6 = store.create_pairing_challenge(ttl_seconds=120)
    w2, _ = store.complete_pairing(
        pin=ch6.pin,
        peer_id="web_2",
        peer_name="iPhone",
        peer_platform="ios",
        client_type="web",
        device_fingerprint="fp_12345678",
    )
    assert w2.peer_id == w1.peer_id
    assert len(store.list_peers()) == 5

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
    raw_records = json.loads(bak_file.read_text(encoding="utf-8"))
    dup = dict(raw_records["old_id_1"])
    dup["peer_id"] = "dup_injected"
    dup["token_hash"] = "h_dup"
    dup["last_seen"] = float(dup.get("last_seen", 0)) - 5.0
    raw_records["dup_injected"] = dup
    peers_file.write_text(json.dumps(raw_records), encoding="utf-8")
    migrated = PairStore(tmp_path, ident)
    assert len(migrated.list_peers()) == len(raw_records) - 1
    assert migrated.get_peer("old_id_1") is not None
    assert migrated.get_peer("dup_injected") is None

    # deduplicate_peers refuses to merge entries with mismatched ecdh_public_b64
    mismatched_records = json.loads(peers_file.read_text(encoding="utf-8"))
    base = dict(mismatched_records["old_id_1"])
    clash = dict(base)
    clash["peer_id"] = "clash_mismatch"
    clash["token_hash"] = "h_clash"
    clash["ecdh_public_b64"] = pub_b if base.get("ecdh_public_b64") != pub_b else pub_a
    clash["last_seen"] = float(base.get("last_seen", 0)) - 5.0
    mismatched_records["clash_mismatch"] = clash
    peers_file.write_text(json.dumps(mismatched_records), encoding="utf-8")
    after_mismatch = PairStore(tmp_path, ident)
    assert len(after_mismatch.list_peers()) == len(mismatched_records)
    assert after_mismatch.get_peer("clash_mismatch") is not None


def test_e2ee_v2_session_key_and_envelope():
    mac_priv, mac_pub = generate_ecdh_keypair()
    phone_priv, phone_pub = generate_ecdh_keypair()
    static_key = derive_shared_key(mac_priv, phone_pub)
    assert static_key == derive_shared_key(phone_priv, mac_pub)
    mac_eph_priv, mac_eph_pub = generate_ecdh_keypair()
    phone_eph_priv, phone_eph_pub = generate_ecdh_keypair()
    k_mac = derive_session_key(static_key, mac_eph_priv, phone_eph_pub, "mac1", "peer1")
    k_phone = derive_session_key(static_key, phone_eph_priv, mac_eph_pub, "mac1", "peer1")
    assert k_mac == k_phone
    assert len(k_mac) == 32
    assert k_mac != static_key

    aad = b"noborders-rpc-v2:h2p:1"
    env = encrypt_envelope(k_mac, {"type": "notify", "method": "x"}, aad=aad, version=2, seq=1)
    assert env["e2ee"] == 2 and env["seq"] == 1
    assert decrypt_envelope(k_phone, env, aad=aad, expected_version=2) == {"type": "notify", "method": "x"}
    with pytest.raises(Exception):
        decrypt_envelope(k_phone, env, aad=b"noborders-rpc-v2:p2h:1", expected_version=2)

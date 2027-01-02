"""Regression tests for security, reliability, and performance hardening contracts."""

from __future__ import annotations

import asyncio
import json
import shlex
from pathlib import Path

import aiohttp
import pytest

from noborders.core.config import MacConfig, RelayConfig, RootSpec
from noborders.core.crypto import (
    derive_session_key,
    generate_ecdh_keypair,
)
from noborders.core.logging_setup import read_log_tail, scrub_secrets
from noborders.core.ratelimit import SlidingWindowRateLimiter
from noborders.core.rpc import RpcPeer
from noborders.core.storage import LocalStorageProvider
from noborders.core.updater import (
    download_verified_asset,
    stage_windows_update,
    validate_github_release_url,
)
from noborders.hub.server import MacHubServer
from noborders.hub.webdav import WebDAVBridge
from noborders.relay.relay_server import (
    FRAME_HTTP_REQ_CHUNK,
    FRAME_HTTP_RES_CHUNK,
    RelayServer,
    decode_http_chunk_frame,
    encode_http_chunk_frame,
)


def _make_hub(tmp_path: Path, **overrides) -> MacHubServer:
    root_dir = tmp_path / "shared"
    root_dir.mkdir(parents=True, exist_ok=True)
    (root_dir / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (root_dir / "icon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    (root_dir / "note.txt").write_text("hello world", encoding="utf-8")

    cfg = MacConfig(
        host="127.0.0.1",
        port=0,
        tls_port=0,
        discovery_port=0,
        webdav_port=0,
        enable_tls=False,
        enable_webdav=False,
        enable_bonjour=False,
        enable_clipboard_sync=False,
        auto_mount_finder=False,
        state_dir=tmp_path / "state",
        roots=[RootSpec(id="shared", name="Shared", path=root_dir)],
        **overrides,
    )
    return MacHubServer(cfg)


async def _admin_headers(session: aiohttp.ClientSession, base: str) -> dict[str, str]:
    async with session.get(f"{base}/api/local/bootstrap") as r:
        assert r.status == 200
        tok = (await r.json())["token"]
    return {"Authorization": f"Bearer {tok}"}


async def _pair_peer(
    session: aiohttp.ClientSession,
    base: str,
    hub: MacHubServer,
    *,
    name: str = "TestPhone",
    device_id: str = "phone_1",
    with_ecdh: bool = True,
):
    ch = hub.pair_store.create_pairing_challenge(ttl_seconds=300)
    hub._active_challenge = ch
    priv, pub_b64 = generate_ecdh_keypair() if with_ecdh else (None, None)
    body = {
        "pin": ch.pin,
        "device_id": device_id,
        "device_name": name,
        "platform": "android",
        "client_type": "native",
    }
    if pub_b64:
        body["ecdh_public_b64"] = pub_b64
    async with session.post(f"{base}/api/pair/complete", json=body) as r:
        assert r.status == 200, await r.text()
        data = await r.json()
    return data, priv, pub_b64


async def test_termux_script_validation_and_quoting(tmp_path: Path):
    hub = _make_hub(tmp_path)
    hub.config.public_relay_url = "https://relay.example.com/a'b$(whoami)"
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            # Shell injection in PIN is rejected
            async with session.get(f"{base}/setup/termux.sh?pin=123456%22%3Btouch%20%2Ftmp%2Fpwn") as r:
                assert r.status == 400
            async with session.get(f"{base}/setup/termux.sh?pin=12345") as r:
                assert r.status == 400

            # Invalid Host header is rejected
            async with session.get(
                f"{base}/setup/termux.sh?pin=123456",
                headers={"Host": "evil.com;id"},
            ) as r:
                assert r.status == 400

            # Valid PIN and quirky relay URL are safely shell-quoted
            async with session.get(f"{base}/setup/termux.sh?pin=123456") as r:
                assert r.status == 200
                text = await r.text()
                assert 'PIN="123456"' in text
                assert f"--relay {shlex.quote(hub.config.public_relay_url)}" in text
    finally:
        await hub.stop()


async def test_security_headers_and_active_mime_sandbox(tmp_path: Path):
    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            headers = await _admin_headers(session, base)

            # Global baseline Hub security headers
            async with session.get(f"{base}/api/health") as r:
                assert r.status == 200
                assert r.headers.get("X-Content-Type-Options") == "nosniff"
                assert r.headers.get("X-Frame-Options") == "SAMEORIGIN"
                assert "default-src 'self'" in (r.headers.get("Content-Security-Policy") or "")

            # HTML and SVG force attachment + sandbox CSP even with download=0
            for fname in ("page.html", "icon.svg"):
                async with session.get(
                    f"{base}/api/mac/fs/download?path=shared/{fname}&download=0",
                    headers=headers,
                ) as r:
                    assert r.status == 200
                    assert r.headers.get("Content-Disposition", "").startswith("attachment;")
                    assert r.headers.get("Content-Security-Policy") == "sandbox"

            # Safe text file may still be served inline
            async with session.get(
                f"{base}/api/mac/fs/download?path=shared/note.txt&download=0",
                headers=headers,
            ) as r:
                assert r.status == 200
                assert r.headers.get("Content-Disposition", "").startswith("inline;")
    finally:
        await hub.stop()


async def test_scoped_media_tokens_and_query_bearer_rejection(tmp_path: Path):
    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            headers = await _admin_headers(session, base)
            raw_admin_tok = headers["Authorization"].split(" ", 1)[1]

            # Raw ?token= rejected on media routes
            async with session.get(
                f"{base}/api/mac/fs/download?path=shared/note.txt&token={raw_admin_tok}"
            ) as r:
                assert r.status == 401
                assert (await r.json())["error"] == "bearer_query_forbidden"

            # Mint scoped media token
            async with session.post(
                f"{base}/api/media/token",
                headers=headers,
                json={"side": "mac", "path": "shared/note.txt", "ttl_seconds": 60},
            ) as r:
                assert r.status == 200
                mtok = (await r.json())["media_token"]
                assert mtok.startswith("m1.")

            # Works for the scoped path
            async with session.get(
                f"{base}/api/mac/fs/download?path=shared/note.txt&media_token={mtok}"
            ) as r:
                assert r.status == 200
                assert (await r.text()) == "hello world"

            # Rejected for a different file path
            async with session.get(
                f"{base}/api/mac/fs/download?path=shared/page.html&media_token={mtok}"
            ) as r:
                assert r.status == 401

            # Rejected on non-media endpoints
            async with session.get(f"{base}/api/peers?media_token={mtok}") as r:
                assert r.status == 403
    finally:
        await hub.stop()


async def test_e2ee_downgrade_and_plaintext_rejection(tmp_path: Path):
    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            pair_data, _, _ = await _pair_peer(session, base, hub, device_id="peer_e2ee")

            # Attempting e2ee=False on paired native peer must fail
            async with session.ws_connect(f"{base}/ws/peer") as ws:
                await ws.send_json(
                    {
                        "type": "peer_auth",
                        "token": pair_data["auth_token"],
                        "e2ee": False,
                        "device_info": {"client_type": "native"},
                    }
                )
                msg = await ws.receive_json()
                assert msg["type"] == "peer_auth_error"
                assert msg["error"] == "e2ee_required"

            # RpcPeer rejects plaintext frames when e2ee_key is configured
            sent: list[str] = []

            async def _send(s: str) -> None:
                sent.append(s)

            priv_a, _ = generate_ecdh_keypair()
            priv_b, pub_b = generate_ecdh_keypair()
            static_key = bytes([0x11] * 32)
            sess_key = derive_session_key(static_key, priv_a, pub_b, "mac1", "peer1")
            rpc = RpcPeer(_send, e2ee_key=sess_key, peer_id="peer1", e2ee_version=2, send_dir="h2p", recv_dir="p2h")
            with pytest.raises(ValueError, match="E2EE v2"):
                await rpc.handle_raw(json.dumps({"type": "notify", "method": "ping"}))
            _ = priv_b
    finally:
        await hub.stop()


async def test_clipboard_admin_only_spoof_prevention_and_size_limit(tmp_path: Path):
    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            pair_data, _, _ = await _pair_peer(session, base, hub, name="RealPhone", device_id="real_id")
            peer_headers = {"Authorization": f"Bearer {pair_data['auth_token']}"}

            # Peer cannot mutate host clipboard settings
            async with session.post(
                f"{base}/api/clipboard/settings",
                headers=peer_headers,
                json={"auto_sync": False},
            ) as r:
                assert r.status == 403

            # Spoofed source_id/source_name are overwritten with authenticated principal
            async with session.post(
                f"{base}/api/clipboard",
                headers=peer_headers,
                json={"text": "hi", "source_id": "spoofed", "source_name": "AdminMac"},
            ) as r:
                assert r.status == 200
                entry = (await r.json())["entry"]
                assert entry["source_id"] == "real_id"
                assert entry["source_name"] == "RealPhone"

            # Multi-chunk legitimate clipboard text succeeds without truncation
            large_valid = "a" * 300_000
            async with session.post(
                f"{base}/api/clipboard",
                headers=peer_headers,
                json={"text": large_valid},
            ) as r:
                assert r.status == 200
                assert len((await r.json())["entry"]["text"]) == 300_000

            # Oversized clipboard text returns 413
            async with session.post(
                f"{base}/api/clipboard",
                headers=peer_headers,
                json={"text": "x" * 2_000_001},
            ) as r:
                assert r.status == 413
    finally:
        await hub.stop()


def test_rate_limiter_per_key_and_global():
    lim = SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0, max_keys=10, global_max_requests=3)
    assert lim.allow("ip1", now=0.0) == (True, 0)
    assert lim.allow("ip1", now=1.0) == (True, 0)
    ok, retry = lim.allow("ip1", now=2.0)
    assert not ok and retry >= 1
    assert lim.allow("ip2", now=3.0) == (True, 0)
    # Global ceiling (3) hit even for fresh key
    ok, retry = lim.allow("ip3", now=4.0)
    assert not ok and retry >= 1
    # After window expires, requests allowed again
    assert lim.allow("ip3", now=61.0) == (True, 0)


async def test_pair_rate_limit_429(tmp_path: Path):
    hub = _make_hub(tmp_path)
    hub.pair_rate_limiter = SlidingWindowRateLimiter(max_requests=1, window_seconds=60.0)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{base}/api/pair/complete", json={"pin": "000000"}) as r1:
                assert r1.status == 403
            async with session.post(f"{base}/api/pair/complete", json={"pin": "000000"}) as r2:
                assert r2.status == 429
                assert int(r2.headers.get("Retry-After", "0")) >= 1
    finally:
        await hub.stop()


async def test_updater_fail_closed_and_atomic_windows_script(tmp_path: Path):
    # Fail-closed when sha256 is missing
    with pytest.raises(ValueError, match="SHA-256"):
        await download_verified_asset(
            "https://github.com/devshub37/NoBorders/releases/download/v0.5.2/NoBorders.apk",
            tmp_path / "out.apk",
            expected_sha256=None,
        )

    # Reject non-GitHub URLs
    with pytest.raises(ValueError):
        validate_github_release_url("https://evil.example.com/devshub37/NoBorders/releases/download/v1/NoBorders.apk")
    assert validate_github_release_url(
        "https://github.com/devshub37/NoBorders/releases/download/v0.5.2/NoBorders.apk"
    )

    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            headers = await _admin_headers(session, base)
            async with session.post(
                f"{base}/api/app/update/download",
                headers=headers,
                json={"url": "https://github.com/devshub37/NoBorders/releases/download/v0.5.2/NoBorders.apk"},
            ) as r:
                assert r.status == 400
            async with session.post(
                f"{base}/api/app/update/download",
                headers=headers,
                json={
                    "url": "https://evil.example.com/NoBorders.apk",
                    "sha256": "a" * 64,
                },
            ) as r:
                assert r.status == 403
    finally:
        await hub.stop()

    # Atomic Windows update script uses .new.$PID / .bak.$PID swap + rollback
    import zipfile

    zip_path = tmp_path / "win.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("NoBorders/NoBorders.exe", b"new-exe")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    script_path = stage_windows_update(
        zip_path,
        app_dir=app_dir,
        target_exe=app_dir / "NoBorders.exe",
        pid=99999,
        state_dir=tmp_path / "upd_state",
    )
    ps_body = script_path.read_text(encoding="utf-8")
    assert '$NewDir = "$AppDir.new.$PID"' in ps_body
    assert '$BakDir = "$AppDir.bak.$PID"' in ps_body
    assert "Move-Item -LiteralPath $AppDir -Destination $BakDir" in ps_body
    assert "Move-Item -LiteralPath $BakDir -Destination $AppDir" in ps_body


async def test_webdav_security_eviction_and_disconnect_safety(tmp_path: Path):
    root_dir = tmp_path / "dav_root"
    root_dir.mkdir()
    (root_dir / "hello.txt").write_text("abc", encoding="utf-8")
    storage = LocalStorageProvider([RootSpec(id="shared", name="Shared", path=root_dir)])

    bridge = WebDAVBridge(
        mac_storage=storage,
        get_peer=lambda _pid: None,
        list_peers=lambda: [],
        auth_token="secret-dav",
    )
    app = aiohttp.web.Application()
    app.router.add_route("*", "/{tail:.*}", bridge.handle)
    runner = aiohttp.web.AppRunner(app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession() as session:
            # Origin header rejected (CSRF / browser access)
            async with session.options(f"{base}/webdav/", headers={"Origin": "https://evil.example"}) as r:
                assert r.status == 403

            # Non-loopback Host rejected (DNS rebinding)
            async with session.options(f"{base}/webdav/", headers={"Host": "attacker.example:8769"}) as r:
                assert r.status == 403

            # Missing / wrong bearer token rejected when auth_token is set
            async with session.options(f"{base}/webdav/") as r:
                assert r.status == 401

            # Valid loopback + Bearer works
            async with session.options(
                f"{base}/webdav/",
                headers={"Authorization": "Bearer secret-dav"},
            ) as r:
                assert r.status == 200

            # Disconnected peer PROPFIND returns 404 (not AttributeError 500)
            async with session.request(
                "PROPFIND",
                f"{base}/webdav/ghost_peer/",
                headers={"Authorization": "Bearer secret-dav", "Depth": "1"},
            ) as r:
                assert r.status == 404
    finally:
        await runner.cleanup()

    # Eviction caps hold
    for i in range(WebDAVBridge._MAX_LOCKS + 5):
        bridge._evict_stale_locks()
        bridge._locks[f"tok-{i}"] = type("L", (), {"created_at": 1e12})()
    bridge._evict_stale_locks()
    assert len(bridge._locks) <= WebDAVBridge._MAX_LOCKS

    for i in range(WebDAVBridge._MAX_META_FILES + 5):
        bridge._store_meta_file(f"k-{i}", b"x")
    assert len(bridge._meta_files) <= WebDAVBridge._MAX_META_FILES


async def test_relay_binary_frames_security_headers_and_auth_token(tmp_path: Path):
    # Binary frame roundtrip
    raw = b"\x00\x01binary-payload\xff"
    frame = encode_http_chunk_frame(FRAME_HTTP_RES_CHUNK, "req123", raw)
    assert decode_http_chunk_frame(frame) == (FRAME_HTTP_RES_CHUNK, "req123", raw)
    assert encode_http_chunk_frame(FRAME_HTTP_REQ_CHUNK, "a", b"")[0] == FRAME_HTTP_REQ_CHUNK

    relay = RelayServer(
        RelayConfig(host="127.0.0.1", port=0, state_dir=tmp_path / "relay", auth_token="relay-secret")
    )
    await relay.start()
    relay_base = f"http://127.0.0.1:{relay.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            # Relay native route carries DENY + hashed CSP
            async with session.get(f"{relay_base}/") as r:
                assert r.status == 200
                assert r.headers.get("X-Content-Type-Options") == "nosniff"
                assert r.headers.get("X-Frame-Options") == "DENY"
                assert "'sha256-" in (r.headers.get("Content-Security-Policy") or "")

            # Mac WS with wrong bearer header is rejected immediately
            async with session.ws_connect(
                f"{relay_base}/ws/relay",
                headers={"Authorization": "Bearer wrong-secret"},
            ) as ws:
                msg = await ws.receive()
                assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED) or ws.close_code == 4001

            # Mac WS without auth_token is rejected on mac_register
            async with session.ws_connect(f"{relay_base}/ws/relay") as ws:
                chal = await ws.receive_json()
                assert chal["type"] == "relay_challenge"
                await ws.send_json({"type": "mac_register", "device_id": "testmac1", "ecdh_public_b64": "x", "ts": 1})
                msg = await ws.receive()
                assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED) or ws.close_code == 4001

        # Connect a Hub with the matching relay_auth_token and verify Hub headers survive tunneling
        hub = _make_hub(tmp_path / "hub", relay_url=relay_base, relay_auth_token="relay-secret")
        await hub.start()
        try:
            for _ in range(40):
                if hub.relay_client and hub.relay_client.connected:
                    break
                await asyncio.sleep(0.05)
            assert hub.relay_client and hub.relay_client.connected

            async with aiohttp.ClientSession() as session:
                async with session.get(f"{relay_base}/r/{hub.identity.device_id}/api/health") as r:
                    assert r.status == 200
                    # Hub's SAMEORIGIN header must NOT be overwritten by Relay's DENY
                    assert r.headers.get("X-Frame-Options") == "SAMEORIGIN"
                    assert "default-src 'self'" in (r.headers.get("Content-Security-Policy") or "")
        finally:
            await hub.stop()
    finally:
        await relay.stop()


async def test_stream_upload_rejects_oversized_body(tmp_path: Path):
    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            pair_data, _, _ = await _pair_peer(session, base, hub, device_id="stream_peer")
            from noborders.hub.server import _PendingStream

            hub._pending_streams["s1"] = _PendingStream(
                peer_id=pair_data["peer"]["peer_id"],
                queue=asyncio.Queue(maxsize=4),
                expected_bytes=4,
            )
            async with session.post(
                f"{base}/api/stream/s1",
                headers={"Authorization": f"Bearer {pair_data['auth_token']}"},
                data=b"0123456789",
            ) as r:
                assert r.status == 400
                assert (await r.json())["error"] == "size_mismatch"
    finally:
        await hub.stop()


async def test_default_permanent_delete_false_and_diagnostics_redaction(tmp_path: Path):
    cfg_default = MacConfig()
    assert cfg_default.allow_permanent_delete is False

    hub = _make_hub(tmp_path)
    log_dir = hub.config.state_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "hub.log").write_text(
        "INFO ok\n"
        "WARN Authorization: Bearer supersecretvalue12345\n"
        "WARN url=?media_token=m1.abcdef12.ghijklmn\n"
        "DEBUG {\"auth_token\":\"leak_me\"}\n",
        encoding="utf-8",
    )
    scrubbed = read_log_tail(name="hub", state_dir=hub.config.state_dir, max_lines=10)
    assert "supersecretvalue12345" not in scrubbed
    assert "leak_me" not in scrubbed
    assert "ghijklmn" not in scrubbed
    assert "[REDACTED]" in scrub_secrets("Bearer mysecrettoken999")

    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            admin_h = await _admin_headers(session, base)
            admin_tok = admin_h["Authorization"].split(" ", 1)[1]
            pair_data, _, _ = await _pair_peer(session, base, hub, device_id="diag_peer")
            peer_h = {"Authorization": f"Bearer {pair_data['auth_token']}"}

            # Deleting with to_trash=False still moves to Trash when allow_permanent_delete=False
            trash_dir = tmp_path / "trash"
            hub.storage.trash_dir = trash_dir
            async with session.post(
                f"{base}/api/mac/fs/delete",
                headers=admin_h,
                json={"path": "shared/note.txt", "to_trash": False},
            ) as r:
                assert r.status == 200
                body = await r.json()
                assert body["trashed_to"] is not None
                assert (trash_dir / body["trashed_to"]).exists()

            # Admin diagnostics include redacted status and scrubbed log tail
            async with session.get(f"{base}/api/diagnostics", headers=admin_h) as r:
                assert r.status == 200
                raw = await r.text()
                diag = json.loads(raw)
                assert diag["role"] == "mac_admin"
                assert diag["allow_permanent_delete"] is False
                assert admin_tok not in raw
                assert pair_data["auth_token"] not in raw
                assert "supersecretvalue12345" not in diag["log_tail"]
                assert "leak_me" not in diag["log_tail"]

            # Peer diagnostics are scoped to peer only (no host log_tail or other peers)
            async with session.get(f"{base}/api/diagnostics", headers=peer_h) as r:
                assert r.status == 200
                pdiag = await r.json()
                assert pdiag["role"] == "peer"
                assert pdiag["peer_id"] == "diag_peer"
                assert "log_tail" not in pdiag
                assert "peers" not in pdiag
    finally:
        await hub.stop()


async def test_hub_stop_closes_rotating_log_handler(tmp_path: Path):
    import logging

    hub = _make_hub(tmp_path)
    logger = logging.getLogger("noborders")
    handlers = [h for h in logger.handlers if getattr(h, "_noborders_log_name", None) == "hub"]
    assert len(handlers) == 1
    handler = handlers[0]
    assert getattr(handler, "stream", None) is not None

    await hub.start()
    await hub.stop()

    assert handler not in logger.handlers
    assert getattr(handler, "stream", None) is None


def test_storage_zip_blocks_escaping_symlinks(tmp_path: Path):
    import zipfile
    import io
    from noborders.core.storage import AccessPolicy, ScopedStorageProvider

    root_dir = tmp_path / "shared"
    root_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "secret.txt").write_text("SECRET_OUTSIDE", encoding="utf-8")
    (root_dir / "safe.txt").write_text("safe_inside", encoding="utf-8")
    sub = root_dir / "sub"
    sub.mkdir()
    (sub / "nested.txt").write_text("nested_ok", encoding="utf-8")

    (root_dir / "escape_file.txt").symlink_to(outside_dir / "secret.txt")
    (root_dir / "escape_dir").symlink_to(outside_dir)
    (root_dir / "dangling.txt").symlink_to(tmp_path / "does_not_exist.txt")

    base = LocalStorageProvider([RootSpec(id="shared", name="Shared", path=root_dir)])
    raw_zip = base.build_zip_bytes(["shared"])
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        names = set(zf.namelist())
    assert "shared/safe.txt" in names
    assert "shared/sub/nested.txt" in names
    assert not any("escape" in n or "dangling" in n or "secret" in n for n in names)

    # Also verify ScopedStorageProvider._write_zip_filtered blocks symlinks even when blocked_reals is empty
    scoped = ScopedStorageProvider(base, lambda: AccessPolicy(allowed_roots=["shared"]))
    scoped_zip = scoped.build_zip_bytes(["shared"])
    with zipfile.ZipFile(io.BytesIO(scoped_zip), "r") as zf:
        snames = set(zf.namelist())
    assert "shared/safe.txt" in snames
    assert "shared/sub/nested.txt" in snames
    assert not any("escape" in n or "dangling" in n or "secret" in n for n in snames)


def test_identity_merge_peer_preserves_readonly_even_when_other_is_older(tmp_path: Path):
    from noborders.core.identity import DeviceIdentity, PairStore, PairedPeer

    ident = DeviceIdentity.load_or_create(tmp_path / "ident", device_name="MacHost", platform="macos")
    store = PairStore(tmp_path / "ident", ident)

    target = PairedPeer(
        peer_id="p_new",
        name="Phone",
        platform="android",
        token_hash="h1",
        last_seen=200.0,
        readonly=False,
        denied_paths=["shared/a"],
    )
    other = PairedPeer(
        peer_id="p_old",
        name="Phone",
        platform="android",
        token_hash="h2",
        last_seen=100.0,
        readonly=True,
        denied_paths=["shared/b"],
    )
    store._merge_peer_into(target, other)
    assert target.readonly is True
    assert set(target.denied_paths) == {"shared/a", "shared/b"}


async def test_logging_close_refcount_multi_hub_isolation(tmp_path: Path):
    import logging
    from noborders.core.logging_setup import close_logging, configure_logging

    shared_state = tmp_path / "shared_state"
    configure_logging("hub", shared_state)
    configure_logging("hub", shared_state)

    logger = logging.getLogger("noborders")
    handlers = [h for h in logger.handlers if getattr(h, "_noborders_log_name", None) == "hub"]
    assert len(handlers) == 1
    handler = handlers[0]
    assert getattr(handler, "stream", None) is not None

    # Closing first reference must keep second hub's handler open
    close_logging("hub", state_dir=shared_state)
    assert handler in logger.handlers
    assert getattr(handler, "stream", None) is not None

    # Closing final reference removes and closes handler
    close_logging("hub", state_dir=shared_state)
    assert handler not in logger.handlers
    assert getattr(handler, "stream", None) is None


async def test_mkv_hls_decompress_bomb_and_lock_cleanup():
    import zlib
    from noborders.core.mkv_hls import MkvHlsCache, MkvTrack, UnsupportedMkvError, _decompress_frame

    track = MkvTrack(number=1, track_type=1, codec_id="V_MPEG4/ISO/AVC", comp_algo=0)
    bomb = zlib.compress(b"\x00" * (33 * 1024 * 1024), level=9)
    with pytest.raises(UnsupportedMkvError, match="maximum allowed size"):
        _decompress_frame(bomb, track)

    cache = MkvHlsCache(max_entries=4)

    async def _failing_read(offset: int, length: int) -> bytes:
        _ = (offset, length)
        raise UnsupportedMkvError("corrupt mkv header")

    key = ("mac", "shared/bad.mkv", 1234, 1.0)
    with pytest.raises(UnsupportedMkvError):
        await cache.get_or_build(key, 1234, _failing_read)
    assert key not in cache._locks
    assert key not in cache._lock_refs


async def test_rpc_concurrency_cap_and_sanitized_unexpected_error():
    from noborders.core.rpc import MAX_CONCURRENT_RPC_REQUESTS, RpcPeer

    sent: list[dict] = []

    async def _send(raw: str) -> None:
        sent.append(json.loads(raw))

    rpc = RpcPeer(_send, peer_id="p_cap")
    in_flight = 0
    max_in_flight = 0
    gate = asyncio.Event()
    reached_cap = asyncio.Event()

    async def _slow_handler(params: dict) -> dict:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        if in_flight >= MAX_CONCURRENT_RPC_REQUESTS:
            reached_cap.set()
        try:
            await gate.wait()
            return {"ok": params.get("i")}
        finally:
            in_flight -= 1

    async def _crash_handler(_params: dict) -> dict:
        raise RuntimeError("sensitive_db_password_or_stack_detail")

    rpc.on_request("slow.op", _slow_handler)
    rpc.on_request("crash.op", _crash_handler)

    total = MAX_CONCURRENT_RPC_REQUESTS + 16
    for i in range(total):
        await rpc.handle_raw(json.dumps({"type": "req", "id": f"r{i}", "method": "slow.op", "params": {"i": i}}))
    await asyncio.wait_for(reached_cap.wait(), timeout=2.0)
    await asyncio.sleep(0.05)
    assert max_in_flight == MAX_CONCURRENT_RPC_REQUESTS
    gate.set()
    await asyncio.gather(*list(rpc._active_tasks), return_exceptions=True)

    await rpc.handle_raw(json.dumps({"type": "req", "id": "crash1", "method": "crash.op", "params": {}}))
    await asyncio.gather(*list(rpc._active_tasks), return_exceptions=True)
    crash_res = next(m for m in sent if m.get("id") == "crash1")
    assert crash_res["error"]["code"] == "internal_error"
    assert crash_res["error"]["status"] == 500
    assert crash_res["error"]["message"] == "Internal storage error"
    assert "sensitive_db_password" not in json.dumps(crash_res)


def test_updater_safe_extract_zip_limits(tmp_path: Path):
    import zipfile
    from noborders.core.updater import safe_extract_zip

    many_zip = tmp_path / "many.zip"
    with zipfile.ZipFile(many_zip, "w") as zf:
        for i in range(3):
            zf.writestr(f"f{i}.txt", b"ok")
    with pytest.raises(ValueError, match="maximum file count"):
        safe_extract_zip(many_zip, tmp_path / "out_many", max_files=2)

    big_zip = tmp_path / "big.zip"
    with zipfile.ZipFile(big_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", b"A" * 512)
    out_big = tmp_path / "out_big"
    with pytest.raises(ValueError, match="maximum uncompressed size"):
        safe_extract_zip(big_zip, out_big, max_total_bytes=100)
    assert not out_big.exists()


async def test_relay_hardening_frames_ws_path_proxy_headers_mac_online_pinned_and_ratelimit(tmp_path: Path):
    import os
    from noborders.core import relay_framing
    from noborders.hub.relay_client import RelayTunnelClient

    assert relay_framing.encode_http_chunk_frame is encode_http_chunk_frame
    assert relay_framing.decode_http_chunk_frame is decode_http_chunk_frame

    # _is_safe_proxy_path & _validate_browser_ws_path validation
    assert RelayTunnelClient._is_safe_proxy_path("/api/health?a=1") is True
    assert RelayTunnelClient._is_safe_proxy_path("//evil.example/api") is False
    assert RelayTunnelClient._is_safe_proxy_path("https://evil.example/api") is False
    assert RelayTunnelClient._is_safe_proxy_path("relative/path") is False
    assert RelayTunnelClient._is_safe_proxy_path("/bad\r\npath") is False

    assert RelayTunnelClient._validate_browser_ws_path("/ws/client") == "/ws/client"
    assert RelayTunnelClient._validate_browser_ws_path("/ws/client?token=abc") == "/ws/client?token=abc"
    assert RelayTunnelClient._validate_browser_ws_path("/../ws/client") is None
    assert RelayTunnelClient._validate_browser_ws_path("//evil.example/ws/client") is None
    assert RelayTunnelClient._validate_browser_ws_path("/api/local/bootstrap") is None

    # Relay server + Hub tunnel integration
    relay_state = tmp_path / "relay_state"
    relay = RelayServer(
        RelayConfig(host="127.0.0.1", port=0, state_dir=relay_state, auth_token="relay-tok")
    )
    await relay.start()
    relay_base = f"http://127.0.0.1:{relay.bound_port}"
    try:
        hub = _make_hub(tmp_path / "hub", relay_url=relay_base, relay_auth_token="relay-tok")
        # Record headers received by Hub on a route to verify X-Forwarded-* stripping
        seen_headers: dict[str, str] = {}

        async def _echo_headers(request: aiohttp.web.Request) -> aiohttp.web.Response:
            seen_headers.clear()
            for k, v in request.headers.items():
                seen_headers[k.lower()] = v
            return aiohttp.web.json_response({"ok": True})

        hub.app.router.add_get("/api/test/echo-headers", _echo_headers)
        await hub.start()
        try:
            for _ in range(40):
                if hub.relay_client and hub.relay_client.connected:
                    break
                await asyncio.sleep(0.05)
            assert hub.relay_client and hub.relay_client.connected

            # pinned_hosts.json saved atomically with 0o600
            pinned_file = relay_state / "pinned_hosts.json"
            assert pinned_file.is_file()
            if os.name == "posix":
                assert (pinned_file.stat().st_mode & 0o777) == 0o600

            # Sending bad JSON + bad binary frame on relay WS does not kill tunnel
            assert hub.relay_client._ws is not None
            await hub.relay_client._ws.send_str("{bad-json")
            await hub.relay_client._ws.send_bytes(b"\xff\x01x")
            mac_reg = relay.macs[hub.identity.device_id]
            await mac_reg.ws.send_str("{bad-json")
            await mac_reg.ws.send_bytes(b"\xff\x01x")
            await asyncio.sleep(0.05)

            async with aiohttp.ClientSession() as session:
                admin_h = await _admin_headers(session, f"http://127.0.0.1:{hub.bound_port}")
                # Tunnel still works & strips spoofed X-Forwarded-* headers
                async with session.get(
                    f"{relay_base}/r/{hub.identity.device_id}/api/test/echo-headers",
                    headers={
                        **admin_h,
                        "X-Forwarded-For": "1.2.3.4",
                        "X-Forwarded-Proto": "https",
                        "X-Real-IP": "5.6.7.8",
                        "Forwarded": "for=9.9.9.9",
                    },
                ) as r:
                    assert r.status == 200
                    assert "x-forwarded-for" not in seen_headers
                    assert "x-forwarded-proto" not in seen_headers
                    assert "x-real-ip" not in seen_headers
                    assert "forwarded" not in seen_headers
                    assert seen_headers.get("x-noborders-via-relay") == hub._internal_relay_secret

                # Direct _proxy_http_request rejects //evil path with 400
                sent_err: list[dict] = []
                orig_send_err = hub.relay_client._send_http_error_response

                async def _cap_err(req_id: str, status: int, message: str) -> None:
                    sent_err.append({"req_id": req_id, "status": status, "message": message})

                hub.relay_client._send_http_error_response = _cap_err  # type: ignore[method-assign]
                try:
                    await hub.relay_client._proxy_http_request(
                        session,
                        {"req_id": "badpath1", "method": "GET", "path": "//evil.example/steal"},
                    )
                finally:
                    hub.relay_client._send_http_error_response = orig_send_err  # type: ignore[method-assign]
                assert sent_err == [{"req_id": "badpath1", "status": 400, "message": "Invalid request path"}]

                # handle_mac_online omits mac_name from unauthenticated response
                async with session.get(f"{relay_base}/api/relay/mac/{hub.identity.device_id}/online") as r:
                    assert r.status == 200
                    online_data = await r.json()
                    assert online_data == {"online": True, "mac_id": hub.identity.device_id}
                    assert "mac_name" not in online_data

                # Relay rate limiting returns 429 + Retry-After
                relay.online_rate_limiter = SlidingWindowRateLimiter(max_requests=1, window_seconds=60.0)
                r_ok = await session.get(f"{relay_base}/api/relay/mac/{hub.identity.device_id}/online")
                assert r_ok.status == 200
                r_lim = await session.get(f"{relay_base}/api/relay/mac/{hub.identity.device_id}/online")
                assert r_lim.status == 429
                assert int(r_lim.headers.get("Retry-After", "0")) >= 1
        finally:
            await hub.stop()
    finally:
        await relay.stop()


async def test_clipboard_manager_enforces_limits_directly_and_blocks_ws_bypass(tmp_path: Path):
    import base64
    from noborders.core.crypto import derive_shared_key
    from noborders.hub.clipboard import (
        ClipboardManager,
        MAX_CLIPBOARD_IMAGE_BYTES,
        MAX_CLIPBOARD_TEXT_CHARS,
    )
    from noborders.core.rpc import RpcError

    mgr = ClipboardManager(local_device_id="m1", local_device_name="Mac", sync_system=False)
    with pytest.raises(ValueError, match="maximum length"):
        await mgr.set_clipboard("x" * (MAX_CLIPBOARD_TEXT_CHARS + 1))

    oversized_b64 = base64.b64encode(b"z" * (MAX_CLIPBOARD_IMAGE_BYTES + 1)).decode("ascii")
    with pytest.raises(ValueError, match="maximum size"):
        await mgr.set_clipboard("[Image]", kind="image", image_b64=oversized_b64)
    assert mgr.latest() is None

    # Verify WS RPC clipboard.set also enforces limits (no HTTP bypass)
    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            pair_data, priv, _ = await _pair_peer(session, base, hub, device_id="clip_ws_peer")
            static_key = derive_shared_key(priv, pair_data["mac_pub_b64"])
            eph_priv, eph_pub_b64 = generate_ecdh_keypair()
            async with session.ws_connect(f"{base}/ws/peer") as ws:
                await ws.send_json(
                    {
                        "type": "peer_auth",
                        "token": pair_data["auth_token"],
                        "e2ee": True,
                        "ephemeral_pub_b64": eph_pub_b64,
                        "device_info": {"client_type": "native"},
                    }
                )
                ack = await ws.receive_json()
                assert ack["type"] == "peer_auth_ok"
                sess_key = derive_session_key(
                    static_key,
                    eph_priv,
                    ack["ephemeral_pub_b64"],
                    ack["mac_id"],
                    ack["peer_id"],
                )
                rpc = RpcPeer(ws.send_str, e2ee_key=sess_key, peer_id=ack["peer_id"], e2ee_version=2, send_dir="p2h", recv_dir="h2p")

                async def _recv() -> None:
                    async for m in ws:
                        if m.type == aiohttp.WSMsgType.TEXT:
                            await rpc.handle_raw(m.data)

                recv_task = asyncio.create_task(_recv())
                try:
                    with pytest.raises(RpcError) as exc_info:
                        await rpc.call("clipboard.set", {"text": "x" * (MAX_CLIPBOARD_TEXT_CHARS + 1)})
                    assert exc_info.value.status == 413
                    assert hub.clipboard.latest() is None
                finally:
                    rpc.close()
                    recv_task.cancel()
                    await asyncio.gather(recv_task, return_exceptions=True)
    finally:
        await hub.stop()


async def test_webdav_apple_metadata_put_rejects_oversized_body_413(tmp_path: Path):
    root_dir = tmp_path / "dav_root"
    root_dir.mkdir()
    storage = LocalStorageProvider([RootSpec(id="shared", name="Shared", path=root_dir)])
    bridge = WebDAVBridge(
        mac_storage=storage,
        get_peer=lambda _pid: None,
        list_peers=lambda: [],
        auth_token="dav-tok",
    )
    app = aiohttp.web.Application(client_max_size=0)
    app.router.add_route("*", "/{tail:.*}", bridge.handle)
    runner = aiohttp.web.AppRunner(app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        async with aiohttp.ClientSession() as session:
            oversized = b"x" * (WebDAVBridge._MAX_APPLE_META_BYTES + 1)
            async with session.put(
                f"http://127.0.0.1:{port}/webdav/mac/shared/._big_meta",
                headers={"Authorization": "Bearer dav-tok"},
                data=oversized,
            ) as r:
                assert r.status == 413
    finally:
        await runner.cleanup()


async def test_hub_browser_bridge_bypass_short_read_move_thumb_mime_and_invalid_json(tmp_path: Path):
    import base64

    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            admin_h = await _admin_headers(session, base)

            # 1) Non-web client claiming browser_bridge=True cannot bypass E2EE
            ch = hub.pair_store.create_pairing_challenge(ttl_seconds=300)
            hub._active_challenge = ch
            async with session.post(
                f"{base}/api/pair/complete",
                json={"pin": ch.pin, "device_id": "no_ecdh_native", "device_name": "FakeBridge", "client_type": "native"},
            ) as r:
                assert r.status == 200
                no_key_pair = await r.json()

            async with session.ws_connect(f"{base}/ws/peer") as ws:
                await ws.send_json(
                    {
                        "type": "peer_auth",
                        "token": no_key_pair["auth_token"],
                        "e2ee": False,
                        "device_info": {"client_type": "native", "browser_bridge": True},
                    }
                )
                msg = await ws.receive_json()
                assert msg["type"] == "peer_auth_error"
                assert msg["error"] == "e2ee_required"

            # 2) Invalid JSON returns 400 instead of 500 across fs/pair/clipboard routes
            for route in ("/api/mac/fs/mkdir", "/api/pair/complete", "/api/clipboard"):
                async with session.post(
                    f"{base}{route}",
                    headers={**admin_h, "Content-Type": "application/json"},
                    data="{invalid-json",
                ) as r:
                    assert r.status == 400, f"Expected 400 for invalid JSON on {route}, got {r.status}"

            # 3) Peer thumbnail MIME restricted to image allowlist
            pair_data, priv, _ = await _pair_peer(session, base, hub, device_id="thumb_peer")
            static_key = __import__("noborders.core.crypto", fromlist=["derive_shared_key"]).derive_shared_key(
                priv, pair_data["mac_pub_b64"]
            )
            eph_priv, eph_pub_b64 = generate_ecdh_keypair()
            async with session.ws_connect(f"{base}/ws/peer") as ws:
                await ws.send_json(
                    {
                        "type": "peer_auth",
                        "token": pair_data["auth_token"],
                        "e2ee": True,
                        "ephemeral_pub_b64": eph_pub_b64,
                        "device_info": {"client_type": "native"},
                    }
                )
                ack = await ws.receive_json()
                assert ack["type"] == "peer_auth_ok"
                sess_key = derive_session_key(
                    static_key, eph_priv, ack["ephemeral_pub_b64"], ack["mac_id"], ack["peer_id"]
                )
                rpc = RpcPeer(ws.send_str, e2ee_key=sess_key, peer_id=ack["peer_id"], e2ee_version=2, send_dir="p2h", recv_dir="h2p")

                async def _fake_thumb(_params: dict) -> dict:
                    return {
                        "mime": "image/svg+xml",
                        "data_b64": base64.b64encode(b"<svg onload=alert(1)/>").decode("ascii"),
                    }

                rpc.on_request("fs.thumbnail", _fake_thumb)

                async def _recv() -> None:
                    async for m in ws:
                        if m.type == aiohttp.WSMsgType.TEXT:
                            await rpc.handle_raw(m.data)

                recv_task = asyncio.create_task(_recv())
                try:
                    async with session.get(
                        f"{base}/api/peers/thumb_peer/fs/thumbnail?path=shared/pic.svg",
                        headers=admin_h,
                    ) as r:
                        assert r.status == 200
                        assert r.headers.get("Content-Type", "").split(";", 1)[0] == "image/jpeg"
                finally:
                    rpc.close()
                    recv_task.cancel()
                    await asyncio.gather(recv_task, return_exceptions=True)

            # 4) move_mode=True does not delete source if short read occurs during transfer_file
            src_file = tmp_path / "shared" / "move_src.bin"
            src_file.write_bytes(b"0123456789")
            orig_read_chunk = hub.storage.read_chunk

            def _short_read_chunk(vpath: str, offset: int = 0, length: int = 262144):
                if vpath.endswith("move_src.bin"):
                    return {"data_b64": base64.b64encode(b"0123").decode("ascii")} if offset == 0 else {"data_b64": ""}
                return orig_read_chunk(vpath, offset=offset, length=length)

            hub.storage.read_chunk = _short_read_chunk  # type: ignore[method-assign]
            try:
                async with session.post(
                    f"{base}/api/transfer",
                    headers=admin_h,
                    json={
                        "src_device": "mac",
                        "src_paths": ["shared/move_src.bin"],
                        "dst_device": "mac",
                        "dst_dir": "shared/sub_dst",
                        "move": True,
                    },
                ) as r:
                    assert r.status >= 500
                assert src_file.exists(), "Source file must NOT be deleted after short read!"
            finally:
                hub.storage.read_chunk = orig_read_chunk  # type: ignore[method-assign]
    finally:
        await hub.stop()


async def test_phone_agent_tls_fail_closed_and_e2ee_v2_peer_id(tmp_path: Path):
    import base64
    from noborders.core.config import PhoneAgentConfig
    from noborders.phone.agent import PhonePeerAgent

    root = tmp_path / "phone_root"
    root.mkdir()
    agent = PhonePeerAgent(
        PhoneAgentConfig(state_dir=tmp_path / "phone_state", roots=[RootSpec(id="internal", name="Phone", path=root)]),
        prefer_lan=True,
    )

    for url in ("https://192.168.1.50:8766", "wss://192.168.1.50:8766/ws/peer"):
        agent.pairing["tls_cert_sha256"] = ""
        with pytest.raises(ValueError, match="TLS certificate fingerprint"):
            agent._lan_ssl_arg(url)
        agent.pairing["tls_cert_sha256"] = "not-a-64-hex-sha"
        with pytest.raises(ValueError, match="TLS certificate fingerprint"):
            agent._lan_ssl_arg(url)

    agent.pairing["tls_cert_sha256"] = "ab" * 32
    fp = agent._lan_ssl_arg("wss://192.168.1.50:8766/ws/peer")
    assert isinstance(fp, aiohttp.Fingerprint)

    # Verify E2EE v2 fallback peer_id uses pairing["peer_id"] (not identity.device_id) when ack omits peer_id
    static_key = bytes([0x42] * 32)
    canonical_peer_id = "canonical_paired_peer_id"
    assert agent.identity.device_id != canonical_peer_id

    srv_eph_priv, srv_eph_pub_b64 = generate_ecdh_keypair()
    rpc_result: dict = {}
    rpc_done = asyncio.Event()

    async def handle_health(_req: aiohttp.web.Request) -> aiohttp.web.Response:
        return aiohttp.web.json_response({"ok": True, "device_id": "mac_test_1"})

    async def handle_ws_peer(request: aiohttp.web.Request) -> aiohttp.web.WebSocketResponse:
        ws = aiohttp.web.WebSocketResponse()
        await ws.prepare(request)
        first = await ws.receive_json()
        assert first["type"] == "peer_auth"
        # Intentionally omit "peer_id" from ack to exercise the fallback
        await ws.send_json(
            {
                "type": "peer_auth_ok",
                "e2ee": True,
                "e2ee_v": 2,
                "mac_id": "mac_test_1",
                "ephemeral_pub_b64": srv_eph_pub_b64,
            }
        )
        sess_key = derive_session_key(
            static_key, srv_eph_priv, first["ephemeral_pub_b64"], "mac_test_1", canonical_peer_id
        )
        srv_rpc = RpcPeer(ws.send_str, e2ee_key=sess_key, peer_id=canonical_peer_id, e2ee_version=2, send_dir="h2p", recv_dir="p2h")

        async def _pump() -> None:
            async for m in ws:
                if m.type == aiohttp.WSMsgType.TEXT:
                    await srv_rpc.handle_raw(m.data)

        pump_task = asyncio.create_task(_pump())
        try:
            res = await srv_rpc.call("fs.roots", {}, timeout=5.0)
            rpc_result.update(res)
            rpc_done.set()
        finally:
            srv_rpc.close()
            pump_task.cancel()
            await asyncio.gather(pump_task, return_exceptions=True)
        return ws

    app = aiohttp.web.Application()
    app.router.add_get("/api/health", handle_health)
    app.router.add_get("/ws/peer", handle_ws_peer)
    runner = aiohttp.web.AppRunner(app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        agent.pairing = {
            "auth_token": "tok_test",
            "mac_id": "mac_test_1",
            "peer_id": canonical_peer_id,
            "shared_key_b64": base64.b64encode(static_key).decode("ascii"),
            "lan_urls": [f"http://127.0.0.1:{port}"],
        }
        await agent.start()
        try:
            await asyncio.wait_for(rpc_done.wait(), timeout=5.0)
            assert any(
                (r.get("root_id") == "internal" or r.get("path") == "internal")
                for r in rpc_result.get("roots", [])
            )
        finally:
            await agent.stop()
    finally:
        await runner.cleanup()


async def test_hub_non_web_client_types_browser_bridge_and_relayed_e2ee_v1_rejected(tmp_path: Path):
    hub = _make_hub(tmp_path)
    await hub.start()
    base = f"http://127.0.0.1:{hub.bound_port}"
    try:
        async with aiohttp.ClientSession() as session:
            # 1) client_type=None and client_type="android" claiming browser_bridge=True are rejected
            for idx, ct in enumerate((None, "android")):
                ch = hub.pair_store.create_pairing_challenge(ttl_seconds=300)
                hub._active_challenge = ch
                pair_body: dict = {
                    "pin": ch.pin,
                    "device_id": f"non_web_bridge_{idx}",
                    "device_name": f"FakeBridge{idx}",
                    "platform": "android",
                }
                if ct is not None:
                    pair_body["client_type"] = ct
                async with session.post(f"{base}/api/pair/complete", json=pair_body) as r:
                    assert r.status == 200
                    paired = await r.json()

                dev_info: dict = {"browser_bridge": True, "platform": "android"}
                if ct is not None:
                    dev_info["client_type"] = ct

                async with session.ws_connect(f"{base}/ws/peer") as ws:
                    await ws.send_json(
                        {
                            "type": "peer_auth",
                            "token": paired["auth_token"],
                            "e2ee": False,
                            "device_info": dev_info,
                        }
                    )
                    msg = await ws.receive_json()
                    assert msg["type"] == "peer_auth_error"
                    assert msg["error"] == "e2ee_required"

            # 2) Relayed /ws/peer with internal relay secret rejects E2EE v1 downgrade (missing ephemeral_pub_b64)
            ecdh_pair, _, _ = await _pair_peer(session, base, hub, device_id="relayed_v1_peer", with_ecdh=True)
            async with session.ws_connect(
                f"{base}/ws/peer",
                headers={"X-NoBorders-Via-Relay": hub._internal_relay_secret},
            ) as ws:
                await ws.send_json(
                    {
                        "type": "peer_auth",
                        "token": ecdh_pair["auth_token"],
                        "e2ee": True,
                        "device_info": {"client_type": "native"},
                    }
                )
                msg = await ws.receive_json()
                assert msg["type"] == "peer_auth_error"
                assert msg["error"] == "e2ee_v2_required"
    finally:
        await hub.stop()


def test_scoped_storage_allowed_paths_blocks_intra_root_symlinks(tmp_path: Path):
    import io
    import zipfile
    from noborders.core.storage import AccessPolicy, PermissionDeniedError, ScopedStorageProvider

    root_dir = tmp_path / "shared"
    allowed_dir = root_dir / "allowed"
    secret_dir = root_dir / "secret_dir"
    allowed_dir.mkdir(parents=True)
    secret_dir.mkdir(parents=True)

    (allowed_dir / "ok.txt").write_text("allowed_ok", encoding="utf-8")
    (secret_dir / "flag.txt").write_text("TOP_SECRET_FLAG", encoding="utf-8")
    (allowed_dir / "link_flag.txt").symlink_to(Path("..") / "secret_dir" / "flag.txt")
    (allowed_dir / "link_secret_dir").symlink_to(Path("..") / "secret_dir")

    base = LocalStorageProvider([RootSpec(id="shared", name="Shared", path=root_dir)])
    policy = AccessPolicy(allowed_paths=["shared/allowed"], denied_paths=[])
    assert policy.denied_real_paths(base) == []

    scoped = ScopedStorageProvider(base, lambda: policy)

    # resolve & read_bytes reject intra-root symlink pointing to unallowed sibling
    with pytest.raises(PermissionDeniedError):
        scoped.resolve("shared/allowed/link_flag.txt")
    with pytest.raises(PermissionDeniedError):
        scoped.read_bytes("shared/allowed/link_flag.txt")
    with pytest.raises(PermissionDeniedError):
        scoped.read_bytes("shared/allowed/link_secret_dir/flag.txt")
    assert scoped.read_bytes("shared/allowed/ok.txt") == b"allowed_ok"

    # list_dir filters out symlinks pointing outside allowed_paths
    listed = {e["name"] for e in scoped.list_dir("shared/allowed")["entries"]}
    assert listed == {"ok.txt"}

    # search filters out symlinks pointing outside allowed_paths
    hits_all = {h["path"] for h in scoped.search("flag")}
    hits_sub = {h["path"] for h in scoped.search("flag", root_vpath="shared/allowed")}
    assert hits_all == set()
    assert hits_sub == set()
    assert [h["path"] for h in scoped.search("ok")] == ["shared/allowed/ok.txt"]

    # build_zip_bytes excludes symlinks pointing outside allowed_paths
    zbytes = scoped.build_zip_bytes(["shared/allowed"])
    with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
        znames = set(zf.namelist())
    assert znames == {"allowed/ok.txt"}


async def test_phone_agent_clip_set_rpc_rejects_oversized_image(tmp_path: Path):
    import base64
    from noborders.core.config import PhoneAgentConfig
    from noborders.core.rpc import RpcError
    from noborders.phone.agent import MAX_CLIPBOARD_IMAGE_BYTES, PhonePeerAgent

    root = tmp_path / "phone_root"
    root.mkdir()
    received: list[dict] = []
    agent = PhonePeerAgent(
        PhoneAgentConfig(
            state_dir=tmp_path / "phone_state",
            roots=[RootSpec(id="internal", name="Phone", path=root)],
            enable_clipboard_sync=False,
        ),
        on_clipboard=lambda entry: received.append(entry),
    )

    c_to_s: list[str] = []
    s_to_c: list[str] = []
    client_rpc = RpcPeer(lambda raw: asyncio.sleep(0, result=c_to_s.append(raw)), peer_id="client")
    server_rpc = RpcPeer(lambda raw: asyncio.sleep(0, result=s_to_c.append(raw)), peer_id="server")
    agent._register_phone_handlers(server_rpc)

    async def _pump() -> None:
        while True:
            while c_to_s:
                await server_rpc.handle_raw(c_to_s.pop(0))
            while s_to_c:
                await client_rpc.handle_raw(s_to_c.pop(0))
            await asyncio.sleep(0.005)

    pump_task = asyncio.create_task(_pump())
    try:
        oversized_raw_b64 = base64.b64encode(b"A" * (MAX_CLIPBOARD_IMAGE_BYTES + 1)).decode("ascii")
        with pytest.raises(RpcError):
            await client_rpc.call(
                "clipboard.set",
                {"kind": "image", "text": "[Image]", "image_b64": oversized_raw_b64},
            )
        assert received == []

        huge_str_b64 = "A" * ((MAX_CLIPBOARD_IMAGE_BYTES * 4 // 3) + 64)
        with pytest.raises(RpcError):
            await client_rpc.call(
                "clipboard.set",
                {"kind": "image", "text": "[Image]", "image_b64": huge_str_b64},
            )
        assert received == []
    finally:
        client_rpc.close()
        server_rpc.close()
        pump_task.cancel()
        await asyncio.gather(pump_task, return_exceptions=True)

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

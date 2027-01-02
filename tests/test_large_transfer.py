"""Regression tests for multi-gigabyte file transfer reliability and streaming."""

from __future__ import annotations

import asyncio
import base64

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from noborders.core.config import MacConfig, RelayConfig, RootSpec
from noborders.core.rpc import (
    RpcPeer,
    stream_remote_file_range,
    write_remote_file_stream,
)
from noborders.core.storage import parse_http_byte_range
from noborders.mac.server import MacHubServer
from noborders.relay.relay_server import RelayServer


def test_parse_http_byte_range_supports_64bit_and_suffix() -> None:
    total_6gb = 6_452_526_829
    assert parse_http_byte_range(None, total_6gb) == (200, 0, total_6gb - 1, None)
    assert parse_http_byte_range("bytes=5000000000-5000001023", total_6gb) == (
        206,
        5_000_000_000,
        5_000_001_023,
        f"bytes 5000000000-5000001023/{total_6gb}",
    )
    assert parse_http_byte_range("bytes=6452526800-", total_6gb) == (
        206,
        6_452_526_800,
        total_6gb - 1,
        f"bytes 6452526800-{total_6gb - 1}/{total_6gb}",
    )
    assert parse_http_byte_range("bytes=-100", total_6gb) == (
        206,
        total_6gb - 100,
        total_6gb - 1,
        f"bytes {total_6gb - 100}-{total_6gb - 1}/{total_6gb}",
    )
    assert parse_http_byte_range("bytes=0-10", 0) == (200, 0, -1, None)
    with pytest.raises(ValueError):
        parse_http_byte_range(f"bytes={total_6gb}-", total_6gb)
    with pytest.raises(ValueError):
        parse_http_byte_range("bytes=-0", total_6gb)
    with pytest.raises(ValueError):
        parse_http_byte_range("bytes=10-5", total_6gb)


def test_servers_disable_1gb_client_max_size(tmp_path) -> None:
    cfg = MacConfig(
        state_dir=tmp_path / "state",
        roots=[RootSpec(id="home", name="Home", path=tmp_path)],
        enable_tls=False,
        enable_webdav=True,
        enable_bonjour=False,
        enable_clipboard_sync=False,
        discovery_port=0,
    )
    hub = MacHubServer(cfg)
    assert hub.app._client_max_size == 0
    assert hub.webdav_app._client_max_size == 0

    relay = RelayServer(RelayConfig(state_dir=tmp_path / "relay"))
    assert relay.app._client_max_size == 0


@pytest.mark.asyncio
async def test_multipart_relpath_upload_succeeds_with_client_max_size_zero(tmp_path) -> None:
    """Ensure aiohttp 3.14 client_max_size=0 does not raise HTTP 413 on relpath multipart uploads."""
    mac_root = tmp_path / "mac"
    (mac_root / "Docs").mkdir(parents=True)
    hub = MacHubServer(
        MacConfig(
            state_dir=tmp_path / "state",
            host="127.0.0.1",
            port=0,
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
            enable_tls=False,
            enable_webdav=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            discovery_port=0,
        )
    )
    await hub.start()
    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            tok = (await (await session.get(f"{base}/api/local/bootstrap")).json())["token"]
            hdrs = {"Authorization": f"Bearer {tok}"}

            fd = aiohttp.FormData()
            fd.add_field("relpath", "nested/hello.bin")
            fd.add_field("file", b"X" * 120_000, filename="hello.bin")
            async with session.post(f"{base}/api/mac/fs/upload?dir=home/Docs", headers=hdrs, data=fd) as r:
                assert r.status == 200, await r.text()
            assert (mac_root / "Docs" / "nested" / "hello.bin").stat().st_size == 120_000

            # Oversized relpath field (>4096 bytes) is rejected cleanly with 413
            fd_bad = aiohttp.FormData()
            fd_bad.add_field("relpath", "a" * 5000)
            fd_bad.add_field("file", b"X", filename="x.bin")
            async with session.post(f"{base}/api/mac/fs/upload?dir=home/Docs", headers=hdrs, data=fd_bad) as r:
                assert r.status == 413
    finally:
        await hub.stop()


def test_stream_remote_file_range_handles_short_reads_and_cleanup() -> None:
    async def _run() -> None:
        payload = bytes((i * 37) % 256 for i in range(1000))

        async def _noop_send(raw: str) -> None:
            _ = raw

        rpc = RpcPeer(_noop_send)

        async def _short_call(method: str, params=None, timeout: float = 30.0):
            assert method == "fs.read_chunk"
            off = int(params["offset"])
            ln = int(params["length"])
            # Deliberately return at most 111 bytes per call to exercise short-read continuation.
            take = min(ln, 111, max(0, len(payload) - off))
            chunk = payload[off : off + take]
            return {
                "offset": off,
                "length": len(chunk),
                "total_size": len(payload),
                "eof": (off + len(chunk)) >= len(payload),
                "data_b64": base64.b64encode(chunk).decode("ascii"),
            }

        rpc.call = _short_call  # type: ignore[method-assign]
        out = bytearray()
        async for piece in stream_remote_file_range(rpc, "internal/test.bin", 0, len(payload) - 1, chunk_size=300):
            out.extend(piece)
        assert bytes(out) == payload

        # Now ensure disconnect mid-pipeline cancels and drains remaining tasks cleanly.
        call_num = 0

        async def _fail_call(method: str, params=None, timeout: float = 30.0):
            nonlocal call_num
            call_num += 1
            if call_num == 1:
                await asyncio.sleep(0.01)
                raise ConnectionError("RPC peer disconnected")
            await asyncio.sleep(0.02)
            raise ConnectionError("RPC peer disconnected")

        rpc.call = _fail_call  # type: ignore[method-assign]
        with pytest.raises(ConnectionError):
            async for _ in stream_remote_file_range(rpc, "internal/fail.bin", 0, 1024 * 1024, chunk_size=128 * 1024):
                pass

        # Same check for write_remote_file_stream.
        write_num = 0

        async def _fail_write(method: str, params=None, timeout: float = 30.0):
            nonlocal write_num
            write_num += 1
            if write_num == 1:
                return {"size": 0}
            raise ConnectionError("RPC peer disconnected")

        rpc.call = _fail_write  # type: ignore[method-assign]

        async def _chunks():
            for _ in range(8):
                yield b"x" * 65536

        with pytest.raises(ConnectionError):
            await write_remote_file_stream(rpc, "internal/fail_w.bin", _chunks(), chunk_size=65536)

    asyncio.run(_run())


def test_mac_upload_download_streaming_and_atomic_replace(tmp_path) -> None:
    async def _run() -> None:
        share_dir = tmp_path / "share"
        share_dir.mkdir()
        cfg = MacConfig(
            state_dir=tmp_path / "state",
            roots=[RootSpec(id="downloads", name="Downloads", path=share_dir)],
            enable_tls=False,
            enable_webdav=True,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            discovery_port=0,
        )
        hub = MacHubServer(cfg)
        server = TestServer(hub.app)
        async with TestClient(server) as client:
            headers = {"Authorization": f"Bearer {hub._local_admin_token}"}
            data = (b"NoBordersLargeStream!" * 200_000)  # ~4.2 MB
            form = aiohttp.FormData()
            form.add_field("file", data, filename="sample.bin", content_type="application/octet-stream")
            resp = await client.post("/api/mac/fs/upload?dir=downloads", data=form, headers=headers)
            assert resp.status == 200
            assert (share_dir / "sample.bin").read_bytes() == data
            # No leftover temp .noborders.part files.
            assert [p.name for p in share_dir.iterdir()] == ["sample.bin"]

            # Test 0-byte overwrite atomically.
            empty_form = aiohttp.FormData()
            empty_form.add_field("file", b"", filename="empty.bin", content_type="application/octet-stream")
            resp_empty = await client.post("/api/mac/fs/upload?dir=downloads", data=empty_form, headers=headers)
            assert resp_empty.status == 200
            assert (share_dir / "empty.bin").read_bytes() == b""

            # Test suffix range download.
            resp_range = await client.get(
                "/api/mac/fs/download?path=downloads/sample.bin",
                headers={**headers, "Range": "bytes=-16"},
            )
            assert resp_range.status == 206
            assert await resp_range.read() == data[-16:]

            # Test unsatisfiable range returns 416.
            resp_416 = await client.get(
                "/api/mac/fs/download?path=downloads/sample.bin",
                headers={**headers, "Range": f"bytes={len(data)}-"},
            )
            assert resp_416.status == 416

        dav_server = TestServer(hub.webdav_app)
        async with TestClient(dav_server) as dav_client:
            put_data = b"WebDAVLarge!" * 150_000
            put_resp = await dav_client.put("/webdav/mac/downloads/dav.bin", data=put_data)
            assert put_resp.status == 201
            assert (share_dir / "dav.bin").read_bytes() == put_data
            get_resp = await dav_client.get(
                "/webdav/mac/downloads/dav.bin",
                headers={"Range": "bytes=-12"},
            )
            assert get_resp.status == 206
            assert await get_resp.read() == put_data[-12:]
            assert not any(".noborders.part" in p.name for p in share_dir.iterdir())

    asyncio.run(_run())


def test_binary_stream_push_security_resume_and_resumable_http_upload(tmp_path) -> None:
    async def _run() -> None:
        share_dir = tmp_path / "share"
        share_dir.mkdir()
        cfg = MacConfig(
            state_dir=tmp_path / "state",
            roots=[RootSpec(id="downloads", name="Downloads", path=share_dir)],
            enable_tls=False,
            enable_webdav=True,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            discovery_port=0,
        )
        hub = MacHubServer(cfg)
        ch = hub.pair_store.create_pairing_challenge(ttl_seconds=60)
        peer_a, tok_a = hub.pair_store.complete_pairing(
            pin=ch.pin, peer_id="peera123", peer_name="PhoneA", peer_platform="android"
        )
        hub.pair_store.set_peer_readonly(peer_a.peer_id, False)
        ch2 = hub.pair_store.create_pairing_challenge(ttl_seconds=60)
        _, tok_b = hub.pair_store.complete_pairing(
            pin=ch2.pin, peer_id="peerb456", peer_name="PhoneB", peer_platform="android"
        )

        payload = bytes((i * 19 + 7) % 256 for i in range(1_200_000))
        server = TestServer(hub.app)
        async with TestClient(server) as client:
            hdr_a = {"Authorization": f"Bearer {tok_a}"}
            hdr_b = {"Authorization": f"Bearer {tok_b}"}

            # 1) Resumable HTTP upload: partial -> status -> resume -> atomic replace
            part1 = payload[:450_000]
            part2 = payload[450_000:]
            f1 = aiohttp.FormData()
            f1.add_field("file", part1, filename="big.mkv", content_type="application/octet-stream")
            r1 = await client.post(
                f"/api/mac/fs/upload?dir=downloads&resumable=1&start_offset=0&total_size={len(payload)}",
                data=f1,
                headers=hdr_a,
            )
            assert r1.status == 409
            r1_json = await r1.json()
            assert r1_json["error"] == "incomplete_upload"
            assert r1_json["saved_offset"] == len(part1)
            assert not (share_dir / "big.mkv").exists()
            st = await client.get(
                f"/api/mac/fs/upload/status?dir=downloads&name=big.mkv&size={len(payload)}",
                headers=hdr_a,
            )
            assert st.status == 200
            st_json = await st.json()
            assert st_json["offset"] == len(part1)

            f2 = aiohttp.FormData()
            f2.add_field("file", part2, filename="big.mkv", content_type="application/octet-stream")
            r2 = await client.post(
                f"/api/mac/fs/upload?dir=downloads&resumable=1&start_offset={len(part1)}&total_size={len(payload)}",
                data=f2,
                headers=hdr_a,
            )
            assert r2.status == 200
            assert (share_dir / "big.mkv").read_bytes() == payload
            assert not any(".noborders.part" in p.name for p in share_dir.iterdir())

            # 2) Direct binary stream push with wrong-peer 403, drop mid-stream, and auto-resume!
            push_calls = 0

            async def _noop_send(raw: str) -> None:
                _ = raw

            rpc_a = RpcPeer(_noop_send, peer_id=peer_a.peer_id)

            async def _mock_call(method: str, params=None, timeout: float = 30.0):
                nonlocal push_calls
                assert method == "fs.stream_push"
                push_calls += 1
                sid = params["stream_id"]
                s = int(params["start"])
                e = int(params["end"])

                async def _push():
                    if push_calls == 1:
                        # Wrong peer must get 403
                        bad = await client.post(f"/api/stream/{sid}", data=b"evil", headers=hdr_b)
                        assert bad.status == 403
                        # First push intentionally drops halfway through!
                        half = s + 400_000
                        await client.post(f"/api/stream/{sid}", data=payload[s:half], headers=hdr_a)
                    else:
                        await client.post(f"/api/stream/{sid}", data=payload[s : e + 1], headers=hdr_a)

                asyncio.create_task(_push())
                return {"ok": True}

            rpc_a.call = _mock_call  # type: ignore[method-assign]
            from noborders.mac.server import ConnectedPhonePeer

            hub.connected_peers[peer_a.peer_id] = ConnectedPhonePeer(
                peer_id=peer_a.peer_id,
                name=peer_a.name,
                platform="android",
                transport="lan",
                rpc=rpc_a,
                device_info={"platform": "android", "binary_stream": True},
            )
            received = bytearray()
            async for chunk in hub.stream_peer_file_range(peer_a.peer_id, "internal/big.mkv", 0, len(payload) - 1):
                received.extend(chunk)
            assert push_calls == 2
            assert bytes(received) == payload

            # Unknown stream_id returns 404
            nf = await client.post("/api/stream/nonexistent-id", data=b"x", headers=hdr_a)
            assert nf.status == 404

            # 3) Bounded binary slices (prevents multi-GB orphaned pushes on seek) & immediate cleanup on aclose()
            slice_ranges: list[tuple[int, int]] = []

            async def _slice_call(method: str, params=None, timeout: float = 30.0):
                if method == "fs.read_chunk":
                    import base64
                    off = int(params["offset"])
                    ln = int(params["length"])
                    chunk_bytes = payload[off : off + ln]
                    return {"data_b64": base64.b64encode(chunk_bytes).decode("ascii")}
                assert method == "fs.stream_push"
                sid = params["stream_id"]
                s = int(params["start"])
                e = int(params["end"])
                slice_ranges.append((s, e))

                async def _push_slice():
                    await client.post(f"/api/stream/{sid}", data=payload[s : e + 1], headers=hdr_a)

                asyncio.create_task(_push_slice())
                return {"ok": True}

            rpc_a.call = _slice_call  # type: ignore[method-assign]
            sliced_received = bytearray()
            async for chunk in hub.stream_peer_file_range(
                peer_a.peer_id,
                "internal/big.mkv",
                0,
                len(payload) - 1,
                binary_slice_bytes=512 * 1024,
            ):
                sliced_received.extend(chunk)
            assert len(slice_ranges) == 2
            assert all((e - s + 1) <= 512 * 1024 for s, e in slice_ranges)
            assert bytes(sliced_received) == payload

            gen = hub.stream_peer_file_range(
                peer_a.peer_id,
                "internal/big.mkv",
                0,
                len(payload) - 1,
                binary_slice_bytes=512 * 1024,
            )
            first_chunk = await gen.__anext__()
            assert len(first_chunk) > 0
            await gen.aclose()
            assert not hub._pending_streams

    asyncio.run(_run())


def test_webdav_returns_503_when_peer_temporarily_offline(tmp_path) -> None:
    async def _run() -> None:
        cfg = MacConfig(
            state_dir=tmp_path / "state",
            roots=[RootSpec(id="downloads", name="Downloads", path=tmp_path)],
            enable_tls=False,
            enable_webdav=True,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            discovery_port=0,
        )
        hub = MacHubServer(cfg)
        dav_server = TestServer(hub.webdav_app)
        async with TestClient(dav_server) as dav_client:
            resp = await dav_client.request("PROPFIND", "/webdav/ghost/internal", headers={"Depth": "0"})
            assert resp.status == 503
            assert resp.headers.get("Retry-After") == "1"

    asyncio.run(_run())

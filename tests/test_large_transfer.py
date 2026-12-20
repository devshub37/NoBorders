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

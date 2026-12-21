"""Tests for zero-dependency Matroska (.mkv) -> HLS v7 fMP4 transmuxer and WebDAV mount safety."""

from __future__ import annotations

import asyncio
from pathlib import Path
import struct

import pytest

from noborders.core.mkv_hls import (
    MkvHlsCache,
    UnsupportedMkvError,
    build_media_segment_m4s,
    index_mkv,
    render_hls_playlist,
)
from noborders.mac.server import MacHubServer


def _vint_size(n: int) -> bytes:
    if n < 0x7F:
        return bytes([0x80 | n])
    if n < 0x3FFF:
        return struct.pack(">H", 0x4000 | n)
    return struct.pack(">I", 0x20000000 | n)


def _el(eid: bytes, payload: bytes) -> bytes:
    return eid + _vint_size(len(payload)) + payload


def _uint_el(eid: bytes, value: int, width: int = 1) -> bytes:
    return _el(eid, value.to_bytes(width, "big"))


def _build_synthetic_mkv(*, video_codec: bytes = b"V_MPEG4/ISO/AVC", audio_codec: bytes = b"A_AAC") -> bytes:
    ebml = _el(
        b"\x1a\x45\xdf\xa3",
        _uint_el(b"\x42\x86", 1) + _el(b"\x42\x82", b"matroska") + _uint_el(b"\x42\x87", 4),
    )
    info = _el(
        b"\x15\x49\xa9\x66",
        _uint_el(b"\x2a\xd7\xb1", 1_000_000, 4) + _el(b"\x44\x89", struct.pack(">d", 12000.0)),
    )
    avcc = bytes.fromhex("0164002affe1001e6764002aacd940780227e5c05a808080a0000003002000000601e30632c001000468ef3cb0")
    aac_cfg = bytes.fromhex("2b318800")
    v_track = _el(
        b"\xae",
        _uint_el(b"\xd7", 1)
        + _uint_el(b"\x83", 1)
        + _el(b"\x86", video_codec)
        + _el(b"\x63\xa2", avcc)
        + _uint_el(b"\x23\xe3\x83", 41_666_667, 4)
        + _el(b"\xe0", _uint_el(b"\xb0", 1920, 2) + _uint_el(b"\xba", 1080, 2)),
    )
    a_track = _el(
        b"\xae",
        _uint_el(b"\xd7", 2)
        + _uint_el(b"\x83", 2)
        + _el(b"\x86", audio_codec)
        + _el(b"\x63\xa2", aac_cfg)
        + _el(b"\xe1", _el(b"\xb5", struct.pack(">f", 24000.0)) + _uint_el(b"\x9f", 6)),
    )
    tracks = _el(b"\x16\x54\xae\x6b", v_track + a_track)

    def _sb(track_num: int, rel_ts: int, kf: bool, data: bytes) -> bytes:
        hdr = bytes([0x80 | track_num]) + struct.pack(">hB", rel_ts, 0x80 if kf else 0x00)
        return _el(b"\xa3", hdr + data)

    # Cluster 0 with B-frames (non-monotonic PTS: 0, 167, 42, 83, 125) and Xiph-laced audio
    laced_audio = bytes([1, 4]) + b"\x11\x22\x33\x44" + b"\x55\x66\x77\x88\x99"
    cl0 = _el(
        b"\x1f\x43\xb6\x75",
        _uint_el(b"\xe7", 0, 4)
        + _sb(1, 0, True, b"\x00\x00\x00\x04ABCD")
        + _sb(1, 167, False, b"\x00\x00\x00\x04EFGH")
        + _sb(1, 42, False, b"\x00\x00\x00\x04IJKL")
        + _sb(1, 83, False, b"\x00\x00\x00\x04MNOP")
        + _sb(1, 125, False, b"\x00\x00\x00\x04QRST")
        + _el(b"\xa3", bytes([0x82]) + struct.pack(">hB", 0, 0x82) + laced_audio),  # Xiph lacing
    )
    cl1 = _el(
        b"\x1f\x43\xb6\x75",
        _uint_el(b"\xe7", 7000, 4)
        + _sb(1, 0, True, b"\x00\x00\x00\x04UVWX")
        + _sb(2, 0, True, b"\xaa\xbb\xcc\xdd"),
    )

    info_rel = 0
    tracks_rel = len(info)
    # Build SeekHead after knowing fixed lengths: reserve 64-byte SeekHead slot via Void or compute iteratively
    dummy_cues_pos = len(info) + len(tracks) + len(cl0) + len(cl1)
    def _make_seek(sid: bytes, pos: int) -> bytes:
        return _el(b"\x4d\xbb", _el(b"\x53\xab", sid) + _uint_el(b"\x53\xac", pos, 4))

    def _make_cues(c0: int, c1: int) -> bytes:
        cp0 = _el(b"\xbb", _uint_el(b"\xb3", 0, 4) + _el(b"\xb7", _uint_el(b"\xf7", 1) + _uint_el(b"\xf1", c0, 4)))
        cp1 = _el(b"\xbb", _uint_el(b"\xb3", 7000, 4) + _el(b"\xb7", _uint_el(b"\xf7", 1) + _uint_el(b"\xf1", c1, 4)))
        return _el(b"\x1c\x53\xbb\x6b", cp0 + cp1)

    sh_len = len(
        _el(
            b"\x11\x4d\x9b\x74",
            _make_seek(b"\x15\x49\xa9\x66", 0)
            + _make_seek(b"\x16\x54\xae\x6b", 0)
            + _make_seek(b"\x1c\x53\xbb\x6b", dummy_cues_pos),
        )
    )
    info_rel = sh_len
    tracks_rel = info_rel + len(info)
    cl0_rel = tracks_rel + len(tracks)
    cl1_rel = cl0_rel + len(cl0)
    cues_rel = cl1_rel + len(cl1)
    seek_head = _el(
        b"\x11\x4d\x9b\x74",
        _make_seek(b"\x15\x49\xa9\x66", info_rel)
        + _make_seek(b"\x16\x54\xae\x6b", tracks_rel)
        + _make_seek(b"\x1c\x53\xbb\x6b", cues_rel),
    )
    assert len(seek_head) == sh_len
    seg_body = seek_head + info + tracks + cl0 + cl1 + _make_cues(cl0_rel, cl1_rel)
    return ebml + _el(b"\x18\x53\x80\x67", seg_body)


def test_mkv_hls_roundtrip_and_bframes():
    data = _build_synthetic_mkv()

    async def reader(start: int, length: int) -> bytes:
        return data[start:start + length]

    async def _run():
        cache = MkvHlsCache()
        idx, init_mp4 = await cache.get_or_build(("t", "a.mkv", len(data), 1.0), len(data), reader)
        assert idx.video_track is not None and idx.video_track.mp4_codec == "avc1"
        assert idx.audio_track is not None and idx.audio_track.mp4_codec == "mp4a"
        assert len(idx.segments) == 2
        assert b"ftyp" in init_mp4 and b"moov" in init_mp4 and b"avcC" in init_mp4 and b"esds" in init_mp4

        m3u8 = render_hls_playlist(idx, "?path=a.mkv&token=tok")
        assert "#EXT-X-VERSION:7" in m3u8
        assert '#EXT-X-MAP:URI="init.mp4?path=a.mkv&token=tok"' in m3u8
        assert "seg_0.m4s?path=a.mkv&token=tok" in m3u8
        assert "seg_1.m4s?path=a.mkv&token=tok" in m3u8
        assert "#EXT-X-ENDLIST" in m3u8

        seg0 = build_media_segment_m4s(idx, 0, data[idx.segments[0].start_off:idx.segments[0].end_off])
        seg1 = build_media_segment_m4s(idx, 1, data[idx.segments[1].start_off:idx.segments[1].end_off])
        assert b"styp" in seg0 and b"moof" in seg0 and b"mdat" in seg0
        assert b"ABCD" in seg0 and b"QRST" in seg0 and b"\x11\x22\x33\x44" in seg0 and b"\x55\x66\x77\x88\x99" in seg0
        assert b"UVWX" in seg1 and b"\xaa\xbb\xcc\xdd" in seg1

        # Verify signed composition time offset exists in video trun v1 (flags 0x000F01)
        assert struct.pack(">I", (1 << 24) | 0x000F01) in seg0
        # Verify baseMediaDecodeTime in seg1 is 7000ms * 90000/1000 = 630000
        assert struct.pack(">Q", 630_000) in seg1

    asyncio.run(_run())


def test_mkv_hls_rejects_unsupported_codecs():
    data = _build_synthetic_mkv(video_codec=b"V_VP9", audio_codec=b"A_DTS")

    async def reader(start: int, length: int) -> bytes:
        return data[start:start + length]

    with pytest.raises(UnsupportedMkvError):
        asyncio.run(index_mkv(len(data), reader))


def test_safe_mount_key_does_not_call_resolve_on_mount_leaf(monkeypatch):
    called_on = []
    orig_resolve = Path.resolve

    def tracked_resolve(self, *args, **kwargs):
        called_on.append(self.name)
        return orig_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", tracked_resolve)
    mp = Path("/tmp/NoBordersTestDrives/V2240")
    key = MacHubServer._safe_mount_key(mp)
    assert key.endswith("V2240")
    assert "V2240" not in called_on

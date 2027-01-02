"""Zero-dependency pure-Python Matroska (.mkv) -> HLS v7 fragmented MP4 transmuxer.

Enables instant streaming and seeking of large H.264/HEVC + AAC/MP3 MKV files
(including multi-GB movies/series) inside Apple AVPlayer (macOS/iOS) and browsers
without downloading the whole file or requiring ffmpeg/VLC.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import math
import struct
from typing import Awaitable, Callable, Optional
import zlib


RangeReader = Callable[[int, int], Awaitable[bytes]]

# EBML / Matroska element IDs
_ID_EBML = 0x1A45DFA3
_ID_SEGMENT = 0x18538067
_ID_SEEK_HEAD = 0x114D9B74
_ID_SEEK = 0x4DBB
_ID_SEEK_ID = 0x53AB
_ID_SEEK_POS = 0x53AC
_ID_INFO = 0x1549A966
_ID_TIMESTAMP_SCALE = 0x2AD7B1
_ID_DURATION = 0x4489
_ID_TRACKS = 0x1654AE6B
_ID_TRACK_ENTRY = 0xAE
_ID_TRACK_NUMBER = 0xD7
_ID_TRACK_TYPE = 0x83
_ID_DEFAULT_DURATION = 0x23E383
_ID_CODEC_ID = 0x86
_ID_CODEC_PRIVATE = 0x63A2
_ID_VIDEO = 0xE0
_ID_PIXEL_WIDTH = 0xB0
_ID_PIXEL_HEIGHT = 0xBA
_ID_DISPLAY_WIDTH = 0x54B0
_ID_DISPLAY_HEIGHT = 0x54BA
_ID_AUDIO = 0xE1
_ID_SAMPLING_FREQ = 0xB5
_ID_OUTPUT_SAMPLING_FREQ = 0x78B5
_ID_CHANNELS = 0x9F
_ID_CONTENT_ENCODINGS = 0x6D80
_ID_CONTENT_ENCODING = 0x6240
_ID_CONTENT_COMPRESSION = 0x5034
_ID_CONTENT_COMP_ALGO = 0x4254
_ID_CONTENT_COMP_SETTINGS = 0x4255
_ID_CLUSTER = 0x1F43B675
_ID_CLUSTER_TIMESTAMP = 0xE7
_ID_SIMPLE_BLOCK = 0xA3
_ID_BLOCK_GROUP = 0xA0
_ID_BLOCK = 0xA1
_ID_BLOCK_DURATION = 0x9B
_ID_CUES = 0x1C53BB6B
_ID_CUE_POINT = 0xBB
_ID_CUE_TIME = 0xB3
_ID_CUE_TRACK_POSITIONS = 0xB7
_ID_CUE_TRACK = 0xF7
_ID_CUE_CLUSTER_POS = 0xF1
_ID_TAGS = 0x1254C367
_ID_CHAPTERS = 0x1043A770
_ID_ATTACHMENTS = 0x1941A469

_VIDEO_CODECS = {
    "V_MPEG4/ISO/AVC": "avc1",
    "V_MPEGH/ISO/HEVC": "hvc1",
}
_AAC_CODECS = {
    "A_AAC",
    "A_AAC/MPEG4/LC",
    "A_AAC/MPEG4/LC/SBR",
    "A_AAC/MPEG4/MAIN",
    "A_AAC/MPEG4/SSR",
    "A_AAC/MPEG4/LTP",
    "A_AAC/MPEG2/LC",
    "A_AAC/MPEG2/LC/SBR",
    "A_AAC/MPEG2/MAIN",
    "A_AAC/MPEG2/SSR",
}
_MP3_CODECS = {"A_MPEG/L3"}

_AAC_SAMPLE_RATES = [
    96000, 88200, 64000, 48000, 44100, 32000,
    24000, 22050, 16000, 12000, 11025, 8000, 7350,
]


class UnsupportedMkvError(ValueError):
    """Raised when an MKV cannot be losslessly transmuxed for AVPlayer/browser."""


@dataclass
class MkvTrack:
    number: int
    track_type: int  # 1=video, 2=audio, 17=subtitle
    codec_id: str
    codec_private: bytes = b""
    default_duration_ns: int = 0
    width: int = 0
    height: int = 0
    display_width: int = 0
    display_height: int = 0
    sample_rate: float = 0.0
    output_sample_rate: float = 0.0
    channels: int = 2
    comp_algo: Optional[int] = None
    comp_settings: bytes = b""
    mp4_codec: str = ""
    mp4_track_id: int = 0


@dataclass
class MkvSegmentSpec:
    index: int
    start_off: int
    end_off: int
    start_ns: int
    duration_sec: float


@dataclass
class MkvIndex:
    file_size: int
    segment_data_off: int
    data_end_off: int
    timestamp_scale_ns: int
    duration_ns: int
    video_track: Optional[MkvTrack]
    audio_track: Optional[MkvTrack]
    segments: list[MkvSegmentSpec] = field(default_factory=list)
    target_duration: int = 6


# ---------------------------------------------------------------------------
# Low-level EBML helpers
# ---------------------------------------------------------------------------

def _read_ebml_id(buf: bytes, pos: int, end: int) -> tuple[int, int]:
    if pos >= end:
        raise EOFError
    b0 = buf[pos]
    for ln in range(1, 5):
        if b0 & (0x80 >> (ln - 1)):
            if pos + ln > end:
                raise EOFError
            return int.from_bytes(buf[pos:pos + ln], "big"), pos + ln
    raise ValueError(f"Invalid EBML ID byte {b0:#x} at {pos}")


def _read_ebml_vint(buf: bytes, pos: int, end: int, *, allow_unknown: bool = False) -> tuple[int, int]:
    if pos >= end:
        raise EOFError
    b0 = buf[pos]
    for ln in range(1, 9):
        mask = 0x80 >> (ln - 1)
        if b0 & mask:
            if pos + ln > end:
                raise EOFError
            val = int.from_bytes(bytes([b0 & (mask - 1)]) + buf[pos + 1:pos + ln], "big")
            if allow_unknown and val == (1 << (7 * ln)) - 1:
                return -1, pos + ln
            return val, pos + ln
    raise ValueError(f"Invalid EBML vint byte {b0:#x} at {pos}")


def _read_uint(buf: bytes, start: int, end: int) -> int:
    return int.from_bytes(buf[start:end], "big") if end > start else 0


def _read_float(buf: bytes, start: int, end: int) -> float:
    ln = end - start
    if ln == 4:
        return struct.unpack(">f", buf[start:end])[0]
    if ln == 8:
        return struct.unpack(">d", buf[start:end])[0]
    return 0.0


def _parse_ebml_children(buf: bytes, start: int, end: int):
    pos = start
    while pos < end:
        try:
            eid, p1 = _read_ebml_id(buf, pos, end)
            sz, p2 = _read_ebml_vint(buf, p1, end, allow_unknown=True)
        except (EOFError, ValueError):
            break
        if sz < 0:
            nxt = end
        else:
            nxt = min(end, p2 + sz)
            if p2 + sz > end:
                yield eid, p2, nxt, False
                break
        yield eid, p2, nxt, True
        pos = nxt


def _parse_info(buf: bytes, start: int, end: int) -> tuple[int, int]:
    ts_scale = 1_000_000
    duration_raw = 0.0
    for eid, s, e, complete in _parse_ebml_children(buf, start, end):
        if not complete:
            continue
        if eid == _ID_TIMESTAMP_SCALE:
            ts_scale = _read_uint(buf, s, e) or 1_000_000
        elif eid == _ID_DURATION:
            duration_raw = _read_float(buf, s, e)
    duration_ns = int(round(duration_raw * ts_scale)) if duration_raw > 0 else 0
    return ts_scale, duration_ns


def _parse_content_encodings(buf: bytes, start: int, end: int) -> tuple[Optional[int], bytes]:
    algo: Optional[int] = None
    settings = b""
    for eid, s, e, complete in _parse_ebml_children(buf, start, end):
        if not complete or eid != _ID_CONTENT_ENCODING:
            continue
        for ceid, cs, ce, ccomplete in _parse_ebml_children(buf, s, e):
            if not ccomplete or ceid != _ID_CONTENT_COMPRESSION:
                continue
            algo = 0  # Matroska default ContentCompAlgo is zlib (0)
            for peid, ps, pe, pcomplete in _parse_ebml_children(buf, cs, ce):
                if not pcomplete:
                    continue
                if peid == _ID_CONTENT_COMP_ALGO:
                    algo = _read_uint(buf, ps, pe)
                elif peid == _ID_CONTENT_COMP_SETTINGS:
                    settings = buf[ps:pe]
            return algo, settings
    return algo, settings


def _parse_tracks(buf: bytes, start: int, end: int) -> list[MkvTrack]:
    tracks: list[MkvTrack] = []
    for eid, s, e, complete in _parse_ebml_children(buf, start, end):
        if not complete or eid != _ID_TRACK_ENTRY:
            continue
        tnum = 0
        ttype = 0
        codec_id = ""
        codec_priv = b""
        def_dur = 0
        w = h = dw = dh = 0
        sr = osr = 0.0
        ch = 2
        comp_algo: Optional[int] = None
        comp_settings = b""
        for teid, ts, te, tcomplete in _parse_ebml_children(buf, s, e):
            if not tcomplete:
                continue
            if teid == _ID_TRACK_NUMBER:
                tnum = _read_uint(buf, ts, te)
            elif teid == _ID_TRACK_TYPE:
                ttype = _read_uint(buf, ts, te)
            elif teid == _ID_DEFAULT_DURATION:
                def_dur = _read_uint(buf, ts, te)
            elif teid == _ID_CODEC_ID:
                codec_id = buf[ts:te].decode("ascii", errors="ignore").strip("\x00 ")
            elif teid == _ID_CODEC_PRIVATE:
                codec_priv = buf[ts:te]
            elif teid == _ID_VIDEO:
                for veid, vs, ve, vc in _parse_ebml_children(buf, ts, te):
                    if not vc:
                        continue
                    if veid == _ID_PIXEL_WIDTH:
                        w = _read_uint(buf, vs, ve)
                    elif veid == _ID_PIXEL_HEIGHT:
                        h = _read_uint(buf, vs, ve)
                    elif veid == _ID_DISPLAY_WIDTH:
                        dw = _read_uint(buf, vs, ve)
                    elif veid == _ID_DISPLAY_HEIGHT:
                        dh = _read_uint(buf, vs, ve)
            elif teid == _ID_AUDIO:
                for aeid, as_, ae, ac in _parse_ebml_children(buf, ts, te):
                    if not ac:
                        continue
                    if aeid == _ID_SAMPLING_FREQ:
                        sr = _read_float(buf, as_, ae)
                    elif aeid == _ID_OUTPUT_SAMPLING_FREQ:
                        osr = _read_float(buf, as_, ae)
                    elif aeid == _ID_CHANNELS:
                        ch = _read_uint(buf, as_, ae) or 2
            elif teid == _ID_CONTENT_ENCODINGS:
                comp_algo, comp_settings = _parse_content_encodings(buf, ts, te)
        if tnum > 0 and codec_id:
            tracks.append(
                MkvTrack(
                    number=tnum,
                    track_type=ttype,
                    codec_id=codec_id,
                    codec_private=codec_priv,
                    default_duration_ns=def_dur,
                    width=w,
                    height=h,
                    display_width=dw or w,
                    display_height=dh or h,
                    sample_rate=sr or 48000.0,
                    output_sample_rate=osr or sr or 48000.0,
                    channels=ch,
                    comp_algo=comp_algo,
                    comp_settings=comp_settings,
                )
            )
    return tracks


def _parse_seek_head(buf: bytes, start: int, end: int) -> dict[int, int]:
    positions: dict[int, int] = {}
    for eid, s, e, complete in _parse_ebml_children(buf, start, end):
        if not complete or eid != _ID_SEEK:
            continue
        sid = None
        spos = None
        for ceid, cs, ce, cc in _parse_ebml_children(buf, s, e):
            if not cc:
                continue
            if ceid == _ID_SEEK_ID:
                sid = _read_uint(buf, cs, ce)
            elif ceid == _ID_SEEK_POS:
                spos = _read_uint(buf, cs, ce)
        if sid is not None and spos is not None and sid not in positions:
            positions[sid] = spos
    return positions


def _parse_cues(buf: bytes, seg_data_off: int, ts_scale_ns: int, prefer_track: Optional[int]) -> list[tuple[int, int]]:
    if len(buf) < 4:
        return []
    try:
        eid, p1 = _read_ebml_id(buf, 0, len(buf))
        sz, p2 = _read_ebml_vint(buf, p1, len(buf), allow_unknown=True)
    except (EOFError, ValueError):
        return []
    if eid != _ID_CUES:
        return []
    end = len(buf) if sz < 0 else min(len(buf), p2 + sz)
    points: dict[int, int] = {}
    for ceid, cs, ce, cc in _parse_ebml_children(buf, p2, end):
        if not cc or ceid != _ID_CUE_POINT:
            continue
        cue_time = None
        preferred_pos = None
        fallback_pos = None
        for peid, ps, pe, pc in _parse_ebml_children(buf, cs, ce):
            if not pc:
                continue
            if peid == _ID_CUE_TIME:
                cue_time = _read_uint(buf, ps, pe)
            elif peid == _ID_CUE_TRACK_POSITIONS:
                ctrack = None
                cpos = None
                for teid, ts, te, tc in _parse_ebml_children(buf, ps, pe):
                    if not tc:
                        continue
                    if teid == _ID_CUE_TRACK:
                        ctrack = _read_uint(buf, ts, te)
                    elif teid == _ID_CUE_CLUSTER_POS:
                        cpos = _read_uint(buf, ts, te)
                if cpos is not None:
                    if fallback_pos is None:
                        fallback_pos = cpos
                    if prefer_track is not None and ctrack == prefer_track:
                        preferred_pos = cpos
        chosen = preferred_pos if preferred_pos is not None else fallback_pos
        if cue_time is not None and chosen is not None:
            abs_off = seg_data_off + chosen
            t_ns = cue_time * ts_scale_ns
            if abs_off not in points or t_ns < points[abs_off]:
                points[abs_off] = t_ns
    return sorted(((t_ns, off) for off, t_ns in points.items()), key=lambda x: (x[1], x[0]))


def _build_segments(
    cues: list[tuple[int, int]],
    first_cluster_off: int,
    data_end_off: int,
    duration_ns: int,
    target_sec: float = 6.0,
) -> tuple[list[MkvSegmentSpec], int]:
    cleaned: list[tuple[int, int]] = []
    for t_ns, off in cues:
        if off < first_cluster_off or off >= data_end_off:
            continue
        if cleaned and off <= cleaned[-1][1]:
            continue
        cleaned.append((t_ns, off))

    if not cleaned:
        if data_end_off <= first_cluster_off:
            raise UnsupportedMkvError("No clusters found in MKV file")
        dur_sec = max(1.0, duration_ns / 1_000_000_000.0) if duration_ns > 0 else target_sec
        return [MkvSegmentSpec(0, first_cluster_off, data_end_off, 0, dur_sec)], max(1, math.ceil(dur_sec))

    if cleaned[0][1] > first_cluster_off:
        cleaned.insert(0, (0, first_cluster_off))

    target_ns = int(target_sec * 1_000_000_000)
    # Pick cue boundaries ~target_sec apart while never merging across huge byte ranges (> 32 MB)
    max_seg_bytes = 32 * 1024 * 1024
    chosen: list[tuple[int, int]] = [cleaned[0]]
    for t_ns, off in cleaned[1:]:
        prev_t, prev_off = chosen[-1]
        if (t_ns - prev_t) >= target_ns or (off - prev_off) >= max_seg_bytes:
            chosen.append((t_ns, off))

    segs: list[MkvSegmentSpec] = []
    for i, (t_ns, off) in enumerate(chosen):
        if i + 1 < len(chosen):
            next_t, next_off = chosen[i + 1]
            dur_ns = max(100_000_000, next_t - t_ns)
            end_off = next_off
        else:
            dur_ns = max(100_000_000, (duration_ns - t_ns) if duration_ns > t_ns else target_ns)
            end_off = data_end_off
        if end_off > off:
            segs.append(MkvSegmentSpec(i, off, end_off, t_ns, dur_ns / 1_000_000_000.0))

    if not segs:
        raise UnsupportedMkvError("Could not build HLS segments from MKV cues")
    max_dur = max(s.duration_sec for s in segs)
    return segs, max(1, math.ceil(max_dur))


def _synthesize_aac_config(sample_rate: float, channels: int) -> bytes:
    sr_int = int(round(sample_rate)) or 48000
    try:
        sr_idx = _AAC_SAMPLE_RATES.index(sr_int)
    except ValueError:
        sr_idx = 3  # 48000 Hz fallback
    ch = max(1, min(7, channels))
    val = (2 << 11) | (sr_idx << 7) | (ch << 3)
    return struct.pack(">H", val)


def _select_compatible_tracks(tracks: list[MkvTrack]) -> tuple[Optional[MkvTrack], Optional[MkvTrack]]:
    video: Optional[MkvTrack] = None
    audio: Optional[MkvTrack] = None
    for t in tracks:
        if t.comp_algo not in (None, 0, 3):
            continue
        if t.track_type == 1 and video is None and t.codec_id in _VIDEO_CODECS:
            mp4_codec = _VIDEO_CODECS[t.codec_id]
            if mp4_codec == "avc1" and len(t.codec_private) >= 7:
                t.mp4_codec = mp4_codec
                video = t
            elif mp4_codec == "hvc1" and len(t.codec_private) >= 23:
                t.mp4_codec = mp4_codec
                video = t
        elif t.track_type == 2 and audio is None:
            if t.codec_id in _AAC_CODECS:
                t.mp4_codec = "mp4a"
                if not t.codec_private:
                    t.codec_private = _synthesize_aac_config(t.sample_rate, t.channels)
                audio = t
            elif t.codec_id in _MP3_CODECS:
                t.mp4_codec = "mp3"
                audio = t
    if video is None and audio is None:
        codecs = ", ".join(sorted({t.codec_id for t in tracks if t.track_type in (1, 2)})) or "none"
        raise UnsupportedMkvError(
            f"MKV codecs ({codecs}) are not natively supported here; open in VLC or another external player."
        )
    if video is not None and audio is not None:
        video.mp4_track_id = 1
        audio.mp4_track_id = 2
    elif video is not None:
        video.mp4_track_id = 1
    elif audio is not None:
        audio.mp4_track_id = 1
    return video, audio


async def index_mkv(file_size: int, read_range: RangeReader, *, target_seg_sec: float = 6.0) -> MkvIndex:
    if file_size < 64:
        raise UnsupportedMkvError("File is too small to be a valid MKV")

    head_len = min(file_size, 131072)
    head = await read_range(0, head_len)
    if len(head) < 12 or head[:4] != b"\x1a\x45\xdf\xa3":
        raise UnsupportedMkvError("Not a valid Matroska/EBML file")

    pos = 0
    ebml_id, p1 = _read_ebml_id(head, pos, len(head))
    ebml_sz, p2 = _read_ebml_vint(head, p1, len(head), allow_unknown=True)
    if ebml_id != _ID_EBML or ebml_sz < 0:
        raise UnsupportedMkvError("Invalid EBML header")
    seg_pos = p2 + ebml_sz
    seg_id, sp1 = _read_ebml_id(head, seg_pos, len(head))
    seg_sz, seg_data_off = _read_ebml_vint(head, sp1, len(head), allow_unknown=True)
    if seg_id != _ID_SEGMENT:
        raise UnsupportedMkvError("Missing Matroska Segment")
    seg_end_off = file_size if seg_sz < 0 else min(file_size, seg_data_off + seg_sz)

    seek_positions: dict[int, int] = {}
    ts_scale_ns = 1_000_000
    duration_ns = 0
    tracks: list[MkvTrack] = []
    first_cluster_off: Optional[int] = None
    cues_off: Optional[int] = None
    data_end_off = seg_end_off

    for eid, s, e, complete in _parse_ebml_children(head, seg_data_off, len(head)):
        if eid == _ID_CLUSTER and first_cluster_off is None:
            # Determine actual element header start: re-walk is cheaper via storing prev pos,
            # or simply step back over id+size from head.
            first_cluster_off = _find_element_start(head, seg_data_off, s, _ID_CLUSTER)
            break
        if not complete:
            continue
        if eid == _ID_SEEK_HEAD:
            seek_positions.update(_parse_seek_head(head, s, e))
        elif eid == _ID_INFO:
            ts_scale_ns, duration_ns = _parse_info(head, s, e)
        elif eid == _ID_TRACKS:
            tracks = _parse_tracks(head, s, e)
        elif eid == _ID_CUES:
            cues_off = _find_element_start(head, seg_data_off, s, _ID_CUES)

    async def _fetch_section(rel_pos: int, max_len: int = 1024 * 1024) -> bytes:
        abs_off = seg_data_off + rel_pos
        if abs_off >= file_size:
            return b""
        return await read_range(abs_off, min(max_len, file_size - abs_off))

    # Fetch Info/Tracks from SeekHead if not in the initial 128 KB window
    if duration_ns == 0 and _ID_INFO in seek_positions:
        raw = await _fetch_section(seek_positions[_ID_INFO], 65536)
        if len(raw) > 4:
            eid, p1 = _read_ebml_id(raw, 0, len(raw))
            sz, p2 = _read_ebml_vint(raw, p1, len(raw), allow_unknown=True)
            if eid == _ID_INFO:
                ts_scale_ns, duration_ns = _parse_info(raw, p2, len(raw) if sz < 0 else min(len(raw), p2 + sz))

    if not tracks and _ID_TRACKS in seek_positions:
        raw = await _fetch_section(seek_positions[_ID_TRACKS], 512 * 1024)
        if len(raw) > 4:
            eid, p1 = _read_ebml_id(raw, 0, len(raw))
            sz, p2 = _read_ebml_vint(raw, p1, len(raw), allow_unknown=True)
            if eid == _ID_TRACKS:
                tracks = _parse_tracks(raw, p2, len(raw) if sz < 0 else min(len(raw), p2 + sz))

    video_track, audio_track = _select_compatible_tracks(tracks)

    if cues_off is None and _ID_CUES in seek_positions:
        cues_off = seg_data_off + seek_positions[_ID_CUES]

    for meta_id in (_ID_CUES, _ID_TAGS, _ID_CHAPTERS, _ID_ATTACHMENTS):
        if meta_id in seek_positions:
            cand = seg_data_off + seek_positions[meta_id]
            if first_cluster_off is None or cand > first_cluster_off:
                data_end_off = min(data_end_off, cand)

    if first_cluster_off is None:
        # Rare MKV with >128 KB of Attachments/fonts before the first Cluster
        scan_off = seg_data_off
        while scan_off < min(file_size, seg_data_off + 16 * 1024 * 1024):
            chunk = await read_range(scan_off, min(256 * 1024, file_size - scan_off))
            if not chunk:
                break
            rel = 0
            found = False
            while rel < len(chunk) - 4:
                try:
                    eid, p1 = _read_ebml_id(chunk, rel, len(chunk))
                    sz, p2 = _read_ebml_vint(chunk, p1, len(chunk), allow_unknown=True)
                except (EOFError, ValueError):
                    break
                if eid == _ID_CLUSTER:
                    first_cluster_off = scan_off + rel
                    found = True
                    break
                if sz < 0:
                    break
                rel = p2 + sz
            if found:
                break
            if rel == 0:
                break
            scan_off += rel

    if first_cluster_off is None:
        raise UnsupportedMkvError("Could not locate Matroska video clusters")

    cues: list[tuple[int, int]] = []
    if cues_off is not None and cues_off < file_size:
        cues_head = await read_range(cues_off, min(16, file_size - cues_off))
        if len(cues_head) >= 4:
            try:
                ceid, cp1 = _read_ebml_id(cues_head, 0, len(cues_head))
                csz, cp2 = _read_ebml_vint(cues_head, cp1, len(cues_head), allow_unknown=True)
                if ceid == _ID_CUES:
                    want = min(file_size - cues_off, (cp2 + csz) if csz > 0 else 4 * 1024 * 1024)
                    want = min(want, 8 * 1024 * 1024)
                    cues_raw = await read_range(cues_off, want)
                    prefer = video_track.number if video_track else (audio_track.number if audio_track else None)
                    cues = _parse_cues(cues_raw, seg_data_off, ts_scale_ns, prefer)
            except (EOFError, ValueError):
                pass

    if not cues and (data_end_off - first_cluster_off) > 64 * 1024 * 1024:
        raise UnsupportedMkvError("Large MKV lacks a Cues seek index; open in VLC or another external player.")

    segments, target_dur = _build_segments(cues, first_cluster_off, data_end_off, duration_ns, target_seg_sec)
    return MkvIndex(
        file_size=file_size,
        segment_data_off=seg_data_off,
        data_end_off=data_end_off,
        timestamp_scale_ns=ts_scale_ns,
        duration_ns=duration_ns,
        video_track=video_track,
        audio_track=audio_track,
        segments=segments,
        target_duration=target_dur,
    )


def _find_element_start(buf: bytes, min_off: int, data_start: int, target_id: int) -> int:
    # Check element ID bytes (1..4) + size vint (1..8) immediately preceding data_start
    for size_len in range(1, 9):
        for id_len in range(1, 5):
            cand = data_start - size_len - id_len
            if cand < min_off:
                continue
            try:
                eid, p1 = _read_ebml_id(buf, cand, data_start)
                if eid != target_id or p1 != cand + id_len:
                    continue
                _, p2 = _read_ebml_vint(buf, p1, data_start, allow_unknown=True)
                if p2 == data_start:
                    return cand
            except (EOFError, ValueError):
                continue
    return max(min_off, data_start - 8)


# ---------------------------------------------------------------------------
# ISO BMFF / fMP4 box builders
# ---------------------------------------------------------------------------

def _box(btype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


def _fullbox(btype: bytes, version: int, flags: int, payload: bytes) -> bytes:
    vf = struct.pack(">I", ((version & 0xFF) << 24) | (flags & 0xFFFFFF))
    return _box(btype, vf + payload)


def _descr(tag: int, payload: bytes) -> bytes:
    ln = len(payload)
    sz_bytes = bytearray()
    while True:
        b = ln & 0x7F
        ln >>= 7
        if sz_bytes:
            b |= 0x80
        sz_bytes.insert(0, b)
        if ln == 0:
            break
    return bytes([tag]) + bytes(sz_bytes) + payload


def _build_esds(track: MkvTrack) -> bytes:
    if track.mp4_codec == "mp3":
        oti = 0x6B
        dec_specific = b""
    else:
        oti = 0x40  # MPEG-4 Audio
        dec_specific = _descr(0x05, track.codec_private)
    dec_cfg = struct.pack(">BB3sII", oti, (0x05 << 2) | 1, b"\x00\x00\x00", 0, 0) + dec_specific
    es_desc = struct.pack(">HB", track.mp4_track_id, 0) + _descr(0x04, dec_cfg) + _descr(0x06, b"\x02")
    return _fullbox(b"esds", 0, 0, _descr(0x03, es_desc))


def _matrix_identity() -> bytes:
    return struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)


def _build_empty_stbl(sample_entry: bytes) -> bytes:
    stsd = _fullbox(b"stsd", 0, 0, struct.pack(">I", 1) + sample_entry)
    stts = _fullbox(b"stts", 0, 0, struct.pack(">I", 0))
    stsc = _fullbox(b"stsc", 0, 0, struct.pack(">I", 0))
    stsz = _fullbox(b"stsz", 0, 0, struct.pack(">II", 0, 0))
    stco = _fullbox(b"stco", 0, 0, struct.pack(">I", 0))
    return _box(b"stbl", stsd + stts + stsc + stsz + stco)


def _build_dinf() -> bytes:
    url_box = _fullbox(b"url ", 0, 1, b"")
    dref = _fullbox(b"dref", 0, 0, struct.pack(">I", 1) + url_box)
    return _box(b"dinf", dref)


def _build_hdlr(handler_type: bytes, name: bytes) -> bytes:
    return _fullbox(b"hdlr", 0, 0, struct.pack(">I4s12s", 0, handler_type, b"\x00" * 12) + name + b"\x00")


def _build_video_trak(track: MkvTrack) -> bytes:
    w = max(1, track.width or 1920)
    h = max(1, track.height or 1080)
    dw = max(1, track.display_width or w)
    dh = max(1, track.display_height or h)
    timescale = 90000
    tkhd = _fullbox(
        b"tkhd", 0, 3,
        struct.pack(">IIIII8sHHHH", 0, 0, track.mp4_track_id, 0, 0, b"\x00" * 8, 0, 0, 0, 0)
        + _matrix_identity()
        + struct.pack(">II", dw << 16, dh << 16),
    )
    mdhd = _fullbox(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, timescale, 0, 0x55C4, 0))
    hdlr = _build_hdlr(b"vide", b"VideoHandler")
    vmhd = _fullbox(b"vmhd", 0, 1, struct.pack(">HHHH", 0, 0, 0, 0))
    codec_box = _box(b"avcC" if track.mp4_codec == "avc1" else b"hvcC", track.codec_private)
    pasp_num = dw * h
    pasp_den = dh * w
    gcd = math.gcd(pasp_num, pasp_den) or 1
    pasp = _box(b"pasp", struct.pack(">II", pasp_num // gcd, pasp_den // gcd))
    entry_type = b"avc1" if track.mp4_codec == "avc1" else b"hvc1"
    sample_entry = _box(
        entry_type,
        struct.pack(">6sH16sHHIIIH32sHh", b"\x00" * 6, 1, b"\x00" * 16, w, h, 0x00480000, 0x00480000, 0, 1, b"\x00" * 32, 0x0018, -1)
        + codec_box
        + pasp,
    )
    minf = _box(b"minf", vmhd + _build_dinf() + _build_empty_stbl(sample_entry))
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    return _box(b"trak", tkhd + mdia)


def _audio_timescale(track: MkvTrack) -> int:
    return max(8000, int(round(track.sample_rate or 48000.0)))


def _build_audio_trak(track: MkvTrack) -> bytes:
    sr = _audio_timescale(track)
    ch = max(1, min(8, track.channels))
    tkhd = _fullbox(
        b"tkhd", 0, 3,
        struct.pack(">IIIII8sHHHH", 0, 0, track.mp4_track_id, 0, 0, b"\x00" * 8, 0, 0, 0x0100, 0)
        + _matrix_identity()
        + struct.pack(">II", 0, 0),
    )
    mdhd = _fullbox(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, sr, 0, 0x55C4, 0))
    hdlr = _build_hdlr(b"soun", b"SoundHandler")
    smhd = _fullbox(b"smhd", 0, 0, struct.pack(">HH", 0, 0))
    sr_fixed = min(65535, sr) << 16
    sample_entry = _box(
        b"mp4a",
        struct.pack(">6sH8sHHHHII", b"\x00" * 6, 1, b"\x00" * 8, ch, 16, 0, 0, sr_fixed, 0)[:28]
        + _build_esds(track),
    )
    minf = _box(b"minf", smhd + _build_dinf() + _build_empty_stbl(sample_entry))
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    return _box(b"trak", tkhd + mdia)


def build_init_mp4(index: MkvIndex) -> bytes:
    ftyp = _box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso5iso6mp41dash")
    next_tid = 1 + (1 if index.video_track else 0) + (1 if index.audio_track else 0)
    mvhd = _fullbox(
        b"mvhd", 1, 0,
        struct.pack(">QQIQIH10s", 0, 0, 1000, 0, 0x00010000, 0x0100, b"\x00" * 10)
        + _matrix_identity()
        + b"\x00" * 24
        + struct.pack(">I", next_tid),
    )
    traks = b""
    trexes = b""
    if index.video_track:
        traks += _build_video_trak(index.video_track)
        trexes += _fullbox(b"trex", 0, 0, struct.pack(">IIIII", index.video_track.mp4_track_id, 1, 0, 0, 0))
    if index.audio_track:
        traks += _build_audio_trak(index.audio_track)
        trexes += _fullbox(b"trex", 0, 0, struct.pack(">IIIII", index.audio_track.mp4_track_id, 1, 0, 0, 0))
    dur_ms = max(0, index.duration_ns // 1_000_000)
    mehd = _fullbox(b"mehd", 1, 0, struct.pack(">Q", dur_ms)) if dur_ms > 0 else b""
    mvex = _box(b"mvex", mehd + trexes)
    moov = _box(b"moov", mvhd + traks + mvex)
    return ftyp + moov


# ---------------------------------------------------------------------------
# Cluster / SimpleBlock demuxer & fMP4 fragment builder
# ---------------------------------------------------------------------------

def _unlace(payload: bytes, lacing: int) -> list[bytes]:
    if lacing == 0 or not payload:
        return [payload]
    count = payload[0] + 1
    pos = 1
    end = len(payload)
    if count <= 1:
        return [payload[pos:]]
    if lacing == 2:  # Fixed-size lacing
        rem = end - pos
        size = rem // count
        if size * count != rem:
            return [payload[pos:]]
        return [payload[pos + i * size:pos + (i + 1) * size] for i in range(count)]
    sizes: list[int] = []
    if lacing == 1:  # Xiph lacing
        for _ in range(count - 1):
            total = 0
            while pos < end:
                b = payload[pos]
                pos += 1
                total += b
                if b != 255:
                    break
            sizes.append(total)
    elif lacing == 3:  # EBML lacing
        first, pos = _read_ebml_vint(payload, pos, end)
        sizes.append(first)
        prev = first
        for _ in range(count - 2):
            b0 = payload[pos]
            for ln in range(1, 9):
                mask = 0x80 >> (ln - 1)
                if b0 & mask:
                    raw = int.from_bytes(bytes([b0 & (mask - 1)]) + payload[pos + 1:pos + ln], "big")
                    bias = (1 << (7 * ln - 1)) - 1
                    prev += raw - bias
                    pos += ln
                    sizes.append(prev)
                    break
    else:
        return [payload[pos:]]
    frames: list[bytes] = []
    for sz in sizes:
        frames.append(payload[pos:pos + sz])
        pos += sz
    frames.append(payload[pos:])
    return frames


_MAX_DECOMPRESSED_FRAME_BYTES = 32 * 1024 * 1024


def _decompress_frame(data: bytes, track: MkvTrack) -> bytes:
    if track.comp_algo == 3 and track.comp_settings:
        return track.comp_settings + data
    if track.comp_algo == 0:
        decomp = zlib.decompressobj()
        out = decomp.decompress(data, _MAX_DECOMPRESSED_FRAME_BYTES)
        if decomp.unconsumed_tail:
            raise UnsupportedMkvError("Compressed Matroska frame exceeds maximum allowed size")
        rem = _MAX_DECOMPRESSED_FRAME_BYTES - len(out) + 1
        tail = decomp.flush(rem)
        if len(out) + len(tail) > _MAX_DECOMPRESSED_FRAME_BYTES:
            raise UnsupportedMkvError("Compressed Matroska frame exceeds maximum allowed size")
        return out + tail
    return data


def _demux_block(
    buf: bytes,
    start: int,
    end: int,
    cluster_ts: int,
    ts_scale_ns: int,
    track_map: dict[int, MkvTrack],
    samples_by_tid: dict[int, list[tuple[int, bool, bytes]]],
) -> None:
    try:
        tnum, p = _read_ebml_vint(buf, start, end)
    except (EOFError, ValueError):
        return
    track = track_map.get(tnum)
    if track is None or p + 3 > end:
        return
    rel_ts = int.from_bytes(buf[p:p + 2], "big", signed=True)
    flags = buf[p + 2]
    keyframe = bool(flags & 0x80)
    lacing = (flags >> 1) & 0x03
    frames = _unlace(buf[p + 3:end], lacing)
    base_ns = (cluster_ts + rel_ts) * ts_scale_ns
    step_ns = track.default_duration_ns or 0
    if not step_ns and len(frames) > 1 and track.track_type == 2:
        step_ns = int(round((1024.0 if track.mp4_codec == "mp4a" else 1152.0) * 1_000_000_000.0 / _audio_timescale(track)))
    out = samples_by_tid[track.mp4_track_id]
    for i, fr in enumerate(frames):
        raw = _decompress_frame(fr, track)
        if raw:
            out.append((base_ns + i * step_ns, keyframe if i == 0 else False, raw))


def build_media_segment_m4s(index: MkvIndex, seg_idx: int, raw: bytes) -> bytes:
    track_map: dict[int, MkvTrack] = {}
    samples: dict[int, list[tuple[int, bool, bytes]]] = {}
    if index.video_track:
        track_map[index.video_track.number] = index.video_track
        samples[index.video_track.mp4_track_id] = []
    if index.audio_track:
        track_map[index.audio_track.number] = index.audio_track
        samples[index.audio_track.mp4_track_id] = []

    pos = 0
    end = len(raw)
    while pos < end - 2:
        try:
            eid, p1 = _read_ebml_id(raw, pos, end)
            sz, p2 = _read_ebml_vint(raw, p1, end, allow_unknown=True)
        except (EOFError, ValueError):
            break
        if eid in (_ID_CUES, _ID_TAGS, _ID_CHAPTERS):
            break
        cl_end = end if sz < 0 else min(end, p2 + sz)
        if eid == _ID_CLUSTER:
            cluster_ts = 0
            cpos = p2
            while cpos < cl_end - 2:
                try:
                    ceid, cp1 = _read_ebml_id(raw, cpos, cl_end)
                    csz, cp2 = _read_ebml_vint(raw, cp1, cl_end, allow_unknown=True)
                except (EOFError, ValueError):
                    break
                if sz < 0 and ceid in (_ID_CLUSTER, _ID_CUES, _ID_TAGS, _ID_CHAPTERS):
                    cl_end = cpos
                    break
                cnxt = cl_end if csz < 0 else min(cl_end, cp2 + csz)
                if ceid == _ID_CLUSTER_TIMESTAMP:
                    cluster_ts = _read_uint(raw, cp2, cnxt)
                elif ceid == _ID_SIMPLE_BLOCK:
                    _demux_block(raw, cp2, cnxt, cluster_ts, index.timestamp_scale_ns, track_map, samples)
                elif ceid == _ID_BLOCK_GROUP:
                    for beid, bs, be, bc in _parse_ebml_children(raw, cp2, cnxt):
                        if bc and beid == _ID_BLOCK:
                            _demux_block(raw, bs, be, cluster_ts, index.timestamp_scale_ns, track_map, samples)
                cpos = cnxt
        pos = cl_end

    # Prepare per-track traf entries & mdat payload
    trafs_info: list[tuple[int, int, list[tuple[int, int, int, int]], bytes, bool]] = []

    if index.video_track:
        vt = index.video_track
        vs = samples.get(vt.mp4_track_id, [])
        if vs:
            ts = 90000
            pts_ticks = [round(t_ns * ts / 1_000_000_000) for t_ns, _, _ in vs]
            dts_ticks = sorted(pts_ticks)
            def_dur = round(vt.default_duration_ns * ts / 1_000_000_000) if vt.default_duration_ns else 3750
            if len(dts_ticks) > 1:
                deltas = sorted(dts_ticks[i + 1] - dts_ticks[i] for i in range(len(dts_ticks) - 1) if dts_ticks[i + 1] > dts_ticks[i])
                if deltas:
                    def_dur = deltas[len(deltas) // 2]
            def_dur = max(1, min(0xFFFFFFFF, def_dur))
            base_dts = max(0, dts_ticks[0])
            cur_dts = base_dts
            rows: list[tuple[int, int, int, int]] = []
            mdat_parts: list[bytes] = []
            for i, (_, kf, payload) in enumerate(vs):
                if i + 1 < len(dts_ticks):
                    raw_dur = dts_ticks[i + 1] - cur_dts
                    dur = max(1, min(0xFFFFFFFF, raw_dur))
                else:
                    dur = def_dur
                cto = max(-0x80000000, min(0x7FFFFFFF, pts_ticks[i] - cur_dts))
                sflags = 0x02000000 if kf else 0x01010000
                rows.append((dur, len(payload), sflags, cto))
                mdat_parts.append(payload)
                cur_dts += dur
            trafs_info.append((vt.mp4_track_id, base_dts, rows, b"".join(mdat_parts), True))

    if index.audio_track:
        at = index.audio_track
        aus = samples.get(at.mp4_track_id, [])
        if aus:
            ts = _audio_timescale(at)
            nominal = 1024 if at.mp4_codec == "mp4a" else 1152
            pts_ticks = [round(t_ns * ts / 1_000_000_000) for t_ns, _, _ in aus]
            base_dts = max(0, pts_ticks[0])
            rows = []
            mdat_parts = []
            for i, (_, _, payload) in enumerate(aus):
                if i + 1 < len(pts_ticks):
                    gap = pts_ticks[i + 1] - pts_ticks[i]
                    dur = nominal if abs(gap - nominal) <= max(24, nominal // 5) else max(1, gap)
                else:
                    dur = nominal
                dur = max(1, min(0xFFFFFFFF, dur))
                rows.append((dur, len(payload), 0x02000000, 0))
                mdat_parts.append(payload)
            trafs_info.append((at.mp4_track_id, base_dts, rows, b"".join(mdat_parts), False))

    if not trafs_info:
        raise UnsupportedMkvError("Segment contained no decodable video/audio samples")

    def _make_moof(offsets: list[int]) -> bytes:
        mfhd = _fullbox(b"mfhd", 0, 0, struct.pack(">I", seg_idx + 1))
        traf_boxes = []
        for idx, (tid, base_dts, rows, _, is_video) in enumerate(trafs_info):
            tfhd = _fullbox(b"tfhd", 0, 0x020000, struct.pack(">I", tid))
            tfdt = _fullbox(b"tfdt", 1, 0, struct.pack(">Q", base_dts))
            if is_video:
                # trun v1: data-offset + sample-duration + sample-size + sample-flags + signed CTO
                body = struct.pack(">Ii", len(rows), offsets[idx]) + b"".join(
                    struct.pack(">IIIi", dur, sz, flg, cto) for dur, sz, flg, cto in rows
                )
                trun = _fullbox(b"trun", 1, 0x000F01, body)
            else:
                # trun v0: data-offset + sample-duration + sample-size
                body = struct.pack(">Ii", len(rows), offsets[idx]) + b"".join(
                    struct.pack(">II", dur, sz) for dur, sz, _, _ in rows
                )
                trun = _fullbox(b"trun", 0, 0x000301, body)
            traf_boxes.append(_box(b"traf", tfhd + tfdt + trun))
        return _box(b"moof", mfhd + b"".join(traf_boxes))

    # First pass computes exact moof size, second pass patches exact data_offsets
    moof_placeholder = _make_moof([0] * len(trafs_info))
    data_offsets: list[int] = []
    cursor = len(moof_placeholder) + 8  # +8 for mdat header
    for _, _, _, payload, _ in trafs_info:
        data_offsets.append(cursor)
        cursor += len(payload)
    moof = _make_moof(data_offsets)
    mdat = _box(b"mdat", b"".join(p for _, _, _, p, _ in trafs_info))
    styp = _box(b"styp", b"msdh" + struct.pack(">I", 0) + b"msdhmsix")
    return styp + moof + mdat


def render_hls_playlist(index: MkvIndex, query_suffix: str) -> str:
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:7",
        f"#EXT-X-TARGETDURATION:{index.target_duration}",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD",
        "#EXT-X-INDEPENDENT-SEGMENTS",
        f'#EXT-X-MAP:URI="init.mp4{query_suffix}"',
    ]
    for seg in index.segments:
        lines.append(f"#EXTINF:{seg.duration_sec:.3f},")
        lines.append(f"seg_{seg.index}.m4s{query_suffix}")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


class MkvHlsCache:
    """Small LRU cache of parsed MKV indexes and init.mp4 blobs."""

    def __init__(self, max_entries: int = 16) -> None:
        self._max_entries = max_entries
        self._indexes: OrderedDict[tuple[str, str, int, float], tuple[MkvIndex, bytes]] = OrderedDict()
        self._locks: dict[tuple[str, str, int, float], asyncio.Lock] = {}
        self._lock_refs: dict[tuple[str, str, int, float], int] = {}

    async def get_or_build(
        self,
        key: tuple[str, str, int, float],
        file_size: int,
        read_range: RangeReader,
    ) -> tuple[MkvIndex, bytes]:
        hit = self._indexes.get(key)
        if hit is not None:
            self._indexes.move_to_end(key)
            return hit
        lock = self._locks.setdefault(key, asyncio.Lock())
        self._lock_refs[key] = self._lock_refs.get(key, 0) + 1
        try:
            async with lock:
                hit = self._indexes.get(key)
                if hit is not None:
                    self._indexes.move_to_end(key)
                    return hit
                idx = await index_mkv(file_size, read_range)
                init_mp4 = build_init_mp4(idx)
                self._indexes[key] = (idx, init_mp4)
                self._indexes.move_to_end(key)
                while len(self._indexes) > self._max_entries:
                    evicted_key, _ = self._indexes.popitem(last=False)
                    if self._lock_refs.get(evicted_key, 0) <= 0:
                        self._locks.pop(evicted_key, None)
                return idx, init_mp4
        finally:
            rem = self._lock_refs.get(key, 1) - 1
            if rem <= 0:
                self._lock_refs.pop(key, None)
                if key not in self._indexes and self._locks.get(key) is lock:
                    self._locks.pop(key, None)
            else:
                self._lock_refs[key] = rem

"""Shared binary frame codec for HTTP body chunks over the NoBorders Relay tunnel."""

from __future__ import annotations

FRAME_HTTP_REQ_CHUNK = 0x01
FRAME_HTTP_RES_CHUNK = 0x02

_VALID_FRAME_KINDS = {FRAME_HTTP_REQ_CHUNK, FRAME_HTTP_RES_CHUNK}


def encode_http_chunk_frame(kind: int, req_id: str, payload: bytes) -> bytes:
    """Encode a binary bulk HTTP chunk frame (`kind | req_id_len | req_id | payload`)."""
    if kind not in _VALID_FRAME_KINDS:
        raise ValueError(f"Unsupported binary relay frame kind: {kind!r}")
    req_id_bytes = req_id.encode("utf-8")
    if not (1 <= len(req_id_bytes) <= 64):
        raise ValueError(f"Invalid req_id length: {len(req_id_bytes)}")
    return bytes([kind, len(req_id_bytes)]) + req_id_bytes + payload


def decode_http_chunk_frame(data: bytes) -> tuple[int, str, bytes]:
    """Decode a binary bulk HTTP chunk frame into `(kind, req_id, payload)`."""
    if len(data) < 3:
        raise ValueError("Binary relay frame too short")
    kind = data[0]
    if kind not in _VALID_FRAME_KINDS:
        raise ValueError(f"Unsupported binary relay frame kind: {kind!r}")
    req_id_len = data[1]
    if req_id_len < 1 or req_id_len > 64 or len(data) < 2 + req_id_len:
        raise ValueError("Invalid binary relay frame header")
    try:
        req_id = data[2 : 2 + req_id_len].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid UTF-8 req_id in binary relay frame") from exc
    payload = data[2 + req_id_len :]
    return kind, req_id, payload

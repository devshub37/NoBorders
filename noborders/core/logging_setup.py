"""Structured rotating file logging and secret-scrubbing utilities for NoBorders."""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path
from typing import Optional

from .config import default_state_dir

DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 5

_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}")
_MEDIA_TOKEN_RE = re.compile(r"\bm1\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|media_token|pair_token|auth_token|relay_auth_token|admin_token|pin|secret|password|shared_key)=)([^&\s'\"]+)"
)
_JSON_SECRET_RE = re.compile(
    r'(?i)(["\']?(?:auth_token|pair_token|media_token|relay_auth_token|admin_token|shared_key_b64|shared_key|ecdh_private_pem|token_hash|token|pin|secret|password)["\']?\s*[:=]\s*["\']?)([^"\'\s,}]+)'
)


def scrub_secrets(text: str) -> str:
    """Redact bearer tokens, pairing PINs, media tokens, and key material from log text."""
    if not text:
        return ""
    out = _PEM_RE.sub("[REDACTED_PRIVATE_KEY]", text)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    out = _MEDIA_TOKEN_RE.sub("m1.[REDACTED]", out)
    out = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", out)
    out = _JSON_SECRET_RE.sub(r"\1[REDACTED]", out)
    return out


class ScrubbingFormatter(logging.Formatter):
    """Formatter that scrubs sensitive tokens, PINs, and keys from formatted output."""

    def format(self, record: logging.LogRecord) -> str:
        return scrub_secrets(super().format(record))


def _sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", (name or "hub").strip()).strip("._")
    return cleaned or "hub"


def get_log_path(name: str = "hub", state_dir: Optional[Path] = None) -> Path:
    """Return `<state_dir>/logs/<name>.log` (default `~/.noborders/logs/<name>.log`)."""
    base_dir = (state_dir or default_state_dir()).expanduser()
    safe_name = _sanitize_name(name)
    return base_dir / "logs" / f"{safe_name}.log"


def _resolve_logger_name(safe_name: str, logger_name: Optional[str] = None) -> str:
    if logger_name is not None:
        return logger_name
    if safe_name in {"hub", "noborders"}:
        return "noborders"
    return f"noborders.{safe_name}"


_HANDLER_REFS: dict[tuple[str, str, Path], int] = {}


def close_logging(
    name: str = "hub",
    *,
    logger_name: Optional[str] = None,
    state_dir: Optional[Path] = None,
) -> None:
    """Release one reference to handlers configured for `name`, closing only when refcount hits 0."""
    safe_name = _sanitize_name(name)
    target_logger_name = _resolve_logger_name(safe_name, logger_name)
    logger = logging.getLogger(target_logger_name)
    target_path = (
        get_log_path(safe_name, state_dir=state_dir).expanduser().resolve()
        if state_dir is not None
        else None
    )
    for handler in list(logger.handlers):
        tag = getattr(handler, "_noborders_log_name", None)
        if tag not in {safe_name, f"{safe_name}:stderr"}:
            continue
        h_path: Optional[Path] = getattr(handler, "_noborders_log_path", None)
        if target_path is not None and h_path is not None and h_path != target_path:
            continue
        if tag == safe_name and h_path is not None:
            key = (target_logger_name, safe_name, h_path)
            rem = _HANDLER_REFS.get(key, 1) - 1
            if rem > 0:
                _HANDLER_REFS[key] = rem
                return
            _HANDLER_REFS.pop(key, None)
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


def configure_logging(
    name: str = "hub",
    state_dir: Optional[Path] = None,
    *,
    level: int = logging.INFO,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backup_count: int = DEFAULT_BACKUP_COUNT,
    also_stderr: bool = False,
    logger_name: Optional[str] = None,
) -> logging.Logger:
    """Configure a rotating file logger (5 MB x 5 backups) under `<state_dir>/logs/<name>.log`."""
    safe_name = _sanitize_name(name)
    log_path = get_log_path(safe_name, state_dir=state_dir).expanduser().resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    target_logger_name = _resolve_logger_name(safe_name, logger_name)
    logger = logging.getLogger(target_logger_name)
    logger.setLevel(level)
    logger.propagate = False

    formatter = ScrubbingFormatter(
        fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )

    key = (target_logger_name, safe_name, log_path)
    existing_same = None
    for handler in list(logger.handlers):
        tag = getattr(handler, "_noborders_log_name", None)
        if tag == safe_name:
            h_path = getattr(handler, "_noborders_log_path", None)
            if h_path == log_path and getattr(handler, "stream", None) is not None:
                existing_same = handler
            else:
                if h_path is not None:
                    _HANDLER_REFS.pop((target_logger_name, safe_name, h_path), None)
                logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass

    if existing_same is not None:
        _HANDLER_REFS[key] = _HANDLER_REFS.get(key, 1) + 1
    else:
        file_handler = logging.handlers.RotatingFileHandler(
            log_path,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        setattr(file_handler, "_noborders_log_name", safe_name)
        setattr(file_handler, "_noborders_log_path", log_path)
        logger.addHandler(file_handler)
        _HANDLER_REFS[key] = 1

    if also_stderr:
        stderr_tag = f"{safe_name}:stderr"
        for handler in list(logger.handlers):
            if getattr(handler, "_noborders_log_name", None) == stderr_tag:
                logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(level)
        stream_handler.setFormatter(formatter)
        setattr(stream_handler, "_noborders_log_name", stderr_tag)
        setattr(stream_handler, "_noborders_log_path", log_path)
        logger.addHandler(stream_handler)

    return logger


def read_log_tail(
    log_path: Optional[Path] = None,
    *,
    name: str = "hub",
    state_dir: Optional[Path] = None,
    max_lines: int = 150,
    max_bytes: int = 131_072,
) -> str:
    """Read the last `max_lines` lines from a log file, scrubbed of tokens/PINs/secrets."""
    path = (log_path or get_log_path(name, state_dir=state_dir)).expanduser()
    if max_lines <= 0 or not path.is_file():
        return ""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                raw = fh.read()
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
            else:
                raw = fh.read()
        text = raw.decode("utf-8", errors="replace")
        tail_lines = text.splitlines()[-max_lines:]
        return scrub_secrets("\n".join(tail_lines))
    except OSError:
        return ""

"""Shared clipboard manager with macOS/Windows system clipboard sync and echo prevention."""

from __future__ import annotations

import asyncio
import base64
import binascii
import ctypes
import ctypes.util
import functools
import hashlib
import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)


_CF_DIB = 8
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
MAX_CLIPBOARD_TEXT_CHARS = 2_000_000
MAX_CLIPBOARD_IMAGE_BYTES = 1_500_000
_MAX_CLIPBOARD_IMAGE_BYTES = MAX_CLIPBOARD_IMAGE_BYTES
_MAX_CLIPBOARD_IMAGE_DIM = 1600


@functools.lru_cache(maxsize=1)
def _macos_pasteboard_fns():
    if sys.platform != "darwin":
        return None
    try:
        objc_path = ctypes.util.find_library("objc") or "/usr/lib/libobjc.dylib"
        objc = ctypes.cdll.LoadLibrary(objc_path)
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")

        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_autoreleasePoolPush.argtypes = []
        objc.objc_autoreleasePoolPush.restype = ctypes.c_void_p
        objc.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]
        objc.objc_autoreleasePoolPop.restype = None

        msg_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        msg_long = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))

        pb_cls = objc.objc_getClass(b"NSPasteboard")
        sel_general = objc.sel_registerName(b"generalPasteboard")
        sel_change = objc.sel_registerName(b"changeCount")
        if not pb_cls or not sel_general or not sel_change:
            return None
        return objc, msg_id, msg_long, pb_cls, sel_general, sel_change
    except Exception as exc:
        logger.debug("macOS NSPasteboard ctypes setup unavailable: %s", exc)
        return None


def _read_macos_pasteboard_change_count() -> Optional[int]:
    fns = _macos_pasteboard_fns()
    if fns is None:
        return None
    objc, msg_id, msg_long, pb_cls, sel_general, sel_change = fns
    pool = objc.objc_autoreleasePoolPush()
    try:
        pb = msg_id(pb_cls, sel_general)
        if not pb:
            return None
        return int(msg_long(pb, sel_change))
    except Exception as exc:
        logger.debug("Failed to read NSPasteboard.changeCount: %s", exc)
        return None
    finally:
        objc.objc_autoreleasePoolPop(pool)


@functools.lru_cache(maxsize=1)
def _win32_clipboard_fns():
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    return user32, kernel32


def _read_win32_clipboard() -> Optional[str]:
    user32, kernel32 = _win32_clipboard_fns()
    if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
        return None
    for _ in range(4):
        if user32.OpenClipboard(None):
            try:
                handle = user32.GetClipboardData(_CF_UNICODETEXT)
                if not handle:
                    return None
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return None
                try:
                    raw = ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(handle)
                return raw.replace("\r\n", "\n")
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return None


def _write_win32_clipboard(text: str) -> None:
    user32, kernel32 = _win32_clipboard_fns()
    crlf = text.replace("\r\n", "\n").replace("\n", "\r\n")
    encoded = (crlf + "\0").encode("utf-16-le")
    hglob = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(encoded))
    if not hglob:
        return
    ptr = kernel32.GlobalLock(hglob)
    if not ptr:
        kernel32.GlobalFree(hglob)
        return
    try:
        ctypes.memmove(ptr, encoded, len(encoded))
    finally:
        kernel32.GlobalUnlock(hglob)

    for _ in range(5):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                if not user32.SetClipboardData(_CF_UNICODETEXT, hglob):
                    kernel32.GlobalFree(hglob)
                return
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    kernel32.GlobalFree(hglob)


@dataclass
class ClipboardEntry:
    id: str
    text: str
    sha256: str
    source_id: str
    source_name: str
    ts: float
    kind: str = "text"
    image_b64: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_win32_clipboard_dib(dib_bytes: bytes) -> None:
    user32, kernel32 = _win32_clipboard_fns()
    hglob = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(dib_bytes))
    if not hglob:
        return
    ptr = kernel32.GlobalLock(hglob)
    if not ptr:
        kernel32.GlobalFree(hglob)
        return
    try:
        ctypes.memmove(ptr, dib_bytes, len(dib_bytes))
    finally:
        kernel32.GlobalUnlock(hglob)

    for _ in range(5):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                if not user32.SetClipboardData(_CF_DIB, hglob):
                    kernel32.GlobalFree(hglob)
                return
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    kernel32.GlobalFree(hglob)


class ClipboardManager:
    """Tracks clipboard history and syncs with macOS or Windows system clipboard."""

    def __init__(
        self,
        *,
        local_device_id: str,
        local_device_name: str,
        sync_system: bool = True,
        max_history: int = 40,
        on_change: Optional[Callable[[ClipboardEntry], Awaitable[None]]] = None,
    ) -> None:
        self.local_device_id = local_device_id
        self.local_device_name = local_device_name
        has_mac_clip = (
            sys.platform == "darwin"
            and shutil.which("pbpaste") is not None
            and shutil.which("pbcopy") is not None
        )
        has_win_clip = sys.platform == "win32"
        self.sync_system = sync_system and (has_mac_clip or has_win_clip)
        self.auto_sync = True
        self.history: deque[ClipboardEntry] = deque(maxlen=max_history)
        self.on_change = on_change
        self._last_hash: Optional[str] = None
        self._last_change_count: Optional[int] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False

    def _read_system_clipboard(self) -> Optional[str]:
        if not self.sync_system:
            return None
        if sys.platform == "win32":
            try:
                return _read_win32_clipboard()
            except Exception as exc:
                logger.debug("Failed to read Win32 clipboard text: %s", exc)
                return None
        try:
            res = subprocess.run(
                ["pbpaste"],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            if res.returncode == 0:
                return res.stdout
        except Exception as exc:
            logger.debug("pbpaste failed: %s", exc)
        return None

    def _write_system_clipboard(self, text: str) -> None:
        if not self.sync_system:
            return
        if sys.platform == "win32":
            try:
                _write_win32_clipboard(text)
            except Exception as exc:
                logger.debug("Failed to write Win32 clipboard text: %s", exc)
            return
        try:
            subprocess.run(
                ["pbcopy"],
                input=text,
                text=True,
                timeout=1.5,
                check=False,
            )
        except Exception as exc:
            logger.debug("pbcopy failed: %s", exc)

    def _read_system_clipboard_image(self) -> Optional[tuple[bytes, str]]:
        if not self.sync_system:
            return None
        try:
            from PIL import Image, ImageGrab

            grabbed = ImageGrab.grabclipboard()
        except Exception as exc:
            logger.debug("Clipboard image grab failed: %s", exc)
            return None
        if grabbed is None:
            return None
        # Check PIL.Image.Image directly (ignore list of file paths when copying files).
        if not isinstance(grabbed, Image.Image):
            return None
        try:
            img = grabbed
            w, h = img.size
            if w <= 0 or h <= 0:
                return None
            if max(w, h) > _MAX_CLIPBOARD_IMAGE_DIM:
                img = img.copy()
                img.thumbnail((_MAX_CLIPBOARD_IMAGE_DIM, _MAX_CLIPBOARD_IMAGE_DIM))
            if img.mode not in ("RGB", "RGBA", "L"):
                img = img.convert("RGBA")
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            data = buf.getvalue()
            if len(data) > _MAX_CLIPBOARD_IMAGE_BYTES:
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=85, optimize=True)
                data = buf.getvalue()
            if len(data) > _MAX_CLIPBOARD_IMAGE_BYTES:
                return None
            return data, f"[Image {img.width}x{img.height}]"
        except Exception as exc:
            logger.debug("Clipboard image encode failed: %s", exc)
            return None

    def _write_system_clipboard_image(self, image_bytes: bytes) -> None:
        if not self.sync_system or not image_bytes:
            return
        try:
            from PIL import Image

            with Image.open(io.BytesIO(image_bytes)) as img:
                if sys.platform == "win32":
                    buf = io.BytesIO()
                    img.convert("RGB").save(buf, format="BMP")
                    bmp = buf.getvalue()
                    if len(bmp) > 14:
                        _write_win32_clipboard_dib(bmp[14:])
                    return
                if sys.platform == "darwin":
                    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                        tmp_path = tmp.name
                    try:
                        img.save(tmp_path, format="PNG")
                        escaped = tmp_path.replace("\\", "\\\\").replace('"', '\\"')
                        script = f'set the clipboard to (read (POSIX file "{escaped}") as «class PNGf»)'
                        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=3.0, check=False)
                    finally:
                        try:
                            os.unlink(tmp_path)
                        except OSError as exc:
                            logger.debug("Failed to unlink temp clipboard image %s: %s", tmp_path, exc)
        except Exception as exc:
            logger.debug("Failed to write clipboard image: %s", exc)

    def latest(self) -> Optional[ClipboardEntry]:
        return self.history[0] if self.history else None

    def list_history(self) -> list[dict]:
        return [item.to_dict() for item in self.history]

    async def set_clipboard(
        self,
        text: str,
        *,
        kind: str = "text",
        image_b64: Optional[str] = None,
        source_id: Optional[str] = None,
        source_name: Optional[str] = None,
        update_system: bool = True,
        broadcast: bool = True,
    ) -> ClipboardEntry:
        src_id = source_id or self.local_device_id
        src_name = source_name or self.local_device_name
        text_str = "" if text is None else str(text)
        if len(text_str) > MAX_CLIPBOARD_TEXT_CHARS:
            raise ValueError(f"Clipboard text exceeds maximum length ({MAX_CLIPBOARD_TEXT_CHARS} chars)")

        if kind == "image" and image_b64:
            if not isinstance(image_b64, str):
                raise ValueError("Invalid image_b64 payload")
            if len(image_b64) > (MAX_CLIPBOARD_IMAGE_BYTES * 4 // 3) + 16:
                raise ValueError(f"Clipboard image exceeds maximum size ({MAX_CLIPBOARD_IMAGE_BYTES} bytes)")
            try:
                raw_img = base64.b64decode(image_b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("Invalid base64 image") from exc
            if len(raw_img) > MAX_CLIPBOARD_IMAGE_BYTES:
                raise ValueError(f"Clipboard image exceeds maximum size ({MAX_CLIPBOARD_IMAGE_BYTES} bytes)")
            digest = hashlib.sha256(raw_img).hexdigest()
            if self.history and self.history[0].sha256 == digest:
                return self.history[0]
            self._last_hash = digest
            if update_system and self.auto_sync:
                await asyncio.to_thread(self._write_system_clipboard_image, raw_img)
                if sys.platform == "darwin":
                    self._last_change_count = _read_macos_pasteboard_change_count()
            entry = ClipboardEntry(
                id=uuid.uuid4().hex[:12],
                text=text_str or "[Image]",
                sha256=digest,
                source_id=src_id,
                source_name=src_name,
                ts=time.time(),
                kind="image",
                image_b64=image_b64,
            )
            self.history.appendleft(entry)
            if broadcast and self.on_change is not None:
                await self.on_change(entry)
            return entry

        digest = _hash_text(text_str)
        if self.history and self.history[0].sha256 == digest:
            return self.history[0]

        self._last_hash = digest
        if update_system and self.auto_sync:
            await asyncio.to_thread(self._write_system_clipboard, text_str)
            if sys.platform == "darwin":
                self._last_change_count = _read_macos_pasteboard_change_count()

        entry = ClipboardEntry(
            id=uuid.uuid4().hex[:12],
            text=text_str,
            sha256=digest,
            source_id=src_id,
            source_name=src_name,
            ts=time.time(),
            kind="text",
            image_b64=None,
        )
        self.history.appendleft(entry)
        if broadcast and self.on_change is not None:
            await self.on_change(entry)
        return entry

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        if self.sync_system:
            if sys.platform == "darwin":
                self._last_change_count = _read_macos_pasteboard_change_count()
            initial = await asyncio.to_thread(self._read_system_clipboard)
            if initial:
                self._last_hash = _hash_text(initial)
                self.history.appendleft(
                    ClipboardEntry(
                        id=uuid.uuid4().hex[:12],
                        text=initial,
                        sha256=self._last_hash,
                        source_id=self.local_device_id,
                        source_name=self.local_device_name,
                        ts=time.time(),
                    )
                )
        self._task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _poll_loop(self) -> None:
        tick = 0
        idle_delay = 0.3
        while self._running:
            try:
                if self.sync_system and self.auto_sync:
                    should_read = True
                    used_change_count = False
                    if sys.platform == "darwin":
                        cc = _read_macos_pasteboard_change_count()
                        if cc is not None:
                            used_change_count = True
                            if cc == self._last_change_count:
                                should_read = False
                            else:
                                self._last_change_count = cc

                    changed = False
                    if should_read:
                        text = await asyncio.to_thread(self._read_system_clipboard)
                        if text:
                            digest = _hash_text(text)
                            if digest != self._last_hash and len(text) <= MAX_CLIPBOARD_TEXT_CHARS:
                                changed = True
                                await self.set_clipboard(
                                    text,
                                    source_id=self.local_device_id,
                                    source_name=self.local_device_name,
                                    update_system=False,
                                    broadcast=True,
                                )
                        elif used_change_count or tick % 3 == 0:
                            img_res = await asyncio.to_thread(self._read_system_clipboard_image)
                            if img_res is not None:
                                img_bytes, summary = img_res
                                digest = hashlib.sha256(img_bytes).hexdigest()
                                if digest != self._last_hash:
                                    changed = True
                                    b64 = base64.b64encode(img_bytes).decode("ascii")
                                    await self.set_clipboard(
                                        summary,
                                        kind="image",
                                        image_b64=b64,
                                        source_id=self.local_device_id,
                                        source_name=self.local_device_name,
                                        update_system=False,
                                        broadcast=True,
                                    )
                    tick += 1
                    if used_change_count:
                        idle_delay = 0.3
                    elif changed:
                        idle_delay = 0.3
                    else:
                        idle_delay = min(2.0, idle_delay + 0.2)
                else:
                    idle_delay = 0.5
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Clipboard poll loop error: %s", exc)
                idle_delay = 1.0
            await asyncio.sleep(idle_delay)

"""Shared clipboard manager with macOS pbpaste/pbcopy sync and echo prevention."""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import subprocess
import sys
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass
from typing import Awaitable, Callable, Optional


@dataclass
class ClipboardEntry:
    id: str
    text: str
    sha256: str
    source_id: str
    source_name: str
    ts: float
    kind: str = "text"

    def to_dict(self) -> dict:
        return asdict(self)


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ClipboardManager:
    """Tracks clipboard history and syncs with macOS system pasteboard."""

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
        self.sync_system = (
            sync_system
            and sys.platform == "darwin"
            and shutil.which("pbpaste") is not None
            and shutil.which("pbcopy") is not None
        )
        self.auto_sync = True
        self.history: deque[ClipboardEntry] = deque(maxlen=max_history)
        self.on_change = on_change
        self._last_hash: Optional[str] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False

    def _read_system_clipboard(self) -> Optional[str]:
        if not self.sync_system:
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
        except Exception:
            pass
        return None

    def _write_system_clipboard(self, text: str) -> None:
        if not self.sync_system:
            return
        try:
            subprocess.run(
                ["pbcopy"],
                input=text,
                text=True,
                timeout=1.5,
                check=False,
            )
        except Exception:
            pass

    def latest(self) -> Optional[ClipboardEntry]:
        return self.history[0] if self.history else None

    def list_history(self) -> list[dict]:
        return [item.to_dict() for item in self.history]

    async def set_clipboard(
        self,
        text: str,
        *,
        source_id: Optional[str] = None,
        source_name: Optional[str] = None,
        update_system: bool = True,
        broadcast: bool = True,
    ) -> ClipboardEntry:
        digest = _hash_text(text)
        src_id = source_id or self.local_device_id
        src_name = source_name or self.local_device_name

        if self.history and self.history[0].sha256 == digest:
            return self.history[0]

        self._last_hash = digest
        if update_system and self.auto_sync:
            await asyncio.to_thread(self._write_system_clipboard, text)

        entry = ClipboardEntry(
            id=uuid.uuid4().hex[:12],
            text=text,
            sha256=digest,
            source_id=src_id,
            source_name=src_name,
            ts=time.time(),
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
        while self._running:
            try:
                if self.sync_system and self.auto_sync:
                    text = await asyncio.to_thread(self._read_system_clipboard)
                    if text:
                        digest = _hash_text(text)
                        if digest != self._last_hash and len(text) <= 2_000_000:
                            await self.set_clipboard(
                                text,
                                source_id=self.local_device_id,
                                source_name=self.local_device_name,
                                update_system=False,
                                broadcast=True,
                            )
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(0.6)

"""Sandboxed multi-root storage provider with Finder-ready metadata, Trash, search & thumbnails."""

from __future__ import annotations

import base64
import ctypes
import functools
import io
import mimetypes
import os
import posixpath
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

from PIL import Image, ImageOps

from .config import RootSpec

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/heic", ".heic")
mimetypes.add_type("image/heif", ".heif")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/mp4", ".m4v")
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("video/x-matroska", ".mkv")
mimetypes.add_type("video/x-msvideo", ".avi")
mimetypes.add_type("video/3gpp", ".3gp")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/flac", ".flac")
mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/aac", ".aac")
mimetypes.add_type("audio/ogg", ".ogg")
mimetypes.add_type("audio/wav", ".wav")
mimetypes.add_type("application/pdf", ".pdf")
mimetypes.add_type("text/markdown", ".md")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("text/typescript", ".ts")
mimetypes.add_type("text/x-python", ".py")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff"}
HEIC_EXTS = {".heic", ".heif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp"}
QL_VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".3gp"}
DOC_THUMB_EXTS = {".pdf", ".docx", ".xlsx", ".pptx", ".rtf", ".pages", ".numbers", ".key"}
ARCHIVE_EXTS = {".zip", ".apk", ".ipa", ".jar", ".whl", ".docx", ".xlsx", ".pptx"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".env", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html",
    ".css", ".scss", ".xml", ".svg", ".csv", ".tsv", ".sh", ".zsh", ".bash",
    ".swift", ".kt", ".kts", ".java", ".c", ".h", ".cpp", ".hpp", ".rs", ".go",
    ".sql", ".log", ".gitignore", ".dockerfile",
}


class StorageError(Exception):
    code = "storage_error"
    status = 400


class NotFoundError(StorageError):
    code = "not_found"
    status = 404


class PermissionDeniedError(StorageError):
    code = "permission_denied"
    status = 403


class ConflictError(StorageError):
    code = "conflict"
    status = 409


class BadRequestError(StorageError):
    code = "bad_request"
    status = 400


def normalize_vpath(vpath: str) -> str:
    """Normalize a virtual POSIX path, stripping leading/trailing slashes safely."""
    raw = (vpath or "").replace("\\", "/").strip()
    if not raw or raw == "/":
        return ""
    if "\x00" in raw:
        raise BadRequestError("Invalid null byte in path")
    parts: list[str] = []
    for part in raw.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            raise PermissionDeniedError("Path traversal ('..') is not allowed")
        parts.append(part)
    return "/".join(parts)


def guess_mime(path: Path, is_dir: bool) -> str:
    if is_dir:
        return "inode/directory"
    mime, _ = mimetypes.guess_type(path.name)
    if mime:
        return mime
    if path.suffix.lower() in TEXT_EXTS or path.name in {"Dockerfile", "Makefile", "README"}:
        return "text/plain"
    return "application/octet-stream"


@dataclass
class ResolvedPath:
    root: RootSpec
    rel_parts: tuple[str, ...]
    real_path: Path
    vpath: str


class LocalStorageProvider:
    """Safe multi-root filesystem provider for Mac or Phone agents."""

    def __init__(
        self,
        roots: list[RootSpec],
        trash_dir: Optional[Path] = None,
    ) -> None:
        self._roots: dict[str, RootSpec] = {}
        self.set_roots(roots)
        if trash_dir is not None:
            self._trash_dir: Optional[Path] = trash_dir
            self._use_win32_recycle_bin = False
        elif sys.platform == "darwin":
            self._trash_dir = Path.home() / ".Trash"
            self._use_win32_recycle_bin = False
        elif sys.platform == "win32":
            self._trash_dir = Path.home() / ".noborders_trash"
            self._use_win32_recycle_bin = True
        else:
            self._trash_dir = Path.home() / ".noborders_trash"
            self._use_win32_recycle_bin = False

    @property
    def trash_dir(self) -> Optional[Path]:
        return self._trash_dir

    @trash_dir.setter
    def trash_dir(self, value: Optional[Path]) -> None:
        self._trash_dir = value
        # Overriding trash_dir at runtime (for example in tests or custom trash folders)
        # must route deletions to that directory instead of the Windows Recycle Bin.
        self._use_win32_recycle_bin = False

    def set_roots(self, roots: list[RootSpec]) -> None:
        self._roots = {}
        for root in roots:
            resolved = root.path.expanduser().resolve()
            self._roots[root.id] = RootSpec(
                id=root.id,
                name=root.name,
                path=resolved,
                readonly=root.readonly,
            )

    def get_roots(self) -> list[RootSpec]:
        return list(self._roots.values())

    def resolve(self, vpath: str, *, require_writable: bool = False) -> ResolvedPath:
        norm = normalize_vpath(vpath)
        if not norm:
            raise BadRequestError("Root path cannot be resolved to a single filesystem directory")
        parts = norm.split("/")
        root_id = parts[0]
        root = self._roots.get(root_id)
        if root is None:
            raise NotFoundError(f"Unknown storage root: {root_id}")
        if require_writable and root.readonly:
            raise PermissionDeniedError(f"Storage root '{root.name}' is read-only")

        rel_parts = tuple(parts[1:])
        candidate = root.path.joinpath(*rel_parts) if rel_parts else root.path

        check_path = root.path
        for part in rel_parts:
            check_path = check_path / part
            if check_path.exists() or check_path.is_symlink():
                resolved_step = check_path.resolve()
                if not resolved_step.is_relative_to(root.path):
                    raise PermissionDeniedError("Symlink escapes allowed storage root")

        resolved_target = candidate.resolve(strict=False)
        if not resolved_target.is_relative_to(root.path):
            raise PermissionDeniedError("Resolved path escapes allowed storage root")

        return ResolvedPath(
            root=root,
            rel_parts=rel_parts,
            real_path=resolved_target,
            vpath=norm,
        )

    @staticmethod
    @functools.lru_cache(maxsize=1)
    def _has_ffmpeg() -> bool:
        return shutil.which("ffmpeg") is not None

    @staticmethod
    @functools.lru_cache(maxsize=1)
    def _has_qlmanage() -> bool:
        return sys.platform == "darwin" and shutil.which("qlmanage") is not None

    def _entry_has_thumb(self, is_dir: bool, ext: str) -> bool:
        if is_dir:
            return False
        if ext in IMAGE_EXTS:
            return True
        if sys.platform == "darwin" and ext in HEIC_EXTS:
            return True
        if ext in DOC_THUMB_EXTS and self._has_qlmanage():
            return True
        if ext in VIDEO_EXTS:
            return self._has_ffmpeg() or (ext in QL_VIDEO_EXTS and self._has_qlmanage())
        return False

    def _entry_dict(
        self,
        real_path: Path,
        vpath: str,
        name: str,
        readonly: bool = False,
    ) -> dict[str, Any]:
        st = real_path.stat()
        is_dir = stat.S_ISDIR(st.st_mode)
        ext = real_path.suffix.lower() if not is_dir else ""
        mime = guess_mime(real_path, is_dir)
        is_editable = (
            not is_dir
            and st.st_size <= 5 * 1024 * 1024
            and (mime.startswith("text/") or ext in TEXT_EXTS or mime == "application/json")
        )
        return {
            "name": name,
            "path": vpath,
            "is_dir": is_dir,
            "size": 0 if is_dir else st.st_size,
            "mtime": st.st_mtime,
            "ctime": st.st_ctime,
            "mime": mime,
            "ext": ext,
            "has_thumb": self._entry_has_thumb(is_dir, ext),
            "editable": is_editable,
            "readonly": readonly,
        }

    def list_roots_entries(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for root in self._roots.values():
            if not root.path.exists():
                continue
            st = root.path.stat()
            usage = None
            try:
                du = shutil.disk_usage(root.path)
                usage = {"total": du.total, "used": du.used, "free": du.free}
            except OSError:
                pass
            items.append(
                {
                    "name": root.name,
                    "path": root.id,
                    "root_id": root.id,
                    "is_dir": True,
                    "is_root": True,
                    "size": 0,
                    "mtime": st.st_mtime,
                    "ctime": st.st_ctime,
                    "mime": "inode/directory",
                    "ext": "",
                    "has_thumb": False,
                    "editable": False,
                    "readonly": root.readonly,
                    "disk_usage": usage,
                }
            )
        return items

    def list_dir(self, vpath: str = "", include_hidden: bool = False) -> dict[str, Any]:
        norm = normalize_vpath(vpath)
        if not norm:
            return {
                "path": "",
                "name": "Storage",
                "entries": self.list_roots_entries(),
            }

        res = self.resolve(norm)
        if not res.real_path.exists():
            raise NotFoundError(f"Path does not exist: {norm}")
        if not res.real_path.is_dir():
            raise BadRequestError(f"Path is not a directory: {norm}")

        entries: list[dict[str, Any]] = []
        try:
            with os.scandir(res.real_path) as it:
                for de in it:
                    if not include_hidden and de.name.startswith("."):
                        continue
                    child_vpath = f"{norm}/{de.name}"
                    child_real = res.real_path / de.name
                    try:
                        resolved_child = child_real.resolve()
                        if not resolved_child.is_relative_to(res.root.path):
                            continue
                        entries.append(
                            self._entry_dict(
                                resolved_child,
                                child_vpath,
                                de.name,
                                readonly=res.root.readonly,
                            )
                        )
                    except OSError:
                        continue
        except PermissionError as exc:
            raise PermissionDeniedError(str(exc)) from exc

        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        display_name = res.root.name if not res.rel_parts else res.rel_parts[-1]
        return {
            "path": norm,
            "name": display_name,
            "root_id": res.root.id,
            "readonly": res.root.readonly,
            "entries": entries,
        }

    def stat(self, vpath: str) -> dict[str, Any]:
        norm = normalize_vpath(vpath)
        if not norm:
            return {
                "name": "Storage",
                "path": "",
                "is_dir": True,
                "size": 0,
                "mtime": 0.0,
                "ctime": 0.0,
                "mime": "inode/directory",
                "ext": "",
                "has_thumb": False,
                "editable": False,
                "readonly": False,
            }
        res = self.resolve(norm)
        if not res.real_path.exists():
            raise NotFoundError(f"Not found: {norm}")
        name = res.root.name if not res.rel_parts else res.rel_parts[-1]
        return self._entry_dict(res.real_path, norm, name, readonly=res.root.readonly)

    def read_chunk(self, vpath: str, offset: int = 0, length: int = 262144) -> dict[str, Any]:
        if offset < 0 or length <= 0 or length > 4 * 1024 * 1024:
            raise BadRequestError("Invalid offset or chunk length")
        res = self.resolve(vpath)
        if not res.real_path.exists() or res.real_path.is_dir():
            raise NotFoundError(f"File not found: {vpath}")
        total = res.real_path.stat().st_size
        with res.real_path.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read(length)
        eof = (offset + len(chunk)) >= total
        return {
            "path": res.vpath,
            "offset": offset,
            "length": len(chunk),
            "total_size": total,
            "eof": eof,
            "data_b64": base64.b64encode(chunk).decode("ascii"),
        }

    def read_bytes(self, vpath: str, max_bytes: int = 20 * 1024 * 1024) -> bytes:
        res = self.resolve(vpath)
        if not res.real_path.exists() or res.real_path.is_dir():
            raise NotFoundError(f"File not found: {vpath}")
        size = res.real_path.stat().st_size
        if size > max_bytes:
            raise BadRequestError(f"File exceeds {max_bytes} byte inline limit")
        return res.real_path.read_bytes()

    def write_chunk(
        self,
        vpath: str,
        data: bytes,
        offset: int = 0,
        truncate: bool = False,
        create_parents: bool = True,
    ) -> dict[str, Any]:
        if offset < 0:
            raise BadRequestError("Offset must be non-negative")
        res = self.resolve(vpath, require_writable=True)
        if not res.rel_parts:
            raise BadRequestError("Cannot overwrite a root directory as a file")
        if res.real_path.exists() and res.real_path.is_dir():
            raise ConflictError("Target path is a directory")
        if create_parents:
            res.real_path.parent.mkdir(parents=True, exist_ok=True)
        elif not res.real_path.parent.exists():
            raise NotFoundError("Parent directory does not exist")

        mode = "wb" if (truncate or not res.real_path.exists()) else "r+b"
        with res.real_path.open(mode) as fh:
            fh.seek(offset)
            fh.write(data)
        return self.stat(res.vpath)

    def write_bytes_atomic(self, vpath: str, data: bytes, create_parents: bool = True) -> dict[str, Any]:
        res = self.resolve(vpath, require_writable=True)
        if not res.rel_parts:
            raise BadRequestError("Cannot overwrite a root directory as a file")
        if res.real_path.exists() and res.real_path.is_dir():
            raise ConflictError("Target path is a directory")
        if create_parents:
            res.real_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = res.real_path.parent / f".{res.real_path.name}.noborders.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        try:
            tmp_path.write_bytes(data)
            os.replace(tmp_path, res.real_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        return self.stat(res.vpath)

    def mkdir(self, vpath: str, exist_ok: bool = False) -> dict[str, Any]:
        res = self.resolve(vpath, require_writable=True)
        if not res.rel_parts:
            raise BadRequestError("Root already exists")
        if res.real_path.exists():
            if res.real_path.is_dir() and exist_ok:
                return self.stat(res.vpath)
            raise ConflictError(f"Already exists: {res.vpath}")
        res.real_path.mkdir(parents=True, exist_ok=exist_ok)
        return self.stat(res.vpath)

    def rename(self, src_vpath: str, new_name: str, overwrite: bool = False) -> dict[str, Any]:
        if not new_name or "/" in new_name or "\\" in new_name or new_name in {".", ".."}:
            raise BadRequestError("Invalid target filename")
        src = self.resolve(src_vpath, require_writable=True)
        if not src.rel_parts:
            raise PermissionDeniedError("Cannot rename a top-level storage root")
        if not src.real_path.exists():
            raise NotFoundError(f"Source does not exist: {src.vpath}")
        parent_vpath = posixpath.dirname(src.vpath)
        dst_vpath = f"{parent_vpath}/{new_name}" if parent_vpath else new_name
        return self.move(src.vpath, dst_vpath, overwrite=overwrite)

    def move(self, src_vpath: str, dst_vpath: str, overwrite: bool = False) -> dict[str, Any]:
        src = self.resolve(src_vpath, require_writable=True)
        dst = self.resolve(dst_vpath, require_writable=True)
        if not src.rel_parts or not dst.rel_parts:
            raise PermissionDeniedError("Cannot move a top-level storage root")
        if not src.real_path.exists():
            raise NotFoundError(f"Source does not exist: {src.vpath}")
        if src.real_path == dst.real_path:
            return self.stat(dst.vpath)
        if dst.real_path.is_relative_to(src.real_path):
            raise BadRequestError("Cannot move a directory into itself")
        if dst.real_path.exists():
            if not overwrite:
                raise ConflictError(f"Destination already exists: {dst.vpath}")
            if dst.real_path.is_dir():
                shutil.rmtree(dst.real_path)
            else:
                dst.real_path.unlink()
        dst.real_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src.real_path), str(dst.real_path))
        return self.stat(dst.vpath)

    def copy(self, src_vpath: str, dst_vpath: str, overwrite: bool = False) -> dict[str, Any]:
        src = self.resolve(src_vpath)
        dst = self.resolve(dst_vpath, require_writable=True)
        if not src.rel_parts or not dst.rel_parts:
            raise PermissionDeniedError("Cannot copy to/from a top-level root directly")
        if not src.real_path.exists():
            raise NotFoundError(f"Source does not exist: {src.vpath}")
        if src.real_path.is_dir() and dst.real_path.is_relative_to(src.real_path):
            raise BadRequestError("Cannot copy a directory into itself")
        if dst.real_path.exists():
            if not overwrite:
                raise ConflictError(f"Destination already exists: {dst.vpath}")
            if dst.real_path.is_dir():
                shutil.rmtree(dst.real_path)
            else:
                dst.real_path.unlink()
        dst.real_path.parent.mkdir(parents=True, exist_ok=True)
        if src.real_path.is_dir():
            shutil.copytree(src.real_path, dst.real_path)
        else:
            shutil.copy2(src.real_path, dst.real_path)
        return self.stat(dst.vpath)

    @staticmethod
    def _send_to_win32_recycle_bin(path: Path) -> bool:
        if sys.platform != "win32":
            return False
        try:
            from ctypes import wintypes

            class _SHFILEOPSTRUCTW(ctypes.Structure):
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR),
                    ("fFlags", wintypes.WORD),
                    ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR),
                ]

            p_from = ctypes.create_unicode_buffer(str(path) + "\0")
            op = _SHFILEOPSTRUCTW(
                hwnd=None,
                wFunc=0x0003,  # FO_DELETE
                pFrom=ctypes.cast(p_from, wintypes.LPCWSTR),
                pTo=None,
                fFlags=0x0040 | 0x0010 | 0x0004 | 0x0400,  # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
                fAnyOperationsAborted=False,
                hNameMappings=None,
                lpszProgressTitle=None,
            )
            rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))  # type: ignore[attr-defined]
            return rc == 0 and not path.exists()
        except Exception:
            return False

    def delete(self, vpath: str, to_trash: bool = True) -> dict[str, Any]:
        res = self.resolve(vpath, require_writable=True)
        if not res.rel_parts:
            raise PermissionDeniedError("Cannot delete a top-level storage root")
        if not res.real_path.exists() and not res.real_path.is_symlink():
            raise NotFoundError(f"Not found: {res.vpath}")

        if to_trash and self._use_win32_recycle_bin:
            if self._send_to_win32_recycle_bin(res.real_path):
                return {"deleted": res.vpath, "trashed_to": "Recycle Bin"}
            err = StorageError("Win32 Recycle Bin move failed")
            err.code = "trash_failed"
            err.status = 500
            raise err

        if to_trash and self.trash_dir is not None:
            self.trash_dir.mkdir(parents=True, exist_ok=True)
            base_name = res.real_path.name
            candidate = self.trash_dir / base_name
            counter = 2
            while candidate.exists() or candidate.is_symlink():
                stem = res.real_path.stem
                suffix = res.real_path.suffix
                candidate = self.trash_dir / f"{stem} ({counter}){suffix}"
                counter += 1
            try:
                shutil.move(str(res.real_path), str(candidate))
                return {"deleted": res.vpath, "trashed_to": candidate.name}
            except OSError as exc:
                err = StorageError(f"trash move failed: {exc}")
                err.code = "trash_failed"
                err.status = 500
                raise err from exc

        if to_trash:
            err = StorageError("no trash backend available")
            err.code = "trash_failed"
            err.status = 500
            raise err

        if res.real_path.is_dir() and not res.real_path.is_symlink():
            shutil.rmtree(res.real_path)
        else:
            res.real_path.unlink()
        return {"deleted": res.vpath, "trashed_to": None}

    def search(
        self,
        query: str,
        root_vpath: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        q = query.strip().lower()
        if not q:
            return []

        norm = normalize_vpath(root_vpath)
        roots_to_scan: list[tuple[RootSpec, Path, str]] = []
        if not norm:
            for r in self._roots.values():
                if r.path.exists():
                    roots_to_scan.append((r, r.path, r.id))
        else:
            res = self.resolve(norm)
            if not res.real_path.is_dir():
                raise BadRequestError("Search root must be a directory")
            roots_to_scan.append((res.root, res.real_path, res.vpath))

        matches: list[dict[str, Any]] = []
        for root, start_path, start_vpath in roots_to_scan:
            for dirpath, dirnames, filenames in os.walk(start_path, followlinks=False):
                dirnames[:] = [
                    d for d in dirnames if not d.startswith(".") and d not in {"node_modules", "__pycache__"}
                ]
                rel = Path(dirpath).relative_to(start_path)
                rel_prefix = "" if str(rel) == "." else rel.as_posix()

                for name in dirnames + filenames:
                    if name.startswith("."):
                        continue
                    if q in name.lower():
                        real = Path(dirpath) / name
                        sub = f"{rel_prefix}/{name}" if rel_prefix else name
                        vp = f"{start_vpath}/{sub}" if sub else start_vpath
                        try:
                            matches.append(
                                self._entry_dict(real, vp, name, readonly=root.readonly)
                            )
                        except OSError:
                            continue
                        if len(matches) >= limit:
                            return matches
        return matches

    def _qlmanage_thumbnail(self, real_path: Path, max_size: int) -> Optional[bytes]:
        if not self._has_qlmanage():
            return None
        try:
            with tempfile.TemporaryDirectory() as ql_dir:
                proc = subprocess.run(
                    ["qlmanage", "-t", "-s", str(max_size), "-o", ql_dir, str(real_path)],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                if proc.returncode == 0:
                    pngs = list(Path(ql_dir).glob("*.png"))
                    if pngs:
                        with Image.open(pngs[0]) as img:
                            img = img.convert("RGB")
                            img.thumbnail((max_size, max_size))
                            out = io.BytesIO()
                            img.save(out, format="JPEG", quality=82, optimize=True)
                            return out.getvalue()
        except (subprocess.TimeoutExpired, OSError):
            return None
        return None

    def thumbnail(self, vpath: str, max_size: int = 320) -> bytes:
        res = self.resolve(vpath)
        if not res.real_path.exists() or res.real_path.is_dir():
            raise NotFoundError(f"Image not found: {vpath}")
        suffix = res.real_path.suffix.lower()
        if suffix in HEIC_EXTS and sys.platform == "darwin" and shutil.which("sips"):
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                proc = subprocess.run(
                    [
                        "sips",
                        "-s",
                        "format",
                        "jpeg",
                        "-s",
                        "formatOptions",
                        "82",
                        "-Z",
                        str(max_size),
                        str(res.real_path),
                        "--out",
                        str(tmp_path),
                    ],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                if proc.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
                    return tmp_path.read_bytes()
            except (subprocess.TimeoutExpired, OSError):
                pass
            finally:
                tmp_path.unlink(missing_ok=True)
        if suffix in DOC_THUMB_EXTS:
            doc_thumb = self._qlmanage_thumbnail(res.real_path, max_size)
            if doc_thumb is not None:
                return doc_thumb
            raise BadRequestError("Unable to render document thumbnail")
        if suffix in VIDEO_EXTS:
            ffmpeg_bin = shutil.which("ffmpeg")
            if ffmpeg_bin:
                with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                try:
                    proc = subprocess.run(
                        [
                            ffmpeg_bin,
                            "-y",
                            "-ss",
                            "00:00:01",
                            "-i",
                            str(res.real_path),
                            "-frames:v",
                            "1",
                            "-vf",
                            f"scale='min({max_size},iw)':'min({max_size},ih)':force_original_aspect_ratio=decrease",
                            str(tmp_path),
                        ],
                        capture_output=True,
                        timeout=12,
                        check=False,
                    )
                    if proc.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
                        return tmp_path.read_bytes()
                except (subprocess.TimeoutExpired, OSError):
                    pass
                finally:
                    tmp_path.unlink(missing_ok=True)
            if suffix in QL_VIDEO_EXTS:
                ql_thumb = self._qlmanage_thumbnail(res.real_path, max_size)
                if ql_thumb is not None:
                    return ql_thumb
            raise BadRequestError("Unable to extract video thumbnail")

        if suffix not in IMAGE_EXTS:
            raise BadRequestError("Thumbnails are only supported for image and video files")
        with Image.open(res.real_path) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((max_size, max_size))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=82, optimize=True)
            return out.getvalue()

    def preview_archive(self, vpath: str, limit: int = 120) -> dict[str, Any]:
        res = self.resolve(vpath)
        if not res.real_path.exists() or res.real_path.is_dir():
            raise NotFoundError(f"File not found: {vpath}")
        suffix = res.real_path.suffix.lower()
        if suffix not in ARCHIVE_EXTS:
            raise BadRequestError("Not a supported archive format")
        try:
            with zipfile.ZipFile(res.real_path, "r") as zf:
                infos = zf.infolist()
                items = [
                    {
                        "name": zi.filename,
                        "size": 0 if zi.is_dir() else zi.file_size,
                        "is_dir": zi.is_dir(),
                    }
                    for zi in infos[:limit]
                ]
                return {
                    "kind": "archive",
                    "total": len(infos),
                    "truncated": len(infos) > limit,
                    "entries": items,
                }
        except (zipfile.BadZipFile, OSError) as exc:
            raise BadRequestError(f"Cannot inspect archive: {exc}")

    def _symlink_escapes_root(self, fp: Path, root: Path) -> bool:
        """Return True if `fp` is a symlink whose target escapes `root` (or is missing)."""
        try:
            if not fp.is_symlink():
                return False
            target = fp.resolve(strict=False)
            # Symlink to a nonexistent target is treated as unsafe.
            if not target.exists():
                return True
            try:
                target.relative_to(root)
            except ValueError:
                return True
            return False
        except OSError:
            return True

    def _write_zip_into(self, zf: zipfile.ZipFile, vpaths: list[str]) -> None:
        for vp in vpaths:
            res = self.resolve(vp)
            if not res.real_path.exists():
                raise NotFoundError(f"Not found: {vp}")
            root_real = res.root.path
            base_name = res.real_path.name
            if res.real_path.is_file():
                if self._symlink_escapes_root(res.real_path, root_real):
                    continue
                zf.write(res.real_path, arcname=base_name)
            else:
                for dirpath, dirnames, filenames in os.walk(res.real_path, followlinks=False):
                    dir_p = Path(dirpath)
                    kept_dirs: list[str] = []
                    for d in dirnames:
                        if d.startswith("."):
                            continue
                        dp = dir_p / d
                        if self._symlink_escapes_root(dp, root_real):
                            continue
                        kept_dirs.append(d)
                    dirnames[:] = kept_dirs
                    rel = dir_p.relative_to(res.real_path)
                    arc_dir = base_name if str(rel) == "." else f"{base_name}/{rel.as_posix()}"
                    if not dirnames and not filenames:
                        zf.writestr(arc_dir + "/", b"")
                    for fn in filenames:
                        if fn.startswith("."):
                            continue
                        fp = dir_p / fn
                        if self._symlink_escapes_root(fp, root_real):
                            continue
                        zf.write(fp, arcname=f"{arc_dir}/{fn}")

    def build_zip_bytes(self, vpaths: list[str]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            self._write_zip_into(zf, vpaths)
        return buf.getvalue()

    def build_zip_tempfile(self, vpaths: list[str]) -> Path:
        """Create a ZIP archive in a temporary file without buffering it in memory."""
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                self._write_zip_into(zf, vpaths)
            return tmp_path
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def iter_temp_file_chunks(tmp_path: Path, chunk_size: int = 262144) -> Iterator[bytes]:
        try:
            with tmp_path.open("rb") as fh:
                while True:
                    chunk = fh.read(chunk_size)
                    if not chunk:
                        break
                    yield chunk
        finally:
            tmp_path.unlink(missing_ok=True)

    def iter_file_range(
        self,
        vpath: str,
        start: int,
        end: int,
        chunk_size: int = 262144,
    ) -> Iterator[bytes]:
        res = self.resolve(vpath)
        if not res.real_path.exists() or res.real_path.is_dir():
            raise NotFoundError(f"Not found: {vpath}")
        remaining = end - start + 1
        with res.real_path.open("rb") as fh:
            fh.seek(start)
            while remaining > 0:
                to_read = min(chunk_size, remaining)
                data = fh.read(to_read)
                if not data:
                    break
                remaining -= len(data)
                yield data


def parse_http_byte_range(
    range_hdr: Optional[str],
    total: int,
) -> tuple[int, int, int, Optional[str]]:
    """Parse an HTTP Range header into (status, start, end, content_range).

    Supports bytes=start-end, bytes=start-, and suffix bytes=-N.
    Raises ValueError when the requested range is unsatisfiable (HTTP 416).
    """
    if total <= 0:
        return 200, 0, -1, None
    if not range_hdr or not range_hdr.startswith("bytes="):
        return 200, 0, total - 1, None
    spec = range_hdr[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return 200, 0, total - 1, None
    s_str, e_str = spec.split("-", 1)
    s_str = s_str.strip()
    e_str = e_str.strip()
    if not s_str and not e_str:
        raise ValueError("Empty byte range")
    try:
        if not s_str:
            suffix_len = int(e_str)
            if suffix_len <= 0:
                raise ValueError("Invalid suffix byte range")
            start = max(0, total - suffix_len)
            end = total - 1
        else:
            start = int(s_str)
            end = int(e_str) if e_str else total - 1
    except ValueError as exc:
        raise ValueError("Invalid byte range") from exc
    if start < 0 or start >= total or end < start:
        raise ValueError("Range not satisfiable")
    return 206, start, min(end, total - 1), f"bytes {start}-{min(end, total - 1)}/{total}"


@dataclass
class AccessPolicy:
    """Per-peer or default folder/file visibility and access control policy."""

    allowed_roots: Optional[list[str]] = None
    allowed_paths: Optional[list[str]] = None
    denied_paths: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.allowed_roots is not None:
            self.allowed_roots = [normalize_vpath(r) for r in self.allowed_roots if normalize_vpath(r)]
        if self.allowed_paths is not None:
            self.allowed_paths = [normalize_vpath(p) for p in self.allowed_paths if normalize_vpath(p)]
        if self.denied_paths is None:
            self.denied_paths = []
        else:
            self.denied_paths = [normalize_vpath(p) for p in self.denied_paths if normalize_vpath(p)]

    def is_unrestricted(self) -> bool:
        return (
            self.allowed_roots is None
            and self.allowed_paths is None
            and not self.denied_paths
        )

    def _is_denied_vpath(self, norm: str) -> bool:
        for dp in self.denied_paths:
            if norm == dp or norm.startswith(dp + "/"):
                return True
        return False

    def is_path_allowed(self, vpath: str) -> bool:
        """True if `vpath` itself (and direct children unless denied) may be read/written."""
        norm = normalize_vpath(vpath)
        if not norm:
            return True
        if self._is_denied_vpath(norm):
            return False
        root_id = norm.split("/", 1)[0]
        if self.allowed_roots is None and self.allowed_paths is None:
            return True
        if self.allowed_roots is not None and root_id in self.allowed_roots:
            return True
        if self.allowed_paths is not None:
            for ap in self.allowed_paths:
                if norm == ap or norm.startswith(ap + "/"):
                    return True
        return False

    def is_path_traversable(self, vpath: str) -> bool:
        """True if `vpath` is directly allowed OR is an ancestor directory of an allowed path."""
        norm = normalize_vpath(vpath)
        if not norm:
            return True
        if self._is_denied_vpath(norm):
            return False
        if self.is_path_allowed(norm):
            return True
        if self.allowed_paths:
            prefix = norm + "/"
            for ap in self.allowed_paths:
                if ap.startswith(prefix) and not self._is_denied_vpath(ap):
                    return True
        return False

    def is_root_visible(self, root_id: str) -> bool:
        return self.is_path_traversable(root_id)

    def denied_real_paths(self, base: LocalStorageProvider) -> list[Path]:
        """Resolve real filesystem paths blocked via denied_paths or unchecked roots.

        Handles overlapping roots (e.g. `Home` containing `Desktop`) without
        accidentally blocking an explicitly allowed child root (e.g. `Desktop`
        allowed while `Home` is unchecked).
        """
        if self.is_unrestricted():
            return []
        roots = {r.id: r for r in base.get_roots()}
        allowed_real: list[Path] = []
        if self.allowed_roots is not None:
            for rid in self.allowed_roots:
                r = roots.get(rid)
                if r is not None:
                    allowed_real.append(r.path)
        if self.allowed_paths:
            for ap in self.allowed_paths:
                if self._is_denied_vpath(ap):
                    continue
                try:
                    allowed_real.append(base.resolve(ap).real_path)
                except StorageError:
                    continue

        blocked: list[Path] = []
        for dp in self.denied_paths:
            try:
                blocked.append(base.resolve(dp).real_path)
            except StorageError:
                continue

        if self.allowed_roots is not None:
            for rid, root in roots.items():
                if self.is_root_visible(rid):
                    continue
                # Do NOT block this root's real path if an allowed root/path lives strictly beneath it
                if any(ar.is_relative_to(root.path) for ar in allowed_real):
                    continue
                blocked.append(root.path)
        return blocked


class ScopedStorageProvider:
    """Enforces a dynamic `AccessPolicy` over a `LocalStorageProvider` for peer access."""

    def __init__(
        self,
        base: LocalStorageProvider,
        get_policy: Any,
    ) -> None:
        self._base = base
        self._get_policy = get_policy

    @property
    def trash_dir(self) -> Optional[Path]:
        return self._base.trash_dir

    @staticmethod
    def iter_temp_file_chunks(tmp_path: Path, chunk_size: int = 262144) -> Iterator[bytes]:
        return LocalStorageProvider.iter_temp_file_chunks(tmp_path, chunk_size=chunk_size)

    def _policy(self) -> AccessPolicy:
        pol = self._get_policy()
        if isinstance(pol, AccessPolicy):
            return pol
        if isinstance(pol, dict):
            return AccessPolicy(
                allowed_roots=pol.get("allowed_roots"),
                allowed_paths=pol.get("allowed_paths"),
                denied_paths=list(pol.get("denied_paths") or []),
            )
        return AccessPolicy()

    def _real_is_blocked(self, real_path: Path, blocked_reals: list[Path]) -> bool:
        for bp in blocked_reals:
            if real_path == bp or real_path.is_relative_to(bp):
                return True
        return False

    def _allowed_real_paths(self, pol: AccessPolicy) -> Optional[list[Path]]:
        if pol.allowed_roots is None and pol.allowed_paths is None:
            return None
        roots = {r.id: r for r in self._base.get_roots()}
        allowed_real: list[Path] = []
        if pol.allowed_roots is not None:
            for rid in pol.allowed_roots:
                if pol._is_denied_vpath(rid):
                    continue
                r = roots.get(rid)
                if r is not None:
                    allowed_real.append(r.path)
        if pol.allowed_paths is not None:
            for ap in pol.allowed_paths:
                if pol._is_denied_vpath(ap):
                    continue
                try:
                    allowed_real.append(self._base.resolve(ap).real_path)
                except StorageError:
                    continue
        return allowed_real

    def _real_allowed_by_policy(self, real_path: Path, pol: AccessPolicy) -> bool:
        allowed_reals = self._allowed_real_paths(pol)
        if allowed_reals is None:
            return True
        return any(real_path == ap or real_path.is_relative_to(ap) for ap in allowed_reals)

    def _resolved_entry_allowed(self, res: ResolvedPath, pol: AccessPolicy, blocked_reals: list[Path]) -> bool:
        if blocked_reals and self._real_is_blocked(res.real_path, blocked_reals):
            return False
        cand_lexical = res.root.path.joinpath(*res.rel_parts) if res.rel_parts else res.root.path
        if cand_lexical.is_symlink() or res.real_path != cand_lexical:
            if not self._real_allowed_by_policy(res.real_path, pol):
                return False
        return True

    def _ensure_allowed(self, vpath: str, *, allow_traversable: bool = False) -> tuple[str, AccessPolicy]:
        norm = normalize_vpath(vpath)
        pol = self._policy()
        if not norm:
            return norm, pol
        ok = pol.is_path_traversable(norm) if allow_traversable else pol.is_path_allowed(norm)
        if not ok:
            raise PermissionDeniedError(f"Access to '{norm}' is blocked by the host device")
        blocked_reals = pol.denied_real_paths(self._base)
        if blocked_reals or pol.allowed_roots is not None or pol.allowed_paths is not None:
            res = self._base.resolve(norm)
            if not self._resolved_entry_allowed(res, pol, blocked_reals):
                raise PermissionDeniedError(f"Access to '{norm}' is blocked by the host device")
        return norm, pol

    def get_roots(self) -> list[RootSpec]:
        pol = self._policy()
        return [r for r in self._base.get_roots() if pol.is_root_visible(r.id)]

    def resolve(self, vpath: str, *, require_writable: bool = False) -> ResolvedPath:
        norm, _ = self._ensure_allowed(vpath, allow_traversable=False)
        return self._base.resolve(norm, require_writable=require_writable)

    def list_roots_entries(self) -> list[dict[str, Any]]:
        pol = self._policy()
        entries = self._base.list_roots_entries()
        if pol.is_unrestricted():
            return entries
        return [e for e in entries if pol.is_root_visible(str(e.get("root_id") or e.get("path") or ""))]

    def list_dir(self, vpath: str = "", include_hidden: bool = False) -> dict[str, Any]:
        norm = normalize_vpath(vpath)
        pol = self._policy()
        if not norm:
            return {
                "path": "",
                "name": "Storage",
                "entries": self.list_roots_entries(),
            }
        self._ensure_allowed(norm, allow_traversable=True)
        res = self._base.list_dir(norm, include_hidden=include_hidden)
        if pol.is_unrestricted():
            return res
        blocked_reals = pol.denied_real_paths(self._base)
        filtered: list[dict[str, Any]] = []
        for entry in res.get("entries", []):
            child_vp = str(entry.get("path") or "")
            is_dir = bool(entry.get("is_dir"))
            ok = pol.is_path_traversable(child_vp) if is_dir else pol.is_path_allowed(child_vp)
            if not ok:
                continue
            try:
                c_res = self._base.resolve(child_vp)
                if not self._resolved_entry_allowed(c_res, pol, blocked_reals):
                    continue
            except StorageError:
                continue
            filtered.append(entry)
        res["entries"] = filtered
        return res

    def stat(self, vpath: str) -> dict[str, Any]:
        norm = normalize_vpath(vpath)
        if not norm:
            return self._base.stat("")
        self._ensure_allowed(norm, allow_traversable=True)
        return self._base.stat(norm)

    def read_chunk(self, vpath: str, offset: int = 0, length: int = 262144) -> dict[str, Any]:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.read_chunk(norm, offset=offset, length=length)

    def read_bytes(self, vpath: str, max_bytes: int = 20 * 1024 * 1024) -> bytes:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.read_bytes(norm, max_bytes=max_bytes)

    def write_chunk(
        self,
        vpath: str,
        data: bytes,
        offset: int = 0,
        truncate: bool = False,
        create_parents: bool = True,
    ) -> dict[str, Any]:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.write_chunk(norm, data, offset=offset, truncate=truncate, create_parents=create_parents)

    def write_bytes_atomic(self, vpath: str, data: bytes, create_parents: bool = True) -> dict[str, Any]:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.write_bytes_atomic(norm, data, create_parents=create_parents)

    def mkdir(self, vpath: str, exist_ok: bool = False) -> dict[str, Any]:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.mkdir(norm, exist_ok=exist_ok)

    def rename(self, src_vpath: str, new_name: str, overwrite: bool = False) -> dict[str, Any]:
        if not new_name or "/" in new_name or "\\" in new_name or new_name in {".", ".."}:
            raise BadRequestError("Invalid target filename")
        norm, _ = self._ensure_allowed(src_vpath)
        parent = posixpath.dirname(norm)
        dst_vpath = f"{parent}/{new_name}" if parent else new_name
        self._ensure_allowed(dst_vpath)
        return self._base.rename(norm, new_name, overwrite=overwrite)

    def move(self, src_vpath: str, dst_vpath: str, overwrite: bool = False) -> dict[str, Any]:
        src_norm, _ = self._ensure_allowed(src_vpath)
        dst_norm, _ = self._ensure_allowed(dst_vpath)
        return self._base.move(src_norm, dst_norm, overwrite=overwrite)

    def copy(self, src_vpath: str, dst_vpath: str, overwrite: bool = False) -> dict[str, Any]:
        src_norm, _ = self._ensure_allowed(src_vpath)
        dst_norm, _ = self._ensure_allowed(dst_vpath)
        return self._base.copy(src_norm, dst_norm, overwrite=overwrite)

    def delete(self, vpath: str, to_trash: bool = True) -> dict[str, Any]:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.delete(norm, to_trash=to_trash)

    def search(self, query: str, root_vpath: str = "", limit: int = 100) -> list[dict[str, Any]]:
        pol = self._policy()
        if pol.is_unrestricted():
            return self._base.search(query, root_vpath=root_vpath, limit=limit)
        norm_root = normalize_vpath(root_vpath)
        if norm_root:
            self._ensure_allowed(norm_root, allow_traversable=True)
            search_roots = [norm_root]
        else:
            search_roots = [r.id for r in self.get_roots()]
        blocked_reals = pol.denied_real_paths(self._base)
        out: list[dict[str, Any]] = []
        for sr in search_roots:
            if len(out) >= limit:
                break
            hits = self._base.search(query, root_vpath=sr, limit=max(limit * 2, 100))
            for item in hits:
                vp = str(item.get("path") or "")
                if not pol.is_path_allowed(vp):
                    continue
                try:
                    c_res = self._base.resolve(vp)
                    if not self._resolved_entry_allowed(c_res, pol, blocked_reals):
                        continue
                except StorageError:
                    continue
                out.append(item)
                if len(out) >= limit:
                    break
        return out

    def thumbnail(self, vpath: str, max_size: int = 320) -> bytes:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.thumbnail(norm, max_size=max_size)

    def preview_archive(self, vpath: str, limit: int = 120) -> dict[str, Any]:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.preview_archive(norm, limit=limit)

    def _write_zip_filtered(self, zf: zipfile.ZipFile, vpaths: list[str]) -> None:
        pol = self._policy()
        blocked_reals = pol.denied_real_paths(self._base)
        for vp in vpaths:
            norm, _ = self._ensure_allowed(vp, allow_traversable=True)
            res = self._base.resolve(norm)
            if not res.real_path.exists():
                raise NotFoundError(f"Not found: {vp}")
            root_real = res.root.path
            base_name = res.real_path.name
            if res.real_path.is_file():
                self._ensure_allowed(norm)
                if self._base._symlink_escapes_root(res.real_path, root_real):
                    continue
                zf.write(res.real_path, arcname=base_name)
            else:
                for dirpath, dirnames, filenames in os.walk(res.real_path, followlinks=False):
                    dir_p = Path(dirpath)
                    rel = dir_p.relative_to(res.real_path)
                    rel_posix = "" if str(rel) == "." else rel.as_posix()
                    cur_vp = f"{norm}/{rel_posix}" if rel_posix else norm
                    kept_dirs: list[str] = []
                    for d in dirnames:
                        if d.startswith("."):
                            continue
                        dp = dir_p / d
                        if self._base._symlink_escapes_root(dp, root_real):
                            continue
                        d_vp = f"{cur_vp}/{d}"
                        if not pol.is_path_traversable(d_vp):
                            continue
                        resolved_d = dp.resolve(strict=False)
                        if not resolved_d.is_relative_to(root_real):
                            continue
                        if blocked_reals and self._real_is_blocked(resolved_d, blocked_reals):
                            continue
                        if (dp.is_symlink() or resolved_d != dp) and not self._real_allowed_by_policy(resolved_d, pol):
                            continue
                        kept_dirs.append(d)
                    dirnames[:] = kept_dirs
                    arc_dir = base_name if not rel_posix else f"{base_name}/{rel_posix}"
                    for fn in filenames:
                        if fn.startswith("."):
                            continue
                        fp = dir_p / fn
                        if self._base._symlink_escapes_root(fp, root_real):
                            continue
                        f_vp = f"{cur_vp}/{fn}"
                        if not pol.is_path_allowed(f_vp):
                            continue
                        resolved_f = fp.resolve(strict=False)
                        if not resolved_f.is_relative_to(root_real):
                            continue
                        if blocked_reals and self._real_is_blocked(resolved_f, blocked_reals):
                            continue
                        if (fp.is_symlink() or resolved_f != fp) and not self._real_allowed_by_policy(resolved_f, pol):
                            continue
                        zf.write(fp, arcname=f"{arc_dir}/{fn}")

    def build_zip_bytes(self, vpaths: list[str]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            self._write_zip_filtered(zf, vpaths)
        return buf.getvalue()

    def build_zip_tempfile(self, vpaths: list[str]) -> Path:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                self._write_zip_filtered(zf, vpaths)
            return tmp_path
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def iter_file_range(
        self,
        vpath: str,
        start: int,
        end: int,
        chunk_size: int = 262144,
    ) -> Iterator[bytes]:
        norm, _ = self._ensure_allowed(vpath)
        return self._base.iter_file_range(norm, start, end, chunk_size=chunk_size)

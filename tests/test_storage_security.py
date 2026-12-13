"""Tests for sandboxed LocalStorageProvider security and file operations."""

import io
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from noborders.core.config import RootSpec
from noborders.core.storage import (
    BadRequestError,
    ConflictError,
    LocalStorageProvider,
    NotFoundError,
    PermissionDeniedError,
)


def _make_storage(tmp_path: Path):
    root_rw = tmp_path / "rw_root"
    root_ro = tmp_path / "ro_root"
    outside = tmp_path / "outside_secret"
    trash = tmp_path / "trash"
    root_rw.mkdir()
    root_ro.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("top secret", encoding="utf-8")
    (root_ro / "readme.txt").write_text("readonly content", encoding="utf-8")

    provider = LocalStorageProvider(
        [
            RootSpec(id="docs", name="Docs", path=root_rw),
            RootSpec(id="ro", name="ReadOnly", path=root_ro, readonly=True),
        ],
        trash_dir=trash,
    )
    return provider, root_rw, root_ro, outside, trash


def test_storage_crud_search_thumbnail_zip_and_trash(tmp_path: Path):
    sp, root_rw, _, _, trash = _make_storage(tmp_path)

    roots = sp.list_dir("")
    assert [r["root_id"] for r in roots["entries"]] == ["docs", "ro"]

    sp.mkdir("docs/projects/demo", exist_ok=True)
    sp.write_bytes_atomic("docs/projects/demo/hello.py", b"print('hi')\n")
    assert sp.read_bytes("docs/projects/demo/hello.py") == b"print('hi')\n"

    sp.write_chunk("docs/chunked.bin", b"ABCDE", offset=0, truncate=True)
    sp.write_chunk("docs/chunked.bin", b"123", offset=5, truncate=False)
    c1 = sp.read_chunk("docs/chunked.bin", offset=2, length=4)
    assert c1["length"] == 4
    assert c1["eof"] is False

    sp.rename("docs/projects/demo/hello.py", "main.py")
    sp.copy("docs/projects/demo/main.py", "docs/main_copy.py")
    sp.move("docs/main_copy.py", "docs/projects/moved.py")
    assert sp.stat("docs/projects/moved.py")["size"] == len(b"print('hi')\n")

    hits = sp.search("moved")
    assert len(hits) == 1 and hits[0]["path"] == "docs/projects/moved.py"

    img = Image.new("RGB", (800, 600), color=(30, 144, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    sp.write_bytes_atomic("docs/photo.jpg", buf.getvalue())
    thumb = sp.thumbnail("docs/photo.jpg", max_size=200)
    with Image.open(io.BytesIO(thumb)) as t_img:
        assert max(t_img.size) <= 200

    sp.write_bytes_atomic("docs/clip.mp4", b"\x00\x00\x00\x18ftypmp42")
    sp.write_bytes_atomic("docs/movie.mkv", b"matroska")
    assert sp.stat("docs/clip.mp4")["mime"] == "video/mp4"
    assert sp.stat("docs/movie.mkv")["mime"] == "video/x-matroska"

    z_bytes = sp.build_zip_bytes(["docs/projects"])
    with zipfile.ZipFile(io.BytesIO(z_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "projects/moved.py" in names
        assert "projects/demo/main.py" in names

    sp.delete("docs/projects/moved.py", to_trash=True)
    assert (trash / "moved.py").exists()
    with pytest.raises(NotFoundError):
        sp.stat("docs/projects/moved.py")

    sp.delete("docs/chunked.bin", to_trash=False)
    assert not (root_rw / "chunked.bin").exists()


def test_storage_security_traversal_symlink_and_readonly(tmp_path: Path):
    sp, root_rw, _, outside, _ = _make_storage(tmp_path)

    with pytest.raises(PermissionDeniedError):
        sp.list_dir("docs/../outside_secret")

    with pytest.raises(BadRequestError):
        sp.list_dir("docs/\x00bad")

    escape_link = root_rw / "evil_link"
    escape_link.symlink_to(outside / "secret.txt")
    listing = sp.list_dir("docs")
    assert all(e["name"] != "evil_link" for e in listing["entries"])
    with pytest.raises(PermissionDeniedError):
        sp.read_bytes("docs/evil_link")

    with pytest.raises(PermissionDeniedError):
        sp.write_bytes_atomic("ro/hack.txt", b"no")
    with pytest.raises(PermissionDeniedError):
        sp.delete("ro/readme.txt")

    sp.mkdir("docs/a/b", exist_ok=True)
    with pytest.raises(BadRequestError):
        sp.move("docs/a", "docs/a/b/a")
    with pytest.raises(ConflictError):
        sp.mkdir("docs/a", exist_ok=False)


def test_streaming_zip_tempfile_and_video_stat_flags(tmp_path: Path):
    sp, root_rw, _, _, _ = _make_storage(tmp_path)
    (root_rw / "clip.mp4").write_bytes(b"\x00\x00\x00\x20ftypisom")
    info = sp.stat("docs/clip.mp4")
    assert info["ext"] == ".mp4"
    # has_thumb reflects runtime ffmpeg/qlmanage availability without breaking metadata
    assert isinstance(info["has_thumb"], bool)

    (root_rw / "bundle").mkdir()
    (root_rw / "bundle" / "a.bin").write_bytes(b"A" * 65536)
    tmp_zip = sp.build_zip_tempfile(["docs/bundle"])
    assert tmp_zip.exists()
    data = b"".join(sp.iter_temp_file_chunks(tmp_zip, chunk_size=4096))
    assert not tmp_zip.exists()
    assert len(data) > 20

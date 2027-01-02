"""Native macOS app, Swift unit tests, CLI entrypoints, and macOS Hub runtime verification."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import json
import os
import platform
import plistlib
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from noborders.core.config import MacConfig, RootSpec
from noborders.core.discovery import BonjourAdvertiser
from noborders.hub.clipboard import ClipboardManager, _read_macos_pasteboard_change_count
from noborders.hub.webdav_mounts import WebDAVMountManager
from noborders.mac.server import MacHubServer

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_BUNDLE = REPO_ROOT / "NoBorders.app"
DEV_APP_BUNDLE = REPO_ROOT / "build" / "NoBorders-dev.app"
SWIFT_APP_DIR = REPO_ROOT / "noborders" / "mac" / "app"
SWIFT_TESTS_FILE = REPO_ROOT / "tests" / "macos_swift_tests.swift"
SWIFT_FRAMEWORKS = [
    "-framework", "AppKit",
    "-framework", "SwiftUI",
    "-framework", "CoreImage",
    "-framework", "Combine",
    "-framework", "UserNotifications",
    "-framework", "AVFoundation",
    "-framework", "CoreMedia",
    "-framework", "UniformTypeIdentifiers",
]


def _require_darwin() -> None:
    if sys.platform != "darwin":
        pytest.skip("macOS only")


def _venv_bin_dir() -> Path:
    exe_dir = Path(sys.executable).resolve().parent
    candidates = (
        [exe_dir, REPO_ROOT / ".venv" / "Scripts", REPO_ROOT / ".venv" / "bin"]
        if sys.platform == "win32"
        else [exe_dir, REPO_ROOT / ".venv" / "bin"]
    )
    suffixes = (".exe", ".cmd", ".bat", "") if sys.platform == "win32" else ("",)
    for cand in candidates:
        if any((cand / f"noborders-hub{sfx}").is_file() for sfx in suffixes):
            return cand
    return candidates[1]


def _cli_path(name: str) -> Path:
    bin_dir = _venv_bin_dir()
    suffixes = (".exe", ".cmd", ".bat", "") if sys.platform == "win32" else ("",)
    for sfx in suffixes:
        candidate = bin_dir / f"{name}{sfx}"
        if candidate.is_file():
            return candidate
    found = shutil.which(name)
    if found:
        return Path(found)
    return bin_dir / (f"{name}.exe" if sys.platform == "win32" else name)


def _is_clean_exit(rc: int) -> bool:
    if sys.platform == "win32":
        return rc in (0, 1, 15)
    return rc in (0, -signal.SIGTERM)


def _read_pyproject_version() -> str:
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    assert m, "Missing [project].version in pyproject.toml"
    return m.group(1).strip()


def _resolve_bundle_version() -> int:
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "resolve_version.py"), "--pyproject", str(REPO_ROOT / "pyproject.toml"), "--format", "json"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    payload = json.loads(res.stdout)
    return int(payload["NOBORDERS_BUNDLE_VERSION"])


def _http_get_json(url: str, timeout: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def _poll_http_json(url: str, proc: subprocess.Popen[str], timeout: float = 12.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"Subprocess exited prematurely with code {proc.returncode}")
        try:
            return _http_get_json(url, timeout=1.5)
        except Exception as exc:
            last_err = exc
            time.sleep(0.1)
    raise AssertionError(f"Timed out polling {url}: {last_err}")


def _terminate_proc(proc: subprocess.Popen[str], timeout: float = 10.0) -> int:
    if proc.poll() is None:
        if sys.platform == "win32":
            proc.terminate()
        else:
            proc.send_signal(signal.SIGTERM)
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
            raise AssertionError("Subprocess did not terminate cleanly on terminate/SIGTERM")
    return proc.returncode


def _wait_proc_output_match(
    proc: subprocess.Popen[str],
    pattern: str,
    timeout: float = 15.0,
) -> tuple[re.Match[str] | None, str]:
    assert proc.stdout is not None
    chunks: queue.Queue[str | None] = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                chunks.put(line)
        finally:
            chunks.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    buf = ""
    compiled = re.compile(pattern)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        m = compiled.search(buf)
        if m:
            return m, buf
        remaining = max(0.05, deadline - time.monotonic())
        try:
            item = chunks.get(timeout=min(0.25, remaining))
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if item is None:
            break
        buf += item
    return compiled.search(buf), buf


class _MacPasteboardSnapshot:
    """Lossless save/restore of NSPasteboard.generalPasteboard items across all UTI types."""

    def __init__(self) -> None:
        self._items: list[list[tuple[str, bytes]]] = []
        self._objc = None
        self._fns: dict[str, Any] = {}

    def _init_runtime(self) -> None:
        if self._objc is not None:
            return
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

        self._objc = objc
        self._fns = {
            "msg0": ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
            "msg1": ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
            "msg_idx": ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)(("objc_msgSend", objc)),
            "msg_ulong": ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
            "msg_long": ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
            "msg_cstr": ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
            "msg_bool_1": ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
            "msg_bool_2": ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
            "msg_bytes_len": ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)(("objc_msgSend", objc)),
            "msg_void": ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
            "msg_void_1": ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc)),
        }

    def save(self) -> None:
        self._init_runtime()
        objc = self._objc
        assert objc is not None
        f = self._fns
        pool = objc.objc_autoreleasePoolPush()
        saved: list[list[tuple[str, bytes]]] = []
        try:
            pb = f["msg0"](objc.objc_getClass(b"NSPasteboard"), objc.sel_registerName(b"generalPasteboard"))
            if not pb:
                return
            items = f["msg0"](pb, objc.sel_registerName(b"pasteboardItems"))
            if not items:
                return
            n_items = f["msg_ulong"](items, objc.sel_registerName(b"count"))
            sel_obj_at = objc.sel_registerName(b"objectAtIndex:")
            sel_types = objc.sel_registerName(b"types")
            sel_utf8 = objc.sel_registerName(b"UTF8String")
            sel_data_for_type = objc.sel_registerName(b"dataForType:")
            sel_length = objc.sel_registerName(b"length")
            sel_bytes = objc.sel_registerName(b"bytes")
            for i in range(n_items):
                item = f["msg_idx"](items, sel_obj_at, i)
                types = f["msg0"](item, sel_types)
                n_types = f["msg_ulong"](types, objc.sel_registerName(b"count")) if types else 0
                entries: list[tuple[str, bytes]] = []
                for j in range(n_types):
                    t_ns = f["msg_idx"](types, sel_obj_at, j)
                    t_raw = f["msg_cstr"](t_ns, sel_utf8)
                    if not t_raw:
                        continue
                    t_str = t_raw.decode("utf-8", errors="strict")
                    d_ns = f["msg1"](item, sel_data_for_type, t_ns)
                    if not d_ns:
                        continue
                    d_len = f["msg_ulong"](d_ns, sel_length)
                    if d_len == 0:
                        entries.append((t_str, b""))
                    else:
                        ptr = f["msg0"](d_ns, sel_bytes)
                        if ptr:
                            entries.append((t_str, ctypes.string_at(ptr, d_len)))
                if entries:
                    saved.append(entries)
            self._items = saved
        finally:
            objc.objc_autoreleasePoolPop(pool)

    def restore(self) -> None:
        self._init_runtime()
        objc = self._objc
        assert objc is not None
        f = self._fns
        pool = objc.objc_autoreleasePoolPush()
        try:
            pb = f["msg0"](objc.objc_getClass(b"NSPasteboard"), objc.sel_registerName(b"generalPasteboard"))
            if not pb:
                return
            f["msg_long"](pb, objc.sel_registerName(b"clearContents"))
            if not self._items:
                return
            arr = f["msg0"](objc.objc_getClass(b"NSMutableArray"), objc.sel_registerName(b"array"))
            pb_item_cls = objc.objc_getClass(b"NSPasteboardItem")
            ns_string_cls = objc.objc_getClass(b"NSString")
            ns_data_cls = objc.objc_getClass(b"NSData")
            sel_alloc = objc.sel_registerName(b"alloc")
            sel_init = objc.sel_registerName(b"init")
            sel_release = objc.sel_registerName(b"release")
            sel_str_utf8 = objc.sel_registerName(b"stringWithUTF8String:")
            sel_data_bytes = objc.sel_registerName(b"dataWithBytes:length:")
            sel_set_data = objc.sel_registerName(b"setData:forType:")
            sel_add_obj = objc.sel_registerName(b"addObject:")
            sel_write_objs = objc.sel_registerName(b"writeObjects:")

            for item_entries in self._items:
                pb_item = f["msg0"](f["msg0"](pb_item_cls, sel_alloc), sel_init)
                try:
                    for uti, blob in item_entries:
                        t_ns = f["msg1"](ns_string_cls, sel_str_utf8, uti.encode("utf-8"))
                        buf = ctypes.create_string_buffer(blob, len(blob)) if blob else ctypes.create_string_buffer(1)
                        d_ns = f["msg_bytes_len"](ns_data_cls, sel_data_bytes, ctypes.cast(buf, ctypes.c_void_p), len(blob))
                        if t_ns and d_ns:
                            f["msg_bool_2"](pb_item, sel_set_data, d_ns, t_ns)
                    f["msg_void_1"](arr, sel_add_obj, pb_item)
                finally:
                    f["msg_void"](pb_item, sel_release)
            f["msg_bool_1"](pb, sel_write_objs, arr)
        finally:
            objc.objc_autoreleasePoolPop(pool)


# ---------------------------------------------------------------------------
# 1. Swift Unit Tests & Standalone NoBorders.app Bundle Readiness
# ---------------------------------------------------------------------------


def test_macos_swift_unit_tests(tmp_path: Path) -> None:
    """Compile and execute tests/macos_swift_tests.swift against noborders/mac/app sources."""
    _require_darwin()
    assert SWIFT_TESTS_FILE.is_file(), f"Missing Swift test runner: {SWIFT_TESTS_FILE}"

    swift_sources = sorted(
        [p for p in SWIFT_APP_DIR.glob("*.swift") if p.name != "NoBordersAppMain.swift"]
        + list((SWIFT_APP_DIR / "Views").glob("*.swift")),
        key=lambda p: str(p),
    )
    assert swift_sources, f"No Swift sources found under {SWIFT_APP_DIR}"

    arch = platform.machine() or "arm64"
    out_bin = tmp_path / "macos_swift_tests"
    compile_cmd = [
        "swiftc",
        "-parse-as-library",
        "-target",
        f"{arch}-apple-macos13.0",
        *SWIFT_FRAMEWORKS,
        *[str(p) for p in swift_sources],
        str(SWIFT_TESTS_FILE),
        "-o",
        str(out_bin),
    ]
    comp = subprocess.run(compile_cmd, capture_output=True, text=True, timeout=60)
    assert comp.returncode == 0, f"swiftc failed:\nSTDOUT:\n{comp.stdout}\nSTDERR:\n{comp.stderr}"

    run_res = subprocess.run([str(out_bin)], capture_output=True, text=True, timeout=30)
    assert run_res.returncode == 0, (
        f"macos_swift_tests failed (exit={run_res.returncode}):\n"
        f"STDOUT:\n{run_res.stdout}\nSTDERR:\n{run_res.stderr}"
    )


def test_standalone_macos_app_bundle(tmp_path: Path) -> None:
    """Verify standalone NoBorders.app metadata, universal arch, codesign, smoke hooks, and web assets."""
    _require_darwin()
    require_standalone = os.environ.get("NOBORDERS_REQUIRE_STANDALONE_APP", "0").strip() == "1"
    hub_bin = APP_BUNDLE / "Contents" / "Resources" / "hub" / "NoBordersHub"
    legacy_dev_config = APP_BUNDLE / "Contents" / "Resources" / "hub-config.json"

    if not APP_BUNDLE.is_dir():
        if not require_standalone and DEV_APP_BUNDLE.is_dir():
            pytest.skip(
                "Only a dev NoBorders bundle was found at build/NoBorders-dev.app; "
                "build the standalone app via ./scripts/build-mac-app.sh --no-install --standalone"
            )
        pytest.fail(
            f"Standalone NoBorders.app not found at {APP_BUNDLE}. "
            "Build it first via: ./scripts/build-mac-app.sh --no-install --standalone"
        )
    if not hub_bin.is_file():
        if not require_standalone and legacy_dev_config.is_file():
            pytest.skip(
                "NoBorders.app is a dev-mode build (hub-config.json present, no bundled NoBordersHub); "
                "build the standalone app via ./scripts/build-mac-app.sh --no-install --standalone"
            )
        pytest.fail(
            f"NoBorders.app at {APP_BUNDLE} is missing bundled NoBordersHub: {hub_bin}. "
            "Build the standalone app via: ./scripts/build-mac-app.sh --no-install --standalone"
        )

    expected_version = _read_pyproject_version()
    expected_bundle_version = _resolve_bundle_version()

    info_plist = APP_BUNDLE / "Contents" / "Info.plist"
    assert info_plist.is_file(), f"Missing Info.plist: {info_plist}"
    with info_plist.open("rb") as fh:
        plist_data = plistlib.load(fh)
    assert plist_data.get("CFBundleShortVersionString") == expected_version
    assert str(plist_data.get("CFBundleVersion")) == str(expected_bundle_version)
    assert plist_data.get("CFBundleIdentifier") == "com.noborders.app"

    app_bin = APP_BUNDLE / "Contents" / "MacOS" / "NoBorders"
    assert app_bin.is_file(), f"Missing NoBorders executable: {app_bin}"
    lipo_res = subprocess.run(
        ["lipo", "-archs", str(app_bin)],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert lipo_res.returncode == 0, f"lipo failed: {lipo_res.stderr}"
    archs = set(lipo_res.stdout.strip().split())
    assert {"arm64", "x86_64"}.issubset(archs), f"Expected universal arm64+x86_64 binary, got: {archs}"

    cs_res = subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", str(app_bundle_path := APP_BUNDLE)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert cs_res.returncode == 0, (
        f"codesign verification failed for {app_bundle_path}:\n"
        f"STDOUT:\n{cs_res.stdout}\nSTDERR:\n{cs_res.stderr}"
    )

    hub_smoke_path = tmp_path / "hub_smoke.txt"
    hub_smoke = subprocess.run(
        [str(hub_bin), "--smoke-out", str(hub_smoke_path)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert hub_smoke.returncode == 0, (
        f"NoBordersHub --smoke-out failed:\nSTDOUT:\n{hub_smoke.stdout}\nSTDERR:\n{hub_smoke.stderr}"
    )
    hub_smoke_line = hub_smoke_path.read_text(encoding="utf-8").strip()
    assert hub_smoke_line.startswith("OK "), f"Unexpected NoBordersHub smoke output: {hub_smoke_line!r}"
    hub_smoke_json = json.loads(hub_smoke_line[3:])
    assert hub_smoke_json.get("ok") is True

    app_smoke_path = tmp_path / "app_smoke.txt"
    app_smoke = subprocess.run(
        [str(app_bin), "--smoke-out", str(app_smoke_path)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert app_smoke.returncode == 0, (
        f"NoBorders --smoke-out failed:\nSTDOUT:\n{app_smoke.stdout}\nSTDERR:\n{app_smoke.stderr}"
    )
    app_smoke_line = app_smoke_path.read_text(encoding="utf-8").strip()
    assert app_smoke_line.startswith("OK "), f"Unexpected NoBorders smoke output: {app_smoke_line!r}"
    app_smoke_json = json.loads(app_smoke_line[3:])
    assert app_smoke_json.get("ok") is True
    assert app_smoke_json.get("version") == expected_version
    assert app_smoke_json.get("settings_roundtrip") is True
    assert app_smoke_json.get("access_policy_default_readonly") is True
    assert app_smoke_json.get("update_url_guard") is True
    assert app_smoke_json.get("media_core_ok") is True
    assert "bundle_id" in app_smoke_json

    bundled_app_js = (
        APP_BUNDLE / "Contents" / "Resources" / "hub" / "_internal" / "noborders" / "web" / "app.js"
    )
    source_app_js = REPO_ROOT / "noborders" / "web" / "app.js"
    assert bundled_app_js.is_file(), f"Missing bundled web asset: {bundled_app_js}"
    assert bundled_app_js.read_bytes() == source_app_js.read_bytes(), (
        "Bundled web/app.js in NoBorders.app does not match noborders/web/app.js (stale bundle)"
    )


# ---------------------------------------------------------------------------
# 2. CLI Entrypoints & Live Hub / Relay Subprocesses
# ---------------------------------------------------------------------------


def test_cli_entrypoints_smoke_and_help(tmp_path: Path) -> None:
    """Verify console script entrypoints and macOS/relay shell launchers."""
    hub_cli = _cli_path("noborders-hub")
    assert hub_cli.is_file(), f"Missing CLI entrypoint: {hub_cli}"

    smoke_out = tmp_path / "cli_hub_smoke.txt"
    smoke_res = subprocess.run(
        [str(hub_cli), "--smoke-out", str(smoke_out)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert smoke_res.returncode == 0, (
        f"noborders-hub --smoke-out failed:\nSTDOUT:\n{smoke_res.stdout}\nSTDERR:\n{smoke_res.stderr}"
    )
    smoke_text = smoke_out.read_text(encoding="utf-8").strip()
    assert smoke_text.startswith("OK "), f"Unexpected smoke text: {smoke_text!r}"
    assert json.loads(smoke_text[3:]).get("ok") is True

    for name in ("noborders-mac", "noborders-relay", "noborders-phone"):
        exe = _cli_path(name)
        assert exe.is_file(), f"Missing CLI entrypoint: {exe}"
        res = subprocess.run([str(exe), "--help"], capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, f"{name} --help failed: {res.stderr}"
        assert "usage:" in res.stdout.lower()

    if sys.platform != "win32":
        for script_name in ("start-mac.sh", "start-relay.sh"):
            script_path = REPO_ROOT / "scripts" / script_name
            assert script_path.is_file(), f"Missing launcher script: {script_path}"
            res = subprocess.run(
                ["bash", str(script_path), "--help"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert res.returncode == 0, f"{script_name} --help failed: {res.stderr}"
            assert "usage:" in res.stdout.lower()


def test_live_noborders_hub_and_relay_subprocesses(tmp_path: Path) -> None:
    """Spawn live noborders-hub and noborders-relay subprocesses, verify health, and terminate cleanly."""
    env = os.environ.copy()
    env["NOBORDERS_STATE_DIR"] = str(tmp_path / "env_state")
    env["PYTHONUNBUFFERED"] = "1"

    # 1. Live noborders-hub subprocess
    hub_state = tmp_path / "live_hub_state"
    hub_proc = subprocess.Popen(
        [
            str(_cli_path("noborders-hub")),
            "--host", "127.0.0.1",
            "--port", "0",
            "--no-tls",
            "--no-webdav",
            "--no-bonjour",
            "--state-dir", str(hub_state),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    try:
        m, hub_out = _wait_proc_output_match(
            hub_proc,
            r"Local UI\s*:\s*(http://127\.0\.0\.1:\d+)",
            timeout=15.0,
        )
        assert m is not None, f"noborders-hub did not print Local UI URL:\n{hub_out}"
        hub_url = m.group(1)
        health = _poll_http_json(f"{hub_url}/api/health", hub_proc)
        assert health.get("ok") is True
    finally:
        rc = _terminate_proc(hub_proc)
        assert _is_clean_exit(rc), f"Unexpected noborders-hub exit code: {rc}"

    # 2. Live noborders-relay subprocess
    relay_proc = subprocess.Popen(
        [
            str(_cli_path("noborders-relay")),
            "--host", "127.0.0.1",
            "--port", "0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    try:
        m, relay_out = _wait_proc_output_match(
            relay_proc,
            r"NoBorders Relay listening on (http://127\.0\.0\.1:\d+)",
            timeout=15.0,
        )
        assert m is not None, f"noborders-relay did not print listening URL:\n{relay_out}"
        relay_url = m.group(1)
        r_health = _poll_http_json(f"{relay_url}/api/relay/health", relay_proc)
        assert r_health.get("ok") is True
        assert r_health.get("service") == "noborders-relay"
    finally:
        rc = _terminate_proc(relay_proc)
        assert _is_clean_exit(rc), f"Unexpected noborders-relay exit code: {rc}"


# ---------------------------------------------------------------------------
# 3. macOS-Native Hub Runtime Features (Bonjour, TLS/WebDAV, Clipboard)
# ---------------------------------------------------------------------------


def test_macos_bonjour_advertiser() -> None:
    """Verify BonjourAdvertiser starts and stops dns-sd cleanly on macOS."""
    _require_darwin()
    assert shutil.which("dns-sd") is not None, "Expected /usr/bin/dns-sd on macOS"

    adv = BonjourAdvertiser(
        service_name="NoBordersTestUnit",
        port=18765,
        txt_records={"id": "nbtest1", "v": "1"},
    )
    assert adv.start() is True
    try:
        assert adv._proc is not None
        time.sleep(0.15)
        assert adv._proc.poll() is None, "dns-sd exited unexpectedly"
    finally:
        adv.stop()
        assert adv._proc is None


@pytest.mark.asyncio
async def test_macos_hub_tls_webdav_and_mount_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify MacHubServer TLS + WebDAV listeners and mount-path normalization/parsing helpers."""
    real_drives = tmp_path / "real_drives"
    real_drives.mkdir()
    link_drives = tmp_path / "link_drives"
    link_drives.symlink_to(real_drives)

    unmounted_target = link_drives / "MyPhone"
    expected_key = os.path.normpath(str(real_drives.resolve() / "MyPhone"))
    assert MacHubServer._safe_mount_key(unmounted_target) == expected_key
    assert WebDAVMountManager.safe_mount_key(unmounted_target) == expected_key

    assert isinstance(MacHubServer._parse_webdav_mounts(), dict)
    assert isinstance(WebDAVMountManager.parse_webdav_mounts(), dict)

    if sys.platform == "darwin":
        sample_mount = (
            "devfs on /dev (devfs, local, nobrowse)\n"
            "http://127.0.0.1:8769/webdav/peer_1/ on /Users/test/NoBorders Drives/Pixel 9 "
            "(webdav, nodev, nosuid, mounted by test)\n"
        )
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout=sample_mount, stderr=""),
        )
        parsed = WebDAVMountManager.parse_webdav_mounts()
        assert parsed == {
            "/Users/test/NoBorders Drives/Pixel 9": "http://127.0.0.1:8769/webdav/peer_1/"
        }
        assert MacHubServer._parse_webdav_mounts() == parsed

    share_dir = tmp_path / "share"
    share_dir.mkdir()
    (share_dir / "hello.txt").write_text("webdav ok", encoding="utf-8")

    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=0,
            enable_tls=True,
            discovery_port=0,
            webdav_port=0,
            enable_webdav=True,
            auto_mount_finder=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="MacNativeTestHub",
            state_dir=tmp_path / "hub_state",
            roots=[RootSpec(id="home", name="Home", path=share_dir)],
        )
    )
    await hub.start()
    try:
        assert hub.bound_tls_port and hub.bound_tls_port > 0
        assert hub.bound_webdav_port and hub.bound_webdav_port > 0

        async with aiohttp.ClientSession() as session:
            async with session.get(f"https://127.0.0.1:{hub.bound_tls_port}/api/health", ssl=False) as r:
                assert r.status == 200
                health = await r.json()
                assert health["ok"] is True

            async with session.request(
                "PROPFIND",
                f"http://127.0.0.1:{hub.bound_webdav_port}/webdav/",
                headers={"Depth": "1"},
            ) as r:
                assert r.status == 207
                xml_body = await r.text()
                assert "/webdav/" in xml_body
    finally:
        await hub.stop()


@pytest.mark.asyncio
async def test_macos_clipboard_pbcopy_pbpaste_and_change_count() -> None:
    """Verify ClipboardManager pbcopy/pbpaste and NSPasteboard.changeCount while preserving prior pasteboard."""
    _require_darwin()

    snapshot = _MacPasteboardSnapshot()
    snapshot.save()
    try:
        cc0 = _read_macos_pasteboard_change_count()
        assert isinstance(cc0, int)

        cm = ClipboardManager(
            local_device_id="mac_native_test",
            local_device_name="MacNativeTest",
            sync_system=True,
        )
        assert cm.sync_system is True

        marker_1 = f"NoBorders-Clip-Test-1-{time.time_ns()}"
        await asyncio.to_thread(cm._write_system_clipboard, marker_1)
        cc1 = _read_macos_pasteboard_change_count()
        assert isinstance(cc1, int) and cc1 > cc0

        read_back = await asyncio.to_thread(cm._read_system_clipboard)
        assert read_back == marker_1
        pb_res = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=3)
        assert pb_res.returncode == 0 and pb_res.stdout == marker_1

        marker_2 = f"NoBorders-Clip-Test-2-{time.time_ns()}"
        entry = await cm.set_clipboard(marker_2, update_system=True, broadcast=False)
        assert entry.text == marker_2
        assert cm._last_change_count is not None and cm._last_change_count >= cc1 + 1
        pb_res_2 = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=3)
        assert pb_res_2.returncode == 0 and pb_res_2.stdout == marker_2
    finally:
        snapshot.restore()

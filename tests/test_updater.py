"""Comprehensive unit and integration tests for NoBorders self-updater & Windows Hub update flow."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from noborders import __version__
from noborders.core.config import MacConfig, RootSpec
from noborders.core.crypto import generate_ecdh_keypair
from noborders.core.updater import (
    ANDROID_ABI_ASSET_FILENAMES,
    PLATFORM_ASSET_FILENAMES,
    android_version_code_for_version,
    build_release_manifests,
    check_for_updates,
    download_verified_asset,
    find_windows_update_root,
    is_newer_version,
    parse_version_tuple,
    safe_extract_zip,
    should_notify_update,
    should_prompt_update,
    stage_windows_update,
    validate_update_url,
)
from noborders.mac.server import MacHubServer
from noborders.windows.app import DesktopSettings, HubController


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


async def _start_ephemeral_server(routes: dict[str, tuple[int, Any, str]]) -> tuple[web.AppRunner, str]:
    """Start a localhost-only aiohttp server serving static payloads for each path."""
    app = web.Application()

    async def handler(request: web.Request) -> web.Response:
        entry = routes.get(request.path)
        if entry is None:
            return web.json_response({"error": "not_found"}, status=404)
        status, body, content_type = entry
        if isinstance(body, (bytes, bytearray)):
            return web.Response(status=status, body=bytes(body), content_type=content_type)
        return web.json_response(body, status=status)

    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}"


def test_version_parsing_comparison_and_android_code():
    assert parse_version_tuple("v1.0.0") == ((1, 0, 0), "")
    assert parse_version_tuple("V1.2.3-beta.1") == ((1, 2, 3), "beta.1")
    assert parse_version_tuple("0.10") == ((0, 10, 0), "")
    assert parse_version_tuple("") == ((0,), "")

    # Multi-digit minor/patch comparison
    assert is_newer_version("1.0.9", "1.10.0") is True
    assert is_newer_version("1.10.0", "1.0.9") is False
    assert is_newer_version("1.0.0", "v1.0.1") is True
    assert is_newer_version("1.0.0", "1.0.0") is False
    assert is_newer_version("1.1.0", "1.0.9") is False

    # Prerelease vs stable ordering
    assert is_newer_version("1.1.0-rc1", "1.1.0") is True
    assert is_newer_version("1.1.0", "1.1.0-rc1") is False
    assert is_newer_version("1.1.0-alpha", "1.1.0-beta") is True
    assert is_newer_version("1.0.9", "1.1.0-rc1") is True

    # Android versionCode calculation
    assert android_version_code_for_version("1.0.0") == 10000
    assert android_version_code_for_version("0.10.2") == 1002
    assert android_version_code_for_version("1.2.3") == 10203
    assert android_version_code_for_version("v2.0.0-rc1") == 20000
    assert android_version_code_for_version("0.0.1") == 4  # clamped to minimum 4


def test_validate_update_url_accepts_https_and_loopback_rejects_insecure():
    assert validate_update_url("https://github.com/devshub37/NoBorders/releases/latest")
    assert validate_update_url("http://127.0.0.1:8080/manifest.json")
    assert validate_update_url("http://localhost:9000/asset.zip")
    assert validate_update_url("http://[::1]:9000/asset.zip")

    for bad_url in (
        "http://example.com/noborders-release.json",
        "http://192.168.1.50:8765/NoBorders-Windows.zip",
        "ftp://github.com/NoBorders-Windows.zip",
        "file:///tmp/noborders-release.json",
        "",
    ):
        with pytest.raises(ValueError):
            validate_update_url(bad_url)


async def test_check_for_updates_manifest_fallback_and_url_security():
    win_zip = _make_zip_bytes({"NoBorders/NoBorders.exe": b"exe-bytes"})
    win_sha = hashlib.sha256(win_zip).hexdigest()

    manifest_payload = {
        "schema": 1,
        "version": "0.10.0",
        "tag": "v0.10.0",
        "published_at": "2026-12-01T12:00:00Z",
        "release_notes_url": "https://github.com/devshub37/NoBorders/releases/tag/v0.10.0",
        "assets": {},
    }
    github_api_payload = {
        "tag_name": "v0.11.0",
        "html_url": "https://github.com/devshub37/NoBorders/releases/tag/v0.11.0",
        "published_at": "2026-12-10T12:00:00Z",
        "assets": [
            {
                "name": "NoBorders-Windows.zip",
                "browser_download_url": "https://github.com/devshub37/NoBorders/releases/download/v0.11.0/NoBorders-Windows.zip",
                "digest": f"sha256:{win_sha}",
                "size": len(win_zip),
            },
            {
                "name": "NoBorders.apk",
                "browser_download_url": "https://github.com/devshub37/NoBorders/releases/download/v0.11.0/NoBorders.apk",
                "digest": "sha256:" + ("a" * 64),
                "size": 12345,
            },
            {
                "name": "NoBorders-arm64-v8a.apk",
                "browser_download_url": "https://github.com/devshub37/NoBorders/releases/download/v0.11.0/NoBorders-arm64-v8a.apk",
                "digest": "sha256:" + ("b" * 64),
                "size": 6789,
            },
            {
                "name": "NoBorders-armeabi-v7a.apk",
                "browser_download_url": "https://github.com/devshub37/NoBorders/releases/download/v0.11.0/NoBorders-armeabi-v7a.apk",
                "digest": "sha256:" + ("c" * 64),
                "size": 5678,
            },
        ],
    }

    runner, base = await _start_ephemeral_server(
        {
            "/noborders-release.json": (200, manifest_payload, "application/json"),
            "/api/latest": (200, github_api_payload, "application/json"),
            "/bad-api": (
                200,
                {
                    "tag_name": "v0.12.0",
                    "html_url": "https://github.com/devshub37/NoBorders/releases/tag/v0.12.0",
                    "assets": [
                        {
                            "name": "NoBorders-Windows.zip",
                            "browser_download_url": "http://insecure.example.com/NoBorders-Windows.zip",
                            "size": 100,
                        }
                    ],
                },
                "application/json",
            ),
        }
    )
    try:
        manifest_payload["assets"]["windows"] = {
            "filename": "NoBorders-Windows.zip",
            "url": f"{base}/NoBorders-Windows.zip",
            "sha256": win_sha,
            "size": len(win_zip),
        }
        manifest_payload["assets"]["android"] = {
            "filename": "NoBorders.apk",
            "url": f"{base}/NoBorders.apk",
            "sha256": "a" * 64,
            "size": 1000,
            "version_code": 1000,
            "abis": {
                "arm64-v8a": {
                    "filename": "NoBorders-arm64-v8a.apk",
                    "url": f"{base}/NoBorders-arm64-v8a.apk",
                    "sha256": "b" * 64,
                    "size": 500,
                }
            },
        }

        # 1) Primary noborders-release.json manifest check
        res_manifest = await check_for_updates(
            current_version="0.3.9",
            platform_key="windows",
            manifest_url=f"{base}/noborders-release.json",
            api_url=f"{base}/api/latest",
        )
        assert res_manifest["update_available"] is True
        assert res_manifest["latest_version"] == "0.10.0"
        assert res_manifest["tag"] == "v0.10.0"
        assert res_manifest["asset"]["sha256"] == win_sha
        assert res_manifest["asset"]["url"] == f"{base}/NoBorders-Windows.zip"
        assert res_manifest["assets"]["android"]["abis"]["arm64-v8a"]["filename"] == "NoBorders-arm64-v8a.apk"
        assert res_manifest["assets"]["android"]["abis"]["arm64-v8a"]["sha256"] == "b" * 64
        assert res_manifest["assets"]["android"]["abis"]["arm64-v8a"]["version_code"] == 1000

        # 2) Fallback to GitHub Releases API JSON when manifest returns 404
        res_fallback = await check_for_updates(
            current_version="0.10.0",
            platform_key="windows",
            manifest_url=f"{base}/missing-manifest.json",
            api_url=f"{base}/api/latest",
        )
        assert res_fallback["update_available"] is True
        assert res_fallback["latest_version"] == "0.11.0"
        assert res_fallback["tag"] == "v0.11.0"
        assert res_fallback["asset"]["sha256"] == win_sha
        assert res_fallback["assets"]["android"]["version_code"] == 1100
        assert res_fallback["assets"]["android"]["abis"]["arm64-v8a"]["filename"] == "NoBorders-arm64-v8a.apk"
        assert res_fallback["assets"]["android"]["abis"]["arm64-v8a"]["sha256"] == "b" * 64
        assert res_fallback["assets"]["android"]["abis"]["arm64-v8a"]["version_code"] == 1100
        assert res_fallback["assets"]["android"]["abis"]["armeabi-v7a"]["filename"] == "NoBorders-armeabi-v7a.apk"
        assert res_fallback["assets"]["android"]["abis"]["armeabi-v7a"]["size"] == 5678

        # 3) Reject insecure non-loopback http:// manifest/API URLs and asset URLs
        with pytest.raises(ValueError, match="insecure"):
            await check_for_updates(
                current_version="1.0.0",
                platform_key="windows",
                manifest_url="http://evil.example.com/noborders-release.json",
                api_url=f"{base}/api/latest",
            )
        with pytest.raises(ValueError, match="insecure"):
            await check_for_updates(
                current_version="1.0.0",
                platform_key="windows",
                manifest_url=f"{base}/missing-manifest.json",
                api_url="http://evil.example.com/releases/latest",
            )
        with pytest.raises(ValueError, match="insecure"):
            await check_for_updates(
                current_version="1.0.0",
                platform_key="windows",
                manifest_url=f"{base}/missing-manifest.json",
                api_url=f"{base}/bad-api",
            )
    finally:
        await runner.cleanup()


async def test_download_verified_asset_pass_and_corrupted_cleanup(tmp_path: Path):
    payload = b"NoBorders-Windows-Archive-Payload-" * 4096
    good_sha = hashlib.sha256(payload).hexdigest()
    bad_sha = ("0" if good_sha[0] != "0" else "1") + good_sha[1:]

    runner, base = await _start_ephemeral_server(
        {
            "/NoBorders-Windows.zip": (200, payload, "application/zip"),
        }
    )
    try:
        dest_ok = tmp_path / "dl" / "NoBorders-Windows.zip"
        progress_events: list[tuple[int, int]] = []
        meta = await download_verified_asset(
            f"{base}/NoBorders-Windows.zip",
            dest_ok,
            expected_sha256=good_sha,
            progress_cb=lambda w, t: progress_events.append((w, t)),
        )
        assert dest_ok.exists()
        assert dest_ok.read_bytes() == payload
        assert not dest_ok.with_name(dest_ok.name + ".part").exists()
        assert meta["sha256"] == good_sha
        assert meta["size"] == len(payload)
        assert progress_events and progress_events[-1][0] == len(payload)

        # Corrupted SHA-256 raises ValueError and cleans up .part file
        dest_bad = tmp_path / "dl" / "corrupted.zip"
        with pytest.raises(ValueError, match="SHA-256 verification failed"):
            await download_verified_asset(
                f"{base}/NoBorders-Windows.zip",
                dest_bad,
                expected_sha256=bad_sha,
            )
        assert not dest_bad.exists()
        assert not dest_bad.with_name(dest_bad.name + ".part").exists()

        # Insecure non-loopback http:// download URL rejected
        with pytest.raises(ValueError, match="insecure"):
            await download_verified_asset(
                "http://example.com/NoBorders-Windows.zip",
                tmp_path / "dl" / "blocked.zip",
            )
    finally:
        await runner.cleanup()


def test_safe_extract_zip_find_root_and_stage_windows_update(tmp_path: Path):
    # 1) Valid nested archive extraction + find_windows_update_root
    valid_zip = tmp_path / "valid.zip"
    valid_zip.write_bytes(
        _make_zip_bytes(
            {
                "NoBorders/NoBorders.exe": b"MZ-new-exe",
                "NoBorders/_internal/core.pyd": b"pyd-bytes",
            }
        )
    )
    stage_dir = tmp_path / "staged"
    (stage_dir / "stale.txt").parent.mkdir(parents=True, exist_ok=True)
    (stage_dir / "stale.txt").write_text("old", encoding="utf-8")

    extracted = safe_extract_zip(valid_zip, stage_dir)
    assert not (extracted / "stale.txt").exists()
    root_dir = find_windows_update_root(extracted)
    assert root_dir == (extracted / "NoBorders").resolve()
    assert (root_dir / "NoBorders.exe").read_bytes() == b"MZ-new-exe"

    # Also test root-level NoBorders.exe and missing executable error
    flat_dir = tmp_path / "flat"
    flat_dir.mkdir()
    (flat_dir / "NoBorders.exe").write_bytes(b"exe")
    assert find_windows_update_root(flat_dir) == flat_dir.resolve()
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(FileNotFoundError):
        find_windows_update_root(empty_dir)

    # 2) Path traversal ../escape rejected
    traversal_zip = tmp_path / "traversal.zip"
    traversal_zip.write_bytes(_make_zip_bytes({"../escape.txt": b"evil"}))
    with pytest.raises(ValueError, match="traversal"):
        safe_extract_zip(traversal_zip, tmp_path / "out_traversal")
    assert not (tmp_path / "escape.txt").exists()

    # 3) Symlink entry inside zip rejected
    symlink_zip = tmp_path / "symlink.zip"
    with zipfile.ZipFile(symlink_zip, "w") as zf:
        zi = zipfile.ZipInfo("NoBorders/link_to_etc")
        zi.create_system = 3
        zi.external_attr = 0o120777 << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(ValueError, match="Symlink"):
        safe_extract_zip(symlink_zip, tmp_path / "out_symlink")

    # 4) stage_windows_update generates valid PowerShell swap script with quoted paths & PID
    app_dir = tmp_path / "App Dir's" / "NoBorders"
    app_dir.mkdir(parents=True)
    target_exe = app_dir / "NoBorders.exe"
    target_exe.write_bytes(b"MZ-old-exe")
    state_dir = tmp_path / "state"

    ps_script = stage_windows_update(valid_zip, app_dir, target_exe, 42424, state_dir)
    assert ps_script.exists()
    script_txt = ps_script.read_text(encoding="utf-8")
    assert "$ParentPid = 42424" in script_txt
    assert f"$AppDir = '{str(app_dir.resolve()).replace(chr(39), chr(39) * 2)}'" in script_txt
    assert f"$TargetExe = '{str(target_exe.resolve()).replace(chr(39), chr(39) * 2)}'" in script_txt
    assert f"$ZipFile = '{str(valid_zip.resolve()).replace(chr(39), chr(39) * 2)}'" in script_txt
    assert "Get-Process -Id $ParentPid" in script_txt
    assert "Copy-Item" in script_txt
    assert "Start-Process -FilePath $TargetExe -WorkingDirectory $AppDir" in script_txt
    assert (state_dir / "updates" / "staged" / "NoBorders" / "NoBorders.exe").is_file()


def test_build_release_manifests_produces_valid_release_and_altstore(tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    payloads = {
        "macos": b"macos-zip-data",
        "windows": b"windows-zip-data",
        "android": b"android-apk-data",
        "ios": b"ios-ipa-data",
    }
    for plat, fname in PLATFORM_ASSET_FILENAMES.items():
        sub = artifacts / plat
        sub.mkdir(parents=True)
        (sub / fname).write_bytes(payloads[plat])
    abi_payloads = {
        "arm64-v8a": b"android-arm64-apk-data",
        "armeabi-v7a": b"android-armv7-apk-data",
    }
    for abi_key, abi_fname in ANDROID_ABI_ASSET_FILENAMES.items():
        (artifacts / "android" / abi_fname).write_bytes(abi_payloads[abi_key])

    release_manifest, altstore = build_release_manifests(
        version="1.2.3",
        tag="v1.2.3",
        artifacts_dir=artifacts,
        published_at="2026-12-16T00:00:00Z",
    )

    assert release_manifest["schema"] == 1
    assert release_manifest["version"] == "1.2.3"
    assert release_manifest["tag"] == "v1.2.3"
    assert release_manifest["release_notes_url"] == "https://github.com/devshub37/NoBorders/releases/tag/v1.2.3"
    for plat, fname in PLATFORM_ASSET_FILENAMES.items():
        asset = release_manifest["assets"][plat]
        assert asset["filename"] == fname
        assert asset["sha256"] == hashlib.sha256(payloads[plat]).hexdigest()
        assert asset["size"] == len(payloads[plat])
        assert asset["url"].endswith(f"/releases/download/v1.2.3/{fname}")
    assert release_manifest["assets"]["android"]["version_code"] == android_version_code_for_version("1.2.3") == 10203
    for abi_key, abi_fname in ANDROID_ABI_ASSET_FILENAMES.items():
        abi_asset = release_manifest["assets"]["android"]["abis"][abi_key]
        assert abi_asset["filename"] == abi_fname
        assert abi_asset["sha256"] == hashlib.sha256(abi_payloads[abi_key]).hexdigest()
        assert abi_asset["size"] == len(abi_payloads[abi_key])
        assert abi_asset["url"].endswith(f"/releases/download/v1.2.3/{abi_fname}")
        assert abi_asset["version_code"] == 10203

    assert altstore["name"] == "NoBorders"
    assert altstore["identifier"] == "com.noborders.source"
    ios_app = altstore["apps"][0]
    assert ios_app["bundleIdentifier"] == "com.noborders.ios"
    ver_entry = ios_app["versions"][0]
    assert ver_entry["version"] == "1.2.3"
    assert ver_entry["downloadURL"] == release_manifest["assets"]["ios"]["url"]
    assert ver_entry["size"] == len(payloads["ios"])


async def test_mac_hub_server_update_endpoints_integration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    apk_bytes = b"PK-mock-apk-content"
    apk_sha = hashlib.sha256(apk_bytes).hexdigest()
    win_zip_bytes = _make_zip_bytes({"NoBorders/NoBorders.exe": b"MZ-v040"})
    win_sha = hashlib.sha256(win_zip_bytes).hexdigest()

    mock_routes: dict[str, tuple[int, Any, str]] = {
        "/NoBorders.apk": (200, apk_bytes, "application/vnd.android.package-archive"),
        "/NoBorders-Windows.zip": (200, win_zip_bytes, "application/zip"),
    }
    runner, mock_base = await _start_ephemeral_server(mock_routes)
    manifest = {
        "schema": 1,
        "version": "0.4.0",
        "tag": "v0.4.0",
        "published_at": "2026-12-16T10:00:00Z",
        "release_notes_url": "https://github.com/devshub37/NoBorders/releases/tag/v0.4.0",
        "assets": {
            "android": {
                "filename": "NoBorders.apk",
                "url": f"{mock_base}/NoBorders.apk",
                "sha256": apk_sha,
                "size": len(apk_bytes),
                "version_code": android_version_code_for_version("0.4.0"),
            },
            "windows": {
                "filename": "NoBorders-Windows.zip",
                "url": f"{mock_base}/NoBorders-Windows.zip",
                "sha256": win_sha,
                "size": len(win_zip_bytes),
            },
        },
    }
    mock_routes["/noborders-release.json"] = (200, manifest, "application/json")
    monkeypatch.setenv("NOBORDERS_UPDATE_MANIFEST_URL", f"{mock_base}/noborders-release.json")
    monkeypatch.setenv("NOBORDERS_RELEASES_API_URL", f"{mock_base}/missing-api")

    shared = tmp_path / "shared"
    shared.mkdir()
    state_dir = tmp_path / "hub_state"
    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=-1,
            enable_tls=False,
            discovery_port=0,
            webdav_port=-1,
            enable_webdav=False,
            auto_mount_finder=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="UpdateTestHub",
            state_dir=state_dir,
            roots=[RootSpec(id="home", name="Home", path=shared)],
        )
    )
    await hub.start()
    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            # 1) /api/health exposes current version publicly
            async with session.get(f"{base}/api/health") as r:
                assert r.status == 200
                health = await r.json()
                assert health["version"] == __version__

            # 2) /api/app/version requires auth and returns version/platform/frozen
            async with session.get(f"{base}/api/app/version") as r:
                assert r.status == 401

            async with session.get(f"{base}/api/local/bootstrap") as r:
                assert r.status == 200
                admin_token = (await r.json())["token"]
            admin_hdrs = {"Authorization": f"Bearer {admin_token}"}

            async with session.get(f"{base}/api/app/version", headers=admin_hdrs) as r:
                assert r.status == 200
                ver_info = await r.json()
                assert ver_info["version"] == __version__
                assert ver_info["platform"] == hub.identity.platform
                assert isinstance(ver_info["frozen"], bool)

            # 3) GET /api/app/update/check?platform=android&current_version=0.2.0
            async with session.get(
                f"{base}/api/app/update/check?platform=android&current_version=0.2.0",
                headers=admin_hdrs,
            ) as r:
                assert r.status == 200
                chk = await r.json()
                assert chk["current_version"] == "0.2.0"
                assert chk["latest_version"] == "0.4.0"
                assert chk["update_available"] is True
                assert chk["platform"] == "android"
                assert chk["asset"]["filename"] == "NoBorders.apk"
                assert chk["asset"]["version_code"] == 400
                assert chk["asset"]["sha256"] == apk_sha

            # 4) Pair a peer and confirm POST /api/app/update/download rejects peer role with 403
            _priv, pub_b64 = generate_ecdh_keypair()
            pin = hub.get_pairing_payload()["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={
                    "pin": pin,
                    "device_id": "peer_upd_1",
                    "device_name": "AndroidPhone",
                    "platform": "android",
                    "ecdh_public_b64": pub_b64,
                },
            ) as r:
                assert r.status == 200
                peer_token = (await r.json())["auth_token"]
            peer_hdrs = {"Authorization": f"Bearer {peer_token}"}

            async with session.post(
                f"{base}/api/app/update/download",
                headers=peer_hdrs,
                json={
                    "url": f"{mock_base}/NoBorders-Windows.zip",
                    "filename": "NoBorders-Windows.zip",
                    "sha256": win_sha,
                },
            ) as r:
                assert r.status == 403
                assert (await r.json())["error"] == "forbidden"

            # Relay-forwarded mac_admin header is also rejected (not direct loopback)
            async with session.post(
                f"{base}/api/app/update/download",
                headers={**admin_hdrs, "X-NoBorders-Via-Relay": "relay-node"},
                json={
                    "url": f"{mock_base}/NoBorders-Windows.zip",
                    "filename": "NoBorders-Windows.zip",
                    "sha256": win_sha,
                },
            ) as r:
                assert r.status == 403

            # 5) Corrupted SHA-256 fails cleanly with 400
            async with session.post(
                f"{base}/api/app/update/download",
                headers=admin_hdrs,
                json={
                    "url": f"{mock_base}/NoBorders-Windows.zip",
                    "filename": "bad.zip",
                    "sha256": "0" * 64,
                },
            ) as r:
                assert r.status == 400
                assert (await r.json())["error"] == "update_download_failed"
            assert not (state_dir / "updates" / "bad.zip.part").exists()

            # 6) Direct loopback mac_admin download & SHA-256 verification succeeds
            async with session.post(
                f"{base}/api/app/update/download",
                headers=admin_hdrs,
                json={
                    "url": f"{mock_base}/NoBorders-Windows.zip",
                    "filename": "NoBorders-Windows.zip",
                    "sha256": win_sha,
                },
            ) as r:
                assert r.status == 200
                dl = await r.json()
                assert dl["sha256"] == win_sha
                assert dl["size"] == len(win_zip_bytes)
                saved = Path(dl["path"])
                assert saved.is_file()
                assert saved.read_bytes() == win_zip_bytes
    finally:
        await hub.stop()
        await runner.cleanup()


async def test_hub_controller_update_check_throttle_and_stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    win_zip = _make_zip_bytes({"NoBorders/NoBorders.exe": b"MZ-99"})
    win_sha = hashlib.sha256(win_zip).hexdigest()
    manifest = {
        "schema": 1,
        "version": "9.9.9",
        "tag": "v9.9.9",
        "release_notes_url": "https://github.com/devshub37/NoBorders/releases/tag/v9.9.9",
        "assets": {},
    }
    runner, base = await _start_ephemeral_server(
        {
            "/noborders-release.json": (200, manifest, "application/json"),
            "/NoBorders-Windows.zip": (200, win_zip, "application/zip"),
        }
    )
    manifest["assets"]["windows"] = {
        "filename": "NoBorders-Windows.zip",
        "url": f"{base}/NoBorders-Windows.zip",
        "sha256": win_sha,
        "size": len(win_zip),
    }

    launched: list[Path] = []
    monkeypatch.setattr("noborders.windows.app.launch_windows_updater", lambda p: launched.append(p))

    ctrl = HubController(
        state_dir=tmp_path / "win_state",
        port=0,
        tls_port=-1,
        webdav_port=-1,
        enable_bonjour=False,
    )
    await asyncio.to_thread(ctrl.start)
    try:
        # Throttled async startup check runs once per launch unless force=True
        loop = asyncio.get_running_loop()
        done_ev = asyncio.Event()
        started_first = ctrl.check_updates_async(
            force=False,
            on_done=lambda _info, _err: loop.call_soon_threadsafe(done_ev.set),
            manifest_url=f"{base}/noborders-release.json",
            api_url=f"{base}/missing-api",
        )
        assert started_first is True
        await asyncio.wait_for(done_ev.wait(), timeout=5.0)
        assert ctrl.check_updates_async(
            force=False,
            manifest_url=f"{base}/noborders-release.json",
            api_url=f"{base}/missing-api",
        ) is False

        # Forced manual refresh still works after startup throttle
        done_force = asyncio.Event()
        assert ctrl.check_updates_async(
            force=True,
            on_done=lambda _info, _err: loop.call_soon_threadsafe(done_force.set),
            manifest_url=f"{base}/noborders-release.json",
            api_url=f"{base}/missing-api",
        ) is True
        await asyncio.wait_for(done_force.wait(), timeout=5.0)

        snap = await asyncio.to_thread(ctrl.snapshot)
        assert snap["version"] == __version__
        assert snap["update"]["update_available"] is True
        assert snap["update"]["latest_version"] == "9.9.9"

        # Download & stage in-place PowerShell swap without touching state_dir data
        (ctrl.state_dir / "desktop_settings.json").write_text('{"keep": true}', encoding="utf-8")
        app_dir = tmp_path / "installed_app"
        app_dir.mkdir()
        target_exe = app_dir / "NoBorders.exe"
        target_exe.write_bytes(b"MZ-old")

        dl_meta = await asyncio.to_thread(ctrl.download_update_asset, snap["update"]["asset"])
        assert dl_meta["sha256"] == win_sha
        ps_script = ctrl.stage_and_launch_windows_update(
            Path(dl_meta["path"]),
            app_dir=app_dir,
            target_exe=target_exe,
            pid=os.getpid(),
            launch=True,
        )
        assert ps_script.is_file()
        assert launched == [ps_script]
        assert (ctrl.state_dir / "desktop_settings.json").read_text(encoding="utf-8") == '{"keep": true}'
    finally:
        await asyncio.to_thread(ctrl.stop)
        await runner.cleanup()


def test_update_notification_and_user_choice_persistence(tmp_path: Path):
    assert should_notify_update("0.3.3", "", "") is True
    assert should_notify_update("0.3.3", "", "v0.3.3") is False
    assert should_notify_update("0.3.3", "0.3.3", "") is False
    assert should_notify_update("0.3.4", "0.3.3", "0.3.3") is True

    assert should_prompt_update("0.3.3", force=False, skipped_version="", dismissed_version="") is True
    assert should_prompt_update("0.3.3", force=False, skipped_version="", dismissed_version="0.3.3") is False
    assert should_prompt_update("0.3.3", force=False, skipped_version="0.3.3", dismissed_version="") is False
    assert should_prompt_update("0.3.3", force=True, skipped_version="0.3.3", dismissed_version="0.3.3") is True
    assert should_prompt_update("0.3.4", force=False, skipped_version="0.3.3", dismissed_version="0.3.3") is True

    state_dir = tmp_path / "prefs"
    ctrl = HubController(
        state_dir=state_dir,
        port=0,
        tls_port=-1,
        webdav_port=-1,
        enable_bonjour=False,
    )
    ctrl.mark_update_notified("v0.3.3")
    ctrl.dismiss_update_prompt("0.3.3", skip=False)
    reloaded = DesktopSettings.load(state_dir)
    assert reloaded.last_notified_update_version == "0.3.3"
    assert reloaded.dismissed_update_prompt_version == "0.3.3"
    assert reloaded.skipped_update_version == ""

    ctrl.dismiss_update_prompt("0.3.3", skip=True)
    reloaded2 = DesktopSettings.load(state_dir)
    assert reloaded2.skipped_update_version == "0.3.3"

    ctrl.clear_update_suppression("0.3.3")
    reloaded3 = DesktopSettings.load(state_dir)
    assert reloaded3.skipped_update_version == ""
    assert reloaded3.dismissed_update_prompt_version == ""


async def test_hub_controller_periodic_stale_update_check(tmp_path: Path):
    runner, base = await _start_ephemeral_server(
        {
            "/noborders-release.json": (
                200,
                {
                    "schema": 1,
                    "version": "9.9.9",
                    "tag": "v9.9.9",
                    "release_notes_url": "https://github.com/devshub37/NoBorders/releases/tag/v9.9.9",
                    "assets": {},
                },
                "application/json",
            ),
        }
    )
    ctrl = HubController(
        state_dir=tmp_path / "win_stale",
        port=0,
        tls_port=-1,
        webdav_port=-1,
        enable_bonjour=False,
    )
    await asyncio.to_thread(ctrl.start)
    try:
        # Recent check within interval does not re-check automatically
        ctrl.update_last_checked_at = 10_000_000_000.0
        assert ctrl.check_updates_if_stale(min_interval_sec=900.0) is False

        # Manual check resets timestamp and succeeds, then aged timestamp allows stale re-check
        info = await asyncio.to_thread(
            ctrl.check_updates,
            force=True,
            manifest_url=f"{base}/noborders-release.json",
            api_url=f"{base}/missing-api",
        )
        assert info["update_available"] is True
        assert ctrl.update_last_checked_at > 0.0
    finally:
        await asyncio.to_thread(ctrl.stop)
        await runner.cleanup()


def _load_script_module(name: str, rel_path: str):
    repo_root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location(name, repo_root / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_resolve_version_script_tag_branch_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    rv = _load_script_module("resolve_version", "scripts/resolve_version.py")

    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "noborders"\nversion = "2.3.4"\n', encoding="utf-8")
    env_file = tmp_path / "github.env"

    # 1) Branch ref reads pyproject.toml and writes GITHUB_ENV
    rc = rv.main([
        "--ref", "refs/heads/main",
        "--ref-name", "main",
        "--pyproject", str(pyproject),
        "--github-env", str(env_file),
        "--format", "json",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "NOBORDERS_VERSION_NAME": "2.3.4",
        "NOBORDERS_VERSION_CODE": 20304,
        "NOBORDERS_BUNDLE_VERSION": 20304,
    }
    env_lines = env_file.read_text(encoding="utf-8").splitlines()
    assert env_lines == [
        "NOBORDERS_VERSION_NAME=2.3.4",
        "NOBORDERS_VERSION_CODE=20304",
        "NOBORDERS_BUNDLE_VERSION=20304",
    ]

    # 2) Tag ref overrides pyproject.toml and strips leading v/V
    rc_tag = rv.main([
        "--ref", "refs/tags/v0.5.0",
        "--ref-name", "v0.5.0",
        "--pyproject", str(pyproject),
        "--github-env", "",
        "--format", "env",
    ])
    assert rc_tag == 0
    out_lines = capsys.readouterr().out.splitlines()
    assert out_lines == [
        "NOBORDERS_VERSION_NAME=0.5.0",
        "NOBORDERS_VERSION_CODE=500",
        "NOBORDERS_BUNDLE_VERSION=500",
    ]

    # 2b) Uppercase tag ref resolves cleanly both with explicit --ref-name and empty --ref-name
    for tag_ref_name in ("V1.2.3-beta.1", ""):
        rc_upper = rv.main([
            "--ref", "refs/tags/V1.2.3-beta.1",
            "--ref-name", tag_ref_name,
            "--pyproject", str(pyproject),
            "--github-env", "",
            "--format", "json",
        ])
        assert rc_upper == 0
        upper_payload = json.loads(capsys.readouterr().out)
        assert upper_payload == {
            "NOBORDERS_VERSION_NAME": "1.2.3-beta.1",
            "NOBORDERS_VERSION_CODE": 10203,
            "NOBORDERS_BUNDLE_VERSION": 10203,
        }

    # 3) Missing or invalid semver fails loudly with SystemExit
    with pytest.raises(SystemExit):
        rv.main(["--ref", "refs/tags/vbad", "--ref-name", "vbad", "--github-env", ""])

    bad_pyproject = tmp_path / "bad_pyproject.toml"
    bad_pyproject.write_text('[project]\nname = "noborders"\n', encoding="utf-8")
    with pytest.raises(SystemExit):
        rv.main(["--ref", "refs/heads/main", "--pyproject", str(bad_pyproject), "--github-env", ""])


def test_bump_version_script_wave2_layout(tmp_path: Path):
    bv = _load_script_module("bump_version", "scripts/bump_version.py")

    files = {
        "pyproject.toml": '[project]\nname = "noborders"\nversion = "1.2.3"\n',
        "noborders/__init__.py": '"""NoBorders."""\n\n__version__ = "1.2.3"\n',
        "mobile/android/app/build.gradle.kts": (
            'android {\n    defaultConfig {\n'
            '        versionCode = System.getenv("NOBORDERS_VERSION_CODE")?.toIntOrNull()\n'
            '            ?: System.getenv("ANDROID_VERSION_CODE")?.toIntOrNull()\n'
            '            ?: 10203\n'
            '        versionName = System.getenv("NOBORDERS_VERSION_NAME")?.takeIf { it.isNotBlank() }\n'
            '            ?: System.getenv("ANDROID_VERSION_NAME")?.takeIf { it.isNotBlank() }\n'
            '            ?: "1.2.3"\n    }\n}\n'
        ),
        "mobile/android/app/src/main/java/com/noborders/app/network/AppUpdater.kt": (
            'val verName = info.versionName?.trim()?.takeIf { it.isNotBlank() } ?: "1.2.3"\n'
            '} catch (_: Exception) {\n'
            '    "1.2.3" to 10203L\n'
            '}\n'
        ),
        "mobile/android/app/src/test/java/com/noborders/app/network/AppUpdateDecisionTest.kt": (
            'assertTrue(HybridConnectionManager.isNewerVersion("99.0.0", "99.0.1"))\n'
            'assertTrue(HybridConnectionManager.isNewerVersion("99.0.0", "v99.2.0"))\n'
            'assertTrue(HybridConnectionManager.shouldNotifyUpdate("99.0.2", "99.0.1", "99.0.1"))\n'
        ),
        "mobile/ios/NoBorders/Info.plist": (
            '<plist><dict>\n'
            '  <key>CFBundleShortVersionString</key>\n  <string>1.2.3</string>\n'
            '  <key>CFBundleVersion</key>\n  <string>10203</string>\n'
            '</dict></plist>\n'
        ),
        "mobile/ios/NoBorders/Network/AppUpdater.swift": (
            'let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.2.3")\n'
            'return raw.isEmpty ? "1.2.3" : raw\n'
        ),
        "noborders/mac/app/HubApiClient.swift": (
            'let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "1.2.3"\n'
            'return cleaned.isEmpty ? "1.2.3" : cleaned\n'
        ),
        "website/index.html": (
            '<div class="drawer-brand">NOBORDERS · <span data-nb-version>v1.2.3</span></div>\n'
            '<span class="chrome-label cl-br">NO BORDERS · <span data-nb-version>V1.2.3</span></span>\n'
        ),
    }
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    # 1) --check passes on consistent Wave-2 repo
    assert bv.main(["--check", "--root", str(tmp_path)]) == 0

    # 2) --dry-run does not modify files
    assert bv.main(["v1.3.0", "--root", str(tmp_path), "--dry-run"]) == 0
    assert 'version = "1.2.3"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")

    # 3) Real bump updates all sites atomically and passes --check
    assert bv.main(["1.3.0", "--root", str(tmp_path)]) == 0
    assert 'version = "1.3.0"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert '__version__ = "1.3.0"' in (tmp_path / "noborders/__init__.py").read_text(encoding="utf-8")
    gradle_txt = (tmp_path / "mobile/android/app/build.gradle.kts").read_text(encoding="utf-8")
    assert "?: 10300" in gradle_txt and '?: "1.3.0"' in gradle_txt
    kt_txt = (tmp_path / "mobile/android/app/src/main/java/com/noborders/app/network/AppUpdater.kt").read_text(encoding="utf-8")
    assert '?: "1.3.0"' in kt_txt and '"1.3.0" to 10300L' in kt_txt
    plist_txt = (tmp_path / "mobile/ios/NoBorders/Info.plist").read_text(encoding="utf-8")
    assert "<string>1.3.0</string>" in plist_txt and "<string>10300</string>" in plist_txt
    ios_txt = (tmp_path / "mobile/ios/NoBorders/Network/AppUpdater.swift").read_text(encoding="utf-8")
    assert '?? "1.3.0"' in ios_txt and 'return raw.isEmpty ? "1.3.0" : raw' in ios_txt
    mac_txt = (tmp_path / "noborders/mac/app/HubApiClient.swift").read_text(encoding="utf-8")
    assert '?? "1.3.0"' in mac_txt and 'return cleaned.isEmpty ? "1.3.0" : cleaned' in mac_txt
    html_txt = (tmp_path / "website/index.html").read_text(encoding="utf-8")
    assert "v1.3.0" in html_txt and "V1.3.0" in html_txt

    assert bv.main(["--check", "--root", str(tmp_path)]) == 0
    assert bv.main(["1.2.3", "--check", "--root", str(tmp_path)]) != 0

    # 4) Stale previous-version literal in AppUpdateDecisionTest.kt aborts bump cleanly
    test_kt = tmp_path / "mobile/android/app/src/test/java/com/noborders/app/network/AppUpdateDecisionTest.kt"
    test_kt.write_text('assertTrue(HybridConnectionManager.isNewerVersion("99.0.0", "v1.3.0"))\n', encoding="utf-8")
    assert bv.main(["1.4.0", "--root", str(tmp_path)]) != 0
    assert 'version = "1.3.0"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")

    # 5) Consecutive bumps 0.4.2 -> 1.0.0 -> 1.0.1 succeed cleanly with 99.x fixtures in AppUpdateDecisionTest.kt
    seq_root = tmp_path / "consecutive"
    seq_files = {
        "pyproject.toml": '[project]\nname = "noborders"\nversion = "0.4.2"\n',
        "noborders/__init__.py": '"""NoBorders."""\n\n__version__ = "0.4.2"\n',
        "mobile/android/app/build.gradle.kts": (
            'android {\n    defaultConfig {\n'
            '        versionCode = System.getenv("NOBORDERS_VERSION_CODE")?.toIntOrNull()\n'
            '            ?: System.getenv("ANDROID_VERSION_CODE")?.toIntOrNull()\n'
            '            ?: 402\n'
            '        versionName = System.getenv("NOBORDERS_VERSION_NAME")?.takeIf { it.isNotBlank() }\n'
            '            ?: System.getenv("ANDROID_VERSION_NAME")?.takeIf { it.isNotBlank() }\n'
            '            ?: "0.4.2"\n    }\n}\n'
        ),
        "mobile/android/app/src/main/java/com/noborders/app/network/AppUpdater.kt": (
            'val verName = info.versionName?.trim()?.takeIf { it.isNotBlank() } ?: "0.4.2"\n'
            '} catch (_: Exception) {\n'
            '    "0.4.2" to 402L\n'
            '}\n'
        ),
        "mobile/android/app/src/test/java/com/noborders/app/network/AppUpdateDecisionTest.kt": (
            'assertTrue(HybridConnectionManager.isNewerVersion("99.0.0", "99.0.1"))\n'
            'assertTrue(HybridConnectionManager.isNewerVersion("99.0.0", "v99.2.0"))\n'
            'assertTrue(HybridConnectionManager.shouldNotifyUpdate("99.0.2", "99.0.1", "99.0.1"))\n'
        ),
        "mobile/ios/NoBorders/Info.plist": (
            '<plist><dict>\n'
            '  <key>CFBundleShortVersionString</key>\n  <string>0.4.2</string>\n'
            '  <key>CFBundleVersion</key>\n  <string>402</string>\n'
            '</dict></plist>\n'
        ),
        "mobile/ios/NoBorders/Network/AppUpdater.swift": (
            'let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.4.2")\n'
            'return raw.isEmpty ? "0.4.2" : raw\n'
        ),
        "noborders/mac/app/HubApiClient.swift": (
            'let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "0.4.2"\n'
            'return cleaned.isEmpty ? "0.4.2" : cleaned\n'
        ),
        "website/index.html": (
            '<div class="drawer-brand">NOBORDERS · <span data-nb-version>v0.4.2</span></div>\n'
            '<span class="chrome-label cl-br">NO BORDERS · <span data-nb-version>V0.4.2</span></span>\n'
        ),
    }
    for rel, content in seq_files.items():
        p = seq_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    assert bv.main(["--check", "--root", str(seq_root)]) == 0
    assert bv.main(["1.0.0", "--root", str(seq_root)]) == 0
    assert bv.main(["--check", "--root", str(seq_root)]) == 0
    assert bv.main(["1.0.1", "--root", str(seq_root)]) == 0
    assert bv.main(["--check", "--root", str(seq_root)]) == 0
    assert 'version = "1.0.1"' in (seq_root / "pyproject.toml").read_text(encoding="utf-8")
    seq_gradle = (seq_root / "mobile/android/app/build.gradle.kts").read_text(encoding="utf-8")
    assert "?: 10001" in seq_gradle and '?: "1.0.1"' in seq_gradle


def test_bump_version_selective_apps_and_changed_mapping(tmp_path: Path):
    bv = _load_script_module("bump_version_sel", "scripts/bump_version.py")

    assert bv.apps_for_changed_files(["mobile/android/app/build.gradle.kts"]) == ["android"]
    assert bv.apps_for_changed_files(["mobile/ios/NoBorders/Info.plist"]) == ["ios"]
    assert bv.apps_for_changed_files(["noborders/web/app.js"]) == ["python", "macos"]
    assert bv.apps_for_changed_files(["noborders/windows/app.py"]) == ["python"]
    assert bv.apps_for_changed_files(["website/index.html"]) == ["website"]
    assert bv.apps_for_changed_files(["noborders/mac/app/make_icon.py"]) == ["python", "macos"]
    assert bv.apps_for_changed_files(["README.md", "docs/PROTOCOL.md"]) == []

    files = {
        "pyproject.toml": '[project]\nname = "noborders"\nversion = "1.0.0"\n',
        "noborders/__init__.py": '__version__ = "1.0.0"\n',
        "mobile/android/app/build.gradle.kts": (
            'android {\n    defaultConfig {\n'
            '        versionCode = System.getenv("NOBORDERS_VERSION_CODE")?.toIntOrNull()\n'
            '            ?: 10000\n'
            '        versionName = System.getenv("NOBORDERS_VERSION_NAME")?.takeIf { it.isNotBlank() }\n'
            '            ?: "1.0.0"\n    }\n}\n'
        ),
        "mobile/android/app/src/main/java/com/noborders/app/network/AppUpdater.kt": (
            'val v = info.versionName ?: "1.0.0"\n'
            '"1.0.0" to 10000L\n'
        ),
        "mobile/ios/NoBorders/Info.plist": (
            '<plist><dict>\n'
            '  <key>CFBundleShortVersionString</key>\n  <string>1.0.0</string>\n'
            '  <key>CFBundleVersion</key>\n  <string>10000</string>\n'
            '</dict></plist>\n'
        ),
        "mobile/ios/NoBorders/Network/AppUpdater.swift": (
            'let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.0.0")\n'
            'return raw.isEmpty ? "1.0.0" : raw\n'
        ),
        "noborders/mac/app/HubApiClient.swift": (
            'let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "1.0.0"\n'
            'return cleaned.isEmpty ? "1.0.0" : cleaned\n'
        ),
        "website/index.html": '<span data-nb-version>v1.0.0</span>\n',
    }
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    # Selective bump touches only Android, leaving all other apps at 1.0.0
    assert bv.main(["1.0.1", "--apps", "android", "--root", str(tmp_path)]) == 0
    assert '?: "1.0.1"' in (tmp_path / "mobile/android/app/build.gradle.kts").read_text(encoding="utf-8")
    assert "?: 10001" in (tmp_path / "mobile/android/app/build.gradle.kts").read_text(encoding="utf-8")
    assert 'version = "1.0.0"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert "<string>1.0.0</string>" in (tmp_path / "mobile/ios/NoBorders/Info.plist").read_text(encoding="utf-8")
    assert "v1.0.0" in (tmp_path / "website/index.html").read_text(encoding="utf-8")
    assert bv.main(["1.0.1", "--apps", "android", "--check", "--root", str(tmp_path)]) == 0
    assert bv.main(["1.0.0", "--apps", "ios,macos,python,website", "--check", "--root", str(tmp_path)]) == 0


@pytest.mark.asyncio
async def test_web_ota_bundle_build_apply_serve_security_and_reset(tmp_path: Path):
    """End-to-end test for OTA web bundle packaging, SHA-256 verification, live serving, fallback, and reset."""
    import shutil
    import zipfile

    from noborders.core.updater import build_web_bundle, resolve_active_web_dir
    from noborders.hub.server import WEB_STATIC_DIR

    # Copy real noborders/web/ into a temp bundle source and customize a marker
    bundle_src = tmp_path / "web_src"
    shutil.copytree(WEB_STATIC_DIR, bundle_src)
    index_html = bundle_src / "index.html"
    index_html.write_text(
        index_html.read_text(encoding="utf-8").replace(
            "<title>NoBorders — Cross-Device Files &amp; Clipboard</title>",
            "<title>NoBorders OTA TEST BUILD</title>",
        ),
        encoding="utf-8",
    )
    app_js = bundle_src / "app.js"
    app_js.write_text(
        app_js.read_text(encoding="utf-8") + "\n// NB_OTA_MARKER_2026\n",
        encoding="utf-8",
    )
    # Drop a fake .apk to confirm build_web_bundle excludes APKs
    (bundle_src / "downloads").mkdir(exist_ok=True)
    (bundle_src / "downloads" / "NoBorders.apk").write_bytes(b"FAKEAPK")

    out_zip = tmp_path / "noborders-web-bundle.zip"
    out_manifest = tmp_path / "noborders-web-manifest.json"
    mock_app = web.Application()

    async def _serve_manifest(_req: web.Request) -> web.Response:
        return web.FileResponse(out_manifest)

    async def _serve_zip(_req: web.Request) -> web.Response:
        return web.FileResponse(out_zip)

    mock_app.router.add_get("/noborders-web-manifest.json", _serve_manifest)
    mock_app.router.add_get("/noborders-web-bundle.zip", _serve_zip)
    mock_runner = web.AppRunner(mock_app)
    await mock_runner.setup()
    mock_site = web.TCPSite(mock_runner, "127.0.0.1", 0)
    await mock_site.start()
    mock_port = mock_site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    mock_base = f"http://127.0.0.1:{mock_port}"

    manifest = build_web_bundle(
        bundle_src,
        out_zip,
        out_manifest,
        version="2026.12.30-test1",
        url=f"{mock_base}/noborders-web-bundle.zip",
        min_hub_version=__version__,
        base_hub_version=__version__,
        notes="Unit test OTA bundle",
    )
    assert manifest["version"] == "2026.12.30-test1"
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = zf.namelist()
        assert "index.html" in names and "js/player/player-utils.js" in names
        assert not any(n.endswith(".apk") for n in names)

    state_dir = tmp_path / "hub_state"
    hub = MacHubServer(
        MacConfig(
            state_dir=state_dir,
            host="127.0.0.1",
            port=0,
            enable_tls=False,
            enable_webdav=False,
            enable_bonjour=False,
            discovery_port=0,
            web_ota_enabled=False,
            web_ota_manifest_url=f"{mock_base}/noborders-web-manifest.json",
            roots=[RootSpec(id="home", name="Home", path=tmp_path)],
        )
    )
    await hub.start()
    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            tok = (await (await session.get(f"{base}/api/local/bootstrap")).json())["token"]
            hdrs = {"Authorization": f"Bearer {tok}"}

            # Initial state serves bundled web UI
            async with session.get(f"{base}/api/health") as r:
                health = await r.json()
                assert health["web_source"] == "bundled"

            # Check detects update available
            async with session.post(f"{base}/api/web-ota/check", headers=hdrs, json={}) as r:
                assert r.status == 200
                chk = await r.json()
                assert chk["compatible"] is True
                assert chk["update_available"] is True
                assert chk["available"]["version"] == "2026.12.30-test1"

            # Traversal static path (raw and percent-encoded) is rejected safely
            async with session.get(f"{base}/static/../../etc/passwd") as r:
                assert r.status in (400, 401, 403, 404)
            async with session.get(f"{base}/static/%2e%2e/%2e%2e/etc/passwd") as r:
                assert r.status in (400, 401, 403, 404)

            # Peer role cannot trigger apply or reset
            pin = hub.get_pairing_payload()["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={"pin": pin, "device_id": "ota_peer_1", "device_name": "Phone", "platform": "android"},
            ) as r:
                peer_tok = (await r.json())["auth_token"]
            async with session.post(f"{base}/api/web-ota/apply", headers={"Authorization": f"Bearer {peer_tok}"}) as r:
                assert r.status == 403

            # Apply OTA bundle atomically and verify live serving with no-cache
            async with session.post(f"{base}/api/web-ota/apply", headers=hdrs, json={}) as r:
                assert r.status == 200
                applied = await r.json()
                assert applied["active"]["source"] == "ota"
                assert applied["active"]["version"] == "2026.12.30-test1"

            async with session.get(f"{base}/") as r:
                assert r.status == 200
                assert r.headers.get("Cache-Control") == "no-cache"
                assert "NoBorders OTA TEST BUILD" in await r.text()
            async with session.get(f"{base}/static/app.js") as r:
                assert r.status == 200
                assert r.headers.get("Cache-Control") == "no-cache"
                assert "NB_OTA_MARKER_2026" in await r.text()
                assert "javascript" in r.headers.get("Content-Type", "").lower()

            # Second check reports already up to date
            async with session.post(f"{base}/api/web-ota/check", headers=hdrs, json={}) as r:
                assert r.status == 200
                chk2 = await r.json()
                assert chk2["update_available"] is False

            # Upgrading Hub strictly past base_hub_version automatically falls back to bundled
            fb_dir, fb_meta = resolve_active_web_dir(state_dir, WEB_STATIC_DIR, hub_version="99.0.0")
            assert fb_dir == WEB_STATIC_DIR
            assert fb_meta["source"] == "bundled"

            # Reset reverts immediately to bundled UI
            async with session.post(f"{base}/api/web-ota/reset", headers=hdrs, json={}) as r:
                assert r.status == 200
                assert (await r.json())["active"]["source"] == "bundled"
            async with session.get(f"{base}/") as r:
                assert "NoBorders OTA TEST BUILD" not in await r.text()

            # Tampered SHA-256 fails closed without activating
            bad_manifest = json.loads(out_manifest.read_text(encoding="utf-8"))
            bad_manifest["sha256"] = "f" * 64
            out_manifest.write_text(json.dumps(bad_manifest), encoding="utf-8")
            async with session.post(f"{base}/api/web-ota/apply", headers=hdrs, json={}) as r:
                assert r.status == 400
            async with session.get(f"{base}/api/web-ota/status", headers=hdrs) as r:
                assert r.status == 200
                assert (await r.json())["active"]["source"] == "bundled"
    finally:
        await hub.stop()
        await mock_runner.cleanup()

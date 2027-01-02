"""API contract tests for `noborders/hub/`, `docs/PROTOCOL.md`, canonical `access_policy`, and `noborders.mac.*` shims."""

from __future__ import annotations

import asyncio
import importlib
import io
import mimetypes
import tarfile
import tomllib
from pathlib import Path

import aiohttp
import pytest

from noborders.core.config import MacConfig, PhoneAgentConfig, RootSpec
from noborders.core.crypto import generate_ecdh_keypair
from noborders.core.identity import DeviceIdentity, PairStore
from noborders.hub import server as hub_server
from noborders.mac import (
    cli as mac_cli,
    clipboard as mac_clipboard,
    relay_client as mac_relay_client,
    server as mac_server,
    webdav as mac_webdav,
)
from noborders.phone.agent import PhonePeerAgent


def test_mac_compatibility_shims_and_no_reverse_imports():
    from noborders.hub import cli as hub_cli
    from noborders.hub import clipboard as hub_clipboard
    from noborders.hub import relay_client as hub_relay_client
    from noborders.hub import webdav as hub_webdav

    assert mac_server.MacHubServer is hub_server.MacHubServer
    assert mac_server.ConnectedPhonePeer is hub_server.ConnectedPhonePeer
    assert mac_server.WEB_STATIC_DIR is hub_server.WEB_STATIC_DIR
    assert mac_server.PRINCIPAL_KEY is hub_server.PRINCIPAL_KEY
    assert mac_server.PROJECT_ROOT == hub_server.PROJECT_ROOT

    assert mac_cli.main is hub_cli.main
    assert mac_cli.parse_args is hub_cli.parse_args
    assert mac_cli._run is hub_cli._run

    assert mac_clipboard.ClipboardManager is hub_clipboard.ClipboardManager
    assert mac_clipboard.ClipboardEntry is hub_clipboard.ClipboardEntry

    assert mac_webdav.WebDAVBridge is hub_webdav.WebDAVBridge
    assert mac_webdav.DAV_METHODS == hub_webdav.DAV_METHODS

    assert mac_relay_client.RelayTunnelClient is hub_relay_client.RelayTunnelClient
    assert mac_relay_client.RelayTunnelTransport is hub_relay_client.RelayTunnelTransport

    # Ensure noborders/hub never imports noborders.mac
    hub_dir = Path(__file__).resolve().parent.parent / "noborders" / "hub"
    for py_file in hub_dir.rglob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "noborders.mac" not in src and "from ..mac" not in src, (
            f"Reverse import to noborders.mac found in {py_file}"
        )

    # Ensure JS/MJS MIME types are registered for ES modules
    assert mimetypes.guess_type("app.js")[0] in {"application/javascript", "text/javascript"}
    assert mimetypes.guess_type("mod.mjs")[0] in {"application/javascript", "text/javascript"}
    # Explicitly verify registration performed in hub_server (both stdlib mimetypes and aiohttp FileResponse)
    from aiohttp import web_fileresponse

    # Simulate a Windows registry mapping .js/.mjs -> text/plain before reload
    web_fileresponse.CONTENT_TYPES.add_type("text/plain", ".js")
    web_fileresponse.CONTENT_TYPES.add_type("text/plain", ".mjs")
    importlib.reload(hub_server)
    assert mimetypes.types_map.get(".js") == "application/javascript"
    assert mimetypes.types_map.get(".mjs") == "application/javascript"
    assert web_fileresponse.CONTENT_TYPES.guess_type("app.js")[0] == "application/javascript"
    assert web_fileresponse.CONTENT_TYPES.guess_type("mod.mjs")[0] == "application/javascript"
    assert web_fileresponse.CONTENT_TYPES.guess_type("app.css")[0] == "text/css"
    assert web_fileresponse.CONTENT_TYPES.guess_type("icon.svg")[0] == "image/svg+xml"
    assert web_fileresponse.CONTENT_TYPES.guess_type("manifest.json")[0] == "application/json"


def test_paired_peer_public_dict_canonical_access_policy(tmp_path: Path):
    ident = DeviceIdentity.load_or_create(tmp_path, "ContractMac", "macos")
    store = PairStore(tmp_path, ident)
    ch = store.create_pairing_challenge(ttl_seconds=120)
    _, phone_pub = generate_ecdh_keypair()

    peer, _ = store.complete_pairing(
        pin=ch.pin,
        peer_id="peer_contract_1",
        peer_name="Contract Phone",
        peer_platform="android",
        peer_ecdh_public_b64=phone_pub,
    )
    pub = peer.public_dict()
    expected_policy = {
        "readonly": True,
        "allowed_roots": None,
        "allowed_paths": None,
        "denied_paths": [],
    }
    assert pub["access_policy"] == expected_policy
    assert pub["readonly"] is True
    assert pub["allowed_roots"] is None
    assert pub["allowed_paths"] is None
    assert pub["denied_paths"] == []

    store.set_peer_access(
        "peer_contract_1",
        readonly=False,
        allowed_roots=["docs"],
        allowed_paths=["docs/public"],
        denied_paths=["docs/public/private.txt"],
    )
    updated_pub = store.get_peer("peer_contract_1").public_dict()
    assert updated_pub["access_policy"] == {
        "readonly": False,
        "allowed_roots": ["docs"],
        "allowed_paths": ["docs/public"],
        "denied_paths": ["docs/public/private.txt"],
    }
    assert updated_pub["readonly"] is False
    assert updated_pub["allowed_roots"] == ["docs"]
    assert updated_pub["allowed_paths"] == ["docs/public"]
    assert updated_pub["denied_paths"] == ["docs/public/private.txt"]


@pytest.mark.asyncio
async def test_access_endpoints_canonical_unwrapping_and_events(tmp_path: Path):
    docs_dir = tmp_path / "docs"
    pics_dir = tmp_path / "pics"
    docs_dir.mkdir()
    pics_dir.mkdir()
    phone_root = tmp_path / "phone_root"
    phone_root.mkdir()

    hub = hub_server.MacHubServer(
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
            device_name="ContractHub",
            state_dir=tmp_path / "mac_state",
            roots=[
                RootSpec(id="docs", name="Docs", path=docs_dir),
                RootSpec(id="pics", name="Pics", path=pics_dir),
            ],
        )
    )
    await hub.start()

    agent = PhonePeerAgent(
        PhoneAgentConfig(
            device_name="ContractPhone",
            state_dir=tmp_path / "phone_state",
            roots=[RootSpec(id="internal", name="Phone", path=phone_root)],
            enable_clipboard_sync=False,
        ),
        prefer_lan=True,
    )

    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            # Public /favicon.ico returns 204 without auth
            async with session.get(f"{base}/favicon.ico") as r:
                assert r.status == 204

            async with session.get(f"{base}/api/local/bootstrap") as r:
                assert r.status == 200
                admin_token = (await r.json())["token"]
            hdr_admin = {"Authorization": f"Bearer {admin_token}"}

            # GET /api/access/default starts View Only (readonly: True)
            async with session.get(f"{base}/api/access/default", headers=hdr_admin) as r:
                assert r.status == 200
                d_get = await r.json()
                assert d_get["readonly"] is True
                assert d_get["default_access_policy"] == {
                    "readonly": True,
                    "allowed_roots": None,
                    "allowed_paths": None,
                    "denied_paths": [],
                }

            # Pair & connect live phone agent so we can observe canonical peer.access_changed RPC
            pin = hub.get_pairing_payload()["pin"]
            await agent.pair(pin=pin, mac_url=base)
            await agent.start()
            await asyncio.wait_for(agent.connected_event.wait(), timeout=5.0)
            pid = agent.identity.device_id
            assert agent.readonly is True

            captured_access_events: list[dict] = []

            async def _capture_access(params: dict) -> None:
                captured_access_events.append(params)

            assert agent.rpc is not None
            agent.rpc.on_notify("peer.access_changed", _capture_access)

            # POST /api/access/default unwraps nested default_access_policy & pushes canonical event
            async with session.post(
                f"{base}/api/access/default",
                headers=hdr_admin,
                json={
                    "default_access_policy": {
                        "readonly": False,
                        "allowed_roots": ["docs"],
                        "allowed_paths": None,
                        "denied_paths": ["docs/secret"],
                    },
                    "apply_to_existing": True,
                },
            ) as r:
                assert r.status == 200
                d_post = await r.json()
                expected_def = {
                    "readonly": False,
                    "allowed_roots": ["docs"],
                    "allowed_paths": None,
                    "denied_paths": ["docs/secret"],
                }
                assert d_post["ok"] is True
                assert d_post["default_access_policy"] == expected_def
                assert d_post["readonly"] is False
                assert d_post["allowed_roots"] == ["docs"]
                assert d_post["denied_paths"] == ["docs/secret"]

            for _ in range(40):
                if len(captured_access_events) >= 1:
                    break
                await asyncio.sleep(0.05)
            assert len(captured_access_events) == 1
            ev1 = captured_access_events[0]
            assert ev1 == {
                "readonly": False,
                "allowed_roots": ["docs"],
                "allowed_paths": None,
                "denied_paths": ["docs/secret"],
                "access_policy": {
                    "readonly": False,
                    "allowed_roots": ["docs"],
                    "allowed_paths": None,
                    "denied_paths": ["docs/secret"],
                },
            }

            # POST /api/access/default also unwraps nested access_policy key
            async with session.post(
                f"{base}/api/access/default",
                headers=hdr_admin,
                json={
                    "access_policy": {
                        "readonly": True,
                        "allowed_roots": None,
                        "allowed_paths": None,
                        "denied_paths": [],
                    }
                },
            ) as r:
                assert r.status == 200
                d_post2 = await r.json()
                assert d_post2["default_access_policy"]["readonly"] is True
                assert d_post2["default_access_policy"]["allowed_roots"] is None

            # POST /api/peers/{peer_id}/access unwraps nested access_policy & returns canonical shape
            async with session.post(
                f"{base}/api/peers/{pid}/access",
                headers=hdr_admin,
                json={
                    "access_policy": {
                        "readonly": True,
                        "allowed_roots": ["pics"],
                        "allowed_paths": ["pics/album"],
                        "denied_paths": ["pics/album/hide.jpg"],
                    }
                },
            ) as r:
                assert r.status == 200
                p_post = await r.json()
                expected_peer_pol = {
                    "readonly": True,
                    "allowed_roots": ["pics"],
                    "allowed_paths": ["pics/album"],
                    "denied_paths": ["pics/album/hide.jpg"],
                }
                assert p_post["ok"] is True
                assert p_post["peer_id"] == pid
                assert p_post["access_policy"] == expected_peer_pol
                assert p_post["readonly"] is True
                assert p_post["allowed_roots"] == ["pics"]

            for _ in range(40):
                if len(captured_access_events) >= 2:
                    break
                await asyncio.sleep(0.05)
            assert len(captured_access_events) == 2
            assert captured_access_events[1] == {
                **expected_peer_pol,
                "access_policy": expected_peer_pol,
            }

            # GET /api/peers/{peer_id}/access returns canonical access_policy + flat keys + roots
            async with session.get(f"{base}/api/peers/{pid}/access", headers=hdr_admin) as r:
                assert r.status == 200
                p_get = await r.json()
                assert p_get["peer_id"] == pid
                assert p_get["access_policy"] == expected_peer_pol
                assert p_get["readonly"] is True
                assert len(p_get["roots"]) == 2

            # Top-level flat fallback continues working on POST /api/peers/{peer_id}/access
            async with session.post(
                f"{base}/api/peers/{pid}/access",
                headers=hdr_admin,
                json={"readonly": False},
            ) as r:
                assert r.status == 200
                p_flat = await r.json()
                assert p_flat["access_policy"]["readonly"] is False
                assert p_flat["access_policy"]["allowed_roots"] == ["pics"]
    finally:
        await agent.stop()
        await hub.stop()


@pytest.mark.asyncio
async def test_setup_tarball_and_termux_script_contract(tmp_path: Path):
    mac_root = tmp_path / "mac_home"
    mac_root.mkdir()
    hub = hub_server.MacHubServer(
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
            device_name="SetupMac",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    await hub.start()
    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/setup/termux.sh?pin=654321") as r:
                assert r.status == 200
                sh_text = await r.text()
                assert "python3 -m noborders.phone.agent" in sh_text
                assert "/setup/noborders.tar.gz" in sh_text
                assert 'PIN="654321"' in sh_text

            async with session.get(f"{base}/setup/noborders.tar.gz") as r:
                assert r.status == 200
                tar_bytes = await r.read()
            with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
                names = set(tf.getnames())
                if (hub_server.PROJECT_ROOT / "pyproject.toml").is_file():
                    assert "pyproject.toml" in names
                assert "noborders/__init__.py" in names
                assert "noborders/core/storage.py" in names
                assert "noborders/core/config.py" in names
                assert "noborders/phone/agent.py" in names
                assert "noborders/hub/server.py" not in names
                assert "noborders/hub/routes/access.py" not in names
                assert "noborders/relay/relay_server.py" not in names
                assert not any(
                    n.endswith(".apk")
                    or n.startswith("noborders/mac/app/")
                    or n.startswith("noborders/windows/")
                    or "NoBordersMenu" in n
                    for n in names
                )
    finally:
        await hub.stop()


def test_pyproject_package_data_covers_all_web_assets():
    repo_root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = pyproject["tool"]["setuptools"]["package-data"]["noborders"]
    assert patterns

    pkg_dir = repo_root / "noborders"
    covered = {
        p.relative_to(pkg_dir).as_posix()
        for pattern in patterns
        for p in pkg_dir.glob(pattern)
        if p.is_file()
    }

    web_dir = pkg_dir / "web"
    expected_web_files = {
        p.relative_to(pkg_dir).as_posix()
        for p in web_dir.rglob("*")
        if p.is_file() and p.name != ".DS_Store" and p.suffix != ".pyc"
    }
    assert expected_web_files, "Expected web assets under noborders/web"
    missing = sorted(expected_web_files - covered)
    assert not missing, f"Web assets missing from [tool.setuptools.package-data].noborders: {missing}"

    for required_asset in (
        "web/app.js",
        "web/player.js",
        "web/js/player/player-utils.js",
        "web/js/player/player-panels.js",
        "web/js/player/player-audio-eq.js",
    ):
        assert (pkg_dir / required_asset).is_file(), f"Missing required asset {required_asset}"
        assert required_asset in covered, f"Required asset not covered by package-data: {required_asset}"

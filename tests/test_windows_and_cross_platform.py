"""Cross-platform unit tests covering Windows & iOS compatibility helpers."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from noborders.core.config import RootSpec, default_host_roots
from noborders.core.discovery import _classify_iface, _parse_unix_ifconfig, _parse_windows_ipconfig
from noborders.core.storage import LocalStorageProvider
from noborders.mac.app.make_icon import build_ico
from noborders.mac.clipboard import ClipboardManager
from noborders.mac.server import MacHubServer
from noborders.windows.app import (
    CustomRootEntry,
    DesktopSettings,
    HubController,
    build_app_icon_image,
    build_media_player_url,
    build_qr_pil_image,
    build_qr_target_url,
    compute_dpi_layout,
    select_qr_lan_urls,
    windows_startup_command,
)


def test_parse_windows_ipconfig_filters_and_prioritizes():
    sample = """
Windows IP Configuration


Ethernet adapter Ethernet:

   Connection-specific DNS Suffix  . :
   Link-local IPv6 Address . . . . . : fe80::1%12
   Autoconfiguration IPv4 Address. . : 169.254.22.18
   IPv4 Address. . . . . . . . . . . : 192.168.1.44(Preferred)
   Subnet Mask . . . . . . . . . . . : 255.255.255.0

Wireless LAN adapter Wi-Fi:

   Media State . . . . . . . . . . . : Media disconnected

Wireless LAN adapter Local Area Connection* 10:

   IPv4 Address. . . . . . . . . . . : 192.168.137.1

Ethernet adapter Tailscale:

   IPv4 Address. . . . . . . . . . . : 100.90.12.34
"""
    parsed = _parse_windows_ipconfig(sample)
    by_ip = {item.ip: item for item in parsed}
    assert "169.254.22.18" not in by_ip
    assert by_ip["192.168.1.44"].kind == "wifi_or_lan"
    assert by_ip["192.168.137.1"].kind == "hotspot_bridge"
    assert by_ip["100.90.12.34"].kind == "vpn_tailscale"


def test_parse_unix_ifconfig_classification():
    sample = """
lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.0.105 netmask 0xffffff00 broadcast 192.168.0.255
bridge100: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 172.20.10.2 netmask 0xfffffff0 broadcast 172.20.10.15
utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
\tinet 100.64.0.5 --> 100.64.0.5 netmask 0xffffffff
"""
    parsed = _parse_unix_ifconfig(sample)
    by_ip = {item.ip: item for item in parsed}
    assert "127.0.0.1" not in by_ip
    assert by_ip["192.168.0.105"].kind == "wifi_or_lan"
    assert by_ip["172.20.10.2"].kind == "hotspot_bridge"
    assert by_ip["100.64.0.5"].kind == "vpn_tailscale"
    assert _classify_iface("vEthernet (Default Switch)", "172.24.16.1") == "vpn_tailscale"


def test_parse_windows_net_use_and_remote_matching():
    sample = """
New connections will be remembered.

Status       Local     Remote                    Network

-------------------------------------------------------------------------------
OK           Z:        \\\\127.0.0.1@8769\\DavWWWRoot\\webdav\\peer123
                                                Web Client Network
Disconnected Y:        http://127.0.0.1:8769/webdav/peer456/
                                                Web Client Network
The command completed successfully.
"""
    mounts = MacHubServer._parse_windows_net_use(sample)
    assert mounts["Z:\\"] == "\\\\127.0.0.1@8769\\DavWWWRoot\\webdav\\peer123"
    assert mounts["Y:\\"] == "http://127.0.0.1:8769/webdav/peer456/"

    assert (
        MacHubServer._extract_win32_drive(
            "Drive Z: is now connected to http://127.0.0.1:8769/webdav/peer123/."
        )
        == "Z:"
    )
    assert MacHubServer._extract_win32_drive("Connected http://127.0.0.1:8769/webdav/abc") is None

    assert MacHubServer._win_remote_matches_url(
        mounts["Z:\\"], "http://127.0.0.1:8769/webdav/peer123/"
    )
    assert not MacHubServer._win_remote_matches_url(
        mounts["Z:\\"], "http://127.0.0.1:8769/webdav/other/"
    )
    assert (
        MacHubServer._win32_unc_for_webdav("http://127.0.0.1:8769/webdav/peer123/")
        == "\\\\127.0.0.1@8769\\DavWWWRoot\\webdav\\peer123"
    )


def test_desktop_settings_qr_and_ico_generation(tmp_path: Path):
    custom_dir = tmp_path / "SharedStuff"
    custom_dir.mkdir()

    settings = DesktopSettings(
        relay_url="wss://relay.example.com",
        device_name="Workstation",
        auto_mount_finder=True,
        minimize_to_tray=False,
        run_at_startup=True,
        custom_roots=[CustomRootEntry(id="custom_shared", name="SharedStuff", path=str(custom_dir))],
    )
    settings.record_recent("Shared Folders")
    settings.record_recent("Default Device Access")
    settings.record_recent("Shared Folders")
    settings.save(tmp_path)
    loaded = DesktopSettings.load(tmp_path)
    assert loaded.relay_url == "wss://relay.example.com"
    assert loaded.device_name == "Workstation"
    assert loaded.minimize_to_tray is False
    assert loaded.run_at_startup is True
    assert loaded.custom_roots[0].name == "SharedStuff"
    assert loaded.recent_options == ["Shared Folders", "Default Device Access"]

    assert windows_startup_command("C:\\NoBorders\\NoBorders.exe", frozen=True) == '"C:\\NoBorders\\NoBorders.exe"'
    assert windows_startup_command("C:\\Python\\python.exe", frozen=False) == '"C:\\Python\\python.exe" -m noborders.windows.app'
    assert select_qr_lan_urls(["http://192.168.1.2:8765", "https://192.168.1.2:8766"]) == ["http://192.168.1.2:8765"]
    assert select_qr_lan_urls(["https://192.168.1.2:8766"]) == ["https://192.168.1.2:8766"]

    pairing = {
        "pair_token": "tok_abc",
        "qr_lan_url": "http://192.168.1.50:8765/?pair_token=tok_abc",
        "qr_relay_url": "https://relay.example.com/r/mac1/?pair_token=tok_abc",
        "relay_web_url": "https://relay.example.com/r/mac1",
    }
    assert (
        build_qr_target_url(
            "lan",
            selected_lan_url="http://192.168.137.1:8765/",
            pairing=pairing,
            fallback_local_url="http://127.0.0.1:8765",
        )
        == "http://192.168.137.1:8765/?pair_token=tok_abc"
    )
    assert (
        build_qr_target_url(
            "relay",
            selected_lan_url=None,
            pairing=pairing,
            fallback_local_url="http://127.0.0.1:8765",
        )
        == "https://relay.example.com/r/mac1/?pair_token=tok_abc"
    )
    assert (
        build_qr_target_url(
            "get_app",
            selected_lan_url="http://192.168.1.50:8765",
            pairing=pairing,
            fallback_local_url="http://127.0.0.1:8765",
        )
        == "http://192.168.1.50:8765/?get_app=1"
    )

    qr_img = build_qr_pil_image("http://192.168.1.50:8765/?pair_token=tok_abc", size=220)
    assert qr_img.size == (220, 220)
    # Verify full pure-white quiet zone border on all 4 edges (never clipped)
    assert qr_img.getpixel((0, 0)) == (255, 255, 255)
    assert qr_img.getpixel((219, 0)) == (255, 255, 255)
    assert qr_img.getpixel((0, 219)) == (255, 255, 255)
    assert qr_img.getpixel((219, 219)) == (255, 255, 255)
    assert build_app_icon_image(64).size == (64, 64)
    assert build_media_player_url(8765) == "http://127.0.0.1:8765/static/player.html"
    assert (
        build_media_player_url(8765, peer_id="phone_1", browse=True)
        == "http://127.0.0.1:8765/static/player.html?peer=phone_1&browse=1"
    )

    lo = compute_dpi_layout(1920, 1080, 144.0)  # 150% Windows laptop scaling
    assert lo["win_w"] <= 1920 and lo["win_h"] <= 1080
    assert lo["qr_size"] >= 168 and lo["left_w"] >= 310

    ico_path = tmp_path / "NoBorders.ico"
    build_ico(ico_path)
    assert ico_path.exists() and ico_path.stat().st_size > 100


def test_hub_controller_starts_and_stops_cleanly(tmp_path: Path):
    ctrl = HubController(state_dir=tmp_path, port=0, tls_port=0, webdav_port=-1, enable_bonjour=False)
    ctrl.start()
    try:
        snap = ctrl.snapshot()
        assert snap["online"] is True
        assert snap["port"] > 0
        assert len(snap["pairing"]["pin"]) == 6
        expected_plat = "windows" if sys.platform == "win32" else ("macos" if sys.platform == "darwin" else sys.platform)
        assert snap["platform"] == expected_plat
    finally:
        ctrl.stop()


def test_storage_trash_and_host_roots(tmp_path: Path):
    root_dir = tmp_path / "root"
    trash_dir = tmp_path / "trash"
    root_dir.mkdir()
    sample = root_dir / "note.txt"
    sample.write_text("hello world", encoding="utf-8")

    storage = LocalStorageProvider([RootSpec(id="test", name="Test", path=root_dir)], trash_dir=trash_dir)
    res = storage.delete("test/note.txt", to_trash=True)
    assert res["trashed_to"] == "note.txt"
    assert not sample.exists()
    assert (trash_dir / "note.txt").exists()

    host_roots = default_host_roots()
    assert any(r.id == "home" for r in host_roots)


async def test_clipboard_manager_history_dedup():
    events: list[str] = []

    async def on_change(entry):
        events.append(entry.text)

    cm = ClipboardManager(
        local_device_id="hub1",
        local_device_name="Hub",
        sync_system=False,
        on_change=on_change,
    )
    e1 = await cm.set_clipboard("first text", update_system=False, broadcast=True)
    e2 = await cm.set_clipboard("first text", update_system=False, broadcast=True)
    assert e1.id == e2.id
    assert len(events) == 1
    _ = asyncio.get_running_loop()


def test_windows_smoke_and_version_info(tmp_path: Path):
    import importlib.util
    import pytest
    from noborders.windows.app import main as win_main

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "make_win_version_info.py"
    spec = importlib.util.spec_from_file_location("make_win_version_info", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    vi = mod.write_version_info(tmp_path / "version_info.txt")
    txt = vi.read_text(encoding="utf-8")
    assert "NoBorders.exe" in txt
    assert "VSVersionInfo" in txt

    pytest.importorskip("tkinter")
    smoke_file = tmp_path / "smoke.txt"
    win_main(["--smoke-out", str(smoke_file)])
    assert smoke_file.exists()
    content = smoke_file.read_text(encoding="utf-8")
    assert content.startswith("OK ")


async def test_bidirectional_instant_unlink_closes_websocket(tmp_path: Path):
    import json
    import aiohttp
    from noborders.core.config import MacConfig
    from noborders.core.crypto import (
        decrypt_envelope,
        derive_shared_key,
        encrypt_envelope,
        generate_ecdh_keypair,
    )

    root_dir = tmp_path / "shared"
    root_dir.mkdir()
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
            device_name="TestLaptop",
            state_dir=tmp_path / "state",
            roots=[RootSpec(id="home", name="Home", path=root_dir)],
        )
    )
    await hub.start()
    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            # 1) Host-initiated unlink sends peer.unlinked & closes WebSocket immediately
            priv1, pub1_b64 = generate_ecdh_keypair()
            pin = hub.get_pairing_payload()["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={
                    "pin": pin,
                    "device_id": "phone_unlink_1",
                    "device_name": "Phone1",
                    "platform": "android",
                    "ecdh_public_b64": pub1_b64,
                },
            ) as resp:
                assert resp.status == 200
                p1 = await resp.json()

            sk1 = derive_shared_key(priv1, p1["mac_pub_b64"])
            async with session.ws_connect(f"{base}/ws/peer") as ws1:
                await ws1.send_str(json.dumps({"type": "peer_auth", "token": p1["auth_token"], "e2ee": True}))
                auth_ok = json.loads(await ws1.receive_str())
                assert auth_ok["type"] == "peer_auth_ok"
                assert "phone_unlink_1" in hub.connected_peers

                revoked = await hub.disconnect_and_revoke_peer("phone_unlink_1", notify_peer=True)
                assert revoked is True
                raw_msg = json.loads(await ws1.receive_str(timeout=2.0))
                dec = decrypt_envelope(sk1, raw_msg)
                assert dec["type"] == "notify" and dec["method"] == "peer.unlinked"
                close_msg = await ws1.receive(timeout=2.0)
                assert close_msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
                assert "phone_unlink_1" not in hub.connected_peers
                assert hub.pair_store.verify_token(p1["auth_token"]) is None

            # 2) Phone-initiated peer.unlinked revokes & disconnects on host immediately
            priv2, pub2_b64 = generate_ecdh_keypair()
            pin2 = hub.get_pairing_payload()["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={
                    "pin": pin2,
                    "device_id": "phone_unlink_2",
                    "device_name": "Phone2",
                    "platform": "ios",
                    "ecdh_public_b64": pub2_b64,
                },
            ) as resp2:
                assert resp2.status == 200
                p2 = await resp2.json()

            sk2 = derive_shared_key(priv2, p2["mac_pub_b64"])
            async with session.ws_connect(f"{base}/ws/peer") as ws2:
                await ws2.send_str(json.dumps({"type": "peer_auth", "token": p2["auth_token"], "e2ee": True}))
                auth_ok2 = json.loads(await ws2.receive_str())
                assert auth_ok2["type"] == "peer_auth_ok"
                assert "phone_unlink_2" in hub.connected_peers

                env = encrypt_envelope(sk2, {"type": "notify", "method": "peer.unlinked", "params": {"reason": "Unlinked by phone"}})
                await ws2.send_str(json.dumps(env))
                close_msg2 = await ws2.receive(timeout=2.0)
                assert close_msg2.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
                assert "phone_unlink_2" not in hub.connected_peers
                assert hub.pair_store.verify_token(p2["auth_token"]) is None
    finally:
        await hub.stop()

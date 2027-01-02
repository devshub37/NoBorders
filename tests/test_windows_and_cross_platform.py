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


def test_windows_launch_splash_overlay_lifecycle_and_destroy_cancels_afters():
    import time
    import pytest
    tk = pytest.importorskip("tkinter")
    from noborders.windows.theme import LivePulseIndicator, styled_button
    from noborders.windows.views.splash import LaunchSplashOverlay

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")

    root.withdraw()
    try:
        # 1) Reduced-motion bypasses overlay and schedules zero callbacks
        reduced_calls = 0

        def _on_reduced() -> None:
            nonlocal reduced_calls
            reduced_calls += 1

        reduced = LaunchSplashOverlay(root, duration_ms=520, reduce_motion=True, on_complete=_on_reduced)
        assert not reduced.is_active
        assert reduced.dismissed
        assert reduced.frame is None
        assert len(reduced.after_ids) == 0
        assert reduced_calls == 1

        # 2) Bounded duration clamp <= MAX_DURATION_MS (2400ms) + natural completion teardown
        completed_calls = 0

        def _on_done() -> None:
            nonlocal completed_calls
            completed_calls += 1

        splash = LaunchSplashOverlay(root, duration_ms=4200, reduce_motion=False, on_complete=_on_done)
        assert splash.duration_ms <= LaunchSplashOverlay.MAX_DURATION_MS
        assert splash.duration_ms == 2400
        splash.dismiss()
        assert completed_calls == 1
        assert len(splash.after_ids) == 0

        fast_done = 0

        def _on_fast_done() -> None:
            nonlocal fast_done
            fast_done += 1

        fast = LaunchSplashOverlay(root, duration_ms=90, reduce_motion=False, on_complete=_on_fast_done)
        assert fast.is_active
        assert fast.frame is not None and fast.frame.winfo_exists()
        assert len(fast.after_ids) > 0

        deadline = time.monotonic() + 1.5
        while fast.is_active and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)

        assert not fast.is_active
        assert fast.dismissed
        assert fast.progress == 1.0
        assert len(fast.after_ids) == 0
        assert fast_done == 1
        assert fast.frame is not None and not fast.frame.winfo_exists()

        # 3) Click / key event dismisses immediately and cleans up after callbacks
        btn = styled_button(
            root,
            text="Test",
            command=lambda: None,
            bg="#110F0D",
            fg="#FFFFFF",
            hover_bg="#241F1A",
        )
        btn.pack()

        clickable = LaunchSplashOverlay(root, duration_ms=520, reduce_motion=False)
        assert clickable.is_active and len(clickable.after_ids) > 0
        assert clickable.frame is not None
        clickable._on_dismiss_event()
        assert clickable.dismissed and not clickable.is_active
        assert len(clickable.after_ids) == 0
        assert not clickable.frame.winfo_exists()
        root.update()
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass

    # 4) Early root.destroy() mid-animation cancels all scheduled after IDs cleanly on <Destroy>
    root2 = tk.Tk()
    root2.withdraw()
    early_done = 0

    def _on_early_done() -> None:
        nonlocal early_done
        early_done += 1

    splash2 = LaunchSplashOverlay(root2, duration_ms=520, reduce_motion=False, on_complete=_on_early_done)
    pulse = LivePulseIndicator(root2, bg="#110F0D", active=True, reduce_motion=False)
    pulse.pack()
    assert len(splash2.after_ids) > 0
    assert pulse._after_id is not None

    root2.update()
    root2.destroy()

    assert splash2._destroyed is True
    assert len(splash2.after_ids) == 0
    assert early_done == 1
    assert pulse._destroyed is True
    assert pulse._after_id is None


def test_hub_smoke_and_macos_build_guards(tmp_path: Path):
    import json
    from noborders.hub.cli import main as hub_main

    smoke_file = tmp_path / "hub-smoke.txt"
    hub_main(["--smoke-out", str(smoke_file)])
    assert smoke_file.exists()
    content = smoke_file.read_text(encoding="utf-8")
    assert content.startswith("OK ")
    payload = json.loads(content[3:])
    assert payload["ok"] is True
    assert payload["port"] > 0
    assert payload["tls_port"] > 0
    assert payload["cryptography"]
    assert payload["openssl"]

    repo_root = Path(__file__).resolve().parent.parent
    build_mac = (repo_root / "scripts" / "build-mac-app.sh").read_text(encoding="utf-8")
    assert "--prefer-binary -e ." in build_mac
    assert "--prefer-binary pyinstaller" in build_mac
    assert "NoBordersHub\" --smoke-out" in build_mac

    workflow = (repo_root / ".github" / "workflows" / "build-and-release.yml").read_text(encoding="utf-8")
    assert "Smoke-test frozen NoBordersHub on macOS" in workflow
    assert "NoBorders.app/Contents/Resources/hub/NoBordersHub --smoke-out" in workflow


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


async def test_hub_controller_clear_offline_peers_and_access_policy(tmp_path: Path):
    import json
    import aiohttp
    from noborders.core.crypto import decrypt_envelope, derive_shared_key, generate_ecdh_keypair

    ctrl = HubController(state_dir=tmp_path, port=0, tls_port=-1, webdav_port=-1, enable_bonjour=False)
    await asyncio.to_thread(ctrl.start)
    try:
        snap = await asyncio.to_thread(ctrl.snapshot)
        assert snap["online"] is True
        base = f"http://127.0.0.1:{snap['port']}"

        async with aiohttp.ClientSession() as session:
            priv_online, pub_online = generate_ecdh_keypair()
            pin1 = (await asyncio.to_thread(ctrl.snapshot))["pairing"]["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={
                    "pin": pin1,
                    "device_id": "peer_online",
                    "device_name": "OnlinePhone",
                    "platform": "android",
                    "ecdh_public_b64": pub_online,
                },
            ) as r1:
                assert r1.status == 200
                p_online = await r1.json()

            shared_key = derive_shared_key(priv_online, p_online["mac_pub_b64"])

            pin2 = (await asyncio.to_thread(ctrl.snapshot))["pairing"]["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={"pin": pin2, "device_id": "peer_offline", "device_name": "OfflinePhone", "platform": "ios"},
            ) as r2:
                assert r2.status == 200
                p_offline = await r2.json()

            async with session.ws_connect(f"{base}/ws/peer") as ws_online:
                await ws_online.send_str(
                    json.dumps({"type": "peer_auth", "token": p_online["auth_token"], "e2ee": True})
                )
                ack = json.loads(await ws_online.receive_str(timeout=2.0))
                assert ack["type"] == "peer_auth_ok"
                assert ack["e2ee"] is True
                assert ack["peer_id"] == "peer_online"

                # Omitting `readonly` kwarg preserves policy["readonly"] = False
                saved_pol = await asyncio.to_thread(
                    ctrl.set_peer_access_policy,
                    "peer_online",
                    {"readonly": False, "allowed_roots": ["home"], "allowed_paths": None, "denied_paths": []},
                )
                assert saved_pol["readonly"] is False
                assert saved_pol["allowed_roots"] == ["home"]

                notify_env = json.loads(await ws_online.receive_str(timeout=2.0))
                assert notify_env["e2ee"] == 1
                notify_raw = decrypt_envelope(shared_key, notify_env)
                assert notify_raw["type"] == "notify"
                assert notify_raw["method"] == "peer.access_changed"
                assert notify_raw["params"]["readonly"] is False
                assert notify_raw["params"]["access_policy"]["readonly"] is False

                # set_default_access_policy also preserves policy["readonly"] = False when kwarg is omitted,
                # and defaults to True when omitted in both policy and readonly kwarg.
                def_false = await asyncio.to_thread(
                    ctrl.set_default_access_policy,
                    {"readonly": False, "allowed_roots": ["home"], "allowed_paths": None, "denied_paths": []},
                )
                assert def_false["readonly"] is False
                def_default = await asyncio.to_thread(ctrl.set_default_access_policy, {"allowed_roots": None})
                assert def_default["readonly"] is True

                # clear_offline_peers deletes disconnected peers without AttributeError while keeping online peers
                removed = await asyncio.to_thread(ctrl.clear_offline_peers)
                assert removed == 1

                after_snap = await asyncio.to_thread(ctrl.snapshot)
                peer_ids = [p["peer_id"] for p in after_snap["peers"]]
                assert "peer_online" in peer_ids
                assert "peer_offline" not in peer_ids
                online_entry = next(p for p in after_snap["peers"] if p["peer_id"] == "peer_online")
                assert online_entry["access_policy"]["readonly"] is False

                async def _check_store(h: MacHubServer) -> tuple[bool, bool]:
                    return (
                        h.pair_store.get_peer("peer_offline") is None
                        and h.pair_store.verify_token(p_offline["auth_token"]) is None,
                        h.pair_store.get_peer("peer_online") is not None,
                    )

                offline_gone, online_kept = await asyncio.to_thread(ctrl.submit, _check_store)
                assert offline_gone is True
                assert online_kept is True
    finally:
        await asyncio.to_thread(ctrl.stop)


async def test_phone_agent_reads_canonical_access_policy_readonly(tmp_path: Path):
    import json
    from aiohttp import web
    from noborders.core.config import PhoneAgentConfig
    from noborders.phone.agent import PhonePeerAgent

    phone_root = tmp_path / "phone_root"
    phone_root.mkdir()
    agent = PhonePeerAgent(
        PhoneAgentConfig(
            device_name="TestPhone",
            state_dir=tmp_path / "phone_state",
            roots=[RootSpec(id="internal", name="Phone", path=phone_root)],
            enable_clipboard_sync=False,
        ),
        prefer_lan=True,
    )

    # 1) _extract_readonly prefers canonical access_policy.readonly over top-level readonly
    assert PhonePeerAgent._extract_readonly({"access_policy": {"readonly": False}, "readonly": True}) is False
    assert PhonePeerAgent._extract_readonly({"peer": {"access_policy": {"readonly": False}}, "readonly": True}) is False
    assert PhonePeerAgent._extract_readonly({"readonly": False}) is False
    assert PhonePeerAgent._extract_readonly({}) is True

    # 2) End-to-end check for pair(), peer_auth_ok, and peer.access_changed RPC notification
    app = web.Application()
    send_access_changed = asyncio.Event()

    async def handle_health(_req: web.Request) -> web.Response:
        return web.json_response({"ok": True, "device_id": "hub_1"})

    async def handle_pair_complete(_req: web.Request) -> web.Response:
        return web.json_response(
            {
                "mac_id": "hub_1",
                "mac_name": "MockHub",
                "auth_token": "tok_1",
                "access_policy": {"readonly": False},
                "readonly": True,  # conflicting legacy top-level field must lose to access_policy.readonly
            }
        )

    async def handle_ws_peer(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        _ = json.loads(await ws.receive_str())
        await ws.send_str(
            json.dumps(
                {
                    "type": "peer_auth_ok",
                    "mac_id": "hub_1",
                    "mac_name": "MockHub",
                    "e2ee": False,
                    "access_policy": {"readonly": True},
                    "readonly": False,  # conflicting legacy field must lose to access_policy.readonly
                }
            )
        )
        await send_access_changed.wait()
        await ws.send_str(
            json.dumps(
                {
                    "type": "notify",
                    "method": "peer.access_changed",
                    "params": {
                        "access_policy": {"readonly": False},
                        "readonly": True,  # conflicting legacy field must lose to access_policy.readonly
                    },
                }
            )
        )
        async for _msg in ws:
            pass
        return ws

    app.router.add_get("/api/health", handle_health)
    app.router.add_post("/api/pair/complete", handle_pair_complete)
    app.router.add_get("/ws/peer", handle_ws_peer)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        saved = await agent.pair(pin="123456", mac_url=base)
        assert saved["readonly"] is False
        assert agent.readonly is False

        await agent.start()
        await asyncio.wait_for(agent.connected_event.wait(), timeout=3.0)
        assert agent.readonly is True

        send_access_changed.set()
        for _ in range(40):
            if agent.readonly is False:
                break
            await asyncio.sleep(0.05)
        assert agent.readonly is False
        assert agent.pairing["readonly"] is False
    finally:
        send_access_changed.set()
        await agent.stop()
        await runner.cleanup()

"""End-to-end integration tests: LAN/Hotspot, Cross-Network Relay, WebDAV Finder Bridge, Clipboard & Security."""

import asyncio
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import aiohttp
import pytest

from noborders.core.config import MacConfig, PhoneAgentConfig, RelayConfig, RootSpec
from noborders.core.discovery import discover_lan_macs
from noborders.mac.server import MacHubServer
from noborders.phone.agent import PhonePeerAgent
from noborders.relay.relay_server import RelayServer


async def _wait_until(pred, timeout: float = 5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Timed out waiting for condition")


@pytest.mark.asyncio
async def test_e2e_lan_hotspot_bidirectional_and_webdav(tmp_path: Path):
    mac_root = tmp_path / "mac_home"
    mac_root.mkdir()
    (mac_root / "mac_note.txt").write_text("hello from mac", encoding="utf-8")

    phone_root = tmp_path / "phone_sdcard"
    phone_root.mkdir()
    (phone_root / "DCIM").mkdir()
    (phone_root / "DCIM" / "caption.txt").write_text("phone photo note", encoding="utf-8")

    mac_cfg = MacConfig(
        host="127.0.0.1",
        port=0,
        tls_port=-1,
        enable_tls=False,
        discovery_port=0,
        webdav_port=0,
        enable_webdav=True,
        enable_bonjour=False,
        enable_clipboard_sync=False,
        device_name="TestMac",
        state_dir=tmp_path / "mac_state",
        roots=[RootSpec(id="home", name="Home", path=mac_root)],
    )
    hub = MacHubServer(mac_cfg)
    await hub.start()

    clip_events: list[dict] = []
    phone_cfg = PhoneAgentConfig(
        device_name="Pixel 9",
        state_dir=tmp_path / "phone_state",
        roots=[RootSpec(id="internal", name="Phone Internal", path=phone_root)],
        enable_clipboard_sync=False,
    )
    agent = PhonePeerAgent(
        phone_cfg,
        prefer_lan=True,
        on_clipboard=lambda entry: clip_events.append(entry),
    )

    try:
        lan_url = f"http://127.0.0.1:{hub.bound_port}"
        pin = hub.get_pairing_payload()["pin"]

        pairing_info = await agent.pair(pin=pin, mac_url=lan_url)
        phone_token = pairing_info["auth_token"]
        phone_id = agent.identity.device_id

        await agent.start()
        await asyncio.wait_for(agent.connected_event.wait(), timeout=5.0)
        assert agent.active_transport == "lan"
        await _wait_until(lambda: phone_id in hub.connected_peers)
        assert hub.connected_peers[phone_id].transport == "lan"
        hub.pair_store.set_peer_readonly(phone_id, False)

        mac_listing = await agent.list_mac("home")
        assert any(e["name"] == "mac_note.txt" for e in mac_listing["entries"])

        async with aiohttp.ClientSession() as session:
            hdrs = {"Authorization": f"Bearer {phone_token}"}

            async with session.put(
                f"{lan_url}/api/mac/fs/text",
                headers=hdrs,
                json={"path": "home/mac_note.txt", "text": "edited from phone!"},
            ) as r:
                assert r.status == 200
            assert (mac_root / "mac_note.txt").read_text(encoding="utf-8") == "edited from phone!"

            async with session.get(
                f"{lan_url}/api/mac/fs/download?path=home/mac_note.txt",
                headers=dict(hdrs, Range="bytes=0-5"),
            ) as r:
                assert r.status == 206
                assert await r.read() == b"edited"

            async with session.get(f"{lan_url}/api/peers/{phone_id}/fs/list?path=internal/DCIM", headers=hdrs) as r:
                assert r.status == 200
                data = await r.json()
                assert data["entries"][0]["name"] == "caption.txt"

            async with session.put(
                f"{lan_url}/api/peers/{phone_id}/fs/text",
                headers=hdrs,
                json={"path": "internal/DCIM/caption.txt", "text": "edited from mac!"},
            ) as r:
                assert r.status == 200
            assert (phone_root / "DCIM" / "caption.txt").read_text(encoding="utf-8") == "edited from mac!"

            (mac_root / "album").mkdir()
            (mac_root / "album" / "track.txt").write_text("audio data", encoding="utf-8")
            async with session.post(
                f"{lan_url}/api/transfer",
                headers=hdrs,
                json={
                    "src_device": "mac",
                    "src_paths": ["home/album"],
                    "dst_device": phone_id,
                    "dst_dir": "internal",
                    "move": False,
                },
            ) as r:
                assert r.status == 200
            assert (phone_root / "album" / "track.txt").read_text(encoding="utf-8") == "audio data"

            async with session.post(
                f"{lan_url}/api/clipboard",
                headers=hdrs,
                json={"text": "https://example.com/shared-link"},
            ) as r:
                assert r.status == 200
            await hub.clipboard.set_clipboard("copied on mac", source_id="mac_admin", source_name="Mac")
            await _wait_until(lambda: any(e.get("text") == "copied on mac" for e in clip_events))
            await agent.push_clipboard("copied on android")
            await _wait_until(lambda: hub.clipboard.latest() and hub.clipboard.latest().text == "copied on android")

            dav_base = f"http://127.0.0.1:{hub.bound_webdav_port}/webdav/{phone_id}"
            async with session.request("OPTIONS", f"{dav_base}/") as r:
                assert r.status == 200
                assert "1" in r.headers.get("DAV", "")
                assert "LOCK" in r.headers.get("Allow", "")

            async with session.request("PROPFIND", f"{dav_base}/internal/", headers={"Depth": "1"}) as r:
                assert r.status == 207
                xml_root = ET.fromstring(await r.read())
                hrefs = [el.text for el in xml_root.findall(".//{DAV:}href")]
                assert any(h.endswith("/internal/DCIM/") for h in hrefs)
                assert xml_root.find(".//{DAV:}quota-available-bytes") is not None

            async with session.get(
                f"{dav_base}/internal/DCIM/caption.txt",
                headers={"Range": "bytes=0-5"},
            ) as r:
                assert r.status == 206
                assert await r.read() == b"edited"

            async with session.request("LOCK", f"{dav_base}/internal/finder_test.txt") as r:
                assert r.status == 200
                lock_tok = r.headers["Lock-Token"]
            async with session.put(f"{dav_base}/internal/finder_test.txt", data=b"finder write") as r:
                assert r.status == 201
            assert (phone_root / "finder_test.txt").read_bytes() == b"finder write"

            async with session.put(f"{dav_base}/internal/._finder_test.txt", data=b"appledouble") as r:
                assert r.status == 201
            assert not (phone_root / "._finder_test.txt").exists()
            async with session.get(f"{dav_base}/internal/._finder_test.txt") as r:
                assert r.status == 200
                assert await r.read() == b"appledouble"

            async with session.request(
                "MOVE",
                f"{dav_base}/internal/finder_test.txt",
                headers={"Destination": f"http://127.0.0.1/webdav/{phone_id}/internal/finder_renamed.txt"},
            ) as r:
                assert r.status == 201
            assert (phone_root / "finder_renamed.txt").read_bytes() == b"finder write"

            async with session.request("UNLOCK", f"{dav_base}/internal/finder_test.txt", headers={"Lock-Token": lock_tok}) as r:
                assert r.status == 204

            # Multi-megabyte pipelined WebDAV PUT + streaming GET + cross-chunk Range
            big_blob = (b"NOBORDERS-STREAM-BLOCK-" * 160_000)[:3_600_000]
            async with session.put(f"{dav_base}/internal/big_video.bin", data=big_blob) as r:
                assert r.status == 201
            assert (phone_root / "big_video.bin").read_bytes() == big_blob

            async with session.get(f"{dav_base}/internal/big_video.bin") as r:
                assert r.status == 200
                assert await r.read() == big_blob

            async with session.get(
                f"{dav_base}/internal/big_video.bin",
                headers={"Range": "bytes=1048000-2200000"},
            ) as r:
                assert r.status == 206
                assert await r.read() == big_blob[1048000 : 2200000 + 1]

            # WebDAV DELETE safely moves deleted items to Trash rather than destroying permanently
            phone_trash = tmp_path / "phone_trash"
            agent.storage.trash_dir = phone_trash
            async with session.delete(f"{dav_base}/internal/finder_renamed.txt") as r:
                assert r.status == 204
            assert not (phone_root / "finder_renamed.txt").exists()
            assert (phone_trash / "finder_renamed.txt").exists()
    finally:
        await agent.stop()
        await hub.stop()


@pytest.mark.asyncio
async def test_e2e_cross_network_relay_and_security_isolation(tmp_path: Path):
    mac_root = tmp_path / "mac_files"
    mac_root.mkdir()
    (mac_root / "remote.txt").write_text("from home mac", encoding="utf-8")

    phone_root = tmp_path / "iphone_files"
    phone_root.mkdir()
    (phone_root / "Docs").mkdir()
    (phone_root / "Docs" / "ticket.txt").write_text("flight 101", encoding="utf-8")

    relay = RelayServer(RelayConfig(host="127.0.0.1", port=0, state_dir=tmp_path / "relay_state"))
    await relay.start()
    relay_url = f"http://127.0.0.1:{relay.bound_port}"

    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=-1,
            enable_tls=False,
            discovery_port=0,
            webdav_port=0,
            enable_webdav=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            relay_url=relay_url,
            public_relay_url=relay_url,
            device_name="HomeMac",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    await hub.start()
    await _wait_until(lambda: hub.relay_client is not None and hub.relay_client.connected)

    agent = PhonePeerAgent(
        PhoneAgentConfig(
            device_name="Remote iPhone",
            state_dir=tmp_path / "phone_state",
            roots=[RootSpec(id="iphone", name="iPhone Share", path=phone_root)],
            enable_clipboard_sync=False,
        ),
        prefer_lan=False,
    )

    try:
        pin = hub.get_pairing_payload()["pin"]
        mac_id = hub.identity.device_id
        paired = await agent.pair(pin=pin, relay_url=relay_url, mac_id=mac_id)
        token = paired["auth_token"]

        await agent.start()
        await asyncio.wait_for(agent.connected_event.wait(), timeout=5.0)
        assert agent.active_transport == "relay"
        await _wait_until(lambda: agent.identity.device_id in hub.connected_peers)
        assert hub.connected_peers[agent.identity.device_id].transport == "relay"
        hub.pair_store.set_peer_readonly(agent.identity.device_id, False)

        mac_dir = await agent.list_mac("home")
        assert any(e["name"] == "remote.txt" for e in mac_dir["entries"])

        async with aiohttp.ClientSession() as session:
            async with session.get(f"{relay_url}/r/{mac_id}/api/local/bootstrap") as r:
                assert r.status == 403

            async with session.get(f"{relay_url}/r/{mac_id}/api/mac/fs/roots") as r:
                assert r.status == 401

            hdrs = {"Authorization": f"Bearer {token}"}
            async with session.get(f"{relay_url}/r/{mac_id}/") as r:
                assert r.status == 200
                html = await r.text()
                assert "NoBorders" in html

            async with session.get(f"{relay_url}/r/{mac_id}/api/mac/fs/download?path=home/remote.txt", headers=hdrs) as r:
                assert r.status == 200
                assert await r.read() == b"from home mac"

            async with session.put(
                f"{relay_url}/r/{mac_id}/api/peers/{agent.identity.device_id}/fs/text",
                headers=hdrs,
                json={"path": "iphone/Docs/ticket.txt", "text": "gate B12 updated"},
            ) as r:
                assert r.status == 200
            assert (phone_root / "Docs" / "ticket.txt").read_text(encoding="utf-8") == "gate B12 updated"

            async with session.ws_connect(f"{relay_url}/r/{mac_id}/ws/client?token={token}") as ws:
                init_msg = json.loads(await ws.receive_str())
                assert init_msg["event"] == "init"
                await session.post(
                    f"{relay_url}/r/{mac_id}/api/clipboard",
                    headers=hdrs,
                    json={"text": "cross-wifi clipboard!"},
                )
                clip_msg = json.loads(await ws.receive_str())
                assert clip_msg["event"] == "clipboard.changed"
                assert clip_msg["data"]["entry"]["text"] == "cross-wifi clipboard!"

            # Forged/unauthenticated mac_register targeting active mac_id is rejected without kicking HomeMac
            from noborders.core.crypto import generate_ecdh_keypair, sign_p256
            import time as _time

            evil_priv, evil_pub = generate_ecdh_keypair()
            async with session.ws_connect(f"{relay_url}/ws/relay") as attacker_ws:
                chal = json.loads(await attacker_ws.receive_str())
                assert chal["type"] == "relay_challenge"
                ts = int(_time.time())
                bad_sig = sign_p256(evil_priv, f"noborders-relay-register-v1:{mac_id}:{chal['nonce']}:{ts}".encode())
                await attacker_ws.send_str(
                    json.dumps(
                        {
                            "type": "mac_register",
                            "device_id": mac_id,
                            "device_name": "EvilFake",
                            "ecdh_public_b64": evil_pub,
                            "ts": ts,
                            "sig_b64": bad_sig,
                        }
                    )
                )
                closed_msg = await attacker_ws.receive(timeout=5.0)
                assert closed_msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
            assert hub.relay_client is not None and hub.relay_client.connected

            # Streaming >2 MB HTTP upload proxied over Relay without hitting memory buffering limit
            relay_blob = (b"RelayStreamChunk!" * 160_000)[:2_500_000]
            rform = aiohttp.FormData()
            rform.add_field("file", relay_blob, filename="relay_streamed.bin")
            async with session.post(f"{relay_url}/r/{mac_id}/api/mac/fs/upload?dir=home", headers=hdrs, data=rform) as r:
                assert r.status == 200
            assert (mac_root / "relay_streamed.bin").read_bytes() == relay_blob
    finally:
        await agent.stop()
        await hub.stop()
        await relay.stop()


@pytest.mark.asyncio
async def test_udp_lan_discovery_beacon(tmp_path: Path):
    mac_root = tmp_path / "mac"
    mac_root.mkdir()
    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=-1,
            enable_tls=False,
            discovery_port=18767,
            enable_webdav=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="BeaconMac",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    await hub.start()
    try:
        found = await asyncio.to_thread(discover_lan_macs, 18767, 0.6)
        for item in found:
            assert item["service"] == "noborders"
    finally:
        await hub.stop()

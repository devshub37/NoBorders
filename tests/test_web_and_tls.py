"""Tests for Web UI endpoints, multipart folder upload, ZIP downloads, QR SVG, QR auto-pairing, APK & local TLS."""

import io
import json
import tarfile
import urllib.parse
import zipfile
from pathlib import Path

import aiohttp
import pytest

from noborders.core.config import MacConfig, PhoneAgentConfig, RootSpec
from noborders.mac.server import MacHubServer
from noborders.phone.agent import PhonePeerAgent


@pytest.mark.asyncio
async def test_web_ui_upload_zip_qr_and_local_tls(tmp_path: Path):
    mac_root = tmp_path / "mac_home"
    mac_root.mkdir()
    phone_root = tmp_path / "phone_root"
    phone_root.mkdir()

    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=0,
            enable_tls=True,
            discovery_port=0,
            webdav_port=0,
            enable_webdav=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="TlsMac",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    await hub.start()
    assert hub.bound_tls_port is not None

    agent = PhonePeerAgent(
        PhoneAgentConfig(
            device_name="PhoneTls",
            state_dir=tmp_path / "phone_state",
            roots=[RootSpec(id="internal", name="Phone", path=phone_root)],
            enable_clipboard_sync=False,
        ),
        prefer_lan=True,
    )

    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        tls_base = f"https://127.0.0.1:{hub.bound_tls_port}"

        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/local/bootstrap") as r:
                assert r.status == 200
                boot = await r.json()
                admin_token = boot["token"]

            hdrs = {"Authorization": f"Bearer {admin_token}"}

            async with session.get(f"{base}/") as r:
                assert r.status == 200
                assert "NoBorders" in await r.text()
            async with session.get(f"{base}/static/app.js") as r:
                assert r.status == 200
            async with session.get(f"{base}/api/pair/qr.svg", headers=hdrs) as r:
                assert r.status == 200
                svg = await r.text()
                assert "<svg" in svg

            async with session.get(f"{tls_base}/api/health", ssl=False) as r:
                assert r.status == 200
                assert (await r.json())["device_name"] == "TlsMac"

            form = aiohttp.FormData()
            form.add_field("file", b"nested content", filename="folderA/nested.txt")
            async with session.post(f"{base}/api/mac/fs/upload?dir=home", headers=hdrs, data=form) as r:
                assert r.status == 200
            assert (mac_root / "folderA" / "nested.txt").read_bytes() == b"nested content"

            async with session.post(
                f"{base}/api/mac/fs/zip",
                headers=hdrs,
                json={"paths": ["home/folderA"]},
            ) as r:
                assert r.status == 200
                zdata = await r.read()
            with zipfile.ZipFile(io.BytesIO(zdata)) as zf:
                assert "folderA/nested.txt" in zf.namelist()

            pin = hub.get_pairing_payload()["pin"]
            await agent.pair(pin=pin, mac_url=base)
            await agent.start()
            await agent.connected_event.wait()

            pform = aiohttp.FormData()
            pform.add_field("file", b"hello phone", filename="uploaded_from_mac.txt")
            async with session.post(
                f"{base}/api/peers/{agent.identity.device_id}/fs/upload?dir=internal",
                headers=hdrs,
                data=pform,
            ) as r:
                assert r.status == 200
            assert (phone_root / "uploaded_from_mac.txt").read_bytes() == b"hello phone"

            async with session.get(f"{base}/api/network/status", headers=hdrs) as r:
                assert r.status == 200
                net = await r.json()
                qr_url = net["pairing"]["qr_url"]
                assert qr_url and "pair_token=" in qr_url

            parsed = urllib.parse.urlparse(qr_url)
            pt = urllib.parse.parse_qs(parsed.query)["pair_token"][0]
            async with session.post(
                f"{base}/api/pair/complete",
                json={"pair_token": pt, "device_name": "Safari Phone", "platform": "ios"},
            ) as r:
                assert r.status == 200
                qr_pair = await r.json()
                assert qr_pair["role"] == "peer"
                browser_peer_id = qr_pair["peer"]["peer_id"]
                browser_token = qr_pair["auth_token"]

            async with session.ws_connect(f"{base.replace('http://', 'ws://')}/ws/peer") as bws:
                await bws.send_str(
                    json.dumps(
                        {
                            "type": "peer_auth",
                            "token": browser_token,
                            "e2ee": False,
                            "device_info": {"platform": "ios", "browser_bridge": True},
                        }
                    )
                )
                ack = json.loads(await bws.receive_str())
                assert ack["type"] == "peer_auth_ok"
                assert browser_peer_id in hub.connected_peers

            async with session.get(f"{base}/setup/termux.sh?pin=123456") as r:
                assert r.status == 200
                sh_text = await r.text()
                assert "noborders.phone.agent" in sh_text and 'PIN="123456"' in sh_text
            async with session.get(f"{base}/setup/noborders.tar.gz") as r:
                assert r.status == 200
                tar_bytes = await r.read()
            with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
                assert "noborders/phone/agent.py" in tf.getnames()

            async with session.get(f"{base}/api/health") as r:
                assert r.status == 200
                assert (await r.json())["apk_available"] is True
            async with session.get(f"{base}/download/NoBorders.apk") as r:
                assert r.status == 200
                apk_head = await r.content.read(4)
                assert apk_head[:2] == b"PK"
    finally:
        await agent.stop()
        await hub.stop()

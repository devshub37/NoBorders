"""Tests for Web UI endpoints, multipart folder upload, ZIP downloads, QR SVG, QR auto-pairing, APK & local TLS."""

import asyncio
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
async def test_web_ui_upload_zip_qr_and_local_tls(tmp_path: Path, monkeypatch):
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
                health_json = await r.json()
                assert health_json["device_name"] == "TlsMac"
                assert health_json["platform"] == hub.identity.platform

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
                json={"pair_token": pt, "device_name": "Safari Phone", "platform": "ios", "client_type": "web"},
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
                names = tf.getnames()
                assert "noborders/phone/agent.py" in names
                assert not any(n.endswith(".apk") or "noborders/mac/app/" in n for n in names)

            # Native Mac app endpoints: Finder settings + live Mac roots update
            async with session.post(
                f"{base}/api/finder/settings",
                headers=hdrs,
                json={"auto_mount_finder": False},
            ) as r:
                assert r.status == 200
                assert (await r.json())["auto_mount_finder"] is False

            extra_dir = tmp_path / "extra_share"
            extra_dir.mkdir()
            (extra_dir / "doc.txt").write_text("shared", encoding="utf-8")
            async with session.post(
                f"{base}/api/mac/roots",
                headers=hdrs,
                json={"action": "add", "path": str(extra_dir), "name": "ExtraShare"},
            ) as r:
                assert r.status == 200
                roots_data = (await r.json())["roots"]
                added = [item for item in roots_data if item["name"] == "ExtraShare"]
                assert len(added) == 1
                added_id = added[0]["root_id"]

            async with session.get(f"{base}/api/mac/fs/list?path={added_id}", headers=hdrs) as r:
                assert r.status == 200
                assert any(e["name"] == "doc.txt" for e in (await r.json())["entries"])

            async with session.post(
                f"{base}/api/mac/roots",
                headers=hdrs,
                json={"action": "remove", "id": added_id},
            ) as r:
                assert r.status == 200
                assert all(item["root_id"] != added_id for item in (await r.json())["roots"])

            if hub._apk_path() is None:
                fake_apk = tmp_path / "NoBorders.apk"
                fake_apk.write_bytes(b"PK\x03\x04dummy-apk")
                monkeypatch.setattr(hub, "_apk_path", lambda: fake_apk)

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


@pytest.mark.asyncio
async def test_finder_auto_open_on_connect_and_reconnect(tmp_path: Path, monkeypatch):
    import subprocess
    import sys

    mac_root = tmp_path / "mac_home"
    mac_root.mkdir()
    phone_root = tmp_path / "phone_root"
    phone_root.mkdir()

    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=-1,
            enable_tls=False,
            discovery_port=0,
            webdav_port=0,
            enable_webdav=True,
            auto_mount_finder=True,
            finder_drives_dir=tmp_path / "drives",
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="FinderMac",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    opened_cmds: list[list[str]] = []
    mounted_paths: set[str] = set()

    def fake_mount(folder_name, webdav_url, mount_point, prev_path):
        mount_point.mkdir(parents=True, exist_ok=True)
        mounted_paths.add(str(mount_point))
        return True, None

    def fake_unmount(mount_point):
        mounted_paths.discard(str(mount_point))

    def fake_is_mounted(mount_point):
        return str(mount_point) in mounted_paths

    def fake_run(cmd, *args, **kwargs):
        if cmd[:3] == ["open", "-a", "Finder"]:
            opened_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(MacHubServer, "_cleanup_stale_finder_mounts_sync", staticmethod(lambda d: None))
    monkeypatch.setattr(MacHubServer, "_mount_webdav_sync", staticmethod(fake_mount))
    monkeypatch.setattr(MacHubServer, "_unmount_path_sync", staticmethod(fake_unmount))
    monkeypatch.setattr(MacHubServer, "_is_path_webdav_mounted_sync", staticmethod(fake_is_mounted))
    monkeypatch.setattr(subprocess, "run", fake_run)

    await hub.start()
    agent = PhonePeerAgent(
        PhoneAgentConfig(
            device_name="Pixel 9",
            state_dir=tmp_path / "phone_state",
            roots=[RootSpec(id="internal", name="Phone", path=phone_root)],
            enable_clipboard_sync=False,
        ),
        prefer_lan=True,
    )

    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        pin = hub.get_pairing_payload()["pin"]
        await agent.pair(pin=pin, mac_url=base)
        await agent.start()
        await agent.connected_event.wait()

        pid = agent.identity.device_id
        for _ in range(40):
            if opened_cmds and pid in hub._finder_opened_once:
                break
            await asyncio.sleep(0.05)
        assert len(opened_cmds) == 1
        assert opened_cmds[0][:3] == ["open", "-a", "Finder"]

        # Unmounting clears opened-once marker so next reconnect opens Finder again
        await hub.unmount_peer_from_finder(pid)
        assert pid not in hub._finder_opened_once

        await hub._auto_mount_peer_task(pid)
        assert len(opened_cmds) == 2
    finally:
        await agent.stop()
        await hub.stop()


@pytest.mark.asyncio
async def test_pinned_tls_readonly_resumable_upload_streaming_and_image_clipboard(tmp_path: Path):
    import base64
    from PIL import Image
    from noborders.core.rpc import stream_remote_file_range, write_remote_file_bytes

    mac_root = tmp_path / "mac_home"
    mac_root.mkdir()
    phone_root = tmp_path / "phone_root"
    phone_root.mkdir()

    # Create a > 6 MB file to exercise 6-way sliding-window multi-chunk transfer
    big_payload = (b"NoBordersSlidingWindow!" * 300_000)[: 6 * 1024 * 1024 + 777]
    (mac_root / "large.bin").write_bytes(big_payload)

    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=0,
            enable_tls=True,
            discovery_port=0,
            webdav_port=-1,
            enable_webdav=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="PinnedHub",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    await hub.start()
    assert hub.bound_tls_port is not None
    assert hub.tls_cert_sha256 and len(hub.tls_cert_sha256) == 64

    agent = PhonePeerAgent(
        PhoneAgentConfig(
            device_name="PinnedPhone",
            state_dir=tmp_path / "phone_state",
            roots=[RootSpec(id="internal", name="Phone", path=phone_root)],
            enable_clipboard_sync=False,
        ),
        prefer_lan=True,
    )

    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        tls_base = f"https://127.0.0.1:{hub.bound_tls_port}"
        pin = hub.get_pairing_payload()["pin"]

        paired = await agent.pair(pin=pin, mac_url=base)
        assert paired["tls_cert_sha256"] == hub.tls_cert_sha256
        assert paired["readonly"] is True

        # Connect strictly over pinned HTTPS/WSS LAN URL
        agent.pairing["lan_urls"] = [tls_base]
        agent._save_pairing(agent.pairing)
        await agent.start()
        await asyncio.wait_for(agent.connected_event.wait(), timeout=5.0)
        assert agent.active_transport == "lan"
        assert agent.rpc is not None

        # Verify wrong cert fingerprint is rejected (MITM protection)
        bad_agent = PhonePeerAgent(
            PhoneAgentConfig(device_name="BadPin", state_dir=tmp_path / "bad_state", roots=[RootSpec(id="i", name="I", path=phone_root)], enable_clipboard_sync=False),
            prefer_lan=True,
        )
        bad_agent.pairing = dict(agent.pairing, tls_cert_sha256="0" * 64, lan_urls=[tls_base])
        async with aiohttp.ClientSession() as probe_sess:
            assert await bad_agent._probe_one_lan(probe_sess, tls_base, None) is None

        # Multi-chunk sliding-window read & write over pinned encrypted WSS RPC
        downloaded = bytearray()
        async for chunk in stream_remote_file_range(agent.rpc, "home/large.bin", 0, len(big_payload) - 1):
            downloaded.extend(chunk)
        assert bytes(downloaded) == big_payload

        # Newly paired devices default to View Only; admin must explicitly allow edits for write-back
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/local/bootstrap") as r:
                admin_token = (await r.json())["token"]
            admin_hdrs = {"Authorization": f"Bearer {admin_token}"}
            peer_hdrs = {"Authorization": f"Bearer {paired['auth_token']}"}
            pid = agent.identity.device_id
            with pytest.raises(Exception):
                await agent.rpc.call("fs.mkdir", {"path": "home/default_ro_blocked"})
            async with session.post(f"{base}/api/peers/{pid}/access", headers=admin_hdrs, json={"readonly": False}) as r:
                assert r.status == 200
            for _ in range(30):
                if not agent.readonly:
                    break
                await asyncio.sleep(0.05)

        write_payload = b"WriteBack!" * 350_000
        await write_remote_file_bytes(agent.rpc, "home/pushed.bin", write_payload)
        assert (mac_root / "pushed.bin").read_bytes() == write_payload

        # Read-only enforcement via /api/peers/{id}/access (admin allowed, peer blocked)
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/local/bootstrap") as r:
                admin_token = (await r.json())["token"]
            admin_hdrs = {"Authorization": f"Bearer {admin_token}"}
            peer_hdrs = {"Authorization": f"Bearer {paired['auth_token']}"}
            pid = agent.identity.device_id

            async with session.post(f"{base}/api/peers/{pid}/access", headers=peer_hdrs, json={"readonly": True}) as r:
                assert r.status == 403

            async with session.post(f"{base}/api/peers/{pid}/access", headers=admin_hdrs, json={"readonly": True}) as r:
                assert r.status == 200
                assert (await r.json())["readonly"] is True

            for _ in range(30):
                if agent.readonly:
                    break
                await asyncio.sleep(0.05)
            assert agent.readonly is True

            # HTTP mutations rejected with 403 while read & zip continue working
            async with session.post(f"{base}/api/mac/fs/mkdir", headers=peer_hdrs, json={"path": "home/ro_blocked"}) as r:
                assert r.status == 403
            async with session.post(f"{base}/api/mac/fs/zip", headers=peer_hdrs, json={"paths": ["home/pushed.bin"]}) as r:
                assert r.status == 200
            # RPC mutation rejected with permission_denied
            with pytest.raises(Exception):
                await agent.rpc.call("fs.mkdir", {"path": "home/ro_rpc_blocked"})

            # Re-enable writes -> works again
            async with session.post(f"{base}/api/peers/{pid}/access", headers=admin_hdrs, json={"readonly": False}) as r:
                assert r.status == 200
            for _ in range(30):
                if not agent.readonly:
                    break
                await asyncio.sleep(0.05)
            await agent.rpc.call("fs.mkdir", {"path": "home/allowed_after_ro"})
            assert (mac_root / "allowed_after_ro").is_dir()

            # Resumable multipart HTTP upload (first half, then start_offset second half)
            resumable_data = b"0123456789ABCDEF" * 1024
            split = 4096
            f1 = aiohttp.FormData()
            f1.add_field("file", resumable_data[:split], filename="resumable.bin")
            async with session.post(f"{base}/api/mac/fs/upload?dir=home", headers=peer_hdrs, data=f1) as r:
                assert r.status == 200
            f2 = aiohttp.FormData()
            f2.add_field("file", resumable_data[split:], filename="resumable.bin")
            async with session.post(f"{base}/api/mac/fs/upload?dir=home&start_offset={split}", headers=peer_hdrs, data=f2) as r:
                assert r.status == 200
            assert (mac_root / "resumable.bin").read_bytes() == resumable_data

            # Image clipboard sync
            img_buf = io.BytesIO()
            Image.new("RGB", (24, 24), color=(125, 78, 45)).save(img_buf, format="PNG")
            img_b64 = base64.b64encode(img_buf.getvalue()).decode("ascii")
            clip_events: list[dict] = []
            agent.on_clipboard = lambda entry: clip_events.append(entry)
            await agent.push_clipboard("[Image 24x24]", kind="image", image_b64=img_b64)
            latest = hub.clipboard.latest()
            assert latest is not None and latest.kind == "image" and latest.image_b64 == img_b64

            async with session.get(f"{base}/api/clipboard", headers=admin_hdrs) as r:
                assert r.status == 200
                clip_json = await r.json()
                assert clip_json["latest"]["kind"] == "image"
                assert clip_json["latest"]["image_b64"] == img_b64
    finally:
        await agent.stop()
        await hub.stop()


@pytest.mark.asyncio
async def test_peer_role_isolation_and_streaming_peer_upload(tmp_path: Path):
    mac_root = tmp_path / "mac_home"
    mac_root.mkdir()
    (mac_root / "host_note.txt").write_text("host data", encoding="utf-8")
    peer_a_root = tmp_path / "peer_a_root"
    peer_a_root.mkdir()
    peer_b_root = tmp_path / "peer_b_root"
    peer_b_root.mkdir()
    (peer_b_root / "secret_b.txt").write_text("private B", encoding="utf-8")

    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=-1,
            enable_tls=False,
            discovery_port=0,
            webdav_port=-1,
            enable_webdav=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="AuthHub",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    await hub.start()

    agent_a = PhonePeerAgent(
        PhoneAgentConfig(
            device_name="PhoneA",
            state_dir=tmp_path / "state_a",
            roots=[RootSpec(id="internal_a", name="PhoneA", path=peer_a_root)],
            enable_clipboard_sync=False,
        ),
        prefer_lan=True,
    )
    agent_b = PhonePeerAgent(
        PhoneAgentConfig(
            device_name="PhoneB",
            state_dir=tmp_path / "state_b",
            roots=[RootSpec(id="internal_b", name="PhoneB", path=peer_b_root)],
            enable_clipboard_sync=False,
        ),
        prefer_lan=True,
    )

    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        pair_a = await agent_a.pair(pin=hub.get_pairing_payload()["pin"], mac_url=base)
        await agent_b.pair(pin=hub.get_pairing_payload()["pin"], mac_url=base)
        await agent_a.start()
        await agent_b.start()
        await asyncio.wait_for(agent_a.connected_event.wait(), timeout=5.0)
        await asyncio.wait_for(agent_b.connected_event.wait(), timeout=5.0)

        pid_a = agent_a.identity.device_id
        pid_b = agent_b.identity.device_id
        hdr_a = {"Authorization": f"Bearer {pair_a['auth_token']}"}

        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/local/bootstrap") as r:
                admin_token = (await r.json())["token"]
            hdr_admin = {"Authorization": f"Bearer {admin_token}"}

            # Peers only see themselves in /api/peers and cannot mint PINs, unlink, or access other peers
            async with session.get(f"{base}/api/peers", headers=hdr_a) as r:
                assert r.status == 200
                listed = [p["peer_id"] for p in (await r.json())["peers"]]
                assert listed == [pid_a]

            async with session.post(f"{base}/api/pair/create", headers=hdr_a) as r:
                assert r.status == 403
            async with session.delete(f"{base}/api/peers/{pid_b}", headers=hdr_a) as r:
                assert r.status == 403
            async with session.get(f"{base}/api/peers/{pid_b}/fs/list?path=internal_b", headers=hdr_a) as r:
                assert r.status == 403
            async with session.post(
                f"{base}/api/transfer",
                headers=hdr_a,
                json={"src_device": pid_b, "src_paths": ["internal_b/secret_b.txt"], "dst_device": pid_a, "dst_dir": "internal_a"},
            ) as r:
                assert r.status == 403

            # Read-only peer cannot push/move files onto host via /api/transfer
            async with session.post(f"{base}/api/peers/{pid_a}/access", headers=hdr_admin, json={"readonly": True}) as r:
                assert r.status == 200
            (peer_a_root / "to_host.txt").write_text("from A", encoding="utf-8")
            async with session.post(
                f"{base}/api/transfer",
                headers=hdr_a,
                json={"src_device": pid_a, "src_paths": ["internal_a/to_host.txt"], "dst_device": "mac", "dst_dir": "home"},
            ) as r:
                assert r.status == 403
            async with session.post(
                f"{base}/api/transfer",
                headers=hdr_a,
                json={"src_device": "mac", "src_paths": ["home/host_note.txt"], "dst_device": pid_a, "dst_dir": "internal_a", "move": True},
            ) as r:
                assert r.status == 403

            # Multi-megabyte streaming upload via handle_peer_fs_upload
            stream_blob = (b"PeerStreamingUpload!" * 150_000)[:2_600_000]
            sform = aiohttp.FormData()
            sform.add_field("file", stream_blob, filename="streamed_to_peer.bin")
            async with session.post(
                f"{base}/api/peers/{pid_a}/fs/upload?dir=internal_a",
                headers=hdr_admin,
                data=sform,
            ) as r:
                assert r.status == 200
            assert (peer_a_root / "streamed_to_peer.bin").read_bytes() == stream_blob
    finally:
        await agent_a.stop()
        await agent_b.stop()
        await hub.stop()


@pytest.mark.asyncio
async def test_access_control_endpoints_dedup_and_clear_offline(tmp_path: Path):
    docs_dir = tmp_path / "docs"
    pics_dir = tmp_path / "pics"
    docs_dir.mkdir()
    pics_dir.mkdir()
    (docs_dir / "ok.txt").write_text("allowed", encoding="utf-8")
    (docs_dir / "hidden.txt").write_text("secret", encoding="utf-8")
    (pics_dir / "photo.txt").write_text("img", encoding="utf-8")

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
            device_name="AclMac",
            state_dir=tmp_path / "mac_state",
            roots=[
                RootSpec(id="docs", name="Docs", path=docs_dir),
                RootSpec(id="pics", name="Pics", path=pics_dir),
            ],
        )
    )
    await hub.start()
    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/local/bootstrap") as r:
                admin_token = (await r.json())["token"]
            hdr_admin = {"Authorization": f"Bearer {admin_token}"}

            # Default policy blocks pics
            async with session.post(
                f"{base}/api/access/default",
                headers=hdr_admin,
                json={"allowed_roots": ["docs"], "allowed_paths": None, "denied_paths": ["docs/hidden.txt"]},
            ) as r:
                assert r.status == 200
                data = await r.json()
                assert data["default_access_policy"]["allowed_roots"] == ["docs"]

            # Pair peer twice with same hardware_id -> deduplicated to 1 peer inheriting default ACL
            pin1 = hub.get_pairing_payload()["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={"pin": pin1, "device_id": "p_first", "device_name": "My Phone", "platform": "android", "hardware_id": "hw_same_123"},
            ) as r:
                assert r.status == 200
                d1 = await r.json()
            pin2 = hub.get_pairing_payload()["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={"pin": pin2, "device_id": "p_second", "device_name": "Android Phone", "platform": "android", "hardware_id": "hw_same_123"},
            ) as r:
                assert r.status == 200
                d2 = await r.json()
            assert d2["peer"]["peer_id"] == d1["peer"]["peer_id"]
            assert len(hub.pair_store.list_peers()) == 1
            peer_id = d2["peer"]["peer_id"]
            hdr_peer = {"Authorization": f"Bearer {d2['auth_token']}"}

            # Peer cannot modify ACLs or clear offline devices
            async with session.post(f"{base}/api/access/default", headers=hdr_peer, json={"allowed_roots": None}) as r:
                assert r.status == 403
            async with session.delete(f"{base}/api/peers/offline", headers=hdr_peer) as r:
                assert r.status == 403

            # Peer only sees docs and cannot read denied hidden.txt or blocked pics
            async with session.get(f"{base}/api/mac/fs/roots", headers=hdr_peer) as r:
                assert r.status == 200
                assert [x["root_id"] for x in (await r.json())["roots"]] == ["docs"]
            async with session.get(f"{base}/api/mac/fs/download?path=docs/ok.txt", headers=hdr_peer) as r:
                assert r.status == 200
                assert await r.read() == b"allowed"
            async with session.get(f"{base}/api/mac/fs/download?path=docs/hidden.txt", headers=hdr_peer) as r:
                assert r.status == 403
            async with session.get(f"{base}/api/mac/fs/download?path=pics/photo.txt", headers=hdr_peer) as r:
                assert r.status == 403

            # Admin updates peer ACL to allow pics too
            async with session.post(
                f"{base}/api/peers/{peer_id}/access",
                headers=hdr_admin,
                json={"allowed_roots": ["docs", "pics"], "denied_paths": []},
            ) as r:
                assert r.status == 200
            async with session.get(f"{base}/api/peers/{peer_id}/access", headers=hdr_admin) as r:
                assert r.status == 200
                assert (await r.json())["access_policy"]["allowed_roots"] == ["docs", "pics"]
            async with session.get(f"{base}/api/mac/fs/download?path=pics/photo.txt", headers=hdr_peer) as r:
                assert r.status == 200
                assert await r.read() == b"img"

            # Clear offline removes disconnected peer
            async with session.delete(f"{base}/api/peers/offline", headers=hdr_admin) as r:
                assert r.status == 200
                assert (await r.json())["removed"] == 1
            assert len(hub.pair_store.list_peers()) == 0
    finally:
        await hub.stop()


@pytest.mark.asyncio
async def test_browser_bridge_enrich_files_changed_ping_and_webdav_timeout(tmp_path: Path):
    mac_root = tmp_path / "mac_home"
    mac_root.mkdir()
    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=-1,
            enable_tls=False,
            discovery_port=0,
            webdav_port=0,
            enable_webdav=True,
            auto_mount_finder=False,
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="BridgeMac",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    await hub.start()
    try:
        base = f"http://127.0.0.1:{hub.bound_port}"
        wd_base = f"http://127.0.0.1:{hub.bound_webdav_port}/webdav"
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/local/bootstrap") as r:
                admin_token = (await r.json())["token"]

            pin = hub.get_pairing_payload()["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={
                    "pin": pin,
                    "device_id": "web_test_android",
                    "device_name": "Linux armv81",
                    "platform": "web",
                    "client_type": "web",
                },
            ) as r:
                assert r.status == 200
                paired = await r.json()
                peer_id = paired["peer"]["peer_id"]
                peer_token = paired["auth_token"]

            async with session.ws_connect(f"{base.replace('http://', 'ws://')}/ws/client?token={admin_token}") as cws:
                _init = json.loads(await cws.receive_str())
                assert _init["event"] == "init"

                async with session.ws_connect(f"{base.replace('http://', 'ws://')}/ws/peer") as bws:
                    await bws.send_str(
                        json.dumps(
                            {
                                "type": "peer_auth",
                                "token": peer_token,
                                "e2ee": False,
                                "device_info": {
                                    "platform": "android",
                                    "device_name": "Android Phone",
                                    "device_model": "Android Web",
                                    "client_type": "web",
                                    "browser_bridge": True,
                                },
                            }
                        )
                    )
                    ack = json.loads(await bws.receive_str())
                    assert ack["type"] == "peer_auth_ok"

                    # enrich_peer upgrades placeholder "Linux armv81"/"web" -> "Android Phone"/"android"
                    p = hub.pair_store.get_peer(peer_id)
                    assert p is not None
                    assert p.name == "Android Phone"
                    assert p.platform == "android"

                    # peer.enrich must NOT clobber a custom user-chosen name
                    assert hub.pair_store.enrich_peer(peer_id, name="My Vivo") is True
                    assert hub.pair_store.enrich_peer(peer_id, name="Android Phone") is False
                    assert hub.pair_store.get_peer(peer_id).name == "My Vivo"

                    # peer.ping RPC returns ok
                    await bws.send_str(json.dumps({"type": "req", "id": "p1", "method": "peer.ping", "params": {}}))
                    pong = json.loads(await bws.receive_str())
                    assert pong["type"] == "res" and pong["id"] == "p1" and pong["result"]["ok"] is True

                    # Seed WebDAV stat cache, then verify peer.files_changed invalidates it and notifies client WS
                    hub.webdav_bridge._cache_stat(peer_id, "shared", {"name": "shared", "is_dir": True})
                    assert hub.webdav_bridge._get_cached_stat(peer_id, "shared") is not None
                    await bws.send_str(json.dumps({"type": "notify", "method": "peer.files_changed", "params": {}}))

                    got_event = False
                    for _ in range(10):
                        ev = json.loads(await asyncio.wait_for(cws.receive_str(), timeout=3.0))
                        if ev.get("event") == "peer.files_changed" and ev.get("data", {}).get("peer_id") == peer_id:
                            got_event = True
                            break
                    assert got_event is True
                    assert hub.webdav_bridge._get_cached_stat(peer_id, "shared") is None

                    # Simulate frozen browser tab timing out on WebDAV PROPFIND (fast 504 with clear message)
                    async def _fake_call(method, params, timeout=45.0):
                        assert timeout == 10.0
                        raise TimeoutError("tab asleep")

                    orig_call = hub.connected_peers[peer_id].rpc.call
                    hub.connected_peers[peer_id].rpc.call = _fake_call
                    try:
                        async with session.request("PROPFIND", f"{wd_base}/{peer_id}/", headers={"Depth": "1"}) as r:
                            assert r.status == 504
                            body = await r.text()
                            assert "Browser tab is paused or asleep" in body
                    finally:
                        hub.connected_peers[peer_id].rpc.call = orig_call

                    # Also confirm WebDAV fs.list works once peer responds
                    hub.webdav_bridge._stat_cache.clear()
                    # stat cache miss triggers fs.stat then fs.list; serve both
                    async def _serve_stat_and_list():
                        for _ in range(2):
                            req = json.loads(await bws.receive_str())
                            if req["method"] == "fs.stat":
                                await bws.send_str(
                                    json.dumps(
                                        {
                                            "type": "res",
                                            "id": req["id"],
                                            "result": {"name": "shared", "path": "shared", "is_dir": True, "mtime": 1700000000},
                                        }
                                    )
                                )
                            elif req["method"] == "fs.list":
                                await bws.send_str(
                                    json.dumps(
                                        {
                                            "type": "res",
                                            "id": req["id"],
                                            "result": {
                                                "path": "shared",
                                                "name": "shared",
                                                "entries": [
                                                    {
                                                        "name": "photo.jpg",
                                                        "path": "shared/photo.jpg",
                                                        "is_dir": False,
                                                        "size": 5,
                                                        "mtime": 1700000000,
                                                        "mime": "image/jpeg",
                                                    }
                                                ],
                                            },
                                        }
                                    )
                                )

                    srv_task = asyncio.create_task(_serve_stat_and_list())
                    async with session.request("PROPFIND", f"{wd_base}/{peer_id}/shared/", headers={"Depth": "1"}) as r:
                        assert r.status == 207
                        xml_body = await r.text()
                        assert "photo.jpg" in xml_body
                    await srv_task
    finally:
        await hub.stop()


@pytest.mark.asyncio
async def test_manual_mount_unmounts_on_disconnect_and_cleans_stale_on_start(tmp_path: Path, monkeypatch):
    import sys

    mac_root = tmp_path / "mac_home"
    mac_root.mkdir()
    cleanup_calls: list[Path] = []
    unmounted: list[Path] = []
    scheduled: list[str] = []

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        MacHubServer,
        "_cleanup_stale_finder_mounts_sync",
        staticmethod(lambda d: cleanup_calls.append(d)),
    )
    monkeypatch.setattr(
        MacHubServer,
        "_mount_webdav_sync",
        staticmethod(lambda name, url, mnt, prev: (True, None)),
    )
    monkeypatch.setattr(
        MacHubServer,
        "_unmount_path_sync",
        staticmethod(lambda mnt: unmounted.append(mnt)),
    )

    hub = MacHubServer(
        MacConfig(
            host="127.0.0.1",
            port=0,
            tls_port=-1,
            enable_tls=False,
            discovery_port=0,
            webdav_port=0,
            enable_webdav=True,
            auto_mount_finder=False,
            finder_drives_dir=tmp_path / "drives",
            enable_bonjour=False,
            enable_clipboard_sync=False,
            device_name="ManualMountMac",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    await hub.start()
    try:
        # Stale mount cleanup runs at startup even when auto_mount_finder=False
        assert cleanup_calls == [tmp_path / "drives"]

        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            pin = hub.get_pairing_payload()["pin"]
            async with session.post(
                f"{base}/api/pair/complete",
                json={"pin": pin, "device_id": "web_manual_1", "device_name": "Android Phone", "platform": "android", "client_type": "web"},
            ) as r:
                assert r.status == 200
                paired = await r.json()
                peer_id = paired["peer"]["peer_id"]
                peer_token = paired["auth_token"]

            orig_sched = hub._schedule_finder_unmount
            monkeypatch.setattr(hub, "_schedule_finder_unmount", lambda pid: (scheduled.append(pid), orig_sched(pid))[1])

            async with session.ws_connect(f"{base.replace('http://', 'ws://')}/ws/peer") as bws:
                await bws.send_str(
                    json.dumps(
                        {
                            "type": "peer_auth",
                            "token": peer_token,
                            "e2ee": False,
                            "device_info": {"platform": "android", "device_name": "Android Phone", "client_type": "web", "browser_bridge": True},
                        }
                    )
                )
                ack = json.loads(await bws.receive_str())
                assert ack["type"] == "peer_auth_ok"
                await hub.mount_peer_in_finder(peer_id, open_window=False)
                assert peer_id in hub._mounted_finder_paths

            # After WS closes, manual mount must schedule unmount even with auto_mount_finder=False
            for _ in range(40):
                if peer_id in scheduled:
                    break
                await asyncio.sleep(0.05)
            assert peer_id in scheduled
    finally:
        await hub.stop()
    assert unmounted


@pytest.mark.asyncio
async def test_peer_auth_ok_refreshes_access_and_pushes_concurrent_change(tmp_path: Path):
    """Verify peer_auth_ok uses fresh access policy and pushes concurrent updates without dropping them."""
    from noborders.core.rpc import RpcPeer

    mac_root = tmp_path / "mac"
    mac_root.mkdir()
    hub = MacHubServer(
        MacConfig(
            state_dir=tmp_path / "state",
            host="127.0.0.1",
            port=0,
            webdav_port=0,
            enable_tls=False,
            enable_webdav=False,
            enable_bonjour=False,
            roots=[RootSpec(id="home", name="Home", path=mac_root, readonly=False)],
        )
    )
    await hub.start()
    try:
        ch = hub.pair_store.create_pairing_challenge(ttl_seconds=120)
        peer, _ = hub.pair_store.complete_pairing(
            pin=ch.pin,
            peer_id="peer_race_1",
            peer_name="Race Test",
            peer_platform="windows",
            client_type="web",
        )
        assert peer.readonly is True

        # Static asset served via aiohttp FileResponse must carry JS Content-Type (fixes Windows nosniff)
        base = f"http://127.0.0.1:{hub.bound_port}"
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/static/app.js") as r:
                assert r.status == 200
                assert r.headers.get("X-Content-Type-Options") == "nosniff"
                assert "javascript" in r.headers.get("Content-Type", "").lower()

        # Case 1: Stale ack_payload built when readonly=True, access flipped to False before send_ack
        stale_ack = {"type": "peer_auth_ok", "peer_id": peer.peer_id, "readonly": True}
        sent_frames: list[dict] = []

        async def _send_raw(raw: str) -> None:
            sent_frames.append(json.loads(raw))

        async def _send_ack_with_concurrent_flip(raw: str) -> None:
            sent_frames.append(json.loads(raw))
            # Simulate POST /api/peers/{id}/access landing during the await send_ack() window
            hub.pair_store.set_peer_access(peer.peer_id, readonly=True)

        hub.pair_store.set_peer_access(peer.peer_id, readonly=False)
        rpc = RpcPeer(_send_raw, e2ee_key=None, peer_id=peer.peer_id)
        await hub._activate_peer_connection(
            peer,
            rpc,
            transport="relay",
            ack_payload=stale_ack,
            send_ack=_send_ack_with_concurrent_flip,
        )

        # First frame MUST be peer_auth_ok with refreshed readonly=False and canonical access_policy
        assert sent_frames[0]["type"] == "peer_auth_ok"
        assert sent_frames[0]["readonly"] is False
        assert sent_frames[0]["access_policy"]["readonly"] is False
        # Concurrent flip during send_ack MUST be pushed immediately as peer.access_changed
        assert len(sent_frames) >= 2
        assert sent_frames[1]["type"] == "notify"
        assert sent_frames[1]["method"] == "peer.access_changed"
        assert sent_frames[1]["params"]["readonly"] is True
        assert sent_frames[1]["params"]["access_policy"]["readonly"] is True
    finally:
        await hub.stop()


@pytest.mark.asyncio
async def test_relay_client_buffers_early_browser_ws_frames_and_early_close(tmp_path: Path):
    """Verify RelayTunnelClient delivers frames arriving before loopback ws_connect finishes."""
    from noborders.core.identity import DeviceIdentity
    from noborders.hub.relay_client import RelayTunnelClient

    received: list[str] = []
    closed_flag = asyncio.Event()
    connect_gate = asyncio.Event()
    sent_events: list[dict] = []

    class _FakeWs:
        def __init__(self) -> None:
            self.closed = False

        async def send_str(self, data: str) -> None:
            received.append(data)

        async def close(self) -> None:
            self.closed = True
            closed_flag.set()

        def __aiter__(self):
            return self

        async def __anext__(self):
            await closed_flag.wait()
            raise StopAsyncIteration

    fake_ws_list: list[_FakeWs] = []

    class _FakeSession:
        async def ws_connect(self, *_a, **_kw):
            await connect_gate.wait()
            ws = _FakeWs()
            fake_ws_list.append(ws)
            return ws

    ident = DeviceIdentity.load_or_create(tmp_path, "RelayMac", "macos")
    client = RelayTunnelClient(
        relay_url="http://127.0.0.1:1",
        identity=ident,
        local_http_port=8765,
        internal_relay_secret="sec",
        on_peer_session_open=lambda *_: None,
        on_peer_session_frame=lambda *_: None,
        on_peer_session_close=lambda *_: None,
        on_pair_code_request=lambda *_: {},
    )

    async def _fake_send_json(payload: dict) -> None:
        sent_events.append(payload)

    client._send_json = _fake_send_json  # type: ignore[method-assign]
    sess = _FakeSession()

    # Case 1: peer_auth frame arrives before ws_connect() finishes
    await client._handle_message(sess, {"type": "browser_ws_open", "session_id": "s1", "path": "/ws/peer"})
    await client._handle_message(sess, {"type": "browser_ws_frame", "session_id": "s1", "payload": '{"type":"peer_auth"}'})
    await asyncio.sleep(0)
    connect_gate.set()
    for _ in range(20):
        if received:
            break
        await asyncio.sleep(0.01)
    assert received == ['{"type":"peer_auth"}']
    assert "s1" in client._browser_ws_tasks
    assert "s1" not in client._browser_ws_pending
    await client._handle_message(sess, {"type": "browser_ws_close", "session_id": "s1"})
    await asyncio.sleep(0.01)
    assert "s1" not in client._browser_ws_tasks

    # Case 2: browser_ws_close arrives before ws_connect() finishes -> closes cleanly without registering
    connect_gate.clear()
    await client._handle_message(sess, {"type": "browser_ws_open", "session_id": "s2", "path": "/ws/peer"})
    await client._handle_message(sess, {"type": "browser_ws_frame", "session_id": "s2", "payload": "early"})
    await client._handle_message(sess, {"type": "browser_ws_close", "session_id": "s2"})
    await asyncio.sleep(0)
    connect_gate.set()
    await asyncio.sleep(0.02)
    assert "s2" not in client._browser_ws_tasks
    assert "s2" not in client._browser_ws_pending
    assert fake_ws_list[-1].closed is True
    assert received == ['{"type":"peer_auth"}']

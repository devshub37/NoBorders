"""Cross-environment black-box E2E tests across Android, iOS, Windows, and macOS web profiles."""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import sys
import time
import urllib.parse
import wave
import zipfile
from pathlib import Path

import aiohttp
from PIL import Image
import pytest

from noborders.core.config import MacConfig, PhoneAgentConfig, RelayConfig, RootSpec
from noborders.mac.server import MacHubServer
from noborders.phone.agent import PhonePeerAgent
from noborders.relay.relay_server import RelayServer

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from browser_harness import (  # noqa: E402
    PROFILES,
    REPO_ROOT,
    open_env_page,
    serve_website_with_404,
)


def _write_sample_wav(path: Path, seconds: float = 0.4, rate: int = 8000) -> None:
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * frames)


def _write_sample_png(path: Path) -> None:
    img = Image.new("RGB", (48, 48), color=(125, 78, 45))
    img.save(path, format="PNG")


def _write_sample_zip(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("hello.txt", "inside zip\n")
        zf.writestr("nested/data.json", '{"ok": true}\n')


def _seed_sample_files(root: Path, include_video: bool = True) -> None:
    docs = root / "Docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "notes.txt").write_text("Initial note content\nLine 2\n", encoding="utf-8")
    (docs / "table.csv").write_text("name,platform\nalice,android\nbob,ios\n", encoding="utf-8")
    _write_sample_png(docs / "photo.png")
    _write_sample_zip(docs / "bundle.zip")

    media = root / "Media"
    media.mkdir(parents=True, exist_ok=True)
    _write_sample_wav(media / "chime.wav")
    if include_video:
        sample_mp4 = REPO_ROOT / "website" / "assets" / "noborders-tutorial.mp4"
        if sample_mp4.is_file():
            shutil.copyfile(sample_mp4, media / "clip.mp4")


async def _wait_until(pred, timeout: float = 6.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Timed out waiting for condition")


@contextlib.asynccontextmanager
async def _start_hub_and_optional_relay(
    tmp_path: Path,
    with_relay: bool = False,
    with_peer: bool = False,
    with_fake_apk: bool = False,
):
    mac_root = tmp_path / "mac_home"
    mac_root.mkdir(parents=True, exist_ok=True)
    _seed_sample_files(mac_root, include_video=True)

    phone_root = tmp_path / "phone_home"
    phone_root.mkdir(parents=True, exist_ok=True)
    _seed_sample_files(phone_root, include_video=False)

    relay: RelayServer | None = None
    relay_url = ""
    if with_relay:
        relay = RelayServer(
            RelayConfig(host="127.0.0.1", port=0, state_dir=tmp_path / "relay_state")
        )
        await relay.start()
        relay_url = f"http://127.0.0.1:{relay.bound_port}"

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
            relay_url=relay_url or None,
            public_relay_url=relay_url or None,
            device_name="TestHostHub",
            state_dir=tmp_path / "mac_state",
            roots=[RootSpec(id="home", name="Home", path=mac_root)],
        )
    )
    if with_fake_apk:
        fake_apk = tmp_path / "NoBorders.apk"
        fake_apk.write_bytes(b"PK\x03\x04dummy-apk")
        hub._apk_path = lambda: fake_apk  # type: ignore[method-assign]

    await hub.start()
    if with_relay:
        await _wait_until(lambda: hub.relay_client is not None and hub.relay_client.connected)

    agent: PhonePeerAgent | None = None
    if with_peer:
        agent = PhonePeerAgent(
            PhoneAgentConfig(
                device_name="LinkedPixel",
                state_dir=tmp_path / "phone_state",
                roots=[RootSpec(id="internal", name="Phone", path=phone_root)],
                enable_clipboard_sync=False,
            ),
            prefer_lan=True,
        )
        pin = hub.get_pairing_payload()["pin"]
        await agent.pair(pin=pin, mac_url=f"http://127.0.0.1:{hub.bound_port}")
        await agent.start()
        await asyncio.wait_for(agent.connected_event.wait(), timeout=5.0)
        await _wait_until(lambda: agent.identity.device_id in hub.connected_peers)
        hub.pair_store.set_peer_readonly(agent.identity.device_id, False)

    try:
        yield {
            "hub": hub,
            "relay": relay,
            "agent": agent,
            "mac_root": mac_root,
            "phone_root": phone_root,
            "hub_url": f"http://127.0.0.1:{hub.bound_port}",
            "relay_url": relay_url,
            "relay_web_url": f"{relay_url}/r/{hub.identity.device_id}/" if relay else "",
        }
    finally:
        if agent is not None:
            await agent.stop()
        await hub.stop()
        if relay is not None:
            await relay.stop()


# ---------------------------------------------------------------------------
# 1. Host Admin Web App (Windows & macOS Desktop Loopback)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile_key",
    ["windows_desktop", "windows_desktop_large", "macos_desktop", "macos_safari"],
)
async def test_host_admin_workspace_all_flows(tmp_path: Path, profile_key: str) -> None:
    """Exercise Host Admin workspace across Windows & macOS desktop viewports."""
    async with _start_hub_and_optional_relay(tmp_path, with_peer=False) as env:
        hub: MacHubServer = env["hub"]
        hub_url: str = env["hub_url"]
        phone_root: Path = env["phone_root"]

        async with open_env_page(f"{hub_url}/", profile_key) as page:
            # Wait for loopback auto-bootstrap & onboarding card when idle
            await page.wait_until("document.getElementById('onboardPinValue') !== null")
            await page.wait_until("document.documentElement.getAttribute('data-launch-state') === 'complete'")
            brand_state = await page.eval(
                """(() => {
                    const ov = document.getElementById('nbLaunchOverlay');
                    const title = document.querySelector('#btnBrandHome .brand-title');
                    const mac = document.getElementById('macNameLabel');
                    return {
                        overlayComplete: ov ? ov.classList.contains('is-complete') : false,
                        overlayDisplay: ov ? getComputedStyle(ov).display : '',
                        brandTitle: title ? title.textContent.trim() : '',
                        macLabel: mac ? mac.textContent.trim() : '',
                    };
                })()"""
            )
            assert brand_state["overlayComplete"] is True and brand_state["overlayDisplay"] == "none", brand_state
            assert brand_state["brandTitle"] == "NoBorders", brand_state
            assert brand_state["macLabel"].startswith("TestHostHub"), brand_state
            await page.assert_clean("admin_idle_onboarding")
            pin_text = await page.eval("document.getElementById('onboardPinValue').textContent.trim()")
            assert len(pin_text.replace(" ", "")) == 6

            # Quick Guide & Connect modals
            await page.click("#btnOpenGuide")
            await page.wait_until("!document.getElementById('guideModal').classList.contains('hidden')")
            await page.wait_settled()
            await page.assert_clean("guide_modal")
            await page.click("#btnCloseGuide")
            await page.wait_settled()

            await page.click("#btnOpenPair")
            await page.wait_until("!document.getElementById('pairOverlay').classList.contains('hidden')")
            await page.wait_settled()
            await page.assert_clean("pair_modal_admin")
            await page.click("#btnClosePairModal")
            await page.wait_settled()

            # Pair a live PhonePeerAgent while Admin UI is open
            agent = PhonePeerAgent(
                PhoneAgentConfig(
                    device_name="LinkedPixel",
                    state_dir=tmp_path / "phone_live_state",
                    roots=[RootSpec(id="internal", name="Phone", path=phone_root)],
                    enable_clipboard_sync=False,
                ),
                prefer_lan=True,
            )
            try:
                await agent.pair(pin=hub.get_pairing_payload()["pin"], mac_url=hub_url)
                await agent.start()
                await asyncio.wait_for(agent.connected_event.wait(), timeout=5.0)
                await _wait_until(lambda: agent.identity.device_id in hub.connected_peers)

                # Admin sees peer in Phone pane
                await page.wait_until(
                    "document.querySelectorAll('#listPhone .file-row').length >= 1"
                )
                await page.assert_clean("admin_with_linked_phone")

                # Access control popover (#accessModal)
                await page.click("#btnPeerAccess")
                await page.wait_until("!document.getElementById('accessModal').classList.contains('hidden')")
                await page.wait_settled()
                await page.assert_clean("access_popover")
                await page.click("#btnAccessFull")
                await page.click("#btnCloseAccessModal")
                await page.wait_settled()

                # Open Phone -> Docs on Phone pane, exercise search + typo suggestion + clear
                await page.click("#listPhone .file-row")
                await page.wait_until(
                    "document.querySelectorAll('#crumbPhone .crumb').length >= 2"
                )
                await page.eval(
                    """(() => {
                        const row = Array.from(document.querySelectorAll('#listPhone .file-row'))
                            .find(r => r.querySelector('.file-name')?.textContent === 'Docs');
                        row.click();
                    })()"""
                )
                await page.wait_until(
                    "Array.from(document.querySelectorAll('#listPhone .file-name')).some(el => el.textContent === 'notes.txt')"
                )
                await page.assert_clean("admin_phone_docs")

                # Search with typo -> Did you mean chip -> Clear search
                await page.set_input("#searchPhone", "notse")
                await page.wait_until(
                    "document.querySelector('#listPhone .state-card') !== null"
                )
                await page.assert_clean("admin_search_typo")
                await page.click("#clearSearchPhone")
                await page.wait_until(
                    "Array.from(document.querySelectorAll('#listPhone .file-name')).some(el => el.textContent === 'notes.txt')"
                )

                # Grid / List toggle
                await page.click("#phoneBtnViewMode")
                assert await page.eval("document.getElementById('listPhone').classList.contains('is-grid')") is True
                await page.assert_clean("admin_grid_mode")
                await page.click("#phoneBtnViewMode")
                assert await page.eval("document.getElementById('listPhone').classList.contains('is-grid')") is False

                # + Add -> New Folder & New Note -> Editor save
                await page.click("#phoneBtnAdd")
                await page.wait_until("!document.getElementById('phoneAddMenu').classList.contains('hidden')")
                await page.assert_clean("admin_add_menu")
                page.queue_dialog(accept=True, prompt_text="CreatedFolder")
                await page.click("#phoneBtnMkdir")
                await _wait_until(lambda: (phone_root / "Docs" / "CreatedFolder").is_dir())

                await page.click("#phoneBtnAdd")
                page.queue_dialog(accept=True, prompt_text="todo.txt")
                await page.click("#phoneBtnNewFile")
                await page.wait_until("!document.getElementById('editorModal').classList.contains('hidden')")
                await page.wait_settled()
                await page.assert_clean("admin_editor_modal")
                await page.set_input("#editorTextarea", "Updated via Windows Desktop Admin")
                await page.click("#btnSaveEditor")
                await _wait_until(
                    lambda: (phone_root / "Docs" / "todo.txt").read_text(encoding="utf-8")
                    == "Updated via Windows Desktop Admin"
                )
                await page.click("#btnCloseEditor")
                await page.wait_settled()

                # Preview CSV table, PNG image & prev/next
                await page.eval(
                    """(() => {
                        const rows = Array.from(document.querySelectorAll('#listPhone .file-row'));
                        const csv = rows.find(r => r.querySelector('.file-name')?.textContent === 'table.csv');
                        csv.querySelector('.more-btn').click();
                    })()"""
                )
                await page.wait_until("document.querySelector('.nb-menu-floating') !== null")
                await page.click('.nb-menu-floating [role="menuitem"]')  # Preview
                await page.wait_until(
                    "document.querySelector('#previewModal:not(.hidden) .preview-table') !== null"
                )
                await page.wait_settled()
                await page.assert_clean("admin_preview_csv")
                await page.click("#btnPreviewNext")
                await page.wait_until(
                    "document.getElementById('previewTitle').textContent !== 'table.csv'"
                )
                await page.click("#btnClosePreview")
                await page.wait_settled()

                # Multi-select bar (#selActionsPhone)
                await page.eval(
                    """(() => {
                        const chk = document.querySelector('#listPhone .file-row input[type="checkbox"]');
                        chk.click();
                    })()"""
                )
                await page.wait_until("!document.getElementById('selActionsPhone').classList.contains('hidden')")
                await page.assert_clean("admin_selection_bar")
                await page.click("#phoneSelClear")

                # Media Player side drawer: navigate Phone pane to Media, open drawer, sync folder, test resize <=900px
                await page.click("#crumbPhone .crumb-back")  # Back to internal root
                await page.wait_until(
                    "Array.from(document.querySelectorAll('#listPhone .file-name')).some(el => el.textContent === 'Media')"
                )
                await page.eval(
                    """(() => {
                        const row = Array.from(document.querySelectorAll('#listPhone .file-row'))
                            .find(r => r.querySelector('.file-name')?.textContent === 'Media');
                        row.click();
                    })()"""
                )
                await page.wait_until(
                    "Array.from(document.querySelectorAll('#listPhone .file-name')).some(el => el.textContent === 'chime.wav')"
                )
                await page.click("#btnOpenMediaPlayer")
                await page.wait_until("document.getElementById('workspace').classList.contains('with-player')")
                await page.wait_settled()
                await page.assert_clean("admin_media_drawer")
                await page.click(".media-queue-item")
                await page.wait_until("document.querySelector('#mediaDrawerStage .nbp-root') !== null")

                # Resize down to <=900px while Media Player drawer is open and verify clean layout
                await page.resize(780, 844, mobile=True)
                await page.assert_clean("admin_media_drawer_resized_mobile")
                await page.resize(PROFILES[profile_key].width, PROFILES[profile_key].height, mobile=False)
                await page.click("#btnCloseMediaDrawer")

                # Clipboard drawer
                await page.click("#btnOpenClipboard")
                await page.wait_until("document.getElementById('workspace').classList.contains('with-clipboard')")
                await page.wait_settled()
                await page.set_input("#clipInput", "Clip from Windows Admin")
                await page.click("#btnSendClip")
                await page.wait_until(
                    "document.getElementById('clipHistory').textContent.includes('Clip from Windows Admin')"
                )
                await page.assert_clean("admin_clipboard_drawer")
                await page.click("#btnCloseClip")

                # Settings modal
                await page.click("#btnOpenSettings")
                await page.wait_until("!document.getElementById('settingsModal').classList.contains('hidden')")
                await page.wait_settled()
                await page.assert_clean("admin_settings_modal")
                await page.click("#btnCloseSettings")
                await page.wait_settled()

                # Standalone media player (/static/player.html)
                async with open_env_page(f"{hub_url}/static/player.html?browse=1", profile_key) as ppage:
                    await ppage.wait_until("document.querySelector('.nbp-root') !== null")
                    await ppage.assert_clean("admin_standalone_player")
            finally:
                await agent.stop()


# ---------------------------------------------------------------------------
# 2. Remote Peer Web App via Relay /r/<mac_id>/ (Android, iOS, iPad, Windows, macOS)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile_key",
    [
        "android_phone",
        "android_phone_large",
        "ios_safari",
        "ios_ipad",
        "windows_desktop",
        "macos_desktop",
        "macos_safari",
    ],
)
async def test_remote_peer_relay_workspace_flows(tmp_path: Path, profile_key: str) -> None:
    """Exercise Remote Peer flows through live Relay /r/<mac_id>/ across Android, iOS, iPad, Windows, and macOS."""
    async with _start_hub_and_optional_relay(
        tmp_path, with_relay=True, with_peer=False, with_fake_apk=True
    ) as env:
        hub: MacHubServer = env["hub"]
        mac_root: Path = env["mac_root"]
        relay_web_url: str = env["relay_web_url"]
        prof = PROFILES[profile_key]

        async with open_env_page(relay_web_url, profile_key) as page:
            # Verify Relay API_BASE & unpaired modal opens cleanly
            await page.wait_until("!document.getElementById('pairOverlay').classList.contains('hidden')")
            await page.wait_settled()
            api_base = await page.eval(
                "location.pathname.match(/^(\\/r\\/[^/]+)/)?.[1] || ''"
            )
            assert api_base == f"/r/{hub.identity.device_id}"

            # Platform-specific APK banner visibility
            apk_hidden = await page.eval(
                "document.getElementById('unpairedApkBanner').classList.contains('hidden')"
            )
            if prof.platform_group == "android":
                assert apk_hidden is False, "Expected Android unpaired APK banner visible"
            else:
                assert apk_hidden is True, f"Expected APK banner hidden for {profile_key}"

            await page.assert_clean("peer_unpaired_modal")

            # Dismiss #pairOverlay via close button -> user MUST NOT be stranded on a blank screen
            await page.click("#btnClosePairModal")
            await page.wait_until("document.getElementById('pairOverlay').classList.contains('hidden')")
            await page.wait_settled()
            unpaired_surface = await page.eval(
                """(() => {
                    const ws = document.getElementById('workspace');
                    const panes = Array.from(ws.querySelectorAll('.pane, .mobile-share-pane, .clipboard-panel'));
                    const visiblePane = panes.find(p => getComputedStyle(p).display !== 'none');
                    const renderedText = visiblePane ? (visiblePane.innerText || '').trim() : '';
                    const visibleAction = visiblePane
                        ? Array.from(visiblePane.querySelectorAll('button, a')).some(el => el.offsetParent !== null)
                        : false;
                    const activeTab = document.querySelector('.m-tab.active');
                    const activeTabVisible = !activeTab || getComputedStyle(activeTab).display !== 'none';
                    return {
                        visiblePaneId: visiblePane ? visiblePane.id : null,
                        visibleTextLen: renderedText.length,
                        hasConnectCta: Boolean(visiblePane && visibleAction && renderedText.length > 0),
                        activeTabVisible,
                    };
                })()"""
            )
            assert unpaired_surface["visiblePaneId"] is not None, (
                f"Blank workspace after dismissing pair modal on {profile_key}: {unpaired_surface}"
            )
            assert unpaired_surface["hasConnectCta"] is True, (
                f"No actionable connect UI after dismissing pair modal on {profile_key}: {unpaired_surface}"
            )
            assert unpaired_surface["activeTabVisible"] is True, (
                f"Hidden mobile tab remained active after dismissing pair modal on {profile_key}: {unpaired_surface}"
            )
            await page.assert_clean("peer_unpaired_dismissed")

            # Re-open connect modal and pair with 6-digit PIN
            if prof.width <= 900:
                await page.click("#mTabConnect")
            else:
                await page.click("#btnOpenPair")
            await page.wait_until("!document.getElementById('pairOverlay').classList.contains('hidden')")
            await page.wait_settled()

            pin = hub.get_pairing_payload()["pin"]
            await page.set_input("#inputPairPin", pin)
            await page.set_input("#inputDeviceName", f"Browser-{profile_key}")
            await page.click("#btnPairSubmit")

            await page.wait_until(
                "document.getElementById('workspace').classList.contains('role-peer')"
                " && document.getElementById('workspace').classList.contains('peer-view-home')"
                " && document.getElementById('btnViewHostStorage').offsetParent !== null"
            )
            # Folder option must be removed completely; 1-line description explains Share Files + viewing on host
            assert await page.eval("document.getElementById('btnSharePhoneFolder')") is None
            assert await page.eval("document.getElementById('inputSharePhoneDir')") is None
            how_to = await page.eval("document.getElementById('shareHowToLine')?.textContent || ''")
            assert "Share Files" in how_to and "Phone" in how_to and "Shared" in how_to, f"Unexpected how-to line: {how_to!r}"
            await page.assert_clean("peer_connected_home")

            # Click View Storage -> transitions cleanly to #paneMac storage browser with Back button
            await page.click("#btnViewHostStorage")
            await page.wait_until(
                "document.getElementById('workspace').classList.contains('peer-view-storage')"
                " && document.querySelectorAll('#listMac .file-row').length >= 1"
                " && document.getElementById('btnBackToPeerHome').offsetParent !== null"
            )
            await page.assert_clean("peer_paired_home")

            # View-only default: + Add must remain hidden on #paneMac
            assert await page.eval("document.getElementById('macAddMenuWrap').classList.contains('hidden')") is True

            # Browse into Home -> Docs
            await page.click("#listMac .file-row")  # Home
            await page.wait_until("document.querySelectorAll('#crumbMac .crumb').length >= 2")
            await page.eval(
                """(() => {
                    const row = Array.from(document.querySelectorAll('#listMac .file-row'))
                        .find(r => r.querySelector('.file-name')?.textContent === 'Docs');
                    row.click();
                })()"""
            )
            await page.wait_until(
                "Array.from(document.querySelectorAll('#listMac .file-name')).some(el => el.textContent === 'notes.txt')"
            )
            await page.assert_clean("peer_mac_docs_readonly")

            # Grant full access via Hub Admin API and verify live mutation (edit + save) + ZIP archive preview
            peer_id = await page.eval(
                "JSON.parse(localStorage.getItem('noborders_/r/"
                + hub.identity.device_id
                + "_session') || '{}').peerId || ''"
            )
            assert peer_id, "Expected paired peerId in session storage"
            async with aiohttp.ClientSession() as http_sess:
                async with http_sess.get(f"{env['hub_url']}/api/local/bootstrap") as r:
                    assert r.status == 200
                    admin_tok = (await r.json())["token"]
                async with http_sess.post(
                    f"{env['hub_url']}/api/peers/{peer_id}/access",
                    headers={"Authorization": f"Bearer {admin_tok}"},
                    json={"readonly": False},
                ) as r:
                    assert r.status == 200

            await page.wait_until("!document.getElementById('macAddMenuWrap').classList.contains('hidden')")
            await page.eval(
                """(() => {
                    const row = Array.from(document.querySelectorAll('#listMac .file-row'))
                        .find(r => r.querySelector('.file-name')?.textContent === 'notes.txt');
                    row.click();
                })()"""
            )
            await page.wait_until("!document.getElementById('editorModal').classList.contains('hidden')")
            await page.wait_settled()
            await page.assert_clean("peer_editor_modal")
            await page.set_input("#editorTextarea", f"Edited from {profile_key}")
            await page.click("#btnSaveEditor")
            await _wait_until(
                lambda: (mac_root / "Docs" / "notes.txt").read_text(encoding="utf-8")
                == f"Edited from {profile_key}"
            )
            await page.click("#btnCloseEditor")
            await page.wait_settled()

            # Preview ZIP archive on Mac pane
            await page.eval(
                """(() => {
                    const row = Array.from(document.querySelectorAll('#listMac .file-row'))
                        .find(r => r.querySelector('.file-name')?.textContent === 'bundle.zip');
                    row.click();
                })()"""
            )
            await page.wait_until(
                "document.querySelector('#previewModal:not(.hidden) .preview-archive-card') !== null"
            )
            await page.wait_settled()
            await page.assert_clean("peer_preview_archive")
            await page.click("#btnClosePreview")
            await page.wait_settled()

            # Return to Connected Device + Share tab (via Back button or mobile Home tab) & test Clipboard
            if prof.width <= 900:
                await page.click('.m-tab[data-tab="share"]')
                await page.wait_until("document.getElementById('paneShare').classList.contains('active-mobile')")
                mobile_apk_hidden = await page.eval(
                    "document.getElementById('mobileApkCard').classList.contains('hidden')"
                )
                if prof.platform_group == "android":
                    assert mobile_apk_hidden is False
                else:
                    assert mobile_apk_hidden is True
                await page.assert_clean("peer_mobile_share_tab")

                await page.click('.m-tab[data-tab="clipboard"]')
                await page.wait_until("document.getElementById('clipboardPanel').classList.contains('active-mobile')")
                await page.set_input("#clipInput", f"Clip from {profile_key}")
                await page.click("#btnSendClip")
                await page.wait_until(
                    f"document.getElementById('clipHistory').textContent.includes('Clip from {profile_key}')"
                )
                await page.assert_clean("peer_mobile_clipboard_tab")

                await page.click('.m-tab[data-tab="mac"]')
                await page.wait_until("document.getElementById('paneMac').classList.contains('active-mobile')")
            else:
                await page.click("#btnBackToPeerHome")
                await page.wait_until("document.getElementById('workspace').classList.contains('peer-view-home')")
                await page.assert_clean("peer_desktop_share_home")
                await page.click("#btnViewHostStorage")
                await page.wait_until("document.getElementById('workspace').classList.contains('peer-view-storage')")
                await page.click("#btnOpenClipboard")
                await page.wait_until("document.getElementById('workspace').classList.contains('with-clipboard')")
                await page.set_input("#clipInput", f"Clip from {profile_key}")
                await page.click("#btnSendClip")
                await page.wait_until(
                    f"document.getElementById('clipHistory').textContent.includes('Clip from {profile_key}')"
                )
                await page.assert_clean("peer_desktop_clipboard")
                await page.click("#btnCloseClip")

            # Media preview on mobile / Media drawer on desktop
            await page.click("#crumbMac .crumb-back")  # Back to Home
            await page.wait_until(
                "Array.from(document.querySelectorAll('#listMac .file-name')).some(el => el.textContent === 'Media')"
            )
            await page.eval(
                """(() => {
                    const row = Array.from(document.querySelectorAll('#listMac .file-row'))
                        .find(r => r.querySelector('.file-name')?.textContent === 'Media');
                    row.click();
                })()"""
            )
            await page.wait_until(
                "Array.from(document.querySelectorAll('#listMac .file-name')).some(el => el.textContent === 'chime.wav')"
            )
            await page.eval(
                """(() => {
                    const row = Array.from(document.querySelectorAll('#listMac .file-row'))
                        .find(r => r.querySelector('.file-name')?.textContent === 'chime.wav');
                    row.click();
                })()"""
            )
            if prof.width <= 900:
                await page.wait_until(
                    "!document.getElementById('previewModal').classList.contains('hidden')"
                )
                await page.assert_clean("peer_mobile_media_preview")
                await page.click("#btnClosePreview")
            else:
                await page.wait_until("document.getElementById('workspace').classList.contains('with-player')")
                await page.assert_clean("peer_desktop_media_drawer")
                await page.click("#btnCloseMediaDrawer")

            # Settings & Unlink flow
            await page.click("#btnOpenSettings")
            await page.wait_until("!document.getElementById('settingsModal').classList.contains('hidden')")
            assert await page.eval(
                "document.getElementById('settingsUnlinkRow').classList.contains('hidden')"
            ) is False
            await page.assert_clean("peer_settings_modal")
            await page.click("#btnSignOut")
            await page.wait_until("!document.getElementById('pairOverlay').classList.contains('hidden')")
            await page.assert_clean("peer_after_unlink")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile_key",
    ["android_phone", "ios_safari", "windows_desktop", "macos_desktop", "macos_safari"],
)
async def test_relay_qr_autopair_and_standalone_player_no_403(tmp_path: Path, profile_key: str) -> None:
    """Verify QR ?pair_token= auto-pair and unpaired/paired /r/<mac_id>/static/player.html produce zero 403 errors."""
    async with _start_hub_and_optional_relay(
        tmp_path, with_relay=True, with_peer=False, with_fake_apk=True
    ) as env:
        relay_web_url: str = env["relay_web_url"]
        hub: MacHubServer = env["hub"]

        # 1. Unpaired standalone player under /r/<mac_id>/ must NOT trigger /api/local/bootstrap 403
        async with open_env_page(f"{relay_web_url}static/player.html?browse=1", profile_key) as ppage:
            await ppage.wait_until("document.querySelector('.nbp-root') !== null")
            await asyncio.sleep(0.25)
            await ppage.assert_clean("unpaired_relay_standalone_player")

        # 2. QR ?pair_token=... auto-pairing
        payload = hub.get_pairing_payload()
        pair_token = payload["pair_token"]
        qr_url = f"{relay_web_url}?pair_token={urllib.parse.quote(pair_token)}&get_app=1"
        async with open_env_page(qr_url, profile_key) as page:
            await page.wait_until(
                "document.getElementById('workspace').classList.contains('role-peer')"
                " && document.getElementById('btnViewHostStorage').offsetParent !== null"
            )
            await page.assert_clean("qr_autopair_and_get_app")
            await page.click("#btnViewHostStorage")
            await page.wait_until("document.querySelectorAll('#listMac .file-row').length >= 1")
            await page.assert_clean("qr_autopair_storage")


# ---------------------------------------------------------------------------
# 3. Website (index.html + 404.html) Across Android, iOS, iPad, Windows, macOS
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile_key",
    [
        "android_phone",
        "android_phone_large",
        "ios_safari",
        "ios_ipad",
        "windows_desktop",
        "windows_desktop_large",
        "macos_desktop",
        "macos_safari",
    ],
)
async def test_website_cross_env_layout_and_flows(profile_key: str) -> None:
    """Exercise website/ sections, interactive controls, and 404.html across all platform profiles."""
    async with serve_website_with_404() as base_url:
        prof = PROFILES[profile_key]
        async with open_env_page(base_url, profile_key) as page:
            await page.assert_clean("website_hero_top")

            # Menu drawer
            await page.click("#menuOpenBtn")
            await page.wait_until("document.getElementById('menuDrawer').classList.contains('is-open')")
            await page.assert_clean("website_menu_drawer")
            await page.click("#menuCloseBtn")
            await page.wait_until("!document.getElementById('menuDrawer').classList.contains('is-open')")

            # Gate interaction
            await page.click("#gateYesBtn")
            await page.wait_until("!document.getElementById('gateResponse').hidden")
            await page.assert_clean("website_gate")

            # Tutorial chapters
            await page.click('.chapter-card[data-seek="11.1"]')
            await page.assert_clean("website_tutorial")

            # How-to-use wheel tabs
            await page.click('.wheel-tab[data-step-target="2"]')
            await page.assert_clean("website_wheel")

            # Install guide tabs
            for guide in ("mac", "windows", "android", "ios"):
                await page.click(f'.install-tab[data-guide="{guide}"]')
                await page.assert_clean(f"website_install_{guide}")

            # FAQ accordion
            await page.click(".faq-item:nth-child(2) .faq-q")
            await page.assert_clean("website_faq")

            # Scroll through footer
            await page.eval("document.getElementById('footer').scrollIntoView({behavior: 'instant'})")
            await page.wait_frames(2)
            await page.assert_clean("website_footer")

        # Verify 404 page (on nonexistent route returning 404 Document + clean subresources)
        not_found_url = f"{base_url}definitely-missing-route-{prof.key}"
        async with open_env_page(
            not_found_url,
            profile_key,
            allowed_404_urls={not_found_url},
        ) as page404:
            title = await page404.eval("document.title")
            assert "404" in title or "Not Found" in title
            await page404.assert_clean("website_404")


# ---------------------------------------------------------------------------
# 4. Relay Connect Landing Page (/) & Navigation to /r/<mac_id>/
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile_key",
    ["android_phone", "ios_safari", "windows_desktop", "macos_desktop", "macos_safari"],
)
async def test_relay_connect_page_navigation(tmp_path: Path, profile_key: str) -> None:
    """Exercise RelayServer / connect form validation and live navigation to /r/<mac_id>/."""
    async with _start_hub_and_optional_relay(tmp_path, with_relay=True) as env:
        hub: MacHubServer = env["hub"]
        relay_url: str = env["relay_url"]

        async with open_env_page(f"{relay_url}/", profile_key) as page:
            await page.assert_clean("relay_root_initial")

            # Offline Mac ID shows helpful error without navigation
            await page.set_input("#macId", "nonexistent_device_000")
            await page.click('#f button[type="submit"]')
            await page.wait_until("document.getElementById('err').textContent.trim().length > 0")
            await page.assert_clean("relay_root_offline_err")

            # Online Mac ID navigates into /r/<mac_id>/
            await page.set_input("#macId", hub.identity.device_id)
            await page.click('#f button[type="submit"]')
            await page.wait_until(
                f"location.pathname.startsWith('/r/{hub.identity.device_id}/')"
                " && document.getElementById('pairOverlay') !== null"
            )
            await page.wait_until("!document.getElementById('pairOverlay').classList.contains('hidden')")
            await page.assert_clean("relay_navigated_workspace")


# ---------------------------------------------------------------------------
# 5. R3 Opening Landing Animation Across All 4 Web Surfaces
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile_key",
    ["android_phone", "ios_safari", "windows_desktop", "macos_desktop", "macos_safari"],
)
async def test_opening_landing_animation_all_surfaces(tmp_path: Path, profile_key: str) -> None:
    """R3: Verify non-zero opening landing animation -> complete, non-blocking, and reduced-motion across all 4 surfaces."""
    async with _start_hub_and_optional_relay(tmp_path, with_relay=True) as env:
        hub_url: str = env["hub_url"]
        relay_url: str = env["relay_url"]
        relay_web_url: str = env["relay_web_url"]

        async with serve_website_with_404() as website_url:
            surfaces: list[tuple[str, str, list[str], list[str]]] = [
                ("hub_web", f"{hub_url}/", ["#btnOpenSettings"], ["#btnOpenSettings"]),
                (
                    "player_web",
                    f"{relay_web_url}static/player.html",
                    ['[data-act="openFile"]'],
                    ['[data-act="openFile"]'],
                ),
                (
                    "website",
                    website_url,
                    ["#scrollOpenBtn", "#menuOpenBtn"],
                    ["#hero-stage .stage-ctas a", "#menuOpenBtn"],
                ),
                ("relay_root", f"{relay_url}/", ["#macId"], ["#macId"]),
            ]

            for name, url, normal_selectors, reduced_selectors in surfaces:
                # 1. Normal motion: transitions cleanly to data-launch-state === "complete" within 1.5s
                async with open_env_page(url, profile_key, reduced_motion=False, wait_ready=False) as page:
                    saw_animating = False
                    saw_complete = False
                    deadline = time.monotonic() + 2.5
                    while time.monotonic() < deadline:
                        state = await page.eval(
                            "document.documentElement ? document.documentElement.getAttribute('data-launch-state') : null",
                            await_promise=False,
                        )
                        if state == "animating":
                            saw_animating = True
                        elif state == "complete":
                            saw_complete = True
                            break
                        await asyncio.sleep(0.03)

                    assert saw_complete, (
                        f"[{profile_key} {name}] Expected data-launch-state='complete' within 2.5s"
                    )
                    assert saw_animating, (
                        f"[{profile_key} {name}] Expected non-zero opening animation starting in data-launch-state='animating'"
                    )
                    for sel in normal_selectors:
                        await page.check_hit_test_unblocked(sel, context=f"launch_{name}")
                    if name == "hub_web":
                        await page.check_hit_test_unblocked("#btnBrandHome", context="launch_hub_brand")
                        hub_meta = await page.eval(
                            """(() => {
                                const ov = document.getElementById('nbLaunchOverlay');
                                const title = document.querySelector('#btnBrandHome .brand-title');
                                const mac = document.getElementById('macNameLabel');
                                return {
                                    overlayComplete: ov ? ov.classList.contains('is-complete') : false,
                                    overlayDisplay: ov ? getComputedStyle(ov).display : '',
                                    brandTitle: title ? title.textContent.trim() : '',
                                    macLabel: mac ? mac.textContent.trim() : '',
                                };
                            })()"""
                        )
                        assert hub_meta["overlayComplete"] and hub_meta["overlayDisplay"] == "none", hub_meta
                        assert hub_meta["brandTitle"] == "NoBorders", hub_meta
                        assert len(hub_meta["macLabel"]) > 0, hub_meta
                    await page.assert_clean(f"launch_complete_{name}")

                # 2. Reduced motion: resolves immediately to "complete" and does not block controls
                async with open_env_page(url, profile_key, reduced_motion=True) as rpage:
                    rstate = await rpage.eval(
                        "document.documentElement ? document.documentElement.getAttribute('data-launch-state') : null",
                        await_promise=False,
                    )
                    assert rstate == "complete", (
                        f"[{profile_key} {name}] Expected immediate 'complete' under prefers-reduced-motion: reduce, got {rstate!r}"
                    )
                    for sel in reduced_selectors:
                        await rpage.check_hit_test_unblocked(sel, context=f"reduced_{name}")
                    if name == "hub_web":
                        await rpage.check_hit_test_unblocked("#btnBrandHome", context="reduced_hub_brand")
                        rmeta = await rpage.eval(
                            """(() => ({
                                brandTitle: document.querySelector('#btnBrandHome .brand-title')?.textContent.trim() || '',
                                macLabel: document.getElementById('macNameLabel')?.textContent.trim() || '',
                            }))()"""
                        )
                        assert rmeta["brandTitle"] == "NoBorders", rmeta
                        assert len(rmeta["macLabel"]) > 0, rmeta
                    await rpage.assert_clean(f"launch_reduced_{name}")

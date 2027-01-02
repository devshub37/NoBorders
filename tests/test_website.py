"""Black-box headless Chrome CDP verification suite for website/ (R1-R4)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import urllib.request
from typing import Any

import aiohttp
from aiohttp import web
import pytest


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
WEBSITE_DIR = REPO_ROOT / "website"

VIEWPORTS: list[tuple[int, int, bool]] = [
    (1440, 900, False),
    (1280, 800, False),
    (1280, 720, False),
    (768, 1024, False),
    (390, 844, True),
]

PALETTE_RGB: list[tuple[int, int, int]] = [
    (0xF7, 0xF5, 0xF2),  # #F7F5F2 --grid-paper
    (0xF8, 0xF5, 0xF0),  # #F8F5F0 --ivory
    (0xFF, 0xE1, 0xD9),  # #FFE1D9 --cream
    (0x22, 0x14, 0x09),  # #221409 --espresso
    (0x11, 0x0F, 0x0D),  # #110F0D --obsidian
    (0x7D, 0x4E, 0x2D),  # #7D4E2D --brown
    (0xEC, 0x5D, 0x4F),  # #EC5D4F --coral
    (0xFD, 0xAD, 0xCA),  # #FDADCA --pink
    (0xA6, 0xFF, 0x80),  # #A6FF80 --lime
    (0x7E, 0xB5, 0xD6),  # #7EB5D6 --steel
    (0xF2, 0xBD, 0x78),  # #F2BD78 --apricot
    (0x89, 0xB8, 0x86),  # #89B886 --sage
    (0xD8, 0x7A, 0x4A),  # #D87A4A --terracotta
]

CLUTTER_SELECTORS: list[str] = [
    ".stage-sunburst",
    ".stage-orbit",
    ".stage-packets",
    ".portable-terracotta",
    ".sky-relay-band",
    ".resting-pink-band",
    ".tilted-ribbon",
    ".faq-banner",
]

CORE_SECTION_SELECTORS: list[str] = [
    "#hero",
    "#gate",
    "#how-to-use",
    "#speed",
    "#features",
    "#downloads",
    "#install-guide",
    "#faq",
    "#footer",
]


def find_browser_binary() -> str:
    """Locate a local Chromium/Chrome/Edge executable or skip cleanly in CI."""
    candidates: list[str] = []
    for env_key in ("CHROME_BIN", "BROWSER_BIN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(val)

    candidates.extend(
        [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    )

    if os.name == "nt":
        for root_env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(root_env, "")
            if base:
                candidates.extend(
                    [
                        str(pathlib.Path(base) / "Google/Chrome/Application/chrome.exe"),
                        str(pathlib.Path(base) / "Microsoft/Edge/Application/msedge.exe"),
                    ]
                )

    for cmd in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "chrome",
        "msedge",
    ):
        found = shutil.which(cmd)
        if found:
            candidates.append(found)

    for path in candidates:
        p = pathlib.Path(path)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)

    if os.environ.get("NOBORDERS_REQUIRE_BROWSER_TEST") == "1":
        pytest.fail("Chromium/Chrome/Edge binary not found and NOBORDERS_REQUIRE_BROWSER_TEST=1")
    pytest.skip("Chromium/Chrome/Edge binary not installed; skipping headless browser tests")


@contextlib.asynccontextmanager
async def serve_website():
    """Yield target URL (from NOBORDERS_TEST_URL or ephemeral aiohttp static server)."""
    override_url = os.environ.get("NOBORDERS_TEST_URL", "").strip()
    if override_url:
        async with aiohttp.ClientSession() as session:
            async with session.get(override_url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                assert resp.status == 200, f"Expected HTTP 200 from {override_url}, got {resp.status}"
        yield override_url
        return

    assert WEBSITE_DIR.is_dir(), f"Missing website directory: {WEBSITE_DIR}"

    async def handle_index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(WEBSITE_DIR / "index.html")

    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_static("/", path=WEBSITE_DIR, show_index=False)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        sockets = site._server.sockets  # type: ignore[union-attr]
        port = sockets[0].getsockname()[1]
        base_url = f"http://127.0.0.1:{port}/"
        async with aiohttp.ClientSession() as session:
            async with session.get(base_url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                assert resp.status == 200, f"Local server returned HTTP {resp.status}"
        yield base_url
    finally:
        await runner.cleanup()


class CDPPage:
    """Minimal async Chrome DevTools Protocol client over aiohttp WebSocket."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._ws = ws
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.exceptions: list[str] = []
        self.console_errors: list[str] = []
        self.log_errors: list[str] = []
        self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            async for msg in self._ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                payload = json.loads(msg.data)
                if "id" in payload:
                    fut = self._pending.pop(payload["id"], None)
                    if fut and not fut.done():
                        fut.set_result(payload)
                else:
                    self._record_error_event(payload)
                    await self._events.put(payload)
        except asyncio.CancelledError:
            pass

    def _record_error_event(self, payload: dict[str, Any]) -> None:
        method = payload.get("method", "")
        params = payload.get("params", {})
        if method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails", {})
            exc = details.get("exception", {})
            desc = exc.get("description") or details.get("text") or json.dumps(details)
            self.exceptions.append(str(desc))
        elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            args = [str(a.get("value") or a.get("description") or "") for a in params.get("args", [])]
            self.console_errors.append(" ".join(args).strip() or "console.error")
        elif method == "Log.entryAdded":
            entry = params.get("entry", {})
            if entry.get("level") == "error":
                url = str(entry.get("url", ""))
                source = str(entry.get("source", ""))
                # Ignore offline external Google Font fetches in airgapped test runners.
                if source == "network" and (
                    url.startswith("https://fonts.googleapis.com")
                    or url.startswith("https://fonts.gstatic.com")
                ):
                    return
                self.log_errors.append(f"{source}: {entry.get('text', '')} ({url})")

    async def send(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0
    ) -> dict[str, Any]:
        cmd_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[cmd_id] = fut
        await self._ws.send_json({"id": cmd_id, "method": method, "params": params or {}})
        resp = await asyncio.wait_for(fut, timeout=timeout)
        if "error" in resp:
            raise RuntimeError(f"CDP error for {method}: {resp['error']}")
        return resp.get("result", {})

    async def eval(self, expression: str, await_promise: bool = True) -> Any:
        res = await self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
        )
        if "exceptionDetails" in res:
            raise AssertionError(f"JS evaluation error: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    async def wait_frames(self, count: int = 2) -> None:
        await self.eval(
            f"""new Promise((resolve) => {{
                let n = {count};
                const step = () => (--n <= 0 ? resolve(true) : requestAnimationFrame(step));
                requestAnimationFrame(step);
            }})"""
        )

    async def set_viewport(self, width: int, height: int, is_mobile: bool = False) -> None:
        with contextlib.suppress(RuntimeError):
            await self.send(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]},
            )
        await self.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": is_mobile,
            },
        )
        await self.wait_frames(2)

    async def navigate(self, url: str) -> None:
        await self.send("Page.enable")
        await self.send("Runtime.enable")
        await self.send("Log.enable")
        await self.send("Page.navigate", {"url": url})
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            ready = await self.eval("document.readyState", await_promise=False)
            if ready == "complete":
                break
            await asyncio.sleep(0.05)
        await self.wait_frames(3)

    async def scroll_to(self, y: float) -> None:
        await self.eval(
            f"window.scrollTo({{ top: {float(y):.2f}, behavior: 'instant' }});",
            await_promise=False,
        )
        await self.wait_frames(3)
        await asyncio.sleep(0.03)

    async def wheel(self, x: float, y: float, delta_y: float) -> None:
        await self.send(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": float(x),
                "y": float(y),
                "deltaX": 0,
                "deltaY": float(delta_y),
            },
        )

    async def click_center(self, selector: str) -> None:
        rect = await self.eval(
            f"""(() => {{
                const el = document.querySelector({json.dumps(selector)});
                if (!el) return null;
                el.scrollIntoView({{ block: 'center', behavior: 'instant' }});
                const r = el.getBoundingClientRect();
                return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
            }})()""",
            await_promise=False,
        )
        assert rect is not None, f"Element not found for click: {selector}"
        await self.wait_frames(2)
        for event_type in ("mousePressed", "mouseReleased"):
            await self.send(
                "Input.dispatchMouseEvent",
                {
                    "type": event_type,
                    "x": rect["x"],
                    "y": rect["y"],
                    "button": "left",
                    "clickCount": 1,
                },
            )
        await self.wait_frames(2)

    def assert_no_errors(self, context: str = "") -> None:
        prefix = f"[{context}] " if context else ""
        assert not self.exceptions, f"{prefix}Uncaught page exceptions: {self.exceptions}"
        assert not self.console_errors, f"{prefix}Console errors: {self.console_errors}"
        assert not self.log_errors, f"{prefix}Browser log errors: {self.log_errors}"

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.send("Browser.close"), timeout=2.0)
        self._reader_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._reader_task
        with contextlib.suppress(Exception):
            await self._ws.close()


async def _launch_browser_with_cdp(
    browser_bin: str, width: int, height: int, profile_dir: str
) -> tuple[subprocess.Popen[bytes], str]:
    cmd = [
        browser_bin,
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-default-apps",
        "--disable-extensions",
        "--disable-sync",
        "--mute-audio",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-debugging-port=0",
        f"--user-data-dir={profile_dir}",
        f"--window-size={width},{height}",
        "about:blank",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        port_file = pathlib.Path(profile_dir) / "DevToolsActivePort"
        port = None
        for _ in range(200):
            if proc.poll() is not None:
                raise RuntimeError(f"Browser exited prematurely with code {proc.returncode}")
            if port_file.exists():
                lines = port_file.read_text(encoding="utf-8", errors="ignore").splitlines()
                if lines and lines[0].strip().isdigit():
                    port = int(lines[0].strip())
                    break
            await asyncio.sleep(0.1)
        if port is None:
            raise RuntimeError("Timed out waiting for Chrome DevToolsActivePort")

        targets_raw = urllib.request.urlopen(
            f"http://127.0.0.1:{port}/json/list", timeout=10
        ).read()
        targets = json.loads(targets_raw)
        page_targets = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
        assert page_targets, f"No debuggable page targets found: {targets}"
        return proc, page_targets[0]["webSocketDebuggerUrl"]
    except Exception:
        with contextlib.suppress(Exception):
            proc.terminate()
            proc.wait(timeout=3)
        if proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.kill()
                proc.wait(timeout=3)
        raise


@contextlib.asynccontextmanager
async def open_cdp_page(url: str, width: int = 1440, height: int = 900, is_mobile: bool = False):
    """Launch headless Chromium/Chrome/Edge and yield a navigated CDPPage."""
    browser_bin = find_browser_binary()
    with tempfile.TemporaryDirectory(prefix="noborders_cdp_", ignore_cleanup_errors=True) as tmp_root:
        proc: subprocess.Popen[bytes] | None = None
        last_exc: Exception | None = None
        ws_url = ""
        for attempt in range(2):
            profile_dir = str(pathlib.Path(tmp_root) / f"profile_{attempt}")
            pathlib.Path(profile_dir).mkdir(parents=True, exist_ok=True)
            try:
                proc, ws_url = await _launch_browser_with_cdp(browser_bin, width, height, profile_dir)
                break
            except Exception as exc:
                last_exc = exc
                proc = None
        if proc is None:
            raise RuntimeError(f"Failed to start headless browser after retry: {last_exc}") from last_exc
        try:
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(ws_url, max_msg_size=16 * 1024 * 1024) as ws:
                    page = CDPPage(ws)
                    try:
                        await page.set_viewport(width, height, is_mobile=is_mobile)
                        await page.navigate(url)
                        yield page
                    finally:
                        await page.close()
        finally:
            if proc.poll() is None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=3)
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.terminate()
                    proc.wait(timeout=5)
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.kill()
                    proc.wait(timeout=5)


def _is_palette_rgb(r: int, g: int, b: int, tol: int = 6) -> bool:
    return any(
        abs(r - pr) <= tol and abs(g - pg) <= tol and abs(b - pb) <= tol
        for pr, pg, pb in PALETTE_RGB
    )


@pytest.mark.asyncio
async def test_website_r2_theme_anchors_and_interactions() -> None:
    """R2: Verify simplified layout, original theme tokens, anchor integrity, and interactive UI."""
    async with serve_website() as url:
        async with open_cdp_page(url, 1440, 900, is_mobile=False) as page:
            # Removed clutter selectors must not exist.
            counts = await page.eval(
                f"""(() => {{
                    const sels = {json.dumps(CLUTTER_SELECTORS)};
                    return Object.fromEntries(sels.map(s => [s, document.querySelectorAll(s).length]));
                }})()"""
            )
            for sel, count in counts.items():
                assert count == 0, f"Removed clutter selector still present: {sel} (count={count})"

            # Core sections must exist with non-zero box.
            sections = await page.eval(
                f"""(() => {{
                    const sels = {json.dumps(CORE_SECTION_SELECTORS)};
                    return sels.map(s => {{
                        const el = document.querySelector(s);
                        if (!el) return {{ sel: s, exists: false, h: 0 }};
                        const r = el.getBoundingClientRect();
                        return {{ sel: s, exists: true, h: r.height }};
                    }});
                }})()"""
            )
            for item in sections:
                assert item["exists"] and item["h"] > 0, f"Missing or empty core section: {item}"

            # Original theme palette tokens must remain intact on :root.
            tokens = await page.eval(
                """(() => {
                    const cs = getComputedStyle(document.documentElement);
                    const keys = ['--espresso', '--grid-paper', '--ivory', '--cream', '--pink', '--coral', '--lime'];
                    return Object.fromEntries(keys.map(k => [k, cs.getPropertyValue(k).trim().toLowerCase()]));
                })()"""
            )
            assert tokens == {
                "--espresso": "#221409",
                "--grid-paper": "#f7f5f2",
                "--ivory": "#f8f5f0",
                "--cream": "#ffe1d9",
                "--pink": "#fdadca",
                "--coral": "#ec5d4f",
                "--lime": "#a6ff80",
            }

            # Every internal #anchor link must resolve to an existing ID.
            broken_anchors = await page.eval(
                """(() => {
                    const bad = [];
                    for (const a of document.querySelectorAll('a[href^="#"]')) {
                        const href = a.getAttribute('href') || '';
                        if (href === '#') continue;
                        const id = href.slice(1);
                        if (!document.getElementById(id)) bad.push(href);
                    }
                    return bad;
                })()"""
            )
            assert broken_anchors == [], f"Broken internal anchor links: {broken_anchors}"

            # Interactive Gate buttons.
            await page.click_center("#gateNoBtn")
            gate_no = await page.eval(
                "({ hidden: document.getElementById('gateResponse').hidden, text: document.getElementById('gateResponseText').textContent.trim() })"
            )
            assert gate_no["hidden"] is False and len(gate_no["text"]) > 10

            await page.click_center("#gateYesBtn")
            gate_yes = await page.eval(
                "({ hidden: document.getElementById('gateResponse').hidden, text: document.getElementById('gateResponseText').textContent.trim() })"
            )
            assert gate_yes["hidden"] is False and len(gate_yes["text"]) > 10

            # Interactive Install Guide tabs.
            platforms = await page.eval(
                "Array.from(document.querySelectorAll('.install-tab')).map(t => t.dataset.guide).filter(Boolean)"
            )
            assert len(platforms) >= 4
            for plat in platforms:
                await page.click_center(f'.install-tab[data-guide="{plat}"]')
                tab_state = await page.eval(
                    f"""(() => {{
                        const tab = document.querySelector('.install-tab[data-guide={json.dumps(plat)}]');
                        const panel = document.querySelector('.install-panel[data-guide-panel={json.dumps(plat)}]');
                        const hiddenOthers = Array.from(document.querySelectorAll('.install-panel'))
                            .filter(p => p.dataset.guidePanel !== {json.dumps(plat)})
                            .every(p => p.hidden === true);
                        return {{
                            active: tab?.classList.contains('is-active'),
                            selected: tab?.getAttribute('aria-selected'),
                            panelActive: panel?.classList.contains('is-active'),
                            panelHidden: panel?.hidden,
                            hiddenOthers,
                        }};
                    }})()"""
                )
                assert tab_state == {
                    "active": True,
                    "selected": "true",
                    "panelActive": True,
                    "panelHidden": False,
                    "hiddenOthers": True,
                }, f"Install tab switch failed for {plat}: {tab_state}"

            # Interactive FAQ accordion toggle (.faq-item:nth-child(1) starts open by default).
            faq_read = """((sel) => {
                const item = document.querySelector(sel);
                const btn = item.querySelector('.faq-q');
                const ans = item.querySelector('.faq-a');
                return {
                    isOpen: item.classList.contains('is-open'),
                    expanded: btn.getAttribute('aria-expanded'),
                    hidden: ans.hidden,
                };
            })"""
            faq1_init = await page.eval(f"({faq_read})('.faq-item:nth-child(1)')")
            assert faq1_init == {"isOpen": True, "expanded": "true", "hidden": False}

            await page.click_center(".faq-item:nth-child(1) .faq-q")
            faq1_closed = await page.eval(f"({faq_read})('.faq-item:nth-child(1)')")
            assert faq1_closed == {"isOpen": False, "expanded": "false", "hidden": True}

            await page.click_center(".faq-item:nth-child(1) .faq-q")
            faq1_reopened = await page.eval(f"({faq_read})('.faq-item:nth-child(1)')")
            assert faq1_reopened == {"isOpen": True, "expanded": "true", "hidden": False}

            faq2_init = await page.eval(f"({faq_read})('.faq-item:nth-child(2)')")
            assert faq2_init == {"isOpen": False, "expanded": "false", "hidden": True}

            await page.click_center(".faq-item:nth-child(2) .faq-q")
            faq2_opened = await page.eval(f"({faq_read})('.faq-item:nth-child(2)')")
            assert faq2_opened == {"isOpen": True, "expanded": "true", "hidden": False}

            # Interactive Menu Drawer open/close.
            await page.click_center("#menuOpenBtn")
            assert await page.eval("document.getElementById('menuDrawer').classList.contains('is-open')") is True
            await page.click_center("#menuCloseBtn")
            assert await page.eval("document.getElementById('menuDrawer').classList.contains('is-open')") is False

            # Compact floating nav pill must keep every desktop nav link on a single line.
            await page.scroll_to(500)
            await asyncio.sleep(0.65)
            nav_links = await page.eval(
                """(() => {
                    const pill = document.getElementById('navPill');
                    return {
                        compact: pill.classList.contains('is-compact'),
                        links: Array.from(document.querySelectorAll('.nav-link')).map(a => {
                            const r = a.getBoundingClientRect();
                            const lh = parseFloat(getComputedStyle(a).lineHeight || '20');
                            return { text: a.textContent.trim(), h: r.height, lh };
                        }),
                    };
                })()"""
            )
            assert nav_links["compact"] is True
            for link in nav_links["links"]:
                assert link["h"] <= link["lh"] * 1.4, (
                    f"Compact .nav-pill wrapped nav link onto multiple lines: {link}"
                )

            page.assert_no_errors("r2_interactions")


@pytest.mark.asyncio
@pytest.mark.parametrize("width,height,is_mobile", VIEWPORTS)
async def test_website_r1_infinite_3d_fence_geometry(width: int, height: int, is_mobile: bool) -> None:
    """R1: At scrollY=0, 3D fence spans continuously from ~41.5% horizon past bottom edge without bleed/inversion."""
    async with serve_website() as url:
        async with open_cdp_page(url, width, height, is_mobile=is_mobile) as page:
            await page.scroll_to(0)
            data = await page.eval(
                """(() => {
                    const hero = document.getElementById('hero');
                    const navPill = document.getElementById('navPill')?.getBoundingClientRect();
                    const introCopy = document.querySelector('.border-intro-copy')?.getBoundingClientRect();
                    const clTl = document.querySelector('.cl-tl')?.getBoundingClientRect();
                    const clBl = document.querySelector('.cl-bl')?.getBoundingClientRect();
                    const horizon = document.querySelector('.frame-h-horizon')?.getBoundingClientRect();
                    const floorGrid = document.querySelector('.floor-grid');
                    const floorStyle = floorGrid ? getComputedStyle(floorGrid) : null;
                    const mask = floorStyle ? (floorStyle.maskImage || floorStyle.webkitMaskImage || 'none') : 'none';
                    const spans = Array.from(document.querySelectorAll('.fence-span')).map(el => {
                        const r = el.getBoundingClientRect();
                        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                    });
                    const posts = Array.from(document.querySelectorAll('.fence-post')).map(el => {
                        const r = el.getBoundingClientRect();
                        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                    });
                    return {
                        phase: hero?.getAttribute('data-hero-phase'),
                        innerWidth: window.innerWidth,
                        innerHeight: window.innerHeight,
                        horizonY: window.innerHeight * 0.415,
                        navPill: navPill ? { left: navPill.left, top: navPill.top, right: navPill.right, bottom: navPill.bottom } : null,
                        introCopy: introCopy ? { left: introCopy.left, top: introCopy.top, right: introCopy.right, bottom: introCopy.bottom } : null,
                        clTl: clTl ? { left: clTl.left, top: clTl.top, right: clTl.right, bottom: clTl.bottom } : null,
                        clBl: clBl ? { left: clBl.left, top: clBl.top, right: clBl.right, bottom: clBl.bottom } : null,
                        horizonTop: horizon ? horizon.top : null,
                        floorMask: mask,
                        spans,
                        posts,
                    };
                })()"""
            )

            assert data["phase"] == "fence"
            assert len(data["spans"]) >= 8, f"Expected extended fence spans (>=8), got {len(data['spans'])}"
            assert len(data["posts"]) >= 9, f"Expected extended fence posts (>=9), got {len(data['posts'])}"
            assert data["floorMask"] != "none", "Expected CSS mask-image on .floor-grid to fade horizon cleanly"

            all_parts = data["spans"] + data["posts"]
            for part in all_parts:
                assert all(
                    isinstance(part[k], (int, float)) and abs(part[k]) < 1e6
                    for k in ("left", "top", "right", "bottom", "width", "height")
                ), f"Non-finite fence geometry: {part}"
                assert part["width"] > 0 and part["height"] > 0, f"Inverted/zero fence box: {part}"
                assert part["left"] < part["right"] and part["top"] < part["bottom"]

            min_top = min(s["top"] for s in data["spans"])
            max_bottom = max(s["bottom"] for s in data["spans"])
            horizon_y = data["horizonY"]

            assert min_top <= horizon_y + 45, (
                f"Fence far edge ({min_top:.1f}px) does not reach near horizon ({horizon_y:.1f}px)"
            )
            assert max_bottom >= data["innerHeight"], (
                f"Fence near edge ({max_bottom:.1f}px) stops short of viewport bottom ({data['innerHeight']}px)"
            )

            # Verify continuity between adjacent fence spans along Y.
            sorted_spans = sorted(data["spans"], key=lambda s: s["top"])
            for prev_s, next_s in zip(sorted_spans, sorted_spans[1:]):
                gap = next_s["top"] - prev_s["bottom"]
                assert gap <= 12, f"Discontinuous fence gap ({gap:.1f}px) between {prev_s} and {next_s}"

            # Fence must not bleed into the top nav pill.
            nav = data["navPill"]
            assert nav is not None
            assert min_top >= nav["bottom"] - 2, (
                f"Fence bleeds behind .nav-pill (fence min_top={min_top:.1f}, nav bottom={nav['bottom']:.1f})"
            )

            # Fence must not overlap .border-intro-copy or bottom-left drafting label.
            intro = data["introCopy"]
            assert intro is not None
            cl_tl = data["clTl"]
            cl_bl = data["clBl"]
            if cl_tl is not None:
                intro_hits_cl_tl = (
                    intro["left"] < cl_tl["right"] - 2
                    and intro["right"] > cl_tl["left"] + 2
                    and intro["top"] < cl_tl["bottom"] - 2
                    and intro["bottom"] > cl_tl["top"] + 2
                )
                assert not intro_hits_cl_tl, (
                    f".border-intro-copy overlaps .cl-tl at {width}x{height}: intro={intro}, cl_tl={cl_tl}"
                )
            for part in all_parts:
                overlaps_x = part["left"] < intro["right"] - 2 and part["right"] > intro["left"] + 2
                overlaps_y = part["top"] < intro["bottom"] - 2 and part["bottom"] > intro["top"] + 2
                assert not (overlaps_x and overlaps_y), (
                    f"Fence element overlaps .border-intro-copy: part={part}, intro={intro}"
                )
                if cl_bl is not None:
                    hits_cl_bl = (
                        part["left"] < cl_bl["right"] - 2
                        and part["right"] > cl_bl["left"] + 2
                        and part["top"] < cl_bl["bottom"] - 2
                        and part["bottom"] > cl_bl["top"] + 2
                    )
                    assert not hits_cl_bl, (
                        f"Fence element overlaps .cl-bl at {width}x{height}: part={part}, cl_bl={cl_bl}"
                    )

            page.assert_no_errors(f"r1_fence_{width}x{height}")


@pytest.mark.asyncio
@pytest.mark.parametrize("width,height,is_mobile", [(1440, 900, False), (390, 844, True)])
async def test_website_r1_collision_vanish_glitch_topview_submerge_and_cancel(
    width: int, height: int, is_mobile: bool
) -> None:
    """R1: Scroll drives icons collide & vanish -> surface glitch -> top-down POV -> submerge -> revealed cleanly without blur."""
    async with serve_website() as url:
        async with open_cdp_page(url, width, height, is_mobile=is_mobile) as page:
            hero_metrics = await page.eval(
                """(() => {
                    const hero = document.getElementById('hero');
                    const span = document.querySelector('.fence-span');
                    const r = span ? span.getBoundingClientRect() : null;
                    return {
                        heroTop: hero.offsetTop,
                        heroTravel: Math.max(1, hero.offsetHeight - window.innerHeight),
                        initialSpan: r ? { left: r.left, top: r.top } : null,
                    };
                })()"""
            )
            hero_top = hero_metrics["heroTop"]
            hero_travel = hero_metrics["heroTravel"]
            initial_span = hero_metrics["initialSpan"]

            observed_phases: list[str] = []
            impact_checked = False
            vanish_checked = False
            glitch_checked = False
            topview_checked = False
            submerge_checked = False

            steps = 30
            for idx in range(steps + 1):
                p = idx / steps
                await page.scroll_to(hero_top + hero_travel * p)
                state = await page.eval(
                    """(() => {
                        const hero = document.getElementById('hero');
                        const borderLayer = document.getElementById('borderLayer');
                        const stage = document.getElementById('hero-stage');
                        const shock = document.querySelector('.floor-shockwave');
                        const span = document.querySelector('.fence-span');
                        const splinter = document.querySelector('.splinter');
                        const slotLeft = document.getElementById('slotFinder');
                        const glitchEl = document.getElementById('surfaceGlitchCanvas');
                        const floorEl = document.querySelector('.floor-3d');
                        const rootCs = getComputedStyle(document.documentElement);
                        const stageCs = stage ? getComputedStyle(stage) : null;
                        const borderCs = borderLayer ? getComputedStyle(borderLayer) : null;
                        const shockCs = shock ? getComputedStyle(shock) : null;
                        const spanR = span ? span.getBoundingClientRect() : null;
                        const splinterCs = splinter ? getComputedStyle(splinter) : null;
                        const slotCs = slotLeft ? getComputedStyle(slotLeft) : null;
                        const glitchCs = glitchEl ? getComputedStyle(glitchEl) : null;
                        const floorCs = floorEl ? getComputedStyle(floorEl) : null;
                        return {
                            phase: hero?.getAttribute('data-hero-phase'),
                            cleared: borderLayer?.classList.contains('is-cleared'),
                            shatter: parseFloat(rootCs.getPropertyValue('--shatter') || '0'),
                            vanish: parseFloat(rootCs.getPropertyValue('--vanish') || '0'),
                            glitch: parseFloat(rootCs.getPropertyValue('--glitch') || '0'),
                            povTop: parseFloat(rootCs.getPropertyValue('--pov-top') || '0'),
                            submerge: parseFloat(rootCs.getPropertyValue('--submerge') || '0'),
                            stageOpacity: stageCs ? parseFloat(stageCs.opacity || '0') : 0,
                            stageFilter: stageCs ? stageCs.filter : 'none',
                            borderFilter: borderCs ? borderCs.filter : 'none',
                            borderOpacity: borderCs ? parseFloat(borderCs.opacity || '0') : 0,
                            borderVisibility: borderCs ? borderCs.visibility : 'hidden',
                            canvasW: glitchEl ? glitchEl.getBoundingClientRect().width : 0,
                            canvasH: glitchEl ? glitchEl.getBoundingClientRect().height : 0,
                            shockOpacity: shockCs ? parseFloat(shockCs.opacity || '0') : 0,
                            spanRect: spanR ? { left: spanR.left, top: spanR.top } : null,
                            splinterOpacity: splinterCs ? parseFloat(splinterCs.opacity || '0') : 0,
                            slotOpacity: slotCs ? parseFloat(slotCs.opacity || '1') : 1,
                            glitchOpacity: glitchCs ? parseFloat(glitchCs.opacity || '0') : 0,
                            floorTransform: floorCs ? floorCs.transform : 'none',
                            hasLegacyCanvas: document.getElementById('transitionCanvas') !== null,
                            hasSurfaceGlitchPixels: (() => {
                                if (!glitchEl || glitchEl.width === 0) return false;
                                const ctx = glitchEl.getContext('2d');
                                const mid = ctx.getImageData(Math.floor(glitchEl.width / 2), Math.floor(glitchEl.height / 2), 1, 1).data;
                                return mid[3] > 20;
                            })(),
                        };
                    })()"""
                )
                assert state["hasLegacyCanvas"] is False, "Removed #transitionCanvas still present in DOM"
                assert state["stageFilter"] in ("none", ""), f"Unexpected blur/filter on #hero-stage: {state['stageFilter']}"
                assert state["borderFilter"] in ("none", ""), f"Unexpected blur/filter on #borderLayer: {state['borderFilter']}"
                assert state["canvasW"] <= 4096 and state["canvasH"] <= 4096, (
                    f"Projected #surfaceGlitchCanvas exceeded safe GPU layer size at p={p:.2f}: "
                    f"{state['canvasW']:.0f}x{state['canvasH']:.0f}"
                )

                phase = state["phase"]
                if not observed_phases or observed_phases[-1] != phase:
                    observed_phases.append(phase)

                if phase == "impact":
                    if not impact_checked:
                        assert state["shockOpacity"] > 0.05 or state["splinterOpacity"] > 0.05, (
                            f"Expected active shockwave/splinters in impact phase: {state}"
                        )
                        if initial_span and state["spanRect"]:
                            moved = (
                                abs(state["spanRect"]["left"] - initial_span["left"]) > 0.5
                                or abs(state["spanRect"]["top"] - initial_span["top"]) > 0.5
                                or state["shatter"] > 0.01
                            )
                            assert moved, f"Expected displaced fence/shatter in impact phase: {state}"
                        impact_checked = True
                    if state["vanish"] >= 0.99:
                        assert state["slotOpacity"] <= 0.02, f"Expected colliding icons to vanish cleanly: {state}"
                        vanish_checked = True
                    if state["glitch"] >= 0.2:
                        assert state["glitchOpacity"] >= 0.15 and state["hasSurfaceGlitchPixels"] is True, (
                            f"Expected visible vertical-slit chromatic surface glitch on floor canvas: {state}"
                        )
                        glitch_checked = True

                if phase == "topview" and state["povTop"] >= 0.3:
                    assert state["floorTransform"] != "none"
                    topview_checked = True

                if phase == "submerge" and state["submerge"] >= 0.2:
                    assert state["povTop"] >= 0.95, f"Expected overhead POV complete before submerge: {state}"
                    submerge_checked = True

            expected_order = ["fence", "impact", "topview", "submerge", "revealed"]
            assert observed_phases == expected_order, (
                f"Expected phase order {expected_order}, observed {observed_phases}"
            )
            assert impact_checked, "Never observed impact phase effects"
            assert vanish_checked, "Never observed colliding icons vanishing cleanly"
            assert glitch_checked, "Never observed crisp surface glitch effect"
            assert topview_checked, "Never observed top-down POV transition"
            assert submerge_checked, "Never observed surface submerge into screen"

            # Final revealed state at p = 1.0
            revealed = await page.eval(
                """(() => {
                    const hero = document.getElementById('hero');
                    const borderLayer = document.getElementById('borderLayer');
                    const stage = document.getElementById('hero-stage');
                    const stageCs = getComputedStyle(stage);
                    return {
                        phase: hero.getAttribute('data-hero-phase'),
                        cleared: borderLayer.classList.contains('is-cleared'),
                        stageOpacity: parseFloat(stageCs.opacity || '0'),
                        stageFilter: stageCs.filter,
                    };
                })()"""
            )
            assert revealed["phase"] == "revealed"
            assert revealed["cleared"] is True
            assert revealed["stageOpacity"] >= 0.99
            assert revealed["stageFilter"] in ("none", "")

            # Verify all 4 icons converge accurately at the center fence post (fp-center)
            # and stay upright in 3D (not flattened onto the floor) while shrinking & fading.
            await page.scroll_to(hero_top + hero_travel * 0.239)
            collide_metrics = await page.eval(
                """(() => {
                    const c = (sel) => {
                        const r = document.querySelector(sel).getBoundingClientRect();
                        return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
                    };
                    return {
                        fp: c('.fp-center'),
                        icons: [
                            c('#slotFinder .extrude-3d'),
                            c('#slotWindows .extrude-3d'),
                            c('#slotApple .extrude-3d'),
                            c('#slotAndroid .extrude-3d'),
                        ],
                    };
                })()"""
            )
            fp = collide_metrics["fp"]
            for idx, ic in enumerate(collide_metrics["icons"]):
                assert abs(ic["x"] - fp["x"]) <= 8.0, (
                    f"Icon {idx} missed fence center X at {width}x{height}: icon={ic}, fp={fp}"
                )
                assert abs(ic["y"] - fp["y"]) <= (30.0 if is_mobile else 16.0), (
                    f"Icon {idx} missed fence center Y at {width}x{height}: icon={ic}, fp={fp}"
                )
                assert ic["h"] >= ic["w"] * 0.85, (
                    f"Icon {idx} collapsed vertically at collision: icon={ic}"
                )

            await page.scroll_to(hero_top + hero_travel * 0.26)
            fade_metrics = await page.eval(
                """(() => {
                    const r = document.querySelector('#slotFinder .extrude-3d').getBoundingClientRect();
                    return { w: r.width, h: r.height };
                })()"""
            )
            assert fade_metrics["h"] >= fade_metrics["w"] * 0.85, (
                f"Icon flattened during 3D vanish fade at {width}x{height}: {fade_metrics}"
            )

            # Reverse scroll back to 0 must cleanly restore fence state and visible icons.
            await page.scroll_to(0)
            restored = await page.eval(
                """(() => {
                    const hero = document.getElementById('hero');
                    const borderLayer = document.getElementById('borderLayer');
                    const borderCs = getComputedStyle(borderLayer);
                    const slotLeft = document.getElementById('slotFinder');
                    const surfaceUnder = document.getElementById('surfaceUnder');
                    const intro = document.getElementById('borderIntroCopy');
                    return {
                        phase: hero.getAttribute('data-hero-phase'),
                        cleared: borderLayer.classList.contains('is-cleared'),
                        borderOpacity: parseFloat(borderCs.opacity || '0'),
                        borderVisibility: borderCs.visibility,
                        slotOpacity: parseFloat(getComputedStyle(slotLeft).opacity || '0'),
                        surfaceOpacity: parseFloat(getComputedStyle(surfaceUnder).opacity || '0'),
                        introOpacity: parseFloat(getComputedStyle(intro).opacity || '0'),
                    };
                })()"""
            )
            assert restored["phase"] == "fence"
            assert restored["cleared"] is False
            assert restored["borderOpacity"] >= 0.99
            assert restored["borderVisibility"] == "visible"
            assert restored["slotOpacity"] >= 0.99
            assert restored["surfaceOpacity"] >= 0.99
            assert restored["introOpacity"] >= 0.99

            # Clicking #scrollOpenBtn starts smooth transition, and wheel immediately cancels/yields.
            await page.click_center("#scrollOpenBtn")
            await asyncio.sleep(0.14)
            y_started = await page.eval("window.scrollY")
            assert y_started > 5, f"Expected #scrollOpenBtn click to start scrolling, scrollY={y_started}"

            await page.wheel(width / 2, height / 2, -120)
            await asyncio.sleep(0.22)
            y_at_cancel = await page.eval("window.scrollY")
            await asyncio.sleep(0.35)
            y_after_wait = await page.eval("window.scrollY")
            assert (
                y_after_wait <= y_at_cancel + 15
                and abs(y_after_wait - y_at_cancel) <= 15
                and y_after_wait < hero_top + hero_travel * 0.85
            ), (
                f"Expected wheel event to cancel #scrollOpenBtn rAF animation: "
                f"started={y_started}, at_cancel={y_at_cancel}, after_wait={y_after_wait}"
            )

            page.assert_no_errors(f"r1_transition_{width}x{height}")


@pytest.mark.asyncio
@pytest.mark.parametrize("width,height,is_mobile", VIEWPORTS)
async def test_website_r3_compact_wheel_cards(width: int, height: int, is_mobile: bool) -> None:
    """R3: Active #how-to-use wheel card fits completely within viewport and .wheel-stage at steps 0..3."""
    async with serve_website() as url:
        async with open_cdp_page(url, width, height, is_mobile=is_mobile) as page:
            wheel_info = await page.eval(
                """(() => {
                    const sec = document.getElementById('how-to-use');
                    return {
                        top: sec.offsetTop,
                        travel: Math.max(1, sec.offsetHeight - window.innerHeight),
                    };
                })()"""
            )

            for step_idx in range(4):
                target_y = wheel_info["top"] + wheel_info["travel"] * (step_idx / 3)
                await page.scroll_to(target_y)
                snapshot = await page.eval(
                    f"""(() => {{
                        const stage = document.querySelector('.wheel-stage')?.getBoundingClientRect();
                        const cards = Array.from(document.querySelectorAll('.wheel-card')).map((el, i) => {{
                            const r = el.getBoundingClientRect();
                            return {{
                                index: i,
                                left: r.left,
                                top: r.top,
                                right: r.right,
                                bottom: r.bottom,
                                width: r.width,
                                height: r.height,
                                opacity: parseFloat(getComputedStyle(el).opacity || '1'),
                            }};
                        }});
                        const tabActive = document.querySelector('.wheel-tab[data-step-target="{step_idx}"]')?.classList.contains('is-active');
                        return {{
                            innerWidth: window.innerWidth,
                            innerHeight: window.innerHeight,
                            stage: stage ? {{ left: stage.left, top: stage.top, right: stage.right, bottom: stage.bottom }} : null,
                            cards,
                            tabActive,
                        }};
                    }})()"""
                )

                assert snapshot["tabActive"] is True, f"Step {step_idx} tab not active at {width}x{height}"
                assert snapshot["stage"] is not None
                stage = snapshot["stage"]
                active_card = snapshot["cards"][step_idx]

                assert active_card["top"] >= 0, f"Step {step_idx} card clipped at top ({width}x{height}): {active_card}"
                assert active_card["bottom"] <= snapshot["innerHeight"], (
                    f"Step {step_idx} card clipped at bottom ({width}x{height}): {active_card}"
                )
                assert active_card["left"] >= 0, f"Step {step_idx} card clipped at left ({width}x{height}): {active_card}"
                assert active_card["right"] <= snapshot["innerWidth"], (
                    f"Step {step_idx} card clipped at right ({width}x{height}): {active_card}"
                )
                assert active_card["top"] >= stage["top"] - 1 and active_card["bottom"] <= stage["bottom"] + 1, (
                    f"Step {step_idx} card overflows .wheel-stage ({width}x{height}): card={active_card}, stage={stage}"
                )

                if is_mobile:
                    for card in snapshot["cards"]:
                        if card["opacity"] > 0.05:
                            assert card["left"] >= 0 and card["right"] <= snapshot["innerWidth"], (
                                f"Mobile step {step_idx} visible neighbor card peeks outside viewport: {card}"
                            )

            page.assert_no_errors(f"r3_wheel_{width}x{height}")


@pytest.mark.asyncio
@pytest.mark.parametrize("width,height,is_mobile", VIEWPORTS)
async def test_website_r4_word_spacing_and_no_overflow(width: int, height: int, is_mobile: bool) -> None:
    """R4: Computed wordSpacing provides clear separation across all text roles with zero horizontal overflow."""
    async with serve_website() as url:
        async with open_cdp_page(url, width, height, is_mobile=is_mobile) as page:
            result = await page.eval(
                """(() => {
                    const selectors = [
                        'body',
                        '.stage-sub',
                        '.speed-copy p',
                        '.feature-card p',
                        '.faq-a p',
                        '.stage-headline',
                        '.border-intro-copy h2',
                        '.gate-title',
                        '.wheel-heading',
                        '.speed-headline',
                        '.feature-card h3',
                        '.dl-card h3',
                        '.install-guide-header h3',
                        '.faq-q-text',
                        '.serif-accent',
                        '.stage-kicker',
                        '.border-eyebrow',
                        '.chrome-label',
                        '.gate-eyebrow',
                        '.feature-card-meta',
                        '.footer-pillars',
                        '.wheel-tab',
                        '.pill-btn',
                        '.choice-serif',
                        '.choice-sub',
                        '.install-tab',
                        '.actor-badge',
                        '.beam-tag',
                        '.tag-3d',
                        '.faq-seal textPath',
                        '.tutorial-title',
                        '.chapter-time',
                        '.chapter-card strong',
                    ];
                    const samples = [];
                    for (const sel of selectors) {
                        for (const el of document.querySelectorAll(sel)) {
                            const cs = getComputedStyle(el);
                            const fs = parseFloat(cs.fontSize || '0');
                            const ws = cs.wordSpacing === 'normal' ? 0 : parseFloat(cs.wordSpacing || '0');
                            samples.push({ sel, fs, ws });
                        }
                    }
                    let sealRotated = null;
                    const seal = document.querySelector('.faq-seal');
                    if (seal) {
                        const prevAnim = seal.style.animation;
                        const prevTrans = seal.style.transform;
                        seal.style.animation = 'none';
                        seal.style.transform = 'rotate(45deg)';
                        void seal.offsetWidth;
                        sealRotated = {
                            scrollWidth: document.documentElement.scrollWidth,
                            innerWidth: window.innerWidth,
                            sealRight: seal.getBoundingClientRect().right,
                        };
                        seal.style.animation = prevAnim;
                        seal.style.transform = prevTrans;
                    }
                    return {
                        scrollWidth: document.documentElement.scrollWidth,
                        innerWidth: window.innerWidth,
                        sealRotated,
                        samples,
                    };
                })()"""
            )

            assert result["scrollWidth"] <= result["innerWidth"], (
                f"Horizontal overflow at {width}x{height}: scrollWidth={result['scrollWidth']} > innerWidth={result['innerWidth']}"
            )
            if result["sealRotated"] is not None:
                sr = result["sealRotated"]
                assert sr["scrollWidth"] <= sr["innerWidth"], (
                    f"Horizontal overflow at {width}x{height} with .faq-seal rotated 45deg: "
                    f"scrollWidth={sr['scrollWidth']} > innerWidth={sr['innerWidth']} (sealRight={sr['sealRight']:.2f})"
                )
            assert len(result["samples"]) > 0

            failures = []
            for s in result["samples"]:
                min_ws = max(1.5, 0.10 * s["fs"])
                if s["ws"] + 1e-3 < min_ws:
                    failures.append(f"{s['sel']}: wordSpacing={s['ws']:.2f}px < {min_ws:.2f}px (fontSize={s['fs']:.2f}px)")

            assert not failures, f"Cramped word spacing at {width}x{height}: {failures[:10]}"
            page.assert_no_errors(f"r4_typography_{width}x{height}")


@pytest.mark.asyncio
async def test_website_r5_horizontal_boxes_mobile_and_desktop() -> None:
    """R5: Same-kind items align horizontally in small boxes on phone (390x844) and desktop (1440x900)."""
    async with serve_website() as url:
        # 1. Phone layout (390x844)
        async with open_cdp_page(url, 390, 844, is_mobile=True) as page:
            mobile_layout = await page.eval(
                """(() => {
                    const rowRects = (sel) => Array.from(document.querySelectorAll(sel)).map((el) => {
                        const r = el.getBoundingClientRect();
                        return {
                            left: r.left,
                            right: r.right,
                            top: r.top,
                            bottom: r.bottom,
                            centerY: (r.top + r.bottom) / 2,
                            width: r.width,
                            height: r.height,
                        };
                    });
                    return {
                        scrollWidth: document.documentElement.scrollWidth,
                        innerWidth: window.innerWidth,
                        stageCtas: rowRects('.stage-ctas > a'),
                        quickOs: rowRects('.stage-quick-os > a'),
                        gateChoices: rowRects('.gate-choices > button'),
                        chapters: rowRects('.tutorial-chapters > .chapter-card'),
                        wheelTabs: rowRects('.wheel-controls > button'),
                        chartRows: rowRects('.chart-bars > .chart-row'),
                        sheetMascots: rowRects('.sheet-mascots > svg'),
                        features: rowRects('.feature-cards > .feature-card'),
                        downloads: rowRects('.download-grid > .dl-card'),
                        installTabs: rowRects('.install-tabs > .install-tab'),
                        installSteps: rowRects('[data-guide-panel="mac"] .install-steps > li'),
                        faqs: rowRects('.faq-list > .faq-item'),
                        footerCtas: rowRects('.footer-cta-row > a'),
                        footerFlyers: rowRects('.footer-flyers > *'),
                    };
                })()"""
            )
            assert mobile_layout["scrollWidth"] <= mobile_layout["innerWidth"] == 390

            def assert_row(group_name: str, items: list[dict], indices: list[int], use_center: bool = False) -> None:
                ref = items[indices[0]]
                for idx in indices[1:]:
                    cur = items[idx]
                    prev = items[idx - 1]
                    if use_center:
                        assert abs(cur["centerY"] - ref["centerY"]) < 10, (
                            f"{group_name}[{idx}] not on same horizontal row on phone: {items}"
                        )
                    else:
                        assert abs(cur["top"] - ref["top"]) < 8, (
                            f"{group_name}[{idx}] top mismatch on phone: {items}"
                        )
                    assert cur["left"] >= prev["right"] - 1, (
                        f"{group_name}[{idx}] overlaps or is not to the right of [{idx-1}]: {items}"
                    )
                    assert cur["right"] <= 390.5 and ref["left"] >= -0.5, (
                        f"{group_name}[{idx}] escapes 390px phone viewport: {items}"
                    )

            assert_row("stageCtas", mobile_layout["stageCtas"], [0, 1])
            assert_row("quickOs_r0", mobile_layout["quickOs"], [0, 1])
            assert_row("quickOs_r1", mobile_layout["quickOs"], [2, 3])
            assert_row("gateChoices", mobile_layout["gateChoices"], [0, 1])
            assert_row("chapters_r0", mobile_layout["chapters"], [0, 1])
            assert_row("chapters_r1", mobile_layout["chapters"], [2, 3])
            assert_row("wheelTabs", mobile_layout["wheelTabs"], [0, 1, 2, 3])
            assert_row("chartRows_r0", mobile_layout["chartRows"], [0, 1])
            assert_row("chartRows_r1", mobile_layout["chartRows"], [2, 3])
            assert_row("sheetMascots", mobile_layout["sheetMascots"], [0, 1, 2, 3], use_center=True)
            for row_start in (0, 2, 4):
                assert_row(f"features_r{row_start}", mobile_layout["features"], [row_start, row_start + 1])
                assert_row(f"faqs_r{row_start}", mobile_layout["faqs"], [row_start, row_start + 1])
            assert_row("downloads_r0", mobile_layout["downloads"], [0, 1])
            assert_row("downloads_r1", mobile_layout["downloads"], [2, 3])
            assert_row("installTabs_r0", mobile_layout["installTabs"], [0, 1])
            assert_row("installTabs_r1", mobile_layout["installTabs"], [2, 3])
            assert_row("installSteps_r0", mobile_layout["installSteps"], [0, 1])
            assert_row("installSteps_r1", mobile_layout["installSteps"], [2, 3])
            assert_row("footerCtas", mobile_layout["footerCtas"], [0, 1])
            assert_row("footerFlyers", mobile_layout["footerFlyers"], [0, 1, 2, 3, 4], use_center=True)
            page.assert_no_errors("r5_mobile_boxes")

        # 2. Desktop layout (1440x900): 4-up downloads, 3-up features & FAQs, 2x2 install steps
        async with open_cdp_page(url, 1440, 900, is_mobile=False) as page:
            desktop_layout = await page.eval(
                """(() => {
                    const rowRects = (sel) => Array.from(document.querySelectorAll(sel)).map((el) => {
                        const r = el.getBoundingClientRect();
                        return { left: r.left, right: r.right, top: r.top };
                    });
                    return {
                        downloads: rowRects('.download-grid > .dl-card'),
                        chapters: rowRects('.tutorial-chapters > .chapter-card'),
                        features: rowRects('.feature-cards > .feature-card'),
                        faqs: rowRects('.faq-list > .faq-item'),
                        installSteps: rowRects('[data-guide-panel="mac"] .install-steps > li'),
                    };
                })()"""
            )
            for idx in range(1, 4):
                assert abs(desktop_layout["downloads"][idx]["top"] - desktop_layout["downloads"][0]["top"]) < 8
                assert desktop_layout["downloads"][idx]["left"] > desktop_layout["downloads"][idx - 1]["right"]
                assert abs(desktop_layout["chapters"][idx]["top"] - desktop_layout["chapters"][0]["top"]) < 8
                assert desktop_layout["chapters"][idx]["left"] > desktop_layout["chapters"][idx - 1]["right"]
            for idx in range(1, 3):
                assert abs(desktop_layout["features"][idx]["top"] - desktop_layout["features"][0]["top"]) < 8
                assert abs(desktop_layout["faqs"][idx]["top"] - desktop_layout["faqs"][0]["top"]) < 8
            assert abs(desktop_layout["installSteps"][0]["top"] - desktop_layout["installSteps"][1]["top"]) < 8
            assert abs(desktop_layout["installSteps"][2]["top"] - desktop_layout["installSteps"][3]["top"]) < 8
            page.assert_no_errors("r5_desktop_boxes")


@pytest.mark.asyncio
async def test_website_r6_tutorial_video_and_chapters() -> None:
    """R6: Animated MP4 tutorial video loads cleanly (1280x720, >20s) and chapters seek interactively."""
    async with serve_website() as url:
        async with open_cdp_page(url, 1280, 800, is_mobile=False) as page:
            await page.eval("document.getElementById('tutorial').scrollIntoView({behavior: 'instant'})")
            await page.eval("document.getElementById('tutorialVideo').load()")
            for _ in range(50):
                meta = await page.eval(
                    """(() => {
                        const v = document.getElementById('tutorialVideo');
                        return {
                            readyState: v.readyState,
                            videoWidth: v.videoWidth,
                            videoHeight: v.videoHeight,
                            duration: v.duration || 0,
                            error: v.error ? v.error.code : null,
                        };
                    })()"""
                )
                if meta["readyState"] >= 1 and meta["videoWidth"] > 0:
                    break
                await asyncio.sleep(0.1)

            assert meta["error"] is None, f"Video playback error: {meta}"
            assert meta["videoWidth"] == 1280 and meta["videoHeight"] == 720, f"Unexpected video dimensions: {meta}"
            assert meta["duration"] >= 20.0, f"Unexpected short video duration: {meta}"

            await page.click_center('.chapter-card[data-seek="11.1"]')
            await asyncio.sleep(0.25)
            after_seek = await page.eval(
                """(() => {
                    const v = document.getElementById('tutorialVideo');
                    const btns = Array.from(document.querySelectorAll('.chapter-card'));
                    return {
                        currentTime: v.currentTime,
                        activeIdx: btns.findIndex((b) => b.classList.contains('is-active')),
                    };
                })()"""
            )
            assert after_seek["currentTime"] >= 10.5, f"Chapter seek failed: {after_seek}"
            assert after_seek["activeIdx"] == 2, f"Expected chapter 2 active after seek: {after_seek}"
            page.assert_no_errors("r6_tutorial_video")


@pytest.mark.asyncio
@pytest.mark.parametrize("width,height,is_mobile", [(1440, 900, False), (390, 844, True)])
async def test_website_r7_surface_submerge_and_auto_scroll_past_break(
    width: int, height: int, is_mobile: bool
) -> None:
    """R7: Scrolling down to collide icons stays manual through glitch, then auto-scrolls top-view -> submerge past hero."""
    async with serve_website() as url:
        async with open_cdp_page(url, width, height, is_mobile=is_mobile) as page:
            hero_info = await page.eval(
                """(() => {
                    const hero = document.getElementById('hero');
                    return {
                        heroTop: hero.offsetTop,
                        heroTravel: Math.max(1, hero.offsetHeight - window.innerHeight),
                    };
                })()"""
            )
            hero_top = hero_info["heroTop"]
            hero_travel = hero_info["heroTravel"]

            # 1. First downward scroll brings icons into collision/vanish zone (p ~ 0.30 < 0.42):
            #    must remain strictly manual so the user drives the collision themselves.
            impact_delta = max(280, int(hero_travel * 0.30))
            await page.wheel(width / 2, height / 2, impact_delta)
            await asyncio.sleep(0.55)

            mid_impact = await page.eval(
                """(() => ({
                    scrollY: window.scrollY,
                    phase: document.getElementById('hero').getAttribute('data-hero-phase'),
                }))()"""
            )
            assert mid_impact["phase"] == "impact", (
                f"Expected user scroll to control collision impact phase manually: {mid_impact}"
            )
            assert mid_impact["scrollY"] < hero_top + hero_travel * 0.42, (
                f"Auto-scroll triggered prematurely before collision/glitch passed: {mid_impact}"
            )

            # 2. Scrolling past the collision/glitch handoff (p >= 0.42) triggers automatic top-view -> submerge -> reveal
            finish_break_delta = max(180, int(hero_travel * 0.18))
            await page.wheel(width / 2, height / 2, finish_break_delta)
            await asyncio.sleep(1.85)
            deadline = time.monotonic() + 2.2
            settled: dict[str, Any] = {}
            while True:
                settled = await page.eval(
                    """(() => {
                        const hero = document.getElementById('hero');
                        const borderLayer = document.getElementById('borderLayer');
                        const stage = document.getElementById('hero-stage');
                        return {
                            scrollY: window.scrollY,
                            phase: hero.getAttribute('data-hero-phase'),
                            cleared: borderLayer.classList.contains('is-cleared'),
                            stageOpacity: parseFloat(getComputedStyle(stage).opacity || '0'),
                            stageFilter: getComputedStyle(stage).filter,
                        };
                    })()"""
                )
                if settled["phase"] == "revealed" and settled["scrollY"] >= hero_top + hero_travel * 0.995:
                    break
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.1)
            assert settled["scrollY"] >= hero_top + hero_travel * 0.95, (
                f"Expected wheel past collision to auto-scroll cleanly to revealed hero end: {settled}, travel={hero_travel}"
            )
            assert settled["phase"] == "revealed", f"Expected phase='revealed' after auto-scroll: {settled}"
            assert settled["cleared"] is True
            assert settled["stageOpacity"] >= 0.99
            assert settled["stageFilter"] in ("none", "")

            # Verify reversing to top restores unbroken fence and upward wheel cancels auto-reveal
            await page.scroll_to(0)
            reset_y = await page.eval("window.scrollY")
            assert reset_y < 50, f"Expected scroll_to(0) to reset without auto-scroll snapback: scrollY={reset_y}"
            await page.wheel(width / 2, height / 2, int(hero_travel * 0.46))
            await asyncio.sleep(0.06)
            await page.wheel(width / 2, height / 2, -160)
            await asyncio.sleep(0.5)
            cancelled = await page.eval("window.scrollY")
            assert cancelled < hero_top + hero_travel * 0.85, (
                f"Expected upward wheel to cancel auto-scroll: scrollY={cancelled}"
            )
            page.assert_no_errors(f"r7_autoscroll_{width}x{height}")


@pytest.mark.asyncio
@pytest.mark.parametrize("width,height,is_mobile", [(1280, 800, False), (390, 844, True)])
async def test_website_r8_scroll_progress_reveals_and_404(
    width: int, height: int, is_mobile: bool
) -> None:
    """R8: Verify scroll progress bar, staggered section reveals on scroll, and clean 404.html rendering."""
    async with serve_website() as url:
        async with open_cdp_page(url, width, height, is_mobile=is_mobile) as page:
            await page.scroll_to(0)
            init_prog = await page.eval(
                """(() => {
                    const bar = document.getElementById('siteScrollProgress');
                    if (!bar) return null;
                    const cs = getComputedStyle(bar);
                    const prog = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--page-prog') || '0');
                    return { pointerEvents: cs.pointerEvents, prog };
                })()"""
            )
            assert init_prog is not None, "Missing #siteScrollProgress element"
            assert init_prog["pointerEvents"] == "none", f"Progress bar must not intercept pointers: {init_prog}"
            assert init_prog["prog"] <= 0.05, f"Expected initial --page-prog near 0: {init_prog}"

            for group_sel, child_sel in (
                (".feature-cards", ".feature-card"),
                (".download-grid", ".dl-card"),
                ("#faqList", ".faq-item"),
            ):
                await page.eval(
                    f"document.querySelector({json.dumps(group_sel)}).scrollIntoView({{ block: 'center', behavior: 'instant' }})"
                )
                settled = None
                for _ in range(20):
                    await page.wait_frames(2)
                    settled = await page.eval(
                        f"""(() => {{
                            const group = document.querySelector({json.dumps(group_sel)});
                            if (!group) return null;
                            const children = Array.from(group.querySelectorAll({json.dumps(child_sel)}));
                            const opacities = children.map(el => parseFloat(getComputedStyle(el).opacity || '0'));
                            return {{
                                isIn: group.classList.contains('is-in'),
                                count: children.length,
                                minOpacity: opacities.length ? Math.min(...opacities) : 0,
                            }};
                        }})()"""
                    )
                    if settled and settled["isIn"] and settled["minOpacity"] >= 0.99:
                        break
                    await asyncio.sleep(0.05)

                assert settled is not None and settled["count"] > 0, f"Missing reveal group {group_sel}: {settled}"
                assert settled["isIn"] is True, f"Expected {group_sel} to gain .is-in when scrolled into view: {settled}"
                assert settled["minOpacity"] >= 0.99, (
                    f"Expected all {group_sel} > {child_sel} to reveal with opacity=1: {settled}"
                )

            end_prog = await page.eval(
                "parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--page-prog') || '0')"
            )
            assert end_prog >= 0.50, f"Expected --page-prog to advance when scrolling down page, got {end_prog}"
            page.assert_no_errors(f"r8_website_reveals_{width}x{height}")

        async with open_cdp_page(f"{url}404.html", width, height, is_mobile=is_mobile) as page404:
            info = await page404.eval(
                """(() => {
                    const links = Array.from(document.querySelectorAll('.actions a')).map(a => {
                        const r = a.getBoundingClientRect();
                        return { text: a.textContent.trim(), w: r.width, h: r.height };
                    });
                    return {
                        title: document.title,
                        overflow: document.documentElement.scrollWidth - window.innerWidth,
                        hasMain: Boolean(document.querySelector('main h1')),
                        links,
                    };
                })()"""
            )
            assert "404" in info["title"] or "Not Found" in info["title"], f"Unexpected 404 title: {info}"
            assert info["hasMain"] is True and len(info["links"]) >= 2, f"Missing 404 actions: {info}"
            assert info["overflow"] <= 1, f"404.html horizontal overflow at {width}x{height}: {info}"
            assert all(lk["w"] > 40 and lk["h"] >= 40 for lk in info["links"]), f"404.html links undersized: {info}"
            page404.assert_no_errors(f"r8_404_{width}x{height}")


def test_website_security_headers_download_allowlist_seo_and_dead_assets() -> None:
    """Verify static website CSP/security headers, APK allowlist, SEO metadata, and asset cleanup."""
    import re

    vercel_cfg = json.loads((WEBSITE_DIR / "vercel.json").read_text(encoding="utf-8"))
    firebase_cfg = json.loads((REPO_ROOT / "firebase.json").read_text(encoding="utf-8"))

    def _headers_map(entries: list[dict[str, Any]], source_match: str) -> dict[str, str]:
        for rule in entries:
            if rule.get("source") == source_match:
                return {h["key"]: h["value"] for h in rule.get("headers", [])}
        raise AssertionError(f"Missing header rule for {source_match!r}")

    vercel_global = _headers_map(vercel_cfg["headers"], "/(.*)")
    vercel_assets = _headers_map(vercel_cfg["headers"], "/assets/(.*)")
    fb_global = _headers_map(firebase_cfg["hosting"]["headers"], "**")
    fb_assets = _headers_map(firebase_cfg["hosting"]["headers"], "/assets/**")

    for label, hdrs in (("vercel.json", vercel_global), ("firebase.json", fb_global)):
        csp = hdrs.get("Content-Security-Policy", "")
        assert csp, f"Missing Content-Security-Policy in {label}"
        script_src_match = re.search(r"script-src\s+([^;]+)", csp)
        assert script_src_match, f"Missing script-src in {label} CSP: {csp}"
        assert "'unsafe-inline'" not in script_src_match.group(1), (
            f"script-src must not allow 'unsafe-inline' in {label}: {csp}"
        )
        assert hdrs.get("X-Frame-Options") == "SAMEORIGIN", f"Unexpected X-Frame-Options in {label}"
        assert "max-age=" in hdrs.get("Strict-Transport-Security", ""), f"Missing HSTS in {label}"
        assert hdrs.get("Permissions-Policy"), f"Missing Permissions-Policy in {label}"

    for label, hdrs in (("vercel.json", vercel_assets), ("firebase.json", fb_assets)):
        cc = hdrs.get("Cache-Control", "")
        assert cc == "public, max-age=3600, must-revalidate", f"Unexpected /assets/ Cache-Control in {label}: {cc!r}"
        assert "immutable" not in cc, f"Unhashed /assets/ must not be immutable in {label}: {cc!r}"

    download_mjs = (WEBSITE_DIR / "api" / "download.mjs").read_text(encoding="utf-8")
    for apk_name in ("NoBorders.apk", "NoBorders-arm64-v8a.apk", "NoBorders-armeabi-v7a.apk"):
        assert f"'{apk_name}'" in download_mjs, f"Missing {apk_name} in download.mjs allowlist"
    assert "decodeURIComponent" in download_mjs
    assert "try {" in download_mjs and "status: 400" in download_mjs

    index_html = (WEBSITE_DIR / "index.html").read_text(encoding="utf-8")
    assert '<link rel="canonical"' in index_html
    assert 'property="og:url"' in index_html

    styles_css = (WEBSITE_DIR / "styles.css").read_text(encoding="utf-8")
    assert "sections.css" not in styles_css
    assert not (WEBSITE_DIR / "css" / "sections.css").exists()

    assert (WEBSITE_DIR / "robots.txt").is_file() and (WEBSITE_DIR / "robots.txt").read_text(encoding="utf-8").strip()
    assert (WEBSITE_DIR / "sitemap.xml").is_file() and "<urlset" in (WEBSITE_DIR / "sitemap.xml").read_text(encoding="utf-8")

    for removed in (
        WEBSITE_DIR / "assets" / "icons" / "ios.svg",
        WEBSITE_DIR / "assets" / "icons" / "macOS.svg",
        REPO_ROOT / "noborders" / "web" / "icons" / "favicon-64.png",
        WEBSITE_DIR / "firebase-config.json",
    ):
        assert not removed.exists(), f"Zero-reference asset should be deleted: {removed}"

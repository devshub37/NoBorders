"""Cross-environment headless Chrome CDP browser harness for Android, iOS, Windows, and macOS web testing."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

import aiohttp
from aiohttp import web
import pytest


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
WEBSITE_DIR = REPO_ROOT / "website"


@dataclass(frozen=True)
class EnvironmentProfile:
    key: str
    platform_group: str  # "android" | "ios" | "windows" | "macos"
    width: int
    height: int
    dpr: int
    mobile: bool
    touch: bool
    user_agent: str
    platform: str


PROFILES: dict[str, EnvironmentProfile] = {
    "android_phone": EnvironmentProfile(
        key="android_phone",
        platform_group="android",
        width=390,
        height=844,
        dpr=3,
        mobile=True,
        touch=True,
        user_agent=(
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
        ),
        platform="Linux armv8l",
    ),
    "android_phone_large": EnvironmentProfile(
        key="android_phone_large",
        platform_group="android",
        width=412,
        height=915,
        dpr=3,
        mobile=True,
        touch=True,
        user_agent=(
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
        ),
        platform="Linux armv8l",
    ),
    "ios_safari": EnvironmentProfile(
        key="ios_safari",
        platform_group="ios",
        width=390,
        height=844,
        dpr=3,
        mobile=True,
        touch=True,
        user_agent=(
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
        ),
        platform="iPhone",
    ),
    "ios_ipad": EnvironmentProfile(
        key="ios_ipad",
        platform_group="ios",
        width=768,
        height=1024,
        dpr=2,
        mobile=True,
        touch=True,
        user_agent=(
            "Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
        ),
        platform="iPad",
    ),
    "windows_desktop": EnvironmentProfile(
        key="windows_desktop",
        platform_group="windows",
        width=1280,
        height=720,
        dpr=1,
        mobile=False,
        touch=False,
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
        ),
        platform="Win32",
    ),
    "windows_desktop_large": EnvironmentProfile(
        key="windows_desktop_large",
        platform_group="windows",
        width=1440,
        height=900,
        dpr=1,
        mobile=False,
        touch=False,
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
        ),
        platform="Win32",
    ),
    "macos_desktop": EnvironmentProfile(
        key="macos_desktop",
        platform_group="macos",
        width=1440,
        height=900,
        dpr=2,
        mobile=False,
        touch=False,
        user_agent=(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        platform="MacIntel",
    ),
    "macos_safari": EnvironmentProfile(
        key="macos_safari",
        platform_group="macos",
        width=1280,
        height=800,
        dpr=2,
        mobile=False,
        touch=False,
        user_agent=(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"
        ),
        platform="MacIntel",
    ),
}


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
async def serve_website_with_404():
    """Serve website/ locally with realistic 404.html handling for nonexistent paths."""
    assert WEBSITE_DIR.is_dir(), f"Missing website directory: {WEBSITE_DIR}"

    async def handle_index(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(WEBSITE_DIR / "index.html")

    async def handle_fallback(request: web.Request) -> web.Response:
        rel = request.match_info.get("tail", "").lstrip("/")
        if rel:
            target = (WEBSITE_DIR / rel).resolve()
            if target.is_file() and WEBSITE_DIR.resolve() in target.parents:
                return web.FileResponse(target)
        not_found = WEBSITE_DIR / "404.html"
        return web.Response(
            text=not_found.read_text(encoding="utf-8"),
            status=404,
            content_type="text/html",
        )

    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/{tail:.*}", handle_fallback)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        sockets = site._server.sockets  # type: ignore[union-attr]
        port = sockets[0].getsockname()[1]
        base_url = f"http://127.0.0.1:{port}/"
        yield base_url
    finally:
        await runner.cleanup()


class BrowserPage:
    """Async Chrome DevTools Protocol client with profile emulation, error capture, and layout checks."""

    def __init__(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        profile: EnvironmentProfile,
        origin_url: str = "",
        allowed_404_urls: set[str] | None = None,
    ) -> None:
        self._ws = ws
        self.profile = profile
        self._origin = self._extract_origin(origin_url)
        self.allowed_404_urls: set[str] = set(allowed_404_urls or ())
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.exceptions: list[str] = []
        self.console_errors: list[str] = []
        self.log_errors: list[str] = []
        self.network_errors: list[str] = []
        self._dialog_responses: list[tuple[bool, str]] = []
        self._reader_task = asyncio.create_task(self._read_loop())

    def queue_dialog(self, accept: bool = True, prompt_text: str = "") -> None:
        """Queue an automatic response for the next window.alert/confirm/prompt dialog."""
        self._dialog_responses.append((accept, prompt_text))

    @staticmethod
    def _extract_origin(url: str) -> str:
        if not url:
            return ""
        parsed = urllib.parse.urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return ""
        return f"{parsed.scheme}://{parsed.netloc}"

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
                    self._record_event(payload)
        except asyncio.CancelledError:
            pass

    def _is_same_origin(self, url: str) -> bool:
        if not url:
            return False
        if not self._origin:
            return url.startswith("http://127.0.0.1") or url.startswith("http://localhost")
        return url.startswith(self._origin)

    def _record_event(self, payload: dict[str, Any]) -> None:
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
                if source == "network" and (
                    url.startswith("https://fonts.googleapis.com")
                    or url.startswith("https://fonts.gstatic.com")
                ):
                    return
                if source == "network" and url in self.allowed_404_urls:
                    return
                self.log_errors.append(f"{source}: {entry.get('text', '')} ({url})")
        elif method == "Network.responseReceived":
            resp = params.get("response", {})
            status = int(resp.get("status", 0) or 0)
            url = str(resp.get("url", ""))
            rtype = str(params.get("type", ""))
            if status >= 400 and self._is_same_origin(url):
                if status == 404 and rtype == "Document" and url in self.allowed_404_urls:
                    return
                self.network_errors.append(f"{status} {rtype} {url}")
        elif method == "Page.javascriptDialogOpening":
            accept, prompt_text = (
                self._dialog_responses.pop(0) if self._dialog_responses else (True, "")
            )
            asyncio.create_task(
                self.send(
                    "Page.handleJavaScriptDialog",
                    {"accept": accept, "promptText": prompt_text},
                )
            )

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

    async def wait_settled(self, delay: float = 0.32) -> None:
        await asyncio.sleep(delay)
        await self.wait_frames(2)

    async def apply_profile(
        self,
        profile: EnvironmentProfile | None = None,
        reduced_motion: bool = False,
    ) -> None:
        prof = profile or self.profile
        self.profile = prof
        await self.send(
            "Emulation.setUserAgentOverride",
            {
                "userAgent": prof.user_agent,
                "platform": prof.platform,
                "acceptLanguage": "en-US,en;q=0.9",
            },
        )
        touch_params: dict[str, Any] = {"enabled": prof.touch}
        if prof.touch:
            touch_params["maxTouchPoints"] = 5
        await self.send("Emulation.setTouchEmulationEnabled", touch_params)
        await self.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": prof.width,
                "height": prof.height,
                "deviceScaleFactor": prof.dpr,
                "mobile": prof.mobile,
                "screenWidth": prof.width,
                "screenHeight": prof.height,
            },
        )
        motion_val = "reduce" if reduced_motion else "no-preference"
        with contextlib.suppress(RuntimeError):
            await self.send(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-reduced-motion", "value": motion_val}]},
            )

    async def resize(self, width: int, height: int, mobile: bool | None = None) -> None:
        use_mobile = self.profile.mobile if mobile is None else mobile
        await self.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": self.profile.dpr,
                "mobile": use_mobile,
                "screenWidth": width,
                "screenHeight": height,
            },
        )
        await self.wait_frames(3)

    async def navigate(
        self,
        url: str,
        reduced_motion: bool = False,
        wait_ready: bool = True,
    ) -> None:
        self._origin = self._extract_origin(url) or self._origin
        await self.send("Page.enable")
        await self.send("Runtime.enable")
        await self.send("Log.enable")
        await self.send("Network.enable")
        await self.apply_profile(self.profile, reduced_motion=reduced_motion)
        await self.send("Page.navigate", {"url": url})
        if wait_ready:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                ready = await self.eval("document.readyState", await_promise=False)
                if ready == "complete":
                    break
                await asyncio.sleep(0.05)
            await self.wait_frames(3)

    async def wait_until(self, js_expr: str, timeout: float = 8.0, interval: float = 0.05) -> Any:
        deadline = time.monotonic() + timeout
        last_val = None
        while time.monotonic() < deadline:
            last_val = await self.eval(js_expr)
            if last_val:
                return last_val
            await asyncio.sleep(interval)
        diag: list[str] = []
        if self.exceptions:
            diag.append(f"exceptions={self.exceptions}")
        if self.console_errors:
            diag.append(f"console_errors={self.console_errors}")
        if self.log_errors:
            diag.append(f"log_errors={self.log_errors}")
        if self.network_errors:
            diag.append(f"network_errors={self.network_errors}")
        suffix = f" [{'; '.join(diag)}]" if diag else ""
        raise AssertionError(
            f"Timed out waiting for JS condition: {js_expr} (last={last_val!r}){suffix}"
        )

    async def scroll_to(self, y: float) -> None:
        await self.eval(
            f"window.scrollTo({{ top: {float(y):.2f}, behavior: 'instant' }});",
            await_promise=False,
        )
        await self.wait_frames(3)
        await asyncio.sleep(0.03)

    async def click(self, selector: str) -> None:
        await self.eval(
            f"""(() => {{
                const el = document.querySelector({json.dumps(selector)});
                if (el) el.scrollIntoView({{ block: 'center', behavior: 'instant' }});
            }})()""",
            await_promise=False,
        )
        rect: dict[str, Any] | None = None
        prev: dict[str, Any] | None = None
        deadline = time.monotonic() + 0.6
        while time.monotonic() < deadline:
            await self.wait_frames(2)
            rect = await self.eval(
                f"""(() => {{
                    const el = document.querySelector({json.dumps(selector)});
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    return {{ x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height }};
                }})()""",
                await_promise=False,
            )
            if (
                rect is not None
                and prev is not None
                and rect["w"] > 0
                and rect["h"] > 0
                and abs(rect["x"] - prev["x"]) < 1.0
                and abs(rect["y"] - prev["y"]) < 1.0
            ):
                break
            prev = rect
            await asyncio.sleep(0.03)
        assert rect is not None and rect["w"] > 0 and rect["h"] > 0, f"Element not clickable: {selector} ({rect})"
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

    async def set_input(self, selector: str, value: str) -> None:
        ok = await self.eval(
            f"""(() => {{
                const el = document.querySelector({json.dumps(selector)});
                if (!el) return false;
                el.focus();
                el.value = {json.dumps(value)};
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                return true;
            }})()""",
            await_promise=False,
        )
        assert ok is True, f"Input not found: {selector}"
        await self.wait_frames(1)

    async def press_key(self, key: str, code: str | None = None) -> None:
        await self.send(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": key, "code": code or key},
        )
        await self.send(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": key, "code": code or key},
        )
        await self.wait_frames(2)

    async def check_horizontal_overflow(self, context: str = "") -> None:
        metrics = await self.eval(
            """(() => ({
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                innerWidth: window.innerWidth,
            }))()""",
            await_promise=False,
        )
        prefix = f"[{self.profile.key} {context}] " if context else f"[{self.profile.key}] "
        assert metrics["scrollWidth"] <= metrics["clientWidth"] + 1, (
            f"{prefix}Horizontal overflow detected: scrollWidth={metrics['scrollWidth']} > "
            f"clientWidth={metrics['clientWidth']} (innerWidth={metrics['innerWidth']})"
        )

    async def check_clipped_or_overlapping_controls(
        self,
        scope_selector: str | None = None,
        context: str = "",
    ) -> None:
        report = await self.eval(
            f"""((explicitScope) => {{
                const innerW = window.innerWidth;
                let root = null;
                if (explicitScope) {{
                    root = document.querySelector(explicitScope);
                }} else {{
                    const activeOverlays = [
                        '#accessModal:not(.hidden)',
                        '#previewModal:not(.hidden)',
                        '#editorModal:not(.hidden)',
                        '#settingsModal:not(.hidden)',
                        '#guideModal:not(.hidden)',
                        '#pairOverlay:not(.hidden)',
                        '#menuDrawer.is-open',
                    ];
                    for (const sel of activeOverlays) {{
                        const found = document.querySelector(sel);
                        if (found) {{
                            root = found;
                            break;
                        }}
                    }}
                }}
                if (!root) root = document.body;
                if (!root) return {{ clipped: [], overlapping: [], count: 0 }};

                const isExcluded = (el) => {{
                    if (el.hasAttribute('hidden')) return true;
                    if (el.classList.contains('hidden') || el.classList.contains('sr-only') || el.classList.contains('skip-link')) return true;
                    if (el.classList.contains('nb-switch-input')) return true;
                    if (el.tagName === 'INPUT' && el.type === 'file' && el.hasAttribute('hidden')) return true;
                    if (el.getAttribute('aria-hidden') === 'true') return true;
                    if (el.closest('[hidden], .hidden, [aria-hidden="true"], .sr-only')) return true;
                    const closedDetails = el.closest('details:not([open])');
                    if (closedDetails && !el.closest('summary')) return true;
                    const cs = getComputedStyle(el);
                    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') === 0) return true;
                    if (el.offsetParent === null && cs.position !== 'fixed') return true;
                    return false;
                }};

                const hasScrollableXAncestor = (el) => {{
                    let cur = el.parentElement;
                    while (cur && cur !== document.body) {{
                        const cs = getComputedStyle(cur);
                        if ((cs.overflowX === 'auto' || cs.overflowX === 'scroll') && cur.scrollWidth >= cur.clientWidth) {{
                            return true;
                        }}
                        cur = cur.parentElement;
                    }}
                    return false;
                }};

                const getScrollGroup = (el) => {{
                    let cur = el;
                    while (cur && cur !== document.body) {{
                        const cs = getComputedStyle(cur);
                        if (cs.position === 'fixed') {{
                            return cur;
                        }}
                        if (cur !== el && cur !== root && (cs.overflowY === 'auto' || cs.overflowY === 'scroll' || cs.overflowX === 'auto' || cs.overflowX === 'scroll')) {{
                            return cur;
                        }}
                        cur = cur.parentElement;
                    }}
                    return root;
                }};

                const selector = 'button, a, input, select, textarea, [role="tab"], [role="menuitem"], summary';
                const candidates = Array.from(root.querySelectorAll(selector));
                const items = [];
                const clipped = [];

                for (const el of candidates) {{
                    if (isExcluded(el)) continue;
                    const r = el.getBoundingClientRect();
                    const label = (el.getAttribute('aria-label') || el.textContent || el.id || el.tagName).trim().slice(0, 60);
                    if (!Number.isFinite(r.left) || !Number.isFinite(r.top) || r.width <= 0 || r.height <= 0) {{
                        clipped.push({{ label, tag: el.tagName, id: el.id || '', rect: {{ l: r.left, t: r.top, w: r.width, h: r.height }}, reason: 'zero_or_nonfinite' }});
                        continue;
                    }}
                    if (!hasScrollableXAncestor(el) && (r.left < -1.5 || r.right > innerW + 1.5)) {{
                        clipped.push({{ label, tag: el.tagName, id: el.id || '', rect: {{ l: r.left, r: r.right, innerW }}, reason: 'horizontal_clip' }});
                    }}
                    items.push({{ el, r, label, group: getScrollGroup(el) }});
                }}

                const overlapping = [];
                for (let i = 0; i < items.length; i++) {{
                    for (let j = i + 1; j < items.length; j++) {{
                        const a = items[i];
                        const b = items[j];
                        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
                        if (a.group !== b.group) continue;
                        const swA = a.el.closest('.search-wrap');
                        if (swA && swA === b.el.closest('.search-wrap')) continue;
                        const ix = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
                        const iy = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
                        if (ix > 2 && iy > 2) {{
                            overlapping.push({{
                                a: a.label,
                                b: b.label,
                                ix: Math.round(ix),
                                iy: Math.round(iy),
                            }});
                        }}
                    }}
                }}
                return {{ clipped, overlapping, count: items.length }};
            }})({json.dumps(scope_selector)})""",
            await_promise=False,
        )
        prefix = f"[{self.profile.key} {context}] " if context else f"[{self.profile.key}] "
        assert not report["clipped"], f"{prefix}Clipped interactive controls: {report['clipped']}"
        assert not report["overlapping"], f"{prefix}Overlapping interactive controls: {report['overlapping']}"

    async def check_hit_test_unblocked(self, selector: str, context: str = "") -> None:
        res = await self.eval(
            f"""(() => {{
                const el = document.querySelector({json.dumps(selector)});
                if (!el) return {{ ok: false, reason: 'missing' }};
                el.scrollIntoView({{ block: 'center', behavior: 'instant' }});
                const r = el.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) return {{ ok: false, reason: 'empty_box' }};
                const cx = r.left + r.width / 2;
                const cy = r.top + r.height / 2;
                const hit = document.elementFromPoint(cx, cy);
                const ok = Boolean(hit && (hit === el || el.contains(hit) || hit.contains(el)));
                return {{
                    ok,
                    hitTag: hit ? hit.tagName : null,
                    hitId: hit ? hit.id : null,
                    hitClass: hit ? String(hit.className || '') : null,
                }};
            }})()""",
            await_promise=False,
        )
        prefix = f"[{self.profile.key} {context}] " if context else f"[{self.profile.key}] "
        assert res and res.get("ok") is True, f"{prefix}Hit test blocked for {selector}: {res}"

    def assert_no_errors(self, context: str = "") -> None:
        prefix = f"[{self.profile.key} {context}] " if context else f"[{self.profile.key}] "
        assert not self.exceptions, f"{prefix}Uncaught page exceptions: {self.exceptions}"
        assert not self.console_errors, f"{prefix}Console errors: {self.console_errors}"
        assert not self.log_errors, f"{prefix}Browser log errors: {self.log_errors}"
        assert not self.network_errors, f"{prefix}Failed same-origin HTTP responses: {self.network_errors}"

    async def assert_clean(
        self,
        context: str = "",
        scope_selector: str | None = None,
    ) -> None:
        self.assert_no_errors(context=context)
        await self.check_horizontal_overflow(context=context)
        await self.check_clipped_or_overlapping_controls(scope_selector=scope_selector, context=context)

    async def close(self, *, close_browser: bool = True) -> None:
        if close_browser:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.send("Browser.close"), timeout=2.0)
        self._reader_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._reader_task
        with contextlib.suppress(Exception):
            await self._ws.close()


class _SharedBrowserSession:
    """Process-wide headless Chrome instance shared across open_env_page() calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._tmp_root: tempfile.TemporaryDirectory[str] | None = None
        self._port: int | None = None
        self._browser_ws_url: str = ""
        self._browser_bin: str = ""

    def _is_alive(self) -> bool:
        return (
            self._proc is not None
            and self._proc.poll() is None
            and self._port is not None
            and bool(self._browser_ws_url)
        )

    def _stop_unlocked(self) -> None:
        proc = self._proc
        tmp_root = self._tmp_root
        self._proc = None
        self._tmp_root = None
        self._port = None
        self._browser_ws_url = ""
        if proc is not None:
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.terminate()
                    proc.wait(timeout=3)
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.kill()
                    proc.wait(timeout=3)
        if tmp_root is not None:
            with contextlib.suppress(Exception):
                tmp_root.cleanup()

    def shutdown(self) -> None:
        with self._lock:
            self._stop_unlocked()

    def reset(self) -> None:
        self.shutdown()

    def ensure_started_sync(self, browser_bin: str, width: int, height: int) -> tuple[int, str]:
        with self._lock:
            if self._is_alive() and self._browser_bin == browser_bin:
                assert self._port is not None
                return self._port, self._browser_ws_url
            self._stop_unlocked()
            tmp_root = tempfile.TemporaryDirectory(
                prefix="nb_shared_browser_", ignore_cleanup_errors=True
            )
            profile_dir = str(pathlib.Path(tmp_root.name) / "profile")
            pathlib.Path(profile_dir).mkdir(parents=True, exist_ok=True)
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
                port: int | None = None
                ws_path = ""
                for _ in range(200):
                    if proc.poll() is not None:
                        raise RuntimeError(f"Browser exited prematurely with code {proc.returncode}")
                    if port_file.exists():
                        lines = port_file.read_text(encoding="utf-8", errors="ignore").splitlines()
                        if lines and lines[0].strip().isdigit():
                            port = int(lines[0].strip())
                            if len(lines) >= 2 and lines[1].strip().startswith("/"):
                                ws_path = lines[1].strip()
                            break
                    time.sleep(0.1)
                if port is None:
                    raise RuntimeError("Timed out waiting for Chrome DevToolsActivePort")
                if ws_path:
                    browser_ws_url = f"ws://127.0.0.1:{port}{ws_path}"
                else:
                    ver_raw = urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/json/version", timeout=10
                    ).read()
                    browser_ws_url = str(json.loads(ver_raw)["webSocketDebuggerUrl"])
            except Exception:
                self._proc = proc
                self._tmp_root = tmp_root
                self._stop_unlocked()
                raise
            self._proc = proc
            self._tmp_root = tmp_root
            self._port = port
            self._browser_ws_url = browser_ws_url
            self._browser_bin = browser_bin
            return port, browser_ws_url


_SHARED_BROWSER = _SharedBrowserSession()


def shutdown_shared_browser() -> None:
    """Terminate the shared headless browser instance, if running."""
    _SHARED_BROWSER.shutdown()


atexit.register(shutdown_shared_browser)


async def _browser_cdp_call(
    ws: aiohttp.ClientWebSocketResponse,
    cmd_id: int,
    method: str,
    params: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    await ws.send_json({"id": cmd_id, "method": method, "params": params or {}})
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for browser CDP response to {method}")
        msg = await asyncio.wait_for(ws.receive(), timeout=remaining)
        if msg.type != aiohttp.WSMsgType.TEXT:
            if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                raise RuntimeError(f"Browser CDP socket closed while waiting for {method}")
            continue
        payload = json.loads(msg.data)
        if payload.get("id") != cmd_id:
            continue
        if "error" in payload:
            raise RuntimeError(f"CDP error for {method}: {payload['error']}")
        return payload.get("result", {})


async def _find_page_ws_url(port: int, target_id: str) -> str:
    last_targets: Any = None
    for _ in range(50):
        targets_raw = await asyncio.to_thread(
            lambda: urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=10).read()
        )
        targets = json.loads(targets_raw)
        last_targets = targets
        for target in targets:
            if target.get("id") == target_id and target.get("webSocketDebuggerUrl"):
                return str(target["webSocketDebuggerUrl"])
        await asyncio.sleep(0.05)
    raise AssertionError(f"Page target {target_id} not found in /json/list: {last_targets}")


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
async def open_env_page(
    url: str,
    profile_or_key: EnvironmentProfile | str,
    reduced_motion: bool = False,
    allowed_404_urls: set[str] | None = None,
    wait_ready: bool = True,
):
    """Open an isolated BrowserContext tab inside the shared headless browser session."""
    profile = PROFILES[profile_or_key] if isinstance(profile_or_key, str) else profile_or_key
    browser_bin = find_browser_binary()
    async with aiohttp.ClientSession() as session:
        browser_ws: aiohttp.ClientWebSocketResponse | None = None
        browser_context_id: str | None = None
        target_id: str | None = None
        page_ws_url = ""
        cmd_id = 1
        last_exc: Exception | None = None

        for attempt in range(2):
            try:
                port, browser_ws_url = await asyncio.to_thread(
                    _SHARED_BROWSER.ensure_started_sync,
                    browser_bin,
                    profile.width,
                    profile.height,
                )
                browser_ws = await session.ws_connect(
                    browser_ws_url, max_msg_size=16 * 1024 * 1024
                )
                ctx_res = await _browser_cdp_call(
                    browser_ws, cmd_id, "Target.createBrowserContext"
                )
                cmd_id += 1
                browser_context_id = str(ctx_res["browserContextId"])
                tgt_res = await _browser_cdp_call(
                    browser_ws,
                    cmd_id,
                    "Target.createTarget",
                    {"url": "about:blank", "browserContextId": browser_context_id},
                )
                cmd_id += 1
                target_id = str(tgt_res["targetId"])
                page_ws_url = await _find_page_ws_url(port, target_id)
                break
            except Exception as exc:
                last_exc = exc
                if browser_ws is not None:
                    with contextlib.suppress(Exception):
                        await browser_ws.close()
                    browser_ws = None
                browser_context_id = None
                target_id = None
                if attempt == 0:
                    await asyncio.to_thread(_SHARED_BROWSER.reset)

        if browser_ws is None or not page_ws_url:
            raise RuntimeError(
                f"Failed to open isolated tab in shared headless browser after retry: {last_exc}"
            ) from last_exc

        try:
            async with session.ws_connect(page_ws_url, max_msg_size=16 * 1024 * 1024) as page_ws:
                page = BrowserPage(
                    page_ws,
                    profile=profile,
                    origin_url=url,
                    allowed_404_urls=allowed_404_urls,
                )
                try:
                    await page.navigate(url, reduced_motion=reduced_motion, wait_ready=wait_ready)
                    yield page
                finally:
                    await page.close(close_browser=False)
        finally:
            if target_id:
                with contextlib.suppress(Exception):
                    await _browser_cdp_call(
                        browser_ws, cmd_id, "Target.closeTarget", {"targetId": target_id}, timeout=5.0
                    )
                    cmd_id += 1
            if browser_context_id:
                with contextlib.suppress(Exception):
                    await _browser_cdp_call(
                        browser_ws,
                        cmd_id,
                        "Target.disposeBrowserContext",
                        {"browserContextId": browser_context_id},
                        timeout=5.0,
                    )
            with contextlib.suppress(Exception):
                await browser_ws.close()

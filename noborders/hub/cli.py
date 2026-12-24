"""CLI launcher for the NoBorders Mac & Windows Hub."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

from ..core.config import MacConfig, RootSpec, default_mac_roots, default_state_dir
from .server import MacHubServer


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Start the NoBorders Mac & Windows Storage & Clipboard Hub")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--tls-port", type=int, default=8766)
    p.add_argument("--no-tls", action="store_true")
    p.add_argument("--webdav-port", type=int, default=8769)
    p.add_argument("--no-webdav", action="store_true")
    p.add_argument("--no-auto-mount", action="store_true", help="Do not auto-mount linked phones in macOS Finder or Windows Explorer")
    p.add_argument("--relay", default=None, help="Relay WebSocket/HTTP URL (e.g. wss://relay.example.com)")
    p.add_argument("--public-relay", default=None, help="Public relay URL advertised in QR codes")
    p.add_argument(
        "--relay-auth-token",
        default=os.environ.get("NOBORDERS_RELAY_AUTH_TOKEN") or None,
        help="Optional shared bearer token for authenticating with the Relay server",
    )
    p.add_argument("--name", default=None, help="Custom display name for this host")
    p.add_argument("--state-dir", default=None, help="Override ~/.noborders state directory")
    p.add_argument("--share", action="append", default=[], help="Additional folder path to share (name=path or path)")
    p.add_argument("--no-bonjour", action="store_true")
    p.add_argument("--open", action="store_true", help="Open local NoBorders dashboard in browser")
    p.add_argument("--parent-pid", type=int, default=0, help=argparse.SUPPRESS)
    return p.parse_args(argv)


async def _run(args: argparse.Namespace) -> None:
    roots = default_mac_roots()
    for idx, item in enumerate(args.share):
        if "=" in item:
            name, raw_path = item.split("=", 1)
        else:
            p = Path(item).expanduser()
            name, raw_path = p.name or f"Custom{idx}", str(p)
        resolved = Path(raw_path).expanduser().resolve()
        if resolved.exists():
            rid = "custom_" + "".join(c.lower() if c.isalnum() else "_" for c in name).strip("_")
            roots.append(RootSpec(id=rid or f"custom_{idx}", name=name, path=resolved))

    cfg = MacConfig(
        host=args.host,
        port=args.port,
        tls_port=-1 if args.no_tls else args.tls_port,
        enable_tls=not args.no_tls,
        webdav_port=args.webdav_port,
        enable_webdav=not args.no_webdav,
        auto_mount_finder=(sys.platform in {"darwin", "win32"} and not args.no_webdav and not args.no_auto_mount),
        relay_url=args.relay,
        public_relay_url=args.public_relay or args.relay,
        relay_auth_token=(args.relay_auth_token or "").strip() or None,
        state_dir=Path(args.state_dir).expanduser() if args.state_dir else default_state_dir(),
        roots=roots,
        enable_bonjour=not args.no_bonjour,
    )
    if args.name:
        cfg.device_name = args.name

    hub = MacHubServer(cfg)
    await hub.start()

    pairing = hub.get_pairing_payload()
    hub_title = "NoBorders Windows Hub" if sys.platform == "win32" else "NoBorders Mac Hub"
    drive_label = "Explorer WebDAV" if sys.platform == "win32" else "Finder WebDAV"
    print(f"\n================ {hub_title} ================")
    print(f"Hub Name      : {hub.identity.device_name} ({hub.identity.device_id})")
    print(f"Local UI      : http://127.0.0.1:{hub.bound_port}")
    for u in hub.get_lan_urls():
        print(f"LAN / Hotspot : {u}")
    if hub.bound_webdav_port:
        print(f"{drive_label:14}: http://127.0.0.1:{hub.bound_webdav_port}/webdav/")
        if cfg.auto_mount_finder:
            if sys.platform == "win32":
                print("Auto-Mount    : Maps Windows drive letter and opens Explorer on connect")
            else:
                print(f"Finder Drives : {cfg.finder_drives_dir} (auto-mounts when linked)")
    if cfg.relay_url:
        print(f"Relay Tunnel  : {cfg.relay_url} -> /r/{hub.identity.device_id}/")
    print(f"Pairing PIN   : {pairing['pin']}")
    print("===================================================\n")

    if args.open:
        ui_url = f"http://127.0.0.1:{hub.bound_port}"
        if sys.platform == "darwin":
            subprocess.Popen(["open", ui_url])
        elif sys.platform == "win32":
            try:
                os.startfile(ui_url)  # type: ignore[attr-defined]
            except OSError:
                pass
        else:
            subprocess.Popen(["xdg-open", ui_url])

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass

    parent_watch_task: asyncio.Task[None] | None = None
    if args.parent_pid > 0:
        async def _watch_parent() -> None:
            while not stop_ev.is_set():
                await asyncio.sleep(1.5)
                if sys.platform == "win32":
                    try:
                        import ctypes

                        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
                        handle = kernel32.OpenProcess(0x1000, False, int(args.parent_pid))
                        if not handle:
                            stop_ev.set()
                            return
                        try:
                            exit_code = ctypes.c_ulong()
                            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and exit_code.value != 259:
                                stop_ev.set()
                                return
                        finally:
                            kernel32.CloseHandle(handle)
                    except Exception:
                        pass
                    continue
                try:
                    os.kill(args.parent_pid, 0)
                except ProcessLookupError:
                    stop_ev.set()
                    return
                except PermissionError:
                    pass

        parent_watch_task = asyncio.create_task(_watch_parent())

    await stop_ev.wait()
    if parent_watch_task is not None:
        parent_watch_task.cancel()
    await hub.stop()


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

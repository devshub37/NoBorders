"""CLI launcher for the NoBorders cross-network Relay server."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal

from ..core.config import RelayConfig
from ..core.logging_setup import configure_logging
from .relay_server import RelayServer


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Start the NoBorders Cross-Network Relay Server")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument(
        "--auth-token",
        default=os.environ.get("NOBORDERS_RELAY_AUTH_TOKEN") or None,
        help="Optional shared auth token required from Mac Hubs connecting to /ws/relay",
    )
    return p.parse_args(argv)


async def _run(args: argparse.Namespace) -> None:
    cfg = RelayConfig(
        host=args.host,
        port=args.port,
        auth_token=args.auth_token or None,
    )
    logger = configure_logging("relay", state_dir=cfg.state_dir)
    server = RelayServer(cfg)
    await server.start()
    logger.info(
        "NoBorders Relay listening on http://%s:%d (auth_token=%s)",
        args.host,
        server.bound_port,
        "enabled" if cfg.auth_token else "disabled",
    )
    print(f"\nNoBorders Relay listening on http://{args.host}:{server.bound_port}")
    print("Mac Hub flag: --relay ws://<this-host>:" + str(server.bound_port) + "\n")

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass
    await stop_ev.wait()
    await server.stop()


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

"""LAN / Mobile Hotspot IP enumeration, macOS Bonjour advertisement, and UDP discovery."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import shutil
import socket
import subprocess
from dataclasses import dataclass
from typing import Optional


@dataclass
class NetworkInterfaceInfo:
    name: str
    ip: str
    kind: str


def _classify_iface(iface: str, ip: str) -> str:
    if iface.startswith("bridge"):
        return "hotspot_bridge"
    if iface.startswith("utun") or ip.startswith("100."):
        return "vpn_tailscale"
    if iface in {"en0", "en1"}:
        return "wifi_or_lan"
    return "other"


def get_local_ipv4_interfaces() -> list[NetworkInterfaceInfo]:
    """Enumerate active non-loopback IPv4 addresses on macOS/Linux."""
    results: list[NetworkInterfaceInfo] = []
    seen_ips: set[str] = set()

    try:
        out = subprocess.check_output(["ifconfig"], text=True, stderr=subprocess.DEVNULL, timeout=2)
        current_iface = "unknown"
        for line in out.splitlines():
            m_iface = re.match(r"^([a-zA-Z0-9_.:-]+):\s+", line)
            if m_iface:
                current_iface = m_iface.group(1)
                continue
            m_inet = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", line)
            if m_inet:
                ip = m_inet.group(1)
                try:
                    addr = ipaddress.ip_address(ip)
                except ValueError:
                    continue
                if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
                    continue
                if ip not in seen_ips:
                    seen_ips.add(ip)
                    results.append(
                        NetworkInterfaceInfo(
                            name=current_iface,
                            ip=ip,
                            kind=_classify_iface(current_iface, ip),
                        )
                    )
    except Exception:
        pass

    if not results:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            sock.close()
            if ip and not ip.startswith("127."):
                results.append(NetworkInterfaceInfo(name="default", ip=ip, kind="wifi_or_lan"))
        except OSError:
            pass

    priority = {"wifi_or_lan": 0, "hotspot_bridge": 1, "other": 2, "vpn_tailscale": 3}
    results.sort(key=lambda item: (priority.get(item.kind, 9), item.ip))
    return results


class BonjourAdvertiser:
    """Advertises `_noborders._tcp` using macOS built-in `dns-sd`."""

    def __init__(self, service_name: str, port: int, txt_records: dict[str, str] | None = None) -> None:
        self.service_name = service_name
        self.port = port
        self.txt_records = txt_records or {}
        self._proc: Optional[subprocess.Popen[bytes]] = None

    def start(self) -> bool:
        dns_sd = shutil.which("dns-sd")
        if not dns_sd:
            return False
        cmd = [dns_sd, "-R", self.service_name, "_noborders._tcp", "local", str(self.port)]
        for k, v in self.txt_records.items():
            cmd.append(f"{k}={v}")
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            self._proc = None
            return False

    def stop(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, info_provider) -> None:
        self.info_provider = info_provider
        self.transport: Optional[asyncio.DatagramTransport] = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            msg = json.loads(data.decode("utf-8"))
        except Exception:
            return
        if msg.get("discover") == "noborders-v1" and self.transport is not None:
            payload = self.info_provider()
            self.transport.sendto(json.dumps(payload).encode("utf-8"), addr)


class UdpDiscoveryResponder:
    """Lightweight UDP broadcast responder for mobile hotspots where mDNS may be blocked."""

    def __init__(self, port: int, info_provider) -> None:
        self.port = port
        self.info_provider = info_provider
        self._transport: Optional[asyncio.DatagramTransport] = None

    async def start(self) -> bool:
        loop = asyncio.get_running_loop()
        try:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _DiscoveryProtocol(self.info_provider),
                local_addr=("0.0.0.0", self.port),
                allow_broadcast=True,
            )
            self._transport = transport
            return True
        except OSError:
            return False

    def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None


def discover_lan_macs(discovery_port: int = 8767, timeout: float = 0.8) -> list[dict]:
    """Broadcast a discovery probe on the local LAN/Hotspot and collect Mac responses."""
    found: list[dict] = []
    seen: set[str] = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        probe = json.dumps({"discover": "noborders-v1"}).encode("utf-8")
        sock.sendto(probe, ("255.255.255.255", discovery_port))
        while True:
            try:
                data, addr = sock.recvfrom(4096)
                info = json.loads(data.decode("utf-8"))
                did = info.get("device_id") or addr[0]
                if did not in seen:
                    seen.add(did)
                    info["responder_ip"] = addr[0]
                    found.append(info)
            except socket.timeout:
                break
            except Exception:
                continue
    except OSError:
        pass
    finally:
        sock.close()
    return found

"""Explicit, one-shot HTTPS header probe for a user-authorized public endpoint.

Not a web route. No proxy, redirects, credentials, response bodies or persisted
data. The child process is terminated by its parent even if DNS stalls.
"""
from __future__ import annotations

import ipaddress
import json
import math
import re
import socket
import ssl
import subprocess
import sys
import time
from dataclasses import asdict

from .core import Probe, TargetError, parse_target

MAX_HEADER_BYTES = 16 * 1024
# Reject special-purpose IPv4 blocks even where Python versions classify a
# singleton in one of these networks as globally reachable.
SPECIAL = tuple(ipaddress.ip_network(x) for x in (
    "0.0.0.0/8", "100.64.0.0/10", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
))


def target_for_live(url):
    target = parse_target(url)
    if target.scheme != "https" or "?" in url or ":" in target.host:
        raise TargetError("Live mode requires HTTPS and forbids query strings")
    try:
        literal = ipaddress.IPv4Address(target.host)
    except ValueError:
        pass
    else:
        if not public_v4(str(literal)):
            raise TargetError("Non-public IPv4 address")
    # Conservative path characters only; no alternative authority syntax.
    if target.path.startswith("//") or not re.fullmatch(r"/[A-Za-z0-9/._~!$&'()*+,;=:@%-]*", target.path):
        raise TargetError("Unsupported live probe path")
    return target


def public_v4(value):
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return address.is_global and not (
        address.is_private or address.is_loopback or address.is_link_local
        or address.is_multicast or address.is_reserved or address.is_unspecified
        or any(address in network for network in SPECIAL)
    )


def direct_probe(url, timeout, *, resolver=socket.getaddrinfo,
                 socket_factory=socket.socket, context_factory=ssl.create_default_context,
                 timer=time.monotonic):
    """Child-only transport; parent enforces deadline including DNS resolution."""
    started = timer()
    target = target_for_live(url)
    deadline = started + timeout

    def remaining():
        left = deadline - timer()
        if left <= 0:
            raise TimeoutError("Deadline exceeded")
        return left

    try:
        # Ask only for IPv4, reject any unexpected family and every mixed
        # public/private answer; connect an actual AF_INET socket to the
        # selected numeric address. There is no hostname re-resolution.
        records = resolver(target.host, target.port, family=socket.AF_INET,
                           type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        if not records or any(r[0] != socket.AF_INET or not public_v4(r[4][0])
                              or r[4][1] != target.port for r in records):
            raise TargetError("DNS must resolve only to public IPv4 addresses")
        ip = str(ipaddress.IPv4Address(records[0][4][0]))
        context = context_factory()
        with socket_factory(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP) as raw:
            raw.settimeout(remaining())
            raw.connect((ip, target.port))
            raw.settimeout(remaining())
            # TLS verifies the original hostname (including SNI), not the IP.
            with context.wrap_socket(raw, server_hostname=target.host) as channel:
                channel.settimeout(remaining())
                request = (f"HEAD {target.path} HTTP/1.1\r\nHost: {target.host}\r\n"
                           "User-Agent: PulseFixture/0.4\r\nConnection: close\r\n\r\n")
                channel.sendall(request.encode("ascii"))
                data = bytearray()
                while b"\r\n\r\n" not in data:
                    if len(data) >= MAX_HEADER_BYTES:
                        raise ValueError("Header limit exceeded")
                    channel.settimeout(remaining())
                    part = channel.recv(min(1024, MAX_HEADER_BYTES - len(data)))
                    if not part:
                        raise ValueError("Incomplete response")
                    data.extend(part)
                remaining()
                match = re.fullmatch(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [^\r\n]*)?",
                                    bytes(data).split(b"\r\n", 1)[0])
                if not match or int(match[1]) < 200:
                    raise ValueError("Unsupported response status")
                code = int(match[1])
                return Probe(code, (timer()-started)*1000,
                             "HEAD; redirect not followed" if 300 <= code < 400 else "HEAD")
    except (OSError, ValueError) as exc:
        return Probe(None, (timer()-started)*1000, type(exc).__name__)


def bounded_probe(url, timeout=5.0, *, runner=subprocess.run):
    target_for_live(url)
    if not math.isfinite(timeout) or not 0 < timeout <= 10:
        raise ValueError("Timeout must be between 0 and 10 seconds")
    started = time.monotonic()
    try:
        result = runner([sys.executable, "-m", "pulsefixture.live"],
                        input=json.dumps({"url": url, "timeout": timeout}), text=True,
                        capture_output=True, timeout=timeout, check=True)
        return Probe(**json.loads(result.stdout))
    except (subprocess.SubprocessError, ValueError, TypeError, OSError) as exc:
        return Probe(None, (time.monotonic()-started)*1000, type(exc).__name__)


if __name__ == "__main__":
    params = json.loads(sys.stdin.read(4096))
    print(json.dumps(asdict(direct_probe(**params))))

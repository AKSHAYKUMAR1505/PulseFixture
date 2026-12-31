"""URL policy, safe HTTP probe, retry policy and SQLite monitor state."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
import ipaddress
import math
import re
import socket
import sqlite3
import ssl
import time
from urllib.parse import urlsplit, urlunsplit


@dataclass(frozen=True)
class Target:
    url: str
    scheme: str
    host: str
    port: int
    path: str


class TargetError(ValueError):
    """The monitor address is not eligible for public HTTP monitoring."""


def allowed_ip(value: str) -> bool:
    """Reject non-public destinations, including IPv4-mapped IPv6."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def parse_target(url: str) -> Target:
    """Accept only canonical public HTTP(S), no credentials, fragments or ports."""
    if not isinstance(url, str) or len(url) > 2048:
        raise TargetError("URL must be text of at most 2048 characters")
    if not url or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise TargetError("URL cannot contain whitespace or controls")
    if "\\" in url or "#" in url:
        raise TargetError("Backslashes and fragments are not allowed")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise TargetError("Invalid URL") from exc
    if parts.scheme not in ("http", "https") or not host or not parts.netloc:
        raise TargetError("Absolute http:// or https:// URL required")
    if parts.username is not None or parts.password is not None or "%" in host:
        raise TargetError("Credentials and encoded host names are not supported")
    default_port = 443 if parts.scheme == "https" else 80
    if port is not None and port != default_port:
        raise TargetError("Only the scheme's default port is supported")
    host = host.rstrip(".")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise TargetError("Invalid domain name") from exc
        # Restrict names to fully qualified DNS names; malformed numeric forms
        # cannot be reinterpreted by system DNS as alternative IP syntax.
        if (len(host) > 253 or "." not in host
                or not re.search(r"[a-z]", host.rsplit(".", 1)[-1])
                or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                       for label in host.split("."))):
            raise TargetError("Fully qualified public DNS name required")
        if host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".test")):
            raise TargetError("Local or private host names are not supported")
    else:
        if not allowed_ip(host):
            raise TargetError("Non-public IP address")
    # Path and query must already be URL-encoded (do not silently rewrite meaning).
    path = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
    if not path.isascii() or not re.fullmatch(r"[^\x00-\x20\x7f]*", path):
        raise TargetError("Percent-encode non-ASCII path and query characters")
    authority = f"[{host}]" if ":" in host else host
    canonical = urlunsplit((parts.scheme, authority, parts.path or "/", parts.query, ""))
    return Target(canonical, parts.scheme, host, default_port, path)


def resolve_public(target: Target, resolver=socket.getaddrinfo) -> str:
    """Validate every DNS answer and return one vetted address."""
    try:
        records = resolver(target.host, target.port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise TargetError("DNS resolution failed") from exc
    addresses = sorted({row[4][0] for row in records})
    if not addresses or not all(allowed_ip(ip) for ip in addresses):
        raise TargetError("DNS must resolve only to public IPs")
    return addresses[0]


@dataclass(frozen=True)
class Probe:
    status_code: int | None
    latency_ms: float
    detail: str = ""

    @property
    def up(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300

    @property
    def retryable(self) -> bool:
        return self.status_code is None or self.status_code in (408, 429) or self.status_code >= 500


def http_probe(url: str, timeout: float = 5.0, *, resolver=socket.getaddrinfo,
               connect_socket=socket.create_connection, timer=time.monotonic) -> Probe:
    """Fetch headers only. Pin vetted IP; preserve Host/TLS hostname; no redirects/proxies."""
    target = parse_target(url)
    started = timer()
    try:
        ip = resolve_public(target, resolver)
        connection_class = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        kwargs = {"timeout": timeout}
        if target.scheme == "https":
            kwargs["context"] = ssl.create_default_context()
        conn = connection_class(target.host, target.port, **kwargs)
        # HTTPConnection uses this to open its TCP socket. The DNS name is
        # still used for HTTP Host and (HTTPS) SNI/certificate verification.
        # Never permit a second lookup of the untrusted hostname.
        conn._create_connection = lambda _address, *args, **kw: connect_socket((ip, target.port), *args, **kw)
        try:
            conn.request("GET", target.path, headers={
                "User-Agent": "PulseFixture/0.1",
                "Accept": "*/*",
                "Connection": "close",
            })
            response = conn.getresponse()
            code = response.status
            response.close()
            return Probe(code, (timer() - started) * 1000, "redirect not followed" if 300 <= code < 400 else "")
        finally:
            conn.close()
    except (OSError, http.client.HTTPException, TargetError) as exc:
        # Keep errors compact and avoid exposing credentials or attacker data.
        return Probe(None, (timer() - started) * 1000, type(exc).__name__)


def retry_probe(url: str, *, attempt=1, timeout=5.0, backoff=0.25,
                probe=lambda *_: Probe(200, 25.0, "simulated"), sleeper=time.sleep) -> list[Probe]:
    """Return every attempt. A transient failure followed by success is UP."""
    if not (1 <= attempt <= 4 and math.isfinite(timeout) and 0 < timeout <= 30
            and math.isfinite(backoff) and 0 <= backoff <= 10):
        raise ValueError("Invalid attempt, timeout or backoff settings")
    # Validate independently of the injected transport.
    parse_target(url)
    results = []
    for index in range(attempt):
        result = probe(url, timeout)
        results.append(result)
        if result.up or not result.retryable or index == attempt - 1:
            break
        sleeper(backoff * (2 ** index))
    return results


SCHEMA = """
CREATE TABLE IF NOT EXISTS monitors (
    id INTEGER PRIMARY KEY,
    url TEXT UNIQUE NOT NULL,
    state TEXT NOT NULL DEFAULT 'unknown' CHECK(state IN ('unknown','up','down'))
);
CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id),
    checked_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('up','down')),
    status_code INTEGER,
    latency_ms REAL NOT NULL,
    attempts INTEGER NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id),
    check_id INTEGER NOT NULL UNIQUE REFERENCES checks(id),
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('incident','recovery'))
);
"""


class Store:
    """SQLite state machine with atomic check + incident/recovery recording."""
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def add_monitor(self, url: str) -> int:
        url = parse_target(url).url
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO monitors(url) VALUES (?)", (url,))
            return self.db.execute("SELECT id FROM monitors WHERE url=?", (url,)).fetchone()[0]

    def monitor(self, monitor_id: int):
        result = self.db.execute("SELECT * FROM monitors WHERE id=?", (monitor_id,)).fetchone()
        if result is None:
            raise KeyError("Monitor not found")
        return dict(result)

    def record_check(self, monitor_id: int, attempts: list[Probe], *, checked_at: str | None = None,
                     advance_schedule_from: float | None = None,
                     advance_simulation_to: int | None = None):
        """Record a check and advance an optional API schedule/fixture atomically."""
        if not attempts:
            raise ValueError("At least one probe result is required")
        result = attempts[-1]
        checked_at = checked_at or datetime.now(timezone.utc).isoformat()
        next_state = "up" if result.up else "down"
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.monitor(monitor_id)["state"]
            check_id = self.db.execute(
                "INSERT INTO checks(monitor_id, checked_at, state, status_code, latency_ms, attempts, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (monitor_id, checked_at, next_state, result.status_code, result.latency_ms, len(attempts), result.detail[:128])
            ).lastrowid
            event = None
            if next_state == "down" and previous != "down":
                event = "incident"
            elif next_state == "up" and previous == "down":
                event = "recovery"
            if event is not None:
                self.db.execute("INSERT INTO events(monitor_id, check_id, created_at, kind) VALUES (?, ?, ?, ?)",
                                (monitor_id, check_id, checked_at, event))
            self.db.execute("UPDATE monitors SET state=? WHERE id=?", (next_state, monitor_id))
            if advance_schedule_from is not None:
                self.db.execute(
                    "UPDATE schedules SET due_at=?+interval_seconds WHERE monitor_id=?",
                    (advance_schedule_from, monitor_id),
                )
            if advance_simulation_to is not None:
                self.db.execute(
                    "UPDATE simulations SET next_index=? WHERE monitor_id=?",
                    (advance_simulation_to, monitor_id),
                )
        return {"check_id": check_id, "state": next_state, "attempts": len(attempts), "event": event}

    def history(self, monitor_id: int):
        self.monitor(monitor_id)
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM checks WHERE monitor_id=? ORDER BY id", (monitor_id,))]

    def events(self, monitor_id: int):
        self.monitor(monitor_id)
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM events WHERE monitor_id=? ORDER BY id", (monitor_id,))]


def run_check(store: Store, monitor_id: int, **kwargs):
    monitor = store.monitor(monitor_id)
    results = retry_probe(monitor["url"], **kwargs)
    return store.record_check(monitor_id, results)

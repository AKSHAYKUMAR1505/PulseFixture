"""A single endpoint health policy, with reproducible offline fixtures."""
from __future__ import annotations

import json
import math
from pathlib import Path
from .core import Probe

MAX_FIXTURE_BYTES = 4096


def read_fixture(path: str) -> Probe:
    """Load only the bounded, documented synthetic probe result format."""
    with Path(path).open("rb") as handle:
        raw = handle.read(MAX_FIXTURE_BYTES + 1)
    if len(raw) > MAX_FIXTURE_BYTES:
        raise ValueError("Fixture exceeds 4 KiB")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"status_code", "latency_ms"}:
        raise ValueError("Fixture must contain exactly status_code and latency_ms")
    code, latency = data["status_code"], data["latency_ms"]
    if code is not None and (type(code) is not int or not 200 <= code <= 599):
        raise ValueError("Status code must be null or an integer from 200 to 599")
    if type(latency) not in (int, float) or not 0 <= latency <= 600_000:
        raise ValueError("Latency must be between 0 and 600000 milliseconds")
    return Probe(code, float(latency), "fixture")


def evaluate(probe: Probe, *, max_latency_ms: float, expected: tuple[int, ...] = ()) -> dict:
    """Return stable machine-readable policy results; a pass is never uptime proof."""
    if not math.isfinite(max_latency_ms) or not 0 < max_latency_ms <= 600_000:
        raise ValueError("Maximum latency must be in (0, 600000]")
    if any(type(code) is not int or not 200 <= code <= 599 for code in expected):
        raise ValueError("Expected status codes must be integers from 200 to 599")
    if not math.isfinite(probe.latency_ms) or probe.latency_ms < 0:
        raise ValueError("Probe latency must be finite and nonnegative")
    reasons = []
    if probe.status_code is None:
        reasons.append("transport_failure")
    elif (probe.status_code not in expected if expected else not probe.up):
        reasons.append("unexpected_status")
    if probe.latency_ms > max_latency_ms:
        reasons.append("latency_budget_exceeded")
    return {
        "passed": not reasons,
        "status_code": probe.status_code,
        "latency_ms": round(probe.latency_ms, 3),
        "max_latency_ms": max_latency_ms,
        "expected_status": list(expected) if expected else "2xx",
        "reasons": reasons,
    }

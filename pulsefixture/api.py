"""Private, offline-first FastAPI and deterministic worker milestone."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import math
from pathlib import Path
import threading
import time
from typing import Callable

from fastapi import FastAPI, HTTPException, Path as APIPath, Query
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles

from .core import Probe, Store, TargetError, parse_target, retry_probe

SCHEDULE_SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
    monitor_id INTEGER PRIMARY KEY REFERENCES monitors(id),
    interval_seconds INTEGER NOT NULL CHECK(interval_seconds BETWEEN 30 AND 86400),
    due_at REAL NOT NULL
);
"""
MAX_MONITORS = 100


class MonitorInput(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    interval_seconds: int = Field(default=60, ge=30, le=86400, strict=True)


def simulated_probe(_url: str, _timeout: float) -> Probe:
    """Default service never connects to the registered URL."""
    return Probe(200, 25.0, "simulated")


def create_app(db_path: str | Path, *,
               probe: Callable[[str, float], Probe] = simulated_probe,
               clock: Callable[[], float] = time.time) -> FastAPI:
    """One local process only. Tests inject their own transport and clock."""
    if str(db_path) == ":memory:":
        raise ValueError("Use a file database; connections are request scoped")
    app = FastAPI(title="PulseFixture", version="0.2.0",
                  description="Private offline-first learning API")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
    lock = threading.Lock()

    @contextmanager
    def transaction_scope():
        # The same-process worker lock avoids overlapping ticks and
        # check/state writes; never hold a SQLite transaction during a probe.
        with lock:
            store = Store(str(db_path))
            try:
                store.db.executescript(SCHEDULE_SCHEMA)
                yield store
            finally:
                store.close()

    def now() -> float:
        t = clock()
        if not math.isfinite(t):
            raise ValueError("Clock must be finite")
        return t

    def utc(t: float) -> str:
        return datetime.fromtimestamp(t, timezone.utc).isoformat()

    def read_monitor(store: Store, monitor_id: int) -> dict:
        try:
            row = store.monitor(monitor_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Monitor not found")
        schedule = store.db.execute(
            "SELECT interval_seconds, due_at FROM schedules WHERE monitor_id=?",
            (monitor_id,),
        ).fetchone()
        row["interval_seconds"] = schedule["interval_seconds"] if schedule else None
        row["due_at"] = utc(schedule["due_at"]) if schedule else None
        return row

    def perform(store: Store, monitor_id: int) -> dict:
        monitor = read_monitor(store, monitor_id)
        outcomes = retry_probe(monitor["url"], attempt=3, timeout=5,
                               probe=probe, sleeper=lambda _: None)
        # A result and its incident/recovery state are atomic in the
        # Phase 1 engine. Schedule advances from completion, no catch-up burst.
        done = now()
        result = store.record_check(monitor_id, outcomes, checked_at=utc(done))
        with store.db:
            store.db.execute(
                "UPDATE schedules SET due_at=?+interval_seconds WHERE monitor_id=?",
                (done, monitor_id),
            )
        return {"monitor_id": monitor_id, **result}

    @app.get("/health")
    def health():
        return {"status": "ok", "transport": "simulated" if probe is simulated_probe else "injected"}

    @app.post("/monitors")
    def register(body: MonitorInput):
        try:
            url = parse_target(body.url).url
        except TargetError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        with transaction_scope() as store:
            with store.db:
                store.db.execute("BEGIN IMMEDIATE")
                row = store.db.execute("SELECT id FROM monitors WHERE url=?", (url,)).fetchone()
                if row:
                    monitor_id = row["id"]
                else:
                    if store.db.execute("SELECT COUNT(*) FROM monitors").fetchone()[0] >= MAX_MONITORS:
                        raise HTTPException(status_code=409, detail="Monitor limit reached")
                    monitor_id = store.db.execute(
                        "INSERT INTO monitors(url) VALUES (?)", (url,)
                    ).lastrowid
                # Registration is idempotent: a repeat does not change
                # an existing interval or reset its due date.
                existing = store.db.execute("SELECT 1 FROM schedules WHERE monitor_id=?",
                                            (monitor_id,)).fetchone()
                if not existing:
                    store.db.execute(
                        "INSERT INTO schedules VALUES (?, ?, ?)",
                        (monitor_id, body.interval_seconds, now()),
                    )
            return read_monitor(store, monitor_id)

    @app.get("/monitors")
    def monitors():
        with transaction_scope() as store:
            return [read_monitor(store, row["id"]) for row in
                    store.db.execute("SELECT id FROM monitors ORDER BY id LIMIT ?", (MAX_MONITORS,))]

    @app.get("/monitors/{monitor_id}")
    def monitor(monitor_id: int = APIPath(ge=1)):
        with transaction_scope() as store:
            return read_monitor(store, monitor_id)

    @app.post("/monitors/{monitor_id}/check")
    def manual_check(monitor_id: int = APIPath(ge=1)):
        with transaction_scope() as store:
            return perform(store, monitor_id)

    @app.get("/monitors/{monitor_id}/checks")
    def checks(monitor_id: int = APIPath(ge=1), limit: int = Query(50, ge=1, le=100)):
        with transaction_scope() as store:
            read_monitor(store, monitor_id)
            return [dict(row) for row in store.db.execute(
                "SELECT * FROM checks WHERE monitor_id=? ORDER BY id DESC LIMIT ?", (monitor_id, limit)
            )]

    @app.get("/monitors/{monitor_id}/events")
    def events(monitor_id: int = APIPath(ge=1), limit: int = Query(50, ge=1, le=100)):
        with transaction_scope() as store:
            read_monitor(store, monitor_id)
            return [dict(row) for row in store.db.execute(
                "SELECT * FROM events WHERE monitor_id=? ORDER BY id DESC LIMIT ?", (monitor_id, limit)
            )]

    @app.post("/worker/tick")
    def tick(limit: int = Query(10, ge=1, le=10)):
        """Check at most ten due monitors, with deterministic ordering."""
        with transaction_scope() as store:
            due = store.db.execute(
                "SELECT monitor_id FROM schedules WHERE due_at<=? ORDER BY due_at, monitor_id LIMIT ?",
                (now(), limit),
            ).fetchall()
            results = [perform(store, row["monitor_id"]) for row in due]
            return {"processed": len(results), "results": results}

    # Same-origin static dashboard, preserving the existing API routes.
    ui = Path(__file__).resolve().parent.parent / "dashboard" / "dist"
    if not (ui / "index.html").is_file():
        ui = Path(__file__).resolve().parent / "web"
    if (ui / "index.html").is_file():
        app.mount("/dashboard", StaticFiles(directory=ui, html=True), name="dashboard")
    return app


def local_app() -> FastAPI:
    """Uvicorn factory: only simulated traffic, persistent local SQLite."""
    return create_app("pulsefixture_api.sqlite3")

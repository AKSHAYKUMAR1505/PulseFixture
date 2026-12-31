import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from pulsefixture.api import create_app
from pulsefixture.core import Probe, Store


class TestApi(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "monitor.sqlite3"
        self.time = 1000.0
        self.outcomes = iter([Probe(503, 11)] * 6 + [Probe(200, 12)])
        self.calls = []
        def probe(url, timeout):
            self.calls.append((url, timeout))
            return next(self.outcomes)
        self.client = TestClient(create_app(self.db, probe=probe, clock=lambda: self.time))
        self.addCleanup(self.client.close)
        self.addCleanup(self.temp.cleanup)

    def add(self, url="https://example.com/", interval=60):
        response = self.client.post("/monitors", json={"url": url, "interval_seconds": interval})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_monitor_registration_is_canonical_idempotent_and_no_traffic(self):
        first = self.add("https://EXAMPLE.com")
        self.time += 5
        second = self.add("https://example.com/", 120)
        self.assertEqual(first, second)
        self.assertEqual(len(self.client.get("/monitors").json()), 1)
        self.assertEqual(self.calls, [])

    def test_registration_rejects_private_and_invalid_interval(self):
        for url in ("http://127.0.0.1/", "http://localhost/", "file:///etc/passwd",
                    "https://user:pass@example.com/", "http://example.com:8080/"):
            self.assertEqual(self.client.post("/monitors", json={"url": url}).status_code, 422)
        for interval in (1, 86401, 60.5):
            self.assertEqual(self.client.post("/monitors", json={
                "url": "https://example.com/", "interval_seconds": interval
            }).status_code, 422)
        self.assertEqual(self.calls, [])

    def test_due_schedule_deduplicates_incident_and_records_recovery(self):
        self.add()
        first = self.client.post("/worker/tick").json()
        self.assertEqual(first["processed"], 1)
        self.assertEqual(first["results"][0]["event"], "incident")
        self.assertEqual(self.client.post("/worker/tick").json()["processed"], 0)
        self.time += 59
        self.assertEqual(self.client.post("/worker/tick").json()["processed"], 0)
        self.time += 1
        second = self.client.post("/worker/tick").json()
        self.assertIsNone(second["results"][0]["event"])
        self.time += 60
        third = self.client.post("/worker/tick").json()
        self.assertEqual(third["results"][0]["event"], "recovery")
        self.assertEqual([e["kind"] for e in self.client.get("/monitors/1/events").json()],
                         ["recovery", "incident"])
        self.assertEqual([r["attempts"] for r in self.client.get("/monitors/1/checks").json()], [1, 3, 3])
        self.assertEqual(self.client.get("/monitors/1").json()["state"], "up")

    def test_schedule_update_failure_rolls_back_check_and_event(self):
        initial = self.add()
        store = Store(str(self.db))
        try:
            # Fail between the history/state writes and the schedule update.
            with store.db:
                store.db.execute("""
                    CREATE TRIGGER fail_schedule_update
                    BEFORE UPDATE OF due_at ON schedules
                    BEGIN
                        SELECT RAISE(ABORT, 'synthetic schedule update failure');
                    END
                """)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic schedule update failure"):
                self.client.post("/worker/tick")
            self.assertEqual(self.client.get("/monitors/1/checks").json(), [])
            self.assertEqual(self.client.get("/monitors/1/events").json(), [])
            self.assertEqual(self.client.get("/monitors/1").json(), initial)

            with store.db:
                store.db.execute("DROP TRIGGER fail_schedule_update")
        finally:
            store.close()

        self.time += 5
        retry = self.client.post("/worker/tick").json()
        self.assertEqual(retry["processed"], 1)
        self.assertEqual(retry["results"][0]["event"], "incident")
        self.assertEqual(len(self.client.get("/monitors/1/checks").json()), 1)

        # A new app using the same file sees the committed due time, not a
        # duplicate incident or an immediately due check.
        other = TestClient(create_app(self.db, probe=lambda *_: Probe(200, 12),
                                      clock=lambda: self.time))
        self.addCleanup(other.close)
        self.assertEqual(other.post("/worker/tick").json()["processed"], 0)
        self.time += 59
        self.assertEqual(other.post("/worker/tick").json()["processed"], 0)
        self.time += 1
        recovery = other.post("/worker/tick").json()
        self.assertEqual(recovery["results"][0]["event"], "recovery")
        self.assertEqual([event["kind"] for event in other.get("/monitors/1/events").json()],
                         ["recovery", "incident"])
        self.assertEqual(len(other.get("/monitors/1/checks").json()), 2)

    def test_probe_does_not_hold_database_write_lock(self):
        self.add()
        def probe(_url, _timeout):
            db = sqlite3.connect(self.db, timeout=0)
            try:
                db.execute("BEGIN IMMEDIATE")
                db.rollback()
            finally:
                db.close()
            return Probe(200, 25)
        with TestClient(create_app(self.db, probe=probe, clock=lambda: self.time)) as client:
            result = client.post("/worker/tick").json()
            self.assertEqual(result["processed"], 1)
            self.assertEqual(result["results"][0]["state"], "up")

    def test_schedule_persists_across_app_restart(self):
        self.add()
        self.client.post("/worker/tick")
        other = TestClient(create_app(self.db, probe=lambda *_: Probe(200, 1), clock=lambda: self.time))
        self.addCleanup(other.close)
        self.assertEqual(other.post("/worker/tick").json()["processed"], 0)
        self.time += 60
        self.assertEqual(other.post("/worker/tick").json()["results"][0]["event"], "recovery")

    def test_manual_check_postpones_scheduled_check_and_history_limit(self):
        self.add()
        self.assertEqual(self.client.post("/monitors/1/check").json()["event"], "incident")
        self.assertEqual(self.client.post("/worker/tick").json()["processed"], 0)
        self.time += 60
        self.client.post("/worker/tick")
        self.assertEqual(len(self.client.get("/monitors/1/checks?limit=1").json()), 1)
        self.assertEqual(self.client.get("/monitors/1/events?limit=101").status_code, 422)

    def test_worker_limit_and_fifo(self):
        self.add("https://example.com/a")
        self.add("https://example.com/b")
        first = self.client.post("/worker/tick?limit=1").json()
        second = self.client.post("/worker/tick?limit=1").json()
        self.assertEqual(first["results"][0]["monitor_id"], 1)
        self.assertEqual(second["results"][0]["monitor_id"], 2)
        self.assertEqual(self.client.post("/worker/tick?limit=11").status_code, 422)

    def test_host_header_denies_unrecognized_domain(self):
        self.assertEqual(self.client.get("/health", headers={"Host": "example.com"}).status_code, 400)

    def test_get_and_check_missing(self):
        for suffix in ("", "/checks", "/events"):
            self.assertEqual(self.client.get("/monitors/99" + suffix).status_code, 404)
        self.assertEqual(self.client.post("/monitors/99/check").status_code, 404)

    def test_default_transport_is_offline_and_old_records_can_register(self):
        with patch("socket.create_connection", side_effect=AssertionError("network forbidden")), \
             patch("socket.getaddrinfo", side_effect=AssertionError("dns forbidden")):
            store = Store(str(self.db))
            try:
                old_id = store.add_monitor("https://example.com")
            finally:
                store.close()
            with TestClient(create_app(self.db, clock=lambda: self.time)) as client:
                self.assertEqual(client.get("/health").json()["transport"], "simulated")
                self.assertIsNone(client.get(f"/monitors/{old_id}").json()["due_at"])
                self.assertEqual(client.post("/monitors", json={"url":"https://example.com"}).json()["id"], old_id)
                self.assertEqual(client.post("/worker/tick").json()["results"][0]["state"], "up")
                self.assertEqual(client.get(f"/monitors/{old_id}/checks").json()[0]["detail"], "simulated")

    def test_offline_fixture_replays_check_outcomes_across_restart(self):
        url = "https://example.com/outage"
        sequence = ["down", "down", "up"]
        with patch("socket.create_connection", side_effect=AssertionError("network forbidden")), \
             patch("socket.getaddrinfo", side_effect=AssertionError("dns forbidden")):
            with TestClient(create_app(self.db, clock=lambda: self.time)) as client:
                self.assertEqual(client.post("/monitors", json={
                    "url": url, "simulation_sequence": sequence,
                }).status_code, 200)
                first = client.post("/worker/tick").json()["results"][0]
                self.assertEqual((first["state"], first["event"], first["attempts"]), ("down", "incident", 3))
                monitor = client.get("/monitors/1").json()
                self.assertEqual(monitor["simulation"], {"sequence": sequence, "next_index": 1})
                # Duplicate registrations must not reset or replace a fixture.
                duplicate = client.post("/monitors", json={"url": url, "simulation_sequence": ["up"]}).json()
                self.assertEqual(duplicate, monitor)
                # A second monitor keeps the default healthy simulation.
                client.post("/monitors", json={"url": "https://example.com/healthy"})
                self.assertEqual(client.post("/monitors/2/check").json()["state"], "up")

            # A fresh app reads the cursor from SQLite, not process memory.
            self.time += 60
            with TestClient(create_app(self.db, clock=lambda: self.time)) as client:
                second = client.post("/worker/tick?limit=1").json()["results"][0]
                self.assertEqual((second["state"], second["event"], second["attempts"]), ("down", None, 3))
                self.assertEqual(client.get("/monitors/1").json()["simulation"]["next_index"], 2)
                third = client.post("/monitors/1/check").json()
                self.assertEqual((third["state"], third["event"], third["attempts"]), ("up", "recovery", 1))
                # Once exhausted, the final state holds rather than looping.
                fourth = client.post("/monitors/1/check").json()
                self.assertEqual((fourth["state"], fourth["event"]), ("up", None))
                self.assertEqual([e["kind"] for e in client.get("/monitors/1/events").json()],
                                 ["recovery", "incident"])
                self.assertEqual([r["state"] for r in client.get("/monitors/1/checks").json()],
                                 ["up", "up", "down", "down"])

    def test_offline_fixture_strict_bounds_and_injected_transport(self):
        with TestClient(create_app(self.db, clock=lambda: self.time)) as client:
            for sequence in ([], ["up"] * 21, ["DOWN"], [503], "down", [None]):
                with self.subTest(sequence=sequence):
                    response = client.post("/monitors", json={
                        "url": "https://example.com/", "simulation_sequence": sequence,
                    })
                    self.assertEqual(response.status_code, 422)
            self.assertEqual(client.get("/monitors").json(), [])

        # The configurable simulation must not override an injected transport.
        response = self.client.post("/monitors", json={
            "url": "https://example.com/", "simulation_sequence": ["down"],
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/monitors").json(), [])

    def test_offline_fixture_cursor_failure_rolls_back_history_and_schedule(self):
        with TestClient(create_app(self.db, clock=lambda: self.time)) as client:
            initial = client.post("/monitors", json={
                "url": "https://example.com/", "simulation_sequence": ["down", "up"],
            }).json()
            store = Store(str(self.db))
            try:
                with store.db:
                    store.db.execute("""CREATE TRIGGER fail_fixture_progress
                        BEFORE UPDATE OF next_index ON simulations BEGIN
                        SELECT RAISE(ABORT, 'synthetic fixture update failure'); END""")
                with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic fixture update failure"):
                    client.post("/worker/tick")
                self.assertEqual(client.get("/monitors/1").json(), initial)
                self.assertEqual(client.get("/monitors/1/checks").json(), [])
                self.assertEqual(client.get("/monitors/1/events").json(), [])
                with store.db:
                    store.db.execute("DROP TRIGGER fail_fixture_progress")
            finally:
                store.close()
            self.assertEqual(client.post("/worker/tick").json()["results"][0]["event"], "incident")
            self.assertEqual(client.get("/monitors/1").json()["simulation"]["next_index"], 1)
            self.assertEqual(client.post("/worker/tick").json()["processed"], 0)


if __name__ == "__main__":
    unittest.main()

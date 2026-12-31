"""Verify the installed wheel's dashboard and simulated API, outside checkout.

Install the local wheel with its [test] dependencies first, then run
    python -I tests/smoke_installed_dashboard.py

No network endpoints are contacted: TestClient is in-process and the
application's default monitor transport is simulated.
"""
import os
import re
import sys
import tempfile
from importlib.metadata import distribution
from pathlib import Path


def run():
    assert sys.flags.isolated, "Run this smoke check with python -I"
    source_entry = (Path(__file__).resolve().parents[1]
                    / "pulsefixture" / "__init__.py")
    previous_directory = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="PulseFixture dashboard smoke ") as tmp:
        # Restore the working directory before removing the temporary folder
        # (particularly important on Windows).
        os.chdir(tmp)
        try:
            import pulsefixture
            from fastapi.testclient import TestClient
            from pulsefixture.api import create_app

            package = distribution("pulsefixture")
            installed_entry = Path(
                package.locate_file("pulsefixture/__init__.py")
            ).resolve()
            actual_entry = Path(pulsefixture.__file__).resolve()
            assert actual_entry == installed_entry, actual_entry
            assert actual_entry != source_entry.resolve(), (
                "Smoke test imported the source checkout, not the wheel"
            )

            web = actual_entry.parent / "web"
            packaged_files = {str(p).replace("\\", "/") for p in package.files or ()}
            assert "pulsefixture/web/index.html" in packaged_files, (
                "Dashboard index missing from wheel metadata"
            )
            assert (web / "index.html").is_file()
            print(f"PASS: installed package {package.version} (outside checkout)")

            database = Path(tmp) / "wheel verification.sqlite3"
            with TestClient(create_app(database, clock=lambda: 1700000000.0)) as client:
                html = client.get("/dashboard/")
                assert html.status_code == 200, html.status_code
                assert "PulseFixture" in html.text
                assert html.content == (web / "index.html").read_bytes(), (
                    "Dashboard response differs from installed wheel index"
                )
                urls = re.findall(
                    r'(?:src|href)="(/dashboard/assets/[^"]+)"', html.text
                )
                assert len(urls) == 2, urls
                assert {Path(url).suffix for url in urls} == {".css", ".js"}, urls
                for url in urls:
                    relative = Path(url.removeprefix("/dashboard/"))
                    assert ("pulsefixture/web/" + relative.as_posix()) in packaged_files
                    asset = client.get(url)
                    assert asset.status_code == 200, (url, asset.status_code)
                    assert asset.content == (web / relative).read_bytes(), url
                print("PASS: installed dashboard HTML, CSS and JS return HTTP 200 and match wheel bytes")

                health = client.get("/health")
                assert health.status_code == 200, health.status_code
                assert health.json()["transport"] == "simulated"
                empty = client.get("/monitors")
                assert empty.status_code == 200 and empty.json() == [], empty.text
                rejected = client.post(
                    "/monitors",
                    json={"url": "http://127.0.0.1/", "interval_seconds": 60},
                )
                assert rejected.status_code == 422, rejected.text
                registered = client.post(
                    "/monitors",
                    json={"url": "https://example.com/", "interval_seconds": 60},
                )
                assert registered.status_code == 200, registered.text
                monitor = registered.json()
                assert monitor["state"] == "unknown", monitor
                tick = client.post("/worker/tick")
                assert tick.status_code == 200 and tick.json()["processed"] == 1, tick.text
                monitors = client.get("/monitors")
                assert monitors.status_code == 200, monitors.text
                assert len(monitors.json()) == 1 and monitors.json()[0]["state"] == "up"
                history = client.get(f"/monitors/{monitor['id']}/checks")
                assert history.status_code == 200, history.text
                checks = history.json()
                assert len(checks) == 1, checks
                assert checks[0]["detail"] == "simulated", checks
                assert checks[0]["status_code"] == 200, checks
                assert checks[0]["latency_ms"] == 25, checks
                events = client.get(f"/monitors/{monitor['id']}/events")
                assert events.status_code == 200 and events.json() == [], events.text
                assert database.is_file()
                print("PASS: installed API simulated monitor lifecycle, history and empty events")

                fixture = client.post("/monitors", json={
                    "url": "https://example.com/outage",
                    "simulation_sequence": ["down", "down", "up"],
                })
                assert fixture.status_code == 200, fixture.text
                fixture_id = fixture.json()["id"]
                results = [client.post(f"/monitors/{fixture_id}/check").json() for _ in range(3)]
                assert [r["state"] for r in results] == ["down", "down", "up"], results
                assert [r["event"] for r in results] == ["incident", None, "recovery"], results
                assert [e["kind"] for e in client.get(f"/monitors/{fixture_id}/events").json()] == ["recovery", "incident"]
                print("PASS: installed API fixture outage and recovery")
        finally:
            os.chdir(previous_directory)
    print(f"Installed PulseFixture {package.version}: dashboard + API PASS (offline)")


if __name__ == "__main__":
    run()

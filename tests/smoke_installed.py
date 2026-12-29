"""Offline smoke check for the installed console script, not the source tree.

After installing a built wheel in a clean venv, run this script with that
venv's interpreter. It is also suitable for Windows/Linux CI.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile
from importlib.metadata import version


def run():
    launcher = Path(sysconfig.get_path("scripts")) / (
        "pulsefixture.exe" if os.name == "nt" else "pulsefixture"
    )
    if not launcher.is_file():
        raise RuntimeError(f"Install the built PulseFixture wheel first: {launcher}")
    package_version = version("pulsefixture")
    env = os.environ.copy()
    # A caller's PYTHONPATH must not accidentally provide the source package.
    env.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory(prefix="PulseFixture smoke ") as tmp:
        workspace = Path(tmp)
        fixtures = {
            "healthy": {"status_code": 204, "latency_ms": 25},
            "degraded": {"status_code": 503, "latency_ms": 650},
            "explicit": {"status_code": 302, "latency_ms": 50},
        }
        for name, fixture in fixtures.items():
            (workspace / f"{name} fixture.json").write_text(
                json.dumps(fixture), encoding="utf-8"
            )

        def command(*args):
            return subprocess.run(
                [str(launcher), *args], cwd=workspace, env=env, text=True,
                encoding="utf-8", errors="replace", capture_output=True,
                timeout=20,
            )

        installed_version = command("--version")
        assert installed_version.returncode == 0, installed_version.stderr
        assert installed_version.stdout.strip().split()[-1] == package_version
        assert installed_version.stderr == "", installed_version.stderr
        cases = [
            ("healthy", "250", 0, [], []),
            ("degraded", "250", 1, [],
             ["unexpected_status", "latency_budget_exceeded"]),
            ("healthy", "0", 2, [], None),
            ("missing", "250", 2, [], None),
            ("explicit", "250", 0, ["--expect-status", "302"], []),
            ("explicit", "250", 1, ["--expect-status", "204"],
             ["unexpected_status"]),
        ]
        for name, latency, expected_code, flags, reasons in cases:
            response = command(
                "gate", "--fixture", str(workspace / f"{name} fixture.json"),
                "--max-latency-ms", latency, *flags,
            )
            assert response.returncode == expected_code, (
                name, expected_code, response.returncode,
                response.stdout, response.stderr,
            )
            if reasons is None:
                assert response.stdout == "", response.stdout
                assert "error:" in response.stderr, response.stderr
            else:
                result = json.loads(response.stdout)
                assert result["mode"] == "offline_fixture", result
                assert result["passed"] is (expected_code == 0), result
                assert result["reasons"] == reasons, result
                assert response.stderr == "", response.stderr
            print(f"PASS: {name} / expected exit {expected_code}")
        assert not (workspace / "pulsefixture.sqlite3").exists()
    print(f"Installed PulseFixture {package_version}: version + six gates PASS (offline)")


if __name__ == "__main__":
    run()

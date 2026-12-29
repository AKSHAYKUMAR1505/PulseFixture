import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from pulsefixture import __version__
from pulsefixture.core import Probe
from pulsefixture.gate import evaluate, read_fixture
from pulsefixture.__main__ import main


class GatePolicyTests(unittest.TestCase):
    def test_default_success_and_boundary(self):
        self.assertTrue(evaluate(Probe(204, 250), max_latency_ms=250)["passed"])
        self.assertFalse(evaluate(Probe(204, 250.001), max_latency_ms=250)["passed"])

    def test_two_failure_reasons(self):
        outcome = evaluate(Probe(503, 501), max_latency_ms=500)
        self.assertEqual(outcome["reasons"], ["unexpected_status", "latency_budget_exceeded"])
        self.assertFalse(outcome["passed"])

    def test_transport_failure(self):
        self.assertEqual(evaluate(Probe(None, 50), max_latency_ms=500)["reasons"],
                         ["transport_failure"])

    def test_explicit_expected_status(self):
        self.assertTrue(evaluate(Probe(302, 50), max_latency_ms=100, expected=(302,))["passed"])
        self.assertFalse(evaluate(Probe(200, 50), max_latency_ms=100, expected=(204,))["passed"])

    def test_invalid_policy(self):
        for budget in (0, -1, float("nan"), float("inf"), 600001):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                evaluate(Probe(200, 0), max_latency_ms=budget)
        with self.assertRaises(ValueError):
            evaluate(Probe(200, 0), max_latency_ms=5, expected=(True,))
        with self.assertRaises(ValueError):
            evaluate(Probe(200, float("nan")), max_latency_ms=5)


class GateFixtureTests(unittest.TestCase):
    def test_fixture_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            path.write_text('{"status_code": null, "latency_ms": 20}')
            self.assertIsNone(read_fixture(str(path)).status_code)
            for content in ('[]', '{"status_code": true,"latency_ms":0}',
                            '{"status_code": 200,"latency_ms": true}',
                            '{"status_code": 99,"latency_ms": 2}',
                            '{"status_code": 200,"latency_ms": NaN}',
                            '{"status_code": 200,"latency_ms": Infinity}',
                            '{"status_code": 200,"latency_ms": -1}',
                            '{"status_code": 200,"latency_ms": 1,"secret":"x"}',
                            " " * 4097, "not JSON"):
                with self.subTest(content=content[:50]), self.assertRaises(ValueError):
                    path.write_text(content)
                    read_fixture(str(path))

    def test_version_without_subcommand(self):
        response = subprocess.run([sys.executable, "-m", "pulsefixture", "--version"],
                                  text=True, capture_output=True, timeout=5)
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual(response.stdout.strip(), "pulsefixture " + __version__)
        self.assertEqual(response.stderr, "")

    def test_cli_fixture_pass_fail_and_bad_input(self):
        cases = (("healthy.json", "250", 0), ("degraded.json", "250", 1),
                 ("healthy.json", "0", 2), ("missing.json", "250", 2))
        for name, budget, rc in cases:
            with self.subTest(name=name,budget=budget):
                response = subprocess.run([sys.executable,"-m","pulsefixture","gate","--fixture",
                                           str(Path(__file__).resolve().parents[1]/"examples"/name),
                                           "--max-latency-ms",budget],
                                          text=True,capture_output=True,timeout=5)
                self.assertEqual(response.returncode,rc,response.stderr)
                if rc != 2:
                    data=json.loads(response.stdout)
                    self.assertEqual(data["mode"],"offline_fixture")
                    self.assertEqual(data["passed"],rc == 0)

    def test_fixture_never_dispatches_live_probe(self):
        argv=["pulsefixture","gate","--fixture",str(Path(__file__).resolve().parents[1]/"examples"/"healthy.json"),
              "--max-latency-ms","250"]
        with patch("sys.argv",argv), patch("pulsefixture.__main__.bounded_probe") as probe, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(),0)
            probe.assert_not_called()

    def test_url_requires_confirmation_and_invalid_policy_prevents_dispatch(self):
        cases = [
            ["--url","https://example.com/","--max-latency-ms","250"],
            ["--url","https://example.com/","--confirm-authorized","--max-latency-ms","NaN"],
            ["--url","https://example.com/","--confirm-authorized","--max-latency-ms","250","--expect-status","10"],
        ]
        for args in cases:
            with patch("sys.argv",["pulsefixture","gate",*args]), patch("pulsefixture.__main__.bounded_probe") as probe, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    main()
                self.assertEqual(error.exception.code,2)
                probe.assert_not_called()

    def test_live_dispatch_is_one_injected_probe(self):
        args=["pulsefixture","gate","--url","https://example.com/health","--confirm-authorized",
              "--max-latency-ms","250","--timeout","3"]
        with patch("sys.argv",args), patch("pulsefixture.__main__.bounded_probe",return_value=Probe(204,120)) as probe, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(),0)
            probe.assert_called_once_with("https://example.com/health",3)
            self.assertEqual(json.loads(output.getvalue())["mode"],"authorized_live_head")

    def test_installed_assets_match_source_build(self):
        root=Path(__file__).resolve().parents[1]
        source=root/"dashboard"/"dist"
        packaged=root/"pulsefixture"/"web"
        expected={p.relative_to(source):p.read_bytes() for p in source.rglob("*") if p.is_file()}
        actual={p.relative_to(packaged):p.read_bytes() for p in packaged.rglob("*") if p.is_file()}
        self.assertTrue(expected)
        self.assertEqual(actual,expected)

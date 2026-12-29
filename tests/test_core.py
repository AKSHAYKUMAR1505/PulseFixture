import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pulsefixture.core import (Probe, Store, TargetError, allowed_ip, http_probe,
                           parse_target, resolve_public, retry_probe, run_check)

PUBLIC = "93.184.216.34"

def records(*addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in addresses]


class TargetTests(unittest.TestCase):
    def test_normalizes_safe_target(self):
        target = parse_target("https://EXAMPLE.com:443/health?check=1")
        self.assertEqual(target.url, "https://example.com/health?check=1")
        self.assertEqual(target.path, "/health?check=1")
        self.assertEqual(target.port, 443)

    def test_rejects_unsafe_targets(self):
        for value in ("file:///etc/passwd", "http://localhost", "http://127.0.0.1",
                      "http://10.0.0.1", "http://169.254.169.254", "http://[::1]",
                      "http://[::ffff:127.0.0.1]", "http://2130706433",
                      "http://0x7f000001", "http://0177.0.0.1", "https://user:pass@example.com/",
                      "https://example.com:8080", "https://example.com/#fragment",
                      "https://example.com\\@evil.example", "https://corp.internal",
                      "https://example.com/hello world"):
            with self.subTest(value=value), self.assertRaises(TargetError):
                parse_target(value)

    def test_special_addresses(self):
        for value in ["100.64.0.1", "0.0.0.0", "224.0.0.1", "192.0.2.1",
                      "fc00::1", "fe80::1", "::ffff:10.0.0.1"]:
            self.assertFalse(allowed_ip(value), value)
        self.assertTrue(allowed_ip(PUBLIC))

    def test_all_dns_answers_must_be_public(self):
        target = parse_target("https://example.com/")
        self.assertEqual(resolve_public(target, lambda *_a, **_kw: records(PUBLIC)), PUBLIC)
        with self.assertRaises(TargetError):
            resolve_public(target, lambda *_a, **_kw: records(PUBLIC, "127.0.0.1"))

    def test_pins_vetted_address_and_does_not_follow_redirect(self):
        conn = Mock()
        response = Mock(status=302)
        conn.getresponse.return_value = response
        dial = Mock()
        conn.request.side_effect = lambda *_a, **_kw: conn._create_connection(("example.com", 443), 5.0)
        with patch("pulsefixture.core.http.client.HTTPSConnection", return_value=conn) as constructor:
            result = http_probe("https://example.com/", resolver=lambda *_a, **_kw: records(PUBLIC),
                                connect_socket=dial)
        dial.assert_called_once_with((PUBLIC, 443), 5.0)
        self.assertEqual(constructor.call_args.args, ("example.com", 443))
        conn.request.assert_called_once()
        self.assertFalse(result.up)
        self.assertFalse(result.retryable)

    def test_mixed_dns_does_not_connect(self):
        with patch("pulsefixture.core.http.client.HTTPSConnection") as constructor:
            result = http_probe("https://example.com/", resolver=lambda *_a, **_kw: records(PUBLIC, "127.0.0.1"))
        self.assertFalse(result.up)
        constructor.assert_not_called()

    def test_http_timeout_is_forwarded_and_classified(self):
        conn = Mock()
        conn.request.side_effect = TimeoutError("opaque detail")
        with patch("pulsefixture.core.http.client.HTTPConnection", return_value=conn) as constructor:
            result = http_probe("http://example.com/", timeout=2.5,
                                resolver=lambda *_a, **_kw: records(PUBLIC))
        self.assertEqual(constructor.call_args.kwargs["timeout"], 2.5)
        self.assertEqual(result.detail, "TimeoutError")
        self.assertTrue(result.retryable)
        conn.close.assert_called_once()


class RetryTests(unittest.TestCase):
    def test_transient_recovery_uses_backoff(self):
        probe = Mock(side_effect=[Probe(None, 500), Probe(503, 35), Probe(200, 42)])
        sleep = Mock()
        results = retry_probe("https://example.com", attempt=3, timeout=2, backoff=0.25,
                              probe=probe, sleeper=sleep)
        self.assertTrue(results[-1].up)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.25, 0.5])
        self.assertEqual(probe.call_count, 3)

    def test_nonretryable_failure_stops(self):
        probe = Mock(return_value=Probe(404, 20))
        sleep = Mock()
        results = retry_probe("https://example.com", attempt=4, probe=probe, sleeper=sleep)
        self.assertFalse(results[-1].up)
        self.assertEqual(len(results), 1)
        sleep.assert_not_called()


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.id = self.store.add_monitor("https://example.com/")

    def tearDown(self):
        self.store.close()

    def test_deduplicate_monitor(self):
        self.assertEqual(self.id, self.store.add_monitor("https://EXAMPLE.com:443"))

    def test_incident_and_recovery_deduplication(self):
        outcomes = [200, 503, 503, 200, 200, 503]
        events = []
        for code in outcomes:
            r = run_check(self.store, self.id, probe=lambda *_: Probe(code, 1), sleeper=lambda *_: None)
            events.append(r["event"])
        self.assertEqual(events, [None, "incident", None, "recovery", None, "incident"])
        self.assertEqual([e["kind"] for e in self.store.events(self.id)], ["incident", "recovery", "incident"])
        self.assertEqual(len(self.store.history(self.id)), len(outcomes))

    def test_success_after_retry_does_not_create_incident(self):
        probe = Mock(side_effect=[Probe(None, 500), Probe(200, 32)])
        r = run_check(self.store, self.id, attempt=2, probe=probe, sleeper=lambda *_: None)
        self.assertEqual(r["state"], "up")
        self.assertEqual(r["attempts"], 2)
        self.assertIsNone(r["event"])
        self.assertEqual(self.store.events(self.id), [])

    def test_persistence_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "state.sqlite3")
            store = Store(path)
            mid = store.add_monitor("https://example.com")
            store.record_check(mid, [Probe(503, 10)])
            store.close()
            store = Store(path)
            try:
                r = store.record_check(mid, [Probe(503, 10)])
                self.assertIsNone(r["event"])
                self.assertEqual(len(store.events(mid)), 1)
                r = store.record_check(mid, [Probe(200, 12)])
                self.assertEqual(r["event"], "recovery")
            finally:
                store.close()

    def test_missing_monitor_transaction_rolls_back(self):
        with self.assertRaises(KeyError):
            self.store.record_check(999, [Probe(200, 20)])
        self.assertEqual(self.store.record_check(self.id, [Probe(200, 20)])["state"], "up")


if __name__ == "__main__":
    unittest.main()

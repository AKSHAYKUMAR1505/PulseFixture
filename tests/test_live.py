import json
import socket
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

from pulsefixture.core import TargetError, retry_probe
from pulsefixture.live import MAX_HEADER_BYTES, target_for_live, public_v4, direct_probe, bounded_probe

def record(ip, port=443):
    return socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port)

class LiveTests(unittest.TestCase):
    def setUp(self):
        self.raw = MagicMock()
        self.raw.__enter__.return_value = self.raw
        self.channel = MagicMock()
        self.channel.__enter__.return_value = self.channel
        self.context = MagicMock()
        self.context.wrap_socket.return_value = self.channel
        self.factory = MagicMock(return_value=self.raw)
        self.resolve = MagicMock(return_value=[record("8.8.8.8")])

    def probe(self, url="https://example.com/health", timeout=5):
        return direct_probe(url, timeout, resolver=self.resolve, socket_factory=self.factory,
                            context_factory=lambda: self.context)

    def test_policy_and_special_addresses(self):
        for url in ("http://example.com/", "https://user@example.com/", "https://example.com:8443/",
                    "https://example.com/?x=1", "https://example.com/?", "https://example.com//evil",
                    "https://127.0.0.1/", "https://[::1]/", "https://[2606:4700:4700::1111]/",
                    "https://192.0.0.9/", "https://host.local/"):
            with self.subTest(url=url), self.assertRaises(TargetError):
                target_for_live(url)
        for ip in ("127.0.0.1", "169.254.169.254", "10.0.0.1","172.16.0.1","192.168.0.1",
                   "100.64.0.1", "192.0.0.9", "192.0.2.1", "224.0.0.1", "240.0.0.1","::ffff:8.8.8.8"):
            self.assertFalse(public_v4(ip), ip)
        self.assertTrue(public_v4("8.8.8.8"))

    def test_mixed_dns_rejected_before_socket(self):
        self.resolve.return_value = [record("8.8.8.8"), record("127.0.0.1")]
        result = self.probe()
        self.assertIsNone(result.status_code)
        self.factory.assert_not_called()

    def test_dns_port_mismatch_rejected(self):
        self.resolve.return_value = [record("8.8.8.8", 80)]
        self.assertIsNone(self.probe().status_code)
        self.factory.assert_not_called()

    def test_pinned_socket_original_tls_hostname_and_head(self):
        self.channel.recv.side_effect = [b"HTTP/1.1 200 OK\r\nContent-Type: x\r\n", b"\r\n"]
        result = self.probe()
        self.assertEqual(result.status_code, 200)
        self.resolve.assert_called_once_with("example.com", 443, family=socket.AF_INET,
                                            type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        self.factory.assert_called_once_with(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP)
        self.raw.connect.assert_called_once_with(("8.8.8.8",443))
        self.context.wrap_socket.assert_called_once_with(self.raw, server_hostname="example.com")
        data = self.channel.sendall.call_args.args[0]
        self.assertTrue(data.startswith(b"HEAD /health HTTP/1.1\r\nHost: example.com\r\n"))
        self.channel.sendall.assert_called_once()

    def test_redirect_never_followed(self):
        self.channel.recv.return_value = b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1/\r\n\r\n"
        result = self.probe()
        self.assertEqual(result.status_code, 302)
        self.assertIn("not followed",result.detail)
        self.resolve.assert_called_once()
        self.raw.connect.assert_called_once()
        self.channel.sendall.assert_called_once()

    def test_header_limit(self):
        self.channel.recv.side_effect = lambda n: b"x"*n
        self.assertIsNone(self.probe().status_code)
        self.assertEqual(sum(c.args[0] for c in self.channel.recv.call_args_list), MAX_HEADER_BYTES)

    def test_timeout_child_and_arguments(self):
        runner = MagicMock(side_effect=subprocess.TimeoutExpired("child", 1))
        result = bounded_probe("https://example.com/", 1, runner=runner)
        self.assertIsNone(result.status_code)
        self.assertEqual(result.detail, "TimeoutExpired")
        self.assertEqual(runner.call_args.kwargs["timeout"], 1)
        for timeout in (0, -1, float("inf"),float("nan"),11):
            with self.assertRaises(ValueError):
                bounded_probe("https://example.com/",timeout,runner=runner)

    def test_default_core_never_probes_network(self):
        with patch("socket.socket",side_effect=AssertionError("network used")):
            self.assertEqual(retry_probe("https://example.com/")[0].detail,"simulated")

    def test_cli_requires_confirmation_and_rejects_private_target(self):
        for args in (["probe","https://example.com/"],["probe","https://127.0.0.1/","--confirm-authorized"]):
            result=subprocess.run([sys.executable,"-m","pulsefixture",*args],capture_output=True,text=True,timeout=5)
            self.assertNotEqual(result.returncode,0)

if __name__ == "__main__":
    unittest.main()

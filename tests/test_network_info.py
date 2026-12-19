import socket
import subprocess
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from stream_helper_core import network_info as net


class NetworkInfoTests(TestCase):
    def test_windows_names_order_and_duplicates(self):
        output = """
Ethernet adapter Ethernet:
   IPv4 Address. . . . . . . . . . . : 192.168.0.15
   IPv4 Address. . . . . . . . . . . : 192.168.0.15
   IPv4 Address. . . . . . . . . . . : 169.254.0.8
   IPv4 Address. . . . . . . . . . . : 127.0.0.1
   IPv4 Address. . . . . . . . . . . : 999.2.3.4
イーサネット アダプター LAN:
   IPv4 アドレス . . . . . . . . . . : 10.1.2.3(優先)
"""
        with patch.object(net.sys, "platform", "win32"), patch.object(
            net.subprocess, "run", return_value=SimpleNamespace(stdout=output)
        ) as run, patch.object(net, "_fallback_local_ipv4_addresses") as fallback:
            self.assertEqual(net.get_local_ipv4_interfaces(), [
                net.NetworkInterface("イーサネット アダプター LAN", "10.1.2.3"),
                net.NetworkInterface("Ethernet adapter Ethernet", "192.168.0.15"),
            ])
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], ["ipconfig"])
            self.assertEqual(run.call_args.kwargs["timeout"], 3)
            fallback.assert_not_called()

    def test_windows_timeout_uses_host_addresses(self):
        with patch.object(net.sys, "platform", "win32"), patch.object(
            net.subprocess, "run", side_effect=subprocess.TimeoutExpired("ipconfig", 3)
        ), patch.object(net.socket, "gethostname", return_value="test"), patch.object(
            net.socket, "getaddrinfo", return_value=[
                (socket.AF_INET, 0, 0, "", (addr, 0))
                for addr in ("127.0.0.1", "10.0.0.2", "10.0.0.2", "169.254.1.9")
            ]
        ), patch.object(net.socket, "socket") as udp:
            self.assertEqual(net.get_local_ipv4_addresses(), ["10.0.0.2"])
            udp.assert_not_called()

    def test_without_dns_uses_route_or_returns_empty(self):
        with patch.object(net.sys, "platform", "linux"), patch.object(
            net.socket, "gethostname", side_effect=OSError
        ), patch.object(net.socket, "socket") as udp:
            sock = udp.return_value.__enter__.return_value
            sock.getsockname.return_value = ("10.1.2.3", 1234)
            self.assertEqual(net.get_local_ipv4_interfaces(), [
                net.NetworkInterface("10.1.2.3", "10.1.2.3")
            ])
            sock.connect.side_effect = OSError
            self.assertEqual(net.get_local_ipv4_interfaces(), [])

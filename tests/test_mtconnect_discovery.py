import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mtconnect import discovery
from mtconnect.network import _normalize_interface_records


class NetworkDetectionTests(unittest.TestCase):
    def test_normalizes_active_private_interfaces_and_ignores_public_or_loopback(self):
        networks = _normalize_interface_records([
            {"IPAddress": "192.168.10.23", "PrefixLength": 24},
            {"IPAddress": "10.12.4.8", "PrefixLength": 24},
            {"IPAddress": "127.0.0.1", "PrefixLength": 8},
            {"IPAddress": "169.254.10.2", "PrefixLength": 16},
            {"IPAddress": "8.8.8.8", "PrefixLength": 24},
        ])
        self.assertEqual(networks, ["10.12.4.0/24", "192.168.10.0/24"])


    def test_physical_ethernet_network_is_prioritized_over_wifi(self):
        networks = _normalize_interface_records([
            {"IPAddress": "10.143.157.172", "PrefixLength": 24, "InterfaceAlias": "Wi-Fi"},
            {"IPAddress": "192.168.214.100", "PrefixLength": 24, "InterfaceAlias": "Ethernet"},
        ])
        self.assertEqual(networks, ["192.168.214.0/24", "10.143.157.0/24"])

    def test_overlapping_networks_are_collapsed(self):
        result = discovery._normalize_networks(["10.20.0.0/24", "10.20.1.0/24"])
        self.assertEqual([str(item) for item in result], ["10.20.0.0/23"])

    def test_auto_discovery_uses_detected_local_networks(self):
        with patch.object(discovery, "get_local_ipv4_networks", return_value=["192.168.50.0/29"]), \
             patch.object(discovery, "_scan_host", side_effect=lambda ip, *_args: {
                 "ip": ip, "is_okuma": True
             }):
            results = discovery.discover_agents(connect_timeout=0.01, request_timeout=0.01)
        self.assertEqual(len(results), 6)
        self.assertEqual({item["ip"] for item in results}, {
            "192.168.50.1", "192.168.50.2", "192.168.50.3",
            "192.168.50.4", "192.168.50.5", "192.168.50.6",
        })


    def test_auto_network_order_is_preserved_after_collapsing(self):
        result = discovery._normalize_networks([
            "192.168.214.0/24",
            "10.143.157.0/24",
        ])
        self.assertEqual([str(item) for item in result], ["192.168.214.0/24", "10.143.157.0/24"])

    def test_scan_rejects_public_networks(self):
        with self.assertRaisesRegex(ValueError, "privadas"):
            discovery.discover_agents("8.8.8.0/24")

    def test_on_result_callback_reports_each_device_before_discovery_returns(self):
        callback_results = []
        fake_results = {
            "192.168.50.1": {"ip": "192.168.50.1", "is_okuma": True},
            "192.168.50.2": {"ip": "192.168.50.2", "is_okuma": True},
            "192.168.50.3": {"ip": "192.168.50.3", "is_okuma": True},
            "192.168.50.4": {"ip": "192.168.50.4", "is_okuma": True},
            "192.168.50.5": {"ip": "192.168.50.5", "is_okuma": True},
            "192.168.50.6": {"ip": "192.168.50.6", "is_okuma": True},
        }
        with patch.object(discovery, "get_local_ipv4_networks", return_value=["192.168.50.0/29"]), \
             patch.object(discovery, "_scan_host", side_effect=lambda ip, *_args: fake_results.get(ip)):
            results = discovery.discover_agents(
                connect_timeout=0.01,
                request_timeout=0.01,
                on_result=callback_results.append,
            )
        self.assertEqual({item["ip"] for item in callback_results}, set(fake_results))
        self.assertEqual({item["ip"] for item in results}, set(fake_results))
        self.assertEqual(len(callback_results), len(results))

    def test_callback_failure_does_not_cancel_scan(self):
        with patch.object(discovery, "get_local_ipv4_networks", return_value=["192.168.60.0/30"]), \
             patch.object(discovery, "_scan_host", side_effect=lambda ip, *_args: {"ip": ip, "is_okuma": True}):
            results = discovery.discover_agents(
                connect_timeout=0.01,
                request_timeout=0.01,
                on_result=lambda _item: (_ for _ in ()).throw(RuntimeError("UI callback error")),
            )
        self.assertEqual(len(results), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

import unittest

from ui.main_window import bridge_health_is_connected


class BridgeHealthStatusTests(unittest.TestCase):
    def test_connected_requires_ok_initialized_and_listener(self):
        health = {"ok": True, "initialized": True, "listener_running": True}
        self.assertTrue(bridge_health_is_connected(health))

    def test_incomplete_or_down_bridge_is_not_connected(self):
        cases = [
            {"ok": False, "initialized": True, "listener_running": True},
            {"ok": True, "initialized": False, "listener_running": True},
            {"ok": True, "initialized": True, "listener_running": False},
            {"ok": True, "initialized": True},
            {},
        ]
        for health in cases:
            with self.subTest(health=health):
                self.assertFalse(bridge_health_is_connected(health))

    def test_truthy_strings_are_not_accepted_as_health_booleans(self):
        health = {"ok": "true", "initialized": True, "listener_running": True}
        self.assertFalse(bridge_health_is_connected(health))


if __name__ == "__main__":
    unittest.main()

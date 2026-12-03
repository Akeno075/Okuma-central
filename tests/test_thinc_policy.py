import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from thinc.policy import PolicyError, confirmation_phrase, validate_write_permission


class ThincWritePolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = {
            "version": 1,
            "enabled": True,
            "machine_ip": "192.0.2.23",
            "subsystem": "NC_AL",
            "rules": [{
                "index": 30,
                "enabled": True,
                "min": -5,
                "max": 5,
                "reason": "Variable de prueba aprobada por IngenierÃ­a",
            }],
        }

    def test_exact_machine_and_rule_allowed(self):
        rule = validate_write_permission(
            self.policy, "192.0.2.23", "NC_AL", 30, 2.5
        )
        self.assertEqual(rule["index"], 30)

    def test_default_disabled_policy_blocks(self):
        policy = dict(self.policy, enabled=False)
        with self.assertRaises(PolicyError):
            validate_write_permission(policy, "192.0.2.23", "NC_AL", 30, 1)

    def test_other_machine_is_blocked(self):
        with self.assertRaises(PolicyError):
            validate_write_permission(self.policy, "192.0.2.24", "NC_AL", 30, 1)

    def test_other_subsystem_is_blocked(self):
        with self.assertRaises(PolicyError):
            validate_write_permission(self.policy, "192.0.2.23", "NC_AR", 30, 1)

    def test_unlisted_index_is_blocked(self):
        with self.assertRaises(PolicyError):
            validate_write_permission(self.policy, "192.0.2.23", "NC_AL", 29, 1)

    def test_out_of_range_value_is_blocked(self):
        with self.assertRaises(PolicyError):
            validate_write_permission(self.policy, "192.0.2.23", "NC_AL", 30, 6)

    def test_non_finite_value_is_blocked(self):
        with self.assertRaises(PolicyError):
            validate_write_permission(self.policy, "192.0.2.23", "NC_AL", 30, float("nan"))

    def test_rule_requires_reason(self):
        self.policy["rules"][0]["reason"] = ""
        with self.assertRaises(PolicyError):
            validate_write_permission(self.policy, "192.0.2.23", "NC_AL", 30, 1)

    def test_confirmation_phrase_is_machine_specific(self):
        self.assertEqual(
            confirmation_phrase("192.0.2.23", "NC_AL", 30),
            "ESCRIBIR 192.0.2.23 NC_AL CV30",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)


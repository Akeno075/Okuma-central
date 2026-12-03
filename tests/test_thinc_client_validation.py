import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from thinc.bridge_client import ThincBridgeClient


class ThincClientValidationTests(unittest.TestCase):
    def test_positive_integer_index_is_accepted(self):
        self.assertEqual(ThincBridgeClient._validate_index(30), 30)

    def test_zero_and_negative_indexes_are_rejected(self):
        for value in (0, -1):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    ThincBridgeClient._validate_index(value)

    def test_non_integer_indexes_are_rejected(self):
        for value in (True, 1.5, "30", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    ThincBridgeClient._validate_index(value)


if __name__ == "__main__":
    unittest.main(verbosity=2)

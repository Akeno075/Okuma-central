import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from ui.common_variables_layout import pair_variables_for_table


class CommonVariableLayoutTests(unittest.TestCase):
    def test_pairs_variables_side_by_side_preserving_order(self):
        variables = [
            {"variable": f"CV{index}", "value": str(index)}
            for index in range(1, 5)
        ]
        rows = pair_variables_for_table(variables)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0]["variable"], "CV1")
        self.assertEqual(rows[0][1]["variable"], "CV2")
        self.assertEqual(rows[1][0]["variable"], "CV3")
        self.assertEqual(rows[1][1]["variable"], "CV4")

    def test_odd_number_leaves_second_pair_empty(self):
        variables = [
            {"variable": f"CV{index}", "value": str(index)}
            for index in range(1, 4)
        ]
        rows = pair_variables_for_table(variables)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0]["variable"], "CV3")
        self.assertIsNone(rows[1][1])

    def test_empty_list_returns_no_rows(self):
        self.assertEqual(pair_variables_for_table([]), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

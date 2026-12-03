import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ui.main_window import extract_condition_summary


class ConditionSummaryTests(unittest.TestCase):
    def test_fault_is_prioritized_and_message_is_readable(self):
        observations = [
            {"category": "CONDITION", "xml_tag": "Normal", "name": "Door", "value": "OK"},
            {"category": "CONDITION", "xml_tag": "Fault", "name": "Alarm", "value": "Fault", "details": "nativeCode=E123; Message=Presión baja"},
        ]
        result = extract_condition_summary(observations)
        self.assertEqual(result["status"], "FALLA")
        self.assertEqual(result["severity"], "fault")
        self.assertEqual(result["count"], 2)
        self.assertIn("E123", result["detail"])
        self.assertIn("Presión baja", result["detail"])

    def test_warning_is_reported(self):
        result = extract_condition_summary([
            {"category": "CONDITION", "xml_tag": "Warning", "name": "Temp", "value": "High"}
        ])
        self.assertEqual(result["status"], "ADVERTENCIA")

    def test_no_condition_does_not_claim_no_alarm(self):
        result = extract_condition_summary([])
        self.assertEqual(result["status"], "SIN DATOS")
        self.assertIn("no confirma", result["detail"])


if __name__ == "__main__":
    unittest.main()

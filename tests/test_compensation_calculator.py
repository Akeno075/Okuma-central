import unittest
from decimal import Decimal

from ui.compensation_calculator import (
    CompensationInputError,
    calculate_difference,
    evaluate_tolerance,
    format_decimal,
    parse_measurement,
)


class CompensationCalculatorTests(unittest.TestCase):
    def test_x_difference_is_diametral_target_minus_measurement(self):
        result = calculate_difference("25.00", "25.12", "X")
        self.assertEqual(result, Decimal("-0.12"))

    def test_z_difference_can_be_positive(self):
        result = calculate_difference("10.5", "10.2", "Z")
        self.assertEqual(result, Decimal("0.3"))

    def test_comma_decimal_is_accepted(self):
        self.assertEqual(parse_measurement("12,375", "objetivo X"), Decimal("12.375"))

    def test_non_finite_values_are_rejected(self):
        for value in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(value=value):
                with self.assertRaises(CompensationInputError):
                    parse_measurement(value, "medición X")

    def test_empty_and_non_numeric_values_are_rejected(self):
        for value in ("", "   ", "abc"):
            with self.subTest(value=value):
                with self.assertRaises(CompensationInputError):
                    parse_measurement(value, "medición Z")

    def test_decimal_format_removes_unneeded_zeros(self):
        self.assertEqual(format_decimal(Decimal("-0.1200")), "-0.12")
        self.assertEqual(format_decimal(Decimal("0.000")), "0")

    def test_optional_tolerance_is_not_evaluated_when_blank(self):
        self.assertIsNone(evaluate_tolerance(Decimal("0.12"), "", "X"))

    def test_difference_within_tolerance(self):
        self.assertTrue(evaluate_tolerance(Decimal("-0.04"), "0.05", "X"))

    def test_difference_outside_tolerance(self):
        self.assertFalse(evaluate_tolerance(Decimal("0.08"), "0.05", "Z"))

    def test_negative_tolerance_is_rejected(self):
        with self.assertRaises(CompensationInputError):
            evaluate_tolerance(Decimal("0.01"), "-0.1", "X")


if __name__ == "__main__":
    unittest.main()

'Calculator results, limits and messages without a GUI.'
import unittest
from decimal import Decimal

from mora import calculator
from mora.calculator import CalculatorError, calculate, evaluate, format_number


class TestArithmetic(unittest.TestCase):
    def test_basic_arithmetic_and_precedence(self):
        cases = {"1+1": "2", "7-9": "-2", "6*7": "42", "9/4": "2.25",
                 "2+3*4": "14", "2*3+4": "10", "100/10/2": "5"}
        for expression, expected in cases.items():
            self.assertEqual(evaluate(expression), expected, expression)

    def test_parentheses_and_signs(self):
        self.assertEqual(evaluate("(2+3)*4"), "20")
        self.assertEqual(evaluate("2*(3+(4-1))"), "12")
        self.assertEqual(evaluate("-5+2"), "-3")
        self.assertEqual(evaluate("-(2+3)"), "-5")
        self.assertEqual(evaluate("--4"), "4")
        self.assertEqual(evaluate("3*-2"), "-6")

    def test_decimal_comma_and_point(self):
        self.assertEqual(evaluate("12,5 * 4"), "50")
        self.assertEqual(evaluate("12.5*4"), "50")
        self.assertEqual(evaluate("0,1+0,2"), "0,3")
        self.assertEqual(evaluate(",5+,5"), "1")

    def test_operator_spellings(self):
        for expression in ("6 × 7", "6 · 7", "6x7"):
            self.assertEqual(evaluate(expression), "42", expression)
        self.assertEqual(evaluate("84 ÷ 2"), "42")

    def test_spaces_do_not_matter(self):
        self.assertEqual(evaluate("  12,5   *   4  "), "50")

    def test_result_is_rounded_readably(self):
        self.assertEqual(evaluate("1/3"), "0.3333333333")
        self.assertEqual(evaluate("1,0/3"), "0,3333333333")
        self.assertEqual(evaluate("2/2"), "1")
        self.assertEqual(format_number(Decimal("-0.0")), "0")
        self.assertEqual(format_number(Decimal("1500")), "1500")
        self.assertNotIn("E", evaluate("0,00000001*0,00000001"))

    def test_calculate_returns_decimal(self):
        self.assertEqual(calculate("2,5+2,5"), Decimal("5"))


class TestErrors(unittest.TestCase):
    def assertMessage(self, expression, needle):
        with self.assertRaises(CalculatorError) as caught:
            calculate(expression)
        self.assertIn(needle, str(caught.exception).lower(), f"{expression}: {caught.exception}")

    def test_division_by_zero(self):
        for expression in ("10/0", "10/(5-5)", "1/0,0"):
            self.assertMessage(expression, "divide by zero")

    def test_incomplete_expressions(self):
        self.assertMessage("2+", "number")
        self.assertMessage("*3", "number")
        self.assertMessage("2++", "number")
        self.assertMessage("(1+2", "parenthes")
        self.assertMessage("1+2)", "parenthes")
        self.assertMessage("", "calculation")
        self.assertMessage("   ", "calculation")

    def test_no_python_code(self):
        'No eval: names, calls and attributes are invalid calculator input.'
        for expression in ("__import__('os').system('dir')", "open('x')", "1 if 1 else 2",
                           "2**8", "print(1)", "os.remove", "[1,2][0]", "1;2"):
            with self.assertRaises(CalculatorError, msg=expression):
                calculate(expression)

    def test_limits(self):
        self.assertMessage("1+" * 200 + "1", "too long")
        self.assertMessage("(" * 40 + "1" + ")" * 40, "parentheses")
        with self.assertRaises(CalculatorError):
            calculate("+".join(["1"] * 200))

    def test_very_large_numbers_stay_bounded(self):
        huge = "9" * 60
        self.assertTrue(evaluate(f"{huge}*{huge}"))
        with self.assertRaises(CalculatorError):
            calculate(f"{huge}0000/0")


class TestPrecheck(unittest.TestCase):
    def test_detects_expressions(self):
        for text in ("12,5*4", "1+1", "(2+3)/5", "7 - 2"):
            self.assertTrue(calculator.looks_like_expression(text), text)

    def test_ignores_normal_text(self):
        for text in ("Grussformel", "baustein 3", "/calc 1+1", "Termin am 3.", "", "   ",
                     "box 3", "12345"):
            self.assertFalse(calculator.looks_like_expression(text), text)


if __name__ == "__main__":
    unittest.main()

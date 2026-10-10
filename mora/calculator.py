"""Small calculator for the command field. Testable without GUI and without the
engine.

Deliberately no ``eval`` and no access to names: the expression is split into
tokens and read by a parser of its own. What the parser does not know does
not exist. So an expression from the text field cannot start Python code.

Allowed are the four basic operations, parentheses, percent and both decimal
separators. Input size, number of tokens and nesting depth are bounded so
that a long or deeply nested expression cannot stall the UI.
"""
from __future__ import annotations

import decimal
import re
from decimal import Decimal

__all__ = ["CalculatorError", "calculate", "evaluate", "format_number",
           "looks_like_expression", "calculate_selection", "MAX_LENGTH"]

# Bounds on the effort. Chosen so that every expression typed by hand fits
# comfortably and still nothing grows without limit.
MAX_LENGTH = 200
MAX_TOKENS = 160
MAX_DEPTH = 24

# 30 significant digits are enough for everyday calculations; Emax/Emin bound
# how large an intermediate result may become instead of growing arbitrarily.
_CONTEXT = decimal.Context(
    prec=30, Emax=9999, Emin=-9999, rounding=decimal.ROUND_HALF_UP,
    traps=[decimal.Overflow, decimal.InvalidOperation, decimal.DivisionByZero],
)

_DIGITS = "0123456789"
_SEPARATORS = ",."
# Common spellings of the same two operators.
_ALIASES = {"×": "*", "·": "*", "x": "*", "÷": "/", "−": "-",
            "–": "-", "⁄": "/"}
_SPACES = " \t   "


class CalculatorError(ValueError):
    """An expression the calculator cannot interpret. The message is meant for the UI."""


def percentage_expression(expression: str) -> str:
    """Pocket-calculator percent: 200 + 10% = 220, 200 × 10% = 20."""
    text = expression.strip()
    depth, split = 0, -1
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0 and char in "+-−*/×÷" and index:
            if text[:index].rstrip()[-1] not in "+-−*/×÷(":
                split = index
    if split < 0:
        return evaluate(f"({text})/100")
    left, op, right = text[:split], text[split], text[split+1:]
    fraction = evaluate(f"({right})/100")
    if op in "+-−":
        fraction = evaluate(f"({left})*({fraction})")
    return f"({left}){op}({fraction})"


def _tokenize(text: str) -> list[tuple[str, object]]:
    tokens: list[tuple[str, object]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in _SPACES:
            i += 1
            continue
        mapped = _ALIASES.get(ch.lower(), ch)
        if mapped in "+-*/()":
            tokens.append((mapped, mapped))
            i += 1
        elif ch in _DIGITS or (ch in _SEPARATORS and i + 1 < n and text[i + 1] in _DIGITS):
            start = i
            seen_separator = False
            while i < n:
                c = text[i]
                if c in _DIGITS:
                    i += 1
                elif c in _SEPARATORS and not seen_separator and i + 1 < n and text[i + 1] in _DIGITS:
                    seen_separator = True
                    i += 1
                else:
                    break
            raw = text[start:i].replace(",", ".")
            if raw.startswith("."):
                raw = "0" + raw
            tokens.append(("number", Decimal(raw)))
        else:
            raise CalculatorError(f"„{ch}” is not supported. Use numbers, + − * / and parentheses.")
        if len(tokens) > MAX_TOKENS:
            raise CalculatorError("Expression is too long.")
    return tokens


class _Parser:
    """Recursive descent over the token list. Knows only numbers and the four operations."""

    def __init__(self, tokens: list[tuple[str, object]]):
        self.tokens = tokens
        self.pos = 0
        self.depth = 0

    def peek(self) -> str | None:
        return self.tokens[self.pos][0] if self.pos < len(self.tokens) else None

    def take(self) -> tuple[str, object]:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def parse(self) -> Decimal:
        value = self.expression()
        if self.pos != len(self.tokens):
            if self.peek() == ")":
                raise CalculatorError("Closing parenthesis has no matching opening parenthesis.")
            raise CalculatorError("An operator is missing between numbers.")
        return value

    def expression(self) -> Decimal:
        value = self.term()
        while self.peek() in ("+", "-"):
            op, _ = self.take()
            right = self.term()
            value = _CONTEXT.add(value, right) if op == "+" else _CONTEXT.subtract(value, right)
        return value

    def term(self) -> Decimal:
        value = self.factor()
        while self.peek() in ("*", "/"):
            op, _ = self.take()
            right = self.factor()
            if op == "*":
                value = _CONTEXT.multiply(value, right)
            else:
                if right == 0:
                    raise CalculatorError("Cannot divide by zero.")
                value = _CONTEXT.divide(value, right)
        return value

    def factor(self) -> Decimal:
        sign = self.peek()
        if sign in ("+", "-"):
            self.take()
            value = self.factor()
            return _CONTEXT.minus(value) if sign == "-" else value
        return self.primary()

    def primary(self) -> Decimal:
        kind = self.peek()
        if kind == "number":
            return self.take()[1]  # type: ignore[return-value]
        if kind == "(":
            self.take()
            self.depth += 1
            if self.depth > MAX_DEPTH:
                raise CalculatorError("Too many nested parentheses.")
            value = self.expression()
            self.depth -= 1
            if self.peek() != ")":
                raise CalculatorError("A closing parenthesis is missing.")
            self.take()
            return value
        if kind == ")":
            raise CalculatorError("Closing parenthesis has no matching opening parenthesis.")
        if kind is None:
            raise CalculatorError("A number is missing.")
        raise CalculatorError("A number is missing between operators.")


def calculate(expression: str) -> Decimal:
    """Result as Decimal. Raises ``CalculatorError`` with a readable message."""
    if not isinstance(expression, str):
        raise CalculatorError("No expression.")
    text = expression.strip()
    if not text:
        raise CalculatorError("Enter a calculation, such as 12.5 * 4.")
    if len(text) > MAX_LENGTH:
        raise CalculatorError(f"Expression is too long (maximum {MAX_LENGTH} characters).")
    tokens = _tokenize(text)
    if not tokens:
        raise CalculatorError("Enter a calculation, such as 12.5 * 4.")
    try:
        return _Parser(tokens).parse()
    except decimal.DivisionByZero:
        raise CalculatorError("Cannot divide by zero.") from None
    except decimal.Overflow:
        raise CalculatorError("Result is too large.") from None
    except decimal.DecimalException:
        raise CalculatorError("Could not calculate this expression.") from None


def format_number(value: Decimal, places: int = 10, decimal_mark: str = ",") -> str:
    """Format without thousands separators and without exponent notation.

    ``decimal_mark`` is the decimal separator of the result.
    """
    quantized = value
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -places:
        try:
            quantized = value.quantize(Decimal(1).scaleb(-places), rounding=decimal.ROUND_HALF_UP)
        except decimal.DecimalException:
            quantized = value
    text = format(quantized.normalize(), "f")
    if text in ("-0", "0E+0", "-0E+0"):
        text = "0"
    return text.replace(".", decimal_mark)


def evaluate(expression: str) -> str:
    """Result as a finished string. Raises ``CalculatorError``.

    The decimal separator follows the expression: "0,1+0,2" gives "0,3",
    "0.1+0.2" gives "0.3". Without any separator in the input, the point.
    """
    return format_number(calculate(expression), decimal_mark=_decimal_mark_of(expression))


def _decimal_mark_of(expression: str) -> str:
    """The comma if the expression writes decimals with a comma, else the point."""
    return "," if re.search(r",\d", expression) and "." not in expression else "."


def looks_like_expression(text: str) -> bool:
    """Rough pre-check for search without a slash: digits and an operator."""
    stripped = text.strip()
    if not stripped or len(stripped) > MAX_LENGTH:
        return False
    if not any(c in _DIGITS for c in stripped):
        return False
    if not any(c in "+-*/()" or c in _ALIASES for c in stripped):
        return False
    allowed = set(_DIGITS + _SEPARATORS + "+-*/()" + _SPACES) | set(_ALIASES)
    return all(c in allowed or c.lower() in _ALIASES for c in stripped)


# ---------------------------------------------------------------- selection
#
# Select an expression anywhere and calculate it by shortcut instead of opening
# a calculator. The result goes after it and the expression stays, so one can
# see what was calculated.

_CURRENCY = "€$£"
_SINGLE_NUMBER = r"[-−]?\d+(?:[.,]\d+)?"


def _casing(result: str, source: str) -> str:
    """Decimal separator as in the selection: "12.5 * 2" calculates with a point,
    "12,5 * 2" with a comma.
    """
    import re
    if re.search(r"\d,\d{3}\.\d", source):
        return result.replace(",", ".")       # 1,250.50
    if re.search(r"\d\.\d{3},\d", source):
        return result                         # 1.250,50
    if "," not in source and "." in source:
        return result.replace(",", ".")
    return result


def calculate_selection(text: str) -> str:
    r"""Return the selected text with its result, ready to insert.

        "12*3,5"          -> "12*3,5 = 42"
        "12 * 3 ="        -> "12 * 3 = 36"
        "12 * 3 = 35"     -> "12 * 3 = 36"   (an old result is replaced)
        "200 + 10%"       -> "200 + 10% = 220"
        "12 € + 3,50 €"   -> "12 € + 3,50 € = 15,50 €"
        "12\n15\n7"       -> "12\n15\n7\n= 34"   (numbers without operators: sum)
        "84 : 4"          -> "84 : 4 = 21"

    Raises ``CalculatorError`` if the selection contains no calculation.
    Whitespace at the end of the selection stays at the end.
    """
    import re

    if not isinstance(text, str) or not text.strip():
        raise CalculatorError("Select a calculation first.")
    core_value = text.rstrip()
    rest = text[len(core_value):]
    links = core_value
    if "=" in core_value:
        links = core_value[:core_value.index("=")].rstrip()
    expression = links
    unit = ""
    for chars in _CURRENCY:
        if chars in expression:
            if unit and unit != chars:
                raise CalculatorError("Mixed currencies can't be added.")
            unit = chars
            expression = expression.replace(chars, " ")
    expression = expression.replace(":", "/")
    # Thousands separators only where unambiguous: both characters in one number
    # ("1.250,50", "1,250.50"). "1.250" alone stays 1.25.
    expression = re.sub(r"\d{1,3}(?:\.\d{3})+,\d+",
                      lambda m: m.group().replace(".", ""), expression)
    expression = re.sub(r"\d{1,3}(?:,\d{3})+\.\d+",
                      lambda m: m.group().replace(",", ""), expression)
    if not expression.strip():
        raise CalculatorError("Select a calculation first.")
    percent = expression.rstrip().endswith("%")
    if "%" in expression.rstrip()[:-1] if percent else "%" in expression:
        raise CalculatorError("Percent only works at the end, such as 200 + 10%.")
    numbers_only = re.fullmatch(rf"\s*{_SINGLE_NUMBER}(?:[\s;]+{_SINGLE_NUMBER})+\s*", expression)
    if numbers_only:
        parts = re.findall(_SINGLE_NUMBER, expression)
        expression = "+".join(t.replace("−", "-") for t in parts)
    if len(expression) > MAX_LENGTH:
        raise CalculatorError(f"Selection is too long (maximum {MAX_LENGTH} characters).")
    if percent:
        result = evaluate(percentage_expression(expression.rstrip()[:-1]))
    else:
        if not any(c in _DIGITS for c in expression):
            raise CalculatorError("Select a calculation first.")
        result = evaluate(" ".join(expression.split()))
    result = _casing(result, links)
    if unit:
        # Money: two decimal places if there are any (15,5 -> 15,50).
        for sep in ",.":
            whole_value, dot, fraction = result.partition(sep)
            if dot and len(fraction) == 1:
                result = whole_value + sep + fraction + "0"
        # As in the selection: "12 €" with a space, "$12" in front.
        if links.lstrip().startswith(unit):
            result = unit + result
        else:
            result += (" " if f" {unit}" in links else "") + unit
    separator_value = "\n= " if numbers_only and "\n" in links else " = "
    return links + separator_value + result + rest

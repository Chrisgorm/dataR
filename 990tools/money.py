"""
money.py - the one place a dollar amount is read from a filing.

read_amount() never guesses. It returns the text exactly as filed, the number
it stands for (or None), and a status saying how the number was arrived at.
Anything that is not a plain number is a review item, not a $0.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
from typing import Optional

OK = "OK"
MISSING = "MISSING"
BLANK = "BLANK"
RESTRICTED = "RESTRICTED"
FORMATTED = "FORMATTED"
PAREN_NEGATIVE = "PAREN_NEGATIVE"
FROM_FREE_TEXT = "FROM_FREE_TEXT"
KEYWORD_MATCH = "KEYWORD_MATCH"  # amount read fine; its category came only from words in a description
UNREADABLE = "UNREADABLE"

# A field the filing leaves out is how e-file reports an empty line, so it is
# not a review item. Every other non-OK status is.
REVIEW_STATUSES = frozenset({RESTRICTED, FORMATTED, PAREN_NEGATIVE, FROM_FREE_TEXT, KEYWORD_MATCH, UNREADABLE, BLANK})

_PLAIN = re.compile(r"[+-]?\d+(?:\.\d+)?")
_FORMATTED = re.compile(r"(?P<sign>[+-]?)\s*\$?\s*(?P<sign2>[+-]?)\s*(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")
_PAREN = re.compile(r"\(\s*\$?\s*(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*\)")
# Schedule O prose: "$4,500", "4,500.00", "AMOUNT: 4500". Requires a $ or a
# thousands comma, so years ("2019") and line numbers ("PART IX LINE 17") are not money.
_FREE_TEXT_MONEY = re.compile(r"\$\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)|(?<![\d.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?)(?![\d,])")


@dataclass(frozen=True)
class AmountReading:
    raw: Optional[str]
    value: Optional[float]
    status: str

    @property
    def needs_review(self) -> bool:
        return self.status in REVIEW_STATUSES


def _to_float(num: str, negative: bool = False) -> Optional[float]:
    try:
        d = Decimal(num.replace(",", ""))
    except InvalidOperation:
        return None
    return float(-d if negative else d)


def read_amount(text: Optional[str], present: bool = True) -> AmountReading:
    """Read one amount field. present=False means the element is not in the filing."""
    if not present:
        return AmountReading(None, None, MISSING)
    if text is None or text.strip() == "":
        return AmountReading(text if text is not None else "", None, BLANK)

    s = text.strip()
    if s.upper() == "RESTRICTED":
        return AmountReading(text, None, RESTRICTED)
    if _PLAIN.fullmatch(s):
        return AmountReading(text, _to_float(s), OK)

    m = _PAREN.fullmatch(s)
    if m:
        return AmountReading(text, _to_float(m.group("num"), negative=True), PAREN_NEGATIVE)

    m = _FORMATTED.fullmatch(s)
    if m and not (m.group("sign") and m.group("sign2")):
        negative = "-" in (m.group("sign") + m.group("sign2"))
        return AmountReading(text, _to_float(m.group("num"), negative=negative), FORMATTED)

    return AmountReading(text, None, UNREADABLE)


def read_element(elem) -> AmountReading:
    """read_amount for an lxml element that may be None."""
    if elem is None:
        return read_amount(None, present=False)
    return read_amount(elem.text)


def find_amounts_in_text(text: Optional[str]) -> list:
    """Every dollar figure in a free-text description, each as a FROM_FREE_TEXT reading."""
    if not text:
        return []
    out = []
    for m in _FREE_TEXT_MONEY.finditer(text):
        num = m.group(1) or m.group(2)
        out.append(AmountReading(m.group(0), _to_float(num), FROM_FREE_TEXT))
    return out


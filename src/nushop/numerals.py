"""Reading money out of shopper text.

Shoppers write budgets as "1500", "₹1,500/-", "1.5k", "1 lakh", "fifteen hundred"
or in Arabic-Indic and Devanagari digits. This module turns those into plain ints,
finds them inside a message, and tells budgets apart from counts, ordinals,
units and sizes ("2 shirts", "30th birthday", "500ml", "W34"). It knows nothing
about price cues like "under"; that lives in policy.py.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
# "k" is a scale like "thousand" but only ever follows a digit ("1.5k").
_SCALES = {
    "hundred": 100, "thousand": 1000, "k": 1000,
    "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
}
_SCALE_WORDS = "k|thousand|hundred|lakhs?|lacs?"

_DIGITS = r"\d{1,3}(?:,\d{2,3})+|\d+"
_NUMBER = rf"(?:{_DIGITS})(?:\.\d+)?"
_CURRENCY_PREFIX = r"(?:₹|rs\.?|inr)\s*"
_WORD = "|".join([*_UNITS, *_TENS, "hundred", "thousand", "lakhs?", "lacs?"])

_DIGIT_AMOUNT = re.compile(
    rf"^\s*(?:{_CURRENCY_PREFIX})?({_NUMBER})\s*({_SCALE_WORDS})?(?:rs|inr)?\s*(?:/-|/=|only)?\s*$",
    re.IGNORECASE,
)
_CURRENCY_WORDS = re.compile(r"\b(?:rupees?|rs|inr)\b\.?|₹|/-|/=", re.IGNORECASE)

# Order matters: a digit amount with a scale suffix must win over the bare number.
# The trailing lookahead is what keeps "500ml", "30th" and "W34" from being read as money,
# except for a glued "rs"/"inr" ("1500rs"). The "P-" lookbehind keeps product ids like
# "P-04131" from being read as money.
_MONEY = re.compile(
    rf"""
    (?<![\w.,])(?<![A-Za-z]-)
    (?:
        (?:{_CURRENCY_PREFIX})?
        {_NUMBER}
        (?:\s*(?:{_SCALE_WORDS})(?![A-Za-z\d])|(?:rs|inr)(?![A-Za-z\d])|(?![A-Za-z\d]))
        (?:\s*/-)?
      |
        (?:{_WORD})(?:[\s-]+(?:{_WORD}|and))*(?![A-Za-z\d])
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Words that, right after a number, say it counts things rather than naming a price.
_COUNT_NOUNS = frozenset(
    """shirt shirts trouser trousers pant pants chino chinos kurta kurtas kurti kurtis dress
    dresses gown gowns piece pieces pc pcs item items pair pairs set sets colour colours
    color colors size sizes option options result results people person day days week weeks
    month months year years hour hours minute minutes""".split()
)
# Units that follow a number after a space ("500 ml"). "m" and "l" are left out on
# purpose: after a number they are more likely sizes than metres or litres.
_UNIT_WORDS = frozenset(
    "ml ltr litre litres liter liters kg g gm gms mg cm mm".split()
)
# Words that make the number right after them a price, whatever follows it. This must stay
# in sync with policy.PRICE_CUES; it is copied here because policy imports this module.
_CUE_WORDS = frozenset(
    """under below over above max min minimum maximum budget within from upto than least
    most""".split()
)
# A number straight after one of these words is a reference number, not a price.
_REFERENCE_BEFORE = re.compile(
    r"\b(?:order|orders|parcel|package|awb|id)\s*(?:no\.?|number|num|id|#)?\s*[:#-]?\s*$",
    re.IGNORECASE,
)
_UNIT_SUFFIX = re.compile(
    r"^\d+(?:\.\d+)?\s*(?:ml|l|ltr|litre|litres|liter|liters|kg|g|gm|gms|mg|cm|mm|m|%)$",
    re.IGNORECASE,
)
_ORDINAL = re.compile(r"^\d+(?:st|nd|rd|th)$", re.IGNORECASE)
_SIZE_TOKEN = re.compile(r"^(?:xxs|xs|s|m|l|xl|xxl|xxxl|\d+xl|w\d{2}|l\d{2})$", re.IGNORECASE)
# Words that mark the neighbouring number as a body measurement or trouser size.
_MEASURE_WORDS = frozenset(
    "waist inseam size length w chest bust hip hips inch inches cm".split()
)
# Waist, inseam and size numbers are small; this stops "1500 waist 32" reading 1500 as a size.
_MAX_MEASURE = 60


@dataclass(frozen=True)
class Amount:
    """A money-like number found in a message, with where it sits."""

    value: int
    span: str
    start: int
    end: int


def _ascii_digits(text: str) -> str:
    """Replace any Unicode decimal digit with its ASCII twin, keeping every offset."""
    return "".join(str(unicodedata.decimal(ch)) if ch.isdecimal() else ch for ch in text)


def _to_int(value: Decimal) -> int | None:
    """Return the value as an int, or None if it is zero, negative or not whole."""
    if value <= 0 or value != value.to_integral_value():
        return None
    return int(value)


def _parse_words(text: str) -> int | None:
    """Read "one thousand five hundred" style number words; None if anything else shows up."""
    total = 0
    current = 0
    seen_scale = False
    for token in re.findall(r"[a-z]+", text):
        if token == "and":
            continue
        if token in _UNITS:
            current += _UNITS[token]
        elif token in _TENS:
            current += _TENS[token]
        elif token in _SCALES and token != "k":
            if token == "hundred":
                current = (current or 1) * 100
            else:
                total += (current or 1) * _SCALES[token]
                current = 0
            seen_scale = True
        else:
            return None
    # A bare "fifteen" is a count, not a price, so a scale word is required.
    return _to_int(Decimal(total + current)) if seen_scale else None


def parse_amount(text: str) -> int | None:
    """Turn one amount written in any supported style into whole rupees.

    Returns None for anything unreadable, for zero and negatives, and for fractions
    that do not come out whole ("1.5" on its own).
    """
    cleaned = _ascii_digits(text).strip().lower()
    match = _DIGIT_AMOUNT.match(cleaned)
    if match:
        number, scale = match.groups()
        try:
            value = Decimal(number.replace(",", ""))
        except InvalidOperation:
            return None
        if scale:
            value *= _SCALES[scale]
        return _to_int(value)
    words = _CURRENCY_WORDS.sub(" ", cleaned).strip()
    if words and re.fullmatch(r"[a-z\s-]+", words):
        return _parse_words(words)
    return None


def find_amounts(message: str) -> list[Amount]:
    """Find every money-like number in a message, left to right.

    Numbers glued to letters ("500ml", "30th", "W34", "2xl") are not found at all, and
    neither are product ids ("P-04131") or a bare number right after "order", "parcel"
    or "id" ("order 4521"). Counts that stand alone ("2 shirts") are found; deciding they
    are not budgets is `is_count_or_ordinal`'s job. A glued "rs" ("1500rs") counts as a
    currency mark. Number words need a scale word, so "one shirt" is ignored while
    "fifteen hundred" is found.
    """
    text = _ascii_digits(message)
    found: list[Amount] = []
    for match in _MONEY.finditer(text):
        span = match.group(0).rstrip()
        if span.isdigit() and _REFERENCE_BEFORE.search(text[: match.start()]):
            continue
        value = parse_amount(span)
        if value is not None:
            found.append(Amount(value, span, match.start(), match.start() + len(span)))
    return found


def _neighbour_words(context: str, start: int, end: int) -> tuple[list[str], str | None]:
    """Return up to two words just before a number and the one word just after it."""
    before = re.search(r"((?:[A-Za-z]+[\s:=#-]*){1,2})$", context[:start])
    previous = re.findall(r"[A-Za-z]+", before.group(1)) if before else []
    after = re.match(r"[\s-]*([A-Za-z]+)", context[end:])
    return [w.lower() for w in previous], (after.group(1).lower() if after else None)


def is_count_or_ordinal(token: str, context: str, start: int | None = None) -> bool:
    """Say whether a token is a count, ordinal, unit quantity or size, not a budget.

    `context` is the whole message. `start` is the token's offset in it; when left
    out, the first whole-token occurrence is used. A token with a currency mark or a
    "k"/"lakh" suffix is always a budget, and so is a number straight after a price
    cue ("under 1500 kurta"). Count nouns only exempt small numbers, so
    "shirt under 1500 size M" keeps its budget.
    """
    token = _ascii_digits(token).strip()
    if _ORDINAL.match(token) or _UNIT_SUFFIX.match(token) or _SIZE_TOKEN.match(token):
        return True
    marked = rf"(?:{_CURRENCY_PREFIX})|.*(?:{_SCALE_WORDS}|rs|inr|/-)$"
    if re.match(marked, token, re.IGNORECASE):
        return False
    if not re.fullmatch(_NUMBER, token):
        return False
    text = _ascii_digits(context)
    if start is None:
        found = re.search(rf"(?<![\w.,]){re.escape(token)}(?![\w])", text)
        if not found:
            return False
        start = found.start()
    previous, following = _neighbour_words(text, start, start + len(token))
    if previous and (previous[-1] in _CUE_WORDS or previous[-2:] == ["up", "to"]):
        return False
    if following in _UNIT_WORDS:
        return True
    small = token.isdigit() and int(token) <= _MAX_MEASURE
    if small and following in _COUNT_NOUNS:
        return True
    if small and previous and previous[-1] in _MEASURE_WORDS:
        return True
    if small and len(previous) == 2 and previous[0] in _MEASURE_WORDS and previous[1] == "of":
        return True
    return small and following in _MEASURE_WORDS

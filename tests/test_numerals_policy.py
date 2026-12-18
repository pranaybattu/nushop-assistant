"""Gate tests for the numeral reader and the policy tables.

These cover the cases where a wrong reading shows the shopper the wrong stock:
budgets in every written form, counts that are not budgets, price-cue direction,
colour mapping and the order-tracking lexicon.
"""

from __future__ import annotations

import pytest

from nushop.numerals import find_amounts, is_count_or_ordinal, parse_amount
from nushop.policy import (
    PRICE_CUE_RE,
    TRACKING_PATTERNS,
    map_color,
    normalise_apostrophes,
    price_constraints,
)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("1500", 1500),
        ("1,500", 1500),
        ("₹1,500/-", 1500),
        ("Rs. 1500", 1500),
        ("rs1500", 1500),
        ("INR 1500", 1500),
        ("1.5k", 1500),
        ("2k", 2000),
        ("1 lakh", 100000),
        ("1.2 lakh", 120000),
        ("fifteen hundred", 1500),
        ("15 hundred", 1500),
        ("two thousand", 2000),
        ("one thousand five hundred", 1500),
        ("١٥٠٠", 1500),
        ("१५००", 1500),
        ("0", None),
        ("-500", None),
        ("shirt", None),
    ],
)
def test_parse_amount(text: str, expected: int | None) -> None:
    """Each written form of a budget reads as the same whole rupees."""
    assert parse_amount(text) == expected


def test_find_amounts_uses_word_boundaries() -> None:
    """Numbers inside tokens are not money; words like "trousers" do not eat the number."""
    assert [a.value for a in find_amounts("trousers under 1500")] == [1500]
    assert [a.value for a in find_amounts("500ml doodh, W34, 30th")] == []
    amount = find_amounts("below fifteen hundred")[0]
    assert (amount.value, amount.span, amount.start, amount.end) == (1500, "fifteen hundred", 6, 21)


def test_counts_and_sizes_are_not_budgets() -> None:
    """Counts, ordinals, units and sizes are exempt; real budgets are not."""
    message = "2 shirts under 1.5k, waist 32"
    two, budget, waist = find_amounts(message)
    assert is_count_or_ordinal(two.span, message, two.start)
    assert not is_count_or_ordinal(budget.span, message, budget.start)
    assert is_count_or_ordinal(waist.span, message, waist.start)
    for token in ("30th", "500ml", "XL", "W34"):
        assert is_count_or_ordinal(token, f"a {token} thing")
    assert is_count_or_ordinal("32", "trousers inseam 32")
    assert not is_count_or_ordinal("1500", "trousers under 1500")


@pytest.mark.parametrize(
    "span, bound, expected",
    [
        ("under 1500", "max", [("lt", 1500)]),
        ("not over 1500", "max", [("le", 1500)]),
        ("more than 3000", "min", [("gt", 3000)]),
        ("between 2000 and 3000", None, [("ge", 2000), ("le", 3000)]),
        ("2000-3000", "max", [("ge", 2000), ("le", 3000)]),
        ("2000 to 3000", "min", [("ge", 2000), ("le", 3000)]),
        ("1500", "max", [("lt", 1500)]),
        ("1500", "min", "clarify:budget_unreadable"),
        ("over 1500", "max", "clarify:direction_conflict"),
    ],
)
def test_price_constraints(span: str, bound: str | None, expected: object) -> None:
    """The slot sets direction and the cue only sets strictness."""
    assert price_constraints(span, bound) == expected


def test_maxi_is_not_a_cue() -> None:
    """Cues match whole words only."""
    assert PRICE_CUE_RE.search("maxi dress") is None
    assert PRICE_CUE_RE.search("max 1500") is not None
    assert price_constraints("maxi 1500", "max") == [("lt", 1500)]


def test_map_color() -> None:
    """Red is only near; blue is a real match; teal stays teal."""
    assert map_color("red") == ("near", {"Maroon", "Rust"})
    assert map_color("blue") == ("match", {"Navy", "Sky Blue", "Indigo"})
    assert map_color("Teal") == ("match", {"Teal"})
    assert map_color("mauve") == ("unknown", None)


def _is_tracking(message: str) -> bool:
    """Run the tracking lexicon the way the help flow will."""
    text = normalise_apostrophes(message).lower()
    return any(p.search(text) for p in TRACKING_PATTERNS)


def test_tracking_lexicon() -> None:
    """Where-is-my-order questions match; delivery-time questions do not."""
    assert _is_tracking("where’s my order")
    assert _is_tracking("Where is my parcel?")
    assert not _is_tracking("when will my order arrive")

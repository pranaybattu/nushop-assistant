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
    map_category,
    map_color,
    map_size,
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


def test_count_nouns_do_not_hide_budgets() -> None:
    """A big number beside a count noun, or right after a price cue, stays a budget."""
    for message, token in (
        ("shirt under 1500 size M", "1500"),
        ("blue shirt under 1500 size M", "1500"),
        ("trousers under 1500 size 32", "1500"),
        ("under 1500 kurta", "1500"),
        ("under 1500 options", "1500"),
        ("up to 1500 shirts", "1500"),
        ("kurtas from 600", "600"),
    ):
        start = message.index(token)
        assert not is_count_or_ordinal(token, message, start), message
    assert is_count_or_ordinal("2", "2 shirts", 0)
    assert is_count_or_ordinal("500", "500 ml of perfume", 0)
    assert is_count_or_ordinal("3", "need 3 kg", 5)


@pytest.mark.parametrize(
    "span, bound, expected",
    [
        ("less than or equal to 1500", "max", [("le", 1500)]),
        ("greater than or equal to 1500", "min", [("ge", 1500)]),
        ("not above 2000", "max", [("le", 2000)]),
        ("not above 2000", "min", "clarify:direction_conflict"),
        ("not less than 1500", "min", [("ge", 1500)]),
        ("not less than 1500", "max", "clarify:direction_conflict"),
        ("not exceeding 2000", "max", [("le", 2000)]),
        ("1500 or less", "max", [("le", 1500)]),
        ("1500 or below", "max", [("le", 1500)]),
        ("1500 or more", "min", [("ge", 1500)]),
        ("1500 and above", "min", [("ge", 1500)]),
        ("1500 and up", "min", [("ge", 1500)]),
        ("1500 or less", "min", "clarify:direction_conflict"),
        ("never under 1500", "max", "clarify:direction_conflict"),
        ("isn't over 1500", None, "clarify:direction_conflict"),
    ],
)
def test_compound_and_negated_cues(span: str, bound: str | None, expected: object) -> None:
    """Negated and compound cues keep their direction; unknown negations ask."""
    assert price_constraints(span, bound) == expected


def test_counts_and_measures_are_dropped_before_counting() -> None:
    """A count or a waist beside the budget does not make the budget unreadable."""
    assert price_constraints("2 shirts under 1500", "max") == [("lt", 1500)]
    assert price_constraints("waist 32 under 1500", "max") == [("lt", 1500)]
    assert price_constraints("size 32 under 1500", "max") == [("lt", 1500)]
    assert price_constraints("shirt under 1500 size M", "max") == [("lt", 1500)]


def test_ids_and_order_numbers_are_not_budgets() -> None:
    """Product ids and order numbers give no amount; glued rs and spaced units behave."""
    assert find_amounts("P-04131") == []
    assert find_amounts("order 4521") == []
    assert find_amounts("order number 4521") == []
    assert [a.value for a in find_amounts("shirts under 1500rs")] == [1500]
    assert parse_amount("1500rs") == 1500
    assert [a.value for a in find_amounts("order under 1500")] == [1500]
    assert is_count_or_ordinal("500", "500 ml", 0)
    assert is_count_or_ordinal("3", "3 kg", 0)


def test_new_category_and_size_words() -> None:
    """Pant, gowns and the spelled-out extra sizes map to the catalog values."""
    assert map_category("pant") == ("match", "Trousers")
    assert map_category("gowns") == ("match", "Dresses")
    assert map_size("extra small") == "XS"
    assert map_size("extra extra large") == "XXL"


@pytest.mark.parametrize(
    "message",
    [
        "I haven't received my order",
        "i didn't receive my order",
        "my order never arrived",
        "did my order ship",
        "is my order shipped",
        "where's the order I placed",
        "where is the parcel",
        "has my order reached",
        "track my order",
        "tracking status please",
        "tracking id",
    ],
)
def test_tracking_misses_now_match(message: str) -> None:
    """Order-whereabouts phrasings the first lexicon missed."""
    assert _is_tracking(message)


@pytest.mark.parametrize(
    "message",
    [
        "refund not received",
        "I have not received my refund",
        "refund has not arrived",
        "money not received",
        "payment didn't go through, not received confirmation of payment",
        "do you provide tracking",
        "will i get a tracking number",
        "how often does tracking update",
        "where is delivery charge shown",
    ],
)
def test_tracking_does_not_overreach(message: str) -> None:
    """Refund, money and general tracking questions are not lost-parcel abstains."""
    assert not _is_tracking(message)

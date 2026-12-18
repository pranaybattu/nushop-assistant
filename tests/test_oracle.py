"""Checks the eval oracle against facts verified by hand on data/raw/catalog.json."""

from __future__ import annotations

from pathlib import Path

import pytest

from eval.oracle import is_valid_alternative, load_rows, solve

CATALOG = Path(__file__).resolve().parents[1] / "data" / "raw" / "catalog.json"


@pytest.fixture(scope="module")
def rows() -> list[dict]:
    """The flattened catalog, loaded once for the whole module."""
    return load_rows(str(CATALOG))


def c(field: str, op: str, *values) -> dict:
    """Build one gold constraint."""
    return {"field": field, "op": op, "values": list(values)}


def gold(*constraints: dict, price_rel: str | None = None) -> dict:
    """Build a minimal gold query."""
    return {"constraints": list(constraints), "price_rel": price_rel, "not_flashy": False}


def counts(offers: set[tuple[str, str]]) -> tuple[int, int]:
    """Return (variants, products) for a set of (pid, sku) offers."""
    return len(offers), len({pid for pid, _ in offers})


SHIRT, TROUSERS = c("category", "in", "Shirts"), c("category", "in", "Trousers")
KURTA, DRESS = c("category", "in", "Kurtas"), c("category", "in", "Dresses")
NAVY_L_UNDER_1500 = gold(SHIRT, c("color", "in", "Navy"), c("size", "in", "L"),
                         c("price", "lt", 1500))


def test_catalog_shape(rows):
    """The flattening yields every variant, and stock matches the design's pins."""
    assert len(rows) == 537
    assert sum(r["stock"] > 0 for r in rows) == 436


def test_navy_shirt_l_under_1500_is_empty_with_a_price_alternative(rows):
    """No navy L shirt costs under 1500, but P-04129 at 1600 is a valid price alternative."""
    result = solve(rows, NAVY_L_UNDER_1500)
    assert result["empty"] and not result["offers"]
    assert is_valid_alternative(rows, NAVY_L_UNDER_1500, "P-04129", "NE-SH-NAV-L-731", "price")
    assert not is_valid_alternative(rows, NAVY_L_UNDER_1500, "P-04129", "NE-SH-NAV-L-731", "color")


def test_kurta_but_not_embroidered_counts_unknowns(rows):
    """Bare kurtas have no work type, so they are excluded and counted."""
    result = solve(rows, gold(KURTA, c("work", "not_in", "embroidered")))
    assert counts(result["offers"]) == (53, 14)
    assert result["unknown_excluded"] == {"work": 11}


def test_cheapest_formal_trousers_in_32(rows):
    """Six formal in-stock W32 variants; the cheapest is P-04164 at 1550."""
    result = solve(rows, gold(TROUSERS, c("occasion", "in", "formal"), c("waist", "in", 32)))
    assert len(result["offers"]) == 6
    price = {(r["pid"], r["sku"]): r["price"] for r in rows}
    cheapest = min(result["offers"], key=price.__getitem__)
    assert cheapest == ("P-04164", "NE-TR-BEI-32-32-849")
    assert price[cheapest] == 1550


def test_kurta_not_over_1500_is_inclusive(rows):
    """'Not over' is le, so kurtas at exactly 1500 count."""
    result = solve(rows, gold(KURTA, c("price", "le", 1500)))
    assert counts(result["offers"]) == (60, 21)


def test_dress_between_2000_and_3000(rows):
    """'Between' is ge plus le, both inclusive."""
    result = solve(rows, gold(DRESS, c("price", "ge", 2000), c("price", "le", 3000)))
    assert counts(result["offers"]) == (24, 10)


def test_kurta_but_not_maroon(rows):
    """A colour exclusion removes maroon variants but keeps other variants of the same product."""
    result = solve(rows, gold(KURTA, c("color", "not_in", "Maroon")))
    assert counts(result["offers"]) == (79, 32)


def test_white_shirt_in_s_not_the_expensive_ones(rows):
    """The cutoff is the lower median of eight prices, which is a record price."""
    result = solve(rows, gold(SHIRT, c("color", "in", "White"), c("size", "in", "S"),
                              price_rel="not_expensive"))
    assert result["cutoff"] == 900
    assert len(result["offers"]) == 4


def test_formal_shirt_under_1000_has_two_boundary_cases(rows):
    """Two variants cost exactly 1000, so strict and inclusive offers differ by two."""
    result = solve(rows, gold(SHIRT, c("occasion", "in", "formal"), c("price", "lt", 1000)))
    assert result["boundary_cases"] == 2
    assert result["inclusive_offers"] > result["offers"]

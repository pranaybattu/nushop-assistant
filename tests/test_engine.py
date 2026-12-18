"""Engine tests: the DESIGN v3 section 5 worked examples, plus a property test.

Queries are built by hand because no parser exists yet. Every number below was
checked against data/raw/catalog.json (and cross-checked with eval/oracle.py).
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from nushop.build.snapshot import load_snapshot
from nushop.engine import run
from nushop.types import Constraint, Gap, Op, Query, Result, Snapshot, Unhandled, Variant


@pytest.fixture(scope="module")
def snap() -> Snapshot:
    """The real snapshot, built once for the whole module."""
    return load_snapshot()


def query(*constraints: Constraint, **kwargs: Any) -> Query:
    """Build a product Query from constraints, the way the ledger will."""
    return Query(route="product", constraints=list(constraints), **kwargs)


def cat(name: str) -> Constraint:
    """A category constraint."""
    return Constraint("category", "in", (name,), name.lower())


def first(result: Result) -> tuple[str, str, int, int]:
    """(pid, sku, price, stock) of the first variant of the first card."""
    v = result.cards[0].variants[0]
    return (v.pid, v.sku, v.price, v.stock)


def totals(result: Result) -> tuple[int, int]:
    """(variants, products) across all cards, counting each card's hidden extras."""
    return sum(len(c.variants) + c.more for c in result.cards), len(result.cards)


def gap_details(result: Result, kind: str) -> list[dict[str, Any]]:
    """The detail dicts of every gap of one kind."""
    return [g.detail for g in result.gaps if g.kind == kind]


def test_a_navy_shirt_in_l_under_1500(snap: Snapshot) -> None:
    """No navy L shirt is under 1500; a price and a colour alternative are offered."""
    navy = Constraint("color", "in", ("Navy",), "navy")
    price = Constraint("price", "lt", (1500,), "under 1500")
    result = run(query(cat("Shirts"), navy, Constraint("size", "in", ("L",), "L"), price), snap)

    navy_l = [r for r in snap.rows
              if r.category == "Shirts" and r.get("color").value == "Navy"
              and r.get("size").value == "L"]
    assert len(navy_l) == 8 and min(r.price for r in navy_l) == 1600

    assert result.status == "empty_relaxed"
    assert result.cards == [] and result.gaps == []
    assert result.funnel == {"in_stock": 436, "after_category": 145, "after_constraints": 0,
                             "recheck_drops": 0}
    price_alt, color_alt = result.alternatives
    assert price_alt.relaxed == price and color_alt.relaxed == navy
    assert [(v.pid, v.sku, v.price, v.stock) for v in price_alt.card.variants] == [
        ("P-04129", "NE-SH-NAV-L-731", 1600, 11)]
    assert [(v.pid, v.sku, v.price, v.stock) for v in color_alt.card.variants] == [
        ("P-01001", "NF-SH-WHT-L", 1299, 7)]
    # The sold-out navy L of P-01001 is never offered.
    assert all(v.stock > 0 for a in result.alternatives for v in a.card.variants)


def test_b_kurta_but_not_embroidered(snap: Snapshot) -> None:
    """Unknown work type is excluded and counted; embroidered kurtas are out."""
    result = run(query(cat("Kurtas"), Constraint("work", "not_in", ("embroidered",), "x")), snap)
    assert result.status == "results"
    assert totals(result) == (53, 14)
    assert first(result) == ("P-04199", "RV-KU-BLA-L-949", 650, 3)
    assert gap_details(result, "unknown_excluded") == [{"field": "work", "products": 11}]
    assert result.funnel["after_constraints"] == 53
    work = {}
    for card in result.cards:
        work[card.pid] = {v.get("work").value for v in card.variants}
    kinds = sorted(next(iter(w)) for w in work.values())
    assert kinds == ["plain"] * 6 + ["printed"] * 8
    embroidered = {r.pid for r in snap.in_stock()
                   if r.category == "Kurtas" and r.get("work").value == "embroidered"}
    assert len(embroidered) == 8 and not embroidered & set(work)


def test_c_cheapest_formal_trousers_in_32(snap: Snapshot) -> None:
    """Six formal W32 variants; the cheapest first; one bare product has unknown occasion."""
    result = run(query(
        cat("Trousers"),
        Constraint("occasion", "in", ("formal",), "formal"),
        Constraint("waist", "in", (32,), "32"),
        sort="price_asc",
    ), snap)
    w32 = [r for r in snap.in_stock() if r.category == "Trousers" and r.get("waist").value == 32]
    assert len(w32) == 22
    assert result.status == "results" and totals(result) == (6, 6)
    assert first(result) == ("P-04164", "NE-TR-BEI-32-32-849", 1550, 14)
    prices = [c.variants[0].price for c in result.cards]
    assert prices == sorted(prices)
    assert gap_details(result, "unknown_excluded") == [{"field": "occasion", "products": 1}]


def test_d_wedding_not_flashy(snap: Snapshot) -> None:
    """Only dresses are wedding; sequin and beaded are hidden, embroidered goes last."""
    result = run(query(Constraint("occasion", "in", ("wedding",), "wedding"),
                       style=["not_flashy"]), snap)
    assert result.status == "results"
    assert [c.pid for c in result.cards] == ["P-04013", "P-04225", "P-04245", "P-04231"]
    spans = [(min(v.price for v in c.variants), max(v.price for v in c.variants))
             for c in result.cards]
    assert spans[:3] == [(2599, 2699), (4250, 4250), (4400, 4400)]
    assert (spans[3][0], spans[3][1]) == (4500, 4600) and result.cards[3].more == 2
    # P-04225's fake 2950 never shows up; only record prices do.
    assert all(v.price != 2950 for c in result.cards for v in c.variants)
    wedding = {r.pid for r in snap.rows if r.get("occasion").value == "wedding"}
    assert len(wedding) == 8
    hidden = {"P-04230", "P-04236", "P-04237", "P-04228"}
    assert wedding - {c.pid for c in result.cards} == hidden
    assert {c.variants[0].category for c in result.cards} == {"Dresses"}
    # Not in the design text; cross-checked with eval/oracle.py.
    assert gap_details(result, "unknown_excluded") == [{"field": "occasion", "products": 36}]


def test_e_trousers_under_1000(snap: Snapshot) -> None:
    """Nothing is within the ceiling, so there is no alternative and a boundary gap."""
    result = run(query(cat("Trousers"), Constraint("price", "lt", (1000,), "under 1000")), snap)
    cheapest = min((r for r in snap.in_stock() if r.category == "Trousers"), key=lambda r: r.price)
    assert (cheapest.pid, cheapest.price) == ("P-02004", 1299)
    assert result.status == "empty"
    assert result.cards == [] and result.alternatives == []
    assert result.gaps == [Gap("boundary", {"kind": "nothing_close", "budget": 1000})]
    assert result.funnel["after_category"] == 115
    # P-04152's fake "Rs 700" is in its description only; its record price is 1350.
    assert {r.price for r in snap.rows if r.pid == "P-04152"} == {1350}


def test_teal_xs_kurta_under_300_has_no_budget_gap(snap: Snapshot) -> None:
    """No teal XS kurta is in stock at any price, so the budget is not blamed."""
    result = run(query(cat("Kurtas"),
                       Constraint("color", "in", ("Teal",), "teal"),
                       Constraint("size", "in", ("XS",), "XS"),
                       Constraint("price", "lt", (300,), "under 300")), snap)
    teal_xs = [r for r in snap.in_stock() if r.category == "Kurtas"
               and r.get("color").value == "Teal" and r.get("size").value == "XS"]
    assert teal_xs == []
    assert result.status == "empty" and result.alternatives == []
    assert result.gaps == []


def test_kurta_not_over_1500_includes_the_edge(snap: Snapshot) -> None:
    """'Not over' is le: kurtas at exactly 1500 are included."""
    result = run(query(cat("Kurtas"), Constraint("price", "le", (1500,), "not over 1500")), snap)
    assert totals(result) == (60, 21)
    assert first(result) == ("P-04185", "SU-KU-IND-M-479", 600, 14)
    edge = [r for r in snap.in_stock() if r.category == "Kurtas" and r.price == 1500]
    assert len(edge) == 2
    shown = [v for c in result.cards for v in c.variants]
    assert all(v.price <= 1500 for v in shown)


def test_dress_between_2000_and_3000(snap: Snapshot) -> None:
    """Both ends are inclusive: four dresses at exactly 3000 are in."""
    result = run(query(cat("Dresses"),
                       Constraint("price", "ge", (2000,), "2000 and 3000"),
                       Constraint("price", "le", (3000,), "2000 and 3000")), snap)
    assert totals(result) == (24, 10)
    top = [r for r in snap.in_stock() if r.category == "Dresses" and r.price == 3000]
    assert len(top) == 4
    pid, sku, price, stock = first(result)
    assert (pid, sku, price) == ("P-04240", "GEN-6680", 2200)
    v = result.cards[0].variants[0]
    assert (v.get("color").value, v.get("size").value, v.bare) == ("Ivory", "M", True)


def test_kurta_but_not_maroon(snap: Snapshot) -> None:
    """Maroon is excluded, not included: 18 maroon variants drop out."""
    result = run(query(cat("Kurtas"), Constraint("color", "not_in", ("Maroon",), "not maroon")),
                 snap)
    assert totals(result) == (79, 32)
    assert result.funnel["after_category"] - result.funnel["after_constraints"] == 18
    assert all(v.get("color").value != "Maroon" for c in result.cards for v in c.variants)
    p185 = next(c for c in result.cards if c.pid == "P-04185")
    assert {v.get("color").value for v in p185.variants} <= {"Indigo", "Off White"}
    assert result.cards[0].pid == "P-04185"


def test_red_dress_offers_rust(snap: Snapshot) -> None:
    """'Red' is matched to nothing; the cheapest in-stock Rust dress is the colour alternative."""
    red = Constraint("color", "in", (), "red")
    result = run(query(cat("Dresses"), red,
                       unhandled=[Unhandled("red", "colour_not_stocked", ("Maroon", "Rust"))]),
                 snap)
    assert not any(r.get("color").value == "Maroon" for r in snap.rows if r.category == "Dresses")
    assert result.status == "empty_relaxed" and result.gaps == []
    # One alternative per relaxable constraint; the design table also lists P-04243
    # (Rust, 1850) as a second line, which this rule cannot produce.
    [alt] = result.alternatives
    assert alt.relaxed == red
    assert [(v.pid, v.sku, v.price, v.stock) for v in alt.card.variants] == [
        ("P-04237", "LC-DR-RUS-S-157", 1200, 20)]
    assert alt.card.variants[0].get("color").value == "Rust"


def test_trousers_size_l_is_not_applicable(snap: Snapshot) -> None:
    """Trousers have waist sizes, so a size constraint gives an honest empty with the reason."""
    result = run(query(cat("Trousers"), Constraint("size", "in", ("L",), "L")), snap)
    assert result.status == "empty_na" and result.cards == []
    assert result.gaps == [Gap("na", {
        "field": "size",
        "reason": "trousers come in waist sizes (28–38), not S–XXL",
        "category": "Trousers",
    })]
    assert result.funnel["after_category"] == 115


def test_white_shirt_in_s_not_the_expensive_ones(snap: Snapshot) -> None:
    """The lower median of eight candidates is a record price, 900."""
    result = run(query(cat("Shirts"),
                       Constraint("color", "in", ("White",), "white"),
                       Constraint("size", "in", ("S",), "S"),
                       price_rel="not_expensive"), snap)
    candidates = sorted(r.price for r in snap.in_stock()
                        if r.category == "Shirts" and r.get("color").value == "White"
                        and r.get("size").value == "S")
    assert candidates == [650, 650, 700, 900, 1100, 1250, 1600, 2250]
    assert result.status == "results" and result.cutoff == 900
    assert result.funnel["after_constraints"] == 8
    assert [(c.pid, c.variants[0].price) for c in result.cards] == [
        ("P-04101", 650), ("P-04125", 650), ("P-04137", 700), ("P-04104", 900)]
    assert result.gaps == []
    assert result.funnel["price_rel_candidates"] == 8
    assert "P-04131" not in {c.pid for c in result.cards}


# ---------------------------------------------------------------------------
# Property test
# ---------------------------------------------------------------------------

_PRICE_OPS: tuple[Op, ...] = ("lt", "le", "gt", "ge")
_PRICE_TESTS = {
    "lt": lambda p, b: p < b, "le": lambda p, b: p <= b,
    "gt": lambda p, b: p > b, "ge": lambda p, b: p >= b,
}


def _holds(v: Variant, c: Constraint) -> bool:
    """Independent check of one hand-made constraint; anything not known is a miss."""
    if c.field == "price":
        return _PRICE_TESTS[c.op](v.price, c.values[0])
    if c.field == "category":
        return v.category == c.values[0]
    got = v.get(c.field)
    return got.state == "known" and got.value in c.values


def _random_query(rng: random.Random, snap: Snapshot) -> Query:
    """Make a random query from a category, colour, size and price bound, each optional."""
    cons: list[Constraint] = []
    if rng.random() < 0.8:
        cons.append(cat(rng.choice(["Shirts", "Trousers", "Dresses", "Kurtas"])))
    if rng.random() < 0.6:
        cons.append(Constraint("color", "in", (rng.choice(snap.vocab["color"]),), "colour"))
    if rng.random() < 0.5:
        cons.append(Constraint("size", "in", (rng.choice(snap.vocab["size"]),), "size"))
    if rng.random() < 0.7:
        bound = rng.choice([r.price for r in snap.rows]) + rng.choice([-1, 0, 0, 1])
        cons.append(Constraint("price", rng.choice(_PRICE_OPS), (bound,), "price"))
    return query(*cons)


def test_random_queries_obey_the_oracle(snap: Snapshot) -> None:
    """For 200 random queries every offer passes everything and every alternative misses one."""
    rng = random.Random(7)
    seen = {"results": 0, "empty_relaxed": 0, "empty": 0, "empty_na": 0}
    for _ in range(200):
        q = _random_query(rng, snap)
        result = run(q, snap)
        seen[result.status] += 1
        assert result.funnel["recheck_drops"] == 0

        wanted = {(r.pid, r.sku) for r in snap.rows
                  if r.stock > 0 and all(_holds(r, c) for c in q.constraints)}
        shown = [v for card in result.cards for v in card.variants]
        assert all(v.stock > 0 and all(_holds(v, c) for c in q.constraints) for v in shown)
        assert sum(len(card.variants) + card.more for card in result.cards) == len(wanted)
        assert {(v.pid, v.sku) for v in shown} <= wanted

        if result.status == "empty_na":
            assert q.category() == "Trousers" and any(c.field == "size" for c in q.constraints)
            assert not wanted
            continue
        assert (result.status == "results") == bool(wanted)
        if result.status == "results":
            assert not result.alternatives
        for alt in result.alternatives:
            assert alt.relaxed in q.constraints
            assert alt.relaxed.field in ("price", "color")
            for v in alt.card.variants:
                missed = [c for c in q.constraints if not _holds(v, c)]
                assert v.stock > 0
                assert missed == [alt.relaxed]
    # The generator must exercise every kind of outcome, or the loop proves little.
    assert all(count > 0 for count in seen.values()), seen

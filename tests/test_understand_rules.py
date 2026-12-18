"""Rules parser and Span ledger tests.

The first half feeds the DESIGN v3 section 5 messages through `rules_parse`,
`build_query` and `engine.run`, and expects the numbers tests/test_engine.py
already pins for the same messages. The second half feeds the ledger hostile
Parses, the kind a language model could return.
"""

from __future__ import annotations

import pytest

from nushop.build.snapshot import load_snapshot
from nushop.engine import run
from nushop.types import Constraint, Gap, Mention, Parse, Query, Result, Snapshot, Unhandled
from nushop.understand.ledger import build_query
from nushop.understand.rules_ir import rules_parse


@pytest.fixture(scope="module")
def snap() -> Snapshot:
    """The real snapshot, built once for the whole module."""
    return load_snapshot()


def ask(message: str, snap: Snapshot) -> Query:
    """Run a message through the rules parser and the ledger."""
    return build_query(message, rules_parse(message, snap), snap)


def shape(query: Query) -> set[tuple[str, str, tuple]]:
    """The query's constraints without their spans, for comparing with hand-made ones."""
    return {(c.field, c.op, c.values) for c in query.constraints}


def first(result: Result) -> tuple[str, str, int, int]:
    """(pid, sku, price, stock) of the first variant of the first card."""
    v = result.cards[0].variants[0]
    return (v.pid, v.sku, v.price, v.stock)


def totals(result: Result) -> tuple[int, int]:
    """(variants, products) across all cards, counting each card's hidden extras."""
    return sum(len(c.variants) + c.more for c in result.cards), len(result.cards)


def keyed(variants: list) -> list[tuple[str, str, int, int]]:
    """(pid, sku, price, stock) for each variant."""
    return [(v.pid, v.sku, v.price, v.stock) for v in variants]


# ---------------------------------------------------------------------------
# Section 5 product rows: message -> Query -> engine
# ---------------------------------------------------------------------------


def test_a_navy_shirt_in_l_under_1500(snap: Snapshot) -> None:
    """Price and colour alternatives, as in the engine test."""
    q = ask("navy shirt in L under 1500", snap)
    assert q.route == "product" and q.mode == "rules"
    assert shape(q) == {
        ("category", "in", ("Shirts",)), ("color", "in", ("Navy",)),
        ("size", "in", ("L",)), ("price", "lt", (1500,)),
    }
    result = run(q, snap)
    assert result.status == "empty_relaxed"
    price_alt, color_alt = result.alternatives
    assert price_alt.relaxed.field == "price" and color_alt.relaxed.field == "color"
    assert keyed(price_alt.card.variants) == [("P-04129", "NE-SH-NAV-L-731", 1600, 11)]
    assert keyed(color_alt.card.variants) == [("P-01001", "NF-SH-WHT-L", 1299, 7)]


def test_b_kurta_but_not_embroidered(snap: Snapshot) -> None:
    """Unknown work type is excluded and counted."""
    q = ask("kurta but not embroidered", snap)
    assert shape(q) == {("category", "in", ("Kurtas",)), ("work", "not_in", ("embroidered",))}
    result = run(q, snap)
    assert totals(result) == (53, 14)
    assert first(result) == ("P-04199", "RV-KU-BLA-L-949", 650, 3)
    assert result.gaps == [Gap("unknown_excluded", {"field": "work", "products": 11})]


def test_c_cheapest_formal_trousers_in_32(snap: Snapshot) -> None:
    """A lone 32 in a trousers message is a waist, and the ledger says so."""
    q = ask("cheapest formal trousers in 32", snap)
    assert shape(q) == {
        ("category", "in", ("Trousers",)), ("waist", "in", (32,)), ("occasion", "in", ("formal",)),
    }
    assert q.sort == "price_asc" and "read 32 as waist" in q.notes
    result = run(q, snap)
    assert totals(result) == (6, 6)
    assert first(result) == ("P-04164", "NE-TR-BEI-32-32-849", 1550, 14)
    assert result.gaps == [Gap("unknown_excluded", {"field": "occasion", "products": 1})]


def test_d_wedding_not_flashy(snap: Snapshot) -> None:
    """Wedding is dresses only; sequin and beaded are hidden, embroidered goes last."""
    q = ask("something for a wedding, not too flashy", snap)
    assert shape(q) == {("occasion", "in", ("wedding",))} and q.style == ["not_flashy"]
    result = run(q, snap)
    assert [c.pid for c in result.cards] == ["P-04013", "P-04225", "P-04245", "P-04231"]


def test_e_trousers_under_1000(snap: Snapshot) -> None:
    """Nothing close to the budget, so no alternative and a boundary gap."""
    result = run(ask("trousers under 1000", snap), snap)
    assert result.status == "empty" and result.alternatives == []
    assert result.gaps == [Gap("boundary", {"kind": "nothing_close", "budget": 1000})]


def test_kurta_not_over_1500(snap: Snapshot) -> None:
    """"Not over" is le, so the two kurtas at exactly 1500 are in."""
    q = ask("kurta not over 1500", snap)
    assert ("price", "le", (1500,)) in shape(q)
    result = run(q, snap)
    assert totals(result) == (60, 21)
    assert first(result) == ("P-04185", "SU-KU-IND-M-479", 600, 14)


def test_dress_between_2000_and_3000(snap: Snapshot) -> None:
    """Both ends of the range are inclusive."""
    q = ask("dress between 2000 and 3000", snap)
    assert shape(q) == {
        ("category", "in", ("Dresses",)), ("price", "ge", (2000,)), ("price", "le", (3000,)),
    }
    result = run(q, snap)
    assert totals(result) == (24, 10)
    assert first(result)[:3] == ("P-04240", "GEN-6680", 2200)


def test_kurta_but_not_maroon(snap: Snapshot) -> None:
    """Maroon is excluded, never included."""
    q = ask("kurta but not maroon", snap)
    assert shape(q) == {("category", "in", ("Kurtas",)), ("color", "not_in", ("Maroon",))}
    result = run(q, snap)
    assert totals(result) == (79, 32)
    assert result.cards[0].pid == "P-04185"


def test_red_dress_offers_rust(snap: Snapshot) -> None:
    """"Red" is not stocked: an empty include, a near-set Unhandled, and Rust as the alternative."""
    q = ask("red dress", snap)
    assert Constraint("color", "in", (), "red") in q.constraints
    assert q.unhandled == [Unhandled("red", "colour_not_stocked", ("Maroon", "Rust"))]
    result = run(q, snap)
    assert result.status == "empty_relaxed"
    [alt] = result.alternatives
    assert keyed(alt.card.variants) == [("P-04237", "LC-DR-RUS-S-157", 1200, 20)]


def test_trousers_size_l_is_not_applicable(snap: Snapshot) -> None:
    """Trousers have waist sizes, so a size gives an honest empty with the reason."""
    result = run(ask("trousers size L", snap), snap)
    assert result.status == "empty_na" and result.cards == []
    assert [g.kind for g in result.gaps] == ["na"]


def test_white_shirt_in_s_not_the_expensive_ones(snap: Snapshot) -> None:
    """The lower median of the eight candidates is the record price 900."""
    q = ask("white shirt in S, not the expensive ones", snap)
    assert q.price_rel == "not_expensive"
    result = run(q, snap)
    assert result.cutoff == 900
    assert [(c.pid, c.variants[0].price) for c in result.cards] == [
        ("P-04101", 650), ("P-04125", 650), ("P-04137", 700), ("P-04104", 900)]


@pytest.mark.parametrize("message, route", [
    ("how long do I have to return something", "help"),
    ("do I pay for return pickup", "help"),
    ("where's my order", "help"),
    ("where\u2019s my order", "help"),
    ("hi", "chitchat"),
])
def test_other_rows_route(snap: Snapshot, message: str, route: str) -> None:
    """Help, tracking and greeting rows take the right route; help gets no pick from rules."""
    q = ask(message, snap)
    assert q.route == route and q.constraints == [] and q.help is None


def test_is_this_available_in_xl_asks_which_product(snap: Snapshot) -> None:
    """A size with nothing to attach to is a clarify, not a search."""
    parse = rules_parse("is this available in XL", snap)
    assert (parse.route, parse.error) == ("clarify", "no_referent")
    q = build_query("is this available in XL", parse, snap)
    assert (q.route, q.clarify_reason) == ("clarify", "no_referent")


def test_doodh_is_out_of_catalog_without_a_price_clarify(snap: Snapshot) -> None:
    """The "500" in "500ml" is a unit, and non-product routes skip the tripwire anyway."""
    q = ask("500ml doodh chahiye", snap)
    assert q.route == "out_of_catalog" and q.clarify_reason is None and q.constraints == []


def test_jeans_are_not_stocked(snap: Snapshot) -> None:
    """A category we don't sell goes out of catalog, with the word kept as Unhandled."""
    q = ask("jeans under 2000", snap)
    assert q.route == "out_of_catalog" and q.clarify_reason is None
    assert q.unhandled == [Unhandled("jeans", "category_not_stocked")]


# ---------------------------------------------------------------------------
# Ledger guards, fed Parses a model could return
# ---------------------------------------------------------------------------


def test_parse_that_includes_maroon_still_excludes_it(snap: Snapshot) -> None:
    """The negation guard reads the message, so an include in the Parse becomes an exclusion."""
    parse = Parse(route="product", source="llm", mentions=[
        Mention("category", "kurta", "kurta"),
        Mention("color", "maroon", "maroon", negated=False),
    ])
    q = build_query("kurta but not maroon", parse, snap)
    assert q.mode == "llm"
    assert q.constraints == [
        Constraint("category", "in", ("Kurtas",), "kurta"),
        Constraint("color", "not_in", ("Maroon",), "not maroon"),
    ]


def test_negated_attribute_in_parse_becomes_not_in(snap: Snapshot) -> None:
    """The same guard covers attributes, and material uses not_contains."""
    parse = Parse(route="product", source="llm", mentions=[
        Mention("category", "shirt", "shirt"),
        Mention("attribute", "polyester", "polyester", field="material"),
    ])
    q = build_query("shirt without polyester", parse, snap)
    assert ("material", "not_contains", ("polyester",)) in shape(q)


def test_lost_budget_makes_the_ledger_clarify(snap: Snapshot) -> None:
    """The Parse dropped "1.5k"; the tripwire sees the amount and the cue and asks."""
    parse = Parse(route="product", source="llm", mentions=[
        Mention("category", "shirt", "shirt"),
        Mention("color", "navy", "navy"),
    ])
    q = build_query("navy shirt under 1.5k", parse, snap)
    assert (q.route, q.clarify_reason) == ("clarify", "budget_unreadable")


def test_amount_without_a_price_word_is_exempt(snap: Snapshot) -> None:
    """With no cue word the amount is only noted, and the search still runs."""
    parse = Parse(route="product", source="llm", mentions=[Mention("category", "shirt", "shirt")])
    q = build_query("shirt 1500", parse, snap)
    assert q.route == "product"
    assert any(n.startswith("exempt") for n in q.notes)


@pytest.mark.parametrize("message", ["maxi dress", "2 shirts under 1500", "kurta size 40"])
def test_counts_and_words_do_not_trip_the_budget_check(snap: Snapshot, message: str) -> None:
    """"maxi", a count and a measure are not budgets."""
    assert ask(message, snap).route == "product"


def test_span_not_in_the_message_is_dropped(snap: Snapshot) -> None:
    """A mention the shopper never wrote cannot become a constraint."""
    parse = Parse(route="product", source="llm", mentions=[
        Mention("category", "kurta", "kurta"),
        Mention("color", "blue", "periwinkle"),
    ])
    q = build_query("kurta please", parse, snap)
    assert shape(q) == {("category", "in", ("Kurtas",))}
    assert any("periwinkle" in n for n in q.notes)


def test_slot_and_cue_disagreeing_asks_the_shopper(snap: Snapshot) -> None:
    """A max slot on "above 1500" is a direction conflict."""
    parse = Parse(route="product", source="llm", mentions=[
        Mention("category", "kurta", "kurta"),
        Mention("price", "above 1500", "above 1500", bound="max"),
    ])
    q = build_query("kurta above 1500", parse, snap)
    assert (q.route, q.clarify_reason) == ("clarify", "direction_conflict")


def test_asking_for_and_ruling_out_the_same_colour_asks(snap: Snapshot) -> None:
    """"Navy shirt, not navy" is a contradiction, not a search."""
    q = ask("navy shirt, not navy", snap)
    assert (q.route, q.clarify_reason) == ("clarify", "value_conflict")


def test_duplicates_are_noted_once(snap: Snapshot) -> None:
    """A size said twice is one constraint value and one note."""
    q = ask("shirt in L or L", snap)
    assert shape(q) == {("category", "in", ("Shirts",)), ("size", "in", ("L",))}
    assert q.notes.count("duplicate size L") == 1


def test_follow_up_cue_is_flagged_and_degraded_mode_is_named(snap: Snapshot) -> None:
    """A message that starts like a follow-up gets no_context; a fallback names its reason."""
    parse = rules_parse("then show white", snap)
    q = build_query("then show white", parse, snap, degraded_reason="no_key")
    assert "no_context" in q.notes
    assert q.mode == "degraded:no_key"

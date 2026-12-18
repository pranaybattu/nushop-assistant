"""Gate tests for the renderer and the number guard.

They protect the founder rules: card lines carry record prices and stock only, the guard
refuses any number a Claim doesn't back, the config never changes which variants appear,
and help answers are the source text word for word.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from nushop.build.snapshot import load_snapshot
from nushop.config import Config
from nushop.render.guard import NO_SAFE_REPLY, check, safe_render
from nushop.render.render import (
    CARD_LINE_RE,
    card_line,
    product_tokens,
    render_help,
    render_product,
)
from nushop.types import (
    Alternative,
    Card,
    Claim,
    Constraint,
    HelpOutcome,
    Op,
    Query,
    Result,
    Variant,
)

RAW = Path(__file__).resolve().parents[1] / "data" / "raw"
NO_CLAIMS: list[Claim] = []


@pytest.fixture(scope="module")
def snap():
    """The snapshot built from the real data."""
    return load_snapshot(RAW)


def make_card(snap, pid: str, *skus: str) -> Card:
    """A Card holding the named variants of one product, taken straight from the snapshot."""
    variants = [r for r in snap.rows if r.pid == pid and r.sku in skus]
    assert len(variants) == len(skus), (pid, skus)
    first = variants[0]
    return Card(pid, first.title, first.brand, first.bare, variants)


def con(field: str, op: Op, *values, span: str = "x") -> Constraint:
    """A hand-built constraint."""
    return Constraint(field, op, tuple(values), span)


@pytest.fixture(scope="module")
def shirt_case(snap):
    """A results reply with a shirt, a W32 trouser with inseam and a bare trouser."""
    query = Query(
        "product",
        [con("category", "in", "Trousers"), con("waist", "in", 32), con("price", "le", 2200)],
    )
    cards = [
        make_card(snap, "P-04164", "NE-TR-BEI-32-32-849"),
        make_card(snap, "P-04179", "GEN-4381"),
        make_card(snap, "P-04101", "NE-SH-WHI-S-420"),
    ]
    return query, Result("results", cards=cards, funnel={})


def card_lines(text: str) -> list[str]:
    """The lines of a reply that are in the card format."""
    return [line for line in text.split("\n") if CARD_LINE_RE.match(line)]


def test_card_line_matches_the_eval_regex(snap, shirt_case):
    """Card lines parse with the eval's regex and repeat the record price and stock.

    It also covers the alternative lines for "navy shirt in L under 1500".
    """
    query, result = shirt_case
    text, claims = render_product(query, result, Config())
    lines = card_lines(text)
    variants = [v for c in result.cards for v in c.variants]
    assert len(lines) == len(variants) == 3
    for line, v in zip(lines, variants, strict=True):
        match = CARD_LINE_RE.match(line)
        assert match
        pid, sku, _label, price, stock = match.groups()
        assert (pid, sku) == (v.pid, v.sku)
        assert (int(price.replace(",", "")), int(stock)) == (v.price, v.stock)
    assert lines[0] == (
        "[P-04164 · NE-TR-BEI-32-32-849] Beige / W32 / 32 in · ₹1,550 · MRP ₹2,750 · 14 in stock"
    )
    assert "[P-04179 · GEN-4381] Beige / W32 · ₹2,150 · 6 in stock" in lines
    assert "Searched for: Trousers · Waist 32 · ≤ ₹2,200 · In stock" in text

    # Alternatives sit behind a label on the same line, so a line parser never counts them.
    price = con("price", "lt", 1500, span="under 1500")
    color = con("color", "in", "Navy", span="navy")
    query = Query(
        "product",
        [con("category", "in", "Shirts"), color, con("size", "in", "L"), price],
    )
    result = Result(
        "empty_relaxed",
        alternatives=[
            Alternative(price, make_card(snap, "P-04129", "NE-SH-NAV-L-731")),
            Alternative(color, make_card(snap, "P-01001", "NF-SH-WHT-L")),
        ],
    )
    text, claims = render_product(query, result, Config())
    assert "Nothing matched all of that. Closest if you're flexible:" in text
    assert "Over your ₹1,500 budget: [P-04129 · NE-SH-NAV-L-731] Navy / L · ₹1,600" in text
    assert "In White instead of Navy: [P-01001 · NF-SH-WHT-L] White / L · ₹1,299" in text
    assert card_lines(text) == []  # near-misses never look like matches to a line parser
    assert safe_render(text, claims, product_tokens(result))[1] == []


def test_guard_catches_numbers_that_are_not_claims(shirt_case):
    """Every way of writing a price is a violation when no Claim backs it.

    A claim only covers its own number written the way our templates write it, and a
    violation in a real reply sends it down to its card lines.
    """
    for written in ["₹999", "1.3k", "Rs 999", "١٢٩٩", "₹1,000.0", "₹1,299"]:
        assert check(f"It costs {written} today.", NO_CLAIMS, []) != [], written
    claims = [Claim("price", 1299, "P-1/S.price")]
    assert check("₹1,299 and 1299", claims, []) == []
    for written in ["Rs 1299", "1.3k", "₹1,299.0", "١٢٩٩"]:
        assert check(f"It costs {written} today.", claims, []) != [], written

    query, result = shirt_case
    text, claims = render_product(query, result, Config())
    tokens = product_tokens(result)
    safe, violations = safe_render(text + "\nOnly ₹999 today.", claims, tokens)
    assert violations and "999" in violations[0]
    assert safe.split("\n") == card_lines(text)
    assert safe_render("Only ₹999 today.", claims, tokens) == (NO_SAFE_REPLY, violations)


def test_guard_passes_ids_labels_and_contact_details(snap):
    """W34, SKUs, pids and the HC-011 contact are allowed; a stray 999 next to them is not."""
    tokens = ["W34", "GEN-8095", "NE-SH-NAV-L-731", "P-04129"]
    text = "[P-04129 · NE-SH-NAV-L-731] Navy / W34 · GEN-8095"
    assert check(text, NO_CLAIMS, tokens) == []
    assert check(text + " ₹999", NO_CLAIMS, tokens) != []
    assert check("Cheap W34", NO_CLAIMS, []) != []  # without the token it would be a violation

    outcome = HelpOutcome(abstain_reason="not_covered")
    reply, claims = render_help(outcome, Config())
    assert "help@nushop.in" in reply and "10am-7pm" in reply
    assert safe_render(reply, claims)[1] == []
    phone = Claim("quote", "Call us on +91 80 4000 1234.", "HC-011")  # HC-011 lists no phone yet
    assert check("Call us on +91 80 4000 1234.", [phone], []) == []
    assert check("Call us on +91 80 4000 1234.", NO_CLAIMS, []) != []


def test_config_does_not_change_the_cards(snap, shirt_case):
    """Three configs give identical card lines; a smaller max_results gives a prefix."""
    query, result = shirt_case
    configs = [
        Config(),
        Config(persona="brisk_minimal", verbosity="terse", show_reasoning=False),
        Config(persona="warm_helpful", verbosity="detailed", max_results=10),
    ]
    outputs = [render_product(query, result, cfg) for cfg in configs]
    lines = [card_lines(text) for text, _ in outputs]
    assert lines[0] == lines[1] == lines[2] and len(lines[0]) == 3
    for text, claims in outputs:
        assert safe_render(text, claims, product_tokens(result)) == (text, [])
    assert len({text for text, _ in outputs}) == 3  # the prose does differ
    short, _ = render_product(query, result, Config(max_results=2))
    assert card_lines(short) == lines[0][:2]
    assert "Showing 2 of 3 matching products." in short


def test_mrp_is_hidden_when_price_is_above_it(snap):
    """A row whose price is above its MRP never prints an MRP, in a card line or a claim."""
    odd = [r for r in snap.rows if r.mrp is not None and r.price > r.mrp]
    assert len(odd) == 12
    row: Variant = odd[0]
    assert not row.mrp_display
    assert "MRP" not in card_line(row)
    card = Card(row.pid, row.title, row.brand, row.bare, [row])
    text, claims = render_product(Query("product"), Result("results", cards=[card]), Config())
    assert "MRP" not in text
    assert all(c.kind != "mrp" for c in claims)


def test_help_answer_is_the_source_text(snap):
    """The printed section body is a substring of the help file, followed by its citation."""
    unit = next(u for u in snap.help if u.unit_id == "HC-014#returning-for-a-refund")
    support = "Returns are accepted within **10 days** of delivery."
    assert support in unit.body
    text, claims = render_help(HelpOutcome(unit=unit, support=support), Config())
    source = (RAW / "help_centre" / "HC-014_returns-exchanges.md").read_text(encoding="utf-8")
    assert unit.body in source and unit.body in text
    assert text.split("\n\n")[0].endswith(support)
    assert (
        "Source: Returns & exchanges · Returning for a refund · "
        "https://nushop.in/help/returns-exchanges#returning-for-a-refund · HC-014 · v3 · "
        "updated 2026-07-14"
    ) in text
    assert safe_render(text, claims) == (text, [])
    assert re.search(r"\*\*Returning for a refund\*\*\n" + re.escape(unit.body), text)

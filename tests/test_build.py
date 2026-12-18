"""Gate tests for the snapshot build. Each one protects a founder rule."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from nushop.build.selfcheck import check_pins
from nushop.build.snapshot import load_snapshot

RAW = Path(__file__).resolve().parents[1] / "data" / "raw"


@pytest.fixture(scope="module")
def snap():
    """The snapshot built from the real data."""
    return load_snapshot(RAW)


def test_count_pins_hold(snap):
    """The data is the data we designed against (53 bare, 537 variants, 22 units...)."""
    check_pins(snap, strict=True)


def test_bare_title_gives_material_and_cut(snap):
    """P-03007 'Cotton Straight Kurta' is cotton, cut straight, both read from the title."""
    row = next(r for r in snap.rows if r.pid == "P-03007")
    assert (row.get("material").value, row.get("material").source) == ("cotton", "title")
    assert (row.get("cut").value, row.get("cut").source) == ("straight", "title")
    assert row.category == "Kurtas"


def test_trousers_size_is_not_applicable(snap):
    """Trousers have waists, not S-XXL, and every trouser row says so."""
    assert snap.applicable["Trousers"]["size"] == "trousers come in waist sizes (28–38), not S–XXL"
    assert snap.applicable["Trousers"]["waist"] is None
    assert all(r.get("size").state == "na" for r in snap.rows if r.category == "Trousers")


def test_only_current_help_articles(snap):
    """HC-009 is superseded and must not exist; HC-014's exchange anchor is the override."""
    ids = {u.article_id for u in snap.help}
    assert "HC-009" not in ids
    assert "HC-014" in ids
    exchange = next(u for u in snap.help if u.unit_id == "HC-014#exchanging-for-a-different-size")
    assert exchange.anchor == "different-size"


def test_duplicate_sku_is_two_products(snap):
    """LC-DR-RUS-S-157 is sold by two products at different prices; both rows survive."""
    rows = [r for r in snap.rows if r.sku == "LC-DR-RUS-S-157"]
    assert len({r.pid for r in rows}) == 2
    assert sorted(r.price for r in rows) == [1200, 2600]


def test_descriptions_add_no_fact(snap):
    """For bare products the description only repeats the title, plus a few filler words."""

    def words(text: str) -> set[str]:
        """Lowercase alphabetic words, so title 'W34' gives 'w' and 'waist 34' adds only 'waist'."""
        return set(re.findall(r"[a-z]+", text.lower()))

    products = json.loads((RAW / "catalog.json").read_text(encoding="utf-8"))
    bare = [p for p in products if not p["option_types"] and not p["attributes"]]
    assert len(bare) == 53
    for p in bare:
        extra = words(p["description"]) - words(p["title"])
        assert extra <= {"size", "waist", "pure"}, (p["product_id"], extra)

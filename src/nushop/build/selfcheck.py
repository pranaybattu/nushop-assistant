"""Checks that run on every build: fatal invariants and the count pins.

An invariant failure means the data is not what the rest of the code assumes, so the
build stops with a message naming the problem. A count pin only says the data
differs from the one we developed against, so it warns (or raises when strict).
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from collections.abc import Collection
from pathlib import Path
from typing import Any

from nushop.build.title_parse import parse_title
from nushop.types import Snapshot

PINS_PATH = Path(__file__).resolve().parents[3] / "expected_counts.json"

PATH_CATEGORY = {
    ("Men", "Topwear"): "Shirts",
    ("Men", "Bottomwear"): "Trousers",
    ("Women", "Ethnic"): "Kurtas",
    ("Women", "Westernwear"): "Dresses",
}


class SnapshotError(Exception):
    """The raw data breaks an assumption the pipeline depends on."""


def _is_int(value: Any) -> bool:
    """True for real ints; bool is excluded because True == 1 would slip through."""
    return isinstance(value, int) and not isinstance(value, bool)


def check_catalog(
    products: list[dict[str, Any]], colors: Collection[str], materials: Collection[str]
) -> None:
    """Raise SnapshotError on the first fatal invariant the raw catalog breaks."""
    seen: set[tuple[str, str]] = set()
    for p in products:
        pid = p["product_id"]
        is_bare = not p["option_types"] and not p["attributes"]
        path = p["category_path"]
        expected = PATH_CATEGORY.get((path[0], path[1]))
        if expected is None:
            raise SnapshotError(f"{pid}: category path {path[:2]} is not one we know")

        if is_bare:
            try:
                parsed = parse_title(p["title"], colors, materials)
            except ValueError as err:
                raise SnapshotError(f"{pid}: bare title does not parse: {err}") from err
            garment_category = parsed.category
        else:
            garment_category = path[2]
        if garment_category is None or garment_category != expected:
            raise SnapshotError(
                f"{pid}: category {garment_category!r} disagrees with path {path[:2]}"
                f" (expected {expected})"
            )
        if path[2] is not None and path[2] != expected:
            raise SnapshotError(f"{pid}: leaf {path[2]!r} disagrees with path {path[:2]}")

        option_names = {o["name"] for o in p["option_types"]}
        for v in p["variants"]:
            sku = v["sku"]
            if not _is_int(v["price"]) or v["price"] <= 0:
                raise SnapshotError(f"{pid}/{sku}: price must be an int > 0, got {v['price']!r}")
            if not _is_int(v["stock"]) or v["stock"] < 0:
                raise SnapshotError(f"{pid}/{sku}: stock must be an int >= 0, got {v['stock']!r}")
            if (pid, sku) in seen:
                raise SnapshotError(f"{pid}/{sku}: (pid, sku) appears twice")
            seen.add((pid, sku))
            extra = set(v["options"]) - option_names
            if extra:
                raise SnapshotError(f"{pid}/{sku}: options {sorted(extra)} not in option_types")
            color = v["options"].get("color")
            if color is not None and color not in colors:
                raise SnapshotError(f"{pid}/{sku}: colour {color!r} is not in the colour vocab")


def count_pins(snapshot: Snapshot) -> dict[str, int]:
    """Count the things the pins are about, using only what the snapshot holds."""
    pids_by_sku: dict[str, set[str]] = defaultdict(set)
    for r in snapshot.rows:
        pids_by_sku[r.sku].add(r.pid)
    return {
        "bare_products": len({r.pid for r in snapshot.rows if r.bare}),
        # The category field says "title" when the leaf was null and we filled it in.
        "null_leaf": len({r.pid for r in snapshot.rows if r.get("category").source == "title"}),
        "duplicate_skus": sum(1 for pids in pids_by_sku.values() if len(pids) > 1),
        "price_over_mrp": sum(1 for r in snapshot.rows if r.mrp is not None and r.mrp < r.price),
        "variants": len(snapshot.rows),
        "in_stock": len(snapshot.in_stock()),
        "current_articles": len({u.article_id for u in snapshot.help}),
        "help_units": len(snapshot.help),
    }


def check_pins(snapshot: Snapshot, strict: bool) -> None:
    """Compare the snapshot's counts with expected_counts.json.

    A difference prints a warning to stderr, or raises SnapshotError when strict.
    """
    expected = json.loads(PINS_PATH.read_text(encoding="utf-8"))
    actual = count_pins(snapshot)
    problems = [
        f"{name}: expected {want}, got {actual[name]}"
        for name, want in expected.items()
        if actual.get(name) != want
    ]
    if not problems:
        return
    message = "count pins differ: " + "; ".join(problems)
    if strict:
        raise SnapshotError(message)
    print(f"warning: {message}", file=sys.stderr)

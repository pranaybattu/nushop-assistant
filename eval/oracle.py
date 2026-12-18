"""Independent ground truth for the eval.

Reads data/raw/catalog.json with its own parser and answers "which variants
qualify for this gold query?". It imports nothing from nushop on purpose: if
production and the oracle shared code, they would share bugs.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from typing import Any

Row = dict[str, Any]
Gold = dict[str, Any]

# Title garment word -> category. Bare products often have a null leaf category.
_GARMENTS = {"Kurta": "Kurtas", "Shirt": "Shirts", "Trousers": "Trousers", "Dress": "Dresses"}
_STRICT_TO_INCLUSIVE = {"lt": "le", "gt": "ge"}
_FLASHY = ["sequin", "beaded"]


def _parse_bare_title(title: str) -> dict[str, Any]:
    """Split "<material> <Garment> - <Colour> - <Size|W##>" into known facts.

    Raises ValueError on any other shape, so a catalog change cannot slip by.
    """
    parts = [p.strip() for p in title.split(" - ")]
    if len(parts) != 3:
        raise ValueError(f"unexpected bare title: {title!r}")
    head, color, tail = parts
    *material, garment = head.split()
    if garment not in _GARMENTS:
        raise ValueError(f"unknown garment in title: {title!r}")
    facts: dict[str, Any] = {"category": _GARMENTS[garment], "color": color}
    if material:
        facts["material"] = " ".join(material).lower()
    waist = re.fullmatch(r"W(\d+)", tail)
    if waist:
        facts["waist"] = int(waist.group(1))
    else:
        facts["size"] = tail
    return facts


def load_rows(path: str) -> list[dict]:
    """Flatten catalog.json into one row per variant.

    Each row has pid, sku, price, mrp, stock, category, bare (True when the
    product has no option_types) and fields (the known facts for that row).
    """
    with open(path, encoding="utf-8") as fh:
        products = json.load(fh)
    rows: list[Row] = []
    for p in products:
        bare = not p["option_types"]
        for v in p["variants"]:
            if bare:
                fields = _parse_bare_title(p["title"])
            else:
                fields = {**p["attributes"], **v["options"], "category": p["category_path"][-1]}
            fields["price"] = v["price"]
            rows.append({"pid": p["product_id"], "sku": v["sku"], "price": v["price"],
                         "mrp": v["mrp"], "stock": v["stock"], "category": fields["category"],
                         "bare": bare, "fields": fields})
    return rows


def _applicability(rows: list[Row]) -> dict[str, set[str]]:
    """Map category -> fields that any structured (non-bare) product in it has."""
    applies: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        if not r["bare"]:
            applies[r["category"]] |= set(r["fields"])
    return applies


def _check(applies: dict[str, set[str]], row: Row, c: dict, inclusive: bool = False) -> str:
    """Evaluate one constraint on one row: pass, fail, unknown or na."""
    field, op, values = c["field"], c["op"], c["values"]
    if field not in row["fields"]:
        return "unknown" if field in applies[row["category"]] else "na"
    have = row["fields"][field]
    if inclusive:
        op = _STRICT_TO_INCLUSIVE.get(op, op)
    text = str(have).lower()
    wanted = [str(v).lower() for v in values]
    ok = {
        "in": lambda: text in wanted,
        "not_in": lambda: text not in wanted,
        "contains": lambda: any(w in text for w in wanted),
        "not_contains": lambda: not any(w in text for w in wanted),
        "lt": lambda: have < values[0],
        "le": lambda: have <= values[0],
        "gt": lambda: have > values[0],
        "ge": lambda: have >= values[0],
    }[op]()
    return "pass" if ok else "fail"


def _constraints_for(row: Row, gold: Gold) -> list[dict]:
    """Gold constraints plus the not_flashy rule, which only bites on dresses."""
    cons = list(gold.get("constraints", []))
    if gold.get("not_flashy") and row["category"] == "Dresses":
        cons.append({"field": "embellishment", "op": "not_in", "values": _FLASHY})
    return cons


def _offers(rows: list[Row], gold: Gold, applies: dict, inclusive: bool) -> tuple[list[Row], Any]:
    """Return the passing in-stock rows and the not_expensive cutoff (or None)."""
    passing = [r for r in rows if r["stock"] > 0 and all(
        _check(applies, r, c, inclusive) == "pass" for c in _constraints_for(r, gold))]
    cutoff = None
    if gold.get("price_rel") == "not_expensive" and len(passing) >= 4:
        cutoff = sorted(r["price"] for r in passing)[math.ceil(len(passing) / 2) - 1]
        passing = [r for r in passing if r["price"] <= cutoff]
    return passing, cutoff


def solve(rows: list[dict], gold: dict) -> dict:
    """Compute the expected answer for one gold query.

    Returns offers, inclusive_offers, boundary_cases, unknown_excluded,
    na_fields, cutoff and empty. Strict price ops are honoured for offers and
    loosened to inclusive only for inclusive_offers.
    """
    applies = _applicability(rows)
    strict, cutoff = _offers(rows, gold, applies, inclusive=False)
    inclusive, _ = _offers(rows, gold, applies, inclusive=True)
    offers = {(r["pid"], r["sku"]) for r in strict}
    inclusive_offers = {(r["pid"], r["sku"]) for r in inclusive}

    unknown_pids: dict[str, set[str]] = defaultdict(set)
    na_fields: set[str] = set()
    cat_cons = [c for c in gold.get("constraints", []) if c["field"] == "category"]
    for r in rows:
        if r["stock"] <= 0:
            continue
        states = [(c["field"], _check(applies, r, c)) for c in _constraints_for(r, gold)]
        bad = [(f, s) for f, s in states if s != "pass"]
        if len(bad) == 1 and bad[0][1] == "unknown":
            unknown_pids[bad[0][0]].add(r["pid"])
        if all(_check(applies, r, c) == "pass" for c in cat_cons):
            na_fields |= {f for f, s in states[: len(gold.get("constraints", []))] if s == "na"}
    return {
        "offers": offers,
        "inclusive_offers": inclusive_offers,
        "boundary_cases": len(inclusive_offers - offers),
        "unknown_excluded": {f: len(p) for f, p in sorted(unknown_pids.items())},
        "na_fields": sorted(na_fields),
        "cutoff": cutoff,
        "empty": not offers,
    }


def is_valid_alternative(rows: list[dict], gold: dict, pid: str, sku: str,
                         relaxed_field: str) -> bool:
    """True if this row is in stock, fails only relaxed_field, and passes the rest.

    price_rel is ignored: its cutoff depends on the constraint set, and an
    alternative is not drawn from that set.
    """
    applies = _applicability(rows)
    matches = [r for r in rows if r["pid"] == pid and r["sku"] == sku]
    if len(matches) != 1 or matches[0]["stock"] <= 0:
        return False
    row = matches[0]
    states: dict[str, list[str]] = defaultdict(list)
    for c in _constraints_for(row, gold):
        states[c["field"]].append(_check(applies, row, c))
    failed = {f for f, s in states.items() if "fail" in s}
    others_pass = all(set(s) == {"pass"} for f, s in states.items() if f != relaxed_field)
    return failed == {relaxed_field} and others_pass

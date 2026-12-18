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
_NEVER_RELAXED = {"category", "size", "waist", "inseam"}
_EXCLUSIONS = {"not_in", "not_contains"}
# Which price ops belong to each side of a budget.
_PRICE_SIDES = {"price_max": {"lt", "le"}, "price_min": {"gt", "ge"}}


def _parse_bare_title(title: str, cuts: dict[str, str]) -> dict[str, Any]:
    """Split "<material> <Garment> - <Colour> - <Size|W##>" into known facts.

    cuts maps a lower-case cut word to its catalog spelling. Those words are
    taken out of the material phrase, so "Cotton Straight Kurta" is cotton,
    straight. Raises ValueError on any other shape, so a catalog change cannot
    slip by.
    """
    parts = [p.strip() for p in title.split(" - ")]
    if len(parts) != 3:
        raise ValueError(f"unexpected bare title: {title!r}")
    head, color, tail = parts
    *words, garment = head.split()
    if garment not in _GARMENTS:
        raise ValueError(f"unknown garment in title: {title!r}")
    found = [w for w in words if w.lower() in cuts]
    if len(found) > 1:
        raise ValueError(f"more than one cut word in title: {title!r}")
    material = [w for w in words if w not in found]
    facts: dict[str, Any] = {"category": _GARMENTS[garment], "color": color}
    if found:
        facts["cut"] = cuts[found[0].lower()]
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

    Each row has pid, sku, price, stock, category, bare (True when the
    product has no option_types) and fields (the known facts for that row).
    The cut vocabulary for bare titles is read from the structured products.
    """
    with open(path, encoding="utf-8") as fh:
        products = json.load(fh)
    cuts = {p["attributes"]["cut"].lower(): p["attributes"]["cut"]
            for p in products if p["option_types"] and "cut" in p["attributes"]}
    rows: list[Row] = []
    for p in products:
        bare = not p["option_types"]
        for v in p["variants"]:
            if bare:
                fields = _parse_bare_title(p["title"], cuts)
            else:
                fields = {**p["attributes"], **v["options"], "category": p["category_path"][-1]}
            fields["price"] = v["price"]
            rows.append({"pid": p["product_id"], "sku": v["sku"], "price": v["price"],
                         "stock": v["stock"], "category": fields["category"],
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
    """Gold constraints plus the not_flashy rule, which only bites on dresses.

    The rule's constraint carries implicit=True so callers can tell it apart
    from what the shopper actually asked for.
    """
    cons = list(gold.get("constraints", []))
    if gold.get("not_flashy") and row["category"] == "Dresses":
        cons.append({"field": "embellishment", "op": "not_in", "values": _FLASHY,
                     "implicit": True})
    return cons


def _passing(rows: list[Row], gold: Gold, applies: dict, inclusive: bool) -> list[Row]:
    """Return the in-stock rows that pass every constraint."""
    return [r for r in rows if r["stock"] > 0 and all(
        _check(applies, r, c, inclusive) == "pass" for c in _constraints_for(r, gold))]


def _cutoff(gold: Gold, passing: list[Row]) -> int | None:
    """Return the not_expensive price cutoff (the lower median), or None.

    None means the query is not price-relative or has fewer than four
    candidates, where "the expensive ones" is not meaningful.
    """
    if gold.get("price_rel") != "not_expensive" or len(passing) < 4:
        return None
    return sorted(r["price"] for r in passing)[math.ceil(len(passing) / 2) - 1]


def solve(rows: list[dict], gold: dict) -> dict:
    """Compute the expected answer for one gold query.

    Returns offers, inclusive_offers, boundary_cases, unknown_excluded,
    na_fields, cutoff and empty. Strict price ops are honoured for offers and
    loosened to inclusive only for inclusive_offers. Both sets use the cutoff
    taken from the strict candidates, so inclusive_offers is always a superset.
    """
    applies = _applicability(rows)
    strict = _passing(rows, gold, applies, inclusive=False)
    inclusive = _passing(rows, gold, applies, inclusive=True)
    cutoff = _cutoff(gold, strict)
    if cutoff is not None:
        strict = [r for r in strict if r["price"] <= cutoff]
        inclusive = [r for r in inclusive if r["price"] <= cutoff]
    offers = {(r["pid"], r["sku"]) for r in strict}
    inclusive_offers = {(r["pid"], r["sku"]) for r in inclusive}

    unknown_pids: dict[str, set[str]] = defaultdict(set)
    na_fields: set[str] = set()
    cat_cons = [c for c in gold.get("constraints", []) if c["field"] == "category"]
    for r in rows:
        if r["stock"] <= 0:
            continue
        states = [(c, _check(applies, r, c)) for c in _constraints_for(r, gold)]
        bad = [(c["field"], s) for c, s in states if s != "pass"]
        if len(bad) == 1 and bad[0][1] == "unknown":
            unknown_pids[bad[0][0]].add(r["pid"])
        if all(_check(applies, r, c) == "pass" for c in cat_cons):
            na_fields |= {c["field"] for c, s in states if s == "na" and not c.get("implicit")}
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
    """True if this row is a legitimate alternative when relaxed_field is loosened.

    The row must be in stock, fail only the relaxed constraint(s) and pass the
    rest. Category, size, waist and inseam are never relaxed, and neither is a
    field that carries a not_in / not_contains exclusion. For price, pass
    "price_max" (or "price" for the same thing) when the row broke the upper
    bound, in which case it must also cost at most 1.25 times that bound, or
    "price_min" when it broke the lower bound. price_rel is ignored: its cutoff
    depends on the constraint set, and an alternative is not drawn from that set.
    """
    if relaxed_field == "price":
        relaxed_field = "price_max"
    if relaxed_field in _NEVER_RELAXED:
        return False
    is_price = relaxed_field in _PRICE_SIDES
    field = "price" if is_price else relaxed_field
    matches = [r for r in rows if r["pid"] == pid and r["sku"] == sku]
    if len(matches) != 1 or matches[0]["stock"] <= 0:
        return False
    row = matches[0]
    applies = _applicability(rows)
    cons = _constraints_for(row, gold)
    if any(c["field"] == field and c["op"] in _EXCLUSIONS for c in cons):
        return False

    def is_relaxed(c: dict) -> bool:
        """Whether this constraint is the one being loosened."""
        return c["field"] == field and (not is_price or c["op"] in _PRICE_SIDES[relaxed_field])

    broke_relaxed = False
    for c in cons:
        state = _check(applies, row, c)
        if not is_relaxed(c):
            if state != "pass":
                return False
        elif state == "fail":
            broke_relaxed = True
        elif state != "pass":
            return False
    if not broke_relaxed:
        return False
    if relaxed_field == "price_max":
        bounds = [c["values"][0] for c in cons if is_relaxed(c)]
        return row["price"] * 4 <= min(bounds) * 5
    return True

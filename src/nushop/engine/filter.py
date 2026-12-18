"""Three-state constraint checks and the filter that finds Offers.

Every (variant, constraint) pair is pass, fail, unknown or na. Only pass lets a
variant through: a field we don't know is never treated as a match, not even for
an exclusion like "not embroidered". Variants that miss by a single unknown
field are counted per field so the shopper can be told what was left out.
"""

from __future__ import annotations

import operator
from collections import defaultdict
from collections.abc import Callable
from typing import Any, Literal, NamedTuple

from nushop.policy import NOT_FLASHY
from nushop.types import Constraint, Gap, Query, Snapshot, Variant

State = Literal["pass", "fail", "unknown", "na"]

# Fields that are never "na" for a category, so the applicability check skips them.
_NOT_REGISTRY_FIELDS = ("category", "price")


_COMPARISONS: dict[str, Callable[[Any, Any], bool]] = {
    "lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge,
}


class Found(NamedTuple):
    """In-stock variants that pass every constraint, plus the counts and gaps seen on the way."""

    candidates: list[Variant]
    funnel: dict[str, int]
    gaps: list[Gap]


def _holds(op: str, value: Any, wanted: tuple[Any, ...]) -> bool:
    """Apply one operator to a known value. An empty ``wanted`` matches nothing for include ops."""
    if op in _COMPARISONS:
        return _COMPARISONS[op](value, wanted[0])
    # Text and numbers compare as lowercase strings, so 32 matches "32" and "Navy" matches "navy".
    text = str(value).lower()
    targets = [str(w).lower() for w in wanted]
    if op == "in":
        return text in targets
    if op == "not_in":
        return text not in targets
    if op == "contains":
        return any(t in text for t in targets)
    return not any(t in text for t in targets)  # not_contains


def check(variant: Variant, constraint: Constraint) -> State:
    """Say whether one variant passes one constraint, or why we can't tell.

    "unknown" and "na" come from the field's state on the variant and are never a pass,
    whatever the operator.
    """
    if constraint.field == "price":
        value: Any = variant.price
    else:
        field_value = variant.get(constraint.field)
        if field_value.state != "known":
            return "na" if field_value.state == "na" else "unknown"
        value = field_value.value
    return "pass" if _holds(constraint.op, value, constraint.values) else "fail"


def constraints_for(query: Query, variant: Variant) -> list[Constraint]:
    """Return the query's constraints plus any hidden ones the style adds for this variant.

    "Not flashy" hides sequin and beaded dresses, so for a dress it adds an embellishment
    exclusion. The extra constraint is never relaxed.
    """
    constraints = list(query.constraints)
    if "not_flashy" in query.style:
        rule = NOT_FLASHY.get(variant.category)
        if rule is not None and rule.exclude is not None:
            constraints.append(
                Constraint(rule.exclude.field, "not_in", rule.exclude.values, "not flashy")
            )
    return constraints


def na_gaps(query: Query, snapshot: Snapshot) -> list[Gap]:
    """Return one "na" gap per constrained field that doesn't exist for the asked category.

    Empty when the query names no category: each variant is then judged on its own.
    """
    category = query.category()
    if category is None or category not in snapshot.applicable:
        return []
    gaps: list[Gap] = []
    seen: set[str] = set()
    for c in query.constraints:
        if c.field in _NOT_REGISTRY_FIELDS or c.field in seen:
            continue
        reason = snapshot.applicable[category].get(c.field)
        if reason is not None:
            seen.add(c.field)
            gaps.append(Gap("na", {"field": c.field, "reason": reason, "category": category}))
    return gaps


def funnel_head(query: Query, snapshot: Snapshot) -> tuple[list[Variant], dict[str, int]]:
    """Return the in-stock variants of the asked category, with the first two funnel counts."""
    in_stock = snapshot.in_stock()
    category_constraints = [c for c in query.constraints if c.field == "category"]
    in_category = [v for v in in_stock if all(check(v, c) == "pass" for c in category_constraints)]
    return in_category, {"in_stock": len(in_stock), "after_category": len(in_category)}


def find_candidates(query: Query, snapshot: Snapshot) -> Found:
    """Find every in-stock variant that passes every constraint.

    ``after_constraints`` counts these before any "not expensive" cutoff. An unknown_excluded
    gap is added per field for products that missed only because that one field was unknown.
    """
    in_category, funnel = funnel_head(query, snapshot)
    candidates: list[Variant] = []
    unknown_pids: dict[str, set[str]] = defaultdict(set)
    for v in in_category:
        misses = [
            (c, state) for c in constraints_for(query, v) if (state := check(v, c)) != "pass"
        ]
        if not misses:
            candidates.append(v)
        elif len(misses) == 1 and misses[0][1] == "unknown":
            unknown_pids[misses[0][0].field].add(v.pid)
    funnel["after_constraints"] = len(candidates)
    gaps = [
        Gap("unknown_excluded", {"field": name, "products": len(pids)})
        for name, pids in sorted(unknown_pids.items())
    ]
    return Found(candidates, funnel, gaps)

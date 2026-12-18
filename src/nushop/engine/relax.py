"""Near-miss alternatives, offered only when nothing matched.

Each Alternative loosens exactly one soft constraint (price bound, colour or occasion)
and passes everything else, stock included. Category, size, waist, inseam, exclusions
and stock are never loosened.
"""

from __future__ import annotations

from nushop.engine.filter import check, constraints_for
from nushop.engine.rank import group
from nushop.policy import HARDNESS, PRICE_RELAX_CEILING, RELAX_ORDER
from nushop.types import Alternative, Constraint, Gap, Query, Snapshot, Variant

MAX_ALTERNATIVES = 2
_EXCLUSION_OPS = ("not_in", "not_contains")
_MIN_OPS = ("gt", "ge")


def _relaxable(query: Query) -> list[Constraint]:
    """Return the constraints that may be loosened, in the order RELAX_ORDER walks them.

    On price, the upper bound comes before the lower bound.
    """
    soft = [
        c for c in query.constraints
        if HARDNESS.get(c.field) == "soft" and c.op not in _EXCLUSION_OPS and c.field in RELAX_ORDER
    ]
    return sorted(soft, key=lambda c: (RELAX_ORDER.index(c.field), c.op in _MIN_OPS))


def _cheapest(variants: list[Variant]) -> Variant:
    """Pick the lowest price, breaking ties by pid then sku so the choice is stable."""
    return min(variants, key=lambda v: (v.price, v.pid, v.sku))


def _pick(
    query: Query, snapshot: Snapshot, relaxed: Constraint, misses: list[Variant]
) -> Variant | None:
    """Choose the alternative for one relaxed constraint from variants that miss only it."""
    if relaxed.field == "price" and relaxed.op in _MIN_OPS:
        # Closest to the lower bound is the most expensive one below it.
        return min(misses, key=lambda v: (-v.price, v.pid, v.sku), default=None)
    if relaxed.field == "price":
        ceiling = PRICE_RELAX_CEILING * relaxed.values[0]
        near = [v for v in misses if v.price <= ceiling]
        return _cheapest(near) if near else None
    if relaxed.field == "color":
        # Size is already right: every other constraint passes on these variants. Within
        # that, a named near colour beats a product that also comes in the requested
        # colour (stock ignored), which beats any other colour.
        near_colors = {name for u in query.unhandled for name in u.near}
        carries = {v.pid for v in snapshot.rows if check(v, relaxed) == "pass"}
        for tier in (
            [v for v in misses if v.get("color").value in near_colors],
            [v for v in misses if v.pid in carries],
            misses,
        ):
            if tier:
                return _cheapest(tier)
        return None
    return _cheapest(misses) if misses else None


def find_alternatives(query: Query, snapshot: Snapshot) -> tuple[list[Alternative], list[Gap]]:
    """Return at most two alternatives, one per relaxable constraint, with any gaps.

    A "boundary" gap is added when a budget has no in-stock variant within the price
    ceiling, so the reply can say nothing is close.
    """
    alternatives: list[Alternative] = []
    gaps: list[Gap] = []
    in_stock = snapshot.in_stock()
    # Check each variant once. The constraint objects are shared, so identity finds the relaxed one.
    judged = [
        (v, [(c, check(v, c)) for c in constraints_for(query, v)]) for v in in_stock
    ]
    for relaxed in _relaxable(query):
        if len(alternatives) == MAX_ALTERNATIVES:
            break
        misses = [
            v for v, states in judged
            if all(state == ("fail" if c is relaxed else "pass") for c, state in states)
        ]
        chosen = _pick(query, snapshot, relaxed, misses)
        if chosen is not None:
            alternatives.append(Alternative(relaxed=relaxed, card=group([chosen])[0]))
        elif relaxed.field == "price" and relaxed.op not in _MIN_OPS:
            gaps.append(Gap("boundary", {"kind": "nothing_close", "budget": relaxed.values[0]}))
    return alternatives, gaps

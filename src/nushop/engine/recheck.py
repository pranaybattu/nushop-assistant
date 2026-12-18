"""Belt-and-braces re-check of everything the engine is about to return.

The filter and relax steps should never produce a bad row. This step checks them again
against the full Query anyway and drops anything that fails, so a bug upstream can cost
a result but never show a wrong one. The caller counts the drops; it should always be 0.
"""

from __future__ import annotations

from nushop.engine.filter import check, constraints_for
from nushop.engine.relax import is_relaxable, price_in_reach
from nushop.types import Alternative, Query, Variant


def recheck_offers(
    query: Query, variants: list[Variant], cutoff: int | None
) -> tuple[list[Variant], int]:
    """Keep the variants that are in stock, pass every constraint and sit within the cutoff.

    Returns the survivors in their original order and the number dropped.
    """
    kept = [
        v for v in variants
        if v.stock > 0
        and all(check(v, c) == "pass" for c in constraints_for(query, v))
        and (cutoff is None or v.price <= cutoff)
    ]
    return kept, len(variants) - len(kept)


def recheck_alternatives(
    query: Query, alternatives: list[Alternative]
) -> tuple[list[Alternative], int]:
    """Keep alternatives that pass the query minus the relaxed constraint and fail that one.

    The relaxed constraint must be one we are allowed to loosen, and a relaxed price must
    be within reach of the bound. Returns the survivors and the number dropped.
    """
    kept: list[Alternative] = []
    for alt in alternatives:
        ok = is_relaxable(alt.relaxed) and all(
            v.stock > 0
            and check(v, alt.relaxed) == "fail"
            and price_in_reach(alt.relaxed, v.price)
            and all(check(v, c) == "pass" for c in constraints_for(query, v) if c != alt.relaxed)
            for v in alt.card.variants
        )
        if ok:
            kept.append(alt)
    return kept, len(alternatives) - len(kept)

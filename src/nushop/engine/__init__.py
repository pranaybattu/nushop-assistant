"""The product-search engine: a Query and a Snapshot in, a Result out.

Order of work: honest n/a check, three-state filter, "not expensive" cutoff, ranking,
re-check, then (only if nothing is left) near-miss alternatives, re-checked too.
"""

from __future__ import annotations

from nushop.engine.filter import find_candidates, funnel_head, na_gaps
from nushop.engine.rank import apply_cutoff, group, order
from nushop.engine.recheck import recheck_alternatives, recheck_offers
from nushop.engine.relax import find_alternatives
from nushop.types import Query, Result, Snapshot

__all__ = ["run"]


def run(query: Query, snapshot: Snapshot) -> Result:
    """Find the offers for a product query, or the honest reason there are none.

    The funnel counts variants: ``in_stock``, ``after_category``, ``after_constraints``
    (before any "not expensive" cutoff) and ``recheck_drops``. When the query asks for
    "not expensive", ``price_rel_candidates`` is the number of candidates the median
    was taken over.
    """
    # Unknown requests cannot be relaxed into apparently valid offers.
    if any(item.reason == "no_filter" for item in query.unhandled):
        return Result(status="empty_na")
    gaps = na_gaps(query, snapshot)
    if gaps:
        _, funnel = funnel_head(query, snapshot)
        funnel |= {"after_constraints": 0, "recheck_drops": 0}
        if query.price_rel:
            funnel["price_rel_candidates"] = 0
        return Result(status="empty_na", gaps=gaps, funnel=funnel)

    found = find_candidates(query, snapshot)
    gaps = list(found.gaps)
    funnel = dict(found.funnel)
    if query.price_rel:
        funnel["price_rel_candidates"] = len(found.candidates)
    candidates, cutoff, cutoff_gaps = apply_cutoff(query, found.candidates)
    gaps += cutoff_gaps

    offers, drops = recheck_offers(query, order(query, candidates), cutoff)
    funnel["recheck_drops"] = drops
    if offers:
        cards = group(offers)
        return Result(status="results", cards=cards, gaps=gaps, cutoff=cutoff, funnel=funnel)

    alternatives, relax_gaps = find_alternatives(query, snapshot)
    alternatives, alt_drops = recheck_alternatives(query, alternatives)
    funnel["recheck_drops"] += alt_drops
    return Result(
        status="empty_relaxed" if alternatives else "empty",
        alternatives=alternatives, gaps=gaps + relax_gaps, cutoff=cutoff, funnel=funnel,
    )

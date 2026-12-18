"""The "not expensive" cutoff, ordering, and grouping of variants into product cards.

Everything here only chooses and orders variants that already passed the filter. No
price is ever computed: the cutoff is one of the record prices.
"""

from __future__ import annotations

from nushop.policy import MEDIAN_MIN_CANDIDATES, NOT_FLASHY
from nushop.types import Card, Gap, Query, Variant

MAX_VARIANTS_PER_CARD = 3


def apply_cutoff(
    query: Query, candidates: list[Variant]
) -> tuple[list[Variant], int | None, list[Gap]]:
    """Apply the "not expensive" cutoff, if the query asks for one.

    The cutoff is the lower median: the ceil(n/2)-th smallest price, so it is always a
    real record price. With too few candidates the cutoff is skipped and a gap says so;
    with none at all there is nothing to be relative to, so no gap is added.
    """
    if query.price_rel != "not_expensive":
        return candidates, None, []
    n = len(candidates)
    if n < MEDIAN_MIN_CANDIDATES:
        return candidates, None, [Gap("median_skipped", {"n": n})] if n else []
    cutoff = sorted(v.price for v in candidates)[(n + 1) // 2 - 1]
    return [v for v in candidates if v.price <= cutoff], cutoff, []


def _ranks_last(query: Query, variant: Variant) -> bool:
    """True when "not flashy" pushes this variant to the bottom (e.g. an embroidered kurta)."""
    if "not_flashy" not in query.style:
        return False
    rule = NOT_FLASHY.get(variant.category)
    if rule is None or rule.rank_last is None:
        return False
    value = variant.get(rule.rank_last.field)
    return value.state == "known" and value.value in rule.rank_last.values


def order(query: Query, variants: list[Variant]) -> list[Variant]:
    """Sort by the explicit sort, else price ascending, then pid, then sku.

    Variants that "not flashy" ranks last go after everything else, in the same order.
    """
    sign = -1 if query.sort == "price_desc" else 1
    return sorted(variants, key=lambda v: (_ranks_last(query, v), sign * v.price, v.pid, v.sku))


def group(variants: list[Variant]) -> list[Card]:
    """Group ordered variants into one card per product, in order of each product's best variant.

    A card holds up to three variants and counts the rest in ``more``. It does not cut
    the number of cards: max_results is applied when rendering.
    """
    by_product: dict[str, list[Variant]] = {}
    for v in variants:
        by_product.setdefault(v.pid, []).append(v)
    cards: list[Card] = []
    for pid, items in by_product.items():
        first = items[0]
        cards.append(Card(
            pid=pid, title=first.title, brand=first.brand, bare=first.bare,
            variants=items[:MAX_VARIANTS_PER_CARD],
            more=max(len(items) - MAX_VARIANTS_PER_CARD, 0),
        ))
    return cards

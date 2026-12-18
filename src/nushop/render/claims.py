"""Claims: the facts a reply is allowed to print, each with a pointer to its source.

The renderer builds a Claim for every number or quoted text it prints, and the
guard refuses any number that has no Claim behind it. Refs look like
"P-04129/NE-SH-NAV-L-731.price" for a record field and
"HC-014#returning-for-a-refund" for a help section.
"""

from __future__ import annotations

from collections.abc import Iterable

from nushop.types import Claim, Constraint, HelpUnit, Variant


def variant_ref(variant: Variant, field: str) -> str:
    """Return the ref for one field of one variant, keyed by pid and sku."""
    return f"{variant.pid}/{variant.sku}.{field}"


def variant_claims(variant: Variant) -> list[Claim]:
    """Claims for the price, stock and (only when it may be shown) MRP of a variant."""
    claims = [
        Claim("price", variant.price, variant_ref(variant, "price")),
        Claim("stock", variant.stock, variant_ref(variant, "stock")),
    ]
    if variant.mrp_display and variant.mrp is not None:
        claims.append(Claim("mrp", variant.mrp, variant_ref(variant, "mrp")))
    return claims


def count_claim(n: int, ref: str) -> Claim:
    """A count we print, such as \"11 kurtas\" or \"+2 more\". The ref names what was counted."""
    return Claim("count", n, ref)


def cutoff_claim(cutoff: int, variants: Iterable[Variant]) -> Claim:
    """The \"not expensive\" price line. It is a record price, so point at rows that hold it."""
    refs = [variant_ref(v, "price") for v in variants if v.price == cutoff]
    return Claim("cutoff", cutoff, ",".join(refs[:3]) or "result.cutoff")


def constraint_claim(constraint: Constraint, value: int) -> Claim:
    """A number the shopper gave us that we repeat back, as a chip or in a label.

    Prices are budgets; waist, inseam and other counts are plain meta values.
    """
    kind = "budget" if constraint.field == "price" else "meta"
    return Claim(kind, value, f"query.{constraint.field}:{constraint.span}")


def help_claims(unit: HelpUnit, support: str | None) -> list[Claim]:
    """Claims for a help answer: the quoted text, then the citation fields.

    Quotes and citation fields are strings; the guard treats any digits inside them
    as covered, because they are copied from the source file.
    """
    claims = [Claim("quote", unit.body, unit.unit_id)]
    if support:
        claims.append(Claim("quote", support, unit.unit_id))
    for name, value in (
        ("title", unit.title),
        ("section", unit.section_title),
        ("url", unit.url),
        ("article_id", unit.article_id),
        ("version", f"v{unit.version}"),
        ("last_updated", unit.last_updated),
    ):
        if value:
            claims.append(Claim("meta", value, f"{unit.unit_id}.{name}"))
    return claims

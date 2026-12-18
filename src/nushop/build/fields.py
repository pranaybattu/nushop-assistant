"""The Field registry: which fields exist and which categories they apply to.

Applicability is read off the structured catalog rows rather than written by hand,
so the registry cannot drift from the data. A field applies to a category when at
least one structured product in that category carries it.
"""

from __future__ import annotations

from typing import Any

SIZES = ("XS", "S", "M", "L", "XL", "XXL")

OPTION_FIELDS = ("color", "size", "waist", "inseam")
ATTRIBUTE_FIELDS = (
    "material", "occasion", "sleeve", "fit", "length", "pattern", "embellishment",
    "work", "cut", "rise", "lining", "pockets", "care",
)
ALL_FIELDS = OPTION_FIELDS + ATTRIBUTE_FIELDS


def build_applicable(products: list[dict[str, Any]]) -> dict[str, dict[str, str | None]]:
    """Map category -> field -> None (applies) or the reason it does not apply.

    Only structured products with a leaf category count. Bare products have no
    option_types or attributes to learn from.
    """
    present: dict[str, set[str]] = {}
    waists: set[int] = set()
    for p in products:
        leaf = p["category_path"][2]
        if leaf is None or not (p["option_types"] or p["attributes"]):
            continue
        names = present.setdefault(leaf, set())
        names.update(o["name"] for o in p["option_types"])
        names.update(p["attributes"])
        for o in p["option_types"]:
            if o["name"] == "waist":
                waists.update(o["values"])

    applicable: dict[str, dict[str, str | None]] = {}
    for category, names in present.items():
        applicable[category] = {}
        for name in ALL_FIELDS:
            if name in names:
                applicable[category][name] = None
            elif name == "size" and category == "Trousers":
                # The shopper most likely means a waist, so the reason says so.
                applicable[category][name] = (
                    f"trousers come in waist sizes ({min(waists)}–{max(waists)}), not S–XXL"
                )
            else:
                applicable[category][name] = f"{category.lower()} don't have a {name} field"
    return applicable


def normalise_attribute(value: Any) -> Any:
    """Lowercase string attribute values; leave ints and bools exactly as given."""
    return value.lower() if isinstance(value, str) else value

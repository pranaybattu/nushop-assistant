"""Read the facts out of a bare product's title.

53 listings have no attributes or options, only a title such as
"Chanderi Kurta - Off White - XXL". For those rows the title is the only source of
truth, so this parser is deliberately strict: a title that does not fit the pattern
raises instead of guessing.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from nushop.build.fields import SIZES
from nushop.types import Category

# The garment word is always last in the leading phrase.
GARMENT_CATEGORY: dict[str, Category] = {
    "shirt": "Shirts",
    "trousers": "Trousers",
    "kurta": "Kurtas",
    "dress": "Dresses",
}

# Titles use " - " in the data; the en dash is accepted in case a feed is typeset.
_SEPARATOR = re.compile(r"\s[-–]\s")
_WAIST = re.compile(r"W(\d{2})")


@dataclass(frozen=True)
class ParsedTitle:
    """What a bare title says. Exactly one of ``size`` and ``waist`` is set."""

    category: Category
    color: str
    size: str | None
    waist: int | None
    material: str
    cut: str | None


def parse_title(title: str, colors: Collection[str], materials: Collection[str]) -> ParsedTitle:
    """Split a bare title into category, colour, size or waist, material and cut.

    ``colors`` and ``materials`` are the vocabularies taken from the structured
    rows. The colour must equal a vocabulary entry (the dashes already delimit it,
    so "Off White" can never be read as "White"). Raises ValueError when the title
    does not fit.
    """
    parts = _SEPARATOR.split(title)
    if len(parts) != 3:
        raise ValueError(f"expected '<leading phrase> - <colour> - <size>', got {title!r}")
    lead, color_text, size_text = (p.strip() for p in parts)

    colors_by_lower = {c.lower(): c for c in colors}
    color = colors_by_lower.get(color_text.lower())
    if color is None:
        raise ValueError(f"colour {color_text!r} is not in the colour vocabulary: {title!r}")

    size: str | None = None
    waist: int | None = None
    waist_match = _WAIST.fullmatch(size_text)
    if size_text in SIZES:
        size = size_text
    elif waist_match:
        waist = int(waist_match.group(1))
    else:
        raise ValueError(f"size {size_text!r} is neither XS..XXL nor W##: {title!r}")

    words = lead.split()
    category = GARMENT_CATEGORY.get(words[-1].lower()) if words else None
    if category is None:
        raise ValueError(f"no garment word at the end of {lead!r}: {title!r}")
    phrase = words[:-1]

    known = {m.lower() for m in materials}
    for n in range(len(phrase), 0, -1):
        material = " ".join(phrase[:n]).lower()
        if material in known:
            cut = " ".join(phrase[n:]).lower() or None
            return ParsedTitle(category, color, size, waist, material, cut)
    raise ValueError(f"no known material at the start of {lead!r}: {title!r}")

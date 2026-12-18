"""Every rule that decides which variants match, in one hashed file.

Cue words, colour and category synonyms, what may be relaxed, the "not flashy"
rule and the order-tracking lexicon all live here as plain tables. They change
*which* variants a message matches, so `policy_hash()` goes into every trace;
prose tweaks belong in the config file instead. The language model never
chooses a value from these tables: it gives raw words and code looks them up.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Literal, NamedTuple

from nushop.numerals import find_amounts, is_count_or_ordinal

Bound = Literal["max", "min"]

# ---------------------------------------------------------------------------
# Price cues (DESIGN v3 section 4.1)
# ---------------------------------------------------------------------------

# cue -> (slot the cue implies, op). The slot decides direction; the op only tells us
# whether the edge itself is included. "not over" is "le", never "gt": that inversion
# was the bug the slot-owns-direction rule exists to prevent.
PRICE_CUES: dict[str, tuple[Bound, str]] = {
    "under": ("max", "lt"),
    "below": ("max", "lt"),
    "less than": ("max", "lt"),
    "cheaper than": ("max", "lt"),
    "up to": ("max", "le"),
    "upto": ("max", "le"),
    "within": ("max", "le"),
    "max": ("max", "le"),
    "at most": ("max", "le"),
    "budget": ("max", "le"),
    "not over": ("max", "le"),
    "not above": ("max", "le"),
    "not exceeding": ("max", "le"),
    "no more than": ("max", "le"),
    "not more than": ("max", "le"),
    "no greater than": ("max", "le"),
    "less than or equal to": ("max", "le"),
    "equal to or less than": ("max", "le"),
    "over": ("min", "gt"),
    "above": ("min", "gt"),
    "more than": ("min", "gt"),
    "greater than": ("min", "gt"),
    "from": ("min", "ge"),
    "at least": ("min", "ge"),
    "min": ("min", "ge"),
    "minimum": ("min", "ge"),
    "not under": ("min", "ge"),
    "not below": ("min", "ge"),
    "not less than": ("min", "ge"),
    "no less than": ("min", "ge"),
    "not lower than": ("min", "ge"),
    "greater than or equal to": ("min", "ge"),
}

# Cues that sit right after the number ("1500 or less"). Only read when no cue comes first.
AFTER_CUES: dict[str, tuple[Bound, str]] = {
    "or less": ("max", "le"),
    "or below": ("max", "le"),
    "or under": ("max", "le"),
    "or more": ("min", "ge"),
    "or above": ("min", "ge"),
    "and above": ("min", "ge"),
    "and up": ("min", "ge"),
}

# Longest cue first so "not over" is never read as "over"; the lookarounds make
# "maxi" miss "max" and let "trousers" keep its "rs" to itself.
PRICE_CUE_RE = re.compile(
    r"(?<![\w])(?:"
    + "|".join(
        r"\s+".join(map(re.escape, cue.split()))
        for cue in sorted(PRICE_CUES, key=len, reverse=True)
    )
    + r")(?![\w])",
    re.IGNORECASE,
)

AFTER_CUE_RE = re.compile(
    r"\s*(?:"
    + "|".join(r"\s+".join(cue.split()) for cue in AFTER_CUES)
    + r")(?![\w])",
    re.IGNORECASE,
)
# "not" or "no" or "n't" sitting right before a cue. If the joined phrase is not in
# PRICE_CUES, we cannot tell which way it points.
_NEGATOR_BEFORE = re.compile(r"(?:\b(?:not|no|never)|n't)\s*$", re.IGNORECASE)

# "1500+" means "more than 1500" in the table; it is the one cue that follows its number.
_PLUS_AFTER = re.compile(r"\s*\+")
# What may sit between the two numbers of a range. "and" is only trusted after "between".
_RANGE_SEPARATOR = re.compile(r"\s*(?:-|–|—|to)\s*", re.IGNORECASE)
_BETWEEN_SEPARATOR = re.compile(r"\s*(?:and|-|–|—|to)\s*", re.IGNORECASE)


def _cue_for(before: str, after: str) -> tuple[Bound, str] | None | Literal["conflict"]:
    """Pick the cue nearest the number: last one before it, else one right after it.

    Returns "conflict" when a negator sits in front of a cue that is not a known
    phrase ("never under"), because flipping it ourselves is how directions get inverted.
    """
    matches = list(PRICE_CUE_RE.finditer(before))
    if matches:
        last = matches[-1]
        if _NEGATOR_BEFORE.search(before[: last.start()]):
            return "conflict"
        return PRICE_CUES[re.sub(r"\s+", " ", last.group(0).lower())]
    if _PLUS_AFTER.match(after):
        return ("min", "gt")
    match = AFTER_CUE_RE.match(after)
    if match:
        return AFTER_CUES[re.sub(r"\s+", " ", match.group(0).strip().lower())]
    match = PRICE_CUE_RE.search(after)
    if match:
        return PRICE_CUES[re.sub(r"\s+", " ", match.group(0).lower())]
    return None


def price_constraints(span: str, bound: Bound | None) -> list[tuple[str, int]] | str:
    """Turn a price phrase and the slot it came from into (op, value) pairs.

    The slot (`bound`) gives direction and the cue word gives only strictness.
    A range ("between A and B", "A-B", "A to B") gives ge A and le B whatever the
    slot says. Returns "clarify:<reason>" when the budget cannot be read safely.
    With `bound` None the cue alone sets the direction.
    """
    # "2 shirts under 1500" and "waist 32 under 1500" carry one budget, not three numbers.
    amounts = [a for a in find_amounts(span) if not is_count_or_ordinal(a.span, span, a.start)]
    if not amounts:
        return "clarify:budget_unreadable"
    if len(amounts) == 2:
        first, second = amounts
        lead = span[: first.start]
        between = re.search(r"\bbetween\b", lead, re.IGNORECASE) is not None
        separator = (_BETWEEN_SEPARATOR if between else _RANGE_SEPARATOR).fullmatch(
            span[first.end : second.start]
        )
        other_cues = [c for c in PRICE_CUE_RE.findall(lead) if c.lower() != "from"]
        if separator and not other_cues:
            low, high = sorted((first.value, second.value))
            return [("ge", low), ("le", high)]
        return "clarify:budget_unreadable"
    if len(amounts) > 2:
        return "clarify:budget_unreadable"
    amount = amounts[0]
    cue = _cue_for(span[: amount.start], span[amount.end :])
    if cue is None:
        if bound == "max":
            return [("lt", amount.value)]  # safest reading: nothing above the budget slips in
        return "clarify:budget_unreadable"
    if cue == "conflict":
        return "clarify:direction_conflict"
    cue_bound, op = cue
    if bound is not None and bound != cue_bound:
        return "clarify:direction_conflict"
    return [(op, amount.value)]


# ---------------------------------------------------------------------------
# Synonym tables (DESIGN v3 section 4.3)
# ---------------------------------------------------------------------------

# The 16 colours the catalog sells. Each maps to itself so lookups are case-insensitive.
_VOCAB_COLORS = (
    "Black", "Navy", "Beige", "Maroon", "Olive", "Charcoal", "Blush", "White",
    "Mustard", "Off White", "Sky Blue", "Teal", "Emerald", "Ivory", "Rust", "Indigo",
)

# Keys are lowercase with hyphens and underscores already turned into spaces (see _key).
# Accepted as a real match and shown to the shopper as a chip. Teal is its own colour
# and is deliberately not under "blue".
COLOR_ALIASES: dict[str, frozenset[str]] = {
    **{name.lower(): frozenset({name}) for name in _VOCAB_COLORS},
    "blue": frozenset({"Navy", "Sky Blue", "Indigo"}),
    "light blue": frozenset({"Sky Blue"}),
    "dark blue": frozenset({"Navy", "Indigo"}),
    "grey": frozenset({"Charcoal"}),
    "gray": frozenset({"Charcoal"}),
    "offwhite": frozenset({"Off White"}),
    "green": frozenset({"Emerald", "Olive"}),
    "cream": frozenset({"Ivory"}),
}

# Close but not the same colour: only ever offered as a named alternative, never as a match.
COLOR_NEAR: dict[str, frozenset[str]] = {
    "red": frozenset({"Maroon", "Rust"}),
    "pink": frozenset({"Blush"}),
    "yellow": frozenset({"Mustard"}),
    "brown": frozenset({"Rust", "Beige"}),
    "orange": frozenset({"Rust", "Mustard"}),
    "purple": frozenset({"Maroon"}),
}

CATEGORY_ALIASES: dict[str, str] = {
    "shirt": "Shirts",
    "shirts": "Shirts",
    "trouser": "Trousers",
    "trousers": "Trousers",
    "pant": "Trousers",
    "pants": "Trousers",
    "chinos": "Trousers",
    "kurta": "Kurtas",
    "kurtas": "Kurtas",
    "kurti": "Kurtas",
    "kurtis": "Kurtas",
    "dress": "Dresses",
    "dresses": "Dresses",
    "gown": "Dresses",
    "gowns": "Dresses",
}

# Things shoppers ask for that the store does not sell. "t shirt" is here, not under
# Shirts, so a t-shirt is never quietly answered with formal shirts.
NOT_STOCKED: tuple[str, ...] = (
    "jeans", "t shirt", "tshirt", "saree", "jacket", "shoes", "lehenga",
)

SIZE_ALIASES: dict[str, str] = {
    "xs": "XS", "s": "S", "m": "M", "l": "L", "xl": "XL", "xxl": "XXL",
    "small": "S",
    "medium": "M",
    "large": "L",
    "extra small": "XS",
    "extra large": "XL",
    "2xl": "XXL",
    "extra extra large": "XXL",
    "double xl": "XXL",
}


def _key(raw: str) -> str:
    """Lowercase and tidy a raw word so "Off-White " and "off white" are the same key."""
    return re.sub(r"[\s_-]+", " ", raw.strip().lower())


def map_color(raw: str) -> tuple[Literal["match", "near", "unknown"], frozenset[str] | None]:
    """Look up a colour word: an accepted match, a near set to offer, or unknown."""
    key = _key(raw)
    if key in COLOR_ALIASES:
        return ("match", COLOR_ALIASES[key])
    if key in COLOR_NEAR:
        return ("near", COLOR_NEAR[key])
    return ("unknown", None)


def map_category(raw: str) -> tuple[Literal["match", "not_stocked", "unknown"], str | None]:
    """Look up a category word: a catalog category, something we don't stock, or unknown.

    The not-stocked list also catches simple plurals ("t-shirts", "sarees").
    """
    key = _key(raw)
    if key in NOT_STOCKED or (key.endswith("s") and key[:-1] in NOT_STOCKED):
        return ("not_stocked", None)
    if key in CATEGORY_ALIASES:
        return ("match", CATEGORY_ALIASES[key])
    return ("unknown", None)


def map_size(raw: str) -> str | None:
    """Look up a size word ("large", "2XL", "xl") and return the catalog size, or None."""
    return SIZE_ALIASES.get(_key(raw))


# ---------------------------------------------------------------------------
# What may be relaxed when nothing matches (DESIGN v3 section 4.3)
# ---------------------------------------------------------------------------

# Keys are Constraint.field names. Any field not listed, and any constraint whose op is
# not_in or not_contains (colour exclusions, negations), is "hard": never relaxed.
# Stock is always hard too; it is not a Constraint, it is checked on every variant.
HARDNESS: dict[str, Literal["soft", "hard"]] = {
    "price": "soft",
    "color": "soft",  # includes only; exclusions are hard by op
    "occasion": "soft",
    "category": "hard",
    "size": "hard",
    "waist": "hard",
    "inseam": "hard",
}

# Price goes first because a near budget is the least surprising give; occasion last
# because it is the most subjective.
RELAX_ORDER: tuple[str, ...] = ("price", "color", "occasion")

# A price alternative is only offered up to this multiple of the budget.
PRICE_RELAX_CEILING = 1.25

# "Not the expensive ones" needs at least this many candidates to mean anything.
MEDIAN_MIN_CANDIDATES = 4

# ---------------------------------------------------------------------------
# "Not flashy" (DESIGN v3 section 4.3)
# ---------------------------------------------------------------------------

class FlashyValues(NamedTuple):
    """A catalog attribute and the values of it that count as flashy."""

    field: str
    values: tuple[str, ...]


class FlashyRule(NamedTuple):
    """What "not flashy" does for one category: rows to hide and rows to push last."""

    exclude: FlashyValues | None
    rank_last: FlashyValues | None


# "exclude" hides rows whose attribute is in the listed values; "rank_last" only pushes
# them to the bottom. Shirts and Trousers have no flashy attribute in the catalog, so
# there is nothing to hide or reorder for them.
NOT_FLASHY: dict[str, FlashyRule] = {
    "Dresses": FlashyRule(
        exclude=FlashyValues("embellishment", ("sequin", "beaded")),
        rank_last=FlashyValues("embellishment", ("embroidered",)),
    ),
    "Kurtas": FlashyRule(exclude=None, rank_last=FlashyValues("work", ("embroidered",))),
    "Shirts": FlashyRule(exclude=None, rank_last=None),
    "Trousers": FlashyRule(exclude=None, rank_last=None),
}

# ---------------------------------------------------------------------------
# Follow-ups and order tracking (DESIGN v3 sections 5 and 6)
# ---------------------------------------------------------------------------

# Single-turn Core cannot use earlier messages, so these only trigger the "no_context" notice.
FOLLOW_UP_CUES: tuple[str, ...] = (
    "then", "actually", "any in", "what about", "instead", "also show",
)
FOLLOW_UP_RE = re.compile(
    r"(?<![\w])(?:" + "|".join(r"\s+".join(c.split()) for c in FOLLOW_UP_CUES) + r")(?![\w])",
    re.IGNORECASE,
)

_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "`": "'", "´": "'", "′": "'"})


def normalise_apostrophes(text: str) -> str:
    """Turn curly and look-alike apostrophes into a plain one so "where’s" matches "where's"."""
    return text.translate(_APOSTROPHES)


_THING = r"(?:order|parcel|package)s?"
_OWN = r"(?:my|our)\s+(?:\w+\s+)?"
# After "where's / where is" the shopper may say "the parcel" or just "parcel".
_OWN_OR_THE = r"(?:(?:my|our|the)\s+(?:\w+\s+)?)?"
_ARRIVAL = r"(?:ship(?:ped)?|arrived?|reached|dispatch(?:ed)?|delivered)"
# A refund or payment that has not arrived is a policy question (HC-003), not a lost parcel.
# The lookahead is anchored to the start, so these patterns skip the whole message.
_NOT_MONEY = r"^(?!.*\b(?:refunds?|money|payments?)\b).*?"

# We have no order data, so these questions get an honest "contact us", not an answer.
# Run on apostrophe-normalised text. Refund timing is deliberately absent: it has a policy answer.
TRACKING_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE | re.DOTALL)
    for p in (
        # where's / where is / wheres my order|parcel|package, or my delivery
        rf"\bwhere(?:'s|s|\s+is|\s+are)\s+(?:{_OWN_OR_THE}{_THING}|{_OWN}delivery)\b",
        # order status; status of my order
        r"\border\s+status\b",
        rf"\bstatus\s+of\s+(?:{_OWN}(?:{_THING}|delivery)|order)\b",
        # track my order; tracking status. Bare "tracking" is a general question, not an abstain.
        r"\btrack\s+(?:my|the|this|order|package|parcel|it)\b",
        r"\btracking\s+(?:status|id|link|details|of|for)\b",
        r"\bawb\b",
        # has / did / is my order shipped, arrived, reached, dispatched
        rf"\b(?:has|have|did|is|was)\s+{_OWN}{_THING}\s+(?:been\s+)?{_ARRIVAL}\b",
        # not (yet) arrived / received / delivered; never received
        _NOT_MONEY + r"\bnot\s+(?:yet\s+)?(?:arrived|received?|delivered)\b",
        _NOT_MONEY
        + r"\b(?:hasn't|hasnt|haven't|havent|didn't|didnt|never)\s+(?:yet\s+)?"
        + r"(?:arrived|received?|got|been\s+delivered)\b",
        # delivered yet
        r"\b(?:delivered|arrived|shipped|dispatched)\s+yet\b",
    )
)


def policy_hash() -> str:
    """Return a 12-character hash of this file's source, for the trace."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]

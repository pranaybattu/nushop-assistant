"""The no-AI parser: word lists and patterns in, Mentions out.

It is the degraded mode when the language model is unavailable, and it also
gives the ledger the helpers it needs to look at the message itself (negation,
word matching, which field an attribute word belongs to). It only reads words
and records where they were; what they mean is decided later by code in
`ledger.py` and `policy.py`.
"""

from __future__ import annotations

import re

from nushop.numerals import Amount, find_amounts, is_count_or_ordinal
from nushop.policy import (
    AFTER_CUE_RE,
    CATEGORY_ALIASES,
    COLOR_ALIASES,
    COLOR_NEAR,
    NOT_STOCKED,
    PRICE_CUE_RE,
    SIZE_ALIASES,
    TRACKING_PATTERNS,
    map_category,
    normalise_apostrophes,
)
from nushop.types import Mention, MentionKind, Parse, Snapshot

# Attribute fields a shopper can filter on by name. Occasion has its own mention kind.
FILTER_FIELDS = (
    "material", "sleeve", "fit", "length", "pattern", "work", "embellishment", "cut", "rise",
)

# ---------------------------------------------------------------------------
# Negation
# ---------------------------------------------------------------------------

_NEGATORS = (
    r"(?:(?<![\w'])(?:not|no|non|never|except|excluding|without|avoid|other\s+than"
    r"|apart\s+from|anything\s+but|nahi)"
    r"|(?:\b\w+n't|\bdont|\bdo\s+not|\bdoes\s+not)"
    r"(?:\s+(?:want|like|need|show|give|include))?)"
)
_FILLERS = r"(?:too|very|so|really|a|an|the|any|in|of|with|for)"
# A negator, then only small filler words, then optionally "x or" / "x nor" so that
# "not navy or maroon" covers maroon too. Anything else in between ends the negation.
_NEGATION_BEFORE = re.compile(
    rf"{_NEGATORS}[\s-]+(?:{_FILLERS}\s+)*(?:[\w-]+\s+(?:or|nor)\s+)*$", re.IGNORECASE
)
_NEGATION_AFTER = re.compile(
    r"\W{0,2}\s*(?:nope|no|nahi|not\s+(?:needed|wanted|required))\b", re.IGNORECASE
)


def negation_start(text: str, pos: int) -> int | None:
    """Return where the negation phrase in front of ``text[pos:]`` begins, or None.

    "kurta but not maroon" with ``pos`` at "maroon" gives the index of "not".
    """
    found = _NEGATION_BEFORE.search(text[:pos])
    return found.start() if found else None


def negation_span(text: str, start: int, end: int) -> tuple[int, int] | None:
    """Return a word's span enlarged to include its leading or trailing negation."""
    before = negation_start(text, start)
    after = _NEGATION_AFTER.match(text, end)
    if before is not None or after:
        return (before if before is not None else start, after.end() if after else end)
    return None


def word_matches(text: str, raw: str) -> list[re.Match[str]]:
    """Find every whole-word occurrence of ``raw`` in ``text``, ignoring case.

    Spaces, hyphens and underscores in ``raw`` match each other, and a plural "s" is allowed,
    so "off white" finds "Off-White" and "sequin" finds "sequins".
    """
    words = [re.escape(w) for w in re.split(r"[\s_-]+", raw.strip()) if w]
    if not words:
        return []
    pattern = r"(?<![\w'])" + r"[\s-]+".join(words) + r"s?(?![\w'])"
    return list(re.finditer(pattern, text, re.IGNORECASE))


# ---------------------------------------------------------------------------
# Vocabulary helpers
# ---------------------------------------------------------------------------


def vocab_terms(snapshot: Snapshot, field: str) -> set[str]:
    """Words a shopper may use for one attribute field, taken from the snapshot vocab.

    Material also accepts the single words inside multi-word values ("polyester" for
    "polyester blend"), because the constraint is a substring test.
    """
    terms = {v for v in snapshot.vocab.get(field, []) if isinstance(v, str)}
    if field == "material":
        terms |= {w for v in terms for w in v.split() if w != "blend"}
    return terms


def resolve_field(raw: str, category: str | None, snapshot: Snapshot) -> str | None:
    """Pick the attribute field a word belongs to, using the category to break ties.

    "printed" is a kurta's work but a shirt's pattern. With a category, a field that applies
    to it wins; if none does, the first candidate is returned so the engine can say the
    field is n/a. Without a category, only an unambiguous word resolves.
    """
    word = raw.strip().lower()
    fields = [f for f in FILTER_FIELDS if word in vocab_terms(snapshot, f)]
    if category in snapshot.applicable:
        applies = [f for f in fields if snapshot.applicable[category].get(f) is None]
        fields = applies or fields
        return fields[0] if fields else None
    return fields[0] if len(fields) == 1 else None


# ---------------------------------------------------------------------------
# What the scanner looks for
# ---------------------------------------------------------------------------

_NOT_STOCKED_PARTS = [re.escape(w).replace(r"\ ", r"[\s-]*") for w in NOT_STOCKED]
_CATEGORY_RE = re.compile(
    r"(?<![\w])(?:dress\s+shirts?"  # a dress shirt is a shirt, not a dress
    + "".join(f"|{p}s?" for p in _NOT_STOCKED_PARTS)
    + "|"
    + "|".join(sorted(map(re.escape, CATEGORY_ALIASES), key=len, reverse=True))
    + r")(?![\w])",
    re.IGNORECASE,
)

_COLOR_WORDS = sorted({*COLOR_ALIASES, *COLOR_NEAR}, key=len, reverse=True)
_COLOR_RE = re.compile(
    r"(?<![\w])(?:navy[\s-]+blue|"
    + "|".join(r"[\s-]+".join(map(re.escape, w.split())) for w in _COLOR_WORDS)
    + r")(?![\w])",
    re.IGNORECASE,
)

_SIZE_WORDS = sorted((k for k in SIZE_ALIASES if len(k) > 1), key=len, reverse=True)
SIZE_CONTEXT_RE = re.compile(r"[\s-]+(?:budget|price|range|length|pockets?)\b", re.I)
_SIZE_WORD_RE = re.compile(
    r"(?<![\w'])(?:" + "|".join(r"\s+".join(map(re.escape, k.split())) for k in _SIZE_WORDS)
    + rf")(?![\w'])(?!{SIZE_CONTEXT_RE.pattern})",
    re.IGNORECASE,
)
_SIZE_LETTER_RE = re.compile(r"(?<![\w'])[sml](?![\w'])", re.IGNORECASE)
# A lone lowercase "l" is only a size when the words around it say so ("in l", "size m").
_SIZE_LETTER_CONTEXT = re.compile(r"(?:\bsizes?\s*[:=-]?\s*|\b(?:in|or|and)\s+|[/,]\s*)$",
                                  re.IGNORECASE)
_SIZE_AFTER = re.compile(r"\s+size\b", re.IGNORECASE)

_WAIST_PATTERNS = (
    re.compile(r"\bwaist(?:\s*size)?(?:\s+(?:of|is|around))?[\s:=-]*(\d{2})(?!\d)", re.I),
    re.compile(r"(?<![\w])w-?(\d{2})(?![\w])", re.I),
    re.compile(r"(?<![\w.,])(\d{2})\s*(?:inch(?:es)?\s+)?waist\b", re.I),
)
_INSEAM_PATTERNS = (
    re.compile(r"\binseam(?:\s+(?:of|is|length))?[\s:=-]*(\d{2})(?!\d)", re.I),
    re.compile(r"(?<![\w.,])(\d{2})\s*(?:inch(?:es)?\s+)?inseam\b", re.I),
)
_LONE_NUMBER = re.compile(r"(?<![\w.,₹])(\d{2})(?![\w.,%])")
_LONE_WAIST_RANGE = range(26, 45)

NOT_EXPENSIVE_RE = re.compile(
    r"(?<![\w])(?:not\s+(?:(?:too|very|so|that|the)\s+)*(?:most\s+)?(?:expensive|pricey)"
    r"(?:\s+ones?)?|inexpensive|cheap|affordable|budget[\s-]friendly"
    r"|(?:small|low|tight|limited|modest)[\s-]+budget)(?![\w])",
    re.IGNORECASE,
)
SORT_ASC_RE = re.compile(
    r"(?<![\w])(?:cheapest|lowest[\s-]+price[d]?|least\s+expensive|lowest\s+cost)(?![\w])",
    re.IGNORECASE,
)
SORT_DESC_RE = re.compile(
    r"(?<![\w])(?:most\s+expensive|priciest|costliest|highest[\s-]+price[d]?|premium)(?![\w])",
    re.IGNORECASE,
)
NOT_FLASHY_RE = re.compile(
    r"(?<![\w])(?:not\s+(?:(?:too|so|very)\s+)?flashy|simple|subtle|understated)(?![\w])",
    re.IGNORECASE,
)

# Attribute words that only mean something next to a noun: "half sleeve", "high rise".
_NEEDS_NOUN = {
    "full": r"[\s-]*sleeves?", "half": r"[\s-]*sleeves?",
    "high": r"[\s-]*rise", "mid": r"[\s-]*rise", "low": r"[\s-]*rise",
}
# "short sleeve" is not the "short" cut. "none" is noise as a shopper word.
_NOT_FOLLOWED_BY = {"short": r"(?![\s-]*sleeve)"}
_NEVER_SCANNED = {"none"}
UNSUPPORTED_FEATURE_RE = re.compile(
    r"\b(?:embroider\w*|pocket\w*|linings?|collar\w*|(?:short|long)[\s-]+sleeves?"
    r"|sleeve[\s-]+length|long)\b", re.IGNORECASE
)

# Route words (DESIGN v3 section 5, plus the two rows the brief lists without a word).
_HELP_RE = re.compile(
    r"\b(?:return\w*|refund\w*|exchange\w*|deliver\w*|shipping|ship\s+to|cod|cash\s+on\s+delivery"
    r"|coupon\w*|offer\s+codes?|cancel\w*|payment\w*|pay|contact|size\s+guide|damaged|track\w*"
    r"|order\s+status|arrive\w*|my\s+(?:orders?|parcels?|packages?))\b",
    re.IGNORECASE,
)
_GREETING_RE = re.compile(
    r"^\W*(?:hi+|hello+|hey+|hiya|hola|howdy|namaste|namaskar|good\s+(?:morning|afternoon"
    r"|evening|night))(?![\w'])|(?<![\w])(?:thanks?|thank\s+you|thx|tysm|cheers|bye|goodbye)"
    r"(?![\w])",
    re.IGNORECASE,
)
_PRONOUN_RE = re.compile(r"\b(?:this|that|it|these|those|the\s+same)\b", re.IGNORECASE)
_AVAILABILITY_RE = re.compile(r"\b(?:available|in\s+stock|have|got|come|comes)\b", re.IGNORECASE)

# Price phrases. The cue sits right before the amount, with a little filler allowed.
_CUE_BEFORE = re.compile(
    PRICE_CUE_RE.pattern + r"(?:\s+(?:of|is|around|about|approx))?[\s:]*$", re.IGNORECASE
)
_NEGATOR_BEFORE_CUE = re.compile(r"(?:\b(?:not|no|never)|n't)\s+$", re.IGNORECASE)
_RANGE_LEAD = re.compile(r"\b(between|from)\s+$", re.IGNORECASE)
_RANGE_GAP = re.compile(r"\s*(?:to|-|–|—)\s*", re.IGNORECASE)
_BETWEEN_GAP = re.compile(r"\s*(?:and|to|-|–|—)\s*", re.IGNORECASE)
_PLUS_AFTER = re.compile(r"\s*\+")
_APPROX_BEFORE = re.compile(r"\b(?:around|about|approx(?:imately)?\.?)\s*$", re.I)
_PRICE_BEFORE = re.compile(r"\bprice\s*[:=]?\s*$", re.I)
_MONEY_MARK = re.compile(r"^(?:₹|rs\.?|inr)|(?:k|rs|inr|/-)$", re.I)
_MONEY_AFTER = re.compile(r"\s*(?:rupees?|rs|inr|bucks)\b", re.I)
_SE_KAM = re.compile(r"\s*se\s+kam\b", re.I)
_DISCOUNT_AFTER = re.compile(r"\s*%|\s+(?:off|percent\s+off)\b", re.I)


def amount_is_approximate(msg: str, amount: Amount) -> bool:
    """Approximate prices don't say which side of the number is acceptable."""
    return _APPROX_BEFORE.search(msg[:amount.start]) is not None


def amount_has_money_context(msg: str, amount: Amount) -> bool:
    """Recognize money even without an explicit comparison word."""
    return bool(
        _MONEY_MARK.search(amount.span) or _MONEY_AFTER.match(msg, amount.end)
        or _SE_KAM.match(msg, amount.end) or _PRICE_BEFORE.search(msg[:amount.start])
        or amount_is_approximate(msg, amount)
    )


def is_non_price(msg: str, amount: Amount) -> bool:
    """Discounts, counts and measurements are not asking prices."""
    return bool(_DISCOUNT_AFTER.match(msg, amount.end)) or is_count_or_ordinal(
        amount.span, msg, amount.start
    )


class _Scan:
    """Mentions found so far, and which stretches of the message they already use."""

    def __init__(self, msg: str) -> None:
        """Start with an empty scan of one message."""
        self.msg = msg
        self.found: list[tuple[int, Mention]] = []
        self.taken: list[tuple[int, int]] = []

    def free(self, start: int, end: int) -> bool:
        """True when no earlier mention covers any part of ``start:end``."""
        return all(end <= s or start >= e for s, e in self.taken)

    def add(self, start: int, end: int, mention: Mention) -> None:
        """Record a mention and claim its stretch, unless the stretch is already taken."""
        if self.free(start, end):
            self.taken.append((start, end))
            self.found.append((start, mention))

    def add_word(self, match: re.Match[str], kind: MentionKind, raw: str,
                 field: str | None = None) -> None:
        """Record a word mention, pulling a negation phrase in front of it into the span."""
        start, end = match.start(), match.end()
        neg = negation_span(self.msg, start, end)
        if neg is not None and self.free(*neg):
            start, end = neg
        mention = Mention(kind, raw, self.msg[start:end], negated=neg is not None, field=field)
        self.add(start, end, mention)

    def category(self) -> str | None:
        """The first stocked category named so far, as a catalog category."""
        for _, m in self.found:
            if m.kind == "category":
                kind, value = map_category(m.raw)
                if kind == "match":
                    return value
        return None


def _scan_categories(scan: _Scan) -> None:
    """Find category words, stocked or not."""
    for m in _CATEGORY_RE.finditer(scan.msg):
        text = re.sub(r"[\s]+", " ", m.group(0).lower())
        raw = "shirt" if text.startswith("dress shirt") else text
        scan.add(m.start(), m.end(), Mention("category", raw, m.group(0)))


def _scan_phrases(scan: _Scan) -> None:
    """Find price-feel, sort and style phrases."""
    phrases: list[tuple[re.Pattern[str], MentionKind, str]] = [
        (NOT_EXPENSIVE_RE, "price_rel", "not_expensive"),
        (SORT_ASC_RE, "sort", "price_asc"),
        (SORT_DESC_RE, "sort", "price_desc"),
        (NOT_FLASHY_RE, "style", "not_flashy"),
    ]
    for pattern, kind, raw in phrases:
        for m in pattern.finditer(scan.msg):
            scan.add_word(m, kind, raw)


def _scan_measures(scan: _Scan) -> None:
    """Find explicit waist and inseam phrases such as "waist 32", "W32" and "30 inseam"."""
    measures: list[tuple[MentionKind, tuple[re.Pattern[str], ...]]] = [
        ("waist", _WAIST_PATTERNS), ("inseam", _INSEAM_PATTERNS),
    ]
    for kind, patterns in measures:
        for pattern in patterns:
            for m in pattern.finditer(scan.msg):
                scan.add(m.start(), m.end(), Mention(kind, m.group(1), m.group(0)))


def _scan_prices(scan: _Scan) -> None:
    """Find ranges, comparisons and money marked by currency or nearby price words."""
    msg = scan.msg
    amounts = [a for a in find_amounts(msg) if not is_non_price(msg, a)]
    skip_next = False
    for i, amount in enumerate(amounts):
        if skip_next:
            skip_next = False
            continue
        before = msg[: amount.start]
        cue = _CUE_BEFORE.search(before)
        lead = _RANGE_LEAD.search(before)
        following = amounts[i + 1] if i + 1 < len(amounts) else None
        start, end = amount.start, amount.end
        bound = None
        if following and (lead or not cue):
            gap = _BETWEEN_GAP if lead and lead.group(1).lower() == "between" else _RANGE_GAP
            if gap.fullmatch(msg[amount.end : following.start]):
                start = lead.start() if lead else amount.start
                end = following.end
                skip_next = True
        if not skip_next:
            if cue:
                start = cue.start()
                negator = _NEGATOR_BEFORE_CUE.search(msg[:start])
                start = negator.start() if negator else start
            else:
                after = _PLUS_AFTER.match(msg, amount.end) or AFTER_CUE_RE.match(msg, amount.end)
                if after:
                    end = after.end()
                elif amount_has_money_context(msg, amount):
                    before_mark = _APPROX_BEFORE.search(before) or _PRICE_BEFORE.search(before)
                    after_mark = _SE_KAM.match(msg, end) or _MONEY_AFTER.match(msg, end)
                    start = before_mark.start() if before_mark else start
                    end = after_mark.end() if after_mark else end
                    bound = "max"
                else:
                    continue
        span = msg[start:end]
        # A budget adjective can share the cue, but no other mention owns its amount.
        scan.add(amount.start, end, Mention("price", span, span, bound=bound))


def _scan_colors(scan: _Scan) -> None:
    """Find colour words, with any negation phrase in front of them."""
    for m in _COLOR_RE.finditer(scan.msg):
        raw = re.sub(r"[\s-]+", " ", m.group(0).lower())
        raw = "navy" if raw == "navy blue" else raw
        scan.add_word(m, "color", raw)


def _term_pattern(term: str) -> str:
    """Build the regex for one attribute or occasion word, with its noun rules."""
    body = r"[\s-]+".join(map(re.escape, re.split(r"[\s-]+", term)))
    if term in _NEEDS_NOUN:
        return body + _NEEDS_NOUN[term]
    return body + r"s?" + _NOT_FOLLOWED_BY.get(term, "")


def _scan_terms(scan: _Scan, snapshot: Snapshot) -> None:
    """Find attribute and occasion words that exist in the snapshot vocab."""
    category = scan.category()
    terms: dict[str, str] = {}  # word -> "occasion" or "attribute"
    for term in vocab_terms(snapshot, "occasion"):
        terms[term] = "occasion"
    for field in FILTER_FIELDS:
        for term in vocab_terms(snapshot, field):
            terms.setdefault(term, "attribute")
    # Longest first, so "cotton blend" is read before "cotton" and "smart casual" before "casual".
    for term in sorted(terms.keys() - _NEVER_SCANNED, key=len, reverse=True):
        pattern = re.compile(r"(?<![\w'])" + _term_pattern(term) + r"(?![\w'])", re.IGNORECASE)
        for m in pattern.finditer(scan.msg):
            if terms[term] == "occasion":
                scan.add_word(m, "occasion", term)
            else:
                scan.add_word(m, "attribute", term, field=resolve_field(term, category, snapshot))


def _scan_sizes(scan: _Scan) -> None:
    """Find size words and standalone S / M / L letters that read as sizes."""
    msg = scan.msg
    for m in _SIZE_WORD_RE.finditer(msg):
        scan.add_word(m, "size", re.sub(r"\s+", " ", m.group(0)))
    for m in _SIZE_LETTER_RE.finditer(msg):
        before = msg[: m.start()]
        if re.search(r"\d\s*$", before):
            continue  # "5 m", "500 l": a unit, not a size
        said_size = (
            m.group(0).isupper()
            or _SIZE_LETTER_CONTEXT.search(before)
            or _SIZE_AFTER.match(msg, m.end())
        )
        if said_size:
            scan.add_word(m, "size", m.group(0))


def _scan_unsupported(scan: _Scan) -> None:
    """Keep recognizable feature requests the catalog vocabulary could not map."""
    for m in UNSUPPORTED_FEATURE_RE.finditer(scan.msg):
        if m.group(0).lower() != "long" or negation_span(scan.msg, *m.span()) is not None:
            scan.add_word(m, "attribute", m.group(0))


def _scan_lone_waist(scan: _Scan) -> None:
    """In a trousers message, read a spare 26-44 number as a waist ("trousers in 32")."""
    if scan.category() != "Trousers":
        return
    for m in _LONE_NUMBER.finditer(scan.msg):
        if int(m.group(1)) in _LONE_WAIST_RANGE and not re.search(
            r"\b(?:length|inseam)\s*[:=]?\s*$", scan.msg[:m.start()], re.I
        ):
            scan.add_word(m, "waist", m.group(1))


def _is_referentless(scan: _Scan) -> bool:
    """True for "is this available in XL": a product question about nothing in particular."""
    if any(m.kind == "category" for _, m in scan.found):
        return False
    if not _PRONOUN_RE.search(scan.msg):
        return False
    asks_size_or_colour = any(m.kind in ("size", "color") for _, m in scan.found)
    return asks_size_or_colour or _AVAILABILITY_RE.search(scan.msg) is not None


def rules_parse(message: str, snapshot: Snapshot) -> Parse:
    """Parse a message with word lists and patterns only. Source is always "rules".

    Route order: order tracking and help words (unless a category is named), a question
    about "this" or "it" with no referent, any product mention, a greeting or thanks,
    and otherwise out of catalog. Mentions are kept only for product messages.
    """
    msg = normalise_apostrophes(message)
    scan = _Scan(msg)
    _scan_categories(scan)
    _scan_phrases(scan)
    _scan_measures(scan)
    _scan_prices(scan)
    _scan_colors(scan)
    _scan_terms(scan, snapshot)
    _scan_unsupported(scan)
    _scan_sizes(scan)
    _scan_lone_waist(scan)

    has_category = any(m.kind == "category" for _, m in scan.found)
    is_tracking = any(p.search(msg) for p in TRACKING_PATTERNS)
    if is_tracking or (_HELP_RE.search(msg) and not has_category):
        return Parse(route="help", source="rules")
    if _is_referentless(scan):
        return Parse(route="clarify", source="rules", error="no_referent")
    if scan.found:
        mentions = [m for _, m in sorted(scan.found, key=lambda pair: pair[0])]
        return Parse(route="product", mentions=mentions, source="rules")
    if _GREETING_RE.search(msg):
        return Parse(route="chitchat", source="rules")
    return Parse(route="out_of_catalog", source="rules")

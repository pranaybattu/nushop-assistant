"""The last check before a reply leaves: every number must be backed by a Claim.

A price, stock figure or count that isn't tied to a record is the worst mistake this
assistant can make, so this runs on the finished text. Text copied from the source
(quotes, citations, ids, titles) is set aside first, and whatever digits remain must
equal a Claim value of the right kind, written the way our own templates write numbers.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from nushop.render.render import CARD_LINE_RE
from nushop.types import Claim

NO_SAFE_REPLY = "I couldn't put together a reliable answer for that. Please try rephrasing."
GAP_FALLBACK = "Some of your request couldn't be applied."

# \d also matches Devanagari and Arabic-Indic digits, which is the point. The prefix needs a
# non-letter in front so the "rs" inside "Trousers 28" is not read as a currency mark. The
# lookbehind refuses only a digit, so "price,999" and "sale.999" still count as 999.
_NUMBER = re.compile(
    r"(?:(?<![A-Za-z])(₹|rs\.?|inr)\s*)?(?<!\d)(\d+(?:,\d+)*(?:\.\d+)?)"
    r"(\s*(?:k|lakhs?|lacs?|rs\.?|inr)(?![A-Za-z]))?",
    re.IGNORECASE,
)
# The only way our templates write a whole number: 1600 or 1,600.
_PLAIN = re.compile(r"[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+")
_AFTER_MRP = re.compile(r"\bmrp\s*$", re.IGNORECASE)
_BEFORE_IN_STOCK = re.compile(r"\s*in stock\b", re.IGNORECASE)
_MONEY_KINDS = frozenset({"price", "mrp", "cutoff", "budget"})
_COUNT_KINDS = frozenset({"count", "meta"})


def _mask(text: str, covered: Iterable[str]) -> str:
    """Blank out every occurrence of a covered string so its digits are not scanned."""
    for token in sorted({t for t in covered if t.strip()}, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(token)}(?!\w)", " ", text)
    return text


def _values(claims: Sequence[Claim], kinds: frozenset[str]) -> set[int]:
    """The whole-number values of the claims of the given kinds."""
    return {
        c.value
        for c in claims
        if c.kind in kinds and isinstance(c.value, int) and not isinstance(c.value, bool)
    }


def check(text: str, claims: Sequence[Claim], allowed_tokens: Sequence[str]) -> list[str]:
    """Return one message per number in `text` that no Claim backs; empty means clean.

    A number passes only if it is a plain whole number (thousands commas allowed) equal to
    a Claim of the matching kind: a number after ₹ or MRP needs a price, mrp, cutoff or
    budget claim, one before "in stock" needs a stock claim, and any other needs a count or
    meta claim. Numbers inside an allowed token or a string Claim are set aside first.
    Decimals, "1.3k", "Rs 999", "1299rs" and non-ASCII digits always fail, because our own
    templates never write numbers that way.
    """
    money = _values(claims, _MONEY_KINDS)
    stock = _values(claims, frozenset({"stock"}))
    other = _values(claims, _COUNT_KINDS)
    covered = [*allowed_tokens, *(c.value for c in claims if isinstance(c.value, str))]
    masked = _mask(text, covered)
    violations: list[str] = []
    for found in _NUMBER.finditer(masked):
        prefix, digits, suffix = found.groups()
        ok = (
            not suffix
            and prefix in (None, "₹")
            and _PLAIN.fullmatch(digits) is not None
        )
        if ok:
            number = int(digits.replace(",", ""))
            if prefix or _AFTER_MRP.search(masked[: found.start()]):
                ok = number in money
            elif _BEFORE_IN_STOCK.match(masked, found.end()):
                ok = number in stock
            else:
                ok = number in other
        if not ok:
            violations.append(f"number not backed by a claim: {found.group(0).strip()!r}")
    return list(dict.fromkeys(violations))


def safe_render(
    text: str,
    claims: Sequence[Claim],
    allowed_tokens: Sequence[str] = (),
    gap_lines: Sequence[str] = (),
) -> tuple[str, list[str]]:
    """Run the guard. On a violation, fall back to a minimal reply, and report why.

    The fallback is the card lines that pass the guard on their own, then the `gap_lines`
    that pass on their own, so no exclusion goes unsaid. If any gap line can't be kept, one
    generic line says part of the request couldn't be applied. Alternatives are dropped on
    purpose: they sit behind a label that this minimal form would lose. With nothing left it
    returns a plain apology.
    """
    violations = check(text, claims, allowed_tokens)
    if not violations:
        return text, []
    lines = [
        line
        for line in text.split("\n")
        if CARD_LINE_RE.match(line) and not check(line, claims, allowed_tokens)
    ]
    kept = [line for line in gap_lines if not check(line, claims, allowed_tokens)]
    lines += kept
    if len(kept) < len(gap_lines):
        lines.append(GAP_FALLBACK)
    return ("\n".join(lines) if lines else NO_SAFE_REPLY), violations

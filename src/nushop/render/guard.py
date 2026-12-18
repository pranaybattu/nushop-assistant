"""The last check before a reply leaves: every number must be backed by a Claim.

A price, stock figure or count that isn't tied to a record is the worst mistake this
assistant can make, so this runs on the finished text. Text copied from the source
(quotes, citations, ids, titles) is set aside first, and whatever digits remain must
equal a Claim value, written the way our own templates write numbers.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from nushop.render.render import CARD_LINE_RE
from nushop.types import Claim

NO_SAFE_REPLY = "I couldn't put together a reliable answer for that. Please try rephrasing."

# \d also matches Devanagari and Arabic-Indic digits, which is the point. The prefix needs a
# non-letter in front so the "rs" inside "Trousers 28" is not read as a currency mark.
_NUMBER = re.compile(
    r"(?:(?<![A-Za-z])(₹|rs\.?|inr)\s*)?(?<![\d.,])(\d+(?:,\d+)*(?:\.\d+)?)"
    r"(\s*(?:k|lakhs?|lacs?)(?![A-Za-z]))?",
    re.IGNORECASE,
)
# The only way our templates write a whole number: 1600 or 1,600.
_PLAIN = re.compile(r"[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+")


def _mask(text: str, covered: Iterable[str]) -> str:
    """Blank out every occurrence of a covered string so its digits are not scanned."""
    for token in sorted({t for t in covered if t.strip()}, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(token)}(?!\w)", " ", text)
    return text


def check(text: str, claims: Sequence[Claim], allowed_tokens: Sequence[str]) -> list[str]:
    """Return one message per number in `text` that no Claim backs; empty means clean.

    A number passes if it is written as a plain whole number (optionally with a leading ₹
    and thousands commas) equal to a numeric Claim value, or if it sits inside an allowed
    token or a string Claim. Decimals, "1.3k", "Rs 999" and non-ASCII digits always fail,
    because our own templates never write numbers that way.
    """
    values = {c.value for c in claims if isinstance(c.value, int) and not isinstance(c.value, bool)}
    covered = [*allowed_tokens, *(c.value for c in claims if isinstance(c.value, str))]
    violations: list[str] = []
    for found in _NUMBER.finditer(_mask(text, covered)):
        prefix, digits, suffix = found.groups()
        plain = (
            not suffix
            and prefix in (None, "₹")
            and _PLAIN.fullmatch(digits) is not None
            and int(digits.replace(",", "")) in values
        )
        if not plain:
            violations.append(f"number not backed by a claim: {found.group(0).strip()!r}")
    return list(dict.fromkeys(violations))


def safe_render(
    text: str, claims: Sequence[Claim], allowed_tokens: Sequence[str] = ()
) -> tuple[str, list[str]]:
    """Run the guard. On a violation, fall back to the card lines alone, and report why.

    The fallback keeps only lines in the exact card format that pass the guard on their
    own. Alternatives are dropped on purpose: they sit behind a label that this minimal
    form would lose. With no card lines left it returns a plain apology.
    """
    violations = check(text, claims, allowed_tokens)
    if not violations:
        return text, []
    cards = [
        line
        for line in text.split("\n")
        if CARD_LINE_RE.match(line) and not check(line, claims, allowed_tokens)
    ]
    return ("\n".join(cards) if cards else NO_SAFE_REPLY), violations

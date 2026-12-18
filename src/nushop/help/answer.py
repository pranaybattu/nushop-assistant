"""Check the model's help pick and turn it into a quote or an honest abstain.

The model only points at an article, a section and a sentence. Nothing it writes is
shown: we verify the pointer against the snapshot and copy the supporting words from
the help-centre text itself, so a policy can never be paraphrased into something new.
"""

from __future__ import annotations

import re

from nushop.policy import TRACKING_PATTERNS, normalise_apostrophes
from nushop.types import HelpOutcome, HelpPick, HelpUnit, Snapshot

# Timing questions about the shopper's own order, refund or money, which are not tracking.
# They still get the policy answer, plus a note that we cannot see their order. General
# questions such as "how do I return my order" deliberately do not match.
_PERSONAL_NOTE = re.compile(
    r"\bwhen\s+will\s+(?:my|the)\s+(?:\w+\s+)?(?:orders?|parcels?|packages?|refunds?|money)\b"
    r"|\bhow\s+long\s+until\s+my\b"
    r"|\bwhen\s+will\s+i\s+(?:get|receive)\b"
    r"|\bwhen\s+will\s+it\s+arrive\b"
)

# The least a quoted sentence must be, so a lone word or number cannot pass as support.
_MIN_SUPPORT_CHARS = 12
_MIN_SUPPORT_WORDS = 3

_CURLY_DOUBLE = str.maketrans({"“": '"', "”": '"', "„": '"'})


def _fold_char(ch: str) -> str:
    """Map one curly quote to its plain form; every other character is unchanged."""
    return normalise_apostrophes(ch).translate(_CURLY_DOUBLE)


def _normalise_with_map(text: str) -> tuple[str, list[int]]:
    """Fold ``text`` for matching and remember where each kept character came from.

    Runs of whitespace become one space, ``**`` markers are dropped and curly quotes
    become plain ones. The returned list gives, for every character of the folded
    string, its index in the original, so a match can be cut from the original text.
    """
    folded: list[str] = []
    origin: list[int] = []
    i = 0
    while i < len(text):
        if text.startswith("**", i):
            i += 2
            continue
        ch = text[i]
        if ch.isspace():
            if folded and folded[-1] != " ":
                folded.append(" ")
                origin.append(i)
        else:
            folded.append(_fold_char(ch))
            origin.append(i)
        i += 1
    return "".join(folded), origin


def _normalise(text: str) -> str:
    """Fold ``text`` the same way as the unit body, and trim the ends."""
    return _normalise_with_map(text)[0].strip()


def _find_unit(pick: HelpPick, snapshot: Snapshot) -> HelpUnit | None:
    """Return the unit the pick names, or None if the article or section doesn't check out.

    The section may be written as the full unit id ("HC-014#returning-for-a-refund") or
    as the bare slug. Leaving it out is only fine for an article with a single unit.
    """
    units = [u for u in snapshot.help if u.article_id == pick.article_id]
    if not units:
        return None  # not current, or never existed
    if pick.section_id is None:
        return units[0] if len(units) == 1 else None
    for unit in units:
        slug = unit.unit_id.partition("#")[2]
        if pick.section_id == unit.unit_id or (slug and pick.section_id == slug):
            return unit
    return None


def _exact_slice(body: str, sentence: str) -> str | None:
    """Return the part of ``body`` that matches ``sentence`` after folding, as written.

    The slice may contain ``**`` or line breaks from the file; that is the point, it
    is the file's own text and never the model's.
    """
    wanted = _normalise(sentence)
    if len(wanted) < _MIN_SUPPORT_CHARS or len(wanted.split()) < _MIN_SUPPORT_WORDS:
        return None  # a stray word or number is not a quote
    folded, origin = _normalise_with_map(body)
    start = folded.find(wanted)
    while start >= 0:
        end = start + len(wanted)
        if _on_word_edges(folded, start, end):
            piece = body[origin[start] : origin[end - 1] + 1]
            return _drop_lone_bold(piece)
        start = folded.find(wanted, start + 1)
    return None


def _on_word_edges(folded: str, start: int, end: int) -> bool:
    """Say whether ``folded[start:end]`` begins and ends at a word edge, not mid-word."""
    return (start == 0 or not folded[start - 1].isalnum()) and (
        end == len(folded) or not folded[end].isalnum()
    )


def _drop_lone_bold(piece: str) -> str:
    """Remove the last ``**`` when the slice cuts through a bold run and leaves one unpaired."""
    if piece.count("**") % 2 == 0:
        return piece
    cut = piece.rfind("**")
    return piece[:cut] + piece[cut + 2 :]


def answer_help(
    message: str, pick: HelpPick | None, snapshot: Snapshot, *, degraded: bool
) -> HelpOutcome:
    """Verify the model's help pick and return the quote, or the reason we abstain.

    Order tracking questions abstain before anything else, even with a valid pick,
    because we have no order data. A pick that passes proves the sentence exists in the
    section, not that it answers the question (DESIGN v3 section 10).
    """
    text = normalise_apostrophes(message).lower()
    if any(p.search(text) for p in TRACKING_PATTERNS):
        return HelpOutcome(abstain_reason="personal_state")
    if degraded or pick is None:
        return HelpOutcome(abstain_reason="degraded")
    if pick.article_id == "NOT_COVERED":
        return HelpOutcome(abstain_reason="not_covered")

    unit = _find_unit(pick, snapshot)
    support = _exact_slice(unit.body, pick.support_sentence or "") if unit else None
    if unit is None or support is None:
        return HelpOutcome(abstain_reason="invalid_ref")
    return HelpOutcome(
        unit=unit, support=support, personal_note=_PERSONAL_NOTE.search(text) is not None
    )

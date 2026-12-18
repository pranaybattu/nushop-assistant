"""Recognise a small set of clear policy intents when the model isn't available."""

from __future__ import annotations

import re

from nushop.types import HelpPick, Snapshot

# Order is deliberate: specific topics must win over overlapping general ones.
_TOPICS = (
    (r"\b(?:cash on delivery|cod)\b", "HC-008", None),
    (r"\b(?:express|expedited) (?:shipping|delivery)\b", "HC-001", "express-delivery"),
    (r"\b(?:free (?:shipping|delivery)|(?:shipping|delivery) (?:fee|cost|charge)s?)\b"
     r"|\b(?:delivery|shipping) (?:is )?free\b"
     r"|\b(?:fee|charge|pay|cost)\b.{0,25}\b(?:shipping|deliver(?:y)?)\b",
     "HC-001", "when-delivery-is-free"),
    (r"\b(?:how long|when)\b.{0,40}\b(?:get|receive|expect)\b.{0,20}\brefund\b"
     r"|\b(?:when|how long)\b.{0,25}\brefund\b.{0,20}\b(?:arrive|reach)\b",
     "HC-003", "when-the-money-reaches-you"),
    (r"\b(?:how long|when)\b.{0,25}\brefund\b|\brefund (?:timeline|time|process)\b",
     "HC-003", "after-we-receive-the-item"),
    (r"\bcancel\b.{0,35}\b(?:shipped|dispatched|after dispatch)\b",
     "HC-004", "after-dispatch"),
    (r"\b(?:cancel(?:ling)? (?:my |an? |the )?order|order cancellation)\b",
     "HC-004", "before-dispatch"),
    (r"\b(?:damaged|defective|wrong) (?:item|product|order)\b",
     "HC-007", "what-to-do"),
    (r"\b(?:start|initiate|request|raise|how (?:do|can) i)\b.{0,30}\b(?:return|exchange)\b",
     "HC-014", "how-to-start-one"),
    (r"\bexchange\b.{0,40}\b(?:size|sizes|return)\b|\bdifferent size\b.{0,20}\bexchange\b",
     "HC-014", "exchanging-for-a-different-size"),
    (r"\b(?:how long|how many days|can i|may i)\b.{0,35}\breturn\b"
     r"|\breturn(?:s)? (?:window|policy|deadline)\b",
     "HC-014", "returning-for-a-refund"),
    (r"\b(?:how long|when)\b.{0,50}\b(?:delivery|deliver|arrive)\b"
     r"|\b(?:delivery|shipping) (?:time|timeline|estimate)s?\b",
     "HC-002", "standard-delivery"),
    (r"\b(?:coupon|coupons|promo code)\b", "HC-010", "using-a-coupon"),
    (r"\b(?:emi|instalments|installments)\b", "HC-006", "emi"),
    (r"\b(?:payment methods|accept (?:upi|cards)|pay (?:by|with) (?:upi|card))\b",
     "HC-006", "what-we-accept"),
    (r"\b(?:contact (?:support|you)|customer support|support email)\b", "HC-011", None),
)
_UNCOVERED = re.compile(
    r"\b(?:international|nepal|complaint|rude|return pickup|(?:different|another) colou?r)\b",
    re.IGNORECASE,
)
_HELP_HINT = re.compile(
    r"\b(?:deliver\w*|ship\w*|return\w*|refund\w*|exchange\w*|coupon\w*|payment\w*|"
    r"support|cancel\w*|size guide|order status|track(?:ing)?)\b",
    re.IGNORECASE,
)


def looks_like_help(message: str) -> bool:
    """Identify policy vocabulary without treating it as proof of an answer."""
    return _HELP_HINT.search(message) is not None


def rules_pick(message: str, snapshot: Snapshot) -> HelpPick:
    """Select one current section or abstain; policy prose always comes from the data."""
    if not _UNCOVERED.search(message):
        for pattern, article, section in _TOPICS:
            if not re.search(pattern, message, re.IGNORECASE):
                continue
            for unit in snapshot.help:
                slug = unit.unit_id.partition("#")[2] or None
                if unit.article_id == article and slug == section:
                    opening = re.split(r"(?<=[.!?])\s+", unit.body.strip(), maxsplit=1)[0]
                    return HelpPick(article, section, opening)
    return HelpPick("NOT_COVERED", None, None)

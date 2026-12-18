"""Ask the model what words the shopper used, and check what it sends back.

The model's JSON is untrusted. This module builds the prompt (system text plus the
help catalogue and the message), makes the one call, and turns the reply into a
`Parse` made only of well-formed mentions. Choosing values, directions and help
sections is left to later code; here we only drop what is malformed.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any, Literal, get_args

from nushop.llm import LLMClient, LLMReply, LLMUnavailable
from nushop.policy import normalise_apostrophes
from nushop.types import HelpPick, Mention, MentionKind, Parse, Route, Snapshot

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "parse_v2.txt"

Bound = Literal["max", "min"]
_ROUTES: tuple[str, ...] = get_args(Route)
_KINDS: tuple[str, ...] = get_args(MentionKind)
_BOUNDS: tuple[Bound, ...] = ("max", "min")
_FIELDS = (
    "material", "sleeve", "fit", "length", "pattern", "work", "embellishment", "cut", "rise",
)
# Kinds whose raw is one of a few fixed words; anything else is the model making things up.
_FIXED_RAWS = {
    "sort": ("price_asc", "price_desc"),
    "style": ("not_flashy",),
    "price_rel": ("not_expensive",),
}
# Only these routes carry mentions; for the rest they are chatter and are cleared.
_MENTION_ROUTES = ("product", "clarify")
# A real message holds a handful of ideas, so a long list means the model has gone astray.
_MAX_MENTIONS = 20


@cache
def load_prompt() -> str:
    """Read the system prompt once. Its first line holds the version, which keys the cache."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def build_user_turn(message: str, snapshot: Snapshot) -> str:
    """Lay out the help catalogue and then the message, which sits alone inside <message> tags.

    Section ids that have no anchor are shown as "-" so every header line has four parts.
    """
    parts = ["<help_catalogue>"]
    for unit in snapshot.help:
        section_id = unit.unit_id.partition("#")[2] or "-"
        header = f"{unit.article_id} | {section_id} | {unit.title} | {unit.section_title or '-'}"
        parts.append(f"{header}\n{unit.body}")
    parts.append("</help_catalogue>")
    parts.append(f"<message>{message}</message>")
    return "\n".join(parts)


def _text(value: Any) -> str | None:
    """Return the value if it is a non-empty string, else None."""
    return value if isinstance(value, str) and value.strip() else None


def _optional_text(value: Any) -> tuple[str | None, bool]:
    """Return (value, ok) for a field that may be null but must be a string when present."""
    if value is None:
        return None, True
    if isinstance(value, str):
        return value, True
    return None, False


def _parse_mention(item: Any, message: str) -> Mention | None:
    """Turn one JSON item into a Mention, or None if any part of it is malformed.

    ``message`` must already have its apostrophes normalised. A mention whose span is not
    a slice of it was not said by the shopper, so it is dropped. A price with no bound
    is read as a ceiling, which is what the prompt asks the model to do when unsure.
    """
    if not isinstance(item, dict) or item.get("kind") not in _KINDS:
        return None
    raw, span = _text(item.get("raw")), _text(item.get("span"))
    negated = item.get("negated", False)
    field, field_ok = _optional_text(item.get("field"))
    bound, bound_ok = _optional_text(item.get("bound"))
    if raw is None or span is None or not isinstance(negated, bool) or not (field_ok and bound_ok):
        return None
    kind = item["kind"]
    if normalise_apostrophes(span) not in message:
        return None
    if bound is not None and bound not in _BOUNDS:
        return None
    if kind == "attribute" and field is not None and field not in _FIELDS:
        return None
    if kind in _FIXED_RAWS and raw not in _FIXED_RAWS[kind]:
        return None
    # field and bound only mean something for their own kind; a stray one is noise.
    price_bound: Bound | None = ("min" if bound == "min" else "max") if kind == "price" else None
    return Mention(
        kind=kind,
        raw=raw,
        span=span,
        negated=negated,
        field=field if kind == "attribute" else None,
        bound=price_bound,
    )


def _parse_help(item: Any) -> HelpPick | None:
    """Turn the help object into a HelpPick, or None if it is malformed."""
    if not isinstance(item, dict):
        return None
    article_id = _text(item.get("article_id"))
    section_id, section_ok = _optional_text(item.get("section_id"))
    support, support_ok = _optional_text(item.get("support_sentence"))
    if article_id is None or not (section_ok and support_ok):
        return None
    # The prompt lists unsectioned articles with "-"; the model may echo it back.
    return HelpPick(article_id, None if section_id in ("", "-") else section_id, support)


def _meta(reply: LLMReply) -> dict[str, Any]:
    """Collect the token and latency figures the trace wants."""
    return {
        "tokens_in": reply.tokens_in,
        "tokens_out": reply.tokens_out,
        "latency_ms": reply.latency_ms,
        "retries": reply.retries,
        "model": reply.model,
        "host": reply.host,
        "cache_hit": reply.cache_hit,
    }


def llm_parse(
    message: str, snapshot: Snapshot, client: LLMClient
) -> tuple[Parse, dict[str, Any]]:
    """Ask the model for the shopper's words and return a validated Parse plus trace figures.

    Malformed mentions (or a malformed help object) are dropped and counted in
    ``Parse.error`` as "invalid:<n>". A reply with an unknown route, a mentions value
    that is not a list, or more than 20 mentions cannot be trusted at all, so it is
    reported as LLMUnavailable ("bad_json") and the caller falls back to the rules
    parser. Only product and clarify keep their mentions; other routes get none.
    """
    reply = client.complete_json(load_prompt(), build_user_turn(message, snapshot))
    data = reply.parsed
    route = data.get("route")
    items = data.get("mentions") or []  # null and missing both mean "no mentions"
    if route not in _ROUTES:
        raise LLMUnavailable("bad_json", "unknown route")
    if not isinstance(items, list):
        raise LLMUnavailable("bad_json", "mentions is not a list")
    if len(items) > _MAX_MENTIONS:
        raise LLMUnavailable("bad_json", f"{len(items)} mentions")

    text = normalise_apostrophes(message)
    if route not in _MENTION_ROUTES:
        items = []
    mentions: list[Mention] = []
    dropped = 0
    for item in items:
        mention = _parse_mention(item, text)
        if mention is None:
            dropped += 1
        else:
            mentions.append(mention)

    pick: HelpPick | None = None
    if route == "help":
        pick = _parse_help(data.get("help"))
        if pick is None and data.get("help") is not None:
            dropped += 1

    parse = Parse(
        route=route,
        mentions=mentions,
        help=pick,
        source="replay" if reply.cache_hit else "llm",
        error=f"invalid:{dropped}" if dropped else None,
    )
    return parse, _meta(reply)

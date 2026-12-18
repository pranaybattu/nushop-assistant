"""Ask the model what words the shopper used, and check what it sends back.

The model's JSON is untrusted. This module builds the prompt (system text plus the
help catalogue and the message), makes the one call, and turns the reply into a
`Parse` made only of well-formed mentions. Choosing values, directions and help
sections is left to later code; here we only drop what is malformed.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any, get_args

from nushop.llm import LLMClient, LLMReply, LLMUnavailable
from nushop.types import HelpPick, Mention, MentionKind, Parse, Route, Snapshot

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "parse_v1.txt"

_ROUTES: tuple[str, ...] = get_args(Route)
_KINDS: tuple[str, ...] = get_args(MentionKind)
_BOUNDS = ("max", "min")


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


def _parse_mention(item: Any) -> Mention | None:
    """Turn one JSON item into a Mention, or None if any part of it is malformed."""
    if not isinstance(item, dict) or item.get("kind") not in _KINDS:
        return None
    raw, span = _text(item.get("raw")), _text(item.get("span"))
    negated = item.get("negated", False)
    field, field_ok = _optional_text(item.get("field"))
    bound, bound_ok = _optional_text(item.get("bound"))
    if raw is None or span is None or not isinstance(negated, bool) or not (field_ok and bound_ok):
        return None
    if bound is not None and bound not in _BOUNDS:
        return None
    kind = item["kind"]
    # field and bound only mean something for their own kind; a stray one is noise.
    return Mention(
        kind=kind,
        raw=raw,
        span=span,
        negated=negated,
        field=field if kind == "attribute" else None,
        bound=bound if kind == "price" else None,  # type: ignore[arg-type]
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
    ``Parse.error`` as "invalid:<n>". A reply with an unknown route, or a mentions value
    that is not a list, cannot be trusted at all, so it is reported as LLMUnavailable
    ("bad_json") and the caller falls back to the rules parser.
    """
    reply = client.complete_json(load_prompt(), build_user_turn(message, snapshot))
    data = reply.parsed
    route = data.get("route")
    items = data.get("mentions") or []  # null and missing both mean "no mentions"
    if route not in _ROUTES:
        raise LLMUnavailable("bad_json", "unknown route")
    if not isinstance(items, list):
        raise LLMUnavailable("bad_json", "mentions is not a list")

    mentions: list[Mention] = []
    dropped = 0
    for item in items:
        mention = _parse_mention(item)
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

"""Turns engine results and help outcomes into the text a shopper reads.

All prose lives here, driven by assistant_config.yaml (persona, verbosity,
max_results, show_reasoning). Every number printed is returned as a Claim next to
the text, so the guard can check the reply. The config never changes which variants
appear on a card line, only how many products are listed and what surrounds them.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import get_args

from nushop.build.snapshot import load_snapshot
from nushop.config import Config
from nushop.render.claims import (
    constraint_claim,
    count_claim,
    cutoff_claim,
    help_claims,
    variant_claims,
)
from nushop.types import (
    Alternative,
    Card,
    Category,
    Claim,
    Constraint,
    Gap,
    HelpOutcome,
    HelpUnit,
    Query,
    Result,
    Unhandled,
    Variant,
)

# The eval parses reply text with this exact pattern, so the card line format is fixed.
CARD_LINE_RE = re.compile(
    r"^\[(P-\d{5}) · ([^\]]+)\] (.+?) · ₹([\d,]+)(?: · MRP ₹[\d,]+)? · (\d+) in stock$"
)

MAX_VARIANTS_SHOWN = 3

_SYMBOLS = {"lt": "<", "le": "≤", "gt": ">", "ge": "≥"}
_FIELD_ORDER = {"category": 0, "color": 1, "size": 2, "waist": 3, "inseam": 4, "price": 5}
_MEASURES = {"size": "Size", "waist": "Waist", "inseam": "Inseam"}
_NOUNS = {
    "Shirts": ("shirt", "shirts"),
    "Trousers": ("pair of trousers", "trousers"),
    "Dresses": ("dress", "dresses"),
    "Kurtas": ("kurta", "kurtas"),
}
_FIELD_LABELS = {"work": "work type", "inseam": "inseam length", "color": "colour"}

_WARM_OPENERS = {
    "results": "Happy to help. Here's what I found:",
    "empty_relaxed": "Happy to help, though this one is a tight search.",
    "empty": "Sorry about that.",
    "empty_na": "Happy to help.",
    "clarify": "Happy to help.",
    "answer": "Happy to help. Here's what our help centre says:",
    "abstain": "Sorry about that.",
}
NO_VERIFIED_ANSWER = "I don't have a verified answer for that in our help centre."
PERSONAL_STATE = "I can't see your order details. You can reach support here:"
SUPPORT_LEAD_IN = "You can reach support here:"
NO_CONTEXT = "I don't keep earlier messages yet; searching this on its own."
UNSEEN_ORDER = "I can't see your specific order."

# Shopper words are echoed only after _quote or _colour_word has cleaned them.
_QUOTE_MAX = 30
_QUOTE_MAX_WORDS = 4
_QUOTE_PUNCTUATION = frozenset(" -'")
_FALLBACK_SPAN = "that part of your request"
_COLOUR_WORD_MAX = 15


def _quote(span: str) -> str:
    """Make a shopper's words safe to repeat: a short plain phrase, in single quotes.

    Whitespace is collapsed and control characters are dropped. Only letters, spaces,
    hyphens and apostrophes pass, up to 30 characters and 4 words. Anything else, such as
    digits, a colon or markdown, becomes "that part of your request" (unquoted), so a
    shopper cannot forge card lines, add figures or smuggle in an instruction.
    """
    kept = "".join(ch for ch in span if ch.isspace() or unicodedata.category(ch)[0] != "C")
    text = " ".join(kept.split())
    plain = all(ch.isalpha() or ch in _QUOTE_PUNCTUATION for ch in text)
    if not (plain and any(ch.isalpha() for ch in text)):
        return _FALLBACK_SPAN
    if len(text) > _QUOTE_MAX or len(text.split()) > _QUOTE_MAX_WORDS:
        return _FALLBACK_SPAN
    return f"'{text}'"


def _colour_word(span: str) -> str:
    """The shopper's colour word when it is one short plain word, else "that colour"."""
    word = span.strip().lower()
    if word.isascii() and word.isalpha() and len(word) <= _COLOUR_WORD_MAX:
        return word
    return "that colour"


def option_label(variant: Variant) -> str:
    """Colour plus size, or colour plus waist (\"W32\") and inseam (\"32 in\") when known."""
    parts: list[str] = []
    color = variant.get("color")
    if color.state == "known":
        parts.append(str(color.value))
    size, waist, inseam = variant.get("size"), variant.get("waist"), variant.get("inseam")
    if size.state == "known":
        parts.append(str(size.value))
    if waist.state == "known":
        parts.append(f"W{waist.value}")
    if inseam.state == "known":
        parts.append(f"{inseam.value} in")
    return " / ".join(parts)


def card_line(variant: Variant) -> str:
    """The one-line form of a variant. MRP appears after the price, only when it may be shown."""
    mrp = f" · MRP ₹{variant.mrp:,}" if variant.mrp_display and variant.mrp is not None else ""
    return (
        f"[{variant.pid} · {variant.sku}] {option_label(variant)} · ₹{variant.price:,}{mrp}"
        f" · {variant.stock} in stock"
    )


def _title_line(card: Card, config: Config) -> str:
    """Product title above its variants; terse drops the brand."""
    if config.verbosity == "terse":
        return card.title
    return f"{card.title} · {card.brand or 'brand not listed'}"


def _card_lines(card: Card, config: Config) -> tuple[list[str], list[Claim]]:
    """Title line, up to three card lines, and a \"+k more\" line for the variants left out."""
    shown = card.variants[:MAX_VARIANTS_SHOWN]
    lines = [_title_line(card, config), *(card_line(v) for v in shown)]
    claims = [c for v in shown for c in variant_claims(v)]
    hidden = card.more + len(card.variants) - len(shown)
    if hidden:
        lines.append(f"+{hidden} more")
        claims.append(count_claim(hidden, f"{card.pid}.variants"))
    return lines, claims


def _chip(constraint: Constraint) -> str | None:
    """One chip for a constraint, or None when it has no values to show (an unstocked colour)."""
    c = constraint
    if c.field == "price":
        return f"{_SYMBOLS[c.op]} ₹{c.values[0]:,}"
    if not c.values:
        return None
    shown = [str(v) for v in c.values]
    if c.op == "contains":
        return "contains " + " or ".join(shown)
    if c.op == "not_contains":
        return "doesn't contain " + " or ".join(shown)
    if c.op == "not_in":
        return ", ".join(f"not {v}" for v in shown)
    if c.field in _MEASURES:
        return f"{_MEASURES[c.field]} " + " or ".join(shown)
    if c.field in ("category", "color"):
        return " or ".join(shown)
    return " or ".join(v.capitalize() for v in shown)


def chips(query: Query) -> tuple[list[str], list[Claim]]:
    """Chips for every constraint in display order, with claims for the numbers in them."""
    texts: list[str] = []
    claims: list[Claim] = []
    ordered = sorted(query.constraints, key=lambda c: _FIELD_ORDER.get(c.field, 6))
    for c in ordered:
        text = _chip(c)
        if text is None:
            continue
        texts.append(text)
        numbers = [v for v in c.values if isinstance(v, int) and not isinstance(v, bool)]
        claims += [constraint_claim(c, v) for v in numbers]
    if query.price_rel == "not_expensive":
        texts.append("Not expensive")
    if query.sort:
        texts.append("Cheapest first" if query.sort == "price_asc" else "Priciest first")
    if "not_flashy" in query.style:
        texts.append("Not flashy")
    texts.append("In stock")
    return texts, claims


def _alternative_label(alt: Alternative) -> tuple[str, list[Claim]]:
    """Name the relaxed constraint, with the shopper's own figure next to the record price."""
    relaxed = alt.relaxed
    if relaxed.field == "price":
        value = relaxed.values[0]
        claims = [constraint_claim(relaxed, value)]
        if relaxed.op in ("lt", "le"):
            return f"Over your ₹{value:,} budget", claims
        return f"Under your ₹{value:,} minimum", claims
    if relaxed.field == "color":
        wanted = " or ".join(str(v) for v in relaxed.values) or _colour_word(relaxed.span)
        got = alt.card.variants[0].get("color")
        if got.state != "known":
            return f"In another colour instead of {wanted}", []
        return f"In {got.value} instead of {wanted}", []
    if relaxed.field == "occasion":
        return "Not tagged for " + " or ".join(str(v) for v in relaxed.values), []
    return f"Without your {relaxed.field} filter", []


def _alternative_lines(
    alternatives: list[Alternative], config: Config
) -> tuple[list[str], list[Claim]]:
    """The intro line, then for each alternative its title and a labelled card line."""
    lines = ["Nothing matched all of that. Closest if you're flexible:"]
    claims: list[Claim] = []
    for alt in alternatives:
        variant = alt.card.variants[0]
        label, label_claims = _alternative_label(alt)
        lines += [_title_line(alt.card, config), f"{label}: {card_line(variant)}"]
        claims += label_claims + variant_claims(variant)
    return lines, claims


def _sold() -> str:
    """The catalog categories as a sentence fragment: \"shirts, trousers, dresses and kurtas\"."""
    names = [c.lower() for c in get_args(Category)]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _plural_noun(query: Query, n: int) -> str:
    """\"kurtas\" or \"kurta\" for the query's category, or \"products\" when it has none."""
    singular, plural = _NOUNS.get(query.category() or "", ("product", "products"))
    return singular if n == 1 else plural


def _count(detail: dict, key: str) -> int:
    """A count from a Gap detail, which may be the number itself or the list it counts."""
    value = detail[key]
    return value if isinstance(value, int) else len(value)


def _budget_claim(query: Query, value: int) -> Claim:
    """The claim for a budget figure, pointing at the price constraint that carries it."""
    for c in query.constraints:
        if c.field == "price" and c.values[:1] == (value,):
            return constraint_claim(c, value)
    return Claim("budget", value, "query.price")


def _gap_line(gap: Gap, query: Query) -> tuple[str, list[Claim]] | None:
    """One sentence for one engine Gap, or None for kinds that are read from the Query.

    Raises ValueError for a kind with no sentence, so a new Gap can't be dropped quietly.
    """
    d = gap.detail
    if gap.kind == "unknown_excluded":
        n = _count(d, "products")
        label = _FIELD_LABELS.get(d["field"], str(d["field"]).replace("_", " "))
        if n == 1:
            text = f"1 {_plural_noun(query, 1)} doesn't list its {label}, so I left it out."
        else:
            text = f"{n} {_plural_noun(query, n)} don't list their {label}, so I left them out."
        return text, [count_claim(n, f"funnel.unknown_excluded.{d['field']}")]
    if gap.kind == "na":
        text = str(d["reason"])[:1].upper() + str(d["reason"])[1:] + "."
        if d["field"] == "size" and d.get("category") == "Trousers":
            text += " Which waist do you need?"
        ref = f"snapshot.applicable[{d.get('category')}][{d['field']}]"
        return text, [Claim("meta", text, ref)]
    if gap.kind == "median_skipped":
        n = _count(d, "n")
        text = f"Only {n} matched, too few to pick out the expensive ones, so I left that out."
        return text, [count_claim(n, "funnel.price_rel_candidates")]
    if gap.kind == "boundary" and d.get("kind") == "nothing_close":
        budget = d["budget"]
        return f"Nothing close to your ₹{budget:,} budget.", [_budget_claim(query, budget)]
    if gap.kind == "no_context":
        return NO_CONTEXT, []
    if gap.kind in ("not_stocked", "unhandled", "degraded"):
        return None  # said from query.unhandled and query.mode
    raise ValueError(f"no sentence for gap kind {gap.kind!r} in a product reply")


def _cutoff_line(query: Query, result: Result) -> tuple[str, list[Claim]] | None:
    """Say what \"not expensive\" came to, using the record price the engine picked."""
    if query.price_rel != "not_expensive" or result.cutoff is None:
        return None
    variants = [v for card in result.cards for v in card.variants]
    claims = [cutoff_claim(result.cutoff, variants)]
    text = f"'Not expensive' here means ₹{result.cutoff:,} or less"
    n = result.funnel.get("price_rel_candidates")
    if n:
        text += f" (the middle price of the {n} matches)"
        claims.append(count_claim(n, "funnel.price_rel_candidates"))
    return text + ".", claims


def _unhandled_line(item: Unhandled, query: Query, result: Result) -> str:
    """A sentence for words we saw but can't filter on, naming stocked near-colours if any."""
    if item.reason == "colour_not_stocked":
        stocked = {
            str(v.get("color").value) for a in result.alternatives for v in a.card.variants
        }
        close = [c for c in item.near if c in stocked]
        text = f"We don't stock {_colour_word(item.span)}."
        if close:
            where = f" in {_plural_noun(query, 2)}" if query.category() else ""
            text += f" Closest{where}: {', '.join(close)}."
        return text
    if item.reason == "category_not_stocked":
        return f"We don't stock {_quote(item.span)}. We sell {_sold()}."
    return f"I can't filter by {_quote(item.span)} yet."


def gap_lines(query: Query, result: Result) -> tuple[list[str], list[Claim]]:
    """Every Gap and every unhandled word as a plain sentence, so nothing is silent.

    These are the same lines that sit in the product reply. `safe_render` takes them so its
    fallback can keep them.
    """
    lines: list[str] = []
    claims: list[Claim] = []
    found = [_cutoff_line(query, result)]
    found += [_gap_line(g, query) for g in result.gaps]
    for entry in found:
        if entry:
            lines.append(entry[0])
            claims += entry[1]
    lines += [_unhandled_line(u, query, result) for u in query.unhandled]
    return lines, claims


def _tail(
    config: Config, mode: str | None, extra: Sequence[str] = ()
) -> tuple[list[str], list[Claim]]:
    """Config notices, caller notices and the degraded-mode line, each backed by a claim."""
    lines = [*config.notices, *extra]
    if mode and mode.startswith("degraded"):
        reason = mode.partition(":")[2] or "unknown"
        lines.append(f"mode: degraded ({reason})")
    return lines, [Claim("meta", line, "notice") for line in lines]


def _dedupe(claims: list[Claim]) -> list[Claim]:
    """Drop repeated claims, keeping the first of each, in order."""
    return list(dict.fromkeys(claims))


def _opener(config: Config, key: str) -> list[str]:
    """The friendly opening line for warm_helpful; brisk_minimal gets none."""
    return [_WARM_OPENERS[key]] if config.persona == "warm_helpful" else []


def render_product(query: Query, result: Result, config: Config) -> tuple[str, list[Claim]]:
    """Render a product search: opener, chips, cards or alternatives, gaps, notices.

    `max_results` cuts the card list after ranking. The cut says so in a line of its own.
    """
    lines = _opener(config, result.status)
    claims: list[Claim] = []
    chip_texts, chip_claims = chips(query)
    if config.show_reasoning:
        lines.append("Searched for: " + " · ".join(chip_texts))
        claims += chip_claims

    if result.status == "results":
        shown = result.cards[: config.max_results]
        total = len(result.cards)
        if config.verbosity == "detailed" or total > len(shown):
            lines.append(f"Showing {len(shown)} of {total} matching products.")
            claims += [count_claim(len(shown), "result.cards.shown")]
            claims += [count_claim(total, "result.cards")]
        for card in shown:
            card_text, card_claims = _card_lines(card, config)
            lines += card_text
            claims += card_claims
    elif result.status == "empty_relaxed":
        alt_text, alt_claims = _alternative_lines(result.alternatives, config)
        lines += alt_text
        claims += alt_claims
    elif result.status == "empty":
        lines.append("Nothing in stock matches all of that.")

    gap_text, gap_claims = gap_lines(query, result)
    tail, tail_claims = _tail(config, query.mode)
    claims += gap_claims + tail_claims
    return "\n".join(lines + gap_text + tail), _dedupe(claims)


def product_tokens(result: Result) -> list[str]:
    """Identifiers that carry digits and are printed as-is: pids, SKUs, labels, titles, brands."""
    cards = [*result.cards, *(a.card for a in result.alternatives)]
    tokens: list[str] = []
    for card in cards:
        tokens += [card.pid, card.title]
        if card.brand:
            tokens.append(card.brand)
        for v in card.variants:
            tokens += [v.sku, option_label(v)]
    return list(dict.fromkeys(tokens))


@cache
def _contact_unit(raw_dir: str) -> HelpUnit:
    """The HC-011 contact unit from the snapshot, so details are never typed into code."""
    return next(u for u in load_snapshot(raw_dir).help if u.article_id == "HC-011")


def _source_line(unit: HelpUnit) -> str:
    """The citation line: title, section, link with anchor, article id, version, date."""
    link = f"{unit.url}#{unit.anchor}" if unit.anchor else unit.url
    parts = [unit.title, unit.section_title, link, unit.article_id, f"v{unit.version}"]
    parts = [p for p in parts if p] + [f"updated {unit.last_updated}"]
    return "Source: " + " · ".join(parts)


def _bundled_source(unit: HelpUnit) -> str | None:
    """Link to the checked-in copy for reviewers, even when the fixture host is down."""
    filename = unit.source_filename
    if not filename or not re.fullmatch(r"HC-[0-9]+_[a-z0-9-]+\.md", filename):
        return None
    base = (
        "https://github.com/pranaybattu/nushop-assistant/blob/"
        "cd0b04cd7ba78a5947f635c4b10c619dfd08c918/data/raw/help_centre/"
    )
    _, separator, section = unit.unit_id.partition("#")
    return f"{base}{unit.source_filename}{separator}{section}"


def render_help(
    outcome: HelpOutcome, config: Config, raw_dir: str | Path = "data/raw"
) -> tuple[str, list[Claim]]:
    """Render a verified help answer, or an abstain that points at the HC-011 contact.

    The section body is printed exactly as it is in the source file. `raw_dir` is read only
    for an abstain, to find the contact details; it defaults to the build step's folder.
    """
    unit = outcome.unit
    if unit is not None and outcome.abstain_reason is None:
        lines = _opener(config, "answer")
        if outcome.support:
            lines += [outcome.support, ""]
        lines += [f"**{unit.section_title or unit.title}**", unit.body, "", _source_line(unit)]
        if outcome.personal_note:
            lines.append(UNSEEN_ORDER)
        claims = help_claims(unit, outcome.support)
        bundled = _bundled_source(unit) if Path(raw_dir) == Path("data/raw") else None
        if bundled:
            lines.append(f"Bundled policy (repo access required): {bundled}")
            claims.append(Claim("meta", bundled, f"{unit.unit_id}.bundled_source"))
        mode = None
    else:
        contact = _contact_unit(str(raw_dir))
        if outcome.abstain_reason == "personal_state":
            lines = [PERSONAL_STATE]
        else:
            lines = [NO_VERIFIED_ANSWER, SUPPORT_LEAD_IN]
        lines = _opener(config, "abstain") + lines + [contact.body, "", _source_line(contact)]
        claims = help_claims(contact, None)
        mode = "degraded:help search needs the AI" if outcome.abstain_reason == "degraded" else None
    tail, tail_claims = _tail(config, mode)
    return "\n".join(lines + tail), _dedupe(claims + tail_claims)


_CLARIFY = {
    "no_referent": (
        "Which item do you mean? I don't keep earlier messages yet, so tell me what you're "
        "looking for, like a shirt or a kurta."
    ),
    "budget_unreadable": "What's your budget?",
    "direction_conflict": (
        "Is that the most you want to pay, or the least? Saying \"under\" or \"over\" "
        "with the amount makes it clear."
    ),
    "value_conflict": "Some of what you asked for contradicts itself. Which did you mean?",
}
_CLARIFY_DEFAULT = "Could you tell me a bit more about what you're looking for?"
_EXAMPLE = "Tell me what you're looking for, for example a navy shirt in L or a cotton kurta."


def render_simple(
    status: str,
    config: Config,
    notices: Sequence[str] = (),
    *,
    reason: str | None = None,
    detail: str | None = None,
) -> tuple[str, list[Claim]]:
    """Fixed replies: greeting, out_of_catalog, clarify (with a reason) and error.

    `detail` is only read for errors, where it names the check that failed.
    """
    claims: list[Claim] = []
    if status == "greeting":
        lines = ["Hi, welcome to NuShop!"] if config.persona == "warm_helpful" else []
        lines.append(_EXAMPLE)
    elif status == "out_of_catalog":
        lines = _opener(config, "abstain")
        lines.append(f"NuShop sells {_sold()}, so I can't help with that one.")
    elif status == "clarify":
        lines = _opener(config, "clarify") + [_CLARIFY.get(reason or "", _CLARIFY_DEFAULT)]
    else:
        lines = _opener(config, "abstain")
        lines.append("Something went wrong on my side, so I couldn't answer that.")
        if detail:
            lines.append(detail)
            claims.append(Claim("meta", detail, "error.detail"))
    tail, tail_claims = _tail(config, None, notices)
    claims += tail_claims
    return "\n".join(lines + tail), _dedupe(claims)

"""The Span ledger: turns an untrusted Parse into a Query that code fully owns.

Whatever produced the Parse (the rules parser or a language model), its mentions
are only words. Here every word is checked against the message, looked up in the
policy tables, and either becomes a Constraint, lands in `unhandled`, or is noted
as exempt. Negation is read from the message itself, so "not maroon" can never
turn into a maroon search, and a budget that cannot be read stops the search.
"""

from __future__ import annotations

import re
from typing import Literal, cast

from nushop.numerals import find_amounts, is_count_or_ordinal
from nushop.policy import (
    FOLLOW_UP_RE,
    PRICE_CUE_RE,
    map_category,
    map_color,
    map_size,
    normalise_apostrophes,
    price_constraints,
)
from nushop.types import Constraint, Mention, Op, Parse, Query, Snapshot, Unhandled
from nushop.understand.rules_ir import (
    FILTER_FIELDS,
    NOT_EXPENSIVE_RE,
    NOT_FLASHY_RE,
    SORT_ASC_RE,
    SORT_DESC_RE,
    negation_start,
    resolve_field,
    vocab_terms,
    word_matches,
)

CLARIFY_REASONS = ("no_referent", "budget_unreadable", "direction_conflict", "value_conflict")


def _mode(parse: Parse, degraded_reason: str | None) -> str:
    """Name how the Parse was made: its source, or "degraded:<reason>" for a rules fallback."""
    if parse.source == "rules" and degraded_reason:
        return f"degraded:{degraded_reason}"
    return parse.source


def _find(msg: str, span: str) -> tuple[int, int] | None:
    """Return where ``span`` first appears in the message, ignoring case, or None."""
    found = re.search(re.escape(span), msg, re.IGNORECASE) if span else None
    return (found.start(), found.end()) if found else None


def _joined_span(msg: str, spans: list[str]) -> str:
    """One message slice covering all of ``spans``, so a merged constraint keeps a real span."""
    places = [p for p in (_find(msg, s) for s in spans) if p]
    if len(set(spans)) == 1 or not places:
        return spans[0]
    return msg[min(s for s, _ in places) : max(e for _, e in places)]


def _clarify(q: Query, reason: str) -> None:
    """Switch to the clarify route. The first reason given is the one kept."""
    q.route = "clarify"
    if q.clarify_reason is None:
        q.clarify_reason = reason


def _add(q: Query, constraint: Constraint) -> None:
    """Add a constraint unless an identical one exists; a repeat is noted once."""
    key = (constraint.field, constraint.op, constraint.values)
    if not any((c.field, c.op, c.values) == key for c in q.constraints):
        q.constraints.append(constraint)
        return
    note = f"duplicate {constraint.field} {constraint.op} {list(constraint.values)}"
    if note not in q.notes:
        q.notes.append(note)


def _polarity(msg: str, m: Mention) -> tuple[str, str]:
    """Decide include or exclude from the message, not the Parse. Returns (polarity, span).

    Every place the word appears is checked. All inside a negation phrase means exclude;
    some inside and some outside means the shopper contradicted themselves ("conflict").
    With no place found, the Parse's own flag is all we have.
    """
    starts = [(negation_start(msg, h.start()), h) for h in word_matches(msg, m.raw)]
    said_no = [(s, h) for s, h in starts if s is not None]
    said_yes = [h for s, h in starts if s is None]
    if said_no and said_yes:
        return "conflict", m.span
    if said_no:
        start, hit = said_no[0]
        return "exclude", msg[start : hit.end()]
    return ("exclude" if m.negated else "include"), m.span


def _admit(msg: str, mentions: list[Mention], q: Query) -> list[Mention]:
    """Keep the mentions whose span really is in the message; note each one dropped."""
    kept = []
    for m in mentions:
        if _find(msg, m.span):
            kept.append(m)
        else:
            q.notes.append(f"dropped {m.kind} '{m.raw}': span '{m.span}' is not in the message")
    return kept


def _is_negated_at(msg: str, span: str) -> bool:
    """True when a negation phrase sits right before this span in the message."""
    place = _find(msg, span)
    return place is not None and negation_start(msg, place[0]) is not None


def _split_polarity(
    msg: str, mentions: list[Mention], q: Query
) -> tuple[list[Mention], list[tuple[Mention, str]]]:
    """Sort word mentions into includes and excludes; a contradiction asks the shopper."""
    includes: list[Mention] = []
    excludes: list[tuple[Mention, str]] = []
    for m in mentions:
        polarity, span = _polarity(msg, m)
        if polarity == "conflict":
            _clarify(q, "value_conflict")
            note = f"'{m.raw}' is both asked for and ruled out"
            if note not in q.notes:
                q.notes.append(note)
        elif polarity == "exclude":
            if not m.negated:
                q.notes.append(f"negation guard: '{m.raw}' is excluded, not included")
            excludes.append((m, span))
        else:
            includes.append(m)
    return includes, excludes


def _map_category(mentions: list[Mention], q: Query) -> bool:
    """Turn category mentions into one constraint; True if an unstocked item was named."""
    found: list[tuple[str, str]] = []
    not_stocked = False
    for m in (m for m in mentions if m.kind == "category"):
        kind, value = map_category(m.raw)
        if kind == "match" and value:
            found.append((value, m.span))
        elif kind == "not_stocked":
            not_stocked = True
            q.unhandled.append(Unhandled(m.span, "category_not_stocked"))
        else:
            q.unhandled.append(Unhandled(m.span, "no_filter"))
    names = list(dict.fromkeys(v for v, _ in found))
    if len(names) > 1:
        _clarify(q, "value_conflict")
        q.notes.append(f"more than one category asked for: {', '.join(names)}")
    elif names:
        _add(q, Constraint("category", "in", (names[0],), found[0][1]))
    return not_stocked


def _map_colors(msg: str, mentions: list[Mention], q: Query) -> None:
    """Turn colour mentions into include and exclude constraints, with the near-colour flow."""
    includes, excludes = _split_polarity(msg, [m for m in mentions if m.kind == "color"], q)
    wanted: set[str] = set()
    spans: list[str] = []
    near: list[Mention] = []
    for m in includes:
        kind, values = map_color(m.raw)
        if kind == "match" and values:
            wanted |= values
            spans.append(m.span)
        elif kind == "near" and values:
            near.append(m)
            q.unhandled.append(Unhandled(m.span, "colour_not_stocked", tuple(sorted(values))))
        else:
            q.unhandled.append(Unhandled(m.span, "no_filter"))
    if wanted:
        _add(q, Constraint("color", "in", tuple(sorted(wanted)), _joined_span(msg, spans)))
    elif near:
        # Matches nothing on purpose: the engine then offers the near colour as a named alternative.
        _add(q, Constraint("color", "in", (), _joined_span(msg, [m.span for m in near])))

    ruled_out: set[str] = set()
    for m, span in excludes:
        kind, values = map_color(m.raw)
        if kind == "match" and values:
            ruled_out |= values
            _add(q, Constraint("color", "not_in", tuple(sorted(values)), span))
        elif kind == "near":
            q.notes.append(f"'{span}' excludes nothing: we don't stock {m.raw}")
        else:
            q.unhandled.append(Unhandled(span, "no_filter"))
    if wanted and not wanted - ruled_out:
        _clarify(q, "value_conflict")
        q.notes.append("every colour asked for is also ruled out")


def _map_sizes(msg: str, mentions: list[Mention], q: Query, snapshot: Snapshot) -> None:
    """Turn all size mentions into one "in" constraint."""
    includes, excludes = _split_polarity(msg, [m for m in mentions if m.kind == "size"], q)
    for _, span in excludes:
        q.unhandled.append(Unhandled(span, "no_filter"))
        q.notes.append("sizes can't be excluded, so the exclusion was not applied")
    sizes: list[str] = []
    spans: list[str] = []
    for m in includes:
        size = map_size(m.raw)
        if size is None:
            q.unhandled.append(Unhandled(m.span, "no_filter"))
        elif size in sizes:
            note = f"duplicate size {size}"
            if note not in q.notes:
                q.notes.append(note)
        else:
            sizes.append(size)
            spans.append(m.span)
    if sizes:
        order = snapshot.vocab.get("size", [])
        sizes.sort(key=lambda s: order.index(s) if s in order else len(order))
        _add(q, Constraint("size", "in", tuple(sizes), _joined_span(msg, spans)))


def _map_measures(msg: str, mentions: list[Mention], q: Query, kind: str) -> None:
    """Turn waist or inseam mentions into one "in" constraint of ints."""
    values: list[int] = []
    spans: list[str] = []
    for m in (m for m in mentions if m.kind == kind):
        digits = re.search(r"\d+", m.raw)
        if m.negated or _is_negated_at(msg, m.span) or not digits or int(digits.group()) <= 0:
            q.unhandled.append(Unhandled(m.span, "no_filter"))
            continue
        number = int(digits.group())
        if kind == "waist" and m.span.strip() == m.raw.strip():
            q.notes.append(f"read {number} as waist")
        if number not in values:
            values.append(number)
            spans.append(m.span)
    if values:
        _add(q, Constraint(kind, "in", tuple(sorted(values)), _joined_span(msg, spans)))


def _map_attributes(msg: str, mentions: list[Mention], q: Query, snapshot: Snapshot) -> None:
    """Turn attribute mentions into in / not_in (material: contains / not_contains)."""
    category = q.category()
    resolved: list[tuple[str, Mention]] = []
    for m in (m for m in mentions if m.kind == "attribute"):
        raw = m.raw.strip().lower()
        field = resolve_field(raw, category, snapshot)
        if field is None and m.field in FILTER_FIELDS and raw in vocab_terms(snapshot, m.field):
            field = m.field
        if field is None:
            q.unhandled.append(Unhandled(m.span, "no_filter"))
        else:
            resolved.append((field, Mention(m.kind, raw, m.span, m.negated, field)))
    includes, excludes = _split_polarity(msg, [m for _, m in resolved], q)
    fields = dict.fromkeys(f for f, _ in resolved)
    for field in fields:
        contains = field == "material"
        wanted = [m for m in includes if m.field == field]
        ruled = [(m, s) for m, s in excludes if m.field == field]
        in_values = tuple(dict.fromkeys(m.raw for m in wanted))
        out_values = tuple(dict.fromkeys(m.raw for m, _ in ruled))
        if in_values:
            op: Op = "contains" if contains else "in"
            _add(q, Constraint(field, op, in_values, _joined_span(msg, [m.span for m in wanted])))
        if out_values:
            op = "not_contains" if contains else "not_in"
            _add(q, Constraint(field, op, out_values, _joined_span(msg, [s for _, s in ruled])))
        if in_values and not set(in_values) - set(out_values):
            _clarify(q, "value_conflict")
            q.notes.append(f"every {field} asked for is also ruled out")


def _map_occasions(msg: str, mentions: list[Mention], q: Query, snapshot: Snapshot) -> None:
    """Turn occasion mentions into one "in" constraint; "not for X" can't be filtered."""
    includes, excludes = _split_polarity(msg, [m for m in mentions if m.kind == "occasion"], q)
    for _, span in excludes:
        q.unhandled.append(Unhandled(span, "no_filter"))
    known = vocab_terms(snapshot, "occasion")
    values: list[str] = []
    spans: list[str] = []
    for m in includes:
        raw = m.raw.strip().lower()
        if raw not in known:
            q.unhandled.append(Unhandled(m.span, "no_filter"))
        elif raw not in values:
            values.append(raw)
            spans.append(m.span)
    if values:
        _add(q, Constraint("occasion", "in", tuple(values), _joined_span(msg, spans)))


def _map_prices(mentions: list[Mention], q: Query) -> None:
    """Turn price mentions into one constraint per bound, or ask the shopper."""
    for m in (m for m in mentions if m.kind == "price"):
        result = price_constraints(m.span, m.bound)
        if isinstance(result, str):
            reason = result.removeprefix("clarify:")
            _clarify(q, reason)
            q.notes.append(f"could not read the budget in '{m.span}' ({reason})")
            continue
        for op, value in result:
            _add(q, Constraint("price", cast(Op, op), (value,), m.span))


def _map_extras(mentions: list[Mention], q: Query) -> None:
    """Fill sort, price_rel and style; anything else is unhandled and said so."""
    for m in mentions:
        text = f"{m.raw} {m.span}".replace("_", " ")
        if m.kind == "sort":
            asc, desc = SORT_ASC_RE.search(text), SORT_DESC_RE.search(text)
            if m.raw == "price_asc" or (asc and not desc):
                value = "price_asc"
            elif m.raw == "price_desc" or (desc and not asc):
                value = "price_desc"
            else:
                q.unhandled.append(Unhandled(m.span, "no_filter"))
                continue
            if q.sort not in (None, value):
                _clarify(q, "value_conflict")
                q.notes.append("asked for both cheapest and most expensive first")
            q.sort = cast(Literal["price_asc", "price_desc"], value)
        elif m.kind == "price_rel":
            if m.raw == "not_expensive" or NOT_EXPENSIVE_RE.search(text):
                q.price_rel = "not_expensive"
            else:
                q.unhandled.append(Unhandled(m.span, "no_filter"))
        elif m.kind == "style":
            if m.raw == "not_flashy" or NOT_FLASHY_RE.search(text):
                if "not_flashy" not in q.style:
                    q.style.append("not_flashy")
            else:
                q.unhandled.append(Unhandled(m.span, "no_filter"))


def _budget_tripwire(msg: str, mentions: list[Mention], q: Query) -> None:
    """Ask for the budget when a money-like number was never used.

    An amount that is a count, ordinal or measure is ignored. With a price cue word in
    the message an unused amount means we lost the budget, so we clarify; without one
    it is only noted as exempt.
    """
    used = [
        (h.start(), h.end())
        for m in mentions
        for h in re.finditer(re.escape(m.span), msg, re.IGNORECASE)
    ]
    has_cue = PRICE_CUE_RE.search(msg) is not None
    for amount in find_amounts(msg):
        if is_count_or_ordinal(amount.span, msg, amount.start):
            continue
        if any(s <= amount.start and amount.end <= e for s, e in used):
            continue
        if has_cue:
            _clarify(q, "budget_unreadable")
            q.notes.append(f"unused amount '{amount.span}' next to a price word")
        else:
            q.notes.append(f"exempt: amount '{amount.span}' has no price word")


def build_query(
    message: str, parse: Parse, snapshot: Snapshot, degraded_reason: str | None = None
) -> Query:
    """Check a Parse against the message and build the Query the engine will run.

    Only product parses are mapped; other routes are copied through. ``degraded_reason``
    is passed by a caller that fell back to the rules parser because the model failed.
    """
    msg = normalise_apostrophes(message)
    q = Query(route=parse.route, help=parse.help, mode=_mode(parse, degraded_reason))
    if FOLLOW_UP_RE.match(msg.lstrip()):
        q.notes.append("no_context")
    if parse.route == "clarify":
        q.clarify_reason = parse.error if parse.error in CLARIFY_REASONS else "no_referent"
    if parse.route != "product":
        return q

    mentions = _admit(msg, parse.mentions, q)
    not_stocked = _map_category(mentions, q)
    _map_colors(msg, mentions, q)
    _map_sizes(msg, mentions, q, snapshot)
    _map_measures(msg, mentions, q, "waist")
    _map_measures(msg, mentions, q, "inseam")
    _map_attributes(msg, mentions, q, snapshot)
    _map_occasions(msg, mentions, q, snapshot)
    _map_prices(mentions, q)
    _map_extras(mentions, q)
    _budget_tripwire(msg, mentions, q)

    if not_stocked and q.category() is None and q.clarify_reason != "value_conflict":
        q.route = "out_of_catalog"
        q.clarify_reason = None
    return q

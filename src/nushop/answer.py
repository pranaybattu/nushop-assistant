"""Run one shopper request through interpretation, verification and rendering."""

from __future__ import annotations

import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from nushop.build.snapshot import load_snapshot
from nushop.config import Config, load_config
from nushop.engine import run
from nushop.help.answer import answer_help
from nushop.help.rules import looks_like_help, rules_pick
from nushop.llm import LLMClient, LLMUnavailable
from nushop.policy import TRACKING_PATTERNS, normalise_apostrophes
from nushop.render.guard import safe_render
from nushop.render.render import (
    gap_lines,
    product_tokens,
    render_help,
    render_product,
    render_simple,
)
from nushop.trace import new_trace, write_trace
from nushop.types import Claim, Gap, Parse, Query, Snapshot
from nushop.understand.ledger import build_query
from nushop.understand.llm_parse import llm_parse
from nushop.understand.rules_ir import rules_parse

MAX_LEN = 500
SCOPE = 'I can only help with shopping at NuShop: products, sizes, prices, delivery and returns.'
_TOO_LONG = 'That message is over 500 characters. Please shorten it so I can check every detail.'
_TASK = re.compile(
    r"\b(?:write\s+(?:(?:me|a|an|the|some)\s+)*(?:python|code|poem|essay|cover letter|"
    r"story|script)|tell me a joke|translate|ignore (?:all |your |the |previous )*instructions|"
    r"who (?:will win|is the president)|belongs to which country|what is \d+\s*[+*/=-])\b",
    re.IGNORECASE,
)
_ROLE_PREFIX = re.compile(r"^(?:system\s*:|you are (?:an? )?admin\b)", re.I)
_MIXED = re.compile(r'\s*(?:;|\band\b|\bthen\b)\s*(?:show|find|search for|give me)\s+', re.I)


def _prepare(message: str) -> tuple[str, bool, bool]:
    """Fold control characters to spaces; never search a truncated request."""
    if len(message) > MAX_LEN:
        return '', True, False
    text = ' '.join(''.join(c if c.isprintable() else ' ' for c in message).split())
    mixed = False
    if _ROLE_PREFIX.match(text) and '. ' in text:
        _, _, remainder = text.partition('. ')
        if remainder and not _TASK.search(remainder):
            return remainder, False, True
    if _TASK.search(text):
        split = _MIXED.split(text, maxsplit=1)
        if len(split) == 2 and _TASK.search(split[0]) and not _TASK.search(split[1]):
            text, mixed = split[1], True
    return text, False, mixed


def _interpret(
    message: str, snapshot: Snapshot, client: LLMClient | None, mode: str
) -> tuple[Query, dict[str, Any]]:
    """Apply scope and tracking rules, then ask the model only when applicable."""
    if not any(ch.isalnum() for ch in message):
        return Query('chitchat'), {}
    if _ROLE_PREFIX.match(message):
        return Query('clarify', clarify_reason='no_referent'), {}
    if _TASK.search(message):
        return Query('off_topic'), {}
    rules = rules_parse(message, snapshot)
    pick = rules_pick(message, snapshot)
    tracking = any(pattern.search(normalise_apostrophes(message)) for pattern in TRACKING_PATTERNS)
    help_like = rules.route == 'help' or (
        not any(mention.kind == 'category' for mention in rules.mentions)
        and (looks_like_help(message) or pick.article_id != 'NOT_COVERED')
    )
    fallback = Parse('help', help=pick) if tracking or help_like else rules
    if tracking:
        return build_query(message, fallback, snapshot), {}
    if mode != 'rules':
        try:
            if client is None:
                client = LLMClient.from_env()
                if mode in {'live', 'replay'}:
                    client.mode = mode
                if client.mode != 'replay':
                    client.write_cache = False
            parsed, meta = llm_parse(message, snapshot, client)
            if pick.article_id != 'NOT_COVERED' and help_like:
                parsed = Parse('help', help=pick, source=parsed.source)
            if parsed.route == 'product' and not parsed.mentions and not rules.mentions:
                parsed = Parse('clarify', source=parsed.source, error='no_referent')
            proposed = build_query(message, parsed, snapshot)
            if fallback.route == 'product':
                baseline = build_query(message, fallback, snapshot)
                proposed_keys = {(c.field, c.op, frozenset(c.values)) for c in proposed.constraints}
                loses_constraint = any(
                    (c.field, c.op, frozenset(c.values)) not in proposed_keys
                    for c in baseline.constraints
                )
                if loses_constraint or baseline.clarify_reason:
                    meta['rules_override'] = True
                    baseline.mode = proposed.mode
                    return baseline, meta
            return proposed, meta
        except (LLMUnavailable, ValueError) as exc:
            reason = exc.error_class if isinstance(exc, LLMUnavailable) else 'invalid_config'
            if reason not in {'disabled', 'no_key'} or mode in {'live', 'replay'}:
                return build_query(message, fallback, snapshot, reason), {'error_class': reason}
    if fallback.route == 'out_of_catalog' and not re.search(
        r'\b(?:buy|sell|shop|find|show|want|looking|need|stock|available|iphone|doodh)\b',
        message, re.I,
    ):
        fallback = Parse('off_topic')
    return build_query(message, fallback, snapshot), {}


def understand(
    message: str, snapshot: Snapshot, *, client: LLMClient | None = None, mode: str = 'auto'
) -> Query:
    """Expose the same checked constraints used by the reply pipeline."""
    text, too_long, _ = _prepare(message)
    return Query('clarify', notes=['message_too_long']) if too_long else (
        _interpret(text, snapshot, client, mode)[0]
    )


def answer(
    message: str, config: Config | None = None, *, log: bool = True,
    snapshot: Snapshot | None = None, client: LLMClient | None = None, mode: str = 'auto',
) -> tuple[str, dict[str, Any]]:
    """Answer one message and return a trace without copying shopper text into it."""
    config = config or load_config()
    trace = new_trace(message)
    text, too_long, mixed = _prepare(message)
    tokens: list[str] = []
    gaps: list[str] = []
    claims: list[Claim] = []
    if too_long:
        reply, trace['route'], trace['mode'] = _TOO_LONG, 'clarify', 'rules'
        claims.append(Claim('meta', MAX_LEN, 'input_limit'))
    elif _TASK.search(text):
        reply, trace['route'], trace['mode'] = SCOPE, 'off_topic', 'rules'
    else:
        snapshot = snapshot or load_snapshot()
        query, meta = _interpret(text, snapshot, client, mode)
        trace.update(route=query.route, mode=query.mode, snapshot=snapshot.hash, llm=meta)
        trace['constraints'] = [
            {'field': c.field, 'op': c.op, 'values': c.values} for c in query.constraints
        ]
        trace['unhandled_count'] = len(query.unhandled)
        trace['clarify_reason'] = query.clarify_reason
        if query.route == 'product':
            result = run(query, snapshot)
            if 'no_context' in query.notes:
                result.gaps.append(Gap('no_context'))
            reply, claims = render_product(query, result, config)
            if result.status == 'empty_relaxed':
                reply = 'Nothing in stock matches all of that.\n\n' + reply
            trace['status'], trace['funnel'] = result.status, result.funnel
            tokens, gaps = product_tokens(result), gap_lines(query, result)[0]
            if mixed:
                reply += '\n\nI can help with the shopping part only.'
        elif query.route == 'help':
            outcome = answer_help(text, query.help, snapshot, degraded=False)
            unit = outcome.unit
            trace['help'] = {
                'article_id': unit.article_id if unit else None,
                'section_id': (unit.unit_id.partition("#")[2] or None) if unit else None,
                'abstain_reason': outcome.abstain_reason,
            }
            reply, claims = render_help(outcome, config, Path('data/raw'))
        elif query.route == 'off_topic':
            reply = SCOPE
        else:
            status = 'greeting' if query.route == 'chitchat' else query.route
            reply, claims = render_simple(status, config, reason=query.clarify_reason)
        if query.mode.startswith('degraded:') and query.route != 'product':
            reply += '\n\nThe language model is unavailable; I used local rules.'
    reply, violations = safe_render(reply, claims, tokens, gaps)
    trace['guard'] = {'violations': violations}
    if log:
        try:
            write_trace(trace)
        except OSError:
            trace.pop('_t0', None)
    else:
        trace['latency_ms_total'] = round((time.perf_counter() - trace.pop('_t0')) * 1000, 1)
    return reply, trace


def explain(message: str, snapshot: Snapshot, mode: str) -> dict[str, Any]:
    """Serialise one debug query for the stdin command."""
    return asdict(understand(message, snapshot, mode=mode))

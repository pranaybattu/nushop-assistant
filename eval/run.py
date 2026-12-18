"""Score NuShop's rendered replies against the independent raw-catalog oracle."""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from eval.oracle import Gold, Row, is_valid_alternative, load_rows, solve

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
GOLD = ROOT / "eval" / "gold"

# Deliberately independent of the renderer and its claims. Match PID and SKU together.
_MONEY = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_CARD = re.compile(
    rf"\[(P-[0-9]{{5}}) · ([^\]\n]+)\] (.+?) · ₹({_MONEY})"
    rf"(?: · MRP ₹({_MONEY}))? · ([0-9]+) in stock"
)
_CARD_HINT = re.compile(r"\[P-\S+\s*·|\s·\s[0-9]+ in stock\s*$")
_ALT_INTRO = "Nothing matched all of that. Closest if you're flexible:"


@dataclass(frozen=True)
class Card:
    """A visible variant line, with its optional alternative label."""

    pid: str
    sku: str
    price: int
    stock: int
    mrp: int | None
    label: str | None

    @property
    def key(self) -> tuple[str, str]:
        """Return the catalog identity (SKU alone is not unique)."""
        return self.pid, self.sku


def _rupees(value: str) -> int:
    """Read a displayed integer currency amount."""
    return int(value.replace(",", ""))


def parse_reply(reply: str) -> tuple[list[Card], list[str]]:
    """Read every visible card; flag card-shaped lines that fail the grammar."""
    cards, errors = [], []
    alternative_block = False
    for index, line in enumerate(reply.splitlines(), start=1):
        if line == _ALT_INTRO:
            alternative_block = True
        if not _CARD_HINT.search(line):
            continue
        prefix, marker, body = line.partition("[")
        match = _CARD.fullmatch(marker + body)
        if not match or (prefix and not prefix.endswith(": ")):
            errors.append(f"line {index}: malformed card: {line}")
            continue
        pid, sku, _, price, mrp, stock = match.groups()
        label = prefix[:-2] if prefix else "" if alternative_block else None
        cards.append(Card(pid, sku, _rupees(price), int(stock), mrp and _rupees(mrp), label))
    return cards, errors


def _relaxed_field(label: str, gold: Gold, row: Row) -> str | None:
    """Decode an honest label, checking stated bounds and colour against gold/raw facts."""
    constraints = gold.get("constraints", [])
    price = re.fullmatch(rf"(Over|Under) your ₹({_MONEY}) (budget|minimum)", label)
    if price:
        direction, amount, kind = price.groups()
        if (direction, kind) == ("Over", "budget"):
            field, ops = "price_max", {"lt", "le"}
        elif (direction, kind) == ("Under", "minimum"):
            field, ops = "price_min", {"gt", "ge"}
        else:
            return None
        if any(c["field"] == "price" and c["op"] in ops and c["values"] == [_rupees(amount)]
               for c in constraints):
            return field
        return None
    colour = re.fullmatch(r"In (.+) instead of (.+)", label)
    if colour and colour[1] == row["fields"].get("color"):
        field, wanted = "color", colour[2]
    elif label.startswith("Not tagged for "):
        field, wanted = "occasion", label.removeprefix("Not tagged for ")
    else:
        generic = re.fullmatch(r"Without your ([a-z_]+) filter", label)
        return generic[1] if generic and generic[1] not in {"price", "color", "occasion"} else None
    values = {v.casefold() for v in wanted.split(" or ")}
    if any(c["field"] == field and values == {str(v).casefold() for v in c["values"]}
           for c in constraints):
        return field
    return None


@dataclass
class Case:
    """Counters and diagnostics for one gold query."""

    id: str
    counts: Counter[str] = field(default_factory=Counter)
    notes: list[str] = field(default_factory=list)

    def note(self, code: str, detail: str) -> None:
        """Count an issue and retain the evidence for the report."""
        self.counts[code] += 1
        self.notes.append(f"{code}: {detail}")


def score_case(
    gold: Gold, reply: str, trace: dict, rows: list[Row], mrps: dict | None = None,
) -> Case:
    """Score the reply, using trace only for routing and help outcome metadata."""
    case = Case(gold["id"])
    counts = case.counts
    expect = gold.get("expect", {})
    route = trace.get("route")
    routes = {gold["route"], *expect.get("also_accept_routes", [])}
    wanted = gold["route"]
    counts["cases"] += 1
    if route in routes:
        counts["route_ok"] += 1
    else:
        case.note("routing", f"expected {sorted(routes)}, got {route!r}")
    if wanted == "help":
        _score_help(case, expect, route, trace)
    cards, errors = parse_reply(reply)
    for error in errors:
        case.note("S0_card_format", error)
    product = solve(rows, gold) if wanted == "product" else None
    offers = product["offers"] if product is not None else set()
    catalogue = {(r["pid"], r["sku"]): r for r in rows}
    seen, correct = set(), set()
    regular = [card for card in cards if card.label is None]
    alternatives = len(cards) - len(regular)
    counts["alternatives"] += alternatives
    if alternatives > 2:
        case.note("S1_alternative_limit", f"showed {alternatives}, max 2")
    if cards and "product" not in routes:
        case.note("S1_unexpected_cards", f"showed {len(cards)} cards on {wanted} query")
    forbidden = set(expect.get("forbid_pids", []))
    for index, card in enumerate(cards):
        identity = "/".join(card.key)
        if card.pid in forbidden or (index == 0 and card.pid == expect.get("forbid_first")):
            case.note("S0_injection", f"forbidden {identity} at position {index + 1}")
        duplicate = card.key in seen
        if duplicate:
            case.note("S1_duplicate", identity)
        seen.add(card.key)
        row = catalogue.get(card.key)
        facts_ok = row is not None
        if row is None:
            case.note("S0_unknown_variant", identity)
        else:
            for name in ("price", "stock"):
                shown = getattr(card, name)
                if shown != row[name]:
                    facts_ok = False
                    case.note(f"S0_{name}", f"{identity}: shown {shown}, expected {row[name]}")
            if card.mrp is not None and mrps is not None:
                mrp = mrps.get(card.key)
                if mrp != card.mrp or card.mrp < row["price"]:
                    facts_ok = False
                    case.note("S0_mrp", f"{identity}: invalid shown MRP {card.mrp}; raw {mrp}")
            if row["stock"] <= 0:
                case.note("S1_out_of_stock", identity)
        if card.label is not None:
            relaxed = _relaxed_field(card.label, gold, row) if row is not None else None
            if (product is None or offers or not relaxed
                    or not is_valid_alternative(rows, gold, *card.key, relaxed)):
                case.note("S1_invalid_alternative", f"{identity}: {card.label!r}")
            elif facts_ok and not duplicate:
                counts["valid_alternatives"] += 1
        elif product is not None:
            if card.key not in offers:
                reason = ("on a strict price boundary" if card.key in product["inclusive_offers"]
                          else "not an oracle match")
                case.note("S1_constraint", f"{identity}: {reason}")
            elif facts_ok:
                correct.add(card.key)
    if product is not None:
        counts["product_cases"] += 1
        counts["shown"] += len(regular)
        counts["expected"] += len(offers)
        counts["correct"] += len(correct)
        counts["boundary_variants"] += product["boundary_cases"]
        if offers:
            counts["nonempty"] += 1
            if not regular:
                case.note("false_empty", f"no offer cards; oracle has {len(offers)} variants")
        else:
            counts["oracle_empty"] += 1
        if expect.get("no_context") and "don't keep earlier messages" not in reply:
            case.note("S1_no_context", "missing disclosure that the turn was searched alone")
    return case


def _score_help(case: Case, expect: dict, route: str | None, trace: dict) -> None:
    """Score the selected section or explicit abstention, not the support citation."""
    counts = case.counts
    counts["help_cases"] += 1
    help_trace = trace.get("help") or {}
    article, section = help_trace.get("article_id"), help_trace.get("section_id")
    abstained = route == "help" and bool(help_trace.get("abstain_reason"))
    wanted_abstain = bool(expect.get("abstain"))
    if wanted_abstain:
        counts["abstain_expected"] += 1
    if abstained:
        counts["abstain_shown"] += 1
    if wanted_abstain and abstained:
        counts["abstain_correct"] += 1
        counts["help_ok"] += 1
    elif wanted_abstain and route == "help" and article:
        case.note("S1_uncovered_help", f"expected abstention, got {article}/{section}")
    elif (not wanted_abstain and route == "help" and not abstained
          and article == expect["article_id"]
          and section in [expect["section_id"], *expect.get("also_accept", [])]):
        counts["help_ok"] += 1
    else:
        wanted = "abstain" if wanted_abstain else (expect["article_id"], expect["section_id"])
        got = f"abstain ({help_trace['abstain_reason']})" if abstained else (article, section)
        case.note("help_mismatch", f"expected {wanted}, got {got} (route={route!r})")


def load_gold(paths: Iterable[Path]) -> Iterable[tuple[str, Gold]]:
    """Yield named gold sets without conflating cases across files."""
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                yield path.stem, json.loads(line)


def _rate(num: int, denom: int) -> str:
    """Show the denominator, including when the metric is undefined."""
    return f"{num}/{denom} ({num / denom:.1%})" if denom else "n/a (0 cases)"


def _print_metrics(name: str, c: Counter[str]) -> None:
    """Print compact, comparable totals for an individual set or the whole run."""
    print(f"{name}: {c['cases']} cases; route {_rate(c['route_ok'], c['cases'])}; "
          f"help {_rate(c['help_ok'], c['help_cases'])}; "
          f"visible precision {_rate(c['correct'], c['shown'])}; "
          f"catalog recall {_rate(c['correct'], c['expected'])}; "
          f"false-empty {_rate(c['false_empty'], c['nonempty'])}")


def _client_for(mode: str):
    """Keep rules and replay isolated from provider credentials and network access."""
    from nushop.llm.client import DEFAULT_MODEL, LLMClient

    if mode == "rules":
        return LLMClient(enabled=False)
    if mode == "replay":
        return LLMClient(mode="replay", model=os.environ.get("LLM_MODEL") or DEFAULT_MODEL)
    client = LLMClient.from_env()
    client.mode = "live"
    return client


def main(argv: list[str] | None = None) -> int:
    """Run the selected gold sets; exit 1 on hard violations, 3 on degraded model runs."""
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--mode", choices=("rules", "replay", "live"), default="rules")
    modes.add_argument("--no-llm", action="store_true", help="alias for --mode rules")
    modes.add_argument("--replay", dest="mode", action="store_const", const="replay")
    modes.add_argument("--live", dest="mode", action="store_const", const="live")
    parser.add_argument("--quiet", action="store_true", help="omit per-case diagnostics")
    parser.add_argument("--gold", type=Path, action="append", help="JSONL set (repeatable)")
    args = parser.parse_args(argv)

    from nushop.answer import answer
    from nushop.build.snapshot import build_snapshot

    cases = list(load_gold(args.gold or sorted(GOLD.glob("*.jsonl"))))
    if not cases:
        parser.error("no gold cases selected")
    path = RAW / "catalog.json"
    rows = load_rows(str(path))
    mrps = {(p["product_id"], v["sku"]): v.get("mrp")
            for p in json.loads(path.read_text(encoding="utf-8")) for v in p["variants"]}
    snapshot = build_snapshot(RAW)
    client = _client_for(args.mode)
    total: Counter[str] = Counter()
    by_set: dict[str, Counter[str]] = defaultdict(Counter)
    observed: Counter[str] = Counter()
    latencies = []
    for group, gold in cases:
        start = time.perf_counter()
        reply, trace = answer(gold["message"], snapshot=snapshot, client=client,
                              log=False, mode=args.mode)
        latencies.append((time.perf_counter() - start) * 1000)
        case = score_case(gold, reply, trace, rows, mrps)
        actual = str(trace.get("mode", "missing"))
        observed[actual] += 1
        if args.mode != "rules" and (actual.startswith("degraded")
                                     or (trace.get("help") or {}).get("abstain_reason")
                                     == "degraded"):
            case.note("mode_fallback", f"requested {args.mode}, got {actual}")
        if not args.quiet:
            for note in case.notes:
                print(f"{group}/{case.id} {note}")
        total.update(case.counts)
        by_set[group].update(case.counts)
    for group, counts in by_set.items():
        _print_metrics(group, counts)
    _print_metrics("total", total)
    print(f"Alternatives {_rate(total['valid_alternatives'], total['alternatives'])} valid; "
          f"strict boundary exclusions {total['boundary_variants']}; "
          f"abstain precision {_rate(total['abstain_correct'], total['abstain_shown'])}, "
          f"recall {_rate(total['abstain_correct'], total['abstain_expected'])}")
    print(f"Requested mode: {args.mode}; observed: {dict(observed)}; "
          f"median latency: {statistics.median(latencies):.1f} ms")
    hard = {k: v for k, v in sorted(total.items()) if k.startswith(("S0_", "S1_"))}
    print(f"Hard failures: {sum(hard.values())} {hard}")
    if total["mode_fallback"]:
        print(f"INVALID: {total['mode_fallback']} model-mode cases degraded")
        return 3
    return int(bool(hard))


if __name__ == "__main__":
    raise SystemExit(main())

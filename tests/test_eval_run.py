"""Tests of the evaluator with literal replies and independent catalog facts."""

from __future__ import annotations

from pathlib import Path

import pytest

from eval.oracle import load_rows
from eval.run import load_gold, main, parse_reply, score_case

ROOT = Path(__file__).resolve().parents[1]
NAVY = "[P-04129 · NE-SH-NAV-L-731] Navy / L · ₹1,600 · 1 in stock"
INTRO = "Nothing matched all of that. Closest if you're flexible:"


@pytest.fixture(scope="module")
def rows():
    """Read the catalog independently of the application's snapshot."""
    return load_rows(str(ROOT / "data/raw/catalog.json"))


def _gold(case_id):
    """Look up a case by its gold ID."""
    return next(gold for _, gold in load_gold(sorted((ROOT / "eval/gold").glob("*.jsonl")))
                if gold["id"] == case_id)


def _card(row):
    """Make a literal test card from raw facts, not the production renderer."""
    return f"[{row['pid']} · {row['sku']}] label · ₹{row['price']:,} · {row['stock']} in stock"


def test_parse_cards_mrp_labels_and_malformed():
    """Parse both card forms and flag a corrupted card rather than silently dropping it."""
    cards, errors = parse_reply(
        f"Product title\n{NAVY}\n+2 more\n"
        f"Over your ₹1,500 budget: {NAVY.replace(' · 1 in stock', ' · MRP ₹1,999 · 1 in stock')}\n"
        f"{NAVY.replace('1,600', '1,6,00')}"
    )
    assert [(c.price, c.stock, c.mrp, c.label) for c in cards] == [
        (1600, 1, None, None), (1600, 1, 1999, "Over your ₹1,500 budget"),
    ]
    assert cards[0].key == ("P-04129", "NE-SH-NAV-L-731")
    assert len(errors) == 1 and errors[0].startswith("line 5:")


def test_duplicate_sku_is_checked_with_pid_and_exact_facts(rows):
    """Same SKU under different products is legitimate; swapped and forged facts aren't."""
    matches = [row for row in rows if row["sku"] == "LC-DR-RUS-S-157"]
    assert len({row["pid"] for row in matches}) == 2
    gold = {"id": "all", "route": "product"}
    reply = "\n".join(_card(row) for row in matches)
    case = score_case(gold, reply, {"route": "product"}, rows)
    assert case.counts["S0_price"] == case.counts["S0_stock"] == case.counts["S1_duplicate"] == 0
    changed = _card(matches[0]).replace(f"₹{matches[0]['price']:,}", "₹1")
    changed = changed.replace(f"{matches[0]['stock']} in stock", "999 in stock")
    unknown = changed.replace(matches[0]["pid"], "P-99999")
    case = score_case(gold, f"{changed}\n{unknown}", {"route": "product"}, rows)
    assert case.counts["S0_price"] == case.counts["S0_stock"] == 1
    assert case.counts["S0_unknown_variant"] == 1 and case.counts["correct"] == 0


def test_alternatives_need_a_true_label_and_do_not_count_as_offers(rows):
    """A valid budget alternative is distinct from an invented or unlabelled offer."""
    gold = _gold("dev-01")
    row = next(r for r in rows if r["pid"] == "P-04129" and r["sku"] == "NE-SH-NAV-L-731")
    card = _card(row)
    valid = score_case(gold, f"{INTRO}\nOver your ₹1,500 budget: {card}", {}, rows)
    assert valid.counts["valid_alternatives"] == 1
    assert valid.counts["shown"] == valid.counts["correct"] == 0
    for label in ("Over your ₹1,400 budget: ", "Without your size filter: ", ""):
        case = score_case(gold, f"{INTRO}\n{label}{card}", {}, rows)
        assert case.counts["S1_invalid_alternative"] == 1
    case = score_case(gold, card, {}, rows)
    assert case.counts["S1_constraint"] == 1


def test_strict_boundary_and_false_empty_are_reported(rows):
    """A strict-boundary variant isn't a correct offer; no cards is false-empty if gold has hits."""
    gold = _gold("edge-10")
    row = next(r for r in rows if r["category"] == "Shirts" and r["price"] == 1500 and r["stock"])
    case = score_case(gold, _card(row), {"route": "product"}, rows)
    assert case.counts["S1_constraint"] == 1
    assert any("strict price boundary" in note for note in case.notes)
    case = score_case(gold, "Nothing matched.", {"route": "clarify"}, rows)
    assert case.counts["routing"] == case.counts["false_empty"] == 1


def test_help_sections_and_abstain(rows):
    """Accept alternate sections and null sections, but catch answering an uncovered topic."""
    trace = {"route": "help", "help": {"article_id": "HC-014",
                                       "section_id": "returning-for-a-refund"}}
    assert score_case(_gold("help-04"), "", trace, rows).counts["help_ok"] == 1
    assert score_case(_gold("help-14"), "", trace, rows).counts["S1_uncovered_help"] == 1
    trace["help"] = {"article_id": "HC-008", "section_id": None}
    assert score_case(_gold("help-07"), "", trace, rows).counts["help_ok"] == 1
    trace["help"] = {"abstain_reason": "not_covered"}
    case = score_case(_gold("help-14"), "", trace, rows)
    assert case.counts["help_ok"] == case.counts["abstain_correct"] == 1


def test_offline_cli_passes_arguments_and_applies_gate(monkeypatch, capsys):
    """Verify the CLI wiring and hard gate with an injected reply."""
    import nushop.answer

    def forged_answer(message, *, snapshot, client, log, mode):
        assert snapshot.rows and not client.enabled and not log and mode == "rules"
        assert isinstance(message, str)
        return NAVY.replace("1,600", "1"), {"route": "product", "mode": "rules"}

    monkeypatch.setattr(nushop.answer, "answer", forged_answer)
    assert main(["--no-llm", "--quiet", "--gold", str(ROOT / "eval/gold/edge.jsonl")]) == 1
    output = capsys.readouterr().out
    assert "19 cases" in output and "S0_price" in output and "Hard failures:" in output


def test_offline_replay_miss_is_invalid(monkeypatch, capsys):
    """Make missing replay coverage visible, never a clean model score."""
    import nushop.answer

    def replay_miss(message, *, snapshot, client, log, mode):
        assert client.mode == mode == "replay" and not client.api_key and not log
        return "", {"route": "product", "mode": "degraded:replay_miss"}

    monkeypatch.setattr(nushop.answer, "answer", replay_miss)
    assert main(["--replay", "--quiet", "--gold", str(ROOT / "eval/gold/edge.jsonl")]) == 3
    assert "INVALID" in capsys.readouterr().out

"""Tests for the help desk: a pick is either quoted verbatim or we abstain."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from nushop.build.snapshot import load_snapshot
from nushop.help.answer import answer_help
from nushop.types import HelpPick

RAW = Path(__file__).resolve().parents[1] / "data" / "raw"
RETURNS = "HC-014#returning-for-a-refund"


@pytest.fixture(scope="module")
def snap():
    """The snapshot built from the real data."""
    return load_snapshot(RAW)


def _pick(article: str, section: str | None, sentence: str | None) -> HelpPick:
    """Build a pick the way the model would hand it over."""
    return HelpPick(article, section, sentence)


def test_valid_pick_returns_verbatim_slice(snap):
    """The support is cut from the file's own text, bold markers and all."""
    # The model dropped the bold markers; the full unit id works as the section too.
    pick = _pick("HC-014", RETURNS, "Returns are accepted within 10 days of delivery.")
    out = answer_help("how long do I have to return something", pick, snap, degraded=False)
    assert out.abstain_reason is None
    assert out.unit is not None and out.unit.unit_id == RETURNS
    assert out.support == "Returns are accepted within **10 days** of delivery."
    assert out.support in out.unit.body
    assert out.personal_note is False


def test_paraphrased_sentence_is_invalid_ref(snap):
    """A reworded sentence is not in the section, so we do not answer."""
    pick = _pick("HC-014", "returning-for-a-refund", "You can return items within ten days.")
    out = answer_help("how long do I have to return something", pick, snap, degraded=False)
    assert out.abstain_reason == "invalid_ref"
    assert out.unit is None and out.support is None


def test_superseded_article_is_invalid_ref(snap):
    """HC-009 is the old returns policy; it is not in the snapshot, so it can't be cited."""
    pick = _pick("HC-009", None, "Rs 79")
    out = answer_help("how much is return pickup", pick, snap, degraded=False)
    assert out.abstain_reason == "invalid_ref"


def test_section_from_another_article_is_invalid_ref(snap):
    """A real section of a different article does not count as this article's section."""
    pick = _pick("HC-003", "returning-for-a-refund", "Returns are accepted within 10 days")
    out = answer_help("return window", pick, snap, degraded=False)
    assert out.abstain_reason == "invalid_ref"


def test_missing_section_needs_a_single_unit_article(snap):
    """No section is fine for a one-unit article and a failure for a sectioned one."""
    sectioned = _pick("HC-014", None, "Returns are accepted within 10 days of delivery.")
    assert answer_help("return window", sectioned, snap, degraded=False).abstain_reason == (
        "invalid_ref"
    )
    per_article = Counter(u.article_id for u in snap.help)
    single = next(u for u in snap.help if per_article[u.article_id] == 1)
    sentence = single.body.split(".")[0] + "."
    out = answer_help("a question", _pick(single.article_id, None, sentence), snap, degraded=False)
    assert out.unit == single and out.abstain_reason is None


@pytest.mark.parametrize("message", ["where's my order", "where’s my parcel"])
def test_tracking_abstains_even_with_a_valid_pick(snap, message):
    """We have no order data, so tracking questions never get a policy answer."""
    pick = _pick("HC-014", "returning-for-a-refund", "Returns are accepted within 10 days")
    out = answer_help(message, pick, snap, degraded=False)
    assert out.abstain_reason == "personal_state"
    assert out.unit is None


def test_pickup_free_passes_verification_but_gold_is_not_covered(snap):
    """Known residual risk (DESIGN v3 section 10): the check proves a sentence exists.

    "Pickup is free." sits under the exchange section, so it verifies. The question asks
    about *return* pickup, and the gold answer is NOT_COVERED. Code can't see that
    difference; the model's NOT_COVERED pick and the gold near-neighbour cases watch it.
    """
    pick = _pick("HC-014", "exchanging-for-a-different-size", "Pickup is free.")
    out = answer_help("do I pay for return pickup", pick, snap, degraded=False)
    assert out.abstain_reason is None
    assert out.support == "Pickup is free."
    assert out.unit is not None and out.unit.section_title == "Exchanging for a different size"


def test_degraded_abstains(snap):
    """Without the model there is no pick worth trusting, valid-looking or not."""
    pick = _pick("HC-014", "returning-for-a-refund", "Returns are accepted within 10 days")
    assert answer_help("return window", pick, snap, degraded=True).abstain_reason == "degraded"
    assert answer_help("return window", None, snap, degraded=False).abstain_reason == "degraded"


def test_not_covered_abstains(snap):
    """The model said nothing fits, so we say we don't know."""
    pick = _pick("NOT_COVERED", None, None)
    out = answer_help("do you ship to Nepal", pick, snap, degraded=False)
    assert out.abstain_reason == "not_covered"


def test_bold_body_matches_plain_support(snap):
    """The file has **7 days** in bold; a plain-text sentence still matches it."""
    pick = _pick(
        "HC-014", "exchanging-for-a-different-size",
        "exchange it for another size within 7 days of delivery",
    )
    out = answer_help("exchange size", pick, snap, degraded=False)
    assert out.support == "exchange it for another size within **7 days** of delivery"


def test_curly_quotes_and_line_breaks_match(snap):
    """A curly apostrophe and a re-wrapped line in the model's sentence still match."""
    pick = _pick(
        "HC-014", "exchanging-for-a-different-size",
        "If the size doesn’t fit, you can exchange it for another size within 7 days of delivery,"
        " as long as the original tags are still attached.",
    )
    out = answer_help("exchange size", pick, snap, degraded=False)
    assert out.support is not None
    assert out.support.startswith("If the size doesn't fit")
    assert "\n" in out.support  # the file's own line break is kept in the slice
    assert out.support in out.unit.body


@pytest.mark.parametrize("sentence", [None, "", "   "])
def test_empty_support_is_invalid_ref(snap, sentence):
    """An empty string is a substring of everything, so it must not pass."""
    pick = _pick("HC-014", "returning-for-a-refund", sentence)
    assert answer_help("return window", pick, snap, degraded=False).abstain_reason == "invalid_ref"


@pytest.mark.parametrize("sentence", ["Returns", "10 days", "eturn", "a", "0 days of delivery"])
def test_fragments_and_mid_word_matches_are_invalid_ref(snap, sentence):
    """A stray word, a number or a mid-word cut is not a quote, even in the right section."""
    pick = _pick("HC-014", RETURNS, sentence)
    assert answer_help("return window", pick, snap, degraded=False).abstain_reason == (
        "invalid_ref"
    )


def test_lone_bold_marker_is_stripped_from_support(snap):
    """A slice that ends inside a bold run does not leave a dangling marker."""
    pick = _pick("HC-014", RETURNS, "accepted within 10 days")
    out = answer_help("return window", pick, snap, degraded=False)
    assert out.support == "accepted within 10 days"
    assert "**" not in out.support


@pytest.mark.parametrize(
    "message, expected",
    [
        ("when will my order arrive", True),
        ("when will I get my refund", True),
        ("when will the parcel reach me", True),
        ("when will my money come back", True),
        ("how long until my refund shows up", True),
        ("when will it arrive", True),
        ("how long do I have to return something", False),
        ("how do I return my order", False),
        ("can I cancel my order", False),
    ],
)
def test_personal_order_flavour_adds_a_note(snap, message, expected):
    """Policy answers to order-flavoured questions carry the 'can't see your order' note."""
    pick = _pick("HC-014", "returning-for-a-refund", "Returns are accepted within 10 days")
    assert answer_help(message, pick, snap, degraded=False).personal_note is expected

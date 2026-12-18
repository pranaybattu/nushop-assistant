"""Shared data shapes for the whole pipeline.

Every module talks to its neighbours through the types in this file, so the
build step, the parser, the engine and the renderer can be written and tested
on their own. If you change a shape here, check every caller.

The flow is:

    catalog.json + help_centre/  --build-->  Snapshot
    message  --parse-->  Parse  --ledger-->  Query
    Query + Snapshot  --engine-->  Result
    Result / HelpOutcome  --render-->  text (+ Claims checked by the guard)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

# ---------------------------------------------------------------------------
# Snapshot: the cleaned, read-only view of the catalog and help centre
# ---------------------------------------------------------------------------

Category = Literal["Shirts", "Trousers", "Dresses", "Kurtas"]
FieldState = Literal["known", "unknown", "na"]
Source = Literal["structured", "title"]


@dataclass(frozen=True)
class FieldValue:
    """One fact about one variant, plus how much we trust it.

    ``state`` is the important part:
      * ``known``   - we have a value (``value`` is set)
      * ``unknown`` - this kind of product normally has the field, but this
                      listing doesn't say (e.g. a bare kurta with no work type)
      * ``na``      - the field doesn't apply to this category at all
                      (trousers have a waist, not a size)
    """

    value: Any = None
    state: FieldState = "unknown"
    source: Source | None = None


@dataclass(frozen=True)
class Variant:
    """A single buyable thing: one product in one colour/size combination.

    Price and stock live here and only here. Nothing downstream is allowed
    to produce a price that didn't come from one of these rows.
    """

    pid: str
    sku: str
    title: str
    brand: str | None
    category: Category
    gender: str | None
    bare: bool  # True when the listing had no option_types/attributes
    price: int
    stock: int
    mrp: int | None
    mrp_display: bool  # show MRP only when it exists and is >= price
    fields: dict[str, FieldValue]  # color, size, waist, inseam, material, ...

    @property
    def key(self) -> tuple[str, str]:
        """SKUs repeat across products in this catalog, so the key is (pid, sku)."""
        return (self.pid, self.sku)

    def get(self, name: str) -> FieldValue:
        """Return the field, or an ``na`` placeholder if we never heard of it."""
        return self.fields.get(name, FieldValue(state="na"))


@dataclass(frozen=True)
class HelpUnit:
    """One citable piece of a help article: a ``##`` section, or the whole
    article when it has no sections."""

    unit_id: str  # "HC-014#returning-for-a-refund" or "HC-011"
    article_id: str
    title: str
    url: str
    version: str
    last_updated: str
    section_title: str | None
    anchor: str | None
    body: str  # raw markdown of the section, byte-for-byte from the file
    source_filename: str | None = None


@dataclass(frozen=True)
class Snapshot:
    """Everything the runtime is allowed to know, built once and cached."""

    rows: tuple[Variant, ...]
    help: tuple[HelpUnit, ...]
    vocab: dict[str, list[Any]]  # field -> allowed values (colours, sizes...)
    applicable: dict[str, dict[str, str | None]]  # category -> field -> n/a reason or None
    hash: str  # sha256 of the inputs; also the cache key

    def in_stock(self) -> list[Variant]:
        """Rows we are allowed to show."""
        return [r for r in self.rows if r.stock > 0]


# ---------------------------------------------------------------------------
# Understanding a message
# ---------------------------------------------------------------------------

Route = Literal["product", "help", "chitchat", "out_of_catalog", "clarify", "off_topic"]
MentionKind = Literal[
    "category", "color", "size", "waist", "inseam", "price",
    "attribute", "occasion", "style", "sort", "price_rel",
]


@dataclass(frozen=True)
class Mention:
    """Something the shopper said, as words. No interpretation yet.

    The LLM and the rules parser both produce these. ``raw`` is the word
    itself ("red", "1.5k", "not over 1500"); ``span`` is the exact slice of
    the message it came from. Code, not the model, decides what it means.
    """

    kind: MentionKind
    raw: str
    span: str
    negated: bool = False
    field: str | None = None  # for kind="attribute": material, sleeve, work...
    bound: Literal["max", "min"] | None = None  # for kind="price"


@dataclass(frozen=True)
class HelpPick:
    """The model's choice of help section, before we verify it."""

    article_id: str  # an HC id or "NOT_COVERED"
    section_id: str | None
    support_sentence: str | None


@dataclass
class Parse:
    """Output of either parser. Untrusted until the ledger has checked it."""

    route: Route
    mentions: list[Mention] = field(default_factory=list)
    help: HelpPick | None = None
    source: Literal["llm", "replay", "rules"] = "rules"
    error: str | None = None  # why we fell back, if we did


Op = Literal["in", "not_in", "lt", "le", "gt", "ge", "contains", "not_contains"]


@dataclass(frozen=True)
class Constraint:
    """One hard requirement, fully decided by code.

    ``field`` is a Field registry name (or "price"/"category"). ``op`` and
    ``values`` say exactly what passes. ``span`` ties it back to the words
    the shopper used, so we can show it as a chip and audit it later.
    """

    field: str
    op: Op
    values: tuple[Any, ...]
    span: str


@dataclass(frozen=True)
class Unhandled:
    """Words we saw but can't filter on. Always reported to the shopper."""

    span: str
    reason: str  # "colour_not_stocked", "no_filter", "category_not_stocked"...
    near: tuple[str, ...] = ()  # closest things we do stock, if any


@dataclass
class Query:
    """The checked, code-owned version of a message. This is the IR."""

    route: Route
    constraints: list[Constraint] = field(default_factory=list)
    price_rel: Literal["not_expensive"] | None = None
    sort: Literal["price_asc", "price_desc"] | None = None
    style: list[str] = field(default_factory=list)  # e.g. ["not_flashy"]
    unhandled: list[Unhandled] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # e.g. "read 32 as waist"
    help: HelpPick | None = None
    clarify_reason: str | None = None
    mode: str = "rules"  # llm | replay | rules | degraded:<reason>

    def category(self) -> str | None:
        """The single category asked for, if there is one."""
        for c in self.constraints:
            if c.field == "category" and c.op == "in" and len(c.values) == 1:
                return c.values[0]
        return None


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------

GapKind = Literal[
    "unknown_excluded", "na", "not_stocked", "not_covered", "personal_state",
    "degraded", "no_context", "unhandled", "boundary", "median_skipped",
]


@dataclass(frozen=True)
class Gap:
    """Something we couldn't do or don't know. Every gap reaches the shopper."""

    kind: GapKind
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class Card:
    """One product in the results, with the variants that actually qualify."""

    pid: str
    title: str
    brand: str | None
    bare: bool
    variants: list[Variant]  # already filtered and sorted; render shows <= 3
    more: int = 0


@dataclass
class Alternative:
    """A near-miss offered honestly: it fails exactly one named constraint."""

    relaxed: Constraint
    card: Card


@dataclass
class Result:
    """What the engine found for a product query."""

    status: Literal["results", "empty_relaxed", "empty", "empty_na"]
    cards: list[Card] = field(default_factory=list)
    alternatives: list[Alternative] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    cutoff: int | None = None  # the "not expensive" price line, a record price
    funnel: dict[str, int] = field(default_factory=dict)


@dataclass
class HelpOutcome:
    """A verified help answer, or the reason we're not answering."""

    unit: HelpUnit | None = None
    support: str | None = None  # sentence copied from unit.body, not from the model
    abstain_reason: str | None = None  # not_covered | personal_state | degraded | invalid_ref
    personal_note: bool = False  # add "I can't see your specific order"


@dataclass(frozen=True)
class Claim:
    """A number we are about to print, and where it came from.

    The guard refuses any number in the reply that isn't backed by a Claim.
    """

    kind: Literal["price", "mrp", "stock", "count", "cutoff", "budget", "quote", "meta"]
    value: Any
    ref: str  # "P-04129/NE-SH-NAV-L-731.price", "HC-014#returning-for-a-refund", ...

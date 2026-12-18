# Decisions

**Status:** Submitted CLI is the implemented baseline; production PoC is proposed, not built.
**Related:** [README](README.md) · [Architecture RFC](docs/RFC-0001-shopping-assistant.md)

## Summary

The model reads language, code decides facts. Product eligibility is a deterministic query over variant records; policy answers are quoted from current help sections or abstained from. No model output is ever rendered as a price, stock count, size or policy sentence.

## Assumptions

- Size, colour, budget and stock apply to the buyable variant, not the product. “Under” is strict, “up to” inclusive, “between” includes both ends. An unreadable budget means ask, not discard it.
- Category, colour (including negated), size/waist/inseam, budget, material and named attributes are hard constraints: a shown variant must prove each one, and unknown values fail even a negative filter.
- Vague preferences are not invented into hard caps: “not too flashy” demotes embellished items; “not the expensive ones” cuts at a real price from the matching set (its lower median).
- Prices/stock are true for the bundled snapshot, not a checkout guarantee. I would ask the product owner about boundary-price expectations, stable help-section URLs and inventory freshness.
- Scope cuts: one message at a time (no multi-turn memory, so stale budgets cannot leak into a new search), English replies even when a Hinglish message parses, typo handling limited to known variants rather than fuzzy guessing.

## How it works

`Catalog + current help articles → cleaned snapshot → checked query → filter or policy lookup → verified reply`

The rules parser runs offline; an optional model proposes a route and spans for phrasings the rules miss. A span ledger re-checks every proposed span against the shopper's words and code compiles typed constraints. Filtering uses typed variant facts, then ranks qualifying offers. If nothing matches, alternatives must satisfy stock and all but one named, relaxable constraint — never size, category, exclusions or stock. Help picks are validated against a current article/section before quoting the original text with its citation. A final number guard blocks any printed number without a source claim; it is a second check, not the source of truth. Seller descriptions are never read, so fake prices and prompt injections in product copy have no path in.

## Why this design

- **Typed filtering over embedding search or generated cards.** Similarity cannot enforce a strict price, an available size or a negated colour. The model is useful for phrasing, not arithmetic or stock.
- **Small policy index over a vector service (baseline).** Eleven current articles fit in memory; narrow topic patterns select sections offline and unfamiliar cases abstain. We verify the quote, not its relevance — that gap is named below.
- **File-backed snapshot over a database (baseline).** The data is small and immutable during a run; seeding parses the provided files into a disposable snapshot. Plain Python plus a thin provider client avoids an orchestration layer.
- **Independent oracle eval.** The eval parses the visible reply and compares it with separately computed eligible variants, so it measures what the shopper sees, not internal objects.

## Trade-offs

Unknown-field exclusion hides real inventory when title-only listings lack the needed attribute. I am not happy with the recall loss, but showing a variant as “not embroidered” without evidence is worse; we disclose the missing data instead. Offline eval (68 cases): 0 hard failures, 275/275 shown offers correct, 67/68 routes, 25/26 help, 0 false-empty, ~4 ms median latency. The unhappy number is catalogue recall, 275/932 (29.5%), which mixes intentional display caps with unknown-field exclusion — separating those causes is the first eval improvement, because only one is a correctness choice. Strict offline help patterns also leave useful queries unanswered, and a valid quotation can come from the wrong section.

## Where it breaks

The parser misses some typos, synonyms, complex negations and conversational references (“is it 14 days?” abstains for lack of a subject). Rules and live-model modes must be measured separately. Monitor wrong printed facts and constraint violations as stop-ship signals; review false empties, unknown-field exclusions, wrong help sections, abstentions, provider fallback, latency and token cost. The help corpus's public host did not resolve in our environment, so answers also link to the bundled copy. In live mode shopper text goes to the configured provider — no personal data, and order questions stay local and route to support.

## Production PoC (proposed)

Stateless API replicas behind rate/size limits; deterministic product filtering over a catalog read model with freshness checks before rendering; policy retrieval as lexical + pgvector over versioned, current-only sections in Postgres, with a relevance gate before activation; bounded model calls behind an adapter (LangChain confined there, direct clients as rollback); LangSmith optional for approved, sanitised traces only. Fallbacks: vector/model failure → lexical/rules or abstain; stale inventory without a fresh read → suppress offers; telemetry failure never affects replies. Pilot targets (not measurements): 100 req/s steady, p95 ≤200 ms local path, ≤3 s model-assisted, calibrated to real traffic mix and provider quota before launch.

## Next two weeks

1. Scale the eval: hundreds of synthetic constraint queries with computable answers, plus paraphrases, typos, Hinglish, negation contrast pairs and help near misses; per-layer failure reporting; split recall loss into display caps vs unknown-field exclusion.
2. Confirm policy anchors and inventory freshness with Ops; add clean catalogue attributes with provenance before relaxing unknown-field handling.
3. Help relevance verification measured by precision/abstention; then multi-turn continuity with expiring constraints.

## AI tool use

I used Hermes to coordinate Codex Sol coding and independent reviews, with Sonnet/Opus earlier. I rejected accepting any matching fragment as a help quote after review showed a single common word would pass, and moved price, stock and evidence decisions into deterministic code instead of model instructions. A final review with Cosine (my personal agent) re-ran the eval from a clean clone, flagged that this document undersold the design, and trimmed it; behaviour was unchanged.

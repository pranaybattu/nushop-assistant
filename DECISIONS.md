# NuShop shopping assistant: engineering decisions

**Status:** Implemented for the take-home submission

**Related:** [Architecture RFC](docs/RFC-0001-shopping-assistant.md) · [Setup and evaluation](README.md)

## 1. Assumptions

- A stated size or colour applies to the in-stock variant being recommended, not to the product as a whole. Price and stock reflect the bundled catalog snapshot, not live checkout availability.
- Price bounds are literal: “under ₹1,500” means `< 1500`, “up to ₹1,500” means `≤ 1500`, and “between” includes both endpoints. An unreadable budget triggers clarification instead of an unrestricted search.
- Requests are independent. An earlier size, budget, or other constraint does not carry over.
- **Product questions:** Should “under” include the boundary price in NuShop’s interface? Which section URLs are stable enough to use as permanent policy citations?

## 2. Request flow

```text
Bundled catalog + current help articles → local snapshot
Shopper message → rules or optional model → checked request
                → variant filter and ranking, or verified policy lookup → reply
```

The optional model proposes a route and identifies words in the request. The parser checks those words against the original text and converts them into typed constraints. The engine filters variants before ranking. If there is no exact match, any alternative is in stock, satisfies every other constraint, and names the one relaxed condition. Help answers quote a verified passage from a current article; uncovered questions receive an abstention. A final check rejects unsupported numbers before the reply is printed.

## 3. Decisions and alternatives

- **Typed filters instead of embedding-based product search or generated cards.** Similarity can help identify what a shopper means, but it cannot prove that a specific variant is in stock, meets a strict budget, or excludes a colour. Prices and stock come directly from variant records. An independent oracle checks both eligibility and the facts printed in the reply.
- **In-memory help index instead of a vector service.** The eleven current articles fit in memory. Offline rules recognise common policy questions; the optional model can handle other phrasings. Both use the same verifier, which proves a passage exists in the cited section but does not prove relevance. Unverified answers are withheld.
- **File-backed snapshot instead of a database.** The supplied data is small and fixed during a run. A local snapshot supports reproducible setup without another service. Seller descriptions are excluded because they can contain misleading prices or instructions. A thin provider client avoids a separate orchestration framework, and local traces record request metadata rather than raw shopper text.

## 4. Trade-offs

Missing attributes fail both positive and negative filters. A listing with no embroidery data cannot be shown as “not embroidered.” This suppresses potentially valid inventory, especially for title-only listings, but avoids claiming a match the catalog cannot support. The reply discloses the exclusion. Improving attribute coverage is preferable to loosening the filter.

Offline policy routing also favours precision over coverage. It abstains on some questions with valid answers, while a model can still select a genuine quote from the wrong section.

## 5. Failure modes and monitoring

- **Search:** Typo, synonym, and complex negation coverage is incomplete. Track false-empty searches, clarification rates, and exclusions due to missing data. Incorrect prices, stock counts, or constraint violations are release blockers.
- **Help:** A verified quote may still answer the wrong question. Track wrong-section selections and unnecessary abstentions. The supplied policy host did not resolve during testing, so citations also point to the corresponding passage in the pinned copy.
- **Provider:** Measure offline and live modes separately. Track fallback rate, latency, and token use. Live mode sends shopper text to the configured provider and should not receive personal data.

## 6. Next two weeks

1. Confirm policy anchors and inventory freshness with Ops, then fill missing attributes on title-only listings. These fixes address failures the parser cannot solve.
2. Add held-out paraphrases, pairs that change a single constraint, and help questions that resemble covered topics. Compare offline and live results before changing the parser or prompt.
3. Test a relevance check for ambiguous help questions. Measure whether it reduces wrong-section answers without causing excessive abstention, then revisit follow-up turns.

## AI tool use

Hermes coordinated Codex Sol implementation and independent reviews; Sonnet and Opus reviewed earlier changes. An initial help verifier accepted any matching fragment, which allowed a single common word to pass as evidence. That approach was replaced with minimum-length and word-boundary checks against the cited section. Price bounds, eligibility, and stock checks remain in deterministic code rather than in the prompt.

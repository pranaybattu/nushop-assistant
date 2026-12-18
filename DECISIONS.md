# Decisions

## Assumptions

A stated size and color refer to a buyable variant, not the product as a whole. “Under” is strict, “up to” is inclusive, and “between” includes both ends. If we cannot read the limit, we ask rather than discard it. Stock and prices are true for the bundled snapshot, not a guarantee about checkout. A fresh request does not inherit an earlier budget or size. I would ask the product owner whether shoppers expect the boundary price to count and for stable help-center section URLs.

## How it works

`Catalog and current help articles → cleaned snapshot → checked query → filter or policy lookup → verified reply`.

The CLI works on one message at a time. An optional model proposes a route and spans; the rules parser runs without a provider. The ledger checks proposed spans and compiles them into constraints. Product filtering uses typed variant facts, then ranks qualifying offers. If no exact match exists, any alternative must satisfy stock and all but one named, relaxable constraint. Help picks are validated against a current article and section before quoting the original text. Prices and quantities come from records. The final number guard is a second check, not the source of truth.

## Why this design

- **Typed filtering over embedding search or generated cards.** Similarity cannot enforce a strict price, an available size, or a negated color. The model is useful for phrasing, not arithmetic or stock. The independent oracle evaluates variant membership and printed amounts without reusing the engine.
- **Small policy index over a vector service.** The eleven current articles fit in memory. In offline mode, narrow topic patterns select sections and unfamiliar cases abstain. The optional model can select among these same sections. We verify the quote, not its relevance. More complex retrieval only makes sense with a larger corpus or evidence that recall is the main issue.
- **File-backed snapshot over SQL or an external database.** The data is small and immutable during a run. Seed means parsing the provided files and building a disposable local snapshot. Sellers' descriptions are never used, even when they contain plausible prices. Plain Python plus a thin provider client avoids a LangChain/LangGraph orchestration layer; metadata-only JSONL avoids sending traces to a hosted telemetry product such as LangSmith.

## Trade-offs

Unknown values fail even a negative filter. This hides real inventory when title-only listings lack the needed attribute. I am not happy with the recall loss, but showing a variant as “not embroidered” without evidence is worse. We disclose the missing data rather than implying it is a match. Strict offline help patterns also leave useful queries unanswered. A valid quotation can still come from the wrong section; it is not evidence of correctness by itself.

## Where it breaks and what to monitor

The parser does not recognise every typo, synonym, complex negation, or conversational reference. Rules and a live model should be measured separately. Monitor incorrect printed facts and constraint violations as stop-ship signals, and review false empties, unknown-field exclusions, clarification rates, incorrect help sections, abstentions, provider fallback, latency and tokens. The corpus supplies citation URLs. Its public host did not resolve in our environment, so standard help answers also include a link to the matching section in the submission’s pinned copy. Do not enter personal data in live mode: shopper text is sent to the configured provider.

## Next two weeks

1. Confirm the current policy link anchors and inventory freshness with Ops. Add clean catalogue attributes before relaxing unknown-field handling.
2. Add held-out paraphrases, contrast pairs and help near misses; compare offline and live runs before changing parsing or prompts.
3. Add a relevance verification step for ambiguous help questions, using measured precision and abstention rather than merely quoting a matching string. Then consider continuity across turns.

## AI tool use

I used Hermes to coordinate Codex Sol coding and independent reviews, with Sonnet/Opus earlier in the project. I rejected the original practice of accepting any matching fragment as a help quote after review showed that a single common word would pass. I also moved decisions about price bounds, stock and accepted evidence into deterministic code instead of relying on the model's instructions.

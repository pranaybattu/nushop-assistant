# NuShop shopping assistant: architecture RFC and decisions

**Status:** Proposed production PoC; the submitted CLI is the implemented baseline.

**Scope:** Product search and policy assistance. No checkout, order-account access, or multi-turn memory.

**Related:** [Runnable baseline and evaluation](README.md) · [Original architecture RFC](docs/RFC-0001-shopping-assistant.md)

## 1. Summary

The assistant has two jobs: find offers that satisfy the shopper's constraints, and answer policy questions from current sources. These jobs need different retrieval methods. Product eligibility is a deterministic query over variant records. Policy retrieval is a relevance problem: different phrasings can lead to the same section, and the right outcome sometimes is to abstain.

The production PoC adds a stateless API, versioned policy retrieval on PostgreSQL with pgvector, bounded model calls, and load tests. LangChain is limited to the model and retrieval adapters. LangSmith is optional for evaluation and approved traces; the service must run without it. The existing CLI and offline evaluation remain available without a database, network, or API key.

## 2. Requirements and assumptions

- **FR1 — Product facts:** Apply price, size, colour, and stock constraints to the variant, not the product. “Under” is strict, “up to” inclusive, and “between” includes both bounds. An unreadable budget requires clarification. Missing data never satisfies a positive or negative constraint.
- **FR2 — Alternatives:** Show only after no exact match exists. Relax at most one allowed constraint, label it, and recheck all remaining requirements. Never relax stock, category, size, or an explicit exclusion.
- **FR3 — Policy:** Use only current, applicable sections. Show the exact supporting passage and its citation. If relevance or provenance cannot be established, abstain rather than answer from model knowledge.
- **FR4 — Scope:** Treat requests independently. Redirect account-specific questions to support without forwarding the request to a model. Reject over-length requests instead of truncating a possible constraint.
- **NFR1 — Correctness:** The independent oracle evaluates rendered output, not just internal query objects. Any observed wrong price, stock count, constraint violation, or unsupported policy claim blocks promotion.
- **NFR2 — Availability and cost:** Bound queue sizes, request deadlines, call concurrency, and token spend. Local product search and narrow policy rules must remain usable during provider or vector-store outages.
- **NFR3 — Privacy:** Default to synthetic/evaluation data for the PoC. Do not send raw shopper text to telemetry. Live inference with real shopper data requires separate approval of the provider and data-handling controls.

The CLI's price and stock refer to its bundled snapshot, not live checkout. The target service requires an authoritative inventory feed with published freshness limits. Storefront owners must confirm the price-boundary wording, stable help-section URLs, support staff escalation path, and expected traffic mix before launch.

## 3. High-level architecture

```mermaid
flowchart TD
    CLIENT[Shopper] --> EDGE[API gateway: rate and size limits]
    EDGE --> API[Stateless assistant API replicas]
    API --> ROUTE[Local intent and constraint checks]
    ROUTE -->|Product| PRODUCT[Deterministic filter and rank]
    ROUTE -->|Policy| RETRIEVE[Lexical and vector retrieval]
    ROUTE -->|Ambiguous in-scope| MODEL[Bounded model adapter]
    MODEL --> VALIDATE[Evidence and schema validation]
    VALIDATE -->|Product| PRODUCT
    VALIDATE -->|Policy| RETRIEVE
    PRODUCT -->|Read variants and verify freshness| CATALOG[(Catalog read model)]
    RETRIEVE -->|Read active version only| POLICY[(Postgres and pgvector)]
    PRODUCT --> VERIFY[Recheck offers or policy evidence]
    RETRIEVE --> VERIFY
    ROUTE -->|Off-topic or account-specific| FIXED[Fixed reply or support handoff]
    VERIFY --> REPLY[Deterministic response renderer]
    FIXED --> REPLY
    API -.-> METRICS[Internal metrics and redacted traces]
    INGEST[Asynchronous ingestion and validation] --> CATALOG
    INGEST --> POLICY
```

### 3.1 Request path

1. The edge enforces input and rate limits. The service rejects malformed input, routes obvious in-scope requests locally, and returns fixed replies for unsupported work or personal order queries.
2. An ambiguous shopping request can use a bounded model call. Model output is an untrusted proposal: `route`, source spans, and policy section IDs only. Code validates the schema, checks spans against the original request, preserves recognized constraints, and resolves conflicts or asks a clarifying question.
3. Product search uses typed predicates in a parameterized query. Only alternatives that pass the one-constraint rule are eligible. Immediately before rendering, the service rechecks freshness, variant identity, price, and stock against the authoritative read path. It does not cache or substitute an old price when that path is unavailable.
4. For policy questions, use high-confidence rules when possible. Otherwise retrieve lexical and vector candidates from the active policy version, merge the ranked candidate lists, and select from that bounded set. Verify locale, storefront, version, citation, and supporting text. If evidence does not directly address the question, return an abstention with a support path. A relevance gate is required for activation; checking for a literal quotation alone is not enough.
5. The renderer emits offers, explicitly labeled alternatives, cited policy excerpts, clarification, or abstention. No model output is rendered as a product fact or accepted as a citation URL.

### 3.2 Data and service contracts

- **Request:** `POST /v1/assist` accepts `{ message, locale, request_id? }`. The server applies storefront scope and bounds `message`. Account identifiers are not part of the contract. Let the gateway issue `429` with a retry hint when capacity is exhausted.
- **Response:** `{ request_id, status, route, offers, alternatives, citations, notices }`. Product entries carry product and variant IDs, price, currency, a stock indicator, and the fact version or timestamp. A citation identifies `article_id`, `section_id`, `version`, a vetted URL and the verified passage. `status` separates an exact match, no match, clarification, abstention, and dependency failure.
- **Catalog read model:** Canonical variant rows hold normalized attributes, integer price in minor currency units, availability, source version, and freshness timestamp. Ingest from the inventory source asynchronously. If the read model is stale, require a fresh verification read or withhold buyable offers. Checkout remains outside scope.
- **Policy read model:** Store `article_id`, `section_id`, `version`, storefront, locale, status, source URL, content hash, text, embedding, and embedding model/version. Index heading-aware sections and keep their parent section for citation. Embeddings are derived data, never the policy source of truth. Build, validate, and audit a new version before atomically switching the active version. Roll back by restoring the previous active pointer.
- **Dependency contracts:** The model adapter returns evidence proposals; the policy retriever returns section IDs and ranking signals; the verifier resolves IDs to versioned evidence. None of those adapters can write catalog facts, invoke checkout, or choose a URL outside the source set.

## 4. Decisions and alternatives

| Area | Decision | Alternative and trade-off |
| --- | --- | --- |
| Product retrieval | Typed SQL and the existing constraint engine decide eligibility. | Vector search can help with soft discovery later, but ranking similarity is not an inventory or price guarantee. Do not add vector product search to the initial PoC. |
| Policy retrieval | Use PostgreSQL + pgvector for semantic retrieval alongside lexical search. Begin with exact vector search for the small corpus; trial HNSW only if exact search misses the latency budget at expected corpus size. pgvector supports both modes.[1] | Lexical-only remains the offline fallback and evaluation baseline. A dedicated vector service is worth testing only if independent scaling or measured throughput justifies the additional dependency. |
| Model integration | Put LangChain behind the model and retrieval adapters. Use the Postgres integration only if it supports the required metadata filters, timeouts and evidence identifiers.[2] | Direct clients remain the rollback option. A general-purpose agent or graph is unnecessary for a bounded request with no mutating tools. |
| Evaluation and telemetry | Preserve the independent offline oracle. Opt in to LangSmith for approved synthetic datasets and sampled, sanitized traces. It supports evaluation workflows, masking and sampling.[3][4][5] | Hosted tracing is not a runtime dependency. Keep aggregate, internal metrics on independently of LangSmith; disable hosted tracing if payload controls or terms do not meet policy. |
| Serving | Stateless replicas with bounded pools and deadlines. Keep ingestion separate from request serving. | Start with one service and independently scalable workers. Splitting the API into multiple services would add network hops before a bottleneck is measured. |

The cost of a missed or unanswered request is not equal to the cost of displaying an unbuyable offer or inventing policy. Title-only listings with missing attributes are therefore excluded when those fields are required. Measure the recall loss and improve data coverage before relaxing unknown-field behavior.

## 5. Security, fallbacks and operations

- **Trust boundaries:** Treat shopper messages, model output, and retrieved passages as untrusted data. Do not index seller descriptions or pass them to the model. Allowlist the citation origin and resolve section IDs against a current, approved record. Use read-only serving credentials, separate ingestion credentials, and parameterized SQL. Track provenance and refuse unsigned or unapproved policy imports according to the ingestion policy.
- **Privacy and secrets:** Keep credentials in local ignored environment files or a secret manager. Deny raw prompts, replies, identifiers, and secrets in telemetry. Trace only allowlisted metadata, with masking before export, sampling, retention limits, role-based access and an opt-out switch. Keep tracing off in staging until export tests prove the restrictions.
- **Overload:** Bound edge rates, shared provider quota, per-replica concurrency and connection pools. Respect a single end-to-end deadline. Retry only transient failures while budget remains; do not retry invalid credentials or exhausted quota. Use circuit breakers, shed expensive requests first, and keep local paths available. Use an approved backoff policy to avoid synchronized retries.
- **Fallbacks:** Embedding or vector-store failure falls back to lexical or bundled policy rules; otherwise abstain. Model failure uses local rules or clarification. Stale inventory without a fresh read suppresses offers. Telemetry failure cannot affect replies. Distinguish degraded answers from full-system answers in metrics.
- **Caching and rollback:** Cache only non-sensitive, reusable artifacts initially, such as document embeddings keyed by content and model version, or verified policy excerpts keyed by active version and locale. Do not cache rendered product replies independently of freshness. Deploy independently toggled vector retrieval, model routing and hosted tracing. Route canary traffic back to known-good rules or versions without rebuilding the service.
- **Metrics and alerts:** Track per-route latency and errors, constraint or quote-verifier failures, wrong-section rate, unnecessary abstentions, false-empty searches, index lag, inventory age, queue depth, rate-limit/fallback volume and model cost per 1,000 requests. Page on any verified wrong fact; set operating thresholds after load and traffic-mix measurements.

## 6. Quality gates and rollout

**Existing baseline.** The bundled offline evaluation recorded 68 cases, 275/275 valid visible exact-match offers, 5/5 valid labeled alternatives, and 25/26 correct help cases. These fixtures do not establish real-traffic accuracy or throughput.

**Proposed pilot targets; not measurements.** Use a representative synthetic replay at 100 requests/s steady and a 300 requests/s burst. Target p95 ≤ 200 ms for the local path and ≤ 3 seconds for model-assisted requests, measured end to end. Record p99, error and shed rates, and fallback rates separately. Calibrate targets to the actual query mix, provider quota and approved budget before production traffic. Under overload, report degradation or an explicit rejection rather than serving stale or unverified data.

1. **Build a runnable PoC:** Keep the offline CLI intact; add the service adapter, versioned ingestion, Postgres policy store, rules fallback and a reproducible local seed. Verify a provider-free run and dependency-failure tests.
2. **Evaluate retrieval before activation:** Compare rules-only, lexical-only, and hybrid retrieval on held-out paraphrases, near misses, superseded policies and policy-injection fixtures. Report retrieval recall at k, correct-section and citation rates, abstention precision and recall, and added latency. Enable vector routing only if coverage improves without a regression in verified-answer precision or any hard-gate failure. Keep ground-truth price and stock checks deterministic; model-based grading cannot override them.
3. **Validate reliability and privacy:** Load-test with normal traffic, bursts, store failures, stale inventory and quota exhaustion. Verify that traces contain only approved fields, versions can be rolled back, and provider outages leave the local route usable. CI runs the rule/oracle suite without credentials.
4. **Promote gradually:** Shadow and compare the candidate on approved data, canary behind flags, and expand only if correctness, latency, fallback and cost hold. Roll back on a hard correctness failure or sustained SLO breach. Defer multi-turn context until it has its own constraint-carryover and safety tests.

**Open decisions before implementation:** authoritative inventory freshness and API contract; deployment region and data retention; expected traffic mix and provider quota; corpus growth estimates; agreed budget per successful request and acceptable answer coverage for ambiguous policies.

## 7. Submitted baseline: assumptions, trade-offs and AI tool use

Category, colour (including negated colour), size/waist/inseam, budget, material and named attributes such as formal or embroidered are hard constraints: a shown variant must prove each one, and unknown values fail even a negative filter. Vague preferences are not invented into hard caps — “not too flashy” demotes embellished items, and “not the expensive ones” cuts at a real price from the matching set (its lower median) rather than a made-up round number. Deliberate scope cuts in the baseline: one message at a time (no multi-turn memory, so a stale budget or size cannot leak into a new search), replies in English even when a Hinglish message parses, and typo handling limited to known variants rather than fuzzy guessing that could change a size or price. The optional model exists for language coverage on paraphrases the rules miss, never as factual authority: it proposes a route and spans, the ledger re-checks every span against the shopper's words, and code compiles the constraints, so a model mistake can lose recall but cannot put a wrong price, size or stock count in front of a shopper.

The trade-off I am least happy with is recall. The offline eval's 275/932 eligible variants shown (29.5%) mixes intentional display caps with unknown-field exclusion, and separating those two causes is the first eval improvement I would make, because only one of them is a correctness choice. Strict offline help patterns also leave useful queries unanswered, and a valid quotation can still come from the wrong section; it is not evidence of correctness by itself. Median offline latency is about 4 ms per message in rules mode; live-mode latency and cost are measured separately rather than claimed from the offline run.

**AI tool use.** I used Hermes to coordinate Codex Sol coding and independent reviews, with Sonnet/Opus earlier in the project. I rejected the original practice of accepting any matching fragment as a help quote after review showed that a single common word would pass, and moved decisions about price bounds, stock and accepted evidence into deterministic code instead of relying on the model's instructions. A final review pass with Cosine (my personal agent) re-ran the offline eval from a clean clone and flagged that the decision record undersold the design; the hard/soft constraint line, scope cuts and eval framing above were surfaced rather than changing behaviour.

## Sources

[1] https://github.com/pgvector/pgvector — pgvector documentation

[2] https://github.com/langchain-ai/langchain-postgres — LangChain Postgres integration

[3] https://docs.langchain.com/langsmith/mask-inputs-outputs — LangSmith: prevent logging sensitive data

[4] https://docs.langchain.com/langsmith/sample-traces — LangSmith: sample traces

[5] https://docs.langchain.com/langsmith/evaluation-types — LangSmith: evaluation types

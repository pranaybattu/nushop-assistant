# NuShop shopping assistant

Search NuShop's catalog or ask about a policy from the command line. Product facts come from the bundled catalog, and policy answers link to a section of the bundled help centre.

## Set up locally

From the repository root, with Python 3.11+ and `make`:

```sh
make setup
```

That creates `.venv`, installs pinned dependencies and seeds the snapshot from `data/raw/`. **No database or API key is required.** Run `make seed` to rebuild the snapshot after updating the source files.

## Ask one question

```sh
.venv/bin/python -m nushop --no-llm ask "navy shirt in L under 1500"
```

That is the evaluated, reproducible offline path — no API key, same input, same output. Try `"how long do I have to return something"` for a cited help answer. Drop `--no-llm` only when you have configured a provider key (below) and want the model-assisted parser; its results are measured separately from the offline eval numbers. `make understand` prints the checked interpretation of each line in the bundled query file. The dataset policy host did not resolve from the build environment; cited answers also link to the exact section in the bundled GitHub copy (repo access required). The assistant does not retain earlier turns and asks you to shorten messages over 500 characters rather than risk dropping a constraint.

To use a model, copy `.env.example` to `.env` and set your own `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL`. Keep `.env` out of Git. A provider failure falls back to local rules. Only enable live mode if you are comfortable sending the question to that provider; order tracking stays local and is handed to support.

## Run the eval

```sh
make eval
```

The default eval is offline. It parses the **visible reply**, checks variant facts against the raw records, and compares matches with an independent oracle. On the 68 bundled cases:

- **0 hard failures.** All **275/275** exact-match offers shown satisfied the oracle; **5/5** separately labeled alternatives passed their checks.
- **67/68** routes and **25/26** help cases were correct. The miss, “is it 14 days?”, lacks a subject; the offline assistant does not assume it is about returns.
- **275/932** eligible variants shown (29.5% catalog recall). This includes intentional limits on the number of products and variants per response. No query with an eligible exact match came back empty in this run (**0/32**).

The runner reports missing/incorrect policy selections, abstentions, and false-empty results separately from wrong facts and constraint violations. These are fixture results, not a production accuracy guarantee. Run `make check` for lint, regressions and the offline eval, or `.venv/bin/python -m eval.run --live` with a provider key for a separate model-mode run. A degraded model eval exits nonzero; it is not scored as a clean model run.

## Docker (optional)

```sh
docker build -t nushop-assistant . && docker run --rm nushop-assistant
```

The image seeds the same bundled data at build time. Run the eval with `docker run --rm nushop-assistant python -m eval.run`. The image does not include `.env` or a database.

## Design and operations

[DECISIONS.md](DECISIONS.md) explains the trade-offs. The [architecture RFC](docs/RFC-0001-shopping-assistant.md) includes the diagram and design alternatives; it is a design record, not the runbook. For production: alert on incorrect facts and constraint violations, and track false-empty rate, help abstentions, provider fallback, p95 latency and token use. A CLI trace records request metadata, not raw text, in `logs/trace.jsonl`.

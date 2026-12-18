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

That is the evaluated offline path — no API key, same input, same output. Try `"how long do I have to return something"` for a cited help answer. `make understand` prints the checked interpretation of each bundled query. No earlier turns are retained; messages over 500 characters are asked to be shortened rather than risk dropping a constraint.

For the model-assisted parser, copy `.env.example` to `.env`, set `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL`, and drop `--no-llm`. Provider failure falls back to local rules; live results are measured separately. Only enable it if you are comfortable sending the question to that provider.

## Run the eval

```sh
make eval
```

The default eval is offline. It parses the **visible reply**, checks variant facts against the raw records, and compares matches with an independent oracle. On the 68 bundled cases:

- **0 hard failures.** All **275/275** exact-match offers shown satisfied the oracle; **5/5** separately labeled alternatives passed their checks.
- **67/68** routes and **25/26** help cases were correct. The miss, “is it 14 days?”, lacks a subject; the offline assistant does not assume it is about returns.
- **275/932** eligible variants shown (29.5% catalog recall). This includes intentional limits on the number of products and variants per response. No query with an eligible exact match came back empty in this run (**0/32**).

Abstentions, false-empties and wrong facts are reported separately — different mistakes cost different amounts. Fixture results, not a production guarantee. `make check` runs lint, tests and the offline eval; `.venv/bin/python -m eval.run --live` measures model mode separately.

## Docker (optional)

```sh
docker build -t nushop-assistant . && docker run --rm nushop-assistant
```

The image seeds the same bundled data at build time. Run the eval with `docker run --rm nushop-assistant python -m eval.run`. The image does not include `.env` or a database.

## Design and operations

[DECISIONS.md](DECISIONS.md) explains the trade-offs; the [architecture RFC](docs/RFC-0001-shopping-assistant.md) has the diagram and alternatives. Alert on incorrect facts and constraint violations; track false-empties, abstentions, fallback, p95 latency and token use. Traces record metadata, not raw text, in `logs/trace.jsonl`.

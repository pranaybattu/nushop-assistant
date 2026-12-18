# Small conveniences. Every target is a one-liner you can also run by hand.
PY ?= .venv/bin/python

.PHONY: install ask understand eval check

install:
	python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt -e .

ask:
	$(PY) -m nushop ask "$(Q)"

understand:
	$(PY) -m nushop understand < data/raw/dev_queries.txt

eval:
	$(PY) -m eval.run

check:
	$(PY) -m ruff check src eval tests
	$(PY) -m pytest -q
	$(PY) -m eval.run --no-llm --quiet

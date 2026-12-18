"""A small client for any OpenAI-compatible chat endpoint.

The assistant calls the model at most once per message and must keep working
when the model is slow, rate limited, out of credit or switched off. So this
client never hangs and never returns half an answer: it either gives back a
parsed JSON reply or raises LLMUnavailable with a short error class that the
trace records and the caller uses to fall back to the rules parser.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from nushop.llm.cache import MODES, ReplayCache, cache_key

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_TIMEOUT_S = 8.0
DEFAULT_RPM = 10
MAX_RETRY_AFTER_S = 8.0
# Wall-clock cap for one complete_json call, counted after pacing. A retry that
# could not finish inside it is skipped, so a message never stalls the chat.
TOTAL_BUDGET_S = 18.0
_MAX_DETAIL = 200
_OFF_VALUES = ("off", "0", "false", "no")

# Set once the provider says our key or credit is no good. Every later call
# in this process then skips the network and raises the same error. The circuit
# is process-wide, not per client or per key: a second client holding a good key
# stays blocked until reset_circuit() is called.
_circuit_error: str | None = None
_last_call_at: float | None = None


class LLMUnavailable(Exception):
    """The model could not give us a usable reply.

    ``error_class`` is one of: no_key, disabled, auth, quota, rate_limited,
    timeout, server, bad_json, network, replay_miss.
    """

    def __init__(self, error_class: str, detail: str = "") -> None:
        """Keep the class on its own so callers need not parse the message."""
        super().__init__(f"{error_class}: {detail}" if detail else error_class)
        self.error_class = error_class


@dataclass
class LLMReply:
    """A parsed model reply plus the numbers the trace wants about it."""

    parsed: dict[str, Any]
    raw: str
    tokens_in: int
    tokens_out: int
    latency_ms: float
    retries: int
    model: str
    host: str
    cache_hit: bool = False


class _Retry(Exception):
    """Internal: this attempt failed in a way that earns the one allowed retry."""

    def __init__(self, error_class: str, detail: str = "", wait: float = 0.0) -> None:
        """Carry the class, a short detail and how long to wait before retrying."""
        super().__init__(error_class)
        self.error_class = error_class
        self.detail = detail
        self.wait = wait


def circuit_error() -> str | None:
    """Return the error class that opened the circuit, or None while it is closed."""
    return _circuit_error


def reset_circuit() -> None:
    """Close the circuit and forget pacing. Meant for tests and long-lived processes."""
    global _circuit_error, _last_call_at
    _circuit_error = None
    _last_call_at = None


def _load_dotenv(path: Path) -> dict[str, str]:
    """Parse a KEY=VALUE file. Handles comments, ``export``, quotes and trailing ``# notes``."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.removeprefix("export ").strip()
        value = value.strip()
        if value[:1] in ("'", '"') and value.count(value[0]) >= 2:
            value = value[1 : value.index(value[0], 1)]
        else:
            # A "#" only starts a comment after whitespace, so keys containing "#" survive.
            for i, ch in enumerate(value):
                if ch == "#" and i > 0 and value[i - 1].isspace():
                    value = value[:i].strip()
                    break
        values[name] = value
    return values


def _is_quota(status_text: str) -> bool:
    """Tell an out-of-credit 429 from a plain rate limit by the provider's wording."""
    t = status_text.lower()
    if "insufficient_quota" in t or "no credits" in t:
        return True
    # Gemini uses RESOURCE_EXHAUSTED for both. A per-minute quota recovers on its own.
    return "resource_exhausted" in t and "billing" in t and "perminute" not in t.replace(" ", "")


def _retry_after(resp: httpx.Response) -> float | None:
    """Read how long the provider wants us to wait, in seconds.

    The Retry-After header wins. Gemini sends no header and puts a ``"3s"`` style
    ``retryDelay`` in the error details instead. Dates and junk return None, which
    we treat as 'too long'.
    """
    try:
        return float(resp.headers["retry-after"])
    except (KeyError, ValueError):
        pass
    try:
        for item in resp.json()["error"]["details"]:
            delay = item.get("retryDelay")
            if isinstance(delay, str) and delay.endswith("s"):
                return float(delay[:-1])
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _as_int(value: Any) -> int:
    """Turn a usage figure into an int, using 0 when the provider sent something odd."""
    try:
        return int(value or 0)
    except (ValueError, TypeError):
        return 0


def _strip_fence(text: str) -> str:
    """Remove a leading and trailing Markdown code fence, which Gemini sometimes adds."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.removesuffix("```")
    return text.strip()


class LLMClient:
    """Sends one JSON-mode chat request and returns the parsed reply."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str = "",
        model: str = DEFAULT_MODEL,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        rpm: float = DEFAULT_RPM,
        enabled: bool = True,
        mode: str = "auto",
        cache: ReplayCache | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Set up the client. ``rpm`` of 0 turns pacing off; ``transport`` is for tests."""
        if mode not in MODES:
            raise ValueError(f"NUSHOP_LLM_MODE must be one of {', '.join(MODES)}; got {mode!r}")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.rpm = rpm
        self.enabled = enabled
        self.mode = mode
        self.write_cache = True
        self.cache = cache or ReplayCache()
        self.host = urlparse(base_url).hostname or ""
        self._transport = transport

    @classmethod
    def from_env(cls) -> LLMClient:
        """Build a client from LLM_* variables, reading the repo's ``.env`` for gaps.

        Variables already set in the real environment win over the file, even an
        empty LLM_API_KEY, so a blank export is a deliberate way to switch the key off.
        """
        env = {**_load_dotenv(REPO_ROOT / ".env"), **os.environ}
        return cls(
            env.get("LLM_BASE_URL") or DEFAULT_BASE_URL,
            env.get("LLM_API_KEY", ""),
            env.get("LLM_MODEL") or DEFAULT_MODEL,
            timeout_s=float(env.get("LLM_TIMEOUT_S") or DEFAULT_TIMEOUT_S),
            rpm=float(env.get("LLM_RPM") or DEFAULT_RPM),
            enabled=env.get("NUSHOP_LLM", "on").strip().lower() not in _OFF_VALUES,
            mode=env.get("NUSHOP_LLM_MODE") or "auto",
        )

    def complete_json(
        self, system: str, user: str, *, schema_hint: str | dict[str, Any] | None = None
    ) -> LLMReply:
        """Ask the model for a JSON object and return it parsed.

        ``schema_hint`` is appended to the system prompt, so it is part of the cache key.
        The key is model + system + user and nothing else. There is no separate prompt
        version, so a prompt change only misses the cache if the version string sits
        inside the system prompt text. The base URL is not in the key either.
        Raises LLMUnavailable when there is no usable reply.
        """
        if not self.enabled:
            raise self._unavailable("disabled")
        if schema_hint is not None:
            hint = schema_hint if isinstance(schema_hint, str) else json.dumps(schema_hint)
            system = f"{system}\n\nReply with a single JSON object shaped like: {hint}"

        key = cache_key(self.model, system, user)
        if self.mode != "live":
            entry = self.cache.get(key)
            if entry is not None:
                return self._from_cache(entry)
            if self.mode == "replay":
                raise self._unavailable("replay_miss", "no cached reply for this prompt")

        if not self.api_key:
            raise self._unavailable("no_key")
        if _circuit_error:
            raise self._unavailable(_circuit_error, "circuit open; skipping the network")

        reply = self._call_with_retry(system, user)
        if self.write_cache:
            try:
                self.cache.put(key, reply)
            except OSError:
                # A failed cache write must not throw away a good reply.
                pass
        return reply

    def _from_cache(self, entry: dict[str, Any]) -> LLMReply:
        """Turn a stored entry back into a reply."""
        return LLMReply(
            parsed=entry["parsed"],
            raw=entry.get("raw", ""),
            tokens_in=int(entry.get("tokens_in", 0)),
            tokens_out=int(entry.get("tokens_out", 0)),
            latency_ms=0.0,
            retries=0,
            model=entry.get("model", self.model),
            host=self.host,
            cache_hit=True,
        )

    def _call_with_retry(self, system: str, user: str) -> LLMReply:
        """Try once, and once more if the failure was a timeout, 5xx, bad JSON or short 429.

        The retry is skipped when its wait plus a full timeout would run past
        TOTAL_BUDGET_S. Pacing happens first, so it is not part of the latency or the budget.
        """
        self._pace()
        started = time.perf_counter()
        retries = 0
        while True:
            try:
                reply = self._send(system, user)
            except _Retry as r:
                elapsed = time.perf_counter() - started
                if retries == 1 or elapsed + r.wait + self.timeout_s > TOTAL_BUDGET_S:
                    raise self._unavailable(r.error_class, r.detail) from None
                retries = 1
                if r.wait:
                    time.sleep(r.wait)
                continue
            reply.retries = retries
            reply.latency_ms = round((time.perf_counter() - started) * 1000, 1)
            return reply

    def _send(self, system: str, user: str) -> LLMReply:
        """Make one HTTP request. Raises _Retry for retryable failures, LLMUnavailable otherwise."""
        global _circuit_error
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0,
            "max_tokens": 600,
            "response_format": {"type": "json_object"},
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        # A short connect limit keeps one attempt from using the budget on a dead host.
        timeout = httpx.Timeout(self.timeout_s, connect=min(3.0, self.timeout_s))
        try:
            with httpx.Client(timeout=timeout, transport=self._transport) as http:
                resp = http.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
        except httpx.TimeoutException:
            raise _Retry("timeout", f"no reply within {self.timeout_s}s") from None
        except httpx.HTTPError as exc:
            raise self._unavailable("network", type(exc).__name__) from None

        status = resp.status_code
        if status in (401, 403):
            _circuit_error = "auth"
            raise self._unavailable("auth", f"HTTP {status}")
        if status == 429:
            if _is_quota(resp.text):
                _circuit_error = "quota"
                raise self._unavailable("quota", "HTTP 429")
            wait = _retry_after(resp)
            if wait is None or wait > MAX_RETRY_AFTER_S:
                raise self._unavailable("rate_limited", "HTTP 429")
            raise _Retry("rate_limited", "HTTP 429", wait=wait)
        if status >= 500:
            raise _Retry("server", f"HTTP {status}")
        if status == 400 and ("API_KEY_INVALID" in resp.text or "API key not valid" in resp.text):
            # Gemini reports a bad key as a 400, not a 401.
            _circuit_error = "auth"
            raise self._unavailable("auth", "HTTP 400 invalid key")
        if status >= 400:
            # A bad model name or URL: retrying the same request cannot help. The body
            # is left out of the detail because providers sometimes echo the request.
            raise self._unavailable("server", f"HTTP {status}")
        return self._parse(resp)

    def _parse(self, resp: httpx.Response) -> LLMReply:
        """Pull the JSON object and token counts out of a 2xx chat response."""
        try:
            data = resp.json()
            raw = data["choices"][0]["message"]["content"]
            parsed = json.loads(_strip_fence(raw))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise _Retry("bad_json", "reply was not a JSON object") from None
        if not isinstance(parsed, dict):
            raise _Retry("bad_json", "reply was not a JSON object")
        usage = data.get("usage") or {}
        return LLMReply(
            parsed=parsed,
            raw=raw,
            tokens_in=_as_int(usage.get("prompt_tokens")),
            tokens_out=_as_int(usage.get("completion_tokens")),
            latency_ms=0.0,
            retries=0,
            model=str(data.get("model") or self.model),
            host=self.host,
        )

    def _pace(self) -> None:
        """Sleep long enough that calls in this process stay under LLM_RPM."""
        global _last_call_at
        if self.rpm > 0 and _last_call_at is not None:
            gap = 60.0 / self.rpm - (time.monotonic() - _last_call_at)
            if gap > 0:
                time.sleep(gap)
        _last_call_at = time.monotonic()

    def _unavailable(self, error_class: str, detail: str = "") -> LLMUnavailable:
        """Build an LLMUnavailable whose text has the key removed and is cut short."""
        if self.api_key:
            detail = detail.replace(self.api_key, "***")
        return LLMUnavailable(error_class, " ".join(detail.split())[:_MAX_DETAIL])

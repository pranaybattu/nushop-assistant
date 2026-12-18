"""Tests for the LLM client and replay cache. No real network: httpx.MockTransport only."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from nushop.llm import LLMClient, LLMUnavailable
from nushop.llm import client as client_mod
from nushop.llm.cache import ReplayCache

KEY = "sk-test-SECRET-1234567890"


def ok_response(content: str = '{"ok": true}') -> httpx.Response:
    """A normal chat/completions reply with token usage."""
    return httpx.Response(
        200,
        json={
            "model": "test-model",
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5},
        },
    )


class Script:
    """A transport handler that plays back one response (or exception) per request."""

    def __init__(self, *steps: httpx.Response | Exception) -> None:
        """Store the steps in order."""
        self.steps = list(steps)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Record the request, then return or raise the next step."""
        self.requests.append(request)
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Close the circuit before each test and record sleeps instead of waiting."""
    client_mod.reset_circuit()
    slept: list[float] = []
    monkeypatch.setattr(client_mod.time, "sleep", slept.append)
    return slept


def make_client(
    tmp_path, handler: Callable[[httpx.Request], httpx.Response], **kw
) -> LLMClient:
    """A client wired to the scripted transport, with pacing off and a temp cache."""
    kw.setdefault("api_key", KEY)
    kw.setdefault("mode", "live")
    kw.setdefault("rpm", 0)
    return LLMClient(
        "https://llm.example.com/v1/",
        model="test-model",
        cache=ReplayCache(tmp_path / "replay"),
        transport=httpx.MockTransport(handler),
        **kw,
    )


def test_happy_path_counts_tokens(tmp_path):
    script = Script(ok_response())
    reply = make_client(tmp_path, script).complete_json("Return JSON.", "go")
    assert reply.parsed == {"ok": True}
    assert (reply.tokens_in, reply.tokens_out) == (12, 5)
    assert reply.retries == 0 and not reply.cache_hit
    assert reply.host == "llm.example.com" and reply.model == "test-model"
    req = script.requests[0]
    assert str(req.url) == "https://llm.example.com/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(req.content)
    assert body["temperature"] == 0
    assert body["response_format"] == {"type": "json_object"}
    assert KEY not in req.content.decode()


def test_timeout_then_success(tmp_path):
    script = Script(httpx.ReadTimeout("slow"), ok_response())
    reply = make_client(tmp_path, script).complete_json("s", "u")
    assert reply.retries == 1 and reply.parsed == {"ok": True}


def test_two_timeouts_raise(tmp_path):
    script = Script(httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"))
    with pytest.raises(LLMUnavailable) as exc:
        make_client(tmp_path, script).complete_json("s", "u")
    assert exc.value.error_class == "timeout"
    assert len(script.requests) == 2


def test_429_retry_after_then_success(tmp_path, fresh_state):
    limited = httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "slow down"})
    reply = make_client(tmp_path, Script(limited, ok_response())).complete_json("s", "u")
    assert reply.retries == 1
    assert fresh_state == [1.0]


def test_quota_does_not_retry_and_opens_circuit(tmp_path):
    quota = httpx.Response(429, json={"error": {"code": "insufficient_quota"}})
    script = Script(quota)
    client = make_client(tmp_path, script)
    with pytest.raises(LLMUnavailable) as exc:
        client.complete_json("s", "u")
    assert exc.value.error_class == "quota"
    assert len(script.requests) == 1
    assert client_mod.circuit_error() == "quota"
    # The next call must not touch the network (the script is now empty).
    with pytest.raises(LLMUnavailable) as again:
        client.complete_json("other", "u")
    assert again.value.error_class == "quota"
    assert len(script.requests) == 1


def test_401_is_auth_and_opens_circuit(tmp_path):
    script = Script(httpx.Response(401, json={"error": "bad key"}))
    with pytest.raises(LLMUnavailable) as exc:
        make_client(tmp_path, script).complete_json("s", "u")
    assert exc.value.error_class == "auth"
    assert len(script.requests) == 1
    assert client_mod.circuit_error() == "auth"


def test_bad_json_then_good(tmp_path):
    script = Script(ok_response("not json at all"), ok_response())
    reply = make_client(tmp_path, script).complete_json("s", "u")
    assert reply.retries == 1 and reply.parsed == {"ok": True}


def test_key_never_in_exception_text(tmp_path):
    echoing = httpx.Response(400, text=f"bad request for key {KEY}")
    with pytest.raises(LLMUnavailable) as exc:
        make_client(tmp_path, Script(echoing)).complete_json("s", "u")
    assert KEY not in str(exc.value)
    assert str(exc.value) == "server: HTTP 400"
    assert exc.value.__cause__ is None


def test_replay_miss_raises_without_network(tmp_path):
    script = Script()
    client = make_client(tmp_path, script, mode="replay")
    with pytest.raises(LLMUnavailable) as exc:
        client.complete_json("s", "u")
    assert exc.value.error_class == "replay_miss"
    assert script.requests == []


def test_live_writes_cache_and_replay_reads_it(tmp_path):
    live = make_client(tmp_path, Script(ok_response()), mode="live")
    live.complete_json("sys", "usr")
    files = list((tmp_path / "replay").glob("*.json"))
    assert len(files) == 1
    stored = files[0].read_text()
    assert KEY not in stored and "authorization" not in stored.lower()
    assert json.loads(stored)["tokens_in"] == 12

    script = Script()
    replay = make_client(tmp_path, script, mode="replay", api_key="")
    hit = replay.complete_json("sys", "usr")
    assert hit.cache_hit and hit.parsed == {"ok": True}
    assert (hit.tokens_in, hit.tokens_out, hit.model) == (12, 5, "test-model")
    assert script.requests == []


GEMINI_BAD_KEY = {
    "error": {
        "code": 400,
        "message": "API key not valid. Please pass a valid API key.",
        "status": "INVALID_ARGUMENT",
        "details": [{"reason": "API_KEY_INVALID"}],
    }
}


def test_gemini_bad_key_is_auth_and_opens_circuit(tmp_path):
    script = Script(httpx.Response(400, json=GEMINI_BAD_KEY))
    with pytest.raises(LLMUnavailable) as exc:
        make_client(tmp_path, script).complete_json("s", "u")
    assert exc.value.error_class == "auth"
    assert str(exc.value) == "auth: HTTP 400 invalid key"
    assert "not valid" not in str(exc.value)
    assert len(script.requests) == 1
    assert client_mod.circuit_error() == "auth"


def test_other_400_keeps_body_out_of_the_detail(tmp_path):
    script = Script(httpx.Response(400, text="model foo not found, secret-ish body"))
    with pytest.raises(LLMUnavailable) as exc:
        make_client(tmp_path, script).complete_json("s", "u")
    assert exc.value.error_class == "server"
    assert "secret-ish" not in str(exc.value)
    assert client_mod.circuit_error() is None


def gemini_429(delay: str) -> httpx.Response:
    """A Gemini rate limit: the wait is in the body and there is no Retry-After header."""
    body = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}
            ],
        }
    }
    return httpx.Response(429, json=body)


def test_gemini_retry_delay_in_body_earns_the_retry(tmp_path, fresh_state):
    script = Script(gemini_429("3.5s"), ok_response())
    reply = make_client(tmp_path, script).complete_json("s", "u")
    assert reply.retries == 1 and len(script.requests) == 2
    assert fresh_state == [3.5]


def test_gemini_retry_delay_too_long_gives_up(tmp_path):
    script = Script(gemini_429("30s"))
    with pytest.raises(LLMUnavailable) as exc:
        make_client(tmp_path, script).complete_json("s", "u")
    assert exc.value.error_class == "rate_limited"
    assert len(script.requests) == 1


def test_retry_skipped_when_it_cannot_fit_the_budget(tmp_path, monkeypatch, fresh_state):
    monkeypatch.setattr(client_mod, "TOTAL_BUDGET_S", 1.0)
    limited = httpx.Response(429, headers={"Retry-After": "0.8"}, json={})
    script = Script(limited)
    with pytest.raises(LLMUnavailable) as exc:
        make_client(tmp_path, script, timeout_s=0.5).complete_json("s", "u")
    assert exc.value.error_class == "rate_limited"
    assert len(script.requests) == 1 and fresh_state == []


def test_retry_runs_when_it_fits_the_budget(tmp_path, monkeypatch, fresh_state):
    monkeypatch.setattr(client_mod, "TOTAL_BUDGET_S", 1.0)
    limited = httpx.Response(429, headers={"Retry-After": "0.2"}, json={})
    script = Script(limited, ok_response())
    reply = make_client(tmp_path, script, timeout_s=0.5).complete_json("s", "u")
    assert reply.retries == 1 and fresh_state == [0.2]


def test_pacing_is_outside_the_latency_clock(tmp_path, monkeypatch):
    clock = [100.0]

    def fake_sleep(seconds: float) -> None:
        """Move the fake clock forward instead of waiting."""
        clock[0] += seconds

    monkeypatch.setattr(client_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(client_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(client_mod.time, "perf_counter", lambda: clock[0])
    client_mod._last_call_at = clock[0]
    script = Script(ok_response())
    client = make_client(tmp_path, script, rpm=10)
    reply = client.complete_json("s", "u")
    assert clock[0] == pytest.approx(106.0)
    assert reply.latency_ms == 0.0


def test_connect_timeout_is_capped(tmp_path):
    script = Script(ok_response())
    make_client(tmp_path, script, timeout_s=8.0).complete_json("s", "u")
    timeout = script.requests[0].extensions["timeout"]
    assert timeout["connect"] == 3.0 and timeout["read"] == 8.0


def test_cache_write_failure_keeps_the_reply(tmp_path):
    blocker = tmp_path / "replay"
    blocker.write_text("a file where the cache directory should be")
    reply = make_client(tmp_path, Script(ok_response())).complete_json("s", "u")
    assert reply.parsed == {"ok": True}


def test_json_fence_is_stripped(tmp_path):
    script = Script(ok_response('```json\n{"ok": true}\n```'))
    reply = make_client(tmp_path, script).complete_json("s", "u")
    assert reply.parsed == {"ok": True} and reply.retries == 0


def test_odd_usage_values_become_zero(tmp_path):
    odd = httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": "{}"}}],
            "usage": {"prompt_tokens": "x", "completion_tokens": None},
        },
    )
    reply = make_client(tmp_path, Script(odd)).complete_json("s", "u")
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "No"])
def test_nushop_llm_off_values(monkeypatch, value):
    monkeypatch.setenv("NUSHOP_LLM", value)
    assert LLMClient.from_env().enabled is False


def test_nushop_llm_on_by_default(monkeypatch):
    monkeypatch.delenv("NUSHOP_LLM", raising=False)
    assert LLMClient.from_env().enabled is True

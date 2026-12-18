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
    return LLMClient(
        "https://llm.example.com/v1/",
        model="test-model",
        rpm=0,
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
    assert "***" in str(exc.value)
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

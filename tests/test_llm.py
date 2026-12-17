import json

import httpx
import pytest

from spend_agent.llm import (
    FakeProvider,
    GeminiProvider,
    LLMError,
    LLMResponse,
    OllamaProvider,
    from_env,
    with_retries,
)


def gemini_with(handler, **kw):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GeminiProvider("test-key", model="gemini-test", rpm=0, client=client, **kw)


def test_gemini_request_and_response_parsing():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers["x-goog-api-key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"ok": '}, {"text": "true}"}]}}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 8},
                "modelVersion": "gemini-test-001",
            },
        )

    res = gemini_with(handler).complete("sys", "hello")
    assert res == LLMResponse('{"ok": true}', 120, 8, "gemini-test-001")
    assert seen["url"].endswith("/models/gemini-test:generateContent")
    assert seen["key"] == "test-key"
    assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == "sys"


@pytest.mark.parametrize("status,retryable", [(429, True), (503, True), (400, False), (403, False)])
def test_gemini_errors_marked_retryable_correctly(status, retryable):
    provider = gemini_with(
        lambda r: httpx.Response(status, text="nope", headers={"retry-after": "7"})
    )
    with pytest.raises(LLMError) as e:
        provider.complete("s", "u")
    assert e.value.retryable is retryable
    assert e.value.retry_after == 7


def test_gemini_blocked_response_is_not_retryable():
    provider = gemini_with(
        lambda r: httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
    )
    with pytest.raises(LLMError) as e:
        provider.complete("s", "u")
    assert not e.value.retryable


def test_gemini_spaces_calls_for_free_tier():
    waits = []
    ok = httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})
    client = httpx.Client(transport=httpx.MockTransport(lambda r: ok))
    provider = GeminiProvider("k", rpm=6, client=client, sleep=waits.append)
    provider.complete("s", "u")
    provider.complete("s", "u")
    assert len(waits) == 1 and 9 < waits[0] <= 10


def test_gemini_requires_key():
    with pytest.raises(ValueError):
        GeminiProvider("")


def test_ollama_request_and_response():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"message": {"content": "{}"}, "prompt_eval_count": 50, "eval_count": 3}
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = OllamaProvider(model="gemma3:4b", client=client).complete("sys", "u")
    assert (res.text, res.input_tokens, res.output_tokens) == ("{}", 50, 3)
    assert seen["url"] == "http://localhost:11434/api/chat"
    assert seen["body"]["format"] == "json" and seen["body"]["stream"] is False
    assert seen["body"]["options"]["num_ctx"] == 8192


def test_ollama_down_is_retryable():
    def handler(request):
        raise httpx.ConnectError("refused")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError) as e:
        OllamaProvider(client=client).complete("s", "u")
    assert e.value.retryable


def test_with_retries_backs_off_then_succeeds():
    sleeps, attempts = [], []

    def call():
        attempts.append(1)
        if len(attempts) < 3:
            raise LLMError("busy", retryable=True)
        return LLMResponse("{}")

    assert with_retries(call, sleep=sleeps.append).text == "{}"
    assert sleeps == [2.0, 4.0]


def test_with_retries_honors_retry_after_and_gives_up():
    sleeps = []

    def call():
        raise LLMError("rate limited", retryable=True, retry_after=30)

    with pytest.raises(LLMError):
        with_retries(call, attempts=3, sleep=sleeps.append)
    assert sleeps == [30, 30]


def test_with_retries_does_not_retry_bad_requests():
    calls = []

    def call():
        calls.append(1)
        raise LLMError("bad request", retryable=False)

    with pytest.raises(LLMError):
        with_retries(call, sleep=lambda s: None)
    assert len(calls) == 1


def test_fake_provider_records_calls():
    fake = FakeProvider(lambda s, u: '{"x": 1}')
    assert fake.complete("s", "u").text == '{"x": 1}'
    assert fake.calls == [("s", "u")]


def test_from_env(monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "tiny")
    assert from_env("ollama").model == "tiny"
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-x")
    assert from_env("gemini").model == "gemini-x"
    with pytest.raises(ValueError):
        from_env("gpt")


def test_empty_replies_are_retryable_errors():
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"message": {"content": ""}, "done_reason": "load"})
        )
    )
    with pytest.raises(LLMError) as e:
        OllamaProvider(client=client).complete("s", "u")
    assert e.value.retryable and "empty reply" in str(e.value)
    provider = gemini_with(
        lambda r: httpx.Response(
            200, json={"candidates": [{"content": {"parts": [{"text": " "}]}}]}
        )
    )
    with pytest.raises(LLMError) as e:
        provider.complete("s", "u")
    assert e.value.retryable


def test_quota_exhausted_is_not_retried():
    body = {
        "error": {"code": 429, "message": "You exceeded your current quota, please check your plan"}
    }
    provider = gemini_with(lambda r: httpx.Response(429, json=body))
    with pytest.raises(LLMError) as e:
        provider.complete("s", "u")
    assert not e.value.retryable

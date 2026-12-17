"""LLM providers behind one small interface.

The agent only needs one operation: send a system prompt and a user prompt,
get JSON text back, and know how many tokens it cost. Each provider implements
`complete`; `with_retries` adds backoff for rate limits and server errors.

Providers:
- gemini: Google Gemini API (free tier works; set GEMINI_API_KEY)
- ollama: a local model served by Ollama (no key, no cost)
- fake:   canned answers for tests
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import httpx


@dataclass(frozen=True)
class LLMResponse:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""


class LLMError(Exception):
    """A provider call failed. `retryable` says whether trying again can help."""

    def __init__(self, message: str, retryable: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class Provider(Protocol):
    name: str
    model: str

    def complete(self, system: str, user: str) -> LLMResponse:
        """Return the model's reply, which the prompt asks to be a JSON object."""
        ...


def _raise_for_status(resp: httpx.Response, provider: str) -> None:
    if resp.status_code < 400:
        return
    retry_after = resp.headers.get("retry-after")
    retryable = resp.status_code == 429 or resp.status_code >= 500
    if resp.status_code == 429 and "quota" in resp.text.lower():
        # A used-up daily quota does not recover within a run; a per-minute limit does.
        retryable = False
    raise LLMError(
        f"{provider} HTTP {resp.status_code}: {resp.text[:300]}",
        retryable=retryable,
        retry_after=float(retry_after) if retry_after and retry_after.isdigit() else None,
    )


class GeminiProvider:
    """Gemini generateContent over REST, in JSON mode.

    The free tier allows only a few requests per minute, so calls are spaced at
    least `min_interval` seconds apart (60 / GEMINI_RPM).
    """

    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash",
        rpm: float = 5,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not api_key:
            raise ValueError("GEMINI_API_KEY is not set")
        self.api_key = api_key
        self.model = model
        self.min_interval = 60 / rpm if rpm > 0 else 0
        self.client = client or httpx.Client(timeout=60)
        self.sleep = sleep
        self._last_call = 0.0

    def complete(self, system: str, user: str) -> LLMResponse:
        wait = self._last_call + self.min_interval - time.monotonic()
        if wait > 0:
            self.sleep(wait)
        self._last_call = time.monotonic()
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        }
        try:
            resp = self.client.post(
                self.URL.format(model=self.model),
                headers={"x-goog-api-key": self.api_key},
                json=body,
            )
        except httpx.TransportError as e:
            raise LLMError(f"gemini transport error: {e}", retryable=True) from e
        _raise_for_status(resp, "gemini")
        data = resp.json()
        try:
            text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError) as e:
            reason = data.get("promptFeedback") or data.get("candidates", [{}])[0].get(
                "finishReason"
            )
            raise LLMError(f"gemini returned no text ({reason})", retryable=False) from e
        if not text.strip():
            raise LLMError("gemini returned an empty reply", retryable=True)
        usage = data.get("usageMetadata", {})
        return LLMResponse(
            text=text,
            input_tokens=usage.get("promptTokenCount", 0),
            output_tokens=usage.get("candidatesTokenCount", 0),
            model=data.get("modelVersion", self.model),
        )


class OllamaProvider:
    """A local model through Ollama's chat API, constrained to JSON output."""

    name = "ollama"

    def __init__(
        self,
        model: str = "gemma3:4b",
        host: str = "http://localhost:11434",
        client: httpx.Client | None = None,
        num_ctx: int = 8192,
        timeout: float = 600,
    ):
        self.model = model
        self.host = host.rstrip("/")
        # Ollama's default context is small (4096 tokens in practice). A prompt plus a
        # long JSON reply past that limit is cut off mid-object, so set it explicitly.
        self.num_ctx = num_ctx
        self.client = client or httpx.Client(timeout=timeout)

    def complete(self, system: str, user: str) -> LLMResponse:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "format": "json",
            "stream": False,
            "options": {"temperature": 0, "num_ctx": self.num_ctx},
        }
        try:
            resp = self.client.post(f"{self.host}/api/chat", json=body)
        except httpx.TransportError as e:
            raise LLMError(f"ollama not reachable at {self.host}: {e}", retryable=True) from e
        _raise_for_status(resp, "ollama")
        data = resp.json()
        if not data.get("message", {}).get("content", "").strip():
            # Seen under memory pressure: the runner restarts and the reply comes back
            # empty. That is a provider failure to retry, not a reply to parse.
            raise LLMError(
                f"ollama returned an empty reply (done_reason={data.get('done_reason')})",
                retryable=True,
            )
        return LLMResponse(
            text=data["message"]["content"],
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            model=self.model,
        )


# Merchants per LLM call. A small local model needs smaller batches to keep the
# prompt and reply inside its context window and its JSON well-formed.
DEFAULT_BATCH = {"gemini": 40, "ollama": 12, "fake": 40}


class FakeProvider:
    """Returns answers from a function of the prompt. Records every call."""

    name = "fake"
    model = "fake"

    def __init__(self, respond: Callable[[str, str], str]):
        self.respond = respond
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> LLMResponse:
        self.calls.append((system, user))
        text = self.respond(system, user)
        return LLMResponse(text=text, input_tokens=len(user) // 4, output_tokens=len(text) // 4)


def with_retries(
    call: Callable[[], LLMResponse],
    attempts: int = 4,
    base_delay: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, LLMError], None] | None = None,
) -> LLMResponse:
    """Retry retryable LLM errors with exponential backoff (2s, 4s, 8s ...), or the
    server's Retry-After when it sends one. Non-retryable errors raise at once."""
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except LLMError as e:
            if not e.retryable or attempt == attempts:
                raise
            if on_retry:
                on_retry(attempt, e)
            sleep(e.retry_after if e.retry_after is not None else base_delay * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


def from_env(name: str | None = None) -> Provider:
    name = name or os.environ.get("LLM_PROVIDER", "gemini")
    if name == "gemini":
        return GeminiProvider(
            api_key=os.environ.get("GEMINI_API_KEY", ""),
            model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash"),
            rpm=float(os.environ.get("GEMINI_RPM", "5")),
        )
    if name == "ollama":
        return OllamaProvider(
            model=os.environ.get("OLLAMA_MODEL", "gemma3:4b"),
            host=os.environ.get("OLLAMA_HOST", "http://localhost:11434"),
            num_ctx=int(os.environ.get("OLLAMA_NUM_CTX", "8192")),
        )
    raise ValueError(f"unknown LLM_PROVIDER {name!r}; use gemini or ollama")

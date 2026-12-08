"""Tests for GroqLLMProvider configuration, lazy init, error mapping, and optional live check."""

import os
from types import SimpleNamespace

import groq
import httpx
from pydantic import SecretStr
import pytest

from app.core.exceptions import AppError
from app.rag.llm_provider import GroqLLMProvider, LLMMessage


def test_groq_provider_initializes_lazily_without_startup_calls() -> None:
    """Provider construction must not initialize or call AsyncGroq eagerly."""
    provider = GroqLLMProvider(
        api_key=None,
        model_name="llama-3.3-70b-versatile",
        temperature=0.1,
        max_output_tokens=512,
        timeout_seconds=15.0,
    )
    assert provider.is_initialized is False
    assert provider.model_name == "llama-3.3-70b-versatile"


async def test_groq_provider_rejects_missing_or_blank_api_key() -> None:
    """Calling generate without GROQ_API_KEY should raise 503 AppError safely."""
    for bad_key in (None, SecretStr(""), SecretStr("   ")):
        provider = GroqLLMProvider(api_key=bad_key, model_name="llama-3.3-70b-versatile")
        with pytest.raises(AppError) as exc_info:
            await provider.generate(messages=[LLMMessage(role="user", content="hello")])
        assert exc_info.value.error_code == "llm_not_configured"
        assert exc_info.value.status_code == 503
        assert provider.is_initialized is False


async def test_groq_provider_returns_mocked_completion_and_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Successful Groq response should normalize content, model, and token usage."""
    captured_kwargs: dict = {}

    class FakeCompletions:
        async def create(self, **kwargs):
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                model="llama-3.3-70b-versatile",
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(content='{"answer": "ok [1]", "cited_ids": ["1"]}'),
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120),
            )

    class FakeAsyncGroq:
        def __init__(self, **kwargs) -> None:
            self.init_kwargs = kwargs
            self.chat = SimpleNamespace(completions=FakeCompletions())

        async def close(self) -> None:
            pass

    monkeypatch.setattr(groq, "AsyncGroq", FakeAsyncGroq)

    provider = GroqLLMProvider(
        api_key=SecretStr("gsk_test_secret_12345"),
        model_name="llama-3.3-70b-versatile",
        temperature=0.2,
        max_output_tokens=800,
        timeout_seconds=20.0,
    )
    result = await provider.generate(
        messages=[
            LLMMessage(role="system", content="sys"),
            LLMMessage(role="user", content="usr"),
        ],
        json_mode=True,
    )

    assert provider.is_initialized is True
    assert result.content == '{"answer": "ok [1]", "cited_ids": ["1"]}'
    assert result.model == "llama-3.3-70b-versatile"
    assert result.usage == {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
    assert captured_kwargs["response_format"] == {"type": "json_object"}
    assert captured_kwargs["temperature"] == 0.2
    assert captured_kwargs["max_completion_tokens"] == 800
    await provider.close()
    assert provider.is_initialized is False


@pytest.mark.parametrize(
    ("exc_factory", "expected_status", "expected_code"),
    [
        (
            lambda req: groq.APITimeoutError(request=req),
            504,
            "llm_timeout",
        ),
        (
            lambda req: groq.RateLimitError(
                "rate limit",
                response=httpx.Response(429, request=req),
                body=None,
            ),
            429,
            "llm_rate_limited",
        ),
        (
            lambda req: groq.AuthenticationError(
                "invalid api key gsk_test_secret_12345",
                response=httpx.Response(401, request=req),
                body=None,
            ),
            503,
            "llm_authentication_failed",
        ),
        (
            lambda req: groq.APIStatusError(
                "upstream error",
                response=httpx.Response(500, request=req),
                body=None,
            ),
            502,
            "llm_provider_error",
        ),
    ],
)
async def test_groq_provider_maps_sdk_failures_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch,
    exc_factory,
    expected_status: int,
    expected_code: str,
) -> None:
    """SDK timeout, rate-limit, auth, and status errors should map cleanly without leaking keys."""
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")

    class FailingCompletions:
        async def create(self, **kwargs):
            raise exc_factory(req)

    class FakeAsyncGroq:
        def __init__(self, **kwargs) -> None:
            self.chat = SimpleNamespace(completions=FailingCompletions())

        async def close(self) -> None:
            pass

    monkeypatch.setattr(groq, "AsyncGroq", FakeAsyncGroq)

    secret = "gsk_test_secret_12345"
    provider = GroqLLMProvider(api_key=SecretStr(secret))

    with pytest.raises(AppError) as exc_info:
        await provider.generate(messages=[LLMMessage(role="user", content="hi")])

    assert exc_info.value.status_code == expected_status
    assert exc_info.value.error_code == expected_code
    assert secret not in exc_info.value.message


@pytest.mark.skipif(
    os.getenv("RUN_REAL_GROQ_TEST") != "1" or not os.getenv("GROQ_API_KEY"),
    reason="Set RUN_REAL_GROQ_TEST=1 and GROQ_API_KEY to run live Groq integration test.",
)
async def test_real_groq_provider_live_completion() -> None:
    """Optional live Groq API verification when explicitly enabled."""
    provider = GroqLLMProvider(
        api_key=SecretStr(os.environ["GROQ_API_KEY"]),
        model_name=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
        max_output_tokens=64,
        timeout_seconds=20.0,
    )
    try:
        res = await provider.generate(
            messages=[
                LLMMessage(role="system", content="Reply briefly."),
                LLMMessage(role="user", content="Say 'RepoSage OK'."),
            ]
        )
        assert len(res.content) > 0
    finally:
        await provider.close()


async def test_groq_provider_discovers_fallback_chat_model_on_404_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When configured model returns 404 model_not_found, discover an active chat model cleanly."""
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    called_models: list[str] = []
    list_calls = 0

    class FakeModels:
        async def list(self):
            nonlocal list_calls
            list_calls += 1
            return SimpleNamespace(
                data=[
                    SimpleNamespace(id="whisper-large-v3", active=True),
                    SimpleNamespace(id="meta-llama/llama-prompt-guard-2-86m", active=True),
                    SimpleNamespace(id="canopylabs/orpheus-v1-english", active=True),
                    SimpleNamespace(id="openai/gpt-oss-safeguard-20b", active=True),
                    SimpleNamespace(id="openai/gpt-oss-120b", active=True),
                    SimpleNamespace(id="qwen/qwen3.8-27b", active=True),
                ]
            )

    class FakeCompletions:
        async def create(self, **kwargs):
            model = kwargs["model"]
            called_models.append(model)
            if model == "llama-3.3-70b-versatile":
                raise groq.NotFoundError(
                    "The model `llama-3.3-70b-versatile` does not exist",
                    response=httpx.Response(404, request=req),
                    body={"error": {"code": "model_not_found", "message": "Model missing"}},
                )
            return SimpleNamespace(
                model=model,
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(content='{"answer": "ok [1]"}'),
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    class FakeAsyncGroq:
        def __init__(self, **kwargs) -> None:
            self.models = FakeModels()
            self.chat = SimpleNamespace(completions=FakeCompletions())

        async def close(self) -> None:
            pass

    monkeypatch.setattr(groq, "AsyncGroq", FakeAsyncGroq)

    provider = GroqLLMProvider(
        api_key=SecretStr("gsk_test_secret_12345"),
        model_name="llama-3.3-70b-versatile",
    )
    res1 = await provider.generate(
        messages=[LLMMessage(role="user", content="hello")],
        json_mode=True,
    )
    res2 = await provider.generate(
        messages=[LLMMessage(role="user", content="again")],
        json_mode=True,
    )

    assert res1.model == "openai/gpt-oss-120b"
    assert res2.model == "openai/gpt-oss-120b"
    assert provider.model_name == "openai/gpt-oss-120b"
    assert list_calls == 1
    assert called_models == ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "openai/gpt-oss-120b"]


async def test_groq_provider_raises_specific_error_when_model_not_found_and_no_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """404 NotFoundError without active fallback must raise llm_model_not_found without leaking keys."""
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")

    class EmptyModels:
        async def list(self):
            return SimpleNamespace(data=[SimpleNamespace(id="whisper-large-v3", active=True)])

    class FailingCompletions:
        async def create(self, **kwargs):
            raise groq.NotFoundError(
                "missing model",
                response=httpx.Response(404, request=req),
                body={"error": {"code": "model_not_found", "message": "Unknown model"}},
            )

    class FakeAsyncGroq:
        def __init__(self, **kwargs) -> None:
            self.models = EmptyModels()
            self.chat = SimpleNamespace(completions=FailingCompletions())

        async def close(self) -> None:
            pass

    monkeypatch.setattr(groq, "AsyncGroq", FakeAsyncGroq)

    secret = "gsk_test_secret_99999"
    provider = GroqLLMProvider(api_key=SecretStr(secret), model_name="llama-3.3-70b-versatile")
    with pytest.raises(AppError) as exc_info:
        await provider.generate(messages=[LLMMessage(role="user", content="hi")])

    assert exc_info.value.status_code == 503
    assert exc_info.value.error_code == "llm_model_not_found"
    assert secret not in exc_info.value.message


async def test_groq_provider_recovers_json_validate_failed_and_maps_bad_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """json_validate_failed recovers cleanly; non-JSON 400 surfaces llm_bad_request instead of opaque 502."""
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    seen_calls: list[dict] = []

    class RecoveringCompletions:
        async def create(self, **kwargs):
            seen_calls.append(kwargs)
            if kwargs.get("response_format") == {"type": "json_object"} and kwargs.get(
                "max_completion_tokens", 0
            ) < 2048:
                raise groq.BadRequestError(
                    "json validate failed",
                    response=httpx.Response(400, request=req),
                    body={"error": {"code": "json_validate_failed", "message": "Failed to generate JSON"}},
                )
            if kwargs.get("messages", [{}])[0].get("content") == "trigger-bad-request":
                raise groq.BadRequestError(
                    "bad param",
                    response=httpx.Response(400, request=req),
                    body={"error": {"code": "invalid_request_error", "message": "Unsupported param"}},
                )
            return SimpleNamespace(
                model=kwargs["model"],
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content='{"ok": true}'))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    class FakeAsyncGroq:
        def __init__(self, **kwargs) -> None:
            self.chat = SimpleNamespace(completions=RecoveringCompletions())

        async def close(self) -> None:
            pass

    monkeypatch.setattr(groq, "AsyncGroq", FakeAsyncGroq)

    provider = GroqLLMProvider(api_key=SecretStr("gsk_test_secret_12345"), model_name="qwen/qwen3.8-27b")
    ok_res = await provider.generate(
        messages=[LLMMessage(role="user", content="json")],
        json_mode=True,
    )
    assert ok_res.content == '{"ok": true}'
    assert seen_calls[0]["max_completion_tokens"] == 1024
    assert seen_calls[1]["max_completion_tokens"] == 2048

    with pytest.raises(AppError) as bad_exc:
        await provider.generate(
            messages=[LLMMessage(role="user", content="trigger-bad-request")],
            json_mode=False,
        )
    assert bad_exc.value.status_code == 502
    assert bad_exc.value.error_code == "llm_bad_request"


async def test_groq_provider_retries_rate_limit_with_retry_after_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """429 with bounded Retry-After waits once and completes cleanly."""
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    attempts = 0
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    class FlakyRateLimitCompletions:
        async def create(self, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise groq.RateLimitError(
                    "rate limit",
                    response=httpx.Response(429, request=req, headers={"retry-after": "0.1"}),
                    body=None,
                )
            return SimpleNamespace(
                model=kwargs["model"],
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="recovered"))],
                usage=SimpleNamespace(prompt_tokens=5, completion_tokens=5, total_tokens=10),
            )

    class FakeAsyncGroq:
        def __init__(self, **kwargs) -> None:
            self.chat = SimpleNamespace(completions=FlakyRateLimitCompletions())

        async def close(self) -> None:
            pass

    monkeypatch.setattr(groq, "AsyncGroq", FakeAsyncGroq)
    monkeypatch.setattr("app.rag.llm_provider.asyncio.sleep", fake_sleep)

    provider = GroqLLMProvider(api_key=SecretStr("gsk_test_secret_12345"), model_name="qwen/qwen3.8-27b")
    res = await provider.generate(messages=[LLMMessage(role="user", content="hi")])
    assert res.content == "recovered"
    assert attempts == 2
    assert slept == [pytest.approx(0.6)]

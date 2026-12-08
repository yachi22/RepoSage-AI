"""Modular asynchronous LLM provider abstraction and Groq SDK implementation."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
import re
from typing import Any, Literal, Protocol

from fastapi import status
import groq
from pydantic import SecretStr

from app.core.exceptions import AppError
from app.core.logging import get_logger, scrub_log_secrets

logger = get_logger(__name__)

_PREFERRED_FALLBACK_CHAT_MODELS: tuple[str, ...] = (
    "llama-3.3-70b-versatile",
    "llama-3.1-70b-versatile",
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "qwen-qwq-32b",
    "deepseek-r1-distill-llama-70b",
    "llama-3.1-8b-instant",
    "openai/gpt-oss-20b",
    "gemma2-9b-it",
)

_NON_CHAT_MODEL_MARKERS: tuple[str, ...] = (
    "whisper",
    "orpheus",
    "tts",
    "prompt-guard",
    "safeguard",
    "-guard",
    "moderation",
)


def _extract_safe_groq_error_detail(exc: groq.APIStatusError) -> tuple[str | None, str]:
    """Extract scrubbed upstream error code and message without ever leaking secrets."""
    code: str | None = None
    detail = ""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err_obj = body.get("error") if isinstance(body.get("error"), dict) else body
        raw_code = err_obj.get("code") or err_obj.get("type")
        if raw_code:
            code = str(raw_code).strip()
        raw_msg = err_obj.get("message")
        if raw_msg:
            detail = str(raw_msg).strip()
    if not detail:
        detail = str(exc).strip()
    return code, scrub_log_secrets(detail)[:300]


def _select_fallback_chat_model(
    available_model_ids: Sequence[str],
    *,
    excluded_model: str,
) -> str | None:
    """Choose the best active chat-completion model from a Groq account model listing."""
    candidates = [
        mid.strip()
        for mid in available_model_ids
        if mid
        and mid.strip() != excluded_model
        and not any(marker in mid.lower() for marker in _NON_CHAT_MODEL_MARKERS)
    ]
    if not candidates:
        return None
    candidate_set = set(candidates)
    for preferred in _PREFERRED_FALLBACK_CHAT_MODELS:
        if preferred in candidate_set:
            return preferred
    return sorted(candidates)[0]


_DURATION_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m)")


def _parse_rate_limit_wait_seconds(exc: groq.RateLimitError) -> float | None:
    """Parse bounded Retry-After / reset-tokens duration when present on 429 responses."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None

    retry_after = headers.get("retry-after")
    if retry_after is not None:
        try:
            seconds = float(str(retry_after).strip())
            if 0.0 <= seconds <= 35.0:
                return seconds + 0.5
            return None
        except ValueError:
            pass

    reset_tokens = headers.get("x-ratelimit-reset-tokens")
    if reset_tokens:
        total = 0.0
        matched = False
        for num_str, unit in _DURATION_TOKEN_RE.findall(str(reset_tokens).lower()):
            matched = True
            val = float(num_str)
            if unit == "ms":
                total += val / 1000.0
            elif unit == "m":
                total += val * 60.0
            else:
                total += val
        if matched and 0.0 <= total <= 35.0:
            return total + 0.5
    return None


@dataclass(frozen=True, slots=True)
class LLMMessage:
    """Single role-tagged message sent to an LLM chat completion provider."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class LLMCompletionResult:
    """Normalized completion payload returned by any LLM provider."""

    content: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str | None = None


class LLMProviderProtocol(Protocol):
    """Replaceable interface for chat-completion LLM providers."""

    @property
    def model_name(self) -> str: ...

    async def generate(
        self,
        *,
        messages: Sequence[LLMMessage],
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMCompletionResult: ...

    async def close(self) -> None: ...


class GroqLLMProvider:
    """Lazy-initializing async Groq LLM client wrapper with safe error handling."""

    def __init__(
        self,
        *,
        api_key: SecretStr | None,
        model_name: str = "llama-3.3-70b-versatile",
        temperature: float = 0.1,
        max_output_tokens: int = 1024,
        timeout_seconds: float = 30.0,
        enable_model_fallback: bool = True,
    ) -> None:
        self._api_key = api_key
        self._model_name = model_name.strip()
        self._active_model_name = self._model_name
        self._temperature = temperature
        self._max_output_tokens = max_output_tokens
        self._timeout_seconds = timeout_seconds
        self._enable_model_fallback = enable_model_fallback
        self._fallback_attempted = False
        self._client: groq.AsyncGroq | None = None

    @property
    def model_name(self) -> str:
        return self._active_model_name

    @property
    def is_initialized(self) -> bool:
        """Return True when the underlying AsyncGroq client has been constructed."""
        return self._client is not None

    def _validate_config(self) -> str:
        if not self._model_name:
            raise AppError(
                message="Groq model name is not configured.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="llm_invalid_config",
            )
        raw_key = self._api_key.get_secret_value().strip() if self._api_key else ""
        if not raw_key:
            raise AppError(
                message="Groq API key is not configured. Set GROQ_API_KEY in the server environment.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="llm_not_configured",
            )
        return raw_key

    def _get_client(self) -> groq.AsyncGroq:
        if self._client is not None:
            return self._client
        api_key = self._validate_config()
        self._client = groq.AsyncGroq(
            api_key=api_key,
            timeout=self._timeout_seconds,
            max_retries=0,
        )
        return self._client

    async def _discover_fallback_model(
        self,
        client: groq.AsyncGroq,
        *,
        failed_model: str,
    ) -> str | None:
        """Query available Groq account models once when configured model returns 404."""
        if not self._enable_model_fallback or self._fallback_attempted:
            return None
        self._fallback_attempted = True
        models_resource = getattr(client, "models", None)
        if models_resource is None or not hasattr(models_resource, "list"):
            return None
        try:
            listing = await models_resource.list()
            items = getattr(listing, "data", None) or []
            active_ids = [
                str(item.id)
                for item in items
                if getattr(item, "id", None) and getattr(item, "active", True) is not False
            ]
            fallback = _select_fallback_chat_model(active_ids, excluded_model=failed_model)
            if fallback:
                logger.warning(
                    "Configured Groq model '%s' is unavailable on this account; switching to available model '%s'.",
                    failed_model,
                    fallback,
                )
                self._active_model_name = fallback
            return fallback
        except Exception as exc:
            logger.warning("Groq fallback model discovery failed: %s", type(exc).__name__)
            return None

    async def _create_completion(
        self,
        client: groq.AsyncGroq,
        *,
        base_kwargs: dict[str, Any],
        json_mode: bool,
        auto_budget_ok: bool = True,
        rate_limit_retries: int = 0,
    ):
        """Invoke chat completions with one-time 404 model discovery, 429 wait, and JSON-mode recovery."""
        request_kwargs = dict(base_kwargs)
        if (
            auto_budget_ok
            and json_mode
            and "gpt-oss" in self._active_model_name.lower()
            and int(request_kwargs.get("max_completion_tokens") or 0) < 2048
        ):
            request_kwargs["max_completion_tokens"] = 2048

        try:
            return await client.chat.completions.create(
                model=self._active_model_name,
                **request_kwargs,
            )
        except groq.RateLimitError as exc:
            wait_seconds = (
                None if rate_limit_retries >= 2 else _parse_rate_limit_wait_seconds(exc)
            )
            if wait_seconds is None:
                raise
            logger.warning(
                "Groq rate limit reached on model '%s'; waiting %.2fs before retry %d/2.",
                self._active_model_name,
                wait_seconds,
                rate_limit_retries + 1,
            )
            await asyncio.sleep(wait_seconds)
            return await self._create_completion(
                client,
                base_kwargs=base_kwargs,
                json_mode=json_mode,
                auto_budget_ok=auto_budget_ok,
                rate_limit_retries=rate_limit_retries + 1,
            )
        except groq.NotFoundError as exc:
            err_code, detail = _extract_safe_groq_error_detail(exc)
            logger.warning(
                "Groq model '%s' returned 404 (%s): %s",
                self._active_model_name,
                err_code or "model_not_found",
                detail,
            )
            fallback_model = await self._discover_fallback_model(
                client, failed_model=self._active_model_name
            )
            if not fallback_model:
                raise AppError(
                    message=(
                        f"Configured Groq model '{self._active_model_name}' is not available "
                        f"on this account. {detail}"
                    ).strip(),
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    error_code="llm_model_not_found",
                ) from exc
            return await self._create_completion(
                client,
                base_kwargs=base_kwargs,
                json_mode=json_mode,
                auto_budget_ok=auto_budget_ok,
                rate_limit_retries=rate_limit_retries,
            )
        except groq.BadRequestError as exc:
            err_code, detail = _extract_safe_groq_error_detail(exc)
            if not (json_mode and err_code == "json_validate_failed"):
                raise
            logger.warning(
                "Groq strict json_object validation failed on model '%s'; retrying safely: %s",
                self._active_model_name,
                detail,
            )
            current_max = int(request_kwargs.get("max_completion_tokens") or 1024)
            if current_max < 2048:
                expanded_kwargs = {**request_kwargs, "max_completion_tokens": 2048}
                try:
                    return await client.chat.completions.create(
                        model=self._active_model_name,
                        **expanded_kwargs,
                    )
                except groq.BadRequestError as retry_exc:
                    retry_code, _ = _extract_safe_groq_error_detail(retry_exc)
                    if retry_code != "json_validate_failed":
                        raise
            relaxed_kwargs = {
                k: v for k, v in request_kwargs.items() if k != "response_format"
            }
            if current_max < 2048:
                relaxed_kwargs["max_completion_tokens"] = 2048
            return await client.chat.completions.create(
                model=self._active_model_name,
                **relaxed_kwargs,
            )

    async def generate(
        self,
        *,
        messages: Sequence[LLMMessage],
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMCompletionResult:
        """Execute an asynchronous chat completion request against Groq."""
        if not messages:
            raise AppError(
                message="At least one LLM message is required.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_llm_messages",
            )

        client = self._get_client()
        payload_messages: list[dict[str, str]] = [
            {"role": msg.role, "content": msg.content} for msg in messages
        ]

        base_kwargs: dict[str, Any] = {
            "messages": payload_messages,
            "temperature": self._temperature if temperature is None else temperature,
            "max_completion_tokens": (
                self._max_output_tokens if max_tokens is None else max_tokens
            ),
        }
        if json_mode:
            base_kwargs["response_format"] = {"type": "json_object"}

        try:
            completion = await self._create_completion(
                client,
                base_kwargs=base_kwargs,
                json_mode=json_mode,
                auto_budget_ok=(max_tokens is None),
            )
        except AppError:
            raise
        except groq.APITimeoutError as exc:
            logger.warning("Groq completion timed out after %.1fs", self._timeout_seconds)
            raise AppError(
                message=f"LLM request timed out after {self._timeout_seconds:.0f}s. Please try again.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                error_code="llm_timeout",
            ) from exc
        except groq.RateLimitError as exc:
            logger.warning("Groq API rate limit reached")
            raise AppError(
                message="LLM provider rate limit exceeded. Please wait and retry.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                error_code="llm_rate_limited",
            ) from exc
        except groq.AuthenticationError as exc:
            logger.error("Groq API authentication failed (invalid or revoked key)")
            raise AppError(
                message="LLM provider authentication failed. Verify GROQ_API_KEY configuration.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="llm_authentication_failed",
            ) from exc
        except groq.PermissionDeniedError as exc:
            err_code, detail = _extract_safe_groq_error_detail(exc)
            logger.error("Groq API permission denied (%s): %s", err_code or "forbidden", detail)
            raise AppError(
                message="LLM provider rejected request due to account permissions.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="llm_permission_denied",
            ) from exc
        except groq.NotFoundError as exc:
            err_code, detail = _extract_safe_groq_error_detail(exc)
            logger.warning(
                "Groq model '%s' not found (%s): %s",
                self._active_model_name,
                err_code or "model_not_found",
                detail,
            )
            raise AppError(
                message=(
                    f"Groq model '{self._active_model_name}' was not found or is inaccessible: {detail}"
                ),
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="llm_model_not_found",
            ) from exc
        except groq.BadRequestError as exc:
            err_code, detail = _extract_safe_groq_error_detail(exc)
            logger.warning(
                "Groq API rejected request (%s, model=%s): %s",
                err_code or "bad_request",
                self._active_model_name,
                detail,
            )
            raise AppError(
                message=f"LLM provider rejected request ({err_code or 'bad_request'}): {detail}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="llm_bad_request",
            ) from exc
        except groq.APIConnectionError as exc:
            logger.warning("Groq API connection error")
            raise AppError(
                message="Unable to connect to the LLM provider.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="llm_connection_error",
            ) from exc
        except groq.APIStatusError as exc:
            err_code, detail = _extract_safe_groq_error_detail(exc)
            logger.warning(
                "Groq API returned status %s (%s): %s",
                exc.status_code,
                err_code or "status_error",
                detail,
            )
            raise AppError(
                message="LLM provider returned an unexpected error response.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="llm_provider_error",
            ) from exc
        except groq.GroqError as exc:
            logger.warning("Groq SDK error during completion: %s", type(exc).__name__)
            raise AppError(
                message="LLM generation failed.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="llm_provider_error",
            ) from exc
        except Exception as exc:
            logger.exception("Unexpected error during Groq completion")
            raise AppError(
                message="LLM generation failed unexpectedly.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="llm_provider_error",
            ) from exc

        choices = getattr(completion, "choices", None) or []
        if not choices:
            raise AppError(
                message="LLM provider returned an empty response.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="llm_empty_response",
            )

        first_choice = choices[0]
        message_obj = getattr(first_choice, "message", None)
        content = (getattr(message_obj, "content", None) or "").strip()
        if not content:
            raise AppError(
                message="LLM provider returned empty message content.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="llm_empty_response",
            )

        usage_obj = getattr(completion, "usage", None)
        usage: dict[str, int] = {}
        if usage_obj is not None:
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                val = getattr(usage_obj, key, None)
                if isinstance(val, int):
                    usage[key] = val

        return LLMCompletionResult(
            content=content,
            model=str(getattr(completion, "model", None) or self._active_model_name),
            usage=usage,
            finish_reason=getattr(first_choice, "finish_reason", None),
        )

    async def close(self) -> None:
        """Close the underlying AsyncGroq HTTP client if it was initialized."""
        if self._client is not None:
            await self._client.close()
            self._client = None

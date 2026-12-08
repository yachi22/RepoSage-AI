# RepoSage-AI: Groq Integration Debugging & End-to-End Verification Report

## Executive Summary

| Area | Status | Evidence Summary |
| :--- | :--- | :--- |
| Groq Provider & Account Model Resolution | **PASS** | Diagnosed HTTP 404 (`model_not_found`) on `llama-3.3-70b-versatile`; implemented active-model discovery (`openai/gpt-oss-120b`), granular SDK error mapping, `json_validate_failed` recovery, and bounded `Retry-After` handling. |
| RAG Chat (`POST /chat`) | **PASS** | `HTTP 200`, `retrieved_chunks: 5`, `citations: 4`, `insufficient_context: false`, real token usage (`2,669` total tokens), verified file/line citations. |
| LangGraph Repository Investigation (`POST /investigate`) | **PASS** | `HTTP 200`, `status: "completed"`, `iterations: 1`, `evidence_count: 16`, `findings: 3`, `citations: 8`, `confidence: "medium"`, real token usage (`9,001` total tokens). |
| AI Fix Suggestion (`POST /suggest-fix`) | **PASS** | `HTTP 200`, `applied: false`, `llm_generated: true`, `model: "openai/gpt-oss-120b"`, focused on `src/requests/models.py:1110-1115` (`QUAL-PY-002`). |
| Automated Backend Suite (`pytest`, `ruff`, `compileall`) | **PASS** | Executed after final edits: `106 passed, 2 skipped` (`ruff`: 0 errors, `compileall`: exit 0). |
| Opt-in Live Pytest Skips / Unconfigured Services | **NOT TESTED / BLOCKED** | `test_real_sentence_transformer_all_minilm_l6_v2_integration` and `test_real_groq_provider_live_completion` remain gated in pytest (`SKIPPED` without env flags, though both models ran live against `http://127.0.0.1:8000`); Redis (`not_configured`) and Docker were not started per task rules. |

*(Note: No API keys or secrets were modified, exposed, or logged during debugging, testing, or reporting.)*

---

## 1. Root Cause of the Original HTTP 502

1. **Primary Cause (`404 NotFoundError` / `model_not_found`):**
   - Root `.env` configures `GROQ_MODEL=llama-3.3-70b-versatile` alongside a valid 56-character `gsk_...` `GROQ_API_KEY` (`groq` Python SDK `1.7.0`).
   - Calling `client.chat.completions.create(model="llama-3.3-70b-versatile", ...)` against Groq returned HTTP **404 `NotFoundError`**:
     `{'error': {'message': 'The model llama-3.3-70b-versatile does not exist or you do not have access to it.', 'type': 'invalid_request_error', 'code': 'model_not_found'}}`.
   - Querying `client.models.list()` against the live Groq account confirmed 11 active models exist on the account (`openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `openai/gpt-oss-safeguard-20b`, `qwen/qwen3.8-27b`, `allam-2-7b`, plus prompt-guard, Whisper, and Orpheus TTS models), whereas `llama-3.3-70b-versatile` is not provisioned on this API key.
2. **Error Masking in `GroqLLMProvider`:**
   - In `backend/app/rag/llm_provider.py`, `groq.NotFoundError`, `groq.BadRequestError`, and `groq.PermissionDeniedError` fell through into the catch-all `except groq.APIStatusError`, which logged only the numeric status code and surfaced an opaque `502 Bad Gateway` (`"LLM provider returned an unexpected error response."` / `error_code="llm_provider_error"`).
3. **Secondary Live Execution Issues Discovered During Investigation & Fix Verification:**
   - **Reasoning-model JSON token truncation (`400 json_validate_failed`) & free-tier 8,000 TPM throttling (`429`) in LangGraph:** `openai/gpt-oss-120b` spends completion tokens on reasoning before emitting JSON and has an `8,000 TPM` Groq limit. With `max_completion_tokens=1024` and `20,000`-character evidence prompts sent back-to-back in `evaluate_evidence` and `generate_report`, large chunk payloads triggered `400 json_validate_failed` retries and `429 Too Many Requests` rate limits, or fit only ~4 large chunks so LangGraph returned `insufficient_evidence`.
   - **Fix-suggestion snippet dilution:** `CodeReviewService.suggest_fix()` took `matching_chunks[:2]` without sorting by span size, picking an outer `class Response` chunk (`[:2500]` truncating at `__init__`) rather than the overlapping inner method `Response.json()` containing lines `1110-1115`.

---

## 2. Files Inspected

- [backend/app/core/config.py](../backend/app/core/config.py)
- [backend/app/core/exceptions.py](../backend/app/core/exceptions.py)
- [backend/app/main.py](../backend/app/main.py)
- [backend/app/rag/llm_provider.py](../backend/app/rag/llm_provider.py)
- [backend/app/rag/qa_service.py](../backend/app/rag/qa_service.py)
- [backend/app/rag/context_builder.py](../backend/app/rag/context_builder.py)
- [backend/app/agents/workflow.py](../backend/app/agents/workflow.py)
- [backend/app/agents/nodes.py](../backend/app/agents/nodes.py)
- [backend/app/agents/prompts.py](../backend/app/agents/prompts.py)
- [backend/app/agents/investigation_service.py](../backend/app/agents/investigation_service.py)
- [backend/app/schemas/investigation.py](../backend/app/schemas/investigation.py)
- [backend/app/code_review/review_service.py](../backend/app/code_review/review_service.py)
- [backend/app/code_review/fix_suggester.py](../backend/app/code_review/fix_suggester.py)
- [backend/app/code_review/llm_reviewer.py](../backend/app/code_review/llm_reviewer.py)
- [backend/app/schemas/code_review.py](../backend/app/schemas/code_review.py)
- [backend/app/api/v1/endpoints/repositories.py](../backend/app/api/v1/endpoints/repositories.py)
- [backend/app/api/v1/endpoints/code_intelligence.py](../backend/app/api/v1/endpoints/code_intelligence.py)
- [backend/app/api/v1/endpoints/code_review.py](../backend/app/api/v1/endpoints/code_review.py)
- [backend/tests/test_llm_provider.py](../backend/tests/test_llm_provider.py)
- [backend/tests/test_code_review_workflow_and_api.py](../backend/tests/test_code_review_workflow_and_api.py)
- Safely checked `.env` key names & lengths without printing any secret values.

---

## 3. Files Modified & Reasons

| File | Reason |
| :--- | :--- |
| [backend/app/rag/llm_provider.py](../backend/app/rag/llm_provider.py) | Implemented explicit `NotFoundError`, `BadRequestError`, and `PermissionDeniedError` mapping with scrubbed detail (`scrub_log_secrets`); added one-time `client.models.list()` fallback chat-model discovery on 404 (`model_not_found`); added `gpt-oss` JSON completion budget headroom (`2048`), `json_validate_failed` safe recovery, and bounded `Retry-After` / `x-ratelimit-reset-tokens` wait-and-retry on 429. |
| [backend/app/agents/nodes.py](../backend/app/agents/nodes.py) | Bounded LangGraph `evaluate_evidence` (`5,500` chars) and `generate_report` (`9,500` chars) context sizes to respect Groq `8,000 TPM` limits, and added per-chunk line-boundary trimming (`_truncate_code_on_line_boundary`) in `_build_citation_context_block` when `len(evidence) > 4` so 8–10 diverse chunks fit cleanly inside synthesis context. |
| [backend/app/agents/prompts.py](../backend/app/agents/prompts.py) | Updated `REPORT_SYSTEM_PROMPT` Rule 1 so synthesis explicitly incorporates verified static analysis facts from `<static_code_intelligence>` alongside `<repository_context>` `[N]` citations. |
| [backend/app/code_review/fix_suggester.py](../backend/app/code_review/fix_suggester.py) | Logged LLM refinement failures cleanly as warnings before deterministic template fallback. |
| [backend/app/code_review/review_service.py](../backend/app/code_review/review_service.py) | Sorted overlapping chunks by smallest span (`c.end_line - c.start_line`) and centered long chunks around `finding.start_line..end_line` so `/suggest-fix` passes the exact method body (`Response.json()`) rather than truncating an outer class header. |
| [backend/tests/test_llm_provider.py](../backend/tests/test_llm_provider.py) | Added 4 regression tests for 404 model fallback discovery, `503 llm_model_not_found` without fallback, `json_validate_failed` recovery + `502 llm_bad_request`, and bounded `Retry-After` rate-limit retry. |
| [backend/tests/test_code_review_workflow_and_api.py](../backend/tests/test_code_review_workflow_and_api.py) | Added regression test verifying `suggest-fix` selects the innermost overlapping method chunk over an enclosing large class chunk while keeping `applied=False`. |

---

## 4. Exact Fixes Implemented

1. **`GroqLLMProvider` (`backend/app/rag/llm_provider.py`):**
   - Added `_extract_safe_groq_error_detail()` using `scrub_log_secrets()` so upstream Groq error codes/messages are surfaced without ever exposing API keys.
   - Added `_select_fallback_chat_model()` and `_discover_fallback_model()`, filtering out non-chat models (`whisper`, `orpheus`, `tts`, `prompt-guard`, `safeguard`, `-guard`, `moderation`) and prioritizing `_PREFERRED_FALLBACK_CHAT_MODELS`, caching the active model in `self._active_model_name` (exposed via `provider.model_name`).
   - Added `_create_completion()` with:
     - `NotFoundError` (`404`): one-time active model discovery; raises `503 llm_model_not_found` if unavailable.
     - `BadRequestError` (`400`): automatic `max_completion_tokens=2048` and fallback without `response_format` for `json_validate_failed`; raises `502 llm_bad_request` otherwise.
     - `RateLimitError` (`429`): parses bounded `Retry-After` / `x-ratelimit-reset-tokens` (`<= 35s`) when present on live HTTP 429 headers (up to 2 retries); immediately raises `429 llm_rate_limited` when absent.
     - `PermissionDeniedError` (`403`): raises `503 llm_permission_denied`.
2. **LangGraph Context Budgeting (`backend/app/agents/nodes.py`, `backend/app/agents/prompts.py`):**
   - Bounded `evaluate_evidence` to `min(agent_max_context_chars, 5500)` and `generate_report` to `min(agent_max_context_chars, 9500)`.
   - Trimmed individual large chunks proportionally via `_truncate_code_on_line_boundary()` inside `_build_citation_context_block()` when `len(evidence) > 4`.
   - Allowed `REPORT_SYSTEM_PROMPT` to reference `<static_code_intelligence>` facts alongside `[N]` source citations.
3. **Fix Suggestion Focused Context (`backend/app/code_review/review_service.py`, `fix_suggester.py`):**
   - Sorted matching inventory chunks by smallest span first and sliced a ±15-line window around `finding.start_line..end_line` when > 2,500 chars.
   - Added structured warning log on LLM fix-refinement fallback.

---

## 5. Groq Provider Verification

- **Status:** **PASS**
- **Safe Configuration & SDK Check:**
  - `GROQ_API_KEY`: loaded cleanly from root `.env` (`length=56`, starts with `gsk_`, no extra quotes).
  - `GROQ_MODEL`: `'llama-3.3-70b-versatile'` (returned HTTP 404 `model_not_found` from Groq).
  - `groq` SDK version: `1.7.0`.
  - Live `client.models.list()` (`HTTP 200`): confirmed 11 active models; provider automatically discovered and selected `openai/gpt-oss-120b`.
  - Groq response headers observed: `x-ratelimit-limit-requests: 1000`, `x-ratelimit-limit-tokens: 8000`.
- **Log Hygiene Check:** Verified Uvicorn server logs show zero leaked API key strings across 404 discovery, 200 completions, 400 recovery, and 429 paths.

---

## 6. RAG Chat Request & Actual Response Summary

- **Status:** **PASS**
- **Endpoint:** `POST http://127.0.0.1:8000/api/v1/repositories/83a785888b1b49289219603071e4c50f/chat`
- **Request:**
  ```json
  {
    "question": "Explain the overall architecture of this repository and identify its main modules.",
    "top_k": 5
  }
  ```
- **Observed Live Response Summary (final post-edit E2E run):**
  - HTTP Status: `200 OK`
  - `model`: `"openai/gpt-oss-120b"`
  - `insufficient_context`: `false`
  - `usage`: `{"prompt_tokens": 2228, "completion_tokens": 441, "total_tokens": 2669}`
  - Grounded answer identified the Python HTTP library structure under `src/requests` (`adapters.py`, `auth.py`, `models.py`) and test suite (`tests/test_requests.py`) with inline `[1]`–`[5]` citations.

---

## 7. Retrieved Chunk Count & Citation Verification

- **Status:** **PASS**
- **Repository Index State Confirmed:** `83a785888b1b49289219603071e4c50f` (`https://github.com/psf/requests`), `indexing_status: "indexed"`, `indexed_chunks_count: 793`, `total_chunks_count: 793`, `embedding_model: "sentence-transformers/all-MiniLM-L6-v2"`, `embedding_dimension: 384`.
- **Chat Retrieval & Citation Check:**
  - `retrieved_chunks`: `5` (ChromaDB cosine retrieval active; zero re-indexing performed).
  - Validated `citations` returned in final post-edit E2E run: **4** grounded citations matching inline `[N]` markers in the answer (with unreferenced `[N]`/`200`-style model artifacts automatically stripped/validated by `QAService._validate_and_filter_citations`):
    - `tests/test_requests.py` lines `1647-1683` (`test_transport_adapter_ordering`)
    - `src/requests/auth.py` lines `157-266` (`build_digest_header`)
    - `src/requests/models.py` lines `834-835` (`Response.__repr__`)
    - `tests/test_requests.py` lines `1272-1296` (`test_links`)

---

## 8. LangGraph Investigation Result

- **Status:** **PASS**
- **Endpoint:** `POST http://127.0.0.1:8000/api/v1/repositories/83a785888b1b49289219603071e4c50f/investigate`
- **Request:**
  ```json
  {
    "question": "Analyze the repository architecture, main modules and responsibilities, important dependencies, potential architectural weaknesses, and relevant code locations.",
    "max_iterations": 2,
    "top_k_per_query": 5
  }
  ```
- **Observed Live Graph Execution (`10.199s`, HTTP `200 OK`):**
  - `status`: `"completed"`
  - `model`: `"openai/gpt-oss-120b"`
  - `iterations`: `1` (ran `validate_request` -> `plan_investigation` -> `retrieve_evidence` [4 search queries x 5 hits + M6 static code intelligence enrichment] -> `evaluate_evidence` -> `generate_report` -> `validate_final_report`)
  - `evidence_count`: `16`
  - `confidence`: `"medium"`
  - `usage`: `{"prompt_tokens": 5018, "completion_tokens": 3983, "total_tokens": 9001}`
  - `findings` (`3`):
    1. *Top-level package layout*
    2. *Core modules and responsibilities*
    3. *Potential architectural weakness: circular dependencies*
  - `citations` (`8` verified source spans):
    - `tests/test_packages.py:8-9`
    - `docs/_themes/flask_theme_support.py:7-86`
    - `src/requests/structures.py:89-90`, `92-93`, `101-103`
    - `src/requests/exceptions.py:161-162`
    - `src/requests/models.py:812-813`
    - `src/requests/adapters.py:125-126`

---

## 9. AI Fix Suggestion Result

- **Status:** **PASS**
- **Finding Inspected from Review `f62d7d5103224b2a8e281331` (`GET /findings` returned `39` findings):**
  - Selected finding ID: `93eb2a417690c2426d5a808d`
  - Rule & Severity: `QUAL-PY-002` (`MEDIUM` / `HIGH` confidence, `CWE-390`) — `"Bare or empty exception handler"`
  - Target location: `src/requests/models.py:1110-1115` (`Response.json`)
- **Endpoint:** `POST http://127.0.0.1:8000/api/v1/repositories/83a785888b1b49289219603071e4c50f/findings/93eb2a417690c2426d5a808d/suggest-fix` (`{"include_llm_refinement": true}`)
- **Observed Live Response (`3.311s`, HTTP `200 OK`):**
  - `applied`: `false` (strictly non-mutating advisory disclaimer included)
  - `llm_generated`: `true`
  - `model`: `"openai/gpt-oss-120b"`
  - `before_snippet`: accurately captured `def json(self, **kwargs: Any) -> Any:` around `except UnicodeDecodeError: ... pass`
  - Returned grounded `explanation`, `why_it_matters`, `suggested_correction` (preserving the fallback to `self.text` while logging/avoiding silent swallow), `after_snippet`, `potential_side_effects`, and `validation_steps`.

---

## 10. Tests Executed & Actual Results

All backend verification commands were executed **after the final code edit**:

| Check | Command | Result | Status |
| :--- | :--- | :--- | :--- |
| Python syntax compilation | `.\.venv\Scripts\python.exe -m compileall -q app tests alembic` | Exit `0` | **PASS** |
| Backend lint check | `.\.venv\Scripts\python.exe -m ruff check app tests` | `All checks passed!` (exit `0`) | **PASS** |
| Full backend test suite | `.\.venv\Scripts\python.exe -m pytest -v` | **`106 passed, 2 skipped`**, 1 Starlette `HTTP_422_UNPROCESSABLE_ENTITY` deprecation warning in `46.79s` | **PASS** |
| Live local server health check | `GET /api/v1/health/ready` on `127.0.0.1:8000` | `200 OK` (`database: ok`, `chromadb: ok`, `redis: not_configured`) | **PASS** |
| Live E2E Chat + LangGraph + Fix Suggestion | Combined post-edit HTTP verification against `127.0.0.1:8000` | All 3 endpoints returned `200 OK` using live Groq (`openai/gpt-oss-120b`) + ChromaDB (`all-MiniLM-L6-v2`) | **PASS** |
| Opt-in real-model pytest cases | `test_real_sentence_transformer_all_minilm_l6_v2_integration`, `test_real_groq_provider_live_completion` | Skipped in offline pytest run (`RUN_REAL_MODEL_TESTS` / `RUN_REAL_GROQ_TEST` not set); underlying components verified via live HTTP E2E | **NOT TESTED** (in pytest harness; **PASS** in live E2E) |
| Frontend tests | — | Not modified in this debugging task | **NOT TESTED** |
| Docker / Redis integration | — | Not executed per task restrictions (`Redis` unconfigured; Docker not started) | **BLOCKED** (by task constraints) |

---

## 11. Remaining Limitations

1. **Free-Tier Groq `8,000 TPM` Bucket & Account Model Access:**
   - The current `.env` specifies `GROQ_MODEL=llama-3.3-70b-versatile`, which is not enabled on the current Groq organization (`404 model_not_found`). Because `GroqLLMProvider` discovers and caches `openai/gpt-oss-120b` automatically on the first 404, requests succeed seamlessly without modifying `.env`; however, enabling `llama-3.3-70b-versatile` (or updating `GROQ_MODEL` in `.env` when desired) avoids the extra 1-time 404 + `GET /models` lookup on cold server startup.
   - `openai/gpt-oss-120b` enforces an `8,000` tokens-per-minute ceiling on the current account tier. Back-to-back multi-step calls (`/chat` immediately followed by `/investigate`) may trigger Groq `429` throttling; `GroqLLMProvider` handles bounded `Retry-After` waits (`<= 35s`), though sustained rapid multi-user bursts still require a higher-TPM Groq tier.
2. **Cold Embedding Load Latency:**
   - The very first semantic search after backend startup lazily loads `sentence-transformers/all-MiniLM-L6-v2` on CPU (`~20s–57s` depending on local cache/HF metadata lookup). Subsequent semantic searches complete in `0.02s–0.22s`.
3. **Inline vs Worker Mode:**
   - Local backend remains in `JOB_EXECUTION_MODE=durable_inline` with `redis` unconfigured and SQLite persistence, per the local environment configuration.

# RepoSage AI

An AI-powered GitHub Repository Intelligence Platform for code ingestion, static AST code intelligence, AI-assisted security & code review, semantic code search, grounded RAG Q&A, bounded LangGraph agentic repository investigation, and production deployment.

> **Current Status:** **Milestone 8 — Production Readiness & Deployment Engineering**

---

## Technology Stack

- **Backend:** Python 3.13+, FastAPI, Pydantic v2, Pydantic Settings, Uvicorn
- **Agent Orchestration:** LangGraph (`1.2.25`, bounded single-workflow `StateGraph`)
- **LLM Inference:** Groq Python SDK (`groq.AsyncGroq`, default `llama-3.3-70b-versatile`)
- **Persistence:** SQLAlchemy 2.1 (SQLite default, PostgreSQL-ready interface)
- **Vector Search & Embeddings:** ChromaDB (`PersistentClient`, cosine space), Sentence Transformers (`sentence-transformers/all-MiniLM-L6-v2`, 384d)
- **AST Parsing:** Tree-sitter (Python, JavaScript, TypeScript/TSX, Java, C, C++)
- **Frontend:** React 19, Vite 6, TypeScript 5, Tailwind CSS v4
- **Testing:** Pytest, `pytest-asyncio`, HTTPX, Vitest, React Testing Library

---

## Environment Configuration

Copy `.env.example` to `.env` and configure `GROQ_API_KEY` for `/chat` and `/investigate`:

```powershell
Copy-Item .env.example .env
```

### Milestone 5 Investigation Variables

| Variable | Default | Description |
| --- | --- | --- |
| `AGENT_DEFAULT_MAX_ITERATIONS` | `2` | Default investigation loop depth |
| `AGENT_MAX_ITERATIONS_LIMIT` | `3` | Hard upper limit on `max_iterations` |
| `AGENT_DEFAULT_TOP_K_PER_QUERY` | `5` | Default retrieved chunks per search query |
| `AGENT_MAX_TOP_K_PER_QUERY` | `10` | Maximum allowed `top_k_per_query` |
| `AGENT_MAX_QUERIES_PER_ITERATION` | `4` | Maximum search queries executed per cycle |
| `AGENT_MAX_TOTAL_EVIDENCE_CHUNKS` | `16` | Maximum deduplicated evidence chunks retained |
| `AGENT_MAX_CONTEXT_CHARS` | `20000` | Maximum context character budget sent to evaluator/synthesizer |
| `AGENT_MAX_QUESTION_LENGTH` | `2000` | Maximum allowed investigation question length |
| `AGENT_TIMEOUT_SECONDS` | `90.0` | Outer workflow timeout across the full LangGraph run |

### Milestone 6 Code Intelligence Variables

| Variable | Default | Description |
| --- | --- | --- |
| `CODE_INTEL_DEFAULT_PAGE_SIZE` | `50` | Default page size for symbol and dependency endpoints |
| `CODE_INTEL_MAX_PAGE_SIZE` | `200` | Maximum page size for symbol and dependency endpoints |
| `CODE_INTEL_DEFAULT_CALL_DEPTH` | `2` | Default call-graph neighborhood expansion depth |
| `CODE_INTEL_MAX_CALL_DEPTH` | `5` | Hard upper depth bound for call-graph traversal |
| `CODE_INTEL_MAX_CALL_CHAINS` | `20` | Maximum call-chain paths returned per trace request |
| `CODE_INTEL_MAX_GRAPH_NODES` | `150` | Default node cap for bounded graph projections |
| `CODE_INTEL_MAX_GRAPH_EDGES` | `400` | Default edge cap for bounded graph projections |
| `CODE_INTEL_MAX_CALLS_PER_FILE` | `500` | Per-file static call-site extraction ceiling |

### Milestone 7 AI Code Review & Security Variables

| Variable | Default | Description |
| --- | --- | --- |
| `REVIEW_MAX_FILES` | `60` | Maximum parsed repository files scanned per review run |
| `REVIEW_MAX_CONTEXT_CHARS` | `16000` | Character budget across suspicious regions sent to Groq |
| `REVIEW_MAX_LLM_CALLS` | `3` | Maximum Groq completion batches per review run |
| `REVIEW_MAX_LLM_CHUNKS` | `8` | Maximum suspicious code regions inspected by Groq |
| `REVIEW_TIMEOUT_SECONDS` | `90.0` | Outer timeout for the bounded LangGraph review workflow |
| `REVIEW_DEFAULT_PAGE_SIZE` | `25` | Default page size for review findings queries |
| `REVIEW_MAX_PAGE_SIZE` | `100` | Maximum allowed page size for review findings queries |

---

## API Endpoints

- `GET /`, `GET /health`, `GET /api/v1/health` — Service metadata & liveness
- `GET /api/v1/repositories` — List persisted repositories
- `POST /api/v1/repositories/ingest` — Clone, scan, parse, persist, and index (`202 Accepted`)
- `GET /api/v1/repositories/jobs/{job_id}` — Poll ingestion & indexing job status
- `GET /api/v1/repositories/{repository_id}` — Retrieve repository inventory
- `GET /api/v1/repositories/{repository_id}/indexing-status` — Inspect vector indexing status
- `POST /api/v1/repositories/{repository_id}/index?force=true` — Index or rebuild vectors
- `POST /api/v1/repositories/{repository_id}/search` — Repository-isolated semantic code search
- `POST /api/v1/repositories/{repository_id}/chat` — Grounded repository Q&A with citations
- `POST /api/v1/repositories/{repository_id}/investigate` — LangGraph multi-step repository investigation
- `POST /api/v1/repositories/{repository_id}/analyze` — Run or refresh static Tree-sitter code intelligence analysis (idempotent, no re-cloning)
- `GET /api/v1/repositories/{repository_id}/architecture` — Deterministic architecture overview (optional Groq summary enrichment via `?include_llm_summary=true`)
- `GET /api/v1/repositories/{repository_id}/architecture/graph` — Bounded frontend-ready graph projection (`architecture`, `dependencies`, `classes`, `calls`)
- `GET /api/v1/repositories/{repository_id}/symbols` — Paginated symbol explorer filtered by `symbol_type`, `language`, `file_path`, or `q`
- `GET /api/v1/repositories/{repository_id}/symbols/{symbol_id}` — Detailed symbol signature, bases, decorators, docstring, and graph connections
- `GET /api/v1/repositories/{repository_id}/dependencies` — Extracted imports/includes, internal/external classification, resolution status, circular dependencies, and isolated modules
- `GET /api/v1/repositories/{repository_id}/call-graph` — Bounded cycle-safe incoming/outgoing call neighborhood around a symbol
- `POST /api/v1/repositories/{repository_id}/call-chain` — Bounded static execution path tracer across symbol-to-symbol or natural-language flow queries
- `POST /api/v1/repositories/{repository_id}/review` — Run bounded deterministic + M6 static + optional Groq security & code review
- `GET /api/v1/repositories/{repository_id}/reviews` — List historical review runs for a repository
- `GET /api/v1/repositories/{repository_id}/reviews/{review_id}` — Fetch status, counts, and limitations for a review run
- `GET /api/v1/repositories/{repository_id}/reviews/{review_id}/findings` — Filter & paginate prioritized findings (`severity`, `category`, `source_type`, `language`, `file_path`)
- `GET /api/v1/repositories/{repository_id}/findings/{finding_id}` — Inspect detailed finding evidence (redacted), CWE/OWASP metadata, and reachability notes
- `POST /api/v1/repositories/{repository_id}/findings/{finding_id}/suggest-fix` — Generate grounded, non-mutating advisory fix suggestion (`applied: false`)
- `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`, `GET /api/v1/auth/me` — JWT authentication, rotating refresh tokens, and user ownership scoping
- `GET /api/v1/jobs`, `GET /api/v1/jobs/{job_id}`, `POST /api/v1/jobs/{job_id}/cancel` — Durable background job monitoring, retry status, and cancellation
- `GET /api/v1/health/live`, `GET /api/v1/health/ready`, `GET /metrics` — Liveness/readiness probes and Prometheus-compatible metrics

### Example Investigation Request
`POST /api/v1/repositories/{repository_id}/investigate`

```json
{
  "question": "Investigate how authentication and authorization work in this repository.",
  "max_iterations": 2,
  "top_k_per_query": 5,
  "language": null
}
```

### Example Investigation Response (`200 OK`)

```json
{
  "repository_id": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
  "question": "Investigate how authentication and authorization work in this repository.",
  "status": "completed",
  "objective": "Trace authentication and authorization checks across the repository.",
  "summary": "Requests verify bearer tokens via authenticate_user [1] and enforce roles via require_admin_role [2].",
  "technical_explanation": "...",
  "evidence_backed_reasoning": "...",
  "findings": [
    {
      "title": "JWT Verification",
      "explanation": "authenticate_user validates incoming token signatures [1].",
      "reasoning": "Directly observed in src/auth.py [1].",
      "citation_ids": ["1"]
    }
  ],
  "citations": [
    {
      "citation_id": "1",
      "chunk_id": "chunk_1",
      "relative_path": "src/auth.py",
      "start_line": 10,
      "end_line": 25,
      "symbol_name": "authenticate_user",
      "symbol_type": "function",
      "language": "python",
      "parent_symbol": null,
      "source_code": "def authenticate_user(token: str) -> bool:\n    ..."
    }
  ],
  "unanswered_questions": [],
  "iterations": 2,
  "evidence_count": 2,
  "confidence": "medium",
  "limitations": ["Static retrieved-chunk analysis only."],
  "model": "llama-3.3-70b-versatile",
  "usage": {
    "prompt_tokens": 520,
    "completion_tokens": 140,
    "total_tokens": 660
  }
}
```

---

## Running Locally & Testing

### Backend
```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Optional standalone durable background worker (`JOB_EXECUTION_MODE=worker`):
```powershell
cd backend
.\.venv\Scripts\python.exe -m app.worker
```

Run complete offline backend test suite:
```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -v
```

### Frontend
```powershell
cd frontend
npm install
npm run dev
```

Run frontend tests & production build:
```powershell
cd frontend
npm test
npm run build
```

### Production Container Deployment (Docker Compose)

Copy `.env.prod.example` to `.env`, set strong secrets (`JWT_SECRET_KEY`, `POSTGRES_PASSWORD`, `GROQ_API_KEY`, `CORS_ALLOWED_ORIGINS`, `TRUSTED_HOSTS`), and start PostgreSQL, Redis, FastAPI backend, durable background worker, and unprivileged Nginx frontend:
```powershell
Copy-Item .env.prod.example .env
docker compose up --build -d
```

See [docs/deployment.md](docs/deployment.md) for database migrations, worker topology, security hardening, monitoring, and backup/restore procedures.

### Documentation Index

- [Architecture Overview](docs/architecture.md)
- [Production Deployment & Operations Runbook](docs/deployment.md)
- [Security & Code Review Specification](docs/security_and_review.md)
- [Groq Integration E2E Verification Report](docs/GROQ_INTEGRATION_E2E_REPORT.md)
- [Final Code Audit & Frontend QA Report](docs/FINAL_QA_REPORT.md)

---

## Known Limitations (Milestones 5–8)

- **Synchronous Bounded Endpoints:** Synchronous `/investigate`, `/analyze`, and `/review` endpoints remain bounded by configured timeouts (`AGENT_TIMEOUT_SECONDS`, `REVIEW_TIMEOUT_SECONDS`) and `REVIEW_MAX_FILES`; durable queued execution is provided via the worker-backed `/api/v1/jobs` system.
- **Not a Security Audit Replacement:** Milestone 7 is an AI-assisted static code review and security analysis aid (see [docs/security_and_review.md](docs/security_and_review.md)), **not** a substitute for professional security auditing, DAST, or runtime taint analysis.
- **Static Resolution Boundaries:** Dynamic dispatch, monkey-patching, reflection, and unimported cross-file bare names are never fabricated as confirmed links — call relationships carry explicit `resolved`, `partially_resolved`, `ambiguous`, or `unresolved` metadata, and static call reachability is explicitly distinguished from runtime taint flow.
- **No Automatic Source Mutation:** Fix suggestions from `/suggest-fix` are advisory only (`applied: false`); RepoSage AI never automatically edits or commits repository files.
- **Read-Only Semantic & AST Scope:** Milestones 5–8 never execute repository code, compile binaries, or run target project test suites.
- **ChromaDB Persistence:** ChromaDB remains file-backed (`PERSIST_DIRECTORY`), so multi-replica API/worker deployments should mount a shared persistent volume for `CHROMA_PERSIST_DIRECTORY` and `CLONE_BASE_DIR`.

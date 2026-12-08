# RepoSage AI — Architecture Overview

## Current Architecture (Milestone 7: AI Code Review & Security Analysis Engine)

RepoSage AI integrates GitHub ingestion (`Tree-sitter`), persistent relational, graph, and review storage (`SQLAlchemy` / SQLite), local vector retrieval (`Sentence Transformers` + `ChromaDB`), deterministic static code intelligence (`backend/app/code_intelligence/`), evidence-backed security & code review (`backend/app/code_review/`), grounded Q&A (`Groq`), and bounded agentic workflows (`LangGraph`).

```text
RepoSage-AI/
├── backend/
│   ├── app/
│   │   ├── agents/                      # M5 LangGraph investigation workflow
│   │   ├── api/v1/
│   │   │   ├── endpoints/
│   │   │   │   ├── health.py
│   │   │   │   ├── repositories.py      # Ingestion, inventory, search, chat, investigate
│   │   │   │   ├── code_intelligence.py # M6 analyze, architecture, graph, symbols, deps, calls
│   │   │   │   └── code_review.py       # M7 review runs, findings, detail, fix suggestions
│   │   │   └── router.py
│   │   ├── code_intelligence/           # M6 static symbols, imports, call graph, architecture
│   │   ├── code_review/                 # M7 rules registry, quality/security rules, redactor, LLM & LangGraph review
│   │   ├── core/                        # Config, logging, exception handlers
│   │   ├── ingestion/                   # GitHub URL validation, shallow clone, scan, AST
│   │   ├── models/
│   │   │   ├── repository.py            # Repository, File, Chunk, ParsingError tables
│   │   │   ├── code_intelligence.py     # M6 symbols, dependencies, graph nodes/edges, snapshot
│   │   │   └── code_review.py           # M7 ReviewRunRecord & ReviewFindingRecord
│   │   ├── rag/                         # Embeddings, ChromaDB, indexing, retrieval, LLM, QA
│   │   ├── schemas/                     # Pydantic contracts (M1-M7)
│   │   ├── services/                    # RepositoryStore, GraphStore, ReviewStore
│   │   └── main.py
│   ├── tests/
│   └── requirements.txt
├── frontend/                            # React + Vite + TypeScript + Tailwind CSS v4 + M6 SVG + M7 Review UI
└── docs/
    ├── architecture.md
    └── security_and_review.md
```

---

## LangGraph Investigation Workflow

```mermaid
flowchart TD
    START([START]) --> A["Node A: validate_request"]
    A --> B["Node B: plan_investigation"]
    B --> C["Node C: retrieve_evidence"]
    C --> D["Node D: evaluate_evidence"]
    D -->|needs_more_retrieval AND iter < max_iter AND evidence < max_chunks| E["Node E: prepare_iterative_retrieval"]
    E --> C
    D -->|sufficient OR max_iter reached OR budget full| F["Node F: generate_report"]
    F --> G["Node G: validate_final_report"]
    G --> END_NODE([END])
```

### State & Node Responsibilities

`InvestigationGraphState` (`backend/app/agents/state.py`) tracks bounded investigation state:
- `repository_id`, `original_question`, `language_filter`, `top_k_per_query`
- `investigation_plan`, `subquestions`, `search_queries`, `executed_queries`
- `current_iteration`, `maximum_iterations`, `needs_more_retrieval`, `evaluation_rationale`
- `retrieved_evidence` (deduplicated by `chunk_id`, capped at `AGENT_MAX_TOTAL_EVIDENCE_CHUNKS`), `evidence_by_subquestion`, `unanswered_subquestions`
- `investigation_status`, `raw_report`, `final_report`, `citations`, `errors`, `token_usage`

Nodes:
- **Node A (`validate_request`)**: Validates question length, `max_iterations`, `top_k_per_query`, repository existence (`404`), and index readiness (`409`).
- **Node B (`plan_investigation`)**: Uses `GroqLLMProvider` to generate an `InvestigationPlan` (`objective`, `subquestions`, `search_queries`, `strategy`, `expected_evidence`); falls back safely on malformed JSON.
- **Node C (`retrieve_evidence`)**: Calls Milestone 3's `RetrievalService.search_repository`, deduplicates by `chunk_id`, merges `matched_queries`, and assigns stable 1-based `citation_id`s.
- **Node D (`evaluate_evidence`)**: Evaluates subquestion coverage with `EvidenceEvaluation` and proposes fresh follow-up queries if needed.
- **Node E (`prepare_iterative_retrieval`)**: Advances to the next bounded retrieval cycle only when `current_iteration < maximum_iterations`, fresh queries exist, and evidence budget remains.
- **Node F (`generate_report`)**: Synthesizes an `InvestigationReportData` report (or immediate `insufficient_evidence` report when no chunks were retrieved).
- **Node G (`validate_final_report`)**: Strips any unknown `[N]` citations from prose and findings, constructs `CitationItem` objects **exclusively** from retrieved chunk metadata, and normalizes status/confidence.

---

## Security & Read-Only Controls

- No shell, filesystem, code-execution, or web tools exist in the workflow.
- All retrieved code, comments, and docstrings are fenced inside `<repository_context>`, and M6 static architecture/call-chain context is fenced inside `<static_code_intelligence>` with explicit untrusted-data system instructions.
- Enforces `AGENT_MAX_ITERATIONS_LIMIT`, `AGENT_MAX_TOP_K_PER_QUERY`, `AGENT_MAX_QUERIES_PER_ITERATION`, `AGENT_MAX_TOTAL_EVIDENCE_CHUNKS`, `AGENT_MAX_CONTEXT_CHARS`, `AGENT_MAX_QUESTION_LENGTH`, outer `AGENT_TIMEOUT_SECONDS`, and Milestone 6 bounds (`CODE_INTEL_*`).

---

## Milestone 6 Static Code Intelligence Pipeline

1. **Multi-Language Tree-sitter Extraction**: Parses Python, JavaScript, TypeScript/TSX, Java, C, and C++ to emit `CodeSymbol` records (classes, interfaces, structs, enums, functions, methods, signatures, parameters, return annotations, base classes, decorators, docstrings) and `CodeDependency` records (`import`, `from ... import`, `require`, `#include`).
2. **Conservative Uncertainty Modeling**: Dependencies and call edges distinguish `resolved` (explicit internal file/self/this/imported match) from `partially_resolved`, `ambiguous`, and `unresolved` links — never fabricating unverified static bindings.
3. **Relationship Graph & Safe SQLite Persistence**: `build_repository_graph` generates deduplicated `GraphNode` and `GraphEdge` structures (`CONTAINS`, `IMPORTS`, `DEFINES`, `INHERITS`, `CALLS`, `DEPENDS_ON`) persisted atomically per repository in `SQLAlchemyGraphStore`. `SQLAlchemyRepositoryStore.initialize()` non-destructively adds `analysis_status`, `analysis_error`, and `analyzed_at` to pre-existing M1–M5 SQLite databases.
4. **Cycle-Safe Traversal & Visualization Projections**: `GraphTraversalService` computes circular dependencies via iterative Tarjan SCC, bounded BFS call neighborhoods, and cycle-guarded DFS call chains, while `project_architecture_graph` projects bounded `architecture`, `dependencies`, `classes`, and `calls` graphs for the interactive React SVG dashboard.

---

## Milestone 7 Code Review & Security Workflow

`build_review_workflow` (`backend/app/code_review/review_workflow.py`) executes a linear, bounded LangGraph pipeline:
`validate_request -> load_context -> run_deterministic_rules -> collect_static_evidence -> select_suspicious_regions -> perform_llm_review -> validate_and_deduplicate -> generate_report`.
See [security_and_review.md](./security_and_review.md) for rule tables, CWE/OWASP Top 10:2021 mappings, secret redaction guarantees, and deterministic fallback behavior.

---

## Milestone 8 Production Architecture

- **Migrations & Drivers:** Alembic (`backend/alembic/`) manages schema upgrades across SQLite (dev/test) and PostgreSQL (`psycopg` connection pooling in production).
- **Durable Background Jobs:** `SQLAlchemyDurableJobStore` + `RedisQueueBroker` + `python -m app.worker` persist all `ingest`, `index`, `analyze`, `investigate`, and `review` jobs with exponential backoff retries, idempotency keys, heartbeat crash recovery, and cancellation.
- **Auth & API Security:** Bcrypt password hashing + rotatable HS256 JWT access/refresh tokens (`AuthService`), strict `owner_user_id` isolation across repositories/jobs/reviews/graphs, security headers, 1 MB request size caps, sliding-window rate limiting, and daily per-user LLM request/token quotas.
- **Observability & Containers:** Structured JSON logging with secret scrubbing and `X-Request-ID`/`job_id`/`repository_id` correlation, `/api/v1/health/live`, `/api/v1/health/ready`, `/metrics` Prometheus exposition, multi-stage non-root Dockerfiles, Docker Compose, and GitHub Actions CI. See [deployment.md](./deployment.md).

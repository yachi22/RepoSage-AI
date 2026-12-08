# RepoSage AI — Production Deployment, Database & Operations Runbook (Milestone 8)

## 1. Production Architecture Overview

```mermaid
flowchart LR
    User[Browser Client] -->|HTTP :8080| Nginx["Frontend Nginx Container\n(non-root SPA + /api proxy)"]
    Nginx -->|/api + /health| API["Backend FastAPI API\n(uvicorn, non-root)"]
    API -->|SQLAlchemy Pool| PG[("PostgreSQL 16\n(Internal Network)")]
    API -->|LPUSH / Rate Limit| Redis[("Redis 7 AOF\n(Internal Network)")]
    API -->|PersistentClient| Chroma[("ChromaDB Volume\n/app/data/chroma_db")]
    Worker["Durable Job Worker\n(python -m app.worker)"] -->|BLPOP + SKIP/Claim| PG
    Worker -->|BRPOP / BLPOP| Redis
    Worker -->|Index & Read Vectors| Chroma
    Worker -->|HTTPS Inference| Groq["Groq LLM API\n(External)"]
```

---

## 2. Quick Start with Docker Compose

1. Create production environment file from the hardened template (never commit `.env`):
   ```bash
   cp .env.prod.example .env
   ```
2. Set strong credentials in `.env`:
   - `POSTGRES_PASSWORD` (unique strong database password; update `DATABASE_URL` to match)
   - `JWT_SECRET_KEY` (generate via `python -c "import secrets; print(secrets.token_hex(32))"`)
   - `GROQ_API_KEY` (optional for RAG Q&A, Investigation, and AI-assisted Review; deterministic features remain active without it)
3. Start all 5 services (`postgres`, `redis`, `backend`, `worker`, `frontend`):
   ```bash
   docker compose up --build -d
   ```
4. Verify readiness and metrics:
   - UI: `http://localhost:8080`
   - Liveness: `curl http://127.0.0.1:8000/api/v1/health/live`
   - Readiness: `curl http://127.0.0.1:8000/api/v1/health/ready`
   - Prometheus metrics: `curl http://127.0.0.1:8000/metrics`

---

## 3. Database Migration & Rollback Strategy (Alembic)

RepoSage AI uses **Alembic** (`backend/alembic/`) supporting PostgreSQL in production and SQLite for local development/testing.

### Apply Migrations
```powershell
cd backend
.\.venv\Scripts\python.exe -m alembic upgrade head
```

### Rollback Last Revision
```powershell
cd backend
.\.venv\Scripts\python.exe -m alembic downgrade -1
```

- **Pre-existing M1–M7 SQLite databases:** Revision `0001_m1_to_m8` inspects existing tables non-destructively and adds `users`, `refresh_tokens`, `user_usage_counters`, `durable_jobs`, and `repositories.owner_user_id` without dropping repository, chunk, symbol, graph, or review records.
- In Docker Compose, the backend container runs `alembic upgrade head` automatically before starting Uvicorn.

---

## 4. Backup & Restore Procedures

### PostgreSQL + ChromaDB Coordinated Backup
Because repository metadata/chunks live in PostgreSQL and embeddings live in ChromaDB (`/app/data/chroma_db`), back up both together during low write traffic:

```bash
# 1. Logical PostgreSQL dump
docker compose exec -T postgres pg_dump -U "${POSTGRES_USER:-reposage}" "${POSTGRES_DB:-reposage}" > backup_$(date +%F).sql

# 2. ChromaDB persistent volume archive
docker run --rm -v reposage-ai_chroma_data:/data -v "$(pwd)":/backup alpine \
  tar czf /backup/chroma_backup_$(date +%F).tar.gz -C /data .
```

### Restore Procedure
```bash
docker compose stop backend worker
docker compose exec -T postgres psql -U "${POSTGRES_USER:-reposage}" "${POSTGRES_DB:-reposage}" < backup_YYYY-MM-DD.sql
docker run --rm -v reposage-ai_chroma_data:/data -v "$(pwd)":/backup alpine \
  sh -c "rm -rf /data/* && tar xzf /backup/chroma_backup_YYYY-MM-DD.tar.gz -C /data"
docker compose start backend worker
```
*(Fallback recovery: If ChromaDB vectors are lost while PostgreSQL chunks remain intact, calling `POST /api/v1/repositories/{id}/index?force=true` rebuilds ChromaDB collections from PostgreSQL.)*

---

## 5. Operations Runbook & Troubleshooting

- **Stuck Jobs After Worker Crash:** On startup and every sweep, `DurableJobWorker` runs `recover_stale_jobs(WORKER_STALE_LOCK_SECONDS)` (default `300s`) to requeue abandoned `running` jobs up to `JOB_DEFAULT_MAX_RETRIES`, or mark them `failed` when exhausted.
- **Redis Temporarily Down:** `/api/v1/health/ready` reports `database: ok`, `redis: unavailable`. Enqueueing falls back cleanly to durable database polling and in-process sliding-window rate limiting until Redis recovers.
- **Groq Outage or Rate Limit:** M4 `/chat` & M5 `/investigate` return structured `429`/`503`/`504` errors cleanly without leaking keys; M6 `/architecture` & M7 `/review` fall back automatically to deterministic AST + static graph analysis.
- **413 Payload Too Large / 429 Rate Limit:** Tune `MAX_REQUEST_BODY_BYTES`, `RATE_LIMIT_REQUESTS_PER_MINUTE`, `LLM_DAILY_REQUEST_QUOTA`, and `LLM_DAILY_TOKEN_QUOTA` in `.env`.
- **Logs & Correlation:** Set `LOG_FORMAT=json` in production. Every response includes `X-Request-ID`; grep logs by `request_id`, `job_id`, or `repository_id`. Tokens matching `Bearer ...`, `gsk_...`, `ghp_...`, `AKIA...` are scrubbed automatically.

# RepoSage AI — Security Analysis, Rule Registry & Code Review Guide (Milestone 7)

> **Important Scope Notice:** RepoSage AI is an **AI-assisted static code review and security analysis aid**. It is **not** a substitute for professional manual security auditing, dynamic application security testing (DAST), penetration testing, or runtime taint analysis. Repository source files are never executed or modified automatically.

---

## 1. Layered Analysis Architecture

Every review run executes inside a bounded LangGraph `StateGraph` (`backend/app/code_review/review_workflow.py`) and strictly distinguishes finding origins via `source_type` and `status`:

1. **Rule-Based Analysis (`RULE_BASED`):** Deterministic Tree-sitter AST pattern checks implemented per language in `quality_rules.py` and `security_rules.py`.
2. **Static Graph Analysis (`STATIC_ANALYSIS`):** Contextual checks powered by Milestone 6's `CodeIntelligenceService` and `SQLAlchemyGraphStore` (`context_analyzer.py`), adding:
   - Upstream caller & entry-handler reachability notes via bounded reverse BFS on static `CALLS` edges (explicitly labeled as structural reachability, **not** proven runtime taint propagation).
   - Cross-file duplicate function/method body detection (`QUAL-STATIC-001`).
   - Circular dependency cycle warnings (`ARCH-STATIC-001`) from Tarjan SCC detection.
3. **LLM-Assisted Review (`LLM_ASSISTED`):** Bounded Groq review (`llm_reviewer.py`) over selected, secret-redacted code chunks framed inside `<untrusted_repository_code>` with anti-prompt-injection instructions.
4. **Validation, Redaction & Prioritization (`validator.py`):**
   - Rejects findings pointing to invalid `repository_id`, nonexistent file paths, out-of-range line spans, or unrecognized rule IDs.
   - Deduplicates overlapping LLM findings already covered by deterministic rules on the same lines and category.
   - Applies defense-in-depth secret redaction (`secret_redactor.py`) before storage or API responses.

---

## 2. Severity vs. Confidence

RepoSage AI keeps **Severity** (potential technical/security impact: `CRITICAL`, `HIGH`, `MEDIUM`, `LOW`, `INFO`) strictly separate from **Confidence** (`HIGH`, `MEDIUM`, `LOW`):

- A high-impact concern detected heuristically with `LOW` confidence (for example, `SEC-AUTH-001` or an uncertain LLM observation) stays labeled `needs_manual_review` or `hypothesis` rather than `confirmed_pattern`.
- Priority scores (`0–100`) combine Severity weight + Confidence weight + Origin reliability (`RULE_BASED` > `STATIC_ANALYSIS` > `LLM_ASSISTED`) + static entry-handler reachability bonus.

---

## 3. Implemented Rule Registry & OWASP Top 10:2021 / CWE Mappings

OWASP mappings reference **OWASP Top 10:2021** and are attached **only** to rules that genuinely map to those categories (never forced onto general code smells):

| Rule ID | Name | Languages | Category | CWE | OWASP Top 10:2021 |
| --- | --- | --- | --- | --- | --- |
| `QUAL-PY-001` | Mutable Default Argument | Python | `bug_risk` | — | — |
| `QUAL-PY-002` | Bare or Empty Exception Handler | Python | `bug_risk` / `code_quality` | CWE-390 / CWE-391 | — |
| `QUAL-PY-003` | Unused Python Import | Python | `code_quality` | — | — |
| `QUAL-PY-004` | Unclosed File Resource | Python | `resource_management` | CWE-775 | — |
| `QUAL-JS-001` | Empty Catch Block | JS, TS/TSX | `bug_risk` | CWE-390 | — |
| `QUAL-ALL-001` | Unreachable Code | Py, JS, TS, Java, C, C++ | `bug_risk` | CWE-561 | — |
| `QUAL-ALL-002` | High Cyclomatic Complexity | Py, JS, TS, Java, C, C++ | `code_quality` | — | — |
| `QUAL-ALL-003` | Suspicious Self-Comparison | Py, JS, TS, Java, C, C++ | `bug_risk` | CWE-571 | — |
| `QUAL-STATIC-001` | Duplicated Function/Method Body | All parsed | `code_quality` | — | — |
| `ARCH-STATIC-001` | Circular Module Dependency Cycle | All parsed | `architecture_risk` | — | — |
| `SEC-INJ-001` | Dynamic SQL Construction | Py, JS, TS, Java | `injection` | CWE-89 | A03:2021 - Injection |
| `SEC-INJ-002` | Unsafe OS Command / Shell Execution | Py, JS, TS, Java, C, C++ | `injection` | CWE-78 | A03:2021 - Injection |
| `SEC-INJ-003` | Dynamic Eval & Unsafe Deserialization | Py, JS, TS | `injection` | CWE-95 / CWE-502 | A03:2021 / A08:2021 |
| `SEC-INJ-004` | Dynamic File Path Access | Py, JS, TS | `injection` | CWE-22 | A01:2021 - Broken Access Control |
| `SEC-SEC-001` | Hardcoded Credentials & Secrets (Redacted) | All supported | `secrets` | CWE-798 | A07:2021 - Identification & Auth Failures |
| `SEC-CRY-001` | Weak Cryptographic Primitive | Py, JS, TS, Java | `cryptography` | CWE-327 | A02:2021 - Cryptographic Failures |
| `SEC-CFG-001` | Disabled TLS Verification | Py, JS, TS | `insecure_config` | CWE-295 | A02:2021 - Cryptographic Failures |
| `SEC-CFG-002` | Permissive CORS / Debug Flag | Py, JS, TS | `insecure_config` | CWE-942 / CWE-489 | A05:2021 - Security Misconfiguration |
| `SEC-AUTH-001` | Missing Authorization Guard Indicator | Python | `auth_and_access` | CWE-862 | A01:2021 - Broken Access Control |
| `SEC-C-001` | Unsafe C/C++ Buffer Functions | C, C++ | `injection` | CWE-120 | — |

---

## 4. Secret Handling & Fix Suggestion Safeguards

- **Secret Redaction:** Detected keys, tokens, private key headers, and connection-string passwords filter out common placeholders (`your_api_key_here`, `test-key`, `changeme`, `${VAR}`) and redact matched literals (`AKIA***[REDACTED]***EF`) before findings, evidence snippets, or LLM prompts are created.
- **Advisory Fix Suggestions (`POST .../suggest-fix`):** Suggestions include `applied: false`, grounded before/after snippets, side effects, and validation checklists. RepoSage AI **never** modifies or commits repository files.
- **Deterministic Fallback:** If `GROQ_API_KEY` is missing, Groq times out, rate-limits, or returns invalid JSON, the workflow completes as `completed_with_fallback` and returns all deterministic + M6 static findings with an explicit `ai_unavailable_reason`.

---

## 5. Known Limitations & False-Positive Controls

- Analysis operates on persisted AST chunks/parsed files without compiling dependencies, executing tests, or computing whole-program interprocedural dataflow taint graphs.
- Route authorization (`SEC-AUTH-001`), debug flags (`SEC-CFG-002`), and dynamic paths (`SEC-INJ-004`) intentionally default to `LOW` confidence / `needs_manual_review` because middleware protections, environment gating, or upstream validators may exist outside the local function scope.

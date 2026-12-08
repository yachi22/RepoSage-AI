import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "./App";

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SAMPLE_REPO = {
  repository_id: "repo-123",
  repository_name: "requests",
  owner: "psf",
  repository_url: "https://github.com/psf/requests",
  default_branch: "main",
  commit_sha: "abcdef1234567890abcdef1234567890abcdef12",
  total_scanned_files: 12,
  supported_source_files: 8,
  unsupported_files: 3,
  skipped_files: 1,
  language_distribution: { python: 8 },
  total_extracted_symbols: 24,
  parsing_errors_count: 0,
  ingestion_status: "completed" as const,
  ingested_at: "2026-12-03T08:00:00Z",
  indexing_status: "indexed" as const,
  indexed_chunks_count: 24,
  embedding_model: "sentence-transformers/all-MiniLM-L6-v2",
  embedding_dimension: 384,
  indexing_error: null,
  indexed_at: "2026-12-03T08:00:05Z",
};

describe("App", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders live backend health metadata and persisted repositories", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "development",
          timestamp: "2026-12-03T08:00:00Z",
          uptime_seconds: 12.34,
        });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse([]);
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    expect(screen.getByRole("heading", { name: "RepoSage AI" })).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText("Backend Connected")).toBeInTheDocument();
    });

    expect(screen.getByText("0.1.0")).toBeInTheDocument();
    expect(screen.getByText("12.34s")).toBeInTheDocument();
  });

  it("displays unreachable error state when backend request fails", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("Network error"));

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Backend Unreachable")).toBeInTheDocument();
    });

    expect(screen.getByText("Network error")).toBeInTheDocument();
  });

  it("re-fetches health status when Refresh is clicked", async () => {
    const user = userEvent.setup();
    let healthCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        healthCalls += 1;
        if (healthCalls === 1) {
          return new Response(null, { status: 503 });
        }
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "development",
          timestamp: "2026-12-03T08:00:05Z",
          uptime_seconds: 15.0,
        });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse([]);
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Backend Unreachable")).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: "Refresh" }));

    await waitFor(() => {
      expect(screen.getByText("Backend Connected")).toBeInTheDocument();
    });
    expect(healthCalls).toBe(2);
  });

  it("supports semantic search with loading, result cards, and error handling", async () => {
    const user = userEvent.setup();
    let failSearch = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "development",
          timestamp: "2026-12-03T08:00:00Z",
          uptime_seconds: 5.0,
        });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse([SAMPLE_REPO]);
      }
      if (url.endsWith("/api/v1/repositories/repo-123/search")) {
        if (failSearch) {
          return jsonResponse({ detail: "Vector index error" }, 500);
        }
        return jsonResponse({
          repository_id: "repo-123",
          query: "Where is user authentication implemented?",
          language_filter: "python",
          top_k: 5,
          score_metric: "cosine_similarity",
          total_results: 1,
          results: [
            {
              chunk_id: "chunk-1",
              relative_path: "src/auth.py",
              symbol_name: "authenticate_user",
              symbol_type: "function",
              language: "python",
              start_line: 10,
              end_line: 35,
              parent_symbol: null,
              similarity_score: 0.872,
              source_code: "def authenticate_user(user):\n    return True",
            },
          ],
        });
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("psf/requests")).toBeInTheDocument();
    });

    const queryInput = screen.getByLabelText("Semantic search query");
    await user.type(queryInput, "Where is user authentication implemented?");
    await user.click(screen.getByRole("button", { name: "Search" }));

    await waitFor(() => {
      expect(screen.getByText("authenticate_user")).toBeInTheDocument();
    });

    expect(screen.getByText("src/auth.py:10-35")).toBeInTheDocument();
    expect(screen.getByText("similarity: 0.872")).toBeInTheDocument();
    expect(screen.getByText(/def authenticate_user/)).toBeInTheDocument();

    // Error state on failed search
    failSearch = true;
    await user.click(screen.getByRole("button", { name: "Search" }));

    await waitFor(() => {
      expect(screen.getByText("Vector index error")).toBeInTheDocument();
    });
  });

  it("ingests a repository URL and displays polling completion", async () => {
    const user = userEvent.setup();
    let repositoriesList: typeof SAMPLE_REPO[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "development",
          timestamp: "2026-12-03T08:00:00Z",
          uptime_seconds: 2.0,
        });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse(repositoriesList);
      }
      if (url.endsWith("/api/v1/repositories/ingest")) {
        repositoriesList = [SAMPLE_REPO];
        return jsonResponse(
          {
            job_id: "job-999",
            status: "pending",
            repository_url: "https://github.com/psf/requests",
            message: "Queued",
          },
          202,
        );
      }
      if (url.endsWith("/api/v1/repositories/jobs/job-999")) {
        return jsonResponse({
          job_id: "job-999",
          status: "completed",
          repository_url: "https://github.com/psf/requests",
          repository_id: "repo-123",
          created_at: "2026-12-03T08:00:00Z",
          updated_at: "2026-12-03T08:00:04Z",
          progress: {
            stage: "completed",
            processed_files: 8,
            total_files: 8,
            extracted_symbols: 24,
          },
          error_details: null,
          summary: null,
        });
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Backend Connected")).toBeInTheDocument();
    });

    await user.type(
      screen.getByLabelText("GitHub Repository URL"),
      "https://github.com/psf/requests",
    );
    await user.click(screen.getByRole("button", { name: "Ingest & Index" }));

    await waitFor(() => {
      expect(screen.getByText("psf/requests")).toBeInTheDocument();
    });

    expect(screen.getByText("Index: indexed")).toBeInTheDocument();
  });

  it("supports grounded repository Q&A with expandable citations and error handling", async () => {
    const user = userEvent.setup();
    let failChat = false;
    let insufficientMode = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "development",
          timestamp: "2026-12-03T08:00:00Z",
          uptime_seconds: 5.0,
        });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse([SAMPLE_REPO]);
      }
      if (url.endsWith("/api/v1/repositories/repo-123/chat")) {
        if (failChat) {
          return jsonResponse(
            { detail: "Groq API key is not configured.", error_code: "llm_not_configured" },
            503,
          );
        }
        if (insufficientMode) {
          return jsonResponse({
            repository_id: "repo-123",
            question: "Where is GraphQL schema?",
            answer: "Insufficient context: no matching code found.",
            citations: [],
            insufficient_context: true,
            retrieved_chunks: 0,
            model: "llama-3.3-70b-versatile",
            usage: {},
          });
        }
        return jsonResponse({
          repository_id: "repo-123",
          question: "Where is user authentication handled?",
          answer: "Authentication is handled in authenticate_user [1].",
          citations: [
            {
              citation_id: "1",
              chunk_id: "chunk-1",
              relative_path: "src/auth.py",
              start_line: 10,
              end_line: 35,
              symbol_name: "authenticate_user",
              symbol_type: "function",
              language: "python",
              parent_symbol: null,
              source_code: "def authenticate_user(username):\n    return True",
            },
          ],
          insufficient_context: false,
          retrieved_chunks: 1,
          model: "llama-3.3-70b-versatile",
          usage: { prompt_tokens: 100, completion_tokens: 20, total_tokens: 120 },
        });
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("psf/requests")).toBeInTheDocument();
    });

    const questionInput = screen.getByLabelText("Repository question");
    await user.type(questionInput, "Where is user authentication handled?");
    await user.click(screen.getByRole("button", { name: "Ask AI" }));

    await waitFor(() => {
      expect(
        screen.getByText("Authentication is handled in authenticate_user [1]."),
      ).toBeInTheDocument();
    });

    expect(screen.getByText("src/auth.py:10-35")).toBeInTheDocument();
    expect(screen.getByText("Validated Citations (1)")).toBeInTheDocument();

    // Expand source preview on citation
    await user.click(screen.getByRole("button", { name: "View source" }));
    expect(screen.getByText(/def authenticate_user/)).toBeInTheDocument();

    // Insufficient context state
    insufficientMode = true;
    await user.type(questionInput, "Where is GraphQL schema?");
    await user.click(screen.getByRole("button", { name: "Ask AI" }));

    await waitFor(() => {
      expect(screen.getByText("Insufficient context")).toBeInTheDocument();
    });

    // Error state when Groq key is missing
    failChat = true;
    await user.type(questionInput, "Check error handling");
    await user.click(screen.getByRole("button", { name: "Ask AI" }));

    await waitFor(() => {
      expect(screen.getByText("Groq API key is not configured.")).toBeInTheDocument();
    });
  });

  it("supports LangGraph agentic repository investigation, finding/citation expansion, and errors", async () => {
    const user = userEvent.setup();
    let failInvestigate = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "development",
          timestamp: "2026-12-03T08:00:00Z",
          uptime_seconds: 5.0,
        });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse([SAMPLE_REPO]);
      }
      if (url.endsWith("/api/v1/repositories/repo-123/investigate")) {
        if (failInvestigate) {
          return jsonResponse(
            { detail: "Investigation timed out", error_code: "investigation_timeout" },
            504,
          );
        }
        return jsonResponse({
          repository_id: "repo-123",
          question: "Investigate authentication flow",
          status: "completed",
          objective: "Trace authentication and session validation",
          summary: "Authentication relies on verify_token [1].",
          technical_explanation: "verify_token validates incoming bearer tokens [1].",
          evidence_backed_reasoning: "Directly observed in auth module [1].",
          findings: [
            {
              title: "Token Verification",
              explanation: "verify_token checks HMAC signatures [1].",
              reasoning: "Confirmed in src/auth.py lines 10-35.",
              citation_ids: ["1"],
            },
          ],
          citations: [
            {
              citation_id: "1",
              chunk_id: "chunk-1",
              relative_path: "src/auth.py",
              start_line: 10,
              end_line: 35,
              symbol_name: "verify_token",
              symbol_type: "function",
              language: "python",
              parent_symbol: null,
              source_code: "def verify_token(token):\n    return True",
            },
          ],
          unanswered_questions: ["How are refresh tokens rotated?"],
          iterations: 2,
          evidence_count: 1,
          confidence: "medium",
          limitations: ["Static code inspection only."],
          model: "llama-3.3-70b-versatile",
          usage: { prompt_tokens: 300, completion_tokens: 90, total_tokens: 390 },
        });
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("psf/requests")).toBeInTheDocument();
    });

    const invInput = screen.getByLabelText("Investigation question");
    await user.type(invInput, "Investigate authentication flow");
    await user.click(screen.getByRole("button", { name: "Run Investigation" }));

    await waitFor(() => {
      expect(
        screen.getByText("Trace authentication and session validation"),
      ).toBeInTheDocument();
    });

    expect(screen.getByText("Confidence: medium")).toBeInTheDocument();
    expect(screen.getByText("2 iter • 1 chunks")).toBeInTheDocument();
    expect(screen.getByText("Token Verification")).toBeInTheDocument();
    expect(screen.getByText("How are refresh tokens rotated?")).toBeInTheDocument();
    expect(screen.getByText("Static code inspection only.")).toBeInTheDocument();

    // Expand finding reasoning and citation source
    await user.click(screen.getByRole("button", { name: "Expand finding" }));
    expect(screen.getByText(/Confirmed in src\/auth\.py lines 10-35\./)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "View citation source" }));
    expect(screen.getByText(/def verify_token/)).toBeInTheDocument();

    // Error state
    failInvestigate = true;
    await user.click(screen.getByRole("button", { name: "Run Investigation" }));

    await waitFor(() => {
      expect(screen.getByText("Investigation timed out")).toBeInTheDocument();
    });
  });

  it("renders Code Intelligence tabs, interactive SVG graph, symbol/dependency explorers, and call-chain tracing", async () => {
    const user = userEvent.setup();

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "development",
          timestamp: "2026-12-03T08:00:00Z",
          uptime_seconds: 5.0,
        });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse([{ ...SAMPLE_REPO, analysis_status: "completed" }]);
      }
      if (url.includes("/api/v1/repositories/repo-123/architecture/graph")) {
        return jsonResponse({
          repository_id: "repo-123",
          graph_type: "architecture",
          total_nodes_available: 2,
          total_edges_available: 1,
          truncated: false,
          nodes: [
            {
              id: "fn:login",
              repository_id: "repo-123",
              label: "login",
              type: "function",
              file_path: "src/auth.py",
              language: "python",
              start_line: 4,
              end_line: 10,
              metadata: {},
            },
            {
              id: "fn:verify_token",
              repository_id: "repo-123",
              label: "verify_token",
              type: "function",
              file_path: "src/tokens.py",
              language: "python",
              start_line: 1,
              end_line: 8,
              metadata: {},
            },
          ],
          edges: [
            {
              id: "edge-1",
              repository_id: "repo-123",
              source: "fn:login",
              target: "fn:verify_token",
              type: "CALLS",
              confidence: "resolved",
              file_path: "src/auth.py",
              start_line: 6,
              end_line: 6,
              metadata: {},
            },
          ],
        });
      }
      if (url.includes("/api/v1/repositories/repo-123/architecture")) {
        return jsonResponse({
          repository_id: "repo-123",
          repository_name: "requests",
          owner: "psf",
          analysis_status: "completed",
          analyzed_at: "2026-12-03T08:01:00Z",
          summary: "Modular Python architecture centered on authentication and transport.",
          llm_summary_used: false,
          total_symbols: 24,
          total_dependencies: 9,
          total_graph_nodes: 32,
          total_graph_edges: 40,
          directories: [{ path: "src", file_count: 8, symbol_count: 24, languages: { python: 8 } }],
          important_files: ["src/auth.py"],
          detected_modules: ["src.auth", "src.tokens"],
          entry_points: [
            {
              id: "fn:login",
              name: "login",
              component_type: "function",
              file_path: "src/auth.py",
              start_line: 4,
              end_line: 10,
              incoming_count: 0,
              outgoing_count: 2,
              reason: "Entry handler with zero static callers",
            },
          ],
          high_connectivity_components: [],
          inferred_layers: [{ layer_name: "Authentication Layer", modules: ["src.auth"], basis: "heuristic" }],
          circular_dependencies: [],
          isolated_modules: [],
          potential_bottlenecks: [],
          extracted_facts: ["24 Tree-sitter symbols extracted across 8 files."],
          static_inferences: ["src/auth acts as an authentication boundary."],
          limitations: ["Dynamic dispatch cannot be resolved statically."],
        });
      }
      if (url.includes("/api/v1/repositories/repo-123/symbols/fn%3Averify_token")) {
        return jsonResponse({
          symbol: {
            symbol_id: "fn:verify_token",
            repository_id: "repo-123",
            file_path: "src/tokens.py",
            name: "verify_token",
            qualified_name: "src.tokens.verify_token",
            symbol_type: "function",
            start_line: 1,
            end_line: 8,
            language: "python",
            parent_symbol_id: null,
            signature: "def verify_token(token: str) -> bool",
            docstring: "Validate signed HMAC token.",
            parameters: ["token: str"],
            return_annotation: "bool",
            bases: [],
            decorators: [],
            metadata: {},
          },
          incoming_edges: [
            {
              id: "edge-1",
              repository_id: "repo-123",
              source: "fn:login",
              target: "fn:verify_token",
              type: "CALLS",
              confidence: "resolved",
              file_path: "src/auth.py",
              start_line: 6,
              end_line: 6,
              metadata: {},
            },
          ],
          outgoing_edges: [],
          related_nodes: [],
        });
      }
      if (url.includes("/api/v1/repositories/repo-123/symbols")) {
        return jsonResponse({
          repository_id: "repo-123",
          total: 1,
          limit: 20,
          offset: 0,
          items: [
            {
              symbol_id: "fn:verify_token",
              repository_id: "repo-123",
              file_path: "src/tokens.py",
              name: "verify_token",
              qualified_name: "src.tokens.verify_token",
              symbol_type: "function",
              start_line: 1,
              end_line: 8,
              language: "python",
              parent_symbol_id: null,
              signature: "def verify_token(token: str) -> bool",
              docstring: "Validate signed HMAC token.",
              parameters: ["token: str"],
              return_annotation: "bool",
              bases: [],
              decorators: [],
              metadata: {},
            },
          ],
        });
      }
      if (url.includes("/api/v1/repositories/repo-123/dependencies")) {
        return jsonResponse({
          repository_id: "repo-123",
          total: 1,
          limit: 25,
          offset: 0,
          circular_dependencies: [],
          isolated_modules: [],
          items: [
            {
              dependency_id: "dep-1",
              repository_id: "repo-123",
              source_file: "src/auth.py",
              source_module: "src.auth",
              target_module: "src.tokens",
              target_file: "src/tokens.py",
              imported_symbols: ["verify_token"],
              language: "python",
              is_relative: false,
              is_internal: true,
              resolution_status: "resolved",
              line_number: 1,
              raw_statement: "from src.tokens import verify_token",
            },
          ],
        });
      }
      if (url.includes("/api/v1/repositories/repo-123/call-graph")) {
        return jsonResponse({
          repository_id: "repo-123",
          root_symbol_id: "fn:login",
          root_symbol_name: "login",
          direction: "both",
          depth: 2,
          truncated: false,
          nodes: [
            {
              id: "fn:login",
              repository_id: "repo-123",
              label: "login",
              type: "function",
              file_path: "src/auth.py",
              language: "python",
              start_line: 4,
              end_line: 10,
              metadata: {},
            },
          ],
          edges: [],
          limitations: ["Dynamic callbacks excluded."],
        });
      }
      if (url.endsWith("/api/v1/repositories/repo-123/call-chain")) {
        return jsonResponse({
          repository_id: "repo-123",
          query_summary: "login -> verify_token",
          max_depth: 4,
          total_paths: 1,
          paths: [
            {
              path_id: "path-1",
              confirmed: true,
              has_uncertain_links: false,
              steps: [
                {
                  step_index: 0,
                  symbol_id: "fn:login",
                  symbol_name: "login",
                  symbol_type: "function",
                  file_path: "src/auth.py",
                  start_line: 4,
                  end_line: 10,
                  edge_confidence: null,
                  call_site_line: null,
                },
                {
                  step_index: 1,
                  symbol_id: "fn:verify_token",
                  symbol_name: "verify_token",
                  symbol_type: "function",
                  file_path: "src/tokens.py",
                  start_line: 1,
                  end_line: 8,
                  edge_confidence: "resolved",
                  call_site_line: 6,
                },
              ],
            },
          ],
          insufficient_static_info: false,
          explanation: "Found 1 confirmed static call chain.",
          limitations: [],
        });
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    await waitFor(() => {
      expect(
        screen.getByText("Modular Python architecture centered on authentication and transport."),
      ).toBeInTheDocument();
    });
    expect(screen.getByText("24 Tree-sitter symbols extracted across 8 files.")).toBeInTheDocument();

    // Switch to Architecture Graph tab and select node
    await user.click(screen.getByRole("tab", { name: "Architecture Graph" }));
    await waitFor(() => {
      expect(screen.getByRole("img", { name: "Repository architecture graph" })).toBeInTheDocument();
    });
    await user.click(screen.getByText("login"));
    expect(screen.getByText(/Location: src\/auth\.py:4-10/)).toBeInTheDocument();

    // Switch to Symbol Explorer tab and inspect symbol detail
    await user.click(screen.getByRole("tab", { name: "Symbol Explorer" }));
    await waitFor(() => {
      expect(screen.getByText("src.tokens.verify_token")).toBeInTheDocument();
    });
    await user.click(screen.getByText("src.tokens.verify_token"));
    await waitFor(() => {
      expect(screen.getByText("Validate signed HMAC token.")).toBeInTheDocument();
    });

    // Switch to Dependency Explorer tab
    await user.click(screen.getByRole("tab", { name: "Dependency Explorer" }));
    await waitFor(() => {
      expect(screen.getByText("from src.tokens import verify_token")).toBeInTheDocument();
    });

    // Switch to Call Graph Explorer tab and trace call chain
    await user.click(screen.getByRole("tab", { name: "Call Graph Explorer" }));
    await waitFor(() => {
      expect(screen.getByText("Dynamic callbacks excluded.")).toBeInTheDocument();
    });

    await user.type(screen.getByLabelText("Source symbol"), "login");
    await user.type(screen.getByLabelText("Target symbol"), "verify_token");
    await user.click(screen.getByRole("button", { name: "Trace Call Chains" }));

    await waitFor(() => {
      expect(screen.getByText("Found 1 confirmed static call chain.")).toBeInTheDocument();
    });
    expect(screen.getByText("Confirmed Static Chain")).toBeInTheDocument();
  });

  it("supports AI Code Review & Security dashboard, filters, finding detail, fix suggestions, and error states", async () => {
    const user = userEvent.setup();
    let failReview = false;

    const findingItem = {
      finding_id: "find-sqli-1",
      review_id: "rev-1",
      repository_id: "repo-123",
      title: "Potential SQL injection via dynamic SQL string construction",
      description: "Interpolated SQL query detected.",
      category: "injection",
      severity: "HIGH",
      confidence: "MEDIUM",
      source_type: "RULE_BASED",
      status: "likely_issue",
      file_path: "src/db.py",
      start_line: 12,
      end_line: 12,
      evidence: '12: cursor.execute(f"SELECT * FROM users WHERE id = {uid}")',
      recommendation: "Use parameterized SQL queries.",
      rule_id: "SEC-INJ-001",
      language: "python",
      cwe_id: "CWE-89",
      owasp_category: "A03:2021 - Injection",
      owasp_reference: "OWASP Top 10:2021",
      priority_score: 74.0,
      priority_rationale: "Priority 74.0/100",
      related_symbols: ["src.db.fetch_user"],
      reachability_notes: "Static call graph indicates upstream callers including `login_route`.",
      metadata: {},
    };

    const completedRun = {
      review_id: "rev-1",
      repository_id: "repo-123",
      status: "completed",
      scope: "full",
      ai_requested: true,
      ai_used: true,
      ai_unavailable_reason: null,
      model: "llama-3.3-70b-versatile",
      files_scanned: 5,
      rules_executed: 18,
      counts: {
        total_findings: 1,
        critical: 0,
        high: 1,
        medium: 0,
        low: 0,
        info: 0,
        rule_based_count: 1,
        static_analysis_count: 0,
        llm_assisted_count: 0,
      },
      prioritization_explanation: "Severity + Confidence + Origin + Reachability.",
      limitations: ["Static & AI-assisted review only."],
      usage: { prompt_tokens: 150, completion_tokens: 50, total_tokens: 200 },
      started_at: "2026-12-04T12:00:00Z",
      completed_at: "2026-12-04T12:00:02Z",
      error_message: null,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "development",
          timestamp: "2026-12-04T12:00:00Z",
          uptime_seconds: 5.0,
        });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse([SAMPLE_REPO]);
      }
      if (url.endsWith("/api/v1/repositories/repo-123/reviews") && (!init?.method || init.method === "GET")) {
        return jsonResponse({ repository_id: "repo-123", total: 0, items: [] });
      }
      if (url.endsWith("/api/v1/repositories/repo-123/review") && init?.method === "POST") {
        if (failReview) {
          return jsonResponse({ detail: "Review workflow timed out" }, 504);
        }
        return jsonResponse(completedRun);
      }
      if (url.includes("/api/v1/repositories/repo-123/reviews/rev-1/findings")) {
        if (url.includes("severity=CRITICAL")) {
          return jsonResponse({
            review_id: "rev-1",
            repository_id: "repo-123",
            total: 0,
            limit: 10,
            offset: 0,
            items: [],
          });
        }
        return jsonResponse({
          review_id: "rev-1",
          repository_id: "repo-123",
          total: 1,
          limit: 10,
          offset: 0,
          items: [findingItem],
        });
      }
      if (url.endsWith("/api/v1/repositories/repo-123/findings/find-sqli-1")) {
        return jsonResponse(findingItem);
      }
      if (url.endsWith("/api/v1/repositories/repo-123/findings/find-sqli-1/suggest-fix")) {
        return jsonResponse({
          finding_id: "find-sqli-1",
          review_id: "rev-1",
          repository_id: "repo-123",
          rule_id: "SEC-INJ-001",
          file_path: "src/db.py",
          start_line: 12,
          end_line: 12,
          applied: false,
          disclaimer:
            "Advisory suggestion only. Repository files are never automatically modified; review and test changes before applying.",
          explanation: "Interpolated SQL values enable SQL injection.",
          why_it_matters: "Attackers can alter query predicates.",
          suggested_correction: "Bind query parameters with placeholders.",
          before_snippet: findingItem.evidence,
          after_snippet: 'cursor.execute("SELECT * FROM users WHERE id = ?", (uid,))',
          potential_side_effects: ["Verify DB placeholder syntax."],
          validation_steps: ["Test special characters as input."],
          llm_generated: true,
          model: "llama-3.3-70b-versatile",
        });
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("psf/requests")).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: "Run Security & Code Review" }));

    await waitFor(() => {
      expect(
        screen.getByText("Potential SQL injection via dynamic SQL string construction"),
      ).toBeInTheDocument();
    });

    // Click finding to inspect detail + CWE/OWASP + M6 reachability
    await user.click(
      screen.getByText("Potential SQL injection via dynamic SQL string construction"),
    );
    await waitFor(() => {
      expect(screen.getByText("CWE-89")).toBeInTheDocument();
    });
    expect(screen.getByText("A03:2021 - Injection")).toBeInTheDocument();
    expect(
      screen.getByText(/Static call graph indicates upstream callers/),
    ).toBeInTheDocument();

    // Generate advisory fix suggestion
    await user.click(screen.getByRole("button", { name: "Suggest Fix" }));
    await waitFor(() => {
      expect(screen.getByText("Advisory Fix Suggestion (Not Applied)")).toBeInTheDocument();
    });
    expect(
      screen.getByText(/Repository files are never automatically modified/),
    ).toBeInTheDocument();

    // Severity filter empty state
    await user.selectOptions(screen.getByLabelText("Filter finding severity"), "CRITICAL");
    await waitFor(() => {
      expect(screen.getByText("No findings match the current filters.")).toBeInTheDocument();
    });

    // Error handling
    failReview = true;
    await user.click(screen.getByRole("button", { name: "Run Security & Code Review" }));
    await waitFor(() => {
      expect(screen.getByText("Review workflow timed out")).toBeInTheDocument();
    });
  });

  it("supports M8 authentication sign-in/out and durable job management", async () => {
    const user = userEvent.setup();
    window.localStorage.clear();

    let cancelled = false;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/health")) {
        return jsonResponse({
          status: "ok",
          service: "RepoSage AI",
          version: "0.1.0",
          environment: "production",
          timestamp: "2026-12-05T00:00:00Z",
          uptime_seconds: 5.0,
        });
      }
      if (url.endsWith("/api/v1/auth/login") && init?.method === "POST") {
        return jsonResponse({
          access_token: "acc-tok-1",
          refresh_token: "ref-tok-1",
          token_type: "bearer",
          expires_in_seconds: 1800,
          user: {
            user_id: "usr-1",
            email: "alice@example.com",
            username: "alice",
            is_active: true,
            created_at: "2026-12-05T00:00:00Z",
          },
        });
      }
      if (url.endsWith("/api/v1/auth/logout")) {
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/api/v1/repositories")) {
        return jsonResponse([]);
      }
      if (url.endsWith("/api/v1/jobs")) {
        return jsonResponse({
          total: 1,
          items: [
            {
              job_id: "job-durable-12345",
              job_type: "review",
              status: cancelled ? "cancelled" : "queued",
              owner_user_id: "usr-1",
              repository_id: "repo-123",
              repository_url: null,
              idempotency_key: null,
              progress: { stage: "queued", processed_files: 0, total_files: 0, extracted_symbols: 0 },
              result: null,
              error_details: null,
              attempt: 0,
              max_retries: 2,
              cancel_requested: cancelled,
              created_at: "2026-12-05T00:00:00Z",
              started_at: null,
              completed_at: null,
              updated_at: "2026-12-05T00:00:00Z",
            },
          ],
        });
      }
      if (url.endsWith("/api/v1/jobs/job-durable-12345/cancel") && init?.method === "POST") {
        cancelled = true;
        return jsonResponse({
          job_id: "job-durable-12345",
          job_type: "review",
          status: "cancelled",
          owner_user_id: "usr-1",
          repository_id: "repo-123",
          repository_url: null,
          idempotency_key: null,
          progress: { stage: "cancelled", processed_files: 0, total_files: 0, extracted_symbols: 0 },
          result: null,
          error_details: "Cancelled by user.",
          attempt: 0,
          max_retries: 2,
          cancel_requested: true,
          created_at: "2026-12-05T00:00:00Z",
          started_at: null,
          completed_at: "2026-12-05T00:00:01Z",
          updated_at: "2026-12-05T00:00:01Z",
        });
      }
      return new Response(null, { status: 404 });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Durable Background Jobs \(1\)/)).toBeInTheDocument();
    });

    // Cancel durable job
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => {
      expect(screen.getByText("cancelled")).toBeInTheDocument();
    });

    // Sign in flow
    await user.click(screen.getByRole("button", { name: "Sign In / Register" }));
    await user.type(screen.getByLabelText("Username or email"), "alice");
    await user.type(screen.getByLabelText("Password"), "StrongPass!123");
    await user.click(screen.getByRole("button", { name: "Sign In" }));

    await waitFor(() => {
      expect(screen.getByText(/Signed in as/)).toBeInTheDocument();
    });
    expect(screen.getByText("alice")).toBeInTheDocument();

    // Sign out
    await user.click(screen.getByRole("button", { name: "Sign Out" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign In / Register" })).toBeInTheDocument();
    });
  });

  it("attaches Bearer authorization and handles 401 refresh rotation across search, chat, investigate, review, and suggest-fix", async () => {
    const clientApi = await import("./api/client");
    window.localStorage.setItem("reposage_access_token", "expired-tok");
    window.localStorage.setItem("reposage_refresh_token", "refresh-tok");
    const seenAuthHeaders: Record<string, string[]> = {};
    let refreshed = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const authHeader = new Headers(init?.headers).get("Authorization") ?? "none";
      seenAuthHeaders[url] = [...(seenAuthHeaders[url] ?? []), authHeader];

      if (url.endsWith("/api/v1/auth/refresh")) {
        refreshed = true;
        return jsonResponse({
          access_token: "fresh-tok",
          refresh_token: "refresh-tok-2",
          token_type: "bearer",
          expires_in_seconds: 1800,
          user: {
            user_id: "usr-1",
            email: "alice@example.com",
            username: "alice",
            is_active: true,
            created_at: "2026-12-05T00:00:00Z",
          },
        });
      }

      if (url.endsWith("/api/v1/repositories/repo-123/search") && !refreshed) {
        return new Response(null, { status: 401 });
      }
      if (url.endsWith("/api/v1/repositories/repo-123/search")) {
        return jsonResponse({
          repository_id: "repo-123",
          query: "test",
          top_k: 5,
          language_filter: null,
          total_results: 0,
          results: [],
        });
      }
      if (url.endsWith("/api/v1/repositories/repo-123/chat")) {
        return jsonResponse({
          repository_id: "repo-123",
          question: "q",
          answer: "ok [1]",
          citations: [],
          insufficient_context: false,
          retrieved_chunks: 1,
          model: "openai/gpt-oss-120b",
          usage: { total_tokens: 10 },
        });
      }
      if (url.endsWith("/api/v1/repositories/repo-123/investigate")) {
        return jsonResponse({
          repository_id: "repo-123",
          question: "q",
          status: "completed",
          objective: "obj",
          summary: "sum",
          technical_explanation: "tech",
          evidence_backed_reasoning: "reas",
          findings: [],
          citations: [],
          unanswered_questions: [],
          iterations: 1,
          evidence_count: 1,
          confidence: "medium",
          limitations: [],
          model: "openai/gpt-oss-120b",
          usage: { total_tokens: 20 },
        });
      }
      if (url.includes("/reviews/rev-1/findings")) {
        return jsonResponse({
          review_id: "rev-1",
          repository_id: "repo-123",
          total: 0,
          limit: 10,
          offset: 0,
          items: [],
        });
      }
      if (url.endsWith("/findings/find-1/suggest-fix")) {
        return jsonResponse({
          finding_id: "find-1",
          review_id: "rev-1",
          repository_id: "repo-123",
          rule_id: "QUAL-PY-002",
          file_path: "a.py",
          start_line: 1,
          end_line: 2,
          applied: false,
          disclaimer: "Advisory suggestion only.",
          explanation: "exp",
          why_it_matters: "why",
          suggested_correction: "fix",
          before_snippet: "before",
          after_snippet: "after",
          potential_side_effects: [],
          validation_steps: [],
          llm_generated: true,
          model: "openai/gpt-oss-120b",
        });
      }
      return new Response(null, { status: 404 });
    });

    await clientApi.searchRepository("repo-123", { query: "test", top_k: 5, language: null });
    await clientApi.askRepositoryQuestion("repo-123", { question: "q", top_k: 5, language: null });
    await clientApi.investigateRepository("repo-123", {
      question: "q",
      max_iterations: 2,
      top_k_per_query: 5,
      language: null,
    });
    await clientApi.fetchReviewFindings("repo-123", "rev-1");
    await clientApi.requestFixSuggestion("repo-123", "find-1", true);

    expect(refreshed).toBe(true);
    expect(seenAuthHeaders["/api/v1/repositories/repo-123/search"]).toEqual([
      "Bearer expired-tok",
      "Bearer fresh-tok",
    ]);
    expect(seenAuthHeaders["/api/v1/repositories/repo-123/chat"]).toEqual(["Bearer fresh-tok"]);
    expect(seenAuthHeaders["/api/v1/repositories/repo-123/investigate"]).toEqual(["Bearer fresh-tok"]);
    expect(seenAuthHeaders["/api/v1/repositories/repo-123/reviews/rev-1/findings"]).toEqual(["Bearer fresh-tok"]);
    expect(seenAuthHeaders["/api/v1/repositories/repo-123/findings/find-1/suggest-fix"]).toEqual(["Bearer fresh-tok"]);
    window.localStorage.clear();
  });
});

import type {
  AnalyzeRepositoryResponse,
  ArchitectureGraphResponse,
  ArchitectureOverviewResponse,
  CallChainRequest,
  CallChainResponse,
  CallGraphResponse,
  CreateDurableJobRequest,
  DependencyListResponse,
  DurableJobListResponse,
  DurableJobResponse,
  FindingCategory,
  FindingSeverity,
  FindingSourceType,
  FixSuggestionResponse,
  GraphEdgeType,
  GraphNodeType,
  GraphViewType,
  HealthResponse,
  IngestRepositoryResponse,
  InvestigateRepositoryRequest,
  InvestigateRepositoryResponse,
  JobStatusResponse,
  LoginRequest,
  RegisterRequest,
  ReindexRepositoryResponse,
  RepositoryChatRequest,
  RepositoryChatResponse,
  RepositoryInventoryResponse,
  RepositoryMetadata,
  ResolutionStatus,
  ReviewFinding,
  ReviewFindingsResponse,
  ReviewHistoryResponse,
  ReviewRunResponse,
  SemanticSearchRequest,
  SemanticSearchResponse,
  StartReviewRequest,
  SymbolDetailResponse,
  SymbolListResponse,
  TokenResponse,
  UserProfile,
} from "../types/api";

const rawBaseUrl = import.meta.env.VITE_API_BASE_URL ?? "";
const API_BASE_URL = rawBaseUrl.replace(/\/+$/, "");
const ACCESS_TOKEN_STORAGE_KEY = "reposage_access_token";
const REFRESH_TOKEN_STORAGE_KEY = "reposage_refresh_token";
const USER_STORAGE_KEY = "reposage_user_profile";

let onSessionExpiredCallback: (() => void) | null = null;

export function setSessionExpiredHandler(handler: (() => void) | null): void {
  onSessionExpiredCallback = handler;
}

export function getStoredUser(): UserProfile | null {
  try {
    const raw = window.localStorage.getItem(USER_STORAGE_KEY);
    return raw ? (JSON.parse(raw) as UserProfile) : null;
  } catch {
    return null;
  }
}

export function getAccessToken(): string | null {
  try {
    return window.localStorage.getItem(ACCESS_TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

function saveAuthSession(payload: TokenResponse): void {
  try {
    window.localStorage.setItem(ACCESS_TOKEN_STORAGE_KEY, payload.access_token);
    window.localStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, payload.refresh_token);
    window.localStorage.setItem(USER_STORAGE_KEY, JSON.stringify(payload.user));
  } catch {
    // Ignore storage failures in restricted browser modes
  }
}

export function clearAuthSession(): void {
  try {
    window.localStorage.removeItem(ACCESS_TOKEN_STORAGE_KEY);
    window.localStorage.removeItem(REFRESH_TOKEN_STORAGE_KEY);
    window.localStorage.removeItem(USER_STORAGE_KEY);
  } catch {
    // Ignore
  }
}

async function refreshSessionToken(): Promise<string | null> {
  let refreshToken: string | null = null;
  try {
    refreshToken = window.localStorage.getItem(REFRESH_TOKEN_STORAGE_KEY);
  } catch {
    refreshToken = null;
  }
  if (!refreshToken) return null;

  const response = await fetch(buildApiUrl("/api/v1/auth/refresh"), {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ refresh_token: refreshToken }),
  });
  if (!response.ok) {
    clearAuthSession();
    onSessionExpiredCallback?.();
    return null;
  }
  const tokens = (await response.json()) as TokenResponse;
  saveAuthSession(tokens);
  return tokens.access_token;
}

export async function apiFetch(
  path: string,
  init: RequestInit = {},
  timeoutMs = 95000,
): Promise<Response> {
  const controller = new AbortController();
  const callerSignal = init.signal;
  const abortListener = () => controller.abort();
  if (callerSignal) {
    if (callerSignal.aborted) controller.abort();
    else callerSignal.addEventListener("abort", abortListener, { once: true });
  }
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);

  const buildHeaders = (tokenOverride?: string | null): Headers => {
    const h = new Headers(init.headers);
    const token = tokenOverride !== undefined ? tokenOverride : getAccessToken();
    if (token && !h.has("Authorization")) {
      h.set("Authorization", `Bearer ${token}`);
    }
    return h;
  };

  try {
    const url = buildApiUrl(path);
    const response = await fetch(url, {
      ...init,
      headers: buildHeaders(),
      signal: controller.signal,
    });

    if (response.status === 401 && !path.startsWith("/api/v1/auth/")) {
      const hadToken = Boolean(getAccessToken());
      if (hadToken) {
        const renewed = await refreshSessionToken();
        if (renewed) {
          return await fetch(url, {
            ...init,
            headers: buildHeaders(renewed),
            signal: controller.signal,
          });
        }
      }
    }
    return response;
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError" && !callerSignal?.aborted) {
      throw new Error("Request timed out while waiting for RepoSage AI backend.");
    }
    throw err;
  } finally {
    window.clearTimeout(timer);
    if (callerSignal) {
      callerSignal.removeEventListener("abort", abortListener);
    }
  }
}

export function buildApiUrl(path: string): string {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE_URL}${normalizedPath}`;
}

async function parseErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: string };
    if (payload && typeof payload.detail === "string" && payload.detail.trim()) {
      return payload.detail;
    }
  } catch {
    // Ignore non-JSON error responses
  }
  return fallback;
}

export async function fetchHealthStatus(
  signal?: AbortSignal,
): Promise<HealthResponse> {
  const response = await fetch(buildApiUrl("/api/v1/health"), {
    method: "GET",
    headers: { Accept: "application/json" },
    signal,
  });

  if (!response.ok) {
    throw new Error(`Backend responded with HTTP ${response.status}`);
  }

  return (await response.json()) as HealthResponse;
}

export async function listRepositories(
  signal?: AbortSignal,
): Promise<RepositoryMetadata[]> {
  const response = await apiFetch("/api/v1/repositories", {
    method: "GET",
    headers: { Accept: "application/json" },
    signal,
  });

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(response, `Failed to load repositories (HTTP ${response.status})`),
    );
  }

  return (await response.json()) as RepositoryMetadata[];
}

export async function ingestRepository(
  repositoryUrl: string,
): Promise<IngestRepositoryResponse> {
  const response = await apiFetch("/api/v1/repositories/ingest", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify({ repository_url: repositoryUrl }),
  });

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(response, `Ingestion request failed (HTTP ${response.status})`),
    );
  }

  return (await response.json()) as IngestRepositoryResponse;
}

export async function fetchJobStatus(
  jobId: string,
  signal?: AbortSignal,
): Promise<JobStatusResponse> {
  const response = await apiFetch(`/api/v1/repositories/jobs/${jobId}`, {
    method: "GET",
    headers: { Accept: "application/json" },
    signal,
  });

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(response, `Failed to fetch job status (HTTP ${response.status})`),
    );
  }

  return (await response.json()) as JobStatusResponse;
}

export async function fetchRepositoryInventory(
  repositoryId: string,
  signal?: AbortSignal,
): Promise<RepositoryInventoryResponse> {
  const response = await apiFetch(`/api/v1/repositories/${repositoryId}`, {
    method: "GET",
    headers: { Accept: "application/json" },
    signal,
  });

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to fetch repository inventory (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as RepositoryInventoryResponse;
}

export async function reindexRepository(
  repositoryId: string,
): Promise<ReindexRepositoryResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/index?force=true`,
    {
      method: "POST",
      headers: { Accept: "application/json" },
    },
    120000,
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(response, `Re-indexing failed (HTTP ${response.status})`),
    );
  }

  return (await response.json()) as ReindexRepositoryResponse;
}

export async function searchRepository(
  repositoryId: string,
  request: SemanticSearchRequest,
  signal?: AbortSignal,
): Promise<SemanticSearchResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/search`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(request),
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(response, `Semantic search failed (HTTP ${response.status})`),
    );
  }

  return (await response.json()) as SemanticSearchResponse;
}

export async function askRepositoryQuestion(
  repositoryId: string,
  request: RepositoryChatRequest,
  signal?: AbortSignal,
): Promise<RepositoryChatResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/chat`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(request),
      signal,
    },
    120000,
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(response, `Repository Q&A failed (HTTP ${response.status})`),
    );
  }

  return (await response.json()) as RepositoryChatResponse;
}

export async function investigateRepository(
  repositoryId: string,
  request: InvestigateRepositoryRequest,
  signal?: AbortSignal,
): Promise<InvestigateRepositoryResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/investigate`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(request),
      signal,
    },
    120000,
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Repository investigation failed (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as InvestigateRepositoryResponse;
}

export async function analyzeRepository(
  repositoryId: string,
  signal?: AbortSignal,
): Promise<AnalyzeRepositoryResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/analyze`,
    {
      method: "POST",
      headers: { Accept: "application/json" },
      signal,
    },
    120000,
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Static code analysis failed (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as AnalyzeRepositoryResponse;
}

export async function fetchArchitectureOverview(
  repositoryId: string,
  includeLlmSummary = false,
  signal?: AbortSignal,
): Promise<ArchitectureOverviewResponse> {
  const query = new URLSearchParams();
  if (includeLlmSummary) {
    query.set("include_llm_summary", "true");
  }
  const suffix = query.toString() ? `?${query.toString()}` : "";
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/architecture${suffix}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load architecture overview (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as ArchitectureOverviewResponse;
}

export async function fetchArchitectureGraph(
  repositoryId: string,
  params: {
    graph_type?: GraphViewType;
    node_types?: GraphNodeType[];
    edge_types?: GraphEdgeType[];
    search?: string;
    limit_nodes?: number;
    limit_edges?: number;
  } = {},
  signal?: AbortSignal,
): Promise<ArchitectureGraphResponse> {
  const query = new URLSearchParams();
  if (params.graph_type) query.set("graph_type", params.graph_type);
  if (params.node_types && params.node_types.length > 0) {
    for (const nt of params.node_types) {
      query.append("node_types", nt);
    }
  }
  if (params.edge_types && params.edge_types.length > 0) {
    for (const et of params.edge_types) {
      query.append("edge_types", et);
    }
  }
  if (params.search) query.set("search", params.search);
  if (params.limit_nodes !== undefined) query.set("limit_nodes", String(params.limit_nodes));
  if (params.limit_edges !== undefined) query.set("limit_edges", String(params.limit_edges));

  const suffix = query.toString() ? `?${query.toString()}` : "";
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/architecture/graph${suffix}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load architecture graph (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as ArchitectureGraphResponse;
}

export async function fetchRepositorySymbols(
  repositoryId: string,
  params: {
    symbol_type?: string;
    language?: string;
    file_path?: string;
    q?: string;
    limit?: number;
    offset?: number;
  } = {},
  signal?: AbortSignal,
): Promise<SymbolListResponse> {
  const query = new URLSearchParams();
  if (params.symbol_type) query.set("symbol_type", params.symbol_type);
  if (params.language) query.set("language", params.language);
  if (params.file_path) query.set("file_path", params.file_path);
  if (params.q) query.set("q", params.q);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.offset !== undefined) query.set("offset", String(params.offset));

  const suffix = query.toString() ? `?${query.toString()}` : "";
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/symbols${suffix}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load symbols (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as SymbolListResponse;
}

export async function fetchSymbolDetail(
  repositoryId: string,
  symbolId: string,
  signal?: AbortSignal,
): Promise<SymbolDetailResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/symbols/${encodeURIComponent(symbolId)}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load symbol detail (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as SymbolDetailResponse;
}

export async function fetchRepositoryDependencies(
  repositoryId: string,
  params: {
    file_path?: string;
    module?: string;
    language?: string;
    relationship_type?: "internal" | "external";
    resolution_status?: ResolutionStatus;
    limit?: number;
    offset?: number;
  } = {},
  signal?: AbortSignal,
): Promise<DependencyListResponse> {
  const query = new URLSearchParams();
  if (params.file_path) query.set("file_path", params.file_path);
  if (params.module) query.set("module", params.module);
  if (params.language) query.set("language", params.language);
  if (params.relationship_type) query.set("relationship_type", params.relationship_type);
  if (params.resolution_status) query.set("resolution_status", params.resolution_status);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.offset !== undefined) query.set("offset", String(params.offset));

  const suffix = query.toString() ? `?${query.toString()}` : "";
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/dependencies${suffix}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load dependencies (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as DependencyListResponse;
}

export async function fetchCallGraph(
  repositoryId: string,
  params: {
    symbol?: string;
    depth?: number;
    direction?: "outgoing" | "incoming" | "both";
    limit?: number;
  } = {},
  signal?: AbortSignal,
): Promise<CallGraphResponse> {
  const query = new URLSearchParams();
  if (params.symbol) query.set("symbol", params.symbol);
  if (params.depth !== undefined) query.set("depth", String(params.depth));
  if (params.direction) query.set("direction", params.direction);
  if (params.limit !== undefined) query.set("limit", String(params.limit));

  const suffix = query.toString() ? `?${query.toString()}` : "";
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/call-graph${suffix}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load call graph (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as CallGraphResponse;
}

export async function traceCallChains(
  repositoryId: string,
  request: CallChainRequest,
  signal?: AbortSignal,
): Promise<CallChainResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/call-chain`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(request),
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Call-chain tracing failed (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as CallChainResponse;
}

export async function startRepositoryReview(
  repositoryId: string,
  request: StartReviewRequest = {},
  signal?: AbortSignal,
): Promise<ReviewRunResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/review`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(request),
      signal,
    },
    120000,
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(response, `Code review failed (HTTP ${response.status})`),
    );
  }

  return (await response.json()) as ReviewRunResponse;
}

export async function fetchReviewHistory(
  repositoryId: string,
  signal?: AbortSignal,
): Promise<ReviewHistoryResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/reviews`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load review history (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as ReviewHistoryResponse;
}

export async function fetchReviewStatus(
  repositoryId: string,
  reviewId: string,
  signal?: AbortSignal,
): Promise<ReviewRunResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/reviews/${encodeURIComponent(reviewId)}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load review status (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as ReviewRunResponse;
}

export async function fetchReviewFindings(
  repositoryId: string,
  reviewId: string,
  params: {
    severity?: FindingSeverity;
    category?: FindingCategory;
    source_type?: FindingSourceType;
    language?: string;
    file_path?: string;
    limit?: number;
    offset?: number;
  } = {},
  signal?: AbortSignal,
): Promise<ReviewFindingsResponse> {
  const query = new URLSearchParams();
  if (params.severity) query.set("severity", params.severity);
  if (params.category) query.set("category", params.category);
  if (params.source_type) query.set("source_type", params.source_type);
  if (params.language) query.set("language", params.language);
  if (params.file_path) query.set("file_path", params.file_path);
  if (params.limit !== undefined) query.set("limit", String(params.limit));
  if (params.offset !== undefined) query.set("offset", String(params.offset));

  const suffix = query.toString() ? `?${query.toString()}` : "";
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/reviews/${encodeURIComponent(reviewId)}/findings${suffix}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load review findings (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as ReviewFindingsResponse;
}

export async function fetchFindingDetail(
  repositoryId: string,
  findingId: string,
  signal?: AbortSignal,
): Promise<ReviewFinding> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/findings/${encodeURIComponent(findingId)}`,
    {
      headers: { Accept: "application/json" },
      signal,
    },
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to load finding detail (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as ReviewFinding;
}

export async function requestFixSuggestion(
  repositoryId: string,
  findingId: string,
  includeLlmRefinement = true,
  signal?: AbortSignal,
): Promise<FixSuggestionResponse> {
  const response = await apiFetch(
    `/api/v1/repositories/${repositoryId}/findings/${encodeURIComponent(findingId)}/suggest-fix`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify({ include_llm_refinement: includeLlmRefinement }),
      signal,
    },
    120000,
  );

  if (!response.ok) {
    throw new Error(
      await parseErrorDetail(
        response,
        `Failed to generate fix suggestion (HTTP ${response.status})`,
      ),
    );
  }

  return (await response.json()) as FixSuggestionResponse;
}

export async function registerAccount(
  request: RegisterRequest,
): Promise<TokenResponse> {
  const response = await apiFetch("/api/v1/auth/register", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(request),
  });
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response, `Registration failed (HTTP ${response.status})`));
  }
  const tokens = (await response.json()) as TokenResponse;
  saveAuthSession(tokens);
  return tokens;
}

export async function loginAccount(
  request: LoginRequest,
): Promise<TokenResponse> {
  const response = await apiFetch("/api/v1/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(request),
  });
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response, `Login failed (HTTP ${response.status})`));
  }
  const tokens = (await response.json()) as TokenResponse;
  saveAuthSession(tokens);
  return tokens;
}

export async function logoutAccount(): Promise<void> {
  let refreshToken: string | null = null;
  try {
    refreshToken = window.localStorage.getItem(REFRESH_TOKEN_STORAGE_KEY);
  } catch {
    refreshToken = null;
  }
  if (refreshToken && getAccessToken()) {
    try {
      await apiFetch("/api/v1/auth/logout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });
    } catch {
      // Best-effort token revocation on logout
    }
  }
  clearAuthSession();
}

export async function fetchCurrentUser(signal?: AbortSignal): Promise<UserProfile> {
  const response = await apiFetch("/api/v1/auth/me", {
    headers: { Accept: "application/json" },
    signal,
  });
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response, `Failed to load user (HTTP ${response.status})`));
  }
  return (await response.json()) as UserProfile;
}

export async function enqueueDurableJob(
  request: CreateDurableJobRequest,
): Promise<DurableJobResponse> {
  const response = await apiFetch("/api/v1/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(request),
  });
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response, `Failed to queue job (HTTP ${response.status})`));
  }
  return (await response.json()) as DurableJobResponse;
}

export async function listDurableJobs(
  repositoryId?: string,
  signal?: AbortSignal,
): Promise<DurableJobListResponse> {
  const suffix = repositoryId ? `?repository_id=${encodeURIComponent(repositoryId)}` : "";
  const response = await apiFetch(`/api/v1/jobs${suffix}`, {
    headers: { Accept: "application/json" },
    signal,
  });
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response, `Failed to load jobs (HTTP ${response.status})`));
  }
  return (await response.json()) as DurableJobListResponse;
}

export async function cancelDurableJob(
  jobId: string,
): Promise<DurableJobResponse> {
  const response = await apiFetch(`/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response, `Failed to cancel job (HTTP ${response.status})`));
  }
  return (await response.json()) as DurableJobResponse;
}

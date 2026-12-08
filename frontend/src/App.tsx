import { FormEvent, useCallback, useEffect, useRef, useState } from "react";

import {
  cancelDurableJob,
  clearAuthSession,
  fetchHealthStatus,
  fetchJobStatus,
  getStoredUser,
  ingestRepository,
  listDurableJobs,
  listRepositories,
  reindexRepository,
  searchRepository,
  setSessionExpiredHandler,
} from "./api/client";
import { AuthPanel } from "./components/AuthPanel";
import { CodeIntelligencePanel } from "./components/CodeIntelligencePanel";
import { CodeReviewPanel } from "./components/CodeReviewPanel";
import { RepositoryChatPanel } from "./components/RepositoryChatPanel";
import { RepositoryInfoPanel } from "./components/RepositoryInfoPanel";
import { RepositoryInvestigatePanel } from "./components/RepositoryInvestigatePanel";
import { SearchResultCard } from "./components/SearchResultCard";
import { StatusBadge } from "./components/StatusBadge";
import type {
  ConnectionState,
  DurableJobResponse,
  HealthResponse,
  JobStatusResponse,
  RepositoryMetadata,
  SemanticSearchResponse,
  UserProfile,
} from "./types/api";

const SUPPORTED_LANGUAGES = [
  "python",
  "javascript",
  "typescript",
  "java",
  "c",
  "cpp",
];

export default function App() {
  const [connectionState, setConnectionState] = useState<ConnectionState>("loading");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  const [repositories, setRepositories] = useState<RepositoryMetadata[]>([]);
  const [selectedRepoId, setSelectedRepoId] = useState<string | null>(null);

  const [repoUrlInput, setRepoUrlInput] = useState("");
  const [isSubmittingIngest, setIsSubmittingIngest] = useState(false);
  const [ingestError, setIngestError] = useState<string | null>(null);
  const [activeJob, setActiveJob] = useState<JobStatusResponse | null>(null);

  const [isReindexing, setIsReindexing] = useState(false);

  const [searchQuery, setSearchQuery] = useState("");
  const [topK, setTopK] = useState(5);
  const [languageFilter, setLanguageFilter] = useState<string>("");
  const [isSearching, setIsSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchResponse, setSearchResponse] = useState<SemanticSearchResponse | null>(null);

  const [currentUser, setCurrentUser] = useState<UserProfile | null>(() => getStoredUser());
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);
  const [durableJobs, setDurableJobs] = useState<DurableJobResponse[]>([]);

  const pollTimerRef = useRef<number | null>(null);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const loadRepositories = useCallback(async (signal?: AbortSignal) => {
    try {
      const items = await listRepositories(signal);
      setRepositories(items);
      setSelectedRepoId((current) => {
        if (current && items.some((r) => r.repository_id === current)) {
          return current;
        }
        return items[0]?.repository_id ?? null;
      });
    } catch {
      // Initial repository list fetch can silently skip when backend is offline or unauthenticated
    }
    try {
      const jobsRes = await listDurableJobs(undefined, signal);
      setDurableJobs(jobsRes.items);
    } catch {
      // Optional durable jobs list unavailable if unauthenticated or offline
    }
  }, []);

  useEffect(() => {
    setSessionExpiredHandler(() => {
      clearAuthSession();
      setCurrentUser(null);
      setSessionNotice("Your session expired. Please sign in again.");
      setRepositories([]);
      setSelectedRepoId(null);
    });
    return () => setSessionExpiredHandler(null);
  }, []);

  const loadHealth = useCallback(
    async (signal?: AbortSignal) => {
      setConnectionState("loading");
      setHealthError(null);

      try {
        const payload = await fetchHealthStatus(signal);
        setHealth(payload);
        setConnectionState("connected");
        void loadRepositories(signal);
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        const message =
          error instanceof Error ? error.message : "Unable to reach backend API.";
        setHealth(null);
        setHealthError(message);
        setConnectionState("error");
      }
    },
    [loadRepositories],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadHealth(controller.signal);
    return () => {
      controller.abort();
      stopPolling();
    };
  }, [loadHealth, stopPolling]);

  const pollJobUntilComplete = useCallback(
    async (jobId: string) => {
      try {
        const job = await fetchJobStatus(jobId);
        setActiveJob(job);

        if (job.status === "completed") {
          await loadRepositories();
          if (job.repository_id) {
            setSelectedRepoId(job.repository_id);
          }
          setSearchResponse(null);
          return;
        }

        if (job.status === "failed") {
          setIngestError(job.error_details ?? "Repository ingestion failed.");
          return;
        }

        pollTimerRef.current = window.setTimeout(() => {
          void pollJobUntilComplete(jobId);
        }, 600);
      } catch (error) {
        const message =
          error instanceof Error ? error.message : "Failed to poll job status.";
        setIngestError(message);
      }
    },
    [loadRepositories],
  );

  const handleIngestSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    stopPolling();
    setIngestError(null);
    setActiveJob(null);

    const trimmed = repoUrlInput.trim();
    if (!trimmed) {
      setIngestError("Please enter a public HTTPS GitHub repository URL.");
      return;
    }

    setIsSubmittingIngest(true);
    try {
      const queued = await ingestRepository(trimmed);
      setActiveJob({
        job_id: queued.job_id,
        status: queued.status,
        repository_url: queued.repository_url,
        repository_id: null,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        progress: {
          stage: queued.status,
          processed_files: 0,
          total_files: 0,
          extracted_symbols: 0,
        },
        error_details: null,
        summary: null,
      });
      void pollJobUntilComplete(queued.job_id);
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "Failed to queue ingestion.";
      setIngestError(message);
    } finally {
      setIsSubmittingIngest(false);
    }
  };

  const selectedRepository =
    repositories.find((repo) => repo.repository_id === selectedRepoId) ?? null;

  const handleReindex = async () => {
    if (!selectedRepository) {
      return;
    }
    setIsReindexing(true);
    setSearchError(null);
    try {
      await reindexRepository(selectedRepository.repository_id);
      await loadRepositories();
    } catch (error) {
      const message = error instanceof Error ? error.message : "Re-indexing failed.";
      setSearchError(message);
    } finally {
      setIsReindexing(false);
    }
  };

  const handleSearchSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selectedRepository) {
      return;
    }
    const trimmedQuery = searchQuery.trim();
    if (!trimmedQuery) {
      setSearchError("Enter a search query to search indexed code.");
      return;
    }

    setIsSearching(true);
    setSearchError(null);
    try {
      const result = await searchRepository(selectedRepository.repository_id, {
        query: trimmedQuery,
        top_k: topK,
        language: languageFilter || null,
      });
      setSearchResponse(result);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Search request failed.";
      setSearchError(message);
      setSearchResponse(null);
    } finally {
      setIsSearching(false);
    }
  };

  const availableLanguageOptions = selectedRepository
    ? Array.from(
        new Set([
          ...Object.keys(selectedRepository.language_distribution),
          ...SUPPORTED_LANGUAGES,
        ]),
      )
    : SUPPORTED_LANGUAGES;

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <div className="mx-auto max-w-6xl px-6 py-10">
        <header className="flex flex-col gap-4 border-b border-slate-800 pb-6 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="text-xs font-semibold uppercase tracking-widest text-indigo-400">
              GitHub Repository Intelligence Platform
            </p>
            <h1 className="mt-1 text-3xl font-bold tracking-tight text-white">
              RepoSage AI
            </h1>
            <p className="mt-1.5 max-w-2xl text-sm text-slate-400">
              Ingest public GitHub repositories, index Tree-sitter code chunks in ChromaDB,
              and run semantic code search with exact source line references.
            </p>
          </div>
          <div className="flex flex-col items-end gap-2">
            <div className="flex items-center gap-3">
              <StatusBadge state={connectionState} />
              <button
                type="button"
                onClick={() => void loadHealth()}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-slate-500 hover:bg-slate-800"
              >
                Refresh
              </button>
            </div>
            <AuthPanel
              user={currentUser}
              sessionNotice={sessionNotice}
              onAuthenticated={(user) => {
                setCurrentUser(user);
                setSessionNotice(null);
                void loadRepositories();
              }}
              onLoggedOut={() => {
                setCurrentUser(null);
                setRepositories([]);
                setSelectedRepoId(null);
                setDurableJobs([]);
                void loadRepositories();
              }}
            />
          </div>
        </header>

        <main className="mt-8 space-y-6">
          <div className="grid gap-6 lg:grid-cols-3">
            {/* Ingestion Form & Job Status */}
            <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-6 lg:col-span-2">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
                Ingest Public GitHub Repository
              </h2>

              <form onSubmit={(e) => void handleIngestSubmit(e)} className="mt-4 flex flex-col gap-3 sm:flex-row">
                <label htmlFor="repo-url-input" className="sr-only">
                  GitHub Repository URL
                </label>
                <input
                  id="repo-url-input"
                  type="url"
                  value={repoUrlInput}
                  onChange={(e) => setRepoUrlInput(e.target.value)}
                  placeholder="https://github.com/psf/requests"
                  className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3.5 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={isSubmittingIngest}
                  className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {isSubmittingIngest ? "Queuing..." : "Ingest & Index"}
                </button>
              </form>

              {ingestError && (
                <div
                  role="alert"
                  className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200"
                >
                  {ingestError}
                </div>
              )}

              {activeJob && (
                <div className="mt-4 rounded-lg border border-slate-800 bg-slate-950/70 p-4 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-slate-300">
                      Job {activeJob.job_id.slice(0, 12)}
                    </span>
                    <span className="rounded-full bg-indigo-500/20 px-2.5 py-0.5 font-medium capitalize text-indigo-300">
                      {activeJob.status}
                    </span>
                  </div>
                  {activeJob.progress && (
                    <p className="mt-2 text-slate-400">
                      Stage: <span className="text-slate-200">{activeJob.progress.stage}</span>
                      {activeJob.progress.total_files > 0 &&
                        ` • ${activeJob.progress.total_files} source files`}
                      {activeJob.progress.extracted_symbols > 0 &&
                        ` • ${activeJob.progress.extracted_symbols} symbols`}
                    </p>
                  )}
                </div>
              )}

              {repositories.length > 0 && (
                <div className="mt-5 border-t border-slate-800 pt-4">
                  <label
                    htmlFor="repo-select"
                    className="block text-xs font-medium text-slate-400"
                  >
                    Persisted Repositories ({repositories.length})
                  </label>
                  <select
                    id="repo-select"
                    value={selectedRepoId ?? ""}
                    onChange={(e) => {
                      setSelectedRepoId(e.target.value || null);
                      setSearchResponse(null);
                      setSearchError(null);
                    }}
                    className="mt-2 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
                  >
                    {repositories.map((repo) => (
                      <option key={repo.repository_id} value={repo.repository_id}>
                        {repo.owner}/{repo.repository_name} ({repo.indexing_status} •{" "}
                        {repo.indexed_chunks_count} chunks)
                      </option>
                    ))}
                  </select>
                </div>
              )}

              {durableJobs.length > 0 && (
                <div className="mt-5 border-t border-slate-800 pt-4">
                  <div className="flex items-center justify-between text-xs text-slate-400">
                    <span className="font-medium">Durable Background Jobs ({durableJobs.length})</span>
                    <button
                      type="button"
                      onClick={() => void loadRepositories()}
                      className="text-indigo-300 hover:text-indigo-200"
                    >
                      Refresh Jobs
                    </button>
                  </div>
                  <div className="mt-2 space-y-1.5">
                    {durableJobs.slice(0, 5).map((job) => (
                      <div
                        key={job.job_id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs"
                      >
                        <span className="font-mono text-slate-300">
                          {job.job_type} • {job.job_id.slice(0, 10)}
                        </span>
                        <div className="flex items-center gap-2">
                          <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] capitalize text-slate-200">
                            {job.status}
                          </span>
                          {(job.status === "queued" || job.status === "running") && (
                            <button
                              type="button"
                              onClick={() => {
                                void cancelDurableJob(job.job_id)
                                  .then(() => void loadRepositories())
                                  .catch((err) => {
                                    setIngestError(
                                      err instanceof Error
                                        ? err.message
                                        : "Failed to cancel job.",
                                    );
                                  });
                              }}
                              className="rounded border border-rose-500/40 px-2 py-0.5 text-[11px] text-rose-200 hover:bg-rose-500/10"
                            >
                              Cancel
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </section>

            {/* Backend Health */}
            <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-6 lg:col-span-1">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
                Backend Health
              </h2>

              {connectionState === "loading" && (
                <p className="mt-4 text-sm text-slate-400">
                  Querying FastAPI health endpoint...
                </p>
              )}

              {connectionState === "connected" && health && (
                <dl className="mt-4 space-y-2.5 text-sm">
                  <div className="flex justify-between gap-2">
                    <dt className="text-slate-400">Service</dt>
                    <dd className="font-medium text-slate-100">{health.service}</dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-slate-400">Version</dt>
                    <dd className="font-mono text-slate-100">{health.version}</dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-slate-400">Environment</dt>
                    <dd className="font-mono text-indigo-300">{health.environment}</dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-slate-400">Uptime</dt>
                    <dd className="font-mono text-slate-100">
                      {health.uptime_seconds.toFixed(2)}s
                    </dd>
                  </div>
                </dl>
              )}

              {connectionState === "error" && (
                <div className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
                  <p className="font-semibold">Connection failed</p>
                  <p className="mt-1 text-rose-300">{healthError}</p>
                </div>
              )}
            </section>
          </div>

          {/* Selected Repository Information */}
          {selectedRepository && (
            <RepositoryInfoPanel
              repository={selectedRepository}
              onReindex={() => void handleReindex()}
              isReindexing={isReindexing}
            />
          )}

          {/* Static Code Intelligence & Architecture Analysis */}
          <CodeIntelligencePanel
            repository={selectedRepository}
            languageOptions={availableLanguageOptions}
          />

          {/* AI Code Review & Security Analysis */}
          <CodeReviewPanel
            repository={selectedRepository}
            languageOptions={availableLanguageOptions}
          />

          {/* Grounded Repository Q&A */}
          <RepositoryChatPanel
            repository={selectedRepository}
            languageOptions={availableLanguageOptions}
          />

          {/* LangGraph Agentic Repository Investigation */}
          <RepositoryInvestigatePanel
            repository={selectedRepository}
            languageOptions={availableLanguageOptions}
          />

          {/* Semantic Code Search */}
          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-6">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
                Semantic Code Search
              </h2>
              <span className="text-xs text-slate-400">
                Vector search over Tree-sitter AST chunks (cosine similarity)
              </span>
            </div>

            {!selectedRepository ? (
              <p className="mt-4 text-sm text-slate-400">
                Ingest a public GitHub repository above to enable semantic code search.
              </p>
            ) : (
              <>
                <form
                  onSubmit={(e) => void handleSearchSubmit(e)}
                  className="mt-4 grid gap-3 sm:grid-cols-12"
                >
                  <div className="sm:col-span-7">
                    <label htmlFor="semantic-search-input" className="sr-only">
                      Semantic search query
                    </label>
                    <input
                      id="semantic-search-input"
                      type="text"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Where is user authentication implemented?"
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3.5 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <div className="sm:col-span-2">
                    <label htmlFor="language-filter-select" className="sr-only">
                      Language filter
                    </label>
                    <select
                      id="language-filter-select"
                      value={languageFilter}
                      onChange={(e) => setLanguageFilter(e.target.value)}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200 focus:border-indigo-500 focus:outline-none"
                    >
                      <option value="">All languages</option>
                      {availableLanguageOptions.map((lang) => (
                        <option key={lang} value={lang}>
                          {lang}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="sm:col-span-1">
                    <label htmlFor="top-k-select" className="sr-only">
                      Result limit
                    </label>
                    <select
                      id="top-k-select"
                      value={topK}
                      onChange={(e) => setTopK(Number(e.target.value))}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-sm text-slate-200 focus:border-indigo-500 focus:outline-none"
                    >
                      {[3, 5, 10, 20].map((k) => (
                        <option key={k} value={k}>
                          Top {k}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="sm:col-span-2">
                    <button
                      type="submit"
                      disabled={
                        isSearching || selectedRepository.indexing_status !== "indexed"
                      }
                      className="w-full rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white transition hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {isSearching ? "Searching..." : "Search"}
                    </button>
                  </div>
                </form>

                {selectedRepository.indexing_status !== "indexed" && (
                  <p className="mt-3 text-xs text-amber-300">
                    Repository indexing status is{" "}
                    <span className="font-mono">{selectedRepository.indexing_status}</span>.
                    Search becomes available once indexing completes.
                  </p>
                )}

                {searchError && (
                  <div
                    role="alert"
                    className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200"
                  >
                    {searchError}
                  </div>
                )}

                {searchResponse && (
                  <div className="mt-6 space-y-4">
                    <p className="text-xs text-slate-400">
                      Found{" "}
                      <span className="font-semibold text-slate-200">
                        {searchResponse.total_results}
                      </span>{" "}
                      matching code chunk{searchResponse.total_results === 1 ? "" : "s"}
                      {searchResponse.language_filter
                        ? ` in ${searchResponse.language_filter}`
                        : ""}
                      .
                    </p>

                    {searchResponse.results.length === 0 ? (
                      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-6 text-center text-sm text-slate-400">
                        No matching code chunks found for this query.
                      </div>
                    ) : (
                      <div className="space-y-4">
                        {searchResponse.results.map((result) => (
                          <SearchResultCard key={result.chunk_id} result={result} />
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </>
            )}
          </section>
        </main>
      </div>
    </div>
  );
}

import { useCallback, useEffect, useState } from "react";

import {
  fetchFindingDetail,
  fetchReviewFindings,
  fetchReviewHistory,
  requestFixSuggestion,
  startRepositoryReview,
} from "../api/client";
import type {
  FindingCategory,
  FindingConfidence,
  FindingSeverity,
  FindingSourceType,
  FixSuggestionResponse,
  RepositoryMetadata,
  ReviewFinding,
  ReviewFindingsResponse,
  ReviewRunResponse,
  ReviewScope,
} from "../types/api";

interface CodeReviewPanelProps {
  repository: RepositoryMetadata | null;
  languageOptions: string[];
}

const SEVERITY_BADGE: Record<FindingSeverity, string> = {
  CRITICAL: "border-rose-500/50 bg-rose-500/20 text-rose-200",
  HIGH: "border-orange-500/40 bg-orange-500/15 text-orange-200",
  MEDIUM: "border-amber-500/40 bg-amber-500/15 text-amber-200",
  LOW: "border-sky-500/40 bg-sky-500/15 text-sky-200",
  INFO: "border-slate-600 bg-slate-800 text-slate-300",
};

const CONFIDENCE_BADGE: Record<FindingConfidence, string> = {
  HIGH: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  MEDIUM: "border-indigo-500/40 bg-indigo-500/10 text-indigo-300",
  LOW: "border-slate-700 bg-slate-800/80 text-slate-300",
};

const SOURCE_BADGE: Record<FindingSourceType, string> = {
  RULE_BASED: "border-teal-500/40 bg-teal-500/10 text-teal-200",
  STATIC_ANALYSIS: "border-purple-500/40 bg-purple-500/10 text-purple-200",
  LLM_ASSISTED: "border-indigo-400/40 bg-indigo-500/15 text-indigo-200",
};

const ALL_CATEGORIES: FindingCategory[] = [
  "injection",
  "secrets",
  "auth_and_access",
  "insecure_config",
  "cryptography",
  "bug_risk",
  "code_quality",
  "resource_management",
  "validation",
  "architecture_risk",
];

export function CodeReviewPanel({
  repository,
  languageOptions,
}: CodeReviewPanelProps) {
  const repoId = repository?.repository_id ?? null;

  // Controls
  const [scope, setScope] = useState<ReviewScope>("full");
  const [aiAssisted, setAiAssisted] = useState(true);
  const [isRunningReview, setIsRunningReview] = useState(false);

  // History & Active Review
  const [history, setHistory] = useState<ReviewRunResponse[]>([]);
  const [activeReview, setActiveReview] = useState<ReviewRunResponse | null>(null);
  const [isLoadingHistory, setIsLoadingHistory] = useState(false);

  // Findings Explorer & Filters
  const [findingsData, setFindingsData] = useState<ReviewFindingsResponse | null>(null);
  const [isLoadingFindings, setIsLoadingFindings] = useState(false);
  const [severityFilter, setSeverityFilter] = useState<"" | FindingSeverity>("");
  const [categoryFilter, setCategoryFilter] = useState<"" | FindingCategory>("");
  const [sourceFilter, setSourceFilter] = useState<"" | FindingSourceType>("");
  const [languageFilter, setLanguageFilter] = useState("");
  const [fileFilter, setFileFilter] = useState("");
  const [offset, setOffset] = useState(0);

  // Selected Finding & Fix Suggestion
  const [selectedFinding, setSelectedFinding] = useState<ReviewFinding | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [fixSuggestion, setFixSuggestion] = useState<FixSuggestionResponse | null>(null);
  const [isLoadingFix, setIsLoadingFix] = useState(false);

  const [error, setError] = useState<string | null>(null);

  const loadFindings = useCallback(
    async (reviewId: string, pageOffset = offset) => {
      if (!repoId) return;
      setIsLoadingFindings(true);
      setError(null);
      try {
        const res = await fetchReviewFindings(repoId, reviewId, {
          severity: severityFilter || undefined,
          category: categoryFilter || undefined,
          source_type: sourceFilter || undefined,
          language: languageFilter || undefined,
          file_path: fileFilter.trim() || undefined,
          limit: 10,
          offset: pageOffset,
        });
        setFindingsData(res);
      } catch (err) {
        setError(
          err instanceof Error ? err.message : "Failed to load review findings.",
        );
      } finally {
        setIsLoadingFindings(false);
      }
    },
    [
      categoryFilter,
      fileFilter,
      languageFilter,
      offset,
      repoId,
      severityFilter,
      sourceFilter,
    ],
  );

  const loadHistory = useCallback(async () => {
    if (!repoId) return;
    setIsLoadingHistory(true);
    setError(null);
    try {
      const res = await fetchReviewHistory(repoId);
      setHistory(res.items);
      if (res.items.length > 0) {
        setActiveReview(res.items[0]);
      } else {
        setActiveReview(null);
        setFindingsData(null);
      }
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to load review history.",
      );
    } finally {
      setIsLoadingHistory(false);
    }
  }, [repoId]);

  useEffect(() => {
    setHistory([]);
    setActiveReview(null);
    setFindingsData(null);
    setSelectedFinding(null);
    setFixSuggestion(null);
    setOffset(0);
    setError(null);
    if (repoId) {
      void loadHistory();
    }
  }, [loadHistory, repoId]);

  useEffect(() => {
    if (activeReview?.review_id) {
      void loadFindings(activeReview.review_id, offset);
    }
  }, [activeReview?.review_id, loadFindings, offset]);

  async function handleStartReview() {
    if (!repoId) return;
    setIsRunningReview(true);
    setError(null);
    setSelectedFinding(null);
    setFixSuggestion(null);
    setOffset(0);
    try {
      const run = await startRepositoryReview(repoId, {
        scope,
        ai_assisted: aiAssisted,
      });
      setActiveReview(run);
      setHistory((prev) => [run, ...prev.filter((r) => r.review_id !== run.review_id)]);
      await loadFindings(run.review_id, 0);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to complete code review.",
      );
    } finally {
      setIsRunningReview(false);
    }
  }

  async function handleSelectFinding(finding: ReviewFinding) {
    if (!repoId) return;
    setFixSuggestion(null);
    setIsLoadingDetail(true);
    setError(null);
    try {
      const fresh = await fetchFindingDetail(repoId, finding.finding_id);
      setSelectedFinding(fresh);
    } catch {
      // Fall back to list item if detail reload fails unexpectedly
      setSelectedFinding(finding);
    } finally {
      setIsLoadingDetail(false);
    }
  }

  async function handleSuggestFix() {
    if (!repoId || !selectedFinding) return;
    setIsLoadingFix(true);
    setError(null);
    try {
      const suggestion = await requestFixSuggestion(
        repoId,
        selectedFinding.finding_id,
        aiAssisted,
      );
      setFixSuggestion(suggestion);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to generate fix suggestion.",
      );
    } finally {
      setIsLoadingFix(false);
    }
  }

  return (
    <section
      aria-label="AI Code Review & Security Analysis"
      className="rounded-xl border border-slate-800 bg-slate-900/70 p-6"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-lg font-semibold text-white">
              Review & Security Analysis
            </h2>
            {activeReview && (
              <span className="rounded-full border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-0.5 text-xs font-medium text-indigo-200">
                {activeReview.status}
              </span>
            )}
          </div>
          <p className="mt-1 text-sm text-slate-400">
            Evidence-backed static security & quality rules, M6 reachability checks, and bounded AI review.
          </p>
        </div>

        {repository && (
          <div className="flex flex-wrap items-center gap-2.5">
            <select
              aria-label="Review scope"
              value={scope}
              onChange={(e) => setScope(e.target.value as ReviewScope)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            >
              <option value="full">Full Review (Security + Quality)</option>
              <option value="security_only">Security Only</option>
              <option value="quality_only">Code Quality Only</option>
            </select>

            <label className="flex items-center gap-1.5 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={aiAssisted}
                onChange={(e) => setAiAssisted(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-700 bg-slate-950 text-indigo-500"
              />
              AI-assisted (Groq)
            </label>

            <button
              type="button"
              onClick={() => void handleStartReview()}
              disabled={isRunningReview}
              className="rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isRunningReview ? "Running Review..." : "Run Security & Code Review"}
            </button>
          </div>
        )}
      </div>

      {!repository ? (
        <div className="mt-4 rounded-lg border border-dashed border-slate-700 bg-slate-950/50 p-4 text-sm text-slate-400">
          Ingest and select a repository above to run deterministic security rules, quality checks, and AI-assisted code review.
        </div>
      ) : (
        <div className="mt-5 space-y-5">
          {error && (
            <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
              {error}
            </div>
          )}

          {/* Review History Selector */}
          {history.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-300">
              <div className="flex flex-wrap items-center gap-2">
                <label htmlFor="review-history-select" className="text-slate-400">
                  Review Run:
                </label>
                <select
                  id="review-history-select"
                  value={activeReview?.review_id ?? ""}
                  onChange={(e) => {
                    const match = history.find((r) => r.review_id === e.target.value) ?? null;
                    setActiveReview(match);
                    setSelectedFinding(null);
                    setFixSuggestion(null);
                    setOffset(0);
                  }}
                  className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200"
                >
                  {history.map((run) => (
                    <option key={run.review_id} value={run.review_id}>
                      {new Date(run.started_at).toLocaleString()} — {run.scope} ({run.counts.total_findings} findings)
                    </option>
                  ))}
                </select>
              </div>
              {activeReview?.completed_at && (
                <span className="text-slate-400">
                  Completed {new Date(activeReview.completed_at).toLocaleString()} •{" "}
                  {activeReview.files_scanned} files scanned • {activeReview.rules_executed} rules
                </span>
              )}
            </div>
          )}

          {isLoadingHistory && !activeReview ? (
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-6 text-center text-xs text-slate-400">
              Loading repository review history...
            </div>
          ) : !activeReview ? (
            <div className="rounded-lg border border-dashed border-slate-700 bg-slate-950/50 p-6 text-center text-xs text-slate-400">
              No reviews have been run for this repository yet. Click{" "}
              <span className="font-semibold text-slate-200">Run Security & Code Review</span>{" "}
              to inspect vulnerabilities, secrets, and code quality.
            </div>
          ) : (
            <div className="space-y-5">
              {/* A. Review Overview Summary */}
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-6">
                <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                  <p className="text-[11px] uppercase text-slate-400">Total Findings</p>
                  <p className="mt-1 text-lg font-semibold text-white">
                    {activeReview.counts.total_findings}
                  </p>
                </div>
                <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-3">
                  <p className="text-[11px] uppercase text-rose-300">Critical</p>
                  <p className="mt-1 text-lg font-semibold text-rose-100">
                    {activeReview.counts.critical}
                  </p>
                </div>
                <div className="rounded-lg border border-orange-500/30 bg-orange-500/10 p-3">
                  <p className="text-[11px] uppercase text-orange-300">High</p>
                  <p className="mt-1 text-lg font-semibold text-orange-100">
                    {activeReview.counts.high}
                  </p>
                </div>
                <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3">
                  <p className="text-[11px] uppercase text-amber-300">Medium</p>
                  <p className="mt-1 text-lg font-semibold text-amber-100">
                    {activeReview.counts.medium}
                  </p>
                </div>
                <div className="rounded-lg border border-sky-500/30 bg-sky-500/10 p-3">
                  <p className="text-[11px] uppercase text-sky-300">Low / Info</p>
                  <p className="mt-1 text-lg font-semibold text-sky-100">
                    {activeReview.counts.low + activeReview.counts.info}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                  <p className="text-[11px] uppercase text-slate-400">Origins</p>
                  <p className="mt-1 text-xs text-slate-200">
                    Rule: {activeReview.counts.rule_based_count} • Static:{" "}
                    {activeReview.counts.static_analysis_count} • AI:{" "}
                    {activeReview.counts.llm_assisted_count}
                  </p>
                </div>
              </div>

              {activeReview.ai_unavailable_reason && (
                <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                  {activeReview.ai_unavailable_reason}
                </div>
              )}

              {/* B. Findings Filters */}
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-5">
                <select
                  aria-label="Filter finding severity"
                  value={severityFilter}
                  onChange={(e) => {
                    setSeverityFilter(e.target.value as "" | FindingSeverity);
                    setOffset(0);
                  }}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">All Severities</option>
                  {(["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"] as const).map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>

                <select
                  aria-label="Filter finding category"
                  value={categoryFilter}
                  onChange={(e) => {
                    setCategoryFilter(e.target.value as "" | FindingCategory);
                    setOffset(0);
                  }}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">All Categories</option>
                  {ALL_CATEGORIES.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>

                <select
                  aria-label="Filter finding source type"
                  value={sourceFilter}
                  onChange={(e) => {
                    setSourceFilter(e.target.value as "" | FindingSourceType);
                    setOffset(0);
                  }}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">All Sources</option>
                  <option value="RULE_BASED">Rule-Based</option>
                  <option value="STATIC_ANALYSIS">Static Analysis (M6)</option>
                  <option value="LLM_ASSISTED">LLM-Assisted</option>
                </select>

                <select
                  aria-label="Filter finding language"
                  value={languageFilter}
                  onChange={(e) => {
                    setLanguageFilter(e.target.value);
                    setOffset(0);
                  }}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
                >
                  <option value="">All Languages</option>
                  {languageOptions.map((lang) => (
                    <option key={lang} value={lang}>
                      {lang}
                    </option>
                  ))}
                </select>

                <input
                  type="text"
                  aria-label="Filter finding by file"
                  value={fileFilter}
                  onChange={(e) => {
                    setFileFilter(e.target.value);
                    setOffset(0);
                  }}
                  placeholder="Filter by file path..."
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder-slate-500"
                />
              </div>

              {/* C. Findings List + D. Detail / Fix Panel */}
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-xs text-slate-400">
                    <span>
                      {isLoadingFindings
                        ? "Loading findings..."
                        : findingsData
                          ? `Showing ${findingsData.items.length} of ${findingsData.total} findings`
                          : "Findings"}
                    </span>
                    {findingsData && findingsData.total > findingsData.limit && (
                      <div className="flex gap-2">
                        <button
                          type="button"
                          disabled={offset === 0}
                          onClick={() => setOffset(Math.max(0, offset - 10))}
                          className="rounded border border-slate-700 px-2 py-0.5 disabled:opacity-40"
                        >
                          Prev
                        </button>
                        <button
                          type="button"
                          disabled={offset + findingsData.limit >= findingsData.total}
                          onClick={() => setOffset(offset + 10)}
                          className="rounded border border-slate-700 px-2 py-0.5 disabled:opacity-40"
                        >
                          Next
                        </button>
                      </div>
                    )}
                  </div>

                  {findingsData?.items.map((finding) => (
                    <button
                      key={finding.finding_id}
                      type="button"
                      onClick={() => void handleSelectFinding(finding)}
                      className={`w-full rounded-lg border p-3 text-left transition ${
                        selectedFinding?.finding_id === finding.finding_id
                          ? "border-indigo-500 bg-indigo-500/10"
                          : "border-slate-800 bg-slate-950/70 hover:border-slate-700"
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-white">
                          {finding.title}
                        </span>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                              SEVERITY_BADGE[finding.severity]
                            }`}
                          >
                            {finding.severity}
                          </span>
                          <span
                            className={`rounded border px-1.5 py-0.5 text-[10px] ${
                              CONFIDENCE_BADGE[finding.confidence]
                            }`}
                          >
                            Conf: {finding.confidence}
                          </span>
                        </div>
                      </div>
                      <div className="mt-1.5 flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-400">
                        <span>
                          {finding.file_path}:{finding.start_line}-{finding.end_line}
                        </span>
                        <span>•</span>
                        <span>{finding.rule_id}</span>
                        <span>•</span>
                        <span>{finding.category}</span>
                      </div>
                    </button>
                  ))}

                  {findingsData && findingsData.items.length === 0 && !isLoadingFindings && (
                    <p className="rounded-lg border border-dashed border-slate-700 p-4 text-center text-xs text-slate-400">
                      No findings match the current filters.
                    </p>
                  )}
                </div>

                {/* Finding Detail & Fix Suggestion */}
                <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                  {isLoadingDetail ? (
                    <p className="text-xs text-slate-400">Loading finding detail...</p>
                  ) : selectedFinding ? (
                    <div className="space-y-3 text-xs">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <h3 className="text-sm font-semibold text-white">
                          {selectedFinding.title}
                        </h3>
                        <button
                          type="button"
                          onClick={() => void handleSuggestFix()}
                          disabled={isLoadingFix}
                          className="rounded border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1 font-medium text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-60"
                        >
                          {isLoadingFix ? "Generating..." : "Suggest Fix"}
                        </button>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          className={`rounded border px-2 py-0.5 text-[11px] font-semibold ${
                            SEVERITY_BADGE[selectedFinding.severity]
                          }`}
                        >
                          Severity: {selectedFinding.severity}
                        </span>
                        <span
                          className={`rounded border px-2 py-0.5 text-[11px] ${
                            CONFIDENCE_BADGE[selectedFinding.confidence]
                          }`}
                        >
                          Confidence: {selectedFinding.confidence}
                        </span>
                        <span
                          className={`rounded border px-2 py-0.5 text-[11px] ${
                            SOURCE_BADGE[selectedFinding.source_type]
                          }`}
                        >
                          {selectedFinding.source_type}
                        </span>
                        <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-300">
                          {selectedFinding.status}
                        </span>
                      </div>

                      <p className="font-mono text-slate-400">
                        {selectedFinding.file_path}:{selectedFinding.start_line}-
                        {selectedFinding.end_line} ({selectedFinding.language})
                      </p>

                      {(selectedFinding.cwe_id || selectedFinding.owasp_category) && (
                        <div className="flex flex-wrap gap-2 text-[11px]">
                          {selectedFinding.cwe_id && (
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-slate-200">
                              {selectedFinding.cwe_id}
                            </span>
                          )}
                          {selectedFinding.owasp_category && (
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-slate-200">
                              {selectedFinding.owasp_category}
                            </span>
                          )}
                        </div>
                      )}

                      <p className="leading-relaxed text-slate-200">
                        {selectedFinding.description}
                      </p>

                      {selectedFinding.reachability_notes && (
                        <div className="rounded border border-purple-500/30 bg-purple-500/10 p-2.5 text-purple-200">
                          {selectedFinding.reachability_notes}
                        </div>
                      )}

                      <div>
                        <p className="font-semibold text-slate-300">Redacted Source Evidence</p>
                        <pre className="mt-1 overflow-x-auto rounded border border-slate-800 bg-slate-900 p-2.5 font-mono text-[11px] text-slate-200">
                          {selectedFinding.evidence}
                        </pre>
                      </div>

                      <div>
                        <p className="font-semibold text-slate-300">Remediation Guidance</p>
                        <p className="mt-1 text-slate-300">
                          {selectedFinding.recommendation}
                        </p>
                      </div>

                      {fixSuggestion && (
                        <div className="mt-3 space-y-2.5 rounded-lg border border-indigo-500/30 bg-slate-900/90 p-3">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <p className="font-semibold text-indigo-200">
                              Advisory Fix Suggestion (Not Applied)
                            </p>
                            <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-[10px] text-slate-300">
                              {fixSuggestion.llm_generated
                                ? `Grounded + ${fixSuggestion.model ?? "LLM"}`
                                : "Deterministic Template"}
                            </span>
                          </div>
                          <p className="text-[11px] text-amber-300">
                            {fixSuggestion.disclaimer}
                          </p>
                          <p className="text-slate-200">
                            {fixSuggestion.suggested_correction}
                          </p>
                          <p className="text-slate-400">
                            <span className="font-semibold text-slate-300">Why it matters: </span>
                            {fixSuggestion.why_it_matters}
                          </p>
                          {fixSuggestion.after_snippet && (
                            <div>
                              <p className="font-semibold text-emerald-300">
                                Suggested After Snippet
                              </p>
                              <pre className="mt-1 overflow-x-auto rounded border border-slate-800 bg-slate-950 p-2 font-mono text-[11px] text-emerald-200">
                                {fixSuggestion.after_snippet}
                              </pre>
                            </div>
                          )}
                          {fixSuggestion.validation_steps.length > 0 && (
                            <div>
                              <p className="font-semibold text-slate-300">Validation Checklist</p>
                              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-slate-300">
                                {fixSuggestion.validation_steps.map((step, idx) => (
                                  <li key={idx}>{step}</li>
                                ))}
                              </ul>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  ) : (
                    <p className="text-xs text-slate-400">
                      Select any finding on the left to inspect redacted evidence, CWE/OWASP metadata, M6 reachability context, and advisory fix suggestions.
                    </p>
                  )}
                </div>
              </div>

              {/* Prioritization & Limitations Footnote */}
              <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-[11px] text-slate-400 space-y-1">
                <p>{activeReview.prioritization_explanation}</p>
                {activeReview.limitations.map((lim, idx) => (
                  <p key={idx}>• {lim}</p>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}

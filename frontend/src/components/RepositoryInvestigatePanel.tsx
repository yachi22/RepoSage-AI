import { FormEvent, useState } from "react";

import { investigateRepository } from "../api/client";
import type {
  CitationItem,
  InvestigateRepositoryResponse,
  InvestigationConfidence,
  InvestigationFinding,
  RepositoryMetadata,
} from "../types/api";

interface RepositoryInvestigatePanelProps {
  repository: RepositoryMetadata | null;
  languageOptions: string[];
}

const CONFIDENCE_BADGE: Record<InvestigationConfidence, string> = {
  high: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  medium: "border-indigo-500/40 bg-indigo-500/10 text-indigo-300",
  low: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  insufficient: "border-rose-500/40 bg-rose-500/10 text-rose-300",
};

function FindingCard({
  finding,
  citationsById,
}: {
  finding: InvestigationFinding;
  citationsById: Record<string, CitationItem>;
}) {
  const [expanded, setExpanded] = useState(false);

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-sm font-semibold text-white">{finding.title}</h4>
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          className="text-xs font-medium text-indigo-300 transition hover:text-indigo-200"
        >
          {expanded ? "Hide finding details" : "Expand finding"}
        </button>
      </div>

      <p className="mt-2 text-xs leading-relaxed text-slate-300">
        {finding.explanation}
      </p>

      {finding.citation_ids.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {finding.citation_ids.map((cid) => {
            const cit = citationsById[cid];
            return (
              <span
                key={cid}
                className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-300"
              >
                [{cid}] {cit ? `${cit.relative_path}:${cit.start_line}-${cit.end_line}` : ""}
              </span>
            );
          })}
        </div>
      )}

      {expanded && finding.reasoning && (
        <div className="mt-3 border-t border-slate-800 pt-2 text-xs text-slate-400">
          <span className="font-semibold text-slate-300">Reasoning: </span>
          {finding.reasoning}
        </div>
      )}
    </div>
  );
}

function InvestigationCitationRow({ citation }: { citation: CitationItem }) {
  const [expanded, setExpanded] = useState(false);

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded bg-indigo-500/20 px-2 py-0.5 font-mono font-semibold text-indigo-300">
            [{citation.citation_id}]
          </span>
          <span className="font-mono text-slate-200">
            {citation.relative_path}:{citation.start_line}-{citation.end_line}
          </span>
          {citation.symbol_name && (
            <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-slate-300">
              {citation.parent_symbol ? `${citation.parent_symbol}.` : ""}
              {citation.symbol_name}
            </span>
          )}
        </div>
        {citation.source_code && (
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            className="text-xs font-medium text-indigo-300 transition hover:text-indigo-200"
          >
            {expanded ? "Hide citation source" : "View citation source"}
          </button>
        )}
      </div>

      {expanded && citation.source_code && (
        <pre className="mt-2 max-h-60 overflow-x-auto rounded border border-slate-800 bg-slate-950 p-3 font-mono text-xs leading-relaxed text-slate-200">
          <code>{citation.source_code}</code>
        </pre>
      )}
    </div>
  );
}

export function RepositoryInvestigatePanel({
  repository,
  languageOptions,
}: RepositoryInvestigatePanelProps) {
  const [question, setQuestion] = useState("");
  const [maxIterations, setMaxIterations] = useState(2);
  const [languageFilter, setLanguageFilter] = useState("");
  const [isInvestigating, setIsInvestigating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reportsByRepo, setReportsByRepo] = useState<
    Record<string, InvestigateRepositoryResponse>
  >({});

  const activeReport = repository ? reportsByRepo[repository.repository_id] ?? null : null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!repository) {
      return;
    }

    const trimmed = question.trim();
    if (!trimmed) {
      setError("Enter an investigation question for the selected repository.");
      return;
    }

    setIsInvestigating(true);
    setError(null);
    try {
      const response = await investigateRepository(repository.repository_id, {
        question: trimmed,
        max_iterations: maxIterations,
        top_k_per_query: 5,
        language: languageFilter || null,
      });
      setReportsByRepo((prev) => ({
        ...prev,
        [repository.repository_id]: response,
      }));
    } catch (err) {
      const message =
        err instanceof Error ? err.message : "Repository investigation failed.";
      setError(message);
    } finally {
      setIsInvestigating(false);
    }
  };

  const citationsById: Record<string, CitationItem> = {};
  if (activeReport) {
    for (const cit of activeReport.citations) {
      citationsById[cit.citation_id] = cit;
    }
  }

  return (
    <section
      aria-label="Repository Investigation"
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
            Agentic Repository Investigation (LangGraph)
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Plans subquestions, runs bounded multi-step vector retrieval, evaluates
            coverage, and compiles a cited technical report.
          </p>
        </div>
      </div>

      {!repository ? (
        <p className="mt-4 text-sm text-slate-400">
          Select or ingest an indexed repository above to start an agentic investigation.
        </p>
      ) : (
        <>
          <form
            onSubmit={(e) => void handleSubmit(e)}
            className="mt-4 grid gap-3 sm:grid-cols-12"
          >
            <div className="sm:col-span-6">
              <label htmlFor="investigate-question-input" className="sr-only">
                Investigation question
              </label>
              <input
                id="investigate-question-input"
                type="text"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Investigate how authentication and request routing work in this repository."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3.5 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div className="sm:col-span-2">
              <label htmlFor="investigate-language-select" className="sr-only">
                Investigation language filter
              </label>
              <select
                id="investigate-language-select"
                value={languageFilter}
                onChange={(e) => setLanguageFilter(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">All languages</option>
                {languageOptions.map((lang) => (
                  <option key={lang} value={lang}>
                    {lang}
                  </option>
                ))}
              </select>
            </div>
            <div className="sm:col-span-2">
              <label htmlFor="investigate-depth-select" className="sr-only">
                Investigation depth
              </label>
              <select
                id="investigate-depth-select"
                value={maxIterations}
                onChange={(e) => setMaxIterations(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200 focus:border-indigo-500 focus:outline-none"
              >
                <option value={1}>Depth: 1 cycle</option>
                <option value={2}>Depth: 2 cycles</option>
                <option value={3}>Depth: 3 cycles</option>
              </select>
            </div>
            <div className="sm:col-span-2">
              <button
                type="submit"
                disabled={isInvestigating || repository.indexing_status !== "indexed"}
                className="w-full rounded-lg bg-violet-600 px-4 py-2 text-sm font-medium text-white transition hover:bg-violet-500 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isInvestigating ? "Investigating..." : "Run Investigation"}
              </button>
            </div>
          </form>

          {isInvestigating && (
            <p className="mt-3 text-xs text-indigo-300">
              Running LangGraph planner, evidence retrieval, coverage evaluation, and
              report synthesis...
            </p>
          )}

          {error && (
            <div
              role="alert"
              className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200"
            >
              {error}
            </div>
          )}

          {activeReport && (
            <div className="mt-6 space-y-5 rounded-xl border border-slate-800 bg-slate-950/60 p-5">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
                <div>
                  <p className="text-xs uppercase tracking-wider text-slate-400">
                    Investigation Objective
                  </p>
                  <h3 className="mt-0.5 text-base font-semibold text-white">
                    {activeReport.objective}
                  </h3>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span
                    className={`rounded-full border px-2.5 py-0.5 font-medium capitalize ${CONFIDENCE_BADGE[activeReport.confidence]}`}
                  >
                    Confidence: {activeReport.confidence}
                  </span>
                  <span className="rounded-full bg-slate-800 px-2.5 py-0.5 font-mono text-slate-300">
                    {activeReport.iterations} iter • {activeReport.evidence_count} chunks
                  </span>
                </div>
              </div>

              <div>
                <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Executive Summary
                </h4>
                <p className="mt-1.5 whitespace-pre-wrap text-sm leading-relaxed text-slate-200">
                  {activeReport.summary}
                </p>
              </div>

              {activeReport.findings.length > 0 && (
                <div className="space-y-2.5">
                  <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Key Findings ({activeReport.findings.length})
                  </h4>
                  {activeReport.findings.map((finding, idx) => (
                    <FindingCard
                      key={`${finding.title}-${idx}`}
                      finding={finding}
                      citationsById={citationsById}
                    />
                  ))}
                </div>
              )}

              {activeReport.technical_explanation && (
                <div>
                  <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Technical Explanation
                  </h4>
                  <p className="mt-1.5 whitespace-pre-wrap text-xs leading-relaxed text-slate-300">
                    {activeReport.technical_explanation}
                  </p>
                </div>
              )}

              {activeReport.citations.length > 0 && (
                <div className="space-y-2 border-t border-slate-800 pt-3">
                  <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Investigation Citations ({activeReport.citations.length})
                  </h4>
                  {activeReport.citations.map((citation) => (
                    <InvestigationCitationRow
                      key={citation.citation_id}
                      citation={citation}
                    />
                  ))}
                </div>
              )}

              {activeReport.unanswered_questions.length > 0 && (
                <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
                  <p className="font-semibold">Unanswered Questions</p>
                  <ul className="mt-1 list-disc space-y-1 pl-4">
                    {activeReport.unanswered_questions.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}

              {activeReport.limitations.length > 0 && (
                <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-3 text-xs text-slate-400">
                  <p className="font-semibold text-slate-300">Limitations</p>
                  <ul className="mt-1 list-disc space-y-1 pl-4">
                    {activeReport.limitations.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}

import { FormEvent, useState } from "react";

import { askRepositoryQuestion } from "../api/client";
import type {
  CitationItem,
  RepositoryChatResponse,
  RepositoryMetadata,
} from "../types/api";

interface RepositoryChatPanelProps {
  repository: RepositoryMetadata | null;
  languageOptions: string[];
}

function CitationRow({ citation }: { citation: CitationItem }) {
  const [expanded, setExpanded] = useState(false);

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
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
          {citation.language && (
            <span className="text-[11px] uppercase text-slate-400">
              {citation.language}
            </span>
          )}
        </div>

        {citation.source_code && (
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            className="text-xs font-medium text-indigo-300 transition hover:text-indigo-200"
          >
            {expanded ? "Hide source" : "View source"}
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

export function RepositoryChatPanel({
  repository,
  languageOptions,
}: RepositoryChatPanelProps) {
  const [question, setQuestion] = useState("");
  const [languageFilter, setLanguageFilter] = useState("");
  const [topK, setTopK] = useState(5);
  const [isAsking, setIsAsking] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const [historyByRepo, setHistoryByRepo] = useState<
    Record<string, RepositoryChatResponse[]>
  >({});

  const history = repository ? (historyByRepo[repository.repository_id] ?? []) : [];

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!repository) {
      return;
    }

    const trimmed = question.trim();
    if (!trimmed) {
      setChatError("Enter a question about the selected repository.");
      return;
    }

    setIsAsking(true);
    setChatError(null);
    try {
      const response = await askRepositoryQuestion(repository.repository_id, {
        question: trimmed,
        top_k: topK,
        language: languageFilter || null,
      });
      setHistoryByRepo((prev) => ({
        ...prev,
        [repository.repository_id]: [
          response,
          ...(prev[repository.repository_id] ?? []),
        ],
      }));
      setQuestion("");
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "Failed to generate grounded answer.";
      setChatError(message);
    } finally {
      setIsAsking(false);
    }
  };

  const clearHistory = () => {
    if (!repository) {
      return;
    }
    setHistoryByRepo((prev) => ({
      ...prev,
      [repository.repository_id]: [],
    }));
  };

  return (
    <section
      aria-label="Repository Q&A"
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
            Repository Q&amp;A (Grounded RAG)
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Ask questions answered strictly from retrieved code chunks with validated
            file-and-line citations.
          </p>
        </div>
        {history.length > 0 && (
          <button
            type="button"
            onClick={clearHistory}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-300 transition hover:border-slate-500 hover:text-white"
          >
            Clear session
          </button>
        )}
      </div>

      {!repository ? (
        <p className="mt-4 text-sm text-slate-400">
          Select or ingest an indexed repository above to ask questions.
        </p>
      ) : (
        <>
          <form
            onSubmit={(e) => void handleSubmit(e)}
            className="mt-4 grid gap-3 sm:grid-cols-12"
          >
            <div className="sm:col-span-7">
              <label htmlFor="rag-question-input" className="sr-only">
                Repository question
              </label>
              <input
                id="rag-question-input"
                type="text"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="How does this repository handle authentication or routing?"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3.5 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div className="sm:col-span-2">
              <label htmlFor="rag-language-select" className="sr-only">
                Q&amp;A language filter
              </label>
              <select
                id="rag-language-select"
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
            <div className="sm:col-span-1">
              <label htmlFor="rag-topk-select" className="sr-only">
                Context chunks limit
              </label>
              <select
                id="rag-topk-select"
                value={topK}
                onChange={(e) => setTopK(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-2 text-sm text-slate-200 focus:border-indigo-500 focus:outline-none"
              >
                {[3, 5, 8, 10].map((k) => (
                  <option key={k} value={k}>
                    Top {k}
                  </option>
                ))}
              </select>
            </div>
            <div className="sm:col-span-2">
              <button
                type="submit"
                disabled={isAsking || repository.indexing_status !== "indexed"}
                className="w-full rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isAsking ? "Asking..." : "Ask AI"}
              </button>
            </div>
          </form>

          {repository.indexing_status !== "indexed" && (
            <p className="mt-3 text-xs text-amber-300">
              Repository indexing status is{" "}
              <span className="font-mono">{repository.indexing_status}</span>. Q&amp;A
              becomes available once indexing completes.
            </p>
          )}

          {chatError && (
            <div
              role="alert"
              className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200"
            >
              {chatError}
            </div>
          )}

          {history.length > 0 && (
            <div className="mt-6 space-y-5">
              {history.map((turn, index) => (
                <article
                  key={`${turn.repository_id}-${index}-${turn.question}`}
                  className="rounded-xl border border-slate-800 bg-slate-950/60 p-5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
                    <p className="text-sm font-semibold text-white">{turn.question}</p>
                    <div className="flex flex-wrap items-center gap-2 text-[11px]">
                      {turn.insufficient_context && (
                        <span className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-0.5 font-medium text-amber-300">
                          Insufficient context
                        </span>
                      )}
                      <span className="rounded-full bg-slate-800 px-2.5 py-0.5 font-mono text-slate-300">
                        {turn.retrieved_chunks} chunks • {turn.model}
                      </span>
                    </div>
                  </div>

                  <div className="mt-3 whitespace-pre-wrap text-sm leading-relaxed text-slate-200">
                    {turn.answer}
                  </div>

                  {turn.citations.length > 0 && (
                    <div className="mt-4 space-y-2 border-t border-slate-800 pt-3">
                      <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                        Validated Citations ({turn.citations.length})
                      </p>
                      {turn.citations.map((citation) => (
                        <CitationRow key={citation.citation_id} citation={citation} />
                      ))}
                    </div>
                  )}
                </article>
              ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}

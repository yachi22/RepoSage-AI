import type { SearchResultItem } from "../types/api";

interface SearchResultCardProps {
  result: SearchResultItem;
}

export function SearchResultCard({ result }: SearchResultCardProps) {
  return (
    <article className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-md border border-indigo-500/30 bg-indigo-500/10 px-2 py-0.5 text-xs font-semibold uppercase tracking-wide text-indigo-300">
            {result.language}
          </span>
          <span className="rounded-md bg-slate-800 px-2 py-0.5 text-xs font-medium text-slate-300">
            {result.symbol_type}
          </span>
          <h3 className="font-mono text-sm font-semibold text-white">
            {result.parent_symbol ? `${result.parent_symbol}.` : ""}
            {result.symbol_name}
          </h3>
        </div>

        <span
          className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 font-mono text-xs text-emerald-300"
          title="Cosine similarity (1 - cosine_distance)"
        >
          similarity: {result.similarity_score.toFixed(3)}
        </span>
      </div>

      <p className="mt-2 font-mono text-xs text-slate-400">
        {result.relative_path}:{result.start_line}-{result.end_line}
      </p>

      <pre className="mt-3 max-h-72 overflow-x-auto rounded-lg border border-slate-800 bg-slate-950 p-4 font-mono text-xs leading-relaxed text-slate-200">
        <code>{result.source_code}</code>
      </pre>
    </article>
  );
}

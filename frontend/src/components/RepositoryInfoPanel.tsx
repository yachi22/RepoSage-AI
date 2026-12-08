import type { RepositoryMetadata } from "../types/api";

interface RepositoryInfoPanelProps {
  repository: RepositoryMetadata;
  onReindex: () => void;
  isReindexing: boolean;
}

const INDEXING_BADGE: Record<
  RepositoryMetadata["indexing_status"],
  string
> = {
  pending: "border-slate-700 bg-slate-800 text-slate-300",
  indexing: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  indexed: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  failed: "border-rose-500/40 bg-rose-500/10 text-rose-300",
};

export function RepositoryInfoPanel({
  repository,
  onReindex,
  isReindexing,
}: RepositoryInfoPanelProps) {
  const languages = Object.entries(repository.language_distribution);

  return (
    <section
      aria-label="Repository Information"
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-6"
    >
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wider text-indigo-400">
            Active Repository
          </p>
          <h2 className="mt-1 text-xl font-semibold text-white">
            {repository.owner}/{repository.repository_name}
          </h2>
          <a
            href={repository.repository_url}
            target="_blank"
            rel="noreferrer"
            className="mt-1 inline-block text-xs text-slate-400 underline-offset-2 hover:text-indigo-300 hover:underline"
          >
            {repository.repository_url}
          </a>
        </div>

        <div className="flex items-center gap-2">
          <span
            className={`rounded-full border px-3 py-1 text-xs font-medium capitalize ${INDEXING_BADGE[repository.indexing_status]}`}
          >
            Index: {repository.indexing_status}
          </span>
          <button
            type="button"
            onClick={onReindex}
            disabled={isReindexing || repository.indexing_status === "indexing"}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-indigo-500 hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isReindexing ? "Re-indexing..." : "Re-index"}
          </button>
        </div>
      </div>

      <dl className="mt-5 grid grid-cols-2 gap-4 border-t border-slate-800 pt-4 text-xs sm:grid-cols-4">
        <div>
          <dt className="text-slate-400">Branch</dt>
          <dd className="mt-1 font-mono text-slate-100">
            {repository.default_branch ?? "unknown"}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400">Commit SHA</dt>
          <dd className="mt-1 font-mono text-slate-100">
            {repository.commit_sha ? repository.commit_sha.slice(0, 8) : "n/a"}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400">Scanned / Supported</dt>
          <dd className="mt-1 font-mono text-slate-100">
            {repository.total_scanned_files} / {repository.supported_source_files}
          </dd>
        </div>
        <div>
          <dt className="text-slate-400">Indexed Chunks</dt>
          <dd className="mt-1 font-mono text-emerald-300">
            {repository.indexed_chunks_count} / {repository.total_extracted_symbols}
          </dd>
        </div>
      </dl>

      {repository.embedding_model && (
        <p className="mt-3 text-xs text-slate-400">
          Embedding Model:{" "}
          <span className="font-mono text-slate-200">{repository.embedding_model}</span>
          {repository.embedding_dimension ? ` (${repository.embedding_dimension}d)` : ""}
        </p>
      )}

      {repository.indexing_error && (
        <div className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-200">
          Indexing error: {repository.indexing_error}
        </div>
      )}

      {languages.length > 0 && (
        <div className="mt-4 flex flex-wrap gap-2">
          {languages.map(([lang, count]) => (
            <span
              key={lang}
              className="rounded-md border border-slate-800 bg-slate-950 px-2.5 py-1 text-xs text-slate-300"
            >
              <span className="font-medium text-indigo-300">{lang}</span>{" "}
              <span className="font-mono text-slate-400">({count})</span>
            </span>
          ))}
        </div>
      )}
    </section>
  );
}

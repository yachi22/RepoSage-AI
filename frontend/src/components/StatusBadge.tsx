import type { ConnectionState } from "../types/api";

interface StatusBadgeProps {
  state: ConnectionState;
}

const BADGE_STYLES: Record<ConnectionState, { dot: string; label: string; pill: string }> = {
  loading: {
    dot: "bg-amber-400 animate-pulse",
    label: "Checking Backend",
    pill: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  },
  connected: {
    dot: "bg-emerald-400",
    label: "Backend Connected",
    pill: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  },
  error: {
    dot: "bg-rose-400",
    label: "Backend Unreachable",
    pill: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  },
};

export function StatusBadge({ state }: StatusBadgeProps) {
  const style = BADGE_STYLES[state];

  return (
    <span
      className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium ${style.pill}`}
    >
      <span className={`h-2 w-2 rounded-full ${style.dot}`} aria-hidden="true" />
      {style.label}
    </span>
  );
}

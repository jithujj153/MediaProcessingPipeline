import type { QueueDepthsResponse } from "../types";

interface Props {
  snapshot: QueueDepthsResponse | null;
}

function Card({ label, value, accent }: { label: string; value: number | string; accent?: string }) {
  return (
    <div className="flex-1 rounded-lg border border-slate-700 bg-slate-900/60 p-3">
      <div className="text-xs uppercase tracking-wide text-slate-400">{label}</div>
      <div className={`mt-1 text-2xl font-semibold ${accent ?? "text-slate-100"}`}>{value}</div>
    </div>
  );
}

export function StatsCards({ snapshot }: Props) {
  return (
    <div className="flex flex-wrap gap-3">
      <Card label="In flight" value={snapshot?.inflight_count ?? "-"} accent="text-indigo-300" />
      <Card label="Delayed (backoff)" value={snapshot?.delayed_count ?? "-"} accent="text-amber-300" />
      <Card label="Dead-lettered" value={snapshot?.dlq_length ?? "-"} accent="text-rose-400" />
      <Card
        label="Live workers"
        value={snapshot ? Object.keys(snapshot.live_workers).length : "-"}
        accent="text-emerald-300"
      />
    </div>
  );
}

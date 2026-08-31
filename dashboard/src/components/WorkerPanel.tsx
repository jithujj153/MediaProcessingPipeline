import type { QueueDepthsResponse } from "../types";

interface Props {
  snapshot: QueueDepthsResponse | null;
  nowMs: number;
}

/** Worker liveness comes from `queue/keys.py`'s `worker:{id}` heartbeat
 * keys (touched every claim-loop iteration in worker/child.py), not from
 * any OS-level process inspection — the dashboard and worker pool are
 * separate containers that can't see each other's process tables, so
 * Redis is the only shared source of truth for "which workers are alive
 * right now". */
export function WorkerPanel({ snapshot, nowMs }: Props) {
  const workers = snapshot ? Object.entries(snapshot.live_workers) : [];

  return (
    <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
      <h2 className="mb-2 text-sm font-semibold text-slate-300">Worker pool</h2>
      {workers.length === 0 ? (
        <p className="text-sm text-slate-500">No live workers reporting a heartbeat.</p>
      ) : (
        <ul className="space-y-1">
          {workers
            .sort((a, b) => a[0].localeCompare(b[0]))
            .map(([workerId, lastSeenMs]) => {
              const ageSeconds = Math.max(0, (nowMs - lastSeenMs) / 1000);
              const stale = ageSeconds > 8;
              return (
                <li key={workerId} className="flex items-center justify-between text-sm">
                  <span className="font-mono text-slate-200">{workerId}</span>
                  <span className={stale ? "text-rose-400" : "text-emerald-300"}>
                    last seen {ageSeconds.toFixed(1)}s ago
                  </span>
                </li>
              );
            })}
        </ul>
      )}
    </div>
  );
}

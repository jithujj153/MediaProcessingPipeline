import type { RecentJobOut } from "../types";

interface Props {
  jobs: RecentJobOut[];
}

const STATUS_COLORS: Record<string, string> = {
  queued: "text-slate-300",
  pending_enqueue: "text-slate-500",
  processing: "text-indigo-300",
  retry_scheduled: "text-amber-300",
  completed: "text-emerald-300",
  failed: "text-rose-400",
};

const TIER_COLORS: Record<string, string> = {
  critical: "bg-rose-500/20 text-rose-300",
  standard: "bg-indigo-500/20 text-indigo-300",
  bulk: "bg-slate-500/20 text-slate-300",
};

export function JobTable({ jobs }: Props) {
  return (
    <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
      <h2 className="mb-2 text-sm font-semibold text-slate-300">Recent jobs</h2>
      <div className="max-h-80 overflow-auto">
        <table className="w-full text-left text-sm">
          <thead className="text-xs uppercase text-slate-500">
            <tr>
              <th className="py-1 pr-2">Job</th>
              <th className="py-1 pr-2">Tier</th>
              <th className="py-1 pr-2">Type</th>
              <th className="py-1 pr-2">Status</th>
              <th className="py-1 pr-2">Attempt</th>
              <th className="py-1 pr-2">Updated</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((j) => (
              <tr key={j.job_id} className="border-t border-slate-800">
                <td className="py-1 pr-2 font-mono text-xs text-slate-400" title={j.job_id}>
                  {j.job_id.slice(0, 18)}…
                </td>
                <td className="py-1 pr-2">
                  <span className={`rounded px-1.5 py-0.5 text-xs ${TIER_COLORS[j.tier] ?? ""}`}>{j.tier}</span>
                </td>
                <td className="py-1 pr-2 text-slate-300">{j.job_type}</td>
                <td className={`py-1 pr-2 font-medium ${STATUS_COLORS[j.status] ?? "text-slate-300"}`}>
                  {j.status}
                </td>
                <td className="py-1 pr-2 text-slate-400">{j.attempt_count}</td>
                <td className="py-1 pr-2 text-xs text-slate-500">{new Date(j.updated_at).toLocaleTimeString()}</td>
              </tr>
            ))}
            {jobs.length === 0 && (
              <tr>
                <td colSpan={6} className="py-3 text-center text-slate-500">
                  No jobs yet — upload something.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

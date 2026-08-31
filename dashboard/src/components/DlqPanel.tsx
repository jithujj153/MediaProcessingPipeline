import { useState } from "react";
import { api } from "../api";
import type { DlqEntryResponse } from "../types";

interface Props {
  apiKey: string;
  entries: DlqEntryResponse[];
  onReplayed: () => void;
}

export function DlqPanel({ apiKey, entries, onReplayed }: Props) {
  const [busy, setBusy] = useState<string | null>(null);

  async function replay(jobId: string) {
    setBusy(jobId);
    try {
      await api.dlqReplay(apiKey, jobId);
      onReplayed();
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
      <h2 className="mb-2 text-sm font-semibold text-slate-300">
        Dead-letter queue <span className="text-slate-500">({entries.length})</span>
      </h2>
      {entries.length === 0 ? (
        <p className="text-sm text-slate-500">Nothing dead-lettered right now.</p>
      ) : (
        <ul className="max-h-64 space-y-2 overflow-auto">
          {entries.map((e) => (
            <li key={e.job_id} className="rounded border border-slate-800 p-2 text-sm">
              <div className="flex items-center justify-between">
                <span className="font-mono text-xs text-slate-400" title={e.job_id}>
                  {e.job_id.slice(0, 22)}…
                </span>
                <button
                  onClick={() => void replay(e.job_id)}
                  disabled={busy === e.job_id}
                  className="rounded bg-indigo-600 px-2 py-0.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
                >
                  {busy === e.job_id ? "replaying…" : "replay"}
                </button>
              </div>
              <p className="mt-1 truncate text-xs text-rose-400" title={e.last_error}>
                {e.last_error || "(no error recorded)"}
              </p>
              <p className="text-xs text-slate-500">
                {e.tier} · {e.job_type} · attempt {e.attempt}/{e.max_attempts}
              </p>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

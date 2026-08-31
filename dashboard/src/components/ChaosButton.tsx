import { useState } from "react";
import { api, ApiError } from "../api";

interface Props {
  apiKey: string;
  onTriggered: () => void;
}

/** Hits `POST /chaos/simulate-worker-crash` — see chaos.py's docstring for
 * exactly what this does and doesn't do: it can't reach across containers
 * to SIGKILL a real worker process, so it forces an in-flight job's
 * deadline into the past and reaps it, exercising the identical recovery
 * code path a real crash would. */
export function ChaosButton({ apiKey, onTriggered }: Props) {
  const [result, setResult] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function trigger() {
    setBusy(true);
    setResult(null);
    try {
      const res = await api.simulateWorkerCrash(apiKey);
      setResult(
        res.job_id
          ? `Simulated crash on ${res.job_id.slice(0, 18)}… → reaper outcome: "${res.reap_outcome}"`
          : "Nothing in flight to simulate a crash on right now — upload something first.",
      );
      onTriggered();
    } catch (err) {
      setResult(err instanceof ApiError ? err.message : "failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rounded-lg border border-rose-800/60 bg-rose-950/30 p-3">
      <h2 className="mb-1 text-sm font-semibold text-rose-300">Chaos</h2>
      <p className="mb-2 text-xs text-slate-400">
        Force-expire an in-flight job's visibility deadline and watch the reaper recover it.
      </p>
      <button
        onClick={() => void trigger()}
        disabled={busy}
        className="rounded bg-rose-600 px-3 py-1 text-sm font-medium text-white hover:bg-rose-500 disabled:opacity-50"
      >
        {busy ? "simulating…" : "Simulate a worker crash"}
      </button>
      {result && <p className="mt-2 text-xs text-slate-300">{result}</p>}
    </div>
  );
}

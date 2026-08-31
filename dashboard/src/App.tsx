import { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "./api";
import { ChaosButton } from "./components/ChaosButton";
import { ConnectBar } from "./components/ConnectBar";
import { DlqPanel } from "./components/DlqPanel";
import { JobTable } from "./components/JobTable";
import { QueueDepthChart } from "./components/QueueDepthChart";
import { StatsCards } from "./components/StatsCards";
import { UploadPanel } from "./components/UploadPanel";
import { WorkerPanel } from "./components/WorkerPanel";
import type { DlqEntryResponse, QueueDepthsResponse, QueueSnapshotPoint, RecentJobOut } from "./types";

const POLL_INTERVAL_MS = 1500;
const HISTORY_LENGTH = 40;

// Native `EventSource` can't send custom headers, so it can't carry the
// `X-API-Key` this API requires — the SSE endpoint (`/stream/stats`) is
// still there and fully functional for any client that *can* set headers
// (curl, a server-side aggregator, `httpx`), but the browser dashboard
// gets an equivalent live feed more simply by polling the same
// `/admin/snapshot` the SSE stream itself reads from, on the same cadence.
function useLivePolling(apiKey: string) {
  const [snapshot, setSnapshot] = useState<QueueDepthsResponse | null>(null);
  const [history, setHistory] = useState<QueueSnapshotPoint[]>([]);
  const [jobs, setJobs] = useState<RecentJobOut[]>([]);
  const [dlq, setDlq] = useState<DlqEntryResponse[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [nowMs, setNowMs] = useState(Date.now());
  const [refreshToken, setRefreshToken] = useState(0);

  const refresh = useCallback(() => setRefreshToken((t) => t + 1), []);

  useEffect(() => {
    if (!apiKey) return;
    let cancelled = false;

    async function tick() {
      try {
        const [snap, recentJobs, dlqEntries] = await Promise.all([
          api.snapshot(apiKey),
          api.recentJobs(apiKey),
          api.dlqList(apiKey),
        ]);
        if (cancelled) return;
        setSnapshot(snap);
        setJobs(recentJobs);
        setDlq(dlqEntries);
        setError(null);
        setNowMs(Date.now());
        setHistory((prev) => {
          const point: QueueSnapshotPoint = {
            time: new Date().toLocaleTimeString(),
            critical: snap.queue_depths.critical ?? 0,
            standard: snap.queue_depths.standard ?? 0,
            bulk: snap.queue_depths.bulk ?? 0,
          };
          return [...prev, point].slice(-HISTORY_LENGTH);
        });
      } catch (err) {
        if (!cancelled) setError(err instanceof ApiError ? err.message : "connection failed");
      }
    }

    void tick();
    const id = setInterval(tick, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [apiKey, refreshToken]);

  return { snapshot, history, jobs, dlq, error, nowMs, refresh };
}

export default function App() {
  const [apiKey, setApiKey] = useState("demo-premium-key");
  const { snapshot, history, jobs, dlq, error, nowMs, refresh } = useLivePolling(apiKey);

  return (
    <div className="min-h-screen bg-slate-950 p-4 text-slate-100 lg:p-6">
      <header className="mb-4">
        <h1 className="text-xl font-bold text-white">mediaq</h1>
        <p className="text-sm text-slate-400">
          Live view of the priority job queue — Redis-backed, crash-recoverable, fenced against double-processing.
        </p>
      </header>

      <div className="mb-4">
        <ConnectBar apiKey={apiKey} onApiKeyChange={setApiKey} connected={!error && snapshot !== null} error={error} />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <QueueDepthChart data={history} />
          <StatsCards snapshot={snapshot} />
          <JobTable jobs={jobs} />
        </div>
        <div className="space-y-4">
          <UploadPanel apiKey={apiKey} onUploaded={refresh} />
          <WorkerPanel snapshot={snapshot} nowMs={nowMs} />
          <ChaosButton apiKey={apiKey} onTriggered={refresh} />
          <DlqPanel apiKey={apiKey} entries={dlq} onReplayed={refresh} />
        </div>
      </div>
    </div>
  );
}

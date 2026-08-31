interface Props {
  apiKey: string;
  onApiKeyChange: (key: string) => void;
  connected: boolean;
  error: string | null;
}

const DEMO_KEYS = [
  { label: "demo-free-key (standard)", value: "demo-free-key" },
  { label: "demo-premium-key (critical)", value: "demo-premium-key" },
];

export function ConnectBar({ apiKey, onApiKeyChange, connected, error }: Props) {
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-slate-700 bg-slate-900/60 p-3">
      <span className="text-sm font-medium text-slate-300">API key</span>
      <input
        className="min-w-[220px] flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-sm text-slate-100 outline-none focus:border-indigo-500"
        value={apiKey}
        onChange={(e) => onApiKeyChange(e.target.value)}
        placeholder="paste an API key, e.g. demo-premium-key"
      />
      <div className="flex gap-1">
        {DEMO_KEYS.map((k) => (
          <button
            key={k.value}
            onClick={() => onApiKeyChange(k.value)}
            className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800"
          >
            {k.label}
          </button>
        ))}
      </div>
      <span
        className={`h-2 w-2 rounded-full ${connected ? "bg-emerald-400" : "bg-rose-500"}`}
        title={connected ? "connected" : "disconnected"}
      />
      {error && <span className="text-xs text-rose-400">{error}</span>}
    </div>
  );
}

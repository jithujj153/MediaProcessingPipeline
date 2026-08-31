import { Area, AreaChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { QueueSnapshotPoint } from "../types";

interface Props {
  data: QueueSnapshotPoint[];
}

/** A rolling window of queue-depth-per-tier snapshots, the single visual
 * that most directly proves the priority story: watch `critical` drain
 * fast while `bulk` only moves once the higher tiers are empty. */
export function QueueDepthChart({ data }: Props) {
  return (
    <div className="h-64 w-full rounded-lg border border-slate-700 bg-slate-900/60 p-3">
      <h2 className="mb-2 text-sm font-semibold text-slate-300">Queue depth by tier</h2>
      <ResponsiveContainer width="100%" height="85%">
        <AreaChart data={data} margin={{ top: 4, right: 12, left: -20, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
          <XAxis dataKey="time" tick={{ fontSize: 10, fill: "#94a3b8" }} minTickGap={40} />
          <YAxis tick={{ fontSize: 10, fill: "#94a3b8" }} allowDecimals={false} />
          <Tooltip
            contentStyle={{ background: "#0f172a", border: "1px solid #334155", fontSize: 12 }}
            labelStyle={{ color: "#94a3b8" }}
          />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <Area type="monotone" dataKey="critical" stackId="1" stroke="#f43f5e" fill="#f43f5e55" name="critical" />
          <Area type="monotone" dataKey="standard" stackId="1" stroke="#6366f1" fill="#6366f155" name="standard" />
          <Area type="monotone" dataKey="bulk" stackId="1" stroke="#64748b" fill="#64748b55" name="bulk" />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

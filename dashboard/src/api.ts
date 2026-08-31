/**
 * Thin fetch wrapper around the API. Every request carries the API key the
 * user pasted into the "connect" box (see App.tsx) — this dashboard is a
 * plain client of the same HTTP surface any other caller would use, not a
 * privileged internal component, which is exactly the point: it proves the
 * auth story works, rather than routing around it.
 */
import type {
  ChaosSimulateCrashResponse,
  DlqEntryResponse,
  JobStatusResponse,
  PresignUploadResponse,
  QueueDepthsResponse,
  RecentJobOut,
} from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, apiKey: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      ...(init.headers ?? {}),
      "X-API-Key": apiKey,
    },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new ApiError(res.status, body.detail ?? res.statusText);
  }
  return res.json() as Promise<T>;
}

export const api = {
  snapshot: (apiKey: string) => request<QueueDepthsResponse>("/admin/snapshot", apiKey),

  recentJobs: (apiKey: string, limit = 30) =>
    request<RecentJobOut[]>(`/admin/jobs?limit=${limit}`, apiKey),

  jobStatus: (apiKey: string, jobId: string) =>
    request<JobStatusResponse>(`/jobs/${jobId}`, apiKey),

  dlqList: (apiKey: string, limit = 50) => request<DlqEntryResponse[]>(`/admin/dlq?limit=${limit}`, apiKey),

  dlqReplay: (apiKey: string, jobId: string) =>
    request<{ job_id: string; outcome: string }>(`/admin/dlq/${jobId}/replay`, apiKey, {
      method: "POST",
    }),

  presignUpload: (apiKey: string, filename: string, contentType: string, jobType: string) =>
    request<PresignUploadResponse>("/uploads/presign", apiKey, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename, content_type: contentType, job_type: jobType }),
    }),

  proxyUpload: async (apiKey: string, file: File, jobType: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("job_type", jobType);
    return request<PresignUploadResponse>("/uploads/proxy", apiKey, {
      method: "POST",
      body: form,
    });
  },

  simulateWorkerCrash: (apiKey: string) =>
    request<ChaosSimulateCrashResponse>("/chaos/simulate-worker-crash", apiKey, { method: "POST" }),
};

export async function putToPresignedUrl(url: string, file: File): Promise<void> {
  const res = await fetch(url, {
    method: "PUT",
    headers: { "Content-Type": file.type || "application/octet-stream" },
    body: file,
  });
  if (!res.ok) {
    throw new ApiError(res.status, `presigned PUT failed: ${res.statusText}`);
  }
}

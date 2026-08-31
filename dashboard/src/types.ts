export type Tier = "critical" | "standard" | "bulk";
export type JobType = "thumbnail" | "resize" | "transcode";

export interface QueueDepthsResponse {
  queue_depths: Record<Tier, number>;
  inflight_count: number;
  delayed_count: number;
  dlq_length: number;
  live_workers: Record<string, number>;
}

export interface MediaFileOut {
  variant: string;
  url: string;
  content_type: string;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
}

export interface JobStatusResponse {
  job_id: string;
  status: string;
  tier: string;
  job_type: string;
  attempt: number;
  max_attempts: number;
  last_error: string | null;
  created_at: string | null;
  updated_at: string | null;
  media_files: MediaFileOut[];
}

export interface RecentJobOut {
  job_id: string;
  status: string;
  tier: string;
  job_type: string;
  attempt_count: number;
  created_at: string;
  updated_at: string;
}

export interface DlqEntryResponse {
  job_id: string;
  job_type: string;
  tier: string;
  attempt: number;
  max_attempts: number;
  last_error: string;
  trace_id: string;
}

export interface PresignUploadResponse {
  job_id: string;
  upload_url: string;
  storage_key: string;
  tier: Tier;
  expires_in_seconds: number;
}

export interface ChaosSimulateCrashResponse {
  job_id: string | null;
  reap_outcome: string | null;
}

export interface QueueSnapshotPoint {
  time: string;
  critical: number;
  standard: number;
  bulk: number;
}

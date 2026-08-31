import { useCallback, useRef, useState } from "react";
import { api, putToPresignedUrl } from "../api";
import type { JobType } from "../types";

interface Props {
  apiKey: string;
  onUploaded: () => void;
}

/** Drag-drop -> presigned PUT straight to MinIO, mirroring exactly what a
 * real client should do (see api/routes/uploads.py's docstring): the file
 * bytes never pass through this dashboard's own backend, only the small
 * JSON request that creates the job and gets a presigned URL back. */
export function UploadPanel({ apiKey, onUploaded }: Props) {
  const [jobType, setJobType] = useState<JobType>("thumbnail");
  const [status, setStatus] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  const upload = useCallback(
    async (file: File) => {
      setStatus(`uploading ${file.name}…`);
      try {
        const presigned = await api.presignUpload(apiKey, file.name, file.type || "image/jpeg", jobType);
        await putToPresignedUrl(presigned.upload_url, file);
        setStatus(`queued ${presigned.job_id.slice(0, 18)}… at tier "${presigned.tier}"`);
        onUploaded();
      } catch (err) {
        setStatus(err instanceof Error ? `failed: ${err.message}` : "failed");
      }
    },
    [apiKey, jobType, onUploaded],
  );

  return (
    <div className="rounded-lg border border-slate-700 bg-slate-900/60 p-3">
      <h2 className="mb-2 text-sm font-semibold text-slate-300">Upload</h2>
      <div className="mb-2 flex items-center gap-2 text-xs">
        <label className="text-slate-400">Job type</label>
        <select
          className="rounded border border-slate-700 bg-slate-950 px-1 py-0.5 text-slate-200"
          value={jobType}
          onChange={(e) => setJobType(e.target.value as JobType)}
        >
          <option value="thumbnail">thumbnail</option>
          <option value="resize">resize</option>
        </select>
      </div>
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          const file = e.dataTransfer.files[0];
          if (file) void upload(file);
        }}
        onClick={() => inputRef.current?.click()}
        className={`flex h-28 cursor-pointer items-center justify-center rounded border-2 border-dashed text-sm transition-colors ${
          dragOver ? "border-indigo-400 bg-indigo-500/10 text-indigo-200" : "border-slate-700 text-slate-500"
        }`}
      >
        Drag an image here, or click to choose one
      </div>
      <input
        ref={inputRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) void upload(file);
          e.target.value = "";
        }}
      />
      {status && <p className="mt-2 text-xs text-slate-400">{status}</p>}
    </div>
  );
}

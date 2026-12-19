import { useState } from "react";
import type { Job } from "../lib/api";
import { converter, sendToConverter } from "../lib/converter";
import { navigate } from "../lib/router";

const STATUS_STYLE: Record<Job["status"], string> = {
  queued: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300",
  processing: "bg-blue-50 text-blue-700 dark:bg-blue-950/60 dark:text-blue-300",
  done: "bg-green-50 text-green-700 dark:bg-green-950/60 dark:text-green-300",
  error: "bg-red-50 text-red-700 dark:bg-red-950/60 dark:text-red-300",
  expired: "bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400",
};

/** Hand a finished download to the Convert tab (the converter copies it to ~/Downloads). */
function ConvertButton({ url }: { url: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function go() {
    setBusy(true);
    setError(null);
    try {
      const { files } = await converter.importDownload(url);
      sendToConverter({ files });
      navigate("/convert");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button
        type="button"
        onClick={go}
        disabled={busy}
        className="rounded-md border border-zinc-300 px-3 py-1.5 text-sm font-semibold hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:hover:bg-zinc-800"
      >
        {busy ? "Importing…" : "Convert"}
      </button>
      {error && <p className="basis-full text-sm text-red-600 dark:text-red-400">{error}</p>}
    </>
  );
}

function JobCard({ job }: { job: Job }) {
  const active = job.status === "queued" || job.status === "processing";
  return (
    <li className="space-y-2 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium" title={job.filename ?? job.url}>
            {job.filename ?? job.url}
          </div>
          {job.filename && <div className="truncate text-xs text-zinc-500">{job.url}</div>}
        </div>
        <div className="flex flex-none gap-1.5">
          <span className="rounded bg-zinc-100 px-1.5 py-0.5 text-xs font-medium uppercase text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
            {job.mode === "audio" ? "MP3" : "MP4"}
          </span>
          <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${STATUS_STYLE[job.status]}`}>
            {job.status}
          </span>
        </div>
      </div>

      {active && (
        <div>
          <div className="h-2 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-800">
            <div
              className="h-full rounded-full bg-blue-600 transition-[width] duration-300"
              style={{ width: `${job.progress}%` }}
            />
          </div>
          <div className="mt-1 text-xs text-zinc-500">
            {job.status === "queued" ? "Waiting for a worker…" : `${job.stage ?? "Processing"}… ${Math.round(job.progress)}%`}
          </div>
        </div>
      )}

      {job.status === "error" && <p className="text-sm text-red-600 dark:text-red-400">{job.error}</p>}

      {job.status === "done" && job.download_url && (
        <div className="flex flex-wrap items-center gap-2">
          <a
            href={job.download_url}
            className="inline-block rounded-md bg-green-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-green-700"
          >
            Download
          </a>
          <ConvertButton url={job.download_url} />
        </div>
      )}

      {job.status === "expired" && (
        <p className="text-sm text-zinc-500">The file was cleared after a day. Process the link again.</p>
      )}
    </li>
  );
}

export default function JobList({ jobs }: { jobs: Job[] }) {
  if (jobs.length === 0) {
    return <p className="text-sm text-zinc-500">No downloads yet.</p>;
  }
  return (
    <ul className="space-y-3">
      {jobs.map((job) => (
        <JobCard key={job.id} job={job} />
      ))}
    </ul>
  );
}

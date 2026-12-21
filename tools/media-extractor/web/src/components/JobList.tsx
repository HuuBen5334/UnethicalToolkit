import { useState } from "react";
import type { Job } from "../lib/api";
import { converter, sendToConverter } from "../lib/converter";
import { navigate } from "../lib/router";
import { Meter } from "./convert/ui";

/** Short host name for a link, for the row's second line. */
function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

/** Hand a finished download to the Convert tab (the converter copies it to ~/Downloads). */
function ConvertButton({ url, name, onError }: { url: string; name: string; onError: (m: string | null) => void }) {
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true);
    onError(null);
    try {
      const { files } = await converter.importDownload(url);
      sendToConverter({ files });
      navigate("/convert");
    } catch (e) {
      onError(`Couldn't open it in Convert: ${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }
  return (
    <button type="button" onClick={go} disabled={busy} className="btn-quiet" aria-label={`Convert ${name}`}>
      {busy ? "Opening…" : "Convert…"}
    </button>
  );
}

function statusText(job: Job): string {
  switch (job.status) {
    case "queued":
      return "Waiting";
    case "processing":
      return `${job.stage ?? "Downloading"} · ${Math.round(job.progress)}%`;
    case "done":
      return "Ready";
    case "error":
      return "Failed";
    case "expired":
      return "Cleared";
  }
}

function JobRow({ job }: { job: Job }) {
  const [convertError, setConvertError] = useState<string | null>(null);
  const active = job.status === "queued" || job.status === "processing";
  const name = job.filename ?? job.url;
  const message =
    job.status === "error"
      ? job.error
      : job.status === "expired"
        ? "Cleared after a day. Add the link again to get it back."
        : convertError;

  return (
    <li className="flex flex-col gap-1.5 py-3">
      <div className="flex items-center gap-3">
        <div className="min-w-0 flex-1">
          <div className="truncate font-semibold" title={name}>
            {name}
          </div>
          <div className="truncate text-s text-ink-3" title={job.url}>
            {job.mode === "audio" ? "MP3" : "MP4"} · {host(job.url)}
          </div>
        </div>
        {job.status === "done" && job.download_url ? (
          <div className="flex flex-none items-center gap-1">
            <ConvertButton url={job.download_url} name={name} onError={setConvertError} />
            <a href={job.download_url} className="btn" aria-label={`Save ${name}`}>
              Save
            </a>
          </div>
        ) : (
          <span
            className={`flex-none text-s tabular-nums ${job.status === "error" ? "text-danger" : "text-ink-3"}`}
            aria-live="polite"
          >
            {statusText(job)}
          </span>
        )}
      </div>
      {active && <Meter value={job.status === "queued" ? 0 : job.progress} label={`Downloading ${name}`} />}
      {message && <p className={`text-s ${job.status === "expired" ? "text-ink-3" : "text-danger"}`}>{message}</p>}
    </li>
  );
}

export default function JobList({ jobs }: { jobs: Job[] }) {
  if (jobs.length === 0) {
    return <p className="text-ink-3">Nothing yet. Downloads you start appear here.</p>;
  }
  return (
    <ul className="divide-y divide-line border-y border-line">
      {jobs.map((job) => (
        <JobRow key={job.id} job={job} />
      ))}
    </ul>
  );
}

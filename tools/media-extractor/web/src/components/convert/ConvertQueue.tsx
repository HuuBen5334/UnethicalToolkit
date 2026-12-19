import { useState } from "react";
import { formatBytes, formatEta, type ConvJob } from "../../lib/converter";
import { workbench } from "../../lib/workbench";
import { smallBtnCls } from "./ui";

const STATUS_STYLE: Record<ConvJob["status"], string> = {
  queued: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300",
  running: "bg-blue-50 text-blue-700 dark:bg-blue-950/60 dark:text-blue-300",
  done: "bg-green-50 text-green-700 dark:bg-green-950/60 dark:text-green-300",
  error: "bg-red-50 text-red-700 dark:bg-red-950/60 dark:text-red-300",
  cancelled: "bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400",
};

export const isActiveJob = (j: ConvJob) => j.status === "queued" || j.status === "running";

function sizeChange(job: ConvJob): string {
  if (job.output_size == null || !job.input_size) return "";
  const pct = Math.round((job.output_size / job.input_size - 1) * 100);
  return pct === 0 ? "same size" : `${pct > 0 ? "+" : "−"}${Math.abs(pct)}%`;
}

function JobRow({ job, onCancel }: { job: ConvJob; onCancel: (id: string) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const active = isActiveJob(job);
  return (
    <li className="space-y-2 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium" title={job.input}>
            {job.name}
          </div>
          <div className="truncate text-xs text-zinc-500">{job.label}</div>
        </div>
        <div className="flex flex-none items-center gap-1.5">
          <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${STATUS_STYLE[job.status]}`}>{job.status}</span>
          {active && (
            <button
              type="button"
              className={smallBtnCls}
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                await onCancel(job.id).finally(() => setBusy(false));
              }}
            >
              Cancel
            </button>
          )}
        </div>
      </div>

      {active && (
        <div>
          <div className="h-2 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-800">
            <div
              className="h-full rounded-full bg-blue-600 transition-[width] duration-300"
              style={{ width: `${Math.min(100, Math.max(0, job.progress))}%` }}
            />
          </div>
          <div className="mt-1 flex justify-between gap-2 text-xs text-zinc-500">
            <span>
              {job.status === "queued" ? "Waiting…" : `${job.stage ?? "Encoding"} · ${Math.round(job.progress)}%`}
            </span>
            <span className="tabular-nums">
              {[job.speed != null ? `${job.speed.toFixed(1)}×` : "", job.eta != null ? `${formatEta(job.eta)} left` : ""]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </div>
        </div>
      )}

      {job.note && <p className="text-xs text-amber-700 dark:text-amber-300">{job.note}</p>}
      {job.status === "error" && <p className="text-sm text-red-600 dark:text-red-400">{job.error}</p>}

      {job.status === "done" && job.output && (
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0 text-xs text-zinc-500">
            <div className="font-medium text-zinc-700 dark:text-zinc-300">
              {formatBytes(job.output_size)}
              {sizeChange(job) && <span className="ml-1 font-normal text-zinc-500">({sizeChange(job)} vs {formatBytes(job.input_size)})</span>}
            </div>
            <div className="truncate font-mono" title={job.output}>
              {job.output}
            </div>
          </div>
          {workbench && (
            <button type="button" className={smallBtnCls} onClick={() => workbench?.reveal(job.output!)}>
              Show in folder
            </button>
          )}
        </div>
      )}
    </li>
  );
}

interface Props {
  jobs: ConvJob[];
  onCancel: (id: string) => Promise<void>;
  onClear: () => void;
}

export default function ConvertQueue({ jobs, onCancel, onClear }: Props) {
  const finished = jobs.some((j) => !isActiveJob(j));
  return (
    <section className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-zinc-500">Queue</h2>
        {finished && (
          <button type="button" onClick={onClear} className="text-xs text-blue-600 hover:underline dark:text-blue-400">
            Clear finished
          </button>
        )}
      </div>
      {jobs.length === 0 ? (
        <p className="text-sm text-zinc-500">No conversions yet.</p>
      ) : (
        <ul className="space-y-2">
          {jobs.map((j) => (
            <JobRow key={j.id} job={j} onCancel={onCancel} />
          ))}
        </ul>
      )}
    </section>
  );
}

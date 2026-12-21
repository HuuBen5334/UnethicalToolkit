import { useState } from "react";
import { formatBytes, formatEta, type ConvJob } from "../../lib/converter";
import { workbench } from "../../lib/workbench";
import { Meter } from "./ui";

export const isActiveJob = (j: ConvJob) => j.status === "queued" || j.status === "running";

/** "−42%" when smaller, "+8%" when larger. */
function sizeChange(job: ConvJob): { text: string; smaller: boolean } | null {
  if (job.output_size == null || !job.input_size) return null;
  const pct = Math.round((job.output_size / job.input_size - 1) * 100);
  if (pct === 0) return { text: "same size", smaller: false };
  return { text: `${pct > 0 ? "+" : "−"}${Math.abs(pct)}%`, smaller: pct < 0 };
}

const baseName = (p: string) => p.split(/[\\/]/).filter(Boolean).pop() ?? p;

function JobRow({ job, onCancel }: { job: ConvJob; onCancel: (id: string) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const active = isActiveJob(job);
  const change = sizeChange(job);
  const rate = [job.speed != null ? `${job.speed.toFixed(1)}×` : "", job.eta != null ? `${formatEta(job.eta)} left` : ""]
    .filter(Boolean)
    .join(" · ");

  return (
    <li className="flex flex-col gap-1.5 py-3">
      <div className="flex items-center gap-3">
        <div className="min-w-0 flex-1">
          <div className="truncate font-semibold" title={job.input}>
            {job.name}
          </div>
          <div className="truncate text-s text-ink-3">{job.label}</div>
        </div>

        {active && (
          <>
            <span className="flex-none text-s text-ink-3 tabular-nums" aria-live="polite">
              {job.status === "queued" ? "Waiting" : `${Math.round(job.progress)}%`}
            </span>
            <button
              type="button"
              className="btn-quiet flex-none"
              disabled={busy}
              aria-label={`Cancel ${job.name}`}
              onClick={async () => {
                setBusy(true);
                await onCancel(job.id).finally(() => setBusy(false));
              }}
            >
              Cancel
            </button>
          </>
        )}
        {job.status === "done" && change && (
          <span
            className={`flex-none text-s tabular-nums ${change.smaller ? "font-semibold text-ink-1" : "text-ink-3"}`}
            title={`${formatBytes(job.input_size)} → ${formatBytes(job.output_size)}`}
          >
            {formatBytes(job.output_size)} · {change.text}
          </span>
        )}
        {job.status === "error" && <span className="flex-none text-s text-danger">Failed</span>}
        {job.status === "cancelled" && <span className="flex-none text-s text-ink-3">Cancelled</span>}
      </div>

      {active && (
        <>
          <Meter value={job.status === "queued" ? 0 : job.progress} label={`Converting ${job.name}`} />
          {job.status === "running" && (
            <div className="flex justify-between gap-2 text-s text-ink-3 tabular-nums">
              <span>{job.stage ?? "Encoding"}</span>
              <span>{rate}</span>
            </div>
          )}
        </>
      )}

      {job.note && <p className="text-s text-warn">{job.note}</p>}
      {job.status === "error" && <p className="text-s text-danger">{job.error}</p>}

      {job.status === "done" && job.output && (
        <div className="flex items-center gap-2 text-s text-ink-3">
          <span className="min-w-0 truncate" title={job.output}>
            Saved as {baseName(job.output)}
          </span>
          {workbench && (
            <button type="button" className="link flex-none" onClick={() => workbench?.reveal(job.output!)}>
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
  if (jobs.length === 0) return null;
  const finished = jobs.some((j) => !isActiveJob(j));
  const running = jobs.filter(isActiveJob).length;
  return (
    <section aria-labelledby="queue-h" className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-3">
        <h2 id="queue-h" className="text-m font-semibold">
          Queue{running > 0 && <span className="font-normal text-ink-3"> · {running} in progress</span>}
        </h2>
        {finished && (
          <button type="button" onClick={onClear} className="btn-quiet">
            Clear finished
          </button>
        )}
      </div>
      <ul className="divide-y divide-line border-y border-line">
        {jobs.map((j) => (
          <JobRow key={j.id} job={j} onCancel={onCancel} />
        ))}
      </ul>
    </section>
  );
}

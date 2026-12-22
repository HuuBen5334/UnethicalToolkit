import { useRef, useState } from "react";
import { converter, formatTime, type FileInfo } from "../../lib/converter";
import type { Range } from "./FileList";
import { TimeInput } from "./ui";

interface Props {
  file: FileInfo;
  range: Range;
  onRange: (r: Range) => void;
}

export default function Preview({ file, range, onRange }: Props) {
  const ref = useRef<HTMLVideoElement & HTMLAudioElement>(null);
  const [failed, setFailed] = useState(false);
  const src = converter.previewUrl(file.token);
  const isVideo = Boolean(file.video) && file.kind !== "audio";

  const now = () => {
    const t = ref.current?.currentTime;
    return t == null ? null : Math.round(t * 100) / 100;
  };
  const seek = (t: number | null) => {
    if (ref.current && t != null) ref.current.currentTime = t;
  };

  const setStart = (start: number | null, badStart?: string) => onRange({ ...range, start, badStart });
  const setEnd = (end: number | null, badEnd?: string) => onRange({ ...range, end, badEnd });

  const badField = range.badStart !== undefined ? "Start" : range.badEnd !== undefined ? "End" : null;
  const invalid = badField
    ? `${badField} isn't a time. Type it like 1:23.5, or in seconds.`
    : range.start != null && range.end != null && range.end <= range.start
      ? "End must be after start."
      : file.duration && range.start != null && range.start >= file.duration
        ? "Start is past the end of the file."
        : null;
  const length =
    !invalid && (range.start != null || range.end != null)
      ? (range.end ?? file.duration ?? 0) - (range.start ?? 0)
      : null;

  return (
    <div className="flex max-w-copy flex-col gap-3">
      {failed ? (
        <p className="rounded-2 bg-sunken p-4 text-ink-2">
          This format can't be played here. You can still type start and end times.
        </p>
      ) : isVideo ? (
        <video
          key={file.token}
          ref={ref}
          src={src}
          controls
          preload="metadata"
          playsInline
          aria-label={`Preview of ${file.name}`}
          onError={() => setFailed(true)}
          className="aspect-video w-full rounded-2 bg-media object-contain"
        />
      ) : (
        <audio
          key={file.token}
          ref={ref}
          src={src}
          controls
          preload="metadata"
          aria-label={`Preview of ${file.name}`}
          onError={() => setFailed(true)}
          className="w-full"
        />
      )}

      <fieldset className="flex flex-wrap items-end gap-x-4 gap-y-2">
        <legend className="mb-1 text-s text-ink-2">Use only part of this file (optional)</legend>
        <div className="flex items-center gap-1">
          <TimeInput ariaLabel="Start time" value={range.start} badText={range.badStart} placeholder="0:00" onCommit={setStart} />
          <button type="button" className="btn-quiet" disabled={failed} onClick={() => setStart(now())}>
            Set start here
          </button>
        </div>
        <div className="flex items-center gap-1">
          <TimeInput
            ariaLabel="End time"
            value={range.end}
            badText={range.badEnd}
            placeholder={file.duration ? formatTime(Math.round(file.duration * 100) / 100) : "end"}
            onCommit={setEnd}
          />
          <button type="button" className="btn-quiet" disabled={failed} onClick={() => setEnd(now())}>
            Set end here
          </button>
        </div>
        {(range.start != null || range.end != null) && (
          <div className="flex items-center gap-1">
            <button type="button" className="btn-quiet" disabled={failed} onClick={() => seek(range.start ?? 0)}>
              Play from start
            </button>
            <button type="button" className="btn-quiet" onClick={() => onRange({ start: null, end: null })}>
              Use whole file
            </button>
          </div>
        )}
      </fieldset>
      <p aria-live="polite" className={`text-s tabular-nums ${invalid ? "text-danger" : "text-ink-3"}`}>
        {invalid ?? (length != null ? `Selected: ${formatTime(Math.round(length * 100) / 100)}` : "")}
      </p>
    </div>
  );
}

export function rangeError(file: FileInfo, r: Range | undefined): string | null {
  if (!r) return null;
  if (r.badStart !== undefined) return "start isn't a time";
  if (r.badEnd !== undefined) return "end isn't a time";
  if (r.start != null && r.end != null && r.end <= r.start) return "end is before start";
  if (file.duration && r.start != null && r.start >= file.duration) return "start is past the end";
  return null;
}

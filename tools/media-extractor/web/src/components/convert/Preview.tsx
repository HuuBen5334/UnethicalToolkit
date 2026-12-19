import { useRef, useState } from "react";
import { converter, formatTime, type FileInfo } from "../../lib/converter";
import type { Range } from "./FileList";
import { smallBtnCls, TimeInput } from "./ui";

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

  const invalid =
    range.start != null && range.end != null && range.end <= range.start
      ? "End must be after start."
      : file.duration && range.start != null && range.start >= file.duration
        ? "Start is past the end of the file."
        : null;
  const length =
    !invalid && (range.start != null || range.end != null)
      ? (range.end ?? file.duration ?? 0) - (range.start ?? 0)
      : null;

  return (
    <div className="space-y-2">
      {failed ? (
        <p className="rounded-lg bg-zinc-100 p-4 text-sm text-zinc-500 dark:bg-zinc-800">
          This format can't be previewed here. Times can still be typed below.
        </p>
      ) : isVideo ? (
        <video
          key={file.token}
          ref={ref}
          src={src}
          controls
          preload="metadata"
          playsInline
          onError={() => setFailed(true)}
          className="max-h-72 w-full rounded-lg bg-black"
        />
      ) : (
        <audio key={file.token} ref={ref} src={src} controls preload="metadata" onError={() => setFailed(true)} className="w-full" />
      )}

      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="text-xs font-medium text-zinc-600 dark:text-zinc-400">Start</span>
        <TimeInput
          ariaLabel="Start time"
          value={range.start}
          placeholder="0:00"
          onCommit={(v) => onRange({ ...range, start: v })}
        />
        <button type="button" className={smallBtnCls} disabled={failed} onClick={() => onRange({ ...range, start: now() })}>
          Set start
        </button>
        <span className="ml-2 text-xs font-medium text-zinc-600 dark:text-zinc-400">End</span>
        <TimeInput
          ariaLabel="End time"
          value={range.end}
          placeholder={file.duration ? formatTime(Math.round(file.duration * 100) / 100) : "end"}
          onCommit={(v) => onRange({ ...range, end: v })}
        />
        <button type="button" className={smallBtnCls} disabled={failed} onClick={() => onRange({ ...range, end: now() })}>
          Set end
        </button>
        {(range.start != null || range.end != null) && (
          <>
            <button type="button" className={smallBtnCls} disabled={failed} onClick={() => seek(range.start ?? 0)}>
              Go to start
            </button>
            <button type="button" className={smallBtnCls} onClick={() => onRange({ start: null, end: null })}>
              Clear
            </button>
          </>
        )}
      </div>
      {invalid ? (
        <p className="text-xs text-red-600 dark:text-red-400">{invalid}</p>
      ) : (
        length != null && <p className="text-xs text-zinc-500">Selection: {formatTime(Math.round(length * 100) / 100)}</p>
      )}
    </div>
  );
}

export function rangeError(file: FileInfo, r: Range | undefined): string | null {
  if (!r) return null;
  if (r.start != null && r.end != null && r.end <= r.start) return "end is before start";
  if (file.duration && r.start != null && r.start >= file.duration) return "start is past the end";
  return null;
}

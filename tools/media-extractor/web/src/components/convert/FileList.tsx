import { formatBytes, formatTime, type FileInfo } from "../../lib/converter";

export interface Range {
  start: number | null;
  end: number | null;
}

export function describe(f: FileInfo): string {
  const parts: string[] = [];
  if (f.duration) parts.push(formatTime(Math.round(f.duration * 10) / 10));
  if (f.video) {
    parts.push(`${f.video.width}×${f.video.height}`);
    parts.push(f.video.codec + (f.video.hdr ? " HDR" : ""));
  }
  if (f.audio) parts.push(f.audio.codec);
  parts.push(formatBytes(f.size));
  return parts.filter(Boolean).join(" · ");
}

interface Props {
  files: FileInfo[];
  selected: string | null;
  onSelect: (path: string) => void;
  onRemove: (path: string) => void;
  ranges: Record<string, Range>;
  skipped: Set<string>;
}

export default function FileList({ files, selected, onSelect, onRemove, ranges, skipped }: Props) {
  return (
    <ul className="max-h-72 divide-y divide-zinc-200 overflow-y-auto rounded-lg border border-zinc-200 dark:divide-zinc-800 dark:border-zinc-800">
      {files.map((f) => {
        const r = ranges[f.path];
        const isSel = f.path === selected;
        return (
          <li
            key={f.path}
            className={`flex items-center gap-2 px-3 py-2 ${isSel ? "bg-blue-50 dark:bg-blue-950/40" : ""} ${
              skipped.has(f.path) ? "opacity-50" : ""
            }`}
          >
            <button
              type="button"
              onClick={() => onSelect(f.path)}
              aria-pressed={isSel}
              disabled={Boolean(f.error)}
              className="min-w-0 flex-1 text-left disabled:cursor-default"
              title={f.path}
            >
              <div className="truncate text-sm font-medium">{f.name}</div>
              <div className="truncate text-xs text-zinc-500">
                {f.error ? <span className="text-red-600 dark:text-red-400">{f.error}</span> : describe(f)}
              </div>
            </button>
            {r && (r.start != null || r.end != null) && (
              <span className="flex-none rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-xs text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
                {formatTime(r.start ?? 0)}–{r.end != null ? formatTime(r.end) : "end"}
              </span>
            )}
            <button
              type="button"
              onClick={() => onRemove(f.path)}
              aria-label={`Remove ${f.name}`}
              className="flex-none rounded px-1.5 text-lg leading-none text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
            >
              ×
            </button>
          </li>
        );
      })}
    </ul>
  );
}

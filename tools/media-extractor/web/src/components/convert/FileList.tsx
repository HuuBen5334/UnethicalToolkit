import { formatBytes, formatTime, type FileInfo } from "../../lib/converter";

export interface Range {
  start: number | null;
  end: number | null;
  /** Text typed in a field that isn't a time. */
  badStart?: string;
  badEnd?: string;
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
  skipReason: string;
}

export default function FileList({ files, selected, onSelect, onRemove, ranges, skipped, skipReason }: Props) {
  return (
    <ul className="divide-y divide-line border-y border-line" aria-label="Files">
      {files.map((f) => {
        const r = ranges[f.path];
        const isSel = f.path === selected;
        const skip = skipped.has(f.path) && !f.error;
        return (
          <li key={f.path} className={`flex items-center gap-2 py-1 pr-1 pl-2 ${isSel ? "bg-accent-wash" : ""}`}>
            <button
              type="button"
              onClick={() => onSelect(f.path)}
              aria-pressed={isSel}
              aria-label={f.error ? `${f.name}: ${f.error}` : `Preview ${f.name}`}
              disabled={Boolean(f.error)}
              className="min-w-0 flex-1 rounded-1 py-1 text-left disabled:cursor-default"
              title={f.path}
            >
              <span className={`block truncate font-semibold ${skip || f.error ? "text-ink-2" : ""}`}>{f.name}</span>
              <span className="block truncate text-s text-ink-3 tabular-nums">
                {f.error ? <span className="text-danger">{f.error}</span> : describe(f)}
                {skip && <span> · Skipped: {skipReason}</span>}
              </span>
            </button>
            {r && (r.start != null || r.end != null) && (
              <span className="flex-none font-mono text-s text-ink-2 tabular-nums" title="Selected part">
                {formatTime(r.start ?? 0)}–{r.end != null ? formatTime(r.end) : "end"}
              </span>
            )}
            <button
              type="button"
              onClick={() => onRemove(f.path)}
              aria-label={`Remove ${f.name} from the list`}
              className="btn-quiet flex-none text-l"
            >
              ×
            </button>
          </li>
        );
      })}
    </ul>
  );
}

// Typed client for the converter API (server/mediaconv, contract in
// server/mediaconv/API.md), served by the same local server as this page.
// Every non-GET request carries `X-Media-Converter: 1` (the server's CSRF guard).

// Same origin by default: the native server serves the page and both APIs.
export const CONVERTER_URL = (import.meta.env.VITE_CONVERTER_URL ?? "").replace(/\/+$/, "");

export const MEDIA_EXTS = [
  "mp4", "m4v", "mov", "mkv", "webm", "avi", "wmv", "flv", "mpg", "mpeg", "ts", "m2ts", "mts", "3gp", "ogv", "gif",
  "mp3", "m4a", "aac", "wav", "flac", "aif", "aiff", "ogg", "oga", "opus", "wma", "alac", "caf",
];

export type FfmpegState = "ready" | "downloading" | "error" | "missing" | "unknown";

export interface Health {
  ok: boolean;
  /** ffmpeg version, null until ffmpeg is ready. */
  ffmpeg: string | null;
  /** ffmpeg is found on this computer, or downloaded on first launch (with progress). */
  ffmpeg_state?: FfmpegState;
  ffmpeg_progress?: number | null;
  ffmpeg_message?: string | null;
  ffmpeg_source?: string | null;
  hardware: boolean;
  /** Hardware encoder family: "videotoolbox" | "nvenc" | "qsv" | "amf", or null. */
  encoder?: string | null;
  downloads_dir?: string;
}

export interface FileInfo {
  path: string;
  name: string;
  size: number;
  token: string;
  kind: "video" | "audio" | "image" | null;
  duration: number | null;
  format: string;
  video: { codec: string; width: number; height: number; fps: number; bitrate: number | null; hdr: boolean } | null;
  audio: { codec: string; channels: number; sample_rate: number; bitrate: number | null } | null;
  error: string | null;
  /** "ffmpeg_not_ready": the file wasn't read yet; probe it again once ffmpeg is ready. */
  error_code?: string | null;
  source?: "local" | "upload" | "import";
}

export interface Preset {
  id: string;
  group: "Video" | "Audio" | "Remux";
  label: string;
  ext: string;
  description: string;
  hardware: boolean;
}

export type Op = "convert" | "compress" | "trim" | "audio" | "gif";
export type ConvJobStatus = "queued" | "running" | "done" | "error" | "cancelled";

export interface JobSpec {
  input: string;
  op: Op;
  output_dir: string | null;
  start: number | null;
  end: number | null;
  options: Record<string, unknown>;
}

export interface ConvJob {
  id: string;
  input: string;
  name: string;
  op: Op;
  label: string;
  status: ConvJobStatus;
  progress: number;
  stage: string | null;
  speed: number | null;
  eta: number | null;
  output: string | null;
  output_size: number | null;
  input_size: number;
  note: string | null;
  error: string | null;
  created_at: number;
  finished_at: number | null;
}

export class ConverterError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
  ) {
    super(message);
  }
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers: Record<string, string> = { ...(init.headers as Record<string, string>) };
  if (method !== "GET") headers["X-Media-Converter"] = "1";
  if (typeof init.body === "string") headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(CONVERTER_URL + path, { ...init, method, headers });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ConverterError("Can't reach the converter service.", 0);
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof body.detail === "string" ? body.detail : undefined;
    throw new ConverterError(body.message ?? detail ?? `Request failed (${res.status}).`, res.status, body.error);
  }
  return body as T;
}

const post = <T>(path: string, data?: unknown) =>
  call<T>(path, { method: "POST", body: data === undefined ? undefined : JSON.stringify(data) });

export const converter = {
  health: (signal?: AbortSignal) => call<Health>("/api/health", { signal }),
  retryFfmpeg: () => post<Health>("/api/ffmpeg/retry"),
  presets: () => call<{ presets: Preset[] }>("/api/presets"),
  probe: (paths: string[], recursive = false) => post<{ files: FileInfo[] }>("/api/probe", { paths, recursive }),
  upload: (files: File[]) => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f, f.name));
    return call<{ files: FileInfo[] }>("/api/upload", { method: "POST", body: form });
  },
  /** `url` is a finished download's signed `/api/files/...` URL (relative). */
  importDownload: (url: string) => {
    const u = new URL(url, window.location.origin);
    return post<{ files: FileInfo[] }>("/api/import", { url: u.pathname + u.search });
  },
  previewUrl: (token: string) => `${CONVERTER_URL}/api/preview?token=${encodeURIComponent(token)}`,
  createJobs: (jobs: JobSpec[]) => post<{ jobs: ConvJob[] }>("/api/jobs", { jobs }),
  listJobs: () => call<{ jobs: ConvJob[] }>("/api/jobs"),
  cancelJob: (id: string) => call<ConvJob>(`/api/jobs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  clearJobs: () => post<unknown>("/api/jobs/clear"),
};

// ---- Inbox: files that arrive while the Convert tab may not be looking ----
// (Workbench drops / Open With, and the Download tab's Convert button.)

export type InboxItem = { paths: string[] } | { files: FileInfo[] };
type Listener = (item: InboxItem) => void;

const pending: InboxItem[] = [];
let listener: Listener | null = null;

export function sendToConverter(item: InboxItem): void {
  if (listener) listener(item);
  else pending.push(item);
}

/** One consumer (the Convert tab). Queued items are delivered on subscribe. */
export function subscribeInbox(cb: Listener): () => void {
  listener = cb;
  while (pending.length) cb(pending.shift()!);
  return () => {
    if (listener === cb) listener = null;
  };
}

// ---- Formatting ----

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "";
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${Math.round(kb)} KB`;
  const mb = kb / 1024;
  if (mb < 1024) return `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`;
  return `${(mb / 1024).toFixed(2)} GB`;
}

/** 83.25 → "1:23.25"; 3723 → "1:02:03". */
export function formatTime(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "";
  const neg = seconds < 0;
  let s = Math.abs(seconds);
  const h = Math.floor(s / 3600);
  s -= h * 3600;
  const m = Math.floor(s / 60);
  s -= m * 60;
  let sec = (Math.round(s * 100) / 100).toFixed(2).replace(/\.?0+$/, "");
  if (s < 10) sec = "0" + sec;
  const body = h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
  return (neg ? "-" : "") + body;
}

/** "1:23.5", "83.5", "1:02:03" → seconds; "" → null; invalid → NaN. */
export function parseTime(text: string): number | null {
  const t = text.trim();
  if (!t) return null;
  if (!/^\d+(:\d+){0,2}(\.\d+)?$/.test(t) && !/^\d*\.\d+$/.test(t)) return NaN;
  return t.split(":").reduce((acc, part) => acc * 60 + Number(part), 0);
}

export function formatEta(seconds: number | null): string {
  if (seconds == null || !Number.isFinite(seconds)) return "";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

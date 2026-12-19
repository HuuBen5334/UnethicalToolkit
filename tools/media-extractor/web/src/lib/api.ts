// Typed client for the local server's download API. All calls go to same-origin
// /api/* (the server serves this page; Vite's proxy forwards them in `npm run dev`).

export type Mode = "audio" | "video";
export type JobStatus = "queued" | "processing" | "done" | "error" | "expired";

export interface Me {
  signed_in: boolean;
  email: string | null;
  is_premium: boolean;
  limits: {
    max_height: number;
    batch_max: number;
    daily_limit: number | null;
    used_last_24h: number;
  };
}

export interface Quality {
  height: number;
  fps: number;
  codec: string;
  h264: boolean;
  size: number | null;
  locked: boolean;
}

export interface MediaInfo {
  title: string;
  duration: number | null;
  thumbnail: string | null;
  qualities: Quality[];
}

export interface Job {
  id: string;
  url: string;
  mode: Mode;
  status: JobStatus;
  progress: number;
  stage: string | null;
  error: string | null;
  filename: string | null;
  download_url: string | null;
  expires_at: string | null;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
  ) {
    super(message);
  }
}

/** fetch() for our API: JSON in/out, errors turned into ApiError with a readable message. */
export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        // Required by the local server on every non-GET request (CSRF guard).
        "X-Media-Converter": "1",
        ...init.headers,
      },
    });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError("Can't reach Media Extractor. Is it running?", 0);
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    // Our errors: {error, message}; FastAPI's: {detail: string | [...]}.
    const detail = typeof body.detail === "string" ? body.detail : undefined;
    const validation = Array.isArray(body.detail) ? "Invalid request." : undefined;
    throw new ApiError(
      body.message ?? detail ?? validation ?? `Request failed (${res.status}).`,
      res.status,
      body.error,
    );
  }
  return body as T;
}

export const api = {
  me: () => apiFetch<Me>("/api/me"),

  formats: (url: string, signal?: AbortSignal) =>
    apiFetch<MediaInfo>("/api/formats", {
      method: "POST",
      body: JSON.stringify({ url }),
      signal,
    }),

  createDownload: (url: string, mode: Mode, quality: number | null) =>
    apiFetch<{ downloads: Job[] }>("/api/downloads", {
      method: "POST",
      body: JSON.stringify({ urls: [url], mode, quality }),
    }),

  listDownloads: () => apiFetch<{ downloads: Job[] }>("/api/downloads"),

  getDownload: (id: string) => apiFetch<Job>(`/api/downloads/${encodeURIComponent(id)}`),
};

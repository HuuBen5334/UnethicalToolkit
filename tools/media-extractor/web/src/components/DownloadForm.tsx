import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, type Job, type MediaInfo, type Mode } from "../lib/api";
import { formatDuration, heightLabel, qualityLabel } from "../lib/format";

const URL_RE = /^https?:\/\/\S+\.\S+/i;
const AUTO = "auto";

type Lookup =
  | { state: "idle" }
  | { state: "loading" }
  | { state: "ready"; info: MediaInfo }
  | { state: "error"; message: string };

interface Props {
  onCreated: (jobs: Job[]) => void;
}

export default function DownloadForm({ onCreated }: Props) {
  const [url, setUrl] = useState("");
  const [mode, setMode] = useState<Mode>("audio");
  const [quality, setQuality] = useState<string>(AUTO);
  const [lookup, setLookup] = useState<Lookup>({ state: "idle" });
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lookedUp = useRef("");

  // Look up the available qualities when in MP4 mode and the URL settles.
  useEffect(() => {
    const trimmed = url.trim();
    if (mode !== "video") return;
    if (!URL_RE.test(trimmed)) {
      lookedUp.current = "";
      setLookup({ state: "idle" });
      setQuality(AUTO);
      return;
    }
    if (trimmed === lookedUp.current) return;

    const ctrl = new AbortController();
    const timer = setTimeout(async () => {
      lookedUp.current = trimmed;
      setLookup({ state: "loading" });
      setQuality(AUTO);
      try {
        const info = await api.formats(trimmed, ctrl.signal);
        setLookup({ state: "ready", info });
      } catch (err) {
        if ((err as Error).name === "AbortError") return;
        lookedUp.current = "";
        setLookup({ state: "error", message: (err as Error).message });
      }
    }, 600);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [url, mode]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const trimmed = url.trim();
    if (!URL_RE.test(trimmed)) {
      setError("Please enter a valid http(s) URL.");
      return;
    }
    setSubmitting(true);
    try {
      const height = mode === "video" && quality !== AUTO ? Number(quality) : null;
      const { downloads } = await api.createDownload(trimmed, mode, height);
      onCreated(downloads);
      setUrl("");
      lookedUp.current = "";
      setLookup({ state: "idle" });
      setQuality(AUTO);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong.");
    } finally {
      setSubmitting(false);
    }
  }

  const info = lookup.state === "ready" ? lookup.info : null;
  const selected = info?.qualities.find((q) => String(q.height) === quality);

  return (
    <form onSubmit={submit} noValidate className="space-y-5">
      <div>
        <label htmlFor="url" className="mb-1.5 block text-sm font-semibold">
          Video URL
        </label>
        <input
          id="url"
          type="url"
          inputMode="url"
          autoComplete="off"
          placeholder="https://…"
          maxLength={2048}
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          disabled={submitting}
          className="w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2.5 outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-500/30 disabled:opacity-60 dark:border-zinc-700"
        />
      </div>

      <fieldset
        className="grid grid-cols-2 overflow-hidden rounded-lg border border-zinc-300 dark:border-zinc-700"
        aria-label="Output format"
      >
        {(["audio", "video"] as const).map((m) => (
          <label
            key={m}
            className={`cursor-pointer py-2.5 text-center text-sm font-medium transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-blue-500 has-[:focus-visible]:ring-inset ${
              mode === m
                ? "bg-blue-600 text-white"
                : "text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
            }`}
          >
            <input
              type="radio"
              name="mode"
              value={m}
              checked={mode === m}
              onChange={() => setMode(m)}
              disabled={submitting}
              className="sr-only"
            />
            {m === "audio" ? "Audio (MP3)" : "Video (MP4)"}
          </label>
        ))}
      </fieldset>

      {mode === "video" && (
        <div className="space-y-2">
          {info?.title && (
            <div className="flex items-center gap-3 text-sm">
              {info.thumbnail?.startsWith("https://") && (
                <img
                  src={info.thumbnail}
                  alt=""
                  referrerPolicy="no-referrer"
                  className="aspect-video w-24 flex-none rounded-md object-cover"
                />
              )}
              <div className="min-w-0">
                <div className="line-clamp-2 font-semibold">{info.title}</div>
                <div className="text-zinc-500">{formatDuration(info.duration)}</div>
              </div>
            </div>
          )}

          <label htmlFor="quality" className="block text-sm font-semibold">
            Quality
          </label>
          <select
            id="quality"
            value={quality}
            onChange={(e) => setQuality(e.target.value)}
            disabled={submitting}
            className="w-full rounded-lg border border-zinc-300 bg-white px-3 py-2.5 outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-500/30 dark:border-zinc-700 dark:bg-zinc-900"
          >
            <option value={AUTO}>Auto: best compatible (H.264)</option>
            {info?.qualities.map((q) => (
              <option key={q.height} value={q.height} disabled={q.locked}>
                {qualityLabel(q)}
              </option>
            ))}
          </select>

          <p
            className={`flex items-center gap-2 text-xs ${
              lookup.state === "error" ? "text-red-600 dark:text-red-400" : "text-zinc-500"
            }`}
          >
            {lookup.state === "loading" && (
              <span className="size-3 animate-spin rounded-full border-2 border-current border-r-transparent" />
            )}
            {lookup.state === "idle" && "Enter a link to see the available qualities."}
            {lookup.state === "loading" && "Checking available qualities…"}
            {lookup.state === "error" && `${lookup.message} You can still use Auto.`}
            {lookup.state === "ready" &&
              (info!.qualities.length === 0
                ? "This site doesn't list separate qualities; Auto will be used."
                : selected && !selected.h264
                  ? `${heightLabel(selected.height)} is only available as ${selected.codec || "a non-H.264 codec"}. It plays in VLC and browsers, but may not open in QuickTime or older players.`
                  : selected
                    ? "H.264: plays in every player."
                    : "Auto picks the highest H.264 quality, which plays in every player.")}
          </p>
        </div>
      )}

      <button
        type="submit"
        disabled={submitting}
        className="flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 py-3 font-semibold text-white transition-colors hover:bg-blue-700 disabled:cursor-progress disabled:opacity-60"
      >
        {submitting && (
          <span className="size-4 animate-spin rounded-full border-2 border-current border-r-transparent" />
        )}
        {submitting ? "Queuing…" : "Process"}
      </button>

      {error && (
        <div role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700 dark:bg-red-950/50 dark:text-red-300">
          {error}
        </div>
      )}
    </form>
  );
}

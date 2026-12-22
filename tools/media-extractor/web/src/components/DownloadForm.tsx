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
      lookedUp.current = "";
      setLookup({ state: "loading" });
      setQuality(AUTO);
      try {
        const info = await api.formats(trimmed, ctrl.signal);
        if (ctrl.signal.aborted) return;
        lookedUp.current = trimmed;
        setLookup({ state: "ready", info });
      } catch (err) {
        if (ctrl.signal.aborted) return;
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
      setError("Paste a full link, starting with http:// or https://.");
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
      setError(err instanceof ApiError ? err.message : "Couldn't add this link. Try again.");
    } finally {
      setSubmitting(false);
    }
  }

  const info = lookup.state === "ready" ? lookup.info : null;
  const selected = info?.qualities.find((q) => String(q.height) === quality);

  const busy = lookup.state === "loading";
  const action = mode === "audio" ? "Download MP3" : "Download MP4";

  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h2 className="text-xl font-semibold">Download from a link</h2>
        <p className="text-ink-2">Paste a video page link. Audio is saved as MP3; video as MP4.</p>
      </div>

      <input
        id="url"
        type="url"
        inputMode="url"
        autoComplete="off"
        placeholder="https://…"
        aria-label="Video link"
        maxLength={2048}
        value={url}
        onChange={(e) => {
          setUrl(e.target.value);
          setError(null);
        }}
        disabled={submitting}
        aria-invalid={Boolean(error)}
        aria-describedby={error ? "url-error" : undefined}
        className="ctl h-9 w-full text-l"
      />

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <fieldset className="flex items-center gap-4">
          <legend className="sr-only">Save as</legend>
          {(["audio", "video"] as const).map((m) => (
            <label key={m} className="flex items-center gap-2">
              <input
                type="radio"
                name="mode"
                value={m}
                checked={mode === m}
                onChange={() => setMode(m)}
                disabled={submitting}
              />
              {m === "audio" ? "Audio (MP3)" : "Video (MP4)"}
            </label>
          ))}
        </fieldset>
        <button type="submit" disabled={submitting} className="btn-primary ml-auto">
          {submitting && <span className="spinner" aria-hidden="true" />}
          {submitting ? "Adding…" : action}
        </button>
      </div>

      {error && (
        <p id="url-error" role="alert" className="text-danger">
          {error}
        </p>
      )}

      {mode === "video" && (
        <div className="flex flex-col gap-2 border-t border-line pt-4">
          {info?.title && (
            <div className="flex items-center gap-3">
              {info.thumbnail?.startsWith("https://") && (
                <img
                  src={info.thumbnail}
                  alt=""
                  referrerPolicy="no-referrer"
                  className="aspect-video w-thumb flex-none rounded-1 bg-sunken object-cover"
                />
              )}
              <div className="min-w-0">
                <div className="line-clamp-2 font-semibold">{info.title}</div>
                <div className="text-s text-ink-3 tabular-nums">{formatDuration(info.duration)}</div>
              </div>
            </div>
          )}

          <label htmlFor="quality" className="text-s text-ink-2">
            Quality
          </label>
          <select
            id="quality"
            value={quality}
            onChange={(e) => setQuality(e.target.value)}
            disabled={submitting}
            aria-describedby="quality-hint"
            className="ctl w-full"
          >
            <option value={AUTO}>Auto: best that plays everywhere (H.264)</option>
            {info?.qualities.map((q) => (
              <option key={q.height} value={q.height} disabled={q.locked}>
                {qualityLabel(q)}
              </option>
            ))}
          </select>

          <p
            id="quality-hint"
            aria-live="polite"
            className={`flex items-center gap-2 text-s ${lookup.state === "error" ? "text-danger" : "text-ink-3"}`}
          >
            {busy && <span className="spinner" aria-hidden="true" />}
            {lookup.state === "idle" && "Paste a link to see the qualities it offers."}
            {busy && "Checking the qualities this link offers…"}
            {lookup.state === "error" && `${lookup.message} Auto still works.`}
            {lookup.state === "ready" &&
              (info!.qualities.length === 0
                ? "This site doesn't list separate qualities, so Auto is used."
                : selected && !selected.h264
                  ? `${heightLabel(selected.height)} only comes as ${selected.codec || "a non-H.264 codec"}. It plays in VLC and browsers, but may not open in QuickTime or older players.`
                  : selected
                    ? "H.264: plays in every player."
                    : "Auto picks the highest H.264 quality, which plays in every player.")}
          </p>
        </div>
      )}
    </form>
  );
}

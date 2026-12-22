import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import {
  CONVERTER_URL,
  converter,
  formatBytes,
  MEDIA_EXTS,
  subscribeInbox,
  type ConvJob,
  type FfmpegState,
  type FileInfo,
  type Health,
  type InboxItem,
  type JobSpec,
  type Op,
  type Preset,
} from "../lib/converter";
import type { Route } from "../lib/router";
import { workbench } from "../lib/workbench";
import ConvertQueue, { isActiveJob } from "./convert/ConvertQueue";
import FileList, { type Range } from "./convert/FileList";
import OpOptions, { actionLabel, buildOptions, DEFAULT_OPTS, fileFits, needsOf, type OptState } from "./convert/OpOptions";
import Preview, { rangeError } from "./convert/Preview";
import { Check, DropOverlay, Radios, Section } from "./convert/ui";

const POLL_MS = 500;
const HEALTH_RETRY_MS = 5000;
const FFMPEG_POLL_MS = 1000; // while ffmpeg downloads on first launch

type HealthState = { state: "checking" } | { state: "ok"; health: Health } | { state: "down" };
type OutputChoice = "same" | "downloads" | "custom";

const isUploaded = (f: FileInfo) => f.source === "upload";

const ENCODER_NAMES: Record<string, string> = {
  videotoolbox: "VideoToolbox",
  nvenc: "NVIDIA NVENC",
  qsv: "Intel Quick Sync",
  amf: "AMD AMF",
};

/** Last part of a macOS or Windows path. */
const baseName = (p: string) => p.split(/[\\/]/).filter(Boolean).pop() ?? p;

function mergeFiles(prev: FileInfo[], add: FileInfo[]): FileInfo[] {
  const seen = new Set(prev.map((f) => f.path));
  const fresh = new Map(add.map((f) => [f.path, f]));
  const kept = prev.map((f) => (f.error && fresh.get(f.path)) || f);
  return [...kept, ...add.filter((f) => !seen.has(f.path) && (seen.add(f.path), true))];
}

export default function ConvertTab({ route }: { route: Route }) {
  const visible = route === "/convert";

  const [health, setHealth] = useState<HealthState>({ state: "checking" });
  const [presets, setPresets] = useState<Preset[]>([]);
  const [files, setFiles] = useState<FileInfo[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [ranges, setRanges] = useState<Record<string, Range>>({});
  const [op, setOp] = useState<Op>("convert");
  const [opts, setOpts] = useState<OptState>(DEFAULT_OPTS);
  const [output, setOutput] = useState<OutputChoice>("same");
  const [customDir, setCustomDir] = useState<string | null>(null);
  const [recursive, setRecursive] = useState(false);
  const [adding, setAdding] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [jobs, setJobs] = useState<ConvJob[]>([]);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const recursiveRef = useRef(recursive);
  recursiveRef.current = recursive;

  // h: the server's health once it answers. ok: the server is up AND ffmpeg is ready
  // (on first launch ffmpeg may still be downloading in the background).
  const h: Health | null = health.state === "ok" ? health.health : null;
  const ffState: FfmpegState = h ? (h.ffmpeg_state ?? "ready") : "unknown";
  const ok = ffState === "ready";
  const hardware = ok && Boolean(h?.hardware);

  // ---- Health (retry while down / ffmpeg downloading, and the tab is visible) ----
  const checkHealth = useCallback(async (): Promise<Health | null> => {
    try {
      const res = await converter.health();
      setHealth({ state: "ok", health: res });
      return res;
    } catch {
      setHealth({ state: "down" });
      return null;
    }
  }, []);

  useEffect(() => {
    // Stopped on error/missing: the Retry button asks the server to try again.
    if (!visible || ok || ffState === "error" || ffState === "missing") return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      const res = await checkHealth();
      const st = res ? (res.ffmpeg_state ?? "ready") : "unknown";
      if (stop || st === "ready" || st === "error" || st === "missing") return;
      timer = setTimeout(tick, st === "downloading" ? FFMPEG_POLL_MS : HEALTH_RETRY_MS);
    };
    tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [visible, ok, ffState, checkHealth]);

  async function retryFfmpeg() {
    try {
      setHealth({ state: "ok", health: await converter.retryFfmpeg() });
    } catch {
      setHealth({ state: "down" });
    }
  }

  // ---- Presets + this run's jobs, once the service answers ----
  const refreshJobs = useCallback(async () => {
    const { jobs } = await converter.listJobs();
    setJobs(jobs);
  }, []);

  useEffect(() => {
    if (!ok) return;
    setError(null);
    converter
      .presets()
      .then(({ presets }) => setPresets(presets))
      .catch((e) => setError((e as Error).message));
    refreshJobs().catch(() => {});
  }, [ok, refreshJobs]);

  // ---- Poll while any job is queued/running ----
  const anyActive = jobs.some(isActiveJob);
  useEffect(() => {
    if (!anyActive) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        await refreshJobs();
      } catch {
        /* transient; keep polling */
      }
      if (!stop) timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [anyActive, refreshJobs]);

  // ---- Adding files ----
  const addInfos = useCallback((infos: FileInfo[]) => {
    setFiles((prev) => mergeFiles(prev, infos));
    const first = infos.find((f) => !f.error);
    if (first) setSelected((cur) => cur ?? first.path);
  }, []);

  // Read files again that were added before ffmpeg was ready.
  useEffect(() => {
    const unread = files.filter((f) => f.error_code === "ffmpeg_not_ready").map((f) => f.path);
    if (!ok || !unread.length) return;
    let stop = false;
    converter
      .probe(unread)
      .then(({ files }) => {
        if (stop) return;
        const read = files.filter((f) => f.error_code !== "ffmpeg_not_ready");
        if (read.length < files.length) checkHealth(); // ffmpeg is gone again
        if (read.length) addInfos(read);
      })
      .catch((e) => !stop && setError((e as Error).message));
    return () => {
      stop = true;
    };
  }, [ok, files, addInfos, checkHealth]);

  const run = useCallback(async (label: string, work: () => Promise<{ files: FileInfo[] }>) => {
    setError(null);
    setAdding(label);
    try {
      const { files } = await work();
      if (!files.length) setError("No video or audio files found there.");
      addInfos(files);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setAdding(null);
    }
  }, [addInfos]);

  const addPaths = useCallback(
    (paths: string[], rec = recursiveRef.current) => {
      if (paths.length) return run("Reading files…", () => converter.probe(paths, rec));
    },
    [run],
  );

  const uploadFiles = useCallback(
    (list: File[]) => {
      if (list.length) return run(`Uploading ${list.length} file${list.length > 1 ? "s" : ""}…`, () => converter.upload(list));
    },
    [run],
  );

  // Files from Workbench drops / Open With and the Download tab's Convert button.
  useEffect(
    () =>
      subscribeInbox((item: InboxItem) => {
        if ("files" in item) {
          addInfos(item.files);
          const first = item.files.find((f) => !f.error);
          if (first) setSelected(first.path);
        } else addPaths(item.paths);
      }),
    [addInfos, addPaths],
  );

  async function addFilesDialog() {
    if (!workbench) {
      fileInput.current?.click();
      return;
    }
    const paths = await workbench.openFiles({ types: MEDIA_EXTS, multiple: true, title: "Add files" }).catch(() => []);
    addPaths(paths, false);
  }

  async function addFolderDialog() {
    const dir = await workbench?.chooseFolder({ title: "Add folder" }).catch(() => null);
    if (dir) addPaths([dir], recursive);
  }

  function onFileInput(e: ChangeEvent<HTMLInputElement>) {
    const list = Array.from(e.target.files ?? []);
    e.target.value = "";
    uploadFiles(list);
  }

  // Browser fallback: drop files anywhere on the page while this tab is shown.
  // (In Workbench, file drops arrive through onOpenFiles instead.)
  useEffect(() => {
    if (!visible || workbench) return;
    let depth = 0;
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes("Files");
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth++;
      setDragging(true);
    };
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) setDragging(false);
    };
    const over = (e: DragEvent) => {
      if (hasFiles(e)) e.preventDefault();
    };
    const drop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      setDragging(false);
      if (ok) uploadFiles(Array.from(e.dataTransfer?.files ?? []));
      else setError("The converter isn't ready yet. Try again in a moment.");
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
      setDragging(false);
    };
  }, [visible, ok, uploadFiles]);

  function removeFile(path: string) {
    const next = files.filter((f) => f.path !== path);
    setFiles(next);
    if (selected === path) setSelected(next.find((f) => !f.error)?.path ?? null);
    setRanges((prev) => {
      const copy = { ...prev };
      delete copy[path];
      return copy;
    });
  }

  function clearFiles() {
    setFiles([]);
    setSelected(null);
    setRanges({});
  }

  // ---- Output folder ----
  const downloadsDir = h?.downloads_dir ?? null;
  const allUploaded = files.length > 0 && files.every(isUploaded);

  async function chooseOutput(v: OutputChoice) {
    if (v === "custom") {
      const dir = await workbench?.chooseFolder({ title: "Save converted files to" }).catch(() => null);
      if (!dir) return;
      setCustomDir(dir);
    }
    setOutput(v);
  }

  const outputDir =
    output === "custom" ? customDir : output === "downloads" ? downloadsDir : null;

  // ---- Start ----
  const need = needsOf(op, opts, presets);
  const { eligible, skipped } = useMemo(() => {
    const eligible = files.filter((f) => fileFits(f, need));
    const skipped = new Set(files.filter((f) => !fileFits(f, need)).map((f) => f.path));
    return { eligible, skipped };
  }, [files, need]);

  async function start() {
    setError(null);
    const options = buildOptions(op, opts, presets, hardware);
    if (typeof options === "string") return setError(options);
    if (!eligible.length) {
      return setError(need === "video" ? "None of the files has video." : need === "audio" ? "None of the files has audio." : "Add files first.");
    }
    const bad = eligible.filter((f) => rangeError(f, ranges[f.path]));
    if (bad.length) {
      if (!bad.some((f) => f.path === selected)) setSelected(bad[0].path);
      return setError(`Fix the start/end of: ${bad.map((f) => f.name).join(", ")}.`);
    }
    if (op === "trim") {
      const noRange = eligible.filter((f) => ranges[f.path]?.start == null && ranges[f.path]?.end == null);
      if (noRange.length) return setError(`Set a start or end for: ${noRange.map((f) => f.name).join(", ")}.`);
    }
    if (op === "gif") {
      const long = eligible.filter((f) => {
        const r = ranges[f.path];
        const len = (r?.end ?? f.duration ?? 0) - (r?.start ?? 0);
        return len > 60;
      });
      if (long.length) return setError(`GIFs are limited to 60 s. Set a start and end for: ${long.map((f) => f.name).join(", ")}.`);
    }
    if (output !== "same" && !outputDir) return setError("Choose a folder to save to.");

    const specs: JobSpec[] = eligible.map((f) => ({
      input: f.path,
      op,
      output_dir: outputDir,
      start: ranges[f.path]?.start ?? null,
      end: ranges[f.path]?.end ?? null,
      options,
    }));
    setStarting(true);
    try {
      const { jobs: created } = await converter.createJobs(specs);
      setJobs((prev) => [...created, ...prev.filter((j) => !created.some((c) => c.id === j.id))]);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setStarting(false);
    }
  }

  async function cancel(id: string) {
    try {
      const job = await converter.cancelJob(id);
      setJobs((prev) => prev.map((j) => (j.id === id ? job : j)));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function clearFinished() {
    try {
      await converter.clearJobs();
      await refreshJobs();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const selectedFile = files.find((f) => f.path === selected) ?? null;
  const totalSize = files.reduce((n, f) => n + (f.size || 0), 0);
  const skipReason = need === "video" ? "no video" : need === "audio" ? "no audio" : "can't be read";
  const unreadable = files.filter((f) => f.error).length;
  const unfit = skipped.size - unreadable;
  const skippedNote = [
    unfit > 0 ? `${unfit === 1 ? "1 file" : `${unfit} files`} skipped: ${skipReason}` : "",
    unreadable > 0 ? `${unreadable === 1 ? "1 file" : `${unreadable} files`} can't be read` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const encoderName = h?.encoder ? (ENCODER_NAMES[h.encoder] ?? h.encoder) : null;

  // Why Start is disabled, in words (shown under the button).
  const blocked = !ok
    ? "Waiting for the converter…"
    : files.length === 0
      ? "Add files to start."
      : eligible.length === 0
        ? need === "video"
          ? "None of these files has video."
          : need === "audio"
            ? "None of these files has audio."
            : "None of these files can be read."
        : null;

  const notice =
    health.state === "checking" ? (
      <p className="flex items-center gap-2 text-ink-2">
        <span className="spinner" aria-hidden="true" /> Starting the converter…
      </p>
    ) : health.state === "down" ? (
      <p className="text-danger">
        The converter isn't answering{CONVERTER_URL && ` at ${CONVERTER_URL}`}.{" "}
        <button type="button" onClick={checkHealth} className="link">
          Try again
        </button>
      </p>
    ) : h && ffState === "downloading" ? (
      <div className="flex flex-col gap-2">
        <p className="text-ink-2">
          Getting the video tools ready (first launch only)
          {h.ffmpeg_progress != null ? ` · ${Math.round(h.ffmpeg_progress)}%` : "…"}
        </p>
        {h.ffmpeg_progress != null && (
          <div className="meter max-w-copy" role="progressbar" aria-label="Downloading ffmpeg" aria-valuenow={Math.round(h.ffmpeg_progress)}>
            <span style={{ width: `${h.ffmpeg_progress}%` }} />
          </div>
        )}
      </div>
    ) : h && (ffState === "error" || ffState === "missing") ? (
      <p className="text-danger">
        {h.ffmpeg_message ?? "The video tools (ffmpeg) aren't available."}{" "}
        <button type="button" onClick={retryFfmpeg} className="link">
          Try again
        </button>
      </p>
    ) : null;

  const saveHint = (dir: string | null) => (dir ? <span title={dir}>{dir}</span> : undefined);

  return (
    <main hidden={!visible} className="min-h-0 flex-1 wide:flex">
      {dragging && <DropOverlay />}

      {/* Files, preview, queue */}
      <div className="min-w-0 flex-1 px-4 py-4 wide:overflow-y-auto wide:px-6">
        <div className="flex max-w-page flex-col gap-6">
        {notice && <div role="status">{notice}</div>}

        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          {files.length > 0 && (
            <h2 className="mr-2 text-l font-semibold tabular-nums">
              {files.length === 1 ? "1 file" : `${files.length} files`}
              <span className="font-normal text-ink-3"> · {formatBytes(totalSize)}</span>
            </h2>
          )}
          {files.length > 0 && (
            <>
              <button type="button" className="btn" onClick={addFilesDialog} disabled={!ok || Boolean(adding)}>
                Add files…
              </button>
              {workbench && (
                <button type="button" className="btn" onClick={addFolderDialog} disabled={!ok || Boolean(adding)}>
                  Add folder…
                </button>
              )}
              {workbench && (
                <Check checked={recursive} onChange={setRecursive}>
                  Include subfolders
                </Check>
              )}
            </>
          )}
          {adding && (
            <span className="flex items-center gap-2 text-s text-ink-3" role="status">
              <span className="spinner" aria-hidden="true" /> {adding}
            </span>
          )}
          {files.length > 0 && (
            <button type="button" onClick={clearFiles} className="btn-quiet ml-auto">
              Clear list
            </button>
          )}
        </div>

        {files.length === 0 ? (
          <div className="flex max-w-copy flex-col items-start gap-3 py-6">
            <h2 className="text-xl font-semibold">Add video or audio files</h2>
            <p className="text-ink-2">
              Convert, compress, trim, pull out the audio or make a GIF. {workbench ? "Drop files on this window, or choose them." : "Drop files on this page, or choose them."}
            </p>
            <div className="flex flex-wrap items-center gap-3">
              <button type="button" className="btn-primary" onClick={addFilesDialog} disabled={!ok || Boolean(adding)}>
                Add files…
              </button>
              {workbench && (
                <button type="button" className="btn" onClick={addFolderDialog} disabled={!ok || Boolean(adding)}>
                  Add folder…
                </button>
              )}
              {workbench && (
                <Check checked={recursive} onChange={setRecursive}>
                  Include subfolders
                </Check>
              )}
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-6">
            <FileList
              files={files}
              selected={selected}
              onSelect={setSelected}
              onRemove={removeFile}
              ranges={ranges}
              skipped={skipped}
              skipReason={skipReason}
            />
            {selectedFile && (
              <Preview
                key={selectedFile.path}
                file={selectedFile}
                range={ranges[selectedFile.path] ?? { start: null, end: null }}
                onRange={(r) => setRanges((prev) => ({ ...prev, [selectedFile.path]: r }))}
              />
            )}
          </div>
        )}

        <input
          ref={fileInput}
          type="file"
          multiple
          accept={MEDIA_EXTS.map((e) => "." + e).join(",")}
          onChange={onFileInput}
          className="hidden"
          tabIndex={-1}
        />

        <ConvertQueue jobs={jobs} onCancel={cancel} onClear={clearFinished} />
        </div>
      </div>

      {/* Settings */}
      <aside
        aria-label="Settings"
        className="flex flex-col border-t border-line bg-surface wide:w-panel wide:flex-none wide:border-t-0 wide:border-l"
      >
        <div className="min-h-0 flex-1 wide:overflow-y-auto">
          <Section title="What to do">
            <OpOptions op={op} setOp={setOp} opts={opts} setOpts={setOpts} presets={presets} hardware={hardware} encoderName={encoderName} />
          </Section>
          <Section title="Save">
            <Radios
              label="Save to"
              value={output}
              onChange={chooseOutput}
              options={[
                {
                  value: "same",
                  label: "Next to each original",
                  hint: allUploaded ? "Added from the browser, so these go to Downloads." : undefined,
                },
                ...(downloadsDir ? [{ value: "downloads" as const, label: "Downloads", hint: saveHint(downloadsDir) }] : []),
                ...(workbench
                  ? [{ value: "custom" as const, label: customDir ? `In ${baseName(customDir)}` : "In a folder…", hint: saveHint(customDir) }]
                  : []),
              ]}
            />
            {output === "custom" && workbench && customDir && (
              <button type="button" className="btn self-start" onClick={() => chooseOutput("custom")}>
                Choose another folder…
              </button>
            )}
          </Section>
        </div>

        <div className="sticky bottom-0 flex flex-none flex-col gap-2 border-t border-line bg-surface px-4 py-3">
          <button type="button" onClick={start} disabled={Boolean(blocked) || starting} className="btn-primary h-8 w-full">
            {starting && <span className="spinner" aria-hidden="true" />}
            {starting ? "Starting…" : actionLabel(op, eligible.length)}
          </button>
          <div aria-live="polite" className="flex flex-col gap-1 text-s">
            {blocked && <p className="text-ink-3">{blocked}</p>}
            {!blocked && skippedNote && <p className="text-ink-3">{skippedNote}</p>}
            {error && (
              <p role="alert" className="text-danger">
                {error}
              </p>
            )}
          </div>
        </div>
      </aside>
    </main>
  );
}

import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import {
  CONVERTER_URL,
  converter,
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
import OpOptions, { buildOptions, DEFAULT_OPTS, fileFits, needsOf, type OptState } from "./convert/OpOptions";
import Preview, { rangeError } from "./convert/Preview";
import { btnCls, Check, DropOverlay, Field, Select } from "./convert/ui";
import Tabs from "./Tabs";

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
  return [...prev, ...add.filter((f) => !seen.has(f.path) && (seen.add(f.path), true))];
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

  const run = useCallback(async (label: string, work: () => Promise<{ files: FileInfo[] }>) => {
    setError(null);
    setAdding(label);
    try {
      const { files } = await work();
      if (!files.length) setError("No media files found.");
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
      else setError("Media Extractor isn't ready yet.");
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
    if (bad.length) return setError(`Fix the start/end of: ${bad.map((f) => f.name).join(", ")}.`);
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
    if (output !== "same" && !outputDir) return setError("Choose an output folder.");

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

  return (
    <div hidden={!visible} className="space-y-6">
      {dragging && <DropOverlay />}
      <main className="rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-900">
        <Tabs route={route} />

        <div className="space-y-5">
          <p className="text-xs text-zinc-500" role="status">
            {health.state === "checking" && "Connecting to the converter…"}
            {health.state === "down" && (
              <>
                <span className="text-red-600 dark:text-red-400">Media Extractor's server isn't answering</span>
                {CONVERTER_URL && ` (${CONVERTER_URL})`}.{" "}
                <button type="button" onClick={checkHealth} className="text-blue-600 hover:underline dark:text-blue-400">
                  Retry
                </button>
              </>
            )}
            {h && ffState === "downloading" && (
              <span className="inline-flex items-center gap-2">
                <span className="size-3 animate-spin rounded-full border-2 border-current border-r-transparent" />
                Downloading ffmpeg (first launch only)
                {h.ffmpeg_progress != null ? `… ${Math.round(h.ffmpeg_progress)}%` : "…"}
              </span>
            )}
            {h && (ffState === "error" || ffState === "missing") && (
              <>
                <span className="text-red-600 dark:text-red-400">{h.ffmpeg_message ?? "ffmpeg isn't available."}</span>{" "}
                <button type="button" onClick={retryFfmpeg} className="text-blue-600 hover:underline dark:text-blue-400">
                  Retry
                </button>
              </>
            )}
            {h &&
              ok &&
              `ffmpeg ${h.ffmpeg ?? ""} · ${
                h.hardware
                  ? `hardware encoding (${ENCODER_NAMES[h.encoder ?? ""] ?? h.encoder ?? "available"})`
                  : "software encoding only"
              }`}
          </p>

          {/* Add */}
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={btnCls} onClick={addFilesDialog} disabled={!ok || Boolean(adding)}>
              Add files…
            </button>
            {workbench && (
              <>
                <button type="button" className={btnCls} onClick={addFolderDialog} disabled={!ok || Boolean(adding)}>
                  Add folder…
                </button>
                <Check checked={recursive} onChange={setRecursive}>
                  Include subfolders
                </Check>
              </>
            )}
            {!workbench && <span className="text-xs text-zinc-500">or drop files here</span>}
            <input
              ref={fileInput}
              type="file"
              multiple
              accept={MEDIA_EXTS.map((e) => "." + e).join(",")}
              onChange={onFileInput}
              className="hidden"
              tabIndex={-1}
            />
            {adding && <span className="text-xs text-zinc-500">{adding}</span>}
            {files.length > 0 && (
              <button
                type="button"
                onClick={clearFiles}
                className="ml-auto text-xs text-blue-600 hover:underline dark:text-blue-400"
              >
                Clear list
              </button>
            )}
          </div>

          {files.length > 0 && (
            <div className="grid gap-4 md:grid-cols-2">
              <FileList
                files={files}
                selected={selected}
                onSelect={setSelected}
                onRemove={removeFile}
                ranges={ranges}
                skipped={skipped}
              />
              {selectedFile ? (
                <Preview
                  key={selectedFile.path}
                  file={selectedFile}
                  range={ranges[selectedFile.path] ?? { start: null, end: null }}
                  onRange={(r) => setRanges((prev) => ({ ...prev, [selectedFile.path]: r }))}
                />
              ) : (
                <div />
              )}
            </div>
          )}

          <OpOptions op={op} setOp={setOp} opts={opts} setOpts={setOpts} presets={presets} hardware={hardware} />

          <div className="flex flex-wrap items-end gap-3">
            <Field
              label="Save to"
              hint={
                output === "same" && allUploaded
                  ? "Uploaded files are saved to Downloads."
                  : output === "custom"
                    ? customDir
                    : output === "downloads"
                      ? (downloadsDir ?? undefined)
                      : undefined
              }
            >
              <Select
                value={output}
                onChange={chooseOutput}
                options={[
                  { value: "same", label: "Same folder as original" },
                  ...(downloadsDir ? [{ value: "downloads" as const, label: "Downloads" }] : []),
                  ...(workbench ? [{ value: "custom" as const, label: customDir ? `Choose… (${baseName(customDir)})` : "Choose…" }] : []),
                ]}
              />
            </Field>
            {output === "custom" && workbench && (
              <button type="button" className={btnCls} onClick={() => chooseOutput("custom")}>
                Change…
              </button>
            )}
            <button
              type="button"
              onClick={start}
              disabled={!ok || starting || eligible.length === 0}
              className="ml-auto rounded-lg bg-blue-600 px-5 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {starting ? "Starting…" : eligible.length > 1 ? `Start (${eligible.length} files)` : "Start"}
            </button>
          </div>

          {skipped.size > 0 && files.length > 0 && (
            <p className="text-xs text-zinc-500">
              {skipped.size} file{skipped.size > 1 ? "s" : ""} skipped for this operation (
              {need === "video" ? "no video" : need === "audio" ? "no audio" : "unreadable"}).
            </p>
          )}
          {error && (
            <p className="text-sm text-red-600 dark:text-red-400" role="alert">
              {error}
            </p>
          )}
        </div>
      </main>

      <ConvertQueue jobs={jobs} onCancel={cancel} onClear={clearFinished} />
    </div>
  );
}

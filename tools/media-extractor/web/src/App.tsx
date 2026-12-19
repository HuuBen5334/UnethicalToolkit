import { useCallback, useEffect, useRef, useState } from "react";
import ConvertTab from "./components/ConvertTab";
import { DropOverlay } from "./components/convert/ui";
import DownloadForm from "./components/DownloadForm";
import JobList from "./components/JobList";
import Tabs from "./components/Tabs";
import { api, type Job } from "./lib/api";
import { navigate, useRoute } from "./lib/router";
import { sendToConverter } from "./lib/converter";
import { workbench } from "./lib/workbench";

const POLL_MS = 1000;
const isActive = (j: Job) => j.status === "queued" || j.status === "processing";

// Workbench delivers dropped / "Open With" files once a page registers, so
// register exactly once at start (StrictMode runs effects twice in dev).
let bridged = false;

export default function App() {
  const route = useRoute();

  const [jobs, setJobs] = useState<Job[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const jobsRef = useRef(jobs);
  jobsRef.current = jobs;

  // Load the download history (kept in SQLite by the local server) once.
  useEffect(() => {
    let cancelled = false;
    api
      .listDownloads()
      .then((list) => {
        if (cancelled) return;
        setJobs(list.downloads);
        setLoadError(null);
      })
      .catch((err) => {
        if (!cancelled) setLoadError((err as Error).message);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Poll GET /api/downloads/{id} for every job that isn't finished.
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;

    async function tick() {
      const active = jobsRef.current.filter(isActive);
      if (active.length) {
        const results = await Promise.allSettled(active.map((j) => api.getDownload(j.id)));
        if (stopped) return;
        const updates = new Map<string, Job>();
        results.forEach((r) => r.status === "fulfilled" && updates.set(r.value.id, r.value));
        if (updates.size) setJobs((prev) => prev.map((j) => updates.get(j.id) ?? j));
      }
      if (!stopped) timer = setTimeout(tick, POLL_MS);
    }

    timer = setTimeout(tick, POLL_MS);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, []);

  const onCreated = useCallback((created: Job[]) => {
    setJobs((prev) => [...created, ...prev.filter((j) => !created.some((c) => c.id === j.id))]);
  }, []);

  const [wbDragging, setWbDragging] = useState(false);
  useEffect(() => {
    if (!workbench || bridged) return;
    bridged = true;
    workbench.onOpenFiles((paths) => {
      setWbDragging(false);
      if (!paths?.length) return;
      sendToConverter({ paths });
      navigate("/convert");
    });
    workbench.onDrag((state) => setWbDragging(state === "enter"));
  }, []);

  const converting = route === "/convert";

  return (
    <div className="min-h-screen bg-zinc-50 px-4 py-10 text-zinc-900 dark:bg-zinc-950 dark:text-zinc-100">
      {wbDragging && <DropOverlay />}
      <div className={`mx-auto space-y-6 ${converting ? "max-w-3xl" : "max-w-xl"}`}>
        <header>
          <button type="button" onClick={() => navigate("/")} className="text-left">
            <h1 className="text-2xl font-bold tracking-tight">Media Extractor</h1>
          </button>
          <p className="text-sm text-zinc-500">
            {converting
              ? "Convert, compress, trim, extract audio or make GIFs from files on this computer."
              : "Download a video link as MP3 audio or MP4 video."}
          </p>
        </header>

        {!converting && (
          <main className="rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-900">
            <Tabs route="/" />
            <DownloadForm onCreated={onCreated} />
          </main>
        )}

        {/* Stays mounted across tab switches so its file list and queue survive. */}
        <ConvertTab route={route} />

        {route === "/" && (
          <section className="space-y-3">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-zinc-500">Downloads</h2>
            {loadError ? (
              <p className="text-sm text-red-600 dark:text-red-400">{loadError}</p>
            ) : (
              <JobList jobs={jobs} />
            )}
            <p className="text-xs text-zinc-500">Finished files are kept for a day: use Download to save a copy.</p>
          </section>
        )}
      </div>
    </div>
  );
}

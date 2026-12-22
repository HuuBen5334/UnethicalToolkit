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
const LOAD_RETRY_MS = 5000;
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

  // Load the download history (kept in SQLite by the local server) once; retry until it works.
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;

    async function load() {
      try {
        const { downloads } = await api.listDownloads();
        if (stopped) return;
        // Keep downloads added while the list was loading.
        setJobs((prev) => [...prev.filter((j) => !downloads.some((d) => d.id === j.id)), ...downloads]);
        setLoadError(null);
      } catch (err) {
        if (stopped) return;
        setLoadError((err as Error).message);
        timer = setTimeout(load, LOAD_RETRY_MS);
      }
    }

    load();
    return () => {
      stopped = true;
      clearTimeout(timer);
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
    <div className="flex min-h-screen flex-col wide:h-screen">
      {wbDragging && <DropOverlay />}
      <header className="flex flex-none items-center gap-4 border-b border-line px-4 py-2">
        <h1 className="text-l font-semibold">Media Extractor</h1>
        <Tabs route={route} />
      </header>

      {!converting && (
        <main className="min-h-0 flex-1 overflow-y-auto">
          <div className="flex max-w-copy flex-col gap-8 px-4 py-6 wide:px-6">
            <DownloadForm onCreated={onCreated} />
            <section aria-labelledby="downloads-h" className="flex flex-col gap-2">
              <div className="flex items-baseline justify-between gap-3">
                <h2 id="downloads-h" className="text-m font-semibold">
                  Downloads
                </h2>
                <p className="text-s text-ink-3">Files are kept for a day</p>
              </div>
              {loadError && (
                <p role="alert" className="text-danger">
                  Couldn't load your downloads: {loadError}
                </p>
              )}
              {(!loadError || jobs.length > 0) && <JobList jobs={jobs} />}
            </section>
          </div>
        </main>
      )}

      {/* Stays mounted across tab switches so its file list and queue survive. */}
      <ConvertTab route={route} />
    </div>
  );
}

// A tool: its manifest (tool.json, version 2), its Python environment (set up with
// the bundled uv on first launch), its server process and its page.
// Everything here runs on the UI thread except the blocking work in Task.Run.

using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace Workbench
{
    internal sealed class Manifest
    {
        public string Id, Name, Icon, Python, Requirements, Url, Health;
        public int Order = 100;
        public List<string> Run;
        public Dictionary<string, string> Env = new Dictionary<string, string>();
        public List<string> Opens = new List<string>();
        public bool FileDrops, Autostart;

        public static Manifest Load(string path)
        {
            var d = Json.ParseObject(File.ReadAllText(path, Encoding.UTF8));
            if (d == null) return null;
            var m = new Manifest
            {
                Id = d.Str("id"),
                Name = d.Str("name"),
                Icon = d.Str("icon"),
                Python = d.Str("python"),
                Requirements = d.Str("requirements"),
                Url = d.Str("url"),
                Health = d.Str("health"),
                Order = (int)(d.Num("order") ?? 100),
                Run = d.StrList("run"),
                Opens = d.StrList("opens") ?? new List<string>(),
                FileDrops = d.Bool("fileDrops"),
                Autostart = d.Bool("autostart"),
            };
            if (d.Obj("env") is Dictionary<string, object> env)
                foreach (var kv in env)
                    if (kv.Value != null && !(kv.Value is IDictionary) && !(kv.Value is object[]))
                        m.Env[kv.Key] = kv.Value is bool b ? (b ? "1" : "0") : Convert.ToString(kv.Value,
                            System.Globalization.CultureInfo.InvariantCulture);
            if (string.IsNullOrWhiteSpace(m.Id) || string.IsNullOrWhiteSpace(m.Name) || string.IsNullOrEmpty(m.Url))
                return null;
            if (m.Id.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || m.Id.Trim('.').Length == 0) return null;
            return m;
        }
    }

    internal enum ToolState { Stopped, Starting, Running, Stopping, Failed }

    internal sealed class Tool
    {
        public readonly Manifest M;
        public readonly string Dir;
        public readonly Uri Url, Health;
        public readonly HashSet<string> Opens;
        public readonly Image Icon;
        public bool Dirty;  // the page has unsaved changes (workbench.setDirty)
        public bool External { get; private set; }  // was already running: not ours to stop

        private ToolState state = ToolState.Stopped;
        private ChildProcess child;             // uv during setup, then the tool's server
        private RegisteredWaitHandle exitWait;
        private CancellationTokenSource startCts;
        private Task stopping;
        private ToolPage page;

        public event Action Changed;
        public Func<ToolPage> PageFactory;      // set by the window

        public Tool(string manifestPath)
        {
            M = Manifest.Load(manifestPath) ?? throw new InvalidDataException("Not a valid tool.json");
            Dir = Path.GetDirectoryName(Path.GetFullPath(manifestPath));
            Url = new Uri(M.Url);
            Health = Uri.TryCreate(M.Health ?? "", UriKind.Absolute, out var h) ? h : Url;
            Opens = new HashSet<string>(M.Opens.Select(Paths.NormExt).Where(e => e.Length > 0));
            if (!string.IsNullOrEmpty(M.Icon))
            {
                try
                {
                    string p = Path.GetFullPath(Path.Combine(Dir, M.Icon));
                    if (p.StartsWith(Dir + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) && File.Exists(p))
                        using (var img = Image.FromFile(p)) Icon = new Bitmap(img);  // don't keep the file open
                }
                catch (Exception) { }
            }
        }

        public override string ToString() => M.Name;  // accessible name in the sidebar

        public ToolState State
        {
            get => state;
            private set { if (state != value) { state = value; Changed?.Invoke(); } }
        }

        public ToolPage Page => page ?? (page = PageFactory());
        public bool HasPage => page != null;

        public string LogPath => Path.Combine(Paths.Logs, M.Id + ".log");
        private string EnvDir => Path.Combine(Paths.Envs, M.Id);
        private string StampPath => Path.Combine(EnvDir, ".workbench-stamp");
        private string PythonExe => Path.Combine(EnvDir, "Scripts", "python.exe");

        /// Stop is possible (the window's menus and the sidebar menu).
        public bool CanStop => !External && (State == ToolState.Starting || State == ToolState.Running);
        public bool Busy => State == ToolState.Starting || State == ToolState.Stopping;

        // ---------------------------------------------------------------- start

        public async void Start()
        {
            if (State != ToolState.Stopped && State != ToolState.Failed) return;
            var cts = new CancellationTokenSource();
            startCts = cts;
            External = false;
            State = ToolState.Starting;
            Dirty = false;
            Page.ShowStatus($"Starting {M.Name}…", spinner: true);
            bool Current() => startCts == cts && !cts.IsCancellationRequested && State == ToolState.Starting;
            try
            {
                Directory.CreateDirectory(Paths.Logs);
                // Already running (started outside Workbench): use it, but don't stop it.
                if (await Task.Run(() => Http(Health, "GET", 1000)) == 200)
                {
                    if (!Current()) return;
                    External = true;
                    AppendLog("already running: using it");
                    State = ToolState.Running;
                    Page.Load(Url);
                    return;
                }
                if (!Current()) return;
                if (M.Python != null && NeedsSetup())
                {
                    string title = $"Setting up {M.Name}… (first launch, about a minute)";
                    Page.ShowStatus(title, spinner: true, log: LogTail());
                    using (var timer = new System.Windows.Forms.Timer { Interval = 500 })
                    {
                        timer.Tick += (s, e) => { if (Current()) Page.ShowStatus(title, spinner: true, log: LogTail()); };
                        timer.Start();
                        string err = await Task.Run(() => Setup(cts.Token));
                        timer.Stop();
                        if (!Current()) return;
                        if (err != null)
                        {
                            State = ToolState.Failed;
                            Page.ShowStatus($"Couldn't set up {M.Name}.", err, log: LogTail(), retry: true);
                            return;
                        }
                    }
                    Page.ShowStatus($"Starting {M.Name}…", spinner: true);
                }

                var proc = await Task.Run(() => Launch());
                if (!Current()) { await Task.Run(() => StopProcess(proc)); return; }
                SetChild(proc);
                bool ok = await Task.Run(() => WaitHealthy(proc, cts.Token));
                if (!Current()) return;
                if (ok)
                {
                    State = ToolState.Running;
                    Watch(proc);
                    Page.Load(Url);
                }
                else
                {
                    var code = proc.ExitCode;
                    await Task.Run(() => StopProcess(proc));
                    if (!Current()) return;
                    TakeChild();
                    State = ToolState.Failed;
                    Page.ShowStatus($"{M.Name} couldn't start.",
                        (code != null ? $"It exited with code {code}.\n" : "It didn't answer within 3 minutes.\n") +
                        $"Log: {LogPath}\nPress Ctrl+R to try again.", log: LogTail(), retry: true);
                }
            }
            catch (Exception e)
            {
                AppLog.Write($"{M.Id}: start failed: {e}");
                if (!Current()) return;
                var proc = TakeChild();
                if (proc != null) await Task.Run(() => StopProcess(proc));
                if (!Current()) return;
                State = ToolState.Failed;
                Page.ShowStatus($"{M.Name} couldn't start.", $"{e.Message}\nLog: {LogPath}", log: LogTail(), retry: true);
            }
        }

        private void SetChild(ChildProcess p) { lock (this) child = p; }

        private ChildProcess TakeChild()
        {
            lock (this)
            {
                var p = child;
                child = null;
                exitWait?.Unregister(null);
                exitWait = null;
                return p;
            }
        }

        // The server died on its own while it was running.
        private void Watch(ChildProcess proc)
        {
            var ui = SynchronizationContext.Current;
            lock (this)
            {
                exitWait = ThreadPool.RegisterWaitForSingleObject(proc.ExitHandle, (st, timedOut) => ui.Post(o =>
                {
                    if (child != proc || State != ToolState.Running) return;
                    var code = proc.ExitCode;
                    TakeChild();
                    proc.Dispose();
                    Dirty = false;
                    State = ToolState.Failed;
                    Page.ShowStatus($"{M.Name} stopped unexpectedly.",
                        $"Exit code {code?.ToString() ?? "unknown"}. Log: {LogPath}\nPress Ctrl+R to start it again.",
                        log: LogTail(), retry: true);
                }, null), null, Timeout.Infinite, true);
            }
        }

        // ---------------------------------------------------------------- setup (uv)

        /// SHA-256 of requirements.txt's bytes followed by the "python" value (UTF-8), hex.
        private string Fingerprint()
        {
            using (var sha = SHA256.Create())
            {
                var bytes = new List<byte>();
                if (!string.IsNullOrEmpty(M.Requirements))
                    bytes.AddRange(File.ReadAllBytes(Path.Combine(Dir, M.Requirements)));
                bytes.AddRange(Encoding.UTF8.GetBytes(M.Python ?? ""));
                return string.Concat(sha.ComputeHash(bytes.ToArray()).Select(b => b.ToString("x2")));
            }
        }

        private bool NeedsSetup()
        {
            try
            {
                return !File.Exists(PythonExe) || !File.Exists(StampPath) ||
                       File.ReadAllText(StampPath).Trim() != Fingerprint();
            }
            catch (Exception) { return true; }
        }

        /// Creates DATA\envs\<id> and installs the requirements. null = success, else the error.
        private string Setup(CancellationToken token)
        {
            string uv = Paths.Uv;
            if (!File.Exists(uv) && Path.IsPathRooted(uv)) return $"uv is missing: {uv}. Reinstall Workbench.";
            string stamp;
            try { stamp = Fingerprint(); }
            catch (Exception e) { return $"Can't read {M.Requirements}: {e.Message}"; }

            AppendLog($"setup: Python {M.Python}");
            var env = BaseEnvironment();
            env["UV_CACHE_DIR"] = Paths.UvCache;
            env["UV_PYTHON_INSTALL_DIR"] = Paths.Pythons;
            env["UV_PYTHON_PREFERENCE"] = "only-managed";  // never the user's own Python
            env["UV_NO_PROGRESS"] = "1";
            env["NO_COLOR"] = "1";
            try
            {
                Directory.CreateDirectory(Paths.UvCache);
                Directory.CreateDirectory(Paths.Envs);
                Directory.CreateDirectory(Paths.Pythons);
                if (Directory.Exists(EnvDir)) Directory.Delete(EnvDir, true);  // stale: start clean
            }
            catch (Exception e) { return $"Can't prepare {EnvDir}: {e.Message}"; }

            // uv only downloads Python. It also adds a cpython-3.12-… junction to the newest
            // 3.12.N folder, and some PCs refuse to follow junctions a normal user made
            // (os error 448, "untrusted mount point"). So the venv is built from the real
            // folder with Python's own venv module, and the junctions are removed.
            RemovePythonLinks();
            string err = RunStep(new List<string> { uv, "python", "install", "--no-bin", "--no-registry", M.Python },
                                 "Downloading Python", env, token);
            RemovePythonLinks();
            string basePython = RealPython(M.Python);
            if (basePython == null)
                return err ?? $"Python {M.Python} was not found in {Paths.Pythons} after the download.";
            if (err != null) AppendLog($"setup: continuing with {basePython}");

            err = RunStep(new List<string> { basePython, "-m", "venv", "--without-pip", EnvDir },
                          "Creating the Python environment", env, token);
            if (err != null) return err;
            if (!string.IsNullOrEmpty(M.Requirements))
            {
                err = RunStep(new List<string> { uv, "pip", "install", "--python", PythonExe, "-r",
                                                 Path.Combine(Dir, M.Requirements) },
                              "Installing packages", env, token);
                if (err != null) return err;
            }
            try { File.WriteAllText(StampPath, stamp); }  // only on success
            catch (Exception e) { return $"Can't write {StampPath}: {e.Message}"; }
            AppendLog("setup: done");
            return null;
        }

        /// Runs one setup command to the end. null = success, else the error for the pane.
        private string RunStep(List<string> argv, string what, Dictionary<string, string> env, CancellationToken token)
        {
            if (token.IsCancellationRequested) return "Cancelled.";
            AppendLog($"setup: {what}");
            ChildProcess p;
            try { p = ChildProcess.Start(argv, Dir, env, LogPath); }
            catch (Exception e) { return e.Message; }
            SetChild(p);
            try
            {
                while (!p.WaitForExit(200))
                    if (token.IsCancellationRequested) return "Cancelled.";
                int code = p.ExitCode ?? -1;
                return code == 0 ? null
                    : $"{what} failed (exit code {code}). Check your internet connection, then Retry. Show log has the details.";
            }
            finally
            {
                lock (this) if (child == p) child = null;
                p.Dispose();
            }
        }

        /// Deletes the junctions in DATA\python (only the links; what they point to stays).
        private void RemovePythonLinks()
        {
            try
            {
                foreach (var d in Directory.GetDirectories(Paths.Pythons))
                {
                    try
                    {
                        if ((File.GetAttributes(d) & FileAttributes.ReparsePoint) != 0)
                            Directory.Delete(d, false);
                    }
                    catch (Exception e) { AppendLog($"setup: can't remove link {d}: {e.Message}"); }
                }
            }
            catch (Exception) { /* folder missing: nothing to remove */ }
        }

        /// python.exe in the newest real DATA\python\cpython-<version>.N-… folder, or null.
        private static string RealPython(string version)
        {
            string best = null;
            Version bestV = null;
            string[] dirs;
            try { dirs = Directory.GetDirectories(Paths.Pythons, $"cpython-{version}.*"); }
            catch (Exception) { return null; }
            foreach (var d in dirs)
            {
                try { if ((File.GetAttributes(d) & FileAttributes.ReparsePoint) != 0) continue; }
                catch (Exception) { continue; }
                var parts = Path.GetFileName(d).Split('-');      // cpython-3.12.16-windows-x86_64-none
                if (parts.Length < 3 || !parts[2].StartsWith("windows", StringComparison.OrdinalIgnoreCase)) continue;
                if (!Version.TryParse(parts[1], out var v)) continue;  // skips 3.12.16+freethreaded
                var exe = Path.Combine(d, "python.exe");
                if (!File.Exists(exe)) continue;
                if (bestV == null || v > bestV) { bestV = v; best = exe; }
            }
            return best;
        }

        // ---------------------------------------------------------------- run

        private Dictionary<string, string> BaseEnvironment()
        {
            var env = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (DictionaryEntry kv in Environment.GetEnvironmentVariables())
                env[(string)kv.Key] = (string)kv.Value;
            // A Python of the user's own must not leak into the tool's environment.
            foreach (var k in env.Keys.ToList())
                if (k.StartsWith("UV_", StringComparison.OrdinalIgnoreCase) ||
                    k.Equals("VIRTUAL_ENV", StringComparison.OrdinalIgnoreCase) ||
                    k.Equals("PYTHONHOME", StringComparison.OrdinalIgnoreCase) ||
                    k.Equals("PYTHONPATH", StringComparison.OrdinalIgnoreCase))
                    env.Remove(k);
            // No __pycache__ in the install folder (it may be read-only).
            env["PYTHONPYCACHEPREFIX"] = Paths.PyCache;
            return env;
        }

        private ChildProcess Launch()
        {
            if (M.Run == null || M.Run.Count == 0) throw new InvalidDataException("tool.json has no \"run\" command.");
            var argv = M.Run.Select(a => a.Replace("{python}", PythonExe)).ToList();
            var env = BaseEnvironment();
            foreach (var kv in M.Env) env[kv.Key] = kv.Value;
            env["WORKBENCH"] = "1";
            env["WORKBENCH_DATA_DIR"] = Paths.ToolData(M.Id);
            env["WORKBENCH_BIN_DIR"] = Paths.Bin;
            env["PYTHONUNBUFFERED"] = "1";
            // The env's Scripts first, so its pip-installed programs (deno…) are found.
            string scripts = Path.GetDirectoryName(PythonExe);
            env["PATH"] = scripts + (env.TryGetValue("PATH", out var path) && path.Length > 0 ? ";" + path : "");
            Directory.CreateDirectory(Paths.ToolData(M.Id));
            Directory.CreateDirectory(Paths.Bin);
            AppendLog("run: " + string.Join(" ", argv.Select(ChildProcess.QuoteArg)));
            return ChildProcess.Start(argv, Dir, env, LogPath);
        }

        private bool WaitHealthy(ChildProcess proc, CancellationToken token)
        {
            var deadline = DateTime.UtcNow.AddMinutes(3);
            while (DateTime.UtcNow < deadline && !token.IsCancellationRequested)
            {
                if (proc.HasExited) return false;
                if (Http(Health, "GET", 2000) == 200) return true;
                if (token.WaitHandle.WaitOne(100)) return false;
            }
            return false;
        }

        /// The HTTP status code, or 0 if there was no answer.
        private static int Http(Uri u, string method, int timeoutMs)
        {
            if (!Listening(u)) return 0;
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(u);
                req.Method = method;
                req.Proxy = null;
                req.KeepAlive = false;
                req.Timeout = req.ReadWriteTimeout = timeoutMs;
                if (method == "POST")
                {
                    var body = Encoding.UTF8.GetBytes("{}");
                    req.ContentType = "application/json";
                    req.Headers["X-Media-Converter"] = "1";  // Media Extractor's CSRF guard; others ignore it
                    req.ContentLength = body.Length;
                    using (var s = req.GetRequestStream()) s.Write(body, 0, body.Length);
                }
                using (var r = (HttpWebResponse)req.GetResponse()) return (int)r.StatusCode;
            }
            catch (WebException e) when (e.Response is HttpWebResponse r)
            {
                using (r) return (int)r.StatusCode;
            }
            catch (Exception) { return 0; }
        }

        /// Whether something accepts connections on a local URL's port. Windows retries a refused
        /// connection for about 1 s before giving up, so a tool that isn't listening yet would make
        /// every check wait that long; a connect that hasn't succeeded in 150 ms counts as "not yet".
        private static bool Listening(Uri u)
        {
            if (!u.IsLoopback) return true;
            using (var c = new TcpClient(u.HostNameType == UriHostNameType.IPv6 ? AddressFamily.InterNetworkV6
                                                                                 : AddressFamily.InterNetwork))
            {
                try { return c.ConnectAsync(u.Host, u.Port).Wait(150) && c.Connected; }
                catch (Exception) { return false; }
            }
        }

        // ---------------------------------------------------------------- stop

        /// Graceful stop, then the whole tree after 5 s.
        private void StopProcess(ChildProcess p)
        {
            if (p == null) return;
            try
            {
                if (!p.HasExited)
                {
                    // POST /api/shutdown (every tool offers it); if it isn't answered, CTRL_BREAK.
                    // 5 s in all, then the whole tree is killed.
                    var deadline = DateTime.UtcNow.AddSeconds(5);
                    int code = Http(new Uri(Url, "/api/shutdown"), "POST", 2000);
                    if (code < 200 || code >= 300) p.SendCtrlBreak();
                    p.WaitForExit((int)Math.Max(0, (deadline - DateTime.UtcNow).TotalMilliseconds));
                }
            }
            catch (Exception e) { AppLog.Write($"{M.Id}: stop: {e.Message}"); }
            finally { p.Dispose(); }  // kills whatever is left
        }

        /// Stops the tool (setup or server) and everything it started.
        public Task StopAsync(bool quitting = false)
        {
            if (State == ToolState.Stopping && stopping != null) return stopping;
            if (!CanStop) return Task.CompletedTask;
            return stopping = StopCore(quitting);
        }

        private async Task StopCore(bool quitting)
        {
            startCts?.Cancel();
            State = ToolState.Stopping;
            if (!quitting) Page.ShowStatus($"Stopping {M.Name}…", spinner: true);
            var proc = TakeChild();
            AppendLog("stop");
            await Task.Run(() => StopProcess(proc));
            Dirty = false;  // its unsaved changes are gone with it
            stopping = null;
            State = ToolState.Stopped;
            if (!quitting) Page.ShowStatus($"{M.Name} is stopped.", "Press Ctrl+R to start it.");
        }

        /// Quitting during a Windows shutdown: no time to be graceful.
        public void Kill()
        {
            startCts?.Cancel();
            TakeChild()?.Dispose();
        }

        public async void ReloadOrStart()
        {
            switch (State)
            {
                case ToolState.Running when External:
                    // Not ours: if it has gone away, start our own.
                    if (await Task.Run(() => Http(Health, "GET", 1000)) == 200) { Reload(); break; }
                    if (State != ToolState.Running || !External) break;
                    External = false;
                    State = ToolState.Stopped;
                    Start();
                    break;
                case ToolState.Running: Reload(); break;
                case ToolState.Stopped: case ToolState.Failed: Start(); break;
            }
        }

        private void Reload()
        {
            if (!Dialogs.ConfirmDiscard(Page.FindForm(), new[] { this }, "Reload")) return;
            if (State != ToolState.Running) return;  // it stopped while the question was up
            Dirty = false;
            Page.Load(Url);
        }

        /// Files for this tool (dropped on it, or opened with Workbench): start it if
        /// needed; the page gets them once it has called workbench.onOpenFiles.
        public void Open(IList<string> paths)
        {
            if (State == ToolState.Stopped || State == ToolState.Failed) Start();
            Page.QueueOpen(paths);
        }

        // ---------------------------------------------------------------- helpers

        public bool SameOrigin(Uri u)
        {
            if (u == null || !u.IsAbsoluteUri) return false;
            bool Local(string h) => h == "localhost" || h == "127.0.0.1";
            string a = u.Host.ToLowerInvariant(), b = Url.Host.ToLowerInvariant();
            return u.Scheme == Url.Scheme && u.Port == Url.Port && (a == b || (Local(a) && Local(b)));
        }

        public bool SameOrigin(string url) => Uri.TryCreate(url, UriKind.Absolute, out var u) && SameOrigin(u);

        /// "http://127.0.0.1:47653"
        public string Origin => Url.GetLeftPart(UriPartial.Authority);

        private void AppendLog(string what) => ChildProcess.AppendToLog(LogPath,
            $"\r\n=== {DateTime.Now:yyyy-MM-dd HH:mm:ss} {what}\r\n");

        /// The last lines of the log, for the setup and error panes.
        public string LogTail(int lines = 14)
        {
            try
            {
                using (var f = new FileStream(LogPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    long start = Math.Max(0, f.Length - 8192);
                    f.Seek(start, SeekOrigin.Begin);
                    var buf = new byte[f.Length - start];
                    int n = 0;
                    while (n < buf.Length) { int r = f.Read(buf, n, buf.Length - n); if (r <= 0) break; n += r; }
                    string text = Encoding.UTF8.GetString(buf, 0, n);
                    text = System.Text.RegularExpressions.Regex.Replace(text, @"\x1b\[[0-9;?]*[A-Za-z]", "");
                    var all = text.Replace("\r\n", "\n").Split('\n', '\r')
                                  .Where(l => l.Trim().Length > 0).ToList();
                    if (start > 0 && all.Count > 0) all.RemoveAt(0);  // probably a partial line
                    return string.Join("\r\n", all.Skip(Math.Max(0, all.Count - lines)));
                }
            }
            catch (Exception) { return ""; }
        }
    }
}

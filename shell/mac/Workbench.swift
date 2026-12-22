// Workbench: one window, a sidebar of tools. Each tool is a folder with a
// tool.json (manifest v2, see docs/ARCHITECTURE.md). The first time a tool is
// opened, Workbench sets up its Python environment with the bundled uv, starts
// its server in its own process group, and shows its page. It saves the page's
// downloads, gives the page native file pickers and file drops (window.workbench),
// and stops every tool it started when the window closes or you quit.

import AppKit
import CryptoKit
import Darwin
import PDFKit
import UniformTypeIdentifiers
import WebKit

// MARK: - Manifest and tool

struct Manifest: Decodable {
    let id: String
    let name: String
    let symbol: String?       // SF Symbol for the sidebar
    let icon: String?         // Windows sidebar icon (unused on the Mac)
    let order: Int?
    let python: String?       // Python version uv installs for the tool (default 3.12)
    let requirements: String? // relative to the tool folder (default requirements.txt)
    let run: [String]         // argv; "{python}" = the tool env's python; cwd = tool folder
    let env: [String: String]?
    let url: String           // page shown in the window (served on 127.0.0.1/localhost)
    let health: String?       // polled until it answers 200 (default: url)
    let autostart: Bool?      // start when Workbench opens instead of on first use
    let opens: [String]?      // file extensions this tool opens ("Open With → Workbench")
    let fileDrops: Bool?      // Workbench handles file drops and gives the page real paths
}

enum ToolState: String { case stopped, starting, running, stopping, failed }

let home = URL(fileURLWithPath: NSHomeDirectory())
let logDir = home.appendingPathComponent("Library/Logs/Workbench")
/// Environments, uv's cache and Pythons, and each tool's data.
let dataDir = home.appendingPathComponent("Library/Application Support/Workbench")
let resourcesDir = Bundle.main.resourceURL ?? Bundle.main.bundleURL

/// The bundled uv (Contents/Resources/bin/uv); for development, WORKBENCH_UV or a uv on PATH.
var uvPath: String? {
    let fm = FileManager.default
    var candidates = [resourcesDir.appendingPathComponent("bin/uv").path]
    if let e = ProcessInfo.processInfo.environment["WORKBENCH_UV"], !e.isEmpty { candidates.insert(e, at: 0) }
    candidates += searchPath.map { "\($0)/uv" }
    return candidates.first { fm.isExecutableFile(atPath: $0) }
}

/// PATH for tools: Homebrew first (apps opened from Finder get a minimal PATH).
var searchPath: [String] {
    var dirs = ["/opt/homebrew/bin", "/usr/local/bin"]
    let path = ProcessInfo.processInfo.environment["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
    for d in path.split(separator: ":").map(String.init) where !d.isEmpty && !dirs.contains(d) { dirs.append(d) }
    return dirs
}

/// "PDF", ".pdf" → "pdf"
func normExt(_ s: String) -> String { s.trimmingCharacters(in: CharacterSet(charactersIn: ". ")).lowercased() }

/// A value as a JavaScript literal (JSON).
func jsonArg(_ v: Any?) -> String {
    guard let v, let d = try? JSONSerialization.data(withJSONObject: [v], options: [.withoutEscapingSlashes]),
          let j = String(data: d, encoding: .utf8) else { return "null" }
    return String(j.dropFirst().dropLast())
}

// MARK: - Child processes: each in its own process group

/// Starts `argv` (argv[0] an absolute path) in a new process group, stdin from
/// /dev/null, stdout and stderr appended to `log`. Returns the pid (= the group id).
func spawnGroup(_ argv: [String], cwd: URL, env: [String: String], log: URL) throws -> pid_t {
    let fd = open(log.path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0o644)
    guard fd >= 0 else { throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno)) }
    defer { close(fd) }

    var fa: posix_spawn_file_actions_t?
    posix_spawn_file_actions_init(&fa)
    defer { posix_spawn_file_actions_destroy(&fa) }
    posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0)
    posix_spawn_file_actions_adddup2(&fa, fd, 1)
    posix_spawn_file_actions_adddup2(&fa, fd, 2)
    posix_spawn_file_actions_addchdir_np(&fa, cwd.path)

    var attr: posix_spawnattr_t?
    posix_spawnattr_init(&attr)
    defer { posix_spawnattr_destroy(&attr) }
    posix_spawnattr_setpgroup(&attr, 0)  // its own group: stop signals the whole tree
    // Default signal handling (Workbench ignores SIGTERM/SIGINT itself), nothing blocked,
    // and no file descriptor of Workbench's leaks into the child.
    var all = sigset_t(), none = sigset_t()
    sigfillset(&all)
    sigemptyset(&none)
    posix_spawnattr_setsigdefault(&attr, &all)
    posix_spawnattr_setsigmask(&attr, &none)
    posix_spawnattr_setflags(&attr, Int16(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGDEF |
                                          POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_CLOEXEC_DEFAULT))

    let cArgs = argv.map { strdup($0) } + [nil]
    let cEnv = env.map { strdup("\($0.key)=\($0.value)") } + [nil]
    defer { (cArgs + cEnv).forEach { free($0) } }
    var pid: pid_t = 0
    let rc = posix_spawn(&pid, argv[0], &fa, &attr, cArgs, cEnv)
    guard rc == 0 else { throw NSError(domain: NSPOSIXErrorDomain, code: Int(rc)) }
    return pid
}

/// Waits for a child; returns its exit status (128+signal if killed).
func waitChild(_ pid: pid_t) -> Int32 {
    var status: Int32 = 0
    while waitpid(pid, &status, 0) < 0 && errno == EINTR {}
    let sig = status & 0x7f
    return sig == 0 ? (status >> 8) & 0xff : 128 + sig
}

func groupAlive(_ pgid: pid_t) -> Bool { kill(-pgid, 0) == 0 || errno == EPERM }

/// SIGTERM to the group, up to 5 s to exit, then SIGKILL. Blocks; call off the main thread.
func terminateGroup(_ pgid: pid_t) {
    guard pgid > 0, groupAlive(pgid) else { return }
    kill(-pgid, SIGTERM)
    for _ in 0..<50 {
        usleep(100_000)
        if !groupAlive(pgid) { return }
    }
    kill(-pgid, SIGKILL)
}

func appendLog(_ url: URL, _ text: String) {
    try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
    if !FileManager.default.fileExists(atPath: url.path) { FileManager.default.createFile(atPath: url.path, contents: nil) }
    if let h = try? FileHandle(forWritingTo: url) {
        h.seekToEndOfFile()
        h.write(text.data(using: .utf8)!)
        try? h.close()
    }
}

/// The last lines of a log file.
func logTail(_ url: URL, lines: Int = 14) -> String {
    guard let h = try? FileHandle(forReadingFrom: url) else { return "" }
    defer { try? h.close() }
    let size = h.seekToEndOfFile()
    h.seek(toFileOffset: size > 6000 ? size - 6000 : 0)
    let text = String(decoding: h.readDataToEndOfFile(), as: UTF8.self)
    // uv redraws progress with \r: keep only what's after the last one on each line.
    let all = text.split(separator: "\n", omittingEmptySubsequences: false)
        .map { $0.split(separator: "\r").last.map(String.init) ?? "" }
        .filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
    return all.suffix(lines).joined(separator: "\n")
}

struct ToolError: Error { let message: String }

final class Flag: @unchecked Sendable {
    private let lock = NSLock()
    private var v = false
    var value: Bool { lock.lock(); defer { lock.unlock() }; return v }
    func set() { lock.lock(); v = true; lock.unlock() }
}

final class Tool: NSObject {
    let m: Manifest
    let dir: URL
    let url: URL
    let health: URL
    let opens: Set<String>
    var state: ToolState = .stopped { didSet { onChange?() } }
    var onChange: (() -> Void)?
    var startedByUs = false
    var dirty = false         // the page has unsaved changes (workbench.setDirty)
    private(set) lazy var page = ToolPage(tool: self)

    // The process group of the running step (setup or server) and the start
    // generation (bumped by stop, so a start in progress gives up). Guarded by `lock`.
    private let lock = NSLock()
    private var pgid: pid_t = 0
    private var gen = 0
    private var tailTimer: Timer?

    var logURL: URL { logDir.appendingPathComponent("\(m.id).log") }
    var envDir: URL { dataDir.appendingPathComponent("envs/\(m.id)") }
    var envPython: URL { envDir.appendingPathComponent("bin/python") }
    var requirementsURL: URL { dir.appendingPathComponent(m.requirements ?? "requirements.txt") }
    var pythonVersion: String { m.python ?? "3.12" }

    init?(manifestURL: URL) {
        guard let data = try? Data(contentsOf: manifestURL),
              let m = try? JSONDecoder().decode(Manifest.self, from: data),
              !m.run.isEmpty, let url = URL(string: m.url) else { return nil }
        self.m = m
        self.dir = manifestURL.deletingLastPathComponent()
        self.url = url
        self.health = m.health.flatMap(URL.init(string:)) ?? url
        self.opens = Set((m.opens ?? []).map(normExt).filter { !$0.isEmpty })
    }

    private func locked<T>(_ f: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return f() }
    private func current(_ g: Int) -> Bool { locked { gen == g } }

    // MARK: setup: DATA/envs/<id>, made by uv; redone when requirements.txt or python changes

    /// SHA-256 of requirements.txt's bytes followed by the python version.
    var wantedStamp: String {
        var h = SHA256()
        h.update(data: (try? Data(contentsOf: requirementsURL)) ?? Data())
        h.update(data: Data(pythonVersion.utf8))
        return h.finalize().map { String(format: "%02x", $0) }.joined()
    }
    var stampURL: URL { envDir.appendingPathComponent(".workbench-stamp") }

    var needsSetup: Bool {
        let have = (try? String(contentsOf: stampURL, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines)
        return !FileManager.default.isExecutableFile(atPath: envPython.path) || have != wantedStamp
    }

    private var uvEnvironment: [String: String] {
        var env = ProcessInfo.processInfo.environment.filter {
            !$0.key.hasPrefix("UV_") && !["VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONHOME", "PYTHONPATH"].contains($0.key)
        }
        env["PATH"] = searchPath.joined(separator: ":")
        env["UV_CACHE_DIR"] = dataDir.appendingPathComponent("cache/uv").path
        env["UV_PYTHON_INSTALL_DIR"] = dataDir.appendingPathComponent("python").path
        env["UV_PYTHON_PREFERENCE"] = "only-managed"  // never the user's own Python
        env["NO_COLOR"] = "1"
        return env
    }

    /// Runs one step of the setup in its own process group; stop() can kill it.
    private func runStep(_ argv: [String], _ g: Int) throws {
        let shown = ["uv"] + argv.dropFirst().map { $0.contains(" ") ? "'\($0)'" : $0 }
        appendLog(logURL, "$ \(shown.joined(separator: " "))\n")
        let pid = try spawnGroup(argv, cwd: dataDir, env: uvEnvironment, log: logURL)
        let ours: Bool = locked { if gen == g { pgid = pid; return true } else { return false } }
        if !ours { terminateGroup(pid) }
        let status = waitChild(pid)
        locked { if pgid == pid { pgid = 0 } }
        guard current(g) else { throw ToolError(message: "Stopped.") }
        guard status == 0 else { throw ToolError(message: "\(argv[1...2].joined(separator: " ")) failed (exit \(status)).") }
    }

    private func setup(_ g: Int) throws {
        guard let uv = uvPath else { throw ToolError(message: "uv is missing from Workbench.app.") }
        let fm = FileManager.default
        appendLog(logURL, "\n=== \(Date()) setup (uv: \(uv))\n")
        try? fm.removeItem(at: envDir)  // a fresh environment (also after a failed or changed setup)
        try fm.createDirectory(at: envDir.deletingLastPathComponent(), withIntermediateDirectories: true)
        try runStep([uv, "venv", "--python", pythonVersion, envDir.path], g)
        if fm.fileExists(atPath: requirementsURL.path) {
            try runStep([uv, "pip", "install", "--python", envDir.path, "-r", requirementsURL.path], g)
        }
        try (wantedStamp + "\n").write(to: stampURL, atomically: true, encoding: .utf8)
        appendLog(logURL, "=== setup done\n")
    }

    private func startTail() {
        tailTimer?.invalidate()
        tailTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.page.setLog(logTail(self.logURL))
        }
    }
    private func stopTail() { tailTimer?.invalidate(); tailTimer = nil }

    // MARK: lifecycle

    /// The server's argv: "{python}" → the env's python; argv[0] resolved in the tool
    /// folder (if it has a slash) or on PATH.
    private func serverArgv() throws -> [String] {
        var argv = m.run.map { $0.replacingOccurrences(of: "{python}", with: envPython.path) }
        let exe = argv[0]
        if !exe.hasPrefix("/") {
            let found = exe.contains("/") ? [dir.appendingPathComponent(exe).standardizedFileURL.path]
                                          : searchPath.map { "\($0)/\(exe)" }
            guard let path = found.first(where: FileManager.default.isExecutableFile(atPath:)) else {
                throw ToolError(message: "Can't find \(exe).")
            }
            argv[0] = path
        }
        return argv
    }

    private var serverEnvironment: [String: String] {
        var env = ProcessInfo.processInfo.environment.filter {
            !["VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONHOME", "PYTHONPATH"].contains($0.key)
        }
        // The env's bin first (as if activated: console scripts such as deno), then Homebrew.
        env["PATH"] = ([envDir.appendingPathComponent("bin").path] + searchPath).joined(separator: ":")
        env.merge(m.env ?? [:]) { $1 }
        let data = dataDir.appendingPathComponent("data/\(m.id)"), bin = dataDir.appendingPathComponent("bin")
        for d in [data, bin] { try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true) }
        env["WORKBENCH"] = "1"
        env["WORKBENCH_DATA_DIR"] = data.path
        env["WORKBENCH_BIN_DIR"] = bin.path
        env["PYTHONUNBUFFERED"] = "1"
        // Never write __pycache__ into the (signed, possibly read-only) app bundle.
        env["PYTHONPYCACHEPREFIX"] = dataDir.appendingPathComponent("cache/pycache").path
        return env
    }

    private func healthy() -> Bool {
        var req = URLRequest(url: health)
        req.timeoutInterval = 2
        let sem = DispatchSemaphore(value: 0)
        var ok = false
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            ok = (resp as? HTTPURLResponse)?.statusCode == 200
            sem.signal()
        }.resume()
        sem.wait()
        return ok
    }

    func start() {
        guard state == .stopped || state == .failed else { return }
        state = .starting
        startedByUs = true
        let g: Int = locked { gen += 1; return gen }
        page.showMessage("Starting \(m.name)…", spinner: true)
        DispatchQueue.global(qos: .userInitiated).async { self.startWork(g) }
    }

    private func startWork(_ g: Int) {
        let main = { (f: @escaping () -> Void) in
            DispatchQueue.main.async { if self.current(g) && self.state == .starting { f() } }
        }
        let fail = { (title: String, detail: String) in
            main {
                self.stopTail()
                self.state = .failed
                self.page.showMessage(title, detail: detail, log: logTail(self.logURL), actions: true)
            }
        }

        // Already served (e.g. left running by a Workbench that crashed): use it, but it isn't ours to stop.
        if healthy() {
            return main {
                self.startedByUs = false
                self.state = .running
                self.page.load(self.url)
            }
        }

        if needsSetup {
            DispatchQueue.main.async {
                guard self.current(g) else { return }
                self.page.showMessage("Setting up \(self.m.name)…", detail: "First launch, about a minute.",
                                      spinner: true, log: "")
                self.startTail()
            }
            do { try setup(g) } catch let e as ToolError {
                appendLog(logURL, "=== setup failed: \(e.message)\n")
                return fail("\(m.name) couldn't be set up.", e.message)
            } catch {
                appendLog(logURL, "=== setup failed: \(error.localizedDescription)\n")
                return fail("\(m.name) couldn't be set up.", error.localizedDescription)
            }
            main { self.stopTail(); self.page.showMessage("Starting \(self.m.name)…", spinner: true) }
        }

        let pid: pid_t
        do {
            let argv = try serverArgv()
            appendLog(logURL, "\n=== \(Date()) run: \(argv.joined(separator: " "))\n")
            pid = try spawnGroup(argv, cwd: dir, env: serverEnvironment, log: logURL)
        } catch let e as ToolError {
            return fail("\(m.name) couldn't start.", e.message)
        } catch {
            return fail("\(m.name) couldn't start.", error.localizedDescription)
        }
        let ours: Bool = locked { if gen == g { pgid = pid; return true } else { return false } }
        // Reap it, and notice if it exits by itself.
        let exited = Flag()
        Thread.detachNewThread {
            let status = waitChild(pid)
            exited.set()
            DispatchQueue.main.async { self.serverExited(pid, status: status) }
        }
        if !ours { return terminateGroup(pid) }  // stopped while we were spawning it

        // Poll the health URL: every 100 ms, up to 3 minutes.
        let deadline = Date().addingTimeInterval(180)
        var ok = false
        while Date() < deadline && current(g) && !exited.value {
            if healthy() { ok = true; break }
            usleep(100_000)
        }
        if ok {
            main {
                self.state = .running
                self.page.load(self.url)
            }
        } else if current(g) {
            if !exited.value { terminateGroup(pid) }
            fail("\(m.name) couldn't start.", exited.value ? "It exited." : "It didn't answer within 3 minutes.")
        }
    }

    /// The server process ended. Expected while stopping; otherwise it failed or crashed.
    private func serverExited(_ pid: pid_t, status: Int32) {
        let wasOurs: Bool = locked { if pgid == pid { pgid = 0; return true } else { return false } }
        appendLog(logURL, "=== \(Date()) exited (status \(status))\n")
        guard wasOurs, state == .running else { return }  // starting: startWork reports it
        DispatchQueue.global().async { terminateGroup(pid) }  // anything it left behind
        startedByUs = false
        dirty = false
        state = .failed
        page.showMessage("\(m.name) stopped unexpectedly.", detail: "Exit status \(status).",
                         log: logTail(logURL), actions: true)
    }

    func stop(quitting: Bool = false, completion: (() -> Void)? = nil) {
        guard startedByUs, state != .stopping else { completion?(); return }
        let p: pid_t = locked { gen += 1; let p = pgid; pgid = 0; return p }
        stopTail()
        state = .stopping
        if !quitting { page.showMessage("Stopping \(m.name)…", spinner: true) }
        DispatchQueue.global(qos: .userInitiated).async {
            terminateGroup(p)
            DispatchQueue.main.async {
                self.startedByUs = false
                self.dirty = false  // its unsaved changes are gone with it
                self.state = .stopped
                if !quitting {
                    self.page.showMessage("\(self.m.name) is stopped.", detail: "Press ⌘R to start it.")
                }
                completion?()
            }
        }
    }

    func reloadOrStart() {
        switch state {
        case .running:
            guard confirmDiscard([self], verb: "Reload"), state == .running else { return }
            dirty = false
            page.load(url)
        case .stopped, .failed: start()
        default: break
        }
    }

    /// Files for this tool (dropped on it, or opened with Workbench): start it if
    /// needed; the page gets them once it has called workbench.onOpenFiles.
    func open(_ paths: [String]) {
        if state == .stopped || state == .failed { start() }
        page.queueOpen(paths)
    }

    func sameOrigin(_ u: URL) -> Bool {
        let local: Set<String> = ["localhost", "127.0.0.1"]
        let a = u.host ?? "", b = url.host ?? ""
        let hostOK = a == b || (local.contains(a) && local.contains(b))
        func port(_ x: URL) -> Int? { x.port ?? (x.scheme == "https" ? 443 : x.scheme == "http" ? 80 : nil) }
        return hostOK && port(u) == port(url) && u.scheme == url.scheme
    }

    func sameOrigin(_ o: WKSecurityOrigin) -> Bool {
        var c = URLComponents()
        c.scheme = o.protocol
        c.host = o.host
        if o.port != 0 { c.port = o.port }
        guard !o.protocol.isEmpty, !o.host.isEmpty, let u = c.url else { return false }
        return sameOrigin(u)
    }
}

// MARK: - window.workbench, injected into each tool's top-level page

let bridgeJS = #"""
(() => {
  if (window.workbench) return;
  const handler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.workbench;
  if (!handler) return;
  const post = (m) => { try { return handler.postMessage(m); } catch (e) { return Promise.reject(e); } };
  const str = (v) => (v == null ? "" : String(v));
  const list = (v) => (Array.isArray(v) ? v.map(String) : []);
  const callbacks = { openFiles: [], close: [], drag: [] };
  const listen = (what, cb) => {
    if (typeof cb !== "function") throw new TypeError("workbench: the callback must be a function");
    callbacks[what].push(cb);
    if (what !== "drag" && callbacks[what].length === 1) post({ cmd: "listen", what }).catch(() => {});
  };
  const report = (e) => setTimeout(() => { throw e; });
  const wb = {
    version: 1,
    openFiles: (o) => { o = o || {}; return post({ cmd: "openFiles", types: list(o.types), multiple: !!o.multiple, title: str(o.title) }); },
    chooseFolder: (o) => { o = o || {}; return post({ cmd: "chooseFolder", title: str(o.title) }); },
    saveFile: (o) => { o = o || {}; return post({ cmd: "saveFile", suggestedName: str(o.suggestedName), types: list(o.types), directory: str(o.directory) }); },
    reveal: (path) => post({ cmd: "reveal", path: str(path) }).then(() => {}),
    printPDF: (path) => post({ cmd: "printPDF", path: str(path) }).then(() => {}),
    setDirty: (dirty) => { post({ cmd: "setDirty", dirty: !!dirty }).catch(() => {}); },
    onOpenFiles: (cb) => listen("openFiles", cb),
    onCloseRequest: (cb) => listen("close", cb),
    onDrag: (cb) => listen("drag", cb),
  };
  // Called by Workbench; not part of the API.
  const internal = {
    __deliverOpenFiles(paths) {
      if (!callbacks.openFiles.length) return false;
      for (const cb of callbacks.openFiles) { try { cb(paths.slice()); } catch (e) { report(e); } }
      return true;
    },
    __drag(state) {
      for (const cb of callbacks.drag) { try { cb(state); } catch (e) { report(e); } }
    },
    async __closeRequest() {
      for (const cb of callbacks.close) { if (await cb()) return true; }
      return false;
    },
  };
  for (const [k, v] of Object.entries(internal)) Object.defineProperty(wb, k, { value: v });
  Object.defineProperty(window, "workbench", { value: Object.freeze(wb), enumerable: true, configurable: true, writable: false });
})();
"""#

/// Keeps a print job's document alive and answers the page when the print sheet closes.
final class PrintJob: NSObject {
    let doc: PDFDocument
    let done: () -> Void
    init(doc: PDFDocument, done: @escaping () -> Void) { self.doc = doc; self.done = done }
    @objc func printOperationDidRun(_ op: NSPrintOperation, success: Bool, contextInfo: UnsafeMutableRawPointer?) { done() }
}

// MARK: - A tool's page: web view, links, downloads, bridge

final class ToolPage: NSObject, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate,
                      WKScriptMessageHandler, WKScriptMessageHandlerWithReply {
    unowned let tool: Tool
    let web: WKWebView
    private var savedFiles = Set<String>()  // only these can be revealed from the download notice
    private var dest: [ObjectIdentifier: URL] = [:]
    // Bridge. The listener flags are reset whenever a new document loads.
    private var listensOpenFiles = false
    private var listensClose = false
    private var pendingOpen: [String] = []
    private var printJob: PrintJob?

    init(tool: Tool) {
        self.tool = tool
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()  // keeps each tool's cookies (e.g. your job list)
        config.userContentController.addUserScript(
            WKUserScript(source: bridgeJS, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        web = tool.m.fileDrops == true ? DropWebView(frame: .zero, configuration: config)
                                       : WKWebView(frame: .zero, configuration: config)
        super.init()
        config.userContentController.add(WeakHandler(self), name: "workbenchReveal")
        config.userContentController.addScriptMessageHandler(WeakReplyHandler(self), contentWorld: .page, name: "workbench")
        if let drop = web as? DropWebView {
            drop.onDrag = { [weak self] in
                self?.web.evaluateJavaScript("window.workbench && window.workbench.__drag(\(jsonArg($0)))")
            }
            drop.onDrop = { [weak self] in self?.tool.open($0) }
        }
        web.navigationDelegate = self
        web.uiDelegate = self
        web.setValue(false, forKey: "drawsBackground")
        web.autoresizingMask = [.width, .height]
    }

    func load(_ url: URL) { web.load(URLRequest(url: url)) }

    /// Workbench's own status page in the tool's pane. `log`: a box with log lines
    /// (updated by setLog); `actions`: Retry and Show Log buttons.
    func showMessage(_ title: String, detail: String = "", spinner: Bool = false,
                     log: String? = nil, actions: Bool = false) {
        let esc = { (s: String) in
            s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
                .replacingOccurrences(of: ">", with: "&gt;")
        }
        let logBox = log.map { "<pre id=log\($0.isEmpty ? " hidden" : "")>\(esc($0))</pre>" } ?? ""
        let buttons = actions ? """
            <div class=b><button onclick="location.href='workbench-action:retry'">Retry</button>
            <button onclick="location.href='workbench-action:log'">Show Log</button></div>
            """ : ""
        web.loadHTMLString("""
        <html><head><style>
        :root { color-scheme: light dark; font: 13px -apple-system, sans-serif; }
        body { margin:0; height:100vh; display:flex; flex-direction:column; align-items:center;
               justify-content:center; gap:8px; background:Canvas; color:CanvasText; }
        h2 { margin:0; font-size:17px; font-weight:600; } p { margin:0; opacity:.6; text-align:center; }
        pre { margin:8px 0 0; width:min(720px, 86vw); max-height:40vh; overflow:auto; box-sizing:border-box;
              padding:10px 12px; border-radius:8px; background:#8881; font:11px ui-monospace, Menlo, monospace;
              white-space:pre-wrap; word-break:break-all; opacity:.85; }
        .b { display:flex; gap:8px; margin-top:8px; } button { font:inherit; padding:3px 14px; }
        .s { width:22px; height:22px; border:2px solid #8885; border-top-color:#8888;
             border-radius:50%; animation:r .8s linear infinite; }
        @keyframes r { to { transform:rotate(360deg); } }
        </style></head><body>
        \(spinner ? "<div class=s></div>" : "")<h2>\(esc(title))</h2><p>\(esc(detail).replacingOccurrences(of: "\n", with: "<br>"))</p>
        \(logBox)\(buttons)
        </body></html>
        """, baseURL: nil)
    }

    /// New lines for the log box of the status page (during setup).
    func setLog(_ text: String) {
        web.evaluateJavaScript("""
        (() => { const e = document.getElementById('log'); if (!e) return;
          e.hidden = !\(jsonArg(text)); e.textContent = \(jsonArg(text)); e.scrollTop = e.scrollHeight; })()
        """)
    }

    // Only the tool's own page loads here; other links open in the browser.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if url.scheme == "workbench-action" {  // buttons on Workbench's own status page
            if webView.url == nil || webView.url?.scheme == "about" {
                switch url.absoluteString.dropFirst("workbench-action:".count) {
                case "retry": if tool.state == .failed { tool.start() }
                case "log": NSWorkspace.shared.open(tool.logURL)
                default: break
                }
            }
            return decisionHandler(.cancel)
        }
        // The page's own Reload and Back (its right-click menu) ask first, like ⌘R.
        if tool.dirty, [.reload, .backForward].contains(action.navigationType) {
            DispatchQueue.main.async { self.tool.reloadOrStart() }
            return decisionHandler(.cancel)
        }
        if url.scheme == "about" || tool.sameOrigin(url) {
            return decisionHandler(action.shouldPerformDownload ? .download : .allow)
        }
        if (url.scheme == "blob" || url.scheme == "data") && action.shouldPerformDownload {
            return decisionHandler(.download)  // <a download> of something the page made itself
        }
        if url.scheme == "http" || url.scheme == "https" || url.scheme == "mailto" {
            NSWorkspace.shared.open(url)
        }
        decisionHandler(.cancel)
    }

    // target=_blank and window.open: the tool's own pages load here, others open in the browser.
    func webView(_ w: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard let url = action.request.url else { return nil }
        if tool.sameOrigin(url) {
            w.load(action.request)
        } else if url.scheme == "http" || url.scheme == "https" || url.scheme == "mailto" {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    // "Content-Disposition: attachment" or anything the view can't show: save it.
    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let disp = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        decisionHandler(disp.lowercased().hasPrefix("attachment") || !response.canShowMIMEType ? .download : .allow)
    }

    func webView(_ w: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }
    func webView(_ w: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    // A new document: its script has to register its listeners again.
    func webView(_ w: WKWebView, didCommit navigation: WKNavigation!) {
        listensOpenFiles = false
        listensClose = false
    }

    func webView(_ w: WKWebView, didFail n: WKNavigation!, withError e: Error) { loadFailed(e) }
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) { loadFailed(e) }
    private func loadFailed(_ error: Error) {
        let code = (error as NSError).code
        if code == NSURLErrorCancelled || code == 102 { return }  // 102: became a download
        showMessage("Lost connection to \(tool.m.name).", detail: "Press ⌘R to reload.")
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        listensOpenFiles = false
        listensClose = false
        tool.dirty = false  // gone with the page
        if tool.state == .running { load(tool.url) }
    }

    // MARK: alert, confirm, prompt

    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert()
        a.messageText = tool.m.name
        a.informativeText = message
        if let win = w.window { a.beginSheetModal(for: win) { _ in completionHandler() } }
        else { a.runModal(); completionHandler() }
    }

    func webView(_ w: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert()
        a.messageText = tool.m.name
        a.informativeText = message
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Cancel")
        if let win = w.window { a.beginSheetModal(for: win) { completionHandler($0 == .alertFirstButtonReturn) } }
        else { completionHandler(a.runModal() == .alertFirstButtonReturn) }
    }

    func webView(_ w: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let a = NSAlert()
        a.messageText = tool.m.name
        a.informativeText = prompt
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Cancel")
        let rect = NSRect(x: 0, y: 0, width: 300, height: 22)
        let field: NSTextField = prompt.range(of: "password", options: .caseInsensitive) != nil
            ? NSSecureTextField(frame: rect) : NSTextField(frame: rect)
        field.stringValue = defaultText ?? ""
        a.accessoryView = field
        a.window.initialFirstResponder = field
        let done = { (r: NSApplication.ModalResponse) in
            completionHandler(r == .alertFirstButtonReturn ? field.stringValue : nil)
        }
        if let win = w.window { a.beginSheetModal(for: win, completionHandler: done) }
        else { done(a.runModal()) }
    }

    // MARK: downloads → ~/Downloads

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let safe = (suggestedFilename as NSString).lastPathComponent
        let base = (safe as NSString).deletingPathExtension, ext = (safe as NSString).pathExtension
        var url = dir.appendingPathComponent(safe), n = 2
        while FileManager.default.fileExists(atPath: url.path) {
            url = dir.appendingPathComponent(ext.isEmpty ? "\(base) \(n)" : "\(base) \(n).\(ext)")
            n += 1
        }
        dest[ObjectIdentifier(download)] = url
        toast("Downloading “\(url.lastPathComponent)”…", path: nil)
        completionHandler(url)
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let url = dest.removeValue(forKey: ObjectIdentifier(download)) else { return }
        savedFiles.insert(url.path)
        DistributedNotificationCenter.default().post(
            name: Notification.Name("com.apple.DownloadFileFinished"), object: url.path)  // bounces the Dock stack
        toast("Saved “\(url.lastPathComponent)” to Downloads.", path: url.path)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        dest.removeValue(forKey: ObjectIdentifier(download))
        toast("Download failed: \(error.localizedDescription)", path: nil)
    }

    private func toast(_ text: String, path: String?) {
        web.evaluateJavaScript("""
        (() => {
          let t = document.getElementById('__wb_toast');
          if (!t) {
            t = document.createElement('div'); t.id = '__wb_toast';
            t.style.cssText = 'position:fixed;left:50%;bottom:20px;transform:translateX(-50%);z-index:2147483647;' +
              'background:#2b2b2b;color:#f2f2f2;border:1px solid #444;border-radius:8px;padding:8px 12px;' +
              'font:13px -apple-system,sans-serif;box-shadow:0 6px 20px #0007;display:flex;gap:10px;align-items:center;max-width:90vw';
            document.body.appendChild(t);
          }
          t.textContent = ''; const s = document.createElement('span'); s.textContent = \(jsonArg(text)); t.appendChild(s);
          const path = \(jsonArg(path));
          if (path) {
            const b = document.createElement('button'); b.textContent = 'Show in Finder';
            b.style.cssText = 'white-space:nowrap;flex-shrink:0;font:inherit;padding:2px 8px;cursor:pointer';
            b.onclick = () => window.webkit.messageHandlers.workbenchReveal.postMessage(path);
            t.appendChild(b);
          }
          clearTimeout(window.__wbT); window.__wbT = setTimeout(() => t.remove(), path ? 8000 : 60000);
        })();
        """)
    }

    // The download notice's Show in Finder button.
    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let path = message.body as? String, savedFiles.contains(path) else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }

    // MARK: bridge: calls from window.workbench

    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler reply: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
        guard message.frameInfo.isMainFrame, tool.sameOrigin(message.frameInfo.securityOrigin) else {
            return reply(nil, "Workbench: only \(tool.m.name)'s own page can do this.")
        }
        guard let b = message.body as? [String: Any], let cmd = b["cmd"] as? String else {
            return reply(nil, "Workbench: bad message.")
        }
        let str = { (k: String) in (b[k] as? String) ?? "" }
        let exts = ((b["types"] as? [Any]) ?? []).compactMap { $0 as? String }.map(normExt).filter { !$0.isEmpty }
        let types = exts.compactMap { UTType(filenameExtension: $0) }

        switch cmd {
        case "openFiles":
            guard let win = sheetWindow(reply) else { return }
            let p = NSOpenPanel()
            p.canChooseFiles = true
            p.canChooseDirectories = false
            p.allowsMultipleSelection = (b["multiple"] as? Bool) ?? false
            if !types.isEmpty { p.allowedContentTypes = types }
            if !str("title").isEmpty { p.message = str("title") }
            p.beginSheetModal(for: win) { r in reply(r == .OK ? p.urls.map(\.path) : [String](), nil) }

        case "chooseFolder":
            guard let win = sheetWindow(reply) else { return }
            let p = NSOpenPanel()
            p.canChooseFiles = false
            p.canChooseDirectories = true
            p.canCreateDirectories = true
            p.allowsMultipleSelection = false
            p.prompt = "Choose"
            if !str("title").isEmpty { p.message = str("title") }
            p.beginSheetModal(for: win) { r in reply(r == .OK ? (p.url?.path ?? NSNull()) : NSNull(), nil) }

        case "saveFile":
            guard let win = sheetWindow(reply) else { return }
            let p = NSSavePanel()  // asks before replacing a file
            p.canCreateDirectories = true
            if !types.isEmpty { p.allowedContentTypes = types }
            if !str("suggestedName").isEmpty { p.nameFieldStringValue = (str("suggestedName") as NSString).lastPathComponent }
            if !str("directory").isEmpty { p.directoryURL = URL(fileURLWithPath: str("directory"), isDirectory: true) }
            p.beginSheetModal(for: win) { r in
                guard r == .OK, var u = p.url else { return reply(NSNull(), nil) }
                if !exts.isEmpty && !exts.contains(u.pathExtension.lowercased()) {
                    u.appendPathExtension(exts[0])
                    if FileManager.default.fileExists(atPath: u.path) {
                        return reply(nil, "“\(u.lastPathComponent)” already exists.")
                    }
                }
                reply(u.path, nil)
            }

        case "reveal":
            let path = str("path")
            guard path.hasPrefix("/"), FileManager.default.fileExists(atPath: path) else {
                return reply(nil, "Not found: \(path)")
            }
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
            reply(nil, nil)

        case "printPDF":
            let path = str("path"), url = URL(fileURLWithPath: path)
            guard path.hasPrefix("/"), path.lowercased().hasSuffix(".pdf"),
                  FileManager.default.fileExists(atPath: path) else { return reply(nil, "Not a PDF file: \(path)") }
            guard let win = sheetWindow(reply) else { return }
            guard let doc = PDFDocument(url: url),
                  let op = doc.printOperation(for: NSPrintInfo.shared, scalingMode: .pageScaleDownToFit, autoRotate: true)
            else { return reply(nil, "Can't print “\(url.lastPathComponent)”.") }
            op.jobTitle = url.lastPathComponent
            let job = PrintJob(doc: doc) { [weak self] in self?.printJob = nil; reply(nil, nil) }
            printJob = job
            op.runModal(for: win, delegate: job,
                        didRun: #selector(PrintJob.printOperationDidRun(_:success:contextInfo:)), contextInfo: nil)

        case "setDirty":
            tool.dirty = (b["dirty"] as? Bool) ?? false
            reply(nil, nil)

        case "listen":
            switch str("what") {
            case "openFiles":
                listensOpenFiles = true
                reply(nil, nil)
                flushOpenFiles()
            case "close":
                listensClose = true
                reply(nil, nil)
            default:
                reply(nil, "Workbench: unknown event \(str("what")).")
            }

        default:
            reply(nil, "Workbench: unknown command \(cmd).")
        }
    }

    /// The window for a panel, if this tool is in front and no other sheet is up.
    private func sheetWindow(_ reply: @MainActor @Sendable (Any?, String?) -> Void) -> NSWindow? {
        guard let win = web.window else { reply(nil, "\(tool.m.name) isn't in front."); return nil }
        guard win.attachedSheet == nil else { reply(nil, "Another dialog is already open."); return nil }
        return win
    }

    // MARK: bridge: calls into the page

    func queueOpen(_ paths: [String]) {
        pendingOpen += paths
        flushOpenFiles()
    }

    private func flushOpenFiles() {
        guard listensOpenFiles, !pendingOpen.isEmpty else { return }
        let paths = pendingOpen
        pendingOpen = []
        web.evaluateJavaScript("window.workbench.__deliverOpenFiles(\(jsonArg(paths)))") { [weak self] r, _ in
            guard let self, (r as? Bool) != true else { return }
            self.pendingOpen = paths + self.pendingOpen  // not delivered: keep them for the next onOpenFiles
        }
    }

    /// ⌘W: let the page handle it (e.g. close a tab); otherwise `fallback`.
    func requestClose(else fallback: @escaping () -> Void) {
        guard listensClose else { return fallback() }
        web.callAsyncJavaScript("return await window.workbench.__closeRequest()", in: nil, in: .page) { r in
            if case .success(let v) = r, (v as? Bool) == true { return }
            fallback()
        }
    }
}

/// WKUserContentController retains its handlers; these break the cycle.
final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ t: WKScriptMessageHandler) { target = t }
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        target?.userContentController(c, didReceive: m)
    }
}

final class WeakReplyHandler: NSObject, WKScriptMessageHandlerWithReply {
    weak var target: WKScriptMessageHandlerWithReply?
    init(_ t: WKScriptMessageHandlerWithReply) { target = t }
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage,
                               replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
        guard let target else { return replyHandler(nil, "Workbench: page closed.") }
        target.userContentController(c, didReceive: m, replyHandler: replyHandler)
    }
}

/// The web view of a tool with "fileDrops": file drags from Finder are handled
/// here and give the page real paths; any other drag goes to WebKit as usual.
final class DropWebView: WKWebView {
    var onDrag: ((String) -> Void)?
    var onDrop: (([String]) -> Void)?
    private var inside = false
    private let fileOnly: [NSPasteboard.ReadingOptionKey: Any] = [.urlReadingFileURLsOnly: true]

    private func isFileDrag(_ s: NSDraggingInfo) -> Bool {
        s.draggingPasteboard.canReadObject(forClasses: [NSURL.self], options: fileOnly)
    }
    private func enter() -> NSDragOperation {
        if !inside { inside = true; onDrag?("enter") }
        return .copy
    }
    private func leave() {
        if inside { inside = false; onDrag?("leave") }
    }

    override func draggingEntered(_ s: NSDraggingInfo) -> NSDragOperation {
        isFileDrag(s) ? enter() : super.draggingEntered(s)
    }
    override func draggingUpdated(_ s: NSDraggingInfo) -> NSDragOperation {
        isFileDrag(s) ? enter() : super.draggingUpdated(s)
    }
    override func draggingExited(_ s: NSDraggingInfo?) {
        if inside { leave() } else { super.draggingExited(s) }
    }
    override func prepareForDragOperation(_ s: NSDraggingInfo) -> Bool {
        isFileDrag(s) || super.prepareForDragOperation(s)
    }
    override func performDragOperation(_ s: NSDraggingInfo) -> Bool {
        guard isFileDrag(s) else { return super.performDragOperation(s) }
        let urls = s.draggingPasteboard.readObjects(forClasses: [NSURL.self], options: fileOnly) as? [URL] ?? []
        leave()
        if !urls.isEmpty { onDrop?(urls.map(\.path)) }
        return !urls.isEmpty
    }
}

// MARK: - Sidebar

final class ToolCell: NSTableCellView {
    let dot = NSView()
    init() {
        super.init(frame: .zero)
        let iv = NSImageView(), tf = NSTextField(labelWithString: "")
        tf.lineBreakMode = .byTruncatingTail
        dot.wantsLayer = true
        dot.layer?.cornerRadius = 3.5
        for v in [iv, tf, dot] as [NSView] { v.translatesAutoresizingMaskIntoConstraints = false; addSubview(v) }
        imageView = iv
        textField = tf
        NSLayoutConstraint.activate([
            iv.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 4),
            iv.centerYAnchor.constraint(equalTo: centerYAnchor),
            iv.widthAnchor.constraint(equalToConstant: 18),
            tf.leadingAnchor.constraint(equalTo: iv.trailingAnchor, constant: 6),
            tf.centerYAnchor.constraint(equalTo: centerYAnchor),
            tf.trailingAnchor.constraint(lessThanOrEqualTo: dot.leadingAnchor, constant: -6),
            dot.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
            dot.centerYAnchor.constraint(equalTo: centerYAnchor),
            dot.widthAnchor.constraint(equalToConstant: 7),
            dot.heightAnchor.constraint(equalToConstant: 7),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    func show(_ tool: Tool) {
        textField?.stringValue = tool.m.name
        imageView?.image = NSImage(systemSymbolName: tool.m.symbol ?? "wrench.and.screwdriver",
                                   accessibilityDescription: tool.m.name)
        let color: NSColor? = switch tool.state {
            case .running: .systemGreen
            case .starting, .stopping: .systemYellow
            case .failed: .systemRed
            case .stopped: nil
        }
        dot.layer?.backgroundColor = color?.cgColor
        toolTip = "\(tool.m.name): \(tool.state.rawValue)"
    }
}

final class SidebarController: NSViewController, NSTableViewDataSource, NSTableViewDelegate, NSMenuDelegate {
    let tools: [Tool]
    let table = NSTableView()
    var onSelect: ((Tool) -> Void)?
    var onCheckForUpdates: (() -> Void)?

    init(tools: [Tool]) { self.tools = tools; super.init(nibName: nil, bundle: nil) }
    required init?(coder: NSCoder) { fatalError() }

    override func loadView() {
        let col = NSTableColumn(identifier: .init("tool"))
        table.addTableColumn(col)
        table.headerView = nil
        table.style = .sourceList
        table.rowHeight = 28
        table.dataSource = self
        table.delegate = self
        let menu = NSMenu()
        menu.delegate = self
        table.menu = menu
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false

        // "Check for Updates" under the tool list (the same check as the Workbench menu's).
        let updates = NSButton(title: "Check for Updates", target: self, action: #selector(checkForUpdates))
        updates.image = NSImage(systemSymbolName: "arrow.triangle.2.circlepath", accessibilityDescription: nil)
        updates.imagePosition = .imageLeading
        updates.isBordered = false
        updates.contentTintColor = .secondaryLabelColor
        updates.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        let line = NSBox()
        line.boxType = .separator

        let root = NSView()
        for v in [scroll, line, updates] as [NSView] {
            v.translatesAutoresizingMaskIntoConstraints = false
            root.addSubview(v)
        }
        NSLayoutConstraint.activate([
            scroll.topAnchor.constraint(equalTo: root.topAnchor),
            scroll.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            scroll.bottomAnchor.constraint(equalTo: line.topAnchor),
            line.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            line.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            line.bottomAnchor.constraint(equalTo: updates.topAnchor, constant: -6),
            updates.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 14),
            updates.trailingAnchor.constraint(lessThanOrEqualTo: root.trailingAnchor, constant: -10),
            updates.bottomAnchor.constraint(equalTo: root.bottomAnchor, constant: -8),
        ])
        view = root
    }

    @objc private func checkForUpdates() { onCheckForUpdates?() }

    func numberOfRows(in tableView: NSTableView) -> Int { tools.count }

    func tableView(_ tv: NSTableView, viewFor col: NSTableColumn?, row: Int) -> NSView? {
        let cell = (tv.makeView(withIdentifier: .init("cell"), owner: nil) as? ToolCell) ?? {
            let c = ToolCell(); c.identifier = .init("cell"); return c
        }()
        cell.show(tools[row])
        return cell
    }

    func tableViewSelectionDidChange(_ n: Notification) {
        if table.selectedRow >= 0 { onSelect?(tools[table.selectedRow]) }
    }

    func refresh(_ tool: Tool) {
        guard let row = tools.firstIndex(of: tool) else { return }
        table.reloadData(forRowIndexes: [row], columnIndexes: [0])
    }

    // Right-click menu on a tool.
    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let row = table.clickedRow
        guard row >= 0 else { return }
        let tool = tools[row]
        func add(_ title: String, _ enabled: Bool, _ fn: @escaping () -> Void) {
            let item = ClosureMenuItem(title: title, fn)
            item.isEnabled = enabled
            menu.addItem(item)
        }
        let busy = tool.state == .starting || tool.state == .stopping
        add(tool.state == .running ? "Restart" : "Start", !busy) {
            if tool.state == .running {
                if confirmDiscard([tool], verb: "Restart") { tool.stop { tool.start() } }
            } else { tool.start() }
        }
        add("Stop", tool.startedByUs && !busy) { if confirmDiscard([tool], verb: "Stop") { tool.stop() } }
        menu.addItem(.separator())
        add("Open in Browser", tool.state == .running) { NSWorkspace.shared.open(tool.url) }
        add("Show Log", true) { NSWorkspace.shared.open(tool.logURL) }
    }
}

final class ClosureMenuItem: NSMenuItem {
    private let fn: () -> Void
    init(title: String, _ fn: @escaping () -> Void) {
        self.fn = fn
        super.init(title: title, action: #selector(run), keyEquivalent: "")
        target = self
    }
    required init(coder: NSCoder) { fatalError() }
    @objc private func run() { fn() }
}

final class ContentController: NSViewController {
    override func loadView() { view = NSView() }
    func show(_ tool: Tool) {
        view.subviews.forEach { $0.removeFromSuperview() }
        tool.page.web.frame = view.bounds
        view.addSubview(tool.page.web)
    }
}

/// Before stopping or quitting tools with unsaved changes: true = go ahead.
func confirmDiscard(_ tools: [Tool], verb: String) -> Bool {
    let dirty = tools.filter(\.dirty)
    guard !dirty.isEmpty else { return true }
    let names = ListFormatter.localizedString(byJoining: dirty.map(\.m.name))
    let a = NSAlert()
    a.alertStyle = .warning
    a.messageText = "\(names) \(dirty.count == 1 ? "has" : "have") unsaved changes."
    a.informativeText = "\(verb) anyway? Your changes will be lost."
    a.addButton(withTitle: "Cancel")
    a.addButton(withTitle: "\(verb) Anyway").hasDestructiveAction = true
    NSApp.activate(ignoringOtherApps: true)
    return a.runModal() == .alertSecondButtonReturn
}

// MARK: - App

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    var window: NSWindow!
    var tools: [Tool] = []
    var sidebar: SidebarController!
    let content = ContentController()
    var current: Tool?
    var quitting = false
    var launched = false
    var openedEarly: [URL] = []      // files opened before the window existed
    var discardConfirmed = false     // "Quit Anyway" was already chosen
    let updater = Updater()

    func applicationDidFinishLaunching(_ n: Notification) {
        tools = loadTools()
        sidebar = SidebarController(tools: tools)
        sidebar.onSelect = { [weak self] in self?.select($0) }
        sidebar.onCheckForUpdates = { [weak self] in self?.updater.check(userInitiated: true) }
        for t in tools { t.onChange = { [weak self, weak t] in if let t { self?.sidebar.refresh(t) } } }

        let split = NSSplitViewController()
        let side = NSSplitViewItem(sidebarWithViewController: sidebar)
        side.minimumThickness = 190
        side.maximumThickness = 280
        split.addSplitViewItem(side)
        split.addSplitViewItem(NSSplitViewItem(viewController: content))

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 800),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Workbench"
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 720, height: 480)
        window.contentViewController = split
        window.setContentSize(NSSize(width: 1180, height: 800))
        window.center()
        window.setFrameAutosaveName("WorkbenchMain")
        window.delegate = self
        buildMenu()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        launched = true
        updater.app = self
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in self?.updater.check(userInitiated: false) }

        for t in tools where t.m.autostart == true { t.start() }
        if tools.isEmpty {
            let msg = NSTextField(labelWithString: "No tools found in \(toolsDir.path)")
            msg.frame = content.view.bounds.insetBy(dx: 20, dy: 20)
            content.view.addSubview(msg)
            if !openedEarly.isEmpty { NSSound.beep() }
            return
        }
        let early = openedEarly
        openedEarly = []
        if early.isEmpty || !route(early) {
            let last = UserDefaults.standard.string(forKey: "selectedTool")
            let row = tools.firstIndex { $0.m.id == last } ?? 0
            sidebar.table.selectRowIndexes([row], byExtendingSelection: false)
        }
    }

    /// Contents/Resources/tools; WORKBENCH_TOOLS_DIR overrides it (development: the repo's tools/).
    var toolsDir: URL {
        let env = ProcessInfo.processInfo.environment["WORKBENCH_TOOLS_DIR"] ?? ""
        return !env.isEmpty ? URL(fileURLWithPath: env) : resourcesDir.appendingPathComponent("tools")
    }

    func loadTools() -> [Tool] {
        let fm = FileManager.default
        let dirs = (try? fm.contentsOfDirectory(at: toolsDir, includingPropertiesForKeys: nil)) ?? []
        let found = dirs.compactMap { Tool(manifestURL: $0.appendingPathComponent("tool.json")) }
        var seen = Set<String>()
        return found.filter { seen.insert($0.m.id).inserted }
            .sorted { ($0.m.order ?? 100, $0.m.name) < ($1.m.order ?? 100, $1.m.name) }
    }

    func select(_ tool: Tool) {
        current = tool
        window.subtitle = tool.m.name
        UserDefaults.standard.set(tool.m.id, forKey: "selectedTool")
        content.show(tool)
        if tool.state == .stopped { tool.start() }
        window.makeFirstResponder(tool.page.web)
    }

    /// Selects a tool in the sidebar (which shows it, and starts it if it's stopped).
    func show(_ tool: Tool) {
        guard let row = tools.firstIndex(of: tool) else { return }
        if current === tool { if tool.state == .stopped { tool.start() } }
        else { sidebar.table.selectRowIndexes([row], byExtendingSelection: false) }
    }

    func bringToFront() {
        NSApp.unhide(nil)
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: Open With → Workbench

    func application(_ app: NSApplication, open urls: [URL]) {
        guard launched else { openedEarly += urls; return }  // cold launch: wait for the window
        guard !quitting else { return }
        route(urls)
    }

    /// Each file goes to the first tool (sidebar order) that opens its extension.
    @discardableResult func route(_ urls: [URL]) -> Bool {
        var groups: [(tool: Tool, paths: [String])] = []
        for u in urls where u.isFileURL {
            let ext = u.pathExtension.lowercased()
            guard !ext.isEmpty, let t = tools.first(where: { $0.opens.contains(ext) }) else { continue }
            if let i = groups.firstIndex(where: { $0.tool === t }) { groups[i].paths.append(u.path) }
            else { groups.append((t, [u.path])) }
        }
        if groups.reduce(0, { $0 + $1.paths.count }) < urls.count { NSSound.beep() }
        guard let first = groups.first?.tool else { return false }
        show(first)
        for g in groups { g.tool.open(g.paths) }
        bringToFront()
        return true
    }

    // MARK: closing and quitting: ask about unsaved changes, then stop everything we started, in parallel

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if quitting || discardConfirmed { return true }
        discardConfirmed = confirmDiscard(tools, verb: "Quit")
        return discardConfirmed
    }

    func applicationShouldTerminate(_ app: NSApplication) -> NSApplication.TerminateReply {
        if quitting { return .terminateLater }
        if !discardConfirmed {
            guard confirmDiscard(tools, verb: "Quit") else { bringToFront(); return .terminateCancel }
            discardConfirmed = true
        }
        let running = tools.filter { $0.startedByUs }
        if running.isEmpty { return .terminateNow }
        quitting = true
        window.orderOut(nil)
        let group = DispatchGroup()
        for t in running { group.enter(); t.stop(quitting: true) { group.leave() } }
        var replied = false
        let reply = { if !replied { replied = true; NSApp.reply(toApplicationShouldTerminate: true) } }
        group.notify(queue: .main, execute: reply)
        DispatchQueue.main.asyncAfter(deadline: .now() + 90, execute: reply)  // never hang forever
        return .terminateLater
    }

    // MARK: menus

    @objc func checkForUpdates(_ s: Any?) { updater.check(userInitiated: true) }
    @objc func toggleAutoUpdate(_ s: NSMenuItem) {
        updater.automatic.toggle()
        s.state = updater.automatic ? .on : .off
    }
    @objc func reload(_ s: Any?) { current?.reloadOrStart() }
    @objc func stopCurrent(_ s: Any?) {
        guard let t = current, t.startedByUs, t.state != .stopping else { return }
        if confirmDiscard([t], verb: "Stop") { t.stop() }
    }
    @objc func openInBrowser(_ s: Any?) { if let t = current, t.state == .running { NSWorkspace.shared.open(t.url) } }
    @objc func showLog(_ s: Any?) { if let t = current { NSWorkspace.shared.open(t.logURL) } }
    @objc func showToolsFolder(_ s: Any?) { NSWorkspace.shared.open(toolsDir) }
    @objc func showDataFolder(_ s: Any?) {
        try? FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(dataDir)
    }
    @objc func pickTool(_ s: NSMenuItem) {
        sidebar.table.selectRowIndexes([s.tag], byExtendingSelection: false)
    }
    // ⌘W: the tool may handle it (e.g. close a tab); otherwise close the window, which quits.
    @objc func closeRequest(_ s: Any?) {
        guard window.attachedSheet == nil else { return NSSound.beep() }
        guard let t = current, t.state == .running else { return window.performClose(nil) }
        t.page.requestClose { [weak self] in self?.window.performClose(nil) }
    }

    func buildMenu() {
        let main = NSMenu()
        func add(_ title: String, _ items: [NSMenuItem]) {
            let item = NSMenuItem()
            let menu = NSMenu(title: title)
            items.forEach(menu.addItem)
            item.submenu = menu
            main.addItem(item)
        }
        func mi(_ t: String, _ a: Selector?, _ k: String, _ mods: NSEvent.ModifierFlags = .command,
                target: AnyObject? = nil) -> NSMenuItem {
            let i = NSMenuItem(title: t, action: a, keyEquivalent: k)
            i.keyEquivalentModifierMask = mods
            i.target = target
            return i
        }
        let auto = mi("Check for Updates Automatically", #selector(toggleAutoUpdate(_:)), "", target: self)
        auto.state = updater.automatic ? .on : .off
        add("Workbench", [
            mi("Check for Updates…", #selector(checkForUpdates(_:)), "", target: self),
            auto,
            .separator(),
            mi("Hide Workbench", #selector(NSApplication.hide(_:)), "h"),
            mi("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            .separator(),
            mi("Quit Workbench", #selector(NSApplication.terminate(_:)), "q"),
        ])
        add("Edit", [
            mi("Undo", Selector(("undo:")), "z"),
            mi("Redo", Selector(("redo:")), "z", [.command, .shift]),
            .separator(),
            mi("Cut", #selector(NSText.cut(_:)), "x"),
            mi("Copy", #selector(NSText.copy(_:)), "c"),
            mi("Paste", #selector(NSText.paste(_:)), "v"),
            mi("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        add("View", [
            mi("Reload", #selector(reload(_:)), "r", target: self),
            mi("Toggle Sidebar", #selector(NSSplitViewController.toggleSidebar(_:)), "s", [.command, .control]),
        ])
        var toolItems: [NSMenuItem] = tools.enumerated().map { i, t in
            let item = mi(t.m.name, #selector(pickTool(_:)), i < 9 ? String(i + 1) : "", target: self)
            item.tag = i
            item.image = NSImage(systemSymbolName: t.m.symbol ?? "wrench.and.screwdriver", accessibilityDescription: nil)
            return item
        }
        toolItems += [
            .separator(),
            mi("Stop Current Tool", #selector(stopCurrent(_:)), ".", target: self),
            mi("Open in Browser", #selector(openInBrowser(_:)), "o", [.command, .shift], target: self),
            mi("Show Log", #selector(showLog(_:)), "l", [.command, .shift], target: self),
            .separator(),
            mi("Show Tools Folder", #selector(showToolsFolder(_:)), "", target: self),
            mi("Show Data Folder", #selector(showDataFolder(_:)), "", target: self),
        ]
        add("Tools", toolItems)
        add("Window", [
            mi("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            mi("Close", #selector(closeRequest(_:)), "w", target: self),
        ])
        NSApp.mainMenu = main
    }
}


// MARK: updates

/// When Workbench opens, asks GitHub for the latest release. If it's newer, offers to install it
/// in place: download Workbench-mac.zip, check it against the release's SHA256SUMS.txt, unpack it
/// next to this app, then quit (stopping the tools as usual) and let a small helper swap the app
/// and reopen it. Downloads made by the app itself carry no quarantine flag, so no Gatekeeper prompt.
final class Updater: NSObject, URLSessionDownloadDelegate {
    static let repo = "HuuBen5334/UnethicalToolkit"
    static let autoKey = "checkForUpdatesAutomatically"
    static let skipKey = "skippedUpdateVersion"

    struct Asset: Decodable { let name: String; let browser_download_url: String }
    struct Release: Decodable { let tag_name: String; let body: String?; let html_url: String; let assets: [Asset] }

    weak var app: AppDelegate?
    private var busy = false
    private var panel: NSPanel?
    private var bar: NSProgressIndicator?
    private var label: NSTextField?
    private var task: URLSessionDownloadTask?
    private var finished: ((URL?, Error?) -> Void)?
    private lazy var session = URLSession(configuration: .ephemeral, delegate: self, delegateQueue: .main)

    var current: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.0.0" }
    var automatic: Bool {
        get { UserDefaults.standard.object(forKey: Self.autoKey) as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: Self.autoKey) }
    }

    static func parts(_ v: String) -> [Int] {
        let core = v.trimmingCharacters(in: CharacterSet(charactersIn: "vV")).split(separator: "-").first ?? ""
        return core.split(separator: ".").map { Int($0) ?? 0 } + [0, 0, 0]
    }
    static func isNewer(_ a: String, than b: String) -> Bool {
        let x = parts(a), y = parts(b)
        for i in 0..<3 where x[i] != y[i] { return x[i] > y[i] }
        return false
    }

    // ---- checking
    func check(userInitiated: Bool) {
        if busy { if userInitiated { panel?.makeKeyAndOrderFront(nil) }; return }
        // Builds without a version (local development) only check when asked.
        if !userInitiated && (!automatic || current == "0.0.0") { return }
        busy = true
        // WORKBENCH_UPDATE_URL: a test server's "latest release" JSON (development only).
        let api = ProcessInfo.processInfo.environment["WORKBENCH_UPDATE_URL"].flatMap(URL.init(string:))
            ?? URL(string: "https://api.github.com/repos/\(Self.repo)/releases/latest")!
        var req = URLRequest(url: api,
                             cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        req.setValue("Workbench-Updater", forHTTPHeaderField: "User-Agent")
        URLSession.shared.dataTask(with: req) { data, resp, err in
            DispatchQueue.main.async {
                self.busy = false
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                guard err == nil, code == 200, let data,
                      let rel = try? JSONDecoder().decode(Release.self, from: data) else {
                    if userInitiated {
                        self.tell("Couldn't check for updates",
                                  err?.localizedDescription ?? "GitHub answered with status \(code). Try again later.")
                    }
                    return
                }
                self.offer(rel, userInitiated: userInitiated)
            }
        }.resume()
    }

    private func offer(_ rel: Release, userInitiated: Bool) {
        let latest = rel.tag_name.trimmingCharacters(in: CharacterSet(charactersIn: "vV"))
        guard Self.isNewer(latest, than: current) else {
            if userInitiated { tell("Workbench is up to date", "You have the latest version, \(current).") }
            return
        }
        if !userInitiated && UserDefaults.standard.string(forKey: Self.skipKey) == latest { return }
        app?.bringToFront()
        let a = NSAlert()
        a.messageText = "Workbench \(latest) is available"
        var notes = Self.plainNotes(rel.body ?? "")
        if notes.count > 700 { notes = String(notes.prefix(700)) + "…" }
        a.informativeText = "You have \(current). Update now? Workbench stops its tools, installs the update and reopens."
            + (notes.isEmpty ? "" : "\n\n" + notes)
        a.addButton(withTitle: "Update Now")
        a.addButton(withTitle: "Later")
        a.addButton(withTitle: "Skip This Version")
        switch a.runModal() {
        case .alertFirstButtonReturn: install(rel, version: latest)
        case .alertThirdButtonReturn: UserDefaults.standard.set(latest, forKey: Self.skipKey)
        default: break
        }
    }

    /// Release notes as plain text: GitHub's Markdown without headings marks, bold, code marks,
    /// link targets, "by @user in <url>", the New Contributors section or the Full Changelog line.
    static func plainNotes(_ markdown: String) -> String {
        var lines: [String] = []
        var skipSection = false
        for raw in markdown.replacingOccurrences(of: "\r", with: "").components(separatedBy: "\n") {
            var l = raw.trimmingCharacters(in: .whitespaces)
            if l.hasPrefix("<!--") || l.contains("Full Changelog") { continue }
            if l.hasPrefix("#") {
                l = l.drop(while: { $0 == "#" }).trimmingCharacters(in: .whitespaces)
                skipSection = l.lowercased() == "new contributors"
            }
            if skipSection { continue }
            if l.hasPrefix("* ") || l.hasPrefix("- ") || l.hasPrefix("+ ") { l = "• " + l.dropFirst(2) }
            l = l.replacingOccurrences(of: #"\[([^\]]*)\]\([^)]*\)"#, with: "$1", options: .regularExpression)
            l = l.replacingOccurrences(of: #" by @[A-Za-z0-9_.-]+( in https?://\S+)?$"#, with: "", options: .regularExpression)
            l = l.replacingOccurrences(of: #"\*\*|__|`"#, with: "", options: .regularExpression)
            lines.append(l)
        }
        return lines.joined(separator: "\n")
            .replacingOccurrences(of: #"\n{3,}"#, with: "\n\n", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // ---- installing
    private func install(_ rel: Release, version: String) {
        let appURL = Bundle.main.bundleURL
        let parent = appURL.deletingLastPathComponent()
        let page = URL(string: rel.html_url)
        if appURL.path.contains("/AppTranslocation/") {
            return fallback("Move Workbench to your Applications folder first",
                            "macOS is running Workbench from a temporary read-only copy, so it can't update itself. Drag Workbench into Applications, open it from there, then update.", page)
        }
        guard FileManager.default.isWritableFile(atPath: parent.path) else {
            return fallback("Workbench can't update itself here",
                            "You don't have permission to change \(parent.path). Download the update and install it by hand.", page)
        }
        guard let zip = rel.assets.first(where: { $0.name == "Workbench-mac.zip" }).flatMap({ URL(string: $0.browser_download_url) }),
              let sums = rel.assets.first(where: { $0.name == "SHA256SUMS.txt" }).flatMap({ URL(string: $0.browser_download_url) }) else {
            return fallback("This release can't be installed automatically",
                            "It has no Workbench-mac.zip or checksum file. Download it from the release page instead.", page)
        }
        busy = true
        showProgress("Downloading Workbench \(version)…")
        download(zip) { file, err in
            guard let file else {
                self.busy = false; self.hideProgress()
                if (err as? URLError)?.code == .cancelled { return }
                return self.tell("The download failed", err?.localizedDescription ?? "Try again later.")
            }
            self.label?.stringValue = "Checking the download…"
            self.bar?.isIndeterminate = true
            self.bar?.startAnimation(nil)
            URLSession.shared.dataTask(with: sums) { data, _, err in
                DispatchQueue.main.async {
                    let result = Result<URL, Error> {
                        // The zip goes as soon as it's checked and unpacked: quitting skips any later cleanup.
                        defer { try? FileManager.default.removeItem(at: file) }
                        guard let data, let text = String(data: data, encoding: .utf8) else {
                            throw ToolError(message: "Couldn't download the checksums: \(err?.localizedDescription ?? "no data").")
                        }
                        return try self.verifyAndUnpack(file, sums: text, version: version, into: parent)
                    }
                    do {
                        let staged = try result.get()
                        self.hideProgress()
                        self.busy = false
                        self.swapAndRelaunch(staged, appURL: appURL)
                    } catch {
                        self.busy = false; self.hideProgress()
                        self.tell("The update wasn't installed", (error as? ToolError)?.message ?? error.localizedDescription)
                    }
                }
            }.resume()
        }
    }

    private func verifyAndUnpack(_ zip: URL, sums: String, version: String, into parent: URL) throws -> URL {
        let want = sums.split(separator: "\n").compactMap { line -> String? in
            let f = line.split(separator: " ", omittingEmptySubsequences: true)
            return f.count >= 2 && f.last!.trimmingCharacters(in: CharacterSet(charactersIn: "*")) == "Workbench-mac.zip" ? String(f[0]).lowercased() : nil
        }.first
        guard let want else { throw ToolError(message: "The release's checksum file doesn't list Workbench-mac.zip.") }
        guard let h = FileHandle(forReadingAtPath: zip.path) else { throw ToolError(message: "Can't read the download.") }
        defer { try? h.close() }
        var hasher = SHA256()
        while let chunk = try h.read(upToCount: 1 << 20), !chunk.isEmpty { hasher.update(data: chunk) }
        let got = hasher.finalize().map { String(format: "%02x", $0) }.joined()
        guard got == want else { throw ToolError(message: "The download doesn't match the published checksum, so it was discarded.") }

        let stage = parent.appendingPathComponent(".Workbench-update-\(version)")
        try? FileManager.default.removeItem(at: stage)
        try FileManager.default.createDirectory(at: stage, withIntermediateDirectories: true)
        try run("/usr/bin/ditto", ["-x", "-k", zip.path, stage.path])
        let newApp = stage.appendingPathComponent("Workbench.app")
        let info = NSDictionary(contentsOf: newApp.appendingPathComponent("Contents/Info.plist"))
        guard info?["CFBundleIdentifier"] as? String == Bundle.main.bundleIdentifier,
              info?["CFBundleShortVersionString"] as? String == version else {
            try? FileManager.default.removeItem(at: stage)
            throw ToolError(message: "The downloaded app isn't Workbench \(version).")
        }
        _ = try? run("/usr/bin/xattr", ["-dr", "com.apple.quarantine", newApp.path])
        return newApp
    }

    private func swapAndRelaunch(_ newApp: URL, appURL: URL) {
        guard let app, confirmDiscard(app.tools, verb: "Update") else {
            try? FileManager.default.removeItem(at: newApp.deletingLastPathComponent())
            return
        }
        app.discardConfirmed = true
        // Waits for this process to exit, swaps the bundles (the old one is kept until the new
        // one is in place), removes the staging folder and opens the new app.
        let script = """
        pid="$1"; old="$2"; new="$3"; stage="$4"
        i=0; while kill -0 "$pid" 2>/dev/null && [ $i -lt 600 ]; do sleep 0.2; i=$((i+1)); done
        kill -KILL "$pid" 2>/dev/null   # still there after 2 minutes: stuck, so don't leave it running
        prev="$old.previous"
        rm -rf "$prev"
        if mv "$old" "$prev"; then
          if mv "$new" "$old"; then rm -rf "$prev"; else mv "$prev" "$old"; fi
        fi
        rm -rf "$stage"
        open "$old"
        """
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", script, "workbench-update", String(getpid()), appURL.path, newApp.path,
                       newApp.deletingLastPathComponent().path]
        p.standardInput = FileHandle.nullDevice
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch {
            return tell("The update wasn't installed", "Couldn't start the installer: \(error.localizedDescription)")
        }
        // Not terminate(nil) here: this runs inside a main-queue block, and while terminate waits
        // for the tools to stop (.terminateLater), the main queue has to keep running.
        NSApp.perform(#selector(NSApplication.terminate(_:)), with: nil, afterDelay: 0)
    }

    // ---- downloading with progress
    private func download(_ url: URL, done: @escaping (URL?, Error?) -> Void) {
        finished = done
        var req = URLRequest(url: url)
        req.setValue("Workbench-Updater", forHTTPHeaderField: "User-Agent")
        task = session.downloadTask(with: req)
        task?.resume()
    }
    func urlSession(_ s: URLSession, downloadTask: URLSessionDownloadTask, didWriteData _: Int64,
                    totalBytesWritten done: Int64, totalBytesExpectedToWrite total: Int64) {
        guard total > 0 else { return }
        bar?.doubleValue = Double(done) / Double(total) * 100
        label?.stringValue = String(format: "Downloading… %.0f of %.0f MB", Double(done) / 1e6, Double(total) / 1e6)
    }
    func urlSession(_ s: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        let code = (downloadTask.response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else {
            finished?(nil, ToolError(message: "The server answered with status \(code)."))
            finished = nil
            return
        }
        // `location` is deleted when this returns: keep a copy.
        let keep = FileManager.default.temporaryDirectory.appendingPathComponent("Workbench-update-\(UUID().uuidString).zip")
        do { try FileManager.default.moveItem(at: location, to: keep); finished?(keep, nil) } catch { finished?(nil, error) }
        finished = nil
    }
    func urlSession(_ s: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if let error { finished?(nil, error); finished = nil }
    }

    // ---- small UI helpers
    private func showProgress(_ text: String) {
        let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 380, height: 112), styleMask: [.titled], backing: .buffered, defer: false)
        p.title = "Updating Workbench"
        let l = NSTextField(labelWithString: text)
        l.frame = NSRect(x: 20, y: 72, width: 340, height: 18)
        let b = NSProgressIndicator(frame: NSRect(x: 20, y: 48, width: 340, height: 16))
        b.isIndeterminate = false; b.minValue = 0; b.maxValue = 100
        let c = NSButton(title: "Cancel", target: self, action: #selector(cancelDownload))
        c.frame = NSRect(x: 280, y: 10, width: 84, height: 30)
        [l, b, c].forEach { p.contentView?.addSubview($0) }
        p.center(); p.isReleasedWhenClosed = false
        p.makeKeyAndOrderFront(nil)
        panel = p; bar = b; label = l
    }
    @objc private func cancelDownload() { task?.cancel() }
    private func hideProgress() { panel?.orderOut(nil); panel = nil; bar = nil; label = nil }
    private func tell(_ title: String, _ text: String) {
        let a = NSAlert(); a.messageText = title; a.informativeText = text; a.runModal()
    }
    private func fallback(_ title: String, _ text: String, _ page: URL?) {
        let a = NSAlert(); a.messageText = title; a.informativeText = text
        a.addButton(withTitle: "Open Download Page"); a.addButton(withTitle: "Cancel")
        if a.runModal() == .alertFirstButtonReturn, let page { NSWorkspace.shared.open(page) }
    }
    @discardableResult private func run(_ exe: String, _ args: [String]) throws -> Int32 {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: exe); p.arguments = args
        p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
        try p.run(); p.waitUntilExit()
        if p.terminationStatus != 0 { throw ToolError(message: "\(URL(fileURLWithPath: exe).lastPathComponent) failed (\(p.terminationStatus)).") }
        return p.terminationStatus
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)

// SIGTERM / SIGINT (kill, Ctrl-C in a terminal): quit normally, so the tools are stopped too.
let quitSignals = [SIGTERM, SIGINT].map { sig -> DispatchSourceSignal in
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    // Not straight from this GCD block: while terminate waits for the tools to stop
    // (.terminateLater), the main queue has to keep running.
    src.setEventHandler { NSApp.perform(#selector(NSApplication.terminate(_:)), with: nil, afterDelay: 0) }
    src.resume()
    return src
}

app.run()

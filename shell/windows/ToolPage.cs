// A tool's page: its WebView2 (kept alive while you switch tools), the status pane
// shown while it starts, sets up or fails, and the window.workbench bridge.

using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace Workbench
{
    internal sealed class ToolPage : Panel
    {
        private readonly Tool tool;
        private readonly MainForm host;
        private readonly StatusPane status;
        private WebView2 web;
        private Task<bool> init;
        private bool broken;                     // its browser process died: make a new one

        // Bridge state, per document. A new document has to register its listeners again.
        private string doc;
        private bool listensOpenFiles, listensClose;
        private readonly List<string> pendingOpen = new List<string>();
        private readonly Dictionary<int, Action> closeFallbacks = new Dictionary<int, Action>();
        private int closeSeq;
        private bool showingStatus = true;
        private bool messagePage;                // the status pane is up, not the web page
        private ulong? replacedBy;               // the navigation whose content (or error page) last replaced the page

        private static string bridgeTemplate;

        public ToolPage(Tool tool, MainForm host)
        {
            this.tool = tool;
            this.host = host;
            Dock = DockStyle.Fill;
            Visible = false;
            status = new StatusPane { Dock = DockStyle.Fill };
            status.Retry += () => tool.ReloadOrStart();
            status.ShowLog += () => host.ShowLog(tool);
            Controls.Add(status);
        }

        public bool IsWebShown => !showingStatus && web != null;

        // ---------------------------------------------------------------- status pane

        public void ShowStatus(string title, string detail = "", bool spinner = false, string log = null, bool retry = false)
        {
            messagePage = true;
            showingStatus = true;
            status.Set(title, detail, spinner, log, retry);
            status.Visible = true;
            status.BringToFront();
            // A stopped or failed tool's page is unloaded, so it doesn't keep calling its server.
            if (tool.State != ToolState.Running && web?.CoreWebView2 != null && web.Source?.Scheme != "about")
            {
                try { web.CoreWebView2.Navigate("about:blank"); } catch (Exception) { }
            }
        }

        private void ShowWeb()
        {
            if (web == null) return;
            messagePage = false;
            showingStatus = false;
            status.Visible = false;
            if (host.Current == tool && !host.SidebarFocused) web.Focus();
        }

        public void FocusContent()
        {
            if (showingStatus) status.Focus();
            else web?.Focus();
        }

        // ---------------------------------------------------------------- web view

        private Task<bool> EnsureWeb()
        {
            if (broken)
            {
                broken = false;
                init = null;
                if (web != null) { Controls.Remove(web); web.Dispose(); web = null; }
            }
            return init ?? (init = CreateWeb());
        }

        private async Task<bool> CreateWeb()
        {
            try
            {
                var env = await WebEnvironment.Get();
                web = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = SystemColors.Window };
                web.KeyDown += (s, e) => host.HandleWebKey(e);
                Controls.Add(web);
                status.BringToFront();
                await web.EnsureCoreWebView2Async(env);
                var core = web.CoreWebView2;
                var st = core.Settings;
                st.AreDefaultScriptDialogsEnabled = false;  // ours: titled with the tool's name
                st.IsStatusBarEnabled = false;
                st.IsGeneralAutofillEnabled = false;
                st.IsPasswordAutosaveEnabled = false;
                st.IsSwipeNavigationEnabled = false;
                st.AreDevToolsEnabled = Environment.GetEnvironmentVariable("WORKBENCH_DEVTOOLS") == "1";
                st.IsWebMessageEnabled = true;
                web.AllowExternalDrop = true;

                await core.AddScriptToExecuteOnDocumentCreatedAsync(BridgeScript());
                core.NavigationStarting += OnNavigationStarting;
                core.FrameNavigationStarting += OnFrameNavigationStarting;
                core.NewWindowRequested += OnNewWindowRequested;
                core.ContentLoading += (s, e) => replacedBy = e.NavigationId;
                core.NavigationCompleted += OnNavigationCompleted;
                core.WebMessageReceived += OnWebMessage;
                core.DownloadStarting += OnDownloadStarting;
                core.ScriptDialogOpening += OnScriptDialog;
                core.ProcessFailed += OnProcessFailed;
                return true;
            }
            catch (Exception e)
            {
                AppLog.Write($"{tool.M.Id}: WebView2 failed: {e}");
                ShowStatus("Workbench couldn't create a browser view.",
                    $"{e.Message}\nThe Microsoft Edge WebView2 Runtime may be missing or broken.", retry: true);
                broken = true;
                return false;
            }
        }

        private string BridgeScript()
        {
            if (bridgeTemplate == null)
                using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("Workbench.bridge.js"))
                using (var r = new StreamReader(s)) bridgeTemplate = r.ReadToEnd();
            return bridgeTemplate.Replace("__WB_ORIGIN__", Json.Serialize(tool.Origin))
                                 .Replace("__WB_FILE_DROPS__", tool.M.FileDrops ? "true" : "false");
        }

        public async void Load(Uri url)
        {
            if (!await EnsureWeb() || web?.CoreWebView2 == null) return;
            try { web.CoreWebView2.Navigate(url.AbsoluteUri); }
            catch (Exception e) { ShowStatus($"Can't open {tool.M.Name}.", e.Message, retry: true); }
        }

        // Only the tool's own page loads here; other links open in the browser.
        private void OnNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            var uri = e.Uri ?? "";
            if (tool.Dirty && e.NavigationKind != CoreWebView2NavigationKind.NewDocument)
            {
                // The page's own Reload and Back (its right-click menu) ask first, like Ctrl+R.
                e.Cancel = true;
                BeginInvoke((Action)tool.ReloadOrStart);
                return;
            }
            if (uri.StartsWith("about:", StringComparison.OrdinalIgnoreCase) || tool.SameOrigin(uri)) return;
            e.Cancel = true;
            if (Uri.TryCreate(uri, UriKind.Absolute, out var u)) Shell.OpenExternal(u);
        }

        // Frames: the tool's own pages, blobs and data it made; nothing else loads.
        private void OnFrameNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            var uri = e.Uri ?? "";
            if (uri.StartsWith("about:", StringComparison.OrdinalIgnoreCase) || tool.SameOrigin(uri) ||
                uri.StartsWith("blob:", StringComparison.OrdinalIgnoreCase) ||
                uri.StartsWith("data:", StringComparison.OrdinalIgnoreCase)) return;
            e.Cancel = true;
            if (e.IsUserInitiated && Uri.TryCreate(uri, UriKind.Absolute, out var u)) Shell.OpenExternal(u);
        }

        // target=_blank and window.open: the tool's own pages load here, others open in the browser.
        private void OnNewWindowRequested(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            if (!Uri.TryCreate(e.Uri ?? "", UriKind.Absolute, out var u)) return;
            if (tool.SameOrigin(u)) web.CoreWebView2.Navigate(u.AbsoluteUri);
            else Shell.OpenExternal(u);
        }

        private void OnNavigationCompleted(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            if (e.IsSuccess) { if (tool.State == ToolState.Running) ShowWeb(); return; }
            var s = e.WebErrorStatus;
            if (s == CoreWebView2WebErrorStatus.OperationCanceled) return;
            // A link that became a download "fails" too, before DownloadStarting, but leaves the page in place.
            if (replacedBy != e.NavigationId && !showingStatus) return;
            if (tool.State == ToolState.Running && !messagePage)
                ShowStatus($"Lost connection to {tool.M.Name}.", "Press Ctrl+R to reload.", retry: true);
            else if (tool.State == ToolState.Running)
                ShowStatus($"Can't load {tool.M.Name}.", $"{s}. Press Ctrl+R to reload.", retry: true);
        }

        private void OnProcessFailed(object sender, CoreWebView2ProcessFailedEventArgs e)
        {
            ResetBridge(null);
            switch (e.ProcessFailedKind)
            {
                case CoreWebView2ProcessFailedKind.BrowserProcessExited:
                    tool.Dirty = false;  // gone with the page
                    broken = true;
                    WebEnvironment.Invalidate();
                    if (tool.State == ToolState.Running)
                        BeginInvoke((Action)(() => Load(tool.Url)));
                    break;
                case CoreWebView2ProcessFailedKind.RenderProcessExited:
                    tool.Dirty = false;
                    if (tool.State == ToolState.Running)
                        BeginInvoke((Action)(() => Load(tool.Url)));
                    break;
            }
        }

        // ---------------------------------------------------------------- alert, confirm, prompt

        private void OnScriptDialog(object sender, CoreWebView2ScriptDialogOpeningEventArgs e)
        {
            var deferral = e.GetDeferral();
            BeginInvoke((Action)(() =>
            {
                try
                {
                    var owner = FindForm();
                    switch (e.Kind)
                    {
                        case CoreWebView2ScriptDialogKind.Alert:
                            MessageBox.Show(owner, e.Message, tool.M.Name);
                            e.Accept();
                            break;
                        case CoreWebView2ScriptDialogKind.Confirm:
                            if (MessageBox.Show(owner, e.Message, tool.M.Name, MessageBoxButtons.OKCancel) == DialogResult.OK)
                                e.Accept();
                            break;
                        case CoreWebView2ScriptDialogKind.Prompt:
                            bool secret = e.Message.IndexOf("password", StringComparison.OrdinalIgnoreCase) >= 0;
                            var text = Dialogs.Prompt(owner, tool.M.Name, e.Message, e.DefaultText, secret);
                            if (text != null) { e.ResultText = text; e.Accept(); }
                            break;
                        default:  // beforeunload: unsaved changes are handled by setDirty
                            e.Accept();
                            break;
                    }
                }
                catch (Exception ex) { AppLog.Write("Script dialog: " + ex.Message); }
                finally { deferral.Complete(); }
            }));
        }

        // ---------------------------------------------------------------- downloads → Downloads

        private void OnDownloadStarting(object sender, CoreWebView2DownloadStartingEventArgs e)
        {
            string dir = Native.DownloadsFolder();
            string path;
            try
            {
                Directory.CreateDirectory(dir);
                path = Paths.Unique(dir, Path.GetFileName(e.ResultFilePath));
            }
            catch (Exception) { path = e.ResultFilePath; }
            e.ResultFilePath = path;
            e.Handled = true;  // no Edge download flyout
            var op = e.DownloadOperation;
            string name = Path.GetFileName(path);
            host.Toast($"Downloading “{name}”…", null);
            op.StateChanged += (s, a) =>
            {
                switch (op.State)
                {
                    case CoreWebView2DownloadState.Completed:
                        host.Toast($"Saved “{name}” to Downloads.", path);
                        break;
                    case CoreWebView2DownloadState.Interrupted:
                        host.Toast($"Download failed: {op.InterruptReason}", null);
                        break;
                }
            };
        }

        // ---------------------------------------------------------------- bridge: calls from window.workbench

        private void ResetBridge(string newDoc)
        {
            doc = newDoc;
            listensOpenFiles = false;
            listensClose = false;
        }

        private void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            // CoreWebView2.WebMessageReceived only carries the top frame's messages.
            var m = Json.ParseObject(e.WebMessageAsJson);
            if (m == null) return;
            string d = m.Str("__wb");
            long id = m.Num("id") ?? 0;
            void Reply(bool ok, object value, string error)
            {
                if (id == 0 || web?.CoreWebView2 == null) return;
                try
                {
                    web.CoreWebView2.PostWebMessageAsJson(Json.Serialize(new Dictionary<string, object>
                    {
                        ["__wb"] = d, ["id"] = id, ["ok"] = ok, ["value"] = value, ["error"] = error,
                    }));
                }
                catch (Exception) { }  // the page is gone
            }
            if (!tool.SameOrigin(e.Source))
            {
                Reply(false, null, $"Workbench: only {tool.M.Name}'s own page can do this.");
                return;
            }
            if (string.IsNullOrEmpty(d)) return;
            if (d != doc) ResetBridge(d);

            string cmd = m.Str("cmd");
            if (cmd == "drop")
            {
                // Real paths of the files dropped from Explorer (read now: only valid during this event).
                var paths = new List<string>();
                try
                {
                    var objs = e.AdditionalObjects;
                    for (int i = 0; objs != null && i < objs.Count; i++)
                        if (objs[i] is CoreWebView2File f && !string.IsNullOrEmpty(f.Path)) paths.Add(f.Path);
                }
                catch (Exception ex) { AppLog.Write("drop: " + ex.Message); }
                if (paths.Count > 0) BeginInvoke((Action)(() => tool.Open(paths)));
                return;
            }
            // Never run dialogs inside a WebView2 event handler.
            BeginInvoke((Action)(() =>
            {
                try { HandleCommand(cmd, m, (ok, v, err) => Reply(ok, v, err)); }
                catch (Exception ex) { Reply(false, null, ex.Message); }
            }));
        }

        private void HandleCommand(string cmd, Dictionary<string, object> b, Action<bool, object, string> reply)
        {
            string Str(string k) => b.Str(k) ?? "";
            var exts = (b.StrList("types") ?? new List<string>()).Select(Paths.NormExt).Where(x => x.Length > 0)
                                                                   .Distinct().ToList();
            switch (cmd)
            {
                case "openFiles":
                {
                    if (!host.BeginDialog(tool, reply)) return;
                    try
                    {
                        using (var dlg = new OpenFileDialog
                        {
                            Multiselect = b.Bool("multiple"),
                            CheckFileExists = true,
                            Title = Str("title").Length > 0 ? Str("title") : null,
                            Filter = Dialogs.Filter(exts, includeAll: false),
                        })
                        {
                            var r = dlg.ShowDialog(host);
                            reply(true, r == DialogResult.OK ? dlg.FileNames : new string[0], null);
                        }
                    }
                    finally { host.EndDialog(); }
                    break;
                }
                case "chooseFolder":
                {
                    if (!host.BeginDialog(tool, reply)) return;
                    try { reply(true, Native.PickFolder(host.Handle, Str("title")), null); }
                    finally { host.EndDialog(); }
                    break;
                }
                case "saveFile":
                {
                    if (!host.BeginDialog(tool, reply)) return;
                    try
                    {
                        using (var dlg = new SaveFileDialog
                        {
                            OverwritePrompt = true,  // asks before replacing a file
                            AddExtension = exts.Count > 0,
                            DefaultExt = exts.FirstOrDefault() ?? "",
                            Filter = Dialogs.Filter(exts, includeAll: false),
                            FileName = Path.GetFileName(Str("suggestedName")),
                        })
                        {
                            string dir = Str("directory");
                            if (Paths.IsFullyQualified(dir) && Directory.Exists(dir)) dlg.InitialDirectory = dir;
                            if (dlg.ShowDialog(host) != DialogResult.OK) { reply(true, null, null); return; }
                            string path = dlg.FileName;
                            string ext = Paths.NormExt(Path.GetExtension(path));
                            if (exts.Count > 0 && !exts.Contains(ext))
                            {
                                path += "." + exts[0];
                                if (File.Exists(path)) { reply(false, null, $"“{Path.GetFileName(path)}” already exists."); return; }
                            }
                            reply(true, path, null);
                        }
                    }
                    finally { host.EndDialog(); }
                    break;
                }
                case "reveal":
                {
                    string path = Str("path");
                    if (!Paths.IsFullyQualified(path) || !(File.Exists(path) || Directory.Exists(path)))
                    { reply(false, null, $"Not found: {path}"); return; }
                    Native.RevealInExplorer(path);
                    reply(true, null, null);
                    break;
                }
                case "printPDF":
                {
                    string path = Str("path");
                    if (!Paths.IsFullyQualified(path) || !path.EndsWith(".pdf", StringComparison.OrdinalIgnoreCase) ||
                        !File.Exists(path))
                    { reply(false, null, $"Not a PDF file: {path}"); return; }
                    if (!host.BeginDialog(tool, reply)) return;
                    try { Dialogs.PrintPdf(host, path); reply(true, null, null); }
                    catch (Exception e) { reply(false, null, $"Can't print “{Path.GetFileName(path)}”: {e.Message}"); }
                    finally { host.EndDialog(); }
                    break;
                }
                case "setDirty":
                    tool.Dirty = b.Bool("dirty");
                    reply(true, null, null);
                    break;
                case "listen":
                    switch (Str("what"))
                    {
                        case "openFiles":
                            listensOpenFiles = true;
                            reply(true, null, null);
                            FlushOpenFiles();
                            break;
                        case "close":
                            listensClose = true;
                            reply(true, null, null);
                            break;
                        default:
                            reply(false, null, $"Workbench: unknown event {Str("what")}.");
                            break;
                    }
                    break;
                case "closeResult":
                {
                    int token = (int)(b.Num("token") ?? 0);
                    if (closeFallbacks.TryGetValue(token, out var fallback))
                    {
                        closeFallbacks.Remove(token);
                        if (!b.Bool("handled")) fallback();
                    }
                    break;
                }
                default:
                    reply(false, null, $"Workbench: unknown command {cmd}.");
                    break;
            }
        }

        // ---------------------------------------------------------------- bridge: calls into the page

        public void QueueOpen(IList<string> paths)
        {
            pendingOpen.AddRange(paths);
            FlushOpenFiles();
        }

        private async void FlushOpenFiles()
        {
            if (!listensOpenFiles || pendingOpen.Count == 0 || web?.CoreWebView2 == null) return;
            var paths = pendingOpen.ToList();
            pendingOpen.Clear();
            string r = null;
            try
            {
                r = await web.CoreWebView2.ExecuteScriptAsync(
                    $"window.workbench ? window.workbench.__deliverOpenFiles({Json.Serialize(paths)}) : false");
            }
            catch (Exception) { }
            if (r != "true") pendingOpen.InsertRange(0, paths);  // not delivered: keep them for the next onOpenFiles
        }

        /// Ctrl+W: let the page handle it (e.g. close a tab); otherwise `fallback`.
        public async void RequestClose(Action fallback)
        {
            if (!listensClose || web?.CoreWebView2 == null || showingStatus) { fallback(); return; }
            int token = ++closeSeq;
            closeFallbacks[token] = fallback;
            string r = null;
            try
            {
                r = await web.CoreWebView2.ExecuteScriptAsync(
                    $"window.workbench ? (window.workbench.__closeRequest({token}), true) : false");
            }
            catch (Exception) { }
            if (r != "true" && closeFallbacks.Remove(token)) fallback();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) web?.Dispose();
            base.Dispose(disposing);
        }
    }

    /// The one WebView2 environment (user data in DATA\webview2), shared by every tool.
    internal static class WebEnvironment
    {
        private static Task<CoreWebView2Environment> env;

        public static Task<CoreWebView2Environment> Get()
        {
            if (env == null || env.IsFaulted || env.IsCanceled)
            {
                Directory.CreateDirectory(Paths.WebView2);
                env = CoreWebView2Environment.CreateAsync(null, Paths.WebView2,
                    new CoreWebView2EnvironmentOptions { AllowSingleSignOnUsingOSPrimaryAccount = false });
            }
            return env;
        }

        /// The browser process died: the next view gets a new environment.
        public static void Invalidate() => env = null;
    }
}

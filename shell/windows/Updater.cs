// Updates: when Workbench opens, asks GitHub for the latest release. If it's newer, offers to
// install it in place: download Workbench-Setup.exe, check it against the release's
// SHA256SUMS.txt, then quit (stopping the tools as usual) and let a hidden helper wait for this
// process to exit, run the installer silently and reopen Workbench. Files the app downloads
// itself carry no mark of the web, so SmartScreen doesn't stop the installer.

using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace Workbench
{
    internal sealed class Updater
    {
        private const string Repo = "HuuBen5334/UnethicalToolkit";
        private const string SetupAsset = "Workbench-Setup.exe";
        private const string SumsAsset = "SHA256SUMS.txt";

        private readonly MainForm form;
        private readonly Settings settings;
        private bool busy;

        private static readonly Lazy<HttpClient> Http = new Lazy<HttpClient>(() =>
        {
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            var c = new HttpClient { Timeout = TimeSpan.FromMinutes(15) };
            c.DefaultRequestHeaders.UserAgent.ParseAdd("Workbench-Updater");
            return c;
        });

        public Updater(MainForm form, Settings settings)
        {
            this.form = form;
            this.settings = settings;
        }

        public static Version Current
        {
            get
            {
                var v = Assembly.GetExecutingAssembly().GetName().Version;
                return new Version(v.Major, v.Minor, Math.Max(0, v.Build));
            }
        }

        /// "v1.2.3" / "1.2" / "1.2.3-beta" → 1.2.3; null if it isn't a version.
        public static Version Parse(string tag)
        {
            string core = (tag ?? "").Trim().TrimStart('v', 'V').Split('-')[0];
            var parts = core.Split('.');
            if (parts.Length == 0 || parts.Length > 3) return null;
            var n = new int[3];
            for (int i = 0; i < parts.Length; i++)
                if (!int.TryParse(parts[i], out n[i]) || n[i] < 0) return null;
            return new Version(n[0], n[1], n[2]);
        }

        private sealed class Release
        {
            public Version Version;
            public string Tag, Notes, Page, SetupUrl, SumsUrl;
        }

        // ------------------------------------------------------------ checking

        public async void Check(bool userInitiated)
        {
            if (busy) return;
            // Builds without a version (the csproj default, 0.1.0) only check when asked.
            if (!userInitiated && (!settings.AutoUpdate || Current == new Version(0, 1, 0))) return;
            busy = true;
            Release rel = null;
            string problem = null;
            try { rel = await Latest(); }
            catch (Exception e) { problem = e is HttpRequestException || e is TaskCanceledException ? e.Message : e.ToString(); }
            busy = false;
            if (rel == null)
            {
                AppLog.Write("Update check failed: " + (problem ?? "no release"));
                if (userInitiated)
                    Tell("Couldn't check for updates", (problem ?? "GitHub gave no usable answer.") + " Try again later.", MessageBoxIcon.Warning);
                return;
            }
            if (rel.Version <= Current)
            {
                if (userInitiated) Tell("Workbench is up to date", $"You have the latest version, {Show(Current)}.", MessageBoxIcon.Information);
                return;
            }
            if (!userInitiated && settings.SkippedVersion == Show(rel.Version)) return;
            Offer(rel);
        }

        private static async Task<Release> Latest()
        {
            // WORKBENCH_UPDATE_URL: a test server's "latest release" JSON (development only).
            string api = Environment.GetEnvironmentVariable("WORKBENCH_UPDATE_URL");
            if (string.IsNullOrEmpty(api)) api = $"https://api.github.com/repos/{Repo}/releases/latest";
            using (var req = new HttpRequestMessage(HttpMethod.Get, api))
            {
                req.Headers.Accept.ParseAdd("application/vnd.github+json");
                using (var cts = new CancellationTokenSource(TimeSpan.FromSeconds(20)))
                using (var resp = await Http.Value.SendAsync(req, cts.Token))
                {
                    if (!resp.IsSuccessStatusCode)
                        throw new HttpRequestException($"GitHub answered with status {(int)resp.StatusCode}.");
                    var d = Json.ParseObject(await resp.Content.ReadAsStringAsync());
                    var version = Parse(d.Str("tag_name"));
                    if (version == null) return null;
                    var rel = new Release
                    {
                        Version = version, Tag = d.Str("tag_name"),
                        Notes = d.Str("body") ?? "", Page = d.Str("html_url"),
                    };
                    if (d.Get("assets") is IEnumerable assets)
                        foreach (var a in assets.OfType<Dictionary<string, object>>())
                        {
                            string name = a.Str("name"), url = a.Str("browser_download_url");
                            if (name == SetupAsset) rel.SetupUrl = url;
                            else if (name == SumsAsset) rel.SumsUrl = url;
                        }
                    return rel;
                }
            }
        }

        private void Offer(Release rel)
        {
            form.BringWindowToFront();
            string notes = PlainNotes(rel.Notes);
            if (notes.Length > 700) notes = notes.Substring(0, 700) + "…";
            using (var dlg = new UpdatePrompt(
                $"Workbench {Show(rel.Version)} is available",
                $"You have {Show(Current)}. Update now? Workbench stops its tools, installs the update and reopens.",
                notes))
            {
                var answer = dlg.ShowDialog(form);
                if (answer == DialogResult.Yes) _ = Install(rel);
                else if (answer == DialogResult.Ignore)
                {
                    settings.SkippedVersion = Show(rel.Version);
                    settings.Save();
                }
            }
        }

        /// Release notes as plain text: GitHub's Markdown without heading marks, bold, code marks,
        /// link targets, "by @user in <url>", the New Contributors section or the Full Changelog line.
        public static string PlainNotes(string markdown)
        {
            var lines = new List<string>();
            bool skipSection = false;
            foreach (string raw in (markdown ?? "").Replace("\r", "").Split('\n'))
            {
                string l = raw.Trim();
                if (l.StartsWith("<!--") || l.Contains("Full Changelog")) continue;
                if (l.StartsWith("#"))
                {
                    l = l.TrimStart('#').Trim();
                    skipSection = string.Equals(l, "New Contributors", StringComparison.OrdinalIgnoreCase);
                }
                if (skipSection) continue;
                if (l.StartsWith("* ") || l.StartsWith("- ") || l.StartsWith("+ ")) l = "• " + l.Substring(2);
                l = Regex.Replace(l, @"\[([^\]]*)\]\([^)]*\)", "$1");
                l = Regex.Replace(l, @" by @[A-Za-z0-9_.-]+( in https?://\S+)?$", "");
                l = Regex.Replace(l, @"\*\*|__|`", "");
                lines.Add(l);
            }
            return Regex.Replace(string.Join("\n", lines), @"\n{3,}", "\n\n").Trim();
        }

        // ------------------------------------------------------------ installing

        private async Task Install(Release rel)
        {
            if (rel.SetupUrl == null || rel.SumsUrl == null)
            {
                Fallback("This release has no installer or checksum file. Download it from the release page instead.", rel.Page);
                return;
            }
            busy = true;
            string dir = Path.Combine(Path.GetTempPath(), "Workbench-update");
            string setup = Path.Combine(dir, $"Workbench-Setup-{Show(rel.Version)}.exe");
            var progress = new DownloadProgress($"Downloading Workbench {Show(rel.Version)}…");
            progress.Show(form);
            bool ok = false;
            try
            {
                Directory.CreateDirectory(dir);
                string sums = await Http.Value.GetStringAsync(rel.SumsUrl);
                string want = sums.Split('\n')
                    .Select(l => l.Trim().Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries))
                    .Where(f => f.Length >= 2 && f[f.Length - 1].TrimStart('*') == SetupAsset)
                    .Select(f => f[0].ToLowerInvariant()).FirstOrDefault();
                if (want == null) throw new InvalidDataException("The release's checksum file doesn't list the installer.");

                string got = await Download(rel.SetupUrl, setup, progress);
                if (got != want)
                    throw new InvalidDataException("The download doesn't match the published checksum, so it was discarded.");
                ok = true;
            }
            catch (OperationCanceledException) when (progress.Cancelled) { }
            catch (Exception e)
            {
                AppLog.Write("Update failed: " + e);
                progress.Close();
                Tell("The update wasn't installed",
                     e is InvalidDataException ? e.Message : "The download failed: " + e.Message, MessageBoxIcon.Error);
            }
            finally
            {
                busy = false;
                if (!progress.IsDisposed) progress.Close();
                if (!ok) TryDelete(setup);
            }
            if (!ok) return;

            if (!form.ReadyToQuitForUpdate()) { TryDelete(setup); return; }
            if (!StartHelper(setup))
            {
                TryDelete(setup);
                Tell("The update wasn't installed", "Couldn't start the installer. Show log has the details.", MessageBoxIcon.Error);
                return;
            }
            AppLog.Write($"Updating to {Show(rel.Version)}: quitting so the installer can run.");
            form.QuitForUpdate();
        }

        /// Streams `url` to `path`, hashing it on the way; returns the SHA-256 (lowercase hex).
        private static async Task<string> Download(string url, string path, DownloadProgress progress)
        {
            using (var resp = await Http.Value.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, progress.Token))
            {
                if (!resp.IsSuccessStatusCode)
                    throw new HttpRequestException($"The server answered with status {(int)resp.StatusCode}.");
                long total = resp.Content.Headers.ContentLength ?? -1;
                using (var src = await resp.Content.ReadAsStreamAsync())
                using (var dst = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None))
                using (var sha = SHA256.Create())
                {
                    var buf = new byte[1 << 16];
                    long done = 0;
                    int n;
                    while ((n = await src.ReadAsync(buf, 0, buf.Length, progress.Token)) > 0)
                    {
                        await dst.WriteAsync(buf, 0, n, progress.Token);
                        sha.TransformBlock(buf, 0, n, null, 0);
                        done += n;
                        progress.Report(done, total);
                    }
                    sha.TransformFinalBlock(buf, 0, 0);
                    return string.Concat(sha.Hash.Select(b => b.ToString("x2")));
                }
            }
        }

        /// A hidden PowerShell that waits for this process to exit, runs the installer silently
        /// (it keeps the install folder and shortcut choices of the first install), then reopens Workbench.
        private static bool StartHelper(string setup)
        {
            // PowerShell also ends a '…' string at the curly quotes.
            string Q(string s) => "'" + Regex.Replace(s, "['\u2018\u2019\u201A\u201B]", "$0$0") + "'";
            string exe = Application.ExecutablePath;
            string log = Path.Combine(Paths.Logs, "workbench.log");
            string script = string.Join("\n", new[]
            {
                "$ErrorActionPreference = 'SilentlyContinue'",
                $"Wait-Process -Id {Process.GetCurrentProcess().Id} -Timeout 600",
                $"$p = Start-Process -FilePath {Q(setup)} -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART' -Wait -PassThru",
                $"Add-Content -LiteralPath {Q(log)} -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' updater: installer exit code ' + $p.ExitCode)",
                $"Remove-Item -LiteralPath {Q(setup)} -Force",
                $"Start-Process -FilePath {Q(exe)}",
            });
            string encoded = Convert.ToBase64String(Encoding.Unicode.GetBytes(script));
            string ps = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            try
            {
                var psi = new ProcessStartInfo(ps,
                    "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand " + encoded)
                {
                    UseShellExecute = false, CreateNoWindow = true,
                    WorkingDirectory = Path.GetTempPath(),
                };
                using (Process.Start(psi)) { }
                return true;
            }
            catch (Exception e)
            {
                AppLog.Write("Starting the update helper failed: " + e);
                return false;
            }
        }

        // ------------------------------------------------------------ helpers

        private static string Show(Version v) => $"{v.Major}.{v.Minor}.{v.Build}";

        private static void TryDelete(string path)
        {
            try { if (File.Exists(path)) File.Delete(path); } catch (Exception) { }
        }

        private void Tell(string title, string text, MessageBoxIcon icon) =>
            MessageBox.Show(form, text, title, MessageBoxButtons.OK, icon);

        private void Fallback(string text, string page)
        {
            if (MessageBox.Show(form, text + "\n\nOpen the download page?", "Updating Workbench",
                                MessageBoxButtons.YesNo, MessageBoxIcon.Information) == DialogResult.Yes
                && page != null && page.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
                Shell.Open(page);
        }
    }

    /// "Workbench x is available": Update Now (Yes), Later (No), Skip This Version (Ignore).
    internal sealed class UpdatePrompt : Form
    {
        public UpdatePrompt(string title, string text, string notes)
        {
            Text = "Workbench Update";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = MinimizeBox = ShowInTaskbar = false;
            StartPosition = FormStartPosition.CenterParent;
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoSize = true;
            AutoSizeMode = AutoSizeMode.GrowAndShrink;
            Padding = new Padding(16);
            Font = SystemFonts.MessageBoxFont;

            var layout = new FlowLayoutPanel
            {
                FlowDirection = FlowDirection.TopDown, AutoSize = true, WrapContents = false, Dock = DockStyle.Fill,
            };
            layout.Controls.Add(new Label
            {
                Text = title, AutoSize = true, MaximumSize = new Size(440, 0),
                Font = new Font(Font.FontFamily, Font.Size * 1.25f, FontStyle.Bold), Margin = new Padding(0, 0, 0, 8),
            });
            layout.Controls.Add(new Label { Text = text, AutoSize = true, MaximumSize = new Size(440, 0), Margin = new Padding(0, 0, 0, 8) });
            if (!string.IsNullOrEmpty(notes))
                layout.Controls.Add(new TextBox
                {
                    Text = notes.Replace("\n", "\r\n"), Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical,
                    Size = new Size(440, 140), Margin = new Padding(0, 0, 0, 12), TabStop = false,
                });
            var buttons = new FlowLayoutPanel { FlowDirection = FlowDirection.RightToLeft, AutoSize = true, Width = 440, Margin = Padding.Empty };
            Button B(string t, DialogResult r) =>
                new Button { Text = t, DialogResult = r, AutoSize = true, MinimumSize = new Size(96, 0), Margin = new Padding(6, 0, 0, 0) };
            var update = B("&Update Now", DialogResult.Yes);
            var later = B("&Later", DialogResult.No);
            buttons.Controls.AddRange(new Control[] { update, later, B("&Skip This Version", DialogResult.Ignore) });
            layout.Controls.Add(buttons);
            Controls.Add(layout);
            AcceptButton = update;
            CancelButton = later;
        }
    }

    /// Download progress with Cancel.
    internal sealed class DownloadProgress : Form
    {
        private readonly ProgressBar bar = new ProgressBar { Width = 360, Style = ProgressBarStyle.Marquee };
        private readonly Label label = new Label { AutoSize = true };
        private readonly CancellationTokenSource cts = new CancellationTokenSource();

        public CancellationToken Token => cts.Token;
        public bool Cancelled => cts.IsCancellationRequested;

        public DownloadProgress(string text)
        {
            Text = "Updating Workbench";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = MinimizeBox = ShowInTaskbar = false;
            ControlBox = false;
            StartPosition = FormStartPosition.CenterParent;
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoSize = true;
            AutoSizeMode = AutoSizeMode.GrowAndShrink;
            Padding = new Padding(16);
            Font = SystemFonts.MessageBoxFont;
            label.Text = text;
            var cancel = new Button { Text = "Cancel", AutoSize = true, Anchor = AnchorStyles.Right };
            cancel.Click += (s, e) => cts.Cancel();
            var layout = new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, AutoSize = true, WrapContents = false };
            label.Margin = new Padding(0, 0, 0, 8);
            bar.Margin = new Padding(0, 0, 0, 12);
            layout.Controls.AddRange(new Control[] { label, bar, cancel });
            Controls.Add(layout);
            CancelButton = cancel;
        }

        public void Report(long done, long total)
        {
            if (IsDisposed) return;
            if (total > 0)
            {
                if (bar.Style != ProgressBarStyle.Continuous) bar.Style = ProgressBarStyle.Continuous;
                bar.Value = (int)Math.Min(100, done * 100 / total);
                label.Text = $"Downloading… {done / 1e6:0} of {total / 1e6:0} MB";
            }
            else label.Text = $"Downloading… {done / 1e6:0} MB";
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) cts.Dispose();
            base.Dispose(disposing);
        }
    }
}

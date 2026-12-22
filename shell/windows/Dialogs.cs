// Native pieces of UI: the status pane, the download notice, prompts, the
// unsaved-changes question and PDF printing.

using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace Workbench
{
    /// "Starting…", "Setting up… (log tail)", "Couldn't start. [Retry]".
    internal sealed class StatusPane : UserControl, IThemed
    {
        private readonly ProgressBar spinner = new ProgressBar { Style = ProgressBarStyle.Marquee, MarqueeAnimationSpeed = 30 };
        private readonly Label title = new Label { AutoSize = false, TextAlign = ContentAlignment.MiddleCenter };
        private readonly MutedLabel detail = new MutedLabel { AutoSize = false, TextAlign = ContentAlignment.TopCenter };
        private readonly TextBox log = new TextBox
        {
            Multiline = true, ReadOnly = true, WordWrap = false, ScrollBars = ScrollBars.Horizontal,
            BorderStyle = BorderStyle.FixedSingle, TabStop = false,
        };
        private readonly Button retry = new Button { Text = "Retry", AutoSize = true };
        private readonly LinkLabel showLog = new LinkLabel { Text = "Show log", AutoSize = true };

        public event Action Retry;
        public event Action ShowLog;

        public StatusPane()
        {
            Font = SystemFonts.MessageBoxFont;
            title.Font = new Font(Font.FontFamily, Font.SizeInPoints * 1.35f, FontStyle.Bold);
            log.Font = new Font("Consolas", Font.SizeInPoints * 0.95f);
            retry.Click += (s, e) => Retry?.Invoke();
            showLog.LinkClicked += (s, e) => ShowLog?.Invoke();
            Controls.AddRange(new Control[] { spinner, title, detail, log, retry, showLog });
            Resize += (s, e) => Arrange();
        }

        public void ApplyTheme(Palette p)
        {
            BackColor = p.Content;
            ForeColor = p.Text;
        }

        public void Set(string titleText, string detailText, bool busy, string logText, bool canRetry)
        {
            title.Text = titleText;
            detail.Text = detailText ?? "";
            spinner.Visible = busy;
            log.Visible = !string.IsNullOrEmpty(logText);
            if (log.Visible && log.Text != logText)
            {
                log.Text = logText;
                log.SelectionStart = log.TextLength;
                log.ScrollToCaret();
            }
            retry.Visible = canRetry;
            showLog.Visible = canRetry || log.Visible;
            Arrange();
            if (canRetry && ContainsFocus) retry.Focus();
        }

        private void Arrange()
        {
            float k = DeviceDpi / 96f;
            int w = Math.Min(ClientSize.Width - (int)(40 * k), (int)(680 * k));
            if (w < 100) return;
            int x = (ClientSize.Width - w) / 2;
            int gap = (int)(10 * k);
            var parts = new List<(Control c, int h)>();
            if (spinner.Visible) parts.Add((spinner, (int)(6 * k)));
            parts.Add((title, TextRenderer.MeasureText(title.Text, title.Font, new Size(w, 0), TextFormatFlags.WordBreak).Height + 4));
            if (detail.Text.Length > 0)
                parts.Add((detail, TextRenderer.MeasureText(detail.Text, detail.Font, new Size(w, 0), TextFormatFlags.WordBreak).Height + 4));
            if (log.Visible) parts.Add((log, Math.Min(log.Font.Height * 15 + 8, Math.Max(log.Font.Height * 4, ClientSize.Height / 2))));
            int buttons = Math.Max(retry.Visible ? retry.PreferredSize.Height : 0, showLog.Visible ? showLog.PreferredSize.Height : 0);
            int total = parts.Sum(p => p.h) + gap * parts.Count + buttons;
            int y = Math.Max(gap, (ClientSize.Height - total) / 2);
            foreach (var (c, h) in parts)
            {
                int cw = c == spinner ? (int)(160 * k) : w;
                c.SetBounds(x + (w - cw) / 2, y, cw, h);
                y += h + gap;
            }
            int bx = x + w / 2;
            if (retry.Visible && showLog.Visible)
            {
                int both = retry.PreferredSize.Width + gap * 2 + showLog.PreferredSize.Width;
                retry.SetBounds(bx - both / 2, y, retry.PreferredSize.Width, retry.PreferredSize.Height);
                showLog.Location = new Point(retry.Right + gap * 2, y + (retry.Height - showLog.PreferredSize.Height) / 2);
            }
            else if (retry.Visible) retry.Location = new Point(bx - retry.PreferredSize.Width / 2, y);
            else if (showLog.Visible) showLog.Location = new Point(bx - showLog.PreferredSize.Width / 2, y);
        }
    }

    /// The download notice at the bottom of the window, with Show in folder.
    internal sealed class Toast : Panel, IThemed
    {
        private readonly Label text = new Label { AutoSize = true, BackColor = Color.Transparent };
        private readonly LinkLabel show = new LinkLabel
        {
            Text = "Show in folder", AutoSize = true, BackColor = Color.Transparent,
        };
        private readonly Label close = new Label { Text = "✕", AutoSize = true, Cursor = Cursors.Hand, BackColor = Color.Transparent };
        private readonly Timer timer = new Timer();
        private string path;

        public Toast()
        {
            Visible = false;
            Font = SystemFonts.MessageBoxFont;
            Controls.AddRange(new Control[] { text, show, close });
            show.LinkClicked += (s, e) => { if (path != null) Native.RevealInExplorer(path); Hide(); };
            close.Click += (s, e) => Hide();
            timer.Tick += (s, e) => { timer.Stop(); Hide(); };
        }

        public void ApplyTheme(Palette p)
        {
            BackColor = p.ToastBack;
            text.ForeColor = p.ToastText;
            close.ForeColor = p.ToastMuted;
        }

        public void Show(string message, string revealPath)
        {
            path = revealPath;
            text.Text = message;
            show.Visible = revealPath != null;
            timer.Stop();
            timer.Interval = revealPath != null ? 8000 : 60000;
            timer.Start();
            Visible = true;  // before measuring: a hidden notice reports its link as hidden too
            Reposition();
            BringToFront();
            Invalidate(true);
        }

        public void Reposition()
        {
            if (Parent == null) return;
            float k = DeviceDpi / 96f;
            int pad = (int)(10 * k), gap = (int)(12 * k);
            int maxText = Math.Max(100, (int)(Parent.ClientSize.Width * 0.9) - pad * 2 - gap * 2 -
                                        (show.Visible ? show.PreferredSize.Width : 0) - close.PreferredSize.Width);
            text.MaximumSize = new Size(maxText, 0);
            int h = Math.Max(text.PreferredSize.Height, show.PreferredSize.Height) + pad * 2;
            text.Location = new Point(pad, (h - text.PreferredSize.Height) / 2);
            int x = text.Right + gap;
            if (show.Visible) { show.Location = new Point(x, (h - show.PreferredSize.Height) / 2); x = show.Right + gap; }
            close.Location = new Point(x, (h - close.PreferredSize.Height) / 2);
            int w = close.Right + pad;
            SetBounds((Parent.ClientSize.Width - w) / 2, Parent.ClientSize.Height - h - (int)(20 * k), w, h);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) timer.Dispose();
            base.Dispose(disposing);
        }
    }

    internal static class Dialogs
    {
        /// "PDF files (*.pdf)|*.pdf" for ["pdf"]; "" (anything) for no types.
        public static string Filter(IList<string> exts, bool includeAll)
        {
            if (exts == null || exts.Count == 0) return includeAll ? "All files (*.*)|*.*" : "";
            string pattern = string.Join(";", exts.Select(e => "*." + e));
            string name = exts.Count == 1 ? exts[0].ToUpperInvariant() + " files" : "Supported files";
            return $"{name} ({pattern})|{pattern}" + (includeAll ? "|All files (*.*)|*.*" : "");
        }

        /// Asks before stopping or quitting tools with unsaved changes: true = go ahead.
        public static bool ConfirmDiscard(IWin32Window owner, IEnumerable<Tool> tools, string verb)
        {
            var dirty = tools.Where(t => t.Dirty).ToList();
            if (dirty.Count == 0) return true;
            var names = dirty.Select(t => t.M.Name).ToList();
            string list = names.Count == 1 ? names[0]
                : string.Join(", ", names.Take(names.Count - 1)) + " and " + names[names.Count - 1];
            return Ask(owner, "Workbench",
                $"{list} {(dirty.Count == 1 ? "has" : "have")} unsaved changes.",
                $"{verb} anyway? Your changes will be lost.", $"{verb} Anyway");
        }

        /// A question with a destructive button and Cancel (the default).
        public static bool Ask(IWin32Window owner, string caption, string message, string detail, string destructive)
        {
            using (var f = new DialogForm(caption))
            {
                var msg = new Label { Text = message, AutoSize = true, Font = new Font(f.Font, FontStyle.Bold) };
                var det = new Label { Text = detail, AutoSize = true };
                var go = new Button { Text = destructive, AutoSize = true, DialogResult = DialogResult.OK };
                var cancel = new Button { Text = "Cancel", AutoSize = true, DialogResult = DialogResult.Cancel };
                f.Build(new Control[] { msg, det }, new[] { go, cancel });
                f.AcceptButton = cancel;
                f.CancelButton = cancel;
                f.ActiveControl = cancel;
                System.Media.SystemSounds.Exclamation.Play();
                return f.ShowDialog(owner) == DialogResult.OK;
            }
        }

        /// A notice with OK.
        public static void Tell(IWin32Window owner, string caption, string text, MessageBoxIcon icon = MessageBoxIcon.None) =>
            Message(owner, caption, text, icon, "OK", null);

        /// A question: true for `yes` (the default button).
        public static bool Confirm(IWin32Window owner, string caption, string text, MessageBoxIcon icon = MessageBoxIcon.None,
                                   string yes = "OK", string no = "Cancel") =>
            Message(owner, caption, text, icon, yes, no);

        /// Whether a window is a Tell or Confirm message, which needn't be closed before quitting.
        public static bool IsMessage(Form f) => f is DialogForm d && d.IsMessage;

        // Windows' own message boxes are always light. Like them, this one copies its text with Ctrl+C.
        private static bool Message(IWin32Window owner, string caption, string text, MessageBoxIcon icon, string yes, string no)
        {
            if (owner is Control c && (c.IsDisposed || !c.Visible)) owner = null;
            bool minimized = ((owner as Control)?.TopLevelControl as Form)?.WindowState == FormWindowState.Minimized;
            using (var f = new DialogForm(caption) { IsMessage = true, AccessibleRole = AccessibleRole.Dialog })
            {
                if (minimized) f.StartPosition = FormStartPosition.CenterScreen;
                if (owner == null) { f.StartPosition = FormStartPosition.CenterScreen; f.ShowInTaskbar = true; }
                float k = f.DeviceDpi / 96f;
                var body = new FlowLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, WrapContents = false };
                Icon glyph = null;
                var sound = System.Media.SystemSounds.Beep;
                switch (icon)
                {
                    case MessageBoxIcon.Error: glyph = SystemIcons.Error; sound = System.Media.SystemSounds.Hand; break;
                    case MessageBoxIcon.Warning: glyph = SystemIcons.Warning; sound = System.Media.SystemSounds.Exclamation; break;
                    case MessageBoxIcon.Information: glyph = SystemIcons.Information; sound = System.Media.SystemSounds.Asterisk; break;
                }
                using (var picture = glyph?.ToBitmap())
                {
                    if (picture != null)
                        body.Controls.Add(new PictureBox
                        {
                            Image = picture, SizeMode = PictureBoxSizeMode.Zoom,
                            Size = new Size((int)(32 * k), (int)(32 * k)), Margin = new Padding(0, 0, (int)(12 * k), 0),
                        });
                    body.Controls.Add(MessageText(text ?? "", f.Font, (int)(420 * k), Screen.FromPoint(Cursor.Position).WorkingArea.Height / 2));

                    var ok = new Button { Text = yes, AutoSize = true, DialogResult = DialogResult.OK };
                    var cancel = no == null ? null : new Button { Text = no, AutoSize = true, DialogResult = DialogResult.Cancel };
                    f.Build(new Control[] { body }, cancel == null ? new[] { ok } : new[] { ok, cancel });
                    f.AcceptButton = ok;
                    f.CancelButton = cancel ?? ok;
                    f.ActiveControl = ok;
                    f.AccessibleDescription = text;
                    f.KeyPreview = true;
                    f.KeyDown += (s, e) =>
                    {
                        if (e.KeyData != (Keys.Control | Keys.C) || f.ActiveControl is TextBox || string.IsNullOrEmpty(text)) return;
                        try { Clipboard.SetText(text); } catch (System.Runtime.InteropServices.ExternalException) { }  // in use elsewhere
                    };
                    sound.Play();
                    return f.ShowDialog(owner) == DialogResult.OK;
                }
            }
        }

        // A label, or a scrolling box for text that's too tall or has words too wide to wrap.
        private static Control MessageText(string text, Font font, int width, int maxHeight)
        {
            const TextFormatFlags flags = TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix;
            var size = TextRenderer.MeasureText(text, font, new Size(width, 0), flags);
            if (size.Height <= maxHeight && size.Width <= width)
                return new Label { Text = text, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(width, 0) };
            return new TextBox
            {
                Text = text.Replace("\r\n", "\n").Replace("\n", "\r\n"), Multiline = true, ReadOnly = true, TabStop = false,
                ScrollBars = ScrollBars.Vertical, Size = new Size(width, Math.Min(maxHeight, size.Height + font.Height * 3)),
            };
        }

        /// window.prompt(); a prompt that mentions "password" hides what you type. null = Cancel.
        public static string Prompt(IWin32Window owner, string caption, string message, string defaultText, bool secret)
        {
            using (var f = new DialogForm(caption))
            {
                var msg = new Label { Text = message, AutoSize = true };
                var box = new TextBox { Text = defaultText ?? "", UseSystemPasswordChar = secret };
                box.Width = (int)(320 * f.DeviceDpi / 96f);
                var ok = new Button { Text = "OK", AutoSize = true, DialogResult = DialogResult.OK };
                var cancel = new Button { Text = "Cancel", AutoSize = true, DialogResult = DialogResult.Cancel };
                f.Build(new Control[] { msg, box }, new[] { ok, cancel });
                f.AcceptButton = ok;
                f.CancelButton = cancel;
                f.ActiveControl = box;
                box.SelectAll();
                return f.ShowDialog(owner) == DialogResult.OK ? box.Text : null;
            }
        }

        /// printPDF: the PDF in a print window, with the print dialog open. Returns when it's closed.
        public static void PrintPdf(IWin32Window owner, string path)
        {
            using (var f = new PrintForm(path)) f.ShowDialog(owner);
        }

        private sealed class DialogForm : ThemedForm
        {
            public bool IsMessage;

            public DialogForm(string caption)
            {
                Text = caption;
                FormBorderStyle = FormBorderStyle.FixedDialog;
                MinimizeBox = MaximizeBox = false;
                ShowInTaskbar = false;
                StartPosition = FormStartPosition.CenterParent;
                AutoScaleMode = AutoScaleMode.Dpi;
                Font = SystemFonts.MessageBoxFont;
                AutoSize = true;
                AutoSizeMode = AutoSizeMode.GrowAndShrink;
            }

            public void Build(Control[] body, Button[] buttons)
            {
                float k = DeviceDpi / 96f;
                var col = new FlowLayoutPanel
                {
                    FlowDirection = FlowDirection.TopDown, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink,
                    Padding = new Padding((int)(16 * k)), WrapContents = false, Dock = DockStyle.Fill,
                };
                foreach (var c in body)
                {
                    c.Margin = new Padding(0, 0, 0, (int)(10 * k));
                    if (c is Label l) l.MaximumSize = new Size((int)(420 * k), 0);
                    col.Controls.Add(c);
                }
                var row = new FlowLayoutPanel
                {
                    FlowDirection = FlowDirection.RightToLeft, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink,
                    Anchor = AnchorStyles.Right, Margin = new Padding(0, (int)(6 * k), 0, 0), WrapContents = false,
                };
                foreach (var b in buttons.Reverse())
                {
                    b.MinimumSize = new Size((int)(80 * k), 0);
                    b.Margin = new Padding((int)(8 * k), 0, 0, 0);
                    row.Controls.Add(b);
                }
                col.Controls.Add(row);
                Controls.Add(col);
            }
        }

        /// The PDF in WebView2's viewer; the browser's print dialog opens once it's shown.
        private sealed class PrintForm : ThemedForm
        {
            private readonly string path;
            private readonly WebView2 web = new WebView2 { Dock = DockStyle.Fill };
            private bool printed;

            public PrintForm(string path)
            {
                this.path = path;
                Text = "Print – " + Path.GetFileName(path);
                StartPosition = FormStartPosition.CenterParent;
                ShowInTaskbar = false;
                AutoScaleMode = AutoScaleMode.Dpi;
                float k = DeviceDpi / 96f;
                Size = new Size((int)(900 * k), (int)(760 * k));
                MinimizeBox = false;
                KeyPreview = true;
                Controls.Add(web);
                KeyDown += (s, e) => { if (e.KeyCode == Keys.Escape) Close(); };
                web.KeyDown += (s, e) => { if (e.KeyCode == Keys.Escape) Close(); };
                Load += async (s, e) => await Init();
            }

            private async Task Init()
            {
                try
                {
                    var env = await WebEnvironment.Get();
                    await web.EnsureCoreWebView2Async(env);
                    if (IsDisposed) return;
                    var core = web.CoreWebView2;
                    core.Settings.AreDevToolsEnabled = false;
                    core.Settings.IsStatusBarEnabled = false;
                    // Only this file is shown here.
                    string fileUrl = new Uri(path).AbsoluteUri;
                    core.NavigationStarting += (s, a) =>
                    {
                        if (!string.Equals(a.Uri, fileUrl, StringComparison.OrdinalIgnoreCase) &&
                            !a.Uri.StartsWith("about:", StringComparison.OrdinalIgnoreCase)) a.Cancel = true;
                    };
                    core.NewWindowRequested += (s, a) => a.Handled = true;
                    core.DownloadStarting += (s, a) => a.Cancel = true;
                    core.NavigationCompleted += async (s, a) =>
                    {
                        if (!a.IsSuccess || printed) return;
                        printed = true;
                        await Task.Delay(700);  // let the PDF viewer finish laying out
                        if (IsDisposed) return;
                        try { core.ShowPrintUI(CoreWebView2PrintDialogKind.Browser); }
                        catch (Exception) { await core.ExecuteScriptAsync("window.print()"); }
                    };
                    core.Navigate(fileUrl);
                }
                catch (Exception e)
                {
                    if (IsDisposed) return;
                    Tell(this, "Workbench", $"Can't print “{Path.GetFileName(path)}”: {e.Message}");
                    Close();
                }
            }
        }
    }
}

// The window: menus, the sidebar of tools, the selected tool's page, routing of
// opened and dropped files, and quitting (unsaved changes first, then every tool
// stopped in parallel).

using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace Workbench
{
    internal sealed class MainForm : ThemedForm
    {
        public const string SourceUrl = "https://github.com/HuuBen5334/UnethicalToolkit";

        private readonly List<Tool> tools;
        private readonly Settings settings = Settings.Load();
        private Updater updater;
        private readonly MenuStrip menu = new MenuStrip();
        private readonly SplitContainer split = new SplitContainer();
        private readonly ListBox sidebar = new ListBox();
        private readonly Panel content = new Panel { Dock = DockStyle.Fill };
        private readonly Toast toast = new Toast();
        private readonly ThemedToolTip tip = new ThemedToolTip();
        private readonly ContextMenuStrip sideMenu = new ContextMenuStrip();
        private List<string> openedEarly;
        private bool dialogOpen;
        private bool quitting, quitDone, discardConfirmed;
        private FormWindowState lastState = FormWindowState.Normal;
        private int tipIndex = -1;

        public Tool Current { get; private set; }

        public MainForm(IEnumerable<string> files)
        {
            openedEarly = files.ToList();
            Text = "Workbench";
            AutoScaleMode = AutoScaleMode.Dpi;
            Font = SystemFonts.MessageBoxFont;
            try
            {
                using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("Workbench.workbench.ico"))
                    if (s != null) Icon = new Icon(s);
            }
            catch (Exception) { }

            float k = DeviceDpi / 96f;
            MinimumSize = new Size((int)(720 * k), (int)(480 * k));
            StartPosition = FormStartPosition.Manual;
            var area = Screen.PrimaryScreen.WorkingArea;
            var size = new Size(Math.Min((int)(1180 * k), area.Width), Math.Min((int)(800 * k), area.Height));
            Bounds = new Rectangle(area.X + (area.Width - size.Width) / 2, area.Y + (area.Height - size.Height) / 2,
                                   size.Width, size.Height);
            if (settings.Bounds is Rectangle b && b.Width >= 400 && b.Height >= 300 &&
                Screen.AllScreens.Any(sc => sc.WorkingArea.IntersectsWith(new Rectangle(b.X, b.Y, b.Width, 40))))
                Bounds = b;
            if (settings.Maximized) WindowState = FormWindowState.Maximized;

            tools = LoadTools();
            foreach (var t in tools)
            {
                var tool = t;
                tool.PageFactory = () => CreatePage(tool);
                tool.Changed += () => { sidebar.Invalidate(); if (tool == Current) UpdateTitle(); };
            }

            BuildSidebar(k);
            split.Dock = DockStyle.Fill;
            split.FixedPanel = FixedPanel.Panel1;
            split.Panel1.Controls.Add(sidebar);
            split.Panel1.Controls.Add(UpdatesButton(k));
            sidebar.BringToFront();   // the list fills what the button leaves
            split.Panel2.Controls.Add(content);
            split.SplitterWidth = Math.Max(1, (int)(1 * k));
            content.Controls.Add(toast);
            content.Resize += (s, e) => { if (toast.Visible) toast.Reposition(); };

            Controls.Add(split);
            BuildMenu();
            Controls.Add(menu);
            MainMenuStrip = menu;

            Load += (s, e) =>
            {
                split.Panel1MinSize = (int)(150 * k);
                int w = settings.SidebarWidth > 0 ? settings.SidebarWidth : (int)(200 * k);
                split.SplitterDistance = Math.Max(split.Panel1MinSize, Math.Min(w, (int)(360 * k)));
                split.Panel1Collapsed = settings.SidebarHidden;
            };
            Shown += (s, e) => Launched();
            updater = new Updater(this, settings);
            Resize += (s, e) => { if (WindowState != FormWindowState.Minimized) lastState = WindowState; };
        }

        public override void ApplyTheme(Palette p)
        {
            base.ApplyTheme(p);
            split.BackColor = p.Line;  // the line between the sidebar and the page
            split.Panel1.BackColor = p.Chrome;
            split.Panel2.BackColor = p.Content;
            sidebar.BackColor = p.Chrome;
            tip.ApplyTheme();
        }

        // ---------------------------------------------------------------- tools

        private static List<Tool> LoadTools()
        {
            var found = new List<Tool>();
            try
            {
                foreach (var dir in Directory.GetDirectories(Paths.Tools))
                {
                    string manifest = Path.Combine(dir, "tool.json");
                    if (!File.Exists(manifest)) continue;
                    try { found.Add(new Tool(manifest)); }
                    catch (Exception e) { AppLog.Write($"Skipping {manifest}: {e.Message}"); }
                }
            }
            catch (Exception e) { AppLog.Write($"No tools in {Paths.Tools}: {e.Message}"); }
            var seen = new HashSet<string>();
            return found.Where(t => seen.Add(t.M.Id))
                        .OrderBy(t => t.M.Order).ThenBy(t => t.M.Name, StringComparer.Ordinal).ToList();
        }

        private ToolPage CreatePage(Tool tool)
        {
            var page = new ToolPage(tool, this);
            content.Controls.Add(page);
            toast.BringToFront();
            return page;
        }

        private void Launched()
        {
            var updateTimer = new Timer { Interval = 2000 };
            updateTimer.Tick += (s, e) => { updateTimer.Dispose(); if (!quitting) updater.Check(userInitiated: false); };
            updateTimer.Start();
            foreach (var t in tools.Where(t => t.M.Autostart)) t.Start();
            if (tools.Count == 0)
            {
                content.Controls.Add(new MutedLabel
                {
                    Text = $"No tools found in {Paths.Tools}", Dock = DockStyle.Fill,
                    TextAlign = ContentAlignment.MiddleCenter,
                });
                if (openedEarly.Count > 0) System.Media.SystemSounds.Beep.Play();
                openedEarly = null;
                return;
            }
            var early = openedEarly;
            openedEarly = null;
            if (early.Count == 0 || !Route(early))
            {
                int row = Math.Max(0, tools.FindIndex(t => t.M.Id == settings.SelectedTool));
                if (sidebar.SelectedIndex == row) SelectTool(tools[row]);
                else sidebar.SelectedIndex = row;
            }
        }

        private void SelectTool(Tool tool)
        {
            if (tool == null || tool == Current) return;
            var previous = Current;
            Current = tool;
            settings.SelectedTool = tool.M.Id;
            settings.Save();
            var page = tool.Page;
            page.Visible = true;
            page.BringToFront();
            toast.BringToFront();
            if (previous != null && previous.HasPage) previous.Page.Visible = false;
            UpdateTitle();
            if (tool.State == ToolState.Stopped) tool.Start();
            if (!sidebar.Focused) page.FocusContent();
        }

        /// Selects a tool in the sidebar (which shows it, and starts it if it's stopped).
        private void ShowTool(Tool tool)
        {
            int row = tools.IndexOf(tool);
            if (row < 0) return;
            if (Current == tool) { if (tool.State == ToolState.Stopped) tool.Start(); }
            else if (sidebar.SelectedIndex != row) sidebar.SelectedIndex = row;
            else SelectTool(tool);
        }

        private void UpdateTitle()
        {
            Text = Current == null ? "Workbench" : $"Workbench – {Current.M.Name}";
        }

        public bool SidebarFocused => sidebar.Focused;

        public void BringWindowToFront()
        {
            if (WindowState == FormWindowState.Minimized) WindowState = lastState;
            if (!Visible) Show();
            Activate();
            Native.SetForegroundWindow(Handle);
        }

        // ---------------------------------------------------------------- Open With and drops

        /// Files from the command line of a second launch (Explorer's Open With).
        public void OpenFromSecondInstance(IList<string> paths)
        {
            if (quitting) return;
            if (openedEarly != null) { openedEarly.AddRange(paths); return; }  // not shown yet
            if (paths.Count == 0 || !Route(paths)) BringWindowToFront();
        }

        /// Each file goes to the first tool (sidebar order) that opens its extension.
        private bool Route(IList<string> paths)
        {
            var groups = new List<(Tool tool, List<string> paths)>();
            int routed = 0;
            foreach (var p in paths)
            {
                string ext = Paths.NormExt(Path.GetExtension(p));
                var t = ext.Length == 0 ? null : tools.FirstOrDefault(x => x.Opens.Contains(ext));
                if (t == null) continue;
                int i = groups.FindIndex(g => g.tool == t);
                if (i >= 0) groups[i].paths.Add(p); else groups.Add((t, new List<string> { p }));
                routed++;
            }
            if (routed < paths.Count) System.Media.SystemSounds.Beep.Play();
            if (groups.Count == 0) return false;
            ShowTool(groups[0].tool);
            foreach (var g in groups) g.tool.Open(g.paths);
            BringWindowToFront();
            return true;
        }

        // ---------------------------------------------------------------- dialogs and notices

        /// The page's dialogs: only the tool in front, one at a time.
        public bool BeginDialog(Tool tool, Action<bool, object, string> reply)
        {
            if (Current != tool || !Visible) { reply(false, null, $"{tool.M.Name} isn't in front."); return false; }
            if (dialogOpen) { reply(false, null, "Another dialog is already open."); return false; }
            dialogOpen = true;
            return true;
        }

        public void EndDialog() => dialogOpen = false;

        public void Toast(string message, string revealPath)
        {
            if (!IsDisposed && !quitting) toast.Show(message, revealPath);
        }

        public void ShowLog(Tool tool)
        {
            try
            {
                Directory.CreateDirectory(Paths.Logs);
                if (!File.Exists(tool.LogPath)) File.WriteAllText(tool.LogPath, "");
            }
            catch (Exception) { }
            Shell.Open(tool.LogPath);
        }

        // ---------------------------------------------------------------- sidebar

        /// "Check for Updates" under the tool list (the same check as Help > Check for Updates…).
        private Control UpdatesButton(float k)
        {
            var b = new SidebarButton
            {
                Text = "Check for Updates",
                Dock = DockStyle.Bottom,
                Height = (int)(36 * k),
                TextAlign = ContentAlignment.MiddleLeft,
                Padding = new Padding((int)(10 * k), 0, 0, 0),
                Font = Font,
                Cursor = Cursors.Hand,
                TabStop = false,
            };
            b.Click += (s, e) => updater.Check(userInitiated: true);
            return b;
        }

        private void BuildSidebar(float k)
        {
            sidebar.Dock = DockStyle.Fill;
            sidebar.BorderStyle = BorderStyle.None;
            sidebar.DrawMode = DrawMode.OwnerDrawFixed;
            sidebar.ItemHeight = (int)(34 * k);
            sidebar.IntegralHeight = false;
            sidebar.Font = Font;
            foreach (var t in tools) sidebar.Items.Add(t);
            sidebar.DrawItem += DrawToolItem;
            sidebar.GotFocus += (s, e) => sidebar.Invalidate();
            sidebar.LostFocus += (s, e) => sidebar.Invalidate();
            sidebar.SelectedIndexChanged += (s, e) =>
            {
                if (sidebar.SelectedIndex >= 0 && sidebar.SelectedIndex < tools.Count) SelectTool(tools[sidebar.SelectedIndex]);
            };
            sidebar.MouseMove += (s, e) =>
            {
                int i = sidebar.IndexFromPoint(e.Location);
                if (i == tipIndex) return;
                tipIndex = i;
                tip.SetToolTip(sidebar, i >= 0 && i < tools.Count
                    ? $"{tools[i].M.Name}: {tools[i].State.ToString().ToLowerInvariant()}" : "");
            };
            sidebar.ContextMenuStrip = sideMenu;
            sideMenu.Opening += (s, e) =>
            {
                int i = sidebar.IndexFromPoint(sidebar.PointToClient(Cursor.Position));
                if (i < 0 || i >= tools.Count) { e.Cancel = true; return; }
                BuildToolMenu(sideMenu.Items, tools[i]);
                e.Cancel = false;
            };
            // Files dropped on the sidebar go where Open With would send them.
            sidebar.AllowDrop = true;
            sidebar.DragEnter += (s, e) =>
                e.Effect = e.Data.GetDataPresent(DataFormats.FileDrop) ? DragDropEffects.Copy : DragDropEffects.None;
            sidebar.DragDrop += (s, e) =>
            {
                if (e.Data.GetData(DataFormats.FileDrop) is string[] files && files.Length > 0)
                    BeginInvoke((Action)(() => Route(files)));
            };
        }

        private void DrawToolItem(object sender, DrawItemEventArgs e)
        {
            if (e.Index < 0 || e.Index >= tools.Count) return;
            var t = tools[e.Index];
            var g = e.Graphics;
            var p = Theme.Current;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            float k = sidebar.DeviceDpi / 96f;
            bool selected = (e.State & DrawItemState.Selected) != 0;
            var r = e.Bounds;
            using (var bg = new SolidBrush(sidebar.BackColor)) g.FillRectangle(bg, r);
            if (selected)
            {
                var sel = Rectangle.Inflate(r, -(int)(6 * k), -(int)(2 * k));
                var color = sidebar.Focused ? p.SelectedFocus : p.Selected;
                using (var path = Rounded(sel, (int)(5 * k)))
                using (var b = new SolidBrush(color)) g.FillPath(b, path);
            }
            int icon = (int)(20 * k);
            var iconRect = new Rectangle(r.X + (int)(14 * k), r.Y + (r.Height - icon) / 2, icon, icon);
            if (t.Icon != null) g.DrawImage(t.Icon, iconRect);
            else
            {
                using (var path = Rounded(iconRect, (int)(4 * k)))
                using (var b = new SolidBrush(p.Badge)) g.FillPath(b, path);
                using (var f = new Font(sidebar.Font.FontFamily, sidebar.Font.SizeInPoints * 0.9f, FontStyle.Bold))
                    TextRenderer.DrawText(g, t.M.Name.Substring(0, 1).ToUpperInvariant(), f, iconRect, p.BadgeText,
                        TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
            }
            int dot = (int)(8 * k);
            int dotX = r.Right - (int)(16 * k) - dot;
            var textRect = new Rectangle(iconRect.Right + (int)(8 * k), r.Y, dotX - iconRect.Right - (int)(14 * k), r.Height);
            TextRenderer.DrawText(g, t.M.Name, sidebar.Font, textRect, p.ChromeText,
                TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
            Color? dc;
            switch (t.State)
            {
                case ToolState.Running: dc = p.Running; break;
                case ToolState.Starting: case ToolState.Stopping: dc = p.Busy; break;
                case ToolState.Failed: dc = p.Failed; break;
                default: dc = null; break;
            }
            if (dc is Color c)
                using (var b = new SolidBrush(c)) g.FillEllipse(b, dotX, r.Y + (r.Height - dot) / 2, dot, dot);
        }

        private sealed class SidebarButton : Button, IThemed
        {
            public SidebarButton()
            {
                FlatStyle = FlatStyle.Flat;
                FlatAppearance.BorderSize = 0;
            }

            public void ApplyTheme(Palette p)
            {
                BackColor = p.Chrome;
                FlatAppearance.MouseOverBackColor = p.Hover;
            }

            protected override void OnPaint(PaintEventArgs e)
            {
                base.OnPaint(e);
                using (var line = new Pen(Theme.Current.Line)) e.Graphics.DrawLine(line, 0, 0, Width, 0);  // above it
            }
        }

        private static GraphicsPath Rounded(Rectangle r, int radius)
        {
            var p = new GraphicsPath();
            int d = Math.Max(1, radius * 2);
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }

        /// Start/Restart, Stop, Open in Browser, Show Log (sidebar right-click).
        private void BuildToolMenu(ToolStripItemCollection items, Tool tool)
        {
            items.Clear();
            void Add(string title, bool enabled, Action fn)
            {
                var item = new ToolStripMenuItem(title) { Enabled = enabled };
                item.Click += (s, e) => BeginInvoke(fn);
                items.Add(item);
            }
            bool running = tool.State == ToolState.Running;
            Add(running ? "Restart" : "Start", !tool.Busy && (!running || tool.CanStop), () => Restart(tool));
            Add("Stop", tool.CanStop, () => Stop(tool));
            items.Add(new ToolStripSeparator());
            Add("Open in Browser", running, () => Shell.Open(tool.Url.AbsoluteUri));
            Add("Show Log", true, () => ShowLog(tool));
        }

        private async void Restart(Tool tool)
        {
            if (tool.State != ToolState.Running) { tool.Start(); return; }
            if (!tool.CanStop) return;  // not ours
            if (!Dialogs.ConfirmDiscard(this, new[] { tool }, "Restart")) return;
            await tool.StopAsync();
            tool.Start();
        }

        private void Stop(Tool tool)
        {
            if (!tool.CanStop) return;
            if (Dialogs.ConfirmDiscard(this, new[] { tool }, "Stop")) _ = tool.StopAsync();
        }

        // ---------------------------------------------------------------- menus and shortcuts

        private void BuildMenu()
        {
            ToolStripMenuItem Item(string text, string keys, Action fn)
            {
                var i = new ToolStripMenuItem(text) { ShortcutKeyDisplayString = keys };
                i.Click += (s, e) => BeginInvoke(fn);
                return i;
            }
            var file = new ToolStripMenuItem("&File");
            file.DropDownItems.AddRange(new ToolStripItem[]
            {
                Item("Show &Tools Folder", null, () => Shell.Open(Paths.Tools)),
                Item("Show &Data Folder", null, () => { Directory.CreateDirectory(Paths.Data); Shell.Open(Paths.Data); }),
                new ToolStripSeparator(),
                Item("&Close", "Ctrl+W", CloseRequest),
                Item("E&xit", "Ctrl+Q", Close),
            });
            var view = new ToolStripMenuItem("&View");
            var reload = Item("&Reload", "Ctrl+R", () => Current?.ReloadOrStart());
            var sidebarItem = Item("Toggle &Sidebar", "Ctrl+Shift+B", ToggleSidebar);
            view.DropDownItems.AddRange(new ToolStripItem[] { reload, sidebarItem });
            view.DropDownOpening += (s, e) => reload.Enabled = Current != null && !Current.Busy;

            var toolsMenu = new ToolStripMenuItem("&Tools");
            var stop = Item("&Stop Current Tool", "Ctrl+.", StopCurrent);
            var browser = Item("Open in &Browser", "Ctrl+Shift+O", OpenInBrowser);
            var log = Item("Show &Log", "Ctrl+Shift+L", () => { if (Current != null) ShowLog(Current); });
            for (int i = 0; i < tools.Count; i++)
            {
                var t = tools[i];
                var item = Item(i < 9 ? $"&{i + 1}  {t.M.Name}" : t.M.Name, i < 9 ? $"Ctrl+{i + 1}" : null, () => ShowTool(t));
                if (t.Icon != null) item.Image = t.Icon;
                toolsMenu.DropDownItems.Add(item);
            }
            if (tools.Count > 0) toolsMenu.DropDownItems.Add(new ToolStripSeparator());
            toolsMenu.DropDownItems.AddRange(new ToolStripItem[] { stop, browser, log });
            toolsMenu.DropDownOpening += (s, e) =>
            {
                stop.Enabled = Current != null && Current.CanStop;
                browser.Enabled = Current != null && Current.State == ToolState.Running;
                log.Enabled = Current != null;
                for (int i = 0; i < tools.Count; i++)
                    ((ToolStripMenuItem)toolsMenu.DropDownItems[i]).Checked = tools[i] == Current;
            };

            var help = new ToolStripMenuItem("&Help");
            var autoUpdate = new ToolStripMenuItem("Check for Updates &Automatically") { CheckOnClick = true };
            autoUpdate.Click += (s, e) => { settings.AutoUpdate = autoUpdate.Checked; settings.Save(); };
            help.DropDownOpening += (s, e) => autoUpdate.Checked = settings.AutoUpdate;
            help.DropDownItems.AddRange(new ToolStripItem[]
            {
                Item("Check for &Updates…", null, () => updater.Check(userInitiated: true)),
                autoUpdate,
                new ToolStripSeparator(),
                Item("&Source Code and Licence", null, () => Shell.Open(SourceUrl)),
                Item("&About Workbench", null, About),
            });
            menu.Items.AddRange(new ToolStripItem[] { file, view, toolsMenu, help });
        }

        /// The window's shortcuts; null if `keys` isn't one of them.
        private Action ShortcutFor(Keys keys)
        {
            switch (keys)
            {
                case Keys.Control | Keys.R:
                case Keys.F5:
                    return () => Current?.ReloadOrStart();
                case Keys.Control | Keys.OemPeriod: return StopCurrent;
                case Keys.Control | Keys.Shift | Keys.O: return OpenInBrowser;
                case Keys.Control | Keys.Shift | Keys.L: return () => { if (Current != null) ShowLog(Current); };
                case Keys.Control | Keys.Shift | Keys.B: return ToggleSidebar;
                case Keys.Control | Keys.W:
                case Keys.Control | Keys.F4:
                    return CloseRequest;
                case Keys.Control | Keys.Q: return Close;
            }
            var key = keys & Keys.KeyCode;
            if ((keys & Keys.Modifiers) == Keys.Control)
            {
                int n = key >= Keys.D1 && key <= Keys.D9 ? key - Keys.D1
                      : key >= Keys.NumPad1 && key <= Keys.NumPad9 ? key - Keys.NumPad1 : -1;
                if (n >= 0) return () => { if (n < tools.Count) ShowTool(tools[n]); };
            }
            return null;
        }

        // Keys while the window (sidebar, menus, status pane) has focus.
        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            var action = ShortcutFor(keyData);
            if (action == null) return base.ProcessCmdKey(ref msg, keyData);
            BeginInvoke(action);
            return true;
        }

        // Keys while a page has focus (WebView2 accelerator keys, before the browser's own).
        public void HandleWebKey(KeyEventArgs e)
        {
            var action = ShortcutFor(e.KeyData);
            if (action == null) return;
            e.Handled = true;
            e.SuppressKeyPress = true;
            BeginInvoke(action);  // never inside a WebView2 event
        }

        private void StopCurrent()
        {
            if (Current != null) Stop(Current);
        }

        private void OpenInBrowser()
        {
            if (Current != null && Current.State == ToolState.Running) Shell.Open(Current.Url.AbsoluteUri);
        }

        private void ToggleSidebar()
        {
            split.Panel1Collapsed = !split.Panel1Collapsed;
            if (split.Panel1Collapsed) Current?.Page.FocusContent();
        }

        // Ctrl+W: the tool may handle it (e.g. close a tab); otherwise close the window, which quits.
        private void CloseRequest()
        {
            if (dialogOpen || OwnedForms.Any(f => f.Visible)) { System.Media.SystemSounds.Beep.Play(); return; }
            if (Current == null || Current.State != ToolState.Running) { Close(); return; }
            Current.Page.RequestClose(Close);
        }

        private void About()
        {
            var v = Assembly.GetExecutingAssembly().GetName().Version;
            Dialogs.Tell(this, "About Workbench",
                $"Workbench {v.Major}.{v.Minor}.{v.Build}\n\nLocal tools in one window.\n" +
                $"Free software under the GNU AGPL v3.0.\nSource code: {SourceUrl}\n\n" +
                $"Data: {Paths.Data}", MessageBoxIcon.Information);
        }

        // ---------------------------------------------------------------- closing and quitting

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            base.OnFormClosing(e);
            if (quitDone) return;
            if (e.CloseReason == CloseReason.WindowsShutDown || e.CloseReason == CloseReason.TaskManagerClosing)
            {
                SaveWindow();
                foreach (var t in tools) t.Kill();
                return;
            }
            e.Cancel = true;
            if (quitting) return;
            if (dialogOpen) { System.Media.SystemSounds.Beep.Play(); return; }
            if (!discardConfirmed && !Dialogs.ConfirmDiscard(this, tools, "Quit")) { BringWindowToFront(); return; }
            SaveWindow();
            quitting = true;
            Hide();
            _ = QuitAsync();
        }

        /// Before quitting for an update: no dialog open, and unsaved work confirmed.
        public bool ReadyToQuitForUpdate()
        {
            if (quitting) return false;
            if (dialogOpen || OwnedForms.Any(f => f.Visible && !Dialogs.IsMessage(f)))
            {
                Dialogs.Tell(this, "Updating Workbench", "Close the open dialog, then try the update again.",
                             MessageBoxIcon.Information);
                return false;
            }
            if (Dialogs.ConfirmDiscard(this, tools, "Update")) return true;
            BringWindowToFront();
            return false;
        }

        /// Right after ReadyToQuitForUpdate: quits without asking again.
        public void QuitForUpdate()
        {
            discardConfirmed = true;
            Close();
        }

        private async Task QuitAsync()
        {
            try
            {
                var running = tools.Where(t => t.CanStop || t.State == ToolState.Stopping).ToList();
                var all = Task.WhenAll(running.Select(t => t.StopAsync(quitting: true)));
                await Task.WhenAny(all, Task.Delay(TimeSpan.FromSeconds(90)));  // never hang forever
            }
            catch (Exception e) { AppLog.Write("Quit: " + e); }
            foreach (var t in tools) t.Kill();
            quitDone = true;
            Close();
        }

        private void SaveWindow()
        {
            settings.Maximized = WindowState == FormWindowState.Maximized;
            settings.Bounds = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            settings.SidebarHidden = split.Panel1Collapsed;
            if (!split.Panel1Collapsed) settings.SidebarWidth = split.SplitterDistance;
            settings.Save();
        }
    }
}

// Every colour the window uses, and how it follows Windows' light, dark and high
// contrast settings. tests/test-theme.ps1 keeps colours out of the other files.

using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Runtime.CompilerServices;
using System.Windows.Forms;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Win32;

namespace Workbench
{
    internal sealed class Palette
    {
        // Surfaces
        public readonly Color Chrome, Content, Raised, Field;
        // States
        public readonly Color Hover, Pressed, Selected, SelectedFocus;
        // Lines and text
        public readonly Color Line, LineControl, Text, ChromeText, TextMuted, TextOff, Link;
        // Tool state dots, and the letter shown for a tool without an icon
        public readonly Color Running, Busy, Failed, Badge, BadgeText;
        // The download notice
        public readonly Color ToastBack, ToastText, ToastMuted, ToastLink;

        /// Windows' own colours: the light look, and whatever high contrast theme is on.
        public static Palette System => new Palette(dark: false);

        /// The same surfaces and text as the tool pages' dark palette (tools/*/app/static/app.css).
        public static readonly Palette Dark = new Palette(dark: true);

        private Palette(bool dark)
        {
            Badge = Color.FromArgb(110, 110, 120);
            BadgeText = Color.White;
            ToastText = Color.FromArgb(242, 242, 242);
            ToastMuted = Color.FromArgb(190, 190, 190);
            ToastLink = Color.FromArgb(140, 190, 255);
            Running = Color.FromArgb(52, 199, 89);
            Busy = Color.FromArgb(255, 204, 0);
            if (dark)
            {
                Chrome = ColorTranslator.FromHtml("#222225");
                Content = ColorTranslator.FromHtml("#1b1b1d");
                Raised = ColorTranslator.FromHtml("#2c2c30");
                Field = ColorTranslator.FromHtml("#2a2a2e");
                Hover = ColorTranslator.FromHtml("#34343a");
                Pressed = ColorTranslator.FromHtml("#3d3d44");
                Selected = ColorTranslator.FromHtml("#283144");
                SelectedFocus = ColorTranslator.FromHtml("#2f4062");
                Line = ColorTranslator.FromHtml("#313134");
                LineControl = ColorTranslator.FromHtml("#4a4a50");
                Text = ColorTranslator.FromHtml("#ececef");
                ChromeText = Text;
                TextMuted = ColorTranslator.FromHtml("#a6a6ad");
                TextOff = ColorTranslator.FromHtml("#76767d");
                Link = ColorTranslator.FromHtml("#84b2ff");
                Failed = ColorTranslator.FromHtml("#ff6b61");
                ToastBack = ColorTranslator.FromHtml("#38383d");
            }
            else
            {
                Chrome = SystemColors.Control;
                Content = SystemColors.Window;
                Raised = SystemColors.Menu;
                Field = SystemColors.Window;
                Hover = SystemColors.ControlLight;
                Pressed = SystemColors.ControlDark;
                Selected = Color.FromArgb(30, 0, 0, 0);
                SelectedFocus = Color.FromArgb(70, SystemColors.Highlight);
                Line = SystemColors.ControlLight;
                LineControl = SystemColors.ControlDark;
                Text = SystemColors.WindowText;
                ChromeText = SystemColors.ControlText;
                TextMuted = SystemColors.GrayText;
                TextOff = SystemColors.GrayText;
                Link = SystemColors.HotTrack;
                Failed = Color.FromArgb(255, 59, 48);
                ToastBack = Color.FromArgb(43, 43, 43);
            }
        }
    }

    /// A control with colours of its own. Called before its children are themed.
    internal interface IThemed
    {
        void ApplyTheme(Palette p);
    }

    internal static class Theme
    {
        private const string PersonalizeKey = @"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize";

        // Text boxes whose sunken border (always light) is a thin line in dark mode.
        private static readonly ConditionalWeakTable<TextBoxBase, object> flattened = new ConditionalWeakTable<TextBoxBase, object>();

        private static bool highContrast = SystemInformation.HighContrast;

        public static event Action Changed;

        public static Palette Current { get; private set; } = FromWindows();
        public static bool IsDark => Current == Palette.Dark;

        static Theme() => SetMenuRenderer();

        public static Palette FromWindows()
        {
            if (SystemInformation.HighContrast) return Palette.System;
            try
            {
                using (var key = Registry.CurrentUser.OpenSubKey(PersonalizeKey))
                    return key?.GetValue("AppsUseLightTheme") is int light && light == 0 ? Palette.Dark : Palette.System;
            }
            catch (Exception e) { AppLog.Write("Reading the Windows theme: " + e.Message); return Palette.System; }
        }

        /// Follows the Windows setting from now on. Call on the UI thread, once it has a window.
        public static void Follow() => SystemEvents.UserPreferenceChanged += (s, e) => Refresh();

        public static void Refresh()
        {
            var p = FromWindows();
            bool contrast = SystemInformation.HighContrast;
            // The selection is mixed from Windows' highlight colour, which can change by itself.
            if ((p == Palette.Dark) == IsDark && contrast == highContrast && p.SelectedFocus == Current.SelectedFocus) return;
            highContrast = contrast;
            Use(p);
        }

        public static void Use(Palette p)
        {
            Current = p;
            SetMenuRenderer();
            Changed?.Invoke();
        }

        private static void SetMenuRenderer()
        {
            if (IsDark) ToolStripManager.Renderer = new DarkMenuRenderer(Current);
            else ToolStripManager.RenderMode = ToolStripManagerRenderMode.Professional;
        }

        /// Themes a control and everything in it, now and as more is added.
        public static void Track(Control c)
        {
            ApplyOne(c);
            foreach (Control child in c.Controls) Track(child);
            c.ControlAdded += (s, e) => Track(e.Control);
            if (c is TextBoxBase || c is ListBox || c is ProgressBar) c.HandleCreated += (s, e) => ThemeNative(c);
            if (c is Button)
            {
                c.GotFocus += (s, e) => ApplyOne(c);
                c.LostFocus += (s, e) => ApplyOne(c);
            }
        }

        public static void Apply(Control c)
        {
            ApplyOne(c);
            foreach (Control child in c.Controls) Apply(child);
        }

        // Color.Empty puts a control back to its Windows default.
        private static void ApplyOne(Control c)
        {
            var p = Current;
            switch (c)
            {
                case IThemed own: own.ApplyTheme(p); break;
                case MutedLabel muted: muted.ForeColor = p.TextMuted; break;
                case LinkLabel link:
                    bool onToast = link.Parent is Toast;
                    link.LinkColor = onToast ? p.ToastLink : IsDark ? p.Link : Color.Empty;
                    link.ActiveLinkColor = onToast ? p.ToastText : IsDark ? p.Text : Color.Empty;
                    break;
                case Button b:
                    b.FlatStyle = IsDark ? FlatStyle.Flat : FlatStyle.Standard;
                    b.BackColor = IsDark ? p.Field : Color.Empty;
                    b.FlatAppearance.BorderColor = !IsDark ? Color.Empty : b.Focused ? p.Link : p.LineControl;
                    b.FlatAppearance.MouseOverBackColor = IsDark ? p.Hover : Color.Empty;
                    b.FlatAppearance.MouseDownBackColor = IsDark ? p.Pressed : Color.Empty;
                    b.UseVisualStyleBackColor = b.BackColor == SystemColors.Control;  // as Windows Forms decides it
                    break;
                case TextBoxBase box:
                    if (IsDark && box.BorderStyle == BorderStyle.Fixed3D)
                    {
                        flattened.GetOrCreateValue(box);
                        box.BorderStyle = BorderStyle.FixedSingle;
                    }
                    else if (!IsDark && flattened.Remove(box)) box.BorderStyle = BorderStyle.Fixed3D;
                    box.BackColor = IsDark ? p.Field : Color.Empty;
                    box.ForeColor = IsDark ? p.Text : Color.Empty;
                    break;
                case ProgressBar _:
                    c.BackColor = IsDark ? p.Field : Color.Empty;
                    c.ForeColor = IsDark ? p.Link : SystemColors.Highlight;
                    break;
                case WebView2 web: web.DefaultBackgroundColor = p.Content; break;  // shown until the page paints
            }
            ThemeNative(c);
        }

        // The parts Windows draws: scroll bars, and progress bars (which ignore colours unless unthemed).
        private static void ThemeNative(Control c)
        {
            if (!c.IsHandleCreated) return;
            if (c is ProgressBar)
            {
                Native.SetWindowTheme(c.Handle, IsDark ? "" : null, IsDark ? "" : null);
                if (IsDark) Native.RemoveStaticEdge(c.Handle);  // unthemed bars get one
            }
            else if (c is TextBoxBase || c is ListBox) Native.SetWindowTheme(c.Handle, IsDark ? "DarkMode_Explorer" : null, null);
        }

        public static void TitleBar(Form f)
        {
            int dark = IsDark ? 1 : 0;
            if (Native.DwmSetWindowAttribute(f.Handle, Native.DWMWA_USE_IMMERSIVE_DARK_MODE, ref dark, sizeof(int)) != 0)
                Native.DwmSetWindowAttribute(f.Handle, Native.DWMWA_USE_IMMERSIVE_DARK_MODE_1903, ref dark, sizeof(int));
            // Windows 11 only; Windows 10 keeps its own dark title bar.
            int caption = IsDark ? ColorTranslator.ToWin32(Current.Chrome) : Native.DWMWA_COLOR_DEFAULT;
            Native.DwmSetWindowAttribute(f.Handle, Native.DWMWA_CAPTION_COLOR, ref caption, sizeof(int));
        }
    }

    /// The base of every window: its title bar and controls follow the theme while it's open.
    internal abstract class ThemedForm : Form, IThemed
    {
        protected ThemedForm() => Theme.Changed += Retheme;

        private void Retheme()
        {
            Theme.Apply(this);
            if (!IsHandleCreated) return;
            Theme.TitleBar(this);
            Native.RedrawWindow(Handle, IntPtr.Zero, IntPtr.Zero, Native.RDW_WHOLE_WINDOW_NOW);
        }

        public virtual void ApplyTheme(Palette p)
        {
            BackColor = Theme.IsDark ? p.Chrome : Color.Empty;
            ForeColor = Theme.IsDark ? p.Text : Color.Empty;
        }

        protected override void OnControlAdded(ControlEventArgs e)
        {
            base.OnControlAdded(e);
            Theme.Track(e.Control);
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            ApplyTheme(Theme.Current);
            base.OnHandleCreated(e);
            Theme.TitleBar(this);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) Theme.Changed -= Retheme;
            base.Dispose(disposing);
        }
    }

    /// Secondary text.
    internal sealed class MutedLabel : Label { }

    /// Windows draws tooltips light, so in dark mode the app draws them.
    internal sealed class ThemedToolTip : ToolTip
    {
        public ThemedToolTip()
        {
            Draw += (s, e) =>
            {
                var p = Theme.Current;
                using (var back = new SolidBrush(p.Raised)) e.Graphics.FillRectangle(back, e.Bounds);
                using (var line = new Pen(p.LineControl))
                    e.Graphics.DrawRectangle(line, e.Bounds.X, e.Bounds.Y, e.Bounds.Width - 1, e.Bounds.Height - 1);
                TextRenderer.DrawText(e.Graphics, e.ToolTipText, e.Font, e.Bounds, p.Text,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
            };
        }

        public void ApplyTheme() => OwnerDraw = Theme.IsDark;
    }

    /// Menu bar, drop-down and right-click menus in dark mode.
    internal sealed class DarkMenuRenderer : ToolStripProfessionalRenderer
    {
        private readonly Palette p;

        public DarkMenuRenderer(Palette p) : base(new Table(p))
        {
            this.p = p;
            RoundedEdges = false;
        }

        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e) =>
            TextRenderer.DrawText(e.Graphics, e.Text, e.TextFont, e.TextRectangle, e.Item.Enabled ? p.Text : p.TextOff, e.TextFormat);

        protected override void OnRenderArrow(ToolStripArrowRenderEventArgs e)
        {
            e.ArrowColor = p.TextMuted;
            base.OnRenderArrow(e);
        }

        protected override void OnRenderItemCheck(ToolStripItemImageRenderEventArgs e)
        {
            var r = e.ImageRectangle;
            using (var back = new SolidBrush(p.SelectedFocus)) e.Graphics.FillRectangle(back, Rectangle.Inflate(r, 2, 2));
            if (e.Item.Image != null) return;  // its icon is drawn on top
            var old = e.Graphics.SmoothingMode;
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using (var pen = new Pen(p.Text, Math.Max(1.5f, r.Width / 10f)))
                e.Graphics.DrawLines(pen, new[]
                {
                    new PointF(r.X + r.Width * 0.22f, r.Y + r.Height * 0.52f),
                    new PointF(r.X + r.Width * 0.42f, r.Y + r.Height * 0.72f),
                    new PointF(r.X + r.Width * 0.78f, r.Y + r.Height * 0.30f),
                });
            e.Graphics.SmoothingMode = old;
        }

        private sealed class Table : ProfessionalColorTable
        {
            private readonly Palette p;
            public Table(Palette p) { this.p = p; UseSystemColors = false; }

            public override Color MenuStripGradientBegin => p.Chrome;
            public override Color MenuStripGradientEnd => p.Chrome;
            public override Color ToolStripDropDownBackground => p.Raised;
            public override Color ImageMarginGradientBegin => p.Raised;
            public override Color ImageMarginGradientMiddle => p.Raised;
            public override Color ImageMarginGradientEnd => p.Raised;
            public override Color MenuBorder => p.LineControl;
            public override Color MenuItemBorder => p.Pressed;
            public override Color MenuItemSelected => p.Pressed;
            public override Color MenuItemSelectedGradientBegin => p.Hover;
            public override Color MenuItemSelectedGradientEnd => p.Hover;
            public override Color MenuItemPressedGradientBegin => p.Raised;
            public override Color MenuItemPressedGradientMiddle => p.Raised;
            public override Color MenuItemPressedGradientEnd => p.Raised;
            public override Color SeparatorDark => p.LineControl;
            public override Color SeparatorLight => p.Raised;
        }
    }
}

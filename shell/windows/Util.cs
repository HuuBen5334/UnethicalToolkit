// Paths, JSON, settings, logging and small shell helpers.

using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Text;
using System.Web.Script.Serialization;

namespace Workbench
{
    internal static class Paths
    {
        /// Where Workbench.exe, bin\uv.exe and tools\ are.
        public static readonly string InstallDir =
            AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);

        /// %LOCALAPPDATA%\Workbench
        public static readonly string Data = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Workbench");

        public static string Logs => Path.Combine(Data, "logs");
        public static string Envs => Path.Combine(Data, "envs");
        public static string UvCache => Path.Combine(Data, "cache", "uv");
        public static string Pythons => Path.Combine(Data, "python");
        public static string PyCache => Path.Combine(Data, "cache", "pycache");
        public static string Bin => Path.Combine(Data, "bin");
        public static string WebView2 => Path.Combine(Data, "webview2");
        public static string Settings => Path.Combine(Data, "settings.json");
        public static string ToolData(string id) => Path.Combine(Data, "data", id);

        /// WORKBENCH_TOOLS_DIR overrides it (to try a tools folder without installing).
        public static string Tools
        {
            get
            {
                var env = Environment.GetEnvironmentVariable("WORKBENCH_TOOLS_DIR");
                return !string.IsNullOrEmpty(env) ? Path.GetFullPath(env) : Path.Combine(InstallDir, "tools");
            }
        }

        /// The bundled uv; WORKBENCH_UV overrides it (development).
        public static string Uv
        {
            get
            {
                var env = Environment.GetEnvironmentVariable("WORKBENCH_UV");
                return !string.IsNullOrEmpty(env) ? env : Path.Combine(InstallDir, "bin", "uv.exe");
            }
        }

        /// An absolute local path ("C:\…" or "\\server\share\…"), not "C:foo" or "\foo".
        public static bool IsFullyQualified(string p)
        {
            if (string.IsNullOrEmpty(p) || p.IndexOfAny(Path.GetInvalidPathChars()) >= 0) return false;
            if (p.Length >= 3 && char.IsLetter(p[0]) && p[1] == ':' && (p[2] == '\\' || p[2] == '/')) return true;
            return p.StartsWith(@"\\", StringComparison.Ordinal) || p.StartsWith("//", StringComparison.Ordinal);
        }

        /// "PDF", ".pdf" → "pdf"
        public static string NormExt(string s) => (s ?? "").Trim('.', ' ').ToLowerInvariant();

        /// "report.pdf" in `dir`, or "report 2.pdf", "report 3.pdf"… if taken.
        public static string Unique(string dir, string name)
        {
            name = Path.GetFileName(name ?? "");
            foreach (char c in Path.GetInvalidFileNameChars()) name = name.Replace(c, '_');
            if (string.IsNullOrWhiteSpace(name) || name.Trim('.').Length == 0) name = "download";
            string stem = Path.GetFileNameWithoutExtension(name), ext = Path.GetExtension(name);
            string path = Path.Combine(dir, name);
            for (int n = 2; File.Exists(path) || Directory.Exists(path); n++)
                path = Path.Combine(dir, $"{stem} {n}{ext}");
            return path;
        }
    }

    internal static class Json
    {
        private static JavaScriptSerializer S() =>
            new JavaScriptSerializer { MaxJsonLength = 64 * 1024 * 1024, RecursionLimit = 64 };

        public static string Serialize(object o) => S().Serialize(o);

        /// An object, or null if the text isn't a JSON object.
        public static Dictionary<string, object> ParseObject(string json)
        {
            try { return S().DeserializeObject(json) as Dictionary<string, object>; }
            catch (Exception) { return null; }
        }

        public static object Get(this Dictionary<string, object> d, string key) =>
            d != null && d.TryGetValue(key, out var v) ? v : null;

        public static string Str(this Dictionary<string, object> d, string key) => d.Get(key) as string;

        public static bool Bool(this Dictionary<string, object> d, string key) => d.Get(key) is bool b && b;

        public static bool? OptBool(this Dictionary<string, object> d, string key) => d.Get(key) as bool?;

        public static long? Num(this Dictionary<string, object> d, string key)
        {
            switch (d.Get(key))
            {
                case int i: return i;
                case long l: return l;
                case decimal m: return (long)m;
                case double f: return (long)f;
                default: return null;
            }
        }

        public static Dictionary<string, object> Obj(this Dictionary<string, object> d, string key) =>
            d.Get(key) as Dictionary<string, object>;

        /// Strings in a JSON array (anything else is skipped); null if it isn't an array.
        public static List<string> StrList(this Dictionary<string, object> d, string key)
        {
            var v = d.Get(key);
            if (v == null || v is string || !(v is IEnumerable e)) return null;
            return e.OfType<string>().ToList();
        }
    }

    /// DATA\settings.json: selected tool, window bounds, sidebar.
    internal sealed class Settings
    {
        public string SelectedTool;
        public Rectangle? Bounds;
        public bool Maximized;
        public int SidebarWidth;
        public bool SidebarHidden;
        public bool AutoUpdate = true;    // check for updates when Workbench opens
        public string SkippedVersion;     // "Skip This Version" in the update prompt

        public static Settings Load()
        {
            var s = new Settings();
            try
            {
                var d = Json.ParseObject(File.ReadAllText(Paths.Settings, Encoding.UTF8));
                if (d == null) return s;
                s.SelectedTool = d.Str("selectedTool");
                var w = d.Obj("window");
                if (w != null && w.Num("width") is long width && w.Num("height") is long height)
                    s.Bounds = new Rectangle((int)(w.Num("x") ?? 0), (int)(w.Num("y") ?? 0), (int)width, (int)height);
                s.Maximized = w.Bool("maximized");
                s.SidebarWidth = (int)(d.Num("sidebarWidth") ?? 0);
                s.SidebarHidden = d.Bool("sidebarHidden");
                s.AutoUpdate = d.OptBool("autoUpdate") ?? true;
                s.SkippedVersion = d.Str("skippedVersion");
            }
            catch (Exception) { }
            return s;
        }

        public void Save()
        {
            try
            {
                var d = new Dictionary<string, object>
                {
                    ["selectedTool"] = SelectedTool,
                    ["sidebarWidth"] = SidebarWidth,
                    ["sidebarHidden"] = SidebarHidden,
                    ["autoUpdate"] = AutoUpdate,
                };
                if (SkippedVersion != null) d["skippedVersion"] = SkippedVersion;
                if (Bounds is Rectangle b)
                    d["window"] = new Dictionary<string, object>
                    {
                        ["x"] = b.X, ["y"] = b.Y, ["width"] = b.Width, ["height"] = b.Height, ["maximized"] = Maximized,
                    };
                Directory.CreateDirectory(Paths.Data);
                string tmp = Paths.Settings + ".tmp";
                File.WriteAllText(tmp, Json.Serialize(d), new UTF8Encoding(false));
                if (File.Exists(Paths.Settings)) File.Replace(tmp, Paths.Settings, null);
                else File.Move(tmp, Paths.Settings);
            }
            catch (Exception e) { AppLog.Write("Saving settings failed: " + e.Message); }
        }
    }

    /// Workbench's own log: DATA\logs\workbench.log
    internal static class AppLog
    {
        private static readonly object Lock = new object();

        public static void Write(string line)
        {
            try
            {
                lock (Lock)
                {
                    Directory.CreateDirectory(Paths.Logs);
                    File.AppendAllText(Path.Combine(Paths.Logs, "workbench.log"),
                        $"{DateTime.Now:yyyy-MM-dd HH:mm:ss} {line}\r\n", Encoding.UTF8);
                }
            }
            catch (Exception) { }
        }
    }

    internal static class Shell
    {
        /// Opens a URL, file or folder with its default app; false if that failed.
        public static bool Open(string target)
        {
            try
            {
                using (Process.Start(new ProcessStartInfo(target) { UseShellExecute = true })) { }
                return true;
            }
            catch (Exception e) { AppLog.Write($"Opening {target} failed: {e.Message}"); return false; }
        }

        public static void Run(string exe, string args)
        {
            try { using (Process.Start(new ProcessStartInfo(exe, args) { UseShellExecute = true })) { } }
            catch (Exception e) { AppLog.Write($"Running {exe} failed: {e.Message}"); }
        }

        /// http, https and mailto links go to the default browser / mail app; nothing else.
        public static void OpenExternal(Uri u)
        {
            if (u != null && (u.Scheme == "http" || u.Scheme == "https" || u.Scheme == "mailto"))
                Open(u.AbsoluteUri);
        }
    }
}

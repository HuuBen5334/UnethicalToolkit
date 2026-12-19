// Workbench for Windows: one window, a sidebar of local tools (see docs/ARCHITECTURE.md).
// Single instance: a second launch (Explorer's Open With, a shortcut) hands its
// files to the running one over a named pipe and exits.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace Workbench
{
    internal static class Program
    {
        public const string AppUserModelId = "io.github.huuben5334.workbench";
        // Also Inno Setup's AppMutex (installer.iss): setup asks you to quit Workbench first.
        private const string MutexName = "Workbench.Instance";

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        private static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

        private static MainForm form;

        [STAThread]
        private static int Main(string[] args)
        {
            try { SetCurrentProcessExplicitAppUserModelID(AppUserModelId); } catch (Exception) { }
            var files = args.Where(a => !a.StartsWith("--", StringComparison.Ordinal) && a.Length > 0)
                            .Select(a => { try { return Path.GetFullPath(a); } catch (Exception) { return null; } })
                            .Where(p => p != null && (File.Exists(p) || Directory.Exists(p))).ToList();

            using (var mutex = new Mutex(true, MutexName, out bool first))
            {
                if (!first)
                {
                    if (Forward(files)) return 0;
                    // The other one is quitting: wait for it, then run.
                    try { if (!mutex.WaitOne(TimeSpan.FromSeconds(30))) return 1; }
                    catch (AbandonedMutexException) { }
                }
                try { return Run(files); }
                finally { try { mutex.ReleaseMutex(); } catch (Exception) { } }
            }
        }

        private static int Run(List<string> files)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
            Application.ThreadException += (s, e) =>
            {
                AppLog.Write("Unhandled: " + e.Exception);
                MessageBox.Show(form, e.Exception.Message, "Workbench", MessageBoxButtons.OK, MessageBoxIcon.Error);
            };
            AppDomain.CurrentDomain.UnhandledException += (s, e) => AppLog.Write("Fatal: " + e.ExceptionObject);
            System.Net.ServicePointManager.DefaultConnectionLimit = 16;

            if (!HasWebView2()) return 2;

            form = new MainForm(files);
            var cts = new CancellationTokenSource();
            form.HandleCreated += (s, e) =>
                new Thread(() => Listen(cts.Token)) { IsBackground = true, Name = "Workbench pipe" }.Start();
            Application.Run(form);
            cts.Cancel();
            return 0;
        }

        private static bool HasWebView2()
        {
            try
            {
                if (!string.IsNullOrEmpty(CoreWebView2Environment.GetAvailableBrowserVersionString())) return true;
            }
            catch (WebView2RuntimeNotFoundException) { }
            catch (Exception e) { AppLog.Write("WebView2 check: " + e.Message); return true; }  // let it try
            const string url = "https://go.microsoft.com/fwlink/p/?LinkId=2124703";
            if (MessageBox.Show(
                    "Workbench needs the Microsoft Edge WebView2 Runtime, which isn't installed.\n\n" +
                    "Download it from Microsoft now? Start Workbench again once it's installed.",
                    "Workbench", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) == DialogResult.Yes)
                Shell.Open(url);
            return false;
        }

        // ---------------------------------------------------------------- second instance

        private static string PipeName
        {
            get
            {
                string sid = WindowsIdentity.GetCurrent().User?.Value ?? Environment.UserName;
                return $"Workbench.Instance.{sid}.{Process.GetCurrentProcess().SessionId}";
            }
        }

        /// Hands the files to the running Workbench. False if it doesn't answer.
        private static bool Forward(List<string> files)
        {
            for (int attempt = 0; attempt < 10; attempt++)
            {
                try
                {
                    using (var pipe = new NamedPipeClientStream(".", PipeName, PipeDirection.Out))
                    {
                        pipe.Connect(500);
                        // Let it come to the front.
                        if (Native.GetNamedPipeServerProcessId(pipe.SafePipeHandle.DangerousGetHandle(), out uint pid))
                            Native.AllowSetForegroundWindow((int)pid);
                        var bytes = Encoding.UTF8.GetBytes(Json.Serialize(files));
                        pipe.Write(bytes, 0, bytes.Length);
                        pipe.Flush();
                        pipe.WaitForPipeDrain();
                        return true;
                    }
                }
                catch (Exception) { Thread.Sleep(300); }
            }
            return false;
        }

        private static void Listen(CancellationToken token)
        {
            var security = new PipeSecurity();
            security.AddAccessRule(new PipeAccessRule(WindowsIdentity.GetCurrent().User,
                PipeAccessRights.ReadWrite | PipeAccessRights.CreateNewInstance, AccessControlType.Allow));
            while (!token.IsCancellationRequested)
            {
                try
                {
                    using (var pipe = new NamedPipeServerStream(PipeName, PipeDirection.In, 1,
                               PipeTransmissionMode.Byte, PipeOptions.None, 0, 0, security))
                    {
                        pipe.WaitForConnection();
                        var buf = new MemoryStream();
                        pipe.CopyTo(buf);
                        if (buf.Length > 1024 * 1024) continue;
                        var parsed = new System.Web.Script.Serialization.JavaScriptSerializer()
                            .DeserializeObject(Encoding.UTF8.GetString(buf.ToArray())) as object[];
                        var paths = (parsed ?? new object[0]).OfType<string>()
                            .Where(p => Paths.IsFullyQualified(p) && (File.Exists(p) || Directory.Exists(p))).ToList();
                        var f = form;
                        if (f != null && f.IsHandleCreated && !f.IsDisposed)
                            f.BeginInvoke((Action)(() => f.OpenFromSecondInstance(paths)));
                    }
                }
                catch (Exception e)
                {
                    AppLog.Write("Pipe: " + e.Message);
                    if (token.WaitHandle.WaitOne(1000)) return;
                }
            }
        }
    }
}

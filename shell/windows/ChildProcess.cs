// A child process started suspended inside its own Job Object (KILL_ON_JOB_CLOSE),
// so it and everything it starts (ffmpeg, model downloads…) die with it, and with
// Workbench if Workbench itself goes away. stdout and stderr go to a log file.

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Microsoft.Win32.SafeHandles;

namespace Workbench
{
    internal sealed class ChildProcess : IDisposable
    {
        // Handles are made inheritable only while one CreateProcess runs, so a child
        // never inherits another tool's log.
        private static readonly object SpawnLock = new object();
        // AttachConsole is process-wide: one CTRL_BREAK at a time.
        private static readonly object ConsoleLock = new object();

        private IntPtr job;
        private IntPtr process;
        private readonly ProcessWaitHandle exitHandle;
        private int disposed;

        public int Id { get; }

        private ChildProcess(IntPtr job, IntPtr process, int pid)
        {
            this.job = job;
            this.process = process;
            Id = pid;
            exitHandle = new ProcessWaitHandle(process);
        }

        /// Signalled when the process exits.
        public WaitHandle ExitHandle => exitHandle;

        /// argv (never a shell), in `cwd`, with exactly `env`, output appended to `logPath`.
        public static ChildProcess Start(IList<string> argv, string cwd, IDictionary<string, string> env, string logPath)
        {
            if (argv == null || argv.Count == 0) throw new ArgumentException("Nothing to run.");
            string exe = argv[0];
            var cmd = new StringBuilder(string.Join(" ", argv.Select(QuoteArg)));
            string appName = Path.IsPathRooted(exe) ? exe : null;  // relative: CreateProcess searches PATH

            IntPtr envBlock = Marshal.StringToHGlobalUni(EnvironmentBlock(env));
            IntPtr job = IntPtr.Zero, log = Native.INVALID_HANDLE_VALUE, nul = Native.INVALID_HANDLE_VALUE;
            var pi = default(Native.PROCESS_INFORMATION);
            try
            {
                job = Native.CreateJobObjectW(IntPtr.Zero, null);
                if (job == IntPtr.Zero) throw new Win32Exception();
                var info = new Native.JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
                info.BasicLimitInformation.LimitFlags = Native.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                if (!Native.SetInformationJobObject(job, Native.JobObjectExtendedLimitInformation, ref info,
                        Marshal.SizeOf(typeof(Native.JOBOBJECT_EXTENDED_LIMIT_INFORMATION))))
                    throw new Win32Exception();

                lock (SpawnLock)
                {
                    var sa = new Native.SECURITY_ATTRIBUTES
                    {
                        nLength = Marshal.SizeOf(typeof(Native.SECURITY_ATTRIBUTES)),
                        bInheritHandle = true,
                    };
                    // Append-only: stdout and stderr share it and never overwrite each other.
                    log = Native.CreateFileW(logPath, Native.FILE_APPEND_DATA | Native.SYNCHRONIZE,
                        Native.FILE_SHARE_READ | Native.FILE_SHARE_WRITE | Native.FILE_SHARE_DELETE, ref sa,
                        Native.OPEN_ALWAYS, Native.FILE_ATTRIBUTE_NORMAL, IntPtr.Zero);
                    if (log == Native.INVALID_HANDLE_VALUE) throw new Win32Exception();
                    nul = Native.CreateFileW("NUL", Native.GENERIC_READ,
                        Native.FILE_SHARE_READ | Native.FILE_SHARE_WRITE, ref sa,
                        Native.OPEN_EXISTING, 0, IntPtr.Zero);
                    if (nul == Native.INVALID_HANDLE_VALUE) throw new Win32Exception();

                    var si = new Native.STARTUPINFO
                    {
                        cb = Marshal.SizeOf(typeof(Native.STARTUPINFO)),
                        dwFlags = Native.STARTF_USESTDHANDLES,
                        hStdInput = nul,
                        hStdOutput = log,
                        hStdError = log,
                    };
                    // Suspended until it's in the job; its own process group (for CTRL_BREAK);
                    // a console without a window.
                    uint flags = Native.CREATE_SUSPENDED | Native.CREATE_NEW_PROCESS_GROUP |
                                 Native.CREATE_NO_WINDOW | Native.CREATE_UNICODE_ENVIRONMENT;
                    if (!Native.CreateProcessW(appName, cmd, IntPtr.Zero, IntPtr.Zero, true, flags, envBlock,
                            cwd, ref si, out pi))
                    {
                        int err = Marshal.GetLastWin32Error();
                        throw new Win32Exception(err, $"Can't run {exe}: {new Win32Exception(err).Message}");
                    }
                }

                if (!Native.AssignProcessToJobObject(job, pi.hProcess))
                {
                    var e = new Win32Exception();
                    Native.TerminateProcess(pi.hProcess, 1);
                    throw e;
                }
                Native.ResumeThread(pi.hThread);
                var child = new ChildProcess(job, pi.hProcess, pi.dwProcessId);
                job = IntPtr.Zero;
                pi.hProcess = IntPtr.Zero;
                return child;
            }
            finally
            {
                if (pi.hThread != IntPtr.Zero) Native.CloseHandle(pi.hThread);
                if (pi.hProcess != IntPtr.Zero) Native.CloseHandle(pi.hProcess);
                if (job != IntPtr.Zero) Native.CloseHandle(job);
                if (log != Native.INVALID_HANDLE_VALUE) Native.CloseHandle(log);
                if (nul != Native.INVALID_HANDLE_VALUE) Native.CloseHandle(nul);
                Marshal.FreeHGlobal(envBlock);
            }
        }

        public bool HasExited => WaitForExit(0);

        public bool WaitForExit(int milliseconds)
        {
            if (Volatile.Read(ref disposed) != 0) return true;
            return Native.WaitForSingleObject(process, (uint)Math.Max(0, milliseconds)) == Native.WAIT_OBJECT_0;
        }

        /// The exit code, or null while it runs.
        public int? ExitCode
        {
            get
            {
                if (Volatile.Read(ref disposed) != 0) return null;
                if (!Native.GetExitCodeProcess(process, out uint code) || code == Native.STILL_ACTIVE && !HasExited)
                    return null;
                return unchecked((int)code);
            }
        }

        /// CTRL_BREAK to the child's process group (Python: SIGBREAK). False if it couldn't be sent.
        public bool SendCtrlBreak()
        {
            if (HasExited) return true;
            lock (ConsoleLock)
            {
                if (!Native.AttachConsole((uint)Id)) return false;
                try
                {
                    Native.SetConsoleCtrlHandler(IntPtr.Zero, true);  // never stop ourselves
                    return Native.GenerateConsoleCtrlEvent(Native.CTRL_BREAK_EVENT, (uint)Id);
                }
                finally
                {
                    Native.FreeConsole();
                    Native.SetConsoleCtrlHandler(IntPtr.Zero, false);
                }
            }
        }

        /// Kills the process and everything it started.
        public void KillTree()
        {
            if (Volatile.Read(ref disposed) != 0) return;
            Native.TerminateJobObject(job, 1);
        }

        public void Dispose()
        {
            if (Interlocked.Exchange(ref disposed, 1) != 0) return;
            Native.TerminateJobObject(job, 1);
            exitHandle.Dispose();
            Native.CloseHandle(job);  // KILL_ON_JOB_CLOSE: anything left dies here
            Native.CloseHandle(process);
            job = process = IntPtr.Zero;
        }

        // ---- helpers ----

        /// Appends text to a log that a running child may be appending to as well.
        public static void AppendToLog(string logPath, string text)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(logPath));
                var sa = new Native.SECURITY_ATTRIBUTES { nLength = Marshal.SizeOf(typeof(Native.SECURITY_ATTRIBUTES)) };
                var h = new SafeFileHandle(Native.CreateFileW(logPath, Native.FILE_APPEND_DATA | Native.SYNCHRONIZE,
                    Native.FILE_SHARE_READ | Native.FILE_SHARE_WRITE | Native.FILE_SHARE_DELETE, ref sa,
                    Native.OPEN_ALWAYS, Native.FILE_ATTRIBUTE_NORMAL, IntPtr.Zero), true);
                if (h.IsInvalid) { h.Dispose(); return; }
                using (var f = new FileStream(h, FileAccess.Write, 1))
                {
                    var b = Encoding.UTF8.GetBytes(text);
                    f.Write(b, 0, b.Length);
                }
            }
            catch (Exception) { }
        }

        /// One argument quoted for CommandLineToArgvW / the MSVC runtime.
        public static string QuoteArg(string arg)
        {
            if (arg == null) arg = "";
            if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '\n', '\v', '"' }) < 0) return arg;
            var sb = new StringBuilder("\"");
            int backslashes = 0;
            foreach (char c in arg)
            {
                if (c == '\\') { backslashes++; continue; }
                if (c == '"') { sb.Append('\\', backslashes * 2 + 1); sb.Append('"'); }
                else { sb.Append('\\', backslashes); sb.Append(c); }
                backslashes = 0;
            }
            sb.Append('\\', backslashes * 2);
            sb.Append('"');
            return sb.ToString();
        }

        private static string EnvironmentBlock(IDictionary<string, string> env)
        {
            var sb = new StringBuilder();
            foreach (var kv in env.OrderBy(k => k.Key, StringComparer.OrdinalIgnoreCase))
            {
                if (string.IsNullOrEmpty(kv.Key) || kv.Key.IndexOf('=') > 0 || kv.Value == null) continue;
                sb.Append(kv.Key).Append('=').Append(kv.Value).Append('\0');
            }
            sb.Append('\0');
            return sb.ToString();
        }

        private sealed class ProcessWaitHandle : WaitHandle
        {
            public ProcessWaitHandle(IntPtr process) { SafeWaitHandle = new SafeWaitHandle(process, false); }
        }
    }
}

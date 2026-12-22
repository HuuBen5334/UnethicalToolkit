# Workbench for Windows

WinForms + Microsoft Edge WebView2 on **.NET Framework 4.8**, which comes with Windows 10
(1903 and later) and Windows 11, so the installer stays small and nothing else needs installing.
It does what the Mac shell does; [`docs/ARCHITECTURE.md`](../../docs/ARCHITECTURE.md) describes that.

| File | What it is |
|---|---|
| `Program.cs` | Entry point: single instance (a mutex, plus a named pipe that passes on the files from a second launch), the WebView2 runtime check |
| `MainForm.cs` | Window, sidebar, menus, shortcuts, Open With routing, quitting |
| `Tool.cs` | `tool.json` (v2), setup with uv, run, health checks, stop |
| `ChildProcess.cs` | Starts processes suspended in a Job Object (`KILL_ON_JOB_CLOSE`) with output going to the log; sends CTRL_BREAK |
| `ToolPage.cs` | One WebView2 per tool, the navigation rules, downloads, script dialogs and the `window.workbench` bridge (host side) |
| `bridge.js` | `window.workbench` (page side), including native file drops |
| `Theme.cs` | Every colour, light and dark, and following the Windows setting; `ThemedForm` is the base of every window |
| `Dialogs.cs` | Status pane, download notice, messages, prompts, the unsaved-changes question, PDF printing |
| `Native.cs` | Win32/COM interop |
| `installer.iss` | Inno Setup 6, per-user installer |
| `build.ps1` | Builds `Output\Workbench-Setup.exe` (used by CI) |

## Keys

| Key | Action |
|---|---|
| Ctrl+1 … Ctrl+9 | Switch tool |
| Ctrl+R, F5 | Reload the tool (starts it if it's stopped or failed) |
| Ctrl+. | Stop the current tool |
| Ctrl+Shift+O | Open the current tool in your browser |
| Ctrl+Shift+L | Show the tool's log (`%LOCALAPPDATA%\Workbench\logs\<id>.log`) |
| Ctrl+Shift+B | Show or hide the sidebar |
| Ctrl+W | Close: the tool can handle it first, otherwise Workbench quits |
| Ctrl+Q, Alt+F4 | Quit (every tool Workbench started is stopped, all at once) |

Right-click a tool in the sidebar for Start/Restart, Stop, Open in Browser and Show Log.
Files dropped on the sidebar go to the tool that opens their type.

## Where things go

`%LOCALAPPDATA%\Workbench` (`DATA`):

- `envs\<id>`: each tool's Python environment
- `python`: the Pythons that uv installs
- `cache\uv`, `cache\pycache`
- `webview2`: the browser profile
- `data\<id>`: each tool's own data
- `bin`: helper programs the tools download
- `logs`
- `settings.json`: selected tool, window position, sidebar

Uninstalling removes `envs`, `python`, `cache` and `webview2`. Tool data, logs and settings stay.

## Building

On Windows you need the .NET SDK 8 or later. If Inno Setup is missing, `build.ps1` installs it with Chocolatey or winget.

```powershell
$env:WORKBENCH_VERSION = "1.0.0"     # optional, default 0.1.0
pwsh ./shell/windows/build.ps1       # → shell/windows/Output/Workbench-Setup.exe
```

`build.ps1` downloads uv 0.13.17 (SHA-256 pinned) and runs `dotnet publish`. It stages
everything in `shell/windows/stage/`:

```
stage/app/Workbench.exe, *.dll, runtimes/   the shell
stage/app/bin/uv.exe                        uv
stage/app/tools/<id>/                       the tools, without tests or dev files; web apps ship only web/dist
stage/opens.iss                             Open With entries from every tool's "opens"
```

Then it runs `iscc installer.iss`. Build Media Extractor's `web/dist` first; CI does this.

To check that it compiles on any OS: `dotnet build shell/windows -c Release`.

`tests/test-theme.ps1 -Exe <built Workbench.exe>` checks that colours stay in `Theme.cs`, dark mode contrast, and
switching between light and dark (used by CI).

For development you can point the app at another tools folder or uv:
`WORKBENCH_TOOLS_DIR=C:\path\to\tools`, `WORKBENCH_UV=C:\path\to\uv.exe`. Set
`WORKBENCH_DEVTOOLS=1` to turn on the browser developer tools for pages (F12, or right-click → Inspect).

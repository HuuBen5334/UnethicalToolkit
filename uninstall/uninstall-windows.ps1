<#
Uninstall Workbench from this PC (installed for your user; no admin rights needed).

  powershell -ExecutionPolicy Bypass -File uninstall-windows.ps1            show what will be removed, ask, then remove it
  powershell -ExecutionPolicy Bypass -File uninstall-windows.ps1 -KeepData  keep each tool's own data (Doc Chat documents,
                                                                             PDF editor files, download history, the
                                                                             background-removal model)
  powershell -ExecutionPolicy Bypass -File uninstall-windows.ps1 -DryRun    only show what would be removed
  powershell -ExecutionPolicy Bypass -File uninstall-windows.ps1 -Yes       don't ask (for scripts)

It runs Workbench's own uninstaller (the one in Settings > Apps), then removes what that
leaves behind on purpose: your tools' data, logs, settings, Python and downloaded updates.
Files you made with Workbench and saved in your own folders (downloads, converted videos,
edited PDFs, processed images) are never touched.

Works in Windows PowerShell 5.1 and PowerShell 7.
#>
[CmdletBinding()]
param(
    [switch]$KeepData,
    [switch]$DryRun,
    [switch]$Yes
)

$ErrorActionPreference = 'Stop'

# Must match shell/windows/installer.iss (AppId) and Program.cs / Util.cs (paths).
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{6B0E3C1A-7F4D-4E8B-9C2A-5D1F8E3B7A40}_is1'
$ProgId = 'Workbench.File'
$ToolDirs = 'doc-chat', 'image-tools', 'media-extractor', 'pdf-editor'  # as in installer.iss
$Data = Join-Path $env:LOCALAPPDATA 'Workbench'
$DefaultApp = Join-Path $env:LOCALAPPDATA 'Programs\Workbench'
$UpdateTemp = Join-Path ([IO.Path]::GetTempPath()) 'Workbench-update'
$Classes = 'HKCU:\Software\Classes'

function Show-Path([string]$p) { $p.Replace($env:LOCALAPPDATA, '%LOCALAPPDATA%').Replace($env:APPDATA, '%APPDATA%') }

function Get-Size([string]$p) {
    try {
        $item = Get-Item -LiteralPath $p -Force
        $bytes = if ($item.PSIsContainer) {
            (Get-ChildItem -LiteralPath $p -Recurse -Force -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
        } else { $item.Length }
        if (-not $bytes) { return '0 B' }
        if ($bytes -ge 1GB) { return '{0:N1} GB' -f ($bytes / 1GB) }
        if ($bytes -ge 1MB) { return '{0:N0} MB' -f ($bytes / 1MB) }
        if ($bytes -ge 1KB) { return '{0:N0} KB' -f ($bytes / 1KB) }
        return "$bytes B"
    } catch { return '?' }
}

# A shortcut is ours if it opens Workbench.exe from the install folder.
function Test-OurShortcut([string]$lnk, [string]$appDir) {
    if (-not (Test-Path -LiteralPath $lnk)) { return $false }
    try {
        $target = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk).TargetPath
        return $target -and $appDir -and $target -eq [IO.Path]::Combine($appDir, 'Workbench.exe')
    } catch { return $false }
}

# What the installer puts in the install folder (installer.iss, build.ps1). Setup can
# install into any folder, so everything else in there is the user's own.
function Get-AppItems([string]$dir) {
    if (-not (Test-Path -LiteralPath $dir)) { return }
    foreach ($n in 'Workbench.exe', 'Workbench.exe.config', 'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll',
                   'WebView2Loader.dll', 'bin\uv.exe', 'LICENSE', 'THIRD_PARTY.md', 'unins000.exe', 'unins000.dat', 'unins000.msg') {
        $p = [IO.Path]::Combine($dir, $n)
        if (Test-Path -LiteralPath $p -PathType Leaf) { $p }
    }
    Get-ChildItem -LiteralPath ([IO.Path]::Combine($dir, 'runtimes')) -Directory -Filter 'win-*' -ErrorAction SilentlyContinue |
        ForEach-Object { Join-Path $_.FullName 'native\WebView2Loader.dll' } | Where-Object { Test-Path -LiteralPath $_ }
    foreach ($t in $ToolDirs) {
        $p = [IO.Path]::Combine($dir, 'tools', $t)
        if (Test-Path -LiteralPath $p) { $p }
    }
}

# Removes the install folder and the installer's folders in it, each only if empty.
function Remove-EmptyAppDirs([string]$dir) {
    if (-not (Test-Path -LiteralPath $dir)) { return }
    $sub = @(Get-ChildItem -LiteralPath ([IO.Path]::Combine($dir, 'runtimes')) -Directory -Filter 'win-*' -ErrorAction SilentlyContinue |
        ForEach-Object { (Join-Path $_.FullName 'native'), $_.FullName })
    foreach ($d in $sub + @('runtimes', 'bin', 'tools' | ForEach-Object { [IO.Path]::Combine($dir, $_) }) + $dir) {
        if ((Test-Path -LiteralPath $d) -and -not (Get-ChildItem -LiteralPath $d -Force)) { [IO.Directory]::Delete($d) }
    }
}

# ---- What's there ----
$uninstaller = $null
$appDir = $null
if (Test-Path $UninstallKey) {
    $k = Get-ItemProperty $UninstallKey
    if ($k.InstallLocation) { $appDir = $k.InstallLocation }
    if ($k.UninstallString) { $uninstaller = $k.UninstallString.Trim('"') }
}
if (-not $appDir -and (Test-Path (Join-Path $DefaultApp 'Workbench.exe'))) { $appDir = $DefaultApp }
if ($uninstaller -and -not (Test-Path -LiteralPath $uninstaller)) { $uninstaller = $null }

$files = New-Object System.Collections.Generic.List[string]
$appItems = @(if ($appDir) { Get-AppItems $appDir })
if (-not $uninstaller) { foreach ($i in $appItems) { $files.Add($i) } }
if (Test-Path -LiteralPath $Data) {
    if ($KeepData) {
        Get-ChildItem -LiteralPath $Data -Force | Where-Object { $_.Name -ne 'data' } | ForEach-Object { $files.Add($_.FullName) }
    } else { $files.Add($Data) }
}
if (Test-Path -LiteralPath $UpdateTemp) { $files.Add($UpdateTemp) }
$shortcuts = @(
    (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Workbench.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Workbench.lnk')
) | Where-Object { Test-OurShortcut $_ $appDir }
foreach ($s in $shortcuts) { $files.Add($s) }

# "Open with" entries (HKCU only; the installer never changes your default apps).
$keys = New-Object System.Collections.Generic.List[string]
foreach ($k in @("$Classes\$ProgId", "$Classes\Applications\Workbench.exe")) { if (Test-Path $k) { $keys.Add($k) } }
$openWith = @(Get-ChildItem $Classes -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -like '.*' } | ForEach-Object {
    $ow = Join-Path $_.PSPath 'OpenWithProgids'
    if ((Test-Path $ow) -and ((Get-Item $ow).GetValueNames() -contains $ProgId)) { $ow }
})
if ((Test-Path $UninstallKey) -and -not $uninstaller) { $keys.Add($UninstallKey) }  # a broken install's entry in Settings > Apps

if (-not $files.Count -and -not $keys.Count -and -not $openWith.Count -and -not $uninstaller) {
    Write-Host "Workbench isn't installed for this user: nothing to remove."
    exit 0
}

Write-Host 'This will remove:'
if ($uninstaller) { Write-Host '            Workbench (with its own uninstaller, as in Settings > Apps)' }
if ($appDir) { Write-Host "            from $(Show-Path $appDir) (only Workbench's own files)" }
foreach ($f in $files) { Write-Host ('  {0,8}  {1}' -f (Get-Size $f), (Show-Path $f)) }
foreach ($k in $keys) { Write-Host ('  {0,8}  {1}' -f 'registry', ($k -replace '^HKCU:\\', 'HKCU\')) }
if ($openWith.Count) { Write-Host ('  {0,8}  "Open with" Workbench for {1} file types' -f 'registry', $openWith.Count) }
if ($KeepData -and (Test-Path -LiteralPath (Join-Path $Data 'data'))) {
    Write-Host "Keeping your tools' data: $(Show-Path (Join-Path $Data 'data'))"
}
Write-Host 'Files you saved in your own folders are not touched.'

if ($DryRun) { Write-Host '(Dry run: nothing was removed.)'; exit 0 }

if (-not $Yes) {
    if ([Console]::IsInputRedirected) {
        Write-Host 'Not asking without a console: run it again with -Yes to confirm.'
        exit 1
    }
    $answer = Read-Host "Remove these? This can't be undone. [y/N]"
    if ($answer -notmatch '^(y|yes)$') { Write-Host 'Nothing was removed.'; exit 0 }
}

# ---- Quit Workbench and its tools ----
function Get-Ours {
    Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $p = $null; try { $p = $_.Path } catch {}
        $p -and (($appDir -and $p -in [IO.Path]::Combine($appDir, 'Workbench.exe'), [IO.Path]::Combine($appDir, 'bin\uv.exe')) -or
                 $p.StartsWith("$Data\", [StringComparison]::OrdinalIgnoreCase))
    }
}
$app = @(Get-Ours | Where-Object { $_.ProcessName -eq 'Workbench' })
if ($app.Count) {
    Write-Host 'Quitting Workbench...'
    foreach ($p in $app) { [void]$p.CloseMainWindow() }
    for ($i = 0; $i -lt 20 -and @(Get-Ours | Where-Object { $_.ProcessName -eq 'Workbench' }).Count; $i++) { Start-Sleep -Milliseconds 500 }
    if (@(Get-Ours | Where-Object { $_.ProcessName -eq 'Workbench' }).Count) {
        Write-Host 'Workbench is still open (it may be waiting on a question). Quit it, then run this again.'
        exit 1
    }
}
# Tool servers run from Workbench's own Python; they stop with the app, but one left
# behind would hold files open.
Get-Ours | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

# ---- Workbench's own uninstaller: removes the app, shortcuts and "Open with" ----
if ($uninstaller) {
    Write-Host 'Running the Workbench uninstaller...'
    $p = Start-Process -FilePath $uninstaller -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART' -Wait -PassThru
    # It finishes from a copy of itself in TEMP: wait until its entry in Settings > Apps is gone.
    for ($i = 0; $i -lt 240 -and (Test-Path $UninstallKey); $i++) { Start-Sleep -Milliseconds 500 }
    if (Test-Path $UninstallKey) {
        Write-Host "The Workbench uninstaller didn't finish (exit code $($p.ExitCode)). Nothing else was removed."
        exit 1
    }
    for ($i = 0; $i -lt 20 -and (Test-Path -LiteralPath $uninstaller); $i++) { Start-Sleep -Milliseconds 500 }  # it deletes itself last
}

# ---- What it leaves behind ----
$failed = $false
foreach ($f in @($files) + $appItems) {
    if (Test-Path -LiteralPath $f) {
        try { Remove-Item -LiteralPath $f -Recurse -Force }
        catch { Write-Host "Couldn't remove: $(Show-Path $f) ($($_.Exception.Message))"; $failed = $true }
    }
}
if ($appDir) {
    try { Remove-EmptyAppDirs $appDir }
    catch { Write-Host "Couldn't remove: $(Show-Path $appDir) ($($_.Exception.Message))"; $failed = $true }
}
foreach ($k in $keys) { if (Test-Path $k) { Remove-Item $k -Recurse -Force } }
foreach ($ow in $openWith) {
    if (Test-Path $ow) { Remove-ItemProperty -Path $ow -Name $ProgId -ErrorAction SilentlyContinue }
}
if (-not $KeepData -and (Test-Path -LiteralPath $Data)) {
    Remove-Item -LiteralPath $Data -Recurse -Force -ErrorAction SilentlyContinue
}

if ($failed) {
    Write-Host 'Some items could not be removed (see above). Close any program using them and run this again.'
    exit 1
}
Write-Host 'Workbench is uninstalled.'
if ($appDir -and (Test-Path -LiteralPath $appDir)) { Write-Host "Left in place: $(Show-Path $appDir) has files that aren't Workbench's." }

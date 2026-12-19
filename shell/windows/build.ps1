<#
.SYNOPSIS
  Builds Workbench-Setup.exe (CI: windows-latest, run from the repo root with no arguments).

  1. Downloads the pinned uv for x86_64-pc-windows-msvc and checks its SHA-256
     (pinned here, and against the release's own .sha256 file).
  2. Builds the shell (Release) with the .NET SDK.
  3. Stages app + bin\uv.exe + tools\ (no tests or dev files) in shell\windows\stage\app.
  4. Writes stage\opens.iss (Open With entries from every tool's "opens").
  5. Runs Inno Setup (installed with Chocolatey or winget if missing).
  Output: shell\windows\Output\Workbench-Setup.exe

  Version: $env:WORKBENCH_VERSION (default 0.1.0). Needs: .NET SDK 8+, internet.
#>
[CmdletBinding()]
param(
    [string]$Version = $(if ($env:WORKBENCH_VERSION) { $env:WORKBENCH_VERSION } else { '0.1.0' })
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-StrictMode -Version Latest

$UvVersion = '0.13.17'
$UvAsset   = 'uv-x86_64-pc-windows-msvc.zip'
$UvSha256  = '36f0b1614657755db8782842a627bc56f293a6275cfc5d14fa2d62b215646a55'

$Here   = $PSScriptRoot
$Repo   = (Resolve-Path (Join-Path $Here '..\..')).Path
$Stage  = Join-Path $Here 'stage'
$App    = Join-Path $Stage 'app'
$Dl     = Join-Path $Stage 'download'
$Output = Join-Path $Here 'Output'

if ($Version -notmatch '^\d+(\.\d+){0,3}$') { throw "WORKBENCH_VERSION must be numeric like 1.2.3, not '$Version'" }

function Step($m) { Write-Host "==> $m" -ForegroundColor Cyan }

if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
New-Item -ItemType Directory -Force $App, $Dl, $Output, (Join-Path $App 'bin') | Out-Null

# ---------------------------------------------------------------- 1. uv
Step "uv $UvVersion"
$base = "https://github.com/astral-sh/uv/releases/download/$UvVersion"
$zip = Join-Path $Dl $UvAsset
Invoke-WebRequest "$base/$UvAsset" -OutFile $zip
Invoke-WebRequest "$base/$UvAsset.sha256" -OutFile "$zip.sha256"
$published = ((Get-Content "$zip.sha256" -Raw).Trim() -split '\s+')[0].ToLowerInvariant()
$actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
if ($published -ne $UvSha256) { throw "uv checksum file says $published, expected the pinned $UvSha256" }
if ($actual -ne $UvSha256) { throw "uv download has SHA-256 $actual, expected $UvSha256" }
$uvDir = Join-Path $Dl 'uv'
Expand-Archive $zip -DestinationPath $uvDir -Force
$uvExe = Get-ChildItem $uvDir -Recurse -Filter 'uv.exe' | Select-Object -First 1
if (-not $uvExe) { throw 'uv.exe not found in the uv archive' }
Copy-Item $uvExe.FullName (Join-Path $App 'bin\uv.exe')

# ---------------------------------------------------------------- 2. the shell
Step "Workbench $Version (dotnet publish)"
dotnet publish (Join-Path $Here 'Workbench.csproj') -c Release -o $App "-p:Version=$Version" --nologo
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed ($LASTEXITCODE)" }
# Not used by a WinForms app; debug symbols are embedded in the exe.
Get-ChildItem $App -Filter 'Microsoft.Web.WebView2.Wpf.*' | Remove-Item -Force
Get-ChildItem $App -Filter '*.pdb' | Remove-Item -Force
Get-ChildItem $App -Filter '*.xml' | Remove-Item -Force

# ---------------------------------------------------------------- 3. the tools
Step 'tools'
$skipDirs  = @('tests', 'test', '__pycache__', '.venv', 'venv', 'node_modules', '.pytest_cache', '.mypy_cache',
               '.ruff_cache', '.git', '.github', '.idea', '.vscode')
$skipFiles = @('requirements-dev.txt', 'requirements.in', 'pytest.ini', 'conftest.py', '.DS_Store', 'Thumbs.db')
function Copy-Clean([string]$from, [string]$to) {
    New-Item -ItemType Directory -Force $to | Out-Null
    foreach ($item in Get-ChildItem -LiteralPath $from -Force) {
        if ($item.PSIsContainer) {
            if ($skipDirs -contains $item.Name) { continue }
            # A web app ships only its build (web\dist), not its sources.
            if ($item.Name -eq 'web' -and (Test-Path (Join-Path $item.FullName 'package.json'))) {
                $dist = Join-Path $item.FullName 'dist'
                if (-not (Test-Path (Join-Path $dist 'index.html'))) { throw "$dist is missing: build the web app first" }
                Copy-Clean $dist (Join-Path $to 'web\dist')
                continue
            }
            Copy-Clean $item.FullName (Join-Path $to $item.Name)
        } else {
            $n = $item.Name
            if ($skipFiles -contains $n -or $n -like '*.pyc' -or $n -like '.env*' -or $n -like '*.local' -or
                $n -like 'test_*.py' -or $n -like '*.log') { continue }
            Copy-Item -LiteralPath $item.FullName (Join-Path $to $n)
        }
    }
}
$opens = New-Object System.Collections.Generic.SortedSet[string]
foreach ($tool in Get-ChildItem (Join-Path $Repo 'tools') -Directory) {
    $manifest = Join-Path $tool.FullName 'tool.json'
    if (-not (Test-Path $manifest)) { continue }
    $m = Get-Content $manifest -Raw | ConvertFrom-Json
    Write-Host "    $($m.id)"
    Copy-Clean $tool.FullName (Join-Path $App "tools\$($tool.Name)")
    if ($m.PSObject.Properties['opens']) {
        foreach ($e in $m.opens) {
            $x = "$e".Trim('.', ' ').ToLowerInvariant()
            if ($x -match '^[a-z0-9_+-]+$') { [void]$opens.Add($x) }
        }
    }
}

# ---------------------------------------------------------------- 4. Open With entries
$lines = foreach ($x in $opens) {
    "Root: HKCU; Subkey: `"Software\Classes\.$x\OpenWithProgids`"; ValueType: string; ValueName: `"Workbench.File`"; ValueData: `"`"; Flags: uninsdeletevalue; Tasks: openwith"
    "Root: HKCU; Subkey: `"Software\Classes\Applications\{#AppExe}\SupportedTypes`"; ValueType: string; ValueName: `".$x`"; ValueData: `"`"; Tasks: openwith"
}
Set-Content (Join-Path $Stage 'opens.iss') -Value (@('; Generated by build.ps1') + $lines) -Encoding UTF8
Write-Host "    Open With: $($opens -join ', ')"

# ---------------------------------------------------------------- 5. Inno Setup
Step 'Inno Setup'
function Find-Iscc {
    $cmd = Get-Command iscc -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
                     "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe")) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    return $null
}
$iscc = Find-Iscc
if (-not $iscc) {
    if (Get-Command choco -ErrorAction SilentlyContinue) {
        choco install innosetup -y --no-progress | Out-Host
    } elseif (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id JRSoftware.InnoSetup -e --silent --accept-package-agreements --accept-source-agreements | Out-Host
    }
    $iscc = Find-Iscc
    if (-not $iscc) { throw 'Inno Setup 6 (ISCC.exe) is not installed and could not be installed' }
}
& $iscc "/DAppVersion=$Version" "/DStageDir=$Stage" "/DRepoDir=$Repo" "/O$Output" (Join-Path $Here 'installer.iss')
if ($LASTEXITCODE -ne 0) { throw "ISCC failed ($LASTEXITCODE)" }

$setup = Join-Path $Output 'Workbench-Setup.exe'
if (-not (Test-Path $setup)) { throw "$setup was not produced" }
Step "Done: $setup ($([math]::Round((Get-Item $setup).Length / 1MB, 1)) MB)"

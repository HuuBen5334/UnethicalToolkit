# Tests what uninstall-windows.ps1 counts as Workbench's own files, in a temp folder.
# It loads only the script's functions: nothing is uninstalled, and the registry and a
# real install are never read or changed. (CI's Windows build runs the whole script.)
# Run: powershell -ExecutionPolicy Bypass -File uninstall\tests\test-windows.ps1

$ErrorActionPreference = 'Stop'
$script = Join-Path (Split-Path $PSScriptRoot) 'uninstall-windows.ps1'
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($script, [ref]$null, [ref]$errors)
if ($errors) { throw "$script doesn't parse: $($errors[0].Message)" }
foreach ($f in $ast.FindAll({ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
    . ([scriptblock]::Create($f.Extent.Text))
}

. ([scriptblock]::Create(($ast.FindAll({ $args[0] -is [Management.Automation.Language.AssignmentStatementAst] -and
    $args[0].Left.Extent.Text -eq '$ToolDirs' }, $false) | ForEach-Object { $_.Extent.Text }) -join "`n"))

$fails = 0
function Check([string]$what, [bool]$ok) {
    if ($ok) { Write-Host "ok    $what" } else { Write-Host "FAIL  $what"; $script:fails++ }
}

$ours = 'Workbench.exe', 'Workbench.exe.config', 'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll',
        'WebView2Loader.dll', 'LICENSE', 'THIRD_PARTY.md', 'unins000.exe', 'unins000.dat', 'bin\uv.exe',
        'runtimes\win-x64\native\WebView2Loader.dll', 'tools\doc-chat\tool.json', 'tools\doc-chat\app\main.py'
$mine = 'thesis.docx', 'bin\my.exe', 'runtimes\mine.txt', 'runtimes\win-x64\mine.txt', 'tools\hammer.txt',
        'tools\my project\code.py', 'tools\my tool\tool.json', 'photos\cat.jpg'
$root = Join-Path ([IO.Path]::GetTempPath()) ('wb-uninstall-test-' + [guid]::NewGuid().ToString('N'))
try {
    foreach ($case in 'only Workbench', 'shared [1] folder') {
        $dir = Join-Path $root $case
        $shared = $case -ne 'only Workbench'
        foreach ($f in $ours + $(if ($shared) { $mine })) {
            if (-not $f) { continue }
            $p = [IO.Path]::Combine($dir, $f)
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($p))
            [IO.File]::WriteAllText($p, 'x')
        }
        foreach ($i in @(Get-AppItems $dir)) { Remove-Item -LiteralPath $i -Recurse -Force }
        Remove-EmptyAppDirs $dir
        foreach ($f in $ours) { Check "${case}: $f removed" (-not (Test-Path -LiteralPath (Join-Path $dir $f))) }
        if ($shared) { foreach ($f in $mine) { Check "${case}: $f kept" (Test-Path -LiteralPath (Join-Path $dir $f)) } }
        else { Check "${case}: folder removed" (-not (Test-Path -LiteralPath $dir)) }
    }
    $missing = Join-Path $root 'missing'
    Remove-EmptyAppDirs $missing
    Check 'a missing folder is fine' (-not @(Get-AppItems $missing).Count)
    $drive = [char[]](90..68) | Where-Object { -not (Test-Path "${_}:\") } | Select-Object -First 1
    $ok = try { Remove-EmptyAppDirs "${drive}:\Workbench"; -not @(Get-AppItems "${drive}:\Workbench").Count } catch { $false }
    Check 'a missing drive is fine' $ok

    # A tool that isn't in both lists would be left behind; "tools" as a whole may hold the user's files.
    $repo = Split-Path (Split-Path $PSScriptRoot)
    $iss = Get-Content (Join-Path $repo 'shell\windows\installer.iss')
    foreach ($m in Get-ChildItem (Join-Path $repo 'tools\*\tool.json')) {
        $id = $m.Directory.Name
        $entry = "Type: filesandordirs; Name: `"{app}\tools\$id`""
        Check "$id is in installer.iss twice (update, uninstall)" (@($iss -eq $entry).Count -eq 2)
        Check "$id is in uninstall-windows.ps1" ($ToolDirs -contains $id)
    }
    Check 'the installer never deletes the whole tools folder' (-not ($iss -match '^Type: filesandordirs; Name: "\{app\}(\\tools)?"'))
} finally {
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
if ($fails) { Write-Host "$fails failed"; exit 1 }
Write-Host 'all passed'

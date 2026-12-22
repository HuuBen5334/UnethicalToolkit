# Tests that the Windows shell follows light and dark mode: colours only come from Theme.cs, the
# dark palette is readable, open windows switch both ways, and Windows' setting is read correctly.
# No window is shown, and your own Windows theme setting is never written.
# Run: powershell -ExecutionPolicy Bypass -File shell\windows\tests\test-theme.ps1 [-Exe path\to\Workbench.exe]

param([string]$Exe = '')

$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -eq 'Core' -or [Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') {
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $more = @(); if ($Exe) { $more = '-Exe', $Exe }
    & $ps -NoProfile -STA -ExecutionPolicy Bypass -File $PSCommandPath @more
    exit $LASTEXITCODE
}

$src = Split-Path $PSScriptRoot
$fails = 0
function Check([string]$what, [bool]$ok) {
    if ($ok) { Write-Host "ok    $what" } else { Write-Host "FAIL  $what"; $script:fails++ }
}

# ---- A. Colours and message boxes only in Theme.cs ----

# Comments and the text of strings, blanked out with their line breaks kept.
$skip = [regex]'(?s)@?\$?@"(?:[^"]|"")*"|\$?"(?:\\.|[^"\\\r\n])*"|''(?:\\.|[^''\\\r\n])+''|//[^\r\n]*|/\*.*?\*/'
$blank = [Text.RegularExpressions.MatchEvaluator] { param($m) $m.Value -replace '[^\r\n]', ' ' }
$banned = [ordered]@{
    '\b(SystemColors|SystemBrushes|SystemPens|ColorTranslator|KnownColor)\b' = 'use a colour from Theme.Current'
    '(?<!\w)(Color|Brushes|Pens)\.(?!(Transparent|Empty)\b)\w+' = 'use a colour from Theme.Current'
    '\bMessageBox\s*\.\s*Show\b'                             = 'use the themed messages in Dialogs'
    '\bclass\s+\w+\s*:\s*([\w.]+\.)?Form\b'                  = 'derive from ThemedForm'
    '\bnew\s+([\w.]+\.)?Form\s*[({]'                         = 'use a ThemedForm'
}
$found = @()
$files = @(Get-ChildItem $src -Filter *.cs | Where-Object { $_.Name -ne 'Theme.cs' })
foreach ($f in $files) {
    $code = $skip.Replace([IO.File]::ReadAllText($f.FullName), $blank)
    foreach ($p in $banned.Keys) {
        foreach ($m in [regex]::Matches($code, $p)) {
            $line = ($code.Substring(0, $m.Index) -split "`n").Count
            $found += "$($f.Name):$line  $($m.Value): $($banned[$p])"
        }
    }
}
$found | Sort-Object | ForEach-Object { Write-Host "      $_" }
Check "no colours, message boxes or plain forms outside Theme.cs ($($files.Count) files)" ($files.Count -gt 0 -and $found.Count -eq 0)

# ---- the built app ----

if (-not $Exe) {
    $Exe = 'stage\app\Workbench.exe', 'bin\Release\net48\Workbench.exe' | ForEach-Object { Join-Path $src $_ } |
        Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $Exe -or -not (Test-Path $Exe)) {
    Check 'Workbench.exe is built (build it first, or pass -Exe)' $false
    exit 1
}
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$asm = [Reflection.Assembly]::LoadFrom((Resolve-Path $Exe).Path)
$any = [Reflection.BindingFlags]'Public,NonPublic,Static,Instance'
function Get-AppType([string]$name) {
    $t = $asm.GetType("Workbench.$name")
    if (-not $t) { throw "Workbench.$name is missing from $Exe" }
    $t
}
$Theme = Get-AppType Theme
$Palette = Get-AppType Palette
$Dark = $Palette.GetField('Dark', $any).GetValue($null)
function Get-System { $Palette.GetProperty('System', $any).GetValue($null, $null) }   # a new one each time
function Get-Current { $Theme.GetProperty('Current', $any).GetValue($null, $null) }
function Test-IsDark { [bool]$Theme.GetProperty('IsDark', $any).GetValue($null, $null) }
function Use-Palette($p) { [void]$Theme.GetMethod('Use', $any).Invoke($null, @($p)) }
function New-Part([string]$type, [object[]]$with) {
    [Activator]::CreateInstance((Get-AppType $type), $any, $null, $with, $null)
}

# ---- B. The dark palette is readable ----

function Get-Luminance([Drawing.Color]$c) {
    $v = foreach ($x in $c.R, $c.G, $c.B) {
        $x = $x / 255
        if ($x -le 0.04045) { $x / 12.92 } else { [Math]::Pow(($x + 0.055) / 1.055, 2.4) }
    }
    0.2126 * $v[0] + 0.7152 * $v[1] + 0.0722 * $v[2]
}
function Get-Contrast($a, $b) {
    $x = Get-Luminance $a; $y = Get-Luminance $b
    ([Math]::Max($x, $y) + 0.05) / ([Math]::Min($x, $y) + 0.05)
}
$colour = @{}
foreach ($f in $Palette.GetFields($any)) {
    if (-not $f.IsStatic -and $f.FieldType -eq [Drawing.Color]) { $colour[$f.Name] = $f.GetValue($Dark) }
}
$clear = @($colour.Keys | Where-Object { $colour[$_].A -ne 255 })
Check "dark colours are opaque ($($colour.Count) colours) $clear" ($colour.Count -gt 0 -and $clear.Count -eq 0)

$rules = @(
    @{ On = 'Chrome', 'Content', 'Raised', 'Field'; Of = 'Text', 'TextMuted', 'Link'; Min = 4.5 }
    @{ On = 'Hover', 'Pressed', 'Selected', 'SelectedFocus'; Of = @('Text'); Min = 4.5 }
    @{ On = @('Badge'); Of = @('BadgeText'); Min = 4.5 }
    @{ On = @('ToastBack'); Of = 'ToastText', 'ToastMuted', 'ToastLink'; Min = 4.5 }
    @{ On = 'Chrome', 'Selected', 'SelectedFocus'; Of = 'Running', 'Busy', 'Failed'; Min = 3 }
)
$pairs = 0; $weak = @()
foreach ($r in $rules) {
    foreach ($on in $r.On) {
        foreach ($of in $r.Of) {
            $pairs++
            if (-not ($colour.ContainsKey($on) -and $colour.ContainsKey($of))) { $weak += "$of on ${on}: no such colour"; continue }
            $c = Get-Contrast $colour[$of] $colour[$on]
            if ($c -lt $r.Min) { $weak += '{0} on {1}: {2:0.00}, needs {3}' -f $of, $on, $c, $r.Min }
        }
    }
}
$weak | ForEach-Object { Write-Host "      $_" }
Check "dark colours have enough contrast ($pairs pairs)" ($weak.Count -eq 0)

# ---- C. Open windows switch both ways ----

function Get-Tree([Windows.Forms.Control]$c) {
    $c
    foreach ($k in @($c.Controls)) { Get-Tree $k }
}
function Get-Name($c) { "$($c.GetType().Name) '$(($c.Text -split "`n")[0])'" }
function Get-Look($c) {
    $l = "back $($c.BackColor) fore $($c.ForeColor)"
    if ($c -is [Windows.Forms.ButtonBase]) { $l += " $($c.FlatStyle) visual $($c.UseVisualStyleBackColor)" }
    if ($c -is [Windows.Forms.LinkLabel]) { $l += " link $($c.LinkColor) active $($c.ActiveLinkColor)" }
    if ($c -is [Windows.Forms.TextBoxBase]) { $l += " $($c.BorderStyle)" }
    $l
}
# Every window and control of the update flow, plus a status pane showing all its parts.
function New-Windows {
    $prompt = New-Part UpdatePrompt @('Title', 'Text', "One`nTwo")
    $progress = New-Part DownloadProgress @('Downloading')
    $pane = New-Part StatusPane @()
    [void]$pane.GetType().GetMethod('Set', $any).Invoke($pane, @('Title', 'Detail', $true, 'log', $true))
    $prompt.Controls.Add($pane)
    foreach ($w in $prompt, $progress) { foreach ($c in Get-Tree $w) { [void]$c.Handle } }
    $prompt, $progress
}
function Get-Listeners {
    $d = $Theme.GetField('Changed', $any).GetValue($null)
    if ($d) { $d.GetInvocationList().Count } else { 0 }
}

$was = Get-Current
$before = Get-Listeners
try {
    Use-Palette (Get-System)
    $light = @(New-Windows)
    $all = @($light | ForEach-Object { Get-Tree $_ })
    $looks = @($all | ForEach-Object { Get-Look $_ })

    # Light must be what Windows Forms does by itself: the pane's controls against untouched ones on the same white.
    $stock = New-Object Windows.Forms.UserControl
    $stock.BackColor = [Drawing.SystemColors]::Window
    $stock.ForeColor = [Drawing.SystemColors]::WindowText
    $bad = @()
    foreach ($c in $all | Where-Object { $_.Parent -and $_.Parent.GetType().Name -eq 'StatusPane' -and $_.GetType().Namespace -eq 'System.Windows.Forms' }) {
        $plain = New-Object $c.GetType().FullName
        if ($c -is [Windows.Forms.TextBoxBase]) { $plain.ReadOnly = $c.ReadOnly; $plain.BorderStyle = $c.BorderStyle }
        $stock.Controls.Add($plain)
        if ((Get-Look $c) -ne (Get-Look $plain)) { $bad += "$(Get-Name $c): $(Get-Look $c); Windows has $(Get-Look $plain)" }
    }
    $bad | ForEach-Object { Write-Host "      $_" }
    Check "light is Windows' own look ($($stock.Controls.Count) controls)" ($stock.Controls.Count -ge 4 -and $bad.Count -eq 0)
    $stock.Dispose()

    Use-Palette $Dark
    $bad = @()
    foreach ($c in $all) {
        $b = $c
        while ($b.BackColor.A -eq 0 -and $b.Parent) { $b = $b.Parent }
        $back = $b.BackColor
        $fore = $c.ForeColor
        if ($c -is [Windows.Forms.LinkLabel]) { $fore = $c.LinkColor }
        if ((Get-Luminance $back) -gt 0.1) { $bad += "$(Get-Name $c): light background $back" }
        $min = 4.5; if ($c -is [Windows.Forms.ProgressBar]) { $min = 3 }
        if ((Get-Contrast $fore $back) -lt $min) { $bad += "$(Get-Name $c): $fore on $back" }
        if ($c -is [Windows.Forms.ButtonBase] -and $c.UseVisualStyleBackColor) { $bad += "$(Get-Name $c): Windows still draws it light" }
    }
    $bad | ForEach-Object { Write-Host "      $_" }
    Check "open windows turn dark ($($all.Count) controls)" ($all.Count -gt 10 -and $bad.Count -eq 0)

    $born = @(New-Windows)   # opened while dark
    Use-Palette (Get-System)
    foreach ($case in @(@{ What = 'windows go back to light exactly'; Now = $all },
                        @{ What = 'windows opened in dark turn light the same way'; Now = @($born | ForEach-Object { Get-Tree $_ }) })) {
        $bad = @()
        if ($case.Now.Count -ne $looks.Count) { $bad += "$($case.Now.Count) controls, expected $($looks.Count)" }
        else {
            for ($i = 0; $i -lt $looks.Count; $i++) {
                $l = Get-Look $case.Now[$i]
                if ($l -ne $looks[$i]) { $bad += "$(Get-Name $case.Now[$i]): $l; was $($looks[$i])" }
            }
        }
        $bad | ForEach-Object { Write-Host "      $_" }
        Check $case.What ($bad.Count -eq 0)
    }
    foreach ($w in $light + $born) { $w.Dispose() }
    $after = Get-Listeners
    Check "closed windows stop listening ($before before, $after after)" ($after -eq $before)
} finally { Use-Palette $was }

# ---- D. Windows' own setting ----

if ([Windows.Forms.SystemInformation]::HighContrast) {
    Check "high contrast keeps Windows' own colours" (-not [object]::ReferenceEquals($Theme.GetMethod('FromWindows', $any).Invoke($null, @()), $Dark))
    Write-Host 'skip  light and dark setting: high contrast is on'
} else {
    Add-Type -Namespace WorkbenchTest -Name Reg -MemberDefinition @"
[DllImport("advapi32.dll")] public static extern int RegOverridePredefKey(IntPtr key, IntPtr to);
"@
    # In this process only, HKEY_CURRENT_USER becomes a temporary key; values are written to that key directly.
    $hkcu = [IntPtr][int]0x80000001
    $name = "Software\WorkbenchThemeTest-$PID"
    $temp = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($name)
    $set = $temp.CreateSubKey('Software\Microsoft\Windows\CurrentVersion\Themes\Personalize')
    try {
        $r = [WorkbenchTest.Reg]::RegOverridePredefKey($hkcu, $temp.Handle.DangerousGetHandle())
        if ($r) { throw "RegOverridePredefKey: error $r" }
        foreach ($case in @(@{ Value = 0; What = 'dark' }, @{ Value = 1; What = 'light' }, @{ Value = $null; What = 'light' })) {
            if ($null -eq $case.Value) { $set.DeleteValue('AppsUseLightTheme', $false) }
            else { $set.SetValue('AppsUseLightTheme', $case.Value, 'DWord') }
            $got = $Theme.GetMethod('FromWindows', $any).Invoke($null, @())
            [void]$Theme.GetMethod('Refresh', $any).Invoke($null, @())
            $label = if ($null -eq $case.Value) { 'missing' } else { $case.Value }
            Check "AppsUseLightTheme $label is $($case.What)" ([object]::ReferenceEquals($got, $Dark) -eq ($case.What -eq 'dark') -and
                (Test-IsDark) -eq ($case.What -eq 'dark'))
        }
    } finally {
        [void][WorkbenchTest.Reg]::RegOverridePredefKey($hkcu, [IntPtr]::Zero)
        $set.Dispose(); $temp.Dispose()
        [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($name, $false)
        Use-Palette $was
    }
}

if ($fails) { Write-Host "$fails check(s) failed"; exit 1 }
Write-Host 'All theme checks passed.'
exit 0

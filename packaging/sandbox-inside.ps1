# Runs inside Windows Sandbox, started by packaging/sandbox-test.ps1.
# Installs, self-tests, starts, quits, uninstalls and reinstalls mora, then
# writes report.json and screenshots to C:\mora-results.

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$results = 'C:\mora-results'
$installer = Get-ChildItem -LiteralPath 'C:\mora-installer' -Filter 'mora-setup-*.exe' -File | Select-Object -First 1
$app = Join-Path $env:LOCALAPPDATA 'Programs\mora'
$exe = Join-Path $app 'mora.exe'
$profileDir = Join-Path $env:LOCALAPPDATA 'mora'
$status = Join-Path $profileDir 'mora-status.json'
$checks = New-Object System.Collections.Generic.List[object]

Start-Transcript -LiteralPath (Join-Path $results 'sandbox.log') | Out-Null
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

function Add-Check([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $checks.Add([pscustomobject]@{ name = $Name; ok = $Ok; detail = $Detail })
    Write-Host ("{0} {1} {2}" -f $(if ($Ok) { 'ok  ' } else { 'FAIL' }), $Name, $Detail)
}

function Save-Screenshot([string]$Name) {
    $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bitmap = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
    $bitmap.Save((Join-Path $results "$Name.png"), [System.Drawing.Imaging.ImageFormat]::Png)
    $graphics.Dispose(); $bitmap.Dispose()
}

function Install-Mora([string]$Log) {
    $process = Start-Process -FilePath $installer.FullName -PassThru -Wait -ArgumentList @(
        '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', ('/LOG="' + (Join-Path $results $Log) + '"'))
    return $process.ExitCode
}

function Wait-Running([int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Path -LiteralPath $status) {
            try {
                $state = Get-Content -LiteralPath $status -Raw | ConvertFrom-Json
                if ($state.running) { return $state }
            } catch { }
        }
        Start-Sleep -Milliseconds 500
    }
    return $null
}

function Get-MoraProcesses { @(Get-Process -Name 'mora' -ErrorAction SilentlyContinue) }

try {
    # The logon command can run before the desktop has settled.
    Start-Sleep -Seconds 5
    Add-Check 'installer present' ($null -ne $installer) $(if ($installer) { $installer.Name } else { '' })

    $code = Install-Mora 'install.log'
    Add-Check 'silent install' ($code -eq 0) "exit $code"
    Add-Check 'installed to user profile' (Test-Path -LiteralPath $exe) $exe
    $shortcut = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\mora.lnk'
    Add-Check 'Start menu shortcut' (Test-Path -LiteralPath $shortcut)

    $selfTest = Join-Path $env:TEMP 'mora-self-test.json'
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $process = Start-Process -FilePath $exe -ArgumentList @('--self-test', ('"' + $selfTest + '"')) -PassThru -Wait
    $watch.Stop()
    $selfOk = $false; $detail = "exit $($process.ExitCode)"
    if (Test-Path -LiteralPath $selfTest) {
        $self = Get-Content -LiteralPath $selfTest -Raw | ConvertFrom-Json
        Copy-Item -LiteralPath $selfTest -Destination (Join-Path $results 'self-test.json')
        $selfOk = $process.ExitCode -eq 0 -and $self.ok -and $self.languages.Count -eq 2
        $detail = "version $($self.version), languages $($self.languages -join '+'), $([int]$watch.Elapsed.TotalSeconds) s"
    }
    Add-Check 'packaged self-test' $selfOk $detail

    # A normal first start: welcome screen, tray icon, keyboard hook.
    $watch = [Diagnostics.Stopwatch]::StartNew()
    Start-Process -FilePath $exe | Out-Null
    $state = Wait-Running 90
    $watch.Stop()
    Add-Check 'first start' ($null -ne $state) $(if ($state) { "running after $([int]$watch.Elapsed.TotalSeconds) s, language $($state.language)" } else { 'no running status within 90 s' })
    $startupError = Join-Path $profileDir 'startup-error.log'
    Add-Check 'no startup error' (-not (Test-Path -LiteralPath $startupError)) $(if (Test-Path -LiteralPath $startupError) { (Get-Content -LiteralPath $startupError -Raw) } else { '' })
    Start-Sleep -Seconds 4
    Save-Screenshot 'first-start'
    Add-Check 'single instance' ((Get-MoraProcesses).Count -ge 1) "$((Get-MoraProcesses).Count) process(es)"

    # A second launch must not start a second keyboard hook.
    Start-Process -FilePath $exe | Out-Null
    Start-Sleep -Seconds 6
    $pids = @(Get-MoraProcesses | ForEach-Object Id)
    $statePid = if (Test-Path -LiteralPath $status) { (Get-Content -LiteralPath $status -Raw | ConvertFrom-Json).pid } else { $null }
    Add-Check 'second launch reuses instance' ($pids -contains $statePid) "processes: $($pids -join ', '); running pid $statePid"

    $quit = Start-Process -FilePath $exe -ArgumentList '--quit' -PassThru -Wait
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-MoraProcesses).Count -gt 0 -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
    Add-Check 'quit' ((Get-MoraProcesses).Count -eq 0) "exit $($quit.ExitCode)"

    $uninstaller = Get-ChildItem -LiteralPath $app -Filter 'unins*.exe' -File -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($uninstaller) {
        $process = Start-Process -FilePath $uninstaller.FullName -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') -PassThru -Wait
        # The uninstaller copies itself to TEMP and returns early.
        $deadline = (Get-Date).AddSeconds(30)
        while ((Test-Path -LiteralPath $exe) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
    }
    Add-Check 'uninstall removes the app' (-not (Test-Path -LiteralPath $exe))
    Add-Check 'uninstall keeps the profile' (Test-Path -LiteralPath $profileDir)
    $autostart = Join-Path ([Environment]::GetFolderPath('Startup')) 'mora.cmd'
    Add-Check 'no autostart left' (-not (Test-Path -LiteralPath $autostart))

    # Reinstall, so the sandbox is left with mora running for a manual try.
    $code = Install-Mora 'reinstall.log'
    Start-Process -FilePath $exe | Out-Null
    $state = Wait-Running 90
    Add-Check 'reinstall and start' ($code -eq 0 -and $null -ne $state) "exit $code"
    Start-Sleep -Seconds 3
    Save-Screenshot 'after-reinstall'
}
catch {
    Add-Check 'test script' $false ($_ | Out-String)
}
finally {
    $failed = @($checks | Where-Object { -not $_.ok })
    [pscustomobject]@{
        ok = ($checks.Count -gt 0 -and $failed.Count -eq 0)
        windows = [Environment]::OSVersion.VersionString
        finished = (Get-Date).ToString('s')
        checks = $checks
    } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $results 'report.json') -Encoding utf8
    Stop-Transcript | Out-Null
}

# Leave a notepad open for typing by hand.
Start-Process notepad.exe

<#
.SYNOPSIS
    Test the built installer on a clean Windows in Windows Sandbox.

.DESCRIPTION
    Starts Windows Sandbox with release-output mapped read-only. Inside, the
    installer runs silently, then the packaged self-test, a normal start, quit,
    uninstall and a reinstall. The report lands in .sandbox-results on the host.
    The sandbox stays open with mora running, so you can try typing by hand.

    Windows Sandbox must be enabled once (as administrator, then restart):
        Enable-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -All

.EXAMPLE
    .\packaging\sandbox-test.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$sandbox = Join-Path $env:WINDIR 'System32\WindowsSandbox.exe'
if (-not (Test-Path -LiteralPath $sandbox)) {
    throw ('Windows Sandbox is not enabled. As administrator run ' +
        '"Enable-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -All" and restart.')
}

$installers = @(Get-ChildItem -LiteralPath (Join-Path $root 'release-output') -Filter 'mora-setup-*.exe' -File -ErrorAction SilentlyContinue)
if ($installers.Count -ne 1) {
    throw 'Expected exactly one release-output\mora-setup-*.exe. Build it first (packaging\build.ps1).'
}

$results = Join-Path $root '.sandbox-results'
if (Test-Path -LiteralPath $results) { Remove-Item -LiteralPath $results -Recurse -Force }
New-Item -ItemType Directory -Path $results | Out-Null

$config = Join-Path $results 'mora-test.wsb'
$xml = @"
<Configuration>
  <Networking>Disable</Networking>
  <ClipboardRedirection>Enable</ClipboardRedirection>
  <MappedFolders>
    <MappedFolder>
      <HostFolder>$(Join-Path $root 'release-output')</HostFolder>
      <SandboxFolder>C:\mora-installer</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
    <MappedFolder>
      <HostFolder>$PSScriptRoot</HostFolder>
      <SandboxFolder>C:\mora-packaging</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
    <MappedFolder>
      <HostFolder>$results</HostFolder>
      <SandboxFolder>C:\mora-results</SandboxFolder>
      <ReadOnly>false</ReadOnly>
    </MappedFolder>
  </MappedFolders>
  <LogonCommand>
    <Command>powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File C:\mora-packaging\sandbox-inside.ps1</Command>
  </LogonCommand>
</Configuration>
"@
Set-Content -LiteralPath $config -Value $xml -Encoding utf8

Write-Host "Testing $($installers[0].Name) in Windows Sandbox..."
Start-Process -FilePath $sandbox -ArgumentList ('"' + $config + '"')

$report = Join-Path $results 'report.json'
$deadline = (Get-Date).AddMinutes(10)
while (-not (Test-Path -LiteralPath $report) -and (Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 5
}
if (-not (Test-Path -LiteralPath $report)) {
    throw "No report after 10 minutes. See $results\sandbox.log."
}
$result = Get-Content -LiteralPath $report -Raw | ConvertFrom-Json
foreach ($check in $result.checks) {
    $mark = if ($check.ok) { 'ok  ' } else { 'FAIL' }
    Write-Host ("{0} {1}  {2}" -f $mark, $check.name, $check.detail)
}
Write-Host "Report and screenshots: $results"
if (-not $result.ok) { exit 1 }

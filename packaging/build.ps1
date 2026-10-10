<#
.SYNOPSIS
    Build the mora installer: PyInstaller bundle, self-test, Inno Setup.

.EXAMPLE
    .\packaging\build.ps1
    .\packaging\build.ps1 -BundleOnly
#>
[CmdletBinding()]
param(
    [string]$Python = '',
    [switch]$SkipTests,
    [switch]$BundleOnly
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$toolsDir = Join-Path $root '.build-venv'
$toolsPython = Join-Path $toolsDir 'Scripts\python.exe'

$versionSource = Get-Content -LiteralPath (Join-Path $root 'mora\app_version.py') -Raw
if ($versionSource -notmatch 'APP_VERSION\s*=\s*"([^"]+)"') {
    throw 'Could not read APP_VERSION from mora/app_version.py.'
}
$version = $Matches[1]

function Find-BuildPython {
    if ($Python) { return (Resolve-Path -LiteralPath $Python).Path }
    $local = Join-Path $root '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $local) { return $local }
    foreach ($name in @('python.exe', 'python3.exe')) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command) { return $command.Source }
    }
    throw 'Python 3.11 or newer is required. Pass its path with -Python.'
}

function Remove-BuildFolder([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith($root.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to delete a path outside the repository: $full"
    }
    if (Test-Path -LiteralPath $full) { Remove-Item -LiteralPath $full -Recurse -Force }
}

# An isolated environment keeps the build reproducible and independent of
# whatever else is installed in the developer's Python.
if (-not (Test-Path -LiteralPath $toolsPython)) {
    & (Find-BuildPython) -m venv $toolsDir
}
& $toolsPython -m pip install --disable-pip-version-check --quiet -e "$root[build,dev]"
if ($LASTEXITCODE -ne 0) { throw 'Could not install the build dependencies.' }

Push-Location $root
try {
    # Generate the COM wrappers in this isolated environment before Analysis.
    # The privacy guard needs UI Automation in the frozen application too.
    & $toolsPython -c "import comtypes.client; comtypes.client.GetModule('oleacc.dll'); comtypes.client.GetModule('UIAutomationCore.dll')"
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare accessibility interfaces.' }
    if (-not $SkipTests) {
        & $toolsPython tools\run_tests.py --only core app_paths packaging app_lifecycle `
            snapshot persistence snippets english_commas grammar password_privacy async_selection onboarding
        if ($LASTEXITCODE -ne 0) { throw 'Release tests failed.' }
    }

    # Build both model snapshots so the first start after installing is fast.
    Remove-BuildFolder (Join-Path $root 'mora\data\cache')
    & $toolsPython tools\performance_audit.py --engine-worker de en
    if ($LASTEXITCODE -ne 0) { throw 'Model snapshot preparation failed.' }
    Get-ChildItem -LiteralPath (Join-Path $root 'mora\data\cache') -Filter '*.json' -File |
        Remove-Item -Force

    Remove-BuildFolder (Join-Path $root 'build')
    Remove-BuildFolder (Join-Path $root 'dist')
    Remove-BuildFolder (Join-Path $root 'release-output')

    & $toolsPython -m PyInstaller --noconfirm --clean `
        --distpath (Join-Path $root 'dist') `
        --workpath (Join-Path $root 'build') `
        (Join-Path $root 'packaging\mora.spec')
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }

    $bundle = Join-Path $root 'dist\mora'
    $selfTest = Join-Path ([IO.Path]::GetTempPath()) ("mora-self-test-" + [guid]::NewGuid() + '.json')
    try {
        $process = Start-Process -FilePath (Join-Path $bundle 'mora.exe') `
            -ArgumentList @('--self-test', ('"' + $selfTest + '"')) -PassThru -Wait -WindowStyle Hidden
        if ($process.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $selfTest)) {
            throw 'The packaged application did not pass its self-test.'
        }
        $result = Get-Content -LiteralPath $selfTest -Raw | ConvertFrom-Json
        if (-not $result.ok -or $result.languages.Count -ne 2 -or $result.version -ne $version) {
            throw 'The packaged application returned an invalid self-test result.'
        }
    }
    finally {
        if (Test-Path -LiteralPath $selfTest) { Remove-Item -LiteralPath $selfTest -Force }
    }

    # The self-test writes a machine-specific index next to the snapshots.
    Get-ChildItem -LiteralPath $bundle -Recurse -File -Filter '*.json' |
        Where-Object { $_.DirectoryName -like '*\cache' } | Remove-Item -Force
    $private = @('ai-key.bin', 'settings.json', 'snippets.json', 'ui_state.json',
        'personal_de.json', 'personal_en.json', 'mora.log', 'mora-status.json', 'startup-error.log')
    if (Get-ChildItem -LiteralPath $bundle -Recurse -File | Where-Object { $_.Name -in $private }) {
        throw 'Private or machine-specific files were found in the bundle.'
    }

    if ($BundleOnly) {
        Write-Host "Portable bundle: $bundle"
        return
    }

    $iscc = @(
        (Get-Command ISCC.exe -ErrorAction SilentlyContinue | ForEach-Object Source),
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
    if (-not $iscc) { throw 'Inno Setup 6 is required for the installer (or use -BundleOnly).' }

    & $iscc "/DMyAppVersion=$version" (Join-Path $root 'packaging\mora.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Installer compilation failed.' }

    $installer = Join-Path $root "release-output\mora-setup-$version.exe"
    $hash = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath ($installer + '.sha256') -Value "$hash  $(Split-Path $installer -Leaf)" -Encoding ascii
    Write-Host "Installer: $installer"
    Write-Host "SHA-256:   $hash"
}
finally {
    Pop-Location
}

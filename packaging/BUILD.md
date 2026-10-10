# Build and validate a Windows release

Use 64-bit Windows 10/11 with Python 3.11 or newer, Tcl/Tk, and Inno Setup 6.
Put `ISCC.exe` on PATH or install Inno Setup in a standard location. The build
installs its dependencies in `.build-venv`, separate from the development venv.

```powershell
.\packaging\build.ps1
```

This runs the required release regression files, builds German and English model
snapshots, creates `dist/mora/mora.exe` with PyInstaller, runs its self-test, checks
for private files, and compiles `release-output/mora-setup-1.0.0.exe`. A SHA-256
sidecar is written next to the installer. Output folders are replaced on rebuild.

Use `-Python C:\path\to\python.exe` to choose a build Python. `-BundleOnly`
stops after the portable bundle. `-SkipTests` is intended only after a separately
recorded passing test run; it still performs the packaged self-test.

Before distributing a build:

```powershell
python tools/run_tests.py --report test-report.txt
python -m eval.benchmark --spellcheck
python tools/performance_audit.py --latency-runs 3 --skip-live-app
```

Then install on an idle desktop, run `mora.exe --self-test output.json`, launch
the app, check the welcome screen and tray, quit, and uninstall. The per-user
profile must survive uninstall. Quit any other running mora instance first:
two keyboard hooks would otherwise process the same input.

Bundled third-party notices, including the embedded Python runtime license,
are assembled by `packaging/manifest.py`. Tcl/Tk notices accompany their runtime data. The code's
MIT license does not replace the language data's CC BY / CC BY-SA notices.
Current installers are unsigned. Building does not publish or upload anything.

## Unsigned builds and Smart App Control

Release builds are not code-signed. SmartScreen asks for confirmation before
the first start, and Windows Smart App Control blocks unsigned executables
outright (Code Integrity event 3077), including the packaged self-test. On such
a machine, build and test on another Windows installation, or let GitHub
Actions do it: pushing a `v*` tag (or starting the *Build installer* workflow by
hand) runs `build.ps1` on a clean runner, including the packaged self-test, and
uploads the installer and its SHA-256 file as a workflow artifact.

## Test on a clean Windows (Windows Sandbox)

`packaging\sandbox-test.ps1` installs the built installer in Windows Sandbox,
which also works on a machine where Smart App Control blocks the build. Inside a
fresh Windows it runs a silent install, the packaged self-test, a first start,
a second launch (must reuse the running instance), quit, uninstall (app removed,
profile kept, no autostart left) and a reinstall. The report and screenshots
land in `.sandbox-results`; the sandbox stays open with mora running and
Notepad, so you can try typing by hand.

Enable Windows Sandbox once (Windows Pro/Enterprise, administrator, restart):

```powershell
Enable-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -All
```

Then, with exactly one installer in `release-output`:

```powershell
.\packaging\sandbox-test.ps1
```

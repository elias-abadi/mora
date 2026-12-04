"""Run the full test suite, one process per test file.

Why not a single ``pytest`` call:

* **Memory.** Every test file builds its own language engine (a few hundred
  MB) and keeps it for the lifetime of the process. Twenty files in one
  process exceed 10 GB.
* **Isolation.** COM apartments, Tk roots and low-level hooks are process-wide
  state. One process per file reports what the file tests, not what the file
  before it left behind.

Each file gets a fresh, empty user-data folder (``MORA_DATA_DIR``), so the
suite never reads or writes the real profile.

    python tools/run_tests.py                  everything
    python tools/run_tests.py --only core      files with "core" in the name
    python tools/run_tests.py --skip design    leave out files with "design"
    python tools/run_tests.py --report out.txt also write a report file
    python tools/run_tests.py --retries 1      rerun a failed file once (CI)
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

# Files that need an interactive desktop and are therefore not part of an
# unattended run. They are listed in the report, not silently dropped.
INTERACTIVE: dict[str, str] = {
    "test_ai_selection_e2e.py": "needs an interactive foreground window",
}

# Files that drive real windows, focus and keystrokes. They pass on a desktop
# but not on a hosted CI runner, which has no interactive session. They run
# locally and are listed as "not run on CI" in the report there.
DESKTOP_ONLY: dict[str, str] = {
    "test_e2e.py": "types real keys; the runner's US layout turns ö into ` and : into >",
    "test_input_stress.py": "sustained real keystrokes; too slow on a CI runner",
    "test_live_typing.py": "types into a real foreground window",
    "test_shell.py": "needs the Tk ribbon of an interactive session",
    "test_ui_feedback.py": "needs the Tk ribbon of an interactive session",
}
ON_CI = os.environ.get("GITHUB_ACTIONS") == "true"

COUNT = re.compile(r"(\d+) (passed|failed|skipped|error|errors|xfailed|xpassed)")


def select(only: list[str], skip: list[str]) -> list[Path]:
    files = sorted(TESTS.glob("test_*.py"))
    if only:
        files = [p for p in files if any(s.lower() in p.name.lower() for s in only)]
    if skip:
        files = [p for p in files if not any(s.lower() in p.name.lower() for s in skip)]
    return files


def run_file(path: Path, timeout: float) -> dict:
    started = time.perf_counter()
    peak = 0
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    with tempfile.TemporaryDirectory(prefix="mora-test-") as data:
        env["MORA_DATA_DIR"] = data
        proc = subprocess.Popen(
            [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider",
             str(path.relative_to(ROOT))],
            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", env=env)
        try:
            try:
                import psutil  # optional: peak memory per file
            except ImportError:
                psutil = None
            deadline = time.monotonic() + timeout
            if psutil is not None:
                handle = psutil.Process(proc.pid)
                while proc.poll() is None:
                    try:
                        peak = max(peak, handle.memory_info().rss,
                                   *(c.memory_info().rss for c in handle.children(recursive=True)))
                    except Exception:
                        pass
                    if time.monotonic() > deadline:
                        raise subprocess.TimeoutExpired(proc.args, timeout)
                    time.sleep(0.25)
            output, _ = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
            code = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            output, code = proc.communicate()[0] or "", -9

    counts = {"passed": 0, "failed": 0, "skipped": 0, "error": 0, "xfailed": 0, "xpassed": 0}
    tail = [line for line in (output or "").splitlines() if line.strip()][-6:]
    for line in reversed(tail):
        for n, kind in COUNT.findall(line):
            kind = "error" if kind.startswith("error") else kind
            if kind in counts:
                counts[kind] += int(n)
        if counts["passed"] or counts["failed"] or counts["error"]:
            break
    return {"file": path.name, "code": code, "seconds": time.perf_counter() - started,
            "peak": peak, "output": output or "", **counts}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", nargs="*", default=[], help="run files whose name contains one of these")
    ap.add_argument("--skip", nargs="*", default=[], help="skip files whose name contains one of these")
    # Per file. The slowest real file (the typing benchmark) needs about
    # seven minutes; anything beyond ten is a hang, not work.
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--report", default=None, help="also write the report to this file")
    # Shared CI runners occasionally fail a Tk or timing test that passes on a
    # desktop. A retried file is marked "flaky" in the report, never hidden.
    ap.add_argument("--retries", type=int, default=0, help="rerun a failed file up to N times")
    args = ap.parse_args()

    files = select(args.only, args.skip)
    if not files:
        print("no test file matches")
        return 2
    lines: list[str] = []
    failed: list[dict] = []
    flaky: list[str] = []
    passed = skipped = expected_failures = peak_all = 0
    started = time.perf_counter()
    for i, path in enumerate(files, 1):
        if path.name in INTERACTIVE:
            lines.append(f"  --   {path.name:<44} not run: {INTERACTIVE[path.name]}")
            print(lines[-1], flush=True)
            continue
        if ON_CI and path.name in DESKTOP_ONLY:
            lines.append(f"  --   {path.name:<44} not run on CI: {DESKTOP_ONLY[path.name]}")
            print(lines[-1], flush=True)
            continue
        r = run_file(path, args.timeout)
        attempts = 0
        while r["code"] != 0 and attempts < args.retries:
            attempts += 1
            print(f"  retry {attempts}/{args.retries}: {path.name}", flush=True)
            r = run_file(path, args.timeout)
        if attempts and r["code"] == 0:
            flaky.append(path.name)
        passed += r["passed"]
        skipped += r["skipped"]
        expected_failures += r["xfailed"]
        peak_all = max(peak_all, r["peak"])
        mark = "ok  " if r["code"] == 0 else ("FAIL" if r["code"] > 0 else "TIME")
        if r["code"] != 0:
            failed.append(r)
        mb = f'{r["peak"] / 1e6:6.0f} MB' if r["peak"] else ""
        lines.append(f'{mark} [{i:3}/{len(files)}] {r["file"]:<44} {r["passed"]:4} passed '
                     f'{r["failed"] + r["error"]:3} failed {r["skipped"]:3} skipped '
                     f'{r["seconds"]:7.1f}s  {mb}')
        print(lines[-1], flush=True)

    minutes = (time.perf_counter() - started) / 60
    summary = [
        "",
        "=" * 100,
        f"{len(files)} files, one process each - {minutes:.1f} min",
        f"{passed} tests passed, {skipped} skipped, {expected_failures} expected failures, {len(failed)} files failed",
        f"peak memory of a single file: {peak_all / 1e6:.0f} MB" if peak_all
        else "peak memory not measured (install psutil)",
    ]
    if flaky:
        summary.append(f"flaky (failed, then passed on retry): {', '.join(flaky)}")
    print("\n".join(summary))
    for r in failed:
        print(f"\n----- {r['file']} (exit code {r['code']}) -----")
        print("\n".join([line for line in r["output"].splitlines() if line.strip()][-25:]))
    if not failed:
        print("\nNo unexpected failures." if expected_failures else "\nAll green.")
    if args.report:
        Path(args.report).write_text(
            "\n".join(lines + summary) + "\n\n"
            + "\n\n".join(f"----- {r['file']} -----\n{r['output']}" for r in failed),
            encoding="utf-8")
        print(f"\nReport: {args.report}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

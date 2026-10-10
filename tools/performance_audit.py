"""Reproducible desktop performance audit for mora.

This is the native equivalent of a Lighthouse run.  It deliberately measures
the costs that matter to a local typing assistant: warm model startup, decoder
latency, UI rendering and process memory.  Every expensive measurement runs in
an isolated process so an earlier section cannot warm or inflate a later one.

Quick audit (about one minute on the reference machine):

    python tools/performance_audit.py

More reliable latency audit (three independent processes):

    python tools/performance_audit.py --latency-runs 3

Machine-readable output:

    python tools/performance_audit.py --json
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "mora" / "data"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
RESULT_PREFIX = "AUDIT_RESULT "

# Product budgets already documented in DESIGN.md runtime budgets.  UI budgets are
# regression guards based on the slower pre-optimization measurements recorded
# in README.md (settings 113 ms, calculator 48.7 ms), with room for noisy hosts.
BUDGETS = {
    "warm_start_ms": 2_000.0,
    "decoder_p50_ms": 2.0,
    "decoder_p99_ms": 10.0,
    "core_working_set_mb": 500.0,
    "live_working_set_mb": 600.0,
    "ui_settings_ms": 150.0,
    "ui_calc_ms": 100.0,
    "ui_activity_1000_ms": 20.0,
}


class ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def process_working_set_mb(pid: int | None = None) -> float | None:
    """Return a Windows process working set, or None when it is unavailable."""
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.windll.kernel32
    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    close = False
    if pid is None or pid == os.getpid():
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        handle = kernel32.GetCurrentProcess()
    else:
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000 | 0x0010, False, int(pid))
        close = True
    if not handle:
        return None
    try:
        kernel32.K32GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ProcessMemoryCounters), ctypes.c_uint32,
        ]
        if not kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        return round(counters.WorkingSetSize / 1_000_000, 3)
    finally:
        if close:
            kernel32.CloseHandle(handle)


def _extract_result(stdout: str, prefix: str) -> dict[str, Any]:
    for line in reversed(stdout.splitlines()):
        if line.startswith(prefix):
            return json.loads(line[len(prefix):])
    raise RuntimeError(f"No {prefix.strip()} line in subprocess output:\n{stdout[-2000:]}")


def _run(command: list[str], *, timeout: float = 180.0) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace",
    )
    if completed.returncode:
        detail = (completed.stdout + "\n" + completed.stderr)[-4000:]
        raise RuntimeError(f"Command failed ({completed.returncode}): {' '.join(command)}\n{detail}")
    return completed


def engine_worker(languages: list[str]) -> dict[str, Any]:
    """Worker body; called in a fresh process by measure_engine()."""
    from mora.engine.core import Engine
    from mora.settings import DEFAULTS

    values = dict(DEFAULTS)
    engines = []
    loads: dict[str, float] = {}
    started = time.perf_counter()
    for language in languages:
        one = time.perf_counter()
        engines.append(Engine(DATA, language=language, get_setting=values.get,
                              load_personal=False))
        loads[language] = round((time.perf_counter() - one) * 1000, 3)
    return {
        "languages": languages,
        "load_ms": loads,
        "total_ms": round((time.perf_counter() - started) * 1000, 3),
        "working_set_mb": process_working_set_mb(),
        "word_forms": {engine.language: len(engine.lexicon) for engine in engines},
    }


def measure_engine(languages: list[str]) -> dict[str, Any]:
    command = [sys.executable, str(Path(__file__).resolve()), "--engine-worker", *languages]
    completed = _run(command, timeout=60.0)
    return _extract_result(completed.stdout, RESULT_PREFIX)


def measure_ui() -> dict[str, Any]:
    completed = _run([sys.executable, str(ROOT / "tools" / "benchmark_ui.py"), "--json"], timeout=30.0)
    return _extract_result(completed.stdout, "BENCHMARK_RESULT ")


def measure_latency(runs: int) -> dict[str, Any]:
    from eval.latency_spread import single_run

    samples = [single_run() for _ in range(runs)]
    p50 = [float(sample["p50 ms"]) for sample in samples]
    p99 = [float(sample["p99 ms"]) for sample in samples]
    spread = [float(sample["p99 range ms"]) for sample in samples]
    return {
        "runs": runs,
        "p50_median_ms": round(statistics.median(p50), 3),
        "p99_median_ms": round(statistics.median(p99), 3),
        "p99_min_ms": round(min(p99), 3),
        "p99_max_ms": round(max(p99), 3),
        "within_run_spread_max_ms": round(max(spread), 3),
        "between_run_stdev_ms": round(statistics.stdev(p99), 3) if len(p99) > 1 else None,
        "samples": samples,
    }


def measure_live_app() -> dict[str, Any] | None:
    """Add the running app's full memory figure without making it a prerequisite."""
    from mora.app_paths import user_data_dir
    path = user_data_dir(create=False) / "mora-status.json"
    try:
        status = json.loads(path.read_text(encoding="utf-8"))
        pid = int(status["pid"])
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
    memory = process_working_set_mb(pid)
    if memory is None:
        return None
    return {
        "pid": pid,
        "working_set_mb": memory,
        "worker_p50_ms": status.get("worker_p50_ms"),
        "worker_p99_ms": status.get("worker_p99_ms"),
        "hook_callback_max_us": status.get("hook_callback_max_us"),
        "sample_keys": status.get("keys_seen"),
    }


def evaluate(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Evaluate only stable, controlled metrics against documented budgets."""
    checks = []

    def check(name: str, value: float | None, budget: float, unit: str) -> None:
        if value is None:
            return
        checks.append({
            "name": name,
            "value": round(float(value), 3),
            "budget": budget,
            "unit": unit,
            "passed": float(value) < budget,
        })

    engine = report.get("engine") or {}
    latency = report.get("latency") or {}
    ui = report.get("ui") or {}
    live = report.get("live_app") or {}
    check("warm_start", engine.get("total_ms"), BUDGETS["warm_start_ms"], "ms")
    check("core_working_set", engine.get("working_set_mb"), BUDGETS["core_working_set_mb"], "MB")
    check("decoder_p50", latency.get("p50_median_ms"), BUDGETS["decoder_p50_ms"], "ms")
    check("decoder_p99", latency.get("p99_median_ms"), BUDGETS["decoder_p99_ms"], "ms")
    check("ui_settings", ui.get("settings_median_ms"), BUDGETS["ui_settings_ms"], "ms")
    check("ui_calc", ui.get("calc_median_ms"), BUDGETS["ui_calc_ms"], "ms")
    check("ui_activity_1000", ui.get("activity_1000_frames_ms"),
          BUDGETS["ui_activity_1000_ms"], "ms")
    check("live_working_set", live.get("working_set_mb"), BUDGETS["live_working_set_mb"], "MB")
    return checks


def print_report(report: dict[str, Any]) -> None:
    print("mora desktop performance audit")
    print("=" * 30)
    engine = report["engine"]
    print(f"Warm start, {', '.join(engine['languages'])}: {engine['total_ms']:.1f} ms")
    print(f"Model process working set: {engine['working_set_mb']:.1f} MB")
    latency = report["latency"]
    print(f"Decoder ({latency['runs']} process run(s)): p50 {latency['p50_median_ms']:.3f} ms, "
          f"p99 {latency['p99_median_ms']:.3f} ms")
    if latency["between_run_stdev_ms"] is not None:
        print(f"Between-run p99 standard deviation: {latency['between_run_stdev_ms']:.3f} ms")
    ui = report.get("ui")
    if ui:
        print(f"UI: settings {ui['settings_median_ms']:.1f} ms, calculator "
              f"{ui['calc_median_ms']:.1f} ms, 1000 activity frames "
              f"{ui['activity_1000_frames_ms']:.1f} ms")
    if report.get("live_app"):
        live = report["live_app"]
        print(f"Running app: {live['working_set_mb']:.1f} MB working set "
              f"(informational worker p99 {live.get('worker_p99_ms')} ms)")
    print()
    for item in report["checks"]:
        mark = "PASS" if item["passed"] else "FAIL"
        print(f"[{mark}] {item['name']}: {item['value']} {item['unit']} "
              f"(< {item['budget']} {item['unit']})")
    print(f"\nOverall: {'PASS' if report['passed'] else 'FAIL'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run mora's native desktop performance audit")
    parser.add_argument("--latency-runs", type=int, default=1,
                        help="independent decoder latency processes (default: 1; use 3 for releases)")
    parser.add_argument("--languages", nargs="+", choices=("de", "en"), default=("de", "en"))
    parser.add_argument("--skip-ui", action="store_true", help="skip the visible Tk benchmark")
    parser.add_argument("--skip-live-app", action="store_true",
                        help="skip memory data from an already-running (possibly older) app")
    parser.add_argument("--json", action="store_true", help="emit the complete report as JSON")
    parser.add_argument("--engine-worker", nargs="+", choices=("de", "en"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.engine_worker:
        print(RESULT_PREFIX + json.dumps(engine_worker(list(args.engine_worker)), sort_keys=True))
        return 0
    if args.latency_runs < 1:
        parser.error("--latency-runs must be at least 1")

    report: dict[str, Any] = {
        "engine": measure_engine(list(args.languages)),
        "latency": measure_latency(args.latency_runs),
        "ui": None if args.skip_ui else measure_ui(),
        "live_app": None if args.skip_live_app else measure_live_app(),
    }
    report["checks"] = evaluate(report)
    report["passed"] = all(item["passed"] for item in report["checks"])
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_report(report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

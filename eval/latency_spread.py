# -*- coding: utf-8 -*-
'Measure typing-latency variation between fresh processes. Separate host noise from engine changes rather than treating a loaded-machine result as a deterministic regression.'

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.stdout.reconfigure(encoding="utf-8")

KIND = r'''
import json, sys
from pathlib import Path
sys.path.insert(0, r"{base}")
from eval import harness
from eval.system_intent import IntentSystem
r = harness.measure_d_latency(IntentSystem())
print("RESULT " + json.dumps({{k: v for k, v in r.numbers.items()}}))
'''


def single_run() -> dict:
    out = subprocess.run([sys.executable, "-c", KIND.format(base=str(BASE))],
                         capture_output=True, text=True, cwd=str(BASE))
    for line in out.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT "):])
    raise RuntimeError(out.stdout[-2000:] + out.stderr[-2000:])


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    print(f"{n} runs, each in a separate process with a fresh engine.")
    print(f"{'#':>3} {'p50':>8} {'p99':>9} {'max':>10} {'within-run range':>18}  bound 10.0")
    p99s, p50s, maxs = [], [], []
    t0 = time.perf_counter()
    for i in range(1, n + 1):
        z = single_run()
        p50s.append(z["p50 ms"]); p99s.append(z["p99 ms"]); maxs.append(z["max ms"])
        brand = "PASS" if z["p99 ms"] < 10.0 else "FAIL"
        print(f"{i:>3} {z['p50 ms']:8.3f} {z['p99 ms']:9.3f} {z['max ms']:10.3f}"
              f" {z['p99 range ms']:18.3f}  {brand}")
    print()
    print(f"  p99   range {min(p99s):.3f} to {max(p99s):.3f} ms"
          f"   Median {statistics.median(p99s):.3f}"
          f"   Mean {statistics.mean(p99s):.3f}"
          + (f"   standard deviation {statistics.stdev(p99s):.3f}" if len(p99s) > 1 else ""))
    print(f"  p50   range {min(p50s):.3f} to {max(p50s):.3f} ms"
          f"   Median {statistics.median(p50s):.3f}")
    print(f"  max   range {min(maxs):.3f} to {max(maxs):.3f} ms")
    under = sum(1 for v in p99s if v < 10.0)
    print(f"\n  Below the 10.0 ms bound: {under} of {n} runs "
          f"({100 * under / n:.0f} %)")
    print(f"  Total runtime {time.perf_counter() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

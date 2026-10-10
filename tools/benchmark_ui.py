"""Local UI cost measurement with isolated settings and no external requests.

The bundled development runtime does not always know where Tcl/Tk lives.  The
application may already have been started by an environment that supplied the
paths, while a benchmark launched from a terminal fails before measuring
anything.  Resolve Tcl/Tk libraries from the current Python runtime so the
measurement is reproducible from the same checkout.
"""
import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def configure_tcl() -> None:
    """Point tkinter at an available Tcl/Tk library without overriding callers."""
    roots = (
        Path(sys.base_prefix) / "tcl",
        Path(sys.prefix) / "tcl",
    )
    for root in roots:
        tcl = root / "tcl8.6"
        tk = root / "tk8.6"
        if (tcl / "init.tcl").is_file() and (tk / "tk.tcl").is_file():
            os.environ.setdefault("TCL_LIBRARY", str(tcl))
            os.environ.setdefault("TK_LIBRARY", str(tk))
            return


configure_tcl()

from mora.ui.control_center import ControlCenter
from mora.settings import DEFAULTS


class Benchmark(ControlCenter):
    def __init__(self, *args, json_output=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.json_output = json_output

    def _poll(self):
        result = {}
        try:
            for mode in ("settings", "calc"):
                samples = []
                for _ in range(8):
                    start = time.perf_counter()
                    self._open_mode(mode)
                    self.root.update_idletasks()
                    samples.append((time.perf_counter() - start) * 1000)
                result[f"{mode}_median_ms"] = round(statistics.median(samples[1:]), 3)
            self._show_ai_status("Working", busy=True)
            self.root.update_idletasks()
            start = time.perf_counter()
            for _ in range(1000):
                self._activity._paint()
            result["activity_1000_frames_ms"] = round((time.perf_counter() - start) * 1000, 3)
            if self.json_output:
                print("BENCHMARK_RESULT " + json.dumps(result, sort_keys=True), flush=True)
            else:
                print(f"settings: median {result['settings_median_ms']:.1f} ms", flush=True)
                print(f"calc: median {result['calc_median_ms']:.1f} ms", flush=True)
                print(f"activity 1000 frames: {result['activity_1000_frames_ms']:.1f} ms", flush=True)
        finally:
            self.root.destroy()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Measure local mora UI rendering costs")
    parser.add_argument("--json", action="store_true", help="emit one machine-readable result line")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        values = dict(DEFAULTS)
        Benchmark(values.get, lambda k, v: values.update({k: v}), lambda v: None,
                  base_dir=folder, animate=True, json_output=args.json)._run()

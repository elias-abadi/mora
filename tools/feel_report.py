"""Print how typing felt since mora started, from its status file.

    python tools/feel_report.py [path to mora-status.json]

The numbers are durations and counts only (mora/feel.py). Default path:
%LOCALAPPDATA%\\mora\\mora-status.json.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mora.feel import describe  # noqa: E402


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        Path(os.environ.get("LOCALAPPDATA", ".")) / "mora" / "mora-status.json")
    status = json.loads(path.read_text(encoding="utf-8"))
    feel = status.get("feel")
    if not feel:
        print("No feel numbers in", path, "- start a build that has mora/feel.py and type for a while.")
        return 1
    print(describe(feel))
    for key in ("worker_p50_ms", "worker_p99_ms", "hook_callback_max_us"):
        if key in status:
            print(f"{key}: {status[key]}")
    print()
    print(json.dumps({"feel": feel}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Keep every test away from the real user profile."""
import os
import tempfile

# Settings, snippets, the personal model and logs normally live in
# %LOCALAPPDATA%\mora. Tests get a throw-away folder instead.
os.environ.setdefault("MORA_DATA_DIR", tempfile.mkdtemp(prefix="mora-test-"))

import sys
from pathlib import Path

# Test modules share fixtures by importing each other (``from test_win import
# engine``); make that work regardless of the working directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))

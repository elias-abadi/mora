"""Explicit allowlist of the files shipped in a mora release build."""
from __future__ import annotations

from importlib import metadata
from pathlib import Path
import sys

# Language data read at runtime (mora/data). Build inputs such as
# technical_terms_de.txt stay in the repository.
DATA_FILES = (
    "autocorrect.txt",
    "bigrams_de.tsv", "bigrams_en.tsv",
    "compound_de.tsv", "compound_en.tsv",
    "dict_de.tsv", "dict_en.tsv",
    "lm_de.json", "lm_en.json",
    "ngram2_de.tsv", "ngram2_en.tsv",
    "ngram3_de.tsv", "ngram3_en.tsv",
    "paradigms_de.tsv", "paradigms_en.tsv",
    "phrases_de.tsv", "phrases_en.tsv",
    "preterite_de.tsv",
    "sentence_start_de.tsv", "sentence_start_en.tsv",
    "vocabulary_de.tsv", "vocabulary_en.tsv",
)

# The model snapshot fingerprint includes the source of the modules that build
# the models, so they ship as plain files next to their compiled versions.
FINGERPRINT_SOURCES = ("lexicon.py", "charmodel.py", "lm.py")

FORBIDDEN_NAMES = {
    "ai-key.bin", "settings.json", "snippets.json", "ui_state.json",
    "personal_de.json", "personal_en.json", "mora-status.json",
    "mora.log", "startup-error.log",
}

HIDDEN_IMPORTS = (
    "mora.engine.german", "mora.engine.english",
    "mora.ai.llama_dll",
    "pystray._win32",
    "PIL._tkinter_finder",
    "comtypes.client",
    "comtypes.gen.Accessibility",
    "comtypes.gen.UIAutomationClient",
)

# Third-party licences shipped alongside the binaries.
LICENSED_DISTRIBUTIONS = ("Pillow", "pystray", "comtypes", "six")


def _licence_files(distribution: str) -> list[Path]:
    dist = metadata.distribution(distribution)
    files = [Path(dist.locate_file(f)) for f in (dist.files or [])
             if any(part in f.name.upper() for part in ("LICENSE", "COPYING", "NOTICE"))]
    return [f for f in files if f.is_file()]


def collect_data(root: Path) -> list[tuple[str, str]]:
    root = Path(root).resolve()
    data_dir = root / "mora" / "data"
    missing = [name for name in DATA_FILES if not (data_dir / name).is_file()]
    if missing:
        raise FileNotFoundError("Release data missing: " + ", ".join(missing))
    data = [(str(data_dir / name), "mora/data") for name in DATA_FILES]
    data += [(str(root / "mora" / "engine" / name), "mora/engine") for name in FINGERPRINT_SOURCES]

    for language in ("de", "en"):
        snapshots = sorted((data_dir / "cache").glob(f"models_{language}-*.bin"))
        if len(snapshots) != 1:
            raise RuntimeError(
                f"Expected exactly one current {language} model snapshot, found {len(snapshots)}")
        data.append((str(snapshots[0]), "mora/data/cache"))

    # The embedded Python DLL and standard library require their own notice.
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if not python_license.is_file():
        raise FileNotFoundError("Python runtime LICENSE.txt is missing.")
    data.append((str(python_license), "licenses/Python"))

    for distribution in LICENSED_DISTRIBUTIONS:
        files = _licence_files(distribution)
        if not files:
            raise FileNotFoundError(f"Licence file missing for {distribution}")
        data += [(str(f), f"licenses/{distribution}") for f in files]
    for name in ("LICENSE", "README.md"):
        data.append((str(root / name), "."))
    data.append((str(root / "docs" / "DATA.md"), "."))
    data.append((str(data_dir / "NOTICE.md"), "mora/data"))
    data += [(str(path), "mora/data/licenses")
             for path in sorted((data_dir / "licenses").glob("*.txt"))]

    shipped = {Path(source).name.casefold() for source, _ in data}
    leaked = sorted(name for name in FORBIDDEN_NAMES if name.casefold() in shipped)
    if leaked:
        raise RuntimeError("Private or runtime files in the release manifest: " + ", ".join(leaked))
    return data

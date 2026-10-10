"""Stable resource and per-user data locations for source and packaged builds."""
from __future__ import annotations

import os
from pathlib import Path
import sys

APP_FOLDER = "mora"


def resource_dir() -> Path:
    """Read-only program files: the ``mora`` package directory.

    In a PyInstaller build the package is unpacked below ``sys._MEIPASS``;
    ``__file__`` points there as well, so one rule covers both cases.
    """
    override = os.environ.get("MORA_RESOURCE_DIR")
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parent


def data_dir() -> Path:
    """Bundled language data (word lists, n-grams, model parameters)."""
    return resource_dir() / "data"




def user_data_dir(*, create: bool = False) -> Path:
    """Persistent data for one Windows user; survives upgrades/uninstall."""
    override = os.environ.get("MORA_DATA_DIR")
    if override:
        folder = Path(override).resolve()
    else:
        root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        folder = (Path(root) if root else Path.home() / "AppData" / "Local") / APP_FOLDER
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def open_diagnostics_dir(folder: Path | None = None) -> Path:
    """Open the per-user folder that contains the log and status report."""
    target = Path(folder) if folder is not None else user_data_dir()
    target.mkdir(parents=True, exist_ok=True)
    os.startfile(str(target))
    return target


def install_dir() -> Path:
    """Directory containing the executable (or launcher in a source checkout)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return resource_dir()

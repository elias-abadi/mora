"""Small, dependency-free helpers for crash-safe application state files.

Windows can briefly deny a replace while antivirus software or an indexer has
the destination open.  The application writes several small state files from
different threads, so a fixed ``.tmp`` name is unsafe as well: two writers can
otherwise replace or remove each other's temporary file.
"""
from __future__ import annotations

import os
from pathlib import Path
import threading
import time


def _temporary_path(path: Path) -> Path:
    return path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )


def _replace_with_retry(source: Path, destination: Path, retries: int) -> None:
    for attempt in range(max(0, int(retries)) + 1):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt >= retries:
                raise
            # Sharing violations are normally shorter than a scheduler tick.
            # The increasing delay caps the exceptional path at 60 ms.
            time.sleep(0.01 * (attempt + 1))


def atomic_write_text(path: Path | str, text: str, *, encoding: str = "utf-8",
                      retries: int = 3, durable: bool = False) -> None:
    """Replace ``path`` atomically without exposing a partial text file.

    ``durable`` additionally flushes the temporary file to disk.  It is useful
    for user-authored data, but intentionally optional for frequently refreshed
    diagnostic state.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_path(destination)
    try:
        with temporary.open("w", encoding=encoding, newline="") as stream:
            stream.write(text)
            stream.flush()
            if durable:
                os.fsync(stream.fileno())
        _replace_with_retry(temporary, destination, retries)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def atomic_write_bytes(path: Path | str, data: bytes, *, retries: int = 3,
                       durable: bool = True) -> None:
    """Binary counterpart of :func:`atomic_write_text`."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_path(destination)
    try:
        with temporary.open("wb") as stream:
            stream.write(data)
            stream.flush()
            if durable:
                os.fsync(stream.fileno())
        _replace_with_retry(temporary, destination, retries)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass

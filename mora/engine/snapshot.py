"""Snapshot store: build the models once, afterwards only load them.

Why. Without snapshots, start-up took nine to eleven seconds. Profiling
showed two places, both rebuilding the same thing from the same files on
every start:

    lexicon.from_tsv   3.4 s   trie over 241,019 word forms, 401,112 nodes
    charmodel.train    1.6 s   character 5-grams over 124,251 lines

Both are pure functions of the data files - same input, same output. With
`marshal` (Python's own fast format for built-in types) the same result
costs 0.24 s and 0.08 s.

When a snapshot expires. The fingerprint covers three things:

* every source file by size and CONTENT (not modification time - every
  installation changes that, which would make a shipped snapshot useless),
* the format of this module (`FORMAT`, bumped by hand),
* the source code of the modules that build the snapshot.

The third point matters during development: whoever changes `lexicon.py`
gets a freshly built lexicon on the next start without having to think
about it. A stale snapshot is worse than none - it would be a bug nobody
sees.

No Windows code, no dependency on the rest of the application.
"""
from __future__ import annotations

import hashlib
import json
import logging
import marshal
import os
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

# Bump by hand when the CONTENT of a snapshot changes without a source change
# (for example a new constant with a different meaning).
FORMAT = 1

# marshal version 4: compact, shares equal strings. Older versions write every
# word form out repeatedly - with 241,000 forms that is the difference between
# 28 and 44 MB.
_MARSHAL_VERSION = 4

_CACHE_NAME = "cache"

# Read in chunks so that a 12 MB table is not held in memory in one piece just
# to run it through sha1.
_HASH_CHUNK = 1 << 20

# Index "size + modification time -> content fingerprint". Purely an
# optimisation: it saves a warm start from reading 78 MB.
_INDEX_NAME = "sources.json"
_INDEX_MAX = 128
_INDEX: dict[str, dict] = {}
# cache_dir: checked once, remembered for the rest of the process.
_FOLDER: dict[str, Optional[Path]] = {}


def cache_dir(base: Path) -> Optional[Path]:
    """Where snapshots go: next to the data files.

    If that folder is not writable (installed under Program Files, read-only
    folder), fall back to the temp directory. If that fails as well there is no
    snapshot and start-up takes nine seconds again - but it works.

    The write probe runs once per folder and process: fingerprint, load and save
    each ask three times per language, and creating and deleting a file every
    time would be SSD work without new information.
    """
    key = str(base)
    if key in _FOLDER:
        return _FOLDER[key]
    found = None
    for candidate in (Path(base) / _CACHE_NAME,
                      Path(tempfile.gettempdir()) / "mora-cache"):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write-probe"
            probe.write_bytes(b"")
            probe.unlink()
            found = candidate
            break
        except OSError:
            continue
    _FOLDER[key] = found
    return found


def _content_hash(path: Path) -> str:
    """The file itself, read in chunks. 78 MB cost 0.07 s this way."""
    h = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(_HASH_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _load_index(folder: Optional[Path]) -> dict:
    """The index of already read source files, once per folder.

    It is purely an optimisation: if it is missing, partial or nonsense, the
    files are simply read.
    """
    if folder is None:
        return {}
    key = str(folder)
    if key in _INDEX:
        return _INDEX[key]
    data: dict = {}
    try:
        raw_value = json.loads((folder / _INDEX_NAME).read_text(encoding="utf-8"))
        if isinstance(raw_value, dict):
            data = {k: v for k, v in raw_value.items()
                    if isinstance(k, str) and isinstance(v, str)}
    except (OSError, ValueError):
        pass
    _INDEX[key] = data
    return data


def _save_index(folder: Optional[Path], index: dict) -> None:
    if folder is None:
        return
    if len(index) > _INDEX_MAX:
        for k in list(index)[:len(index) - _INDEX_MAX]:
            del index[k]
    target = folder / _INDEX_NAME
    tmp = folder / f"{_INDEX_NAME}.new{os.getpid()}"
    try:
        tmp.write_text(json.dumps(index), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def _stamp(path: Path, index: Optional[dict] = None) -> tuple[str, bool]:
    """The fingerprint of a single file: name, size and content.

    The content, not the modification time - that is the whole point. Size and
    modification time only serve as the index key: if both match, the content
    is the same as on the last start and need not be read again.

    Returns the fingerprint and whether reading was necessary - only then is it
    worth rewriting the index.
    """
    if index is None:
        index = {}
    try:
        st = path.stat()
    except OSError:
        return f"{path.name}:-", False
    try:
        key = f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        key = f"{path}|{st.st_size}|{st.st_mtime_ns}"
    content = index.get(key)
    fresh = content is None
    if fresh:
        try:
            content = _content_hash(path)
        except OSError:
            return f"{path.name}:-", False
        index[key] = content
    return f"{path.name}:{st.st_size}:{content}", fresh


def fingerprint(sources: Iterable[Path], *, code: Iterable[Path] = (),
                extra: Any = None, base: Optional[Path] = None) -> str:
    """A short fingerprint over source files, generating code and format.

    `sources` are the data files, `code` the modules that build from them.
    `extra` takes parameters that are not in a file (thresholds, orders) -
    everything that changes the result belongs here. `base` says where the index
    of read files may live; without `base` every file is read every time.

    Why content rather than modification time: every installation resets the
    modification time, so a shipped snapshot would match on no other machine and
    every first start would rebuild the models (9 to 13 seconds). With the
    content as fingerprint a shipped snapshot survives installation - and a
    snapshot that does NOT match its data expires just as reliably.

    Cost: 78 MB of tables through sha1 once, 0.07 s. On the second start it
    costs nothing because size and modification time are then in the index.
    """
    folder = cache_dir(base) if base is not None else None
    index = _load_index(folder)
    read_ = False
    h = hashlib.sha1()
    h.update(f"format={FORMAT}\n".encode())
    for path in sources:
        part, fresh = _stamp(Path(path), index)
        read_ = read_ or fresh
        h.update(part.encode() + b"\n")
    for path in code:
        part, fresh = _stamp(Path(path), index)
        read_ = read_ or fresh
        h.update(part.encode() + b"\n")
    if extra is not None:
        h.update(repr(extra).encode())
    if read_:
        _save_index(folder, index)
    return h.hexdigest()[:16]


def load(base: Path, name: str, fp: str) -> Optional[dict]:
    'The snapshot if it matches this fingerprint - otherwise None.'
    folder = cache_dir(base)
    if folder is None:
        return None
    path = folder / f"{name}-{fp}.bin"
    try:
        # Read the whole file first, then unmarshal. `marshal.load(file)` reads in
        # small pieces and costs a multiple: 1.56 s against 0.02 s reading + 0.57 s
        # unmarshalling for 60 MB. The memory is needed anyway; the result is just as
        # large.
        data = marshal.loads(path.read_bytes())
    except (OSError, ValueError, EOFError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def save(base: Path, name: str, fp: str, blob: dict) -> bool:
    """Store a snapshot. Write it completely first, then rename - an aborted start
    must not leave half a snapshot that is loaded next time.

    Older snapshots of the same name are removed: they belong to data files that
    no longer exist, and 28 MB per version add up.
    """
    folder = cache_dir(base)
    if folder is None:
        return False
    target = folder / f"{name}-{fp}.bin"
    tmp = folder / f"{name}-{fp}.bin.new{os.getpid()}"
    try:
        folder.mkdir(parents=True, exist_ok=True)   # in case someone deleted it
        tmp.write_bytes(marshal.dumps(blob, _MARSHAL_VERSION))
        os.replace(tmp, target)
    except (OSError, ValueError) as exc:
        logging.debug("snapshot %s not written: %s", name, exc)
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    for alt in folder.glob(f"{name}-*.bin"):
        if alt != target:
            try:
                alt.unlink()
            except OSError:
                pass
    return True

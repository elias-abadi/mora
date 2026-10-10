'Model snapshots must survive installation into a different folder. Content fingerprints are authoritative; the file index is only an optimization and must not conceal changed contents with identical size and timestamps.'
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
import unittest

from mora.engine import snapshot


def _file(folder: Path, name: str, content: str) -> Path:
    p = folder / name
    p.write_text(content, encoding="utf-8")
    return p


class TestModificationTime:
    def test_new_mtime_does_not_change_fingerprint(self, tmp_path):
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        fp1 = snapshot.fingerprint([file])
        later = time.time() + 5
        os.utime(file, (later, later))
        fp2 = snapshot.fingerprint([file])
        assert fp1 == fp2

    def test_generating_source_counts_by_content(self, tmp_path):
        module = _file(tmp_path, "lexicon.py", "MIN_RATE = 100\n")
        fp1 = snapshot.fingerprint([], code=[module])
        later = time.time() + 5
        os.utime(module, (later, later))
        assert snapshot.fingerprint([], code=[module]) == fp1

    def test_copy_elsewhere_has_same_fingerprint(self, tmp_path):
        'An installed application is a copy in another folder; paths must not change its content fingerprint.'
        a = tmp_path / "quelle"
        b = tmp_path / "ziel"
        a.mkdir()
        b.mkdir()
        one = _file(a, "dict_de.tsv", "haus\t0.5\nbaum\t0.3\n")
        ambiguous = _file(b, "dict_de.tsv", "haus\t0.5\nbaum\t0.3\n")
        later = time.time() + 99
        os.utime(ambiguous, (later, later))
        assert snapshot.fingerprint([one]) == snapshot.fingerprint([ambiguous])


class TestContent:
    def test_changed_content_changes_fingerprint(self, tmp_path):
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        fp1 = snapshot.fingerprint([file])
        _file(tmp_path, "dict_de.tsv", "haus\t0.9\n")
        assert snapshot.fingerprint([file]) != fp1

    def test_same_size_and_time_but_other_content(self, tmp_path):
        'Detect changed contents even with identical file length and timestamps.'
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        st = file.stat()
        fp1 = snapshot.fingerprint([file])
        file.write_text("baum\t0.5\n", encoding="utf-8")
        os.utime(file, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert file.stat().st_size == st.st_size
        assert file.stat().st_mtime_ns == st.st_mtime_ns
        assert snapshot.fingerprint([file]) != fp1

    def test_missing_file_yields_fingerprint_without_failing(self, tmp_path):
        missing = tmp_path / "gibtsnicht.tsv"
        assert len(snapshot.fingerprint([missing])) == 16

    def test_format_and_extra_are_included(self, tmp_path):
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        a = snapshot.fingerprint([file], extra=("modelle", "de"))
        b = snapshot.fingerprint([file], extra=("modelle", "en"))
        assert a != b


class TestIndex:
    'The snapshot source index only saves redundant hashing; it must never override actual file contents.'

    def test_same_fingerprint_with_and_without_index(self, tmp_path):
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        without = snapshot.fingerprint([file])
        snapshot._INDEX.clear()
        with_value = snapshot.fingerprint([file], base=tmp_path)
        assert without == with_value
        assert (tmp_path / "cache" / "sources.json").exists()

    def test_second_call_does_not_read_the_file(self, tmp_path):
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        snapshot._INDEX.clear()
        snapshot.fingerprint([file], base=tmp_path)
        snapshot._INDEX.clear()          # new process, same directory

        read_ = []
        real = snapshot._content_hash

        def counted(p):
            read_.append(p)
            return real(p)

        snapshot._content_hash = counted
        try:
            snapshot.fingerprint([file], base=tmp_path)
        finally:
            snapshot._content_hash = real
        assert read_ == []

    def test_index_never_overrides_content(self, tmp_path):
        'A corrupt index must not be accepted as content evidence.'
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        snapshot._INDEX.clear()
        fp1 = snapshot.fingerprint([file], base=tmp_path)
        _file(tmp_path, "dict_de.tsv", "haus\t0.5\nbaum\t0.3\n")
        snapshot._INDEX.clear()
        assert snapshot.fingerprint([file], base=tmp_path) != fp1

    def test_broken_index_is_ignored(self, tmp_path):
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        expected = snapshot.fingerprint([file])
        folder = tmp_path / "cache"
        folder.mkdir(exist_ok=True)
        (folder / "sources.json").write_text("{kein json", encoding="utf-8")
        snapshot._INDEX.clear()
        assert snapshot.fingerprint([file], base=tmp_path) == expected


class TestSnapshotAcceptance:
    'Save, retimestamp and reload the snapshot through the full acceptance path.'

    def test_snapshot_survives_installation(self, tmp_path):
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        snapshot._INDEX.clear()
        fp = snapshot.fingerprint([file], base=tmp_path)
        assert snapshot.save(tmp_path, "models_de", fp, {"x": 1})

        later = time.time() + 7
        os.utime(file, (later, later))
        snapshot._INDEX.clear()
        new_fingerprint = snapshot.fingerprint([file], base=tmp_path)
        assert new_fingerprint == fp
        assert snapshot.load(tmp_path, "models_de", new_fingerprint) == {"x": 1}

    def test_stale_snapshot_is_not_loaded(self, tmp_path):
        file = _file(tmp_path, "dict_de.tsv", "haus\t0.5\n")
        snapshot._INDEX.clear()
        fp = snapshot.fingerprint([file], base=tmp_path)
        snapshot.save(tmp_path, "models_de", fp, {"x": 1})
        _file(tmp_path, "dict_de.tsv", "haus\t0.9\n")
        # Equal sizes and timestamps can defeat the on-disk index. The test writes faster than a
        # real editor, so explicitly advance the timestamp to avoid flaky detection.
        state_value = file.stat()
        os.utime(file, ns=(state_value.st_atime_ns, state_value.st_mtime_ns + 2_000_000_000))
        snapshot._INDEX.clear()
        new_fingerprint = snapshot.fingerprint([file], base=tmp_path)
        assert snapshot.load(tmp_path, "models_de", new_fingerprint) is None


def load_tests(_loader, _tests, _pattern):
    """Run the same installation checks in the dependency-free release suite."""
    suite = unittest.TestSuite()
    cases = (TestModificationTime, TestContent, TestIndex,
             TestSnapshotAcceptance)
    for case in cases:
        for name in sorted(item for item in vars(case) if item.startswith("test_")):
            def run(case=case, name=name):
                with tempfile.TemporaryDirectory() as folder:
                    getattr(case(), name)(Path(folder))

            suite.addTest(unittest.FunctionTestCase(
                run, description=f"{case.__name__}.{name}"))
    return suite

from __future__ import annotations

import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from mora.app_paths import data_dir, open_diagnostics_dir


class TestAppPaths(unittest.TestCase):
    def test_language_data_ship_inside_the_package(self):
        self.assertTrue((data_dir() / "dict_en.tsv").is_file())
        self.assertTrue((data_dir() / "dict_de.tsv").is_file())

    def test_report_action_opens_the_diagnostics_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "mora"
            with patch("mora.app_paths.os.startfile") as startfile:
                self.assertEqual(open_diagnostics_dir(target), target)
            self.assertTrue(target.is_dir())
            startfile.assert_called_once_with(str(target))


if __name__ == "__main__":
    unittest.main()

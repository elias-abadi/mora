"""The release build ships exactly the allowlisted files and keeps user data."""
from __future__ import annotations

from pathlib import Path
import runpy
import tomllib
import unittest

from mora.app_version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = runpy.run_path(str(ROOT / "packaging" / "manifest.py"))


class TestPackaging(unittest.TestCase):
    def test_every_runtime_data_file_exists(self):
        data = ROOT / "mora" / "data"
        missing = [name for name in MANIFEST["DATA_FILES"] if not (data / name).is_file()]
        self.assertEqual(missing, [])

    def test_no_private_file_is_allowlisted(self):
        allowlisted = {name.casefold() for name in MANIFEST["DATA_FILES"]}
        forbidden = {name.casefold() for name in MANIFEST["FORBIDDEN_NAMES"]}
        self.assertTrue(allowlisted.isdisjoint(forbidden))

    def test_installer_is_per_user_and_keeps_user_data(self):
        script = (ROOT / "packaging" / "mora.iss").read_text(encoding="utf-8")
        self.assertIn("PrivilegesRequired=lowest", script)
        self.assertIn("{localappdata}\\Programs\\mora", script)
        self.assertNotIn("[UninstallDelete]", script)
        self.assertIn('Parameters: "--uninstall"', script)
        self.assertIn("AppMutex=Local\\mora.SingleInstance", script)

    def test_version_is_consistent(self):
        installer = (ROOT / "packaging" / "mora.iss").read_text(encoding="utf-8")
        self.assertIn(f'#define MyAppVersion "{APP_VERSION}"', installer)
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(project["tool"]["setuptools"]["dynamic"]["version"]["attr"],
                         "mora.app_version.APP_VERSION")

    def test_build_rechecks_privacy_after_the_self_test(self):
        script = (ROOT / "packaging" / "build.ps1").read_text(encoding="utf-8")
        self.assertIn("--self-test", script)
        self.assertIn("Private or machine-specific files", script)


if __name__ == "__main__":
    unittest.main()

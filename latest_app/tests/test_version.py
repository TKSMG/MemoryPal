import json
import re
import unittest
from pathlib import Path

from memorypal.constants import APP_VERSION

ROOT = Path(__file__).resolve().parents[2]


class VersionTests(unittest.TestCase):
    def test_settings_version_matches_the_release_files(self):
        pyproject = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
        phone = json.loads((ROOT / "mobile" / "app.json").read_text(encoding="utf-8"))["expo"]["version"]
        inno = re.search(r'#define MyAppVersion "([^"]+)"', (ROOT / "installer" / "inno" / "MemoryPal.iss").read_text(encoding="utf-8")).group(1)
        self.assertEqual(APP_VERSION, pyproject)
        # A desktop-only patch (0.54.1 for a Windows fix) can run ahead of the
        # phone, whose build is already with the stores; major.minor must match.
        self.assertEqual(APP_VERSION.split(".")[:2], phone.split(".")[:2])
        self.assertGreaterEqual([int(n) for n in APP_VERSION.split(".")], [int(n) for n in phone.split(".")])
        self.assertEqual(APP_VERSION, inno)


if __name__ == "__main__":
    unittest.main()

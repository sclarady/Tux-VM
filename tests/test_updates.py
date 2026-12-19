"""Tests for the new version notice, and that a release is consistent."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tuxvm import __version__, updates  # noqa: E402


class UpdateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["XDG_DATA_HOME"] = tmp.name

    def test_versions_compare_as_numbers(self):
        self.assertGreater(updates.number("0.10.0"), updates.number("0.9.9"))

    def test_feed_is_not_trusted(self):
        self.assertEqual(updates.read_feed('{"version":"1.2.3","summary":" a\\n b "}'),
                         ("1.2.3", "a b"))
        self.assertEqual(updates.read_feed('{"version":"1.2.3","summary":7}')[1], "")
        self.assertEqual(len(updates.read_feed(json.dumps(
            {"version": "1.2.3", "summary": "x" * 999}))[1]), 200)
        for bad in ("<html>", "[]", "{}", '{"version":7}', '{"version":"1.2.3<b>"}',
                    '{"version":"1.2.3\\n"}', '{"version":"1.2"}'):
            with self.assertRaises(ValueError, msg=bad):
                updates.read_feed(bad)

    def test_once_a_day_and_off(self):
        choices = updates.load()
        self.assertTrue(updates.due(choices))
        choices["last"] = int(time.time()) - 60
        updates.save(choices)
        self.assertFalse(updates.due(updates.load()))
        choices["last"] = int(time.time()) + 10 * updates.DAY       # clock was wrong
        self.assertTrue(updates.due(choices))
        choices["check"] = False
        self.assertFalse(updates.due(choices))

    def test_release_numbers_match(self):
        self.assertEqual(updates.read_feed((ROOT / "docs/version.json").read_text())[0],
                         __version__)
        package = f"tuxvm_{__version__}_amd64.deb"
        self.assertTrue((ROOT / "docs/downloads" / package).exists())
        self.assertIn(package, (ROOT / "docs/index.html").read_text())
        self.assertIn(package, (ROOT / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()

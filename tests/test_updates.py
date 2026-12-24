"""Tests for the new version notice, and that a release is consistent."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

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
        self.assertEqual(updates.read_feed('{"tag_name":"1.2.3"}'), "1.2.3")
        self.assertEqual(updates.read_feed('{"tag_name":"v1.2.3"}'), "1.2.3")
        for bad in ("<html>", "[]", "{}", '{"tag_name":7}', '{"tag_name":"1.2.3<b>"}',
                    '{"tag_name":"1.2.3\\n"}', '{"tag_name":"1.2"}'):
            with self.assertRaises(ValueError, msg=bad):
                updates.read_feed(bad)

    def test_addresses_use_the_current_repository_name(self):
        for address in (updates.PAGE, updates.FEED):
            self.assertIn("/sclarady/tuxvm/releases/latest", address)

    def test_only_a_newer_version_is_news(self):
        for tag, news in ((__version__, None), ("0.0.1", None), ("99.0.0", "99.0.0")):
            reply = mock.MagicMock()
            reply.__enter__.return_value.read.return_value = '{"tag_name":"%s"}' % tag
            with mock.patch.object(updates.urllib.request, "urlopen", return_value=reply):
                self.assertEqual(updates.look(), news)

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
        package = f"tuxvm_{__version__}_amd64.deb"
        self.assertTrue((ROOT / "docs/downloads" / package).exists())
        self.assertIn(package, (ROOT / "docs/index.html").read_text())
        self.assertIn(package, (ROOT / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()

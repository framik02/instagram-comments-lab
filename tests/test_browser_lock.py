import tempfile
import unittest
from pathlib import Path

from ig_comments.browser import busy


class BrowserLockTests(unittest.TestCase):
    def test_free_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(busy(Path(tmp)))
            (Path(tmp) / "parent.lock").write_text("")
            self.assertFalse(busy(Path(tmp)), "Un lock apribile significa profilo libero")

    def test_unopenable_lock(self):
        # A held lock refuses the open; a directory reproduces that refusal portably.
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "parent.lock").mkdir()
            self.assertTrue(busy(Path(tmp)))

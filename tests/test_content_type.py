import unittest

from ig_comments.pagination import jsonish


class ContentTypeTests(unittest.TestCase):
    def test_instagram_answers_javascript(self):
        # Observed on 16 September 2026: the paginated comment pages arrive as text/javascript.
        self.assertTrue(jsonish("text/javascript; charset=utf-8"))
        self.assertTrue(jsonish("application/json"))
        self.assertTrue(jsonish("application/x-javascript"))

    def test_other_types_stay_out(self):
        for value in ("text/html", "image/jpeg", "", None, "text/plain"):
            self.assertFalse(jsonish(value))

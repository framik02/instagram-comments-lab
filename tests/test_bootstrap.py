import unittest

from ig_comments.normalize import normalize

CODE, MEDIA = "DdWv8x6oqaZ", "3987585405034866329"

# Shape observed on 16 September 2026: the connection names no media, so the page URL attributes it.
CONNECTION = {
    "edges": [
        {"node": {"pk": "18001", "text": "primo", "created_at": 1789577400,
                  "comment_like_count": 3, "child_comment_count": 1, "parent_comment_id": None,
                  "user": {"pk": "77", "username": "tizio"}}},
        {"node": {"pk": "18002", "text": "secondo", "created_at": 1789577500,
                  "comment_like_count": 0, "child_comment_count": 0,
                  "user": {"pk": "78", "username": "caio"}}},
    ],
    "page_info": {"end_cursor": "CURSORE", "has_next_page": True,
                  "start_cursor": None, "has_previous_page": False},
}
RESULT = {"__bbox": {"result": {"data": {"xdt_api__v1__media__media_id__comments__connection": CONNECTION}}}}
PAGE = {"require": [[[RESULT]]]}


class BootstrapTests(unittest.TestCase):
    def test_page_bootstrap_read_when_url_vouches(self):
        rows, cursors, _ = normalize(PAGE, CODE, MEDIA, trusted_page=True)
        self.assertEqual(sorted(r.comment_id for r in rows), ["18001", "18002"])
        first = next(r for r in rows if r.comment_id == "18001")
        self.assertEqual((first.username, first.like_count, first.reply_count), ("tizio", 3, 1))
        self.assertEqual(first.post_id, CODE)
        self.assertEqual(first.media_id, MEDIA)
        self.assertTrue(first.timestamp.startswith("2026-09-16"))
        self.assertEqual(cursors[0]["value"], "CURSORE")
        self.assertTrue(cursors[0]["has_next_page"])

    def test_ignored_without_the_page_vouching(self):
        # Off the post URL there is nothing tying these comments to this media.
        self.assertEqual(normalize(PAGE, CODE, MEDIA)[0], [])

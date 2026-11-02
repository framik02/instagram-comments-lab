"""Parser Facebook su payload sintetici con la forma osservata il 5-6 ottobre 2026."""
import base64
import json
import unittest

from ig_comments import facebook as fb


def enc(text):
    return base64.b64encode(text.encode()).decode()


def comment(post, cid, depth=0, parent=None, replies=0, text="ciao"):
    node = {"__typename": "Comment", "id": enc(f"comment:{post}_{cid}"), "legacy_fbid": cid,
            "depth": depth, "created_time": 1791018448, "body": {"text": text},
            "author": {"__typename": "User", "id": "42", "name": "Autore Prova"},
            "feedback": {"id": enc(f"feedback:{post}_{cid}"), "reactors": {"count_reduced": "3"},
                         "replies_fields": {"total_count": replies},
                         "expansion_info": {"expansion_token": "tok" + cid}}}
    if parent:
        node["comment_direct_parent"] = {"id": enc(f"comment:{post}_{parent}")}
    return node


def top_page(post, nodes, has_next, cursor="c1"):
    return {"data": {"node": {"comment_rendering_instance_for_feed_location": {"comments": {
        "edges": [{"node": n} for n in nodes],
        "page_info": {"end_cursor": cursor, "has_next_page": has_next}}}}}}


def replies_page(nodes, has_next):
    return {"data": {"node": {"__typename": "Feedback", "replies_connection": {
        "edges": [{"node": n} for n in nodes],
        "page_info": {"end_cursor": "r1", "has_next_page": has_next}}}}}


class FacebookParser(unittest.TestCase):
    def test_top_level_rows_and_cursor(self):
        objs = [top_page("100", [comment("100", "1", replies=2), comment("100", "2")], True)]
        rows, expand, dropped = fb.comments(objs, "100")
        self.assertEqual(sorted(r.comment_id for r in rows), ["1", "2"])
        self.assertEqual(dropped, 0)
        self.assertEqual(rows[0].username, "Autore Prova")
        self.assertEqual(rows[0].like_count, 3)
        self.assertIsNone(rows[0].parent_comment_id)
        self.assertEqual(list(expand), ["1"])
        self.assertEqual(expand["1"]["token"], "tok1")
        self.assertEqual(fb.top_page_info(objs)["has_next_page"], True)

    def test_other_post_is_dropped(self):
        objs = [top_page("100", [comment("100", "1"), comment("999", "5")], False)]
        rows, _, dropped = fb.comments(objs, "100")
        self.assertEqual([r.comment_id for r in rows], ["1"])
        self.assertEqual(dropped, 1)

    def test_replies_link_parent(self):
        objs = [replies_page([comment("100", "7", depth=1, parent="1", replies=1)], False)]
        rows, expand, _ = fb.comments(objs, "100")
        self.assertEqual(rows[0].parent_comment_id, "1")
        self.assertEqual(expand["7"]["depth"], 1)
        self.assertEqual(fb.replies_page_info(objs)["has_next_page"], False)

    def test_lines_and_prefix(self):
        text = "for (;;);" + json.dumps({"a": 1}) + "\n" + json.dumps({"b": 2}) + "\nnon json"
        self.assertEqual(fb.lines_of(text), [{"a": 1}, {"b": 2}])

    def test_feed_posts_and_stories(self):
        fid = enc("feedback:555")
        block = ('{"comment_rendering_instance":{"comments":{"total_count":34}},'
                 '"cross_universe_feedback_info":{"aggregated_comment_count":null},"id":"' + fid + '"}')
        self.assertEqual(fb.feed_posts(block), {"555": 34})
        story = {"__typename": "Story", "post_id": "555", "creation_time": 1790000000,
                 "attached_story": {"creation_time": 1500000000},
                 "message": {"text": "testo"}, "feedback": json.loads(block)}
        out = fb.stories([{"data": story}])
        self.assertEqual(out["555"]["created"], 1790000000)
        self.assertEqual(out["555"]["comments"], 34)
        self.assertEqual(out["555"]["text"], "testo")

    def test_with_variables_changes_only_named(self):
        seed = {"fields": {"doc_id": "1", "variables": json.dumps({"id": "x", "repliesAfterCursor": None})}}
        fields = fb.with_variables(seed, repliesAfterCursor="r2")
        self.assertEqual(json.loads(fields["variables"]), {"id": "x", "repliesAfterCursor": "r2"})
        self.assertEqual(fields["doc_id"], "1")


if __name__ == "__main__":
    unittest.main()

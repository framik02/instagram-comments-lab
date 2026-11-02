import json
import unittest
from urllib.parse import parse_qsl

from ig_comments.graph import body_with_cursor, page_state

SEED = {"url": "https://www.instagram.com/api/graphql",
        "fields": {"doc_id": "28169471862682868", "fb_api_req_friendly_name": "PolarisPostCommentsPaginationQuery",
                   "variables": json.dumps({"after": "VECCHIO", "before": None, "first": 10, "last": None,
                                            "media_id": "3987585405034866329", "sort_order": "popular"})},
        "headers": {"x-csrftoken": "t"}}


class GraphTests(unittest.TestCase):
    def test_only_the_cursor_changes(self):
        fields = dict(parse_qsl(body_with_cursor(SEED, "NUOVO")))
        self.assertEqual(fields["doc_id"], "28169471862682868")
        variables = json.loads(fields["variables"])
        self.assertEqual(variables["after"], "NUOVO")
        self.assertEqual(variables["first"], 10)
        self.assertEqual(variables["media_id"], "3987585405034866329")
        self.assertEqual(variables["sort_order"], "popular")
        self.assertIsNone(variables["before"])

    def test_exhausted_page_stops_the_replay(self):
        state = page_state([{"kind": "xdt_api__v1__media__media_id__comments__connection",
                             "value": "X", "has_next_page": False}])
        self.assertTrue(state["exhausted"])

    def test_other_connections_are_not_comment_cursors(self):
        self.assertIsNone(page_state([{"kind": "edge_felix_video_timeline", "value": "X", "has_next_page": True}]))
        self.assertIsNone(page_state([]))

import unittest

from ig_comments.shapes import connections


class ShapeTests(unittest.TestCase):
    def test_marks_the_connection_that_carries_comments(self):
        payload = {"data": {"xdt_api__v1__media__comments": {
            "edges": [{"node": {"pk": "1", "text": "ciao"}}], "page_info": {"end_cursor": "x"}}}}
        self.assertEqual(connections(payload), ["xdt_api__v1__media__comments[connection:comments]"])

    def test_separates_plain_connections_and_plain_lists(self):
        payload = {"feed": {"edges": []}, "items": [{"id": "2", "text": "ciao"}]}
        self.assertEqual(connections(payload), ["feed[connection]", "items[comments]"])

    def test_records_names_only(self):
        payload = {"comments": [{"pk": "1", "text": "segreto"}]}
        self.assertNotIn("segreto", " ".join(connections(payload)))

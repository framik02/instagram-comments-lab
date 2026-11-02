import unittest
from ig_comments.discovery import username, extract_posts, choose_latest, DiscoveryError


def post(code, stamp, owner="esperia_italia"):
    return {"code": code, "taken_at": stamp, "user": {"username": owner}}


class DiscoveryTests(unittest.TestCase):
    def test_username(self):
        self.assertEqual(username(r"@Esperia\_italia"), "esperia_italia")
        for bad in ("x/y", "https://instagram.com", "", "a?b"):
            with self.assertRaises(ValueError): username(bad)

    def test_pinned_order_not_latest(self):
        p = {"data": {"user": {"username": "esperia_italia", "is_private": False,
              "edge_owner_to_timeline_media": {"edges": [{"node": post("B", 100)}, {"node": post("C", 300)}, {"node": post("D", 200)}]}}}}
        rows, public = extract_posts(p, "esperia_italia")
        self.assertTrue(public)
        self.assertEqual(choose_latest(rows)["shortcode"], "C")

    def test_modern_connection_and_wrong_owner(self):
        p = {"data": {"xdt_api__v1__feed__user_timeline_graphql_connection": {"edges": [{"node": post("B", 100)}, {"node": post("C", 500, "other")}]}}}
        rows, _ = extract_posts(p, "esperia_italia")
        self.assertEqual([r["shortcode"] for r in rows], ["B"])

    def test_private(self):
        self.assertFalse(extract_posts({"user": {"username": "esperia_italia", "is_private": True}}, "esperia_italia")[1])

    def test_recommendations_stories_and_missing_date_ignored(self):
        self.assertEqual(extract_posts({"recommended": post("B", 999)}, "esperia_italia")[0], [])
        with self.assertRaises(DiscoveryError): choose_latest([])

    def test_inherited_owner_classic_graphql(self):
        p = {"user": {"username": "esperia_italia", "is_private": False,
                      "edge_owner_to_timeline_media": {"edges": [{"node": {"shortcode": "B", "taken_at_timestamp": 100}}]}}}
        self.assertEqual(extract_posts(p, "esperia_italia")[0][0]["shortcode"], "B")

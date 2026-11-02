import unittest

from ig_comments.facts import from_meta, header_counts, media_facts, profile_facts

META = ('179K Followers, 272 Following, 1,562 Posts - Esperia (@esperia_italia) on Instagram: '
        '"Il tuo nuovo media di riferimento.\nDifendere la civilta."')


class FactsTests(unittest.TestCase):
    def test_counts_prefer_the_exact_title(self):
        counts = header_counts("esperia_italia\nEsperia\n1,562 posts\n180K followers\n257 following", ["180,238"])
        self.assertEqual(counts["posts"], 1562)
        self.assertEqual(counts["following"], 257)
        self.assertEqual(counts["followers_exact"], 180238)

    def test_unrelated_title_is_not_taken_as_followers(self):
        counts = header_counts("12 posts\n900 followers\n30 following", ["4,000,000"])
        self.assertNotIn("followers_exact", counts)

    def test_meta_only_for_the_handle_asked(self):
        self.assertEqual(from_meta(META, "esperia_italia")["full_name"], "Esperia")
        self.assertIn("Difendere", from_meta(META, "esperia_italia")["biography"])
        self.assertEqual(from_meta(META, "altro_profilo"), {})

    def test_viewer_profile_is_not_the_visited_one(self):
        # The page bootstrap carries the logged in viewer's own card: it must not be harvested.
        viewer = {"username": "qualcun_altro", "biography": "io", "full_name": "Io"}
        self.assertIsNone(profile_facts(viewer, "esperia_italia"))

    def test_media_facts_need_our_shortcode(self):
        node = {"code": "DdWv8x6oqaZ", "pk": "3987585405034866329", "id": "3987585405034866329_33187",
                "caption": {"text": "didascalia", "created_at": 1789577338}, "comment_count": 291,
                "like_count": 1687, "taken_at": 1789577338, "user": {"username": "esperia_italia"}}
        facts = media_facts({"items": [node]}, "DdWv8x6oqaZ")
        self.assertEqual((facts["comment_count"], facts["like_count"], facts["caption"]), (291, 1687, "didascalia"))
        self.assertIsNone(media_facts({"items": [node]}, "AltroCodice1"))


class CrosspostTests(unittest.TestCase):
    def test_facebook_share_is_not_reachable_here(self):
        from ig_comments.facts import instagram_comment_count
        # Observed 17 September 2026: comment_count sums Instagram and the Facebook copy.
        self.assertEqual(instagram_comment_count({"comment_count": 523, "fb_comment_count": 456}), 67)
        self.assertEqual(instagram_comment_count({"comment_count": 307, "fb_comment_count": 93}), 214)

    def test_without_the_facebook_field_reachability_is_unknown(self):
        from ig_comments.facts import instagram_comment_count
        self.assertIsNone(instagram_comment_count({"comment_count": 100, "fb_comment_count": None}))
        self.assertIsNone(instagram_comment_count({"fb_comment_count": 5}))
        self.assertIsNone(instagram_comment_count(None))

    def test_never_negative(self):
        from ig_comments.facts import instagram_comment_count
        self.assertIsNone(instagram_comment_count({"comment_count": 10, "fb_comment_count": 40}))

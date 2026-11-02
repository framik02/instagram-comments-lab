import unittest

from ig_comments.attribution import embedded_comments

MEDIA = "3925952229316040792"
OTHER = "3983944382746749964"
PAYLOAD = {"__bbox": {"result": {"data": {"xdt_api__v1__media__media_id__comments__connection": {"edges": []}}}}}
CONTAINER_KEY = "adp_PolarisPostCommentsContainerQueryRelayPreloader_6aabb498"
CHILD_KEY = "adp_PolarisPostChildCommentsQueryRelayPreloader_11ff00"


def prefetch(key, payload=PAYLOAD):
    return ["RelayPrefetchedStreamCache", "next", [], [key, payload]]


def subject(media):
    return {"code": "DZ7yMCBiRhY", "pk": media, "comment_count": 588, "caption": {"text": "x"}}


class FallbackTests(unittest.TestCase):
    def test_binding_wins_when_present(self):
        page = [{"queryName": "PolarisPostCommentsContainerQuery", "preloaderID": CONTAINER_KEY,
                 "variables": {"media_id": MEDIA}}, prefetch(CONTAINER_KEY), subject(MEDIA)]
        self.assertEqual([key for key, _ in embedded_comments(page, MEDIA)], [CONTAINER_KEY])

    def test_binding_to_another_media_is_refused(self):
        page = [{"queryName": "PolarisPostCommentsContainerQuery", "preloaderID": CONTAINER_KEY,
                 "variables": {"media_id": OTHER}}, prefetch(CONTAINER_KEY), subject(MEDIA)]
        self.assertEqual(list(embedded_comments(page, MEDIA)), [])

    def test_single_container_on_our_page_is_read_without_binding(self):
        # Observed 17 September 2026: some pages ship no queryName metadata at all.
        page = [prefetch(CONTAINER_KEY), subject(MEDIA)]
        self.assertEqual([key for key, _ in embedded_comments(page, MEDIA)], [CONTAINER_KEY])

    def test_two_containers_stay_ambiguous(self):
        page = [prefetch(CONTAINER_KEY), prefetch(CONTAINER_KEY + "_b"), subject(MEDIA)]
        self.assertEqual(list(embedded_comments(page, MEDIA)), [])

    def test_page_about_another_post_is_refused(self):
        page = [prefetch(CONTAINER_KEY), subject(OTHER)]
        self.assertEqual(list(embedded_comments(page, MEDIA)), [])

    def test_child_prefetch_alone_is_not_a_container(self):
        page = [prefetch(CHILD_KEY), subject(MEDIA)]
        self.assertEqual(list(embedded_comments(page, MEDIA)), [])

    def test_bindings_for_other_queries_do_not_block_the_fallback(self):
        # A page binds its timeline prefetch and not the comments one: the fallback still applies.
        page = [{"queryName": "PolarisPostCommentsContainerQuery", "preloaderID": "adp_Other",
                 "variables": {"media_id": OTHER}},
                prefetch("adp_Other"), prefetch(CONTAINER_KEY), subject(MEDIA)]
        self.assertEqual([key for key, _ in embedded_comments(page, MEDIA)], [CONTAINER_KEY])


class MediaIdFormTests(unittest.TestCase):
    def test_the_suffixed_form_names_the_same_post(self):
        # Observed 17 September 2026: bindings carry <media>_<owner>, requests carry the bare id.
        page = [{"queryName": "PolarisPostCommentsContainerQuery", "preloaderID": CONTAINER_KEY,
                 "variables": {"media_id": f"{MEDIA}_3273609739"}},
                prefetch(CONTAINER_KEY), subject(MEDIA)]
        self.assertEqual([key for key, _ in embedded_comments(page, MEDIA)], [CONTAINER_KEY])

    def test_another_post_with_the_same_owner_is_still_refused(self):
        page = [{"queryName": "PolarisPostCommentsContainerQuery", "preloaderID": CONTAINER_KEY,
                 "variables": {"media_id": f"{OTHER}_3273609739"}},
                prefetch(CONTAINER_KEY), subject(MEDIA)]
        self.assertEqual(list(embedded_comments(page, MEDIA)), [])

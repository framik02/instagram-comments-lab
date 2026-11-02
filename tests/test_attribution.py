import json
from types import SimpleNamespace
from urllib.parse import urlencode
import unittest
from ig_comments.attribution import embedded_comments,request_matches


def preloader(key,media):
    return {'preloaderID':key,'queryName':'PolarisPostCommentsContainerQuery','variables':{'media_id':media}}

class AttributionTests(unittest.TestCase):
    def test_streamed_next_method_with_verified_preloader(self):
        response=['RelayPrefetchedStreamCache','next',[],['a',{'data':'verified'}]]
        self.assertEqual(list(embedded_comments([preloader('a','1'),response],'1')),[('a',{'data':'verified'})])

    def test_cross_post_bootstrap_is_excluded(self):
        blobs=[{'expectedPreloaders':[preloader('a','1'),preloader('b','2')]},
            {'require':[['RelayPrefetchedStreamCache','add',[],['a',{'data':'correct'}]],
                        ['RelayPrefetchedStreamCache','add',[],['b',{'data':'other post'}]]]}]
        self.assertEqual(list(embedded_comments(blobs,'1')),[('a',{'data':'correct'})])

    def test_missing_or_conflicting_binding_is_not_trusted(self):
        response=['RelayPrefetchedStreamCache','add',[],['a',{'data':'unknown'}]]
        self.assertEqual(list(embedded_comments([response],'1')),[])
        self.assertEqual(list(embedded_comments([preloader('a','1'),preloader('a','2'),response],'1')),[])

    def test_only_observed_comment_query_for_selected_media_is_trusted(self):
        req=SimpleNamespace(url='https://www.instagram.com/api/graphql',method='POST',post_data=urlencode({
            'fb_api_req_friendly_name':'PolarisPostCommentsContainerQuery','variables':json.dumps({'media_id':'1'})}))
        self.assertTrue(request_matches(req,'1'))
        self.assertFalse(request_matches(req,'2'))
        req.url='https://other.example/api/graphql'
        self.assertFalse(request_matches(req,'1'))

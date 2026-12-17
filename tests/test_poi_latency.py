import unittest
from unittest.mock import patch
import httpx
from services.amap_client import AmapClient


class POIBudgetTests(unittest.TestCase):
    def test_weather_reuses_poi_district_and_does_not_need_a_second_location_lookup(self):
        client = AmapClient(api_key='test')
        with patch('services.amap_client.httpx.get') as get:
            get.return_value.json.return_value = {'lives': [{'weather': '阴', 'temperature': '0'}]}
            weather = client.get_weather_by_coord('113.9,22.5', adcode='440305', timeout=3)
        self.assertEqual(weather, '阴，0℃')
        get.assert_called_once()
        self.assertEqual(get.call_args.kwargs['params']['city'], '440305')
        self.assertLessEqual(get.call_args.kwargs['timeout'], 3)

    def test_missing_district_never_uses_an_unrelated_city_for_weather(self):
        client = AmapClient(api_key='test')
        with patch('services.amap_client.httpx.get') as get:
            get.return_value.json.return_value = {'regeocode': {'addressComponent': {'adcode': []}}}
            self.assertEqual(client.get_weather_by_coord('113.9,22.5'), '未知')
        get.assert_called_once()

    def test_successful_place_lookup_is_reused_for_clarification(self):
        client = AmapClient(api_key='test')
        def respond(*args, **kwargs):
            return httpx.Response(200, request=httpx.Request('GET', 'https://example.test'),
                                  json={'status':'1','pois':[{'id':'p','name':'深圳湾公园','location':'113.9,22.5','type':'风景名胜'}]})
        with patch('services.amap_client.httpx.get', side_effect=respond) as get:
            first = client.search_around_poi_candidates('113.9,22.5','深圳湾公园')
            initial_calls = get.call_count
            second = client.search_around_poi_candidates('113.9,22.5','深圳湾公园')
        self.assertEqual(first,second)
        self.assertTrue(first)
        self.assertEqual(get.call_count, initial_calls)
        self.assertLessEqual(initial_calls,2)

    def test_empty_alias_search_has_bounded_call_budget(self):
        client = AmapClient(api_key='test')
        with patch('services.amap_client.httpx.get') as get:
            get.return_value.json.return_value = {'status':'1','pois':[]}
            client.search_around_poi_candidates('113.9,22.5','公共厕所')
        self.assertLessEqual(get.call_count,2)

    def test_failed_gps_conversion_is_not_labelled_amap(self):
        client = AmapClient(api_key='test')
        with patch('services.amap_client.httpx.get') as get:
            get.return_value.json.return_value={'status':'0','info':'failed'}
            with self.assertRaises(RuntimeError):
                client.convert_coord_from_gps('113.9,22.5')

    def test_named_place_search_never_returns_unrelated_fuzzy_matches(self):
        client=AmapClient(api_key='test')
        result=client._filter_candidates_by_keyword([
            {'name':'深圳湾科技生态园地下停车场','address':'深圳湾科技生态园'},
            {'name':'深圳野生动物园','address':'西丽'},
        ],'深圳湾公园')
        self.assertEqual(result,[])

    def test_specific_place_uses_relevance_before_distance(self):
        from unittest.mock import Mock
        from pipelines.personalized_planner import PersonalizedPlanner
        from pipelines.agent_core import PDRAgentCore
        maps=Mock()
        maps.search_around_poi_candidates.return_value=[{'name':'深圳湾公园','location':'113.9,22.5'}]
        planner=PersonalizedPlanner(PDRAgentCore(amap_client=maps))
        planner.origin='113.8,22.6'
        planner._resolve_place('深圳湾公园','destination',{},'')
        self.assertEqual(maps.search_around_poi_candidates.call_args.args[2],'weight')

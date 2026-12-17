import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from main import app
from api import route_api
from services.amap_client import AmapClient
from services.user_profile import UserProfileService


class Core:
    def __init__(self):
        self.calls = []

    def execute_dag_engine(self, query, gps, selections=None, options=None, event_callback=None):
        self.calls.append((query, gps, selections, options))
        if event_callback:
            event_callback({'stage': 'validation', 'message': '正在检查候选路线'})
        return {'status': 'success', 'distance_km': 3, 'eta_minutes': 12,
                'traffic_lights': None, 'destination_name': '公园', 'steps': [],
                'validation': {'passed': True, 'issues': []}}


class FastAPITests(unittest.TestCase):
    def setUp(self):
        self.core = Core()
        self.client = TestClient(app)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profiles = UserProfileService(Path(temp.name) / 'profiles.json')
        profiles_patch = patch.object(route_api, 'user_profile_service', self.profiles)
        profiles_patch.start()
        self.addCleanup(profiles_patch.stop)
        self.patcher = patch.object(route_api, 'agent_core', self.core)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_structured_request_needs_no_extra_map_or_model_calls(self):
        response = self.client.post('/api/route/quick', json={
            'query': '', 'current_gps': '113.9,22.5', 'destination': '公园',
            'waypoints': ['医院', '餐厅'], 'preference': 'min_traffic_lights'})
        self.assertEqual(response.status_code, 200)
        report = response.json()
        self.assertEqual(report['status'], 'success')
        self.assertIsNone(report['traffic_lights'])
        self.assertNotIn('0个红绿灯', report.get('narration', ''))
        self.assertEqual(self.core.calls[0][3]['waypoints'], ['医院', '餐厅'])

    def test_stream_delivers_real_stage_and_final_result(self):
        response = self.client.post('/api/route/quick/stream', json={
            'query': '去公园', 'current_gps': '113.9,22.5'})
        self.assertEqual(response.status_code, 200)
        events = [json.loads(line) for line in response.text.splitlines() if line]
        self.assertTrue(any(e['type'] == 'stage' and e.get('stage') == 'validation' for e in events))
        self.assertEqual(events[-1]['type'], 'result')
        self.assertEqual(events[-1]['report']['status'], 'success')

    def test_automatic_advice_uses_the_destination_and_identifies_affected_roads(self):
        self.core.amap_client = Mock()
        self.core.amap_client.get_weather_by_coord.return_value = '小雨，24℃'
        self.core.execute_dag_engine = lambda *a, **kw: {
            'status': 'success', 'distance_km': 8, 'destination': '114,23', 'destination_name': '青山森林公园',
            'pois': [{'role': 'destination', 'adcode': '440305'}],
            'road_status': '路段拥堵', 'slow_roads': [{'road': '滨海大道', 'status': '拥堵'}],
        }
        response = self.client.post('/api/route/quick/stream', json={'query': '我想去徒步', 'current_gps': '113,22'})
        report = json.loads(response.text.splitlines()[-1])['report']
        self.core.amap_client.get_weather_by_coord.assert_called_once_with('114,23', adcode='440305', timeout=3.0)
        self.assertIn('小雨', report['narration'])
        self.assertIn('拥堵', report['narration'])
        tips = ''.join(card['content'] for card in report['suggestions'])
        for phrase in ('带伞', '滨海大道', '不含徒步'):
            self.assertIn(phrase, tips)

    def test_unavailable_weather_keeps_the_route_and_does_not_claim_clear_traffic(self):
        self.core.amap_client = Mock()
        self.core.amap_client.get_weather_by_coord.side_effect = TimeoutError()
        self.core.execute_dag_engine = lambda *a, **kw: {
            'status': 'success', 'distance_km': 8, 'destination': '114,23', 'road_status': '路况未知'}
        report = self.client.post('/api/route/quick', json={'query': '去公园', 'current_gps': '113,22'}).json()
        self.assertEqual(report['status'], 'success')
        self.assertIn('暂未查到', report['narration'])
        self.assertNotIn('畅通', report['narration'])
        self.assertFalse(any(card['type'] == 'weather' for card in report['suggestions']))

    def test_weather_already_queried_is_not_fetched_again(self):
        self.core.amap_client = Mock()
        self.core.execute_dag_engine = lambda *a, **kw: {
            'status': 'success', 'distance_km': 8, 'destination': '114,23', 'weather': '大雾'}
        report = self.client.post('/api/route/quick', json={'query': '去公园', 'current_gps': '113,22'}).json()
        self.core.amap_client.get_weather_by_coord.assert_not_called()
        self.assertIn('能见度', report['suggestions'][0]['content'])
        self.assertNotIn('带伞', report['suggestions'][0]['content'])

    def test_invalid_coordinates_do_not_reach_core(self):
        response = self.client.post('/api/route/quick', json={
            'query': '去公园', 'current_gps': 'garbage'})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.core.calls, [])

    def test_origin_search_returns_identifiable_places_and_skips_bad_coordinates(self):
        self.core.amap_client = AmapClient(api_key="offline-test")
        with patch("services.amap_client.httpx.get") as get:
            get.return_value.json.return_value = {"status": "1", "pois": [
                {"name": "大学", "cityname": "广州市", "adname": "番禺区", "location": "113.30,23.1"},
                {"name": "重复地点", "location": "113.3,23.10"},
                {"name": "缺失坐标", "location": []},
                {"name": "大学", "cityname": "深圳市", "address": [], "location": "114,22"},
            ]}
            response = self.client.post("/api/route/origin-search", json={"keyword": " 大学 "})
            self.assertEqual(get.call_args.kwargs["params"]["keywords"], "大学")
        self.assertEqual(response.json()["candidates"], [
            {"name": "大学", "address": "广州市番禺区", "location": "113.3,23.1"},
            {"name": "大学", "address": "深圳市", "location": "114,22"},
        ])
        self.assertEqual(self.core.calls, [])

    def test_map_preview_serves_the_basemap_without_exposing_the_provider_key(self):
        self.core.amap_client = AmapClient(api_key="offline-test")
        url = "/api/route/map-preview"
        png = b"\x89PNG\r\n\x1a\n" + b"map image"
        with patch("services.amap_client.httpx.get") as get:
            self.assertEqual(self.client.get(url, params={"location": "181,22"}).status_code, 422)
            get.assert_not_called()
            get.return_value.content = png
            response = self.client.get(url, params={"location": "114.03,22.61"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "image/png")
            self.assertEqual(response.content, png)
            self.assertEqual(get.call_args.kwargs["params"]["location"], "114.03,22.61")
            get.return_value.content = b'{"info":"private provider detail"}'
            response = self.client.get(url, params={"location": "114.03,22.61"})
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("private provider detail", response.text)

    def test_street_number_precedes_nearby_businesses(self):
        self.core.amap_client = AmapClient(api_key="offline-test")
        with patch("services.amap_client.httpx.get") as get:
            get.return_value.json.side_effect = [
                {"status": "1", "pois": [{"name": "超市", "location": "114,22"}]},
                {"status": "1", "geocodes": [
                    {"formatted_address": "广州市", "level": "市", "location": "113,23"},
                    {"formatted_address": "广州市中山路1号", "level": "门牌号", "location": "113.4,23.1"},
                ]},
            ]
            results = self.client.post("/api/route/origin-search", json={"keyword": "中山路1号"}).json()
        self.assertEqual(results["candidates"][0]["location"], "113.4,23.1")

    def test_origin_search_reports_empty_input_no_results_and_provider_failure(self):
        self.core.amap_client = AmapClient(api_key="offline-test")
        with patch("services.amap_client.httpx.get") as get:
            path = "/api/route/origin-search"
            self.assertEqual(self.client.post(path, json={"keyword": "  "}).status_code, 422)
            get.assert_not_called()
            get.return_value.json.return_value = {"status": "1"}
            self.assertEqual(self.client.post(path, json={"keyword": "地名"}).json(), {"candidates": []})
            get.return_value.json.return_value = {"status": "0", "info": "private detail"}
            response = self.client.post(path, json={"keyword": "地名"})
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("private detail", response.text)

    def test_suggestion_feedback_survives_transport_change_and_is_user_scoped(self):
        payload = {'query': '赶高铁', 'current_gps': '113.9,22.5', 'user_id': 'commuter'}
        first = self.client.post('/api/route/quick', json=payload).json()
        card = next(item for item in first['suggestions'] if item['type'] == 'time')
        feedback = {key: card[key] for key in ('user_id', 'trip_id', 'suggestion_id', 'learning_tags')}
        for _ in range(2):
            response = self.client.post('/api/route/suggestion-feedback', json={**feedback, 'action': 'accept'})
            self.assertEqual(response.json()['preference_weights']['time_buffer'], 0.1)
        profile = self.profiles.get_profile('commuter')
        self.assertEqual(len(profile['suggestion_feedback']), 1)
        self.core.execute_dag_engine = lambda *a, **kw: {
            'status': 'success', 'distance_km': 3, 'eta_minutes': 12, 'traffic_lights': 20}
        for _ in range(5):
            report = self.client.post('/api/route/quick', json=payload).json()
            route_card = next(item for item in report['suggestions'] if item['type'] == 'route')
            feedback = {key: route_card[key] for key in ('user_id', 'trip_id', 'suggestion_id', 'learning_tags')}
            self.assertEqual(self.client.post('/api/route/suggestion-feedback',
                                              json={**feedback, 'action': 'accept'}).status_code, 200)
        stream = self.client.post('/api/route/quick/stream', json=payload)
        latest = json.loads(stream.text.splitlines()[-1])['report']
        self.assertTrue(any(item['type'] == 'habit' for item in latest['suggestions']))
        self.assertNotEqual(first['trip_id'], latest['trip_id'])
        self.assertEqual(len(self.profiles.get_profile('commuter')['recent_trips']), 7)
        other = self.client.post('/api/route/quick', json={**payload, 'user_id': 'visitor'}).json()
        self.assertFalse(any(item['type'] == 'habit' for item in other['suggestions']))

    def test_unsuccessful_results_do_not_record_a_trip(self):
        for status in ('needs_clarification', 'no_feasible_route', 'temporarily_unavailable'):
            self.core.execute_dag_engine = lambda *a, **kw: {'status': status, 'distance_km': 3}
            result = self.client.post('/api/route/quick', json={'query': '去公园', 'current_gps': '113,22'}).json()
            self.assertNotIn('trip_id', result)
        self.assertEqual(self.profiles.get_profile()['recent_trips'], [])

    def test_internal_error_is_actionable_without_stack_details(self):
        self.core.execute_dag_engine = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('secret internal url'))
        response = self.client.post('/api/route/quick', json={
            'query': '去公园', 'current_gps': '113.9,22.5'})
        report = response.json()
        self.assertEqual(report['status'], 'temporarily_unavailable')
        self.assertNotIn('secret', json.dumps(report))
        self.assertTrue(report['next_actions'])

    def test_unknown_constraint_is_not_silently_ignored(self):
        response = self.client.post('/api/route/quick', json={
            'query':'去公园','current_gps':'113.9,22.5','must_avoid_bridges':True})
        self.assertEqual(response.status_code,422)
        self.assertEqual(self.core.calls,[])

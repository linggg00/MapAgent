import json
import unittest
from unittest.mock import patch

import httpx
from services.llm_client import LLMClient


class LLMTests(unittest.TestCase):
    def test_short_intent_request_and_reuses_cache(self):
        calls = []
        def respond(request):
            calls.append(json.loads(request.content))
            return httpx.Response(200, json={'choices': [{'message': {'content': '```json\n{"destination":"公园","waypoints":["医院"],"preference":"min_traffic_lights"}\n```'}}]})
        client = LLMClient(base_url='http://localhost:9999/v1')
        client._http = httpx.Client(transport=httpx.MockTransport(respond))
        result = client.extract_route_intent('途经医院去公园，红绿灯少')
        self.assertEqual(result['waypoints'], ['医院'])
        self.assertEqual(result['source'], 'llm')
        self.assertEqual(client.extract_route_intent('途经医院去公园，红绿灯少'), result)
        self.assertEqual(len(calls), 1)
        self.assertLessEqual(calls[0]['max_tokens'], 384)

    def test_upstream_error_opens_circuit_and_skips_repeat_call(self):
        calls = []
        def respond(request):
            calls.append(1)
            return httpx.Response(404)
        client = LLMClient(base_url='http://localhost:9999/v1')
        client._http = httpx.Client(transport=httpx.MockTransport(respond))
        with self.assertRaises(RuntimeError):
            client.extract_route_intent('第一次')
        with self.assertRaises(RuntimeError):
            client.extract_route_intent('第二次')
        self.assertEqual(len(calls), 1)

    def test_model_cannot_inject_coordinates_or_silent_condition_true(self):
        client = LLMClient(base_url='http://localhost:9999/v1')
        client._chat = lambda *a, **kw: '{"destination":"公园","waypoints":[],"weather_condition":"dry","coordinates":"1,2"}'
        result = client.extract_route_intent('不下雨才去公园')
        self.assertEqual(result['weather_condition'], 'dry')
        self.assertNotIn('coordinates', result)

    def test_string_false_is_not_accepted_as_true(self):
        client=LLMClient(base_url='http://localhost:9999/v1')
        client._chat=lambda *a,**kw: '{"destination":"park","avoid_tolls":"false"}'
        with self.assertRaises(RuntimeError):
            client.extract_route_intent('去park')

    def test_invalid_timeout_uses_bounded_default(self):
        for value in ['abc','inf','-1','0']:
            with self.subTest(value=value), patch.dict('os.environ', {'MAP_AGENT_LLM_TIMEOUT':value}):
                client=LLMClient(base_url='http://localhost:9999/v1')
                self.assertGreater(client.timeout_seconds,0)
                self.assertLessEqual(client.timeout_seconds,30)

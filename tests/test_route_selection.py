from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase, mock

import httpx

from schemas.dag_model import PlanningDAG
from schemas.request import RoutePlanRequest
from services.amap_client import AmapClient


ORIGIN = "113.1,22.1"
DESTINATION = "113.4,22.4"
WAYPOINTS = ["113.2,22.2", "113.3,22.3"]


def amap_path(polyline: str, *, distance="1234", duration="180", lights="4", tolls="0", restriction="0"):
    return {
        "distance": distance,
        "duration": duration,
        "traffic_lights": lights,
        "tolls": tolls,
        "restriction": restriction,
        "steps": [{
            "instruction": "沿着深南大道行驶",
            "distance": distance,
            "duration": duration,
            "road": "深南大道",
            "action": "直行",
            "polyline": polyline,
            "tmcs": [{"distance": "200", "status": "缓行", "polyline": polyline}],
        }],
    }


def amap_response(*paths) -> httpx.Response:
    return httpx.Response(
        200,
        request=httpx.Request("GET", "https://restapi.amap.com/v3/direction/driving"),
        json={"status": "1", "infocode": "10000", "route": {"paths": list(paths)}},
    )


class RouteSelectionTests(TestCase):
    def test_preferences_rank_same_candidates_and_ignore_unknown_metrics(self):
        from services.route_selection import rank_route_candidates

        candidates = [
            {"id": "unknown", "traffic_lights": None, "duration_s": 100, "distance_m": 2000, "tolls": None},
            {"id": "fast", "traffic_lights": 7, "duration_s": 110, "distance_m": 2200, "tolls": 5},
            {"id": "zero_lights", "traffic_lights": 0, "duration_s": 130, "distance_m": 3000, "tolls": 10},
            {"id": "short", "traffic_lights": 2, "duration_s": 150, "distance_m": 1300, "tolls": 0},
            {"id": "also_free", "traffic_lights": 2, "duration_s": 160, "distance_m": 1700, "tolls": 0},
        ]
        for preference, expected in {
            "fastest": ["unknown", "fast", "zero_lights", "short", "also_free"],
            "shortest": ["short", "also_free", "unknown", "fast", "zero_lights"],
            "cheapest": ["short", "also_free", "fast", "zero_lights", "unknown"],
            "min_traffic_lights": ["zero_lights", "short", "also_free", "fast", "unknown"],
        }.items():
            with self.subTest(preference=preference):
                self.assertEqual([item["id"] for item in rank_route_candidates(candidates, preference)], expected)
        self.assertEqual(candidates[0]["id"], "unknown")

    @mock.patch("services.amap_client.httpx.get")
    def test_v3_preserves_ordered_waypoints_and_normalizes_unique_directed_routes(self, get):
        path = amap_path("113.1,22.1;113.2,22.2;113.4,22.4", lights="0")
        duplicate = amap_path("113.100000,22.1;113.2,22.2;113.2,22.2;113.4,22.4")
        reverse = amap_path("113.4,22.4;113.2,22.2;113.1,22.1", restriction="1")
        missing_lights = amap_path("113.1,22.1;113.3,22.3;113.4,22.4", lights=[])
        get.return_value = amap_response(path, duplicate, reverse, missing_lights)

        routes = AmapClient(api_key="offline-test").get_driving_route_candidates(ORIGIN, DESTINATION, WAYPOINTS)

        params = get.call_args.kwargs["params"]
        self.assertEqual(params["waypoints"], "113.2,22.2;113.3,22.3")
        self.assertEqual(params["strategy"], 10)
        self.assertEqual(params["extensions"], "all")
        self.assertEqual(len(routes), 3)
        self.assertEqual([item["traffic_lights"] for item in routes], [0, 4, None])
        self.assertEqual(routes[0]["waypoints"], WAYPOINTS)
        self.assertEqual(routes[0]["distance_m"], 1234)
        self.assertEqual(routes[0]["duration_s"], 180)
        self.assertEqual(routes[0]["road_status"], "路段缓行")
        self.assertEqual(routes[0]["slow_roads"], [{"road": "深南大道", "status": "缓行"}])
        self.assertEqual(routes[0]["road_names"], ["深南大道"])
        self.assertTrue(routes[0]["road_names_complete"])
        self.assertEqual(routes[0]["steps"], ["沿着深南大道行驶"])
        self.assertEqual(routes[1]["restriction"], 1)

    @mock.patch("services.amap_client.httpx.get")
    def test_unnamed_route_step_marks_road_names_incomplete(self, get):
        path = amap_path("113.1,22.1;113.4,22.4")
        path["steps"].append({"road": [], "instruction": "继续行驶"})
        get.return_value = amap_response(path)
        route = AmapClient(api_key="offline-test").get_driving_route_candidates(ORIGIN, DESTINATION)[0]
        self.assertFalse(route["road_names_complete"])
        self.assertEqual(route["road_names"], ["深南大道"])

    @mock.patch("services.amap_client.httpx.get")
    def test_invalid_or_excess_waypoints_do_not_send_partial_requests(self, get):
        client = AmapClient(api_key="offline-test")
        for points in (["invalid"], WAYPOINTS * 9):
            with self.subTest(points=points):
                with self.assertRaises(ValueError):
                    client.get_driving_route_candidates(ORIGIN, DESTINATION, points)
        get.assert_not_called()

    @mock.patch("services.amap_client.httpx.get")
    def test_cache_does_not_share_mutable_routes_or_mix_waypoint_orders(self, get):
        get.return_value = amap_response(amap_path("113.1,22.1;113.4,22.4"))
        client = AmapClient(api_key="offline-test")

        routes = client.get_driving_route_candidates(ORIGIN, DESTINATION, WAYPOINTS)
        routes[0]["polyline"][0][0] = 0
        replay = client.get_driving_route_candidates(ORIGIN, DESTINATION, WAYPOINTS)
        reversed_waypoints = client.get_driving_route_candidates(ORIGIN, DESTINATION, WAYPOINTS[::-1])

        self.assertEqual(get.call_count, 2)
        self.assertEqual(replay[0]["polyline"][0][0], 113.1)
        self.assertEqual(reversed_waypoints[0]["waypoints"], WAYPOINTS[::-1])

    @mock.patch("services.amap_client.httpx.get")
    def test_concurrent_identical_requests_share_one_fetch(self, get):
        fetch_started = Event()
        release_fetch = Event()
        second_request_started = Event()

        def respond(*args, **kwargs):
            fetch_started.set()
            self.assertTrue(release_fetch.wait(2))
            return amap_response(amap_path("113.1,22.1;113.4,22.4"))

        def repeat_request():
            second_request_started.set()
            return client.get_driving_route_candidates(ORIGIN, DESTINATION)

        get.side_effect = respond
        client = AmapClient(api_key="offline-test")
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.get_driving_route_candidates, ORIGIN, DESTINATION)
            self.assertTrue(fetch_started.wait(2))
            second = pool.submit(repeat_request)
            self.assertTrue(second_request_started.wait(2))
            release_fetch.set()
            self.assertEqual(first.result(timeout=2), second.result(timeout=2))
        get.assert_called_once()

    @mock.patch("services.amap_client.httpx.get")
    def test_timeout_returns_no_estimate_and_does_not_poison_cache(self, get):
        get.side_effect = [httpx.ReadTimeout("offline timeout"), amap_response(amap_path("113.1,22.1;113.4,22.4"))]
        client = AmapClient(api_key="offline-test", timeout=0.25)

        self.assertEqual(client.get_driving_route_candidates(ORIGIN, DESTINATION), [])
        self.assertEqual(client.get_driving_route_candidates(ORIGIN, DESTINATION)[0]["traffic_lights"], 4)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args.kwargs["timeout"], 0.25)

    @mock.patch("services.amap_client.httpx.get")
    def test_compatibility_wrapper_ranks_real_light_counts(self, get):
        get.return_value = amap_response(
            amap_path("113.1,22.1;113.4,22.4", duration="90", lights="4"),
            amap_path("113.1,22.1;113.3,22.3;113.4,22.4", lights="1"),
        )
        route = AmapClient(api_key="offline-test").get_driving_route_by_coords(
            ORIGIN, DESTINATION, ";".join(WAYPOINTS), "min_traffic_lights"
        )
        self.assertEqual(route["traffic_lights"], 1)
        self.assertEqual(route["waypoints"], WAYPOINTS)

    @mock.patch("services.amap_client.httpx.get", side_effect=AssertionError("mock mode called a map service"))
    def test_mock_execution_is_offline_and_builds_simulated_electric_vehicle_stops(self, get):
        request = RoutePlanRequest(
            start="东北城区",
            destination="城郊老人家",
            scene="暴雪，高架桥结冰封闭",
            user_request="纯电车剩余续航40km，必须经过室内恒温快充站",
            vehicle_type="ev",
            use_mock_data=True,
            extra={"waypoints": ["展馆", "书店"]},
        )
        client = AmapClient(api_key="offline-test")
        plan = client.build_execution_plan(request, client.get_environment_snapshot(request), PlanningDAG())

        get.assert_not_called()
        self.assertGreater(plan.estimated_minutes, 0)
        self.assertTrue(any("快充" in step.to_name for step in plan.route_steps))
        requested_stops = [step.to_name for step in plan.route_steps if step.to_name in {"展馆", "书店"}]
        self.assertEqual(requested_stops, ["展馆", "书店"])

    @mock.patch("services.amap_client.httpx.get")
    def test_live_execution_projects_selected_route_and_preserves_waypoint_order(self, get):
        request = RoutePlanRequest(
            start=ORIGIN,
            destination=DESTINATION,
            use_mock_data=False,
            extra={"resolved_waypoints": [{"location": point} for point in WAYPOINTS],
                   "route_preference": "min_traffic_lights"},
        )
        get.return_value = amap_response(
            amap_path("113.1,22.1;113.4,22.4", duration="90", lights="4"),
            amap_path("113.1,22.1;113.3,22.3;113.4,22.4", lights="1"),
        )
        client = AmapClient(api_key="offline-test")
        plan = client.build_execution_plan(request, client._mock_environment(request), PlanningDAG(), strategy_override=11)

        self.assertEqual(plan.traffic_lights, 1)
        self.assertEqual(plan.route_source, "amap")
        self.assertEqual(plan.waypoints, WAYPOINTS)
        self.assertEqual(plan.route_steps[0].from_name, "深南大道")
        self.assertEqual(plan.estimated_minutes, 3.0)
        self.assertEqual(get.call_args.kwargs["params"]["strategy"], 11)

    @mock.patch("services.amap_client.httpx.get", side_effect=httpx.ReadTimeout("offline timeout"))
    def test_live_execution_reports_service_failure(self, get):
        from services.amap_client import RoutePlanningUnavailable

        request = RoutePlanRequest(start=ORIGIN, destination=DESTINATION, use_mock_data=False)
        client = AmapClient(api_key="offline-test")
        with self.assertRaises(RoutePlanningUnavailable):
            client.build_execution_plan(request, client._mock_environment(request), PlanningDAG())

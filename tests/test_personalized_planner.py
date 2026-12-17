import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from pipelines.agent_core import PDRAgentCore
from services.validator import Validator
from services.reward_policy import RewardPolicyService


ORIGIN = "113.0,22.0"
DESTINATION = "113.4,22.4"
FIRST_STOP = "113.1,22.1"
SECOND_STOP = "113.2,22.2"


def candidate(minutes, lights, *, restriction=0):
    return {
        "distance_m": 4000,
        "duration_s": minutes * 60,
        "distance_km": 4,
        "eta_minutes": minutes,
        "traffic_lights": lights,
        "restriction": restriction,
        "polyline": [[113.0, 22.0], [113.4, 22.4]],
        "steps": ["沿主路继续行驶"],
        "road_names": ["主路"],
    }


class PersonalizedPlannerTest(unittest.TestCase):
    def setUp(self):
        self.maps = Mock()
        self.maps.search_around_poi_candidates.return_value = []
        self.maps.search_along_route_candidates.return_value = []
        self.maps._ensure_coord.return_value = ""
        self.llm = Mock()
        self.llm.extract_route_intent.return_value = {}
        policy_dir = TemporaryDirectory()
        self.addCleanup(policy_dir.cleanup)
        policy = RewardPolicyService(Path(policy_dir.name) / "policy.json")
        self.agent = PDRAgentCore(amap_client=self.maps, llm_client=self.llm, validator=Validator(), reward_policy=policy)

    def plan(self, routes, **options):
        self.maps.get_driving_route_candidates.return_value = routes
        return self.agent.execute_dag_engine(
            "", ORIGIN, options={"destination": DESTINATION, **options}
        )

    def test_min_lights_reflection_switches_to_feasible_candidate(self):
        result = self.plan(
            [candidate(22, 2), candidate(10, 5), candidate(8, None)],
            preference="min_traffic_lights",
            arrival_deadline_minutes=15,
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["traffic_lights"], 5)
        self.assertEqual([turn["result"] for turn in result["reflection_trace"]], ["rejected", "passed"])
        self.assertEqual(result["reflection_trace"][0]["validation"]["issues"][0]["code"], "deadline_exceeded")
        self.maps.get_driving_route_candidates.assert_called_once()
        self.llm.extract_route_intent.assert_not_called()

    def test_rejected_route_has_no_navigation_geometry(self):
        result = self.plan([candidate(12, 3, restriction=1)], max_reflection_rounds=0)
        self.assertEqual(result["status"], "no_feasible_route")
        self.assertNotIn("polyline", result)
        self.assertNotIn("distance_km", result)
        self.assertFalse(result["validation"]["passed"])
        self.assertTrue(result["reason"])
        self.assertTrue(result["next_actions"])

    def test_ordered_required_waypoints_are_passed_to_map_service(self):
        result = self.plan([candidate(12, 3)], waypoints=[FIRST_STOP, SECOND_STOP])
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["waypoints"], [FIRST_STOP, SECOND_STOP])
        self.assertEqual(self.maps.get_driving_route_candidates.call_args.args[2], [FIRST_STOP, SECOND_STOP])

    def test_unresolved_required_waypoint_does_not_return_route(self):
        result = self.plan([candidate(12, 3)], waypoints=["无法找到的必经点"])
        self.assertNotEqual(result["status"], "success")
        self.assertIn("无法找到的必经点", result["reason"])
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_destination_confirmation_uses_stable_candidate_id(self):
        locations = [
            {"id": "first", "name": "麦当劳甲店", "location": FIRST_STOP},
            {"id": "second", "name": "麦当劳乙店", "location": SECOND_STOP},
        ]
        self.maps.search_around_poi_candidates.side_effect = [locations, locations[::-1]]
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        options = {"destination": "麦当劳"}
        pending = self.agent.execute_dag_engine("", ORIGIN, options=options)
        self.assertEqual(pending["status"], "needs_clarification")
        result = self.agent.execute_dag_engine("", ORIGIN, {"destination": {"id": "second"}}, options)
        self.assertEqual(result["destination"], SECOND_STOP)
        self.maps.get_driving_route_candidates.assert_called_once()

    def test_hiking_requires_a_real_choice_and_resolves_it_by_id(self):
        places = [
            {"id": "far", "name": "远山森林公园", "location": DESTINATION, "distance_m": 5000},
            {"id": "near", "name": "青山森林公园", "location": SECOND_STOP, "distance_m": 1200},
            {"id": "shop", "name": "青山森林公园便利店", "location": FIRST_STOP, "distance_m": 900},
            {"id": "gate", "name": "青山森林公园-西门", "location": FIRST_STOP, "distance_m": 1000},
        ]
        self.maps.search_around_poi_candidates.side_effect = [places, places[::-1]]
        query = "周末想去徒步，附近有什么好地方推荐吗？"
        pending = self.agent.execute_dag_engine(query, ORIGIN)
        self.assertEqual(pending["status"], "needs_clarification")
        self.assertEqual(self.maps.search_around_poi_candidates.call_args.args[:2], (ORIGIN, "森林公园"))
        slot = pending["clarification"]["pending_slots"][0]
        self.assertEqual([item["id"] for item in slot["candidates"]], ["near", "far"])
        self.maps.get_driving_route_candidates.assert_not_called()
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine(query, ORIGIN, {"destination": {"id": "far", "index": 1}})
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["destination"], DESTINATION)
        self.assertEqual(result["intent"]["activity"], "徒步")
        self.llm.extract_route_intent.assert_not_called()

    def test_single_activity_match_still_needs_confirmation_and_empty_search_never_geocodes_activity(self):
        self.maps.search_around_poi_candidates.side_effect = [
            [], [{"name": "青山森林公园", "location": DESTINATION}], [], [],
        ]
        result = self.agent.execute_dag_engine("推荐一个适合爬山的地方", ORIGIN)
        self.assertEqual(len(result["clarification"]["pending_slots"][0]["candidates"]), 1)
        empty = self.agent.execute_dag_engine("我想去徒步", ORIGIN)
        self.assertEqual(empty["status"], "needs_clarification")
        self.assertIn("徒步", empty["reason"])
        self.maps._ensure_coord.assert_not_called()
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_activity_does_not_replace_an_explicit_park_or_form_destination(self):
        self.maps.search_around_poi_candidates.return_value = [{"name": "深圳湾公园", "location": DESTINATION}]
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("我想去深圳湾公园散步", ORIGIN)
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.maps.search_around_poi_candidates.call_args.args[1], "深圳湾公园")
        form = self.agent.execute_dag_engine("我想去徒步", ORIGIN, options={"destination": FIRST_STOP})
        self.assertEqual(form["destination"], FIRST_STOP)
        self.maps.search_around_poi_candidates.assert_called_once()

    def test_conditional_hiking_checks_weather_only_after_user_selects_a_park(self):
        self.maps.search_around_poi_candidates.return_value = [
            {"id": "park", "name": "森林公园", "location": DESTINATION}]
        self.maps.get_weather_by_coord.return_value = "小雨"
        query = "如果不下雨，我想去徒步"
        pending = self.agent.execute_dag_engine(query, ORIGIN)
        self.assertEqual(pending["intent"]["activity"], "徒步")
        self.maps.get_weather_by_coord.assert_not_called()
        result = self.agent.execute_dag_engine(query, ORIGIN, {"destination": {"id": "park"}})
        self.assertEqual(result["status"], "no_feasible_route")
        self.maps.get_weather_by_coord.assert_called_once_with(DESTINATION)
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_rain_condition_is_checked_at_destination_before_routing(self):
        self.maps.get_weather_by_coord.return_value = "小雨"
        result = self.plan([candidate(12, 3)], weather_condition="dry")
        self.assertEqual(result["status"], "no_feasible_route")
        self.assertEqual(result["validation"]["issues"][0]["code"], "weather_condition_not_met")
        self.maps.get_weather_by_coord.assert_called_once_with(DESTINATION)
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_hard_constraint_adds_a_required_stop(self):
        stop = {"id": "shop", "name": "路口花店", "location": FIRST_STOP}
        self.maps.search_along_route_candidates.return_value = [stop]
        result = self.plan([candidate(12, 3)], hard_constraints=["必须途经路口花店"])
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["waypoints"], [FIRST_STOP])

    def test_unverifiable_hard_constraint_does_not_silently_pass(self):
        result = self.plan([candidate(12, 3)], hard_constraints=["必须避开所有危险路段"])
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("危险路段", result["reason"])
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_regular_poi_does_not_inherit_waypoint_rating_filter(self):
        self.maps.search_around_poi_candidates.side_effect = [
            [{"id": "a", "name": "展览馆", "location": DESTINATION, "rating": 3.8}],
            [{"id": "b", "name": "花店", "location": FIRST_STOP, "rating": 4.9}],
        ]
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("前往展览馆，途经评分4.7以上的花店", ORIGIN)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["waypoints"], [FIRST_STOP])
        self.assertIsNone(self.maps.search_around_poi_candidates.call_args_list[0].kwargs["min_rating"])
        self.assertEqual(self.maps.search_around_poi_candidates.call_args_list[1].kwargs["min_rating"], 4.7)

    def test_waypoint_keywords_retain_order_of_mixed_markers(self):
        destination, waypoints = self.agent._extract_route_entities("我想去展览馆，顺便去花店，再经过书店")
        self.assertEqual(destination, "展览馆")
        self.assertEqual(waypoints, ["花店", "书店"])

    def test_weather_conditional_fallback_retains_comma_separated_clause(self):
        self.llm.extract_route_intent.side_effect = RuntimeError("offline")
        self.maps.get_weather_by_coord.return_value = "小雨"
        result = self.agent.execute_dag_engine("如果不下雨，导航到市图书馆", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "no_feasible_route")
        self.assertEqual(result["validation"]["issues"][0]["code"], "weather_condition_not_met")
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_named_closed_road_causes_reflection_to_change_candidate(self):
        closed = candidate(8, 2)
        closed["road_names"] = ["会展大桥"]
        closed["road_names_complete"] = True
        alternative = candidate(12, 4)
        alternative["road_names_complete"] = True
        self.maps.get_driving_route_candidates.return_value = [closed, alternative]
        result = self.agent.execute_dag_engine("会展大桥封闭，导航到展览馆", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["eta_minutes"], 12)
        self.assertEqual(result["reflection_trace"][0]["validation"]["issues"][0]["code"], "avoided_road_used")

    def test_rejects_route_when_cannot_verify_named_road_avoidance(self):
        incomplete = candidate(12, 3)
        incomplete["road_names_complete"] = False
        result = self.plan([incomplete], avoid_roads=["会展大桥"], max_reflection_rounds=0)
        self.assertEqual(result["status"], "no_feasible_route")
        self.assertEqual(result["validation"]["issues"][0]["code"], "road_coverage_unknown")

    def test_generated_coordinates_cannot_silently_supply_destination(self):
        self.llm.extract_route_intent.return_value = {"destination": DESTINATION, "source": "llm"}
        result = self.agent.execute_dag_engine("有适合去的地方吗", ORIGIN)
        self.assertEqual(result["status"], "invalid_request")
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_retry_with_new_provider_strategy_when_only_candidate_is_rejected(self):
        rejected = candidate(12, 3, restriction=1)
        accepted = candidate(13, 2)
        self.maps.get_driving_route_candidates.side_effect = [[rejected], [accepted]]
        result = self.agent.execute_dag_engine("", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "success")
        self.assertEqual([call.kwargs["strategy"] for call in self.maps.get_driving_route_candidates.call_args_list], [10, 11])
        self.assertTrue(any("不同" in change for change in result["reflection_trace"][1]["changes"]))
        self.assertEqual([alternative["strategy"] for alternative in result["alternatives"]], [10, 11])
        self.assertEqual(result["feedback_strategy"], "amap_11")
        self.assertNotIn("strategy", rejected)
        self.assertNotIn("strategy", accepted)

    def test_explicit_empty_waypoints_overrides_model_guesses(self):
        self.llm.extract_route_intent.return_value = {"destination": "展览馆", "waypoints": ["模型推测的地点"], "source": "llm"}
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("去展览馆看看，别绕路", ORIGIN, options={"destination": DESTINATION, "waypoints": []})
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["waypoints"], [])
        self.maps.search_along_route_candidates.assert_not_called()

    def test_no_map_key_returns_temporary_unavailability_before_search(self):
        self.maps.api_key = ""
        result = self.agent.execute_dag_engine("去市图书馆", ORIGIN)
        self.assertEqual(result["status"], "temporarily_unavailable")
        self.assertEqual(result["validation"]["issues"][0]["code"], "map_service_unconfigured")
        self.maps.search_around_poi_candidates.assert_not_called()

    def test_learning_trace_credits_real_validation_without_overriding_constraints(self):
        result = self.plan([candidate(8, 2, restriction=1), candidate(12, 3)])
        self.assertEqual(result["status"], "success")
        first, second = result["learning_trace"]
        self.assertFalse(first["candidates"][0]["validation_passed"])
        self.assertLess(first["base_reward"], 0)
        self.assertIn("route_restricted", first["credit_assignment"]["issue_backtrace"])
        self.assertTrue(second["candidates"][0]["validation_passed"])
        self.assertGreater(second["base_reward"], 0)
        self.assertEqual(result["feedback_context_key"], second["context_key"])
        self.assertEqual(result["feedback_strategy"], second["selected_strategy"])

    def test_compound_hard_constraint_retains_unsupported_part(self):
        self.llm.extract_route_intent.side_effect = RuntimeError("offline")
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        self.maps.get_driving_route_candidates.return_value[0]["road_names_complete"] = True
        result = self.agent.execute_dag_engine(
            "必须不走高速且只能沿海行驶", ORIGIN, options={"destination": DESTINATION},
        )
        self.assertEqual(result["status"], "needs_clarification")
        self.assertTrue(any("沿海" in item for item in result["intent"]["unsupported_constraints"]))
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_future_rain_negative_condition_requires_forecast_confirmation(self):
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("明天下雨就不去", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("预报", result["reason"])
        self.maps.get_weather_by_coord.assert_not_called()
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_current_sunshine_cannot_approve_tonight_weather_condition(self):
        self.maps.get_weather_by_coord.return_value = "晴"
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("今晚不下雨才去", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("预报", result["reason"])
        self.maps.get_weather_by_coord.assert_not_called()
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_current_rain_negative_condition_blocks_departure(self):
        self.maps.get_weather_by_coord.return_value = "小雨"
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("下雨就不去", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "no_feasible_route")
        self.assertEqual(result["validation"]["issues"][0]["code"], "weather_condition_not_met")
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_dry_weather_cancellation_is_not_inverted_into_dry_departure(self):
        self.maps.get_weather_by_coord.return_value = "晴"
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("不下雨就不去", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("出发条件", result["reason"])
        self.maps.get_weather_by_coord.assert_not_called()
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_required_only_road_is_reported_if_unverifiable(self):
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("只走主干道", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("只走主干道", result["reason"])
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_forbidden_road_is_checked_even_after_supported_condition(self):
        route = candidate(12, 3)
        route["road_names"] = ["滨河大道"]
        route["road_names_complete"] = True
        self.maps.get_driving_route_candidates.return_value = [route]
        result = self.agent.execute_dag_engine(
            "必须不走高速且不能经过滨河大道", ORIGIN, options={"destination": DESTINATION},
        )
        self.assertEqual(result["status"], "no_feasible_route")
        self.assertIn("滨河大道", result["reason"])
        self.assertIn("avoided_road_used", [issue["code"] for issue in result["validation"]["issues"]])

    def test_model_cannot_add_weather_and_other_hard_constraints(self):
        self.llm.extract_route_intent.return_value = {
            "destination": "图书馆", "source": "llm", "weather_requested": True, "weather_condition": "dry",
            "arrival_deadline_minutes": 1, "avoid_tolls": True, "avoid_highways": True,
            "avoid_roads": ["无关道路"], "budget_limit": 0, "vehicle_type": "truck", "range_km": 1,
        }
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("带我去图书馆看看，想红绿灯少一些", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["intent"]["weather_requested"])
        self.assertIsNone(result["intent"]["weather_condition"])
        self.assertFalse(result["intent"]["avoid_highways"])
        self.assertFalse(result["intent"]["avoid_tolls"])
        self.assertIsNone(result["intent"]["arrival_deadline_minutes"])
        self.maps.get_weather_by_coord.assert_not_called()

    def test_explicit_destination_role_cannot_be_overridden_by_model(self):
        self.llm.extract_route_intent.return_value = {"source": "llm", "destination": "花店", "waypoints": ["花店"]}
        self.maps.search_around_poi_candidates.side_effect = lambda origin, name, *args, **kwargs: [
            {"name": name, "location": DESTINATION if name == "展览馆" else FIRST_STOP}
        ]
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("前往展览馆，途经花店", ORIGIN)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["destination"], DESTINATION)
        self.assertEqual(result["waypoints"], [FIRST_STOP])

    def test_explicit_waypoint_roles_and_order_cannot_be_overridden_by_model(self):
        self.llm.extract_route_intent.return_value = {"source": "llm", "destination": "展览馆", "waypoints": ["展览馆", "书店"]}
        places = {"展览馆": DESTINATION, "花店": FIRST_STOP, "书店": SECOND_STOP}
        self.maps.search_around_poi_candidates.side_effect = lambda origin, name, *args, **kwargs: [
            {"name": name, "location": places[name]}
        ]
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        for query in ("前往展览馆，途经花店，经过书店", "先去花店再去书店最后去展览馆", "先花店再书店最后展览馆"):
            with self.subTest(query=query):
                result = self.agent.execute_dag_engine(query, ORIGIN)
                self.assertEqual(result["status"], "success")
                self.assertEqual(result["destination"], DESTINATION)
                self.assertEqual(result["waypoints"], [FIRST_STOP, SECOND_STOP])

    def test_model_cannot_make_an_unstated_choice_between_destinations(self):
        self.llm.extract_route_intent.return_value = {"source": "llm", "destination": "展览馆", "waypoints": []}
        self.maps.search_around_poi_candidates.return_value = [{"name": "展览馆", "location": DESTINATION}]
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("前往展览馆还是图书馆", ORIGIN)
        self.assertEqual(result["status"], "needs_clarification")
        self.maps.get_driving_route_candidates.assert_not_called()

    def test_ev_remaining_range_is_checked_in_both_common_word_orders(self):
        self.llm.extract_route_intent.return_value = {"source": "llm", "destination": "展览馆", "remaining_range_km": 3}
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        for query in ("电动车续航只剩3公里，导航到展览馆", "电动车只剩3公里续航，导航到展览馆"):
            with self.subTest(query=query):
                result = self.agent.execute_dag_engine(query, ORIGIN, options={"destination": DESTINATION})
                self.assertEqual(result["status"], "no_feasible_route")
                self.assertEqual(result["intent"]["range_km"], 3)
                self.assertIn("ev_range_not_enough", [issue["code"] for issue in result["validation"]["issues"]])

    def test_ambiguous_remaining_range_is_not_ignored(self):
        self.maps.get_driving_route_candidates.return_value = [candidate(12, 3)]
        result = self.agent.execute_dag_engine("电动车续航只剩2到3公里，导航到展览馆", ORIGIN, options={"destination": DESTINATION})
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("剩余续航", result["reason"])
        self.maps.get_driving_route_candidates.assert_not_called()


if __name__ == "__main__":
    unittest.main()

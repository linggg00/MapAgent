import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from services.proactive_suggestion import ProactiveSuggestionService
from services.user_profile import UserProfileService


class ProactiveServicesTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        self.profile_store = Path(self.temp_dir.name) / "user_profiles.json"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_feedback_updates_global_and_scene_preferences(self) -> None:
        service = UserProfileService(self.profile_store)
        profile = service.apply_suggestion_feedback(
            user_id="u1",
            suggestion_id="sg_1",
            trip_id="trip_1",
            action="accept",
            learning_tags=["few_traffic_lights", "commute"],
        )

        self.assertEqual(profile["preference_weights"]["few_traffic_lights"], 0.1)
        self.assertEqual(profile["scene_preferences"]["commute"]["few_traffic_lights"], 0.1)
        self.assertEqual(profile["suggestion_feedback"][0]["action"], "accept")

    def test_suggestion_service_uses_profile_and_route_facts(self) -> None:
        route_report = {
            "trip_id": "trip_1",
            "distance_km": 12.5,
            "eta_minutes": 36,
            "traffic_lights": 9,
            "road_status": "一路畅通",
            "weather": "小雨，24℃",
            "destination_name": "深圳湾公园",
            "destination_rating": 4.7,
        }
        profile = {
            "user_id": "u1",
            "preference_weights": {
                "few_traffic_lights": 0.6,
                "high_rating_poi": 0.7,
            },
        }

        cards = ProactiveSuggestionService().generate(
            route_report=route_report,
            user_profile=profile,
            query="我要去深圳湾公园玩",
            user_id="u1",
        )

        titles = [card["title"] for card in cards]
        self.assertIn("天气会影响出行体验", titles)
        self.assertIn("已关注少红绿灯偏好", titles)
        self.assertTrue(all(card["actions"] == ["accept", "dismiss"] for card in cards))

    def test_simultaneous_feedback_is_preserved(self) -> None:
        service = UserProfileService(self.profile_store)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda i: service.apply_suggestion_feedback(
                "u1", f"sg_{i}", "trip", "accept", ["short_walking"]), range(6)))
        profile = service.get_profile("u1")
        self.assertEqual(len(profile["suggestion_feedback"]), 6)
        self.assertEqual(profile["preference_weights"]["short_walking"], 0.6)


if __name__ == "__main__":
    unittest.main()

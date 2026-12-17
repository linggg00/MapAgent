from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any


DEFAULT_USER_ID = "demo_user"
SCENE_TAGS = {"commute", "tourism", "campus", "vehicle", "daily"}
_store_lock = RLock()


def _serialized(method):
    # Quick and streaming requests share one file across the server's worker threads.
    @wraps(method)
    def locked(*args, **kwargs):
        with _store_lock:
            return method(*args, **kwargs)
    return locked


class UserProfileService:
    def __init__(self, store_path: str | Path | None = None) -> None:
        root = Path(__file__).resolve().parent.parent
        self.store_path = Path(store_path) if store_path else root / "runtime" / "user_profiles.json"
        self._ensure_store()

    @_serialized
    def get_profile(self, user_id: str = DEFAULT_USER_ID) -> dict[str, Any]:
        store = self._load_store()
        users = store.setdefault("users", {})
        if user_id not in users:
            users[user_id] = self._new_profile(user_id)
            self._save_store(store)
        return users[user_id]

    @_serialized
    def save_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        user_id = str(profile.get("user_id") or DEFAULT_USER_ID)
        profile["user_id"] = user_id
        profile["updated_at"] = self._now()

        store = self._load_store()
        store.setdefault("users", {})[user_id] = profile
        self._save_store(store)
        return profile

    @_serialized
    def record_trip(self, user_id: str, trip_summary: dict[str, Any]) -> dict[str, Any]:
        profile = self.get_profile(user_id)
        trip = {
            "trip_id": trip_summary.get("trip_id") or f"trip_{self._now_compact()}",
            "query": trip_summary.get("query", ""),
            "destination": trip_summary.get("destination", ""),
            "distance_km": trip_summary.get("distance_km"),
            "eta_minutes": trip_summary.get("eta_minutes"),
            "created_at": self._now(),
        }
        recent_trips = profile.setdefault("recent_trips", [])
        recent_trips.insert(0, trip)
        del recent_trips[20:]
        return self.save_profile(profile)

    @_serialized
    def apply_suggestion_feedback(
        self,
        user_id: str,
        suggestion_id: str,
        trip_id: str,
        action: str,
        learning_tags: list[str],
        score_delta: float | None = None,
    ) -> dict[str, Any]:
        profile = self.get_profile(user_id)
        if any(item.get("trip_id") == trip_id and item.get("suggestion_id") == suggestion_id
               and item.get("action") == action for item in profile.get("suggestion_feedback", [])):
            return profile
        delta = score_delta if score_delta is not None else self._default_delta(action)
        tags = [tag for tag in learning_tags if tag]

        scene_tags = [tag for tag in tags if tag in SCENE_TAGS]
        preference_tags = [tag for tag in tags if tag not in SCENE_TAGS]

        weights = profile.setdefault("preference_weights", {})
        for tag in preference_tags:
            weights[tag] = self._clamp(float(weights.get(tag, 0.0)) + delta)

        scene_preferences = profile.setdefault("scene_preferences", {})
        for scene in scene_tags:
            scene_weights = scene_preferences.setdefault(scene, {})
            for tag in preference_tags:
                scene_weights[tag] = self._clamp(float(scene_weights.get(tag, 0.0)) + delta)

        feedback = {
            "feedback_id": f"fb_{self._now_compact()}",
            "user_id": user_id,
            "suggestion_id": suggestion_id,
            "trip_id": trip_id,
            "action": action,
            "score_delta": round(delta, 4),
            "learning_tags": tags,
            "created_at": self._now(),
        }
        feedback_history = profile.setdefault("suggestion_feedback", [])
        feedback_history.insert(0, feedback)
        del feedback_history[100:]

        return self.save_profile(profile)

    def _new_profile(self, user_id: str) -> dict[str, Any]:
        now = self._now()
        return {
            "user_id": user_id,
            "profile_version": 1,
            "created_at": now,
            "updated_at": now,
            "common_places": [],
            "preference_weights": {},
            "scene_preferences": {},
            "recent_trips": [],
            "suggestion_feedback": [],
        }

    def _ensure_store(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.store_path.exists():
            self._save_store({"users": {}})

    def _load_store(self) -> dict[str, Any]:
        self._ensure_store()
        payload = json.loads(self.store_path.read_text(encoding="utf-8"))
        payload.setdefault("users", {})
        return payload

    def _save_store(self, payload: dict[str, Any]) -> None:
        temporary = NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.store_path.parent, delete=False)
        path = Path(temporary.name)
        try:
            with temporary:
                json.dump(payload, temporary, ensure_ascii=False, indent=2)
            path.replace(self.store_path)
        finally:
            path.unlink(missing_ok=True)

    def _default_delta(self, action: str) -> float:
        if action == "accept":
            return 0.1
        if action == "dismiss":
            return -0.04
        if action == "view_detail":
            return 0.03
        return 0.0

    def _clamp(self, value: float) -> float:
        return round(max(0.0, min(1.0, value)), 4)

    def _now(self) -> str:
        tz = timezone(timedelta(hours=8))
        return datetime.now(tz).isoformat(timespec="seconds")

    def _now_compact(self) -> str:
        tz = timezone(timedelta(hours=8))
        return datetime.now(tz).strftime("%Y%m%d%H%M%S%f")

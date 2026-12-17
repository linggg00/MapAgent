from __future__ import annotations

from math import inf, isfinite
from typing import Any


def nonnegative_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if isfinite(number) and number >= 0 else None


def rank_route_candidates(
    candidates: list[dict[str, Any]], preference: str = "fastest"
) -> list[dict[str, Any]]:
    """Order eligible candidates using the provider's unrounded measurements when available."""
    def rank_key(candidate: dict[str, Any]) -> tuple[float, ...]:
        duration = nonnegative_number(candidate.get("duration_s"))
        distance = nonnegative_number(candidate.get("distance_m"))
        if duration is None:
            duration_minutes = nonnegative_number(candidate.get("eta_minutes"))
            duration = duration_minutes * 60 if duration_minutes is not None else inf
        if distance is None:
            distance_km = nonnegative_number(candidate.get("distance_km"))
            distance = distance_km * 1000 if distance_km is not None else inf

        if preference == "shortest":
            return distance, duration
        if preference in {"cheapest", "min_traffic_lights"}:
            field = "tolls" if preference == "cheapest" else "traffic_lights"
            primary = nonnegative_number(candidate.get(field))
            return primary if primary is not None else inf, duration, distance
        return duration, distance

    return sorted(candidates, key=rank_key)

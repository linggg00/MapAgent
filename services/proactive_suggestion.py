from __future__ import annotations

import hashlib
from typing import Any

from services.user_profile import DEFAULT_USER_ID


class ProactiveSuggestionService:
    def generate(
        self,
        route_report: dict[str, Any],
        user_profile: dict[str, Any] | None = None,
        query: str = "",
        user_id: str = DEFAULT_USER_ID,
        trip_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if not route_report or route_report.get("distance_km") is None:
            return []

        profile = user_profile or {}
        trip_id = trip_id or route_report.get("trip_id") or "current_trip"

        cards: list[dict[str, Any]] = []
        cards.extend(self._habit_cards(route_report, profile, query, user_id, trip_id))
        cards.extend(self._route_cards(route_report, user_id, trip_id))
        cards.extend(self._weather_cards(route_report, user_id, trip_id))
        cards.extend(self._outing_cards(route_report, query, user_id, trip_id))
        cards.extend(self._time_cards(route_report, query, user_id, trip_id))
        cards.extend(self._poi_cards(route_report, query, user_id, trip_id))

        deduped: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for card in sorted(cards, key=lambda item: item.get("priority", 0), reverse=True):
            key = (card.get("type", ""), card.get("title", ""))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(card)
        return deduped[:5]

    def _habit_cards(
        self,
        route_report: dict[str, Any],
        profile: dict[str, Any],
        query: str,
        user_id: str,
        trip_id: str,
    ) -> list[dict[str, Any]]:
        weights = profile.get("preference_weights") or {}
        cards: list[dict[str, Any]] = []

        if float(weights.get("few_traffic_lights", 0.0)) >= 0.5 and route_report.get("traffic_lights") is not None:
            cards.append(
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="habit",
                    priority=0.86,
                    title="已关注少红绿灯偏好",
                    content=f"这次路线红绿灯约 {route_report.get('traffic_lights')} 个，后续可以继续优先比较少红绿灯方案。",
                    reason="你过去更常采纳少红绿灯相关建议。",
                    learning_tags=["few_traffic_lights", self._infer_scene(query)],
                    source="user_profile",
                )
            )

        rating = self._destination_rating(route_report)
        if float(weights.get("high_rating_poi", 0.0)) >= 0.5 and rating is not None and rating >= 4.5:
            cards.append(
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="habit",
                    priority=0.8,
                    title="目的地符合你的高评分偏好",
                    content="目的地评分不错，比较符合你偏好高评分地点的习惯。",
                    reason="用户画像中 high_rating_poi 权重较高。",
                    learning_tags=["high_rating_poi", self._infer_scene(query)],
                    source="user_profile",
                )
            )

        return cards

    def _route_cards(self, route_report: dict[str, Any], user_id: str, trip_id: str) -> list[dict[str, Any]]:
        road_status = str(route_report.get("road_status") or "")
        if "拥堵" in road_status or "缓行" in road_status:
            affected = [f"{item['road']}部分路段{item['status']}" for item in route_report.get("slow_roads") or []
                        if item.get("road") and item.get("status")]
            detail = "，".join(affected) or f"沿途有{road_status}"
            return [
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="route",
                    priority=0.88,
                    title="建议预留拥堵缓冲",
                    content=f"{detail}。赶时间的话，建议多留 10 到 15 分钟。",
                    reason="这是出发余量，不是地图预测的额外延误。",
                    learning_tags=["avoid_congestion", "daily"],
                    source="route_rule",
                    expected_impact={"buffer_minutes": 15},
                )
            ]
        lights = route_report.get("traffic_lights")
        if lights is not None and lights >= 18:
            return [
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="route",
                    priority=0.72,
                    title="红绿灯偏多，可以比较快速路方案",
                    content="这条路线红绿灯较多，如果你更在意驾驶连贯性，后续可以尝试少红绿灯策略。",
                    reason=f"当前路线红绿灯约 {route_report.get('traffic_lights')} 个。",
                    learning_tags=["few_traffic_lights", "vehicle"],
                    source="route_rule",
                )
            ]
        return []

    def _weather_cards(self, route_report: dict[str, Any], user_id: str, trip_id: str) -> list[dict[str, Any]]:
        weather = str(route_report.get("weather") or "")
        if not weather or weather == "未知":
            return []

        if any(token in weather for token in ["雨", "雪", "台风", "雾", "冰雹"]):
            if any(token in weather for token in ["雷", "暴雨", "台风", "冰雹", "暴雪"]):
                advice = "先查看当地天气预警，户外活动建议改期或改为室内行程。"
            elif "雪" in weather or "冻雨" in weather:
                advice = "出发前确认道路通行情况，步行时留意积雪和结冰。"
            elif "雨" in weather:
                advice = "出门记得带伞。要在户外走较长时间，可以带件雨衣和一双防滑鞋。"
            else:
                advice = "当地有雾，出发前再确认能见度和道路通行情况。"
            return [
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="weather",
                    priority=0.9,
                    title="天气会影响出行体验",
                    content=advice,
                    reason=f"天气信息显示：{weather}。",
                    learning_tags=["short_walking", "weather_sensitive"],
                    source="weather_rule",
                )
            ]
        if "晴" in weather and "℃" in weather:
            return [
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="weather",
                    priority=0.58,
                    title="户外停留记得防晒",
                    content="如果要在户外走一段，出门前可以带上帽子和水。",
                    reason=f"天气信息显示：{weather}。",
                    learning_tags=["tourism", "weather_sensitive"],
                    source="weather_rule",
                )
            ]
        return []

    def _outing_cards(self, report: dict[str, Any], query: str, user_id: str, trip_id: str) -> list[dict[str, Any]]:
        name = report.get("destination_name") or ""
        activity = (report.get("intent") or {}).get("activity")
        if activity in {"徒步", "爬山"} or any(word in name + query for word in ("登山", "爬山", "徒步", "郊野径", "森林公园")):
            title = "先确认登山入口和返程时间"
            content = "出发前核对开放入口、步道公告和停车位置，给下山留足时间。这里的里程和用时只算车程，不含徒步。"
        elif activity == "露营" or "露营" in name:
            title, content = "先确认营地规则", "向营地确认是否需要预约、能否过夜和停车位置，再决定带哪些装备。"
        elif activity == "骑行":
            title, content = "先确认骑行起点", "这里显示的是车程。带车出发前，先确认绿道是否允许骑行和哪里方便停车。"
        elif "机场" in name or "火车站" in name or "高铁站" in name:
            title, content = "确认进站位置", "对照票面核对车站或航站楼，给下车、步行和安检单独留时间。"
        elif "公园" in name or "景区" in name or activity in {"赏花", "看海"}:
            title, content = "选好入口再出发", "先核对开放时间和入口位置。地图标出的景区中心可能离停车场还有一段步行距离。"
        else:
            return []
        return [self._card(
            user_id=user_id, trip_id=trip_id, card_type="poi", priority=0.85, title=title, content=content,
            reason=f"本次目的地：{name or activity}。", learning_tags=["arrival_planning", self._infer_scene(query)],
            source="poi_rule",
        )]

    def _time_cards(
        self,
        route_report: dict[str, Any],
        query: str,
        user_id: str,
        trip_id: str,
    ) -> list[dict[str, Any]]:
        eta = route_report.get("eta_minutes")
        if eta is None:
            return []

        urgent_tokens = ["赶", "预约", "上课", "开会", "高铁", "火车", "飞机", "接人", "面试"]
        if any(token in query for token in urgent_tokens):
            return [
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="time",
                    priority=0.84,
                    title="建议提前出发",
                    content=f"当前预计 {eta} 分钟到达。考虑停车、等电梯或进站安检，建议至少额外预留 10 分钟。",
                    reason="用户需求中包含赶时间或预约类场景。",
                    learning_tags=["time_buffer", self._infer_scene(query)],
                    source="time_rule",
                    expected_impact={"buffer_minutes": 10},
                )
            ]
        if float(eta) >= 45:
            return [
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="time",
                    priority=0.62,
                    title="行程较长，建议留出缓冲",
                    content=f"这趟预计 {eta} 分钟，途中路况变化空间较大，建议预留一点机动时间。",
                    reason="预计耗时超过 45 分钟。",
                    learning_tags=["time_buffer", "daily"],
                    source="time_rule",
                    expected_impact={"buffer_minutes": 10},
                )
            ]
        return []

    def _poi_cards(
        self,
        route_report: dict[str, Any],
        query: str,
        user_id: str,
        trip_id: str,
    ) -> list[dict[str, Any]]:
        rating = self._destination_rating(route_report)
        if rating and rating >= 4.5:
            destination_name = route_report.get("destination_name") or "目的地"
            return [
                self._card(
                    user_id=user_id,
                    trip_id=trip_id,
                    card_type="poi",
                    priority=0.7,
                    title="目的地评分不错",
                    content=f"{destination_name} 评分约 {rating:.1f}，适合作为优先目的地。",
                    reason="路线结果包含较高的 POI 评分。",
                    learning_tags=["high_rating_poi", self._infer_scene(query)],
                    source="poi_rule",
                )
            ]
        return []

    def _destination_rating(self, route_report: dict[str, Any]) -> float | None:
        rating = route_report.get("destination_rating")
        pois = route_report.get("pois") or []
        if rating is None:
            for poi in pois:
                if isinstance(poi, dict) and poi.get("role") == "destination":
                    rating = poi.get("rating")
                    break
        try:
            return float(rating)
        except (TypeError, ValueError):
            return None

    def _infer_scene(self, query: str) -> str:
        text = query or ""
        if any(token in text for token in ["上班", "通勤", "公司", "下班"]):
            return "commute"
        if any(token in text for token in ["景点", "公园", "旅游", "玩", "逛", "徒步", "登山", "爬山", "露营", "看海", "赏花"]):
            return "tourism"
        if any(token in text for token in ["学校", "校园", "宿舍", "食堂", "图书馆"]):
            return "campus"
        if any(token in text for token in ["开车", "导航", "车", "停车"]):
            return "vehicle"
        return "daily"

    def _card(
        self,
        user_id: str,
        trip_id: str,
        card_type: str,
        priority: float,
        title: str,
        content: str,
        reason: str,
        learning_tags: list[str],
        source: str,
        expected_impact: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        seed = f"{trip_id}:{card_type}:{title}"
        suggestion_id = "sg_" + hashlib.md5(seed.encode("utf-8")).hexdigest()[:10]
        return {
            "suggestion_id": suggestion_id,
            "user_id": user_id,
            "trip_id": trip_id,
            "type": card_type,
            "priority": round(priority, 4),
            "title": title,
            "content": content,
            "reason": reason,
            "expected_impact": expected_impact or {},
            "actions": ["accept", "dismiss"],
            "learning_tags": [tag for tag in learning_tags if tag],
            "source": source,
        }

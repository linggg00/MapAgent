from __future__ import annotations

import hashlib
import os
import re
import urllib.parse
from collections import OrderedDict
from concurrent.futures import Future, TimeoutError
from copy import deepcopy
from math import isfinite
from threading import Lock
from time import monotonic
from typing import Any

import httpx

from schemas.dag_model import EnvironmentSnapshot, ExecutionPlan, PlanningDAG, RouteSegment
from schemas.request import RoutePlanRequest
from services.route_selection import nonnegative_number, rank_route_candidates


class RoutePlanningUnavailable(RuntimeError):
    pass


RouteQuery = tuple[str, str, tuple[str, ...], int]


class AmapClient:
    ROUTE_CACHE_TTL = 20.0
    ROUTE_CACHE_LIMIT = 128

    def __init__(self, api_key: str | None = None, timeout: float = 10.0) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("AMAP_API_KEY", "")
        self.http_client: httpx.Client | None = None
        self.timeout = min(timeout, 10.0) if isfinite(timeout) and timeout > 0 else 10.0
        self._route_lock = Lock()
        self._route_cache: OrderedDict[RouteQuery, tuple[float, list[dict[str, Any]]]] = OrderedDict()
        self._route_inflight: dict[RouteQuery, Future[list[dict[str, Any]]]] = {}
        self._poi_cache: OrderedDict[tuple, tuple[float, list[dict[str, Any]]]] = OrderedDict()

    def _get(self, url: str, **kwargs: Any) -> httpx.Response:
        # The web service owns the connection pool. Standalone callers need no setup.
        # trust_env=False keeps amap calls direct, immune to local proxy env vars.
        if self.http_client is not None:
            return self.http_client.get(url, **kwargs)
        return httpx.get(url, trust_env=False, **kwargs)

    def _cached_pois(self, key: tuple) -> list[dict[str, Any]] | None:
        with self._route_lock:
            cached = self._poi_cache.get(key)
            if cached and monotonic() - cached[0] < 60:
                return deepcopy(cached[1])
        return None

    def _remember_pois(self, key: tuple, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if candidates:
            with self._route_lock:
                self._poi_cache[key] = (monotonic(), deepcopy(candidates))
                self._poi_cache.move_to_end(key)
                if len(self._poi_cache) > 128:
                    self._poi_cache.popitem(last=False)
        return candidates

    def get_environment_snapshot(self, request: RoutePlanRequest) -> EnvironmentSnapshot:
        if request.use_mock_data or not self.api_key:
            return self._mock_environment(request)
        try:
            return self._live_environment(request)
        except Exception as exc:
            fallback = self._mock_environment(request)
            fallback.warnings.append(f"高德实时接口不可用，已回退到 mock 环境：{exc}")
            return fallback

    def build_execution_plan(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        dag: PlanningDAG,
        reflection_context: str | None = None,
        strategy_override: str | int | None = None,
    ) -> ExecutionPlan:
        strategy = self._choose_strategy(request, environment, reflection_context)
        if isinstance(strategy_override, str) and strategy_override:
            strategy = strategy_override
        if request.use_mock_data:
            return self._build_mock_execution_plan(request, environment, dag, reflection_context, strategy)
        if not self.api_key:
            raise RoutePlanningUnavailable("高德驾车算路服务尚未配置。")

        origin = request.extra.get("current_gps") or self._ensure_coord(request.start)
        resolved_destination = request.extra.get("resolved_destination") or {}
        destination = resolved_destination.get("location") or self._ensure_coord(request.destination)
        if not origin or not destination:
            raise RoutePlanningUnavailable("起点或目的地未解析到可用坐标。")

        waypoint_names = self._requested_waypoint_names(request)
        resolved_waypoints = request.extra.get("resolved_waypoints") or []
        if max(len(waypoint_names), len(resolved_waypoints)) > 16:
            raise RoutePlanningUnavailable("驾车路线最多支持 16 个途经点。")
        if resolved_waypoints:
            if len(resolved_waypoints) < len(waypoint_names):
                raise RoutePlanningUnavailable("部分指定途经点未解析到可用坐标。")
            waypoints = [point.get("location", "") if isinstance(point, dict) else "" for point in resolved_waypoints]
        else:
            waypoints = []
            for point in waypoint_names:
                coord = point if self._is_coord(point) else self._search_along_route(origin, destination, point)
                waypoints.append(coord or self._ensure_coord(point))
        provider_strategy = strategy_override if isinstance(strategy_override, int) else 10
        try:
            candidates = self.get_driving_route_candidates(origin, destination, waypoints, provider_strategy)
        except ValueError as exc:
            raise RoutePlanningUnavailable(str(exc)) from exc
        eligible = [candidate for candidate in candidates if candidate["restriction"] != 1]
        ranked = rank_route_candidates(eligible, request.extra.get("route_preference") or strategy)
        if not ranked:
            raise RoutePlanningUnavailable("高德未返回可用的驾车路线。")
        return self.execution_plan_from_route(request, environment, ranked[0], strategy)

    @staticmethod
    def _requested_waypoint_names(request: RoutePlanRequest) -> list[str]:
        points = request.extra.get("waypoints") or []
        if isinstance(points, str):
            points = re.split(r"[;；、，]", points)
        if not isinstance(points, list):
            return []
        return [point.strip() for point in points if isinstance(point, str) and point.strip()]

    def execution_plan_from_route(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        route: dict[str, Any],
        strategy: str,
    ) -> ExecutionPlan:
        distance_m = route.get("distance_m")
        distance_km = distance_m / 1000 if distance_m is not None else route["distance_km"]
        duration_s = route.get("duration_s")
        minutes = duration_s / 60 if duration_s is not None else route["eta_minutes"]
        route_steps = [
            RouteSegment(mode="driving", speed_limit_kmh=environment.speed_cap_kmh, **step)
            for step in route.get("route_steps", [])
        ]
        return ExecutionPlan(
            strategy=strategy,
            mode="driving",
            route_steps=route_steps,
            estimated_distance_km=distance_km,
            estimated_minutes=minutes,
            average_speed_kmh=distance_km / (minutes / 60) if minutes else 0.0,
            traffic_lights=route.get("traffic_lights"),
            route_source="amap",
            waypoints=route.get("waypoints", []),
            polyline=route.get("polyline", []),
        )

    def _build_mock_execution_plan(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        dag: PlanningDAG,
        reflection_context: str | None,
        strategy: str,
    ) -> ExecutionPlan:
        distance = self._apply_strategy_distance_multiplier(self._estimate_distance_km(request), strategy)
        speed_cap = self._strategy_speed_cap(strategy, request, environment)
        mode = self._choose_mode(request)
        requested_waypoints = self._requested_waypoint_names(request)
        generated_waypoints = self._build_waypoints(request, environment, reflection_context, strategy)
        waypoints = [point for point in generated_waypoints if point not in requested_waypoints]
        waypoints.extend(requested_waypoints)
        points = [request.start, *waypoints, request.destination]
        ratios = self._segment_ratios(len(points) - 1)
        route_steps = []
        for index, (start, end, ratio) in enumerate(zip(points, points[1:], ratios)):
            segment_distance = distance * ratio
            segment_speed = min(speed_cap, max(1.0, speed_cap - self._strategy_speed_decay(strategy) * index))
            segment_minutes = segment_distance / max(segment_speed, 1.0) * 60
            segment_minutes += self._segment_delay(environment, index, strategy)
            route_steps.append(RouteSegment(
                from_name=start,
                to_name=end,
                mode=mode,
                distance_km=round(segment_distance, 1),
                eta_minutes=round(segment_minutes, 1),
                speed_limit_kmh=segment_speed,
                instruction=self._build_instruction(start, end, request, environment),
                warnings=self._build_segment_warnings(request, environment, end),
            ))
        minutes = sum(step.eta_minutes for step in route_steps)
        return ExecutionPlan(
            strategy=strategy,
            mode=mode,
            route_steps=route_steps,
            estimated_distance_km=distance,
            estimated_minutes=round(minutes, 1),
            average_speed_kmh=round(distance / (minutes / 60), 1) if minutes else 0.0,
            estimated_cost=self._estimate_cost(distance, request.vehicle_type),
            checks=self._build_checks(request, environment, dag, waypoints),
            route_source="mock",
        )

    def list_candidate_strategies(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        reflection_context: str | None = None,
    ) -> list[str]:
        candidates = [self._choose_strategy(request, environment, reflection_context), "balanced"]
        if environment.speed_cap_kmh <= 45:
            candidates.append("weather_safe")
        if request.arrival_deadline_minutes is not None:
            candidates.append("priority_time_with_explicit_risk_control")
        if request.vehicle_type == "ev" or environment.factbook.get("remaining_range_km") is not None:
            candidates.append("energy_saving_with_refuel_check")
        if request.vehicle_type in {"truck", "hazmat_truck"} or request.cargo_type:
            candidates.append("compliance_first")
        if request.vehicle_type in {"ambulance", "rescue_vehicle"}:
            candidates.append("rescue_first")
        if environment.factbook.get("prefer_smooth_drive"):
            candidates.append("passenger_comfort")

        deduped: list[str] = []
        for strategy in candidates:
            if strategy not in deduped:
                deduped.append(strategy)
        return deduped

    def _live_environment(self, request: RoutePlanRequest) -> EnvironmentSnapshot:
        start_geo = self._geocode(request.start)
        end_geo = self._geocode(request.destination)
        weather_text = "未知"
        notes: list[str] = []
        factbook = self._extract_request_facts(request)

        if start_geo and start_geo.get("adcode"):
            weather_text = self._weather(start_geo["adcode"])
            notes.append(f"已获取 {request.start} 所在城市实时天气")

        speed_cap = self._weather_speed_cap(weather_text, request.scene)
        factbook["start_geocode"] = start_geo
        factbook["end_geocode"] = end_geo

        return EnvironmentSnapshot(
            source="amap",
            weather=weather_text,
            temperature_c=factbook.get("temperature_c"),
            visibility_km=factbook.get("visibility_km", 10.0),
            speed_cap_kmh=speed_cap,
            closed_roads=self._extract_closures(request.scene),
            restricted_zones=self._extract_restricted_zones(request),
            available_facilities=self._default_facilities(request),
            warnings=notes + self._scene_warnings(request),
            factbook=factbook,
        )

    def _mock_environment(self, request: RoutePlanRequest) -> EnvironmentSnapshot:
        text = self._joined_text(request)
        weather = "晴"
        temperature = 22.0
        visibility = 15.0
        speed_cap = 90.0
        warnings: list[str] = []

        if any(keyword in text for keyword in ["暴雪", "冻雨", "结冰"]):
            weather = "暴雪/结冰"
            temperature = -8.0
            visibility = 0.6
            speed_cap = 40.0
            warnings.extend(["存在路面结冰风险", "建议提高安全冗余时间"])
        elif any(keyword in text for keyword in ["暴雨", "积水"]):
            weather = "暴雨"
            temperature = 18.0
            visibility = 2.0
            speed_cap = 50.0
            warnings.extend(["低洼路段可能积水", "部分匝道可能临时封闭"])
        elif any(keyword in text for keyword in ["台风", "龙卷风", "强风"]):
            weather = "强风/台风"
            temperature = 24.0
            visibility = 4.0
            speed_cap = 45.0
            warnings.extend(["高架和跨海路段风险较高", "建议避开沿海开放路段"])
        elif any(keyword in text for keyword in ["地震", "泥石流", "落石", "山洪"]):
            weather = "灾害态势"
            temperature = 16.0
            visibility = 5.0
            speed_cap = 35.0
            warnings.extend(["道路可用性不稳定", "需持续规避次生灾害区域"])
        elif any(keyword in text for keyword in ["大雾", "低能见度"]):
            weather = "浓雾"
            temperature = 12.0
            visibility = 0.3
            speed_cap = 30.0
            warnings.extend(["能见度极低", "建议优先选择熟悉、宽阔主路"])

        factbook = self._extract_request_facts(request)

        return EnvironmentSnapshot(
            source="mock",
            weather=weather,
            temperature_c=temperature,
            visibility_km=visibility,
            speed_cap_kmh=speed_cap,
            closed_roads=self._extract_closures(request.scene),
            restricted_zones=self._extract_restricted_zones(request),
            available_facilities=self._default_facilities(request),
            warnings=warnings + self._scene_warnings(request),
            factbook=factbook,
        )

    def _extract_request_facts(self, request: RoutePlanRequest) -> dict[str, Any]:
        text = self._joined_text(request)
        facts: dict[str, Any] = {}

        remaining_range = self._extract_number(r"续航(?:仅|还有|剩余)?\s*(\d+(?:\.\d+)?)\s*km", text)
        if remaining_range is None:
            remaining_range = self._extract_number(r"剩余(?:电量)?(?:续航)?\s*(\d+(?:\.\d+)?)\s*km", text)
        if remaining_range is not None:
            facts["remaining_range_km"] = remaining_range

        deadline_hours = self._extract_number(r"(\d+(?:\.\d+)?)\s*小时(?:内|后)", text)
        if request.arrival_deadline_minutes is None and deadline_hours is not None and "小时内" in text:
            request.arrival_deadline_minutes = int(deadline_hours * 60)

        vehicle_weight = self._extract_number(r"(\d+(?:\.\d+)?)\s*吨(?:重|载|房车|卡车|货车)?", text)
        if vehicle_weight is not None and request.vehicle_type in {"truck", "hazmat_truck", "rescue_vehicle"}:
            facts["vehicle_weight_tons"] = vehicle_weight

        bridge_limit = self._extract_number(r"限重\s*(\d+(?:\.\d+)?)\s*吨", text)
        if bridge_limit is not None:
            facts["bridge_weight_limit_tons"] = bridge_limit

        vehicle_height = self._extract_number(r"(\d+(?:\.\d+)?)\s*米(?:高|车高)?", text)
        if vehicle_height is not None:
            facts["vehicle_height_m"] = vehicle_height

        height_limit = self._extract_number(r"限高\s*(\d+(?:\.\d+)?)\s*米", text)
        if height_limit is not None:
            facts["height_limit_m"] = height_limit

        facts["need_indoor_charge"] = "室内" in text or "恒温快充" in text
        facts["need_rescue_priority"] = any(keyword in text for keyword in ["救援", "抢救", "救护", "急诊"])
        facts["avoid_residential"] = any(keyword in text for keyword in ["居民区", "水源保护地"])
        facts["prefer_smooth_drive"] = request.passengers.elderly > 0 or request.passengers.children > 0 or "平稳" in text
        return facts

    def _extract_closures(self, scene: str) -> list[str]:
        matches = re.findall(r"([\u4e00-\u9fa5A-Za-z0-9]+(?:高速|桥|隧道|高架|路段|片区|区域))", scene)
        result = []
        for item in matches:
            if any(keyword in scene for keyword in ["封闭", "封控", "管制", "禁行"]) and item not in result:
                result.append(item)
        return result[:5]

    def _extract_restricted_zones(self, request: RoutePlanRequest) -> list[str]:
        zones = []
        text = self._joined_text(request)
        keywords = ["居民区", "学校周边", "水源保护地", "沿海片区", "高层玻璃幕墙路段", "泥石流预警区"]
        for keyword in keywords:
            if keyword in text:
                zones.append(keyword)
        return zones

    def _default_facilities(self, request: RoutePlanRequest) -> list[str]:
        facilities: list[str] = []
        if request.vehicle_type == "ev" or "充电" in self._joined_text(request):
            facilities.extend(["室内恒温快充站", "地库补能站"])
        if request.vehicle_type in {"truck", "hazmat_truck"} or request.cargo_type:
            facilities.extend(["危化品检查站", "合规补给站"])
        if request.vehicle_type in {"ambulance", "rescue_vehicle"}:
            facilities.extend(["应急绿色通道", "联动调度点"])
        return facilities

    def _choose_strategy(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        reflection_context: str | None,
    ) -> str:
        goals = set(request.goals)
        if reflection_context and "时限" in reflection_context and "仍不满足" in reflection_context:
            return "priority_time_with_explicit_risk_control"
        if "rescue_priority" in goals or request.vehicle_type in {"ambulance", "rescue_vehicle"}:
            return "rescue_first"
        if request.vehicle_type == "ev":
            return "energy_saving_with_refuel_check"
        if request.vehicle_type in {"truck", "hazmat_truck"}:
            return "compliance_first"
        if environment.speed_cap_kmh <= 45:
            return "weather_safe"
        if "smoothest" in goals:
            return "passenger_comfort"
        return "balanced"

    def _choose_mode(self, request: RoutePlanRequest) -> str:
        if request.vehicle_type == "hazmat_truck":
            return "truck"
        if request.prefer_modes:
            return request.prefer_modes[0]
        if request.vehicle_type == "public_transit":
            return "transit"
        return "driving"

    def _estimate_distance_km(self, request: RoutePlanRequest) -> float:
        text = f"{request.start}->{request.destination}"
        digest = hashlib.md5(text.encode("utf-8")).hexdigest()
        base = int(digest[:6], 16) % 180 + 20
        if any(keyword in self._joined_text(request) for keyword in ["机场", "高铁", "医院", "救援"]):
            base += 12
        if request.vehicle_type in {"truck", "hazmat_truck"}:
            base += 18
        return float(base)

    def _apply_strategy_distance_multiplier(self, distance_km: float, strategy: str) -> float:
        multipliers = {
            "balanced": 1.0,
            "weather_safe": 1.08,
            "rescue_first": 0.94,
            "priority_time_with_explicit_risk_control": 0.92,
            "energy_saving_with_refuel_check": 1.03,
            "compliance_first": 1.1,
            "passenger_comfort": 1.05,
        }
        return round(distance_km * multipliers.get(strategy, 1.0), 1)

    def _strategy_speed_cap(
        self,
        strategy: str,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
    ) -> float:
        base_speed = min(environment.speed_cap_kmh, self._vehicle_speed_cap(request.vehicle_type))
        multiplier = {
            "balanced": 0.97,
            "weather_safe": 0.82,
            "rescue_first": 1.0,
            "priority_time_with_explicit_risk_control": 1.08,
            "energy_saving_with_refuel_check": 0.9,
            "compliance_first": 0.86,
            "passenger_comfort": 0.8,
        }.get(strategy, 0.95)
        return round(min(base_speed * multiplier, environment.speed_cap_kmh), 1)

    def _vehicle_speed_cap(self, vehicle_type: str) -> float:
        caps = {
            "sedan": 100.0,
            "suv": 95.0,
            "truck": 80.0,
            "hazmat_truck": 70.0,
            "ambulance": 100.0,
            "rescue_vehicle": 85.0,
            "ev": 95.0,
            "public_transit": 60.0,
        }
        return caps.get(vehicle_type, 80.0)

    def _build_waypoints(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        reflection_context: str | None,
        strategy: str,
    ) -> list[str]:
        points: list[str] = []
        facts = environment.factbook

        if request.vehicle_type == "ev" and (
            facts.get("need_indoor_charge")
            or facts.get("remaining_range_km", 9999) < self._estimate_distance_km(request) * 0.8
        ):
            points.append("室内恒温快充站")

        if request.vehicle_type in {"truck", "hazmat_truck"} or request.cargo_type:
            points.append("合规绕行通道")

        if facts.get("prefer_smooth_drive"):
            points.append("平稳通行走廊")

        if environment.closed_roads:
            points.append("受控绕行节点")

        if strategy == "weather_safe":
            points.append("低风险主路走廊")
        if strategy == "rescue_first":
            points.insert(0, "应急绿色通道")
        if strategy == "priority_time_with_explicit_risk_control":
            points.insert(0, "快速放行节点")
        if strategy == "passenger_comfort":
            points.append("平稳通行走廊")
        if strategy == "compliance_first":
            points.append("危化品检查站")

        if reflection_context and "补能" in reflection_context and "室内恒温快充站" not in points:
            points.insert(0, "室内恒温快充站")

        deduped: list[str] = []
        for point in points:
            if point not in deduped:
                deduped.append(point)
        return deduped[:3]

    def _segment_ratios(self, segment_count: int) -> list[float]:
        if segment_count <= 1:
            return [1.0]
        if segment_count == 2:
            return [0.45, 0.55]
        if segment_count == 3:
            return [0.32, 0.28, 0.40]
        return [1 / segment_count] * segment_count

    def _strategy_speed_decay(self, strategy: str) -> float:
        return {
            "balanced": 3.0,
            "weather_safe": 2.0,
            "rescue_first": 2.5,
            "priority_time_with_explicit_risk_control": 2.0,
            "energy_saving_with_refuel_check": 2.5,
            "compliance_first": 2.0,
            "passenger_comfort": 1.5,
        }.get(strategy, 3.0)

    def _segment_delay(self, environment: EnvironmentSnapshot, index: int, strategy: str) -> float:
        closure_penalty = min(len(environment.closed_roads) * 4.0, 18.0)
        warning_penalty = min(len(environment.warnings) * 1.5, 10.0)
        strategy_delta = {
            "balanced": 0.0,
            "weather_safe": 4.0,
            "rescue_first": -2.0,
            "priority_time_with_explicit_risk_control": -4.0,
            "energy_saving_with_refuel_check": 3.0,
            "compliance_first": 4.0,
            "passenger_comfort": 2.0,
        }.get(strategy, 0.0)
        return max(0.0, closure_penalty + warning_penalty + index * 2.0 + strategy_delta)

    def _build_instruction(
        self,
        start: str,
        end: str,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
    ) -> str:
        if "快充站" in end:
            return f"从{start}行驶至{end}补能，优先使用室内可用桩位。"
        if "合规绕行通道" in end:
            return f"从{start}切入{end}，避开限重、限高及敏感区域。"
        if "危化品检查站" in end:
            return f"从{start}前往{end}复核载荷与禁行条件，再继续通行。"
        if "应急绿色通道" in end:
            return f"从{start}进入{end}，争取联动放行和更短救援路径。"
        if "快速放行节点" in end:
            return f"从{start}经{end}压缩等待时间，但仍需遵守当前天气限速。"
        if "低风险主路走廊" in end:
            return f"从{start}转入{end}，优先宽阔主路并降低灾害暴露。"
        if "平稳通行走廊" in end:
            return f"从{start}进入{end}，减少急刹和频繁并线。"
        if "受控绕行节点" in end:
            return f"从{start}绕开封闭路段，经{end}继续前往目标。"
        return f"从{start}前往{end}，按当前 {environment.weather} 场景控制车速。"

    def _build_segment_warnings(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        end: str,
    ) -> list[str]:
        warnings = list(environment.warnings[:2])
        if request.vehicle_type == "hazmat_truck":
            warnings.append("危化品运输请避开人员密集区并保持冗余制动距离")
        if "快充站" in end:
            warnings.append("补能前确认桩体可用且环境温度满足安全范围")
        if "快速放行节点" in end:
            warnings.append("压缩时间目标不代表可以突破安全限速")
        return warnings[:3]

    def _estimate_cost(self, distance_km: float, vehicle_type: str) -> float:
        rate = {
            "sedan": 0.95,
            "suv": 1.1,
            "truck": 2.3,
            "hazmat_truck": 2.8,
            "ambulance": 1.5,
            "rescue_vehicle": 1.7,
            "ev": 0.55,
            "public_transit": 0.3,
        }.get(vehicle_type, 1.0)
        return round(distance_km * rate, 1)

    def _build_checks(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        dag: PlanningDAG,
        waypoints: list[str],
    ) -> list[str]:
        checks = [f"DAG 节点数：{len(dag.nodes)}", f"环境源：{environment.source}", f"天气限速上限：{environment.speed_cap_kmh} km/h"]
        if environment.closed_roads:
            checks.append(f"已规避封闭路段：{'、'.join(environment.closed_roads)}")
        if environment.restricted_zones:
            checks.append(f"已标记敏感区域：{'、'.join(environment.restricted_zones)}")
        if waypoints:
            checks.append(f"规划附加节点：{'、'.join(waypoints)}")
        if request.cargo_type:
            checks.append(f"货物类型：{request.cargo_type}")
        if request.vehicle_type == "hazmat_truck":
            checks.append("危化品合规：已要求避开敏感区域并保留专用绕行通道")
        return checks

    def _build_navigation_link(
        self,
        request: RoutePlanRequest,
        environment: EnvironmentSnapshot,
        mode: str,
    ) -> str:
        start_geo = environment.factbook.get("start_geocode")
        end_geo = environment.factbook.get("end_geocode")
        if start_geo and end_geo and start_geo.get("location") and end_geo.get("location"):
            from_loc = start_geo["location"]
            to_loc = end_geo["location"]
            return (
                "https://uri.amap.com/navigation?"
                f"from={from_loc},{urllib.parse.quote(request.start)}&"
                f"to={to_loc},{urllib.parse.quote(request.destination)}&"
                f"mode={'car' if mode in {'driving', 'truck'} else 'walk'}&src=MapAgent"
            )
        return (
            "mock://navigation?"
            f"start={urllib.parse.quote(request.start)}&"
            f"destination={urllib.parse.quote(request.destination)}&"
            f"mode={urllib.parse.quote(mode)}"
        )

    def _joined_text(self, request: RoutePlanRequest) -> str:
        return " ".join(
            [
                request.start,
                request.destination,
                request.scene,
                request.user_request,
                " ".join(request.hard_constraints),
                " ".join(request.soft_constraints),
                request.cargo_type or "",
            ]
        )

    def _extract_number(self, pattern: str, text: str) -> float | None:
        match = re.search(pattern, text)
        if not match:
            return None
        return float(match.group(1))

    def _scene_warnings(self, request: RoutePlanRequest) -> list[str]:
        text = self._joined_text(request)
        warnings = []
        if "限高" in text:
            warnings.append("存在限高约束，请确认通道净空")
        if "限重" in text:
            warnings.append("存在限重约束，请确认桥梁承载")
        if "学校" in text:
            warnings.append("学校周边建议降低车速并控制鸣笛")
        return warnings

    def search_origins(self, keyword: str) -> list[dict[str, str]]:
        """Search nationwide: the starting point need not be near the current GPS fix."""
        if not self.api_key:
            raise RoutePlanningUnavailable("地图服务尚未配置，暂时不能搜索起点。")

        def lookup(path: str, **params: Any) -> dict:
            try:
                response = self._get(f"https://restapi.amap.com/v3/{path}",
                                     params={"key": self.api_key, **params}, timeout=min(self.timeout, 5))
                response.raise_for_status()
                data = response.json()
            except (httpx.HTTPError, ValueError):
                raise RoutePlanningUnavailable("起点搜索暂时不可用，请稍后重试。") from None
            if not isinstance(data, dict) or str(data.get("status")) != "1":
                raise RoutePlanningUnavailable("起点搜索暂时不可用，请稍后重试。")
            return data

        results: OrderedDict[str, dict[str, str]] = OrderedDict()
        payload = lookup("place/text", keywords=keyword, offset=5, page=1, extensions="base")
        for poi in payload.get("pois") or []:
            if not isinstance(poi, dict) or not self._is_coord(poi.get("location")):
                continue
            name = poi.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            address = ""
            for field in ("pname", "cityname", "adname", "address"):
                part = poi.get(field)
                if isinstance(part, str) and part and part not in address:
                    address += part
            coord = self._format_route_coordinate(poi["location"])
            results.setdefault(coord, {"name": name, "address": address, "location": coord})

        # A street number may not have its own named POI.
        if not results or re.search(r"\d+\s*号", keyword):
            try:
                addresses = lookup("geocode/geo", address=keyword).get("geocodes") or []
            except RoutePlanningUnavailable:
                if not results:
                    raise
                addresses = []
            for item in addresses:
                if not isinstance(item, dict) or not self._is_coord(item.get("location")):
                    continue
                address = item.get("formatted_address")
                if not isinstance(address, str) or not address or item.get("level") in ("省", "市", "区县"):
                    continue
                coord = self._format_route_coordinate(item["location"])
                results.setdefault(coord, {"name": keyword, "address": address, "location": coord})
                results.move_to_end(coord, last=False)
                break
        return list(results.values())[:5]

    def _geocode(self, place: str, city_hint: str = "") -> dict | None:
        """
        高德 POI 关键字搜索 API + 智能仲裁算法
        """
        if not self.api_key:
            return None
            
        print(f"[amap] 底层触发 POI 检索：正在精准搜索 '{place}'...")
        
        # 使用 POI 搜索接口 (place/text)
        url = "https://restapi.amap.com/v3/place/text"
        params = {
            "keywords": place,
            "key": self.api_key,
            "offset": 5,      # 【关键】多拿几个结果（前5个），方便我们的仲裁算法筛选
            "page": 1,
            "extensions": "base"
        }
        
        # 如果有城市提示，加上约束
        if city_hint:
            params["city"] = city_hint

        try:
            response = httpx.get(url, params=params, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
            
            pois = payload.get("pois") or []
            if not pois:
                return None
           
            import re
            core_kw = re.sub(r'^(.*?省|.*?市|.*?区|.*?县)', '', place).strip()
            
            # 【🛡️ 终极防弹衣】：如果用户输入的就是纯地名（剔除后变为空），则还原
            if not core_kw:
                core_kw = place
            # 遍历高德给的列表（前5个），自己做二次筛选
            for poi in pois:
                name = poi.get("name", "")
                address = poi.get("address", "")
                
                # 规则 1：如果用户明确指明了校区，强制匹配
                if "北校区" in core_kw or "北校园" in core_kw:
                    if "北" in name or "北" in address:
                        best_poi = poi
                        break
                elif "东校区" in core_kw or "东校园" in core_kw:
                    if "东" in name or "东" in address:
                        best_poi = poi
                        break
                elif "南校区" in core_kw or "南校园" in core_kw:
                    if "南" in name or "南" in address:
                        best_poi = poi
                        break
                # 规则 2：如果是完美包含关系，优先采纳
                elif core_kw in name:
                    best_poi = poi
                    break

            print(f"[amap] POI智能仲裁: 目标[{core_kw}] | 高德首推[{pois[0].get('name')}] | 系统纠正为[{best_poi.get('name')}]")
            
            return {
                "location": best_poi.get("location"),
                "formatted_address": best_poi.get("name") + " (" + best_poi.get("address", "") + ")",
                "adcode": best_poi.get("adcode"),
            }
        except Exception as e:
            print(f"[warn] POI 搜索失败: {e}")
            return None
    def _is_coord(self, text: str) -> bool:
        """判断传入的地址是否已经是精准的经纬度"""
        return self._coordinate_values(text) is not None

    def _ensure_coord(self, place: str) -> str:
        """核心组件：如果是文字地名，底层自动调用高德将其转换为经纬度"""
        if not place or place in ["默认起点", "默认终点"]:
            return ""
        if self._is_coord(place):
            return place
        
        print(f"[amap] 底层触发地理编码：正在将 '{place}' 转换为坐标...")
        geo = self._geocode(place)
        if geo and geo.get("location"):
            return geo["location"]
        return ""

    def convert_coord_from_gps(self, location: str) -> str:
        if not self.api_key or not location:
            raise RoutePlanningUnavailable('坐标转换服务尚未配置。')

        try:
            response = self._get(
                "https://restapi.amap.com/v3/assistant/coordinate/convert",
                params={"key": self.api_key, "locations": location, "coordsys": "gps"},
                timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("status") == "1" and payload.get("locations"):
                return payload["locations"]
        except (httpx.HTTPError, ValueError):
            pass
        raise RoutePlanningUnavailable('起点坐标转换失败，请重试或填写高德坐标。')

    def reverse_geocode(self, location: str, *, timeout: float | None = None) -> dict[str, Any]:
        if not self.api_key or not location:
            return {"location": location, "formatted_address": ""}

        try:
            response = self._get(
                "https://restapi.amap.com/v3/geocode/regeo",
                params={"key": self.api_key, "location": location, "extensions": "base"},
                timeout=timeout or self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
            regeocode = payload.get("regeocode") or {}
            return {
                "location": location,
                "formatted_address": regeocode.get("formatted_address", ""),
                "address_component": regeocode.get("addressComponent") or {},
            }
        except Exception:
            return {"location": location, "formatted_address": ""}

    def _weather(self, adcode: str) -> str:
        if not self.api_key:
            return "未知"
        response = httpx.get(
            "https://restapi.amap.com/v3/weather/weatherInfo",
            params={"city": adcode, "key": self.api_key, "extensions": "base"},
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        forecasts = payload.get("lives") or []
        if not forecasts:
            return "未知"
        return forecasts[0].get("weather", "未知")

    def _weather_speed_cap(self, weather_text: str, scene_text: str) -> float:
        text = f"{weather_text} {scene_text}"
        if any(keyword in text for keyword in ["暴雪", "冻雨", "结冰"]):
            return 40.0
        if any(keyword in text for keyword in ["暴雨", "台风", "强风"]):
            return 50.0
        if any(keyword in text for keyword in ["大雾", "低能见度"]):
            return 30.0
        return 85.0
    def _search_along_route(self, origin_coord: str, dest_coord: str, keyword: str) -> str:
        """
        真正的沿途搜 API：只找顺路的店，绝不南辕北辙！
        """
        if not self.api_key or not origin_coord or not dest_coord or not keyword:
            return ""
            
        print(f"[amap] 启动沿途搜：正在为您寻找主路线周边的 '{keyword}'...")
        
        url = "https://restapi.amap.com/v3/place/route"
        params = {
            "key": self.api_key,
            "origin": origin_coord,
            "destination": dest_coord,
            "keywords": keyword,
            "strategy": 0, # 0表示距离优先（绕路最少）
            "range": 2000  # 搜索路线周边 2000 米范围内的店
        }
        
        try:
            response = httpx.get(url, params=params, timeout=self.timeout)
            response.raise_for_status()
            data = response.json()
            
            route_pois = data.get("route_poi") or []
            if not route_pois:
                print("[warn] 沿途 2000 米内没有找到该地标。")
                return ""
                
            # 拿到绕路最少的一家店的坐标
            best_poi = route_pois[0]
            poi_coord = best_poi.get("location")
            # 顺便看看高德到底找了哪家店
            poi_name = best_poi.get("name") 
            print(f"[amap] 成功找到顺路的店: {poi_name} ({poi_coord})")
            
            return poi_coord
        except Exception as e:
            print(f"[warn] 沿途搜调用失败: {e}")
            return ""
    def search_around_poi(self, center_coord: str, keyword: str, sortrule: str = "weight") -> str:
        """
        【原子工具 1：周边搜索】
        支持按距离(distance)或评分热度(weight)寻找最佳地点。
        """
        if not self.api_key or not center_coord:
            return ""
            
        print(f"[tool] 搜索 {center_coord} 周边 '{keyword}' (排序: {sortrule})...")
        
        url = "https://restapi.amap.com/v3/place/around"
        params = {
            "key": self.api_key,
            "location": center_coord,
            "keywords": keyword,
            # ==================================================
            # 🛡️ 破除结界：将 3000 改为 50000 (50公里)，支持跨区地标搜索
            # ==================================================
            "radius": 50000,       
            "sortrule": sortrule, 
            "offset": 1,
            "page": 1,
            "extensions": "base"
        }
        # ... 后面保持不变
        
        try:
            res = httpx.get(url, params=params, timeout=self.timeout)
            res.raise_for_status()
            pois = res.json().get("pois") or []
            if not pois:
                print("[warn] [工具调用] 未找到符合条件的地点。")
                return ""
                
            best_poi = pois[0]
            print(f"[tool] 锁定目标: {best_poi.get('name')} (距离: {best_poi.get('distance')}米)")
            return best_poi.get("location")
        except Exception as e:
            print(f"[warn] 周边搜索API异常: {e}")
            return ""

    def _format_poi_candidate(self, poi: dict[str, Any]) -> dict[str, Any]:
        distance_raw = poi.get("distance")
        distance_m = None
        if distance_raw not in [None, ""]:
            try:
                distance_m = int(float(distance_raw))
            except (TypeError, ValueError):
                distance_m = None
        biz_ext = poi.get("biz_ext") or {}
        rating = None
        if isinstance(biz_ext, dict) and biz_ext.get("rating") not in [None, "", []]:
            try:
                rating = float(biz_ext.get("rating"))
            except (TypeError, ValueError):
                rating = None
        return {
            "id": poi.get("id"),
            "name": poi.get("name", ""),
            "address": poi.get("address", "") or "",
            "location": poi.get("location", ""),
            "distance_m": distance_m,
            "rating": rating,
            "type": poi.get("type"),
            "adcode": poi.get("adcode") if isinstance(poi.get("adcode"), str) else "",
        }

    def _normalize_poi_keyword(self, keyword: str) -> str:
        normalized = (keyword or "").strip()
        normalized = re.sub(r"[，,。！？!?；;]", "", normalized)
        normalized = re.sub(r"评分(?:在)?\s*\d(?:\.\d)?\s*以上的?", "", normalized).strip()
        normalized = re.sub(r"(评分最高的?|高评分的?|评分较高的?)", "", normalized).strip()
        normalized = re.sub(r"(怎么走|如何走|怎么去|如何去|导航|路线|看病|就诊|挂号|看医生|看病去)$", "", normalized).strip()
        if re.search(r"(医院|卫生院|社康|社区健康服务中心|诊所)", normalized):
            normalized = re.sub(r"(看病|就诊|挂号|看医生|看病去)", "", normalized).strip()
        prefix_pattern = r"^(离我最近的|我附近的|附近最近的|最近的|附近|周边|就近|最近|我附近)"
        suffix_pattern = r"(最近的|附近|周边|最近)$"
        previous = None
        while previous != normalized:
            previous = normalized
            normalized = re.sub(prefix_pattern, "", normalized).strip()
            normalized = re.sub(suffix_pattern, "", normalized).strip()
        if re.fullmatch(r"(医院|卫生院|社康|社区健康服务中心|诊所).+", normalized) and any(
            token in normalized for token in ["医院", "卫生院", "社康", "诊所"]
        ):
            for token in ["医院", "卫生院", "社康", "诊所"]:
                if token in normalized:
                    normalized = token
                    break
        return normalized.strip()

    def _poi_keyword_aliases(self, keyword: str) -> list[str]:
        normalized = self._normalize_poi_keyword(keyword)
        alias_map = {
            "麦当劳": ["麦当劳", "mcdonald", "mcdonalds", "金拱门", "得来速"],
            "咖啡店": ["咖啡", "coffee", "cafe", "caf", "瑞幸", "luckin", "库迪", "星巴克"],
            "咖啡馆": ["咖啡", "coffee", "cafe", "caf", "瑞幸", "luckin", "库迪", "星巴克"],
            "面包店": ["面包", "烘焙", "烘培", "吐司", "bread", "bakery", "bake"],
            "烘焙店": ["面包", "烘焙", "烘培", "吐司", "bread", "bakery", "bake"],
            "蛋糕店": ["蛋糕", "甜品", "dessert", "cake", "烘焙", "面包"],
            "饭店": ["饭店", "餐厅", "餐馆", "美食", "restaurant"],
            "餐厅": ["饭店", "餐厅", "餐馆", "美食", "restaurant"],
            "餐馆": ["饭店", "餐厅", "餐馆", "美食", "restaurant"],
            "烤肉店": ["烤肉", "烧烤", "韩式烤肉", "自助烤肉", "bbq"],
            "火锅店": ["火锅", "串串", "麻辣烫", "冒菜"],
            "医院": ["医院", "综合医院", "专科医院", "卫生院", "社康中心", "社区健康服务中心"],
            "最近医院": ["医院", "综合医院", "专科医院", "卫生院", "社康中心", "社区健康服务中心"],
        }
        aliases = alias_map.get(normalized, [normalized])
        if self._looks_like_large_venue_keyword(normalized):
            aliases = [
                normalized,
                f"{normalized}停车场",
                f"{normalized}地下停车场",
                f"{normalized}入口",
                f"{normalized}出入口",
                f"{normalized}东门",
                f"{normalized}西门",
                f"{normalized}南门",
                f"{normalized}北门",
            ]
        deduped: list[str] = []
        for alias in aliases + [normalized]:
            lower_alias = alias.lower()
            if lower_alias and lower_alias not in deduped:
                deduped.append(lower_alias)
        return deduped

    def _looks_like_large_venue_keyword(self, keyword: str) -> bool:
        normalized = self._normalize_poi_keyword(keyword)
        venue_tokens = [
            "世界", "商场", "商城", "购物中心", "广场", "mall", "MALL",
            "公园", "景区", "乐园", "园区", "大学", "学院", "医院",
            "体育馆", "会展中心", "机场", "高铁站", "火车站",
        ]
        return any(token in normalized for token in venue_tokens)

    def _rank_large_venue_candidates(
        self,
        candidates: list[dict[str, Any]],
        keyword: str,
    ) -> list[dict[str, Any]]:
        normalized = self._normalize_poi_keyword(keyword)
        if not normalized or not self._looks_like_large_venue_keyword(normalized):
            return candidates

        access_tokens = ["停车场", "地下停车场", "入口", "出口", "出入口", "正门", "东门", "西门", "南门", "北门"]
        internal_shop_tokens = [
            "体验店", "旗舰店", "专卖店", "餐厅", "饭店", "咖啡", "茶", "烧烤", "火锅",
            "特斯拉", "水云间", "店", "馆",
        ]
        venue_type_tokens = ["购物服务", "商务住宅", "风景名胜", "科教文化", "医疗保健", "交通设施"]
        internal_type_tokens = ["餐饮服务", "汽车销售", "生活服务", "体育休闲服务"]

        def score(candidate: dict[str, Any]) -> tuple[float, int]:
            name = str(candidate.get("name", ""))
            address = str(candidate.get("address", ""))
            poi_type = str(candidate.get("type", ""))
            distance = candidate.get("distance_m")
            distance_m = distance if isinstance(distance, int) else 10**9

            value = 0.0
            if name == normalized:
                value += 120
            elif normalized and name.startswith(normalized):
                value += 90
            elif normalized and normalized in name:
                value += 70
            elif normalized and normalized in address:
                value += 45

            if any(token in name for token in access_tokens):
                value += 55
            if any(token in poi_type for token in venue_type_tokens):
                value += 25
            if any(token in name for token in internal_shop_tokens):
                value -= 45
            if any(token in poi_type for token in internal_type_tokens):
                value -= 25

            # Prefer usable nearby entrances/parking lots over far-away weak matches.
            value -= min(distance_m / 1000, 20)
            return (-value, distance_m)

        ranked = sorted(candidates, key=score)
        good = [
            item for item in ranked
            if self._normalize_poi_keyword(keyword) in str(item.get("name", ""))
            or self._normalize_poi_keyword(keyword) in str(item.get("address", ""))
        ]
        return good or ranked

    # 品类词 → 高德类型字段里的可匹配 token（用于泛化品类词的字面兜底）。
    # 用户说的"超市/咖啡馆/便利店"等品类词，真实 POI 名字里往往不含这些字
    # （如"盒马""罗森""华润万家"），需靠 type 字段的"超市/咖啡/便利店"等类型词命中。
    _POI_TYPE_TOKENS: dict[str, list[str]] = {
        "超市": ["超市", "便利店", "超级市场"],
        "便利店": ["超市", "便利店", "超级市场"],
        "咖啡馆": ["咖啡", "咖啡馆", "咖啡厅"],
        "咖啡店": ["咖啡", "咖啡馆", "咖啡厅"],
        "奶茶店": ["奶茶", "茶饮"],
        "药店": ["药店", "药房"],
        "火锅": ["火锅"],
        "银行": ["银行"],
        "加油站": ["加油站"],
        "充电站": ["充电站"],
    }

    def _filter_candidates_by_keyword(
        self,
        candidates: list[dict[str, Any]],
        keyword: str,
    ) -> list[dict[str, Any]]:
        aliases = self._poi_keyword_aliases(keyword)
        if not aliases:
            return candidates

        filtered: list[dict[str, Any]] = []
        for candidate in candidates:
            searchable = " ".join(
                [
                    str(candidate.get("name", "")),
                    str(candidate.get("address", "")),
                    str(candidate.get("type", "")),
                ]
            ).lower()
            if any(alias in searchable for alias in aliases):
                filtered.append(candidate)

        # 兜底1：餐饮品类词——按高德 type 的"餐饮服务"匹配。
        food_tokens = ["饭店", "餐厅", "餐馆", "美食", "烤肉", "烧烤", "火锅", "咖啡", "面包", "蛋糕", "甜品", "麦当劳"]
        if any(token in (keyword or "") for token in food_tokens):
            dining_candidates = [
                candidate
                for candidate in filtered
                if "餐饮服务" in str(candidate.get("type", ""))
            ]
            if dining_candidates:
                return dining_candidates

        # 兜底2：泛化品类词（超市/咖啡馆/便利店等）——当字面匹配结果为空时，
        # 改按高德 type 字段里的品类类型词匹配，避免"超市"把便利店/盒马等真实超市过滤光。
        normalized_kw = self._normalize_poi_keyword(keyword)
        type_tokens = self._POI_TYPE_TOKENS.get(normalized_kw)
        if type_tokens and not filtered:
            type_matched = [
                candidate
                for candidate in candidates
                if any(token in str(candidate.get("type", "")) for token in type_tokens)
            ]
            if type_matched:
                return type_matched

        return filtered

    def search_around_poi_candidates(
        self,
        center_coord: str,
        keyword: str,
        sortrule: str = "weight",
        limit: int = 5,
        radius: int = 50000,
        min_rating: float | None = None,
    ) -> list[dict[str, Any]]:
        if not self.api_key or not center_coord:
            return []

        cache_key = ('around', center_coord, keyword, sortrule, limit, radius, min_rating)
        cached = self._cached_pois(cache_key)
        if cached is not None:
            return cached
        deadline = monotonic() + 12

        url = "https://restapi.amap.com/v3/place/around"
        normalized_keyword = self._normalize_poi_keyword(keyword)
        try:
            is_large_venue = self._looks_like_large_venue_keyword(normalized_keyword or keyword)
            search_terms = self._poi_keyword_aliases(normalized_keyword or keyword)
            if normalized_keyword and normalized_keyword not in search_terms:
                search_terms.insert(0, normalized_keyword)

            seen: set[str] = set()
            candidates: list[dict[str, Any]] = []
            term_limit = 2
            for term in search_terms[:term_limit]:
                if monotonic() >= deadline:
                    break
                for page in range(1, 2):
                    params = {
                        "key": self.api_key,
                        "location": center_coord,
                        "keywords": term,
                        "radius": radius,
                        "sortrule": sortrule,
                        "offset": 20,
                        "page": page,
                        "extensions": "all",
                    }
                    res = self._get(url, params=params, timeout=min(self.timeout, max(.1, deadline - monotonic()), 6))
                    res.raise_for_status()
                    pois = res.json().get("pois") or []
                    if not pois:
                        break

                    for poi in pois:
                        if not poi.get("location"):
                            continue
                        candidate = self._format_poi_candidate(poi)
                        candidate_id = candidate.get("id") or candidate.get("location") or candidate.get("name")
                        if not candidate_id or candidate_id in seen:
                            continue
                        seen.add(candidate_id)
                        candidates.append(candidate)

                    if not is_large_venue and len(candidates) >= limit * 4:
                        break
                if self._filter_candidates_by_keyword(candidates, normalized_keyword or keyword):
                    break

            filtered = self._filter_candidates_by_keyword(candidates, normalized_keyword or keyword)
            filtered = self._rank_large_venue_candidates(filtered, normalized_keyword or keyword)
            if min_rating is not None:
                rated = [item for item in filtered if item.get("rating") is not None and item["rating"] >= min_rating]
                if rated:
                    filtered = rated
            if is_large_venue:
                pass
            elif sortrule == "rating":
                filtered.sort(
                    key=lambda item: (
                        -(item.get("rating") or 0),
                        item.get("distance_m") if item.get("distance_m") is not None else 10**9,
                    )
                )
            else:
                filtered.sort(
                    key=lambda item: item.get("distance_m")
                    if item.get("distance_m") is not None
                    else 10**9
                )
            return self._remember_pois(cache_key, filtered[:limit])
        except (httpx.HTTPError, TypeError, ValueError):
            raise RoutePlanningUnavailable('地图地点搜索暂时不可用，请稍后重试。') from None

    def search_along_route_candidates(
        self,
        origin_coord: str,
        dest_coord: str,
        keyword: str,
        limit: int = 5,
        search_range: int = 2000,
    ) -> list[dict[str, Any]]:
        if not self.api_key or not origin_coord or not dest_coord or not keyword:
            return []

        cache_key = ('along', origin_coord, dest_coord, keyword, limit, search_range)
        cached = self._cached_pois(cache_key)
        if cached is not None:
            return cached

        url = "https://restapi.amap.com/v3/place/route"
        normalized_keyword = self._normalize_poi_keyword(keyword)
        params = {
            "key": self.api_key,
            "origin": origin_coord,
            "destination": dest_coord,
            "keywords": normalized_keyword or keyword,
            "strategy": 0,
            "range": search_range,
        }

        try:
            response = self._get(url, params=params, timeout=min(self.timeout, 4))
            response.raise_for_status()
            route_pois = response.json().get("route_poi") or []
            candidates = [self._format_poi_candidate(poi) for poi in route_pois if poi.get("location")]
            filtered = self._filter_candidates_by_keyword(candidates, normalized_keyword or keyword)
            return self._remember_pois(cache_key, filtered[:limit])
        except Exception as e:
            print(f"鈿狅笍 娌块€旀悳璋冪敤澶辫触: {e}")
            return []

    @staticmethod
    def _coordinate_values(value: str) -> tuple[float, float] | None:
        if not isinstance(value, str):
            return None
        try:
            lng, lat = (float(part) for part in value.split(","))
        except ValueError:
            return None
        if -180 <= lng <= 180 and -90 <= lat <= 90:
            return lng, lat
        return None

    @classmethod
    def _format_route_coordinate(cls, value: str) -> str:
        point = cls._coordinate_values(value)
        if point is None:
            raise ValueError("起点、目的地和所有途经点都需要有效的高德经纬度坐标。")
        return ",".join(f"{number or 0:.6f}".rstrip("0").rstrip(".") for number in point)

    def get_static_location_map(self, location: str) -> bytes:
        center = self._format_route_coordinate(location)
        if not self.api_key:
            raise RoutePlanningUnavailable("地图服务尚未配置。")
        try:
            response = self._get("https://restapi.amap.com/v3/staticmap", params={
                "key": self.api_key, "location": center, "zoom": 16,
                "size": "560*560", "markers": f"mid,0x007967,A:{center}",
            }, timeout=self.timeout)
            response.raise_for_status()
        except httpx.HTTPError:
            raise RoutePlanningUnavailable("底图暂时不可用，请稍后重试。") from None
        if not response.content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RoutePlanningUnavailable("底图暂时不可用，请稍后重试。")
        return response.content

    def get_driving_route_candidates(
        self,
        origin: str,
        destination: str,
        waypoints: list[str] | None = None,
        strategy: int = 10,
    ) -> list[dict[str, Any]]:
        """Return the unique candidates supplied by Amap for one ordered set of stops."""
        if len(waypoints or []) > 16:
            raise ValueError("驾车路线最多支持 16 个途经点。")
        if type(strategy) is not int or not 0 <= strategy <= 20:
            raise ValueError("高德 v3 驾车路线策略需要是 0 至 20 的整数。")
        if not self.api_key or not origin or not destination:
            return []

        origin = self._format_route_coordinate(origin)
        destination = self._format_route_coordinate(destination)
        points = tuple(self._format_route_coordinate(point) for point in waypoints or [])
        cache_key = (origin, destination, points, strategy)

        with self._route_lock:
            cached = self._route_cache.get(cache_key)
            if cached is not None and cached[0] > monotonic():
                self._route_cache.move_to_end(cache_key)
                return deepcopy(cached[1])
            self._route_cache.pop(cache_key, None)
            pending = self._route_inflight.get(cache_key)
            fetch = pending is None
            if fetch:
                pending = self._route_inflight[cache_key] = Future()

        if not fetch:
            try:
                return deepcopy(pending.result(timeout=self.timeout))
            except TimeoutError:
                return []

        candidates: list[dict[str, Any]] = []
        try:
            candidates = self._fetch_driving_route_candidates(origin, destination, points, strategy)
            return deepcopy(candidates)
        finally:
            with self._route_lock:
                if candidates:
                    self._route_cache[cache_key] = (monotonic() + self.ROUTE_CACHE_TTL, candidates)
                    if len(self._route_cache) > self.ROUTE_CACHE_LIMIT:
                        self._route_cache.popitem(last=False)
                self._route_inflight.pop(cache_key)
                pending.set_result(candidates)

    def _fetch_driving_route_candidates(
        self, origin: str, destination: str, waypoints: tuple[str, ...], strategy: int
    ) -> list[dict[str, Any]]:
        params = {
            "key": self.api_key,
            "origin": origin,
            "destination": destination,
            "extensions": "all",
            "strategy": strategy,
        }
        if waypoints:
            params["waypoints"] = ";".join(waypoints)
        try:
            response = self._get("https://restapi.amap.com/v3/direction/driving", params=params, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return []

        if not isinstance(payload, dict) or payload.get("status") not in ("1", 1):
            return []
        route = payload.get("route")
        if not isinstance(route, dict) or not isinstance(route.get("paths"), list):
            return []

        candidates = []
        routes_by_geometry = {}
        for path in route["paths"]:
            if not isinstance(path, dict):
                continue
            candidate = self._parse_driving_route(path)
            if candidate is None:
                continue
            geometry = tuple(tuple(point) for point in candidate["polyline"])
            if len(geometry) >= 2 and geometry in routes_by_geometry:
                matching = routes_by_geometry[geometry]
                if matching["restriction"] is None or candidate["restriction"] == 1:
                    matching["restriction"] = candidate["restriction"]
                for field in ("traffic_lights", "tolls"):
                    if matching[field] is None:
                        matching[field] = candidate[field]
                matching["road_names"] = list(dict.fromkeys(matching["road_names"] + candidate["road_names"]))
                matching["road_names_complete"] = matching["road_names_complete"] and candidate["road_names_complete"]
                continue
            candidate.update({
                "source": "amap",
                "provider_strategy": strategy,
                "origin": origin,
                "destination": destination,
                "waypoints": list(waypoints),
            })
            candidates.append(candidate)
            if len(geometry) >= 2:
                routes_by_geometry[geometry] = candidate
        return candidates

    def _parse_driving_route(self, path: dict[str, Any]) -> dict[str, Any] | None:
        distance = nonnegative_number(path.get("distance"))
        duration = nonnegative_number(path.get("duration"))
        if distance is None or duration is None or (distance > 0 and duration == 0):
            return None
        lights = nonnegative_number(path.get("traffic_lights"))
        restriction = nonnegative_number(path.get("restriction"))
        traffic_states = set()
        slow_roads = {}
        severity = {"缓行": 1, "拥堵": 2, "严重拥堵": 3}
        polyline = []
        route_steps = []
        road_names = []
        steps = path.get("steps")
        road_names_complete = isinstance(steps, list) and bool(steps)
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                road_names_complete = False
                continue
            road = step["road"].strip() if isinstance(step.get("road"), str) else ""
            if not road:
                road_names_complete = False
            if road and road not in road_names:
                road_names.append(road)
            route_steps.append({
                "from_name": road,
                "to_name": step.get("action") if isinstance(step.get("action"), str) else "",
                "instruction": step.get("instruction") if isinstance(step.get("instruction"), str) else "",
                "distance_km": (nonnegative_number(step.get("distance")) or 0) / 1000,
                "eta_minutes": (nonnegative_number(step.get("duration")) or 0) / 60,
            })
            raw_polyline = step.get("polyline")
            if isinstance(raw_polyline, str):
                for item in raw_polyline.split(";"):
                    coord = self._coordinate_values(item)
                    if coord is not None and (not polyline or polyline[-1] != list(coord)):
                        polyline.append(list(coord))
            tmcs = step.get("tmcs")
            for tmc in tmcs if isinstance(tmcs, list) else []:
                if isinstance(tmc, dict) and isinstance(tmc.get("status"), str):
                    state = tmc["status"]
                    traffic_states.add(state)
                    if road and state in severity and severity[state] > severity.get(slow_roads.get(road), 0):
                        slow_roads[road] = state

        road_status = next((label for state, label in (
            ("严重拥堵", "路段严重拥堵"), ("拥堵", "路段拥堵"), ("缓行", "路段缓行"), ("畅通", "路段畅通"),
        ) if state in traffic_states), "路况未知")
        return {
            "distance_m": distance,
            "duration_s": duration,
            "distance_km": round(distance / 1000, 1),
            "eta_minutes": round(duration / 60, 1),
            "traffic_lights": int(lights) if lights is not None and lights.is_integer() else None,
            "tolls": nonnegative_number(path.get("tolls")),
            "restriction": int(restriction) if restriction in (0, 1) else None,
            "road_status": road_status,
            "slow_roads": [{"road": road, "status": slow_roads[road]}
                           for road in sorted(slow_roads, key=lambda key: -severity[slow_roads[key]])[:3]],
            "road_names": road_names,
            "road_names_complete": road_names_complete,
            "polyline": polyline,
            "steps": [step["instruction"] for step in route_steps],
            "route_steps": route_steps,
        }

    def get_driving_route_by_coords(
        self, origin: str, dest: str, waypoints: str = "", strategy: str = "speed"
    ) -> dict[str, Any]:
        points = [point.strip() for point in waypoints.split(";") if point.strip()]
        preference = {"speed": "fastest", "distance": "shortest", "cost": "cheapest"}.get(strategy, strategy)
        provider_strategy = 12 if strategy == "avoid_congestion" else 10
        try:
            candidates = self.get_driving_route_candidates(origin, dest, points, provider_strategy)
        except ValueError:
            return {}
        ranked = rank_route_candidates(candidates, preference)
        return ranked[0] if ranked else {}

    def get_weather_by_location(self, location: str) -> str:
        """
        【原子工具 3：实时天气查询】带有终极脏数据兜底
        """
        if not self.api_key or not location:
            return "未知"
            
        print(f"[tool] 正在查询 '{location}' 所在区域的实时天气...")
        
        geo_info = self._geocode(location)
        adcode = geo_info.get("adcode") if geo_info else None
        
        # 【🚨 核心护盾：彻底防范空列表 [] 和 None】
        # 删除了那句导致报错的旧 if，直接进入兜底仲裁
        if not adcode or isinstance(adcode, list):
            adcode = "440300"  # 强制使用深圳市的 adcode 兜底！
            
        url = "https://restapi.amap.com/v3/weather/weatherInfo"
        params = {"city": adcode, "key": self.api_key, "extensions": "base"}
        
        try:
            import httpx
            res = httpx.get(url, params=params, timeout=self.timeout)
            res.raise_for_status()
            forecasts = res.json().get("lives") or []
            if forecasts:
                weather = forecasts[0].get("weather", "未知")
                temp = forecasts[0].get("temperature", "未知")
                print(f"[tool] 查询成功: {location} 当地 {weather}，气温 {temp}℃")
                return f"{weather}，{temp}℃"
        except Exception as e:
            print(f"[warn] 天气 API 异常: {e}")
            
        return "未知"

    def get_weather_by_coord(self, location: str, *, adcode: str = "", timeout: float | None = None) -> str:
        if not self.api_key or not location:
            return "未知"

        try:
            deadline = monotonic() + timeout if timeout else None
            if not re.fullmatch(r"\d{6}", adcode):
                reverse = self.reverse_geocode(location, timeout=timeout)
                component = reverse.get("address_component") or {}
                adcode = component.get("adcode")
                if not isinstance(adcode, str) or not re.fullmatch(r"\d{6}", adcode):
                    return "未知"

            remaining = min(self.timeout, deadline - monotonic()) if deadline else self.timeout
            if remaining <= 0:
                return "未知"
            res = self._get(
                "https://restapi.amap.com/v3/weather/weatherInfo",
                params={"city": adcode, "key": self.api_key, "extensions": "base"},
                timeout=remaining,
            )
            res.raise_for_status()
            forecasts = res.json().get("lives") or []
            if forecasts:
                weather = forecasts[0].get("weather")
                temp = forecasts[0].get("temperature")
                if isinstance(weather, str) and weather.strip() and weather != "未知":
                    return f"{weather}，{temp}℃" if re.fullmatch(r"-?\d+(\.\d+)?", str(temp)) else weather
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
            return "未知"
        return "未知"

from __future__ import annotations

import math
import re
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from typing import TYPE_CHECKING, Any, Callable

from httpx import HTTPError
from pydantic import ValidationError

from schemas.dag_model import (
    DagEdge, DagNode, PlanningDAG, POICandidate, PolicySnapshot, RewardComponent, RouteClarification, StrategyEvaluation,
    ValidationIssue, ValidationReport,
)
from schemas.request import QuickPlanningOptions
from services.activity_places import NAMED_OUTING, activity_candidates, requested_activity
from services.route_selection import rank_route_candidates

if TYPE_CHECKING:
    from pipelines.agent_core import PDRAgentCore


PREFERENCE_LABELS = {
    "fastest": "预计耗时更短",
    "shortest": "行驶距离更短",
    "cheapest": "预计通行费更少",
    "min_traffic_lights": "红绿灯更少",
}
# 通用的“排序/修饰”词，不应作为目的地名的一部分。集中维护，便于扩展。
# 这些词通常表达的是「按距离/评分/价格排序」的偏好，而非地点本身。
# 修饰词后常跟“的”（如“评分不错的咖啡馆”“附近的公园”），匹配时把“的”一并纳入。
POI_SORT_MODIFIERS = (
    "离我最近", "我附近", "附近最近", "附近", "周边", "就近", "最近",
    "评分最高", "高评分", "评分较高", "评分不错", "评分高", "口碑最好", "口碑不错",
    "最便宜", "性价比高", "最划算", "人气最高", "好评",
)
SIMPLE_DIRECT_QUERY = re.compile(r"(?:导航到|导航去|我要去|我想去|带我去|前往|去|到)\s*[^，,。；;！？!?]{1,32}[。！!]?")
WEATHER_WORDS = re.compile(r"天气|下雨|降雨|降水|温度|气温|下雪|晴天|暴雨|暴雪|浓雾|大雾|台风|冰雹")
DRY_WEATHER = r"(?:不下雨|没有下雨|没下雨|无降雨|无降水|无雨|雨停)"
DRY_CONDITION = re.compile(rf"(?:如果|要是|只有|只在|等到?)[^，,。；;]{{0,12}}{DRY_WEATHER}|{DRY_WEATHER}[^，,。；;]{{0,7}}(?:才|就|再|方可)")
DEPARTURE_CANCELLED = r"[^，,。；;]{0,8}[，,]?\s*(?:就|则|便|的话)?\s*(?:(?:先|暂时|今天)?不(?:出发|去|走|导航|上路)|取消(?:行程|导航|出发)|改天再去)"
RAIN_CANCELS_DEPARTURE = re.compile(rf"(?:下雨|降雨|降水|雨天){DEPARTURE_CANCELLED}")
DRY_CANCELS_DEPARTURE = re.compile(rf"{DRY_WEATHER}{DEPARTURE_CANCELLED}")
CONDITIONAL_WEATHER = re.compile(r"(?:如果|要是|只有|只在|等到?)[^，,。；;]{0,24}(?:天气|下雨|降雨|降水|雨停|晴天|下雪|大雾|台风)")
FUTURE_TIME = re.compile(r"今晚|今夜|今天(?:下午|晚上|夜里)|明天|明早|明晚|明日|后天|周末|下(?:周|星期|个月)|(?:[0-9]{1,2}|[一二两三四五六七八九十]{1,3})(?:点钟?|时)(?:后|以后|再|之前|前|左右)?")
UNSUPPORTED_QUERY = re.compile(r"(?:允许带宠物|可以带宠物|营业中|正在营业|必须有停车位|有空余停车位|有空闲充电桩|三甲|无障碍|轮椅通行|保证有座|不走隧道|不走桥|避开居民区|避开学校|避开水源保护地|避开(?:所有)?危险(?:道路|路段)|沿海行驶|沿海路线|风景优先|优先(?:看|走)?风景)")
EV_CHARGING_CONDITION = re.compile(r"(室内|恒温|可用|空闲|有电桩).{0,5}(充电|快充|电桩)|(充电|快充).{0,5}(室内|恒温|可用|空闲)")
DEADLINE = re.compile(r"(\d+(?:\.\d+)?)\s*(分钟|分|小时)\s*(?:内|之内|以内)(?:.{0,9}(?:到|抵达))?")
AVOID_TOLLS = re.compile(r"(?:不走|避开|不要|不接受|不支付)\s*(?:任何)?\s*(?:收费|通行费)|免通行费")
AVOID_HIGHWAYS = re.compile(r"(?:不走|避开|不上|不要走|不要上|不能走|不能经过|不得经过)\s*(?:任何)?\s*(?:高速|高速公路)")
NAMED_ROAD = re.compile(r"(?:避开|绕过|不走|(?:不能|不得|不要|不许|禁止|不)(?:经过|路过|途经|途径))\s*([^，,。；;、]{1,18}?(?:大道|路|街|桥|隧道|高速))(?:路段)?(?:[，,。；;、]|$)")
CLOSED_ROAD = re.compile(r"([^，,。；;、]{1,24}?(?:高速公路|高速|大道|路|街|桥|隧道|高架))(?:路段)?\s*(?:已被|已|临时|正在|目前)?\s*(?:封闭|封控|禁行|无法通行)")
TOLL_BUDGET = re.compile(r"(?:通行费|过路费|预算)\s*(?:不超过|最多|低于|控制在|为)?\s*(\d+(?:\.\d+)?)\s*(?:块|元)")
REQUIRED_WAYPOINT = re.compile(r"^(?:须|必须|需要|务必|一定要)?\s*(?:途经|途径|经过|路过)\s*(.+?)\s*$")
WAYPOINT_MARKER = re.compile(r"途经|途径|经过|路过|顺路|顺便")
UNSPECIFIED_DESTINATION = re.compile(r"^(?:的)?(?:地方|哪里|哪儿|某处|附近|目的地)(?:吗|呢)?$")
CONSTRAINT_JOIN = re.compile(r"\s*(?:并且|同时(?:还要)?|而且|还要|且(?!末))\s*")
HARD_REQUIREMENT = re.compile(r"必须|务必|一定要|只能|只走|只允许|仅限|仅走|不能|不得|不许|禁止")
ROUTE_ROLE_CHOICE = re.compile(r"还是|或者|或是|二选一|哪个先")
RANGE_QUANTITY = r"(\d+(?:\.\d+)?)\s*(?:km|公里|千米)"
RANGE_RELATION = r"(?:还剩|剩余|仅剩|只剩下?|剩下|只有|仅有|还有|还可用|仅)"
REMAINING_RANGE = re.compile(rf"续航\s*{RANGE_RELATION}?\s*[：:]?\s*{RANGE_QUANTITY}", re.IGNORECASE)
REMAINING_RANGE_REVERSED = re.compile(rf"{RANGE_RELATION}\s*{RANGE_QUANTITY}\s*(?:的)?续航", re.IGNORECASE)
RANGE_HINT = re.compile(r"(?:km|公里|千米)|(?:只剩|还剩|剩余|仅剩|只有|剩下|不到|不足).{0,8}[0-9零一二两三四五六七八九十半]", re.IGNORECASE)


def _coordinate(value: str) -> str:
    try:
        lng, lat = (item.strip() for item in value.split(","))
        if -180 <= float(lng) <= 180 and -90 <= float(lat) <= 90:
            return f"{lng},{lat}"
    except (AttributeError, ValueError):
        pass
    return ""


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _strip_sort_modifiers(text: str) -> str:
    """循环剥离目的地名中的排序/修饰词，返回真正的地点名；若仅剩修饰词则返回空串。

    通用兜底：大模型偶尔会把“离我最近”“评分不错”等修饰词当成目的地名的一部分。
    这里按分隔符切分后，逐段丢弃纯修饰词片段（含其后紧跟的“的”），保留可检索的实体名。
    """
    stripped = (text or "").strip()
    for _ in range(8):  # 有限次迭代，避免死循环
        changed = False
        pieces = re.split(r"[\s，,、。！？!?]+", stripped)
        kept: list[str] = []
        for piece in pieces:
            if not piece:
                continue
            candidate = piece
            for mod in POI_SORT_MODIFIERS:
                if candidate == mod or candidate.startswith(mod + "的"):
                    candidate = candidate[len(mod):].lstrip("的")
                    changed = True
                    break
            if candidate:
                kept.append(candidate)
        new_stripped = " ".join(kept).strip()
        if new_stripped == stripped:
            break
        stripped = new_stripped
        changed = True
        if not changed:
            break
    return stripped


def _named_roads(text: str) -> list[str]:
    return [road for road in NAMED_ROAD.findall(text) if not re.search(r"^高速$|^收费路$|所有|任何|危险|拥堵|施工|积水|限行|封闭|未开放", road)]


def _required_constraints(query: str, values: list[str]) -> list[str]:
    constraints = [part.strip() for value in values for part in CONSTRAINT_JOIN.split(value) if part.strip()]
    for sentence in re.split(r"[，,。；;！？!?]", query):
        parts = CONSTRAINT_JOIN.split(sentence)
        for index, part in enumerate(parts):
            required = HARD_REQUIREMENT.search(part)
            if required:
                constraints.extend([part[required.start():].strip(), *[item.strip() for item in parts[index + 1:] if item.strip()]])
                break
    return list(dict.fromkeys(constraints))


def _remaining_range(text: str) -> tuple[float | None, bool]:
    distances = []
    unresolved = False
    for clause in re.split(r"[，,。；;！？!?]", text):
        if "续航" not in clause:
            continue
        match = REMAINING_RANGE.search(clause) or REMAINING_RANGE_REVERSED.search(clause)
        if match:
            distances.append(float(match[1]))
        elif RANGE_HINT.search(clause):
            unresolved = True
    return min(distances) if distances else None, unresolved


def _closed_roads(text: str) -> tuple[list[str], list[str]]:
    roads, unspecified = [], []
    for match in CLOSED_ROAD.finditer(text):
        road = re.sub(r"^(?:已知|由于|因为|听说|目前|当前)\s*", "", match[1]).strip()
        if not road or re.search(r"^(?:部分|某|一条|有的|沿途|附近|所有|该)|^(?:高速|路|大桥|高架)$", road):
            unspecified.append(match[0])
        else:
            roads.append(road)
    return roads, unspecified


def _destination_context(query: str, keyword: str) -> str:
    primary = WAYPOINT_MARKER.split(query, maxsplit=1)[0]
    if keyword in primary:
        return primary
    segments = re.split(r"[，,。；;]", query)
    matched = [segment for segment in segments if keyword in segment and not WAYPOINT_MARKER.search(segment.split(keyword, 1)[0])]
    return "，".join(matched) or primary


class PersonalizedPlanner:
    def __init__(self, agent: PDRAgentCore, event_callback: Callable[[dict], None] | None = None) -> None:
        self.agent = agent
        self.maps = agent.amap_client
        self.event_callback = event_callback
        self.started = perf_counter()
        self.stage_started = self.started
        self.stages: list[dict[str, Any]] = []
        self.timings: dict[str, float] = {}
        self.reflection_trace: list[dict[str, Any]] = []
        self.alternatives: list[dict[str, Any]] = []
        self.learning_trace: list[dict[str, Any]] = []
        self.intent: dict[str, Any] = {}
        self.origin = ""

    def _stage(self, stage: str, message: str, **details: Any) -> None:
        now = perf_counter()
        if self.stages:
            key = f"{self.stages[-1]['stage']}_ms"
            self.timings[key] = self.timings.get(key, 0) + (now - self.stage_started) * 1000
        self.stage_started = now
        event = {"stage": stage, "message": message, "time_ms": round((now - self.started) * 1000, 1), **details}
        self.stages.append(event)
        if self.event_callback:
            self.event_callback(event.copy())

    def _result(self, status: str, *, reason: str | None = None, validation: ValidationReport | None = None, **fields: Any) -> dict:
        issues = validation.issues if validation else []
        details = [issue.message for issue in issues if issue.level == "error"]
        reason = reason or (" ".join(details) if details else None)
        self._stage("result", reason or "规划结果已生成。", status=status)
        timings = {key: round(value, 1) for key, value in self.timings.items()}
        timings["total_ms"] = round((perf_counter() - self.started) * 1000, 1)
        return {
            "status": status,
            "origin": self.origin,
            "intent": self.intent,
            "dag_source": self.intent.get("source", "rules"),
            "validation": validation.model_dump() if validation else None,
            "reason": reason,
            "next_actions": list(dict.fromkeys(issue.suggestion for issue in issues if issue.suggestion)),
            "reflection_trace": self.reflection_trace,
            "alternatives": self.alternatives,
            "learning_trace": self.learning_trace,
            "stages": self.stages,
            "timings": timings,
            **fields,
        }

    def _failure(self, status: str, code: str, message: str, suggestion: str, **fields: Any) -> dict:
        issue = ValidationIssue(code=code, message=message, suggestion=suggestion)
        validation = ValidationReport(passed=False, summary=message, issues=[issue])
        return self._result(status, validation=validation, **fields)

    def _resolve_intent(self, query: str, values: dict[str, Any]) -> tuple[QuickPlanningOptions, list[str]]:
        raw: dict[str, Any] = {}
        local_destination, local_waypoints = self.agent._extract_route_entities(query, preserve_poi_preferences=True)
        explicit_destination = str(values.get("destination") or "").strip()
        activity = None if explicit_destination else requested_activity(query)
        if activity:
            local_destination, local_waypoints = activity, []
        elif named := NAMED_OUTING.fullmatch(local_destination):
            local_destination = named[1]
        # 放宽触发大模型的门槛：只要不是“纯地点名 + 单一动作”这种最简单的句子，都优先交给大模型理解。
        # 只有极简短句（如“去深圳湾公园”）才走规则，其余一律让大模型主导语义理解。
        simple_query = SIMPLE_DIRECT_QUERY.fullmatch(query) and not re.search(
            r"评分|或|如果|途经|经过|顺路|先|再|避|高速|收费|雨|分钟|红绿灯|最好|最少|就近|附近|最近|续航|卡车|货车|能否|想找|一定|开放|营业|停车|带宠物|医院|只有|希望|带有|必须|需要|支持|可以|随便|顺道|顺便", query
        )
        attempts_model = bool(query and not simple_query and not activity)
        if attempts_model:
            try:
                parsed = self.agent.llm_client.extract_route_intent(query)
                if isinstance(parsed, dict) and parsed.get("source") not in {"rules", "fallback", "unavailable"}:
                    raw = parsed
            except (AttributeError, HTTPError, RuntimeError, ValueError):
                pass

        normalized = dict(values)
        model_destination = raw.get("destination")
        # 放宽：不再强制 destination 必须原样出现在 query 中，允许模型做规范化改写（如“喝杯咖啡”→“咖啡馆”），
        # 这更利于地图搜索。仅当 destination 明显是坐标或纯数字时才丢弃。
        if isinstance(model_destination, str):
            _md = model_destination.strip()
            if not _md or re.fullmatch(r"\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*", _md) or _md.isdigit():
                model_destination = None
        # 防御：模型偶尔会把“离我最近/附近/最近的/评分高”这类排序或修饰词当成目的地。
        # 用通用剥离函数清理修饰词，仅保留可检索的地点名；若剥完为空则判为无效，回退规则实体提取。
        if isinstance(model_destination, str):
            _stripped = _strip_sort_modifiers(model_destination)
            if not _stripped or _stripped in {"离我", "最近", "附近", "周边", "就近", "评分", "评分高", "评分不错", "最便宜", "人气"}:
                model_destination = None
            elif _stripped != model_destination.strip():
                model_destination = _stripped
        local_waypoint_names = {self.agent._simplify_keyword(keyword) for keyword in local_waypoints}
        cannot_use_as_endpoint = isinstance(model_destination, str) and self.agent._simplify_keyword(model_destination) in local_waypoint_names
        if not local_destination and cannot_use_as_endpoint:
            model_destination = None
        # 大模型主导：模型成功解析出的目的地优先采用；仅当模型未给出有效目的地时，才退回规则实体提取结果。
        model_dest_usable = isinstance(model_destination, str) and model_destination.strip() and not UNSPECIFIED_DESTINATION.fullmatch(model_destination.strip())
        if not explicit_destination:
            chosen_destination = (model_destination.strip() if model_dest_usable else "") or local_destination
            normalized["destination"] = chosen_destination
            if UNSPECIFIED_DESTINATION.fullmatch(normalized["destination"]):
                normalized["destination"] = ""
        model_waypoints = raw.get("waypoints")
        if isinstance(model_waypoints, list):
            model_waypoints = _strings([item.get("keyword") or item.get("name") if isinstance(item, dict) else item for item in model_waypoints])
        else:
            model_waypoints = []
        # 放宽：不再要求途经点必须原样出现在 query，允许模型规范化；仅过滤明显无效项（坐标/纯数字/与目的地同名）。
        model_waypoints = [
            point for point in model_waypoints
            if point and not re.fullmatch(r"\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*", point) and not point.isdigit()
        ]
        if "waypoints" not in values:
            final_name = self.agent._simplify_keyword(normalized["destination"])
            # 模型给出的途经点优先；规则途经点仅在模型缺失时兜底。
            normalized["waypoints"] = (
                [point for point in model_waypoints if self.agent._simplify_keyword(point) != final_name]
                or local_waypoints
            )

        hard_constraints = _strings(values.get("hard_constraints"))
        explicit_constraints = _required_constraints(query, hard_constraints)
        required_waypoints = [match[1] for constraint in _required_constraints("", hard_constraints) if (match := REQUIRED_WAYPOINT.fullmatch(constraint))]
        if required_waypoints:
            normalized["waypoints"] = list(dict.fromkeys([*normalized["waypoints"], *required_waypoints]))

        # 偏好优先信任大模型；模型未给出有效偏好时，再用规则正则兜底。
        preference = raw.get("preference")
        if preference not in PREFERENCE_LABELS:
            if re.search(r"红绿灯.{0,6}(?:少|最少)|(?:少|避开).{0,4}红绿灯", query):
                preference = "min_traffic_lights"
            elif re.search(r"距离最短|路程最短|最短路线|最近路线", query):
                preference = "shortest"
            elif re.search(r"通行费最少|费用最低|省钱|最便宜", query):
                preference = "cheapest"
            else:
                preference = None
        # 防御：若用户只表达了“评分/口碑/人气”这类地点质量排序（与路线偏好无关），
        # 而模型误映射成了 cheapest/fastest，则纠正为默认，避免语义错配。
        if preference in {"cheapest", "fastest"} and re.search(r"评分最高|评分不错|评分高|口碑|人气|好评|评价", query) and not re.search(r"便宜|省钱|费用|收费|最快|赶时间|尽快", query):
            preference = None
        normalized["preference"] = values.get("preference") or (preference if preference in PREFERENCE_LABELS else "fastest")

        condition_text = "，".join([query, *hard_constraints])
        road_text = CONSTRAINT_JOIN.sub("，", condition_text)
        closed_roads, unknown_closures = _closed_roads(road_text)
        deadline = DEADLINE.search(condition_text)
        if normalized.get("arrival_deadline_minutes") is None:
            if deadline:
                normalized["arrival_deadline_minutes"] = math.ceil(float(deadline[1]) * (60 if deadline[2] == "小时" else 1))

        for field, pattern in {"avoid_tolls": AVOID_TOLLS, "avoid_highways": AVOID_HIGHWAYS}.items():
            normalized[field] = bool(values.get(field) or pattern.search(condition_text))
        normalized["avoid_roads"] = list(dict.fromkeys([*_strings(values.get("avoid_roads")), *_named_roads(road_text), *closed_roads]))
        budget = TOLL_BUDGET.search(condition_text)
        if normalized.get("budget_limit") is None and budget:
            normalized["budget_limit"] = float(budget[1])

        dry_cancels_departure = bool(DRY_CANCELS_DEPARTURE.search(condition_text))
        dry_requested = not dry_cancels_departure and bool(DRY_CONDITION.search(condition_text) or RAIN_CANCELS_DEPARTURE.search(condition_text))
        if normalized.get("weather_condition") is None and dry_requested:
            normalized["weather_condition"] = "dry"
        if isinstance(normalized.get("weather_condition"), str):
            weather_condition = normalized["weather_condition"].strip().lower()
            normalized["weather_condition"] = "dry" if weather_condition in {"dry", "no_rain", "not_raining", "不下雨", "无降水", "无雨"} else weather_condition or None
        normalized["weather_requested"] = bool(normalized.get("weather_requested") or WEATHER_WORDS.search(condition_text))
        vehicle_from_query = next((kind for pattern, kind in (
            (r"危化品|危险品运输", "hazmat_truck"),
            (r"(?:开|驾驶|车辆为|车是|车型是|载货的)\s*[^，,。；;]{0,4}(?:货车|卡车|半挂车)|(?:货车|卡车|半挂车)\s*(?:导航|运输|限行|路线)", "truck"),
            (r"纯电|电动车|续航", "ev"),
            (r"(?:乘|坐|搭)\s*(?:公交|地铁|公共交通)|(?:公交|地铁|公共交通)\s*(?:线路|路线|怎么走)", "public_transit"),
        ) if re.search(pattern, condition_text)), None)
        if not values.get("vehicle_type") and vehicle_from_query:
            normalized["vehicle_type"] = vehicle_from_query

        extra = dict(values.get("extra") or {})
        if "range_km" not in extra and extra.get("remaining_range_km") is not None:
            extra["range_km"] = extra["remaining_range_km"]
        documented_range, range_unresolved = _remaining_range(condition_text)
        if extra.get("range_km") is not None:
            range_km = float(extra["range_km"])
            if not math.isfinite(range_km) or range_km < 0:
                raise ValueError("invalid range")
            extra["range_km"] = min(range_km, documented_range) if documented_range is not None else range_km
        elif documented_range is not None:
            extra["range_km"] = documented_range
        normalized["extra"] = extra

        options = QuickPlanningOptions.model_validate(normalized)
        unsupported = _strings(extra.get("unsupported_constraints"))
        unsupported.extend(item for item in _strings(raw.get("unsupported_constraints")) if item in condition_text)
        unsupported.extend(unknown_closures)
        uncertain_destination = not explicit_destination and (
            ROUTE_ROLE_CHOICE.search(options.destination) or (not local_destination and model_destination and model_waypoints)
            or (not options.destination and local_waypoints)
        )
        uncertain_waypoints = "waypoints" not in values and any(ROUTE_ROLE_CHOICE.search(keyword) for keyword in local_waypoints)
        if uncertain_destination or uncertain_waypoints:
            unsupported.append("需确认最终目的地及途经点的先后顺序")
        if range_unresolved:
            unsupported.append("需确认当前准确的剩余续航公里数")
        unsupported.extend(match[0] for match in UNSUPPORTED_QUERY.finditer(condition_text))
        unsupported.extend(match[0] for match in EV_CHARGING_CONDITION.finditer(condition_text))
        for constraint in explicit_constraints:
            supported = _named_roads(constraint) or any(pattern.search(constraint) for pattern in (
                REQUIRED_WAYPOINT, DEADLINE, AVOID_TOLLS, AVOID_HIGHWAYS, TOLL_BUDGET, DRY_CONDITION, RAIN_CANCELS_DEPARTURE,
            ))
            if not supported:
                unsupported.append(constraint)
        if dry_cancels_departure:
            unsupported.append("无降水时取消行程的出发条件")
        elif options.weather_condition and options.weather_condition != "dry":
            unsupported.append(f"天气条件「{options.weather_condition}」")
        elif not options.weather_condition and CONDITIONAL_WEATHER.search(condition_text):
            unsupported.append("未明确的天气出发条件")
        if FUTURE_TIME.search(condition_text) and (options.weather_condition or dry_cancels_departure or CONDITIONAL_WEATHER.search(condition_text)):
            unsupported.append("未来时段的出发条件，需要对应时段的目的地天气预报")
        if vehicle_from_query and values.get("vehicle_type") not in {None, vehicle_from_query}:
            unsupported.append("表单和自然语言描述的车型不一致")
        for field in ("vehicle_height_m", "vehicle_weight_tons", "weight_tons"):
            if extra.get(field) is not None:
                unsupported.append("车辆限高或限重")
        if re.search(r"限高|限重|重(?:型|载)货车|\d+(?:\.\d+)?\s*(?:米高|吨重)", condition_text):
            unsupported.append("车辆限高或限重")
        if options.vehicle_type in {"truck", "hazmat_truck", "public_transit", "ambulance", "rescue_vehicle"}:
            unsupported.append({
                "truck": "货车通行与限行", "hazmat_truck": "危化品车辆通行与限行", "public_transit": "公共交通线路",
                "ambulance": "救护车辆专用通行", "rescue_vehicle": "应急车辆专用通行",
            }[options.vehicle_type])

        self.intent = {
            **({"activity": activity} if activity else {}),
            "destination": options.destination.strip(), "waypoints": options.waypoints, "preference": options.preference,
            "weather_condition": options.weather_condition, "weather_requested": options.weather_requested,
            "arrival_deadline_minutes": options.arrival_deadline_minutes, "vehicle_type": options.vehicle_type,
            "budget_limit": options.budget_limit, "avoid_highways": options.avoid_highways,
            "avoid_tolls": options.avoid_tolls, "avoid_roads": options.avoid_roads, "range_km": extra.get("range_km"),
            "hard_constraints": explicit_constraints, "unsupported_constraints": list(dict.fromkeys(unsupported)),
            "source": "llm" if raw else "form" if explicit_destination and not query else "rules",
        }
        return options, self.intent["unsupported_constraints"]

    def _resolve_place(
        self, keyword: str, slot_id: str, selections: dict[str, Any], query: str, destination: str = "",
    ) -> tuple[dict[str, Any] | None, Any | None]:
        is_destination = slot_id == "destination"
        coordinate = _coordinate(keyword)
        if coordinate:
            return {"name": "坐标终点" if is_destination else "坐标途经点", "location": coordinate}, None

        place_text = f"{keyword}，{_destination_context(query, keyword)}" if is_destination else keyword
        constraints = self.agent._extract_poi_constraints(place_text)
        min_rating = constraints.get("min_rating")
        search_keyword = self.agent._simplify_keyword(keyword)
        ranked = constraints.get("sort") == "rating" or min_rating is not None
        nearest = constraints.get("sort") == "distance"
        sort = "rating" if ranked else "distance" if nearest else "weight"
        if not search_keyword:
            return None, None
        activity = self.intent.get("activity") if is_destination else None
        candidates = []
        if destination and not ranked:
            candidates = self.maps.search_along_route_candidates(self.origin, destination, search_keyword, limit=5)
        if activity:
            candidates = activity_candidates(self.maps, self.origin, activity)
        elif not candidates:
            candidates = self.maps.search_around_poi_candidates(
                self.origin, search_keyword, sort, limit=5, radius=5000 if nearest else 50000, min_rating=min_rating,
            )
        candidates = [item for item in candidates if isinstance(item, dict) and _coordinate(item.get("location"))]
        if min_rating is not None:
            candidates = [item for item in candidates if isinstance(item.get("rating"), (int, float)) and item["rating"] >= min_rating]
        if ranked:
            candidates = sorted(candidates, key=lambda item: -(item.get("rating") or 0))
        previous = selections.get(slot_id, selections.get(keyword))
        if previous is not None:
            if isinstance(previous, dict):
                selectors = [key for key in ("id", "location") if previous.get(key)] or (["name"] if previous.get("name") else [])
                match = next((candidate for key in selectors for candidate in candidates if candidate.get(key) == previous[key]), None)
                if not selectors:
                    match = self.agent._resolve_candidate_selection(slot_id, keyword, candidates, {slot_id: previous.get("index")})
            else:
                match = self.agent._resolve_candidate_selection(slot_id, keyword, candidates, {slot_id: previous})
            if match:
                return match, None
        if activity:
            if not candidates:
                return None, None
            slot = self.agent._build_pending_slot(slot_id, "destination", activity, candidates)
            slot.question = f"想去{activity}，可以看看起点周边这 {len(candidates)} 个地方。选好后，我会规划到那里的驾车路线。"
            return None, slot
        if candidates and ((previous is not None) or (not ranked and not nearest and self.agent._looks_ambiguous(search_keyword, candidates))):
            slot_type = "destination" if is_destination else "waypoint"
            return None, self.agent._build_pending_slot(slot_id, slot_type, search_keyword, candidates)
        if candidates:
            return candidates[0], None
        if previous is None and not ranked and not nearest and not self.agent._looks_ambiguous(search_keyword, [{}, {}]):
            coordinate = _coordinate(self.maps._ensure_coord(search_keyword))
            if coordinate:
                return {"name": search_keyword, "location": coordinate}, None
        return None, None

    @staticmethod
    def _build_graph(options: QuickPlanningOptions, revised: bool = False) -> PlanningDAG:
        nodes = [
            DagNode(id="collect", name="解析目的地与途经点", type="information_gathering"),
            DagNode(id="constraints", name="拆分硬约束与路线偏好", type="constraint_extraction", metadata={"preference": options.preference}),
        ]
        if revised:
            nodes.append(DagNode(id="reflect", name="根据校验结果更换候选", type="reflection"))
        nodes.extend([
            DagNode(id="candidates", name="计算地图路线候选", type="route_search"),
            DagNode(id="decision", name="选择符合路线偏好的候选", type="decision"),
            DagNode(id="validate", name="校验候选路线及出发条件", type="safety_check"),
            DagNode(id="output", name="输出通过校验的路线或约束冲突", type="output"),
        ])
        return PlanningDAG(nodes=nodes, edges=[DagEdge(source=source.id, target=target.id) for source, target in zip(nodes, nodes[1:])], summary="地点确认、候选算路、约束校验和反思重试")

    def _query_routes(self, destination: str, waypoints: list[str], strategy: int, preference: str) -> list[dict[str, Any]]:
        routes = self.maps.get_driving_route_candidates(self.origin, destination, waypoints, strategy=strategy)
        with_strategy = [{**route, "strategy": route["strategy"] if route.get("strategy") is not None else strategy} for route in routes]
        return rank_route_candidates(with_strategy, preference)

    @staticmethod
    def _route_key(route: dict[str, Any]) -> tuple[Any, ...]:
        return (
            tuple(tuple(point) for point in route.get("polyline") or []), route.get("distance_m", route.get("distance_km")),
            route.get("duration_s", route.get("eta_minutes")), route.get("traffic_lights"), route.get("tolls"), route.get("restriction"),
        )

    @staticmethod
    def _alternative(route: dict[str, Any], validation: ValidationReport, selected: bool = False) -> dict:
        return {
            "distance_km": route.get("distance_km"), "eta_minutes": route.get("eta_minutes"),
            "traffic_lights": route.get("traffic_lights"), "tolls": route.get("tolls"),
            "strategy": route.get("strategy"), "validation_passed": validation.passed, "selected": selected,
            "issue_codes": [issue.code for issue in validation.issues],
        }

    def _record_credit(
        self, dag: PlanningDAG, options: QuickPlanningOptions, route: dict[str, Any], validation: ValidationReport,
        provider_strategy: int, round_index: int, selected: bool,
    ) -> tuple[str, str]:
        urgency = "deadline" if options.arrival_deadline_minutes else "flexible"
        context_key = f"quick|{options.vehicle_type}|{options.preference}|{urgency}"
        strategy = f"amap_{route.get('strategy', provider_strategy)}"
        error_count = sum(issue.level == "error" for issue in validation.issues)
        warning_count = sum(issue.level == "warning" for issue in validation.issues)
        reward = 20.0 - 2 * min(warning_count, 5) if validation.passed else -20.0 - 3 * min(error_count, 5)
        evaluation = StrategyEvaluation(
            strategy=strategy, base_reward=reward, ranking_score=reward, validation_passed=validation.passed,
            issue_codes=[issue.code for issue in validation.issues],
            reward_components=[RewardComponent(
                name="safety", weight=100, score=reward / 100, weighted_score=reward, reason=validation.summary,
            )],
        )
        policy = self.agent.reward_policy
        credit = policy.assign_credit(dag, validation, evaluation)
        before = after = PolicySnapshot()
        policy_saved = False
        try:
            with self.agent._policy_lock:
                before = after = policy.snapshot(context_key)
                if options.enable_learning:
                    after = policy.update_policy(context_key, strategy, reward)
                    policy_saved = True
        except (OSError, ValueError):
            pass
        self.learning_trace.append({
            "round": round_index, "selected": selected, "policy_saved": policy_saved,
            **policy.build_learning_trace(policy_saved, context_key, evaluation, [evaluation], credit, before, after).model_dump(),
        })
        return context_key, strategy

    def plan(self, query: str, current_gps: str, selections: dict[str, Any] | None, values: dict[str, Any] | None) -> dict:
        query = query.strip()
        self.origin = _coordinate(current_gps)
        self._stage("planning", "正在提取目的地、途经点、路线偏好与硬约束。")
        if not self.origin:
            return self._failure("invalid_request", "origin_invalid", "起点经纬度无效。", "重新定位或填写有效的经纬度。")
        try:
            options, unsupported = self._resolve_intent(query, values or {})
        except (TypeError, ValueError, ValidationError):
            return self._failure("invalid_request", "intent_invalid", "路线偏好或约束的数据格式有误。", "核对途经点、到达时限、预算或车辆设置后重试。")
        if unsupported:
            message = f"当前地图数据无法确认{'、'.join(unsupported)}等要求。"
            return self._failure("needs_clarification", "unsupported_constraints", message, "确认可以调整哪些要求，或使用提供相应信息的导航服务。")
        if not options.destination.strip():
            return self._failure("invalid_request", "destination_missing", "请提供明确的目的地。", "输入地名、地址或经纬度。")
        map_key = getattr(self.maps, "api_key", None)
        if isinstance(map_key, str) and not map_key.strip():
            return self._failure("temporarily_unavailable", "map_service_unconfigured", "地图服务暂未配置，无法查询地点和真实路线。", "请在地图服务可用后重试。")

        self._stage("clarification", "正在确认目的地及按顺序经过的地点。")
        selections = selections if isinstance(selections, dict) else {}
        destination, pending = self._resolve_place(options.destination.strip(), "destination", selections, query)
        if pending:
            clarification = RouteClarification(prompt=pending.question, pending_slots=[pending])
            return self._result("needs_clarification", clarification=clarification.model_dump())
        if not destination:
            if self.intent.get("activity"):
                return self._failure("needs_clarification", "activity_not_found",
                                     f"没在起点周边找到合适的{options.destination}地点。", "可以换个出发位置，或告诉我具体想去的地点。")
            return self._failure("no_feasible_route", "destination_not_found", f"未找到符合要求的目的地「{options.destination}」。", "补充城市或分店名，或调整目的地条件。")

        destination_coord = destination["location"]
        waypoints = []
        slots = []
        resolved = {"destination": POICandidate(**destination)}
        def resolve_waypoint(item: tuple[int, str]) -> tuple[int, str, dict[str, Any] | None, Any | None]:
            index, keyword = item
            waypoint, pending = self._resolve_place(keyword, f"waypoint_{index}", selections, "", destination_coord)
            return index, keyword, waypoint, pending

        waypoint_inputs = list(enumerate(options.waypoints, start=1))
        if len(waypoint_inputs) > 1:
            with ThreadPoolExecutor(max_workers=min(len(waypoint_inputs), 4)) as pool:
                resolved_waypoints = list(pool.map(resolve_waypoint, waypoint_inputs))
        else:
            resolved_waypoints = [resolve_waypoint(item) for item in waypoint_inputs]
        for index, keyword, waypoint, pending in resolved_waypoints:
            if pending:
                slots.append(pending)
            elif waypoint:
                waypoints.append(waypoint)
                resolved[f"waypoint_{index}"] = POICandidate(**waypoint)
            else:
                return self._failure("no_feasible_route", "waypoint_not_found", f"未找到第 {index} 个必经点「{keyword}」。", "更换该途经点名称，或提供具体地址、经纬度。")
        if slots:
            clarification = RouteClarification(prompt="；".join(slot.question for slot in slots), pending_slots=slots, resolved_slots=resolved)
            return self._result("needs_clarification", clarification=clarification.model_dump())
        waypoint_coords = [waypoint["location"] for waypoint in waypoints]
        if self.origin == destination_coord and not waypoint_coords:
            return self._failure("invalid_request", "same_endpoint", "起点和目的地相同。", "更换目的地，或添加需要经过的地点。")

        dag = self._build_graph(options)
        weather = None
        if options.weather_requested or options.weather_condition:
            self._stage("decision", "正在查询目的地当前天气。")
            looked_up = self.maps.get_weather_by_coord(destination_coord)
            weather = looked_up if isinstance(looked_up, str) else None
        if options.weather_condition:
            self._stage("validation", "正在检查是否满足您的天气出发条件。")
            weather_check = self.agent.validator.validate_weather(options.weather_condition, weather)
            if not weather_check.passed:
                unavailable = any(issue.code == "weather_condition_unknown" for issue in weather_check.issues)
                return self._result("temporarily_unavailable" if unavailable else "no_feasible_route", validation=weather_check, weather=weather, dag=dag.model_dump())

        preference = options.preference or "fastest"
        initial_strategy = 13 if options.avoid_highways else 14 if options.avoid_tolls else 10
        extra_strategy = 14 if options.avoid_highways and options.avoid_tolls else 11
        self._stage("decision", "正在向地图服务获取候选路线。")
        routes = self._query_routes(destination_coord, waypoint_coords, initial_strategy, preference)
        if not routes:
            return self._failure("temporarily_unavailable", "no_map_candidates", "地图服务没有返回可用候选路线。", "核对地点或稍后重新查询。", dag=dag.model_dump())

        seen = set()
        used_extra = False
        provider_strategy = initial_strategy
        validation = None
        rejected_issues: dict[str, ValidationIssue] = {}
        for round_index in range(options.max_reflection_rounds + 1):
            changes = []
            reason = "按路线偏好选择候选并进行约束校验。"
            if round_index:
                reason = self.agent.validator.build_reflection_context(validation)
                self._stage("reflection", "正在根据校验失败原因替换候选路线。", round=round_index, reason=reason)
                changes.append("保留已确认地点、必经顺序和硬约束，换一条候选路线。")
            routes = [candidate for candidate in routes if self._route_key(candidate) not in seen]
            if not routes and not used_extra:
                used_extra = True
                provider_strategy = extra_strategy
                changes.append("使用不同的地图算路策略补充候选。")
                routes = [candidate for candidate in self._query_routes(destination_coord, waypoint_coords, extra_strategy, preference) if self._route_key(candidate) not in seen]
            if not routes:
                break
            candidate = routes.pop(0)
            seen.add(self._route_key(candidate))
            if round_index == 1:
                dag = self._build_graph(options, revised=True)
            self._stage("validation", "正在核对候选路线与您的出行约束。", round=round_index)
            validation = self.agent.validator.validate_route_candidate(dag, options, candidate, weather)
            feedback_context, feedback_strategy = self._record_credit(dag, options, candidate, validation, provider_strategy, round_index, validation.passed)
            self.reflection_trace.append({
                "round": round_index, "reason": reason, "changes": changes,
                "result": "passed" if validation.passed else "rejected", "validation": validation.model_dump(),
            })
            self.alternatives.append(self._alternative(candidate, validation, selected=validation.passed))
            if validation.passed:
                for route in routes:
                    other = self.agent.validator.validate_route_candidate(dag, options, route, weather)
                    self._record_credit(dag, options, route, other, provider_strategy, round_index, False)
                    self.alternatives.append(self._alternative(route, other))
                count = len(self.alternatives)
                selection_summary = f"在 {count} 条已校验的地图候选中，选择满足约束且{PREFERENCE_LABELS[preference]}的路线。"
                if preference == "min_traffic_lights" and candidate.get("traffic_lights") is None:
                    selection_summary = "通过校验的候选缺少红绿灯计数，已按预计用时选择。"
                if preference == "cheapest" and candidate.get("tolls") is None:
                    selection_summary = "通过校验的候选缺少通行费数据，已按预计用时选择。"
                report_fields = {key: candidate[key] for key in (
                    "distance_km", "eta_minutes", "traffic_lights", "tolls", "road_status", "slow_roads",
                    "polyline", "steps", "strategy", "source",
                ) if key in candidate}
                report_fields.update({
                    "destination": destination_coord, "destination_name": destination.get("name"),
                    "destination_address": destination.get("address"), "destination_rating": destination.get("rating"),
                    "waypoints": waypoint_coords, "pois": [{"role": "destination", **destination}, *[{"role": "waypoint", **waypoint} for waypoint in waypoints]],
                    "selection_summary": selection_summary, "weather": weather, "weather_requested": options.weather_requested,
                    "dag": dag.model_dump(),
                    "feedback_context_key": feedback_context, "feedback_strategy": feedback_strategy,
                })
                return self._result("success", validation=validation, **report_fields)
            for issue in validation.issues:
                rejected_issues.setdefault(issue.code, issue)
        summary = "在设定的反思次数内没有找到通过约束校验的路线。"
        final_validation = ValidationReport(passed=False, summary=summary, issues=list(rejected_issues.values()))
        return self._result("no_feasible_route", validation=final_validation, weather=weather, dag=dag.model_dump(), selection_summary=summary)

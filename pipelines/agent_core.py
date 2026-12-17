from __future__ import annotations

import json
import os
import re
from threading import Lock
from typing import Any, Callable

from pipelines.personalized_planner import PersonalizedPlanner
from schemas.dag_model import (
    ClarificationSlot, LearningTrace, POICandidate, ReflectionRound, RouteClarification, RoutePlanResponse,
    StrategyFeedbackResponse, ValidationIssue, ValidationReport,
)
from schemas.request import RoutePlanRequest, StrategyFeedbackRequest
from services.amap_client import AmapClient, RoutePlanningUnavailable
from services.llm_client import LLMClient
from services.reward_policy import RewardPolicyService
from services.validator import Validator

class PDRAgentCore:
    def __init__(
        self,
        amap_client: AmapClient | None = None,
        llm_client: LLMClient | None = None,
        validator: Validator | None = None,
        reward_policy: RewardPolicyService | None = None,
    ) -> None:
        self.amap_client = amap_client or AmapClient()
        self.llm_client = llm_client or LLMClient()
        self.validator = validator or Validator()
        self.reward_policy = reward_policy or RewardPolicyService()
        self._policy_lock = Lock()

        # =========================================================
        # 🧠 泛化图级别 RL (Graph-Level RL) 配置
        # =========================================================
        self.q_table_path = "runtime/dag_actions_q_table.json"
        self.learning_rate = 0.5  # Q-Learning 学习率
        self._ensure_q_table_exists()

    def _ensure_q_table_exists(self):
        os.makedirs("runtime", exist_ok=True)
        if not os.path.exists(self.q_table_path):
            self._save_q_table({"actions_q_values": {}})

    def _load_q_table(self) -> dict:
        try:
            with open(self.q_table_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"actions_q_values": {}}

    def _save_q_table(self, q_table: dict):
        with open(self.q_table_path, "w", encoding="utf-8") as f:
            json.dump(q_table, f, indent=2)

    def _is_default_placeholder(self, value: str | None) -> bool:
        return not value or value in {"默认起点", "默认终点"}

    def _simplify_keyword(self, keyword: str) -> str:
        # 只清理「真正的地名行政区划」前缀，且"市/区/县"前至少要有 2 个字符（如"深圳市"），
        # 避免把"超市""菜市场""北京市政"这类含"市"字的普通地点名误删。
        cleaned = re.sub(r"^(?:[\u4e00-\u9fa5]{2,}(?:省|自治区|特别行政区))?(?:[\u4e00-\u9fa5]{2,}(?:市|区|县))?", "", (keyword or "").strip())
        cleaned = re.sub(r"[，,。！？!?；;]", "", cleaned)
        cleaned = re.sub(r"评分(?:在)?\s*\d(?:\.\d)?\s*以上的?", "", cleaned).strip()
        cleaned = re.sub(r"(评分最高的?|高评分的?|评分较高的?)", "", cleaned).strip()
        cleaned = re.sub(r"(怎么走|如何走|怎么去|如何去|导航|路线|看病|就诊|挂号|看医生|看病去)$", "", cleaned).strip()
        if re.search(r"(医院|卫生院|社康|社区健康服务中心|诊所)", cleaned):
            cleaned = re.sub(r"(看病|就诊|挂号|看医生|看病去)", "", cleaned).strip()
        prefix_pattern = r"^(离我最近的|我附近的|附近最近的|附近的|周边的|就近的|最近的|附近|周边|就近|最近|我附近)"
        suffix_pattern = r"(最近的|附近|周边|最近)$"
        previous = None
        while previous != cleaned:
            previous = cleaned
            cleaned = re.sub(prefix_pattern, "", cleaned).strip()
            cleaned = re.sub(suffix_pattern, "", cleaned).strip()
        if re.fullmatch(r"(医院|卫生院|社康|社区健康服务中心|诊所).+", cleaned) and any(
            token in cleaned for token in ["医院", "卫生院", "社康", "诊所"]
        ):
            for token in ["医院", "卫生院", "社康", "诊所"]:
                if token in cleaned:
                    cleaned = token
                    break
        return cleaned.strip("，,。.!！？ ")

    def _extract_poi_constraints(self, text: str) -> dict[str, Any]:
        constraints: dict[str, Any] = {}
        rating_match = re.search(r"评分(?:在)?\s*(\d(?:\.\d)?)\s*以上", text or "")
        if rating_match:
            constraints["min_rating"] = float(rating_match.group(1))
        if any(token in (text or "") for token in ["评分最高", "评分高", "高评分", "口碑最好", "评价最好"]):
            constraints["sort"] = "rating"
        elif any(token in (text or "") for token in ["最近", "就近", "附近", "离我近"]):
            constraints["sort"] = "distance"
        return constraints

    def _extract_route_entities(self, text: str, *, preserve_poi_preferences: bool = False) -> tuple[str, list[str]]:
        if not text:
            return "", []

        normalized = re.sub(r"[。！？!?；;]", "，", text).strip()

        explicit_final = re.search(r"(?:最后|最终|终点(?:是|在|为)?)(?:去|到|抵达|前往)?([^，]+?)(?:，|$)", normalized)
        waypoint_matches = []
        marker = r"(?:顺路|顺便)(?:要)?(?:去|到|经过|途经|途径)?|途经|途径|经过|路过"
        boundary = r"(?=，|然后|接着|再(?:去|到|到达|前往|途经|经过)|最后|最终|终点|$)"
        for match in re.finditer(rf"(?:{marker})([^，]+?){boundary}", normalized):
            if re.search(r"(?:不能|不可以|不得|不要|不许|禁止|无需|不用|别|不)\s*$", normalized[:match.start()]):
                continue
            waypoint_matches.append(match)
        if explicit_final:
            ordered_prefix = normalized[:explicit_final.start()]
            ordered_marker = r"(?:先|再|然后|接着)(?:去|到达|到|抵达|前往|路过|途经|经过|逛)?"
            for match in re.finditer(rf"{ordered_marker}([^，]+?)(?=，|再|然后|接着|$)", ordered_prefix):
                if not re.match(r"先|再|不|问|确认|规划|查天气|查询天气|导航", match.group(1).strip()):
                    waypoint_matches.append(match)

        waypoint_keywords: list[str] = []
        for match in sorted(waypoint_matches, key=lambda item: item.start()):
            for piece in re.split(r"[、,，和及]", match.group(1)):
                keyword = piece.strip() if preserve_poi_preferences else self._simplify_keyword(piece)
                if keyword and keyword not in waypoint_keywords:
                    waypoint_keywords.append(keyword)

        destination = ""
        destination_patterns = [
            r"(?:最后|最终|终点(?:是|在|为)?)(?:去|到|抵达|前往)?([^，]+?)(?:，|$)",
            rf"(?:我想去|我要去|想去|前往|导航到|导航去|带我去|去|到)([^，]+?){boundary}",
            r"(?:我想要|我要|想要|帮我找|帮我去|找)([^，]+?)(?:，|$)",
        ]
        for pattern in destination_patterns:
            for match in re.finditer(pattern, normalized):
                if re.search(r"(?:顺路|顺便)(?:要)?\s*$", normalized[:match.start()]):
                    continue
                candidate = match.group(1).strip() if preserve_poi_preferences else self._simplify_keyword(match.group(1))
                if candidate and not candidate.startswith(("途经", "途径", "经过", "路过", "顺路", "顺便")):
                    destination = candidate
                    break
            if destination:
                break

        if destination:
            destination = re.sub(r"^(一下|一个|一家)", "", destination).strip()
            destination = re.sub(r"(附近的|周边的)$", "", destination).strip()

        return destination, waypoint_keywords

    def _prepare_request_from_query(self, request: RoutePlanRequest) -> RoutePlanRequest:
        prepared = request.model_copy(deep=True)
        source_text = prepared.query or prepared.user_request
        destination, waypoint_keywords = self._extract_route_entities(source_text)

        if self._is_default_placeholder(prepared.destination) and destination:
            prepared.destination = destination

        if not prepared.extra.get("waypoints") and waypoint_keywords:
            prepared.extra["waypoints"] = waypoint_keywords

        prepared.extra["poi_constraints"] = self._extract_poi_constraints(source_text)

        if not prepared.user_request and prepared.query:
            prepared.user_request = prepared.query
        return prepared

    def _extract_waypoint_keywords(self, request: RoutePlanRequest) -> list[str]:
        raw_waypoints = request.extra.get("waypoints")
        if isinstance(raw_waypoints, str):
            return [item.strip() for item in re.split(r"[、,，]", raw_waypoints) if item.strip()]
        if isinstance(raw_waypoints, list):
            return [str(item).strip() for item in raw_waypoints if str(item).strip()]
        return []

    def _resolve_search_center(self, request: RoutePlanRequest) -> str:
        current_gps = str(request.extra.get("current_gps", "")).strip()
        if current_gps:
            return current_gps
        if request.start and not self._is_default_placeholder(request.start):
            if self.amap_client._is_coord(request.start):
                return request.start
        return ""

    def _looks_ambiguous(self, keyword: str, candidates: list[dict[str, Any]]) -> bool:
        if len(candidates) < 2:
            return False

        simplified = self._simplify_keyword(keyword)
        if not simplified:
            return False

        generic_tokens = {
            "麦当劳", "肯德基", "公共厕所", "厕所", "卫生间", "洗手间", "加油站", "充电站",
            "停车场", "医院", "药店", "咖啡店", "咖啡馆", "便利店", "餐厅", "饭店", "酒店",
            "宾馆", "超市", "商场", "公园", "地铁站", "服务区", "银行", "奶茶店",
            "烤肉店", "火锅店", "烧烤店", "面馆", "快餐店",
        }
        generic_suffixes = (
            "店", "馆", "场", "站", "酒店", "宾馆", "公园", "医院", "餐厅",
            "饭店", "厕所", "卫生间", "洗手间", "加油站", "充电站", "咖啡馆",
            "咖啡店", "烤肉店", "火锅店", "烧烤店", "超市",
        )
        specific_markers = re.search(r"\d|路|街|号|广场|大厦|小区|门|分店|校区|航站楼|服务中心", simplified)
        nearby_matches = 0
        for candidate in candidates[:3]:
            name = candidate.get("name", "")
            address = candidate.get("address", "")
            if simplified in name or simplified in address:
                nearby_matches += 1

        is_generic_phrase = simplified in generic_tokens or any(
            simplified.endswith(suffix) for suffix in generic_suffixes
        )
        return (
            is_generic_phrase and not specific_markers
        ) or (
            nearby_matches >= 2 and not specific_markers and len(simplified) <= 6
        )

    def _repair_route_endpoint_from_waypoints(
        self,
        start_coord: Any,
        end_coord: Any,
        waypoints: Any,
        fallback_end: str = "",
        current_gps: str = "",
    ) -> tuple[str, str, str]:
        normalized_start = start_coord if isinstance(start_coord, str) else current_gps
        normalized_end = end_coord if isinstance(end_coord, str) else ""
        normalized_waypoints = waypoints if isinstance(waypoints, str) else ""

        waypoint_items = [item.strip() for item in normalized_waypoints.split(";") if item.strip()]
        if not normalized_end and waypoint_items:
            if len(waypoint_items) >= 2:
                normalized_end = waypoint_items[-1]
                normalized_waypoints = ";".join(waypoint_items[:-1])
            elif fallback_end:
                normalized_end = fallback_end

        return normalized_start, normalized_end, normalized_waypoints

    def _resolve_candidate_selection(
        self,
        slot_id: str,
        keyword: str,
        candidates: list[dict[str, Any]],
        selections: dict[str, Any],
    ) -> dict[str, Any] | None:
        raw_selection = selections.get(slot_id)
        if raw_selection is None:
            raw_selection = selections.get(keyword)
        if raw_selection is None:
            return None

        if isinstance(raw_selection, dict):
            for matcher in ("location", "id", "name", "index"):
                if raw_selection.get(matcher) is not None:
                    raw_selection = raw_selection.get(matcher)
                    break

        if isinstance(raw_selection, int) or (isinstance(raw_selection, str) and raw_selection.isdigit()):
            index = int(raw_selection)
            if 1 <= index <= len(candidates):
                return candidates[index - 1]
            if 0 <= index < len(candidates):
                return candidates[index]

        for candidate in candidates:
            if raw_selection in {candidate.get("location"), candidate.get("id"), candidate.get("name")}:
                return candidate
        return None

    def _build_pending_slot(
        self,
        slot_id: str,
        slot_type: str,
        keyword: str,
        candidates: list[dict[str, Any]],
    ) -> ClarificationSlot:
        question = f"您想选哪一个{keyword}？" if slot_type == "destination" else f"您想途经哪一个{keyword}？"
        return ClarificationSlot(
            slot_id=slot_id,
            slot_type=slot_type,
            keyword=keyword,
            question=question,
            candidates=[POICandidate(**candidate) for candidate in candidates],
        )

    def _build_clarification_prompt(self, slots: list[ClarificationSlot]) -> str:
        questions = [slot.question for slot in slots]
        return "；".join(questions)

    def _resolve_request_clarification(
        self,
        request: RoutePlanRequest,
    ) -> tuple[RoutePlanRequest, RouteClarification | None]:
        prepared = self._prepare_request_from_query(request)
        center_coord = self._resolve_search_center(prepared)
        if not center_coord:
            return prepared, None

        selections = prepared.extra.get("poi_selections", {})
        if not isinstance(selections, dict):
            selections = {}

        resolved_slots: dict[str, POICandidate] = {}
        pending_slots: list[ClarificationSlot] = []

        destination_keyword = "" if self._is_default_placeholder(prepared.destination) else prepared.destination
        destination_coord = ""
        source_text = prepared.query or prepared.user_request or ""
        poi_constraints = prepared.extra.get("poi_constraints") or {}
        poi_sort = "rating" if poi_constraints.get("sort") == "rating" else "distance"
        min_rating = poi_constraints.get("min_rating")
        wants_nearest = any(token in source_text for token in ["最近", "就近", "附近", "离我近"])
        wants_ranked = poi_constraints.get("sort") == "rating" or min_rating is not None
        search_radius = 5000 if wants_nearest else 50000
        is_medical_destination = any(
            token in destination_keyword
            for token in ["医院", "卫生院", "社康", "社区健康服务中心", "诊所"]
        )

        if destination_keyword:
            destination_candidates = self.amap_client.search_around_poi_candidates(
                center_coord,
                destination_keyword,
                poi_sort,
                limit=5,
                radius=search_radius,
                min_rating=min_rating,
            )
            selected_destination = self._resolve_candidate_selection(
                "destination", destination_keyword, destination_candidates, selections
            )
            if selected_destination:
                prepared.extra["resolved_destination"] = selected_destination
                prepared.extra["resolved_destination_coord"] = selected_destination.get("location")
                resolved_slots["destination"] = POICandidate(**selected_destination)
                destination_coord = selected_destination.get("location", "")
            elif (wants_ranked or (wants_nearest and is_medical_destination)) and destination_candidates:
                prepared.extra["resolved_destination"] = destination_candidates[0]
                prepared.extra["resolved_destination_coord"] = destination_candidates[0].get("location")
                destination_coord = destination_candidates[0].get("location", "")
            elif self._looks_ambiguous(destination_keyword, destination_candidates):
                pending_slots.append(
                    self._build_pending_slot("destination", "destination", destination_keyword, destination_candidates)
                )
                return prepared, RouteClarification(
                    prompt=self._build_clarification_prompt(pending_slots),
                    pending_slots=pending_slots,
                    resolved_slots=resolved_slots,
                )
            elif destination_candidates:
                prepared.extra["resolved_destination"] = destination_candidates[0]
                prepared.extra["resolved_destination_coord"] = destination_candidates[0].get("location")
                destination_coord = destination_candidates[0].get("location", "")

        waypoint_keywords = self._extract_waypoint_keywords(prepared)
        resolved_waypoints: list[dict[str, Any]] = []
        for index, keyword in enumerate(waypoint_keywords, start=1):
            slot_id = f"waypoint_{index}"
            waypoint_candidates: list[dict[str, Any]] = []
            if center_coord and destination_coord:
                waypoint_candidates = self.amap_client.search_along_route_candidates(
                    center_coord, destination_coord, keyword, limit=5
                )
            if not waypoint_candidates:
                waypoint_candidates = self.amap_client.search_around_poi_candidates(
                    center_coord, keyword, "distance", limit=5
                )

            selected_waypoint = self._resolve_candidate_selection(slot_id, keyword, waypoint_candidates, selections)
            if selected_waypoint:
                resolved_waypoints.append(selected_waypoint)
                resolved_slots[slot_id] = POICandidate(**selected_waypoint)
            elif self._looks_ambiguous(keyword, waypoint_candidates):
                pending_slots.append(self._build_pending_slot(slot_id, "waypoint", keyword, waypoint_candidates))
            elif waypoint_candidates:
                resolved_waypoints.append(waypoint_candidates[0])

        if resolved_waypoints:
            prepared.extra["resolved_waypoints"] = resolved_waypoints

        if pending_slots:
            return prepared, RouteClarification(
                prompt=self._build_clarification_prompt(pending_slots),
                pending_slots=pending_slots,
                resolved_slots=resolved_slots,
            )
        return prepared, None

    def execute_dag_engine(
        self,
        user_query: str,
        current_gps: str,
        poi_selections: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        event_callback: Callable[[dict], None] | None = None,
    ) -> dict:
        return PersonalizedPlanner(self, event_callback).plan(user_query, current_gps, poi_selections, options)

    def apply_quick_feedback(self, request: StrategyFeedbackRequest) -> StrategyFeedbackResponse:
        with self._policy_lock:
            return self.reward_policy.apply_feedback(request.context_key, request.strategy, request.feedback_score)

    def execute(self, request: RoutePlanRequest) -> RoutePlanResponse:
        prepared_request, clarification = self._resolve_request_clarification(request)
        if clarification:
            return RoutePlanResponse(
                status="needs_clarification",
                request_echo=prepared_request,
                narration=clarification.prompt,
                clarification=clarification,
            )

        request = prepared_request
        environment = self.amap_client.get_environment_snapshot(request)
        context_key = self.reward_policy.derive_context_key(request, environment)
        reflection_context: str | None = None
        reflection_trace: list[ReflectionRound] = []
        learning_trace: list[LearningTrace] = []

        final_dag = None
        final_validation = None

        for round_index in range(request.max_reflection_rounds + 1):
            dag = self.llm_client.generate_planning_dag(request, environment, reflection_context)
            with self._policy_lock:
                policy_before = self.reward_policy.snapshot(context_key)
            final_dag = dag
            strategy_list = getattr(self.amap_client, "list_candidate_strategies", None)
            strategies = strategy_list(request, environment, reflection_context) if strategy_list and environment.source == "mock" else [None]
            candidates = []
            for strategy in strategies or [None]:
                strategy_options = {"strategy_override": strategy} if strategy else {}
                try:
                    execution = self.amap_client.build_execution_plan(request, environment, dag, reflection_context, **strategy_options)
                except RoutePlanningUnavailable:
                    continue
                validation = self.validator.validate(request, dag, execution, environment)
                evaluation = self.reward_policy.evaluate_candidate(
                    request, environment, execution, validation, execution.strategy, policy_before, round_index,
                )
                candidates.append((execution, validation, evaluation))

            if not candidates:
                issue = ValidationIssue(code="route_unavailable", message="地图服务暂未返回可用路线。", suggestion="核对起点和目的地，或稍后重试。")
                final_validation = ValidationReport(passed=False, summary=issue.message, issues=[issue])
                reflection_trace.append(ReflectionRound(round_index=round_index, planner_summary=dag.summary or "路线规划", validation=final_validation, revised=round_index > 0))
                break

            selected_execution, selected_validation, selected_evaluation = max(
                candidates, key=lambda candidate: (candidate[1].passed, candidate[2].ranking_score),
            )
            credit = self.reward_policy.assign_credit(dag, selected_validation, selected_evaluation)
            policy_after = policy_before
            if request.enable_learning:
                with self._policy_lock:
                    policy_after = self.reward_policy.update_policy(
                        context_key, selected_execution.strategy, selected_evaluation.base_reward, request.user_feedback_score,
                    )
            learning_trace.append(self.reward_policy.build_learning_trace(
                request.enable_learning, context_key, selected_evaluation, [candidate[2] for candidate in candidates],
                credit, policy_before, policy_after,
            ))
            reflection_trace.append(ReflectionRound(
                round_index=round_index, planner_summary=dag.summary or "路线规划", validation=selected_validation,
                revised=round_index > 0, selected_strategy=selected_execution.strategy, base_reward=selected_evaluation.base_reward,
            ))
            final_validation = selected_validation

            if selected_validation.passed:
                narration = None
                if request.need_narration:
                    narration = self.llm_client.generate_narration(request, environment, selected_execution, selected_validation)
                return RoutePlanResponse(
                    status="success",
                    request_echo=request,
                    environment=environment,
                    dag=dag,
                    execution_plan=selected_execution,
                    validation=selected_validation,
                    narration=narration,
                    reflection_trace=reflection_trace,
                    learning_trace=learning_trace,
                )

            reflection_context = self.validator.build_reflection_context(selected_validation)

        return RoutePlanResponse(
            status="failed",
            request_echo=request,
            environment=environment,
            dag=final_dag,
            validation=final_validation,
            reason=" ".join(issue.message for issue in final_validation.issues if issue.level == "error") if final_validation else "未获得可校验路线。",
            next_actions=list(dict.fromkeys(issue.suggestion for issue in final_validation.issues if issue.suggestion)) if final_validation else [],
            reflection_trace=reflection_trace,
            learning_trace=learning_trace,
        )

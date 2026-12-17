from __future__ import annotations

from collections import defaultdict, deque
import re
from typing import Any

from schemas.dag_model import (
    EnvironmentSnapshot,
    ExecutionPlan,
    PlanningDAG,
    ValidationIssue,
    ValidationReport,
)
from schemas.request import QuickPlanningOptions, RoutePlanRequest


class Validator:
    @staticmethod
    def validate_weather(condition: str | None, weather: str | None) -> ValidationReport:
        if not condition:
            return ValidationReport(passed=True, summary="没有设置天气出发条件。")
        issues = []
        if condition != "dry" or not weather or not re.search(r"晴|阴|云|雨|雪|雹", weather):
            issues.append(ValidationIssue(
                code="weather_condition_unknown",
                message="目的地实时天气不足以确认您设置的出发条件。",
                suggestion="确认目的地天气后再重新规划。",
            ))
        elif re.search(r"雨|雪|雹", weather):
            issues.append(ValidationIssue(
                code="weather_condition_not_met",
                message=f"目的地当前天气为{weather}，未满足无降水时出发的条件。",
                suggestion="等降水结束后重新规划，或调整出发条件。",
            ))
        return ValidationReport(passed=not issues, summary=issues[0].message if issues else "当前天气符合出发条件。", issues=issues)

    def validate_route_candidate(
        self,
        dag: PlanningDAG,
        options: QuickPlanningOptions,
        route: dict[str, Any],
        weather: str | None,
    ) -> ValidationReport:
        issues = self._validate_dag_structure(dag)
        distance_m = route.get("distance_m")
        duration_s = route.get("duration_s")
        distance = distance_m / 1000 if distance_m is not None else route.get("distance_km")
        minutes = duration_s / 60 if duration_s is not None else route.get("eta_minutes")
        if distance is None or minutes is None or distance <= 0 or minutes <= 0 or len(route.get("polyline") or []) < 2:
            issues.append(ValidationIssue(
                code="route_data_incomplete",
                message="地图候选缺少有效里程、预计时长或导航轨迹。",
                suggestion="重新查询完整的路线数据。",
            ))
        if options.arrival_deadline_minutes is not None and minutes is not None and minutes > options.arrival_deadline_minutes:
            issues.append(ValidationIssue(
                code="deadline_exceeded",
                message=f"候选路线预计耗时 {minutes:.1f} 分钟，超过 {options.arrival_deadline_minutes} 分钟时限。",
                suggestion="延长可接受的到达时间，或调整目的地、途经点。",
            ))
        restriction = route.get("restriction")
        if restriction != 0:
            issues.append(ValidationIssue(
                code="route_restricted" if restriction == 1 else "restriction_unknown",
                level="error" if restriction == 1 else "warning",
                message="地图服务标明该路线存在无法避开的限行。" if restriction == 1 else "地图服务未提供该路线的限行状态。",
                suggestion="选择其他路线，或出发前核实限行公告。",
            ))
        road_names = route.get("road_names") or []
        if options.avoid_roads or options.avoid_highways:
            roads = [re.sub(r"[\s()（）]", "", name) for name in road_names if isinstance(name, str) and name.strip()]
            avoided = [re.sub(r"[\s()（）]", "", name) for name in options.avoid_roads if name.strip()]
            matched = [name for name in roads if any(avoid and avoid in name for avoid in avoided)]
            if options.avoid_highways:
                matched.extend(name for name in roads if "高速" in name or re.match(r"^(?:G\d{4}|[GS]\d{1,2})(?:[/-]|$)", name))
            if matched:
                issues.append(ValidationIssue(
                    code="avoided_road_used",
                    message=f"该路线经过应避开的{'、'.join(dict.fromkeys(matched))}。",
                    suggestion="更换路线，或核对需要避开的道路名称。",
                ))
            elif not roads or route.get("road_names_complete") is not True:
                issues.append(ValidationIssue(
                    code="road_coverage_unknown",
                    message="地图服务未提供完整道路信息，无法确认路线避开了指定道路或高速。",
                    suggestion="补充已知可通行的途经点，或核实路段后重新规划。",
                ))
        toll_limit = 0 if options.avoid_tolls else options.budget_limit
        if toll_limit is not None:
            tolls = route.get("tolls")
            if tolls is None or tolls > toll_limit:
                issues.append(ValidationIssue(
                    code="tolls_unknown" if tolls is None else "toll_limit_exceeded",
                    message="地图服务未提供通行费，无法确认满足费用上限。" if tolls is None else f"预计通行费 {tolls:g} 元，超过 {toll_limit:g} 元上限。",
                    suggestion="改用通行费明确且符合预算的路线，或调整费用上限。",
                ))
        range_km = options.extra.get("range_km", options.extra.get("remaining_range_km"))
        if isinstance(range_km, (int, float)) and distance is not None and distance > range_km:
            issues.append(ValidationIssue(
                code="ev_range_not_enough",
                message=f"候选路线全程 {distance:.1f} 公里，超过目前可确认的 {range_km:g} 公里续航。",
                suggestion="先补能，或缩短行程后重新规划。",
            ))
        speed_cap = 40 if weather and re.search(r"暴雪|冻雨|结冰|大雾|浓雾", weather) else 50 if weather and "暴雨" in weather else None
        if speed_cap and distance is not None and minutes and distance / minutes * 60 > speed_cap:
            issues.append(ValidationIssue(
                code="speed_exceeded",
                message=f"当前天气为{weather}，候选预计平均速度超过保守估算的 {speed_cap} 公里/小时。",
                suggestion="改选更保守的路线，或等天气好转后再出发。",
            ))
        has_error = any(issue.level == "error" for issue in issues)
        return ValidationReport(
            passed=not has_error,
            summary="候选路线存在未满足的约束。" if has_error else "候选通过已配置的路线约束检查。",
            issues=issues,
            speed_cap_kmh=speed_cap,
            minimum_safe_minutes=round(distance / speed_cap * 60, 1) if distance is not None and speed_cap else None,
        )

    def validate(
        self,
        request: RoutePlanRequest,
        dag: PlanningDAG,
        execution_plan: ExecutionPlan,
        environment: EnvironmentSnapshot,
    ) -> ValidationReport:
        issues: list[ValidationIssue] = []
        issues.extend(self._validate_dag_structure(dag))
        issues.extend(self._validate_domain_coverage(request, dag, environment))
        issues.extend(self._validate_execution_plan(request, execution_plan, environment))

        has_error = any(issue.level == "error" for issue in issues)
        summary = "规划满足当前物理和业务约束。"
        if has_error:
            summary = "规划仍存在不可忽略的物理或业务冲突，需要反思重试。"
        elif issues:
            summary = "规划基本可执行，但有若干风险提示需要对前端明确展示。"

        minimum_safe_minutes = 0.0
        if execution_plan.estimated_distance_km > 0 and environment.speed_cap_kmh > 0:
            minimum_safe_minutes = execution_plan.estimated_distance_km / environment.speed_cap_kmh * 60

        return ValidationReport(
            passed=not has_error,
            summary=summary,
            issues=issues,
            speed_cap_kmh=environment.speed_cap_kmh,
            minimum_safe_minutes=round(minimum_safe_minutes, 1),
        )

    def build_reflection_context(self, report: ValidationReport) -> str:
        if report.passed:
            return "无"
        fragments = [f"[{issue.code}] {issue.message}" for issue in report.issues if issue.level == "error"]
        suggestions = [issue.suggestion for issue in report.issues if issue.suggestion]
        joined = "；".join(fragments + suggestions)
        return joined or "上一轮校验失败，请重新规划。"

    def _validate_dag_structure(self, dag: PlanningDAG) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        node_types = {node.type for node in dag.nodes}
        required_types = {"information_gathering", "constraint_extraction", "route_search", "output"}
        for required in required_types:
            if required not in node_types:
                issues.append(
                    ValidationIssue(
                        code="dag_missing_type",
                        message=f"DAG 缺少关键节点类型：{required}",
                        suggestion="补全环境采集、约束提取、候选路线搜索和输出节点。",
                    )
                )

        if len(dag.nodes) < 4:
            issues.append(
                ValidationIssue(
                    code="dag_too_small",
                    message="DAG 节点过少，无法覆盖规划闭环。",
                    suggestion="至少保留采集、提取、搜索、输出四类节点。",
                )
            )

        if self._has_cycle(dag):
            issues.append(
                ValidationIssue(
                    code="dag_cycle",
                    message="DAG 含有环，无法作为可执行任务图。",
                    suggestion="移除回环边，保持单向依赖关系。",
                )
            )
        return issues

    def _validate_domain_coverage(
        self,
        request: RoutePlanRequest,
        dag: PlanningDAG,
        environment: EnvironmentSnapshot,
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        node_text = " ".join(f"{node.name} {node.reasoning or ''}" for node in dag.nodes)

        if environment.warnings and "safety_check" not in {node.type for node in dag.nodes}:
            issues.append(
                ValidationIssue(
                    code="missing_safety_check",
                    message="环境存在高风险信息，但 DAG 中没有显式安全校验节点。",
                    suggestion="为恶劣天气、灾害或封控场景加入 safety_check 节点。",
                )
            )

        if request.vehicle_type == "ev" or environment.factbook.get("remaining_range_km") is not None:
            if "补能" not in node_text and "续航" not in node_text and "resource_search" not in {node.type for node in dag.nodes}:
                issues.append(
                    ValidationIssue(
                        code="ev_resource_missing",
                        message="电动车或低续航场景缺少补能资源搜索节点。",
                        suggestion="加入室内快充站、可达半径或续航校验节点。",
                    )
                )

        if request.vehicle_type in {"truck", "hazmat_truck"} or request.cargo_type:
            if "限重" not in node_text and "限高" not in node_text and "危化品" not in node_text:
                issues.append(
                    ValidationIssue(
                        code="compliance_missing",
                        message="特殊车辆场景缺少限重、限高或危化品合规检查。",
                        suggestion="在 DAG 中加入承载、净空和禁行区域校验。",
                    )
                )
        return issues

    def _validate_execution_plan(
        self,
        request: RoutePlanRequest,
        execution_plan: ExecutionPlan,
        environment: EnvironmentSnapshot,
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        facts = environment.factbook

        if execution_plan.average_speed_kmh > environment.speed_cap_kmh * 1.05:
            issues.append(
                ValidationIssue(
                    code="speed_exceeded",
                    message=(
                        f"规划平均速度 {execution_plan.average_speed_kmh:.1f} km/h 超过环境安全上限 "
                        f"{environment.speed_cap_kmh:.1f} km/h。"
                    ),
                    suggestion="降低时效目标，或改为更安全的执行策略。",
                )
            )

        if request.arrival_deadline_minutes is not None:
            if execution_plan.estimated_minutes > request.arrival_deadline_minutes:
                issues.append(
                    ValidationIssue(
                        code="deadline_exceeded",
                        message=(
                            f"预计耗时 {execution_plan.estimated_minutes:.1f} 分钟，超过时限 "
                            f"{request.arrival_deadline_minutes} 分钟。"
                        ),
                        suggestion="重新搜索更短方案，或直接告知前端当前约束下无法准时到达。",
                    )
                )

        remaining_range = facts.get("remaining_range_km")
        if request.vehicle_type == "ev" and remaining_range is not None:
            has_charging = any("快充" in step.to_name or "补能" in step.instruction for step in execution_plan.route_steps)
            if remaining_range < execution_plan.estimated_distance_km and not has_charging:
                issues.append(
                    ValidationIssue(
                        code="ev_range_not_enough",
                        message="续航不足以支撑当前路线，且执行计划中缺少补能节点。",
                        suggestion="加入室内快充站或缩短路线距离。",
                    )
                )
            if facts.get("need_indoor_charge") and not any("室内" in step.to_name for step in execution_plan.route_steps):
                issues.append(
                    ValidationIssue(
                        code="indoor_charge_required",
                        message="场景要求室内恒温快充，但执行计划未命中对应补能点。",
                        suggestion="优先选择室内可用快充站作为中转点。",
                    )
                )

        if environment.closed_roads and not any("绕行" in step.instruction for step in execution_plan.route_steps):
            issues.append(
                ValidationIssue(
                    code="closure_not_avoided",
                    message="环境中存在封闭路段，但执行计划未明确体现绕行。",
                    suggestion="在步骤中加入绕行节点，或重新规划主通道。",
                )
            )

        if request.vehicle_type == "hazmat_truck" and "危化品" not in " ".join(execution_plan.checks):
            issues.append(
                ValidationIssue(
                    code="hazmat_control_missing",
                    message="危化品运输方案未体现敏感区域规避与合规检查。",
                    suggestion="补充危化品检查站、禁行区规避或专用通道说明。",
                )
            )

        if facts.get("bridge_weight_limit_tons") and facts.get("vehicle_weight_tons"):
            if facts["vehicle_weight_tons"] > facts["bridge_weight_limit_tons"]:
                issues.append(
                    ValidationIssue(
                        code="bridge_weight_conflict",
                        message=(
                            f"车辆重量 {facts['vehicle_weight_tons']} 吨超过限重 "
                            f"{facts['bridge_weight_limit_tons']} 吨。"
                        ),
                        suggestion="必须绕开限重桥梁，不能继续沿当前方案执行。",
                    )
                )

        if facts.get("height_limit_m") and facts.get("vehicle_height_m"):
            if facts["vehicle_height_m"] > facts["height_limit_m"]:
                issues.append(
                    ValidationIssue(
                        code="height_conflict",
                        message=(
                            f"车辆高度 {facts['vehicle_height_m']} 米超过限高 "
                            f"{facts['height_limit_m']} 米。"
                        ),
                        suggestion="改走满足净空要求的通道，或从货运入口进入。",
                    )
                )

        if facts.get("prefer_smooth_drive"):
            fast_segments = [step for step in execution_plan.route_steps if step.speed_limit_kmh > 85]
            if fast_segments:
                issues.append(
                    ValidationIssue(
                        code="comfort_warning",
                        level="warning",
                        message="当前方案有较快路段，老人/儿童乘坐舒适度可能不足。",
                        suggestion="前端展示时应强调平稳驾驶与保守跟车距离。",
                    )
                )
        return issues

    def _has_cycle(self, dag: PlanningDAG) -> bool:
        indegree: dict[str, int] = {node.id: 0 for node in dag.nodes}
        graph: dict[str, list[str]] = defaultdict(list)
        for edge in dag.edges:
            graph[edge.source].append(edge.target)
            indegree[edge.target] += 1

        queue = deque(node_id for node_id, degree in indegree.items() if degree == 0)
        visited = 0
        while queue:
            node_id = queue.popleft()
            visited += 1
            for neighbor in graph[node_id]:
                indegree[neighbor] -= 1
                if indegree[neighbor] == 0:
                    queue.append(neighbor)
        return visited != len(dag.nodes)

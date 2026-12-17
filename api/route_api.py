from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pipelines.agent_core import PDRAgentCore
from schemas.dag_model import PolicySnapshot, RoutePlanResponse, StrategyFeedbackResponse
from schemas.request import QuickPlanningOptions, RoutePlanRequest, StrategyFeedbackRequest
from services.amap_client import RoutePlanningUnavailable
from services.route_reply import build_route_reply
from services.proactive_suggestion import ProactiveSuggestionService
from services.user_profile import DEFAULT_USER_ID, UserProfileService


DEFAULT_AMAP_JS_API_KEY = "9a19873dd960531ad650176fa5f6e7d0"
WEATHER_KEYWORDS = (
    "天气",
    "下雨",
    "雨",
    "晴",
    "阴",
    "多云",
    "台风",
    "暴雨",
    "大雾",
    "雾",
    "雪",
    "温度",
    "气温",
)

router = APIRouter(prefix="/api/route", tags=["route"])
agent_core = PDRAgentCore()
user_profile_service = UserProfileService()
suggestion_service = ProactiveSuggestionService()


class QuickRouteRequest(QuickPlanningOptions):
    model_config = ConfigDict(extra='forbid')
    user_id: str = Field(default=DEFAULT_USER_ID, min_length=1, max_length=128)
    query: str = Field(default="", max_length=4000, description="自然语言需求，或使用目的地表单")
    current_gps: str = Field(..., min_length=3, description="浏览器定位到的经纬度，格式 lng,lat")
    coord_system: str = Field(default="amap", description="amap 表示高德坐标，gps 表示浏览器原生 WGS84 坐标")
    poi_selections: dict[str, Any] | None = Field(default=None, description="POI 澄清选择")

    @field_validator('current_gps')
    @classmethod
    def valid_gps(cls, value: str) -> str:
        try:
            parts = value.split(',')
            if len(parts) != 2:
                raise ValueError()
            lng, lat = map(float, parts)
            if not (math.isfinite(lng) and math.isfinite(lat) and -180 <= lng <= 180 and -90 <= lat <= 90):
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError('请提供有效的起点经纬度，如 113.9,22.5') from None
        return value.strip()

    @field_validator('coord_system')
    @classmethod
    def valid_system(cls, value: str) -> str:
        if value.lower() not in {'amap', 'gps'}:
            raise ValueError('坐标类型应为 amap 或 gps')
        return value.lower()

    @model_validator(mode='after')
    def has_destination_or_query(self):
        if not self.query.strip() and not self.destination.strip():
            raise ValueError('请输入目的地或出行需求')
        return self


class NormalizeLocationRequest(BaseModel):
    location: str = Field(..., min_length=3)
    coord_system: str = Field(default="gps")


class OriginSearchRequest(BaseModel):
    keyword: str = Field(min_length=1, max_length=120)


class SuggestionFeedbackRequest(BaseModel):
    user_id: str = Field(default=DEFAULT_USER_ID, min_length=1, max_length=128)
    suggestion_id: str = Field(min_length=1)
    trip_id: str = Field(min_length=1)
    action: Literal['accept', 'dismiss', 'view_detail']
    learning_tags: list[str] = Field(default_factory=list)
    score_delta: float | None = Field(default=None, ge=-1, le=1)


def attach_proactive_suggestions(report: dict[str, Any], request: QuickRouteRequest) -> None:
    if (report.get('status') != 'success' or report.get('distance_km') is None
            or (report.get('validation') or {}).get('passed') is False):
        return
    # Optional context must never change the outcome of a checked route.
    if report.get('destination') and not report.get('weather') and not report.get('weather_requested'):
        poi = next((p for p in report.get('pois') or [] if p.get('role') == 'destination'), {})
        try:
            report['weather'] = agent_core.amap_client.get_weather_by_coord(
                report['destination'], adcode=poi.get('adcode') or '', timeout=3.0)
        except Exception:
            report['weather'] = '未知'
    user_id = request.user_id
    trip_id = f'trip_{uuid4().hex}'
    report.update(user_id=user_id, trip_id=trip_id, suggestions=[])
    try:
        profile = user_profile_service.record_trip(user_id, {
            'trip_id': trip_id, 'query': request.query,
            'destination': report.get('destination_name') or report.get('destination', ''),
            'distance_km': report['distance_km'], 'eta_minutes': report.get('eta_minutes'),
        })
        report['suggestions'] = suggestion_service.generate(
            report, profile, request.query or request.destination, user_id, trip_id)
    except Exception:
        logging.getLogger(__name__).exception('Could not attach trip suggestions')
        report['suggestion_error'] = '本次出行建议暂时不可用。'


@router.post('/suggestion-feedback')
async def apply_suggestion_feedback(request: SuggestionFeedbackRequest) -> dict[str, Any]:
    profile = await asyncio.to_thread(user_profile_service.apply_suggestion_feedback, **request.model_dump())
    return {'status': 'ok', 'user_id': request.user_id,
            'preference_weights': profile['preference_weights'], 'scene_preferences': profile['scene_preferences']}


def query_mentions_weather(query: str) -> bool:
    return any(keyword in query for keyword in WEATHER_KEYWORDS)


def resolve_weather_location(report: dict[str, Any]) -> str:
    pois = report.get("pois") or []
    for poi in pois:
        if isinstance(poi, dict) and poi.get("role") == "destination":
            return poi.get("location") or poi.get("name") or ""
    if isinstance(report.get("destination"), str):
        return report["destination"]
    return report.get("origin", "")


@router.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "map-agent", "version": "0.2.0"}


@router.post("/plan", response_model=RoutePlanResponse)
async def plan_route(request: RoutePlanRequest) -> RoutePlanResponse:
    return await asyncio.to_thread(agent_core.execute, request)


def _with_friendly_reply(report: dict[str, Any]) -> dict[str, Any]:
    report['narration'] = build_route_reply(report)
    report['narration_source'] = 'route_summary'
    return report


def _quick_report(request: QuickRouteRequest, event_callback=None) -> dict[str, Any]:
    """Both HTTP transports execute exactly the same checked route pipeline."""
    started = time.perf_counter()
    current_gps = request.current_gps
    try:
        if request.coord_system == 'gps':
            current_gps = agent_core.amap_client.convert_coord_from_gps(current_gps)
        options = request.model_dump(exclude={'query', 'current_gps', 'coord_system', 'poi_selections', 'user_id'}, exclude_unset=True)
        report = agent_core.execute_dag_engine(request.query, current_gps, request.poi_selections,
                                               options=options, event_callback=event_callback)
        report['origin'] = report.get('origin') or current_gps
        attach_proactive_suggestions(report, request)
        report.setdefault('timings', {})['total_ms'] = round((time.perf_counter() - started) * 1000, 1)
        return _with_friendly_reply(report)
    except RoutePlanningUnavailable as exc:
        return _with_friendly_reply({'status': 'temporarily_unavailable', 'reason': str(exc), 'origin': current_gps,
                'query': request.query, 'next_actions': ['稍后重试地图查询', '补充具体地址或确认的高德坐标后重试'],
                'timings': {'total_ms': round((time.perf_counter() - started) * 1000, 1)}})
    except Exception:
        logging.getLogger(__name__).exception('Route planning failed')
        return _with_friendly_reply({
            'status': 'temporarily_unavailable', 'reason': '路线服务暂时未能完成请求，请稍后重试。',
            'origin': current_gps, 'query': request.query,
            'next_actions': ['保留当前输入并重试', '检查地图服务和模型服务的连接状态'],
            'timings': {'total_ms': round((time.perf_counter() - started) * 1000, 1)},
        })


@router.post('/quick')
async def quick_plan_route(request: QuickRouteRequest) -> dict[str, Any]:
    return await asyncio.to_thread(_quick_report, request)


@router.post('/quick/stream')
async def quick_plan_route_stream(request: QuickRouteRequest):
    async def events():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        def emit(event):
            loop.call_soon_threadsafe(queue.put_nowait, {'type': 'stage', **event})
        async def work():
            report = await asyncio.to_thread(_quick_report, request, emit)
            await queue.put({'type': 'result', 'report': report})
        worker = asyncio.create_task(work())
        try:
            while True:
                event = await queue.get()
                yield json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n'
                if event['type'] == 'result':
                    break
        finally:
            if not worker.done():
                worker.cancel()
    return StreamingResponse(events(), media_type='application/x-ndjson',
                             headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@router.get('/capabilities')
async def capabilities():
    return {'preferences': ['fastest', 'shortest', 'cheapest', 'min_traffic_lights'],
            'max_waypoints': 16, 'ordered_waypoints': True, 'streaming': True,
            'constraints': ['arrival_deadline_minutes', 'avoid_tolls', 'avoid_highways', 'avoid_roads', 'budget_limit'],
            'map_configured': bool(agent_core.amap_client.api_key),
            'traffic_lights_scope': '地图当前返回且通过已声明约束检查的可比较路线',
            'special_vehicle_note': '货车及危化品等专用限行数据未接入时无法确认通行合规'}


@router.get('/service-status')
async def service_status():
    def check():
        import httpx
        model_ready = False
        try:
            base = agent_core.llm_client.base_url.removesuffix('/v1')
            with httpx.Client(timeout=1.5, trust_env=False) as client:
                response = client.get(base + '/health')
                model_ready = response.is_success and response.json().get('ready') is True
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
        return {'map_configured': bool(agent_core.amap_client.api_key), 'model_ready': model_ready,
                'model': agent_core.llm_client.model,
                'message': '模型连接正常' if model_ready else '模型暂未连接，可使用目的地和途经点表单规划'}
    return await asyncio.to_thread(check)


@router.get("/map-config")
async def map_config() -> dict[str, str]:
    import os

    return {
        "amap_key": agent_core.amap_client.api_key or "",
        "amap_js_key": os.getenv("AMAP_JS_API_KEY", DEFAULT_AMAP_JS_API_KEY),
        "amap_security_js_code": os.getenv("AMAP_SECURITY_JS_CODE", ""),
    }


@router.post("/origin-search")
async def search_origins(request: OriginSearchRequest) -> dict[str, Any]:
    keyword = request.keyword.strip()
    if not keyword:
        raise HTTPException(status_code=422, detail="请输入起点地名或地址。")
    try:
        candidates = await asyncio.to_thread(agent_core.amap_client.search_origins, keyword)
    except RoutePlanningUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return {"candidates": candidates}


@router.get("/map-preview", response_class=Response)
async def map_preview(location: str = Query(min_length=3, max_length=60)) -> Response:
    try:
        image = await asyncio.to_thread(agent_core.amap_client.get_static_location_map, location)
    except ValueError:
        raise HTTPException(status_code=422, detail="地图中心需要有效的高德经纬度坐标。") from None
    except RoutePlanningUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return Response(content=image, media_type="image/png")


@router.post("/normalize-location")
async def normalize_location(request: NormalizeLocationRequest) -> dict[str, Any]:
    def normalize():
        location = QuickRouteRequest.valid_gps(request.location)
        system = QuickRouteRequest.valid_system(request.coord_system)
        if system == 'gps':
            location = agent_core.amap_client.convert_coord_from_gps(location)
        address = agent_core.amap_client.reverse_geocode(location)
        return {'location': location, 'coord_system': 'amap', 'formatted_address': address.get('formatted_address', '')}
    try:
        return await asyncio.to_thread(normalize)
    except ValueError:
        raise HTTPException(status_code=422, detail='请提供有效的起点坐标和坐标类型。') from None
    except Exception:
        raise HTTPException(status_code=503, detail='起点坐标转换暂时不可用，请重试或填写高德坐标。') from None


@router.post("/feedback", response_model=StrategyFeedbackResponse)
async def apply_feedback(request: StrategyFeedbackRequest) -> StrategyFeedbackResponse:
    if request.context_key.startswith('quick|'):
        return await asyncio.to_thread(agent_core.apply_quick_feedback, request)
    def update_action_q_table() -> StrategyFeedbackResponse:
        q_table = agent_core._load_q_table()
        actions_q = q_table.setdefault("actions_q_values", {})
        action = request.strategy
        old_q = float(actions_q.get(action, 0.0))
        reward_delta = round(request.feedback_score * 12.0, 2)
        new_q = round(old_q + reward_delta, 4)
        actions_q[action] = new_q
        agent_core._save_q_table(q_table)
        return StrategyFeedbackResponse(
            context_key=request.context_key,
            strategy=action,
            applied_reward_delta=reward_delta,
            policy_after=PolicySnapshot(value_estimates=actions_q),
        )

    return await asyncio.to_thread(update_action_q_table)

"""Friendly route descriptions grounded in the checked tool result, without a second model call."""
from __future__ import annotations

import math
import re
from typing import Any


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ''


def _number(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return ''
    return f'{value:g}'


def _main_roads(report: dict) -> list[str]:
    roads: dict[str, float] = {}
    for step in report.get('steps') or []:
        instruction = _text(step.get('instruction')) if isinstance(step, dict) else _text(step)
        match = re.search(r'(?:沿|进入|驶入)([^，,。；;\d]{1,24}?(?:大道|高速公路|高速|路|街))', instruction)
        if match and match[1] not in {'当前道路', '未知道路', '无名道路', '内部道路', '道路', '当前路', '无名路', '内部路'}:
            length = re.search(r'(\d+(?:\.\d+)?)\s*(公里|千米|米|km|m)', instruction, re.IGNORECASE)
            kilometers = float(length[1]) / (1000 if length[2].lower() in {'米','m'} else 1) if length else 0
            roads[match[1]] = roads.get(match[1], 0) + kilometers
    return sorted(roads, key=lambda road: -roads[road])[:2]


def build_route_reply(report: dict) -> str:
    status = report.get('status')
    if status == 'success' and (report.get('validation') or {}).get('passed') is False:
        status = 'no_feasible_route'
    reason = _text(report.get('reason'))
    actions = [_text(action).rstrip('。') for action in report.get('next_actions') or [] if _text(action)]
    if status == 'success':
        pois = [poi for poi in report.get('pois') or [] if isinstance(poi, dict)]
        destination_poi = next((poi for poi in pois if poi.get('role') == 'destination'), {})
        destination = _text(report.get('destination_name')) or _text(destination_poi.get('name')) or '目的地'
        stops = [_text(poi.get('name')) for poi in pois if poi.get('role') == 'waypoint' and _text(poi.get('name'))]
        if stops:
            itinerary = '先到' + stops[0] + ''.join('，再经过' + stop for stop in stops[1:3])
            if len(stops) > 3:
                itinerary += f'等 {len(stops)} 个途经点，按你确认的顺序'
            itinerary += '，最后前往' + destination + '。'
        else:
            itinerary = '从当前起点出发，前往' + destination + '。'
        text = '驾车路线：' + itinerary
        distance, minutes = _number(report.get('distance_km')), _number(report.get('eta_minutes'))
        metrics = []
        if distance:
            metrics.append('全程大约 ' + distance + ' 公里')
        if minutes:
            metrics.append('预计 ' + minutes + ' 分钟')
        if metrics:
            text += '\n\n' + '，'.join(metrics) + '。'
        roads = _main_roads(report)
        if roads:
            text += '会经过' + '、'.join(roads) + '等路段。'
        conditions = []
        weather = _text(report.get('weather'))
        if weather:
            conditions.append('目的地当前天气：' + (weather if weather != '未知' else '暂未查到'))
        road_status = _text(report.get('road_status'))
        if road_status:
            if '畅通' in road_status:
                road_status = '有数据的路段均畅通'
            elif '未知' in road_status:
                road_status = '暂无数据，无法判断是否拥堵'
            else:
                road_status = '部分' + road_status
            conditions.append('当前路况：' + road_status)
        if conditions:
            text += '\n\n' + '。\n'.join(conditions) + '。'
        preference = (report.get('intent') or {}).get('preference')
        lights = _number(report.get('traffic_lights'))
        if preference == 'min_traffic_lights':
            text += ('这次优先选了满足要求的候选中红绿灯更少的路线，沿途 ' + lights + ' 个。') if lights else '这次候选的红绿灯数量未知，暂时按预计用时选择。'
        elif preference == 'shortest':
            text += '这次优先照顾了你希望路程短一些的偏好。'
        elif preference == 'cheapest':
            tolls = _number(report.get('tolls'))
            text += ('这次优先比较了通行费，预计 ' + tolls + ' 元。') if tolls else '这次通行费数据不完整，先按预计用时选择。'
        if any(turn.get('result') == 'rejected' for turn in report.get('reflection_trace') or [] if isinstance(turn, dict)):
            text += '\n\n原先的候选有条件不满足，我换了一条并重新做了检查。'
        warnings = [issue.get('message') for issue in (report.get('validation') or {}).get('issues') or []
                    if isinstance(issue, dict) and issue.get('level') == 'warning' and _text(issue.get('message'))]
        if warnings:
            text += '\n\n还有一点需要你留意：' + '；'.join(warnings[:2])
        return text
    if status == 'needs_clarification':
        clarification = report.get('clarification') or {}
        prompt = _text(clarification.get('prompt'))
        if prompt:
            if (report.get('intent') or {}).get('activity'):
                return prompt
            return '我找到了几个相关地点，先帮我确认一下，咱们就能继续规划：\n\n' + prompt
        text = '我想先和你确认一下这次行程。' + (reason or '请补充一下目的地或需要满足的条件。')
    elif status == 'no_feasible_route':
        count = len(report.get('alternatives') or [])
        text = (f'我比较了这次返回的 {count} 条候选，暂时没找到能同时满足这些要求的路线。' if count
                else '这次暂时没找到能满足要求的路线。')
        if reason:
            text += '\n\n' + reason
    elif status == 'invalid_request':
        text = '咱们先把出行信息补充清楚。' + (reason or '告诉我想去哪里，或填写具体地点就好。')
    else:
        text = '这次查询暂时卡住了，你的需求还在，可以稍后再试一次。'
        if reason:
            text += '\n\n' + reason
    if actions:
        text += '\n\n可以试试：' + '；'.join(actions[:2]) + '。'
    return text

"""Map ordinary activity requests to nearby, user-confirmed map POIs."""
from __future__ import annotations

import re


# In order of preference. Only try the second search if the first has no usable matches.
SEARCH_TERMS = {
    "徒步": ("森林公园", "登山口"),
    "爬山": ("登山口", "森林公园"),
    "散步": ("公园", "绿道"),
    "跑步": ("绿道", "体育公园"),
    "骑行": ("绿道", "自行车道"),
    "露营": ("露营地", "露营基地"),
    "看海": ("海滨公园", "海滩"),
    "赏花": ("植物园", "花海"),
    "喝咖啡": ("咖啡馆",),
    "看电影": ("电影院",),
}
ALIASES = {"登山": "爬山", "爬爬山": "爬山", "散散步": "散步", "跑跑步": "跑步", "骑车": "骑行", "喝杯咖啡": "喝咖啡"}
ACTIVITY = re.compile("|".join([*SEARCH_TERMS, *ALIASES]))
NAMED_OUTING = re.compile(rf"(.+?(?:公园|景区|山|绿道|海滩))\s*(?:{ACTIVITY.pattern})$")
REQUEST_WORDS = re.compile(
    r"[\s，,。？?！!；;、]|今天|现在|明天|周末|附近|周边|这里|就近|最近|出去|哪里|哪儿|哪些|哪几个|"
    r"有没有|有什么|什么|有啥|能不能|可以|适合|比较|值得|不错|推荐|建议|帮忙|请问|一下|"
    r"一个|几个|一些|好去处|去处|地方|地点|目的地|景点|路线|想要|我们|[我你给帮请想要找个些去在能有好的吧吗呢呀啊]"
)
TRIP_MODIFIER = re.compile(
    r"如果不下雨|不下雨才去|下雨就不去|不走高速|避开高速|避开收费|"
    r"(?:现在)?(?:天气怎么样|要带伞吗|路况怎么样|堵不堵车|堵车吗)"
)


def requested_activity(query: str) -> str | None:
    # Only consume generic requests. Leave any named destination or address to the route parser.
    match = ACTIVITY.search(query)
    if not match:
        return None
    rest = query[:match.start()] + query[match.end():]
    # The planner still checks these clauses against the original, unmodified query.
    clauses = re.split(r"[，,。？?！!；;]", rest)
    if any(REQUEST_WORDS.sub("", part) and not TRIP_MODIFIER.fullmatch(part.strip()) for part in clauses):
        return None
    return ALIASES.get(match[0], match[0])


def activity_candidates(maps, origin: str, activity: str) -> list[dict]:
    for term in SEARCH_TERMS[activity]:
        places = maps.search_around_poi_candidates(origin, term, "weight", radius=50000, limit=20)
        choices = {}
        for place in places:
            name = place.get("name") or ""
            if not name or not place.get("location") or re.search(
                r"停车场|公交站|地铁站|售票|厕所|卫生间|管理处|便利店|装备|专卖|租赁|维修|充电站", name
            ):
                continue
            if activity in {"徒步", "爬山"} and not re.search(r"森林公园|郊野|登山|步道|山公园|徒步", name):
                continue
            # A park can have many POIs for gates and secondary attractions.
            group = re.split(r"(?<=公园)|-", name, maxsplit=1)[0] or name
            if group not in choices or name == group:
                choices[group] = place
        if choices:
            return sorted(choices.values(), key=lambda p: p["distance_m"] if p.get("distance_m") is not None else float("inf"))[:4]
    return []

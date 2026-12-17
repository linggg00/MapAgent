const { ideas } = require("./travel");

const modifiers = [
  { pattern: /不走高速(?:公路)?|避开高速(?:公路)?|不上高速/, label: "不走高速", set: { avoid_highways: true } },
  { pattern: /不走收费路|避开收费(?:路段)?|不走收费/, label: "避开收费", set: { avoid_tolls: true } },
  { pattern: /少等红绿灯|红绿灯少(?:一点|点)?|少红绿灯/, label: "少红绿灯", set: { preference: "min_traffic_lights" } },
  { pattern: /距离最短|路程最短/, label: "距离优先", set: { preference: "shortest" } },
  { pattern: /如果不下雨|不下雨才去|下雨就不去/, label: "需确认无降水" },
];

const filler = /[\s，,。！？!?、；;]|今天|现在|附近|周边|最近|出去|哪里|哪儿|哪些|有哪些|有什么|有没有|什么|能不能|适合|推荐|建议|帮忙|请问|一下|一个|几个|一些|好去处|地方|地点|目的地|我们|可以|想要|最好|比较|[我你给帮请想要找个些去在能有好的吧吗呢呀啊]/g;
const place = /^(?:导航到|导航去|带我去|想去|我想去|我要去|去|前往|到)?([^，,。！？!?；;]{1,36}?(?:机场|航站楼|校区|校园|公园|大学|车站|医院|图书馆|地铁站|广场|景区|博物馆|站|山|塔|湖|路\d+号))$/;

function activityIn(text) {
  // Prefer the longer phrase for overlapping matches, but don't silently
  // choose one side of a request such as "喝咖啡或者看电影".
  const hits = ideas.map(idea => ({ idea, match: idea.words.exec(text) })).filter(hit => hit.match);
  const distinct = hits.filter(({ match }) => !hits.some(other =>
    other.match !== match && other.match.index <= match.index &&
    other.match.index + other.match[0].length >= match.index + match[0].length));
  return distinct.length === 1 ? distinct[0] : null;
}

function analyze(text) {
  const query = text.trim();
  const request = { query };
  const labels = [];
  const recognized = {};
  let rest = query;
  for (const mod of modifiers) {
    if (!mod.pattern.test(rest)) continue;
    labels.push(mod.label);
    if (mod.set) {
      Object.assign(recognized, mod.set);
      rest = rest.replace(mod.pattern, "");
    }
  }
  const negated = /不想|不打算|不要去|不去|别去|取消/.test(rest.replace("下雨就不去", ""));
  const hit = negated ? null : activityIn(rest);
  const activity = hit && hit.idea;
  const plain = rest.replace(/[，,。！!？?；;\s]+$/, "");
  const target = hit && plain.endsWith(hit.match[0]) ? plain.slice(0, hit.match.index).trim() : plain;
  const simple = !negated && !/附近|最近|顺便|途经|路过|经过|如果|先|再|然后|或者|还是|明天|周末|分钟|必须|避开|推荐|评分|不|帮我|天气/.test(plain);
  const pair = simple && /^从([^到，,]{2,36})到([^到，,]{2,36})$/.exec(target);
  const start = pair && place.test(pair[1]) && place.test(pair[2]) ? pair[1] : "";
  const named = simple && !target.includes("从") ? place.exec(target) : null;

  // Only normalize complete, unambiguous requests. Keep original clauses for
  // the backend's waypoint, deadline and weather checks in all other cases.
  let destination = "";
  if (activity && !rest.replace(activity.words, "").replace(filler, "")) {
    Object.assign(request, recognized, { query: "我想去" + activity.title });
  } else if ((start || named) && (!activity || target !== plain)) {
    destination = start ? pair[2] : named[1];
    Object.assign(request, recognized, { destination });
  }

  let tip = activity && activity.tip;
  if (!tip && /机场|车站|高铁|南站|北站|东站|西站/.test(destination)) {
    tip = "核对票面上的车站或航站楼，单独预留步行、安检和检票时间。";
  }
  if (!tip && /大学|校园|校区/.test(destination)) {
    tip = "确认校区、可进入的校门和访客预约要求，校门到楼栋还需步行。";
  }
  return {
    request, start,
    summary: [start ? start + " → " + destination : destination, activity && activity.title, ...labels].filter(Boolean).join(" · "),
    tip: tip || "出发前确认具体入口和返程安排。多个同名地点需要联网核对地址。",
  };
}

module.exports = { analyze };

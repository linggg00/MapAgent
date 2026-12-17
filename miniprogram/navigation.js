function point(value) {
  const pair = Array.isArray(value) ? value : String(value || "").split(",");
  if (pair.length !== 2 || pair.some(v => v == null || !String(v).trim())) return null;
  const [longitude, latitude] = pair.map(Number);
  return Math.abs(longitude) <= 180 && Math.abs(latitude) <= 90 ? { longitude, latitude } : null;
}

function link(from, to, policy, via) {
  const encode = stop => encodeURIComponent([stop.longitude, stop.latitude, stop.name.replace(/,/g, "，")].join(","));
  return "https://uri.amap.com/navigation?from=" + encode(from) + "&to=" + encode(to)
    + (via ? "&via=" + encode(via) : "") + "&mode=car&policy=" + policy + "&src=MapAgent&callnative=1";
}

function navigation(report) {
  if (report.status !== "success" || !report.validation || !report.validation.passed) return null;
  const coords = [report.origin, ...(report.waypoints || []), report.destination].map(point);
  if (coords.some(p => !p)) return null;
  const pois = (report.pois || []).filter(p => p.role === "waypoint");
  const stops = coords.slice(1).map((p, i) => {
    const last = i === coords.length - 2;
    const poi = last ? { name: report.destination_name, address: report.destination_address } : pois[i] || {};
    return { ...p, key: i, name: poi.name || (last ? "目的地" : "途经点 " + (i + 1)), address: poi.address || "" };
  });
  const origin = { ...coords[0], name: "出发地" };
  const intent = report.intent || {};
  const policy = intent.avoid_highways ? 3 : intent.avoid_tolls ? 2 : 0;
  // WeChat opens just one target. AMap web links can include at most one via.
  const links = stops.length <= 2
    ? [link(origin, stops[stops.length - 1], policy, stops.length === 2 ? stops[0] : null)]
    : stops.map((to, i) => link(i ? stops[i - 1] : origin, to, policy));
  const points = (report.polyline || []).map(point).filter(Boolean);
  return {
    stops, links, coords,
    lines: points.length > 1 ? [{ points, color: "#1965CD", width: 6, arrowLine: true }] : [],
  };
}

module.exports = { point, navigation };

const fallbackGps = "113.963041,22.801446";
const routeColor = "#1e5bbb";
const mapLoadDeadline = 10000;
const staticMapDeadline = 8000;
const state = {
  amapReady: false,
  basemapReady: false,
  mapLoading: false,
  mapLoadVersion: 0,
  mapLoadTimer: null,
  mapCheckTimer: null,
  staticMapTimer: null,
  amapScriptPromise: null,
  amapKey: "",
  map: null,
  mapData: null,
  mapRenderVersion: 0,
  explicitWaypoints: false,
  originManuallySet: false,
  isPlanning: false,
  activeTurn: null,
  openPanel: null,
  composing: false,
  locationVersion: 0,
  originTimer: null,
  originSearch: null,
  submitAfterOrigin: false,
  progressTimer: null,
  coordSystem: "amap",
};

const els = {
  form: document.querySelector("#routeForm"),
  chat: document.querySelector("#chatLog"),
  tripTool: document.querySelector("#tripTool"),
  preferencesTool: document.querySelector("#preferencesTool"),
  locationTool: document.querySelector("#locationTool"),
  tripPanel: document.querySelector("#tripPanel"),
  preferencesPanel: document.querySelector("#preferencesPanel"),
  locationPanel: document.querySelector("#locationPanel"),
  originHint: document.querySelector("#originHint"),
  query: document.querySelector("#queryInput"),
  destination: document.querySelector("#destinationInput"),
  preference: document.querySelector("#preferenceInput"),
  addWaypoint: document.querySelector("#addWaypointBtn"),
  waypoints: document.querySelector("#waypointList"),
  arrivalDeadline: document.querySelector("#arrivalDeadlineInput"),
  budget: document.querySelector("#budgetInput"),
  vehicle: document.querySelector("#vehicleInput"),
  vehicleHint: document.querySelector("#vehicleHint"),
  avoidHighways: document.querySelector("#avoidHighwaysInput"),
  avoidTolls: document.querySelector("#avoidTollsInput"),
  avoidRoads: document.querySelector("#avoidRoadsInput"),
  gps: document.querySelector("#gpsInput"),
  origin: document.querySelector("#originInput"),
  originChoices: document.querySelector("#originChoices"),
  locate: document.querySelector("#locateBtn"),
  submit: document.querySelector("#submitBtn"),
  demo: document.querySelector("#demoBtn"),
  clear: document.querySelector("#clearBtn"),
  badge: document.querySelector("#statusBadge"),
  address: document.querySelector("#addressText"),
  mapPane: document.querySelector("#routeMap"),
  map: document.querySelector("#map"),
  staticMap: document.querySelector("#staticMap"),
  fallbackMap: document.querySelector("#fallbackMap"),
  mapStatus: document.querySelector("#mapStatus"),
  mapRetry: document.querySelector("#mapRetryBtn"),
};

function setStatus(text) {
  els.badge.textContent = text;
}

function setAddress(text) {
  els.address.textContent = text || "暂时无法获取地址，可以手动调整起点。";
  const manual = state.originManuallySet && els.gps.value;
  const hint = manual ? (normalizeCoord(els.origin.value) ? "自定起点" : els.origin.value)
    : els.address.textContent.includes("深圳演示起点") ? "深圳演示起点" : "";
  els.originHint.textContent = hint;
  els.originHint.title = hint;
  els.originHint.hidden = !hint;
}

function showMapStatus(text = "") {
  if (!text) {
    els.mapStatus.classList.add("hidden");
    els.mapStatus.textContent = "";
    return;
  }
  els.mapStatus.textContent = text;
  els.mapStatus.classList.remove("hidden");
}

function normalizeCoord(coord) {
  if (!coord) return null;
  const parts = Array.isArray(coord) ? coord : String(coord).split(",");
  if (parts.length !== 2 || parts.some((part) => part == null || !String(part).trim())) return null;
  const [lng, lat] = parts.map(Number);
  return Number.isFinite(lng) && Number.isFinite(lat) && Math.abs(lng) <= 180 && Math.abs(lat) <= 90 ? [lng, lat] : null;
}

function formatCoord(lng, lat) {
  return `${lng.toFixed(6)},${lat.toFixed(6)}`;
}

async function locateUser() {
  cancelOriginSearch();
  const version = ++state.locationVersion;
  setAddress(els.gps.value ? "正在重新定位，仍可使用当前起点规划。" : "正在获取起点，也可以手动填写。");
  const location = (state.amapReady && window.AMap?.Geolocation ? await locateByAmap() : null)
    || await locateByBrowser();
  if (version !== state.locationVersion) return;

  if (location) {
    const normalized = await updateLocationByServer(location.coord, location.system);
    if (version !== state.locationVersion) return;
    els.gps.value = normalized.location;
    els.origin.value = normalized.formatted_address || "当前位置";
    state.coordSystem = normalized.coord_system;
    state.originManuallySet = false;
    setAddress(normalized.formatted_address ? "起点：" + normalized.formatted_address : "已获取当前位置。");
  } else if (state.originManuallySet && !els.gps.value && els.origin.value.trim()) {
    setAddress("未能定位，请确认输入的出发地。");
  } else if (!els.gps.value.trim() || els.gps.value === fallbackGps) {
    els.gps.value = fallbackGps;
    els.origin.value = "深圳演示起点";
    state.coordSystem = "amap";
    state.originManuallySet = false;
    setAddress("定位未成功，当前使用深圳演示起点，可手动调整。");
  } else {
    setAddress("定位未更新，继续使用当前起点。");
  }
  if (!state.isPlanning && !state.mapData?.destination && !state.mapData?.pois?.length) {
    renderMap({ origin: els.gps.value });
  }
}

function cancelOriginSearch() {
  clearTimeout(state.originTimer);
  state.originSearch?.abort();
  state.originSearch = null;
  state.submitAfterOrigin = false;
  els.originChoices.replaceChildren();
  els.originChoices.hidden = true;
}

function editOrigin(event) {
  cancelOriginSearch();
  state.locationVersion++;
  state.originManuallySet = true;
  state.coordSystem = "amap";
  const keyword = els.origin.value.trim();
  const coord = normalizeCoord(keyword.replace("，", ","));
  // Never plan from the previous GPS fix while a new place is unconfirmed.
  els.gps.value = coord ? coord.join(",") : "";
  if (coord) {
    setAddress("已使用手动输入的起点坐标。");
  } else if (!keyword || event?.isComposing) {
    setAddress("请输入出发地。");
  } else if (/^[\d.,，+\s-]+$/.test(keyword)) {
    setAddress("请检查经度和纬度，或输入地名。");
  } else {
    setAddress("正在搜索出发地…");
    state.originTimer = window.setTimeout(searchOrigin, 380);
  }
}

function selectOrigin(place) {
  const submit = state.submitAfterOrigin;
  cancelOriginSearch();
  state.locationVersion++;
  state.originManuallySet = true;
  state.coordSystem = "amap";
  els.origin.value = place.name;
  els.gps.value = place.location;
  setAddress("起点：" + (place.address || place.name));
  setOpenPanel();
  els.query.focus({ preventScroll: true });
  if (submit) return submitRoute();
  if (!state.isPlanning) renderMap({ origin: place.location });
}

async function searchOrigin() {
  clearTimeout(state.originTimer);
  const keyword = els.origin.value.trim();
  if (!keyword || els.gps.value || state.originSearch || /^[\d.,，+\s-]+$/.test(keyword)) return;
  const version = state.locationVersion;
  const controller = new AbortController();
  state.originSearch = controller;
  setAddress("正在搜索出发地…");
  try {
    const response = await fetch("/api/route/origin-search", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keyword }), signal: controller.signal,
    });
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (version !== state.locationVersion || controller.signal.aborted) return;
    const choices = data.candidates.filter((place) => place.name && normalizeCoord(place.location));
    els.originChoices.replaceChildren();
    for (const place of choices) {
      const button = createTextElement("button", "", "choice");
      button.type = "button";
      button.append(createTextElement("strong", place.name));
      if (place.address) button.append(createTextElement("small", place.address));
      button.addEventListener("click", () => selectOrigin(place));
      els.originChoices.append(button);
    }
    els.originChoices.hidden = !choices.length;
    setAddress(choices.length ? "请选择出发地" : "没找到这个地点，请补充城市、区或门牌号。");
  } catch {
    if (version === state.locationVersion && !controller.signal.aborted) {
      setAddress("暂时无法搜索出发地，请按回车重试或重新定位。");
    }
  } finally {
    if (state.originSearch === controller) state.originSearch = null;
  }
}

function handleOriginKey(event) {
  if (event.isComposing || event.keyCode === 229 || !["Enter", "ArrowDown"].includes(event.key)) return;
  event.preventDefault();
  if (els.gps.value) {
    setOpenPanel();
    els.query.focus();
    return;
  }
  const first = els.originChoices.querySelector("button");
  if (first) first.focus();
  else searchOrigin();
}

function locateByAmap() {
  return new Promise((resolve) => {
    const geolocation = new AMap.Geolocation({
      enableHighAccuracy: true,
      timeout: 4000,
      needAddress: false,
      convert: true,
      GeoLocationFirst: true,
    });
    geolocation.getCurrentPosition((status, result) => {
      resolve(status === "complete" && result?.position
        ? { coord: formatCoord(result.position.lng, result.position.lat), system: "amap" }
        : null);
    });
  });
}

function locateByBrowser() {
  return new Promise((resolve) => {
    if (!navigator.geolocation) {
      resolve(null);
      return;
    }
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => resolve({ coord: formatCoord(coords.longitude, coords.latitude), system: "gps" }),
      () => resolve(null),
      { enableHighAccuracy: true, timeout: 5000, maximumAge: 30000 },
    );
  });
}

async function updateLocationByServer(location, coordSystem) {
  const fallback = { location, coord_system: coordSystem, formatted_address: "" };
  try {
    const res = await fetch("/api/route/normalize-location", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ location, coord_system: coordSystem }),
      signal: AbortSignal.timeout(5000),
    });
    return res.ok ? { ...fallback, ...await res.json() } : fallback;
  } catch {
    return fallback;
  }
}

async function loadAmap() {
  const version = ++state.mapLoadVersion;
  clearTimeout(state.mapLoadTimer);
  clearTimeout(state.mapCheckTimer);
  cancelStaticMap();
  state.mapRenderVersion++;
  const previous = state.map;
  state.map = null;
  previous?.destroy();
  state.basemapReady = false;
  state.mapLoading = true;
  els.mapRetry.classList.add("hidden");
  showMapStatus("正在加载地图，请稍等片刻。");
  state.mapLoadTimer = window.setTimeout(() => failMapLoad(version), mapLoadDeadline);
  try {
    const res = await fetch("/api/route/map-config");
    const config = await res.json();
    if (version !== state.mapLoadVersion) return;
    state.amapKey = config.amap_key || "";
    const jsKey = config.amap_js_key || "";
    if (!jsKey) {
      failMapLoad(version);
      return;
    }
    if (config.amap_security_js_code) {
      window._AMapSecurityConfig = { securityJsCode: config.amap_security_js_code };
    }

    if (!state.amapReady) {
      if (!state.amapScriptPromise) {
        state.amapScriptPromise = new Promise((resolve, reject) => {
          const timer = window.setTimeout(() => reject(new Error("AMap JS load timeout")), 10000);
          window.onAmapReady = () => { clearTimeout(timer); resolve(); };
          const script = document.createElement("script");
          script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(jsKey)}&callback=onAmapReady`;
          script.onerror = () => { clearTimeout(timer); reject(new Error("AMap JS load failed")); };
          document.head.appendChild(script);
        }).catch((error) => { state.amapScriptPromise = null; throw error; });
      }
      await state.amapScriptPromise;
      state.amapReady = true;
    }
    if (version !== state.mapLoadVersion) return;

    await new Promise((resolve) => {
      const timer = window.setTimeout(resolve, 4000);
      AMap.plugin(["AMap.Geolocation", "AMap.Geocoder"], () => { clearTimeout(timer); resolve(); });
    });
    if (version !== state.mapLoadVersion) return;

    els.map.classList.remove("hidden");
    els.staticMap.classList.add("hidden");
    els.fallbackMap.classList.add("hidden");
    const map = state.map = new AMap.Map("map", {
      center: normalizeCoord(state.mapData?.origin || els.gps.value) || normalizeCoord(fallbackGps),
      zoom: 14,
      resizeEnable: true,
      viewMode: "2D",
      mapStyle: "amap://styles/normal",
      dragEnable: true,
      scrollWheel: true,
      doubleClickZoom: true,
      keyboardEnable: true,
      touchZoom: true,
      WebGLParams: { preserveDrawingBuffer: true },
    });
    map.setStatus({
      dragEnable: true,
      scrollWheel: true,
      doubleClickZoom: true,
      keyboardEnable: true,
      touchZoom: true,
    });
    const current = () => version === state.mapLoadVersion && state.map === map && state.mapLoading;
    const checkComplete = () => {
      if (!current()) return;
      if (inspectBasemap() === "blank") {
        clearTimeout(state.mapCheckTimer);
        state.mapCheckTimer = window.setTimeout(checkComplete, 400);
        return;
      }
      clearTimeout(state.mapLoadTimer);
      clearTimeout(state.mapCheckTimer);
      state.basemapReady = true;
      state.mapLoading = false;
      renderMap(state.mapData);
    };
    map.on("complete", () => window.requestAnimationFrame(checkComplete));
    clearTimeout(state.mapLoadTimer);
    state.mapLoadTimer = window.setTimeout(() => failMapLoad(version), mapLoadDeadline);
    renderMap(state.mapData);
  } catch (error) {
    if (version !== state.mapLoadVersion) return;
    console.warn("AMap JS load failed", error);
    failMapLoad(version);
  }
}

function failMapLoad(version) {
  if (version !== state.mapLoadVersion) return;
  state.mapLoadVersion++;
  clearTimeout(state.mapLoadTimer);
  clearTimeout(state.mapCheckTimer);
  const map = state.map;
  state.map = null;
  state.mapLoading = false;
  state.basemapReady = false;
  map?.destroy();
  els.mapRetry.classList.remove("hidden");
  renderMap(state.mapData);
}

function inspectBasemap() {
  const canvases = Array.from(els.map.querySelectorAll("canvas"));
  if (!canvases.length) return "unknown";
  let unknown = false;
  for (const canvas of canvases) {
    try {
      if (!canvas.width || !canvas.height) { unknown = true; continue; }
      const sample = document.createElement("canvas");
      sample.width = sample.height = 32;
      const context = sample.getContext("2d");
      context.drawImage(canvas, 0, 0, 32, 32);
      const pixels = context.getImageData(0, 0, 32, 32).data;
      let visible = 0;
      for (let index = 0; index < pixels.length; index += 4) {
        if (pixels[index + 3] < 16) continue;
        visible++;
      }
      // A DOM marker or a thin route must not turn an empty basemap into a success.
      if (visible / (pixels.length / 4) >= 0.05) return "rendered";
    } catch {
      unknown = true;
    }
  }
  return unknown ? "unknown" : "blank";
}

function cancelStaticMap() {
  clearTimeout(state.staticMapTimer);
  els.staticMap.onload = null;
  els.staticMap.onerror = null;
}

function collectRoutePoints(data) {
  const route = Array.isArray(data?.polyline) ? data.polyline.map(normalizeCoord).filter(Boolean) : [];
  const origin = normalizeCoord(data?.origin || els.gps.value);
  const destination = normalizeCoord(data?.destination);
  const waypoints = Array.isArray(data?.waypoints) ? data.waypoints.map(normalizeCoord).filter(Boolean) : [];
  const poiPoints = Array.isArray(data?.pois)
    ? data.pois.map((poi) => ({ ...poi, point: normalizeCoord(poi.location) })).filter((poi) => poi.point)
    : [];
  waypoints.forEach((point, index) => {
    const existing = poiPoints.find((poi) => poi.role === "waypoint" && poi.point.join(",") === point.join(","));
    if (existing) existing.candidate_index = index + 1;
    else poiPoints.push({ name: "途经点 " + (index + 1), point, role: "waypoint", candidate_index: index + 1 });
  });
  return { route, origin, destination, waypoints, poiPoints };
}

function renderMap(data) {
  const version = ++state.mapRenderVersion;
  state.mapData = data || {};
  cancelStaticMap();
  if (state.map && (state.basemapReady || state.mapLoading)) {
    els.staticMap.removeAttribute("src");
    els.map.classList.remove("hidden");
    els.staticMap.classList.add("hidden");
    els.fallbackMap.classList.add("hidden");
    showMapStatus(state.mapLoading ? "正在加载地图，请稍等片刻。" : "");
    renderAmap(state.mapData);
    return;
  }
  if (!state.mapLoading && drawStaticMap(state.mapData, version)) return;
  els.staticMap.removeAttribute("src");
  drawFallback(state.mapData);
  showMapStatus(state.mapLoading || !state.mapLoadVersion ? "正在加载地图，请稍等片刻。" : "地图暂时未能加载，当前为路线示意图，可重试地图。");
}

function renderAmap(data) {
  const { route, origin, destination, poiPoints } = collectRoutePoints(data);
  state.map.clearMap();

  const boundsPoints = [];
  if (route.length > 1) {
    const polyline = new AMap.Polyline({
      path: route,
      strokeColor: routeColor,
      strokeWeight: 8,
      strokeOpacity: 0.9,
      lineJoin: "round",
      lineCap: "round",
    });
    state.map.add(polyline);
    boundsPoints.push(...route);
  }

  const markers = [];
  if (origin) markers.push({ point: origin, title: "起点", color: routeColor, kind: "origin" });
  poiPoints.forEach((poi, index) => markers.push({
    point: poi.point,
    title: formatPoiTitle(poi),
    color: poi.role === "destination" ? "#c84630" : "#f0a202",
    kind: poi.role === "destination" ? "destination" : "poi",
    index: poi.candidate_index || index + 1,
  }));
  const hasDestinationPoi = destination && poiPoints.some((poi) => (
    poi.role === "destination" &&
    Math.abs(poi.point[0] - destination[0]) < 0.000001 &&
    Math.abs(poi.point[1] - destination[1]) < 0.000001
  ));
  if (destination && !hasDestinationPoi) {
    markers.push({ point: destination, title: destinationTitle(data), color: "#c84630", kind: "destination" });
  }

  const longitudes = markers.map((item) => item.point[0]);
  const midpoint = (Math.min(...longitudes) + Math.max(...longitudes)) / 2;
  markers.forEach((item) => {
    const marker = new AMap.Marker({
      position: item.point,
      title: item.title,
      content: createMapMarkerContent(item, item.point[0] > midpoint),
      offset: new AMap.Pixel(-18, -42),
      zIndex: item.kind === "origin" ? 120 : 110,
    });
    state.map.add(marker);
    boundsPoints.push(item.point);
  });

  if (boundsPoints.length > 1) {
    state.map.setFitView(null, true, [48, 48, 48, 48]);
  } else if (origin) {
    state.map.setCenter(origin, true);
  }
}

function destinationTitle(data = {}) {
  const rating = data.destination_rating != null ? ` · ${Number(data.destination_rating).toFixed(1)}分` : "";
  return `${data.destination_name || "目的地"}${rating}`;
}

function formatPoiTitle(poi = {}) {
  const rating = poi.rating != null ? ` · ${Number(poi.rating).toFixed(1)}分` : "";
  return `${poi.name || "POI"}${rating}`;
}

function createMapMarkerContent(item, labelOnLeft = false) {
  const label = item.kind === "origin" ? "起" : item.kind === "destination" ? "终" : String(item.index || "");
  const safeTitle = String(item.title || "POI").replace(/[<>&"]/g, (char) => ({
    "<": "&lt;",
    ">": "&gt;",
    "&": "&amp;",
    "\"": "&quot;",
  }[char]));
  return `
    <div class="map-marker" style="--marker-color:${item.color}">
      <div class="map-marker-dot"><span>${label}</span></div>
      <div class="map-marker-label${labelOnLeft ? " label-left" : ""}">${safeTitle}</div>
    </div>
  `;
}

function drawFallback(data = {}) {
  const { route, origin, destination, poiPoints } = collectRoutePoints(data);
  const svg = els.fallbackMap;
  els.map.classList.add("hidden");
  els.staticMap.classList.add("hidden");
  svg.classList.remove("hidden");
  svg.replaceChildren();
  svg.setAttribute("viewBox", "0 0 1000 700");

  const points = [...route, origin, destination, ...poiPoints.map((poi) => poi.point)].filter(Boolean);
  if (!points.length) {
    const text = createSvg("text", { x: 500, y: 350, "text-anchor": "middle", fill: "#526075", "font-size": 24 });
    text.textContent = "等待路线规划";
    svg.append(text);
    return;
  }

  const lngs = points.map((point) => point[0]);
  const lats = points.map((point) => point[1]);
  const minLng = Math.min(...lngs);
  const maxLng = Math.max(...lngs);
  const minLat = Math.min(...lats);
  const maxLat = Math.max(...lats);
  const spanLng = Math.max(maxLng - minLng, 0.002);
  const spanLat = Math.max(maxLat - minLat, 0.002);

  const project = ([lng, lat]) => [
    80 + ((lng - minLng) / spanLng) * 840,
    620 - ((lat - minLat) / spanLat) * 540,
  ];

  if (route.length > 1) {
    svg.append(createSvg("polyline", {
      points: route.map((point) => project(point).join(",")).join(" "),
      fill: "none",
      stroke: routeColor,
      "stroke-width": 12,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
    }));
  }

  drawMarker(svg, project, origin, "起点", routeColor);
  poiPoints.forEach((poi) => drawMarker(svg, project, poi.point, formatPoiTitle(poi), poi.role === "destination" ? "#c84630" : "#f0a202"));
  if (!poiPoints.some((poi) => poi.role === "destination")) {
    drawMarker(svg, project, destination, destinationTitle(data), "#c84630");
  }
}

function drawStaticMap(data, version) {
  if (!state.amapKey || state.basemapReady || state.mapLoading) return false;
  const { route, origin, destination, poiPoints } = collectRoutePoints(data);
  const points = [...route, origin, destination, ...poiPoints.map((poi) => poi.point)].filter(Boolean);

  const center = points[Math.floor(points.length / 2)] || normalizeCoord(fallbackGps);
  const params = new URLSearchParams({
    key: state.amapKey,
    location: center.join(","),
    zoom: points.length > 1 ? "13" : "16",
    size: "1024*720",
    scale: "2",
  });

  const markerParts = [];
  const pathColor = `0x${routeColor.slice(1)}`;
  if (origin) markerParts.push(`mid,${pathColor},A:${origin.join(",")}`);
  poiPoints.forEach((poi, index) => {
    const label = poi.role === "destination" ? "D" : String(poi.candidate_index || index + 1);
    const color = poi.role === "destination" ? "0xc84630" : "0xf0a202";
    markerParts.push(`mid,${color},${label}:${poi.point.join(",")}`);
  });
  if (destination && !poiPoints.some((poi) => poi.role === "destination")) markerParts.push(`mid,0xc84630,D:${destination.join(",")}`);
  if (markerParts.length) params.set("markers", markerParts.join(";"));

  const pathPoints = route.filter((_, index, list) => list.length <= 90 || index === list.length - 1 || index % Math.ceil(list.length / 90) === 0);
  if (pathPoints.length > 1) {
    params.set("paths", `8,${pathColor},0.9,,,:${pathPoints.map((point) => point.join(",")).join(";")}`);
  }

  drawFallback(data);
  showMapStatus("正在尝试加载静态地图，暂时显示路线示意图。");
  let settled = false;
  const current = () => !settled && version === state.mapRenderVersion && !state.basemapReady && !state.mapLoading;
  els.staticMap.onload = () => {
    if (!current()) return;
    settled = true;
    cancelStaticMap();
    els.fallbackMap.classList.add("hidden");
    els.staticMap.classList.remove("hidden");
    showMapStatus("交互地图暂不可用，当前显示静态地图，可重试交互地图。");
  };
  const failed = () => {
    if (!current()) return;
    settled = true;
    cancelStaticMap();
    els.staticMap.removeAttribute("src");
    drawFallback(data);
    showMapStatus("地图暂时未能加载，当前为路线示意图，可重试地图。");
  };
  els.staticMap.onerror = failed;
  state.staticMapTimer = window.setTimeout(failed, staticMapDeadline);
  els.staticMap.src = `https://restapi.amap.com/v3/staticmap?${params.toString()}`;
  return true;
}

function drawMarker(svg, project, point, label, color) {
  if (!point) return;
  const [x, y] = project(point);
  svg.append(createSvg("circle", { cx: x, cy: y, r: 14, fill: color, stroke: "#ffffff", "stroke-width": 5 }));
  const text = createSvg("text", {
    x: x > 500 ? x - 18 : x + 18, y: y - 18, "text-anchor": x > 500 ? "end" : "start",
    fill: "#18201c", "font-size": 20, "font-weight": 700,
  });
  text.textContent = label;
  svg.append(text);
}

function createSvg(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
  return node;
}

const stageLabels = {
  accepted: "已收到路线需求",
  location: "正在确认起点",
  parsing: "正在理解出行需求",
  planning: "正在理解出行需求",
  clarification: "正在确认目的地和途经点",
  resolving: "正在确认目的地和途经点",
  decision: "正在比较路线",
  routing: "正在比较路线",
  validation: "正在检查通行条件",
  reflection: "正在尝试调整路线",
  result: "本次规划已结束",
  complete: "本次规划已结束",
};

const preferenceLabels = {
  fastest: "时间优先",
  shortest: "距离优先",
  cheapest: "通行费优先",
  min_traffic_lights: "尽量少红绿灯",
  speed: "时间优先",
  distance: "距离优先",
  cost: "通行费优先",
  avoid_congestion: "避开拥堵",
};

function createTextElement(tag, text, className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

function publicMessage(value) {
  if (typeof value !== "string") return "";
  const text = value.trim();
  return /https?:\/\/|Traceback|Exception:|stack trace|\b(?:httpx|uvicorn|ReadTimeout|ConnectError)\b/i.test(text) ? "" : text;
}

function createIconButton(icon, label, className = "tool-button") {
  const button = createTextElement("button", "", className);
  button.type = "button";
  button.title = label;
  button.setAttribute("aria-label", label);
  button.append(createIcon(icon));
  return button;
}

function createIcon(name) {
  const svg = createSvg("svg", { "aria-hidden": "true", focusable: "false" });
  svg.append(createSvg("use", { href: "#ico-" + name }));
  return svg;
}

function scrollChat() {
  els.chat.scrollTop = els.chat.scrollHeight;
}

function addMessage(role, text) {
  const label = role === "user" ? "你的需求" : "MapAgent";
  const row = createTextElement("article", "", "message message-" + role);
  row.setAttribute("aria-label", label);
  const bubble = createTextElement("div", "", "message-bubble");
  if (text) bubble.append(createTextElement("p", text, "message-text"));
  row.append(bubble);
  els.chat.append(row);
  scrollChat();
  return bubble;
}

function renderWelcome() {
  addMessage("agent", "你好，今天想去哪儿，或想做点什么？还没定地点的话，我们可以先看看附近适合徒步、散步或喝咖啡的地方。");
}

function detailItem(message, lines = []) {
  const item = document.createElement("li");
  if (message) item.append(createTextElement("strong", message));
  lines.filter(Boolean).forEach((line) => item.append(createTextElement("p", line)));
  return item;
}

function detailList(parent, title, items, tone = "") {
  if (!items.length) return;
  const panel = createTextElement("section", "", "route-panel" + (tone ? " " + tone : ""));
  const list = createTextElement("ul", "", "detail-list");
  list.append(...items);
  panel.append(createTextElement("h3", title), list);
  parent.append(panel);
}

function appendReview(parent, data, successful) {
  const issues = (Array.isArray(data.validation?.issues) ? data.validation.issues : [])
    .map((issue) => ({ issue, message: publicMessage(issue?.message), suggestion: publicMessage(issue?.suggestion) }))
    .filter(({ message }) => message);
  if (issues.length) {
    detailList(parent, "路线检查", issues.map(({ message, suggestion }) => detailItem(message, [suggestion])),
      issues.some(({ issue }) => issue.level === "error") ? "error" : "warn");
  } else if (successful && data.validation?.passed === true) {
    const check = createTextElement("section", "", "route-panel");
    check.append(createTextElement("h3", "路线检查"), createTextElement("p",
      "已按可用地图数据检查你设置的出行要求。无法确认的条件会另行提示。", "check-summary"));
    parent.append(check);
  }

  const rounds = Array.isArray(data.reflection_trace) ? data.reflection_trace : [];
  const revisions = rounds.filter((round) => round && Number(round.round ?? round.round_index ?? 1) > 0);
  detailList(parent, "路线调整", revisions.map((round, index) => {
    const changes = (Array.isArray(round.changes) ? round.changes : [round.changes]).map(publicMessage);
    const outcomes = { passed: "复查通过", rejected: "复查后仍有冲突", unavailable: "暂时无法完成复查" };
    const outcome = outcomes[round.result] || publicMessage(round.result);
    return detailItem("第 " + (round.round ?? round.round_index ?? index + 1) + " 次调整", [
      publicMessage(round.reason),
      ...changes,
      outcome,
    ]);
  }));

  const actions = Array.isArray(data.next_actions) ? data.next_actions.map(publicMessage).filter(Boolean) : [];
  detailList(parent, "可以怎么做", actions.map((message) => createTextElement("li", message)));
}

function getRouteStatus(data) {
  if (!data || typeof data !== "object") return "temporarily_unavailable";
  if (data.validation?.passed === false && (data.status === "success" || !data.status)) return "no_feasible_route";
  return data.status || (data.distance_km != null ? "success" : "temporarily_unavailable");
}

function appendAlternatives(parent, alternatives) {
  const candidates = (Array.isArray(alternatives) ? alternatives : [])
    .filter((item) => item && typeof item === "object" && !item.selected && item.validation_passed !== false
      && item.validation?.passed !== false);
  detailList(parent, "备选路线", candidates.map((item, index) => {
    const metrics = [
      item.distance_km != null ? item.distance_km + " 公里" : "",
      item.eta_minutes != null ? item.eta_minutes + " 分钟" : "",
      item.traffic_lights != null ? item.traffic_lights + " 个红绿灯" : "红绿灯数量未知",
      item.tolls != null ? "通行费 " + item.tolls + " 元" : "",
    ].filter(Boolean).join(" · ");
    return detailItem(preferenceLabels[item.strategy] || preferenceLabels[item.preference] || "备选路线 " + (index + 1), [metrics]);
  }));
}

function appendFeedback(parent, data) {
  const contextKey = data.feedback_context_key;
  const strategy = data.feedback_strategy;
  if (!contextKey || !strategy) return;

  const group = createTextElement("div", "", "feedback-actions");
  const status = createTextElement("p", "", "feedback-status");
  status.setAttribute("role", "status");
  const buttons = [["like", "路线有帮助", 1], ["dislike", "路线没帮助", -1]].map(([icon, label, score]) => {
    const button = createIconButton(icon, label);
    button.addEventListener("click", async () => {
      if (button.disabled) return;
      buttons.forEach((item) => { item.disabled = true; });
      status.textContent = "正在提交反馈…";
      try {
        const response = await fetch("/api/route/feedback", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ context_key: contextKey, strategy, feedback_score: score }),
        });
        if (!response.ok) throw new Error("无法提交反馈");
        status.textContent = "反馈已记录。";
      } catch {
        status.textContent = "未能提交反馈，可以重试。";
        buttons.forEach((item) => { item.disabled = false; });
      }
    });
    return button;
  });
  group.append(...buttons, status);
  const feedback = createTextElement("section", "", "route-panel");
  feedback.append(createTextElement("h3", "这条路线有帮助吗？"), group);
  parent.append(feedback);
}

function appendMetrics(parent, data) {
  const metrics = createTextElement("dl", "", "metric-grid");
  const metricsData = [
    ["总距离", data.distance_km, " 公里"],
    ["预计耗时", data.eta_minutes, " 分钟"],
    ["红绿灯", data.traffic_lights, " 个"],
    ["预计通行费", data.tolls, " 元"],
    ["路况", data.road_status, ""],
    ...(data.weather ? [["天气", data.weather, ""]] : []),
  ];
  metricsData.forEach(([label, value, unit]) => {
    const group = document.createElement("div");
    group.append(createTextElement("dt", label), createTextElement("dd", value == null ? "未知" : value + unit));
    metrics.append(group);
  });
  parent.append(metrics);
}

function appendSuggestions(parent, report) {
  if (!Array.isArray(report.suggestions) || !report.suggestions.length) return;
  const section = createTextElement("section", "", "trip-suggestions");
  section.append(createTextElement("h3", "出行管家建议"));
  for (const suggestion of report.suggestions) {
    const card = createTextElement("article", "", "route-panel suggestion-card");
    card.append(createTextElement("strong", suggestion.title), createTextElement("p", suggestion.content));
    if (suggestion.reason) card.append(createTextElement("small", suggestion.reason));
    const group = createTextElement("div", "", "feedback-actions");
    const status = createTextElement("p", "", "feedback-status");
    status.setAttribute("role", "status");
    const buttons = [["accept", "采纳"], ["dismiss", "不感兴趣"]].map(([action, label]) => {
      const button = createTextElement("button", label);
      button.type = "button";
      button.addEventListener("click", async () => {
        if (button.disabled) return;
        buttons.forEach((item) => { item.disabled = true; });
        status.textContent = "正在提交…";
        try {
          const response = await fetch("/api/route/suggestion-feedback", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              user_id: report.user_id, trip_id: report.trip_id, suggestion_id: suggestion.suggestion_id,
              action, learning_tags: suggestion.learning_tags,
            }),
          });
          if (!response.ok) throw new Error();
          status.textContent = action === "accept" ? "已采纳" : "已记录为不感兴趣";
        } catch {
          status.textContent = "未能提交，可以重试。";
          buttons.forEach((item) => { item.disabled = false; });
        }
      });
      return button;
    });
    group.append(...buttons, status);
    card.append(group);
    section.append(card);
  }
  parent.append(section);
}

function appendRouteDetails(turn, data, successful) {
  const content = createTextElement("div", "", "route-detail-content");
  if (successful) {
    appendMetrics(content, data);
    const selection = publicMessage(data.selection_summary);
    if (selection) content.append(createTextElement("p", selection, "route-order"));
  }
  appendReview(content, data, successful);
  if (successful) {
    appendAlternatives(content, data.alternatives);
    if (Array.isArray(data.steps) && data.steps.length) {
      const steps = createTextElement("details", "", "directions");
      const list = createTextElement("ol", "", "steps");
      list.append(...data.steps.map((step) => createTextElement("li", typeof step === "string" ? step : step?.instruction || "继续行驶")));
      steps.append(createTextElement("summary", "行车步骤"), list);
      content.append(steps);
    }
    appendFeedback(content, data);
  }
  if (!content.children.length) return;

  const details = createTextElement("details", "", "route-details");
  const summary = createTextElement("summary", "", "tool-button detail-toggle");
  summary.title = "查看规划详情";
  summary.setAttribute("aria-label", "查看规划详情");
  summary.append(createIcon("details"));
  details.append(summary, content);
  turn.bubble.append(details);
}

function appendNavigation(parent, data) {
  const origin = normalizeCoord(data.origin);
  const destination = normalizeCoord(data.destination);
  const stops = (data.waypoints || []).map(normalizeCoord);
  if (!origin || !destination || stops.some((stop) => !stop) || data.validation?.passed === false) return;

  const names = (data.pois || []).filter((poi) => poi.role === "waypoint");
  const points = [origin, ...stops, destination];
  const labels = ["起点", ...stops.map((_, i) => names[i]?.name || "途经点 " + (i + 1)), data.destination_name || "目的地"];
  const place = (i) => points[i].join(",") + "," + labels[i].replaceAll(",", "，");
  const policy = data.intent?.avoid_highways ? "3" : data.intent?.avoid_tolls ? "2" : "0";

  // AMap's web URI accepts a single via point. For longer trips, keep every leg in order.
  const split = stops.length > 1;
  const count = split ? points.length - 1 : 1;
  const links = createTextElement("div", "", "navigation-links");
  for (let i = 0; i < count; i++) {
    const end = split ? i + 1 : points.length - 1;
    const params = new URLSearchParams({
      from: place(i), to: place(end), mode: "car", policy, src: "MapAgent", callnative: "1",
    });
    if (stops.length === 1) params.set("via", place(1));
    const link = createTextElement("a", "", "navigation-link");
    const label = split ? "第 " + (i + 1) + " 段 · 到" + labels[end] : "用高德地图导航";
    link.href = "https://uri.amap.com/navigation?" + params;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.title = "在高德地图打开：" + labels[i] + " → " + labels[end];
    link.append(createIcon("route"), createTextElement("span", label));
    links.append(link);
  }
  parent.append(links, createTextElement("p",
    (split ? "高德分段导航" : "高德会重新算路") + "，请核对路线和避让要求。", "navigation-note"));
}

function renderResult(turn, data, status) {
  const successful = status === "success";
  const descriptions = {
    no_feasible_route: "我暂时没找到能同时满足这些要求的路线。你可以调整出行条件，我再帮你找。",
    temporarily_unavailable: "路线服务暂时没有返回完整结果，你可以稍后再试。",
    invalid_request: "我还需要更明确的目的地或出行条件。你可以补充后再发给我。",
    needs_clarification: "还有出行条件需要你确认一下。",
  };
  const message = publicMessage(data.narration) || publicMessage(data.reason || data.message)
    || (successful ? "我找到了一条符合出行要求的路线，已经为你标在地图上。" : descriptions[status] || descriptions.temporarily_unavailable);
  turn.bubble.replaceChildren(createTextElement("p", message, "message-text"));

  if (successful) {
    const map = createIconButton("map", "在地图查看此路线");
    map.addEventListener("click", () => {
      renderMap(data);
      els.mapPane.focus({ preventScroll: true });
      if (window.matchMedia("(max-width: 880px)").matches) els.mapPane.scrollIntoView({ block: "start" });
    });
    turn.bubble.append(map);
    appendNavigation(turn.bubble, data);
    appendSuggestions(turn.bubble, data);
  }
  if (status === "temporarily_unavailable") {
    const retry = createIconButton("retry", "重试当前路线");
    retry.addEventListener("click", () => {
      if (state.activeTurn === turn && !state.isPlanning) return submitPayload(turn.payload, "重试刚才的路线");
    });
    turn.interactions.push(retry);
    turn.bubble.append(retry);
  }
  appendRouteDetails(turn, data, successful);
}

function updateWaypointRows() {
  const rows = Array.from(els.waypoints.children);
  els.addWaypoint.disabled = rows.length >= 16;
  rows.forEach((row, index) => {
    const ordinal = "第 " + (index + 1) + " 个途经点";
    row.querySelector("input").setAttribute("aria-label", ordinal);
    row.querySelectorAll("button").forEach((button) => {
      button.setAttribute("aria-label", button.title + ordinal);
    });
    row.querySelector("[data-move='up']").disabled = index === 0;
    row.querySelector("[data-move='down']").disabled = index === rows.length - 1;
  });
}

function addWaypoint(value = "", focus = true) {
  if (els.addWaypoint.disabled) return;
  const item = document.createElement("li");
  const row = document.createElement("div");
  row.className = "waypoint-row";
  const input = document.createElement("input");
  input.type = "text";
  input.value = value;
  input.placeholder = "输入地点";
  if (value) state.explicitWaypoints = true;
  input.addEventListener("input", () => {
    if (input.value.trim()) state.explicitWaypoints = true;
  });
  row.append(input);

  const actions = [
    ["up", "上移", "up", () => item.previousElementSibling?.before(item)],
    ["down", "下移", "down", () => item.nextElementSibling?.after(item)],
    ["close", "移除", "remove", () => {
      const replacement = item.nextElementSibling || item.previousElementSibling;
      item.remove();
      (replacement?.querySelector("input") || els.addWaypoint).focus();
    }],
  ];
  actions.forEach(([icon, title, move, execute]) => {
    const button = createIconButton(icon, title, "tool-button waypoint-action");
    button.dataset.move = move;
    button.addEventListener("click", () => {
      execute();
      updateWaypointRows();
      if (move !== "remove") (button.disabled ? input : button).focus();
    });
    row.append(button);
  });
  item.append(row);
  els.waypoints.append(item);
  updateWaypointRows();
  if (focus) input.focus();
}

function renderClarification(turn, data) {
  const clarification = data.clarification;
  const slots = clarification.pending_slots;
  const prompt = publicMessage(data.narration) || publicMessage(clarification.prompt) || "我找到几个地点，请选一个。";
  turn.bubble.replaceChildren(createTextElement("p", prompt, "message-text"));
  const candidatePoints = [];

  slots.forEach((slot) => {
    const list = createTextElement("div", "", "choice-list");
    if (slots.length > 1) {
      list.append(createTextElement("p", slot.question || slot.keyword || "请选择地点", "choice-group-title"));
    }
    const candidates = slot.candidates || [];
    const compare = data.intent?.activity && slot.slot_id === "destination" && candidates.length > 1;
    const distances = candidates.map((item) => item.distance_m).filter(Number.isFinite);
    const ratings = candidates.map((item) => item.rating).filter(Number.isFinite);
    candidates.forEach((candidate, index) => {
      const button = createTextElement("button", "", "choice");
      button.type = "button";
      const name = createTextElement("strong", (compare ? (index + 1) + ". " : "") + (candidate.name || "未命名地点"));
      const meters = candidate.distance_m;
      const distance = meters >= 1000 ? (meters / 1000).toFixed(1) + " 公里" : meters + " 米";
      const facts = [];
      if (meters != null) facts.push("直线约 " + distance);
      if (candidate.rating != null) facts.push(Number(candidate.rating).toFixed(1) + " 分");
      button.append(name);
      if (compare && distances.length === candidates.length && meters === Math.min(...distances)) {
        facts.push("候选中最近");
      }
      if (compare && ratings.length > 1 && candidate.rating === Math.max(...ratings)) {
        const tied = ratings.filter((score) => score === candidate.rating).length > 1;
        facts.push(ratings.length < candidates.length ? "已知最高分" : tied ? "并列最高分" : "评分最高");
      }
      if (facts.length) button.append(createTextElement("small", facts.join(" · "), "choice-facts"));
      if (candidate.address) button.append(createTextElement("small", candidate.address));
      button.addEventListener("click", () => {
        if (state.activeTurn !== turn || state.isPlanning) return;
        const indexValue = index + 1;
        const selection = candidate.location || candidate.id
          ? { location: candidate.location, id: candidate.id, index: indexValue }
          : indexValue;
        const payload = {
          ...turn.payload,
          poi_selections: { ...turn.payload.poi_selections, [slot.slot_id]: selection },
        };
        return submitPayload(payload, "选 " + (candidate.name || "这个地点") + (candidate.address ? " · " + candidate.address : ""));
      });
      turn.interactions.push(button);
      list.append(button);
      candidatePoints.push({ ...candidate, role: "candidate", candidate_index: index + 1 });
    });
    turn.bubble.append(list);
  });
  renderMap({ origin: turn.payload.current_gps, pois: candidatePoints });
}

function setTurnProgress(turn, event) {
  if (state.activeTurn !== turn || event.stage === "result" || event.stage === "complete") return;
  const message = event.stage === "decision" && /天气/.test(event.message || "")
    ? "正在查询目的地天气" : stageLabels[event.stage];
  if (message) turn.progress.textContent = message;
  restartProgressTimer(turn);
}

function restartProgressTimer(turn) {
  clearTimeout(state.progressTimer);
  state.progressTimer = window.setTimeout(() => {
    if (state.activeTurn === turn && state.isPlanning) turn.progress.textContent = "还在处理，请稍等片刻。";
  }, 10000);
}

async function requestRoute(payload, onStage, signal) {
  const options = {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/x-ndjson, application/json" },
    body: JSON.stringify(payload),
    signal,
  };
  let response = await fetch("/api/route/quick/stream", options);
  if (response.status === 404 || response.status === 405) {
    response = await fetch("/api/route/quick", options);
  }
  if (response.status === 422) return { status: "invalid_request" };
  if (!response.ok) throw new Error("路线服务暂时不可用");
  if (response.headers.get("Content-Type")?.includes("application/json")) {
    const data = await response.json();
    return data.type === "result" ? data.report : data;
  }

  const reader = response.body?.getReader();
  if (!reader) throw new Error("路线服务未返回状态");
  const decoder = new TextDecoder();
  let buffer = "";
  let finalReport;
  function consume(line) {
    if (!line.trim()) return;
    const event = JSON.parse(line);
    if (event.type === "stage") onStage(event);
    if (event.type === "result") finalReport = event.report;
  }

  try {
    while (!finalReport) {
      const { done, value } = await reader.read();
      if (done) {
        consume(buffer + decoder.decode());
        break;
      }
      const lines = (buffer + decoder.decode(value, { stream: true })).split("\n");
      buffer = lines.pop();
      lines.forEach(consume);
    }
  } finally {
    reader.cancel().catch(() => {});
    reader.releaseLock();
  }
  if (!finalReport || typeof finalReport !== "object") throw new Error("路线服务未返回完整结果");
  return finalReport;
}

function getRouteInput() {
  const waypoints = Array.from(els.waypoints.querySelectorAll("input"), (input) => input.value.trim()).filter(Boolean);
  return {
    query: els.query.value.trim(),
    user_id: "demo_user",
    destination: els.destination.value.trim(),
    ...(waypoints.length || state.explicitWaypoints ? { waypoints } : {}),
    ...(els.preference.value ? { preference: els.preference.value } : {}),
    current_gps: els.gps.value.trim(),
    coord_system: state.coordSystem,
    max_reflection_rounds: 2,
    ...(els.arrivalDeadline.value ? { arrival_deadline_minutes: Number(els.arrivalDeadline.value) } : {}),
    ...(els.budget.value ? { budget_limit: Number(els.budget.value) } : {}),
    ...(els.vehicle.value ? { vehicle_type: els.vehicle.value } : {}),
    ...(els.avoidHighways.checked ? { avoid_highways: true } : {}),
    ...(els.avoidTolls.checked ? { avoid_tolls: true } : {}),
    ...(els.avoidRoads.value.trim() ? { avoid_roads: els.avoidRoads.value.split(/[,，、]/).map((road) => road.trim()).filter(Boolean) } : {}),
  };
}

const toolPanels = {
  trip: { button: els.tripTool, panel: els.tripPanel, input: els.destination },
  preferences: { button: els.preferencesTool, panel: els.preferencesPanel, input: els.preference },
  location: { button: els.locationTool, panel: els.locationPanel, input: els.origin },
};

function setOpenPanel(name = "", restoreFocus = false) {
  const previous = state.openPanel;
  if (previous === toolPanels.location && name !== "location") state.submitAfterOrigin = false;
  if (previous) {
    previous.panel.hidden = true;
    previous.button.setAttribute("aria-expanded", "false");
  }
  const next = toolPanels[name] || null;
  state.openPanel = next;
  if (next) {
    next.panel.hidden = false;
    next.button.setAttribute("aria-expanded", "true");
    next.input.focus();
    if (name === "location" && els.gps.value) next.input.select();
  } else if (restoreFocus) {
    previous?.button.focus();
  }
}

function handleToolDismiss(event) {
  const current = state.openPanel;
  if (!current) return;
  if (event.type === "keydown" && event.key === "Escape") {
    event.preventDefault();
    setOpenPanel("", true);
  } else if (event.type === "pointerdown" && !current.panel.contains(event.target) && !current.button.contains(event.target)) {
    setOpenPanel();
  }
}

function handleComposerKey(event) {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing || state.composing || event.keyCode === 229) return;
  event.preventDefault();
  if (!state.isPlanning) els.form.requestSubmit();
}

function draftSummary(payload) {
  const parts = [
    payload.query,
    payload.destination && "目的地 · " + payload.destination,
    Array.isArray(payload.waypoints)
      ? (payload.waypoints.length ? "依次途经 · " + payload.waypoints.join(" → ") : "不设途经点") : "",
    preferenceLabels[payload.preference],
    payload.arrival_deadline_minutes != null ? payload.arrival_deadline_minutes + " 分钟内到达" : "",
    payload.budget_limit != null ? "通行费不超过 " + payload.budget_limit + " 元" : "",
    payload.vehicle_type ? ({ sedan: "小客车", ev: "电动汽车", truck: "货车" })[payload.vehicle_type] : "",
    payload.avoid_highways && "避免高速",
    payload.avoid_tolls && "避免收费",
    payload.avoid_roads?.length ? "避让 · " + payload.avoid_roads.join("、") : "",
    state.originManuallySet && "起点 · " + (els.origin.value || payload.current_gps),
  ];
  return parts.filter(Boolean).join("\n");
}

function resetComposer() {
  const origin = els.gps.value;
  const name = els.origin.value;
  els.form.reset();
  els.gps.value = origin;
  els.origin.value = name;
  els.waypoints.replaceChildren();
  updateWaypointRows();
  els.vehicleHint.hidden = true;
  state.explicitWaypoints = false;
  setOpenPanel();
}

async function submitRoute() {
  if (state.isPlanning) return;
  if ([els.arrivalDeadline, els.budget].some((input) => input.validity?.valid === false)) {
    setOpenPanel("preferences");
    els.form.reportValidity();
    return;
  }
  if (!els.form.reportValidity()) return;

  const payload = getRouteInput();
  if (!payload.query && !payload.destination) {
    setStatus("请填写目的地或出行需求");
    els.query.focus();
    return;
  }
  if (!normalizeCoord(payload.current_gps)) {
    setStatus("请确认出发地");
    setOpenPanel("location");
    state.submitAfterOrigin = true;
    if (els.originChoices.hidden) await searchOrigin();
    return;
  }

  const userText = draftSummary(payload);
  resetComposer();
  els.query.focus({ preventScroll: true });
  await submitPayload({ ...payload, poi_selections: {} }, userText);
}

function updatePlanning(active) {
  state.isPlanning = active;
  els.submit.disabled = active;
}

async function submitPayload(payload, userText) {
  if (state.isPlanning) return;
  state.activeTurn?.interactions.forEach((control) => { control.disabled = true; });
  addMessage("user", userText);
  const bubble = addMessage("agent", "正在思考…");
  bubble.classList.add("thinking");
  const progress = createTextElement("p", "", "thinking-stage");
  bubble.append(progress);
  const turn = { bubble, payload, progress, interactions: [], abort: new AbortController() };
  state.activeTurn = turn;
  updatePlanning(true);
  state.locationVersion++;
  if (els.address.textContent?.startsWith("正在重新定位")) {
    setAddress(payload.current_gps === fallbackGps ? "本次使用深圳演示起点。" : "本次沿用当前起点。");
  }
  setStatus("正在规划");
  restartProgressTimer(turn);
  scrollChat();
  renderMap({ origin: payload.current_gps });

  let data;
  try {
    data = await requestRoute(payload, (event) => setTurnProgress(turn, event), turn.abort.signal);
  } catch (error) {
    if (state.activeTurn !== turn) return;
    console.warn("Route request failed", error);
    data = { status: "temporarily_unavailable" };
  }
  if (state.activeTurn !== turn) return;

  clearTimeout(state.progressTimer);
  const status = getRouteStatus(data);
  const finishedNearBottom = els.chat.scrollHeight - els.chat.clientHeight - els.chat.scrollTop < 80;
  turn.bubble.classList.remove("thinking");
  updatePlanning(false);
  if (status === "needs_clarification" && data.clarification?.pending_slots?.length) {
    setStatus("待确认地点");
    renderClarification(turn, data);
  } else {
    setStatus(status === "success" ? "路线已就绪" : "规划结果已返回");
    renderResult(turn, data || {}, status);
    if (status === "success") renderMap(data);
  }
  if (finishedNearBottom) {
    // Long advice lists shouldn't push the route summary and navigation above the viewport.
    if (bubble.offsetHeight > els.chat.clientHeight) {
      els.chat.scrollTop += bubble.getBoundingClientRect().top - els.chat.getBoundingClientRect().top - 12;
    } else {
      scrollChat();
    }
  }
}

function clearRoute() {
  state.activeTurn?.abort.abort();
  state.activeTurn = null;
  clearTimeout(state.progressTimer);
  updatePlanning(false);
  resetComposer();
  els.chat.replaceChildren();
  renderWelcome();
  setStatus("已开始新对话");
  renderMap({ origin: els.gps.value });
}

els.locate.addEventListener("click", locateUser);
els.mapRetry.addEventListener("click", loadAmap);
Object.entries(toolPanels).forEach(([name, entry]) => {
  entry.button.addEventListener("click", () => setOpenPanel(state.openPanel === entry ? "" : name));
});
document.addEventListener("pointerdown", handleToolDismiss);
document.addEventListener("keydown", handleToolDismiss);
els.form.addEventListener("submit", (event) => {
  event.preventDefault();
  submitRoute();
});
els.query.addEventListener("keydown", handleComposerKey);
els.query.addEventListener("compositionstart", () => { state.composing = true; });
els.query.addEventListener("compositionend", () => { state.composing = false; });
els.addWaypoint.addEventListener("click", () => addWaypoint());
els.vehicle.addEventListener("change", () => {
  els.vehicleHint.hidden = els.vehicle.value !== "truck";
});
els.demo.addEventListener("click", () => {
  els.query.value = "我想先去深圳人才公园，再到深圳湾公园，路上尽量少等红绿灯。";
  setStatus("示例已填入");
  els.query.focus();
});
els.clear.addEventListener("click", () => {
  clearRoute();
  els.query.focus();
});
els.origin.addEventListener("input", editOrigin);
els.origin.addEventListener("compositionend", editOrigin);
els.origin.addEventListener("keydown", handleOriginKey);

renderWelcome();
renderMap({});
loadAmap();
locateUser();

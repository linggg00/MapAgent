const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const webDir = path.join(__dirname, "..", "web");
const html = fs.readFileSync(path.join(webDir, "index.html"), "utf8");
const css = fs.readFileSync(path.join(webDir, "styles.css"), "utf8");
const client = fs.readFileSync(path.join(webDir, "app.js"), "utf8");
// Load the route functions without automatically calling browser geolocation or map APIs.
const app = client.split('els.locate.addEventListener("click", locateUser)')[0];

class Element {
  constructor(tag = "div") {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.value = "";
    this.textContent = "";
    this.className = "";
    this.attributes = {};
    this.listeners = {};
    const classes = new Set();
    this.classList = {
      contains: (key) => classes.has(key),
      add: (key) => classes.add(key),
      remove: (key) => classes.delete(key),
      toggle: (key, enabled) => enabled ? classes.add(key) : classes.delete(key),
    };
  }

  append(...children) {
    for (const child of children) {
      child.parent = this;
      this.children.push(child);
    }
  }

  replaceChildren(...children) {
    this.children.length = 0;
    this.append(...children);
  }

  addEventListener(name, handler) {
    this.listeners[name] = handler;
  }

  querySelectorAll(selector) {
    const attribute = selector.match(/^\[data-move='(.+)'\]$/);
    const matches = (child) => attribute ? child.dataset.move === attribute[1] : child.tag === selector;
    return this.children.flatMap((child) => [
      ...(matches(child) ? [child] : []),
      ...child.querySelectorAll(selector),
    ]);
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0];
  }

  get previousElementSibling() {
    return this.parent.children[this.parent.children.indexOf(this) - 1];
  }

  before(item) {
    item.remove();
    this.parent.children.splice(this.parent.children.indexOf(this), 0, item);
  }

  remove() {
    this.parent.children.splice(this.parent.children.indexOf(this), 1);
  }

  contains(node) {
    return this === node || this.children.some((child) => child.contains(node));
  }

  focus() { this.focused = true; }
  select() { this.selected = true; }
  setAttribute(name, value) { this.attributes[name] = value; }
  removeAttribute(name) { delete this.attributes[name]; }
}

function loadApp() {
  const nodes = new Map(
    Array.from(html.matchAll(/id="([^"]+)"/g), ([, id]) => [id, new Element()]),
  );
  const document = {
    querySelector: (selector) => {
      assert.ok(nodes.has(selector.slice(1)), "Missing HTML element " + selector);
      return nodes.get(selector.slice(1));
    },
    createElement: (tag) => new Element(tag),
    createElementNS: (_, tag) => new Element(tag),
  };
  const context = vm.createContext({
    document, TextDecoder, URLSearchParams, AbortController, console,
    window: { setTimeout: () => 1, matchMedia: () => ({ matches: false }) },
    clearTimeout: () => {},
  });
  vm.runInContext(app, context);
  nodes.get("routeForm").reportValidity = () => true;
  nodes.get("routeForm").reset = () => {
    nodes.get("queryInput").value = "";
    nodes.get("destinationInput").value = "";
  };
  return { context, nodes, evaluate: (source) => vm.runInContext(source, context) };
}

function contents(node) {
  return [node.textContent, ...node.children.map(contents)].filter(Boolean).join(" ");
}

test("a suggestion in a chat turn retries failed feedback and uses its own trip", async () => {
  const { context, evaluate, nodes } = loadApp();
  const requests = [];
  context.fetch = async (url, options) => {
    requests.push([url, JSON.parse(options.body)]);
    return { ok: requests.length > 1 };
  };
  evaluate(`renderResult({ bubble: addMessage("agent"), interactions: [] }, {
    user_id: "u1", trip_id: "t2", suggestions: [{ suggestion_id: "s3", title: "预留时间",
      content: "预计需要 45 分钟。", reason: "预约行程", learning_tags: ["time_buffer"] }]
  }, "success")`);
  const chat = nodes.get("chatLog");
  const buttons = chat.querySelectorAll("button");
  const accept = buttons.find(button => button.textContent === "采纳");
  const dismiss = buttons.find(button => button.textContent === "不感兴趣");
  await accept.listeners.click();
  assert.match(contents(chat), /未能提交/);
  await dismiss.listeners.click();
  await accept.listeners.click();
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[1], ["/api/route/suggestion-feedback", {
    user_id: "u1", trip_id: "t2", suggestion_id: "s3", action: "dismiss", learning_tags: ["time_buffer"]
  }]);
  assert.match(contents(chat), /已记录为不感兴趣/);
});

function mapHarness() {
  const app = loadApp();
  const { context, nodes } = app;
  const timers = new Map();
  let now = 0;
  let nextTimer = 0;
  context.window.setTimeout = (callback, delay) => {
    timers.set(++nextTimer, { callback, at: now + delay });
    return nextTimer;
  };
  context.clearTimeout = (id) => timers.delete(id);
  context.window.requestAnimationFrame = (callback) => callback();
  const maps = [];
  const container = nodes.get("map");
  container.getBoundingClientRect = () => container.classList.contains("hidden")
    ? { width: 0, height: 0 } : { width: 600, height: 400 };
  class FakeMap {
    constructor(id, options) {
      this.options = options;
      this.listeners = {};
      this.moves = [];
      this.bounds = [];
      this.containerVisibleAtConstruction = !container.classList.contains("hidden")
        && container.getBoundingClientRect().width > 0;
      maps.push(this);
    }
    setStatus() {}
    on(name, callback) { this.listeners[name] = callback; }
    off(name) { delete this.listeners[name]; }
    clearMap() {}
    add() {}
    setCenter(...args) { this.moves.push(args); }
    setFitView(...args) { this.bounds.push(args); }
    destroy() { this.destroyed = true; }
    complete() { this.listeners.complete?.(); }
  }
  context.AMap = context.window.AMap = {
    Map: FakeMap,
    Marker: class {},
    Polyline: class {},
    Pixel: class {},
    plugin: (_, callback) => callback(),
  };
  context.fetch = async () => ({ json: async () => ({ amap_key: "test-map", amap_js_key: "test-js" }) });
  context.document.head = { appendChild: () => context.window.onAmapReady() };
  return {
    ...app, maps,
    advance(ms) {
      now += ms;
      for (const [id, timer] of [...timers]) {
        if (timer.at <= now && timers.delete(id)) timer.callback();
      }
    },
  };
}

test("map initialization uses a visible container and the current origin without changing planning input", async () => {
  const { evaluate, maps, nodes } = mapHarness();
  evaluate('els.gps.value = "113.25,23.14"; renderMap({ origin: "114.1,22.6" });');
  await evaluate("loadAmap()");
  assert.equal(maps[0].containerVisibleAtConstruction, true);
  assert.deepEqual(Array.from(maps[0].options.center), [114.1, 22.6]);
  assert.equal(nodes.get("gpsInput").value, "113.25,23.14");
  assert.equal(evaluate("state.amapReady"), true);
  assert.equal(evaluate("state.basemapReady"), false);
  assert.match(contents(nodes.get("mapStatus")), /加载/);
});

test("fallback map center is only a viewport and center and fit transitions are immediate", async () => {
  const { evaluate, maps, nodes } = mapHarness();
  await evaluate("loadAmap()");
  assert.ok(Array.isArray(maps[0].options.center));
  assert.deepEqual(Array.from(maps[0].options.center), [113.963041, 22.801446]);
  assert.equal(nodes.get("gpsInput").value, "");
  maps[0].complete();
  evaluate('renderMap({origin:"113,22"});');
  assert.equal(maps[0].moves.at(-1)[1], true);
  evaluate('renderMap({origin:"113,22",destination:"114,23",polyline:[[113,22],[114,23]]});');
  assert.equal(maps[0].bounds.at(-1)[1], true);
});

test("basemap completion cancels its deadline and keeps the latest route interactive", async () => {
  const { evaluate, maps, nodes, advance } = mapHarness();
  evaluate('renderMap({origin:"113,22"});');
  await evaluate("loadAmap()");
  evaluate('renderMap({origin:"113,22",destination:"115,24"});');
  maps[0].complete();
  advance(20000);
  assert.equal(evaluate("state.basemapReady"), true);
  assert.equal(maps[0].destroyed, undefined);
  assert.equal(nodes.get("map").classList.contains("hidden"), false);
  assert.equal(nodes.get("staticMap").classList.contains("hidden"), true);
  assert.equal(evaluate("state.mapData.destination"), "115,24");
  assert.equal(nodes.get("mapStatus").classList.contains("hidden"), true);
});

test("a missing basemap completion falls back to a real static map of the latest route", async () => {
  const { evaluate, maps, nodes, advance } = mapHarness();
  evaluate('renderMap({origin:"113,22",destination:"114,23"});');
  await evaluate("loadAmap()");
  const lateComplete = maps[0].listeners.complete;
  evaluate('renderMap({origin:"113,22",destination:"115,24"});');
  advance(10000);
  const image = nodes.get("staticMap");
  assert.match(decodeURIComponent(image.src), /115,24/);
  assert.equal(typeof image.onload, "function");
  image.onload();
  assert.equal(evaluate("state.basemapReady"), false);
  assert.equal(image.classList.contains("hidden"), false);
  assert.match(contents(nodes.get("mapStatus")), /静态地图/);
  assert.equal(nodes.get("mapRetryBtn").classList.contains("hidden"), false);
  lateComplete?.();
  assert.equal(image.classList.contains("hidden"), false);
  assert.equal(evaluate("state.mapData.destination"), "115,24");
});

test("SDK complete with a readable blank canvas still reaches the static fallback deadline", async () => {
  const { evaluate, maps, nodes, advance } = mapHarness();
  evaluate('renderMap({origin:"113,22"}); inspectBasemap = () => "blank";');
  await evaluate("loadAmap()");
  maps[0].complete();
  assert.equal(evaluate("state.basemapReady"), false);
  advance(10000);
  assert.equal(typeof nodes.get("staticMap").onload, "function");
  assert.equal(nodes.get("map").classList.contains("hidden"), true);
});

test("canvas evidence rejects transparent and route-only frames but accepts solid map areas and leaves unreadable frames unknown", () => {
  const { evaluate, nodes, context } = loadApp();
  const canvas = new Element("canvas");
  canvas.width = canvas.height = 200;
  nodes.get("map").append(canvas);
  let pixels = new Uint8ClampedArray(32 * 32 * 4);
  context.document.createElement = () => ({ getContext: () => ({
    drawImage() {}, getImageData: () => ({ data: pixels }),
  }) });
  assert.equal(evaluate("inspectBasemap()"), "blank");
  for (let index = 0; index < 40; index++) {
    pixels[index * 4] = 30;
    pixels[index * 4 + 1] = 91;
    pixels[index * 4 + 2] = 187;
    pixels[index * 4 + 3] = 255;
  }
  assert.equal(evaluate("inspectBasemap()"), "blank");
  pixels = new Uint8ClampedArray(32 * 32 * 4).fill(255);
  assert.equal(evaluate("inspectBasemap()"), "rendered");
  context.document.createElement = () => ({ getContext: () => ({
    drawImage() { throw new Error("SecurityError"); },
  }) });
  assert.equal(evaluate("inspectBasemap()"), "unknown");
});

test("static map timeout and failure show an explicit schematic and old callbacks cannot replace a retry", async () => {
  const { evaluate, maps, nodes, advance } = mapHarness();
  evaluate('renderMap({origin:"113,22",destination:"114,23"});');
  await evaluate("loadAmap()");
  advance(10000);
  const image = nodes.get("staticMap");
  const oldLoad = image.onload;
  const oldError = image.onerror;
  advance(8000);
  assert.equal(nodes.get("fallbackMap").classList.contains("hidden"), false);
  assert.match(contents(nodes.get("mapStatus")), /示意图/);
  oldLoad?.();
  assert.equal(image.classList.contains("hidden"), true);
  evaluate('renderMap({origin:"113,22",destination:"116,25"});');
  await evaluate("loadAmap()");
  maps[1].complete();
  oldError?.();
  oldLoad?.();
  advance(20000);
  assert.equal(evaluate("state.basemapReady"), true);
  assert.equal(evaluate("state.mapData.destination"), "116,25");
  assert.equal(nodes.get("map").classList.contains("hidden"), false);
  assert.equal(nodes.get("staticMap").classList.contains("hidden"), true);
});

test("a delayed map configuration cannot revive an expired attempt after the user retries", async () => {
  const { evaluate, context, maps, nodes, advance } = mapHarness();
  let finishConfig;
  context.fetch = () => new Promise((resolve) => { finishConfig = resolve; });
  evaluate('renderMap({origin:"113,22"});');
  const former = evaluate("loadAmap()");
  advance(10000);
  assert.equal(evaluate("state.mapLoading"), false);
  assert.equal(nodes.get("mapRetryBtn").classList.contains("hidden"), false);
  context.fetch = async () => ({ json: async () => ({ amap_key: "test-map", amap_js_key: "test-js" }) });
  await evaluate("loadAmap()");
  maps[0].complete();
  finishConfig({ json: async () => ({ amap_js_key: "outdated-js" }) });
  await former;
  assert.equal(maps.length, 1);
  assert.equal(evaluate("state.basemapReady"), true);
});

test("planning adds one right-aligned user message and replaces a single left-aligned thinking message", async () => {
  const { evaluate, nodes } = loadApp();
  nodes.get("routeForm").reportValidity = () => true;
  evaluate(`
    renderMap = () => {};
    els.gps.value = "113,22";
    els.query.value = "去机场";
    let finishRoute;
    requestRoute = (_, onStage) => new Promise((resolve) => {
      finishRoute = resolve;
      onStage({ stage: "routing" });
    });
  `);
  const pending = evaluate("submitRoute()");
  const chat = nodes.get("chatLog");
  assert.equal(chat.children.length, 2);
  assert.match(chat.children[0].className, /message-user/);
  assert.match(chat.children[1].className, /message-agent/);
  assert.match(css, /\.message-user\s*\{\s*justify-content:\s*flex-end/);
  assert.match(css, /\.message-agent\s*\{\s*justify-content:\s*flex-start/);
  assert.match(chat.children[1].children[0].children[0].textContent, /正在思考/);
  assert.equal(nodes.get("queryInput").value, "");
  evaluate('finishRoute({ status: "temporarily_unavailable", reason: "地图服务暂时不可用" });');
  await pending;
  assert.equal(chat.children.length, 2);
  assert.match(chat.children[1].children[0].children[0].textContent, /暂时/);
});

test("Enter submits while Shift+Enter and IME composition do not", () => {
  const { context, evaluate, nodes } = loadApp();
  let sent = 0;
  nodes.get("routeForm").requestSubmit = () => { sent++; };
  for (const params of [{ isComposing: true }, { keyCode: 229 }, { shiftKey: true }, {}]) {
    context.inputEvent = { key: "Enter", preventDefault() {}, ...params };
    evaluate("handleComposerKey(inputEvent)");
  }
  assert.equal(sent, 1);
});

test("icon panels are exclusive and close on Escape or an outside click", () => {
  const { context, evaluate, nodes } = loadApp();
  const trip = nodes.get("tripPanel");
  const preferences = nodes.get("preferencesPanel");
  evaluate('setOpenPanel("trip");');
  assert.equal(trip.hidden, false);
  assert.equal(nodes.get("tripTool").attributes["aria-expanded"], "true");
  assert.equal(nodes.get("destinationInput").focused, true);

  evaluate('setOpenPanel("preferences");');
  assert.equal(trip.hidden, true);
  assert.equal(preferences.hidden, false);
  context.event = { type: "keydown", key: "Escape", preventDefault() {} };
  evaluate("handleToolDismiss(event)");
  assert.equal(preferences.hidden, true);
  assert.equal(nodes.get("preferencesTool").focused, true);

  evaluate('setOpenPanel("trip");');
  context.event = { type: "pointerdown", target: nodes.get("chatLog") };
  evaluate("handleToolDismiss(event)");
  assert.equal(trip.hidden, true);
});

test("ordered waypoints and explicit preferences reach the request payload", () => {
  const { evaluate, nodes } = loadApp();
  evaluate('els.query.value = "途经第一站去终点";');
  assert.equal(evaluate("getRouteInput().waypoints"), undefined);
  evaluate('addWaypoint("第一站", false); addWaypoint("第二站", false); els.destination.value = "终点";');
  const secondWaypoint = nodes.get("waypointList").children[1];
  secondWaypoint.querySelector("[data-move='up']").listeners.click();
  assert.deepEqual(JSON.parse(evaluate("JSON.stringify(getRouteInput().waypoints)")), ["第二站", "第一站"]);
  assert.equal(evaluate("getRouteInput().preference"), undefined);
  evaluate('els.preference.value = "min_traffic_lights"; els.avoidTolls.checked = true; els.budget.value = "0";');
  assert.equal(evaluate("getRouteInput().preference"), "min_traffic_lights");
  assert.equal(evaluate("getRouteInput().avoid_tolls"), true);
  assert.equal(evaluate("getRouteInput().budget_limit"), 0);
  nodes.get("waypointList").replaceChildren();
  assert.equal(evaluate("JSON.stringify(getRouteInput().waypoints)"), "[]");
});

test("the waypoint editor stops at sixteen rows and can add again after removal", () => {
  const { evaluate, nodes } = loadApp();
  evaluate('for (let index = 0; index < 17; index++) addWaypoint("途经点 " + index, false);');
  const list = nodes.get("waypointList");
  const add = nodes.get("addWaypointBtn");
  assert.equal(list.children.length, 16);
  assert.equal(add.disabled, true);
  list.children.at(-1).querySelector("[data-move='remove']").listeners.click();
  assert.equal(list.children.length, 15);
  assert.equal(add.disabled, false);
});

test("location keeps other cities and preserves a manually edited starting point", async () => {
  const { evaluate, nodes } = loadApp();
  evaluate(`
    renderMap = () => {};
    locateByBrowser = async () => ({ coord: "116.40,39.90", system: "gps" });
    updateLocationByServer = async () => ({ location: "116.41,39.91", coord_system: "amap", formatted_address: "北京市" });
  `);
  await evaluate("locateUser()");
  const gps = nodes.get("gpsInput");
  assert.equal(gps.value, "116.41,39.91");
  assert.equal(nodes.get("originInput").value, "北京市");
  assert.match(nodes.get("addressText").textContent, /北京/);

  await evaluate(`
    updateLocationByServer = async () => {
      state.locationVersion++;
      els.gps.value = "113.25,23.14";
      return { location: "116.41,39.91", coord_system: "amap", formatted_address: "北京市" };
    };
    locateUser();
  `);
  assert.equal(gps.value, "113.25,23.14");

  evaluate('locateByBrowser = async () => null; els.gps.value = "";');
  await evaluate("locateUser()");
  assert.equal(gps.value, evaluate("fallbackGps"));
  assert.match(nodes.get("addressText").textContent, /深圳演示起点/);
  await evaluate('els.origin.value = "广州南站"; editOrigin(); locateUser();');
  assert.equal(gps.value, "");
  assert.equal(nodes.get("originInput").value, "广州南站");
  assert.match(nodes.get("addressText").textContent, /确认输入/);
});

test("text origins are confirmed before routing and persist by name across requests", async () => {
  const { evaluate, nodes, context } = loadApp();
  context.fetch = async (url, options) => {
    assert.equal(url, "/api/route/origin-search");
    assert.equal(JSON.parse(options.body).keyword, "广州南站");
    return { ok: true, json: async () => ({ candidates: [
      { name: "广州南站", address: "番禺区", location: "113.27,22.99" },
      { name: "广州南站东进站口", address: "石山大道", location: "113.28,22.98" },
    ] }) };
  };
  evaluate('els.gps.value = fallbackGps; els.origin.value = "广州南站"; editOrigin(); els.query.value = "我想去徒步";');
  assert.equal(evaluate("getRouteInput().current_gps"), "");
  await evaluate('let sent; renderMap = () => {}; requestRoute = async p => { sent = p; return {status:"success"} }; submitRoute()');
  assert.equal(evaluate("sent"), undefined);
  const choices = nodes.get("originChoices").children;
  assert.equal(choices.length, 2);
  assert.match(contents(choices[1]), /石山大道/);
  await choices[1].listeners.click();
  assert.equal(evaluate("sent.current_gps"), "113.28,22.98");
  assert.equal(evaluate("sent.coord_system"), "amap");
  assert.equal(nodes.get("originInput").value, "广州南站东进站口");
  assert.equal(evaluate("getRouteInput().current_gps"), "113.28,22.98");
  assert.match(contents(nodes.get("chatLog")), /起点 · 广州南站东进站口/);
});

test("stale origin results cannot replace a new location or manually typed coordinates", async () => {
  const { evaluate, nodes, context } = loadApp();
  let respond;
  context.fetch = () => new Promise((resolve) => { respond = resolve; });
  const pending = evaluate('els.origin.value = "图书馆"; editOrigin(); searchOrigin()');
  evaluate('els.origin.value = "113.4，23.1"; editOrigin();');
  respond({ ok: true, json: async () => ({ candidates: [{ name: "图书馆", location: "113,22" }] }) });
  await pending;
  assert.equal(nodes.get("originChoices").children.length, 0);
  assert.equal(evaluate("getRouteInput().current_gps"), "113.4,23.1");
  evaluate('els.origin.value = "193,92"; editOrigin();');
  assert.equal(evaluate("getRouteInput().current_gps"), "");
  assert.match(nodes.get("addressText").textContent, /经度/);
});

test("failed place lookup preserves the draft and never uses the old origin", async () => {
  const { evaluate, nodes, context } = loadApp();
  context.fetch = async () => ({ ok: false });
  await evaluate('els.gps.value = fallbackGps; els.query.value = "去公园"; els.origin.value = "大学"; editOrigin(); submitRoute()');
  assert.equal(nodes.get("gpsInput").value, "");
  assert.equal(nodes.get("queryInput").value, "去公园");
  assert.match(nodes.get("addressText").textContent, /重试/);
  assert.equal(nodes.get("chatLog").children.length, 0);
});

test("read a route stream with split UTF-8 and a final line without a newline", async () => {
  const { context, evaluate } = loadApp();
  const requests = [];
  const events = [];
  const payload = { destination: "终点", waypoints: ["第二站", "第一站"] };
  const stage = { type: "stage", stage: "validation", message: "正在检查路线" };
  const final = { type: "result", report: { status: "success" } };
  const bytes = Buffer.from(JSON.stringify(stage) + "\n" + JSON.stringify(final));
  const split = bytes.indexOf(Buffer.from("检查")) + 1;
  context.fetch = async (url, options) => {
    requests.push({ url, body: JSON.parse(options.body) });
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(bytes.subarray(0, split));
        controller.enqueue(bytes.subarray(split));
        controller.close();
      },
    });
    return new Response(stream, { headers: { "Content-Type": "application/x-ndjson" } });
  };
  const request = evaluate("requestRoute");
  assert.equal((await request(payload, (event) => events.push(event))).status, "success");
  assert.deepEqual(requests, [{ url: "/api/route/quick/stream", body: payload }]);
  assert.equal(events[0].message, stage.message);
});

test("only unsupported streaming endpoints trigger a JSON fallback", async () => {
  const { context, evaluate } = loadApp();
  const request = evaluate("requestRoute");
  for (const status of [404, 405, 422, 502]) {
    const paths = [];
    context.fetch = async (url) => {
      paths.push(url);
      return paths.length === 1 ? new Response("", { status }) : Response.json({ status: "success" });
    };
    if (status === 404 || status === 405) {
      assert.equal((await request({}, () => {})).status, "success");
      assert.deepEqual(paths, ["/api/route/quick/stream", "/api/route/quick"]);
    } else {
      if (status === 422) assert.equal((await request({}, () => {})).status, "invalid_request");
      else await assert.rejects(() => request({}, () => {}));
      assert.deepEqual(paths, ["/api/route/quick/stream"]);
    }
  }

  let attempts = 0;
  context.fetch = async () => {
    attempts++;
    return new Response('{"type":"stage","stage":"routing"}\n', {
      headers: { "Content-Type": "application/x-ndjson" },
    });
  };
  await assert.rejects(() => request({}, () => {}));
  assert.equal(attempts, 1);
});

test("route checks, metrics, and revisions stay in each turn's collapsible details", () => {
  const { evaluate, nodes } = loadApp();
  evaluate(`
    const turn = { bubble: addMessage("agent"), interactions: [] };
    renderResult(turn, {
      status: "success", traffic_lights: null, tolls: 0, narration: "这条路线可以走。",
      validation: { passed: true, issues: [] },
    }, "success");
  `);
  const chat = nodes.get("chatLog");
  const success = chat.children[0].children[0];
  const details = success.children.at(-1);
  assert.equal(details.tag, "details");
  assert.equal(Boolean(details.open), false);
  assert.match(contents(details), /红绿灯 未知/);
  assert.match(contents(details), /预计通行费 0 元/);
  assert.match(contents(details), /检查你设置的出行要求/);

  assert.equal(
    evaluate('getRouteStatus({ status: "success", validation: { passed: false }, distance_km: 5 })'),
    "no_feasible_route",
  );
  evaluate(`
    renderResult({ bubble: addMessage("agent"), interactions: [] }, {
      status: "no_feasible_route", reason: "道路关闭",
      validation: { passed: false, issues: [{ message: "道路关闭", level: "error" }] },
      reflection_trace: [{ round: 1, reason: "前方封路", changes: ["改走主干道"], result: "rejected" }]
    }, "no_feasible_route");
  `);
  const failure = chat.children[1].children[0];
  assert.equal(failure.children[0].textContent, "道路关闭");
  assert.match(contents(failure.children.at(-1)), /改走主干道/);
  assert.doesNotMatch(contents(failure.children.at(-1)), /红绿灯/);
  assert.equal(success.children[0].textContent, "这条路线可以走。");
});

test("location clarification retains the original request and disables old candidate buttons", async () => {
  const { evaluate, nodes } = loadApp();
  evaluate(`
    renderMap = () => {};
    let routeCalls = [];
    requestRoute = async (payload) => {
      routeCalls.push(payload);
      if (routeCalls.length === 1) return {
        status: "needs_clarification",
        narration: "选一个你想去的机场。",
        clarification: { pending_slots: [{ slot_id: "destination", candidates: [{ name: "宝安机场", id: "airport1", location: "113.8,22.6" }] }] },
      };
      return { status: "success", narration: "机场路线已标在地图。" };
    };
    els.gps.value = "113,22";
    els.query.value = "去机场";
  `);
  await evaluate("submitRoute()");
  const chat = nodes.get("chatLog");
  const oldChoice = chat.children[1].children[0].children[1].children[0];
  assert.equal(nodes.get("queryInput").value, "");
  await oldChoice.listeners.click();
  assert.equal(chat.children.length, 4);
  assert.match(contents(chat.children[2]), /选 宝安机场/);
  assert.equal(evaluate("routeCalls[1].query"), "去机场");
  assert.equal(evaluate("routeCalls[1].poi_selections.destination.id"), "airport1");
  assert.equal(oldChoice.disabled, true);
  await oldChoice.listeners.click();
  assert.equal(evaluate("routeCalls.length"), 2);
});

test("activity comparisons use known straight-line distances and ratings", () => {
  const { evaluate, nodes } = loadApp();
  evaluate('renderMap = () => {}; renderClarification({bubble: addMessage("agent"), payload:{}, interactions:[]},' +
    JSON.stringify({ intent: { activity: "徒步" }, clarification: { pending_slots: [{ slot_id: "destination", candidates: [
      { name: "滨海步道", distance_m: 1300, rating: 4.1 }, { name: "森林公园", distance_m: 8000, rating: 4.6 },
    ] }] } }) + ')');
  const buttons = nodes.get("chatLog").querySelectorAll("button");
  assert.match(contents(buttons[0]), /直线约 1.3 公里.*候选中最近/);
  assert.match(contents(buttons[1]), /4.6 分.*评分最高/);
});

test("AMap navigation uses the confirmed trip and encodes names without dropping stops", () => {
  const { evaluate, nodes, context } = loadApp();
  const trip = { origin: "113,22", destination: "114,23", destination_name: "公园&湖,东",
    intent: { avoid_tolls: true }, waypoints: ["113.5,22.5"], pois: [{ role: "waypoint", name: "花店" }] };
  function links(data) {
    context.report = data;
    evaluate('els.chat.replaceChildren(); renderResult({bubble:addMessage("agent")}, report, "success")');
    return nodes.get("chatLog").querySelectorAll("a").map((item) => new URL(item.href));
  }
  const [url] = links(trip);
  assert.equal(url.origin, "https://uri.amap.com");
  assert.equal(url.searchParams.get("to"), "114,23,公园&湖，东");
  assert.equal(url.searchParams.get("via"), "113.5,22.5,花店");
  assert.equal(url.searchParams.get("policy"), "2");
  const legs = links({ ...trip, waypoints: [...trip.waypoints, "113.9,22.8"] });
  assert.equal(legs.length, 3);
  assert.equal(legs[0].searchParams.get("from"), "113,22,起点");
  assert.equal(legs[0].searchParams.get("to"), legs[1].searchParams.get("from"));
  assert.equal(legs[1].searchParams.get("to"), legs[2].searchParams.get("from"));
  assert.equal(legs[2].searchParams.get("to"), url.searchParams.get("to"));
  assert.equal(links({ ...trip, waypoints: ["bad"] }).length, 0);
  assert.equal(links({ ...trip, validation: { passed: false } }).length, 0);
});

test("a historical route can be restored on the map without submitting another request", async () => {
  const { evaluate, nodes } = loadApp();
  evaluate(`
    let painted;
    let called = 0;
    renderMap = (report) => { painted = report.destination; };
    requestRoute = async (payload) => {
      called++;
      return { status: "success", destination: payload.destination, narration: "路线已准备好。" };
    };
    els.gps.value = "113,22";
    els.destination.value = "114,23";
  `);
  await evaluate("submitRoute()");
  await evaluate('els.destination.value = "115,24"; submitRoute();');
  assert.equal(evaluate("painted"), "115,24");
  const historyMap = nodes.get("chatLog").children[1].children[0].children[1];
  assert.equal(historyMap.attributes["aria-label"], "在地图查看此路线");
  historyMap.listeners.click();
  assert.equal(evaluate("painted"), "114,23");
  assert.equal(evaluate("called"), 2);
});

test("a late static map error cannot replace a newer route", () => {
  const { evaluate, nodes } = loadApp();
  evaluate(`
    let painted;
    renderAmap = (report) => { painted = report.destination; };
    drawFallback = (report) => { painted = report.destination; };
    state.amapKey = "test-map-key";
    renderMap({ origin: "113,22", destination: "114,23" });
    const firstStaticError = els.staticMap.onerror;
    state.amapReady = true;
    state.basemapReady = true;
    state.map = {};
    renderMap({ origin: "113,22", destination: "115,24" });
    firstStaticError();
  `);
  assert.equal(evaluate("painted"), "115,24");
  assert.equal(nodes.get("staticMap").onerror, null);

  evaluate(`
    state.amapReady = false;
    state.basemapReady = false;
    renderMap({ origin: "113,22", destination: "116,25" });
    els.staticMap.onerror();
  `);
  assert.equal(evaluate("painted"), "116,25");
});

test("a late response to a cleared conversation does not enter the new conversation", async () => {
  const { evaluate, nodes } = loadApp();
  evaluate(`
    renderMap = () => {};
    let formerSignal;
    let finishFormer;
    requestRoute = (_, __, signal) => new Promise((resolve) => {
      formerSignal = signal;
      finishFormer = resolve;
    });
    els.gps.value = "113,22";
    els.query.value = "去机场";
  `);
  const former = evaluate("submitRoute()");
  evaluate('clearRoute(); finishFormer({status: "success", narration: "已经清除的路线"});');
  await former;
  assert.equal(evaluate("formerSignal.aborted"), true);
  const chat = nodes.get("chatLog");
  assert.equal(chat.children.length, 1);
  assert.match(contents(chat.children[0]), /你好/);
  assert.doesNotMatch(contents(chat), /已经清除的路线/);
});

test("temporary failures retain the original request for retry and never echo exceptions", async () => {
  const { evaluate, nodes } = loadApp();
  evaluate(`
    renderMap = () => {};
    els.gps.value = "113,22";
    els.destination.value = "原目的地";
    let routeCalls = [];
    requestRoute = async (payload) => {
      routeCalls.push(payload);
      return { status: "temporarily_unavailable", reason: "ReadTimeout https://example.invalid" };
    };
  `);
  await evaluate("submitRoute()");
  const chat = nodes.get("chatLog");
  const failure = chat.children[1].children[0];
  assert.match(contents(chat.children[0]), /原目的地/);
  assert.doesNotMatch(contents(failure), /https/);
  const retry = failure.children[1];
  assert.equal(retry.attributes["aria-label"], "重试当前路线");
  await retry.listeners.click();
  assert.equal(evaluate("routeCalls[1].destination"), "原目的地");
  assert.equal(retry.disabled, true);
});

test("successful route feedback submits once and remains attached to its result", async () => {
  const { context, evaluate, nodes } = loadApp();
  const calls = [];
  context.fetch = async (url, options) => {
    calls.push({ url, body: JSON.parse(options.body) });
    return new Response("", { status: 200 });
  };
  const route = `{
    feedback_context_key: "quick|day",
    feedback_strategy: "amap_10",
    origin: "113,22",
    destination: "114,23"
  }`;
  evaluate("appendFeedback(els.chat, " + route + ");");
  const chat = nodes.get("chatLog");
  const group = chat.children[0].children[1];
  const [up, down, status] = group.children;
  await up.listeners.click();
  await down.listeners.click();
  assert.deepEqual(calls, [{
    url: "/api/route/feedback",
    body: { context_key: "quick|day", strategy: "amap_10", feedback_score: 1 },
  }]);
  assert.equal(status.textContent, "反馈已记录。");
  assert.equal(up.disabled && down.disabled, true);

  evaluate("appendFeedback(els.chat, " + route + ");");
  assert.equal(Boolean(chat.children[1].children[1].children[0].disabled), false);

  evaluate("renderMap = () => {}; clearRoute();");
  assert.equal(chat.children.length, 1);
  assert.match(contents(chat.children[0]), /你好/);
});

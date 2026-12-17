const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { navigation } = require("../miniprogram/navigation");
const { today, ideas } = require("../miniprogram/travel");
const { analyze } = require("../miniprogram/intent");
const { pinsFor, boundsFor } = require("../miniprogram/trip-map");
const { post } = require("../miniprogram/api");
const phonePreview = require("../miniprogram/phone-preview");

let pageDefinition;
global.Page = definition => { pageDefinition = definition; };
require("../miniprogram/pages/trip/trip");
delete global.Page;

const valid = {
  status: "success", validation: { passed: true },
  origin: "113,22", destination: "114,23", destination_name: "公园&湖,东",
  polyline: [[113, 22], [114, 23]], trip_id: "t1",
  suggestions: [{ suggestion_id: "s1", learning_tags: ["weather_sensitive"] }],
};
const tap = (index, action) => ({ currentTarget: { dataset: { index, action } } });

function client(replies = []) {
  const requests = [];
  const storage = new Map();
  global.wx = {
    getStorageSync: key => storage.get(key),
    setStorageSync: (key, value) => storage.set(key, value),
    request(options) {
      requests.push(options);
      const next = replies.shift();
      if (next) options.success({ statusCode: 200, data: next });
      else options.fail();
    },
    showToast() {},
  };
  const page = {
    ...pageDefinition, data: structuredClone(pageDefinition.data),
    setData(fields, rendered) {
      Object.assign(this.data, fields);
      if (rendered) rendered();
    },
  };
  return { page, requests };
}

test("every registered page has a valid page JSON file", () => {
  const { pages } = require("../miniprogram/app.json");
  for (const page of pages) {
    const config = require("../miniprogram/" + page + ".json");
    assert.ok(config && typeof config === "object" && !Array.isArray(config), page);
    assert.notEqual(config.component, true, page);
  }
});

test("declared page, event handlers and icons are present", () => {
  const app = require("../miniprogram/app.json");
  const path = "../miniprogram/" + app.pages[0];
  const view = fs.readFileSync(require.resolve(path + ".wxml"), "utf8");
  assert.ok(fs.statSync(require.resolve(path + ".wxss")).size);
  for (const [, method] of view.matchAll(/bind\w+="(\w+)"/g)) {
    assert.equal(typeof pageDefinition[method], "function", method);
  }
  assert.match(view, /<button[^>]*bindtap="searchOrigin"/);
  for (const [, file] of view.matchAll(/src="\/assets\/([\w.-]+)"/g)) {
    assert.ok(require.resolve("../miniprogram/assets/" + file));
  }
  for (const icon of ideas.map(a => a.icon)) {
    assert.ok(require.resolve("../miniprogram/assets/" + icon + ".svg"));
  }
});

test("advice renders bundled category icons and falls back for an unknown type", async () => {
  const types = ["weather", "time", "route", "poi", "habit", "unknown"];
  const suggestions = types.map(type => ({ type, suggestion_id: type }));
  const { page } = client([{ ...valid, suggestions }]);
  page.setData({ origin: "中山大学深圳校区", coord: valid.origin, query: "去公园" });
  await page.plan();
  assert.deepEqual(page.data.cards.map(c => c.icon), [...types.slice(0, -1), "poi"]);
  for (const card of page.data.cards) {
    assert.ok(require.resolve("../miniprogram/assets/advice-" + card.icon + ".svg"));
  }
});

test("local parsing preserves named places, weather conditions, negations and alternatives", () => {
  assert.deepEqual(analyze("我想去徒步").request, { query: "我想去徒步" });
  assert.equal(analyze("想去海边走走").request.query, "我想去看海");
  assert.deepEqual(analyze("想去走走，不走高速").request, { query: "我想去散步", avoid_highways: true });
  assert.deepEqual(analyze("去喝杯咖啡，少等红绿灯").request, { query: "我想去喝咖啡", preference: "min_traffic_lights" });
  assert.equal(analyze("广州南站").request.destination, "广州南站");
  const named = analyze("我想去白云山徒步");
  assert.equal(named.request.destination, "白云山");
  assert.match(named.summary, /白云山.*徒步/);
  for (const query of ["我不想爬山", "去喝咖啡或者看电影", "明天如果不下雨我想去徒步", "先去花店再去广州南站", "30分钟内到广州南站"]) {
    assert.deepEqual(analyze(query).request, { query });
  }
  assert.equal(analyze("我不想爬山").summary, "");
  assert.match(analyze("如果不下雨，我想去徒步").summary, /需确认无降水/);
});

test("a complete route in the query works without a preselected GPS fix", async () => {
  const { page, requests } = client([{ candidates: [{ name: "广州南站", location: valid.origin }] }, valid]);
  const value = "从广州南站到广州塔，不走高速";
  page.editQuery({ detail: { value } });
  await page.plan();
  assert.equal(requests[0].data.keyword, "广州南站");
  assert.match(analyze(value).summary, /广州南站.*广州塔.*不走高速/);
  await page.choose(tap(0));
  assert.equal(requests[1].data.destination, "广州塔");
  assert.equal(requests[1].data.current_gps, valid.origin);
  assert.equal(requests[1].data.avoid_highways, true);
});

test("daily ideas rotate without networking and use local day and time", () => {
  const date = new Date(2026, 11, 16, 14);
  const afternoon = today(date);
  assert.match(afternoon.date, /12月16日.*星期三/);
  assert.equal(afternoon.period, "下午");
  assert.equal(new Set(afternoon.picks.map(p => p.title)).size, 3);
  assert.notDeepEqual(today(date, 1).picks, afternoon.picks);
  assert.match(today(new Date(2026, 11, 19, 14)).tip, /周末/);
  const night = today(new Date(2026, 11, 16, 22));
  assert.equal(night.period, "夜间");
  assert.ok(!night.picks.some(p => ["徒步", "爬山", "露营"].includes(p.title)));
  const { page, requests } = client();
  page.moreIdeas();
  assert.equal(requests.length, 0);
});

test("phone preview uses the LAN entry while the simulator keeps its local backend", async t => {
  const original = { ...phonePreview };
  t.after(() => Object.assign(phonePreview, original));
  Object.assign(phonePreview, { address: "http://192.168.1.20:6009", key: "test-preview" });
  const { requests } = client([valid, valid]);
  wx.getDeviceInfo = () => ({ platform: "ios" });
  await post("quick", { query: "去公园" });
  assert.equal(requests[0].url, "http://192.168.1.20:6009/api/route/quick");
  assert.equal(requests[0].header["X-MapAgent-Preview"], "test-preview");
  wx.getDeviceInfo = () => ({ platform: "devtools" });
  await post("quick", { query: "去公园" });
  assert.equal(requests[1].url, "http://127.0.0.1:6008/api/route/quick");
  assert.equal(requests[1].header, undefined);
});

test("a blocked domain still gives offline advice and a retry preserves the selected POI", async () => {
  const { page, requests } = client([{ status: "needs_clarification", clarification: { pending_slots: [
    { slot_id: "destination", question: "选一个公园", candidates: [{ name: "公园", id: "p1", location: valid.destination }] },
  ] } }, valid]);
  page.setData({ coord: valid.origin, query: "想去爬爬山，不走高速" });
  await page.plan();
  const online = wx.request;
  wx.request = options => options.fail({ errMsg: "request:fail url not in domain list" });
  await page.choose(tap(0));
  assert.match(page.data.error, /域名/);
  assert.match(page.data.local.summary, /爬山.*不走高速/);
  assert.match(page.data.local.tip, /登山口/);
  assert.equal(page.data.route, null);
  assert.equal(page.data.cards.length, 0);
  wx.request = online;
  await page.retry();
  assert.equal(requests[1].data.poi_selections.destination.id, "p1");
  assert.equal(requests[1].data.avoid_highways, true);
  assert.equal(page.data.local, null);
  assert.ok(page.data.route);
});

test("an offline origin search and timeout preserve the draft without inventing live conditions", async () => {
  const { page } = client();
  page.setData({ origin: "大学", query: "如果不下雨，我想去徒步" });
  wx.request = options => options.fail({ errMsg: "request:fail timeout" });
  await page.plan();
  assert.match(page.data.error, /超时/);
  assert.match(page.data.local.summary, /徒步.*无降水/);
  assert.equal(page.data.route, null);
  assert.equal(page.data.origin, "大学");
  page.editQuery({ detail: { value: "去图书馆" } });
  assert.equal(page.data.local, null);
  assert.equal(page.data.retryable, false);
});

test("typed start, activity, selection, navigation and feedback use the same trip", async () => {
  const { page, requests } = client([
    { candidates: [{ name: "大学", location: valid.origin }] },
    { status: "needs_clarification", clarification: { pending_slots: [
      { slot_id: "destination", question: "选一个公园", candidates: [{ name: "公园", id: "p", location: valid.destination }] },
    ] } },
    valid, { status: "ok" },
  ]);
  page.editOrigin({ detail: { value: "大学" } });
  await page.chooseActivity({ currentTarget: { dataset: { title: "徒步" } } });
  assert.equal(page.data.prompt, "确认出发地");
  await page.choose(tap(0));
  assert.equal(page.data.prompt, "选一个公园");
  assert.equal(page.data.route, null);
  await page.choose(tap(0));
  assert.equal(requests[2].data.current_gps, valid.origin);
  assert.equal(requests[2].data.query, "我想去徒步");
  assert.equal(requests[2].data.poi_selections.destination.id, "p");
  assert.equal(page.data.route.lines[0].points[1].latitude, 23);
  let opened, copied;
  wx.openLocation = p => { opened = p; };
  wx.setClipboardData = p => { copied = new URL(p.data); };
  page.navigate(tap(0));
  page.copyLink(tap(0));
  assert.equal(opened.longitude, 114);
  assert.equal(opened.latitude, 23);
  assert.equal(copied.origin, "https://uri.amap.com");
  assert.equal(copied.searchParams.get("to"), "114,23,公园&湖，东");
  await page.feedback(tap(0, "accept"));
  await page.feedback(tap(0, "accept"));
  assert.equal(requests.length, 4);
  assert.equal(requests[3].data.user_id, requests[1].data.user_id);
  assert.match(requests[3].data.user_id, /^wx_/);
  assert.equal(requests[3].data.trip_id, "t1");
  assert.equal(page.data.cards[0].answer, "已采纳");
  page.editOrigin({ detail: { value: "另一所大学" } });
  assert.equal(page.data.coord, "");
  assert.equal(page.data.route, null);
});

test("Chinese origin search replaces a GPS fix and uses the selected address without requiring a trip query", async () => {
  const campus = { name: "中山大学(深圳校区)", address: "深圳市光明区公常路66号", location: "113.953099,22.800721" };
  const { page, requests } = client([{ candidates: [
    { name: "中山大学深圳校区东园", location: valid.origin }, campus,
  ] }, valid]);
  page.setData({ origin: "当前位置", coord: valid.origin });
  page.editOrigin({ detail: { value: " 中山大学深圳校区 " } });
  assert.equal(page.data.coord, "");
  await page.searchOrigin();
  assert.match(requests[0].url, /\/origin-search$/);
  assert.deepEqual(requests[0].data, { keyword: "中山大学深圳校区" });
  assert.equal(page.data.options[1].address, campus.address);
  await page.choose(tap(1));
  assert.equal(page.data.origin, campus.name);
  assert.equal(page.data.address, campus.address);
  assert.equal(requests.length, 1);
  page.editQuery({ detail: { value: "我想去散步" } });
  await page.plan();
  assert.equal(requests[1].data.current_gps, campus.location);
  page.clearOrigin();
  assert.equal(page.data.coord, "");
  assert.equal(page.data.address, "");
  assert.equal(page.data.origin, "");
  assert.equal(page.data.route, null);
  assert.equal(page.data.query, "我想去散步");
});

test("a failed origin search keeps the Chinese input and can be retried without GPS", async () => {
  const { page, requests } = client([null, { candidates: [{ name: "深圳北站", location: valid.origin }] }]);
  page.editOrigin({ detail: { value: "深圳北站" } });
  await page.searchOrigin();
  assert.match(page.data.error, /起点搜索/);
  assert.equal(page.data.origin, "深圳北站");
  assert.equal(page.data.coord, "");
  await page.retry();
  assert.deepEqual(requests[1].data, { keyword: "深圳北站" });
  assert.equal(page.data.options[0].name, "深圳北站");
  assert.equal(page.data.error, "");
});

test("denied location keeps manual input; successful location is GCJ-02", async () => {
  const { page, requests } = client();
  page.editOrigin({ detail: { value: "广州南站" } });
  wx.getLocation = options => { options.fail(); options.complete(); };
  page.locate();
  assert.equal(page.data.origin, "广州南站");
  assert.equal(page.data.coord, "");
  wx.getLocation = options => {
    assert.equal(options.type, "gcj02");
    assert.equal(options.isHighAccuracy, true);
    assert.ok(options.highAccuracyExpireTime > 3000);
    options.success({ longitude: 113, latitude: 22, horizontalAccuracy: 9.1 });
    options.complete();
  };
  page.locate();
  assert.equal(page.data.address, "定位精度约 10 米");
  page.editQuery({ detail: { value: "去公园" } });
  await page.plan();
  assert.equal(requests[0].data.current_gps, "113.000000,22.000000");
  assert.equal(requests[0].data.coord_system, "amap");
  assert.match(page.data.error, /规划服务/);
  assert.equal(page.data.busy, "");
});

test("malformed GPS readings cannot become the departure point", () => {
  const { page, requests } = client();
  for (const reading of [{ longitude: 181, latitude: 22 }, { latitude: 22 }]) {
    wx.getLocation = options => { options.success(reading); options.complete(); };
    page.locate();
    assert.equal(page.data.coord, "");
    assert.equal(page.data.origin, "");
    assert.deepEqual(page.data.pins, []);
    assert.equal(page.data.busy, "");
    assert.match(page.data.error, /位置坐标无效/);
  }

  wx.getLocation = options => {
    options.success({ longitude: "113.953099", latitude: "22.7885" });
    options.complete();
  };
  page.locate();
  assert.equal(page.data.coord, "113.953099,22.788500");
  assert.equal(page.data.pins[0].longitude, 113.953099);
  assert.equal(page.data.pins[0].latitude, 22.7885);
  assert.equal(page.data.error, "");
  assert.equal(requests.length, 0);
});

test("map markers and viewport stay within valid coordinate ranges", () => {
  const pins = pinsFor({ coord: "-180,-90", origin: "起点", options: [
    { location: "181,22", name: "无效地点" },
    { location: "180,90", name: "边界地点" },
  ] });
  assert.deepEqual(pins.map(pin => pin.id), [1, 101]);
  assert.deepEqual(boundsFor(pins), [
    { longitude: -180, latitude: -90 },
    { longitude: 180, latitude: 90 },
  ]);
});

test("a pin-based viewport fits after rendering and handles a camera failure", () => {
  const { page } = client();
  const renders = [];
  const fits = [];
  page.setData = function (fields, rendered) {
    Object.assign(this.data, fields);
    if (rendered) renders.push(rendered);
  };
  wx.getWindowInfo = () => ({ windowWidth: 390, windowHeight: 710 });
  wx.createMapContext = () => ({ includePoints: options => fits.push(options) });
  page.onReady();
  page.useOrigin({ name: "出发地点", location: "113.953099,22.7885" }, false);
  assert.equal(fits.length, 0);
  assert.equal(page.data.mapMarkers[0].title, "出发地点");
  for (const rendered of renders) rendered();
  assert.equal(fits.length, 1);
  assert.ok(fits[0].points.some(point => point.longitude > page.data.pins[0].longitude));
  page.setData({ moving: true });
  fits[0].fail();
  assert.equal(page.data.moving, false);
});

test("simulated GPS uses a centered circle and keeps its position separate from icon markers", () => {
  const { page } = client();
  wx.getDeviceInfo = () => ({ platform: "devtools" });
  wx.getLocation = options => {
    options.success({ longitude: 114.03, latitude: 22.61, accuracy: 13 });
    options.complete();
  };
  page.locate();
  assert.equal(page.data.origin, "模拟位置");
  assert.match(page.data.address, /手机微信/);
  assert.equal(page.data.coord, "114.030000,22.610000");
  assert.deepEqual(page.data.mapCenter, { longitude: 114.03, latitude: 22.61, scale: 16 });
  assert.equal(page.data.gpsCircles[0].longitude, 114.03);
  assert.equal(page.data.gpsCircles[0].latitude, 22.61);
  assert.deepEqual(page.data.mapMarkers, []);
  assert.match(page.data.mapPreview, /\/api\/route\/map-preview\?location=114\.030000%2C22\.610000$/);
  assert.equal(page.data.mapPreviewFailed, false);
  page.mapPreviewError();
  assert.equal(page.data.mapPreviewFailed, true);
  wx.createMapContext = () => ({});
  page.reframe();
  assert.equal(page.data.mapPreview, "");
  assert.equal(page.data.coord, "114.030000,22.610000");
  page.locate();
  page.mapError();
  page.clearOrigin();
  assert.equal(page.data.mapFailed, false);
  assert.equal(page.data.mapPreview, "");
  assert.deepEqual(page.data.gpsCircles, []);
  assert.equal(page.data.gpsFocus, false);
});

test("phone GPS keeps the interactive map and does not request a simulator image", () => {
  const { page } = client();
  wx.getDeviceInfo = () => ({ platform: "ios" });
  wx.getLocation = options => {
    options.success({ longitude: 114.03, latitude: 22.61, accuracy: 13 });
    options.complete();
  };
  page.locate();
  assert.equal(page.data.origin, "当前位置");
  assert.equal(page.data.mapPreview, "");
  assert.equal(page.data.gpsCircles.length, 1);
});

test("invalid or rejected routes cannot be opened", () => {
  assert.equal(navigation({ ...valid, status: "no_feasible_route" }), null);
  assert.equal(navigation({ ...valid, validation: { passed: false } }), null);
  assert.equal(navigation({ ...valid, destination: "113,95" }), null);
  assert.equal(navigation({ ...valid, waypoints: ["", "112,22"] }), null);
});

test("a map gesture temporarily hides chat, ignores programmatic fits and respects manual collapse", t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { page } = client();
  page.editQuery({ detail: { value: "还没发的消息" } });
  page.regionChanged({ type: "begin", causedBy: "update" });
  page.regionChanged({ type: "begin" });
  assert.equal(page.data.moving, false);
  page.expand();
  const begin = () => page.regionChanged({ type: "regionchange", detail: { type: "begin", causedBy: "gesture" } });
  const end = () => page.regionChanged({ type: "end", causedBy: "drag" });
  begin();
  assert.equal(page.data.moving, true);
  end();
  t.mock.timers.tick(300);
  begin();
  t.mock.timers.tick(300);
  assert.equal(page.data.moving, true);
  page.regionChanged({ type: "end", detail: { causedBy: "scale" } });
  t.mock.timers.tick(500);
  assert.equal(page.data.moving, false);
  assert.equal(page.data.sheet, "expanded");
  assert.equal(page.data.draft, "还没发的消息");
  page.minimize();
  begin();
  end();
  t.mock.timers.tick(500);
  assert.equal(page.data.sheet, "closed");
  page.restore();
  begin();
  end();
  page.onHide();
  assert.equal(page.data.moving, false);
  assert.equal(page.data.sheet, "normal");
});

test("map markers highlight a candidate, chat understands a numbered reply and keeps the original activity", async () => {
  const origin = { name: "中山大学(深圳校区)", location: valid.origin };
  const candidates = [{ name: "公园甲", location: "113.1,22.2", id: "a" },
    { name: "公园乙", location: valid.destination, id: "b" }];
  const { page, requests } = client([
    { candidates: [origin] },
    { status: "needs_clarification", clarification: { pending_slots: [
      { slot_id: "destination", question: "选一个公园", candidates },
    ] } },
    { ...valid, narration: "去公园乙", polyline: [[113, 22], [113.5, 23.5], [114, 23]] },
  ]);
  const fits = [];
  wx.getWindowInfo = () => ({ windowWidth: 390, windowHeight: 710 });
  wx.createMapContext = () => ({ includePoints: fit => fits.push(fit) });
  page.onReady();
  const say = value => {
    page.editQuery({ detail: { value } });
    return page.send();
  };
  await say("我想去散步");
  assert.equal(requests.length, 0);
  assert.equal(page.data.waitingOrigin, true);
  assert.equal(page.data.draft, "");
  await say("中山大学深圳校区");
  assert.equal(requests[0].data.keyword, "中山大学深圳校区");
  await say("第一个");
  assert.equal(requests[1].data.query, "我想去散步");
  assert.equal(page.data.pins.length, 3);
  const target = page.data.pins.find(pin => pin.title === "公园乙");
  for (const pin of page.data.pins) assert.ok(require.resolve("../miniprogram" + pin.iconPath));
  page.minimize();
  page.markerTapped({ detail: { markerId: target.id } });
  assert.equal(requests.length, 2);
  assert.equal(page.data.highlighted, 1);
  assert.equal(page.data.scrollTarget, "place-1");
  assert.equal(page.data.sheet, "normal");
  await say("第二个");
  assert.equal(requests[2].data.poi_selections.destination.id, "b");
  assert.equal(requests[2].data.current_gps, valid.origin);
  assert.equal(page.data.pins.length, 2);
  assert.ok(fits.at(-1).points[1].latitude > 23.5);
  assert.ok(fits.at(-1).padding[2] > page.data.sheetHeight);
  assert.ok(page.data.messages.some(m => m.side === "me" && m.text === "我想去散步"));
  assert.ok(page.data.messages.some(m => m.side === "assistant" && m.text === "选一个公园"));
  page.editQuery({ detail: { value: "其他地方" } });
  assert.ok(page.data.route);
  page.toggleIdeas();
  assert.equal(page.data.scrollTarget, "ideas");
  page.newChat();
  assert.equal(page.data.route, null);
  assert.deepEqual(page.data.messages, []);
  assert.equal(page.data.coord, valid.origin);
  assert.equal(page.data.pins.length, 1);
});

test("the sheet responds to keyboard height, swipe, and rotation without losing drafts", () => {
  const { page } = client();
  page.onResize({ size: { windowHeight: 710, windowWidth: 390 } });
  const normal = page.data.sheetHeight;
  const swipe = y => {
    page.grabStart({ touches: [{ clientY: 230 }] });
    page.grabEnd({ changedTouches: [{ clientY: y }] });
  };
  swipe(160);
  assert.ok(page.data.sheetHeight > normal);
  page.keyboardChanged({ detail: { height: 310 } });
  assert.ok(page.data.sheetHeight + page.data.keyboard <= 620);
  page.keyboardChanged({ detail: { height: 0 } });
  swipe(310);
  assert.equal(page.data.sheetHeight, normal);
  swipe(310);
  assert.equal(page.data.sheet, "closed");
  page.restore();
  page.onResize({ size: { windowHeight: 540, windowWidth: 320 } });
  assert.ok(page.data.sheetHeight < normal);
});

test("a new explicit origin replaces an old trip without keeping old actions", async () => {
  const { page, requests } = client([{ ...valid, narration: "第一趟路线" }, { candidates: [] }]);
  page.setData({ coord: valid.origin, origin: "当前位置" });
  await page.send({ detail: { value: "去图书馆" } });
  await page.send({ detail: { value: "从广州南站到广州塔" } });
  assert.equal(requests[1].data.keyword, "广州南站");
  assert.equal(page.data.route, null);
  assert.equal(page.data.cards.length, 0);
  assert.ok(page.data.messages.some(message => message.text === "第一趟路线"));
  assert.equal(page.data.coord, "");
});

test("one via is preserved; longer trips link each leg in order", () => {
  const trip = { ...valid, waypoints: ["113.1,22.1"], intent: { avoid_tolls: true } };
  const one = navigation(trip);
  assert.equal(one.stops.length, 2);
  const url = new URL(one.links[0]);
  assert.equal(url.searchParams.get("via"), "113.1,22.1,途经点 1");
  assert.equal(url.searchParams.get("policy"), "2");
  const legs = navigation({ ...trip, waypoints: [...trip.waypoints, "113.2,22.2"] }).links.map(s => new URL(s));
  assert.equal(legs.length, 3);
  for (let i = 1; i < legs.length; i++) {
    assert.equal(legs[i - 1].searchParams.get("to"), legs[i].searchParams.get("from"));
  }
  assert.equal(legs[2].searchParams.get("to"), url.searchParams.get("to"));
});

const { post, localProfileId } = require("../../api");
const { point, navigation } = require("../../navigation");
const { analyze } = require("../../intent");
const { today } = require("../../travel");

const { panelData, panelEvents } = require("../../chat-panel");

function choices(items) {
  return (items || []).filter(item => point(item.location)).map(item => {
    const details = [];
    if (item.distance_m != null) {
      const m = item.distance_m;
      details.push("直线约 " + (m >= 1000 ? (m / 1000).toFixed(1) + " 公里" : m + " 米"));
    }
    if (item.rating != null) details.push(Number(item.rating).toFixed(1) + " 分");
    return { ...item, detail: details.join(" · ") };
  });
}

const emptyResult = {
  prompt: "", options: [], error: "", route: null, summary: "", cards: [], local: null, retryable: false,
};

function answerIndex(text, options) {
  const exact = options.findIndex(place => place.name === text);
  if (exact >= 0) return exact;
  const match = /^(?:选|选择)?第?([一二三四五六七八九1-9])个?$/.exec(text);
  return match ? (Number(match[1]) || "一二三四五六七八九".indexOf(match[1]) + 1) - 1 : -1;
}

Page({
  data: {
    origin: "", coord: "", address: "", gpsOrigin: false, query: "", busy: "", ...emptyResult, ...panelData,
    today: today(), messages: [], draft: "", waitingOrigin: false, ideasOpen: false,
  },

  ...panelEvents,

  onShow() {
    this.setData({ today: today(new Date(), this.batch || 0) });
  },

  moreIdeas() {
    this.batch = (this.batch || 0) + 1;
    this.setData({ today: today(new Date(), this.batch) });
  },

  toggleIdeas() {
    this.setData({ ideasOpen: !this.data.ideasOpen });
    this.showSection(this.data.ideasOpen ? "ideas" : "reply");
  },

  newChat() {
    if (this.data.busy) return;
    this.pending = this.retryAction = this.trip = null;
    this.setData({ ...emptyResult, messages: [], draft: "", query: "", waitingOrigin: false, ideasOpen: false });
    this.refreshPins();
  },

  // Keep previous turns readable, but only the current turn has live actions.
  nextTurn(text) {
    const { messages, summary, prompt, error, local } = this.data;
    const history = messages.slice();
    const reply = summary || prompt || (local ? [error, local.tip].filter(Boolean).join("\n") : error);
    let id = history.length ? history[history.length - 1].id : 0;
    if (reply) history.push({ id: ++id, side: "assistant", text: reply });
    if (text) history.push({ id: ++id, side: "me", text });
    this.pending = this.retryAction = this.trip = null;
    this.setData({ ...emptyResult, ideasOpen: false, messages: history.slice(-24) });
    this.refreshPins(false);
    this.showSection("latest");
  },

  localAdvice(message, retry) {
    const { summary, tip } = analyze(this.data.query);
    this.retryAction = retry;
    this.setData({ ...emptyResult, error: message, retryable: !!retry,
      local: this.data.query.trim() ? { summary, tip } : null });
    this.showSection("latest");
  },

  retry() {
    if (!this.data.busy && this.data.retryable && this.retryAction) return this.retryAction();
  },

  editOrigin(e) {
    this.setOriginText(e.detail.value);
  },

  clearOrigin() {
    this.setOriginText("");
  },

  setOriginText(origin) {
    const waitingOrigin = this.data.waitingOrigin;
    if (this.data.route || this.data.prompt) this.nextTurn();
    this.setData({ ...emptyResult, origin, coord: "", address: "", gpsOrigin: false, waitingOrigin });
    this.refreshPins(false);
  },

  editQuery(e) {
    const draft = e.detail.value;
    if (this.data.error) this.nextTurn();
    this.setData({ draft });
  },

  chooseActivity(e) {
    if (this.data.busy) return;
    this.setData({ draft: "我想去" + e.currentTarget.dataset.title });
    return this.plan();
  },

  locate() {
    if (this.data.busy) return;
    const resume = this.data.waitingOrigin;
    this.setData({ busy: "正在定位", error: "" });
    let selected;
    wx.getLocation({
      type: "gcj02",
      isHighAccuracy: true,
      highAccuracyExpireTime: 6000,
      success: result => {
        const position = result && point([result.longitude, result.latitude]);
        if (!position) {
          this.setData({ error: "微信返回的位置坐标无效，请重新定位。" });
          return;
        }
        const { longitude, latitude } = position;
        const isSimulator = wx.getDeviceInfo && wx.getDeviceInfo().platform === "devtools";
        const accuracy = [result.horizontalAccuracy, result.accuracy]
          .find(value => Number.isFinite(value) && value > 0);
        let address = "";
        if (isSimulator) address = "用手机微信扫码获取实际位置";
        else if (accuracy) address = "定位精度约 " + Math.ceil(accuracy) + " 米";
        selected = { name: isSimulator ? "模拟位置" : "当前位置", location: longitude.toFixed(6) + "," + latitude.toFixed(6), address, gps: true };
      },
      fail: failure => {
        if (failure && failure.errMsg) console.warn("微信定位失败", failure.errMsg);
        this.setData({ error: "微信暂未获取当前位置，请重试。" });
      },
      complete: () => {
        this.setData({ busy: "" });
        if (selected) this.useOrigin(selected, resume);
        else this.showSection("latest");
      },
    });
  },

  searchOrigin() {
    if (this.data.coord || this.data.busy) return;
    if (this.data.sheet === "closed") this.restore();
    return this.findOrigin(this.data.waitingOrigin);
  },

  async findOrigin(continuePlan) {
    if (this.data.busy) return;
    const keyword = this.data.origin.trim();
    this.setData({ waitingOrigin: continuePlan });
    if (!keyword) return this.localAdvice("从哪里出发？可以发个地名给我。");
    this.setData({ ...emptyResult, busy: "正在搜索出发地", ideasOpen: false });
    try {
      const data = await post("origin-search", { keyword });
      const options = choices(data.candidates);
      this.pending = { origin: true, continuePlan };
      this.setData({ options, prompt: options.length ? "确认出发地" : "没有找到这个地点，请补充城市或详细地址。" });
      this.refreshPins();
    } catch (err) {
      this.localAdvice(err.message, () => this.findOrigin(continuePlan));
    } finally {
      this.setData({ busy: "" });
      this.showSection("latest");
    }
  },

  send(e) {
    if (this.data.busy) return;
    const value = e && e.detail && typeof e.detail.value === "string" ? e.detail.value : this.data.draft;
    const text = value.trim();
    if (!text) return;
    if (this.data.keyboard) wx.hideKeyboard();
    this.setData({ draft: "" });
    const index = answerIndex(text, this.data.options);
    if (this.data.options[index]) return this.selectPlace(index);
    if (this.data.waitingOrigin && !analyze(text).start && !/^(我想去|我要去|改去|我想要)/.test(text)) {
      this.nextTurn(text);
      this.setData({ origin: text, coord: "", address: "", gpsOrigin: false });
      this.refreshPins(false);
      return this.findOrigin(true);
    }
    return this.startPlan(text);
  },

  plan() {
    const query = (this.data.draft || this.data.query).trim();
    if (query && !this.data.busy) return this.startPlan(query);
  },

  startPlan(query) {
    const { start } = analyze(query);
    this.nextTurn(query);
    this.setData({ query, draft: "", waitingOrigin: false });
    if (start && start !== this.data.origin) this.setOriginText(start);
    if (!this.data.coord) return this.findOrigin(true);
    return this.planFromOrigin();
  },

  planFromOrigin() {
    const { request } = analyze(this.data.query);
    return this.requestTrip({ ...request, current_gps: this.data.coord, coord_system: "amap", poi_selections: {} });
  },

  useOrigin(place, resume) {
    this.nextTurn("从" + place.name + "出发");
    this.setData({ coord: place.location, origin: place.name, address: place.address || "", gpsOrigin: place.gps === true, waitingOrigin: false });
    this.refreshPins();
    if (resume) return this.planFromOrigin();
    this.setData({ summary: "出发地已选好，想去哪儿？" });
  },

  choose(e) {
    return this.selectPlace(Number(e.currentTarget.dataset.index));
  },

  selectPlace(index) {
    const place = this.data.options[index];
    const pending = this.pending;
    if (!place || !pending || this.data.busy) return;
    if (pending.origin) return this.useOrigin(place, pending.continuePlan);
    const { payload, slotId } = pending;
    const selection = { location: place.location, id: place.id || "" };
    this.nextTurn(place.name);
    return this.requestTrip({ ...payload, poi_selections: { ...payload.poi_selections, [slotId]: selection } });
  },

  async requestTrip(payload) {
    this.setData({ ...emptyResult, busy: "正在规划行程" });
    try {
      const userId = localProfileId();
      const report = await post("quick", { ...payload, user_id: userId });
      if (report.status === "temporarily_unavailable") {
        this.localAdvice(report.reason || "暂时无法获取实时路线。", () => this.requestTrip(payload));
        return;
      }
      const slots = report.clarification && report.clarification.pending_slots;
      if (report.status === "needs_clarification" && slots && slots.length) {
        const slot = slots[0];
        this.pending = { slotId: slot.slot_id, payload };
        this.setData({ prompt: slot.question || report.narration, options: choices(slot.candidates) });
        this.refreshPins();
        return;
      }
      const route = navigation(report);
      if (!route) {
        const reason = report.status === "success" ? "路线信息不完整，暂时不能导航。" : report.narration || report.reason;
        this.setData({ error: reason || "暂时没有可用路线，请调整要求。" });
        return;
      }
      this.trip = { user_id: userId, trip_id: report.trip_id };
      const cards = (report.suggestions || []).map(card => ({
        ...card, icon: ["habit", "poi", "route", "weather", "time"].includes(card.type) ? card.type : "poi",
      }));
      this.setData({ route, summary: report.narration || report.destination_name, cards });
      this.refreshPins();
    } catch (err) {
      this.localAdvice(err.message || "规划失败，请重试。", () => this.requestTrip(payload));
    } finally {
      this.setData({ busy: "" });
      this.showSection("latest");
    }
  },

  navigate(e) {
    const { latitude, longitude, name, address } = this.data.route.stops[e.currentTarget.dataset.index];
    wx.openLocation({
      latitude, longitude, name, address,
      scale: 16,
      fail: () => wx.showToast({ title: "无法打开地图，可复制高德链接", icon: "none" }),
    });
  },

  copyLink(e) {
    const data = this.data.route.links[e.currentTarget.dataset.index];
    wx.setClipboardData({
      data,
      success: () => wx.showToast({ title: "已复制高德路线链接", icon: "none" }),
      fail: () => wx.showToast({ title: "复制失败，请重试", icon: "none" }),
    });
  },

  async feedback(e) {
    const { index, action } = e.currentTarget.dataset;
    const card = this.data.cards[index];
    const trip = this.trip;
    if (!card || card.saving || card.answer) return;
    const update = fields => {
      if (this.trip !== trip || !this.data.cards[index]) return;
      this.setData({ cards: this.data.cards.map((item, i) => i === Number(index) ? { ...item, ...fields } : item) });
    };
    update({ saving: true });
    try {
      await post("suggestion-feedback", { ...trip, suggestion_id: card.suggestion_id, learning_tags: card.learning_tags, action });
      update({ saving: false, answer: action === "accept" ? "已采纳" : "已记录" });
    } catch {
      update({ saving: false });
      wx.showToast({ title: "未能提交，请重试", icon: "none" });
    }
  },
});

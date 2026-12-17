const { pinsFor, boundsFor } = require("./trip-map");
const { mapPreviewUrl } = require("./api");

function sheetHeight(info, mode, keyboard) {
  const { windowHeight: height, windowWidth: width } = info;
  const normal = Math.min(height * 0.54, width * 0.94 + 24);
  // Keep the origin field above an expanded conversation, even with the keyboard up.
  const available = height - keyboard - Math.max(90, width * 0.25);
  return Math.round(Math.max(132, mode === "expanded" ? available : Math.min(normal, available)));
}

const panelData = {
  sheet: "normal", sheetHeight: 360, keyboard: 0, moving: false,
  pins: [], mapMarkers: [], gpsCircles: [], gpsFocus: false,
  mapCenter: { latitude: 22.7885, longitude: 113.953099, scale: 14 },
  mapPreview: "", mapPreviewFailed: false,
  highlighted: -1, scrollTarget: "", mapFailed: false, showNotes: false,
};

const panelEvents = {
  onReady() {
    this.windowInfo = wx.getWindowInfo();
    this.mapContext = wx.createMapContext("trip-map", this);
    this.resizeSheet();
  },

  onResize(e) {
    this.windowInfo = e.size;
    this.resizeSheet();
  },

  onHide() {
    clearTimeout(this.restoreTimer);
    this.setData({ moving: false });
    this.resizeSheet(this.data.sheet, 0);
  },

  onUnload() {
    clearTimeout(this.restoreTimer);
    this.mapContext = null;
  },

  resizeSheet(sheet = this.data.sheet, keyboard = this.data.keyboard) {
    const height = this.windowInfo ? sheetHeight(this.windowInfo, sheet, keyboard) : this.data.sheetHeight;
    const showNotes = sheet === "expanded" || (this.windowInfo && height >= this.windowInfo.windowWidth * 0.95);
    this.setData({ sheet, keyboard, sheetHeight: height, showNotes: !!showNotes });
  },

  keyboardChanged(e) {
    const height = Math.max(0, Number(e.detail.height) || 0);
    this.resizeSheet(this.data.sheet, height);
    if (!height && this.fitAfterKeyboard) this.fitMap();
  },

  // A map update caused by includePoints must never hide the conversation.
  regionChanged(e) {
    const detail = e.detail || {};
    const phase = detail.type || e.type;
    const cause = detail.causedBy || e.causedBy;
    if (cause === "update" || this.data.sheet === "closed") return;
    if (phase === "begin" && cause === "gesture") {
      clearTimeout(this.restoreTimer);
      this.setData({ moving: true });
      if (this.data.keyboard) wx.hideKeyboard();
    } else if (phase === "end" && this.data.moving) {
      clearTimeout(this.restoreTimer);
      this.restoreTimer = setTimeout(() => this.setData({ moving: false }), 420);
    }
  },

  mapError() {
    this.setData({ mapFailed: true, moving: false });
  },

  mapPreviewError() {
    this.setData({ mapPreviewFailed: true });
  },

  changeSheet(mode) {
    clearTimeout(this.restoreTimer);
    if (mode === "closed" && this.data.keyboard) wx.hideKeyboard();
    this.setData({ moving: false });
    this.resizeSheet(mode);
  },

  minimize() {
    this.changeSheet("closed");
  },

  restore() {
    this.changeSheet("normal");
  },

  expand() {
    this.changeSheet(this.data.sheet === "expanded" ? "normal" : "expanded");
  },

  grabStart(e) {
    this.grabY = e.touches[0].clientY;
  },

  grabEnd(e) {
    if (this.grabY == null) return;
    const dy = e.changedTouches[0].clientY - this.grabY;
    this.grabY = null;
    if (dy < -32) this.changeSheet("expanded");
    if (dy > 32) this.changeSheet(this.data.sheet === "expanded" ? "normal" : "closed");
  },

  showSection(id) {
    if (id === "latest" && !this.data.messages.length) id = "reply";
    this.setData({ scrollTarget: "" });
    if (wx.nextTick) wx.nextTick(() => this.setData({ scrollTarget: id }));
    else this.setData({ scrollTarget: id });
  },

  markerTapped(e) {
    const index = Number(e.detail.markerId) - 100;
    if (!this.data.options[index] || this.data.busy) return;
    this.restore();
    this.setData({ highlighted: index, ideasOpen: false });
    this.showSection("place-" + index);
  },

  refreshPins(fit = true) {
    const pins = pinsFor(this.data);
    const gps = this.data.gpsOrigin && pins[0]?.id === 1 ? pins[0] : null;
    const gpsFocus = !!gps && pins.length === 1;
    const wasPreview = this.data.mapPreview;
    let mapPreview = gpsFocus ? wasPreview : "";
    if (gpsFocus && fit && wx.getDeviceInfo?.().platform === "devtools") {
      mapPreview = mapPreviewUrl(this.data.coord);
    }
    const update = { pins, mapMarkers: gps ? pins.slice(1) : pins, gpsCircles: [], gpsFocus, mapPreview, highlighted: -1 };
    if (mapPreview !== wasPreview || fit) update.mapPreviewFailed = false;
    if (wasPreview && !mapPreview) update.mapFailed = false;
    if (gps) {
      const { latitude, longitude } = gps;
      // Draw the GPS dot without the native icon-marker update path.
      update.gpsCircles = [{ latitude, longitude, radius: 15, color: "#ffffff", fillColor: "#007967", strokeWidth: 2 }];
      if (fit && gpsFocus) update.mapCenter = { latitude, longitude, scale: 16 };
    }
    this.setData(update, () => {
      if (wasPreview && !mapPreview) this.mapContext = wx.createMapContext("trip-map", this);
      if (fit && pins.length && !gpsFocus) this.fitMap();
    });
  },

  reframe() {
    if (this.data.sheet === "expanded") this.restore();
    if (this.data.mapPreview) {
      this.setData({ mapPreview: "", mapPreviewFailed: false, mapFailed: false }, () => {
        this.mapContext = wx.createMapContext("trip-map", this);
      });
      return;
    }
    if (this.data.gpsFocus && this.mapContext && this.mapContext.moveToLocation) {
      const { latitude, longitude } = this.data.mapCenter;
      this.mapContext.moveToLocation({ latitude, longitude });
      return;
    }
    this.fitMap();
  },

  fitMap() {
    const { keyboard, pins, route, sheet, sheetHeight, mapFailed } = this.data;
    this.fitAfterKeyboard = !!keyboard;
    if (keyboard || !pins.length || !this.mapContext || mapFailed || this.data.moving) return;
    const { windowHeight, windowWidth } = this.windowInfo;
    const bottom = sheet === "closed" ? 88 : Math.min(sheetHeight + 16, windowHeight * 0.60);
    this.mapContext.includePoints({
      points: boundsFor(pins, route),
      padding: [Math.round(Math.max(108, windowWidth * 0.30)), 38, Math.round(bottom), 38],
      fail: error => {
        if (error && error.errMsg) console.warn("地图取景失败", error.errMsg);
        this.setData({ moving: false });
      },
    });
  },
};

module.exports = { panelData, panelEvents };

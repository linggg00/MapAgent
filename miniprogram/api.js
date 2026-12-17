// 公网部署配置：把 server 改成内网穿透出的公网 HTTPS 域名即可让其他人在手机上使用。
// 例如：const server = "https://xxxx.cpolar.cn";
// 留空或填 127.0.0.1 时走本机调试；填公网域名时自动跳过真机预览的 key 校验。
const phonePreview = require("./phone-preview");
const server = "https://7932abdd.r2.cpolar.top";

function requestError(reason, endpoint, onPhone) {
  const message = reason && reason.errMsg || "";
  if (/domain list|合法域名|not in domain/i.test(message)) {
    return new Error(onPhone
      ? "微信拦截了局域网预览请求。请连接与电脑相同的 Wi-Fi，在小程序右上角菜单打开调试后重试。"
      : "微信拦截了规划服务地址，请检查当前项目的域名配置。");
  }
  if (onPhone) return new Error("手机连不上电脑的规划服务，请确认两台设备连接同一个 Wi-Fi。");
  const service = endpoint === "origin-search" ? "起点搜索" : "行程规划";
  if (/timeout|timed out/i.test(message)) return new Error(service + "超时，请稍后重试。");
  if (server === "http://127.0.0.1:6008") {
    return new Error(service + "未连接，请确认电脑上的规划服务已启动（端口 6008）。");
  }
  return new Error("暂时连不上规划服务，请检查网络或服务地址。");
}

function post(endpoint, data) {
  const platform = wx.getDeviceInfo?.().platform || wx.getSystemInfoSync?.().platform;
  const onPhone = !!platform && platform !== "devtools" && server.startsWith("http://127.0.0.1:");
  if (onPhone && (!phonePreview.address || !phonePreview.key)) {
    return Promise.reject(new Error("真机预览接口未启动，请先启动电脑上的手机预览服务。"));
  }
  const address = onPhone ? phonePreview.address : server;
  return new Promise((resolve, reject) => {
    wx.request({
      url: address + "/api/route/" + endpoint,
      header: onPhone ? { "X-MapAgent-Preview": phonePreview.key } : undefined,
      method: "POST",
      timeout: 45000,
      data,
      success(response) {
        const body = response.data;
        if (response.statusCode === 200 && body && typeof body === "object") {
          resolve(body);
        } else {
          reject(new Error(body && typeof body.detail === "string" ? body.detail : "请求失败，请检查输入后重试。"));
        }
      },
      fail(reason) {
        reject(requestError(reason, endpoint, onPhone));
      },
    });
  });
}

function mapPreviewUrl(location) {
  return server + "/api/route/map-preview?location=" + encodeURIComponent(location);
}

// An installation identifier for local testing, not an authenticated identity.
function localProfileId() {
  const key = "mapagent.profile";
  let id = wx.getStorageSync(key);
  if (!id) {
    id = "wx_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2);
    wx.setStorageSync(key, id);
  }
  return id;
}

module.exports = { post, localProfileId, mapPreviewUrl };

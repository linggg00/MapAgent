# MapAgent 微信小程序（开发原型）

原生小程序，项目根目录是本文件所在的 `miniprogram`。不需要构建 npm，不包含高德密钥、服务器密码或微信 AppSecret。

## 本机调试

1. 电脑重启后，双击仓库根目录的 [start_mapagent.bat](../start_mapagent.bat) 启动服务（也会打开网页版），或在仓库根目录执行 `python -B -m uvicorn main:app --host 127.0.0.1 --port 6008`。访问 [本机健康检查](http://127.0.0.1:6008/api/route/health) 返回 `status: ok` 即可，不用重复启动。
2. 在微信开发者工具里选择“小程序 → 导入”，选中此目录。项目配置中的 `touristappid` 是占位符，请在导入时选用自己的测试号或小程序 AppID。
3. `api.js` 默认连接本机 HTTP 服务，仅在开发者工具本地调试中使用。需要时在“详情 → 本地设置”勾选不校验合法域名和 HTTPS 证书，切换到正式服务后恢复校验。
4. 发送“我想去散步”，管家追问起点后再发“中山大学深圳校区”。核对名单，点选校区或回复“第一个”。也可先用顶部出发地栏搜索中文地址。无需填经纬度或开启 AutoDL。清空起点后可点“当前位置”，只有这个操作会调用 `wx.getLocation`。
5. 从仓库根目录执行 `node --test tests/miniprogram.cjs` 检查交互逻辑。测试模拟微信接口，不替代开发者工具编译和真机测试。

## 地图聊天

- 首页打开中山大学深圳校区附近的地图，初始视野不是定位，也不作为出发地。拖动或缩放时对话框淡出，停止约 420 毫秒后恢复。手动点向下箭头收起后，点猫头鹰重新打开。面板顶部可上下滑动。
- 橙色编号与候选列表对应，点标记可查找对应候选，点列表或回复序号才确认；绿色图钉是已选起点。地图上的取景框按钮用于重新查看全部地点。地图不可用时仍可使用文字规划。
- 灯泡按钮调出出行灵感。新对话保留已选起点，清空当前聊天。页面内最多保留 24 条历史文本，只有当前一轮可选点、导航和反馈。历史消息不持久化，也不把整段历史发送给模型。

## 本地识别与联网规划

- 首页的日期、分时提醒和“今日出行灵感”按设备时间生成，不读取 GPS，也不是实时天气或新闻。点“换一组”浏览其他活动，点活动可发起规划。
- `intent.js` 在手机端用规则识别活动、明确地点及避让偏好。起点留空时可试“从广州南站到广州塔，不走高速”。多种意图、否定或附带复杂条件的句子尽量保留原文供服务端判断。离线识别不是在手机上运行大模型。
- 如果开发者工具提示“不在 request 合法域名列表中”，请求尚未到达后端。检查第 3 步的本地设置并重新编译。本机调试的覆盖项位于 `project.private.config.json`，不提交到仓库。连接失败或超时再检查服务地址与健康接口；`model_ready: false` 只表示模型未就绪，常见活动仍可通过后端规则和高德检索。
- 测试断网：使用已加载的小程序，断开规划服务，填写起点并输入“我想去徒步”。应显示本地识别结果、行前提示和“重试”。恢复连接后重试。具体地点检索、实时天气、路况及可导航路线需要联网。

## 导航

- “地图导航”用 `wx.openLocation` 打开目标位置，从手机当前位置导航。可选地图以设备和微信实际显示为准，不指定第三方 App。多站按行程顺序逐站打开。
- “复制高德链接”会把含起终点坐标的链接写入剪贴板，可粘贴到手机浏览器中打开。一个途经点保留在整条链接中，更多途经点逐段生成。地图端重新算路，需复核避让条件。不要公开分享含私人位置的链接。
- 参考：[腾讯云小程序目标位置线路导航](https://cloud.tencent.com/document/product/1301/90019)、[高德 URI 路径规划](https://lbs.amap.com/api/uri-api/guide/travel/route)。

## 真机前置条件

手机上的 `127.0.0.1` 指向手机自身。真机测试前请使用小程序 AppID，将 `api.js` 的 `server` 改为手机可访问的 HTTPS 服务，并配置微信后台的 request 合法域名、定位接口权限与隐私说明。

原型仅按本地存储的随机标识区分画像，清空缓存或换设备后不共享。正式发布前需接微信登录、服务端身份校验和限流。请勿直接公开本地开发服务，尤其是网页地图配置接口。移动端只需 `/api/route/origin-search`、`/api/route/quick`、`/api/route/suggestion-feedback` 三个 POST 接口。

图标取自 Lucide，许可见 [lucide-LICENSE.txt](assets/lucide-LICENSE.txt)。

## 校园出行管家

小程序使用内置 image_gen 生成的原创旅行猫头鹰 [assets/campus-owl.png](assets/campus-owl.png)，不代表中山大学官方形象。检索到的[“中大猫头鹰”系列表情介绍（傅雪砚绘制，转载）](https://www.sohu.com/a/694888563_121124322)说明了如何添加到微信聊天，未见对小程序内置分发的说明；项目未收录这些原图。

图片是 640 × 640 透明 PNG，按 2 × 2 等分。左上招手（首页）、右上读地图（路线）、左下举灯泡（提醒和建议）、右下放大镜（选地点）。后续更换已获许可的形象时，保持正方形、透明边距和四格顺序即可；各格位置由 `pages/trip/trip.wxss` 的 `.owl` 相关规则控制。

<details>
<summary>旅行猫头鹰生成提示词</summary>

Use case: illustration-story. Create ONE perfectly square TRANSPARENT PNG mascot sprite atlas for a Chinese campus trip planner. Exact regular 2 by 2 invisible grid, four completely separate full-body stickers of the SAME original tiny campus OWL in four poses. Transparent background, NO background of any kind, no boxes or grid lines, no captions or text. Exact placement: centers at x25% y25%, x75% y25%, x25% y75%, x75% y75%. Each owl including all props fills about 78 percent of its own square cell, with wide transparent gutters along both central axes and outer margins. No overlap or cropping.
Design: a delightful designer-toy-like illustrated little traveler owl, plump round cream face with cocoa brown feathery pointed ear tufts, chestnut crown and wings, big gleaming deep espresso eyes with white glints, blushing peach cheeks, little amber beak and feet. Distinctive rich jade-green school scarf with two golden stripes, snug little sunny tangerine rucksack. Show the same face, colors, scarf and proportions throughout. High-end clean hand-drawn Japanese stationery style with subtle painterly shading, bold legible warm dark outlines and a very thin consistent white cutline around each silhouette. Simple strong shapes readable at 60px. No letters, logos, watermark, loose decorative elements or shadows on ground.
Top left: welcoming, grinning and waving one wing high, both eyes open. Top right: planning a trip, studying an unfolded pale blue and green paper map with a tiny coral location pin printed on it, holds it with both wings. Bottom left: helpful, winking joyfully and holding up a bright yellow idea lightbulb in one wing. Bottom right: curious and looking for places, holds a big magnifying glass up to one eye. Keep poses lively and noticeably different, all facing viewer in a mostly frontal view. Clean real transparent alpha edges all around and between each figure.

</details>

<details>
<summary>首页珠江插画与生成提示词</summary>

使用内置 image_gen 生成，打包为 [assets/pearl-river.jpg](assets/pearl-river.jpg)（1350 × 450）。

Create a single gorgeous original panoramic travel illustration asset, extra wide horizontal banner 3:1 landscape. This is a small WeChat travel app illustration of the Pearl River in Guangzhou, not a screenshot or interface. Absolutely no lettering, words, symbols, borders, graphic overlays, pin markers, logos or text. Modern joyful Chinese editorial travel poster with hand-painted gouache, clean cut paper-like shapes, delicate risograph grain and layered detail. Warm sunny day, a small coral-orange-sailed white boat on vivid turquoise river, curving bridge, green Baiyun mountains receding in the distance, a graceful iconic slender twisting Canton Tower with red tip at the right two-thirds mark and modern Guangzhou skyline behind it, rich emerald leafy lush subtropical trees in lower right, tiny cyclist on winding golden riverside path in lower right, bright vermilion flowers. Airy and polished, joyful blue, mint, jade, pale lemon, coral. Composition asymmetric, strictly concentrate buildings, tower, boat & landscape features on the RIGHT 55% and across the bottom edge. Keep the LEFT 45% especially upper left and middle-left as beautifully EMPTY pale misty light sky for dark title to be overlaid later, with pale soft brushy warm ivory clouds optional. No sun disk. Let the sky blend smoothly into the detailed scene. Keep skyline and main landmarks in vertical middle 75% to suit a horizontal crop. Full-bleed illustration without frames or edges.

</details>

# 接口层 (API Layer)

当前提供这些接口：

- `GET /api/route/health`
  用于健康检查。
- `POST /api/route/plan`
  输入 `RoutePlanRequest`，返回完整 `RoutePlanResponse`。
- `POST /api/route/quick`
  输入自然语言需求、当前位置和可选 `user_id`，返回动态 DAG 引擎规划结果。规划成功时会附带 `trip_id`、`user_id` 和 `suggestions` 出行管家建议卡片。
- `POST /api/route/normalize-location`
  将浏览器 GPS 或高德坐标标准化，并返回逆地理地址。
- `POST /api/route/quick/stream`
  逐行返回规划进度，最后一条 result 使用与 /quick 相同的行程、画像和建议卡片结构。
- `GET /api/route/capabilities`、`GET /api/route/service-status`
  分别返回规划能力和服务连接状态。
- `GET /api/route/map-config`
  返回前端地图渲染所需配置。
- `POST /api/route/feedback`
  输入 `StrategyFeedbackRequest`，把用户反馈写回策略记忆。
- `POST /api/route/suggestion-feedback`
  输入建议卡片反馈，按用户画像更新偏好权重，供后续个性化建议使用。

这一层只做三件事：

1. 接收前端参数。
2. 调用 `PDRAgentCore`。
3. 把结构化结果返回给调用方。

复杂逻辑全部留在 `pipelines` 和 `services`，这样接口层保持很薄，便于后续加鉴权、异步队列或任务缓存。

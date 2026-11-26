# 业务规格：会议室预订服务

本服务遵守 [服务约定](../CONVENTIONS.md)。本文只描述业务规则。

## 角色

- `member`（默认）：普通员工
- `admin`：行政

## 资源

### Room

```json
{"id": "…", "name": "Alpha", "capacity": 8}
```

### Booking

```json
{
  "id": "…",
  "room_id": "…",
  "user_id": "alice",
  "start": "2030-01-01T10:00:00Z",
  "end": "2030-01-01T11:00:00Z",
  "attendees": 4,
  "status": "confirmed",
  "created_at": "2030-01-01T00:00:00Z"
}
```

`status` 取值：`confirmed`、`cancelled`、`ended`。

预订时段是**左闭右开**区间 `[start, end)`。

## 端点

### `POST /rooms`：创建会议室

- 仅 `admin` 可调用，其他角色 → `403 forbidden`。
- `name`：字符串，去掉首尾空白后长度为 1–100；保存去掉首尾空白后的值。
- `capacity`：整数 1–500（布尔值不算整数）。
- 名称（去空白、**不区分大小写**）与已有会议室重复 → `409 duplicate_room_name`。
- 成功 → `201`，返回 Room。

### `GET /rooms`：列出会议室

- 任何角色都可调用。返回 `{"items": [Room...]}`，不分页。
- 按 `name` 不区分大小写升序排列；名称相同时按 `id` 升序。

### `POST /bookings`：创建预订（支持幂等，有限流）

请求体：`{"room_id", "start", "end", "attendees"}`

按以下顺序校验，任何一项失败都返回 `422 validation_error`：

1. `room_id` 是字符串，且对应的会议室存在。
2. `start`、`end` 是合法时间（见约定）。
3. `start`、`end` 都落在 15 分钟整点上（分钟数是 0/15/30/45，秒和小数秒都是 0）。判断按 UTC 时刻进行。
4. `end > start`。
5. 时长不超过 4 小时（正好 4 小时是允许的）。
6. `start ≥ 当前时间`（等于当前时间是允许的）。
7. `attendees` 是整数，且 1 ≤ attendees ≤ 会议室的 capacity。

冲突：如果与**同一会议室**中状态为 `confirmed` 或 `ended` 的预订时段重叠（`ended` 的预订用它缩短后的 `end`），返回 `409 booking_conflict`，并在 `error` 中附带 `conflicting_booking_id`。与多个预订冲突时，取 `start` 最早的那一个；`start` 相同时取 `id` 最小的。首尾相接（一个的 `end` 等于另一个的 `start`）不算冲突。`cancelled` 的预订不占用时段。

成功 → `201`，`status = confirmed`，`created_at = 当前时间`。

**限流**：每个用户在任意连续 60 秒内最多发起 10 次 `POST /bookings`。

- 计数的请求：所有通过身份校验的 `POST /bookings`，包括随后因 400/409/422 失败的请求。
- 不计数的请求：401、429，以及幂等重放。
- 时刻 `t` 的请求，在 `now < t + 60s` 的这段时间内占用一个名额。
- 超限 → `429 rate_limited`，响应头 `Retry-After` 为整数秒：等到窗口内最早一个名额释放所需的秒数，向上取整，最小为 1。

### `GET /bookings/{id}`：查看预订

- 预订人本人或 `admin` 可以查看。其他人 → `404 not_found`（不暴露预订是否存在）。

### `GET /bookings`：列出预订（分页）

- `member` 只能看到自己的预订，`admin` 可以看到所有人的预订。
- 可选查询参数 `room_id`：只返回该会议室的预订。
- 包含所有状态的预订。
- 按 `start` 升序排列；`start` 相同时按 `id` 升序。

### `POST /bookings/{id}/cancel`：取消预订

- 预订人本人或 `admin` 可以操作，其他人 → `404 not_found`。
- 已经是 `cancelled` → `200`，原样返回预订（幂等）。
- 是 `ended` → `409 not_cancellable`。
- 是 `confirmed` 且 `当前时间 ≥ start` → `409 already_started`。
- 否则状态改为 `cancelled`，返回 `200` 和预订。

### `POST /bookings/{id}/end`：提前结束

- 预订人本人或 `admin` 可以操作，其他人 → `404 not_found`。
- 要求 `status = confirmed` 且 `start ≤ 当前时间 < end`，否则 → `409 not_in_progress`。
- 新的 `end` = 当前时间**向上取整**到 15 分钟整点；如果结果早于 `start + 15 分钟`，则取 `start + 15 分钟`。
- 状态改为 `ended`，返回 `200` 和预订。释放出来的时段可以被重新预订。

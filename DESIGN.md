# Spec → Service:多阶段 Agent 系统设计

> 第 1 小时架构设计产物。24 小时实现后的偏差记录在 `DESIGN_DELTA.md`。

## 0. 立论:常量与变量

评审会给一份没见过的规格,遵守同一份 `CONVENTIONS.md`。所以输入可以拆成两部分:

- **常量** —— `CONVENTIONS.md` 规定的全部通用 HTTP 行为:身份校验、错误信封、检查顺序、服务时钟、幂等、游标分页、限流语义、ISO 8601 解析与输出。对每份规格完全一样。
- **变量** —— 规格里的业务部分:资源字段、端点、校验规则与顺序、业务冲突、状态机、排序。

**设计的第一原则:常量手写一次并自带测试,只把变量交给模型。**

让模型每次重新生成身份校验和分页游标,是把确定性的东西交给不确定的过程。这也正是"换一份没见过的规格"时最容易崩的地方——通用层一旦错,所有端点一起错,且错得难以归因。

由此得到系统的物理分界:

```
service/
  runtime/      ← 手写,不可变,自带单测。agent 只读,工具层禁止写入
  app/          ← agent 生成的全部内容:资源定义、handler 业务规则、装配
  start.sh      ← agent 生成(模板化)
```

---

## 1. 阶段流水线

四个阶段,下游只通过上游的持久化产物获取信息。

```
spec.md ──S1──> contract.json ──S2──> tests/        ──┐
  +                    │                             ├──S3──> service/ ──S4──> 验证结果
CONVENTIONS.md         └─────────────────────────────┘
                       ▲                                              │
                       └──────────── 失败升级链 ◀──────────────────────┘
```

### S1 规格 → 契约 IR

**产物** `contract.json`。规格的结构化中间表示,形如:

```json
{
  "service_name": "room-booking",
  "roles": { "values": ["member", "admin"], "default": "member" },
  "resources": [
    { "name": "Booking", "fields": [ { "name": "id", "type": "id" }, "..." ] }
  ],
  "endpoints": [
    {
      "id": "create_booking",
      "method": "POST",
      "path": "/bookings",
      "auth": { "roles": ["member", "admin"] },
      "idempotent": true,
      "rate_limit": { "scope": "user", "limit": 10, "window_s": 60 },
      "paginated": false,
      "validations": [
        { "order": 1, "rule": "room_id is string and room exists",
          "error": { "status": 422, "code": "validation_error" } }
      ],
      "business_rules": [
        { "id": "overlap", "desc": "...",
          "error": { "status": 409, "code": "booking_conflict",
                     "extra": ["conflicting_booking_id"] } }
      ],
      "response": { "status": 201, "shape": "Booking" }
    }
  ],
  "state_machines": [
    { "resource": "Booking", "field": "status",
      "values": ["confirmed", "cancelled", "ended"], "transitions": ["..."] }
  ],
  "assumptions": [
    { "q": "429 在检查链中的位置",
      "a": "401 之后、400 之前",
      "why": "规格说 400 计入限流而 429 不计入;若 400 先判,超限时的坏 JSON 会继续消耗名额" }
  ]
}
```

**为什么要 IR,而不是让 agent 直接从规格写代码:**

1. **它是人审的对象。** 结构化 JSON 的 diff 可读,规模小,改一行能看清影响面。让人去 review 几千行生成的代码是假的审核关卡。
2. **它是两条下游分支的唯一共同来源。** 测试和实现都从同一份 IR 派生,保证两边不会各自对自然语言做不同的解读——这是闭环有意义的前提。
3. **它把歧义显式化。** `assumptions[]` 强制 agent 把猜测写出来,而不是静默猜测。这些条目直接进交付的 README。

### S2 契约 IR → 测试套件

**产物** `tests/test_contract.py`,复用题目 `conformance/harness.py` 的 `Client` / `pages` 风格。

每条 validation、business_rule、状态机迁移至少一个正例一个反例;通用层(401/400/404、分页稳定性、幂等重放、限流窗口)由模板化的生成器统一产出,不依赖模型自由发挥。

**为什么测试在实现之前、且从 IR 生成而不是从规格生成:** 避免模型"看着自己的实现写测试",两边同错而自测全绿。

### S3 契约 IR + 测试 → 实现

**产物** 服务目录,含 `start.sh`。agent 只写 `app/` 下的资源定义、handler 业务规则和装配,挂在手写 `runtime/` 上。

### S4 验证

确定性手段,无模型参与:

1. 起服务,等 `GET /__test__/health`(30 秒上限)
2. 跑 S2 生成的测试套件
3. 响应体对 IR 声明的 shape 做 schema 校验
4. 跑 `runtime/` 自带单测,确认通用层没被破坏

**失败升级链**(闭环的核心,也是答辩重点):

| 触发条件 | 动作 |
|---|---|
| 测试失败 | 带最小失败集回灌 S3 |
| 同一失败集连续两轮不变 | 判定实现层改不动,升级回 S2——很可能是测试写错了 |
| S2 改后仍不变 | 升级回 S1,契约理解有误,触发第二次人工审核 |

不设升级链的闭环会在实现层无限打磨一个其实源于上游的错误。

---

## 2. 数据模型与状态机

```
Run      (id, spec_path, status, budget_usd, spent_usd, created_at, cancel_requested)
Stage    (id, run_id, kind, seq, status, attempt_count, lease_owner, lease_expires_at)
Attempt  (id, stage_id, n, status, tokens_in, tokens_out, cost_usd, failure_digest)
Artifact (id, run_id, stage_kind, attempt_n, path, sha256, kind)
Review   (id, run_id, stage_id, status, reviewer, note, decided_at)
Event    (id, run_id, stage_id, attempt_id, seq, ts, type, payload_json)
```

**状态机**

- `Run`:`queued → running → awaiting_review → running → verifying → succeeded | failed | cancelled`
- `Stage`:`pending → running → produced → awaiting_review → approved | rejected → pending → done | failed`
- `Attempt`:`running → succeeded | failed | aborted`

**Run 的状态是 Stage 状态的派生量**,不独立维护,避免双写不一致。真相来源是 Stage 表加 Event 日志。

**产物按 `(stage, attempt)` 路径隔离:**

```
runs/<run_id>/<stage_kind>/<attempt_n>/...
```

重跑永不覆盖上一轮产物。审核页能并排对比两轮之间的 diff,事后也能归因。

**持久化与恢复**

SQLite 单文件存状态,append-only `Event` 表存全部过程,产物落文件系统。

worker 启动时扫 `stage.status = 'running' AND lease_expires_at < now()`:把该 attempt 标 `aborted`,stage 退回 `pending`,**`attempt_count` 不回退**——崩溃也消耗一次预算,防止崩溃循环把预算烧穿。

**取消**:协作式。`cancel_requested` 置位,agent 循环在每次工具调用边界检查,落地为 `cancelled` 而不是杀进程,保证产物和事件日志完整。

---

## 3. Agent 循环与受控执行

```
context = [stage_prompt, upstream_artifacts, review_notes?, failure_feedback?]
loop:
    resp = model(context, tools)
    if resp.tool_calls:  execute via tool layer; append results
    elif resp.finish:    break
    if steps > max_steps or spent > budget or cancel_requested: abort
```

**上下文组织**(刻意的取舍,不是默认行为):

- **不把整份规格给 S3。** S3 只拿 `contract.json` 和失败用例。自然语言歧义已经在 S1 被消解成 IR,再给一遍只会让模型在两个来源之间摇摆。
- **失败反馈只给最小失败集:** 最多 N 个失败用例的名字、断言行、实际响应。不给完整 pytest 输出——省 token,也降噪。
- **审核意见作为独立的带标记段落**,排在最高优先级位置,与上游产物区分开。

**工具层** —— 六个工具,没有 `run_shell`:

| 工具 | 约束 |
|---|---|
| `list_files(dir)` | 限 workspace 内 |
| `read_file(path, range?)` | `realpath` 后必须以 workspace 为前缀 |
| `write_file(path, content)` | 同上,且禁止写 `runtime/`,单文件大小上限 |
| `run_tests(suite)` | 固定命令行,60 秒超时,只回摘要 |
| `start_service()` | 固定执行 `start.sh`,分配空闲端口,等 health,30 秒超时 |
| `finish(summary)` | 结束本阶段 |

路径逃逸、写入骨架、任意命令执行三条路全部堵死。这就是"受控执行"的完整答案。

**停止条件** —— 四条同时生效:

1. 每阶段 attempt 上限 3
2. 全局美元预算,每次模型调用前预检
3. 无进展检测:`failure_digest` 为失败用例名集合的 sha256,连续两轮相同即升级到上游
4. 墙钟超时,每 run 30 分钟

---

## 4. 可观测

每次模型调用和工具调用写一条 `Event`:阶段、attempt、类型、输入输出摘要、耗时、prompt/completion tokens、按模型单价折算的成本。

- **运行列表**:状态、当前阶段、累计成本、耗时
- **运行详情**:事件时间线,可展开单条看完整输入输出
- **审核页**:`contract.json` 并排 diff(与上一轮或与空),批准 / 打回加意见

成本不只是展示:它是停止条件 2 的数据来源。

---

## 5. 主要失败模式

| 失败模式 | 症状 | 对策 |
|---|---|---|
| 规格歧义被静默猜测 | 边界行为错,且无法归因 | S1 强制产出 `assumptions[]`,人审时可见,写入交付 README |
| 测试与实现同错 | 自测全绿,评审测试挂 | 测试从 IR 生成而非从实现反推;公开 conformance 做独立交叉验证 |
| 修复振荡 | 改 A 坏 B,来回摆 | `failure_digest` 无进展检测,升级到上游而非在实现层继续磨 |
| 骨架被改坏 | 通用行为整体回归 | `runtime/` 对工具层只读,自带单测,每轮验证先跑 |
| 长上下文漂移 | 后期生成质量下降 | 阶段化,每阶段只喂它需要的产物,失败反馈取最小集 |
| 崩溃丢状态 | run 卡死或重复执行 | SQLite 租约,产物按 attempt 隔离,事件日志可重放 |
| 成本失控 | 预算烧穿 | 调用前预检,阶段级 attempt 上限,详情页实时成本 |

---

## 6. 24 小时取舍

### 做

- 四阶段流水线,S1 契约与 S2 测试套件两道人工审核关卡
- 手写 `runtime/`,覆盖 `CONVENTIONS.md` 全部条款,自带单测
- SQLite 持久化、worker 租约、重启恢复、协作式取消
- 事件日志与运行详情页(时间线、tokens、成本)
- 工具层六个工具,无裸 shell
- 最小 Web UI:运行列表、详情时间线、契约 diff 审核页

### 砍

| 砍掉 | 为什么 |
|---|---|
| 多 run 并发 | 单 worker 够演示;并发只增加租约与端口竞争的调试成本,不加分 |
| 容器沙箱 | 工具层白名单已满足受控执行;Docker 吃掉两小时,本机演示零收益 |
| 富交互 diff 编辑器 | 服务端渲染的并排 JSON diff 够审核用 |
| 规格变更的增量传播 | MVP 走"改规格 → 重跑 → 契约 diff 对比上一轮",已能展示传播;真正的增量 patch 太贵 |
| 多模型路由与成本优化 | 单模型固定,成本靠上限控制而不是靠选型 |
| 认证与多用户 | 本机单人演示 |
| 产出服务的语言可选 | 固定 Python,因为骨架要手写一次 |

### 里程碑

| 时段 | 内容 |
|---|---|
| H0–H2 | `runtime/` 骨架与自带单测 |
| H2–H4 | 持久化、状态机、worker、取消、重启恢复 |
| H4–H7 | 四阶段 agent、工具层、失败回灌 |
| H7–H9 | Web UI:列表、详情、审核 |
| H9–H11 | 跑通 room-booking,公开 conformance 全绿 |
| **H11–H12** | **自写第二份规格验证泛化性** |
| H12–H13 | README、`DESIGN_DELTA.md`、演示视频 |

H11–H12 这一步是唯一能验证"不是只针对示例规格做"的手段,所以在里程碑里显式占位,而不是等有空再说。

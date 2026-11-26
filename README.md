# Spec → Service

输入一份 Markdown 业务规格,自动产出一个**可运行、并且符合规格**的 HTTP 服务。

不是做一个会议室预订服务,是做一台**造服务的机器**。评审时换一份没见过的规格,
这台机器不改一行。

## 一条命令启动

```bash
cd platform && ../.venv/bin/python server.py --port 8077
```

打开 <http://127.0.0.1:8077>。

平台本身零第三方依赖(纯标准库,Python 3.9+);`.venv` 只是为了在验证阶段
跑被测服务的 pytest 套件。首次使用先建虚拟环境:

```bash
python3 -m venv .venv && .venv/bin/pip install pytest
```

## 配置 DeepSeek API Key

系统需要一个模型 key 才能跑真实阶段。**两种方式任选**,推荐第一种。

### 方式一:在界面里填(推荐)

1. 启动服务,浏览器打开 <http://127.0.0.1:8077>
2. 点右上角的 **⚙** 按钮
3. 在「DeepSeek API Key」里粘贴你的 key,形如 `sk-xxxxxxxx`
4. 顺便确认三个阶段的模型,保存

保存后立即生效,**不用重启服务**。key 存在本机数据库里,刷新页面后输入框是空的,
只有一行掩码提示(例如 `sk-abc…2345`)——接口永远不会把明文回传给浏览器。

第一次填之前,设置面板会显示「还没有配置 key」;此时发起运行,阶段会失败并提示
「没有配置 DeepSeek API Key:请点右上角 ⚙ 设置填入」。

### 方式二:用环境变量

在仓库根建一个 `.env` 文件:

```bash
DEEPSEEK_API_KEY=sk-xxxxxxxx
PLATFORM_ENGINE=deepseek
```

`.env` 已经在 `.gitignore` 里,**不会被提交**。用这种方式时,设置面板会显示
「目前来自 .env 文件」;若同时在界面里填了 key,以数据库里的为准。

### 按阶段选模型

实现阶段最吃能力,默认单独用更强的模型:

| 阶段 | 默认模型 | 说明 |
|---|---|---|
| S1 契约 | `deepseek-flash` | 文本抽取,flash 足够 |
| S2 测试 | `deepseek-flash` | 契约已在上下文里,不需要更强 |
| S3 实现 | `deepseek-v4-pro` | 要读骨架、写代码、起服务、跑测试 |

三处都可以在界面设置里改,也可以用环境变量覆盖:

```bash
DEEPSEEK_MODEL_CONTRACT=deepseek-flash
DEEPSEEK_MODEL_TESTS=deepseek-flash
DEEPSEEK_MODEL_IMPL=deepseek-v4-pro
```

### 关于 key 的安全性

- key 只存在本机 `platform.sqlite3` 的 `settings` 表里,或你本地的 `.env`
- 读设置的接口只返回掩码,明文不出服务端
- `.env`、`*.key`、`*.sqlite3` 都在 `.gitignore` 里
- 仓库里没有任何 key,提交前可以用这条命令自查:

```bash
git log --all -p | grep -c "sk-"     # 应为 0
```

### 不配 key 也能看流程

如果只想看流水线跑起来,把引擎切到演示模式:

```bash
PLATFORM_ENGINE=mock ../.venv/bin/python server.py --port 8077
```

演示引擎不走模型,产物由模板生成,但事件流、审核关卡、任务树、升级链全部真实。
界面上会标 `demo 引擎`。

## 怎么输入一份新规格

两种方式,界面上都有:

1. **下拉选** `given/specs/` 里已有的规格,点「新建运行」
2. **粘贴规格…** —— 把任意一份遵守 `CONVENTIONS.md` 的 Markdown 贴进来

## 它怎么工作

四个阶段,前两个停下等人审核:

```
规格 ──S1──> 契约 IR ──S2──> 测试套件 ──S3──> 服务 ──S4──> 验证结果
              ▲ 人审          ▲ 人审                        │
              └──────────────── 失败升级链 ◀─────────────────┘
```

**S1 契约** 把规格抽成结构化 IR(端点、校验顺序、业务冲突、状态机、歧义假设)。
**S2 测试** 从 IR 生成用例,不从实现反推——否则测试和实现会一起错。
**S3 实现** 只写 `app/`,挂在手写的只读 `runtime/` 上。
**S4 验证** 起服务、跑测试、校验 schema,失败回灌。

界面上有四层,逐级下钻:

| 层 | 位置 | 回答什么 |
|---|---|---|
| L1 编排 | `#/` | 状态管理 agent 在管什么 |
| L2 任务书 | `#/run/<id>` | 这份任务要做什么 |
| L3 执行 | `#/run/<id>/workspace` | 实际怎么跑的 |
| L4 阶段 | `#/run/<id>/stage/<seq>` | 每一次尝试干了什么 |


## 工具层:agent 能碰到的全部东西

**没有 `run_shell`。** agent 只能通过下面六个工具动手,每个都有硬边界。

| 工具 | 参数 | 约束 |
|---|---|---|
| `list_files` | `path` | 限制在 workspace 内 |
| `read_file` | `path` | `realpath` 后必须以 workspace 为前缀,单次最多 200KB |
| `write_file` | `path`, `content` | 同上;且**禁止写 `runtime/`**;单文件 400KB 上限 |
| `run_tests` | `target`, `suite` | 固定命令行 `pytest <suite> -q --no-header -x --tb=line`,90 秒超时,只回最后 12 行 |
| `start_service` | `target` | 固定执行 `start.sh`,分配空闲端口,等健康检查 30 秒 |
| `finish` | `summary` | 结束本阶段 |

三条防线对应三件事:路径逃逸(`_jail` 做 `realpath` 前缀检查)、写入骨架
(`_forbid_skeleton` 拒绝 `runtime/` 下任何路径)、任意命令执行(根本没有这个工具)。

### 每个阶段开放哪些工具

不是全量开放——少一个工具,模型就少一条走神的退路。

| 阶段 | 开放的工具 | 为什么 |
|---|---|---|
| S1 契约 | `read_file` `write_file` `finish` | 只需读规格、写 `contract.json` |
| S2 测试 | `write_file` `finish` | 契约全文已在 prompt 里,连读文件都不给 |
| S3 实现 | 全部六个 | 要读骨架、写代码、起服务、跑测试 |
| S4 验证 | (不走模型) | 由平台直接调 `start_service` + `run_tests` |

S2 最初给了全量工具,模型把 20 步全花在读 `runtime/` 上,**一行代码没写**。
收窄到 `write_file`/`finish` 之后,一次就写完了。

### 一次真实运行的调用分布

取自示例规格跑完的一轮,共 103 次工具调用:

| 阶段 | 调用次数 | 分布 |
|---|---|---|
| S1 契约 | 5 | `read_file`×2 · `write_file`×2 · `finish`×1 |
| S2 测试 | 6 | `read_file`×3 · `list_files`×1 · `write_file`×1 · `finish`×1 |
| **S3 实现** | **88** | `read_file`×49 · `list_files`×14 · `run_tests`×11 · `write_file`×10 · `start_service`×3 · `finish`×1 |
| S4 验证 | 4 | `start_service`×2 · `run_tests`×2 |

工作量高度集中在实现阶段——读代码 49 次、改代码 10 次、跑测试 11 次,是典型的
"读-改-测"循环。契约和测试阶段几乎是一次成型。

S3 开头几轮的调用序列:

```
read_file(service/RUNTIME.md)          ← 先看装配说明书
read_file(contract.json)               ← 再看要做什么
list_files(.)
read_file(service/runtime/__init__.py) ← 确认对外 API
list_files(service/app)
read_file(service/tests/test_contract.py)
read_file(service/runtime/pagination.py)
read_file(service/runtime/store.py)
read_file(service/runtime/routing.py)
...
write_file(service/app/rooms.py)       ← 读完才开始写
run_tests(...)                         ← 写完立刻自己验
start_service(...)
```

### 每一次调用都留痕

每次工具调用写一条事件:工具名、参数摘要、耗时、结果摘要。界面的时间线上
`▸` 就是它,点进阶段还能看到完整序列。这就是「可观测」那条要求的落点——
不是给个总数,是能逐条回放。


## 目录

```
platform/            平台本体(编排、工具层、Web UI)
  db.py              持久化:run/stage/attempt/artifact/review/event/tasks/lifecycle
  tools.py           受控执行:六个工具,没有 shell
  engine.py          演示引擎(mock)
  engine_deepseek.py 真实模型引擎(工具调用循环)
  planner.py         从规格解析任务树
  statemanager.py    状态管理 agent:观察 / 归因 / 决策
  orchestrator.py    调度、租约、重试、失败升级链
  server.py          JSON API + 静态 UI + 后台 worker
  ui/                三栏应用界面
service_template/    产出的服务所用的手写骨架
  runtime/           通用层:身份、错误、顺序、时钟、幂等、分页、限流
  RUNTIME.md         给 agent 看的注册 API 说明书
given/               题目材料(规格、约定、公开测试)
deck/                答辩用网页幻灯片
DESIGN.md            第 1 小时的架构设计
DESIGN_DELTA.md      实际实现与设计的偏差
```


## 演示视频

`demo.mp4`(约 2 分钟,120 秒)——真实模型(deepseek-flash)完整跑一轮:

| 时间 | 内容 |
|---|---|
| 0:00–0:08 | 标题 |
| 0:08–0:28 | 状态管理 agent:编排层、七类停机原因、受管 agent |
| 0:28–0:48 | 任务书:规格正文、基础要求、任务树 16 节点 |
| 0:48–1:18 | workspace:四阶段状态、190 条事件时间线 |
| 1:18–1:40 | 下钻到阶段:每次尝试的耗时、token、成本 |
| 1:40–2:00 | 结论:官方 conformance 17/17 |

这一轮的真实数据:

```
19:26:18  运行创建
19:26:43  S1 契约 第 1 轮 → 人工打回(要求补 attendees 边界与 admin 可见性)
19:27:30  S1 契约 第 2 轮 → 批准
19:32:29  S2 测试 完成 → 批准
19:34:33  S3 实现 第 1 轮 → S4 验证失败,回灌
19:36:16  运行成功(S3 两次、S4 两次)
```

产出服务跑官方用例:**17 passed**。

## 验证

产出的服务目录里执行:

```bash
cd <run 的 service 目录> && PORT=8080 ./start.sh
```

然后跑官方公开测试:

```bash
cd given/conformance && ../../.venv/bin/python -m pytest --base-url http://127.0.0.1:8080 -q
```

当前产出的服务在这套用例上是 17 passed。

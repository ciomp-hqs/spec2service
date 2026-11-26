"""DeepSeek 引擎:真正的模型驱动阶段。

只通过工具层那六个工具动手,没有任意 shell。每轮把 assistant 的 tool_calls
执行掉,把结果作为 tool 消息喂回去,直到调用 finish 或触到步数上限。
"""
import json
import os
import time
import urllib.error
import urllib.request

import db
from engine import StageResult
from tools import ToolError

API = os.environ.get("DEEPSEEK_BASE", "https://api.deepseek.com")
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
MAX_STEPS = int(os.environ.get("PLATFORM_MAX_STEPS", "26"))

#: 每阶段可用的工具。少一个工具,模型就少一条走神的退路。
STAGE_TOOLS = {
    "contract": ["read_file", "write_file", "finish"],
    "tests": ["write_file", "finish"],
    "impl": ["list_files", "read_file", "write_file", "run_tests",
             "start_service", "finish"],
}
#: 每阶段用哪个模型。实现阶段最吃能力,单独指定;可用环境变量覆盖。
STAGE_MODEL = {
    "contract": os.environ.get("DEEPSEEK_MODEL_CONTRACT", MODEL),
    "tests": os.environ.get("DEEPSEEK_MODEL_TESTS", MODEL),
    "impl": os.environ.get("DEEPSEEK_MODEL_IMPL", "deepseek-v4-pro"),
}

#: 每阶段的步数预算,写进提示里让模型自己规划
STAGE_STEPS = {"contract": 8, "tests": 12, "impl": 24}

#: 判断"是否交付"的产物。模型写出来了就算数,不强求它记得调 finish。
DELIVERABLE = {
    "contract": "contract.json",
    "tests": "service/tests/test_contract.py",
    "impl": "service/app/main.py",
}

TOOLS = [
    {"type": "function", "function": {
        "name": "list_files", "description": "列出目录内容(限 workspace 内)",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "相对 workspace 的目录,默认 ."}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "read_file", "description": "读一个文本文件",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file", "description": "写文件(不能写 runtime/,它是只读骨架)",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "run_tests", "description": "跑 pytest。返回通过与否和最后若干行输出",
        "parameters": {"type": "object", "properties": {
            "target": {"type": "string", "description": "相对目录,默认 service"},
            "suite": {"type": "string", "description": "测试目录或文件,默认 tests"}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "start_service", "description": "执行 start.sh 并等健康检查,返回端口",
        "parameters": {"type": "object", "properties": {
            "target": {"type": "string", "description": "默认 service"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "finish", "description": "结束本阶段",
        "parameters": {"type": "object", "properties": {
            "summary": {"type": "string", "description": "一句话说明这轮做了什么"}},
            "required": ["summary"]}}},
]

SYSTEM = """你是一个后端工程 agent,在"规格 → 服务"流水线里负责一个阶段的产出。

**你有步数预算,超了就失败。** 先看清要交付什么,尽早调用 write_file 落盘,
再迭代修改。不要为了"先了解全貌"而通读仓库——上游产物已经放在你的上下文里了。

硬性约束:
- 你只能通过工具读写文件;没有 shell。
- runtime/ 是别人手写的通用层,**只读**。身份校验、错误信封、检查顺序、服务时钟、
  幂等、分页、限流都在里面,你不许重写,也不许绕过。你只写 app/。
- 找不到答案就去看 RUNTIME.md 和 runtime/__init__.py,不要猜 API。
- 完成时调用 finish,summary 用一句话说清做了什么。
"""

PROMPTS = {
    "contract": """阶段:S1 契约。

读规格和通用约定,产出一份结构化契约 contract.json,写入 workspace 根目录(路径写 contract.json)。

契约需要包含:
{schema}

要求:
- validations 按规格里写的顺序编号,不要重排。
- 每条业务冲突写明 status 与 code。
- assumptions:规格里有歧义、你自行做了判断的地方,逐条写下来(q/a/why)。
- 只做抽取,不要写任何代码。

完成后调用 finish。""",

    "tests": """阶段:S2 测试。

**不要读 runtime/ 或 RUNTIME.md。** 测试是黑盒 HTTP 调用,和实现细节无关。
契约全文已经贴在你下面,不需要再 read_file。

基于契约写一套 pytest 黑盒测试,放到 service/tests/test_contract.py。

- 只用标准库 urllib,不要 import 项目内部模块。
- 服务地址从环境变量 BASE_URL 读:`BASE=os.environ["BASE_URL"]`
- 每个端点至少:一个成功用例 + 每条 validation 一个反例 + 每条业务冲突一个反例。
- 用例名要能看出测的是什么,例如 test_duplicate_room_name_conflicts。
- 不要 mock,直接打真实 HTTP。

写完调用 finish。""",

    "impl": """阶段:S3 实现。

按契约在 service/app/ 下实现端点;service/runtime/ 是只读骨架,别碰。

先读 RUNTIME.md(在 workspace 的 service/RUNTIME.md),那是注册 API 的说明书。
再看 runtime/__init__.py 确认导出名。必要时看 app/ 里已有的范例文件。

要点:
- app/main.py 定义 ROLES 并 import 各端点模块(import 即注册)。
- 用 @route(...) 声明端点,runtime 会按固定顺序做身份/限流/解析/角色检查。
- handler 里只写业务:抛 ValidationError(422)/ ConflictError(409)。
- 存储用 runtime 的 store。

写完先 start_service 确认能起来,再 run_tests。失败就改。
全部通过后调用 finish。""",
}

CONTRACT_SCHEMA = """{
  "service_name": "...",
  "roles": {"values": [...], "default": "..."},
  "resources": [{"name": "...", "fields": [{"name": "...", "type": "..."}]}],
  "endpoints": [{
    "id": "...", "method": "POST", "path": "/...",
    "roles": [...], "idempotent": false, "paginated": false,
    "rate_limit": {"scope": "user", "limit": 10, "window_s": 60},
    "validations": [{"order": 1, "rule": "...", "error": {"status": 422, "code": "validation_error"}}],
    "business_rules": [{"id": "...", "desc": "...", "error": {"status": 409, "code": "..."}}],
    "response": {"status": 201, "shape": "..."}
  }],
  "state_machines": [],
  "assumptions": [{"q": "...", "a": "...", "why": "..."}]
}"""


class DeepSeekEngine:
    name = "deepseek"

    def __init__(self, api_key, model=MODEL, base=API):
        self.key = api_key
        self.model = model
        self.base = base.rstrip("/")
        self.total_in = 0
        self.total_out = 0
        self.stage_model = model

    # -- 一次 HTTP ------------------------------------------------------
    def _key(self):
        """每轮都读一次:用户在界面上改了 key 立刻生效,不用重启。"""
        k = (db.setting_get("deepseek_api_key") or self.key or "").strip()
        if not k:
            raise RuntimeError("没有配置 DeepSeek API Key:请点右上角 ⚙ 设置填入")
        return k

    def _model_for(self, kind):
        return (db.setting_get("model_" + kind) or
                STAGE_MODEL.get(kind) or self.model)

    def _chat(self, messages, tools):
        body = json.dumps({"model": self.stage_model, "messages": messages,
                           "tools": tools,
                           "temperature": 0.2, "max_tokens": 8000}).encode()
        req = urllib.request.Request(
            self.base + "/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + self._key()})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                raw = e.read().decode()[:400]
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise RuntimeError(f"DeepSeek HTTP {e.code}: {raw}")
            except Exception:
                if attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise
        raise RuntimeError("DeepSeek 调用失败")

    # -- 工具分发 -------------------------------------------------------
    def _exec(self, tools, name, args):
        try:
            if name == "list_files":
                return {"ok": True, "items": tools.list_files(args.get("path", "."))}
            if name == "read_file":
                return {"ok": True, "content": tools.read_file(args["path"])}
            if name == "write_file":
                return {"ok": True, "path": tools.write_file(args["path"], args["content"])}
            if name == "run_tests":
                return {"ok": True, **{k: v for k, v in tools.run_tests(
                    args.get("target", "service"), args.get("suite", "tests")).items()
                    if k != "proc"}}
            if name == "start_service":
                r = tools.start_service(args.get("target", "service"))
                r["proc"].terminate()
                return {"ok": True, "port": r["port"], "healthy": True}
            return {"ok": False, "error": f"未知工具 {name}"}
        except ToolError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # -- 阶段 -----------------------------------------------------------
    def run_stage(self, ctx):
        kind = ctx["stage_kind"]
        tools = ctx["tools"]
        emit = ctx["emit"]
        self.stage_model = self._model_for(kind)

        sysprompt = SYSTEM
        if kind == "impl":
            try:
                sysprompt += "\n\n=== RUNTIME.md ===\n" + tools.read_file("service/RUNTIME.md")
            except Exception:
                pass

        if kind == "contract":
            user = PROMPTS["contract"].format(schema=CONTRACT_SCHEMA) + \
                "\n\n=== 业务规格 ===\n" + (ctx.get("spec_text") or "")
            try:
                user += "\n\n=== CONVENTIONS.md ===\n" + tools.read_file("CONVENTIONS.md")
            except Exception:
                pass
        else:
            user = PROMPTS[kind]
            try:
                user += "\n\n=== 契约 ===\n" + tools.read_file("contract.json")
            except Exception:
                user += "\n\n(读不到 contract.json)"
            if ctx.get("review_note"):
                user += "\n\n=== 上一轮审核意见(必须处理) ===\n" + ctx["review_note"]
            if ctx.get("feedback"):
                user += ("\n\n=== 上一轮验证失败(必须修正,否则还会失败) ===\n"
                         + ctx["feedback"])
            user += "\n\n=== 当前文件 ===\n" + "\n".join(tools.list_files("."))

        budget = STAGE_STEPS.get(kind, MAX_STEPS)
        user += f"\n\n(你在本阶段最多 {budget} 步。第 {max(2, budget // 3)} 步之前必须已经写出第一版文件。)"
        messages = [{"role": "system", "content": sysprompt},
                    {"role": "user", "content": user}]

        summary = ""
        tin = tout = 0
        for step in range(budget):   # 用和提示里一致的真实预算
            if ctx.get("should_stop") and ctx["should_stop"]():
                break
            t0 = time.time()
            allowed = set(STAGE_TOOLS.get(kind, [t["function"]["name"] for t in TOOLS]))
            tools_now = [t for t in TOOLS if t["function"]["name"] in allowed]
            resp = self._chat(messages, tools_now)
            ms = int((time.time() - t0) * 1000)
            usage = resp.get("usage") or {}
            u_in = usage.get("prompt_tokens", 0)
            u_out = usage.get("completion_tokens", 0)
            tin += u_in
            tout += u_out
            msg = resp["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            emit("model", f"模型调用 · 第 {step + 1} 轮",
                 (msg.get("content") or "")[:600] or "(工具调用)",
                 duration_ms=ms, tokens_in=u_in, tokens_out=u_out, cost_usd=0.0)

            finish_reason = resp["choices"][0].get("finish_reason")
            amsg = {"role": "assistant", "content": msg.get("content") or ""}
            # 空的 tool_calls 数组会被 API 拒绝,只有真的有调用时才带上
            if calls:
                amsg["tool_calls"] = calls
            messages.append(amsg)
            if not calls:
                # 空回复或只说话不动手:推它一把,不要当成阶段结束
                if not (msg.get("content") or "").strip():
                    messages.append({"role": "user",
                                     "content": "你上一条是空的。请直接调用工具完成本阶段。"})
                else:
                    messages.append({"role": "user",
                                     "content": "请现在调用工具把文件写出来;完成后调用 finish。"})
                if finish_reason == "stop" and step < 2:
                    continue
                continue

            for c in calls:
                fn = c["function"]["name"]
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                except ValueError:
                    args = {}
                if fn == "finish":
                    summary = args.get("summary") or "完成"
                    messages.append({"role": "tool", "tool_call_id": c["id"],
                                     "content": json.dumps({"ok": True})})
                    ctx["emit"]("tool", "finish()", summary)
                    return StageResult(True, summary, self._collect(tools), tin, tout, 0.0)
                result = self._exec(tools, fn, args)
                messages.append({"role": "tool", "tool_call_id": c["id"],
                                 "content": json.dumps(result, ensure_ascii=False)[:8000]})

        # 没调 finish,但产物在,就算交付——模型忘了收尾不该让人白等一轮
        want = DELIVERABLE.get(kind)
        if want:
            try:
                tools.read_file(want)
                return StageResult(True, f"产物 {want} 已落盘(未调用 finish)",
                                   self._collect(tools), tin, tout, 0.0)
            except Exception:
                pass
        return StageResult(False, summary or f"达到 {budget} 步上限且没有产出 {want}",
                           self._collect(tools), tin, tout, 0.0)

    def _collect(self, tools):
        out = {}
        for rel in ("contract.json", "service/tests/test_contract.py", "service/app/main.py"):
            try:
                out[rel] = tools.read_file(rel)
            except Exception:
                continue
        return out

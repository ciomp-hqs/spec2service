"""阶段引擎:把"某个阶段该产出什么"这件事抽象出来。

两种实现:
  MockEngine      —— 不走模型,产物由模板生成。用来在没有 API key 时演示
                     整条流水线、审核关卡、时间线和闭环,产物上会标注 demo。
  AnthropicEngine —— 真调模型。接口与 Mock 完全一致,替换即可。
"""
import json
import os
import shutil
import time

DEMO_DELAY = float(os.environ.get("PLATFORM_DEMO_DELAY", "0.4"))
SKELETON = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "..", "service_template")


class StageResult:
    def __init__(self, ok, summary, artifacts=None, tokens_in=0, tokens_out=0, cost=0.0):
        self.ok = ok
        self.summary = summary
        self.artifacts = artifacts or {}
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.cost = cost


class MockEngine:
    """演示引擎。产物写进 workspace,并发出与真实调用同构的事件。"""

    name = "mock"

    def run_stage(self, ctx):
        kind = ctx["stage_kind"]
        emit = ctx["emit"]
        ws = ctx["workspace"]

        if kind == "contract":
            return self._contract(ctx, ws, emit)
        if kind == "tests":
            return self._tests(ctx, ws, emit)
        if kind == "impl":
            return self._impl(ctx, ws, emit)
        raise ValueError(kind)

    # -- S1 -----------------------------------------------------------
    def _contract(self, ctx, ws, emit):
        time.sleep(DEMO_DELAY)
        emit("model", "模型调用 · S1 抽取契约", "输入:规格全文 + CONVENTIONS.md 摘要",
             tokens_in=1840, tokens_out=920, cost_usd=0.011)
        time.sleep(DEMO_DELAY)
        ir = {
            "demo": True,
            "service_name": ctx["spec_name"],
            "roles": {"values": ["member", "admin"], "default": "member"},
            "resources": [
                {"name": "Widget", "fields": [
                    {"name": "id", "type": "id"},
                    {"name": "name", "type": "string"},
                    {"name": "size", "type": "int"},
                    {"name": "status", "type": "enum",
                     "values": ["active", "retired"]},
                ]}
            ],
            "endpoints": [
                {"id": "create_widget", "method": "POST", "path": "/widgets",
                 "roles": ["member", "admin"], "idempotent": True, "paginated": False,
                 "validations": [
                     {"order": 1, "rule": "name 去空白后 1–100 字符",
                      "error": {"status": 422, "code": "validation_error"}},
                     {"order": 2, "rule": "size 是整数且 1–500",
                      "error": {"status": 422, "code": "validation_error"}},
                 ],
                 "business_rules": [
                     {"id": "dup_name", "desc": "同名(不区分大小写)已存在",
                      "error": {"status": 409, "code": "duplicate_widget_name"}}
                 ],
                 "response": {"status": 201, "shape": "Widget"}},
                {"id": "list_widgets", "method": "GET", "path": "/widgets",
                 "roles": ["member", "admin"], "paginated": True,
                 "response": {"status": 200, "shape": "WidgetList"}},
            ],
            "state_machines": [],
            "assumptions": [
                {"q": "429 在检查链中的位置",
                 "a": "401 之后、400 之前",
                 "why": "规格说 400 计入限流而 429 不计入;若 400 先判,超限时的坏 JSON 会继续消耗名额"},
            ],
        }
        # 审核意见真的进产物:打回后这一轮会多出一条修订记录,审核页能看到差异
        note = (ctx.get("review_note") or "").strip()
        if note:
            ir["assumptions"].append({
                "q": "上一轮审核意见", "a": note,
                "why": "按意见修订,本轮沿用", "from_review": True,
            })
            ir["revision"] = ir.get("revision", 0) + 1
        ctx["tools"].write_file("contract.json",
                                json.dumps(ir, ensure_ascii=False, indent=2))
        summary = "抽出 2 个端点、1 条业务冲突、1 条显式假设"
        if ctx.get("review_note"):
            summary += ";已按审核意见修订"
        return StageResult(True, summary,
                           {"contract.json": json.dumps(ir, ensure_ascii=False, indent=2)},
                           tokens_in=1840, tokens_out=920, cost=0.011)

    # -- S2 -----------------------------------------------------------
    def _tests(self, ctx, ws, emit):
        time.sleep(DEMO_DELAY)
        emit("model", "模型调用 · S2 生成用例", "输入:contract.json",
             tokens_in=960, tokens_out=1420, cost_usd=0.014)
        body = '''"""由 S2 从契约 IR 生成的用例(demo 引擎产物)。"""
import json
import os
import urllib.error
import urllib.request

BASE = os.environ["BASE_URL"].rstrip("/")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method, path, body=None, user="alice", role=None):
    h = {"Accept": "application/json"}
    if user:
        h["X-User-Id"] = user
    if role:
        h["X-Role"] = role
    data = json.dumps(body).encode() if body is not None else None
    if data:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with OPENER.open(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_missing_user_is_401():
    assert call("GET", "/widgets", user=None)[0] == 401


def test_create_widget():
    st, body = call("POST", "/widgets", {"name": "Alpha", "size": 4})
    assert st == 201, body
    assert body["name"] == "Alpha" and body["size"] == 4


def test_size_must_be_int():
    assert call("POST", "/widgets", {"name": "A", "size": "4"})[0] == 422


def test_duplicate_name_conflicts():
    call("POST", "/widgets", {"name": "Beta", "size": 2})
    st, body = call("POST", "/widgets", {"name": "beta", "size": 2})
    assert st == 409 and body["error"]["code"] == "duplicate_widget_name"


def test_list_is_paginated():
    st, body = call("GET", "/widgets?limit=2")
    assert st == 200 and "items" in body and "next_cursor" in body
'''
        ctx["tools"].write_file("service/tests/test_contract.py", body)
        return StageResult(True, "生成 5 条用例:身份、校验、冲突、分页",
                           {"service/tests/test_contract.py": body},
                           tokens_in=960, tokens_out=1420, cost=0.014)

    # -- S3 -----------------------------------------------------------
    def _impl(self, ctx, ws, emit):
        time.sleep(DEMO_DELAY)
        emit("model", "模型调用 · S3 生成实现", "输入:contract.json + 失败反馈",
             tokens_in=2100, tokens_out=1600, cost_usd=0.021)
        src = os.path.realpath(SKELETON)
        dst = os.path.join(ws, "service")
        os.makedirs(dst, exist_ok=True)
        written = []
        for name in ("runtime", "app", "tests", "start.sh"):
            s = os.path.join(src, name)
            d = os.path.join(dst, name)
            if os.path.isdir(s):
                if os.path.isdir(d):
                    shutil.rmtree(d)
                shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            elif os.path.isfile(s):
                shutil.copy2(s, d)
            written.append(name)
        for name in written:
            emit("tool", f"write_file(service/{name})", "来自骨架模板", duration_ms=12)
        return StageResult(True, "生成 app/ 与装配,挂在只读 runtime/ 上",
                           {"service": "\n".join(written)},
                           tokens_in=2100, tokens_out=1600, cost=0.021)


class AnthropicEngine:
    """真调模型。未配置 key 时由编排器拒绝选用。"""

    name = "anthropic"

    def __init__(self, api_key, model="claude-sonnet-5-5"):
        self.api_key = api_key
        self.model = model

    def run_stage(self, ctx):
        raise NotImplementedError(
            "接入真实模型:用 tools 的六个工具做成 tool_use 循环,"
            "每次调用后 emit('model', ...) 记录 token 与成本。"
        )


def make_engine(kind):
    if kind == "anthropic":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise SystemExit("选了 anthropic 引擎但没有 ANTHROPIC_API_KEY")
        return AnthropicEngine(key)
    return MockEngine()

"""平台服务:JSON API + 静态 UI + 后台 worker。

进程重启后 worker 从 SQLite 恢复——租约超期的阶段被回收重排,运行状态不丢也不乱。
"""
import json
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import db
import planner
from orchestrator import Orchestrator, STAGE_LABEL

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, "ui")
SPECS = os.path.join(HERE, "..", "given", "specs")

ORCH = None
WORKER = None


def start_worker(orch):
    def loop():
        while True:
            try:
                if not orch.tick():
                    time.sleep(0.3)
            except Exception as e:  # noqa: BLE001
                print("[worker]", e, flush=True)
                time.sleep(1)
    t = threading.Thread(target=loop, daemon=True, name="worker")
    t.start()
    return t


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):  # 静音访问日志
        pass

    # -- 基础 -----------------------------------------------------------
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        raw = body if isinstance(body, bytes) else str(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode() or "{}")
        except ValueError:
            return None

    # -- 路由 -----------------------------------------------------------
    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(p.query)
        path = p.path
        try:
            if path == "/":
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path == "/api/specs":
                return self._json(200, {"items": list_specs()})
            if path == "/api/settings":
                return self._json(200, settings_view())
            if path == "/api/conventions":
                return self._json(200, conventions())
            if path == "/api/overview":
                return self._json(200, overview())
            if path == "/api/runs":
                rows = db.all_("SELECT * FROM runs ORDER BY created_at DESC LIMIT 60")
                return self._json(200, {"items": [summary(r) for r in rows]})
            m = re.match(r"^/api/runs/([\w]+)$", path)
            if m:
                return self._json(200, run_detail(m.group(1)))
            m = re.match(r"^/api/runs/([\w]+)/artifact$", path)
            if m:
                return self._json(200, artifact(m.group(1), q))
            m = re.match(r"^/api/runs/([\w]+)/diff$", path)
            if m:
                return self._json(200, diff(m.group(1), q))
            m = re.match(r"^/api/runs/([\w]+)/tasks$", path)
            if m:
                return self._json(200, task_tree(m.group(1)))
            m = re.match(r"^/api/runs/([\w]+)/lifecycle$", path)
            if m:
                return self._json(200, {"items": lifecycle(m.group(1))})
            return self._json(404, {"error": "not_found"})
        except LookupError as e:
            return self._json(404, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": repr(e)})

    def do_POST(self):
        p = urllib.parse.urlparse(self.path)
        path = p.path
        body = self._body()
        if body is None:
            return self._json(400, {"error": "invalid_json"})
        try:
            if path == "/api/conventions":
                return self._json(200, conventions())
            if path == "/api/overview":
                return self._json(200, overview())
            if path == "/api/runs":
                spec = body.get("spec") or ""
                text = body.get("spec_text")
                name = body.get("name") or spec
                if text:
                    rid = ORCH.create_run(name or "pasted-spec", text,
                                          float(body.get("budget") or 2.0))
                else:
                    path_ = os.path.join(SPECS, spec + ".md")
                    if not os.path.isfile(path_):
                        return self._json(422, {"error": f"规格不存在:{spec}"})
                    rid = ORCH.create_run(spec, open(path_, encoding="utf-8").read(),
                                          float(body.get("budget") or 2.0))
                return self._json(201, {"id": rid})
            if path == "/api/settings":
                return self._json(200, settings_save(body))
            m = re.match(r"^/api/runs/([\w]+)/pause$", path)
            if m:
                ORCH.pause(m.group(1), detail=body.get("detail") or "用户主动暂停")
                return self._json(200, {"ok": True})
            m = re.match(r"^/api/runs/([\w]+)/resume$", path)
            if m:
                ORCH.resume(m.group(1))
                return self._json(200, {"ok": True})
            m = re.match(r"^/api/runs/([\w]+)/cancel$", path)
            if m:
                ORCH.cancel(m.group(1))
                return self._json(200, {"ok": True})
            m = re.match(r"^/api/runs/([\w]+)/stages/(\d+)/review$", path)
            if m:
                ORCH.review(m.group(1), int(m.group(2)),
                            body.get("decision") or "approve",
                            body.get("note") or "", body.get("reviewer") or "me")
                return self._json(200, {"ok": True})
            return self._json(404, {"error": "not_found"})
        except LookupError as e:
            return self._json(409, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": repr(e)})

    def _static(self, rel):
        safe = os.path.realpath(os.path.join(UI, rel.lstrip("/")))
        if not safe.startswith(os.path.realpath(UI) + os.sep) and safe != os.path.realpath(UI):
            return self._json(404, {"error": "not_found"})
        if not os.path.isfile(safe):
            return self._json(404, {"error": "not_found"})
        ctype = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8",
                 "css": "text/css; charset=utf-8", "svg": "image/svg+xml"}.get(
                     safe.rsplit(".", 1)[-1], "application/octet-stream")
        with open(safe, "rb") as f:
            self._send(200, f.read(), ctype)


# -- 数据整形 -----------------------------------------------------------
def list_specs():
    out = []
    if os.path.isdir(SPECS):
        for n in sorted(os.listdir(SPECS)):
            if n.endswith(".md"):
                out.append({"name": n[:-3], "path": os.path.join(SPECS, n)})
    return out


def summary(r):
    return {
        "id": r["id"], "spec": r["spec_name"], "status": r["status"],
        "current_stage": r["current_stage"], "engine": r["engine"],
        "spent_usd": round(r["spent_usd"], 4), "budget_usd": r["budget_usd"],
        "created_at": r["created_at"], "updated_at": r["updated_at"],
        "escalations": r["escalations"], "paused": r["paused"],
        "pause_reason": r["pause_reason"],
    }


def run_detail(run_id):
    r = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not r:
        raise LookupError("运行不存在")
    stages = db.all_("SELECT * FROM stages WHERE run_id=? ORDER BY seq", (run_id,))
    for s in stages:
        s["label"] = STAGE_LABEL.get(s["kind"], s["kind"])
        s["attempts"] = db.all_(
            "SELECT * FROM attempts WHERE stage_id=? ORDER BY n", (s["id"],))
        s["review"] = db.one(
            "SELECT * FROM reviews WHERE stage_id=? ORDER BY created_at DESC LIMIT 1",
            (s["id"],))
        s["cases"] = cases_for(run_id, s)
    events = db.all_("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))
    return {"run": summary(r) | {"error": r["error"], "spec_text": r["spec_text"],
                                 "paused": r["paused"], "pause_reason": r["pause_reason"]},
            "brief": brief(r["spec_text"], r),
            "stages": stages, "events": events,
            "tasks": task_tree(run_id)["items"],
            "lifecycle": lifecycle(run_id),
            "agents": agent_stats(run_id, stages)}


def artifact(run_id, q):
    stage = (q.get("stage") or [""])[0]
    n = int((q.get("attempt") or ["0"])[0])
    rows = db.all_("SELECT path,content,attempt_n FROM artifacts WHERE run_id=? "
                   "AND stage_kind=? ORDER BY attempt_n DESC, id", (run_id, stage))
    if not rows:
        return {"items": []}   # 验证阶段本来就没有产物,不该当成错误
    cur = [x for x in rows if x["attempt_n"] == n] or rows
    return {"items": cur}


def diff(run_id, q):
    """把同一阶段相邻两次尝试的产物做成并排对比 + 统一 diff。"""
    import difflib
    stage = (q.get("stage") or ["contract"])[0]
    rows = db.all_("SELECT attempt_n,path,content FROM artifacts WHERE run_id=? "
                   "AND stage_kind=? ORDER BY attempt_n", (run_id, stage))
    attempts = sorted({x["attempt_n"] for x in rows})
    if not attempts:
        return {"stage": stage, "attempts": [], "old": None, "new": "",
                "unified": "", "old_n": None, "new_n": None}
    if len(attempts) < 2:
        # 第一轮也要能看到产物本身,否则审核页是一片空白
        only = "\n".join(x["content"] for x in rows if x["attempt_n"] == attempts[-1])
        return {"stage": stage, "attempts": attempts, "old": None, "new": only,
                "unified": "", "old_n": None, "new_n": attempts[-1]}
    a, b = attempts[-2], attempts[-1]
    pa = "\n".join(x["content"] for x in rows if x["attempt_n"] == a)
    pb = "\n".join(x["content"] for x in rows if x["attempt_n"] == b)
    ud = "\n".join(difflib.unified_diff(pa.splitlines(), pb.splitlines(),
                                        fromfile=f"attempt {a}", tofile=f"attempt {b}",
                                        lineterm="", n=3))
    return {"stage": stage, "attempts": attempts, "old": pa, "new": pb, "unified": ud,
            "old_n": a, "new_n": b}


REASON_KEYS = ["user_paused", "network", "rate_limit", "crash",
               "timeout", "budget", "fatal", "done"]


def _mask(k):
    if not k:
        return ""
    return (k[:6] + "…" + k[-4:]) if len(k) > 12 else "已设置"


def settings_view():
    """只回掩码:明文 key 永远不出服务端。"""
    key = db.setting_get("deepseek_api_key") or os.environ.get("DEEPSEEK_API_KEY") or ""
    return {
        "engine": os.environ.get("PLATFORM_ENGINE", "mock"),
        "has_key": bool(key),
        "key_hint": _mask(key),
        "from_env": not bool(db.setting_get("deepseek_api_key")),
        "models": {
            "contract": db.setting_get("model_contract") or os.environ.get(
                "DEEPSEEK_MODEL_CONTRACT", "deepseek-flash"),
            "tests": db.setting_get("model_tests") or os.environ.get(
                "DEEPSEEK_MODEL_TESTS", "deepseek-flash"),
            "impl": db.setting_get("model_impl") or "deepseek-v4-pro",
        },
        "choices": ["deepseek-flash", "deepseek-v4-pro"],
    }


def settings_save(body):
    key = (body.get("api_key") or "").strip()
    if key:
        db.setting_set("deepseek_api_key", key)
    for k in ("contract", "tests", "impl"):
        v = (body.get("model_" + k) or "").strip()
        if v:
            db.setting_set("model_" + k, v)
    return {"ok": True, **settings_view()}


def conventions():
    """通用约定:每份规格都用同一份,是"基础要求"的固定部分。"""
    p = os.path.join(HERE, "..", "given", "CONVENTIONS.md")
    try:
        text = open(p, encoding="utf-8").read()
    except OSError:
        return {"text": "", "sections": []}
    sections = [ln[3:].strip() for ln in text.splitlines() if ln.startswith("## ")]
    return {"text": text, "sections": sections}


def planned_cases(ir_text):
    """从契约 IR 推导出"应该有哪些用例"。审核契约时给人看的。"""
    import json as _json
    try:
        ir = _json.loads(ir_text or "{}")
    except ValueError:
        return []
    out = []
    for ep in ir.get("endpoints", []):
        group = f"{ep.get('method')} {ep.get('path')}"
        for v in ep.get("validations", []) or []:
            e = v.get("error") or {}
            out.append({"group": group, "case": v.get("rule", ""),
                        "expect": f"{e.get('status', '')} {e.get('code', '')}".strip(),
                        "kind": "校验"})
        for r in ep.get("business_rules", []) or []:
            e = r.get("error") or {}
            out.append({"group": group, "case": r.get("desc", ""),
                        "expect": f"{e.get('status', '')} {e.get('code', '')}".strip(),
                        "kind": "业务冲突"})
        out.append({"group": group, "case": "成功路径", "kind": "正例",
                    "expect": str((ep.get("response") or {}).get("status", ""))})
    for t in ir.get("assumptions", []) or []:
        if not isinstance(t, dict):
            t = {"q": str(t), "a": ""}
        out.append({"group": "假设", "case": t.get("q", ""), "kind": "假设",
                    "expect": t.get("a", "")})
    return out


def actual_cases(tests_text):
    """从生成的测试文件里读出真实用例。"""
    out = []
    for m in re.finditer(r"def (test_\w+)\s*\(", tests_text or ""):
        name = m.group(1)
        out.append({"group": name, "case": name.replace("test_", "").replace("_", " "),
                    "kind": "用例", "expect": ""})
    return out


def cases_for(run_id, stage):
    kind = stage["kind"]
    if kind == "contract":
        row = db.one("SELECT content FROM artifacts WHERE run_id=? AND path='contract.json' "
                     "ORDER BY attempt_n DESC LIMIT 1", (run_id,))
        if not row:
            return {"kind": "planned", "items": []}
        return {"kind": "planned", "items": planned_cases(row["content"])}
    if kind == "tests":
        # 只取测试文件;同一个阶段也可能存了 contract.json,不能盲目取最新一行
        rows = db.all_("SELECT path,content FROM artifacts WHERE run_id=? AND "
                       "path LIKE '%tests/%.py' ORDER BY attempt_n DESC", (run_id,))
        if not rows:
            return {"kind": "actual", "items": []}
        latest = {}
        for r in rows:
            latest.setdefault(r["path"], r["content"])
        items = []
        for path, content in latest.items():
            for c in actual_cases(content):
                c["file"] = path.split("/")[-1]
                items.append(c)
        ir = db.one("SELECT content FROM artifacts WHERE run_id=? AND path='contract.json' "
                    "ORDER BY attempt_n DESC LIMIT 1", (run_id,))
        planned = planned_cases(ir["content"]) if ir else []
        blob = " ".join(x["group"] for x in items).lower()
        for pc in planned:
            tokens = [t for t in re.findall(r"[a-z]{4,}", (pc["case"] + " " + pc["expect"]).lower())
                      if t not in ("validation", "error", "string", "integer")]
            pc["covered"] = any(t in blob for t in tokens) if tokens else None
        return {"kind": "actual", "items": items, "planned": planned}
    return None


def brief(spec_text, run):
    """任务书与基础要求:规格本身解析出来的声明。"""
    endpoints, resources, roles = planner.parse_spec(spec_text or "")
    return {
        "roles": roles,
        "resources": resources,
        "endpoints": endpoints,
        "endpoint_count": len(endpoints),
        "budget_usd": run["budget_usd"],
        "engine": run["engine"],
    }


def overview():
    """全局视角:状态管理 agent 是编排层,它管的是下面所有任务 agent。"""
    runs = db.all_("SELECT * FROM runs ORDER BY created_at DESC LIMIT 60")
    run_by_id = {r["id"]: r for r in runs}

    agents, reasons = [], {k: 0 for k in REASON_KEYS}
    sm = {"observe": 0, "classify": 0, "decide": 0, "act": 0, "ms": 0,
          "last": None, "decision": None}
    lifecycle_all = []

    for r in runs:
        stages = db.all_("SELECT * FROM stages WHERE run_id=? ORDER BY seq", (r["id"],))
        for a in agent_stats(r["id"], stages):
            if a["kind"] == "statemgr":
                for k in ("observe", "classify", "decide", "act"):
                    sm[k] += a.get(k, 0)
                sm["ms"] += a.get("ms", 0)
                sm["decision"] = a.get("decision") or sm["decision"]
                sm["last"] = a.get("last") or sm["last"]
                continue
            st = next((x for x in stages if x["id"] == a["key"]), None)
            agents.append({
                "run_id": r["id"], "run_spec": r["spec_name"],
                "run_status": r["status"], "run_paused": r["paused"],
                "stage_seq": st["seq"] if st else None,
                "stage_kind": st["kind"] if st else None,
                "stage_label": a["label"],
                "status": st["status"] if st else "?",
                "model_calls": a["model_calls"], "tool_calls": a["tool_calls"],
                "ms": a["ms"], "events": a["events"],
                "tokens_in": a["tokens_in"], "tokens_out": a["tokens_out"],
                "cost_usd": a["cost_usd"],
            })
        for x in lifecycle(r["id"]):
            x["run_spec"] = r["spec_name"]
            lifecycle_all.append(x)

    for x in lifecycle_all:
        if x["kind"] in ("decide", "act") and x["reason"] in reasons:
            reasons[x["reason"]] += 1

    lifecycle_all.sort(key=lambda x: (x["ts"] or "", x["id"]), reverse=True)

    return {
        "statemgr": sm,
        "runs": [summary(r) for r in runs],
        "agents": agents,
        "lifecycle": lifecycle_all[:120],
        "reasons": reasons,
        "totals": {
            "runs": len(runs),
            "agents": len(agents),
            "running": sum(1 for a in agents if a["status"] == "running"),
            "awaiting": sum(1 for a in agents if a["status"] == "awaiting_review"),
            "paused": sum(1 for a in agents if a["status"] == "paused"
                          or a["run_paused"]),
            "failed": sum(1 for r in runs if r["status"] == "failed"),
        },
    }


def agent_stats(run_id, stages):
    """按 agent 汇总:调用次数、耗时、token、成本。

    状态管理 agent 不调模型,它的指标是观察/归因/决策的条数。
    """
    evs = db.all_("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))
    label = {s["id"]: STAGE_LABEL.get(s["kind"], s["kind"]) for s in stages}
    agg = {}

    def slot(key, lbl, kind):
        return agg.setdefault(key, {"key": key, "label": lbl, "kind": kind,
                                    "model_calls": 0, "tool_calls": 0, "ms": 0,
                                    "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
                                    "last": None, "events": 0})

    for e in evs:
        if not e["stage_id"] or e["stage_id"] not in label:
            continue
        a = slot(e["stage_id"], label[e["stage_id"]], "stage")
        a["events"] += 1
        a["ms"] += e["duration_ms"] or 0
        a["tokens_in"] += e["tokens_in"] or 0
        a["tokens_out"] += e["tokens_out"] or 0
        a["cost_usd"] += e["cost_usd"] or 0.0
        if e["type"] == "model":
            a["model_calls"] += 1
            a["last"] = e["title"]
        elif e["type"] == "tool":
            a["tool_calls"] += 1

    lcs = db.all_("SELECT * FROM lifecycle WHERE run_id=? ORDER BY id", (run_id,))
    sm = {"key": "statemgr", "label": "状态管理 agent", "kind": "statemgr",
          "observe": 0, "classify": 0, "decide": 0, "act": 0,
          "ms": 0, "last": None, "events": len(lcs), "reason": None,
          "decision": None, "by_reason": {}}
    for r in lcs:
        if r["kind"] in ("observe", "classify", "decide", "act"):
            sm[r["kind"]] += 1
        sm["ms"] += r["duration_ms"] or 0
        # 按"决策"计一次事件,避免观察/归因/决策/执行四步各算一次
        if r["reason"] and r["kind"] in ("decide", "act"):
            sm["by_reason"][r["reason"]] = sm["by_reason"].get(r["reason"], 0) + 1
            sm["reason"] = r["reason"]
        if r["decision"]:
            sm["decision"] = r["decision"]
        sm["last"] = r["rationale"] or r["detail"] or sm["last"]

    rows = [sm] + [agg[k] for k in agg]
    for a in rows:
        if a["kind"] == "stage":
            a["cost_usd"] = round(a["cost_usd"], 4)
    return rows


def task_tree(run_id):
    rows = db.all_("SELECT * FROM tasks WHERE run_id=? ORDER BY ordinal, code", (run_id,))
    by_parent = {}
    for r in rows:
        by_parent.setdefault(r["parent_id"], []).append(r)
    for r in rows:
        r["children"] = [x["code"] for x in by_parent.get(r["code"], [])]
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"items": rows, "counts": counts, "total": len(rows)}


def lifecycle(run_id):
    rows = db.all_("SELECT * FROM lifecycle WHERE run_id=? ORDER BY id", (run_id,))
    for r in rows:
        r["reason_label"] = {
            "user_paused": "用户暂停", "network": "网络异常", "rate_limit": "上游限流",
            "timeout": "执行超时", "crash": "进程崩溃", "budget": "预算耗尽",
            "fatal": "不可恢复", "done": "正常结束",
        }.get(r["reason"], r["reason"] or "")
        r["decision_label"] = {
            "resume_now": "立即重启", "resume_backoff": "退避后重启",
            "wait_for_user": "等用户继续", "give_up": "终止",
        }.get(r["decision"], r["decision"] or "")
    return rows


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("PLATFORM_PORT", "8077")))
    ap.add_argument("--db", default=None)
    ap.add_argument("--engine", default=os.environ.get("PLATFORM_ENGINE", "mock"))
    a = ap.parse_args()
    if a.db:
        db.DB_PATH = a.db
    db.init()
    global ORCH
    ORCH = Orchestrator(engine_kind=a.engine)
    n = ORCH.startup_reclaim()
    if n:
        print(f"启动时回收了 {n} 个未完成阶段", flush=True)
    start_worker(ORCH)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print(f"platform on http://127.0.0.1:{a.port}  engine={ORCH.engine.name}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

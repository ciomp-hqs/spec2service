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
    events = db.all_("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))
    return {"run": summary(r) | {"error": r["error"], "spec_text": r["spec_text"],
                                 "paused": r["paused"], "pause_reason": r["pause_reason"]},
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
        raise LookupError("没有产物")
    cur = [x for x in rows if x["attempt_n"] == n] or rows
    return {"items": cur}


def diff(run_id, q):
    """把同一阶段相邻两次尝试的产物做成并排对比 + 统一 diff。"""
    import difflib
    stage = (q.get("stage") or ["contract"])[0]
    rows = db.all_("SELECT attempt_n,path,content FROM artifacts WHERE run_id=? "
                   "AND stage_kind=? ORDER BY attempt_n", (run_id, stage))
    attempts = sorted({x["attempt_n"] for x in rows})
    if len(attempts) < 2:
        return {"stage": stage, "attempts": attempts, "old": None, "new": None,
                "unified": ""}
    a, b = attempts[-2], attempts[-1]
    pa = "\n".join(x["content"] for x in rows if x["attempt_n"] == a)
    pb = "\n".join(x["content"] for x in rows if x["attempt_n"] == b)
    ud = "\n".join(difflib.unified_diff(pa.splitlines(), pb.splitlines(),
                                        fromfile=f"attempt {a}", tofile=f"attempt {b}",
                                        lineterm="", n=3))
    return {"stage": stage, "attempts": attempts, "old": pa, "new": pb, "unified": ud,
            "old_n": a, "new_n": b}


def agent_stats(run_id, stages):
    """按 agent 汇总:调用次数、耗时、token、成本。

    状态管理 agent 不调模型,它的指标是观察/归因/决策的条数。
    """
    evs = db.all_("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))
    label = {s["id"]: s["label"] for s in stages}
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
        if r["reason"] and r["kind"] == "decide":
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

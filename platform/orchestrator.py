"""编排器:调度阶段、管理租约、执行重试与失败升级。"""
import hashlib
import json
import os
import threading
import time

import db
import planner
import statemanager as sm
from engine import make_engine
from tools import Tools, ToolError

#: 阶段定义。(kind, 是否需要人工审核)
STAGES = [("contract", True), ("tests", True), ("impl", False), ("verify", False)]
STAGE_LABEL = {"contract": "S1 契约", "tests": "S2 测试",
               "impl": "S3 实现", "verify": "S4 验证"}
SKELETON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "..", "service_template")
LEASE_SECONDS = 180
MAX_ATTEMPTS = 3
WALLCLOCK_SECONDS = 30 * 60

#: 失败升级链:实现层磨不动 → 改测试 → 改契约
ESCALATION = ["impl", "tests", "contract"]


class StageFailed(Exception):
    """引擎跑完但没交付。按失败处理:重试,或在同一失败集下升级。"""


class Orchestrator:
    def __init__(self, workspace_root=None, engine_kind=None):
        self.root = os.path.realpath(
            workspace_root or os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs"))
        os.makedirs(self.root, exist_ok=True)
        self.engine = make_engine(engine_kind or os.environ.get("PLATFORM_ENGINE", "mock"))
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # -- 创建 -----------------------------------------------------------
    def create_run(self, spec_name, spec_text, budget=2.0):
        rid = db.new_id("run")
        ts = db.now()
        ws = os.path.join(self.root, rid)
        svc = os.path.join(ws, "service")
        os.makedirs(svc, exist_ok=True)
        self._seed_workspace(ws, svc)
        with db.conn() as c:
            c.execute("INSERT INTO runs(id,created_at,updated_at,spec_name,spec_text,"
                      "status,current_stage,budget_usd,spent_usd,engine) "
                      "VALUES(?,?,?,?,?,'queued',NULL,?,0,?)",
                      (rid, ts, ts, spec_name, spec_text, budget, self.engine.name))
            for seq, (kind, _review) in enumerate(STAGES, start=1):
                c.execute("INSERT INTO stages(id,run_id,kind,seq,status,attempt_count,updated_at)"
                          " VALUES(?,?,?,?,'pending',0,?)",
                          (db.new_id("stg"), rid, kind, seq, ts))
            db.emit(c, rid, "run", "运行已创建",
                    {"spec": spec_name, "engine": self.engine.name, "budget_usd": budget})
        self._build_tasks(rid, spec_text)
        return rid

    def _seed_workspace(self, ws, svc):
        """预置只读骨架与规格,让模型只需要写 app/ 与 tests/。"""
        import shutil
        skel = os.path.realpath(SKELETON_PATH)
        for name in ("runtime", "start.sh", "RUNTIME.md"):
            src = os.path.join(skel, name)
            dst = os.path.join(svc, name)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            elif os.path.isfile(src):
                shutil.copy2(src, dst)
        os.makedirs(os.path.join(svc, "app"), exist_ok=True)
        os.makedirs(os.path.join(svc, "tests"), exist_ok=True)
        conv = os.path.join(skel, "..", "given", "CONVENTIONS.md")
        if os.path.isfile(conv):
            shutil.copy2(conv, os.path.join(ws, "CONVENTIONS.md"))

    def _build_tasks(self, run_id, spec_text):
        """读规格时生成任务树,落库。它是续跑的单位。"""
        nodes, meta = planner.build_tree(spec_text)
        ts = db.now()
        with db.conn() as c:
            for n in nodes:
                c.execute("INSERT INTO tasks(id,run_id,parent_id,code,ordinal,title,kind,"
                          "ref,status,updated_at) VALUES(?,?,?,?,?,?,?,?,'pending',?)",
                          (db.new_id("tsk"), run_id, n["parent"], n["code"],
                           n["ordinal"], n["title"], n["kind"], n["ref"], ts))
            db.emit(c, run_id, "plan", f"生成任务树:{len(nodes)} 个节点",
                    "根 a 是通用层;" + "、".join(
                        n["code"] for n in nodes if n["parent"] is None)[:160])
            db.emit(c, run_id, "plan", "任务树已落盘",
                    "长程任务被打断后,从这里知道停在哪个节点,不必从头再来")
        return nodes, meta

    # -- 暂停 / 恢复 -----------------------------------------------------
    def pause(self, run_id, reason="user_paused", detail="用户主动暂停"):
        ts = db.now()
        with db.conn() as c:
            c.execute("UPDATE runs SET paused=1, pause_reason=?, updated_at=? WHERE id=?",
                      (detail, ts, run_id))
            db.emit(c, run_id, "lifecycle", "用户暂停运行", detail)
        sm.log(run_id, "user", "act", reason=reason, detail=detail,
               decision="wait_for_user", rationale="用户的决定,不自动重启")

    def resume(self, run_id):
        ts = db.now()
        row = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not row:
            raise LookupError("运行不存在")
        with db.conn() as c:
            c.execute("UPDATE runs SET paused=0, pause_reason=NULL, status=CASE "
                      "WHEN status='quiet' THEN 'running' ELSE status END, updated_at=? "
                      "WHERE id=?", (ts, run_id))
            db.emit(c, run_id, "lifecycle", "用户点了继续", "从任务树断点处续跑")
        sm.log(run_id, "user", "act", reason="done", detail="用户恢复运行",
               decision="resume_now", rationale="用户明确要求继续")

    # -- 取消 -----------------------------------------------------------
    def cancel(self, run_id):
        with db.conn() as c:
            c.execute("UPDATE runs SET cancel_requested=1, updated_at=? WHERE id=?",
                      (db.now(), run_id))
            db.emit(c, run_id, "run", "收到取消请求", "当前阶段会在下一次工具调用边界停下")

    # -- 审核 -----------------------------------------------------------
    def review(self, run_id, seq, decision, note, reviewer="me"):
        if decision not in ("approve", "reject"):
            raise ValueError("decision 只能是 approve 或 reject")
        with db.conn() as c:
            st = c.execute("SELECT * FROM stages WHERE run_id=? AND seq=?",
                           (run_id, seq)).fetchone()
            if not st:
                raise LookupError("阶段不存在")
            rv = c.execute("SELECT * FROM reviews WHERE stage_id=? AND status='pending'"
                           " ORDER BY created_at DESC LIMIT 1", (st["id"],)).fetchone()
            if not rv:
                raise LookupError("这个阶段没有待处理的审核")
            ts = db.now()
            c.execute("UPDATE reviews SET status=?, reviewer=?, note=?, decided_at=? WHERE id=?",
                      ("approved" if decision == "approve" else "rejected",
                       reviewer, note, ts, rv["id"]))
            if decision == "approve":
                c.execute("UPDATE stages SET status='done', updated_at=? WHERE id=?",
                          (ts, st["id"]))
                db.emit(c, run_id, "review", f"{STAGE_LABEL[st['kind']]} 已批准",
                        note or "无意见", stage_id=st["id"])
                self._finish_tasks(c, st, ts)
                self._advance(c, run_id, st["seq"])
            else:
                c.execute("UPDATE stages SET status='pending', updated_at=? WHERE id=?",
                          (ts, st["id"]))
                c.execute("UPDATE runs SET status='running', updated_at=? WHERE id=?",
                          (ts, run_id))
                db.emit(c, run_id, "review", f"{STAGE_LABEL[st['kind']]} 已打回",
                        note or "无意见", stage_id=st["id"])

    # -- 内部 -----------------------------------------------------------
    def _advance(self, c, run_id, seq):
        nxt = c.execute("SELECT * FROM stages WHERE run_id=? AND seq>? ORDER BY seq LIMIT 1",
                        (run_id, seq)).fetchone()
        if nxt:
            c.execute("UPDATE stages SET status='pending', updated_at=? WHERE id=?",
                      (db.now(), nxt["id"]))
            c.execute("UPDATE runs SET status='running', updated_at=? WHERE id=?",
                      (db.now(), run_id))
        else:
            c.execute("UPDATE runs SET status='succeeded', updated_at=?, current_stage=NULL"
                      " WHERE id=?", (db.now(), run_id))
            db.emit(c, run_id, "run", "运行成功", "所有阶段通过")
            sm.observe_run_complete(run_id, self)

    def startup_reclaim(self):
        """启动时由状态管理 agent 接管:观察、归因、决策,全部落进 lifecycle。"""
        n_running, n_paused = sm.observe_startup(self)
        self._startup_counts = (n_running, n_paused)
        return n_running

        """启动时立刻回收上一个进程留下的 running 阶段。

        单 worker 部署里,进程刚起来时任何 ``running`` 必然是死状态——不必等租约
        过期。**尝试次数不回退**,崩溃也消耗一次预算,防止崩溃循环把预算烧穿。
        """
        ts = db.now()
        with db.conn() as c:
            rows = c.execute("SELECT * FROM stages WHERE status='running'").fetchall()
            for st in rows:
                c.execute("UPDATE attempts SET status='aborted', ended_at=?, summary=? "
                          "WHERE stage_id=? AND status='running'",
                          (ts, "进程重启,上一轮被中断", st["id"]))
                c.execute("UPDATE stages SET status='pending', lease_owner=NULL, "
                          "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
                db.emit(c, st["run_id"], "stage",
                        f"{STAGE_LABEL[st['kind']]} 检测到未完成的尝试,回收重排",
                        "进程重启前留下的 running 状态", stage_id=st["id"])
            if rows:
                c.execute("UPDATE runs SET status='running', updated_at=? WHERE id IN "
                          "(SELECT DISTINCT run_id FROM stages WHERE status='pending')", (ts,))
        return len(rows)

    def _reclaim(self):
        """回收超期租约:崩溃也消耗一次尝试,防止崩溃循环烧穿预算。"""
        ts = db.now()
        with db.conn() as c:
            rows = c.execute("SELECT * FROM stages WHERE status='running' "
                             "AND lease_expires_at IS NOT NULL AND lease_expires_at < ?",
                             (ts,)).fetchall()
            for st in rows:
                c.execute("UPDATE attempts SET status='aborted', ended_at=? "
                          "WHERE stage_id=? AND status='running'", (ts, st["id"]))
                c.execute("UPDATE stages SET status='pending', lease_owner=NULL, "
                          "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
                db.emit(c, st["run_id"], "stage",
                        f"{STAGE_LABEL[st['kind']]} 租约超期,回收重排",
                        "上次尝试标记为 aborted", stage_id=st["id"])

    def _claim(self):
        with db.conn() as c:
            row = c.execute(
                "SELECT s.*, r.spec_name, r.spec_text, r.budget_usd, r.spent_usd, "
                "r.cancel_requested, r.fail_digest, r.status AS run_status "
                "FROM stages s JOIN runs r ON r.id=s.run_id "
                "WHERE s.status='pending' AND r.status IN ('queued','running') "
                "AND r.cancel_requested=0 AND r.paused=0 "
                "AND r.spent_usd < r.budget_usd "
                "ORDER BY r.created_at, s.seq LIMIT 1").fetchone()
            if not row:
                return None
            ts = db.now()
            c.execute("UPDATE stages SET status='running', lease_owner=?, lease_expires_at=?, "
                      "attempt_count=attempt_count+1, updated_at=? WHERE id=?",
                      (f"pid{os.getpid()}", _plus(LEASE_SECONDS), ts, row["id"]))
            c.execute("UPDATE runs SET status='running', current_stage=?, updated_at=? "
                      "WHERE id=?", (row["kind"], ts, row["id"]))
            n = row["attempt_count"] + 1
            aid = db.new_id("att")
            c.execute("INSERT INTO attempts(id,run_id,stage_id,n,status,started_at) "
                      "VALUES(?,?,?,?,'running',?)", (aid, row["run_id"], row["id"], n, ts))
            codes = planner.nodes_for_stage(
                [{"code": t["code"], "kind": t["kind"], "parent": t["parent_id"]}
                 for t in c.execute("SELECT code,kind,parent_id FROM tasks WHERE run_id=?",
                                    (row["run_id"],)).fetchall()],
                row["kind"])
            if codes:
                q = ",".join("?" * len(codes))
                c.execute(f"UPDATE tasks SET status='running', updated_at=? WHERE run_id=? "
                          f"AND code IN ({q})", [ts, row["run_id"]] + codes)
            db.emit(c, row["run_id"], "stage",
                    f"{STAGE_LABEL[row['kind']]} 开始(第 {n} 次尝试)", None,
                    stage_id=row["id"], attempt_id=aid)
        d = dict(row)
        d["attempt_id"] = aid
        d["attempt_n"] = n
        return d

    def tick(self):
        self._reclaim()
        st = self._claim()
        if not st:
            return False
        try:
            if st["kind"] == "verify":
                self._verify(st)
            else:
                self._generate(st)
        except Exception as e:  # noqa: BLE001
            self._handle_error(st, e)
        return True

    def _handle_error(self, st, exc):
        reason, detail, decision, rationale = sm.on_stage_error(self, st, exc)
        ts = db.now()
        with db.conn() as c:
            c.execute("UPDATE attempts SET status='failed', ended_at=?, summary=? WHERE id=?",
                      (ts, f"[{reason}] {detail}"[:500], st["attempt_id"]))
            if decision == "give_up":
                c.execute("UPDATE stages SET status='failed', lease_owner=NULL, "
                          "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
                c.execute("UPDATE runs SET status='failed', error=?, updated_at=? WHERE id=?",
                          (f"[{reason}] {detail}", ts, st["run_id"]))
                db.emit(c, st["run_id"], "run", f"运行终止 · {sm.REASONS[reason]}", rationale,
                        stage_id=st["id"])
            elif decision == "wait_for_user":
                c.execute("UPDATE stages SET status='pending', lease_owner=NULL, "
                          "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
                c.execute("UPDATE runs SET status='running', paused=1, pause_reason=?, "
                          "updated_at=? WHERE id=?", (detail, ts, st["run_id"]))
                db.emit(c, st["run_id"], "lifecycle", "已暂停,等待用户继续", rationale,
                        stage_id=st["id"])
            else:
                c.execute("UPDATE stages SET status='pending', lease_owner=NULL, "
                          "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
                db.emit(c, st["run_id"], "lifecycle",
                        f"自动恢复 · {sm.REASONS[reason]}",
                        f"{rationale}({detail[:120]})", stage_id=st["id"])
            # 任务树:把在途节点标成 paused,便于断点续跑
            c.execute("UPDATE tasks SET status='paused', note=?, updated_at=? "
                      "WHERE run_id=? AND status='running'",
                      (f"{sm.REASONS[reason]}: {detail[:120]}", ts, st["run_id"]))

    def _fail_attempt(self, st, msg):
        ts = db.now()
        with db.conn() as c:
            c.execute("UPDATE attempts SET status='failed', ended_at=?, summary=? WHERE id=?",
                      (ts, msg, st["attempt_id"]))
            c.execute("UPDATE stages SET status='pending', lease_owner=NULL, "
                      "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
            db.emit(c, st["run_id"], "stage",
                    f"{STAGE_LABEL[st['kind']]} 失败", msg,
                    stage_id=st["id"], attempt_id=st["attempt_id"])
            if st["attempt_count"] >= MAX_ATTEMPTS:
                c.execute("UPDATE runs SET status='failed', error=?, updated_at=? WHERE id=?",
                          (msg, ts, st["run_id"]))
                db.emit(c, st["run_id"], "run", "运行失败",
                        f"超过每阶段 {MAX_ATTEMPTS} 次尝试上限")

    def _workspace(self, run_id):
        return os.path.join(self.root, run_id)

    def _emit_for(self, run_id, stage_id, attempt_id):
        def _e(kind, title, detail=None, *, duration_ms=None, tokens_in=None,
               tokens_out=None, cost_usd=None):
            with db.conn() as c:
                db.emit(c, run_id, kind, title, detail, stage_id=stage_id,
                        attempt_id=attempt_id, duration_ms=duration_ms,
                        tokens_in=tokens_in, tokens_out=tokens_out, cost_usd=cost_usd)
        return _e

    def _generate(self, st):
        ws = self._workspace(st["run_id"])
        emit = self._emit_for(st["run_id"], st["id"], st["attempt_id"])
        tools = Tools(ws, emit)
        note = self._last_rejection(st["run_id"], st["id"])
        if note:
            emit("stage", "把审核意见带入本轮上下文", note)
        fb = db.one("SELECT feedback FROM runs WHERE id=?", (st["run_id"],)) or {}
        ctx = {"stage_kind": st["kind"], "workspace": ws, "tools": tools,
               "emit": emit, "spec_name": st["spec_name"], "spec_text": st["spec_text"],
               "review_note": note, "feedback": fb.get("feedback") or ""}
        result = self.engine.run_stage(ctx)
        if not result.ok:
            raise StageFailed(result.summary or "阶段未交付")
        ts = db.now()
        with db.conn() as c:
            c.execute("UPDATE attempts SET status='succeeded', ended_at=?, tokens_in=?, "
                      "tokens_out=?, cost_usd=?, summary=? WHERE id=?",
                      (ts, result.tokens_in, result.tokens_out, result.cost,
                       result.summary, st["attempt_id"]))
            c.execute("UPDATE runs SET spent_usd=spent_usd+?, updated_at=? WHERE id=?",
                      (result.cost, ts, st["run_id"]))
            if ctx.get("feedback"):
                c.execute("UPDATE runs SET feedback=NULL WHERE id=?", (st["run_id"],))
            self._save_artifacts(c, st, result)
            review_required = dict(STAGES).get(st["kind"], False)
            if review_required:
                c.execute("UPDATE stages SET status='awaiting_review', lease_owner=NULL, "
                          "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
                c.execute("INSERT INTO reviews(id,run_id,stage_id,attempt_n,status,created_at) "
                          "VALUES(?,?,?,?,'pending',?)",
                          (db.new_id("rev"), st["run_id"], st["id"], st["attempt_n"], ts))
                c.execute("UPDATE runs SET status='awaiting_review', updated_at=? WHERE id=?",
                          (ts, st["run_id"]))
                db.emit(c, st["run_id"], "review",
                        f"{STAGE_LABEL[st['kind']]} 等待人工审核", result.summary,
                        stage_id=st["id"], attempt_id=st["attempt_id"])
            else:
                c.execute("UPDATE stages SET status='done', lease_owner=NULL, "
                          "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
                self._finish_tasks(c, st, ts)
                self._advance(c, st["run_id"], st["seq"])

    def _finish_tasks(self, c, st, ts):
        rows = c.execute("SELECT code,kind,parent_id FROM tasks WHERE run_id=?",
                         (st["run_id"],)).fetchall()
        codes = planner.nodes_for_stage(
            [{"code": r["code"], "kind": r["kind"], "parent": r["parent_id"]}
             for r in rows], st["kind"])
        if codes:
            q = ",".join("?" * len(codes))
            c.execute(f"UPDATE tasks SET status='done', updated_at=? WHERE run_id=? "
                      f"AND code IN ({q})", [ts, st["run_id"]] + codes)
        self._rollup_tasks(c, st["run_id"], ts)

    def _rollup_tasks(self, c, run_id, ts):
        """子节点全完成 → 父节点完成。自底向上,跑两轮足够(树最多三层)。"""
        for _ in range(4):
            changed = 0
            parents = c.execute(
                "SELECT DISTINCT parent_id FROM tasks WHERE run_id=? AND parent_id IS NOT NULL",
                (run_id,)).fetchall()
            for (pid,) in [(p[0],) for p in parents]:
                kids = c.execute("SELECT status FROM tasks WHERE run_id=? AND parent_id=?",
                                 (run_id, pid)).fetchall()
                if kids and all(k[0] in ("done", "skipped") for k in kids):
                    cur = c.execute("SELECT status FROM tasks WHERE run_id=? AND code=?",
                                    (run_id, pid)).fetchone()
                    if cur and cur[0] != "done":
                        c.execute("UPDATE tasks SET status='done', updated_at=? "
                                  "WHERE run_id=? AND code=?", (ts, run_id, pid))
                        changed += 1
            if not changed:
                break

    def _save_artifacts(self, c, st, result):
        import hashlib
        for path, content in result.artifacts.items():
            sha = hashlib.sha256(content.encode()).hexdigest()[:16]
            c.execute("INSERT INTO artifacts(id,run_id,stage_kind,attempt_n,path,sha256,"
                      "content,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (db.new_id("art"), st["run_id"], st["kind"], st["attempt_n"],
                       path, sha, content, db.now()))

    def _last_rejection(self, run_id, stage_id):
        r = db.one("SELECT note FROM reviews WHERE stage_id=? AND status='rejected' "
                   "ORDER BY decided_at DESC LIMIT 1", (stage_id,))
        return (r or {}).get("note")

    # -- S4:确定性验证 ---------------------------------------------------
    def _verify(self, st):
        ws = self._workspace(st["run_id"])
        emit = self._emit_for(st["run_id"], st["id"], st["attempt_id"])
        tools = Tools(ws, emit)
        svc = None
        try:
            svc = tools.start_service("service")
            res = tools.run_tests("service", "tests",
                                  env_extra={"BASE_URL": f"http://127.0.0.1:{svc['port']}"})
        finally:
            if svc:
                try:
                    svc["proc"].terminate()
                except Exception:
                    pass

        digest = _digest(res["summary"])
        ts = db.now()
        with db.conn() as c:
            if res["passed"]:
                c.execute("UPDATE attempts SET status='succeeded', ended_at=?, "
                          "failure_digest=?, summary=? WHERE id=?",
                          (ts, None, "全部用例通过", st["attempt_id"]))
                c.execute("UPDATE stages SET status='done', lease_owner=NULL, "
                          "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
                db.emit(c, st["run_id"], "verify", "验证通过",
                        res["summary"], stage_id=st["id"], attempt_id=st["attempt_id"],
                        duration_ms=res["duration_ms"])
                self._finish_tasks(c, st, ts)
                self._advance(c, st["run_id"], st["seq"])
                return

            st["last_failure"] = res["summary"]
            if st["attempt_count"] >= MAX_ATTEMPTS and (run := db.one(
                    "SELECT fail_digest FROM runs WHERE id=?", (st["run_id"],))):
                digest = run["fail_digest"] or digest
            c.execute("UPDATE attempts SET status='failed', ended_at=?, failure_digest=?, "
                      "summary=? WHERE id=?", (ts, digest, res["summary"], st["attempt_id"]))
            c.execute("UPDATE stages SET status='pending', lease_owner=NULL, "
                      "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, st["id"]))
            db.emit(c, st["run_id"], "verify", "验证失败", res["summary"],
                    stage_id=st["id"], attempt_id=st["attempt_id"],
                    duration_ms=res["duration_ms"])
            self._escalate(c, st, digest)

    def _escalate(self, c, st, digest):
        run = c.execute("SELECT * FROM runs WHERE id=?", (st["run_id"],)).fetchone()
        same = run["fail_digest"] == digest
        if not same:
            c.execute("UPDATE runs SET fail_digest=?, updated_at=? WHERE id=?",
                      (digest, db.now(), st["run_id"]))
            c.execute("UPDATE stages SET status='pending', updated_at=? WHERE kind='impl' "
                      "AND run_id=?", (db.now(), st["run_id"]))
            db.emit(c, st["run_id"], "stage", "回灌到 S3 实现层",
                    "失败用例集合有变化,说明在前进")
            return
        level = run["escalations"] + 1
        if level >= len(ESCALATION):
            c.execute("UPDATE runs SET status='failed', error=?, escalations=?, "
                      "updated_at=? WHERE id=?",
                      ("升级到契约层后仍未通过", level, db.now(), st["run_id"]))
            db.emit(c, st["run_id"], "run", "运行失败",
                    "失败集连续两轮不变,已升级到最上游")
            return
        target = ESCALATION[level]
        trow = c.execute("SELECT seq FROM stages WHERE run_id=? AND kind=?",
                         (st["run_id"], target)).fetchone()
        tseq = trow["seq"] if trow else 1
        c.execute("UPDATE runs SET escalations=?, feedback=?, updated_at=? WHERE id=?",
                  (level, (st.get("last_failure") or "")[:4000], db.now(), st["run_id"]))
        # 只重置目标阶段和它下游;上游已完成的不动
        c.execute("UPDATE stages SET status='pending', updated_at=? WHERE run_id=? AND seq>=?",
                  (db.now(), st["run_id"], tseq))
        db.emit(c, st["run_id"], "stage",
                f"失败集连续两轮不变 → 升级到 {STAGE_LABEL[target]}",
                "实现层改不动,判定问题在上游")


def _plus(seconds):
    import datetime
    return (datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _digest(text):
    """失败集摘要:只看**哪几条用例挂了**,不看通过/失败的计数。

    之前把 "1 failed, 80 passed" 也算进去了,于是每轮计数一变摘要就变,
    升级链把原地打转误判成"在前进",实现在两层之间来回磨。
    """
    nodeids = sorted({ln.strip().split(" ", 1)[1] if " " in ln.strip() else ln.strip()
                      for ln in (text or "").splitlines()
                      if ln.strip().startswith("FAILED ")})
    if not nodeids:
        nodeids = sorted({ln.strip() for ln in (text or "").splitlines()
                          if ln.strip().startswith(("E   ", "assert"))})
    return hashlib.sha256("|".join(nodeids).encode()).hexdigest()[:16]

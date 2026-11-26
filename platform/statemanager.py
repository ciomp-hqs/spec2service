"""状态管理 agent。

它不是业务 agent,职责只有三件:

1. **观察**:系统启动时扫一遍持久化状态,找出没跑完的阶段;
2. **归因**:判断它们为什么停下——用户主动暂停、网络异常、限流、进程崩溃、超时、预算耗尽;
3. **决策**:该不该自动重启,按什么退避重启,还是等用户点继续。

每次判断都写一条 ``lifecycle`` 记录,**理由和依据都落盘**。这样"这个子 agent 为什么停"
不是靠猜,而是有一条可读的日志链。用户主动暂停是一种有意的状态,不是故障——所以它
必须能被区分出来,否则系统会把用户的决定当成崩溃去自动重启。
"""
import errno
import socket
import subprocess
import time
import urllib.error

import db

#: 停机原因。前三种可自动恢复,后三种需要人。
REASONS = {
    "user_paused": "用户主动暂停",
    "network": "网络异常",
    "rate_limit": "上游限流",
    "timeout": "执行超时",
    "crash": "进程崩溃",
    "budget": "预算耗尽",
    "fatal": "不可恢复错误",
    "done": "正常结束",
}

#: 只读观察,不需要人介入的原因
AUTO = {"network", "rate_limit", "crash", "timeout"}


def classify(exc=None, *, reason=None, detail=None):
    """把异常/信号翻译成停机原因。规则都是显式的,不靠模型判断。"""
    if reason:
        return reason, detail or ""

    if exc is None:
        return "fatal", "未知原因"

    # 预算与超时:平台自己抛的标记
    if type(exc).__name__ == "StageFailed":
        return "timeout", f"未在步数预算内交付:{exc}"

    if isinstance(exc, BudgetExceeded):
        return "budget", str(exc)
    if isinstance(exc, subprocess.TimeoutExpired):
        return "timeout", f"子进程超过 {exc.timeout} 秒未返回"

    # 限流
    text = str(exc)
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
        return "rate_limit", "HTTP 429"
    if "429" in text and ("rate" in text.lower() or "limit" in text.lower()):
        return "rate_limit", text[:200]

    # 网络:连接拒绝、超时、DNS、连接被重置
    if isinstance(exc, (ConnectionError, socket.timeout, socket.gaierror,
                        urllib.error.URLError, TimeoutError)):
        return "network", f"{type(exc).__name__}: {exc}"
    if isinstance(exc, OSError) and exc.errno in (
            errno.ECONNREFUSED, errno.ECONNRESET, errno.ETIMEDOUT,
            errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EPIPE):
        return "network", f"{errno.errorcode.get(exc.errno, exc.errno)}: {exc}"

    # 中断
    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
        return "crash", "进程被中断或退出"
    if isinstance(exc, MemoryError):
        return "fatal", "内存不足"

    return "fatal", f"{type(exc).__name__}: {exc}"[:300]


class BudgetExceeded(Exception):
    pass


def decide(reason, *, attempts, max_attempts, paused=False, budget_left=0.0,
           backoff_step=0):
    """返回 (decision, rationale)。decision 取值见模块文档。"""
    if reason == "user_paused" or paused:
        return "wait_for_user", "用户主动暂停是有意为之,不自动重启,等用户点继续"

    if reason == "budget":
        return "give_up", f"预算已耗尽(剩余 {budget_left:.3f} USD),继续只会超支"

    if reason == "fatal":
        return "give_up", "不可恢复错误,同一输入重试不会改变结果"

    if attempts >= max_attempts:
        return "give_up", f"已尝试 {attempts} 次,达到每阶段上限 {max_attempts}"

    if reason == "network":
        wait = min(2 ** backoff_step, 30)
        return "resume_backoff", f"网络异常是瞬时的,退避 {wait} 秒后自动重启"
    if reason == "rate_limit":
        wait = min(5 * (backoff_step + 1), 60)
        return "resume_backoff", f"上游限流,退避 {wait} 秒后自动重启"
    if reason == "crash":
        return "resume_now", "进程崩溃,状态完好,立即从任务树断点续跑"
    if reason == "timeout":
        return "resume_now" if attempts < 2 else "give_up", \
            "超时一次可重试,连续超时判定为卡死"
    return "resume_now", ""


# -- 落盘 ---------------------------------------------------------------

def log(run_id, actor, kind, *, reason=None, detail=None, decision=None,
        rationale=None, ts=None, duration_ms=None):
    with db.conn() as c:
        c.execute("INSERT INTO lifecycle(run_id,ts,actor,kind,reason,detail,"
                  "decision,rationale,duration_ms) VALUES(?,?,?,?,?,?,?,?,?)",
                  (run_id, ts or db.now(), actor, kind, reason, detail,
                   decision, rationale, duration_ms))


def observe_run_complete(run_id, orch):
    """运行正常结束时,状态管理 agent 记一条:无需介入。"""
    log(run_id, "statemgr", "observe", reason="done",
        detail="所有阶段完成,无需接管",
        decision="none", rationale="没有未完成的状态,不需要重启任何子 agent")


def observe_startup(orch):
    """系统启动时跑一次:接管上一个进程留下的所有未完成状态。"""
    ts = db.now()
    with db.conn() as c:
        running = c.execute(
            "SELECT s.*, r.paused, r.pause_reason, r.budget_usd, r.spent_usd "
            "FROM stages s JOIN runs r ON r.id=s.run_id WHERE s.status='running'"
        ).fetchall()
        paused_runs = c.execute("SELECT * FROM runs WHERE paused=1").fetchall()

    log_actor = "statemgr"
    for st in running:
        label = {"contract": "S1 契约", "tests": "S2 测试",
                 "impl": "S3 实现", "verify": "S4 验证"}.get(st["kind"], st["kind"])
        # 1) 观察
        log(st["run_id"], log_actor, "observe", reason="crash",
            detail=f"{label} 在上次进程退出时处于 running 状态",
            rationale="读盘发现未完成阶段", ts=ts)
        # 2) 归因
        reason, detail = classify(
            reason="crash", detail="进程重启前该阶段处于 running 状态")
        log(st["run_id"], log_actor, "classify", reason=reason, detail=detail, ts=ts)
        # 3) 决策
        decision, rationale = decide(
            reason, attempts=st["attempt_count"], max_attempts=3,
            paused=bool(st["paused"]),
            budget_left=st["budget_usd"] - st["spent_usd"])
        log(st["run_id"], log_actor, "decide", reason=reason,
            detail=f"第 {st['attempt_count']} 次尝试被中断",
            decision=decision, rationale=rationale, ts=ts)
        # 4) 执行
        if decision != "wait_for_user":
            _apply_abort(st["id"], ts)
            log(st["run_id"], log_actor, "act", reason=reason,
                detail="尝试标记为 aborted,阶段退回 pending,尝试次数不回退",
                decision=decision, ts=ts)

    for r in paused_runs:
        log(r["id"], log_actor, "observe", reason="user_paused",
            detail=f"运行处于暂停状态:{r['pause_reason'] or '用户暂停'}", ts=ts)
        log(r["id"], log_actor, "decide", reason="user_paused",
            detail="读盘时发现用户暂停标记", decision="wait_for_user",
            rationale="这是用户的有意决定,保持暂停,不自动恢复", ts=ts)

    return len(running), len(paused_runs)


def _apply_abort(stage_id, ts):
    with db.conn() as c:
        c.execute("UPDATE attempts SET status='aborted', ended_at=?, summary=? "
                  "WHERE stage_id=? AND status='running'",
                  (ts, "状态管理 agent 接管:上次尝试未正常结束", stage_id))
        c.execute("UPDATE stages SET status='pending', lease_owner=NULL, "
                  "lease_expires_at=NULL, updated_at=? WHERE id=?", (ts, stage_id))


def on_stage_error(orch, stage_row, exc):
    """阶段抛异常时:归因 → 决策 → 落盘 → 返回该怎么处理。"""
    reason, detail = classify(exc)
    run = db.one("SELECT * FROM runs WHERE id=?", (stage_row["run_id"],))
    attempts = stage_row["attempt_count"]
    decision, rationale = decide(
        reason, attempts=attempts, max_attempts=3,
        paused=bool(run["paused"]),
        budget_left=run["budget_usd"] - run["spent_usd"],
        backoff_step=max(0, attempts - 1))

    log(stage_row["run_id"], "classifier", "classify", reason=reason, detail=detail,
        duration_ms=0)
    log(stage_row["run_id"], "statemgr", "decide", reason=reason,
        detail=f"第 {attempts} 次尝试失败", decision=decision, rationale=rationale,
        duration_ms=0)
    return reason, detail, decision, rationale

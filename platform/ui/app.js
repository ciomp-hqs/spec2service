const $ = (s, r = document) => r.querySelector(s);
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const money = v => "$" + (Number(v) || 0).toFixed(3);
const esc = t => String(t == null ? "" : t)
  .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

const STAGE_LABEL = { contract: "S1 契约", tests: "S2 测试", impl: "S3 实现", verify: "S4 验证" };
const STAGE_STATE = { pending: "待办", running: "进行中", awaiting_review: "待审核", done: "已完成", failed: "失败" };
const RUN_STATE = { queued: "排队", running: "运行中", awaiting_review: "等待审核", verifying: "验证中", succeeded: "成功", failed: "失败", cancelled: "已取消" };
const TASK_STATE = { pending: "待办", running: "进行中", done: "完成", failed: "失败", paused: "暂停", skipped: "跳过" };
const REASON_LABEL = { user_paused: "用户暂停", network: "网络异常", rate_limit: "上游限流", timeout: "执行超时", crash: "进程崩溃", budget: "预算耗尽", fatal: "不可恢复", done: "正常结束" };
const DECISION_LABEL = { resume_now: "立即重启", resume_backoff: "退避后重启", wait_for_user: "等用户继续", give_up: "终止", none: "无需介入" };
const REASON_KEYS = ["user_paused", "network", "rate_limit", "crash", "timeout", "budget", "fatal"];

// ---------- 工具 ----------
function fmtMs(ms) {
  if (ms == null) return "—";
  if (ms < 1000) return ms + " ms";
  const s = ms / 1000;
  if (s < 60) return s.toFixed(1) + " s";
  const m = Math.floor(s / 60);
  return m + " 分 " + Math.round(s - m * 60) + " 秒";
}
function fmtTok(tin, tout) {
  if (!tin && !tout) return "—";
  const k = n => n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n || 0);
  return `${k(tin)}→${k(tout)}`;
}
function summarize(events) {
  const t = { model: 0, tool: 0, ms: 0, tin: 0, tout: 0, cost: 0 };
  for (const e of events) {
    if (e.type === "model") t.model++;
    if (e.type === "tool") t.tool++;
    t.ms += e.duration_ms || 0;
    t.tin += e.tokens_in || 0; t.tout += e.tokens_out || 0;
    t.cost += e.cost_usd || 0;
  }
  return t;
}
function metricChips(ev) {
  const parts = [];
  if (ev.duration_ms != null) parts.push(["耗时", fmtMs(ev.duration_ms)]);
  if (ev.tokens_in || ev.tokens_out) { parts.push(["入", String(ev.tokens_in || 0)]); parts.push(["出", String(ev.tokens_out || 0)]); }
  if (ev.cost_usd) parts.push(["成本", money(ev.cost_usd)]);
  if (!parts.length) return null;
  const row = el("div", "mets");
  for (const [k, v] of parts) {
    const c = el("span", "met");
    c.append(el("span", "mk", k)); c.append(el("span", "mv", v));
    row.append(c);
  }
  return row;
}
async function api(path, opts) {
  const r = await fetch(path, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}

// ---------- 路由 ----------
let route = { level: "global" };

function parseRoute() {
  const h = location.hash || "#/";
  let m = h.match(/^#\/run\/(\w+)(?:\/stage\/(\d+))?/);
  if (m) return { level: m[2] ? "stage" : "run", run: m[1], seq: m[2] ? Number(m[2]) : null };
  return { level: "global" };
}

function crumbs(d) {
  const box = $("#crumbs");
  box.innerHTML = "";
  const add = (label, href, cur) => {
    if (box.children.length) box.append(el("span", "sep", "›"));
    const n = href ? el("a", "crumb") : el("span", cur ? "crumb cur" : "crumb");
    n.textContent = label;
    if (href) n.href = href;
    box.append(n);
  };
  add("状态管理 agent", "#/", route.level === "global");
  if (route.run) {
    add(d ? `${d.run.spec}` : route.run, route.level === "run" ? null : `#/run/${route.run}`, route.level === "run");
    if (route.seq && d) {
      const st = d.stages.find(s => s.seq === route.seq);
      add(st ? st.label : "阶段 " + route.seq, null, true);
    }
  }
}

// ---------- 全局:状态管理 agent ----------
async function renderGlobal() {
  const v = $("#view");
  v.innerHTML = "";
  let o;
  try { o = await api("/api/overview"); }
  catch (e) { v.innerHTML = '<div class="err">读不到全局状态:' + esc(e.message) + "</div>"; return; }
  crumbs(null);

  const sm = o.statemgr, t = o.totals || {};

  // 层级说明
  const hero = el("div", "hero");
  const h1 = el("h1", null, "状态管理 agent");
  hero.append(h1);
  hero.append(el("p", "sub", "编排层。它不管业务,只管下面所有任务 agent 的生死:谁该启动、谁为什么停下、要不要重启、还是等用户。"));

  const layer = el("div", "layers");
  layer.innerHTML =
    `<span class="ly now">状态管理 agent</span><span class="la">▸</span>` +
    `<span class="ly">任务 agent × ${t.agents}</span><span class="la">▸</span>` +
    `<span class="ly">阶段 / 尝试</span>`;
  hero.append(layer);
  v.append(hero);

  // 指标
  const stats = el("div", "smstats");
  const tile = (k, val, note) => {
    const c = el("div", "tile");
    c.append(el("div", "tk", k));
    c.append(el("div", "tv", String(val)));
    if (note) c.append(el("div", "tn", note));
    return c;
  };
  stats.append(tile("受管运行", t.runs));
  stats.append(tile("任务 agent", t.agents, `运行中 ${t.running} · 待审核 ${t.awaiting}`));
  stats.append(tile("已暂停", t.paused, "等用户继续"));
  stats.append(tile("观察", sm.observe, "启动接管与收尾"));
  stats.append(tile("归因", sm.classify, "翻译异常为停机原因"));
  stats.append(tile("决策", sm.decide, "重启 / 等待 / 终止"));
  stats.append(tile("决策耗时", fmtMs(sm.ms || 0), "不调用模型"));
  v.append(stats);

  // 停机原因分布
  const rp = el("div", "panel");
  rp.append(el("h2", null, "可识别的停机原因 · 全局命中"));
  const rbox = el("div", "reasons");
  for (const k of REASON_KEYS) {
    const n = o.reasons[k] || 0;
    const row = el("div", "rr" + (n ? " hit" : ""));
    row.append(el("span", "chip " + k, REASON_LABEL[k]));
    row.append(el("span", "rn", n + " 次"));
    if (n) {
      const bar = el("span", "rbar");
      const i = el("i");
      i.style.width = Math.min(100, n * 20) + "%";
      bar.append(i);
      row.append(bar);
    }
    rbox.append(row);
  }
  rp.append(rbox);
  v.append(rp);

  // 受管 agent 清单
  const ap = el("div", "panel");
  ap.append(el("h2", null, "受管任务 agent · 点击下钻到阶段"));
  const at = el("div", "atable");
  const head = el("div", "arow h");
  for (const c of ["运行", "agent", "状态", "模型", "工具", "耗时", "token", "成本"]) {
    head.append(el("span", "ac" + (c === "状态" ? " st" : ""), c));
  }
  at.append(head);
  if (!o.agents.length) at.append(el("div", "empty2", "还没有任务 agent。右上角新建一个运行。"));
  for (const a of o.agents) {
    const row = el("a", "arow");
    row.href = `#/run/${a.run_id}/stage/${a.stage_seq}`;
    row.append(el("span", "ac mono", a.run_spec));
    row.append(el("span", "ac", a.stage_label));
    const stCell = el("span", "ac st");
    const dot = el("span", "st " + (a.run_paused ? "paused" : a.status));
    stCell.append(dot);
    stCell.append(document.createTextNode(
      a.run_paused ? "暂停" : (STAGE_STATE[a.status] || a.status)));
    row.append(stCell);
    row.append(el("span", "ac num", String(a.model_calls)));
    row.append(el("span", "ac num", String(a.tool_calls)));
    row.append(el("span", "ac num", fmtMs(a.ms)));
    row.append(el("span", "ac num", fmtTok(a.tokens_in, a.tokens_out)));
    row.append(el("span", "ac num", money(a.cost_usd)));
    at.append(row);
  }
  ap.append(at);
  v.append(ap);

  // 全局生命周期
  v.append(lifecyclePanel(o.lifecycle, "全局生命周期日志", true));

  // 运行列表
  const rl = el("div", "panel");
  rl.append(el("h2", null, "全部运行 · 点击下钻"));
  const rlb = el("div", "runlist");
  for (const r of o.runs) {
    const row = el("a", "rlrow");
    row.href = `#/run/${r.id}`;
    row.append(el("span", "st " + (r.paused ? "paused" : r.status)));
    row.append(el("span", "rspec mono", r.spec));
    row.append(el("span", "rst", r.paused ? "已暂停" : (RUN_STATE[r.status] || r.status)));
    row.append(el("span", "rnum", money(r.spent_usd) + " / " + money(r.budget_usd)));
    rlb.append(row);
  }
  rl.append(rlb);
  v.append(rl);
}

// ---------- 生命周期面板 ----------
function lifecyclePanel(items, title, withRun) {
  const p = el("div", "panel");
  p.append(el("h2", null, `${title} · ${items.length} 条`));
  const box = el("div", "life");
  if (!items.length) {
    box.append(el("p", "dim", "还没有记录。系统启动接管未完成状态、或阶段出错时,这里会出现归因与决策。"));
    p.append(box);
    return p;
  }
  for (const r of items) {
    const row = el("div", "lc");
    row.append(el("span", "t", (r.ts || "").slice(11, 19)));
    const body = el("div");
    const h = el("div", "h");
    h.append(el("span", "actor", r.actor));
    if (withRun && r.run_spec) h.append(el("span", "rspec mono", r.run_spec));
    if (r.reason) h.append(el("span", "chip " + r.reason, REASON_LABEL[r.reason] || r.reason));
    if (r.decision) h.append(el("span", "dec " + r.decision, "→ " + (DECISION_LABEL[r.decision] || r.decision)));
    body.append(h);
    if (r.detail) body.append(el("div", "d", r.detail));
    if (r.rationale) body.append(el("div", "rt", r.rationale));
    row.append(body);
    box.append(row);
  }
  p.append(box);
  return p;
}

// ---------- 运行详情 ----------
async function renderRun() {
  const v = $("#view");
  v.innerHTML = "";
  let d;
  try { d = await api("/api/runs/" + route.run); }
  catch (e) { v.innerHTML = '<div class="err">读不到这个运行:' + esc(e.message) + "</div>"; return; }
  crumbs(d);
  const r = d.run;

  const head = el("div", "rhead");
  const left = el("div");
  left.append(el("h1", null, r.spec));
  left.append(el("div", "meta", `${r.id} · ${RUN_STATE[r.status] || r.status}` +
    (r.paused ? " · 已暂停" : "") + ` · ${money(r.spent_usd)} / ${money(r.budget_usd)}`));
  head.append(left);

  const acts = el("div", "actions");
  const live = ["queued", "running", "awaiting_review"].includes(r.status);
  if (r.paused) {
    const rs = el("button", "primary", "继续");
    rs.onclick = async () => { rs.disabled = true; await api(`/api/runs/${r.id}/resume`, { method: "POST", body: "{}" }); refresh(); };
    acts.append(rs);
  } else if (live) {
    const pb = el("button", "ghost", "暂停");
    pb.onclick = async () => {
      pb.disabled = true;
      await api(`/api/runs/${r.id}/pause`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ detail: "在界面上手动暂停" }) });
      refresh();
    };
    acts.append(pb);
  }
  if (live) {
    const cb = el("button", "ghost", "取消");
    cb.onclick = async () => { cb.disabled = true; await api(`/api/runs/${r.id}/cancel`, { method: "POST", body: "{}" }); refresh(); };
    acts.append(cb);
  }
  head.append(acts);
  v.append(head);

  if (r.paused) {
    const b = el("div", "banner");
    b.innerHTML = `<b>已暂停</b> · ${esc(r.pause_reason || "用户主动暂停")}` +
      `<span class="dim">　状态管理 agent 不会自动重启它。</span>`;
    v.append(b);
  }
  if (r.error) v.append(el("div", "err", r.error));

  // 阶段:可下钻卡片
  const strip = el("div", "strip");
  for (const s of d.stages) {
    const a = el("a", "sc " + s.status);
    a.href = `#/run/${r.id}/stage/${s.seq}`;
    a.append(el("div", "k", s.label + " · " + (STAGE_STATE[s.status] || s.status)));
    const tries = s.attempts.length;
    a.append(el("div", "v", tries ? `第 ${tries} 次尝试 · ${s.attempts[tries - 1].status}` : "尚未开始"));
    if (tries) {
      const hist = el("div", "hist");
      for (const x of s.attempts) {
        const i = el("span", "ai " + x.status);
        i.title = `第 ${x.n} 次 · ${x.status}`;
        hist.append(i);
      }
      a.append(hist);
    }
    strip.append(a);
  }
  v.append(strip);

  const cols = el("div", "cols");
  cols.append(timelinePanel(d.events, "运行时间线"));
  const side = el("div");
  const awaiting = d.stages.find(s => s.status === "awaiting_review");
  side.append(awaiting ? reviewPanel(r, awaiting) : artifactPanel(r, d.stages.slice().reverse().find(s => s.status === "done")));
  cols.append(side);
  v.append(cols);

  const bot = el("div", "botgrid");
  bot.append(taskPanel(d));
  bot.append(lifecyclePanel(d.lifecycle, "本运行的生命周期", false));
  v.append(bot);
}

function timelinePanel(events, title) {
  const p = el("div", "panel");
  const t = summarize(events);
  const h = el("h2", null, title);
  h.append(el("span", "hsum",
    `${events.length} 条 · 模型 ${t.model} · 工具 ${t.tool} · ${fmtMs(t.ms)} · ` +
    `${fmtTok(t.tin, t.tout)} · ${money(t.cost)}`));
  p.append(h);
  const tl = el("div", "tl");
  for (const ev of events) {
    const row = el("div", "ev " + ev.type);
    row.append(el("span", "t", (ev.ts || "").slice(11, 19)));
    const body = el("div");
    body.append(el("div", "h", ev.title));
    const m = metricChips(ev);
    if (m) body.append(m);
    if (ev.detail) body.append(el("div", "d", ev.detail));
    row.append(body);
    tl.append(row);
  }
  p.append(tl);
  return p;
}

function taskPanel(d) {
  const p = el("div", "panel");
  const done = d.tasks.filter(t => t.status === "done").length;
  p.append(el("h2", null, `任务树 · ${done}/${d.tasks.length} 完成`));
  const box = el("div", "tree");
  for (const t of d.tasks) {
    const root0 = !t.parent_id;
    const row = el("div", "tn" + (root0 ? " root" : ""));
    row.style.paddingLeft = root0 ? ".7rem" : "1.9rem";
    row.append(el("span", "code", t.code));
    row.append(el("span", "st " + t.status));
    row.append(el("span", "ttl", t.title));
    if (t.note) { const n = el("span", "note", t.note); n.title = t.note; row.append(n); }
    row.append(el("span", "ts", TASK_STATE[t.status] || t.status));
    box.append(row);
  }
  p.append(box);
  return p;
}

// ---------- 阶段详情(第三级) ----------
async function renderStage() {
  const v = $("#view");
  v.innerHTML = "";
  let d;
  try { d = await api("/api/runs/" + route.run); }
  catch (e) { v.innerHTML = '<div class="err">读不到运行:' + esc(e.message) + "</div>"; return; }
  crumbs(d);
  const r = d.run;
  const st = d.stages.find(s => s.seq === route.seq);
  if (!st) { v.innerHTML = '<div class="err">阶段不存在。</div>'; return; }

  const head = el("div", "rhead");
  const left = el("div");
  left.append(el("h1", null, st.label));
  left.append(el("div", "meta", `${r.spec} · ${STAGE_STATE[st.status] || st.status} · 尝试 ${st.attempts.length} 次`));
  head.append(left);
  const back = el("a", "ghost-btn", "← 回到运行");
  back.href = `#/run/${r.id}`;
  head.append(back);
  v.append(head);

  // 尝试史表
  const ap = el("div", "panel");
  ap.append(el("h2", null, "尝试史"));
  const at = el("div", "atable five");
  const hd = el("div", "arow h");
  for (const c of ["#", "状态", "开始", "token", "成本", "摘要"]) hd.append(el("span", "ac", c));
  at.append(hd);
  for (const a of st.attempts) {
    const row = el("div", "arow");
    row.append(el("span", "ac num", String(a.n)));
    const sc = el("span", "ac");
    sc.append(el("span", "st " + a.status));
    sc.append(document.createTextNode(" " + a.status));
    row.append(sc);
    row.append(el("span", "ac mono", (a.started_at || "").slice(11, 19)));
    row.append(el("span", "ac num", fmtTok(a.tokens_in, a.tokens_out)));
    row.append(el("span", "ac num", money(a.cost_usd)));
    row.append(el("span", "ac sum", a.summary || "—"));
    at.append(row);
  }
  if (!st.attempts.length) at.append(el("div", "empty2", "这个阶段还没开始。"));
  ap.append(at);
  v.append(ap);

  // 该阶段的事件
  const evs = d.events.filter(e => e.stage_id === st.id);
  v.append(timelinePanel(evs, `本阶段事件 · ${st.label}`));

  // 审核记录
  if (st.review) {
    const rp = el("div", "panel");
    rp.append(el("h2", null, "审核记录"));
    const box = el("div", "kv");
    box.innerHTML = `<dt>结果</dt><dd>${st.review.status === "approved" ? "已批准" : st.review.status === "rejected" ? "已打回" : "待处理"}</dd>` +
      `<dt>审核人</dt><dd>${esc(st.review.reviewer || "—")}</dd>` +
      `<dt>意见</dt><dd>${esc(st.review.note || "无")}</dd>`;
    rp.append(box);
    v.append(rp);
  }

  // 产物
  const pp = el("div", "panel");
  pp.append(el("h2", null, "本阶段产物"));
  const pb = el("div", "art");
  pb.textContent = "载入…";
  api(`/api/runs/${r.id}/artifact?stage=${st.kind}`).then(a => {
    pb.innerHTML = "";
    for (const it of a.items.slice(0, 2)) {
      const hh = el("div", "k");
      hh.textContent = `${it.path} · 第 ${it.attempt_n} 次尝试`;
      pb.append(hh);
      const pre = document.createElement("pre");
      pre.textContent = pretty(it.content);
      pb.append(pre);
    }
    if (!a.items.length) pb.textContent = "这个阶段还没有产物。";
  }).catch(e => { pb.textContent = "载入失败:" + e.message; });
  pp.append(pb);
  v.append(pp);
}

function pretty(text) {
  if (!text) return "";
  try {
    const s = JSON.stringify(JSON.parse(text), null, 2);
    return s.length > 4000 ? s.slice(0, 4000) + "\n…" : s;
  } catch { return text.length > 4000 ? text.slice(0, 4000) + "\n…" : text; }
}

// ---------- 审核与产物 ----------
function reviewPanel(run, stage) {
  const p = el("div", "panel");
  p.append(el("h2", null, "人工审核 · " + stage.label));
  const box = el("div", "reviewbox");
  box.append(el("p", "dim", "下面是本阶段产物与上一次尝试的差异。打回时写的意见会带进下一轮上下文。"));
  const diffBox = el("div", "diff");
  diffBox.textContent = "载入差异…";
  box.append(diffBox);
  api(`/api/runs/${run.id}/diff?stage=${stage.kind}`).then(diff => {
    diffBox.innerHTML = "";
    if (!diff.unified) {
      diffBox.append(el("span", "ln", diff.old == null ? "(第一轮,没有可对比的上一轮)" : "(两轮产物相同)"));
      if (diff.new) for (const ln of diff.new.split("\n").slice(0, 60)) diffBox.append(el("span", "ln", ln));
    } else {
      for (const ln of diff.unified.split("\n")) {
        let cls = "ln";
        if (ln.startsWith("+++") || ln.startsWith("---") || ln.startsWith("@@")) cls += " hunk";
        else if (ln.startsWith("+")) cls += " add";
        else if (ln.startsWith("-")) cls += " del";
        diffBox.append(el("span", cls, ln));
      }
    }
  }).catch(e => { diffBox.textContent = "差异载入失败:" + e.message; });
  const ta = document.createElement("textarea");
  ta.placeholder = "打回意见(批准可以留空)。";
  box.append(ta);
  const acts = el("div", "actions");
  const ok = el("button", "approve", "批准");
  const no = el("button", "reject", "打回");
  const send = async dec => {
    ok.disabled = no.disabled = true;
    try {
      await api(`/api/runs/${run.id}/stages/${stage.seq}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision: dec, note: ta.value.trim() }),
      });
    } catch (e) { alert("提交失败:" + e.message); }
    refresh();
  };
  ok.onclick = () => send("approve");
  no.onclick = () => send("reject");
  acts.append(ok, no);
  box.append(acts);
  p.append(box);
  return p;
}

function artifactPanel(run, stage) {
  const p = el("div", "panel");
  p.append(el("h2", null, "最近产物" + (stage ? " · " + stage.label : "")));
  const box = el("div", "art");
  if (!stage) { box.textContent = "还没有产物。"; p.append(box); return p; }
  box.textContent = "载入…";
  api(`/api/runs/${run.id}/artifact?stage=${stage.kind}`).then(d => {
    box.innerHTML = "";
    if (!d.items.length) { box.textContent = "这个阶段还没有产物。"; return; }
    for (const it of d.items.slice(0, 2)) {
      const h = el("div", "k");
      h.textContent = `${it.path} · 第 ${it.attempt_n} 次尝试`;
      box.append(h);
      const pre = document.createElement("pre");
      pre.textContent = pretty(it.content);
      box.append(pre);
    }
  }).catch(e => { box.textContent = "载入失败:" + e.message; });
  p.append(box);
  return p;
}

// ---------- 规格与创建 ----------
async function loadSpecs() {
  try {
    const { items } = await api("/api/specs");
    const sel = $("#spec");
    sel.innerHTML = "";
    for (const s of items) { const o = el("option", null, s.name); o.value = s.name; sel.append(o); }
    if (!items.length) { const o = el("option", null, "没有找到规格"); o.disabled = true; sel.append(o); }
    if (items[0]) $("#eng").textContent = "demo 引擎";
  } catch (e) { /* ignore */ }
}

$("#create").onclick = async () => {
  const spec = $("#spec").value;
  if (!spec) return;
  const b = $("#create"); b.disabled = true;
  try {
    const r = await api("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ spec }) });
    location.hash = "#/run/" + r.id;
    refresh();
  } catch (e) { alert("创建失败:" + e.message); }
  finally { b.disabled = false; }
};

const dlg = $("#pasteDlg");
$("#paste").onclick = () => { $("#pname").value = "unknown-spec"; $("#ptext").value = ""; dlg.showModal(); };
$("#pcancel").onclick = () => dlg.close();
$("#psubmit").onclick = async () => {
  const name = ($("#pname").value || "").trim() || "unknown-spec";
  const text = $("#ptext").value;
  if (!text.trim()) { alert("先把规格正文贴进来。"); return; }
  const b = $("#psubmit"); b.disabled = true;
  try {
    const r = await api("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name, spec_text: text }) });
    dlg.close();
    location.hash = "#/run/" + r.id;
    refresh();
  } catch (e) { alert("创建失败:" + e.message); }
  finally { b.disabled = false; }
};

// ---------- 循环 ----------
let lastKey = "";
async function refresh(force) {
  route = parseRoute();
  const key = JSON.stringify(route);
  if (!force && key === lastKey) { keepScroll(); return; }
  lastKey = key;
  if (route.level === "global") await renderGlobal();
  else if (route.level === "run") await renderRun();
  else await renderStage();
  restoreScroll();
}
let scrollMemo = {};
function keepScroll() {
  scrollMemo[JSON.stringify(route)] = {
    y: window.scrollY,
    tl: [...document.querySelectorAll(".tl")].map(n => n.scrollTop),
  };
}
function restoreScroll() {
  const s = scrollMemo[JSON.stringify(route)];
  if (!s) return;
  window.scrollTo(0, s.y || 0);
  document.querySelectorAll(".tl").forEach((n, i) => { n.scrollTop = s.tl[i] || 0; });
}

window.addEventListener("hashchange", () => refresh(true));
loadSpecs().then(() => refresh(true));
setInterval(() => {
  // 同一层级内做静默刷新,不打断阅读
  if (route.level === "global") renderGlobal();
  else if (route.level === "run") renderRun();
  else renderStage();
}, 2500);

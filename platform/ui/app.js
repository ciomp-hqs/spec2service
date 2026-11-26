/* Spec → Service 控制台
 * 刷新策略:只在数据签名变化时重绘,且重绘时保留滚动、焦点与草稿。
 */
const $ = (s, r = document) => r.querySelector(s);
const el = (t, c, x) => { const n = document.createElement(t); if (c) n.className = c;
  if (x != null) n.textContent = x; return n; };
const money = v => "$" + (Number(v) || 0).toFixed(3);
const esc = t => String(t == null ? "" : t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

const RUN_STATE = { queued:"排队", running:"运行中", awaiting_review:"等待审核",
  verifying:"验证中", succeeded:"成功", failed:"失败", cancelled:"已取消" };
const STAGE_STATE = { pending:"待办", running:"进行中", awaiting_review:"待审核",
  done:"已完成", failed:"失败" };
const TASK_STATE = { pending:"待办", running:"进行中", done:"完成",
  failed:"失败", paused:"暂停", skipped:"跳过" };
const REASON = { user_paused:"用户暂停", network:"网络异常", rate_limit:"上游限流",
  timeout:"执行超时", crash:"进程崩溃", budget:"预算耗尽", fatal:"不可恢复", done:"正常结束" };
const DECISION = { resume_now:"立即重启", resume_backoff:"退避后重启",
  wait_for_user:"等用户继续", give_up:"终止", none:"无需介入" };
const REASON_KEYS = ["user_paused","network","rate_limit","crash","timeout","budget","fatal"];

const fmtMs = ms => {
  if (ms == null) return "—";
  if (ms < 1000) return ms + " ms";
  const s = ms / 1000;
  return s < 60 ? s.toFixed(1) + " s" : Math.floor(s / 60) + " 分 " + Math.round(s % 60) + " 秒";
};
const fmtTok = (a, b) => {
  if (!a && !b) return "—";
  const k = n => n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n || 0);
  return `${k(a)}→${k(b)}`;
};

async function api(p, o) {
  const r = await fetch(p, o);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}

/* ---------- 状态 ---------- */
let route = { level: "global" };
let runList = [];
let sigMain = "", sigSide = "";
let draft = "";              // 审核意见草稿,重绘时不丢
let busy = 0;

function parseRoute() {
  const h = location.hash || "#/";
  let m = h.match(/^#\/run\/(\w+)\/stage\/(\d+)/);
  if (m) return { level: "stage", run: m[1], seq: +m[2] };
  m = h.match(/^#\/run\/(\w+)\/workspace/);
  if (m) return { level: "workspace", run: m[1] };
  m = h.match(/^#\/run\/(\w+)/);
  if (m) return { level: "brief", run: m[1] };
  return { level: "global" };
}

/* ---------- 侧边栏 ---------- */
function renderSidebar() {
  const s = route.level + ":" + (route.run || "") + "|" +
    runList.map(r => `${r.id}:${r.status}:${r.paused}`).join("|");
  if (s === sigSide) return;
  sigSide = s;
  const box = $("#sidebar");
  box.innerHTML = "";
  const g = el("div", "sb-item" + (route.level === "global" ? " on" : ""));
  g.append(el("span", "dot " + (route.level === "global" ? "succeeded" : "")));
  g.append(el("span", "name", "状态管理 agent"));
  g.onclick = () => { location.hash = "#/"; };
  box.append(g);

  box.append(el("div", "sb-section", "运行"));
  if (!runList.length) box.append(el("div", "empty", "还没有运行"));
  for (const r of runList) {
    const on = r.id === route.run;
    const it = el("div", "sb-item" + (on ? " on" : ""));
    it.append(el("span", "dot " + (r.paused ? "paused" : r.status)));
    it.append(el("span", "name", r.spec));
    it.append(el("span", "sb-sub", money(r.spent_usd)));
    it.onclick = () => { location.hash = "#/run/" + r.id; };
    box.append(it);
    if (on) {
      for (const [label, hash, lv] of [
        ["任务书", `#/run/${r.id}`, "brief"],
        ["workspace", `#/run/${r.id}/workspace`, "workspace"],
      ]) {
        const sub = el("div", "sb-item sub" + (route.level === lv ? " on2" : ""));
        sub.append(el("span", "sb-leaf", lv === "brief" ? "▤" : "▦"));
        sub.append(el("span", "name", label));
        sub.onclick = (ev) => { ev.stopPropagation(); location.hash = hash; };
        box.append(sub);
      }
    }
  }
}

/* ---------- 工具栏 ---------- */
function setToolbar(nodes) {
  const tb = $("#toolbar");
  const s = nodes.map(n => n.outerHTML || n.textContent).join("\u0001");
  if (tb._sig === s) return;
  tb._sig = s;
  tb.innerHTML = "";
  tb.append(...nodes);
}

/* ---------- 通用块 ---------- */
function card(title, sum, body, cls) {
  const c = el("div", "card" + (cls ? " " + cls : ""));
  const h = el("div", "card-h");
  h.append(el("h3", null, title));
  if (sum) h.append(el("span", "sum", sum));
  c.append(h);
  if (body) c.append(body);
  return c;
}
function metChips(ev) {
  const p = [];
  if (ev.duration_ms != null) p.push(["耗时", fmtMs(ev.duration_ms)]);
  if (ev.tokens_in || ev.tokens_out) { p.push(["入", String(ev.tokens_in || 0)]); p.push(["出", String(ev.tokens_out || 0)]); }
  if (ev.cost_usd) p.push(["成本", money(ev.cost_usd)]);
  if (!p.length) return null;
  const w = el("div", "mets");
  for (const [k, v] of p) { const c = el("span", "met"); c.append(el("span", "mk", k)); c.append(el("span", "mv", v)); w.append(c); }
  return w;
}
const GLYPH = { model:"◇", tool:"▸", review:"◧", verify:"✓", stage:"·", run:"·", plan:"▤", lifecycle:"◷" };
function timeline(events, title) {
  let model = 0, tool = 0, ms = 0, tin = 0, tout = 0, cost = 0;
  for (const e of events) {
    if (e.type === "model") model++;
    if (e.type === "tool") tool++;
    ms += e.duration_ms || 0; tin += e.tokens_in || 0;
    tout += e.tokens_out || 0; cost += e.cost_usd || 0;
  }
  const box = el("div", "tl");
  if (!events.length) box.append(el("div", "empty", "暂无事件"));
  for (const e of events) {
    const r = el("div", "ev " + e.type);
    r.append(el("span", "t", (e.ts || "").slice(11, 19)));
    const b = el("div");
    const h = el("div", "h");
    h.append(el("span", "glyph", GLYPH[e.type] || "·"));
    h.append(el("b", null, e.title));
    b.append(h);
    const m = metChips(e); if (m) b.append(m);
    if (e.detail) b.append(el("div", "detail", e.detail));
    r.append(b);
    box.append(r);
  }
  return card(title, `${events.length} 条 · 模型 ${model} · 工具 ${tool} · ${fmtMs(ms)} · ${fmtTok(tin, tout)} · ${money(cost)}`, box);
}
function lifecycleCard(items, title, withRun) {
  const box = el("div", "life");
  if (!items.length) box.append(el("div", "empty", "暂无记录。启动接管或阶段出错时会出现在这里。"));
  for (const r of items) {
    const row = el("div", "lc");
    row.append(el("span", "t", (r.ts || "").slice(11, 19)));
    const b = el("div");
    const h = el("div", "h");
    h.append(el("span", "actor", r.actor));
    if (withRun && r.run_spec) h.append(el("span", "chip", r.run_spec));
    if (r.reason) h.append(el("span", "chip " + r.reason, REASON[r.reason] || r.reason));
    if (r.decision) h.append(el("span", "dec " + r.decision, "→ " + (DECISION[r.decision] || r.decision)));
    b.append(h);
    if (r.detail) b.append(el("div", "d", r.detail));
    if (r.rationale) b.append(el("div", "rt", r.rationale));
    row.append(b);
    box.append(row);
  }
  return card(title, `${items.length} 条`, box);
}

/* ---------- 一级:全局 ---------- */
async function renderGlobal() {
  const o = await api("/api/overview");
  runList = o.runs;
  const sig = JSON.stringify([o.totals, o.statemgr, o.reasons, o.agents.length,
    o.lifecycle.length, o.runs.map(r => r.status + r.paused).join()]);
  if (sig === sigMain) { renderSidebar(); return; }
  sigMain = sig;

  setToolbar([
    el("div", "tb-title", "状态管理 agent"),
    el("span", "tb-sub", "编排层 · 跨运行"),
    el("span", "spacer"),
  ]);
  renderSidebar();

  const sc = $("#scroll"), keep = sc.scrollTop;
  sc.innerHTML = "";
  const w = el("div", "wrap");

  const layer = el("div", "layers");
  layer.innerHTML = `<span class="ly now">状态管理 agent</span><span>▸</span>` +
    `<span class="ly">任务 agent × ${o.totals.agents}</span><span>▸</span><span class="ly">阶段 / 尝试</span>`;
  w.append(layer);

  const tiles = el("div", "tiles");
  const tile = (k, v, n) => { const t = el("div", "tile");
    t.append(el("div", "k", k)); t.append(el("div", "v", String(v)));
    if (n) t.append(el("div", "n", n)); return t; };
  tiles.append(tile("受管运行", o.totals.runs, `运行中 ${o.totals.running}`));
  tiles.append(tile("任务 agent", o.totals.agents, `待审核 ${o.totals.awaiting} · 暂停 ${o.totals.paused}`));
  tiles.append(tile("观察", o.statemgr.observe, "启动接管"));
  tiles.append(tile("归因", o.statemgr.classify, "异常 → 停机原因"));
  tiles.append(tile("决策", o.statemgr.decide, "重启 / 等待 / 终止"));
  tiles.append(tile("决策耗时", fmtMs(o.statemgr.ms || 0), "不调用模型"));
  w.append(tiles);

  const rb = el("div", "reasons");
  for (const k of REASON_KEYS) {
    const n = o.reasons[k] || 0;
    const r = el("div", "rr" + (n ? " hit" : ""));
    r.append(el("span", "chip " + k, REASON[k]));
    r.append(el("span", "n", n + " 次"));
    const bar = el("span", "rbar"); const i = el("i");
    i.style.width = Math.min(100, n * 25) + "%"; bar.append(i); r.append(bar);
    rb.append(r);
  }
  w.append(card("可识别的停机原因", "全局命中", rb));

  const at = el("div", "rows");
  const head = el("div", "row head");
  head.style.gridTemplateColumns = "9rem 6rem 5.5rem 3rem 3rem 4.5rem 4.5rem";
  for (const c of ["运行", "agent", "状态", "模型", "工具", "耗时", "token"]) head.append(el("span", "cell", c));
  at.append(head);
  if (!o.agents.length) at.append(el("div", "empty", "还没有任务 agent"));
  for (const a of o.agents) {
    const row = el("a", "row");
    row.href = `#/run/${a.run_id}/stage/${a.stage_seq}`;
    row.style.gridTemplateColumns = "9rem 6rem 5.5rem 3rem 3rem 4.5rem 4.5rem";
    row.append(el("span", "cell mono", a.run_spec));
    row.append(el("span", "cell", a.stage_label));
    const st = el("span", "cell");
    st.append(el("span", "dot " + (a.run_paused ? "paused" : a.status)));
    st.append(document.createTextNode(" " + (a.run_paused ? "暂停" : (STAGE_STATE[a.status] || a.status))));
    row.append(st);
    row.append(el("span", "cell num", a.model_calls));
    row.append(el("span", "cell num", a.tool_calls));
    row.append(el("span", "cell num", fmtMs(a.ms)));
    row.append(el("span", "cell num", fmtTok(a.tokens_in, a.tokens_out)));
    at.append(row);
  }
  w.append(card("受管任务 agent", "点击下钻", at));

  w.append(lifecycleCard(o.lifecycle, "全局生命周期", true));
  sc.append(w);
  sc.scrollTop = keep;
}

/* ---------- 二级:任务书 ---------- */
function inlineMd(t) {
  let h = esc(t);
  h = h.replace(/`([^`]+)`/g, '<code>$1</code>');
  h = h.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  return h;
}
function renderMd(src) {
  const root = el("div", "md");
  const lines = (src || "").split("\n");
  let i = 0;
  while (i < lines.length) {
    const ln = lines[i];
    if (/^```/.test(ln)) {
      const buf = []; i++;
      while (i < lines.length && !/^```/.test(lines[i])) { buf.push(lines[i]); i++; }
      i++;
      const pre = document.createElement("pre");
      pre.textContent = buf.join("\n");
      root.append(pre);
      continue;
    }
    let m = ln.match(/^(#{1,4})\s+(.*)$/);
    if (m) {
      const lv = m[1].length;
      const h = document.createElement(lv === 1 ? "h2" : lv === 2 ? "h3" : "h4");
      h.innerHTML = inlineMd(m[2]);
      root.append(h); i++; continue;
    }
    if (/^\s*[-*]\s+/.test(ln)) {
      const ul = document.createElement("ul");
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const li = document.createElement("li");
        li.innerHTML = inlineMd(lines[i].replace(/^\s*[-*]\s+/, ""));
        ul.append(li); i++;
      }
      root.append(ul); continue;
    }
    if (!ln.trim()) { i++; continue; }
    const p2 = document.createElement("p");
    p2.innerHTML = inlineMd(ln);
    root.append(p2); i++;
  }
  return root;
}

async function renderBrief() {
  const [d, conv] = await Promise.all([
    api("/api/runs/" + route.run),
    api("/api/conventions").catch(() => ({ sections: [] })),
  ]);
  const r = d.run, b = d.brief || {};
  const sig = JSON.stringify(["brief", r.status, r.paused, (r.spec_text || "").length,
    d.tasks.map(t => t.status).join()]);
  if (sig === sigMain) { renderSidebar(); return; }
  sigMain = sig;

  const live = ["queued", "running", "awaiting_review"].includes(r.status);
  const nodes = [
    el("div", "tb-title", r.spec),
    el("span", "tb-sub", RUN_STATE[r.status] + (r.paused ? " · 已暂停" : "")),
    el("span", "spacer"),
  ];
  const grp = el("div", "btn-group");
  const go = el("a", "btn primary", "进入 workspace →");
  go.href = `#/run/${r.id}/workspace`;
  grp.append(go);
  if (r.paused) {
    const x = el("button", "btn", "继续");
    x.onclick = () => act(`/api/runs/${r.id}/resume`, x);
    grp.append(x);
  } else if (live) {
    const x = el("button", "btn", "暂停");
    x.onclick = () => act(`/api/runs/${r.id}/pause`, x, { detail: "在界面上手动暂停" });
    grp.append(x);
  }
  if (live) {
    const x = el("button", "btn danger", "取消");
    x.onclick = () => act(`/api/runs/${r.id}/cancel`, x);
    grp.append(x);
  }
  nodes.push(grp);
  setToolbar(nodes);
  renderSidebar();

  const sc = $("#scroll"), keep = sc.scrollTop;
  sc.innerHTML = "";
  const w = el("div", "wrap");

  if (r.paused) {
    const bn = el("div", "banner");
    bn.innerHTML = `<b>已暂停</b> · ${esc(r.pause_reason || "用户主动暂停")}` +
      `<span class="dim">　状态管理 agent 不会自动重启它。</span>`;
    w.append(bn);
  }

  /* 任务书 */
  const docBox = el("div", "doc");
  docBox.append(renderMd(r.spec_text || "(没有读到规格正文)"));
  w.append(card("任务书 · " + r.spec, `${(r.spec_text || "").length} 字符`, docBox));

  /* 基础要求 */
  const g = el("div", "facts");
  const fact = (k, v, n) => {
    const c = el("div", "fact");
    c.append(el("div", "fk", k));
    c.append(el("div", "fv", v));
    if (n) c.append(el("div", "fn", n));
    return c;
  };
  g.append(fact("角色", (b.roles || []).join(" · ") || "—",
    (b.roles || []).length ? "默认 " + b.roles[0] : "规格未声明"));
  g.append(fact("端点", String(b.endpoint_count || 0), "按路径分组进任务树"));
  g.append(fact("资源", (b.resources || []).join(" · ") || "—", "从规格标题解析"));
  g.append(fact("引擎", b.engine || "—", b.engine === "mock" ? "demo 产物" : ""));
  g.append(fact("预算", money(b.budget_usd), "超出即终止"));
  w.append(card("基础要求 · 本规格声明", null, g));

  /* 端点清单 */
  const eps = el("div", "rows");
  const hd = el("div", "row head");
  hd.style.gridTemplateColumns = "4.5rem 1fr 1fr";
  for (const c of ["方法", "路径", "说明"]) hd.append(el("span", "cell", c));
  eps.append(hd);
  for (const e of (b.endpoints || [])) {
    const row = el("div", "row");
    row.style.gridTemplateColumns = "4.5rem 1fr 1fr";
    row.append(el("span", "cell mono", e.method));
    row.append(el("span", "cell mono", e.path));
    row.append(el("span", "cell wrap", e.title || "—"));
    eps.append(row);
  }
  if (!(b.endpoints || []).length) eps.append(el("div", "empty", "没有解析到端点"));
  w.append(card("端点清单", `${(b.endpoints || []).length} 个`, eps));

  /* 通用约定 —— 每份规格都一样 */
  const cv = el("div", "conv");
  for (const sec of (conv.sections || [])) {
    const row = el("div", "cvrow");
    row.append(el("span", "cvdot"));
    row.append(el("span", "cvtx", sec));
    cv.append(row);
  }
  if (!(conv.sections || []).length) cv.append(el("div", "empty", "读不到 CONVENTIONS.md"));
  w.append(card("基础要求 · 通用约定(CONVENTIONS.md)", `${(conv.sections || []).length} 节`, cv));

  /* 任务树 —— 读规格时生成的计划 */
  w.append(taskCard(d));

  sc.append(w);
  sc.scrollTop = keep;
}

/* ---------- 三级:workspace(执行) ---------- */
async function renderWorkspace() {
  const d = await api("/api/runs/" + route.run);
  runList = runList.length ? runList : [];
  const r = d.run;
  const sig = JSON.stringify([r.status, r.paused, r.spent_usd,
    d.stages.map(s => s.status + s.attempts.length).join(),
    d.events.length, d.tasks.map(t => t.status).join(), d.lifecycle.length]);
  if (sig === sigMain) { renderSidebar(); return; }
  sigMain = sig;

  const live = ["queued", "running", "awaiting_review"].includes(r.status);
  const back = el("a", "btn", "‹ 任务书");
  back.href = `#/run/${r.id}`;
  const nodes = [
    back,
    el("div", "tb-title", r.spec + " · workspace"),
    el("span", "tb-sub", RUN_STATE[r.status] + (r.paused ? " · 已暂停" : "")),
    el("span", "spacer"),
  ];
  const grp = el("div", "btn-group");
  if (r.paused) {
    const b = el("button", "btn primary", "继续");
    b.onclick = () => act(`/api/runs/${r.id}/resume`, b);
    grp.append(b);
  } else if (live) {
    const b = el("button", "btn", "暂停");
    b.onclick = () => act(`/api/runs/${r.id}/pause`, b, { detail: "在界面上手动暂停" });
    grp.append(b);
  }
  if (live) {
    const b = el("button", "btn danger", "取消");
    b.onclick = () => act(`/api/runs/${r.id}/cancel`, b);
    grp.append(b);
  }
  nodes.push(grp);
  setToolbar(nodes);
  renderSidebar();

  const sc = $("#scroll"), keep = sc.scrollTop;
  const tlKeep = [];
  sc.querySelectorAll(".tl").forEach(n => tlKeep.push(n.scrollTop));
  sc.innerHTML = "";
  const w = el("div", "wrap");

  if (r.paused) {
    const b = el("div", "banner");
    b.innerHTML = `<b>已暂停</b> · ${esc(r.pause_reason || "用户主动暂停")}` +
      `<span class="dim">　状态管理 agent 不会自动重启它。</span>`;
    w.append(b);
  }
  if (r.error) w.append(el("div", "err", r.error));

  const awaiting = d.stages.find(s => s.status === "awaiting_review");
  if (awaiting) w.append(reviewFocus(d, r, awaiting));

  const stages = el("div", "stages");
  for (const s of d.stages) {
    const a = el("a", "stage " + s.status + (s.status === "awaiting_review" ? " needs" : ""));
    a.href = `#/run/${r.id}/stage/${s.seq}`;
    const k = el("div", "k");
    k.append(el("span", null, s.label + " · " + (STAGE_STATE[s.status] || s.status)));
    if (s.status === "awaiting_review") k.append(el("span", "needs-badge", "待你批准"));
    a.append(k);
    a.append(el("div", "v", s.attempts.length
      ? `第 ${s.attempts.length} 次 · ${s.attempts[s.attempts.length - 1].status}`
      : "尚未开始"));
    if (s.attempts.length) {
      const h = el("div", "hist");
      for (const x of s.attempts) { const i = el("i"); i.className = x.status; h.append(i); }
      a.append(h);
    }
    stages.append(a);
  }
  w.append(stages);

  const cols = el("div", "cols");
  cols.append(timeline(d.events, "运行时间线"));
  const side = el("div");
  side.append(artifactCard(r, awaiting
    || [...d.stages].reverse().find(s => s.status === "done")));
  cols.append(side);
  w.append(cols);

  w.append(lifecycleCard(d.lifecycle, "本运行生命周期", false));

  sc.append(w);
  sc.scrollTop = keep;
  sc.querySelectorAll(".tl").forEach((n, i) => { n.scrollTop = tlKeep[i] || 0; });
}

function taskCard(d) {
  const done = d.tasks.filter(t => t.status === "done").length;
  const box = el("div", "tree");
  for (const t of d.tasks) {
    const root = !t.parent_id;
    const r = el("div", "tn" + (root ? " root" : ""));
    if (!root) r.style.paddingLeft = "1.7rem";
    r.append(el("span", "code", t.code));
    r.append(el("span", "dot " + t.status));
    const ttl = el("span", "ttl", t.title);
    if (t.note) { ttl.append(el("span", "note", t.note)); ttl.title = t.note; }
    r.append(ttl);
    r.append(el("span", "st-txt", TASK_STATE[t.status] || t.status));
    box.append(r);
  }
  return card("任务树 · 读规格时生成的计划", `${done}/${d.tasks.length} 完成`, box);
}

/* ---------- 三级:阶段 ---------- */
async function renderStage() {
  const d = await api("/api/runs/" + route.run);
  const r = d.run;
  const st = d.stages.find(s => s.seq === route.seq);
  const evs = st ? d.events.filter(e => e.stage_id === st.id) : [];
  const sig = JSON.stringify([st && st.status, st && st.attempts.length,
    evs.length, st && st.review && st.review.status]);
  if (sig === sigMain) { renderSidebar(); return; }
  sigMain = sig;

  if (!st) { $("#scroll").innerHTML = '<div class="err">阶段不存在</div>'; return; }

  const back = el("a", "btn", "‹ workspace");
  back.href = `#/run/${r.id}/workspace`;
  setToolbar([
    back,
    el("div", "tb-title", st.label),
    el("span", "tb-sub", `${r.spec} · ${STAGE_STATE[st.status] || st.status}`),
  ]);
  renderSidebar();

  const sc = $("#scroll"), keep = sc.scrollTop;
  sc.innerHTML = "";
  const w = el("div", "wrap");

  const at = el("div", "rows");
  const head = el("div", "row head");
  head.style.gridTemplateColumns = "2rem 6.5rem 4.5rem 5.5rem 4.5rem 1fr";
  for (const c of ["#", "状态", "开始", "token", "成本", "摘要"]) head.append(el("span", "cell", c));
  at.append(head);
  if (!st.attempts.length) at.append(el("div", "empty", "这个阶段还没开始"));
  for (const a of st.attempts) {
    const row = el("div", "row");
    row.style.gridTemplateColumns = "2rem 6.5rem 4.5rem 5.5rem 4.5rem 1fr";
    row.append(el("span", "cell num", a.n));
    const c = el("span", "cell");
    c.append(el("span", "dot " + a.status));
    c.append(document.createTextNode(" " + a.status));
    row.append(c);
    row.append(el("span", "cell mono", (a.started_at || "").slice(11, 19)));
    row.append(el("span", "cell num", fmtTok(a.tokens_in, a.tokens_out)));
    row.append(el("span", "cell num", money(a.cost_usd)));
    row.append(el("span", "cell wrap", a.summary || "—"));
    at.append(row);
  }
  w.append(card("尝试史", `${st.attempts.length} 次`, at));
  w.append(timeline(evs, "本阶段事件"));

  if (st.review) {
    const box = el("div", "rows");
    for (const [k, v] of [["结果", st.review.status === "approved" ? "已批准"
        : st.review.status === "rejected" ? "已打回" : "待处理"],
        ["审核人", st.review.reviewer || "—"], ["意见", st.review.note || "无"]]) {
      const row = el("div", "row");
      row.style.gridTemplateColumns = "5rem 1fr";
      row.append(el("span", "cell", k));
      row.append(el("span", "cell wrap", v));
      box.append(row);
    }
    w.append(card("审核记录", null, box));
  }

  const ab = el("div", "art");
  ab.append(el("div", "empty", "载入产物…"));
  w.append(card("本阶段产物", st.label, ab));
  api(`/api/runs/${r.id}/artifact?stage=${st.kind}`).then(a => {
    ab.innerHTML = "";
    if (!a.items.length) { ab.append(el("div", "empty", "暂无产物")); return; }
    for (const it of a.items.slice(0, 2)) {
      ab.append(el("div", "k", `${it.path} · 第 ${it.attempt_n} 次`));
      const pre = document.createElement("pre");
      pre.textContent = pretty(it.content);
      ab.append(pre);
    }
  }).catch(e => { ab.innerHTML = ""; ab.append(el("div", "err", "载入失败:" + e.message)); });

  sc.append(w);
  sc.scrollTop = keep;
}

function pretty(t) {
  if (!t) return "";
  try { const s = JSON.stringify(JSON.parse(t), null, 2); return s.length > 4000 ? s.slice(0, 4000) + "\n…" : s; }
  catch (e) { return t.length > 4000 ? t.slice(0, 4000) + "\n…" : t; }
}

/* ---------- 审核 / 产物 ---------- */
function reviewFocus(d, run, stage) {
  const last = stage.attempts[stage.attempts.length - 1] || {};
  const nextStage = d.stages.find(x => x.seq === stage.seq + 1);
  const waiting = stage.review && stage.review.created_at
    ? relTime(stage.review.created_at) : "";

  const c = el("div", "card focus");
  c.id = "review-anchor";

  const h = el("div", "focus-h");
  const ht = el("div", "fh-l");
  ht.append(el("span", "dot awaiting_review"));
  ht.append(el("b", null, "需要你决定"));
  ht.append(el("span", "fh-stage", stage.label));
  if (waiting) ht.append(el("span", "fh-wait", "已等待 " + waiting));
  h.append(ht);
  const jump = el("button", "btn", "跳到差异 ↓");
  jump.onclick = () => {
    const t = c.querySelector(".focus-diff");
    if (t) t.scrollIntoView({ block: "nearest" });
  };
  h.append(jump);
  c.append(h);

  const body = el("div", "focus-body");

  /* 这一轮产出了什么 */
  const secA = el("div", "fsec");
  secA.append(el("div", "fsec-t", "① 这一轮产出了什么"));
  const facts = el("div", "ffacts");
  const fact = (k, v) => { const f = el("div", "ff");
    f.append(el("span", "ffk", k)); f.append(el("span", "ffv", v)); return f; };
  facts.append(fact("尝试", `第 ${stage.attempts.length} 次`));
  facts.append(fact("状态", last.status || "—"));
  facts.append(fact("耗时", fmtMs(last.duration_ms == null ? null : last.duration_ms)));
  facts.append(fact("token", fmtTok(last.tokens_in, last.tokens_out)));
  facts.append(fact("成本", money(last.cost_usd)));
  secA.append(facts);
  if (last.summary) secA.append(el("p", "fsum", last.summary));
  body.append(secA);

  /* 会被哪些用例验证 */
  const cs = casesSection(stage);
  if (cs) body.append(cs);

  /* 和上一轮差在哪 */
  const secB = el("div", "fsec");
  const bt = el("div", "fsec-t");
  bt.append(el("span", null, "③ 和上一轮差在哪"));
  const stat = el("span", "fstat", "载入中…");
  bt.append(stat);
  secB.append(bt);

  const diffBox = el("div", "diff focus-diff");
  diffBox.textContent = "载入差异…";
  secB.append(diffBox);

  api(`/api/runs/${run.id}/diff?stage=${stage.kind}`).then(x => {
    diffBox.innerHTML = "";
    if (!x.unified) {
      stat.textContent = x.old == null ? "首次产出 · 无上一轮可对比" : "两轮产物相同";
      const src = x.new || "";
      const lines = src.split("\n");
      for (const ln of lines.slice(0, 120)) diffBox.append(el("span", "ln", ln));
      if (lines.length > 120) diffBox.append(el("span", "ln hunk", `… 还有 ${lines.length - 120} 行`));
      return;
    }
    let add = 0, del = 0;
    for (const ln of x.unified.split("\n")) {
      if (ln.startsWith("+") && !ln.startsWith("+++")) add++;
      else if (ln.startsWith("-") && !ln.startsWith("---")) del++;
    }
    stat.innerHTML = `<span class="add">+${add}</span> <span class="del">−${del}</span>` +
      ` · 第 ${x.old_n} → 第 ${x.new_n} 轮`;
    for (const ln of x.unified.split("\n")) {
      let cls = "ln";
      if (/^(\+\+\+|---|@@)/.test(ln)) cls += " hunk";
      else if (ln.startsWith("+")) cls += " add";
      else if (ln.startsWith("-")) cls += " del";
      diffBox.append(el("span", cls, ln));
    }
  }).catch(e => { stat.textContent = "差异载入失败"; diffBox.textContent = e.message; });
  body.append(secB);

  /* 决定 */
  const secC = el("div", "fsec");
  secC.append(el("div", "fsec-t", "④ 你的决定"));

  const cons = el("div", "consequences");
  const okc = el("div", "cons ok");
  okc.append(el("b", null, "批准"));
  okc.append(el("span", null, nextStage
    ? ` → 进入 ${nextStage.label},产物锁为下游输入`
    : " → 所有阶段完成,运行成功"));
  const noc = el("div", "cons no");
  noc.append(el("b", null, "打回"));
  noc.append(el("span", null, ` → ${stage.label} 重跑一次,下面写的意见会作为 review_note 进入下一轮上下文`));
  cons.append(okc, noc);
  secC.append(cons);

  const ta = document.createElement("textarea");
  ta.placeholder = "打回意见:写清楚哪里不对、期望是什么。批准可以留空。";
  ta.value = draft;
  ta.oninput = () => { draft = ta.value; };
  secC.append(ta);

  const acts = el("div", "actions");
  const hint = el("span", "act-hint");
  hint.textContent = "批准不可撤回;打回会重跑,并消耗一次尝试预算。";
  const no = el("button", "btn reject", "打回");
  const ok = el("button", "btn approve", "批准并继续");
  const send = async dec => {
    if (dec === "reject" && !ta.value.trim()) {
      ta.focus();
      ta.classList.add("warn");
      hint.textContent = "打回需要写意见 —— 否则下一轮不知道该改什么。";
      return;
    }
    ok.disabled = no.disabled = true;
    try {
      await api(`/api/runs/${run.id}/stages/${stage.seq}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision: dec, note: ta.value.trim() }),
      });
      draft = "";
      await refresh(true);
    } catch (e) {
      alert("提交失败:" + e.message);
      ok.disabled = no.disabled = false;
    }
  };
  ok.onclick = () => send("approve");
  no.onclick = () => send("reject");
  acts.append(hint, no, ok);
  secC.append(acts);
  body.append(secC);

  c.append(body);
  return c;
}

function casesSection(stage) {
  const c = stage.cases;
  if (!c || (!c.items.length && !(c.planned || []).length)) return null;

  const sec = el("div", "fsec");
  const t = el("div", "fsec-t");
  const planned = c.planned || [];
  if (c.kind === "planned") {
    t.append(el("span", null, "② 这条契约会被哪些用例验证"));
    const n = c.items.length;
    const nb = c.items.filter(x => x.kind !== "假设").length;
    t.append(el("span", "fstat", `${n} 条 · 其中可执行 ${nb} 条`));
    sec.append(t);

    const box = el("div", "cases");
    let group = null;
    for (const it of c.items) {
      if (it.group !== group) {
        group = it.group;
        const gh = el("div", "cgroup", group);
        box.append(gh);
      }
      const row = el("div", "citem");
      row.append(el("span", "ck " + it.kind, it.kind));
      row.append(el("span", "ctx", it.case));
      if (it.expect) row.append(el("span", "cexp", it.expect));
      box.append(row);
    }
    sec.append(box);
    const note = el("p", "cnote");
    note.textContent = "契约批准后,S2 会按这份清单生成用例;假设条目会进交付说明。";
    sec.append(note);
    return sec;
  }

  /* 测试阶段:计划 vs 实际 */
  t.append(el("span", null, "② 用例覆盖"));
  const covered = planned.filter(x => x.covered).length;
  const want = planned.filter(x => x.covered !== null).length;
  t.append(el("span", "fstat",
    `实际 ${c.items.length} 条 · 计划 ${planned.length} 条 · 命中 ${covered}/${want}`));
  sec.append(t);

  const two = el("div", "ccols");
  const left = el("div");
  left.append(el("div", "cgroup", "计划(来自契约)"));
  const lb = el("div", "cases");
  for (const it of planned) {
    const row = el("div", "citem" + (it.covered === false ? " miss" : ""));
    row.append(el("span", "cmk " + (it.covered === true ? "ok" : it.covered === false ? "no" : "na"),
      it.covered === true ? "✓" : it.covered === false ? "–" : "·"));
    row.append(el("span", "ctx", it.case));
    if (it.expect) row.append(el("span", "cexp", it.expect));
    lb.append(row);
  }
  left.append(lb);

  const right = el("div");
  right.append(el("div", "cgroup", "实际(生成的用例)"));
  const rb = el("div", "cases");
  for (const it of c.items) {
    const row = el("div", "citem");
    row.append(el("span", "cmk ok", "▸"));
    row.append(el("span", "ctx mono", it.case));
    rb.append(row);
  }
  right.append(rb);

  two.append(left, right);
  sec.append(two);
  const note = el("p", "cnote");
  note.textContent = "✓ 计划项已找到对应用例,– 未见对应。细看请在下方差异里读测试文件。";
  sec.append(note);
  return sec;
}

function relTime(iso) {
  const t = Date.parse(iso);
  if (!t) return "";
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return Math.round(s) + " 秒";
  if (s < 3600) return Math.round(s / 60) + " 分钟";
  return Math.round(s / 3600) + " 小时";
}

function artifactCard(run, stage) {
  const box = el("div", "art");
  if (!stage) { box.append(el("div", "empty", "暂无产物")); return card("产物", null, box); }
  box.append(el("div", "empty", "载入…"));
  api(`/api/runs/${run.id}/artifact?stage=${stage.kind}`).then(d => {
    box.innerHTML = "";
    if (!d.items.length) { box.append(el("div", "empty", "暂无产物")); return; }
    for (const it of d.items.slice(0, 2)) {
      box.append(el("div", "k", `${it.path} · 第 ${it.attempt_n} 次`));
      const pre = document.createElement("pre");
      pre.textContent = pretty(it.content);
      box.append(pre);
    }
  }).catch(e => { box.innerHTML = ""; box.append(el("div", "err", "载入失败:" + e.message)); });
  return card("最近产物 · " + stage.label, null, box);
}

async function act(url, btn, body) {
  btn.disabled = true;
  try { await api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) }); }
  catch (e) { alert("操作失败:" + e.message); }
  await refresh(true);
}

/* ---------- 刷新 ---------- */
function typing() {
  const a = document.activeElement;
  return a && (a.tagName === "TEXTAREA" || a.tagName === "INPUT");
}

async function refresh(force) {
  route = parseRoute();
  if (force) { sigMain = ""; sigSide = ""; }
  const live = $("#live");
  if (force) live.classList.add("busy");   // 只有用户动作才指示,轮询静默
  try {
    if (route.level === "global") await renderGlobal();
    else if (route.level === "brief") await renderBrief();
    else if (route.level === "workspace") await renderWorkspace();
    else await renderStage();
  } catch (e) {
    if (force) $("#scroll").innerHTML = `<div class="err">${esc(e.message)}</div>`;
  } finally { if (force) setTimeout(() => live.classList.remove("busy"), 260); }
}

async function poll() {
  if (typing()) return;          // 正在输入时不打扰
  route = parseRoute();
  try { const l = await api("/api/runs"); runList = l.items; renderSidebar(); } catch (e) {}
  await refresh(false);
}

/* ---------- 规格与新建 ---------- */
async function loadSpecs() {
  try {
    const { items } = await api("/api/specs");
    const sel = $("#specsel");
    if (sel) {
      sel.innerHTML = "";
      for (const s of items) { const o = el("option", null, s.name); o.value = s.name; sel.append(o); }
    }
    window.__specs = items;
  } catch (e) {}
}

window.addEventListener("hashchange", () => refresh(true));

/* 顶栏里的"新建"按钮:在工具栏里画 */
function newRunControls() {
  const wrap = el("div", "btn-group");
  const sel = el("select", "btn");
  sel.id = "specsel";
  sel.style.paddingRight = "1.4rem";
  for (const s of (window.__specs || [])) { const o = el("option", null, s.name); o.value = s.name; sel.append(o); }
  const mk = el("button", "btn primary", "新建运行");
  mk.onclick = async () => {
    const spec = sel.value; if (!spec) return;
    mk.disabled = true;
    try { const r = await api("/api/runs", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ spec }) });
      location.hash = "#/run/" + r.id; await refresh(true);
    } catch (e) { alert("创建失败:" + e.message); }
    finally { mk.disabled = false; }
  };
  const paste = el("button", "btn", "粘贴规格…");
  paste.onclick = () => $("#pasteDlg").showModal();
  const gear = el("button", "btn gear", "⚙");
  gear.title = "设置";
  gear.onclick = openSettings;
  wrap.append(sel, mk, paste, gear);
  return wrap;
}

/* 把新建控件固定挂在工具栏右端 */
const toolbarObserver = new MutationObserver(() => {
  const tb = $("#toolbar");
  if (!tb || tb.querySelector(".newrun")) return;
  const g = newRunControls();
  g.classList.add("newrun");
  const sp = tb.querySelector(".spacer");
  if (sp) tb.insertBefore(g, sp.nextSibling); else tb.append(g);
});
toolbarObserver.observe($("#toolbar"), { childList: true });

/* ---------- 设置 ---------- */
async function openSettings() {
  const d = $("#setDlg");
  let cfg;
  try { cfg = await api("/api/settings"); }
  catch (e) { alert("读不到设置:" + e.message); return; }

  $("#skey").value = "";
  $("#skey").placeholder = cfg.has_key
    ? "当前 " + cfg.key_hint + "(留空表示不修改)"
    : "sk-…";
  $("#keynote").textContent = cfg.has_key
    ? (cfg.from_env ? "目前来自 .env 文件;填写后以数据库里的为准。"
                    : "已保存在数据库里。")
    : "还没有配置 key,deepseek 引擎会直接报错。";

  for (const k of ["contract", "tests", "impl"]) {
    const sel = $("#m" + k);
    sel.innerHTML = "";
    for (const m of cfg.choices) {
      const o = el("option", null, m);
      o.value = m;
      sel.append(o);
    }
    sel.value = cfg.models[k] || cfg.choices[0];
  }
  d.showModal();
}

$("#scancel").onclick = () => $("#setDlg").close();
$("#ssave").onclick = async () => {
  const body = {
    api_key: $("#skey").value.trim(),
    model_contract: $("#mcontract").value,
    model_tests: $("#mtests").value,
    model_impl: $("#mimpl").value,
  };
  const b = $("#ssave");
  b.disabled = true;
  try {
    const r = await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    $("#setDlg").close();
    $("#engine").textContent = r.engine === "mock" ? "demo" : r.engine;
  } catch (e) {
    alert("保存失败:" + e.message);
  } finally { b.disabled = false; }
};

/* 弹层 */
const dlg = $("#pasteDlg");
$("#pcancel").onclick = () => dlg.close();
$("#psubmit").onclick = async () => {
  const name = ($("#pname").value || "").trim() || "unknown-spec";
  const text = $("#ptext").value;
  if (!text.trim()) { alert("先贴入规格正文"); return; }
  const b = $("#psubmit"); b.disabled = true;
  try {
    const r = await api("/api/runs", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, spec_text: text }) });
    dlg.close(); location.hash = "#/run/" + r.id; await refresh(true);
  } catch (e) { alert("创建失败:" + e.message); }
  finally { b.disabled = false; }
};

/* 启动 */
(async () => {
  await loadSpecs();
  await refresh(true);
  setInterval(poll, 2000);
})();

const $ = (s, r = document) => r.querySelector(s);
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const money = v => "$" + (Number(v) || 0).toFixed(3);
const escapeHtml = t => String(t == null ? "" : t)
  .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

const STAGE_LABEL = { contract: "S1 契约", tests: "S2 测试", impl: "S3 实现", verify: "S4 验证" };
const STAGE_STATE = {
  pending: "待办", running: "进行中", awaiting_review: "待审核",
  done: "已完成", failed: "失败",
};
const RUN_STATE = {
  queued: "排队", running: "运行中", awaiting_review: "等待审核",
  verifying: "验证中", succeeded: "成功", failed: "失败", cancelled: "已取消",
};
const TASK_STATE = {
  pending: "待办", running: "进行中", done: "完成",
  failed: "失败", paused: "暂停", skipped: "跳过",
};
const REASON_LABEL = {
  user_paused: "用户暂停", network: "网络异常", rate_limit: "上游限流",
  timeout: "执行超时", crash: "进程崩溃", budget: "预算耗尽",
  fatal: "不可恢复", done: "正常结束",
};
const DECISION_LABEL = {
  resume_now: "立即重启", resume_backoff: "退避后重启",
  wait_for_user: "等用户继续", give_up: "终止",
};

let currentId = null;
let detailCache = null;

async function api(path, opts) {
  const r = await fetch(path, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.status);
  return j;
}

function route() {
  const m = location.hash.match(/^#\/run\/(\w+)/);
  currentId = m ? m[1] : null;
  document.querySelectorAll(".row").forEach(n =>
    n.classList.toggle("on", n.dataset.id === currentId));
  if (!currentId) {
    $("#detail").innerHTML =
      '<div class="empty"><p>左边选一个运行,或者用上面的规格新建一个。</p>' +
      '<p class="dim">整条流水线是 契约 → 测试 → 实现 → 验证,前两个阶段会停下来等人审核。</p></div>';
    return;
  }
  loadDetail();
}

async function loadSpecs() {
  try {
    const { items } = await api("/api/specs");
    const sel = $("#spec");
    sel.innerHTML = "";
    for (const s of items) {
      const o = el("option", null, s.name);
      o.value = s.name;
      sel.append(o);
    }
    if (!items.length) {
      const o = el("option", null, "没有找到规格");
      o.disabled = true;
      sel.append(o);
    }
  } catch (e) { /* 忽略 */ }
}

async function loadRuns() {
  try {
    const { items } = await api("/api/runs");
    const box = $("#runs");
    box.innerHTML = "";
    if (!items.length) {
      box.append(el("div", "empty", "还没有运行。"));
      return;
    }
    $("#eng").textContent = items[0].engine === "mock" ? "demo 引擎" : items[0].engine;
    for (const r of items) {
      const b = el("button", "row");
      b.dataset.id = r.id;
      if (r.id === currentId) b.classList.add("on");
      b.append(el("span", "st " + r.status));
      const spec = el("span", "spec", r.spec);
      spec.title = r.id;
      b.append(spec);
      const st = r.current_stage
        ? `${STAGE_LABEL[r.current_stage] || r.current_stage} · ${money(r.spent_usd)}`
        : `${RUN_STATE[r.status] || r.status} · ${money(r.spent_usd)}`;
      b.append(el("span", "stage", st));
      b.onclick = () => { location.hash = "#/run/" + r.id; };
      box.append(b);
    }
  } catch (e) { /* 忽略一次失败 */ }
}

async function loadDetail() {
  if (!currentId) return;
  let d;
  try {
    d = await api("/api/runs/" + currentId);
  } catch (e) {
    $("#detail").innerHTML = '<div class="err">读不到这个运行:' + e.message + "</div>";
    return;
  }
  detailCache = d;
  renderDetail(d);
}

function renderDetail(d) {
  const r = d.run;
  const root = $("#detail");
  const scrollTL = $(".tl") ? $(".tl").scrollTop : 0;
  root.innerHTML = "";

  // 头部
  const head = el("div", "rhead");
  const left = el("div");
  left.append(el("h1", null, r.id));
  const meta = el("div", "meta");
  meta.innerHTML =
    `<span class="tag ${r.status}">${RUN_STATE[r.status] || r.status}</span>` +
    `规格 ${r.spec} · 引擎 ${r.engine} · 已花 ${money(r.spent_usd)} / 预算 ${money(r.budget_usd)}` +
    (r.escalations ? ` · 已升级 ${r.escalations} 次` : "");
  left.append(meta);
  head.append(left);

  const acts = el("div", "actions");
  const live = ["queued", "running", "awaiting_review"].includes(r.status);
  if (r.paused) {
    const rs = el("button", "primary", "继续");
    rs.onclick = async () => {
      rs.disabled = true;
      await api(`/api/runs/${r.id}/resume`, { method: "POST", body: "{}" });
      loadDetail(); loadRuns();
    };
    acts.append(rs);
  } else if (live) {
    const p = el("button", "ghost", "暂停");
    p.onclick = async () => {
      p.disabled = true;
      await api(`/api/runs/${r.id}/pause`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ detail: "在界面上手动暂停" }),
      });
      loadDetail(); loadRuns();
    };
    acts.append(p);
  }
  if (live) {
    const c = el("button", "ghost", "取消运行");
    c.onclick = async () => {
      c.disabled = true;
      await api(`/api/runs/${r.id}/cancel`, { method: "POST", body: "{}" });
      loadDetail(); loadRuns();
    };
    acts.append(c);
  }
  head.append(acts);
  root.append(head);

  if (r.paused) {
    const banner = el("div", "banner");
    banner.innerHTML = `<b>已暂停</b> · ${escapeHtml(r.pause_reason || "用户主动暂停")}` +
      `<span class="dim">　状态管理 agent 不会自动重启它,点「继续」才从任务树断点处续跑。</span>`;
    root.append(banner);
  }

  if (r.error) {
    const e = el("div", "err", r.error);
    root.append(e);
  }

  // 阶段条
  const strip = el("div", "strip");
  for (const s of d.stages) {
    const card = el("div", "sc " + s.status);
    card.append(el("div", "k", s.label + " · " + (STAGE_STATE[s.status] || s.status)));
    const v = el("div", "v");
    const tries = s.attempts.length;
    v.textContent = tries
      ? `第 ${tries} 次尝试 · ${s.attempts[tries - 1].status}`
      : "尚未开始";
    card.append(v);
    if (tries) {
      const hist = el("div", "hist");
      for (const a of s.attempts) {
        const i = el("span", "ai " + a.status);
        i.title = `第 ${a.n} 次 · ${a.status}` +
          (a.tokens_in ? ` · ${a.tokens_in}→${a.tokens_out} tok` : "") +
          (a.cost_usd ? ` · ${money(a.cost_usd)}` : "") +
          (a.summary ? "\n" + a.summary : "");
        hist.append(i);
      }
      card.append(hist);
    }
    strip.append(card);
  }
  root.append(strip);

  // 运行信息
  const kv = el("div", "kv panel");
  const spentPct = Math.min(100, (r.spent_usd / Math.max(r.budget_usd, 0.001)) * 100);
  kv.innerHTML =
    `<dt>规格</dt><dd>${escapeHtml(r.spec)}</dd>` +
    `<dt>引擎</dt><dd>${escapeHtml(r.engine)}${r.engine === "mock" ? " · demo 产物" : ""}</dd>` +
    `<dt>创建</dt><dd>${escapeHtml(r.created_at)}</dd>` +
    `<dt>预算</dt><dd>${money(r.spent_usd)} / ${money(r.budget_usd)}` +
    `<div class="bar"><i style="width:${spentPct.toFixed(1)}%"></i></div></dd>` +
    (d.tasks && d.tasks.length
      ? `<dt>任务树</dt><dd>${d.tasks.filter(t => t.status === "done").length} / ${d.tasks.length} 节点完成</dd>`
      : "");
  root.append(kv);

  // 两栏
  const cols = el("div", "cols");

  const tlPanel = el("div", "panel");
  const totals = summarize(d.events);
  const tlHead = el("h2", null, "时间线");
  tlHead.append(el("span", "hsum",
    `${d.events.length} 条 · 模型 ${totals.model} 次 · 工具 ${totals.tool} 次 · ` +
    `${fmtMs(totals.ms)} · ${fmtTok(totals.tin, totals.tout)} · ${money(totals.cost)}`));
  tlPanel.append(tlHead);
  const tl = el("div", "tl");
  for (const ev of d.events) {
    const row = el("div", "ev " + ev.type);
    row.append(el("span", "t", (ev.ts || "").slice(11, 19)));
    const body = el("div");
    const h = el("div", "h");
    h.append(document.createTextNode(ev.title));
    body.append(h);
    const mets = metricChips(ev);
    if (mets) body.append(mets);
    if (ev.detail) body.append(el("div", "d", ev.detail));
    row.append(body);
    tl.append(row);
  }
  tlPanel.append(tl);
  tl.scrollTop = scrollTL;
  cols.append(tlPanel);

  // 右栏:审核 / 产物
  const side = el("div");
  const awaiting = d.stages.find(s => s.status === "awaiting_review");
  if (awaiting) {
    side.append(reviewPanel(r, awaiting));
  } else {
    const last = [...d.stages].reverse().find(s => s.status === "done");
    if (last) side.append(artifactPanel(r, last));
  }
  cols.append(side);
  root.append(cols);

  root.append(agentsPanel(d));

  const bot = el("div", "botgrid");
  bot.append(taskPanel(d));
  bot.append(lifecyclePanel(d));
  root.append(bot);
}

function fmtMs(ms) {
  if (ms == null) return "—";
  if (ms < 1000) return ms + " ms";
  const s = ms / 1000;
  if (s < 60) return s.toFixed(1) + " s";
  const m = Math.floor(s / 60);
  return m + " min " + Math.round(s - m * 60) + " s";
}
function fmtTok(tin, tout) {
  if (!tin && !tout) return "— token";
  const k = n => n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n || 0);
  return `${k(tin)}→${k(tout)} token`;
}

function summarize(events) {
  const t = { model: 0, tool: 0, ms: 0, tin: 0, tout: 0, cost: 0 };
  for (const e of events) {
    if (e.type === "model") t.model++;
    if (e.type === "tool") t.tool++;
    t.ms += e.duration_ms || 0;
    t.tin += e.tokens_in || 0;
    t.tout += e.tokens_out || 0;
    t.cost += e.cost_usd || 0;
  }
  return t;
}

function metricChips(ev) {
  const parts = [];
  if (ev.duration_ms != null) parts.push(["耗时", fmtMs(ev.duration_ms)]);
  if (ev.tokens_in || ev.tokens_out) {
    parts.push(["入", String(ev.tokens_in || 0)]);
    parts.push(["出", String(ev.tokens_out || 0)]);
  }
  if (ev.cost_usd) parts.push(["成本", money(ev.cost_usd)]);
  if (!parts.length) return null;
  const row = el("div", "mets");
  for (const [k, v] of parts) {
    const c = el("span", "met");
    c.append(el("span", "mk", k));
    c.append(el("span", "mv", v));
    row.append(c);
  }
  return row;
}

function agentsPanel(d) {
  const p = el("div", "panel");
  p.append(el("h2", null, "agent 指标"));
  const grid = el("div", "agents");
  for (const a of (d.agents || [])) {
    const card = el("div", "ac " + a.kind + (a.key === "statemgr" ? " sm" : ""));
    const top = el("div", "act");
    top.append(el("span", "an", a.label));
    if (a.kind === "statemgr") {
      top.append(el("span", "abadge", "无模型调用"));
    } else {
      top.append(el("span", "abadge", `${a.model_calls} 模型 / ${a.tool_calls} 工具`));
    }
    card.append(top);

    const rows = el("dl", "am");
    if (a.kind === "statemgr") {
      rows.innerHTML =
        `<dt>观察</dt><dd>${a.observe}</dd>` +
        `<dt>归因</dt><dd>${a.classify}</dd>` +
        `<dt>决策</dt><dd>${a.decide}</dd>` +
        `<dt>执行</dt><dd>${a.act}</dd>` +
        `<dt>耗时</dt><dd>${fmtMs(a.ms || 0)}</dd>`;
    } else {
      rows.innerHTML =
        `<dt>耗时</dt><dd>${fmtMs(a.ms)}</dd>` +
        `<dt>token</dt><dd>${fmtTok(a.tokens_in, a.tokens_out)}</dd>` +
        `<dt>成本</dt><dd>${money(a.cost_usd)}</dd>` +
        `<dt>事件</dt><dd>${a.events}</dd>`;
    }
    card.append(rows);
    if (a.kind === "statemgr") {
      const seen = a.by_reason || {};
      const cap = el("div", "caps-list");
      cap.append(el("div", "capl", "可识别的停机原因"));
      const keys = ["user_paused", "network", "rate_limit", "crash",
                    "timeout", "budget", "fatal"];
      for (const k of keys) {
        const n = seen[k] || 0;
        const row = el("div", "caprow" + (n ? " hit" : ""));
        row.append(el("span", "chip " + k, REASON_LABEL[k] || k));
        row.append(el("span", "capn", n ? n + " 次" : "0"));
        cap.append(row);
      }
      card.append(cap);
      if (a.decision) {
        const dec = el("div", "adec");
        dec.append(el("span", "dec " + a.decision, "最近决策 → " +
          (DECISION_LABEL[a.decision] || a.decision)));
        card.append(dec);
      }
    }
    p.append(grid);
    grid.append(card);
  }
  p.append(grid);
  return p;
}

function taskPanel(d) {
  const p = el("div", "panel");
  const done = d.tasks.filter(t => t.status === "done").length;
  p.append(el("h2", null, `任务树 · ${done}/${d.tasks.length} 完成`));
  const box = el("div", "tree");
  if (!d.tasks.length) { box.textContent = "还没有任务树。"; p.append(box); return p; }
  const byCode = new Map(d.tasks.map(t => [t.code, t]));
  for (const t of d.tasks) {
    const root0 = !t.parent_id;
    const row = el("div", "tn" + (root0 ? " root" : ""));
    row.style.paddingLeft = root0 ? ".7rem" : "1.9rem";
    row.append(el("span", "code", t.code));
    const dot = el("span", "st " + t.status);
    row.append(dot);
    row.append(el("span", "ttl", t.title));
    if (t.note) {
      const n = el("span", "note", t.note);
      n.title = t.note;
      row.append(n);
    }
    row.append(el("span", "ts", TASK_STATE[t.status] || t.status));
    box.append(row);
  }
  p.append(box);
  return p;
}

function lifecyclePanel(d) {
  const p = el("div", "panel");
  p.append(el("h2", null, `状态管理日志 · ${d.lifecycle.length} 条`));
  const box = el("div", "life");
  if (!d.lifecycle.length) {
    box.append(el("p", "dim", "还没有记录。系统启动接管未完成状态、或阶段出错时,这里会出现归因与决策。"));
    p.append(box);
    return p;
  }
  for (const r of d.lifecycle) {
    const row = el("div", "lc");
    row.append(el("span", "t", (r.ts || "").slice(11, 19)));
    const body = el("div");
    const head = el("div", "h");
    head.append(el("span", "actor", r.actor));
    if (r.reason) {
      const b = el("span", "chip " + r.reason, REASON_LABEL[r.reason] || r.reason);
      head.append(b);
    }
    if (r.decision) {
      head.append(el("span", "dec " + r.decision, "→ " + (DECISION_LABEL[r.decision] || r.decision)));
    }
    body.append(head);
    if (r.detail) body.append(el("div", "d", r.detail));
    if (r.rationale) body.append(el("div", "rt", r.rationale));
    if (r.duration_ms != null) {
      const m = el("div", "mets");
      const c = el("span", "met");
      c.append(el("span", "mk", "归因+决策耗时"));
      c.append(el("span", "mv", fmtMs(r.duration_ms)));
      m.append(c);
      body.append(m);
    }
    row.append(body);
    box.append(row);
  }
  p.append(box);
  return p;
}

function reviewPanel(run, stage) {
  const p = el("div", "panel");
  p.append(el("h2", null, "人工审核 · " + stage.label));
  const box = el("div", "reviewbox");

  const note = el("p", "dim");
  note.style.margin = "0 0 .5rem";
  note.textContent = "下面是本阶段产物与上一次尝试的差异。批准后进入下一阶段;打回时写的意见会带进下一轮上下文。";
  box.append(note);

  const diffBox = el("div", "diff");
  diffBox.textContent = "载入差异…";
  box.append(diffBox);

  api(`/api/runs/${run.id}/diff?stage=${stage.kind}`).then(diff => {
    diffBox.innerHTML = "";
    if (!diff.unified) {
      diffBox.append(el("span", "ln", diff.old == null
        ? "(这是第一轮,没有可对比的上一轮)"
        : "(两轮产物相同)"));
      if (diff.new) {
        for (const ln of diff.new.split("\n").slice(0, 60)) {
          diffBox.append(el("span", "ln", ln));
        }
      }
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
  ta.placeholder = "打回意见(批准可以留空)。这段文字会作为 review_note 进入下一轮上下文。";
  box.append(ta);

  const acts = el("div", "actions");
  const ok = el("button", "approve", "批准");
  const no = el("button", "reject", "打回");
  const send = async (decision) => {
    ok.disabled = no.disabled = true;
    try {
      await api(`/api/runs/${run.id}/stages/${stage.seq}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision, note: ta.value.trim() }),
      });
    } catch (e) { alert("提交失败:" + e.message); }
    loadDetail(); loadRuns();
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
  p.append(el("h2", null, "最近产物 · " + stage.label));
  const box = el("div", "art");
  box.textContent = "载入…";
  api(`/api/runs/${run.id}/artifact?stage=${stage.kind}`)
    .then(d => {
      box.innerHTML = "";
      if (!d.items.length) { box.textContent = "这个阶段还没有产物。"; return; }
      for (const it of d.items.slice(0, 2)) {
        const head = el("div", "k");
        head.style.fontFamily = "var(--mono)";
        head.style.fontSize = ".7rem";
        head.style.color = "var(--dim)";
        head.style.marginBottom = ".3rem";
        head.textContent = it.path + " · 第 " + it.attempt_n + " 次尝试";
        box.append(head);
        const pre = document.createElement("pre");
        pre.textContent = pretty(it.content);
        box.append(pre);
      }
    })
    .catch(e => { box.textContent = "产物载入失败:" + e.message; });
  p.append(box);
  return p;
}

function pretty(text) {
  if (!text) return "";
  try {
    const j = JSON.parse(text);
    const s = JSON.stringify(j, null, 2);
    return s.length > 4000 ? s.slice(0, 4000) + "\n…" : s;
  } catch { return text.length > 4000 ? text.slice(0, 4000) + "\n…" : text; }
}

$("#create").onclick = async () => {
  const spec = $("#spec").value;
  if (!spec) return;
  const b = $("#create");
  b.disabled = true;
  try {
    const r = await api("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ spec }),
    });
    location.hash = "#/run/" + r.id;
    await loadRuns();
    loadDetail();
  } catch (e) {
    alert("创建失败:" + e.message);
  } finally { b.disabled = false; }
};

// ---- 粘贴规格 ----
const dlg = $("#pasteDlg");
$("#paste").onclick = () => {
  $("#pname").value = "unknown-spec";
  $("#ptext").value = "";
  dlg.showModal();
};
$("#pcancel").onclick = () => dlg.close();
$("#psubmit").onclick = async () => {
  const name = ($("#pname").value || "").trim() || "unknown-spec";
  const text = $("#ptext").value;
  if (!text.trim()) { alert("先把规格正文贴进来。"); return; }
  const b = $("#psubmit");
  b.disabled = true;
  try {
    const r = await api("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, spec_text: text }),
    });
    dlg.close();
    location.hash = "#/run/" + r.id;
    await loadRuns();
    loadDetail();
  } catch (e) {
    alert("创建失败:" + e.message);
  } finally { b.disabled = false; }
};

window.addEventListener("hashchange", route);
loadSpecs();
loadRuns();
route();
setInterval(() => { loadRuns(); if (currentId) loadDetail(); }, 1600);

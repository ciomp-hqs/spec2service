const $ = (s, r = document) => r.querySelector(s);
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const money = v => "$" + (Number(v) || 0).toFixed(3);

const STAGE_LABEL = { contract: "S1 契约", tests: "S2 测试", impl: "S3 实现", verify: "S4 验证" };
const STAGE_STATE = {
  pending: "待办", running: "进行中", awaiting_review: "待审核",
  done: "已完成", failed: "失败",
};
const RUN_STATE = {
  queued: "排队", running: "运行中", awaiting_review: "等待审核",
  verifying: "验证中", succeeded: "成功", failed: "失败", cancelled: "已取消",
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
  if (["queued", "running", "awaiting_review"].includes(r.status)) {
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
    strip.append(card);
  }
  root.append(strip);

  // 两栏
  const cols = el("div", "cols");

  const tlPanel = el("div", "panel");
  tlPanel.append(el("h2", null, `时间线 · ${d.events.length} 条事件`));
  const tl = el("div", "tl");
  for (const ev of d.events) {
    const row = el("div", "ev " + ev.type);
    row.append(el("span", "t", (ev.ts || "").slice(11, 19)));
    const body = el("div");
    const h = el("div", "h", ev.title);
    const extra = [];
    if (ev.duration_ms != null) extra.push(ev.duration_ms + " ms");
    if (ev.tokens_in) extra.push(`${ev.tokens_in}→${ev.tokens_out} tok`);
    if (ev.cost_usd) extra.push(money(ev.cost_usd));
    if (extra.length) h.append(el("span", "m", extra.join(" · ")));
    body.append(h);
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

// Lore Studio scripts: write from an idea, review every line against its sources, approve.
const LS_KIND = { hook: "Hook", fact: "Fact", theory: "Theory", quote: "Quote", opinion: "Opinion" };
const LS_CHECK = {
  ok: ["Checked", "var(--good)"], partly: ["Partly supported", "var(--accent2)"], no: ["Not supported", "var(--bad)"],
  edited: ["Changed", "var(--blue)"], unchecked: ["Not checked", "var(--muted)"],
};

async function lsLoad() {
  if (!LS.game) { LS.scripts = []; return; }
  if (!LS.styles) LS.styles = await api("/v1/lore/styles").catch(() => []);
  LS.scripts = await api(`/v1/lore/${LS.game}/scripts`).catch(() => []);
  if (LS.script) LS.script = await api(`/v1/lore/scripts/${LS.script.id}`).catch(() => null);
}
function lsBusy() { return LS.script?.status === "writing" || (LS.scripts || []).some(s => s.status === "writing"); }
function lsFor(ideaId) { return (LS.scripts || []).find(s => s.idea_id === ideaId); }

async function lsNew(ideaId) {
  const have = lsFor(ideaId);
  if (have) return lsOpen(have.id);
  const def = localStorage.getItem("sphura_lore_style") || "storyteller";
  const body = `<div class="lsstyles">${LS.styles.map(s => `<label class="lsstyle"><input type="radio" name="lsst" value="${s.id}" ${s.id === def ? "checked" : ""}>
    <div><b>${esc(s.label)}</b><div class="small muted">${esc(s.how)}</div></div></label>`).join("")}</div>
    <div class="small faint" style="margin-top:8px">The AI writes from the idea's sources, then checks each line against them. Takes about a minute.</div>`;
  let pick = def;
  const watch = e => { if (e.target.name === "lsst") pick = e.target.value; };
  document.addEventListener("change", watch);
  const ok = await askBox({ title: "Write the narration", body, ok: "Write script" });
  document.removeEventListener("change", watch);
  if (!ok) return;
  localStorage.setItem("sphura_lore_style", pick);
  try {
    LS.script = await api(`/v1/lore/${LS.game}/scripts`, { method: "POST", body: { idea_id: ideaId, style: pick } });
    LS.tab = "scripts"; loreLoad();
  } catch (e) { toast(e.message); }
}
async function lsOpen(id) {
  try { LS.script = await api(`/v1/lore/scripts/${id}`); LS.tab = "scripts"; loreHead(); loreBody(); } catch (e) { toast(e.message); }
}

function lsBody(el) {
  if (LS.script) return lsEditor(el, LS.script);
  const list = LS.scripts || [];
  if (!list.length) {
    el.innerHTML = `<div class="empty"><b>No scripts yet</b>Pick a story idea and press <b>Write script</b>. Every line is checked against the sources before you approve it.
      <div class="row"><button class="primary" onclick="loreTab('ideas')">${ic("spark")} See story ideas</button></div></div>`;
    return;
  }
  const st = s => s.status === "approved" ? `<span class="badge b-lic">Approved</span>` : s.status === "writing" ? `<span class="badge"><span class="spin"></span> Writing</span>`
    : s.status === "failed" ? `<span class="badge b-bad">Failed</span>` : `<span class="badge b-warn">${s.open_issues.length ? `${s.open_issues.length} to review` : "Ready to approve"}</span>`;
  el.innerHTML = `<div class="lib">${list.map(s => `<div class="lrow" style="cursor:pointer" tabindex="0" onclick="lsOpen('${s.id}')" onkeydown="if(event.key==='Enter')lsOpen('${s.id}')">
    <div class="grow" style="min-width:0"><div class="name">${esc(s.title)}</div>
    <div class="small faint">${esc((LS.styles.find(x => x.id === s.style) || {}).label || s.style)} · ~${Math.round(s.seconds)} s · ${new Date(s.updated_at).toLocaleString()}</div></div>${st(s)}</div>`).join("")}</div>`;
}

function lsEditor(el, s) {
  const back = `<button class="ghost small" onclick="LS.script=null;loreBody()">${ic("back")} All scripts</button>`;
  if (s.status === "writing") {
    el.innerHTML = `${back}<div class="card" style="margin-top:10px"><span class="spin"></span> <b>Writing “${esc(s.title)}”</b>
      <div class="small muted" style="margin-top:6px">Writing from ${Object.keys(s.passages).length} sources, then checking each line against them. About a minute.</div></div>`;
    return;
  }
  if (s.status === "failed") {
    el.innerHTML = `${back}<div class="card row" style="margin-top:10px"><div class="grow"><b class="err">The script couldn't be written</b><div class="small err">${esc(s.error || "")}</div></div>
      <button onclick="lsRestyle('${s.style}')">${ic("refresh")} Try again</button><button class="ghost" onclick="lsDelete()">Delete</button></div>`;
    return;
  }
  const P = s.passages, num = Object.fromEntries(s.idea.passages.map((p, k) => [p, k + 1]));
  const tgt = s.target_s, secs = s.seconds, off = secs < tgt * 0.75 || secs > tgt * 1.25;
  const styleSel = `<select style="width:auto" title="Rewrites the whole script in another style" onchange="lsRestyle(this.value)">${LS.styles.map(x => `<option value="${x.id}" ${x.id === s.style ? "selected" : ""}>${esc(x.label)}</option>`).join("")}</select>`;
  const head = `<div class="row" style="margin-bottom:10px">${back}<span class="grow"></span>${styleSel}
      <button class="ghost small danger" onclick="lsDelete()">Delete</button></div>
    <div class="card lshead"><input class="lstitle" value="${esc(s.title)}" maxlength="100" aria-label="Title" onchange="lsSave({ title: this.value })">
      <div class="row small" style="gap:14px;margin-top:6px">
        <span class="${off ? "" : "muted"}" style="${off ? "color:var(--accent2)" : ""}" title="At a normal narration pace, before the voice speed setting">${s.words} words · ~${Math.round(secs)} s spoken (aim ${tgt} s)</span>
        <span class="muted">From: ${esc(s.idea.title)}</span><span class="grow"></span>
        ${s.status === "approved" ? `<span class="badge b-lic">${ic("check")} Approved</span>` : s.open_issues.length ? `<span class="badge b-warn">${s.open_issues.length} line${s.open_issues.length > 1 ? "s" : ""} to review</span>` : `<span class="badge b-lic">All lines checked</span>`}
      </div></div>`;
  const lines = s.segments.map((x, i) => lsLine(x, i, s, num)).join("");
  const foot = `<div class="row" style="margin-top:12px;gap:8px">
      <button class="ghost small" onclick="lsAdd(${s.segments.length})">${ic("plus")} Add line</button><span class="grow"></span>
      <button onclick="lsCheck(this)" title="Checks every changed line against its sources">${ic("refresh")} Check again</button>
      <button class="primary" ${s.can_approve && s.status !== "approved" ? "" : "disabled"} onclick="lsApprove(this)"
        title="${s.status === "approved" ? "Already approved" : s.can_approve ? "Lock the script for voice and render" : "Fix or keep every flagged line first"}">${ic("check")} Approve script</button></div>
    <div class="small faint" style="margin-top:6px">Approved scripts are what Phase 3 voices and cuts. Editing a line after approval sends it back to review.</div>`;
  const srcs = `<details class="lssrcs" style="margin-top:16px"><summary class="small muted">Sources (${s.idea.passages.length})</summary><div class="srcs" style="margin-top:8px">
    ${s.idea.passages.map(p => P[p]).filter(Boolean).map(p => `<div class="src" id="lsrc-${p.id}"><b>[${num[p.id]}]</b> <span class="badge ${p.kind === "theory" ? "b-warn" : p.kind === "myth" ? "b-strong" : ""}">${LORE_KIND[p.kind] || p.kind}</span>
      <span>${esc(p.text)}</span><div class="faint"><a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.site)}: ${esc(p.page)}</a> › ${esc(p.section)} · ${esc(p.license)}</div></div>`).join("")}</div></details>`;
  el.innerHTML = head + `<div class="lslines">${lines}</div>` + foot + srcs;
}

function lsLine(x, i, s, num) {
  const [label, col] = LS_CHECK[x.check.status] || LS_CHECK.unchecked;
  const flagged = !["ok"].includes(x.check.status);
  const cites = x.sources.map(p => `<span class="lscite"><a href="#" title="${esc(s.passages[p]?.text || "")}" onclick="lsJump('${p}');return false">[${num[p] ?? "?"}]</a><button class="ghost" aria-label="Remove source ${num[p]}" title="Remove this source" onclick="lsSrc(${i},'${p}',false)">×</button></span>`).join("");
  const scenes = x.scenes.map(id => s.scenes[id]).filter(Boolean);
  const free = s.idea.passages.filter(p => !x.sources.includes(p));
  const pickSrc = free.length ? `<select class="lssel" aria-label="Add a source" onchange="lsSrc(${i},this.value,true)"><option value="">+ Source</option>${free.map(p => `<option value="${p}">[${num[p]}] ${esc((s.passages[p]?.text || "").slice(0, 70))}</option>`).join("")}</select>` : "";
  return `<div class="lsline ${flagged ? "flag" : ""}" style="--c:${col}">
    <div class="row" style="gap:6px">
      <span class="faint small" style="width:18px">${i + 1}</span>
      <select class="lskind" aria-label="Line type" onchange="lsEdit(${i},{ kind: this.value })">${Object.entries(LS_KIND).map(([k, l]) => `<option value="${k}" ${x.kind === k ? "selected" : ""}>${l}</option>`).join("")}</select>
      <span class="lsck" title="${esc(x.check.note)}">${label}</span>${x.owner === "user" ? `<span class="badge">Yours</span>` : ""}
      <span class="grow"></span>
      <button class="ghost icon" data-tip="Rewrite this line with AI" onclick="lsRewrite(${i},this)">${ic("spark")}</button>
      <button class="ghost icon" data-tip="Remove line" onclick="lsRemove(${i})">${ic("x")}</button></div>
    <textarea class="lstext" rows="2" aria-label="Line ${i + 1}" onchange="lsEdit(${i},{ text: this.value })">${esc(x.text)}</textarea>
    <div class="row small" style="gap:8px">${cites || (["hook", "opinion", "quote"].includes(x.kind) ? "" : `<span style="color:var(--bad)">No source</span>`)}
      ${["fact", "theory"].includes(x.kind) ? pickSrc : ""}
      ${scenes.length ? `<span class="faint">Shows ${scenes.map(c => `<a href="#" onclick="lorePreview(null, LS.script.scenes['${c.id}']);return false">${hms(c.start_s)}</a>`).join(", ")}</span>` : ""}
      <span class="grow"></span>${flagged ? `<span class="small" style="color:${col}">${esc(x.check.note)}</span>
      ${["partly", "no"].includes(x.check.status) ? `<label class="small" title="You read the sources and the line is right"><input type="checkbox" ${x.keep ? "checked" : ""} onchange="lsEdit(${i},{ keep: this.checked }, true)"> Keep it</label>` : ""}` : ""}</div>
  </div>`;
}

function lsSegs() { return LS.script.segments.map(x => ({ ...x })); }
async function lsSave(patch) {
  try { LS.script = await api(`/v1/lore/scripts/${LS.script.id}`, { method: "PATCH", body: patch }); loreBody(); lsRefreshList(); }
  catch (e) { toast(e.message); }
}
function lsRefreshList() { api(`/v1/lore/${LS.game}/scripts`).then(r => { LS.scripts = r; loreHead(); }).catch(() => {}); }
function lsEdit(i, change, keepOnly) {
  const segs = lsSegs(); Object.assign(segs[i], change);
  if (!keepOnly) segs[i].keep = false;
  lsSave({ segments: segs });
}
function lsSrc(i, p, add) {
  if (!p) return;
  const cur = LS.script.segments[i].sources;
  lsEdit(i, { sources: add ? [...cur, p] : cur.filter(x => x !== p) });
}
async function lsRemove(i) {
  if (!await askBox({ title: "Remove this line?", body: esc(LS.script.segments[i].text), ok: "Remove", danger: true })) return;
  const s = lsSegs(); s.splice(i, 1); lsSave({ segments: s });
}
function lsAdd(i) {
  const s = lsSegs(); s.splice(i, 0, { id: "", text: "New line: say what happens.", kind: "opinion", sources: [], scenes: [] });
  lsSave({ segments: s });
}
function lsJump(p) { const d = $(".lssrcs"); if (d) d.open = true; $("#lsrc-" + p)?.scrollIntoView({ behavior: "smooth", block: "center" }); }
async function lsRewrite(i, btn) {
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span>`;
  try { LS.script = await api(`/v1/lore/scripts/${LS.script.id}/lines/${LS.script.segments[i].id}/rewrite`, { method: "POST", body: { hint: "" } }); }
  catch (e) { toast(e.message); }
  loreBody();
}
async function lsCheck(btn) {
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Checking…`;
  try { LS.script = await api(`/v1/lore/scripts/${LS.script.id}/check`, { method: "POST" }); } catch (e) { toast(e.message); }
  loreBody(); lsRefreshList();
}
async function lsApprove(btn) {
  btn.disabled = true;
  try { LS.script = await api(`/v1/lore/scripts/${LS.script.id}/approve`, { method: "POST" }); toast("Script approved"); } catch (e) { toast(e.message); }
  loreBody(); lsRefreshList();
}
async function lsRestyle(style) {
  const lbl = (LS.styles.find(x => x.id === style) || {}).label || style;
  if (LS.script.status !== "failed" && !await askBox({ title: `Rewrite as “${lbl}”?`, body: "The whole script is written again in this style. Your edited lines are replaced too.", ok: "Rewrite" })) { loreBody(); return; }
  try { LS.script = await api(`/v1/lore/scripts/${LS.script.id}`, { method: "PATCH", body: { style } }); loreLoad(); } catch (e) { toast(e.message); }
}
async function lsDelete() {
  if (!await askBox({ title: "Delete this script?", body: "The story idea stays; you can write a new script from it.", ok: "Delete", danger: true })) return;
  try { await api(`/v1/lore/scripts/${LS.script.id}`, { method: "DELETE" }); LS.script = null; loreLoad(); } catch (e) { toast(e.message); }
}

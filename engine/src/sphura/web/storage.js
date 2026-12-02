// SPHURA Storage Manager (loaded before the main script; shares its globals)
const SM = { cat: "", q: "", sort: "size", limit: 100, timer: null, data: null, sel: new Map(), open: "" };
const SM_COLORS = { footage: "#4a6890", downloads: "#6f8fb5", renders: "#5f8a6c", exports: "#3f6f5e", music_ai: "#8a74a8",
  voice: "#a6784b", drafts: "#b39245", proxy: "#b8714a", analysis: "#8a8478", thumbs: "#7d9a5a", temp: "#b85c52",
  music_lib: "#9a6a8a", models: "#5c6470", app: "#4f4a43" };

function smSize(b) {
  if (b == null) return "—";
  if (b >= 1e9) return (b / 1e9).toFixed(b >= 1e10 ? 1 : 2) + " GB";
  if (b >= 1e6) return (b / 1e6).toFixed(b >= 1e7 ? 0 : 1) + " MB";
  if (b >= 1e3) return Math.round(b / 1e3) + " KB";
  return b + " B";
}
function smDate(t) { return t ? new Date(t * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "—"; }

async function showStorage() {
  if (!edLeaveOk()) return;
  nav("storage"); rlStop(); leaveDownloads();
  stopPolling(); state.project = null; loadProjects();
  history.replaceState(null, "", "#storage");
  $("#main").innerHTML = `<div class="row"><div class="grow"><h1>Storage</h1>
      <div class="sub" style="margin:0">How much space SPHURA uses on this PC, and what it's for. Sizes come from the files on disk.</div></div>
      <div id="smscan" class="row small"></div></div><div id="smbody" style="margin-top:16px"></div>`;
  const st = await smLoad();
  if (st && st.status === "idle") smScan();
}
async function smLoad() {
  clearTimeout(SM.timer);
  try { SM.data = await api("/v1/storage"); } catch (e) { $("#smbody").innerHTML = `<div class="card err">${esc(e.message)}</div>`; return null; }
  smDraw();
  if (SM.data.status === "running" && location.hash === "#storage") SM.timer = setTimeout(smLoad, 700);
  return SM.data;
}
async function smScan() { try { SM.data = await api("/v1/storage/scan", { method: "POST" }); smDraw(); SM.timer = setTimeout(smLoad, 500); } catch (e) { toast(e.message); } }
async function smCancel() { try { await api("/v1/storage/scan/cancel", { method: "POST" }); } catch (e) { toast(e.message); } }

function smDraw() {
  const d = SM.data, scan = $("#smscan"), body = $("#smbody"); if (!d || !scan) return;
  const running = d.status === "running";
  scan.innerHTML = running
    ? `<span class="spin"></span><span>Scanning… ${d.files.toLocaleString()} files · ${smSize(d.bytes)}</span><button class="ghost small" onclick="smCancel()">Cancel</button>`
    : `${d.finished_at ? `<span class="faint">Scanned ${new Date(d.finished_at).toLocaleString()}${d.cached ? " (saved results)" : ""}</span>` : ""}
       <button onclick="smScan()">${ic("refresh")} Rescan</button>`;
  if (running && !d.summary) {
    body.innerHTML = `<div class="card"><div class="small muted">Looking through SPHURA's folders…</div>
      <div class="small faint" style="margin-top:6px;word-break:break-all">${esc(d.current || "")}</div></div>`;
    return;
  }
  if (d.status === "failed") { body.innerHTML = `<div class="card err">The scan failed: ${esc(d.error)}. <button class="small" onclick="smScan()">Try again</button></div>`; return; }
  if (!d.summary) { body.innerHTML = `<div class="empty"><b>Not scanned yet</b><div class="row"><button class="primary" onclick="smScan()">Scan now</button></div></div>`; return; }
  const s = d.summary, cats = s.categories;
  const bar = cats.filter(c => c.bytes > 0).map(c => `<i style="flex:${c.bytes};background:${SM_COLORS[c.id]}" title="${esc(c.label)}: ${smSize(c.bytes)}"></i>`).join("");
  body.innerHTML = `
    ${d.status === "cancelled" ? `<div class="card small" style="border-color:var(--accent2)">Scan cancelled: these are the last complete results.</div>` : ""}
    <div class="card smover"><div class="row" style="align-items:flex-end">
        <div><div class="small muted">SPHURA uses</div><div class="smtotal">${smSize(s.bytes)}</div>
          <div class="small faint">${s.files.toLocaleString()} files in ${s.roots.length} places</div></div><div class="grow"></div>
        ${d.errors ? `<div class="small" style="color:var(--accent2)" title="${esc((d.error_paths || []).join("\n"))}">${d.errors} item${d.errors > 1 ? "s" : ""} couldn't be read (in use or no access)</div>` : ""}</div>
      <div class="smbar" role="img" aria-label="Storage by category">${bar}</div>
      <div class="smlegend">${cats.map(c => `<button class="smleg ${SM.cat === c.id ? "on" : ""}" onclick="smPick('${c.id}')"><i style="background:${SM_COLORS[c.id]}"></i>${esc(c.label)} <b>${smSize(c.bytes)}</b></button>`).join("")}</div>
      <details class="small" style="margin-top:10px"><summary class="muted">Folders scanned</summary>
        <ul class="smroots">${s.roots.map(r => `<li><span class="faint">${esc(r.label)}:</span> ${esc(r.path)}</li>`).join("")}<li><span class="faint">Recordings:</span> wherever your streams' recordings are</li></ul></details></div>
    <div class="smcats">${cats.map(c => `<div class="card smcat ${SM.cat === c.id ? "on" : ""}" role="button" tabindex="0" aria-pressed="${SM.cat === c.id}" onclick="smPick('${c.id}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();smPick('${c.id}')}">
        <div class="row"><i class="smdot" style="background:${SM_COLORS[c.id]}"></i><b class="grow">${esc(c.label)}</b><b>${smSize(c.bytes)}</b></div>
        <div class="small muted" style="margin-top:4px">${esc(c.about)}</div>
        <div class="small faint" style="margin-top:6px">${c.files.toLocaleString()} file${c.files === 1 ? "" : "s"} · ${Math.round(100 * c.bytes / Math.max(1, s.bytes))}%</div></div>`).join("")}</div>
    <div class="card" id="smsug">${smSuggestions(d.suggestions || [])}</div>
    <div class="card"><h2>Largest files</h2>${smTable(s.largest, true)}</div>
    <div class="card" id="smbrowse"></div>
    <div class="smselbar" id="smselbar" hidden></div>`;
  smBrowse(); smSelBar();
}

// ---------- Cleanup: suggestions, selection, Recycle Bin ----------
function smSuggestions(list) {
  if (!list.length) return `<h2>Cleanup suggestions</h2><div class="small muted">${ic("check")} Nothing to clean up: every file SPHURA found is in use or yours to keep.</div>`;
  const total = list.reduce((a, x) => a + x.bytes, 0);
  return `<div class="row"><h2 class="grow" style="margin:0">Cleanup suggestions</h2><span class="small muted">${smSize(total)} can be freed</span></div>
    <div class="small faint" style="margin:4px 0 8px">Files go to the Recycle Bin, so you can restore them. Recordings, downloads, models and your music are never suggested.</div>
    ${list.map(x => `<div class="smsug">
      <div class="row"><b class="grow">${esc(x.title)}</b><span class="badge ${x.badge === "Confirm" ? "sm-warn" : "sm-ok"}">${esc(x.badge)}</span>
        <b class="smsz">${smSize(x.bytes)}</b><span class="small muted" style="width:70px">${x.files.toLocaleString()} file${x.files === 1 ? "" : "s"}</span>
        <button class="ghost small" aria-expanded="${SM.open === x.id}" onclick="SM.open=SM.open==='${x.id}'?'':'${x.id}';$('#smsug').innerHTML=smSuggestions(SM.data.suggestions)">${SM.open === x.id ? "Hide" : "Review"}</button>
        <button class="small" onclick="smCleanRule('${x.id}')">Clean up</button></div>
      <div class="small muted">${esc(x.why)}</div>
      ${SM.open === x.id ? `<div style="margin-top:8px">${smTable(x.sample, true)}${x.files > x.sample.length ? `<div class="small faint" style="margin-top:4px">and ${(x.files - x.sample.length).toLocaleString()} smaller files</div>` : ""}</div>` : ""}</div>`).join("")}`;
}
function smCleanRule(id) {
  const x = (SM.data.suggestions || []).find(s => s.id === id); if (!x) return;
  smConfirm({ ids: x.ids, bytes: x.bytes, count: x.files, title: x.title, inUse: [] });
}
function smToggle(row, on) {
  if (on) SM.sel.set(row.id, row); else SM.sel.delete(row.id);
  smSelBar();
}
function smSelBar() {
  const bar = $("#smselbar"); if (!bar) return;
  const rows = [...SM.sel.values()], bytes = rows.reduce((a, r) => a + r.bytes, 0);
  bar.hidden = !rows.length;
  bar.innerHTML = `<b>${rows.length} selected</b><span class="muted">${smSize(bytes)}</span><div class="grow"></div>
    <button class="ghost small" onclick="SM.sel.clear();smSelBar();smBrowse()">Clear</button>
    <button class="primary small" onclick="smDeleteSel()">${ic("trash")} Move to Recycle Bin…</button>`;
}
function smDeleteSel() {
  const rows = [...SM.sel.values()];
  smConfirm({ ids: rows.map(r => r.id), bytes: rows.reduce((a, r) => a + r.bytes, 0), count: rows.length, title: "Selected files",
    inUse: rows.filter(r => r.in_use) });
}
function smConfirm(o) {
  // In-use files need an explicit tick; the server re-checks everything anyway
  const d = document.createElement("div"); d.className = "edhelpdlg"; d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-label", "Clean up");
  d.innerHTML = `<div class="card" style="max-width:520px"><h2>Move ${o.count.toLocaleString()} file${o.count === 1 ? "" : "s"} to the Recycle Bin?</h2>
    <div class="small muted">${esc(o.title)} · frees ${smSize(o.bytes)}. You can restore them from the Recycle Bin.</div>
    ${o.inUse.length ? `<div class="smwarn small"><b>${ic("alert")} ${o.inUse.length} still used</b>
      <ul>${o.inUse.slice(0, 8).map(r => `<li>${esc(r.name)} <span class="faint">· ${esc(r.used_by)}</span></li>`).join("")}${o.inUse.length > 8 ? `<li class="faint">and ${o.inUse.length - 8} more</li>` : ""}</ul>
      <label><input type="checkbox" id="sminuse"> Delete these too. Their Shorts lose the file (an export or preview can be made again).</label></div>` : ""}
    <div class="row" style="justify-content:flex-end;margin-top:14px"><button class="ghost" id="smno">Cancel</button><button class="primary" id="smyes">${ic("trash")} Move to Recycle Bin</button></div></div>`;
  const close = () => { d.remove(); document.removeEventListener("keydown", key); };
  const key = e => { if (e.key === "Escape") close(); };
  document.addEventListener("keydown", key);
  d.addEventListener("pointerdown", e => { if (e.target === d) close(); });
  document.body.appendChild(d);
  $("#smno").onclick = close; $("#smyes").focus();
  $("#smyes").onclick = async () => {
    const btn = $("#smyes"); btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Moving…`;
    try {
      const r = await api("/v1/storage/delete", { method: "POST", body: { ids: o.ids, in_use_ok: !!$("#sminuse")?.checked } });
      close(); SM.sel.clear();
      toast(r.deleted ? `Freed ${smSize(r.freed)} · ${r.deleted} file${r.deleted === 1 ? "" : "s"} in the Recycle Bin` : "Nothing was deleted");
      SM.skipped = r.skipped; await smLoad(); smSkipped();
    } catch (e) { btn.disabled = false; btn.innerHTML = `${ic("trash")} Move to Recycle Bin`; toast(e.message); }
  };
}
function smSkipped() {
  const s = SM.skipped || []; if (!s.length || !$("#smsug")) return;
  const why = {}; for (const x of s) (why[x.reason] ??= []).push(x.name);
  $("#smsug").insertAdjacentHTML("afterbegin", `<div class="smwarn small" style="margin:0 0 10px"><b>${s.length} file${s.length === 1 ? " was" : "s were"} kept</b>
    <ul>${Object.entries(why).map(([r, n]) => `<li>${esc(r)}: ${esc(n.slice(0, 4).join(", "))}${n.length > 4 ? ` and ${n.length - 4} more` : ""}</li>`).join("")}</ul>
    <button class="ghost small" onclick="SM.skipped=null;this.parentElement.remove()">Dismiss</button></div>`);
}
function smPick(cat) {
  SM.cat = SM.cat === cat ? "" : cat; SM.limit = 100; smDraw();
  $("#smbrowse")?.scrollIntoView({ behavior: "smooth", block: "start" });
}
function smTable(rows, showCat, pick) {
  if (!rows.length) return `<div class="empty small">Nothing here.</div>`;
  SM.rows = Object.assign(SM.rows || {}, Object.fromEntries(rows.map(r => [r.id, r])));
  const box = r => pick ? `<td>${r.deletable ? `<input type="checkbox" aria-label="Select ${esc(r.name)}" ${SM.sel.has(r.id) ? "checked" : ""} onchange="smToggle(SM.rows['${r.id}'],this.checked)">` : ""}</td>` : "";
  const cl = Object.fromEntries((SM.data?.summary?.categories || []).map(c => [c.id, c.label]));
  return `<table class="vqtable smtable"><tr>${pick ? `<th><span class="sr">Select</span></th>` : ""}<th>Name</th><th>Size</th><th>Type</th>${showCat ? "<th>Category</th>" : ""}<th>Created</th><th>Modified</th><th>Used by</th></tr>
    ${rows.map(r => `<tr>${box(r)}<td><div class="smname" title="${esc(r.path)}">${esc(r.name)}</div><div class="small faint smpath">${esc(r.folder)}</div></td>
      <td style="white-space:nowrap"><b>${smSize(r.bytes)}</b></td><td class="small">${esc(r.type)}</td>
      ${showCat ? `<td class="small"><i class="smdot" style="background:${SM_COLORS[r.category]}"></i> ${esc(cl[r.category] || r.category)}</td>` : ""}
      <td class="small" style="white-space:nowrap">${smDate(r.created)}</td><td class="small" style="white-space:nowrap">${smDate(r.modified)}</td>
      <td class="small">${r.used_by ? esc(r.used_by) : `<span class="faint">Not linked</span>`}</td></tr>`).join("")}</table>`;
}
async function smBrowse() {
  const el = $("#smbrowse"); if (!el || !SM.data?.summary) return;
  const cats = SM.data.summary.categories;
  if (!el.dataset.ready) {
    el.dataset.ready = "1";
    el.innerHTML = `<div class="row"><h2 class="grow" style="margin:0">Browse files</h2>
        <select id="smcat" style="width:auto" aria-label="Category" onchange="SM.cat=this.value;SM.limit=100;smDraw()"><option value="">All categories</option>${cats.map(c => `<option value="${c.id}" ${SM.cat === c.id ? "selected" : ""}>${esc(c.label)}</option>`).join("")}</select>
        <input type="search" id="smq" style="width:220px" placeholder="Search name, folder or use" aria-label="Search files" value="${esc(SM.q)}" oninput="clearTimeout(SM.qt);SM.qt=setTimeout(()=>{SM.q=this.value;SM.limit=100;smBrowse()},250)">
        <select id="smsort" style="width:auto" aria-label="Sort" onchange="SM.sort=this.value;smBrowse()">${[["size", "Largest first"], ["oldest", "Oldest first"], ["recent", "Recently modified"], ["name", "Name"], ["type", "File type"]].map(([k, l]) => `<option value="${k}" ${SM.sort === k ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div id="smlist" style="margin-top:10px"></div>`;
  }
  const list = $("#smlist"); list.innerHTML = `<span class="spin"></span>`;
  try {
    const qs = new URLSearchParams({ category: SM.cat, q: SM.q, sort: SM.sort, limit: SM.limit });
    if (!SM.cat) qs.delete("category");
    const r = await api(`/v1/storage/files?${qs}`); SM.lastPage = r.items;
    const can = r.items.filter(x => x.deletable);
    list.innerHTML = `<div class="row small muted" style="margin-bottom:6px"><span class="grow">${r.total.toLocaleString()} file${r.total === 1 ? "" : "s"} · ${smSize(r.bytes)}</span>
      ${can.length ? `<button class="ghost small" onclick="SM.lastPage.filter(x=>x.deletable&&!x.in_use).forEach(x=>SM.sel.set(x.id,x));smSelBar();smBrowse()">Select all unused shown</button>` : ""}</div>${smTable(r.items, !SM.cat, true)}
      ${r.total > r.items.length ? `<div class="row" style="margin-top:8px"><button class="ghost small" onclick="SM.limit+=200;smBrowse()">Show more (${(r.total - r.items.length).toLocaleString()} left)</button></div>` : ""}`;
  } catch (e) { list.innerHTML = `<div class="err small">${esc(e.message)}</div>`; }
}

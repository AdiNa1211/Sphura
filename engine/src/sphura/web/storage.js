// SPHURA Storage Manager (loaded before the main script; shares its globals). Read-only in S1
const SM = { cat: "", q: "", sort: "size", limit: 100, timer: null, data: null };
const SM_COLORS = { footage: "#7c6cf2", downloads: "#4f8cf7", renders: "#3ddc97", exports: "#2bb3a3", music_ai: "#c084fc",
  voice: "#f472b6", drafts: "#fbbf24", proxy: "#fb923c", analysis: "#94a3b8", thumbs: "#a3e635", temp: "#f87171",
  music_lib: "#e879f9", models: "#64748b", app: "#475569" };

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
    : `${d.finished_at ? `<span class="faint">Scanned ${new Date(d.finished_at).toLocaleString()}</span>` : ""}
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
    <div class="card"><h2>Largest files</h2>${smTable(s.largest, true)}</div>
    <div class="card" id="smbrowse"></div>`;
  smBrowse();
}
function smPick(cat) {
  SM.cat = SM.cat === cat ? "" : cat; SM.limit = 100; smDraw();
  $("#smbrowse")?.scrollIntoView({ behavior: "smooth", block: "start" });
}
function smTable(rows, showCat) {
  if (!rows.length) return `<div class="empty small">Nothing here.</div>`;
  const cl = Object.fromEntries((SM.data?.summary?.categories || []).map(c => [c.id, c.label]));
  return `<table class="vqtable smtable"><tr><th>Name</th><th>Size</th><th>Type</th>${showCat ? "<th>Category</th>" : ""}<th>Created</th><th>Modified</th><th>Used by</th></tr>
    ${rows.map(r => `<tr><td><div class="smname" title="${esc(r.path)}">${esc(r.name)}</div><div class="small faint smpath">${esc(r.folder)}</div></td>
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
    const r = await api(`/v1/storage/files?${qs}`);
    list.innerHTML = `<div class="small muted" style="margin-bottom:6px">${r.total.toLocaleString()} file${r.total === 1 ? "" : "s"} · ${smSize(r.bytes)}</div>${smTable(r.items, !SM.cat)}
      ${r.total > r.items.length ? `<div class="row" style="margin-top:8px"><button class="ghost small" onclick="SM.limit+=200;smBrowse()">Show more (${(r.total - r.items.length).toLocaleString()} left)</button></div>` : ""}`;
  } catch (e) { list.innerHTML = `<div class="err small">${esc(e.message)}</div>`; }
}

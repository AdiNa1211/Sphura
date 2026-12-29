// Trend Radar: the video formats going round now, and what each becomes with your gameplay.
const RADAR = { data: null, timer: null, open: null };
const RADAR_STAGE = { rising: ["Rising", "ok"], peaking: ["At its peak", ""], steady: ["Steady", ""], fading: ["Cooling down", "warn"] };
const trViews = n => n == null ? "" : n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M views` : n >= 1e3 ? `${Math.round(n / 1e3)}K views` : `${n} views`;
const trStage = t => { const [l, c] = RADAR_STAGE[t.stage] || [t.stage, ""]; return `<span class="pill ${c}" title="${esc(t.evidence || "")}">${l}${t.growth ? ` · ${t.growth >= 1 ? "+" : "−"}${Math.abs(Math.round((t.growth - 1) * 100))}% since last check` : ""}</span>`; };

async function showTrends() {
  if (!edLeaveOk()) return;
  nav("trends"); stopPolling(); leaveDownloads(); rlStop(); state.project = null; loadProjects();
  history.replaceState(null, "", "#trends");
  $("#main").innerHTML = `<div class="muted">Loading…</div>`;
  await trLoad(true);
}
async function trLoad(first) {
  const seq = NAV.seq;
  try { RADAR.data = await api("/v1/trends"); }
  catch (e) { if (!navStale(seq)) $("#main").innerHTML = `<div class="empty"><b>Trend Radar couldn't load</b><span class="err">${esc(e.message)}</span><div class="row"><button class="primary" onclick="showTrends()">Try again</button></div></div>`; return; }
  if (navStale(seq)) return;
  if (first && RADAR.data.stale && !RADAR.data.running) { try { Object.assign(RADAR.data, await api("/v1/trends/refresh", { method: "POST" })); } catch { /* the list still shows */ } }
  trRender();
  clearTimeout(RADAR.timer);
  if (RADAR.data.running) RADAR.timer = setTimeout(() => { if (location.hash.startsWith("#trends")) trLoad(); }, 2000);
}
async function trRefresh() { try { Object.assign(RADAR.data, await api("/v1/trends/refresh", { method: "POST" })); trRender(); RADAR.timer = setTimeout(trLoad, 1500); } catch (e) { toast(e.message); } }

function trExamples(list) {
  const yt = (list || []).filter(e => e.video_id).slice(0, 4), links = (list || []).filter(e => !e.video_id).slice(0, 3);
  return (yt.length ? `<div class="trex">${yt.map(e => `<button onclick="trWatch('${esc(e.video_id)}', this)" title="Watch it here" aria-label="Watch ${esc(e.title)}">
      <img alt="" loading="lazy" src="https://i.ytimg.com/vi/${esc(e.video_id)}/hqdefault.jpg"><span>${esc(e.title)}</span><small>${esc(e.channel)}${e.views ? ` · ${trViews(e.views)}` : ""}</small></button>`).join("")}</div>` : "")
    + (links.length ? `<div class="small" style="margin-top:6px">${links.map(e => `<a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.title)}</a> <span class="muted">${esc([e.platform, e.channel, trViews(e.views)].filter(Boolean).join(" · "))}</span>`).join("<br>")}</div>` : "")
    + (yt.length || links.length ? "" : `<div class="small muted">No example yet. Refresh finds them once your YouTube key is set.</div>`);
}
function trWatch(id, btn) {
  const box = btn.closest(".trex");
  box.outerHTML = `<div class="trplay"><iframe src="https://www.youtube-nocookie.com/embed/${encodeURIComponent(id)}?autoplay=1" allow="autoplay; encrypted-media" allowfullscreen title="Example video"></iframe></div>`;
}
// A trend video, large, over the page. Some owners don't allow this: the link always works
function trOpen(id, title) {
  const back = document.activeElement, d = document.createElement("div"); d.className = "askdlg trdlg";
  d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-label", title);
  d.innerHTML = `<div class="card"><iframe src="https://www.youtube-nocookie.com/embed/${encodeURIComponent(id)}?autoplay=1" referrerpolicy="strict-origin-when-cross-origin" allow="autoplay; encrypted-media" allowfullscreen title="${attr(title)}"></iframe>
    <div class="small">${esc(title)}</div><div class="row"><a class="btn" href="https://www.youtube.com/shorts/${encodeURIComponent(id)}" target="_blank" rel="noopener">Open on YouTube</a><button>Close</button></div></div>`;
  const close = () => { d.remove(); back?.focus?.(); };
  d.onclick = e => { if (e.target === d || e.target.tagName === "BUTTON") close(); };
  d.onkeydown = e => { e.stopPropagation(); if (e.key === "Escape") close(); };
  document.body.appendChild(d); $("button", d).focus();
}
function trCard(t) {
  return `<div class="card trc"><div class="row"><h2 class="grow" style="margin:0">${esc(t.name)}</h2>${trStage(t)}</div>
    <div class="small muted">${esc((t.platforms || []).join(", "))}${t.first_seen ? ` · first seen ${esc(t.first_seen)}` : ""}${t.checked ? ` · checked ${esc(t.checked)}` : ""}${t.ends ? ` · use it before ${esc(t.ends)}` : ""}</div>
    ${t.mechanic ? `<p><b>How it works.</b> ${esc(t.mechanic)}</p>` : `<p class="muted">Found by its title line. Start Ollama and refresh, and SPHURA explains how it works.</p>`}
    ${t.why ? `<p><b>Why people watch.</b> ${esc(t.why)}</p>` : ""}
    ${t.gaming ? `<p><b>With your gameplay.</b> ${esc(t.gaming)}</p>` : ""}
    ${t.blocked ? `<p class="muted"><b>Not offered.</b> ${esc(t.blocked)}</p>` : ""}
    ${t.evidence ? `<div class="small muted">${esc(t.evidence)}</div>` : ""}
    ${trExamples(t.examples)}
    ${(t.sources || []).length ? `<div class="small muted" style="margin-top:8px">Sources: ${t.sources.map(s => `<a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.name)}</a>`).join(", ")}</div>` : ""}</div>`;
}
function trRender() {
  const d = RADAR.data, use = d.trends.filter(t => t.form && !t.blocked), rest = d.trends.filter(t => !t.form || t.blocked);
  $("#main").innerHTML = `<div class="row"><div class="grow"><h1 style="margin:0">Trend Radar</h1>
      <div class="muted">Video formats going round now, from every category. Shorts Studio offers each one a stream has the footage for.</div></div>
      <button class="primary" onclick="showStudio('make')">${ic("video")} Open Shorts Studio</button>
      <button ${d.running ? "disabled" : ""} onclick="trRefresh()">${d.running ? `<span class="spin"></span> ${esc(d.step || "Refreshing")}` : "Refresh"}</button></div>
    ${d.error ? `<div class="card err">${esc(d.error)}</div>` : ""}
    <h3>You can make these</h3>${use.map(trCard).join("") || `<div class="empty">Every known trend has run its course. Refresh to find new ones.</div>`}
    ${rest.length ? `<h3>Also going round</h3>${rest.map(trCard).join("")}` : ""}
    ${(d.headlines || []).length ? `<h3>In the news this week</h3><div class="card small">${d.headlines.slice(0, 12).map(h => `<div style="padding:3px 0"><a href="${esc(h.url)}" target="_blank" rel="noopener">${esc(h.title)}</a> <span class="muted">${esc(h.source)}</span></div>`).join("")}</div>` : ""}
    <div class="small muted" style="margin-top:12px">${d.updated ? `Last refreshed ${esc(new Date(d.updated).toLocaleString())}.` : "Not refreshed on this PC yet: this is the researched starting list."}
      ${(d.sources || []).map(s => `${esc(s.name)}: ${s.ok ? "read" : esc(s.error)}`).join(" · ")}</div>`;
}

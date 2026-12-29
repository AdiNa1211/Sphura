// Shorts Studio: every kind of Short a stream can become, and every Short made, in one screen.
// Formats, options and scripts come from the server: a new one shows up here without new code.
const SS = { cat: null, key: "", sig: "", seed: 0, picked: new Set(), idea: {}, opts: {}, reqs: [], state: "ready", limit: 60, counts: {}, badgeT: null };
const SS_STATES = [["ready", "To review"], ["working", "Working"], ["draft", "Drafts"], ["exported", "Exported"], ["rejected", "Rejected"], ["failed", "Failed"]];
const SS_EMPTY = { ready: ["Nothing to review", "New Shorts wait here for your yes or no."], working: ["Nothing is being made", ""], draft: ["No drafts", "Edits that were cut but never rendered."],
  exported: ["Nothing exported yet", "Approve a Short and it is saved in your Videos folder."], rejected: ["Nothing rejected", ""], failed: ["Nothing failed", ""] };
const ssBusyReqs = () => SS.reqs.filter(r => r.status === "queued" || r.status === "working");

// ---------- the screen ----------
async function showStudio(tab) {
  if (!edLeaveOk()) return;
  const ps = state.projList?.length ? state.projList : await loadProjects();
  const p = ps.find(p => p.id === localStorage.getItem("sphura_stream")) || ps[0];
  if (!p) return showNew();
  if (tab) state.tab = tab;
  return openProject(p.id);
}
async function showAllShorts(which) {
  if (!edLeaveOk()) return;
  nav("studio"); rlStop(); leaveDownloads(); stopPolling();
  state.project = null; state.allShorts = true; state.tab = "shorts"; if (which) SS.state = which;
  history.replaceState(null, "", "#shorts/all");
  if (!state.projList?.length) await loadProjects(); else drawProjects();
  ssShell(null); refresh();
}
function ssPicker(pid) {
  const opt = r => `<option value="${r.p.id}" ${r.p.id === pid ? "selected" : ""}>${esc(r.name)}</option>`;
  return `<select id="sspick" aria-label="Stream" onchange="this.value ? openProject(this.value) : showAllShorts()"><option value="" ${pid ? "" : "selected"}>All streams</option>
    ${pjList().map(g => `<optgroup label="${attr(g.name)}">${g.rows.map(opt).join("")}</optgroup>`).join("")}</select>`;
}
function ssShell(p) {
  const tab = (k, label) => `<div class="tab ${state.tab === k ? "active" : ""}" data-tab="${k}" tabindex="0" onclick="setTab('${k}')">${label}<span class="n" id="tn-${k}"></span></div>`;
  SS.key = SS.sig = "";
  $("#main").innerHTML = `
    <div class="pagehead sshead">${p ? pjOf(p.id) : ""}<div class="grow"><h1>Shorts Studio</h1><div class="sub" id="psub">${p ? "" : "Every Short from every stream"}</div></div>${ssPicker(p?.id)}<div class="row" id="pipehead"></div></div>
    <div id="pipeline"></div>
    <div class="tabs">${p ? tab("make", "Create") : ""}${tab("shorts", p ? "Your Shorts" : "All Shorts")}${p ? tab("moments", "Moments") : ""}</div>
    <div id="tabbody"></div>`;
}

// ---------- Create ----------
async function ssCreate(an) {
  const body = $("#tabbody"), pid = state.project.id; if (!body) return;
  const key = `${pid}|${SS.seed}|${an?.id}|${an?.status}`, fresh = SS.key !== key;
  if (fresh) { SS.sig = ""; SS.picked.clear(); if (!$("#sscat")) body.innerHTML = `<div class="muted"><span class="spin"></span> Reading this stream…</div>`; }
  const was = ssBusyReqs().length;
  const q = await api(`/v1/shorts?project_id=${pid}&limit=1`);
  if (state.project?.id !== pid || state.tab !== "make") return;
  SS.reqs = q.requests; ssCounts(q.counts);
  if (fresh || SS.cat?.scanning || ssBusyReqs().length !== was) {
    const cat = await api(`/v1/projects/${pid}/formats?seed=${SS.seed}`);
    if (state.project?.id !== pid || state.tab !== "make") return;
    SS.cat = cat; SS.key = key;
  }
  const c = SS.cat;
  state._shortsBusy = ssBusyReqs().length > 0 || !!c.scanning;
  // Without the trend facts: a new view count must not stop a video that is playing
  const sig = JSON.stringify([key, c.groups, c.scanned], (k, v) => k === "trend" ? undefined : v);
  if (SS.sig !== sig || !$("#sscat")) { SS.sig = sig; ssDraw(); }
  ssWork(); ssScan();
}
function ssDraw() {
  const c = SS.cat, body = $("#tabbody"), all = ssFormats();
  for (const id of SS.picked) if (!all.some(f => f.id === id)) SS.picked.delete(id);
  const typing = document.activeElement?.id === "sfp" && document.activeElement.selectionStart;
  body.innerHTML = `<section class="ssgroup" id="ssfilm"></section><div id="sswork"></div><div id="ssscan"></div><div id="sstrends"></div><div id="sscat">${!c.analysed
      ? `<div class="empty"><b>Analyse this stream first</b>SPHURA needs to find its moments before it can tell what they can become.</div>`
      : `<div class="row ssintro"><div class="grow muted">${all.length} kinds of Shorts this stream has the footage for, strongest first.</div>
          <button onclick="SS.seed++; refresh()" title="Different cuts and lines for the story formats">${ic("refresh")} Other ideas</button></div>
        ${c.groups.map(g => `<section class="ssgroup"><h2>${esc(g.label)}</h2><div class="ssgrid">${g.formats.map(ssCard).join("")}</div></section>`).join("")}`}</div>
    <section class="ssgroup"><h2>Build it yourself</h2><div class="ssown">
      <button onclick="showLore()">${ic("book")}<span><b>Lore Studio</b><small>Lore and story scripts, told over your footage</small></span></button>
      <button onclick="showReels()">${ic("reel")}<span><b>Highlight reel</b><small>Many clips or recordings in one edited video</small></span></button>
      <button onclick="openInEditor()">${ic("scissors")}<span><b>Open in Editor</b><small>Cut any video on this PC by hand</small></span></button></div>
      <label class="small muted row ssauto" title="After each analysis the top Shorts are cut and wait for your review. Nothing is published."><input type="checkbox" id="automake" onchange="autoMakeSet(this.checked)"> Make the top 3 clips automatically after each analysis</label></section>
    <div class="ssbar" id="ssbar" hidden></div>`;
  sfDraw(); if (typing !== false && typing !== undefined) { const t = $("#sfp"); t.focus(); t.setSelectionRange(typing, typing); }
  ssBar(); autoMakeLoad(); ssTrends();
}
// What is going round now, to watch on any stream, whether or not it can be made from it yet
async function ssTrends() {
  if (!RADAR.data) { try { RADAR.data = await api("/v1/trends"); } catch { return; } }  // Create works without them
  // New formats are looked for once a day, only while you are here
  if (RADAR.data.stale && !RADAR.data.running) try { Object.assign(RADAR.data, await api("/v1/trends/refresh", { method: "POST" })); } catch { /* the list still shows */ }
  if (RADAR.data.running) { clearTimeout(RADAR.timer); RADAR.timer = setTimeout(async () => { if (!$("#sstrends")) return; try { RADAR.data = await api("/v1/trends"); } catch { return; } if (!RADAR.data.running) SS.key = ""; ssTrends(); }, 5000); }
  const el = $("#sstrends"), c = SS.cat; if (!el || !c) return;
  const list = RADAR.data.trends.filter(t => t.form && !t.blocked);
  el.innerHTML = list.length ? `<section class="ssgroup"><div class="row"><h2 class="grow">Trending now <span class="small faint" style="font-weight:400">${RADAR.data.running ? `<span class="spin"></span> ${esc(RADAR.data.step || "Looking for new formats")}` : "Pick one: SPHURA studies this stream and writes its own script for it"}</span></h2><button class="ghost small" onclick="showTrends()">All trends</button></div>
    <div class="sstr">${list.map(t => {
      const f = ssF("trend:" + (t.form === "ai" ? t.id : t.form)), vids = t.examples.filter(e => e.video_id).slice(0, 3), link = t.examples.find(e => !e.video_id);
      const why = !c.analysed ? "Analyse this stream first" : "Too few usable moments on this stream";
      return `<div class="sstrc"><h3>${esc(t.name)}</h3><div class="sstrv">${vids.map(e => `<button onclick="trOpen('${attr(e.video_id)}', this.title)" title="${attr(e.title)}" aria-label="Watch ${attr(e.title)}"><img alt="" loading="lazy" src="https://i.ytimg.com/vi/${attr(e.video_id)}/hqdefault.jpg">${ic("play")}<small>${esc(trViews(e.views))}</small></button>`).join("")
          || (link ? `<a class="small" href="${attr(link.url)}" target="_blank" rel="noopener">Watch on ${esc(link.platform || "the web")}</a>` : `<span class="small muted">No example video yet</span>`)}</div>
        ${f ? `<button class="primary" onclick="ssMake(['${attr(f.id)}'], this)">Use this trend</button>` : c.analysed && !c.scanned ? `<button class="primary" data-name="${attr(t.name)}" onclick="ssUseTrend('${attr(t.form === "ai" ? t.id : t.form)}', this)">Use this trend</button>` : `<div class="small muted">${why}</div>`}</div>`; }).join("")}</div></section>` : "";
}
// On a stream that wasn't checked yet: the fights are found first, then the Short is made
async function ssUseTrend(form, btn) {
  const pid = state.project.id, name = btn.dataset.name; btn.disabled = true;
  try {
    SS.reqs = (await api(`/v1/projects/${pid}/shorts`, { method: "POST", body: { picks: [{ format: "trend:" + form, idea: form, title: name, format_name: "Trend" }], seed: SS.seed } })).requests.filter(r => r.project_id === pid);
    ssWork(); toast("Finding this stream's boss fights, then making the Short. You can leave this page", 5000);
    SS.key = ""; $("#sswork").scrollIntoView({ block: "center" }); schedule(1500);
  } catch (e) { toast(e.message); btn.disabled = false; }
}
const ssFormats = () => (SS.cat?.groups || []).flatMap(g => g.formats);
const ssF = id => id === "film:prompt" ? sfFormat() : ssFormats().find(f => f.id === id);
const ssKey = f => `${state.project.id}|${f.id}`;  // a choice belongs to one stream
function ssIdea(f) { return f.ideas.find(i => i.id === SS.idea[ssKey(f)]) || f.ideas[0]; }
function ssOpts(f) { if (f.opts) return f.opts; const o = SS.opts[ssKey(f)] || {}; return Object.fromEntries(f.options.map(x => [x.id, o[x.id] ?? x.default])); }
function ssSetOpt(id, k, v) { const f = ssF(id); (SS.opts[ssKey(f)] ||= {})[k] = v; }
function ssOption(f, x) {
  const v = ssOpts(f)[x.id], set = val => `ssSetOpt('${attr(f.id)}','${x.id}',${val})`;
  if (x.type === "tick") return `<label class="small sstick"><input type="checkbox" ${v ? "checked" : ""} onchange="${set("this.checked")}"> ${esc(x.label)}</label>`;
  return `<label class="small ssopt"><span>${esc(x.label)}</span><select onchange="${set("this.value")}">${x.choices.map(c => `<option value="${attr(c.id)}" ${String(v) === c.id ? "selected" : ""}>${esc(c.label)}</option>`).join("")}</select></label>`;
}
function ssCardIn(f) {
  const i = ssIdea(f), said = i.said.length > 0, lines = said ? i.said : i.shown, ticks = f.options.filter(o => o.type === "tick"), picks = f.options.filter(o => o.type !== "tick");
  const meta = [i.duration_s ? `About ${Math.round(i.duration_s)} s` : "", said ? "narrated" : "", f.note, i.made ? `made ${i.made === 1 ? "once" : i.made + " times"}` : ""].filter(Boolean);
  return `<label class="shpick" title="Select to make several at once"><input type="checkbox" aria-label="Select ${attr(f.name)}" ${SS.picked.has(f.id) ? "checked" : ""} onchange="ssPick('${attr(f.id)}', this.checked)"></label>
    <div class="gmpic">${ic("video")}${SS.cat.asset_id ? `<img alt="" loading="lazy" src="/v1/lore/frame.jpg?asset=${SS.cat.asset_id}&t=${i.at_s}" onerror="this.remove()">` : ""}${f.preview ? `<button class="ssplay" onclick="ssPreview('${attr(f.id)}')" aria-label="Watch the moments of ${attr(f.name)}" title="${f.written && !i.said.length ? "Write a script and watch its moments" : "Watch the moments"}">${ic("play")}</button>` : ""}</div>
    <div class="ssbody"><h3>${esc(f.name)}</h3><p>${esc(f.about)}</p>
      ${f.ideas.length > 1 ? `<select class="sstitle" aria-label="Which one" onchange="ssSetIdea('${attr(f.id)}', this.value)">${f.ideas.map(x => `<option value="${attr(x.id)}" ${x === i ? "selected" : ""}>${esc(x.title)}${x.made ? " (made)" : ""}</option>`).join("")}</select>` : `<div class="sstitle">${esc(i.title)}</div>`}
      ${i.about && i.about !== f.about ? `<p class="clamp2" title="${attr(i.about)}">${esc(i.about)}</p>` : ""}
      ${picks.map(o => ssOption(f, o)).join("")}${ticks.length ? `<div class="ssticks">${ticks.map(o => ssOption(f, o)).join("")}</div>` : ""}
      ${lines.length ? `<details><summary>${said ? "Read the script" : "Text on screen"}</summary><ol>${lines.map(l => `<li>${esc(l)}</li>`).join("")}</ol></details>` : ""}
      ${f.trend?.examples.length ? `<details class="sstrend" ontoggle="this.open || ssTrendStop(this, '${attr(f.id)}')"><summary>Watch the trend</summary>${f.trend.mechanic ? `<p title="${attr(f.trend.evidence)}">${esc(f.trend.mechanic)}</p>` : ""}${trExamples(f.trend.examples)}</details>` : ""}
      <div class="ssfoot"><span class="small faint">${meta.map(esc).join(" · ")}</span><button class="primary" onclick="ssMake(['${attr(f.id)}'], this)">Make</button></div></div>`;
}
// Closing it stops the video, which would play on unseen, and brings the examples back
function ssTrendStop(el, id) { const v = $(".trplay", el); if (v) v.outerHTML = trExamples(ssF(id).trend.examples.filter(e => e.video_id)); }
function ssCard(f) { return `<article class="ssf ${SS.picked.has(f.id) ? "picked" : ""}" data-f="${attr(f.id)}">${ssCardIn(f)}</article>`; }
function ssSetIdea(id, v) { const f = ssF(id); SS.idea[ssKey(f)] = v; const el = document.querySelector(`.ssf[data-f="${CSS.escape(id)}"]`); el.innerHTML = ssCardIn(f); $(".sstitle", el)?.focus(); }
function ssPick(id, on) { SS.picked[on ? "add" : "delete"](id); document.querySelector(`.ssf[data-f="${CSS.escape(id)}"]`)?.classList.toggle("picked", on); ssBar(); }
function ssClear() { SS.picked.clear(); document.querySelectorAll(".ssf").forEach(e => { e.classList.remove("picked"); $(".shpick input", e).checked = false; }); ssBar(); }
function ssBar() {
  const el = $("#ssbar"), n = SS.picked.size; if (!el) return;
  el.hidden = !n; if (!n) return;
  el.innerHTML = `<span class="grow">${n} selected</span><button class="ghost" onclick="ssClear()">Clear</button><button class="primary" onclick="ssMake([...SS.picked], this)">Make ${n}</button>`;
}
async function ssMake(ids, btn) {
  const pid = state.project.id, picks = ids.map(ssF).filter(Boolean).map(f => { const i = ssIdea(f); return { format: f.id, idea: i.id, title: i.title, format_name: f.name, options: ssOpts(f) }; });
  btn.disabled = true;
  try {
    SS.reqs = (await api(`/v1/projects/${pid}/shorts`, { method: "POST", body: { picks, seed: SS.seed } })).requests.filter(r => r.project_id === pid);
    if (ids.length > 1) ssClear();
    ssWork(); toast(picks.length > 1 ? `Making ${picks.length} Shorts, one after another` : `Making “${picks[0].title}”`);
    schedule(1200);
  } catch (e) { toast(e.message); }
  btn.disabled = false;
}
// ---------- a video from your own words ----------
const SF = { prompt: "", streams: {}, length: "", tone: "", voice: false, tones: null };
const SF_LENGTHS = [["", "As long as the story needs"], ["15-25", "15 to 25 s"], ["25-40", "25 to 40 s"], ["40-58", "40 to 58 s"], ["60-90", "60 to 90 s"]];
const SF_IDEAS = [
  ["Rivalry", "Turn my fights with this boss into a cinematic rivalry. Open on a brutal hit, build through the closest failures and end on the win."],
  ["Comeback", "An emotional comeback: my failures, the frustration, the attempt that nearly worked, then the victory."],
  ["Funny", "The funniest thing that went wrong on this stream. Straight face, then the disaster."],
  ["Epic win", "An epic victory edit of the last fight, fast and on the beat, with the final blow uncut."],
];
const sfTicked = () => SF.streams[state.project?.id] || [];
function sfFormat() {
  const p = SF.prompt.trim(), o = { prompt: p };
  if (sfTicked().length) o.streams = sfTicked();
  if (SF.length) o.length = SF.length; if (SF.tone) o.tone = SF.tone; if (SF.voice) o.narrator = true;
  const id = "p" + [...p].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7).toString(36), title = p.length > 60 ? p.slice(0, 57).trim() + "…" : p;
  return { id: "film:prompt", name: "Your idea", about: "", options: [], opts: o, written: true, ideas: [{ id, title, said: [], shown: [] }],
    wait: "Watching the footage closely and planning the edit. The first time takes a few minutes…" };
}
async function sfDraw() {
  const el = $("#ssfilm"); if (!el) return;
  const names = sfTicked().length, sel = (k, xs) => `<select onchange="SF.${k} = this.value">${xs.map(([v, l]) => `<option value="${v}" ${SF[k] === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  el.innerHTML = `<h2>Describe the video you want</h2>
    <textarea id="sfp" rows="3" maxlength="2000" aria-label="Describe the video you want" placeholder="Show my failures against this boss, how close I got, and how it finally ended…" oninput="SF.prompt = this.value; sfReady()">${esc(SF.prompt)}</textarea>
    <div class="sfideas"><span class="small muted">Start from</span>${SF_IDEAS.map(([n], i) => `<button class="chip" onclick="sfUse(${i})">${n}</button>`).join("")}</div>
    <div class="sfopts">
      <details class="sfpick" id="sfpick"><summary>${names ? `${names} stream${names > 1 ? "s" : ""}` : "SPHURA picks the streams"}</summary><div class="sflist">${sfList()}</div></details>
      <label class="small ssopt"><span>Length</span>${sel("length", SF_LENGTHS)}</label>
      <label class="small ssopt"><span>Feel</span>${sel("tone", [["", "From your words"], ...(SF.tones || [])])}</label>
      <label class="small sstick" title="A script told by the narrator instead of text and music"><input type="checkbox" ${SF.voice ? "checked" : ""} onchange="SF.voice = this.checked; sfReady()"> Narrator</label>
      <span class="grow"></span>
      <button id="sfplan" onclick="ssPreview('film:prompt')" title="See the moments and words it would use, before anything is made">Show the plan first</button>
      <button class="primary" id="sfgo" onclick="ssMake(['film:prompt'], this)">${ic("spark")} Create</button></div>`;
  sfReady();
  if (!SF.tones) try { SF.tones = (await api("/v1/films/tones")).tones.map(t => [t.id, t.label]); sfTones(); } catch { /* the words are enough */ }
}
function sfTones() { const s = $("#ssfilm .ssopt:nth-of-type(2) select"); if (s) s.innerHTML = [["", "From your words"], ...SF.tones].map(([v, l]) => `<option value="${v}" ${SF.tone === v ? "selected" : ""}>${esc(l)}</option>`).join(""); }
function sfReady() {
  const ok = SF.prompt.trim().length > 7; if ($("#sfgo")) $("#sfgo").disabled = !ok;
  if ($("#sfplan")) { $("#sfplan").disabled = !ok; $("#sfplan").hidden = SF.voice; }
}
function sfUse(i) { SF.prompt = SF_IDEAS[i][1]; const t = $("#sfp"); t.value = SF.prompt; t.focus(); sfReady(); }
// The streams of this game first: a story rarely crosses games
function sfList() {
  const own = r => !/^(Film|Lore|Reel) ·/.test(r.p.name), gs = pjList(), at = g => g.rows.some(r => r.p.id === state.project.id);
  return [...gs.filter(at), ...gs.filter(g => !at(g))].map(g => { const rows = g.rows.filter(own); return rows.length ? `<div class="small faint sfgame">${esc(g.name)}</div>${rows.map(r =>
    `<label class="small sstick"><input type="checkbox" value="${r.p.id}" ${sfTicked().includes(r.p.id) ? "checked" : ""} onchange="sfTick(this)"> <span>${esc(r.name)}</span></label>`).join("")}` : ""; }).join("");
}
function sfTick(box) {
  const pid = state.project.id, now = new Set(sfTicked()); now[box.checked ? "add" : "delete"](box.value);
  if (now.size > 6) { box.checked = false; return toast("Six streams at most"); }
  SF.streams[pid] = [...now]; $("#sfpick summary").textContent = now.size ? `${now.size} stream${now.size > 1 ? "s" : ""}` : "SPHURA picks the streams";
}
function sfChange(id) {
  const el = $(`#chg-${id}`); el.hidden = !el.hidden; if (el.hidden) return;
  el.innerHTML = `<label class="small muted" for="chgt-${id}">What should change?</label><textarea rows="2" id="chgt-${id}" maxlength="1000" placeholder="Shorter, open on the closest attempt, no counter…"></textarea>
    <div class="row"><button class="primary" onclick="sfSend('${id}', this)">Make a new version</button><button class="ghost" onclick="sfChange('${id}')">Cancel</button></div>`;
  $(`#chgt-${id}`).focus();
}
async function sfSend(id, btn) {
  const words = $(`#chgt-${id}`).value.trim(); if (!words) return;
  btn.disabled = true;
  try { await api(`/v1/clips/${id}/change`, { method: "POST", body: { words } }); toast("Making a new version. This one stays"); $(`#chg-${id}`).hidden = true; refresh(); }
  catch (e) { toast(e.message, 4000); btn.disabled = false; }
}
async function sfScore(id, btn) {
  btn.disabled = true;
  try { await api(`/v1/clips/${id}/score`, { method: "POST" }); toast("Writing the music to the cut as it is now, then rendering"); refresh(); } catch (e) { toast(e.message, 4000); }
  btn.disabled = false;
}

// The parts of the recording a Short would use, played one after another before it is made
const PV = { d: null, parts: [], i: 0, raf: 0, id: "", back: null };
async function ssPreview(id) {
  const f = ssF(id), i = ssIdea(f), pid = state.project.id;
  pvClose(); PV.back = document.activeElement; PV.id = id; PV.parts = [];
  const d = PV.d = document.createElement("div"); d.className = "askdlg pvdlg";
  d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-labelledby", "pvtitle");
  d.innerHTML = `<div class="card" tabindex="-1"><div class="row pvhead"><div class="grow"><h2 id="pvtitle">${esc(i.title)}</h2><div class="small muted">${esc(f.name)}</div></div>
      <button class="ghost icon" onclick="pvClose()" aria-label="Close" title="Close">${ic("x")}</button></div>
    <div id="pvbody"><div class="muted"><span class="spin"></span> ${f.written && !i.said.length ? f.wait || "Studying your footage and writing a script. About a minute…" : "Finding the moments…"}</div></div></div>`;
  d.onclick = e => { if (e.target === d) pvClose(); };
  d.onkeydown = pvKey; document.body.appendChild(d); $(".card", d).focus();
  let r; try { r = await api(`/v1/projects/${pid}/formats/preview`, { method: "POST", body: { picks: [{ format: f.id, idea: i.id, options: ssOpts(f) }], seed: SS.seed } }); }
  catch (e) { if (PV.d === d) $("#pvbody").innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  if (PV.d !== d) return;
  if (!r.parts.length) { $("#pvbody").innerHTML = `<div class="muted">No moment is strong enough. Tick “Weaker moments too” to use them.</div>`; return; }
  if (r.title) { $("#pvtitle").textContent = r.title; i.title = r.title; SS.key = ""; }
  PV.parts = r.parts; PV.pid = pid; PV.each = r.separate;
  const len = p => (p.end_s - p.start_s) / p.speed, noun = r.separate ? "Short" : "Part";
  $("#pvbody").innerHTML = `<div class="pvgrid"><div class="pvview"><video id="pvv" playsinline preload="auto" onclick="pvToggle()"></video><div class="pverr" id="pverr" hidden>Can't play this recording here. It may have been moved.</div></div>
    <div class="pvside"><p class="small muted">${esc(r.note)}</p>
      <ol class="pvlist">${r.parts.map((p, k) => `<li><button onclick="pvGo(${k})"><span class="pvn">${k + 1}</span><span class="grow">${esc(p.text || `${noun} ${k + 1}`)}</span><span class="small faint">${hms(p.start_s)} · ${len(p) < 10 ? len(p).toFixed(1) : Math.round(len(p))} s</span></button></li>`).join("")}</ol></div></div>
    <div class="row pvbar"><button class="icon" onclick="pvGo(PV.i - 1)" aria-label="Previous" title="Previous (←)">${ic("back")}</button><button class="icon" id="pvplay" onclick="pvToggle()"></button>
      <button class="icon pvnext" onclick="pvGo(PV.i + 1)" aria-label="Next" title="Next (→)">${ic("back")}</button><span class="grow small muted" id="pvat" aria-live="off"></span>
      ${f.written ? `<button onclick="ssRewrite('${attr(id)}')">${ic("refresh")} ${f.opts ? "Another take" : "Another script"}</button>` : ""}<button class="primary" onclick="ssMake(['${attr(id)}'], this); pvClose()">Make</button></div><div class="pvprog"><i id="pvprog"></i></div>`;
  const v = $("#pvv");
  v.onplay = v.onpause = () => { const b = $("#pvplay"); if (b) { b.innerHTML = ic(v.paused ? "play" : "pause"); b.setAttribute("aria-label", v.paused ? "Play" : "Pause"); } };
  v.onerror = () => { $("#pverr").hidden = false; };
  v.onplay(); pvGo(0); pvTick();
}
async function ssRewrite(id) { pvClose(); SS.seed++; await refresh(); if (ssF(id)) ssPreview(id); }
function pvGo(k) {
  const p = PV.parts[k], v = $("#pvv"); if (!p || !v) return;
  PV.i = k; const src = `/v1/projects/${p.project_id || PV.pid}/source`;
  const go = () => { if (PV.parts[PV.i] !== p) return; v.currentTime = p.start_s; v.playbackRate = Math.min(4, Math.max(.25, p.speed)); v.play().catch(() => {}); };
  if (v.dataset.src !== src) { v.dataset.src = src; $("#pverr").hidden = true; v.src = src; v.onloadedmetadata = go; } else if (v.readyState) go();
  document.querySelectorAll(".pvlist button").forEach((b, n) => { b.classList.toggle("on", n === k); if (n === k) { b.setAttribute("aria-current", "true"); b.scrollIntoView({ block: "nearest" }); } else b.removeAttribute("aria-current"); });
}
// Every frame: a part can be half a second long, and timeupdate comes only four times a second
function pvTick() {
  const v = $("#pvv"), p = PV.parts[PV.i]; if (!PV.d || !v || !p) return;
  const at = v.currentTime, all = PV.parts.reduce((a, x) => a + x.end_s - x.start_s, 0), before = PV.parts.slice(0, PV.i).reduce((a, x) => a + x.end_s - x.start_s, 0);
  const inside = !v.seeking && at >= p.start_s - .5;
  if (inside && at >= p.end_s && !v.paused) { if (PV.i + 1 < PV.parts.length) pvGo(PV.i + 1); else v.pause(); }
  $("#pvprog").style.width = Math.min(100, 100 * (before + (inside ? Math.max(0, Math.min(at, p.end_s) - p.start_s) : 0)) / all) + "%";
  $("#pvat").textContent = `${PV.each ? "Short" : "Part"} ${PV.i + 1} of ${PV.parts.length} · ${hms(Math.max(at, p.start_s))} in the stream`;
  PV.raf = requestAnimationFrame(pvTick);
}
function pvToggle() {
  const v = $("#pvv"), p = PV.parts[PV.i]; if (!v || !p) return;
  if (!v.paused) return v.pause();
  if (v.currentTime >= p.end_s) return pvGo(PV.i + 1 < PV.parts.length ? PV.i : 0);
  v.play().catch(() => {});
}
function pvKey(e) {
  const k = e.key; e.stopPropagation();
  if (k === "Escape") pvClose();
  else if (k === "ArrowRight") pvGo(PV.i + 1);
  else if (k === "ArrowLeft") pvGo(PV.i - 1);
  else if (k === " " && e.target.tagName !== "BUTTON") pvToggle();
  else if (k === "Tab") {
    const bs = [...PV.d.querySelectorAll("button")], i = bs.indexOf(document.activeElement);
    bs[(i + (e.shiftKey ? -1 : 1) + bs.length) % bs.length].focus();
  } else return;
  e.preventDefault();
}
function pvClose() {
  if (!PV.d) return;
  cancelAnimationFrame(PV.raf); const v = $("#pvv"); if (v) { v.onerror = null; v.pause(); v.removeAttribute("src"); v.load(); }
  PV.d.remove(); PV.d = null; PV.back?.focus?.();
}
// What was asked for, until it is made. Finished ones lead to the result
function ssWork() {
  const el = $("#sswork"); if (!el) return;
  const mine = SS.reqs.filter(r => !state.project || r.project_id === state.project.id);
  const html = mine.map(r => {
    const see = r.reel_id ? `<button onclick="openReel('${r.reel_id}', 3)">Review it</button>` : `<button onclick="ssGo('${SS.counts.working ? "working" : "ready"}')">See it</button>`;
    const wait = r.status === "queued" || r.status === "working";
    return `<div class="ssreq"><span class="ssdot">${r.status === "working" ? `<span class="spin"></span>` : r.status === "done" ? `<span style="color:var(--good)">${ic("check")}</span>` : r.status === "failed" ? `<span class="err">${ic("x")}</span>` : ""}</span>
      <span class="grow"><b>${esc(r.title)}</b> <span class="muted small">${esc(r.format_name)}</span>${r.error ? `<div class="small err">${esc(r.error)}</div>` : ""}</span>
      <span class="small muted">${r.status === "queued" ? esc(r.step || "Waiting") : r.status === "working" ? esc(r.step || "Working") : r.status === "done" ? esc(r.step || "Cut") : ""}</span>
      ${r.status === "done" ? see : ""}${r.status === "working" ? "" : `<button class="ghost icon" title="${wait ? "Don't make it" : "Clear from this list"}" aria-label="${wait ? "Don't make it" : "Clear from this list"}" onclick="ssDrop('${r.id}')">${ic("x")}</button>`}</div>`; }).join("");
  if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html ? `<div class="card ssreqs" aria-live="polite">${html}</div>` : ""; }
}
async function ssDrop(id) { try { await api(`/v1/shorts/requests/${id}`, { method: "DELETE" }); SS.reqs = SS.reqs.filter(r => r.id !== id); ssWork(); } catch (e) { toast(e.message); } }
function ssGo(st) { SS.state = st; setTab("shorts"); }
function ssScan() {
  const el = $("#ssscan"), c = SS.cat, sp = c.scan_progress; if (!el) return;
  const left = t => t < 90 ? `${Math.max(5, Math.round(t / 5) * 5)} s` : `${Math.round(t / 60)} min`;
  const pc = sp ? Math.round(sp.progress * 100) : 0;
  const html = !c.analysed || c.scanned ? "" : c.scanning
    ? `<div class="card"><span class="spin"></span> <b>${esc(c.scanning)}…</b>${sp ? ` <span class="small muted">Step ${sp.step} of ${sp.steps} · ${pc}%${sp.eta_s != null ? ` · about ${left(sp.eta_s)} left in this step` : ""}</span><div class="overall" style="margin-top:10px"><i style="width:${pc}%"></i></div>` : ""}</div>`
    : `<div class="card row"><div class="grow"><b>Find the boss fights</b><div class="small muted">Stories, death counts and boss Shorts need every fight, death and win of this stream. It runs once, in the background.</div></div><button class="primary" onclick="ssFind(this)">${ic("spark")} Find boss fights</button></div>`;
  if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html; }
}
async function ssFind(btn) {
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Starting…`;
  try { await api(`/v1/projects/${state.project.id}/formats/scan`, { method: "POST" }); SS.key = ""; } catch (e) { toast(e.message); }
  refresh();
}

// ---------- Your Shorts: one queue for everything ----------
function ssCounts(c) {
  SS.counts = c; const el = $("#tn-shorts"); if (el) el.textContent = c.ready || "";
}
async function ssBadge() {
  clearTimeout(SS.badgeT);
  try { const n = (await api("/v1/shorts?limit=1")).counts.ready; const el = $("#ssnav"); if (el) el.textContent = n || ""; } catch { /* next time */ }
  SS.badgeT = pollLater(ssBadge, 30000);
}
function ssShow(st) { SS.state = st; SS.limit = 60; SHP.ids.clear(); $("#tabbody").dataset.sig = ""; refresh(); }
async function renderShorts() {
  const body = $("#tabbody"); if (!body) return;
  const pid = state.project?.id || null, st = SS.state, seq = NAV.seq;
  const ratingsP = pid ? api(`/v1/projects/${pid}/ratings`).catch(() => ({})) : Promise.resolve({});
  const [s, ratings] = await Promise.all([api(`/v1/shorts?${pid ? `project_id=${pid}&` : ""}state=${st}&limit=${SS.limit}`), ratingsP, loadMusic().catch(() => null)]);
  if (navStale(seq) || (state.project?.id || null) !== pid || state.tab !== "shorts" || SS.state !== st) return;
  SS.reqs = s.requests; ssCounts(s.counts);
  if (!pid) { const el = $("#ssnav"); if (el) el.textContent = s.counts.ready || ""; }
  state._shortsBusy = s.counts.working > 0 || s.auto > 0 || ssBusyReqs().length > 0 || s.shorts.some(c => c.music.work?.busy || c.progress);
  const reels = st === "ready" ? s.montages.filter(r => r.status !== "done") : st === "exported" ? s.montages.filter(r => r.status === "done") : [];
  if (!$("#sswork", body)) delete body.dataset.sig, body.innerHTML = `<div id="sswork"></div><div class="filters" id="ssstates"></div><div id="sslist"></div>`;
  ssWork();
  $("#ssstates").innerHTML = SS_STATES.filter(([k]) => k === st || k === "ready" || s.counts[k]).map(([k, l]) => `<button class="chip ${k === st ? "on" : ""}" aria-pressed="${k === st}" onclick="ssShow('${k}')">${l} <span>${s.counts[k]}</span></button>`).join("");
  // Redrawn only when something changed: a redraw stops a playing video and closes open panels
  const sig = JSON.stringify([pid, st, s.total, reels, s.shorts.map(c => [c.id, c.state, c.modified, c.title, c.chosen, c.error, c.youtube, c.music, c.progress && Math.round(c.progress.progress * 20)]), ratings]);
  if (state._editing || body.dataset.sig === sig) return;
  if ([...body.querySelectorAll("video")].some(v => !v.paused)) return;
  body.dataset.sig = sig;
  const [none, why] = SS_EMPTY[st];
  $("#sslist").innerHTML = `${reels.map(ssReel).join("")}${s.shorts.length ? `<div class="shbar" id="shbar"></div><div class="shorts">${s.shorts.map(c => shortCard(c, ratings[c.candidate_id])).join("")}</div>
      ${s.total > s.shorts.length ? `<div class="row" style="justify-content:center;margin-top:16px"><button onclick="SS.limit += 60; refresh()">Show more (${s.total - s.shorts.length} left)</button></div>` : ""}`
    : reels.length ? "" : `<div class="empty"><b>${none}</b>${why}${pid && st === "ready" ? `<div class="row"><button class="primary" onclick="setTab('make')">Create Shorts</button></div>` : ""}</div>`}`;
  const where = `${pid}|${st}`, here = new Set(s.shorts.map(c => c.id));
  if (SHP.pid !== where) { SHP.pid = where; SHP.ids.clear(); }
  for (const id of SHP.ids) if (!here.has(id)) SHP.ids.delete(id);  // only what you can see is ever deleted
  shpDraw();
}
const BOSS_STATUS = { picking: "Reading boss fights", review: "Ready to review", rendering: "Generating", done: "Exported" };
function ssReel(r) {
  return `<div class="rec"><div class="grow"><div class="name">${esc(r.name)}</div><div class="small muted">Boss montage · ${esc(BOSS_STATUS[r.status] || r.status)} · ${r.moments} boss moment${r.moments === 1 ? "" : "s"}, ${r.picks} in the cut</div></div>
    <button onclick="openReel('${r.id}', 3)">${r.status === "done" ? "Open" : "Review"}</button><button class="ghost" onclick="bossDelete('${r.id}')">Delete</button></div>`;
}
async function bossDelete(id) {
  if (!await askBox({ title: "Delete this boss montage?", ok: "Delete montage", danger: true, body: "The exported video and your original files stay. Only this montage and its edit are removed." })) return;
  try { await api(`/v1/reels/${id}`, { method: "DELETE" }); toast("Deleted"); refresh(); } catch (e) { toast(e.message); }
}
// The decision on a Short, by its state
function ssActions(c) {
  const b = (act, label, icon, cls = "", tip = "") => `<button class="${cls}" ${tip ? `title="${tip}"` : ""} onclick="ssAct('${act}','${c.id}',this)">${ic(icon)} ${label}</button>`;
  const edit = `<button onclick="openEditor('${c.id}')" title="Trim, add footage, text and effects">${ic("scissors")} Edit</button>`;
  if (c.state === "ready") return b("approve", "Approve", "check", "primary", "Saves it in your Shorts folder. Nothing is uploaded") + edit + b("reject", "Reject", "x", "ghost");
  if (c.state === "draft") return b("approve", "Render and approve", "check", "primary") + edit;
  if (c.state === "exported") return `<button class="primary" onclick="pbOpen('clip','${c.id}')">${ic("export")} Publish</button>` + edit;
  if (c.state === "rejected") return b("reopen", "Bring back", "undo") + edit;
  if (c.state === "failed") return b("approve", "Try again", "refresh", "primary") + edit;
  return edit;
}
async function ssAct(act, id, btn) {
  btn.disabled = true;
  try {
    const r = await api(`/v1/clips/${id}/${act}`, { method: "POST" });
    toast(act === "approve" ? (r.status === "exported" ? "Approved and saved in your Shorts folder" : "Approved. It is saved when the render finishes") : act === "reject" ? "Rejected. You can bring it back from Rejected" : act === "again" ? "Making another version. This one stays" : "Back in To review");
    refresh(); ssBadge();
  } catch (e) { toast(e.message, 4000); }
  btn.disabled = false;
}

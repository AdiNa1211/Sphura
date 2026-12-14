// Start and end screens in the editor: generate ideas, preview, edit, pick one for the start or
// the end of the Short. Nothing is added unless you press "Use". The choice lives in
// ed.st.screens ({start, end}); exports join the screen videos to the Short.
const edScr = { items: { start: [], end: [] }, sel: { start: null, end: null }, busy: { start: false, end: false }, err: "", clip: null, t: {}, play: null };
const SCR_THEMES = { crimson: "#E23B35", ember: "#F26B21", gold: "#F2B84B", ice: "#6CC8F5", violet: "#9B5CFF", bone: "#F1ECE2" };
const SCR_STYLES = { start: { versus: "Versus split", impact: "Brush statement", question: "Question headline", poster: "Key-art poster", cinematic: "Film still" }, end: { channel: "NodzZone card", brand: "Brand card", banner: "Painted banner", thanks: "Sign-off", spotlight: "Stacked wordmark" } };
// Designs made before the redesign are drawn with their closest new layout
const SCR_OLD = { start: { banner: "question", panel: "cinematic" }, end: { lower: "thanks", poster: "spotlight" } };
const SCR_SLOTS = { start: ["Start screen", "Plays before the Short"], end: ["End screen", "Plays after the Short, with the Subscribe message"] };

async function edScrLoad() {
  edScr.clip = ed.st.id;
  try {
    const r = (await api(`/v1/clips/${ed.st.id}/screens`)).items;
    for (const k of ["start", "end"]) {
      edScr.items[k] = r.filter(i => i.kind === k).reverse();
      const used = ed.st.screens?.[k]?.id;
      edScr.sel[k] = edScr.items[k].some(i => i.id === used) ? used : edScr.items[k][0]?.id || null;
    }
  } catch (e) { edScr.err = e.message; }
  if (ed.tab === "screens") edInspector();
  if (ed.sel?.kind === "scr") edScrStill(ed.sel.i);
}
const edScrItem = k => edScr.items[k].find(i => i.id === edScr.sel[k]);

async function edScrGenerate(kind) {
  if (edScr.busy[kind]) return;
  edScr.busy[kind] = true; edScr.err = ""; edInspector();
  try {
    const r = await api(`/v1/clips/${ed.st.id}/screens/generate`, { method: "POST", body: { kind, n: 5 } });
    edScr.items[kind] = [...r.items, ...edScr.items[kind]].slice(0, 12);
    edScr.sel[kind] = r.items[0]?.id || edScr.sel[kind];
  } catch (e) { edScr.err = e.message; }
  edScr.busy[kind] = false; edInspector();
}
function edScrPick(kind, id) { edScr.sel[kind] = id; edInspector(); }

// Edits re-draw the screen on the server after a short typing pause.
function edScrEdit(kind, patch) {
  const it = edScrItem(kind); if (!it) return;
  Object.assign(it, patch);
  clearTimeout(edScr.t[kind]);
  edScr.t[kind] = setTimeout(async () => {
    try {
      const r = await api(`/v1/screens/${it.id}`, { method: "PUT", body: patch });
      Object.assign(it, r);
      const used = ed.st.screens?.[kind];
      if (used && used.id === it.id) { used.duration_s = r.duration_s; used.title = r.title.replace(/\*/g, ""); ed.pending = "Edit " + SCR_SLOTS[kind][0].toLowerCase(); edCommit(); edDraw(); }
      edScr.err = "";
    } catch (e) { edScr.err = e.message; }
    if (ed.tab === "screens" && !document.activeElement?.matches?.("#edinspector input[type=text]")) edInspector();
    else document.querySelectorAll("#edinspector .scrcard.on img").forEach(im => im.src = it.thumb);
    if (edScr.play?.dataset?.still === kind) edScr.play.src = it.thumb;
  }, 600);
}
function edScrUse(kind) {
  const it = edScrItem(kind); if (!it) return;
  ed.st.screens = { ...(ed.st.screens || {}), [kind]: { id: it.id, duration_s: it.duration_s, title: it.title.replace(/\*/g, "") } };
  edCommit(`Add ${SCR_SLOTS[kind][0].toLowerCase()}`); edInspector(); edDrawScr();
}
function edScrClear(kind) {
  const s = { ...(ed.st.screens || {}) }; delete s[kind]; ed.st.screens = s;
  if (ed.sel?.kind === "scr" && ed.sel.i === kind) ed.sel = null;
  edCommit(`Remove ${SCR_SLOTS[kind][0].toLowerCase()}`); edInspector(); edDrawScr(); edToolbar();
}
async function edScrDelete(kind, id) {
  try { await api(`/v1/screens/${id}`, { method: "DELETE" }); } catch (e) { return toast(e.message); }
  edScr.items[kind] = edScr.items[kind].filter(i => i.id !== id);
  if (ed.st.screens?.[kind]?.id === id) edScrClear(kind);
  edScr.sel[kind] = edScr.items[kind][0]?.id || null; edInspector();
}
// Plays a screen over the preview frame, as it will look at the start or end of the export.
function edScrPlay(kind, id) {
  const fr = $("#edframe"), it = edScr.items[kind].find(i => i.id === id) || edScrItem(kind); if (!fr || !it) return;
  edScrStop();
  const v = document.createElement("video");
  v.className = "edscrov"; v.src = it.video; v.autoplay = true; v.playsInline = true; v.muted = true; v.onended = edScrStop; v.onclick = edScrStop;
  fr.appendChild(v); edScr.play = v; v.play().catch(() => {});
}
// Play from the start: the start screen first, then the Short; the end screen follows it.
function edScrBefore(v) {
  const u = ed.st.screens?.start; if (!u || ed.orig || edNow() > 0.05 || ed.scrDone) return false;
  const fr = $("#edframe"); if (!fr) return false;
  edScrStop();
  const el = document.createElement("video");
  el.className = "edscrov"; el.src = u.video; el.autoplay = true; el.playsInline = true; el.muted = true;
  const go = () => { edScrStop(); ed.scrDone = true; edPlay(); ed.scrDone = false; };
  el.onended = go; el.onclick = go; fr.appendChild(el); edScr.play = el; el.play().catch(go);
  edScrHead("start", el);
  return true;
}
function edScrArmEnd(v) {
  const u = ed.st.screens?.end; if (!u || ed.orig) return;
  v.addEventListener("ended", () => { if (edNow() >= edTotal() - 0.3) edScrPlayUsed("end"); }, { once: true });
}
function edScrPlayUsed(kind) {
  const u = ed.st.screens?.[kind], fr = $("#edframe"); if (!u || !fr) return;
  edScrStop();
  const el = document.createElement("video");
  el.className = "edscrov"; el.src = u.video; el.autoplay = true; el.playsInline = true; el.muted = true; el.onended = edScrStop; el.onclick = edScrStop;
  fr.appendChild(el); edScr.play = el; el.play().catch(() => {});
  if (kind === "end") edScrTracks();
  edScrHead(kind, el);
}
// Imported audio that runs on past the Short plays under the end screen
function edScrTracks() {
  const total = edTotal(), end = total + (+ed.st.screens?.end?.duration_s || 0);
  edScr.snd = (ed.st.tracks || []).filter(t => !t.mute && t.start_s < end && t.start_s + (t.src_out_s - t.src_in_s) > total).map(t => {
    const a = new Audio(`/v1/clips/${ed.st.id}/track/${t.id}`), lead = t.start_s - total;
    a.volume = Math.min(1, 10 ** ((t.gain_db || 0) / 20));
    a.currentTime = t.src_in_s + Math.max(0, -lead);
    a.tid = lead > 0 ? setTimeout(() => a.play().catch(() => {}), lead * 1000) : 0;
    if (lead <= 0) a.play().catch(() => {});
    a.tend = setTimeout(() => a.pause(), (lead + t.src_out_s - t.src_in_s) * 1000);
    return a;
  });
}
// Walk the playhead across the screen's block while it plays
function edScrHead(kind, el) {
  const tick = () => {
    if (edScr.play !== el || !ed) return;
    const pps = ed.pps, t = (kind === "start" ? 0 : edScrOff() + edTotal()) + (el.currentTime || 0);
    const ph = $("#edph"); if (ph) ph.style.transform = `translateX(${t * pps}px)`;
    edTimeText(edTC(t), `/ ${edTC(edSpan())}`);
    requestAnimationFrame(tick);
  };
  tick();
}
function edScrStop() {
  edScr.play?.remove(); edScr.play = null;
  (edScr.snd || []).forEach(a => { clearTimeout(a.tid); clearTimeout(a.tend); a.pause(); }); edScr.snd = [];
}
function edScrEditText(kind) {  // double-click a screen on the timeline: straight to its text
  edScrFocus(kind);
  setTimeout(() => { const t = $('#edinspector input[aria-label="Main text"]') || $('#edinspector input[aria-label="Second line"]'); t?.focus(); t?.select(); }, 60);
}
function edScrFocus(kind) {
  edScr.sel[kind] = ed.st.screens?.[kind]?.id || edScr.sel[kind];
  ed.sel = { kind: "scr", i: kind }; ed.multi = []; edMarkSel(); edInspector(); edToolbar();
  const ins = $("#edinspector"); if (ins) ins.scrollTop = 0;
  edScrStill(kind);
}
// The selected screen's frame over the preview, so its edits are seen where they land.
// Click it to play the screen; any other selection takes it away (edMarkSel).
function edScrStill(kind) {
  const fr = $("#edframe"), u = ed.st.screens?.[kind];
  const it = u && edScr.items[kind].find(i => i.id === u.id);
  if (!fr || !it || ed.orig) return;
  edScrStop();
  const im = document.createElement("img");
  im.className = "edscrov"; im.src = it.thumb; im.alt = ""; im.dataset.still = kind;
  im.title = "Click to play this screen"; im.onclick = () => edScrPlayUsed(kind);
  fr.appendChild(im); edScr.play = im;
}
// Drag the right edge of a screen on the timeline to change how long it plays.
function edScrResize(ev, kind) {
  ev.preventDefault(); ev.stopPropagation(); edScrFocus(kind);
  const u = ed.st.screens?.[kind]; if (!u) return;
  const [lo, hi] = kind === "start" ? [1, 5] : [1.5, 8], x0 = ev.clientX, d0 = +u.duration_s;
  let raf = 0;
  const move = e => {
    u.duration_s = Math.round(Math.min(hi, Math.max(lo, d0 + (e.clientX - x0) / ed.pps)) * 10) / 10;
    if (!raf) raf = requestAnimationFrame(() => { raf = 0; edDraw(); });
  };
  const up = async () => {
    window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up);
    if (Math.abs(u.duration_s - d0) < 0.05) return;
    const it = edScrItem(kind);
    if (it && it.id === u.id) { edScrEdit(kind, { duration_s: u.duration_s }); edInspector(); return; }
    try { await api(`/v1/screens/${u.id}`, { method: "PUT", body: { duration_s: u.duration_s } }); }
    catch (e) { u.duration_s = d0; edDraw(); return toast(e.message); }
    edCommit(`Change ${SCR_SLOTS[kind][0].toLowerCase()} length`); edDraw(); edInspector();
  };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}
function edDrawScr() { edDraw(); }

function edScrBox(kind, focus = false) {
  const [label, hint] = SCR_SLOTS[kind], list = edScr.items[kind], it = edScrItem(kind), used = ed.st.screens?.[kind];
  const cards = list.map(i => `<button class="scrcard ${i.id === edScr.sel[kind] ? "on" : ""} ${used?.id === i.id ? "used" : ""}" onclick="edScrPick('${kind}','${i.id}')" aria-pressed="${i.id === edScr.sel[kind]}" title="${esc(i.title.replace(/\*/g, ""))}">
      <img src="${esc(i.thumb)}" alt="${esc(i.title.replace(/\*/g, ""))}" loading="lazy">${used?.id === i.id ? `<b>In use</b>` : ""}</button>`).join("");
  const sw = it ? Object.entries(SCR_THEMES).map(([k, c]) => `<button class="scrsw ${it.theme === k ? "on" : ""}" style="background:${c}" aria-label="${k} theme" aria-pressed="${it.theme === k}" onclick="edScrEdit('${kind}',{theme:'${k}'});edInspector()"></button>`).join("") : "";
  const dur = kind === "start" ? [1, 5] : [1.5, 8];
  const edit = it ? `<div class="scredit">
      <div class="edrow"><label>Design</label><select aria-label="Design" onchange="edScrEdit('${kind}',{style:this.value});edInspector()">${Object.entries(SCR_STYLES[kind]).filter(([k]) => k !== "versus" || it.style === "versus").map(([k, l]) => `<option value="${k}" ${(SCR_OLD[kind][it.style] || it.style) === k ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      ${it.style === "channel" ? `<div class="edhint" style="margin:0 0 6px">The NodzZone wordmark is the picture itself. Edit the message below.</div>` : `      <div class="edrow"><label>${kind === "end" ? "Channel" : "Title"}</label><input type="text" class="grow" maxlength="48" aria-label="Main text" value="${esc(it.title)}" oninput="edScrEdit('${kind}',{title:this.value})"></div>
      ${kind === "start" ? `<div class="edhint" style="margin:-2px 0 6px">Wrap a word in *stars* to paint it in the accent colour.</div>` : ""}
`}
      <div class="edrow"><label>${kind === "end" ? "Message" : "Second line"}</label><input type="text" class="grow" maxlength="60" aria-label="Second line" value="${esc(it.sub)}" oninput="edScrEdit('${kind}',{sub:this.value})"></div>
      ${it.style === "channel" ? "" : `      <div class="edrow"><label>${kind === "end" ? "Kicker" : "Game tag"}</label><input type="text" class="grow" maxlength="60" aria-label="Small label" value="${esc(it.tag)}" oninput="edScrEdit('${kind}',{tag:this.value})"></div>
`}
      <div class="edrow"><label>Colours</label><span class="scrsws">${sw}<input type="color" aria-label="Own accent colour" value="#${esc(it.accent || (SCR_THEMES[it.theme] || "#F26B21").slice(1))}" onchange="edScrEdit('${kind}',{accent:this.value.slice(1)});edInspector()"></span></div>
      <div class="edrow"><label>Text size</label><input type="range" min="60" max="150" step="5" aria-label="Text size" value="${Math.round((it.scale || 1) * 100)}" oninput="this.nextElementSibling.textContent=this.value+'%';edScrEdit('${kind}',{scale:this.value/100})"><span class="val">${Math.round((it.scale || 1) * 100)}%</span></div>
      <div class="edrow"><label>Length</label><input type="range" min="${dur[0] * 10}" max="${dur[1] * 10}" step="1" aria-label="Length in seconds" value="${Math.round(it.duration_s * 10)}" oninput="this.nextElementSibling.textContent=(this.value/10).toFixed(1)+' s';edScrEdit('${kind}',{duration_s:this.value/10})"><span class="val">${it.duration_s.toFixed(1)} s</span></div>
      <div class="row" style="margin-top:8px;gap:6px;flex-wrap:wrap">
        <button onclick="edScrPlay('${kind}','${it.id}')">${ic("play")} Preview</button>
        ${used?.id === it.id ? `<button onclick="edScrClear('${kind}')">${ic("trash")} Remove from Short</button>` : `<button class="primary" onclick="edScrUse('${kind}')">${ic("plus")} Use as ${label.toLowerCase()}</button>`}
        <button class="ghost" onclick="edScrDelete('${kind}','${it.id}')" aria-label="Delete this option">${ic("trash")}</button></div></div>` : "";
  const gen = `<div class="row" style="gap:6px"><button class="${list.length ? "" : "primary"}" onclick="edScrGenerate('${kind}')" ${edScr.busy[kind] ? "disabled" : ""}>${edScr.busy[kind] ? `<span class="spin"></span> Writing options…` : `${ic("spark")} ${list.length ? "Regenerate" : kind === "end" ? "Generate end screens" : "Generate start screens"}`}</button></div>`;
  const head = `<h2>${label}</h2>
    <div class="edhint" style="margin:0 0 8px">${hint}.${used ? ` In use: <b>${esc(used.title)}</b> (${(+used.duration_s).toFixed(1)} s).` : " Not added: the Short has none."}${focus ? " Drag its right edge on the timeline to change the length." : ""}</div>`;
  if (focus) return `<div class="sect">${head}${edit}
    <h3 class="small muted" style="margin:14px 0 6px">Other designs</h3>${gen}
    ${list.length ? `<div class="scrgrid">${cards}</div>` : ""}</div>`;
  return `<div class="sect">${head}${gen}
    ${list.length ? `<div class="scrgrid">${cards}</div>` : ""}${edit}</div>`;
}
function edScrTab() {
  if (edScr.clip !== ed.st.id) { edScr.clip = ed.st.id; setTimeout(edScrLoad, 0); }
  const err = edScr.err ? `<div class="edhint" style="color:var(--bad)">${esc(edScr.err)}</div>` : "";
  const f = ed.sel?.kind === "scr" && ed.st.screens?.[ed.sel.i] ? ed.sel.i : null;
  if (f) return `${err}${edScrBox(f, true)}
    <button class="ghost small" onclick="ed.sel=null;edMarkSel();edTab('screens')">Show both screens</button>`;
  return `${err}${edScrBox("start")}${edScrBox("end")}
    <div class="edhint">Screens are never added on their own. Nothing from Make Shorts touches them. Exports play the start screen first and the end screen last; the Subscribe message exists only on end screens.</div>`;
}

// Timeline chips: the start screen sits before the Short, the end screen after it.
function edScrOff() { return ed && !ed.orig ? +ed.st.screens?.start?.duration_s || 0 : 0; }
function edScrTail() { return ed && !ed.orig ? +ed.st.screens?.end?.duration_s || 0 : 0; }
function edSpan() { return edTotal() + edScrOff() + edScrTail(); }
function edScrBlocks(total, pps) {
  const s = ed.st.screens || {};
  const chip = k => s[k] ? `<button class="edblk scr ${k} ${edIsSel("scr", k) ? "on" : ""}" data-scr="${k}" style="transform:translateX(${edScrX(k, total, pps)}px);width:${Math.max(24, s[k].duration_s * pps)}px" title="${SCR_SLOTS[k][0]}: ${esc(s[k].title)} · ${(+s[k].duration_s).toFixed(1)} s. ${k === "start" ? "The Short begins right after it." : "Plays right after the Short."}"><span>${esc(String(s[k].title || SCR_SLOTS[k][0]).slice(0, 40))} · ${(+s[k].duration_s).toFixed(1)} s</span><i class="edscrh" title="Drag to change length"></i></button>` : "";
  return chip("start") + chip("end") || `<span class="ednone">No start or end screen: add one from the Screens tab</span>`;
}
// Timeline x of a screen: the start sits at 0, the end right after the Short.
function edScrX(k, total, pps) { return k === "start" ? 0 : (edScrOff() + total) * pps; }

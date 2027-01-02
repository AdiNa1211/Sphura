// SPHURA timeline editor (loaded before the main script; shares its globals)
// ---------- Timeline editor ----------
function edMax() { return ed?.st?.max_s || 180; }
function edOpen() { return !!(ed && $("#edtl")); }
function edLeaveOk() {
  // Edits autosave; leaving sends any pending save. Only a failed save asks first
  if (!edOpen()) return true;
  edCommit();
  if (ed.conflict || ed.saveError) {
    if (!confirm("Your latest changes to this Short couldn't be saved.\n\nLeave anyway and lose them?")) return false;
    ed.dirty = false; return true;
  }
  if (ed.dirty) edSave(true);
  return true;
}
window.addEventListener("beforeunload", e => {
  if (!edOpen()) return;
  edCommit();
  if (ed.dirty && !ed.conflict) edSave(true);
  if (ed.conflict || ed.saveError) { e.preventDefault(); e.returnValue = ""; }
});

// ---------- History (undo/redo) and autosave ----------
// Every change is detected by comparing the editable state after a pointer release, a field
// change or a typing pause, so no edit can skip the history. Sites only name the step.
const ED_KEYS = ["segments", "overlays", "fx_off", "caption_bar", "speed", "fx", "seg_audio", "tracks", "markers", "captions", "narration", "caption_style", "export_preset", "mix", "quiet", "cover", "canvas", "split", "stickers", "screens", "color", "enhance", "motion", "sounds", "super_res"];
// What a preview render shows (on-screen text, stickers and markers are drawn live, so they don't count)
const ED_RENDER_KEYS = ["segments", "fx_off", "caption_bar", "speed", "fx", "seg_audio", "tracks", "narration", "mix", "canvas", "split", "color", "enhance", "sounds"];
function edRenderKey() { const s = ed.st; return JSON.stringify(ED_RENDER_KEYS.map(k => s[k])); }
function edSnap() {
  const s = ed.st;
  return JSON.stringify({ segments: s.segments, overlays: s.overlays, fx_off: s.fx_off, caption_bar: !!s.caption_bar,
    speed: s.speed, fx: s.fx, seg_audio: s.seg_audio, tracks: s.tracks, markers: s.markers, captions: s.captions, narration: s.narration, caption_style: s.caption_style, export_preset: s.export_preset, mix: s.mix, quiet: s.quiet, cover: s.cover, canvas: s.canvas, split: s.split, stickers: s.stickers, screens: s.screens, color: s.color, enhance: s.enhance, motion: s.motion, sounds: s.sounds, super_res: s.super_res });
}
function edDefaults(st) { st.super_res ??= {}; st.sounds ??= []; st.color ??= {}; st.enhance ??= {}; st.motion ??= {}; st.stickers ??= []; st.screens ??= {}; st.split ??= { on: false, asset_id: "", start_s: 0, end_s: 0, ratio: 0.5 }; st.canvas ??= { on: false, layers: [] }; st.cover ??= { on: false, mode: "live", top: 0.66, blur: 30, dim: 35, brand: true, live: true, name: "NODZZONE", tag: "FOLLOW THE JOURNEY" }; st.quiet ??= []; st.mix ??= { game_db: 0, music_db: 0, voice_db: 0, music_shift_s: 0 }; st.export_preset ??= "1080p60"; st.captions ??= []; st.narration ??= []; st.caption_style ??= "classic"; st.speed ??= []; st.fx ??= []; st.fx_spec ??= {}; st.seg_audio ??= st.segments.map(() => ({ gain_db: 0, mute: false })); st.tracks ??= []; st.markers ??= []; st.teaser_s ??= st.teaser_out; return st; }
function edKeys() { for (const o of [...ed.st.overlays, ...ed.st.speed, ...ed.st.fx, ...ed.st.markers, ...ed.st.captions]) if (o._k == null) o._k = ++ed.k; }
// A split changes nothing on screen: touching neighbours with the same sound are one part
function edWhole(segs, au) {
  const out = [], oau = [];
  (segs || []).forEach((g, i) => {
    const a = (au || [])[i] || {}, last = out[out.length - 1];
    if (last && Math.abs(last[1] - g[0]) < 0.001 && JSON.stringify(oau[oau.length - 1]) === JSON.stringify(a)) last[1] = g[1];
    else { out.push([g[0], g[1]]); oau.push(a); }
  });
  return { segs: out, au: oau.some(a => Object.keys(a).length) ? oau : [] };
}
function edFlags() {
  // What the preview shows vs what's edited: unrendered cuts play live from the recording
  const r = ed.rendered && JSON.parse(ed.rendered), s = ed.st, same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const bare = l => (l || []).map(p => [p.start_s, p.end_s, p.factor]);
  const wr = r && edWhole(r.segments, r.seg_audio), ws = edWhole(s.segments, s.seg_audio);
  ed.dirtyCuts = !r || !same(wr.segs, ws.segs);
  const blocks = l => (l || []).map(b => [b.type, b.start_s, b.end_s, b.params]);
  ed.dirtyFx = !!r && (!same([...r.fx_off].sort(), [...s.fx_off].sort()) || !same(blocks(r.fx), blocks(s.fx)));
  ed.dirtyBar = !!r && r.caption_bar !== !!s.caption_bar;
  ed.dirtyCanvas = !!r && (!same(r.canvas, s.canvas) || !same(r.split, s.split));
  ed.dirtySpeed = !!r && !same(bare(r.speed), bare(s.speed));
  const snd = l => (l || []).map(({ tin, tout, ...a }) => a), xf = l => (l || []).map(a => [a.tin || null, a.tout || null]);
  ed.dirtyAudio = !!r && !same(snd(wr.au), snd(ws.au));
  ed.dirtyXf = !!r && !same(xf(wr.au), xf(ws.au));
  ed.dirtyMix = !!r && (!same(r.mix, s.mix) || !same(r.sounds || [], s.sounds || []) || !same(r.narration, s.narration) || !same(r.enhance || {}, s.enhance || {}) || !same(r.tracks || [], s.tracks || []));
  ed.dirtyColor = !!r && !same(r.color || {}, s.color || {});
}
function edCommit(name) {
  if (!ed || ed.restoring) return;
  let now = edSnap(); if (now === ed.base) return;
  // Text and speed changed by hand become yours: re-planning never touches them
  const was = JSON.parse(ed.base), plain = o => JSON.stringify({ ...o, owner: undefined, src_s: undefined });
  const before = new Map([...was.overlays, ...was.speed, ...(was.fx || [])].map(o => [o._k, plain(o)]));
  for (const o of ed.st.overlays) if (before.get(o._k) !== plain(o)) o.owner = "user";
  for (const p of ed.st.speed) if (before.get(p._k) !== plain(p)) { p.owner = "user"; p.src_s = edPreToSrc(p.start_s); }
  for (const b of ed.st.fx) if (before.get(b._k) !== plain(b)) b.owner = "user";
  now = edSnap();
  ed.undo.push({ name: name || ed.pending || "Edit", state: ed.base });
  if (ed.undo.length > 100) ed.undo.shift();
  ed.redo = []; ed.base = now; ed.pending = null; ed.editAt = Date.now();
  edFlags(); edHistUI(); edQueueSave(); edNote();
}
function edRestore(state) {
  const v = JSON.parse(state);
  for (const k of ED_KEYS) ed.st[k] = v[k];
  ed.base = state;
  if (!edSelValid(ed.sel)) ed.sel = null;
  ed.multi = ed.multi.filter(edSelValid);
  edFlags(); edDraw(); edInspector(); edDrawText(edNow()); edHistUI(); edQueueSave(); edNote();
}
function edUndo() {
  if (ed.lock) return;
  edCommit(); const step = ed.undo.pop(); if (!step) return;
  if (step.voice) { ed.redo.push({ name: step.name, voice: edVoiceLines() }); edVoiceApply(step.voice, null); toast(`Undone: ${step.name}`); edHistUI(); return; }
  ed.redo.push({ name: step.name, state: edSnap() }); edRestore(step.state); toast(`Undone: ${step.name}`);
}
function edRedo() {
  if (ed.lock) return;
  edCommit(); const step = ed.redo.pop(); if (!step) return;
  if (step.voice) { ed.undo.push({ name: step.name, voice: edVoiceLines() }); edVoiceApply(step.voice, null); toast(`Redone: ${step.name}`); edHistUI(); return; }
  ed.undo.push({ name: step.name, state: edSnap() }); edRestore(step.state); toast(`Redone: ${step.name}`);
}
function edHistUI() {
  const u = $("#edundo"), r = $("#edredo"); if (!u) return;
  const last = ed.undo[ed.undo.length - 1], next = ed.redo[ed.redo.length - 1];
  u.disabled = !last; u.title = last ? `Undo: ${last.name} (Ctrl+Z)` : "Nothing to undo";
  r.disabled = !next; r.title = next ? `Redo: ${next.name} (Ctrl+Shift+Z)` : "Nothing to redo";
}
function edSaveUI(text, cls = "") { const el = $("#edsave"); if (el) { el.className = "small " + cls; el.innerHTML = text; } }
function edQueueSave() {
  if (ed.conflict) return;
  ed.dirty = true; edSaveUI("Unsaved changes", "muted");
  clearTimeout(ed.saveT); ed.saveT = setTimeout(() => edSave(), 1500);
}
function edBody(v) {
  // The editable state in the API's field names
  return { segments: v.segments, overlays: v.overlays, fx_off: v.fx_off, caption_bar: v.caption_bar,
    speed: v.speed, fx: v.fx, segment_audio: v.seg_audio, tracks: v.tracks, markers: v.markers,
    captions: v.captions.map(({ start, end, speaker, text }) => ({ start, end, speaker, text })),
    narration: v.narration.map(({ i, text }) => ({ i, text })), caption_style: v.caption_style, export_preset: v.export_preset, mix: v.mix, quiet: v.quiet, cover: v.cover, canvas: v.canvas, split: v.split, stickers: v.stickers, screens: v.screens, color: v.color, enhance: v.enhance, motion: v.motion, sounds: v.sounds, super_res: v.super_res };
}
async function edSave(leaving) {
  // Stores the edit list only (no render); the effects re-plan at the next preview or export
  clearTimeout(ed.saveT);
  if (!ed.dirty || ed.conflict) return;
  if (ed.busy && !leaving) { ed.saveT = setTimeout(() => edSave(), 1500); return; }
  if (ed.saving && !leaving) { ed.saveAgain = true; return; }
  const snap = edSnap(), now = edBody(JSON.parse(snap)), was = edBody(JSON.parse(ed.saved)), body = { render: "none", base_version: ed.st.version };
  for (const k of Object.keys(now)) if (JSON.stringify(now[k]) !== JSON.stringify(was[k])) body[k] = now[k];
  if (Object.keys(body).length === 2) { ed.dirty = false; edSaveUI(`${ic("check")} Saved`, "muted"); return; }
  const id = ed.st.id, mine = ed;
  ed.saving = true; edSaveUI(`<span class="spin"></span> Saving…`, "muted");
  try {
    const r = await fetch(`/v1/clips/${id}/editor`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), keepalive: !!leaving });
    if (mine !== ed) return; // the editor was closed or reopened meanwhile
    if (r.status === 409) {
      ed.conflict = true;
      edSaveUI(`<span class="err">Changed in another tab or window.</span> <button class="small" onclick="openEditor('${id}')">Reload</button>`);
      return;
    }
    if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
    ed.st.version = (await r.json()).version; ed.saved = snap; ed.saveError = null;
    ed.dirty = edSnap() !== snap;
    if (ed.dirty || ed.saveAgain) { ed.saveAgain = false; ed.saveT = setTimeout(() => edSave(), 300); }
    else edSaveUI(`${ic("check")} Saved`, "muted");
  } catch (e) {
    if (mine !== ed) return;
    ed.saveError = e.message; edSaveUI(`<span class="err">Not saved: ${esc(e.message)}</span>`);
    ed.saveT = setTimeout(() => edSave(), 5000);
  } finally { if (mine === ed) ed.saving = false; }
}
window.addEventListener("pointerdown", e => {
  // Working on the timeline or preview leaves a text field: keys go to the editor again
  const f = document.activeElement;
  if (edOpen() && e.target.closest("#edtl, #edframe, #edbar") && f && ["INPUT", "TEXTAREA"].includes(f.tagName)) f.blur();
  if ($("#edmenu") && !e.target.closest("#edmenu")) edMenuClose(false);
}, true);
window.addEventListener("pointerup", () => { if (edOpen()) setTimeout(() => edCommit(), 0); }, true);
document.addEventListener("click", () => { if (edOpen()) setTimeout(() => edCommit(), 0); });
document.addEventListener("change", e => { if (edOpen() && (e.target.closest("#edinspector") || !e.target.isConnected)) setTimeout(() => edCommit(), 0); });
document.addEventListener("input", e => {
  if (!edOpen() || !e.target.closest("#edinspector")) return;
  clearTimeout(ed.inT); ed.inT = setTimeout(() => edCommit(), 800); // one step per typing pause
});
document.addEventListener("wheel", e => {
  if (!edOpen() || !e.target.closest("#edtext")) return;
  clearTimeout(ed.inT); ed.inT = setTimeout(() => edCommit(), 500);
}, { passive: true });
const ED_STYLES = { plain: "Subtitle", hook: "Pop-in hook", caps: "Caps opener", bar: "Meme caption bar" };
const FX_NAMES = { cold_open: "Cold open (climax first)", zoom: "Zoom punches", shake: "Camera shake", slowmo: "Slow motion",
  flash: "Flashes & glitches", rgb: "RGB split", trail: "Motion trail", vignette: "Vignette", letterbox: "Letterbox bars", sfx: "Sound effects", detail: "Zoom in on details the narrator points at" };
const ED_TRACKS = [["video", "Video", 48], ["audio", "Game audio", 34], ["music", "Music", 34], ["text", "Text", 0], ["caps", "Captions", 0]];
const ED_SPEEDS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2];
const ED_FRAME = 1 / 30;
let ed = null;

async function openEditor(id) {
  if ($("#edglobal")) $("#edglobal").hidden = true;
  nav("editor");
  rlStop();
  stopPolling(); leaveDownloads();
  history.replaceState(null, "", "#edit/" + id);
  $("#main").innerHTML = `<div class="card"><span class="spin"></span> Opening the editor: loading the Short and its recording…</div>`;
  try {
    const st = edDefaults(await api(`/v1/clips/${id}/editor`));
    setTimeout(() => { if (ed) ed.lastNote = st.replan_note; }, 0);
    let th = {}; try { th = JSON.parse(localStorage.getItem("sphura_tracks")) || {}; } catch {}
    ed = { st, sel: null, multi: [], dirty: false, pps: 40, busy: false, audio: null, audioKey: null, undo: [], redo: [], k: 0,
      th: { closed: {}, ...th }, snap: localStorage.getItem("sphura_snap") !== "off", follow: true, loop: null, mips: new WeakMap() };
    edKeys(); ed.base = ed.saved = edSnap(); ed.rendered = st.draft_fresh ? ed.base : null; edFlags();
    renderEditor(); requestAnimationFrame(() => { if (ed?.st === st) edFitZoom(); });
    if (!st.draft_fresh && !st.source_missing && !(st.opened && st.duration > 600)) edRender("draft", true);
    if (st.voice) edVoReport();
  } catch (e) { $("#main").innerHTML = `<div class="empty"><b>Couldn't open the editor</b><span class="err">${esc(e.message)}</span><div class="row"><button onclick="openEditor('${id}')">${ic("refresh")} Try again</button></div></div>`; }
}

// ---------- Time on the Short ----------
// Speed pieces sit on the pre-speed timeline (cold open included). Unrendered cuts are drawn 1:1,
// because the speed ramps are re-planned for the new cut at the next preview.
function edLead() { return ed.dirtyCuts ? ed.st.teaser_out : ed.st.teaser_s; }
function edOut(p) {
  if (ed.dirtyCuts) return p;
  let o = p;
  for (const s of ed.st.speed) if (p > s.start_s) o += (Math.min(p, s.end_s) - s.start_s) * (1 / s.factor - 1);
  return o;
}
function edPre(o) {
  if (ed.dirtyCuts) return o;
  let pre = 0, out = 0;
  for (const s of [...ed.st.speed].sort((a, b) => a.start_s - b.start_s)) {
    if (o <= out + (s.start_s - pre)) return pre + (o - out);
    out += s.start_s - pre; pre = s.start_s;
    const len = (s.end_s - s.start_s) / s.factor;
    if (o <= out + len) return pre + (o - out) * s.factor;
    out += len; pre = s.end_s;
  }
  return pre + (o - out);
}
function edPreTotal() { return edLead() + ed.st.segments.reduce((a, [x, y]) => a + (y - x), 0); }
function edTotal() { return edOut(edPreTotal()); }
function edSegOut() {
  let t = edLead();
  return ed.st.segments.map(([a, b]) => { const r = [edOut(t), edOut(t + b - a)]; t += b - a; return r; });
}
function edPreToSrc(p) {
  // Recording time at a point of the pre-speed timeline (null inside the cold open)
  let r = p - edLead(); if (r < -1e-6) return null;
  for (const [a, b] of ed.st.segments) { if (r <= b - a + 1e-6) return +(a + Math.max(0, r)).toFixed(3); r -= b - a; }
  const l = ed.st.segments[ed.st.segments.length - 1]; return l ? l[1] : null;
}
function edOutToSrc(o) {
  const p = edPre(o);
  if (p < edLead()) { const ts = ed.st.teaser_src; return ts ? +(ts[0] + p).toFixed(3) : null; }
  return edPreToSrc(p);
}
function edSrcToOut(src) {
  // Where a moment of the recording plays in the Short (its first appearance), or null if cut out
  let t = edLead();
  for (const [a, b] of ed.st.segments) { if (src >= a - 1e-6 && src <= b + 1e-6) return edOut(t + src - a); t += b - a; }
  return null;
}
function edFx2(f) { return +(+f).toFixed(2); }
function edSpdLabel(p) { return p.freeze ? "Freeze" : edFx2(p.factor) + "×"; }
function edSpeedOut(p) { return [edOut(p.start_s), edOut(p.end_s)]; }

// ---------- Layout ----------
function renderEditor() {
  const s = ed.st, lay = edLayoutPrefs();
  const back = s.project_id ? `state.tab='shorts';openProject('${s.project_id}')` : "showNew()";
  $("#main").innerHTML = `<div class="edws" id="edws" style="--tlh:${lay.tlh}px;--insw:${lay.insw}px">
    <header class="edhead"><button class="ghost icon" onclick="${back}" data-tip="Back to Shorts" aria-label="Back to Shorts">${ic("back")}</button>
      <h1 title="${esc(s.title)}">${esc(s.title)}</h1>
      <button class="ghost icon" id="edundo" onclick="edUndo()" aria-label="Undo" disabled>${ic("undo")}</button><button class="ghost icon" id="edredo" onclick="edRedo()" aria-label="Redo" disabled>${ic("redo")}</button>
      <span class="small muted" id="edsave">${ed.dirty ? "Unsaved changes" : `${ic("check")} Saved`}</span>
      <div class="grow"></div>
      <span id="edjobs" hidden></span>
      <div class="edprev" id="edprevst" aria-live="polite"><i class="dot"></i><span id="edstatus"></span><span id="edprevact"></span></div>
      <i class="edsep"></i>
      <button id="edpubbtn" onclick="edPublish()" title="Upload the exported Short to YouTube">${ic("video")} Publish</button>
      <button class="primary" id="edexpbtn" onclick="edExportPanel()" aria-expanded="false" aria-controls="edexp">${ic("export")} Export</button>
      <div class="edexp" id="edexp" hidden role="dialog" aria-label="Export"></div></header>
    <input type="file" id="edimpfile" accept="audio/*,.mp3,.wav,.m4a,.aac,.flac,.ogg,.opus" multiple hidden onchange="edImpUpload(this.files);this.value=''">
    ${s.source_missing ? `<div class="edrelink" id="edrelink">
      <div><b>Recording not found</b> <span class="small muted">SPHURA can't open the recording this Short was cut from:</span></div>
      <div class="small faint" style="margin:4px 0 8px;word-break:break-all">${esc(s.source_path)}</div>
      <div class="small muted" style="margin-bottom:8px">It was moved, renamed or its drive isn't connected. Reconnect the drive and reopen the Short, or point SPHURA at the file's new place. Only the same recording is accepted.</div>
      <div class="row"><input type="text" id="edrelinkpath" class="grow" aria-label="New location of the recording" placeholder="New location, e.g. E:\\Game clips\\recording.mp4">
        <button onclick="edBrowseSource()">Browse…</button><button class="primary" onclick="edRelink()">Use this file</button></div></div>` : "<div></div>"}
    <div class="edmid">
      <section class="edview" aria-label="Preview">
        <div class="edviewtop"><div class="edmodes" role="group" aria-label="What the viewer shows"><button id="edm-short" class="on" onclick="edMode(false)" title="Watch and edit the Short">${ic("video")} Short</button>
          <button id="edm-rec" onclick="edMode(true)" title="See the whole recording and add more footage to the Short">${ic("reel")} Full recording</button></div><div class="grow"></div>
          <select id="edpq" aria-label="Preview quality" title="Fast (default): half size, 30 fps, a few seconds. Full: exactly like the export, much slower." onchange="localStorage.setItem('sphura_preview', this.value);edAutoQueue(true)">
            <option value="fast" ${localStorage.getItem("sphura_preview") === "full" ? "" : "selected"}>Fast preview</option><option value="full" ${localStorage.getItem("sphura_preview") === "full" ? "selected" : ""}>Full-quality preview</option></select></div>
        <div class="edstagebox"><div id="edframe" class="edframe" style="--ar:${s.out_w / s.out_h}">
          <video id="edvid" playsinline preload="auto"></video><div id="edcover" class="edcover"></div><div id="edtext" class="edtext"></div><div id="edlive" class="edlive" hidden>Live from the recording</div><div id="edwait" class="edwait" hidden role="status"><span class="spin"></span> Updating preview…</div>
          <video id="edtrimv" class="edtrimv" muted playsinline preload="auto" hidden></video><div id="edtrimlab" class="edtrimlab" hidden></div><div id="edfr" class="edfr" hidden></div></div></div>
        <div class="edbar" id="edbar" role="toolbar" aria-label="Playback"></div>
      </section>
      <div class="edsplitv" role="separator" aria-orientation="vertical" aria-label="Resize the inspector" onpointerdown="edSplitDrag(event,'insw')" ondblclick="edSplitReset('insw')"></div>
      <div class="edinsp" role="complementary" aria-label="Inspector"><div class="edtabs" id="edtabs" role="tablist" aria-label="Inspector sections"></div><div id="edinspector" role="tabpanel"></div></div>
    </div>
    <div class="edsplith" role="separator" aria-orientation="horizontal" aria-label="Resize the timeline" onpointerdown="edSplitDrag(event,'tlh')" ondblclick="edSplitReset('tlh')"></div>
    <section class="edtlpane" aria-label="Timeline">
      <div class="edtlbar"><div class="edtools" id="edtools" role="toolbar" aria-label="Edit"></div><div class="grow"></div>
        <span id="edtlhint"></span>
        <button class="${ed.snap ? "on" : ""}" id="edsnapbtn" aria-pressed="${ed.snap}" onclick="edSnapToggle()" title="Snap edges to parts, text, beats, markers and the playhead. Hold Alt while dragging to switch it off for a moment.">${ic("magnet")} Snap</button>
        <button onclick="edImpChoose()" title="Add your own audio file (MP3, WAV, M4A, AAC) as a new track">${ic("plus")} Audio</button><i class="sep"></i>
        <button onclick="edFitZoom()" title="Fit the whole Short (Z)" aria-label="Fit the whole Short">${ic("fit")}</button>
        <input type="range" id="edzoom" min="10" max="320" value="${ed.pps}" oninput="edZoomSlider(+this.value)" aria-label="Zoom" title="Zoom (Ctrl + scroll, or pinch)">
        <button onclick="edHelp()" aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)">${ic("help")}</button></div>
      <div class="edtlbody" id="edtlbody"><div class="edheads" id="edheads" role="group" aria-label="Tracks"></div>
        <div id="edtl" class="edtl" tabindex="0" aria-label="Timeline. Shift+F10 opens the menu for the selection."></div></div>
    </section></div>`;
  const tl = $("#edtl");
  tl.addEventListener("pointerdown", edDown); edXfBind(tl);
  tl.addEventListener("contextmenu", edContext);
  tl.addEventListener("scroll", edScrolled, { passive: true });
  tl.addEventListener("pointermove", edHover);
  tl.addEventListener("pointerleave", () => { const h = $("#edhov"); if (h) h.hidden = true; });
  tl.addEventListener("wheel", edWheel, { passive: false });
  tl.addEventListener("dragover", e => {
    if (!ed.orig && [...(e.dataTransfer?.types || [])].includes("Files")) e.preventDefault();
  });
  tl.addEventListener("drop", e => {
    if (ed.orig || !e.dataTransfer?.files?.length) return;
    e.preventDefault();
    edImpUpload(e.dataTransfer.files);
  });
  tl.addEventListener("dblclick", e => { const sc = e.target.closest("[data-scr]"); if (sc && !e.target.closest(".edscrh")) return edScrEditText(sc.dataset.scr); const d = e.target.closest(".edsplit"); if (d) { delete ed.th[d.dataset.tr]; edSaveTracks(); edDraw(); } });
  edSource(); edDraw(); edInspector(); edHistUI(); edNote(); pollJobs();
}

// ---------- Workspace layout: resizable inspector and timeline, kept per machine ----------
const ED_LAYOUT = { tlh: [340, 180, 0.7], insw: [340, 260, 0.45] };
function edLayoutPrefs() {
  let p = {}; try { p = JSON.parse(localStorage.getItem("sphura_edlayout")) || {}; } catch {}
  // Default timeline height fits the usual tracks without starving the viewer on short screens
  return { tlh: p.tlh || edFitTl(), insw: p.insw || ED_LAYOUT.insw[0] };
}
function edFitTl() {
  // Toolbar + ruler + the open tracks, capped so the viewer keeps most of the height
  const t = ed?.th || {}, c = t.closed || {}, h = (id, d) => (c[id] ? 14 : t[id] || d) + 5;
  const rows = h("video", 48) + h("audio", 34) + (ed?.st?.voice ? h("vo", 30) : 0) + h("music", 34) + h("text", 36) + h("caps", 36);
  return Math.round(Math.min(Math.max(200, 36 + 25 + rows + 14), innerHeight * 0.42, 380));
}
function edSplitDrag(ev, k) {
  const ws = $("#edws"), bar = ev.currentTarget; if (!ws) return;
  ev.preventDefault(); bar.classList.add("drag"); bar.setPointerCapture(ev.pointerId);
  const [, lo, hiF] = ED_LAYOUT[k], r = ws.getBoundingClientRect();
  const move = e => {
    const v = k === "tlh" ? r.bottom - e.clientY : r.right - e.clientX;
    const px = Math.round(Math.min((k === "tlh" ? r.height : r.width) * hiF, Math.max(lo, v)));
    ws.style.setProperty("--" + k, px + "px"); edWaves();
  };
  bar.onpointermove = move;
  bar.onpointerup = () => {
    bar.onpointermove = bar.onpointerup = null; bar.classList.remove("drag");
    const p = edLayoutPrefs(); p[k] = parseInt(getComputedStyle(ws).getPropertyValue("--" + k)); localStorage.setItem("sphura_edlayout", JSON.stringify(p));
    edLayout();
  };
}
function edSplitReset(k) { const p = edLayoutPrefs(); delete p[k]; localStorage.setItem("sphura_edlayout", JSON.stringify(p)); $("#edws")?.style.setProperty("--" + k, edLayoutPrefs()[k] + "px"); edLayout(); }
window.addEventListener("resize", () => { if (edOpen()) { clearTimeout(ed.rsT); ed.rsT = setTimeout(edLayout, 120); } });

function edMode(orig) {
  if (ed.orig === orig) return;
  ed.orig = orig; ed.sel = null; ed.multi = []; edSetMarks(null, null); edSource(); edInspector();
}
function edSource() {
  const v = $("#edvid"), orig = !!ed.orig;
  ed.live = false; v.muted = false; ed.gm?.pause(); ed.mus?.pause(); $("#edframe")?.classList.remove("live"); if ($("#edlive")) $("#edlive").hidden = true;
  $("#edm-short")?.classList.toggle("on", !orig); $("#edm-rec")?.classList.toggle("on", orig);
  v.src = orig ? `/v1/clips/${ed.st.id}/source` : (ed.st.has_draft ? `/v1/clips/${ed.st.id}/draft.mp4?v=${Date.now()}` : `/v1/clips/${ed.st.id}/video`);
  $("#edframe").style.setProperty("--ar", orig ? 16 / 9 : ed.st.out_w / ed.st.out_h);
  v.ontimeupdate = v.onseeked = edTick; v.onplay = v.onpause = () => { const b = $("#edplaybtn"); if (b) { b.innerHTML = v.paused ? ic("play") : ic("pause"); b.setAttribute("aria-label", v.paused ? "Play" : "Pause"); } if (v.paused) { ed.mus?.pause(); ed.gm?.pause(); edAutoQueue(); } };
  if (orig) { const seg = ed.st.segments[ed.sel?.kind === "seg" ? ed.sel.i : 0]; v.onloadedmetadata = () => v.currentTime = seg[0]; }
  else v.onloadedmetadata = null;
  if (!orig && ed.dirtyCuts) { v.removeAttribute("src"); edLiveSync(); }
  if ($("#edtl")) edSourceView();
}
async function edBrowseSource() {
  try { const r = await api("/v1/library/choose-file", { method: "POST" }); if (r.path) $("#edrelinkpath").value = r.path; } catch (e) { toast(e.message); }
}
async function edRelink() {
  const path = $("#edrelinkpath").value.trim(); if (!path) return toast("Pick the recording's new location first");
  try {
    await api(`/v1/assets/${ed.st.asset_id}/relink`, { method: "POST", body: { path } });
    toast("Found it. Every Short from this recording uses the new location."); openEditor(ed.st.id);
  } catch (e) { toast(e.message); }
}
function edBtn(label, on, why, fn, cls = "", aria = "") {
  return `<button class="${cls}" ${on ? "" : "disabled"} title="${esc(on ? "" : why)}" ${aria ? `aria-label="${esc(aria)}"` : ""} onclick="${fn}">${label}</button>`;
}
function edSplitOk() {
  if (ed.sel?.kind === "imp" && edSelValid(ed.sel)) return edImpSplitOk(ed.sel.i);
  const t = edNow(), so = edSegOut();
  return !ed.orig && so.some(([a, b]) => t > a + 0.3 && t < b - 0.3);
}
function edToolbar() {
  // Transport under the viewer; edit tools above the timeline. Greyed-out buttons say why on hover
  const bar = $("#edbar"), tools = $("#edtools"); if (!bar || !tools) return;
  const v = $("#edvid"), paused = !v || v.paused;
  bar.innerHTML = edBtn(ic("stepb"), true, "", "edStep(-ED_FRAME)", "", "Back one frame (Left arrow)")
    + `<button onclick="edPlay()" id="edplaybtn" aria-label="${paused ? "Play" : "Pause"}" title="Play / pause (Space)">${paused ? ic("play") : ic("pause")}</button>`
    + edBtn(ic("stepf"), true, "", "edStep(ED_FRAME)", "", "Forward one frame (Right arrow)")
    + `<span id="edtime"></span>`
    + `<button class="${ed.loop ? "on" : ""}" aria-pressed="${!!ed.loop}" onclick="edLoopToggle()" aria-label="Loop" title="${ed.loop ? "Stop looping" : "Loop the selection, or the whole Short"}">${ic("loop")}</button>`;
  if (!ed.orig) {
    const items = edSelAll(), sel = ed.sel, canDel = items.some(x => x.kind === "scr" || x.kind === "snd" || x.kind === "txt" || x.kind === "stk" || x.kind === "spd" || x.kind === "mk" || x.kind === "fx" || (x.kind === "xf" && !!edXfGet(x.i))) || (items.some(x => x.kind === "seg") && ed.st.segments.length > items.filter(x => x.kind === "seg").length);
    const what = items.length > 1 ? ` ${items.length} items` : sel?.kind === "txt" ? " text" : sel?.kind === "seg" ? ` part ${sel.i + 1}` : sel?.kind === "spd" ? " speed change" : sel?.kind === "mk" ? " marker" : sel?.kind === "fx" ? " effect" : sel?.kind === "xf" ? " transition" : "";
    tools.innerHTML = `<span id="edsplitwrap">${edBtn(ic("scissors") + " Split<kbd>S</kbd>", edSplitOk(), "Move the playhead inside a part (not at its edge) to split it there", "edSplit()")}</span>`
      + edBtn(`${ic("trash")} Delete${what}<kbd>Del</kbd>`, canDel, sel?.kind === "seg" ? "A Short needs at least one part" : "Click a part, a text, an effect, a speed badge or a marker first", "edDelete()")
      + `<i class="sep"></i>` + edBtn(ic("text") + " Text", true, "", "edAddText()")
      + edBtn(ic("flag") + " Marker<kbd>B</kbd>", true, "", "edAddMarker()")
      + edBtn(ic("plus") + " Add media", true, "Add audio, an image or a video clip", "edMediaMenuBtn(this)")
      + edBtn(ic("spark") + " Effect", !ed.dirtyCuts, "Wait for the preview to update: effects are re-planned for your new cut", "edFxMenuBtn(this)")
      + `<i class="sep"></i>` + edBtn(ic("plus") + " Add footage", true, "", "edMode(true)");
  } else {
    const p = ed.pick, overlap = p && ed.st.segments.some(([a, b]) => p[0] < b && p[1] > a);
    const note = p ? `Marked ${edTC(p[0])}–${edTC(p[1])} (${(p[1] - p[0]).toFixed(1)} s)`
      : ed.mA != null ? `Start marked at ${edTC(ed.mA)}. Now mark the end.` : ed.mB != null ? `End marked at ${edTC(ed.mB)}. Now mark the start.` : "Mark a start and an end, drag across the recording, or click a moment";
    tools.innerHTML = edBtn(ic("inout") + " Mark start<kbd>I</kbd>", true, "", "edMark(0)") + edBtn("Mark end<kbd>O</kbd>", true, "", "edMark(1)")
      + edBtn(ic("plus") + " Add to Short", !!p, "Mark a start and an end first", "edAddPick()", "primary")
      + edBtn("Remove from Short", !!overlap, p ? "The marked stretch isn't in your Short" : "Mark the stretch to remove first", "edRemovePick()")
      + `<i class="sep"></i>` + edBtn(ic("back") + " Back to Short", true, "", "edMode(false)");
    bar.innerHTML += `<span class="note">${esc(note)}</span>`;
  }
  edTick();
}
function edPrevUI(cls, text, act = "") {
  const box = $("#edprevst"), st = $("#edstatus"); if (!box || !st) return;
  box.className = "edprev " + cls; st.innerHTML = text; st.title = st.textContent; $("#edprevact").innerHTML = act;
  // Preview updates run behind the editor and never lock it; only an export does (edLockSync)
  ed.prevLock = cls === "busy" && !ed.noLock; edLockSync(text, act);
}
// The one place that blocks the editor: an export, or work started with edBlocking. Shows one
// global overlay (message and Cancel), and unlocks when the work ends or fails.
function edLockSync(text, act) {
  if (text !== undefined) ed.lockMsg = [text, act];
  ed.lock = !!ed.opLock || !!ed.prevLock;
  $("#edws")?.classList.toggle("edlocked", ed.lock);
  for (const c of $("#edws")?.children || []) c.inert = ed.lock;
  let g = $("#edglobal");
  if (!ed.lock || !$("#edws")) { if (g) g.hidden = true; return; }  // never over another page
  if (!g) { g = document.createElement("div"); g.id = "edglobal"; g.className = "edglobal"; g.setAttribute("role", "alertdialog"); g.setAttribute("aria-live", "polite"); document.body.appendChild(g); }
  const [m, a] = ed.opLock ? [`<span class="spin"></span> ${esc(ed.opLock.label)}`, ed.opLock.cancel ? `<button class="small ghost" onclick="edOpCancel()">Cancel</button>` : ""] : ed.lockMsg || ["", ""];
  g.innerHTML = `<div class="edglobalbox"><div>${m}</div><div>${a}</div></div>`; g.hidden = false;
}
async function edBlocking(label, fn, cancel) {
  // Runs work that can't finish as a lightweight update behind the global lock; one at a time
  if (!ed || ed.opLock || ed.lock) return void toast("Still working: wait for it to finish");
  const mine = ed; mine.opLock = { label, cancel }; edLockSync();
  try { return await fn(); }
  catch (e) { if (ed === mine) toast(e?.message || String(e)); }
  finally { if (ed === mine) { mine.opLock = null; edLockSync(); } }
}
async function edOpCancel() { const c = ed?.opLock?.cancel; if (c) try { await c(); } catch (e) { toast(e.message); } }
function edStale() {
  return [ed.dirtyCuts && "cuts", ed.dirtyFx && "effects", (ed.dirtyBar || ed.dirtyCanvas) && "layout", ed.dirtySpeed && "speed", ed.dirtyXf && "transitions", ed.dirtyColor && "colour", (ed.dirtyAudio || ed.dirtyMix) && "sound",
    (ed.solo || null) !== (ed.prevSolo || null) && (ed.solo ? "solo" : "all tracks")].filter(Boolean);
}
function edNote() {
  // Says whether the preview shows the edits; a stale preview re-renders itself after a pause
  if (!$("#edstatus") || ed.busy) return;
  const todo = edStale();
  if (ed.st.source_missing) edPrevUI("err", "Recording not found: the preview can't update");
  else if (todo.length) edPrevUI("stale", `Preview out of date: ${todo.join(", ")}${ed.live ? " · playing live from the recording" : ""}`,
    `<button class="small ghost" onclick="edRender('draft')">Update now</button>`);
  else if (!/^Preview (updated|up to date)|^Cancelled|^Couldn|SPHURA re-planned/.test($("#edstatus").textContent) || !$("#edstatus").textContent) edPrevUI("", "Preview up to date" + edSoloNote());
  edAutoQueue();
}
function edSoloNote() { return ed.prevSolo ? ` · solo: ${{ game: "game audio", music: "music", voice: "voice-over" }[ed.prevSolo]} (not in the export)` : ""; }
function edAutoQueue(now) {
  // Re-render the preview once editing pauses: never mid-drag or while typing. Playback does not
  // wait: the render runs behind it and playback resumes on the new preview.
  clearTimeout(ed.autoT);
  if (!edStale().length || ed.conflict || ed.st.source_missing) return;
  ed.autoT = setTimeout(() => {
    if (!edOpen() || ed.busy) return;
    const typing = ["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName);
    if (document.body.classList.contains("edscrub") || ed.drag || typing || ed.orig) return edAutoQueue();
    edRender("draft");
  }, now ? 200 : edStale().every(x => x === "effects") ? 1200 : 600);
}
function edFit() { return Math.max(0.02, (($("#edtl")?.clientWidth || 1000) - 40) / ed.st.source_duration); }
function edFitShort() { return Math.max(2, (($("#edtl")?.clientWidth || 1000) - 40) / Math.max(1, edSpan())); }
function edZoomAt(p, clientX, anchorT) {
  // Zoom keeping the time under the pointer (or the view's centre) in place
  const box = $("#edtl"); if (!box) return;
  const b = box.getBoundingClientRect(), x = clientX == null ? box.clientWidth / 2 : clientX - b.left, z = $("#edzoom");
  if (ed.orig) {
    const fit = edFit(), span = Math.log(Math.max(1.01, 60 / fit));
    const t = anchorT ?? (box.scrollLeft + x) / ed.spps; ed.spps = Math.min(60, Math.max(fit, p)); edDraw();
    edScrollTo(t * ed.spps - x); if (z) z.value = Math.round(100 * Math.log(ed.spps / fit) / span);
    return;
  }
  const t = anchorT ?? (box.scrollLeft + x) / ed.pps;
  ed.pps = Math.min(320, Math.max(Math.min(10, edFitShort()), p));
  edLayout(); edScrollTo(t * ed.pps - x); edWaves(); edFab();
  if (z) { z.min = Math.floor(Math.min(10, edFitShort())); z.value = Math.round(ed.pps); }
  clearTimeout(ed.zoomT); ed.zoomT = setTimeout(() => { if (ed && !ed.orig) edDraw(); }, 200); // sharp filmstrips once it settles
}
function edZoomSlider(v) {
  if (!ed.orig) return edZoomAt(v);
  const fit = edFit(); edZoomAt(fit * Math.exp(Math.log(Math.max(1.01, 60 / fit)) * v / 100));
}
function edScrollTo(x) { const box = $("#edtl"); ed.autoScroll = true; box.scrollLeft = x; requestAnimationFrame(() => { if (ed) ed.autoScroll = false; }); }
function edFitZoom() { if (ed.orig) return edZoomAt(edFit()); $("#edtl").scrollLeft = 0; edZoomAt(edFitShort(), $("#edtl").getBoundingClientRect().left); }
function edWheel(e) {
  // Ctrl + scroll or a trackpad pinch zooms around the pointer; Shift + scroll moves sideways
  if (!ed) return;
  const box = $("#edtl");
  if (e.ctrlKey || e.metaKey) {
    e.preventDefault();
    const cur = ed.orig ? ed.spps : ed.pps, now = performance.now();
    // One gesture keeps one anchor, so the point stays put even while the Short still fits the view
    if (!ed.zA || now - ed.zA.at > 300 || Math.abs(ed.zA.x - e.clientX) > 4) ed.zA = { t: (box.scrollLeft + e.clientX - box.getBoundingClientRect().left) / cur, x: e.clientX };
    ed.zA.at = now;
    ed.zq = { p: (ed.zq?.p ?? cur) * Math.exp(-e.deltaY * (e.deltaMode ? 0.05 : 0.0025)), x: e.clientX };
    if (!ed.zraf) ed.zraf = requestAnimationFrame(() => { ed.zraf = 0; const q = ed.zq; ed.zq = null; edZoomAt(q.p, q.x, ed.zA?.t); });
  } else if (e.shiftKey && !e.deltaX) { e.preventDefault(); box.scrollLeft += e.deltaY; }
}
function edScrolled() {
  if (!ed) return;
  if (!ed.autoScroll && !$("#edvid")?.paused) ed.follow = false; // you scrolled by hand: stop following
  edWaves(); edFab();
}
function edHover(e) {
  // Time under the pointer, shown on the ruler
  const h = $("#edhov"), inner = $("#edtl .edinner"); if (!h || !inner || document.body.classList.contains("edscrub")) return;
  const x = e.clientX - inner.getBoundingClientRect().left;
  if (x < 0) { h.hidden = true; return; }
  const t = x / (ed.orig ? ed.spps : ed.pps), o = ed.orig ? 0 : edScrOff() * ed.pps;
  h.hidden = false; h.style.transform = `translateX(${x - o}px)`; h.textContent = edTC(t);
}
async function edSourceView() {
  const z = $("#edzoom"), box = $("#edtl"), segs = ed.st.segments;
  $("#edtlhint").textContent = ed.orig ? "Drag on the recording or click a moment to mark it" : "";
  if (!ed.orig) { z.min = Math.floor(Math.min(10, edFitShort())); z.max = 320; z.value = ed.pps; edDraw(); return; }
  const fit = edFit(), lo = Math.min(...segs.map(x => x[0])), hi = Math.max(...segs.map(x => x[1]));
  if (!ed.spps) ed.spps = Math.min(60, Math.max(fit, (box.clientWidth - 40) / (hi - lo + 240))); // the Short ±2 min
  z.min = 0; z.max = 100; z.value = Math.round(100 * Math.log(ed.spps / fit) / Math.log(Math.max(1.01, 60 / fit)));
  edDraw(); box.scrollLeft = Math.max(0, (lo - 60) * ed.spps);
  if (!ed.moments && ed.st.project_id) {
    try { ed.moments = await api(`/v1/projects/${ed.st.project_id}/highlights?limit=100`); } catch { ed.moments = []; }
    if (ed.orig) edDraw();
  }
}

// ---------- Playback ----------
function edPlay() {
  const v = $("#edvid"); edRev(false);
  if (v.paused && edScrBefore(v)) return;
  if (v.paused) {
    edScrArmEnd(v);
    ed.follow = true; v.playbackRate = 1; ed.lrOwn = 1;
    if (ed.loop && !ed.orig) { const t = edNow(); if (t < ed.loop[0] || t >= ed.loop[1] - 0.05) edGoto(ed.loop[0]); }
    if (ed.live) { const segs = ed.st.segments, n = segs.length - 1; if (v.currentTime >= segs[n][1] - 0.1 && ed.liveSeg >= n) edGoto(0); else if (ed.liveSeg == null) ed.liveSeg = Math.max(0, edLivePart(v.currentTime)); }
  }
  v.paused ? v.play() : v.pause();
}
function edJKL(k) {
  // K stops, L plays (again: faster), J plays backwards by stepping (browsers can't play video in reverse)
  const v = $("#edvid");
  if (k === "k") { edRev(false); v.pause(); v.playbackRate = 1; return; }
  if (k === "l") { edRev(false); if (v.paused) edPlay(); else v.playbackRate = Math.min(4, v.playbackRate * 2); return; }
  v.pause(); ed.follow = true; ed.revRate = ed.rev ? Math.min(4, ed.revRate * 2) : 1; edRev(true);
}
function edRev(on) {
  cancelAnimationFrame(ed.rev || 0); ed.rev = 0; if (!on) return;
  let last = performance.now();
  const step = now => {
    const v = $("#edvid"); if (!v || !ed.rev) return;
    if (!v.seeking) {
      const t = (ed.orig ? v.currentTime : edNow()) - (now - last) / 1000 * ed.revRate; last = now;
      if (t <= 0) { ed.orig ? v.currentTime = 0 : edGoto(0); ed.rev = 0; return; }
      ed.orig ? v.currentTime = t : edGoto(t); edTick();
    } else last = now;
    ed.rev = requestAnimationFrame(step);
  };
  ed.rev = requestAnimationFrame(step);
}
function edStep(d) {
  const v = $("#edvid"); edRev(false); v.pause();
  if (ed.orig) v.currentTime = Math.max(0, v.currentTime + d); else edGoto(Math.min(edTotal() - 0.02, Math.max(0, edNow() + d)));
  setTimeout(edTick, 60);
}
function edLoopToggle() {
  if (ed.loop) ed.loop = null;
  else {
    const s = ed.sel, so = edSegOut();
    ed.loop = s?.kind === "seg" ? so[s.i] : s?.kind === "txt" ? [ed.st.overlays[s.i].start_s, ed.st.overlays[s.i].end_s]
      : s?.kind === "spd" ? edSpeedOut(ed.st.speed[s.i]) : s?.kind === "fx" ? edFxOut(ed.st.fx[s.i]) : [0, edTotal()];
  }
  edDraw(); edToolbar();
}
function edLiveSync() {
  // Changed cuts play straight from the recording, part after part, until the next preview render
  const want = !ed.orig && !ed.st.source_missing && edLiveWanted(), v = $("#edvid"); if (!v || want === !!ed.live) return;
  const t = edNow(), was = !v.paused; ed.live = want;
  $("#edframe").classList.toggle("live", want); $("#edlive").hidden = !want;
  if (!want) { v.volume = 1; v.muted = false; ed.mus?.pause(); ed.gm?.pause(); return; }
  v.pause(); v.src = `/v1/clips/${ed.st.id}/source`;
  v.onloadedmetadata = () => { edGoto(t); if (was) v.play().then(() => edTick()).catch(() => {}); };  // a trim never stops playback
  edNote();
}
// Cuts, speed and the game audio's volume play at once from the recording; the rest (effects,
// music, colour) waits for the quick preview update and says so in the status line
function edLiveWanted() {
  return !!(ed.dirtyCuts || ed.dirtySpeed || ed.dirtyAudio || (ed.rendered && JSON.parse(ed.rendered).mix?.game_db !== ed.st.mix?.game_db));
}
function edLivePart(src) {
  const segs = ed.st.segments, i = segs.findIndex(([a, b], k) => k >= (ed.liveSeg || 0) && src >= a - 0.05 && src < b);
  return i >= 0 ? i : segs.findIndex(([a, b]) => src >= a - 0.05 && src < b);
}
function edGoto(t) {
  // Move to time t of the Short (seconds), whichever video is showing
  const v = $("#edvid");
  if (ed.live) {
    const so = edSegOut(), segs = ed.st.segments;
    let i = so.findIndex(([a, b]) => t >= a && t < b); if (i < 0) i = t < (so[0]?.[0] || 0) ? 0 : segs.length - 1;
    ed.liveSeg = i; v.currentTime = Math.min(segs[i][1] - 0.02, segs[i][0] + Math.max(0, t - so[i][0]));
  } else if (ed.orig) {
    const so = edSegOut(), i = so.findIndex(([a, b]) => t >= a && t <= b); if (i >= 0) v.currentTime = ed.st.segments[i][0] + (t - so[i][0]);
  } else v.currentTime = t;
}
// Point of the pre-speed timeline for source time `cur` inside part i
function edLivePre(i, cur) {
  const segs = ed.st.segments; let p = edLead();
  for (let k = 0; k < i; k++) p += segs[k][1] - segs[k][0];
  return p + Math.min(Math.max(cur - segs[i][0], 0), segs[i][1] - segs[i][0]);
}
// The live preview plays the recording, so it runs at the part's speed to match the timeline
function edLiveRate(i, cur) {
  if (ed.dirtyCuts) return 1;
  const p = edLivePre(i, cur), s = ed.st.speed.find(x => p >= x.start_s - 1e-6 && p < x.end_s);
  return s ? Math.min(Math.max(s.factor, 0.25), 8) : 1;
}
function edNow() {
  const v = $("#edvid");
  if (ed.live) { const i = ed.liveSeg != null && ed.st.segments[ed.liveSeg] ? ed.liveSeg : edLivePart(v.currentTime || 0); return i < 0 ? (ed.liveT || 0) : (ed.liveT = edOut(edLivePre(i, v.currentTime))); }
  if (!ed.orig) return v.currentTime || 0;
  // Original footage: map the source time back onto the Short's timeline when inside a part
  const so = edSegOut(); const i = ed.st.segments.findIndex(([a, b]) => v.currentTime >= a && v.currentTime <= b);
  return i < 0 ? 0 : so[i][0] + (v.currentTime - ed.st.segments[i][0]);
}
function edTC(t, short) {
  // Every point in time as [h:]m:ss.ff (frames at 30 fps); short drops .00 for ruler labels
  const F = Math.round(Math.max(0, t) * 30), T = Math.floor(F / 30), f = F % 30;
  const h = Math.floor(T / 3600), m = Math.floor(T % 3600 / 60), sec = T % 60;
  const p2 = n => String(n).padStart(2, "0"), base = h ? `${h}:${p2(m)}:${p2(sec)}` : `${m}:${p2(sec)}`;
  return short && !f ? base : `${base}.${p2(f)}`;
}
function edParseTC(v) {
  // Accepts 1:02.15 (frames), 1:02, 0:01:02.15 or plain seconds like 62.5
  v = String(v).trim(); if (!v.includes(":")) return +v;
  const [rest, fr] = v.split("."), parts = rest.split(":").map(Number);
  const secs = parts.reduce((a, n) => a * 60 + n, 0);
  // Two digits under 30 are frames, as shown; anything else is a decimal fraction
  return fr == null ? secs : secs + (/^\d\d$/.test(fr) && +fr < 30 ? +fr / 30 : +`0.${fr}`);
}
function edSrcLabel(t) {
  const i = ed.st.segments.findIndex(([a, b]) => t >= a && t <= b);
  return `${edTC(t)} in the recording${i >= 0 ? ` · part ${i + 1}` : ""}`;
}
function edLiveGame(v) {
  // The browser plays a recording's first audio track; exports use the game mix, so play that one
  if (!ed.live || v.paused) return void ed.gm?.pause();
  const segs = ed.st.segments; if (!segs.length) return;
  const lo = Math.max(0, Math.floor(Math.min(...segs.map(s => s[0]))) - 5), hi = Math.ceil(Math.max(...segs.map(s => s[1]))) + 5;
  const key = `${ed.st.id}|${lo}|${hi}`;
  if (!ed.gm || ed.gm.dataset.k !== key) {
    ed.gm?.pause(); ed.gmOk = false;
    const g = ed.gm = new Audio(`/v1/clips/${ed.st.id}/live-audio?start=${lo}&end=${hi}`);
    g.dataset.k = key; g.dataset.lo = lo; g.oncanplay = () => { if (ed.gm === g) ed.gmOk = true; };
    g.onerror = () => { if (ed.gm === g) { ed.gmOk = false; v.muted = false; } };
  }
  v.muted = !!ed.gmOk;
  if (!ed.gmOk) return;
  const g = ed.gm, want = v.currentTime - lo;
  g.volume = v.volume; g.playbackRate = v.playbackRate || 1;
  if (Math.abs(g.currentTime - want) > 0.15) g.currentTime = want;
  if (g.paused) g.play().catch(() => {});
}
function edLiveMusic(v) {
  // The live preview plays the recording only; the song is played alongside it, kept in sync
  const m = ed.audio?.music, t = ed.live ? edNow() : 0;
  if (!ed.live || !m?.path || v.paused || t < (m.in_s || 0)) return void ed.mus?.pause();
  if (!ed.mus || ed.mus.dataset.p !== m.path) {
    ed.mus?.pause(); ed.mus = new Audio(`/v1/music/play?path=${encodeURIComponent(m.path)}`); ed.mus.dataset.p = m.path;
  }
  const at = (m.offset_s || 0) + t - (m.in_s || 0);
  ed.mus.volume = Math.min(1, 10 ** (((m.gain_db ?? -15) + (ed.st.mix?.music_db || 0)) / 20));
  if (Math.abs(ed.mus.currentTime - at) > 0.25) ed.mus.currentTime = at;
  if (ed.mus.paused) ed.mus.play().catch(() => {});
}
function edTick() {
  const v = $("#edvid"); if (!v || !ed) return;
  if (ed.live && !v.paused) { // jump over the gaps between parts, in the Short's order
    const segs = ed.st.segments, i = ed.liveSeg || 0;
    if (v.currentTime >= segs[i][1] - 0.04 || v.currentTime < segs[i][0] - 0.3) {
      if (i + 1 < segs.length) { ed.liveSeg = i + 1; v.currentTime = segs[i + 1][0]; } else if (ed.loop) edGoto(ed.loop[0]); else v.pause();
    }
  }
  if (ed.live && !v.paused && !ed.rev && v.playbackRate === ed.lrOwn) {  // not while L/J shuttles
    ed.lrOwn = edLiveRate(ed.liveSeg || 0, v.currentTime); v.playbackRate = ed.lrOwn;
  }
  if (ed.live) { const a = ed.st.seg_audio[ed.liveSeg || 0], g = ed.st.mix?.game_db || 0; v.volume = !a || a.mute ? (a ? 0 : Math.min(1, 10 ** (g / 20))) : Math.min(1, 10 ** (((a.gain_db || 0) + g) / 20)); }
  edLiveGame(v); edLiveMusic(v);
  let t = edNow(); const src = v.currentTime || 0;
  if (!ed.live && !ed.orig && !v.paused && !ed.loop && ed.st.segments.length && t > edTotal() + 0.02) {
    v.pause(); v.currentTime = edTotal(); t = edTotal(); // a stale preview can run longer than the edit
    if (ed.st.screens?.end) edScrPlayUsed("end");  // the Short is over: the end screen follows
  }
  if (ed.loop && !ed.orig && !v.paused && t >= ed.loop[1] - 0.03) edGoto(ed.loop[0]);
  edTimeText(ed.orig ? edSrcLabel(src) : edTC(t + edScrOff()), ed.orig ? "" : `/ ${edTC(edSpan())}`);
  const sp = $("#edsplitwrap button"); if (sp) sp.disabled = !edSplitOk();
  const x = ed.orig ? src * ed.spps : (t + edScrOff()) * ed.pps, ph = $("#edph"); if (ph) ph.style.transform = `translateX(${x}px)`;
  const box = $("#edtl");
  if (box && (!v.paused || ed.rev) && ed.follow && (x < box.scrollLeft + 20 || x > box.scrollLeft + box.clientWidth - 40)) {
    ed.autoScroll = true; box.scrollLeft = x - box.clientWidth * 0.2; requestAnimationFrame(() => { if (ed) ed.autoScroll = false; });
  }
  edDrawText(t); edCoverDraw(); edMotionDraw(t);
  if (!v.paused) requestAnimationFrame(edTick);
}

function edTimeText(cur, tot) {
  // Runs every frame while playing: update text nodes, never rebuild the markup
  const tl = $("#edtime"); if (!tl) return;
  if (!tl._cur || tl._cur.parentNode !== tl) { tl.innerHTML = `<span></span> <span class="tot"></span>`; [tl._cur, tl._tot] = tl.children; }
  if (tl._cur.textContent !== cur) tl._cur.textContent = cur;
  if (tl._tot.textContent !== tot) tl._tot.textContent = tot;
}
function edFrameW() {
  // #edframe's width, cached: reading clientWidth every frame forces a layout
  const fr = $("#edframe"); if (!fr) return 1;
  if (ed.frEl !== fr) {
    ed.frEl = fr; ed.frW = fr.clientWidth;
    ed.frRO?.disconnect();
    const ro = new ResizeObserver(es => {
      if (!ed || ed.frEl !== fr) return ro.disconnect(); // editor closed or re-rendered
      ed.frW = es[0].contentRect.width; edDrawText(edNow()); edCoverDraw();  // paused too
    });
    ed.frRO = ro; ro.observe(fr);
  }
  return ed.frW || 1;
}

// ---------- Text on the preview ----------
function edStyleBox(o) {
  const s = ed.st, w = s.out_w, h = s.out_h, base = Math.min(w, h) * 0.085;
  let size = ({ caps: base * 0.9, plain: base * 0.7, bar: w * 0.064 }[o.style] || base) * (o.size || 1);
  if (o.style === "hook" && Math.abs((o.size || 1) - 1) <= 0.01) size = edHookSize(o.text, base, w);
  const marginV = (h > w * 1.5 ? 0.2 : 0.1) * h;
  let y = o.y;
  if (y == null) y = o.style === "bar" ? (s.bar_h / 2) / h : o.style === "plain" ? 1 - (marginV + size / 2) / h : (marginV + size / 2) / h;
  if (o.style === "bar") y = (s.bar_h / 2) / h;
  return { size, y };
}
// A hook shrinks to fit two lines, like the render (ass.hook_size): never below 70%
function edHookSize(text, base, w) {
  const c = (edHookSize.ctx ??= document.createElement("canvas").getContext("2d"));
  const words = String(text || "").toUpperCase().split(/\s+/).filter(Boolean), room = w - 2 * Math.floor(w / 12);
  const lines = fs => { c.font = `900 ${fs / 1.41}px "Arial Black", Arial, sans-serif`; let n = 1, used = 0; const sp = c.measureText(" ").width;
    for (const x of words) { const ww = c.measureText(x).width; if (used && used + sp + ww > room) { n++; used = ww; } else used += (used ? sp : 0) + ww; } return n; };
  let fs = base; while (fs > base * 0.7 && lines(fs) > 2) fs -= base * 0.04;
  return Math.max(fs, base * 0.7);
}
function edLineWords(c) {
  let w = c.words || [];
  if (!w.length || w.map(x => x[0]).join(" ") !== c.text.trim()) { // edited text: words share the time by length
    const ws = c.text.trim().split(/\s+/).filter(Boolean), tot = ws.reduce((n, x) => n + x.length + 1, 0); let at = c.start;
    w = ws.map(x => { const a = at; at += (c.end - c.start) * (x.length + 1) / tot; return [x, a, at]; });
  }
  return w;
}
// Words light up as they are spoken, like the render's karaoke sweep (dim until their turn)
function edCapWords(c, t) {
  return edLineWords(c).map(([x, a]) => `<span style="color:${t >= a ? "inherit" : "#b4b4b4"}">${esc(x)}</span>`).join(" ");
}
// Creator captions: a few words at a time, the spoken one in gold (captions.word_chunks)
function edCapChunks(w) {
  const out = []; let cur = [];
  for (const x of w) {
    if (cur.length) {
      const chars = cur.reduce((n, y) => n + y[0].length + 1, 0) + x[0].length, last = cur[cur.length - 1];
      if (cur.length >= 3 || chars > 16 || /[.,!?;:]$/.test(last[0]) || x[1] - last[2] > 0.35) { out.push(cur); cur = []; }
    }
    cur.push(x);
  }
  if (cur.length) out.push(cur);
  return out;
}
function edCapCreator(c, t) {
  const ch = edCapChunks(edLineWords(c));
  let k = 0; while (k + 1 < ch.length && t >= ch[k + 1][0][1]) k++;
  const g = ch[k]; if (!g) return "";
  return g.map(([x, a, b]) => `<span style="color:${g.length > 1 && t >= a && t < b ? "#ffd700" : "inherit"}">${esc(x)}</span>`).join(" ");
}
function edDrawText(t) {
  const box = $("#edtext"); if (!box) return;
  if (ed.orig) { if (box._html !== "") { box.innerHTML = ""; box._html = ""; } return; }
  const scale = edFrameW() / ed.st.out_w;
  // The markup only changes when the visible set (or its style) changes: build the string,
  // and touch the DOM only when it differs from what is shown
  const html = ed.st.overlays.map((o, i) => {
    if (t < o.start_s || t > o.end_s) return "";
    const { size, y } = edStyleBox(o);
    const upper = o.style === "hook" || o.style === "caps";
    const color = o.color || (o.style === "bar" ? "#000" : "#fff");
    const on = edIsSel("txt", i), shown = edTlTyped(o, t, upper ? o.text.toUpperCase() : o.text);
    if (o.look && Object.keys(o.look).length || o.style === "hook") { // its own look and animation (as libass draws it)
      const st = edTlStyle(o, t, size, y, scale);
      return `<div class="edov lk ed-${o.style} ${on ? "on" : ""}" data-i="${i}" style="${st.box}font-size:${size * scale * edTlEm(o)}px;color:${color};">`
        + `<span style="${st.inner}">${esc(shown)}</span>${on ? `<i class="edsz" title="Drag to resize"></i>` : ""}</div>`;
    }
    return `<div class="edov ed-${o.style} ${on ? "on" : ""}" data-i="${i}"
      style="top:${y * 100}%;font-size:${size * scale}px;color:${color};${upper ? "text-transform:uppercase;" : ""}">${esc(shown)}${on ? `<i class="edsz" title="Drag to resize"></i>` : ""}</div>`;
  }).join("");
  const cs = ed.st.caption_style, land = ed.st.out_w > ed.st.out_h;
  const base = Math.min(ed.st.out_w, ed.st.out_h) * 0.085 * scale * ({ creator: 1.35, bold: 1.12, boxed: 0.95, minimal: 0.85 }[cs] || 1);
  const caps = (ed.st.captions.map((c, i) => t < c.start || t > c.end ? "" :
    `<div class="edcap cs-${cs} ${edIsSel("cap", i) ? "on" : ""}" style="top:${land ? 86 : (ed.st.captions_y || 0.755) * 100}%;font-size:${base * 0.64 / 1.15}px">${cs === "creator" ? edCapCreator(c, t) : `${c.speaker && cs !== "minimal" && cs !== "plain" ? `<b>${esc(c.speaker)}</b>` : ""}${edCapWords(c, t)}`}</div>`).join("")
    + ed.st.narration.map((n, k) => t < n.start || t > n.end ? "" :
    `<div class="edcap cs-${cs} nar ${edIsSel("nar", k) ? "on" : ""}" style="top:${ed.st.narr_bites ? 50 : land ? 86 : 62}%;font-size:${base * 0.7 / 1.15 * (cs === "creator" ? 0.85 / 1.35 : 1) * (ed.st.narr_bites ? 1.7 : 1)}px">${esc(ed.st.narr_bites ? edBite(n, t) : n.text)}</div>`).join(""));
  const stk = edStkHtml(t) + edSplitHandle();
  if (box._html === html + caps + stk) return;
  box._html = html + caps + stk;
  box.innerHTML = html + caps + stk; edStkBind(box);
  box.querySelector(".edsph")?.addEventListener("pointerdown", edDragSplit);
  box.querySelectorAll(".edov").forEach(el => {
    const i = +el.dataset.i;
    el.onpointerdown = ev => ev.target.classList.contains("edsz") ? edDragSize(ev, i) : edDragY(ev, i);
    el.onwheel = ev => { ev.preventDefault(); edSize(i, ev.deltaY < 0 ? 0.05 : -0.05); };
  });
}
function edSize(i, step, value, fromSlider) {
  const o = ed.st.overlays[i]; if (!o) return;
  const v = value != null ? value : (o.size || 1) + step;
  o.size = Math.round(Math.min(3, Math.max(0.4, v)) * 100) / 100; ed.pending = "Resize text";
  edDrawText(edNow());
  if (!fromSlider) edInspector(); // keep the slider under the pointer while dragging it
  else { const n = document.querySelector('#edinspector input[type=number][step="5"]'); n && (n.value = Math.round(o.size * 100)); }
}
function edDragSize(ev, i) {
  ev.preventDefault(); ev.stopPropagation(); edSelect("txt", i);
  const o = ed.st.overlays[i], y0 = ev.clientY, s0 = o.size || 1;
  const move = e => edSize(i, null, s0 * Math.pow(1.006, e.clientY - y0), true);
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); edInspector(); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}
function edDragY(ev, i) {
  // Drag anywhere on the frame; sideways snaps to the centre line
  ev.preventDefault(); edSelect("txt", i);
  const fr = $("#edframe").getBoundingClientRect(); const o = ed.st.overlays[i]; if (o.style === "bar") return;
  ed.pending = "Move text";
  const lk0 = o.look || {}, al = lk0.align || "center", x0 = lk0.x ?? { left: 0.06, center: 0.5, right: 0.94 }[al], px0 = ev.clientX;
  const move = e => {
    o.y = Math.min(0.97, Math.max(0.03, (e.clientY - fr.top) / fr.height));
    if (Math.abs(e.clientX - px0) > 3 || o.look?.x != null) {
      let x = Math.min(1, Math.max(0, x0 + (e.clientX - px0) / fr.width));
      if (al === "center" && Math.abs(x - 0.5) < 0.02 && !e.altKey) x = 0.5;
      o.look = { ...(o.look || {}), x: +x.toFixed(3) };
    }
    edDrawText(edNow());
  };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); edInspector(); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}

// ---------- Waveforms (canvas, visible range only) ----------
function edLoadAudio() {
  // Saved cuts come back mapped through slow-mo; unsaved ones 1:1, like the timeline draws them
  const key = ed.dirtyCuts ? JSON.stringify(ed.st.segments) : "saved";
  if (key === ed.audioKey) return;
  ed.audioKey = key; clearTimeout(ed.audioTimer);
  ed.audioTimer = setTimeout(async () => {
    try {
      const a = await api(`/v1/clips/${ed.st.id}/editor/audio`, { method: "POST", body: { segments: ed.dirtyCuts ? ed.st.segments : null } });
      if (ed && ed.audioKey === key) { ed.audio = a; edDraw(); edInspector(); }
    } catch (e) { /* waveforms are optional */ }
  }, ed.audio ? 350 : 0);
}
function edMip(env, spp) {
  // Peak levels at halving resolutions; pick the one with about one sample per pixel
  let lv = ed.mips.get(env);
  if (!lv) {
    lv = [env];
    while (lv[lv.length - 1].length > 32) { const p = lv[lv.length - 1], q = []; for (let i = 0; i < p.length; i += 2) q.push(Math.max(p[i], p[i + 1] ?? 0)); lv.push(q); }
    ed.mips.set(env, lv);
  }
  let k = 0; while (k + 1 < lv.length && spp / 2 ** (k + 1) >= 1) k++;
  return lv[k];
}
function edEnv(g, env, x0, w, h, gain, viewW) {
  if (!env || env.length < 2 || w < 1) return;
  const lv = edMip(env, env.length / w), n = lv.length;
  const a = Math.max(0, Math.floor(-x0)), b = Math.min(Math.ceil(w), Math.ceil(viewW - x0));
  if (b <= a) return;
  const mid = h / 2, vals = [];
  for (let px = a; px <= b; px++) {
    const i0 = Math.floor(px / w * n), i1 = Math.max(i0 + 1, Math.floor((px + 1) / w * n));
    let m = 0; for (let k = i0; k < i1 && k < n; k++) m = Math.max(m, lv[k]);
    vals.push(Math.min(1, m * gain));
  }
  g.beginPath(); g.moveTo(x0 + a, mid);
  vals.forEach((v, k) => g.lineTo(x0 + a + k, mid - Math.max(0.02, v) * h * 0.47));
  for (let k = vals.length - 1; k >= 0; k--) g.lineTo(x0 + a + k, mid + Math.max(0.02, vals[k]) * h * 0.47);
  g.closePath(); g.fill();
}
function edCanvas(id) {
  const c = $("#" + id), box = $("#edtl"); if (!c || !box) return null;
  const dpr = window.devicePixelRatio || 1, w = box.clientWidth, h = c.parentElement.clientHeight - 8;
  if (h <= 2) { c.width = 0; return null; }
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); c.style.width = w + "px"; c.style.height = h + "px"; }
  const sl = box.scrollLeft - edScrOff() * ed.pps; // the lane starts after the start screen
  c.style.transform = `translateX(${sl}px)`;
  const g = c.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
  return { g, w, h, sl };
}
function edWaves() {
  if (!ed || ed.orig || !$("#edcv-audio")) return;
  const au = ed.audio, pps = ed.pps, so = edSegOut(), s = ed.st;
  const ca = edCanvas("edcv-audio");
  if (ca && au) {
    ca.g.fillStyle = "rgba(61,220,151,.55)";
    if (au.teaser?.length && s.teaser_out > 0.05) edEnv(ca.g, au.teaser, -ca.sl, edLead() * pps, ca.h, 1, ca.w);
    if (au.parts.length === so.length) so.forEach(([a, b], i) => {
      const p = s.seg_audio[i] || {}, gain = p.mute ? 0 : Math.min(2, 10 ** ((p.gain_db || 0) / 20));
      edEnv(ca.g, au.parts[i], a * pps - ca.sl, Math.max(6, (b - a) * pps), ca.h, gain, ca.w);
    });
  }
  const cm = edCanvas("edcv-music"), m = au?.music;
  if (cm && m) {
    const total = edTotal(), x0 = m.in_s * pps - cm.sl, w = Math.max(6, (total - m.in_s) * pps);
    cm.g.fillStyle = "rgba(167,139,250,.5)"; edEnv(cm.g, m.env, x0, w, cm.h, 1, cm.w);
    if (m.dip) { cm.g.fillStyle = "rgba(0,0,0,.45)"; cm.g.fillRect(m.dip[0] * pps - cm.sl, 0, Math.max(2, (m.dip[1] - m.dip[0]) * pps), cm.h); }
    cm.g.fillStyle = "rgba(255,255,255,.45)";
    for (const t of m.beats) { const x = t * pps - cm.sl; if (t >= m.in_s && t <= total && x >= 0 && x <= cm.w) cm.g.fillRect(Math.round(x), cm.h - 7, 1, 7); }
  }
  const waves = Object.fromEntries((au?.tracks || []).map(w => [w.id, w]));
  edImpGroups().forEach((g, gi) => {
    const c = edCanvas("edcv-imp-" + gi); if (!c) return;
    const byIdx = Object.fromEntries(g.idx.map(i => [i, ed.st.tracks[i]]));
    g.idx.forEach(i => {
      const t = byIdx[i], w = waves[t.id], dur = edImpLen(t);
      if (!w?.env?.length || dur <= 0.02) return;
      const env = w.env, step = w.frame_s || 0.1, a0 = Math.max(0, Math.floor(t.src_in_s / step)), a1 = Math.min(env.length, Math.ceil(t.src_out_s / step));
      c.g.fillStyle = t.mute ? "rgba(124,196,232,.2)" : "rgba(124,196,232,.5)";
      edEnv(c.g, env.slice(a0, a1), t.start_s * pps - c.sl, Math.max(2, dur * pps), c.h, 1, c.w);
    });
  });
}

// ---------- Full recording view ----------
function edFilm(a, b, w) {
  // Frames of the recording laid on a fixed time grid, so trimming only adds or drops tiles at the ends
  if (w < 8 || b <= a) return "";
  const pxs = w / (b - a), tile = 64, step = Math.max(0.5, Math.round(tile / pxs * 2) / 2);
  let html = "";
  for (let t = Math.floor(a / step) * step; t < b; t += step) {
    const at = Math.min(ed.st.source_duration - 0.5, t + step / 2);
    html += `<img loading="lazy" src="/v1/clips/${ed.st.id}/frame.jpg?t=${at.toFixed(1)}" style="left:${(t - a) * pxs}px;width:${step * pxs + 1}px" alt="">`;
  }
  return `<div class="edfilm" data-a0="${a}" data-pxs="${pxs}">${html}</div>`;
}
function edDrawSource() {
  const s = ed.st, src = s.source_duration, pps = ed.spps, W = Math.ceil(src * pps) + 40;

  const step = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600].find(x => x * pps >= 70) || 3600;
  let ruler = "";
  for (let t = 0; t <= src; t += step) ruler += `<span style="left:${t * pps}px">${edTC(t, true)}</span>`;
  const mks = s.markers.map((m, k) => `<i class="edmk ${edIsSel("mk", k) ? "on" : ""}" data-mk="${k}" style="transform:translateX(${m.src_s * pps}px)" title="${esc(m.label || "Marker")}: ${edTC(m.src_s)}"><b>${esc(m.label || "")}</b></i>`).join("");
  const parts = s.segments.map(([a, b], i) => `<div class="edblk seg src ${edIsSel("seg", i) ? "on" : ""}" data-i="${i}" style="left:${a * pps}px;width:${Math.max(4, (b - a) * pps)}px" title="Part ${i + 1} of your Short: ${edTC(a)} to ${edTC(b)}">
      ${edFilm(a, b, Math.max(4, (b - a) * pps))}<i class="h l" title="Drag left to add earlier footage"></i><span>${i + 1}</span><i class="h r" title="Drag right to add later footage"></i></div>`).join("");
  const marks = (ed.mA != null && !ed.pick ? `<i class="edmark" data-l="start" style="left:${ed.mA * pps}px"></i>` : "")
    + (ed.mB != null && !ed.pick ? `<i class="edmark" data-l="end" style="left:${ed.mB * pps}px"></i>` : "");
  const pick = ed.pick ? `<div class="edblk pick" id="edpick" style="left:${ed.pick[0] * pps}px;width:${Math.max(2, (ed.pick[1] - ed.pick[0]) * pps)}px"></div>` : `<div class="edblk pick" id="edpick" hidden></div>`;
  const lanes = [];
  const moms = (ed.moments || []).map((m, k) => {
    let lane = lanes.findIndex(end => end <= m.start_s); if (lane < 0) { lane = lanes.length; lanes.push(0); } lanes[lane] = m.end_s + 2 / pps;
    const inShort = s.segments.some(([a, b]) => m.start_s < b && m.end_s > a);
    const title = m.ai?.title || `Moment at ${edTC(m.peak_s)}`;
    return `<div class="edblk mom ${inShort ? "in" : ""} ${ed.sel?.kind === "mom" && ed.sel.i === k ? "on" : ""}" data-k="${k}" style="left:${m.start_s * pps}px;width:${Math.max(4, (m.end_s - m.start_s) * pps)}px;top:${4 + lane * 26}px"
      title="#${m.rank} ${esc(title)}${m.tier ? " (" + m.tier + ")" : ""}${inShort ? " · already in this Short" : ""}"><span>#${m.rank} ${esc(title)}</span></div>`;
  }).join("");
  $("#edtl").innerHTML = `<div class="edinner" style="width:${W}px">
    <div class="edruler">${ruler}${mks}<span id="edhov" class="edhov" hidden></span></div>
    <div class="edtrack" id="edrec" style="height:48px">${parts}${pick}${marks}</div><div class="edsplit" style="pointer-events:none"></div>
    <div class="edtrack" style="height:${Math.max(1, lanes.length) * 26 + 8}px">${ed.moments ? moms || `<span class="ednone">No other moments</span>` : `<span class="ednone">Loading…</span>`}</div><div class="edsplit" style="pointer-events:none"></div>
    <div id="edph" class="edph" style="transform:translateX(${($("#edvid")?.currentTime || 0) * pps}px)"><i class="edphh" title="Drag to move through the recording"></i></div></div>`;
  ed.heads = [{ id: "rec", label: "Recording", h: 48, extra: "highlighted parts are already in your Short" },
    { id: "moms", label: "Moments", h: Math.max(1, lanes.length) * 26 + 8, extra: "moments SPHURA found: click one to mark it" }];
  edHeads();
}
function edLayoutSource() {
  const pps = ed.spps;
  $("#edtl").querySelectorAll(".edblk.seg.src").forEach(el => {
    const i = +el.dataset.i, sg = ed.st.segments[i]; if (!sg) return;
    el.style.left = sg[0] * pps + "px"; el.style.width = Math.max(4, (sg[1] - sg[0]) * pps) + "px";
    const f = el.querySelector(".edfilm"); if (f) f.style.transform = `translateX(${(+f.dataset.a0 - sg[0]) * +f.dataset.pxs}px)`;
  });
  $("#edtl").querySelectorAll("[data-mk]").forEach(el => { const m = ed.st.markers[+el.dataset.mk]; if (m) el.style.transform = `translateX(${m.src_s * pps}px)`; });
}
function edSrcAt(clientX) {
  const r = $("#edtl .edinner").getBoundingClientRect();
  return Math.min(ed.st.source_duration, Math.max(0, (clientX - r.left) / ed.spps));
}
function edSelectRange(ev) {
  // Drag across the recording to mark a stretch to add; a plain click just moves there
  ev.preventDefault();
  const v = $("#edvid"), t0 = edSrcAt(ev.clientX);
  v.pause(); document.body.classList.add("edscrub"); edSeekTo(ev.clientX);
  let t1 = t0;
  edDrag(ev, (d, e) => {
    t1 = edSrcAt(e.clientX); edSeekTo(e.clientX);
    const el = $("#edpick"), a = Math.min(t0, t1), w = Math.abs(t1 - t0);
    el.hidden = false; el.style.left = a * ed.spps + "px"; el.style.width = Math.max(2, w * ed.spps) + "px";
  }, () => {
    document.body.classList.remove("edscrub");
    if (Math.abs(t1 - t0) >= 0.3) { edSetMarks(Math.min(t0, t1), Math.max(t0, t1)); ed.sel = { kind: "pick", i: 0 }; }
    else if (ed.sel?.kind === "pick") { edSetMarks(null, null); ed.sel = null; }
    edDraw(); edInspector();
  });
}
function edPickMoment(k) {
  const m = ed.moments[k]; edSetMarks(m.start_s, m.end_s);
  $("#edvid").currentTime = m.start_s; ed.sel = { kind: "mom", i: k }; ed.multi = []; edDraw(); edInspector(); setTimeout(edTick, 80);
}
function edSetMarks(a, b) {
  if (!isFinite(a) || !isFinite(b)) return;
  ed.mA = a; ed.mB = b;
  ed.pick = a != null && b != null && b - a >= 0.3 ? [a, b] : null;
}
function edMark(j) {
  // Mark start (I) / Mark end (O) at the playhead; a mark on the wrong side of the other clears it
  if (!ed.orig) return;
  const t = $("#edvid").currentTime || 0;
  let a = ed.mA ?? null, b = ed.mB ?? null;
  if (j === 0) { a = t; if (b != null && b - a < 0.3) b = null; } else { b = t; if (a != null && b - a < 0.3) a = null; }
  edSetMarks(a, b);
  ed.sel = ed.pick ? { kind: "pick", i: 0 } : null; edDraw(); edInspector();
}
function edAudioOf(i) { return { ...(ed.st.seg_audio[i] || { gain_db: 0, mute: false }) }; }
function edRemovePick() {
  // Cut the marked stretch out of every part it overlaps
  const [a, b] = ed.pick, out = [], au = [];
  ed.st.segments.forEach(([x, y], i) => {
    if (b <= x || a >= y) { out.push([x, y]); au.push(edAudioOf(i)); return; }
    if (a - x >= 0.3) { out.push([x, a]); au.push(edAudioOf(i)); }
    if (y - b >= 0.3) { out.push([b, y]); au.push(edAudioOf(i)); }
  });
  if (!out.length) return toast("That would remove everything. A Short needs at least one part.");
  ed.st.segments = out; ed.st.seg_audio = au; ed.dirtyCuts = true; edSetMarks(null, null); ed.sel = null; edCommit("Remove footage");
  edDraw(); edInspector(); toast("Removed from your Short. The preview updates in a moment.");
}
function edSorted(segs) { return segs.every((x, i) => !i || segs[i - 1][0] <= x[0]); }
function edAddPick() {
  // In recording order, overlapping or touching parts merge; a reordered Short gets the new part where it happens
  const [a, b] = ed.pick, s = ed.st;
  let segs, au;
  if (edSorted(s.segments)) {
    const tagged = [...s.segments.map((x, i) => [...x, i]), [a, b, -1]].sort((x, y) => x[0] - y[0]);
    segs = []; au = [];
    for (const [x, y, i] of tagged) {
      const last = segs[segs.length - 1];
      if (last && x <= last[1] + 0.05) last[1] = Math.max(last[1], y);
      else { segs.push([x, y]); au.push(i >= 0 ? edAudioOf(i) : { gain_db: 0, mute: false }); }
    }
  } else {
    let at = s.segments.findIndex(x => x[0] > a); if (at < 0) at = s.segments.length;
    segs = [...s.segments.slice(0, at), [a, b], ...s.segments.slice(at)];
    au = [...s.seg_audio.slice(0, at), { gain_db: 0, mute: false }, ...s.seg_audio.slice(at)];
  }
  const total = segs.reduce((t, [x, y]) => t + y - x, 0);
  if (total > edMax()) return toast(`That would make the video ${Math.round(total)} s long; the most is ${edMax()} s. Trim it first.`);
  s.segments = segs; s.seg_audio = au; ed.dirtyCuts = true; edSetMarks(null, null); edCommit("Add footage");
  const i = segs.findIndex(([x, y]) => a >= x - 0.01 && a <= y);
  edSelect("seg", i < 0 ? 0 : i);
  toast("Added to your Short. The preview updates in a moment.");
}

// ---------- The Short's timeline ----------
function edTrackH(id, def) { return ed.th.closed[id] ? 12 : ed.th[id] || def; }
function edSaveTracks() { localStorage.setItem("sphura_tracks", JSON.stringify(ed.th)); }
function edImpGroups() {
  // One timeline lane per imported file; split pieces of the same file share it
  const out = [], by = new Map();
  (ed.st?.tracks || []).forEach((t, i) => {
    const key = t.path || t.name || ("track-" + i);
    let g = by.get(key);
    if (!g) { g = { key, name: t.name || "Audio", idx: [] }; by.set(key, g); out.push(g); }
    g.idx.push(i);
  });
  return out;
}
// Imported audio may run on into the end screen
function edImpMax() { return edTotal() + (+ed.st?.screens?.end?.duration_s || 0); }
function edImpLen(t) { const total = edImpMax(); return Math.max(0, Math.min(t.src_out_s - t.src_in_s, total - t.start_s)); }
function edImpSplitOk(i) {
  const t = ed.st?.tracks?.[i], now = edNow();
  return !!t && now > t.start_s + 0.15 && now < t.start_s + edImpLen(t) - 0.15;
}
function edImpSplit(i) {
  // Cut an imported piece at the playhead: two pieces of the same file, each trimmed to its half
  const t = ed.st.tracks?.[i], now = edNow();
  if (!t || !edImpSplitOk(i)) return false;
  const cut = +(now - t.start_s).toFixed(3), second = { ...t, id: `${t.id}-${++ed.k}` };
  second.start_s = +now.toFixed(3); second.src_in_s = +(t.src_in_s + cut).toFixed(3);
  second.fade_in_s = 0;
  t.src_out_s = +(t.src_in_s + cut).toFixed(3); t.fade_out_s = 0;
  ed.st.tracks.splice(i + 1, 0, second);
  ed.sel = { kind: "imp", i: i + 1 }; ed.multi = [];
  edDraw(); edInspector(); edCommit(`Split ${t.name}`); return true;
}
function edImpPick(i) {
  edSelect("imp", i);
  const el = $(`#edtl [data-imp="${i}"]`);
  el?.scrollIntoView({ block: "nearest", inline: "center" });
}
function edImpSet(i, k, v) {
  const t = ed.st.tracks?.[i]; if (!t || v == null || !isFinite(v)) return edInspector();
  const total = edImpMax(), dur = t.duration_s || t.src_out_s || 0;
  if (k === "start_s") t.start_s = +Math.max(0, Math.min(Math.max(0, total - 0.2), v)).toFixed(3);
  else if (k === "src_in_s") t.src_in_s = +Math.max(0, Math.min(t.src_out_s - 0.2, v)).toFixed(3);
  else if (k === "src_out_s") t.src_out_s = +Math.min(dur || v, Math.max(t.src_in_s + 0.2, v)).toFixed(3);
  else if (k === "gain_db") t.gain_db = +Math.max(-40, Math.min(12, v)).toFixed(1);
  else if (k === "fade_in_s" || k === "fade_out_s") t[k] = +Math.max(0, Math.min(10, v)).toFixed(2);
  else if (k === "mute" || k === "duck") t[k] = !!v;
  ed.pending = `Change ${t.name}`; edDraw(); edInspector();
}
// ---------- Add media: audio, an image or a video clip ----------
function edMediaMenuBtn(btn) {
  const r = btn.getBoundingClientRect();
  edMenu(r.left, r.bottom + 2, [
    { label: "Audio…", fn: edImpChoose },
    { label: "Image…", fn: edImgChoose },
    { label: "Video clip…", fn: edClipChoose },
  ]);
}
function edImgChoose() {
  if (ed.orig) return toast("Go back to the Short to add an image");
  const i = document.createElement("input"); i.type = "file"; i.accept = "image/png,image/jpeg,image/gif,image/webp";
  i.onchange = async () => {
    const f = i.files[0]; if (!f) return;
    try {
      const r = await fetch(`/v1/stickers/upload?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      edStkAdd(await r.json());
      toast("Image added at the playhead. Drag it on the preview; resize and time it in the Stickers tab.");
    } catch (e) { toast(e.message); }
  };
  i.click();
}
const edClipDraft = { a: 0, b: 0, where: "end" };
async function edClipChoose() {
  if (ed.orig) return toast("Go back to the Short to add a clip");
  toast("Choose a video in the window that opens");
  let v;
  try { v = await api(`/v1/clips/${ed.st.id}/screens/clip/choose`, { method: "POST", body: {} }); } catch (e) { return toast(e.message); }
  if (!v?.path) return;
  const dur = +v.duration_s;
  Object.assign(edClipDraft, { a: +Math.max(0, dur - 8).toFixed(1), b: +dur.toFixed(1), where: "end" });
  const ok = await askBox({ title: "Add a video clip", ok: "Add clip", body: `<div class="small muted">${esc(v.name)} · ${dur.toFixed(1)} s long</div>
    <div class="row" style="margin:8px 0"><label>Use from</label><input type="number" min="0" max="${dur}" step="0.1" value="${edClipDraft.a}" oninput="edClipDraft.a=+this.value" style="width:90px"><label>to</label><input type="number" min="0" max="${dur}" step="0.1" value="${edClipDraft.b}" oninput="edClipDraft.b=+this.value" style="width:90px"><span class="small muted">seconds (60 s at most)</span></div>
    <div class="row"><label>Play it</label><select onchange="edClipDraft.where=this.value"><option value="end">after the Short</option><option value="start">before the Short</option></select></div>` });
  if (!ok) return;
  if (edClipDraft.b - edClipDraft.a < 0.5) return toast("Pick at least half a second");
  toast("Preparing the clip…");
  try {
    const it = await api(`/v1/clips/${ed.st.id}/screens/clip`, { method: "POST", body: { kind: edClipDraft.where, path: v.path, start_s: edClipDraft.a, end_s: edClipDraft.b } });
    ed.st.screens = { ...(ed.st.screens || {}), [edClipDraft.where]: { id: it.id, duration_s: it.duration_s, title: it.title } };
    edScr.items[edClipDraft.where] = [it, ...(edScr.items[edClipDraft.where] || [])]; edScr.sel[edClipDraft.where] = it.id;
    edCommit(`Add clip ${edClipDraft.where === "end" ? "after" : "before"} the Short`); edDraw(); edInspector(); edDrawScr();
    toast(`Clip added ${edClipDraft.where === "end" ? "after" : "before"} the Short`);
  } catch (e) { toast(e.message); }
}
function edImpChoose() {
  const f = $("#edimpfile");
  if (f) f.click(); else toast("Reopen the editor to import audio");
}
async function edImpUpload(files) {
  const list = [...(files || [])].filter(f => /\.(mp3|wav|m4a|aac|flac|ogg|opus)$/i.test(f.name));
  if (!list.length) return toast("Pick an MP3, WAV, M4A or AAC file");
  let added = 0;
  for (const f of list) {
    if (f.size > 60_000_000) { toast(`${f.name} is bigger than 60 MB`); continue; }
    try {
      const r = await fetch(`/v1/clips/${ed.st.id}/audio?name=${encodeURIComponent(f.name)}`, {
        method: "POST", headers: { "Content-Type": f.type || "application/octet-stream" }, body: f,
      });
      if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
      const t = await r.json();
      (ed.st.tracks ??= []).push(t); added++;
      ed.sel = { kind: "imp", i: ed.st.tracks.length - 1 }; ed.multi = [];
    } catch (e) { toast(e.message); }
  }
  if (!added) return;
  edDraw(); edInspector(); edCommit(added > 1 ? `Import ${added} audio files` : "Import audio");
  toast(`${added} audio file${added > 1 ? "s" : ""} added. Play the preview to hear it.`);
}
const ED_TRACK_IC = { video: "video", fx: "spark", mot: "trend", audio: "volume", music: "music", vo: "mic", text: "text", stk: "layers", scr: "reel", snd_d: "alert", snd_k: "spark", caps: "edit", rec: "reel", moms: "spark", impe: "music" };
function edTrack(id, label, h, body, extra = "") {
  // Lane in the scroller; its name and collapse toggle go in the fixed header column (edHeads)
  const closed = !!ed.th.closed[id], locked = !!ed.th.locked?.[id];
  (ed.heads ??= []).push({ id, label, h, closed, extra });
  return `<div class="edtrack ${closed ? "closed" : ""} ${locked ? "locked" : ""}" data-tr="${id}" style="height:${h}px">${closed ? "" : body}</div>
    <div class="edsplit" data-tr="${id}" title="Drag to resize the ${label} track; double-click to reset" role="separator" aria-orientation="horizontal"></div>`;
}
const ED_MUTE = { audio: "game", music: "music", vo: "voice" };
function edHeadBtns(id) {
  // Mute changes the export (mix *_off); lock only stops accidental edits on this machine
  const m = ED_MUTE[id], off = m && ed.st.mix?.[m + "_off"], lk = !!ed.th.locked?.[id], lab = id === "audio" ? "game audio" : id === "vo" ? "voice-over" : id;
  const so = m && ed.solo === m;
  return `<span class="edhb">${m ? `<button class="${so ? "on" : ""}" aria-pressed="${so}" onclick="edTrackSolo('${id}')" aria-label="${so ? "Stop soloing" : "Solo"} the ${lab} track" title="${so ? "Hear all tracks again" : `Hear only the ${lab} in the preview (not the export)`}">${ic("solo")}</button>` : ""}${m ? `<button class="${off ? "on" : ""}" aria-pressed="${!!off}" onclick="edTrackMute('${id}')" aria-label="${off ? "Unmute" : "Mute"} the ${lab} track" title="${off ? "Unmute" : "Mute"} the ${lab} in the Short">${ic(off ? "mute" : "volume")}</button>` : ""}
    <button class="${lk ? "on" : ""}" aria-pressed="${lk}" onclick="edTrackLock('${id}')" aria-label="${lk ? "Unlock" : "Lock"} the ${lab} track" title="${lk ? "Unlock" : "Lock"} the ${lab} track against edits">${ic("lock")}</button></span>`;
}
function edTrackMute(id) {
  const k = ED_MUTE[id] + "_off", mx = { ...ed.st.mix }; if (mx[k]) delete mx[k]; else mx[k] = 1;
  ed.st.mix = mx; ed.pending = `${mx[k] ? "Mute" : "Unmute"} the ${id === "audio" ? "game audio" : id === "vo" ? "voice-over" : id} track`; edCommit(); edDraw(); edInspector();
}
function edTrackSolo(id) {
  // Preview-only: the next preview render mutes the other tracks; exports ignore it
  ed.solo = ed.solo === ED_MUTE[id] ? null : ED_MUTE[id]; edDraw(); edNote(); edAutoQueue(true);
}
function edTrackLock(id) {
  ed.th.locked = { ...(ed.th.locked || {}), [id]: !ed.th.locked?.[id] }; edSaveTracks();
  if (ed.th.locked[id]) { ed.multi = ed.multi.filter(x => edTrackOf(x) !== id); if (ed.sel && edTrackOf(ed.sel) === id) ed.sel = null; }
  edDraw(); edInspector();
}
function edTrackOf(x) { return { seg: "video", spd: "video", fx: "fx", txt: "text", stk: "stk", cap: "caps", nar: "caps", vo: "vo", music: "music", aud: "audio" }[x?.kind]; }
function edHeads() {
  const el = $("#edheads"); if (!el) return;
  el.innerHTML = `<div class="edhd top" style="height:24px"></div>` + (ed.heads || []).map(t => `<div class="edhd" style="height:${t.h}px${t.h > 64 ? ";align-items:flex-start;padding-top:6px" : ""}" title="${esc(t.label)}${t.extra ? " · " + esc(t.extra) : ""}">
      ${t.id === "rec" || t.id === "moms" ? `<i style="width:18px"></i>` : `<button class="edcol" onclick="edCollapse('${t.id}')" aria-expanded="${!t.closed}" aria-label="${t.closed ? "Show" : "Hide"} the ${esc(t.label)} track">${ic("chev")}</button>`}
      ${t.closed ? "" : `<svg class="ic k"><use href="#i-${ED_TRACK_IC[t.id] || "layers"}"/></svg>`}<b>${esc(t.label)}</b>${t.closed || !ED_TRACK_IC[t.id] || t.id === "rec" || t.id === "moms" ? "" : edHeadBtns(t.id)}</div><div class="edsp" style="height:4px"></div>`).join("");
  ed.heads = [];
}
function edCollapse(id) { ed.th.closed[id] = !ed.th.closed[id]; edSaveTracks(); edDraw(); }
function edRuler(total, pps) {
  const step = [0.5, 1, 2, 5, 10, 15, 30, 60].find(x => x * pps >= 56) || 60;
  ed.tick = step * pps / 2;
  let html = "";
  for (let t = 0; t <= total + 1e-6; t += step) html += `<span style="left:${t * pps}px">${edTC(t, true)}</span>`;
  return html;
}
function edDraw() {
  if (!ed || !$("#edtl")) return;
  if (ed.orig) return edDrawSource();
  $("#edtl").classList.remove("edcutting");
  edLiveSync();
  const s = ed.st, total = Math.max(edTotal(), 1), pps = ed.pps, span = Math.max(edSpan(), 1), W = Math.ceil(span * pps) + 40, so = edSegOut();
  ed.heads = [];
  const teaser = s.teaser_out > 0.05 ? `<div class="edblk teaser" style="transform:translateX(0);width:${edOut(edLead()) * pps}px" title="Cold open (the climax first)">Cold open</div>` : "";
  const segs = so.map(([a, b], i) => {
    const w = Math.max(6, (b - a) * pps);
    return `<div class="edblk seg ${edIsSel("seg", i) ? "on" : ""}" data-seg="${i}" style="transform:translateX(${a * pps}px);width:${w}px">
      ${edFilm(s.segments[i][0], s.segments[i][1], w)}<i class="h l" title="Drag left to add earlier footage, right to cut the start"></i><span>Part ${i + 1} · ${(s.segments[i][1] - s.segments[i][0]).toFixed(1)} s</span><i class="h r" title="Drag right to add later footage, left to cut the end"></i></div>`;
  }).join("");
  const spd = ed.dirtyCuts ? "" : s.speed.map((p, k) => {
    const [a, b] = edSpeedOut(p);
    return `<button class="edspd ${edIsSel("spd", k) ? "on" : ""} ${p.owner === "user" ? "mine" : ""}" data-spd="${k}" style="transform:translateX(${a * pps}px);width:${Math.max(26, (b - a) * pps)}px"
      title="${p.freeze ? "Freeze frame" : p.factor < 1 ? "Slow motion" : p.factor > 1 ? "Sped up" : "Normal speed"} ${edFx2(p.factor)}× · ${(b - a).toFixed(2)} s${p.owner === "user" ? " · your change" : " · planned by SPHURA"}. Click to change, drag to move.">${edSpdLabel(p)}</button>`;
  }).join("");
  const lanes = []; // stack overlapping text blocks in lanes
  const txt = s.overlays.map((o, i) => {
    let lane = lanes.findIndex(end => end <= o.start_s + 0.01); if (lane < 0) { lane = lanes.length; lanes.push(0); } lanes[lane] = o.end_s;
    return `<div class="edblk txt ${edIsSel("txt", i) ? "on" : ""}" data-txt="${i}" style="transform:translateX(${o.start_s * pps}px);width:${Math.max(8, (Math.min(o.end_s, total) - o.start_s) * pps)}px;top:${4 + lane * 28}px">
      <span>${o.owner === "user" ? "" : ic("spark")}${esc(o.text)}</span><i class="h r" title="Drag to change how long it shows"></i></div>`; }).join("");
  const fxl = [], fxo = s.fx.map((b, i) => i).sort((a, b) => edFxOut(s.fx[a])[0] - edFxOut(s.fx[b])[0]), fxLane = {};
  if (!ed.dirtyCuts) for (const i of fxo) {
    const [a, e] = edFxOut(s.fx[i]), end = a + Math.max(edFxMinW(s.fx[i]), (e - a) * pps) / pps;
    let lane = fxl.findIndex(x => x <= a + 0.02); if (lane < 0) { lane = fxl.length; fxl.push(0); } fxl[lane] = end; fxLane[i] = lane;
  }
  const lh = fxl.length > 5 ? 14 : 20;
  const fxh = (ed.dirtyCuts ? "" : s.fx.map((b, i) => {
    const k = edFxSpec(b.type), [a, e] = edFxOut(b), mine = b.owner === "user", rz = edFxResizable(b);
    return `<div class="edblk fx g-${k.group} t-${b.type} ${edIsSel("fx", i) ? "on" : ""} ${mine ? "mine" : ""}" data-fx="${i}" style="transform:translateX(${a * pps}px);width:${Math.max(edFxMinW(b), (e - a) * pps)}px;top:${3 + fxLane[i] * lh}px;height:${lh - 3}px"
      title="${esc(k.label)}${edFxSummary(b) ? " · " + esc(edFxSummary(b)) : ""} · ${mine ? "your change" : "planned by SPHURA"}. Click to edit, drag to move${rz ? ", drag its edges to resize" : ""}, Delete removes it.">
      ${rz ? `<i class="h l"></i>` : ""}<span>${mine ? "" : ic("spark")}${esc(k.label)}</span>${rz ? `<i class="h r"></i>` : ""}</div>`;
  }).join("")) + (ed.dirtyCuts ? `<span class="ednone">Effects come back when the preview updates</span>` : s.fx.length ? "" : `<span class="ednone">No effects on this Short: add one with the Effect button</span>`);
  edLoadAudio();
  const au = ed.audio;
  const tzA = s.teaser_out > 0.05 ? `<div class="edblk aud tz" style="transform:translateX(0);width:${edOut(edLead()) * pps}px" title="Game audio of the cold open"><span>Cold open</span></div>` : "";
  const aud = so.map(([a, b], i) => {
    const p = s.seg_audio[i] || {}, vol = p.mute ? "Muted" : Math.abs(p.gain_db || 0) >= 0.05 ? `${p.gain_db > 0 ? "+" : ""}${p.gain_db} dB` : "";
    const [s0, s1] = s.segments[i], zs = (p.zones || []).map(z => `<u class="azn" style="left:${(Math.max(z.a, s0) - s0) / (s1 - s0) * 100}%;width:${Math.max(0, Math.min(z.b, s1) - Math.max(z.a, s0)) / (s1 - s0) * 100}%" title="${z.db} dB"></u>`).join("");
    const ca = Math.max(0, (p.cut_a ?? s0) - s0) / (s1 - s0) * 100, cb = Math.max(0, s1 - (p.cut_b ?? s1)) / (s1 - s0) * 100;
    const cuts = (ca > 0.5 ? `<u class="acut" style="left:0;width:${ca}%"></u>` : "") + (cb > 0.5 ? `<u class="acut" style="right:0;width:${cb}%"></u>` : "");
    return `<div class="edblk aud ${edIsSel("aud", i) ? "on" : ""} ${p.mute ? "muted" : ""}" data-seg="${i}" style="transform:translateX(${a * pps}px);width:${Math.max(6, (b - a) * pps)}px" title="Game audio of part ${i + 1}: click to edit the sound on its own; drag an edge to silence the start or end (the video stays)${vol ? " · " + vol : ""}">
      ${zs}${cuts}<i class="h l"></i><span>Part ${i + 1}${vol ? " · " + vol : ""}</span><i class="h r"></i></div>`;
  }).join("");
  const m = au && au.music;
  const mus = m ? `<div class="edblk mus ${ed.sel?.kind === "music" ? "on" : ""}" style="transform:translateX(${m.in_s * pps}px);width:${Math.max(6, (total - m.in_s) * pps)}px" title="${esc(m.name)}">
      <span>${ic("music")}${esc(m.name)}${m.bpm ? ` · ${m.bpm} BPM` : ""}</span></div>` : `<span class="ednone">${au ? "No music on this Short" : "Loading…"}</span>`;
  // Built where they are drawn: edTrack records the names in the order it is called
  const imp = () => edImpGroups().map((g, gi) => {
    const lanes = [], blocks = g.idx.map(i => {
      const t = s.tracks[i], dur = edImpLen(t), vol = t.mute ? "Muted" : Math.abs(t.gain_db || 0) >= 0.05 ? `${t.gain_db > 0 ? "+" : ""}${t.gain_db} dB` : "";
      let lane = lanes.findIndex(end => end <= t.start_s + 0.01);
      if (lane < 0) { lane = lanes.length; lanes.push(0); }
      lanes[lane] = t.start_s + Math.max(dur, 0.01);
      return `<div class="edblk imp ${edIsSel("imp", i) ? "on" : ""} ${t.mute ? "muted" : ""}" data-imp="${i}" style="transform:translateX(${t.start_s * pps}px);width:${Math.max(6, dur * pps)}px;top:${4 + lane * 28}px"
        title="${esc(t.name)} · ${edTC(t.src_in_s)}–${edTC(t.src_out_s)} of the file · placed at ${edTC(t.start_s)}${vol ? " · " + vol : ""}${t.fade_in_s || t.fade_out_s ? ` · fade ${t.fade_in_s || 0}/${t.fade_out_s || 0} s` : ""}">
        <i class="h l" title="Drag to trim the start (the rest stays put)"></i><span>${ic("music")}${esc(t.name)}${vol ? " · " + vol : ""}</span><i class="h r" title="Drag to trim or extend the end"></i></div>`;
    }).join("");
    const id = "imp" + gi, h = Math.max(edTrackH(id, 0), Math.max(1, lanes.length) * 28 + 8);
    return edTrack(id, g.name, ed.th.closed[id] ? 12 : h, blocks + `<canvas id="edcv-imp-${gi}" class="edcv"></canvas>`, "imported audio: drag to move, edges to trim, S to split");
  }).join("");
  const impe = () => (s.tracks || []).length ? "" : edTrack(
    "impe", "Imported audio", ed.th.closed.impe ? 12 : edTrackH("impe", 38),
    `<div class="edimpempty" ondragover="event.preventDefault();event.stopPropagation();this.classList.add('over')" ondragleave="this.classList.remove('over')" ondrop="event.preventDefault();event.stopPropagation();this.classList.remove('over');edImpUpload(event.dataTransfer.files)">
      <button class="small" onclick="edImpChoose()">${ic("plus")} Import audio</button>
      <span>MP3, WAV, M4A or AAC · or drop a file anywhere on the timeline</span>
    </div>`,
    "every Short can have its own imported audio"
  );
  const mks = s.markers.map((mk, k) => { const x = edSrcToOut(mk.src_s); return x == null ? "" :
    `<i class="edmk ${edIsSel("mk", k) ? "on" : ""}" data-mk="${k}" style="transform:translateX(${x * pps}px)" title="${esc(mk.label || "Marker")} · drag to move"><b>${esc(mk.label || "")}</b></i>`; }).join("");
  const loop = ed.loop ? `<i class="edloop" style="transform:translateX(${ed.loop[0] * pps}px);width:${(ed.loop[1] - ed.loop[0]) * pps}px" title="Looping"></i>` : "";
  const capH = ed.th.closed.caps ? 12 : s.narration.length ? 64 : 36;
  const caps = s.captions.map((c, i) => `<div class="edblk cap ${edIsSel("cap", i) ? "on" : ""}" data-cap="${i}" style="transform:translateX(${c.start * pps}px);width:${Math.max(8, (Math.min(c.end, total) - c.start) * pps)}px;top:4px"
      title="${esc((c.speaker ? c.speaker + ": " : "") + c.text)}"><i class="h l"></i><span>${c.speaker ? `<b>${esc(c.speaker)}</b> ` : ""}${esc(c.text)}</span><i class="h r"></i></div>`).join("")
    + s.narration.map((n, k) => `<div class="edblk nar ${edIsSel("nar", k) ? "on" : ""}" data-nar="${k}" style="transform:translateX(${n.start * pps}px);width:${Math.max(8, (n.end - n.start) * pps)}px;top:32px"
      title="Narration caption (timed to the voice): ${esc(n.text)}"><span>${ic("mic")}${esc(n.text)}</span></div>`).join("")
    + (s.captions.length || s.narration.length ? "" : `<span class="ednone">No captions: add one at the playhead from the inspector</span>`);
  const vl = s.voice?.lines || [], drop = vl.filter(l => l.dropped).length;
  const pace = s.voice ? edPacing() : {};
  const vo = vl.map((l, k) => l.dropped || l.start == null ? "" : `<div class="edblk vo ${edIsSel("vo", k) ? "on" : ""} ${ed.voBad?.has(k) || pace[k] ? "warn" : ""}" data-vo="${k}" style="transform:translateX(${l.start * pps}px);width:${Math.max(8, (l.end - l.start) * pps)}px"
      title="${esc(l.text)}${l.mood ? " · " + l.mood : ""}${pace[k] ? " · " + esc(pace[k].join("; ")) : ""} · drag to move"><span>${ed.voBad?.has(k) || pace[k] ? ic("alert") : ""}${esc(l.text)}</span></div>`).join("")
    + (drop ? `<button class="edvodrop" onclick="edSelect('vo',${vl.findIndex(l => l.dropped)})" title="Lines that are out of the Short: select one to place it">${drop} line${drop > 1 ? "s" : ""} ${vl.some(l => l.dropped && l.lost) ? "out of the cut" : "didn't fit"}</button>` : "")
    + (vl.length ? "" : `<span class="ednone">No voice-over: add one from the Shorts page</span>`);
  const stk = edStkBlocks(total, pps), mot = edMotBlocks(pps); ed.motLanes = mot.lanes;
  const motH = ed.th.closed.mot ? 12 : Math.max(edTrackH("mot", 0), Math.max(1, mot.lanes) * 22 + 8);
  const th = { stk: Math.max(ed.th.closed.stk ? 12 : 0, edTrackH("stk", 0), ed.th.closed.stk ? 0 : Math.max(1, stk.lanes) * 28 + 8), fx: Math.max(ed.th.closed.fx ? 12 : 0, edTrackH("fx", 0), ed.th.closed.fx ? 0 : Math.max(1, fxl.length) * lh + 8), video: edTrackH("video", 48), audio: edTrackH("audio", 34), music: edTrackH("music", 34), text: Math.max(ed.th.closed.text ? 12 : 0, edTrackH("text", 0), ed.th.closed.text ? 0 : Math.max(1, lanes.length) * 28 + 8) };
  $("#edtl").innerHTML = `<div class="edinner" style="width:${W}px;--so:${edScrOff() * pps}px">
    <div class="edruler"><div class="edticks" style="--tick:${(edRuler(span, pps), ed.tick)}px">${edRuler(span, pps)}</div><div class="edrin">${loop}${edQuietHtml(pps)}${ed.aiPrev ? `<i class="edaiprev" style="transform:translateX(${ed.aiPrev[0] * pps}px);width:${Math.max(4, (ed.aiPrev[1] - ed.aiPrev[0]) * pps)}px" title="Suggested change"></i>` : ""}${mks}<span id="edhov" class="edhov" hidden></span></div></div>
    ${edTrack("video", "Video", th.video, teaser + segs + spd + (ed.orig ? "" : edXfMarks(so, pps)), ed.dirtyCuts && s.speed.length ? "speed badges come back when the preview updates" : "")}
    ${edTrack("fx", "Effects", th.fx, fxh, ed.dirtyCuts ? "effects come back when the preview updates" : "")}
    ${edTrack("mot", "Motion", motH, mot.html, "keyframed zoom, turn and pan: click a diamond to go to it, drag to move it")}
    ${edTrack("audio", "Game audio", th.audio, tzA + aud + `<canvas id="edcv-audio" class="edcv"></canvas>`)}
    ${edTrack("snd_d", "Death sound", ed.th.closed.snd_d ? 12 : 30, edSndBlocks("death", total, pps))}
    ${edTrack("snd_k", "Kill sound", ed.th.closed.snd_k ? 12 : 30, edSndBlocks("kill", total, pps))}
    ${edTrack("music", "Music", th.music, mus + `<canvas id="edcv-music" class="edcv"></canvas>`)}
    ${imp()}${impe()}
    ${s.voice ? edTrack("vo", "Voice-over", ed.th.closed.vo ? 12 : 30, vo) : ""}
    ${edTrack("text", "Text", th.text, txt)}
    ${edTrack("stk", "Stickers", th.stk, stk.html)}
    ${edTrack("scr", "Screens", ed.th.closed.scr ? 12 : 30, edScrBlocks(total, pps), "start screen sits before the Short, end screen after it")}
    ${edTrack("caps", "Captions", capH, caps)}
    <div id="edph" class="edph" style="transform:translateX(${(edNow() + edScrOff()) * pps}px)"><i class="edphh" title="Drag to move through the Short"></i></div>
    <i id="edguide" class="edguide" hidden></i><i id="edins" class="edins" hidden></i><div id="edbox" class="edbox" hidden></div>
    </div>`;
  ed.rulerPps = pps;
  edHeads(); edWaves(); edFab();
}
function edPos(el, x, w) { el.style.transform = `translateX(${x}px)`; if (w != null) el.style.width = w + "px"; }
function edReq() { if (!ed.raf) ed.raf = requestAnimationFrame(edLayout); }
function edLayout() {
  // Move what's already drawn (no rebuild) while dragging, zooming or changing speed
  ed.raf = 0;
  const tl = $("#edtl"); if (!tl || !ed) return;
  if (ed.orig) return edLayoutSource();
  const s = ed.st, pps = ed.pps, so = edSegOut(), total = Math.max(edTotal(), 1), span = Math.max(edSpan(), 1);
  const inner = tl.querySelector(".edinner"); if (inner) { inner.style.width = Math.ceil(span * pps) + 40 + "px"; inner.style.setProperty("--so", edScrOff() * pps + "px"); }
  if (ed.rulerPps !== pps) { const r = tl.querySelector(".edticks"); if (r) { r.innerHTML = edRuler(span, pps); r.style.setProperty("--tick", ed.tick + "px"); } ed.rulerPps = pps; }
  tl.querySelectorAll("[data-seg]").forEach(el => {
    const i = +el.dataset.seg, r = so[i]; if (!r) return;
    const w = Math.max(6, (r[1] - r[0]) * pps); edPos(el, r[0] * pps, w);
    const f = el.querySelector(".edfilm"), sg = s.segments[i];
    if (f && sg) { const pxs = w / Math.max(0.01, sg[1] - sg[0]); f.style.transformOrigin = "0 0"; f.style.transform = `translateX(${(+f.dataset.a0 - sg[0]) * pxs}px) scaleX(${pxs / +f.dataset.pxs})`; }
  });
  tl.querySelectorAll(".edblk.teaser, .edblk.aud.tz").forEach(el => el.style.width = edOut(edLead()) * pps + "px");
  tl.querySelectorAll("[data-txt]").forEach(el => { const o = s.overlays[+el.dataset.txt]; if (o) edPos(el, o.start_s * pps, Math.max(8, (Math.min(o.end_s, total) - o.start_s) * pps)); });
  tl.querySelectorAll("[data-snd]").forEach(el => edSndPlace(el, pps));
  tl.querySelectorAll("[data-stk]").forEach(el => { const o = s.stickers[+el.dataset.stk]; if (o) edPos(el, o.start_s * pps, Math.max(8, (Math.min(o.end_s, total) - o.start_s) * pps)); });
  tl.querySelectorAll("[data-scr]").forEach(el => { const k = el.dataset.scr, o = s.screens?.[k]; if (o) edPos(el, edScrX(k, total, pps), Math.max(24, o.duration_s * pps)); });
  tl.querySelectorAll("[data-qz]").forEach(el => { const r = edQuietOut(s.quiet[+el.dataset.qz] || {}); if (r) edPos(el, r[0] * pps, (r[1] - r[0]) * pps); });
  tl.querySelectorAll("[data-vo]").forEach(el => { const l = s.voice?.lines[+el.dataset.vo]; if (l && l.start != null) edPos(el, l.start * pps, Math.max(8, (l.end - l.start) * pps)); });
  tl.querySelectorAll("[data-cap]").forEach(el => { const c = s.captions[+el.dataset.cap]; if (c) edPos(el, c.start * pps, Math.max(8, (Math.min(c.end, total) - c.start) * pps)); });
  tl.querySelectorAll("[data-nar]").forEach(el => { const n = s.narration[+el.dataset.nar]; if (n) edPos(el, n.start * pps, Math.max(8, (n.end - n.start) * pps)); });
  tl.querySelectorAll("[data-spd]").forEach(el => { const p = s.speed[+el.dataset.spd]; if (!p) return; const [a, b] = edSpeedOut(p); edPos(el, a * pps, Math.max(26, (b - a) * pps)); el.textContent = edSpdLabel(p); });
  tl.querySelectorAll("[data-fx]").forEach(el => { const b = s.fx[+el.dataset.fx]; if (!b) return; const [a, e] = edFxOut(b); edPos(el, a * pps, Math.max(edFxMinW(b), (e - a) * pps)); });
  tl.querySelectorAll("[data-mk]").forEach(el => { const m = s.markers[+el.dataset.mk], x = m && edSrcToOut(m.src_s); if (x != null) edPos(el, x * pps); });
  tl.querySelectorAll("[data-imp]").forEach(el => { const t = s.tracks?.[+el.dataset.imp]; if (t) edPos(el, t.start_s * pps, Math.max(6, edImpLen(t) * pps)); });
  const mt = tl.querySelector('.edtrack[data-tr="mot"]'); if (mt && !ed.th.closed.mot && edMotProps().length === ed.motLanes) mt.innerHTML = edMotBlocks(pps).html;
  const mus = tl.querySelector(".edblk.mus"), m = ed.audio?.music; if (mus && m) edPos(mus, m.in_s * pps, Math.max(6, (total - m.in_s) * pps));
  const lp = tl.querySelector(".edloop"); if (lp && ed.loop) edPos(lp, ed.loop[0] * pps, (ed.loop[1] - ed.loop[0]) * pps);
  const ph = $("#edph"); if (ph) ph.style.transform = `translateX(${(edNow() + edScrOff()) * pps}px)`;
  edWaves(); edFab();
}

// ---------- Selection ----------
function edSelValid(x) {
  if (!x) return false;
  const s = ed.st;
  return x.kind === "seg" || x.kind === "aud" ? !!s.segments[x.i] : x.kind === "txt" ? !!s.overlays[x.i] : x.kind === "stk" ? !!s.stickers?.[x.i] : x.kind === "spd" ? !!s.speed[x.i] && !ed.dirtyCuts : x.kind === "fx" ? !!s.fx[x.i] && !ed.dirtyCuts
    : x.kind === "mk" ? !!s.markers[x.i] : x.kind === "qz" ? !!s.quiet[x.i] : x.kind === "vo" ? !!s.voice?.lines[x.i] : x.kind === "cap" ? !!s.captions[x.i] : x.kind === "nar" ? !!s.narration[x.i] : x.kind === "scr" ? !!s.screens?.[x.i] : x.kind === "snd" ? !!s.sounds?.[x.i] : x.kind === "imp" ? !!s.tracks?.[x.i] : x.kind === "xf" ? !ed.orig && x.i >= 0 && x.i <= s.segments.length : true;
}
function edSelAll() { return [ed.sel, ...ed.multi].filter(x => x && edSelValid(x)); }
function edIsSel(kind, i) { return edSelAll().some(x => x.kind === kind && x.i === i); }
function edSelect(kind, i) { ed.sel = kind ? { kind, i } : null; ed.multi = []; edMarkSel(); edInspector(); edDrawText(edNow()); }
function edToggleSel(kind, i) {
  // Shift+click adds or removes parts and texts from the selection
  if (ed.sel?.kind === kind && ed.sel.i === i) { ed.sel = ed.multi.shift() || null; }
  else if (ed.multi.some(x => x.kind === kind && x.i === i)) ed.multi = ed.multi.filter(x => !(x.kind === kind && x.i === i));
  else if (!ed.sel || !["seg", "txt"].includes(ed.sel.kind)) { ed.sel = { kind, i }; ed.multi = []; }
  else ed.multi.push({ kind, i });
  edMarkSel(); edInspector(); edDrawText(edNow());
}
function edMarkSel() {
  if (ed.orig) return edDraw();
  const tl = $("#edtl"); if (!tl) return;
  tl.querySelectorAll("[data-seg]").forEach(el => el.classList.toggle("on", edIsSel(el.classList.contains("aud") ? "aud" : "seg", +el.dataset.seg)));
  tl.querySelectorAll("[data-txt]").forEach(el => el.classList.toggle("on", edIsSel("txt", +el.dataset.txt)));
  tl.querySelectorAll("[data-stk]").forEach(el => el.classList.toggle("on", edIsSel("stk", +el.dataset.stk)));
  tl.querySelectorAll("[data-scr]").forEach(el => el.classList.toggle("on", edIsSel("scr", el.dataset.scr)));
  tl.querySelectorAll("[data-snd]").forEach(el => el.classList.toggle("on", edIsSel("snd", +el.dataset.snd)));
  if (edScr.play?.dataset?.still && ed.sel?.kind !== "scr") edScrStop(); // the screen's still goes with its selection
  tl.querySelectorAll("[data-spd]").forEach(el => el.classList.toggle("on", edIsSel("spd", +el.dataset.spd)));
  tl.querySelectorAll("[data-fx]").forEach(el => el.classList.toggle("on", edIsSel("fx", +el.dataset.fx)));
  tl.querySelectorAll("[data-mk]").forEach(el => el.classList.toggle("on", edIsSel("mk", +el.dataset.mk)));
  tl.querySelectorAll("[data-cap]").forEach(el => el.classList.toggle("on", edIsSel("cap", +el.dataset.cap)));
  tl.querySelectorAll("[data-vo]").forEach(el => el.classList.toggle("on", edIsSel("vo", +el.dataset.vo)));
  tl.querySelectorAll("[data-qz]").forEach(el => el.classList.toggle("on", edIsSel("qz", +el.dataset.qz)));
  tl.querySelectorAll("[data-nar]").forEach(el => el.classList.toggle("on", edIsSel("nar", +el.dataset.nar)));
  tl.querySelectorAll("[data-imp]").forEach(el => el.classList.toggle("on", edIsSel("imp", +el.dataset.imp)));
  tl.querySelector(".edblk.mus")?.classList.toggle("on", ed.sel?.kind === "music");
  edFab();
}
function edSelRange(x) {
  // Where a selected item sits on the Short's timeline
  const s = ed.st;
  if (x.kind === "seg") return edSegOut()[x.i];
  if (x.kind === "txt") return [s.overlays[x.i].start_s, s.overlays[x.i].end_s];
  if (x.kind === "spd") return edSpeedOut(s.speed[x.i]);
  if (x.kind === "fx") return edFxOut(s.fx[x.i]);
  if (x.kind === "mk") { const t = edSrcToOut(s.markers[x.i].src_s); return t == null ? null : [t, t]; }
  if (x.kind === "cap") return [s.captions[x.i].start, s.captions[x.i].end];
  if (x.kind === "qz") { const z = edQuietOut(s.quiet[x.i]); return z; }
  if (x.kind === "vo") { const l = s.voice?.lines[x.i]; return l && l.start != null ? [l.start, l.end] : null; }
  if (x.kind === "nar") return [s.narration[x.i].start, s.narration[x.i].end];
  if (x.kind === "snd") return edSndOut(x.i);
  if (x.kind === "imp") { const t = s.tracks?.[x.i]; return t ? [t.start_s, t.start_s + edImpLen(t)] : null; }
  return null;
}
function edFab() {} // the floating action bar gave way to the timeline toolbar and right-click menu

// ---------- Pointer input ----------
function edDown(ev) {
  if (ev.button !== 0 || !ed) return;
  const t = ev.target;
  if (t.closest(".edcol")) return; // its button handles the click
  const split = t.closest(".edsplit"); if (split) return edResizeTrack(ev, split.dataset.tr);
  const mk = t.closest("[data-mk]"); if (mk) return edDragMarker(ev, +mk.dataset.mk);
  const qz = t.closest("[data-qz]"); if (qz) { ev.preventDefault(); return edSelect("qz", +qz.dataset.qz); }
  const sh = t.closest(".edscrh"); if (sh) return edScrResize(ev, sh.closest("[data-scr]").dataset.scr);
  const sc = t.closest("[data-scr]"); if (sc) { ev.preventDefault(); return edScrFocus(sc.dataset.scr); }
  if (t.closest(".edruler") || t.closest(".edphh")) return edScrub(ev);
  if (ed.orig) {
    const sg = t.closest(".edblk.seg"); if (sg) return edDragSeg(ev, +sg.dataset.i);
    const m = t.closest(".edblk.mom"); if (m) { ev.preventDefault(); return edPickMoment(+m.dataset.k); }
    if (t.closest("#edrec")) return edSelectRange(ev);
    return edScrub(ev);
  }
  const kf = t.closest("[data-kf]"); if (kf) { if (t.closest(".edtrack.locked")) return; const [p, i] = kf.dataset.kf.split(":"); return edDragKf(ev, p, +i); }
  const mo = t.closest("[data-mot]"); if (mo) { ev.preventDefault(); edSeekTo(ev.clientX); return edMotOpen(); }
  const sn = t.closest("[data-snd]"); if (sn) return edSndDrag(ev, +sn.dataset.snd, t.closest(".h")?.classList.contains("l") ? "l" : t.closest(".h") ? "r" : "");
  const fb = t.closest("[data-fx]"); if (fb) return edDragFx(ev, +fb.dataset.fx, t.closest(".h")?.classList.contains("l") ? "l" : t.closest(".h") ? "r" : "");
  const sp = t.closest("[data-spd]"); if (sp) return edDragSpeed(ev, +sp.dataset.spd);
  const xf = t.closest("[data-xf]"); if (xf) { ev.preventDefault(); ev.stopPropagation(); return edSelect("xf", +xf.dataset.xf); }
  const sg = t.closest("[data-seg]"); if (sg) return edDragSeg(ev, +sg.dataset.seg);
  const tx = t.closest("[data-txt]"); if (tx) return edDragTxt(ev, +tx.dataset.txt);
  const sk = t.closest("[data-stk]"); if (sk) return edDragStk(ev, +sk.dataset.stk);
  const cp = t.closest("[data-cap]"); if (cp) return edDragCap(ev, +cp.dataset.cap);
  const vb = t.closest("[data-vo]"); if (vb) return edDragVo(ev, +vb.dataset.vo);
  const nr = t.closest("[data-nar]"); if (nr) { ev.preventDefault(); return edSelect("nar", +nr.dataset.nar); }
  const im = t.closest("[data-imp]"); if (im) return edDragImp(ev, +im.dataset.imp);
  if (t.closest(".edblk.mus")) { ev.preventDefault(); return edSelect("music", 0); }
  if (t.closest(".edblk.teaser, .edblk.tz")) return edScrub(ev);
  if (t.closest(".edimpempty button")) return;  // let the button get its click
  return edBoxOrSeek(ev);
}
function edDrag(ev, onMove, onUp) {
  // Drag in timeline seconds; scrolls when the pointer nears an edge and redraws once per frame
  ev.preventDefault(); ev.stopPropagation();
  const box = $("#edtl"), x0 = ev.clientX, sl0 = box.scrollLeft, scale = ed.orig ? ed.spps : ed.pps;
  let last = ev, roll = 0;
  try { box.setPointerCapture(ev.pointerId); } catch {}
  ed.drag = true;
  const apply = () => { onMove((last.clientX - x0 + box.scrollLeft - sl0) / scale, last); edReq(); };
  const edgeRoll = () => {
    const b = box.getBoundingClientRect(), dx = last.clientX > b.right - 30 ? 14 : last.clientX < b.left + 30 ? -14 : 0;
    if (dx && (dx < 0 ? box.scrollLeft > 0 : box.scrollLeft < box.scrollWidth - box.clientWidth)) { box.scrollLeft += dx; apply(); roll = requestAnimationFrame(edgeRoll); }
    else roll = 0;
  };
  const move = e => { last = e; apply(); if (!roll) roll = requestAnimationFrame(edgeRoll); };
  const up = e => {
    window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); window.removeEventListener("pointercancel", up);
    cancelAnimationFrame(roll); edGuide(null); ed.drag = false; onUp && onUp(e);
  };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up); window.addEventListener("pointercancel", up);
}
function edTargets(skip = {}) {
  const s = ed.st, out = [0, edTotal()];
  if (!skip.ph) out.push(edNow());
  edSegOut().forEach(([a, b], i) => { if (skip.seg !== i) out.push(a, b); });
  s.overlays.forEach((o, i) => { if (skip.txt !== i) out.push(o.start_s, o.end_s); });
  (s.stickers || []).forEach((o, i) => { if (skip.stk !== i) out.push(o.start_s, o.end_s); });
  s.captions.forEach((c, i) => { if (skip.cap !== i) out.push(c.start, c.end); });
  s.narration.forEach(n => out.push(n.start, n.end));
  (s.voice?.lines || []).forEach((l, k) => { if (skip.vo !== k && l.start != null && !l.dropped) out.push(l.start, l.end); });
  (s.sounds || []).forEach((b, k) => { if (skip.snd !== k) out.push(...edSndOut(k)); });
  s.markers.forEach((m, k) => { if (skip.mk !== k) { const x = edSrcToOut(m.src_s); if (x != null) out.push(x); } });
  (s.tracks || []).forEach((t, i) => {
    if (skip.imp === i) return;
    const len = Math.min(t.src_out_s - t.src_in_s, Math.max(0, edImpMax() - t.start_s));
    if (len > 0) out.push(t.start_s, t.start_s + len);
  });
  if (!ed.dirtyCuts) { s.fx.forEach((b, k) => { if (skip.fx !== k && edFxSpec(b.type).shape !== "whole") out.push(...edFxOut(b)); });
    s.speed.forEach((p, k) => { if (skip.spd !== k) out.push(...edSpeedOut(p)); }); if (ed.audio?.music) out.push(...ed.audio.music.beats); }
  return out;
}
function edSnapShift(points, e, skip) {
  // How far to move so the closest of points lands on a snap target within 8 px (Alt: none)
  if (!ed.snap || e?.altKey || ed.orig) { edGuide(null); return 0; }
  let best = null, d = 8 / ed.pps;
  const targets = edTargets(skip);
  for (const p of points) for (const x of targets) if (Math.abs(x - p) < d) { d = Math.abs(x - p); best = [x, x - p]; }
  edGuide(best && best[0]); return best ? best[1] : 0;
}
function edGuide(t) { const g = $("#edguide"); if (!g) return; g.hidden = t == null; if (t != null) g.style.transform = `translateX(${(t + edScrOff()) * ed.pps}px)`; }
function edSnapToggle() { ed.snap = !ed.snap; localStorage.setItem("sphura_snap", ed.snap ? "on" : "off"); const b = $("#edsnapbtn"); b.classList.toggle("on", ed.snap); b.setAttribute("aria-pressed", ed.snap); }
function edSeekTo(clientX, e) {
  if (ed.orig) {
    const t = edSrcAt(clientX); $("#edvid").currentTime = t;
    $("#edph").style.transform = `translateX(${t * ed.spps}px)`; edTimeText(edSrcLabel(t), "");
    return;
  }
  const r = $("#edtl .edinner").getBoundingClientRect(), total = edTotal();
  let t = Math.min(total, Math.max(0, (clientX - r.left) / ed.pps - edScrOff()));
  if (e) t += edSnapShift([t], e, { ph: true });
  edGoto(t);
  // Move the playhead and text right away; the video frame follows when it has seeked
  $("#edph").style.transform = `translateX(${(t + edScrOff()) * ed.pps}px)`;
  edTimeText(`${t.toFixed(1)} s / ${total.toFixed(1)} s`, "");
  const sp = $("#edsplitwrap button"); if (sp) sp.disabled = !edSplitOk();
  edDrawText(t); edFab();
}
function edScrub(ev) {
  // Click or drag on the ruler, the playhead or a cold-open block to move through the Short
  const v = $("#edvid"), playing = !v.paused;
  v.pause(); edRev(false); document.body.classList.add("edscrub"); edSeekTo(ev.clientX, ev);
  edDrag(ev, (d, e) => edSeekTo(e.clientX, e), () => {
    document.body.classList.remove("edscrub"); if (playing) v.play(); else setTimeout(edTick, 80);
  });
}
function edBoxOrSeek(ev) {
  // A click on empty track space moves the playhead; a drag draws a box that selects parts and texts
  const inner = $("#edtl .edinner"), r0 = inner.getBoundingClientRect(), x0 = ev.clientX - r0.left, y0 = ev.clientY - r0.top, box = $("#edbox");
  let moved = false, x1 = x0, y1 = y0;
  edDrag(ev, (d, e) => {
    const r = inner.getBoundingClientRect(); x1 = e.clientX - r.left; y1 = e.clientY - r.top;
    if (!moved && Math.hypot(x1 - x0, y1 - y0) < 5) return;
    moved = true; box.hidden = false;
    Object.assign(box.style, { left: Math.min(x0, x1) + "px", top: Math.min(y0, y1) + "px", width: Math.abs(x1 - x0) + "px", height: Math.abs(y1 - y0) + "px" });
  }, () => {
    box.hidden = true;
    if (!moved) { edSeekTo(ev.clientX); setTimeout(edTick, 80); if (!ev.shiftKey) edSelect(null); return; }
    const r = inner.getBoundingClientRect(), L = Math.min(x0, x1), R = Math.max(x0, x1), T = Math.min(y0, y1), B = Math.max(y0, y1), got = [];
    inner.querySelectorAll("[data-seg], [data-txt]").forEach(el => {
      if (el.closest(".edtrack.locked")) return;
      const b = el.getBoundingClientRect(), bl = b.left - r.left, bt = b.top - r.top;
      if (bl < R && bl + b.width > L && bt < B && bt + b.height > T) {
        const item = el.dataset.seg != null ? { kind: "seg", i: +el.dataset.seg } : { kind: "txt", i: +el.dataset.txt };
        if (!got.some(x => x.kind === item.kind && x.i === item.i)) got.push(item);
      }
    });
    const keep = ev.shiftKey ? edSelAll().filter(x => ["seg", "txt"].includes(x.kind)) : [];
    const all = [...keep, ...got.filter(g => !keep.some(x => x.kind === g.kind && x.i === g.i))];
    ed.sel = all[0] || null; ed.multi = all.slice(1); edMarkSel(); edInspector(); edDrawText(edNow());
  });
}
function edResizeTrack(ev, id) {
  ev.preventDefault();
  const el = $(`#edtl .edtrack[data-tr="${id}"]`), y0 = ev.clientY, h0 = el.clientHeight;
  const move = e => {
    ed.th[id] = Math.round(Math.min(240, Math.max(20, h0 + e.clientY - y0))); delete ed.th.closed[id];
    el.style.height = ed.th[id] + "px"; edWaves();
  };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); edSaveTracks(); edDraw(); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}
function edDragSeg(ev, i) {
  const edge = ev.target.classList.contains("l") ? "l" : ev.target.classList.contains("r") ? "r" : null;
  if (!edge) {
    if (ev.target.closest(".edblk.aud") && !ed.orig) return edSelect("aud", i);  // the sound alone
    if (ev.shiftKey && !ed.orig) return edToggleSel("seg", i);
    if (!edIsSel("seg", i)) edSelect("seg", i);
    if (!ed.orig) edReorder(ev, i);
    return;
  }
  if (ev.target.closest(".edblk.aud") && !ed.orig) return edAudTrim(ev, i, edge);  // sound only
  edSelect("seg", i);
  const segs = ed.st.segments, seg = segs[i], [a0, b0] = seg, src = ed.st.source_duration;
  // Grow up to the neighbouring part in the recording, so no footage is used twice
  const lo = Math.max(0, ...segs.filter((x, k) => k !== i && x[1] <= a0 + 0.01).map(x => x[1]));
  const hi = Math.min(src, ...segs.filter((x, k) => k !== i && x[0] >= b0 - 0.01).map(x => x[0]));
  const tv = ed.orig ? $("#edvid") : $("#edtrimv"), lab = $("#edtrimlab");
  if (!ed.orig && !tv.src) tv.src = `/v1/clips/${ed.st.id}/source`;
  if (!ed.orig) tv.hidden = false;
  let want = null, busy = false;
  const show = t => { // one seek at a time keeps the preview responsive
    want = t;
    if (tv.readyState < 1) { tv.onloadedmetadata = () => show(want); return; } // not loaded yet: seek once it is
    if (busy) return;
    busy = true; tv.currentTime = t;
    const done = () => { busy = false; if (Math.abs(want - tv.currentTime) > 0.05) show(want); };
    tv.onseeked = done; setTimeout(() => busy && done(), 400); // never get stuck on a lost event
  };
  const label = () => {
    const t = edge === "l" ? seg[0] : seg[1], grown = edge === "l" ? a0 - seg[0] : seg[1] - b0;
    lab.hidden = false;
    lab.textContent = `Part ${i + 1} ${edge === "l" ? "starts" : "ends"} at ${edTC(t)} · ${(seg[1] - seg[0]).toFixed(1)} s`
      + (Math.abs(grown) >= 0.05 ? ` (${grown > 0 ? "+" : "−"}${Math.abs(grown).toFixed(1)} s)` : "")
      + ((edge === "l" ? seg[0] <= lo + 0.01 : seg[1] >= hi - 0.01) ? (edge === "l" ? (lo > 0 ? " · reached the previous part" : " · start of the recording") : (hi < src ? " · reached the next part" : " · end of the recording")) : "");
  };
  show(edge === "l" ? a0 : b0); label();
  ed.pending = `Trim part ${i + 1}`;
  edDrag(ev, (d, e) => {
    // First change: the timeline switches to the 1:1 layout of unrendered cuts (redrawn on release)
    if (!ed.dirtyCuts && !ed.orig) $("#edtl").classList.add("edcutting");
    ed.dirtyCuts = true;
    if (edge === "l") seg[0] = Math.min(Math.max(lo, a0 + d), seg[1] - 0.3);
    else {
      seg[1] = Math.max(Math.min(hi, b0 + d), seg[0] + 0.3);
      const so = edSegOut()[i], sh = edSnapShift([so[1]], e, { seg: i });
      if (sh) seg[1] = Math.max(Math.min(hi, seg[1] + sh), seg[0] + 0.3);
    }
    show(edge === "l" ? seg[0] : seg[1]); label();
  }, () => {
    if (!ed.orig) tv.hidden = true; lab.hidden = true;
    edDraw(); edInspector();
    setTimeout(() => { // land the playhead on the new edge so Play starts there
      if (ed.orig) return;
      edLiveSync(); const so = edSegOut()[i]; if (!so) return;
      const t = edge === "l" ? so[0] : Math.max(so[0], so[1] - 1);
      const v = $("#edvid"); if (v.readyState >= 1) edGoto(t); else v.onloadedmetadata = () => edGoto(t);
      setTimeout(edTick, 120);
    }, 0);
  });
}
function edReorder(ev, i) {
  // Drag a part's body to another place in the Short; a line shows where it will land
  const els = [...$("#edtl").querySelectorAll(`[data-seg="${i}"]`)], line = $("#edins"), so = edSegOut(), pps = ed.pps;
  const others = so.map((r, k) => [r, k]).filter(([, k]) => k !== i);
  let moved = false, to = i;
  const inner = $("#edtl .edinner");
  edDrag(ev, (d, e) => {
    if (!moved && Math.abs(d * pps) < 5) return;
    moved = true; els.forEach(el => { el.classList.add("ghost"); el.style.transform = `translateX(${(so[i][0] + d) * pps}px)`; });
    const at = (e.clientX - inner.getBoundingClientRect().left) / pps - edScrOff(); // lands where the pointer is
    to = others.filter(([r]) => (r[0] + r[1]) / 2 < at).length;
    const x = to === 0 ? (others[0]?.[0][0] ?? 0) : others[to - 1][0][1];
    line.hidden = false; line.style.transform = `translateX(${(x + edScrOff()) * pps}px)`;
  }, () => {
    line.hidden = true; els.forEach(el => el.classList.remove("ghost"));
    if (!moved || to === i) { edLayout(); return; }
    edMovePart(i, to);
  });
}
function edMovePart(i, to) {
  const s = ed.st; if (to < 0 || to >= s.segments.length || to === i) return;
  const [seg] = s.segments.splice(i, 1), [au] = s.seg_audio.splice(i, 1);
  s.segments.splice(to, 0, seg); s.seg_audio.splice(to, 0, au || { gain_db: 0, mute: false });
  ed.dirtyCuts = true; ed.sel = { kind: "seg", i: to }; ed.multi = [];
  edCommit(`Move part ${i + 1}`); edDraw(); edInspector();
}
function edRecordingOrder() {
  const s = ed.st, order = s.segments.map((x, i) => i).sort((a, b) => s.segments[a][0] - s.segments[b][0]);
  s.segments = order.map(i => s.segments[i]); s.seg_audio = order.map(i => s.seg_audio[i] || { gain_db: 0, mute: false });
  ed.dirtyCuts = true; ed.sel = null; ed.multi = []; edCommit("Put parts in recording order"); edDraw(); edInspector();
}
function edDragTxt(ev, i) {
  if (ev.shiftKey) return edToggleSel("txt", i);
  if (!edIsSel("txt", i)) edSelect("txt", i);
  const o = ed.st.overlays[i], s0 = o.start_s, e0 = o.end_s, total = edTotal(), resize = ev.target.classList.contains("r");
  ed.pending = resize ? "Change text length" : "Move text in time";
  edDrag(ev, (d, e) => {
    if (resize) { o.end_s = Math.max(o.start_s + 0.2, Math.min(total, e0 + d)); o.end_s = Math.max(o.start_s + 0.2, o.end_s + edSnapShift([o.end_s], e, { txt: i })); }
    else {
      const len = e0 - s0; o.start_s = Math.max(0, Math.min(total - len, s0 + d));
      o.start_s = Math.max(0, Math.min(total - len, o.start_s + edSnapShift([o.start_s, o.start_s + len], e, { txt: i }))); o.end_s = o.start_s + len;
    }
    edDrawText(edNow());
  }, () => { edDraw(); edInspector(); });
}
function edDragCap(ev, i) {
  if (!edIsSel("cap", i)) edSelect("cap", i);
  const c = ed.st.captions[i], s0 = c.start, e0 = c.end, total = edTotal(), side = ev.target.classList.contains("r") ? "r" : ev.target.classList.contains("l") ? "l" : "";
  ed.pending = side ? "Change caption timing" : "Move caption";
  edDrag(ev, (d, e) => {
    if (side === "r") c.end = +Math.max(c.start + 0.2, Math.min(total, e0 + d + edSnapShift([e0 + d], e, { cap: i }))).toFixed(2);
    else if (side === "l") c.start = +Math.min(c.end - 0.2, Math.max(0, s0 + d + edSnapShift([s0 + d], e, { cap: i }))).toFixed(2);
    else { const len = e0 - s0; let a = Math.max(0, Math.min(total - len, s0 + d)); a = Math.max(0, Math.min(total - len, a + edSnapShift([a, a + len], e, { cap: i }))); c.start = +a.toFixed(2); c.end = +(a + len).toFixed(2); }
    edDrawText(edNow());
  }, () => { ed.st.captions.sort((a, b) => a.start - b.start); ed.sel = { kind: "cap", i: ed.st.captions.indexOf(c) }; edDraw(); edInspector(); });
}
function edDragImp(ev, i) {
  // Imported audio: drag the middle to move it, an edge to trim; extending can only use the file's own audio
  const t = ed.st.tracks?.[i]; if (!t) return;
  if (!edIsSel("imp", i)) edSelect("imp", i);
  const side = ev.target.classList.contains("l") ? "l" : ev.target.classList.contains("r") ? "r" : "";
  const el = ev.target.closest("[data-imp]"), total = edImpMax(), pps = ed.pps;
  const s0 = t.start_s, a0 = t.src_in_s, b0 = t.src_out_s, fileDur = t.duration_s || b0, len = b0 - a0;
  let moved = false;
  ed.pending = `${side ? "Trim" : "Move"} imported audio`;
  const show = () => {
    if (!el) return;
    el.style.transform = `translateX(${t.start_s * pps}px)`;
    el.style.width = Math.max(6, edImpLen(t) * pps) + "px";
  };
  edDrag(ev, (d, e) => {
    if (side === "l") {
      let x = Math.max(Math.max(-a0, -s0), Math.min(d, len - 0.2));
      x += edSnapShift([s0 + x], e, { imp: i }); // snap the start; the source follows
      x = Math.max(Math.max(-a0, -s0), Math.min(len - 0.2, x));
      t.start_s = +(s0 + x).toFixed(3); t.src_in_s = +(a0 + x).toFixed(3);
    } else if (side === "r") {
      const grow = Math.max(0, Math.min(fileDur - b0, total - s0 - len));
      let x = Math.max(-(len - 0.2), Math.min(d, grow));
      x += edSnapShift([s0 + len + x], e, { imp: i }); // snap the end
      x = Math.max(-(len - 0.2), Math.min(grow, x));
      t.src_out_s = +(b0 + x).toFixed(3);
    } else {
      let a = Math.max(0, Math.min(Math.max(0, total - len), s0 + d));
      a += edSnapShift([a, a + len], e, { imp: i });
      t.start_s = +Math.max(0, Math.min(Math.max(0, total - len), a)).toFixed(3);
    }
    moved = moved || Math.abs(t.start_s - s0) > 0.001 || Math.abs(t.src_in_s - a0) > 0.001 || Math.abs(t.src_out_s - b0) > 0.001;
    show();
  }, () => {
    if (!moved) { edDraw(); return; }
    edDraw(); edInspector(); edCommit(`${side ? "Trim" : "Move"} ${t.name}`);
  });
}
function edAddCaption() {
  const t = +edNow().toFixed(2), c = { start: t, end: +Math.min(edTotal(), t + 2).toFixed(2), speaker: "", text: "New caption", _k: ++ed.k };
  ed.st.captions.push(c); ed.st.captions.sort((a, b) => a.start - b.start);
  ed.sel = { kind: "cap", i: ed.st.captions.indexOf(c) }; ed.multi = [];
  edDraw(); edInspector(); edDrawText(edNow()); edCommit("Add caption"); edCapFocus();
}
function edCapFocus() { edInspector(); setTimeout(() => { const el = $("#edcaptext"); el?.focus(); el?.select(); }, 30); }
function edCapStyle(v) { ed.st.caption_style = v; ed.pending = "Change caption style"; edDrawText(edNow()); edInspector(); }
// Narration in groups of up to three words, as the export draws it (render.py: bites)
function edBite(n, t) {
  const g = [[]];
  for (const w of n.text.split(/\s+/).filter(Boolean)) {
    const c = g[g.length - 1];
    if (c.length && (c.length >= 3 || [...c, w].join(" ").length > 15 || ".,!?:;".includes(c[c.length - 1].slice(-1)))) g.push([w]); else c.push(w);
  }
  const said = g.filter(x => x.length).map(x => x.join(" ")), total = said.reduce((a, x) => a + x.length + 1, 0) || 1;
  let at = n.start;
  for (const x of said) { at += (n.end - n.start) * (x.length + 1) / total; if (t < at) return x; }
  return said[said.length - 1] || "";
}
function edCapTexts() { return [...ed.st.captions.map(c => c.text), ...ed.st.narration.map(n => n.text), ...ed.st.overlays.map(o => o.text)]; }
function edReplaceWord(text, heard, name) {
  const re = new RegExp(`(?<![\\w'-])${heard.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![\\w'-])`, "gi");
  return text.replace(re, name);
}
async function edFixNames() {
  let sug = []; try { sug = await api(`/v1/clips/${ed.st.id}/captions/names`, { method: "POST", body: { texts: edCapTexts() } }); } catch (e) { toast(e.message); }
  const pick = ed.sel?.kind === "cap" ? ed.st.captions[ed.sel.i].text : ed.sel?.kind === "nar" ? ed.st.narration[ed.sel.i].text : "";
  const first = sug[0] || {};
  const body = `<div class="small muted">Replaces a word everywhere it appears: dialogue and narration captions and on-screen text. Whole words only.</div>
    ${sug.length ? `<div class="small" style="margin-top:10px"><b>Looks misheard</b> (from your Voice Intelligence dictionary)</div>
      <div class="lsstyles" style="margin-top:4px">${sug.map((x, k) => `<button class="ghost small" style="justify-content:flex-start" data-k="${k}" onclick="$('#fxfind').value=this.dataset.h;$('#fxrep').value=this.dataset.n;edFixPreview()" data-h="${esc(x.heard)}" data-n="${esc(x.name)}">“${esc(x.heard)}” → <b>${esc(x.name)}</b> <span class="faint">· ${x.count}×</span></button>`).join("")}</div>` : ""}
    <div class="edrow" style="margin-top:10px"><label>Find</label><input id="fxfind" value="${esc(first.heard || (pick.split(/\s+/).find(w => /^[A-Z]/.test(w)) || "").replace(/[^\w'-]/g, ""))}" oninput="edFixPreview()" aria-label="Word to find"></div>
    <div class="edrow"><label>Replace with</label><input id="fxrep" value="${esc(first.name || "")}" oninput="edFixPreview()" aria-label="Replace with"></div>
    <div id="fxprev" class="small" style="margin-top:8px;max-height:30vh;overflow:auto"></div>`;
  const go = askBox({ title: "Fix a name everywhere", body, ok: "Replace all" });
  setTimeout(edFixPreview, 0);
  if (!await go) return;
  const heard = ed.fx?.heard, name = ed.fx?.name; if (!heard || !name || !ed.fx.n) return;
  for (const c of ed.st.captions) c.text = edReplaceWord(c.text, heard, name);
  for (const n of ed.st.narration) n.text = edReplaceWord(n.text, heard, name);
  for (const o of ed.st.overlays) { const t = edReplaceWord(o.text, heard, name); if (t !== o.text) o.text = t; }
  edDraw(); edInspector(); edDrawText(edNow()); edCommit(`Fix “${heard}” → “${name}”`);
  toast(`Replaced in ${ed.fx.n} place${ed.fx.n > 1 ? "s" : ""}`);
}
function edFixPreview() {
  const heard = ($("#fxfind")?.value || "").trim(), name = ($("#fxrep")?.value || "").trim(), el = $("#fxprev"); if (!el) return;
  ed.fx = { heard, name, n: 0 };
  if (!heard || !name) { el.innerHTML = `<span class="faint">Type the word and its right spelling.</span>`; return; }
  const rows = [];
  const look = (kind, list, get) => list.forEach(x => { const a = get(x), b = edReplaceWord(a, heard, name); if (a !== b) rows.push(`<div style="margin-top:4px"><span class="badge">${kind}</span> <s class="faint">${esc(a)}</s><br>${esc(b)}</div>`); });
  look("Dialogue", ed.st.captions, c => c.text); look("Narration", ed.st.narration, n => n.text); look("Text", ed.st.overlays, o => o.text);
  ed.fx.n = rows.length;
  el.innerHTML = rows.length ? `<b>${rows.length} change${rows.length > 1 ? "s" : ""}</b>${rows.join("")}` : `<span class="faint">“${esc(heard)}” isn't in any caption or text.</span>`;
}
function edRetranscribe(i, btn) { return edBlocking("Listening again for speech…", () => edRetranscribeNow(i, btn)); }
async function edRetranscribeNow(i, btn) {
  if (ed.dirtyCuts) return toast("Wait for the preview to update, so the captions line up with the new cut");
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Listening again…`;
  try {
    const lines = await api(`/v1/clips/${ed.st.id}/captions/retranscribe`, { method: "POST", body: { part: i } });
    const [a, b] = edSegOut()[i];
    const keep = ed.st.captions.filter(c => (c.start + c.end) / 2 < a || (c.start + c.end) / 2 > b);
    ed.st.captions = [...keep, ...lines.map(l => ({ ...l, _k: ++ed.k }))].sort((x, y) => x.start - y.start);
    ed.sel = { kind: "seg", i }; edDraw(); edInspector(); edDrawText(edNow()); edCommit(`Re-transcribe part ${i + 1}`);
    toast(lines.length ? `${lines.length} caption${lines.length > 1 ? "s" : ""} for part ${i + 1}` : `No speech heard in part ${i + 1}`);
  } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Re-transcribe"; }
}
// ---------- voice-over track (M4): every change is re-mixed on the server; unchanged lines reuse their audio
const ED_MOODS = ["neutral", "calm", "warm", "reflective", "sad", "tense", "mysterious", "excited", "epic", "angry", "playful", "urgent"];
function edVoiceLines() { return (ed.st.voice?.lines || []).map(l => ({ text: l.text, caption: l.caption, kind: l.kind, start: l.dropped ? null : l.start, mood: l.mood, take: l.take })); }
function edVoiceApply(lines, name) { return edBlocking("Updating the voice-over…", () => edVoiceApplyNow(lines, name)); }
async function edVoiceApplyNow(lines, name) {
  if (ed.voBusy) return toast("Still working on the last voice-over change");
  const prev = edVoiceLines(); ed.voBusy = true;
  edSaveUI(`<span class="spin"></span> Updating the voice-over…`, "muted");
  try {
    await edSave(); // your other edits first, so versions stay in step
    const r = await api(`/v1/clips/${ed.st.id}/voiceover/edit`, { method: "POST", body: { lines, voice: ed.st.voice?.voice } });
    ed.st.voice = r.voice; ed.st.narration = r.narration;
    const snap = edSnap(); ed.saved = snap; ed.base = snap; if (ed.rendered) ed.rendered = null;
    if (name) { ed.undo.push({ name, voice: prev }); ed.redo = []; if (ed.undo.length > 100) ed.undo.shift(); }
    ed.audioKey = null; ed.voReport = null; setTimeout(edVoReport, 8000);
    if (!edSelValid(ed.sel)) ed.sel = null;
    edFlags(); edDraw(); edInspector(); edDrawText(edNow()); edHistUI();
    edSaveUI(`${ic("check")} Saved · the preview updates with the new voice-over`, "muted");
  } catch (e) { toast(e.message); edSaveUI(`<span class="err">${esc(e.message)}</span>`); edDraw(); }
  finally { ed.voBusy = false; }
}
function edDragVo(ev, k) {
  if (!edIsSel("vo", k)) edSelect("vo", k);
  const l = ed.st.voice.lines[k], s0 = l.start, len = l.end - l.start, total = edTotal(); let moved = false;
  edDrag(ev, (d, e) => {
    let a = Math.max(0, Math.min(total - len, s0 + d)); a = Math.max(0, Math.min(total - len, a + edSnapShift([a, a + len], e, { vo: k })));
    l.start = +a.toFixed(2); l.end = +(a + len).toFixed(2); moved = Math.abs(a - s0) > 0.02; edReq();
  }, () => {
    if (!moved) return;
    const ls = edVoiceLines(), to = l.start; ls[k].start = to; l.start = s0; l.end = s0 + len; // shown again from the server's answer
    const zone = edQuietSpans().some(([a, b]) => to < b && to + len > a);
    (zone ? askBox({ title: "Narrate over a clear moment?", body: "You marked this moment to keep clear of narration. Move the line here anyway?", ok: "Move it here" }) : Promise.resolve(true))
      .then(ok => ok ? edVoiceApply(ls, `Move voice line ${k + 1}`) : edDraw());
  });
}
function edVoRetake() { const k = ed.sel?.i, ls = edVoiceLines(); ls[k].take = (ls[k].take || 0) + 1; edVoiceApply(ls, `New take of line ${k + 1}`); }
function edVoMood(k, mood) { const ls = edVoiceLines(); ls[k].mood = mood; edVoiceApply(ls, `Mood of line ${k + 1}`); }
function edVoText(k) {
  const t = ($("#edvotext")?.value || "").trim(); if (!t) return;
  const ls = edVoiceLines(); if (ls[k].text === t) return; ls[k].text = t; ls[k].caption = ""; edVoiceApply(ls, `Rewrite line ${k + 1}`);
}
function edVoPlace(k) {
  // A line that didn't fit goes at the playhead; every line keeps its spot from then on
  const ls = edVoiceLines(); ls[k].start = +edNow().toFixed(2); edVoiceApply(ls, `Place line ${k + 1}`);
}
function edVoListen() {
  const l = ed.st.voice?.lines[ed.sel?.i]; if (!l || l.start == null) return;
  edJump(l.start); if (!ed.rendered) toast("The preview updates with the voice-over changes in a moment"); setTimeout(() => $("#edvid")?.play(), 120);
}
async function edVoReport() {
  if (!ed?.st.voice || ed.voReport) return;
  try {
    const r = await api(`/v1/clips/${ed.st.id}/voiceover/report`); ed.voReport = r; ed.voBad = new Set();
    for (const ln of r.lines || []) if ((ln.names || []).some(n => n.status && n.status !== "ok") || ln.missing) ed.voBad.add(ln.index);
    for (const f of [...(r.estimates || []), ...(r.measured?.flags || [])]) if (Number.isInteger(f.line)) { const li = (r.lines || [])[f.line]; if (li) ed.voBad.add(li.index); }
    edDraw(); if (ed.sel?.kind === "vo") edInspector();
  } catch { ed.voReport = { lines: [] }; }
}
function edVoIssues(k) {
  const r = ed.voReport; if (!r) return "";
  const li = (r.lines || []).findIndex(x => x.index === k); const ln = (r.lines || [])[li]; if (!ln) return "";
  const out = (ln.names || []).filter(n => n.status !== "ok").map(n => `“${esc(n.term)}” may not sound right (heard “${esc(n.heard || "?")}”)`);
  for (const f of [...(r.estimates || []), ...(r.measured?.flags || [])]) if (f.line === li) out.push(esc(f.message));
  return out.length ? `<div class="small" style="color:var(--accent2);margin-top:6px">${out.map(x => `<div>${ic("alert")} ${x}</div>`).join("")}</div>` : `<div class="small" style="color:var(--good);margin-top:6px">${ic("check")} No problems found in the quality check</div>`;
}
// ---------- Script Studio (M5): narration-free moments, coverage, pacing and line rewrites
function edQuietOut(z) {
  const a = edSrcToOut(z.src_a), b = edSrcToOut(z.src_b);
  return a == null || b == null || b <= a ? null : [a, b];
}
function edQuietSpans() { return ed.st.quiet.map(edQuietOut).filter(Boolean); }
function edQuietHtml(pps) {
  return ed.st.quiet.map((z, i) => { const r = edQuietOut(z); return r ? `<i class="edqz ${edIsSel("qz", i) ? "on" : ""}" data-qz="${i}" style="transform:translateX(${r[0] * pps}px);width:${(r[1] - r[0]) * pps}px" title="No narration here (click to select)"></i>` : ""; }).join("");
}
function edAddQuiet(at, b) {
  const t = at ?? edNow(), [o0, o1] = b != null ? [t, b] : ed.loop || [Math.max(0, t - 1), Math.min(edTotal(), t + 1)];
  const a = edPreToSrc(edPre(o0)), z = edPreToSrc(edPre(o1));
  if (a == null || z == null || z - a < 0.2) return toast("Pick a moment inside one part of the Short");
  ed.st.quiet.push({ src_a: +a.toFixed(2), src_b: +z.toFixed(2) }); ed.sel = { kind: "qz", i: ed.st.quiet.length - 1 };
  edDraw(); edInspector(); edCommit("Keep narration clear");
}
function edKeyHit() {
  const sp = ed.st.speed.find(p => /slow/.test(p.type || "")) || ed.st.speed[0];
  if (sp) return edOut(sp.start_s);
  const d = ed.audio?.music?.dip; return d ? d[0] + 0.5 : null;
}
function edSuggestQuiet() {
  const out = [], kh = edKeyHit();
  if (kh != null) out.push(["The key hit", kh - 0.5, kh + 0.7]);
  for (const c of ed.st.captions) out.push([`${c.speaker || "Dialogue"} at ${edTC(c.start)}`, c.start - 0.15, c.end + 0.15]);
  const have = edQuietSpans();
  return out.filter(([, a, b]) => !have.some(([x, y]) => a < y && b > x));
}
function edAddSuggested(all, k) {
  const sug = edSuggestQuiet(); for (const [, a, b] of all ? sug : [sug[k]]) edAddQuiet(Math.max(0, a), Math.min(edTotal(), b));
}
function edVoPlaced() { return (ed.st.voice?.lines || []).map((l, k) => ({ ...l, k })).filter(l => !l.dropped && l.start != null).sort((a, b) => a.start - b.start); }
function edPacing() {
  // Per line: speed, overlap with dialogue, next line, narration-free moments and the key hit
  const lines = edVoPlaced(), dlg = ed.st.captions.map(c => [c.start, c.end]), zones = edQuietSpans(), kh = edKeyHit(), out = {};
  const ov = (a, b, list) => list.reduce((n, [x, y]) => n + Math.max(0, Math.min(b, y) - Math.max(a, x)), 0);
  lines.forEach((l, j) => {
    const msgs = [], dur = l.end - l.start, wps = l.text.split(/\s+/).filter(Boolean).length / Math.max(0.1, dur), next = lines[j + 1];
    if (wps > 3.3) msgs.push(`Fast: ${wps.toFixed(1)} words a second (over 3.3 is hard to follow)`);
    const d = ov(l.start, l.end, dlg); if (d > 0.3) msgs.push(`Talks over dialogue for ${d.toFixed(1)} s`);
    if (next && next.start < l.end - 0.05) msgs.push(`Runs ${(l.end - next.start).toFixed(1)} s into the next line`);
    else if (next && next.start - l.end < 0.25) msgs.push("No breathing room before the next line");
    const z = ov(l.start, l.end, zones); if (z > 0.1) msgs.push(`In a narration-free moment for ${z.toFixed(1)} s`);
    if (kh != null && l.start < kh + 0.5 && l.end > kh - 0.5) msgs.push("Lands on the key hit: let it breathe");
    if (l.end > edTotal() + 0.05) msgs.push("Runs past the end of the Short");
    if (msgs.length) out[l.k] = msgs;
  });
  return out;
}
function edCoverage() {
  const T = edTotal(), step = 0.1, nar = edVoPlaced().map(l => [l.start, l.end]), dlg = ed.st.captions.map(c => [c.start, c.end]);
  let n = 0, d = 0, both = 0, cnt = 0;
  const inn = (t, list) => list.some(([a, b]) => t >= a && t < b);
  for (let t = 0; t < T; t += step) { const x = inn(t, nar), y = inn(t, dlg); cnt++; if (x && y) both++; else if (x) n++; else if (y) d++; }
  const p = v => Math.round(v / Math.max(1, cnt) * 100);
  return { nar: p(n), dlg: p(d), both: p(both), rest: Math.max(0, 100 - p(n) - p(d) - p(both)) };
}
function edScriptBox() {
  const s = ed.st, cv = edCoverage(), pace = edPacing(), sug = edSuggestQuiet(), probs = Object.entries(pace);
  const bar = `<div class="edcov" role="img" aria-label="Narration ${cv.nar}%, dialogue ${cv.dlg}%, both ${cv.both}%, music or game only ${cv.rest}%">
    <i style="width:${cv.nar}%;background:#c98a3a" title="Narration"></i><i style="width:${cv.both}%;background:var(--bad)" title="Narration over dialogue"></i><i style="width:${cv.dlg}%;background:#2f6f91" title="Dialogue"></i><i style="width:${cv.rest}%" title="Game or music only"></i></div>
    <div class="small muted">Narration ${cv.nar + cv.both}% · dialogue ${cv.dlg + cv.both}%${cv.both ? ` · <span style="color:var(--bad)">over dialogue ${cv.both}%</span>` : ""} · game or music only ${cv.rest}%</div>`;
  return `<div class="sect"><h2>Script</h2>${s.voice ? bar : `<div class="small muted">No voice-over on this Short yet.</div>`}
    ${s.voice ? (probs.length ? `<div class="small" style="margin-top:6px"><b>${probs.length} line${probs.length > 1 ? "s" : ""} to check</b>${probs.map(([k, m]) => `<div><a href="#" onclick="edSelect('vo',${k});edJump(ed.st.voice.lines[${k}].start);return false">Line ${+k + 1}</a>: ${m.map(esc).join("; ")}</div>`).join("")}</div>`
      : `<div class="small" style="color:var(--good);margin-top:6px">${ic("check")} Pacing looks fine</div>`) : ""}
    <div class="small" style="margin-top:10px"><b>Narration-free moments</b> ${s.quiet.length ? `· ${s.quiet.length} marked (hatched on the ruler)` : ""}</div>
    <div class="row" style="margin-top:4px"><button onclick="edAddQuiet()" title="Around the playhead, or the looped stretch">Keep clear here</button>${sug.length ? `<button onclick="edAddSuggested(true)">Add ${sug.length} suggested</button>` : ""}</div>
    ${sug.length ? `<div class="small faint" style="margin-top:4px">Suggested: ${sug.slice(0, 4).map(([w], k) => `<a href="#" onclick="edAddSuggested(false,${k});return false">${esc(w)}</a>`).join(", ")}${sug.length > 4 ? "…" : ""}</div>` : ""}
    <div class="small faint">New voice-over scripts and lines that don't have a fixed spot stay out of these moments.</div></div>`;
}
async function edVoRewrite(k, btn) {
  const lines = edVoPlaced(), j = lines.findIndex(l => l.k === k), l = ed.st.voice.lines[k];
  const until = lines[j + 1]?.start ?? edTotal(), from = l.dropped || l.start == null ? edNow() : l.start;
  const maxw = Math.max(4, Math.floor((until - from - 0.3) * 2.6));
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Writing…`;
  try {
    const r = await api(`/v1/clips/${ed.st.id}/voiceover/lines/${k}/rewrite`, { method: "POST", body: { max_words: maxw, hint: $("#edvohint")?.value || "" } });
    ed.voAlt = { k, options: r.options }; edInspector();
  } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Rewrite…"; }
}
function edVoPick(k, i) { const t = ed.voAlt?.options[i]; if (!t) return; ed.voAlt = null; const ls = edVoiceLines(); ls[k].text = t; ls[k].caption = ""; edVoiceApply(ls, `Rewrite line ${k + 1}`); }
// ---------- AI suggestions (M6): rules of thumb, each previewed, explained and one undo step
function edSuggestions() {
  const s = ed.st, out = [], so = edSegOut(), au = ed.audio, total = edTotal();
  const talk = [...s.captions.map(c => [c.start, c.end]), ...edVoPlaced().map(l => [l.start, l.end])];
  // Dead air: a quiet stretch with no dialogue or narration, inside one part at normal speed
  if (au?.parts && !ed.dirtyCuts) {
    au.parts.forEach((env, i) => {
      if (edPartFactor(i) !== 1) return;
      const f = au.frame_s, [o0] = so[i]; let run = null;
      const flush = (a, b) => {
        const x = a + 0.3, y = b - 0.3;
        if (y - x >= 1.0 && !talk.some(([p, q]) => p < b && q > a)) out.push({ id: `dead${i}-${a.toFixed(1)}`, kind: "edit", range: [a, b],
          title: `Cut ${(y - x).toFixed(1)} s of dead air in part ${i + 1}`, why: `The game is quiet from ${edTC(a)} to ${edTC(b)} and nobody speaks.`, uses: "game audio levels, captions, voice-over",
          apply: () => edCutOut(i, x, y) });
      };
      env.forEach((v, k) => { const t = o0 + k * f; if (v < 0.12) run ??= t; else { if (run != null && t - run >= 1.6) flush(run, t); run = null; } });
      if (run != null && so[i][1] - run >= 1.6) flush(run, so[i][1]);
    });
  }
  // Hook: the key hit should come early in a Short
  const kh = edKeyHit();
  if (kh != null && kh > 6 && !ed.dirtyCuts && (so[0][1] - so[0][0]) > 2.5) {
    const cut = Math.min(kh - 3, so[0][1] - so[0][0] - 1.5);
    if (cut >= 1) out.push({ id: "hook", kind: "edit", range: [so[0][0], so[0][0] + cut], title: `Start ${cut.toFixed(1)} s later so the key hit comes sooner`,
      why: `The key hit is at ${edTC(kh)}; viewers decide in the first 2–3 s.`, uses: "speed pieces / music drop as the key hit",
      apply: () => { s.segments[0][0] = +(s.segments[0][0] + cut / (edPartFactor(0) || 1)).toFixed(3); ed.dirtyCuts = true; } });
  }
  // Cuts on the beat: part ends within 150 ms of a beat
  const beats = au?.music?.beats || [];
  if (beats.length && !ed.dirtyCuts) {
    const moves = [];
    so.slice(0, -1).forEach(([, b], i) => {
      if (edPartFactor(i) !== 1) return;
      const near = beats.reduce((m, x) => Math.abs(x - b) < Math.abs(m - b) ? x : m, beats[0]), d = near - b;
      if (Math.abs(d) > 0.03 && Math.abs(d) <= 0.15) moves.push([i, d]);
    });
    if (moves.length) out.push({ id: "beat", kind: "edit", range: null, title: `Line up ${moves.length} cut${moves.length > 1 ? "s" : ""} with the beat`,
      why: `${moves.map(([i, d]) => `part ${i + 1} ends ${Math.abs(d * 1000).toFixed(0)} ms ${d > 0 ? "before" : "after"} a beat`).join("; ")}.`, uses: "music beats",
      apply: () => { for (const [i, d] of moves) s.segments[i][1] = +(s.segments[i][1] + d).toFixed(3); ed.dirtyCuts = true; } });
  }
  // Audio: music over a dialogue-heavy Short
  const dlg = s.captions.reduce((n, c) => n + (c.end - c.start), 0) / Math.max(1, total);
  if (au?.music && dlg > 0.25 && (s.mix.music_db || 0) > -3) out.push({ id: "musicdlg", kind: "audio", range: null, title: "Turn the music down 3 dB under all this dialogue",
    why: `Characters speak for ${Math.round(dlg * 100)}% of the Short; the music ducks, but quieter music keeps words clear.`, uses: "captions, mixer",
    apply: () => { s.mix = { ...s.mix, music_db: (s.mix.music_db || 0) - 3 }; } });
  // Narration over dialogue
  const pace = s.voice ? edPacing() : {};
  for (const [k, msgs] of Object.entries(pace)) {
    if (!msgs.some(m => /over dialogue/.test(m))) continue;
    const l = s.voice.lines[k], hit = s.captions.filter(c => c.start < l.end && c.end > l.start), after = Math.max(...hit.map(c => c.end)) + 0.2;
    if (after + (l.end - l.start) <= total) out.push({ id: `vo${k}`, kind: "audio", range: [l.start, l.end], title: `Move voice line ${+k + 1} after the dialogue`,
      why: `It talks over a character: “${hit[0]?.text.slice(0, 50) || ""}”.`, uses: "captions, voice-over timing", server: true,
      apply: () => { const ls = edVoiceLines(); ls[k].start = +after.toFixed(2); return edVoiceApply(ls, `AI: move voice line ${+k + 1}`); } });
  }
  return out.filter(x => !(ed.aiSkip || new Set()).has(x.id));
}
function edCutOut(i, a, b) {
  // Removes [a, b] (Short time) from inside part i: the part becomes two
  const s = ed.st, [p0, p1] = s.segments[i], so = edSegOut()[i];
  const x = +(p0 + (a - so[0])).toFixed(3), y = +(p0 + (b - so[0])).toFixed(3);
  s.segments.splice(i, 1, [p0, x], [y, p1]); s.seg_audio.splice(i, 1, edAudioOf(i), edAudioOf(i)); ed.dirtyCuts = true;
}
function edAiShow(id) {
  const x = edSuggestions().find(y => y.id === id); if (!x) return;
  ed.aiPrev = x.range; if (x.range) edJump(x.range[0]); edDraw();
}
async function edAiApply(id) {
  const x = edSuggestions().find(y => y.id === id); if (!x) return;
  ed.aiPrev = null;
  if (x.server) { await x.apply(); return; }
  edCommit(); x.apply(); edDraw(); edInspector(); edDrawText(edNow()); edCommit(`AI: ${x.title}`); edFlags(); edNote();
  toast(`Applied: ${x.title} (Ctrl+Z to undo)`);
}
function edAiSkip(id) { (ed.aiSkip ??= new Set()).add(id); ed.aiPrev = null; edDraw(); edInspector(); }
function edAiBox() {
  const list = edSuggestions();
  return `${edAskBox()}<div class="sect"><h2>Suggestions</h2>${ed.dirtyCuts ? `<div class="small muted">Suggestions for the new cut come once the preview updates.</div>` : ""}
    ${list.length ? list.map(x => `<div class="edai"><b>${esc(x.title)}</b><div class="small muted">${esc(x.why)}</div><div class="small faint">Used: ${esc(x.uses)}</div>
      <div class="row" style="margin-top:4px">${x.range ? `<button class="small" onclick="edAiShow('${x.id}')">Show</button>` : ""}<button class="small primary" onclick="edAiApply('${x.id}')">Apply</button><button class="small ghost" onclick="edAiSkip('${x.id}')">Skip</button></div></div>`).join("")
      : `<div class="small" style="color:var(--good)">${ic("check")} Nothing to suggest right now</div>`}
    <div class="small faint" style="margin-top:6px">Rules of thumb, not predictions of views. Each one is a single undo step.</div>
    <div class="sect" style="margin-top:8px;padding-top:8px"><h2>Title & description</h2>${ed.copy ? edCopyBox() : `<div class="row"><button onclick="edCopyPropose(this)">Write from this cut</button><span class="small faint grow">Uses the dialogue as it is now. Nothing changes until you apply it.</span></div>`}</div></div>`;
}
async function edCopyPropose(btn) {
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Writing…`;
  try { ed.copy = await api(`/v1/clips/${ed.st.id}/copy/propose`, { method: "POST" }); edInspector(); }
  catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Write from this cut"; }
}
function edCopyBox() {
  const c = ed.copy, row = (k, l) => `<div class="small" style="margin-top:6px"><b>${l}</b><div class="faint"><s>${esc(c.current[k] || "(empty)")}</s></div><div>${esc(c.proposed[k] || "")}</div></div>`;
  return `${row("youtube_title", "Title")}${row("description", "Description")}${row("hashtags", "Hashtags")}
    <div class="row" style="margin-top:6px"><button class="primary small" onclick="edCopyApply()">Use the new copy</button><button class="small ghost" onclick="ed.copy=null;edInspector()">Keep mine</button></div>`;
}
async function edCopyApply() {
  try { await api(`/v1/clips/${ed.st.id}/copy`, { method: "PUT", body: ed.copy.proposed }); toast("New title and description saved"); ed.copy = null; edInspector(); }
  catch (e) { toast(e.message); }
}
// ---------- mixer and music (M4)
function edMix(k, v, typing) { ed.st.mix = { ...ed.st.mix, [k]: +v }; ed.pending = { game_db: "Game volume", music_db: "Music volume", voice_db: "Voice volume", music_shift_s: "Move the song" }[k]; edFlags(); if (!typing) edInspector(); }
function edMatchBeats() {
  // Move each cut (at most half a beat) onto the song's beat grid; later cuts follow
  const m = ed.audio?.music, beats = m?.beats || [], s = ed.st;
  if (!beats.length || !m.bpm) return toast("This song's beats aren't known");
  edCommit();
  const so = edSegOut(), half = 30 / m.bpm; let shift = 0, moved = 0;
  for (let i = 0; i < so.length - 1; i++) {
    if (edPartFactor(i) !== 1) continue;
    const b = so[i][1] + shift, near = beats.reduce((a, x) => Math.abs(x - b) < Math.abs(a - b) ? x : a, beats[0]), d = near - b;
    if (Math.abs(d) < 0.02 || Math.abs(d) > half || s.segments[i][1] + d - s.segments[i][0] < 1) continue;
    s.segments[i][1] = +(s.segments[i][1] + d).toFixed(3); shift += d; moved++;
  }
  if (!moved) return toast("Every cut is already on the beat");
  ed.dirtyCuts = true; edDraw(); edInspector(); edDrawText(edNow()); edCommit("Match cuts to the beat"); edFlags(); edNote();
  toast(`${moved} cut${moved > 1 ? "s" : ""} moved onto the beat (Ctrl+Z to undo)`);
}
function edShiftSong(beats) {
  const bpm = ed.audio?.music?.bpm; if (!bpm) return toast("This song's tempo isn't known");
  edMix("music_shift_s", +((ed.st.mix.music_shift_s || 0) + beats * 60 / bpm).toFixed(3));
}
// Recommended songs: real, licence-checked tracks; nothing is downloaded or applied.
function edSongsLoad(force) {
  if (ed.recs && !force) return;
  ed.recs = { loading: true };
  api(`/v1/clips/${ed.st.id}/songs?safe_only=${ed.safeOnly !== false}`)
    .then(r => { ed.recs = r; edInspector(); })
    .catch(e => { ed.recs = { error: e.message }; edInspector(); });
}
function edSongsHtml() {
  if (!ed.st) return "";
  edSongsLoad(false);
  const r = ed.recs || {};
  const head = `<h2>Recommended songs</h2>
    <label class="small" style="display:flex;gap:6px;align-items:center"><input type="checkbox" ${ed.safeOnly !== false ? "checked" : ""} onchange="ed.safeOnly=this.checked;edSongsLoad(true)"> Only songs safe from copyright claims</label>`;
  if (r.loading) return `<div class="sect">${head}<div class="edempty"><span class="spin"></span> Matching songs…</div></div>`;
  if (r.error) return `<div class="sect">${head}<div class="edempty err">${esc(r.error)}</div></div>`;
  const rows = (r.songs || []).map((s, i) => `<div class="edsong">
      <div class="row" style="gap:8px"><b class="grow">${esc(s.artists)} - ${esc(s.title)}</b><span class="pill">Match ${s.score}/100</span></div>
      <div class="small muted">${esc(s.genre)}${s.bpm ? ` · ${s.bpm} BPM` : ""}${s.length_s ? ` · ${Math.floor(s.length_s / 60)}:${String(s.length_s % 60).padStart(2, "0")}` : ""} · ${esc(s.source)}</div>
      <div class="small">${esc(s.why)}</div>
      <div class="small faint">${esc(s.part)}</div>
      <div class="small ${s.licence === "commercial" || s.licence === "unknown" ? "err" : "muted"}" title="${esc(s.licence_note)}">${esc(s.licence_label)}${s.licence === "safe_with_credit" ? ": paste the credit in the description" : ""}</div>
      <div class="row" style="gap:4px;margin-top:4px;flex-wrap:wrap">
 ${s.in_library ? edPlayer(s.path) : `<a class="btn" href="${esc(s.url)}" target="_blank" rel="noopener" title="Opens the song's page, which has a player">▶ Listen online</a>`}
        ${s.in_library ? `<button onclick="edUseSong(${jq(s.path)}, ${i})">Use this song</button>` : (s.source === "NCS" ? `<button onclick="edDownloadSong(${jq(s.id)}, ${i})" title="Saves it to your phonk music folder">Download</button>` : "") + `<a class="btn" href="${esc(s.url)}" target="_blank" rel="noopener" title="Download it by hand from the source page">Get it</a>`}
        ${s.in_library || s.source === "NCS" ? `<label class="small" style="display:flex;gap:4px;align-items:center" title="Moves each cut by at most half a beat onto this song's beat"><input type="checkbox" id="edsb${i}"> ${s.in_library ? "Match cuts to the beat" : "Add it and match cuts to the beat after download"}</label>` : ""}
        <button onclick="edCopyText(${jq(s.artists + " - " + s.title)})">Copy name</button>
        ${s.credit ? `<button onclick="edCopyText(${jq(s.credit)})">Copy credit</button>` : ""}
        <a class="btn" href="${esc(s.search_url)}" target="_blank" rel="noopener">Search on YouTube</a></div></div>`).join("");
  return `<div class="sect">${head}<div class="small faint" style="margin:4px 0">${esc(r.brief || "")}</div>${rows || '<div class="edempty">No songs match.</div>'}
    <div class="edhint">Songs are never downloaded for you. Put the file in your music folder and it shows up in the song list here. Cuts are not changed until you press "Match cuts to the beat".</div></div>`;
}
const edWantBeats = i => !!document.getElementById("edsb" + i)?.checked;
async function edUseSong(path, i) {
  // Adds the song to the timeline; with the card's box ticked, also snaps the cuts to its beat
  const match = edWantBeats(i);
  edStopSong(); ed.songMenu = false;
  toast("Adding the song…", 1500);
  await edPickSong(path);
  ed.audio = null; ed.audioKey = null; edLoadAudio();
  for (let n = 0; n < 40 && !ed.audio?.music; n++) await new Promise(r => setTimeout(r, 250));
  if (!ed.audio?.music) return toast("SPHURA didn't add the song to this Short. Is the file still in your music folder?", 5000);
  toast("Song added to the timeline", 2500);
  if (match) edMatchBeats();
}
async function edDownloadSong(id, i) {
  const match = edWantBeats(i);
  let path = null;
  await edBlocking("Downloading the song…", async () => {
    path = (await api(`/v1/songs/${id}/download`, { method: "POST" })).path;
    ed.songs = null; ed.recs = null;
    const r = await api("/v1/music"); ed.songs = r.tracks || [];
  });
  if (!path) return;
  edSongsLoad(true);
  if (!match) return toast("Downloaded. Press Use this song to add it to the timeline");
  await edUseSong(path, i);
}
// The songs to choose from, each with a play button, opened under the song in use
function edSongMenu() {
  return `<button class="primary" aria-expanded="${!!ed.songMenu}" onclick="ed.songMenu=!ed.songMenu;edInspector()">${ed.songMenu ? "Close the list" : ed.audio?.music ? "Change song…" : "Choose a song…"}</button>`;
}
function edSongList() {
  if (!ed.songMenu) return "";
  if (!ed.songs) return `<div class="edempty"><span class="spin"></span> Reading your music folder…</div>`;
  const cur = ed.audio?.music?.path;
  return `<div class="edsongs">${ed.songs.map(t => `<div class="row" style="gap:8px">${edPlayer(t.path)}<span class="grow">${esc(t.name)}${t.bpm ? ` <span class="small muted">· ${t.bpm} BPM</span>` : ""}</span>
    ${t.path === cur ? `<span class="pill ok">In this Short</span>` : `<button onclick="edUseSong(${jq(t.path)})">Use</button>`}</div>`).join("") || `<div class="edempty">No songs in your music folders yet.</div>`}</div>`;
}
// Play/stop button; starting one stops any other
const edPlaying = src => !!edPrevAudio && edPrevAudio.dataset.src === src && !edPrevAudio.paused;
function edPlayer(path) {
  const src = `/v1/music/play?path=${encodeURIComponent(path)}`;
  return `<button class="edlisten" aria-label="Play or stop" title="Play / stop" data-src="${src}" onclick="edToggle(this)">${edPlaying(src) ? "■" : "▶"}</button>`;
}
function edStopSong() { edPrevAudio?.pause(); document.querySelectorAll(".edlisten").forEach(b => { b.textContent = "▶"; }); }
function edToggle(btn) {
  const was = edPlaying(btn.dataset.src);
  edStopSong();
  if (was) return;
  const a = edPrevAudio = new Audio(btn.dataset.src);
  a.dataset.src = btn.dataset.src;
  a.onended = edStopSong;
  btn.textContent = "■";
  a.play().catch(async () => {
    btn.textContent = "▶";
    const r = await fetch(btn.dataset.src, { headers: { Range: "bytes=0-1" } }).catch(() => null);
    toast(!r ? "Couldn't reach SPHURA" : r.status === 404 ? "Restart SPHURA to enable previews" : `Couldn't play that song (${r.status})`, 4000);
  });
}
// JSON for an inline onclick: quotes escaped so the attribute stays whole
const jq = v => JSON.stringify(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
let edPrevAudio = null;
function edLibraryHtml() {
  // Every song in the music folders (incl. downloaded ones), ready to apply
  if (!ed.songs) {
    if (!ed.songsLoading) { ed.songsLoading = true; api("/v1/music").then(r => { ed.songs = r.tracks || []; }).catch(() => { ed.songs = []; }).finally(() => { ed.songsLoading = false; if (ed && ed.tab === "audio") edInspector(); }); }
    return `<div class="sect"><h2>My songs</h2><div class="edempty"><span class="spin"></span> Reading your music folder…</div></div>`;
  }
  const cur = ed.audio?.music?.path;
  const fit = Object.fromEntries((ed.recs?.mine || []).map((m, k) => [m.path, { ...m, rank: k }]));
  const list = ed.songs.map((t, i) => ({ t, i, f: fit[t.path] })).sort((a, b) => (a.f?.rank ?? 999) - (b.f?.rank ?? 999));
  const rows = list.map(({ t, i, f }) => `<div class="edsong">
      <div class="row" style="gap:8px"><b class="grow">${esc(t.name)}</b>${f ? `<span class="pill ${f.rank === 0 ? "ok" : ""}">${f.rank === 0 ? "Best match · " : "Match "}${f.score}/100</span>` : ""}${t.path === cur ? `<span class="pill ok">In this Short</span>` : ""}</div>
      ${f ? `<div class="small">${esc(f.why)}</div><div class="small ${f.safe ? "muted" : "err"}">${esc(f.licence_label)}</div>` : ""}
      <div class="small muted">${t.bpm ? `${t.bpm} BPM` : "tempo unknown"}${t.length_s ? ` · ${Math.floor(t.length_s / 60)}:${String(Math.round(t.length_s % 60)).padStart(2, "0")}` : ""}</div>
      <div class="row" style="gap:4px;margin-top:4px;flex-wrap:wrap">
        ${edPlayer(t.path)}<button class="primary" onclick="edUseSong(${jq(t.path)}, 'L${i}')">${t.path === cur ? "Re-apply" : "Use this song"}</button>
        <label class="small" style="display:flex;gap:4px;align-items:center" title="Moves each cut by at most half a beat onto this song's beat"><input type="checkbox" id="edsbL${i}" ${t.bpm ? "" : "disabled"}> Match cuts to the beat</label></div></div>`).join("");
  return `<div class="sect"><h2>My songs</h2>${rows || '<div class="edempty">No songs in your music folders yet.</div>'}
    <div class="edhint">Everything in your music folders, including D:\\stream\\music\\phonk. Tick the box to snap the cuts to the song's beat when you apply it.</div></div>`;
}
function edCopyText(t) { navigator.clipboard.writeText(t).then(() => toast("Copied"), () => toast("Couldn't copy")); }
function edPickSong(choice) { return choice ? edBlocking("Changing the music…", () => edPickSongNow(choice)) : undefined; }
async function edPickSongNow(choice) {
  await edSave();
  edSaveUI(`<span class="spin"></span> Changing the music…`, "muted");
  try {
    await api(`/v1/clips/${ed.st.id}/music`, { method: "PATCH", body: { choice, render: false } });
    for (let n = 0; n < 600; n++) {
      await new Promise(r => setTimeout(r, 1000));
      const w = await api(`/v1/clips/${ed.st.id}/music/work`);
      if (w.error) throw new Error(w.error);
      if (!w.busy) break;
    }
    const st = edDefaults(await api(`/v1/clips/${ed.st.id}/editor`));
    for (const k of ["version", "draft_fresh", "voice", "narration", "captions"]) ed.st[k] = st[k];
    ed.saved = ed.base = edSnap(); ed.rendered = null; ed.audioKey = null; edFlags(); edDraw(); edInspector();
    edSaveUI(`${ic("check")} Music changed · the preview updates in a moment`, "muted");
  } catch (e) { toast(e.message); edSaveUI(`<span class="err">${esc(e.message)}</span>`); }
}
function edDragSpeed(ev, k) {
  edSelect("spd", k);
  const p = ed.st.speed[k], a0 = p.start_s, len = p.end_s - p.start_s, others = ed.st.speed.filter((x, j) => j !== k);
  const lo = Math.max(0, ...others.filter(x => x.end_s <= a0 + 1e-6).map(x => x.end_s));
  const hi = Math.min(edPreTotal(), ...others.filter(x => x.start_s >= p.end_s - 1e-6).map(x => x.start_s));
  ed.pending = "Move speed change";
  edDrag(ev, d => { p.start_s = +Math.min(hi - len, Math.max(lo, a0 + d)).toFixed(3); p.end_s = +(p.start_s + len).toFixed(3); },
    () => { edFlags(); edDraw(); edInspector(); edNote(); });
}

// ---------- Effects on the timeline ----------
// Blocks are the stored effects themselves (clip.effects): what's drawn here is what the preview
// and the export render. Times are on the pre-speed timeline, like speed pieces.
const FX_INFO = {
  punch: "Quick zoom into a hit, then back. Optional camera shake.", push: "Slow zoom in over a stretch. Builds tension.",
  flash: "A white flash for a split second. Marks a hit or a cut.", rgb: "Pulls red and blue apart for a moment: a glitchy impact.",
  glitch: "Digital tearing and noise burst. Good for shocks and deaths.", pixel: "A blocky pixel smear. Hides a cut or adds a hit.",
  ghost: "Leaves a fading trail behind fast movement.", vignette: "Darkens the edges to pull the eye to the middle.",
  letterbox: "Black cinema bars at the top and bottom.", grade: "The colour look of the whole Short. One per Short.",
  sfx: "Plays a sound at that moment: hit, whoosh, riser or boom." };
function edFxGallery() {
  // Every effect as a card with a looping preview and what it does; a click drops it at the playhead
  const spec = ed.st.fx_spec, off = ed.dirtyCuts ? "Wait for the preview to update: effects are re-planned for your new cut" : "";
  const cards = FX_GROUPS.map(([g, name]) => {
    const ts = Object.entries(spec).filter(([, k]) => k.group === g); if (!ts.length) return "";
    return `<div class="fxgrp">${name}</div><div class="fxgrid">${ts.map(([t, k]) => {
      const on = k.shape === "whole" && ed.st.fx.some(b => b.type === t);
      return `<button class="fxcard" ${off ? `title="${esc(off)}" aria-disabled="true"` : ""} onclick="edAddFx('${t}')" aria-label="Add ${esc(k.label)}">
        <div class="fxp fxp-${t}"><i></i></div><b>${esc(k.label)}${on ? " · on" : ""}</b><span>${esc(FX_INFO[t] || "")}</span></button>`;
    }).join("")}</div>`;
  }).join("");
  return `<div class="sect"><h2>Add an effect</h2><div class="edhint" style="margin:0 0 6px">Move the playhead, then click an effect. It lands at the playhead; click it on the timeline to adjust.</div>${cards}</div>`;
}
const FX_GROUPS = [["motion", "Camera"], ["hit", "Impact"], ["look", "Look"], ["sound", "Sound"]];
function edFxSpec(t) { return ed.st.fx_spec[t] || { label: t || "Effect", group: "look", shape: "range", length_s: 1, params: [] }; }
function edFxResizable(b) { return edFxSpec(b.type).shape !== "whole" && b.type !== "sfx"; }
function edFxMinW(b) { return edFxSpec(b.type).shape === "whole" ? 40 : 22; }
function edFxOut(b) { return edFxSpec(b.type).shape === "whole" ? [0, edTotal()] : [edOut(b.start_s), edOut(Math.max(b.end_s, b.start_s))]; }
function edFxNum(v, step) { return step >= 1 ? String(Math.round(v)) : (+v).toFixed(step >= 0.1 ? 1 : 2); }
function edFxSummary(b) {
  return edFxSpec(b.type).params.map(p => {
    const v = b.params[p.key]; if (p.key === "shake") return v ? "shake" : "";
    if (p.choices.length) return p.key === "tint" && v === "none" ? "" : `${v}`;
    return `${p.label.toLowerCase()} ${edFxNum(v, p.step)}`;
  }).filter(Boolean).join(", ");
}
function edFxDefaults(k) { return Object.fromEntries(k.params.map(p => [p.key, p.choices.length ? p.choices[0] : p.default])); }
function edFxMenuBtn(btn) { const r = btn.getBoundingClientRect(); edFxMenu(r.left, r.bottom + 2, null); }
function edFxMenu(x, y, at) {
  const items = [];
  for (const [g, name] of FX_GROUPS) {
    const ts = Object.entries(ed.st.fx_spec).filter(([, k]) => k.group === g);
    if (!ts.length) continue;
    if (items.length) items.push("-");
    for (const [t, k] of ts) items.push({ label: `${name}: ${k.label}`, fn: () => edAddFx(t, at) });
  }
  edMenu(x, y, items);
}
function edAddFx(type, atOut) {
  if (ed.dirtyCuts) return toast("Wait for the preview to update: effects are re-planned for your new cut");
  const k = ed.st.fx_spec[type]; if (!k) return;
  const whole = k.shape === "whole", have = ed.st.fx.findIndex(b => b.type === type);
  if (whole && have >= 0) { edSelect("fx", have); return toast(`${k.label} is already on this Short: change it here`); }
  const tot = edPreTotal(), a = Math.min(Math.max(0, edPre(atOut ?? edNow())), Math.max(0, tot - Math.max(k.length_s, 0.1)));
  const b = { type, start_s: whole ? 0 : +a.toFixed(3), end_s: whole ? 0 : +Math.min(tot, a + k.length_s).toFixed(3), params: edFxDefaults(k), owner: "user", _k: ++ed.k };
  ed.st.fx.push(b); ed.st.fx.sort((x, y) => x.start_s - y.start_s || x.type.localeCompare(y.type));
  edFlags(); edDraw(); edSelect("fx", ed.st.fx.indexOf(b)); edCommit(`Add ${k.label.toLowerCase()}`); edNote();
}
function edFxDuplicate(i) {
  const o = ed.st.fx[i]; if (!o || edFxSpec(o.type).shape === "whole") return toast("There is one colour grade for the whole Short");
  const len = o.end_s - o.start_s, a = Math.min(o.end_s + 0.1, Math.max(0, edPreTotal() - len)), b = { ...o, params: { ...o.params }, start_s: +a.toFixed(3), end_s: +(a + len).toFixed(3), owner: "user", _k: ++ed.k };
  ed.st.fx.push(b); ed.st.fx.sort((x, y) => x.start_s - y.start_s || x.type.localeCompare(y.type));
  edFlags(); edDraw(); edSelect("fx", ed.st.fx.indexOf(b)); edCommit(`Duplicate ${edFxSpec(o.type).label.toLowerCase()}`); edNote();
}
function edFxReset(i) {
  const b = ed.st.fx[i]; if (!b) return;
  b.params = edFxDefaults(edFxSpec(b.type)); ed.pending = `Reset ${edFxSpec(b.type).label.toLowerCase()}`; edFlags(); edDraw(); edInspector(); edCommit(); edNote();
}
function edFxSet(i, key, val, live) {
  const b = ed.st.fx[i]; if (!b) return;
  b.params = { ...b.params, [key]: val }; ed.pending = `Change ${edFxSpec(b.type).label.toLowerCase()}`;
  edFlags(); edNote(); if (!live) { edDraw(); edInspector(); }
}
function edFxTime(i, what, v) {
  const b = ed.st.fx[i]; if (!b || !(v >= 0)) return;
  const k = edFxSpec(b.type), tot = edPreTotal(), len = b.end_s - b.start_s;
  if (what === "start") { const a = Math.min(Math.max(0, edPre(v)), Math.max(0, tot - len)); b.start_s = +a.toFixed(3); b.end_s = +(a + len).toFixed(3); }
  else { const e = Math.min(tot, edPre(edOut(b.start_s) + Math.max(v, 0.05))); b.end_s = +Math.max(b.start_s + 0.04, e).toFixed(3); }
  ed.pending = `Retime ${k.label.toLowerCase()}`; ed.st.fx.sort((x, y) => x.start_s - y.start_s || x.type.localeCompare(y.type));
  ed.sel = { kind: "fx", i: ed.st.fx.indexOf(b) }; edFlags(); edDraw(); edInspector(); edNote();
}
function edDragFx(ev, i, edge) {
  edSelect("fx", i);
  const b = ed.st.fx[i], k = edFxSpec(b.type); if (k.shape === "whole") return;
  const a0 = edOut(b.start_s), e0 = edOut(b.end_s), lenPre = b.end_s - b.start_s, total = edTotal(), tot = edPreTotal(), minOut = 0.05;
  ed.pending = edge ? `Resize ${k.label.toLowerCase()}` : `Move ${k.label.toLowerCase()}`;
  if (edge && !edFxResizable(b)) return;
  edDrag(ev, (d, e) => {
    if (!edge) {
      let a = Math.min(Math.max(0, total - (e0 - a0)), Math.max(0, a0 + d)); a += edSnapShift([a, a + (e0 - a0)], e, { fx: i });
      b.start_s = +Math.min(Math.max(0, edPre(Math.max(0, a))), Math.max(0, tot - lenPre)).toFixed(3); b.end_s = +(b.start_s + lenPre).toFixed(3);
    } else if (edge === "l") {
      let a = Math.min(e0 - minOut, Math.max(0, a0 + d)); a += edSnapShift([a], e, { fx: i }); a = Math.min(e0 - minOut, Math.max(0, a));
      b.start_s = +Math.min(edPre(a), b.end_s - 0.04).toFixed(3);
    } else {
      let z = Math.min(total, Math.max(a0 + minOut, e0 + d)); z += edSnapShift([z], e, { fx: i }); z = Math.min(total, Math.max(a0 + minOut, z));
      b.end_s = +Math.min(tot, Math.max(edPre(z), b.start_s + 0.04)).toFixed(3);
    }
  }, () => { ed.st.fx.sort((x, y) => x.start_s - y.start_s || x.type.localeCompare(y.type)); ed.sel = { kind: "fx", i: ed.st.fx.indexOf(b) }; edFlags(); edDraw(); edInspector(); edNote(); });
}
function edWhy(b) {
  const d = ed.st.direction?.decisions?.[b.ref]; if (!d) return "";
  const no = d.rejected.length ? `<div class="small faint">Left out: ${d.rejected.map(r => esc(r[0] + " (" + r[1] + ")")).join("; ")}</div>` : "";
  return `<div class="small" style="margin-top:8px"><b>Why</b> ${esc(d.why)} <span class="faint">· shot ${d.shot + 1}</span></div>${no}`;
}
function edFxInspector(i) {
  const b = ed.st.fx[i], k = edFxSpec(b.type), [a, e] = edFxOut(b), whole = k.shape === "whole", mine = b.owner === "user";
  const rows = k.params.map(p => {
    const v = b.params[p.key], id = `edfxv-${p.key}`;
    if (p.choices.length) return `<div class="edrow"><label>${esc(p.label)}</label><select aria-label="${esc(p.label)}" onchange="edFxSet(${i},'${p.key}',this.value)">${p.choices.map(c => `<option ${c === v ? "selected" : ""}>${esc(c)}</option>`).join("")}</select></div>`;
    if (p.key === "shake") return `<label class="small" style="display:block;margin:6px 0"><input type="checkbox" ${v ? "checked" : ""} onchange="edFxSet(${i},'shake',this.checked?1:0)"> ${esc(p.label)}</label>`;
    return `<div class="edrow"><label>${esc(p.label)}</label><input type="range" min="${p.lo}" max="${p.hi}" step="${p.step}" value="${v}" aria-label="${esc(p.label)}"
      oninput="edFxSet(${i},'${p.key}',+this.value,true);$('#${id}').textContent=edFxNum(+this.value,${p.step})"><span class="small" id="${id}">${edFxNum(v, p.step)}</span></div>`;
  }).join("");
  const time = whole ? `<div class="small muted">Covers the whole Short.</div>` : `<div class="edrow"><label>Starts</label><input type="number" min="0" step="0.05" style="width:84px" aria-label="Starts at, seconds into the Short" value="${a.toFixed(2)}" onchange="edFxTime(${i},'start',+this.value)"> s
      ${edFxResizable(b) ? `<label style="margin-left:10px">Lasts</label><input type="number" min="0.05" step="0.05" style="width:72px" aria-label="Length in seconds" value="${(e - a).toFixed(2)}" onchange="edFxTime(${i},'len',+this.value)"> s` : ""}</div>`;
  return `<h2>${esc(k.label)} ${mine ? `<span class="badge">yours</span>` : `<span class="badge" title="Planned by SPHURA for this moment">${ic("spark")} AI</span>`}</h2>
    <div class="small muted">${whole ? "On for the whole Short" : `${edTC(a)} to ${edTC(e)} of the Short`}. Part of the Short's render: what you set here is what the preview and the export show.</div>
    ${time}${rows}${edWhy(b)}
    <div class="small faint" style="margin-top:6px">${k.group === "sound" ? "Heard once the preview updates." : "Seen once the preview updates (a few seconds after you stop)."} Drag the block to move it${edFxResizable(b) ? ", drag its edges to resize it" : ""}. Your changes stay when SPHURA re-plans the effects after a cut.</div>
    <div class="row" style="margin-top:10px"><button onclick="edJump(${a})">Go to</button><button onclick="edFxReset(${i})" ${k.params.length ? "" : "disabled"} title="Back to the standard settings">Reset</button><div class="grow"></div><button onclick="edDelete()">${ic("trash")} Delete</button></div>`;
}
function edDragMarker(ev, k) {
  if (!edIsSel("mk", k)) edSelect("mk", k);
  const m = ed.st.markers[k], src0 = m.src_s, out0 = ed.orig ? null : edSrcToOut(src0);
  ed.pending = "Move marker";
  edDrag(ev, (d, e) => {
    if (ed.orig) { m.src_s = +Math.min(ed.st.source_duration, Math.max(0, src0 + d)).toFixed(3); return; }
    let t = Math.min(edTotal(), Math.max(0, out0 + d)); t += edSnapShift([t], e, { mk: k });
    const src = edOutToSrc(t); if (src != null) m.src_s = src;
  }, () => { edDraw(); edInspector(); });
}

// ---------- Context menu, help ----------
function edContext(ev) {
  ev.preventDefault(); if (!ed) return;
  const t = ev.target, inner = $("#edtl .edinner"), at = (ev.clientX - inner.getBoundingClientRect().left) / (ed.orig ? ed.spps : ed.pps) - edScrOff();
  const pick = (kind, i) => { if (!edIsSel(kind, i)) edSelect(kind, i); };
  const fb = t.closest("[data-fx]"), mk = t.closest("[data-mk]"), sp = t.closest("[data-spd]"), sg = t.closest("[data-seg]"), tx = t.closest("[data-txt]") || t.closest("[data-stk]") || t.closest("[data-cap]") || t.closest("[data-nar]") || t.closest("[data-vo]"), im = t.closest("[data-imp]");
  if (tx?.dataset.stk) pick("stk", +tx.dataset.stk); else if (tx?.dataset.vo) pick("vo", +tx.dataset.vo); else if (tx?.dataset.cap) pick("cap", +tx.dataset.cap); else if (tx?.dataset.nar) pick("nar", +tx.dataset.nar);
  else if (fb) pick("fx", +fb.dataset.fx); else if (mk) pick("mk", +mk.dataset.mk); else if (sp) pick("spd", +sp.dataset.spd); else if (sg) pick("seg", +sg.dataset.seg); else if (tx) pick("txt", +tx.dataset.txt); else if (im) pick("imp", +im.dataset.imp);
  else if (t.closest(".edblk.mus")) edSelect("music", 0); else if (!ed.orig) edSelect(null);
  ed.menuXY = [ev.clientX, ev.clientY];
  edMenu(ev.clientX, ev.clientY, edMenuItems(fb || mk || sp || sg || tx || im ? null : at));
}
function edMenuItems(at) {
  // The same actions as the toolbar and keys, for the selection (or the empty spot at time `at`)
  const s = ed.st, items = edSelAll(), x = ed.sel, why = "Wait for the preview to update: speed is re-planned after a cut change";
  if (ed.orig) return [{ label: "Add a marker here", kbd: "B", fn: () => edAddMarker(at) }, { label: "Back to the Short", fn: () => edMode(false) }];
  if (items.length > 1) {
    const segs = items.filter(y => y.kind === "seg");
    return [segs.length ? { label: "Mute or unmute the selected parts", kbd: "M", fn: edMute } : null,
      { label: "Copy", kbd: "Ctrl+C", fn: () => edCopy() }, { label: "Cut", kbd: "Ctrl+X", fn: () => edCopy(true) },
      { label: "Duplicate", kbd: "D", fn: edDuplicate },
      { label: `Delete ${items.length} items`, kbd: "Del", fn: edDelete, off: segs.length >= s.segments.length && "A Short needs at least one part" }].filter(Boolean);
  }
  if (x?.kind === "aud") {
    const i = x.i, mute = s.seg_audio[i]?.mute;
    return [{ label: mute ? "Bring the sound back" : "Delete sound (keeps the video)", kbd: mute ? "M" : "Del", fn: mute ? edMute : edDelete }];
  }
  if (x?.kind === "seg") {
    const i = x.i, mute = s.seg_audio[i]?.mute;
    return [{ label: "Split at the playhead", kbd: "S", fn: edSplit, off: !edSplitOk() && "Move the playhead inside this part first" },
      { label: "Trim start to the playhead", kbd: "Q", fn: () => edTrim(false), off: !edSplitOk() && "Move the playhead inside this part first" },
      { label: "Trim end to the playhead", kbd: "W", fn: () => edTrim(true), off: !edSplitOk() && "Move the playhead inside this part first" },
      { label: "Copy", kbd: "Ctrl+C", fn: () => edCopy() }, { label: "Cut", kbd: "Ctrl+X", fn: () => edCopy(true), off: s.segments.length < 2 && "A Short needs at least one part" },
      { label: "Paste at the playhead", kbd: "Ctrl+V", fn: edPaste, off: !edBoard && "Copy or cut something first" },
      { label: "Duplicate", kbd: "D", fn: edDuplicate },
      { label: mute ? "Unmute" : "Mute", kbd: "M", fn: edMute },
      { label: "Slow motion (0.5×)", fn: () => edPartSpeed(i, 0.5), off: ed.dirtyCuts && why },
      { label: "Normal speed", fn: () => edPartSpeed(i, 1), off: ed.dirtyCuts && why }, "-",
      { label: "Join with the next part", fn: () => edJoin(i), off: !edJoinOk(i) && (i + 1 < s.segments.length ? "The next part doesn't follow on in the recording" : "It's the last part") },
      { label: "Transition into this part…", fn: () => edSelect("xf", i), off: i === 0 && "It's the first part: use the fade in" }, "-",
      { label: "Move earlier", fn: () => edMovePart(i, i - 1), off: i === 0 && "It's already first" },
      { label: "Move later", fn: () => edMovePart(i, i + 1), off: i === s.segments.length - 1 && "It's already last" },
      { label: "Put all parts in recording order", fn: edRecordingOrder, off: edSorted(s.segments) && "They're already in recording order" },
      { label: "Loop this part", fn: () => { ed.loop = null; edLoopToggle(); } }, "-",
      { label: "Delete part", kbd: "Del", fn: edDelete, off: s.segments.length < 2 && "A Short needs at least one part" }];
  }
  if (x?.kind === "txt") return [{ label: "Copy", kbd: "Ctrl+C", fn: () => edCopy() }, { label: "Cut", kbd: "Ctrl+X", fn: () => edCopy(true) }, { label: "Duplicate", kbd: "D", fn: edDuplicate }, { label: "Go to", fn: () => edJump(s.overlays[x.i].start_s) },
    { label: "Loop this text", fn: () => { ed.loop = null; edLoopToggle(); } }, "-", { label: "Delete text", kbd: "Del", fn: edDelete }];
  if (x?.kind === "xf") {
    const t = edXfGet(x.i), n = s.segments.length, edge = x.i === 0 || x.i >= n;
    return [...(edge ? [] : ["dissolve", "black", "white", "zoom", "slide_left", "blur"].map(k => ({ label: edXfLabel({ type: k }), fn: () => edXfApply(x.i, k) }))),
      ...(edge ? [{ label: x.i === 0 ? "Fade in from black" : "Fade out to black", fn: () => edXfApply(x.i, x.i === 0 ? "fade_in" : "fade_out"), off: t && "Already on" }] : []), "-",
      { label: "Apply to all cuts", fn: () => edXfAll(x.i), off: (!t || edge || n < 3) && "Pick a transition for this cut first" },
      { label: "Remove transition", kbd: "Del", fn: () => edXfRemove(x.i), off: !t && "There isn't one" }];
  }
  if (x?.kind === "spd") return [...[0.25, 0.5, 0.75, 1, 1.5, 2].map(f => ({ label: f === 1 ? "Normal speed (1×)" : `Make it ${f}×`, fn: () => edSetFactor(x.i, f) })), "-", { label: "Delete speed change", kbd: "Del", fn: edDelete }];
  if (x?.kind === "stk") return [{ label: "Go to", fn: () => edJump(s.stickers[x.i].start_s) }, { label: "Duplicate", kbd: "D", fn: () => edStkDuplicate(x.i) }, "-", { label: "Delete sticker", kbd: "Del", fn: edDelete }];
  if (x?.kind === "fx") return [{ label: "Go to", fn: () => edJump(edFxOut(s.fx[x.i])[0]) }, { label: "Duplicate", kbd: "D", fn: () => edFxDuplicate(x.i) },
    { label: "Reset its settings", fn: () => edFxReset(x.i) }, { label: "Loop this effect", fn: () => { ed.loop = null; edLoopToggle(); } }, "-", { label: "Delete effect", kbd: "Del", fn: edDelete }];
  if (x?.kind === "snd") return [{ label: "Go to", fn: () => edJump(edSndOut(x.i)[0]) }, { label: "Listen", fn: () => edSndPlay(s.sounds[x.i].kind, s.sounds[x.i].gain_db) }, { label: "Split at the playhead", kbd: "S", fn: edSndSplit },
    { label: s.sounds[x.i].muted ? "Unmute" : "Mute", fn: () => edSndSet(x.i, "muted", !s.sounds[x.i].muted) }, "-", { label: "Delete sound", kbd: "Del", fn: edDelete }];
  if (x?.kind === "mk") return [{ label: "Go to", fn: () => edJump(edSrcToOut(s.markers[x.i].src_s)) }, { label: "Delete marker", kbd: "Del", fn: edDelete }];
  if (x?.kind === "vo") return [{ label: "Listen", fn: edVoListen }, { label: "New take", fn: edVoRetake }, { label: "Go to", fn: () => edJump(s.voice.lines[x.i].start ?? 0) }, "-", { label: "Delete line", kbd: "Del", fn: edDelete }];
  if (x?.kind === "cap") return [{ label: "Edit caption", fn: edCapFocus }, { label: "Fix a name everywhere…", fn: edFixNames }, { label: "Go to", fn: () => edJump(s.captions[x.i].start) }, "-", { label: "Delete caption", kbd: "Del", fn: edDelete }];
  if (x?.kind === "nar") return [{ label: "Edit what the caption shows", fn: edCapFocus }, { label: "Fix a name everywhere…", fn: edFixNames }, { label: "Go to", fn: () => edJump(s.narration[x.i].start) }];
  if (x?.kind === "music") return [{ label: "Change the song…", fn: () => edInspector() }];
  if (x?.kind === "imp") {
    const t = s.tracks?.[x.i]; if (!t) return [];
    return [{ label: "Go to", fn: () => edJump(t.start_s) },
      { label: "Split at the playhead", kbd: "Ctrl+B", fn: () => { if (!edImpSplit(x.i)) toast("Put the playhead inside this audio piece first"); }, off: !edImpSplitOk(x.i) && "Put the playhead inside this audio piece first" }, "-",
      { label: "Delete audio", kbd: "Del", fn: edDelete }];
  }
  if (x?.kind === "qz") return [{ label: "Allow narration here again", kbd: "Del", fn: edDelete }];
  return [{ label: "Paste at the playhead", kbd: "Ctrl+V", fn: () => { if (at != null) edGoto(at); setTimeout(edPaste, 60); }, off: !edBoard && "Copy or cut something first" },
    { label: "Add an effect here…", fn: () => edFxMenu(...(ed.menuXY || [200, 200]), at), off: ed.dirtyCuts && "Wait for the preview to update: effects are re-planned for your new cut" },
    { label: "Add a marker here", kbd: "B", fn: () => edAddMarker(at) }, { label: "Add text here", fn: () => { if (at != null) edGoto(at); setTimeout(edAddText, 60); } },
    { label: "Add a caption here", fn: () => { if (at != null) edGoto(at); setTimeout(edAddCaption, 60); } },
    { label: "Keep narration clear here", fn: () => edAddQuiet(at) },
    { label: ed.loop ? "Stop looping" : "Loop the whole Short", fn: () => { ed.sel = null; edLoopToggle(); } },
    { label: "Fit the Short in view", kbd: "Z", fn: edFitZoom }, { label: ed.snap ? "Turn snapping off" : "Turn snapping on", fn: edSnapToggle }];
}
function edMenu(x, y, items) {
  edMenuClose(false);
  const m = document.createElement("div"); m.id = "edmenu"; m.className = "edmenu"; m.setAttribute("role", "menu"); m.setAttribute("aria-label", "Timeline actions");
  m.innerHTML = items.map((it, k) => it === "-" ? `<hr role="separator">` : `<button role="menuitem" tabindex="-1" data-k="${k}" ${it.off ? `aria-disabled="true" title="${esc(it.off)}"` : ""}>${esc(it.label)}${it.kbd ? `<kbd>${it.kbd}</kbd>` : ""}</button>`).join("");
  document.body.appendChild(m);
  m.style.left = Math.min(x, innerWidth - m.offsetWidth - 8) + "px"; m.style.top = Math.min(y, innerHeight - m.offsetHeight - 8) + "px";
  const btns = [...m.querySelectorAll("button")], focus = k => { btns[(k + btns.length) % btns.length]?.focus(); };
  m.onclick = e => { const b = e.target.closest("button"); if (!b || b.getAttribute("aria-disabled")) return; const it = items[+b.dataset.k]; edMenuClose(); it.fn(); setTimeout(() => edCommit(), 0); };
  m.onkeydown = e => {
    const k = btns.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); focus(k + 1); } else if (e.key === "ArrowUp") { e.preventDefault(); focus(k - 1); }
    else if (e.key === "Home") { e.preventDefault(); focus(0); } else if (e.key === "End") { e.preventDefault(); focus(-1); }
    else if (e.key === "Escape" || e.key === "Tab") { e.preventDefault(); edMenuClose(); }
    e.stopPropagation();
  };
  focus(btns.findIndex(b => !b.getAttribute("aria-disabled")));
}
function edMenuClose(refocus = true) { const m = $("#edmenu"); if (!m) return; m.remove(); if (refocus) $("#edtl")?.focus({ preventScroll: true }); }
function edMenuKey() {
  // Shift+F10 or the Menu key: the menu for the selection, opened next to it
  const x = ed.sel, el = x && $(`#edtl [data-${{ seg: "seg", txt: "txt", stk: "stk", spd: "spd", mk: "mk", fx: "fx", imp: "imp" }[x.kind]}="${x.i}"]`);
  const r = (el || $("#edph") || $("#edtl")).getBoundingClientRect();
  edMenu(r.left + Math.min(40, r.width / 2), r.bottom, edMenuItems(el ? null : edNow()));
}
const ED_HELP = [
  ["Playback", [["Space", "Play / pause"], ["J · K · L", "Play backwards (stepped) · stop · play (again: faster)"], ["← →", "One frame back / forward"],
    ["Shift + ← →", "One second back / forward"], ["Home · End", "Start · end of the Short"]]],
  ["Editing", [["S · Ctrl + B", "Split at the playhead"], ["Del", "Delete the selection"], ["Q · W", "Trim the part's start · end to the playhead"], ["↑ · ↓", "Jump to the previous · next cut"], ["Ctrl + A", "Select all parts"], ["D", "Duplicate the selected part or text"], ["Ctrl + C · X · V", "Copy · cut · paste parts or texts at the playhead"], ["M", "Mute / unmute the selected parts"],
    ["B", "Add a marker at the playhead"], ["I · O", "Mark start · end (full recording)"], ["Ctrl + Z · Ctrl + Shift + Z", "Undo · redo"]]],
  ["Selection", [["Shift + click, drag a box", "Select several parts and texts"], ["Esc", "Clear the selection"], ["Shift + F10, Menu key", "Actions for the selection (or right-click)"]]],
  ["Timeline view", [["+ · − · Z", "Zoom in · out · fit the Short"], ["Ctrl + scroll / pinch", "Zoom around the pointer"], ["Shift + scroll", "Scroll sideways"],
    ["Alt while dragging", "No snapping"], ["?", "This list"]]]];
function edHelp() {
  if ($("#edhelpdlg")) return;
  const d = document.createElement("div"); d.id = "edhelpdlg"; d.className = "edhelpdlg"; d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-label", "Keyboard shortcuts");
  d.innerHTML = `<div class="card"><div class="row"><h2 class="grow" style="margin:0">Keyboard shortcuts</h2><button id="edhelpx" aria-label="Close">${ic("x")}</button></div>
    ${ED_HELP.map(([g, rows]) => `<h3>${g}</h3><table class="small">${rows.map(([k, v]) => `<tr><td><kbd>${esc(k)}</kbd></td><td>${esc(v)}</td></tr>`).join("")}</table>`).join("")}</div>`;
  const close = () => { d.remove(); $("#edtl")?.focus({ preventScroll: true }); };
  d.onclick = e => { if (e.target === d || e.target.closest("#edhelpx")) close(); };
  d.onkeydown = e => { if (e.key === "Escape" || e.key === "?") { e.preventDefault(); close(); } e.stopPropagation(); };
  document.body.appendChild(d); $("#edhelpx").focus();
}

// ---------- Inspector ----------
function edTab(k) { ed.tab = k; edInspector(); $("#edtab-" + k)?.focus(); $("#edinspector").scrollTop = 0; }
function edTabKey(e) {
  const ks = [...document.querySelectorAll("#edtabs [role=tab]")].map(b => b.id.slice(6)), i = ks.indexOf(ed.tab);
  const j = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: ks.length - 1 }[e.key];
  if (j == null) return; e.preventDefault(); edTab(ks[(j + ks.length) % ks.length]);
}
function edInspector() {
  const s = ed.st, el = $("#edinspector"); if (!el) return;
  // A new selection brings the Clip tab forward; other tabs hold whole-Short settings
  const key = JSON.stringify([ed.sel, ed.multi.length, !!ed.orig]);
  if (key !== ed.selKey) { if (ed.sel?.kind === "scr") ed.tab = "screens"; else if (ed.sel || ed.multi.length || ed.orig) ed.tab = "clip"; ed.selKey = key; }
  ed.tab ??= "clip";
  let html = "";
  const items = edSelAll();
  if (items.length > 1) {
    const segs = items.filter(x => x.kind === "seg"), txts = items.filter(x => x.kind === "txt");
    html = `<h2>${[segs.length && `${segs.length} part${segs.length > 1 ? "s" : ""}`, txts.length && `${txts.length} text${txts.length > 1 ? "s" : ""}`].filter(Boolean).join(", ")} selected</h2>
      <div class="small muted">Shift+click adds or removes one; drag a box over empty track space to pick several.</div>
      <div class="row" style="margin-top:10px">${segs.length ? `<button onclick="edMute()">${ic("mute")} Mute / unmute parts<kbd>M</kbd></button>` : ""}
        <button onclick="edDuplicate()">${ic("copy")} Duplicate<kbd>D</kbd></button>
        <button onclick="edDelete()" ${segs.length >= s.segments.length ? "disabled title='A Short needs at least one part'" : ""}>${ic("trash")} Delete<kbd>Del</kbd></button></div>`;
  } else if (ed.sel?.kind === "snd" && s.sounds[ed.sel.i]) {
    html = edSndInspector(ed.sel.i);
  } else if (ed.sel?.kind === "stk" && s.stickers[ed.sel.i]) {
    html = edStkInspector(ed.sel.i);
  } else if (ed.sel?.kind === "txt" && s.overlays[ed.sel.i]) {
    const o = s.overlays[ed.sel.i], i = ed.sel.i;
    html = `<h2>Text · ${(o.end_s - o.start_s).toFixed(1)} s ${o.owner === "user" ? `<span class="badge">yours</span>` : `<span class="badge" title="Written by SPHURA: it's re-planned when you change cuts, until you edit it">${ic("spark")} AI</span>`}</h2>
      <textarea rows="2" style="width:100%" aria-label="Text" oninput="ed.st.overlays[${i}].text=this.value;ed.pending='Edit text';edDraw();edDrawText(edNow())">${esc(o.text)}</textarea>
      <div class="edrow"><label>Style</label><select aria-label="Text style" onchange="ed.st.overlays[${i}].style=this.value;ed.pending='Change text style';edDrawText(edNow())">${Object.entries(ED_STYLES).filter(([k]) => k !== "bar" || s.style === "meme" || s.caption_bar).map(([k, l]) => `<option value="${k}" ${k === o.style ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="edrow"><label>Shows</label><input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Starts at" value="${edTC(o.start_s)}" onchange="edSetTime(${i},'start_s',edParseTC(this.value))"> to <input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Ends at" value="${edTC(o.end_s)}" onchange="edSetTime(${i},'end_s',edParseTC(this.value))"></div>
      <div class="edrow"><label>Size</label><span class="edseg" role="group" aria-label="Size presets">${[["S", 0.7], ["M", 1], ["L", 1.4], ["XL", 1.9]].map(([l, v]) =>
        `<button class="${Math.abs((o.size || 1) - v) < 0.01 ? "on" : ""}" aria-pressed="${Math.abs((o.size || 1) - v) < 0.01}" onclick="edSize(${i},null,${v})">${l}</button>`).join("")}</span>
        <input type="number" min="40" max="300" step="5" style="width:64px" aria-label="Size in percent" value="${Math.round((o.size || 1) * 100)}" onchange="edSize(${i},null,this.value/100)"> %</div>
      <div class="edhint">Or drag the corner handle of the text on the preview, or scroll over it.</div>
      <div class="edrow"><label>Colour</label><input type="color" aria-label="Colour" value="${o.color || "#ffffff"}" oninput="ed.st.overlays[${i}].color=this.value;ed.pending='Change text colour';edDrawText(edNow())">
        <button onclick="ed.st.overlays[${i}].color='';ed.pending='Reset text colour';edInspector();edDrawText(edNow())">Default</button></div>
      <div class="edrow"><label>Position</label>${o.style === "bar" ? `<span class="small muted">In the caption bar</span>` : `<span class="small muted">${o.y == null ? "Default" : Math.round(o.y * 100) + "% from top"} · drag it on the preview</span>
        <button onclick="ed.st.overlays[${i}].y=null;edLook(${i},'x',null)">Reset</button>`}</div>
      ${edTxtLookBox(i)}
      <div class="row" style="margin-top:10px"><button onclick="edJump(${o.start_s})">Go to</button><button onclick="edDuplicate()">${ic("copy")} Duplicate<kbd>D</kbd></button><div class="grow"></div><button onclick="edDelete()">Delete text</button></div>`;
  } else if ((ed.sel?.kind === "pick" || ed.sel?.kind === "mom") && ed.pick) {
    const [a, b] = ed.pick, m = ed.sel.kind === "mom" ? ed.moments[ed.sel.i] : null;
    const total = s.segments.reduce((t, [x, y]) => t + y - x, 0);
    const overlap = s.segments.findIndex(([x, y]) => a < y && b > x);
    html = `<h2>${m ? `Moment #${m.rank}` : "Add to your Short"}</h2>
      ${m ? `<div><b>${esc(m.ai?.title || "Moment at " + edTC(m.peak_s))}</b> ${m.tier ? `<span class="badge">${esc(m.tier)}</span>` : ""}</div>
        ${m.ai?.what_happens ? `<div class="small muted" style="margin-top:4px">${esc(m.ai.what_happens)}</div>` : ""}` : ""}
      <div class="edrow"><label>Start</label><input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Start" value="${edTC(a)}" onchange="edSetMarks(Math.min(edParseTC(this.value),ed.pick[1]-0.3),ed.pick[1]);edDraw();edInspector()"> <span class="small muted">${edTC(a)}</span></div>
      <div class="edrow"><label>End</label><input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="End" value="${edTC(b)}" onchange="edSetMarks(ed.pick[0],Math.max(edParseTC(this.value),ed.pick[0]+0.3));edDraw();edInspector()"> <span class="small muted">${edTC(b)}</span></div>
      <div class="small muted" style="margin-top:6px">${(b - a).toFixed(1)} s · your Short would be about ${Math.round(total + b - a)} s before effects.
        ${overlap >= 0 && edSorted(s.segments) ? `<br>Overlaps part ${overlap + 1}: they'll be joined into one part.` : ""}
        ${edSorted(s.segments) ? "It goes in where it happens in the recording." : "It goes in before the first part that comes later in the recording; drag it anywhere afterwards."}</div>
      <div class="row" style="margin-top:10px"><button onclick="edAddPick()">${ic("plus")} Add to Short</button>
        <button onclick="$('#edvid').currentTime=ed.pick[0];$('#edvid').play()">${ic("play")} Play it</button><div class="grow"></div>
        <button onclick="edSetMarks(null,null);ed.sel=null;edDraw();edInspector()">Clear marks</button></div>`;
  } else if (ed.sel?.kind === "qz" && s.quiet[ed.sel.i]) {
    const r = edQuietOut(s.quiet[ed.sel.i]) || [0, 0];
    html = `<h2>Narration-free moment · ${(r[1] - r[0]).toFixed(1)} s</h2><div class="small muted">From ${edTC(r[0])} to ${edTC(r[1])}. New scripts and lines without a fixed spot stay out of it; it follows its moment when you re-cut.</div>
      <div class="row" style="margin-top:10px"><button onclick="edJump(${r[0]})">Go to</button><div class="grow"></div><button onclick="edDelete()">${ic("trash")} Allow narration again</button></div>`;
  } else if (ed.sel?.kind === "vo" && s.voice?.lines[ed.sel.i]) {
    const k = ed.sel.i, l = s.voice.lines[k];
    html = `<h2>Voice line ${k + 1}${l.dropped ? "" : ` · ${(l.end - l.start).toFixed(1)} s`}</h2>
      ${l.dropped ? `<div class="small" style="color:var(--bad)">${l.lost ? "Its moment of the recording was cut out, so it isn't in the Short. It comes back if you restore that part, or place it at the playhead." : "This line didn't fit between the dialogue, so it isn't in the Short. Place it at the playhead to use it."}</div><div class="row" style="margin-top:6px"><button class="primary" onclick="edVoPlace(${k})">Place at playhead</button></div>` : `<div class="small muted">Says it at ${edTC(l.start)}. Drag it on the Voice-over track to move it.</div>`}
      <textarea id="edvotext" rows="3" style="width:100%;margin-top:8px" aria-label="What the narrator says">${esc(l.text)}</textarea>
      <div class="row"><button onclick="edVoText(${k})">Say this instead</button><span class="small faint grow">Records the new words (other lines keep their audio).</span></div>
      <div class="edrow"><label>Mood</label><select aria-label="Mood" onchange="edVoMood(${k},this.value)">${["", ...ED_MOODS].map(m => `<option value="${m}" ${m === (l.mood || "") ? "selected" : ""}>${m ? m[0].toUpperCase() + m.slice(1) : "As planned"}</option>`).join("")}</select></div>
      <div class="row" style="margin-top:8px"><button onclick="edVoListen()" ${l.dropped ? "disabled" : ""}>${ic("play")} Listen</button><button onclick="edVoRetake()">${ic("refresh")} New take${l.take ? ` (take ${l.take + 1})` : ""}</button><div class="grow"></div><button onclick="edDelete()">${ic("trash")} Delete</button></div>
      ${(edPacing()[k] || []).map(m => `<div class="small" style="color:var(--accent2);margin-top:4px">${ic("clock")} ${esc(m)}</div>`).join("")}
      <div class="sect"><h2>Rewrite</h2><div class="row"><input id="edvohint" style="flex:1" placeholder="Optional: what to change (shorter, funnier…)" aria-label="What to change"><button onclick="edVoRewrite(${k},this)">Rewrite…</button></div>
        ${ed.voAlt?.k === k ? ed.voAlt.options.map((o, i) => `<button class="ghost" style="display:block;width:100%;text-align:left;margin-top:4px;white-space:normal" onclick="edVoPick(${k},${i})">“${esc(o)}”</button>`).join("") + `<div class="small faint">Pick one to record it; your line stays until you do.</div>` : `<div class="small faint">Three versions sized to fit this line's spot, by the same fact rules as the script.</div>`}</div>
      ${edVoIssues(k)}${ed.voBusy ? `<div class="small muted" style="margin-top:6px"><span class="spin"></span> Updating…</div>` : ""}`;
  } else if (ed.sel?.kind === "cap" && s.captions[ed.sel.i]) {
    const c = s.captions[ed.sel.i], i = ed.sel.i;
    html = `<h2>Caption · ${(c.end - c.start).toFixed(1)} s</h2><div class="small muted">A line said in the game, shown at the bottom.</div>
      <div class="edrow"><label>Speaker</label><input type="text" style="flex:1" aria-label="Speaker" value="${esc(c.speaker)}" placeholder="Who says it (optional)" oninput="ed.st.captions[${i}].speaker=this.value;ed.pending='Edit caption speaker';edDraw();edDrawText(edNow())"></div>
      <textarea id="edcaptext" rows="3" style="width:100%" aria-label="Caption text" oninput="ed.st.captions[${i}].text=this.value;ed.pending='Edit caption';edDraw();edDrawText(edNow())">${esc(c.text)}</textarea>
      <div class="edrow"><label>Shows</label><input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Starts at" value="${edTC(c.start)}" onchange="edSetCapTime(${i},'start',edParseTC(this.value))"> to <input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Ends at" value="${edTC(c.end)}" onchange="edSetCapTime(${i},'end',edParseTC(this.value))"></div>
      <div class="small faint">Drag its edges on the Captions track to retime it, or its middle to move it.</div>
      <div class="row" style="margin-top:10px"><button onclick="edJump(${c.start})">Go to</button><button onclick="edFixNames()">${ic("text")} Fix a name everywhere</button><div class="grow"></div><button onclick="edDelete()">${ic("trash")} Delete</button></div>`;
  } else if (ed.sel?.kind === "nar" && s.narration[ed.sel.i]) {
    const n = s.narration[ed.sel.i], k = ed.sel.i;
    html = `<h2>Narration caption</h2><div class="small muted">What's shown while the narrator says this line (${edTC(n.start)} to ${edTC(n.end)}). Its timing follows the voice; changing the text here doesn't change what's said.</div>
      <textarea id="edcaptext" rows="3" style="width:100%;margin-top:8px" aria-label="Narration caption" oninput="ed.st.narration[${k}].text=this.value;ed.pending='Edit narration caption';edDraw();edDrawText(edNow())">${esc(n.text)}</textarea>
      <div class="row" style="margin-top:10px"><button onclick="edJump(${n.start})">Go to</button><button onclick="edFixNames()">${ic("text")} Fix a name everywhere</button></div>`;
  } else if (ed.sel?.kind === "imp" && s.tracks?.[ed.sel.i]) {
    const t = s.tracks[ed.sel.i], i = ed.sel.i, len = t.src_out_s - t.src_in_s, dur = t.duration_s || t.src_out_s;
    html = `<h2>${ic("music")} ${esc(t.name)} · ${len.toFixed(1)} s</h2>
      <div class="small muted">Imported audio on its own track. Drag its middle on the timeline to move it, or an edge to trim. Split it with <kbd>Ctrl+B</kbd> at the playhead.</div>
      <div class="edrow"><label>Starts</label><input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Starts on the Short" value="${edTC(t.start_s)}" onchange="edImpSet(${i},'start_s',edParseTC(this.value))">
        <span class="small muted">${edTC(t.start_s)}</span></div>
      <div class="edrow"><label>From the file</label><input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Starts in the file" value="${edTC(t.src_in_s)}" onchange="edImpSet(${i},'src_in_s',edParseTC(this.value))">
        to <input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Ends in the file" value="${edTC(t.src_out_s)}" onchange="edImpSet(${i},'src_out_s',edParseTC(this.value))">
        <span class="small muted">of ${edTC(dur)}</span></div>
      <div class="sect"><h2>Sound</h2>
        <div class="edrow"><label>Volume</label><input type="range" min="-40" max="12" step="1" value="${t.gain_db}" aria-label="Volume in decibels" ${t.mute ? "disabled" : ""}
          oninput="ed.st.tracks[${i}].gain_db=+this.value;this.nextElementSibling.textContent=(this.value>0?'+':'')+this.value+' dB';ed.pending='Change audio volume'" onchange="edDraw()">
          <span class="small" id="edvol">${t.gain_db > 0 ? "+" : ""}${t.gain_db} dB</span>
          <button onclick="edImpSet(${i},'gain_db',0)" ${t.gain_db ? "" : "disabled title='Already at the original volume'"}>Reset</button></div>
        <div class="edrow"><label>Fade in</label><input type="number" min="0" max="10" step="0.1" value="${t.fade_in_s}" aria-label="Fade in seconds" onchange="edImpSet(${i},'fade_in_s',+this.value)"> s
          <label style="margin-left:10px">Fade out</label><input type="number" min="0" max="10" step="0.1" value="${t.fade_out_s}" aria-label="Fade out seconds" onchange="edImpSet(${i},'fade_out_s',+this.value)"> s</div>
        <label class="small" style="display:block"><input type="checkbox" ${t.mute ? "checked" : ""} onchange="edImpSet(${i},'mute',this.checked)"> Mute this audio</label>
        <label class="small" style="display:block;margin-top:4px"><input type="checkbox" ${t.duck ? "checked" : ""} onchange="edImpSet(${i},'duck',this.checked)"> Lower it automatically under the game audio</label>
        <div class="edhint">Fades, volume and ducking are baked into the preview and the export.</div></div>
      <div class="row" style="margin-top:10px"><button onclick="edJump(${t.start_s})">Go to</button>
        <button onclick="if(!edImpSplit(${i}))toast('Put the playhead inside this audio piece to split it')">Split at playhead</button>
        <div class="grow"></div><button onclick="edDelete()">${ic("trash")} Delete</button></div>`;
  } else if (ed.sel?.kind === "music" && ed.audio?.music) {
    html = edMusicHtml();
  } else if (ed.sel?.kind === "xf" && edSelValid(ed.sel)) {
    html = edXfInspector(ed.sel.i);
  } else if (ed.sel?.kind === "aud" && s.segments[ed.sel.i]) {
    html = edAudInspector(ed.sel.i);
  } else if (ed.sel?.kind === "seg" && s.segments[ed.sel.i]) {
    const [a, b] = s.segments[ed.sel.i], i = ed.sel.i, au = s.seg_audio[i] || { gain_db: 0, mute: false }, f = edPartFactor(i);
    html = `<h2>Part ${i + 1} · ${(b - a).toFixed(1)} s</h2><div class="small muted">From the original recording: ${edTC(a)} to ${edTC(b)}. Its video and game audio are trimmed together.</div>
      <div class="edrow"><label>Starts</label><span class="edseg"><button onclick="edNudge(${i},0,event.shiftKey?-1:-0.1)" aria-label="0.1 s earlier" title="0.1 s earlier (−1 s: Shift+click)">−</button>
        <input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Starts at in the recording" value="${edTC(a)}" onchange="edSetSeg(${i},0,edParseTC(this.value))"><button onclick="edNudge(${i},0,event.shiftKey?1:0.1)" aria-label="0.1 s later" title="0.1 s later (+1 s: Shift+click)">+</button></span></div>
      <div class="edrow"><label>Ends</label><span class="edseg"><button onclick="edNudge(${i},1,event.shiftKey?-1:-0.1)" aria-label="0.1 s earlier" title="0.1 s earlier (−1 s: Shift+click)">−</button>
        <input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Ends at in the recording" value="${edTC(b)}" onchange="edSetSeg(${i},1,edParseTC(this.value))"><button onclick="edNudge(${i},1,event.shiftKey?1:0.1)" aria-label="0.1 s later" title="0.1 s later (+1 s: Shift+click)">+</button></span></div>
      <div class="small faint" style="margin:8px 0">Drag its edges in the timeline: outward adds footage, inward cuts. Drag the middle to move it.</div>
      <div class="sect"><h2>Sound</h2>
        <label class="small"><input type="checkbox" ${au.mute ? "checked" : ""} onchange="edSetAudio(${i},{mute:this.checked})"> Mute this part's game audio <kbd>M</kbd></label>
        <div class="edrow"><label>Volume</label><input type="range" min="-30" max="12" step="1" value="${au.gain_db}" aria-label="Volume in decibels" ${au.mute ? "disabled" : ""}
          oninput="edSetAudio(${i},{gain_db:+this.value},true)" onchange="edDraw()"><span class="small" id="edvol">${au.gain_db > 0 ? "+" : ""}${au.gain_db} dB</span>
          <button onclick="edSetAudio(${i},{gain_db:0})" ${au.gain_db ? "" : "disabled title='Already at the original volume'"}>Reset</button></div>
        <div class="small faint">${ed.live ? "Live playback goes up to the original volume; louder is heard once the preview updates." : "Heard once the preview updates."}</div></div>
      ${edFramingBox(i)}
      <div class="sect"><h2>Captions</h2><div class="row"><button onclick="edRetranscribe(${i},this)" ${ed.dirtyCuts ? "disabled title='Wait for the preview to update, so the captions line up with the new cut'" : ""}>Re-transcribe</button>
        <span class="small muted grow">Hears this part's speech again and replaces its captions (names fixed from your dictionary). Undo brings the old ones back.</span></div></div>
      <div class="sect"><h2>Speed</h2>${ed.dirtyCuts ? `<div class="small muted">Speed is re-planned for your new cut when the preview updates; then you can change it.</div>`
        : `<div class="row" id="edpartspeed" role="group" aria-label="Speed of this part">${ED_SPEEDS.map(v => `<button class="${f === v ? "on" : ""}" aria-pressed="${f === v}" onclick="edPartSpeed(${i},${v})">${v}×</button>`).join("")}</div>
        <div class="small faint" style="margin-top:4px">${f == null ? "Mixed: SPHURA ramps the speed inside this part. Pick one to use a single speed, or click a badge on the timeline to change one piece." : "Applies to the whole part. Speed badges on the video track show each change."}</div>`}</div>
      <div class="row" style="margin-top:10px"><button onclick="edMovePart(${i},${i - 1})" ${i ? "" : "disabled title='Already first'"} aria-label="Move earlier">Move earlier</button><button onclick="edMovePart(${i},${i + 1})" ${i < s.segments.length - 1 ? "" : "disabled title='Already last'"} aria-label="Move later">Move later</button>
        ${edSorted(s.segments) ? "" : `<button onclick="edRecordingOrder()" title="Put every part back in the order it happens in the recording">Recording order</button>`}<div class="grow"></div>
        <button ${s.segments.length < 2 ? "disabled" : ""} onclick="edDelete()">${ic("trash")} Delete part ${i + 1}</button></div>`;
  } else if (ed.sel?.kind === "spd" && s.speed[ed.sel.i] && !ed.dirtyCuts) {
    const k = ed.sel.i, p = s.speed[k], [a, b] = edSpeedOut(p);
    html = `<h2>${p.freeze ? "Freeze frame" : `Speed ${edFx2(p.factor)}×`} · ${(b - a).toFixed(2)} s ${p.owner === "user" ? `<span class="badge">yours</span>` : `<span class="badge" title="Planned by SPHURA around the key hit">${ic("spark")} AI</span>`}</h2>
      <div class="small muted">${p.freeze ? "Freeze frame" : p.factor < 1 ? "Slow motion" : p.factor > 1 ? "Sped up" : "Normal speed"} from ${edTC(a)} to ${edTC(b)} of the Short (${(p.end_s - p.start_s).toFixed(2)} s of footage).</div>
      <div class="row" style="margin-top:8px" role="group" aria-label="Speed">${ED_SPEEDS.map(v => `<button class="${p.factor === v ? "on" : ""}" aria-pressed="${p.factor === v}" title="${v === 1 ? "Normal speed: removes this change" : ""}" onclick="edSetFactor(${k},${v})">${v}×</button>`).join("")}</div>
      <div class="edrow"><label>Factor</label><input type="number" min="0.25" max="2" step="0.05" aria-label="Speed factor (1 removes it)" value="${p.factor}" onchange="edSetFactor(${k},+this.value)"> ×</div>
      <div class="small faint" style="margin-top:6px">Drag the badge to move it. Your changes stay when SPHURA re-plans the effects after a cut.</div>
      <div class="row" style="margin-top:10px"><button onclick="edJump(${a})">Go to</button><div class="grow"></div><button onclick="edDelete()">${ic("trash")} Delete</button></div>`;
  } else if (ed.sel?.kind === "fx" && s.fx[ed.sel.i] && !ed.dirtyCuts) {
    html = edFxInspector(ed.sel.i);
  } else if (ed.sel?.kind === "mk" && s.markers[ed.sel.i]) {
    const k = ed.sel.i, m = s.markers[k], t = edSrcToOut(m.src_s);
    html = `<h2>Marker</h2><input type="text" style="width:100%" aria-label="Marker name" value="${esc(m.label)}" placeholder="e.g. the hit" oninput="ed.st.markers[${k}].label=this.value;ed.pending='Rename marker';edDraw()">
      <div class="small muted" style="margin-top:6px">At ${edTC(m.src_s)} in the recording${t == null ? ": that moment isn't in the Short right now." : `, ${t.toFixed(2)} s into the Short.`} It stays with that moment when you change cuts, and edges snap to it.</div>
      <div class="row" style="margin-top:10px">${t == null ? "" : `<button onclick="edJump(${t})">Go to</button>`}<div class="grow"></div><button onclick="edDelete()">${ic("trash")} Delete</button></div>`;
  } else if (ed.orig) html = `<h2>Add footage</h2><div class="small muted">Click a yellow moment, or mark a start <kbd>I</kbd> and end <kbd>O</kbd>, then press <b>Add to Short</b>.</div>
      <details style="margin-top:8px" class="small"><summary>More tips</summary><ol class="edhelp">
      <li>Drag across the recording track to mark a stretch.</li>
      <li>To take something <b>out</b>, mark it and press <b>Remove from Short</b>.</li>
      <li>Go back to <b>Short</b> to watch the result; the preview updates by itself.</li></ol></details>`;
  else html = `<h2>Selection</h2><div class="small muted">Click a part, a text, an effect, a speed badge, a marker or the music in the timeline to change it.</div>
      <details style="margin-top:8px" class="small"><summary>Editing tips</summary><ol class="edhelp">
      <li><b>Longer or shorter:</b> drag a part's edge outward to add footage, inward to cut.</li>
      <li><b>Reorder:</b> drag a part's middle left or right.</li>
      <li><b>Cut the middle:</b> split <kbd>S</kbd> at both ends, select the piece, delete <kbd>Del</kbd>.</li>
      <li><b>Text:</b> move the playhead and press <b>Text</b>. Drag it on the preview to move it.</li>
      <li><b>Right-click</b> anything for its actions; <kbd>?</kbd> lists every shortcut.</li>
      <li><kbd>Space</kbd> plays and pauses. The preview catches up a moment after you stop editing.</li></ol></details>
      ${s.markers.length ? `<div class="small muted" style="margin-top:8px">${s.markers.length} marker${s.markers.length > 1 ? "s" : ""}${s.markers.some(m => edSrcToOut(m.src_s) == null) ? ", some at moments that aren't in the Short now" : ""}.</div>` : ""}`;
  const mx = s.mix, sl = (k, label, lo, hi) => `<div class="edrow"><label>${label}</label><input type="range" min="${lo}" max="${hi}" step="1" value="${mx[k]}" aria-label="${label} volume in decibels"
    oninput="edMix('${k}',this.value,true);this.nextElementSibling.textContent=(this.value>0?'+':'')+this.value+' dB'"><span class="val">${mx[k] > 0 ? "+" : ""}${mx[k]} dB</span></div>`;
  const tabs = {
    clip: html,
    audio: `<div class="sect"><h2>Mixer</h2>${sl("game_db", "Game", -30, 12)}${ed.audio?.music ? sl("music_db", "Music", -30, 12) : ""}${s.voice ? sl("voice_db", "Voice", -20, 12) : ""}
      <div class="edhint">On top of what the style planned (0 dB = as planned). The export is loudness-matched.</div></div>
      <div class="sect">${ed.audio?.music ? edMusicHtml() : `<h2>Music</h2><div class="edempty">${ed.audio ? "No music on this Short." : "Loading…"}</div>
        <div class="edrow"><label>Song</label>${edSongMenu()}</div>${edSongList()}`}</div>
      ${edLibraryHtml()}${edSongsHtml()}
      <div class="sect"><h2>Imported audio</h2>
        <div class="row"><button onclick="edImpChoose()">${ic("plus")} Import audio…</button>
          <span class="small muted grow">MP3, WAV, M4A or AAC</span></div>
        <div class="drop" style="padding:10px;margin-top:8px" ondragover="event.preventDefault();this.classList.add('over')" ondragleave="this.classList.remove('over')" ondrop="event.preventDefault();this.classList.remove('over');edImpUpload(event.dataTransfer.files)">Drop an audio file here</div>
        ${(s.tracks || []).length ? (s.tracks || []).map((t, i) => `<div class="row" style="margin-top:6px;gap:8px">
          <button class="ghost grow" style="justify-content:flex-start;text-align:left" onclick="edImpPick(${i})">${ic(t.mute ? "mute" : "music")} ${esc(t.name)} <span class="faint small">· ${edTC(t.start_s)}</span></button>
          <button class="small" onclick="edImpPick(${i});edDelete()" aria-label="Remove ${esc(t.name)}" title="Remove from this Short">${ic("trash")}</button></div>`).join("") : `<div class="small faint" style="margin-top:6px">Nothing imported yet.</div>`}
        <div class="edhint">Every file gets its own track on the timeline: move it, trim it, split it, fade it and set its volume separately from the game audio and the music.</div></div>
      ${edEnhanceBox()}${edSndAudioBox()}${edScriptBox()}`,
    captions: `<div class="sect"><h2>Captions</h2>
      <div class="edrow"><label>Look</label><select aria-label="Caption look" onchange="edCapStyle(this.value)">${Object.entries(s.caption_styles || { classic: "Classic" }).map(([k, l]) => `<option value="${k}" ${k === s.caption_style ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></div>
      <div class="edhint">${s.captions.length} dialogue caption${s.captions.length === 1 ? "" : "s"}${s.narration.length ? `, ${s.narration.length} narration` : ""}. Click one on the Captions track to edit it.</div>
      <div class="row" style="margin-top:8px"><button onclick="edAddCaption()">${ic("plus")} Caption at playhead</button><button onclick="edFixNames()">${ic("text")} Fix a name everywhere</button></div></div>`,
    style: `${srBox()}${edCanvasBox()}${edSplitBox()}${edCoverBox()}${s.style !== "meme" ? `<div class="sect"><h2>Layout</h2>
      <label class="small" style="display:block"><input type="checkbox" ${s.caption_bar ? "checked" : ""} onchange="ed.st.caption_bar=this.checked;ed.dirtyBar=true;ed.pending=this.checked?'Turn on caption bar':'Turn off caption bar';edInspector()"> White caption bar on top (meme-style)</label></div>` : ""}`,
    effects: edFxGallery(),
    transitions: edXfTab(),
    color: edColorTab(),
    motion: edMotionTab(),
    stickers: edStkTab(),
    screens: edScrTab(),
    assist: edAiBox(),
  };
  const nSug = edSuggestions().length, names = { clip: ed.orig ? "Add footage" : "Clip", audio: "Audio", captions: "Captions", style: "Style", effects: "Effects", transitions: "Transitions", color: "Colour", motion: "Motion", stickers: "Stickers", screens: "Screens", assist: "Assist" };
  if (!tabs[ed.tab]) ed.tab = "clip";
  $("#edtabs").innerHTML = Object.keys(tabs).map(k => `<button role="tab" id="edtab-${k}" aria-selected="${k === ed.tab}" tabindex="${k === ed.tab ? 0 : -1}" onclick="edTab('${k}')" onkeydown="edTabKey(event)">${names[k]}${k === "assist" && nSug ? ` <span class="n" aria-label="${nSug} suggestions">${nSug}</span>` : ""}</button>`).join("");
  html = tabs[ed.tab]; $("#edtab-" + ed.tab)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  el.innerHTML = html; edToolbar(); edFab();
}
// ---------- face-camera banner (streams recorded with the camera in the frame)
// Exports bake it with FFmpeg (banner.py); here it is drawn live from the playing video, so it
// follows the playhead, needs no second decoder and answers the sliders at once.
// The channel logo on the banner, shared by every Short: null = not asked yet, 0 = none set
const BRAND = { logo: null };
function edLogoOn(c) {
  if (BRAND.logo === null) { BRAND.logo = 0; api("/v1/brand").then(r => { BRAND.logo = r.logo; if (r.logo && ed) edCover(); }).catch(() => {}); }
  return !!BRAND.logo && c.logo !== false;
}
function edLogoPick() {
  const i = document.createElement("input"); i.type = "file"; i.accept = "image/png,image/jpeg,image/gif,image/webp";
  i.onchange = async () => {
    const f = i.files[0]; if (!f) return;
    try {
      const r = await fetch("/v1/brand/logo", { method: "POST", body: f });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      BRAND.logo = (await r.json()).logo;
      ed.st.cover = { ...ed.st.cover, logo: true }; ed.pending = "Edit face camera banner"; edCover(); toast("Channel logo set for all Shorts");
    } catch (e) { toast(e.message); }
  };
  i.click();
}
const CV_MODES = [["live", "Live gameplay"], ["cinematic", "Cinematic"], ["static", "Static branding"], ["media", "Image / GIF"]];
function edCoverBox() {
  const s = ed.st, c = s.cover; if (s.out_w > s.out_h) return "";
  const set = (k, v, typing) => `ed.st.cover={...ed.st.cover,${k}:${v}};ed.pending='${k === "on" ? "Face camera banner" : "Edit face camera banner"}';edCover(${typing ? "true" : ""})`;
  const sl = (k, label, lo, hi) => `<div class="edrow"><label>${label}</label><input type="range" min="${lo}" max="${hi}" step="1" aria-label="${label}" value="${Math.round(c[k] * (k === "top" ? 100 : 1))}"
    oninput="${set(k, k === "top" ? "this.value/100" : "+this.value", true)};this.nextElementSibling.textContent=this.value+'%'"><span class="val">${Math.round(c[k] * (k === "top" ? 100 : 1))}%</span></div>`;
  const tx = (k, label, ph) => `<div class="edrow"><label>${label}</label><input type="text" class="grow" maxlength="60" aria-label="${label}" placeholder="${esc(ph)}" value="${esc(c[k])}" oninput="${set(k, "this.value", true)}"></div>`;
  return `<div class="sect"><h2>Face camera banner</h2>
    <label class="small" style="display:block"><input type="checkbox" ${c.on ? "checked" : ""} onchange="${set("on", "this.checked")}"> Replace the camera with a banner</label>
    ${c.on ? `<div class="edrow"><label>Background</label><span class="edseg" role="group" aria-label="Banner background">${CV_MODES.map(([k, l]) =>
        `<button class="${c.mode === k ? "on" : ""}" aria-pressed="${c.mode === k}" onclick="${k === "media" && !c.media ? "edCoverMedia()" : set("mode", `'${k}'`)}">${l}</button>`).join("")}</span></div>
      ${c.mode === "media" ? edCoverMediaBox(c, sl) : ""}
      ${c.mode === "static" || c.mode === "media" ? "" : sl("blur", "Blur", 0, 100)}${sl("dim", "Darkness", 0, 100)}${c.mode === "media" ? "" : sl("top", "Starts at", 40, 92)}
      <label class="small" style="display:block;margin-top:6px"><input type="checkbox" ${c.brand ? "checked" : ""} onchange="${set("brand", "this.checked")}"> Show branding</label>
      ${c.brand ? `<label class="small" style="display:block;margin-top:6px"><input type="checkbox" ${c.live ? "checked" : ""} onchange="${set("live", "this.checked")}"> Show LIVE badge</label>
      <div class="edrow"><label>Logo</label>${BRAND.logo ? `<span class="edseg" role="group" aria-label="Logo on the banner"><button class="${edLogoOn(c) ? "on" : ""}" aria-pressed="${edLogoOn(c)}" onclick="${set("logo", "true")}">Channel logo</button><button class="${edLogoOn(c) ? "" : "on"}" aria-pressed="${!edLogoOn(c)}" onclick="${set("logo", "false")}">Name</button></span>` : ""}<button onclick="edLogoPick()">${BRAND.logo ? "Change picture…" : "Choose picture…"}</button></div>
      ${edLogoOn(c) ? "" : tx("name", "Logo name", "NODZZONE")}${tx("tag", "Tagline", "FOLLOW THE JOURNEY")}` : ""}` : ""}
    <div class="edhint">${c.on ? "Move Starts at until the banner just covers the camera. The preview shows it live; the export bakes in the same look." : "For streams recorded with your camera in the frame. The banner uses frames from this video."}</div></div>`;
}
function edCoverMediaBox(c, sl) {
  const seg = (on, l, js) => `<button class="${on ? "on" : ""}" aria-pressed="${on}" onclick="${js}">${l}</button>`;
  const pos = [["zoom", "Size", 100, 400], ["px", "Left–right", 0, 100], ["py", "Up–down", 0, 100]].map(([k, l, lo, hi]) => `<div class="edrow"><label>${l}</label><input type="range" min="${lo}" max="${hi}" step="1" aria-label="${l}" value="${Math.round(c[k] * 100)}"
        oninput="edCoverSet({${k}:this.value/100},true);this.nextElementSibling.textContent=this.value+'%'"><span class="val">${Math.round(c[k] * 100)}%</span></div>`).join("");
  return `<div class="edrow"><label>Picture</label><button onclick="edCoverMedia()">${esc(c.mname || "Choose…")}</button><span class="small muted">PNG, JPG, GIF or WebP, up to 8 MB.</span></div>
    ${sl("top", "Banner starts at", 40, 92)}
    <div class="edrow"><label></label>${c.ar ? `<button onclick="edCoverMatch()" title="Make the banner as tall as the picture, so nothing is cropped or padded">Fit banner to picture</button>` : ""}<span class="small muted">The banner is solid, so nothing behind it shows. Raise it until it covers the camera.</span></div>
    <div class="edrow"><label>Picture</label><span class="edseg" role="group" aria-label="How the picture fills the banner">${seg(!c.fit && !c.stretch, "Fill banner", "edCoverSet({fit:false,stretch:false});edCover()")}${seg(c.fit && !c.stretch, "Show everything", "edCoverSet({fit:true,stretch:false});edCover()")}${seg(c.stretch, "Stretch to fit", "edCoverSet({stretch:true});edCover()")}</span></div>
    ${c.fit || c.stretch ? "" : pos + `<div class="edrow"><label></label><button onclick="edCoverSet({zoom:1,px:.5,py:.5});edCover()">Reset position</button></div>
    <div class="edhint">You can also drag the picture on the preview to move it, and the corner dot to zoom.</div>`}`;
}
function edCoverMatch() {
  const s = ed.st, c = s.cover; if (!c.ar) return;
  edCoverSet({ top: Math.min(0.92, Math.max(0.4, 1 - s.out_w / c.ar / s.video_h)), fit: false, zoom: 1, px: 0.5, py: 0.5 }); edCover();
}
function edCoverMedia() {
  const i = document.createElement("input"); i.type = "file"; i.accept = "image/png,image/jpeg,image/gif,image/webp";
  i.onchange = async () => {
    const f = i.files[0]; if (!f) return;
    try {
      toast("Adding the picture…");
      const r = await fetch(`/v1/stickers/upload?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      const it = await r.json();
      const im = await new Promise(ok => { const m = new Image(); m.onload = () => ok(m); m.onerror = () => ok(null); m.src = `/v1/stickers/${it.id}/file`; });
      const s = ed.st, box = s.out_w / ((1 - s.cover.top) * s.video_h), ar = im && im.naturalHeight ? im.naturalWidth / im.naturalHeight : box;
      ed.st.cover = { ...s.cover, on: true, mode: "media", media: it.id, mname: (it.name || f.name).slice(0, 40), ar: Math.round(ar * 1000) / 1000, fit: Math.abs(Math.log(ar / box)) > 0.25, zoom: 1, px: 0.5, py: 0.5, dim: s.cover.mode === "media" ? s.cover.dim : 0 };
      ed.pending = "Edit face camera banner"; edCover(); toast("Banner picture set");
    } catch (e) { toast(e.message); }
  };
  i.click();
}
function edCoverBind(box) {
  const m = box.querySelector(".edmedia"); if (!m) return;
  m.querySelector(".pan").onpointerdown = ev => edCoverDrag(ev, "pan");
  m.querySelector(".pan").onwheel = ev => { ev.preventDefault(); const c = ed.st.cover; edCoverSet({ zoom: Math.min(4, Math.max(1, c.zoom * (ev.deltaY < 0 ? 1.06 : 0.94))) }, true); };
  m.querySelector(".tb").onpointerdown = ev => edCoverDrag(ev, "top");
  m.querySelector(".edsz").onpointerdown = ev => edCoverDrag(ev, "zoom");
}
function edCoverSet(ch, soon) {
  const r3 = v => Math.round(v * 1000) / 1000;
  ed.st.cover = { ...ed.st.cover, ...Object.fromEntries(Object.entries(ch).map(([k, v]) => [k, r3(v)])) };
  ed.pending = "Edit face camera banner"; edCoverDraw(true); if (soon) edCommitSoon();
}
// Drag on the banner picture: move it (pan), zoom it from the corner, or set where the banner starts
function edCoverDrag(ev, kind) {
  ev.preventDefault(); ev.stopPropagation();
  const s = ed.st, c0 = s.cover, fr = $("#edframe").getBoundingClientRect(), sc = fr.width / s.out_w;
  const off = (s.out_h - s.video_h) * sc, fh = s.video_h * sc, bh = (1 - c0.top) * fh;
  const cx = fr.left + fr.width / 2, cy = fr.top + off + c0.top * fh + bh / 2, d0 = Math.max(1, Math.hypot(ev.clientX - cx, ev.clientY - cy));
  const move = e => {
    if (kind === "top") edCoverSet({ top: Math.min(0.92, Math.max(0.4, (e.clientY - fr.top - off) / fh)) });
    else if (kind === "zoom") edCoverSet({ zoom: Math.min(4, Math.max(1, c0.zoom * Math.hypot(e.clientX - cx, e.clientY - cy) / d0)) });
    else {
      const k = Math.max(c0.zoom - 1, 0.5);
      edCoverSet({ px: Math.min(1, Math.max(0, c0.px - (e.clientX - ev.clientX) / (fr.width * k))), py: Math.min(1, Math.max(0, c0.py - (e.clientY - ev.clientY) / (bh * k))) });
    }
  };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); edCommit(); edInspector(); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}
function edCover(typing) { edCoverDraw(true); if (!typing) edInspector(); }
function edCoverHtml(c, sc, w, off, fh) {
  const md = c.mode === "media" && c.media;
  const fade = md ? 0 : (1 - c.top) * fh * 0.28, y = off + c.top * fh - fade, hb = (1 - c.top) * fh + fade, px = k => (k * w * sc).toFixed(1);
  const st = c.mode === "static", dark = st ? 0.25 : (c.dim / 100) * 0.7 + (c.mode === "cinematic" ? 0.1 : 0);
  const blur = (c.blur / 100) * 44 * (c.mode === "cinematic" ? 1.5 : 1) * sc;
  const mid = `top:${(off + (c.top + 1) / 2 * fh - y).toFixed(1)}px`;  // the banner's middle line, without its fade
  const lg = Math.min(w * 0.15, (1 - c.top) * fh / sc * 0.8) * sc;  // same size and place as the export (banner.py logo_chain)
  const logo = edLogoOn(c) ? `<img class="cvlogo" alt="" src="/v1/brand/logo?v=${BRAND.logo}" style="left:${px(0.06)}px;${mid};width:${lg.toFixed(1)}px;height:${lg.toFixed(1)}px">` : c.name ? `<div class="cvl" style="left:${px(0.06)}px;${mid}"><span class="cvmk" style="width:${px(0.031)}px;height:${px(0.05)}px">
      <i style="left:${px(0.006)}px;width:${px(0.011)}px;background:#3a8aff"></i><i style="left:${px(0.028)}px;width:${px(0.011)}px;background:#a855f7"></i></span>
      <b style="font-size:${px(0.034)}px;letter-spacing:${px(0.003)}px;margin-left:${px(0.018)}px">${esc(c.name.toUpperCase())}</b></div>` : "";
  const rows = (c.live ? `<div class="cvrow" style="height:${px(0.034)}px"><u style="width:${px(0.015)}px;height:${px(0.015)}px;margin-right:${px(0.015)}px"></u>
      <span style="font-size:${px(0.024)}px;letter-spacing:${px(0.004)}px;opacity:.9">LIVE</span></div>` : "")
    + (c.tag ? `<div class="cvrow" style="height:${px(0.034)}px"><span style="font-size:${px(0.022)}px;letter-spacing:${px(0.0035)}px;color:#b9cde6;opacity:.75">${esc(c.tag.toUpperCase())}</span></div>` : "");
  return `<div class="cvb ${c.mode}" style="top:${y}px;height:${hb}px;--fade:${(fade / hb * 100).toFixed(1)}%">
    ${md ? `<div class="cvbg"><img alt="" src="/v1/stickers/${esc(c.media)}/file" style="width:100%;height:100%;object-fit:${c.stretch ? "fill" : c.fit ? "contain" : "cover"};display:block;object-position:${c.px * 100}% ${c.py * 100}%;${c.fit || c.stretch ? "" : `transform:scale(${c.zoom});transform-origin:${c.px * 100}% ${c.py * 100}%`}"></div>`
      : st ? `<div class="cvbase"></div>` : `<div class="cvbg"><canvas style="filter:blur(${blur.toFixed(1)}px)"></canvas></div>`}
    ${md ? "" : `<div class="cvtint" style="opacity:${st ? 0.45 / 0.32 * 0.32 : 0.32}"></div>`}<div class="cvdark" style="background:rgba(0,0,0,${dark.toFixed(3)})"></div>${md ? "" : `<div class="cvglow"></div>`}
    ${md ? `<div class="edmedia"><div class="pan" title="Drag to move the picture, scroll to zoom"></div><div class="tb" title="Drag to change where the banner starts"></div><i class="edsz br" style="right:8px;bottom:8px" title="Drag to zoom the picture"></i></div>` : ""}
    ${c.brand ? `${logo}${rows ? `<div class="cvr" style="right:${px(0.06)}px;${mid}">${rows}</div>` : ""}` : ""}</div>`;
}
function edCoverDraw(force) {
  const box = $("#edcover"), s = ed?.st; if (!box || !s) return;
  const c = s.cover, show = c?.on && !ed.orig && s.out_w <= s.out_h;
  if (!show) { if (box._c) { box.innerHTML = ""; box._c = null; } return; }
  const fw = edFrameW(), sc = fw / s.out_w, off = (s.out_h - s.video_h) * sc, fh = s.video_h * sc;
  if (force || box._c !== c || box._fw !== fw) {
    box._c = c; box._fw = fw; box.innerHTML = edCoverHtml(c, sc, s.out_w, off, fh); box._cv = box.querySelector("canvas");
    box.firstElementChild?.classList.add("in"); edCoverBind(box);
  }
  const cv = box._cv, v = $("#edvid"); if (!cv || !v || v.readyState < 2 || !v.videoWidth) return;
  const bw = 270, bh = Math.max(2, Math.round(bw * ((1 - c.top) * 1.28 * s.video_h) / s.out_w));
  if (cv.width !== bw || cv.height !== bh) { cv.width = bw; cv.height = bh; box._fresh = true; }
  // Same crop as the export: the game area under the header, filled to the banner's shape
  const vw = v.videoWidth, vh = v.videoHeight, f0 = (s.out_h - s.video_h) / s.out_h * vh, f1 = s.video_h / s.out_h * vh;
  const gy = f0 + 0.12 * f1, gh = Math.max(c.top * f1 - 0.12 * f1, 8), z = c.mode === "cinematic" ? 1.18 : 1;
  let sw = vw, sh = sw * bh / bw; if (sh > gh) { sh = gh; sw = sh * bw / bh; }
  sw /= z; sh /= z;
  const ctx = cv.getContext("2d");
  // Blending each frame over the last one smooths cuts and fast action, like the export
  ctx.globalAlpha = v.paused || v.seeking || box._fresh ? 1 : c.mode === "cinematic" ? 0.18 : 0.55; box._fresh = false;
  ctx.drawImage(v, (vw - sw) / 2, gy + (gh - sh) / 2, sw, sh, 0, 0, bw, bh);
}
function edMusicHtml() {
  const s = ed.st, m = ed.audio.music, kind = { ai: "AI music", score: "SPHURA score", track: "Your track" }[m.kind];
  const html = `<h2>Music</h2><div><b>${esc(m.name)}</b></div>
      <div class="small muted">${[kind, m.mood, m.bpm && m.bpm + " BPM"].filter(Boolean).map(esc).join(" · ")}</div>
      <div class="edrow"><label>Starts</label><span class="small">${m.in_s > 0.05 ? `at ${edTC(m.in_s)}, after the cold open` : "at the start"}</span></div>
      <div class="edrow"><label>Volume</label><span class="small">${m.gain_db != null ? `${m.gain_db} dB, ` : ""}${m.duck ? "backs off when the game gets loud" : "music-led: the game audio sits underneath"}</span></div>
      ${m.dip ? `<div class="edrow"><label>Drop</label><span class="small">Drops out at ${edTC(m.dip[0])} so the key hit lands clean</span></div>` : ""}
      ${m.credit ? `<div class="edrow"><label>Credit</label><span class="small">${esc(m.credit)}</span></div>` : ""}
      <div class="small muted" style="margin-top:8px">The ticks on the track are its beats; cuts and the key hit are lined up with them, and edges snap to them.
        ${ed.dirtyCuts ? "<br><b>Your cut changes re-sync the same song when the preview updates.</b>" : ""}</div>
      <div class="edrow"><label>Song</label>${edSongMenu()}${edPlayer(m.path)}<button onclick="edPickSong('none')">No music</button></div>${edSongList()}
      <div class="edrow"><label>Beats</label><button class="primary" onclick="edMatchBeats()" title="Moves each cut by at most half a beat so it lands on the song's beat">Match cuts to the beat</button></div>
      <div class="edrow"><label>Song start</label><button onclick="edShiftSong(-4)" title="One bar earlier in the song">−1 bar</button><button onclick="edShiftSong(-1)">−1 beat</button><button onclick="edShiftSong(1)">+1 beat</button><button onclick="edShiftSong(4)" title="One bar later in the song">+1 bar</button></div>
      <div class="small faint">${s.mix.music_shift_s ? `Song moved ${s.mix.music_shift_s > 0 ? "+" : ""}${s.mix.music_shift_s.toFixed(2)} s; ` : ""}moving by whole beats keeps the cuts on the beat.</div>`;
  if (!ed.songs) api("/v1/music").then(r => { ed.songs = r.tracks || []; if (ed.sel?.kind === "music" || ed.tab === "audio") edInspector(); }).catch(() => { ed.songs = []; });
  return html;
}
function edJump(t) { if (ed.orig) edMode(false); edGoto(t + 0.05); setTimeout(edTick, 60); }
function edSetTime(i, k, v) { if (!isFinite(v)) return edInspector(); const o = ed.st.overlays[i]; o[k] = Math.max(0, +v); if (o.end_s <= o.start_s) o.end_s = o.start_s + 0.5; ed.pending = "Change text timing"; edDraw(); edDrawText(edNow()); }
const ED_FRAMES = [["auto", "Auto"], ["left", "Left"], ["center", "Centre"], ["right", "Right"], ["custom", "Custom"]];
function edFramingBox(i) {
  if (ed.fr != null && ed.fr !== i) setTimeout(() => edFrameOn(null), 0);
  const s = ed.st;
  if (s.out_w > s.out_h) return "";
  const f = s.seg_audio[i]?.frame || { mode: "auto" };
  return `<div class="sect"><h2>Framing</h2>${s.layout === "fit" ? `<div class="small muted">This Short shows the whole frame over a blurred background, so there's nothing to frame.</div>` : `
    <div class="row" role="group" aria-label="Framing of this part">${ED_FRAMES.map(([k, l]) => `<button class="${f.mode === k ? "on" : ""}" aria-pressed="${f.mode === k}" onclick="edFrame(${i},'${k}')">${l}</button>`).join("")}</div>
    ${f.mode === "custom" ? `<div class="edrow"><label>Position</label><input type="range" min="0" max="100" step="1" aria-label="Horizontal position" value="${Math.round((f.x ?? 0.5) * 100)}"
      oninput="edFrame(${i},'custom',this.value/100,true);$('#edfx').textContent=this.value+'%'"><span class="small" id="edfx">${Math.round((f.x ?? 0.5) * 100)}%</span></div>` : ""}
    <div class="row" style="margin-top:6px"><button onclick="edFrameOn(${i})">${ed.fr === i ? "Done framing" : "Frame it on the preview"}</button></div>
    <div class="small faint">${f.mode === "auto" ? "SPHURA's camera follows the characters and the action." : "The camera holds still for this part."}</div>`}</div>`;
}
function edFrameOn(i) {
  // The part's whole recording frame over the preview, with the 9:16 window to drag
  const box = $("#edfr"); if (!box) return;
  if (ed.fr === i || i == null) { ed.fr = null; box.hidden = true; box.innerHTML = ""; edInspector(); return; }
  ed.fr = i; $("#edvid")?.pause();
  const s = ed.st, [a, b] = s.segments[i], mid = (a + b) / 2, frac = Math.min(1, (s.out_w / (s.video_h || s.out_h)) / (s.src_aspect || 16 / 9));
  box.hidden = false;
  box.innerHTML = `<div class="edfrin" style="aspect-ratio:${s.src_aspect || 16 / 9}"><img src="/v1/clips/${s.id}/frame.jpg?t=${mid.toFixed(1)}&w=640" alt="Part ${i + 1} of the recording" draggable="false">
    <div class="edfrwin" id="edfrwin" style="width:${frac * 100}%" tabindex="0" role="slider" aria-label="Framing of part ${i + 1}" aria-valuemin="0" aria-valuemax="100"></div></div>
    <div class="edfrtip">Part ${i + 1}: drag the box to what should stay in the Short · ←/→ to nudge</div>`;
  const win = $("#edfrwin"), inn = box.querySelector(".edfrin");
  const place = cx => { const l = Math.min(Math.max(cx - frac / 2, 0), 1 - frac); win.style.left = l * 100 + "%"; win.setAttribute("aria-valuenow", Math.round(cx * 100)); win.classList.toggle("auto", !s.seg_audio[i]?.frame); };
  const cur = () => { const f = s.seg_audio[i]?.frame; return !f ? 0.5 : f.mode === "custom" ? f.x : { left: 0, center: 0.5, right: 1 }[f.mode]; };
  place(cur());
  const set = cx => { cx = Math.min(Math.max(cx, frac / 2), 1 - frac / 2); edFrame(i, "custom", cx, true); place(cx); };
  win.onpointerdown = e => {
    e.preventDefault(); win.setPointerCapture(e.pointerId);
    const r = inn.getBoundingClientRect(), off = e.clientX - win.getBoundingClientRect().left;
    win.onpointermove = m => set((m.clientX - off - r.left) / r.width + frac / 2);
    win.onpointerup = () => { win.onpointermove = win.onpointerup = null; edCommit(`Framing of part ${i + 1}`); edInspector(); };
  };
  win.onkeydown = e => { if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); e.stopPropagation(); set(cur() + (e.key === "ArrowLeft" ? -0.02 : 0.02)); edCommit(`Framing of part ${i + 1}`); } };
  edInspector();
}
function edFrame(i, mode, x, typing) {
  const a = edAudioOf(i);
  if (mode === "auto") delete a.frame; else a.frame = mode === "custom" ? { mode, x: +(x ?? a.frame?.x ?? 0.5).toFixed(3) } : { mode };
  ed.st.seg_audio[i] = a; ed.pending = `Framing of part ${i + 1}`;
  edFlags(); if (!typing) edInspector();
}
function edSetCapTime(i, k, v) { if (!isFinite(v)) return edInspector(); const c = ed.st.captions[i]; c[k] = Math.max(0, +(+v).toFixed(2)); if (c.end <= c.start + 0.2) c.end = +(c.start + 0.5).toFixed(2); ed.pending = "Change caption timing"; edDraw(); edDrawText(edNow()); }
function edSetSeg(i, j, v) { if (!isFinite(v)) return edInspector(); const seg = ed.st.segments[i]; seg[j] = Math.max(0, Math.min(ed.st.source_duration, +v)); if (seg[1] - seg[0] < 0.3) seg[j] = j ? seg[0] + 0.3 : seg[1] - 0.3; ed.dirtyCuts = true; ed.pending = `Trim part ${i + 1}`; edDraw(); edInspector(); if (ed.orig) $("#edvid").currentTime = seg[j]; }
function edNudge(i, j, d) { edSetSeg(i, j, ed.st.segments[i][j] + d); }
function edFx(k, on) { const off = new Set(ed.st.fx_off); on ? off.delete(k) : off.add(k); ed.st.fx_off = [...off]; ed.dirtyFx = true; edCommit(`${on ? "Turn on" : "Turn off"} ${FX_NAMES[k] || k}`); }
function edSetAudio(i, ch, typing) {
  const s = ed.st; while (s.seg_audio.length < s.segments.length) s.seg_audio.push({ gain_db: 0, mute: false });
  Object.assign(s.seg_audio[i], ch);
  ed.pending = "mute" in ch ? `${ch.mute ? "Mute" : "Unmute"} part ${i + 1}` : "speed" in ch ? `Part ${i + 1} sound speed ${ch.speed}×` : `Change part ${i + 1} volume`;
  if (typing) { const v = $("#edvol"); if (v) v.textContent = `${ch.gain_db > 0 ? "+" : ""}${ch.gain_db} dB`; edWaves(); return; }
  edDraw(); edInspector();
}
// ---------- Sound of one part, on its own (the green lane)
function edAudTrim(ev, i, edge) {
  if (!edIsSel("aud", i)) edSelect("aud", i);
  const s = ed.st; while (s.seg_audio.length < s.segments.length) s.seg_audio.push({ gain_db: 0, mute: false });
  const au = s.seg_audio[i], [s0, s1] = s.segments[i], so = edSegOut()[i], k = (s1 - s0) / Math.max(0.1, so[1] - so[0]);
  const a0 = au.cut_a ?? s0, b0 = au.cut_b ?? s1;
  ed.pending = `Trim sound of part ${i + 1}`;
  edDrag(ev, d => {
    if (edge === "l") au.cut_a = Math.min(Math.max(s0, a0 + d * k), (au.cut_b ?? s1) - 0.1);
    else au.cut_b = Math.max(Math.min(s1, b0 + d * k), (au.cut_a ?? s0) + 0.1);
    if (au.cut_a <= s0 + 0.02) delete au.cut_a;
    if (au.cut_b >= s1 - 0.02) delete au.cut_b;
    edDraw();
  }, () => { edCommit(); edInspector(); });
}
function edAudZones(i) {
  const s = ed.st; while (s.seg_audio.length < s.segments.length) s.seg_audio.push({ gain_db: 0, mute: false });
  return (s.seg_audio[i].zones ??= []);
}
function edAudInspector(i) {
  const s = ed.st, [a, b] = s.segments[i], au = s.seg_audio[i] || { gain_db: 0, mute: false }, zs = au.zones || [];
  const row = (z, k) => `<div class="edrow" style="gap:6px;flex-wrap:wrap"><input type="number" class="edtc" step="0.1" min="0" max="${(b - a).toFixed(1)}" aria-label="From, seconds into the part" value="${(z.a - a).toFixed(1)}" onchange="edAudZone(${i},${k},'a',a0(${i})+ +this.value)"> to
      <input type="number" class="edtc" step="0.1" min="0" max="${(b - a).toFixed(1)}" aria-label="To, seconds into the part" value="${(z.b - a).toFixed(1)}" onchange="edAudZone(${i},${k},'b',a0(${i})+ +this.value)"> s
      <input type="range" min="-30" max="12" step="1" value="${z.db}" aria-label="Volume in this stretch" style="flex:1;min-width:80px" oninput="edAudZone(${i},${k},'db',+this.value,true)" onchange="edDraw()"><span class="small" id="edzv${k}">${z.db > 0 ? "+" : ""}${z.db} dB</span>
      <button class="small" onclick="edAudZoneDel(${i},${k})" aria-label="Remove this stretch">${ic("trash")}</button></div>`;
  return `<h2>Sound of part ${i + 1} · ${(b - a).toFixed(1)} s</h2>
    <div class="small muted">Only the game audio. The video is not touched. Drag the part's edges to trim both.</div>
    <div class="sect"><h2>Whole part</h2>
      <label class="small"><input type="checkbox" ${au.mute ? "checked" : ""} onchange="edSetAudio(${i},{mute:this.checked})"> Mute <kbd>M</kbd></label>
      <div class="edrow"><label>Volume</label><input type="range" min="-30" max="12" step="1" value="${au.gain_db}" aria-label="Volume in decibels" ${au.mute ? "disabled" : ""}
        oninput="edSetAudio(${i},{gain_db:+this.value},true)" onchange="edDraw()"><span class="small" id="edvol">${au.gain_db > 0 ? "+" : ""}${au.gain_db} dB</span>
        <button onclick="edSetAudio(${i},{gain_db:0})" ${au.gain_db ? "" : "disabled"}>Reset</button></div></div>
    <div class="sect"><h2>Quieter stretches</h2>
      ${zs.length ? zs.map(row).join("") : `<div class="small faint">Lower (or raise) the sound only between two points of this part.</div>`}
      <div class="row" style="margin-top:8px"><button onclick="edAudZoneAdd(${i})">${ic("plus")} Lower sound at the playhead</button></div>
      <div class="small faint" style="margin-top:6px">Orange bars on the green lane show them. Heard once the preview updates.</div></div>
    <div class="sect"><h2>Sound speed</h2>
      <div class="row" role="group" aria-label="Speed of this part's sound">${[0.5, 0.75, 1, 1.25, 1.5, 2].map(v => `<button class="${(au.speed || 1) === v ? "on" : ""}" aria-pressed="${(au.speed || 1) === v}" onclick="edSetAudio(${i},{speed:${v}})">${v}×</button>`).join("")}</div>
      <div class="small faint" style="margin-top:6px">Only the sound changes; the pitch stays. Faster ends early (then silence), slower is cut at the end of the part. The video speed is set on the video track. Heard once the preview updates.</div></div>`;
}
function a0(i) { return ed.st.segments[i][0]; }
function edAudZoneAdd(i) {
  const s = ed.st, [a, b] = s.segments[i], src = edOutToSrc(edNow());
  let za = src != null && src >= a && src < b - 0.2 ? src : a, zb = Math.min(b, za + 2);
  if (zb - za < 0.2) { za = Math.max(a, b - 2); zb = b; }
  edAudZones(i).push({ a: +za.toFixed(2), b: +zb.toFixed(2), db: -12 });
  ed.pending = `Lower sound in part ${i + 1}`; edDraw(); edInspector(); edCommit();
}
function edAudZone(i, k, f, v, typing) {
  const z = edAudZones(i)[k]; if (!z || !isFinite(v)) return edInspector();
  const [a, b] = ed.st.segments[i];
  z[f] = f === "db" ? Math.min(12, Math.max(-30, v)) : +Math.min(b, Math.max(a, v)).toFixed(2);
  if (z.b - z.a < 0.1) { if (f === "b") z.b = Math.min(b, z.a + 0.1); else z.a = Math.max(a, z.b - 0.1); }
  ed.pending = `Change sound in part ${i + 1}`;
  if (typing) { const e = $("#edzv" + k); if (e) e.textContent = `${z.db > 0 ? "+" : ""}${z.db} dB`; return; }
  edDraw(); edInspector();
}
function edAudZoneDel(i, k) { edAudZones(i).splice(k, 1); ed.pending = `Remove quiet stretch in part ${i + 1}`; edDraw(); edInspector(); edCommit(); }
function edMute() {
  const segs = edSelAll().filter(x => x.kind === "seg" || x.kind === "aud"); if (!segs.length) return toast("Select a part first");
  const on = segs.some(x => !ed.st.seg_audio[x.i]?.mute);
  for (const x of segs) edSetAudio(x.i, { mute: on });
  edCommit(segs.length > 1 ? `${on ? "Mute" : "Unmute"} ${segs.length} parts` : `${on ? "Mute" : "Unmute"} part ${segs[0].i + 1}`);
}
function edPartPre(i) { const s = ed.st; let t = edLead(); for (let k = 0; k < i; k++) t += s.segments[k][1] - s.segments[k][0]; return [t, t + s.segments[i][1] - s.segments[i][0]]; }
function edPartFactor(i) {
  // The part's single speed, or null when pieces only cover some of it
  const [a, b] = edPartPre(i), on = ed.st.speed.filter(p => p.start_s < b - 1e-3 && p.end_s > a + 1e-3);
  if (!on.length) return 1;
  return on.length === 1 && on[0].start_s <= a + 0.01 && on[0].end_s >= b - 0.01 ? on[0].factor : null;
}
function edPartSpeed(i, f) {
  // One speed for the whole part: pieces inside it go, pieces across its edges are cut there
  if (ed.dirtyCuts) return toast("Wait for the preview to update: speed is re-planned for your new cut");
  const [a, b] = edPartPre(i), out = [];
  for (const p of ed.st.speed) {
    if (p.end_s <= a + 1e-3 || p.start_s >= b - 1e-3) { out.push(p); continue; }
    if (p.start_s < a - 0.05) out.push({ ...p, end_s: +a.toFixed(3), _k: ++ed.k });
    if (p.end_s > b + 0.05) out.push({ ...p, start_s: +b.toFixed(3), _k: ++ed.k });
  }
  if (f !== 1) out.push({ type: "speed", start_s: +a.toFixed(3), end_s: +b.toFixed(3), factor: f, owner: "user", _k: ++ed.k });
  ed.st.speed = out.sort((x, y) => x.start_s - y.start_s);
  ed.sel = { kind: "seg", i }; edFlags(); edCommit(`Part ${i + 1} speed ${f}×`); edDraw(); edInspector();
}
function edFocusSpeed() { const b = $("#edpartspeed button.primary") || $("#edpartspeed button"); b?.focus(); b?.scrollIntoView({ block: "nearest" }); }
function edSetFactor(k, f) {
  const p = ed.st.speed[k]; if (!p || !(f > 0)) return;
  if (Math.abs(f - 1) < 0.005) { ed.sel = { kind: "spd", i: k }; ed.multi = []; return edDelete(); } // 1× = no change
  p.factor = Math.round(Math.min(2, Math.max(0.25, f)) * 100) / 100; delete p.freeze;
  edFlags(); edCommit(`Speed ${p.factor}×`); edDraw(); edInspector();
}
function edAddText() {
  const t = Math.min(edNow(), Math.max(0, edTotal() - 0.5));
  ed.st.overlays.push({ text: "Your text", start_s: +t.toFixed(2), end_s: +Math.min(edTotal(), t + 2.5).toFixed(2), style: "plain", y: 0.72, size: 1, color: "", owner: "user", _k: ++ed.k });
  edDraw(); edSelect("txt", ed.st.overlays.length - 1); edCommit("Add text");
  setTimeout(() => { const ta = document.querySelector("#edinspector textarea"); ta && (ta.focus(), ta.select()); }, 30);
}
function edAddMarker(at) {
  const t = at ?? (ed.orig ? null : edNow());
  const src = ed.orig ? (at ?? $("#edvid").currentTime) : edOutToSrc(t);
  if (src == null) return toast("Put the playhead on the Short first");
  ed.st.markers.push({ src_s: +src.toFixed(3), label: `Marker ${ed.st.markers.length + 1}`, _k: ++ed.k });
  edDraw(); edSelect("mk", ed.st.markers.length - 1); edCommit("Add marker");
}
function edSplitAt(t) {
  // Splits the part under time `t` in two; returns the first half's index, or -1 near an edge
  const so = edSegOut(), i = so.findIndex(([a, b]) => t > a + 0.3 && t < b - 0.3);
  if (i < 0) return -1;
  const [a, b] = ed.st.segments[i], cut = +(a + edPre(t) - edPre(so[i][0])).toFixed(3);
  const one = edAudioOf(i), two = edAudioOf(i); delete one.tout; delete two.tin; // the new cut starts plain
  ed.st.segments.splice(i, 1, [a, cut], [cut, b]); ed.st.seg_audio.splice(i, 1, one, two); ed.dirtyCuts = true;
  return i;
}
function edJoinOk(i) {
  // Two neighbours join when the second picks up exactly where the first ends in the recording
  const g = ed.st.segments; return i >= 0 && i + 1 < g.length && Math.abs(g[i][1] - g[i + 1][0]) < 0.02;
}
function edJoin(i) {
  if (!edJoinOk(i)) return toast("Only parts that follow on in the recording can be joined");
  const s = ed.st, au = edAudioOf(i), nx = edAudioOf(i + 1);
  if (nx.tout) au.tout = nx.tout; else delete au.tout;
  s.segments.splice(i, 2, [s.segments[i][0], s.segments[i + 1][1]]); s.seg_audio.splice(i, 2, au); ed.dirtyCuts = true;
  edDraw(); edSelect("seg", i); edCommit(`Join parts ${i + 1} and ${i + 2}`);
}
function edSplit() {
  if (ed.sel?.kind === "snd" && edSndSplit()) return;
  if (ed.sel?.kind === "imp") {
    if (!edImpSplit(ed.sel.i)) toast("Put the playhead inside the selected audio piece to split it");
    return;
  }
  const i = edSplitAt(edNow());
  if (i < 0) return toast("Put the playhead inside a part (not at its edge) to split it");
  edDraw(); edSelect("seg", i + 1); edCommit(`Split part ${i + 1}`);
}
function edTrim(end) {
  // Q drops the part before the playhead, W the part after it
  const t = edNow(), so = edSegOut(), s = ed.st;
  const start = so.find(([a, b]) => t > a + 0.3 && t < b - 0.3)?.[0], i = edSplitAt(t);
  if (i < 0) return toast("Put the playhead inside a part (not at its edge) to trim it");
  const k = end ? i + 1 : i; s.segments.splice(k, 1); s.seg_audio.splice(k, 1);
  ed.sel = null; ed.multi = []; edDraw(); edInspector(); edGoto(end ? t : start); edCommit(end ? "Trim the end" : "Trim the start");
}
function edCutStep(dir) {
  // Up / Down: the previous or next cut between parts
  const t = edNow(), pts = [0, ...edSegOut().map(([, b]) => b)], hit = dir < 0 ? [...pts].reverse().find(x => x < t - 0.05) : pts.find(x => x > t + 0.05);
  edGoto(hit ?? (dir < 0 ? 0 : edTotal() - 0.05)); setTimeout(edTick, 60);
}
function edSelectAll() {
  const n = ed.st.segments.length; if (!n) return;
  ed.sel = { kind: "seg", i: 0 }; ed.multi = Array.from({ length: n - 1 }, (_, j) => ({ kind: "seg", i: j + 1 }));
  edMarkSel(); edInspector(); edDrawText(edNow());
}
let edBoard = null; // what Copy or Cut took: parts (same footage) and texts
function edCopy(cut = false) {
  const items = edSelAll(), s = ed.st, of = k => items.filter(x => x.kind === k).map(x => x.i).sort((a, b) => a - b);
  const segs = of("seg"), txts = of("txt"), fxs = of("fx").filter(i => edFxSpec(s.fx[i].type).shape !== "whole"), stks = of("stk");
  const n = segs.length + txts.length + fxs.length + stks.length;
  if (!n) return toast("Select a part, a text, an effect or a sticker first");
  edBoard = { asset: s.asset_id, segs: segs.map(i => ({ seg: [...s.segments[i]], au: edAudioOf(i) })), txts: txts.map(i => ({ ...s.overlays[i] })),
    fx: fxs.map(i => ({ ...s.fx[i], params: { ...s.fx[i].params } })), stk: stks.map(i => ({ ...s.stickers[i] })) };
  toast(`${cut ? "Cut" : "Copied"} ${n} item${n > 1 ? "s" : ""}`);
  if (cut) edDelete();
}
function edPaste() {
  // Parts go in at the playhead (splitting the part under it); texts start at the playhead
  const b = edBoard, s = ed.st; if (!b) return toast("Copy or cut something first");
  if (b.segs.length && b.asset !== s.asset_id) return toast("Those parts come from another recording");
  const t = edNow(), len = b.segs.reduce((n, x) => n + x.seg[1] - x.seg[0], 0);
  if (edTotal() + len > edMax()) return toast(`That would make the video ${Math.round(edTotal() + len)} s long; the most is ${edMax()} s.`);
  let at = s.segments.length, first = -1;
  if (b.segs.length) {
    const i = edSplitAt(t);
    if (i >= 0) at = i + 1;
    else { const so = edSegOut(), k = so.findIndex(([x, y]) => t < (x + y) / 2); at = k < 0 ? s.segments.length : k; }
    s.segments.splice(at, 0, ...b.segs.map(x => [...x.seg])); s.seg_audio.splice(at, 0, ...b.segs.map(x => ({ ...x.au })));
    ed.dirtyCuts = true; first = at;
  }
  const base = b.txts.length ? Math.min(...b.txts.map(o => o.start_s)) : 0;
  for (const o of b.txts) { const d = o.end_s - o.start_s, a = Math.max(0, t + o.start_s - base); s.overlays.push({ ...o, start_s: +a.toFixed(2), end_s: +(a + d).toFixed(2), owner: "user", _k: ++ed.k }); }
  const sb = (b.stk || []).length ? Math.min(...b.stk.map(o => o.start_s)) : 0, total = edTotal();
  for (const o of b.stk || []) { const d = o.end_s - o.start_s, a = Math.min(Math.max(0, t + o.start_s - sb), Math.max(0, total - d)); s.stickers.push({ ...o, start_s: +a.toFixed(2), end_s: +(a + d).toFixed(2) }); }
  // Effects keep their spacing; they sit on the footage timeline (before speed changes)
  const fxs = (b.fx || []).filter(() => !ed.dirtyCuts);
  if ((b.fx || []).length && ed.dirtyCuts) toast("Effects paste once the preview updates");
  const fb = fxs.length ? Math.min(...fxs.map(o => o.start_s)) : 0, tot = edPreTotal(), at0 = edPre(t);
  for (const o of fxs) { const d = o.end_s - o.start_s, a = Math.min(Math.max(0, at0 + o.start_s - fb), Math.max(0, tot - d)); s.fx.push({ ...o, params: { ...o.params }, start_s: +a.toFixed(3), end_s: +(a + d).toFixed(3), owner: "user", _k: ++ed.k }); }
  if (fxs.length) { s.fx.sort((x, y) => x.start_s - y.start_s || x.type.localeCompare(y.type)); edFlags(); }
  const n = b.segs.length + b.txts.length + (b.stk || []).length + fxs.length;
  ed.sel = null; ed.multi = [];
  edDraw(); if (first >= 0) { edSelect("seg", first); b.segs.slice(1).forEach((_, j) => edToggleSel("seg", first + j + 1)); } else edInspector();
  edDrawText(edNow()); if (fxs.length) edNote();
  edCommit(`Paste ${n} item${n > 1 ? "s" : ""}`);
}
function edDuplicate() {
  // A copy of each selected part right after it (same footage), or of each text right after it
  if (edSelAll().length === 1 && ed.sel?.kind === "fx") return edFxDuplicate(ed.sel.i);
  if (edSelAll().length === 1 && ed.sel?.kind === "stk") return edStkDuplicate(ed.sel.i);
  const items = edSelAll(), s = ed.st, segs = items.filter(x => x.kind === "seg").map(x => x.i).sort((a, b) => b - a), txts = items.filter(x => x.kind === "txt").map(x => x.i);
  if (!segs.length && !txts.length) return toast("Select a part or a text first");
  const total = s.segments.reduce((t, [x, y]) => t + y - x, 0) + segs.reduce((t, i) => t + s.segments[i][1] - s.segments[i][0], 0);
  if (total > edMax()) return toast(`That would make the video ${Math.round(total)} s long; the most is ${edMax()} s.`);
  for (const i of segs) { s.segments.splice(i + 1, 0, [...s.segments[i]]); s.seg_audio.splice(i + 1, 0, edAudioOf(i)); }
  if (segs.length) ed.dirtyCuts = true;
  const end = edTotal();
  for (const i of txts) { const o = s.overlays[i], len = o.end_s - o.start_s, a = Math.min(o.end_s, Math.max(0, end - len)); s.overlays.push({ ...o, start_s: +a.toFixed(2), end_s: +(a + len).toFixed(2), owner: "user", _k: ++ed.k }); }
  ed.sel = null; ed.multi = []; edDraw(); edInspector();
  edCommit(segs.length + txts.length > 1 ? "Duplicate selection" : segs.length ? `Duplicate part ${segs[0] + 1}` : "Duplicate text");
}
function edDelete() {
  const items = edSelAll(), s = ed.st; if (!items.length) return;
  if (items.length === 1 && items[0].kind === "aud") {  // delete the sound only: the part's video stays
    const was = ed.st.seg_audio[items[0].i]?.mute;
    edSetAudio(items[0].i, { mute: true }); ed.pending = `Delete sound of part ${items[0].i + 1}`; edCommit();
    return toast(was ? "That part's sound is already deleted: press M to bring it back" : "Sound deleted: the video stays. Press M to bring it back");
  }
  if (items.length === 1 && items[0].kind === "scr") return edScrClear(items[0].i);
  if (items.length === 1 && items[0].kind === "snd") return edSndDelete(items[0].i);
  if (items.length === 1 && items[0].kind === "xf") return edXfRemove(items[0].i);
  if (items.length === 1 && items[0].kind === "qz") { s.quiet.splice(items[0].i, 1); ed.sel = null; edDraw(); edInspector(); return edCommit("Allow narration again"); }
  if (items.length === 1 && items[0].kind === "vo") {
    const k = items[0].i, ls = edVoiceLines(); ls.splice(k, 1); ed.sel = null; return edVoiceApply(ls, "Delete voice line");
  }
  if (items.length === 1 && items[0].kind === "imp") {
    const i = items[0].i, t = s.tracks?.[i]; if (!t) return;
    s.tracks.splice(i, 1); ed.sel = null; ed.multi = [];
    edDraw(); edInspector(); return edCommit(`Delete ${t.name}`);
  }
  const by = k => items.filter(x => x.kind === k).map(x => x.i).sort((a, b) => b - a);
  const segs = by("seg");
  if (segs.length && segs.length >= s.segments.length) return toast("A Short needs at least one part");
  const name = items.length > 1 ? `Delete ${items.length} items` : { txt: "Delete text", stk: "Delete sticker", seg: `Delete part ${segs[0] + 1}`, spd: "Delete speed change", fx: `Delete ${edFxSpec(s.fx[items[0].i]?.type).label.toLowerCase()}`, mk: "Delete marker", cap: "Delete caption" }[items[0].kind];
  if (!name) return;
  for (const i of by("txt")) s.overlays.splice(i, 1);
  for (const i of by("stk")) s.stickers.splice(i, 1);
  for (const i of segs) { s.segments.splice(i, 1); s.seg_audio.splice(i, 1); }
  for (const i of by("spd")) s.speed.splice(i, 1);
  for (const i of by("fx")) s.fx.splice(i, 1);
  for (const i of by("mk")) s.markers.splice(i, 1);
  for (const i of by("cap")) s.captions.splice(i, 1);
  if (segs.length) ed.dirtyCuts = true;
  ed.sel = null; ed.multi = []; edFlags(); edDraw(); edInspector(); edDrawText(edNow()); edCommit(name);
}

async function edRender(kind, quiet) {
  if (ed.busy) return;
  clearTimeout(ed.autoT); edCommit(); clearTimeout(ed.saveT); ed.busy = true; ed.job = null; ed.kind = kind;
  const startSnap = edSnap(), startKey = edRenderKey(); ed.superseded = false;
  const vid0 = $("#edvid"), wasPlaying = kind === "draft" && !!vid0 && !vid0.paused;
  ed.noLock = kind === "draft";  // a preview update runs behind the editor; only an export locks it
  const label = kind === "draft" ? "Updating preview" : "Exporting";
  const stop = () => `<button class="small ghost" onclick="edCancelRender()">Cancel</button>`;
  edPrevUI("busy", `<span class="spin"></span> ${label}…`, stop());
  try {
    const full = localStorage.getItem("sphura_preview") === "full", body = { render: kind, full, solo: kind === "draft" ? ed.solo || null : null };
    if (!quiet) Object.assign(body, edBody(ed.st), { base_version: ed.st.version });
    const r = await api(`/v1/clips/${ed.st.id}/editor`, { method: "PUT", body });
    ed.job = r.job_id; if (ed.exportNext) edCancelRender();
    let t0 = null;
    let etaStage = "";
    const eta = (p, stage) => {
      if (stage !== etaStage) { etaStage = stage; t0 = null; }
      // Time left from the pace so far, once the render itself is under way
      if (!(p > (stage === "upscale" ? 0.002 : 0.04))) return ""; t0 ??= [Date.now(), p];
      const [ts, p0] = t0, rate = (p - p0) / ((Date.now() - ts) / 1000); if (!(rate > 0) || Date.now() - ts < 3000) return "";
      const left = Math.round((1 - p) / rate); return left < 60 ? ` · about ${Math.max(5, Math.ceil(left / 5) * 5)} s left` : ` · about ${Math.round(left / 60)} min left`;
    };
    for (let n = 0; ; n++) {
      await new Promise(res => setTimeout(res, n < 16 ? 250 : 800));  // quick jobs (sound, splits) show up at once
      const j = await api(`/v1/jobs/${r.job_id}`);
      if (!$("#edstatus")) return;
      const sr = kind === "final" && ed.st.super_res?.on;
      edPrevUI("busy", `<span class="spin"></span> ${j.status === "queued" ? `${label}: waiting for other work to finish` : sr && !j.stage ? "Starting the AI upscale…"
        : j.stage === "reframe" ? "Framing the camera for the new cut"
        : `${j.stage === "upscale" ? "Upscaling with AI" : label} ${Math.round((j.progress || 0) * 100)}%${["render", "upscale"].includes(j.stage) ? eta(j.progress, j.stage) : ""}`}`, stop());
      // Newer edits make this render outdated: stop it early once they pause, else drop its result
      if (kind === "draft" && !ed.superseded && edRenderKey() !== startKey && Date.now() - (ed.editAt || 0) > 1500 && (j.progress || 0) < 0.85) { ed.superseded = true; edCancelRender(); }
      if (j.status === "succeeded") break;
      if (j.status === "cancelled") throw Object.assign(new Error("Cancelled"), { cancelled: true });
      if (j.status === "failed") throw new Error(j.error || "the render failed");
    }
    if (kind === "draft" && edRenderKey() !== startKey) throw Object.assign(new Error("Outdated"), { cancelled: true, outdated: true });
    const keepSel = ed.sel, t = edNow(), sl = $("#edtl")?.scrollLeft || 0;
    edCommit(); // edits made while it rendered stay on top of the saved state
    const local = edSnap() !== startSnap ? JSON.parse(edSnap()) : null;
    ed.st = edDefaults(await api(`/v1/clips/${ed.st.id}/editor`)); ed.sel = keepSel; ed.multi = []; ed.dirty = false; ed.saveError = null;
    edKeys(); const server = edSnap();
    if (local) for (const k of ED_KEYS) ed.st[k] = local[k];
    ed.base = edSnap(); ed.saved = server; ed.rendered = ed.st.draft_fresh || kind === "final" ? server : null; edFlags();
    if (!edSelValid(ed.sel)) ed.sel = null;
    ed.audioKey = null; ed.busy = false; ed.job = null; // cuts, speed and music may have changed
    if (kind === "draft") ed.prevSolo = body.solo;
    if (kind === "final") toast("Exported to your Shorts folder");
    renderEditor(); $("#edtl").scrollLeft = sl;
    const note = ed.st.replan_note && ed.st.replan_note !== ed.lastNote ? (ed.lastNote = ed.st.replan_note) : "";
    edPrevUI("", esc(note || (kind === "final" ? "Exported to your Shorts folder" : `Preview updated${full ? " (full quality)" : ""}${edSoloNote()}`)));
    const v = $("#edvid");
    v.onloadeddata = () => { v.currentTime = Math.min(t, ed.st.duration); edTick(); if (wasPlaying) v.play().then(() => edTick()).catch(() => {}); };
    if (local) { edQueueSave(); edNote(); }
  } catch (e) {
    ed.busy = false;
    // A cancelled render still saved the edits, so take the new version or the next save conflicts
    if (e.cancelled && (ed.job || e.outdated)) try { ed.st.version = (await api(`/v1/clips/${ed.st.id}/editor`)).version; ed.saved = startSnap; if (edSnap() !== startSnap) edQueueSave(); } catch { /* next save reports it */ }
    if (/another tab/.test(e.message)) { ed.conflict = true; edSaveUI(`<span class="err">Changed in another tab or window.</span> <button class="small" onclick="openEditor('${ed.st.id}')">Reload</button>`); }
    if (e.cancelled && kind === "draft" && (ed.superseded || e.outdated)) { ed.superseded = false; edPrevUI("stale", "Updating preview…"); setTimeout(() => { edNote(); edAutoQueue(true); }, 0); }
    else if (e.cancelled) edPrevUI("stale", kind === "final" ? "Export cancelled" : "Cancelled: the preview is out of date", `<button class="small ghost" onclick="edRender('${kind}')">${kind === "final" ? "Export again" : "Update now"}</button>`);
    else edPrevUI("err", `Couldn't ${kind === "final" ? "export" : "update the preview"}: ${esc(e.message)}`, `<button class="small ghost" onclick="edRender('${kind}')">Try again</button>`);
  } finally {
    if (ed) { ed.busy = false; ed.job = null; ed.kind = null; ed.noLock = false; ed.prevLock = false; edLockSync(); }
    if (ed?.exportNext) { ed.exportNext = false; edRender("final"); }
  }
}
function edPublish() {
  // Publishing uploads the exported file, so unsaved edits are saved first
  if (ed.dirty) edSave();
  pbOpen("clip", ed.st.id);
}
function edExport() {
  // A preview render gives way to Export: cancel it, then export once it stops
  edExportPanel(false);
  if (!ed.busy) return edRender("final");
  if (ed.kind !== "draft" || ed.exportNext) return;
  ed.exportNext = true; edPrevUI("busy", `<span class="spin"></span> Stopping the preview to export…`);
  if (ed.job) edCancelRender();
}
async function edCancelRender() {
  if (!ed?.job) return;
  try { await api(`/v1/jobs/${ed.job}/cancel`, { method: "POST" }); } catch (e) { toast(e.message); }
}
async function edExportFolder() {
  try {
    const r = await api(`/v1/clips/${ed.st.id}/export-folder`, { method: "POST", body: {} });
    if (r.folder) { ed.st.export_dir = r.folder; edExportPanel(true); }
  } catch (e) { toast(e.message); }
}
function edExportPanel(open) {
  // Quality and destination sit next to Export; the panel closes on Esc or an outside click
  const p = $("#edexp"), b = $("#edexpbtn"); if (!p) return;
  const show = open ?? p.hidden; p.hidden = !show; b.setAttribute("aria-expanded", show);
  if (!show) return;
  const s = ed.st, opts = [["1080p60", "1080p, up to 60 fps", "Best"], ["1080p30", "1080p, 30 fps", "Smaller file"], ["720p", "720p, 30 fps", "Fastest"]];
  p.innerHTML = `<h2>Export the Short</h2><div class="small muted">Full quality with effects, music and captions. The video and a .txt with its title, description and hashtags go to:</div>
    <div class="edexpdir" title="${esc(s.export_dir || "")}"><span>${esc(s.export_dir || "your Shorts folder")}</span><button class="small ghost" onclick="edExportFolder()">Change</button>${s.export_dir ? `<button class="small ghost" onclick="openFolder(ed.st.export_dir)">${ic("folder")} Open</button>` : ""}</div>
    <div id="srexp">${srExportRow()}</div>
    ${srCfg().on && SR.info?.ready ? "" : `<div class="edrow"><label for="edexpq">Quality</label><select id="edexpq" class="grow" onchange="ed.st.export_preset=this.value;ed.pending='Change export quality';edCommit()">
      ${opts.map(([k, l, n]) => `<option value="${k}" ${k === s.export_preset ? "selected" : ""}>${l} · ${n}</option>`).join("")}</select></div>`}
    ${ed.kind === "final" ? `<div class="edhint">Already exporting.</div>` : ed.busy ? `<div class="edhint">The preview update in progress stops so the export can start.</div>` : ""}
    <div class="row"><button class="ghost" onclick="edExportPanel(false)">Close</button><button class="primary" ${ed.kind === "final" ? "disabled" : ""} onclick="edExport()">${ic("export")} Export</button></div>`;
  p.onkeydown = e => { if (e.key === "Escape") { edExportPanel(false); $("#edexpbtn").focus(); } e.stopPropagation(); };
  p.querySelector("select, button.primary")?.focus();
  srLoad();
}
document.addEventListener("pointerdown", e => { if (!e.target.closest?.("#edexp, #edexpbtn")) { const p = $("#edexp"); if (p && !p.hidden) edExportPanel(false); } });

// ---------- Keyboard ----------
document.addEventListener("keydown", e => {
  if (!ed || !$("#edtl") || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
  if (e.target.closest?.("#edmenu, #edhelpdlg, #srdlg")) return;
  if (ed.lock) return;  // locked (export or blocking work): no edits
  const mod = e.ctrlKey || e.metaKey, k = e.key;
  if (mod && (k === "z" || k === "Z")) { e.preventDefault(); e.shiftKey ? edRedo() : edUndo(); return; }
  if (mod && (k === "y" || k === "Y")) { e.preventDefault(); edRedo(); return; }
  if ((e.shiftKey && k === "F10") || k === "ContextMenu") { e.preventDefault(); edMenuKey(); return; }
  if (mod && !e.altKey && !ed.orig && (k === "b" || k === "B")) { e.preventDefault(); edSplit(); return; }
  if (mod && !e.altKey && !ed.orig && "acxv".includes(k.toLowerCase()) && k.length === 1) { e.preventDefault(); if (k.toLowerCase() === "a") return edSelectAll(); k.toLowerCase() === "v" ? edPaste() : edCopy(k.toLowerCase() === "x"); return; }
  if (mod || e.altKey) return;
  const act = {
    " ": edPlay, Delete: edDelete, Backspace: edDelete, s: edSplit, j: () => edJKL("j"), k: () => edJKL("k"), l: () => edJKL("l"),
    ArrowLeft: () => edStep(e.shiftKey ? -1 : -ED_FRAME), ArrowRight: () => edStep(e.shiftKey ? 1 : ED_FRAME),
    Home: () => { edRev(false); ed.orig ? $("#edvid").currentTime = 0 : edGoto(0); setTimeout(edTick, 60); },
    End: () => { edRev(false); ed.orig ? $("#edvid").currentTime = ed.st.source_duration - 0.1 : edGoto(edTotal() - 0.05); setTimeout(edTick, 60); },
    "+": () => edZoomAt((ed.orig ? ed.spps : ed.pps) * 1.25), "=": () => edZoomAt((ed.orig ? ed.spps : ed.pps) * 1.25), "-": () => edZoomAt((ed.orig ? ed.spps : ed.pps) / 1.25),
    q: () => edTrim(false), w: () => edTrim(true), ArrowUp: () => edCutStep(-1), ArrowDown: () => edCutStep(1),
    z: edFitZoom, d: edDuplicate, m: edMute, b: () => edAddMarker(), "?": edHelp,
    Escape: () => { edSelect(null); if (ed.orig) { edSetMarks(null, null); edDraw(); edInspector(); } },
    i: () => edMark(0), o: () => edMark(1),
  }[k.length === 1 ? k.toLowerCase() : k] || (e.code === "Space" ? edPlay : null);
  if (!act || (ed.orig && "sdmqw".includes(k.toLowerCase()) && k.length === 1)) return;
  e.preventDefault(); act();
});


// ---------- Layout canvas: crop parts of the recording and place them on the Short ----------
// Each layer is a crop of the recording (src) placed on the Short (dst), later layers on top.
// Exports and the preview render bake it with FFmpeg; here the two sides are edited on a still.
const CV_COLORS = ["#4da3ff", "#ff7a59", "#7bd88f", "#d28bff", "#ffd24d", "#5ee0e0"], CV_MIN = 0.04, CV_MAX_LAYERS = 6;
function edCvAspects() { const s = ed.st; return { src: s.src_aspect || 16 / 9, out: s.out_w / (s.video_h || s.out_h) }; }
function edCvPresets() {
  const { src, out } = edCvAspects(), w = Math.min(1, out / src), cx = (1 - w) / 2;
  return [
    ["Game fills the Short", [{ src: [cx, 0, w, 1], dst: [0, 0, 1, 1] }]],
    ["Game on top, camera below", [{ src: [Math.min(Math.max(0.5 - w * 0.62 / 2, 0), 1 - w * 0.62), 0, w * 0.62, 1], dst: [0, 0, 1, 0.62] },
      { src: [0.7, 0.58, 0.3, 0.42], dst: [0.04, 0.66, 0.92, 0.3] }]],
    ["Two halves stacked", [{ src: [0, 0, 0.5, 1], dst: [0, 0, 1, 0.5] }, { src: [0.5, 0, 0.5, 1], dst: [0, 0.5, 1, 0.5] }]],
  ];
}
function edCanvasBox() {
  const s = ed.st, c = s.canvas; if (s.out_w > s.out_h) return "";
  const n = c.layers.length;
  return `<div class="sect"><h2>Layout canvas</h2>
    <label class="small" style="display:block"><input type="checkbox" ${c.on ? "checked" : ""} ${n ? "" : "disabled"} onchange="edCvSet({on:this.checked},'Custom layout')"> Use my own layout</label>
    <div class="row" style="margin-top:6px">${edCvPresets().map(([l], i) => `<button onclick="edCvPreset(${i})">${esc(l)}</button>`).join("")}</div>
    <div class="row" style="margin-top:6px"><button onclick="edCvOpen()">${n ? "Edit the layout" : "Build a layout"}</button></div>
    <div class="edhint">${c.on ? `${n} layer${n === 1 ? "" : "s"}: crop parts of the recording and place them on the Short. The preview re-renders after you change it.` : "Crop parts of the recording and drag them where you want on the Short, like the game on top and your camera below."}</div></div>`;
}
function edCvSet(ch, name) {
  ed.st.canvas = { ...ed.st.canvas, ...ch }; ed.pending = name || "Edit layout"; edFlags(); edCommit(name || "Edit layout"); edNote();
  if ($("#edcvx")) edCvDraw(); else edInspector();
}
function edCvPreset(i) {
  edCvSet({ on: true, layers: edCvPresets()[i][1].map(l => ({ src: [...l.src], dst: [...l.dst] })) }, "Layout preset"); ed.cvSel = 0;
}
function edCvOpen() {
  if ($("#edcvx")) return; $("#edvid")?.pause();
  const s = ed.st, t = Math.min(Math.max(edPreToSrc(edNow()), s.segments[0][0]), s.segments.at(-1)[1] - 0.1);
  ed.cvImg = `/v1/clips/${s.id}/frame.jpg?t=${t.toFixed(1)}&w=960`; ed.cvSel = ed.cvSel ?? 0;
  if (!s.canvas.layers.length) edCvSet({ layers: edCvPresets()[1][1].map(l => ({ src: [...l.src], dst: [...l.dst] })), on: true }, "Build layout");
  const box = document.createElement("div"); box.id = "edcvx"; box.className = "edcvx"; box.setAttribute("role", "dialog"); box.setAttribute("aria-label", "Layout canvas");
  box.onkeydown = e => { if (e.key === "Escape") { e.stopPropagation(); edCvClose(); } };
  document.body.appendChild(box); edCvDraw(); box.querySelector("button")?.focus();
}
function edCvClose() { $("#edcvx")?.remove(); edInspector(); }
function edCvRectHtml(l, i, side) {
  const { src, out } = edCvAspects(), r = l[side], sel = ed.cvSel === i, col = CV_COLORS[i % CV_COLORS.length];
  let inner = "";
  if (side === "dst") {
    // The crop shown as the Short will show it: cover-fit inside the placement box
    const [sx, sy, sw, sh] = l.src, da = (r[2] * out) / r[3], ca = (sw * src) / sh;
    const vw = ca > da ? sh * da / src : sw, vh = ca > da ? sh : sw * src / da, vx = sx + (sw - vw) / 2, vy = sy + (sh - vh) / 2;
    inner = `<img src="${ed.cvImg}" alt="" draggable="false" style="width:${100 / vw}%;height:${100 / vh}%;left:${-vx / vw * 100}%;top:${-vy / vh * 100}%">`;
  }
  return `<div class="cvrect ${sel ? "sel" : ""} ${side}" data-i="${i}" data-side="${side}" tabindex="0" style="left:${r[0] * 100}%;top:${r[1] * 100}%;width:${r[2] * 100}%;height:${r[3] * 100}%;--c:${col}"
    role="group" aria-label="Layer ${i + 1} ${side === "src" ? "crop" : "placement"}">${inner}<b>${i + 1}</b><i class="cvh" data-i="${i}" data-side="${side}"></i></div>`;
}
function edCvDraw() {
  const box = $("#edcvx"); if (!box) return;
  const c = ed.st.canvas, A = edCvAspects();
  box.innerHTML = `<div class="edcvhd"><b>Layout canvas</b>
      <span class="row">${edCvPresets().map(([l], i) => `<button class="small" onclick="edCvPreset(${i})">${esc(l)}</button>`).join("")}</span>
      <span class="grow"></span><button class="primary" onclick="edCvClose()">Done</button></div>
    <div class="edcvbody">
      <div class="edcvpane"><div class="edcvlab">The recording: drag a box over what to keep</div>
        <div class="edcvfr" id="edcvsrc" style="--ar:${A.src}"><img src="${ed.cvImg}" alt="The recording" draggable="false">${c.layers.map((l, i) => edCvRectHtml(l, i, "src")).join("")}</div></div>
      <div class="edcvpane narrow"><div class="edcvlab">The Short: drag each piece where it goes</div>
        <div class="edcvfr" id="edcvdst" style="--ar:${A.out}"><div class="edcvbg"><img src="${ed.cvImg}" alt="" draggable="false"></div>${c.layers.map((l, i) => edCvRectHtml(l, i, "dst")).join("")}</div></div>
      <div class="edcvlist"><div class="edcvlab">Layers (the last one is on top)</div>
        ${c.layers.map((l, i) => `<div class="cvrow ${ed.cvSel === i ? "sel" : ""}"><button class="cvsel" style="--c:${CV_COLORS[i % CV_COLORS.length]}" onclick="ed.cvSel=${i};edCvDraw()">Layer ${i + 1}</button>
          <button class="small ghost" aria-label="Move layer ${i + 1} down" ${i ? "" : "disabled"} onclick="edCvMove(${i},-1)">↓</button>
          <button class="small ghost" aria-label="Move layer ${i + 1} up" ${i < c.layers.length - 1 ? "" : "disabled"} onclick="edCvMove(${i},1)">↑</button>
          <button class="small ghost" aria-label="Remove layer ${i + 1}" onclick="edCvRemove(${i})">Remove</button></div>`).join("")}
        <button class="small" ${c.layers.length >= CV_MAX_LAYERS ? "disabled" : ""} onclick="edCvAdd()">Add a layer</button>
        <div class="edhint">Arrow keys nudge the selected box; hold Shift to resize it.</div></div></div>`;
  for (const el of box.querySelectorAll(".cvrect")) {
    el.onpointerdown = e => edCvDrag(e, +el.dataset.i, el.dataset.side, e.target.classList.contains("cvh"));
    el.onkeydown = e => edCvKey(e, +el.dataset.i, el.dataset.side);
  }
}
function edCvDrag(e, i, side, resize) {
  e.preventDefault(); e.stopPropagation(); ed.cvSel = i;
  const pane = $(side === "src" ? "#edcvsrc" : "#edcvdst"), r = pane.getBoundingClientRect(), l = ed.st.canvas.layers[i], o = [...l[side]];
  const x0 = e.clientX, y0 = e.clientY; let moved = false;
  const move = m => {
    const dx = (m.clientX - x0) / r.width, dy = (m.clientY - y0) / r.height; moved = true;
    const n = resize ? [o[0], o[1], Math.min(Math.max(o[2] + dx, CV_MIN), 1 - o[0]), Math.min(Math.max(o[3] + dy, CV_MIN), 1 - o[1])]
      : [Math.min(Math.max(o[0] + dx, 0), 1 - o[2]), Math.min(Math.max(o[1] + dy, 0), 1 - o[3]), o[2], o[3]];
    l[side] = n.map(v => +v.toFixed(4));
    edCvDraw(); pane.querySelector(`.cvrect[data-i="${i}"]`)?.focus?.({ preventScroll: true });
  };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); ed.pending = "Edit layout"; edFlags(); edCommit(`Edit layout layer ${i + 1}`); edNote(); if (!moved) edCvDraw(); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
  edCvDraw();
}
function edCvKey(e, i, side) {
  const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key]; if (!d) return;
  e.preventDefault(); e.stopPropagation(); ed.cvSel = i;
  const l = ed.st.canvas.layers[i], r = [...l[side]], st = 0.01;
  if (e.shiftKey) { r[2] = Math.min(Math.max(r[2] + d[0] * st, CV_MIN), 1 - r[0]); r[3] = Math.min(Math.max(r[3] + d[1] * st, CV_MIN), 1 - r[1]); }
  else { r[0] = Math.min(Math.max(r[0] + d[0] * st, 0), 1 - r[2]); r[1] = Math.min(Math.max(r[1] + d[1] * st, 0), 1 - r[3]); }
  l[side] = r.map(v => +v.toFixed(4)); ed.pending = "Edit layout"; edFlags(); edCommit(`Edit layout layer ${i + 1}`); edNote(); edCvDraw();
  $("#edcvx")?.querySelector(`.cvrect.${side}[data-i="${i}"]`)?.focus({ preventScroll: true });
}
function edCvAdd() {
  const c = ed.st.canvas; if (c.layers.length >= CV_MAX_LAYERS) return;
  edCvSet({ on: true, layers: [...c.layers, { src: [0.25, 0.25, 0.5, 0.5], dst: [0.1, 0.35, 0.8, 0.3] }] }, "Add layer"); ed.cvSel = ed.st.canvas.layers.length - 1; edCvDraw();
}
function edCvRemove(i) {
  const layers = ed.st.canvas.layers.filter((_, k) => k !== i);
  edCvSet({ layers, on: ed.st.canvas.on && layers.length > 0 }, "Remove layer"); ed.cvSel = Math.min(ed.cvSel ?? 0, Math.max(layers.length - 1, 0)); edCvDraw();
}
function edCvMove(i, d) {
  const layers = [...ed.st.canvas.layers], j = i + d; if (j < 0 || j >= layers.length) return;
  [layers[i], layers[j]] = [layers[j], layers[i]]; ed.cvSel = j; edCvSet({ layers }, "Reorder layers"); edCvDraw();
}

// ---------- Split screen: a second recording (say another game) stacked under the Short ----------
async function edSplitVideos() {
  if (ed.vids) return ed.vids;
  try {
    const ps = await api("/v1/projects"), all = await Promise.all(ps.map(p => api(`/v1/projects/${p.id}/assets`).catch(() => [])));
    ed.vids = all.flat().filter(a => a.media_info && a.media_info.duration_s > 1).map(a => ({ id: a.id, name: a.original_name, dur: a.media_info.duration_s }));
  } catch { ed.vids = []; }
  return ed.vids;
}
function edSplitBox() {
  const s = ed.st, c = s.split; if (s.out_w > s.out_h) return "";
  if (!ed.vids) edSplitVideos().then(() => { if (ed.st === s) edInspector(); });
  const v = (ed.vids || []).find(x => x.id === c.asset_id), mm = t => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
  const opts = (ed.vids || []).map(x => `<option value="${x.id}" ${x.id === c.asset_id ? "selected" : ""}>${esc(x.name)}</option>`).join("");
  return `<div class="sect"><h2>Split screen</h2>
    <label class="small" style="display:block"><input type="checkbox" ${c.on ? "checked" : ""} ${c.asset_id ? "" : "disabled"} onchange="edSplitSet({on:this.checked},'Split screen')"> Show a second video under the Short</label>
    <select style="width:100%;margin-top:6px" onchange="edSplitPick(this.value)"><option value="">${ed.vids ? "Pick a video…" : "Loading…"}</option>${opts}</select>
    ${v ? `<div class="row" style="margin-top:6px"><label class="small">From (s) <input type="number" min="0" max="${Math.floor(v.dur)}" step="1" value="${Math.round(c.start_s)}" style="width:80px" onchange="edSplitSet({start_s:+this.value,end_s:Math.min(+this.value+60,${Math.floor(v.dur)})},'Split start')"></label>
      <span class="small">${mm(c.start_s)} of ${mm(v.dur)}</span></div>
    ${c.on ? edSplitCrop(c) : ""}
    <label class="small" style="display:block;margin-top:6px">Your footage's share <input type="range" min="30" max="70" value="${Math.round(c.ratio * 100)}" onchange="edSplitSet({ratio:this.value/100},'Split size')"> ${Math.round(c.ratio * 100)}%</label>` : ""}
    <div class="edhint">${c.on ? "The second video plays muted below your footage. The preview re-renders after you change it." : "Stack another recording under this one, like a second game to compare."}</div></div>`;
}
function edSplitHandle() {
  const s = ed.st, c = s.split; if (!c?.on || s.out_w > s.out_h || ed.orig) return "";
  const y = ((s.out_h - s.video_h) + c.ratio * s.video_h) / s.out_h;
  return `<div class="edsph" style="top:${(y * 100).toFixed(2)}%" title="Drag to resize the two videos"></div>`;
}
function edDragSplit(ev) {
  ev.preventDefault(); ev.stopPropagation();
  const s = ed.st, fr = $("#edframe").getBoundingClientRect();
  const at = e => Math.round(Math.min(0.7, Math.max(0.3, ((e.clientY - fr.top) / fr.height * s.out_h - (s.out_h - s.video_h)) / s.video_h)) * 100) / 100;
  const move = e => { const r = at(e); s.split = { ...s.split, ratio: r }; const h = $("#edtext .edsph"); if (h) h.style.top = ((s.out_h - s.video_h + r * s.video_h) / s.out_h * 100) + "%"; };
  const up = e => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); edSplitSet({ ratio: at(e) }, "Resize the second video"); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}
function edSplitCrop(c) {
  // What shows of the second video: its own crop, else the automatic one (a stream's game rows)
  const k = c.crop || (c.rows ? [0, c.rows[0], 1, c.rows[1]] : [0, 0, 1, 1]);
  const sl = (i, lab, inv) => `<label class="small" style="display:block">${lab} <input type="range" min="0" max="70" value="${Math.round((inv ? 1 - k[i] : k[i]) * 100)}" oninput="edSplitCropSet(${i},this.value)" aria-label="Crop ${lab}"> <span>${Math.round((inv ? 1 - k[i] : k[i]) * 100)}%</span></label>`;
  return `<div class="edhint" style="margin-top:8px"><b>Crop the second video</b> (hide a face camera or the edges)</div>${sl(1, "Top")}${sl(3, "Bottom", true)}${sl(0, "Left")}${sl(2, "Right", true)}
    <div class="row" style="margin-top:4px"><button class="small ghost" onclick="edSplitSet({crop:null},'Reset crop')">Automatic crop</button></div>`;
}
function edSplitCropSet(i, v) {
  const c = ed.st.split, k = [...(c.crop || (c.rows ? [0, c.rows[0], 1, c.rows[1]] : [0, 0, 1, 1]))];
  k[i] = i < 2 ? +v / 100 : 1 - +v / 100;
  clearTimeout(ed.cropT); ed.st.split = { ...c, crop: k }; ed.pending = "Crop the second video"; edFlags();
  ed.cropT = setTimeout(() => { edCommit("Crop the second video"); edNote(); edInspector(); }, 250);
}
function edSplitSet(ch, name) {
  ed.st.split = { ...ed.st.split, ...ch }; ed.pending = name; edFlags(); edCommit(name); edNote(); edInspector();
}
function edSplitPick(id) {
  const v = (ed.vids || []).find(x => x.id === id);
  edSplitSet(v ? { asset_id: id, name: v.name, start_s: 0, end_s: Math.min(60, Math.floor(v.dur)), on: true } : { asset_id: "", on: false }, "Pick split video");
}

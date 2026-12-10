// SPHURA editor: colour grade, game-audio enhancement and keyframed motion.
// The grade and the audio clean-up are rendered by FFmpeg in the preview and the export
// (looks.py, enhance.py); the before/after still is graded by the same filters. Motion is
// drawn live on the preview with the same curves as the export (keyframes.py), like text.

// ---------- colour ----------
function edColorTab() {
  const s = ed.st, sp = s.color_spec || { sliders: [], presets: [] }, c = s.color || {};
  const src = edOutToSrc(edNow()) ?? (s.segments[0] || [0])[0];
  ed.gradeAt = src;
  const pre = sp.presets.map(p => `<button class="${(c.preset || "none") === p.key ? "on" : ""}" aria-pressed="${(c.preset || "none") === p.key}" onclick="edColorPreset('${p.key}')">${esc(p.label)}</button>`).join("");
  const sl = sp.sliders.map(x => { const v = c[x.key] ?? x.neutral;
    return `<div class="edrow"><label style="width:84px">${esc(x.label)}</label><input type="range" min="${x.lo}" max="${x.hi}" step="0.01" value="${v}" aria-label="${esc(x.label)}"
      oninput="edColorSet('${x.key}',+this.value);this.nextElementSibling.textContent=(+this.value).toFixed(2)" ondblclick="edColorSet('${x.key}',${x.neutral});edInspector()"><span class="val">${(+v).toFixed(2)}</span></div>`; }).join("");
  return `<div class="sect"><h2>Colour grade</h2>
    <div class="grbox"><figure><img id="grbefore" alt="Before" src="/v1/clips/${s.id}/frame.jpg?t=${src}&w=640"><figcaption>Before</figcaption></figure>
      <figure><img id="grafter" alt="After" src="${edGradeUrl()}"><figcaption>After</figcaption></figure></div>
    <div class="edhint">The frame at the playhead, graded by the same filters as the export.</div>
    <div class="grpres" role="group" aria-label="Looks">${pre}</div>
    ${c.preset ? `<div class="edrow"><label style="width:84px">Amount</label><input type="range" min="0" max="1" step="0.01" value="${c.amount ?? 1}" aria-label="Look amount" oninput="edColorSet('amount',+this.value);this.nextElementSibling.textContent=Math.round(this.value*100)+'%'"><span class="val">${Math.round((c.amount ?? 1) * 100)}%</span></div>` : ""}
    ${sl}
    <div class="row" style="margin-top:8px"><button onclick="edColorReset()" ${Object.keys(c).length ? "" : "disabled"}>Reset grade</button><span class="small faint grow">Double-click a slider to reset it.</span></div></div>`;
}
function edGradeUrl() { return `/v1/clips/${ed.st.id}/graded.jpg?t=${ed.gradeAt ?? 0}&c=${encodeURIComponent(JSON.stringify(ed.st.color || {}))}`; }
function edGradeRefresh() {
  clearTimeout(ed.gradeT);
  ed.gradeT = setTimeout(() => { const im = $("#grafter"); if (im) im.src = edGradeUrl(); }, 180);
}
function edColorPreset(k) {
  const c = { ...(ed.st.color || {}) };
  if (k === "none") { delete c.preset; delete c.amount; } else { c.preset = k; c.amount ??= 1; }
  ed.st.color = c; ed.pending = "Change look"; edFlags(); edCommit(); edInspector();
}
function edColorSet(k, v) {
  ed.st.color = { ...(ed.st.color || {}), [k]: v }; ed.pending = "Colour grade"; edFlags(); edGradeRefresh();
}
function edColorReset() { ed.st.color = {}; ed.pending = "Reset grade"; edFlags(); edCommit(); edInspector(); }

// ---------- game audio enhancement (shown in the Audio tab) ----------
function edEnhanceBox() {
  const s = ed.st, sp = s.enhance_spec || { sliders: [], targets: [] }, e = s.enhance || {};
  const sl = sp.sliders.map(x => { const v = e[x.key] ?? x.neutral;
    return `<div class="edrow"><label style="width:96px">${esc(x.label)}</label><input type="range" min="${x.lo}" max="${x.hi}" step="0.05" value="${v}" aria-label="${esc(x.label)}"
      oninput="edEnhSet('${x.key}',+this.value);this.nextElementSibling.textContent=Math.round(this.value*100)+'%'"><span class="val">${Math.round(v * 100)}%</span></div>`; }).join("");
  const tg = e.target || sp.default_target;
  return `<div class="sect"><h2>Enhance game audio</h2>${sl}
    <div class="edrow"><label style="width:96px">Loudness</label><select aria-label="Loudness target" onchange="edEnhSet('target',this.value);edCommit()">${sp.targets.map(t => `<option value="${t.key}" ${t.key === tg ? "selected" : ""}>${esc(t.label)}</option>`).join("")}</select></div>
    <div class="edhint">Noise removal, clarity, bass and compression run on the game sound in the preview and the export; the whole mix is then matched to the loudness target.</div></div>`;
}
function edEnhSet(k, v) { ed.st.enhance = { ...(ed.st.enhance || {}), [k]: v }; ed.pending = "Enhance audio"; edFlags(); }

// ---------- keyframed motion ----------
const ED_KF_SPRING = { t: 1.2, z: 0.5, w0: 10 };
function edEase(name, p) {
  p = Math.min(Math.max(p, 0), 1);
  if (name === "ease_in") return p ** 3;
  if (name === "ease_out") return 1 - (1 - p) ** 3;
  if (name === "ease_in_out") return p < 0.5 ? 4 * p ** 3 : 1 - (2 - 2 * p) ** 3 / 2;
  if (name === "spring") {
    const sp = ed.st.motion_spec?.spring || ED_KF_SPRING, t = p * sp.t, wd = sp.w0 * Math.sqrt(1 - sp.z * sp.z);
    return 1 - Math.exp(-sp.z * sp.w0 * t) * (Math.cos(wd * t) + sp.z * sp.w0 / wd * Math.sin(wd * t));
  }
  if (name === "hold") return p >= 1 ? 1 : 0;
  return p;
}
function edKfProp(k) { return (ed.st.motion_spec?.props || []).find(p => p.key === k) || { key: k, neutral: k === "scale" ? 1 : 0, lo: -1, hi: 3 }; }
function edKfValue(prop, t) {
  const keys = ed.st.motion?.[prop] || [], n = edKfProp(prop).neutral;
  if (!keys.length) return n;
  if (t <= keys[0].t) return keys[0].v;
  for (let i = 0; i + 1 < keys.length; i++) {
    const a = keys[i], b = keys[i + 1];
    if (t < b.t) return a.v + (b.v - a.v) * edEase(a.ease, (t - a.t) / Math.max(b.t - a.t, 1e-6));
  }
  return keys[keys.length - 1].v;
}
function edMotionDraw(t) {
  // The export zooms, turns and pans the picture before text and stickers; so does this
  const v = $("#edvid"); if (!v || !ed) return;
  const m = ed.st.motion || {};
  if (ed.orig || ed.live || !Object.values(m).some(l => l && l.length)) { if (v.style.transform) v.style.transform = ""; return; }
  t ??= edNow();
  const r = edKfValue("rotation", t), a = r * Math.PI / 180, fr = v.getBoundingClientRect();
  const W = v.offsetWidth || fr.width, H = v.offsetHeight || fr.height, long = Math.max(W, H) / Math.max(1, Math.min(W, H));
  let s = edKfValue("scale", t);
  if (Math.abs(r) > 1e-3) s = Math.max(s, Math.cos(a) + long * Math.abs(Math.sin(a)));
  const x = edKfValue("x", t), y = edKfValue("y", t);
  // Crop offset in the export: (iw-ow)/2*(1+x), i.e. the picture moves by -(s-1)/2*x of the frame
  v.style.transformOrigin = "50% 50%";
  v.style.transform = `translate(${(-(s - 1) / 2 * x * 100).toFixed(3)}%, ${(-(s - 1) / 2 * y * 100).toFixed(3)}%) rotate(${r.toFixed(3)}deg) scale(${s.toFixed(4)})`;
}
function edKfAt(prop, t) { return (ed.st.motion?.[prop] || []).findIndex(k => Math.abs(k.t - t) < 0.05); }
function edKfSet(prop, val, label) {
  const t = +edNow().toFixed(3), keys = [...(ed.st.motion?.[prop] || [])], i = edKfAt(prop, t);
  if (i >= 0) keys[i] = { ...keys[i], v: val };
  else { keys.push({ t, v: val, ease: "ease_in_out" }); keys.sort((a, b) => a.t - b.t); }
  ed.st.motion = { ...(ed.st.motion || {}), [prop]: keys }; ed.pending = label || "Keyframe";
  edMotionDraw(); edMotSync(); edFlags();
}
function edKfToggle(prop) {
  const t = edNow(), i = edKfAt(prop, t);
  if (i >= 0) { const keys = [...ed.st.motion[prop]]; keys.splice(i, 1); ed.st.motion = { ...ed.st.motion, [prop]: keys }; if (!keys.length) delete ed.st.motion[prop]; ed.pending = "Remove keyframe"; }
  else { edKfSet(prop, +edKfValue(prop, t).toFixed(3), "Add keyframe"); }
  edCommit(); edMotionDraw(); edMotSync(); edInspector();
}
function edKfEase(prop, ease) {
  const i = edKfAt(prop, edNow()); if (i < 0) return;
  const keys = [...ed.st.motion[prop]]; keys[i] = { ...keys[i], ease };
  ed.st.motion = { ...ed.st.motion, [prop]: keys }; ed.pending = "Keyframe easing"; edCommit(); edMotionDraw(); edMotSync();
}
function edKfJump(dir) {
  const t = edNow(), all = [...new Set(Object.values(ed.st.motion || {}).flat().map(k => k.t))].sort((a, b) => a - b);
  const to = dir > 0 ? all.find(x => x > t + 0.02) : [...all].reverse().find(x => x < t - 0.02);
  if (to != null) { edGoto(to); setTimeout(() => edInspector(), 60); }
}
function edKfPreset(kind, at, quiet) {
  // quiet: part of a bigger change (the assistant), which commits once at its end
  const t = at ?? edNow(), end = edTotal(), m = { ...(ed.st.motion || {}) }, add = (p, list) => {
    const keep = (m[p] || []).filter(k => !list.some(n => Math.abs(n.t - k.t) < 0.05));
    m[p] = [...keep, ...list].filter(k => k.t >= 0 && k.t <= end).sort((a, b) => a.t - b.t);
  };
  if (kind === "smart") { // punch in on the moment, hold it, ease back out
    add("scale", [{ t: Math.max(0, t - 0.25), v: 1, ease: "spring" }, { t: t + 0.35, v: 1.45, ease: "hold" }, { t: t + 1.3, v: 1.45, ease: "ease_out" }, { t: t + 1.8, v: 1, ease: "linear" }]);
  } else if (kind === "push") {
    add("scale", [{ t: 0, v: 1, ease: "linear" }, { t: +end.toFixed(3), v: 1.15, ease: "linear" }]);
  } else if (kind === "whip") { // quick turn and zoom, CapCut-style hit
    add("rotation", [{ t: Math.max(0, t - 0.15), v: 0, ease: "spring" }, { t: t + 0.25, v: 6, ease: "ease_in_out" }, { t: t + 0.6, v: 0, ease: "linear" }]);
    add("scale", [{ t: Math.max(0, t - 0.15), v: 1, ease: "spring" }, { t: t + 0.25, v: 1.25, ease: "ease_in_out" }, { t: t + 0.6, v: 1, ease: "linear" }]);
  } else if (kind === "clear") { ed.st.motion = {}; if (quiet) return; ed.pending = "Clear motion"; edCommit(); edMotionDraw(); edMotSync(); edInspector(); return; }
  else return;
  ed.st.motion = m; if (quiet) return;
  ed.pending = { smart: "Smart zoom", push: "Slow push-in", whip: "Whip zoom" }[kind]; edCommit(); edMotionDraw(); edMotSync(); edInspector();
}
// ---------- motion on the timeline ----------
const ED_KF_ORDER = ["scale", "rotation", "x", "y"];
function edMotProps() {
  const m = ed.st.motion || {}, rank = k => { const i = ED_KF_ORDER.indexOf(k); return i < 0 ? 99 : i; };
  return Object.keys(m).filter(k => m[k]?.length).sort((a, b) => rank(a) - rank(b));
}
function edMotBlocks(pps) {
  // One lane per animated property: a bar from its first to its last keyframe, a diamond per keyframe
  const m = ed.st.motion || {}, props = edMotProps(), lh = 22;
  const html = props.map((k, lane) => {
    const keys = m[k], p = edKfProp(k), a = keys[0].t, b = keys[keys.length - 1].t, u = p.unit || "";
    const dots = keys.map((kf, i) => `<i class="edkf" data-kf="${k}:${i}" style="left:${((kf.t - a) * pps).toFixed(1)}px"
      title="${esc(p.label || k)} ${kf.v}${u} at ${edTC(kf.t)} · ${esc(kf.ease || "linear")}. Click to go there, drag to move."></i>`).join("");
    return `<div class="edblk mot" data-mot="${k}" style="transform:translateX(${a * pps}px);width:${Math.max(2, (b - a) * pps)}px;top:${4 + lane * lh}px;height:${lh - 4}px"
      title="${esc(p.label || k)}: ${keys.length} keyframe${keys.length > 1 ? "s" : ""}, ${edTC(a)}–${edTC(b)}. Click to edit in the Motion tab."><span>${esc(p.label || k)}</span>${dots}</div>`;
  }).join("");
  return { html: html || `<span class="ednone">No motion: set keyframes or a quick move in the Motion tab</span>`, lanes: props.length };
}
function edMotSync() {
  // Redraw only the Motion lane while sliders move; a new or removed lane needs the whole timeline
  const el = $('#edtl .edtrack[data-tr="mot"]'); if (!el || ed.orig) return;
  if ((ed.motLanes ?? -1) !== edMotProps().length) return edDraw();
  if (!ed.th.closed.mot) el.innerHTML = edMotBlocks(ed.pps).html;
}
function edMotOpen(t) {
  if (t != null) edGoto(t);
  ed.tab = "motion"; setTimeout(edInspector, 60);
}
function edDragKf(ev, prop, i) {
  // Click: jump to the keyframe. Drag: move it in time (it keeps its value and easing)
  const k0 = ed.st.motion?.[prop]?.[i]; if (!k0) return;
  const t0 = k0.t, end = edTotal(), rest = ed.st.motion[prop].filter((_, j) => j !== i);
  let moved = false, at = t0;
  edDrag(ev, (d, e) => {
    if (!moved && Math.abs(d * ed.pps) < 4) return;
    moved = true;
    at = +Math.min(end, Math.max(0, t0 + d + edSnapShift([t0 + d], e))).toFixed(3);
    // Landing on another keyframe of the same property replaces it
    const keys = [...rest.filter(k => Math.abs(k.t - at) >= 0.05), { ...k0, t: at }].sort((a, b) => a.t - b.t);
    ed.st.motion = { ...ed.st.motion, [prop]: keys };
    edMotionDraw();
  }, () => {
    if (!moved) return edMotOpen(t0);
    ed.pending = "Move keyframe"; edCommit(); edMotOpen(at); edMotionDraw();
  });
}
function edMotionTab() {
  const s = ed.st, t = edNow(), sp = s.motion_spec || { props: [], eases: [] }, end = edTotal() || 1;
  const rows = sp.props.map(p => {
    const v = edKfValue(p.key, t), i = edKfAt(p.key, t), keys = s.motion?.[p.key] || [];
    const dots = keys.map(k => `<i style="left:${(k.t / end * 100).toFixed(2)}%" title="${edTC(k.t)} · ${k.v}${p.unit}" onclick="edGoto(${k.t});setTimeout(edInspector,60)"></i>`).join("");
    return `<div class="kfrow"><div class="edrow"><button class="kfdia ${i >= 0 ? "on" : ""}" aria-pressed="${i >= 0}" title="${i >= 0 ? "Remove the keyframe at the playhead" : "Add a keyframe at the playhead"}" aria-label="${esc(p.label)} keyframe" onclick="edKfToggle('${p.key}')">◆</button>
      <label style="width:96px">${esc(p.label)}</label><input type="range" min="${p.lo}" max="${p.hi}" step="${p.key === "rotation" ? 0.5 : 0.01}" value="${v}" aria-label="${esc(p.label)} at the playhead"
        oninput="edKfSet('${p.key}',+this.value);this.nextElementSibling.textContent=(+this.value).toFixed(2)+'${p.unit}'"><span class="val">${v.toFixed(2)}${p.unit}</span>
      ${i >= 0 ? `<select aria-label="Easing to the next keyframe" onchange="edKfEase('${p.key}',this.value)">${sp.eases.map(e => `<option value="${e.key}" ${e.key === keys[i].ease ? "selected" : ""}>${esc(e.label)}</option>`).join("")}</select>` : ""}</div>
      <div class="kflane" aria-hidden="true">${dots}<b style="left:${(t / end * 100).toFixed(2)}%"></b></div></div>`;
  }).join("");
  return `<div class="sect"><h2>Motion · ${edTC(t)}</h2>
    <div class="row"><button onclick="edKfJump(-1)" aria-label="Previous keyframe">◀ Key</button><button onclick="edKfJump(1)" aria-label="Next keyframe">Key ▶</button><button class="ghost" onclick="edInspector()">At playhead</button></div>
    ${rows}
    <div class="edhint">Move a slider to set a keyframe at the playhead. Easing shapes the move to the next keyframe. Turning zooms in enough to keep the frame filled.</div></div>
    <div class="sect"><h2>Quick moves</h2><div class="row">
      <button onclick="edKfPreset('smart')">${ic("spark")} Smart zoom here</button><button onclick="edKfPreset('whip')">Whip zoom here</button>
      <button onclick="edKfPreset('push')">Slow push-in</button><button class="ghost" onclick="edKfPreset('clear')" ${Object.keys(s.motion || {}).length ? "" : "disabled"}>Clear all</button></div></div>`;
}

// Transitions between parts, and the Short's fade in / fade out. Stored on the part they lead
// into (seg_audio[i].tin; the last part's fade out in .tout), so they follow it when parts move.
// The renderer borrows footage on both sides of the cut, so the Short keeps its length and
// captions, effects and music stay where they are. Selection kind "xf": i = 0 is the fade in,
// 1..n-1 the cut before part i, n the fade out.
const XF_INFO = {
  dissolve: "The two shots blend", black: "Dips through black", white: "A white flash between shots", zoom: "Punches into the next shot",
  blur: "Smears sideways into the next shot", slide_left: "The next shot pushes in from the right", slide_right: "The next shot pushes in from the left",
  slide_up: "The next shot rises from below", smooth: "A soft push to the left", wipe: "A hard edge wipes across", circle: "Opens as a circle from the middle",
  pixelize: "Breaks into blocks and back", squeeze: "Squeezes flat and opens again",
};
const edXf = { fav: JSON.parse(localStorage.getItem("sphura_xf_fav") || "[]") };

function edXfSpec() { return ed.st.tr_spec || { kinds: {}, edges: {}, default_s: 0.4, min_s: 0.1, max_s: 2 }; }
function edXfN() { return ed.st.segments.length; }
function edXfGet(i) {
  // Only what the renderer uses here: a part moved to the front keeps its cut's transition
  // stored, but the Short's start only fades in (and a cut never fades from black)
  const a = ed.st.seg_audio, n = edXfN();
  if (i >= n) return a[n - 1]?.tout?.type === "fade_out" ? a[n - 1].tout : null;
  const t = a[i]?.tin; if (!t) return null;
  return (i === 0 ? t.type === "fade_in" : !!edXfSpec().kinds[t.type]) ? t : null;
}
function edXfName(i) { const n = edXfN(); return i === 0 ? "Start of the Short" : i >= n ? "End of the Short" : `Cut ${i} (part ${i} to ${i + 1})`; }
function edXfLabel(t) { const sp = edXfSpec(); return t ? (sp.kinds[t.type] || sp.edges[t.type] || t.type) : "None"; }
// The longest a transition can be here: half of each neighbouring part is the most borrowed
function edXfMax(i) {
  const sp = edXfSpec(), so = edSegOut(), n = edXfN();
  if (i === 0 || i >= n) return Math.min(sp.max_s, Math.max(sp.min_s, edTotal() / 2));
  return Math.max(sp.min_s, Math.min(sp.max_s, so[i - 1][1] - so[i - 1][0], so[i][1] - so[i][0]));
}
function edXfSet(i, t, label) {
  const s = ed.st, n = edXfN(); while (s.seg_audio.length < n) s.seg_audio.push({ gain_db: 0, mute: false });
  if (i >= n) { if (t) s.seg_audio[n - 1].tout = t; else delete s.seg_audio[n - 1].tout; }
  else if (t) s.seg_audio[i].tin = t; else delete s.seg_audio[i].tin;
  ed.pending = label; edDraw(); edInspector(); edCommit();
}
function edXfApply(i, type) {
  const sp = edXfSpec(), n = edXfN(), edge = i === 0 ? "fade_in" : i >= n ? "fade_out" : null;
  if (edge && type !== edge) type = edge; // the Short's own start and end only fade
  if (!edge && !sp.kinds[type]) return;
  const old = edXfGet(i), dur = Math.min(edXfMax(i), old?.dur ?? sp.default_s);
  edXfSet(i, { type, dur: +dur.toFixed(2) }, `${edXfLabel({ type })} at ${edXfName(i).toLowerCase()}`);
}
function edXfDur(i, v, live) {
  const t = edXfGet(i); if (!t) return;
  t.dur = +Math.min(edXfMax(i), Math.max(edXfSpec().min_s, +v)).toFixed(2);
  const o = $("#edxfdur"); if (o) o.textContent = t.dur.toFixed(1) + " s";
  ed.pending = "Change transition length";
  if (live) { edDraw(); return; }
  edDraw(); edInspector(); edCommit();
}
function edXfRemove(i) { if (edXfGet(i)) edXfSet(i, null, `Remove transition at ${edXfName(i).toLowerCase()}`); }
function edXfAll(i) {
  // The selected cut's transition on every cut
  const t = edXfGet(i), s = ed.st, n = edXfN(); if (!t || i === 0 || i >= n) return;
  while (s.seg_audio.length < n) s.seg_audio.push({ gain_db: 0, mute: false });
  for (let k = 1; k < n; k++) s.seg_audio[k].tin = { type: t.type, dur: +Math.min(t.dur, edXfMax(k)).toFixed(2) };
  ed.pending = `${edXfLabel(t)} on every cut`; edDraw(); edInspector(); edCommit();
}
// The cut the Transitions tab acts on: the selected one, else the one nearest the playhead
function edXfTarget() {
  if (ed.sel?.kind === "xf") return ed.sel.i;
  const so = edSegOut(); if (so.length < 2) return -1;
  const t = edNow(); let best = 1;
  for (let k = 1; k < so.length; k++) if (Math.abs(so[k][0] - t) < Math.abs(so[best][0] - t)) best = k;
  return best;
}
function edXfPick(type) {
  const i = edXfTarget();
  if (i < 0) return toast("Split the Short first: transitions go on the cuts between parts");
  edXfApply(i, type); edSelect("xf", i);
}
function edXfFav(type) {
  const f = edXf.fav, k = f.indexOf(type); if (k >= 0) f.splice(k, 1); else f.unshift(type);
  localStorage.setItem("sphura_xf_fav", JSON.stringify(f)); edInspector();
}
function edXfPreview(i) {
  // Loops the stretch around the cut; the transition shows once the preview has updated
  const so = edSegOut(), n = edXfN(), t = i === 0 ? 0 : i >= n ? edTotal() : so[i][0], d = edXfGet(i)?.dur || 0.4;
  ed.loop = [Math.max(0, t - d - 0.8), Math.min(edTotal(), t + d + 0.8)]; edDraw(); edToolbar(); edGoto(ed.loop[0]);
  const v = $("#edvid"); if (v.paused) edPlay();
}

// ---------- the cards ----------
function edXfCard(type, label, on, click) {
  const fav = edXf.fav.includes(type);
  return `<div class="xfcard ${on ? "on" : ""}" draggable="true" ondragstart="edXfDragStart(event,'${type}')">
    <button class="xfpick" onclick="${click}" aria-pressed="${on}" title="${esc(XF_INFO[type] || label)}"><div class="xfp xfp-${type}"><i class="a"></i><i class="b"></i></div><b>${esc(label)}</b></button>
    <button class="xffav ${fav ? "on" : ""}" onclick="edXfFav('${type}')" aria-pressed="${fav}" aria-label="${fav ? "Remove from" : "Add to"} favourites" title="Favourite">★</button></div>`;
}
function edXfGrid(cur, click) {
  const sp = edXfSpec(), ks = Object.entries(sp.kinds), fav = edXf.fav.filter(k => sp.kinds[k]);
  const row = list => `<div class="xfgrid">${list.map(([k, l]) => edXfCard(k, l, cur === k, click(k))).join("")}</div>`;
  return (fav.length ? `<div class="fxgrp">Favourites</div>${row(fav.map(k => [k, sp.kinds[k]]))}<div class="fxgrp">All</div>` : "") + row(ks);
}
function edXfTab() {
  const n = edXfN(), i = edXfTarget();
  return `<div class="sect"><h2>Transitions</h2>
    ${n < 2 ? `<div class="edhint">This Short is one part. Split it (S or Ctrl+B) to get a cut to put a transition on.</div>`
      : `<div class="edhint">Click one to put it on <b>${esc(edXfName(i).toLowerCase())}</b>${ed.sel?.kind === "xf" ? "" : " (nearest the playhead)"}, or drag it onto any cut in the timeline.</div>`}
    ${n < 2 ? "" : edXfGrid(edXfGet(i)?.type, k => `edXfPick('${k}')`)}
    <div class="fxgrp">Start and end</div>
    <div class="row"><button class="${edXfGet(0) ? "on" : ""}" onclick="edXfGet(0)?edXfRemove(0):edXfApply(0,'fade_in')">${edXfGet(0) ? "✓ " : ""}Fade in from black</button>
      <button class="${edXfGet(n) ? "on" : ""}" onclick="edXfGet(${n})?edXfRemove(${n}):edXfApply(${n},'fade_out')">${edXfGet(n) ? "✓ " : ""}Fade out to black</button></div>
    <div class="edhint">Transitions don't change the Short's length: they use a little extra footage from each side of the cut. They show in the preview once it updates, and in the export.</div></div>`;
}
function edXfInspector(i) {
  const t = edXfGet(i), n = edXfN(), edge = i === 0 || i >= n, sp = edXfSpec(), max = edXfMax(i);
  const dur = t ? `<div class="edrow"><label>Length</label><input type="range" min="${sp.min_s}" max="${max.toFixed(2)}" step="0.05" value="${t.dur}" aria-label="Transition length in seconds"
      oninput="edXfDur(${i},this.value,true)" onchange="edXfDur(${i},this.value)"><span class="small" id="edxfdur">${t.dur.toFixed(1)} s</span></div>` : "";
  return `<h2>${esc(edXfName(i))}</h2>
    <div class="small muted">${t ? `${esc(edXfLabel(t))}, ${t.dur.toFixed(1)} s.` : edge ? "No fade: the Short starts and ends on a cut." : "A straight cut."}</div>
    ${edge ? `<div class="row" style="margin-top:8px"><button class="${t ? "on" : ""}" aria-pressed="${!!t}" onclick="${t ? `edXfRemove(${i})` : `edXfApply(${i},'${i === 0 ? "fade_in" : "fade_out"}')`}">${i === 0 ? "Fade in from black" : "Fade out to black"}</button></div>`
      : edXfGrid(t?.type, k => `edXfApply(${i},'${k}')`)}
    ${dur}
    <div class="row" style="margin-top:10px">${t ? `<button onclick="edXfPreview(${i})">${ic("play")} Preview</button>` : ""}
      ${t && !edge && n > 2 ? `<button onclick="edXfAll(${i})" title="Use this transition and length on every cut">Apply to all cuts</button>` : ""}<div class="grow"></div>
      ${t ? `<button onclick="edXfRemove(${i})">${ic("trash")} Remove<kbd>Del</kbd></button>` : ""}</div>
    ${ed.dirtyCuts || ed.busy ? `<div class="edhint">Shows in the preview once it updates.</div>` : ""}`;
}

// ---------- timeline ----------
function edXfMarks(so, pps) {
  const n = so.length; if (!n) return "";
  const pts = [[0, 0], ...so.slice(1).map((r, k) => [k + 1, r[0]]), [n, so[n - 1][1]]];
  return pts.map(([i, x]) => {
    const t = edXfGet(i), w = t ? Math.max(14, t.dur * pps) : 14, left = i === 0 ? 0 : i === n ? x * pps - w : x * pps - w / 2;
    return `<button class="edxf ${t ? "set" : ""} ${i === 0 ? "first" : i === n ? "last" : ""} ${edIsSel("xf", i) ? "on" : ""}" data-xf="${i}" style="transform:translateX(${left}px);width:${w}px"
      title="${esc(edXfName(i))}: ${esc(edXfLabel(t))}${t ? ` · ${t.dur.toFixed(1)} s` : ""}. Click to ${t ? "change" : "add one"}${i === 0 || i === n ? "" : "; drop a transition here"}." aria-label="${esc(edXfName(i))}: ${esc(edXfLabel(t))}">${t ? "⧓" : "+"}</button>`;
  }).join("");
}
function edXfDragStart(ev, type) { ev.dataTransfer.setData("text/x-sphura-xf", type); ev.dataTransfer.effectAllowed = "copy"; }
function edXfAt(clientX) {
  // The cut nearest the pointer, within 40 px
  const inner = $("#edtl .edinner"); if (!inner) return -1;
  const r = inner.getBoundingClientRect(), t = (clientX - r.left) / ed.pps - edScrOff(), so = edSegOut();
  let best = -1, d = 40 / ed.pps;
  for (let k = 1; k < so.length; k++) if (Math.abs(so[k][0] - t) < d) { d = Math.abs(so[k][0] - t); best = k; }
  return best;
}
function edXfBind(tl) {
  const hot = i => tl.querySelectorAll(".edxf").forEach(el => el.classList.toggle("drop", +el.dataset.xf === i));
  tl.ondragover = ev => {
    if (!ev.dataTransfer.types.includes("text/x-sphura-xf")) return;
    const i = edXfAt(ev.clientX); hot(i); if (i > 0) { ev.preventDefault(); ev.dataTransfer.dropEffect = "copy"; }
  };
  tl.ondragleave = ev => { if (!tl.contains(ev.relatedTarget)) hot(-1); };
  tl.ondrop = ev => {
    const type = ev.dataTransfer.getData("text/x-sphura-xf"), i = edXfAt(ev.clientX); hot(-1);
    if (!type || i <= 0) return;
    ev.preventDefault(); edXfApply(i, type); edSelect("xf", i);
  };
}

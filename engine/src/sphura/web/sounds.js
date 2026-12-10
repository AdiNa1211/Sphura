// Death and kill sound clips: placed on the footage (recording time), so they keep their sync
// through cuts, moves and trims. Every edit is an ordinary editor edit (undo, autosave, render).
const SND_TRACKS = { death: ["snd_d", "Death sound"], kill: ["snd_k", "Kill sound"] };
const snd = { audio: null };

function edSndLen(k) { return ed.st.sound_len?.[k] || 1.5; }
function edSndVis(b) { const full = edSndLen(b.kind) - (b.trim_s || 0); return b.dur_s == null ? full : Math.min(full, b.dur_s); }
function edSndStart(b) {
  // Output time of the clip's start; a start inside a removed stretch sits at the next kept part
  const t = edSrcToOut(b.src_s); if (t != null) return t;
  const so = edSegOut(), k = ed.st.segments.findIndex(([a]) => a > b.src_s);
  return k >= 0 ? so[k][0] : edTotal();
}
function edSndOut(i) { const b = ed.st.sounds[i], a = edSndStart(b); return [a, a + edSndVis(b)]; }
function edSndOrder() { const s = ed.st.sounds, cur = ed.sel?.kind === "snd" ? s[ed.sel.i] : null; s.sort((x, y) => x.src_s - y.src_s); if (cur) ed.sel = { kind: "snd", i: s.indexOf(cur) }; }
function edSndBlocks(role, total, pps) {
  const out = ed.st.sounds.map((b, i) => [b, i]).filter(([b]) => (b.role === "kill") === (role === "kill"));
  if (!out.length) return `<span class="ednone">No ${role} sound: add one at the playhead from the Audio tab</span>`;
  return out.map(([b, i]) => {
    const [a, e] = edSndOut(i), lab = (ed.st.sound_kinds?.custom || {})[b.kind] || b.kind, cut = edSrcToOut(b.src_s) == null;
    return `<div class="edblk snd ${role} ${b.muted ? "off" : ""} ${cut ? "warn" : ""} ${edIsSel("snd", i) ? "on" : ""}" data-snd="${i}" style="transform:translateX(${a * pps}px);width:${Math.max(10, (e - a) * pps)}px"
      title="${esc(lab)} · ${b.gain_db > 0 ? "+" : ""}${b.gain_db} dB${cut ? " · its moment is cut out of the Short" : ""} · drag to move, drag the edges to trim"><i class="h l"></i><span>${esc(lab)}</span><i class="h r"></i></div>`;
  }).join("");
}
function edSndPlace(el, pps) { const i = +el.dataset.snd; if (!ed.st.sounds[i]) return; const [a, e] = edSndOut(i); edPos(el, a * pps, Math.max(10, (e - a) * pps)); }
function edSndDrag(ev, i, edge) {
  edSelect("snd", i);
  const s = ed.st, b = s.sounds[i], [a0, e0] = edSndOut(i), total = edTotal(), full = edSndLen(b.kind), trim0 = b.trim_s || 0, vis0 = e0 - a0;
  ed.pending = edge ? "Trim sound" : "Move sound";
  edDrag(ev, (d, e) => {
    if (!edge) {
      let a = Math.min(Math.max(0, total - 0.05), Math.max(0, a0 + d)); a += edSnapShift([a, a + vis0], e, { snd: i });
      b.src_s = +(edOutToSrc(Math.max(0, a)) ?? b.src_s).toFixed(3);
    } else if (edge === "l") {
      let a = Math.min(e0 - 0.05, Math.max(a0 - trim0, a0 + d)); a += edSnapShift([a], e, { snd: i }); a = Math.min(e0 - 0.05, Math.max(a0 - trim0, a));
      b.trim_s = +(trim0 + a - a0).toFixed(3); b.dur_s = +(vis0 - (a - a0)).toFixed(3); b.src_s = +(edOutToSrc(a) ?? b.src_s).toFixed(3);
    } else {
      let z = Math.min(a0 + full - trim0, Math.max(a0 + 0.05, e0 + d)); z += edSnapShift([z], e, { snd: i }); z = Math.min(a0 + full - trim0, Math.max(a0 + 0.05, z));
      b.dur_s = +(z - a0).toFixed(3);
    }
  }, () => { edSndOrder(); edFlags(); edDraw(); edInspector(); edNote(); });
}
function edSndAdd(role) {
  const t = edNow(), src = edOutToSrc(t); if (src == null) return toast("Put the playhead on the footage first");
  const kind = role === "kill" ? "victory_hit" : "sad_trombone";
  ed.st.sounds.push({ id: Math.random().toString(36).slice(2, 10), role, kind, src_s: src, trim_s: 0, dur_s: null, gain_db: role === "kill" ? -2 : -3, duck: true, muted: false });
  edSndOrder(); const i = ed.st.sounds.findIndex(x => x.src_s === src && x.role === role);
  edDraw(); edSelect("snd", i); edCommit(`Add ${role} sound`);
}
function edSndSplit() {
  const i = ed.sel?.kind === "snd" ? ed.sel.i : ed.st.sounds.findIndex((_, k) => { const [a, e] = edSndOut(k), t = edNow(); return t > a + 0.05 && t < e - 0.05; });
  const b = ed.st.sounds[i], t = edNow(); if (!b) return false;
  const [a, e] = edSndOut(i); if (t <= a + 0.05 || t >= e - 0.05) { toast("Put the playhead inside the sound to split it"); return true; }
  const src = edOutToSrc(t), head = { ...b, id: Math.random().toString(36).slice(2, 10), dur_s: +(t - a).toFixed(3) };
  b.trim_s = +((b.trim_s || 0) + t - a).toFixed(3); b.dur_s = b.dur_s == null ? null : +(b.dur_s - (t - a)).toFixed(3); b.src_s = src;
  ed.st.sounds.push(head); edSndOrder(); edDraw(); edSelect("snd", ed.st.sounds.indexOf(b)); edCommit("Split sound"); return true;
}
function edSndSet(i, k, v, live) {
  const b = ed.st.sounds[i]; if (!b) return;
  if (k === "kind") { b.kind = v; b.trim_s = 0; b.dur_s = null; }
  else if (k === "gain_db") b.gain_db = Math.min(12, Math.max(-30, +v));
  else if (k === "start") { const src = edOutToSrc(Math.max(0, +v)); if (src != null) b.src_s = +src.toFixed(3); }
  else b[k] = v;
  ed.pending = "Change sound"; edSndOrder(); edFlags(); if (live) return edNote(); edDraw(); edInspector(); edNote();
}
function edSndDelete(i) { ed.st.sounds.splice(i, 1); ed.sel = null; ed.multi = []; edDraw(); edInspector(); edCommit("Delete sound"); }
function edSndPlay(kind, gain) {
  snd.audio?.pause(); const a = snd.audio = new Audio(`/v1/sounds/${encodeURIComponent(kind)}.wav`); a.volume = Math.min(1, 10 ** ((gain || 0) / 20)); a.play().catch(() => {});
}
function edSndInspector(i) {
  const b = ed.st.sounds[i], [a, e] = edSndOut(i), kinds = ed.st.sound_kinds?.[b.role] || ed.st.sound_kinds?.custom || {}, cut = edSrcToOut(b.src_s) == null;
  return `<h2>${b.role === "kill" ? "Kill sound" : b.role === "death" ? "Death sound" : "Sound"} · ${(e - a).toFixed(2)} s <span class="badge" title="Placed by SPHURA on the ${b.role} it found">${ic("spark")} AI</span></h2>
    <div class="small muted">${cut ? "Its moment is cut out of the Short, so it doesn't play." : `${edTC(a)} to ${edTC(e)} of the Short.`} It is tied to the footage: cuts and moves of the video keep it in sync.</div>
    <div class="edrow"><label>Sound</label><select aria-label="Sound" onchange="edSndSet(${i},'kind',this.value)">${Object.entries(kinds).map(([k, l]) => `<option value="${k}" ${k === b.kind ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>
      <button onclick="edSndPlay('${b.kind}',${b.gain_db})" aria-label="Listen">${ic("play")}</button></div>
    <div class="edrow"><label>Starts</label><input type="number" min="0" step="0.05" style="width:84px" aria-label="Starts at, seconds into the Short" value="${a.toFixed(2)}" onchange="edSndSet(${i},'start',+this.value)"> s</div>
    <div class="edrow"><label>Volume</label><input type="range" min="-30" max="12" step="1" value="${b.gain_db}" aria-label="Volume in decibels" oninput="edSndSet(${i},'gain_db',this.value,true);this.nextElementSibling.textContent=(this.value>0?'+':'')+this.value+' dB'"><span class="val">${b.gain_db > 0 ? "+" : ""}${b.gain_db} dB</span></div>
    <label class="small" style="display:block;margin:6px 0"><input type="checkbox" ${b.duck !== false ? "checked" : ""} onchange="edSndSet(${i},'duck',this.checked)"> Lower the game audio under it</label>
    <label class="small" style="display:block;margin:6px 0"><input type="checkbox" ${b.muted ? "checked" : ""} onchange="edSndSet(${i},'muted',this.checked)"> Mute</label>
    <div class="small faint">Drag the block to move it, its edges to trim it. <kbd>S</kbd> splits it at the playhead. Heard once the preview updates.</div>
    <div class="row" style="margin-top:10px"><button onclick="edJump(${a})">Go to</button><button onclick="edSndSet(${i},'trim_s',0);edSndSet(${i},'dur_s',null)" ${b.trim_s || b.dur_s != null ? "" : "disabled"}>Reset trim</button><div class="grow"></div><button onclick="edSndDelete(${i})">${ic("trash")} Delete</button></div>`;
}
function edSndAudioBox() {
  return `<div class="sect"><h2>Death and kill sounds</h2>
    <div class="edhint">SPHURA puts a sound on each death and boss kill it finds. They sit on their own tracks: move, trim, split, replace or delete them. The game audio dips under each one.</div>
    <div class="row" style="margin-top:8px;gap:6px"><button onclick="edSndAdd('death')">${ic("plus")} Death sound at playhead</button><button onclick="edSndAdd('kill')">${ic("plus")} Kill sound at playhead</button></div></div>`;
}

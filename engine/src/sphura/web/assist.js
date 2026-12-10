// SPHURA editor: edit by asking. The request and a compact copy of the timeline go to
// /v1/clips/{id}/assistant; the operations that come back are applied here to the timeline
// as ONE undo step, then saved through the normal save path (which checks every value).

const edAsk = { busy: false, last: null };
const ED_ASK_EXAMPLES = ["Cinematic look and smart zoom on the biggest hit", "Cut part 2 and add a glitch transition between the rest",
  "Slow-motion ramp at the kill, then boost the bass", "Add 'NO WAY 😱' at the start with a pop animation"];

function edAskBox() {
  const l = edAsk.last;
  return `<div class="sect"><h2>${ic("spark")} Edit by asking</h2>
    <textarea id="edask" rows="2" style="width:100%" placeholder="e.g. zoom in when he gets hit, cinematic colours, louder game audio" aria-label="What should change"
      onkeydown="if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();edAskRun()}" ${edAsk.busy ? "disabled" : ""}>${esc(edAsk.draft || "")}</textarea>
    <div class="row" style="margin-top:4px"><button class="primary" onclick="edAskRun()" ${edAsk.busy ? "disabled" : ""}>${edAsk.busy ? `<span class="spin"></span> Working…` : "Make the edit"}</button>
      <span class="small faint grow">Applied as one step: Ctrl+Z undoes it.</span></div>
    ${l ? `<div class="edai" style="margin-top:6px"><div class="small">${esc(l.reply || "Done.")}</div>${l.done.length ? `<div class="small faint">${esc(l.done.join(" · "))}</div>` : ""}${l.skipped.length ? `<div class="small" style="color:var(--accent2)">Skipped: ${esc(l.skipped.join(" · "))}</div>` : ""}</div>` : ""}
    <div class="grpres" style="margin-top:6px">${ED_ASK_EXAMPLES.map((x, k) => `<button class="small ghost" onclick="edAsk.draft=ED_ASK_EXAMPLES[${k}];edInspector();setTimeout(()=>$('#edask')?.focus(),20)">${esc(x)}</button>`).join("")}</div></div>`;
}

function edAskTimeline() {
  // What the model needs to place edits: times on the Short's own timeline
  const s = ed.st, r3 = x => +(+x).toFixed(2), so = edSegOut();
  return {
    length: r3(edTotal()), playhead: r3(edNow()),
    parts: so.map(([a, b], i) => ({ part: i + 1, start: r3(a), end: r3(b), muted: !!s.seg_audio[i]?.mute, gain_db: s.seg_audio[i]?.gain_db || 0 })),
    transitions: s.segments.map((_, i) => edXfGet(i)).map((t, i) => t && { cut: i, kind: t.type, duration: t.dur }).filter(Boolean),
    texts: s.overlays.slice(0, 40).map(o => ({ start: r3(o.start_s), end: r3(o.end_s), text: String(o.text).slice(0, 80) })),
    effects: s.fx.slice(0, 60).map(b => ({ kind: b.type, start: r3(edOut(b.start_s)), end: r3(edOut(b.end_s)) })),
    speed: s.speed.map(p => ({ start: r3(edOut(p.start_s)), end: r3(edOut(p.end_s)), factor: p.factor })),
    dialogue: s.captions.slice(0, 120).map(c => ({ start: r3(c.start), end: r3(c.end), speaker: c.speaker || "", text: String(c.text).slice(0, 120) })),
    markers: s.markers.map(m => ({ at: edSrcToOut(m.src_s), label: m.label })).filter(m => m.at != null),
    color: s.color, audio: s.enhance, mix: s.mix, motion_keyframes: Object.fromEntries(Object.entries(s.motion || {}).map(([k, v]) => [k, v.length])),
  };
}

async function edAskRun() {
  const box = $("#edask"), text = (box?.value || "").trim();
  if (!text || edAsk.busy) return;
  edCommit(); edAsk.busy = true; edAsk.draft = text; edInspector();
  try {
    const r = await api(`/v1/clips/${ed.st.id}/assistant`, { method: "POST", body: { request: text, timeline: edAskTimeline() } });
    const res = edAskApply(r.ops || []);
    edAsk.last = { reply: r.reply, ...res }; edAsk.draft = "";
    if (res.done.length) edCommit(`AI: ${text.slice(0, 40)}${text.length > 40 ? "…" : ""}`);
    toast(res.done.length ? `${res.done.length} change${res.done.length > 1 ? "s" : ""} made` : "Nothing changed");
  } catch (e) { toast(e.message); }
  edAsk.busy = false; edFlags(); edDraw(); edInspector(); edDrawText(edNow()); edMotionDraw(); edNote();
}

function edAskApply(ops) {
  // Each op changes ed.st directly (no commits in between); returns what was and wasn't done
  const s = ed.st, done = [], skipped = [], clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const part = n => (Number.isInteger(n) && n >= 1 && n <= s.segments.length ? n - 1 : -1);
  const tot = () => edTotal(), pre = t => edPre(clamp(+t || 0, 0, tot()));
  for (const o of ops) {
    const ok = edAskOp(o, s, part, pre, tot, clamp);
    (ok ? done : skipped).push(ok || `${o.op}${o.part ? " " + o.part : ""}`);
  }
  return { done, skipped };
}

function edAskOp(o, s, part, pre, tot, clamp) {
  const sp = edXfSpec();
  switch (o.op) {
    case "split": { const i = edSplitAt(+o.at); return i >= 0 && `Split part ${i + 1}`; }
    case "delete_part": {
      const i = part(o.part); if (i < 0 || s.segments.length < 2) return false;
      s.segments.splice(i, 1); s.seg_audio.splice(i, 1); ed.dirtyCuts = true; return `Deleted part ${i + 1}`;
    }
    case "move_part": {
      const i = part(o.part), to = part(o.to); if (i < 0 || to < 0 || i === to) return false;
      const [seg] = s.segments.splice(i, 1), [au] = s.seg_audio.splice(i, 1);
      s.segments.splice(to, 0, seg); s.seg_audio.splice(to, 0, au || { gain_db: 0, mute: false }); ed.dirtyCuts = true;
      return `Moved part ${i + 1} to ${to + 1}`;
    }
    case "trim_part": {
      const i = part(o.part); if (i < 0) return false;
      const [a, b] = s.segments[i], na = a + Math.max(0, +o.start || 0), nb = b - Math.max(0, +o.end || 0);
      if (nb - na < 0.3) return false;
      s.segments[i] = [+na.toFixed(3), +nb.toFixed(3)]; ed.dirtyCuts = true; return `Trimmed part ${i + 1}`;
    }
    case "transition": {
      const n = edXfN(), i = clamp(Math.round(+o.cut || 0), 0, n); while (s.seg_audio.length < n) s.seg_audio.push({ gain_db: 0, mute: false });
      const edge = i === 0 ? "fade_in" : i >= n ? "fade_out" : null, slot = i >= n ? "tout" : "tin", at = i >= n ? n - 1 : i;
      if (!o.kind || o.kind === "none") { delete s.seg_audio[at][slot]; return `Removed the transition at ${edXfName(i).toLowerCase()}`; }
      const type = edge || o.kind; if (!edge && !sp.kinds[type]) return false;
      const dur = clamp(+o.duration || sp.default_s, sp.min_s, edXfMax(i));
      s.seg_audio[at] = { ...s.seg_audio[at], [slot]: { type, dur: +dur.toFixed(2) } };
      return `${edXfLabel({ type })} at ${edXfName(i).toLowerCase()}`;
    }
    case "text": {
      const a = clamp(+o.start || 0, 0, tot() - 0.2), b = clamp(o.end != null ? +o.end : a + 2.5, a + 0.2, tot());
      const k = TXT_PRESETS.findIndex(([nm]) => nm.toLowerCase().replace(/\s+/g, "_") === String(o.preset || "gamer").toLowerCase());
      const [, look, color] = TXT_PRESETS[k < 0 ? 0 : k], tl = edTlSpec(), lk = { ...look };
      if (o.anim_in && (tl.in[o.anim_in] || o.anim_in === "none")) lk.in = o.anim_in; else lk.in ??= "pop";
      if (o.anim_out && (tl.out[o.anim_out] || o.anim_out === "none")) lk.out = o.anim_out;
      s.overlays.push({ text: String(o.text || "").slice(0, 120) || "Text", start_s: +a.toFixed(2), end_s: +b.toFixed(2), style: "plain",
        y: o.y != null ? clamp(+o.y, 0.05, 0.95) : 0.72, size: 1.2, color, look: lk, owner: "user", _k: ++ed.k });
      return `Text “${String(o.text).slice(0, 24)}”`;
    }
    case "effect": {
      const k = s.fx_spec[o.kind]; if (!k || k.shape === "whole") return false;
      const a = pre(o.start ?? o.at ?? edNow()), b = o.end != null ? pre(o.end) : a + k.length_s;
      if (b - a < 0.04) return false;
      s.fx.push({ type: o.kind, start_s: +a.toFixed(3), end_s: +Math.min(edPreTotal(), b).toFixed(3), params: edFxDefaults(k), owner: "user", _k: ++ed.k });
      s.fx.sort((x, y) => x.start_s - y.start_s || x.type.localeCompare(y.type));
      return `${k.label} at ${edTC(+o.start || +o.at || 0)}`;
    }
    case "speed": {
      const a = pre(o.start), b = pre(o.end), f = clamp(+o.factor || 1, 0.25, 2); if (b - a < 0.1) return false;
      edAskSpeed(s, [[a, b, f]]); return `${edFx2(f)}× from ${edTC(+o.start)}`;
    }
    case "speed_ramp": {
      const f = clamp(+o.factor || 0.35, 0.25, 0.9), D = clamp(+o.duration || 2, 0.6, 6), n = 7;
      const facs = [...Array(n)].map((_, k) => +(1 - (1 - f) * Math.sin(Math.PI * (k + 0.5) / n)).toFixed(3));
      const L = D / (facs.reduce((x, y) => x + 1 / y, 0) / n), c = pre(o.at), a = Math.max(0, c - L / 2);
      const pcs = facs.map((x, k) => [a + L * k / n, a + L * (k + 1) / n, x]).filter(([, b]) => b <= edPreTotal());
      if (!pcs.length) return false;
      edAskSpeed(s, pcs); return `Speed ramp to ${edFx2(f)}× at ${edTC(+o.at)}`;
    }
    case "color": {
      const c = { ...(s.color || {}) }, ps = (s.color_spec?.presets || []).map(p => p.key);
      if (o.preset === "none") { delete c.preset; delete c.amount; } else if (ps.includes(o.preset)) { c.preset = o.preset; c.amount = 1; }
      if (o.amount != null && c.preset) c.amount = clamp(+o.amount, 0, 1);
      for (const x of s.color_spec?.sliders || []) if (o.values?.[x.key] != null) c[x.key] = clamp(+o.values[x.key], x.lo, x.hi);
      s.color = c; return `Colour${c.preset ? ": " + c.preset : ""}`;
    }
    case "audio": {
      const e = { ...(s.enhance || {}) };
      for (const x of s.enhance_spec?.sliders || []) if (o.values?.[x.key] != null) e[x.key] = clamp(+o.values[x.key], x.lo, x.hi);
      if ((s.enhance_spec?.targets || []).some(t => t.key === o.target)) e.target = o.target;
      s.enhance = e; return "Game audio enhanced";
    }
    case "mix": {
      const m = { ...s.mix }; let any = false;
      for (const [k, lo, hi] of [["game_db", -30, 12], ["music_db", -30, 12], ["voice_db", -20, 12]]) if (o.values?.[k] != null) { m[k] = Math.round(clamp(+o.values[k], lo, hi)); any = true; }
      s.mix = m; return any && "Volumes";
    }
    case "part_volume": {
      const i = part(o.part); if (i < 0) return false;
      const a = edAudioOf(i); if (o.mute != null) a.mute = !!o.mute; if (o.gain_db != null) a.gain_db = Math.round(clamp(+o.gain_db, -30, 12));
      s.seg_audio[i] = a; return `Part ${i + 1} ${a.mute ? "muted" : `${a.gain_db} dB`}`;
    }
    case "zoom": {
      if (!["smart", "whip", "push", "clear"].includes(o.kind)) return false;
      edKfPreset(o.kind, o.at != null ? clamp(+o.at, 0, tot()) : edNow(), true);
      return { smart: "Smart zoom", whip: "Whip zoom", push: "Slow push-in", clear: "Cleared motion" }[o.kind];
    }
    case "keyframe": {
      const p = edKfProp(o.prop); if (!s.motion_spec?.props?.some(x => x.key === o.prop)) return false;
      const t = +clamp(+o.at || 0, 0, tot()).toFixed(3), v = clamp(+o.value, p.lo, p.hi); if (!isFinite(v)) return false;
      const ease = s.motion_spec.eases.some(e => e.key === o.ease) ? o.ease : "ease_in_out";
      const keys = (s.motion?.[o.prop] || []).filter(k => Math.abs(k.t - t) >= 0.05);
      s.motion = { ...(s.motion || {}), [o.prop]: [...keys, { t, v, ease }].sort((a, b) => a.t - b.t) };
      return `${p.label} ${v} at ${edTC(t)}`;
    }
  }
  return false;
}

function edAskSpeed(s, pieces) {
  // New speed pieces replace the ones they overlap (times on the pre-speed timeline)
  const a = Math.min(...pieces.map(p => p[0])), b = Math.max(...pieces.map(p => p[1]));
  s.speed = s.speed.filter(p => p.end_s <= a || p.start_s >= b);
  for (const [x, y, f] of pieces) s.speed.push({ start_s: +x.toFixed(3), end_s: +y.toFixed(3), factor: f, owner: "user", _k: ++ed.k });
  s.speed.sort((p, q) => p.start_s - q.start_s);
}

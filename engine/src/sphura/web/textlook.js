// A text's look (font, outline, shadow, box, alignment, place) and its in/out animation,
// drawn live on the preview the way the export's libass draws it (pipeline/textlook.py,
// ass._look_lines). Stored in overlay.look, only the keys that are set.
const TXT_PRESETS = [
  ["Gamer", { font: "anton", outline: 0.08, shadow: 0.04 }, "#ffd24d"],
  ["Clean box", { font: "arial", bg: "#000000", bg_a: 0.7, outline: 0 }, "#ffffff"],
  ["Label", { font: "bahnschrift", bg: "#ffffff", bg_a: 1, outline: 0 }, "#111111"],
  ["Brush", { font: "knewave", outline: 0.05, shadow: 0.06 }, "#ffffff"],
  ["Neon", { font: "barlow", outline: 0.07, outline_c: "#1a6bff", shadow: 0 }, "#7df9ff"],
  ["Comic", { font: "comic", outline: 0.1, shadow: 0.05 }, "#ffffff"],
];
const edTl = { favs: JSON.parse(localStorage.getItem("sphura_txt_favs") || "[]") };

function edTlSpec() { return ed.st.text_spec || { fonts: {}, in: {}, out: {}, anim_s: 0.3 }; }
function edTlFamily(o) {
  const f = edTlSpec().fonts[o.look?.font];
  if (f) return [`'${f.family}'`, f.bold ? 900 : 400];
  return o.style === "plain" || o.style === "bar" ? ["Arial", 700] : ["'Arial Black'", 900];
}
// CSS px per libass \fs px for the text's font (fonts are sized by line height there)
function edTlEm(o) {
  const f = edTlSpec().fonts, k = o.look?.font || (o.style === "plain" || o.style === "bar" ? "arial" : "arial_black");
  return f[k]?.em ?? 0.75;
}
function edTlEase(p) { return 1 - Math.pow(1 - Math.min(1, Math.max(0, p)), 2); }
// Position, scale and opacity at time t for the in/out animation (as the export's \t tags)
function edTlAnim(o, t, total) {
  const lk = o.look || {}, d = Math.min(lk.anim_s ?? edTlSpec().anim_s, (o.end_s - o.start_s) / 2);
  const a = lk.in ?? (o.style === "hook" ? "pop" : ""), b = lk.out || "";
  let sx = 1, sy = 1, op = 1, dx = 0, dy = 0;
  const pin = d > 0 ? (t - o.start_s) / d : 1, pout = d > 0 ? (o.end_s - t) / d : 1;
  if (pin < 1) {
    const p = Math.max(0, pin);
    if (a === "fade") op = p;
    else if (a === "pop") { const k = p < 0.6 ? 0.7 + 0.38 * p / 0.6 : 1.08 - 0.08 * (p - 0.6) / 0.4; sx = sy = k; op = Math.min(1, p * 8); }
    else if (a === "zoom") { sx = sy = 2.4 - 1.4 * Math.sqrt(p); op = Math.min(1, p * 2); }
    else if (a === "bounce") sy = p < 0.5 ? 1.18 * p / 0.5 : p < 0.75 ? 1.18 - 0.26 * (p - 0.5) / 0.25 : 0.92 + 0.08 * (p - 0.75) / 0.25;
    else if (a === "slide_up") { dy = 0.05 * (1 - edTlEase(p)); op = p; }
    else if (a === "slide_left") { dx = 0.25 * (1 - edTlEase(p)); op = p; }
  }
  if (pout < 1) {
    const q = Math.max(0, pout);
    if (b === "fade") op *= q;
    else if (b === "zoom_out") { sx *= 0.4 + 0.6 * q; sy *= 0.4 + 0.6 * q; op *= q; }
    else if (b === "pop_out") { const k = q > 0.5 ? 1 + 0.12 * (1 - q) / 0.5 : 1.12 * q / 0.5; sx *= k; sy *= k; }
    else if (b === "slide_down") { if (!(a === "slide_up" || a === "slide_left") || pin >= 1) dy += 0.05 * (1 - q); op *= q; }
  }
  return { sx, sy, op, dx, dy };
}
function edTlTyped(o, t, text) {
  if (o.look?.in !== "typewriter") return text;
  const n = Math.max(1, text.length), d = Math.min(o.look.anim_s ?? edTlSpec().anim_s, (o.end_s - o.start_s) / 2) * 1000;
  const step = Math.max(d, Math.min(1500, 40 * n)) / n;
  return text.slice(0, Math.floor((t - o.start_s) * 1000 / step) + 1);
}
// The inline style (and inner span style) of a text with a look, at time t
function edTlStyle(o, t, size, y, scale) {
  const s = ed.st, lk = o.look || {}, [fam, wt] = edTlFamily(o), fs = size * scale; // libass px: outline, shadow, box, spacing
  const align = lk.align || "center", bar = o.style === "bar";
  const x = bar ? 0.5 : lk.x ?? { left: 0.06, center: 0.5, right: 0.94 }[align];
  const an = bar ? -50 : { left: 0, center: -50, right: -100 }[align];
  const m = edTlAnim(o, t), def = { hook: 0.1, caps: 0.083, plain: 0.07, bar: 0 }[o.style] ?? 0.07;
  const out = lk.outline ?? def, sh = lk.shadow ?? (o.style === "hook" ? 0.03 : 0);
  const origin = { left: "0% 50%", center: "50% 50%", right: "100% 50%" }[bar ? "center" : align];
  let box = `left:${(x + m.dx) * 100}%;top:${(y + m.dy) * 100}%;right:auto;max-width:${86}%;width:max-content;text-align:${bar ? "center" : align};`
    + `transform:translate(${an}%,-50%) scale(${m.sx.toFixed(3)},${m.sy.toFixed(3)});transform-origin:${origin};opacity:${m.op.toFixed(3)};`
    + `font-family:${fam},Arial,sans-serif;font-weight:${wt};letter-spacing:${((lk.spacing || 0) * fs).toFixed(1)}px;`;
  let inner = "";
  if (lk.bg) {
    const a = lk.bg_a ?? 0.85, hex = lk.bg, pad = Math.max(4 * scale, fs * 0.22);
    inner = `background:rgba(${parseInt(hex.slice(1, 3), 16)},${parseInt(hex.slice(3, 5), 16)},${parseInt(hex.slice(5, 7), 16)},${a});padding:${pad * 0.5}px ${pad}px;box-decoration-break:clone;-webkit-box-decoration-break:clone;-webkit-text-stroke:0;`;
    box += "-webkit-text-stroke:0;line-height:1.5;";
  } else box += `-webkit-text-stroke:${(out * fs * 2).toFixed(1)}px ${lk.outline_c || "#000"};`;
  if (sh > 0) box += `text-shadow:${(sh * fs).toFixed(1)}px ${(sh * fs).toFixed(1)}px 0 rgba(0,0,0,.6);`;
  return { box, inner };
}

// ---------- editing ----------
function edTlPct(v) { return Math.round(v * 100) + "%"; }
function edTlSec(v) { return v.toFixed(2) + " s"; }
function edLook(i, key, val, live) {
  const o = ed.st.overlays[i]; if (!o) return;
  const lk = { ...(o.look || {}) };
  if (val === null || val === "" || val === undefined) delete lk[key]; else lk[key] = val;
  o.look = lk; o.owner = "user";
  ed.pending = { font: "Change font", outline: "Change outline", shadow: "Change shadow", bg: "Text background", align: "Align text", in: "Text animation", out: "Text animation", anim_s: "Animation length" }[key] || "Change text look";
  edDrawText(edNow()); if (!live) edInspector(); else edCommitSoon();
}
function edLookSet(i, look, color, label) {
  const o = ed.st.overlays[i]; if (!o) return;
  const keep = {}; for (const k of ["x", "align", "in", "out", "anim_s"]) if (o.look?.[k] != null) keep[k] = o.look[k];
  o.look = { ...look, ...keep }; if (color != null) o.color = color; o.owner = "user";
  ed.pending = label; edDrawText(edNow()); edInspector(); edCommit();
}
function edLookFav(i) {
  const o = ed.st.overlays[i]; if (!o) return;
  const { x, align, ...look } = o.look || {};
  edTl.favs.unshift({ look, color: o.color || "" }); edTl.favs = edTl.favs.slice(0, 8);
  localStorage.setItem("sphura_txt_favs", JSON.stringify(edTl.favs)); toast("Saved to your looks"); edInspector();
}
function edLookUnfav(k) { edTl.favs.splice(k, 1); localStorage.setItem("sphura_txt_favs", JSON.stringify(edTl.favs)); edInspector(); }
function edTlPreview(i, which) {
  // Plays the text's animation: loops its first or last second
  const o = ed.st.overlays[i]; if (!o) return;
  const d = (o.look?.anim_s ?? edTlSpec().anim_s) + 0.6;
  ed.loop = which === "out" ? [Math.max(o.start_s, o.end_s - d), o.end_s] : [o.start_s, Math.min(o.end_s, o.start_s + d)];
  edDraw(); edToolbar(); edGoto(ed.loop[0]); if ($("#edvid").paused) edPlay();
}
function edTxtLookBox(i) {
  const o = ed.st.overlays[i], lk = o.look || {}, sp = edTlSpec(), bar = o.style === "bar";
  const set = (k, v, live) => `edLook(${i},'${k}',${v}${live ? ",true" : ""})`;
  const slider = (k, label, lo, hi, step, def, fmt) => `<div class="edrow"><label>${label}</label><input type="range" min="${lo}" max="${hi}" step="${step}" value="${lk[k] ?? def}" aria-label="${label}"
      oninput="${set(k, "+this.value", true)};this.nextElementSibling.textContent=${fmt}(+this.value)" onchange="edInspector()"><span class="val">${window[fmt](lk[k] ?? def)}</span></div>`;
  const pct = "edTlPct";
  const presets = TXT_PRESETS.map(([n, look, c], k) => {
    const [fam, wt] = edTlFamily({ look, style: o.style });
    return `<button class="txpre" onclick="edLookSet(${i},TXT_PRESETS[${k}][1],TXT_PRESETS[${k}][2],'Text look: ${n}')" title="${n}"
      style="font-family:${fam},Arial;font-weight:${wt};color:${c};${look.bg ? `background:${look.bg};` : ""}-webkit-text-stroke:${look.bg ? 0 : 1}px ${look.outline_c || "#000"}">Aa</button>`;
  }).join("") + edTl.favs.map((f, k) => {
    const [fam, wt] = edTlFamily({ look: f.look, style: o.style });
    return `<span class="txfav"><button class="txpre" onclick="edLookSet(${i},edTl.favs[${k}].look,edTl.favs[${k}].color,'Apply saved look')" title="Your saved look"
      style="font-family:${fam},Arial;font-weight:${wt};color:${f.color || "#fff"};${f.look.bg ? `background:${f.look.bg};` : ""}">Aa</button><i onclick="edLookUnfav(${k})" title="Remove">×</i></span>`;
  }).join("");
  const opts = (m, cur, none) => `<option value="${none === "None" ? "none" : ""}">${none}</option>` + Object.entries(m).map(([k, l]) => `<option value="${k}" ${k === cur ? "selected" : ""}>${esc(l)}</option>`).join("");
  return `<div class="sect"><h2>Look</h2>
    <div class="txpres">${presets}<button class="txpre add" onclick="edLookFav(${i})" title="Save this text's look to reuse it">+</button></div>
    <div class="edrow"><label>Font</label><select class="grow" aria-label="Font" onchange="${set("font", "this.value")}">
      ${Object.entries(sp.fonts).map(([k, f]) => `<option value="${k}" ${k === (lk.font || "") ? "selected" : ""} style="font-family:'${f.family}'">${esc(f.label)}</option>`).join("").replace(`<option value="arial_black" `, `<option value="arial_black" ${lk.font ? "" : "selected"} `)}</select></div>
    ${bar ? "" : `<div class="edrow"><label>Align</label><span class="edseg" role="group" aria-label="Alignment">${["left", "center", "right"].map(a => `<button class="${(lk.align || "center") === a ? "on" : ""}" aria-pressed="${(lk.align || "center") === a}" onclick="edLook(${i},'x',null,true);${set("align", `'${a}'`)}">${{ left: "Left", center: "Centre", right: "Right" }[a]}</button>`).join("")}</span></div>`}
    ${lk.bg ? "" : `${slider("outline", "Outline", 0, 0.25, 0.01, { hook: 0.1, caps: 0.083, plain: 0.07, bar: 0 }[o.style] ?? 0.07, pct)}
    <div class="edrow"><label>Outline colour</label><input type="color" aria-label="Outline colour" value="${lk.outline_c || "#000000"}" oninput="${set("outline_c", "this.value", true)}"></div>`}
    ${slider("shadow", "Shadow", 0, 0.2, 0.01, o.style === "hook" ? 0.03 : 0, pct)}
    ${slider("spacing", "Spacing", -0.1, 0.5, 0.01, 0, pct)}
    <div class="edrow"><label>Background</label><label class="small"><input type="checkbox" ${lk.bg ? "checked" : ""} onchange="${set("bg", "this.checked?'#000000':null")}"> Box</label>
      ${lk.bg ? `<input type="color" aria-label="Box colour" value="${lk.bg}" oninput="${set("bg", "this.value", true)}">` : ""}</div>
    ${lk.bg ? slider("bg_a", "Box opacity", 0.1, 1, 0.05, 0.85, pct) : ""}
    <div class="row" style="margin-top:6px"><button class="small" onclick="edLookSet(${i},{},'','Reset text look')" ${o.look && Object.keys(o.look).length ? "" : "disabled"}>Reset look</button>
      ${bar ? "" : `<span class="small faint grow">Drag the text on the preview to place it anywhere.</span>`}</div></div>
    <div class="sect"><h2>Animation</h2>
    <div class="edrow"><label>In</label><select class="grow" aria-label="Animation in" onchange="${set("in", "this.value")};edTlPreview(${i},'in')">${opts(sp.in, lk.in ?? (o.style === "hook" ? "pop" : ""), "None")}</select></div>
    <div class="edrow"><label>Out</label><select class="grow" aria-label="Animation out" onchange="${set("out", "this.value")};edTlPreview(${i},'out')">${opts(sp.out, lk.out || "", "No animation")}</select></div>
    ${slider("anim_s", "Length", 0.1, 2, 0.05, sp.anim_s, "edTlSec")}
    <div class="row" style="margin-top:6px"><button class="small" onclick="edTlPreview(${i},'in')">${ic("play")} Play in</button><button class="small" onclick="edTlPreview(${i},'out')">${ic("play")} Play out</button></div></div>`;
}

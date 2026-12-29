// AI Super Resolution: the editor's settings, the export choice and the before/after viewer.
// The work happens at export (application/superres.py); the editor's own preview stays fast.
const SR = { info: null, id: null, at: 0, busy: false, timer: null };
const SR_LOOKS = [["auto", "Auto", "Picks Natural, or Clean up for a heavily compressed recording"], ["natural", "Natural", "Rebuilt detail that stays true to the game"], ["crisp", "Crisp", "Stronger edges and texture"], ["clean", "Clean up", "Removes the most blocks and noise"]];
const srCfg = () => { const c = ed.st.super_res || {}; return { on: !!c.on, target: c.target || SR.info?.suggested || 1440, look: c.look || "auto", skip: c.skip || [] }; };
const srTime = s => s == null ? "" : s === 0 ? "ready" : s < 60 ? "under a minute" : s < 3600 ? `about ${Math.round(s / 60)} min` : `about ${(s / 3600).toFixed(1)} h`;
const srSize = t => SR.info?.sizes.find(x => x.target === t);

async function srLoad(force) {
  // Hardware, sizes and times for this Short; asked again after an edit changes its length
  const id = ed?.st?.id; if (!id || SR.busy || (!force && SR.id === id && Date.now() - SR.at < 15000)) return;
  SR.busy = true;
  try { const r = await api(`/v1/clips/${id}/super-res`); if (ed?.st?.id !== id) return; SR.info = r; SR.id = id; }
  catch (e) { SR.info = { supported: false, why: e.message, sizes: [], setup: {} }; SR.id = id; }
  finally { SR.busy = false; SR.at = Date.now(); }
  srDraw();
  if (SR.info?.setup?.running) { clearTimeout(SR.timer); SR.timer = setTimeout(() => srLoad(true), 1500); }
}
function srDraw() { const b = $("#srbox"); if (b) b.innerHTML = srInner(); const x = $("#srexp"); if (x) x.innerHTML = srExportRow(); }
function srSet(ch, name = "Edit Super Resolution") {
  ed.st.super_res = { ...srCfg(), ...ch }; ed.pending = name; edCommit(); srDraw();
  if (ch.skip || ch.on != null) setTimeout(() => srLoad(true), 2200);  // once the edit is saved, the time follows
}
function srPartOff(i) { const [a, b] = ed.st.segments[i], m = (a + b) / 2; return srCfg().skip.some(([x, y]) => x <= m && m <= y); }
function srPart(i) {
  const [a, b] = ed.st.segments[i], m = (a + b) / 2, c = srCfg(), off = srPartOff(i);
  srSet({ skip: off ? c.skip.filter(([x, y]) => !(x <= m && m <= y)) : [...c.skip, [a, b]] }, `${off ? "Upscale" : "Don't upscale"} part ${i + 1}`);
}
function srBox() {
  if (SR.id !== ed.st.id) SR.info = null;
  setTimeout(srLoad, 0);
  return `<div class="sect"><h2>Super Resolution</h2><div id="srbox">${srInner()}</div></div>`;
}
function srSetupHtml(i) {
  const u = i.setup || {};
  return u.running ? `<div class="edhint"><span class="spin"></span> Setting up: ${esc(u.step)}</div>`
    : `${u.error ? `<div class="small err">${esc(u.error)}</div>` : ""}<div class="edrow"><button onclick="srSetup()">${u.error ? "Try again" : "Set up Super Resolution"}</button></div><div class="edhint">Downloads PyTorch for your GPU once (about 3 GB). It runs on this PC and costs nothing.</div>`;
}
function srInner() {
  const i = SR.info, c = srCfg();
  if (!i) return `<div class="edhint"><span class="spin"></span> Checking your GPU…</div>`;
  if (!i.supported) return `<div class="edhint">${esc(i.why)}</div>${c.on ? `<button class="small" onclick="srSet({on:false},'Turn off Super Resolution')">Turn off for this Short</button>` : ""}`;
  if (!i.ready) return srSetupHtml(i);
  if (i.hdr) return `<div class="edhint">HDR recordings aren't supported yet.</div>`;
  const n = ed.st.segments.length, on = ed.st.segments.filter((_, k) => !srPartOff(k)).length, z = srSize(c.target);
  const seg = (list, cur, key, label) => `<span class="edseg" role="group" aria-label="${label}">${list.map(([k, l, t]) => `<button class="${k === cur ? "on" : ""}" aria-pressed="${k === cur}" title="${esc(t || "")}" onclick="srSet({${key}:${typeof k === "number" ? k : `'${k}'`}})">${l}</button>`).join("")}</span>`;
  return `<label class="small" style="display:block"><input type="checkbox" ${c.on ? "checked" : ""} onchange="srSet({on:this.checked},this.checked?'Turn on Super Resolution':'Turn off Super Resolution')"> Upscale the footage with AI when exporting</label>
    ${c.on ? `<div class="edrow"><label>Size</label>${seg(i.sizes.map(x => [x.target, x.name, x.gains ? `${x.scale}x this recording` : "The recording is already this sharp"]), c.target, "target", "Export size")}</div>
    <div class="edrow"><label>Look</label>${seg(SR_LOOKS, c.look, "look", "Look")}</div>
    ${n > 1 ? `<details ${SR.parts ? "open" : ""} ontoggle="SR.parts=this.open"><summary>Parts: ${on === n ? `all ${n}` : `${on} of ${n}`}</summary><div class="srparts">${ed.st.segments.map((g, k) => `<button class="small ${srPartOff(k) ? "" : "on"}" aria-pressed="${!srPartOff(k)}" onclick="srPart(${k})" title="Part ${k + 1}, ${(g[1] - g[0]).toFixed(1)} s">${k + 1}</button>`).join("")}</div></details>` : ""}` : ""}
    <div class="edrow"><button onclick="srCompare()">Compare before and after</button></div>
    <div class="edhint">${c.on ? `${!on ? "No part is selected, so nothing is upscaled. " : z && !z.gains ? `Your recording is ${esc(i.source)}, already sharp enough for this size: this cleans it up more than it adds detail. ` : ""}${z?.seconds === 0 ? "This is already upscaled, so exporting adds no time. " : z?.seconds != null ? `Adds ${srTime(z.seconds)} to the export on your ${esc(i.gpu)}. ` : `Compare once to get a time estimate for your ${esc(i.gpu)}. `}${z?.heavy ? "4K is slow with this much GPU memory. " : ""}Captions and the banner are drawn after it, so they stay sharp.` : "Rebuilds edges and texture and removes compression blocks, on your own GPU."}</div>`;
}
async function srSetup() { try { await api("/v1/super-res/setup", { method: "POST" }); } catch (e) { toast(e.message); } srLoad(true); }

// ---------- In the export panel
function srExportRow() {
  const i = SR.info, c = srCfg(); if (!i?.supported || !i.ready || i.hdr) return "";
  const z = srSize(c.target);
  return `<div class="edrow"><label for="srexpq">Upscale</label><select id="srexpq" class="grow" onchange="srExportPick(this.value)">
    <option value="" ${c.on ? "" : "selected"}>Off</option>${i.sizes.map(x => `<option value="${x.target}" ${c.on && c.target === x.target ? "selected" : ""}>${x.name}, up to 60 fps${x.seconds != null ? ` · ${srTime(x.seconds)}` : ""}</option>`).join("")}</select></div>
    ${c.on ? `<div class="edhint">${z?.seconds == null ? "The first export measures how fast your GPU is. " : ""}You can cancel at any time; finished parts are kept for the next export.</div>` : ""}`;
}
function srExportPick(v) { srSet(v ? { on: true, target: +v } : { on: false }, v ? "Turn on Super Resolution" : "Turn off Super Resolution"); edExportPanel(true); }

// ---------- Before / after
function srCompare() {
  if ($("#srdlg")) return;
  const v = $("#edvid"); v?.pause();
  const d = document.createElement("div"); d.id = "srdlg"; d.className = "edhelpdlg"; d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-label", "Super Resolution, before and after");
  d.innerHTML = `<div class="card srcard"><div class="row"><h2 class="grow" style="margin:0">Before and after</h2><button class="ghost icon" onclick="srClose()" aria-label="Close" title="Close (Esc)">${ic("x")}</button></div>
    <div id="srview" class="srview"></div>
    <div class="row" id="srbar"></div></div>`;
  d.addEventListener("keydown", e => { e.stopPropagation(); if (e.key === "Escape") srClose(); });
  d.addEventListener("pointerdown", e => { if (e.target === d) srClose(); });
  document.body.appendChild(d); d.querySelector("button").focus();
  const p = ed.orig ? $("#edvid")?.currentTime || 0 : edOutToSrc(edNow());
  srRun(Number.isFinite(p) ? p : ed.st.segments[0][0]);
}
function srClose() {
  const d = $("#srdlg"); if (!d) return; d.remove(); cancelAnimationFrame(SR.raf);
  if (SR.making) { SR.making = false; api(`/v1/clips/${ed.st.id}/super-res/preview`, { method: "DELETE" }).catch(() => {}); }
  srLoad(true);
}
async function srRun(at) {
  const id = ed.st.id, c = srCfg(); SR.src = at; SR.making = true;
  const show = (html, bar = "") => { const v = $("#srview"); if (v) { v.className = "srview wait"; v.innerHTML = html; $("#srbar").innerHTML = bar; } };
  show(`<div><span class="spin"></span> Starting the GPU</div>`);
  try {
    await api(`/v1/clips/${id}/super-res/preview`, { method: "POST", body: { at_s: at, target: c.target, look: c.look } });
    for (;;) {
      await new Promise(r => setTimeout(r, 600));
      if (!$("#srdlg") || ed?.st?.id !== id) return;
      const s = await api(`/v1/clips/${id}/super-res/preview`);
      if (s.error) throw new Error(s.error);
      if (!s.busy) { SR.making = false; if (s.token) srShow(id, s.token); return; }
      show(`<div><span class="spin"></span> ${esc(s.step)}${s.progress ? ` ${Math.round(s.progress * 100)}%` : ""}</div><div class="bar"><i style="width:${Math.round(s.progress * 100)}%"></i></div>`, `<span class="grow small muted">One second of this moment, at ${srSize(c.target)?.name || ""}.</span><button onclick="srClose()">Cancel</button>`);
    }
  } catch (e) { SR.making = false; show(`<div class="err">${esc(e.message)}</div>`, `<span class="grow"></span><button onclick="srRun(${at})">Try again</button>`); }
}
function srShow(id, token) {
  const box = $("#srview"); if (!box) return;
  box.className = "srview"; box.dataset.zoom = SR.zoom || "fit";
  const url = w => `/v1/clips/${id}/super-res/${w}.mp4?v=${token}`;
  box.innerHTML = `<div class="srstage"><video class="srb" src="${url("before")}" muted playsinline loop></video><video class="sra" src="${url("after")}" muted playsinline></video><i class="srline"></i><span class="srt l">Before</span><span class="srt r">After</span></div>`;
  $("#srbar").innerHTML = `<button id="srplay" onclick="srPlay()">Pause</button><input type="range" class="grow" min="0" max="100" value="50" aria-label="Where before ends and after begins" oninput="srSplit(this.value)"><span class="edseg" role="group" aria-label="Zoom">${[["fit", "Fit"], ["full", "100%"]].map(([k, l]) => `<button class="${(SR.zoom || "fit") === k ? "on" : ""}" onclick="srZoom('${k}')">${l}</button>`).join("")}</span>`;
  srSplit(50);
  const st = box.querySelector(".srstage"), [b, a] = box.querySelectorAll("video");
  const drag = e => { const r = st.getBoundingClientRect(), x = Math.min(100, Math.max(0, (e.clientX - r.left) / r.width * 100)); srSplit(x); const s = $("#srbar input"); if (s) s.value = x; };
  st.onpointerdown = e => { st.setPointerCapture(e.pointerId); st.onpointermove = drag; drag(e); };
  st.onpointerup = st.onpointercancel = () => { st.onpointermove = null; };
  Promise.all([b, a].map(v => new Promise(ok => { v.readyState >= 2 ? ok() : v.onloadeddata = ok; v.onerror = ok; }))).then(() => {
    b.play().catch(() => {}); a.play().catch(() => {});
    const tick = () => {  // two players drift: the after one follows
      if (!$("#srdlg")) return;
      if (Math.abs(a.currentTime - b.currentTime) > 0.034) a.currentTime = b.currentTime;
      if (a.paused !== b.paused) b.paused ? a.pause() : a.play().catch(() => {});
      SR.raf = requestAnimationFrame(tick);
    }; tick();
  });
}
function srSplit(x) { $("#srview .srstage")?.style.setProperty("--x", x + "%"); }
function srPlay() { const b = $("#srview .srb"); if (!b) return; b.paused ? b.play() : b.pause(); $("#srplay").textContent = b.paused ? "Play" : "Pause"; }
function srZoom(k) { SR.zoom = k; $("#srview").dataset.zoom = k; document.querySelectorAll("#srbar .edseg button").forEach((b, i) => b.classList.toggle("on", (i === 0) === (k === "fit"))); }

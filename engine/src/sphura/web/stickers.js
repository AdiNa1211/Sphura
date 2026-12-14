// Stickers and memes in the editor: a picker tab, images drawn live on the preview, and a
// Stickers track. They live in ed.st.stickers; positions are shares of the whole frame.
const edStk = { src: "emoji", q: "", items: [], page: 0, more: false, busy: false, err: "", lib: null, t: 0 };
const STK_SIZE = { emoji: 0.22, meme: 0.5, mine: 0.35 };

async function edStkLoad(more) {
  if (edStk.busy) return;
  edStk.busy = true; edStk.err = ""; if (!more) { edStk.page = 0; edStk.items = []; }
  edStkTabDraw();
  try {
    if (edStk.src === "mine") {
      edStk.items = (await api("/v1/stickers/library")).items; edStk.more = false;
    } else {
      const r = await api(`/v1/stickers/browse?source=${edStk.src}&q=${encodeURIComponent(edStk.q)}&page=${edStk.page}`);
      edStk.items = more ? [...edStk.items, ...r.items] : r.items; edStk.more = r.more;
    }
  } catch (e) { edStk.err = e.message; }
  edStk.busy = false; edStkTabDraw();
}
function edStkSource(src) { edStk.src = src; edStk.q = ""; edStkLoad(); }
function edStkSearch(v) { clearTimeout(edStk.t); edStk.q = v; edStk.t = setTimeout(() => edStkLoad(), 350); }
function edStkTabDraw() { if (ed && ed.tab === "stickers") edInspector(); }

function edStkTab() {
  if (!edStk.items.length && !edStk.busy && !edStk.err && !edStk.started) { edStk.started = true; setTimeout(() => edStkLoad(), 0); }
  const srcs = [["emoji", "Emoji"], ["memes", "Memes"], ["mine", "My stickers"]];
  const cards = edStk.items.map((it, k) => `<button class="stkcard" onclick="edStkPick(${k})" title="${esc(it.name)}" aria-label="Add ${esc(it.name)}">
      <img src="${esc(it.url)}" alt="" loading="lazy" draggable="false" onerror="edStkFallback(${k}, this)"></button>`).join("");
  return `<div class="sect"><h2>Stickers</h2>
    <div class="edseg" role="group" aria-label="Sticker source" style="margin-bottom:8px">${srcs.map(([k, l]) => `<button class="${edStk.src === k ? "on" : ""}" aria-pressed="${edStk.src === k}" onclick="edStkSource('${k}')">${l}</button>`).join("")}</div>
    ${edStk.src === "mine" ? "" : `<input type="search" class="grow" style="width:100%" placeholder="${edStk.src === "emoji" ? "Search emoji: fire, skull, laughing…" : "Search meme templates…"}" aria-label="Search stickers" value="${esc(edStk.q)}" oninput="edStkSearch(this.value)">`}
    <div class="row" style="margin:8px 0"><label class="btn small"><input type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden onchange="edStkUpload(this)">${ic("plus")} Add your own image</label></div>
    ${edStk.err ? `<div class="edhint" style="color:var(--bad)">${esc(edStk.err)}</div>` : ""}
    <div class="stkgrid">${cards}</div>
    ${edStk.busy ? `<div class="edhint"><span class="spin"></span> Loading…</div>` : edStk.items.length ? "" : edStk.err ? "" : `<div class="edhint">${edStk.src === "mine" ? "Stickers you add or use show up here." : "Nothing found."}</div>`}
    ${edStk.more && !edStk.busy ? `<div class="row" style="margin-top:8px"><button onclick="edStkPage()">Show more</button></div>` : ""}
    <div class="edhint">Click one to put it on the Short at the playhead, then drag it on the preview. Emoji: Google Noto (Apache 2.0). Meme templates: imgflip.</div></div>`;
}
// Tries the next image host for a card; hides it when none work.
function edStkFallback(k, img) {
  const it = edStk.items[k], next = it && it.alt && it.alt.shift();
  if (next) { it.url = next; img.src = next; } else img.parentNode.hidden = true;
}
function edStkPage() { edStk.page++; edStkLoad(true); }

async function edStkPick(k) {
  const it = edStk.items[k]; if (!it) return;
  try {
    const lib = it.id ? it : await api("/v1/stickers/import", { method: "POST", body: { url: it.url, name: it.name, group: it.group } });
    edStkAdd(lib);
  } catch (e) { toast(e.message); }
}
async function edStkUpload(input) {
  for (const f of input.files) {
    try {
      const r = await fetch(`/v1/stickers/upload?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      const lib = await r.json(); if (input.files.length === 1) edStkAdd(lib);
    } catch (e) { toast(e.message); }
  }
  input.value = ""; if (edStk.src === "mine") edStkLoad(); else toast("Added to My stickers");
}
function edStkAdd(lib) {
  if (ed.orig) return toast("Go back to the Short to add a sticker");
  const s = ed.st, total = edTotal(), a = Math.min(edNow(), Math.max(0, total - 0.5)), n = (s.stickers ??= []).length;
  if (n >= 30) return toast("That's plenty of stickers: 30 is the most");
  const w = STK_SIZE[lib.group] ?? 0.3, jitter = (n % 4) * 0.04;
  s.stickers.push({ sticker_id: lib.id, url: lib.url, name: lib.name || "", start_s: +a.toFixed(2), end_s: +Math.min(total, a + 2.5).toFixed(2), x: 0.5 + jitter, y: 0.4 + jitter, w, rot: 0, opacity: 1 });
  ed.sel = { kind: "stk", i: s.stickers.length - 1 }; ed.multi = [];
  edDraw(); edInspector(); edDrawText(edNow()); edCommit(`Add sticker`);
}

// ---------- preview ----------
function edStkHtml(t) {
  return (ed.st.stickers || []).map((o, i) => {
    if (t < o.start_s || t > o.end_s) return "";
    const on = edIsSel("stk", i);
    return `<div class="edstk ${on ? "on" : ""}" data-s="${i}" style="left:${o.x * 100}%;top:${o.y * 100}%;width:${o.w * 100}%;opacity:${o.opacity ?? 1};transform:translate(-50%,-50%) rotate(${o.rot || 0}deg)">
      <img src="${esc(o.url)}" alt="" draggable="false">${on ? ["tl", "tr", "bl", "br"].map(c => `<i class="edsz ${c}" title="Drag a corner to resize"></i>`).join("") : ""}</div>`;
  }).join("");
}
function edStkBind(box) {
  box.querySelectorAll(".edstk").forEach(el => {
    const i = +el.dataset.s;
    el.onpointerdown = ev => ev.target.classList.contains("edsz") ? edStkScale(ev, i) : edStkMove(ev, i);
    el.onwheel = ev => { ev.preventDefault(); edStkSet(i, "w", ed.st.stickers[i].w * (ev.deltaY < 0 ? 1.06 : 0.94), true); };
  });
}
function edStkSet(i, key, v, live) {
  const o = ed.st.stickers[i]; if (!o) return;
  const lim = { w: [0.03, 1.5], rot: [-180, 180], opacity: [0.05, 1], x: [0, 1], y: [0, 1] }[key];
  o[key] = lim ? Math.round(Math.min(lim[1], Math.max(lim[0], +v)) * 1000) / 1000 : v;
  ed.pending = { w: "Resize sticker", rot: "Turn sticker", opacity: "Sticker opacity" }[key] || "Change sticker";
  edDrawText(edNow()); if (!live) edInspector(); else edCommitSoon();
}
function edCommitSoon() { clearTimeout(ed.inT); ed.inT = setTimeout(() => edCommit(), 400); }
function edStkMove(ev, i) {
  ev.preventDefault(); ev.stopPropagation();
  if (!edIsSel("stk", i)) { ed.sel = { kind: "stk", i }; ed.multi = []; edMarkSel(); edInspector(); }
  const o = ed.st.stickers[i], fr = $("#edframe").getBoundingClientRect(), dx = o.x - (ev.clientX - fr.left) / fr.width, dy = o.y - (ev.clientY - fr.top) / fr.height;
  ed.pending = "Move sticker";
  const move = e => {
    o.x = Math.min(1, Math.max(0, (e.clientX - fr.left) / fr.width + dx)); o.y = Math.min(1, Math.max(0, (e.clientY - fr.top) / fr.height + dy));
    edDrawText(edNow());
  };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); edCommit(); edInspector(); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}
function edStkScale(ev, i) {
  ev.preventDefault(); ev.stopPropagation();
  const o = ed.st.stickers[i], fr = $("#edframe").getBoundingClientRect(), cx = fr.left + o.x * fr.width, cy = fr.top + o.y * fr.height;
  const d0 = Math.hypot(ev.clientX - cx, ev.clientY - cy), w0 = o.w; ed.pending = "Resize sticker";
  const move = e => { o.w = Math.min(1.5, Math.max(0.03, w0 * Math.hypot(e.clientX - cx, e.clientY - cy) / Math.max(d0, 1))); edDrawText(edNow()); };
  const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); edCommit(); edInspector(); };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}

// ---------- timeline ----------
function edStkBlocks(total, pps) {
  const lanes = [];
  const html = (ed.st.stickers || []).map((o, i) => {
    let lane = lanes.findIndex(end => end <= o.start_s + 0.01); if (lane < 0) { lane = lanes.length; lanes.push(0); } lanes[lane] = o.end_s;
    return `<div class="edblk txt stk ${edIsSel("stk", i) ? "on" : ""}" data-stk="${i}" title="${esc(o.name || "Sticker")} · drag to move, drag its right edge to change how long it shows" style="transform:translateX(${o.start_s * pps}px);width:${Math.max(8, (Math.min(o.end_s, total) - o.start_s) * pps)}px;top:${4 + lane * 28}px">
      <span><img src="${esc(o.url)}" alt="" draggable="false">${esc(o.name || "Sticker")}</span><i class="h r" title="Drag to change how long it shows"></i></div>`;
  }).join("");
  return { html: html || `<span class="ednone">No stickers: pick one in the Stickers tab</span>`, lanes: lanes.length };
}
function edDragStk(ev, i) {
  if (!edIsSel("stk", i)) { ed.sel = { kind: "stk", i }; ed.multi = []; edMarkSel(); edInspector(); }
  const o = ed.st.stickers[i], s0 = o.start_s, e0 = o.end_s, total = edTotal(), resize = ev.target.classList.contains("r");
  ed.pending = resize ? "Change sticker length" : "Move sticker in time";
  edDrag(ev, (d, e) => {
    if (resize) { o.end_s = Math.max(o.start_s + 0.2, Math.min(total, e0 + d)); o.end_s = Math.max(o.start_s + 0.2, o.end_s + edSnapShift([o.end_s], e, { stk: i })); }
    else {
      const len = e0 - s0; o.start_s = Math.max(0, Math.min(total - len, s0 + d));
      o.start_s = Math.max(0, Math.min(total - len, o.start_s + edSnapShift([o.start_s, o.start_s + len], e, { stk: i }))); o.end_s = o.start_s + len;
    }
    edDrawText(edNow());
  }, () => { edDraw(); edInspector(); });
}
function edStkDuplicate(i) {
  const s = ed.st, o = s.stickers[i]; if (!o) return;
  if (s.stickers.length >= 30) return toast("30 stickers is the most");
  const len = o.end_s - o.start_s, a = Math.min(o.end_s, Math.max(0, edTotal() - len));
  s.stickers.push({ ...o, start_s: +a.toFixed(2), end_s: +(a + len).toFixed(2), x: Math.min(1, o.x + 0.06), y: Math.min(1, o.y + 0.06) });
  ed.sel = { kind: "stk", i: s.stickers.length - 1 }; ed.multi = [];
  edDraw(); edInspector(); edDrawText(edNow()); edCommit("Duplicate sticker");
}

// ---------- inspector ----------
function edStkInspector(i) {
  const o = ed.st.stickers[i], sl = (k, label, lo, hi, val, unit) => `<div class="edrow"><label>${label}</label><input type="range" min="${lo}" max="${hi}" step="1" value="${val}" aria-label="${label}"
      oninput="edStkSet(${i},'${k}',${k === "rot" ? "this.value" : "this.value/100"},true);this.nextElementSibling.textContent=this.value+'${unit}'"><span class="val">${val}${unit}</span></div>`;
  return `<h2>Sticker · ${(o.end_s - o.start_s).toFixed(1)} s</h2>
    <div class="stkprev"><img src="${esc(o.url)}" alt="${esc(o.name)}"></div>
    <div class="edrow"><label>Shows</label><input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Starts at" value="${edTC(o.start_s)}" onchange="edStkTime(${i},'start_s',edParseTC(this.value))"> to <input type="text" inputmode="decimal" class="edtc" spellcheck="false" aria-label="Ends at" value="${edTC(o.end_s)}" onchange="edStkTime(${i},'end_s',edParseTC(this.value))"></div>
    ${sl("w", "Size", 3, 150, Math.round(o.w * 100), "%")}
    ${sl("x", "Left–right", 0, 100, Math.round(o.x * 100), "%")}${sl("y", "Up–down", 0, 100, Math.round(o.y * 100), "%")}
    ${sl("rot", "Turn", -180, 180, Math.round(o.rot || 0), "°")}
    ${sl("opacity", "Opacity", 5, 100, Math.round((o.opacity ?? 1) * 100), "%")}
    <div class="edhint">Drag it on the preview to move it, drag a corner handle to resize, or scroll over it.</div>
    <div class="row" style="margin-top:10px"><button onclick="edStkDuplicate(${i})">${ic("copy")} Duplicate<kbd>D</kbd></button><button onclick="edStkSet(${i},'rot',0);edStkSet(${i},'opacity',1)">Reset look</button><div class="grow"></div><button onclick="edDelete()">${ic("trash")} Delete<kbd>Del</kbd></button></div>`;
}
function edStkTime(i, k, v) {
  const o = ed.st.stickers[i]; if (!o || !isFinite(v)) return edInspector();
  o[k] = Math.max(0, Math.min(edTotal(), +v)); if (o.end_s <= o.start_s) { if (k === "start_s") o.end_s = o.start_s + 0.5; else o.start_s = Math.max(0, o.end_s - 0.5); }
  ed.pending = "Change sticker timing"; edDraw(); edDrawText(edNow()); edInspector(); edCommit();
}

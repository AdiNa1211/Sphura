// Best reactions: your own lines with what the game did to you, from every stream, ready to make.
const RX = { data: null, timer: null, picked: new Set(), show: 12 };
const RX_KIND = { claim: "Famous last words", fear: "Panic", denial: "Denial", shock: "Shock" };
const rxKey = m => m.project_id + "|" + m.id;
const rxBusy = () => RX.data.choosing.busy || RX.data.requests.some(r => r.status === "queued" || r.status === "working");

async function showReactions() {
  if (!edLeaveOk()) return;
  const seq = nav("reactions"); stopPolling(); leaveDownloads(); rlStop(); state.project = null; loadProjects();
  history.replaceState(null, "", "#best-reactions");
  $("#main").innerHTML = `<div class="muted"><span class="spin"></span> Reading what you said on your streams…</div>`;
  RX.show = 12; await rxLoad(seq, true);
}
async function rxLoad(seq = NAV.seq, first = false) {
  clearTimeout(RX.timer);
  try { RX.data = await api("/v1/reactions"); }
  catch (e) {
    if (navStale(seq)) return;
    if (first) $("#main").innerHTML = `<div class="empty"><b>Your reactions couldn't load</b><span class="err">${esc(e.message)}</span><div class="row"><button class="primary" onclick="showReactions()">Try again</button></div></div>`;
    else RX.timer = pollLater(rxLoad, 4000);
    return;
  }
  if (navStale(seq)) return;
  const been = new Set(RX.data.moments.filter(m => m.made).map(rxKey));
  RX.picked = new Set([...RX.picked].filter(k => !been.has(k)));
  first || !$("#rxgrid") ? rxDraw() : (rxWork(), rxGrid());
  if (rxBusy()) RX.timer = pollLater(rxLoad, 1500);
}
function rxDraw() {
  const d = RX.data;
  if (!d.moments.length) {
    $("#main").innerHTML = `<div class="empty"><b>No reactions found yet</b><span>SPHURA reads what you said, so a stream has to be analysed first. Open a stream and press Find best moments.</span></div>`;
    return;
  }
  $("#main").innerHTML = `<div class="pagehead"><div class="grow"><h1>Best reactions</h1>
    <div class="sub" style="white-space:normal">What you said, and what the game did to you right after. From every analysed stream. Each one becomes a vertical video for Shorts, Reels and TikTok, with captions and your face on the reaction.</div></div></div>
    <div class="card"><div class="row"><div class="grow"><b>Make the best ones for me</b><div class="small muted">${d.ai ? "The local AI watches the strongest moments first and drops the ones that need explaining." : "Ollama isn't running, so SPHURA goes by its own ranking and leaves Hindi lines without captions."} No stream is used more than twice.</div></div>
      <label class="small" for="rxn">How many</label><select id="rxn" style="width:auto">${[3, 5, 7, 10].map(n => `<option ${n === 5 ? "selected" : ""}>${n}</option>`).join("")}</select><button class="primary" id="rxbest" onclick="rxBest(this)">Make them</button></div></div>
    <div id="rxwork" aria-live="polite"></div>
    <div class="row" style="margin-top:var(--s4)"><h2 class="grow" style="margin:0">Or pick them yourself</h2><button id="rxmake" onclick="rxMake(this)" disabled>Make ticked</button></div>
    <div id="rxgrid" class="rxgrid"></div><div class="row" id="rxmore" style="margin-top:var(--s4)"></div>`;
  rxWork(); rxGrid();
}
function rxWork() {
  const c = RX.data.choosing, q = RX.data.requests, rows = [];
  if (c.busy) rows.push(`<div class="ssreq"><span class="ssdot"><span class="spin"></span></span><span class="grow">Choosing the best moments${c.of ? `: ${c.done + 1} of ${c.of} watched` : ""}</span></div>`);
  if (c.error) rows.push(`<div class="ssreq"><span class="err">${esc(c.error)}</span></div>`);
  for (const r of q) rows.push(`<div class="ssreq"><span class="ssdot">${r.status === "working" ? `<span class="spin"></span>` : r.status === "done" ? `<span style="color:var(--good)">${ic("check")}</span>` : r.status === "failed" ? `<span class="err">${ic("x")}</span>` : ""}</span>
    <span class="grow"><b>${esc(r.title)}</b>${r.error ? `<div class="small err">${esc(r.error)}</div>` : ""}</span><span class="small muted">${esc(r.status === "done" ? "Cut. It renders in Shorts Studio" : r.status === "queued" ? "Waiting" : r.step || "")}</span></div>`);
  if (q.some(r => r.status === "done")) rows.push(`<div class="ssreq"><span class="grow small muted">Watch and approve them under To review.</span><button onclick="showAllShorts('ready')">Open Shorts Studio</button></div>`);
  $("#rxwork").innerHTML = rows.length ? `<div class="card ssreqs">${rows.join("")}</div>` : "";
  $("#rxbest").disabled = !!c.busy;
}
function rxGrid() {
  const all = RX.data.moments, list = all.slice(0, RX.show);
  const html = list.map((m, i) => { const on = RX.picked.has(rxKey(m)); return `<div class="rx ${on ? "on" : ""}">
    <div class="rxpic"><img alt="" loading="lazy" src="/v1/lore/frame.jpg?asset=${m.asset}&t=${m.at}" onerror="this.remove()"><button class="icon" onclick="rxPlay(${i})" aria-label="Watch it" title="Watch it">${ic("play")}</button></div>
    <div class="rxtxt"><div class="small muted">${RX_KIND[m.kind] || ""} · about ${m.seconds} s${m.checked != null ? ` · AI ${m.checked}/10` : ""}${m.swears ? " · swearing" : ""}</div>
      <b>“${esc(m.quote)}”</b><div class="small muted">${esc(m.stream)}, ${hms(m.a)}</div>
      <label class="small"><input type="checkbox" ${on ? "checked" : ""} ${m.made ? "disabled" : ""} onchange="rxTick(${i}, this)"> ${m.made ? "Made already" : "Make this one"}</label></div></div>`; }).join("");
  const el = $("#rxgrid"); if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html; }
  $("#rxmore").innerHTML = all.length > RX.show ? `<button onclick="RX.show += 12; rxGrid()">Show more (${all.length - RX.show} left)</button>` : "";
  const n = RX.picked.size, b = $("#rxmake"); b.disabled = !n; b.textContent = n ? `Make ${n} ticked` : "Make ticked";
}
function rxTick(i, el) { const k = rxKey(RX.data.moments[i]); el.checked ? RX.picked.add(k) : RX.picked.delete(k); rxGrid(); }
async function rxSend(body, btn) {
  btn.disabled = true;
  try { await api("/v1/reactions", { method: "POST", body }); toast("SPHURA is on it"); } catch (e) { toast(e.message, 4000); }
  btn.disabled = false; rxLoad();
}
function rxBest(btn) { return rxSend({ count: +$("#rxn").value }, btn); }
async function rxMake(btn) {
  const picks = RX.data.moments.filter(m => RX.picked.has(rxKey(m))).map(m => ({ project_id: m.project_id, id: m.id, quote: m.quote }));
  RX.picked.clear(); await rxSend({ picks }, btn);
}
function rxPlay(i) {
  const m = RX.data.moments[i]; pvClose(); PV.back = document.activeElement; PV.each = true; PV.pid = m.project_id;
  PV.parts = [{ start_s: m.a, end_s: m.b, speed: 1, project_id: m.project_id }];
  const d = PV.d = document.createElement("div"); d.className = "askdlg pvdlg";
  d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-labelledby", "pvtitle");
  d.innerHTML = `<div class="card" tabindex="-1"><div class="row pvhead"><div class="grow"><h2 id="pvtitle">“${esc(m.quote)}”</h2><div class="small muted">${esc(m.stream)}</div></div>
      <button class="ghost icon" onclick="pvClose()" aria-label="Close" title="Close">${ic("x")}</button></div>
    <div class="pvgrid"><div class="pvview"><video id="pvv" playsinline preload="auto" onclick="pvToggle()"></video><div class="pverr" id="pverr" hidden>Can't play this recording here. It may have been moved.</div></div>
      <div class="pvside"><p class="small muted">The uncut moment. Silences are cut out when it is made.</p><ol class="pvlist">${m.lines.map(l => `<li class="small">${esc(l)}</li>`).join("")}</ol></div></div>
    <div class="row pvbar"><button class="icon" id="pvplay" onclick="pvToggle()"></button><span class="grow small muted" id="pvat"></span></div><div class="pvprog"><i id="pvprog"></i></div></div>`;
  d.onclick = e => { if (e.target === d) pvClose(); }; d.onkeydown = pvKey; document.body.appendChild(d); $(".card", d).focus();
  const v = $("#pvv"); v.onerror = () => { $("#pverr").hidden = false; };
  v.onplay = v.onpause = () => { const b = $("#pvplay"); if (b) { b.innerHTML = ic(v.paused ? "play" : "pause"); b.setAttribute("aria-label", v.paused ? "Play" : "Pause"); } };
  v.onplay(); pvGo(0); pvTick();
}

// Boss ranking: one or more streams in, one horizontal video out that ranks every boss.
const BV = { data: null, one: null, id: null, timer: null, picked: new Set(), minutes: 10, projects: [], find: "" };
const BV_COLOR = { S: "#E6192D", A: "#FF7D1A", B: "#FFC42D", C: "#37C06F", D: "#7FA5CB" };
const bvBusy = v => ["waiting", "reading", "making"].includes(v.status);
const bvTime = s => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;

async function showBossVideos(id) {
  if (!edLeaveOk()) return;
  const seq = nav("bossvideo"); stopPolling(); leaveDownloads(); rlStop(); state.project = null; loadProjects();
  BV.id = id || null; BV.one = null;
  history.replaceState(null, "", "#boss-ranking" + (id ? "/" + id : ""));
  await bvLoad(seq, true);
}
async function bvLoad(seq = NAV.seq, first = false) {
  clearTimeout(BV.timer);
  try {
    if (BV.id) BV.one = await api("/v1/boss-videos/" + BV.id);
    else {
      BV.data = await api("/v1/boss-videos");
      if (first) BV.projects = (await api("/v1/projects")).filter(p => !/^(Film|Lore|Reel) ·/.test(p.name));
    }
  } catch (e) {
    if (navStale(seq)) return;
    if (first) $("#main").innerHTML = `<div class="empty"><b>Boss ranking couldn't load</b><span class="err">${esc(e.message)}</span><div class="row"><button class="primary" onclick="showBossVideos()">Try again</button></div></div>`;
    else BV.timer = pollLater(bvLoad, 4000);
    return;
  }
  if (navStale(seq)) return;
  bvDraw(first);
  const busy = BV.id ? bvBusy(BV.one) : BV.data.videos.some(bvBusy);
  if (busy) BV.timer = pollLater(bvLoad, 1500);
}
function bvDraw(first) {
  if (BV.id) return bvDrawOne();
  if (!first && $("#bvlist")) { $("#bvlist").innerHTML = bvListHtml(); return; }
  $("#main").innerHTML = `<div class="pagehead"><div class="grow"><h1>Boss ranking</h1>
    <div class="sub" style="white-space:normal">One horizontal video that ranks every boss of your streams by how hard it was for you: tries, time and close losses. Works with any game that shows a health bar for its bosses.</div></div></div>
    <div class="card"><h2 style="margin-top:0">New video</h2>
      <div class="row"><input id="bvfind" class="grow" type="text" placeholder="Search your streams" aria-label="Search your streams" value="${attr(BV.find)}" oninput="BV.find=this.value;bvPick()">
        <label class="small" for="bvlen">Length, up to</label><select id="bvlen" style="width:auto" onchange="BV.minutes=+this.value">${BV.data.lengths.map(m => `<option value="${m}" ${m === BV.minutes ? "selected" : ""}>${m} minutes</option>`).join("")}</select></div>
      <div id="bvpick" class="bvstreams"></div>
      <div class="row"><div class="grow small muted" id="bvcount"></div><button class="primary" id="bvgo" onclick="bvStart(this)">Find the bosses</button></div>
      ${BV.data.ai ? "" : `<div class="small muted" style="margin-top:8px">Ollama isn't running, so boss names can't be read. You can type them in afterwards.</div>`}</div>
    <div id="bvlist">${bvListHtml()}</div>`;
  bvPick();
}
function bvPick() {
  const q = BV.find.trim().toLowerCase();
  const list = BV.projects.filter(p => BV.picked.has(p.id) || !q || p.name.toLowerCase().includes(q));
  $("#bvpick").innerHTML = list.map(p => `<label><input type="checkbox" value="${attr(p.id)}" ${BV.picked.has(p.id) ? "checked" : ""} onchange="bvTick(this)"> <span class="grow">${esc(p.name)}</span></label>`).join("") || `<div class="muted small">No stream fits that search.</div>`;
  bvCount();
}
function bvTick(el) { el.checked ? BV.picked.add(el.value) : BV.picked.delete(el.value); bvCount(); }
function bvCount() {
  const n = BV.picked.size;
  $("#bvcount").textContent = n ? `${n} stream${n > 1 ? "s" : ""} ticked. All streams of one playthrough together make the best ranking.` : "Tick the streams to rank.";
  $("#bvgo").disabled = !n;
}
async function bvStart(btn) {
  btn.disabled = true;
  try { const v = await api("/v1/boss-videos", { method: "POST", body: { streams: [...BV.picked], minutes: BV.minutes } }); BV.picked.clear(); showBossVideos(v.id); }
  catch (e) { toast(e.message, 4000); btn.disabled = false; }
}
function bvState(v) {
  return { waiting: "Waiting", reading: "Finding the bosses", review: "Ready for you to check", making: "Making the video", done: "Done", failed: "Didn't work" }[v.status] || v.status;
}
function bvListHtml() {
  const vs = BV.data.videos; if (!vs.length) return "";
  return `<h2>Your ranking videos</h2>` + vs.map(v => `<div class="card"><div class="row"><div class="grow"><b>${esc(v.title || v.name)}</b>
    <div class="small muted">${bvState(v)}${v.seconds ? ` · ${bvTime(v.seconds)}` : ""} · ${v.streams.length} stream${v.streams.length > 1 ? "s" : ""}</div>${bvBusy(v) ? bvBar(v) : v.error ? `<div class="small err">${esc(v.error)}</div>` : ""}</div>
    <button onclick="showBossVideos('${v.id}')">Open</button></div></div>`).join("");
}
const bvBar = v => `<div class="bvprog" role="progressbar" aria-valuenow="${Math.round(v.progress * 100)}" aria-valuemin="0" aria-valuemax="100"><i style="width:${Math.round(v.progress * 100)}%"></i></div><div class="small muted">${esc(v.step)}</div>`;

// ---------- one video ----------
function bvDrawOne() {
  const v = BV.one, busy = bvBusy(v);
  const typing = $("#bvtable")?.contains(document.activeElement);
  if (typing && !busy) return;
  $("#main").innerHTML = `<div class="pagehead"><div class="grow"><button onclick="showBossVideos()">All ranking videos</button><h1 style="margin-top:10px">${esc(v.title || v.name)}</h1>
    <div class="sub">${v.streams.map(s => esc(s.name)).join("<br>")}</div></div></div>
    ${busy ? `<div class="card" aria-live="polite"><div class="row"><b class="grow">${bvState(v)}</b><button onclick="bvDo('stop')">Stop</button></div>${bvBar(v)}<div class="small muted">You can keep using SPHURA.</div></div>` : ""}
    ${!busy && v.error ? `<div class="card"><span class="err">${esc(v.error)}</span>${v.bosses.length ? "" : `<div class="row" style="margin-top:10px"><button class="primary" onclick="bvDo('again')">Look again</button><button onclick="bvForget()">Remove</button></div>`}</div>` : ""}
    ${v.ready && !busy ? bvVideoHtml(v) : ""}
    ${v.bosses.length && !busy ? bvTableHtml(v) : ""}`;
}
function bvVideoHtml(v) {
  return `<div class="card"><video controls preload="metadata" style="width:100%;aspect-ratio:16/9;border-radius:10px;background:#000" src="/v1/boss-videos/${v.id}/video.mp4?t=${Math.round(v.seconds * 10)}"></video>
    <div class="row" style="margin-top:10px"><div class="grow small muted">${bvTime(v.seconds)}, horizontal, 1080p at 60 fps</div><button onclick="bvCopy('title')">Copy title</button><button onclick="bvCopy('about')">Copy description</button><button class="primary" onclick="bvDo('reveal')">Show in folder</button></div></div>`;
}
function bvCopy(k) { navigator.clipboard.writeText(BV.one[k] || "").then(() => toast("Copied"), () => toast("Copying isn't allowed here")); }
function bvTableHtml(v) {
  const n = v.bosses.filter(b => b.use).length;
  return `<div class="card"><h2 style="margin-top:0">Check the bosses</h2>
    <p class="small muted">Correct a name by typing. Two rows with the same name become one boss, for example two phases of one fight. Untick what isn't a boss.</p>
    <div id="bvtable" style="overflow:auto"><table class="bvt"><thead><tr><th>In</th><th>Tier</th><th>Boss</th><th class="n">Tries</th><th class="n">Minutes</th><th class="n">Closest loss</th><th>Beaten</th></tr></thead><tbody>
    ${v.bosses.map(b => `<tr class="${b.use ? "" : "off"}" data-k="${attr(b.key)}"><td><input type="checkbox" data-f="use" aria-label="Use ${attr(b.name)}" ${b.use ? "checked" : ""} onchange="bvSave()"></td>
      <td>${b.tier ? `<span class="bvtier" style="background:${BV_COLOR[b.tier]}">${b.tier}</span>` : ""}</td>
      <td><input type="text" data-f="name" maxlength="60" aria-label="Name" value="${attr(b.name)}" onchange="bvSave()"></td>
      <td class="n">${b.counted || b.tries}${b.counted && b.counted < b.tries ? `<span class="muted" title="Later rematches don't count"> of ${b.tries}</span>` : ""}</td><td class="n">${b.minutes ?? ""}</td><td class="n">${b.closest != null ? b.closest + "%" : ""}</td>
      <td><input type="checkbox" data-f="won" aria-label="${attr(b.name)} was beaten" ${b.won ? "checked" : ""} onchange="bvSave()"></td></tr>`).join("")}</tbody></table></div>
    ${v.streams.length > 1 ? `<details style="margin-top:12px"><summary class="small">Order of the streams</summary>${v.streams.map((s, i) => `<div class="row small" style="padding:4px 0"><span class="grow">${i + 1}. ${esc(s.name)}</span><button ${i ? "" : "disabled"} aria-label="Earlier" onclick="bvMove(${i},-1)">Earlier</button><button ${i < v.streams.length - 1 ? "" : "disabled"} aria-label="Later" onclick="bvMove(${i},1)">Later</button></div>`).join("")}</details>` : ""}
    <div class="row" style="margin-top:14px"><label class="small" for="bvlen2">Length, up to</label><select id="bvlen2" style="width:auto" onchange="bvSave()">${[5, 10, 15].map(m => `<option value="${m}" ${m === v.minutes ? "selected" : ""}>${m} minutes</option>`).join("")}</select>
      <span class="grow small muted">${n} bosses</span><button onclick="bvForget()">Remove</button><button class="primary" onclick="bvMake(this)" ${n < 2 ? "disabled" : ""}>${v.ready ? "Make it again" : "Make the video"}</button></div></div>`;
}
function bvRows() {
  return [...document.querySelectorAll("#bvtable tr[data-k]")].map(tr => ({ key: tr.dataset.k, name: $("[data-f=name]", tr).value, use: $("[data-f=use]", tr).checked, won: $("[data-f=won]", tr).checked }));
}
async function bvSave(more = {}) {
  const el = document.activeElement, at = el?.closest?.("tr[data-k]")?.dataset.k, f = el?.dataset?.f;
  try {
    BV.one = await api("/v1/boss-videos/" + BV.id, { method: "PATCH", body: { bosses: bvRows(), minutes: +$("#bvlen2").value, ...more } });
    el?.blur?.(); bvDrawOne();
    if (at && f) $(`#bvtable tr[data-k="${at}"] [data-f="${f}"]`)?.focus();
    return true;
  } catch (e) { toast(e.message, 4000); return false; }
}
function bvMove(i, by) { const s = BV.one.streams.map(x => x.id); [s[i], s[i + by]] = [s[i + by], s[i]]; bvSave({ streams: s }); }
async function bvMake(btn) { btn.disabled = true; if (await bvSave()) await bvDo("make"); else btn.disabled = false; }
async function bvDo(what) {
  try { const r = await api(`/v1/boss-videos/${BV.id}/${what}`, { method: "POST" }); if (what !== "reveal") { BV.one = r; bvLoad(); } }
  catch (e) { toast(e.message, 5000); bvLoad(); }
}
async function bvForget() {
  if (!confirm("Remove this ranking from SPHURA? A finished video stays in your folder.")) return;
  try { await api("/v1/boss-videos/" + BV.id, { method: "DELETE" }); showBossVideos(); } catch (e) { toast(e.message, 4000); }
}

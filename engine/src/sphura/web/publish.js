// SPHURA YouTube publishing: the Publish panel, channel setup and the Published page.
// Loaded before the main script; shares its globals ($, api, esc, ic, toast, askBox).
const PB = { st: null, prep: null, opts: null, form: null, undo: null, timer: null, hist: [], flowT: null };
const PB_VIS = [["public", "Public", "Anyone can find and watch it"], ["unlisted", "Unlisted", "Only people with the link"], ["private", "Private", "Only you"]];

function pbSize(b) { return b >= 1e9 ? (b / 1e9).toFixed(2) + " GB" : b >= 1e6 ? (b / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(b / 1e3)) + " KB"; }
function pbDur(s) { s = Math.round(s); return s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }
function pbTagsLen(tags) { return tags.reduce((n, t) => n + t.length + (t.includes(" ") ? 2 : 0), 0) + Math.max(0, tags.length - 1); }
function pbTags(text) { return [...new Set(text.split(",").map(t => t.replace(/[#<>]/g, "").trim()).filter(Boolean))]; }
function pbBytes(s) { return new TextEncoder().encode(s).length; }

// ---------- panel ----------
async function pbOpen(kind, id) {
  pbClose();
  const d = document.createElement("div");
  d.className = "pbsheet"; d.id = "pbsheet"; d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-labelledby", "pbtitle");
  d.innerHTML = `<div class="pbpanel"><div class="pbhead"><h2 id="pbtitle">Publish to YouTube</h2><span id="pbch" class="small muted grow"></span>
    <button class="ghost icon" aria-label="Close" onclick="pbClose()">${ic("x")}</button></div>
    <div class="pbbody" id="pbbody"><div class="muted small"><span class="spin"></span> Getting the video ready…</div></div><div class="pbfoot" id="pbfoot"></div></div>`;
  d.addEventListener("pointerdown", e => { if (e.target === d) pbClose(); });
  d.addEventListener("keydown", e => { if (e.key === "Escape" && !document.querySelector(".askdlg")) { e.preventDefault(); pbClose(); } e.stopPropagation(); });
  document.body.appendChild(d); PB.back = document.activeElement;
  PB.form = { kind, id };
  try { PB.st = await api("/v1/youtube/status"); } catch (e) { $("#pbbody").innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  if (!PB.st.connected || PB.st.expired) return pbSetup($("#pbbody"), () => pbOpen(kind, id));
  try {
    [PB.prep, PB.opts] = await Promise.all([api(`/v1/publish/prepare?kind=${kind}&id=${encodeURIComponent(id)}`), api("/v1/youtube/options")]);
  } catch (e) {
    $("#pbbody").innerHTML = `<div class="err">${esc(e.message)}</div>${/Export it first/.test(e.message) && kind === "clip" ? `<p class="small muted">Export the Short, then open Publish again.</p>` : ""}`;
    if (/sign-in|Connect/.test(e.message)) pbSetup($("#pbbody"), () => pbOpen(kind, id));
    return;
  }
  const p = PB.prep, last = PB.opts.last || {};
  Object.assign(PB.form, {
    title: p.title, description: p.description, tags: p.tags.join(", "), thumbnail: p.thumbnails[0]?.id || "",
    privacy: last.privacy || "private", made_for_kids: typeof last.made_for_kids === "boolean" ? last.made_for_kids : null,
    category_id: last.category_id || "20", language: last.language || "", playlist_id: "", schedule: false, publish_at: "",
    notify: last.notify !== false, synthetic: !!p.ai_voice, allow_repeat: false,
  });
  pbDraw();
}
function pbClose() { const d = $("#pbsheet"); if (d) { d.remove(); PB.back?.focus?.(); } clearInterval(PB.flowT); }

function pbDraw() {
  const p = PB.prep, f = PB.form, o = PB.opts, ch = PB.st.channel || {};
  $("#pbch").innerHTML = `to <b>${esc(ch.title || "your channel")}</b>`;
  const tagList = pbTags(f.tags), tl = pbTagsLen(tagList), db = pbBytes(f.description);
  const thumbs = [...p.thumbnails, ...(f.custom ? [f.custom] : [])];
  const thumbSrc = t => t.id.startsWith("custom_") ? `/v1/publish/thumb?kind=${f.kind}&id=${encodeURIComponent(f.id)}&tid=${t.id}` : `/v1/publish/thumb?kind=${f.kind}&id=${encodeURIComponent(f.id)}&tid=${t.id}`;
  const minDate = new Date(Date.now() + 15 * 60e3), local = dt => new Date(dt.getTime() - dt.getTimezoneOffset() * 60e3).toISOString().slice(0, 16);
  $("#pbbody").innerHTML = `
    <div class="pbvid"><div class="grow"><b>${esc(p.name)}</b>
      <div class="small muted">${pbDur(p.duration_s)} · ${p.width}×${p.height} · ${pbSize(p.size_bytes)}</div></div>
      ${p.is_short ? `<span class="badge b-short" title="${esc(p.short_reason)}">Short</span>` : `<span class="badge" title="${esc(p.short_reason)}">Video</span>`}</div>
    <div class="small faint" style="margin-top:2px">${esc(p.short_reason)}</div>
    ${p.warnings.map(w => `<div class="pbwarn small">${ic("alert")} <span>${esc(w)}</span>${/Export again/.test(w) && f.kind === "clip" ? ` <button class="small" onclick="pbReexport()">Export again</button>` : ""}</div>`).join("")}
    ${p.already ? `<div class="pbwarn small">${ic("alert")} <span>This exact file is already on YouTube: <a href="${esc(p.already.url)}" target="_blank" rel="noopener">${esc(p.already.title)}</a>.</span></div>
      <label class="pbchk small"><input type="checkbox" ${f.allow_repeat ? "checked" : ""} onchange="PB.form.allow_repeat=this.checked;pbFoot()"> Upload it again as a new video</label>` : ""}

    <section class="pbsec"><div class="row"><h3 class="grow">Details</h3>
      <button class="small" id="pbai" onclick="pbSuggest(this)" title="${f.kind === "clip" ? "Writes a new title, description and tags from the edited Short" : "Fills in the reel's own title, description and tags"}">${ic("spark")} Suggest with AI</button>
      ${PB.undo ? `<button class="small ghost" onclick="pbUndo()">Undo</button>` : ""}</div>
      <label class="pbfld"><span>Title <i class="${f.title.length > 100 ? "err" : ""}">${f.title.length}/100</i></span>
        <input type="text" id="pbt" maxlength="100" value="${esc(f.title)}" oninput="PB.form.title=this.value;pbCount(this,100,this.value.length)"></label>
      <label class="pbfld"><span>Description <i class="${db > 5000 ? "err" : ""}">${db.toLocaleString()}/5,000 bytes</i></span>
        <textarea id="pbd" rows="6" oninput="PB.form.description=this.value;pbCount(this,5000,pbBytes(this.value))">${esc(f.description)}</textarea></label>
      <label class="pbfld"><span>Tags, separated by commas <i class="${tl > 500 ? "err" : ""}">${tl}/500</i></span>
        <input type="text" id="pbtags" value="${esc(f.tags)}" oninput="PB.form.tags=this.value;pbCount(this,500,pbTagsLen(pbTags(this.value)))"></label>
    </section>

    <section class="pbsec"><h3>Thumbnail</h3>
      <div class="pbthumbs ${p.is_short ? "tall" : ""}" role="radiogroup" aria-label="Thumbnail">
        ${thumbs.map(t => `<button role="radio" aria-checked="${f.thumbnail === t.id}" class="pbth ${f.thumbnail === t.id ? "on" : ""}" onclick="PB.form.thumbnail='${t.id}';pbDraw()" title="${esc(t.label)}"><img src="${thumbSrc(t)}" alt="${esc(t.label)}" loading="lazy"></button>`).join("")}
        <button role="radio" aria-checked="${!f.thumbnail}" class="pbth none ${!f.thumbnail ? "on" : ""}" onclick="PB.form.thumbnail='';pbDraw()">YouTube picks</button>
        <label class="pbth up" title="JPEG or PNG, up to 50 MB">${ic("plus")} Upload image<input type="file" accept="image/jpeg,image/png" hidden onchange="pbThumbUp(this)"></label></div>
      ${p.is_short && f.thumbnail ? `<div class="small faint">Set once YouTube finishes processing the Short.</div>` : ""}
    </section>

    <section class="pbsec"><h3>Visibility</h3>
      <div class="pbvis" role="radiogroup" aria-label="Visibility">${PB_VIS.map(([k, l, h]) => `<button role="radio" aria-checked="${!f.schedule && f.privacy === k}" class="${!f.schedule && f.privacy === k ? "on" : ""}" ${f.schedule ? "disabled" : ""} onclick="PB.form.privacy='${k}';pbDraw()"><b>${l}</b><span>${h}</span></button>`).join("")}</div>
      <label class="pbchk"><input type="checkbox" ${f.schedule ? "checked" : ""} onchange="PB.form.schedule=this.checked;pbDraw()"> Schedule it</label>
      ${f.schedule ? `<div class="row pbfld" style="gap:8px"><input type="datetime-local" id="pbwhen" min="${local(minDate)}" value="${esc(f.publish_at || local(new Date(Date.now() + 24 * 3600e3)))}" onchange="PB.form.publish_at=this.value;pbFoot()" style="width:auto">
        <span class="small muted">Your time (${esc(Intl.DateTimeFormat().resolvedOptions().timeZone)}). Private until then, then public.</span></div>` : ""}
    </section>

    <section class="pbsec"><h3>Audience <span class="small faint">(required by YouTube)</span></h3>
      <label class="pbchk"><input type="radio" name="pbkids" ${f.made_for_kids === false ? "checked" : ""} onchange="PB.form.made_for_kids=false;pbFoot()"> No, it's not made for kids</label>
      <label class="pbchk"><input type="radio" name="pbkids" ${f.made_for_kids === true ? "checked" : ""} onchange="PB.form.made_for_kids=true;pbFoot()"> Yes, it's made for kids</label>
    </section>

    <section class="pbsec pbgrid"><h3>More</h3>
      <label class="pbfld"><span>Playlist</span><span class="row" style="gap:6px"><select id="pbpl" class="grow" onchange="PB.form.playlist_id=this.value">
        <option value="">None</option>${o.playlists.map(x => `<option value="${esc(x.id)}" ${f.playlist_id === x.id ? "selected" : ""}>${esc(x.title)}${x.privacy && x.privacy !== "public" ? ` (${esc(x.privacy)})` : ""}</option>`).join("")}</select>
        <button class="ghost icon" aria-label="Reload playlists" title="Reload playlists" onclick="pbReloadOpts()">${ic("refresh")}</button></span></label>
      <label class="pbfld"><span>Category</span><select onchange="PB.form.category_id=this.value">${o.categories.map(c => `<option value="${esc(c.id)}" ${f.category_id === c.id ? "selected" : ""}>${esc(c.title)}</option>`).join("")}</select></label>
      <label class="pbfld"><span>Language of the video</span><select onchange="PB.form.language=this.value"><option value="">Not set</option>${o.languages.map(l => `<option value="${esc(l.id)}" ${f.language === l.id ? "selected" : ""}>${esc(l.name)}</option>`).join("")}</select></label>
      <label class="pbchk"><input type="checkbox" ${f.synthetic ? "checked" : ""} onchange="PB.form.synthetic=this.checked"> Altered or synthetic content
        <span class="small faint">${p.ai_voice ? "Ticked because this Short has an AI voice-over." : "Tick when realistic content was made or changed with AI."}</span></label>
      <label class="pbchk"><input type="checkbox" ${f.notify ? "checked" : ""} onchange="PB.form.notify=this.checked"> Notify subscribers</label>
      <div class="small faint">Comments: change them in YouTube Studio after publishing. YouTube's API has no setting for comments on upload.</div>
    </section>
    ${p.previous.length ? `<section class="pbsec"><h3>Published before</h3>${p.previous.slice(0, 4).map(x => `<div class="small">${esc(x.created_at.slice(0, 10))} · ${esc(x.status)}${x.url ? ` · <a href="${esc(x.url)}" target="_blank" rel="noopener">Open on YouTube</a>` : ""}</div>`).join("")}</section>` : ""}`;
  pbFoot();
}
function pbCount(el, max, n) { const i = el.closest(".pbfld").querySelector("i"); i.textContent = `${n.toLocaleString()}/${max === 5000 ? "5,000 bytes" : max}`; i.className = n > max ? "err" : ""; pbFoot(); }
function pbProblem() {
  const f = PB.form, p = PB.prep;
  if (!f.title.trim()) return "Add a title";
  if (f.title.length > 100) return "The title is over 100 characters";
  if (/[<>]/.test(f.title + f.description)) return "Remove < and > from the title and description";
  if (pbBytes(f.description) > 5000) return "The description is over 5,000 bytes";
  if (pbTagsLen(pbTags(f.tags)) > 500) return "The tags are over 500 characters";
  if (f.made_for_kids == null) return "Choose the audience";
  if (f.schedule && (!f.publish_at || new Date(f.publish_at) < new Date(Date.now() + 10 * 60e3))) return "Pick a time at least 10 minutes ahead";
  if (p.already && !f.allow_repeat) return "Already on YouTube";
  return "";
}
function pbFoot() {
  const q = PB.st.quota, why = pbProblem();
  $("#pbfoot").innerHTML = `<span class="small faint grow">Uploads today ${q.uploads} of ${q.uploads_max}${why ? ` · <span class="err">${esc(why)}</span>` : ""}</span>
    <button class="ghost" onclick="pbClose()">Cancel</button>
    <button class="primary" ${why ? "disabled" : ""} onclick="pbConfirm()">${ic("export")} Publish…</button>`;
}
function pbWhen() { return PB.form.schedule ? new Date(PB.form.publish_at) : null; }
async function pbConfirm() {
  const f = PB.form, p = PB.prep, ch = PB.st.channel || {}, when = pbWhen();
  const vis = when ? `scheduled for <b>${esc(when.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }))}</b> (private until then)` : `<b>${esc(PB_VIS.find(v => v[0] === f.privacy)[1])}</b>`;
  const ok = await askBox({ title: "Publish this video?", ok: when ? "Schedule it" : "Publish now", body: `
    <p><b>${esc(f.title)}</b><br><span class="muted">to ${esc(ch.title || "your channel")} · ${vis}${p.is_short ? " · as a Short" : ""}</span></p>
    <ul class="small"><li>Uploads ${pbSize(p.size_bytes)} in the background; you can keep working</li>
      <li>${f.made_for_kids ? "Made for kids" : "Not made for kids"}${f.playlist_id ? ` · added to "${esc($("#pbpl").selectedOptions[0].text)}"` : ""}${f.synthetic ? " · marked as altered content" : ""}</li>
      <li>Once it's on YouTube, change or remove it in YouTube Studio. SPHURA never edits or deletes videos.</li></ul>` });
  if (!ok) return;
  const body = { kind: f.kind, source_id: f.id, file_key: p.file_key, title: f.title.trim(), description: f.description.trim(), tags: pbTags(f.tags),
    category_id: f.category_id, privacy: when ? "private" : f.privacy, made_for_kids: f.made_for_kids, language: f.language, audio_language: f.language,
    playlist_id: f.playlist_id, playlist_title: f.playlist_id ? $("#pbpl").selectedOptions[0].text : "", thumbnail: f.thumbnail,
    publish_at: when ? when.toISOString() : "", notify: f.notify, synthetic: f.synthetic, is_short: p.is_short, allow_repeat: f.allow_repeat, confirmed: true };
  const btn = $("#pbfoot .primary"); btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Starting…`;
  try {
    await api("/v1/publish", { method: "POST", body });
    pbClose(); toast("Uploading to YouTube in the background. Progress is under Published."); pbWatch();
  } catch (e) { toast(e.message); pbFoot(); }
}
async function pbSuggest(btn) {
  btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Writing…`;
  try {
    const s = await api("/v1/publish/suggest", { method: "POST", body: { kind: PB.form.kind, source_id: PB.form.id } });
    PB.undo = { title: PB.form.title, description: PB.form.description, tags: PB.form.tags };
    Object.assign(PB.form, { title: s.title || PB.form.title, description: s.description || PB.form.description, tags: (s.tags || []).join(", ") || PB.form.tags });
    pbDraw(); toast("New copy filled in. Edit anything before publishing.");
  } catch (e) { toast(e.message); btn.disabled = false; btn.innerHTML = `${ic("spark")} Suggest with AI`; }
}
function pbUndo() { if (PB.undo) { Object.assign(PB.form, PB.undo); PB.undo = null; pbDraw(); } }
async function pbThumbUp(input) {
  const file = input.files[0]; if (!file) return;
  if (file.size > 50 * 1024 ** 2) { toast("Thumbnails can be up to 50 MB"); return; }
  try {
    const r = await fetch("/v1/publish/thumbnail", { method: "POST", body: file });
    if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
    const t = await r.json(); PB.form.custom = t; PB.form.thumbnail = t.id; pbDraw();
  } catch (e) { toast(e.message); }
}
async function pbReloadOpts() {
  try { PB.opts = { ...(await api("/v1/youtube/options?refresh=true")), last: PB.opts.last }; pbDraw(); toast("Playlists reloaded"); } catch (e) { toast(e.message); }
}
async function pbReexport() {
  pbClose();
  if (typeof ed !== "undefined" && ed && ed.st && ed.st.id === PB.form.id) { edExport(); toast("Exporting. Open Publish again when it's done."); return; }
  openEditor(PB.form.id); toast("Press Export, then Publish once it's done.");
}

// ---------- channel setup ----------
function pbSetup(el, after) {
  const st = PB.st || {};
  el.innerHTML = `<div class="pbsetup">
    ${st.expired ? `<div class="pbwarn small">${ic("alert")} <span>${esc(st.expired)}</span></div>` : ""}
    <p class="small muted">SPHURA publishes with YouTube's official upload API, signed in to your own Google Cloud project. Set it up once:</p>
    <ol class="small">
      <li>In <a href="https://console.cloud.google.com/apis/library/youtube.googleapis.com" target="_blank" rel="noopener">Google Cloud</a>, create a project and turn on <b>YouTube Data API v3</b>.</li>
      <li>Open <a href="https://console.cloud.google.com/auth/overview" target="_blank" rel="noopener">Google Auth Platform</a>: choose <b>External</b>, then under Audience press <b>Publish app</b> so the sign-in doesn't expire every 7 days.</li>
      <li>Under <a href="https://console.cloud.google.com/auth/clients" target="_blank" rel="noopener">Clients</a>, create an OAuth client of type <b>Desktop app</b> and download its JSON file.</li>
      <li><label class="pbfile">${st.client ? `${ic("check")} Client added (${esc(st.client_id)}). Replace…` : "Choose the JSON file…"}<input type="file" accept=".json,application/json" hidden onchange="pbClientFile(this)"></label></li>
      <li><button class="${st.client ? "primary" : ""}" ${st.client ? "" : "disabled"} id="pbconnect" onclick="pbConnect()">${ic("video")} ${st.connected ? "Connect again" : "Connect YouTube channel"}</button>
        <div class="small faint" style="margin-top:4px">Google may say it "hasn't verified this app": it's your own project. Choose Advanced, then continue.</div></li>
    </ol></div>`;
  PB.after = after;
}
async function pbClientFile(input) {
  const f = input.files[0]; if (!f) return;
  try { PB.st = await fetch("/v1/youtube/client", { method: "POST", body: await f.text() }).then(async r => { if (!r.ok) throw new Error((await r.json()).detail); return r.json(); }); toast("OAuth client added"); pbSetupRedraw(); }
  catch (e) { toast(e.message); }
}
function pbSetupRedraw() { const el = $("#pbbody") || $("#pbconn"); if (el) pbSetup(el, PB.after); }
async function pbConnect() {
  let url; try { url = (await api("/v1/youtube/connect")).url; } catch (e) { toast(e.message); return; }
  window.open(url, "_blank", "noopener");
  const btn = $("#pbconnect"); if (btn) { btn.disabled = true; btn.innerHTML = `<span class="spin"></span> Waiting for Google sign-in…`; }
  const t0 = Date.now(); clearInterval(PB.flowT);
  PB.flowT = setInterval(async () => {
    try {
      const st = await api("/v1/youtube/status");
      if (st.connected && !st.expired && st.channel) { clearInterval(PB.flowT); PB.st = st; toast(`Connected to ${st.channel.title}`); PB.after ? PB.after() : pbShowPublished(); }
    } catch {}
    if (Date.now() - t0 > 5 * 60e3) { clearInterval(PB.flowT); if (btn) { btn.disabled = false; btn.innerHTML = `${ic("video")} Connect YouTube channel`; } }
  }, 2000);
}

// ---------- Published page ----------
async function showPublished(tab) {
  if (typeof edLeaveOk === "function" && !edLeaveOk()) return;
  nav("published"); if (typeof rlStop === "function") rlStop(); if (typeof leaveDownloads === "function") leaveDownloads();
  stopPolling(); state.project = null; loadProjects();
  PB.tab = tab || (location.hash === "#published/channel" ? "channel" : "uploads");
  history.replaceState(null, "", PB.tab === "channel" ? "#published/channel" : "#published");
  const ch = PB.tab === "channel";
  $("#main").innerHTML = `<div class="row"><div class="grow"><h1>YouTube</h1>
      <div class="sub" style="margin:0">${ch ? "Every video on your channel. Bring any of them into SPHURA to edit." : "Videos SPHURA uploaded to YouTube, and uploads in progress."}</div></div>
      ${ch ? `<button onclick="pbChannel(true)">${ic("refresh")} Refresh</button>` : `<button onclick="pbStats(this)">${ic("refresh")} Refresh views</button>`}</div>
    <div id="pbconn" class="pbconn"></div>
    <div class="tabs" style="margin-top:12px"><div class="tab ${ch ? "" : "active"}" tabindex="0" onclick="showPublished('uploads')">Published from SPHURA</div>
      <div class="tab ${ch ? "active" : ""}" tabindex="0" onclick="showPublished('channel')">Your channel</div></div>
    <div id="pblist"></div>`;
  await pbShowPublished();
}
async function pbShowPublished() {
  if (!$("#pblist")) return;
  try { [PB.st, PB.hist] = await Promise.all([api("/v1/youtube/status"), api("/v1/publish")]); }
  catch (e) { $("#pblist").innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  const st = PB.st, ch = st.channel;
  if (!st.connected || st.expired) { PB.after = pbShowPublished; pbSetup($("#pbconn"), pbShowPublished); }
  else $("#pbconn").innerHTML = `<div class="row">${ch.thumbnail ? `<img src="${esc(ch.thumbnail)}" alt="" class="pbav">` : ic("video")}
      <div class="grow"><b>${esc(ch.title)}</b><div class="small muted">Connected · uploads today ${st.quota.uploads} of ${st.quota.uploads_max} · about ${(st.quota.units_max - st.quota.units).toLocaleString()} other API units left (resets midnight Pacific time)</div></div>
      <button class="ghost small" onclick="pbDisconnect()">Disconnect</button></div>`;
  if (PB.tab === "channel") { if (st.connected && !st.expired) pbChannel(false); else $("#pblist").innerHTML = ""; return; }
  pbList();
}
function pbList() {
  const el = $("#pblist"); if (!el) return;
  if (!PB.hist.length) { el.innerHTML = `<div class="empty"><b>Nothing published yet</b>Open a Short in the editor, or a finished highlight reel, and press Publish.</div>`; return; }
  el.innerHTML = PB.hist.map(pbRow).join("");
  const act = PB.hist.filter(p => ["exporting", "queued", "uploading", "processing", "finishing"].includes(p.status)), up = act.find(p => p.status === "uploading");
  if ($("#pbnav")) $("#pbnav").textContent = act.length ? (up ? `${Math.round(up.progress * 100)}%` : `${act.length}`) : "";
  if (PB.hist.some(p => ["exporting", "queued", "uploading", "processing", "finishing"].includes(p.status))) { clearTimeout(PB.timer); PB.timer = pollLater(pbTick, 1500); }
}
async function pbTick() {
  if (!$("#pblist")) return;
  try { PB.hist = await api("/v1/publish"); pbList(); } catch { PB.timer = pollLater(pbTick, 4000); }
}
const PB_ST = { exporting: "Exporting", queued: "Waiting", uploading: "Uploading", processing: "Processing", finishing: "Finishing", done: "On YouTube", failed: "Failed", cancelled: "Cancelled" };
function pbRow(p) {
  const live = ["exporting", "uploading", "queued", "processing", "finishing"].includes(p.status), m = p.meta || {};
  const when = m.publish_at ? `Goes public ${new Date(m.publish_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}` : (p.published_at ? new Date(p.published_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : new Date(p.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }));
  const speed = p.speed_bps ? ` · ${pbSize(p.speed_bps)}/s` : "", eta = p.eta_s ? ` · ${p.eta_s < 60 ? Math.max(1, Math.round(p.eta_s)) + " s" : Math.round(p.eta_s / 60) + " min"} left` : "";
  const st = p.stats || {};
  return `<div class="pbrow ${p.status}">
    <div class="pbthumb ${m.is_short ? "tall" : ""}">${p.thumbnail ? `<img src="/v1/publish/${p.id}/thumbnail" alt="" loading="lazy">` : ""}</div>
    <div class="grow" style="min-width:0"><div class="row" style="gap:6px"><b class="clamp1">${esc(p.title)}</b>${m.is_short ? `<span class="badge b-short">Short</span>` : ""}</div>
      <div class="small muted">${esc(m.publish_at ? "Scheduled" : (m.visibility || "")).replace(/^./, c => c.toUpperCase())} · ${esc(when)}${p.channel_title ? " · " + esc(p.channel_title) : ""}${st.viewCount != null ? ` · ${Number(st.viewCount).toLocaleString()} views · ${Number(st.likeCount || 0).toLocaleString()} likes` : ""}${st.gone ? " · not found on YouTube" : ""}</div>
      ${live ? `<div class="row small" style="gap:8px;margin-top:6px"><span class="badge">${PB_ST[p.status]}</span><span>${p.status === "uploading" ? Math.round(p.progress * 100) + "%" + speed + eta : ""}</span><span class="muted">${esc(p.step || "")}</span></div>
        ${p.status === "uploading" || p.status === "queued" ? `<div class="overall" style="margin-top:6px"><i style="width:${p.progress * 100}%"></i></div>` : ""}` : ""}
      ${p.status === "failed" ? `<div class="err small" style="margin-top:4px">${esc(p.error || "Failed")}</div>` : ""}
      ${p.status === "cancelled" ? `<div class="small muted" style="margin-top:4px">Cancelled before it reached YouTube</div>` : ""}
      ${(p.warnings || []).map(w => `<div class="small" style="color:var(--accent2);margin-top:4px">${ic("alert")} ${esc(w)}</div>`).join("")}</div>
    <div class="row" style="gap:6px;flex-shrink:0">
      ${p.url ? `<a class="btn small" href="${esc(p.url)}" target="_blank" rel="noopener">${ic("play")} Open on YouTube</a><a class="btn small ghost" href="${esc(p.studio_url)}" target="_blank" rel="noopener">Studio</a>` : ""}
      ${p.can_retry ? `<button class="small" onclick="pbAct('${p.id}','retry')">${ic("refresh")} Retry</button>` : ""}
      ${p.can_cancel && p.status !== "failed" ? `<button class="small ghost" onclick="pbAct('${p.id}','cancel')">Cancel</button>` : ""}</div></div>`;
}
async function pbAct(id, act) {
  if (act === "cancel" && !await askBox({ title: "Cancel this upload?", ok: "Cancel upload", cancel: "Keep uploading", body: "Nothing reaches YouTube. You can publish it again later." })) return;
  try { await api(`/v1/publish/${id}/${act}`, { method: "POST" }); pbTick(); pbWatch(); } catch (e) { toast(e.message); }
}
async function pbStats(btn) {
  btn.disabled = true;
  try { PB.hist = await api("/v1/publish/stats", { method: "POST" }); pbList(); toast("Views updated"); } catch (e) { toast(e.message); }
  btn.disabled = false;
}
async function pbDisconnect() {
  if (!await askBox({ title: "Disconnect YouTube?", ok: "Disconnect", body: "SPHURA forgets the sign-in and asks Google to revoke it. Uploads in progress stop. Your videos on YouTube stay as they are." })) return;
  try { await api("/v1/youtube/disconnect", { method: "POST" }); pbShowPublished(); } catch (e) { toast(e.message); }
}

// Sidebar note while uploads run, wherever you are in SPHURA
async function pbWatch() {
  clearTimeout(PB.watchT);
  let n = 0;
  try { const h = await api("/v1/publish"); n = h.filter(p => ["exporting", "queued", "uploading", "processing", "finishing"].includes(p.status)).length;
    const up = h.find(p => p.status === "uploading");
    const el = $("#pbnav"); if (el) el.textContent = n ? (up ? `${Math.round(up.progress * 100)}%` : `${n}`) : "";
  } catch {}
  if (n) PB.watchT = pollLater(pbWatch, 3000);
}

// ---------- Your channel: your own uploads, one click to bring one into SPHURA ----------
async function pbChannel(refresh) {
  const el = $("#pblist"); if (!el) return;
  if (refresh || !PB.vids) {
    el.innerHTML = `<div class="muted small"><span class="spin"></span> Loading your videos…</div>`;
    try { const r = await api(`/v1/youtube/videos${refresh ? "?refresh=true" : ""}`); PB.vids = r.items; PB.next = r.next; PB.vtotal = r.total; PB.tools = r.tools_ready; }
    catch (e) { el.innerHTML = `<div class="err">${esc(e.message)}</div>`; if (/sign-in|Connect/.test(e.message)) pbShowPublished(); return; }
  }
  pbVidsDraw();
}
function pbVidsDraw() {
  const el = $("#pblist"); if (!el) return;
  const q = (PB.vq || "").toLowerCase(), list = PB.vids.filter(v => !q || v.title.toLowerCase().includes(q));
  el.innerHTML = `<div class="row" style="margin-bottom:10px"><input type="text" id="pbvq" class="grow" placeholder="Search loaded videos" aria-label="Search your videos" value="${esc(PB.vq || "")}" oninput="PB.vq=this.value;pbVidsList()">
      <span class="small muted">${PB.vids.length}${PB.vtotal ? ` of ${PB.vtotal}` : ""} videos</span></div>
    ${PB.tools ? "" : `<div class="pbwarn small">${ic("alert")} <span>Downloading needs a one-time setup first.</span> <button class="small" onclick="showDownloads('queue')">Set up downloads</button></div>`}
    <div id="pbvlist"></div>
    ${PB.next ? `<div class="row" style="justify-content:center;margin-top:12px"><button onclick="pbMore(this)">Load more</button></div>` : ""}
    <div class="small faint" style="margin-top:12px">YouTube's API lists your videos but doesn't hand out the files, so SPHURA downloads them with its downloader. Private videos can't be downloaded that way: make one unlisted first if you want to edit it.</div>`;
  pbVidsList();
}
function pbVidsList() {
  const el = $("#pbvlist"); if (!el) return;
  const q = (PB.vq || "").toLowerCase(), list = PB.vids.filter(v => !q || v.title.toLowerCase().includes(q));
  el.innerHTML = list.length ? list.map(pbVidRow).join("") : `<div class="empty">${PB.vids.length ? "No loaded video matches." : "No videos on this channel yet."}</div>`;
}
const PB_DL = { queued: "In queue", downloading: "Downloading", paused: "Paused in queue", done: "Downloaded" };
function pbVidRow(v) {
  const d = v.download, has = d && ["queued", "downloading", "paused", "done"].includes(d.status);
  const priv = v.privacy === "private";
  const date = v.published_at ? new Date(v.published_at).toLocaleDateString(undefined, { dateStyle: "medium" }) : "";
  const dl = has ? `<button class="small" disabled>${esc(PB_DL[d.status])}</button>`
    : `<button class="small" ${priv || !PB.tools ? "disabled" : ""} title="${priv ? "Private videos can't be downloaded. Make it unlisted on YouTube first." : !PB.tools ? "Set up downloads first" : "Add it to the download queue"}" onclick="pbGet('${v.id}', this)">${ic("download")} Download</button>`;
  return `<div class="pbrow"><div class="pbthumb">${v.thumbnail ? `<img src="${esc(v.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : ""}</div>
    <div class="grow" style="min-width:0"><div class="row" style="gap:6px"><b class="clamp1">${esc(v.title)}</b>
      ${v.privacy && v.privacy !== "public" ? `<span class="badge">${esc(v.privacy[0].toUpperCase() + v.privacy.slice(1))}</span>` : ""}${v.short_guess ? `<span class="badge b-short" title="Guessed from #shorts in the title">Short?</span>` : ""}${v.by_sphura ? `<span class="badge">From SPHURA</span>` : ""}</div>
      <div class="small muted">${esc(date)}${v.duration_s ? " · " + pbDur(v.duration_s) : ""} · ${Number(v.views).toLocaleString()} views</div></div>
    <div class="row" style="gap:6px;flex-shrink:0">${dl}
      ${d && d.status === "done" ? `<button class="small" onclick="dlEdit('${d.id}')">${ic("scissors")} Edit</button>` : ""}
      <a class="btn small ghost" href="https://www.youtube.com/watch?v=${encodeURIComponent(v.id)}" target="_blank" rel="noopener">Open on YouTube</a></div></div>`;
}
async function pbGet(id, btn) {
  const v = PB.vids.find(x => x.id === id); if (!v) return;
  btn.disabled = true;
  try {
    const r = await api("/v1/downloads", { method: "POST", body: { items: [{ id: v.id, title: v.title, channel: PB.st?.channel?.title || "", duration_s: v.duration_s, thumbnail: v.thumbnail }], quality: null, playlist_title: null, confirm_rights: true } });
    if (r.added) { v.download = { status: "queued" }; toast("Added to the download queue"); pbWatchDl(); }
    else toast(r.skipped[0]?.reason || "Not added");
    pbVidsList();
  } catch (e) { toast(e.message); btn.disabled = false; }
}
async function pbMore(btn) {
  btn.disabled = true;
  try { const r = await api(`/v1/youtube/videos?page=${encodeURIComponent(PB.next)}`); PB.vids.push(...r.items); PB.next = r.next; pbVidsDraw(); }
  catch (e) { toast(e.message); btn.disabled = false; }
}
// Download states change in the background: refresh the badges while any are moving
async function pbWatchDl() {
  clearTimeout(PB.dlT);
  if (PB.tab !== "channel" || !$("#pbvlist")) return;
  try {
    const items = (await api("/v1/downloads")).items, by = {};
    items.forEach(d => by[d.video_id] = { id: d.id, status: d.status, project_id: d.project_id });
    PB.vids.forEach(v => { if (by[v.id]) v.download = by[v.id]; });
    pbVidsList();
    if (items.some(d => ["queued", "downloading"].includes(d.status))) PB.dlT = pollLater(pbWatchDl, 4000);
  } catch {}
}

// Phone alerts: a message on your phone, through the ntfy app, when long work ends.

async function phoneDlg() {
  let s;
  try { s = await api("/v1/phone"); } catch (e) { return toast(e.message); }
  $("#phonedlg")?.remove();
  const d = document.createElement("div"); d.className = "edhelpdlg"; d.id = "phonedlg";
  d.setAttribute("role", "dialog"); d.setAttribute("aria-modal", "true"); d.setAttribute("aria-labelledby", "phonet");
  d.phClose = () => { d.remove(); document.removeEventListener("keydown", key); };
  const key = e => { if (e.key === "Escape") d.phClose(); };
  document.addEventListener("keydown", key);
  d.addEventListener("pointerdown", e => { if (e.target === d) d.phClose(); });
  document.body.appendChild(d); phoneDraw(s);
}

function phoneDraw(s) {
  const d = $("#phonedlg"); if (!d) return;
  const close = `<button class="ghost" onclick="$('#phonedlg').phClose()">Close</button>`;
  d.innerHTML = `<div class="card" style="max-width:520px"><h2 id="phonet">Phone alerts</h2>
    <p class="muted">Your phone tells you when a Short is ready or fails, and when a stream's analysis or boss fight check ends. SPHURA must be open on this PC.</p>
    ${s.enabled ? `<ol style="padding-left:20px;line-height:1.7">
      <li>Install the free app <b>ntfy</b> on your phone and allow its notifications.</li>
      <li>In the app press <b>+</b> and type this topic name:
        <div class="row" style="margin:6px 0"><b style="font-size:17px;user-select:all;overflow-wrap:anywhere">${esc(s.topic)}</b><button onclick="copy('${esc(s.topic)}', 'Topic name')">Copy</button></div></li>
      <li>Press <b>Send a test</b> here.</li></ol>
    <p class="small muted">Keep the name private: anyone who has it can read the alerts. They hold only the title and the status, and pass through ntfy.sh.</p>
    <div class="row" style="justify-content:flex-end;margin-top:14px;flex-wrap:wrap"><button class="ghost" onclick="phoneSet(false, false, this)">Turn off</button><button class="ghost" title="The old name stops getting alerts" onclick="phoneSet(true, true, this)">New name</button>${close}<button class="primary" onclick="phoneTest(this)">Send a test</button></div>`
    : `<p class="small muted">Alerts go through ntfy.sh, a free service. Only the title and the status leave this PC, never your videos.</p>
    <div class="row" style="justify-content:flex-end;margin-top:14px">${close}<button class="primary" onclick="phoneSet(true, false, this)">Turn on</button></div>`}</div>`;
  d.querySelector("button.primary").focus();
}

async function phoneSet(enabled, renew, btn) {
  btn.disabled = true;
  try { phoneDraw(await api("/v1/phone", { method: "PUT", body: { enabled, renew } })); }
  catch (e) { toast(e.message, 4000); btn.disabled = false; }
}

async function phoneTest(btn) {
  btn.disabled = true;
  try { await api("/v1/phone/test", { method: "POST" }); toast("Sent. It should be on your phone in a few seconds", 4000); }
  catch (e) { toast(e.message, 5000); }
  btn.disabled = false;
}

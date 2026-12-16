/* People: who's signed in (the corner of the page and its menu), the admin's Users page and everyone's account window.
   Uses the page's helpers ($, esc, post, openDlg, closeDlg, toast, ago, when, ic, I, dart, dtile, gcover, load, setTab, S). */
"use strict";
let ME = null, U = null;   // the signed-in person; the Users page's data (admin)
const roleLabel = r => r === "admin" ? "Admin" : "Player";

function avatar(u, cls, style) {
  const c = (u && u.colour) || "var(--accent)";
  const inner = u && u.picture ? `<img alt="" src="/avatar/${encodeURIComponent(u.picture)}">` : esc(((u && u.name) || "?").slice(0, 1).toUpperCase());
  return `<span class="av ${cls || ""}" style="--c:${esc(c)}${style ? ";" + style : ""}" aria-hidden="true">${inner}</span>`;
}
function devStatus(d) {
  if (d.hub) return "Always on";
  if (d.online) return d.extra ? "Checked in just now" : "Online";
  return d.lastSeen ? (d.extra ? "Checked in " : "Seen ") + ago(d.lastSeen) : "Not connected yet";
}
const dotCls = d => d.online || d.hub ? "" : "off";
const devRow = d => `<div class="row" style="gap:10px">${dtile(d.type, 34)}<span class="grow" style="font-size:14px">${esc(d.name)}</span><span class="on-dot ${dotCls(d)}">${esc(devStatus(d))}</span></div>`;
const myDevices = () => ((S && S.devices) || []).filter(d => !d.hub);
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
// the steps of a set-up along the top of its window: done ones ticked, the one you're on lit
const stepper = (names, at, id) => `<div class="stepper"${id ? ` id="${id}"` : ""}>${names.map((n, j) => `<span class="step ${j < at ? "done" : j === at ? "on" : ""}"><i>${j < at ? "✓" : j + 1}</i>${esc(n)}</span>`).join("")}</div>`;
const okLine = t => `<div class="small"><span style="color:var(--ok-ink);font-weight:800">✓</span> ${t}</div>`;
const waitLine = t => `<div class="small muted dots">${t}</div>`;
// a set-up told a step at a time: Back and Next along the bottom. pre: steps already done in an earlier window.
function pages(title, steps, i, opts) {
  opts = opts || {};
  const pre = opts.pre || [], s = steps[i], last = i === steps.length - 1;
  openDlg(title, stepper(pre.concat(steps.map(x => x.n)), pre.length + i) + s.body
    + `<div class="dlgfoot">${i || opts.back ? `<button class="btn" id="pgBack" type="button">Back</button>` : ""}<button class="btn primary" id="pgNext" type="button"${last ? " data-close" : ""}>${last ? "Done" : "Next"}</button></div>`, true);
  if ($("#pgBack")) $("#pgBack").onclick = () => i ? pages(title, steps, i - 1, opts) : opts.back();
  if (!last) $("#pgNext").onclick = () => pages(title, steps, i + 1, opts);
  if (opts.after) opts.after(i);
}
// Copy buttons in windows: what to copy is on the button
document.addEventListener("click", async e => {
  const b = e.target.closest("#dlg [data-copy]");
  if (!b || b.disabled) return;
  try { await navigator.clipboard.writeText(b.dataset.copy); toast("Copied"); } catch (err) { toast(b.dataset.copy); }
});

/* ---------- the corner and the Users tab ---------- */
function renderMe() {
  if (!S || !S.me) return;
  ME = S.me;
  document.documentElement.style.setProperty("--me", ME.colour || "");
  document.body.classList.toggle("player", ME.role !== "admin");
  const devs = myDevices();
  const meHtml = (ME.role === "admin" ? `<button class="ib" id="mailBtn" type="button" title="Inbox" aria-label="Inbox${ME.inbox ? ", " + ME.inbox + " new" : ""}">${ic(I.mail)}${ME.inbox ? `<span class="badge">${ME.inbox}</span>` : ""}</button>` : "")
    + `<button class="mechip" id="meBtn" type="button" aria-haspopup="true" aria-expanded="${$("#meMenu") ? "true" : "false"}">${avatar(ME)}<span><b>${esc(ME.name)}</b>${raMeLine() || `<small>${roleLabel(ME.role)}</small>`}</span>${ic(I.chev, 14)}</button>`
    + `<button class="ib" id="outBtn" type="button" title="Sign out" aria-label="Sign out">${ic(I.out)}</button>`;
  // only when it's different: every 30 s refresh used to put new buttons in (hover and keyboard focus went with them)
  if (renderMe.html !== meHtml || !$("#meBtn")) { $("#meBox").innerHTML = meHtml; renderMe.html = meHtml; }
  const tabs = $("#tabs");
  const usersTab = tabs.querySelector('[data-tab="users"]'), favTab = tabs.querySelector('[data-tab="favs"]');
  const tabBtn = (t, name) => `<button role="tab" data-tab="${t}" class="${tab === t ? "on" : ""}" aria-selected="${tab === t}">${name}</button>`;
  // (the Favourites star stays last: Users goes in before it)
  if (ME.role === "admin" && !usersTab) favTab.insertAdjacentHTML("beforebegin", tabBtn("users", "Users"));
  tabs.querySelectorAll("button").forEach(b => { if (!b.querySelector("svg") && TAB_IC[b.dataset.tab]) b.insertAdjacentHTML("afterbegin", ic(TAB_IC[b.dataset.tab], 18)); });
  const foot = ME.public ? "Signed in over a secure connection" : "Home network";
  if ($("#footNote").textContent !== foot) $("#footNote").textContent = foot;
  if (!devs.length && ME.role !== "admin" && !renderMe.welcomed && tab === "saves" && !$("#dlg").open) { renderMe.welcomed = true; firstDevicesDialog(); }
}

const TAB_IC = {
  saves: '<path d="M7 18a5 5 0 1 1 1-9.9A6 6 0 0 1 19.5 10 4 4 0 0 1 18 18z"/>',
  roms: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 7h6M9 11h6"/>',
  emus: '<rect x="2" y="7" width="20" height="11" rx="5"/><path d="M7 11v3M5.5 12.5h3"/><circle cx="16" cy="11.5" r=".6"/><circle cx="18" cy="13.5" r=".6"/>',
  friends: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-3.5 3.5-5.5 6.5-5.5s5.7 2 6.5 5.5M16 4.5a3.5 3.5 0 0 1 0 7M18 14.8c2 .8 3.2 2.6 3.6 5.2"/>',
  users: '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-8 8-8s8 3.6 8 8"/>',
  ach: '<path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0z"/><path d="M17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/>',
};
function closeMenu() { const m = $("#meMenu"); if (m) m.remove(); const b = $("#meBtn"); if (b) b.setAttribute("aria-expanded", "false"); }
function openMenu() {
  closeMenu();
  const b = $("#meBtn"), devs = myDevices();
  b.setAttribute("aria-expanded", "true");
  document.body.insertAdjacentHTML("beforeend", `<div class="menu" id="meMenu" role="menu">
    <div class="mh">${avatar(ME, "lg")}<div><b>${esc(ME.name)}</b><div class="small muted">${esc(ME.email)}</div><span class="tag ${ME.role === "admin" ? "acc" : ""}" style="margin-top:4px">${roleLabel(ME.role)}</span></div></div>
    ${raMenuHtml()}
    <div class="eyebrow muted" style="padding:6px 10px">Your devices</div>
    ${devs.length ? devs.map(d => `<button class="mi" type="button" role="menuitem" data-dev="${esc(d.id)}">${dart(d.type, 26)}<span class="grow">${esc(d.name)}</span><span class="on-dot ${dotCls(d)}">${esc(devStatus(d))}</span></button>`).join("")
      : `<div class="note">None yet.</div>`}
    <div style="border-top:1px solid var(--line);margin:6px 0"></div>
    <button class="mi" type="button" data-menu="account" role="menuitem">${ic(I.user)}Your account, picture and password</button>
    <button class="mi" type="button" data-menu="add" role="menuitem">${ic(I.plus)}Add a device</button>
    <a class="mi" href="/guide.html" target="_blank" rel="noopener" role="menuitem">${ic(I.book)}Setup guide</a>
    ${ME.role === "admin" ? `<button class="mi" type="button" data-menu="users" role="menuitem">${ic(I.users)}Users</button>` : ""}
    <button class="mi" type="button" data-menu="out" role="menuitem" style="color:var(--bad-ink)">${ic(I.out)}Sign out</button>
    <div class="note" style="margin:6px 4px 2px">Not ${esc(ME.name)}? Sign out, so your saves don't show up under someone else's name on a shared computer.</div></div>`);
  placeMenu();
}
function placeMenu() {   // under the name, kept on screen (phones, a rotated tablet)
  const m = $("#meMenu"), b = $("#meBtn");
  if (!m || !b) return;
  const r = b.getBoundingClientRect();
  m.style.top = (r.bottom + 8) + "px";
  m.style.left = Math.max(12, Math.min(window.innerWidth - m.offsetWidth - 12, r.right - m.offsetWidth)) + "px";
}
async function signOut() {
  try { await post("/api/auth/signout"); } catch (e) { /* the session is gone either way */ }
  location.replace("/login");
}
document.addEventListener("click", e => {
  if (e.target.closest("#meBtn")) return $("#meMenu") ? closeMenu() : openMenu();
  if (e.target.closest("#outBtn")) return signOut();
  if (e.target.closest("#meMenu [data-dev], #meMenu a")) return closeMenu();   // a device opens its settings (the page's own handler)
  const it = e.target.closest("[data-menu]");
  if (it) {
    closeMenu();
    const k = it.dataset.menu;
    if (k === "account" || k === "ralink") return accountDialog();
    if (k === "ach") return raOpen({ mode: "mine" });
    if (k === "add") return firstDevicesDialog();
    if (k === "users") return setTab("users");
    if (k === "out") return signOut();
    if (k === "tools") return $("#toolBtn").click();
    if (k === "problems") return $("#probBtn").click();
    if (k === "refresh") return $("#refresh").click();
    if (k === "inbox") return inboxDialog();
  }
  if ($("#meMenu") && !e.target.closest("#meMenu")) closeMenu();
  const p = e.target.closest("[data-person]");
  if (p && p.dataset.act) return personAction(p.dataset.person, p.dataset.act);
});
document.addEventListener("keydown", e => { if (e.key === "Escape") closeMenu(); });
window.addEventListener("resize", placeMenu);

/* ---------- Add a device: what to connect ---------- */
function firstDevicesDialog() {
  const row = (kind, type, name, sub) => `<div class="devrow">${dtile(type, 44)}<div class="grow"><b>${name}</b><small class="muted">${sub}</small></div>
    <button class="btn sm soft" type="button" data-addkind="${kind}">Add</button></div>`;
  openDlg("Add a device", `<p class="muted" style="margin:0">Pick what you're adding. It only ever gets your saves: nobody else sees them. Each one takes a few minutes, and you can add as many as you like.
      New here? The <a href="/guide.html" target="_blank" rel="noopener">setup guide</a> shows every step with pictures.</p>
    ${row("n3ds", "n3ds", "Nintendo 3DS", "Copy a few files to its SD card. Its saves sync whenever it's on Wi-Fi.")}
    ${Object.entries(KINDS).map(([k, x]) => row(k, x.art, x.name, x.summary)).join("")}
    <div class="devrow" style="opacity:.5">${dtile("other", 44)}<div class="grow"><b>iPhone or iPad</b><small class="muted">Not yet: iOS doesn't let Syncthing run in the background, so saves can't sync by themselves. Use <b>Suggest an emulator</b> on the Emulators tab to ask for it.</small></div></div>
    ${ME.role === "admin" ? `<details class="fold"><summary>Know the device's Syncthing ID already?</summary><div class="row" style="margin-top:10px;flex-wrap:wrap"><input class="input grow mono" id="byIdText" placeholder="XXXXXXX-XXXXXXX-…" autocomplete="off" aria-label="Its Syncthing ID"><button class="btn sm" type="button" id="byId">Enter it instead</button></div></details>` : ""}
    <div class="dlgfoot"><button class="btn" type="button" data-close>Close</button></div>`);
  document.querySelectorAll("[data-addkind]").forEach(b => b.onclick = () => (window.addKindDialog || (() => toast("Coming soon")))(b.dataset.addkind));
  if ($("#byId")) $("#byId").onclick = () => { const v = $("#byIdText").value.trim(); addDeviceDialog(); if (v && $("#did")) $("#did").value = v; };
}

/* ---------- the Users page (admin) ---------- */
async function renderUsers() {
  try { U = await (await fetch("/api/users")).json(); }
  catch (e) { $("#usersView").innerHTML = `<div class="banner bad">Can't read the people list: ${esc(e.message)}</div>`; return; }
  if (U.error) { $("#usersView").innerHTML = `<div class="banner bad">${esc(U.error)}</div>`; return; }
  const card = u => {
    const on = u.devices.filter(d => d.online).length, id = esc(u.id);
    const status = u.signedInNow ? `<span style="color:var(--ok-ink)">● Signed in now</span>` : u.lastLogin ? `Last signed in ${esc(ago(new Date(u.lastLogin * 1000).toISOString()))}` : "Hasn't signed in yet";
    return `<div class="person" style="--c:${esc(u.colour)}"><div class="cov"></div><div class="body">
      <div class="who">${avatar(u, "lg")}<div class="grow"><h3 style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">${esc(u.name)} <span class="tag ${u.role === "admin" ? "acc" : ""}">${roleLabel(u.role)}</span>${u.locked ? `<span class="tag bad">Locked</span>` : ""}${u.mustChange ? `<span class="tag warn">Temporary password</span>` : ""}</h3>
        <div class="small muted">${esc(u.email)} · ${status}</div></div></div>
      <div style="display:flex;flex-direction:column;gap:6px">${u.devices.length ? u.devices.map(devRow).join("") : `<div class="small muted">No devices yet</div>`}</div>
      ${raUserLine(u)}
      <div class="small muted">${plural(u.devices.length, "device")} · ${on} online${u.poolAdded ? ` · added ${plural(u.poolAdded, "game")} to the pool` : ""}</div>
      <label class="check" title="Play games in the browser (a Play button on game pages), with their own saves"><input type="checkbox" data-person="${id}" data-remoteplay${u.remotePlay ? " checked" : ""}> Remote play</label>
      <div class="row" style="flex-wrap:wrap;gap:8px"><button class="btn sm" type="button" data-person="${id}" data-act="edit">Edit</button>${u.id === ME.id
        ? `<button class="btn sm" type="button" data-person="${id}" data-act="mypw">Change my password</button>`
        : `<button class="btn sm" type="button" data-person="${id}" data-act="reset">Reset password</button><button class="btn sm ${u.locked ? "soft" : "danger"}" type="button" data-person="${id}" data-act="lock">${u.locked ? "Unlock" : "Lock"}</button>`}</div>
    </div></div>`;
  };
  const names = Object.fromEntries(U.users.map(u => [u.id, u]));
  const ev = h => `<div>${h.bad ? `<span class="av" style="--c:var(--bad)" aria-hidden="true">!</span>` : avatar(names[h.user] || { name: "?" })}<span class="grow ${h.bad ? "bad" : ""}">${esc(h.text)}${h.ip && h.bad ? ` · from ${esc(h.ip)}` : ""}</span>
    <span class="small muted">${esc(when(new Date(h.at * 1000).toISOString()))}</span></div>`;
  $("#usersView").innerHTML = `<div class="vhead"><div><h1>People · ${U.users.length}</h1><p>Who can sign in, and what they can use. Each person only ever sees their own saves.</p></div>
      <button class="btn primary" type="button" data-person="" data-act="add">${ic(I.plus, 15)}Add a person</button></div>
    <div class="banner info" style="margin-bottom:18px">${LOCK("")}<span class="small grow">You never see what's in anyone else's saves. Their devices show here so you can help them set up; only they can add or remove their own. Edit changes someone's name, email, picture or colour.</span></div>
    <div class="people">${U.users.map(card).join("")}
      <button class="dcard add" type="button" style="min-height:220px;border-radius:20px" data-person="" data-act="add">${ic(I.plus, 22)} Add a person</button></div>
    <section class="block" style="margin-top:30px"><h2 class="sec">Sign-in and connection history</h2><div class="card hist">
      ${U.history.length ? U.history.slice(0, 40).map(ev).join("") : `<div><span class="small muted">Nothing yet.</span></div>`}</div></section>`;
}

function colourPicker(current, id) {
  const cs = (ME && ME.colours) || (U && U.colours) || [];
  return `<div class="swatches" id="${id}">${cs.map(c => `<button type="button" data-c="${esc(c)}" class="${c === current ? "on" : ""}" style="--c:${esc(c)}" aria-label="Colour ${esc(c)}"></button>`).join("")}</div>`;
}
function wireColours(id) {
  const box = $("#" + id);
  box.onclick = e => { const b = e.target.closest("[data-c]"); if (!b) return; box.querySelectorAll("button").forEach(x => x.classList.toggle("on", x === b)); };
  return () => { const b = box.querySelector("button.on"); return b ? b.dataset.c : null; };
}

async function personAction(id, act) {
  const u = id ? U.users.find(x => x.id === id) : null;
  if (act === "add") {
    openDlg("Add a person", `<p class="muted" style="margin:0">They sign in with this email and the temporary password, then choose their own. Nobody else sees their saves, and they don't see yours.</p>
      <div class="note bad" id="pErr" role="alert" hidden></div>
      <div class="field"><label for="pName">Name</label><input id="pName" placeholder="e.g. Riley" autocomplete="off" maxlength="40"></div>
      <div class="field"><label for="pEmail">Email</label><input id="pEmail" type="email" placeholder="name@example.com" autocomplete="off"></div>
      <div class="field"><label for="pPw">Temporary password</label>${tempPwField("pPw")}<span class="small muted">At least 6 characters. Send it to them; it stops working once they choose their own.</span></div>
      <div class="field"><label>Colour</label>${colourPicker(null, "pCol")}<span class="small muted">Their save folders and Syncthing folders are made for them.</span></div>
      <div class="dlgfoot"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary" type="button" id="pGo">Add them</button></div>`);
    const col = wireColours("pCol");
    wireTempPw("pPw");
    watchFields("pErr", ["pName", "pEmail", "pPw"]);
    $("#pGo").onclick = async () => {
      if (!checkFields("pErr", [["pName", nameProblem], ["pEmail", emailProblem], ["pPw", tempPwProblem]])) return;
      $("#pGo").disabled = true;
      try { await post("/api/users/add", { name: $("#pName").value, email: $("#pEmail").value, password: $("#pPw").value, colour: col() });
        closeDlg(); toast("Added. Send them the address, their email and the temporary password."); renderUsers(); }
      catch (e) { serverProblem("pErr", e.message, { email: "pEmail", password: "pPw", name: "pName" }); $("#pGo").disabled = false; }
    };
  } else if (act === "edit") {
    openDlg("Edit " + u.name, `<div class="row" style="flex-wrap:wrap">${avatar(u, "lg")}<button class="btn sm" type="button" id="ePic">Change picture</button>${u.picture ? `<button class="btn sm" type="button" id="eNoPic">Remove picture</button>` : ""}</div>
      <div class="note bad" id="eErr" role="alert" hidden></div>
      <div class="field"><label for="eName">Name</label><input id="eName" value="${esc(u.name)}" maxlength="40"></div>
      <div class="field"><label for="eEmail">Email</label><input id="eEmail" type="email" value="${esc(u.email)}" placeholder="name@example.com"></div>
      <div class="field"><label>Colour</label>${colourPicker(u.colour, "eCol")}</div>
      <div class="dlgfoot"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary" type="button" id="eGo">Save</button></div>`);
    const col = wireColours("eCol");
    $("#ePic").onclick = () => pictureDialog(u, () => personAction(id, "edit"));
    if ($("#eNoPic")) $("#eNoPic").onclick = async () => { try { await post("/api/account/picture-clear", { id }); await renderUsers(); afterMe(); personAction(id, "edit"); } catch (e) { toast(e.message); } };
    watchFields("eErr", ["eName", "eEmail"]);
    $("#eGo").onclick = async () => {
      if (!checkFields("eErr", [["eName", nameProblem], ["eEmail", emailProblem]])) return;
      try { await post("/api/users/edit", { id, name: $("#eName").value, email: $("#eEmail").value, colour: col() }); closeDlg(); toast("Saved"); renderUsers(); afterMe(); }
      catch (e) { serverProblem("eErr", e.message, { email: "eEmail", name: "eName" }); }
    };
  } else if (act === "reset") {
    openDlg("Reset " + u.name + "'s password", `<p class="muted" style="margin:0">They're signed out everywhere, and choose their own password the next time they sign in with this one.</p>
      <div class="note bad" id="rErr" role="alert" hidden></div>
      <div class="field"><label for="rPw">Temporary password</label>${tempPwField("rPw")}<span class="small muted">At least 6 characters, or press Make one.</span></div>
      <div class="dlgfoot"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary" type="button" id="rGo">Reset password</button></div>`);
    wireTempPw("rPw");
    watchFields("rErr", ["rPw"]);
    $("#rGo").onclick = async () => {
      if (!checkFields("rErr", [["rPw", tempPwProblem]])) return;
      try { await post("/api/users/reset", { id, password: $("#rPw").value }); closeDlg(); toast("Reset. Send them the temporary password."); renderUsers(); }
      catch (e) { serverProblem("rErr", e.message, { password: "rPw" }); }
    };
  } else if (act === "lock") {
    const lock = !u.locked;
    if (lock && !confirm(`Lock ${u.name}'s account? They're signed out at once and can't sign in until you unlock it. Their saves are kept.`)) return;
    try { await post("/api/users/lock", { id, locked: lock }); toast(lock ? "Locked" : "Unlocked"); renderUsers(); } catch (e) { toast(e.message); }
  } else if (act === "mypw") accountDialog();
}

// Remote play on the Users page: off until ticked; then their game pages have a Play button.
document.addEventListener("change", async e => {
  const box = e.target.closest("[data-remoteplay]");
  if (!box) return;
  const u = U && U.users.find(x => x.id === box.dataset.person);
  box.disabled = true;
  try {
    await post("/api/users/remoteplay", { id: box.dataset.person, on: box.checked });
    toast(box.checked ? `Remote play is on for ${u ? u.name : "them"}: their game pages have a Play button` : `Remote play is off for ${u ? u.name : "them"}`);
    if (u && u.id === ME.id) afterMe();
  } catch (err) { box.checked = !box.checked; toast(err.message); }
  box.disabled = false;
});
/* ---------- forms: say what's wrong next to the box, before sending and after (the same rules as the hub) ---------- */
const nameProblem = v => v.trim() ? null : "Give them a name.";
const emailProblem = v => /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v.trim()) ? null : (v.trim() ? "That doesn't look like an email address (like name@example.com)." : "Type their email address.");
const tempPwProblem = v => v.length >= 6 ? null : (v ? "At least 6 characters, or press Make one." : "Type a temporary password, or press Make one.");
function formErr(id, msg) { const b = $("#" + id); if (b) { b.textContent = msg || ""; b.hidden = !msg; } }
function fieldNote(id, msg) {
  const box = $("#" + id), field = box && box.closest(".field");
  if (!field) return;
  box.style.borderColor = msg ? "var(--bad)" : "";
  let n = field.querySelector(".ferr");
  if (!n) { n = document.createElement("div"); n.className = "ferr"; field.appendChild(n); }
  n.textContent = msg || "";
  n.hidden = !msg;
}
function checkFields(errId, rules) {
  let first = null;
  for (const [id, rule] of rules) {
    const msg = rule($("#" + id).value);
    fieldNote(id, msg);
    if (msg && !first) first = id;
  }
  formErr(errId, first ? "Check the highlighted " + (rules.filter(([id, r]) => r($("#" + id).value)).length > 1 ? "boxes" : "box") + "." : "");
  if (first) $("#" + first).focus();
  return !first;
}
function watchFields(errId, ids) {
  ids.forEach(id => $("#" + id).addEventListener("input", () => { fieldNote(id, null); formErr(errId, ""); }));
}
function serverProblem(errId, msg, map) {   // the hub said no: show why, on the box it's about
  const key = Object.keys(map).find(k => msg.toLowerCase().includes(k));
  if (key) fieldNote(map[key], msg);
  formErr(errId, key ? "" : msg);
  if (key) $("#" + map[key]).focus();
}

/* ---------- temporary passwords: type one, or have one made (three words and a number, easy to read out) ---------- */
const PW_WORDS = "amber,anchor,banjo,beacon,canyon,cobalt,comet,coral,falcon,glacier,harbor,juniper,lantern,maple,meadow,meteor,nebula,orbit,pebble,quartz,river,rocket,saddle,timber,velvet,willow,zephyr,ember".split(",");
function tempPwField(id) {
  return `<div class="row" style="flex-wrap:wrap;gap:8px"><input id="${id}" class="grow mono" autocomplete="off" style="flex:1 1 200px">
    <button class="btn sm" type="button" id="${id}Make">Make one</button><button class="btn sm" type="button" id="${id}Copy">Copy</button></div>`;
}
function wireTempPw(id) {
  const pick = n => { const a = new Uint32Array(1); crypto.getRandomValues(a); return a[0] % n; };
  $("#" + id + "Make").onclick = () => { $("#" + id).value = [0, 1, 2].map(() => PW_WORDS[pick(PW_WORDS.length)]).join("-") + "-" + (10 + pick(90)); $("#" + id).dispatchEvent(new Event("input")); };
  $("#" + id + "Copy").onclick = async () => {
    const box = $("#" + id);
    try { await navigator.clipboard.writeText(box.value); toast("Copied"); } catch (e) { box.select(); }
  };
}

/* ---------- pictures: pick, choose the square, upload (the hub re-draws it) ---------- */
function pictureDialog(u, back) {
  openDlg("Choose a picture", `<div class="field"><label for="picFile">Picture</label><input type="file" id="picFile" accept="image/jpeg,image/png,image/webp">
      <span class="small muted">A JPEG, PNG or WebP photo up to 5 MB.</span></div>
    <div style="display:grid;place-items:center;gap:8px;padding:10px"><div class="crop" id="crop" style="touch-action:none">${avatar(u, "", "width:160px;height:160px;font-size:64px").replace('class="av ', 'id="cropAv" class="av ')}<canvas id="cropC" width="480" height="480" style="width:100%;height:100%;cursor:grab" hidden></canvas></div>
      <span class="small muted">Drag to move it in the circle</span></div>
    <div class="field"><label for="zoom">Zoom</label><input type="range" id="zoom" min="1" max="4" step="0.01" value="1" style="accent-color:var(--accent)"></div>
    <div class="dlgfoot"><button class="btn" type="button" id="picBack">Cancel</button><button class="btn primary" type="button" id="picGo" disabled>Use this picture</button></div>`);
  let img = null, raw = null, z = 1, cx = 0, cy = 0;
  const cv = $("#cropC"), ctx = cv.getContext("2d");
  const box = () => { const s = Math.min(img.naturalWidth, img.naturalHeight) / z; return { s, x: Math.max(0, Math.min(img.naturalWidth - s, cx - s / 2)), y: Math.max(0, Math.min(img.naturalHeight - s, cy - s / 2)) }; };
  const draw = () => { const b = box(); ctx.clearRect(0, 0, 480, 480); ctx.drawImage(img, b.x, b.y, b.s, b.s, 0, 0, 480, 480); };
  $("#picFile").onchange = () => {
    const f = $("#picFile").files[0]; if (!f) return;
    if (f.size > 5 * 1048576) { toast("That picture is bigger than 5 MB"); return; }
    const rd = new FileReader();
    rd.onload = () => {
      raw = rd.result.split(",")[1];
      img = new Image();
      img.onload = () => { z = 1; cx = img.naturalWidth / 2; cy = img.naturalHeight / 2; $("#zoom").value = 1; $("#cropAv").hidden = true; cv.hidden = false; $("#picGo").disabled = false; draw(); };
      img.onerror = () => toast("That file isn't a picture this browser can show");
      img.src = rd.result;
    };
    rd.readAsDataURL(f);
  };
  $("#zoom").oninput = e => { z = +e.target.value; if (img) draw(); };
  let drag = null;
  $("#crop").onpointerdown = e => { if (!img) return; drag = { x: e.clientX, y: e.clientY, cx, cy }; e.target.setPointerCapture(e.pointerId); };
  $("#crop").onpointermove = e => {
    if (!drag) return;
    const k = box().s / $("#crop").clientWidth;
    cx = drag.cx - (e.clientX - drag.x) * k; cy = drag.cy - (e.clientY - drag.y) * k;
    const b = box(); cx = b.x + b.s / 2; cy = b.y + b.s / 2; draw();
  };
  $("#crop").onpointerup = () => { drag = null; };
  $("#picBack").onclick = back;
  $("#picGo").onclick = async () => {
    const b = box(); $("#picGo").disabled = true;
    try { await post("/api/account/picture", { id: u.id, data: raw, crop: { x: Math.round(b.x), y: Math.round(b.y), size: Math.round(b.s) } });
      toast("Picture saved"); if (U) await renderUsers(); await afterMe(); back(); }
    catch (e) { toast(e.message); $("#picGo").disabled = false; }
  };
}
async function afterMe() {   // the corner after a change to the signed-in person
  try { const j = await (await fetch("/api/auth/me")).json(); if (j.me && S) { S.me = j.me; renderMe(); } } catch (e) { /* next refresh */ }
}

/* ---------- your account (everyone) ---------- */
function accountDialog() {
  const devs = myDevices();
  openDlg("Your account", `<div class="row" style="flex-wrap:wrap">${avatar(ME, "lg")}<div class="grow"><b>${esc(ME.name)}</b> <span class="tag ${ME.role === "admin" ? "acc" : ""}">${roleLabel(ME.role)}</span><div class="small muted">${esc(ME.email)}</div></div>
      <button class="btn sm" type="button" id="aPic">Change picture</button>${ME.picture ? `<button class="btn sm" type="button" id="aNoPic">Remove picture</button>` : ""}</div>
    ${raAccountCard()}
    <div class="field"><label>Your colour</label>${colourPicker(ME.colour, "aCol")}
      <span class="small muted">The strip across the top of the page and the ring round your picture are your colour, so you can tell whose dashboard it is at a glance.</span></div>
    <div class="field"><label>Your devices</label>${devs.length ? devs.map(d => `<div class="devrow">${dtile(d.type, 36)}<span class="grow">${esc(d.name)}<br><small class="muted">${esc(devStatus(d))}</small></span><button class="btn sm" type="button" data-dev="${esc(d.id)}">Settings</button></div>`).join("") : `<span class="small muted">None yet.</span>`}
      <button class="btn sm" type="button" style="align-self:flex-start" id="aAdd">${ic(I.plus, 14)}Add a device</button></div>
    <div class="field"><label for="aCur">Password</label><input id="aCur" type="password" placeholder="Current password" autocomplete="current-password"><input id="aNew" type="password" placeholder="New password" autocomplete="new-password" aria-label="New password">
      <span class="small muted">At least 12 characters. Changing it signs you out everywhere else.</span></div>
    <div class="dlgfoot"><button class="btn" type="button" data-close>Close</button><button class="btn primary" type="button" id="aPw">Change password</button></div>`);
  raWireAccount();
  const col = wireColours("aCol");
  $("#aCol").addEventListener("click", async () => {
    const c = col(); if (!c || c === ME.colour) return;
    try { await post("/api/account/edit", { colour: c }); await afterMe(); } catch (e) { toast(e.message); }
  });
  $("#aPic").onclick = () => pictureDialog(ME, accountDialog);
  if ($("#aNoPic")) $("#aNoPic").onclick = async () => { try { await post("/api/account/picture-clear", { id: ME.id }); await afterMe(); accountDialog(); } catch (e) { toast(e.message); } };
  $("#aAdd").onclick = firstDevicesDialog;
  $("#aPw").onclick = async () => {
    $("#aPw").disabled = true;
    try { await post("/api/auth/password", { current: $("#aCur").value, new: $("#aNew").value }); toast("Password changed. You're signed out everywhere else."); closeDlg(); }
    catch (e) { toast(e.message); $("#aPw").disabled = false; }
  };
}

/* ---------- adding someone's own phone or PC: Syncthing is the only thing installed on it ---------- */
// Every kind of device someone can add: Syncthing is the only thing installed on any of them (the 3DS gets files on its SD card).
const KINDS = {
  phone: { name: "Android phone", art: "phone", title: "Add an Android phone", what: "phone",
    summary: "Install two apps; the Retro Cloud app sets the rest up.",
    app: `Install <b>Syncthing-Fork</b> from <a href="https://github.com/Catfriend1/syncthing-android/releases/latest" target="_blank" rel="noopener">its GitHub page</a> or <a href="https://f-droid.org/packages/com.github.catfriend1.syncthingfork/" target="_blank" rel="noopener">F-Droid</a> (free), and open it once. Then install the <b>Retro Cloud</b> app from the <b>Toolbox</b> (top bar → Android) and sign in with your Retro Cloud account.`,
    add: `On the device, open the Retro Cloud app and go to <b>Add a device</b> → this kind → <b>Set up this device</b> (or <b>This device</b> → <b>Set up this device</b>). It asks where Retro Cloud should live, connects Syncthing-Fork (you paste its key: Syncthing-Fork → Settings → Syncthing Options → <b>Syncthing API Key</b>), adds every folder at its exact place, and walks you through each emulator. There's no code to type here: the app proves it's yours.`,
    idHint: "the ⋮ menu → Show device ID", qr: true, appSetup: true,
    manualAdd: `In Syncthing-Fork, open <b>Devices</b>, tap <b>+</b>, then the QR button, and scan this code. Name it <b>Retro Cloud</b> and leave <b>Auto accept</b> off, then tap ✓.` },
  fold: { name: "Foldable phone", art: "fold", title: "Add a foldable phone", what: "phone",
    summary: "Galaxy Fold, Pixel Fold and other folding Android phones: the same as a phone.",
    app: `Install <b>Syncthing-Fork</b> from <a href="https://github.com/Catfriend1/syncthing-android/releases/latest" target="_blank" rel="noopener">its GitHub page</a> or <a href="https://f-droid.org/packages/com.github.catfriend1.syncthingfork/" target="_blank" rel="noopener">F-Droid</a> (free), and open it once. Then install the <b>Retro Cloud</b> app from the <b>Toolbox</b> (top bar → Android) and sign in with your Retro Cloud account.`,
    add: `On the device, open the Retro Cloud app and go to <b>Add a device</b> → this kind → <b>Set up this device</b> (or <b>This device</b> → <b>Set up this device</b>). It asks where Retro Cloud should live, connects Syncthing-Fork (you paste its key: Syncthing-Fork → Settings → Syncthing Options → <b>Syncthing API Key</b>), adds every folder at its exact place, and walks you through each emulator. There's no code to type here: the app proves it's yours.`,
    idHint: "the ⋮ menu → Show device ID", qr: true, appSetup: true,
    manualAdd: `In Syncthing-Fork, open <b>Devices</b>, tap <b>+</b>, then the QR button, and scan this code. Name it <b>Retro Cloud</b> and leave <b>Auto accept</b> off, then tap ✓.` },
  duo: { name: "Retroid Pocket Duo", art: "duo", title: "Add a Retroid Pocket Duo", what: "Retroid",
    summary: "Or any dual-screen Android handheld (AYN Thor and the like): the same as a phone.",
    app: `Install <b>Syncthing-Fork</b> from <a href="https://github.com/Catfriend1/syncthing-android/releases/latest" target="_blank" rel="noopener">its GitHub page</a> or <a href="https://f-droid.org/packages/com.github.catfriend1.syncthingfork/" target="_blank" rel="noopener">F-Droid</a> (free), and open it once. Then install the <b>Retro Cloud</b> app from the <b>Toolbox</b> (top bar → Android) and sign in with your Retro Cloud account.`,
    add: `On the device, open the Retro Cloud app and go to <b>Add a device</b> → this kind → <b>Set up this device</b> (or <b>This device</b> → <b>Set up this device</b>). It asks where Retro Cloud should live, connects Syncthing-Fork (you paste its key: Syncthing-Fork → Settings → Syncthing Options → <b>Syncthing API Key</b>), adds every folder at its exact place, and walks you through each emulator. There's no code to type here: the app proves it's yours.`,
    idHint: "the ⋮ menu → Show device ID", qr: true, appSetup: true,
    manualAdd: `In Syncthing-Fork, open <b>Devices</b>, tap <b>+</b>, then the QR button, and scan this code. Name it <b>Retro Cloud</b> and leave <b>Auto accept</b> off, then tap ✓.` },
  tablet: { name: "Android tablet or handheld", art: "handheld", title: "Add an Android tablet or handheld", what: "device",
    summary: "Retroid, AYN Odin, Anbernic Android models, tablets: the same as a phone.",
    app: `Install <b>Syncthing-Fork</b> from <a href="https://github.com/Catfriend1/syncthing-android/releases/latest" target="_blank" rel="noopener">its GitHub page</a> or <a href="https://f-droid.org/packages/com.github.catfriend1.syncthingfork/" target="_blank" rel="noopener">F-Droid</a> (free), and open it once. Then install the <b>Retro Cloud</b> app from the <b>Toolbox</b> (top bar → Android) and sign in with your Retro Cloud account.`,
    add: `On the device, open the Retro Cloud app and go to <b>Add a device</b> → this kind → <b>Set up this device</b> (or <b>This device</b> → <b>Set up this device</b>). It asks where Retro Cloud should live, connects Syncthing-Fork (you paste its key: Syncthing-Fork → Settings → Syncthing Options → <b>Syncthing API Key</b>), adds every folder at its exact place, and walks you through each emulator. There's no code to type here: the app proves it's yours.`,
    idHint: "the ⋮ menu → Show device ID", qr: true, appSetup: true,
    manualAdd: `In Syncthing-Fork, open <b>Devices</b>, tap <b>+</b>, then the QR button, and scan this code. Name it <b>Retro Cloud</b> and leave <b>Auto accept</b> off, then tap ✓.` },
  pc: { name: "Windows PC", art: "pc", title: "Add a Windows PC", what: "PC",
    summary: "Install one app (Syncthing) and paste a code.",
    app: `Install <a href="https://github.com/Bill-Stewart/SyncthingWindowsSetup/releases/latest" target="_blank" rel="noopener">Syncthing Windows Setup</a> (it starts with Windows and runs in the background). Then open <span class="mono">http://127.0.0.1:8384</span> on that PC.`,
    add: `Click <b>Add Remote Device</b>, paste the code below as the Device ID and name it <b>Retro Cloud</b>. Leave <b>Auto Accept</b> off: the Retro Cloud setup for this PC adds each folder in exactly the right place. Save.`,
    idHint: "Actions → Show ID", pcSetup: true },
  mac: { name: "Mac", art: "pc", title: "Add a Mac", what: "Mac",
    summary: "Install one app (Syncthing) and paste a code.",
    app: `Install <a href="https://github.com/syncthing/syncthing-macos/releases/latest" target="_blank" rel="noopener">Syncthing for macOS</a> and open it: it lives in the menu bar and starts when you log in. Choose <b>Open</b> from its menu-bar icon.`,
    add: `Click <b>Add Remote Device</b>, paste the code below as the Device ID and name it <b>Retro Cloud</b>. Leave <b>Auto Accept</b> off (left on, Syncthing makes each folder somewhere no emulator saves). Save.`,
    idHint: "Actions → Show ID", manualFolders: true,
    foldersHelp: `Click <b>Add</b> on each and set its <b>Folder Path</b> to that console's emulator save folder (the Emulators tab says which emulator each console uses).` },
  linux: { name: "Linux PC", art: "pc", title: "Add a Linux PC", what: "PC",
    summary: "Install Syncthing from your system's packages and paste a code.",
    app: `Install <b>Syncthing</b> from your system's software store or packages (for example <span class="mono">sudo apt install syncthing</span>), then start it with each login: <span class="mono">systemctl --user enable --now syncthing</span>. Open <span class="mono">http://127.0.0.1:8384</span>.`,
    add: `Click <b>Add Remote Device</b>, paste the code below as the Device ID and name it <b>Retro Cloud</b>. Leave <b>Auto Accept</b> off (left on, Syncthing makes each folder somewhere no emulator saves). Save.`,
    idHint: "Actions → Show ID", manualFolders: true,
    foldersHelp: `Click <b>Add</b> on each and set its <b>Folder Path</b> to that console's emulator save folder (the Emulators tab says which emulator each console uses).` },
  deck: { name: "Steam Deck", art: "deck", title: "Add a Steam Deck", what: "Steam Deck",
    summary: "One app from Discover in Desktop Mode, then paste a code.",
    app: `In <b>Desktop Mode</b>, open <b>Discover</b> and install <b>SyncThingy</b> (it runs Syncthing in the background and starts by itself, in Game Mode too). Open <span class="mono">http://127.0.0.1:8384</span> in the browser.`,
    add: `Click <b>Add Remote Device</b>, paste the code below as the Device ID and name it <b>Retro Cloud</b>. Leave <b>Auto Accept</b> off (left on, Syncthing makes each folder somewhere no emulator saves). Save.`,
    idHint: "Actions → Show ID", manualFolders: true,
    foldersHelp: `Click <b>Add</b> on each and set its <b>Folder Path</b> to that console's save folder. Using EmuDeck? Those are under <span class="mono">~/Emulation/saves</span>, one folder per emulator.` },
  clamshell: { name: "Linux handheld", art: "clamshell", title: "Add a Linux handheld", what: "handheld",
    summary: "Knulli, Batocera or ROCKNIX (Anbernic RG35XX and the like): Syncthing is built in.",
    app: `Switch on its built-in Syncthing: <b>Knulli / Batocera:</b> main menu → <b>System settings</b> → <b>Services</b> → <b>Syncthing</b> on. <b>ROCKNIX:</b> <b>Settings</b> → <b>Network</b> → <b>Syncthing</b> on. Find the handheld's address under its network settings, then on a phone or PC open <span class="mono">http://&lt;that address&gt;:8384</span> (the login is shown in the same settings if it asks).`,
    add: `Click <b>Add Remote Device</b>, paste the code below as the Device ID and name it <b>Retro Cloud</b>. Leave <b>Auto Accept</b> off here: in the last step you accept each folder yourself and point it at the handheld's save folder.`,
    idHint: "Actions → Show ID", manualFolders: true,
    foldersHelp: `Click <b>Add</b> on each and set its <b>Folder Path</b> to the handheld's save folder for that console: on Knulli and Batocera that's <span class="mono">/userdata/saves/&lt;console&gt;</span> (for example <span class="mono">/userdata/saves/gba</span>). The Emulators tab says which emulator each console uses.` },
};
// the steps of adding one by hand: Syncthing, claiming it, naming it, then the PC's own setup or accepting the folders
const syncSteps = st => ["Install Syncthing", "This is mine", "Name it", st.pcSetup ? "Set it up" : "Accept the folders"];
let pendingTimer = null;
function qrSvg(text) {
  if (typeof qrcode !== "function") return "";
  const q = qrcode(0, "M"); q.addData(text); q.make();
  return q.createSvgTag({ cellSize: 4, margin: 2, scalable: true });
}
function addKindDialog(kind, manual) {
  if (kind === "n3ds") return typeof add3dsDialog === "function" ? add3dsDialog() : toast("Coming soon");
  const st = KINDS[kind];
  if (st.appSetup && !manual) return appSetupDialog(kind);
  openDlg(st.title, `${stepper(syncSteps(st), 0, "akSteps")}
    <p style="margin:0">${st.app}</p>
    <p style="margin:0">${manual && st.manualAdd ? st.manualAdd : st.add}</p>
    <p class="small muted" style="margin:0">Syncthing is the only app it needs. Saves are converted between emulators on the hub, not on your ${st.what}.</p>
    <div class="row" style="flex-wrap:wrap;gap:20px;align-items:flex-start">${st.qr ? `<div class="qr" id="hubQr" aria-label="QR code"></div>` : ""}
      <div class="grow" style="min-width:220px;display:flex;flex-direction:column;gap:10px"><b>Add the hub as a device in Syncthing</b>
        <div class="field"><label for="hubId">Code for Retro Cloud</label><div class="row"><input class="grow mono" id="hubId" value="${esc(S.hub || "")}" readonly><button class="btn sm" id="copyHub" type="button" data-copy="${esc(S.hub || "")}">Copy</button></div></div>
        <span class="small muted">${ME.role === "admin" ? `Check the code matches the one in Syncthing on it (${st.idHint}).` : `To prove it's yours, you'll type the first 7 characters of its ID from Syncthing on it (${st.idHint}).`}</span>
        <div id="pendingBox" class="col" style="gap:8px">${waitLine(`Waiting for your ${st.what} to ask to connect`)}</div></div></div>
    <div class="dlgfoot"><button class="btn" type="button" id="akBack">Back</button></div>`, true);
  $("#hubQr") && ($("#hubQr").innerHTML = qrSvg(S.hub || ""));
  manual = manual || false;
  $("#akBack").onclick = () => { clearTimeout(pendingTimer); firstDevicesDialog(); };
  const poll = async () => {
    if (!$("#pendingBox") || !$("#dlg").open) return;
    try {
      const j = await (await fetch("/api/devices/pending")).json();
      if (j.pending && j.pending.length) {
        $("#akSteps").outerHTML = stepper(syncSteps(st), 1, "akSteps");
        // the admin sees each device's ID; anyone else sees names only and proves theirs with the code from its own app
        $("#pendingBox").innerHTML = j.pending.map(p => p.id
          ? `<div class="lrow">${dtile(st.art, 40)}<div class="grow"><b>${esc(p.name || "A new device")} asked to connect</b><div class="small muted mono">Its ID starts ${esc(p.id.slice(0, 15))}…</div></div>
          <button class="btn sm primary" type="button" data-claim="${esc(p.id)}" data-claimname="${esc(p.name)}">This is mine</button></div>`
          : `<div class="lrow">${dtile(st.art, 40)}<div class="grow"><b>${esc(p.name || "A new device")} asked to connect</b><div class="small muted">Type the first 7 characters of its ID, shown in Syncthing on it, to prove it's yours.</div></div>
          <input class="input mono claimcode" maxlength="9" placeholder="AB12CDE" aria-label="First 7 characters of its ID" style="width:120px;text-transform:uppercase">
          <button class="btn sm primary" type="button" data-claimref="${esc(p.ref)}" data-claimname="${esc(p.name)}">This is mine</button></div>`).join("");
        document.querySelectorAll("[data-claim]").forEach(b => b.onclick = () => confirmDevice(kind, b.dataset.claim, b.dataset.claimname, null, manual));
        document.querySelectorAll("[data-claimref]").forEach(b => b.onclick = () => {
          const code = b.parentElement.querySelector(".claimcode").value.replace(/[^a-z0-9]/gi, "").toUpperCase();
          if (code.length < 7) { toast("Type the first 7 characters of the ID Syncthing shows on your device"); return; }
          confirmDevice(kind, null, b.dataset.claimname, { pending: b.dataset.claimref, code }, manual);
        });
        return;
      }
    } catch (e) { /* try again */ }
    pendingTimer = setTimeout(poll, 3000);
  };
  clearTimeout(pendingTimer); poll();
}
function confirmDevice(kind, id, name, claim, manual) {
  const st = KINDS[kind];
  const byHand = st.manualFolders || (st.appSetup && manual);   // each folder added by hand, at the place its emulator saves
  const android = ANDROID.has(st.art);   // GameCube and Wii go through RetroArch there: set up on their own, below
  const plats = (S.platforms || []).filter(p => !(android && DOLPHIN.has(p.id)));
  const dolphinToo = android && (S.platforms || []).some(p => DOLPHIN.has(p.id));
  openDlg(st.title, `${stepper(syncSteps(st), 2)}
    <div class="lrow">${dtile(st.art, 40)}<div class="grow"><b>${esc(name || "A new device")} asked to connect</b><div class="small muted mono">Its ID starts ${esc(id ? id.slice(0, 15) : (claim && claim.code) || "")}…</div></div><span class="tag ok">This is mine</span></div>
    <div class="field"><label for="cdName">Name</label><input id="cdName" value="${esc(name || ME.name + "'s " + st.what)}"></div>
    <div class="field"><label>Save folders to sync to it</label><div class="chips" id="cdFolders">${plats.map(p => `<label class="chip"><input type="checkbox" value="${esc(p.folder)}" checked> ${esc(p.name)}</label>`).join("")}</div>
      <span class="small muted">You can change these later.${dolphinToo ? " GameCube and Wii are set up separately with RetroArch, straight after this." : ""}</span></div>
    ${byHand ? "" : `<div class="field"><label>Games you send it</label><span class="small muted">${st.pcSetup ? `They go in a <b>Games</b> folder inside this PC's Retro Cloud folder, which you choose next.` : `You choose where they go on your ${st.what} next (a bigger drive or an SD card is fine).`}</span></div>`}
    <div class="dlgfoot"><button class="btn" type="button" id="cdBack">Back</button><button class="btn primary" type="button" id="cdGo">Connect it</button></div>`, true);
  $("#cdBack").onclick = () => addKindDialog(kind, manual);
  $("#cdGo").onclick = async () => {
    $("#cdGo").disabled = true;
    const folders = [...document.querySelectorAll("#cdFolders input:checked")].map(i => i.value);
    const choose = !byHand;   // where games go is always the person's choice (added by hand: they put it where they like)
    try {
      const r = await post("/api/devices/connect", Object.assign(id ? { deviceID: id } : claim, { name: $("#cdName").value, type: st.art, folders, romsLater: choose, newSetup: !!st.pcSetup }));
      id = id || r.device;
      const devName = $("#cdName") ? $("#cdName").value : name;
      if (st.pcSetup) return pcSetupDialog(id, devName);
      openDlg(st.title, `${stepper(syncSteps(st), 3)}
          <div class="note ok">✓ Your ${st.what} is connected. In Syncthing on it, each save folder now shows as offered by Retro Cloud.</div>
          <ol class="small" style="margin:0;padding-left:18px;display:flex;flex-direction:column;gap:6px"><li>${st.foldersHelp || `Accept each one and set its folder to that console's emulator save folder (the Emulators tab says which emulator each console uses).`}</li>
          <li>Games you send from the ROMs tab arrive in the <b>Retro Cloud ROMs</b> folder: put it ${kind === "clamshell" ? `at <span class="mono">/userdata/roms</span> or` : "in"} a folder just for games, not one an emulator saves into.</li></ol>
          ${dolphinToo ? `<div class="lrow"><span class="grow"><b>GameCube and Wii</b><div class="small muted">They run in RetroArch on it, and take one more step.</div></span><button class="btn sm soft" type="button" id="dolGo">Set up GameCube &amp; Wii</button></div>` : ""}
          <div class="dlgfoot"><button class="btn primary" type="button" data-close>Done</button></div>`, true);
      if ($("#dolGo")) $("#dolGo").onclick = () => dolphinDialog(id, devName);
      load(true);
    } catch (e) { toast(e.message); $("#cdGo").disabled = false; }
  };
}
window.addKindDialog = addKindDialog;

/* ---------- New Android devices: the Retro Cloud app sets them up ----------
   The app registers the device with its own sign-in (no code to type), so this only waits for it to appear. */
let appWait = null;
const APP_STEPS = ["Install two apps", "Set up this device", "Connected"];
function appSetupDialog(kind) {
  const st = KINDS[kind];
  const before = new Set((S.devices || []).map(d => d.id));
  const inApp = document.documentElement.classList.contains("android");   // this page is open in the Retro Cloud app on the device
  openDlg(st.title, `${stepper(APP_STEPS, 0, "asSteps")}
    <p class="muted" style="margin:0">The Retro Cloud app sets your ${st.what} up: it makes a Retro Cloud folder (Games and Saves, one folder per console), connects Syncthing, and checks each emulator saves in the right place.</p>
    <div class="lrow" style="align-items:flex-start">${dtile(st.art, 36)}<div class="grow"><b>Install two apps</b><div class="small">${st.app}</div></div></div>
    <div class="lrow" style="align-items:flex-start"><div class="grow"><b>Set up this device</b><div class="small">${inApp ? `It asks where Retro Cloud should live, connects Syncthing-Fork (you paste its key: Syncthing-Fork → Settings → Syncthing Options → <b>Syncthing API Key</b>), adds every folder at its exact place and walks you through each emulator. No code to type.` : st.add}</div></div>
      ${inApp ? `<button class="btn primary" type="button" id="appSetupGo">Set up this device</button>` : ""}</div>
    <div id="appBox">${waitLine("Waiting for the app")}</div>
    <div class="dlgfoot"><button class="btn" type="button" id="asBack">Back</button><button class="btn" type="button" id="byHand">Set it up by hand instead</button><button class="btn primary" type="button" data-close>Close</button></div>`, true);
  $("#asBack").onclick = () => { clearTimeout(appWait); firstDevicesDialog(); };
  $("#byHand").onclick = () => { clearTimeout(appWait); addKindDialog(kind, true); };
  if ($("#appSetupGo")) $("#appSetupGo").onclick = e => openAppSetup(e.currentTarget);
  const poll = async () => {
    if (!$("#appBox") || !$("#dlg").open) return;
    try {
      await load(true);
      const d = (S.devices || []).find(x => !before.has(x.id) && !x.hub);
      if (d) {
        $("#asSteps").outerHTML = stepper(APP_STEPS, 3, "asSteps");
        $("#appBox").innerHTML = `<div class="note ok">✓ <b>${esc(d.name)}</b> is connected. Finish the checklist in the app: it ticks each console off once a save lands in its folder.</div>`;
        return;
      }
    } catch (e) { /* try again */ }
    appWait = setTimeout(poll, 4000);
  };
  clearTimeout(appWait); poll();
}

/* ---------- New Windows PCs: one Retro Cloud folder, set up by this page on that PC ----------
   Opened on the PC itself, the page talks to Syncthing there (http://127.0.0.1:8384, with its API key, which Syncthing
   allows from any page): it adds Retro Cloud and every folder at its exact place, then shows each emulator's one
   setting and ticks a console off when a save lands in its folder. Nothing to download or run. */
const LOCAL_ST = "http://127.0.0.1:8384";
async function localSt(key, method, path, body) {
  let r;
  try {
    r = await fetch(LOCAL_ST + path, { method, headers: Object.assign({ "X-API-Key": key }, body ? { "Content-Type": "application/json" } : {}),
      body: body ? JSON.stringify(body) : undefined });
  } catch (e) {
    throw new Error("Can't reach Syncthing on this computer. Open this page on the PC you're setting up, with Syncthing running (and allow it if the browser asks about this device).");
  }
  if (r.status === 401 || r.status === 403) throw new Error("Syncthing didn't take that key: copy it again");
  if (r.status === 404 && method === "GET") return null;
  if (!r.ok) throw new Error("Syncthing said " + r.status + ": " + (await r.text()).slice(0, 200));
  const t = await r.text();
  return t ? JSON.parse(t) : {};
}
const winJoin = (root, rel) => root.replace(/[\\/]+$/, "") + "\\" + rel.replace(/\//g, "\\");
const under = (a, b) => { const x = a.toLowerCase().replace(/[\\/]+$/, "") + "\\", y = b.toLowerCase().replace(/[\\/]+$/, "") + "\\"; return x.startsWith(y) || y.startsWith(x); };
async function addLocalFolder(key, hub, f, path) {
  const have = await localSt(key, "GET", "/rest/config/folders/" + encodeURIComponent(f.id));
  if (have) {
    if (have.path.toLowerCase().replace(/[\\/]+$/, "") !== path.toLowerCase()) return "already on this PC at " + have.path + " (left as it is)";
    if (!(have.devices || []).some(d => d.deviceID === hub)) {
      have.devices = (have.devices || []).concat([{ deviceID: hub }]);
      await localSt(key, "PUT", "/rest/config/folders/" + encodeURIComponent(f.id), have);
    }
    return "ok";
  }
  await localSt(key, "PUT", "/rest/config/folders/" + encodeURIComponent(f.id), { id: f.id, label: f.label, path, type: "sendreceive", devices: [{ deviceID: hub }] });
  return "added";
}
let pcWatch = null;
function pcSetupDialog(id, name) {
  const key0 = sessionStorage.getItem("rc.stkey." + id) || "";
  openDlg("Set up " + name, `${stepper(syncSteps(KINDS.pc), 3)}
    <p class="muted" style="margin:0">Do this <b>on ${esc(name)}</b>, in this page. Everything Retro Cloud goes in one folder there: <b>Games</b> (one folder per console) and <b>Saves</b> (each console's save folder). This page adds them to Syncthing at exactly those places and checks each emulator.</p>
    <div class="field"><label for="pcRoot">Retro Cloud folder</label><input id="pcRoot" class="mono" value="C:\\Retro Cloud" autocomplete="off">
      <span class="small muted">Another drive is fine, for example <span class="mono">D:\\Retro Cloud</span>. A folder just for this, not one an emulator saves into.</span></div>
    <div class="field"><label for="pcKey">Syncthing API key</label><input id="pcKey" class="mono" value="${esc(key0)}" placeholder="Syncthing › Actions › Settings › API Key" autocomplete="off">
      <span class="small muted">So this page can talk to Syncthing: open <a href="${LOCAL_ST}" target="_blank" rel="noopener">${LOCAL_ST}</a>, then <b>Actions → Settings → General</b>, and copy the <b>API Key</b>.</span></div>
    <div id="pcSay" class="note" hidden></div>
    <div id="pcList" class="col" style="gap:14px"></div>
    <div class="dlgfoot"><button class="btn primary" type="button" id="pcGo">Set it up</button></div>`, true);
  $("#pcGo").onclick = async () => {
    const say = (t, kind) => { const b = $("#pcSay"); b.innerHTML = t; b.className = "note" + (kind ? " " + kind : ""); b.hidden = !t; };
    const root = $("#pcRoot").value.trim().replace(/[\\/]+$/, ""), key = $("#pcKey").value.trim();
    if (!/^[A-Za-z]:\\/.test(root + "\\")) return say("Type a folder on this PC, like D:\\Retro Cloud", "bad");
    if (key.length < 16) return say("Paste Syncthing's API key first", "bad");
    $("#pcGo").disabled = true;
    try {
      say("Checking this is " + esc(name) + "…");
      const me = (await localSt(key, "GET", "/rest/system/status")).myID;
      if (me !== id) throw new Error(`This page is open on a different computer (its Syncthing is ${esc(me.slice(0, 7))}…). Open it on ${esc(name)}.`);
      sessionStorage.setItem("rc.stkey." + id, key);
      await post("/api/devices/setup-root", { deviceID: id, root }).catch(e => { if (!/already set up/.test(e.message)) throw e; });
      const plan = await (await fetch("/api/devices/setup-plan?id=" + encodeURIComponent(id))).json();
      if (plan.error) throw new Error(plan.error);
      const hubDev = (await localSt(key, "GET", "/rest/config/devices/" + plan.hub)) || { deviceID: plan.hub, name: plan.hubName, addresses: ["dynamic"], compression: "metadata" };
      hubDev.autoAcceptFolders = false;   // folders go only where this page puts them
      await localSt(key, "PUT", "/rest/config/devices/" + plan.hub, hubDev);
      await romsState(id, { now: true });   // the hub offers its Games folder now
      const notes = [];
      const games = winJoin(plan.root, plan.games.path);
      if (plan.games.id) {
        const r = await addLocalFolder(key, plan.hub, plan.games, games);
        if (r.startsWith("already")) notes.push("Games: " + r);
      }
      for (const f of plan.folders.filter(f => !f.find)) {
        say("Adding " + esc(f.name) + "…");
        const r = await addLocalFolder(key, plan.hub, f, winJoin(plan.root, f.path));
        if (r.startsWith("already")) notes.push(esc(f.name) + ": " + esc(r));
      }
      say(`✓ Done: Retro Cloud is in Syncthing on ${esc(name)}, with every folder in ${esc(plan.root)}. Now point each emulator below.` + notes.map(n => "<br>" + n).join(""), "ok");
      pcChecklist(id, key, plan);
    } catch (e) { say(esc(e.message), "bad"); }
    $("#pcGo").disabled = false;
  };
}
// Each emulator's one setting, with its path to copy; a console ticks off once a save is in its folder here.
const PC_MARK = { saved: ["✓", "ok"], wrong: ["!", "bad"], wait: ["…", "warn"] };
function pcChecklist(id, key, plan) {
  const byPid = Object.fromEntries(plan.folders.map(f => [f.platform, f]));
  const pathOf = f => f.find ? (sessionStorage.getItem("rc.find." + f.id) || "") : winJoin(plan.root, f.path);
  const fill = (s, f) => s.replace("{root}", plan.root).replace("{path}", f ? pathOf(f) : "");
  const mark = k => `<span class="c" style="font-weight:800;width:14px;text-align:center;color:var(--${PC_MARK[k][1]}-ink)">${PC_MARK[k][0]}</span>`;
  const cards = plan.emulators.map(e => {
    const mine = e.consoles.filter(c => byPid[c]);
    if (!mine.length) return "";
    const steps = e.steps.map(s => `<li>${esc(fill(s, byPid[mine[0]]))}</li>`).join("");
    const rows = mine.map(c => { const f = byPid[c]; return `<div class="lrow" data-pid="${esc(c)}">${mark("wait")}<span class="grow"><b>${esc(f.name)}</b>${f.find ? "" : ` <span class="small muted mono">${esc(pathOf(f))}</span>`}</span>${f.find
      ? `<input class="input mono pcfind" data-fid="${esc(f.id)}" placeholder="Paste the folder's address" value="${esc(pathOf(f))}" style="flex:1 1 220px;padding:6px 9px"><button class="btn sm" type="button" data-addfind="${esc(c)}">Add</button>`
      : `<button class="btn sm" type="button" data-copy="${esc(pathOf(f))}">Copy</button>`}</div>`; }).join("");
    return `<div class="col" style="gap:8px"><div class="row" style="gap:10px;flex-wrap:wrap"><b>${esc(e.name)}</b><a class="small" href="${esc(e.get)}" target="_blank" rel="noopener">Get it ↗</a></div>
      <ol class="small muted" style="margin:0;padding-left:18px">${steps}<li>Then save once in any game.</li></ol>${rows}</div>`;
  }).join("");
  $("#pcList").innerHTML = `<div class="field"><label>Point each emulator at its folder</label><span class="small muted">Change the one setting shown in each emulator you use, then save once in any game: its console ticks itself off. Games go in <span class="mono">${esc(winJoin(plan.root, "Games"))}\\&lt;console&gt;</span>.</span></div>${cards}`;
  document.querySelectorAll("#pcList [data-addfind]").forEach(b => b.onclick = async () => {
    const f = byPid[b.dataset.addfind], input = b.parentElement.querySelector(".pcfind"), p = input.value.trim().replace(/^"|"$/g, "").replace(/[\\/]+$/, "");
    if (!/^[A-Za-z]:\\/.test(p + "\\")) return toast("Paste the folder's full address, like C:\\Users\\you\\AppData\\Roaming\\Dolphin Emulator\\GC");
    if (under(p, winJoin(plan.root, "Games"))) return toast("That's inside the Games folder: saves there never sync. Paste the emulator's own save folder.");
    try {
      const r = await addLocalFolder(key, plan.hub, f, p);
      sessionStorage.setItem("rc.find." + f.id, p);
      toast(r.startsWith("already") ? f.name + ": " + r : f.name + " added");
      check();
    } catch (e) { toast(e.message); }
  });
  const SAVE = /\.(sav|srm|dsv|rtc|mcd|mcr|mc|ps2|eep|sra|fla|mpk|gci)$/i;
  const check = async () => {
    if (!$("#pcList") || !$("#dlg").open) return;
    const consoles = {};
    let wrong = [];
    try {
      const g = plan.games.id ? await localSt(key, "GET", "/rest/db/browse?folder=" + encodeURIComponent(plan.games.id) + "&levels=1") : null;
      for (const [dir, files] of Object.entries(g || {})) for (const n of Object.keys(files || {})) if (SAVE.test(n)) wrong.push(dir + "/" + n);
      for (const f of plan.folders) {
        const st = await localSt(key, "GET", "/rest/db/status?folder=" + encodeURIComponent(f.id)).catch(() => null);
        const bad = wrong.find(w => w.split("/")[0] === f.console);
        const state = st && st.localFiles > 0 ? "saved" : bad ? "wrong" : st ? "waiting" : "missing";
        consoles[f.platform] = { state, path: pathOf(f) || null, emulator: f.emulator,
          note: state === "wrong" ? "A save is next to the game (Games/" + bad + "): its save folder setting isn't changed yet"
            : state === "missing" ? (f.find ? "paste where the emulator keeps it" : "not in Syncthing on this PC") : state === "waiting" ? "no save in its folder yet" : null };
        const row = document.querySelector(`#pcList [data-pid="${f.platform}"] .c`);
        if (row) { const m = PC_MARK[state === "saved" || state === "wrong" ? state : "wait"]; row.textContent = m[0]; row.style.color = `var(--${m[1]}-ink)`; }
      }
      await post("/api/devices/setup-report", { deviceID: id, consoles, syncthing: "Syncthing on " + name });
    } catch (e) { /* the next round tries again */ }
    clearTimeout(pcWatch);
    pcWatch = setTimeout(check, 6000);
  };
  check();
}
window.pcSetupDialog = pcSetupDialog;

/* Inside the Retro Cloud app on an Android device: open its Set up screen, signed in as this person (like This device). */
async function openAppSetup(b) {
  b.disabled = true;
  try {
    const r = await fetch("/api/device/key", { method: "POST", headers: { "X-RetroCloud": "1", "Content-Type": "application/json" }, body: "{}" });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.key) throw new Error(j.error || "the dashboard didn't answer");
    const back = location.origin + location.pathname + "#app-update";
    location.href = "intent://setup#Intent;scheme=retrocloud;package=io.retrocloud.app;S.key=" + encodeURIComponent(j.key)
      + ";S.browser_fallback_url=" + encodeURIComponent(back) + ";end";
  } catch (e) { toast("Couldn't open Set up this device: " + e.message); }
  setTimeout(() => { b.disabled = false; }, 1500);
}


/* ---------- GameCube and Wii on Android: RetroArch's Dolphin core ----------
   Dolphin for Android keeps its saves where Android won't let Syncthing in, so everyone else uses RetroArch's Dolphin
   core, which saves exactly like Dolphin on a PC. Its save folder is one the core picks, so the person adds it in
   Syncthing-Fork by hand (with the folder ID shown here) and the hub shares it back the moment it's offered. */
const ANDROID = new Set(["phone", "fold", "duo", "handheld"]);
const DOLPHIN = new Set(["gc", "wii"]);
let watchDol = null;
async function dolphinState(id) {
  try { return (await post("/api/devices/dolphin", { deviceID: id })).folders; } catch (e) { toast(e.message); return null; }
}
async function dolphinDialog(id, name) {
  const f = await dolphinState(id);
  if (!f) return;
  const label = { gc: "GameCube", wii: "Wii" };
  const fid = pid => f[pid] && f[pid].id ? `<div class="field"><label>Folder ID</label><div class="row"><input class="grow mono" readonly value="${esc(f[pid].id)}" aria-label="${label[pid]} folder ID"><button class="btn sm" type="button" data-copy="${esc(f[pid].id)}">Copy</button></div></div>` : "";
  const live = `<div class="ticks" id="dolLive"></div>`;
  const trouble = `<details class="fold"><summary>Something not right?</summary><ul class="small" style="margin:8px 0 0;padding-left:18px">
      <li><b>Stays on "Waiting":</b> check the Folder ID matches exactly, and that <b>Retro Cloud</b> is switched on in that folder's <b>Devices</b>.</li>
      <li><b>Saves from before:</b> anything already in the folder joins your cloud saves; if the same save differs on two devices, the dashboard asks which one to keep.</li>
      <li><b>Don't tick GameCube or Wii in the device's other settings:</b> Syncthing would make the folder somewhere RetroArch doesn't look. If that happens, remove that folder in Syncthing-Fork and follow the GameCube folder step.</li></ul></details>`;
  const page = (h, t, more) => `<h3 style="font-size:17px">${h}</h3><p style="margin:0">${t}</p>${more || ""}${live}`;
  const steps = [
    { n: "RetroArch", body: `<p class="muted" style="margin:0">On Android, GameCube and Wii games run in <b>RetroArch</b> with its <b>Dolphin</b> core. It saves exactly like Dolphin on a PC, so your saves carry across to your other devices.</p>`
      + page("Get RetroArch and its Dolphin core", `Install <a href="https://play.google.com/store/apps/details?id=com.retroarch" target="_blank" rel="noopener">RetroArch</a> (free). Open it: <b>Main Menu → Load Core → Download a Core</b>, and pick <b>Nintendo - GameCube / Wii (Dolphin)</b>.`) },
    { n: "Save folder", body: page("Keep its saves where Syncthing can see them", `In RetroArch: <b>Settings → Directory → Save Files</b>. If the folder is inside <span class="mono">Android/data</span>, change it to a normal one such as <span class="mono">RetroArch/saves</span> on the device's storage: Android hides <span class="mono">Android/data</span> from other apps.`) },
    { n: "Start a game", body: page("Start a game once", `Load any GameCube game with the Dolphin core, then quit it. That makes its save folder. Play Wii as well? Start a Wii game once too.`) },
    { n: "GameCube folder", body: page("Add GameCube in Syncthing-Fork", `In Syncthing-Fork: <b>Folders → +</b>. Set <b>Folder label</b> to GameCube and the <b>Folder ID</b> below.`,
      `${fid("gc")}<ul class="small" style="margin:0;padding-left:18px"><li><b>Directory</b>: tap it, open RetroArch's save folder, then <b>dolphin-emu → User → GC</b> (no <b>dolphin-emu</b> folder? then just <b>User → GC</b>).</li>
        <li>Under <b>Devices</b>, switch on <b>Retro Cloud</b>. Tap ✓.</li></ul>`) },
    { n: "Wii folder", body: page("Wii too (if you play it)", `The same again: <b>Folder label</b> Wii, the Wii <b>Folder ID</b> below, and the <b>Wii</b> folder next to <b>GC</b>.`, fid("wii")) },
    { n: "Check", body: page("Done", `The hub picks each one up within a few seconds and starts syncing. This list ticks itself off:`) + trouble },
  ];
  const show = st => {
    const tick = pid => st[pid].state === "on" ? `<span class="ok">✓ ${label[pid]} connected: saves sync both ways</span>`
      : st[pid].state === "missing" ? `<span style="color:var(--bad-ink)">! ${label[pid]} isn't set up on the hub yet: ask your Retro Cloud admin</span>`
        : `<span>… Waiting for ${label[pid]} from ${esc(name)}${pid === "wii" ? ", if you play Wii" : ""}</span>`;
    $("#dolLive") && ($("#dolLive").innerHTML = ["gc", "wii"].filter(pid => st[pid]).map(tick).join(""));
  };
  let last = f;
  pages("GameCube & Wii on " + name, steps, 0, { after: () => show(last) });
  clearInterval(watchDol);
  watchDol = setInterval(async () => {
    if (!$("#dolLive") || !$("#dlg").open) return clearInterval(watchDol);
    const st = await dolphinState(id);
    if (!st) return;
    last = st;
    show(st);
    if (Object.values(st).some(x => x.just)) { toast("Connected"); load(true); }
  }, 4000);
}
window.dolphinDialog = dolphinDialog;


/* ---------- where games go: the device's Retro Cloud ROMs folder, wherever its owner wants it ----------
   The app on the device decides where a folder the hub offers ends up, and nothing on the hub can reach in to
   change it. So to pick the place, the person adds the folder in their app themselves (its folder ID and their path,
   both with Copy buttons here) and the hub shares it back as soon as it's offered: the line below ticks itself. */
let watchRoms = null;
async function romsState(id, extra) {
  try { return await post("/api/devices/roms", Object.assign({ deviceID: id }, extra || {})); } catch (e) { toast(e.message); return null; }
}
async function romsDialog(id, name, type, move, kind) {
  const r = await romsState(id, move ? { move: true } : null);
  if (!r) return;
  const android = ANDROID.has(type);
  const removeStep = !move ? "" : `<div class="lrow" style="align-items:flex-start"><div class="grow"><b>First, take the old folder out of Syncthing</b><div class="small muted">${android
    ? `In Syncthing-Fork, open <b>Retro Cloud ROMs</b> and remove it (the bin icon). That only stops syncing it: your games stay where they are. Want them in the new place? Move them there now with a file manager, so they don't download again.`
    : `On the Syncthing page (<span class="mono">http://127.0.0.1:8384</span> on that device), click <b>Retro Cloud ROMs</b> → <b>Edit</b> → <b>Remove</b>. That only stops syncing it: your games stay where they are. Want them in the new place? Move the <b>Retro Cloud ROMs</b> folder there now, so they don't download again.`}</div></div></div>`;
  openDlg((move ? "Move where games go: " : "Where games go: ") + name, `
    <p style="margin:0">Games you send ${esc(name)} from the ROMs tab arrive in a <b>Retro Cloud ROMs</b> folder, one folder per console inside it. Put that folder wherever you like: Syncthing on ${esc(name)} decides where it lives, so you add it there yourself, with the details below.</p>
    <div class="note warn">Pick a folder just for games, not one an emulator saves into: saves next to games never sync.</div>
    ${removeStep}
    ${android ? "" : `<div class="field"><label for="romsWhere">Where should it go?</label><input id="romsWhere" class="mono" placeholder="${kind === "pc" || type === "pc" ? "e.g. D:\\Games" : "e.g. /mnt/games"}" autocomplete="off">
      <span class="small muted">A drive or folder on ${esc(name)}. The <b>Retro Cloud ROMs</b> folder goes inside it.</span></div>`}
    <h3 style="font-size:16px">Add the folder in Syncthing</h3>
    <p class="small" style="margin:0">${android ? `In Syncthing-Fork: <b>Folders → +</b>, with <b>Folder label</b> Retro Cloud ROMs and this <b>Folder ID</b>:`
      : `On the Syncthing page (<span class="mono">http://127.0.0.1:8384</span> on that device), click <b>+ Add Folder</b>, with <b>Folder Label</b> Retro Cloud ROMs and:`}</p>
    <div class="field"><label>Folder ID</label><div class="row"><input class="grow mono" readonly value="${esc(r.id)}" aria-label="Folder ID"><button class="btn sm" type="button" data-copy="${esc(r.id)}">Copy</button></div></div>
    ${android ? `<ul class="small" style="margin:0;padding-left:18px"><li><b>Directory</b>: tap it, go where you want your games (your SD card, for example), make a folder called <b>Retro Cloud ROMs</b> and pick it.</li>
        <li>Under <b>Devices</b>, switch on <b>Retro Cloud</b>. Tap ✓.</li></ul>`
      : `<div class="field"><label>Folder Path</label><div class="row"><input class="grow mono" id="romsPath" readonly placeholder="Type where above first" aria-label="Folder Path"><button class="btn sm" type="button" id="romsPathCopy" data-copy="" disabled>Copy</button></div>
        <span class="small muted">On the <b>Sharing</b> tab, tick <b>Retro Cloud</b>. <b>Save</b>.</span></div>`}
    <div class="field"><label>Check</label><span class="small muted">The hub picks it up within a few seconds. Games you've sent before come down into the new folder.</span><div id="romsLive"></div></div>
    <div class="dlgfoot">${move ? `<button class="btn" type="button" id="romsUsual">Leave it where it was</button>` : ""}<button class="btn primary" type="button" data-close>Done</button></div>`);
  const where = $("#romsWhere");
  const path = () => {
    const w = (where && where.value || "").trim().replace(/[\\/]+$/, "");
    const sep = /^[A-Za-z]:/.test(w) || w.includes("\\") ? "\\" : "/";
    return w ? w + sep + "Retro Cloud ROMs" : "";
  };
  if (where) where.addEventListener("input", () => {
    const p = path();
    $("#romsPath").value = p;
    $("#romsPathCopy").dataset.copy = p;
    $("#romsPathCopy").disabled = !p;
  });
  const show = x => {
    $("#romsLive") && ($("#romsLive").innerHTML = x.state === "on" ? okLine("Connected: games you send arrive in your Retro Cloud ROMs folder")
      : x.state === "old" ? `<div class="small" style="color:var(--warn-ink)">… <b>Now take the old Retro Cloud ROMs folder out of Syncthing</b> on ${esc(name)} (see above)</div>`
      : waitLine(`Waiting for ${esc(name)} to add the folder (Retro Cloud must be ticked on its Sharing tab)`));
  };
  show(r);
  if ($("#romsUsual")) $("#romsUsual").onclick = async () => {
    const x = await romsState(id, { now: true });
    if (x) { show(x); toast("Left where it was"); }
  };
  clearInterval(watchRoms);
  watchRoms = setInterval(async () => {
    if (!$("#romsLive") || !$("#dlg").open) return clearInterval(watchRoms);
    const x = await romsState(id);
    if (!x) return;
    show(x);
    if (x.just) toast("Connected");
  }, 4000);
}
window.romsDialog = romsDialog;


/* ---------- the Emulators tab: what to use where, and suggestions for new ones ---------- */
let E = null;
async function loadEmus() {
  const r = await fetch("/api/emulators"), j = await r.json();
  if (signedOut(r, j)) return null;
  return (E = j);
}
const REQ_TAG = { new: "", planned: "info", added: "ok", declined: "bad" };
const EMU_ART = { pc: "pc", phone: "phone", deck: "deck", handheld: "clamshell", n3ds: "n3ds" };   // each column's device picture
function reqRow(r, admin) {
  const plat = ((E.platforms.find(p => p.id === r.platform)) || { name: r.platform === "other" ? "Another device" : r.platform }).name;
  const head = `<b>${esc(r.emulator)}</b> <span class="muted">for ${esc(r.console)} on ${esc(plat)}</span> <span class="tag ${REQ_TAG[r.status] || ""}">${esc(E.states[r.status] || r.status)}</span>
    <div class="small muted">${admin ? `From ${esc(r.name)} · ` : ""}${esc(r.why)} · ${esc(when(r.at))}${r.reply ? ` · Reply: ${esc(r.reply)}` : ""}</div>`;
  if (!admin) return `<div class="lrow" style="margin-bottom:8px"><div class="grow" style="min-width:220px">${head}</div></div>`;
  return `<div class="lrow${r.status === "new" && !r.seen ? " unseen" : ""}" style="flex-direction:column;align-items:stretch"><div>${head}</div>
    <div class="row" style="flex-wrap:wrap;gap:6px">${Object.entries(E.states).filter(([k]) => k !== "new").map(([k, v]) => `<button class="btn sm ${r.status === k ? "soft" : ""}" type="button" data-req="${esc(r.id)}" data-st="${k}">${esc(v)}</button>`).join("")}
      <button class="btn sm" type="button" data-req="${esc(r.id)}" data-st="reply">Reply…</button><button class="btn sm danger" type="button" data-req="${esc(r.id)}" data-st="delete">Delete</button></div></div>`;
}
async function renderEmus() {
  try { if (!await loadEmus()) return; }
  catch (e) { $("#emusView").innerHTML = `<div class="banner bad">Can't read the emulator list: ${esc(e.message)}</div>`; return; }
  const cols = E.platforms, admin = ME.role === "admin";
  const cell = (c, p) => {
    const list = c[p.id] || [];
    if (!list.length) return `<td><span class="none">${p.id === "phone" && c.phoneNote ? esc(c.phoneNote) : "Not supported yet"}</span></td>`;
    return `<td>${list.map(e => `<span class="e"><b>${esc(e.name)}</b>${e.url ? ` <a href="${esc(e.url)}" target="_blank" rel="noopener">Get it ↗</a>` : ""}<small>Saves: ${esc(e.saves)}</small></span>`).join("")}</td>`;
  };
  const mine = admin ? [] : E.requests;
  const suggest = `<button class="btn primary" type="button" id="suggestBtn">${ic(I.plus, 15)}Suggest an emulator</button>`;
  $("#emusView").innerHTML = `<div class="vhead"><div><h1>Emulators that sync</h1><p>Use these and your saves sync between your devices by themselves; the hub converts them between emulators. Point each emulator's save folder at the matching Retro Cloud folder Syncthing made (its name is under each console).</p></div>
      ${admin ? `<span class="row" style="gap:8px;flex-wrap:wrap"><button class="btn" type="button" id="noteBtn">Note one for later</button>${suggest}</span>` : suggest}</div>
    <div class="scroll"><table class="t emu"><thead><tr><th>Console</th>${cols.map(p => `<th>${dart(EMU_ART[p.id] || "other", 26)}<div style="margin-top:4px">${esc(p.name)}</div></th>`).join("")}</tr></thead>
      <tbody>${E.consoles.map(c => `<tr><td><b>${esc(c.name)}</b><div class="mono muted">${esc(c.folder)}</div></td>${cols.map(p => cell(c, p)).join("")}</tr>`).join("")}</tbody></table></div>
    ${mine.length ? `<section class="block" style="margin-top:28px"><h2 class="sec">Your suggestions</h2>${mine.map(r => reqRow(r, false)).join("")}</section>` : ""}`;
  $("#suggestBtn").onclick = () => suggestDialog(false);
  if ($("#noteBtn")) $("#noteBtn").onclick = () => suggestDialog(true);
}
function suggestDialog(later) {
  openDlg(later ? "Note an emulator for later" : "Suggest an emulator", `<p class="muted" style="margin:0">${ME.role === "admin" ? "Note one for later: it goes in your Inbox with the others." : "It goes to the admin, who decides what gets added. You'll see the answer on this tab."}</p>
    <div class="field"><label for="sgConsole">Which console is it for?</label><select id="sgConsole">${E.consoles.map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("")}<option value="other">Another console</option></select></div>
    <div class="field" id="sgOtherBox" hidden><label for="sgOther">Which console?</label><input id="sgOther" maxlength="40"></div>
    <div class="field"><label for="sgPlatform">On which device?</label><select id="sgPlatform">${E.platforms.map(p => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}<option value="other">Something else</option></select></div>
    <div class="field"><label for="sgEmu">Which emulator?</label><input id="sgEmu" maxlength="60" placeholder="e.g. Lemuroid"></div>
    <div class="field"><label for="sgWhy">Why this one, and not one that's already supported?</label><textarea id="sgWhy" rows="4" maxlength="1000" placeholder="e.g. It runs better on my phone, or my saves are already in it"></textarea></div>
    <div class="dlgfoot"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary" type="button" id="sgGo">Send suggestion</button></div>`);
  $("#sgConsole").onchange = () => { $("#sgOtherBox").hidden = $("#sgConsole").value !== "other"; };
  $("#sgGo").onclick = async () => {
    $("#sgGo").disabled = true;
    try {
      await post("/api/emulators/suggest", { console: $("#sgConsole").value, consoleOther: $("#sgOther").value, platform: $("#sgPlatform").value, emulator: $("#sgEmu").value, why: $("#sgWhy").value });
      closeDlg(); toast("Sent. You'll see the answer on the Emulators tab."); renderEmus(); afterMe();
    } catch (e) { toast(e.message); $("#sgGo").disabled = false; }
  };
}
// Reports PCs sent (Toolbox > Send a report): each PC's latest, at the top of the Inbox.
let REPORTS = [];
const reportRow = r => `<div class="lrow${r.new ? " unseen" : ""}"><div class="grow"><b>${esc(r.owner || "")}${r.owner ? "'s " : ""}${esc(r.name)}</b> ${r.new ? `<span class="tag info">new</span>` : ""}
    <div class="small muted">Report sent ${esc(ago(r.at))}</div></div><button class="btn sm soft" type="button" data-report="${esc(r.device)}">Read</button></div>`;
async function reportDialog(device) {
  const r = REPORTS.find(x => x.device === device) || { name: device };
  let text;
  try { const res = await fetch("/api/reports/text?device=" + encodeURIComponent(device)); text = await res.text(); if (!res.ok) throw new Error(text); }
  catch (e) { return toast(e.message); }
  openDlg(`Report from ${r.owner ? r.owner + "'s " : ""}${r.name}`, `<div class="note">Sent ${esc(ago(r.at))}. Read only: nothing on that PC was changed.</div>
    <pre class="report">${esc(text)}</pre>
    <div class="dlgfoot"><button class="btn" type="button" id="repBack">Back to the Inbox</button></div>`, true);
  $("#repBack").onclick = inboxDialog;
  afterMe();
}
async function inboxDialog() {
  try { if (!await loadEmus()) return; } catch (e) { return toast(e.message); }
  try { REPORTS = (await (await fetch("/api/reports")).json()).reports || []; } catch (e) { REPORTS = []; }
  const rs = E.requests;
  openDlg("Inbox", `${!REPORTS.length && !rs.length ? `<p class="muted" style="text-align:center;margin:20px 0">Nothing in the Inbox. When someone sends a suggestion from the Emulators tab, or a PC sends a report, it shows up here.</p>` : ""}
    ${REPORTS.length ? `<h3 style="font-size:16px">Reports from PCs</h3>${REPORTS.map(reportRow).join("")}` : ""}
    ${rs.length ? `<h3 style="font-size:16px;margin-top:8px">Emulator suggestions</h3><p class="small muted" style="margin:0">Mark each one so the person who sent it knows what you decided.</p>${rs.map(r => reqRow(r, true)).join("")}` : ""}
    <div class="dlgfoot"><button class="btn" type="button" data-close>Close</button></div>`);
  const fresh = rs.filter(r => !r.seen && r.status === "new");
  for (const r of fresh) { try { await post("/api/emulators/review", { id: r.id }); } catch (e) { /* stays new */ } }
  if (fresh.length) afterMe();
}
document.addEventListener("click", async e => {
  if (e.target.closest("#mailBtn")) return inboxDialog();
  const rep = e.target.closest("[data-report]");
  if (rep) return reportDialog(rep.dataset.report);
  const b = e.target.closest("[data-req]");
  if (!b) return;
  const id = b.dataset.req, st = b.dataset.st;
  const body = { id };
  if (st === "reply") {
    const r = E.requests.find(x => x.id === id);
    openDlg("Reply to " + r.name, `<div class="field"><label for="rpText">A short answer they'll see under their suggestion</label><textarea id="rpText" rows="4" maxlength="500">${esc(r.reply || "")}</textarea></div>
      <div class="dlgfoot"><button class="btn" type="button" id="rpBack">Back</button><button class="btn primary" type="button" id="rpGo">Save reply</button></div>`);
    $("#rpBack").onclick = inboxDialog;
    $("#rpGo").onclick = async () => { try { await post("/api/emulators/review", { id, reply: $("#rpText").value }); toast("Saved"); inboxDialog(); } catch (err) { toast(err.message); } };
    return;
  }
  if (st === "delete") { if (!confirm("Delete this suggestion?")) return; body.delete = true; } else body.status = st;
  try { await post("/api/emulators/review", body); await inboxDialog(); afterMe(); } catch (err) { toast(err.message); }
});


/* ---------- adding a 3DS: a download for its SD card, one Luma setting, and a live check that it worked ---------- */
let watch3ds = null;
const N3_NAME = ["Name"];
function add3dsDialog() {
  openDlg("Add a 3DS", `${stepper(N3_NAME.concat(N3_STEPS), 0)}
    <div class="field"><label for="n3Name">Name</label><input id="n3Name" value="${esc(ME.name)}'s 3DS" maxlength="40"></div>
    <p class="small muted" style="margin:0">The 3DS doesn't use Syncthing. It gets its own key and talks to the hub through the Retro Cloud module. You can add as many as you like; each gets its own key.</p>
    <div class="field"><label>What you need</label>
      <div class="lrow"><div class="grow"><b>Luma3DS 13.5</b><div class="small muted">The custom firmware the Retro Cloud module is built for. The next step checks it.</div></div></div>
      <div class="lrow"><div class="grow"><b>A way to copy files to its SD card</b><div class="small muted">A PC with a microSD reader or adapter.</div></div></div>
      <div class="lrow"><div class="grow"><b>Wi-Fi on the 3DS</b><div class="small muted">At home or anywhere else.</div></div></div></div>
    <div class="dlgfoot"><button class="btn" type="button" id="n3Back">Back</button><button class="btn primary" type="button" id="n3Go">Next</button></div>`, true);
  $("#n3Back").onclick = firstDevicesDialog;
  $("#n3Go").onclick = async () => {
    $("#n3Go").disabled = true;
    try { const r = await post("/api/devices/add-3ds", { name: $("#n3Name").value }); load(true); setup3dsDialog(r.id, $("#n3Name").value, r.moduleReady); }
    catch (e) { toast(e.message); $("#n3Go").disabled = false; }
  };
}
const N3_STEPS = ["Luma", "Download", "SD card", "Unzip", "Card back", "Luma setting", "Wi-Fi", "Check"];
function setup3dsDialog(id, name, moduleReady) {
  const kbd = k => `<span class="kbd">${k}</span>`;
  const notReady = moduleReady ? "" : `<div class="note bad">The 3DS module for connecting from away isn't ready yet. The download is still safe to set up, but the 3DS can't check in until the module is added: your Retro Cloud admin will let you know.</div>`;
  const trouble = `<details class="fold"><summary>Something not right?</summary><ul class="small" style="margin:8px 0 0;padding-left:18px">
      <li><b>The 3DS won't start, or the Rosalina menu is missing:</b> hold SELECT while turning it on, untick <i>Enable loading external FIRMs and modules</i>, press START. The 3DS is back to how it was.</li>
      <li><b>Rosalina says "Hub not reachable":</b> check the Wi-Fi. It keeps trying every minute.</li>
      <li><b>This stays on "Waiting":</b> the zip probably went into a folder of its own; <span class="mono">luma</span> and <span class="mono">retrocloud</span> must sit at the top of the card.</li>
      <li><b>Lost the SD card or gave the 3DS away:</b> remove it from your devices; its key stops working at once.</li></ul></details>`;
  const page = (j, h, t, more) => `${notReady}<h3 style="font-size:17px">${h}</h3><p style="margin:0">${t}</p>${more || ""}<div class="ticks" id="n3Live"></div>${j >= 5 ? trouble : ""}`;
  const text = [
    ["Check the Luma3DS version", `Turn the 3DS off. Hold ${kbd("SELECT")} and turn it on. The Luma3DS settings page opens; the top line must say <b>v13.5</b>. Press ${kbd("START")} to carry on.
      Something else? Get <a href="https://github.com/LumaTeam/Luma3DS/releases/tag/v13.5" target="_blank" rel="noopener">Luma3DS 13.5</a>, and when you unzip also copy its <span class="mono">boot.firm</span> onto the SD card, replacing the old one.`],
    ["Download this 3DS's files", `A small zip made for this 3DS only: the Retro Cloud module, where to check in, and this 3DS's own key. Don't share it.
      Downloading it again makes a new key, and the old download stops working.`,
      `<a class="btn soft" style="align-self:flex-start" href="/api/3ds/zip?id=${encodeURIComponent(id)}" download>${ic(I.down, 15)}Download the 3DS files</a>`],
    ["Take out the SD card", `Turn the 3DS <b>off</b> first. <b>New 3DS and New 3DS XL:</b> the microSD card is under the back cover; undo its two small screws (they stay in the cover), lift the cover off and slide the card out. <b>Original 3DS, 3DS XL and 2DS:</b> the SD card is in the slot on the side; push it in to pop it out. Put it in your PC.`],
    ["Unzip onto the top level of the SD card", `Open the SD card on your PC, where you can see the <span class="mono">Nintendo 3DS</span> and <span class="mono">luma</span> folders, and extract the zip right there, not into a new folder. If Windows asks, choose <b>Replace</b>. Afterwards the card has <span class="mono">luma\\sysmodules\\rosalina.cxi</span> and a <span class="mono">retrocloud</span> folder next to <span class="mono">Nintendo 3DS</span>.`],
    ["Put the card back", `Eject it in Windows first (right-click the drive, <b>Eject</b>), then put it back and refit the cover.`],
    ["Turn on one Luma setting", `Hold ${kbd("SELECT")} and turn the 3DS on. Move down to <b>Enable loading external FIRMs and modules</b> and press ${kbd("A")} so it shows <span class="mono">(x)</span>. Press ${kbd("START")} to save and start the 3DS. Only needed once.`],
    ["Connect to Wi-Fi and leave it on the HOME Menu", `If it isn't online: <b>System Settings → Internet Settings → Connection Settings</b>. Leave it awake for a minute: it checks in about once a minute, and straight away when it wakes.`],
    ["Check it's connected", `Press ${kbd("L")} + ${kbd("Down")} + ${kbd("SELECT")} for the Rosalina menu and pick <b>Retro Cloud</b>: it says <b>Connected</b>. This list ticks itself off.`],
  ];
  const steps = N3_STEPS.map((n, j) => ({ n, body: page(j, ...text[j]) }));
  const tick = () => {
    const d = (S.devices || []).find(x => x.id === id), seen = d && d.lastSeen;
    const row = (ok, t) => `<span class="${ok ? "ok" : ""}">${ok ? "✓" : "…"} ${t}</span>`;
    $("#n3Live") && ($("#n3Live").innerHTML = row(true, `${esc(name)} added to your devices`)
      + row(!!seen, seen ? "Checked in · " + esc(ago(d.lastSeen)) : `Waiting for ${esc(name)} to check in`)
      + row(!!seen, "Key accepted, encrypted connection working")
      + row(!!(seen && S.games.some(g => g.deviceStatus && g.deviceStatus[id] && g.deviceStatus[id] !== "none")), "Its games and saves show on your dashboard"));
  };
  pages("Add a 3DS", steps, 0, { pre: N3_NAME, after: tick });
  clearInterval(watch3ds);
  watch3ds = setInterval(async () => { if (!$("#n3Live") || !$("#dlg").open) return clearInterval(watch3ds); await load(); tick(); }, 10000);
}
window.add3dsDialog = add3dsDialog;


/* ---------- Friends: what everyone else is playing (game names and times only, never their saves) ---------- */
async function renderFriends() {
  let F;
  try { const r = await fetch("/api/friends"), j = await r.json(); if (signedOut(r, j)) return; F = j; }
  catch (e) { $("#friendsView").innerHTML = `<div class="banner bad">Can't load your friends: ${esc(e.message)}</div>`; return; }
  const plat = x => ({ color: x.color || "#7d55c7", short: x.short });
  const game = x => `<div class="mini">${gcover(x.name, plat(x), x.art, x.cover)}<b title="${esc(x.name)}">${esc(x.name)}</b><small>${esc(ago(x.when))}${x.device ? " · " + esc(x.device) : ""}</small></div>`;
  const card = f => {
    const live = f.playingNow || f.online.length || (f.ra && f.ra.playingNow);
    const ra = f.ra || {};   // RetroAchievements' own status line ("Route 110, Swampert Lv 32") while they're playing
    const status = ra.playingNow && ra.presence ? `● <b>${esc(ra.presence)}</b>` : f.playingNow ? `● Playing <b>${esc(f.playingNow)}</b>` : f.online.length ? `● Online on ${esc(f.online.join(", "))}`
      : f.recent.length ? "Last played " + esc(ago(f.recent[0].when)) : f.devices ? "Hasn't saved anything yet" : "Hasn't set up a device yet";
    const full = fullCount(f);
    return `<div class="person" style="--c:${esc(f.colour || "#7d55c7")}"><div class="cov"></div><div class="body">
      <div class="who">${avatar(f, "lg")}<div class="grow"><h3>${esc(f.name)}</h3><div class="small" style="color:${live ? "var(--ok-ink)" : "var(--muted)"}">${status}</div></div>${f.games ? `<span class="tag">${plural(f.games, "game")}</span>` : ""}</div>
      ${raFriendHtml(f)}
      ${f.recent.length ? `<div class="minis">${f.recent.map(game).join("")}</div>` : ""}
      ${(f.finished || []).length ? `<button class="btn sm" type="button" style="align-self:flex-start" data-finished="${esc(f.id)}">${ic(I.star, 14)}Completed games · ${f.finished.length}${full ? ` (${full} at 100%)` : ""}</button>` : ""}
    </div></div>`;
  };
  $("#friendsView").innerHTML = `<div class="vhead"><div><h1>Friends</h1><p>Everyone else with a Retro Cloud account, and what they've played lately. They see the same about you: game names, when you last saved and your RetroAchievements (unless you hide them in Your account), never your saves.</p></div></div>
    ${F.friends.length ? `<div class="people friends">${F.friends.map(card).join("")}</div>` : `<div class="card pad muted" style="text-align:center">No one else has an account yet.</div>`}
    <section class="block" id="raFeed" style="margin-top:28px"></section>`;   // the feed under the people
  document.querySelectorAll("[data-finished]").forEach(b => b.onclick = () => finishedDialog(F.friends.find(f => f.id === b.dataset.finished)));
  FR = F.friends;
  raWire($("#friendsView"));
  raLoadFeed();
}
const fullCount = f => (f.finished || []).filter(x => x.mark === "full").length;
function finishedDialog(f) {
  if (!f) return;
  const full = fullCount(f), done = f.finished.length - full;
  const item = x => `<div class="tile" style="cursor:default"><div class="case">${caseArt(x.name, { color: x.color || "#7d55c7", short: x.short }, x.art, x.cover)}
      <span class="st" style="--sc:${x.mark === "full" ? "var(--accent-2)" : "var(--ok-ink)"}">${x.mark === "full" ? "★ 100%" : "✓ Done"}</span></div>
      <div class="info"><span class="t" title="${esc(x.name)}">${esc(x.name)}</span><span class="s">${x.saves.map(v => `${v.mark === "full" ? "★" : "✓"} ${esc(v.name)}`).join("<br>")}</span></div></div>`;
  openDlg(`${f.name}'s completed games`, `<div class="tiles" style="margin:0">${f.finished.map(item).join("")}</div>
    <p class="small muted" style="margin:0">${[full && `${full} at 100%`, done && `${done} completed`].filter(Boolean).join(" · ")}. Games ${esc(f.name)} has marked finished, and on which of their saves. Game names only: their saves stay theirs.</p>
    <div class="dlgfoot"><button class="btn" type="button" data-close>Close</button></div>`, true);
}

/* The installed app (see app.css): its tabs along the bottom or down the side, a title, a More sheet, Android's Back
   button closing windows, and a controller. Nothing here runs in a browser: it stops at once without html.app. */
(() => {
  "use strict";
  const root = document.documentElement;
  if (!root.classList.contains("app")) return;

  const NAMES = { device: "This device", saves: "Saves", roms: "ROMs", favs: "Your lists", emus: "Emulators", friends: "Friends", users: "Users", ach: "Achievements" };
  const svg = p => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${p}</svg>`;
  const ICONS = {
    device: svg('<rect x="6" y="2.5" width="12" height="19" rx="2.5"/><path d="M10.5 18h3"/><path d="M9.5 7.5h5v5h-5z"/>'),
    saves: svg('<path d="M5 3h11l3 3v15H5z"/><rect x="8" y="9" width="8" height="6" rx="1"/>'),
    roms: svg('<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>'),
    emus: svg('<path d="M6 8h12a4 4 0 0 1 4 4v1.5a3.5 3.5 0 0 1-6.3 2.1L14.5 14h-5l-1.2 1.6A3.5 3.5 0 0 1 2 13.5V12a4 4 0 0 1 4-4z"/><path d="M7 10v3.5M5.25 11.75h3.5"/>'),
    friends: svg('<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><circle cx="17" cy="9" r="2.5"/><path d="M16 14.2a5 5 0 0 1 5.5 5.8"/>'),
    users: svg('<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>'),
    ach: svg('<path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0z"/><path d="M17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/>'),
    favs: svg('<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>'),
    more: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.9"/><circle cx="12" cy="12" r="1.9"/><circle cx="19" cy="12" r="1.9"/></svg>',
    search: svg('<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>'),
    tools: svg('<path d="M3 10a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/><path d="M8.5 9V6.5A1.5 1.5 0 0 1 10 5h4a1.5 1.5 0 0 1 1.5 1.5V9"/><path d="M3 14h18"/>'),
    refresh: svg('<path d="M20 12a8 8 0 1 1-2.3-5.7"/><path d="M20 4v5h-5"/>'),
    mail: svg('<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/>'),
    account: svg('<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>'),
    bell: svg('<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20.5a2 2 0 0 0 4 0"/>'),
    pad: svg('<path d="M6 8h12a4 4 0 0 1 4 4v1.5a3.5 3.5 0 0 1-6.3 2.1L14.5 14h-5l-1.2 1.6A3.5 3.5 0 0 1 2 13.5V12a4 4 0 0 1 4-4z"/><path d="M7 10v3.5M5.25 11.75h3.5"/><path d="M16 11h.01M18 13h.01"/>')
  };
  const $ = s => document.querySelector(s);
  // the page's own tab, data and signed-in person are script-level lets, not properties of window: read them as names
  // a game's page belongs to the tab it was opened from
  const curTab = () => { try { return tab === "game" ? (GP && GP.from) || "saves" : tab; } catch (e) { return "saves"; } };
  const data = () => { try { return S; } catch (e) { return null; } };
  const me = () => { try { return ME; } catch (e) { return null; } };
  const tabsEl = $("#tabs");
  const store = (k, v) => { try { if (v === undefined) return localStorage.getItem("rc.app." + k); localStorage.setItem("rc.app." + k, v); } catch (e) { return null; } };

  /* ---------- the top bar: a title and a search button ---------- */
  const bar = $("nav.top");
  bar.insertAdjacentHTML("afterbegin", `<div id="appTitle"><svg viewBox="0 0 32 32" aria-hidden="true"><path d="M5 3h17l5 5v21H5z" fill="#9b7be0"/><rect x="8" y="11" width="16" height="13" rx="2" fill="#efeaf8"/><rect x="8" y="11" width="16" height="3" rx="1" fill="#4a3f9e"/></svg><div><h1>Saves</h1><span></span></div></div>`);
  $("#toolBtn").insertAdjacentHTML("beforebegin", `<button class="appIcon" id="appSearchBtn" type="button" aria-label="Search">${ICONS.search}</button>`);
  $("#appSearchBtn").onclick = () => openSearch(!root.classList.contains("searching"));
  // Favourites: a star beside the search (not in More), gold while it's open
  $("#appSearchBtn").insertAdjacentHTML("afterend", `<button class="appIcon" id="appFavBtn" type="button" aria-label="Your lists" title="Favourites and your lists">${ICONS.favs}</button>`);
  // (pressed again on the lists: back to where you were, kept where you'd scrolled to; see favsBack in index.html)
  $("#appFavBtn").onclick = () => { if (curTab() === "favs") { tabsEl.querySelector('button[data-tab="favs"]').click(); openSearch(false); } else go("favs"); };
  function openSearch(on) {
    root.classList.toggle("searching", on);
    if (on) setTimeout(() => $("#q").focus(), 30);
    else if (document.activeElement === $("#q")) $("#q").blur();
  }
  function subtitle() {
    const t = curTab();
    if ((t === "saves" || t === "roms") && data() && data().devices) {
      const devs = data().devices.filter(d => !d.hub), on = devs.filter(d => d.online).length;
      return `${(me() && me().name) || ""}${me() ? " · " : ""}${on} of ${devs.length} devices online`;
    }
    if (t === "friends") return "What everyone's playing";
    return "";
  }
  function title() {
    $("#appTitle h1").textContent = NAMES[curTab()] || "Retro Cloud";
    $("#appTitle span").textContent = subtitle();
  }

  /* ---------- the tabs (built from the page's own tab buttons, so they follow who's signed in) ---------- */
  document.body.insertAdjacentHTML("beforeend", `<nav id="appNav" aria-label="Tabs"></nav>
    <div id="appMore" hidden><div class="sheet" role="dialog" aria-label="More" aria-modal="true"></div></div>`);
  const nav = $("#appNav");
  function navTabs() {   // the tabs that get their own place; the rest go in More
    const have = [...tabsEl.querySelectorAll("button[data-tab]")].map(b => b.dataset.tab);
    const main = ["saves", "roms"].filter(t => have.includes(t));
    if (main.length < 3 && have.includes("emus")) main.push("emus");
    // This device is the Android app's own screen (its games, and library games to download): first, above Saves
    return { main: (root.classList.contains("android") ? ["device"] : []).concat(main), rest: have.filter(t => !main.includes(t) && t !== "favs") };   // (Favourites: the star in the bar)
  }
  function buildNav() {
    const { main, rest } = navTabs();
    nav.innerHTML = main.map(t => `<button type="button" data-apptab="${t}"><span class="pip">${ICONS[t]}</span>${NAMES[t]}</button>`).join("")
      + `<button type="button" data-apptab="more"><span class="pip">${ICONS.more}</span>More</button>`;
    nav.dataset.rest = rest.join(",");
    syncNav();
  }
  function syncNav() {
    const { rest } = navTabs();
    nav.querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.apptab === curTab()
      || (b.dataset.apptab === "more" && rest.includes(curTab()))));
    title();
    // the page has no search on these tabs, so neither does the bar
    $("#appSearchBtn").hidden = ["users", "emus", "friends"].includes(curTab());
    $("#appFavBtn").classList.toggle("on", curTab() === "favs");
    $("#appFavBtn").setAttribute("aria-current", curTab() === "favs" ? "page" : "false");
  }
  nav.addEventListener("click", e => {
    const b = e.target.closest("button[data-apptab]");
    if (!b) return;
    if (b.dataset.apptab === "more") return openMore(true);
    if (b.dataset.apptab === "device") return openDevice(b);
    go(b.dataset.apptab);
  });
  // This device is native (android/.../DeviceActivity): the dashboard hands it a key so there's no second sign-in.
  // An app too old to have it lands back here (the fallback address), with a note to update.
  async function openDevice(b) {
    if (b.classList.contains("busy")) return;
    b.classList.add("busy");
    try {
      const r = await fetch("/api/device/key", { method: "POST", headers: { "X-RetroCloud": "1", "Content-Type": "application/json" }, body: "{}" });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.key) throw new Error(j.error || "the dashboard didn't answer");
      const back = location.origin + location.pathname + "#app-update";
      location.href = "intent://device#Intent;scheme=retrocloud;package=io.retrocloud.app;S.key=" + encodeURIComponent(j.key)
        + ";S.browser_fallback_url=" + encodeURIComponent(back) + ";end";
    } catch (e) {
      toast("Couldn't open This device: " + e.message);
    } finally {
      setTimeout(() => b.classList.remove("busy"), 1500);
    }
  }
  addEventListener("hashchange", () => {
    if (location.hash !== "#app-update") return;
    history.replaceState(history.state, "", location.pathname + location.search);
    toast("This device needs the newest Retro Cloud app: get it from the Toolbox (Android app), then try again.");
  });
  function go(t) {
    const btn = tabsEl.querySelector(`button[data-tab="${t}"]`), again = tab === t;
    if (btn) btn.click();
    openSearch(false);
    if (again) window.scrollTo({ top: 0, behavior: "instant" });   // the tab you're on, tapped again: its top (another: where you left it)
  }
  new MutationObserver(buildNav).observe(tabsEl, { childList: true });
  new MutationObserver(syncNav).observe(tabsEl, { subtree: true, attributes: true, attributeFilter: ["class"] });
  setInterval(title, 2000);   // the devices' online count changes as they come and go

  /* ---------- More ---------- */
  const more = $("#appMore"), sheet = more.querySelector(".sheet");
  function moreItem(id, icon, label) { return `<button class="item" type="button" data-more="${id}">${ICONS[icon] || ""}<span>${label}</span></button>`; }
  function openMore(on) {
    if (!on) { more.hidden = true; return; }
    const { rest } = navTabs();
    // Sort and Show games as: the page's own buttons (data-sortv / data-viewv), pressed here
    const sortNow = (() => { try { return sortBy; } catch (e) { return "az"; } })(), viewNow = (() => { try { return viewMode; } catch (e) { return "grid"; } })();
    const inbox = (() => { try { return (ME && ME.inbox) || 0; } catch (e) { return 0; } })();
    sheet.innerHTML = `<b class="title">More</b>`
      + rest.map(t => moreItem("tab:" + t, t, NAMES[t] || t)).join("")
      + (rest.length ? "<hr>" : "")
      + moreItem("tools", "tools", "Toolbox")
      + ($("#mailBtn") ? moreItem("mail", "mail", "Inbox" + (inbox ? `</span><span class="tag acc">${inbox}` : "")) : "")
      + moreItem("refresh", "refresh", "Refresh now")
      + moreItem("account", "account", "Your account")
      + `<div class="group"><span>Sort</span><span class="seg"><button type="button" data-sortv="az" class="${sortNow === "az" ? "on" : ""}">A–Z</button><button type="button" data-sortv="recent" class="${sortNow === "recent" ? "on" : ""}">Recent</button></span></div>`
      + `<div class="group"><span>Show games as</span><span class="seg"><button type="button" data-viewv="grid" class="${viewNow !== "list" ? "on" : ""}">Grid</button><button type="button" data-viewv="list" class="${viewNow === "list" ? "on" : ""}">List</button></span></div>`
      + moreItem("pad", "pad", "Controller")
      + (root.classList.contains("android") ? moreItem("alerts", "bell", "Save alerts" + (localStore("alerts") === "on" ? `</span><span class="tag acc">On` : "")) : "")
      + (root.classList.contains("android") ? moreItem("raalerts", "ach", "Achievement alerts" + (raAlertsOn() ? `</span><span class="tag acc">On` : "")) : "")
      + `<button class="btn sm close" type="button" data-moreclose>Close</button>`;
    more.hidden = false;
    remember("more");
    const first = sheet.querySelector("button");
    if (root.classList.contains("pad") && first) first.focus();
  }
  more.addEventListener("click", e => {
    if (e.target === more) return closeTop();
    const it = e.target.closest("[data-more]");
    const segBtn = e.target.closest("[data-sortv], [data-viewv]");
    if (e.target.closest("[data-moreclose]")) return closeTop();
    if (segBtn) {   // the page's click handler sorts or switches the view (the click carries on up to it)
      segBtn.parentElement.querySelectorAll("button").forEach(b => b.classList.toggle("on", b === segBtn));
      return;
    }
    if (!it) return;
    const what = it.dataset.more;
    closeTop();
    if (what.startsWith("tab:")) go(what.slice(4));
    else if (what === "tools") $("#toolBtn").click();
    else if (what === "mail") $("#mailBtn").click();
    else if (what === "refresh") $("#refresh").click();
    else if (what === "account") { const m = $("#meBtn"); if (m) m.click(); }
    else if (what === "pad") padPage();
    else if (what === "alerts") alertsPage();
    else if (what === "raalerts") raAlertsPage();
  });

  /* ---------- Save alerts (the Android app): a notification when two of your saves need choosing between ---------- */
  // The app looks about every 15 minutes with its own key (handed over here, as This device's is) and Android asks once
  // whether it may show notifications. Tapping one opens the game's page, where the choice is.
  function alertsPage() {
    const on = localStore("alerts") === "on";
    openDlg("Save alerts", `<p style="margin:0 0 10px">When two of your devices save a game differently, Retro Cloud keeps both and waits for you to choose. ${on
      ? "Alerts are on: this phone gets a notification when that happens, and tapping it opens the game so you can choose."
      : "Turn alerts on and this phone gets a notification when that happens; tapping it opens the game so you can choose."}</p>
      <p class="small muted" style="margin:0">Only your own games. Android asks once whether Retro Cloud may show notifications. To turn them off, use Android's notification settings for Retro Cloud.</p>
      <div class="dlgfoot"><button class="btn" type="button" data-close>${on ? "Done" : "Not now"}</button>${on ? "" : `<button class="btn primary" type="button" data-alertson>Turn on</button>`}</div>`);
    const b = $("#dlg").querySelector("[data-alertson]");
    if (b) b.onclick = alertsOn;
  }
  async function alertsOn() {
    localStore("alertsAsked", "1");
    try {
      const r = await fetch("/api/device/key", { method: "POST", headers: { "X-RetroCloud": "1", "Content-Type": "application/json" }, body: "{}" });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.key) throw new Error(j.error || "the dashboard didn't answer");
      localStore("alerts", "on");
      if ($("#dlg").open) $("#dlg").close();
      location.href = "intent://notify#Intent;scheme=retrocloud;package=io.retrocloud.app;S.key=" + encodeURIComponent(j.key) + ";end";
      toast("Save alerts are on: a notification when two saves need choosing between.");
    } catch (e) {
      toast("Couldn't turn on save alerts: " + e.message);
    }
  }
  /* ---------- Achievement alerts (the Android app): a notification when you unlock a RetroAchievements achievement ---------- */
  // The same job as save alerts (about every 15 minutes, the app's own key). On unless switched off here, while
  // RetroAchievements is linked; off tells the app with S.achievements=off (no key needed).
  function raAlertsOn() { const v = localStore("raAlerts"); return v === "on" || (v !== "off" && localStore("alerts") === "on"); }
  function raAlertsPage() {
    const on = raAlertsOn();
    openDlg("Achievement alerts", `<p style="margin:0 0 10px">${on
      ? "Achievement alerts are on: this phone gets a notification each time you unlock a RetroAchievements achievement, with its badge and points. Tapping it opens This device."
      : "Turn achievement alerts on and this phone gets a notification each time you unlock a RetroAchievements achievement, with its badge and points. Tapping it opens This device."}</p>
      <p class="small muted" style="margin:0">Needs RetroAchievements linked (Your account). The app looks about every 15 minutes, so an alert can come a little after the unlock. Android asks once whether Retro Cloud may show notifications.</p>
      <div class="dlgfoot">${on ? `<button class="btn" type="button" data-raalertsoff>Turn off</button><button class="btn primary" type="button" data-close>Done</button>`
        : `<button class="btn" type="button" data-close>Not now</button><button class="btn primary" type="button" data-raalertson>Turn on</button>`}</div>`);
    const d = $("#dlg"), b = d.querySelector("[data-raalertson]"), o = d.querySelector("[data-raalertsoff]");
    if (b) b.onclick = () => raAlertsSet(true);
    if (o) o.onclick = () => raAlertsSet(false);
  }
  async function raAlertsSet(on) {
    try {
      let key = "";
      if (on) {
        const r = await fetch("/api/device/key", { method: "POST", headers: { "X-RetroCloud": "1", "Content-Type": "application/json" }, body: "{}" });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.key) throw new Error(j.error || "the dashboard didn't answer");
        key = ";S.key=" + encodeURIComponent(j.key);
      }
      localStore("raAlerts", on ? "on" : "off");
      if ($("#dlg").open) $("#dlg").close();
      location.href = "intent://notify#Intent;scheme=retrocloud;package=io.retrocloud.app;S.achievements=" + (on ? "on" : "off") + key + ";end";
      toast(on ? "Achievement alerts are on: a notification for each achievement you unlock." : "Achievement alerts are off.");
    } catch (e) {
      toast("Couldn't turn on achievement alerts: " + e.message);
    }
  }
  // offered once, the first time the app is opened signed in (answered either way, it's in More from then on)
  if (root.classList.contains("android") && !localStore("alertsAsked") && !location.pathname.startsWith("/login")) {
    localStore("alertsAsked", "1");
    setTimeout(() => { if (!$("#dlg").open && !root.classList.contains("duo-top")) alertsPage(); }, 2500);
  }

  /* ---------- Android's Back button closes the window or sheet that's open, instead of leaving the app ---------- */
  const dlg = $("#dlg");
  // Closing a window steps the history back, and that step lands a moment later: it's skipped (not taken as Back), so a
  // window opened in between isn't closed by it (that made a tap look like it hadn't worked) and gets its own step.
  let skipPop = 0;
  function remember(kind) { if (!(history.state && history.state.rcApp)) history.pushState({ rcApp: kind }, "", location.href); }
  function forget() { if (history.state && history.state.rcApp) { skipPop++; history.back(); } }
  new MutationObserver(() => { if (dlg.open) remember("dlg"); else if (more.hidden) forget(); }).observe(dlg, { attributes: true, attributeFilter: ["open"] });
  new MutationObserver(() => { if (more.hidden && !dlg.open) forget(); }).observe(more, { attributes: true, attributeFilter: ["hidden"] });
  addEventListener("popstate", () => {
    if (skipPop) {
      skipPop--;
      if (dlg.open || !more.hidden) remember(dlg.open ? "dlg" : "more");
      return;
    }
    if (!more.hidden) more.hidden = true;
    else if (dlg.open) dlg.close();
  });
  function closeTop() {   // B, a tap outside, Back: the topmost thing that's open
    if ($("#askDlg") && $("#askDlg").open) { $("#askLater").click(); return true; }   // a sign-in request: "Later"
    if (!more.hidden) { more.hidden = true; return true; }
    if ($("#meMenu")) { const m = $("#meBtn"); if (m) m.click(); return true; }
    if (dlg.open) { dlg.close(); return true; }
    if (root.classList.contains("searching")) { openSearch(false); return true; }
    return false;
  }

  /* ---------- a controller (the Duo's own buttons, or any Bluetooth or USB pad) ---------- */
  // Standard mapping: 0 bottom, 1 right, 2 left, 3 top, 4 L, 5 R, 6 ZL, 7 ZR, 8 select (-), 9 start (+), 10 L3, 11 R3,
  // 12-15 the D-pad. Each action is on a button of the person's choosing (the Controller page in More); below, presses
  // are handled by the action's own number in the standard layout.
  const ACTIONS = [["choose", "Choose", 0], ["back", "Back", 1], ["toolbox", "Toolbox", 2],
    ["search", "Search", 3], ["tabL", "Tab to the left", 4], ["tabR", "Tab to the right", 5],
    ["chipL", "Console to the left", 6], ["chipR", "Console to the right", 7],
    ["problems", "Problems", 8], ["account", "Your account", 9]];
  const BUTTON_NAMES = ["A · bottom", "B · right", "X · left", "Y · top", "L", "R", "ZL", "ZR", "Select / −", "Start / +", "L3", "R3"];
  function padMap() {   // action -> button; the old "confirm with Right" setting becomes the same thing
    let m = null;
    try { m = JSON.parse(store("padmap") || "null"); } catch (e) { m = null; }
    if (!m) { m = Object.fromEntries(ACTIONS.map(([a, , b]) => [a, b])); if (store("swap") === "1") { m.choose = 1; m.back = 0; } }
    return m;
  }
  const OK = () => 0, BACK = () => 1;   // the actions' own numbers (padMap turns the buttons into these)
  let capture = null;   // the Controller page waiting for the button to put an action on
  function padPage() {
    const m = padMap();
    const btnName = b => BUTTON_NAMES[b] || "—";
    openDlg("Controller", `<p class="small muted" style="margin:0 0 10px">What each button does. To change one, choose Change and press the button you want for it. An action can be on one button at a time: the one it replaces swaps over.</p>
      <div class="padmap">${ACTIONS.map(([a, label]) => `<div class="pm"><span class="grow">${esc(label)}</span><b>${esc(btnName(m[a]))}</b><button class="btn sm" type="button" data-padset="${a}">Change</button></div>`).join("")}
        <div class="pm"><span class="grow">Move</span><b>D-pad · left stick</b></div>
        ${root.classList.contains("duo") ? `<div class="pm"><span class="grow">The other screen (the Duo)</span><b>L3 or R3</b></div>` : ""}</div>
      <div class="dlgfoot"><button class="btn" type="button" data-padreset>Reset to standard</button><button class="btn primary" type="button" data-close>Done</button></div>`);
    $("#dlg").querySelectorAll("[data-padset]").forEach(b => b.onclick = () => {
      capture = b.dataset.padset;
      b.closest(".pm").querySelector("b").textContent = "Press a button…";
      b.textContent = "Waiting";
    });
    const r = $("#dlg").querySelector("[data-padreset]");
    if (r) r.onclick = () => { store("padmap", JSON.stringify(Object.fromEntries(ACTIONS.map(([a, , b]) => [a, b])))); store("swap", "0"); padPage(); };
  }
  function setButton(action, b) {   // the action onto button b; whatever was on b swaps to the action's old button
    const m = padMap(), was = m[action];
    for (const [a] of ACTIONS) if (m[a] === b && a !== action) m[a] = was;
    m[action] = b;
    store("padmap", JSON.stringify(m));
    capture = null;
    padPage();
  }
  addEventListener("pointerdown", () => {   // a touch: the ring goes away
    root.classList.remove("pad");
    document.querySelectorAll(".padfocus").forEach(x => x.classList.remove("padfocus"));
  }, true);
  const held = {};   // button -> when it repeats next
  let axisDir = null, axisNext = 0, loop = 0;
  addEventListener("gamepadconnected", () => { if (!loop) loop = requestAnimationFrame(poll); });
  if (navigator.getGamepads && [...navigator.getGamepads()].some(Boolean)) loop = requestAnimationFrame(poll);
  function poll(now) {
    loop = 0;
    const pads = navigator.getGamepads ? [...navigator.getGamepads()].filter(Boolean) : [];
    if (!pads.length) return;
    // a game open over the page (remote play): the controller is the game's, never the page's (its B went "back")
    if (root.classList.contains("playing")) { for (const k in held) delete held[k]; axisDir = null; loop = requestAnimationFrame(poll); return; }
    const p = pads[0];
    p.buttons.forEach((b, i) => {
      const down = b.pressed || b.value > 0.6;
      if (!down) { delete held[i]; return; }
      if (held[i] === undefined) { held[i] = now + 380; press(i); }
      else if ([12, 13, 14, 15].includes(i) && now >= held[i]) { held[i] = now + 95; press(i); }   // a held D-pad keeps moving
    });
    const x = p.axes[0] || 0, y = p.axes[1] || 0;   // the left stick moves like the D-pad
    const dir = Math.abs(x) > 0.55 || Math.abs(y) > 0.55 ? (Math.abs(x) > Math.abs(y) ? (x > 0 ? 15 : 14) : (y > 0 ? 13 : 12)) : null;
    if (dir !== axisDir) { axisDir = dir; if (dir !== null) { press(dir); axisNext = now + 380; } }
    else if (dir !== null && now >= axisNext) { press(dir); axisNext = now + 95; }
    loop = requestAnimationFrame(poll);
  }
  function press(i) {
    if (capture && i <= 11) return setButton(capture, i);   // the Controller page: this button for that action
    if (!root.classList.contains("pad")) root.classList.add("pad");
    if (i <= 11) {   // the button to the action on it (the D-pad and L3 / R3's screen swap aren't changed)
      const m = padMap(), act = ACTIONS.find(([a]) => m[a] === i);
      if (!act) return;
      i = act[2];
    }
    const dirs = { 12: "up", 13: "down", 14: "left", 15: "right" };
    if (dirs[i]) return move(dirs[i]);
    if (i === OK()) return activate();
    if (i === BACK()) {
      if ($("#fabMenu") && $("#fabMenu").classList.contains("open") && window.romFab) return romFab(false);   // the round button's column
      if (closeTop()) return;
      const gb = document.querySelector("#gameView:not([hidden]) [data-back]");   // a game's page: back to its list
      if (gb) return gb.click();
      if (curTab() !== "saves") go("saves");
      return;
    }
    if (i === 2) return $("#toolBtn").click();
    if (i === 3) return openSearch(true);
    if (i === 4 || i === 5) return stepTab(i === 4 ? -1 : 1);
    if (i === 6 || i === 7) return stepChip(i === 6 ? -1 : 1);
    if (i === 9) { const m = $("#meBtn"); if (m) m.click(); return; }
    if (i === 8) { const pb = $("#probBtn"); if (pb && !pb.hidden) pb.click(); }
  }
  function stepTab(d) {
    // every tab, those in More too (Achievements, Friends...), in the page's own order
    const order = [...tabsEl.querySelectorAll("button[data-tab]")].map(b => b.dataset.tab);
    const at = order.indexOf(curTab());
    go(order[(at + d + order.length) % order.length]);
  }
  function stepChip(d) {   // ZL / ZR: the console filter
    const bar2 = curTab() === "roms" ? $("#romPlatbar") : $("#platbar");
    const chips = bar2 ? [...bar2.querySelectorAll("button")] : [];
    if (!chips.length) return;
    const at = Math.max(0, chips.findIndex(c => c.classList.contains("on")));
    const next = chips[(at + d + chips.length) % chips.length];
    next.click();
    next.scrollIntoView({ block: "nearest", inline: "center" });
  }
  function scope() {   // what the D-pad moves between: the open window, the More sheet, or the page
    if ($("#askDlg") && $("#askDlg").open) return $("#askDlg");   // a sign-in request shows over everything else
    if (!more.hidden) return sheet;
    if (dlg.open) return dlg;
    if ($("#fabMenu") && $("#fabMenu").classList.contains("open")) return $("#fabMenu");   // the round button's column
    return document;
  }
  function candidates() {
    const sel = 'button:not([disabled]), a[href], input:not([type="hidden"]), select, textarea, summary, [tabindex]:not([tabindex="-1"]), [data-game][role="button"]';
    return [...scope().querySelectorAll(sel)].filter(el => {
      if (el.closest("[hidden], [inert]")) return false;
      if (scope() === document && (el.closest("dialog") || el.closest("#appMore"))) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden";
    });
  }
  function center(r) { return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; }
  function move(dir) {
    const els = candidates();
    if (!els.length) return;
    const cur = els.includes(document.activeElement) ? document.activeElement : null;
    if (!cur) return focusEl(els.find(e => e.closest("#savesView .savegrid, #romsView .tiles, #gameView .gtabs, .sheet, .dlg .in")) || els[0]);
    const a = center(cur.getBoundingClientRect());
    let best = null, bestScore = Infinity;
    for (const el of els) {
      if (el === cur) continue;
      const b = center(el.getBoundingClientRect());
      const dx = b.x - a.x, dy = b.y - a.y;
      const along = dir === "up" ? -dy : dir === "down" ? dy : dir === "left" ? -dx : dx;
      const across = dir === "up" || dir === "down" ? Math.abs(dx) : Math.abs(dy);
      if (along <= 4) continue;
      const score = along + across * 2.2;
      if (score < bestScore) { bestScore = score; best = el; }
    }
    if (best) focusEl(best);
    else if (window.rcDuoEdge) window.rcDuoEdge(dir);   // a dual-screen console: past the edge, onto the other screen (duo.js)
  }
  function focusEl(el) {
    // the ring is drawn by its own class: Chrome doesn't always show its focus style after a touch
    document.querySelectorAll(".padfocus").forEach(x => x.classList.remove("padfocus"));
    el.classList.add("padfocus");
    el.focus({ preventScroll: true });
    el.scrollIntoView({ block: "nearest", inline: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }
  function activate() {
    const el = document.activeElement;
    if (!el || el === document.body || !candidates().includes(el)) return move("down");
    if (el.tagName === "INPUT" || el.tagName === "TEXTAREA") return el.focus();
    el.click();
  }

  window.rcAppPress = press;   // a controller button pressed by number (the standard mapping above): for trying it without one
  buildNav();
  title();
})();

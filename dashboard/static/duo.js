/* The Retro Cloud app on a dual-screen console (the Retroid Pocket Duo): the dashboard runs on both screens, each in
   the app's own web view (DuoActivity, DuoBottomActivity), with ?duo=top or ?duo=bottom. The bottom screen is the
   ordinary app you touch and steer; this file tells the top screen what's picked there (rcDuo, the app's relay), and
   on the top screen draws it: a game large, its page, or both sides of a save to choose between.
   While the bottom screen is busy (an emulator on it) or switched off, the app says "solo" and the top screen is the
   ordinary one-screen app. Nothing here runs anywhere else: no ?duo, or no rcDuo (any browser), and it stops at once. */
(() => {
  const root = document.documentElement;
  const side = root.classList.contains("duo-top") ? "top" : root.classList.contains("duo-bottom") ? "bottom" : null;
  if (!side || !window.rcDuo) return;
  const send = m => { try { rcDuo.postMessage(JSON.stringify(m)); } catch (e) { /* the app is closing */ } };
  // The controller is on one screen at a time (L3 / R3 swap; the D-pad past the edge crosses: up off the bottom screen,
  // down off the top one). The screen it comes to shows the focus ring, the other lets go of it.
  window.rcDuoEdge = dir => { if (dir === (side === "bottom" ? "up" : "down")) rcDuo.postMessage(JSON.stringify({ t: "swap" })); };
  function padHere(on) {
    root.classList.toggle("duo-pad", on);
    if (!on) {
      document.querySelectorAll(".padfocus").forEach(x => x.classList.remove("padfocus"));
      if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
      return;
    }
    root.classList.add("pad");
    if (window.rcAppPress) rcAppPress(13);   // the first thing to press, ringed
  }

  if (side === "bottom") {
    // What's picked: the game page you're on, a save to choose, the tile or card the controller (or a finger) is on,
    // else just the tab. Sent when it changes, once the
    // cursor has stopped for a moment, so moving across a row doesn't redraw the top screen at every step.
    let last = "", timer = 0;
    const pick = () => {
      const dlg = $("#dlg");
      if (dlg && dlg.open) {
        const on = dlg.querySelector("#vc .vcard.on");
        if (on) {
          const g = (S && S.games || []).find(x => (x.conflict || []).some(c => c.versions.some(v => v.vid === on.dataset.vid)));
          if (g) return { t: "choose", key: g.key, vid: on.dataset.vid };
        }
      }
      if (tab === "game" && GP) return { t: "page", key: GP.key || null, gid: GP.gid || null };
      const el = document.activeElement && document.activeElement.closest && document.activeElement.closest("[data-grp],[data-game]");
      if (el && el.dataset.grp) return { t: "game", gid: el.dataset.grp };
      if (el && el.dataset.game) return { t: "game", key: el.dataset.game };
      return { t: "home", tab };
    };
    const look = () => {
      const m = JSON.stringify(pick());
      if (m === last) return;
      clearTimeout(timer);
      timer = setTimeout(() => { last = m; rcDuo.postMessage(m); }, 150);
    };
    rcDuo.onmessage = e => {
      let m;
      try { m = JSON.parse(e.data); } catch (er) { return; }
      if (m.t === "focus") return padHere(!!m.on);
      if (m.t === "open") openGame({ key: m.key || undefined, gid: m.gid || undefined, from: tab === "game" ? undefined : tab });   // Open on the top screen
    };
    rcDuo.postMessage("hello");
    setInterval(look, 250);
    addEventListener("focusin", look);
    addEventListener("click", () => setTimeout(look, 0));
    return;
  }

  // ---------------------------------------------------------------- the top screen
  document.body.insertAdjacentHTML("beforeend", `<div id="duoTop" aria-live="polite"></div>`);
  const box = $("#duoTop");
  const view = v => root.dataset.duoView = v;
  view("hero");

  const sysOf = id => (L && L.systems.find(s => s.id === id)) || { short: (id || "").toUpperCase(), name: id, color: "#7d55c7" };
  const sizeOf = gid => L ? Math.max(0, ...L.items.filter(i => i.gid === gid && (i.part || "game") === "game").map(i => i.size || 0)) : 0;
  const saveFor = (gkey, gid) => (S && S.games || []).find(x => (x.romKey || String(x.key).split("@")[0]) === gkey
    || (gid && L && L.groups[gid] && L.groups[gid].tid && x.gameData && x.gameData.tid === L.groups[gid].tid.toUpperCase()));
  const devs = ids => ids.map(id => (L && L.devices.find(d => d.id === id)) || (S && S.devices || []).find(d => d.id === id)).filter(Boolean);
  const chip = d => `<span class="dt-dev">${dart(d.type, 22)}${esc(d.name)}${d.online === false ? ` <small>off</small>` : ""}</span>`;
  const art = (name, p, artInfo, cover) => cover && cover.l
    ? `<img class="dt-cover" src="${esc(cover.l)}" alt="">` : `<div class="dt-cart">${gcover(name, p, artInfo, cover)}</div>`;
  const frame = (bg, inner) => `<div class="dt">${bg ? `<div class="dt-bg" style="background-image:url('${esc(bg)}')"></div>` : `<div class="dt-bg plain"></div>`}
    <div class="dt-in">${inner}</div></div>`;

  function game(m) {
    if (!L && m.gid) { loadLib(); return setTimeout(() => game(m), 400); }
    const g = m.gid && L ? L.groups[m.gid] : null;
    const sg = m.key ? (S && S.games || []).find(x => x.key === m.key) : g ? saveFor(g.key, m.gid) : null;
    if (!g && !sg) return home();
    const name = g ? g.name : sg.name;
    const p = g ? sysOf(g.system) : plat(sg.platform);
    const cover = (g && g.cover) || (sg && sg.cover) || null;
    const on = g ? devs(g.on || []) : devs(Object.entries((sg && sg.deviceStatus) || {}).filter(([, st]) => st !== "none").map(([id]) => id));
    const size = g ? sizeOf(m.gid) : 0;
    const conf = sg && (sg.conflict || []).length;
    const gid = m.gid || (sg && romGroupFor(sg.key));
    const acts = `<div class="dt-acts"><button class="btn primary" type="button" data-duoopen='${esc(JSON.stringify({ key: sg ? sg.key : null, gid: gid || null }))}'>Open</button>
      ${gid && m.from !== "device" ? `<button class="btn" type="button" data-sendgame="${esc(gid)}">Send to a device</button>` : ""}</div>`;
    const saved = conf ? `<b class="dt-warn">Two different saves: choose one</b>` : sg && sg.latest
      ? `${esc(sg.latest.by ? dev(sg.latest.by).name : "a device")} · ${esc(when(sg.latest.modified || sg.latest.time))}` : "No save yet";
    view("hero");
    box.innerHTML = frame(cover && cover.b, `${art(name, p, g ? g.art : sg.art, cover)}
      <div class="dt-text"><span class="dt-eyebrow">${esc(p.short || p.name || "")}${size ? " · " + mb(size) : ""}</span>
        <h1>${esc(name)}</h1>
        <div class="dt-devs">${m.from === "device" && m.here ? `<span class="dt-dev">${dart("duo", 22)}This device</span>` : ""}${on.map(chip).join("")}
          ${!on.length && !(m.from === "device" && m.here) ? `<span class="dt-dev none">Not on a device</span>` : ""}</div>
        <dl>${m.from === "device" ? `<dt>This device</dt><dd>${m.here ? "Installed" : `Not installed${size ? ": " + mb(size) + " to download" : ""}`}</dd>` : ""}
          <dt>Last saved</dt><dd>${saved}</dd>${g && g.files > 1 ? `<dt>On the hub</dt><dd>${g.files} files</dd>` : ""}</dl>${m.from === "device" ? "" : acts}</div>`);
  }

  // This device (the app's own screen) on the bottom screen: up here, the device itself: what's on it, the consoles
  // set up, the space left, what's downloading. Picking a game below shows that game instead.
  function device(m) {
    view("hero");
    const cs = m.consoles || [];
    const stat = (n, what) => `<div class="dt-stat"><b>${esc(String(n))}</b><span>${esc(what)}</span></div>`;
    box.innerHTML = frame(null, `<div class="dt-devart">${dart("duo", 150)}</div>
      <div class="dt-text"><span class="dt-eyebrow">This device</span><h1>${esc(m.name || "This device")}</h1>
        <div class="dt-stats">${stat(m.games || 0, m.games === 1 ? "game installed" : "games installed")}${stat(cs.length, cs.length === 1 ? "console set up" : "consoles set up")}
          ${m.free ? stat(m.free, "free") : ""}${m.downloading ? stat(m.downloading, "downloading") : ""}</div>
        ${cs.length ? `<div class="dt-cons">${cs.map(c => `<span class="dt-con${c.id === m.on ? " on" : ""}"><i style="background:${esc(c.color)}"></i>${esc(c.short)}<small>${c.here}</small></span>`).join("")}</div>` : ""}
        <span class="dt-note">${!m.loaded ? "Looking for games…" : m.installed ? "Showing the games installed here" : "Showing everything Retro Cloud has: pick a game below to download it"}</span></div>`);
  }

  // A game's page is open below (its tabs and what you can do with it); up here, never the same page twice: the game
  // large, where it is, and its save's history, newest first (read-only: putting one back is a button below).
  const VER_WHAT = v => v.src === "live" ? "The save every device has" : v.src === "backup" ? "Kept by a bridge before it changed" : "Syncthing's copy";
  async function page(m) {
    game(m);
    const sg = m.key ? (S && S.games || []).find(x => x.key === m.key) : m.gid && L && L.groups[m.gid] ? saveFor(L.groups[m.gid].key, m.gid) : null;
    const text = box.querySelector(".dt-text");
    if (!text || !sg) return;
    const want = sg.key;
    page.want = want;
    let r;
    try { r = await (await fetch("/api/save/versions?game=" + encodeURIComponent(sg.key))).json(); } catch (e) { return; }
    if (page.want !== want || !r || r.error) return;
    // the current save once (a save of several files has a "live" row per file), then the older copies
    const live = r.versions.filter(v => v.src === "live").sort((x, y) => String(y.when).localeCompare(String(x.when)))[0];
    const vs = (live ? [live] : []).concat(r.versions.filter(v => v.src !== "live")).slice(0, 5), older = r.versions.filter(v => v.src !== "live").length + (r.more || 0);
    text.insertAdjacentHTML("beforeend", `<div class="dt-hist"><b>Save history</b>${vs.map(v => `<div class="dt-ver${v.src === "live" ? " now" : ""}">
      <i></i><span>${esc(VER_WHAT(v))}</span><span class="dt-when">${esc(when(v.when))}</span></div>`).join("")}
      ${older ? `<span class="dt-note">${older} older cop${older === 1 ? "y" : "ies"} kept on the hub</span>` : ""}</div>`);
  }

  function choose(m) {
    const g = (S && S.games || []).find(x => x.key === m.key);
    const c = g && (g.conflict || [])[0];
    if (!c) return home();
    const p = plat(g.platform);
    view("hero");
    box.innerHTML = frame(g.cover && g.cover.b, `<div class="dt-choose"><div class="dt-chead">${art(g.name, p, g.art, g.cover)}
        <div><span class="dt-eyebrow">Two different saves</span><h1>${esc(g.name)}</h1><span class="dt-note">Nothing is overwritten until you choose</span></div></div>
      <div class="dt-vs">${c.versions.map(v => `<div class="dt-v ${v.vid === m.vid ? "on" : ""}">
        <div class="dt-vh">${v.device ? dart(dev(v.device).type, 30) : ""}<b>${esc(verDevice(v))}</b>${v.vid === m.vid ? `<span class="dt-keep">Keep this one</span>` : ""}</div>
        <dl><dt>Saved</dt><dd>${esc(when(v.modified))}</dd><dt>Size</dt><dd>${kb(v.size)}</dd>
        ${v.details ? `<dt>In the game</dt><dd>${esc(detailsTxt(v.details))}</dd>` : v.progress != null ? `<dt>Progress</dt><dd>Save #${esc(v.progress)}</dd>` : ""}</dl></div>`).join("")}</div></div>`);
  }

  // Nothing picked: the game you played last, in the same layout as a picked one (cover, what and where), and your
  // devices as one row of chips along the bottom.
  function home() {
    view("hero");
    const played = (S && S.games || []).filter(g => isGame(g) && !g.contents && !g.gameData && g.latest && g.latest.modified)
      .sort((a, b) => b.latest.modified.localeCompare(a.latest.modified));
    const g = played.find(x => x.cover) || played[0];
    const devRow = (S && S.devices || []).filter(d => !d.hub).map(chip).join("");
    if (!g) {
      box.innerHTML = frame(null, `<div class="dt-text"><span class="dt-eyebrow">Retro Cloud</span><h1>Pick a game below to see it here</h1></div>`);
    } else {
      const p = plat(g.platform);
      box.innerHTML = frame(g.cover && g.cover.b, `${art(g.name, p, g.art, g.cover)}
        <div class="dt-text"><span class="dt-eyebrow">Continue playing · ${esc(p.name || p.short || "")}</span><h1>${esc(g.name)}</h1>
          <dl><dt>Last saved</dt><dd>${esc(when(g.latest.modified))}${g.latest.by ? " on " + esc(dev(g.latest.by).name) : ""}</dd>
          ${(g.conflict || []).length ? `<dt>Saves</dt><dd class="dt-warn">Two different saves: choose one</dd>` : ""}</dl>
          <div class="dt-acts"><button class="btn primary" type="button" data-duoopen='${esc(JSON.stringify({ key: g.key, gid: romGroupFor(g.key) || null }))}'>Open</button>
          ${romGroupFor(g.key) ? `<button class="btn" type="button" data-sendgame="${esc(romGroupFor(g.key))}">Send to a device</button>` : ""}</div></div>`);
    }
    if (devRow) box.querySelector(".dt").insertAdjacentHTML("beforeend", `<div class="dt-devstrip">${devRow}</div>`);
  }

  const DRAW = { game, page, choose, home, device };
  let pending = null;
  rcDuo.onmessage = e => {
    let m;
    try { m = JSON.parse(e.data); } catch (er) { return; }
    if (m.t === "solo") { root.classList.toggle("duo-solo", !!m.on); if (!m.on) draw(); return; }   // two screens again: what it was showing
    if (m.t === "focus") return padHere(!!m.on);
    pending = m;
    draw();
  };
  function draw() {
    if (!pending) return;
    if (!S) return setTimeout(draw, 300);   // the page's first look at the hub is still on its way
    const m = pending;
    (DRAW[m.t] || home)(m);
  }
  // Open on the top screen: the game's page opens on the bottom one, and the controller goes with it
  document.addEventListener("click", e => {
    const b = e.target.closest("[data-duoopen]");
    if (!b) return;
    let o = {};
    try { o = JSON.parse(b.dataset.duoopen); } catch (er) { return; }
    send(Object.assign({ t: "open" }, o));
    if (root.classList.contains("duo-pad")) rcDuo.postMessage(JSON.stringify({ t: "swap" }));
  });
  rcDuo.postMessage("hello");
  setTimeout(() => { if (!pending) { pending = { t: "home" }; draw(); } }, 600);
})();

/* RetroAchievements on the dashboard (the hub side is dashboard/retroach.py). Everything here reads what the hub
   has stored, never RetroAchievements itself; badge and icon images load straight from RetroAchievements' image server.
   Pieces: the points under your name and in your menu, the Achievements tab (yours, a friend's, Compare), a trophy line
   under every game on Saves and ROMs, the Achievements tab on a game's page (with Fix the match), which copies
   RetroAchievements accepts on the Copies tab, friends' cards, the RetroAchievements card in Your account, the Users
   page line and the pop-up when you unlock something. Not signed in to RetroAchievements: every achievement is grey.
   Also: each device's emulator sign-in (its card and settings: your PC is signed in from here, any other PC with
   a one-time code), the missable warning, supported ROM versions, leaderboards, the awards shelf and the weekly recap. */
let RT = null;                                     // /api/ra/tiles: per library game and save, what its trophy line says
let RES = {};                                      // /api/ra/emustatus: per device, how many of its emulators are signed in
let raSort = localStore("raSort") || "ra";          // the game tab's order: "ra" (RetroAchievements'), "un", "rare", "pts"
const raQ = () => (($("#q") && $("#q").value) || "").trim().toLowerCase();   // the top bar's search, on the Achievements tab
const RV = { mode: "mine", person: null, other: null, game: null, open: null, filter: "all", con: "", data: null, gfilter: "all" };
const RA_TROPHY = '<path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0z"/><path d="M17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/>';
const RA_CHECK = '<path d="m5 12 5 5 9-10"/>';
const RA_FLAG = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 21V4M5 4h11l-2 4 2 4H5"/></svg>';
const RA_TYPE = { missable: ["warn", "Missable", "You can lock yourself out of this one: get it before moving on"], progression: ["", "Progression", "Part of the story: you get it by playing through"], win_condition: ["", "Finish", "For finishing the game"] };
const raTypeTag = a => RA_TYPE[a.type] ? `<span class="tag ra-type ${RA_TYPE[a.type][0]}" title="${esc(RA_TYPE[a.type][2])}">${RA_TYPE[a.type][1]}</span>` : "";
const raRare = a => a.rarity == null ? "" : `<small class="ra-rare">${a.rarity < 10 ? a.rarity.toFixed(1) : Math.round(a.rarity)}% of players${a.rarity < 5 ? " · rare" : ""}</small>`;
const raMe = () => (S && S.me && S.me.ra) || (typeof ME !== "undefined" && ME && ME.ra) || { linked: false };
const raN = n => Number(n || 0).toLocaleString();
// someone's points: hardcore and softcore together (RetroAchievements' own "points" count hardcore only, so someone who
// plays softcore would show 0), with the split for a tooltip
const raPts = m => (Number(m && m.points) || 0) + (Number(m && m.softcore) || 0);
const raSplit = m => `${raN(m && m.points)} hardcore, ${raN(m && m.softcore)} softcore`;
const raWhen = t => t ? when(new Date(t * 1000).toISOString()) : "";
const raAgo = t => t ? ago(new Date(t * 1000).toISOString()) : "not yet";
const raT = (w = 14) => `<svg class="ra-ic" viewBox="0 0 24 24" width="${w}" height="${w}" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${RA_TROPHY}</svg>`;
// an achievement's badge: its own icon, grey (RetroAchievements' own _lock copy) unless unlocked; a fixed size so nothing moves
const raBadge = (a, lit, px = 56) => `<img class="ra-b" src="${esc(lit ? a.badge : a.badgeLocked)}" width="${px}" height="${px}" style="width:${px}px;height:${px}px" alt="" loading="lazy" decoding="async" onerror="this.replaceWith(Object.assign(document.createElement('span'),{className:'ra-b ra-nob',style:'width:${px}px;height:${px}px',textContent:'${Number(a.points) || ""}'}))">`;
const raIcon = (src, px = 48) => src ? `<img class="ra-gi" src="${esc(src)}" width="${px}" height="${px}" style="width:${px}px;height:${px}px" alt="" loading="lazy" decoding="async">` : `<span class="ra-gi" style="width:${px}px;height:${px}px"></span>`;
const raBar = (got, total, gold, col) => `<span class="ra-bar${gold ? " gold" : ""}"><i style="width:${total ? Math.round(100 * got / total) : 0}%;${col ? "background:" + esc(col) : ""}"></i></span>`;

/* ---------- the stored trophy lines (one request, then every list draws from it) ---------- */
async function raLoadTiles() {
  try {
    const r = await fetch("/api/ra/tiles"), j = await r.json();
    if (!r.ok || j.error) return;
    raLoadEmus();
    const first = !RT;
    RT = j;
    if (first && typeof tab !== "undefined") { if (tab === "saves") renderSaves(); else if (tab === "roms" && L) renderLib(); }   // its filter chips too
    raDecorate();
    // the game page's header line and tabs: redrawn only where they changed (forcing it rebuilt the whole page)
    if (typeof tab !== "undefined" && tab === "game" && GP && !raLoadTiles.drawn) { raLoadTiles.drawn = true; renderGamePage(); }
  } catch (e) { /* the next look */ }
}
function raInfo(kind, id) { return RT ? (kind === "save" ? RT.saves : RT.groups)[id] || null : null; }
function raLine(x) {
  if (!x) return "";
  if (!x.covered) return `<span class="ra-tr off">No RetroAchievements</span>`;
  if (x.unknown) return "";   // this console's game list isn't here yet
  if (!x.total) return `<span class="ra-tr off">${raT(12)} No achievements</span>`;
  if (!RT.linked) return `<span class="ra-tr off">${raT(12)} ${x.total} achievements</span>`;
  return `<span class="ra-tr" title="RetroAchievements: ${x.got} of ${x.total} unlocked${x.mastered ? ", mastered" : x.beaten ? ", beaten" : ""}">${raT(12)} ${x.got}/${x.total}${raBar(x.got, x.total, x.mastered)}${x.beaten && !x.mastered ? `<span class="ra-beat-t">Beaten</span>` : ""}</span>`;
}
function raPass() { return true; }   // (the Saves and ROMs lists aren't filtered by achievements any more)
// after Saves or ROMs draws: the line under each game, a gold mark on a mastered one, each console's count
// A trophy line, mark or count put in place only when it's different from what's there: every 30 s refresh used to
// take them all out and put them back (two changes per game, thousands per page, and the lines flickered)
const raKept = new WeakMap();   // the element -> the HTML it was made from
function raPut(scope, sel, anchor, pos, html) {
  const old = scope.querySelector(sel);
  if (old && raKept.get(old) === html) return;
  if (old) old.remove();
  if (!html || !anchor) return;
  anchor.insertAdjacentHTML(pos, html);
  const el = pos === "afterend" ? anchor.nextElementSibling : anchor.lastElementChild;
  if (el) raKept.set(el, html);
}
// the trophy line's place, kept while the trophy lines are on their way: the cards no longer grow a line a second later
const RA_WAIT = `<span class="ra-tr ra-wait" aria-hidden="true"></span>`;
const raMark = x => x && x.mastered ? `<span class="ra-mast" title="Mastered">${raT(13)}</span>` : x && x.beaten ? `<span class="ra-mast beat" title="Beaten">${RA_FLAG}</span>` : "";
function raDecorate() {
  raYearBanner();
  if (!RT) return;
  document.querySelectorAll("#savesView .scard[data-game]").forEach(c => {
    const x = raInfo("save", c.dataset.game);
    raPut(c, ".ra-tr", c.querySelector(".info .s"), "afterend", x ? raLine(x) : "");
    raPut(c, ".ra-mast", c.querySelector(".cover") || c, "beforeend", raMark(x));
  });
  document.querySelectorAll("#romsView .tile[data-grp]").forEach(c => {
    const x = raInfo("gid", c.dataset.grp);
    raPut(c, ".ra-tr", c.querySelector(".info"), "beforeend", x ? raLine(x) : "");
    raPut(c, ".ra-mast", c.querySelector(".case") || c, "beforeend", raMark(x).replace('class="ra-mast', 'class="ra-mast bottom'));
  });
  document.querySelectorAll("#romsView .platsec.romsec").forEach(sec => {
    const h = sec.querySelector("h3"); if (!h) return;
    const xs = [...sec.querySelectorAll(".tile[data-grp]")].map(t => raInfo("gid", t.dataset.grp)).filter(Boolean);
    const n = xs.filter(x => x.covered && x.total).length;
    raPut(h, ".ra-htag", h, "beforeend", !xs.length ? "" : xs.every(x => !x.covered) ? `<span class="ra-htag off">Not covered by RetroAchievements</span>` : `<span class="ra-htag">${raT(12)} ${n.toLocaleString()} with achievements</span>`);
  });
}

/* ---------- the top bar and the menu ---------- */
function raMeLine() {   // under your name in the corner, instead of your role: your points (hardcore and softcore)
  const m = raMe();
  return m.linked ? `<small class="ra-me" title="RetroAchievements: ${raN(raPts(m))} points (${raSplit(m)})">${raT(11)}${raN(raPts(m))}</small>` : null;
}
function raMenuHtml() {
  const m = raMe();
  return m.linked ? `<div class="eyebrow muted" style="padding:2px 10px 6px">RetroAchievements · ${esc(m.user)}</div>
      <div class="ra-ptsrow"><div><b>${raN(m.points)}</b><span>Hardcore</span></div><div><b>${raN(m.softcore)}</b><span>Softcore</span></div></div>
      <button class="mi ra-mi" type="button" data-menu="ach" role="menuitem"><span class="ra-gold">${raT(17)}</span><span class="grow">Achievements</span><span class="tag ra-tag">${raN(m.unlocked)} unlocked</span></button>`
    : `<button class="mi" type="button" data-menu="ralink" role="menuitem"><span class="ra-gold">${raT(17)}</span>Sign in to RetroAchievements</button>`;
}
// a new unlock while the page is open: a pop-up with its badge (the points under your name go up with it)
function raToastCheck() {
  const m = raMe(), l = m.linked && m.latest;
  if (!l || !l.earned) return;
  const seen = Number(localStore("raLast") || 0);
  localStore("raLast", String(Math.max(seen, l.earned)));
  if (!seen || l.earned <= seen) return;
  document.querySelectorAll(".ra-toast").forEach(x => x.remove());
  const t = document.createElement("div"); t.className = "ra-toast"; t.setAttribute("role", "status");
  t.innerHTML = `${raBadge(l, true, 52)}<div><b>${esc(l.title)}</b><small>Unlocked in ${esc(l.game)} · ${esc(raAgo(l.earned))}</small></div><span class="p">+${l.points}</span>`;
  t.onclick = () => { t.remove(); raOpen({ mode: "mine" }); };
  document.body.appendChild(t); setTimeout(() => t.remove(), 9000);
}

/* ---------- the Achievements tab: yours, a friend's, and Compare ---------- */
function raOpen(o) { Object.assign(RV, { mode: "mine", person: null, other: null, game: null, open: null, filter: "all", con: "", data: null }, o); RV.keep = true; setTab("ach"); }
async function raPage() {
  const box = $("#achView"); if (!box) return;
  if (!RV.keep && RV.mode !== "mine") Object.assign(RV, { mode: "mine", person: null, other: null, game: null, open: null, filter: "all", con: "", data: null });   // the tab itself: your own
  RV.keep = false;
  if (!S) { box.innerHTML = `<div class="vhead"><div><h1>Achievements</h1></div></div>${raSkel(4, 84)}`; return; }   // drawn again when you're known
  raPage.done = true;
  if (RV.mode === "review") return raReview(box);
  if (RV.mode === "year") return raYear(box);
  if (RV.mode === "compare" || RV.mode === "cgame") return raCompare(box);
  const m = raMe();
  if (RV.mode === "mine" && !m.linked) {
    box.innerHTML = `<div class="vhead"><div><div class="eyebrow" style="color:var(--accent-2)">RetroAchievements</div><h1>Achievements</h1><p>Sign in to RetroAchievements to see your points and every game you've earned in.</p></div></div>${raSignin("Link your RetroAchievements account", "Your username and Web API key. Takes a minute.")}
      <p class="small muted">Signed out, this page has nothing to show. The Achievements tab on each game still lists that game's achievements.</p>`;
    return raWire(box);
  }
  if (!RV.data) box.innerHTML = `<div class="vhead"><div><h1>Achievements</h1></div></div>${raSkel(4, 84)}`;
  try {
    const r = await fetch("/api/ra/games" + (RV.person ? "?person=" + encodeURIComponent(RV.person) : "")), j = await r.json();
    if (!r.ok || j.error) throw new Error(j.error || r.statusText);
    RV.data = j;
  } catch (e) { box.innerHTML = `<div class="banner bad">Can't load the achievements: ${esc(e.message)}</div>`; return; }
  raDrawPage(box);
}
function raDrawPage(box) {
  const j = RV.data, mine = !RV.person, f = mine ? null : (FR || []).find(x => x.id === RV.person) || { name: "Them" };
  if (!j.linked) { box.innerHTML = `<button class="back" data-raback>${ic(I.back, 14)}Friends</button><div class="card pad muted" style="margin-top:16px">${esc(f.name)} isn't on RetroAchievements yet.</div>`; return raWire(box); }
  const me = j.me, cons = [...new Set(j.games.map(g => g.console))].sort();
  const pass = g => (RV.filter === "all" || (RV.filter === "mastered" ? g.mastered : !g.mastered && g.got < g.total)) && (!RV.con || g.console === RV.con);
  const q = raQ(), gs = j.games.filter(g => pass(g) && (!q || hasQ(g.title, q) || hasQ(g.console, q))), col = f && f.colour;
  const cover = g => { const grp = g.gid && L && L.groups ? L.groups[g.gid] : null; return grp && grp.cover ? `<img class="ra-cov" src="${esc(grp.cover.s || grp.cover.l)}" alt="" loading="lazy">` : raIcon(g.icon, 56); };
  box.innerHTML = `${mine ? "" : `<button class="back" data-raback>${ic(I.back, 14)}Friends</button>`}
    <div class="vhead"><div style="display:flex;gap:14px;align-items:center">${mine ? "" : avatar(f, "lg")}<div><div class="eyebrow" style="color:${mine ? "var(--accent-2)" : esc(col || "var(--accent-2)")}">RetroAchievements · ${esc(j.user)}</div><h1>${mine ? "Achievements" : esc(f.name) + "'s achievements"}</h1></div></div>
      <div class="stats"><div class="stat" title="${esc(raSplit(me))}"><b>${raN(raPts(me))}</b><span>Points${me.softcore && !me.points ? " (softcore)" : me.softcore ? ` · ${raN(me.points)} hardcore` : ""}</span></div><div class="stat"><b>${raN(me.unlocked)}</b><span>Unlocked</span></div><div class="stat"><b>${raN(me.games)}</b><span>Games</span></div><div class="stat"><b>${raN(me.mastered)}</b><span>Mastered</span></div><div class="stat"><b>${raN(me.beaten)}</b><span>Beaten</span></div></div></div>
    ${mine && isAdmin() ? `<div style="margin-bottom:18px;display:flex;gap:8px;flex-wrap:wrap"><button class="btn sm" type="button" data-rareview>Check every game's match</button></div>` : ""}
    ${mine && me.review ? `<button class="ra-ybar" type="button" data-rayear="1">${raT(16)}<span class="grow"><b>Your ${me.review} in achievements</b><small>Points, your top game, your rarest unlock and how you did against friends.</small></span>${ic(I.chev, 14)}</button>` : ""}
    ${mine ? "" : raMe().linked ? `<div style="margin-bottom:18px"><button class="btn primary" type="button" data-racompare="${esc(RV.person)}">${ic(I.users || I.user, 15)}Compare with mine</button></div>` : ""}
    ${j.recent.length ? `<section class="block"><h2 class="sec">Recently unlocked</h2><div class="ra-recent">${j.recent.slice(0, 8).map(a => `<div class="r">${raBadge(a, true, 44)}<div><b>${esc(a.title)}</b><small>${esc(a.game)} · ${esc(raWhen(a.earned))} · ${a.points} pts${a.hardcore ? " · Hardcore" : ""}</small></div></div>`).join("")}</div></section>` : ""}
    ${raAwards(j.awards, mine)}
    <section class="block"><div class="ra-filters">${[["all", "All"], ["prog", "In progress"], ["mastered", "Mastered"]].map(([v, t]) => `<button class="chip ${RV.filter === v ? "on" : ""}" data-raf="${v}">${t}</button>`).join("")}
      ${cons.map(c => `<button class="chip ${RV.con === c ? "on" : ""}" data-racon="${esc(c)}">${esc(c)}</button>`).join("")}<span class="small muted" style="margin-left:auto">Updated ${esc(raAgo(j.checked))}</span></div>
    <div class="ra-glist">${gs.map(g => `<div class="ra-gcard ${RV.open === g.id ? "open" : ""}"><button class="ra-ghead" type="button" data-raopen="${g.id}" aria-expanded="${RV.open === g.id}">${cover(g)}
        <span class="t"><b>${esc(g.title)}</b><small>${esc(g.console)}${g.last ? " · last unlock " + esc(raWhen(g.last)) : ""}</small></span>
        <span class="pg">${raBar(g.got, g.total, g.mastered, mine ? "" : col)}<span>${g.got} of ${g.total}</span></span>
        ${g.mastered ? `<span class="tag ra-tag">${raT(12)} Mastered</span>` : g.beaten ? `<span class="tag ra-beat">${RA_FLAG} Beaten</span>` : g.pointsGot != null && g.points ? `<span class="tag">${raN(g.pointsGot)} / ${raN(g.points)} pts</span>` : ""}${ic(I.chev, 14)}</button>
        ${RV.open === g.id ? `<div class="ra-agrid" id="raOpenGrid">${raSkel(4, 60, "ra-acell")}</div>` : ""}</div>`).join("") || `<div class="card pad muted" style="text-align:center">Nothing here.</div>`}</div></section>`;
  raWire(box);
  if (RV.open) raLoadGrid(RV.open);
}
async function raLoadGrid(id, tries = 0) {
  const grid = $("#raOpenGrid"); if (!grid) return;
  try {
    const j = await (await fetch(`/api/ra/game?ra=${id}${RV.person ? "&person=" + encodeURIComponent(RV.person) : ""}`)).json();
    if (j.pending && tries < 10) { setTimeout(() => raLoadGrid(id, tries + 1), 3000); if (!j.achievements.length) return; }
    if ($("#raOpenGrid") !== grid) return;
    grid.innerHTML = j.achievements.map(a => `<div class="ra-acell ${a.earned ? "" : "lk"}">${raBadge(a, !!a.earned, 44)}<div><b>${esc(a.title)} ${raTypeTag(a)}</b><small>${a.points} pts · ${a.earned ? esc(raWhen(a.earned)) : "not yet"}${a.rarity != null ? " · " + (a.rarity < 10 ? a.rarity.toFixed(1) : Math.round(a.rarity)) + "% of players" : ""}</small></div></div>`).join("") || `<div class="small muted">No achievements stored for this game yet.</div>`;
  } catch (e) { grid.innerHTML = `<div class="small muted">Couldn't load them: ${esc(e.message)}</div>`; }
}
async function raCompare(box) {
  const f = (FR || []).find(x => x.id === RV.other) || { name: "Them", colour: "#3cc47a" }, col = f.colour || "#3cc47a";
  if (!RV.data) box.innerHTML = `${raSkel(5, 80)}`;
  try {
    const j = await (await fetch(`/api/ra/compare?with=${encodeURIComponent(RV.other)}${RV.mode === "cgame" ? "&game=" + RV.game : ""}`)).json();
    if (j.error) throw new Error(j.error);
    RV.data = j;
    if (j.pending) setTimeout(() => { if (tab === "ach" && RV.mode === "cgame") raCompare(box); }, 3000);
  } catch (e) { box.innerHTML = `<button class="back" data-raback>${ic(I.back, 14)}Friends</button><div class="banner bad" style="margin-top:14px">${esc(e.message)}</div>`; return raWire(box); }
  const j = RV.data, two = (a, b, t) => `<span class="ra-two"><span><span class="w">You</span>${raBar(a || 0, t)}<span class="n">${a == null ? "–" : a}/${t}</span></span><span><span class="w">${esc(f.name)}</span>${raBar(b || 0, t, false, col)}<span class="n">${b == null ? "–" : b}/${t}</span></span></span>`;
  if (RV.mode === "compare") {
    const both = j.games.filter(g => g.mine != null && g.theirs != null), onlyMe = j.games.filter(g => g.theirs == null), onlyThem = j.games.filter(g => g.mine == null);
    const q = raQ(), list = (RV.filter === "me" ? onlyMe : RV.filter === "them" ? onlyThem : both).filter(g => !q || hasQ(g.title, q));
    const ahead = both.filter(g => g.mine > g.theirs).length, behind = both.filter(g => g.theirs > g.mine).length, level = both.length - ahead - behind;
    const lead = g => { const a = g.mine || 0, b = g.theirs || 0; return a === b ? `<span class="ra-lead">Level</span>` : a > b ? `<span class="ra-lead you">You +${a - b}</span>` : `<span class="ra-lead" style="background:color-mix(in srgb,${esc(col)} 20%,transparent);color:${esc(col)}">${esc(f.name)} +${b - a}</span>`; };
    box.innerHTML = `<button class="back" data-raback>${ic(I.back, 14)}Friends</button>
      <div class="ra-vs"><div class="side">${avatar(ME, "lg")}<div><b>You</b><small title="${esc(raSplit(j.me))}">${raN(raPts(j.me))} pts · ${raN(j.me.unlocked)} unlocked</small></div></div><span class="vs">vs</span>
        <div class="side r"><div><b>${esc(f.name)}</b><small title="${esc(raSplit(j.them))}">${raN(raPts(j.them))} pts · ${raN(j.them.unlocked)} unlocked</small></div>${avatar(f, "lg")}</div></div>
      ${both.length ? `<p class="ra-summary">${ahead ? `You lead in <b>${ahead}</b> game${ahead === 1 ? "" : "s"}` : "You don't lead in any game yet"}, ${esc(f.name)} in <b>${behind}</b>${level ? `, level in <b>${level}</b>` : ""}.</p>` : ""}
      <div class="ra-filters">${[["both", `Both play · ${both.length}`], ["me", `Only you · ${onlyMe.length}`], ["them", `Only ${esc(f.name)} · ${onlyThem.length}`]].map(([v, t]) => `<button class="chip ${(RV.filter === v || (v === "both" && !["me", "them"].includes(RV.filter))) ? "on" : ""}" data-raf="${v}">${t}</button>`).join("")}
        <span class="small muted" style="margin-left:auto">You: ${esc(raAgo(j.checked.me))} · ${esc(f.name)}: ${esc(raAgo(j.checked.them))}</span></div>
      <div class="ra-glist">${list.map(g => `<button class="ra-cmp" type="button" data-racg="${g.id}">${raCover(g, 48)}<span class="t"><b>${esc(g.title)}</b><small>${esc(g.console)} · ${g.total} achievements</small></span>${two(g.mine, g.theirs, g.total)}${lead(g)}</button>`).join("") || `<div class="card pad muted" style="text-align:center">Nothing here.</div>`}</div>`;
  } else {
    const a = j.achievements, n = fn => a.filter(fn).length, gf = RV.gfilter;
    const rows = a.filter(x => gf === "all" || (gf === "me" ? x.earned && !x.theirs : gf === "them" ? x.theirs && !x.earned : !x.earned && !x.theirs));
    const cell = (t, c) => t ? `<span class="c"><span class="y" ${c ? `style="background:color-mix(in srgb,${esc(c)} 25%,transparent);color:${esc(c)}"` : ""}><svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round">${RA_CHECK}</svg></span>${esc(raWhen(t).split(",")[0])}</span>` : `<span class="c"><span class="no"></span>not yet</span>`;
    box.innerHTML = `<button class="back" data-racompare="${esc(RV.other)}">${ic(I.back, 14)}You vs ${esc(f.name)}</button>
      <section class="ghero" style="padding-bottom:18px"><div class="boxart">${raIcon(j.game && j.game.icon, 110)}</div><div class="txt"><div class="eyebrow" style="color:var(--accent-2)">${esc(j.game ? j.game.console : "")} · compare</div><h1>${esc(j.game ? j.game.title : "")}</h1>
        ${j.game ? two(j.progress ? j.progress.got : 0, j.theirProgress.got, j.game.total) : ""}</div></section>
      <div class="ra-filters">${[["all", "All"], ["me", `Only you have · ${n(x => x.earned && !x.theirs)}`], ["them", `Only ${esc(f.name)} has · ${n(x => x.theirs && !x.earned)}`], ["none", `Neither · ${n(x => !x.earned && !x.theirs)}`]].map(([v, t]) => `<button class="chip ${gf === v ? "on" : ""}" data-ragf="${v}">${t}</button>`).join("")}</div>
      <div class="ra-chead"><span></span><span style="text-align:left">Achievement</span><span>You</span><span>${esc(f.name)}</span></div>
      <div class="ra-list">${j.pending && !a.length ? raSkel(4, 72) : rows.map(x => `<div class="ra-ca">${raBadge(x, !!(x.earned || x.theirs), 56)}<div style="min-width:0"><b>${esc(x.title)}</b><p>${esc(x.description)} · ${x.points} pts</p></div>${cell(x.earned)}${cell(x.theirs, col)}</div>`).join("")}</div>`;
  }
  raWire(box);
}
const raCover = (g, px) => { const grp = g.gid && L && L.groups ? L.groups[g.gid] : null; return grp && grp.cover ? `<img class="ra-cov" style="width:${px}px;height:${Math.round(px * 1.33)}px" src="${esc(grp.cover.s || grp.cover.l)}" alt="" loading="lazy">` : raIcon(g.icon, px); };
const raSkel = (n, h, cls = "ra-skel") => Array.from({ length: n }, () => `<div class="${cls} ra-skel" style="height:${h}px" aria-hidden="true"></div>`).join("");
const raSignin = (title, sub) => `<div class="ra-signin"><span class="ra-gold">${raT(18)}</span><div class="grow"><b>${esc(title)}</b><div class="small">${esc(sub)}</div></div><button class="btn primary" type="button" data-ralink>Sign in</button></div>`;

/* ---------- a game's Achievements tab ---------- */
function raCovered() {   // does the game page get an Achievements tab? (RetroAchievements covers its console)
  if (!RT || !GP) return false;
  const x = GP.gid ? raInfo("gid", GP.gid) : GP.key ? raInfo("save", GP.key) : null;
  return !!(x && x.covered && !x.unknown);   // before anyone has linked, there's nothing to show: no tab
}
function raFact() {   // the game page's header: your progress next to the sizes
  const x = GP && RT ? (GP.key && raInfo("save", GP.key)) || (GP.gid && raInfo("gid", GP.gid)) : null;
  if (!x || !x.covered || !x.total) return "";
  return RT.linked ? `<span class="ra-fact">${raT(15)} <b>${x.got} of ${x.total}</b></span>` : `<span class="ra-fact off">${raT(15)} ${x.total} achievements</span>`;
}
// "N missable left" beside it: put on the page itself (after the achievements load, and after the page is rebuilt), never
// part of the page's HTML, so it arriving never makes the whole page redraw
function raMissSync() {
  const want = GP && RT && RT.linked && raTab.data && raTab.data.game && raTab.for === (GP.gid || GP.key) ? raMissed(raTab.data).length : 0;
  const fact = document.querySelector(".ra-missf");
  if (!!fact === !!want && (!fact || fact.textContent.startsWith(want + " "))) return;
  document.querySelectorAll(".ra-missf").forEach(e => e.remove());
  const h = document.querySelector(".ra-fact:not(.off)");
  if (h && want) h.insertAdjacentHTML("afterend", `<span class="ra-fact ra-missf" title="Missable achievements you haven't got">${want} missable left</span>`);
}
const raTabShell = () => `<div class="ra-wrap" id="raTab">${raSkel(1, 52)}${raSkel(5, 78)}</div>`;
async function raTabLoad(tries = 0, quiet = false) {
  const box = $("#raTab"); if (!box || !GP) return;
  const q = GP.gid ? "gid=" + encodeURIComponent(GP.gid) : "key=" + encodeURIComponent(GP.key);
  let j;
  try { const r = await fetch("/api/ra/game?" + q); j = await r.json(); if (!r.ok || j.error) throw new Error(j.error || r.statusText); }
  catch (e) { box.innerHTML = `<div class="banner bad">Can't load the achievements: ${esc(e.message)}</div>`; return; }
  if ($("#raTab") !== box) return;
  const json = JSON.stringify(j), same = json === raTab.json && raTab.for === (GP.gid || GP.key) && box.dataset.drawn;
  raTab.data = j; raTab.for = GP.gid || GP.key; raTab.json = json;
  if (!same) { raDrawTab(box, j); box.dataset.drawn = "1"; }   // nothing new: left as it is (redrawing it made the page jump)
  if (j.pending && tries < 10) setTimeout(() => { if ($("#raTab") === box) raTabLoad(tries + 1, true); }, 3000);
}
function raTab() {}   // raTab.data: the tab's last answer (for its filters and Fix the match)
function raDrawTab(box, j) {
  if (!j.covered) { box.innerHTML = `<div class="card pad muted">RetroAchievements doesn't cover this console.</div>`; return; }
  const m = j.match || {}, f = raDrawTab.f || "all";
  const how = { file: ["ok", "Matched by file", "this copy is a supported version, so achievements unlock when you play it"],
    name: ["warn", "Matched by name", "found by its name: whether this copy unlocks achievements is below"],
    manual: ["acc", "Set by hand", ""], none: ["", "No set", "RetroAchievements has no achievements for this game yet"],
    waiting: ["", "Not matched yet", j.noKey ? "achievements show once someone links a RetroAchievements account (Your account)" : "getting RetroAchievements' list of games for this console"] }[m.how] || ["", "No set", ""];
  const byName = m.how === "manual" && m.by ? ((typeof U !== "undefined" && U && U.users) || []).concat(FR || []).find(p => p.id === m.by) : null;
  const words = m.how === "manual" ? `Matched by ${esc(byName ? byName.name : m.by === (ME && ME.id) ? ME.name : "hand")}${m.at ? " on " + esc(raWhen(m.at).split(",")[0]) : ""}` : how[2];
  const line = `<div class="ra-match">${j.game && j.game.icon ? raIcon(j.game.icon, 36) : ""}<span class="tag ${how[0]}">${how[1]}</span><span class="grow muted">${m.title ? `RetroAchievements game “${esc(m.title)}” · ` : ""}${m.guess ? "guessed from the save's name · " : ""}${words}</span>
    ${j.game && j.game.guide ? `<a class="btn sm" href="${esc(j.game.guide)}" target="_blank" rel="noopener">Guide</a>` : ""}
    ${j.game && j.game.url ? `<a class="btn sm" href="${esc(j.game.url)}" target="_blank" rel="noopener">Open on RetroAchievements</a>` : ""}
    ${m.canFix && m.how !== "waiting" ? `<button class="btn sm" type="button" data-rafix>${m.how === "none" ? "Pick the game" : "Wrong game? Fix the match"}</button>` : ""}</div>`;
  if (!j.game) {
    box.innerHTML = line + (j.pending ? raSkel(5, 78) : m.how === "waiting" ? (j.linked || j.noKey ? "" : raSignin("Sign in to RetroAchievements", "Your achievements show here once your account is linked."))
      : `<div class="card pad muted" style="text-align:center">${m.raId ? (j.noKey ? "Achievements load once someone links a RetroAchievements account (Your account)." : "Loading…") : "No achievements for this game yet."}</div>`);
    if (m.how === "waiting" && !j.noKey) setTimeout(() => { if ($("#raTab") === box) raTabLoad(); }, 15000);
    return raWire(box);
  }
  const a = j.achievements, got = a.filter(x => x.earned), g = j.game;
  const by = { ra: null, un: (p, q) => (!!q.earned - !!p.earned) || p.order - q.order, rare: (p, q) => (p.rarity ?? 101) - (q.rarity ?? 101), pts: (p, q) => q.points - p.points || p.order - q.order }[raSort];
  const missed = j.linked ? raMissed(j) : [];
  const shown = a.filter(x => f === "all" || (f === "miss" ? !x.earned && x.type === "missable" : f === "un" ? x.earned : !x.earned)), list = by ? shown.slice().sort(by) : shown;
  const warn = missed.length ? `<button class="ra-miss" type="button" data-ratf="${f === "miss" ? "all" : "miss"}">${RA_FLAG}<span class="grow"><b>${missed.length} missable achievement${missed.length === 1 ? "" : "s"} you haven't got</b><small>Get ${missed.length === 1 ? "it" : "them"} before moving on: you can lock yourself out.</small></span><span class="small">${f === "miss" ? "Show all" : "Show " + (missed.length === 1 ? "it" : "them")}</span></button>` : "";
  const order = `<span class="seg ra-order" role="group" aria-label="Order">${[["ra", "Their order"], ["un", "Unlocked first"], ["rare", "Rarest"], ["pts", "Most points"]].map(([v, t]) => `<button type="button" class="${raSort === v ? "on" : ""}" data-rasort="${v}">${t}</button>`).join("")}</span>`;
  const friends = (j.playing || []).map(p => { const fr = (FR || []).find(x => x.id === p.id) || p; return `<button class="ra-fchip" type="button" data-racompare="${esc(p.id)}" data-racg-after="${g.id}">${avatar(fr)}${esc(p.name)} <b>${p.got}/${g.total}</b></button>`; }).join("");
  box.innerHTML = line + raVersionsShell(j) + (j.linked
    ? `${warn}<div class="ra-prog">${raBar(got.length, g.total, got.length === g.total)}<span><b>${got.length}</b> of ${g.total} unlocked · <b>${raN(j.progress ? j.progress.points : 0)}</b> of ${raN(g.points)} points</span></div>
      ${friends ? `<div><h4 style="margin:0 0 8px">Friends playing this</h4><div class="ra-fstrip">${friends}</div></div>` : ""}
      <div class="ra-filters">${[["all", `All ${g.total}`], ["un", `Unlocked ${got.length}`], ["lk", `Not unlocked ${g.total - got.length}`]].map(([v, t]) => `<button class="chip ${f === v ? "on" : ""}" data-ratf="${v}">${t}</button>`).join("")}${order}<span class="small muted" style="margin-left:auto">Updated ${esc(raAgo(j.fetched))}</span></div>`
    : raSignin("Sign in to RetroAchievements to track this game", "You can see every achievement now. Sign in to see which ones you've unlocked, and compare with friends.") + `<div class="ra-filters"><span class="small muted">${g.total} achievements · ${raN(g.points)} points${g.players ? " · " + raN(g.players) + " players" : ""}</span>${order}</div>`)
    + `<div class="ra-list">${list.map(x => `<div class="ra-row ${x.earned ? "" : "lk"} ${x.rarity != null && x.rarity < 5 ? "rare" : ""}">${raBadge(x, !!x.earned)}<div class="grow"><b>${esc(x.title)} ${raTypeTag(x)}</b><p>${esc(x.description)}</p>${raRare(x)}</div>
        <div class="meta"><span class="p">${x.points} pts</span>${x.earned ? `<small>${x.hardcore ? '<span class="ra-hc">Hardcore</span>' : ""}${esc(raWhen(x.earned))}</small>` : j.linked ? "<small>Not unlocked</small>" : ""}</div></div>`).join("")}
      ${j.pending ? raSkel(2, 78) : ""}</div>${j.linked ? `<div id="raLb" data-ra="${g.id}"></div>` : ""}`;
  raWire(box);
  raVersionsLoad(j); raLbLoad(g.id);
  raMissSync();
}
const raMissed = j => (j.achievements || []).filter(x => x.type === "missable" && !x.earned);

/* ---------- which ROM versions RetroAchievements supports (shown when this copy isn't one) ---------- */
const raVersionsShell = j => j.match && ["name", "manual"].includes(j.match.how) && j.match.target && !String(j.match.target).startsWith("save:") ? `<div id="raVer" data-gid="${esc(j.match.target)}"></div>` : "";
async function raVersionsLoad(j, tries = 0) {
  const box = $("#raVer"); if (!box) return;
  let v;
  try { const r = await fetch("/api/ra/versions?gid=" + encodeURIComponent(box.dataset.gid)); v = await r.json(); if (!r.ok || v.error) return; } catch (e) { return; }
  if ($("#raVer") !== box) return;
  const vjson = JSON.stringify(v); if (box.dataset.json === vjson) return; box.dataset.json = vjson;
  const copies = Object.values(v.copies || {});
  if (v.pending && !v.supported.length) { if (tries < 6) setTimeout(() => raVersionsLoad(j, tries + 1), 4000); return; }
  if (!v.supported.length || copies.some(x => x === true)) { box.innerHTML = ""; return; }   // one of your copies is supported: nothing to fix
  const nas = v.supported.find(s => s.nas), why = v.why || {}, ids = Object.keys(v.copies || {}), files = v.files || {};
  const checked = ids.filter(i => v.copies[i] === false), unknown = ids.filter(i => v.copies[i] == null);
  const dolphin = unknown.some(i => /\.wbfs|\.ciso|\.gcz|\.wia/.test(why[i] || ""));
  const head = !unknown.length ? (checked.length > 1 ? "These copies won't unlock achievements" : "This copy won't unlock achievements")
    : !checked.length ? "Not known yet whether this copy unlocks achievements" : "Not known yet whether your copies unlock achievements";
  const state = i => v.copies[i] === false ? "checked: not a version RetroAchievements knows" : why[i] || "not checked yet";
  box.innerHTML = `<div class="ra-ver"><div class="hd">${RA_FLAG}<b>${head}</b></div>
    ${ids.length > 1 || unknown.length ? `<ul class="ra-vercopies">${ids.map(i => `<li><span class="mono">${esc(files[i] || i)}</span> <span class="small ${v.copies[i] === false ? "" : "muted"}">${esc(state(i))}</span></li>`).join("")}</ul>` : ""}
    ${dolphin ? `<span class="small">Dolphin checks the disc itself when you start it: if it's one of the versions below, achievements unlock there.</span>` : ""}
    <span class="small">RetroAchievements only unlocks achievements with these versions of the game${v.supported.some(s => s.patch) ? " (some need a patch applied first)" : ""}:</span>
    <ul>${v.supported.slice(0, 8).map(s => `<li><span>${esc(s.name || s.md5)}</span>${(s.labels || []).map(l => `<span class="tag">${esc(l)}</span>`).join("")}
      ${s.nas ? `<span class="tag ok">On the hub</span>` : ""}${s.patch ? ` <a class="small" href="${esc(s.patch)}" target="_blank" rel="noopener">Patch</a>` : ""}</li>`).join("")}${v.supported.length > 8 ? `<li class="muted">and ${v.supported.length - 8} more</li>` : ""}</ul>
    ${nas ? `<div class="row" style="gap:8px;flex-wrap:wrap">${nas.nas.gid === box.dataset.gid
      ? `<button class="btn sm primary" type="button" data-sendgame="${esc(nas.nas.gid)}" data-item="${esc(nas.nas.item)}">${ic(I.send, 14)}Send the supported copy</button>`
      : `<button class="btn sm primary" type="button" data-grp="${esc(nas.nas.gid)}">Open ${esc(nas.nas.name)}</button>`}<span class="small muted">The hub has a supported copy.</span></div>`
      : `<span class="small muted">The hub doesn't have any of them yet.</span>`}</div>`;
}

/* ---------- leaderboards: your best and your friends', side by side ---------- */
async function raLbLoad(id, tries = 0) {
  const box = $("#raLb"); if (!box || Number(box.dataset.ra) !== id) return;
  let j;
  try { const r = await fetch("/api/ra/leaderboards?ra=" + id); j = await r.json(); if (!r.ok || j.error) return; } catch (e) { return; }
  if ($("#raLb") !== box) return;
  if (j.pending && tries < 8) setTimeout(() => raLbLoad(id, tries + 1), 4000);
  const ljson = JSON.stringify(j.boards); if (box.dataset.json === ljson && !raLbLoad.redraw) return; box.dataset.json = ljson; raLbLoad.redraw = false;
  const boards = j.boards.filter(b => b.entries.length);
  if (!boards.length) { box.innerHTML = ""; return; }
  const me = ME && ME.id, open = raLbLoad.all ? boards : boards.slice(0, 6);
  box.innerHTML = `<h4 style="margin:18px 0 8px">Leaderboards</h4><div class="ra-lb">${open.map(b => `<div class="r"><div class="t"><b>${esc(b.title)}</b><small>${esc(b.description)}</small></div>
    <div class="e">${b.entries.map((e, i) => { const fr = e.who === me ? ME : (FR || []).find(x => x.id === e.who) || e;
      return `<span class="ra-lbe${e.who === me ? " me" : ""}${i === 0 && b.entries.length > 1 ? " top" : ""}">${avatar(fr)}<span><b>${esc(e.formatted || "–")}</b><small>${esc(e.name)}${e.rank ? " · #" + raN(e.rank) : ""}</small></span></span>`; }).join("")}</div></div>`).join("")}</div>
    ${boards.length > 6 && !raLbLoad.all ? `<button class="linkbtn small" type="button" id="raLbAll">Show all ${boards.length}</button>` : ""}`;
  if ($("#raLbAll")) $("#raLbAll").onclick = () => { raLbLoad.all = true; raLbLoad.redraw = true; raLbLoad(id); };
}

/* ---------- Continue playing and Recently played: progress and what's next ---------- */
const RH = {};   // key -> {at, j}: the game answers the ROMs hero used (fetched at most once a minute)
function raHeroShell(key) { const x = raInfo("save", key); return x && x.covered && x.total ? `<div class="ra-hero" id="raHero" data-key="${esc(key)}">${raLine(x)}</div>` : ""; }
async function raHeroLoad() {
  const box = $("#raHero"); if (!box || !RT || !RT.linked) return;
  const key = box.dataset.key, c = RH[key];
  let j = c && Date.now() - c.at < 60000 ? c.j : null;
  if (!j) { try { const r = await fetch("/api/ra/game?key=" + encodeURIComponent(key)); j = await r.json(); if (!r.ok || j.error) return; RH[key] = { at: Date.now(), j }; } catch (e) { return; } }
  if ($("#raHero") !== box || !j.game) return;
  const next = j.achievements.filter(a => !a.earned).sort((p, q) => (p.type === "missable") === (q.type === "missable") ? p.order - q.order : p.type === "missable" ? -1 : 1).slice(0, 3);
  const got = j.achievements.filter(a => a.earned).length, miss = raMissed(j).length;
  const html = `<div class="ra-heroline">${raT(14)}<b>${got} of ${j.game.total}</b>${raBar(got, j.game.total, got === j.game.total)}${miss ? `<span class="tag warn">${miss} missable left</span>` : ""}</div>
    ${next.length ? `<div class="ra-next">${next.map(a => `<span class="n" title="${esc(a.description)}">${raBadge(a, false, 34)}<span><b>${esc(a.title)}</b><small>${a.points} pts${a.type === "missable" ? " · missable" : ""}</small></span></span>`).join("")}</div>` : ""}`;
  if (box.dataset.html !== html) { box.dataset.html = html; box.innerHTML = html; }   // the same again (each redraw asks): left alone
}

/* ---------- the awards shelf: every game mastered or beaten ---------- */
const raAwards = (aw, mine) => aw && aw.length ? `<section class="block"><h2 class="sec">Awards <small class="muted">${aw.filter(a => a.kind === "mastered").length} mastered · ${aw.filter(a => a.kind === "beaten").length} beaten</small></h2>
  <div class="ra-shelf">${aw.map(a => `<button class="ra-aw ${a.kind}" type="button" data-raopen="${a.id}" title="${esc(a.title)}: ${a.kind}${a.at ? " · " + esc(raWhen(a.at)) : ""}">${raIcon(a.icon, 64)}<span>${a.kind === "mastered" ? raT(11) : RA_FLAG}</span></button>`).join("")}</div></section>`
  : mine ? "" : "";

/* ---------- each device's emulators: signed in or not, and signing a PC in ---------- */
async function raLoadEmus() {
  try { const r = await fetch("/api/ra/emustatus"), j = await r.json(); if (!r.ok || j.error) return; RES = j;
    document.querySelectorAll(".dcard[data-dev]").forEach(c => { const d = typeof dev === "function" && dev(c.dataset.dev); if (!d) return; c.querySelectorAll(".ra-devnote").forEach(e => e.remove()); const h = raDevNote(d); if (h) c.lastElementChild.insertAdjacentHTML("beforeend", h); }); } catch (e) { /* the next look */ }
}
const raEmuOf = id => RES[id] || Object.entries(RES).find(([k]) => id && k.slice(0, 7) === String(id).slice(0, 7))?.[1] || null;
function raDevNote(d) {   // the device card's line: "5 of 7 emulators signed in"
  const st = raEmuOf(d.id);
  if (!st || (!st.total && !st.working)) return "";
  const full = st.working ? "Signing its emulators in to RetroAchievements…" : `${st.signedIn} of ${st.total} emulators signed in to RetroAchievements`;
  return `<div class="small ra-devnote ${st.working ? "muted" : st.signedIn < st.total ? "ra-devwarn" : "ra-devok"}" title="${esc(full)}">${raT(11)}<span>${st.working ? "Signing in…" : `${st.signedIn}/${st.total} emulators signed in`}</span></div>`;
}
const RA_EMU_STATE = { "signed out": "warn", "not signed in": "", "signed in, achievements off": "warn", "no settings yet": "", "signed in": "ok", "already signed in": "ok", "manual done": "ok", "not opened yet": "", "needs folder": "warn", manual: "warn", open: "warn", failed: "bad", "not done": "", "nothing to copy": "" };
function raDevField(d) {   // the device's settings: its emulators, and (for a PC) signing them in from here
  if (d.hub) return "";
  const st = raEmuOf(d.id), m = raMe(), pc = d.type === "pc", rows = (st && st.rows) || [];
  if (!pc && !rows.length) return "";
  const words = s => s === "ready" ? "not signed in yet" : s === "already signed in" ? "signed in" : s === "manual done" ? "signed in by hand" : s === "manual" ? "sign in by hand once" : s === "open" ? "was open" : s;
  return `<div class="field" id="raDev"><label>RetroAchievements</label>
    ${rows.length ? `<div class="ra-emurows">${rows.map(r => `<span><b>${esc(r.name)}</b><span class="tag ${RA_EMU_STATE[r.state] ?? ""}">${esc(words(r.state))}</span></span>`).join("")}</div><span class="hint">${st.working ? "Signing them in now…" : "Checked " + esc(raAgo(st.at))}</span>` : ""}
    ${pc ? (m.emulatorLogin && !m.connectBad ? `<div class="row" style="gap:8px;flex-wrap:wrap;margin-top:6px"><button class="btn sm" type="button" id="raPcSign"${st && st.working ? " disabled" : ""}>${raT(14)} Sign in its emulators</button><span class="hint" id="raPcHint">Close its emulators first. Every file is backed up before it's changed.</span></div><div id="raPcCode"></div>`
      : `<span class="hint">${m.connectBad ? "Your emulator login stopped working: sign in once again in Your account first." : "Sign in once in Your account (RetroAchievements, Your emulators' login), then sign this PC's emulators in from here."}</span>`) : ""}</div>`;
}
function raWireDev(id) {
  const b = $("#raPcSign"); if (!b) return;
  b.onclick = async () => {
    busy(b, true);
    try {
      const j = await post("/api/ra/pc-signin", { device: id });
      if (j.how === "ssh") { toast("Signing its emulators in: its card shows how it went"); raLoadEmus(); setTimeout(raLoadEmus, 20000); setTimeout(raLoadEmus, 60000); $("#raPcHint").textContent = "Signing them in now…"; return; }
      $("#raPcCode").innerHTML = `<div class="ra-code"><span class="small">On that PC, open the Toolbox and run <b>Sign in all my emulators</b>, then type this code when it asks (no password needed). It works once, for 10 minutes.</span><b class="mono">${esc(j.code)}</b></div>`;
      busy(b, false);
    } catch (e) { toast(e.message); busy(b, false); }
  };
}
// Fix the match: the console's stored game list, searched as you type (no request to RetroAchievements)
async function raFixDialog(o) {
  if (!o || o instanceof Event) {   // from a game's own tab
    const j = raTab.data, m = (j && j.match) || {};
    o = { target: m.target, gid: GP.gid, raId: m.raId, title: m.title, name: $("#gameView h1") ? $("#gameView h1").textContent : "this game",
      system: GP.gid && L && L.groups && L.groups[GP.gid] ? L.groups[GP.gid].system : (plat((S.games.find(x => x.key === GP.key) || {}).platform).id || "") };
  }
  const m = { target: o.target, raId: o.raId, title: o.title }, sys = o.system, gidQ = o.gid;
  let pick = m.raId || null;
  openDlg("Fix the match", `<p class="small" style="margin:0">Pick the RetroAchievements game for <b>${esc(o.name)}</b>${gidQ ? " (all copies)" : ""}. Automatic matching won't change it after this. Your choice shows in History.</p>
    <div class="field"><label for="raQ">Search ${esc((lsysSafe(sys) || {}).name || "this console's")} games</label><input id="raQ" class="input" type="search" autocomplete="off" value="${esc(m.title || o.name || "")}"></div>
    <div class="ra-results" id="raRes">${raSkel(3, 56)}</div>
    <p class="small muted" style="margin:0">Searching uses the stored list for this console, so results appear as you type and RetroAchievements isn't asked.</p>
    <div class="dlgfoot"><button class="btn" type="button" data-rafm="none">This game has no achievements</button><button class="btn" type="button" data-rafm="auto">Go back to automatic</button><button class="btn primary" type="button" data-rafm="use">Use this game</button></div>`, true);
  const run = async () => {
    try {
      const r = await (await fetch(`/api/ra/search?system=${encodeURIComponent(sys)}&q=${encodeURIComponent($("#raQ").value)}${gidQ ? "&gid=" + encodeURIComponent(gidQ) : ""}`)).json();
      $("#raRes").innerHTML = !r.ready ? `<div class="small muted">This console's game list hasn't been fetched yet: it arrives within a few minutes of someone linking RetroAchievements.</div>` : r.results.map(x => `<button type="button" class="ra-res ${pick === x.id ? "pick" : ""}" data-rapick="${x.id}">${raIcon(x.icon, 40)}<span class="grow"><b>${esc(x.title)}</b><small>${x.total} achievements${x.kind === "hack" ? " · a hack, needs the hack's own ROM" : x.kind === "subset" ? " · a bonus set for the same game" : ""}</small></span>${x.sameFile ? `<span class="tag ok">Same file</span>` : ""}</button>`).join("") || `<div class="small muted">No games match.</div>`;
      $("#raRes").querySelectorAll("[data-rapick]").forEach(b => b.onclick = () => { pick = Number(b.dataset.rapick); $("#raRes").querySelectorAll(".ra-res").forEach(x => x.classList.toggle("pick", x === b)); });
    } catch (e) { $("#raRes").innerHTML = `<div class="small muted">${esc(e.message)}</div>`; }
  };
  let tm; $("#raQ").oninput = () => { clearTimeout(tm); tm = setTimeout(run, 180); }; run();
  document.querySelectorAll("[data-rafm]").forEach(b => b.onclick = async () => {
    const v = b.dataset.rafm, ra = v === "none" ? "none" : v === "auto" ? null : pick;
    if (v === "use" && !pick) return toast("Pick a game first");
    try { await post("/api/ra/map", { target: m.target, ra }); closeDlg(); toast(v === "auto" ? "Back to automatic" : v === "none" ? "Marked as no achievements" : "Match saved"); await raLoadTiles(); if (o.then) o.then(); else renderGamePage(true); }
    catch (e) { toast(e.message); }
  });
}
const lsysSafe = id => { try { return L && L.systems ? L.systems.find(x => x.id === id) : null; } catch (e) { return null; } };
// the Copies tab: whether RetroAchievements accepts each NAS copy, and a device holding one it won't
async function raCopies() {
  if (!GP || !GP.gid || !raCovered()) return;
  let c;
  try { c = (await (await fetch("/api/ra/copies?gid=" + encodeURIComponent(GP.gid))).json()).copies || {}; } catch (e) { return; }
  const good = Object.keys(c).find(k => c[k] === true);
  document.querySelectorAll("#gpMain tr").forEach(tr => {
    const b = tr.querySelector("[data-item]"); if (!b || !(b.dataset.item in c) || tr.querySelector(".ra-copy")) return;
    const v = c[b.dataset.item], cell = tr.querySelector(".mono");
    if (cell && v != null) cell.insertAdjacentHTML("beforeend", `<div class="ra-copy"><span class="tag ${v ? "ok" : "warn"}">${v ? "RetroAchievements: supported" : "Won't unlock achievements"}</span></div>`);
  });
  if (!good || !L) return;
  for (const d of L.devices) {
    const fs = d.games.filter(x => x.gid === GP.gid && x.role === "game" && x.item && c[x.item] === false);
    if (!fs.length) continue;
    const h = [...document.querySelectorAll("#gpMain h4")].find(x => x.textContent === "On the " + d.name);
    if (h && !h.querySelector(".ra-copy")) h.insertAdjacentHTML("beforeend", ` <span class="ra-copy"><span class="tag warn">Won't unlock achievements</span> <button class="btn sm" type="button" data-sendgame="${esc(GP.gid)}" data-item="${esc(good)}">Send the supported copy</button></span>`);
  }
}

/* ---------- friends ---------- */
let FR = null;   // the Friends page's people (names, pictures, colours) for the pages above
function raFriendHtml(f) {
  const r = f.ra || {};
  if (!r.linked) return `<div class="ra-sum off"><span class="muted">${raT(14)}</span><span>Not on RetroAchievements yet</span></div>`;
  if (!r.shared) return `<div class="ra-sum off"><span class="muted">${raT(14)}</span><span>Keeps their achievements to themselves</span></div>`;
  return `<div class="ra-sum"><span class="ra-gold">${raT(16)}</span><b title="${esc(raSplit(r))}">${raN(raPts(r))}</b><span>points · ${r.mastered} mastered${r.beaten ? ` · ${r.beaten} beaten` : ""} · ${raN(r.unlocked)} unlocked</span></div>
    ${(r.recent || []).length ? `<div class="ra-feed">${r.recent.map(a => `<div>${raBadge(a, true, 36)}<span>Unlocked <b>${esc(a.title)}</b> in ${esc(a.game)}</span></div>`).join("")}</div>` : ""}
    <div class="row" style="flex-wrap:wrap;gap:8px"><button class="btn sm" type="button" data-raperson="${esc(f.id)}">${raT(13)} Achievements</button>${raMe().linked ? `<button class="btn sm primary" type="button" data-racompare="${esc(f.id)}">Compare</button>` : ""}</div>`;
}

/* ---------- Your account and the Users page ---------- */
function raAccountCard() {
  const m = raMe();
  return `<div class="ra-card" id="raCard"><div class="hd"><span class="ra-gold">${raT(18)}</span><h4 style="margin:0">RetroAchievements</h4>${m.linked ? (m.status === "refused" ? `<span class="tag bad">Key refused</span>` : `<span class="tag ok">Linked</span>`) : `<span class="tag">Not linked</span>`}</div>
    ${m.linked ? `<div class="row" style="flex-wrap:wrap;gap:10px"><div class="grow" style="min-width:200px"><b>${esc(m.user)}</b><div class="small muted" title="${esc(raSplit(m))}">${raN(raPts(m))} points · ${raN(m.unlocked)} achievements · checked ${esc(raAgo(m.checked))}</div></div>
        <button class="btn sm" type="button" id="raCheck">Check now</button><button class="btn sm danger" type="button" id="raUnlink">Unlink</button></div>
      ${m.status === "refused" ? `<div class="small" style="color:var(--bad-ink)">RetroAchievements refused your key (it may have been reset). Unlink, then link again with the new one.</div>` : ""}
      ${m.untracked ? `<div class="small" style="color:var(--warn-ink)">Your RetroAchievements account is marked untracked, so RetroAchievements doesn't count your points.</div>` : ""}
      <label class="check" style="align-items:flex-start"><input type="checkbox" id="raShare"${m.share ? " checked" : ""}> <span><b>Friends can see my achievements</b><br><span class="small muted">${m.share ? "Friends see your points, games and unlocks, and can compare with you." : "Hidden: you're left out of Friends and comparisons."}</span></span></label>
      <span class="small muted">Your key is stored encrypted on the hub and only used to read your progress. Unlinking deletes it and your stored progress.</span>
      <div class="ra-emu"><b>Your emulators' login</b>${m.emulatorLogin && m.connectBad ? `<span class="small" style="color:var(--bad-ink)">It stopped working (the password was probably changed). Sign in once again: </span>` : ""}${m.emulatorLogin && !m.connectBad
        ? `<span class="small">Kept for ${esc(m.connectUser || m.user)}: your devices sign their emulators in with it. In the Retro Cloud app: This device, Sign in my emulators. On a Windows PC: the Toolbox's Sign in all my emulators.</span>
          <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center"><span class="small"><b>Hardcore mode</b> in every emulator:</span><span class="seg" role="group" aria-label="Hardcore mode">${[["leave", "Leave as is"], ["on", "On"], ["off", "Off"]].map(([v, t]) => `<button type="button" data-rahc="${v}" class="${(m.hardcore === true ? "on" : m.hardcore === false ? "off" : "leave") === v ? "on" : ""}">${t}</button>`).join("")}</span></div>
          <span class="small muted">Hardcore: no save states, rewind or cheats, and unlocks count double on RetroAchievements. Applied the next time your devices sign their emulators in.</span>
          <button class="btn sm" type="button" id="raConnClear" style="align-self:flex-start">Forget it</button>`
        : `<span class="small muted">Sign in once and your devices can sign every emulator in, like EmuDeck. Your password goes to RetroAchievements once; only the login it gives back is kept, encrypted on the hub.</span>
          <div class="row" style="gap:8px;flex-wrap:wrap"><input class="input" id="raPw" type="password" autocomplete="current-password" placeholder="RetroAchievements password" aria-label="RetroAchievements password" style="flex:1 1 200px"><button class="btn sm primary" type="button" id="raConn">Sign in once</button></div>`}</div>`
    : `<ol class="ra-steps"><li>Sign in at <b>retroachievements.org</b>.</li><li>Open <b>Settings</b>, then <b>Keys</b>.</li><li>Copy your <b>Web API key</b> and paste it below.</li></ol>
      <div class="ra-two-in"><input class="input" id="raUser" placeholder="RetroAchievements username" autocomplete="off" aria-label="RetroAchievements username"><input class="input" id="raKey" type="password" placeholder="Web API key" autocomplete="off" aria-label="Web API key"></div>
      <span class="small muted">Retro Cloud never asks for your RetroAchievements password. The key can only read, and you can reset it on RetroAchievements at any time.</span>
      <button class="btn primary" type="button" id="raLink" style="align-self:flex-start">Link account</button>`}
    <label class="check" style="align-items:flex-start"><input type="checkbox" id="raFeedOn"${m.feed !== false ? " checked" : ""}> <span><b>Show the achievement feed</b><br><span class="small muted">Your friends' unlocks, masteries and beaten games, on the Friends tab. Only changes what you see.</span></span></label></div>`;
}
function raWireAccount() {
  const again = async () => { await load(); const c = $("#raCard"); if (c) { c.outerHTML = raAccountCard(); raWireAccount(); } };
  if ($("#raLink")) $("#raLink").onclick = async e => {
    busy(e.target, true);
    try { await post("/api/ra/link", { user: $("#raUser").value, key: $("#raKey").value }); toast("RetroAchievements linked: your achievements arrive in a minute"); await again(); raLoadTiles(); }
    catch (er) { toast(er.message); busy(e.target, false); }
  };
  if ($("#raCheck")) $("#raCheck").onclick = async () => { try { await post("/api/ra/check", {}); toast("Checking RetroAchievements now"); } catch (er) { toast(er.message); } };
  if ($("#raUnlink")) $("#raUnlink").onclick = async () => { try { await post("/api/ra/unlink", {}); toast("RetroAchievements unlinked: your key and stored progress are deleted"); await again(); raLoadTiles(); } catch (er) { toast(er.message); } };
  if ($("#raFeedOn")) $("#raFeedOn").onchange = e => raSetFeed(e.target.checked);
  if ($("#raConn")) $("#raConn").onclick = async e => {
    const pw = $("#raPw"); busy(e.target, true);
    try { await post("/api/ra/connect", { password: pw.value }); pw.value = ""; toast("Signed in: your devices can now sign their emulators in"); await again(); }
    catch (er) { pw.value = ""; toast(er.message); busy(e.target, false); }
  };
  if ($("#raConnClear")) $("#raConnClear").onclick = async () => { try { await post("/api/ra/connect", { clear: true }); toast("Emulator login forgotten"); await again(); } catch (er) { toast(er.message); } };
  document.querySelectorAll("[data-rahc]").forEach(b => b.onclick = async () => { try { await post("/api/ra/hardcore", { value: b.dataset.rahc }); toast(b.dataset.rahc === "leave" ? "Each emulator keeps its own hardcore setting" : "Hardcore " + b.dataset.rahc + " for every emulator, next time they're signed in"); await again(); } catch (er) { toast(er.message); } });
  if ($("#raShare")) $("#raShare").onchange = async e => { try { await post("/api/ra/sharing", { on: e.target.checked }); await again(); } catch (er) { toast(er.message); } };
}
function raUserLine(u) {
  const r = u.ra || {};
  return `<div class="devrow" style="padding:9px 12px"><span class="ra-gold">${raT(16)}</span><div class="grow"><b>RetroAchievements</b><small class="${r.status === "refused" ? "" : "muted"}" style="${r.status === "refused" ? "color:var(--bad-ink)" : ""}">${!r.linked ? "Not linked" : r.status === "refused" ? `Key refused: ${esc(u.name)} needs to link again` : `Linked as ${esc(r.user)}${r.share ? " · shared with friends" : " · not shared"}${r.checked ? " · checked " + esc(raAgo(r.checked)) : ""}`}</small></div></div>`;
}

/* ---------- clicks ---------- */
function raWire(root) {
  root.querySelectorAll("[data-ralink]").forEach(b => b.onclick = () => accountDialog());
  root.querySelectorAll("[data-raback]").forEach(b => b.onclick = () => setTab("friends"));
  root.querySelectorAll("[data-raf]").forEach(b => b.onclick = () => { RV.filter = b.dataset.raf; RV.mode === "review" ? raReview($("#achView")) : RV.mode === "compare" ? raCompare($("#achView")) : raDrawPage($("#achView")); });
  root.querySelectorAll("[data-racon]").forEach(b => b.onclick = () => { RV.con = RV.con === b.dataset.racon ? "" : b.dataset.racon; raDrawPage($("#achView")); });
  root.querySelectorAll("[data-raopen]").forEach(b => b.onclick = () => { const v = b.dataset.raopen, id = /^\d+$/.test(v) ? Number(v) : v; RV.open = RV.open === id ? null : id; raDrawPage($("#achView")); });
  root.querySelectorAll("[data-racg]").forEach(b => b.onclick = () => raOpen({ mode: "cgame", other: RV.other, game: Number(b.dataset.racg), gfilter: "all" }));
  root.querySelectorAll("[data-ragf]").forEach(b => b.onclick = () => { RV.gfilter = b.dataset.ragf; raCompare($("#achView")); });
  root.querySelectorAll("[data-racompare]").forEach(b => b.onclick = () => b.dataset.racgAfter ? raOpen({ mode: "cgame", other: b.dataset.racompare, game: Number(b.dataset.racgAfter), gfilter: "all" }) : raOpen({ mode: "compare", other: b.dataset.racompare, filter: "both" }));
  root.querySelectorAll("[data-raperson]").forEach(b => b.onclick = () => raOpen({ mode: "person", person: b.dataset.raperson }));
  root.querySelectorAll("[data-ratf]").forEach(b => b.onclick = () => { raDrawTab.f = b.dataset.ratf; raDrawTab($("#raTab"), raTab.data); });
  root.querySelectorAll("[data-rafix]").forEach(b => b.onclick = () => raFixDialog());
  root.querySelectorAll("[data-rasort]").forEach(b => b.onclick = () => { raSort = b.dataset.rasort; localStore("raSort", raSort); raDrawTab($("#raTab"), raTab.data); });
  root.querySelectorAll("[data-rareview]").forEach(b => b.onclick = () => raOpen({ mode: "review", filter: "name" }));
  root.querySelectorAll("[data-rafeedon]").forEach(b => b.onclick = () => raSetFeed(b.dataset.rafeedon === "1"));
  root.querySelectorAll("[data-rayear]").forEach(b => b.onclick = () => raOpen({ mode: "year" }));
}
document.addEventListener("click", e => {
});
setInterval(() => { if (document.visibilityState === "visible" && S) raLoadTiles(); }, 60000);

/* ---------- the admin's matching check: every guess, missing set, hack and hand-set match in one list ---------- */
async function raReview(box) {
  if (!RV.data) box.innerHTML = `<div class="vhead"><div><h1>Check every game's match</h1></div></div>${raSkel(6, 64)}`;
  try { const r = await fetch("/api/ra/review"), j = await r.json(); if (!r.ok || j.error) throw new Error(j.error || r.statusText); RV.data = j; }
  catch (e) { box.innerHTML = `<div class="banner bad">${esc(e.message)}</div>`; return; }
  const rows = RV.data.rows, q = raQ(), kinds = [["name", "Matched by name"], ["none", "No set"], ["hack", "ROM hacks"], ["manual", "Set by hand"], ["all", "All"]];
  const pass = r => (RV.filter === "all" || (RV.filter === "hack" ? r.hack : r.how === RV.filter)) && (!q || hasQ(r.name, q) || hasQ((r.title || ""), q));
  const n = k => rows.filter(r => k === "all" || (k === "hack" ? r.hack : r.how === k)).length;
  const how = { name: ["warn", "By name"], none: ["", "No set"], manual: ["acc", "By hand"], waiting: ["", "Not matched yet"], file: ["ok", "By file"] };
  const list = rows.filter(pass);
  box.innerHTML = `<button class="back" data-raback-mine>${ic(I.back, 14)}Achievements</button>
    <div class="vhead"><div><h1>Check every game's match</h1><p>Library games RetroAchievements covers whose match is a guess, missing, a ROM hack or set by hand. Fix what's wrong; "Looks right" keeps a name match for good.</p></div></div>
    <div class="ra-filters">${kinds.map(([k, t]) => `<button class="chip ${RV.filter === k ? "on" : ""}" data-raf="${k}">${t} <small>${n(k)}</small></button>`).join("")}</div>
    <div class="ra-glist">${list.map(r => { const sx = lsysSafe(r.system) || { short: r.system };
      return `<div class="ra-rev">${r.icon ? raIcon(r.icon, 44) : `<span class="ra-gi" style="width:44px;height:44px"></span>`}<span class="t"><b>${esc(r.name)}</b><small>${esc(sx.short || sx.name || r.system)}${r.copies > 1 ? ` · ${r.copies} copies` : ""}${r.hack ? " · ROM hack" : ""}</small></span>
        <span class="m"><span class="tag ${(how[r.how] || ["", ""])[0]}">${(how[r.how] || ["", r.how])[1]}</span> ${r.title ? `<span class="small">→ ${esc(r.title)}${r.total ? ` · ${r.total} achievements` : ""}</span>` : `<span class="small muted">no RetroAchievements game</span>`}</span>
        <span class="row" style="gap:6px">${r.how === "name" ? `<button class="btn sm" type="button" data-raok="${esc(r.gid)}" data-raid="${r.raId}">Looks right</button>` : ""}<button class="btn sm" type="button" data-rafixg="${esc(r.gid)}">Fix</button><button class="btn sm soft" type="button" data-grp="${esc(r.gid)}">Open</button></span></div>`; }).join("") || `<div class="card pad muted" style="text-align:center">Nothing to check here.</div>`}</div>`;
  raWire(box);
  box.querySelectorAll("[data-raback-mine]").forEach(b => b.onclick = () => raOpen({ mode: "mine" }));
  box.querySelectorAll("[data-raok]").forEach(b => b.onclick = async () => { try { await post("/api/ra/map", { target: b.dataset.raok, ra: Number(b.dataset.raid) }); toast("Kept: set by hand now"); RV.data = null; raReview(box); raLoadTiles(); } catch (e) { toast(e.message); } });
  box.querySelectorAll("[data-rafixg]").forEach(b => b.onclick = () => { const r = rows.find(x => x.gid === b.dataset.rafixg);
    raFixDialog({ target: r.gid, gid: r.gid, raId: r.raId, title: r.title, name: r.name, system: r.system, then: () => { RV.data = null; raReview(box); } }); });
}

/* ---------- the year in review: 30 December to 5 January, a banner on the home page and its own page ---------- */
const RA_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const raDay = d => { if (!d) return ""; const [y, m, dd] = d.split("-").map(Number); return `${dd} ${RA_MONTHS[m - 1]}`; };
function raYearBanner() {   // the hub says when (its own clock): only while the year in review shows, and until it's closed
  const v = $("#savesView"), m = raMe(), y = m.linked && m.review;
  if (!v) return;
  v.querySelectorAll(".ra-yban").forEach(e => { if (!y || e.dataset.year !== String(y)) e.remove(); });
  if (!y || localStore("raYearHide") === String(y) || v.querySelector(".ra-yban")) return;
  const b = document.createElement("div");
  b.className = "ra-yban"; b.dataset.year = y;
  b.innerHTML = `<div class="ra-yglow" aria-hidden="true"></div><span class="ra-yico">${raT(26)}</span>
    <div class="grow"><div class="eyebrow">RetroAchievements</div><b>Your ${y} in achievements is here</b><small>Your points, top game, rarest unlock, longest streak, and how you did against your friends.</small></div>
    <div class="row" style="gap:8px"><button class="btn primary" type="button" data-rayear="1">See your year</button><button class="ib" type="button" data-rayearhide aria-label="Hide until next year" title="Hide until next year">${ic(I.x || I.close, 16)}</button></div>`;
  v.prepend(b);
  b.querySelector("[data-rayear]").onclick = () => raOpen({ mode: "year" });
  b.querySelector("[data-rayearhide]").onclick = () => { localStore("raYearHide", String(y)); b.remove(); };
}
async function raYear(box, tries = 0) {
  if (!RV.data || RV.data.year == null) box.innerHTML = `<div class="vhead"><div><h1>Your year in achievements</h1></div></div>${raSkel(3, 120)}`;
  let j;
  try { const r = await fetch("/api/ra/year"); j = await r.json(); if (!r.ok || j.error) throw new Error(j.error || r.statusText); }
  catch (e) { box.innerHTML = `<div class="banner bad">Can't load your year: ${esc(e.message)}</div>`; return; }
  if (tab !== "ach" || RV.mode !== "year") return;
  RV.data = j;
  const back = `<button class="back" data-raback-mine>${ic(I.back, 14)}Achievements</button>`;
  if (!j.open) { box.innerHTML = back + `<div class="card pad muted" style="margin-top:16px">Your year in achievements shows from 30 December to 5 January.</div>`; return raYearWire(box); }
  if (!j.linked) { box.innerHTML = back + raSignin("Sign in to RetroAchievements", `Your ${j.year} in achievements needs your account linked.`); return raYearWire(box); }
  const s = j.me;
  if (!s) {
    box.innerHTML = back + `<div class="ra-yhero"><div class="eyebrow">RetroAchievements</div><h1>Your ${j.year} in achievements</h1><p>Adding up your year… this takes a minute the first time.</p></div>${raSkel(3, 120)}`;
    if (tries < 40) setTimeout(() => { if (tab === "ach" && RV.mode === "year") raYear(box, tries + 1); }, 4000);
    return raYearWire(box);
  }
  const me = ME && ME.id, rank = j.people.findIndex(p => p.who === me) + 1, top = s.topGame, rare = s.rarest, mx = Math.max(1, ...s.months);
  const big = (n, t) => `<div class="ra-ybig"><b>${raN(n)}</b><span>${t}</span></div>`;
  const grp = top && L && L.groups ? Object.values(L.groups).find(g => g.name && raQkey(g.name) === raQkey(top.title)) : null;
  box.innerHTML = back + `
    <div class="ra-yhero"><div class="ra-yglow" aria-hidden="true"></div><div class="eyebrow">RetroAchievements · ${esc(raMe().user || "")}</div>
      <h1>Your ${j.year} in achievements</h1>
      <p>${s.unlocks ? `${raN(s.unlocks)} achievement${s.unlocks === 1 ? "" : "s"} in ${raN(s.games)} game${s.games === 1 ? "" : "s"}${j.people.length > 1 ? `, ${rank === 1 ? "the most points of anyone" : "number " + rank + " of " + j.people.length + " on points"}` : ""}.` : `No achievements in ${j.year} yet. There's still time!`}</p>
      <div class="ra-ybigs">${big(s.points, "points")}${big(s.unlocks, "unlocks")}${big(s.hardcore, "in hardcore")}${big(s.mastered.length, "mastered")}${big(s.beaten.length, "beaten")}${big(s.retro, "RetroPoints")}</div></div>
    ${s.unlocks ? `<div class="ra-ygrid">
      ${top ? `<div class="ra-ycard wide"><div class="eyebrow">Your top game</div><div class="row" style="gap:14px;align-items:center">${grp && grp.cover ? `<img class="ra-ycov" src="${esc(grp.cover.s || grp.cover.l)}" alt="">` : raIcon(top.icon, 72)}
        <div class="grow"><b class="ra-yt">${esc(top.title)}</b><small>${esc(top.console)} · ${raN(top.unlocks)} unlocks · ${raN(top.points)} points</small></div></div></div>` : ""}
      ${rare ? `<div class="ra-ycard"><div class="eyebrow">Your rarest unlock</div><div class="row" style="gap:12px;align-items:center">${raBadge(rare, true, 56)}<div class="grow"><b>${esc(rare.title)}</b><small>${esc(rare.game)}${rare.rarity != null ? ` · only ${rare.rarity < 10 ? rare.rarity.toFixed(1) : Math.round(rare.rarity)}% of players` : ""} · ${esc(raWhen(rare.earned).split(",")[0])}</small></div></div></div>` : ""}
      ${s.streak ? `<div class="ra-ycard"><div class="eyebrow">Longest streak</div><b class="ra-yt">${s.streak.days} day${s.streak.days === 1 ? "" : "s"} in a row</b><small>${s.streak.days > 1 ? `${raDay(s.streak.from)} to ${raDay(s.streak.to)}` : raDay(s.streak.from)}${s.busiest ? ` · busiest day ${raDay(s.busiest.day)} (${s.busiest.unlocks} unlocks)` : ""}</small></div>` : ""}
      <div class="ra-ycard wide"><div class="eyebrow">Month by month</div><div class="ra-ymonths">${s.months.map((n, i) => `<div title="${RA_MONTHS[i]}: ${n} unlock${n === 1 ? "" : "s"}"><i style="height:${Math.round(100 * n / mx)}%"></i><span>${RA_MONTHS[i][0]}</span></div>`).join("")}</div></div>
      ${s.consoles.length ? `<div class="ra-ycard"><div class="eyebrow">Favourite consoles</div>${s.consoles.map((c, i) => `<div class="ra-ycon"><b>${i + 1}</b><span class="grow">${esc(c.console)}</span><small>${raN(c.unlocks)}</small></div>`).join("")}</div>` : ""}
      ${s.first ? `<div class="ra-ycard"><div class="eyebrow">First and last</div><div class="ra-yfl">${raBadge(s.first, true, 40)}<span><b>${esc(s.first.title)}</b><small>${esc(s.first.game)} · ${esc(raWhen(s.first.earned).split(",")[0])}</small></span></div>
        ${s.last && s.last.earned !== s.first.earned ? `<div class="ra-yfl">${raBadge(s.last, true, 40)}<span><b>${esc(s.last.title)}</b><small>${esc(s.last.game)} · ${esc(raWhen(s.last.earned).split(",")[0])}</small></span></div>` : ""}</div>` : ""}
      </div>` : ""}
    ${s.mastered.length || s.beaten.length ? `<section class="block"><h2 class="sec">Finished in ${j.year} <small class="muted">${s.mastered.length} mastered · ${s.beaten.length} beaten</small></h2>
      <div class="ra-shelf">${s.mastered.map(a => ({ ...a, kind: "mastered" })).concat(s.beaten.map(a => ({ ...a, kind: "beaten" }))).map(a => `<span class="ra-aw ${a.kind}" title="${esc(a.title)}: ${a.kind}${a.at ? " · " + esc(raWhen(a.at).split(",")[0]) : ""}">${raIcon(a.icon, 64)}<span>${a.kind === "mastered" ? raT(11) : RA_FLAG}</span></span>`).join("")}</div></section>` : ""}
    ${j.people.length > 1 ? `<section class="block"><h2 class="sec">You and your friends</h2><div class="ra-ytable">${j.people.map((p, i) => { const fr = p.who === me ? ME : (FR || []).find(x => x.id === p.who) || { name: p.name };
      return `<div class="r${p.who === me ? " me" : ""}"><span class="rk">${i + 1}</span>${avatar(fr)}<span class="grow"><b>${esc(p.name)}</b><small>${p.topGame ? "Top game: " + esc(p.topGame.title) : "No unlocks yet"}</small></span>
        <span class="st"><b>${raN(p.points)}</b><small>points</small></span><span class="st"><b>${raN(p.unlocks)}</b><small>unlocks</small></span><span class="st hide-sm"><b>${p.mastered}</b><small>mastered</small></span><span class="st hide-sm"><b>${p.streak}</b><small>day streak</small></span></div>`; }).join("")}</div>
      ${j.people.length < 2 ? "" : `<p class="small muted">Friends who hide their achievements aren't shown.</p>`}</section>` : ""}`;
  raYearWire(box);
}
const raQkey = n => String(n || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
function raYearWire(box) { raWire(box); box.querySelectorAll("[data-raback-mine]").forEach(b => b.onclick = () => raOpen({ mode: "mine" })); }

/* ---------- the friends' achievement feed (each person can hide it for themselves) ---------- */
async function raLoadFeed() {
  const box = $("#raFeed"); if (!box) return;
  let j;
  try { const r = await fetch("/api/ra/feed"); j = await r.json(); if (!r.ok || j.error) throw new Error(j.error || r.statusText); }
  catch (e) { box.innerHTML = ""; return; }
  if (!j.on) { box.innerHTML = `<button class="linkbtn small" type="button" data-rafeedon="1">${raT(13)} Show the achievement feed</button>`; return raWire(box); }
  const who = id => id === (ME && ME.id) ? ME : (FR || []).find(f => f.id === id) || { name: "?" };
  const line = x => x.kind === "unlock" ? `unlocked <b>${esc(x.title)}</b> in ${esc(x.game)}${x.hardcore ? ' <span class="ra-hc">Hardcore</span>' : ""}`
    : x.kind === "mastered" ? `mastered <b>${esc(x.game)}</b>` : x.kind === "passed" ? `passed you in <b>${esc(x.game)}</b>: ${x.theirs} vs your ${x.mine} of ${x.total}` : `beat <b>${esc(x.game)}</b>`;
  const recap = (j.recap || []).length ? `<div class="ra-recap"><span class="eyebrow muted">This week</span>${j.recap.map(r => `<span class="c">${avatar(who(r.who))}<span><b>${esc(r.name)}</b><small>${r.unlocks}${r.more ? "+" : ""} unlock${r.unlocks === 1 ? "" : "s"} · ${raN(r.points)} pts${r.beaten ? ` · ${r.beaten} beaten` : ""}${r.mastered ? ` · ${r.mastered} mastered` : ""}</small></span></span>`).join("")}</div>` : "";
  const items = j.items.slice(0, raLoadFeed.more ? 40 : 8);
  box.innerHTML = `<div class="libhead"><h2 class="sec" style="margin:0">Achievement feed</h2><button class="btn sm" type="button" data-rafeedon="0">Hide feed</button></div>
    ${recap}${items.length ? `<div class="ra-feedlist">${items.map(x => `<div class="ra-fi${x.kind === "passed" ? " passed" : ""}">${avatar(who(x.who))}${x.kind === "unlock" ? raBadge(x, true, 40) : raIcon(x.icon, 40)}
      <span class="grow"><span>${x.who === (ME && ME.id) ? "You" : esc(x.name)} ${line(x)}</span><small class="muted">${esc(x.console || "")}${x.at ? (x.console ? " · " : "") + esc(raAgo(x.at)) : ""}${x.kind === "unlock" ? ` · ${x.points} pts` : ""}</small></span>
      ${x.kind === "passed" ? `<span class="tag warn">Passed you</span>` : x.kind !== "unlock" ? `<span class="tag ${x.kind === "mastered" ? "ra-tag" : "ra-beat"}">${x.kind === "mastered" ? raT(12) + " Mastered" : RA_FLAG + " Beaten"}</span>` : ""}</div>`).join("")}</div>
      ${j.items.length > 8 && !raLoadFeed.more ? `<button class="linkbtn small" type="button" id="raFeedMore">Show more</button>` : ""}`
    : `<div class="card pad small muted">Nothing yet: unlocks by you and your friends show here once someone has linked RetroAchievements.</div>`}`;
  raWire(box);
  if ($("#raFeedMore")) $("#raFeedMore").onclick = () => { raLoadFeed.more = true; raLoadFeed(); };
}
async function raSetFeed(on) {
  try { await post("/api/ra/feed", { on }); toast(on ? "Achievement feed on" : "Achievement feed hidden (turn it back on here or in Your account)"); await load(); raLoadFeed(); const c = $("#raCard"); if (c) { c.outerHTML = raAccountCard(); raWireAccount(); } }
  catch (e) { toast(e.message); }
}

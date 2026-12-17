r"""Retro Cloud Switch bridge: Ryujinx on your PC <-> Eden on Android (runs on the hub).

Both emulators keep a game's save as a folder of plain files, the same files in both, only in different places:

  Ryujinx  CloudSaves\Switch (Ryujinx)\save\<16-hex index>\0\...   (Ryujinx's bis\user folder)
           0\ is the committed save, 1\ the working copy (Ryujinx copies 0\ over 1\ when it opens the save). Beside them
           ExtraData0/1 say whose save it is: title ID (u64, little-endian) at 0, user ID at 8, type at 0x20
           (1 = a player's save, 2 = BCAT, 3 = the console's own "device" save).
  Eden     CloudSaves\Switch (Eden)\user\save\0000000000000000\<player id, 32 hex>\<TITLE ID>\...   (Eden's save folder)
           a device save under the all-zero player; newer Eden builds use user\save\account\<uuid>\<TITLE ID>\0\ and
           user\save\device\<TITLE ID>\0\ instead, when those exist.

Ryujinx only opens a save folder its own index knows (bis\system\save\imkvdb.arc, which isn't synced), so this bridge
never makes a numbered folder: a save goes from Eden to the PC only into a folder Ryujinx already made, by starting
the game once on the PC. Eden makes its player folder with a random ID, so a save goes to Eden only once Eden has a
player folder, and into the person's main player (the one with the most saves when first seen, then remembered).
Every Eden device makes its own random player, but they're all the same person: each other player in the person's
Eden folder (a new handheld, a reinstalled Eden) is given the main player's saves, and a save made under it goes to
the main player and on from there to Ryujinx (align_players).

Same rules as BridgeCore.ps1: content decides (a hash of the save's files); one side changed -> copied across; a side
that went back to a save we already moved past is a stale write-back and is rejected (the current save goes back over
it); both changed, or two different saves meeting for the first time -> HELD: nothing is overwritten and the dashboard
shows both (CloudSaves\_conflicts\held) for the user to choose. Their choice is written into the Eden folder with a
marker in CloudSaves\_conflicts\chosen\switch-eden and wins. Whatever is overwritten is zipped into
CloudSaves\_backups\Switch first. Everyone's saves are looked after the same way, each in their own folders
(dashboard\data\spaces.json), and never mixed.
"""
import hashlib
import io
import json
import os
import re
import struct
import sys
import time
import urllib.request
import zipfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
# This hub's settings (dashboard/config.json with the setup wizard's answers on top): where saves, backups and games are.
# The bridge sits beside the dashboard folder on an installed hub, two folders below it in the repo.
for _d in (os.path.join(HERE, "dashboard"), os.path.join(HERE, "..", "..", "dashboard")):
    if os.path.isfile(os.path.join(_d, "hubsettings.py")):
        sys.path.insert(0, _d)
        break
import hubsettings   # noqa: E402
HUB = hubsettings.load(hubsettings.dashboard_dir(HERE))
BRIDGE_ID = "switch-eden"
CFG = {
    "nas": os.environ.get("RCSW_NAS", hubsettings.saves_root(HUB)),
    "state": os.environ.get("RCSW_STATE", os.path.join(HERE, "SwitchEdenBridge.state.json")),
    "log": os.environ.get("RCSW_LOG", os.path.join(HERE, "SwitchEdenBridge.log")),
    "dashboard": os.environ.get("RCSW_DASHBOARD", hubsettings.dashboard_url(HUB)),
    "spaces": os.environ.get("RCSW_SPACES", os.path.join(HERE, "dashboard", "data", "spaces.json")),
    "syncthing": os.environ.get("RCSW_SYNCTHING", hubsettings.syncthing_url(HUB)),
    "syncthing_config": os.environ.get("RCSW_SYNCTHING_CONFIG", hubsettings.syncthing_config(HUB)),
    "interval": float(os.environ.get("RCSW_INTERVAL", "20")),
    "settle": float(os.environ.get("RCSW_SETTLE", "3")),     # a save changed this recently may still be being written
    "missing": float(os.environ.get("RCSW_MISSING", "5")),   # a save must look missing this long before it's made
    "once": os.environ.get("RCSW_ONCE") == "1",
}
RYUJINX = ("Switch (Ryujinx)", "switch-ryujinx")   # NAS folder, Syncthing folder id
EDEN = ("Switch (Eden)", "switch-eden")
BACKUPS = "Switch"
KEEP_BACKUPS = 25
HIST = 12
SWEEP = 1800   # an unchanged pair is still read and compared this often
ZERO = "0" * 32
SYSTEM_TITLE = re.compile(r"^010000000000[0-9A-F]{4}$")   # the HOME Menu, applets, system data: not games
HEX16, HEX32 = re.compile(r"^[0-9A-Fa-f]{16}$"), re.compile(r"^[0-9A-Fa-f]{32}$")
KINDS = {1: "user", 3: "device"}   # SaveDataType in ExtraData; BCAT and the rest aren't game saves
MISSING = {}   # key -> when its other half was first seen missing
LAST_BEAT = [0.0]
LOCK = []   # this copy's single-instance lock, held while it runs


class Unreadable(Exception):
    """A folder couldn't be listed or read (the hub dropping out): never the same as an empty one."""


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    try:
        with open(CFG["log"], "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if os.path.getsize(CFG["log"]) > 1 << 20:
            os.replace(CFG["log"], CFG["log"] + ".old")
    except OSError:
        pass


def load_state():
    """A damaged state file (a power cut in the middle of writing it) is read from its .bak copy."""
    for p in (CFG["state"], CFG["state"] + ".bak"):
        try:
            with open(p, encoding="utf-8-sig") as f:
                st = json.load(f)
            if p != CFG["state"]:
                log("the state file was damaged: carried on from its .bak copy")
            return st
        except FileNotFoundError:
            break
        except (OSError, ValueError):
            continue
    return {}


def save_state(st):
    """Flushed to disk in full before it takes the file's place (a power cut can't leave it damaged), then the same
    again as .bak, for load_state if the file is ever damaged all the same."""
    text = json.dumps(st, indent=1)
    for path in (CFG["state"], CFG["state"] + ".bak"):
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".tmp", path)


def post(path, body):
    if not CFG["dashboard"]:
        return
    try:
        req = urllib.request.Request(CFG["dashboard"] + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-RetroCloud": "1"}, method="POST")
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass


def post_event(folder, match, text):
    """A line in the game's save history on the dashboard."""
    post("/api/event", {"folder": folder, "match": match.lower(), "kind": "bridge", "text": text})


def heartbeat(detail):
    if time.time() - LAST_BEAT[0] < 50:
        return
    LAST_BEAT[0] = time.time()
    post("/api/heartbeat", {"id": BRIDGE_ID, "detail": detail})


ST_KEY = {}   # Syncthing's API key, read from config.xml once: opening it on every call can stop Syncthing saving it
SYNC_STATE = {}   # Syncthing folder id -> (when asked, its state): asked at most every 10 s


def api_key():
    import xml.etree.ElementTree as ET
    return ST_KEY.get("key") or ST_KEY.setdefault("key", ET.parse(CFG["syncthing_config"]).getroot().find("gui/apikey").text)


def syncthing_scan(folder):
    """The hub's folders only rescan hourly: tell Syncthing about what was just written so it goes out now."""
    try:
        req = urllib.request.Request(f"{CFG['syncthing']}/rest/db/scan?folder={folder}", method="POST", headers={"X-API-Key": api_key()})
        urllib.request.urlopen(req, timeout=8).read()
    except Exception:
        pass


def syncthing_busy(folder):
    """Is Syncthing still bringing files into this folder? A save folder arrives a file at a time, each keeping its
    device's own file time, so the settle time can't tell a half-delivered save from a whole one: Syncthing can."""
    t, state = SYNC_STATE.get(folder, (0, None))
    if time.time() - t > 10:
        try:
            req = urllib.request.Request(f"{CFG['syncthing']}/rest/db/status?folder={folder}", headers={"X-API-Key": api_key()})
            state = json.loads(urllib.request.urlopen(req, timeout=5).read()).get("state")
        except Exception:
            state = None   # can't ask: the files' own signs (Syncthing's temp files, the settle time) still count
        SYNC_STATE[folder] = (time.time(), state)
    return state in ("syncing", "sync-preparing", "sync-waiting")


def delivering(*dirs):
    """A Syncthing temp file in a save folder: one of its files is arriving right now."""
    for d in dirs:
        for _, _, names in os.walk(d) if d and os.path.isdir(d) else []:
            if any(n.startswith(("~syncthing~", ".syncthing.")) for n in names):
                return True
    return False


def redate_future(key, entries):
    """A file dated in the future (a device whose clock is wrong) would look "still being written" for ever and never
    sync: it's re-dated to now, and the save is looked at once it has settled."""
    now, done = time.time(), False
    for _, full, s in entries or []:
        if s.st_mtime - now > 120:
            os.utime(full, (now, now))
            done = True
    if done:
        log(f"{key} : a file was dated in the future: re-dated to now")
    return done


# ---- the save folders themselves
def ignored(rel):
    """Not part of a save: Ryujinx's lock and ExtraData, Syncthing's temp files and conflict copies, our own temp files."""
    parts = rel.split("/")
    name = parts[-1]
    return (name == ".lock" or name.startswith("ExtraData") or ".stfolder" in parts or ".stversions" in parts
            or name.startswith(("~syncthing~", ".syncthing.")) or ".sync-conflict-" in name
            or name.endswith((".bridge-tmp", ".restore-tmp")))


def walk(d):
    """[(rel, full path, stat)] of a save folder's files, or None if the folder isn't there."""
    if not os.path.isdir(d):
        return None
    out = []

    def failed(err):   # os.walk skips folders it can't read without a word; a save that only looks empty must never win
        raise Unreadable(f"couldn't read {d} ({err})")

    for root, _, names in os.walk(d, onerror=failed):
        for fn in names:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, d).replace("\\", "/")
            if not ignored(rel):
                try:
                    out.append((rel, full, os.stat(full)))
                except OSError as ex:
                    raise Unreadable(f"couldn't read {full} ({ex})")
    return sorted(out)


def sig_of(entries):
    return "|".join(f"{rel}:{s.st_size}:{s.st_mtime_ns}" for rel, _, s in entries or [])


def read_files(entries):
    out = {}
    for rel, full, _ in entries or []:
        try:
            with open(full, "rb") as f:
                out[rel] = f.read()
        except OSError as ex:
            raise Unreadable(f"couldn't read {full} ({ex})")
    return out


def set_hash(files):
    """Hash of a whole-folder save, the same way the dashboard and the 3DS bridge make it."""
    h = hashlib.md5()
    for rel in sorted(files):
        h.update(rel.encode("utf-8") + b"\0" + hashlib.md5(files[rel]).hexdigest().encode() + b"\n")
    return h.hexdigest().upper()


BUSY_TRIES, BUSY_WAIT = 12, 0.5   # a file another program has open (Syncthing hashing it) is tried again this often


def write_tree(d, files, stamps):
    """Make folder d hold exactly these files (anything that isn't part of a save is left alone). Every new file goes in
    first, each one flushed to disk and swapped in whole; only then do files the save no longer has go, so a write cut
    short leaves every file of the save there (the next pass finishes it) rather than a save with files missing."""
    os.makedirs(d, exist_ok=True)
    for rel, b in files.items():
        full = os.path.join(d, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        tmp = full + ".bridge-tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(b)
                f.flush()
                os.fsync(f.fileno())
            if stamps.get(rel):
                os.utime(tmp, (stamps[rel], stamps[rel]))
            for attempt in range(BUSY_TRIES):
                try:
                    os.replace(tmp, full)
                    break
                except OSError:
                    if attempt == BUSY_TRIES - 1:
                        raise
                    time.sleep(BUSY_WAIT)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    for rel, full, _ in walk(d) or []:
        if rel not in files:
            os.remove(full)
    for root, dirs, names in os.walk(d, topdown=False):   # folders a removed file leaves empty
        if root != d and not dirs and not names:
            try:
                os.rmdir(root)
            except OSError:
                pass


def zip_set(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in sorted(files):
            z.writestr(rel, files[rel])
    return buf.getvalue()


def backup_zip(sp, stem, files, tag):
    """A save about to be overwritten, zipped into the person's backups first."""
    d = sp["backups"]
    os.makedirs(d, exist_ok=True)
    ts = f"{datetime.now():%Y%m%d-%H%M%S}"
    dest, n = os.path.join(d, f"{stem}~{ts}~{tag}.zip"), 2
    while os.path.exists(dest):   # never over an earlier backup
        dest, n = os.path.join(d, f"{stem}~{ts}~{tag}-{n}.zip"), n + 1
    with open(dest + ".part", "wb") as f:   # renamed once whole: a backup cut short never looks like one
        f.write(zip_set(files))
        f.flush()
        os.fsync(f.fileno())
    os.replace(dest + ".part", dest)
    # newest first by the time in their names (a file's own time can come from a device with a wrong clock)
    olds = sorted((x for x in os.scandir(d) if x.name.startswith(stem + "~") and x.name.endswith(".zip")),
                  key=lambda x: (x.name[len(stem) + 1:len(stem) + 16], x.stat().st_mtime), reverse=True)
    for x in olds[KEEP_BACKUPS:]:
        try:
            os.remove(x.path)
        except OSError:
            pass


# ---- conflicts the user settles on the dashboard (same files as BridgeCore.ps1)
def path_id(text):
    return hashlib.md5(text.lower().replace("/", "\\").encode("utf-8")).hexdigest().upper()


def chosen_file(sp, path):
    return os.path.join(sp["conflicts"], "chosen", BRIDGE_ID, path_id(path) + ".json")


def is_chosen(sp, path, h):
    try:
        with open(chosen_file(sp, path), encoding="utf-8-sig") as f:
            return (json.load(f).get("md5") or "").upper() == h
    except (OSError, ValueError):
        return False


def clear_chosen(sp, path):
    try:
        os.remove(chosen_file(sp, path))
    except OSError:
        pass


def held_file(sp, key):
    return os.path.join(sp["conflicts"], "held", f"{BRIDGE_ID}-{path_id(key)[:16]}.json")


def clear_held(sp, key, e):
    hf = held_file(sp, key)
    d, stem = os.path.dirname(hf), os.path.splitext(os.path.basename(hf))[0]
    if os.path.exists(hf):
        log(f"{key} : conflict settled")
    for f in [hf] + ([os.path.join(d, x) for x in os.listdir(d) if x.startswith(stem + ".")] if os.path.isdir(d) else []):
        try:
            os.remove(f)
        except OSError:
            pass
    for k in ("held", "heldsig", "heldlogged"):
        e.pop(k, None)


def set_base(e, h):
    if e.get("base") == h:
        return
    if e.get("base"):
        e["hist"] = [e["base"]] + [x for x in e.get("hist", []) if x not in (h, e["base"])][:HIST - 1]
    e["base"] = h


# ---- whose folders: the admin's, then everyone the dashboard lists in spaces.json
def space(uid, root):
    sfx = f"@{uid}" if uid else ""
    return {"id": uid, "prefix": f"{uid}|" if uid else "", "root": root,
            "ryujinx": os.path.join(root, RYUJINX[0]), "eden": os.path.join(root, EDEN[0]),
            "ryujinx_folder": RYUJINX[1] + sfx, "eden_folder": EDEN[1] + sfx,
            "backups": os.path.join(root, "_backups", BACKUPS), "conflicts": os.path.join(root, "_conflicts")}


def get_spaces():
    out = [space("", CFG["nas"])]
    try:
        with open(CFG["spaces"], encoding="utf-8-sig") as f:
            listed = json.load(f).get("spaces") or []
    except (OSError, ValueError, AttributeError):
        return out   # no list (or a broken one): the admin's saves only
    for sp in listed if isinstance(listed, list) else []:
        if isinstance(sp, dict) and re.match(r"^[a-z0-9]+$", str(sp.get("id", ""))) and sp.get("root"):
            out.append(space(sp["id"], str(sp["root"]).rstrip("\\/")))
    return out


# ---- what each side has
def read_extra(d):
    """(title ID, user ID, type) from a Ryujinx save folder's ExtraData, or None."""
    for fn in ("ExtraData0", "ExtraData1"):
        try:
            with open(os.path.join(d, fn), "rb") as f:
                b = f.read(0x40)
        except OSError:
            continue
        if len(b) >= 0x21:
            return f"{struct.unpack_from('<Q', b, 0)[0]:016X}", b[8:24].hex(), b[0x20]
    return None


def ryujinx_titles(root):
    """{(title ID, "user"|"device"): numbered folder} for the saves Ryujinx made. A player's saves are the main
    Ryujinx user's (the one with the most): another Ryujinx user's save of the same game isn't paired."""
    sd = os.path.join(root, "save")
    if not os.path.isdir(sd):
        return {}
    try:
        names = os.listdir(sd)
    except OSError as ex:
        raise Unreadable(f"couldn't list {sd} ({ex})")
    found = []
    for n in sorted(names):
        d = os.path.join(sd, n)
        if not HEX16.match(n) or not os.path.isdir(d):
            continue
        x = read_extra(d)
        if x and x[2] in KINDS and int(x[0], 16) and not SYSTEM_TITLE.match(x[0]):
            found.append((x[0], KINDS[x[2]], x[1], d))
    users = [u for _, k, u, _ in found if k == "user"]
    main_user = max(sorted(set(users)), key=users.count) if users else None
    out, twice = {}, set()
    for tid, kind, user, d in found:
        if kind == "user" and user != main_user:
            continue
        if (tid, kind) in out:
            twice.add((tid, kind))
        out[(tid, kind)] = d
    for k in twice:   # two folders for one save: which one Ryujinx opens can't be told from here
        out[k] = None
    return out


def legacy_id(raw):
    """Eden's newer layout names a player by its UUID's bytes in order; the older one as two u64s, high first."""
    return bytes.fromhex(raw)[::-1].hex().upper()


def subdirs(d):
    if not os.path.isdir(d):
        return []
    try:
        return [n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n))]
    except OSError as ex:
        raise Unreadable(f"couldn't list {d} ({ex})")


def eden_layout(root, prefer=None):
    """Eden's save folders: {"player": the person's player ID (or None), "user": {TID: folder}, "device": {TID: folder},
    plus where a new save of each kind would go}. `prefer`: the person's main player, when it's known."""
    base = os.path.join(root, "user", "save")
    legacy, account, device = os.path.join(base, "0" * 16), os.path.join(base, "account"), os.path.join(base, "device")
    players, names = {}, {}   # player (legacy form) -> {TID: folder}; and its folder's name as it is on disk
    for p in subdirs(legacy):
        if HEX32.match(p):
            names[p.upper()] = p
            players.setdefault(p.upper(), {}).update({t.upper(): os.path.join(legacy, p, t) for t in subdirs(os.path.join(legacy, p)) if HEX16.match(t)})
    future = {}   # the newer layout, used by Eden wherever it exists: <TID>/0
    for u in subdirs(account):
        if HEX32.match(u):
            future[legacy_id(u)] = (os.path.join(account, u), {t.upper(): os.path.join(account, u, t, "0") for t in subdirs(os.path.join(account, u))
                                                                if HEX16.match(t) and os.path.isdir(os.path.join(account, u, t, "0"))})
    counts = {p: len(set(players.get(p, {})) | set(future.get(p, (None, {}))[1])) for p in set(players) | set(future) if p != ZERO}
    player = prefer if prefer in counts else max(sorted(counts), key=lambda p: counts[p]) if counts else None
    mine = dict(players.get(player, {})) if player else {}
    if player in future:
        mine.update(future[player][1])
    dev = dict(players.get(ZERO, {}))
    dev.update({t.upper(): os.path.join(device, t, "0") for t in subdirs(device) if HEX16.match(t) and os.path.isdir(os.path.join(device, t, "0"))})
    return {"player": player, "user": mine, "device": dev,
            "new_user": (lambda tid: os.path.join(future[player][0], masked(tid), "0")) if player in future
            else (lambda tid: os.path.join(legacy, names.get(player, player), tid)),
            "new_device": (lambda tid: os.path.join(device, masked(tid), "0")) if os.path.isdir(device)
            else (lambda tid: os.path.join(legacy, ZERO, tid))}


def masked(tid):
    """The newer Eden layout files a game's save under its title ID with the last byte cleared."""
    return f"{int(tid, 16) & ~0xFF:016X}"


def eden_dir(lay, tid, kind):
    return lay[kind].get(tid) or lay[kind].get(masked(tid))


# ---- one person's Eden players (each Eden device makes its own)
def align_players(sp, st):
    """Keeps every Eden player in the person's folder holding the same saves as their main player, and returns the
    main player. Content decides, as everywhere: a player missing a save (or with only an empty folder for it, which
    Eden makes when a game starts) gets the main player's; one side changed since they last matched -> copied to the
    other (what's overwritten is zipped into the backups first); both changed -> left alone and logged. Only the
    older layout (user/save/0000000000000000/<player>), which Eden uses on Android."""
    legacy = os.path.join(sp["eden"], "user", "save", "0" * 16)
    found = {d.upper(): d for d in subdirs(legacy) if HEX32.match(d) and d.upper() != ZERO}
    mains = st.setdefault("_main_player", {})
    who = sp["id"] or "admin"
    main = mains.get(who)
    if main not in found:
        if not found:
            return None
        main = max(sorted(found), key=lambda d: len([t for t in subdirs(os.path.join(legacy, found[d])) if HEX16.match(t)]))
        mains[who] = main
        if len(found) > 1:
            log(f"{who}: Eden's main player is {main}; its saves are shared with the other players")
    if len(found) < 2:
        return main
    mdir, now, wrote = os.path.join(legacy, found[main]), time.time(), False
    mtids = {t.upper(): t for t in subdirs(mdir) if HEX16.match(t) and not SYSTEM_TITLE.match(t.upper())}
    for other, name in sorted(found.items()):
        if other == main:
            continue
        odir = os.path.join(legacy, name)
        otids = {t.upper(): t for t in subdirs(odir) if HEX16.match(t) and not SYSTEM_TITLE.match(t.upper())}
        for tid in sorted(set(mtids) | set(otids)):
            key = f"{sp['prefix']}{tid}@{other}"
            e = st.setdefault(key, {})
            m_at, o_at = os.path.join(mdir, mtids.get(tid, tid)), os.path.join(odir, otids.get(tid, tid))
            try:
                ma, oa = walk(m_at) if os.path.isdir(m_at) else None, walk(o_at) if tid in otids else None
                if redate_future(key, (ma or []) + (oa or [])) or delivering(m_at, o_at if tid in otids else None):
                    continue
                if any(now - x.st_mtime < CFG["settle"] for _, _, x in (ma or []) + (oa or [])):
                    continue   # still being written
                mf, of = read_files(ma), read_files(oa)
            except Unreadable as ex:   # just this game, this pass (a save that only looks empty must never win)
                log(f"{key} : {ex}: left alone this pass")
                continue
            hm, ho = set_hash(mf) if mf else None, set_hash(of) if of else None
            base = e.get("base")
            # "looked empty last pass" only counts while it still does: a blip long ago mustn't make the next one count
            if not (mf and not of):
                e.pop("empty", None)
            if not (of and not mf):
                e.pop("mempty", None)
            if hm == ho:
                e["base"] = hm
                if e.get("held") or os.path.exists(held_file(sp, key)):
                    clear_held(sp, key, e)
                continue
            if mf and (e.get("held") or os.path.exists(held_file(sp, key))) and is_chosen(sp, m_at, hm):
                # the person chose on the dashboard: that save is now the main one, and this player gets it too
                if of:
                    backup_zip(sp, f"{tid}-player-{other[:8]}", of, "eden-player-not-chosen")
                write_tree(o_at, mf, {rel: x.st_mtime for rel, _, x in ma})
                log(f"{key} : your choice -> the other Eden player too")
                e["base"], wrote = hm, True
                clear_held(sp, key, e)
                continue
            stem = f"{tid}-player-{other[:8]}"
            if mf and not of:   # this player hasn't got the save yet (or only Eden's empty folder for it)
                if not e.get("empty"):   # must still look empty next pass: the hub can briefly hide files that exist
                    e["empty"] = True
                    continue
                write_tree(o_at, mf, {rel: x.st_mtime for rel, _, x in ma})
                log(f"{key} : the person's save given to their other Eden player")
                now_same = hm
            elif of and not mf:   # a game only this player has played: nothing of the person's to overwrite
                if not e.get("mempty"):   # must still look empty next pass: the hub can briefly hide files that exist
                    e["mempty"] = True
                    continue
                write_tree(m_at, of, {rel: x.st_mtime for rel, _, x in oa})
                log(f"{key} : a game only played on another Eden device -> the main player (and on from there)")
                now_same = ho
            elif base is not None and ho == base:   # only the main player's changed
                backup_zip(sp, stem, of, "eden-player-older")
                write_tree(o_at, mf, {rel: x.st_mtime for rel, _, x in ma})
                log(f"{key} : main player's newer save -> the other Eden player")
                now_same = hm
            elif base is not None and hm == base:   # only this player's changed: could be a new device's new game
                # starting over the person's save (Eden makes the folder empty, the hub fills it, the game then writes
                # a fresh save), so it's never copied onto the person's own save by itself: the dashboard asks
                hold_player(sp, e, key, m_at, mf, ma, of, oa, other, "another Eden device's save changed")
                continue
            else:   # both changed, or two different saves meeting for the first time: nothing is overwritten
                hold_player(sp, e, key, m_at, mf, ma, of, oa, other, "the main and another Eden device hold different saves")
                continue
            e["base"], wrote = now_same, True
            for k in ("both", "empty", "mempty", "waiting"):
                e.pop(k, None)
    if wrote:
        syncthing_scan(sp["eden_folder"])
    return main


def hold_player(sp, e, key, m_at, mf, ma, of, oa, other, why):
    """Two different saves of one game under the main player and another device's: held for the person to choose on
    the dashboard (both versions zipped), nothing overwritten. Whichever they choose is written into the main player's
    folder with a 'chosen' marker; from there it goes to Ryujinx (sync_title) and to the other player (align_players)."""
    hf = held_file(sp, key)
    hm, ho = set_hash(mf), set_hash(of)
    if e.get("heldsig") != f"{hm}|{ho}" or not os.path.exists(hf):
        rid = os.path.splitext(os.path.basename(hf))[0]
        os.makedirs(os.path.dirname(hf), exist_ok=True)
        for vid, files in (("main", mf), ("player", of)):
            with open(os.path.join(os.path.dirname(hf), f"{rid}.{vid}.zip"), "wb") as f:
                f.write(zip_set(files))
        stamp = datetime.now().astimezone().isoformat()
        rec = {"id": rid, "bridge": BRIDGE_ID, "folder": sp["eden_folder"], "key": key, "created": stamp, "updated": stamp,
               "versions": [
                   {"vid": "main", "label": "Eden (the save that syncs with the PC)", "path": m_at, "dir": True, "copy": f"{rid}.main.zip",
                    "hash": hm, "size": sum(len(b) for b in mf.values()), "modified": newest(ma)},
                   {"vid": "player", "label": f"Eden on another device (player {other[:8]})", "path": m_at, "dir": True,
                    "copy": f"{rid}.player.zip", "hash": ho, "size": sum(len(b) for b in of.values()), "modified": newest(oa)}],
               "reason": None}
        with open(hf + ".tmp", "w", encoding="utf-8") as f:
            json.dump(rec, f, indent=1)
        os.replace(hf + ".tmp", hf)
        e["heldsig"] = f"{hm}|{ho}"
    e["held"] = True
    if not e.get("heldlogged"):
        log(f"{key} : {why} - held, nothing overwritten; choose on the dashboard")
        e["heldlogged"] = True


# ---- one person's saves
def sync_space(sp, st, totals):
    for d in (sp["ryujinx"], sp["eden"]):
        try:
            os.listdir(d)
        except OSError as ex:
            if isinstance(ex, FileNotFoundError) and os.path.isdir(sp["root"]):
                return   # the hub answers, the folder just isn't there: Switch isn't set up for this person yet
            note = st.setdefault("_spaces", {})
            if note.get(sp["id"]) != str(ex):
                log(f"{sp['id'] or 'admin'}: can't read {d} ({ex}): nothing done until it can")
                note[sp["id"]] = str(ex)
            totals["unreadable"] += 1
            return
    st.get("_spaces", {}).pop(sp["id"], None)
    try:
        main = align_players(sp, st)
        ryu, lay = ryujinx_titles(sp["ryujinx"]), eden_layout(sp["eden"], main)
    except Unreadable as ex:
        log(f"{sp['id'] or 'admin'}: {ex}: nothing done this pass")
        totals["unreadable"] += 1
        return
    titles = set(ryu) | {(t, k) for k in ("user", "device") for t in lay[k] if not SYSTEM_TITLE.match(t)}
    for tid, kind in sorted(titles):
        key = sp["prefix"] + tid + ("/device" if kind == "device" else "")
        try:
            r = sync_title(sp, st, key, tid, kind, (tid, kind) in ryu, ryu.get((tid, kind)), lay)
        except Unreadable as ex:
            log(f"{key} : {ex}: left alone this pass")
            r = "unreadable"
        except OSError as ex:
            log(f"{key} : error {ex}")
            r = "error"
        totals[r] = totals.get(r, 0) + 1


def sync_title(sp, st, key, tid, kind, on_pc, rdir, lay):
    e = st.setdefault(key, {})

    def waiting(why):
        if e.get("waiting") != why:
            log(f"{key} : waiting: {why}")
        e["waiting"], e["sig"] = why, sig
        return "waiting"

    sig = None
    if on_pc and rdir is None:
        return waiting("Ryujinx has two save folders for this game; start it on the PC so one is used, then remove the other")
    edir = eden_dir(lay, tid, kind)
    target = edir or (lay["new_" + kind](tid) if lay["player"] else None)   # a new save only goes to an Eden that's been used
    ra = walk(os.path.join(rdir, "0")) if rdir else None
    ea = walk(edir) if edir else None
    rwork = walk(os.path.join(rdir, "1")) if rdir else None
    now = time.time()
    if rdir and os.path.isdir(os.path.join(rdir, "_")):
        return "busy"   # Ryujinx is part-way through saving (it moves the copies round through "_")
    if redate_future(key, (ra or []) + (ea or []) + (rwork or [])):
        return "busy"
    if any(now - s.st_mtime < CFG["settle"] for _, _, s in (ra or []) + (ea or []) + (rwork or [])):
        return "busy"
    sig = make_sig(rdir, target, ra, ea)
    hf = held_file(sp, key)
    if (e.get("sig") == sig and now - e.get("checked", 0) < SWEEP and bool(e.get("held")) == os.path.exists(hf)
            and not (edir and os.path.exists(chosen_file(sp, edir)))):
        return "held" if e.get("held") else ("waiting" if e.get("waiting") else "same")
    # A save part-way through arriving from a device (Syncthing brings it a file at a time) is never read as a whole one
    if (delivering(edir, rdir and os.path.join(rdir, "0"), rdir and os.path.join(rdir, "1"))
            or syncthing_busy(sp["eden_folder"]) or (rdir and syncthing_busy(sp["ryujinx_folder"]))):
        return "busy"

    rf, ef = read_files(ra), read_files(ea)
    e["checked"] = now
    if not rdir:
        if not ef:
            return "same"
        return waiting("start the game once on the PC (or Open Save Directory in Ryujinx) so Ryujinx makes its save folder")
    hr, he = set_hash(rf) if rf else None, set_hash(ef) if ef else None
    stamps_r = {rel: s.st_mtime for rel, _, s in ra or []}
    stamps_e = {rel: s.st_mtime for rel, _, s in ea or []}
    stem = tid + ("-device" if kind == "device" else "")
    ematch = rel_match(sp["eden"], target) if target else f"/{tid}/"
    rmatch = rel_match(sp["ryujinx"], rdir) + "/"

    def done(h):
        set_base(e, h)
        e["sig"] = make_sig(rdir, target, walk(os.path.join(rdir, "0")), walk(target))
        e.pop("waiting", None)
        MISSING.pop(key, None)
        clear_chosen(sp, target)
        if e.get("held") or os.path.exists(hf):
            clear_held(sp, key, e)
        return "same"

    def to_eden(why):
        if ef:
            backup_zip(sp, stem, ef, f"eden-{why}")
        write_tree(target, rf, stamps_r)
        log(f"{key} : Ryujinx -> Eden ({why})")
        post_event(sp["eden_folder"], ematch, f"The Eden copy was brought up to date from the Ryujinx copy{WHY[why]}")
        syncthing_scan(sp["eden_folder"])
        done(hr)
        return "copied"

    def to_ryujinx(why):
        if rf:
            backup_zip(sp, stem, rf, f"ryujinx-{why}")
        for sub in ("1", "0"):   # the working copy first, the committed one last: a copy cut short leaves the old save whole
            write_tree(os.path.join(rdir, sub), ef, stamps_e)
        log(f"{key} : Eden -> Ryujinx ({why})")
        post_event(sp["ryujinx_folder"], rmatch, f"The Ryujinx copy was brought up to date from the Eden copy{WHY[why]}")
        syncthing_scan(sp["ryujinx_folder"])
        done(he)
        return "copied"

    def hold(why):
        hsig = f"{hr}|{he}"
        if e.get("heldsig") != hsig or not os.path.exists(hf):
            rid = os.path.splitext(os.path.basename(hf))[0]
            os.makedirs(os.path.dirname(hf), exist_ok=True)
            old = {}
            try:
                with open(hf, encoding="utf-8-sig") as f:
                    old = json.load(f)
            except (OSError, ValueError):
                pass
            for vid, files in (("ryujinx", rf), ("eden", ef)):
                with open(os.path.join(os.path.dirname(hf), f"{rid}.{vid}.zip"), "wb") as f:
                    f.write(zip_set(files))
            stamp = datetime.now().astimezone().isoformat()
            # Both versions point at the Eden folder: the one the user picks is written there, marked chosen, and from
            # there goes on to Ryujinx (or already matches it), so one record covers both emulators.
            rec = {"id": rid, "bridge": BRIDGE_ID, "folder": sp["eden_folder"], "key": key, "created": old.get("created", stamp), "updated": stamp,
                   "versions": [
                       {"vid": "ryujinx", "label": "Ryujinx (PC)", "path": target, "dir": True, "copy": f"{rid}.ryujinx.zip", "hash": hr,
                        "size": sum(len(b) for b in rf.values()), "modified": newest(ra)},
                       {"vid": "eden", "label": "Eden (phone)", "path": target, "dir": True, "copy": f"{rid}.eden.zip", "hash": he,
                        "size": sum(len(b) for b in ef.values()), "modified": newest(ea)}],
                   "reason": None}
            with open(hf + ".tmp", "w", encoding="utf-8") as f:
                json.dump(rec, f, indent=1)
            os.replace(hf + ".tmp", hf)
            e["heldsig"] = hsig
        e["held"], e["sig"] = True, sig
        if not e.get("heldlogged"):
            log(f"{key} : {why} - held, nothing overwritten; choose on the dashboard")
            e["heldlogged"] = True
        return "held"

    def still_missing():
        # A save that looks missing must still be missing on a later pass before the other side's is copied in:
        # right after boot the hub can briefly report files that do exist as absent.
        if key not in MISSING:
            MISSING[key] = now
            return False
        empty = os.path.join(rdir, "0") if ef else target
        return now - MISSING[key] >= CFG["missing"] and not walk(empty)

    if hr and hr == he:
        return done(hr)
    if not ef:
        if not rf:
            return "same"
        if not target:
            return waiting("Eden has no player folder yet: start any game once in Eden")
        return to_eden("new") if still_missing() else "busy"
    if not rf:   # Ryujinx made the folder when the game first started, before it saved
        return to_ryujinx("new") if still_missing() else "busy"
    MISSING.pop(key, None)
    if is_chosen(sp, target, he):
        # the user's choice on the dashboard, unless the PC has saved since it was made (that's new progress)
        seen = {e.get("base"), (e.get("heldsig") or "|").split("|")[0] or None} - {None}
        if seen and hr not in seen:
            clear_chosen(sp, target)
            log(f"{key} : Ryujinx saved after your choice on the dashboard: that's new progress, the choice is done")
        else:
            return to_ryujinx("chosen")
    if os.path.exists(hf):
        return hold("still two different saves")
    base, hist = e.get("base"), e.get("hist", [])
    newr, newe = hr != base, he != base
    if newr and not newe:
        return to_ryujinx("stale") if hr in hist else to_eden("replaced")
    if newe and not newr:
        return to_eden("stale") if he in hist else to_ryujinx("replaced")
    if newr and hr in hist and he not in hist:
        return to_ryujinx("stale")
    if newe and he in hist and hr not in hist:
        return to_eden("stale")
    return hold("two different saves met for the first time" if not base else "both sides changed since they last agreed")


WHY = {"replaced": "", "new": " (it was missing)", "stale": " (it had gone back to an older save, which was refused)",
       "chosen": " (your choice on the dashboard)"}


def make_sig(rdir, edir, ra, ea):
    """Cheap: which folders, and their files' names, sizes and times, to notice a change without reading them."""
    return f"{rdir}#{edir}#{sig_of(ra)}#{sig_of(ea)}"


def rel_match(root, path):
    """A save folder's path inside its Syncthing folder, as the dashboard names its files."""
    return os.path.relpath(path, root).replace("\\", "/").lower()


def newest(entries):
    t = max((s.st_mtime for _, _, s in entries or []), default=None)
    return datetime.fromtimestamp(t).astimezone().isoformat() if t else None


def run_pass(st):
    totals = {"unreadable": 0}
    for sp in get_spaces():
        sync_space(sp, st, totals)
    parts = [f"{totals.get('same', 0) + totals.get('copied', 0)} Switch saves in step"]
    if totals.get("held"):
        parts.append(f"{totals['held']} to choose")
    if totals.get("waiting"):
        parts.append(f"{totals['waiting']} waiting for a game to be started")
    if totals.get("busy"):
        parts.append(f"{totals['busy']} being written or arriving")
    if totals.get("error"):
        parts.append(f"{totals['error']} couldn't be synced (see the log)")
    if totals["unreadable"]:
        parts.append("a save folder can't be read just now")
    heartbeat(" · ".join(parts))
    return totals


def restart_if_updated(stamp):
    if os.path.getmtime(os.path.abspath(__file__)) != stamp:
        time.sleep(2)   # let the deploy finish writing
        log("script updated on disk - restarting with the new version")
        import subprocess
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([sys.executable, os.path.abspath(__file__)], creationflags=flags, close_fds=True)
        sys.exit(0)


def single_instance(wait=30):
    """One copy at a time: two would write the same save folders and state file over each other. A second copy (a
    restart racing the old one, the task started by hand) waits for the first to let go, or leaves quietly. Returns
    the lock, which is held until this copy ends."""
    if os.name != "nt":
        return None
    import ctypes
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = ctypes.c_void_p
    h = k.CreateMutexW(None, False, hubsettings.lock_name("switch-eden", HERE))
    if k.WaitForSingleObject(ctypes.c_void_p(h), int(wait * 1000)) not in (0, 0x80):   # ours, or let go by a copy that ended
        log("another copy of this bridge is already running: this one stops")
        sys.exit(0)
    return h


def main():
    stamp = os.path.getmtime(os.path.abspath(__file__))
    if not CFG["once"]:
        LOCK.append(single_instance())
    st = load_state()
    if not CFG["once"]:
        log("Switch bridge started")
    while True:
        if not CFG["once"]:
            restart_if_updated(stamp)
        try:
            run_pass(st)
        except Exception as ex:
            log(f"error: {ex}")
        save_state(st)
        if CFG["once"]:
            return
        time.sleep(CFG["interval"])


if __name__ == "__main__":
    main()

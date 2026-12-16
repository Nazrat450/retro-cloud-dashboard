r"""Retro Cloud 3DS bridge (runs on the hub).

Keeps the New 3DS's DS and GBA saves (TWiLight Menu++ / nds-bootstrap / GBARunner2, plain .sav files on the SD card)
in step with the cloud folders on the hub. The 3DS is reached two ways, with the same sync pass for both:
  * the Retro Cloud module built into Rosalina (n3ds-module/) connects here by itself, about once a minute while the
    3DS is awake on Wi-Fi and right after it wakes; nothing has to be opened on the 3DS. DS and GBA games run in DS
    mode, where the 3DS side (and so the module) isn't running, so their saves are never open while we sync them.
  * ftpd, when it's open on the 3DS and the module hasn't checked in lately (fallback).

It also does the dashboard's Library jobs for the 3DS (<hub folder>\transfers\*.json): sending a ROM from the hub
(before the save pass, so the game's cloud save goes over in the same check-in) and removing one (after the pass, so
the latest save is safe in the cloud first). Cartridge dumps GodMode9 leaves in /gm9/out are copied to the hub ROM
library they belong in.

  3DS /roms/nds/saves/<rom>.sav   <->  CloudSaves\\DS (melonDS)\\<rom>.sav    (the DS bridge then makes DraStic's .dsv)
  3DS /roms/gba/<rom>.sav         <->  CloudSaves\\GBA (mGBA .srm)\\<rom>.sav (the GBA bridge then makes mGBA's .srm)

Same rules as BridgeCore.ps1: content decides; one side changed -> copy it; a side that went back to a save we already
moved past is a stale write-back and is rejected; both changed (or two different saves meeting for the first time) ->
the pair is HELD: nothing is overwritten, the 3DS keeps its save, the cloud keeps its own, and the dashboard shows both
(CloudSaves\_conflicts\held) for the user to choose. A save the user chose there carries a marker in
CloudSaves\_conflicts\chosen\3ds and wins. Everything overwritten is backed up on the hub first. Pokemon Gen 3 saves
compare by their save counter, like the GBA bridge.

The 3DS's file times can't be set over ftpd, so "newer" for a 3DS file is when it was last written on the 3DS.
"""
import calendar
import filecmp
import hashlib
import io
import json
import os
import re
import shutil
import socket
import struct
import sys
import time
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(HERE, "..", "lib"), HERE):
    if os.path.isfile(os.path.join(p, "n3ds.py")):
        sys.path.insert(0, p)
from n3ds import N3DS, ModuleSession, reachable, cia_title_id, VcError, ModuleRefused, link_lost   # noqa: E402
import n3ds   # noqa: E402
import threeds_saves   # noqa: E402
import vcsave   # noqa: E402
import forwarder   # noqa: E402
import ipaddress   # noqa: E402
import hmac   # noqa: E402
import ssl   # noqa: E402
import select   # noqa: E402
import queue   # noqa: E402
import threading   # noqa: E402
# This hub's settings (dashboard/config.json with the setup wizard's answers on top): where saves, backups and games are.
# The bridge sits beside the dashboard folder on an installed hub, two folders below it in the repo.
for _d in (os.path.join(HERE, "dashboard"), os.path.join(HERE, "..", "..", "dashboard")):
    if os.path.isfile(os.path.join(_d, "hubsettings.py")):
        sys.path.insert(0, _d)
        break
import hubsettings   # noqa: E402
HUB = hubsettings.load(hubsettings.dashboard_dir(HERE))

DEV = {"id": "N3DS", "label": "New 3DS"}   # the 3DS this check-in is for (see use_device); the admin's own by default
threeds_saves.DEVICE = DEV   # the same record, so the 3DS saves' conflicts name the right 3DS

CFG = {
    "host": os.environ.get("RC3DS_HOST", hubsettings.threeds_address(HUB)),
    "port": int(os.environ.get("RC3DS_PORT", "5000")),
    "nas": os.environ.get("RC3DS_NAS", hubsettings.saves_root(HUB)),
    "backups": os.environ.get("RC3DS_BACKUPS", hubsettings.backup_root(HUB)),
    "conflicts": os.environ.get("RC3DS_CONFLICTS", os.path.join(hubsettings.saves_root(HUB), "_conflicts")),
    "state": os.environ.get("RC3DS_STATE", os.path.join(HERE, "threeds-bridge.state.json")),
    # a copy of the state beside the saves (never in a folder Syncthing shares), for a hub whose own disk lost it
    "state_copies": os.environ.get("RC3DS_STATE_COPIES", os.path.join(hubsettings.saves_root(HUB), "_hub-state")),
    "log": os.environ.get("RC3DS_LOG", os.path.join(HERE, "threeds-bridge.log")),
    "dashboard": os.environ.get("RC3DS_DASHBOARD", hubsettings.dashboard_url(HUB)),
    "syncthing_config": os.environ.get("RC3DS_SYNCTHING_CONFIG", hubsettings.syncthing_config(HUB)),
    "syncthing": os.environ.get("RC3DS_SYNCTHING", hubsettings.syncthing_url(HUB)),
    "interval": float(os.environ.get("RC3DS_INTERVAL", "20")),
    "listen": int(os.environ.get("RC3DS_LISTEN", "5010")),   # where the 3DS module checks in
    "checkin": int(os.environ.get("RC3DS_CHECKIN", "60")),   # seconds the module waits before its next check-in
    "transfers": os.environ.get("RC3DS_TRANSFERS", os.path.join(HERE, "transfers")),
    "roms": os.environ.get("RC3DS_ROMS", hubsettings.library_root(HUB)),
    "icons": os.environ.get("RC3DS_ICONS", os.path.join(HERE, "dashboard", "data", "art")),   # 3DS game icons, served by the dashboard
    "fwdpack": os.environ.get("RC3DS_FWDPACK", os.path.join(HERE, "tools", "forwarder-pack")),   # nds-bootstrap forwarder pack (SD files)
    "once": os.environ.get("RC3DS_ONCE") == "1",
    "tls_port": int(os.environ.get("RC3DS_TLS_PORT", "5011")),   # the encrypted door for 3DS consoles away from home
    "tls_bind": os.environ.get("RC3DS_TLS_BIND", "127.0.0.1"),   # Tailscale Funnel passes it through on this PC
}
SYSTEMS = [
    # id, 3DS rom folder, rom extensions, where the 3DS keeps saves (relative to the rom folder), NAS folder, Syncthing folder id, backups sub-folder
    {"id": "nds", "roms": "/roms/nds", "ext": (".nds", ".dsi"), "saves": ["saves"], "nas": "DS (melonDS)", "folder": "ds-melonds", "backup": "DS"},
    {"id": "gba", "roms": "/roms/gba", "ext": (".gba",), "saves": ["", "saves"], "nas": "GBA (mGBA .srm)", "folder": "gba-mgba", "backup": "GBA", "progress": "gen3"},
    # GB / GBC: each game is its own 3DS title with the game built in (dashboard: queue_gbtitle), saving into saves/
    {"id": "gb", "roms": "/roms/gb", "ext": (".gb",), "saves": ["saves"], "nas": "GB (VBA-M)", "folder": "gb-vbam", "backup": "GB"},
    {"id": "gbc", "roms": "/roms/gbc", "ext": (".gbc",), "saves": ["saves"], "nas": "GBC (VBA-M)", "folder": "gbc-vbam", "backup": "GBC"},
]
# What's on the SD card: every ROM, wherever it is (TWiLight Menu++ lets you browse any folder). System and app-data
# folders are skipped; the search goes 4 folders deep and is repeated every 10 minutes or after a change.
ROM_EXT = {".nds": "nds", ".dsi": "nds", ".gba": "gba", ".gb": "gb", ".gbc": "gbc", ".nes": "nes", ".sfc": "snes", ".smc": "snes",
           ".gen": "smd", ".md": "smd", ".sms": "sms", ".gg": "gg", ".3ds": "3ds", ".cia": "3ds", ".cci": "3ds"}
SCAN_SKIP_ROOT = {"nintendo 3ds", "luma", "_nds", "gm9", "dcim", "private", "nintendo dsiware", "retroarch"}
SCAN_SKIP_ANY = {"saves", "checkpoint", "pksm", "screenshots", "themes", "cheats"}
SCAN_EVERY = 600
RESCAN_FLAG = os.path.join(HERE, "dashboard", "data", "3ds-rescan")   # written by the dashboard's refresh button
# GodMode9 cartridge dumps -> the ROM library folder they belong in
DUMPS_DIR = "/gm9/out"
DUMP_LIBRARY = {".3ds": "3ds", ".cia": "3ds", ".nds": "nds"}   # a dump's extension -> the console whose library folder it goes in


def library_folder(system):
    """A console's folder in the ROM library, as this hub has it (hub settings: library.systems, with the wizard's
    libraryFolders applied)."""
    return next((s["folder"] for s in (HUB.get("library") or {}).get("systems") or [] if s.get("id") == system), system)
TITLE_DB = os.path.join(HERE, "dashboard", "romdb", "3ds.json")   # title ID -> name (the dashboard's 3DS title list)
VC_HINTS = os.path.join(HERE, "dashboard", "data", "vc-titles.json")   # the dashboard's list of each library game's 3DS title
KEEP_BACKUPS = 25
HIST = 12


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


def md5(b):
    return hashlib.md5(b).hexdigest().upper()


def gen3_counter(b):
    found, best = 0, -1
    for o in range(0, min(len(b), 0x1C000) - 0xFFF, 0x1000):
        if struct.unpack_from("<I", b, o + 0xFF8)[0] == 0x08012025:
            found += 1
            best = max(best, struct.unpack_from("<I", b, o + 0xFFC)[0])
    return best if found >= 14 else None


def load_state():
    """The state file, or the copy kept from the save before it when the file is damaged (a power cut on 9 Dec 2026 left
    it unreadable: the bridge started from nothing and the 3DS's pairs, games and last check-in were gone). Only a
    missing file, or a damaged one with no readable copy, starts from nothing, and the second says so in the log."""
    path = CFG["state"]
    try:
        with open(path, encoding="utf-8-sig") as f:
            st = json.load(f)
        if isinstance(st, dict):
            return st
    except FileNotFoundError:
        # no state at all (a new disk, the hub set up again): the hub copy if there is one, else a fresh start
        return state_from_nas("there was no state file") or {"pairs": {}, "device": {}}
    except (OSError, ValueError):
        pass
    keep = f"{path}.damaged-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        shutil.copyfile(path, keep)   # what was there, to look at later
    except OSError:
        keep = None
    try:
        with open(path + ".bak", encoding="utf-8-sig") as f:
            st = json.load(f)
        if isinstance(st, dict):
            log(f"the state file was damaged: carried on from its .bak copy" + (f" (damaged file kept as {os.path.basename(keep)})" if keep else ""))
            return st
    except (OSError, ValueError):
        pass
    st = state_from_nas("the state file was damaged and its .bak copy too")
    if st is not None:
        return st
    log("the state file was damaged and there's no good copy: starting from nothing (every save is compared again, "
        "and two different saves are held for you to choose)")
    return {"pairs": {}, "device": {}}


STATE_COPY_EVERY = 15 * 60   # the hub copy of the state: at most this often (the state itself is saved every 30 s)
STATE_COPY_DAYS = 14         # and one copy a day kept this long
STATE_NAS_WAIT = (10, 30)    # no state here and the hub not up yet (it starts slower after a power cut): tries, seconds apart
_state_copied = {}           # state file -> when it was last copied to the hub, and when that last failed


def state_copy_path(day=None):
    """Named after the state file, so each 3DS (use_device gives each its own) has its own copies: never another's."""
    stem = os.path.splitext(os.path.basename(CFG["state"]))[0]
    return os.path.join(CFG["state_copies"], stem + (f".{day}" if day else "") + ".json")


def state_day_copies():
    """This 3DS's dated copies on the hub, oldest first (an error when the folder can't be read)."""
    prefix = os.path.splitext(os.path.basename(state_copy_path("2")))[0][:-1]   # "<stem>." + a date
    return sorted(f for f in os.listdir(CFG["state_copies"]) if f.startswith(prefix) and f[len(prefix):len(prefix) + 1].isdigit() and f.endswith(".json"))


def state_from_nas(why):
    """The newest good copy of the state kept on the hub (copy_state_to_nas): what a power cut, a damaged disk or a
    rebuilt hub would otherwise lose (the 3DS's pairs, its Virtual Console titles, game names, its home id).
    The hub share not answering yet is waited for a while; a share with no copies on it is not."""
    if not CFG["state_copies"]:   # set to nothing: no NAS copy
        return None
    for attempt in range(STATE_NAS_WAIT[0]):
        try:
            day_copies = state_day_copies()
            break
        except OSError:
            if os.path.isdir(os.path.dirname(CFG["state_copies"].rstrip("\\/"))):
                return None   # the hub is there, the copies aren't
            if attempt == 0:
                log(f"{why}: waiting for the hub, which keeps a copy of it")
            time.sleep(STATE_NAS_WAIT[1])
    else:
        log(f"{why}, and the hub didn't answer")
        return None
    for f in [state_copy_path()] + [os.path.join(CFG["state_copies"], x) for x in reversed(day_copies)]:
        try:
            with open(f, encoding="utf-8-sig") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and isinstance(st.get("device"), dict):
            log(f"{why}: carried on from the copy kept on the hub ({os.path.basename(f)}, "
                f"{datetime.fromtimestamp(os.path.getmtime(f)):%d %b %H:%M})")
            return st
    return None


def copy_state_to_nas(st, text=None, force=False):
    """Every STATE_COPY_EVERY, the state as just saved goes to the hub too, and once a day a dated copy (the last
    STATE_COPY_DAYS kept). Written in full before it takes the copy's place. A state with nothing in it (a fresh start)
    never replaces a copy. The hub not answering never stops a pass."""
    now, mark = time.time(), _state_copied.setdefault(CFG["state"], {"at": 0.0, "failed": 0.0})
    if not CFG["state_copies"] or not (st.get("pairs") or st.get("device")):
        return False
    if not force and (now - mark["at"] < STATE_COPY_EVERY or now - mark["failed"] < 300):
        return False
    try:
        text = text if text is not None else json.dumps(st, indent=1)
        os.makedirs(CFG["state_copies"], exist_ok=True)
        latest, today = state_copy_path(), state_copy_path(datetime.now().strftime("%Y%m%d"))
        for path in (latest, today):
            if path == today and os.path.exists(path):
                continue   # the day's copy is the first one made that day
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(path + ".tmp", path)
        for f in state_day_copies()[:-STATE_COPY_DAYS]:
            os.remove(os.path.join(CFG["state_copies"], f))
        mark.update(at=now, failed=0.0)
        return True
    except OSError as ex:
        if not mark["failed"]:
            log(f"couldn't keep a copy of the state on the hub ({ex}); trying again in a while")
        mark["failed"] = now
        return False


def save_state(st):
    """Written so a power cut can't leave it damaged: the new state goes to disk in full (flushed) before it takes the
    file's place, then the same again as .bak, for load_state if the file is ever damaged all the same."""
    text = json.dumps(st, indent=1)
    for path in (CFG["state"], CFG["state"] + ".bak"):
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        threeds_saves.replace(path + ".tmp", path)
    copy_state_to_nas(st, text)


CHECKPOINT = {"at": 0.0}
CHECKPOINT_EVERY = 30   # seconds between saves of the state during one long check-in


def checkpoint(st):
    """Partway through a check-in: what's done so far is saved, so a bridge restarted in the middle of a long one (the
    first after the state was lost re-reads everything) doesn't start it all again."""
    if time.time() - CHECKPOINT["at"] >= CHECKPOINT_EVERY:
        CHECKPOINT["at"] = time.time()
        save_state(st)


BEAT = {"at": 0.0}
BEAT_EVERY = 30   # seconds between heartbeats while a check-in runs


def session_progress(line):
    """Every command the 3DS module is sent: while a check-in goes on, the dashboard hears that the bridge is working,
    so its watchdog (no heartbeat for 10 minutes = hung) doesn't restart it in the middle. A bridge that really is stuck
    sends no commands, so it's still restarted."""
    if time.time() - BEAT["at"] >= BEAT_EVERY:
        BEAT["at"] = time.time()
        heartbeat(f"syncing the 3DS ({line.split(' ', 1)[0]})")


def post_event(body):
    """A line in a game's save history on the dashboard."""
    if not CFG["dashboard"]:
        return
    try:
        req = urllib.request.Request(CFG["dashboard"] + "/api/event", data=json.dumps(dict(body, kind="bridge", by=DEV["id"])).encode(),
                                     headers={"Content-Type": "application/json", "X-RetroCloud": "1"}, method="POST")
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass


def heartbeat(detail):
    if not CFG["dashboard"]:
        return
    try:
        req = urllib.request.Request(CFG["dashboard"] + "/api/heartbeat", data=json.dumps({"id": "3ds", "detail": detail}).encode(),
                                     headers={"Content-Type": "application/json", "X-RetroCloud": "1"}, method="POST")
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:
        pass


ST_KEY = {}   # Syncthing's API key, read from config.xml once: opening it on every call can stop Syncthing saving it


def syncthing_scan(folder):
    try:
        import xml.etree.ElementTree as ET
        key = ST_KEY.get("key") or ST_KEY.setdefault("key", ET.parse(CFG["syncthing_config"]).getroot().find("gui/apikey").text)
        req = urllib.request.Request(f"{CFG['syncthing']}/rest/db/scan?folder={folder}", method="POST", headers={"X-API-Key": key})
        urllib.request.urlopen(req, timeout=8).read()
    except Exception:
        pass


def backup(system, name, data, tag):
    d = os.path.join(CFG["backups"], system["backup"])
    os.makedirs(d, exist_ok=True)
    stem, ext = os.path.splitext(name)
    ts = f"{datetime.now():%Y%m%d-%H%M%S}"
    dest = os.path.join(d, f"{stem}~{ts}~{tag}{ext}")
    n = 2
    while os.path.exists(dest):
        dest = os.path.join(d, f"{stem}~{ts}~{tag}-{n}{ext}")
        n += 1
    threeds_saves.write_durable(dest, data)   # a backup cut short never sits there looking like a good one
    olds = sorted((e for e in os.scandir(d) if e.name.startswith(stem + "~") and e.name.endswith(ext)), key=lambda e: e.stat().st_mtime, reverse=True)
    for e in olds[KEEP_BACKUPS:]:
        try:
            os.remove(e.path)
        except OSError:
            pass
    return dest


def write_nas(path, data, stamp):
    """A save into the cloud folder: written whole and flushed to the hub before it takes the save's name."""
    threeds_saves.write_durable(path, data, stamp)


# ---- conflicts the user settles on the dashboard (same files as BridgeCore.ps1)
def path_id(text):
    return hashlib.md5(text.lower().replace("/", "\\").encode("utf-8")).hexdigest().upper()


def chosen_file(path):
    return os.path.join(CFG["conflicts"], "chosen", "3ds", path_id(path) + ".json")


def is_chosen(path, h):
    try:
        with open(chosen_file(path), encoding="utf-8-sig") as f:
            return (json.load(f).get("md5") or "").upper() == h
    except (OSError, ValueError):
        return False


def clear_chosen(path):
    try:
        os.remove(chosen_file(path))
    except OSError:
        pass


def held_file(key):
    return os.path.join(CFG["conflicts"], "held", f"3ds-{path_id(key)[:16]}.json")


def clear_held(key, e):
    hf = held_file(key)
    stem = os.path.splitext(hf)[0]
    d = os.path.dirname(hf)
    if os.path.exists(hf):
        log(f"{key} : conflict settled")
    for f in [hf] + ([os.path.join(d, x) for x in os.listdir(d) if x.startswith(os.path.basename(stem) + ".")] if os.path.isdir(d) else []):
        try:
            os.remove(f)
        except OSError:
            pass
    for k in ("held", "heldsig", "heldlogged"):
        e.pop(k, None)


def from_3ds_clock(t):
    """A 3DS file time as a real time: the 3DS's clock is local time with no time zone, so its times read as UTC are
    off by the time-zone offset (11 hours ahead in Sydney's summer). The hub is in the same time zone."""
    return t - time.localtime(t).tm_gmtoff if t else t


def iso(t):
    return datetime.fromtimestamp(t).astimezone().isoformat() if t else None


CLOCKED = ("gb", "gbc", "gba")   # saves that emulators may follow with real-time-clock data


def save_core(data):
    """A battery save without the clock data some emulators keep after it (mGBA: 48 bytes for a GB/GBC game with a
    clock, 16 for GBA). mGBA on the 3DS rewrites that block every time a game is opened, saved or not, so comparing
    whole files would take just opening a game for new progress."""
    if data is None:
        return None
    n = 1 << (len(data).bit_length() - 1) if data else 0
    return data[:n] if n >= 512 and 0 < len(data) - n <= 0x200 else data


OPENED_BYTES = 16   # Pokemon Crystal writes 5 bytes of clock status every time it starts; a real save changes hundreds


def nearly_same(a, b):
    """Two saves that differ only by what a game writes when it's merely started, not a save: a few bytes, all
    together (a clock status). A real save that changes only a little (a flag, a high score) also changes the save's
    checksum somewhere else in the file, so it's taken as a save and never overwritten as "only opened"."""
    if a is None or b is None or len(a) != len(b):
        return False
    diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    return not diff or diff[-1] - diff[0] < OPENED_BYTES


def blocks_from(now, before, new, size=256):
    """Every 256 bytes of `now` are those of `before` or of `new`: what writing `new` over `before` page by page leaves
    when it stops partway (and not a save of its own)."""
    if not (len(now) == len(before) == len(new)):
        return False
    return all(now[i:i + size] in (before[i:i + size], new[i:i + size]) for i in range(0, len(now), size))


def agreed_file(key):
    """The save both sides last agreed on, for GB/GBC/GBA pairs: kept on the hub (saves live only on the hub), so a
    game that's only been opened on the 3DS can be told from one that's been saved."""
    return os.path.join(CFG["conflicts"], "agreed", "3ds", path_id(key)[:16] + ".sav")


def set_base(e, h):
    if e.get("base") == h:
        return
    if e.get("base"):
        e["hist"] = [e["base"]] + [x for x in e.get("hist", []) if x not in (h, e["base"])][:HIST - 1]
    e["base"] = h


LAUNCH_INI = "/_nds/nds-bootstrap.ini"   # rewritten by every game start (see Pass.run)
SECTOR_WRITTEN = ("nds", "gba", "gb", "gbc")   # saves written in place (nds-bootstrap, GBARunner2, mGBA in a GB/GBC
# title): their size and time don't change, so they're compared by content when the game may have been played
GB_RECHECK = 600   # and every GB/GBC title's save on the 3DS (32 KB each) is compared this often anyway
RECHECK_BUDGET = 4 * 1024 * 1024   # bytes of saves downloaded a pass for "every save" (*) after a game start; more next pass
VERIFY_MAX = 1024 * 1024   # a save written to the SD card is read back and compared up to this size
WRITE_TRIES = threeds_saves.WRITE_TRIES   # a write to the 3DS cut short is done again this many times, then held
# A DS cartridge's save chip has no file time: it's read when the card was just put in, when the 3DS has just (re)started
# (it does after every DS game, which runs in DS mode), when the cloud save changed, and this often regardless.
CART_RECHECK = 1800
CART_SIZES = [512, 8192, 65536, 131072, 262144, 262144, 524288, 524288, 1048576, 8388608, 524288, 262144]   # by chip type
CART_MAX = 1048576   # an 8 MB chip isn't read every pass over Wi-Fi (no game the user has; left for later)


def launched_games(dev):
    """The game a start just launched, as save base names, from nds-bootstrap.ini (SAV_PATH for a DS game; the .gba in
    HOMEBREW_ARG for GBARunner2; NDS_PATH as well). {"*"} (every DS/GBA save) when it can't be read or names none."""
    import re
    try:
        text = dev.get(LAUNCH_INI).decode("utf-8", "replace")
    except Exception:
        return {"*"}
    names = {os.path.splitext(v.strip().replace("\\", "/").rsplit("/", 1)[-1])[0].lower()
             for k, v in re.findall(r"(?im)^\s*(SAV_PATH|NDS_PATH|HOMEBREW_ARG)\s*=\s*(.+?)\s*$", text)
             if "/_nds/" not in v.replace("\\", "/").lower()}   # GBARunner2 itself (NDS_PATH for a GBA game), not a game
    names.discard("")
    return names or {"*"}


class Pass:
    """One sync pass over every pair while the 3DS is reachable."""

    def __init__(self, dev, st):
        self.dev, self.st, self.wrote_folders, self.status, self.events, self.roms = dev, st, set(), {}, [], {}
        self.checked, self.incomplete, self.pending = set(), False, set()
        self.swept, self.swept_later = 0, set()   # bytes downloaded for the "every save" recheck; saves left for later
        self.carry = set()   # games not looked at this pass (open on the 3DS): what they showed last time stays
        self.media = {}      # saves the 3DS holds on a game card, for the dashboard: "card", or "installed" when it has the game too

    def run(self):
        # GBARunner2 and nds-bootstrap write a save into the .sav's existing sectors: its size and time never change
        # after the file is made, so "unchanged size and time" doesn't mean unchanged. Every start of a game
        # (TWiLight Menu++ or a HOME Menu icon) rewrites nds-bootstrap.ini, which names the game: when it changed,
        # that game's save is downloaded and compared by content (every DS/GBA save if the ini names none). What's
        # still to recheck is kept in the state until it has really been compared, so a pass that couldn't reach the
        # NAS, or failed on that pair, tries again next time instead of trusting the unchanged size and time.
        # The ini only names the LAST game started: play two DS games before the 3DS checks in (DS mode has no module)
        # and the first one's save would never be looked at. So a changed ini also has every other DS/GBA save compared
        # ("*"), the named game first and the rest within RECHECK_BUDGET a pass (what's left is carried on by name).
        # The trigger and what it asks for are written to the state together, before anything else can fail: a pass
        # cut short can't use up the trigger and forget the games.
        ini = self.dev.stat(LAUNCH_INI)
        launch = f"{ini['size']}|{int(ini['mtime'])}" if ini else None
        pending = set(self.st.get("recheck") or [])
        if launch != self.st.get("launchsig"):
            pending |= (launched_games(self.dev) | {"*"}) if ini else {"*"}
            self.st["launchsig"], self.st["recheck"] = launch, sorted(pending)
        # A write to the 3DS that was cut short is only finished on its own if nothing could have been played on it
        # since: a restart (DS games run in DS mode, so the 3DS restarts after one) or a game running rules that out.
        if getattr(self.dev, "woke", False) or (getattr(self.dev, "running_title", "0") or "0").strip("0"):
            for e in self.st.get("pairs", {}).values():
                if isinstance(e, dict) and e.get("writing"):
                    e["writing"]["touched"] = True
        # A GB/GBC game installed as its own title saves through mGBA, which writes into the .sav in place: one seen
        # running now or at the last check-in has its save compared by content (and all of them now and then, for a
        # game played and closed between two check-ins)
        running = (getattr(self.dev, "running_title", "0") or "0").lower()
        vct = self.st.get("device", {}).get("vcTitles") or {}
        for tid in {running, self.st.get("lastRunning")} - {None}:
            if (vct.get(tid) or {}).get("system") in ("gb", "gbc"):
                pending.add(vct[tid]["base"].lower())
        self.st["lastRunning"] = running
        if time.time() - self.st.get("gbRecheck", 0) > GB_RECHECK:
            pending |= {v["base"].lower() for v in vct.values() if v.get("system") in ("gb", "gbc")}
            self.st["gbRecheck"] = time.time()
        self.pending = pending
        sd = self.st.get("device", {}).get("sd") or []
        off = disabled_platforms()
        for s in SYSTEMS:
            if s["folder"] in off:
                continue
            folders = [s["roms"]] + sorted({x["path"].rsplit("/", 1)[0] or "/" for x in sd if x["system"] == s["id"]} - {s["roms"]})
            for folder in folders:
                self.system(dict(s, roms=folder, default=folder == s["roms"]))
        self.vc_pairs(off)
        self.cart_pair(off)
        # everything was looked at: nothing left to recheck (a named game that has no save here is dropped too). Saves
        # the budget left for later are carried on by name, in place of "every save".
        left = pending - self.checked
        if self.swept_later:   # ("*" stays as well when some saves couldn't be looked at at all this pass)
            left = (left if self.incomplete else left - {"*"}) | self.swept_later
        self.st["recheck"] = sorted(left) if self.incomplete or self.swept_later else []
        return self.status

    def cart_pair(self, off):
        """The DS cartridge in the slot: its save chip <-> the DS cloud save of that game, through the same rules as
        every other pair. Read only: nothing is ever written to a cartridge (the cloud being newer shows as behind)."""
        cart = self.st.get("device", {}).get("dsCart") or {}
        nds = next((x for x in SYSTEMS if x["id"] == "nds"), None)
        if not cart.get("base") or cart.get("error") or cart.get("type", -1) < 0 or not nds or nds["folder"] in off:
            return
        if cart["size"] > CART_MAX:
            if not self.st.get("cartTooBig") == cart["code"]:
                self.st["cartTooBig"] = cart["code"]
                log(f"cart|{cart['base']}: its save chip is {cart['size'] // 1024} KB: not read every pass (not supported yet)")
            return
        nas_dir = os.path.join(CFG["nas"], nds["nas"])
        if not os.path.isdir(nas_dir):
            self.incomplete = True
            return
        trig = self.st.setdefault("cartTrig", {})
        now = time.time()
        if trig.get("code") != cart["code"] or getattr(self.dev, "woke", False) or now - trig.get("at", 0) > CART_RECHECK:
            trig.update(code=cart["code"], at=now, n=trig.get("n", 0) + 1)
        i3 = {"size": cart["size"], "mtime": trig["n"], "when": now}   # the count stands in for a file time: it moves when the chip is to be read again
        try:
            self.pair(dict(nds, cart=cart), cart["base"], "cart", i3, os.path.join(nas_dir, cart["base"] + ".sav"))
            self.fine(f"cart|{cart['base']}")
        except Exception as ex:
            self.trouble(f"cart|{cart['base']}", ex)
        self.media.update(cart_media(self.st.get("device", {}), self.status))

    def trouble(self, key, ex):
        """One pair failed. The connection to the 3DS gone: the check-in ends (raised again). Anything else (the 3DS
        refusing that one save, the hub refusing a file): logged, once per kind of trouble, and the other pairs go on."""
        if link_lost(self.dev, ex):
            raise ex
        self.incomplete = True
        why = str(ex) if isinstance(ex, ModuleRefused) else f"{type(ex).__name__}: {ex}" if not isinstance(ex, OSError) else str(ex)
        notes = self.st.setdefault("refused", {})
        if notes.get(key) != why:
            notes[key] = why
            log(f"{key}: error {why}")

    def fine(self, key):
        self.st.get("refused", {}).pop(key, None)

    def vc_pairs(self, off):
        """GBA games installed as Virtual Console titles: each title's save <-> its GBA cloud save. Read from the 3DS
        every pass as two small headers; the save itself only when its save count moved (or the cloud's changed)."""
        vct = self.st.get("device", {}).get("vcTitles") or {}
        if not vct or getattr(self.dev, "version", 0) < 12:
            return
        gba = next((x for x in SYSTEMS if x["id"] == "gba"), None)
        if not gba or gba["folder"] in off:
            return
        installed = {t["tid"].lower(): t["media"] for t in self.st.get("device", {}).get("titles") or []}
        mine = {tid: vc for tid, vc in vct.items() if tid in installed and vc.get("system", "gba") == "gba"}
        nas_dir = os.path.join(CFG["nas"], gba["nas"])
        if mine and not os.path.isdir(nas_dir):
            self.incomplete = True
            return
        for tid, vc in sorted(mine.items()):
            try:
                self.pair(dict(gba, vc=(tid, installed[tid])), vc["base"], f"vc:{tid}", None, os.path.join(nas_dir, vc["base"] + ".sav"))
                self.fine(f"gba-vc|{vc['base']}")
            except Exception as ex:
                self.trouble(f"gba-vc|{vc['base']}", ex)

    def vc_slot(self, s):
        tid, media = s["vc"]
        try:
            return vcsave.current_slot(lambda off, n: self.dev.vc_read(tid, media, off, n)[1])
        except VcError:
            return None   # no save made yet (the 3DS says so; the connection is fine): as good as an empty container

    def must_recheck(self, s, base, size=0):
        """A save written in place whose unchanged size and time can't be trusted this pass. A game named (just
        started) always; with "*" (every save after a game start) up to RECHECK_BUDGET bytes a pass, the rest noted in
        swept_later for the next pass."""
        if s["id"] not in SECTOR_WRITTEN:
            return False
        if base.lower() in self.pending:
            return True
        if "*" not in self.pending:
            return False
        if self.swept and self.swept + size > RECHECK_BUDGET:
            self.swept_later.add(base.lower())
            return False
        self.swept += size
        return True

    def system(self, s):
        roms = self.dev.list(s["roms"])
        rom_bases = {os.path.splitext(n)[0] for n, i in roms.items() if i["type"] == "file" and n.lower().endswith(s["ext"])}
        if s.get("default", True):
            self.roms[s["id"]] = {n: i["size"] for n, i in roms.items() if i["type"] == "file" and n.lower().endswith(s["ext"])}
        on3ds = {}   # base -> (3ds path, info)
        for sub in s["saves"]:
            folder = s["roms"] + ("/" + sub if sub else "")
            listing = roms if not sub else self.dev.list(folder)
            for n, i in listing.items():
                if i["type"] == "file" and n.lower().endswith(".sav") and i["size"] > 0:
                    on3ds.setdefault(os.path.splitext(n)[0], (f"{folder}/{n}", i))
        # A pair exists when the 3DS has a save, or has the game and the cloud has its save. A game installed as its
        # own 3DS title (GB/GBC) counts as having the game: its cloud save goes on before it's first started.
        if s.get("default", True):
            installed = {t["tid"].lower() for t in self.st.get("device", {}).get("titles") or []}
            rom_bases |= {v["base"] for t, v in (self.st.get("device", {}).get("vcTitles") or {}).items()
                          if v.get("system") == s["id"] and t in installed}
        if not on3ds and not rom_bases:
            return   # none of this system's games or saves on the 3DS: nothing to pair (its cloud folder isn't needed)
        nas_dir = os.path.join(CFG["nas"], s["nas"])
        if not os.path.isdir(nas_dir):
            log(f"{s['id']}: NAS folder not reachable, skipped")
            self.incomplete = True
            return
        bases = set(on3ds) | {b for b in rom_bases if os.path.isfile(os.path.join(nas_dir, b + ".sav"))}
        running = getattr(self.dev, "running_title", "0").lower()
        open_now = {v["base"] for t, v in (self.st.get("device", {}).get("vcTitles") or {}).items()
                    if t == running and v.get("system") == s["id"]} if s.get("default", True) else set()
        for base in sorted(bases):
            is_open = base in open_now
            if is_open:
                # the game is open on the 3DS: nothing is written to it until it's closed (its emulator would write the
                # save it has in memory over it), but a save made on it goes to the cloud once it has settled
                self.incomplete = True
                self.carry.add(f"{s['folder']}|{base}.sav")
            default = f"{s['roms']}/{s['saves'][0]}/{base}.sav" if s["saves"][0] else f"{s['roms']}/{base}.sav"
            p3, i3 = on3ds.get(base, (default, None))
            try:
                if self.pair(s, base, p3, i3, os.path.join(nas_dir, base + ".sav"), is_open) is False:
                    self.incomplete = True
                elif s["id"] in SECTOR_WRITTEN and base.lower() not in self.swept_later:
                    self.checked.add(base.lower())
                self.fine(f"{s['id']}|{base}")
            except Exception as ex:   # one bad pair must not stop the rest (but a lost connection ends the check-in)
                self.trouble(f"{s['id']}|{base}", ex)

    def intend(self, e, kind, to, was, **more):
        """A write to the 3DS about to start: noted in the state (and the state saved) first, so the next pass knows,
        if it was cut short, that the 3DS's odd-looking save is a write to finish and not a save someone made."""
        old = e.get("writing") or {}
        e["writing"] = w = dict(more, kind=kind, to=to, frm=was, tries=old.get("tries", 0) if old.get("to") == to else 0)
        save_state(self.st)
        return w

    def cut_short(self, w, sig, slot, d3, dn):
        """Whether the 3DS's save is what that write left when it was cut short, with nothing played since.
        put (a file on the SD card): it's swapped in whole, so only a read-back that didn't match leaves an odd file;
          it counts if the file is as the write left it (same size and time) and the 3DS hasn't restarted or run a
          game since (DS and GBA games write their saves in place without changing either).
        vc (a Virtual Console title): written into the slot in place; the slot is the same one with the same save count
          (a game saving moves to the other slot with a higher count).
        cart (a DS game card): written page by page; every 256 bytes are those of the card's save before (its backup)
          or of the one being written, and the 3DS hasn't restarted since (a DS game runs in DS mode)."""
        if d3 is None:
            return False
        kind = w.get("kind")
        if kind == "put":
            return not w.get("touched") and bool(w.get("sig")) and w["sig"] == sig
        if kind == "vc":
            return slot is not None and w.get("slot") == [slot[0], slot[3]]
        if kind == "cart":
            try:
                with open(w.get("backup") or "", "rb") as f:
                    before = f.read()
            except OSError:
                return False
            return not w.get("touched") and blocks_from(d3, before, dn)
        return False

    def pair(self, s, base, p3, i3, pn, is_open=False):
        vc, cart = s.get("vc"), s.get("cart")
        key = f"gba-vc|{base}" if vc else f"cart|{base}" if cart else f"{s['id']}|{base}" if s.get("default", True) else f"{s['id']}|{s['roms']}|{base}"
        e = self.st["pairs"].setdefault(key, {})
        rel = os.path.basename(pn)
        st_n = os.stat(pn) if os.path.isfile(pn) else None
        if st_n and st_n.st_mtime > time.time() + 120:   # dated in the future (once stamped with the 3DS's clock): now
            os.utime(pn, (time.time(), time.time()))
            log(f"{rel}: was dated in the future; re-dated to now")
            st_n = os.stat(pn)
        if st_n and 0 <= time.time() - st_n.st_mtime < 3:
            return False   # NAS file still being written by Syncthing or a bridge: not compared this pass
        slot = None
        if vc:   # a Virtual Console title: its save container's current slot stands in for the save file
            slot = self.vc_slot(s)
            if slot is None:   # not started and closed on the 3DS yet: there's no save to read or write into
                e["nosave"] = True
                return
            e.pop("nosave", None)
            i3 = {"size": slot[2], "mtime": slot[3], "when": time.time()}   # the save count changes whenever it saves
        # The hub copy is read every pass (local and cheap). The 3DS copy is only downloaded when its size or time
        # changed: the 3DS can't write a save without its clock moving the time, and its Wi-Fi is slow.
        dn = open(pn, "rb").read() if st_n else None
        dn_full = dn
        if vc and dn is not None:
            dn = vcsave.fit(dn, slot[2])   # compared as the title's save: an emulator's clock data after it set aside
        hn = md5(dn) if dn is not None else None
        if dn is not None:
            e.pop("missing", None)   # the cloud save is there: a later moment when it isn't starts from nothing
        sig = f"{i3 and i3['size']}|{i3 and int(i3['mtime'])}"
        skey = f"{s['folder']}|{rel}"
        if i3 and e.get("sig") == sig and e.get("insync") and hn == e.get("base") and not self.must_recheck(s, base, i3["size"]):
            self.status[skey] = "current"
            return
        if is_open and not i3:
            return False   # no save on the 3DS yet: nothing to take, and nothing goes to it while it's open
        if (i3 and e.get("held") and e.get("sig") == sig and (e.get("heldsig") or "").startswith(f"{hn}|")
                and os.path.exists(held_file(key)) and not is_chosen(pn, hn)
                and not (s["id"] in CLOCKED and not vc and os.path.isfile(agreed_file(key)))):   # those can settle themselves (below)
            self.status[skey] = "held"   # still waiting for the user; no need to download the 3DS save again
            return
        d3 = (self.dev.vc_read(vc[0], vc[1], slot[0] + vcsave.HEADER, slot[2])[1] if vc else self.dev.ds_read(cart["type"], 0, cart["size"]) if cart
              else self.dev.get(p3)) if i3 else None
        if d3 is not None and not vc and not cart and len(d3) != i3["size"]:
            # a read cut short (ftpd doesn't say how much is coming) would look like a new, broken save from the 3DS
            raise IOError(f"read {len(d3)} bytes of {p3} but the 3DS lists {i3['size']}: looked at again next pass")
        if cart and d3 is not None:
            if blank_save(d3):   # a chip never saved to (or wiped): no save to take; the cloud's can't go on it (read only)
                if dn is not None:
                    self.status[skey] = "older"
                else:
                    self.status.pop(skey, None)
                e["sig"] = sig
                return
            if dn is not None and len(dn) != len(d3):   # the chip and the cloud save aren't the same size: one of them isn't what it seems
                if e.get("sizeNote") != (len(d3), len(dn)):
                    e["sizeNote"] = (len(d3), len(dn))
                    log(f"{key} : the cartridge's chip reads {len(d3)} bytes but the cloud save is {len(dn)}: left alone (check the game's save type)")
                self.status[skey] = "older"
                e["sig"] = sig
                return
        h3 = md5(d3) if d3 is not None else None
        if cart and h3 not in (hn, e.get("base")):
            # Something new on the game card: read it again before it counts. A card that isn't sitting right gives
            # different bytes each time, which would otherwise go to the cloud as a save.
            if md5(self.dev.ds_read(cart["type"], 0, cart["size"])) != h3:
                if e.get("unsteady") != h3:
                    e["unsteady"] = h3
                    log(f"{key} : the game card's save read differently twice (is the card in properly?): left alone this time")
                return False
            e.pop("unsteady", None)
        if is_open and h3 and h3 not in (hn, e.get("base")) and e.get("open3") != h3:
            e["open3"] = h3   # saved while the game is still open: taken once it reads the same at the next check-in
            return False
        # GB/GBC/GBA: also compared without the emulators' clock block (mGBA rewrites it whenever a game is opened)
        clocked = s["id"] in CLOCKED and not vc
        c3 = md5(save_core(d3)) if clocked and d3 is not None else h3
        cn = md5(save_core(dn)) if clocked and dn is not None else hn
        seen3 = {e.get("last3ds"), e.get("base"), (e.get("heldsig") or "|").split("|")[1] or None} - {None}   # 3DS saves known before now
        seen3c = {e.get("basecore"), e.get("heldcore3")} - {None}
        e["last3ds"] = h3 or e.get("last3ds")

        def done(h, now_sig=None, data=None):
            if clocked and data is not None:
                core = save_core(data)
                af = agreed_file(key)
                try:
                    if not os.path.isfile(af) or open(af, "rb").read() != core:
                        os.makedirs(os.path.dirname(af), exist_ok=True)
                        threeds_saves.write_durable(af, core)
                except OSError as ex:
                    log(f"{key} : couldn't keep the agreed save: {ex}")
            set_base(e, h)
            e["basecore"] = c3 if h == h3 else cn if h == hn else (md5(save_core(data)) if clocked and data is not None else h)
            e["insync"] = True
            e["last3ds"] = h
            e.pop("missing", None)
            e.pop("writing", None)
            e["sig"] = now_sig or sig
            if s.get("progress") == "gen3" and data is not None:
                e["basep"] = gen3_counter(data)
            clear_chosen(pn)
            if e.get("held") or os.path.exists(held_file(key)):
                clear_held(key, e)
            self.status[skey] = "current"

        def hold(why):
            hf = held_file(key)
            hsig = f"{hn}|{h3}"
            e["heldcore3"] = c3
            if e.get("heldsig") != hsig or not os.path.exists(hf):
                os.makedirs(os.path.dirname(hf), exist_ok=True)
                rid = os.path.splitext(os.path.basename(hf))[0]
                ext = os.path.splitext(pn)[1]
                old = {}
                try:
                    with open(hf, encoding="utf-8-sig") as f:
                        old = json.load(f)
                except (OSError, ValueError):
                    pass
                copy = f"{rid}.3ds{ext}"
                with open(os.path.join(os.path.dirname(hf), copy), "wb") as f:
                    f.write(d3)
                prog = (lambda b: gen3_counter(b)) if s.get("progress") == "gen3" else (lambda b: None)
                now = datetime.now().astimezone().isoformat()
                rec = {"id": rid, "bridge": "3ds", "folder": s["folder"], "key": key, "created": old.get("created", now), "updated": now,
                       "versions": [
                           {"vid": "cloud", "label": "Cloud save", "path": pn, "copy": None, "hash": hn, "size": len(dn),
                            "modified": iso(st_n.st_mtime), "progress": prog(dn)},
                           {"vid": "3ds", "label": DEV["label"] + (" (Virtual Console)" if vc else " (DS cartridge)" if cart else ""), "device": DEV["id"], "path": pn, "copy": copy,
                            "hash": h3, "size": len(d3), "modified": iso(i3.get("when") or from_3ds_clock(i3["mtime"])), "progress": prog(d3)}]}
                with open(hf + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(rec, f, indent=1)
                threeds_saves.replace(hf + ".tmp", hf)
                e["heldsig"] = hsig
            e["held"], e["insync"], e["sig"] = True, False, sig
            if not e.get("heldlogged"):
                log(f"{key} : {why} - held, nothing overwritten; choose on the dashboard")
                self.events.append(("held", base))
                e["heldlogged"] = True
            self.status[skey] = "held"

        def to_3ds(why):
            if is_open:   # the cloud has newer: it goes on once the game is closed
                self.status[skey] = "behind"
                return False
            if cart and (getattr(self.dev, "version", 0) < 15 or cart["type"] == 9):
                # a module that can't write a game card (or an 8 MB chip): the cloud's newer save just shows as not on it yet
                if e.get("roNote") != hn:
                    e["roNote"] = hn
                    log(f"{key} : the cloud save is newer than the cartridge's ({why}); this 3DS can't write a cartridge yet, so it stays as it is")
                self.status[skey] = "older"   # the dashboard says so, rather than "syncing now"
                e["sig"] = sig
                return False
            if cart:
                # Onto the game card's chip: the cart's own save was backed up above; written page by page with the
                # console kept awake, then read back and compared before it counts.
                bk = backup(s, rel, d3, "from-3ds-" + why) if d3 is not None else None
                self.intend(e, "cart", hn, h3, backup=bk)
                wrote = self.dev.ds_write(cart["type"], dn)
                check = self.dev.ds_read(cart["type"], 0, cart["size"])
                if check != dn:
                    log(f"{key} : cloud -> cartridge ({why}) didn't read back the same: written again next pass")
                    self.status[skey] = "older"
                    return False
                log(f"{key} : cloud -> cartridge ({why})" + (f", {wrote[0]} of {wrote[1]} pages rewritten" if wrote else ""))
                post_event({"folder": s["folder"], "rel": rel, "text": "Written onto the DS cartridge in the 3DS" + (f" ({why})" if why not in ("replaced", "new") else "")})
                self.events.append(("down", base))
                done(hn, sig, dn)
                return
            if d3 is not None:
                backup(s, rel, d3, "from-3ds-" + why)
            if vc:   # into the current slot, which the 3DS then signs for itself
                self.intend(e, "vc", hn, h3, slot=[slot[0], slot[3]])
                self.dev.vc_write(vc[0], vc[1], slot[0] + vcsave.HEADER, dn, slot[0] + 0x10, vcsave.slot_hash(slot[1], dn))
                new_i3 = i3
            else:
                w = self.intend(e, "put", hn, h3)
                self.dev.put(p3, dn)
                new_i3 = self.dev.stat(p3)
                w["sig"] = f"{new_i3 and new_i3['size']}|{new_i3 and int(new_i3['mtime'])}"
                if len(dn) <= VERIFY_MAX and self.dev.get(p3) != dn:
                    # read back and compared before it counts: what's on the SD card isn't what was sent
                    log(f"{key} : cloud -> 3DS ({why}) didn't read back the same: written again next pass")
                    self.status[skey] = "behind"
                    return False
            log(f"{key} : cloud -> 3DS ({why})")
            post_event({"folder": s["folder"], "rel": rel, "text": "Sent to the 3DS (TWiLight Menu++)" + (f" ({why})" if why not in ("replaced", "new") else "")})
            self.events.append(("down", base))
            done(hn, f"{new_i3 and new_i3['size']}|{new_i3 and int(new_i3['mtime'])}", dn)

        def to_nas(why):
            if dn is not None:
                backup(s, rel, dn, why)
            # Stamped with now: the 3DS's own file times can't be used (GBARunner2's are 2018-01-01, and the 3DS clock
            # is local time, so its times read 11 hours ahead and the PC's save bridges would wait on the file for ever).
            # Now is when this save reached the cloud, so in a Syncthing conflict (newer time wins) it isn't taken
            # for the older one.
            stamp = time.time()
            out = d3 + dn_full[len(d3):] if vc and dn_full and len(dn_full) > len(d3) else d3   # an emulator's clock data kept
            write_nas(pn, out, stamp)
            record_origin(self.st, s["folder"], rel, out)
            self.wrote_folders.add(s["folder"])
            log(f"{key} : 3DS -> cloud ({why})")
            post_event({"folder": s["folder"], "rel": rel, "text": ("Copied from the DS cartridge in the 3DS to the cloud" if cart else "Copied from the 3DS to the cloud")
                        + (f" ({why})" if why not in ("replaced", "new") else "")})
            self.events.append(("up", base))
            done(h3, sig, d3)

        if h3 and h3 == hn:
            return done(h3, data=d3)
        if clocked and c3 and c3 == cn:   # the same save, only the clock block differs: nothing to copy either way
            return done(h3, data=d3)
        w = e.get("writing")
        if w:
            if hn == w.get("to") and h3 != hn and w.get("tries", 0) < WRITE_TRIES and self.cut_short(w, sig, slot, d3, dn):
                # The last write of this save to the 3DS was cut short (Wi-Fi gone, the 3DS asleep) and nothing has
                # been played on it since: finished now, rather than held as two different saves (the part-written
                # one isn't a save anybody made)
                w["tries"] = w.get("tries", 0) + 1
                log(f"{key} : the last write to the 3DS was cut short: written again")
                return to_3ds("retry")
            e.pop("writing", None)
        if vc and d3 is not None and vcsave.blank(d3):
            # A title that has only been started (nothing saved in it yet): the cloud's save goes in; with no cloud save
            # there's nothing to sync yet (an empty save isn't put in the cloud).
            return to_3ds("new") if dn is not None else None
        if not (h3 and hn):
            if h3:   # only on the 3DS: the hub must look missing twice, a few seconds apart, before we create it
                if not threeds_saves.missing_long_enough(e) or os.path.isfile(pn):
                    return
                return to_nas("new")
            if hn:
                return to_3ds("new")
            return
        e.pop("missing", None)
        if is_chosen(pn, hn):   # the user chose the cloud save on the dashboard (a conflict answer or a slot made active)
            if seen3 and h3 not in seen3 and c3 not in seen3c:
                # ...but the 3DS has saved since (chose a save, played it, saved): new progress, so the choice is done
                clear_chosen(pn)
                log(f"{key} : the 3DS saved after your choice on the dashboard: that's new progress, the choice is done")
            else:
                return to_3ds("chosen")
        if clocked and d3 is not None and dn is not None:
            # Opening a game can change a few bytes of its save (Pokemon Crystal's clock status): measured against the
            # save both sides last agreed on, a side that's only been opened hasn't saved, and the other side's real
            # save goes over it (a copy of what it replaces is backed up first, as always).
            try:
                agreed = open(agreed_file(key), "rb").read()
            except OSError:
                agreed = None
            if agreed is not None:
                o3, on = nearly_same(save_core(d3), agreed), nearly_same(save_core(dn), agreed)
                if o3 and on:   # neither has really saved since: leave both as they are
                    e["insync"], e["sig"] = True, sig
                    if e.get("held") or os.path.exists(held_file(key)):
                        clear_held(key, e)
                    self.status[skey] = "current"
                    return
                if o3:
                    return to_3ds("replaced")
                if on:
                    return to_nas("replaced")
        if os.path.exists(held_file(key)):
            return hold("still two different saves")
        if s.get("progress") == "gen3":
            c3, cn = gen3_counter(d3), gen3_counter(dn)
            if c3 is not None and cn is not None:
                if c3 == cn:
                    e["insync"], e["sig"], e["basep"] = True, sig, c3   # same progress, re-written bytes: leave both
                    self.status[skey] = "current"
                    return
                bp = e.get("basep")
                if bp is not None:   # which side saved since they last agreed?
                    n3, nn = c3 != bp, cn != bp
                    if n3 and not nn:
                        return to_3ds("stale") if c3 < bp else to_nas("replaced")
                    if nn and not n3:
                        return to_nas("stale") if cn < bp else to_3ds("replaced")
                    return hold(f"both sides saved since they last agreed (save #{c3} and #{cn})")
                if not e.get("base"):
                    return hold(f"two different saves met for the first time (save #{c3} and #{cn})")
                return to_nas("older-save") if c3 > cn else to_3ds("older-save")
        base_h, hist = e.get("base"), e.get("hist", [])
        if hn and hn != base_h and hn in seen3 and hn != h3:
            # The cloud now holds a save the 3DS itself had: the user picked the 3DS version on the dashboard. That's
            # the agreed point from here (the old one goes into the history, so a stale write-back is still caught), so
            # a save the 3DS made since (a game played straight after the choice, before it could check in) is plainly
            # newer and isn't held again.
            set_base(e, hn)
            base_h, hist = hn, e.get("hist", [])
            e.pop("held", None)
        new3, newn = h3 != base_h, hn != base_h
        if clocked and e.get("basecore"):   # a change to the clock block alone isn't new progress
            new3, newn = new3 and c3 != e["basecore"], newn and cn != e["basecore"]
        if new3 and not newn:
            return to_3ds("stale") if h3 in hist else to_nas("replaced")
        if newn and not new3:
            return to_nas("stale") if hn in hist else to_3ds("replaced")
        if new3 and h3 in hist and not (hn in hist):
            return to_3ds("stale")
        if newn and hn in hist and not (h3 in hist):
            return to_nas("stale")
        if not base_h:
            return hold("two different saves met for the first time")
        return hold("both sides changed since they last agreed")


OFFLINE = {"thread": None, "result": None, "at": 0, "gen": 0}   # gen: bumped by each check-in, so an older read is dropped
OFFLINE_LOCK = __import__("threading").Lock()   # the worker thread and the main loop both touch OFFLINE
OFFLINE_EVERY = 600


def offline_status_in_background(st):
    """offline_status reads every save on the hub, which takes minutes from the hub (its SMB caching is off). Done
    in the main loop, the 3DS's check-ins went unanswered meanwhile ("Hub not reachable"), so it runs on its own
    thread at most every 10 minutes. Returns a finished result to show, else None."""
    import threading
    with OFFLINE_LOCK:
        res, OFFLINE["result"] = OFFLINE["result"], None
    busy = OFFLINE["thread"] is not None and OFFLINE["thread"].is_alive()
    if not busy and time.time() - OFFLINE["at"] > OFFLINE_EVERY:
        snap = {"pairs": json.loads(json.dumps(st.get("pairs", {}))),   # its own copy: the main loop keeps changing st
                "device": {"dsCart": dict(st.get("device", {}).get("dsCart") or {})},
                # whose folders: taken now (the admin's), as a keyed 3DS's check-in swaps them while this runs
                "where": {"nas": CFG["nas"], "systems": [dict(x) for x in SYSTEMS], "folderId": threeds_saves.FOLDER_ID}}
        gen = OFFLINE["gen"]

        def work():
            try:
                out = offline_status(snap)
                with OFFLINE_LOCK:
                    if OFFLINE["gen"] == gen:
                        OFFLINE["result"] = out
            except Exception as ex:
                log(f"offline status: {type(ex).__name__}: {ex}")
        OFFLINE["at"] = time.time()
        OFFLINE["thread"] = threading.Thread(target=work, daemon=True)
        OFFLINE["thread"].start()
    return res


def cart_media(dv, status):
    """For the dashboard: the save of the DS cartridge in the slot (last in it, while the 3DS is away) is on the game
    card, or "installed" when a ROM of that name on the SD card plays the same save. Only a save with a status."""
    cart = dv.get("dsCart") or {}
    nds = next((x for x in SYSTEMS if x["id"] == "nds"), None)
    skey = f"{nds['folder']}|{cart['base']}.sav" if nds and cart.get("base") else None
    if skey not in status:
        return {}
    on_sd = any(x.get("system") == "nds" and os.path.splitext(x["path"].rsplit("/", 1)[-1])[0].lower() == cart["base"].lower()
                for x in dv.get("sd") or [])
    return {skey: "installed" if on_sd else "card"}


def offline_status(st):
    """While the 3DS can't be reached: a game is 'behind' on it when the cloud save differs from what it last had.
    st["where"]: whose NAS folders to read, fixed when the read began (never another person's, mid-read)."""
    where = st.get("where") or {"nas": CFG["nas"], "systems": SYSTEMS, "folderId": threeds_saves.FOLDER_ID}
    nas, systems, folder_id = where["nas"], where["systems"], where["folderId"]
    out = {}
    cart = ((st.get("device") or {}).get("dsCart") or {}).get("base")
    for key, e in st["pairs"].items():
        sid, base = key.split("|", 1)
        if sid == "cart":   # the DS cartridge last in the slot (no other card's): its save, like a DS save on the SD card
            if base != cart:
                continue
            sid = "nds"
        if sid == "3ds":   # a 3DS game's save: its cloud files keep the state they had at the last check-in
            tid = base
            d = threeds_saves.title_dir(nas, tid)
            # one look at the folder per game, not one per file (a 150-file save made that 22,500 NAS look-ups)
            state = "held" if e.get("held") else None
            for root, _, fs in os.walk(d) if os.path.isdir(d) else []:
                for fn in fs:
                    if state is None:
                        state = "current" if e.get("cloudsig") == threeds_saves.cloud_sig(nas, tid) else "behind"
                    rel = os.path.relpath(os.path.join(root, fn), d).replace("\\", "/")
                    out[f"{folder_id}|{threeds_saves.rel_prefix(tid)}{rel}"] = state
            continue
        base = base.rsplit("|", 1)[-1]   # ROMs outside the default folder: "<system>|<folder>|<name>"
        s = next((x for x in systems if x["id"] == sid), None)
        if not s:
            continue
        pn = os.path.join(nas, s["nas"], base + ".sav")
        try:
            with open(pn, "rb") as f:
                hn = md5(f.read())
        except OSError:
            continue
        out[f"{s['folder']}|{base}.sav"] = "held" if e.get("held") else "current" if hn == e.get("last3ds") else "behind"
    return out


def restart_if_updated(stamp):
    files = [os.path.abspath(__file__), os.path.join(os.path.dirname(os.path.abspath(__file__)), "n3ds.py"),
             os.path.join(os.path.dirname(os.path.abspath(__file__)), "threeds_saves.py")]
    now = [os.path.getmtime(f) for f in files if os.path.exists(f)]
    if now != stamp:
        time.sleep(2)
        log("script updated on disk - restarting with the new version")
        import subprocess
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([sys.executable, os.path.abspath(__file__)], creationflags=flags, close_fds=True)
        sys.exit(0)


def short_name(base):
    """'Pokemon - White Version (USA, Europe) (NDSi Enhanced)' -> 'Pokemon - White Version'"""
    import re
    return re.sub(r"\s*[\(\[].*$", "", base).strip() or base


def note_text(events):
    """A HOME Menu notice for what someone asked for on the dashboard (a game, an icon, a mod, a removal), a conflict
    that needs a choice, and a newer save arriving from another device (so you know it's there before you start the
    game). Saves going up to the cloud happen all the time: no notice for those."""
    parts = []
    for kind, label in (("got", "New game"), ("icon", "HOME Menu icon added"), ("mod", "Mod installed"), ("removed", "Removed"),
                        ("down", "Save updated from your other devices"),
                        ("fresh", "Start it once and close it to bring over your cloud save"),
                        ("vcfresh", "Start it once, then quit with the POWER button to bring over your cloud save"),
                        ("held", "Two different saves, choose on the dashboard")):
        names = sorted({short_name(b) for k, b in events if k == kind})
        if names:
            parts.append(f"{label}: {', '.join(names)}.")
    return " ".join(parts)


# ---------------------------------------------------------------- Library jobs (written by the dashboard)

def jobs(kind):
    out = []
    d = CFG["transfers"]
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if fn.endswith(".json"):
            try:
                with open(os.path.join(d, fn), encoding="utf-8-sig") as f:
                    j = json.load(f)
            except (OSError, ValueError):
                continue
            if j.get("device") == DEV["id"] and j.get("kind") == kind and j.get("state") in ("queued", "sending"):
                j["_file"] = os.path.join(d, fn)
                out.append(j)
    return sorted(out, key=lambda j: j.get("created", ""))


def save_job(j):
    j["updated"] = datetime.now().astimezone().isoformat()
    path = j.get("_file") or os.path.join(CFG["transfers"], j["id"] + ".json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in j.items() if k != "_file"}, f, indent=1)
    threeds_saves.replace(path + ".tmp", path)   # "Access is denied" for a moment (27 Nov, a dump's job file): tried again


def job_progress(j):
    last = [0.0]

    def cb(sent):
        j["sent"] = sent
        if time.time() - last[0] > 1.5:
            last[0] = time.time()
            save_job(j)
            if time.time() - beat[0] > 30:
                beat[0] = time.time()
                pct = f" {100 * sent // j['size']}%" if j.get("size") else ""
                heartbeat(f"moving {j.get('name')}{pct}")
    beat = [time.time()]
    return cb


def job_failed(j, why, retry=True):
    j["tries"] = j.get("tries", 0) + 1
    j["error"] = why
    j["state"] = "queued" if retry and j["tries"] < 3 else "failed"
    save_job(j)
    log(f"{j['kind']} {j.get('name')}: {why}" + (" - will retry" if j["state"] == "queued" else ""))


def run_sends(dev, st, events):
    free = dev.free()
    for j in jobs("send"):
        if not os.path.exists(j["_file"]):
            continue   # cancelled on the dashboard
        # A problem with the file on the hub is this job's problem only: the check-in carries on.
        try:
            f = open(j["src"], "rb")
            size = os.path.getsize(j["src"])
        except OSError as ex:
            job_failed(j, f"can't read the game on the hub: {ex}", retry=False)
            continue
        with f:
            if free is not None and free < size + 4 * 1024 * 1024:
                job_failed(j, f"Not enough space on the 3DS SD card: needs {size / 1048576:.0f} MB, {free / 1048576:.0f} MB free", retry=False)
                continue
            j.update(state="sending", sent=0, error=None, size=size)
            save_job(j)
            log(f"sending {j['name']} to the 3DS ({size / 1048576:.0f} MB) -> {j['dest']}")
            try:
                dev.put_stream(j["dest"], f, size, progress=job_progress(j))
                info = dev.stat(j["dest"])
                if not info or info["size"] != size:
                    raise IOError("the copy on the 3DS came out the wrong size")
            except (OSError, EOFError) as ex:
                job_failed(j, str(ex))
                raise   # the connection to the 3DS is gone: end this check-in, retry on the next
        j.update(state="done", sent=size)
        save_job(j)
        log(f"sent {j['name']} to the 3DS")
        events.append(("got", j["name"]))
        if j.get("icon") and j.get("system") in ("nds", "gba") and (forwarder.gba_available() if j.get("system") == "gba" else forwarder.available()) \
                and getattr(dev, "version", 0) >= 5:
            try:
                head, ban = icon_from_local(j)
                make_icon(dev, st, j["dest"], head, ban, j.get("name"), art=j.get("art"))
                j["iconDone"] = True
            except (IOError, OSError, RuntimeError) as ex:
                j["iconError"] = str(ex)
                log(f"HOME Menu icon for {j['name']}: {ex}")
            save_job(j)
        if free is not None:
            free -= size


SD_KEEP = re.compile(r"(^|/)(userdata\d*|saves?|cache)/", re.I)   # save folders: only ever added to
SDTREE_BUDGET = 20 * 60   # seconds of copying per check-in; the rest carries on in the next one


SD_LISTING = {}   # sdtree job id -> "listing" while its NAS folder is being read, or the error that stopped it


def sd_manifest(j):
    """The files of an sdtree job's NAS folder as [(path on the SD card relative to dest, NAS path, size)], or None while
    they are still being listed. Listing ~10,000 files over SMB takes minutes, far longer than a 3DS waits on an idle
    connection before it hangs up, so it is never done during a check-in: a thread of its own reads the folder once
    and keeps the list next to the job (<job>.manifest); the copy starts at the next check-in after that."""
    path = j["_file"][:-len(".json")] + ".manifest"
    try:
        with open(path, encoding="utf-8") as f:
            return [tuple(x) for x in json.load(f)]
    except (OSError, ValueError):
        pass
    if j["id"] not in SD_LISTING:   # not while one is listing, nor over the error of one that failed (run_sdtrees reports it)
        SD_LISTING[j["id"]] = "listing"

        def work(src=j["src"], jid=j["id"]):
            try:
                files = []
                for root, dirs, names in os.walk(src, onerror=lambda e: (_ for _ in ()).throw(e)):
                    dirs.sort()
                    for n in sorted(names):
                        p = os.path.join(root, n)
                        info = os.stat(p)
                        files.append((os.path.relpath(p, src).replace(os.sep, "/"), p, info.st_size, int(info.st_mtime)))
                with open(path + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(files, f)
                threeds_saves.replace(path + ".tmp", path)
                SD_LISTING.pop(jid, None)
            except OSError as ex:
                SD_LISTING[jid] = f"can't read the game data on the hub: {ex}"
        threading.Thread(target=work, daemon=True).start()
        log(f"game data for {j['name']}: listing its files on the hub (the copy starts at the next check-in)")
    return None


SD_AHEAD = 32 * 1024 * 1024        # read up to this much from the hub ahead of what is being sent
SD_STREAM_ABOVE = 16 * 1024 * 1024  # files bigger than this are streamed from the hub as they are sent, not read ahead
SD_READERS = 4


def sd_prefetch(todo):
    """The files to send, in order, each with its bytes already read from the hub by reader threads working up to
    SD_AHEAD bytes ahead (None for a big file, which the caller streams). Opening a file on the hub from the hub
    takes a good part of a second, and almost all of a game's data files are small: reading them while the 3DS takes
    the previous ones keeps the Wi-Fi busy instead of waiting on the hub."""
    from concurrent.futures import ThreadPoolExecutor

    def read(path):
        with open(path, "rb") as f:
            return f.read()
    ex = ThreadPoolExecutor(SD_READERS)
    try:
        pending, i, ahead = [], 0, 0
        while True:
            while i < len(todo) and (ahead < SD_AHEAD or not pending):
                item = todo[i]
                i += 1
                if item[2] > SD_STREAM_ABOVE:
                    pending.append((item, None))
                else:
                    pending.append((item, ex.submit(read, item[1])))
                    ahead += item[2]
            if not pending:
                return
            item, fut = pending.pop(0)
            if fut is not None:
                ahead -= item[2]
            yield item, (fut.result() if fut is not None else None)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def run_sdtrees(dev, st, events):
    """A game's own SD card data (the dashboard's Roms/3DS SD DATA/<title id>/, e.g. a port's game files): the folder
    copied onto the SD card as it is laid out. Files already there with the same size are skipped, so a copy that was
    cut short (the 3DS went to sleep, or this check-in's time ran out) carries on where it stopped; files in save
    folders (UserData*, Saves, cache) that the 3DS already has are never overwritten."""
    start = time.time()
    for j in jobs("sdtree"):
        if not os.path.exists(j["_file"]):
            continue
        files = sd_manifest(j)
        if files is None:
            err = SD_LISTING.get(j["id"])
            if err and err != "listing":
                SD_LISTING.pop(j["id"], None)
                job_failed(j, err, retry=False)
            continue
        if not files:
            job_failed(j, "the game data folder on the hub is empty", retry=False)
            continue
        total = sum(f[2] for f in files)
        free = dev.free()
        j.update(state="sending", error=None, size=total, files=len(files),
                 folders=sorted(sd_top_folders(j["dest"], [f[0] for f in files])))   # kept for the ROM scan (sd_data_folders)
        save_job(j)
        log(f"game data for {j['name']}: {len(files)} files, {total / 1048576:.0f} MB -> {j['dest']}")
        prog = job_progress(j)
        listing = {}

        def there(folder):
            if folder not in listing:
                try:
                    listing[folder] = dev.list(folder)
                except (IOError, OSError):
                    listing[folder] = {}
            return listing[folder]
        done, copied, out_of_time = 0, 0, False
        made = set()   # folders made (or checked) on the SD card in this check-in: one MKDIR each, not one per file
        try:
            todo = []
            since = j.get("since") or 0   # the last finished copy of this data to this 3DS (from the dashboard)
            for entry in files:
                rel, path, size = entry[0], entry[1], entry[2]
                if since and len(entry) > 3 and entry[3] < since - 2:
                    done += size   # unchanged on the hub since it was copied: no need to list its folder on the 3DS
                    prog(done)
                    continue
                dest = j["dest"].rstrip("/") + "/" + rel
                folder, name = dest.rsplit("/", 1)
                have = there(folder or "/").get(name)
                if have and have["type"] == "file" and (have["size"] == size or SD_KEEP.search(rel)):
                    done += size
                    prog(done)   # progress (and the bridge's heartbeat) while the SD card's folders are listed
                    continue
                todo.append((rel, path, size, dest, folder or "/"))
            prog(done)
            for (rel, path, size, dest, folder), data in sd_prefetch(todo):
                if time.time() - start > SDTREE_BUDGET:
                    out_of_time = True
                    break
                if free is not None and free < size + 4 * 1024 * 1024:
                    job_failed(j, f"Not enough space on the 3DS SD card for the game data ({(total - done) / 1048576:.0f} MB "
                                  f"still to go, {free / 1048576:.0f} MB free)", retry=False)
                    break
                if folder not in made:
                    dev.makedirs(folder)
                    made.add(folder)
                with (io.BytesIO(data) if data is not None else open(path, "rb")) as fh:
                    dev.put_stream(dest, fh, size, progress=lambda n, base=done: prog(base + n), mkdir=False)
                done += size
                copied += 1
                j["tries"] = 0   # getting somewhere: a dropped connection later starts its retries afresh
                if free is not None:
                    free -= size
        except (OSError, EOFError) as ex:
            job_failed(j, str(ex))
            raise   # the connection to the 3DS is gone: end this check-in, carry on in the next
        if j["state"] == "failed":
            continue
        if out_of_time:
            j.update(state="queued", sent=done)
            save_job(j)
            log(f"game data for {j['name']}: {copied} files copied this time, {done * 100 // total}% there - more next check-in")
            return
        j.update(state="done", sent=total)
        save_job(j)
        try:
            os.remove(j["_file"][:-len(".json")] + ".manifest")
        except OSError:
            pass
        log(f"game data for {j['name']} is on the 3DS ({copied} files copied, the rest were there)")
        events.append(("got", j["name"] + " (game data)"))


DATA_BACKUP_EVERY = 30 * 60   # a game's save folder is looked at this often (listing it takes a while over Wi-Fi)
DATA_BACKUP_BUDGET = 60       # seconds of copying per check-in (the 3DS shows "syncing" meanwhile); the rest goes next time
DATA_FIRST_COPY = 10 * 60     # a game's own starting copies are written within this of its save folder's oldest file
DATA_SAVE_NAMES = {"saves", "save"}


def data_games():
    """The games with their own SD card data on this 3DS (sdtree jobs, not removed): [(name, title id, [folders], NAS data)]."""
    out, seen = [], set()
    d = CFG["transfers"]
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, fn), encoding="utf-8-sig") as f:
                j = json.load(f)
        except (OSError, ValueError):
            continue
        if j.get("kind") != "sdtree" or j.get("device") != DEV["id"] or j.get("removed") or not j.get("folders"):
            continue
        tid = os.path.basename(str(j.get("src") or "").rstrip("/\\")).upper()
        if not re.match(r"^[0-9A-F]{16}$", tid) or tid in seen:
            continue
        seen.add(tid)
        out.append((j.get("name") or tid, tid, list(j["folders"]), j.get("src")))
    return out


def run_data_backups(dev, st, events):
    """The saves of games that keep them as files in their own SD card data (the Sims 1 port: /3ds/sims/Saves), which
    the 3DS's save sync never sees: every file in the game's Saves folder that changed since the last look is copied to
    the hub (CloudSaves/3DS Game Data/<game> (<title id>)/, laid out as on the SD card). A file it replaces is kept in
    _backups/3DS Game Data first. Looked at every DATA_BACKUP_EVERY, at the end of a check-in; a long first copy goes
    on over several check-ins."""
    start = time.time()
    dv = st.setdefault("device", {})
    books = dv.setdefault("dataBackups", {})
    for name, tid, folders, src in data_games():
        rec = books.setdefault(tid, {})
        if time.time() - rec.get("checked", 0) < DATA_BACKUP_EVERY:
            continue
        if time.time() - start > DATA_BACKUP_BUDGET:
            return
        saves = []
        for folder in folders:
            try:
                saves += [folder.rstrip("/") + "/" + n for n, i in dev.list(folder).items() if i["type"] == "dir" and n.lower() in DATA_SAVE_NAMES]
            except (IOError, OSError):
                pass
        known = rec.setdefault("files", {})
        if not saves:
            rec.update(checked=time.time(), name=name)
            continue
        files = []
        for s in saves:   # template folders (the Sims port's web page templates: hundreds of folders) hold no saves
            files += sd_walk(dev, s, skip_dirs=lambda n: "template" in n.lower())
        where = os.path.join(CFG["nas"], "3DS Game Data", f"{safe_name(name)} ({tid})")
        old = os.path.join(CFG["backups"], "3DS Game Data", f"{safe_name(name)} ({tid})")
        # The game's own starting copies (the Sims port copies its neighbourhoods into Saves at first start): the same
        # file as in the game's data on the hub (.../Saves/<x> = .../<x>), the same size, and written in that first
        # copy. Nothing of the player's is in them, so they're not copied; anything written later is.
        first = min((m for p, s, m in files if m), default=0)
        copied, finished = 0, True
        for path, size, mtime in files:
            if known.get(path) == [size, mtime]:
                continue
            if src and first and mtime <= first + DATA_FIRST_COPY:
                parts = path.lstrip("/").split("/")
                low = [x.lower() for x in parts]
                if any(x in DATA_SAVE_NAMES for x in low[:-1]):
                    k = next(i for i, x in enumerate(low) if x in DATA_SAVE_NAMES)
                    try:
                        same = os.path.getsize(os.path.join(src, *(parts[:k] + parts[k + 1:]))) == size
                    except OSError:
                        same = False
                    if same:
                        known[path] = [size, mtime]
                        continue
            if time.time() - start > DATA_BACKUP_BUDGET:
                finished = False
                break
            dest = os.path.join(where, *path.lstrip("/").split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest + ".rc-part", "wb") as f:
                dev.get_stream(path, f)
            if os.path.exists(dest):
                keep = os.path.join(old, *path.lstrip("/").split("/")) + f"~{datetime.now():%Y%m%d-%H%M%S}"
                os.makedirs(os.path.dirname(keep), exist_ok=True)
                shutil.copy2(dest, keep)
            threeds_saves.replace(dest + ".rc-part", dest)
            known[path] = [size, mtime]
            copied += 1
        rec.update(name=name, where=where, count=len(files))
        if copied:
            rec["at"] = time.time()
            log(f"saves of {name} on the 3DS: {copied} file(s) backed up to {where}" + ("" if finished else " - more next check-in"))
        if finished:
            rec["checked"] = time.time()
            rec.setdefault("at", time.time())


def remove_dir(dev, path):
    """A mod's folder (romfs/, exefs/) and everything in it; a 3DS module too old to delete folders leaves it, said in the log."""
    try:
        dev.rmdir(path)
    except (IOError, OSError, AttributeError) as e:
        log(f"couldn't remove the mod folder {path} ({e}): it's left there")


def run_mods(dev, st, events):
    """Dashboard mods: files for Luma3DS game patching in /luma/titles/<title id>/."""
    dv = st.setdefault("device", {})
    for j in jobs("mod"):
        if not os.path.exists(j["_file"]):
            continue
        j.update(state="sending", sent=0, error=None)
        save_job(j)
        sent = 0
        try:
            # a mod replaces whatever was there: Luma applies every patch file it finds (code.bps AND code.ips),
            # so a file left by another version or variant patches the game twice and it crashes
            folder = j.get("dest") or j["files"][0]["dest"].rsplit("/", 1)[0]
            keep = {f["dest"][len(folder) + 1:].split("/")[0].lower() for f in j["files"]}
            try:
                old = dev.list(folder)
            except (IOError, OSError):
                old = {}
            for name, info in old.items():
                if info["type"] == "file" and name.lower() not in keep:
                    dev.delete(f"{folder}/{name}")
                    log(f"removed the old mod file {name} for {j['tid']}")
                elif info["type"] == "dir":   # romfs/ exefs/: emptied and written again, so no file of the old mod stays
                    remove_dir(dev, f"{folder}/{name}")
            for f in j["files"]:
                with open(f["src"], "rb") as fh:
                    dev.put_stream(f["dest"], fh, f["size"])
                sent += f["size"]
                j["sent"] = sent
        except OSError as ex:
            job_failed(j, str(ex))
            raise
        j.update(state="done")
        save_job(j)
        dv.setdefault("mods", {})[j["tid"]] = {"mod": j["mod"], "variant": j.get("variant"), "gameVersion": j.get("gameVersion"),
                                               "options": j.get("options", []), "files": [f["dest"].rsplit("/", 1)[-1] for f in j["files"]],
                                               "at": time.time()}
        log(f"installed {j['name']} on the 3DS")
        events.append(("mod", j["name"]))
    for j in jobs("unmod"):
        if not os.path.exists(j["_file"]):
            continue
        for name, info in dev.list(j["dest"]).items():
            if info["type"] == "file":
                dev.delete(f"{j['dest']}/{name}")
            else:
                remove_dir(dev, f"{j['dest']}/{name}")
        j.update(state="done")
        save_job(j)
        dv.setdefault("mods", {}).pop(j["tid"], None)
        log(f"removed the mods for {j['tid']} from the 3DS")
        events.append(("removed", j["name"]))
    # what's really there (a mod copied by hand shows up too)
    found = {}
    for tid, info in dev.list("/luma/titles").items():
        if info["type"] == "dir":
            files = [n if i["type"] == "file" else n + "/" for n, i in dev.list(f"/luma/titles/{tid}").items()]
            if files:
                found[tid.upper()] = files
    for tid in list(dv.get("mods", {})):
        if tid not in found:
            dv["mods"].pop(tid)
    for tid, files in found.items():
        dv.setdefault("mods", {}).setdefault(tid, {"mod": None})["files"] = files


def run_installs(dev, st, events):
    """Dashboard 'install on the 3DS': a .cia from the hub, straight into AM."""
    for j in jobs("install"):
        if not os.path.exists(j["_file"]):
            continue
        src, tmp = j["src"], None
        if not src.lower().endswith(".cia"):   # a .3ds / .cxi: converted to .cia on the hub first
            import tempfile
            tmp = os.path.join(tempfile.gettempdir(), f"rc-install-{j['id']}.cia")
            try:
                j.update(state="sending", sent=0, error=None, note="converting to .cia on the hub")
                save_job(j)
                forwarder.to_cia(src, tmp)
                src = tmp
            except (OSError, RuntimeError) as ex:
                job_failed(j, f"couldn't convert it to .cia: {ex}", retry=False)
                continue
        try:
            f = open(src, "rb")
            size = os.path.getsize(src)
        except OSError as ex:
            job_failed(j, f"can't read the game on the hub: {ex}", retry=False)
            continue
        with f:
            j.update(state="sending", sent=0, error=None, size=size, note=None)
            save_job(j)
            log(f"installing {j['name']} on the 3DS ({size / 1048576:.0f} MB)")
            try:
                dev.install_stream(f, size, progress=job_progress(j))
            except IOError as ex:
                job_failed(j, str(ex), retry=False)
                if "couldn't install" in str(ex) or "too old" in str(ex):
                    continue   # the 3DS said no; the check-in itself is fine
                raise
        try:
            with open(src, "rb") as f:
                tid = (cia_title_id(f.read(0x4000)) or "").lower()
        except OSError:
            tid = ""
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
        j.update(state="done", sent=size)
        save_job(j)
        events.append(("got", j["name"]))
        if j.get("vc") and tid:
            # a GBA game as a Virtual Console title (its save container paired with the GBA cloud save: Pass.vc_pairs),
            # or a GB/GBC game's own title (its save a file in /roms/<system>/saves, paired like any: Pass.system)
            vc = j["vc"]
            vsys = vc.get("system", "gba")
            st.setdefault("device", {}).setdefault("vcTitles", {})[tid] = {"base": vc["base"], "name": j["name"], "item": vc.get("item"),
                                                                            "system": vsys, "at": time.time()}
            gba = next((x for x in SYSTEMS if x["id"] == "gba"), None)
            if vsys == "gba" and gba and os.path.isfile(os.path.join(CFG["nas"], gba["nas"], vc["base"] + ".sav")):
                events.append(("vcfresh", j["name"]))
        elif tid.startswith("00040000"):
            # A 3DS game only gets a save when it's first started; then its cloud save goes over it (threeds_saves.title)
            st.setdefault("fresh", {})[tid] = {"at": time.time(), "runs": 0, "name": j["name"]}
            if threeds_saves.cloud_sig(CFG["nas"], tid):
                events.append(("fresh", j["name"]))
        st.setdefault("device", {})["sdScanned"] = 0   # list its games again


def run_scripts(dev, st, events):
    for j in jobs("gm9script"):
        if not os.path.exists(j["_file"]):
            continue
        dev.put(j["dest"], j["text"].encode("utf-8"))
        j.update(state="done")
        save_job(j)
        log("put the GodMode9 backup script on the 3DS")


# ---------------------------------------------------------------- HOME Menu icons for DS and GBA games (forwarders)

def forwarder_setup(dev, st):
    """Once: the files a forwarder needs on the SD card, and YANBF's bootstrap installed. Existing files are kept."""
    if st.get("fwdsetup"):
        return
    root = CFG["fwdpack"]
    for r0, _, files in os.walk(root):
        for fn in files:
            local = os.path.join(r0, fn)
            sd = "/" + os.path.relpath(local, root).replace("\\", "/")
            if not dev.stat(sd):
                with open(local, "rb") as f:
                    dev.put(sd, f.read())
    for pck in ("apfix.pck", "widescreen.pck"):   # from TWiLight Menu++'s own copy, when the forwarder folder lacks them
        dst = f"/_nds/ntr-forwarder/{pck}"
        if not dev.stat(dst) and dev.stat(f"/_nds/TWiLightMenu/extras/{pck}"):
            dev.put(dst, dev.get(f"/_nds/TWiLightMenu/extras/{pck}"))
    boot = os.path.join(forwarder.TOOLS, "bootstrap.cia")
    with open(boot, "rb") as f:
        dev.install_stream(f, os.path.getsize(boot))
    st["fwdsetup"] = time.time()
    log("set up the 3DS for HOME Menu icons (forwarder pack and YANBF bootstrap)")


MGBA_CONFIG = "/mGBA/config.ini"
MGBA_SAVES = "/roms/gba/saves"   # TWiLight Menu++'s GBA saves, which the cloud sync already looks after


def mgba_save_folder(text):
    """mGBA's settings with its saves in MGBA_SAVES, so a game has one .sav whether it's opened from its HOME Menu icon,
    the mGBA app or TWiLight Menu++. None when it's already so. Nothing else in the file changes."""
    want = "savegamePath=" + MGBA_SAVES
    lines = text.splitlines()
    start, end = None, len(lines)
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if start is not None:
                end = i
                break
            if s.lower() == "[ports.3ds]":
                start = i
    if start is None:
        lines += ([""] if lines and lines[-1].strip() else []) + ["[ports.3ds]", want]
    else:
        for i in range(start + 1, end):
            if lines[i].split("=", 1)[0].strip() == "savegamePath":
                if lines[i].strip() == want:
                    return None
                lines[i] = want
                break
        else:
            lines.insert(start + 1, want)
    return "\n".join(lines) + "\n"


def mgba_setup(dev, st):
    """GBA icons are mGBA: its saves go to the cloud-synced folder. Checked at each new GBA icon and once a day after
    (mGBA rewrites its settings when it closes, so a change made while it was open could be lost)."""
    if not forwarder.gba_available():
        raise RuntimeError(f"the mGBA icon build isn't on the hub yet ({forwarder.MGBA_DIR})")
    dev.makedirs(MGBA_SAVES)
    old = dev.get(MGBA_CONFIG).decode("utf-8", "replace") if dev.stat(MGBA_CONFIG) else ""
    new = mgba_save_folder(old)
    if new is not None:
        if old and not dev.stat(MGBA_CONFIG + ".rc-orig"):
            dev.put(MGBA_CONFIG + ".rc-orig", old.encode("utf-8"))   # mGBA's settings as they were, once
        dev.put(MGBA_CONFIG, new.encode("utf-8"))
        log(f"mGBA's saves now go to {MGBA_SAVES} (in {MGBA_CONFIG}), the same .sav TWiLight Menu++ uses")
    st["mgbaSaves"] = time.time()


def mgba_check(dev, st):
    if st.get("mgbaSaves") and time.time() - st["mgbaSaves"] > 86400:
        try:
            mgba_setup(dev, st)
        except (IOError, RuntimeError) as ex:
            log(f"mGBA save folder: {ex}")


def make_icon(dev, st, sd_path, header, banner, name, art=None):
    """Build a DS or GBA game's HOME Menu icon on the hub and install it on the 3DS.
    GBA: banner is None and art is the game's box art (from the dashboard) for the icon and banner."""
    fw = st.setdefault("forwarders", {})
    if sd_path in fw:
        return fw[sd_path]
    gba = sd_path.lower().endswith(".gba")
    if gba:
        mgba_setup(dev, st)
    else:
        forwarder_setup(dev, st)
    used = {x["uid"] for x in fw.values()} | {(int(t["tid"][8:], 16) >> 8) for t in st.get("device", {}).get("titles") or []}
    uid = forwarder.next_unique_id(used)
    if gba:
        cia, title = forwarder.build_gba(header, sd_path, uid, name or os.path.splitext(sd_path.rsplit("/", 1)[-1])[0], art)
    else:
        cia, title = forwarder.build(header, banner, sd_path, uid, name=name)
    dev.install_stream(io.BytesIO(cia), len(cia))
    fw[sd_path] = {"uid": uid, "tid": forwarder.title_id(uid), "title": title, "at": time.time()}
    st.setdefault("device", {})["sdScanned"] = 0   # list the titles again
    log(f"installed a HOME Menu icon for {title} ({forwarder.title_id(uid)})")
    return fw[sd_path]


def icon_from_local(j):
    with open(j["src"], "rb") as f:
        head = f.read(0x200)
        if j["dest"].lower().endswith(".gba"):
            return head, None   # no banner in a GBA ROM: the icon comes from its box art
        f.seek(forwarder.banner_offset(head))
        return head, f.read(0x23C0)


def run_icons(dev, st, events):
    """Dashboard 'Add a HOME Menu icon' for a game already on the 3DS: a DS game's banner is read from the SD card,
    a GBA game's icon is made from its box art."""
    for j in jobs("icon"):
        if not os.path.exists(j["_file"]):
            continue
        try:
            gba = j["dest"].lower().endswith(".gba")
            head = dev.read(j["dest"], 0, 0xC0 if gba else 0x200)
            ban = None if gba or not head else dev.read(j["dest"], forwarder.banner_offset(head), 0x23C0)
            if not head or not (gba or ban):
                raise IOError("couldn't read the game's banner from the SD card")
            make_icon(dev, st, j["dest"], head, ban, j.get("name"), art=j.get("art"))
        except (IOError, RuntimeError) as ex:
            job_failed(j, str(ex), retry=False)
            continue
        j.update(state="done")
        save_job(j)
        events.append(("icon", j["name"]))


def run_finds(dev, st, events):
    """Search the whole SD card (nothing skipped, 8 folders deep) for names containing some text."""
    for j in jobs("find"):
        if not os.path.exists(j["_file"]):
            continue
        want, hits, queue, dirs = j["pattern"].lower(), [], [("/", 0)], 0
        while queue and dirs < 3000:
            path, depth = queue.pop(0)
            dirs += 1
            for name, info in dev.list(path).items():
                full = path.rstrip("/") + "/" + name
                if want in name.lower():
                    hits.append({"path": full, "type": info["type"], "size": info["size"]})
                if info["type"] == "dir" and depth < 8:
                    queue.append((full, depth + 1))
        j.update(state="done", results=hits, folders=dirs)
        save_job(j)


DATA_SAFE = re.compile(r"^/(3ds/[^/]+|[^/]+)$")   # a data folder the bridge may delete: /3ds/<app>, or a top folder
DATA_NEVER = {"/3ds", "/nintendo 3ds", "/luma", "/retrocloud", "/dcim", "/private", "/roms", "/gm9", "/_nds"}


def sd_walk(dev, top, skip_dirs=None):
    """Every file under a folder on the SD card: [(path, size, mtime)]. skip_dirs(name) -> True leaves a folder out."""
    out, queue = [], [top.rstrip("/")]
    while queue:
        folder = queue.pop(0)
        for name, info in sorted(dev.list(folder).items()):
            full = folder + "/" + name
            if name.lower().endswith((".rctmp", ".rcold")):
                continue   # left by a write to the SD card that was cut short: not a file of the game's
            if info["type"] == "dir":
                if skip_dirs is None or not skip_dirs(name):
                    queue.append(full)
            else:
                out.append((full, info["size"], info.get("mtime") or 0))
    return out


def keep_data_saves(dev, j, folders):
    """Before a game's data folders go: the save files in them (UserData*, Saves, ...) that the player's games made or
    changed are copied to the hub (CloudSaves/_archive/<game> - 3DS data (removed <date>)/, laid out as on the SD card).
    Changed = not in the data folder on the hub, a different size, or written more than 5 minutes after the data copy
    finished (j["copiedAt"], from the dashboard; the 3DS's file times are its local clock as UNIX seconds). Without
    copiedAt every save file is kept. Returns (files kept, where)."""
    where = os.path.join(CFG["nas"], "_archive", f"{safe_name(j['name'])} - 3DS data (removed {datetime.now():%Y-%m-%d %H%M})")
    files = []
    for folder in folders:
        files += sd_walk(dev, folder)
    copied_at = 0
    if j.get("copiedAt"):
        try:   # the 3DS's clock: local wall time as if it were UTC
            copied_at = calendar.timegm(datetime.fromisoformat(j["copiedAt"]).timetuple())
        except (ValueError, TypeError):
            copied_at = 0
    kept = 0
    for path, size, mtime in files:
        if not SD_KEEP.search(path):
            continue
        nas = os.path.join(j["src"], *path.lstrip("/").split("/")) if j.get("src") else None
        try:
            same = nas is not None and os.path.getsize(nas) == size
        except OSError:
            same = False
        if same and copied_at and mtime <= copied_at + 300:
            continue   # the game's own starting file, as copied
        dest = os.path.join(where, *path.lstrip("/").split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest + ".rc-part", "wb") as f:
            dev.get_stream(path, f)
        threeds_saves.replace(dest + ".rc-part", dest)
        kept += 1
    return kept, where


def safe_name(name):
    return re.sub(r'[<>:"/\\|?*]+', " ", name or "game").strip() or "game"


def remove_title(dev, st, events, j):
    """'Remove from the 3DS' for an installed game with its own SD card data (Roms/3DS SD DATA, e.g. the Sims port):
    the saves in its data are kept on the hub first, then the game is uninstalled and its data folders deleted."""
    tid = j["dest"][len("title:"):].lower()
    folders = [f.rstrip("/") for f in j.get("folders") or []]
    bad = [f for f in folders if not DATA_SAFE.match(f) or f.lower() in DATA_NEVER]
    if bad:
        job_failed(j, f"won't delete {', '.join(bad)}: not a game's data folder", retry=False)
        return
    if folders and getattr(dev, "version", 0) < 17:
        if j.get("note") is None:
            j["note"] = "waiting for the 3DS to get the Retro Cloud module update (restart the 3DS once it's there)"
            save_job(j)
            log(f"remove {j['name']}: the 3DS module is too old to delete folders - waiting for version 17")
        return
    j.update(state="sending", error=None, note=None)
    save_job(j)
    if folders and "savesKept" not in j:
        kept, where = keep_data_saves(dev, j, [f for f in folders if dev.list(f)])
        j.update(savesKept=kept, savesAt=where if kept else None)
        save_job(j)
        log(f"remove {j['name']}: {kept} save files kept on the hub" + (f" in {where}" if kept else ""))
    installed = {t["tid"].lower() for t in (dev.titles() or []) if t.get("media") == "sd"}
    if tid in installed:
        try:
            dev.uninstall(tid)
        except IOError as ex:
            job_failed(j, str(ex), retry=False)
            return
    for folder in folders:
        if dev.list(folder) or dev.stat(folder):
            dev.rmdir(folder)
    dv = st.setdefault("device", {})
    gone = {f.lower() for f in folders}
    dv["dataFolders"] = [f for f in dv.get("dataFolders") or [] if f not in gone]
    d = CFG["transfers"]
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:   # its data copies no longer count for the ROM scan
        if fn.endswith(".json"):
            try:
                with open(os.path.join(d, fn), encoding="utf-8-sig") as f:
                    x = json.load(f)
            except (OSError, ValueError):
                continue
            if x.get("kind") == "sdtree" and x.get("device") == DEV["id"] and gone & {y.lower() for y in x.get("folders") or []}:
                x.update(removed=True, _file=os.path.join(d, fn))
                save_job(x)
    j.update(state="done")
    save_job(j)
    log(f"removed {j['name']} from the 3DS (the game and {', '.join(folders) or 'no data folders'})")
    events.append(("removed", j["name"]))
    dv["sdScanned"] = 0


def restore_vc_titles(dv, titles):
    """A Virtual Console or GB/GBC title installed from the hub but missing from vcTitles (its record lost, as in the
    9 Dec power cut): put back from the dashboard's list (VC_HINTS), so its save pairs with its cloud save again. Only
    titles that are on the 3DS and in that list; one already known is never changed. A first pair whose two saves
    differ is held as usual: nothing is overwritten."""
    try:
        with open(VC_HINTS, encoding="utf-8") as f:
            hints = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(hints, dict):
        return []
    vct = dv.setdefault("vcTitles", {})
    back = []
    for t in titles:
        tid = (t.get("tid") or "").lower()
        h = hints.get(tid)
        if not tid or tid in vct or not isinstance(h, dict) or not h.get("base") or h.get("system", "gba") not in ("gba", "gb", "gbc"):
            continue
        vct[tid] = {"base": h["base"], "name": h.get("name") or tid, "item": h.get("item"), "system": h.get("system", "gba"),
                    "at": time.time(), "restored": True}
        back.append(vct[tid]["name"])
    if back:
        log("put back from the dashboard's list (their record had been lost): " + ", ".join(back))
    return back


def run_removes(dev, st, events):
    for j in jobs("remove"):
        if not os.path.exists(j["_file"]):
            continue
        if j["dest"].startswith("title:"):
            remove_title(dev, st, events, j)
            continue
        if j["dest"].startswith("vc:"):
            tid = j["dest"][3:]
            vct = st.setdefault("device", {}).setdefault("vcTitles", {})
            vc = vct.get(tid)
            pkey = (f"gba-vc|{vc['base']}" if vc.get("system", "gba") == "gba" else f"{vc['system']}|{vc['base']}") if vc else None
            e = st.get("pairs", {}).get(pkey, {}) if vc else {}
            if vc and e and not e.get("insync") and not e.get("nosave"):
                continue   # its save isn't in the cloud yet: the next pass syncs it, then this goes ahead
            try:
                dev.uninstall(tid)
            except IOError as ex:
                job_failed(j, str(ex), retry=False)
                continue
            vct.pop(tid, None)
            j.update(state="done")
            save_job(j)
            log(f"removed {j['name']} (Virtual Console) from the 3DS")
            events.append(("removed", j["name"]))
            st["device"]["sdScanned"] = 0
            continue
        icon = st.get("forwarders", {}).get(j["dest"])
        if icon:   # its HOME Menu icon goes with it
            try:
                dev.uninstall(icon["tid"])
                st["forwarders"].pop(j["dest"], None)
            except IOError as ex:
                log(f"couldn't remove the HOME Menu icon for {j['name']}: {ex}")
        dev.delete(j["dest"])   # already gone counts as done
        if dev.stat(j["dest"]):
            job_failed(j, "the 3DS wouldn't delete it")
            continue
        j.update(state="done")
        save_job(j)
        log(f"removed {j['name']} from the 3DS")
        if not j.get("quiet"):
            events.append(("removed", j["name"]))
        roms = st.setdefault("device", {}).get("roms", {}).get(j.get("system"), {})
        roms.pop(j["dest"].rsplit("/", 1)[-1], None)


def fetch_to_nas(dev, j, expect=None):
    """Copy a file from the 3DS into the library: to a .rc-part file first, renamed only when complete."""
    part = j["dest"] + ".rc-part"
    os.makedirs(os.path.dirname(j["dest"]), exist_ok=True)
    try:
        with open(part, "wb") as f:
            got = dev.get_stream(j["src"], f, progress=job_progress(j))
        if expect is not None and got != expect:
            raise IOError("it came over the wrong size")
        threeds_saves.replace(part, j["dest"])
        return got
    except (OSError, EOFError):
        try:
            os.remove(part)
        except OSError:
            pass
        raise


def run_backups(dev, st, events):
    """Dashboard 'Back up to NAS': a game on the 3DS copied into the library folder for its system."""
    for j in jobs("backup"):
        if not os.path.exists(j["_file"]):
            continue
        if os.path.exists(j["dest"]):
            j.update(state="done", error="already on the hub")
            save_job(j)
            continue
        info = dev.stat(j["src"])
        if not info:
            job_failed(j, "it's no longer on the 3DS", retry=False)
            continue
        j.update(state="sending", sent=0, size=info["size"], error=None)
        save_job(j)
        log(f"backing up {j['name']} from the 3DS to {j['dest']}")
        try:
            fetch_to_nas(dev, j, info["size"])
        except (OSError, EOFError) as ex:
            job_failed(j, str(ex))
            raise
        j.update(state="done", sent=info["size"])
        save_job(j)
        events.append(("dumped", j["name"]))


def dump_name(name, st):
    """GodMode9 names a dump whose title it couldn't read by its title ID alone ("0004000000177000_v00.trim.standard.cia").
    On the hub it's named after the game instead ("The Legend of Zelda - Tri Force Heroes (0004000000177000).cia"), from
    the 3DS title list, else the name in the game's own icon data. Other names are kept as GodMode9 wrote them."""
    import re
    stem, ext = os.path.splitext(name)
    m = re.match(r"^([0-9A-Fa-f]{16})_v\d+(\.trim)?(\.(standard|legit|piratelegit))?$", stem)
    if not m:
        return name
    tid = m.group(1).lower()
    try:
        with open(TITLE_DB, encoding="utf-8") as f:
            title = json.load(f).get(tid)
    except (OSError, ValueError):
        title = None
    title = title or (st.get("smdh", {}).get(tid) or {}).get("name")
    if not title:
        return name
    title = re.sub(r'[<>"/\\|?*\x00-\x1f]', "", title.replace(": ", " - ").replace(":", " ")).strip(" .")
    return f"{title} ({tid.upper()}){ext}" if title else name


ROMDB = os.path.join(HERE, "dashboard", "romdb")   # the official game lists the dashboard uses (No-Intro)
CART_SAVE = "CARTSAV"   # the "device" a DS cartridge's save comes from, in a conflict copy's name


def official_nds_name(path):
    """A DS cartridge dump's official name (No-Intro, by its checksum), or None if it isn't in the list."""
    import re
    import zlib
    crc = 0
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                crc = zlib.crc32(chunk, crc)
        with open(os.path.join(ROMDB, "nds.json"), encoding="utf-8") as f:
            hit = json.load(f).get(f"{crc & 0xFFFFFFFF:08x}")
    except (OSError, ValueError):
        return None
    name = hit[0] if isinstance(hit, list) and hit else hit if isinstance(hit, str) else None
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .") if name else None


def collect_cart_save(dev, st, name, info, events):
    """A DS cartridge's save GodMode9 dumped beside its game: into the DS cloud saves, named like the game on the hub, so
    it pairs everywhere. A different save already there is never overwritten: this one arrives as a conflict to choose."""
    stem = os.path.splitext(name)[0]
    game = next((v for k, v in (st.get("dumps") or {}).items() if os.path.splitext(k)[0] == stem and v.get("nas")), None)
    if not game:
        return False   # its game hasn't reached the hub yet: next time
    data = dev.get(f"{DUMPS_DIR}/{name}")
    if data is None or len(data) != info["size"]:
        return False
    base = os.path.splitext(os.path.basename(game["nas"]))[0]
    folder = os.path.join(CFG["nas"], next(x["nas"] for x in SYSTEMS if x["id"] == "nds"))
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, base + ".sav")
    if os.path.exists(dest):
        with open(dest, "rb") as f:
            same = f.read() == data
        if not same:
            dest = os.path.join(folder, f"{base}.sync-conflict-{datetime.now():%Y%m%d-%H%M%S}-{CART_SAVE}.sav")
    if not os.path.exists(dest):
        with open(dest + ".rc-part", "wb") as f:
            f.write(data)
        threeds_saves.replace(dest + ".rc-part", dest)
        log(f"the DS cartridge's save for {base} is in the cloud" + (" (beside the save already there: choose on the dashboard)" if CART_SAVE in dest else ""))
        events.append(("cartsave", base))
    dev.delete(f"{DUMPS_DIR}/{name}")
    return True


def same_file_in(lib, path):
    """Another file in the library folder that's byte-for-byte this one (only files of the same size are read)."""
    size = os.path.getsize(path)
    for x in os.listdir(lib):
        p = os.path.join(lib, x)
        if p != path and os.path.isfile(p) and os.path.getsize(p) == size and filecmp.cmp(p, path, shallow=False):
            return p
    return None


def collect_dumps(dev, st, events):
    """GodMode9 cartridge dumps -> ROM library (and a DS cartridge's save -> the DS cloud saves). A dump is always
    copied, and kept unless the library already has exactly the same file (your own cartridge dump of a game the hub
    already has another copy of sits beside it). One that couldn't be taken off the SD card isn't copied twice."""
    seen = st.setdefault("dumps", {})
    listing = dev.list(DUMPS_DIR)
    for name, info in sorted(listing.items(), key=lambda kv: kv[0].lower().endswith(".sav")):   # games first, then saves
        ext = os.path.splitext(name)[1].lower()
        if ext == ".sav" and info["type"] == "file" and info["size"]:
            collect_cart_save(dev, st, name, info, events)
            continue
        if info["type"] != "file" or ext not in DUMP_LIBRARY or info["size"] == 0:
            continue
        if seen.get(name, {}).get("size") == info["size"] and not seen[name].get("gone"):
            continue   # copied already, but couldn't be taken off the SD card: not copied again
        lib = os.path.join(CFG["roms"], library_folder(DUMP_LIBRARY[ext]))
        dest = os.path.join(lib, dump_name(name, st))
        stem = os.path.splitext(os.path.basename(dest))[0]
        n = 2
        while os.path.exists(dest):   # a different file of the same name is already in the library: keep both
            dest = os.path.join(lib, f"{stem} ({n}){ext}")
            n += 1
        j = {"id": f"dump-{int(time.time())}-{hashlib.md5(name.encode()).hexdigest()[:6]}", "kind": "collect", "device": DEV["id"],
             "name": short_name(stem), "src": f"{DUMPS_DIR}/{name}", "dest": dest, "size": info["size"], "state": "sending", "sent": 0,
             "created": datetime.now().astimezone().isoformat()}
        save_job(j)
        log(f"copying the dump {name} to {dest}")
        try:
            fetch_to_nas(dev, j, info["size"])
        except (OSError, EOFError) as ex:
            job_failed(j, str(ex), retry=False)
            raise
        twin = same_file_in(lib, dest)
        if twin:   # exactly the file the library already has: not kept twice
            os.remove(dest)
            dest = twin
            j.update(dest=dest, same=True)
            log(f"{name} is the same file as {os.path.basename(twin)} on the hub: not kept twice")
        elif ext == ".nds":   # a DS cartridge: named as the official list names it, so its save pairs on every device
            official = official_nds_name(dest)
            target = os.path.join(lib, official + ext) if official else None
            if target and target != dest:
                if not os.path.exists(target):
                    os.replace(dest, target)
                elif os.path.getsize(target) == os.path.getsize(dest) and filecmp.cmp(target, dest, shallow=False):
                    os.remove(dest)   # the same cartridge backed up again: the library already has it
                else:
                    target = None     # another dump with the official name is there: keep both
                if target:
                    dest, stem = target, official
                    j["dest"], j["name"] = dest, short_name(stem)
            st.setdefault("device", {})["lastDsDump"] = time.time()
        j.update(state="done", sent=info["size"])
        save_job(j)
        seen[name] = {"size": info["size"], "nas": dest}
        events.append(("dumped", stem))
        if os.path.getsize(dest) == info["size"]:
            dev.delete(f"{DUMPS_DIR}/{name}")   # it's on the hub now: free the space on the SD card
            seen[name]["gone"] = True   # so the same cartridge dumped again later (same name and size) is collected too
            log(f"{name} is on the hub; removed it from the 3DS SD card")


def sd_data_folders(st):
    """The SD card folders that hold a game's own data (sdtree jobs, e.g. /3ds/sims: ~400 folders of game files and no
    ROMs). The ROM scan leaves them out: listing them took minutes, so the 3DS hung up before its saves were synced.
    Kept in the state once seen, so they stay left out after the job is done."""
    dv = st.setdefault("device", {})
    found = set(dv.get("dataFolders") or [])
    d = CFG["transfers"]
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:   # every sdtree job, finished ones too
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, fn), encoding="utf-8-sig") as f:
                j = json.load(f)
        except (OSError, ValueError):
            continue
        if j.get("kind") != "sdtree" or j.get("device") != DEV["id"] or j.get("removed"):
            continue
        if j.get("folders"):
            found.update(x.lower() for x in j["folders"])
            continue
        try:
            with open(os.path.join(d, fn)[:-len(".json")] + ".manifest", encoding="utf-8") as f:
                found.update(sd_top_folders(j["dest"], [x[0] for x in json.load(f)]))
        except (OSError, ValueError):
            continue
    dv["dataFolders"] = sorted(found)
    return found


def sd_top_folders(dest, rels):
    """The folders a game's data files occupy on the SD card: /3ds/<app> for files under /3ds, else the top folder."""
    out = set()
    for rel in rels:
        parts = [p for p in (dest.rstrip("/") + "/" + rel).split("/") if p][:-1]   # the file's folders
        keep = 2 if parts and parts[0].lower() == "3ds" else 1
        if len(parts) >= keep:
            out.add("/" + "/".join(parts[:keep]).lower())
    return out


def scan_sd(dev, skip=()):
    """Every ROM on the SD card, by extension (`skip`: folders left out, lower case, e.g. sd_data_folders)."""
    out, queue, dirs = [], [("/", 0)], 0
    while queue and dirs < 400:
        path, depth = queue.pop(0)
        dirs += 1
        for name, info in sorted(dev.list(path).items()):
            full = path.rstrip("/") + "/" + name
            low = name.lower()
            if info["type"] == "dir":
                if full.lower() in skip:
                    continue
                if depth < 4 and not name.startswith(".") and low not in SCAN_SKIP_ANY and not (depth == 0 and low in SCAN_SKIP_ROOT):
                    queue.append((full, depth + 1))
            else:
                ext = os.path.splitext(low)[1]
                if ext in ROM_EXT and info["size"] > 0 and not low.endswith(".rctmp"):
                    out.append({"path": full, "size": info["size"], "system": ROM_EXT[ext], "mtime": info["mtime"]})
    return out


def smdh_info(b):
    """Name, publisher and the 48x48 icon (as RGB rows) from a 3DS title's SMDH."""
    def text(off, n):
        return b[off:off + n].decode("utf-16-le", "replace").split("\x00")[0].strip()
    if len(b) < 0x36C0 or b[:4] != b"SMDH":
        return None
    name = text(0x08 + 0x200, 0x80) or text(0x08, 0x80)          # English, else Japanese
    long_name = text(0x08 + 0x200 + 0x80, 0x100) or text(0x88, 0x100)
    publisher = text(0x08 + 0x200 + 0x180, 0x80) or text(0x188, 0x80)
    px = []
    for y in range(48):
        row = []
        for x in range(48):
            tile = (y // 8) * 6 + (x // 8)
            tx, ty = x % 8, y % 8
            m = 0
            for bit in range(3):   # Morton order inside each 8x8 tile
                m |= ((tx >> bit) & 1) << (2 * bit) | ((ty >> bit) & 1) << (2 * bit + 1)
            v = int.from_bytes(b[0x24C0 + (tile * 64 + m) * 2:0x24C0 + (tile * 64 + m) * 2 + 2], "little")
            row.append((((v >> 11) & 0x1F) * 255 // 31, ((v >> 5) & 0x3F) * 255 // 63, (v & 0x1F) * 255 // 31))
        px.append(row)
    return {"name": name, "longName": long_name, "publisher": publisher, "pixels": px}


def save_icon(tid, pixels):
    """pixels: rows of (r, g, b) or (r, g, b, a). Saved at 96x96 for the dashboard's cartridges."""
    try:
        from PIL import Image
    except ImportError:
        return None
    w, h = len(pixels[0]), len(pixels)
    img = Image.new("RGBA", (w, h))
    img.putdata([p if len(p) == 4 else p + (255,) for row in pixels for p in row])
    os.makedirs(CFG["icons"], exist_ok=True)
    fn = f"3dsicon-{tid}.png"
    img.resize((96, 96), Image.NEAREST).save(os.path.join(CFG["icons"], fn))
    return fn


# ---------------------------------------------------------------- what a file on the SD card really is
# Read from the file's own header: a DS ROM's banner (the name and icon the DS menu shows), a CIA's or 3DS ROM's
# SMDH. Apps and installers are told apart from games, so only games appear as games on the dashboard.

def nds_info(dev, path, size):
    h = dev.read(path, 0, 0x200)
    if not h or len(h) < 0x200:
        return None
    code = h[0x0C:0x10].decode("latin-1")
    title = h[0:12].split(b"\0")[0].decode("ascii", "replace").strip()
    out = {"role": "app" if code in ("####", "PASS", "\0\0\0\0") or not code.isalnum() else "game", "code": code, "title": None}
    boff = int.from_bytes(h[0x68:0x6C], "little")
    if 0 < boff and boff + 0x840 <= size:
        b = dev.read(path, boff, 0x840)
        if b and len(b) >= 0x840:
            lines = [x.strip() for x in b[0x340:0x440].decode("utf-16-le", "replace").split("\0")[0].split("\n") if x.strip()]
            out["title"] = " ".join(lines[:-1]) if len(lines) > 1 else (lines[0] if lines else None)
            pal = [int.from_bytes(b[0x220 + i * 2:0x222 + i * 2], "little") for i in range(16)]
            pal = [((v & 0x1F) * 255 // 31, ((v >> 5) & 0x1F) * 255 // 31, ((v >> 10) & 0x1F) * 255 // 31, 0 if i == 0 else 255) for i, v in enumerate(pal)]
            px = [[None] * 32 for _ in range(32)]
            for t in range(16):   # 4x4 tiles of 8x8 pixels, 4 bits per pixel
                for i in range(32):
                    byte = b[0x20 + t * 32 + i]
                    y, x = (t // 4) * 8 + i // 4, (t % 4) * 8 + (i % 4) * 2
                    px[y][x], px[y][x + 1] = pal[byte & 0xF], pal[byte >> 4]
            out["pixels"] = px
    out["title"] = out["title"] or title or None
    return out


def ctr_smdh_info(dev, path, size):
    """.cia (installer) or .3ds (cartridge image): the SMDH inside it, if it isn't encrypted."""
    h = dev.read(path, 0, 0x200)
    if not h or len(h) < 0x200:
        return None
    smdh, tid = None, None
    if path.lower().endswith(".cia"):
        al = lambda x: (x + 63) & ~63
        hdr, cert, tik, tmd = (int.from_bytes(h[o:o + 4], "little") for o in (0, 8, 0x0C, 0x10))
        meta, content = int.from_bytes(h[0x14:0x18], "little"), int.from_bytes(h[0x18:0x20], "little")
        tmd_off = al(hdr) + al(cert) + al(tik)
        t = dev.read(path, tmd_off, 0x200)
        if t and len(t) >= 0x200 and int.from_bytes(t[:4], "big") == 0x10004:
            tid = t[0x18C:0x194].hex()
        meta_off = tmd_off + al(tmd) + al(content)
        if meta >= 0x3AC0 and meta_off + 0x400 + 0x36C0 <= size:
            smdh = dev.read(path, meta_off + 0x400, 0x36C0)
    elif h[0x100:0x104] == b"NCSD":
        ncch = int.from_bytes(h[0x120:0x124], "little") * 0x200
        n = dev.read(path, ncch, 0x200)
        if n and n[0x100:0x104] == b"NCCH":
            tid = n[0x118:0x120][::-1].hex()
            exefs = ncch + int.from_bytes(n[0x1A0:0x1A4], "little") * 0x200
            e = dev.read(path, exefs, 0x200)
            for i in range(10) if e else []:
                if e[i * 16:i * 16 + 8].rstrip(b"\0") == b"icon":
                    smdh = dev.read(path, exefs + 0x200 + int.from_bytes(e[i * 16 + 8:i * 16 + 12], "little"), 0x36C0)
    info = smdh_info(smdh) if smdh else None
    return {"title": info["name"] if info else None, "tid": tid, "pixels": info["pixels"] if info else None,
            "publisher": info["publisher"] if info else None}


def file_info(dev, e, cache):
    """Name, icon and role (game / app / installer) for one SD file; read once per file version."""
    ck = f"{e['path']}|{e['size']}|{int(e.get('mtime') or 0)}"
    if ck not in cache:
        low = e["path"].lower()
        info = None
        if getattr(dev, "can_read", False):
            try:
                info = nds_info(dev, e["path"], e["size"]) if e["system"] == "nds" else \
                    ctr_smdh_info(dev, e["path"], e["size"]) if e["system"] == "3ds" else None
            except IOError:
                info = None
        info = info or {}
        role = info.get("role") or ("installer" if low.endswith(".cia") else
                                    "app" if low.rsplit("/", 1)[-1] in ("boot.nds", "boot.3dsx") else "game")
        if low.endswith(".cia"):
            role = "installer"   # installs a title; the installed game is listed by itself
        icon = save_icon(hashlib.md5(ck.encode()).hexdigest()[:12], info["pixels"]) if info.get("pixels") else None
        cache[ck] = {"role": role, "title": info.get("title"), "icon": icon, "tid": info.get("tid"), "publisher": info.get("publisher"),
                     "read": bool(info)}
    return cache[ck]


HOMEBREW_NAMES = {"fbi", "checkpoint", "homebrew launcher", "jk's save manager", "jksm", "anemone3ds", "universal-updater",
                  "pksm", "godmode9", "twilight menu++", "ftpd", "ftpd-classic", "luma3ds updater", "chmm2", "dsp1",
                  "ctr-no-timeoffset", "mgba", "retroarch", "3dsident", "lumaupdater", "faketik", "nimbus", "themely"}
FORWARDER_IDS = range(0xFF400, 0xFF800)   # where Retro Cloud's (and YANBF's) HOME Menu icons for DS games live


def title_role(tid, name):
    """A real game, an app (homebrew), or a HOME Menu icon that starts a DS game from the SD card."""
    if tid[:8].lower() == "00048004":   # DSiWare: the low half is a DS game code (KQ9V), not a homebrew unique ID
        return "app" if (name or "").strip().lower() in HOMEBREW_NAMES else "game"
    unique = (int(tid[8:], 16) >> 8) & 0xFFFFF
    if unique in FORWARDER_IDS:
        return "shortcut"
    if unique >= 0xB0000 or (name or "").strip().lower() in HOMEBREW_NAMES:
        return "app"
    return "game"


NAME_RETRY = 6 * 3600   # a game whose name and icon couldn't be read is asked again this often
NAME_RETRY_SOON = 20 * 60   # ... but the first few times sooner (a read cut short by the Wi-Fi is worth another go)


def blank_save(data):
    """A save chip that has never been saved to (or was wiped): all one byte, 0xFF or 0x00."""
    return not data or data == bytes([data[0]]) * len(data) and data[0] in (0xFF, 0x00)


def cart_probe(dev):
    """What the DS cartridge in the slot keeps its save on. The module tells the chip apart from its answers; a plain
    EEPROM (8, 64 or 128 KB) answers alike whatever its size, so it's read as the smallest: an 8 KB chip repeats itself
    across 64 KB. A chip that reads as one byte throughout is sized again next time (nothing on it to tell by)."""
    info = dev.ds_cart()
    if not info or info.get("error"):
        return info
    info["uniform"] = False
    if info["class"] == "eeprom" and info["type"] < 0:
        probe = dev.ds_read(2, 0, 65536)   # as the 64 KB type (the same command as 8 KB): an 8 KB chip wraps round
        info["uniform"] = probe == bytes([probe[0]]) * len(probe)
        info["type"] = 1 if probe == probe[:8192] * 8 else 2
    info["size"] = CART_SIZES[info["type"]] if 0 <= info["type"] < len(CART_SIZES) else 0
    return info


NDS_CODE_NAMES = {}   # game code -> official names (from the DS list), read once


def official_names_for_code(code):
    if not NDS_CODE_NAMES:
        try:
            with open(os.path.join(ROMDB, "nds.json"), encoding="utf-8") as f:
                for v in json.load(f).values():
                    if isinstance(v, list) and len(v) > 1:
                        NDS_CODE_NAMES.setdefault(v[1], []).append(v[0])
        except (OSError, ValueError):
            pass
        NDS_CODE_NAMES.setdefault("", [])
    return NDS_CODE_NAMES.get(code) or []


def cart_save_base(code, title, st):
    """The file name a cartridge's save pairs under: the library's ROM of that game code (saves pair by ROM file
    name everywhere; with several, the one named like the official release), else the game's official name, else the
    title in its header. The library's game codes are read from each ROM's header once and kept in the state."""
    import re
    lib = os.path.join(CFG["roms"], library_folder("nds"))
    cache = st.setdefault("ndsCodes", {})   # file name -> [size, mtime, game code]
    try:
        names = [n for n in os.listdir(lib) if n.lower().endswith((".nds", ".dsi"))]
    except OSError:
        names = []
    hits = []
    for fn in names:
        try:
            s = os.stat(os.path.join(lib, fn))
        except OSError:
            continue
        c = cache.get(fn)
        if not c or c[0] != s.st_size or int(c[1]) != int(s.st_mtime):
            try:
                with open(os.path.join(lib, fn), "rb") as f:
                    hdr = f.read(16)
            except OSError:
                continue
            c = [s.st_size, s.st_mtime, hdr[12:16].decode("latin-1", "replace")]
            cache[fn] = c
        if c[2] == code:
            hits.append(os.path.splitext(fn)[0])
    for fn in list(cache):
        if fn not in names:
            cache.pop(fn)
    official = [re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", n).strip(" .") for n in official_names_for_code(code)]
    if hits:
        return next((h for h in hits if h in official), sorted(hits, key=len)[0])
    if official:
        return sorted(official, key=len)[0]
    return (title or "").strip().title() or f"DS game {code}"


def cart_state(dev, st, card):
    """The cartridge in the slot and its save chip, worked out once per card (again while it reads blank), with the
    cloud save name it pairs under. None without a card or a module too old to read one."""
    if not card or not card.get("code") or getattr(dev, "version", 0) < 14:
        return None
    prev = st.get("device", {}).get("dsCart") or {}
    if prev.get("code") == card["code"] and prev.get("type", -1) >= 0 and not prev.get("uniform") and prev.get("base"):
        return prev
    try:
        info = cart_probe(dev)
    except ModuleRefused as ex:
        info = {"error": str(ex)}
    if not info:
        return None
    if info.get("error"):
        if prev.get("error") != info["error"]:
            log(f"DS cartridge {card['code']}: its save chip didn't answer: {info['error']}")
        return dict(info, code=card["code"])
    info["base"] = cart_save_base(info["code"], info.get("title") or card.get("title") or "", st)
    if (prev.get("code"), prev.get("type")) != (info["code"], info["type"]):
        log(f"DS cartridge {info['code']} ({info['base']}): save chip {info['class']} type {info['type']}, {info['size'] // 1024 or 1} KB"
            + (" (reads blank)" if info["uniform"] else ""))
    return info


def ds_card_in(dev):
    """A DS cartridge in the slot: {"code", "title"} from its header (module 11 on), {} from an older module that only
    says it couldn't list the game card, or None when there isn't one."""
    notes = getattr(dev, "title_notes", None) or []
    for n in notes:
        parts = n.split(None, 2)
        if parts and parts[0] == "dscard":
            code = parts[1] if len(parts) > 1 and parts[1] != "____" else None
            return {"code": code, "title": parts[2].strip() if len(parts) > 2 else None}
    if (getattr(dev, "version", 0) or 0) < 11 and any(n.split()[1:2] == ["card"] for n in notes):
        return {}
    return None


def scan_titles(dev, st):
    """Installed and cartridge games, with their own names and icons (each read once)."""
    titles = dev.titles() if hasattr(dev, "titles") else None
    if titles is None:
        if getattr(dev, "titles_error", None):
            log(f"3DS couldn't list installed games: {dev.titles_error}")
        return None
    cache = st.setdefault("smdh", {})
    retries = 0
    for t in titles:
        old = cache.get(t["tid"])
        # no name yet: asked again now and then, and straight away when the title changed size (installed again, updated)
        wait = NAME_RETRY_SOON if old is not None and old.get("fails", 0) < 3 else NAME_RETRY
        retry = old is not None and not old.get("name") and retries < 3 and (
            time.time() - old.get("tried", 0) > wait or old.get("size") not in (None, t.get("size")))
        if t["tid"] not in cache or retry:
            retries += retry
            # noted as tried before asking: if the read drops the check-in, the next one doesn't ask again straight away
            # (it did: each check-in asked for the same icon and was cut off, "Hub not reachable" every time)
            cache[t["tid"]] = {"name": None, "tried": time.time(), "size": t.get("size"), "fails": (old or {}).get("fails", 0) + 1}
            info = None
            try:
                raw = dev.smdh(t["tid"], t["media"])
                info = smdh_info(raw) if raw else None
            except IOError:
                pass
            if info and info["name"]:
                cache[t["tid"]] = {"name": info["name"], "longName": info["longName"], "publisher": info["publisher"],
                                   "icon": save_icon(t["tid"], info["pixels"]) if any(any(p) for row in info["pixels"] for p in row) else None}
        t.update({k: v for k, v in cache[t["tid"]].items()})
        t["role"] = title_role(t["tid"], t.get("name"))
    return titles


def make_listener():
    try:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):   # Windows: never share the port with another copy of this bridge
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("0.0.0.0", CFG["listen"]))
        except OSError as ex:
            if not CFG["once"] and getattr(ex, "winerror", None) in (10048, 10013) or getattr(ex, "errno", None) == 98:
                log("another copy of the 3DS bridge is already running - this one is leaving")
                sys.exit(0)
            raise
        srv.listen(4)
        return srv
    except OSError as ex:
        log(f"can't listen for the 3DS module on port {CFG['listen']}: {ex}")
        return None


def record_origin(st, folder, rel, data):
    """The hub wrote this cloud file, but it came from the 3DS: the dashboard shows the 3DS as where it was saved."""
    st.setdefault("origins", {})[f"{folder}|{rel}"] = {"device": DEV["id"], "md5": hashlib.md5(data).hexdigest(), "at": time.time()}


def backup_zip(name, tid, files, tag):
    """A 3DS game's whole save, zipped into the hub backups before it's overwritten."""
    import re as _re
    d = os.path.join(CFG["backups"], "3DS")
    os.makedirs(d, exist_ok=True)
    stem = _re.sub(r'[<>:"/\\|?*]', "", short_name(name)) or tid
    ts = f"{datetime.now():%Y%m%d-%H%M%S}"
    dest = os.path.join(d, f"{stem}~{ts}~{tag}.zip")
    n = 2
    while os.path.exists(dest):
        dest = os.path.join(d, f"{stem}~{ts}~{tag}-{n}.zip")
        n += 1
    threeds_saves.write_durable(dest, threeds_saves.zip_set(files))
    olds = sorted((x for x in os.scandir(d) if x.name.startswith(stem + "~") and x.name.endswith(".zip")), key=lambda x: x.stat().st_mtime, reverse=True)
    for x in olds[KEEP_BACKUPS:]:
        try:
            os.remove(x.path)
        except OSError:
            pass


def disabled_platforms():
    """Platforms unticked for the New 3DS on the dashboard (its device page), by Syncthing folder id."""
    try:
        with open(os.path.join(HERE, "dashboard", "data", "local.json"), encoding="utf-8-sig") as f:
            dev = json.load(f).get("devices", {}).get(DEV["id"], {})
    except (OSError, ValueError):
        return set()
    return set(dev.get("off", []))


def run_3ds_saves(dev, st, events):
    """3DS game saves <-> the cloud's Azahar folder (module protocol 6+)."""
    if not hasattr(dev, "slist") or getattr(dev, "version", 0) < 6 or threeds_saves.FOLDER_ID in disabled_platforms():
        return
    dv = st.setdefault("device", {})
    titles = dv.get("titles") or []
    helpers = {"nas": CFG["nas"], "log": log, "event": post_event, "set_base": set_base, "clear_chosen": clear_chosen, "is_chosen": is_chosen,
               "held_file": held_file, "clear_held": clear_held, "backup_zip": backup_zip, "keep": lambda: save_state(st)}
    running_now = getattr(dev, "running_title", "0").lower()
    fresh = st.get("fresh", {})
    if running_now in fresh:
        fresh[running_now]["runs"] = fresh[running_now].get("runs", 0) + 1
    for tid in [t for t, x in fresh.items() if time.time() - x.get("at", 0) > threeds_saves.FRESH_DAYS * 86400]:
        fresh.pop(tid)   # never started in all that time: whatever happens next is ordinary syncing
    ss = threeds_saves.SaveSync(dev, st, titles, helpers, (dv.get("running") or "0").lower(), running_now, getattr(dev, "woke", False))
    status = ss.run()
    dv["running"] = running_now
    dv.setdefault("files", {}).update(status)
    dv["media"] = dict({k: v for k, v in (dv.get("media") or {}).items() if not k.startswith(threeds_saves.FOLDER_ID + "|")}, **ss.media)
    for tid, files in ss.uploaded.items():
        for rel, data in files.items():
            record_origin(st, threeds_saves.FOLDER_ID, threeds_saves.rel_prefix(tid) + "00000001/" + rel, data)
    events.extend(ss.events)
    if ss.wrote:
        syncthing_scan(threeds_saves.FOLDER_ID)


def run_pass(dev, st, via):
    p = Pass(dev, st)
    status = p.run()
    for folder in p.wrote_folders:
        syncthing_scan(folder)
    old = st.setdefault("device", {}).get("files") or {}
    keep = {k: v for k, v in old.items() if k.startswith(threeds_saves.FOLDER_ID + "|")}   # 3DS game saves: refreshed by run_3ds_saves
    carried = {k: old[k] for k in p.carry if k in old}   # a game open on the 3DS keeps the state it last had
    media = {k: v for k, v in (st["device"].get("media") or {}).items() if k.startswith(threeds_saves.FOLDER_ID + "|")}
    st["device"].update(seen=time.time(), online=True, files=dict(carried, **status, **keep), via=via, roms=p.roms,
                        media=dict(p.media, **media))
    return p, status


def session(dev, st, via):
    """Everything one check-in does, in the order that keeps saves safe."""
    events = []
    run_sends(dev, st, events)            # a sent game's save goes over in this same pass
    checkpoint(st)
    run_installs(dev, st, events)
    checkpoint(st)
    run_icons(dev, st, events)
    checkpoint(st)
    mgba_check(dev, st)
    checkpoint(st)
    run_finds(dev, st, events)
    checkpoint(st)
    run_scripts(dev, st, events)
    checkpoint(st)
    run_mods(dev, st, events)
    checkpoint(st)
    run_backups(dev, st, events)
    checkpoint(st)
    collect_dumps(dev, st, events)
    checkpoint(st)
    dv = st.setdefault("device", {})
    asked = os.path.exists(RESCAN_FLAG)   # the dashboard's refresh button
    if asked or events or time.time() - (dv.get("sdScanned") or 0) > SCAN_EVERY or "sd" not in dv:
        cache = st.setdefault("files", {})
        dv["sd"] = [dict(e, **file_info(dev, e, cache)) for e in scan_sd(dev, sd_data_folders(st))]
        dv["sdScanned"] = time.time()
        checkpoint(st)
        if asked:
            try:
                os.remove(RESCAN_FLAG)
            except OSError:
                pass
    titles = scan_titles(dev, st)   # every check-in: a short list of IDs; names and icons are read once per new game
    if titles is not None:
        dv["titles"] = titles
        restore_vc_titles(dv, titles)
        dv["dsCard"] = ds_card_in(dev)
        dv["dsCart"] = cart_state(dev, st, dv["dsCard"])   # its save chip, for the cartridge pair (module 14)
        ups = dev.updates() if hasattr(dev, "updates") else None
        if ups is not None:
            if ups and {u["tid"]: u["version"] for u in ups} != {u["tid"]: u["version"] for u in dv.get("updates") or []}:
                log("updates on the 3DS: " + ", ".join(f"{u['tid']} v{u['version']}" for u in ups))
            dv["updates"] = ups
    p, status = run_pass(dev, st, via)
    checkpoint(st)
    run_3ds_saves(dev, st, events)
    checkpoint(st)
    status = st["device"].get("files", status)
    removed = len(events)
    run_removes(dev, st, events)          # after the pass: the latest save is in the cloud first
    checkpoint(st)
    run_sdtrees(dev, st, events)          # big and slow (up to SDTREE_BUDGET): last, after the saves are synced
    checkpoint(st)
    run_data_backups(dev, st, events)     # saves kept as files in a game's SD data (the Sims port): to the hub
    checkpoint(st)
    if len(events) > removed:
        cache = st.setdefault("files", {})
        st["device"]["sd"] = [dict(e, **file_info(dev, e, cache)) for e in scan_sd(dev, sd_data_folders(st))]
    st["device"]["free"] = dev.free()
    return events + p.events, status


KEYS_FILE = os.path.join(HERE, "dashboard", "data", "3ds-keys.json")   # each 3DS's key, as a SHA-256 (written by the dashboard)
TLS_DIR = os.path.join(HERE, "dashboard", "data", "3ds-tls")             # the bridge's own certificate (made by the dashboard)
REFUSED = {}   # address -> times a check-in was refused (5 in 15 minutes: that address is ignored for 15 minutes)


def key_ok(dev_id, key):
    """The 3DS's record if this is its current key, else None (and the attempt is logged and counted)."""
    try:
        with open(KEYS_FILE, encoding="utf-8-sig") as f:
            rec = json.load(f).get("devices", {}).get(dev_id)
    except (OSError, ValueError):
        rec = None
    h = hashlib.sha256(str(key).encode()).hexdigest()
    if rec and len(str(key)) >= 32 and hmac.compare_digest(h, rec.get("keyHash", "")):
        owner, admin = rec.get("owner"), rec.get("admin")
        # whose 3DS it is decides whose saves it syncs with: no owner (or a strange one) is never taken as the admin's
        if not (isinstance(owner, str) and re.fullmatch(r"[a-z0-9_-]{1,40}", owner)) or (owner != admin and dev_id == "N3DS"):
            log(f"3DS {dev_id}: its key record has no proper owner; refused (make its setup again from the dashboard)")
            return None
        return dict(rec, id=dev_id)
    return None


AUTH_LOG = os.path.join(HERE, "dashboard", "data", "auth-log.jsonl")   # the Users page's sign-in and connection history
LOGGED = {}   # 3DS id -> when its check-in was last written to that history (once an hour is plenty)


def history(text, user=None, ip=None, bad=False):
    try:
        with open(AUTH_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.time(), "kind": "3ds", "text": text, "user": user, "ip": ip, "bad": bad}) + "\n")
    except OSError:
        pass


HOME_ID_PATH = "/retrocloud/home-id.txt"   # on the admin's own 3DS: proves it's that 3DS on the home door and over ftpd


def home_3ds_ok(dev, st, addr):
    """The home network's door and ftpd carry no key, so a 3DS there proves it's the admin's own with an id this
    bridge left on its SD card. The first 3DS seen after this check arrived is the admin's (it's the only one that has
    ever used this door) and is given the id; from then on any other 3DS is turned away and noted in the history,
    never synced with the admin's saves (someone else's 3DS gets its own keyed setup from the dashboard)."""
    dv = st.setdefault("device", {})
    want = dv.get("homeId")
    try:
        have = dev.get(HOME_ID_PATH).decode("utf-8", "replace").strip()
    except Exception:   # no id file (or it can't be read): not proven
        have = None
    if want and have and hmac.compare_digest(have, want):
        return True
    if not want:
        new = __import__("secrets").token_hex(16)
        try:
            dev.put(HOME_ID_PATH, new.encode())
            if dev.get(HOME_ID_PATH).decode("utf-8", "replace").strip() != new:
                raise IOError("the id read back differently")
        except Exception as ex:
            log(f"home 3DS: couldn't leave its id on the SD card ({type(ex).__name__}: {ex}); not synced this time")
            return False
        dv["homeId"] = new
        save_state(st)
        log("home 3DS: gave it its id (from now on only this 3DS syncs on the home door)")
        return True
    log(f"home door: a 3DS from {addr} isn't the admin's 3DS (its id doesn't match); dropped, nothing synced")
    if time.time() - (dv.get("strangerNoted") or 0) > 3600:   # once an hour in the history is plenty
        dv["strangerNoted"] = time.time()
        history("Home 3DS door: a 3DS that isn't the admin's checked in; dropped, nothing synced", ip=addr, bad=True)
    return False


def funnelled(addr):
    """Tailscale Funnel hands every connection over from this PC itself, so its address says nothing about who it is."""
    return addr in ("127.0.0.1", "::1")


def allowed(addr):
    """False for an address that was refused 5 times in the last 15 minutes: it's ignored until then. Not for
    connections through Funnel: they all look the same, so a stranger knocking would lock out every real 3DS too
    (and each 3DS's key is 64 random characters: no use guessing)."""
    cut = time.time() - 15 * 60
    REFUSED[addr] = [t for t in REFUSED.get(addr, []) if t > cut]
    return funnelled(addr) or len(REFUSED[addr]) < 5


def refused(addr, why):
    REFUSED.setdefault(addr, []).append(time.time())
    n = len(REFUSED[addr])
    blocked = n >= 5 and not funnelled(addr)
    where = "through Tailscale" if funnelled(addr) else f"from {addr}"
    if n <= 5:   # a few lines, not one per knock: the internet is full of scanners
        log(f"encrypted 3DS door: {why} {where}, dropped" + (" - that address is ignored for 15 minutes" if blocked else ""))
    if n in (1, 5):   # the first, and when it's blocked: enough to see in the history without flooding it
        history(f"3DS door: {why}, dropped" + (" · blocked for 15 min" if blocked else ""), ip=addr, bad=True)


class use_device:
    """One check-in from a keyed 3DS: its own state file, and its owner's folders, backups and conflicts on the hub
    (an owner other than the admin: CloudSaves-Users\\<id>, Syncthing folders ending in @<id>)."""
    SAVED = ("nas", "backups", "conflicts", "state")

    def __init__(self, rec):
        self.rec = rec

    def __enter__(self):
        global SYSTEMS
        self.before = ({k: CFG[k] for k in self.SAVED}, dict(DEV), SYSTEMS, threeds_saves.FOLDER_ID)
        owner, admin = self.rec.get("owner"), self.rec.get("admin")
        DEV.update(id=self.rec["id"], label=self.rec.get("label") or "3DS")
        if self.rec["id"] != "N3DS":
            CFG["state"] = os.path.join(os.path.dirname(CFG["state"]), f"threeds-{self.rec['id']}.state.json")
        if owner and owner != admin:
            root = os.path.join(HUB.get("usersRoot") or os.path.join(os.path.dirname(CFG["nas"].rstrip("\\/")), "CloudSaves-Users"), owner)
            CFG.update(nas=root, backups=os.path.join(root, "_backups"), conflicts=os.path.join(root, "_conflicts"))
            SYSTEMS = [dict(x, folder=f"{x['folder']}@{owner}") for x in SYSTEMS]
            threeds_saves.FOLDER_ID = f"{threeds_saves.FOLDER_ID}@{owner}"
        return self

    def __exit__(self, *exc):
        global SYSTEMS
        cfg, dev, SYSTEMS, threeds_saves.FOLDER_ID = self.before
        CFG.update(cfg)
        DEV.clear()
        DEV.update(dev)


def make_tls_listener():
    """The encrypted door for 3DS consoles away from home (Tailscale Funnel passes it through untouched, or a router
    port): TLS 1.0/1.1 with the ciphers the 3DS knows, and the bridge's own certificate, which the 3DS trusts alone."""
    if not CFG["tls_port"] or not os.path.exists(os.path.join(TLS_DIR, "leaf.pem")):
        return None, None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1
    ctx.maximum_version = ssl.TLSVersion.TLSv1_1   # the newest the 3DS speaks
    ctx.set_ciphers("AES256-SHA:AES128-SHA:@SECLEVEL=0")
    ctx.options |= ssl.OP_NO_COMPRESSION | ssl.OP_CIPHER_SERVER_PREFERENCE
    ctx.load_cert_chain(os.path.join(TLS_DIR, "leaf.pem"), os.path.join(TLS_DIR, "leaf.key"))
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        srv.bind((CFG["tls_bind"], CFG["tls_port"]))
    except OSError as ex:
        log(f"can't open the encrypted 3DS door on port {CFG['tls_port']}: {ex}")
        srv.close()
        return None, None
    srv.listen(4)
    return srv, ctx


PREAUTH = queue.Queue()                    # keyed 3DS sessions whose key checked out, for the main loop
PREAUTH_SLOTS = threading.BoundedSemaphore(8)   # at most this many strangers being checked at once
PREAUTH_SECONDS = 10                       # the whole handshake and greeting, not per read: a slow sender is cut off
WAKE = socket.socketpair()                 # wakes the main loop when a checked session is ready


def cut(holder):
    """Close a connection that's taking too long (from the timer's thread)."""
    s = holder.get("s")
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        s.close()
    except OSError:
        pass


def preauth(conn, addr, ctx):
    """One connection to the encrypted door, up to the 3DS's key, with a deadline for all of it. Run on a thread of its
    own, so a stranger that sends slowly (or nothing) never holds up the bridge or any 3DS, at home or away."""
    holder = {"s": conn}
    timer = threading.Timer(PREAUTH_SECONDS, cut, args=(holder,))
    timer.start()
    try:
        sess = ModuleSession.from_conn(conn, addr, tls=ctx, check=key_ok, gate=allowed, refused=refused, holder=holder)
    except OSError:
        sess = None
    finally:
        timer.cancel()
        PREAUTH_SLOTS.release()
    if sess is not None:
        PREAUTH.put(sess)
        try:
            WAKE[1].send(b"x")
        except OSError:
            pass
    return sess


def keyed_accept(listener, ctx):
    """A connection to the encrypted door: checked on its own thread (inline in one-pass mode)."""
    try:
        conn, addr = listener.accept()
    except OSError:
        return
    if not PREAUTH_SLOTS.acquire(blocking=False):   # many at once: not a 3DS. Dropped, nothing read.
        conn.close()
        return
    if CFG["once"]:
        preauth(conn, addr, ctx)
    else:
        threading.Thread(target=preauth, args=(conn, addr, ctx), daemon=True).start()


def keyed_checkin(listener, ctx):
    """A 3DS checking in through the encrypted door: its key decides whose 3DS it is; anything else is dropped."""
    keyed_accept(listener, ctx)
    while not PREAUTH.empty():
        keyed_session(PREAUTH.get_nowait())


def keyed_session(sess):
    """A keyed 3DS whose key checked out: sync it as its owner's."""
    rec = sess.device
    try:
        with use_device(rec):
            st = load_state()
            dv = st.setdefault("device", {})
            if dv.get("module") != sess.version:
                log(f"{DEV['label']}: module protocol {sess.version}")
            dv["module"] = sess.version
            try:
                events, status = session(sess, st, "module")
                text = note_text(events)
                if text:
                    sess.note("Retro Cloud", text)
                held = sum(1 for v in status.values() if v == "held")
                sess.status(f"{len(status)} saves" + (f", {held} to choose" if held else " in step"))
                sess.bye(CFG["checkin"])
                dv["moduleSeen"] = time.time()
            finally:
                save_state(st)   # what this check-in did before a dropped connection is kept (as for the home 3DS)
        if time.time() - LOGGED.get(rec["id"], 0) > 3600:
            LOGGED[rec["id"]] = time.time()
            log(f"{rec.get('label') or rec['id']} checked in over the encrypted connection (key OK)")
            history(f"{rec.get('label') or rec['id']} checked in (key OK)", user=rec.get("owner"), ip=sess.addr)
    except (socket.error, OSError, EOFError) as ex:
        log(f"{rec.get('label') or rec['id']}: connection error: {ex}")
    finally:
        sess.close()


def main():
    n3ds.ON_COMMAND = session_progress
    stamp = [os.path.getmtime(f) for f in (os.path.abspath(__file__), os.path.join(os.path.dirname(os.path.abspath(__file__)), "n3ds.py"),
                                           os.path.join(os.path.dirname(os.path.abspath(__file__)), "threeds_saves.py")) if os.path.exists(f)]
    st = load_state()
    log("3DS bridge started")
    copy_state_to_nas(st, force=True)   # a copy on the hub now, not only once the 3DS next checks in
    listener = make_listener()
    keyed, tls_ctx = make_tls_listener()
    door_retry = 0.0
    last_module = st.get("device", {}).get("moduleSeen", 0)
    was = None
    try:
        while True:
            if not CFG["once"]:
                restart_if_updated(stamp)
            if keyed is None and CFG["tls_port"] and time.time() > door_retry and os.path.exists(os.path.join(TLS_DIR, "leaf.pem")):
                keyed, tls_ctx = make_tls_listener()   # someone just added the first keyed 3DS: open its door now
                if keyed is not None:
                    log(f"encrypted 3DS door open on port {CFG['tls_port']}")
                else:
                    door_retry = time.time() + 300   # the port's taken: try again in a while, not every loop
            sess = None
            socks = [x for x in (listener, keyed) if x is not None] + ([WAKE[0]] if keyed is not None else [])
            ready = select.select(socks, [], [], CFG["interval"])[0] if (listener or keyed) else []
            if WAKE[0] in ready:
                try:
                    WAKE[0].recv(64)
                except OSError:
                    pass
            if keyed is not None and (keyed in ready or not PREAUTH.empty()):
                keyed_checkin(keyed, tls_ctx) if keyed in ready else [keyed_session(PREAUTH.get_nowait()) for _ in range(PREAUTH.qsize())]
                st = load_state()               # the admin's 3DS state again, as it is on disk
                if listener is None or listener not in ready:
                    continue                    # the home 3DS (if it's waiting too) is served straight after
            if listener is not None and listener in ready:
                try:
                    sess = ModuleSession.accept(listener)
                    if sess and not ipaddress.ip_address(sess.addr).is_private:
                        sess.close()
                        sess = None
                    if sess and not home_3ds_ok(sess, st, sess.addr):   # only the admin's own 3DS syncs here
                        sess.close()
                        sess = None
                except OSError:
                    sess = None
            elif listener is None and not CFG["once"]:
                time.sleep(CFG["interval"])
            dev_state = st.setdefault("device", {})
            now_via = None
            try:
                if sess:
                    try:
                        if st.setdefault("device", {}).get("module") != sess.version:
                            log(f"3DS module protocol {sess.version}")
                        st["device"]["module"] = sess.version
                        events, status = session(sess, st, "module")
                        text = note_text(events)
                        if text:
                            sess.note("Retro Cloud", text)
                        held = sum(1 for v in status.values() if v == "held")
                        sess.status(f"{len(status)} saves" + (f", {held} to choose" if held else " in step"))
                        sess.bye(CFG["checkin"])
                    finally:
                        sess.close()
                    last_module = dev_state["moduleSeen"] = time.time()
                    with OFFLINE_LOCK:   # what it holds was just read first-hand: drop any older read
                        OFFLINE.update(result=None, at=0, gen=OFFLINE["gen"] + 1)
                    now_via = "module"
                    heartbeat(f"3DS synced by its background module · {len(status)} saves")
                elif CFG["host"] and time.time() - last_module > 150 and reachable(CFG["host"], CFG["port"]):   # (FTP only for a 3DS whose address was set)
                    with N3DS(CFG["host"], CFG["port"]) as dev:
                        mine = home_3ds_ok(dev, st, CFG["host"])   # its address alone doesn't say whose 3DS it is
                        if mine:
                            events, status = session(dev, st, "ftpd")
                    if mine:
                        now_via = "ftpd"
                        heartbeat(f"3DS connected over ftpd · {len(status)} saves")
                elif time.time() - max(last_module, dev_state.get("seen") or 0) > 150:
                    dev_state["online"] = False
                    files = offline_status_in_background(st)
                    if files is not None:
                        dev_state["files"] = files
                        dev_state["media"] = dict(dev_state.get("media") or {}, **cart_media(dev_state, files))
                    heartbeat("waiting for the 3DS")
                else:
                    heartbeat("3DS module checked in recently")
                state_now = now_via or ("waiting" if not dev_state.get("online") else was)
                if state_now != was and now_via:
                    log("3DS synced by its background module" if now_via == "module" else "3DS reachable over ftpd")
                elif state_now == "waiting" and was != "waiting":
                    log("3DS not reachable (asleep, off, or out of Wi-Fi)")
                was = state_now
            except (socket.error, OSError, EOFError) as ex:
                during = getattr(sess, "last", None) if sess else None   # the command it was on: what to look at next
                log(f"connection error: {ex}" + (f" (during {during.split()[0]})" if during else ""))
            except Exception as ex:
                log(f"error: {ex}")
            save_state(st)
            if CFG["once"]:
                return
            if listener is None or (not sess and now_via == "ftpd"):
                time.sleep(CFG["interval"] if listener is None else 0)
    finally:
        for x in (listener, keyed):
            if x is not None:
                x.close()


if __name__ == "__main__":
    main()

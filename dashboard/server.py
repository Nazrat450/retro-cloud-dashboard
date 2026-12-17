"""Retro Cloud save dashboard.

A small, dependency-free web app that runs on the hub next to Syncthing. It reads the hub's
Syncthing REST API (which already knows which version of every save each device holds) and the save
files on the hub, and serves one page that shows, per platform and game, the latest save and which
devices have it. It also lists conflicts and bridge backups (with keep/discard/restore actions),
shows whether each save bridge is alive, and can add a new device or platform to the hub's Syncthing.

Only answers requests from private/loopback addresses. Save files are never stored here: everything
it reads or writes lives in the hub CloudSaves folders.
"""
import base64
import collections
import fnmatch
import glob
import functools
import gzip
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import os
import posixpath
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import accounts  # noqa: E402
import hubsettings  # noqa: E402   this hub's settings: config.json with the setup wizard's data/hub-config.json on top
STATIC = os.path.join(HERE, "static")
DATA = os.path.join(HERE, "data")
LOCAL_FILE = os.path.join(DATA, "local.json")

CONFLICT_RE = re.compile(r"\.sync-conflict-(\d{8})-(\d{6})-([A-Z0-9]{7})", re.I)
DEVICE_ID_RE = re.compile(r"^[A-Z2-7]{7}(-[A-Z2-7]{7}){7}$")
DSV_COOKIE = b"|-DESMUME SAVE-|"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def load_json(path, default):
    """A damaged file (a power cut in the middle of writing it) is read from the .bak copy save_json writes with it; a
    missing one is the default."""
    for p in (path, path + ".bak"):
        try:
            with open(p, encoding="utf-8-sig") as f:   # -sig: files written by Windows PowerShell start with a BOM
                return json.load(f)
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            continue
    return default


def save_json(path, obj):
    """Written so a power cut can't leave it damaged: flushed to disk in full before it takes the file's place. The
    dashboard's own data files (data/*.json: devices, settings, keys...) are then written again as .bak, for load_json
    if one is ever damaged all the same; job files and anything on the hub aren't."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = json.dumps(obj, indent=2)
    own = os.path.normcase(os.path.dirname(os.path.abspath(path))) == os.path.normcase(os.path.abspath(DATA))
    for p in (path, path + ".bak") if own else (path,):
        tmp = f"{p}.{threading.get_ident()}.tmp"   # each thread its own: two saving the same file never take each other's
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        replace_when_free(tmp, p)


JSON_BUSY_TRIES, JSON_BUSY_WAIT = 10, 0.2


def replace_when_free(tmp, path, tries=None, wait=None):
    """os.replace, tried again for a moment while Windows refuses it ("Access is denied": the virus scanner or the
    search indexer has just opened the new file, seen on device-PC.json.tmp several times). Still refused at the end:
    the temporary file is removed and the error raised, so the old file stays as it was."""
    tries = tries or JSON_BUSY_TRIES
    for attempt in range(tries):
        try:
            os.replace(tmp, path)
            return
        except OSError:
            if attempt == tries - 1:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(JSON_BUSY_WAIT if wait is None else wait)


# One change to the saves at a time. The page's actions run in parallel (one thread per request), and two of them on
# the same save (a double tap on "make active", an upload while the guard is putting the last good copy back) could
# each read what the other is half way through changing. Re-entrant: an action may call another.
SAVE_LOCK = threading.RLock()


def one_at_a_time(fn):
    """An action that changes saves: it waits for any other one to finish first (see SAVE_LOCK)."""
    def run(*a, **k):
        with SAVE_LOCK:
            return fn(*a, **k)
    run.__name__, run.__doc__ = fn.__name__, fn.__doc__
    return run


class Config:
    """The hub's settings (config.json's defaults with the setup wizard's data/hub-config.json on top: see
    hubsettings.py), plus data/local.json (changes made from the web page)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.base = hubsettings.load(HERE)
        self.local = load_json(LOCAL_FILE, {"devices": {}, "platforms": [], "names": {}})

    def get(self, key, default=None):
        return self.base.get(key, default)

    def platforms(self):
        return self.base.get("platforms", []) + self.local.get("platforms", [])

    def device_meta(self, device_id):
        meta = dict(self.base.get("devices", {}).get(device_id, {}))
        meta.update(self.local.get("devices", {}).get(device_id, {}))
        return meta

    def extra_devices(self):
        """Devices that aren't Syncthing peers (3DS consoles): config.json's, then ones people added from the page."""
        return self.base.get("extraDevices", []) + self.local.get("extraDevices", [])

    def extra_meta(self, xid):
        return next((x for x in self.extra_devices() if x["id"] == xid), None)

    def lib_device_meta(self, did):
        """A ROM-tab device's settings: config.json's library devices, then ones added from the page (people's own)."""
        meta = dict(self.base.get("library", {}).get("devices", {}).get(did) or {})
        meta.update(self.local.get("libDevices", {}).get(did) or {})
        return meta or None

    def game_name(self, gkey):
        return self.local.get("names", {}).get(gkey)

    def update_local(self, fn):
        with self.lock:
            fn(self.local)
            save_json(LOCAL_FILE, self.local)


CFG = Config()


class Syncthing:
    def __init__(self):
        st = CFG.get("syncthing", {})
        self.url = os.environ.get("RC_ST_URL", st.get("url", "http://127.0.0.1:8384")).rstrip("/")
        self.key = os.environ.get("RC_ST_KEY") or self._read_key(hubsettings.syncthing_config(CFG.base))

    @staticmethod
    def _read_key(path):
        try:
            return ET.parse(path).getroot().find("gui/apikey").text
        except (OSError, ET.ParseError, AttributeError):
            return ""

    def call(self, method, path, body=None, timeout=10):
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(3):
            req = urllib.request.Request(self.url + path, data=data, method=method,
                                         headers={"X-API-Key": self.key, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    raw = r.read()
                return json.loads(raw) if raw.strip() else None
            except urllib.error.HTTPError as e:
                # Syncthing answers 500 when it couldn't save config.xml (Windows: "Access is denied" while something
                # else has the file open, seen when TestEmu3 was added on 5 Dec 2026). A settings change is the
                # same whole object each time, so it's safe to send again a moment later.
                if e.code != 500 or method not in ("PUT", "PATCH", "DELETE") or not path.startswith("/rest/config") or attempt == 2:
                    raise
                time.sleep(1.5)

    def get(self, path, **params):
        if params:
            path += "?" + urllib.parse.urlencode(params)
        return self.call("GET", path)


ST = Syncthing()


# ---------------------------------------------------------------- people and what they own
# Everything that existed before accounts belongs to the first admin, so nothing of theirs needs changing. Anyone else's
# things say whose they are: a Syncthing folder by its id ("gba-mgba@riley"), a device by "owner" in its settings.

ACCOUNTS = accounts.Accounts(DATA)
REQ = threading.local()   # the signed-in person of the request being answered (None for the bridges and background work)


def admin_id():
    return ACCOUNTS.admin_id() or "admin"


def people():
    """Everyone with an account, the admin first."""
    return sorted(ACCOUNTS.users(), key=lambda u: (u["role"] != "admin", u["created"] or 0))


def folder_owner(fid):
    fid = str(fid or "")
    return fid.rsplit("@", 1)[1] if "@" in fid else admin_id()


def user_folder(fid, uid):
    """A platform's Syncthing folder id for one person: the admin keeps the original ids."""
    return fid if uid == admin_id() else f"{fid}@{uid}"


def device_owner(did):
    if str(did or "").startswith("APP-"):   # a conversion for someone's app (device_prepare)
        return did[4:]
    return (CFG.device_meta(did).get("owner") or (CFG.extra_meta(did) or {}).get("owner")
            or (CFG.lib_device_meta(did) or {}).get("owner") or admin_id())


def hub_id():
    """This PC's Syncthing device ID (the hub), or None when Syncthing isn't answering."""
    try:
        return ST.get("/rest/system/status")["myID"]
    except Exception:
        return None


def game_owner(gkey):
    """A game's owner from its key: other people's games are "<platform>:<name>@<person>"."""
    k = str(gkey or "")
    if "@" in k:
        uid = k.rsplit("@", 1)[1]
        if uid != admin_id() and ACCOUNTS.get(uid):
            return uid
    return admin_id()


def base_game_key(gkey):
    """The same game without its owner, for what everyone shares (box art, names)."""
    k = str(gkey or "")
    return k.rsplit("@", 1)[0] if game_owner(k) != admin_id() else k


def space():
    """Whose saves the current work is about: the signed-in person while answering them, the owner of the folder
    being read while the snapshot is built, the admin otherwise. Picks the hub area (backups, conflicts, slots)."""
    return getattr(REQ, "space", None) or admin_id()


class in_space:
    """with in_space(uid): ...  (work on one person's saves, then back to whoever it was before)"""

    def __init__(self, uid):
        self.uid = uid

    def __enter__(self):
        self.before = getattr(REQ, "space", None)
        REQ.space = self.uid

    def __exit__(self, *exc):
        REQ.space = self.before


def nas_root(uid=None):
    """A person's CloudSaves: the admin's is the original folder, everyone else's is CloudSaves-Users\\<id>."""
    uid = uid or space()
    if uid == admin_id():
        return CFG.get("nasRoot")
    users = CFG.get("usersRoot") or (CFG.get("nasRoot") or "").replace(chr(92), "/").rstrip("/").rsplit("/", 1)[0] + "/CloudSaves-Users"
    return f"{users}/{uid}"


def user_plat(plat, uid):
    """A platform as one person has it: their own Syncthing folder, their own 3DS, no phone-over-ADB (that's the admin's)."""
    if uid == admin_id():
        return plat
    p = dict(plat, folder=user_folder(plat["folder"], uid))
    p.pop("adbDevice", None)
    if plat.get("extraDevices"):
        kinds = {(CFG.extra_meta(x) or {}).get("type") for x in plat["extraDevices"]}
        p["extraDevices"] = [x["id"] for x in CFG.extra_devices() if x.get("owner") == uid and x.get("type") in kinds]
    return p


def plats(uid=None):
    """Every platform, with the folders of the person whose saves are being worked on."""
    uid = uid or space()
    return [user_plat(p, uid) for p in CFG.platforms()]


def all_plats():
    """(platform, owner) for everyone's platforms, the admin's first."""
    adm = admin_id()
    for uid in [adm] + [u["id"] for u in people() if u["id"] != adm]:
        for p in plats(uid):
            yield p, uid


def current_user():
    return getattr(REQ, "user", None)


def is_admin(u=None):
    u = u if u is not None else current_user()
    return bool(u) and u.get("role") == "admin"


# ---------------------------------------------------------------- game naming

class Titles:
    """Title-ID -> name lookups built from the ROM libraries plus config overrides."""

    def __init__(self):
        self.map = {}
        self.built = 0

    def lookup(self, prefix, tid):
        k = f"{prefix}:{tid}".lower()
        if prefix == "3ds":
            # the name the ROMs tab shows: a rename there, then the official title list, then the hub file's name
            gid = f"3ds:00040000{tid}".lower()
            named = CFG.local.get("groupNames", {}).get(gid)
            official = romgroups.db("3ds").get(gid[4:])
            if named or official:
                return named or romgroups.nice(official)
        if prefix == "wiiu":
            # a rename on the ROMs tab, else the name in the game's own meta.xml from the Wii U library
            named = CFG.local.get("groupNames", {}).get(f"wiiu:00050000{tid}".lower())
            if named:
                return named
            for iid, rec in lib_ids().items():
                info = rec.get("info") or {}
                if iid.startswith("wiiu/") and info.get("kind") == "game" and info.get("tid", "")[8:] == tid.lower() and info.get("name"):
                    return info["name"]
        if k in self.map:
            return self.map[k]
        named = {a.lower(): b for a, b in CFG.get("titleNames", {}).items()}.get(k)
        if named or prefix != "switch":
            return named
        # a Switch game that isn't in the library: the official title list the ROMs tab uses too
        official = romgroups.db("switch").get(tid.lower(), "")
        return romgroups.nice(official) if official and not official.startswith("JP:") else None

    def rebuild(self):
        m = {}
        for lib in CFG.get("titleLibraries", []):
            if not lib.get("path"):   # {"system": id}: that console's folder in the ROM library
                sysc = next((s for s in lib_cfg().get("systems", []) if s["id"] == lib.get("system")), None)
                if not sysc or not lib_cfg().get("root"):
                    continue
                lib = dict(lib, path=os.path.join(lib_cfg()["root"], sysc["folder"]))
            try:
                if lib["kind"] == "switch-brackets":
                    for root, _, files in os.walk(lib["path"]):
                        for fn in files:
                            mm = re.search(r"\[(0100[0-9A-Fa-f]{12})\]", fn)
                            if not mm or "dlc" in fn.lower():
                                continue
                            tid = int(mm.group(1), 16)
                            low = tid & 0xFFF
                            if low not in (0, 0x800):
                                continue  # DLC
                            base = tid - low
                            name = re.split(r"\s*\[", os.path.splitext(fn)[0])[0].strip()
                            k = f"switch:{base:016x}"
                            if k not in m or low == 0:
                                m[k] = name
                elif lib["kind"] == "3ds-headers":
                    for fn in os.listdir(lib["path"]):
                        if not fn.lower().endswith((".3ds", ".cci", ".cxi")):
                            continue
                        with open(os.path.join(lib["path"], fn), "rb") as f:
                            head = f.read(0x200)
                        magic = head[0x100:0x104]
                        off = 0x108 if magic == b"NCSD" else 0x118 if magic == b"NCCH" else None
                        if off is None:
                            continue
                        tid = struct.unpack_from("<Q", head, off)[0]
                        name = re.sub(r"\s*\((?:[^)]*)\)|\s*-?decrypted", "", os.path.splitext(fn)[0], flags=re.I).strip()
                        # GodMode9 dumps: "0004000000121000 Hometown Story (CTR-P-AHXP) (E) (v0.0.0).standard"
                        name = re.sub(r"(?i)^[0-9a-f]{16}\s+|\.standard$", "", name).strip()
                        m[f"3ds:{tid & 0xFFFFFFFF:08x}"] = name
            except OSError:
                continue
        self.map = m
        self.built = time.time()


TITLES = Titles()
NAME_CACHE = {}


@functools.lru_cache(maxsize=1 << 16)   # the same file names, cleaned on every library answer: each only once
def clean_name(name):
    name = re.sub(r"_\d+$", "", name)
    name = re.sub(r"\[[^\]]*\]|\([^)]*\)", "", name)
    name = re.sub(r"\s+", " ", name).strip(" -_.")
    if name.isupper() and len(name) > 3:
        name = name.title()
    return name


def name_key(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def read_head(path, n):
    with open(path, "rb") as f:
        return f.read(n)


def gci_title(path):
    """GameCube .gci: the save's title comment lives in the data at the header's comment address."""
    try:
        with open(path, "rb") as f:
            hdr = f.read(0x40)
            addr = struct.unpack_from(">I", hdr, 0x3C)[0]   # DEntry "comments address"
            f.seek(0x40 + addr)
            raw = f.read(32)
        t = raw.split(b"\0")[0].decode("latin-1").strip()
        return t if len(t) >= 3 and t.isprintable() else None
    except (OSError, struct.error):
        return None


def wii_title(folder_path, tid):
    try:
        b = read_head(os.path.join(folder_path, "title", *tid.split("/"), "data", "banner.bin"), 0xA0)
        if b[:4] != b"WIBN":
            return None
        return b[0x20:0x60].decode("utf-16-be", "ignore").split("\0")[0].strip() or None
    except OSError:
        return None


def switch_program(folder_path, save_id):
    try:
        b = read_head(os.path.join(folder_path, "save", save_id, "ExtraData0"), 8)
        return f"{struct.unpack('<Q', b)[0]:016x}"
    except (OSError, struct.error):
        return None


ALIASES = {}   # alias file path -> (mtime, {saved name: shown name})


def sfo_title(path):
    """A PSP save's game name, from its PARAM.SFO (the TITLE entry), or None."""
    try:
        with open(path, "rb") as f:
            b = f.read(65536)
        if b[:4] != b"\0PSF":
            return None
        kt, dt, n = struct.unpack_from("<III", b, 8)
        for i in range(min(n, 64)):
            ko, _fmt, ln, _mx, do = struct.unpack_from("<HHIII", b, 20 + 16 * i)
            if b[kt + ko:b.index(b"\0", kt + ko)] == b"TITLE":
                return b[dt + do:dt + do + ln].split(b"\0")[0].decode("utf-8", "replace").strip() or None
    except (OSError, struct.error, ValueError):
        return None
    return None


def gci_mod(code, file_name):
    """A GameCube mod's save: a memory card file named in romdb/links.json "gc" <disc ID> "saves" (mods keep the real
    game's code, but name their files their own way). The mod's name, or None."""
    for did, rec in romgroups.links().get("gc", {}).items():
        if did[:4].upper() == code:
            for rx, name in (rec.get("saves") or {}).items():
                if re.search(rx, file_name):
                    return name
    return None


def resolve_game(plat, rule, m, rel, folder_path):
    """Return (key, display name) for a file matched by a platform rule."""
    res = rule.get("resolver")
    gd = m.groupdict()
    if res == "gci":
        code = gd.get("id", "").upper()
        mod = gci_mod(code, gd.get("name", ""))
        if mod:   # a mod's own save (same game code as the real game): its own game, keyed like its ROM in the library
            return name_key(mod), mod
        ck = ("gci", folder_path, code)
        if ck not in NAME_CACHE:
            t = gci_title(os.path.join(folder_path, *rel.split("/")))
            if t:
                NAME_CACHE[ck] = t
        fallback = re.sub(r"[_0-9]+$", "", gd.get("name", code)).replace("_", " ").strip() or code
        return code, NAME_CACHE.get(ck, clean_name(fallback))
    if res == "sfo":   # PSP: a folder per save, named <game id><save name>, with the game's name in PARAM.SFO
        gid = gd["id"].upper()
        ck = ("sfo", folder_path, gid)
        if ck not in NAME_CACHE:
            t = sfo_title(os.path.join(folder_path, rel.split("/")[0], "PARAM.SFO"))
            if t:
                NAME_CACHE[ck] = t
        return gid.lower(), NAME_CACHE.get(ck, f"PSP game {gid}")
    if res == "wii":
        tid = gd["id"].lower()
        ck = ("wii", folder_path, tid)
        if ck not in NAME_CACHE:
            NAME_CACHE[ck] = wii_title(folder_path, tid) or f"Wii title {tid.split('/')[-1].upper()}"
        return tid, NAME_CACHE[ck]
    if res == "switch":
        ck = ("switch", folder_path, gd["id"])
        if ck not in NAME_CACHE:
            NAME_CACHE[ck] = switch_program(folder_path, gd["id"]) or gd["id"]
        pid = NAME_CACHE[ck]
        return pid, TITLES.lookup("switch", pid) or f"Switch title {pid.upper()}"
    if res == "alias":
        # A bridge maps this save to the name the other device uses (N64: Project64 folder -> ROM/.srm name),
        # so both devices' saves show as one game.
        path = os.path.normpath(os.path.join(HERE, plat.get("aliases", "")))
        try:
            mt = os.path.getmtime(path)
            if ALIASES.get(path, (None,))[0] != mt:
                ALIASES[path] = (mt, load_json(path, {}))
            amap, owner = ALIASES[path][1], folder_owner(plat.get("folder"))
            # each person's own entry ("<id>|<folder>", the bridge's pick for their saves), else the shared one
            target = (amap.get(f"{owner}|{gd.get('dir', '')}") if owner != admin_id() else None) or amap.get(gd.get("dir", ""))
        except OSError:
            target = None
        display = clean_name(target or gd.get("name", os.path.basename(rel)))
        return name_key(display) or display, display
    if res == "extdata:3ds":   # a 3DS game's extra data: its ID is the middle of the game's title ID (0000055D -> 00055d00)
        ext = int(gd["ext"], 16)
        tdir = os.path.join(folder_path, *rel.split("/extdata/")[0].split("/"), "title", "00040000")
        ck = ("extdata", tdir)
        if ck not in NAME_CACHE or time.time() - NAME_CACHE[ck][0] > 600:
            try:
                NAME_CACHE[ck] = (time.time(), {x.lower() for x in os.listdir(tdir)})
            except OSError:
                NAME_CACHE[ck] = (time.time(), set())
        titles = NAME_CACHE[ck][1]
        # a pair of games can share one (Omega Ruby and Alpha Sapphire): the one whose save is here, else the ID's own
        tid = next((f"{x << 8:08x}" for x in (ext, ext - 1, ext + 1) if f"{x << 8:08x}" in titles), f"{ext << 8:08x}")
        return tid, TITLES.lookup("3ds", tid) or f"{plat['short']} title {tid.upper()}"
    if res and res.startswith("title:"):
        prefix = res.split(":", 1)[1]
        tid = gd["id"]
        return tid.lower(), TITLES.lookup(prefix, tid) or f"{plat['short']} title {tid.upper()}"
    display = clean_name(gd.get("name", os.path.basename(rel)))
    if rule.get("label"):
        display = rule["label"].format(**{k: (v or "") for k, v in gd.items()})
    return name_key(display) or display, display


# ---------------------------------------------------------------- cartridge art (SteamGridDB)

ART_DIR = os.path.join(DATA, "art")
ART_FILE = os.path.join(DATA, "art.json")
ART = load_json(ART_FILE, {})          # game key -> {"status": "ok"|"none", "file", "sgdb", "match", "query", "kind"}
ART_LOCK = threading.Lock()
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
STOP = {"the", "of", "a", "and", "version", "edition", "pokemon"}   # "pokemon" is in so many names it proves nothing


def sgdb_key():
    kf = os.path.join(DATA, "steamgriddb.key")
    try:
        with open(kf, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return os.environ.get("RC_SGDB_KEY", "")


def sgdb(path):
    req = urllib.request.Request("https://www.steamgriddb.com/api/v2" + path,
                                 headers={"Authorization": f"Bearer {sgdb_key()}", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read()).get("data") or []


def search_term(name):
    n = re.sub(r"\s*[\[(][^\])]*[\])]", "", name)            # drop "(JAP)", "[US]" tags
    n = re.sub(r"^(.*?), The\b", r"The \1", n)               # "Legend of Zelda, The - X" -> "The Legend of Zelda - X"
    n = re.sub(r"\s+-\s+", " ", n)
    return re.sub(r"\s+", " ", n).strip()


ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}


def name_tokens(s):
    return [ROMAN.get(t, t) for t in re.findall(r"[a-z0-9]+", s.lower().replace("é", "e")) if t not in STOP]


def similar(query, hit):
    """How well a SteamGridDB title matches our game name (0..1), judged from the query's side."""
    q, h = query.lower().replace("é", "e"), hit.lower().replace("é", "e")
    cq, ch = re.sub(r"[^a-z0-9]", "", q), re.sub(r"[^a-z0-9]", "", h)
    if len(cq) < 4 or len(ch) < 4:
        return 1.0 if q.strip() == h.strip() else 0   # very short names ("N+") must match exactly
    if cq == ch:
        return 1.0   # "Mariokart64" vs "Mario Kart 64"
    tq, th = name_tokens(query), name_tokens(hit)
    if not tq or not th:
        return 0
    def sequel(ts):   # small numbers are sequel numbers; "64", "2049" or "007" are just part of a title
        return {t for t in ts if t.isdigit() and not t.startswith("0") and int(t) <= 20}
    if sequel(tq) != sequel(th):
        return 0     # sequels must match: "Advance Wars 2" is not "Advance Wars", "Fable III" is not "Fable"
    # Most of OUR words must be in the title; a word may be cut off ("Shadow of O" -> "Oblivion").
    hit_words = set(tq)
    return sum(1 for t in hit_words if any(x == t or x.startswith(t) for x in th)) / len(hit_words)


def query_variants(name):
    """N64 and some saves use squashed internal names: also try them spaced out and without a region letter."""
    out = [search_term(name)]
    spaced = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])|(?<=[a-z])(?=[A-Z])", " ", name)   # "PokemonSeaGlass"
    noregion = re.sub(r"(?<=\d)[EJPU]$|\s[EJPU]$", "", spaced).strip()
    for v in (spaced, noregion):
        v = search_term(v)
        if v not in out:
            out.append(v)
    return out


def shrink(data):
    """Downscale to a small PNG when Pillow is installed (optional); otherwise keep the thumbnail as-is."""
    try:
        from io import BytesIO
        from PIL import Image
        im = Image.open(BytesIO(data))
        im.thumbnail((280, 280))
        out = BytesIO()
        im.save(out, "WEBP", quality=85, method=6)
        return out.getvalue(), ".webp"
    except Exception:
        return data, None


ERAS = {"gb": (1989, 2003), "gbc": (1998, 2003), "gba": (2001, 2008), "nds": (2004, 2014), "3ds": (2011, 2020),
        "n64": (1996, 2002), "gc": (2001, 2007), "wii": (2006, 2013), "switch": (2017, 2035), "ps1": (1994, 2006),
        "ps2": (2000, 2013), "x360": (2005, 2016)}


def fetch_art(gkey, query, sgdb_id=None):
    """Find the game on SteamGridDB and save a small logo (or cover) thumbnail. Returns the art record."""
    rec = {"status": "none", "query": query}
    if not sgdb_key():
        return rec
    if not sgdb_id:
        sgdb_id, rec["match"] = sgdb_match(gkey, query)
    if not sgdb_id:
        return rec
    return fetch_art_for(rec, gkey, sgdb_id)


def sgdb_match(gkey, query):
    """The SteamGridDB game for a name: (id, its name), or (None, None)."""
    era = ERAS.get(gkey.split(":", 1)[0])
    for term in query_variants(query):
        hits = sgdb("/search/autocomplete/" + urllib.parse.quote(term))[:10]
        scored = []
        for rank, hit in enumerate(hits):
            if similar(term, hit["name"]) < 0.75:
                continue
            ta, tb = set(name_tokens(term)), set(name_tokens(hit["name"]))
            closeness = len(ta & tb) / max(1, len(ta | tb))            # fewer extra words = closer
            console = 0 if "steam" in (hit.get("types") or []) else 1   # these are console games, not Steam PC games
            year = datetime.fromtimestamp(hit["release_date"], timezone.utc).year if hit.get("release_date") else None
            in_era = 1 if era and year and era[0] <= year <= era[1] else 0   # released while the console was around
            exact = re.sub(r"[^a-z0-9]", "", term.lower().replace("é", "e")) == re.sub(r"[^a-z0-9]", "", hit["name"].lower().replace("é", "e"))
            scored.append((exact, console, closeness, in_era, -rank, hit))
        if scored:
            best = max(scored, key=lambda s: s[:5])[5]
            return best["id"], best["name"]
    return None, None


def fetch_art_for(rec, gkey, sgdb_id):
    rec["sgdb"] = sgdb_id
    choice, kind = None, None
    logos = sgdb(f"/logos/game/{sgdb_id}?types=static&nsfw=false&humor=false")
    for style in ("official", "white", "black", "custom"):
        choice = next((x for x in logos if x.get("style") == style), None)
        if choice:
            kind = "logo"
            break
    if not choice:
        grids = sgdb(f"/grids/game/{sgdb_id}?dimensions=600x900,342x482,660x930&types=static&nsfw=false&humor=false")
        choice, kind = (grids[0], "cover") if grids else (None, None)
    if not choice:
        return rec
    url = choice.get("thumb") or choice["url"]
    ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower() or ".png"
    os.makedirs(ART_DIR, exist_ok=True)
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
        data = r.read()
    data, new_ext = shrink(data)
    fn = re.sub(r"[^a-z0-9]+", "-", gkey.lower()).strip("-") + (new_ext or ext)
    with open(os.path.join(ART_DIR, fn), "wb") as f:
        f.write(data)
    rec.update(status="ok", file=fn, kind=kind, style=choice.get("style"))
    return rec


STEAM_ART = {   # what Steam shows, and the SteamGridDB images for each (static, no NSFW or joke art)
    "poster": "/grids/game/{id}?dimensions=600x900&types=static&nsfw=false&humor=false",
    "capsule": "/grids/game/{id}?dimensions=920x430,460x215&types=static&nsfw=false&humor=false",
    "hero": "/heroes/game/{id}?types=static&nsfw=false&humor=false",
    "logo": "/logos/game/{id}?types=static&nsfw=false&humor=false",
    "icon": "/icons/game/{id}?types=static&nsfw=false&humor=false",
}


def steam_art(gkey, name, workdir):
    """The full Steam art set from SteamGridDB, downloaded into workdir: {kind: path}. Official logos and icons
    first; only formats Steam shows (PNG, JPEG, and ICO for the icon)."""
    if not sgdb_key():
        return {}
    sid = (ART.get(gkey) or {}).get("sgdb") or sgdb_match(gkey, name)[0]
    if not sid:
        return {}
    out = {}
    for kind, q in STEAM_ART.items():
        try:
            hits = sgdb(q.format(id=sid))
        except Exception:
            continue
        ok_ext = (".png", ".jpg", ".jpeg", ".ico") if kind == "icon" else (".png", ".jpg", ".jpeg")
        hits = [h for h in hits if os.path.splitext(urllib.parse.urlparse(h["url"]).path)[1].lower() in ok_ext]
        if kind in ("logo", "icon"):
            hits.sort(key=lambda h: h.get("style") != "official")
        if not hits:
            continue
        url = hits[0]["url"]
        dest = os.path.join(workdir, kind + os.path.splitext(urllib.parse.urlparse(url).path)[1].lower())
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r, open(dest, "wb") as f:
                f.write(r.read())
            out[kind] = dest
        except OSError:
            pass
    return out


def lib_steam(body):
    """Add a game a PC has to Steam there (a non-Steam shortcut set up like that console's other games): the Gaming
    PC, or someone's own PC once they've run the Retro Cloud Steam setup on it (see steam_job)."""
    it = next((x for x in library_items() if x["id"] == body.get("item")), None)
    if not it:
        raise ValueError("That game isn't in the library any more - refresh")
    did = str(body.get("device") or "PC")
    dc = lib_cfg().get("devices", {}).get(did) or {}
    folder = (dc.get("systems") or {}).get(it["system"])
    st = load_json(state_path(dc["state"]), {}) if dc.get("state") else {}
    helper = dc.get("via") == "inbox" and (st.get("device") or {}).get("steamHelper")
    if dc.get("via") != "ssh" and not helper:
        raise ValueError("Add to Steam needs the Retro Cloud Steam setup run on that PC first")
    if not folder:
        raise ValueError(f"The {dc.get('name', did)} doesn't have a folder for these games")
    d = lib_device(did)
    sent = load_json(SENT_FILE, {})
    files = (st.get("device") or {}).get("sd") or []
    pg = next((f for f in files if sent.get(f"{did}|{f['path']}") == it["id"]), None) or \
        next((f for f in files if f.get("system") == it["system"] and (f.get("game") or f["path"].rsplit("/", 1)[-1]).lower() == it["file"].lower()), None)
    if not pg and body.get("action") == "remove":   # the game's file is gone from the PC, but its Steam shortcut is still there
        fo = folder.replace("\\", "/").lower().rstrip("/") + "/"
        hit = next((r for x in (st.get("device") or {}).get("steam") or [] for r in x.get("roms", [])
                    if r.replace("\\", "/").lower().startswith(fo) and it["file"].lower() in (r.replace("\\", "/").rsplit("/", 1)[-1], folder_game(r))), None)
        pg = {"path": hit.replace("\\", "/")} if hit else None
    if not pg:
        raise ValueError(f"The {d['name']} doesn't have this game yet: transfer it there first")
    action = "remove" if body.get("action") == "remove" else "add"
    waiting = next((x for x in list_transfers() if x.get("kind") == "steam" and x.get("device") == did and x.get("dest") == f"steam:{pg['path']}"
                    and x.get("state") in ("queued", "sending")), None)
    if waiting and action == "remove" and waiting.get("action") != "remove" and (waiting.get("waiting") or waiting.get("state") == "queued"):
        lib_cancel({"id": waiting["id"]})   # an add that hasn't happened yet: just taken back
        return {"ok": True, "cancelled": waiting["id"]}
    j = queue_steam(it, pg["path"], folder, action, device=did)
    return {"ok": True, "job": j["id"]}


def steam_off(did, path, system):
    """A game taken off a PC comes out of Steam there too: an add still waiting for it is taken back (it would wait hours
    for a game that isn't coming) and the shortcut the PC has for it is removed. The Steam job's id, or None."""
    for x in list_transfers():
        if x.get("kind") == "steam" and x.get("device") == did and x.get("dest") == f"steam:{path}" and x.get("action") != "remove" \
                and (x.get("state") == "queued" or x.get("waiting")):
            try:
                lib_cancel({"id": x["id"]})
            except ValueError:
                pass
    dc = lib_cfg().get("devices", {}).get(did) or {}
    st = load_json(state_path(dc["state"]), {}) if dc.get("state") else {}
    want = path.replace("\\", "/").lower()
    sc = next((x for x in (st.get("device") or {}).get("steam") or []
               if any(r.replace("\\", "/").lower() == want for r in x.get("roms") or [])), None)
    folder = (dc.get("systems") or {}).get(system)
    if not sc or not folder:
        return None
    it = next((x for x in library_items() if x["id"] == load_json(SENT_FILE, {}).get(f"{did}|{path}")), None) or \
        next((x for x in library_items() if x["system"] == system and x["file"].lower() == want.rsplit("/", 1)[-1]), None)
    if it:
        return queue_steam(it, path, folder, "remove", device=did)["id"]
    j = new_job("steam", did, name=str(sc.get("name") or path.rsplit("/", 1)[-1])[:100], system=system, item=None, gkey=None,
                rom=path, folder=folder, dest=f"steam:{path}", action="remove", template=None)
    LINK_WAKE.set()
    return j["id"]


def folder_game(path):
    """A Wii U game's folder name from its program's path (<game>/code/<name>.rpx), lower case, else None."""
    parts = path.replace("\\", "/").lower().split("/")
    return parts[-3] if len(parts) >= 3 and parts[-2] == "code" and parts[-1].endswith(".rpx") else None


def steam_takeback(j):
    link = link_for(j.get("device"))
    if link is not None and hasattr(link, "steam_cancel"):
        link.steam_cancel(j["id"])
        scan((lib_cfg().get("devices", {}).get(j["device"]) or {}).get("folder"))


def game_title(it):
    """A library game's proper name, as on its card (a rename there, else the official name for what's inside the file), not
    its file's: a GodMode9 cartridge backup is called "0004000000177000_v00.trim", and Steam and the art search need
    "The Legend of Zelda: Tri Force Heroes"."""
    gid = it.get("gid")
    if not gid and it["system"] == "3ds":   # not identified yet (a file that has only just landed): read its title ID now
        sysc = lib_system("3ds")
        tid = romid.n3ds_tid(os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))) if sysc else None
        gid = "3ds:" + romid.n3ds_base(tid) if tid else None
    if not gid:
        return it["name"]
    return CFG.local.get("groupNames", {}).get(gid) or romgroups.group_name(it["system"], gid, [it]) or it["name"]


def queue_steam(it, rom, folder, action="add", device="PC"):
    """A Steam job for a game on a PC: the shortcut, its SteamGridDB art and its collection (see steam_job). One the
    same game is already waiting for is used, not queued twice."""
    same = next((x for x in list_transfers() if x.get("kind") == "steam" and x.get("device") == device and x.get("dest") == f"steam:{rom}"
                 and (x.get("action") or "add") == action and x.get("state") in ("queued", "sending")), None)
    if same:
        return same
    name = game_title(it).strip()[:100]
    j = new_job("steam", device, name=name, system=it["system"], item=it["id"], gkey=owners_game_key(it["key"], device), rom=rom, folder=folder,
                dest=f"steam:{rom}", action=action,
                template=CFG.local.get("steamTemplates", {}).get(it["system"]) if device == "PC" else None)   # chosen: used over copying
    LINK_WAKE.set()
    return j


# ---------------------------------------------------------------- box art that goes with a ROM to a device

BOXART_DIR = os.path.join(DATA, "boxart")   # found once, reused for every device
LIBRETRO_REPO = {   # libretro-thumbnails: box art named exactly like the No-Intro / Redump file names
    "gba": "Nintendo_-_Game_Boy_Advance", "gbc": "Nintendo_-_Game_Boy_Color", "gb": "Nintendo_-_Game_Boy", "nds": "Nintendo_-_Nintendo_DS",
    "n64": "Nintendo_-_Nintendo_64", "snes": "Nintendo_-_Super_Nintendo_Entertainment_System", "nes": "Nintendo_-_Nintendo_Entertainment_System",
    "smd": "Sega_-_Mega_Drive_-_Genesis", "sms": "Sega_-_Master_System_-_Mark_III", "gg": "Sega_-_Game_Gear", "ps1": "Sony_-_PlayStation",
    "ps2": "Sony_-_PlayStation_2", "psp": "Sony_-_PlayStation_Portable", "gc": "Nintendo_-_GameCube", "wii": "Nintendo_-_Wii",
    "3ds": "Nintendo_-_Nintendo_3DS",
}


def boxart_for(it):
    """A box-art image for a library item: libretro-thumbnails by its official No-Intro name (or its file name, for
    disc sets named the Redump way), else the SteamGridDB cover. Cached; None if nothing's found."""
    os.makedirs(BOXART_DIR, exist_ok=True)
    key = hashlib.md5(f"{it['system']}|{it.get('official') or it['file']}".encode()).hexdigest()
    for ext in (".png", ".jpg"):
        if os.path.exists(os.path.join(BOXART_DIR, key + ext)):
            return os.path.join(BOXART_DIR, key + ext)
    miss = os.path.join(BOXART_DIR, key + ".none")
    if os.path.exists(miss) and time.time() - os.path.getmtime(miss) < 30 * 86400:
        return None   # looked in the last 30 days and found nothing
    repo = LIBRETRO_REPO.get(it["system"])
    stem = re.sub(r"(?i)\.nkit$", "", os.path.splitext(it["file"])[0])
    names = [n for n in dict.fromkeys([it.get("official"), stem]) if n]
    for n in names if repo else []:
        safe = re.sub(r'[&*/:`<>?\\|"]', "_", n)
        url = f"https://raw.githubusercontent.com/libretro-thumbnails/{repo}/master/Named_Boxarts/{urllib.parse.quote(safe)}.png"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
                data = r.read()
            if data[:4] == b"\x89PNG":
                with open(os.path.join(BOXART_DIR, key + ".png"), "wb") as f:
                    f.write(data)
                return os.path.join(BOXART_DIR, key + ".png")
        except OSError:
            pass
    if sgdb_key():
        try:
            sid = (ART.get(it["key"]) or {}).get("sgdb") or sgdb_match(it["key"], it["name"])[0]
            grids = sgdb(f"/grids/game/{sid}?dimensions=600x900,342x482,660x930&types=static&nsfw=false&humor=false") if sid else []
            grids = [g for g in grids if os.path.splitext(urllib.parse.urlparse(g["url"]).path)[1].lower() in (".png", ".jpg", ".jpeg")]
            if grids:
                url = grids[0]["url"]
                ext = ".png" if url.lower().endswith(".png") else ".jpg"
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r:
                    data = r.read()
                with open(os.path.join(BOXART_DIR, key + ext), "wb") as f:
                    f.write(data)
                return os.path.join(BOXART_DIR, key + ext)
        except OSError:
            pass
    open(miss, "w").close()
    return None


def knulli_gamelist(xml_text, rom_file, name, image_rel):
    """A Knulli (EmulationStation) gamelist.xml with this ROM's entry pointing at its image; other entries untouched."""
    root = ET.fromstring(xml_text) if xml_text and xml_text.strip() else ET.Element("gameList")
    path = "./" + rom_file
    game = next((g for g in root.findall("game") if (g.findtext("path") or "").strip() == path), None)
    if game is None:
        game = ET.SubElement(root, "game")
        ET.SubElement(game, "path").text = path
        ET.SubElement(game, "name").text = name
    img = game.find("image")
    if img is None:
        img = ET.SubElement(game, "image")
    img.text = image_rel
    if hasattr(ET, "indent"):
        ET.indent(root, space="\t")
    return '<?xml version="1.0"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def push_boxart(link, j, dc):
    """After a ROM reaches the phone or the Knulli handheld, its box art goes too, where that device's frontend looks:
    Daijisho: <rom folder>/art/<rom name>.png. Knulli: <rom folder>/media/images/<rom name>.png, named in the
    folder's gamelist.xml. Best effort: a game without art still arrived fine."""
    via = dc.get("via")
    if via not in ("adb", "samba") or not j.get("item"):
        return None
    it = next((x for x in library_items() if x["id"] == j["item"]), None)
    art = boxart_for(it) if it else None
    if not art:
        return None
    folder, fn = j["dest"].rsplit("/", 1)
    stem, ext = os.path.splitext(fn)[0], os.path.splitext(art)[1]
    dest = f"{device_art_dir(via, folder)}/{stem}{ext}"
    link.send(art, dest, os.path.getsize(art))
    if via == "samba":
        update_knulli_gamelist(link, folder, [(fn, it["name"], f"./media/images/{stem}{ext}")], j["id"])
    return dest


def device_art_dir(via, folder):
    """Where a device's frontend looks for a ROM's cover: Daijisho (phone, ADB) <folder>/art, Knulli <folder>/media/images."""
    return f"{folder}/art" if via == "adb" else f"{folder}/media/images"


def update_knulli_gamelist(link, folder, entries, tag):
    """Add (rom file, name, image) entries to a Knulli folder's gamelist.xml: the handheld's copy is read and written
    once, and the old one is kept on the hub too, in case it's ever needed back."""
    import tempfile
    tmp = os.path.join(tempfile.gettempdir(), f"rc-gamelist-{tag}.xml")
    try:
        try:
            link.fetch(f"{folder}/gamelist.xml", tmp)
            xml = open(tmp, encoding="utf-8").read()
        except (OSError, IOError):
            xml = ""
        if xml:
            bdir = os.path.join(DATA, "gamelist-backups")
            os.makedirs(bdir, exist_ok=True)
            with open(os.path.join(bdir, re.sub(r"[^A-Za-z0-9]+", "-", folder).strip("-") + ".xml"), "w", encoding="utf-8") as f:
                f.write(xml)
        for fn, name, img in entries:
            xml = knulli_gamelist(xml, fn, name, img)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(xml)
        link.send(tmp, f"{folder}/gamelist.xml", os.path.getsize(tmp))
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def lib_artfill(body):
    """Fill in box art for every game already on the phone or the Knulli handheld that doesn't have a cover there yet."""
    did = body.get("device")
    dc = lib_cfg().get("devices", {}).get(did) or {}
    if dc.get("via") not in ("adb", "samba"):
        raise ValueError("Box art is filled in on the phone and the Knulli handheld")
    j = new_job("artfill", did, name="Box art", dest="artfill", size=0)
    LINK_WAKE.set()
    return {"ok": True, "job": j["id"]}


def art_fill(link, j, dc, save):
    """For each game on the device (matched to the library), send its cover where the frontend looks unless one
    is already there. Knulli's gamelist.xml for each folder is read and written once."""
    st = load_json(state_path(dc["state"]), {}) if dc.get("state") else {}
    files = (st.get("device") or {}).get("sd") or []
    items = library_items()
    by_file = {(it["system"], it["file"].lower()): it for it in items}
    by_key = {(it["system"], it["key"]): it for it in items}
    sent = load_json(SENT_FILE, {})
    by_id = {it["id"]: it for it in items}
    todo = {}
    for f in files:
        sysc = lib_system(f.get("system")) or {}
        if not sysc.get("ext") or not lib_file_ok(sysc, f["path"]):
            continue
        fn = f["path"].rsplit("/", 1)[-1]
        it = by_id.get(sent.get(f"{j['device']}|{f['path']}")) or by_file.get((f["system"], fn.lower())) or \
            by_key.get((f["system"], lib_key(sysc, clean_name(os.path.splitext(fn)[0]))))
        if it:
            todo.setdefault(f["path"].rsplit("/", 1)[0], []).append((fn, it))
    total = sum(len(v) for v in todo.values())
    added = missing = done = 0
    for folder, games in todo.items():
        art_dir = device_art_dir(dc["via"], folder)
        have = {os.path.splitext(x)[0].lower() for x in link.list_dir(art_dir)}
        new_entries = []
        for fn, it in games:
            done += 1
            stem = os.path.splitext(fn)[0]
            if stem.lower() in have:
                continue
            art = boxart_for(it)
            if not art:
                missing += 1
                continue
            ext = os.path.splitext(art)[1]
            link.send(art, f"{art_dir}/{stem}{ext}", os.path.getsize(art))
            added += 1
            new_entries.append((fn, it["name"], f"./media/images/{stem}{ext}"))
            save(state="sending", sent=done, size=total)
        if dc["via"] == "samba" and new_entries:
            update_knulli_gamelist(link, folder, new_entries, j["id"])
    return {"checked": total, "added": added, "noArt": missing}


# Where emulators are usually kept on a Windows PC; a PC's own "emulatorRoots" (hub-config.json) are looked in first.
EMULATOR_ROOTS = ["C:/Emulation", "D:/Emulation", "C:/Program Files/RetroArch", "C:/RetroArch-Win64"]


def steam_emulators(q):
    """Programs on your PC that could be a console's emulator, and the setup saved for each console."""
    link = link_for("PC")
    if not link or not hasattr(link, "find_programs"):
        raise ValueError("Your PC isn't linked")
    dc = lib_cfg().get("devices", {}).get("PC") or {}
    return {"programs": link.find_programs(list(dc.get("emulatorRoots") or []) + EMULATOR_ROOTS), "templates": CFG.local.get("steamTemplates", {}),
            "consoles": steam_consoles(), "drive": dc.get("drive") or "C"}


def steam_consoles():
    """Each console your PC has a folder for, and what Add to Steam starts its games with: the emulator chosen on
    the page, else what that console's shortcuts already in Steam use (the most common one), else nothing yet. Plus
    the consoles it has no folder for, to add one."""
    dc = lib_cfg().get("devices", {}).get("PC") or {}
    st = (load_json(link_state_file("PC"), {}).get("device") or {}) if dc.get("state") else {}
    templates = CFG.local.get("steamTemplates", {})
    added = (CFG.local.get("libSystems") or {}).get("PC") or {}
    on, off = [], []
    for sysc in lib_cfg().get("systems", []):
        sid = sysc["id"]
        folder = (dc.get("systems") or {}).get(sid)
        row = {"id": sid, "name": sysc["name"], "short": sysc.get("short") or sid, "suggest": STEAM_LAUNCH.get(sid, '"{rom}"'),
               "libFolder": sysc.get("folder")}
        if not folder:
            off.append(row)
            continue
        fo = folder.replace("/", chr(92)).lower().rstrip(chr(92)) + chr(92)
        count = collections.Counter()
        for x in st.get("steam") or []:
            for r in x.get("roms", []):
                if r.startswith(fo) and x.get("exe") is not None:
                    swap = lambda v: re.sub(re.escape(r), "{rom}", v or "", flags=re.I)   # noqa: E731
                    count[(swap(x["exe"]), swap(x.get("launch")), x.get("tag") or "")] += 1
                    break
        copied = None
        if count:
            (exe, launch, tag), n = count.most_common(1)[0]
            copied = {"exe": exe, "launch": launch, "tag": tag, "count": sum(count.values())}
        on.append(dict(row, folder=folder, added=sid in added, chosen=templates.get(sid), copied=copied))
    return {"on": on, "off": off, "listed": st.get("listed")}


def device_system(body):
    """Give your PC a folder for a console it hasn't got one for (say Wii U, once its emulator is installed), or
    take one added here away again. {system, folder} or {system, remove: true}"""
    did = str(body.get("device") or "PC")
    dc = lib_cfg().get("devices", {}).get(did) or {}
    if dc.get("via") != "ssh":
        raise ValueError("Consoles can only be added to your PC here")
    sid = body.get("system")
    sysc = lib_system(sid)
    if not sysc:
        raise ValueError("Unknown system")
    if body.get("remove"):
        if sid not in ((CFG.local.get("libSystems") or {}).get(did) or {}):
            raise ValueError("That console's folder came with the setup, so it can't be taken away here")
        CFG.update_local(lambda l: l["libSystems"][did].pop(sid, None))
        CFG.update_local(lambda l: (l.get("steamTemplates") or {}).pop(sid, None))
    else:
        folder = (body.get("folder") or "").strip().strip('"').replace(chr(92), "/").rstrip("/")
        if not re.match(r"^[A-Za-z]:/.+", folder) or ".." in folder:
            raise ValueError("Type the folder's full path on the PC, e.g. D:/Games/Wii U")
        if sid in (dc.get("systems") or {}) and sid not in ((CFG.local.get("libSystems") or {}).get(did) or {}):
            raise ValueError(f"The {dc.get('name', did)} already has a {sysc['name']} folder")
        CFG.update_local(lambda l: l.setdefault("libSystems", {}).setdefault(did, {}).__setitem__(sid, folder))
    path = link_state_file(did)
    st = load_json(path, {})
    st.setdefault("device", {})["listed"] = 0   # list its games again on the next pass
    save_json(path, st)
    LINK_WAKE.set()
    return {"ok": True}


def steam_template(body):
    """The emulator a console's games start with in Steam: chosen once, then every game of that console added after
    follows it (over what its shortcuts already in Steam use). {system, exe, launch (with {rom}), tag (the
    collection)}, or {system, clear: true} to go back to copying the shortcuts already there."""
    sid = body.get("system")
    if not lib_system(sid):
        raise ValueError("Unknown system")
    if body.get("clear"):
        CFG.update_local(lambda l: (l.get("steamTemplates") or {}).pop(sid, None))
        return {"ok": True}
    exe = (body.get("exe") or "").strip().strip('"')
    if not re.match(r"^[A-Za-z]:[/\\].+\.exe$", exe, re.I):
        raise ValueError("Pick the emulator's program (an .exe on your PC)")
    launch = (body.get("launch") or '"{rom}"').strip()
    if "{rom}" not in launch:
        raise ValueError("The options need {rom} where the game's file goes")
    tag = (body.get("tag") or lib_system(sid)["name"]).strip()[:60]
    CFG.update_local(lambda l: l.setdefault("steamTemplates", {}).__setitem__(sid, {
        "exe": f'"{exe}"', "startDir": exe.rsplit(chr(92), 1)[0] if chr(92) in exe else exe.rsplit("/", 1)[0], "launch": launch, "tag": tag}))
    return {"ok": True}


STEAM_WAIT_DAYS = 7   # a request their PC hasn't picked up by then is taken back
# The Retro Cloud Steam setup for someone's own Windows PC (pc/steam_setup.ps1 inside a .bat, with the helper's files):
# Python's official portable build, checked against this fingerprint before it's used
STEAM_PY = ("https://www.python.org/ftp/python/3.13.16/python-3.13.16-embed-amd64.zip",
            "97dae5274cc54867065e8d5a3226e48c35017ed332a0fdb0e27d5b5821961297")
STEAM_LAUNCH = {   # a sensible start for each console's options in the setup ({rom}: the game); they can change it
    "gb": '-L cores\\gambatte_libretro.dll -f "{rom}"', "gbc": '-L cores\\gambatte_libretro.dll -f "{rom}"',
    "gba": '-L cores\\mgba_libretro.dll -f "{rom}"', "nds": '-L cores\\melondsds_libretro.dll -f "{rom}"',
    "n64": '-L cores\\mupen64plus_next_libretro.dll -f "{rom}"', "3ds": '-f "{rom}"', "ps1": '-batch -fullscreen "{rom}"', "ps2": '-batch -fullscreen "{rom}"',
    "gc": '-b -e "{rom}"', "wii": '-b -e "{rom}"', "switch": '--fullscreen "{rom}"', "wiiu": '-f -g "{rom}"',
    "snes": '-L cores\\snes9x_libretro.dll -f "{rom}"', "nes": '-L cores\\fceumm_libretro.dll -f "{rom}"',
    "sms": '-L cores\\genesis_plus_gx_libretro.dll -f "{rom}"', "gg": '-L cores\\genesis_plus_gx_libretro.dll -f "{rom}"',
    "smd": '-L cores\\genesis_plus_gx_libretro.dll -f "{rom}"', "psp": '--fullscreen "{rom}"'}
STEAM_FILES = {"app/steam_helper.py": "steam_helper.py", "app/steam_add.py": "steam_add.py", "app/vendor/vdf/__init__.py": "vendor/vdf/__init__.py",
               "app/vendor/vdf/vdict.py": "vendor/vdf/vdict.py", "app/vendor/vdf/LICENSE": "vendor/vdf/LICENSE"}


def mark_inbox(lid, lib):
    """Keeps the note inside someone's Retro Cloud ROMs folder saying whose PC it is (.retrocloud-steam/device.json):
    the Steam setup, one file for every PC, reads it to know which PC it's on. Written only when it's missing or wrong."""
    want = {"device": lid, "name": lib.get("name") or lid}
    link = device_links.InboxLink(lib)
    if load_json(link._box("device.json"), None) == want:
        return False
    link.mark_device(lid, want["name"])
    scan(lib.get("folder"))
    return True


def steam_setup(did=None):
    """The Steam setup, one download for every Windows PC (Toolbox): (file name, bytes) of a .bat that asks where Steam,
    the Retro Cloud ROMs folder and each console's emulator are, then installs and starts the helper. Which PC it's on
    comes from the note in the ROMs folder picked (mark_inbox). With a device's id (its settings' Download), that PC's
    note is made sure of first."""
    import base64
    if did:
        lid, lib = next(((k, v) for k, v in (CFG.local.get("libDevices") or {}).items() if v.get("syncthing") == did and v.get("via") == "inbox"),
                        (None, None))
        if not lib:
            raise ValueError("That device has no Retro Cloud ROMs folder: connect it again from Add a device")
        mark_inbox(lid, lib)
    emus = {c["id"]: c for c in load_json(EMULATORS_FILE, {"consoles": []})["consoles"]}
    systems = []
    rank = {cid: i for i, cid in enumerate(emus)}   # the Emulators tab's order
    for sysc in sorted(lib_cfg().get("systems", []), key=lambda x: rank.get(x.get("platform") or x["id"], 99)):
        sid = sysc["id"]
        pc = (emus.get(sysc.get("platform") or sid) or {}).get("pc") or []
        systems.append({"id": sid, "name": sysc["name"], "suggest": " or ".join(e["name"] for e in pc[:2]),
                        "launch": STEAM_LAUNCH.get(sid, '"{rom}"')})
    pcdir = os.path.join(HERE, "pc")
    files = {k: base64.b64encode(open(os.path.join(pcdir, v), "rb").read()).decode() for k, v in STEAM_FILES.items()}
    ps = open(os.path.join(pcdir, "steam_setup.ps1"), encoding="utf-8").read()
    q = lambda v: v.replace("'", "''")   # noqa: E731 - inside PowerShell's single quotes
    for k, v in {"@@SYSTEMS@@": json.dumps(systems),
                 "@@PYURL@@": STEAM_PY[0], "@@PYSHA@@": STEAM_PY[1], "@@FILES@@": json.dumps(files)}.items():
        ps = ps.replace(k, q(v))
    bat = ("@echo off\r\n"
           "rem Retro Cloud: Add to Steam, for any Windows PC with a Retro Cloud ROMs folder. Run it again any time to add or change an emulator.\r\n"
           "set \"RC_SELF=%~f0\"\r\n"
           "powershell -NoProfile -ExecutionPolicy Bypass -STA -Command \"$s = [IO.File]::ReadAllText($env:RC_SELF); "
           "$i = $s.LastIndexOf('#' + '#PS#' + '#'); Invoke-Expression $s.Substring($i)\"\r\n"
           "exit /b\r\n##PS##\r\n") + ps.replace("\r\n", "\n").replace("\n", "\r\n")
    return "Retro Cloud Steam setup.bat", bat.encode("utf-8")


def steam_helper_state(did):
    """Has the setup been run on this PC (the helper reports in), and which consoles did it set up?"""
    lid = next((k for k, v in (CFG.local.get("libDevices") or {}).items() if v.get("syncthing") == did and v.get("via") == "inbox"), None)
    if not lid:
        return {"ok": True, "inbox": False}
    dv = load_json(link_state_file(lid), {}).get("device") or {}
    names = {x["id"]: x["name"] for x in lib_cfg().get("systems", [])}
    hs = dv.get("steamHelper")
    return {"ok": True, "inbox": True, "ready": bool(hs), "at": (hs or {}).get("at"), "error": (hs or {}).get("error"),
            "systems": [names.get(x, x) for x in dv.get("steamSystems") or []]}


def steam_job(link, j):
    """Fetch the art here (with the admin's SteamGridDB key, which never leaves this PC), then have the PC add the
    shortcut: your PC straight away over SSH (device_links.SshLink.steam_shortcut), someone else's PC through its
    helper (InboxLink.steam_request): {"pending": True} until it answers."""
    if hasattr(link, "steam_request"):
        res = link.steam_result(j["id"])
        if res is not None:
            return res
        if j.get("requested"):
            if time.time() - _iso_ts(j.get("requested")) > STEAM_WAIT_DAYS * 86400:
                link.steam_cancel(j["id"])
                return {"ok": False, "error": "Their PC didn't pick it up: is it on, with the Retro Cloud Steam helper running?"}
            return {"pending": True}
        import tempfile
        work = tempfile.mkdtemp(prefix="rc-steam-")
        try:
            art = steam_art(j["gkey"], j["name"], work) if j.get("action") != "remove" else {}
            link.steam_request(art, {"id": j["id"], "action": j.get("action") or "add", "rom": j["rom"], "folder": j["folder"],
                                     "system": j["system"], "name": j["name"]})
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return {"pending": True, "requested": True}
    if not hasattr(link, "steam_shortcut"):
        return {"ok": False, "error": "Steam shortcuts can only be added on your PC"}
    import tempfile
    work = tempfile.mkdtemp(prefix="rc-steam-")
    try:
        art = steam_art(j["gkey"], j["name"], work) if j.get("action") != "remove" else {}
        files = {"steam_add.py": os.path.join(HERE, "pc", "steam_add.py")}
        files.update({os.path.basename(p): p for p in art.values()})
        return link.steam_shortcut(files, {"id": j["id"], "rom": j["rom"], "folder": j["folder"], "name": j["name"], "art": art,
                                           "action": j.get("action") or "add", "template": j.get("template"),
                                           "forceTemplate": bool(j.get("template"))})
    finally:
        shutil.rmtree(work, ignore_errors=True)


def art_query(g):
    """What to search for: the game name, or for a PS2 card the game it was most recently saved with."""
    if g.get("contents"):
        latest = max(g["contents"], key=lambda c: c.get("modified") or "")
        return latest["title"]
    return g["name"]


def art_worker():
    """Fetch art for games that don't have any yet - once per game, a second apart."""
    while True:
        with STATE.lock:
            games = list(STATE.snapshot.get("games", []))
        todo = []
        for g in games:
            if g.get("unformatted") or (not g.get("contents") and g["platform"] == "ps2"):
                continue
            q = art_query(g)
            rec = ART.get(g["key"])
            if not rec or (rec.get("auto", True) and rec.get("query") != q and rec.get("status") != "ok"):
                todo.append((g["key"], q))
        if games and not todo:   # save games done: the ROM library next
            with LIB_LOCK:
                lib = list(LIB["items"])
            for it in lib:
                q = game_title(it) if it.get("gid") else it["name"]   # the game's name, not a dump's "0004000000177000_v00.trim"
                rec = ART.get(it["key"])
                if (not rec or (rec.get("auto", True) and rec.get("query") != q and rec.get("status") != "ok")) and (it["key"], q) not in todo:
                    todo.append((it["key"], q))
            todo = todo[:200]
        for gkey, q in todo:
            try:
                rec = fetch_art(gkey, q)
            except Exception as e:   # network hiccup: try again on the next pass
                print(f"art: {gkey}: {e}")
                continue
            with ART_LOCK:
                ART[gkey] = rec
                save_json(ART_FILE, ART)
            time.sleep(1)
        time.sleep(10 if not games else 300 if not todo else 30)   # no games yet = first scan still running


def art_key(gkey):
    """Where a game's art is kept: its ROM's key in the library (a save named by a title ID or disc code, or someone's
    own save), so a ROM and its save always show the same art."""
    return cover_alias(gkey) or base_game_key(gkey)


def set_art(body):
    """From the game page: search again with different words, use a SteamGridDB game id, or turn art off. Kept under
    art_key: the ROM and every save of it change together."""
    gkey = art_key(body["key"])
    if body.get("none"):
        rec = {"status": "none", "auto": False, "query": ""}
    else:
        q = (body.get("query") or "").strip()
        sid = body.get("sgdbId")
        if sid:
            sid = int(re.sub(r"\D", "", str(sid)) or 0) or None
        if not q and not sid:
            raise ValueError("Type a game name or a SteamGridDB game id")
        rec = fetch_art(gkey, q or "", sid)
        rec["auto"] = False
        if rec["status"] != "ok":
            raise ValueError("No artwork found for that - try a different name")
    with ART_LOCK:
        ART[gkey] = rec
        save_json(ART_FILE, ART)
    with STATE.lock:
        for g in STATE.snapshot.get("games", []):
            if art_key(g["key"]) == gkey:
                g["art"] = art_info(gkey)
    return {"ok": True, "art": art_info(gkey)}


def art_info(gkey):
    rec = ART.get(gkey)
    if not rec or rec.get("status") != "ok":
        return None
    try:
        v = int(os.path.getmtime(os.path.join(ART_DIR, rec["file"])))
    except OSError:
        return None
    return {"url": f"/art/{rec['file']}?v={v}", "kind": rec.get("kind"), "style": rec.get("style"),
            "match": rec.get("match"), "sgdb": rec.get("sgdb")}


def boxart_cached(it):
    """A library item's box art if it's already here (never goes online): what the covers are made from first."""
    key = hashlib.md5(f"{it['system']}|{it.get('official') or it['file']}".encode()).hexdigest()
    for ext in (".png", ".jpg"):
        f = os.path.join(BOXART_DIR, key + ext)
        if os.path.exists(f):
            return f
    return None


def cover_aliases(items):
    """Saves named by a title ID or game code -> the same game in the ROM library, which is named by its title: 3DS,
    Switch, Wii U and Xbox 360 saves by title ID, GameCube and Wii saves by disc code. One cover serves both."""
    out = {}
    for it in items:
        if (it.get("part") or "game") != "game" or not it.get("key"):
            continue
        sysid, k = it["system"], it["key"]
        if it.get("tid"):
            t = it["tid"].lower()
            t = romid.n3ds_base(t) if sysid == "3ds" else t
            for code in (t, t[-8:], t[:-3] + "000" if sysid == "switch" else t):
                out.setdefault(f"{sysid}:{code}", k)
                if sysid == "switch":
                    out.setdefault(f"switch-eden:{code}", k)
            if sysid == "wii" and len(t) == 16:   # a WiiWare game: its save is title/<high>/<low>
                out.setdefault(f"wii:{t[:8]}/{t[8:]}", k)
        if it.get("discId") and sysid in ("gc", "wii") and not it.get("basedOn"):
            code = it["discId"][:4].upper()
            out.setdefault(f"{sysid}:{code}", k)
            if sysid == "wii":
                out.setdefault("wii:00010000/" + code.encode("ascii", "replace").hex(), k)
    return out


def cover_alias(key):
    """The library game a save is the same game as, when their keys differ (see cover_aliases and name_aliases); None
    if none. A save and its library game are one game page."""
    bk = covers.base_key(key)
    return LIB.get("aliases", {}).get(bk) or SAVE_ALIASES.get(bk)


SAVE_ALIASES = {}   # a save's key -> its library game's key, when only a version or region tag tells them apart


def name_aliases(games):
    """Saves named a little differently from their game in the library ("Digimon World 1.5 - Test Build 1.3.3" and the
    library's "Digimon World 1.5 - Test Build", "Pokemon Emerald (USA)" and "Pokemon Emerald"): their file names matched
    by the library's own clean-up of file names (tags and a version dropped), on the same console. A save that already has a library game
    of its own name, or one by title ID or disc code, keeps it."""
    with LIB_LOCK:
        keys = {it["key"] for it in LIB.get("items") or [] if (it.get("part") or "game") == "game" and it.get("key")}
        by_id = LIB.get("aliases", {})
    out = {}
    for g in games:
        base = covers.base_key(g.get("key"))
        if not base or base in keys or base in by_id or ":" not in base:
            continue
        # by the save's own file names (as the library's are named), never its display name: a PS1 mod's card keeps
        # the original game's title, and a rename is only what the person likes to see
        names = [os.path.splitext(os.path.basename(str(f.get("rel") or "")))[0] for f in g.get("files") or []] + [g.get("autoName")]
        for nm in filter(None, names):
            cand = base.split(":", 1)[0] + ":" + name_key(clean_name(romgroups.strip_tags(str(nm))))
            if cand != base and cand in keys:
                out[base] = cand
                break
    return out


def cover_for(key):
    """A game's cover: its library game's (a save named by a title ID, a game code or a version), unless only the save
    has a picture someone chose and locked."""
    a = cover_alias(key)
    if a and COVERS.has(a) and not (COVERS.locked(covers.base_key(key)) and not COVERS.locked(a)):
        return COVERS.info(a)
    return COVERS.info(key)


_LOGIN_ART = {"at": 0.0, "tiles": []}


def login_art():
    """The sign-in page's background tiles (Covers.mosaic over the library's games), worked out once every 10 minutes:
    the page asks for 25 things at once, before anyone has signed in."""
    if time.time() - _LOGIN_ART["at"] > 600 or not _LOGIN_ART["tiles"]:   # none yet (the library still loading): ask again
        with LIB_LOCK:
            keys = cover_keys(LIB["items"])
        _LOGIN_ART.update(at=time.time(), tiles=COVERS.mosaic(keys))
    return _LOGIN_ART["tiles"]


def cover_source(base, online):
    """A picture to make a game's cover from: its box art (the cached copy, or looked up when online is allowed), else
    the SteamGridDB cover found for its cartridge. None if there's none (the page shows the game's cartridge)."""
    with LIB_LOCK:
        items = [it for it in LIB["items"] if it.get("key") == base and (it.get("part") or "game") == "game"]
    for it in items:
        f = boxart_cached(it) or (boxart_for(it) if online else None)
        if f and art_ok(f):
            return f
    rec = ART.get(base)
    if rec and rec.get("status") == "ok" and rec.get("kind") == "cover":
        f = os.path.join(ART_DIR, rec["file"])
        if os.path.isfile(f):
            return f
    return None


def keep_cover_copy(name, data):
    """An uploaded cover is kept on the hub too (Retro Cloud covers, beside the ROM library), so it survives the mini
    PC being rebuilt."""
    root = lib_cfg().get("root")
    if not root:
        return
    d = os.path.join(os.path.dirname(os.path.normpath(root)), "Retro Cloud covers")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, name + ".tmp"), "wb") as f:
        f.write(data)
    os.replace(os.path.join(d, name + ".tmp"), os.path.join(d, name))


def cover_keys(items):
    return [it["key"] for it in items if it.get("key") and (it.get("part") or "game") == "game"]


def cover_nights():
    """Games still without a cover are looked up online (300 at most each time, one at a time): 5 minutes after the
    dashboard starts, then once a night at 3 am. Library games, and saves of games that aren't in the library."""
    first = True
    while True:
        now = datetime.now()
        at = now.replace(hour=3, minute=0, second=0, microsecond=0)
        if at <= now:
            at += timedelta(days=1)
        time.sleep(300 if first else max(60, (at - now).total_seconds()))
        first = False
        with LIB_LOCK:
            keys = cover_keys(LIB["items"])
        with STATE.lock:
            keys += [g["key"] for g in STATE.snapshot.get("games", []) if not cover_alias(g["key"])]
        todo = [k for k in dict.fromkeys(covers.base_key(k) for k in keys) if not COVERS.has(k) and not COVERS.locked(k)]
        COVERS.want(todo[:300], online=True)
        problems.log.info("covers: looking online for %d games without one (%d still to do after this)", min(300, len(todo)), max(0, len(todo) - 300))


SGDB_CDN = ("cdn2.steamgriddb.com", "cdn.steamgriddb.com")   # where SteamGridDB's pictures live: the only place a picked cover comes from


def cover_search(q):
    """GET /api/covers/search?q=: box art to pick from on a game's Settings tab: SteamGridDB's portrait covers for up to 5
    games matching what was typed (6 each). The page shows their thumbnails; picking one is cover_pick."""
    q = re.sub(r"\s+", " ", q or "").strip()[:100]
    if not q:
        raise ValueError("Type a game's name to search for")
    if not sgdb_key():
        raise ValueError("Box art search isn't set up: the hub has no SteamGridDB key")
    try:
        games = sgdb("/search/autocomplete/" + urllib.parse.quote(q))[:5]
    except OSError as e:
        raise ValueError(f"SteamGridDB didn't answer just now ({e})")
    out = []
    for gm in games:
        try:
            grids = sgdb(f"/grids/game/{gm['id']}?dimensions=600x900,342x482,660x930&types=static&nsfw=false&humor=false")
        except OSError:
            continue
        for gr in grids[:6]:
            url, thumb = gr.get("url") or "", gr.get("thumb") or gr.get("url") or ""
            ok = lambda u: urllib.parse.urlparse(u).scheme == "https" and urllib.parse.urlparse(u).hostname in SGDB_CDN
            if ok(url) and ok(thumb) and os.path.splitext(urllib.parse.urlparse(url).path)[1].lower() in (".png", ".jpg", ".jpeg", ".webp"):
                out.append({"game": gm.get("name"), "year": (datetime.fromtimestamp(gm["release_date"]).year if gm.get("release_date") else None),
                            "url": url, "thumb": thumb})
    return {"results": out}


def picked_cover(url):
    """A picture picked from the box art search, fetched from SteamGridDB itself (never any other address)."""
    u = urllib.parse.urlparse(url or "")
    if u.scheme != "https" or u.hostname not in SGDB_CDN:
        raise ValueError("Pick a picture from the box art search")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r:
        data = r.read(covers.MAX_UPLOAD + 1)
    if len(data) > covers.MAX_UPLOAD:
        raise ValueError("That picture is too big")
    return data


def known_game(key):
    """Whether a key is a game this hub knows: one of the saves, or a game in the ROM library."""
    b = covers.base_key(key)
    with STATE.lock:
        if any(covers.base_key(g["key"]) == b for g in STATE.snapshot.get("games", [])):
            return True
    with LIB_LOCK:
        return any(it.get("key") == b for it in LIB["items"])


def game_cover(body):
    """POST /api/games/cover {key, data} (a picture, base64), {key, url} (one picked from the box art search) or
    {key, remove: true}: your own picture for a game, shown
    on its ROM and its save everywhere. Uploading locks the game's art (the lookup never replaces it); removing it
    unlocks it and the lookup tries again straight away."""
    key = body.get("key")
    if not isinstance(key, str) or not key or not known_game(key):
        raise ValueError("That game isn't here")
    key = cover_alias(key) or key
    if body.get("remove"):
        COVERS.remove(key)
        problems.log.info("cover for %s removed by %s: unlocked, looking again", covers.base_key(key), (getattr(REQ, "user", None) or {}).get("id"))
        return {"ok": True, "cover": None, "unlocked": True}
    if body.get("url"):   # picked from the box art search
        try:
            data = picked_cover(body["url"])
        except OSError as e:
            raise ValueError(f"Couldn't get that picture from SteamGridDB just now ({e})")
    else:
        try:
            data = base64.b64decode(body.get("data") or "", validate=True)
        except (ValueError, TypeError):
            raise ValueError("That picture didn't arrive whole: try again")
    info = COVERS.upload(key, data)
    problems.log.info("cover for %s uploaded by %s (locked)", covers.base_key(key), (getattr(REQ, "user", None) or {}).get("id"))
    return {"ok": True, "cover": info}


# ---------------------------------------------------------------- snapshot

def flatten(tree, prefix=""):
    out = []
    for e in tree or []:
        path = prefix + e["name"]
        if e.get("type", "").endswith("DIRECTORY"):
            out += flatten(e.get("children"), path + "/")
        else:
            out.append({"rel": path, "mod": e.get("modTime"), "size": e.get("size", 0)})
    return out


HASH_CACHE = {}


def data_hash(path, fmt):
    try:
        st = os.stat(path)
    except OSError:
        return None
    ck = (path, st.st_mtime_ns, st.st_size)
    if ck not in HASH_CACHE:
        with open(path, "rb") as f:
            b = f.read()
        if fmt == "dsv" and len(b) >= 122 and b.endswith(DSV_COOKIE):
            b = b[:-122]
        HASH_CACHE[ck] = hashlib.md5(b).hexdigest()
    return HASH_CACHE[ck]


def gb_poke_scratch(ram):
    """Pokemon Red/Blue/Yellow and Gold/Silver/Crystal rewrite the start of their battery RAM (sprite buffers, scratch
    space: not save data) just by being opened: how much of it to leave out of a comparison, for a save that passes
    the game's own checksum (BridgeCore's Get-PokeScratch, the same rule)."""
    if len(ram) < 0x8000:
        return 0
    if (~sum(ram[0x2598:0x3523])) & 0xFF == ram[0x3523]:
        return 0x598
    for end, at in ((0x2D68, 0x2D69), (0x2B82, 0x2D0D)):
        if sum(ram[0x2009:end + 1]) & 0xFFFF == ram[at] + 256 * ram[at + 1]:
            return 0x600
    return 0


def gb_twin_hash(path):
    """A Game Boy save compared as the GBC/GB bridges compare it: the battery RAM alone (VBA-M and mGBA keep a 44 or
    48 byte clock after it on the .sav, the .srm has just the RAM), and a Pokemon save without its scratch area. The
    twins counted as "syncing" forever when only the clock told them apart."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    ck = (path, st.st_mtime_ns, st.st_size, "gb")
    if ck not in HASH_CACHE:
        b = read_bytes(path) or b""
        t = len(b) % 512
        if t in (44, 48) and len(b) > t:
            b = b[:-t]
        n = gb_poke_scratch(b)
        HASH_CACHE[ck] = hashlib.md5(bytes(n) + b[n:] if n else b).hexdigest()
    return HASH_CACHE[ck]


SEEN_FILE = os.path.join(DATA, "seen.json")
SEEN = load_json(SEEN_FILE, {})
CARRIES_FILE = os.path.join(DATA, "carries.json")
CARRIES = load_json(CARRIES_FILE, {})   # "folder|file" -> devices seen holding it while online
NOT_SHARING = set()   # (folder, device): listed on the hub but never accepted on the device


PS2_CACHE = {}
PS2_TITLES = load_json(os.path.join(HERE, "ps2-titles.json"), {})   # serial -> title, built from PCSX2's GameIndex


def ps2_serial(folder):
    """Save folders start with a region letter, a type letter and the game's serial: BASLUS-21143... -> SLUS-21143."""
    m = re.match(r"^B[A-Z]([A-Z]{4})-?(\d{5})", folder)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def ps2_card_saves(path):
    """List the game saves on a PCSX2 memory card (.ps2), read-only.

    The card is the PS2's own FAT-like filesystem: 512-byte pages (528 with ECC spare bytes),
    1 KB clusters, a superblock pointing at the root directory and an indirect FAT. Each game save is a
    folder in the root whose icon.sys holds the title shown in the PS2 browser.
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    ck = (st.st_mtime_ns, st.st_size)
    if path in PS2_CACHE and PS2_CACHE[path][0] == ck:
        return PS2_CACHE[path][1]
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(b"Sony PS2 Memory Card Format"):
        return None
    page_len, ppc = struct.unpack_from("<HH", data, 0x28)
    total_pages = struct.unpack_from("<I", data, 0x30)[0] * ppc
    raw_page = page_len + 16 if len(data) == total_pages * (page_len + 16) else page_len   # 16 ECC bytes per page
    alloc_offset, _alloc_end, root_cluster = struct.unpack_from("<III", data, 0x34)
    ifc_list = struct.unpack_from("<32I", data, 0x50)
    csize = page_len * ppc

    def cluster(abs_c):
        return b"".join(data[(abs_c * ppc + p) * raw_page:(abs_c * ppc + p) * raw_page + page_len] for p in range(ppc))

    per = csize // 4
    fat_cache = {}

    def fat_next(rel):
        fc = rel // per
        if fc not in fat_cache:
            indirect = cluster(ifc_list[fc // per])
            fat_abs = struct.unpack_from("<I", indirect, (fc % per) * 4)[0]
            fat_cache[fc] = cluster(fat_abs)
        e = struct.unpack_from("<I", fat_cache[fc], (rel % per) * 4)[0]
        if not e & 0x80000000 or (e & 0x7FFFFFFF) == 0x7FFFFFFF:
            return None
        return e & 0x7FFFFFFF

    def read_chain(rel, max_bytes):
        out, seen = b"", set()
        while rel is not None and rel not in seen and len(out) < max_bytes:
            seen.add(rel)
            out += cluster(rel + alloc_offset)
            rel = fat_next(rel)
        return out[:max_bytes]

    def entries(rel, count=None):
        # A folder's entry count is in its record in the parent; only the root's own "." entry carries it.
        if count is None:
            count = struct.unpack_from("<I", cluster(rel + alloc_offset), 4)[0]
        raw = read_chain(rel, count * 512)
        out = []
        for i in range(len(raw) // 512):
            e = raw[i * 512:(i + 1) * 512]
            mode, length = struct.unpack_from("<HxxI", e, 0)
            if not mode & 0x8000:
                continue
            name = e[0x40:0x60].split(b"\0")[0].decode("latin-1")
            sec, mi, hr, dd, mo, yr = struct.unpack_from("<BBBBBH", e, 0x19)
            out.append({"name": name, "dir": bool(mode & 0x20), "length": length,
                        "cluster": struct.unpack_from("<I", e, 0x10)[0],
                        "modified": f"{yr:04d}-{mo:02d}-{dd:02d}" if yr else None})   # PS2 clock date; time zone unknown
        return out

    import unicodedata
    saves = []
    try:
        for d in entries(root_cluster):
            if not d["dir"] or d["name"] in (".", ".."):
                continue
            files = [x for x in entries(d["cluster"], d["length"]) if x["name"] not in (".", "..")]
            title = d["name"]
            icon = next((x for x in files if x["name"].lower() == "icon.sys" and not x["dir"]), None)
            if icon:
                raw = read_chain(icon["cluster"], icon["length"])
                if raw[:4] == b"PS2D":
                    t = raw[0xC0:0xC0 + 68].split(b"\0\0")[0]
                    try:
                        t = unicodedata.normalize("NFKC", t.decode("shift_jis", "ignore")).strip()
                    except LookupError:
                        t = ""
                    if t:
                        brk = struct.unpack_from("<H", raw, 6)[0] // 2
                        title = (t[:brk] + " " + t[brk:]).strip() if 0 < brk < len(t) else t
                        title = re.sub(r"\s+", " ", title)
            serial = ps2_serial(d["name"])
            game = PS2_TITLES.get(serial) if serial else None
            saves.append({"folder": d["name"], "serial": serial, "title": game or title,
                          # the save's own name (e.g. "EP3 alex"), only when it says more than the game title
                          "label": title if game and title != d["name"] and name_key(title) not in name_key(game) else None,
                          "modified": d["modified"], "size": sum(x["length"] for x in files if not x["dir"])})
    except (struct.error, IndexError):
        pass
    saves.sort(key=lambda s: s["title"].lower())
    PS2_CACHE[path] = (ck, saves)
    return saves


def gen3_counter(path):
    """Pokemon GBA (gen 3) save counter: max of the per-sector counters, or None if it isn't such a save."""
    try:
        with open(path, "rb") as f:
            b = f.read(0x1C000)
    except OSError:
        return None
    found, best = 0, -1
    for o in range(0, len(b) - 0xFFF, 0x1000):
        if struct.unpack_from("<I", b, o + 0xFF8)[0] == 0x08012025:
            found += 1
            best = max(best, struct.unpack_from("<I", b, o + 0xFFC)[0])
    return best if found >= 14 else None


def progress_of(plat, fpath, f):
    if plat.get("progress") == "gen3":
        return gen3_counter(os.path.join(fpath, *f["rel"].split("/")))
    return None


# ---------------------------------------------------------------- what happened to each save

EVENTS_FILE = os.path.join(DATA, "save-events.jsonl")   # one line per event: {"at", "game", "kind", "text", "by"}
EVENTS_LOCK = threading.Lock()


def acting():
    """Who's doing this: the signed-in person whose request it is ({id, name}), None for a device, a bridge or the hub."""
    u = getattr(REQ, "user", None)
    return {"id": u.get("id"), "name": u.get("name") or u.get("id")} if u else None


def add_event(gkey, kind, text, by=None, **extra):
    """A line in a game's history: saved somewhere, a conflict held or settled, a broken copy kept back, a save
    restored, imported or sent with its game. `by` is the device; `who` the person, when someone did it on a page."""
    rec = dict(extra, at=now_iso(), game=gkey, kind=kind, text=text, by=by)
    if "who" not in rec and acting():
        rec["who"] = acting()
    with EVENTS_LOCK:
        with open(EVENTS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")


def game_events(gkey, limit=200):
    out = []
    try:
        with open(EVENTS_FILE, encoding="utf-8") as f:
            for line in f:
                if f'"{gkey}"' in line:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("game") == gkey:
                        out.append(e)
    except OSError:
        pass
    return out[-limit:][::-1]


def game_of_file(platform_id, rel):
    with STATE.lock:
        games = STATE.snapshot.get("games", [])
    return next((g["key"] for g in games if g["platform"] == platform_id and g.get("owner", admin_id()) == space()
                 and any(f["rel"] == rel for f in g["files"])), None)


def with_history(fn, describe):
    """An action that also writes a line in the game's history (the action's own result is unchanged)."""
    def run(body):
        before = None
        try:
            before = describe(body, None)   # anything that must be read before the action changes it
        except Exception:
            pass
        r = fn(body)
        try:
            out = describe(body, r if before is None else (r, before))
            if out:
                add_event(*out[:3], **(out[3] if len(out) > 3 else {}))
        except Exception:
            pass
        return r
    return run


def _chosen_label(body, r):
    if r is None:   # before: which version was picked
        g, _ = snapshot_game(body["game"])
        conf = next((c for c in g.get("conflict", []) if c["id"] == body["id"]), None)
        v = next((v for v in (conf or {}).get("versions", []) if v["vid"] == body["choose"]), {})
        return v.get("label") or "the chosen copy"
    _, label = r
    return (body["game"], "conflict", f"You settled the conflict: {label} is now the save everywhere.")


def _restore_line(body, r):
    if r is None:
        return None
    plat = next((p for p in plats() if (p.get("backups") or p.get("short")) == body["system"]), {})
    m = re.match(r"^.+?~(\d{8}-\d{6})", body["file"])
    when = datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").strftime("%d %b %H:%M") if m else "earlier"
    gkey = game_of_file(plat.get("id"), r.get("restoredTo"))
    return (gkey, "restore", f"You restored the backup from {when}; it went to every device.") if gkey else None


def _slot_line(verb):
    def line(body, r):
        if r is None:
            return None
        return (body["key"], "slot", f"You {verb} slot {body.get('slot') or (r or {}).get('slot') or ''}".strip() + ".")
    return line


def bridge_event(body):
    """A bridge reports what it did to a save (copied it between formats, sent it to the 3DS, ...): find the game
    the file belongs to and put the line in its history. A file the dashboard hasn't met yet is skipped."""
    fid = body.get("folder")
    plat = plat_by_folder(fid) or None
    if not plat or not body.get("text"):
        return None
    norm = lambda x: x.replace(chr(92), "/").rstrip("/").lower()
    rel, match = body.get("rel"), (body.get("match") or "").lower()
    if body.get("path") and not rel:
        try:
            root = norm(folder_path(fid))
        except (ValueError, OSError):
            return None
        full = norm(body["path"])
        if not full.startswith(root + "/"):
            return None
        rel = body["path"].replace(chr(92), "/")[len(root) + 1:]
    with STATE.lock:
        games = STATE.snapshot.get("games", [])
    g = next((g for g in games if g["platform"] == plat["id"] and g.get("owner", admin_id()) == folder_owner(fid) and any(
        (rel and f["rel"].lower() == rel.lower()) or (match and match in f["rel"].lower()) for f in g["files"])), None)
    if g:
        add_event(g["key"], body.get("kind") or "bridge", str(body["text"])[:300], body.get("by"))
    return g and g["key"]


def save_history(q):
    gkey = (q.get("game") or [""])[0]
    return {"game": gkey, "events": game_events(gkey)}


# ---------------------------------------------------------------- the bad-save guard

GUARD_FILE = os.path.join(DATA, "guard.json")          # {"incidents": [...]}: broken copies kept back
LASTGOOD_DIR = os.path.join(DATA, "lastgood")          # the last copy of each save that looked right
GUARD_COPIES = os.path.join(DATA, "guard")             # the broken copies themselves, to look at or use anyway
GUARD_SEEN = {}      # "<folder>|<rel>" -> (mtime_ns, size) already checked
GUARD_PENDING = {}   # "<folder>|<rel>" -> (mtime_ns, size) that looked broken once: acted on if it still does
GUARD_MULTI = ("title:3ds", "wii", "switch", "title:switch", "title:x360", "title:wiiu", "sfo")   # saves made of several files: only empty/blank count there
LASTGOOD_LIVE = set()   # last-good copies of saves that still exist (seen since this dashboard started)
# Consoles whose cloud folder no bridge looks after: there, an older copy of a save coming back (an emulator writing
# back what it had before, e.g. Cemu on Android re-copying its own save folder after any game) would be sent everywhere
# as the newest, so the guard keeps a short history of each save and treats a return to an earlier one like a broken
# copy: kept back, the newest goes back, and the dashboard says so. Bridged consoles reject these themselves.
STALE_GUARD = {"gc", "wii", "ps2", "psp", "wiiu", "x360", "nes", "snes", "sms", "gg", "smd"}
GUARD_HIST_FILE = os.path.join(DATA, "guard-history.json")   # "<folder>|<rel>" -> the save's last few md5s, oldest first
GUARD_HIST = None


def guard_history():
    global GUARD_HIST
    if GUARD_HIST is None:
        GUARD_HIST = load_json(GUARD_HIST_FILE, {})
    return GUARD_HIST


def guard_remember(key, data, last):
    """A save that went through: its md5 goes on the end of the save's history (the one it replaced first, if new)."""
    hist = guard_history().setdefault(key, [])
    if last is not None and (not hist or hist[-1] != hashlib.md5(last).hexdigest()):
        hist.append(hashlib.md5(last).hexdigest())
    hist.append(hashlib.md5(data).hexdigest())
    del hist[:-12]
    save_json(GUARD_HIST_FILE, GUARD_HIST)
STARTED = time.time()


def lastgood_path(key):
    return os.path.join(LASTGOOD_DIR, hashlib.md5(key.encode()).hexdigest() + ".bin")


def guard_check(plat, fid, fpath, f, gkey):
    """Before a save that just arrived on the hub is trusted (and sent on to every device), check it isn't broken:
    empty, blank, cut short, or failing the game's own checksum, compared with the last good copy. A broken one is
    put aside, the last good copy goes back in its place (so Syncthing sends the good one everywhere again), and the
    dashboard asks what to do."""
    kind = "multi" if any(r.get("resolver") in GUARD_MULTI for r in plat.get("files", [])) else plat.get("progress")
    key = f"{fid}|{f['rel']}"
    LASTGOOD_LIVE.add(os.path.basename(lastgood_path(key)))
    path = os.path.join(fpath, *f["rel"].split("/"))
    try:
        st = os.stat(path)
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    if GUARD_SEEN.get(key) == sig or time.time() - st.st_mtime < 15 or st.st_size > 16 * 2 ** 20:
        return None   # already checked, still being written, or too big to be a cartridge save
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    lg = lastgood_path(key)
    last = read_bytes(lg) if os.path.exists(lg) else None
    why = None
    if plat.get("id") in STALE_GUARD and last is not None and data != last \
            and hashlib.md5(data).hexdigest() in (guard_history().get(key) or [])[:-1]:
        why = "an older copy of this save came back (an emulator wrote back what it had before): the newest was kept"
    why = why or savecheck.problem(data, last, kind)
    if not why or last is None:
        GUARD_PENDING.pop(key, None)
        GUARD_SEEN[key] = sig
        if data != last:
            write_private(lg, data)
            if plat.get("id") in STALE_GUARD:
                guard_remember(key, data, last)
        return None
    if GUARD_PENDING.get(key) != sig:
        GUARD_PENDING[key] = sig   # looked broken once: look again on the next round before doing anything
        return None
    GUARD_PENDING.pop(key, None)
    iid = hashlib.md5(f"{key}|{sig}".encode()).hexdigest()[:12]
    with SAVE_LOCK:   # not while someone's upload or restore is putting a save there
        try:
            st = os.stat(path)
        except OSError:
            return None
        if (st.st_mtime_ns, st.st_size) != sig or read_bytes(lg) != last:
            return None   # it changed while it was being looked at (a new save, an upload): looked at afresh next round
        write_private(os.path.join(GUARD_COPIES, iid + ".bin"), data)
        write_save(path, last)   # the good save goes back, newest, so it replaces the broken one everywhere
        try:
            GUARD_SEEN[key] = (os.stat(path).st_mtime_ns, len(last))
        except OSError:
            pass
    threading.Thread(target=scan_retry, args=(fid,), daemon=True).start()
    inc = {"id": iid, "game": gkey, "platform": plat["id"], "folder": fid, "rel": f["rel"], "why": why, "by": f.get("by"),
           "at": now_iso(), "size": len(data), "goodSize": len(last), "state": "open"}
    g = load_json(GUARD_FILE, {"incidents": []})
    g["incidents"] = [i for i in g["incidents"] if i["id"] != iid] + [inc]
    save_json(GUARD_FILE, g)
    add_event(gkey, "guard", f"A broken copy arrived: {why}. It was kept back, and the last good save was put back on every device.",
              f.get("by"), rel=f["rel"], incident=iid)
    return inc


def prune_save_data():
    """Daily tidy-up of what the guard and the history keep on the hub: broken copies you settled more than 30 days
    ago, last-good copies of saves that no longer exist (unseen for 14 days), and history older than a year."""
    now = time.time()
    g = load_json(GUARD_FILE, {"incidents": []})
    keep = []
    for i in g["incidents"]:
        settled = i.get("settled")
        if i.get("state") != "open" and settled and now - datetime.fromisoformat(settled).timestamp() > 30 * 86400:
            try:
                os.remove(os.path.join(GUARD_COPIES, i["id"] + ".bin"))
            except OSError:
                pass
        else:
            keep.append(i)
    if len(keep) != len(g["incidents"]):
        save_json(GUARD_FILE, {"incidents": keep})
    if now - STARTED > 3600 and os.path.isdir(LASTGOOD_DIR):   # by then every existing save has been seen once
        for fn in os.listdir(LASTGOOD_DIR):
            fp = os.path.join(LASTGOOD_DIR, fn)
            if fn not in LASTGOOD_LIVE and now - os.path.getmtime(fp) > 14 * 86400:
                os.remove(fp)
    cutoff = datetime.fromtimestamp(now - 365 * 86400, timezone.utc).isoformat()
    if os.path.exists(EVENTS_FILE) and os.path.getsize(EVENTS_FILE) > 256 * 1024:
        with EVENTS_LOCK:
            with open(EVENTS_FILE, encoding="utf-8") as f:
                lines = f.readlines()
            kept = [ln for ln in lines if '"at": "' not in ln or ln.split('"at": "', 1)[1][:32] >= cutoff[:19]][-50000:]
            if len(kept) != len(lines):
                with open(EVENTS_FILE + ".tmp", "w", encoding="utf-8") as f:
                    f.writelines(kept)
                os.replace(EVENTS_FILE + ".tmp", EVENTS_FILE)


def guard_open():
    return [i for i in load_json(GUARD_FILE, {"incidents": []})["incidents"] if i.get("state") == "open"]


@one_at_a_time
def guard_resolve(body):
    """keep: the good save stays (the broken copy is kept for 30 days); use: put the broken copy back anyway."""
    g = load_json(GUARD_FILE, {"incidents": []})
    inc = next((i for i in g["incidents"] if i["id"] == body.get("id")), None)
    if not inc:
        raise ValueError("That warning is gone - refresh")
    pending = False
    if body.get("action") == "use":
        data = read_bytes(os.path.join(GUARD_COPIES, inc["id"] + ".bin"))
        if data is None:
            raise ValueError("The copy that looked broken can't be read right now - try again")
        path = safe_join(folder_path(inc["folder"]), inc["rel"])
        current = read_bytes(path)
        if current is not None:
            backup_bytes(inc["platform"].upper(), os.path.basename(path), current, "before-broken")
        plat = plat_by_folder(inc["folder"])
        if plat:   # the bridges let it win, instead of holding it again as "looks broken"
            mark_chosen(plat, path, data)
        write_save(path, data)
        trust_save(inc["folder"], path, data)   # you chose it: it's the copy later ones are compared with
        pending = scan_soon(inc["folder"])
        add_event(inc["game"], "guard", "You put the copy that looked broken back, on purpose.", rel=inc["rel"])
    else:
        add_event(inc["game"], "guard", "You kept the good save; the broken copy stays set aside.", rel=inc["rel"])
    inc.update(state="settled", settled=now_iso(), action=body.get("action") or "keep")
    save_json(GUARD_FILE, g)
    return {"ok": True, "syncPending": pending}


# ---------------------------------------------------------------- import and export

def save_download(q):
    """(file name, bytes) of a save the dashboard knows: the current file, a backup, a slot or a kept-back copy."""
    one = lambda k: (q.get(k) or [""])[0]
    if one("guard"):
        inc = next((i for i in load_json(GUARD_FILE, {"incidents": []})["incidents"] if i["id"] == one("guard")), None)
        if not inc:
            raise ValueError("unknown copy")
        stem, ext = os.path.splitext(os.path.basename(inc["rel"]))
        return f"{stem} (broken copy){ext}", read_bytes(os.path.join(GUARD_COPIES, inc["id"] + ".bin"))
    if one("backup"):
        system, fn = one("system"), one("backup")
        return fn, read_bytes(safe_join(backup_root(), f"{system}/{fn}"))
    path = safe_join(folder_path(one("folder")), one("rel"))
    if not os.path.isfile(path):
        raise ValueError("That save isn't there any more")
    return os.path.basename(path), read_bytes(path)


@one_at_a_time
def save_import(body):
    """A save from this browser (an old file, a friend's, a cartridge reader's) put in place as the newest copy:
    into an existing game's save, or as a new save in a platform's folder. It then syncs like any other."""
    plat = next((pl for pl in plats() if pl["id"] == body.get("platform")), None)
    if not plat:
        raise ValueError("Pick which platform the save is for")
    data = base64.b64decode(body.get("data") or "")
    if not data or len(data) > 32 * 2 ** 20:
        raise ValueError("That doesn't look like a save file (empty, or bigger than 32 MB)")
    fid = plat["folder"]
    root = folder_path(fid)
    rel = (body.get("rel") or "").strip().replace("\\", "/")
    if not rel:
        rel = re.sub(r'[<>:"/\\|?*]', "", os.path.basename(body.get("filename") or "")).strip()
        if not rel:
            raise ValueError("The save needs a file name")
    path = safe_join(root, rel)
    current = read_bytes(path) if os.path.isfile(path) else None
    why = savecheck.problem(data, current, plat.get("progress")) if current else savecheck.problem(data)
    if why and not body.get("force"):
        raise ValueError(f"This file looks broken: {why}. Upload it again with 'use it anyway' ticked if you're sure.")
    if current is not None:
        backup_bytes(plat.get("backups") or plat.get("short") or plat["id"].upper(), os.path.basename(path), current, "before-import")
    mark_chosen(plat, path, data)   # an older save uploaded on purpose wins over its twin instead of being reverted as stale
    write_save(path, data)
    trust_save(fid, path, data)
    pending = scan_soon(fid)
    gkey = body.get("game") or (f"{plat['id']}:{name_key(clean_name(os.path.splitext(os.path.basename(rel))[0]))}"
                                + ("" if space() == admin_id() else f"@{space()}"))
    add_event(gkey, "import", f"Imported {body.get('filename') or os.path.basename(rel)} from a browser"
              + (" (it replaced the save that was here, which was backed up first)" if current is not None else ""), rel=rel)
    if current is not None:
        active_replaced(plat, rel)
    return {"ok": True, "rel": rel, "replaced": current is not None, "syncPending": pending}


VERSION_RE = re.compile(r"^(?P<name>.+?)~(?P<ts>\d{8}-\d{6})(?P<tag>~[a-z0-9-]+)?(?P<ext>\.[^.]+)$")


def _version_game(gkey):
    with STATE.lock:
        g = next((x for x in STATE.snapshot.get("games", []) if x["key"] == gkey), None)
    plat = g and next((pl for pl in plats() if pl["id"] == g["platform"]), None)
    if not g or not plat or not plat.get("folder"):
        raise ValueError("That game isn't here")
    return g, plat


def save_versions(gkey):
    """GET /api/save/versions?game=: every copy of a game's save still on the hub, newest first, one per distinct save:
    the save itself, the dashboard's backups, and the older copies Syncthing keeps in the folder's hidden .stversions
    (which no page showed before). Read-only; restoring one is restore_version, or a backup's own restore."""
    g, plat = _version_game(gkey)
    fpath = folder_path(plat["folder"])
    system = plat.get("backups") or plat.get("short") or plat["id"].upper()
    rels = [f["rel"] for f in g.get("files") or []]
    stems = {CONFLICT_RE.sub("", os.path.splitext(os.path.basename(r))[0]) for r in rels}
    stems |= {re.sub(r"_\d+$", "", x) for x in stems}
    exts = {os.path.splitext(r)[1].lower() for r in rels}
    found = []

    def add(src, when, path, **extra):
        try:
            st = os.stat(path)
            if st.st_size > 16 * 2 ** 20:
                return
            with open(path, "rb") as f:
                h = hashlib.md5(f.read()).hexdigest()
        except OSError:
            return
        found.append(dict(src=src, when=when, size=st.st_size, md5=h, _path=path, **extra))

    for r in rels:
        p = os.path.join(fpath, *r.split("/"))
        if os.path.isfile(p):
            add("live", datetime.fromtimestamp(os.path.getmtime(p)).isoformat(timespec="seconds"), p, rel=r)
    bdir = os.path.join(backup_root() or "", system)
    for fn in (os.listdir(bdir) if backup_root() and os.path.isdir(bdir) else []):
        m = VERSION_RE.match(fn)
        if m and m.group("name") in stems and m.group("ext").lower() in exts and m.group("ext").lower() != ".zip":
            add("backup", datetime.strptime(m.group("ts"), "%Y%m%d-%H%M%S").isoformat(), os.path.join(bdir, fn),
                id=fn, system=system, tag=(m.group("tag") or "").lstrip("~"))
    for r in rels:
        sub = os.path.dirname(r)
        vdir = os.path.join(fpath, ".stversions", *([sub] if sub else []))
        stem, ext = os.path.splitext(os.path.basename(r))
        for fn in (os.listdir(vdir) if os.path.isdir(vdir) else []):
            m = VERSION_RE.match(fn)
            if m and m.group("name") == stem and m.group("ext").lower() == ext.lower():
                add("syncthing", datetime.strptime(m.group("ts"), "%Y%m%d-%H%M%S").isoformat(), os.path.join(vdir, fn),
                    id=(sub + "/" if sub else "") + fn, rel=r)
    live = [v for v in found if v["src"] == "live"]
    rest = sorted([v for v in found if v["src"] != "live"], key=lambda v: v["when"], reverse=True)
    seen, out = {v["md5"] for v in live}, list(live)
    for v in rest:   # one entry per distinct save: the newest copy of each
        if v["md5"] in seen:
            continue
        seen.add(v["md5"])
        out.append(v)
    out = [{k: v for k, v in x.items() if k != "_path"} for x in out]   # (where each copy lives stays on the hub)
    return {"versions": out[:60], "more": max(0, len(out) - 60), "folderSave": folder_save(plat, rels)}


def folder_save(plat, rels):
    """A save that's a folder of files belonging together (Switch, Wii, 3DS, 360...): the same rule delete_game uses.
    One of its files is never put back on its own (it wouldn't match the others)."""
    return not plat.get("restore") and (len(rels) > 2 or any("/" in r for r in rels))


def restore_version(body):
    """POST /api/save/restore-version {game, id}: put one of Syncthing's older copies back as the save. The save that's
    there now is backed up first, so it shows in the list too (a restore never loses the save you had)."""
    gkey, vid = body.get("game"), str(body.get("id") or "")
    g, plat = _version_game(gkey)
    fpath = folder_path(plat["folder"])
    system = plat.get("backups") or plat.get("short") or plat["id"].upper()
    sub, fn = (vid.rsplit("/", 1) if "/" in vid else ("", vid))
    m = VERSION_RE.match(fn)
    rels = [f["rel"] for f in g.get("files") or []]
    if folder_save(plat, rels):
        raise ValueError("This save is a folder of files that go together: one older file can't be put back on its own")
    target_rel = ((sub + "/") if sub else "") + (m.group("name") + m.group("ext") if m else "")
    if not m or target_rel not in rels:
        raise ValueError("That copy isn't one of this game's saves")
    src = safe_join(os.path.join(fpath, ".stversions"), vid)
    data = read_bytes(src)
    if data is None:
        raise ValueError("That copy can't be read right now (storage busy?) - try again")
    target = safe_join(fpath, target_rel)
    current = read_bytes(target) if os.path.isfile(target) else None
    why = savecheck.problem(data, current, plat.get("progress")) if current else savecheck.problem(data)
    if why and not body.get("force"):
        raise ValueError(f"This copy looks broken: {why}. Restore it anyway only if you're sure.")
    if current is not None:
        backup_bytes(system, os.path.basename(target), current, "before-restore")
    mark_chosen(plat, target, data)
    write_save(target, data)
    trust_save(plat["folder"], target, data)
    pending = scan_soon(plat["folder"])
    when = datetime.strptime(m.group("ts"), "%Y%m%d-%H%M%S")
    add_event(gkey, "restore", f"Restored Syncthing's copy from {when:%d %b %Y %H:%M}" + (" (the save that was here was backed up first)" if current is not None else ""), rel=target_rel)
    if current is not None:
        active_replaced(plat, target_rel)
    return {"ok": True, "rel": target_rel, "syncPending": pending}


def same_moment(a, b, slack=5):
    """Two file times within a few seconds of each other (one write of a save and its twins)."""
    try:
        return abs(datetime.fromisoformat(a).timestamp() - datetime.fromisoformat(b).timestamp()) <= slack
    except (TypeError, ValueError):
        return False


def saved_when(gkey, plat, fpath, files, latest, my_id, name=""):
    """When the save's CONTENTS last changed, and on which device.

    Emulators rewrite the save file when a game closes (new timestamp, same data), so the file timestamp
    alone would say "saved just now" after simply opening a game. Each game's content signature is
    remembered; the time only moves when the data actually changes.
    """
    counters = [c for c in (progress_of(plat, fpath, f) for f in files) if c is not None] if plat.get("progress") else []
    save_no = max(counters) if counters else None
    if save_no is not None:
        parts = [f"save#{save_no}"]   # only a real in-game save moves the counter
    elif plat.get("twins"):
        parts = [data_hash(os.path.join(fpath, *latest["rel"].split("/")), latest["format"])]
    else:
        parts = [f'{f["rel"]}:{data_hash(os.path.join(fpath, *f["rel"].split("/")), f["format"])}' for f in sorted(files, key=lambda f: f["rel"])]
    sig = hashlib.md5("|".join(str(p) for p in parts).encode()).hexdigest()
    rec = SEEN.get(gkey)
    if not rec or rec.get("sig") != sig:
        # The writer of the newest file that isn't the hub (bridges write twins as the hub).
        by = latest["by"] if latest["by"] != my_id else next((f["by"] for f in sorted(files, key=lambda f: f["modified"] or "", reverse=True) if f["by"] and f["by"] != my_id), latest["by"])
        if rec and by != BROWSER_BY:   # not the very first look, nor a browser save (logged already)
            add_event(gkey, "saved", f"Saved{f' (save #{save_no})' if save_no is not None else ''}", by, saveNo=save_no, file=latest["rel"])
        at = latest["modified"]
        # Syncthing's time for the file can be from before this change (it hadn't rescanned yet, as when the browser
        # player wrote it): the file's own time on disk is when the new data arrived.
        try:
            disk = os.path.getmtime(os.path.join(fpath, *latest["rel"].split("/")))
            if disk > _iso_ts(at) + 2:
                at = datetime.fromtimestamp(disk, timezone.utc).astimezone().isoformat()
        except OSError:
            pass
        rec = {"sig": sig, "at": at, "by": by, "firstSeen": now_iso() if rec else None}
        SEEN[gkey] = rec
        STATE.seen_dirty = True
    elif latest["by"] and latest["by"] != rec.get("by") and (rec.get("by") == my_id and latest["by"] != my_id or latest.get("fromOrigin")):
        rec["by"] = latest["by"]   # learned since (a bridge recorded where the save came from), or credited to a device
        STATE.seen_dirty = True    # that only stored the same copy again
    return {"modified": rec["at"], "by": rec["by"], "rel": latest["rel"], "fileTouched": latest["modified"], "touchedBy": latest.get("by"),
            "saveNo": save_no}


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.snapshot = {"generated": None, "error": "starting up", "games": [], "platforms": [], "devices": []}
        self.snapshot_started = 0.0   # when the snapshot showing now began to be built (see publish_snapshot)
        self.heartbeats = load_json(os.path.join(DATA, "heartbeats.json"), {})   # survive dashboard restarts
        self.wake = threading.Event()
        self.seen_dirty = False
        self.carries_dirty = False
        self.browser_dirty = False


STATE = State()


TASK_STATES = {}   # task name -> (when looked, state)
TASK_STATE_AGE = 60


def task_state(name):
    """A scheduled task's state ("Ready", "Running"...). Each look starts schtasks, which made every page refresh wait
    half a second (one per save bridge): a look under a minute old is used as it is, an older one is used while a new
    look is taken in the background. Only the very first look is waited for."""
    if os.name != "nt" or not name:
        return None
    hit = TASK_STATES.get(name)
    if hit and time.time() - hit[0] < TASK_STATE_AGE:
        return hit[1]
    if hit:
        TASK_STATES[name] = (time.time(), hit[1])   # one background look at a time
        threading.Thread(target=lambda: TASK_STATES.__setitem__(name, (time.time(), task_state_now(name))), daemon=True).start()
        return hit[1]
    TASK_STATES[name] = (time.time(), task_state_now(name))
    return TASK_STATES[name][1]


def task_state_now(name):
    try:
        out = subprocess.run(["schtasks", "/query", "/tn", name, "/fo", "csv", "/nh"], capture_output=True,
                             text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        cols = [c.strip('"') for c in out.strip().splitlines()[-1].split('","')]
        return cols[-1].strip('"') if cols else None
    except (OSError, subprocess.SubprocessError, IndexError):
        return None


def build_snapshot():
    try:
        return _build_snapshot()
    finally:
        REQ.space = None   # never leave the refresher thread in someone's area


def _build_snapshot():
    cfg = ST.get("/rest/config")
    my_id = ST.get("/rest/system/status")["myID"]
    conns = ST.get("/rest/system/connections").get("connections", {})
    connected = {d for d, c in conns.items() if c.get("connected")}
    dstats = ST.get("/rest/stats/device") or {}
    folders = {f["id"]: f for f in cfg["folders"]}
    short = {d["deviceID"][:7]: d["deviceID"] for d in cfg["devices"]}

    def members(f):
        """Devices that actually share folder f. The hub can list a device that never accepted the folder;
        Syncthing reports that as remoteState "notSharing" (and "unknown" while the device is offline)."""
        out = []
        for x in f["devices"]:
            did = x["deviceID"]
            if did != my_id:
                try:
                    state = ST.get("/rest/db/completion", folder=f["id"], device=did).get("remoteState")
                except Exception:
                    state = "unknown"
                if state == "notSharing":
                    NOT_SHARING.add((f["id"], did))
                elif state == "valid":
                    NOT_SHARING.discard((f["id"], did))
                if (f["id"], did) in NOT_SHARING:
                    continue
            out.append(did)
        return out
    shared_by = {f["id"]: members(f) for f in cfg["folders"]}

    # Platforms a bridge copies to a device over ADB instead of Syncthing (the phone's GameCube saves):
    # the bridge's state file lists what the phone holds after each pass.
    adb = {}
    for plat in CFG.platforms():
        a = plat.get("adbDevice")
        if a and plat.get("folder") in shared_by:
            st = load_json(os.path.normpath(os.path.join(HERE, a["state"])), {})
            ph = st.get("phone") or {}
            adb[plat["folder"]] = {"device": a["device"], "files": ph.get("files") or {}, "seen": ph.get("seen") or 0,
                                   "online": time.time() - (ph.get("seen") or 0) < a.get("onlineSeconds", 300)}
            if a["device"] not in shared_by[plat["folder"]]:
                shared_by[plat["folder"]].append(a["device"])

    # Devices that aren't Syncthing peers at all (the 3DS, reached over ftpd): their bridge writes what they hold to
    # its state file as {"device": {"seen", "online", "files": {"<folder>|<rel>": "current"|"behind"}}}.
    extra = {}
    for x in CFG.extra_devices():
        dv = load_json(os.path.normpath(os.path.join(HERE, x["state"])), {}).get(x.get("stateKey", "device")) or {}
        seen = dv.get("seen") or 0
        # keys "<folder>|<path>" as the bridge named the save; the hub doesn't mind case and nor should this lookup
        # (the 3DS bridge wrote "Digimon World Championship.sav" into the hub's "....SAV" and the dashboard said "not on this device")
        extra[x["id"]] = {"meta": x, "files": {k.lower(): v for k, v in (dv.get("files") or {}).items()}, "seen": seen,
                          "media": {k.lower(): v for k, v in (dv.get("media") or {}).items()},   # saves on a game card in its slot
                          "dataBackups": dv.get("dataBackups") or {},   # games whose saves are files on its SD card (below)
                          "online": bool(dv.get("online")) and time.time() - seen < x.get("onlineSeconds", 90)}
    for plat, _ in all_plats():
        for xid in plat.get("extraDevices", []):
            off = set(CFG.device_meta(xid).get("off", []))
            if xid in extra and plat.get("folder") in shared_by and xid not in shared_by[plat["folder"]] and plat["folder"] not in off:
                shared_by[plat["folder"]].append(xid)

    devices = []
    for d in cfg["devices"]:
        did = d["deviceID"]
        meta = CFG.device_meta(did)
        is_hub = did == my_id
        c = conns.get(did, {})
        devices.append({
            "id": did, "short": did[:7], "name": meta.get("label") or d["name"],
            "type": meta.get("type") or ("hub" if is_hub else "other"),
            "hub": is_hub, "online": True if is_hub else bool(c.get("connected")), "owner": device_owner(did),
            "address": c.get("address") if c.get("connected") else None,
            "lastSeen": None if is_hub else (dstats.get(did) or {}).get("lastSeen"),
            "folders": [fid for fid, ds in shared_by.items() if did in ds],
            # shared from the hub but never accepted in the device's own Syncthing (it reports "notSharing"): the tick
            # is on, the device's half isn't, and the page says so instead of the tick silently not staying
            "awaiting": [f["id"] for f in cfg["folders"] if (f["id"], did) in NOT_SHARING],
            "bridged": [fid for fid, a in adb.items() if a["device"] == did],
            "romsFolder": next((v["folder"] for v in (CFG.local.get("libDevices") or {}).values() if v.get("syncthing") == did and v.get("folder")), None),
        })
    for xid, x in extra.items():
        m = x["meta"]
        devices.append({
            "id": xid, "short": xid[:7], "name": CFG.device_meta(xid).get("label") or m.get("label", xid), "type": m.get("type", "other"),
            "hub": False, "online": x["online"], "address": m.get("address") if x["online"] else None,
            "lastSeen": datetime.fromtimestamp(x["seen"], timezone.utc).isoformat() if x["seen"] else None,
            "folders": [fid for fid, ds in shared_by.items() if xid in ds], "extra": True, "owner": device_owner(xid),
            "canSync": [p["folder"] for p, _ in all_plats() if xid in p.get("extraDevices", [])],
        })
    order = {"hub": 9}
    devices.sort(key=lambda x: (order.get(x["type"], 1), x["name"].lower()))

    games, platforms, conflicts = [], [], []
    roms_on = rom_presence()
    origins = {}
    for x in CFG.extra_devices():
        origins.update({k.lower(): v for k, v in (load_json(os.path.normpath(os.path.join(HERE, x["state"])), {}).get("origins") or {}).items()})
    adm = admin_id()
    rescan = set()   # folders whose listing still names conflict copies already gone from the hub
    for plat, owner in all_plats():
        folder = folders.get(plat.get("folder"))
        if not folder:
            continue
        REQ.space = owner   # backups and last-good copies of this folder's saves go to its owner's area
        fpath = folder["path"]
        fid = folder["id"]
        shared = shared_by[fid]
        try:
            files = flatten(ST.get("/rest/db/browse", folder=fid))
            note_games_in_saves(fid, owner, files, shared)
        except Exception:
            files = []
        excl = [re.compile(x, re.I) for x in plat.get("exclude", [])] + [re.compile(r"(^|/)\.st(folder|ignore|versions)(/|$)|\.bridge-tmp$|~syncthing~", re.I)]
        rules = [(r, re.compile(r["re"], re.I)) for r in plat.get("files", [])]
        needs = {}
        for did in shared:
            try:
                if did == my_id:
                    resp = ST.get("/rest/db/need", folder=fid, perpage=100000)
                    names = [x["name"] for k in ("progress", "queued", "rest") for x in resp.get(k, [])]
                else:
                    resp = ST.get("/rest/db/remoteneed", folder=fid, device=did, perpage=100000)
                    names = [x["name"] for x in resp.get("files", [])]
                needs[did] = set(names)
            except Exception:
                needs[did] = set()

        pgames = {}
        for fi in files:
            rel = fi["rel"]
            if any(x.search(rel) for x in excl):
                continue
            cm = CONFLICT_RE.search(rel)
            base_rel = CONFLICT_RE.sub("", rel) if cm else rel
            for rule, rx in rules:
                m = rx.search(base_rel)
                if m:
                    break
            else:
                continue
            gk, display = resolve_game(plat, rule, m, base_rel, fpath)
            gkey = f"{plat['id']}:{gk}" + ("" if owner == adm else f"@{owner}")
            g = pgames.setdefault(gkey, {"key": gkey, "platform": plat["id"], "name": CFG.game_name(gkey) or display,
                                         "autoName": display, "role": save_role(plat, gk, gkey), "files": [], "conflicts": [],
                                         "owner": owner})
            # The listing is Syncthing's, and the hub only looks at the hub hourly: a conflict copy already moved away
            # (an old save put in the backups, just below, or one chosen between) stays listed until then, and was
            # shown as a conflict that couldn't be chosen. Gone is gone; Syncthing is asked to look now.
            if cm and os.path.isdir(fpath) and not os.path.exists(os.path.join(fpath, *rel.split("/"))):
                rescan.add(fid)
                continue
            if cm and stale_conflict(plat, fpath, rel, base_rel, owner):
                rescan.add(fid)
                continue   # an older save that was already replaced (and backed up): moved to the backups, not a choice
            if cm:
                g["conflicts"].append({"folder": fid, "rel": rel, "original": base_rel, "modified": fi["mod"],
                                       "size": fi["size"], "by": "DS cartridge" if cm.group(3).upper() == "CARTSAV" else "the phone (Dolphin)" if cm.group(3).upper() == "DOLPHIN"
                                             else short.get(cm.group(3).upper(), cm.group(3))})
                continue
            try:
                info = ST.get("/rest/db/file", folder=fid, file=rel)
            except Exception:
                info = {}
            glob = info.get("global") or {}
            avail = {a["id"] for a in info.get("availability") or [] if not a.get("fromTemporary")}   # not half-downloaded
            have = []
            ckey = f"{fid}|{rel}"
            via_adb = adb.get(fid)
            for did in shared:
                online = did in connected
                if via_adb and did == via_adb["device"]:
                    online = via_adb["online"]
                    status = via_adb["files"].get(rel, "none")
                    # as for the devices below: what the bridge saw on its last pass; a save that changed after the
                    # phone was last seen (edited on the dashboard, played elsewhere) it can't have until it's back
                    if status == "current" and not online and _iso_ts(glob.get("modified") or fi["mod"]) > via_adb["seen"] + 30:
                        status = "behind"
                    have.append({"device": did, "status": status, "offline": not online})
                    continue
                if did in extra:
                    online = extra[did]["online"]
                    status = extra[did]["files"].get(f"{fid}|{rel}".lower(), "none")
                    # what its bridge said at the last check-in; a save that changed since, while it's off, it can't
                    # have yet (its bridge only works that out every 10 minutes while the device is away)
                    if status == "current" and not online and _iso_ts(glob.get("modified") or fi["mod"]) > extra[did]["seen"] + 30:
                        status = "behind"
                    rec = {"device": did, "status": status, "offline": not online}
                    where = extra[did]["media"].get(f"{fid}|{rel}".lower())
                    if where and status != "none":
                        rec["media"] = where   # "card": it's on the game card in the slot, not installed; "installed": both
                    have.append(rec)
                    continue
                if did == my_id:
                    hub_ok = rel not in needs.get(did, set()) and info.get("local", {}).get("version") == glob.get("version")
                    status = "current" if hub_ok else "behind"
                elif did in avail:
                    status = "current"
                elif rel in needs.get(did, set()):
                    status = "behind"   # Syncthing keeps each device's index, so this is known even while it's off
                elif not online and did in CARRIES.get(ckey, []):
                    status = "current"  # off now, but it had this file and isn't missing anything newer
                else:
                    status = "none"
                if online and status != "none" and did not in CARRIES.get(ckey, []):
                    CARRIES.setdefault(ckey, []).append(did)
                    STATE.carries_dirty = True
                elif online and status == "none" and did in CARRIES.get(ckey, []):
                    CARRIES[ckey].remove(did)   # e.g. the device now ignores this file
                    STATE.carries_dirty = True
                have.append({"device": did, "status": status, "offline": not online and did != my_id})
            g["files"].append({"rel": rel, "format": rule.get("format") or os.path.splitext(rel)[1].lstrip(".").lower(),
                               "modified": glob.get("modified") or fi["mod"], "size": glob.get("size", fi["size"]),
                               "by": short.get((glob.get("modifiedBy") or "")[:7]), "devices": have})

        for g in pgames.values():
            if not g["files"]:
                continue
            # Saves that are the same data in different formats (bridged twins): compare contents.
            formats = {f["format"] for f in g["files"]}
            stale = set()
            if plat.get("twins") and len(formats) > 1 and len(g["files"]) <= 4:
                if plat.get("progress"):   # compare save counters: same counter = same progress
                    hashes = {f["rel"]: progress_of(plat, fpath, f) for f in g["files"]}
                    top = max((h for h in hashes.values() if h is not None), default=None)
                    stale = {r for r, h in hashes.items() if h is not None and top is not None and h < top}
                    if top is None:
                        hashes = {}
                else:
                    hashes = {}
                if not hashes:
                    twin = gb_twin_hash if plat["id"] in ("gb", "gbc") else (lambda p, fmt: data_hash(p, fmt))
                    hashes = {f["rel"]: twin(os.path.join(fpath, *f["rel"].split("/")), *([] if twin is gb_twin_hash else [f["format"]])) for f in g["files"]}
                    newest = max(g["files"], key=lambda f: f["modified"] or "")
                    stale = {r for r, h in hashes.items() if h and h != hashes.get(newest["rel"])}
            g["bridgePending"] = bool(stale)
            for f in g["files"]:
                try:
                    guard_check(plat, fid, fpath, f, g["key"])
                except OSError:
                    pass
            latest = max(g["files"], key=lambda f: ((f["modified"] or "")[:19], f["by"] != my_id))
            # Credit the device the save came from. A bridge on the hub records that on the file it wrote from the
            # device (the 3DS's .sav). Its twin (the .srm the GBC bridge then made from it, just as new) may be the one
            # picked as latest, so every file of the game is looked at. Two cases:
            #  - the hub wrote the latest file: the device that sent the save gets it, as long as its file is as new;
            #  - another device is listed as the latest writer, but its file holds exactly the data that was sent (the
            #    handheld storing again the .srm it was given, which Syncthing then lists as modified by the handheld): that's
            #    a copy coming back, not a save made on it.
            for f in sorted(g["files"], key=lambda f: f["rel"] != latest["rel"]):
                o = origins.get(f"{fid}|{f['rel']}".lower())
                if not o or o["device"] == latest.get("by"):
                    continue
                hub_wrote = latest.get("by") == my_id
                if hub_wrote and (f["modified"] or "")[:19] < (latest["modified"] or "")[:19]:
                    continue
                try:
                    with open(os.path.join(fpath, *f["rel"].split("/")), "rb") as fh:
                        sent = hashlib.md5(fh.read()).hexdigest() == o["md5"]
                except OSError:
                    continue
                if sent and (hub_wrote or data_hash(os.path.join(fpath, *latest["rel"].split("/")), latest["format"])
                             == data_hash(os.path.join(fpath, *f["rel"].split("/")), f["format"])):
                    latest = dict(latest, by=o["device"], fromOrigin=True)
                    break
            # A save made in a browser (remote play) is written by the hub too: it's the browser's while the file holds
            # exactly what the browser saved, and the newest file is it or the twin a bridge made from it (the hub's).
            for f in sorted(g["files"], key=lambda f: f["rel"] != latest["rel"]):
                key = f"{fid}|{f['rel']}".lower()
                if key not in BROWSER_WRITES:
                    continue
                if data_hash(os.path.join(fpath, *f["rel"].split("/")), "") != BROWSER_WRITES[key]:
                    BROWSER_WRITES.pop(key, None)   # saved over since: no longer the browser's
                    STATE.browser_dirty = True
                    continue
                if f["rel"] == latest["rel"] or same_moment(f["modified"], latest["modified"]) or latest.get("by") == my_id:
                    latest = dict(latest, by=BROWSER_BY, fromOrigin=True)
                    break
            g["latest"] = saved_when(g["key"], plat, fpath, g["files"], latest, my_id, g.get("name") or "")
            dev_status, dev_media = {}, {}
            for did in shared:
                carried = [f for f in g["files"] if next(x["status"] for x in f["devices"] if x["device"] == did) != "none"]
                st = [next(x["status"] for x in f["devices"] if x["device"] == did) for f in carried]
                where = {next(x.get("media") for x in f["devices"] if x["device"] == did) for f in carried} - {None}
                if where:
                    dev_media[did] = "installed" if "installed" in where else "card"
                if not carried:
                    dev_status[did] = "none"
                elif "behind" in st:
                    dev_status[did] = "behind"
                elif "older" in st:   # a DS cartridge in the 3DS: it holds an older save, and nothing is written onto a game card
                    dev_status[did] = "older"
                elif stale and all(f["rel"] in stale for f in carried):
                    dev_status[did] = "converting"
                else:
                    dev_status[did] = "current"
                if owner == adm and lacks_game(roms_on, did, plat["id"], g["key"]):
                    dev_status[did] = "nogame"   # it gets the save (it plays this console), but hasn't got the game
            g["deviceStatus"] = dev_status
            g["deviceMedia"] = dev_media
            if plat.get("contents") == "ps2mc":
                card = ps2_card_saves(os.path.join(fpath, *g["files"][0]["rel"].split("/")))
                g["contents"] = card if card is not None else []
                g["unformatted"] = card is None
            g["art"] = art_info(art_key(g["key"])) or art_info(base_game_key(g["key"]))
            g["upToDate"] = all(v in ("current", "none", "nogame") for v in dev_status.values())
            conflicts += [dict(c, game=g["key"], gameName=g["name"], platform=plat["id"]) for c in g["conflicts"]]
            games.append(g)

        platforms.append({"id": plat["id"], "name": plat["name"], "short": plat["short"], "color": plat.get("color", "#7b5ea7"),
                          "folder": fid, "devices": shared, "path": fpath, "owner": owner})
    REQ.space = None

    conflicts, backups = [], []
    for uid in dict.fromkeys(p["owner"] for p in platforms):   # each person's conflicts, slots and backups, in their own area
        with in_space(uid):
            mine = [g for g in games if g["owner"] == uid]
            try:
                conflicts += attach_conflicts_and_slots(mine, [p for p in platforms if p["owner"] == uid], set(extra), my_id)
            except OSError:
                conflicts += [{"game": g["key"], "gameName": g["name"], "platform": g["platform"], "kind": "file", "devices": [], "dates": []}
                              for g in mine if g.get("conflicts")]
            backups += [dict(b, owner=uid) for b in list_backups()]
    # 3DS games that keep their saves as files on the SD card (the Sims port's /3ds/sims/Saves) instead of in a save
    # archive: they don't sync, the 3DS bridge backs them up to CloudSaves\3DS Game Data (threeds_bridge
    # run_data_backups). Listed with the other 3DS games so every save is on this page; their window says where.
    p3 = next((p for p in CFG.platforms() if p["id"] == "3ds"), None)
    for xid, x in extra.items():
        for tid, b in (x.get("dataBackups") or {}).items():
            fs = b.get("files") or {}
            if not p3 or not b.get("at") or not fs:
                continue
            owner = device_owner(xid) or adm
            gkey = f"3ds:gamedata-{tid.lower()}" + ("" if owner == adm else f"@{owner}")
            stamps = [v[1] for v in fs.values() if isinstance(v, list) and len(v) > 1 and v[1]]
            newest = max(stamps) if stamps else b["at"]
            try:
                folder = posixpath.commonpath([posixpath.dirname(k) for k in fs])
            except ValueError:
                folder = ""
            name = CFG.game_name(gkey) or b.get("name") or tid
            games.append({"key": gkey, "platform": p3["id"], "name": name, "autoName": b.get("name") or tid, "role": "game",
                          "owner": owner, "files": [], "conflicts": [], "conflict": [], "slots": [],
                          "latest": {"modified": datetime.fromtimestamp(newest, timezone.utc).isoformat(), "by": xid},
                          "deviceStatus": {xid: "current"}, "deviceMedia": {}, "upToDate": True, "art": art_info(gkey),
                          "gameData": {"tid": tid.upper(), "device": xid, "folder": folder, "count": b.get("count") or len(fs),
                                       "at": datetime.fromtimestamp(b["at"], timezone.utc).isoformat(), "where": b.get("where")}})
    note_new_conflicts(games)
    for fid in rescan:
        threading.Thread(target=scan_retry, args=(fid,), daemon=True).start()
    return {"generated": now_iso(), "error": None, "hub": my_id, "devices": devices, "platforms": platforms,
            "games": games, "conflicts": conflicts, "backups": backups, "bridges": bridge_status(), "guard": guard_open()}


BACKUP_MD5 = {}   # (path, size, mtime) -> md5, so backups are read once each


def stale_conflict(plat, fpath, rel, base_rel, owner):
    """A Syncthing conflict copy that's only an older save: the save beside it is newer, and these exact bytes are
    already in the game's backups (they were replaced earlier and backed up then). A device re-announcing an old copy
    (the Knulli handheld does this with a save file it doesn't use) makes these. It's moved to the backups, so nothing is
    lost and no one is asked to choose. A conflict copy with a save that's nowhere else stays a choice."""
    src, cur = os.path.join(fpath, *rel.split("/")), os.path.join(fpath, *base_rel.split("/"))
    try:
        if os.path.getmtime(src) > os.path.getmtime(cur):
            return False
        with open(src, "rb") as f:
            data = f.read()
    except OSError:
        return False
    want = hashlib.md5(data).hexdigest()
    stem, ext = os.path.splitext(os.path.basename(base_rel))
    with in_space(owner):
        root = backup_root()
    for sub in {plat.get("backups"), plat.get("short"), plat["id"].upper()} - {None}:
        d = os.path.join(root or "", sub)
        try:
            names = [n for n in os.listdir(d) if n.startswith(stem + "~")]
        except OSError:
            continue
        for n in names:
            bp = os.path.join(d, n)
            try:
                st_ = os.stat(bp)
            except OSError:
                continue
            k = (bp, st_.st_size, int(st_.st_mtime))
            if k not in BACKUP_MD5:
                with open(bp, "rb") as f:
                    BACKUP_MD5[k] = hashlib.md5(f.read()).hexdigest()
            if BACKUP_MD5[k] == want:
                ts = (CONFLICT_RE.search(rel).group(1) + "-" + CONFLICT_RE.search(rel).group(2))
                try:
                    os.replace(src, os.path.join(d, f"{stem}~{ts}~stale-conflict{ext}"))
                except OSError:
                    return False
                return True
    return False


# Consoles whose saves are named after the ROM, so a device's ROM list says which games it has (memory cards and
# saves kept by title or game ID aren't judged this way)
NAMED_SAVES = ("gb", "gbc", "gba", "nds", "nes", "snes", "sms", "gg", "smd")
ROMS_FRESH = 24 * 3600


def rom_presence():
    """Syncthing device (first 7 characters of its ID) -> {console: game keys of the ROMs on it}, from each device's
    last ROM listing, only when that's under a day old: an older or missing list says nothing. Also "nas": the game
    keys of the library, so only known games are judged."""
    out = {}
    for did, dc in (lib_cfg().get("devices") or {}).items():
        sid = dc.get("syncthing")
        if not sid or not dc.get("state"):
            continue
        dv = load_json(state_path(dc["state"]), {}).get("device") or {}
        if not dv.get("sd") or time.time() - (dv.get("listed") or 0) > ROMS_FRESH:
            continue
        keys = {}
        for sys_id in (dc.get("systems") or dc.get("folders") or {}):   # every console it's set up for: none listed = none
            sysc = lib_system(sys_id)
            if sysc and (sysc.get("platform") or sysc["id"]) in NAMED_SAVES:
                keys.setdefault(sysc.get("platform") or sysc["id"], set())
        for f in dv["sd"]:
            sysc = lib_system(f.get("system") or "")
            if sysc and (sysc.get("platform") or sysc["id"]) in NAMED_SAVES:
                keys.setdefault(sysc.get("platform") or sysc["id"], set()).add(file_key(sysc, f["path"]))
        out[sid[:7]] = keys
    with LIB_LOCK:
        items = list(LIB["items"]) if LIB["built"] else []
    out["nas"] = {it["key"] for it in items} | {file_key(lib_system(it["system"]) or {"id": it["system"]}, it["file"])
                                                for it in items}
    return out


def file_key(sysc, path):
    """The game key a save named after this ROM file gets."""
    return lib_key(sysc, clean_name(os.path.splitext(str(path).replace("\\", "/").rsplit("/", 1)[-1])[0]))


def lacks_game(roms_on, did, plat_id, gkey):
    """A device that's known not to have this game: its fresh ROM list for the console lacks it, and it's a game the
    library knows (an unknown save is never judged)."""
    on = roms_on.get(did[:7])
    return (plat_id in NAMED_SAVES and on is not None and plat_id in on and gkey in roms_on.get("nas", ())
            and gkey not in on[plat_id])


def backup_root():
    return CFG.get("backupRoot") if space() == admin_id() else os.path.join(nas_root(), "_backups")


def list_backups():
    root = backup_root()
    out = []
    if not root or not os.path.isdir(root):
        return out
    for sysdir in sorted(os.listdir(root)):
        d = os.path.join(root, sysdir)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            m = re.match(r"^(?P<name>.+?)~(?P<ts>\d{8}-\d{6})(?P<tag>~[a-z0-9-]+)?(?P<ext>\.[^.]+)$", fn)
            if not m:
                continue
            p = os.path.join(d, fn)
            out.append({"system": sysdir, "file": fn, "name": m.group("name"), "ext": m.group("ext").lower(),
                        "taken": datetime.strptime(m.group("ts"), "%Y%m%d-%H%M%S").isoformat(),
                        "size": os.path.getsize(p)})
    out.sort(key=lambda b: b["taken"], reverse=True)
    return out[:300]


BACKUPS_ALWAYS_KEPT = 3   # the newest backups of each save stay whatever their age
KEEP_DAYS = 7             # older copies of a save (backups and Syncthing's own) go after a week: nothing piles up


def save_versioning():
    """Syncthing's older copies on a save folder: replaced saves kept a week (thinned out as they age), then gone."""
    days = float(CFG.get("backupRetentionDays", KEEP_DAYS))
    return {"type": "staggered", "params": {"maxAge": str(int(days * 86400)), "cleanInterval": "3600"},
            "cleanupIntervalS": 3600, "fsPath": "", "fsType": "basic"}


def ensure_versioning():
    """Every save folder (everyone's) keeps Syncthing's older copies for the same week as the backups: a folder made
    later, or one that kept them a year, is put right. ROM folders are left alone (their copies would be whole games).
    Returns the folder ids changed."""
    want = save_versioning()
    saves = {p["folder"] for p, _ in all_plats() if p.get("folder")}
    changed = []
    for f in ST.get("/rest/config/folders") or []:
        v = f.get("versioning") or {}
        if f["id"] not in saves:
            continue
        if v.get("type") == want["type"] and {k: str(x) for k, x in (v.get("params") or {}).items()} == want["params"]:
            continue
        ST.call("PATCH", f"/rest/config/folders/{f['id']}", {"versioning": want})
        changed.append(f["id"])
    if changed:
        problems.log.info("older copies: %d save folders set to keep them %s days (%s)", len(changed), want["params"]["maxAge"] and int(want["params"]["maxAge"]) // 86400, ", ".join(changed))
    return changed


def prune_backups():
    """Delete backups older than backupRetentionDays (default KEEP_DAYS), going by the time in the file name. The newest
    BACKUPS_ALWAYS_KEPT of each save are never deleted, however old: someone away for a few days still has the save
    that was replaced while they were gone."""
    root = backup_root()
    days = float(CFG.get("backupRetentionDays", KEEP_DAYS))
    if not root or not os.path.isdir(root) or days <= 0:
        return 0
    cutoff = datetime.now().timestamp() - days * 86400
    removed = 0
    for sysdir in os.listdir(root):
        d = os.path.join(root, sysdir)
        if not os.path.isdir(d):
            continue
        per_save = collections.defaultdict(list)   # (name, extension or folder) -> [(time taken, path)]
        for fn in os.listdir(d):
            full = os.path.join(d, fn)
            if os.path.isdir(full):   # a whole-save backup folder from "delete save"
                m = re.match(r"^(.+?)~(\d{8}-\d{6})~deleted$", fn)
                kind = "/"
            else:
                m = re.match(r"^(.+?)~(\d{8}-\d{6})(~[a-z0-9-]+)?(\.[^.]+)$", fn)
                kind = m and m.group(4).lower()
            if not m:
                continue   # only ever touch backups written by the bridges/dashboard
            try:
                taken = datetime.strptime(m.group(2), "%Y%m%d-%H%M%S").timestamp()
            except ValueError:
                continue
            per_save[(m.group(1).lower(), kind)].append((taken, full))
        for copies in per_save.values():
            copies.sort(reverse=True)
            for taken, full in copies[BACKUPS_ALWAYS_KEPT:]:
                if taken < cutoff:
                    try:
                        shutil.rmtree(full) if os.path.isdir(full) else os.remove(full)
                        removed += 1
                    except OSError:
                        pass
    return removed


def bridge_status():
    out = []
    now = time.time()
    for b in CFG.get("bridges", []):
        hb = STATE.heartbeats.get(b["id"])
        age = now - hb["t"] if hb else None
        task = task_state(b.get("task")) if b.get("task") else None
        if age is not None and age < b.get("staleAfter", 180):
            status = "up"
        elif task == "Running":
            status = "running"
        else:
            status = "down"
        out.append({"id": b["id"], "name": b["name"], "host": b.get("host"), "covers": b.get("covers", []),
                    "status": status, "lastBeat": hb and datetime.fromtimestamp(hb["t"], timezone.utc).isoformat(),
                    "detail": hb and hb.get("detail"), "task": task})
    return out


CODE_FILES = [os.path.abspath(__file__), os.path.join(HERE, "config.json"), os.path.join(HERE, "device_links.py"),
              os.path.join(HERE, "romid.py"), os.path.join(HERE, "romgroups.py"), os.path.join(HERE, "savecheck.py"),
              os.path.join(HERE, "accounts.py"), os.path.join(HERE, "problems.py"), os.path.join(HERE, "covers.py"),
              os.path.join(HERE, "retroach.py"), os.path.join(HERE, "hubsettings.py"),
              os.path.join(HERE, "data", hubsettings.HUB_FILE)]   # every module of its own it imports (test_logic checks), and the wizard's settings
def code_stamp():
    """When each of CODE_FILES last changed (None: not there, as the wizard's settings before it has run)."""
    out = []
    for p in CODE_FILES:
        try:
            out.append(os.path.getmtime(p))
        except OSError:
            out.append(None)
    return out


CODE_STAMP = code_stamp()


def restart_if_updated():
    """A deploy is just copying files: when server.py, config.json or the hub's settings change, re-exec with them."""
    try:
        if code_stamp() != CODE_STAMP:
            time.sleep(2)
            if SEEN:
                save_json(SEEN_FILE, SEEN)
            keep_snapshot_now()   # the Saves page after the restart shows this picture, not one up to 2 minutes old
            os.execv(sys.executable, [sys.executable] + sys.argv)
    except OSError:
        pass


LAST_KICK = {}
KICKS = {}                # bridge id -> when the dashboard started or restarted it, for the last hour
KICK_LIMIT, KICK_WINDOW = 3, 3600   # more restarts than this in an hour: it's left alone and raised as a Problem


def may_kick(bid, name, why):
    """Whether the watchdog may start a bridge again. After KICK_LIMIT restarts in an hour it stops trying (a bridge
    killed mid-check-in again and again never finishes: the 9 Dec loop) and raises a Problem instead; it tries again
    once the hour has passed. Counts the restart when allowed."""
    now = time.time()
    times = [t for t in KICKS.get(bid, []) if now - t < KICK_WINDOW]
    KICKS[bid] = times
    if len(times) >= KICK_LIMIT:
        problems.report(f"bridgeloop:{bid}", f"The {name} keeps stopping: restarted {len(times)} times in the last hour, now left alone",
                        detail=why, level="error",
                        hint="It's tried again an hour after the first restart. Look at its log on the hub for what it was doing "
                             "when it stopped; a long first check-in after its memory was lost can take longer than the watchdog waits.")
        return False
    times.append(now)
    return True


def check_health():
    """Every 5 minutes: the hub's Syncthing folders (an error, files that won't sync), devices that never accepted a
    save folder they're offered, and bridges that are down -- each on the problems list while it's so."""
    bad = set()
    adm = admin_id()
    folders = ST.get("/rest/config/folders") or []
    labels = {f["id"]: f.get("label") or f["id"] for f in folders}
    for f in folders:
        if f.get("paused"):
            continue
        fid, owner = f["id"], folder_owner(f["id"])
        whose = "" if owner == adm else f" ({owner}'s)"
        try:
            s = ST.get("/rest/db/status", folder=fid) or {}
        except Exception:
            continue
        key = f"folder:{fid}"
        if s.get("state") == "error" or s.get("error"):
            bad.add(key)
            problems.report(key, f"The {labels[fid]} folder{whose} has stopped syncing on the hub", detail=s.get("error"),
                            owner=owner, level="error",
                            hint="Usually the hub was away, or the folder was moved or renamed. Syncthing tries again by itself once it's back.")
        elif s.get("pullErrors"):
            bad.add(key)
            try:
                errs = (ST.get("/rest/folder/errors", folder=fid) or {}).get("errors") or []
            except Exception:
                errs = []
            problems.report(key, f"{s['pullErrors']} file(s) in the {labels[fid]} folder{whose} won't sync to the hub",
                            detail="; ".join(f"{x.get('path')}: {x.get('error')}" for x in errs[:5]), owner=owner,
                            hint="Often a file open in an emulator on the device, or a file name Windows doesn't allow.")
    for fid, did in list(NOT_SHARING):
        key = f"notsharing:{fid}:{did}"
        bad.add(key)
        dname = CFG.device_meta(did).get("label") or did[:7]
        problems.report(key, f"The {dname} hasn't accepted the {labels.get(fid, fid)} folder in its Syncthing, so it doesn't sync there",
                        owner=folder_owner(fid), device=did,
                        hint=f"On the {dname}, run Retro Cloud folder check (Toolbox › Scripts): it adds it on the emulator's "
                             f"save folder. Or by hand: in Syncthing, add the folder it's being offered (Folder ID {fid}), "
                             f"pointed at the emulator's save folder, shared with the hub.")
    for b in bridge_status():
        key = f"bridge:{b['id']}"
        if b["status"] == "down":
            bad.add(key)
            problems.report(key, f"The {b['name']} isn't running", level="error",
                            hint="The dashboard starts it again every 5 minutes. If it stays down, look at its log on the hub.")
    for prefix in ("folder:", "notsharing:", "bridge:"):
        problems.clear_prefix(prefix, keep=bad)


def revive_bridges():
    """A bridge that stopped reporting and isn't running is started again (a bridge that restarted itself after an
    update is no longer watched by Task Scheduler, so nothing else would bring it back)."""
    if os.name != "nt":
        return
    running = None
    for b in bridge_status():
        if b["status"] == "down" and b.get("task") and b["task"] != "Running" and time.time() - LAST_KICK.get(b["id"], 0) > 300:
            script = next((x.get("script") for x in CFG.get("bridges", []) if x["id"] == b["id"]), None)
            if script:   # a bridge that restarted itself runs outside its task: only start one if none is running
                if running is None:
                    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                          "Get-CimInstance Win32_Process | % CommandLine"], capture_output=True, text=True, timeout=30,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
                    running = out.lower()
                if script.lower() in running:
                    continue
            LAST_KICK[b["id"]] = time.time()
            if not may_kick(b["id"], b.get("name") or b["id"], "it wasn't running"):
                continue
            subprocess.run(["schtasks", "/run", "/tn", next(x["task"] for x in CFG.get("bridges", []) if x["id"] == b["id"])],
                           capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            print(f"bridge {b['id']} wasn't running: started it again")
    restart_hung_bridges()


def restart_hung_bridges():
    """A bridge that's running but has sent no heartbeat for its "hangAfter" seconds is stuck (the 3DS bridge once spent
    minutes per pass on the hub and stopped answering the 3DS): stop it and start it again. Long copies keep sending
    heartbeats, so they aren't mistaken for a hang."""
    now = time.time()
    for x in CFG.get("bridges", []):
        hang, hb = x.get("hangAfter"), STATE.heartbeats.get(x["id"])
        if hang and hb and now - hb["t"] < hang:
            problems.clear(f"bridgeloop:{x['id']}", "it's reporting again")
        if not hang or not hb or now - hb["t"] < hang or now - LAST_KICK.get(x["id"], 0) < hang or now - STARTED < hang:
            continue
        LAST_KICK[x["id"]] = now
        if not may_kick(x["id"], x.get("name") or x["id"], f"no heartbeat for {int((now - hb['t']) / 60)} min"):
            continue
        script = os.path.join(HUB_DIR, x["script"]).replace("'", "")   # (this install's own copy: never another install's on the same PC)
        # never this PowerShell itself: its own command line holds the script's name too, and it would stop itself first
        ps = (f"Get-CimInstance Win32_Process | Where-Object {{ $_.ProcessId -ne $PID -and $_.Name -match '^(python|pythonw|powershell)\\.exe$' "
              f"-and $_.CommandLine -like '*{script}*' -and $_.CommandLine -notlike '*Get-CimInstance*' }} | "
              f"ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}; Start-Sleep 2; Start-ScheduledTask -TaskName '{x['task']}'")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        note = f"no heartbeat for {int((now - hb['t']) / 60)} min: the dashboard restarted it"
        print(f"bridge {x['id']}: {note}")
        if x.get("log"):
            try:
                with open(os.path.normpath(os.path.join(HERE, x["log"])), "a", encoding="utf-8") as f:
                    f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {note}\n")
            except OSError:
                pass


RECORDS_SKIP = {"sessions.json", "secrets.json", "steamgriddb.key", "timing.log"}   # sign-ins and keys stay here
RECORDS_KEEP = 7   # one a night: a week of them
HUB_DIR = os.path.normpath(os.path.join(HERE, ".."))   # C:\RetroCloud: the bridges keep their memory here


def records_dir():
    root = CFG.get("backupRoot")
    return os.path.join(os.path.dirname(os.path.normpath(root)), "_hub-records") if root else None


def backup_hub_records(force=False):
    """The hub's own records (accounts, devices, history, conflict and guard records, the library's memory, every
    bridge's memory) zipped to the hub once a night, so a dead hub drive loses nothing that can't be rebuilt. Never
    a password: sessions and keys stay on the hub and the accounts' password fingerprints are left out (after a restore
    everyone sets a new one). The newest RECORDS_KEEP are kept. Returns the zip's path, or None (already done today)."""
    d = records_dir()
    if not d:
        return None
    os.makedirs(d, exist_ok=True)
    today = f"{datetime.now():%Y%m%d}"
    olds = sorted(f for f in os.listdir(d) if re.match(r"^hub-records-\d{8}-\d{6}\.zip$", f))
    if not force and olds and olds[-1][12:20] == today:
        return None
    dest = os.path.join(d, f"hub-records-{datetime.now():%Y%m%d-%H%M%S}.zip")
    with zipfile.ZipFile(dest + ".part", "w", zipfile.ZIP_DEFLATED) as z:
        for fn in sorted(os.listdir(DATA)):
            full = os.path.join(DATA, fn)
            if fn in RECORDS_SKIP or not os.path.isfile(full) or ".bak" in fn or not re.search(r"\.(json|jsonl)$|^[a-z0-9-]+$", fn):
                continue
            if fn == "users.json":
                users = load_json(full, {})
                users["users"] = [{k: v for k, v in u.items() if k != "hash"} for u in users.get("users", [])]
                z.writestr("data/users.json", json.dumps(users, indent=1))
            else:
                z.write(full, "data/" + fn)
        for pat in ("*.state.json", "*.pairs.json", "*.roms.json"):   # the bridges' memory, beside the dashboard
            for full in glob.glob(os.path.join(HUB_DIR, pat)):
                z.write(full, "bridges/" + os.path.basename(full))
        z.writestr("README.txt", "Retro Cloud hub records from " + datetime.now().isoformat(timespec="seconds") + ".\r\n"
                   "data/ goes back in C:/RetroCloud/dashboard/data, bridges/ in C:/RetroCloud (stop the dashboard and bridges first).\r\n"
                   "Passwords are not in here: after a restore each person signs in with a new one the admin sets.\r\n")
    os.replace(dest + ".part", dest)
    for old in sorted(f for f in os.listdir(d) if re.match(r"^hub-records-\d{8}-\d{6}\.zip$", f))[:-RECORDS_KEEP]:
        try:
            os.remove(os.path.join(d, old))
        except OSError:
            pass
    problems.log.info("hub records copied to the hub: %s (%d KB)", os.path.basename(dest), os.path.getsize(dest) // 1024)
    return dest


def refresher():
    versioned = ra_looked = 0.0
    while True:
        restart_if_updated()
        if time.time() - ra_looked > 600:   # RetroAchievements: RAHasher missing? PCs' emulators still signed in?
            ra_looked = time.time()
            for fn in (ra_hasher_check, ra_check_pcs):
                try:
                    fn()
                except Exception as e:
                    problems.log.info("RetroAchievements %s: %s", fn.__name__, e)
        if time.time() - versioned > 3600:   # a save folder made since, or changed by hand, gets the week's older copies
            try:
                ensure_versioning()
                versioned = time.time()
            except Exception as e:   # Syncthing not up yet: next pass
                problems.log.warning("setting older copies on the save folders: %s", problems.technical(e))
        if datetime.now().hour >= 3:   # once a night, after 3 am (and the first pass after, if the hub was off then)
            try:
                backup_hub_records()
            except (OSError, ValueError, zipfile.BadZipFile) as e:
                problems.report("records", "Couldn't copy the hub's records to the hub", detail=problems.technical(e))
            else:
                problems.clear("records")
        try:
            revive_bridges()
        except (OSError, subprocess.SubprocessError, StopIteration) as e:
            problems.log.warning("checking the bridges: %s", problems.technical(e))
        for uid in [admin_id()] + [u["id"] for u in people() if u["id"] != admin_id()]:   # everyone's area, kept just as tidy
            with in_space(uid):
                try:
                    prune_backups()
                    prune_markers()
                except OSError:
                    pass
        try:
            prune_transfers()
            prune_removed_mods()
        except OSError:
            pass
        if time.time() - PRUNED["save-data"] > 86400:
            PRUNED["save-data"] = time.time()
            try:
                prune_save_data()
            except (OSError, ValueError):
                pass
        if time.time() - TITLES.built > 6 * 3600:
            TITLES.rebuild()
        if time.time() - PRUNED.get("people", 0) > 3600:   # everyone's folders exist (new platforms, a NAS that was away)
            PRUNED["people"] = time.time()
            setup_people()
        started = time.time()
        try:
            snap = build_snapshot()
            problems.clear("snapshot")
        except Exception as e:  # keep serving the last good snapshot
            snap = dict(STATE.snapshot, error=f"{type(e).__name__}: {e}")
            problems.log.error("building the save list:\n%s", traceback.format_exc().rstrip())
            problems.report("snapshot", problems.explain(e, "Couldn't check the saves just now (showing the last good check)"),
                            detail=problems.technical(e), level="error")
        if time.time() - PRUNED.get("health", 0) > 300:
            PRUNED["health"] = time.time()
            try:
                check_health()
            except Exception as e:
                problems.log.warning("health check: %s", problems.technical(e))
        publish_snapshot(snap, started)
        updates_in_background()
        handheld_todo = not CFG.local.get("handheldIgnores") or any(f not in (CFG.local.get("handheldJoined") or []) for f in HANDHELD_JOIN)
        if handheld_todo and time.time() - PRUNED.get("handheld", 0) > 600 and "HANDHELD" in lib_cfg().get("devices", {}):
            PRUNED["handheld"] = time.time()   # the handheld is often asleep: looked at again every 10 minutes until it's done
            threading.Thread(target=lambda: print("handheld ignore rules:", handheld_ignores(), "| new folders:", handheld_join()),
                             daemon=True).start()
        if STATE.seen_dirty:
            save_json(SEEN_FILE, SEEN)
            STATE.seen_dirty = False
        if STATE.carries_dirty:
            save_json(CARRIES_FILE, CARRIES)
            STATE.carries_dirty = False
        if STATE.browser_dirty:
            save_json(BROWSER_WRITES_FILE, BROWSER_WRITES)
            STATE.browser_dirty = False
        STATE.wake.wait(CFG.get("refreshSeconds", 60))
        STATE.wake.clear()


RESCAN_3DS = os.path.join(DATA, "3ds-rescan")   # the 3DS bridge re-reads the 3DS's games and SD card at its next check-in


def ask_3ds_rescan():
    try:
        with open(RESCAN_3DS, "w") as f:
            f.write(now_iso())
    except OSError:
        pass


SNAP_SAVED_FILE = os.path.join(DATA, "saves-snapshot.json")   # the last picture of every save, for restarts
SNAP_SAVED = {"at": 0.0, "live": False, "later": None}


def snapshot_write(snap):
    try:
        save_json(SNAP_SAVED_FILE, snap)
    except (OSError, TypeError, ValueError, RuntimeError) as e:   # (RuntimeError: changed while being written)
        # only makes the next restart's first look slower
        problems.log.warning("couldn't keep the saves picture: %s", e)


def keep_snapshot(snap):
    """Keep the picture on disk (at most every 2 minutes, written off this thread): after a restart the Saves page
    shows it at once (shown_snapshot) instead of "Reading saves…" for the 20 s or more the first scan takes. A newer
    picture inside the 2 minutes is written when they're up (never skipped: a restart then showed a save from before)."""
    wait = 120 - (time.time() - SNAP_SAVED["at"])
    if wait > 0:
        if SNAP_SAVED["later"] is None:
            SNAP_SAVED["later"] = threading.Timer(wait, keep_snapshot_later)
            SNAP_SAVED["later"].daemon = True
            SNAP_SAVED["later"].start()
        return
    SNAP_SAVED["at"] = time.time()
    threading.Thread(target=snapshot_write, args=(snap,), daemon=True, name="keep-snapshot").start()


def keep_snapshot_later():
    SNAP_SAVED["later"] = None
    keep_snapshot_now()


def keep_snapshot_now():
    """Write the live picture straight away (the 2 minutes are up, or the hub is restarting for an update)."""
    with STATE.lock:
        snap = STATE.snapshot
    if snap.get("generated"):
        SNAP_SAVED["at"] = time.time()
        snapshot_write(snap)


def shown_snapshot():
    """What /api/state shows: the live picture or, straight after a restart until the first scan is done, the last one
    kept (marked restored). It's only shown: everything the hub does with saves still reads STATE.snapshot."""
    with STATE.lock:
        snap = dict(STATE.snapshot)
    if snap.get("generated") or SNAP_SAVED["live"] or snap.get("error") != "starting up":
        return snap
    if "old" not in SNAP_SAVED:
        SNAP_SAVED["old"] = load_json(SNAP_SAVED_FILE, None)
    old = SNAP_SAVED["old"]
    if isinstance(old, dict) and old.get("generated"):
        return dict(old, restored=True, error=None)
    return snap


def publish_snapshot(snap, started):
    """Show a new picture of every save, unless one that started later is already showing: a slow background build
    mustn't put back what the refresh after a change (an upload, a conflict answer) has already moved past."""
    with STATE.lock:
        if started >= STATE.snapshot_started:
            STATE.snapshot, STATE.snapshot_started = snap, started
        cur = STATE.snapshot
    if cur is snap and snap.get("generated"):
        SNAP_SAVED["live"] = True
        SNAP_SAVED.pop("old", None)
        keep_snapshot(snap)
    if cur is snap:   # (outside the lock: it reads the library)
        found = name_aliases(snap.get("games") or [])
        if found != SAVE_ALIASES:
            SAVE_ALIASES.clear()
            SAVE_ALIASES.update(found)
    return cur


def refresh_now():
    ask_3ds_rescan()
    started = time.time()
    return publish_snapshot(build_snapshot(), started)


# ---------------------------------------------------------------- actions

def page_version():
    """Changes whenever the page is updated, so open tabs know to reload."""
    try:
        return str(int(os.path.getmtime(os.path.join(STATIC, "index.html"))))
    except OSError:
        return None


def folder_path(fid):
    for f in ST.get("/rest/config/folders"):
        if f["id"] == fid:
            return f["path"]
    raise ValueError("unknown folder")


def safe_join(root, rel):
    p = os.path.normpath(os.path.join(root, *rel.split("/")))
    if not p.startswith(os.path.normpath(root) + os.sep):
        raise ValueError("bad path")
    return p


def plat_by_folder(fid):
    with in_space(folder_owner(fid)):
        return next((p for p in plats() if p.get("folder") == fid), {})


def backup_file(path, system, tag):
    d = os.path.join(backup_root(), system)
    os.makedirs(d, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(path))
    stem = CONFLICT_RE.sub("", stem)
    ts = f"{datetime.now():%Y%m%d-%H%M%S}"
    dest = os.path.join(d, f"{stem}~{ts}~{tag}{ext}")
    n = 2
    while os.path.exists(dest):  # never overwrite an earlier backup taken in the same second
        dest = os.path.join(d, f"{stem}~{ts}~{tag}-{n}{ext}")
        n += 1
    with open(path, "rb") as f:
        data = f.read()
    put_backup(dest, data)
    shutil.copystat(path, dest)
    return dest


def put_backup(dest, data):
    """A backup is written under a temporary name and only renamed to its own once complete: a copy cut short (the hub
    dropped part way) never sits in the backups looking like a good one. Its size is checked before it counts."""
    tmp = dest + ".rc-part"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if os.path.getsize(tmp) != len(data):
            raise OSError(f"the backup of {os.path.basename(dest)} came out the wrong size")
        os.replace(tmp, dest)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def drop_conflict(fid, rel):
    """Remove a resolved conflict from the cached snapshot so the page updates before Syncthing rescans."""
    with STATE.lock:
        STATE.snapshot_started = time.time()   # a build already running saw the conflict: it mustn't put it back
        snap = STATE.snapshot
        settled = set()
        for g in snap.get("games", []):
            before = len(g.get("conflicts", []))
            g["conflicts"] = [c for c in g.get("conflicts", []) if not (c.get("folder") == fid and c.get("rel") == rel)]
            if len(g["conflicts"]) == before:
                continue
            left = {c.get("original") for c in g["conflicts"]}   # the conflict screen's entry goes once no copy of that save is left
            g["conflict"] = [c for c in g.get("conflict", []) if c.get("kind") != "file" or c["id"].split("|", 2)[-1] in left]
            if not any(c.get("kind") == "file" for c in g["conflict"]):
                settled.add(g["key"])
        # the page-wide list is one line per game and kind: drop this game's "file" line once it has none left
        snap["conflicts"] = [c for c in snap.get("conflicts", [])
                             if not (c.get("game") in settled and c.get("kind") == "file")]


def scan(fid):
    """Ask the hub's Syncthing to look at a folder now, so a save just put there goes out at once (by itself the hub
    only rescans the hub hourly). True once it's been asked: Syncthing answers when the scan is done, so a request
    that times out still reached it and counts. False if Syncthing couldn't be reached."""
    try:
        ST.call("POST", "/rest/db/scan?" + urllib.parse.urlencode({"folder": fid}))
    except (socket.timeout, TimeoutError):
        return True
    except urllib.error.URLError as e:
        return isinstance(e.reason, (socket.timeout, TimeoutError))
    except Exception:
        return False
    return True


SCAN_RETRY = (2, 5, 15, 60)   # seconds between tries when Syncthing couldn't be asked
SCAN_ANSWER = 1.5   # how long an action waits to know whether Syncthing took the request (a refusal is instant)


def scan_retry(fid, first=None):
    """scan(), tried again a few times. first(ok) is told how the first try went. If Syncthing still can't be asked,
    it goes on the problems list (the save is on the hub; it reaches devices at the next hourly scan)."""
    ok = scan(fid) is not False   # a stand-in that answers nothing (the tests) counts as asked
    if first:
        first(ok)
    for wait in SCAN_RETRY if not ok else ():
        time.sleep(wait)
        if scan(fid) is not False:
            ok = True
            break
    key = f"scan:{fid}"
    if ok:
        problems.clear(key, note="Syncthing took it on a later try")
    else:
        problems.report(key, f"Syncthing couldn't be asked to send a changed save in {fid} straight away: it goes to "
                             "the devices at its next hourly look at the hub", area="saves", owner=folder_owner(fid))
    return ok


def scan_soon(fid, then=None):
    """scan_retry() in the background, for an action answering the page, then then() (if given). Returns True when the
    change is still waiting to go out: Syncthing refused the first request, so the page can say it reaches the devices
    a little later rather than "it's on every device now"."""
    answered, res = threading.Event(), {}

    def first(ok):
        res["ok"] = ok
        answered.set()

    def run():
        scan_retry(fid, first)
        if then:
            then()
    threading.Thread(target=run, daemon=True).start()
    answered.wait(SCAN_ANSWER)
    return res.get("ok") is False


@one_at_a_time
def resolve_conflict(body):
    """A Syncthing conflict copy: keep it (it becomes the save everywhere) or discard it. Either way the copy goes to
    the backups."""
    fid, rel, action = body["folder"], body["rel"], body["action"]
    if not CONFLICT_RE.search(rel):
        raise ValueError("not a conflict file")
    if action not in ("keep", "discard"):
        raise ValueError("action must be keep or discard")
    root = folder_path(fid)
    plat = plat_by_folder(fid)
    system = plat.get("backups") or plat.get("short", fid)
    cpath = safe_join(root, rel)
    opath = safe_join(root, CONFLICT_RE.sub("", rel))
    if action == "keep":
        data = read_bytes(cpath)
        if data is None:
            raise ValueError("That conflict copy can't be read right now (already settled?) - refresh")
        if os.path.exists(opath):
            backup_file(opath, system, "replaced")
        if plat:
            mark_chosen(plat, opath, data)   # your choice: the bridges let it win
        write_save(opath, data)   # newest, so it wins everywhere
        trust_save(fid, opath, data)
    if os.path.exists(cpath):
        backup_file(cpath, system, "conflict")
        os.remove(cpath)
    drop_conflict(fid, rel)
    return {"ok": True, "syncPending": scan_soon(fid)}


# Consoles whose saves sit at the top of their cloud folder: a backup of one goes back there.
FLAT_SAVES = {"gb", "gbc", "gba", "nds", "ps1", "ps2", "nes", "snes", "sms", "gg", "smd"}


@one_at_a_time
def restore_backup(body):
    system, fn = body["system"], body["file"]
    root = backup_root()
    src = safe_join(root, f"{system}/{fn}")
    m = re.match(r"^(?P<name>.+?)~\d{8}-\d{6}(~[a-z0-9-]+)?(?P<ext>\.[^.]+)$", fn)
    plat = next((p for p in plats() if (p.get("backups") or p.get("short")) == system), None)
    if not m or not plat:
        raise ValueError("can't tell where this backup belongs")
    fpath = folder_path(plat["folder"])
    ext = m.group("ext").lower()
    if ext == ".zip":   # a whole-folder save (3DS, Switch): there's no single file to put back
        raise ValueError("This backup is a whole save folder: download it, or choose it from the game's own window")
    if ext in plat.get("restore", {}):
        target_rel = plat["restore"][ext].format(name=m.group("name"), ext=m.group("ext"))
    else:
        # Put it back where that save lives: the one file of that name in the folder (GameCube saves sit in
        # USA/Card A, Project64's in a folder per game...). Only consoles whose saves sit at the top of their folder
        # fall back to there; anywhere else it's refused rather than left somewhere the game never looks.
        want = f"{m.group('name')}{m.group('ext')}".lower()
        hits = []
        for root, dirs, files in os.walk(fpath):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            hits += [os.path.relpath(os.path.join(root, f), fpath).replace("\\", "/") for f in files if f.lower() == want]
        if len(hits) == 1:
            target_rel = hits[0]
        elif not hits and plat["id"] in FLAT_SAVES:
            target_rel = f"{m.group('name')}{m.group('ext')}"
        elif hits:
            raise ValueError(f"There's more than one {want} in the {plat['name']} saves ({', '.join(hits[:3])}): restore it by hand")
        else:
            raise ValueError(f"Can't tell where {want} goes in the {plat['name']} saves (it isn't there any more): download it instead")
    target = safe_join(fpath, target_rel)
    data = read_bytes(src)
    if data is None:
        raise ValueError("That backup can't be read right now (storage busy?) - try again")
    current = read_bytes(target) if os.path.isfile(target) else None
    why = savecheck.problem(data, current, plat.get("progress")) if current else savecheck.problem(data)
    if why and not body.get("force"):
        raise ValueError(f"This backup looks broken: {why}. Restore it anyway only if you're sure.")
    if current is not None:
        backup_file(target, system, "before-restore")
    mark_chosen(plat, target, data)   # a restored older save wins over its twin instead of being reverted as stale
    write_save(target, data)   # beside it first, then swapped in: never a half-copied save in its place
    trust_save(plat["folder"], target, data)
    active_replaced(plat, target_rel)
    return {"ok": True, "restoredTo": target_rel, "syncPending": scan_soon(plat["folder"])}


def add_device(body):
    did = body["deviceID"].strip().upper()
    if not DEVICE_ID_RE.match(did):
        raise ValueError("That doesn't look like a Syncthing device ID (8 groups of 7 characters)")
    name = body.get("name", "").strip() or did[:7]
    existing = {d["deviceID"] for d in ST.get("/rest/config/devices")}
    owner = space()
    if did in existing and CFG.device_meta(did) and device_owner(did) != owner:   # nothing recorded = added halfway
        raise ValueError("That device is already set up for someone else")
    if did not in existing:
        # Other people's devices can be capped (uploadCapKbps, in config.json) if another program streams ever suffer; 0 = no cap.
        cap = 0 if owner == admin_id() else int(CFG.get("uploadCapKbps", 0))
        ST.call("PUT", f"/rest/config/devices/{did}", {"deviceID": did, "name": name, "addresses": ["dynamic"],
                                                      "compression": "metadata", "autoAcceptFolders": False, "maxSendKbps": cap})
    set_device_folders(did, body.get("folders", []))
    meta = {"label": name, "type": body.get("type", "other")}
    if owner != admin_id():
        meta["owner"] = owner
    CFG.update_local(lambda l: l.setdefault("devices", {}).__setitem__(did, meta))
    return {"ok": True}


PENDING_SECONDS = 30 * 60   # a device that asked to connect this recently can be added from the page


def pending_devices():
    """Devices that have tried to connect to the hub (someone just added the hub in their Syncthing app) and aren't set
    up yet: shown on "Add a phone / PC" so the person can pick theirs by the name and code their app shows."""
    known = {d["deviceID"] for d in ST.get("/rest/config/devices")}
    out = []
    for did, p in (ST.get("/rest/cluster/pending/devices") or {}).items():
        try:
            age = time.time() - datetime.fromisoformat(str(p.get("time", "")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            age = 0
        if did not in known and DEVICE_ID_RE.match(did) and age < PENDING_SECONDS:
            out.append({"id": did, "short": did[:7], "name": str(p.get("name") or "")[:60], "address": p.get("address")})
    return out


PENDING_SALT = os.urandom(16)   # a waiting device's reference for players: says which one without giving its ID away


def pending_ref(did):
    return hashlib.sha256(PENDING_SALT + did.encode()).hexdigest()[:20]


def pending_for(u):
    """The devices waiting to connect, for the page. The admin sees each one's ID. Anyone else sees names only, and
    claims theirs by typing the start of the ID its own Syncthing app shows (connect_device): seeing a device waiting
    is never enough to take it, so nobody can claim someone else's new phone or PC (and with it, its saves)."""
    pend = pending_devices()
    if is_admin(u):
        return pend
    return [{"ref": pending_ref(p["id"]), "name": p["name"]} for p in pend]


def claimed_device(body):
    """A player's pick from the waiting devices: its reference plus the first 7 characters of its ID, as their device's
    Syncthing app shows them. The ID, or a ValueError saying what to check."""
    ref = str(body.get("pending") or "")
    code = re.sub(r"[^A-Z0-9]", "", str(body.get("code") or "").upper())
    p = next((x for x in pending_devices() if pending_ref(x["id"]) == ref), None)
    if not p:
        raise ValueError("That device isn't asking to connect: add Retro Cloud in its Syncthing app, then pick it here within half an hour")
    if len(code) < 7 or not hmac.compare_digest(p["id"].replace("-", "")[:len(code)], code):
        raise ValueError("That code doesn't match: in Syncthing on your device, open its ID and type the first 7 characters")
    return p["id"]


def connect_device(body):
    """Someone's own phone or PC: approved on the hub, given their save folders, and a ROM inbox of its own (a folder on
    the hub that Syncthing carries to it, so games can be sent to it from the ROMs tab)."""
    owner = space()
    # a player names their device by the code its own app shows; only the admin may give an ID straight out
    did = str(body.get("deviceID") or "").strip().upper() if owner == admin_id() else claimed_device(body)
    return connect_owned(owner, did, body)


def connect_owned(owner, did, body):
    """connect_device once it's known whose device it is (from its claim, or the app's key)."""
    kind = body.get("type") if body.get("type") in ("phone", "fold", "duo", "pc", "deck", "tablet", "handheld", "clamshell") else "other"
    name = re.sub(r"[^\w '&().-]", "", str(body.get("name") or "")).strip()[:40] or did[:7]
    clash = (CFG.local.get("libDevices") or {}).get(f"INBOX-{did[:7]}")
    if clash and clash.get("syncthing") != did:
        raise ValueError("A device whose code starts the same is already connected: ask the admin")
    folders = [f for f in body.get("folders") or [] if folder_owner(f) == owner]
    add_device({"deviceID": did, "name": name, "type": kind, "folders": folders})
    lid = f"INBOX-{did[:7]}"
    share = nas_root(owner).replace("/", chr(92)) + chr(92) + "_rom-inbox" + chr(92) + re.sub(r"[^\w -]", "", name).strip() + "-" + did[:7]
    os.makedirs(share, exist_ok=True)
    fid = f"roms-{did[:7].lower()}" + ("" if owner == admin_id() else f"@{owner}")
    my_id = ST.get("/rest/system/status")["myID"]
    # "somewhere I choose": the device isn't offered its ROMs folder yet, or its app would make it in the usual place;
    # the person adds it themselves where they want it, and the hub shares it back (see roms_place)
    members = [my_id] + ([] if body.get("romsLater") else [did])
    ST.call("PUT", f"/rest/config/folders/{fid}", {"id": fid, "label": "Retro Cloud ROMs", "path": share, "type": "sendreceive",
                                                  "devices": [{"deviceID": x, "introducedBy": "", "encryptionPassword": ""} for x in members],
                                                  "rescanIntervalS": 3600, "fsWatcherEnabled": False, "modTimeWindowS": 2})
    systems = {x["id"]: "/" + (x.get("short") or x["id"].upper()) for x in CFG.get("library", {}).get("systems", [])}
    if kind == "clamshell":   # a Knulli / Batocera handheld's own folder names (lower case: Linux tells them apart)
        systems = {sid: "/" + KNULLI_DIRS.get(sid, sid) for sid in systems}
    lib = {"name": name, "type": kind, "via": "inbox", "share": share, "owner": owner, "syncthing": did, "folder": fid,
           "state": f"data/device-{lid}.json", "systems": systems, "accepts": {"3ds": [".3ds", ".cci", ".cxi"]}}
    CFG.update_local(lambda l: l.setdefault("libDevices", {}).__setitem__(lid, lib))
    if body.get("newSetup") and kind == "pc":   # set up the new way (one Retro Cloud folder): its setup check shows from now on
        save_setup(did, owner=owner, kind="pc", via="pc", at=time.time())
    LINK_WAKE.set()
    return {"ok": True, "device": did, "inbox": lid, "romsFolder": fid}


def remove_device(body):
    """Take a device off the hub: it stops syncing at once. Saves and its ROM inbox on the hub are kept."""
    did = str(body.get("deviceID") or "")
    my_id = ST.get("/rest/system/status")["myID"]
    if did == my_id:
        raise ValueError("The hub can't be removed")
    if did in {d["deviceID"] for d in ST.get("/rest/config/devices")}:
        set_device_folders(did, [])
        ST.call("DELETE", f"/rest/config/devices/{did}")
    if any(x["id"] == did for x in CFG.local.get("extraDevices") or []):   # a 3DS: its key stops working at once
        with REQUESTS_LOCK:
            keys = load_json(THREEDS_KEYS, {"devices": {}})
            if keys["devices"].pop(did, None) is not None:
                save_json(THREEDS_KEYS, keys)
        CFG.update_local(lambda l: (l.__setitem__("extraDevices", [x for x in l.get("extraDevices", []) if x["id"] != did]),
                                    l.get("libDevices", {}).pop(did, None)))
        return {"ok": True}
    lids = [k for k, v in (CFG.local.get("libDevices") or {}).items() if v.get("syncthing") == did]
    for lid in lids:
        fid = CFG.local["libDevices"][lid].get("folder")
        if fid:
            try:
                ST.call("DELETE", f"/rest/config/folders/{fid}")
            except Exception:
                pass
        try:   # what the ROMs tab knew about it: gone with it, so a re-add starts fresh
            os.remove(state_path(CFG.local["libDevices"][lid]["state"]))
        except (OSError, KeyError):
            pass
    drop_jobs(set(lids) | {did})

    def upd(l):
        l.get("devices", {}).pop(did, None)
        for lid in lids:
            l.get("libDevices", {}).pop(lid, None)
    CFG.update_local(upd)
    for key in problems.open_keys():   # nothing left to go wrong with it: its own problems are cleared
        if key in {f"link:{lid}" for lid in lids} or key.endswith(":" + did):
            problems.clear(key, note="device removed")
    forget_setup({did})
    return {"ok": True}


THREEDS_KEYS = os.path.join(DATA, "3ds-keys.json")   # each 3DS's key as a SHA-256, read by the 3DS bridge
THREEDS_TLS = os.path.join(DATA, "3ds-tls")          # the 3DS bridge's own certificate, and the root the 3DS trusts
MODULE_BUILD = os.path.join(HERE, "..", "n3ds-module-build", "keyed")   # the module that speaks the encrypted, keyed connection


def ensure_3ds_tls():
    """The 3DS bridge's own certificate authority and server certificate (RSA 2048, SHA-256: what the 3DS accepts),
    made once. The 3DS gets only the root, and trusts nothing else for this connection."""
    leaf = os.path.join(THREEDS_TLS, "leaf.pem")
    if os.path.exists(leaf):
        return
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    os.makedirs(THREEDS_TLS, exist_ok=True)
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Retro Cloud 3DS root")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now.replace(year=now.year + 25))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(ca_key, hashes.SHA256()))
    host = public_host() or "retrocloud"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now).not_valid_after(now.replace(year=now.year + 25))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False).sign(ca_key, hashes.SHA256()))
    with open(os.path.join(THREEDS_TLS, "leaf.key"), "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    with open(os.path.join(THREEDS_TLS, "ca.der"), "wb") as f:
        f.write(ca.public_bytes(serialization.Encoding.DER))
    with open(leaf + ".tmp", "wb") as f:   # the bridge waits for leaf.pem: written last, all at once
        f.write(cert.public_bytes(serialization.Encoding.PEM) + ca.public_bytes(serialization.Encoding.PEM))
    os.replace(leaf + ".tmp", leaf)


def add_3ds(body):
    """Someone's own 3DS: a device of theirs on the dashboard (its saves in their folders, games from the pool), which
    checks in through the encrypted door with its own key. Any number of them, each with its own key."""
    owner = space()
    name = re.sub(r"[^\w '&().-]", "", str(body.get("name") or "")).strip()[:40] or f"{ACCOUNTS.get(owner)['name']}'s 3DS"
    did = "N3DS-" + hashlib.md5(os.urandom(8)).hexdigest()[:6]
    state = f"../threeds-{did}.state.json"
    rec = {"id": did, "label": name, "type": "n3ds", "owner": owner, "state": state, "onlineSeconds": 150}
    lib = {"name": name, "type": "n3ds", "owner": owner, "state": state,
           "systems": {"nds": "/roms/nds", "gba": "/roms/gba", "3ds": "install"}, "accepts": {"3ds": [".cia"]}}

    def upd(l):
        l.setdefault("extraDevices", []).append(rec)
        l.setdefault("libDevices", {})[did] = lib
    CFG.update_local(upd)
    return {"ok": True, "id": did, "moduleReady": bool(glob.glob(os.path.join(MODULE_BUILD, "*.cxi")))}


def threeds_zip(did):
    """(file name, zip bytes) for a 3DS's SD card: the module and where to check in. With a public address, also its
    key and the root to trust (the module then always checks in through the public address, encrypted); without one,
    the hub's address on the home network (luma/retrocloud.txt), where the module checks in at home only. Each
    download makes a new key, so an older download (a lost SD card) stops working."""
    import zipfile
    rec = CFG.extra_meta(did)
    if not rec or rec.get("type") != "n3ds":
        raise ValueError("No such 3DS")
    ensure_3ds_tls()
    key = os.urandom(32).hex()
    with REQUESTS_LOCK:
        keys = load_json(THREEDS_KEYS, {"devices": {}})
        keys["devices"][did] = {"keyHash": hashlib.sha256(key.encode()).hexdigest(), "owner": device_owner(did), "admin": admin_id(),
                                "label": rec.get("label"), "made": now_iso()}
        save_json(THREEDS_KEYS, keys)
    host = public_host()
    port = int(public_cfg().get("port3ds") or 8443)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        # at home: the 3DS bridge's check-in door on this PC (the firewall rule Setup adds lets the home network in)
        z.writestr("luma/retrocloud.txt", f"hub={hub_lan_address()}\nport=5010\nenabled=1\n")
        if host:
            z.writestr("retrocloud/hub.txt", f"host={host}\nport={port}\nid={did}\nkey={key}\ntls=1\n")
            z.write(os.path.join(THREEDS_TLS, "ca.der"), "retrocloud/ca.der")
        builds = sorted(glob.glob(os.path.join(MODULE_BUILD, "*.cxi")), key=os.path.getmtime)
        if builds:
            z.write(builds[-1], "luma/sysmodules/rosalina.cxi")
    safe = re.sub(r"[^A-Za-z0-9]+", "-", rec.get("label") or did).strip("-").lower()
    return f"retrocloud-{safe}.zip", out.getvalue()


def set_device_folders(did, wanted):
    # a folder a bridge carries to this device over ADB (the admin's phone and GameCube) stays out of Syncthing for it
    bridged = {p["folder"] for p in CFG.platforms() if (p.get("adbDevice") or {}).get("device") == did}
    for f in ST.get("/rest/config/folders"):
        ids = [x["deviceID"] for x in f["devices"]]
        if f["id"] in bridged:
            continue
        if f["id"] in wanted and did not in ids:
            f["devices"].append({"deviceID": did, "introducedBy": "", "encryptionPassword": ""})
        elif f["id"] not in wanted and did in ids and f["id"] in {p.get("folder") for p, _ in all_plats()}:
            f["devices"] = [x for x in f["devices"] if x["deviceID"] != did]
        else:
            continue
        ST.call("PUT", f"/rest/config/folders/{f['id']}", f)


def offered_by(did):
    """Folder ids the device has offered the hub (added in its own app, shared with Retro Cloud) that aren't shared back."""
    try:
        return {fid for fid, x in (ST.get("/rest/cluster/pending/folders", device=did) or {}).items() if did in (x.get("offeredBy") or {})}
    except Exception:
        return set()


def share_back(f, did, offered, now=False):
    """One folder for one device: "on" if shared, shared now if the device offers it (or now=True), else "waiting"."""
    if any(x["deviceID"] == did for x in f["devices"]):
        return {"id": f["id"], "state": "on"}
    if f["id"] in offered or now:
        f["devices"].append({"deviceID": did, "introducedBy": "", "encryptionPassword": ""})
        ST.call("PUT", f"/rest/config/folders/{f['id']}", f)
        return {"id": f["id"], "state": "on", "just": True}
    return {"id": f["id"], "state": "waiting"}


def roms_place(body):
    """Where a device's games go. Its app puts the ROMs folder in its usual place when the hub offers it, and nothing
    on the hub can change that, so to choose, the person adds the folder in their app (this folder ID, their own
    path) and the hub shares it back as soon as it's offered. "move" stops sharing first, so the app doesn't remake
    it in the usual place while they move it; "now" shares it again straight away (the usual place, or back as it was)."""
    did = str(body.get("deviceID") or "")
    lib = next((v for v in (CFG.local.get("libDevices") or {}).values() if v.get("syncthing") == did and v.get("folder")), None)
    if not lib:
        raise ValueError("That device has no ROMs folder")
    f = next((x for x in ST.get("/rest/config/folders") if x["id"] == lib["folder"]), None)
    if not f:
        raise ValueError("Its ROMs folder isn't on the hub any more: remove the device and add it again")
    lid = next(k for k, v in CFG.local["libDevices"].items() if v is lib)

    def moving(state):
        CFG.update_local(lambda l: l["libDevices"][lid].__setitem__("romsMove", state) if state else l["libDevices"][lid].pop("romsMove", None))
    if body.get("move"):
        if any(x["deviceID"] == did for x in f["devices"]):
            f["devices"] = [x for x in f["devices"] if x["deviceID"] != did]
            ST.call("PUT", f"/rest/config/folders/{f['id']}", f)
        moving({"at": time.time(), "gone": False})
        return {"ok": True, "id": f["id"], "state": "old"}
    if body.get("now"):
        moving(None)
        return dict(share_back(f, did, set(), now=True), ok=True)
    offered = offered_by(did)
    mv = lib.get("romsMove")
    if mv and not mv.get("gone"):
        # while it's being moved, the device still offers the old folder until they take it out of Syncthing: that one
        # mustn't be shared back (the app would put it back where it was). Gone (with the device online), then back = the new one.
        if f["id"] in offered:
            return {"ok": True, "id": f["id"], "state": "old"}
        if device_online(did):
            moving(dict(mv, gone=True))
        return {"ok": True, "id": f["id"], "state": "waiting"}
    res = share_back(f, did, offered)
    if res["state"] == "on" and mv:
        moving(None)
    return dict(res, ok=True)


# ---------------------------------------------------------------- new devices: one Retro Cloud folder
# A device added from now on (devices already set up are left exactly as they are) gets one Retro Cloud folder,
# chosen once: Games\<console> for games, and each console's save folder at a place known before anything is
# installed, so no step has to hunt for where an emulator happens to save. Android devices are set up by the app
# (This device → Set up this device, android/.../SetupActivity.java); a Windows PC by the dashboard page itself, open on
# that PC (pcSetupDialog: the page talks to Syncthing there). Nothing to download or run. Paths are relative to that folder.
SETUP_FILE = os.path.join(DATA, "device-setup.json")   # Syncthing ID -> {"owner","kind","root","name","at","report"}
SETUP_LOCK = threading.Lock()
ANDROID_KINDS = {"phone", "fold", "duo", "tablet"}
# Android: every emulator is told to save into the console's folder (RetroArch once, for every console it runs:
# save folder = Saves, sorted by content folder, so a game in Games/GBA saves in Saves/GBA).
# "~/" = the device's own storage instead: RetroArch's Dolphin core ignores the save folder it's given and always keeps
# its memory cards and Wii saves in RetroArch/saves/dolphin-emu/User (seen on TestEmu2, 5 Dec 2026), so the GameCube
# and Wii folders go there.
ANDROID_SAVES = {
    "gb": "Saves/GB", "gbc": "Saves/GBC", "gba": "Saves/GBA", "nds": "Saves/NDS", "3ds": "Saves/3DS/sdmc", "n64": "Saves/N64",
    "gc": "~/RetroArch/saves/dolphin-emu/User/GC", "wii": "~/RetroArch/saves/dolphin-emu/User/Wii", "ps1": "Saves/PS1", "ps2": "Saves/PS2/memcards",
    "psp": "Saves/PSP/PSP/SAVEDATA", "nes": "Saves/NES", "snes": "Saves/SNES", "smd": "Saves/MD", "sms": "Saves/SMS", "gg": "Saves/GG",
    "wiiu": "Saves/WIIU/mlc01/usr/save", "switch-eden": "Saves/SWITCH",
}
# Files in a save folder that are the emulator's own console settings, not saves: the app tells Syncthing on the device
# to leave them out, so one device's Dolphin never overwrites another's (TestEmu2's Dolphin core replaced the PC's
# SRAM.raw, SYSCONF and system-menu files on 5 Dec 2026). Each device keeps its own.
ANDROID_IGNORES = {
    "gc": ["/SRAM.raw"],
    "wii": ["/fst.bin", "/sys", "/shared2/sys/SYSCONF", "/title/00000001"],
}
# Windows: the save folder each emulator is told to use, set in its own settings (the dashboard page shows which).
# None = an emulator with no such setting (Dolphin, Ryujinx, Xenia): the person opens its own folder from its menu and
# pastes where it is, and the folder goes there instead.
PC_SAVES = {
    "gba": ("Saves/GBA", "retroarch"), "gb": ("Saves/GB", "retroarch"), "gbc": ("Saves/GBC", "retroarch"), "nes": ("Saves/NES", "retroarch"),
    "snes": ("Saves/SNES", "retroarch"), "smd": ("Saves/MD", "retroarch"), "sms": ("Saves/SMS", "retroarch"), "gg": ("Saves/GG", "retroarch"),
    "nds": ("Saves/NDS", "retroarch"), "n64": ("Saves/N64", "retroarch"), "ps1": ("Saves/PS1", "duckstation"), "ps2": ("Saves/PS2", "pcsx2"),
    "wiiu": ("Saves/WIIU/mlc01/usr/save", "cemu"), "3ds": ("Saves/3DS/sdmc", "azahar"), "psp": ("Saves/PSP/PSP/SAVEDATA", "ppsspp"),
    "gc": (None, "dolphin"), "wii": (None, "dolphin"), "switch": (None, "ryujinx"), "x360": (None, "xenia"),
}
# The setting to change in each Windows emulator ({path}: that console's folder; {root}: the Retro Cloud folder).
PC_EMULATORS = [
    {"id": "retroarch", "name": "RetroArch", "consoles": ["gb", "gbc", "gba", "nds", "n64", "nes", "snes", "smd", "sms", "gg"],
     "get": "https://www.retroarch.com/?page=platforms",
     "steps": ["Online Updater → Core Downloader: Gambatte (GB, GBC), mGBA (GBA), melonDS DS (DS), Mupen64Plus-Next (N64), "
               "FCEUmm (NES), Snes9x (SNES), Genesis Plus GX (Mega Drive, Master System, Game Gear)",
               "Settings → Directory → Save Files: {root}\\Saves", "Settings → Saving → Sort Saves into Folders by Content Directory: On",
               "Settings → Saving → Sort Saves into Folders by Core Name: Off",
               "Open games from {root}\\Games\\<console>, so each save lands in Saves\\<console>"]},
    {"id": "duckstation", "name": "DuckStation", "consoles": ["ps1"], "get": "https://www.duckstation.org/",
     "steps": ["Settings → Memory Cards → Memory Card Directory: {path}", "Memory Card 1: Separate Card Per Game (File Title)"]},   # named after the game file, like the handhelds' .srm
    {"id": "pcsx2", "name": "PCSX2", "consoles": ["ps2"], "get": "https://pcsx2.net/downloads",
     "steps": ["Settings → Folders → Memory Cards: {path}"]},
    {"id": "azahar", "name": "Azahar", "consoles": ["3ds"], "get": "https://azahar-emu.org/",
     "steps": ["Emulation → Configure → Storage → Use custom storage location, SDMC directory: {path}"]},
    {"id": "ppsspp", "name": "PPSSPP", "consoles": ["psp"], "get": "https://www.ppsspp.org/download/",
     "steps": ["Settings → System → Memory Stick folder: {root}\\Saves\\PSP"]},
    {"id": "cemu", "name": "Cemu", "consoles": ["wiiu"], "get": "https://cemu.info/",
     "steps": ["Options → General settings → General → MLC path: {root}\\Saves\\WIIU\\mlc01"]},
    {"id": "dolphin", "name": "Dolphin", "consoles": ["gc", "wii"], "get": "https://dolphin-emu.org/download/",
     "steps": ["File → Open User Folder", "GameCube: paste the address of its GC folder below", "Wii: paste the address of its Wii folder below"]},
    {"id": "ryujinx", "name": "Ryujinx", "consoles": ["switch"], "get": "https://ryujinx.app/",
     "steps": ["File → Open Ryujinx Folder, then open bis → user", "Paste that folder's address below"]},
    {"id": "xenia", "name": "Xenia", "consoles": ["x360"], "get": "https://xenia.jp/",
     "steps": ["File → Show content directory", "Paste that folder's address below"]},
]
# What the app's checklist walks through, per emulator. Sent to the app, so it can change without a new APK.
# "guide": what the app's "Set up my emulators" card says over the emulator, one step at a time, worded for what its
# screens really show (seen on a real run, 5 Dec 2026). "guideCheck": a folder the emulator makes once its user folder
# is set ("path", from the Retro Cloud folder); when it appears the card moves past that "step" by itself.
# "fetch": toolbox items the app downloads into the Retro Cloud folder ("to") before opening the emulator, so its
# first-run screens can be pointed at them (ARMSX2 won't go past "Select BIOS" without one; Eden wants its keys and
# firmware). "files" picks only some of an item's files. The app gets them from /api/device/toolbox (see device_toolbox).
ANDROID_EMULATORS = [
    {"id": "retroarch", "name": "RetroArch", "packages": ["com.retroarch.aarch64", "com.retroarch", "com.retroarch.ra32"],
     "consoles": ["gb", "gbc", "gba", "nds", "nes", "snes", "smd", "sms", "gg", "ps1", "n64", "gc", "wii"], "notPlayStore": True,
     "get": "https://www.retroarch.com/?page=platforms",
     # its stable build is made for an older Android, so Google Play Protect warns once while installing it (its newer
     # builds don't, but they no longer take cores from other apps, so Set up RetroArch for me couldn't add them)
     "installNote": "Google Play Protect warns RetroArch was made for an older Android: tap More details, then Install anyway",
     "auto": True,   # the app sets it up itself: its cores (official libretro builds) and its save settings
     # where each core's saves go in Retro Cloud/Saves: "saveFolder" pins a core that plays one console to its folder
     # (so a ROM folder named "psx" or "Genesis" doesn't matter); "saves" lists the folders a core that plays several
     # consoles sorts into by the ROM's folder name, and every name in "folderAliases" for them gets its own override
     "cores": [{"file": "gambatte", "name": "Gambatte", "saves": ["GB", "GBC"]}, {"file": "mgba", "name": "mGBA", "saves": ["GBA", "GB", "GBC"]},
               {"file": "fceumm", "name": "FCEUmm", "saveFolder": "NES"},
               {"file": "snes9x", "name": "Snes9x", "saveFolder": "SNES"}, {"file": "genesis_plus_gx", "name": "Genesis Plus GX", "saves": ["MD", "SMS", "GG"]},
               {"file": "pcsx_rearmed", "name": "PCSX-ReARMed", "saveFolder": "PS1"}, {"file": "mupen64plus_next_gles3", "name": "Mupen64Plus-Next", "saveFolder": "N64"},
               # melonDS DS keeps the same raw save as the melonDS app, as <game>.srm (the DS bridge keeps a .sav twin)
               {"file": "melondsds", "name": "melonDS DS", "saveFolder": "NDS"},
               # the Dolphin core's library name is "dolphin-emu"; its saves stay in RetroArch/saves/dolphin-emu/User
               {"file": "dolphin", "name": "Dolphin", "configName": "dolphin-emu", "ownSaveFolder": True}],
     # other cores someone may pick from RetroArch's own downloader: not installed by the app, but their saves go to the
     # same folders if they are (the libretro library names RetroArch uses for config/<core>/)
     "moreCores": [{"name": "SameBoy", "saves": ["GB", "GBC"]}, {"name": "Gearboy", "saves": ["GB", "GBC"]}, {"name": "TGB Dual", "saves": ["GB", "GBC"]},
                   {"name": "VBA-M", "saves": ["GBA", "GB", "GBC"]}, {"name": "gpSP", "saveFolder": "GBA"},
                   {"name": "Nestopia", "saveFolder": "NES"}, {"name": "Mesen", "saveFolder": "NES"}, {"name": "QuickNES", "saveFolder": "NES"},
                   {"name": "Snes9x 2010", "saveFolder": "SNES"}, {"name": "bsnes", "saveFolder": "SNES"},
                   {"name": "PicoDrive", "saves": ["MD", "SMS", "GG"]}, {"name": "Gearsystem", "saves": ["SMS", "GG"]}, {"name": "SMS Plus GX", "saves": ["SMS", "GG"]},
                   {"name": "Beetle PSX", "saveFolder": "PS1"}, {"name": "Beetle PSX HW", "saveFolder": "PS1"}, {"name": "SwanStation", "saveFolder": "PS1"},
                   {"name": "ParaLLEl N64", "saveFolder": "N64"}, {"name": "melonDS", "saveFolder": "NDS"}],
     "folderAliases": {"GB": ["GB", "gameboy", "Game Boy", "Nintendo Game Boy"], "GBC": ["GBC", "gameboycolor", "Game Boy Color", "Game Boy Colour"],
                       "GBA": ["GBA", "gameboyadvance", "Game Boy Advance"],
                       "MD": ["MD", "SMD", "megadrive", "Mega Drive", "genesis", "Sega Genesis", "Sega Mega Drive"],
                       "SMS": ["SMS", "mastersystem", "Master System", "Sega Master System"], "GG": ["GG", "gamegear", "Game Gear", "Sega Game Gear"]},
     "coreBase": "https://buildbot.libretro.com/nightly/android/latest/",
     # PCSX-ReARMed plays better with a real PS1 BIOS, and melonDS DS uses the DS one when it's there (it has its own
     # otherwise): into RetroArch's system folder (Install my emulators puts them there)
     "fetch": [{"item": "ps1-bios", "to": "~/RetroArch/system", "files": ["scph5500.bin", "scph5501.bin", "scph5502.bin"]},
               {"item": "ds-bios", "to": "~/RetroArch/system", "files": ["bios7.bin", "bios9.bin", "firmware.bin"]}],
     "system": ["https://buildbot.libretro.com/assets/system/Dolphin.zip"],
     # core options it needs: PCSX ReARMed otherwise makes a shared "memory card 2" in the PS1 save folder
     "coreOptions": {"PCSX-ReARMed": {"pcsx_rearmed_memcard2": "none"}},
     "steps": ["Tap Set up RetroArch for me: it installs every core and sets the save folder (close RetroArch first). When RetroArch asks for its storage, tap OK, then Allow",
               "Or by hand: Settings → Directory → Save Files: pick the Retro Cloud/Saves folder",
               "Settings → Saving → Sort Saves into Folders by Content Directory: On, and by Core Name: Off"]},
    {"id": "azahar", "name": "Azahar", "packages": ["io.github.lime3ds.android", "org.azahar_emu.azahar"], "consoles": ["3ds"],
     "get": "https://github.com/azahar-emu/azahar/releases",
     "steps": ["When it first asks for a user folder, pick Retro Cloud/Saves/3DS",
               "Already set up? Tap the folder icon at the top and pick Retro Cloud/Saves/3DS"],
     "guide": ["Tap Get started, then Next",
               "Tap Select User Folder: open Retro Cloud › Saves › 3DS, tap USE THIS FOLDER, Allow, then OK",
               "Tap Applications: open Retro Cloud › Games › 3DS, USE THIS FOLDER, Allow",
               "Tap Next until Continue"],
     "guideCheck": {"path": "Saves/3DS/config", "step": 2}},   # Azahar makes config, log and sdmc in its user folder
    {"id": "ppsspp", "name": "PPSSPP", "packages": ["org.ppsspp.ppsspp", "org.ppsspp.ppssppgold"], "consoles": ["psp"],
     "get": "https://www.ppsspp.org/download/",
     "steps": ["On first start choose Create or Choose a PSP folder and pick Retro Cloud/Saves/PSP",
               "Already set up? Settings → System → Memory Stick folder: Retro Cloud/Saves/PSP"],
     "guide": ["Leave 'Create or Choose a PSP folder' ticked and tap OK",
               "Open Retro Cloud › Saves › PSP, USE THIS FOLDER, Allow",
               "Tap OK ('Already contains PSP data, no data will be changed' is fine)",
               "Tap the Games tab, then Browse…: open Retro Cloud › Games › PSP, USE THIS FOLDER, Allow"],
     "guideCheck": {"path": "Saves/PSP/PSP/SYSTEM", "step": 3}},
    {"id": "armsx2", "name": "ARMSX2", "packages": ["com.armsx2"], "consoles": ["ps2"],
     "get": "https://github.com/ARMSX2/ARMSX2/releases",
     "steps": ["Data folder: pick Retro Cloud/Saves/PS2",
               "Memory card in slot 1: a file card named Mcd001.ps2 (not a folder card)"],
     "fetch": [{"item": "ps2-bios", "to": "BIOS/PS2"}],
     "guide": ["Tap Next",
               "App Data Folder: tap Custom folder (scroll down), turn on All files access if it asks, then open "
               "Retro Cloud › Saves › PS2, USE THIS FOLDER, Allow, and tap Next",
               "Select BIOS: open Retro Cloud › BIOS › PS2 (Retro Cloud put the BIOS there), USE THIS FOLDER, Allow, "
               "then Next",
               "Select ROMs folder: tap Pick ROMs Folder, open Retro Cloud › Games › PS2, USE THIS FOLDER, Allow, "
               "then Next and Let's Go"]},
    {"id": "eden", "name": "Eden", "packages": ["dev.eden.eden_emulator"], "consoles": ["switch-eden"],
     "get": "https://git.eden-emu.dev/eden-emu/eden/releases",
     "steps": ["Settings → Advanced settings → Custom Paths → Save Data Directory: pick Retro Cloud/Saves/SWITCH",
               "Allow All files access when it asks"],
     "fetch": [{"item": "switch-keys", "files": ["prod.keys"], "to": "BIOS/Switch"}, {"item": "switch-firmware", "to": "BIOS/Switch"}],
     "guide": ["Tap Next (permissions)",
               "Tap Keys and pick Retro Cloud › BIOS › Switch › prod.keys (Retro Cloud put it there)",
               "Tap Firmware and pick Retro Cloud › BIOS › Switch › the Switch firmware .zip",
               "Tap Games: open Retro Cloud › Games › SWITCH, USE THIS FOLDER, Allow, OK",
               "Tap Next, then Get started",
               "Tap ⚙ (top right) › Advanced settings › Custom Paths (near the bottom) › Save Data Directory. It asks for "
               "All Files Access: tap Grant Permission and turn it on",
               "Come back (◁): the folder picker opens. Open Retro Cloud › Saves › SWITCH, USE THIS FOLDER, Allow"]},
    {"id": "cemu", "name": "Cemu", "packages": ["info.cemu.cemu"], "consoles": ["wiiu"],
     "get": "https://github.com/SapphireRhodonite/Cemu/releases",
     "steps": ["⋮ › Settings › General settings › Data storage › Choose custom root: pick Retro Cloud/Saves/WIIU",
               "After playing on another device, close and reopen Cemu so it reads the newer save"],
     "guide": ["Tap ⋮ (top right) › Settings › General settings › Data storage",
               "Scroll down, tap Choose custom root: open Retro Cloud › Saves › WIIU, USE THIS FOLDER, Allow "
               "(game saves then sync by themselves)"]},
]
for _e in ANDROID_EMULATORS:   # Install my emulators: each one's installer in the toolbox's Android emulators item
    _e.setdefault("apk", _e["id"] + ".apk")
# A Knulli / Batocera handheld's own game folders (Linux cares about upper and lower case)
KNULLI_DIRS = {"nds": "nds", "gba": "gba", "gbc": "gbc", "gb": "gb", "n64": "n64", "ps1": "psx", "snes": "snes", "nes": "nes",
               "smd": "megadrive", "gg": "gamegear", "sms": "mastersystem", "psp": "psp", "3ds": "3ds", "gc": "gamecube",
               "wii": "wii", "ps2": "ps2", "switch": "switch", "wiiu": "wiiu", "x360": "xbox360"}


def console_dir(sid):
    """A console's folder name inside Games (and Saves): the ROMs folder's own subfolder name, e.g. GBA, NDS, MD."""
    sysc = lib_system(sid)
    return (sysc.get("short") or sysc["id"].upper()) if sysc else sid.upper()


def setup_record(did):
    with SETUP_LOCK:
        return dict(load_json(SETUP_FILE, {}).get(did) or {})


def own_setup(u, did):
    """The device's setup record, only for its owner (an unknown device would otherwise count as the admin's)."""
    rec = setup_record(did)
    if not rec or rec.get("owner") != u["id"] or device_owner(did) != u["id"]:
        raise Refused("That isn't one of your devices")
    return rec


def save_setup(did, **fields):
    with SETUP_LOCK:
        recs = load_json(SETUP_FILE, {})
        recs[did] = dict(recs.get(did) or {}, **fields)
        save_json(SETUP_FILE, recs)
        return recs[did]


def setup_plan(did, kind=None):
    """What a new device needs, for its app or its setup: the hub's ID, its Games folder, and each console's save
    folder with the path it goes on (relative to its Retro Cloud folder; on Android "~/..." is from the device's own
    storage). Only its owner's folders, never anyone else's."""
    rec = setup_record(did)
    owner = device_owner(did)
    kind = kind or rec.get("kind") or "phone"
    android = kind in ANDROID_KINDS
    table = ANDROID_SAVES if android else {k: v[0] for k, v in PC_SAVES.items()}
    lib = next((v for v in (CFG.local.get("libDevices") or {}).values() if v.get("syncthing") == did and v.get("folder")), None)
    on_hub = {f["id"] for f in ST.get("/rest/config/folders")}
    folders = []
    for p in plats(owner):
        rel = table.get(p["id"])
        if p["id"] not in table or p.get("folder") not in on_hub:   # a console they have no cloud folder for yet
            continue
        sysid = "switch" if p["id"] == "switch-eden" else p["id"]
        f = {"platform": p["id"], "id": p["folder"], "label": p.get("label") or p["name"], "name": p["name"],   # the console, not the emulator in the hub's folder name
             "console": console_dir(sysid), "path": rel if android else rel and rel.replace("/", "\\")}
        if not android:
            f["emulator"] = PC_SAVES[p["id"]][1]
            f["find"] = rel is None   # the emulator decides where; the person pastes it
        elif p["id"] in ANDROID_IGNORES:
            f["ignore"] = ANDROID_IGNORES[p["id"]]
        folders.append(f)
    plan = {"hub": hub_id(), "hubName": "Retro Cloud", "device": did, "name": rec.get("name") or (lib or {}).get("name") or did[:7],
            "kind": kind, "root": rec.get("root") or "", "folders": folders,
            "games": {"id": (lib or {}).get("folder") or "", "label": "Retro Cloud ROMs", "path": "Games",
                      "consoles": {sid: rel.strip("/") for sid, rel in ((lib or {}).get("systems") or {}).items()}}}
    plan["emulators"] = ANDROID_EMULATORS if android else PC_EMULATORS
    if android:   # Install my emulators: their installers are the toolbox's Android emulators item (<id>.apk)
        plan["apps"] = "android-apps"
    return plan


def device_register(u, body):
    """POST /api/device/register (the app's key): the app on a new Android device registers it as its signed-in
    person's (the key proves who, so there's no code to type), with the Retro Cloud folder it chose; the hub
    approves it, shares that person's save folders and its own ROMs folder, and returns the plan the app sets up
    Syncthing with. Asking again returns the same plan."""
    did = str(body.get("deviceID") or "").strip().upper()
    if not DEVICE_ID_RE.match(did):
        raise ValueError("That isn't a Syncthing device ID")
    if did == hub_id():
        raise Refused("That's the hub itself")
    kind = body.get("type") if body.get("type") in ANDROID_KINDS else "phone"
    name = re.sub(r"[^\w '&().-]", "", str(body.get("name") or "")).strip()[:40] or did[:7]
    root = str(body.get("root") or "").strip()[:240]
    if not root.startswith("/storage/"):
        raise ValueError("Pick a Retro Cloud folder on the device's storage")
    known = {d["deviceID"] for d in ST.get("/rest/config/devices")}
    # a device in Syncthing with nothing recorded about it was added halfway (see below): it isn't anyone's yet
    if did in known and CFG.device_meta(did) and device_owner(did) != u["id"]:
        raise Refused("That device is already set up for someone else")
    with in_space(u["id"]):
        # every time, not only the first: a first try that broke halfway (Syncthing answering 500 while saving its
        # settings, TestEmu3 on 5 Dec 2026) left the device added with nothing shared and no games folder, and asking
        # again skipped all of it. Each step only adds what's missing, so it's harmless when everything is there.
        on_hub = {f["id"] for f in ST.get("/rest/config/folders")}
        folders = [p["folder"] for p in plats(u["id"]) if p.get("folder") in on_hub and p["id"] in ANDROID_SAVES]
        connect_owned(u["id"], did, {"name": name, "type": kind, "folders": folders})
        save_setup(did, owner=u["id"], kind=kind, root=root, name=name, at=time.time(), via="app")
        ACCOUNTS.log("device", f"{u['name']} set up {name} from the Retro Cloud app", user=u["id"])
        return dict(setup_plan(did, kind), ok=True)


def device_setup_get(u, did):
    """GET /api/device/setup?device= (the app's key): the plan again, for the app's own device only."""
    did = str(did or "").strip().upper()
    own_setup(u, did)
    return setup_plan(did)


def device_report(u, body):
    """POST /api/device/report (the app's key, or a PC's setup.json read by the hub): how each console's set up on
    the device, for the setup check on its page. Only counts as the owner's own device."""
    did = str(body.get("deviceID") or "").strip().upper()
    own_setup(u, did)
    consoles = body.get("consoles") if isinstance(body.get("consoles"), dict) else {}
    clean = {}
    for k, v in list(consoles.items())[:40]:
        if isinstance(v, dict):
            clean[str(k)[:20]] = {x: str(v.get(x))[:300] for x in ("state", "path", "note", "emulator", "last") if v.get(x) is not None}
    report = {"at": time.time(), "consoles": clean, "syncthing": str(body.get("syncthing") or "")[:200],
              "finished": body.get("finished") is True,   # the person said it's set up as they want it: no more checking
              "emulators": {str(k)[:20]: str(v)[:80] for k, v in list((body.get("emulators") or {}).items())[:20]} if isinstance(body.get("emulators"), dict) else {}}
    save_setup(did, report=report)
    return {"ok": True}


def setup_check(did):
    """For the device's page: its Retro Cloud folder and how each console's set up, from the app's (or setup's) last report."""
    rec = setup_record(did)
    if not rec:
        return {"setup": None}
    plan_names = {f["platform"]: f["name"] for f in setup_plan(did).get("folders", [])}
    rep = rec.get("report") or {}
    rows = []
    for pid, name in plan_names.items():
        c = (rep.get("consoles") or {}).get(pid) or {}
        rows.append({"platform": pid, "name": name, "state": c.get("state") or "waiting", "path": c.get("path"), "note": c.get("note"),
                     "emulator": c.get("emulator")})
    return {"setup": {"kind": rec.get("kind"), "root": rec.get("root"), "via": rec.get("via"), "at": rec.get("at"),
                      "reported": rep.get("at"), "syncthing": rep.get("syncthing"), "finished": bool(rep.get("finished")),
                      "consoles": rows}}


def setup_root(body):
    """POST /api/devices/setup-root: a new Windows PC's Retro Cloud folder (e.g. D:\\Retro Cloud), before its setup is
    downloaded. Only for a PC with no setup yet: one already set up keeps its folders as they are."""
    did = str(body.get("deviceID") or "").strip().upper()
    root = str(body.get("root") or "").strip().rstrip("\\/")[:240]
    if not re.match(r"^[A-Za-z]:\\[^<>|\"?*]*$", root + "\\"):
        raise ValueError("Type a folder on the PC, like D:\\Retro Cloud")
    if did not in {d["deviceID"] for d in ST.get("/rest/config/devices")}:
        raise ValueError("Connect the PC first")
    rec = setup_record(did)
    if rec.get("report"):
        raise ValueError("This PC is already set up")
    save_setup(did, owner=device_owner(did), kind="pc", root=root, at=time.time(), via="pc")
    return {"ok": True, "root": root}


def setup_plan_pc(did):
    """GET /api/devices/setup-plan?id=: a new PC's plan, for the dashboard page that sets it up (once its folder is chosen)."""
    rec = setup_record(did)
    if not rec.get("root"):
        raise ValueError("Choose this PC's Retro Cloud folder first")
    return setup_plan(did, "pc")


def setup_report(body):
    """POST /api/devices/setup-report: what the page found on a PC it set up (the same report the Android app sends)."""
    return device_report(REQ.user, body)


SAVE_EXTS = (".sav", ".srm", ".dsv", ".rtc", ".mcd", ".mcr", ".mc", ".ps2", ".gci", ".eep", ".sra", ".fla", ".mpk", ".state")


def note_saves_in_games(did, dc, link):
    """Saves sitting in a device's games folder never sync (the hub only takes the games it sent from there): usually
    an emulator saving next to its games. Said on the owner's problems list; nothing on the device is changed. Only for
    devices set up the new way (one Retro Cloud folder): ones set up before keep working as they are, unremarked."""
    key = f"savesingames:{did}"
    rec = setup_record(dc.get("syncthing") or "")
    if not rec:
        problems.clear(key, "only checked on devices set up with a Retro Cloud folder")
        return
    rep = rec.get("report") or {}
    consoles = (rep.get("consoles") or {}).values()
    if rep.get("finished") or (consoles and all(c.get("state") == "saved" for c in consoles)):
        # set up (every console saves into Retro Cloud, or the person said they're finished): no more looking
        problems.clear(key, "its setup is finished")
        return
    try:
        tree = link._tree()
    except Exception:
        return
    systems = {rel.strip("/").lower() for rel in (dc.get("systems") or {}).values()}
    found = [rel for rel, size in tree if size and rel.lower().endswith(SAVE_EXTS) and rel.split("/")[0].lower() in systems
             and not any(p.startswith(".") for p in rel.split("/"))]
    if found:
        name = dc.get("name", did)
        problems.report(key, f"{len(found)} save{'s are' if len(found) != 1 else ' is'} in the {name}'s games folder "
                             f"(e.g. {found[0]}): {'they' if len(found) != 1 else 'it'} won't sync",
                        owner=dc.get("owner"), device=did,
                        hint="An emulator on it is saving next to its games. Point its save folder at the matching Retro Cloud save folder "
                             "(the Retro Cloud folder check or setup does it on a PC; on Android, This device → Set up this device).")
    else:
        problems.clear(key, "no saves in the games folder now")


GAME_EXTS_EXTRA = (".zip", ".7z", ".iso", ".chd", ".cso", ".rvz", ".wbfs", ".nsp", ".xci", ".cia", ".3ds", ".nds", ".gba", ".gbc", ".gb",
                   ".n64", ".z64", ".v64", ".sfc", ".smc", ".nes", ".md", ".gen", ".sms", ".gg", ".pbp", ".cue")


def note_games_in_saves(fid, owner, files, devices=()):
    """Games offered into a save folder (a save folder pointed at a games folder): the hub only takes saves from it, so
    they're left on the device, but whoever set it up should know. Said on the owner's problems list. Only when a device
    set up the new way shares the folder: setups from before keep working as they are, unremarked."""
    if not any(setup_record(d) for d in devices):
        problems.clear(f"gamesinsaves:{fid}", "only checked on devices set up with a Retro Cloud folder")
        return
    games = [f["rel"] for f in files if (f.get("size") or 0) >= 128 * 1024 and f["rel"].lower().endswith(GAME_EXTS_EXTRA)
             and not any(p.startswith(".") for p in f["rel"].split("/"))]
    key = f"gamesinsaves:{fid}"
    if games:
        problems.report(key, f"{len(games)} game file{'s are' if len(games) != 1 else ' is'} in the {fid.split('@')[0]} save folder on a "
                             f"device (e.g. {games[0]}): that folder looks like it's pointed at a games folder",
                        owner=owner, hint="Games never go into the cloud from a save folder, but its saves may be in the wrong place too: "
                                          "point that save folder at the emulator's save folder (or the Retro Cloud Saves folder), not at the games.")
    else:
        problems.clear(key, "no games in that save folder now")


def device_online(did):
    try:
        return bool(((ST.get("/rest/system/connections") or {}).get("connections") or {}).get(did, {}).get("connected"))
    except Exception:
        return False


DOLPHIN_PLATS = ("gc", "wii")   # RetroArch's Dolphin core on someone's Android device


def dolphin_setup(body):
    """GameCube and Wii on an Android device, through RetroArch's Dolphin core. The core keeps saves just as Dolphin on
    a PC does (GC/<region>/Card A, Wii/title/...), but in a folder it picks itself, so the person adds each folder in
    Syncthing on the device first: this page's folder ID, pointed at the core's GC or Wii folder. As soon as the device
    offers it, the hub shares it back. The hub never offers it first: the app would make it in the wrong place."""
    did = str(body.get("deviceID") or "")
    owner = space()
    folders = {f["id"]: f for f in ST.get("/rest/config/folders")}
    offered = offered_by(did)
    out = {}
    for pid in DOLPHIN_PLATS:
        base = next((p for p in CFG.platforms() if p["id"] == pid), None)
        fid = user_folder(base["folder"], owner) if base else None
        out[pid] = share_back(folders[fid], did, offered) if fid in folders else {"id": fid, "state": "missing"}
    return {"ok": True, "folders": out}


def edit_extra_device(body):
    """A device a bridge reaches (the 3DS): which of its platforms sync."""
    did = body["deviceID"]
    can = [p["folder"] for p, _ in all_plats() if did in p.get("extraDevices", [])]
    on = set(body.get("folders", []))

    label = re.sub(r"[^\w '&().-]", "", str(body.get("label") or "")).strip()[:40]

    def upd(l):
        m = l.setdefault("devices", {}).setdefault(did, {})
        m["off"] = [f for f in can if f not in on]
        if label:   # its name everywhere: the devices list, the ROMs tab, the 3DS's conflicts
            m["label"] = label
            for x in l.get("extraDevices", []):
                if x["id"] == did:
                    x["label"] = label
            if did in l.get("libDevices", {}):
                l["libDevices"][did]["name"] = label
    CFG.update_local(upd)
    return {"ok": True}


def edit_device(body):
    did = body["deviceID"]
    if "folders" in body:
        set_device_folders(did, body["folders"])
    def upd(l):
        m = l.setdefault("devices", {}).setdefault(did, {})
        for k in ("label", "type"):
            if body.get(k):
                m[k] = body[k]
    CFG.update_local(upd)
    if body.get("label"):
        d = ST.get(f"/rest/config/devices/{did}")
        d["name"] = body["label"]
        ST.call("PUT", f"/rest/config/devices/{did}", d)
    return {"ok": True}


def add_platform(body):
    name = body["name"].strip()
    short = (body.get("short") or name[:4]).strip().upper()
    pid = re.sub(r"[^a-z0-9]+", "-", (body.get("id") or short).lower()).strip("-")
    if any(p["id"] == pid for p in CFG.platforms()):
        raise ValueError("A platform with that id already exists")
    folder_name = re.sub(r'[<>:"/\\|?*]', "", body.get("folderName") or name).strip()
    path = os.path.join(CFG.get("nasRoot"), folder_name)
    os.makedirs(path, exist_ok=True)
    fid = f"{pid}-saves"
    exts = [e.strip(". ").lower() for e in (body.get("extensions") or "sav,srm").split(",") if e.strip()]
    my_id = ST.get("/rest/system/status")["myID"]
    devs = [{"deviceID": d} for d in set(body.get("devices", [])) | {my_id}]
    ST.call("PUT", f"/rest/config/folders/{fid}", {"id": fid, "label": name, "path": path.replace("\\", "/"), "type": "sendreceive",
                                                  "devices": devs, "rescanIntervalS": 3600, "fsWatcherEnabled": False,
                                                  "modTimeWindowS": 2})
    plat = {"id": pid, "name": name, "short": short, "folder": fid, "color": body.get("color") or "#7b5ea7",
            "files": [{"re": r"^(?:.*/)?(?P<name>[^/]+)\.(?:" + "|".join(map(re.escape, exts)) + r")$"}]}
    CFG.update_local(lambda l: l.setdefault("platforms", []).append(plat))
    return {"ok": True, "folder": fid, "path": path}


SPACES_FILE = os.path.join(DATA, "spaces.json")   # read by the bridges: everyone's save folders besides the admin's


def write_spaces():
    """Tell the bridges whose folders to look after besides the admin's (they read this file every pass)."""
    adm = admin_id()
    sp = [{"id": u["id"], "root": nas_root(u["id"]).replace("/", chr(92)), "suffix": "@" + u["id"]} for u in people() if u["id"] != adm]
    if load_json(SPACES_FILE, None) != {"spaces": sp}:
        save_json(SPACES_FILE, {"spaces": sp})
    return sp


SAVE_ONLY_NOTE = ("// Retro Cloud: only this console's save files sync here. Anything else beside them on a device "
                  "(the games themselves, pictures, other apps' files) stays on the device")
SAVE_ONLY_DONE = set()   # folders whose ignore list has been checked since the dashboard started


def keep_lines(keep):
    """Syncthing ignore lines that let only these patterns through. A pattern inside a folder needs that folder let
    through too, but nothing else in it: so after the files come the folders, deepest first, each as 'ignore its other
    contents' then 'keep the folder itself' (the first matching line wins)."""
    files, dirs = [], []
    for pat in keep:
        flags = re.match(r"^(?:\(\?[a-z]\))*", pat).group(0)
        parts = pat[len(flags):].strip("/").split("/")
        files.append("!" + pat)
        for depth in range(len(parts) - 1, 0, -1):
            parent = flags + "/" + "/".join(parts[:depth])
            if parent not in dirs:
                dirs.append(parent)
    dirs.sort(key=lambda p: -p.count("/"))
    out = files
    for parent in dirs:
        out += [parent + "/**", "!" + parent]
    return out


def save_only_ignores(plat, fid=None):
    """The hub's ignore list for one person's folder of this platform, or None if the platform has no 'keep' rules.
    A 3DS folder lets through the updates and DLC listed for it in UPD_THROUGH_FILE (updates_through_syncthing); they
    come before the lines that keep the others out, as the first matching line wins."""
    if not plat.get("keep"):
        return None
    lines = [SAVE_ONLY_NOTE]
    if plat["id"] == "3ds":   # updates and DLC stay out of the save folder as before (hub_update_ignores finds them present)
        through = (load_json(UPD_THROUGH_FILE, {}).get(fid) or []) if fid else []
        lines += UPD_HUB_IGNORE[:1] + [f"!(?i)/Nintendo 3DS/*/*/title/{t[:8]}/{t[8:]}" for t in through] + UPD_HUB_IGNORE[1:]
    return lines + keep_lines(plat["keep"]) + ["*"]


def set_ignores(fid, lines):
    """One folder's ignore list on the hub's Syncthing, if it isn't that already. True if it was changed."""
    cur = (ST.get("/rest/db/ignores", folder=fid) or {}).get("ignore") or []
    if cur == lines:
        return False
    ST.call("POST", "/rest/db/ignores?" + urllib.parse.urlencode({"folder": fid}), {"ignore": lines})
    return True


def save_only_folders(uid=None):
    """Other people's platform folders take only save files on the hub's side. Their devices' Syncthing points at
    whatever folder the emulator saves in, often right beside the games, and they shouldn't have to set up ignore
    patterns on each device; the admin's folders are left as they were. Every folder once per start, or one person's
    when they're set up. Returns the folder ids whose list was set or corrected."""
    changed = []
    plats = {p.get("folder"): p for p in CFG.platforms()}
    for f in ST.get("/rest/config/folders"):
        fid = f["id"]
        base = fid.split("@")[0]
        owner = folder_owner(fid)
        if owner == admin_id() or base not in plats or (uid and owner != uid) or (not uid and fid in SAVE_ONLY_DONE):
            continue
        lines = save_only_ignores(plats[base], fid)
        if lines and set_ignores(fid, lines):
            changed.append(fid)
        SAVE_ONLY_DONE.add(fid)
    return changed


def setup_person(uid):
    """Their save folders on the hub and their Syncthing folders, made like the admin's: the same names under
    CloudSaves-Users/<id>, ids ending in @<id>, shared with the hub only until they add devices. Only what's missing
    is made, so it's safe to run again (and runs for everyone when the dashboard starts, after a platform is added).
    Folder names (labels) are the plain platform names: that's the folder name their phone or PC shows."""
    if uid == admin_id():
        return {"ok": True, "made": []}
    if not ACCOUNTS.get(uid):
        raise ValueError("No such person.")
    folders = {f["id"]: f for f in ST.get("/rest/config/folders")}
    my_id = ST.get("/rest/system/status")["myID"]
    made = []
    for plat in CFG.platforms():
        base = folders.get(plat.get("folder"))
        fid = user_folder(plat.get("folder") or "", uid)
        label = (base or {}).get("label") or plat["name"]
        if fid in folders and folders[fid].get("label") != label:   # an older name ("GBA · Riley"): tidied
            ST.call("PUT", f"/rest/config/folders/{fid}", dict(folders[fid], label=label))
        if not base or fid in folders:
            continue
        sep = chr(92) if chr(92) in base["path"] else "/"
        leaf = re.split(r"[\\/]", base["path"].rstrip("/" + chr(92)))[-1]
        path = nas_root(uid).replace("/", sep).replace(chr(92), sep) + sep + leaf
        os.makedirs(path, exist_ok=True)
        f = {k: v for k, v in base.items() if k not in ("id", "label", "path", "devices")}
        f.update(id=fid, label=label, path=path,
                 devices=[{"deviceID": my_id, "introducedBy": "", "encryptionPassword": ""}], paused=False)
        ST.call("PUT", f"/rest/config/folders/{fid}", f)
        made.append(fid)
    readme = os.path.join(nas_root(uid), "README.txt")
    if made or not os.path.exists(readme):
        try:
            write_readme(uid, readme)
        except OSError:   # a note for anyone browsing the hub: never worth failing the setup over
            pass
    write_spaces()
    try:
        save_only_folders(uid)
    except (OSError, ValueError, KeyError, TypeError) as e:   # Syncthing not answering: checked again within the hour
        print(f"save-only ignores for {uid}: {type(e).__name__}: {e}")
    return {"ok": True, "made": made}


def write_readme(uid, path):
    """A note in each person's NAS folder saying what everything in it is (the dashboard keeps it up to date)."""
    name = ACCOUNTS.get(uid)["name"]
    lines = [f"{name}'s saves for Retro Cloud", "",
             "Everything here is looked after by the Retro Cloud dashboard on the hub and synced to their own devices.",
             "Please don't move or rename anything by hand: use the dashboard.", "",
             "One folder per platform, the same names as the admin's in CloudSaves:"]
    lines += ["  " + f["path"].replace(chr(92), "/").rstrip("/").rsplit("/", 1)[-1] for f in ST.get("/rest/config/folders")
              if f["id"].endswith("@" + uid) and not f["id"].startswith("roms-")]
    lines += ["", "  _backups     a copy of a save whenever one is replaced (kept 2 days)",
              "  _conflicts   two different saves of a game, held until they choose one on the dashboard",
              "  _slots       save slots they made on the dashboard",
              "  _rom-inbox   games on their way to each of their phones and PCs (one folder per device)", "",
              "Only save files are taken from their devices: games and anything else beside the saves stay on the device.",
              "A game of theirs reaches the library only when it's backed up from the dashboard.", ""]
    with open(path, "w", encoding="utf-8", newline=chr(13) + chr(10)) as f:   # Windows line ends: opened in Notepad on the PC
        f.write(chr(10).join(lines))



def ensure_platform_folders():
    """A console added to config.json with a "nasFolder" (SNES, PSP...): its save folder on the hub and its Syncthing
    folder on the hub (shared with the hub only, like everyone's: devices are added from the page). Only what's missing
    is made; then setup_person makes everyone else's copy. Each one is labelled with its console's name (an older label,
    the NAS folder's name with the emulator in it, is tidied: only the label changes, never its id or folder)."""
    folders = {f["id"]: f for f in ST.get("/rest/config/folders")}
    my_id = ST.get("/rest/system/status")["myID"]
    made = []
    for plat in CFG.platforms():
        have = folders.get(plat.get("folder"))
        if have and have.get("label") != plat["name"]:
            ST.call("PUT", f"/rest/config/folders/{have['id']}", dict(have, label=plat["name"]))
        if not plat.get("nasFolder") or have:
            continue
        path = CFG.get("nasRoot").rstrip("/" + chr(92)) + "/" + plat["nasFolder"]
        os.makedirs(path, exist_ok=True)
        ST.call("PUT", f"/rest/config/folders/{plat['folder']}", {
            "id": plat["folder"], "label": plat["name"], "path": path, "type": "sendreceive",
            "devices": [{"deviceID": my_id, "introducedBy": "", "encryptionPassword": ""}],
            "rescanIntervalS": 3600, "fsWatcherEnabled": False, "modTimeWindowS": 2})
        made.append(plat["folder"])
    return made


def forget_setup(dids):
    """Drops removed devices' setup records (and their last reports)."""
    with SETUP_LOCK:
        recs = load_json(SETUP_FILE, {})
        gone = [d for d in recs if d in dids]
        for d in gone:
            del recs[d]
        if gone:
            save_json(SETUP_FILE, recs)
    return gone


def prune_setups():
    """Setup records of devices the hub no longer has (removed before removal cleared them)."""
    known = {d["deviceID"] for d in ST.get("/rest/config/devices")}
    with SETUP_LOCK:
        recs = load_json(SETUP_FILE, {})
    return forget_setup({d for d in recs if d not in known})


def setup_people():
    try:
        ensure_platform_folders()
    except Exception as e:   # the hub or Syncthing not ready yet: tried again within the hour
        print(f"new consoles' folders: {type(e).__name__}: {e}")
    try:
        prune_setups()
    except Exception as e:   # Syncthing not ready yet: next hour
        print(f"old setup records: {type(e).__name__}: {e}")
    for u in people():
        try:
            setup_person(u["id"])
        except Exception as e:   # the hub or Syncthing not ready yet: tried again next start
            print(f"setting up {u['id']}: {type(e).__name__}: {e}")


@one_at_a_time
def delete_game(body):
    """Delete every file of one game's save, on all devices. The caller must type the game's name.

    Each file is first copied to the hub backups (kept backupRetentionDays), then removed from the hub cloud
    folder; the hub's Syncthing then deletes it on every device. Both twins go in the same instant, so no
    bridge can recreate one from the other.
    """
    key, typed = body["key"], (body.get("confirm") or "").strip()
    with STATE.lock:
        g = next((x for x in STATE.snapshot.get("games", []) if x["key"] == key), None)
    if not g:
        raise ValueError("That game isn't in the current list - refresh and try again")
    if typed.lower() != g["name"].strip().lower():
        raise ValueError(f"Type the game's name exactly ({g['name']}) to delete it")
    plat = next((p for p in plats(g.get("owner")) if p["id"] == g["platform"]), None)
    if not plat:
        raise ValueError("unknown platform")
    root = folder_path(plat["folder"])
    system = plat.get("backups") or plat.get("short", plat["id"])
    rels = [f["rel"] for f in g["files"]] + [c["rel"] for c in g.get("conflicts", [])]
    paths = [safe_join(root, r) for r in rels]
    # Back everything up before touching anything. Multi-file saves (Switch, Wii, 3DS, 360...) keep their folder
    # layout in one backup folder; single-file saves go in as normal, restorable backups.
    if not plat.get("restore") and (len(rels) > 2 or any("/" in r for r in rels)):
        dest = os.path.join(backup_root(), system, f"{re.sub(r'[^A-Za-z0-9]+', '-', g['name']).strip('-')}~{datetime.now():%Y%m%d-%H%M%S}~deleted")
        for r, p in zip(rels, paths):
            if os.path.isfile(p):
                t = os.path.join(dest, *r.split("/"))
                os.makedirs(os.path.dirname(t), exist_ok=True)
                shutil.copy2(p, t)
    else:
        for p in paths:
            if os.path.isfile(p):
                backup_file(p, system, "deleted")
    removed = 0
    for p in paths:
        try:
            os.remove(p)
            removed += 1
        except FileNotFoundError:
            pass
    who = acting() or {}
    add_event(key, "deleted", f"Save deleted from every device ({removed} file{'' if removed == 1 else 's'}): a backup is kept a week")
    problems.log.info("save deleted: %s (%s, %d files) by %s", g["name"], key, removed, who.get("name") or "someone not signed in")
    # Folders are deliberately left in place, even if now empty: some are structural (DraStic's
    # advanced_drastic/saves is bind-mounted on the handheld) and an empty folder costs nothing.
    gp = os.path.join(game_slot_dir(plat, key), "game.json")
    gm = load_json(gp, None)
    if gm and gm.get("activeMarks"):   # a new save of this game later starts unmarked
        save_json(gp, dict(gm, activeMarks={}))
    with STATE.lock:
        STATE.snapshot_started = time.time()   # a build that's already running saw the game: it mustn't put it back
        STATE.snapshot["games"] = [x for x in STATE.snapshot.get("games", []) if x["key"] != key]
        STATE.snapshot["conflicts"] = [c for c in STATE.snapshot.get("conflicts", []) if c.get("game") != key]
    return {"ok": True, "removed": removed, "syncPending": scan_soon(plat["folder"])}


def rename_game(body):
    key, name = body["key"], body.get("name", "").strip()
    def upd(l):
        names = l.setdefault("names", {})
        if name:
            names[key] = name
        else:
            names.pop(key, None)
    CFG.update_local(upd)
    return {"ok": True}


SWITCH_SYSTEM_RE = re.compile(r"^010000000000[0-9a-f]{4}$")   # Nintendo's own titles: the HOME Menu, applets, system data


def save_role(plat, gk, gkey):
    """'app' for a save that isn't a game's (it's listed apart and not counted), else 'game'.

    What the user said first; otherwise a Switch system save is an app. Either way it keeps syncing like any save.
    """
    said = CFG.local.get("saveRoles", {}).get(gkey)
    if said:
        return said
    if plat["id"] in ("switch", "switch-eden") and SWITCH_SYSTEM_RE.match(gk.lower()):
        return "app"
    return "game"


def set_save_role(body):
    """Mark a save as not a game (listed under apps and system data) or as a game; no role goes back to the default."""
    key, role = body["key"], body.get("role")
    if role not in ("game", "app", None):
        raise ValueError("role is 'game' or 'app'")

    def upd(l):
        r = l.setdefault("saveRoles", {})
        if role:
            r[key] = role
        else:
            r.pop(key, None)
    CFG.update_local(upd)
    return {"ok": True}


# ---------------------------------------------------------------- conflicts and save slots
#
# A conflict is two genuinely different saves of one game. Two kinds end up on the same screen:
#   * "held": a bridge found both sides changed (or two different saves meeting for the first time). It wrote a
#     record to CloudSaves\_conflicts\held and overwrites nothing until the user chooses.
#   * "file": Syncthing itself kept a .sync-conflict copy next to the save (it has already picked the newer one).
# Choosing a version puts it in place and leaves a marker per bridge in CloudSaves\_conflicts\chosen\<bridge>, so
# the bridges copy it to the other formats and devices even when it looks like an older save.
#
# Save slots: every game has 1 active save (the one that syncs) plus up to 3 inactive ones kept in
# CloudSaves\_slots\<platform>\<game>\slot<n>, outside every Syncthing folder. A save only goes into a slot when the
# user puts it there.

MAX_SLOTS = 10   # spare saves per game (the page's MAX_SLOTS matches)


def conf_root():
    return os.path.join(nas_root(), "_conflicts")


def slots_root():
    return os.path.join(nas_root(), "_slots")


def norm_path(p):
    return p.lower().replace("/", "\\")


def path_id(p):
    return hashlib.md5(norm_path(p).encode("utf-8")).hexdigest().upper()


def rel_in(folder, path):
    """The path relative to a Syncthing folder, or None if it isn't inside it."""
    a = norm_path(folder).rstrip("\\") + "\\"
    return path.replace("\\", "/")[len(a):] if norm_path(path).startswith(a) else None


def file_md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest().upper()


def set_hash(files):
    """Hash of a whole-folder save, the same way bridges/hub/threeds_saves.py makes it."""
    h = hashlib.md5()
    for rel in sorted(files):
        h.update(rel.encode("utf-8") + b"\0" + hashlib.md5(files[rel]).hexdigest().encode() + b"\n")
    return h.hexdigest().upper()


def read_dir_files(d):
    out = {}
    for root, _, fs in os.walk(d) if os.path.isdir(d) else []:
        for fn in fs:
            if is_save_tmp(fn) or ".sync-conflict-" in fn:
                continue
            full = os.path.join(root, fn)
            with open(full, "rb") as f:
                out[os.path.relpath(full, d).replace("\\", "/")] = f.read()
    return out


def mark_chosen_dir(plat, d, files=None):
    """mark_chosen for a whole-folder save; files: the save about to be put there (else what's there now)."""
    md5 = set_hash(read_dir_files(d) if files is None else files)
    for b in CFG.get("bridges", []):
        if plat["id"] in b.get("covers", []):
            save_json(os.path.join(conf_root(), "chosen", b["id"], path_id(d) + ".json"), {"path": d, "md5": md5, "at": now_iso()})


def write_dir_files(d, files):
    """Put a whole-folder save (a 3DS game's) in place: every file of the new save goes in first, and only then are
    the files it doesn't have removed. If any step fails (a file stays in use longer than write_save waits, the hub
    drops), the folder is put back as it was, so Syncthing never sends a save that's half old and half new."""
    os.makedirs(d, exist_ok=True)
    extras = []
    for root, _, fs in os.walk(d):
        for fn in fs:
            full = os.path.join(root, fn)
            if os.path.relpath(full, d).replace("\\", "/") not in files:
                extras.append(full)
    old = {rel: read_bytes(os.path.join(d, *rel.split("/"))) for rel in files}
    placed, removed = [], {}
    try:
        for rel, b in files.items():
            write_save(os.path.join(d, *rel.split("/")), b)
            placed.append(rel)
        for full in extras:
            if not os.path.exists(full):
                continue   # a leftover temporary copy that writing the new files used and moved into place
            if is_save_tmp(os.path.basename(full)):
                os.remove(full)
                continue
            data = read_bytes(full)
            if data is None:
                raise OSError(f"{os.path.basename(full)} can't be read, so it isn't removed")
            os.remove(full)
            removed[full] = data
    except OSError:
        for rel in reversed(placed):
            t = os.path.join(d, *rel.split("/"))
            try:
                if old[rel] is not None:
                    write_save(t, old[rel])
                else:
                    os.remove(t)
            except OSError:
                pass
        for full, data in removed.items():
            try:
                write_save(full, data)
            except OSError:
                pass
        raise


def write_private(path, data):
    """A file only the hub keeps (a last-good copy): flushed to disk in full before it takes the old one's place,
    so a power cut can't leave the guard comparing saves with half a file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    replace_when_free(path + ".tmp", path)


def trust_save(fid, path, data=None):
    """The user put this save here on purpose (a restore, a slot, a conflict answer, an upload): it becomes the copy the
    bad-save guard compares later ones with, so a smaller save isn't taken for one cut short and swapped back.
    data: the bytes that were put there (else they're read from the file)."""
    rel = rel_in(folder_path(fid), path)
    if data is None:
        data = read_bytes(path) if rel and os.path.isfile(path) else None
    if data is None or not rel:
        return
    key = f"{fid}|{rel}"
    write_private(lastgood_path(key), data)
    GUARD_SEEN.pop(key, None)
    GUARD_PENDING.pop(key, None)


def mark_chosen(plat, path, data=None):
    """Tell every bridge that pairs this platform: this exact data was chosen by the user, let it win.

    Called with the data BEFORE the save is put in place: a marker only counts while the file holds exactly that
    data, so it's harmless until then, and a bridge looking in the moment after the save lands already finds it (it
    would otherwise take an older save put back on purpose for a stale one, and undo it)."""
    md5 = hashlib.md5(data).hexdigest().upper() if data is not None else file_md5(path)
    for b in CFG.get("bridges", []):
        if plat["id"] in b.get("covers", []):
            save_json(os.path.join(conf_root(), "chosen", b["id"], path_id(path) + ".json"),
                      {"path": path, "md5": md5, "at": now_iso()})


def prune_markers(days=2):
    root = os.path.join(conf_root(), "chosen")
    cutoff = time.time() - days * 86400
    for d, _, fs in os.walk(root) if os.path.isdir(root) else []:
        for fn in fs:
            fp = os.path.join(d, fn)
            try:
                if fn.endswith(".json") and os.path.getmtime(fp) < cutoff:
                    os.remove(fp)
            except OSError:
                pass


SAVE_BUSY_TRIES, SAVE_BUSY_WAIT = 12, 0.5   # a save Syncthing or a bridge is reading can't be replaced for a moment


def save_tmp(path):
    """Where a save is written before it's swapped in: beside it, under a name Syncthing treats as its own temporary
    file (so it's never synced, even for the moment it's there) and the bridges skip ("restore-tmp")."""
    return os.path.join(os.path.dirname(path), "~syncthing~" + os.path.basename(path) + ".restore-tmp")


def is_save_tmp(fn):
    return fn.startswith(("~syncthing~", ".syncthing.")) or fn.endswith((".bridge-tmp", ".restore-tmp"))


def write_save(path, data):
    """Put a save in place as the newest version, so Syncthing sends it to every device.

    Written beside the save (flushed to disk in full), then swapped in. On Windows and the hub the swap is refused
    while another program has the save open (Syncthing hashing it, a bridge reading it, just after a game saved), so
    it's tried again for a few seconds. If it still can't go in, the temporary copy is removed and the error is
    raised: the save is untouched. The temporary copy's name starts with "~syncthing~", which Syncthing never sends
    anywhere (it takes it for one of its own), and the bridges skip it too.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = save_tmp(path)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    for attempt in range(SAVE_BUSY_TRIES):
        try:
            os.replace(tmp, path)
            break
        except OSError:
            if attempt == SAVE_BUSY_TRIES - 1:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(SAVE_BUSY_WAIT)
    os.utime(path, None)
    if read_bytes(path) != data:   # read back: what's there now is what every device is about to get
        raise OSError(f"{os.path.basename(path)} didn't read back the same after it was written (the hub dropped part "
                      "of it?): try again")


def backup_bytes(system, name, data, tag):
    d = os.path.join(backup_root(), system)
    os.makedirs(d, exist_ok=True)
    stem, ext = os.path.splitext(name)
    stem = CONFLICT_RE.sub("", stem)
    ts = f"{datetime.now():%Y%m%d-%H%M%S}"
    dest = os.path.join(d, f"{stem}~{ts}~{tag}{ext}")
    n = 2
    while os.path.exists(dest):
        dest = os.path.join(d, f"{stem}~{ts}~{tag}-{n}{ext}")
        n += 1
    put_backup(dest, data)
    return dest


G3_CHARS = {0x00: " ", 0xAB: "!", 0xAC: "?", 0xAD: ".", 0xAE: "-", 0xB4: "'", 0xB8: ",", 0xBA: "/"}
G3_CHARS.update({0xBB + i: chr(65 + i) for i in range(26)})
G3_CHARS.update({0xD5 + i: chr(97 + i) for i in range(26)})
G3_CHARS.update({0xA1 + i: chr(48 + i) for i in range(10)})


def gen3_details(b):
    """Trainer name, play time and save number from a Pokemon GBA save - tells versions apart better than size."""
    if not b or len(b) < 0x1C000:
        return None
    best = None
    for slot in (0, 0xE000):
        n, idx, sec0 = 0, None, None
        for i in range(14):
            o = slot + i * 0x1000
            if struct.unpack_from("<I", b, o + 0xFF8)[0] != 0x08012025:
                continue
            n += 1
            idx = struct.unpack_from("<I", b, o + 0xFFC)[0]
            if struct.unpack_from("<H", b, o + 0xFF4)[0] == 0:
                sec0 = o
        if n == 14 and sec0 is not None and (best is None or idx > best[0]):
            best = (idx, sec0)
    if not best:
        return None
    o = best[1]
    name = ""
    for c in b[o:o + 7]:
        if c == 0xFF:
            break
        name += G3_CHARS.get(c, "")
    return {"trainer": name.strip() or None, "playTime": f"{struct.unpack_from('<H', b, o + 0x0E)[0]} h {b[o + 0x10]:02d} m", "saveNo": best[0]}


def save_details(plat, data):
    return gen3_details(data) if plat.get("progress") == "gen3" and data else None


def read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def held_inside(rec, fpath):
    """A held conflict's versions may only be this game's own save files (inside its own save folder) and copies kept in
    this person's own held folder: a record pointing anywhere else (another person's folder) is never read or written."""
    for v in rec.get("versions") or []:
        if v.get("path") and rel_in(os.path.normpath(fpath), os.path.normpath(str(v["path"]))) is None:   # ".." resolved first
            raise ValueError("That conflict points outside this game's save folder, so it's left alone - ask the admin")
        if v.get("copy") and (os.path.basename(str(v["copy"])) != v["copy"] or str(v["copy"]).startswith(".")):
            raise ValueError("That conflict's kept copy isn't in your conflicts folder, so it's left alone - ask the admin")


def held_version_bytes(rec, v):
    return read_bytes(os.path.join(conf_root(), "held", v["copy"]) if v.get("copy") else v["path"])


def game_slug(gkey):
    name = re.sub(r"[^A-Za-z0-9]+", "-", gkey.split(":", 1)[-1]).strip("-")[:40] or "game"
    return f"{name}-{hashlib.md5(gkey.encode('utf-8')).hexdigest()[:8]}"


def game_slot_dir(plat, gkey):
    return os.path.join(slots_root(), plat["id"], game_slug(gkey))


def list_slots(gdir):
    out = []
    for n in range(1, MAX_SLOTS + 1):
        meta = load_json(os.path.join(gdir, f"slot{n}", "slot.json"), None)
        if meta:
            out.append({"n": n, "name": meta.get("name") or f"Slot {n}", "device": meta.get("device"), "deviceLabel": meta.get("deviceLabel"),
                        "saved": meta.get("saved"), "created": meta.get("created"), "size": meta.get("size"),
                        "files": meta.get("files", []), "details": meta.get("details"), "marks": meta.get("marks") or {}})
    return out


HELD_SEEN_FILE = os.path.join(DATA, "conflicts-seen.json")


def note_new_conflicts(games):
    """A conflict seen for the first time goes in its game's history, and so does its end."""
    # "<game key>|<conflict id>" -> {"at", "game", "v": 2}. The game key carries its owner, so two people's conflicts
    # over a same-named game (the same id) are each announced and settled in their own game's history.
    seen = load_json(HELD_SEEN_FILE, {})
    live = {}
    for g in games:
        for c in g.get("conflict", []):
            k = f"{g['key']}|{c['id']}"
            old = seen.get(k)
            if old is None:   # remembered before conflicts were kept per game: only if it was this game's (or unknown)
                was = seen.get(c["id"])
                if was is not None and (not isinstance(was, dict) or was.get("game") == g["key"]):
                    old = was
            live[k] = dict(old, v=2) if isinstance(old, dict) else {"at": old or now_iso(), "game": g["key"], "v": 2}
            if old is None:
                labels = " and ".join(v.get("label") or "another copy" for v in c.get("versions", [])[:3])
                if c.get("reason"):
                    add_event(g["key"], "guard", f"A broken copy was held back by the bridge: {c['reason']}. Nothing was overwritten.")
                else:
                    add_event(g["key"], "conflict", f"Two different saves met ({labels}). Both were kept; nothing is overwritten until you choose.")
    if not os.path.isdir(os.path.join(conf_root(), "held")):
        # the hub can't be read just now (or no bridge has held anything yet): that doesn't mean the conflicts are
        # over, so none is marked settled, but the ones just announced are remembered so they aren't announced again
        if live.keys() - seen.keys():
            save_json(HELD_SEEN_FILE, dict(seen, **live))
        return
    for cid, old in seen.items():
        if cid not in live and isinstance(old, dict) and old.get("game") and old.get("v") == 2:
            add_event(old["game"], "settled", "Conflict sorted out: every device has the same save again.")
    if live.keys() != seen.keys():
        save_json(HELD_SEEN_FILE, live)


def credited_device(g, f):
    """The device a game's file is credited to. Syncthing names the last device that wrote the file, which for a twin
    is often one that only stored the copy it was given (the handheld storing again the .dsv the DS bridge made from the
    3DS's save); when the file is the game's latest save, it's the device the game's save is credited to."""
    lt = g.get("latest") or {}
    if f and lt.get("by") and same_moment(f.get("modified"), lt.get("fileTouched")):
        return lt["by"]
    return (f or {}).get("by")


def attach_conflicts_and_slots(games, platforms, extra_ids, hub=None):
    """Add each game's conflicts (both kinds) and save slots to the snapshot."""
    pconf = {p["id"]: p for p in plats()}
    fpaths = {p["folder"]: p["path"] for p in platforms}
    owner = {}
    for g in games:
        fid = pconf[g["platform"]]["folder"]
        g["conflict"], g["slots"] = [], []
        for f in g["files"]:
            owner[(fid, f["rel"].lower())] = g

    def carriers(f):
        return [x["device"] for x in (f["devices"] if f else []) if x["status"] != "none" and x["device"] not in extra_ids]

    hdir = os.path.join(conf_root(), "held")
    for fn in sorted(os.listdir(hdir)) if os.path.isdir(hdir) else []:
        if not fn.endswith(".json"):
            continue
        rec = load_json(os.path.join(hdir, fn), None)
        if not rec or rec.get("folder") not in fpaths:
            continue
        g, vers = None, []
        for v in rec.get("versions", []):
            rel = rel_in(fpaths[rec["folder"]], v["path"])
            gg = owner.get((rec["folder"], (rel or "").lower()))
            if gg is None and v.get("dir") and rel:   # a whole-folder save: the game that owns files inside it,
                d = rel.lower().rstrip("/")            # or beside it when the folder is empty (3DS: data/00000001.metadata)
                for pre in (d + "/", d.rsplit("/", 1)[0] + "/" if "/" in d else None):
                    gg = gg or next((og for (ofid, orel), og in owner.items() if pre and ofid == rec["folder"] and orel.startswith(pre)), None)
            g = g or gg
            f = next((x for x in gg["files"] if x["rel"] == rel), None) if gg else None
            vers.append({"vid": v["vid"], "label": v.get("label"), "device": v.get("device") or (credited_device(gg, f) if gg else None),
                         "modified": v.get("modified"), "size": v.get("size"), "rel": rel,
                         "on": [v["device"]] if v.get("device") else carriers(f), "progress": v.get("progress")})
        if g:
            plat = pconf[g["platform"]]
            for v, raw in zip(vers, rec.get("versions", [])):
                v["details"] = save_details(plat, held_version_bytes(rec, raw)) if plat.get("progress") and not raw.get("dir") else None
            g["conflict"].append({"id": rec["id"], "kind": "held", "since": rec.get("created"), "versions": vers,
                                  "reason": rec.get("reason")})

    for g in games:
        plat = pconf[g["platform"]]
        fid = plat["folder"]
        groups = {}
        for c in g.get("conflicts", []):
            groups.setdefault(c["original"], []).append(c)
        for orig, cs in groups.items():
            f = next((x for x in g["files"] if x["rel"] == orig), None)
            vers = []
            if f:
                vers.append({"vid": orig, "label": "Current save", "device": credited_device(g, f), "modified": f["modified"], "size": f["size"],
                             "rel": orig, "on": carriers(f)})
            for c in cs:
                bridge = c["by"] == "BRIDGE0"
                vers.append({"vid": c["rel"], "label": "Kept by a bridge" if bridge else "Other version", "device": None if bridge else c["by"],
                             "modified": c["modified"], "size": c["size"], "rel": c["rel"], "on": []})
            if plat.get("progress"):
                for v in vers:
                    v["details"] = save_details(plat, read_bytes(os.path.join(fpaths[fid], *v["rel"].split("/"))))
            g["conflict"].append({"id": f"file|{fid}|{orig}", "kind": "file", "versions": vers})
        if any(c["kind"] == "held" for c in g["conflict"]):
            holders = {d for c in g["conflict"] if c["kind"] == "held" for v in c["versions"] for d in v["on"]}
            for d, st in g["deviceStatus"].items():
                if d == hub:
                    continue   # the hub stores every version; it doesn't play
                g["deviceStatus"][d] = "held" if d in holders or st == "held" else ("waits" if st != "none" else "none")
            g["upToDate"] = False

    for p in platforms:
        pdir = os.path.join(slots_root(), p["id"])
        if not os.path.isdir(pdir):
            continue
        present = set(os.listdir(pdir))
        for g in games:
            if g["platform"] == p["id"] and game_slug(g["key"]) in present:
                gdir = os.path.join(pdir, game_slug(g["key"]))
                g["slots"] = list_slots(gdir)
                gmeta = load_json(os.path.join(gdir, "game.json"), {})
                g["activeName"], g["activeMarks"] = gmeta.get("activeName"), gmeta.get("activeMarks") or {}

    return [{"game": g["key"], "gameName": g["name"], "platform": g["platform"], "kind": c["kind"],
             "devices": [v["device"] for v in c["versions"]], "dates": [v["modified"] for v in c["versions"]]}
            for g in games for c in g["conflict"]]


def snapshot_game(key):
    with STATE.lock:
        g = next((x for x in STATE.snapshot.get("games", []) if x["key"] == key), None)
    if not g:
        raise ValueError("That game isn't in the current list - refresh and try again")
    return g, next(p for p in plats(g.get("owner")) if p["id"] == g["platform"])


def free_slot(gdir, wanted=None):
    if wanted:
        n = int(wanted)
        if not 1 <= n <= MAX_SLOTS:
            raise ValueError("slot must be 1-3")
        return n
    for n in range(1, MAX_SLOTS + 1):
        if not os.path.exists(os.path.join(gdir, f"slot{n}", "slot.json")):
            return n
    raise ValueError("All 3 save slots are full - choose which one to replace")


def write_slot(plat, g, n, files, name, device=None, device_label=None, saved=None, replace=False, marks=None):
    """files: {rel: bytes}. Writes the slot next to the old one and swaps it in, so a failure never loses either."""
    gdir = game_slot_dir(plat, g["key"])
    final = os.path.join(gdir, f"slot{n}")
    if os.path.exists(os.path.join(final, "slot.json")) and not replace:
        raise ValueError(f"Slot {n} already holds a save - choose to replace it")
    new = final + ".new"
    shutil.rmtree(new, ignore_errors=True)
    for rel, data in files.items():
        t = safe_join(os.path.join(new, "files"), rel)
        os.makedirs(os.path.dirname(t), exist_ok=True)
        with open(t, "wb") as f:
            f.write(data)
    data0 = next(iter(files.values()), None)
    save_json(os.path.join(new, "slot.json"), {"name": name or f"Slot {n}", "device": device, "deviceLabel": device_label,
                                               "saved": saved, "created": now_iso(), "files": sorted(files),
                                               "size": sum(len(b) for b in files.values()), "details": save_details(plat, data0),
                                               "marks": marks or {}})
    save_json(os.path.join(gdir, "game.json"), dict(load_json(os.path.join(gdir, "game.json"), {}), key=g["key"], name=g["name"]))
    if os.path.exists(final):
        old = final + ".old"
        shutil.rmtree(old, ignore_errors=True)
        os.replace(final, old)
        try:
            os.replace(new, final)
        except OSError:
            os.replace(old, final)   # the old slot back where the page looks for it, rather than left as slotN.old
            raise
        # the slot it replaced goes into the backups (kept like any other), never just deleted
        keep = os.path.join(backup_root(), "slots", f"{re.sub(r'[^A-Za-z0-9]+', '-', g['name']).strip('-')}-slot{n}~{datetime.now():%Y%m%d-%H%M%S}~replaced")
        try:
            os.makedirs(os.path.dirname(keep), exist_ok=True)
            shutil.move(old, keep)
        except OSError:
            pass   # the backups can't be reached: the old slot stays beside the new one as slotN.old
        else:
            shutil.rmtree(old, ignore_errors=True)
    else:
        os.replace(new, final)


def read_slot(gdir, n):
    sdir = os.path.join(gdir, f"slot{n}")
    meta = load_json(os.path.join(sdir, "slot.json"), None)
    if not meta:
        raise ValueError(f"Slot {n} is empty")
    return meta, {rel: read_bytes(safe_join(os.path.join(sdir, "files"), rel)) for rel in meta.get("files", [])}


def active_files(fpath, g):
    out = {}
    for f in g["files"]:
        b = read_bytes(safe_join(fpath, f["rel"]))
        if b is not None:
            out[f["rel"]] = b
    return out


AFTER_CHANGE_WAIT = 4   # seconds between asking Syncthing to send a change and refreshing the page's list


def after_change(fid):
    """Syncthing is asked to send the change, then the page's list is refreshed. True while it's still waiting to go
    out (see scan_soon)."""
    def refresh():
        time.sleep(AFTER_CHANGE_WAIT)
        try:
            refresh_now()
        except Exception:
            pass
    return scan_soon(fid, refresh)


def marks_moved(plat, g, was, win, slots):
    """After a conflict is settled: a Completed / 100% mark stays with the save it was on. If the save that was active
    (was) lost, the new active save starts unmarked, and the mark goes with the old one into its slot (if it was kept)."""
    if not g or was is None or was == win:
        return
    gdir = game_slot_dir(plat, g["key"])
    gp = os.path.join(gdir, "game.json")
    gm = load_json(gp, {})
    marks = gm.get("activeMarks") or {}
    if not marks:
        return
    if was in slots:
        mp = os.path.join(gdir, f"slot{slots[was]}", "slot.json")
        meta = load_json(mp, None)
        if meta is not None:
            save_json(mp, dict(meta, marks=marks))
    save_json(gp, dict(gm, activeMarks={}))


def active_replaced(plat, rel):
    """The active save was replaced with something else (a restored backup, an upload): its mark was for the old one."""
    owner = space()
    with STATE.lock:
        g = next((x for x in STATE.snapshot.get("games", []) if x.get("platform") == plat["id"] and x.get("owner", admin_id()) == owner
                  and any(f.get("rel") == rel for f in x.get("files", []))), None)
    if not g:
        return
    gp = os.path.join(game_slot_dir(plat, g["key"]), "game.json")
    gm = load_json(gp, None)
    if gm and gm.get("activeMarks"):
        save_json(gp, dict(gm, activeMarks={}))


@one_at_a_time
def choose_conflict(body):
    """Settle a conflict: one version becomes the save everywhere; each other one is deleted (2-day backup) or kept
    in a save slot. body: {game, id, choose, others: {vid: "delete" | "slot"}, names: {vid: str}, slotFor: {vid: n}}"""
    g, plat = snapshot_game(body["game"])
    conf = next((c for c in g.get("conflict", []) if c["id"] == body["id"]), None)
    if not conf:
        raise ValueError("That conflict is already settled - refresh")
    fpath = folder_path(plat["folder"])
    system = plat.get("backups") or plat.get("short", plat["id"])
    vids = [v["vid"] for v in conf["versions"]]
    win = body.get("choose")
    if win not in vids:
        raise ValueError("choose one of the versions")
    others, names, slot_for = body.get("others") or {}, body.get("names") or {}, body.get("slotFor") or {}

    if conf["kind"] == "held":
        rec = load_json(os.path.join(conf_root(), "held", conf["id"] + ".json"), None)
        if not rec:
            raise ValueError("That conflict is already settled - refresh")
        held_inside(rec, fpath)
        raw = {v["vid"]: v for v in rec["versions"]}
        if any(v.get("dir") for v in raw.values()):
            return choose_dir_conflict(g, plat, conf, rec, raw, win, others, names, fpath, system)
        data = {vid: held_version_bytes(rec, raw[vid]) for vid in vids}
        target = {vid: raw[vid]["path"] for vid in vids}
    else:
        data = {vid: read_bytes(safe_join(fpath, vid)) for vid in vids}
        orig = conf["id"].split("|", 2)[2]
        target = {vid: safe_join(fpath, orig) for vid in vids}
    if any(b is None for b in data.values()):
        # A Syncthing conflict copy that's gone was settled meanwhile (a stale one is moved to the backups by the
        # scan, a device may have removed it): the page was showing an older look.
        if conf["kind"] != "held" and any(not os.path.exists(safe_join(fpath, vid)) for vid in vids):
            STATE.wake.set()
            raise ValueError("That conflict is already settled (the other copy is gone - an old save already in the backups is "
                             "moved there by itself) - refresh")
        raise ValueError("One of the versions can't be read right now (storage busy?) - try again")
    info = {v["vid"]: v for v in conf["versions"]}
    gdir = game_slot_dir(plat, g["key"])
    taken = set()
    try:
        active_now = list(active_files(fpath, g).values())
    except (OSError, ValueError, KeyError):
        active_now = []
    was = next((vid for vid in vids if data[vid] in active_now), None)
    slots = {}
    for vid in vids:   # losers first, before anything is overwritten
        if vid == win:
            continue
        v = info[vid]
        rel = rel_in(fpath, target[vid]) or v["rel"]
        rel = CONFLICT_RE.sub("", rel)
        if others.get(vid) == "slot":
            n = int(slot_for.get(vid) or 0) or next((k for k in range(1, MAX_SLOTS + 1) if k not in taken
                                                    and not os.path.exists(os.path.join(gdir, f"slot{k}", "slot.json"))), None)
            if not n:
                raise ValueError("All 3 save slots are full - choose which one to replace")
            taken.add(n)
            slots[vid] = n
            write_slot(plat, g, n, {rel: data[vid]}, names.get(vid) or f"{v.get('label') or 'Save'} from {v.get('modified', '')[:10]}",
                       device=v.get("device"), device_label=v.get("label"), saved=v.get("modified"), replace=True)
        else:
            backup_bytes(system, os.path.basename(rel), data[vid], "not-chosen")
    marks_moved(plat, g, was, win, slots)
    # the winner goes in place (if it isn't already) and is marked chosen for the bridges
    t = target[win]
    mark_chosen(plat, t, data[win])
    if read_bytes(t) != data[win]:
        if os.path.exists(t):
            backup_file(t, system, "replaced")
        write_save(t, data[win])
    trust_save(plat["folder"], t, data[win])
    if conf["kind"] == "held":
        hdir = os.path.join(conf_root(), "held")
        for fn in os.listdir(hdir):
            if fn == conf["id"] + ".json" or fn.startswith(conf["id"] + "."):
                try:
                    os.remove(os.path.join(hdir, fn))
                except OSError:
                    pass
    else:
        for vid in vids:
            if CONFLICT_RE.search(vid):
                try:
                    os.remove(safe_join(fpath, vid))
                except OSError:
                    pass
    return {"ok": True, "syncPending": after_change(plat["folder"])}


def choose_dir_conflict(g, plat, conf, rec, raw, win, others, names, fpath, system):
    """A conflict between two whole-folder saves (3DS games). Each version is a zip the bridge kept."""
    import io
    import zipfile

    def unzip(vid):
        with open(os.path.join(conf_root(), "held", raw[vid]["copy"]), "rb") as f:
            with zipfile.ZipFile(io.BytesIO(f.read())) as z:
                return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
    sets = {vid: unzip(vid) for vid in raw}
    target = raw[win]["path"]
    folder_rel = rel_in(fpath, target)
    gdir = game_slot_dir(plat, g["key"])
    taken = set()
    try:
        current = read_dir_files(target)
    except OSError:
        current = None
    was = next((vid for vid in raw if current and sets[vid] == current), None)
    slots = {}
    for vid, v in raw.items():
        if vid == win:
            continue
        files = {f"{folder_rel}/{k}": b for k, b in sets[vid].items()}
        if others.get(vid) == "slot":
            n = next((k for k in range(1, MAX_SLOTS + 1) if k not in taken and not os.path.exists(os.path.join(gdir, f"slot{k}", "slot.json"))), None)
            if not n:
                raise ValueError("All 3 save slots are full - choose which one to replace")
            taken.add(n)
            slots[vid] = n
            write_slot(plat, g, n, files, names.get(vid) or f"{v.get('label') or 'Save'} from {(v.get('modified') or '')[:10]}",
                       device=v.get("device"), device_label=v.get("label"), saved=v.get("modified"), replace=True)
        else:
            zp = os.path.join(backup_root(), system)
            os.makedirs(zp, exist_ok=True)
            import zipfile as zf
            with zf.ZipFile(os.path.join(zp, f"{re.sub(r'[^A-Za-z0-9]+', '-', g['name']).strip('-')}~{datetime.now():%Y%m%d-%H%M%S}~not-chosen.zip"), "w") as z:
                for k, b in sets[vid].items():
                    z.writestr(k, b)
    if read_dir_files(target) != sets[win]:
        # what's in the folder right now goes into the backups first: it may be newer than either held version (an
        # emulator kept saving while the conflict waited), and Syncthing's conflict copies in there go too
        kept = {}
        for root, _, fs in os.walk(target):
            for fn in fs:
                full = os.path.join(root, fn)
                try:
                    kept[os.path.relpath(full, target).replace("\\", "/")] = read_bytes(full)
                except OSError:
                    pass
        if kept and kept != sets[win]:
            zp = os.path.join(backup_root(), system)
            os.makedirs(zp, exist_ok=True)
            import zipfile as zf
            with zf.ZipFile(os.path.join(zp, f"{re.sub(r'[^A-Za-z0-9]+', '-', g['name']).strip('-')}~{datetime.now():%Y%m%d-%H%M%S}~replaced.zip"), "w") as z:
                for k, b in kept.items():
                    if b is not None:
                        z.writestr(k, b)
        mark_chosen_dir(plat, target, sets[win])
        write_dir_files(target, sets[win])
        for rel, b in sets[win].items():   # your choice: what the bad-save guard compares later copies with
            trust_save(plat["folder"], os.path.join(target, *rel.split("/")), b)
    mark_chosen_dir(plat, target)
    hdir = os.path.join(conf_root(), "held")
    for fn in os.listdir(hdir):
        if fn == conf["id"] + ".json" or fn.startswith(conf["id"] + "."):
            try:
                os.remove(os.path.join(hdir, fn))
            except OSError:
                pass
    return {"ok": True, "syncPending": after_change(plat["folder"])}


@one_at_a_time
def slot_store(body):
    """Copy the active save into a slot (it keeps syncing as the active one)."""
    g, plat = snapshot_game(body["key"])
    fpath = folder_path(plat["folder"])
    gdir = game_slot_dir(plat, g["key"])
    n = free_slot(gdir, body.get("slot"))
    files = active_files(fpath, g)
    if not files:
        raise ValueError("No save to copy")
    write_slot(plat, g, n, files, (body.get("name") or "").strip() or f"Copy from {datetime.now():%d %b %H:%M}",
               device=g["latest"].get("by"), saved=g["latest"].get("modified"), replace=bool(body.get("replace")),
               marks=load_json(os.path.join(gdir, "game.json"), {}).get("activeMarks"))
    add_event(g["key"], "slot", f"Copied the save into slot {n}")
    return {"ok": True, "slot": n}


@one_at_a_time
def slot_activate(body):
    """Swap a slot with the active save: the slot's save goes to every device, the active one takes its place."""
    g, plat = snapshot_game(body["key"])
    if any(c["kind"] == "held" for c in g.get("conflict", [])):
        raise ValueError("Settle this game's conflict first")
    n = int(body["slot"])
    fpath = folder_path(plat["folder"])
    system = plat.get("backups") or plat.get("short", plat["id"])
    gdir = game_slot_dir(plat, g["key"])
    meta, incoming = read_slot(gdir, n)
    if any(b is None for b in incoming.values()):
        raise ValueError("The slot can't be read right now - try again")
    current = active_files(fpath, g)
    gmeta = load_json(os.path.join(gdir, "game.json"), {})
    # 0. the slot's save is copied to the backups first: if anything below fails half way, it isn't lost
    stamp, k = f"{datetime.now():%Y%m%d-%H%M%S}", 1
    keep = os.path.join(backup_root(), system, f"{game_slug(g['key'])}-slot{n}~{stamp}~before-switch")
    while os.path.exists(keep):   # twice in one second: never over the first copy
        k += 1
        keep = os.path.join(backup_root(), system, f"{game_slug(g['key'])}-slot{n}~{stamp}-{k}~before-switch")
    shutil.copytree(os.path.join(gdir, f"slot{n}"), keep)
    placed = []

    def put_back():
        # A step below failed: the active save goes back exactly as it was, so the switch either happens whole or not
        # at all (the slot is only rewritten after the slot's save is in place). Returns the files that couldn't be
        # put back (empty: nothing was changed).
        stuck = []
        for rel in reversed(placed):
            t = safe_join(fpath, rel)
            try:
                if rel in current:
                    write_save(t, current[rel])
                else:
                    os.remove(t)
            except OSError:
                stuck.append(rel)
        return stuck

    def failed(what, e):
        stuck = put_back()
        if not stuck:
            return ValueError(f"{what} - nothing was changed, try again in a moment")
        return ValueError(f"{what}, and {', '.join(stuck)} couldn't be put back as it was: the slot's save is in its place "
                          f"there. The save you were using is safe in the backups ({os.path.basename(keep)} has the slot's, "
                          "and the before-slot-switch copies have yours) - try again in a moment")

    # 1. the slot's save into place first. Until every file of it is in, nothing else has changed. Each is marked
    # chosen before it goes in, so the bridges carry it to every format and device (it may be an older save).
    try:
        for rel, b in incoming.items():
            t = safe_join(fpath, rel)
            if os.path.exists(t):
                backup_file(t, system, "before-slot-switch")
            mark_chosen(plat, t, b)
            write_save(t, b)
            placed.append(rel)
    except OSError as e:
        raise failed("The save is in use right now (it may still be syncing from a device)", e) from e
    # 2. only then the save that was active goes into the slot (written beside the old slot, then swapped in)
    try:
        write_slot(plat, g, n, current, gmeta.get("activeName") or f"Was active until {datetime.now():%d %b %H:%M}",
                   device=g["latest"].get("by"), saved=g["latest"].get("modified"), replace=True, marks=gmeta.get("activeMarks"))
    except OSError as e:
        raise failed("The current save couldn't be stored in the slot", e) from e
    # 3. the bad-save guard compares later copies with the slot's save
    for rel, b in incoming.items():
        trust_save(plat["folder"], safe_join(fpath, rel), b)
    if not plat.get("twins") and plat["id"] != "n64":   # whole-folder saves: drop files the slot's save doesn't have
        for rel in set(current) - set(incoming):
            t = safe_join(fpath, rel)
            try:
                backup_file(t, system, "before-slot-switch")
                os.remove(t)
            except OSError:
                pass
    for d in {rel[:rel.index("/data/00000001/") + len("/data/00000001")] for rel in incoming if "/data/00000001/" in rel}:
        mark_chosen_dir(plat, safe_join(fpath, d))   # 3DS games: the bridge compares the whole save folder
    save_json(os.path.join(gdir, "game.json"), dict(load_json(os.path.join(gdir, "game.json"), {}), key=g["key"], name=g["name"],
                                                    activeName=meta.get("name"), activeMarks=meta.get("marks") or {}))
    add_event(g["key"], "slot", f"Made “{meta.get('name') or 'the slot'}” the active save: the one it replaced went into its slot")
    return {"ok": True, "syncPending": after_change(plat["folder"])}


def slot_rename(body):
    g, plat = snapshot_game(body["key"])
    gdir = game_slot_dir(plat, g["key"])
    name = (body.get("name") or "").strip()[:60]
    if body.get("slot") in (None, "", 0, "active"):
        save_json(os.path.join(gdir, "game.json"), dict(load_json(os.path.join(gdir, "game.json"), {}), key=g["key"], name=g["name"], activeName=name or None))
        return {"ok": True}
    mp = os.path.join(gdir, f"slot{int(body['slot'])}", "slot.json")
    meta = load_json(mp, None)
    if not meta:
        raise ValueError("That slot is empty")
    meta["name"] = name or f"Slot {body['slot']}"
    save_json(mp, meta)
    return {"ok": True}


def slot_mark(body):
    """Mark a save (the active one, or a slot) as completed and/or 100%. 100% means completed too; un-completing
    clears 100%. The mark belongs to that save: it moves with it when slots are swapped or copied."""
    g, plat = snapshot_game(body["key"])
    gdir = game_slot_dir(plat, g["key"])
    active = body.get("slot") in (None, "", 0, "active")
    mp = os.path.join(gdir, "game.json") if active else os.path.join(gdir, f"slot{int(body['slot'])}", "slot.json")
    meta = load_json(mp, {} if active else None)
    if meta is None:
        raise ValueError("That slot is empty")
    marks = dict(meta.get("activeMarks" if active else "marks") or {})
    if "full" in body:
        marks["full"] = bool(body["full"])
        if marks["full"]:
            marks["completed"] = True
    if "completed" in body:
        marks["completed"] = bool(body["completed"])
        if not marks["completed"]:
            marks["full"] = False
    marks = {k: True for k, v in marks.items() if v and k in ("completed", "full")}
    if active:
        save_json(mp, dict(meta, key=g["key"], name=g["name"], activeMarks=marks))
    else:
        save_json(mp, dict(meta, marks=marks))
    what = (g.get("activeName") or "the current save") if active else meta.get("name") or f"slot {body['slot']}"
    add_event(g["key"], "done", f"Marked {what} as " + ("100% complete" if marks.get("full") else "completed" if marks.get("completed") else "not completed") + ".")
    return {"ok": True, "marks": marks}


@one_at_a_time
def slot_delete(body):
    g, plat = snapshot_game(body["key"])
    n = int(body["slot"])
    gdir = game_slot_dir(plat, g["key"])
    sdir = os.path.join(gdir, f"slot{n}")
    if not os.path.exists(os.path.join(sdir, "slot.json")):
        raise ValueError("That slot is already empty")
    system = plat.get("backups") or plat.get("short", plat["id"])
    dest = base = os.path.join(backup_root(), system, f"{game_slug(g['key'])}-slot{n}~{datetime.now():%Y%m%d-%H%M%S}~deleted")
    k = 2
    while os.path.exists(dest):   # the same slot deleted twice in one second: never write over the first backup
        dest, k = f"{base}-{k}", k + 1
    name = (load_json(os.path.join(sdir, "slot.json"), {}) or {}).get("name") or f"Slot {n}"
    shutil.copytree(sdir, dest)   # kept a week, like every other backup
    shutil.rmtree(sdir)
    add_event(g["key"], "slot", f"Deleted the save slot “{name}”: a backup is kept a week")
    return {"ok": True}


# ---------------------------------------------------------------- ROM library (the hub is the source of every game)
#
# The ROMs tab lists every game in the ROM library (<library root>\<console's folder>) and what each device holds. Sending,
# removing and backing up are jobs: a small file in C:\RetroCloud\transfers that the device's bridge picks up on its
# next check-in (the 3DS bridge sends a ROM before its save pass, so the game's cloud save goes over with it).

LIB = {"built": 0.0, "items": [], "scanning": False, "error": None, "again": False}   # again: asked for while a scan ran
LIB_LOCK = threading.Lock()
PRUNED = {"save-data": time.time() - 86400 + 2 * 3600}   # first tidy-up two hours after starting
LIB_READY = threading.Event()
LIB_SAVED_FILE = os.path.join(DATA, "library-items.json")   # the last listing, so a restart answers at once (library_items)
SENT_FILE = os.path.join(DATA, "library-sent.json")   # "<device>|<path on device>" -> library item it was sent from


def lib_cfg():
    """The ROM library settings, with the devices people added from the page next to config.json's."""
    lib = CFG.get("library", {})
    extra = CFG.local.get("libDevices") or {}
    added = CFG.local.get("libSystems") or {}   # consoles added to a device's folders from the page (Steam emulators)
    if not extra and not added:
        return lib
    devs = dict(lib.get("devices", {}), **extra)
    for did, more in added.items():
        if did in devs:
            devs[did] = dict(devs[did], systems=dict(devs[did].get("systems") or {}, **more))
    return dict(lib, devices=devs)


POOL_ADDED_FILE = os.path.join(DATA, "pool-added.json")   # library item id -> who added it (no entry: the admin)


def note_pool_additions(items):
    """A game copied into the library from someone's device (a backup, or a 3DS cartridge dump) is marked as added by
    them, from the finished copy job. Kept in pool-added.json, as the jobs themselves are cleared after 2 days."""
    d = transfers_dir()
    done = {}
    for fn in os.listdir(d) if os.path.isdir(d) else []:
        j = load_json(os.path.join(d, fn), None) if fn.endswith(".json") else None
        if j and j.get("kind") in ("backup", "collect") and j.get("state") == "done" and j.get("dest"):
            done[os.path.normcase(os.path.normpath(j["dest"]))] = device_owner(j.get("device"))
    if not done:
        return
    added = load_json(POOL_ADDED_FILE, {})
    changed = False
    for it in items:
        sysc = lib_system(it.get("system"))
        if not sysc or it["id"] in added:
            continue
        path = os.path.normcase(os.path.normpath(os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))))
        if path in done:
            added[it["id"]] = done[path]
            changed = True
    if changed:
        save_json(POOL_ADDED_FILE, added)


UPLOADS_FILE = os.path.join(DATA, "library-uploads.json")   # library item id -> {by, name, at}: games added by upload
UPLOADS_LOCK = threading.Lock()
WIN_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


def upload_exts(sysc):
    """The file types a game for this system can be uploaded as: one file holds the whole game (a .cue needs its .bin
    files beside it, and Wii U games and Xbox 360 packages are folders)."""
    if not sysc or sysc.get("folders"):
        return []
    return [e.lower() for e in sysc.get("ext") or [] if e.lower() != ".cue"]


def upload_target(system, display, filename):
    """Where an uploaded game goes: the system's NAS folder, named after the name it was given (a number added if that
    name is taken: a second copy of a game is grouped with the first by what's inside it, like any other copy).
    Returns (system config, full path, file name)."""
    sysc = lib_system(system)
    exts = upload_exts(sysc)
    if not exts:
        raise ValueError("Games for that system can't be uploaded here")
    ext = os.path.splitext(str(filename))[1].lower()
    if ext not in exts:
        raise ValueError(f"A {sysc['name']} game needs to be a {' / '.join(exts)} file")
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(display or "")).strip().strip(".").strip()[:120]
    if not base:
        raise ValueError("Give the game a name")
    if base.upper() in WIN_RESERVED:
        base += " (game)"
    folder = os.path.join(lib_cfg()["root"], sysc["folder"])
    if not os.path.isdir(folder):
        raise ValueError(f"The hub's {sysc['folder']} folder isn't there")
    fn, i = base + ext, 2
    while os.path.exists(os.path.join(folder, fn)) or os.path.exists(os.path.join(folder, fn + ".rc-part")):
        fn, i = f"{base} ({i}){ext}", i + 1
    return sysc, safe_join(folder, fn), fn


def record_upload(iid, user, display):
    """Who added it (shown on the game as "Added by"), and the name they gave it."""
    with UPLOADS_LOCK:
        ups = load_json(UPLOADS_FILE, {})
        ups[iid] = {"by": user["id"], "name": str(display).strip()[:120], "at": time.time()}
        save_json(UPLOADS_FILE, ups)
        added = load_json(POOL_ADDED_FILE, {})
        added[iid] = user["id"]
        save_json(POOL_ADDED_FILE, added)


def filter_library(lib, u):
    """The ROM tab for one person: the whole shared pool, but only their own devices, transfers and backups queued."""
    uid = u["id"]
    devs = [d for d in lib.get("devices", []) if device_owner(d["id"]) == uid]
    mine = {d["id"] for d in devs}
    added = load_json(POOL_ADDED_FILE, {})
    names = {p["id"]: p["name"] for p in people()}
    items = [dict(it, on=[x for x in it.get("on", []) if x in mine], addedBy=names.get(added[it["id"]], "") if it["id"] in added else "")
             for it in lib.get("items", [])]
    groups = {}
    for gid, g in lib.get("groups", {}).items():
        on = [x for x in g.get("on", []) if x in mine]
        if g.get("files") or on:   # a game only on someone else's device stays theirs
            groups[gid] = dict(g, on=on)
    return dict(lib, devices=devs, items=items, groups=groups,
                transfers=[t for t in lib.get("transfers", []) if t.get("device") in mine],
                gm9=[e for e in lib.get("gm9", []) if e.get("device", "N3DS") in mine], me=me(u),
                favourites=list(FAVOURITES.get(uid) or []),
                lists={k: list(v) for k, v in (GAME_LISTS.get(uid) or {}).items() if k in GAME_LIST_NAMES},
                customLists=[dict(c, games=list(c["games"])) for c in (GAME_LISTS.get(uid) or {}).get(CUSTOM_LISTS) or []])


# Favourites: each person's starred ROMs (library game ids, newest first), for the Favourites page. Only ever their own.
FAVOURITES_FILE = os.path.join(DATA, "favourites.json")
FAVOURITES = load_json(FAVOURITES_FILE, {})   # person -> [gid, ...]
FAVOURITES_LOCK = threading.Lock()
FAVOURITES_MAX = 2000


def favourite(body):
    """POST /api/favourites {gid, on}: star or unstar a ROM for the person asking."""
    gid, on = body.get("gid"), body.get("on")
    if not isinstance(gid, str) or not gid.strip() or len(gid) > 200 or not isinstance(on, bool):
        raise ValueError("That isn't a game to star")
    uid = REQ.user["id"]
    with FAVOURITES_LOCK:
        mine = [g for g in FAVOURITES.get(uid) or [] if g != gid]
        if on:
            mine = [gid] + mine[:FAVOURITES_MAX - 1]
        FAVOURITES[uid] = mine
        save_json(FAVOURITES_FILE, FAVOURITES)
    return {"ok": True, "favourites": list(mine)}


# The star tab's own lists, beside Favourites: each person's Backlog, Current Playthrough and Abandoned games (library
# game ids, newest first unless the person put them in their own order). A game is in one of them at a time (adding it
# to another moves it). Finished and 100% aren't kept: they're the games whose save is marked Completed or 100% (the page
# works them out). And lists the person makes, named as they like, a game in as many of them as they want
# (CUSTOM_LISTS: [{id, name, games}]).
GAME_LISTS_FILE = os.path.join(DATA, "game-lists.json")
GAME_LISTS = load_json(GAME_LISTS_FILE, {})   # person -> {list: [gid, ...], CUSTOM_LISTS: [...]}
GAME_LISTS_LOCK = threading.Lock()
GAME_LIST_NAMES = ("backlog", "playing", "abandoned")
CUSTOM_LISTS = "_custom"
CUSTOM_LISTS_MAX = 50


def game_list(body):
    """POST /api/lists {gid, list}: put a game in one of the person's lists (out of the others), or {gid, list: ""} to
    take it out of them all."""
    gid, name = body.get("gid"), body.get("list")
    if not isinstance(gid, str) or not gid.strip() or len(gid) > 200 or not (name == "" or name in GAME_LIST_NAMES):
        raise ValueError("That isn't a game and a list")
    uid = REQ.user["id"]
    with GAME_LISTS_LOCK:
        kept = GAME_LISTS.get(uid) or {}
        mine = {k: [g for g in kept.get(k) or [] if g != gid] for k in GAME_LIST_NAMES}
        if name:
            mine[name] = [gid] + mine[name][:FAVOURITES_MAX - 1]
        GAME_LISTS[uid] = dict(kept, **mine)   # (their own lists stay as they are)
        save_json(GAME_LISTS_FILE, GAME_LISTS)
    return {"ok": True, "lists": mine}


def custom_list(body):
    """POST /api/lists/custom {act, ...}: a list of the person's own. act "new" {name} makes one, "rename" {id, name},
    "delete" {id}, "add" / "remove" {id, gid} put a game in it or take it out (a game can be in any number of them)."""
    act, lid = body.get("act"), body.get("id")
    uid = REQ.user["id"]
    name = body.get("name")
    if act in ("new", "rename"):
        name = " ".join(str(name or "").split())[:40]
        if not name:
            raise ValueError("Give the list a name")
    with GAME_LISTS_LOCK:
        mine = dict(GAME_LISTS.get(uid) or {})
        lists = [dict(c) for c in mine.get(CUSTOM_LISTS) or []]
        if act == "new":
            if len(lists) >= CUSTOM_LISTS_MAX:
                raise ValueError(f"That's the most lists you can have ({CUSTOM_LISTS_MAX})")
            lid = secrets.token_hex(4)
            lists.append({"id": lid, "name": name, "games": []})
        else:
            c = next((x for x in lists if x["id"] == lid), None) if isinstance(lid, str) else None
            if not c:
                raise ValueError("That list isn't there any more")
            gid = body.get("gid")
            if act == "rename":
                c["name"] = name
            elif act == "delete":
                lists = [x for x in lists if x["id"] != lid]
            elif act in ("add", "remove") and isinstance(gid, str) and gid.strip() and len(gid) <= 200:
                games = [g for g in c["games"] if g != gid]
                c["games"] = ([gid] + games)[:FAVOURITES_MAX] if act == "add" else games
            else:
                raise ValueError("That isn't something a list can do")
        mine[CUSTOM_LISTS] = lists
        GAME_LISTS[uid] = mine
        save_json(GAME_LISTS_FILE, GAME_LISTS)
    return {"ok": True, "id": lid, "customLists": lists}


def list_order(body):
    """POST /api/lists/order {list, order}: the person's own order for a list's games (dragged on the star tab): "favs",
    one of GAME_LIST_NAMES or "c:<id>" (a list of their own). Only games already in it count; any it has that the order
    leaves out keep their place after the others."""
    name, order = body.get("list"), body.get("order")
    if not isinstance(name, str) or not isinstance(order, list) or len(order) > FAVOURITES_MAX:
        raise ValueError("That isn't a list's order")
    uid = REQ.user["id"]
    arrange = lambda now: [g for g in dict.fromkeys(o for o in order if isinstance(o, str)) if g in set(now)] + [g for g in now if g not in set(order)]
    if name == "favs":
        with FAVOURITES_LOCK:
            FAVOURITES[uid] = arrange(FAVOURITES.get(uid) or [])
            save_json(FAVOURITES_FILE, FAVOURITES)
            return {"ok": True, "favourites": list(FAVOURITES[uid])}
    with GAME_LISTS_LOCK:
        mine = dict(GAME_LISTS.get(uid) or {})
        if name in GAME_LIST_NAMES:
            mine[name] = arrange(mine.get(name) or [])
        elif name.startswith("c:"):
            lists = [dict(c) for c in mine.get(CUSTOM_LISTS) or []]
            c = next((x for x in lists if x["id"] == name[2:]), None)
            if not c:
                raise ValueError("That list isn't there any more")
            c["games"] = arrange(c["games"])
            mine[CUSTOM_LISTS] = lists
        else:
            raise ValueError("That list can't be put in order")
        GAME_LISTS[uid] = mine
        save_json(GAME_LISTS_FILE, GAME_LISTS)
    return {"ok": True, "lists": {k: list(mine.get(k) or []) for k in GAME_LIST_NAMES}, "customLists": mine.get(CUSTOM_LISTS) or []}


def transfers_dir():
    return os.path.normpath(os.path.join(HERE, lib_cfg().get("transfers", "../transfers")))


def lib_system(sid):
    return next((x for x in lib_cfg().get("systems", []) if x["id"] == sid), None)


def lib_key(sysc, name):
    return f"{sysc.get('platform') or sysc['id']}:{name_key(name) or name}"


IDS_FILE = os.path.join(DATA, "library-ids.json")   # "<system>/<rel>" -> {"size", "mtime", "info"}: what's inside each NAS file
IDS = {"map": None, "lock": threading.Lock()}


def lib_ids():
    with IDS["lock"]:
        if IDS["map"] is None:
            IDS["map"] = load_json(IDS_FILE, {})
        return IDS["map"]


def lib_file_ok(sysc, rel):
    """Is this file one of the system's games? (Xbox 360 content packages have no extension, only their folder layout.)"""
    fn = rel.rsplit("/", 1)[-1]
    if fn.startswith(".") or fn.endswith(".rc-part"):
        return False
    if fn.lower().endswith(tuple(e.lower() for e in sysc["ext"])):
        return True
    return bool(sysc.get("packages")) and bool(romgroups.X360_PACKAGE.search(rel))


def scan_folder_games(sysc, d, ids, todo):
    """Games stored as a folder each (the Wii U's loadiine / Cemu layout), one or two levels down. Named and sized from
    their meta/meta.xml when the background pass has read it (a folder of thousands of files is slow to add up)."""
    out = []
    try:
        tops = sorted(x for x in os.listdir(d) if not x.startswith((".", "_")))
    except OSError:
        return out
    cands = []
    for x in tops:
        full = os.path.join(d, x)
        if os.path.isfile(os.path.join(full, "meta", "meta.xml")):
            cands.append((x, full))
        elif os.path.isdir(full):   # e.g. a game with its update and DLC in folders beside it
            try:
                cands += [(f"{x}/{y}", os.path.join(full, y)) for y in sorted(os.listdir(full))
                          if os.path.isfile(os.path.join(full, y, "meta", "meta.xml"))]
            except OSError:
                pass
    for rel, full in cands:
        try:
            st = os.stat(os.path.join(full, "meta", "meta.xml"))
        except OSError:
            continue
        iid = f"{sysc['id']}/{rel}"
        rec = ids.get(iid)
        if not rec or rec.get("size") != st.st_size or abs(rec.get("mtime", 0) - st.st_mtime) > 2:
            rec = None
            todo.append((iid, sysc["id"], full, st))
        info = rec["info"] if rec else {}
        fn = rel.rsplit("/", 1)[-1]
        name = info.get("name") or clean_name(romgroups.strip_tags(fn)) or fn
        try:   # when it came to the hub: the game's folder itself (made when it was copied in)
            fst = os.stat(full)
            added = int(max(getattr(fst, "st_birthtime", fst.st_ctime), fst.st_mtime, st.st_mtime))
        except OSError:
            added = int(st.st_mtime)
        it = {"id": iid, "system": sysc["id"], "file": fn, "rel": rel, "name": name, "key": lib_key(sysc, name),
              "size": info.get("size") or 0, "folder": True, "added": added}
        it.update(romgroups.classify(sysc["id"], rel, fn + "/", info))
        if not rec:
            it["pending"] = True
        out.append(it)
    return out


def scan_library(identify=False):
    """Every game file in the library, with what it is (romgroups.classify). With identify=True, files not yet
    read are opened to find their IDs (slow over the network: run in the background); otherwise they wait."""
    items, todo = [], []
    root = lib_cfg().get("root")
    ids = lib_ids()
    for sysc in lib_cfg().get("systems", []):
        d = os.path.join(root, sysc["folder"])
        if sysc.get("folders"):   # games kept as folders (Wii U: code/, content/, meta/): one item per folder
            items += scan_folder_games(sysc, d, ids, todo)
            continue
        for dirpath, dirnames, files in os.walk(d):
            dirnames[:] = sorted(x for x in dirnames if not x.startswith(("_", ".")) and x.lower() not in ("bios", "bio", "media", "art", "nand", "atmosphere"))
            for fn in files:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, d).replace("\\", "/")
                if not lib_file_ok(sysc, rel):
                    continue
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                stem = re.sub(r"\.nkit$", "", os.path.splitext(fn)[0], flags=re.I)              # "Game.nkit.iso" -> "Game"
                stem = re.sub(r"^[0-9A-Fa-f]{16}\s+|\.(standard|legit|piratelegit)$", "", stem)   # GodMode9 dump names
                name = clean_name(romgroups.strip_tags(stem)) or clean_name(stem)
                if romgroups.X360_PACKAGE.search(rel):   # a DLC package's file is named by its hash: use its folder's name
                    m = re.search(r"([^/]+)/[0-9A-Fa-f]{8}/[0-9A-Fa-f]{8}/[^/]+$", rel)
                    name = clean_name(romgroups.strip_tags(m.group(1))) if m else name
                iid = f"{sysc['id']}/{rel}"
                rec = ids.get(iid)
                if rec and sysc["id"] == "3ds" and rec["info"].get("tid") and ("crypto" not in rec["info"] or "installSize" not in rec["info"]):
                    rec = None   # read before the encryption check / install size existed
                if rec and sysc["id"] == "wii" and fn.lower().endswith(".wad") and not rec["info"].get("tid") and not rec["info"].get("wad"):
                    rec = None   # read before .wad title IDs were
                if not rec or rec.get("size") != st.st_size or abs(rec.get("mtime", 0) - st.st_mtime) > 2:
                    rec = None
                    todo.append((iid, sysc["id"], full, st))
                info = rec["info"] if rec else {}
                disc = cue_size(full, st.st_size)
                it = {"id": iid, "system": sysc["id"], "file": fn, "rel": rel, "name": name, "key": lib_key(sysc, name), "size": disc,
                      # when it came to the hub: a copy keeps the file's own date but is created anew (the ROMs tab's Recent)
                      "added": int(max(getattr(st, "st_birthtime", st.st_ctime), st.st_mtime)), "mtime": int(st.st_mtime)}
                if disc != st.st_size:
                    it["fileSize"] = st.st_size   # the .cue sheet itself (size is the whole disc: its tracks)
                it.update(romgroups.classify(sysc["id"], rel, fn, info))
                if not rec:
                    it["pending"] = True
                items.append(it)
    if identify and todo:
        keys = lib_cfg().get("switchKeys") or os.path.join(root, next((x["folder"] for x in lib_cfg().get("systems", []) if x["id"] == "switch"), ""), "prod.keys")
        romid.load_keys(keys)
        last = time.time()
        for iid, sid, full, st in todo:
            try:
                info = romgroups.identify(sid, full)
            except Exception as e:   # one unreadable file never stops the rest
                info = {"error": str(e)[:200]}
            with IDS["lock"]:
                ids[iid] = {"size": st.st_size, "mtime": st.st_mtime, "info": info}
            if time.time() - last > 20:
                save_json(IDS_FILE, ids)
                last = time.time()
        with IDS["lock"]:
            live = {it["id"] for it in items}
            for k in [k for k in ids if k not in live]:
                ids.pop(k)
        save_json(IDS_FILE, ids)
        return scan_library(identify=False)
    ups = load_json(UPLOADS_FILE, {})
    for it in items:
        if it["id"] in ups:
            it["uploaded"] = True
    romgroups.finish(items)
    conv = load_json(CONVERTED_FILE, {})
    for it in items:
        c = conv.get(it["id"])
        if c:
            it["convertedFrom"] = c["from"]
            it["label"] = ", ".join(x for x in (it.get("label"), f"made from the {os.path.splitext(c['from'])[1]} by the hub") if x)
    items.sort(key=lambda x: (x["system"], x["name"].lower()))
    return items


def _iso_ts(s):
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return 0.0


def cue_size(full, size):
    """A disc game's size: a .cue sheet is a few bytes, the game is the track files it lists (.bin), added up. Anything
    else, its own size."""
    if not full.lower().endswith(".cue"):
        return size
    total, d = 0, os.path.dirname(full)
    try:
        with open(full, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r'\s*FILE\s+"?(.+?)"?\s+\w+\s*$', line, re.I)
                if m:
                    p = os.path.join(d, os.path.basename(m.group(1).replace("\\", "/")))
                    if os.path.isfile(p):
                        total += os.path.getsize(p)
    except OSError:
        return size
    return total or size


def library_items(force=False):
    """The cached NAS scan; rescanned in the background every 10 minutes (or on request). New files are listed at
    once and identified (title IDs, checksums) straight after, in the background."""
    # after a restart: the last listing at once, and the hub read again behind it (the first listing took over a
    # minute, and the ROMs tab and every game page waited for it)
    with LIB_LOCK:
        if not LIB["built"] and not LIB.get("restoreTried"):
            LIB["restoreTried"] = True
            saved = load_json(LIB_SAVED_FILE, None)
            if isinstance(saved, dict) and saved.get("items"):
                LIB.update(items=saved["items"], aliases=cover_aliases(saved["items"]), restored=True,
                           built=min(float(saved.get("built") or 0), time.time() - 601) or 1.0)   # out of date: read again now
                LIB_READY.set()
    # a backup or cartridge dump that has just landed on the hub shows straight away (and leaves the backup list)
    landed = any(j.get("kind") in ("collect", "backup", "convert") and j.get("state") == "done"
                 and _iso_ts(j.get("updated") or j.get("created")) > LIB["built"] for j in list_transfers())
    with LIB_LOCK:
        stale = force or landed or time.time() - LIB["built"] > 600
        start = stale and not LIB["scanning"]
        if start:
            LIB["scanning"] = True
        elif force and LIB["scanning"]:
            LIB["again"] = True   # a file landed (an upload) after the running scan read its folder: one more after it
        first = not LIB["built"]

    def publish(items, began):
        # stamped with when the scan began, not ended: a backup that lands while the hub is being read is newer
        # than this scan, so the next request reads the hub again rather than taking it as seen
        with LIB_LOCK:
            had = {it["id"] for it in LIB["items"]} if LIB["built"] else None
            LIB.update(items=items, built=began, error=None, aliases=cover_aliases(items), restored=False)
        try:
            save_json(LIB_SAVED_FILE, {"built": began, "items": items})
        except OSError as e:   # only makes the next restart slower
            problems.log.warning("couldn't keep the library listing: %s", e)
        COVERS.want(cover_keys(items))
        try:
            write_vc_hints(items)
        except Exception as e:   # never stops the library being published
            problems.log.warning("couldn't write the 3DS titles list: %s", e)
        if had is not None:
            COVERS.want(cover_keys([it for it in items if it["id"] not in had]), online=True)

    def quick():
        try:
            began = time.time()
            publish(scan_library(), began)
        except Exception as e:   # anything: the next request tries again (scanning is cleared below)
            with LIB_LOCK:
                LIB["error"] = f"{type(e).__name__}: {e}"
                LIB["scanning"] = False

    def run():
        try:
            if any(it.get("pending") for it in LIB["items"]) or not first:
                began = time.time()
                publish(scan_library(identify=True), began)
        except OSError as e:
            with LIB_LOCK:
                LIB["error"] = str(e)
        finally:
            with LIB_LOCK:
                LIB["scanning"] = False
                again, LIB["again"] = LIB["again"], False
            if again:
                library_items(force=True)
    if start:
        if first:
            try:
                quick()   # the very first request waits for the listing only
            finally:
                LIB_READY.set()
            if not LIB["built"]:   # it failed: nothing more to do this time
                with LIB_LOCK:
                    return list(LIB["items"])
        if landed and not first and not LIB.get("restored"):
            run()   # a few new files: worth the few seconds, so this answer already shows them
        else:
            threading.Thread(target=run, daemon=True).start()
    elif first:
        LIB_READY.wait(120)   # another request is making the first listing: wait for it rather than show an empty library
    with LIB_LOCK:
        return list(LIB["items"])


def warm_library():
    """Read the ROM library as soon as the dashboard starts, so the first person to open ROMs after a restart
    doesn't wait for it."""
    try:
        library_items()
    except Exception as e:   # the hub may not be there yet: the first visit tries again
        print("library warm-up:", e)


def list_transfers():
    out = []
    d = transfers_dir()
    for fn in os.listdir(d) if os.path.isdir(d) else []:
        if fn.endswith(".json"):
            j = load_json(os.path.join(d, fn), None)
            if j:
                out.append(j)
    out.sort(key=lambda j: j.get("created", ""), reverse=True)
    return out


def recent_transfers(jobs=None, limit=40):
    """What the page lists: everything still moving or waiting, then the newest finished ones."""
    jobs = list_transfers() if jobs is None else jobs
    active = [j for j in jobs if j.get("state") in ("queued", "sending")]
    return active + [j for j in jobs if j not in active][:max(0, limit - len(active))]


def drop_jobs(devices):
    """Jobs for devices that have been removed can never run: they're marked failed (and tidied away in 2 days)."""
    for j in list_transfers():
        if j.get("device") in devices and j.get("state") in ("queued", "sending"):
            j.update(state="failed", error="The device was removed", updated=datetime.now().astimezone().isoformat())
            save_json(os.path.join(transfers_dir(), j["id"] + ".json"), j)


def prune_transfers(days=2):
    """Finished and failed jobs go after `days`, except a 3DS game's SD card data that's on it (a done sdtree job, not
    removed): the 3DS bridge goes by those to leave the game's folders out of its ROM scan and to back up its saves
    (the Sims port). Pruning The Sims' job on 6 Dec quietly stopped its save backups."""
    cutoff = time.time() - days * 86400
    d = transfers_dir()
    for fn in os.listdir(d) if os.path.isdir(d) else []:
        fp = os.path.join(d, fn)
        try:
            if not fn.endswith(".json") or os.path.getmtime(fp) >= cutoff:
                continue
            j = load_json(fp, {})
            if j.get("kind") == "sdtree" and j.get("state") == "done" and not j.get("removed"):
                continue
            if j.get("state") in ("done", "failed"):
                os.remove(fp)
        except OSError:
            pass


def lib_devices():
    """Devices that can receive games from the library, with what they hold now (from their bridge)."""
    out = []
    for did, dc in lib_cfg().get("devices", {}).items():
        st_all = load_json(state_path(dc["state"]), {}) if dc.get("state") else {}
        dv = st_all.get("device") or {}
        seen = dv.get("seen") or 0
        linked = bool(dc.get("via"))
        reason = dc.get("notReady") or (dv.get("reason") if linked and not dv.get("online") else None)
        systems = dv.get("systems") or dc.get("systems", {})
        upd = dv.get("updates") if dc.get("type") == "n3ds" else None
        if dc.get("type") == "n3ds":   # every 3DS plays GB and GBC games (as their own HOME Menu titles: queue_gbtitle)
            systems = dict({"gb": "/roms/gb", "gbc": "/roms/gbc"}, **systems)
        out.append({"id": did, "name": CFG.device_meta(did).get("label") or dc.get("name", did), "type": dc.get("type", "other"), "systems": systems,
                    "ready": not dc.get("notReady") and (not linked or bool(dv.get("listed")) or bool(dv.get("online"))),
                    "reason": reason or ("hasn't been reached yet" if linked and not dv.get("listed") else None),
                    "via": dc.get("via"), "needsLogin": dc.get("via") == "samba" and not load_json(SECRETS_FILE, {}).get(did),
                    "online": False, "lastSeen": datetime.fromtimestamp(seen, timezone.utc).isoformat() if seen else None,   # with_presence
                    "free": dv.get("free"), "roms": dv.get("roms") or {}, "sd": dv.get("sd"), "titles": dv.get("titles"),
                    "vcTitles": dv.get("vcTitles") or {}, "updates": upd,
                    "dataBackups": {k: {x: v.get(x) for x in ("name", "at", "count", "where")} for k, v in (dv.get("dataBackups") or {}).items()},
                    "mods": dv.get("mods") or mods_on(did), "module": dv.get("module"),
                    "takesMods": dc.get("type") == "n3ds" or bool(azahar_user_dir(dc)), "icons": sorted((st_all.get("forwarders") or {}).keys()),
                    "accepts": dc.get("accepts") or {}, "state": dc.get("state"), "steam": dv.get("steam"),
                    "dsCard": dv.get("dsCard") if isinstance(dv.get("dsCard"), dict) else ({} if dv.get("dsCard") else None),
                    "steamHelper": dv.get("steamHelper") if linked and dc.get("via") == "inbox" else None,
                    "steamSystems": dv.get("steamSystems") if linked and dc.get("via") == "inbox" else None})
    return out


def ds_card_name(card):
    """A DS cartridge's name: the official one for its game code (the shortest, e.g. "Harvest Moon DS (USA)" over
    a longer regional variant), else the title in its header, else just "DS game card"."""
    code = (card or {}).get("code")
    romgroups.db("nds")   # reading the DS list makes its game code -> names list too
    names = romgroups.db("nds:serial").get(code) if code else None
    if names:
        return romgroups.nice(romgroups.strip_tags(sorted(names, key=len)[0]))
    title = ((card or {}).get("title") or "").strip()
    return title.title() if title else "DS game card"


def dsiware_name(tid):
    """A DS-mode title has no 3DS icon data, but its low half is the DS game code in ASCII (e.g. 0004800453524C41 = SRLA):
    named from the No-Intro DSi list (romdb/dsiware.json), else the eShop title list, else just the code."""
    try:
        code = bytes.fromhex(tid[8:]).decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return None
    if tid[:5] != "00048" or not code.isalnum():
        return None
    n = romgroups.db("dsiware").get(code)
    if n:
        return romgroups.nice(romgroups.strip_tags(n))
    n = romgroups.db("3ds").get(tid.lower())
    return romgroups.nice(n) if n else f"DSiWare {code}"


def device_group(sid, path, fn, official):
    """A device file with no NAS copy: grouped by its own name, or with the official game it's named after."""
    g = romgroups.classify(sid, path, fn, {})
    hit = official.get((sid, romgroups.loose(romgroups.strip_tags(os.path.splitext(fn)[0]))))
    if hit:
        g["gid"] = hit
    return {k: g[k] for k in ("gid", "part", "label") if k in g}


def library_groups(items, devs):
    """gid -> the game: its name (from IDs and official lists), its art, and which files the hub and the devices hold.
    A game whose NAS files were all uploaded with a name is called that (a copy uploaded of a game that's already there
    keeps the game's own name)."""
    groups = {}
    ups = load_json(UPLOADS_FILE, {})

    def grp(gid, system):
        return groups.setdefault(gid, {"system": system, "members": [], "titles": [], "nas": 0, "on": set(), "parts": {}})
    for it in items:
        g = grp(it["gid"], it["system"])
        g["members"].append(it)
        part = it.get("part", "game")
        if part == "game":
            g["nas"] += 1
        g["parts"][part] = g["parts"].get(part, 0) + 1
        g["on"].update(it.get("on", []))
    apps = set()   # games someone marked "not a game" on a device: their NAS copy is listed with the apps too
    for d in devs:
        for x in d["games"]:
            if x.get("marked") and x.get("role") == "app" and x.get("gid"):
                apps.add(x["gid"])
            if x.get("role", "game") != "game" or not x.get("gid"):
                continue
            g = grp(x["gid"], x["system"])
            g["on"].add(d["id"])
            if x["kind"] == "title":
                g["titles"].append({"renamed": x["name"] if x.get("renamed") else None, "longName": x.get("longName"), "name": x["name"]})
            elif not x.get("item"):
                g["members"].append({"name": x["name"], "part": x.get("part", "game")})
    out = {}
    names = CFG.local.get("groupNames", {})
    for gid, g in groups.items():
        titles = g["titles"]
        renamed = next((t["renamed"] for t in titles if t["renamed"]), None)
        members = g["members"] or [{"name": t["name"], "part": "game"} for t in titles]
        files = [m for m in g["members"] if m.get("id")]
        given = ups[files[0]["id"]]["name"] if files and all(m["id"] in ups for m in files) else None
        named_by = [m for m in members if m.get("id") not in ups] or members   # an uploaded copy doesn't rename a game
        own = renamed or given or romgroups.group_name(g["system"], gid, named_by, titles)
        name = names.get(gid) or own   # a display name given on the dashboard: files and saves keep their own names
        art = next((m["art"] for m in files if m.get("art")), None)
        based = sorted({m["basedOn"]["game"] for m in files if m.get("basedOn")})
        out[gid] = {"id": gid, "system": g["system"], "name": name, "ownName": own, "renamed": gid in names,
                    "nas": g["nas"], "files": len(files), "parts": g["parts"],
                    "on": sorted(g["on"]), "art": art, "key": files[0]["key"] if files else None,
                    "cover": COVERS.info(files[0]["key"]) if files else None,
                    "tid": gid.split(":", 1)[1] if g["system"] in ("switch", "3ds", "x360") else None,
                    "verified": any(m.get("official") for m in files),
                    "unlisted": g["system"] in romgroups.CART and bool(files) and all(m.get("unverified") for m in files),
                    "basedOn": based[0] if based else None, "app": gid in apps}
    return out


TIMING_FILE = os.path.join(DATA, "timing.log")   # slow answers, part by part, to find what to speed up


ASKS_WAIT = 25   # seconds a page's ?wait= look is held open, at most


def asks_answer(uid, seen=None):
    """A person's sign-in requests, and a tag for them. Given the tag the page already has (?wait=), the answer is held
    until they change, up to ASKS_WAIT seconds: the page hears at once when someone asks, without asking the hub every
    5 seconds (it used to)."""
    tag = lambda asks: ",".join(a["id"] for a in asks) or "-"
    asks = ACCOUNTS.asks_for(uid)
    if seen is not None:
        end = time.time() + ASKS_WAIT
        while tag(asks) == seen and time.time() < end:
            time.sleep(0.5)
            asks = ACCOUNTS.asks_for(uid)
    return {"asks": asks, "tag": tag(asks)}


def note_timing(what, laps, always=False):
    """Log an answer that took over half a second (or every one, when asked), with how long each part took
    (the last 300 kept)."""
    if sum(laps.values()) < 0.5 and not always:
        return
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {what} " + " ".join(f"{k}={v * 1000:.0f}ms" for k, v in laps.items())
    try:
        old = open(TIMING_FILE, encoding="utf-8").read().splitlines()[-299:] if os.path.exists(TIMING_FILE) else []
        with open(TIMING_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(old + [line]) + "\n")
    except OSError:
        pass


class Laps(dict):
    def __init__(self):
        super().__init__()
        self.t = time.time()

    def __call__(self, name):
        now = time.time()
        self[name] = now - self.t
        self.t = now


def library_snapshot(force=False):
    lap = getattr(REQ, "laps", None)   # the request's stopwatch, when there is one (an empty one is still it)
    lap = lap if lap is not None else Laps()
    items = [dict(it, on=list(it.get("on") or [])) for it in library_items(force)]   # copies: the cached library stays as scanned
    lap("items")
    vc_annotate(items)
    for it in items:   # an update's or DLC's version, for the game's window
        if it["system"] == "3ds" and (it.get("tid") or "")[:8].lower() in UPD_KINDS and it["file"].lower().endswith(".cia"):
            v = n3ds_item_version(it)
            if v is not None:
                it["version"] = fmt_version(v)
    try:
        note_pool_additions(items)
    except (OSError, KeyError):
        pass
    devs = lib_devices()
    lap("devices")
    by_file = {}
    for it in items:
        by_file.setdefault((it["system"], it["file"].lower()), it)
        by_file.setdefault((it["system"], "key:" + it["key"]), it)
    sent = load_json(SENT_FILE, {})
    roles = CFG.local.get("roles", {})   # "tid:<title id>" or "<device>|<path>" -> "game" | "app": what the user said it is
    items_by_id = {it["id"]: it for it in items}
    by_tid = {}
    official = {}
    for it in items:
        if it["system"] == "3ds" and it.get("tid"):
            # by game and part: a game on the 3DS is "on the hub" only when the game itself is, not just its update or DLC
            by_tid.setdefault((it["gid"], it.get("part", "game")), it)
        if it.get("official"):
            official.setdefault((it["system"], romgroups.loose(it["official"])), it["gid"])
    for d in devs:
        games = []
        # every ROM file on the device (the bridge searches the whole SD card), else just its game folders
        files = d["sd"] if d["sd"] is not None else [{"path": f"{d['systems'].get(sid, '')}/{fn}", "size": size, "system": sid}
                                                      for sid, fs in d["roms"].items() for fn, size in fs.items()]
        for f in files:
            sid, fn = f["system"], f.get("game") or f["path"].rsplit("/", 1)[-1]   # a folder game (Wii U): its folder's name
            sysc = lib_system(sid) or {"id": sid}
            if d["sd"] is not None and d["id"] != "N3DS" and sysc.get("ext") and not lib_file_ok(sysc, f["path"]):
                continue   # a device's ROM folders also hold saves, art, cue sheets...: only its games are listed
            name = clean_name(os.path.splitext(fn)[0])
            key = lib_key(sysc, name)
            sent_from = sent.get(f"{d['id']}|{f['path']}")
            title = f.get("title")   # the name inside the file (DS banner / SMDH), when the bridge could read it
            tkey = lib_key(sysc, clean_name(title)) if title else None
            it = ((items_by_id.get(sent_from) if sent_from else None) or by_file.get((sid, fn.lower())) or by_file.get((sid, "key:" + key))
                  or (by_file.get((sid, "key:" + tkey)) if tkey else None))
            if it and d["id"] not in it.setdefault("on", []):
                it["on"].append(d["id"])
            icon = None
            if f.get("icon") and os.path.exists(os.path.join(ART_DIR, f["icon"])):
                icon = {"url": f"/art/{f['icon']}?v={int(os.path.getmtime(os.path.join(ART_DIR, f['icon'])))}", "kind": "cover", "style": "icon"}
            grp = {k: it[k] for k in ("gid", "part", "label") if k in it} if it else device_group(sid, f["path"], fn, official)
            role = roles.get(f"{d['id']}|{f['path']}") or f.get("role", "game")
            games.append({"kind": "file", "role": role, "marked": f"{d['id']}|{f['path']}" in roles, "system": sid, "file": fn, "size": f["size"],
                          "name": title or (it["name"] if it else name), "key": it["key"] if it else (tkey or key),
                          "item": it["id"] if it else None, "path": f["path"], "publisher": f.get("publisher"),
                          "art": art_info(it["key"] if it else (tkey or key)) or icon, "canSend": sid in d["systems"] and not sysc.get("folders"), **grp})
        # installed and cartridge games, named and drawn with their own icon
        names = CFG.local.get("titleNames", {})
        vct = d.pop("vcTitles", None) or {}
        hints = load_json(VC_HINTS, {}) if d["titles"] else {}   # the hub's own record of each game's 3DS title
        for t in d["titles"] or []:
            vc = vct.get(t["tid"].lower()) or hints.get(t["tid"].lower())
            if vc:   # a GBA, GB or GBC game installed as its own 3DS title: its save syncs with that system's cloud save
                vsys = vc.get("system", "gba")
                it = items_by_id.get(vc.get("item"))
                vkey = it["key"] if it else lib_key(lib_system(vsys) or {"id": vsys}, clean_name(vc.get("name") or t["tid"]))
                if it and d["id"] not in it.setdefault("on", []):
                    it["on"].append(d["id"])
                games.append({"kind": "title", "vc": True, "role": "game", "marked": False, "system": vsys, "file": t["tid"], "tid": t["tid"],
                              "media": t["media"], "size": t["size"], "name": vc.get("name") or t.get("name") or t["tid"], "key": vkey,
                              "item": it["id"] if it else None, "art": art_info(vkey), "gid": (it or {}).get("gid"), "base": vc.get("base")})
                continue
            # a name the user gave it (e.g. a ROM hack installed under its base game's name), else the game's own
            listed = romgroups.db("3ds").get(romid.n3ds_base(t["tid"]))   # e.g. a cartridge whose icon data couldn't be read
            gid = "3ds:" + romid.n3ds_base(t["tid"])
            part = {"base": "game"}.get(romid.n3ds_kind(t["tid"]), romid.n3ds_kind(t["tid"]))
            same = by_tid.get((gid, part))   # the hub copy with this title ID: its name until the 3DS's own icon data is read
            name = (names.get(t["tid"].lower()) or t.get("name") or dsiware_name(t["tid"]) or (listed and romgroups.nice(listed))
                    or (same and game_title(same)) or f"Title {t['tid'].upper()}")
            sid = "3ds" if t["tid"].startswith("00040000") else "dsiware"
            key = lib_key(lib_system("3ds") or {"id": "3ds"}, clean_name(name))
            # the hub copy is the one with the same title ID (a cartridge dump, a .cia, a .cxi), whatever its name
            named = by_file.get(("3ds", "key:" + key)) if part == "game" else None   # by name: the game itself, not its update
            it = by_tid.get((gid, part)) or (named if named and named.get("part", "game") == "game" else None)
            if it and d["id"] not in it.setdefault("on", []):
                it["on"].append(d["id"])
            icon = None
            if t.get("icon") and os.path.exists(os.path.join(ART_DIR, t["icon"])):
                icon = {"url": f"/art/{t['icon']}?v={int(os.path.getmtime(os.path.join(ART_DIR, t['icon'])))}", "kind": "cover", "style": "icon"}
            # a title installed from the hub game library is a game, even with a homebrew-range title ID (the Sims port)
            role = roles.get("tid:" + t["tid"].lower()) or ("game" if it and t.get("role") == "app" else None) or t.get("role") or "game"
            games.append({"kind": "title", "role": role,
                          "marked": "tid:" + t["tid"].lower() in roles, "system": "3ds", "ownName": t.get("name"),
                          "renamed": t["tid"].lower() in names, "file": t["tid"], "tid": t["tid"], "media": t["media"], "size": t["size"],
                          "name": name, "publisher": t.get("publisher"), "key": key, "item": it["id"] if it else None,
                          "art": art_info(key) or (it and art_info(it["key"])) or icon, "icon": icon, "dsiware": sid == "dsiware",
                          "longName": t.get("longName"), "gid": gid,   # DSiWare too: its NAS backup is a .cia with the same title ID
                          "part": part,   # its own SD card data (Roms/3DS SD DATA), which "Remove" deletes with it
                          # the hub file it was installed from has changed since: offered as an Update
                          "newer": bool(it and t.get("media") == "sd" and it.get("mtime")
                                        and installed_from().get((d["id"], it["id"]), it["mtime"]) < it["mtime"] - 2),
                          "dataFolders": sd_data_roots(t["tid"]) if t.get("media") == "sd" and t["tid"].upper() in sd_data_tids() else None})
        card = d.pop("dsCard", None)
        if card is not None:   # a DS cartridge in the slot: clickable, to back it up (and its save) with GodMode9
            cname = ds_card_name(card)
            ckey = lib_key(lib_system("nds") or {"id": "nds"}, clean_name(cname)) if card.get("code") else "nds:dscart"
            # the same game on the hub (say, once it's been backed up): by its official names for that game code, else its name
            romgroups.db("nds")
            cgid = next((official[("nds", romgroups.loose(n))] for n in sorted(romgroups.db("nds:serial").get(card.get("code")) or [])
                         if ("nds", romgroups.loose(n)) in official), None) if card.get("code") else None
            it = (next((i for i in items if i["system"] == "nds" and i.get("gid") == cgid), None) if cgid else None)                 or (by_file.get(("nds", "key:" + ckey)) if card.get("code") else None)
            if it and d["id"] not in it.setdefault("on", []):
                it["on"].append(d["id"])
            games.append({"kind": "title", "role": "game", "marked": False, "system": "nds", "file": "dscart", "tid": "dscart", "media": "card",
                          "size": 0, "name": cname, "key": it["key"] if it else ckey, "item": it["id"] if it else None,
                          "art": art_info(it["key"] if it else ckey) or art_info(ckey), "dscart": True, "gid": (it or {}).get("gid") or cgid,
                          "code": card.get("code")})
        d["games"] = sorted(games, key=lambda x: (x["system"], x["name"].lower()))
        sc = d.pop("steam", None)
        if sc is not None:
            in_steam = {r: x for x in sc for r in x["roms"]}
            for g in d["games"]:
                hit = in_steam.get((g.get("path") or "").replace("/", chr(92)).lower())
                if hit:
                    g["inSteam"] = {"name": hit["name"], "tag": hit.get("tag")}
            folders = {sid: f.replace("/", chr(92)).lower().rstrip(chr(92)) + chr(92) for sid, f in (lib_cfg()["devices"][d["id"]].get("systems") or {}).items()}
            templates = CFG.local.get("steamTemplates", {})
            d["steamReady"] = sorted(sid for sid, fo in folders.items() if sid in templates or any(r.startswith(fo) for x in sc for r in x["roms"]))
        if d.get("steamHelper"):   # a helper PC: the consoles its owner gave an emulator in the setup
            d["steamReady"] = sorted(d.get("steamSystems") or [])
        d.pop("steamSystems", None)
        for k in ("roms", "sd", "titles"):
            d.pop(k)
    lap("deviceGames")
    for it in items:
        it["art"] = art_info(it["key"])
    lap("art")
    groups = library_groups(items, devs)
    lap("groups")
    gm9 = gm9_progress(groups, devs)
    lap("gm9")
    plats = {pl["id"]: pl for pl in CFG.platforms()}
    systems = []
    for sysc in lib_cfg().get("systems", []):
        pl = plats.get(sysc.get("platform") or sysc["id"], {})
        systems.append({"id": sysc["id"], "name": sysc["name"], "short": sysc.get("short") or pl.get("short") or sysc["id"].upper(),
                        "color": sysc.get("color") or pl.get("color") or "#6b6f78", "platform": sysc.get("platform"), "upload": upload_exts(sysc),
                        "count": sum(1 for g in groups.values() if g["system"] == sysc["id"] and g["nas"] and has_game(g) and not g.get("app"))})
    with LIB_LOCK:
        built, scanning, err = LIB["built"], LIB["scanning"], LIB["error"]
    cat = [{k: v for k, v in m.items() if k != "dir"} for m in mod_catalog()]
    lap("mods")
    jobs = list_transfers()
    lap("transfers")
    return {"systems": systems, "items": items, "groups": groups, "devices": with_presence(devs), "transfers": recent_transfers(jobs), "mods": cat,
            "presenceAt": device_presence()[1],
            "gm9": gm9,
            "scanned": datetime.fromtimestamp(built, timezone.utc).isoformat() if built else None, "scanning": scanning, "error": err}


def library_tag(lib):
    """The library without its presence times (when it looked, each device's last seen), which move on every look: what
    its version is worked out from, so an unchanged library is answered "not changed" (it's 400 KB zipped)."""
    return dict(lib, presenceAt=None, devices=[dict(d, lastSeen=None) for d in lib.get("devices") or []])


def new_job(kind, device, **fields):
    j = dict(fields, id=f"{datetime.now():%Y%m%d-%H%M%S}-{hashlib.md5(os.urandom(8)).hexdigest()[:6]}", kind=kind, device=device,
             state="queued", sent=0, created=datetime.now().astimezone().isoformat())
    d = transfers_dir()
    os.makedirs(d, exist_ok=True)
    open_jobs = [x for x in list_transfers() if x.get("state") in ("queued", "sending") and x.get("device") == device
                 and x.get("dest") == j.get("dest") and x.get("kind") == kind]
    if open_jobs:
        raise ValueError("That's already waiting to go")
    save_json(os.path.join(d, j["id"] + ".json"), j)
    return j


def lib_device(did):
    d = next((x for x in lib_devices() if x["id"] == did), None)
    if not d:
        raise ValueError("unknown device")
    if not d["ready"]:
        raise ValueError(f"{d['name']} can't receive games yet: {d['reason']}")
    return d


def lib_send(body):
    """Send a NAS ROM to a device. If a save for the game exists, the ROM takes the save's file name on the device,
    so the device's bridge pairs them and the save goes over with it. A file the device can't play is converted on
    the hub first, and the converted copy is kept on the hub for next time (see pick_format)."""
    it = next((x for x in library_items() if x["id"] == body["item"]), None)
    if not it:
        raise ValueError("That game isn't in the library any more - refresh")
    d = lib_device(body["device"])
    target_dir = d["systems"].get(it["system"])
    if not target_dir:
        raise ValueError(f"{d['name']} can't play {lib_system(it['system'])['name']} games")
    if (lib_system(it["system"]) or {}).get("folders"):   # a game that's a whole folder (Wii U): sent as it is
        return queue_send(it, d, body)
    dc = lib_cfg().get("devices", {}).get(d["id"]) or {}
    if not makes_cci(it) and (dc.get("via") == "inbox" or dc.get("azahar")):   # updates_wanted installs it in Azahar
        return {"ok": True, "auto": True}
    if body.get("auto"):   # nobody picked a copy: the one this device plays that RetroAchievements supports
        it = best_copy(it, d["id"])
    use, conv = pick_format(it, d["id"])
    if conv:
        j = queue_convert(it, d, conv, then={"kind": "send", "icon": bool(body.get("icon", True)), "steam": bool(body.get("steam"))})
        return {"ok": True, "job": j["id"], "converting": conv["to"]}
    acc = device_accepts(d["id"], use["system"])
    if use["system"] == "3ds" and acc and ".cia" not in acc:   # an emulator: the game has to be marked decrypted
        ready_for_emulators(use)
    return queue_send(use, d, body)


def best_copy(it, did, accepts=None):
    """Of a game's copies, the one to send when nobody picked. Only copies of the same release (romgroups.release: same
    title ID, region, languages, never a demo, hack or odd dump) stand in for the one asked for. Of those: one this
    device plays as it is that RetroAchievements unlocks achievements with, else one it plays, else a supported one it
    needs converted, else the one asked for. Ties keep the one asked for, then the first by file name. The page's send
    window picks the same way (sendDialog's bestFor)."""
    if (it.get("part") or "game") != "game" or not it.get("gid"):
        return it
    acc = accepts if accepts is not None else device_accepts(did, it["system"])
    sup = ra().copies(it["gid"])
    rel = it.get("release", romgroups.release(it))
    cs = [x for x in library_items() if x.get("gid") == it["gid"] and (x.get("part") or "game") == "game" and x["system"] == it["system"]
          and x.get("release", romgroups.release(x)) == rel]

    def score(c):
        plays, good = not acc or os.path.splitext(c["file"])[1].lower() in acc, sup.get(c["id"]) is True
        return (plays and good, plays, good, c["id"] == it["id"])
    return max(sorted(cs, key=lambda c: c["file"].lower()), key=score) if cs else it


def lib_replace_on_device(body):
    """POST /api/library/replace-on-device {device, path, item} (/api/library/replace is the admin's NAS file upload): the copy of a game at `path` on a device is replaced by another
    copy of the same game from the hub (a newer version, the one that unlocks achievements), at the very same place and
    name, so the device's save stays paired with it (saves are files of their own, never inside the game) and anything
    that starts it (a Steam shortcut, a playlist) still finds it. Another file type goes beside it under the same name;
    the old file then stays until it's removed from the game's page (never removed before the new one has arrived)."""
    d = lib_device(body["device"])
    it = next((x for x in library_items() if x["id"] == body.get("item")), None)
    if not it or (it.get("part") or "game") != "game":
        raise ValueError("That copy isn't in the library any more - refresh")
    folder = str(d["systems"].get(it["system"]) or "")
    old = str(body.get("path") or "").replace(chr(92), "/")
    # a 3DS: its GBA/GB games become installed titles of their own (queue_vc), and nothing there is replaced in place
    if not folder or folder == "install" or it.get("folder") or d.get("type") == "n3ds":
        raise ValueError(f"Replacing isn't possible on the {d['name']} for this game: send it instead")
    if not old.lower().startswith(folder.replace(chr(92), "/").rstrip("/").lower() + "/") or "/../" in old + "/" or old.endswith("/"):
        raise ValueError("That file isn't in the device's folder for this console - refresh")
    use, conv = pick_format(it, d["id"])
    if conv:
        raise ValueError(f"The {d['name']} plays {conv['to']} files: send this copy to it instead (it's converted first)")
    ext = os.path.splitext(use["file"])[1]
    dest = old if old.lower().endswith(ext.lower()) and not old.lower().endswith(".nkit" + ext.lower()) else re.sub(r"(?i)(\.nkit)?\.[^./]+$", "", old) + ext
    r = queue_send(use, d, {"toPath": dest, "icon": False})
    return dict(r, dest=dest, oldStays=dest != old)


def owned_key(key, owner):
    """A game's save key for one person: everyone's saves are their own (the admin's keys have no "@<person>")."""
    return key if not owner or owner == admin_id() else f"{key}@{owner}"


def owners_game_key(key, did):
    """A library game's save key for whoever owns the device, so a game going to someone's device is only ever matched
    with their saves (and their game's history), never someone else's."""
    return owned_key(key, device_owner(did))


def queue_send(it, d, body):
    target_dir = d["systems"].get(it["system"])
    sysc = lib_system(it["system"])
    src = os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))
    if it.get("folder"):
        return queue_send_folder(it, d, body, src, target_dir)
    ext = os.path.splitext(it["file"])[1]
    dest_base = os.path.splitext(it["file"])[0]
    gkey = owners_game_key(it["key"], d["id"])
    with STATE.lock:
        g = next((x for x in STATE.snapshot.get("games", []) if x["key"] == gkey), None)
    save = None
    if g:
        root_saves = [f for f in g["files"] if "/" not in f["rel"] and f["rel"].lower().endswith((".sav", ".srm"))]
        if root_saves:
            dest_base = os.path.splitext(root_saves[0]["rel"])[0]
            save = {"modified": g["latest"].get("modified"), "by": g["latest"].get("by")}
    if d["free"] is not None and d["free"] < it["size"] + 4 * 1024 * 1024:
        raise ValueError(f"Not enough space on the {d['name']}: needs {it['size'] / 1048576:.0f} MB, {d['free'] / 1048576:.0f} MB free")
    if it["system"] == "gba" and d.get("type") == "n3ds" and vc_available():
        return queue_vc(it, d, dest_base)
    if it["system"] in ("gb", "gbc") and d.get("type") == "n3ds" and gb_titles_available():
        return queue_gbtitle(it, d, dest_base)
    icon = bool(body.get("icon", True)) and d.get("type") == "n3ds" and it["system"] in ("nds", "gba")   # anyone's 3DS
    # a disc game listed by its .cue: its track files (.bin) go first, under their own names (the sheet names them),
    # then the sheet; each is checked against its own size
    parts = [{"src": full, "name": name, "size": size} for name, full, size in rom_parts(sysc, it)] if it["file"].lower().endswith(".cue") else None
    dest = body.get("toPath") or f"{target_dir}/{dest_base}{ext}"   # toPath: replacing a copy that's on the device (lib_replace_on_device)
    j = new_job("send", d["id"], name=game_title(it), system=it["system"], item=it["id"], src=src, dest=dest,
                size=it["size"], save=save, parts=parts, icon=icon, art=icon_art(it) if icon and it["system"] == "gba" else None,
                steam=bool(body.get("steam")) and (d["id"] == "PC" or bool(d.get("steamHelper"))))
    sent = load_json(SENT_FILE, {})   # it may arrive under the save's name: remember which library game it is
    sent[f"{d['id']}|{j['dest']}"] = it["id"]
    save_json(SENT_FILE, sent)
    drop_unplayable(it, d)
    if save:
        add_event(gkey, "sent", f"Sent to the {d['name']} with its game; this save went with it.", d["id"])
    return {"ok": True, "job": j["id"], "sdData": queue_sd_data(it, d)}


SD_DATA_FOLDER = "3DS SD DATA"   # Roms/3DS SD DATA/<title id>/: files a 3DS game needs on the SD card (a port's game data)


def queue_sd_data(it, d):
    """Sending or installing a 3DS game on a 3DS: its own SD card data goes with it (see sd_data_for). True if it has some.
    Only a game with a folder in 3DS SD DATA has any; for every other game this does nothing, and a problem looking for
    the folder never stops the game itself going over."""
    try:
        data = sd_data_for(it) if d.get("type") == "n3ds" else None
    except Exception as e:   # noqa: BLE001 - the game's own send/install is already queued
        problems.log.warning("looking for SD card data for %s: %s", it.get("name"), problems.technical(e))
        return False
    if data:
        try:
            done = [x for x in list_transfers() if x.get("kind") == "sdtree" and x.get("device") == d["id"] and x.get("state") == "done"
                    and not x.get("removed") and os.path.normcase(str(x.get("src") or "")) == os.path.normcase(data)]
            since = 0   # the last finished copy: files unchanged on the hub since then aren't looked for on the 3DS again
            for x in done:
                try:
                    since = max(since, datetime.fromisoformat(x.get("updated") or x.get("created")).timestamp())
                except (TypeError, ValueError):
                    pass
            new_job("sdtree", d["id"], name=game_title(it), system=it["system"], item=it["id"], src=data, dest="/", since=since or None)
        except ValueError:
            pass   # already on its way
    return bool(data)


SD_DATA_SEEN = {"at": 0, "tids": set()}


def sd_data_tids():
    """Title IDs (upper case) with a folder in Roms/3DS SD DATA, read at most once a minute (the ROMs tab asks often)."""
    if time.time() - SD_DATA_SEEN["at"] > 60:
        try:
            names = os.listdir(os.path.join(lib_cfg()["root"], SD_DATA_FOLDER))
        except (OSError, KeyError):
            names = []
        SD_DATA_SEEN.update(at=time.time(), tids={n.upper() for n in names if re.match(r"^[0-9A-Fa-f]{16}$", n)})
    return SD_DATA_SEEN["tids"]


def sd_data_roots(tid):
    """The SD card folders a 3DS game's data takes (Roms/3DS SD DATA/<tid>/ laid out as the SD card): /3ds/<app> for
    what's under 3ds/, else each top folder. Removing the game deletes these."""
    base = os.path.join(lib_cfg()["root"], SD_DATA_FOLDER, tid.upper())
    out = []
    try:
        for top in sorted(os.listdir(base)):
            if not os.path.isdir(os.path.join(base, top)):
                continue
            if top.lower() == "3ds":
                out += [f"/3ds/{x}" for x in sorted(os.listdir(os.path.join(base, top))) if os.path.isdir(os.path.join(base, top, x))]
            else:
                out.append(f"/{top}")
    except OSError:
        return []
    return out


def sd_data_for(it):
    """The SD card data that goes with a 3DS game, if it has any: <NAS Roms>/3DS SD DATA/<its title ID>/, laid out as on
    the SD card (for the Sims 1 port: 3ds/sims/...). Sending the game to a 3DS copies it over too (the bridge's sdtree
    job: what's already there is skipped, save folders are never overwritten)."""
    if it.get("system") != "3ds":
        return None
    sysc = lib_system("3ds")
    if not sysc:
        return None
    tid = romid.n3ds_tid(os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/")))
    if not tid:
        return None
    folder = os.path.join(lib_cfg()["root"], SD_DATA_FOLDER, tid.upper())
    return folder if os.path.isdir(folder) else None


def queue_send_folder(it, d, body, src, target_dir):
    """A game that's a whole folder (Wii U: code/, content/, meta/), copied as it is into the device's folder for the
    console under the same name, where Cemu finds it. Its saves aren't in it (they're in Cemu's own mlc01), so none
    travel with it. "Add to Steam" points the shortcut at its code/<name>.rpx, the program Cemu starts."""
    size = it.get("size") or device_links.tree_size(src)
    if d["free"] is not None and d["free"] < size + 16 * 1024 * 1024:
        raise ValueError(f"Not enough space on the {d['name']}: needs {size / 1048576:.0f} MB, {d['free'] / 1048576:.0f} MB free")
    steam = bool(body.get("steam")) and (d["id"] == "PC" or bool(d.get("steamHelper")))
    rpx = None
    if steam:
        try:
            rpx = next((f for f in sorted(os.listdir(os.path.join(src, "code"))) if f.lower().endswith(".rpx")), None)
        except OSError:
            rpx = None
        if not rpx:
            raise ValueError("This game has no code/*.rpx for Steam to start: send it without Add to Steam")
    dest = f"{target_dir}/{it['file']}"
    j = new_job("send", d["id"], name=game_title(it), system=it["system"], item=it["id"], src=src, dest=dest, size=size,
                folder=True, save=None, icon=False, art=None, steam=steam, steamRom=f"{dest}/code/{rpx}" if rpx else None)
    sent = load_json(SENT_FILE, {})
    sent[f"{d['id']}|{j['dest']}"] = it["id"]
    if rpx:
        sent[f"{d['id']}|{j['steamRom']}"] = it["id"]
    save_json(SENT_FILE, sent)
    return {"ok": True, "job": j["id"]}


# ---------------------------------------------------------------- formats: what each device plays, and conversions

CONVERTED_FILE = os.path.join(DATA, "library-converted.json")   # NAS item id -> {"from": item id, "for": device, "at"}
# (system, from, to) -> how the hub makes it (makerom, from the YANBF tools). The 3DS emulators (Azahar on the PC
# and the phone) boot cartridge images but only *install* a .cia; the 3DS itself installs .cia files.
CONVERSIONS = {("3ds", ".cia", ".3ds"): "ciatocci", ("3ds", ".3ds", ".cia"): "ccitocia", ("3ds", ".cci", ".cia"): "ccitocia",
               ("3ds", ".cxi", ".cia"): "cxitocia", ("3ds", ".cxi", ".3ds"): "cxitocci"}


def device_accepts(did, system):
    """The file types a device plays for a system (library.devices.<id>.accepts), or None for anything."""
    acc = (lib_cfg().get("devices", {}).get(did, {}).get("accepts") or {}).get(system)
    return [e.lower() for e in acc] if acc else None


def makes_cci(it):
    """False for a 3DS update or DLC .cia: makerom only makes a cartridge image of a game, so one of those goes to an
    emulator as the .cia, for Azahar's Install CIA (convert_worker catches the rarer games makerom refuses)."""
    tid = (it.get("tid") or "").lower()
    return not (it["system"] == "3ds" and it["file"].lower().endswith(".cia") and len(tid) == 16 and tid[4:8] != "0000")


def pick_format(it, did, accepts=None):
    """(the hub file to send, None) when the device plays it or the hub already has the game in a format it plays
    (made before, or another copy with the same title ID); else (it, the conversion to make). accepts: the file types,
    when they aren't the device's own (the Android app's, see app_accepts)."""
    acc = accepts if accepts is not None else device_accepts(did, it["system"])
    ext = os.path.splitext(it["file"])[1].lower()
    if not acc or ext in acc or not makes_cci(it):
        return it, None
    items = library_items()
    stem = os.path.splitext(it["rel"])[0]
    for to in acc:   # converted from this very file before
        made = next((x for x in items if x["system"] == it["system"] and x["rel"].lower() == (stem + to).lower()), None)
        if made:
            return made, None
    same = [x for x in items if x["gid"] == it["gid"] and x.get("part") == it.get("part") and x["id"] != it["id"]
            and os.path.splitext(x["file"])[1].lower() in acc and (not it.get("tid") or x.get("tid") == it.get("tid"))]
    if same:
        return same[0], None
    for to in acc:
        how = CONVERSIONS.get((it["system"], ext, to))
        if how:
            return it, {"how": how, "from": ext, "to": to, "rel": stem + to}
    names = ", ".join(acc)
    raise ValueError(f"The {lib_devices_name(did)} plays {names} files for this system, and the hub can't convert a {ext} into one")


REPAIRS_FILE = os.path.join(DATA, "library-repairs.json")   # NAS item id -> {"at", "patches": [[offset, old, new]]}


def ready_for_emulators(it, src=None):
    """A 3DS game whose header still says encrypted (but whose game data was decrypted long ago) is fixed in place;
    one that really is encrypted can't be used by emulators."""
    src = src or os.path.join(lib_cfg()["root"], lib_system(it["system"])["folder"], *it["rel"].split("/"))
    state = romid.n3ds_crypto(src)
    if state == "flag":
        repair_item(it)
    elif state == "encrypted":
        raise ValueError(f"{it['file']} is still encrypted, so emulators can't play it. Back the game up again with GodMode9 "
                         "from the 3DS (its backups are decrypted), or install it on the 3DS, which plays encrypted games.")


def repair_item(it):
    """Mark a decrypted 3DS game as decrypted (its header still said encrypted, so emulators refused it): the hub file is
    patched in place (2 bytes per decrypted partition, the old bytes kept for undoing), then the same patch is queued for
    the copies on the devices."""
    src = os.path.join(lib_cfg()["root"], lib_system(it["system"])["folder"], *it["rel"].split("/"))
    patches = romid.n3ds_fix_flags(src)
    if not patches:
        return []
    reps = load_json(REPAIRS_FILE, {})
    reps[it["id"]] = {"at": time.time(), "patches": patches}
    save_json(REPAIRS_FILE, reps)
    print(f"marked {it['file']} as decrypted (its header still said encrypted): {len(patches)} byte(s)", flush=True)
    for d in lib_devices():
        if not d.get("via"):
            continue
        st = load_json(os.path.normpath(os.path.join(HERE, d["state"])), {}) if d.get("state") else {}
        for f in (st.get("device") or {}).get("sd") or []:
            if f.get("system") == it["system"] and os.path.basename(f["path"]).lower() == it["file"].lower() and f.get("size") == it.get("fileSize", it["size"]):
                try:
                    new_job("patch", d["id"], name=it["name"], system=it["system"], item=it["id"], dest=f["path"], patches=patches, size=0)
                except ValueError:
                    pass
    with LIB_LOCK:
        LIB["built"] = 0   # read it again: its ID cache entry changed with the file
    return patches


def lib_repair(body):
    it = next((x for x in library_items() if x["id"] == body["item"]), None)
    if not it or it["system"] != "3ds":
        raise ValueError("That isn't a 3DS game in the library")
    patches = repair_item(it)
    return {"ok": True, "patched": len(patches)}


def lib_devices_name(did):
    return lib_cfg().get("devices", {}).get(did, {}).get("name", did)


# ---------------------------------------------------------------- GBA games on a 3DS: Virtual Console titles
# A GBA game goes to a 3DS as its own HOME Menu title that runs in the 3DS's GBA mode (AGB_FIRM), built by gba2cia
# (tools/gba2cia, .github/workflows/gba2cia.yml) with the game's name and box art. Each is built once and kept beside
# the ROM on the hub (GBA library/_3DS Virtual Console/), so sending it again, to anyone's 3DS, reuses it; it's built
# again only when the ROM, its name or its art changes. The 3DS bridge syncs the title's save with the GBA cloud save.
GBA2CIA = os.path.normpath(os.path.join(HERE, "..", "tools", "gba2cia", "gba2cia.exe"))
VC_FOLDER = "_3DS Virtual Console"
VC_TITLES = os.path.join(DATA, "vc-titles.json")   # title ID -> the ROM it was built from, so two games never share one
VC_LOCK = threading.Lock()


def vc_available():
    return os.path.exists(GBA2CIA)


def vc_paths(it):
    sysc = lib_system(it["system"])
    stem = os.path.splitext(it["rel"])[0].replace("/", " - ")
    root = os.path.join(lib_cfg()["root"], sysc["folder"], VC_FOLDER)
    return os.path.join(root, stem + ".cia"), os.path.join(root, stem + ".json")


def vc_wanted(it):
    """What the built title should match: the ROM's size and time, the name on its card, and its box art."""
    sysc = lib_system(it["system"])
    rom = os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))
    st = os.stat(rom)
    art = icon_art(it)
    return rom, {"rom": it["rel"], "size": st.st_size, "mtime": int(st.st_mtime), "name": game_title(it),
                 "art": os.path.basename(art) if art else None}, art


VC_HINTS = os.path.join(DATA, "vc-titles.json")   # read by the 3DS bridge (threeds_bridge.restore_vc_titles)


def vc_save_base(it, did="N3DS"):
    """The cloud save a game's 3DS title pairs with: its save's own name when there's one (as queue_send picks it),
    else the ROM's name."""
    gkey = owners_game_key(it["key"], did)
    with STATE.lock:
        g = next((x for x in STATE.snapshot.get("games", []) if x["key"] == gkey), None)
    roots = [f for f in (g or {}).get("files") or [] if "/" not in f["rel"] and f["rel"].lower().endswith((".sav", ".srm"))]
    return os.path.splitext(roots[0]["rel"] if roots else it["file"])[0]


def write_vc_hints(items):
    """Each library game's 3DS title (a GBA Virtual Console title, a GB/GBC game's own title): its title ID, the game and
    the save it pairs with. The 3DS bridge keeps the same in its own state as it installs one; this is how it gets them
    back if that's lost (as in the 9 Dec power cut, after which those titles stopped syncing)."""
    out = {}
    items = [dict(it) for it in items]
    vc_annotate(items)   # each game's 3DS title is read from beside its ROM on the hub (the library keeps no copy)
    for it in items:
        tid = ((it.get("vc") or {}).get("titleId") or "").lower()
        if tid and (it.get("part") or "game") == "game":
            out[tid] = {"base": vc_save_base(it), "name": game_title(it), "item": it["id"], "system": it["system"]}
    if out != load_json(VC_HINTS, None):
        save_json(VC_HINTS, out)


def queue_vc(it, d, base):
    cia, meta_p = vc_paths(it)
    rom, want, art = vc_wanted(it)
    meta = load_json(meta_p, None)
    vc = {"base": base, "item": it["id"], "name": want["name"]}
    if meta and os.path.exists(cia) and all(meta.get(k) == v for k, v in want.items()):
        j = new_job("install", d["id"], name=want["name"], system="gba", item=it["id"], src=cia, dest=f"(installed) {it['id']}",
                    size=os.path.getsize(cia), vc=dict(vc, tid=meta["titleId"]))
    else:
        j = new_job("convert", d["id"], name=want["name"], system="gba", item=it["id"], how="gba2cia", src=rom, dest=cia,
                    rel=os.path.relpath(cia, lib_cfg()["root"]).replace("\\", "/"), size=it["size"], vc=vc, art=art, want=want, then={"kind": "install"})
        CONVERT_WAKE.set()
    return {"ok": True, "job": j["id"], "vc": True}


def vc_annotate(items):
    """Each GBA game's 3DS version, when one has been made: shown in the game's window (one folder listing)."""
    for sid in ("gba", "gb", "gbc"):
        sysc = lib_system(sid)
        if not sysc:
            continue
        root = os.path.join(lib_cfg()["root"], sysc["folder"], VC_FOLDER)
        try:
            have = set(os.listdir(root))
        except OSError:
            continue
        for it in items:
            if it["system"] == sid:
                stem = os.path.splitext(it["rel"])[0].replace("/", " - ")
                if stem + ".json" in have and stem + ".cia" in have:
                    meta = load_json(os.path.join(root, stem + ".json"), {})
                    it["vc"] = {"titleId": meta.get("titleId"), "built": meta.get("built"), "file": VC_FOLDER + "/" + stem + ".cia"}


# GB and GBC games on a 3DS: each is its own 3DS title with the game built in. The 3DS has no Game Boy hardware, so
# like Nintendo's own Virtual Console titles it carries an emulator (the mgba-forwarder build). Its save is
# /roms/<gb|gbc>/saves/<cloud save's name>.sav on the SD card, synced by the 3DS bridge. Built once, kept beside the
# ROM on the hub like a GBA game's Virtual Console title, built again when the ROM, name, art or save name changes.
GB_UIDS = (0xFE000, 0xFEFFF)   # their title IDs (Virtual Console GBA titles use 0x00F000-0x00FFFF; icons 0xFF400 on)


def gb_forwarder():
    import importlib
    for d in (os.path.join(HERE, ".."), os.path.join(HERE, "..", "bridges", "hub")):   # on the hub / in the repo
        if os.path.exists(os.path.join(d, "forwarder.py")) and os.path.normpath(d) not in sys.path:
            sys.path.insert(0, os.path.normpath(d))
    return importlib.import_module("forwarder")


def gb_titles_available():
    try:
        return gb_forwarder().gba_available()
    except ImportError:
        return False


def queue_gbtitle(it, d, base):
    cia, meta_p = vc_paths(it)
    rom, want, art = vc_wanted(it)
    want["base"] = base   # the save's name on the 3DS: the cloud save's
    meta = load_json(meta_p, None)
    vc = {"base": base, "item": it["id"], "name": want["name"], "system": it["system"]}
    if meta and os.path.exists(cia) and all(meta.get(k) == v for k, v in want.items()):
        j = new_job("install", d["id"], name=want["name"], system=it["system"], item=it["id"], src=cia, dest=f"(installed) {it['id']}",
                    size=os.path.getsize(cia), vc=dict(vc, tid=meta["titleId"]))
    else:
        j = new_job("convert", d["id"], name=want["name"], system=it["system"], item=it["id"], how="mgbatitle", src=rom, dest=cia,
                    rel=os.path.relpath(cia, lib_cfg()["root"]).replace("\\", "/"), size=it["size"], vc=vc, art=art, want=want, then={"kind": "install"})
        CONVERT_WAKE.set()
    return {"ok": True, "job": j["id"], "vc": True}


def gb_build(j):
    """Make a GB/GBC game's 3DS title with makerom and bannertool (run for this job, finished when it returns)."""
    want = j["want"]
    os.makedirs(os.path.dirname(j["dest"]), exist_ok=True)
    with VC_LOCK:
        taken = load_json(VC_TITLES, {})
        tid = next((t for t, rom in taken.items() if rom == want["rom"] and GB_UIDS[0] <= int(t[8:], 16) >> 8 <= GB_UIDS[1]), None)
        if not tid:
            uid = next((u for u in range(GB_UIDS[0], GB_UIDS[1] + 1) if f"{(0x0004000000000000 | u << 8):016x}" not in taken), None)
            if uid is None:
                raise ValueError("no free title ID for the 3DS version")
            tid = f"{(0x0004000000000000 | uid << 8):016x}"
            taken[tid] = want["rom"]
            save_json(VC_TITLES, taken)
    with open(j["src"], "rb") as f:
        rom = f.read()
    ext = os.path.splitext(j["src"])[1].lower()
    try:
        cia, _ = gb_forwarder().build_gb(rom, want["base"] + ext, int(tid[8:], 16) >> 8, want["name"], j.get("art"), j["system"],
                                         f"/roms/{j['system']}/saves")
    except RuntimeError as e:
        raise ValueError(f"couldn't make the 3DS version: {e}")
    with open(j["dest"] + ".rc-part", "wb") as f:
        f.write(cia)
    os.replace(j["dest"] + ".rc-part", j["dest"])
    save_json(os.path.splitext(j["dest"])[0] + ".json", dict(want, titleId=tid, built=datetime.now().astimezone().isoformat()))
    return tid


def vc_build(j):
    """Run gba2cia once for this game (started for this job, finished when it returns; nothing keeps running) and
    record what was built. Returns the title ID."""
    want, name = j["want"], j["want"]["name"]
    os.makedirs(os.path.dirname(j["dest"]), exist_ok=True)
    part = j["dest"] + ".rc-part"
    with VC_LOCK:
        taken = load_json(VC_TITLES, {})
        tid = None
        for attempt in range(64):
            args = [GBA2CIA, "build", j["src"], "-o", part, "-t", name[:64], "-p", "Game Boy Advance"]
            if j.get("art") and os.path.exists(j["art"]):
                args += ["--icon", j["art"], "--banner", j["art"]]
            if tid:   # the ID it picked by itself belongs to another game: the next free one
                args += ["--title-id", tid]
            r = subprocess.run(args, capture_output=True, text=True, timeout=600,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
            if r.returncode != 0:
                raise ValueError("couldn't make the 3DS version: " + (r.stderr or r.stdout).strip()[-300:])
            m = re.search(r"Title ID\s+([0-9A-Fa-f]{16})", r.stdout)
            if not m:
                raise ValueError("the 3DS version was made without a title ID")
            got = m.group(1).lower()
            if taken.get(got, want["rom"]) == want["rom"]:
                tid = got
                break
            used = set(taken)
            uid = next(u for u in range(0xF000, 0x10000) if f"{(0x0004000000000000 | u << 8):016x}" not in used)
            tid = f"{(0x0004000000000000 | uid << 8):016x}"
        else:
            raise ValueError("no free title ID for the 3DS version")
        taken[tid] = want["rom"]
        save_json(VC_TITLES, taken)
    os.replace(part, j["dest"])
    meta_p = os.path.splitext(j["dest"])[0] + ".json"
    save_json(meta_p, dict(want, titleId=tid, built=datetime.now().astimezone().isoformat()))
    return tid


def queue_convert(it, d, conv, then):
    sysc = lib_system(it["system"])
    src = os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))
    out = os.path.join(lib_cfg()["root"], sysc["folder"], *conv["rel"].split("/"))
    if conv["to"] != ".cia":   # the 3DS itself installs encrypted games; emulators need them decrypted
        ready_for_emulators(it, src)
    j = new_job("convert", d["id"], name=game_title(it), system=it["system"], item=it["id"], src=src, dest=out, rel=conv["rel"],
                how=conv["how"], to=conv["to"], size=it["size"], then=then)
    CONVERT_WAKE.set()
    return j


def makerom():
    return os.path.normpath(lib_cfg().get("makerom") or os.path.join(HERE, "..", "tools", "yanbf", "makerom.exe"))


def convert_file(how, src, out):
    """Run the conversion into out + '.rc-part' (the library scan skips those), then put it in place."""
    tmp = out + ".rc-part"
    if os.path.exists(tmp):
        os.remove(tmp)
    tool = makerom()
    if how == "ccitocia":
        return cci_to_cia(src, out, tmp, tool)
    if how == "cxitocia":
        args = ["-f", "cia", "-content", f"{src}:0:0", "-ignoresign", "-target", "p", "-o", tmp]
    elif how == "cxitocci":
        args = ["-f", "cci", "-content", f"{src}:0:0", "-ignoresign", "-target", "p", "-o", tmp]
    else:
        args = ["-" + how, src, "-o", tmp]
    run_makerom(tool, args, tmp, out)


def cci_to_cia(src, out, tmp, tool):
    """A cartridge image (.3ds/.cci) -> .cia. makerom's own -ccitocia rejects good decrypted dumps ("Content 0 Is
    Corrupt"), so the partitions are taken out and built into the .cia as contents: the game, and its manual and
    Download Play child when those are decrypted too. A game whose own partition is still encrypted goes through
    -ccitocia (the 3DS installs encrypted games; makerom only passes them through)."""
    parts = romid.cia_parts(src)
    if not parts or not parts[0][3]:
        return run_makerom(tool, ["-ccitocia", src, "-o", tmp], tmp, out)
    work = os.path.join(HERE, "..", "tmp", "convert-" + hashlib.md5(os.urandom(8)).hexdigest()[:8])
    os.makedirs(work, exist_ok=True)
    try:
        args = ["-f", "cia", "-ignoresign", "-target", "p", "-o", tmp]
        with open(src, "rb") as f:
            for i, off, size, _ in parts:
                piece = os.path.join(work, f"p{i}.{'cxi' if i == 0 else 'cfa'}")
                f.seek(off)
                with open(piece, "wb") as w:
                    left = size
                    while left:
                        b = f.read(min(left, 8 << 20))
                        if not b:
                            raise IOError("the cartridge image is shorter than its partition table says")
                        w.write(b)
                        left -= len(b)
                args += ["-content", f"{piece}:{i}:{i}"]
        run_makerom(tool, args, tmp, out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_makerom(tool, args, tmp, out):
    if not os.path.exists(tool):
        raise IOError("makerom isn't installed on the hub (tools\\yanbf)")
    # below normal priority: a conversion keeps a CPU core busy for a minute or so, and another program comes first
    r = subprocess.run([tool] + args, cwd=os.path.dirname(tool), capture_output=True, timeout=3600,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    if r.returncode != 0 or not os.path.exists(tmp) or os.path.getsize(tmp) < 0x4000:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise IOError("makerom: " + ((r.stderr or r.stdout).decode("utf-8", "replace").strip()[-300:] or f"exit {r.returncode}"))
    os.replace(tmp, out)


CONVERT_WAKE = threading.Event()


def convert_worker():
    """Conversion jobs, one at a time; each queues what it was for (a send or an install) when it's done."""
    while True:
        CONVERT_WAKE.wait(30)
        CONVERT_WAKE.clear()
        for j in sorted((x for x in list_transfers() if x.get("kind") == "convert" and x.get("state") == "queued"), key=lambda x: x["created"]):
            fp = os.path.join(transfers_dir(), j["id"] + ".json")

            def save(**kw):
                j.update(kw, updated=datetime.now().astimezone().isoformat())
                save_json(fp, j)
            save(state="sending", error=None)
            if j.get("how") in ("gba2cia", "mgbatitle"):
                try:
                    if j["how"] == "gba2cia":
                        tid = vc_build(j)
                        new_job("install", j["device"], name=j["name"], system="gba", item=j["item"], src=j["dest"], dest=f"(installed) {j['item']}",
                                size=os.path.getsize(j["dest"]), vc=dict(j["vc"], tid=tid))
                    else:
                        tid = gb_build(j)
                        new_job("install", j["device"], name=j["name"], system=j["system"], item=j["item"], src=j["dest"], dest=f"(installed) {j['item']}",
                                size=os.path.getsize(j["dest"]), vc=dict(j["vc"], tid=tid))
                    save(state="done", sent=j.get("size") or 0)
                except (IOError, OSError, ValueError, subprocess.SubprocessError) as e:
                    try:
                        os.remove(j["dest"] + ".rc-part")
                    except OSError:
                        pass
                    save(state="failed", error=job_failed(j, e, True)[:300], errorDetail=problems.technical(e)[-500:])
                continue
            try:
                if j["how"] == "ciatocci" and romid.cia_can_be_cci(j["src"]) is False and (j.get("then") or {}).get("kind") == "send":
                    # makerom refuses it (an update, DLC, or a game with too many contents): it goes as the .cia
                    src_it = next((x for x in library_items() if x["id"] == j["item"]), None)
                    if not src_it:
                        raise ValueError("That game isn't in the library any more")
                    ready_for_emulators(src_it, j["src"])
                    queue_send(src_it, lib_device(j["device"]), {"icon": j["then"].get("icon", True), "steam": j["then"].get("steam", False)})
                    save(state="done", sent=0)
                    problems.clear(f"job:{j['id']}")
                    continue
                if not os.path.exists(j["dest"]):
                    convert_file(j["how"], j["src"], j["dest"])
                conv = load_json(CONVERTED_FILE, {})
                new_id = f"{j['system']}/{j['rel']}"
                conv[new_id] = {"from": j["item"], "for": j["device"], "at": time.time()}
                save_json(CONVERTED_FILE, conv)
                src_it = next((x for x in library_items() if x["id"] == j["item"]), {})
                made = dict(src_it, id=new_id, file=os.path.basename(j["dest"]), rel=j["rel"], size=os.path.getsize(j["dest"]))
                then = j.get("then") or {}
                d = lib_device(j["device"]) if then.get("kind") != "app" else None
                if then.get("kind") == "app":
                    pass   # for the app's This device: it downloads the new copy itself (device_prepare)
                elif then.get("kind") == "install":
                    new_job("install", d["id"], name=made["name"], system=made["system"], item=new_id, src=j["dest"], dest="(installed)", size=made["size"])
                else:
                    queue_send(made, d, {"icon": then.get("icon", True), "steam": then.get("steam", False)})
                save(state="done", sent=j.get("size") or 0)
                library_items(force=True)   # the converted copy joins the game's files on the hub
                problems.clear(f"job:{j['id']}")
            except (IOError, OSError, ValueError, subprocess.SubprocessError) as e:
                save(state="failed", error=job_failed(j, e, True)[:300], errorDetail=problems.technical(e)[-500:])


def drop_unplayable(it, d):
    """When a playable copy goes to a device, a copy of the same game it can't play (sent before) is taken off it."""
    acc = device_accepts(d["id"], it["system"])
    if not acc:
        return
    st = load_json(os.path.normpath(os.path.join(HERE, d.get("state") or "")), {}) if d.get("state") else {}
    files = (st.get("device") or {}).get("sd") or []
    sent = load_json(SENT_FILE, {})
    by_id = {x["id"]: x for x in library_items()}
    for f in files:
        was = by_id.get(sent.get(f"{d['id']}|{f['path']}"))
        if (was and was.get("gid") == it.get("gid") and was.get("part", "game") == it.get("part", "game")   # never its update or DLC
                and os.path.splitext(f["path"])[1].lower() not in acc):
            try:
                new_job("remove", d["id"], name=was["name"], system=it["system"], dest=f["path"], quiet=True)
            except ValueError:
                pass


def device_file(d, body):
    """A ROM file the device's bridge reported (only those can be removed or backed up)."""
    path = body.get("path") or f"{d['systems'].get(body.get('system'), '')}/{body.get('file', '')}"
    known = d["sd"] if d["sd"] is not None else [{"path": f"{d['systems'].get(sid, '')}/{fn}", "size": size, "system": sid}
                                                  for sid, fs in d["roms"].items() for fn, size in fs.items()]
    f = next((x for x in known if x["path"] == path), None)
    if not f or ".." in path:
        raise ValueError("That game isn't on the device any more - refresh")
    if (lib_system(f.get("system") or "") or {}).get("folders"):   # only its program is listed: the rest would be left behind
        raise ValueError(f"{lib_system(f['system'])['name']} games are whole folders: remove or back this one up by hand for now")
    return f


def lib_remove(body):
    d = lib_device(body["device"])
    if body.get("vc"):   # a GBA Virtual Console title: uninstalled once its save is safely in the cloud
        tid = str(body["vc"]).lower()
        vc = ((load_json(os.path.normpath(os.path.join(HERE, d.get("state") or "")), {}) if d.get("state") else {}).get("device") or {}).get("vcTitles", {}).get(tid)
        if not vc or not re.match(r"^[0-9a-f]{16}$", tid):
            raise ValueError("That game isn't on the device any more - refresh")
        j = new_job("remove", d["id"], name=vc.get("name") or tid, system=vc.get("system", "gba"), dest="vc:" + tid)
        return {"ok": True, "job": j["id"]}
    if body.get("title"):   # an installed 3DS game with its own SD card data: the game and its data folders
        tid = str(body["title"]).lower()
        t = next((x for x in d.get("titles") or [] if x["tid"].lower() == tid), None)
        if not t or t.get("media") != "sd" or not re.match(r"^[0-9a-f]{16}$", tid):
            raise ValueError("That game isn't installed on the device any more - refresh")
        folders = sd_data_roots(tid) if tid.upper() in sd_data_tids() else []
        if not folders:
            raise ValueError("Only games with their own SD card data can be removed from here so far")
        copied = [x for x in list_transfers() if x.get("kind") == "sdtree" and x.get("device") == d["id"] and x.get("state") == "done"
                  and os.path.basename(str(x.get("src") or "").rstrip("/\\")).upper() == tid.upper()]
        name = body.get("name") or CFG.local.get("titleNames", {}).get(tid) or t.get("name") or tid
        j = new_job("remove", d["id"], name=name, system="3ds", dest="title:" + tid, folders=folders,
                    src=os.path.join(lib_cfg()["root"], SD_DATA_FOLDER, tid.upper()),
                    copiedAt=max((x.get("updated") or "" for x in copied), default=None) or None)
        return {"ok": True, "job": j["id"], "folders": folders}
    f = device_file(d, body)   # only files the device reported
    j = new_job("remove", d["id"], name=clean_name(os.path.splitext(f["path"].rsplit("/", 1)[-1])[0]), system=f["system"], dest=f["path"])
    return {"ok": True, "job": j["id"]}


def lib_item_leaving(body):
    """The library file a Delete or Retire is about, and that nothing is using it right now."""
    it = next((x for x in library_items() if x["id"] == body.get("item")), None)
    if not it:
        raise ValueError("That file isn't in the library any more - refresh")
    busy = [j for j in list_transfers() if j.get("state") in ("queued", "sending") and it["id"] in (j.get("item"), j.get("from"))]
    if busy:
        raise ValueError(f"It's being used right now ({busy[0]['kind']} for the {lib_devices_name(busy[0].get('device'))}): try again when that's done")
    return it


def lib_nas_delete(body):
    """Delete one game file from the library, for good. Copies already on devices and every save stay; the
    dashboard just stops linking them to this file."""
    it = lib_item_leaving(body)
    sysc = lib_system(it["system"])
    path = safe_join(os.path.join(lib_cfg()["root"], sysc["folder"]), it["rel"])
    os.remove(path)
    problems.log.info("ROM deleted from the hub: %s/%s by %s", it["system"], it["rel"], (acting() or {}).get("name") or "someone not signed in")
    return lib_item_gone(it)


RETIRED_DIR = "_retired"   # in the library: copies taken out of it by Retire (kept, never read as part of the library)


def lib_nas_retire(body):
    """Retire one copy of a game: an old version kept on the hub but out of the library (moved to _retired, beside
    _replaced, outside the console folders). Nothing is deleted: moved back, it's in the library again. Copies already
    on devices and every save stay, as with Delete."""
    it = lib_item_leaving(body)
    sysc = lib_system(it["system"])
    root = lib_cfg()["root"]
    path = safe_join(os.path.join(root, sysc["folder"]), it["rel"])
    keep = safe_join(os.path.join(root, RETIRED_DIR, sysc["folder"]), it["rel"])
    if os.path.exists(keep):
        stem, ext = os.path.splitext(keep)
        keep = f"{stem} (retired {datetime.now():%Y-%m-%d %H%M%S}){ext}"   # (an earlier retired file of that name stays)
    os.makedirs(os.path.dirname(keep), exist_ok=True)
    for attempt in range(JSON_BUSY_TRIES):   # the virus scanner or the library's own read may have it open a moment
        try:
            os.replace(path, keep)
            break
        except PermissionError:
            if attempt == JSON_BUSY_TRIES - 1:
                raise   # nothing moved: the game stays where it was
            time.sleep(JSON_BUSY_WAIT)
    problems.log.info("ROM retired on the hub: %s/%s -> %s by %s", it["system"], it["rel"], os.path.relpath(keep, root),
                      (acting() or {}).get("name") or "someone not signed in")
    return dict(lib_item_gone(it), kept=os.path.relpath(keep, root).replace(os.sep, "/"))


def lib_item_gone(it):
    """A library file deleted or retired: nothing links to it any more (sends, conversions, its ids, the list)."""
    sent = load_json(SENT_FILE, {})
    if any(v == it["id"] for v in sent.values()):
        save_json(SENT_FILE, {k: v for k, v in sent.items() if v != it["id"]})
    conv = load_json(CONVERTED_FILE, {})
    if any(k == it["id"] or v.get("from") == it["id"] for k, v in conv.items()):
        save_json(CONVERTED_FILE, {k: v for k, v in conv.items() if k != it["id"] and v.get("from") != it["id"]})
    ids = lib_ids()
    with IDS["lock"]:
        if ids.pop(f"{it['system']}/{it['rel']}", None) is not None:
            save_json(IDS_FILE, ids)
    with LIB_LOCK:
        LIB["items"] = [x for x in LIB["items"] if x["id"] != it["id"]]
    return {"ok": True, "freed": it["size"]}


REPLACED_DIR = "_replaced"   # in the library: the version a Replace took out (the latest one per file)
REPLACE_MAX = 16 * 2 ** 30   # the biggest new version that can be uploaded


def same_game(system, old_path, new_path):
    """Is the new file the same game as the old one, by what's inside them (never their names)? A ROM hack's next
    release keeps its base game's code, so it passes. {"same": True | False | None (can't tell), "old", "new"}."""
    a, b = romgroups.identify(system, old_path), romgroups.identify(system, new_path)

    def label(i):
        sw = ", ".join(str(t.get("tid") if isinstance(t, dict) else t).upper() for t in (i.get("titles") or [])[:2])
        return " · ".join(str(x) for x in (i.get("serial"), i.get("internal"), i.get("tid"), i.get("discId"), sw) if x) or "unknown"
    out = {"old": label(a), "new": label(b), "same": None}
    if a.get("serial") and b.get("serial"):                       # GBA, DS, N64: the game code in the header
        out["same"] = a["serial"] == b["serial"]
    elif system in ("gb", "gbc") and a.get("internal") and b.get("internal"):   # Game Boy: only its title
        out["same"] = a["internal"] == b["internal"]
    elif a.get("tid") and b.get("tid"):                           # 3DS, Xbox 360: the title ID (updates and DLC fold in)
        base = romid.n3ds_base if system == "3ds" else (lambda t: t)
        out["same"] = base(a["tid"]).lower() == base(b["tid"]).lower()
    elif a.get("discId") and b.get("discId"):                     # GameCube, Wii: the disc ID's game part (any region)
        out["same"] = a["discId"][:3] == b["discId"][:3]
    elif a.get("titles") and b.get("titles"):                     # Switch: any title ID's game in common
        ids = lambda i: {str(t.get("tid") if isinstance(t, dict) else t).lower()[:12] for t in i["titles"]}   # noqa: E731
        out["same"] = bool(ids(a) & ids(b))
    return out


PENDING_REPLACE = {}   # token -> {item, tmp, name, user, at}: an upload that looked like a different game, waiting for a yes
PENDING_LOCK = threading.Lock()


def lib_replace_confirm(body):
    """Yes, replace it anyway (the upload that looked like a different game, kept for 30 minutes)."""
    with PENDING_LOCK:
        p = PENDING_REPLACE.pop(str(body.get("token") or ""), None)
    if not p or p["user"] != (current_user() or {}).get("id"):
        raise ValueError("That upload has expired: choose the file again")
    return dict(lib_replace(p["item"], p["tmp"], p["name"]), checked=False)


def prune_pending_replaces():
    with PENDING_LOCK:
        for k, p in list(PENDING_REPLACE.items()):
            if time.time() - p["at"] > 30 * 60:
                PENDING_REPLACE.pop(k)
                try:
                    os.remove(p["tmp"])
                except OSError:
                    pass


def replace_targets(item_id):
    """The device copies of a library game file (the files on devices the ROMs tab links to it) that an update can refresh:
    everyone's for the admin, your own devices' for anyone else."""
    out = []
    me_ = current_user()
    for d in library_snapshot()["devices"]:
        if me_ and not is_admin(me_) and device_owner(d["id"]) != me_["id"]:
            continue
        for gm in d.get("games", []):
            if gm.get("item") == item_id and gm.get("kind") == "file" and gm.get("path"):
                out.append({"device": d["id"], "name": d["name"], "path": gm["path"], "owner": device_owner(d["id"])})
    return out


def lib_replace(item_id, tmp, filename):
    """Swap a newer version of a game in on the hub (a ROM hack's next release, say): it takes the old file's exact name,
    so every save keeps pairing with it; the old version is kept in _replaced. Copies converted from the old one are
    dropped (they're made again when needed). Returns the devices holding the old copy, to update if wanted."""
    it = next((x for x in library_items() if x["id"] == item_id), None)
    if not it:
        raise ValueError("That file isn't in the library any more - refresh")
    ext, old_ext = os.path.splitext(str(filename))[1].lower(), os.path.splitext(it["file"])[1].lower()
    if ext != old_ext:
        raise ValueError(f"The new version needs to be a {old_ext} file, like the one it replaces")
    busy = [j for j in list_transfers() if j.get("state") in ("queued", "sending") and it["id"] in (j.get("item"), j.get("from"))]
    if busy:
        raise ValueError(f"It's being used right now ({busy[0]['kind']} for the {lib_devices_name(busy[0].get('device'))}): try again when that's done")
    sysc = lib_system(it["system"])
    root = lib_cfg()["root"]
    path = safe_join(os.path.join(root, sysc["folder"]), it["rel"])
    keep = safe_join(os.path.join(root, REPLACED_DIR, sysc["folder"]), it["rel"])
    os.makedirs(os.path.dirname(keep), exist_ok=True)
    if os.path.exists(keep):
        os.remove(keep)
    for attempt in range(JSON_BUSY_TRIES):   # the virus scanner or the library's own read may have it open a moment
        try:
            os.replace(path, keep)
            break
        except PermissionError:
            if attempt == JSON_BUSY_TRIES - 1:
                raise   # nothing moved: the game stays where it was
            time.sleep(JSON_BUSY_WAIT)
    try:
        os.replace(tmp, path)
    except OSError:
        os.replace(keep, path)   # put the old one back rather than leave nothing
        raise
    conv = load_json(CONVERTED_FILE, {})
    stale = [k for k, v in conv.items() if v.get("from") == it["id"]]
    if stale:   # converted from the old version: dropped, made again from the new one when needed
        for k in stale:
            old = next((x for x in library_items() if x["id"] == k), None)
            if old:
                try:
                    os.remove(safe_join(os.path.join(root, lib_system(old["system"])["folder"]), old["rel"]))
                except (OSError, ValueError, TypeError):
                    pass
        save_json(CONVERTED_FILE, {k: v for k, v in conv.items() if k not in stale})
    ids = lib_ids()
    with IDS["lock"]:
        if ids.pop(f"{it['system']}/{it['rel']}", None) is not None:
            save_json(IDS_FILE, ids)
    with LIB_LOCK:
        LIB["built"] = 0.0   # read the library again (in the background): the new version's size, what's inside it
    return {"ok": True, "kept": f"{REPLACED_DIR}/{sysc['folder']}/{it['rel']}", "devices": replace_targets(it["id"])}


def lib_replace_push(body):
    """After a Replace: send the new version over the copies on the devices picked (same place, same name)."""
    it = next((x for x in library_items() if x["id"] == body.get("item")), None)
    if not it:
        raise ValueError("That file isn't in the library any more - refresh")
    sysc = lib_system(it["system"])
    src = safe_join(os.path.join(lib_cfg()["root"], sysc["folder"]), it["rel"])
    size = os.path.getsize(src)
    known = {(t["device"], t["path"]) for t in replace_targets(it["id"])}
    queued, problems = [], []
    for want in body.get("devices") or []:
        did, dest = want.get("device"), want.get("path")
        if (did, dest) not in known:   # only a copy of this game, where it already is
            problems.append(f"{lib_devices_name(did)}: it doesn't have this game")
            continue
        try:
            j = new_job("send", did, name=game_title(it), system=it["system"], item=it["id"], src=src, dest=dest, size=size,
                        save=None, icon=False, art=None, steam=False, update=True)
            queued.append(j["id"])
        except ValueError as e:
            problems.append(f"{lib_devices_name(did)}: {e}")
    LINK_WAKE.set()
    return {"ok": True, "queued": len(queued), "problems": problems}


def lib_backup(body):
    """Copy a game from a device into the library folder for its system."""
    d = lib_device(body["device"])
    f = device_file(d, body)
    fn = f["path"].rsplit("/", 1)[-1]
    sysc = lib_system(f["system"])
    if not sysc:
        raise ValueError("The hub has no library folder for that kind of game")
    dest = os.path.join(lib_cfg()["root"], sysc["folder"], fn)
    if os.path.exists(dest):
        raise ValueError(f"The hub already has {fn} in {sysc['folder']}")
    j = new_job("backup", d["id"], name=clean_name(os.path.splitext(fn)[0]), system=f["system"], src=f["path"], dest=dest, size=f["size"])
    return {"ok": True, "job": j["id"]}


class ClientGone(Exception):
    """The browser went (page closed or reloaded, phone asleep) before its answer was sent. Not a problem on the hub."""


CLIENT_GONE = ClientGone


def api_failed(path, u, e):
    """A request from the page that broke in a way nobody expected: the traceback in the log, a line on the admin's
    problems list, and something readable back to the page."""
    problems.log.error("%s by %s failed:\n%s", path, (u or {}).get("id"), traceback.format_exc().rstrip())
    problems.report(f"api:{path}", f"Something went wrong on the hub with {path}", detail=problems.technical(e), level="error",
                    hint="The full error is in the log (Problems -> Download the log).")
    return problems.explain(e, "That didn't work") + " (it's been logged for the admin)"


def problems_dismiss(body):
    """Someone's seen these: off their list (they come back if they happen again). Only their own, unless the admin."""
    u = current_user()
    keys = [str(k) for k in body.get("keys") or []]
    if not is_admin(u):
        mine = {p["key"] for p in problems.listing(u["id"], False)}
        keys = [k for k in keys if k in mine]
    problems.dismiss(keys)
    return {"ok": True}


def lib_cancel(body):
    fp = os.path.join(transfers_dir(), os.path.basename(body["id"]) + ".json")
    j = load_json(fp, None)
    if not j:
        raise ValueError("already gone")
    if j.get("state") == "sending" and not j.get("waiting"):
        raise ValueError("It's already moving - it will finish on its own")
    if j.get("waiting") and j.get("kind") == "steam":   # a Steam request waiting for someone's PC: taken back out of their folder
        steam_takeback(j)
    elif j.get("waiting") and j.get("kind") in ("backup", "remove"):   # a game being brought over from someone's device: not let through any more
        link = link_for(j.get("device"))
        if link and hasattr(link, "allow"):
            link.allow(j.get("src") or j.get("dest"), on=False)
    os.remove(fp)   # a queued job is cancelled; a finished or failed one is dismissed
    problems.dismiss([f"job:{j['id']}"])
    return {"ok": True}



# ---------------------------------------------------------------- 3DS: mods, installing games, GodMode9 backups

def mod_catalog():
    """Mods kept on the hub (Mods/3DS/<mod>/mod.json), each with the files for every game version and variant."""
    root = lib_cfg().get("mods")
    out = []
    for name in sorted(os.listdir(root)) if root and os.path.isdir(root) else []:
        if name.startswith((".", "_")):   # one being uploaded, or taken away
            continue
        m = load_json(os.path.join(root, name, "mod.json"), None)
        if m:
            out.append(dict(m, id=name, dir=os.path.join(root, name), system=m.get("system") or "3ds"))
    return out


MODS_ON_FILE = os.path.join(DATA, "mods-on.json")   # device -> {title id: its mod}, for PCs and phones (a 3DS's bridge says its own)
MOD_MAX = 4 * 2 ** 30
MOD_TOP = {"romfs", "exefs", "code.ips", "code.bps", "exheader.bin", "banner.bin", "icon.bin", "logo.bin"}   # what Luma3DS and Azahar load


def mod_files(names):
    """A mod zip's file names, laid out from the game's mod folder: a folder the zip wraps everything in, and a
    luma/titles/<title id>/ or <title id>/ path, are taken off. Raises if it isn't a 3DS mod."""
    names = [n.replace("\\", "/").lstrip("/") for n in names if n and not n.endswith("/")]
    for n in names:
        if ".." in n.split("/") or ":" in n:
            raise ValueError("The zip has a file outside its own folder: it can't be used")
    while names and all("/" in n for n in names) and len({n.split("/")[0].lower() for n in names}) == 1 \
            and names[0].split("/")[0].lower() not in MOD_TOP:
        names = [n.split("/", 1)[1] for n in names]
    if not names or not all(n.split("/")[0].lower() in MOD_TOP for n in names):
        raise ValueError("That doesn't look like a 3DS mod: it needs a romfs or exefs folder, or a code.ips / code.bps "
                         "(the files that go in /luma/titles/<title id>/)")
    return names


def group_title(gid, items):
    games = [it for it in items if (it.get("part") or "game") == "game"] or items
    return (CFG.local.get("groupNames") or {}).get(gid) or romgroups.group_name(gid.split(":", 1)[0], gid, games)


def mod_upload(gid, name, version, about, zpath, u):
    """A mod uploaded on a game's Mods & updates tab (a zip, laid out as it goes in /luma/titles/<title id>/):
    unpacked into Mods/3DS/<name>/ beside the others, with its mod.json, for every 3DS copy of the game. Returns its id."""
    with LIB_LOCK:
        items = [it for it in LIB["items"] if it.get("gid") == gid]
    tids = sorted({romid.n3ds_base(it["tid"]).upper() for it in items
                   if it.get("tid") and it["system"] == "3ds" and (it.get("part") or "game") == "game"})
    if not tids:
        raise ValueError("Mods can be added to 3DS games for now (Luma3DS on the 3DS, Azahar on the PC and phone)")
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", (name or "").strip())[:80].strip(". ")
    if not name:
        raise ValueError("Give the mod a name")
    root = lib_cfg().get("mods")
    if not root:
        raise ValueError("The hub has no Mods folder set up")
    game = group_title(gid, items)
    with zipfile.ZipFile(zpath) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if sum(i.file_size for i in infos) > MOD_MAX:
            raise ValueError("That mod is too big (4 GB at most unpacked)")
        rels = mod_files([i.filename for i in infos])
        mid = name if game and game.lower() in name.lower() else f"{name} ({game})"
        mid = re.sub(r'[<>:"/\\|?*]', "", mid)[:100].strip(". ")
        dest, k = os.path.join(root, mid), 2
        while os.path.exists(dest):
            dest, k = os.path.join(root, f"{mid} ({k})"), k + 1
        part = os.path.join(root, "." + os.path.basename(dest) + ".part")
        shutil.rmtree(part, ignore_errors=True)
        files = os.path.join(part, "standard", "any", "files")
        for i, rel in zip(infos, rels):
            out = safe_join(files, rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with z.open(i) as src, open(out, "wb") as f:
                shutil.copyfileobj(src, f, 2 ** 20)
    rels = sorted(rels)
    meta = {"name": name, "version": (version or "").strip()[:40], "game": game, "about": (about or "").strip()[:400],
            "system": "3ds", "gid": gid, "titleIds": tids, "uploaded": {"by": u.get("name") or u["id"], "id": u["id"], "at": now_iso()},
            "variants": [{"id": "standard", "name": "Standard"}], "gameVersions": [{"id": "any", "name": "Any version"}],
            "targets": {"3ds": {"from": "standard/any/files", "files": rels, "to": "/luma/titles/{tid}"},
                        "azahar": {"from": "standard/any/files", "files": rels, "to": "load/mods/{tid}"}}}
    save_json(os.path.join(part, "mod.json"), meta)
    os.replace(part, dest)
    problems.log.info("mod %s added for %s by %s (%d files)", os.path.basename(dest), game, meta["uploaded"]["by"], len(rels))
    return os.path.basename(dest)


def lib_mod_delete(body):
    """POST /api/library/mod-delete {mod}: the admin, or whoever uploaded it, takes a mod off the hub. It's moved into
    Mods/3DS/_removed (deleted a week later, like every other copy); devices that have it keep it."""
    m = next((x for x in mod_catalog() if x["id"] == body.get("mod")), None)
    if not m:
        raise ValueError("That mod isn't on the hub any more")
    u = acting() or {}
    if not is_admin() and (m.get("uploaded") or {}).get("id") != u.get("id"):
        raise Refused("Only the admin, or whoever added it, can take a mod away")
    gone = os.path.join(os.path.dirname(m["dir"]), "_removed")
    os.makedirs(gone, exist_ok=True)
    os.replace(m["dir"], os.path.join(gone, f"{m['id']}~{datetime.now():%Y%m%d-%H%M%S}"))
    problems.log.info("mod %s taken off the hub by %s", m["id"], u.get("name") or "someone")
    return {"ok": True}


def prune_removed_mods():
    """Mods taken away more than KEEP_DAYS ago are deleted."""
    root = lib_cfg().get("mods")
    gone = os.path.join(root, "_removed") if root else None
    if not gone or not os.path.isdir(gone):
        return
    for fn in os.listdir(gone):
        m = re.search(r"~(\d{8}-\d{6})$", fn)
        if m and time.time() - datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").timestamp() > KEEP_DAYS * 86400:
            shutil.rmtree(os.path.join(gone, fn), ignore_errors=True)


def mods_on(did):
    return load_json(MODS_ON_FILE, {}).get(did) or {}


def note_mod_on(did, tid, rec):
    on = load_json(MODS_ON_FILE, {})
    if rec:
        on.setdefault(did, {})[tid] = rec
    else:
        (on.get(did) or {}).pop(tid, None)
    save_json(MODS_ON_FILE, on)


def azahar_user_dir(dc):
    """Azahar's user folder on a PC or phone the hub reaches (the folder its sdmc is in), or None."""
    sd = (dc.get("azahar") or "").replace("\\", "/").rstrip("/")
    return posixpath.dirname(sd) if sd and dc.get("via") and posixpath.dirname(sd) not in ("", "/") else None


def lib_mod(body):
    """Install a mod for a 3DS game: on a 3DS through Luma3DS game patching (/luma/titles/<title id>/), on a PC or phone
    the hub reaches into Azahar's load/mods/<title id>/ (beside its sdmc folder)."""
    d = lib_device(body["device"])
    dc = lib_cfg().get("devices", {}).get(d["id"]) or {}
    m = next((x for x in mod_catalog() if x["id"] == body["mod"]), None)
    if not m:
        raise ValueError("That mod isn't on the hub any more")
    tid = body["tid"].upper()
    if tid not in [t.upper() for t in m.get("titleIds", [])]:
        raise ValueError("That mod is for a different game")
    variant = body.get("variant") or m["variants"][0]["id"]
    ver = body.get("gameVersion") or m["gameVersions"][0]["id"]
    if d["type"] == "n3ds":
        tgt, base = m["targets"]["3ds"], ""
    elif azahar_user_dir(dc) and m["targets"].get("azahar"):
        tgt, base = m["targets"]["azahar"], azahar_user_dir(dc) + "/"
    else:
        raise ValueError(f"The {d['name']} can't take 3DS mods (a 3DS can, or a PC or phone with Azahar set up)")
    src_dir = os.path.join(m["dir"], *tgt["from"].format(variant=variant, gameVersion=ver).split("/"))
    files = []
    for fn in tgt["files"]:
        use = fn
        for opt in m.get("options", []):
            if opt["id"] in (body.get("options") or []):
                use = opt.get("replaces", {}).get(fn, use)
        src = os.path.join(src_dir, use)
        if not os.path.exists(src):
            raise ValueError(f"The mod has no {use} for that game version")
        files.append({"src": src, "dest": f"{base}{tgt['to'].format(tid=tid)}/{fn}", "size": os.path.getsize(src)})
    j = new_job("mod", d["id"], name=f"{m['name']} for {m.get('game', tid)}", tid=tid, mod=m["id"], variant=variant, gameVersion=ver,
                options=body.get("options") or [], files=files, dest=f"{base}{tgt['to'].format(tid=tid)}", size=sum(f["size"] for f in files))
    return {"ok": True, "job": j["id"]}


def icon_art(it):
    """Box art for a GBA game's HOME Menu icon (GBA ROMs have no icon of their own); None if there's none."""
    try:
        return boxart_for(it)
    except (OSError, ValueError, KeyError):
        return None


def lib_icon(body):
    """A HOME Menu icon for a DS or GBA game already on the 3DS."""
    d = lib_device(body["device"])
    f = device_file(d, body)
    if f["system"] not in ("nds", "gba"):
        raise ValueError("HOME Menu icons are for DS and GBA games")
    fn = f["path"].rsplit("/", 1)[-1]
    name = body.get("name") or clean_name(os.path.splitext(fn)[0])
    art = None
    if f["system"] == "gba":
        it = next((x for x in library_items() if x["id"] == body.get("item")), None) if body.get("item") else None
        art = icon_art(it or {"system": "gba", "file": fn, "official": None, "key": lib_key("gba", name), "name": name})
    j = new_job("icon", d["id"], name=name, dest=f["path"], art=art)
    return {"ok": True, "job": j["id"]}


def lib_role(body):
    """Mark something on a device as not a game (it moves to the device's apps list) or as a game again."""
    if body.get("tid"):
        tid = body["tid"].lower()
        if not re.match(r"^[0-9a-f]{16}$", tid):
            raise ValueError("bad title")
        key = "tid:" + tid
    else:
        d = lib_device(body["device"])
        key = f"{d['id']}|{device_file(d, body)['path']}"
    role = body.get("role")
    if role not in ("game", "app", None):
        raise ValueError("role is 'game' or 'app'")

    def upd(l):
        r = l.setdefault("roles", {})
        if role:
            r[key] = role
        else:
            r.pop(key, None)   # back to what the device itself says
    CFG.update_local(upd)
    return {"ok": True}


def lib_rename_title(body):
    """Show an installed game under another name (e.g. Pokemon Unbound, installed as 'Pokemon FireRed')."""
    tid = body["tid"].lower()
    if not re.match(r"^[0-9a-f]{16}$", tid):
        raise ValueError("bad title")
    name = (body.get("name") or "").strip()[:80]

    def upd(l):
        n = l.setdefault("titleNames", {})
        if name:
            n[tid] = name
        else:
            n.pop(tid, None)
    CFG.update_local(upd)
    return {"ok": True}


def lib_group_name(body):
    """A display name for a game in the library, shown everywhere on the dashboard (and used for Steam shortcuts and
    box art). The files on the hub and on devices, and the saves that pair with them, keep their own names."""
    gid = str(body.get("gid") or "").strip()
    if not re.match(r"^[a-z0-9]+:\S{1,200}$", gid):
        raise ValueError("bad game")
    name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:80]

    def upd(l):
        n = l.setdefault("groupNames", {})
        if name:
            n[gid] = name
        else:
            n.pop(gid, None)
    CFG.update_local(upd)
    return {"ok": True, "name": name or None}


def lib_unmod(body):
    d = lib_device(body["device"])
    tid = body["tid"].upper()
    if not re.match(r"^[0-9A-F]{16}$", tid):
        raise ValueError("bad title")
    dc = lib_cfg().get("devices", {}).get(d["id"]) or {}
    if d["type"] == "n3ds":
        dest = f"/luma/titles/{tid}"
    elif azahar_user_dir(dc):
        dest = f"{azahar_user_dir(dc)}/load/mods/{tid}"
    else:
        raise ValueError(f"The {d['name']} has no 3DS mods")
    j = new_job("unmod", d["id"], name=f"Mods for {body.get('name') or tid}", tid=tid, dest=dest)
    return {"ok": True, "job": j["id"]}


INSTALLED_SEEN = {"at": 0, "map": {}}


def installed_from():
    """{(device, NAS item id): when the dashboard last installed that file there} from the finished install jobs, read at
    most every 30 s. A file on the hub that changed after that is offered as an Update (see the device's titles)."""
    if time.time() - INSTALLED_SEEN["at"] > 30:
        m = {}
        for j in list_transfers():
            if j.get("kind") == "install" and j.get("state") == "done" and j.get("item"):
                try:
                    t = datetime.fromisoformat(j.get("updated") or j.get("created")).timestamp()
                except (TypeError, ValueError):
                    continue
                k = (j.get("device"), j["item"])
                m[k] = max(m.get(k, 0), t)
        INSTALLED_SEEN.update(at=time.time(), map=m)
    return INSTALLED_SEEN["map"]


def lib_install(body):
    """Install a 3DS game from the library on the 3DS (a .cia goes straight in through the module)."""
    it = next((x for x in library_items() if x["id"] == body["item"]), None)
    if not it or it["system"] != "3ds":
        raise ValueError("That isn't a 3DS game in the library")
    d = lib_device(body["device"])
    sysc = lib_system("3ds")
    src = os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))
    # A .cia goes straight into the 3DS's installer; a .3ds / .cxi is converted to .cia on the hub first.
    need = it.get("installSize") or it["size"]
    if d["free"] is not None and d["free"] < need + 16 * 1024 * 1024:
        raise ValueError(f"Not enough space on the {d['name']}: installing this needs about {need / 1048576:.0f} MB free, "
                         f"and it has {d['free'] / 1048576:.0f} MB. A bigger SD card fixes this.")
    use, conv = pick_format(it, d["id"])
    if conv:
        j = queue_convert(it, d, conv, then={"kind": "install"})
        return {"ok": True, "job": j["id"], "converting": conv["to"], "sdData": queue_sd_data(it, d)}
    src = os.path.join(lib_cfg()["root"], sysc["folder"], *use["rel"].split("/"))
    j = new_job("install", d["id"], name=use["name"], system="3ds", item=use["id"], src=src, dest="(installed)", size=use["size"])
    INSTALLED_SEEN["at"] = 0   # its Update button goes once this is done
    return {"ok": True, "job": j["id"], "cloudSave": cloud_save_for(it, d["id"]), "sdData": queue_sd_data(it, d)}


def cloud_save_for(it, did):
    """Whether this 3DS game has a save in the cloud for the 3DS's owner (it goes over once the game has been started
    on the 3DS). Only their own saves count: someone else's save never goes to it."""
    tid = (it.get("tid") or "").lower()
    if len(tid) != 16:
        return False
    key = owners_game_key("3ds:" + tid[8:], did)
    with STATE.lock:
        return any(g["key"] == key for g in STATE.snapshot.get("games", []))


GM9_FILE = os.path.join(DATA, "gm9-backup.json")


GM9_MARGIN = 24 * 1024 * 1024   # left free on the SD card during a run


DUMP_SIZES_FILE = os.path.join(DATA, "dump-sizes.json")   # title ID -> size of a backup of it seen before


def known_size(tid):
    """How big a backup of this title is, when the 3DS can't say (a game card reports 0): from a copy on the hub, an
    earlier backup's copy job, or the sizes remembered from those (the hub copy may have been deleted since)."""
    tid = tid.lower()
    sizes = load_json(DUMP_SIZES_FILE, {})
    with LIB_LOCK:
        found = [(x["file"], x["size"]) for x in LIB["items"] if x.get("gid") == "3ds:" + tid and x.get("part", "game") == "game"]
    for j in list_transfers():
        m = re.search(r"([0-9A-Fa-f]{16})", os.path.basename(j.get("dest") or ""))
        if j.get("kind") == "collect" and j.get("state") == "done" and m and romid.n3ds_base(m.group(1)) == tid and j.get("size"):
            found.append((j["dest"], j["size"]))
    # what GodMode9 writes is a .cia: its size is the one to plan with. A .3ds may be a full, untrimmed cartridge
    # image (up to 4 GB for a 1 GB game), so it only counts when there's no .cia, and then the smallest one
    cia = [s for f, s in found if f.lower().endswith(".cia")]
    size = max(cia) if cia else min((s for _, s in found), default=0)
    if size and size != sizes.get(tid):
        sizes[tid] = size
        save_json(DUMP_SIZES_FILE, sizes)
    return sizes.get(tid) or 0


def gm9_batch(entries, free):
    """The games that fit on the SD card this run: GodMode9 writes every backup there before the 3DS copies them to the
    NAS, so a run is limited to the free space. A cartridge runs on its own (GodMode9 reads the one in the slot); its size
    is known from an earlier backup of the game, otherwise not until it's read."""
    budget = (free or 0) - GM9_MARGIN if free is not None else None
    run, used = [], 0
    for e in entries:
        if e.get("kind") == "install":
            run.append(e)
            continue
        size = e.get("size") or 0
        if budget is not None and size and used + size > budget:
            continue   # doesn't fit (alongside the others) this run; a smaller one still might
        if e.get("media") == "card" or not size:
            if not any(x.get("kind") != "install" for x in run):
                run.append(e)
            break
        run.append(e)
        used += size
    return run


def gm9_file(did):
    """Each 3DS's own GodMode9 backup list (the admin's first 3DS keeps the original file)."""
    return GM9_FILE if did in (None, "N3DS") else os.path.join(DATA, f"gm9-backup-{did}.json")


def gm9_write(entries, d):
    for x in list_transfers():   # only the newest script (or its removal) matters: drop older queued ones of either kind
        if x.get("device") == d["id"] and x.get("state") == "queued" and (x.get("kind") == "gm9script" or (x.get("kind") == "remove" and x.get("dest") == "/gm9/scripts/Retro Cloud backup.gm9")):
            try:
                os.remove(os.path.join(transfers_dir(), x["id"] + ".json"))
            except OSError:
                pass
    entries = [e if e.get("size") or e.get("kind") == "install" else dict(e, size=known_size(e["tid"])) for e in entries]
    run = gm9_batch(entries, d.get("free"))
    pending = load_json(gm9_file(d["id"]), {"entries": []})
    pending.update(entries=entries, run=[e["tid"] for e in run])
    save_json(gm9_file(d["id"]), pending)
    # the script always stays in GodMode9's Scripts menu: with nothing that can run, it says why on the 3DS screen
    new_job("gm9script", d["id"], name="GodMode9 script", dest="/gm9/scripts/Retro Cloud backup.gm9",
            text=gm9_script(run) if run else gm9_idle_script(entries, d.get("free")))


def gm9_idle_script(entries, free):
    """The backup script when there's nothing it can do right now: it explains, and changes nothing."""
    say = lambda s: s.replace('"', "'")
    if entries:
        e = entries[0]
        msg = (f"Retro Cloud: not enough space.\\n\\n{say(e['name'])[:60]} needs\\n{(e.get('size') or 0) / 1048576:.0f} MB free on the SD card,\\n"
               f"which has {(free or 0) / 1048576:.0f} MB free.\\n\\nFree some space (the dashboard can\\nremove games that are on the hub),\\nthen run this again.")
    else:
        msg = ("Retro Cloud: nothing to back up.\\n\\nOn the dashboard: ROMs, New 3DS,\\nopen a game and choose\\n'Back up to the library'.\\n\\n"
               "Then run this again.")
    return f"# Retro Cloud backup, made by the dashboard {datetime.now():%d %b %Y %H:%M}: nothing can run yet\necho \"{msg}\"\n"


def gm9_script(entries):
    # GodMode9 refuses a script line longer than a few hundred characters, so the opening message only gives a count;
    # the games are listed on the dashboard (and as comments below)
    backups = [e for e in entries if e.get("kind") != "install"]
    installs = len(entries) - len(backups)
    mb = sum(e.get("size") or 0 for e in backups) / 1048576
    what = ", ".join(x for x in (f"back up {len(backups)} game{'s' if len(backups) != 1 else ''}" + (f" ({mb:.0f} MB)" if mb else "") if backups else "",
                                 f"install {installs} game{'s' if installs != 1 else ''}" if installs else "") if x)
    lines = ["# Retro Cloud backup, made by the dashboard " + datetime.now().strftime("%d %b %Y %H:%M"),
             "# Each game is saved to the GodMode9 output folder; the 3DS copies it to the hub on its next check-in.",
             *[f"#   {e['name']}" for e in entries],
             f'echo "Retro Cloud: {what}.\\n\\nIt can take a few minutes per game.\\nPress (A) to start."']
    for i, e in enumerate(entries):
        if e.get("kind") != "install":   # if this game's backup fails, GodMode9 shows this instead of "build CIA failed"
            need = f"\\n(needs {e['size'] / 1048576:.0f} MB free)" if e.get("size") else ""
            card = "\\nIs the card in the slot?" if e["media"] == "card" else ""
            lines.append(f'set ERRORMSG "Retro Cloud: backup failed:\\n{e["name"].replace(chr(34), chr(39))[:30]}\\n\\n'
                         f'Usually the SD card is too full{need}.{card}\\nFree space, then run this again."')
        if e.get("kind") == "install":   # a .3ds/.cxi the dashboard copied to the SD card
            lines += [f'install "0:{e["path"]}"', f'rm "0:{e["path"]}"']
        elif e.get("kind") == "dscart":
            lines[-1] = ('set ERRORMSG "Retro Cloud: the DS cartridge\\ncouldn\'t be read.\\n\\nIs it in the slot?\\n'
                         'Take it out, put it back,\\nthen run this again."')
            # quoted: a DS cartridge's file name has spaces in it ("<code> <title>.nds")
            lines += [f"find -f C:/*.nds DSCART{i}", f'strsplit DSNAME{i} "$[DSCART{i}]" "/"', f'cp -w "$[DSCART{i}]" "0:/gm9/out/$[DSNAME{i}]"',
                      f"if find C:/*.sav DSSAV{i}", f'strsplit DSSAVN{i} "$[DSSAV{i}]" "/"', f'cp -w "$[DSSAV{i}]" "0:/gm9/out/$[DSSAVN{i}]"', "end"]
        elif e["media"] == "card":
            lines += [f"find C:/*.3ds CART{i}", f'buildcia "$[CART{i}]"']
        elif e["tid"][:8].lower() == "00048004":   # DSiWare lives in the DSi part of the NAND (2:), as 00030004
            lines += [f"find 2:/title/00030004/{e['tid'][8:].lower()}/content/*.tmd T{i}", f'buildcia "$[T{i}]"']
        else:
            lines += [f"find A:/title/{e['tid'][:8].lower()}/{e['tid'][8:].lower()}/content/*.tmd T{i}", f'buildcia "$[T{i}]"']
    lines += ['echo "Done. Press (A) to restart.\\nThe backups go to the hub\\non the next check-in."', "reboot"]
    return "\n".join(lines) + "\n"


DS_CART_ROOM = 512 * 2 ** 20   # the biggest DS cartridge: the room a DS cartridge backup needs on the SD card


# ---------------------------------------------------------------- 3DS game updates (and DLC): the 3DS's version everywhere
# The 3DS bridge lists the updates installed on each 3DS with their versions (module 13). When a 3DS has a newer one than
# the hub, it goes on that 3DS's GodMode9 backup list by itself and the dashboard says what to do (GodMode9 is the only
# thing that can turn an installed title into a file). Once the update is on the hub, it's unpacked into the owner's
# Azahar cloud folder (3DS (Citra-Azahar)/Nintendo 3DS/.../title/0004000e/<id>/content/: where Azahar keeps installed
# updates). That folder's Syncthing ignores updates and DLC (UPD_HUB_IGNORE), so they're kept there on the hub but never
# handed to every device: the dashboard sends each one only to the Azahar devices that have its game (updates_to_devices),
# and takes it off one that doesn't. Each step is checked by version, so it happens once.
UPD_KINDS = ("0004000e", "0004008c")   # updates, DLC
NAS_VERSIONS = {}   # (path, size, mtime) -> cia_tmd; the hub's update files are read once each
UPD_LOCK = threading.Lock()
UPD_BUSY = {"copying": None}


def fmt_version(v):
    return f"v{v >> 10}.{(v >> 4) & 0x3F}.{v & 0xF}" if v is not None else "none"


def nas_updates(items=None):
    """tid -> (version, item, path) of the newest update/DLC file on the hub for each title."""
    sysc = lib_system("3ds")
    if not sysc:
        return {}
    out = {}
    if items is None:
        with LIB_LOCK:
            items = list(LIB["items"]) if LIB["built"] else []
    for it in items:
        tid = (it.get("tid") or "").lower()
        if it["system"] != "3ds" or tid[:8] not in UPD_KINDS or not it["file"].lower().endswith(".cia"):
            continue
        path = os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))
        parts = cia_tmd_of(it, path)
        if parts and parts["tid"] == tid and (tid not in out or parts["version"] > out[tid][0]):
            out[tid] = (parts["version"], it, path)
    return out


def cloud_title_dir(owner, tid):
    root = folder_path(user_folder("3ds-citra", owner))
    z = "0" * 32
    return os.path.join(root, "Nintendo 3DS", z, z, "title", tid[:8], tid[8:], "content")


def cloud_version(owner, tid):
    try:
        d = cloud_title_dir(owner, tid)
        tmds = [x for x in os.listdir(d) if x.lower().endswith(".tmd")]
    except (OSError, ValueError):
        return None
    vs = [romid.tmd_version(os.path.join(d, x)) for x in tmds]
    v = max((v for v in vs if v is not None), default=None)
    CLOUD_VERSIONS[(owner, tid)] = (time.time(), v)
    return v


CLOUD_VERSIONS = {}   # (owner, title id) -> (when looked, version): the last look at the owner's cloud copy
CLOUD_VERSION_AGE = 60


def cloud_version_recent(owner, tid):
    """cloud_version for the updates page, which asks every 30 s: each look reads the hub, once per update (most of a
    second for them all). A look under a minute old is used as it is; an older one answers while a new one is taken
    in the background. updates_tick, which acts on it, always looks afresh (and keeps this up to date)."""
    hit = CLOUD_VERSIONS.get((owner, tid))
    if not hit:
        return cloud_version(owner, tid)
    if time.time() - hit[0] >= CLOUD_VERSION_AGE:
        CLOUD_VERSIONS[(owner, tid)] = (time.time(), hit[1])   # one background look at a time
        threading.Thread(target=cloud_version, args=(owner, tid), daemon=True).start()
    return hit[1]


UPD_HUB_IGNORE = ["// Retro Cloud: 3DS updates and DLC are not shared through the save folder; the dashboard sends each only to devices with its game",
                  "(?i)/Nintendo 3DS/*/*/title/0004000e", "(?i)/Nintendo 3DS/*/*/title/0004008c"]
UPD_IGNORED = set()   # the folders whose ignore list has been checked since the dashboard started
UPD_SENT_FILE = os.path.join(DATA, "updates-sent.json")   # device -> {title id: version on it, None = not on it, "installed"}
UPD_THROUGH_FILE = os.path.join(DATA, "updates-through.json")   # 3DS folder id -> the update/DLC title ids it lets through


def hub_update_ignores():
    """Every Azahar cloud folder ignores updates and DLC on the hub's Syncthing. True once all of them do."""
    try:
        fids = [f["id"] for f in ST.get("/rest/config/folders") if f["id"].split("@")[0] == "3ds-citra"]
        for fid in fids:
            if fid in UPD_IGNORED:
                continue
            cur = (ST.get("/rest/db/ignores", folder=fid) or {}).get("ignore") or []
            missing = [x for x in UPD_HUB_IGNORE if x not in cur]
            if missing:
                ST.call("POST", "/rest/db/ignores?" + urllib.parse.urlencode({"folder": fid}), {"ignore": cur + missing})
            UPD_IGNORED.add(fid)
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def azahar_title_dir(sdmc, tid):
    z = "0" * 32
    return f"{sdmc.rstrip('/')}/Nintendo 3DS/{z}/{z}/title/{tid[:8]}/{tid[8:]}"


def device_3ds_bases(did, dc, items):
    """The base title IDs of the 3DS games on a device, from its ROM list; None when that list is missing or over a day
    old (then nothing is sent to it or taken off it)."""
    dv = (load_json(state_path(dc["state"]), {}) if dc.get("state") else {}).get("device") or {}
    if not dv.get("sd") or time.time() - (dv.get("listed") or 0) > ROMS_FRESH:
        return None
    sysc = lib_system("3ds") or {"id": "3ds"}
    mine = [it for it in items if it["system"] == "3ds"]
    by_id = {it["id"]: it for it in mine}
    by_file = {it["file"].lower(): it for it in mine}
    by_key = {it["key"]: it for it in mine}
    sent = load_json(SENT_FILE, {})
    out = set()
    for f in dv["sd"]:
        if f.get("system") != "3ds":
            continue
        fn = f["path"].rsplit("/", 1)[-1]
        it = by_id.get(sent.get(f"{did}|{f['path']}")) or by_file.get(fn.lower()) or by_key.get(file_key(sysc, fn))
        if it and it.get("tid"):
            out.add(romid.n3ds_base(it["tid"]))
    return out


def cloud_updates(owner):
    """title id -> version of every update/DLC unpacked in the owner's Azahar cloud folder."""
    out = {}
    for kind in UPD_KINDS:
        d = os.path.dirname(os.path.dirname(cloud_title_dir(owner, kind + "00000000")))
        try:
            lows = [x for x in os.listdir(d) if re.fullmatch(r"[0-9a-fA-F]{8}", x)]
        except (OSError, ValueError):
            continue
        for low in lows:
            v = cloud_version(owner, kind + low.lower())
            if v is not None:
                out[kind + low.lower()] = v
    return out


def update_targets(owner, items):
    """The owner's Azahar devices: [(device id, config, base title IDs of its games or None)]."""
    return [(did, dc, device_3ds_bases(did, dc, items)) for did, dc in (lib_cfg().get("devices") or {}).items()
            if dc.get("azahar") and dc.get("via") and device_owner(did) == owner]


def updates_to_devices():
    """Each Azahar device gets the updates and DLC of the 3DS games it has, and only those: one it doesn't have the game
    for is taken off it (unless the game is installed in Azahar itself). A device with no fresh ROM list is left as it is."""
    with LIB_LOCK:
        items = list(LIB["items"]) if LIB["built"] else []
    if not items:
        return
    sent = load_json(UPD_SENT_FILE, {})
    busy = {(j["device"], j.get("tid")) for j in list_transfers()
            if j.get("kind") in ("update3ds", "unupdate3ds") and j.get("state") in ("queued", "sending")}
    owners = {device_owner(did) for did, dc in (lib_cfg().get("devices") or {}).items() if dc.get("azahar")}
    for owner in owners:
        ups = cloud_updates(owner)
        for did, dc, bases in update_targets(owner, items):
            if bases is None:
                continue
            have = sent.get(did) or {}
            for tid, v in ups.items():
                if (did, tid) in busy:
                    continue
                name = update_game_name(tid, {})
                label = f"{name} {'DLC' if tid[:8] == '0004008c' else 'update'}"
                dest = azahar_title_dir(dc["azahar"], tid)
                try:
                    if romid.n3ds_base(tid) in bases:
                        if have.get(tid) != v:
                            src = cloud_title_dir(owner, tid)
                            size = sum(os.path.getsize(os.path.join(src, f)) for f in os.listdir(src) if not f.startswith("."))
                            new_job("update3ds", did, tid=tid, version=v, name=f"{label} {fmt_version(v)}", src=src,
                                    dest=dest + "/content", size=size, adopt=tid not in have)
                    elif have.get(tid) not in (None, "installed") or tid not in have:
                        new_job("unupdate3ds", did, tid=tid, name=label, dest=dest,
                                base=azahar_title_dir(dc["azahar"], romid.n3ds_base(tid)) + "/content")
                except (OSError, ValueError) as e:   # already waiting, or the hub copy just changed: the next tick sees
                    print(f"update {tid} for {did}: {e}")


def azahar_folder_proven(fid):
    """Whether a person's 3DS save folder really is Azahar's on their devices: a game save from Azahar has come over
    (Nintendo 3DS/.../title/00040000/<game>). A device that pointed it at the wrong place (Riley's phone, at its 3DS
    games) would get updates put where Azahar never looks, so none go through until then. (Not just a 'Nintendo 3DS'
    folder: an update the hub unpacked there makes one too.)"""
    z = "0" * 32
    try:
        return bool(os.listdir(os.path.join(folder_path(fid), "Nintendo 3DS", z, z, "title", "00040000")))
    except (OSError, ValueError):
        return False


def updates_wanted(nas, items):
    """The hub's updates and DLC each person's Azahar devices need: those of the 3DS games on them. Linked devices get
    theirs copied over from the owner's Azahar cloud folder (updates_to_devices). A device the hub reaches only through
    Syncthing (a ROMs inbox, like Riley's phone) can't be copied to, so its owner's Azahar save folder lets exactly its
    games' updates through, and Syncthing puts each where Azahar keeps installed updates. Returns {owner: title ids}
    for the cloud folders; a device whose game list isn't fresh leaves its owner's pass-through list as it was."""
    devs = {}
    for did, dc in (lib_cfg().get("devices") or {}).items():
        if dc.get("via") == "inbox" or dc.get("azahar") and dc.get("via"):
            devs.setdefault(device_owner(did), []).append((did, dc))
    through = load_json(UPD_THROUGH_FILE, {})
    plat = next((p for p in CFG.platforms() if p.get("id") == "3ds"), None)
    out = {}
    for owner, ds in devs.items():
        linked, inbox, fresh = set(), set(), True
        for did, dc in ds:
            b = device_3ds_bases(did, dc, items)
            if b is None:
                fresh = fresh and dc.get("via") != "inbox"
                continue
            (inbox if dc.get("via") == "inbox" else linked).update(b)
        fid = user_folder(plat["folder"], owner) if plat else None
        if fid and owner != admin_id() and not azahar_folder_proven(fid):
            inbox = set()   # nothing through until the folder is shown to be Azahar's
        out[owner] = {t for t in nas if romid.n3ds_base(t) in linked | inbox}
        if not fid or owner == admin_id() or not fresh:   # the admin's folders keep their own ignore lists
            continue
        tids = sorted(t for t in nas if romid.n3ds_base(t) in inbox)
        if tids != (through.get(fid) or []):
            through[fid] = tids
            save_json(UPD_THROUGH_FILE, through)
        try:
            lines = save_only_ignores(plat, fid)
            if lines and set_ignores(fid, lines):
                scan(fid)
        except (OSError, ValueError, KeyError, TypeError):   # Syncthing not answering: the next tick tries again
            pass
    return out


def device_updates3ds(owner):
    """GET /api/device/updates3ds (the app's key): the person's 3DS updates and DLC, for a device set up by the app (it
    has no link the hub can copy them over). Each: its title id, version, the files of the games it belongs to (the app
    gets it only when one of those is on the device) and its own files. The app puts them in Azahar's folder as
    Azahar's Install CIA lays them out, the .tmd last."""
    with LIB_LOCK:
        items = list(LIB["items"]) if LIB["built"] else []
    games = {}
    for it in items:
        if it["system"] == "3ds" and (it.get("tid") or "").lower()[:8] == "00040000":
            games.setdefault(it["tid"].lower(), []).append(it["file"])
    out = []
    for tid, v in sorted(cloud_updates(owner).items()):
        names = games.get(romid.n3ds_base(tid))
        if not names:
            continue
        d = cloud_title_dir(owner, tid)
        try:
            files = [{"name": f, "size": os.path.getsize(os.path.join(d, f))} for f in sorted(os.listdir(d))
                     if not f.startswith(".") and os.path.isfile(os.path.join(d, f))]
        except OSError:
            continue
        if files:
            out.append({"tid": tid, "version": v, "label": f"{update_game_name(tid, {})} {'DLC' if tid[:8] == '0004008c' else 'update'} {fmt_version(v)}",
                        "games": names, "files": files})
    return {"updates": out}


def device_update3ds_file(owner, tid, name):
    """GET /api/device/update3ds?tid=&file=: one file of one of the person's 3DS updates/DLC (only those)."""
    tid = (tid or "").lower()
    if not re.fullmatch(r"0004(000e|008c)[0-9a-f]{8}", tid) or not name or "/" in name or "\\" in name or name.startswith("."):
        raise ValueError("Not an update file")
    f = os.path.join(cloud_title_dir(owner, tid), name)
    if not os.path.isfile(f):
        raise ValueError("That update isn't on the hub any more")
    return f


def note_update_on(did, tid, value):
    with UPD_LOCK:
        sent = load_json(UPD_SENT_FILE, {})
        sent.setdefault(did, {})[tid] = value
        save_json(UPD_SENT_FILE, sent)


def send_update(link, j, progress):
    """Copy an unpacked update/DLC to a device's Azahar: the content first, its .tmd (which says the update is there)
    last, then the files of an older version that the new one doesn't use. A copy that Syncthing already gave it
    (the same files) is kept as it is."""
    src, dest = j["src"], j["dest"]
    if not re.fullmatch(r"0004(000e|008c)[0-9a-f]{8}", j["tid"]) or not dest.endswith(f"/title/{j['tid'][:8]}/{j['tid'][8:]}/content"):
        raise IOError("not an update folder")
    files = sorted((f for f in os.listdir(src) if not f.startswith(".")), key=lambda f: (f.lower().endswith(".tmd"), f))
    there = link.list_dir(dest)
    if j.get("adopt") and there == set(files):
        return
    done = 0
    for f in files:
        size = os.path.getsize(os.path.join(src, f))
        link.send(os.path.join(src, f), f"{dest}/{f}", size, (lambda n, base=done: progress(base + n)) if progress else None)
        done += size
    for x in there - set(files):
        link.remove(f"{dest}/{x}")


def put_update_in_cloud(owner, tid, path):
    """Unpack an update/DLC .cia into the owner's Azahar cloud folder, as Azahar's Install CIA lays it out:
    content/00000000.tmd and content/<content id>.app. Written beside, then swapped in; the older version's files go."""
    parts = romid.cia_tmd(path)
    if not parts or parts["tid"] != tid:
        raise ValueError("not the update it should be")
    if any(c["type"] & 1 for c in parts["contents"]):
        raise ValueError("encrypted: Azahar needs it decrypted (GodMode9's backups are)")
    d = cloud_title_dir(owner, tid)
    tmp = d + ".rc-part"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    with open(path, "rb") as src:
        src.seek(parts["tmd"][0])
        with open(os.path.join(tmp, "00000000.tmd"), "wb") as f:
            f.write(src.read(parts["tmd"][1]))
        for c in parts["contents"]:
            src.seek(c["offset"])
            left = c["size"]
            with open(os.path.join(tmp, f"{c['id']:08x}.app"), "wb") as f:
                while left:
                    chunk = src.read(min(left, 4 << 20))
                    if not chunk:
                        raise IOError("the .cia ended early")
                    f.write(chunk)
                    left -= len(chunk)
    old = d + ".rc-old"
    shutil.rmtree(old, ignore_errors=True)
    if os.path.isdir(d):
        os.replace(d, old)
    os.replace(tmp, d)
    shutil.rmtree(old, ignore_errors=True)
    return parts["version"]


def update_game_name(tid, dv):
    base = romid.n3ds_base(tid)
    t = next((x for x in dv.get("titles") or [] if x["tid"].lower() == base.lower()), None)
    listed = romgroups.db("3ds").get(base)
    own = romgroups.db("3ds").get(tid.lower()) or romgroups.db("3ds").get(tid.upper())
    own = re.sub(r"(?i)[\s:+\-]*(online multiplayer )?update( data)?( ver\.?)?[\s\d.]*$", "", own).strip() if own else None
    return (CFG.local.get("titleNames", {}).get(base.lower()) or (t or {}).get("name") or (listed and romgroups.nice(listed))
            or (own and romgroups.nice(own)) or f"Title {base[8:].upper()}")


def update_rows(owner_filter=None, nas=None, recent=False):
    """Every 3DS update/DLC to share: what each 3DS has, what the hub and its owner's cloud have, and the step it's at.
    recent: for the page (the cloud's versions from the last minute's look, see cloud_version_recent)."""
    nas = nas_updates() if nas is None else nas
    rows = []
    with LIB_LOCK:
        items = list(LIB["items"]) if LIB["built"] else []
    sent = load_json(UPD_SENT_FILE, {})
    moving = {(j["device"], j.get("tid")): j for j in list_transfers()
              if j.get("kind") == "update3ds" and j.get("state") in ("queued", "sending")}
    targets = {}
    for d in lib_devices():
        if d.get("type") != "n3ds" or not d.get("updates"):
            continue
        owner = device_owner(d["id"])
        if owner_filter and owner != owner_filter:
            continue
        dv = (load_json(state_path(d["state"]), {}) if d.get("state") else {}).get("device") or {}
        for u in d["updates"]:
            tid = u["tid"].lower()
            v3, vn = u["version"], (nas.get(tid) or (None,))[0]
            vc = (cloud_version_recent if recent else cloud_version)(owner, tid)
            state = ("backup" if vn is None or v3 > vn else "copying" if vc is None or vc < vn else "done")
            if owner not in targets:
                targets[owner] = update_targets(owner, items)
            on = []
            for did, dc, bases in targets[owner]:
                have = (sent.get(did) or {}).get(tid)
                st_ = ("unknown" if bases is None else "nogame" if romid.n3ds_base(tid) not in bases
                       else "sending" if (did, tid) in moving else "has" if isinstance(have, int) else "waiting")
                on.append({"device": did, "name": dc.get("name") or did, "state": st_,
                           "version": have if isinstance(have, int) else None,
                           "ver": fmt_version(have) if isinstance(have, int) else None})
            rows.append({"device": d["id"], "deviceName": d["name"], "owner": owner, "tid": tid, "kind": "DLC" if tid[:8] == "0004008c" else "update", "on": on,
                         "name": update_game_name(tid, dv), "v3ds": v3, "vNas": vn, "vCloud": vc, "state": state, "size": u.get("size"),
                         "ver3ds": fmt_version(v3), "verNas": fmt_version(vn), "verCloud": fmt_version(vc)})
    return rows


def updates_tick():
    """From the refresher: put newer updates on the GodMode9 list, unpack NAS updates into the owners' Azahar folders,
    and send each to the devices that have its game."""
    ignoring = hub_update_ignores()
    if ignoring:
        updates_to_devices()
    nas = nas_updates()
    rows = update_rows(nas=nas)
    for d in [x for x in lib_devices() if x.get("type") == "n3ds"]:
        mine = [r for r in rows if r["device"] == d["id"] and r["state"] == "backup"]
        if not mine:
            continue
        pending = load_json(gm9_file(d["id"]), {"entries": []})
        entries = pending.get("entries", [])
        changed = False
        for e in entries:
            r = next((x for x in mine if x["tid"] == e["tid"]), None)
            want = r and f"{r['name']} {r['kind']} {r['ver3ds']}"
            if r and e.get("kind") == "update" and e.get("name") != want:
                e["name"], changed = want, True
        for r in mine:
            if not any(e["tid"] == r["tid"] and e.get("version", -1) >= r["v3ds"] for e in entries):
                entries = [e for e in entries if e["tid"] != r["tid"]]
                entries.append({"tid": r["tid"], "media": "sd", "kind": "update", "version": r["v3ds"], "added": time.time(),
                                "name": f"{r['name']} {r['kind']} {r['ver3ds']}", "size": r["size"] or 0})
                changed = True
        if changed:
            save_json(gm9_file(d["id"]), {"entries": entries})
            gm9_write(entries, d)
    todo = [r for r in rows if r["state"] == "copying"]
    with LIB_LOCK:
        items = list(LIB["items"]) if LIB["built"] else []
    for owner, tids in (updates_wanted(nas, items) if items and ignoring else {}).items():
        for tid in sorted(tids):
            vn, vc = nas[tid][0], cloud_version(owner, tid)
            if (vc is None or vc < vn) and not any(r["owner"] == owner and r["tid"] == tid for r in todo):
                todo.append({"owner": owner, "tid": tid, "name": update_game_name(tid, {}), "verNas": fmt_version(vn),
                             "kind": "DLC" if tid[:8] == "0004008c" else "update"})
    if todo and ignoring and not UPD_BUSY["copying"]:
        def run():
            try:
                for r in todo:
                    UPD_BUSY["copying"] = r["name"]
                    try:
                        put_update_in_cloud(r["owner"], r["tid"], nas[r["tid"]][2])
                        scan(user_folder("3ds-citra", r["owner"]))   # one let through goes out now, not at the hourly look
                        add_event(owned_key("3ds:" + romid.n3ds_base(r["tid"])[8:].lower(), r["owner"]), "update",
                                  f"{r['name']} {r['kind']} {r['verNas']} is ready on the hub: it goes to Azahar on each device that has the game")
                    except (OSError, ValueError) as e:
                        print(f"update {r['tid']}: {e}")
            finally:
                UPD_BUSY["copying"] = None
        threading.Thread(target=run, daemon=True).start()


def has_game(g):
    """A game group with the game itself on the hub. An update or DLC on its own (backed up from a 3DS before its
    game) isn't shown as a game: it appears with its game once the game is added."""
    return not g.get("parts") or bool(g["parts"].get("game"))


def cia_tmd_of(it, path):
    """A NAS .cia's title ID and version, read once per version of the file. Which version: the size and time the
    library scan saw (asking the hub for them on every page refresh, for every update, was most of its wait), else
    looked up. None when it can't be read."""
    if it.get("mtime") is not None and it.get("size") is not None:
        k = (path, it.get("fileSize") or it["size"], int(it["mtime"]))
    else:
        try:
            st_ = os.stat(path)
        except OSError:
            return None
        k = (path, st_.st_size, int(st_.st_mtime))
    if k not in NAS_VERSIONS:
        v = romid.cia_tmd(path)
        if v is None and not os.path.isfile(path):
            return None   # the hub away for a moment: asked again next time, never remembered as unreadable
        NAS_VERSIONS[k] = v
    return NAS_VERSIONS[k]


def n3ds_item_version(it):
    sysc = lib_system("3ds")
    path = os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))
    return (cia_tmd_of(it, path) or {}).get("version")


# The Knulli handheld's RetroArch saves .srm; the PC and the 3DS use .sav, and the hub's save bridges turn one into the
# other. The handheld has no use for the .sav files Syncthing gives it, and now and then it sends an old copy back, which
# clashes with a new save (a Syncthing conflict). So its own Syncthing ignores .sav in these folders: a .stignore in
# each, written over its file share the first time the handheld is reachable. Its .srm saves sync exactly as before.
HANDHELD_IGNORE = {"gbc-vbam": "*.sav", "gba-mgba": "*.sav"}
HANDHELD_ST_CONFIGS = (r"system\configs\syncthing\config.xml", r"system\.config\syncthing\config.xml",
                   r"system\.local\state\syncthing\config.xml", r"system\syncthing\config.xml")


def handheld_ignores():
    """Put the .sav ignore rule in the handheld's GBC and GBA save folders. Returns "done", "away" (not reachable now:
    tried again later) or "no config" (its Syncthing settings weren't found)."""
    if CFG.local.get("handheldIgnores"):
        return "done"
    link = link_for("HANDHELD")
    if not link or not getattr(link, "share", None) or not link._connect():
        return "away"
    x = None
    for c in HANDHELD_ST_CONFIGS:
        try:
            with open(os.path.join(link.share, c), encoding="utf-8", errors="replace") as f:
                x = f.read()
            break
        except OSError:
            continue
    if x is None:
        return "no config"
    folders = {m.group(1): m.group(2) for m in re.finditer(r'<folder\b[^>]*\bid="([^"]+)"[^>]*\bpath="([^"]+)"', x)}
    folders.update({m.group(2): m.group(1) for m in re.finditer(r'<folder\b[^>]*\bpath="([^"]+)"[^>]*\bid="([^"]+)"', x)})
    for fid, rule in HANDHELD_IGNORE.items():
        path = folders.get(fid, "")
        if not path.startswith("/userdata/"):
            continue
        p = os.path.join(link.share, *path[len("/userdata/"):].strip("/").split("/"), ".stignore")
        try:
            have = open(p, encoding="utf-8").read() if os.path.isfile(p) else ""
        except OSError:
            continue
        if rule not in [ln.strip() for ln in have.splitlines()]:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(have + ("" if not have or have.endswith("\n") else "\n") +
                        "// Retro Cloud: .sav is the PC/3DS copy, made on the hub from this device's .srm\n" + rule + "\n")
    CFG.update_local(lambda l: l.__setitem__("handheldIgnores", time.time()))
    return "done"


# Save folders the handheld joins by itself the first time it's reachable after they're added here: the ignore rule is
# written into the (new) folder first, then the folder is added to its Syncthing over its web API (it has no GUI
# password; the API key is in its config, read over the share), so nothing syncs before the rule is in place.
HANDHELD_JOIN = {"gb-vbam": {"label": "GB", "path": "/userdata/saves/gb", "ignore": "*.sav"}}


def handheld_join():
    """Add the HANDHELD_JOIN folders to the handheld's Syncthing. Returns "done", "away", "no config" or what went wrong."""
    todo = [f for f in HANDHELD_JOIN if f not in (CFG.local.get("handheldJoined") or [])]
    if not todo:
        return "done"
    link = link_for("HANDHELD")
    if not link or not getattr(link, "share", None) or not link._connect():
        return "away"
    x = None
    for c in HANDHELD_ST_CONFIGS:
        try:
            with open(os.path.join(link.share, c), encoding="utf-8", errors="replace") as f:
                x = f.read()
            break
        except OSError:
            continue
    if x is None:
        return "no config"
    key = re.search(r"<apikey>([^<]+)</apikey>", x)
    ids = re.findall(r'<device\b[^>]*\bid="([A-Z0-9-]{63})"', x)
    me = next((i for i in ids if i.startswith((lib_cfg()["devices"]["HANDHELD"].get("syncthing") or "?")[:7])), None)
    try:
        hub = ST.get("/rest/system/status")["myID"]
    except Exception:
        return "hub Syncthing not answering"
    if not key or not me or hub not in ids:
        return "its Syncthing settings aren't as expected"
    host = link.share.strip("\\").split("\\")[0]
    have = set(re.findall(r'<folder\b[^>]*\bid="([^"]+)"', x))
    for fid in todo:
        f = HANDHELD_JOIN[fid]
        if fid not in have:
            d = os.path.join(link.share, *f["path"][len("/userdata/"):].split("/"))
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, ".stignore")
            old = open(p, encoding="utf-8").read() if os.path.isfile(p) else ""
            if f["ignore"] not in [ln.strip() for ln in old.splitlines()]:
                with open(p, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(old + ("" if not old or old.endswith("\n") else "\n") +
                             "// Retro Cloud: .sav is the PC/3DS copy, made on the hub from this device's .srm\n" +
                             f["ignore"] + "\n")
            body = {"id": fid, "label": f["label"], "path": f["path"], "type": "sendreceive",
                    "devices": [{"deviceID": me}, {"deviceID": hub}],
                    "rescanIntervalS": 60, "fsWatcherEnabled": True, "modTimeWindowS": 2}
            req = urllib.request.Request(f"http://{host}:8384/rest/config/folders", data=json.dumps(body).encode(),
                                         headers={"X-API-Key": key.group(1), "Content-Type": "application/json"},
                                         method="POST")
            try:
                urllib.request.urlopen(req, timeout=15).read()
            except Exception as e:
                return f"adding {fid} failed: {e}"
        CFG.update_local(lambda l, fid=fid: l.__setitem__("handheldJoined", sorted(set(l.get("handheldJoined") or []) | {fid})))
    return "done"


def updates_in_background():
    """updates_tick off the refresher, one at a time: it reads the hub and Syncthing, and must never hold up the saves."""
    if UPD_BUSY.get("tick"):
        return

    def run():
        try:
            updates_tick()
        except Exception as e:   # anything: tried again next refresh
            print("updates:", type(e).__name__, e)
        finally:
            UPD_BUSY["tick"] = False
    UPD_BUSY["tick"] = True
    threading.Thread(target=run, daemon=True).start()


def updates_page(u):
    if not u:
        return {"updates": []}
    try:
        return {"updates": update_rows(owner_filter=u["id"], recent=True), "copying": UPD_BUSY["copying"]}
    except (OSError, ValueError) as e:
        return {"updates": [], "error": str(e)}


def gm9_progress(groups, devs):
    """Backups that have reached the hub leave the list; when a run finishes, the next run's script goes to the 3DS.
    Returns the list for the dashboard (every 3DS's), each entry marked with its 3DS and whether it's in the current run."""
    out = []
    for d in devs:
        if d.get("type") != "n3ds":
            continue
        pending = load_json(gm9_file(d["id"]), {"entries": []})
        entries = pending.get("entries", [])
        dumped = (load_json(state_path(d["state"]), {}).get("device") or {}).get("lastDsDump", 0) if d.get("state") else 0
        nas_v = nas_updates() if any(e.get("kind") == "update" for e in entries) else {}
        handed = dumps_handed(d["id"]) if any(e.get("again") for e in entries) else {}
        left = [e for e in entries if e.get("kind") == "install"
                or (e.get("kind") == "update" and (nas_v.get(e["tid"]) or (-1,))[0] < e.get("version", 0))
                or (e.get("kind") == "dscart" and dumped < e.get("added", 0))   # leaves once the 3DS has handed a DS dump over
                or (e.get("again") and handed.get("3ds:" + romid.n3ds_base(e["tid"]), 0) < e.get("added", 0))   # another copy
                or (e.get("kind") not in ("dscart", "update") and not e.get("again")
                    and not (groups.get("3ds:" + romid.n3ds_base(e["tid"])) or {}).get("nas"))]   # the game itself: its update alone isn't it
        if len(left) != len(entries):
            gm9_write(left, d)
            pending = load_json(gm9_file(d["id"]), {"entries": []})
        run = set(pending.get("run") or [e["tid"] for e in left])
        out += [dict(e, inRun=e["tid"] in run, device=d["id"]) for e in left]
    return out


def dumps_handed(did):
    """game group -> when that 3DS last handed a dump of it to the hub (kept, or found to be a file the hub had)."""
    items = {os.path.normcase(os.path.normpath(os.path.join(lib_cfg()["root"], (lib_system(it["system"]) or {}).get("folder", ""),
                                                            *it["rel"].split("/")))): it.get("gid") for it in library_items()}
    out = {}
    for j in list_transfers():
        if j.get("kind") == "collect" and j.get("state") == "done" and j.get("device") == did and j.get("dest"):
            gid = items.get(os.path.normcase(os.path.normpath(j["dest"])))
            if gid:
                out[gid] = max(out.get(gid, 0), _iso_ts(j.get("updated") or j.get("created")))
    return out


def lib_gm9(body):
    """Add (or remove) a 3DS game on the GodMode9 backup list, and put the script on the 3DS."""
    d = lib_device(body["device"])
    pending = load_json(gm9_file(d["id"]), {"entries": []})
    entries = [e for e in pending["entries"] if e["tid"] != body.get("tid")]
    if body.get("add", True) and body.get("tid") == "dscart":   # whatever DS cartridge is in the slot when the script runs
        entries.append({"tid": "dscart", "kind": "dscart", "media": "card", "name": "DS cartridge", "size": DS_CART_ROOM, "added": time.time()})
    elif body.get("add", True) and body.get("tid"):
        entries.append({"tid": body["tid"].lower(), "media": body.get("media", "sd"), "name": body.get("name") or body["tid"], "size": body.get("size") or 0,
                        "added": time.time(), "again": bool(body.get("again"))})   # again: the hub has a copy already
    if body.get("clear"):
        entries = []
    save_json(gm9_file(d["id"]), {"entries": entries})
    gm9_write(entries, d)
    return {"ok": True, "entries": entries}



# ---------------------------------------------------------------- device links (PC over SSH, handheld over Samba, phone over ADB)

sys.path.insert(0, HERE)
import device_links   # noqa: E402
import problems   # noqa: E402   the log file and the problems list (data/logs/dashboard.log, data/problems.json)
import savecheck   # noqa: E402
import romgroups   # noqa: E402
import covers   # noqa: E402   box art made once into small/large WebP + a colour, served with a version
COVERS = covers.Covers(DATA, find_source=cover_source, log=problems.log, keep_copy=keep_cover_copy)
import romid   # noqa: E402
import retroach   # noqa: E402   RetroAchievements: points, achievements, matching, friends' progress

SECRETS_FILE = os.path.join(DATA, "secrets.json")   # logins typed on the dashboard (never in git)


def inbox_sent(did):
    """Paths on this device the dashboard sent games to: what its inbox lets through when its ignore list is first set."""
    return [k.split("|", 1)[1] for k in load_json(SENT_FILE, {}) if k.startswith(did + "|")]


def link_for(did):
    dc = lib_cfg().get("devices", {}).get(did) or {}
    if dc.get("via") == "ssh":   # its listing gives one entry per game folder (Wii U) rather than every file inside
        dc = dict(dc, folderGames=[x["id"] for x in lib_cfg().get("systems", []) if x.get("folders")])
    if dc.get("via") == "inbox":   # it lists from Syncthing's index: only files of the kinds the library counts as games
        dc = dict(dc, exts={x["id"]: x.get("ext") or [] for x in lib_cfg().get("systems", [])},
                  folderGames=[x["id"] for x in lib_cfg().get("systems", []) if x.get("folders")])
    return device_links.make_link(dc, load_json(SECRETS_FILE, {}).get(did), HERE, st=ST) if dc.get("via") else None


def state_path(rel):
    """A device's state file: "data/..." is in the dashboard's data folder, anything else is beside the dashboard
    (the bridges' own files, like ../threeds-bridge.state.json)."""
    rel = str(rel).replace("\\", "/")
    if rel.startswith("data/"):
        return os.path.join(DATA, *rel[5:].split("/"))
    return os.path.normpath(os.path.join(HERE, rel))


def link_state_file(did):
    return state_path(lib_cfg()["devices"][did]["state"])


def set_link(body):
    """The login for a device's file share (Knulli handheld), typed on the dashboard."""
    did = body["device"]
    if (lib_cfg().get("devices", {}).get(did) or {}).get("via") != "samba":
        raise ValueError("That device doesn't use a login")
    sec = load_json(SECRETS_FILE, {})
    sec[did] = {"user": body.get("user", "").strip(), "password": body.get("password", "")}
    save_json(SECRETS_FILE, sec)
    LINK_WAKE.set()
    return {"ok": True}


JOB_WORDS = {"send": "Sending {name} to the {dev}", "app": "Sending {name} to the {dev}", "remove": "Taking {name} off the {dev}",
             "backup": "Copying {name} from the {dev} to the hub", "update3ds": "Sending the update for {name} to the {dev}",
             "unupdate3ds": "Taking the update for {name} off the {dev}", "patch": "Fixing {name} on the {dev}",
             "artfill": "Adding box art to the games on the {dev}", "install": "Installing {name} on the {dev}",
             "convert": "Converting {name} for the {dev}", "sdtree": "Copying the game data for {name} to the {dev}"}


def job_words(j):
    """What a job is doing, in words: "Sending Pokemon Colosseum to the DESKTOP-H7U2N80"."""
    if j.get("kind") == "steam":
        w = "Removing {name} from Steam on the {dev}" if j.get("action") == "remove" else "Adding {name} to Steam on the {dev}"
    else:
        w = JOB_WORDS.get(j.get("kind"), "{name} ({kind}) on the {dev}")
    return w.format(name=j.get("name") or "a game", dev=lib_devices_name(j.get("device")), kind=j.get("kind"))


def job_failed(j, e, final):
    """A job that went wrong: the reason in words on its card, and on the problems list (the traceback in the log)."""
    msg = problems.explain(e, job_words(j))
    if not isinstance(e, (IOError, OSError, subprocess.SubprocessError)):   # not a copy that failed: something in the code
        problems.log.error("job %s (%s) crashed:\n%s", j.get("id"), job_words(j), traceback.format_exc().rstrip())
    problems.report(f"job:{j['id']}", msg + ("" if final else f" - trying again ({j.get('tries', 1)} of 3)"),
                    detail=problems.technical(e), owner=device_owner(j.get("device")), device=j.get("device"),
                    level="error" if final else "warning",
                    hint=None if final else "It tries 3 times on its own; nothing to do yet.")
    return msg


def run_link_job(link, j, sysfolders):
    """One job (see _run_link_job); a job that's done is taken off the problems list."""
    ok = _run_link_job(link, j, sysfolders)
    if j.get("state") == "done":
        problems.clear(f"job:{j['id']}", "it worked")
    return ok


def _run_link_job(link, j, sysfolders):
    fp = os.path.join(transfers_dir(), j["id"] + ".json")

    def save(**kw):
        j.update(kw, updated=datetime.now().astimezone().isoformat())
        save_json(fp, j)
    last = [0.0]

    def progress(n):
        if time.time() - last[0] > 1.5:
            last[0] = time.time()
            save(sent=n)
    try:
        if j["kind"] == "send":
            save(state="sending", sent=0, error=None)
            if j.get("folder"):   # a game that's a whole folder (Wii U)
                link.send_tree(j["src"], j["dest"], j["size"], progress)
            elif j.get("parts"):   # a disc game: its tracks, then its sheet (last, so a game list never finds it half there)
                done, folder = 0, j["dest"].rsplit("/", 1)[0]
                for i, part in enumerate(j["parts"]):
                    dest = j["dest"] if i == len(j["parts"]) - 1 else f"{folder}/{part['name']}"
                    link.send(part["src"], dest, part["size"], (lambda n, base=done: progress(base + n)) if progress else None)
                    done += part["size"]
                    progress(done)
            else:
                link.send(j["src"], j["dest"], j["size"], progress)
            try:
                pushed = None if j.get("folder") else push_boxart(link, j, lib_cfg().get("devices", {}).get(j["device"]) or {})
                if pushed:
                    j["art"] = pushed
            except Exception as e:   # the game arrived; only its picture didn't
                j["artError"] = str(e)[:200]
            if j.get("steam"):   # "add to Steam" was ticked when sending
                it = next((x for x in library_items() if x["id"] == j.get("item")), None)
                folder = ((lib_cfg().get("devices", {}).get(j["device"]) or {}).get("systems") or {}).get(j.get("system"))
                if it and folder:
                    j["steamJob"] = queue_steam(it, j.get("steamRom") or j["dest"], folder, device=j["device"])["id"]
                else:
                    j["steamError"] = "the game isn't in the library any more"
        elif j["kind"] == "app":   # the Android app (see app_send)
            save(state="sending", sent=0, error=None)
            if hasattr(link, "install_apk"):   # over ADB: installed now (an update keeps the app's sign-in)
                link.install_apk(j["src"])
                j["installed"] = True
            else:   # their ROMs folder: Syncthing carries the APK there, and its owner taps it to install
                link.send(j["src"], j["dest"], j["size"], progress)
        elif j["kind"] == "remove":
            res = link.remove(j["dest"])
            if isinstance(res, dict) and res.get("pending"):   # someone's own device: the game is brought back first
                save(state="sending", waiting=True, error=None)
                return False
            j.pop("waiting", None)
            if j.get("system") and not re.match(r"^(vc|title):", j["dest"]):
                try:
                    j["steamJob"] = steam_off(j["device"], j["dest"], j["system"])
                except (IOError, OSError, ValueError) as e:   # the game is off; only its shortcut stays for now
                    j["steamError"] = str(e)[:200]
        elif j["kind"] == "mod":   # Azahar on a PC or phone: the mod's folder emptied, then its files
            save(state="sending", sent=0, error=None)
            if not re.search(r"/load/mods/[0-9A-F]{16}$", j["dest"]):
                raise IOError("not a mod folder")
            link.remove_tree(j["dest"])
            done = 0
            for f in j["files"]:
                link.send(f["src"], f["dest"], f["size"], (lambda n, b=done: progress(b + n)))
                done += f["size"]
            tops = {f["dest"][len(j["dest"]) + 1:] for f in j["files"]}
            note_mod_on(j["device"], j["tid"], {"mod": j["mod"], "variant": j.get("variant"), "gameVersion": j.get("gameVersion"),
                                                "files": sorted({t.split("/")[0] + ("/" if "/" in t else "") for t in tops}), "at": time.time()})
        elif j["kind"] == "unmod":
            if not re.search(r"/load/mods/[0-9A-F]{16}$", j["dest"]):
                raise IOError("not a mod folder")
            link.remove_tree(j["dest"])
            note_mod_on(j["device"], j["tid"], None)
        elif j["kind"] == "update3ds":
            save(state="sending", sent=0, error=None)
            send_update(link, j, progress)
            note_update_on(j["device"], j["tid"], j["version"])
        elif j["kind"] == "unupdate3ds":
            if not re.fullmatch(r"0004(000e|008c)[0-9a-f]{8}", j["tid"]) or not j["dest"].endswith(f"/title/{j['tid'][:8]}/{j['tid'][8:]}"):
                raise IOError("not an update folder")
            if link.list_dir(j["base"]):   # the game itself is installed in Azahar there: its update stays
                note_update_on(j["device"], j["tid"], "installed")
            else:
                link.remove_tree(j["dest"])
                note_update_on(j["device"], j["tid"], None)
        elif j["kind"] == "patch":
            link.patch(j["dest"], [tuple(x) for x in j["patches"]])
        elif j["kind"] == "artfill":
            save(state="sending", sent=0, error=None)
            res = art_fill(link, j, lib_cfg().get("devices", {}).get(j["device"]) or {}, save)
            save(state="done", result=res, sent=res["checked"], size=res["checked"])
            return True
        elif j["kind"] == "steam":
            save(state="sending", error=None)
            res = steam_job(link, j)
            if res.get("pending"):   # with their PC's helper: it answers when that PC is on
                if res.get("requested"):
                    save(requested=now_iso(), waiting=True)
                    return True   # the request was just put in their folder: it's carried over now
                return False
            if not res.get("ok"):
                save(state="failed", error=res.get("error") or "it didn't work", tries=3)
                problems.report(f"job:{j['id']}", f"{job_words(j)} didn't work: {res.get('error') or 'no reason given'}",
                                owner=device_owner(j.get("device")), device=j.get("device"), level="error")
                return False
            save(state="done", result=res)
            where = lib_devices_name(j["device"])
            if res.get("added"):
                add_event(j["gkey"], "steam", f"Added to Steam on the {where}{' in the ' + res['collection'] + ' collection' if res.get('collection') else ''}.", j["device"])
            if res.get("removed") and j.get("gkey"):
                add_event(j["gkey"], "steam", f"Removed from Steam on the {where}.", j["device"])
            dv_file = link_state_file(j["device"])   # show the change now, not at the next listing
            st_now = load_json(dv_file, {})
            try:
                st_now.setdefault("device", {})["steam"] = link.steam_list(os.path.join(HERE, "pc", "steam_add.py"))
                save_json(dv_file, st_now)
            except (IOError, OSError, ValueError, subprocess.SubprocessError):
                pass
            return True
        elif j["kind"] == "backup":
            save(state="sending", sent=0, error=None)
            if os.path.exists(j["dest"]):
                raise IOError("the hub already has it")
            res = link.fetch(j["src"], j["dest"], progress)
            if isinstance(res, dict) and res.get("pending"):   # someone's own device: its Syncthing is bringing the game over
                save(waiting=True, sent=res.get("have") or 0)
                return False
            j.pop("waiting", None)
        else:
            return False
        save(state="done", sent=j.get("size") or 0)
        return True
    except Exception as e:
        # a copy that failed (the network, the hub, a full disk) is tried again, 3 times in all; anything else is a
        # fault that another try won't fix: failed straight away, never left showing "sending" for ever
        tries = j.get("tries", 0) + 1
        final = tries >= 3 or not isinstance(e, (IOError, OSError, subprocess.SubprocessError))
        j["tries"] = tries
        msg = job_failed(j, e, final)
        save(state="failed" if final else "queued", tries=tries, error=msg[-300:], errorDetail=problems.technical(e)[-500:])
        return False


LINK_WAKE = threading.Event()


REINDEX_RX = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \w+ Peer has a new index ID \(device=(\S+) .*?folder\.id=(\S+) ")
REINDEX = {"since": None, "stuck": set()}   # the newest log line handled ("since" starts at the dashboard's start: older ones were before it)


def st_log_path():
    c = CFG.get("syncthing") or {}
    if c.get("log"):
        return c["log"]
    xml = c.get("configXml") or ""
    return os.path.join(os.path.dirname(os.path.dirname(xml)), "syncthing.log") if xml else ""


def kick_reindexed(now=None):
    """A device that took a folder out and added it again (the folder check does, to move it) starts that folder's list
    of files afresh. The hub's Syncthing doesn't always ask for the new list then, and the device sits at 99%,
    waiting for it to. Pausing the folder here a moment and starting it again makes the two compare lists: done once
    for each such folder, from the line Syncthing logs ("Peer has a new index ID"), once it's 20 s old."""
    now = datetime.now() if now is None else now
    if REINDEX["since"] is None:
        REINDEX["since"] = now.strftime("%Y-%m-%d %H:%M:%S")
        return []
    path = st_log_path()
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    ripe = (now - timedelta(seconds=20)).strftime("%Y-%m-%d %H:%M:%S")
    due, newest = {}, REINDEX["since"]
    for ln in lines:
        m = REINDEX_RX.match(ln)
        if m and REINDEX["since"] < m.group(1) <= ripe:
            due[m.group(3)] = m.group(2)
            newest = max(newest, m.group(1))
    for fid in sorted(REINDEX["stuck"] - set(due)):   # left paused by an earlier pass: start them first
        start_folder(fid)
    for fid in due:
        q = "/rest/config/folders/" + urllib.parse.quote(fid, safe="")
        try:
            ST.call("PATCH", q, {"paused": True})
            time.sleep(2)
        except Exception as e:
            problems.log.info("couldn't nudge %s: %s", fid, e)
        # always started again, even when the pause answered with an error (it may still have gone through): a folder
        # left paused here takes no saves from any device
        if start_folder(fid):
            problems.log.info("asked %s's list of files again (device %s had started it afresh)", fid, due[fid])
    REINDEX["since"] = newest
    return sorted(due)


def start_folder(fid, tries=3):
    """Un-pause one of the hub's folders, trying again a moment later if Syncthing answers with an error (it does
    while it's busy saving other settings, e.g. a new device's folders). Still paused after that: kept in
    REINDEX["stuck"] and tried again on the next pass."""
    q = "/rest/config/folders/" + urllib.parse.quote(fid, safe="")
    for n in range(tries):
        try:
            ST.call("PATCH", q, {"paused": False})
            REINDEX["stuck"].discard(fid)
            return True
        except Exception as e:
            if n == tries - 1:
                problems.log.warning("couldn't start %s again (paused, so it takes no saves): %s", fid, e)
            else:
                time.sleep(2)
    REINDEX["stuck"].add(fid)
    return False


def link_worker():
    """Every 20 s: is each linked device reachable? Then its queued jobs, and its games list every 10 minutes."""
    while True:
        try:
            kick_reindexed()
        except Exception as e:   # never stops the devices' own work
            problems.log.info("kick_reindexed: %s", e)
        for did, dc in lib_cfg().get("devices", {}).items():
            if not dc.get("via") or did not in lib_cfg().get("devices", {}):   # removed while this pass was going
                continue
            try:
                link = link_for(did)
                st = load_json(link_state_file(did), {"device": {}})
                dv = st.setdefault("device", {})
                ok, why = link.ready()
                dv.update(online=ok, reason=why)
                if ok:
                    dv["seen"] = time.time()
                    if dc.get("via") == "adb":
                        dv["systems"] = link.folders()
                    if dc.get("via") == "inbox":
                        mark_inbox(did, dc)   # whose PC this is, for the Steam setup (written only when it's missing)
                    if dc.get("via") == "inbox" and link.ensure_ignores(inbox_sent(did)):
                        print(f"link {did}: the hub's side of its ROMs folder now carries only what the dashboard sends")
                    if hasattr(link, "steam_status"):   # someone's own PC: has its owner run the Retro Cloud Steam setup?
                        hs = link.steam_status()
                        dv["steamHelper"] = {"at": hs.get("at"), "version": hs.get("version"), "error": hs.get("error"),
                                             "waiting": hs.get("waiting"), "lastError": hs.get("lastError")} if hs else None
                        if hs and hs.get("error"):   # the helper couldn't read their Steam
                            problems.report(f"helper:{did}", f"The Steam helper on the {dc.get('name', did)} can't read Steam's list of games",
                                            detail=hs.get("error"), owner=dc.get("owner"), device=did,
                                            hint="Open Steam on that PC once (it makes the list), or run the Retro Cloud Steam setup again.")
                        elif hs:
                            problems.clear(f"helper:{did}")
                        dv["steamSystems"] = hs.get("systems") if hs else None
                        if hs:
                            dv["steam"] = hs.get("shortcuts") or []
                    todo = [x for x in list_transfers() if x.get("device") == did and x.get("state") in ("queued", "sending")]
                    did_any = any([run_link_job(link, x, dv.get("systems")) for x in sorted(todo, key=lambda x: x.get("created", ""))])
                    if did_any and dc.get("via") == "inbox" and dc.get("folder"):
                        scan(dc["folder"])   # its folder is only rescanned hourly by itself: carry the change now
                    if dc.get("via") == "inbox":   # games the device now has, and copies it never needed, leave the inbox
                        let_go, removed = link.tidy([x.get("src") or x.get("dest") or "" for x in todo if x.get("kind") in ("backup", "remove", "send")])
                        if let_go or removed:
                            print(f"link {did}: inbox tidied: let go {let_go}, removed {removed}")
                        check_inbox(did, dc, link, dv)
                    if did_any or time.time() - (dv.get("listed") or 0) > 600:
                        dv["sd"] = link.list()
                        dv["free"] = link.free()
                        dv["listed"] = time.time()
                        if hasattr(link, "steam_list"):
                            try:
                                dv["steam"] = link.steam_list(os.path.join(HERE, "pc", "steam_add.py"))
                            except (IOError, OSError, ValueError, subprocess.SubprocessError) as e:
                                dv["steamError"] = str(e)[:200]
                save_json(link_state_file(did), st)
                problems.clear(f"link:{did}", "working again")
            except Exception as e:   # one device's trouble never stops the others
                problems.log.error("link %s:\n%s", did, traceback.format_exc().rstrip())
                problems.report(f"link:{did}", problems.explain(e, f"Couldn't work with the {dc.get('name', did)}"),
                                detail=problems.technical(e), owner=dc.get("owner"), device=did,
                                hint="Transfers to it wait until this clears; it's tried again every 20 seconds.")
        LINK_WAKE.wait(20)
        LINK_WAKE.clear()


INBOX_LATE = 2 * 3600      # a game still not on someone's device after this long online is flagged
STEAM_LATE = 30 * 60       # an Add to Steam their PC hasn't done after this long online is flagged
HELPER_QUIET = 25 * 60     # the Steam helper rewrites its status at least every 10 min: this quiet, it isn't running


def syncthing_online(sid):
    try:
        return bool(((ST.get("/rest/system/connections") or {}).get("connections", {}).get(sid) or {}).get("connected"))
    except Exception:
        return False


def online_clock(book, key, online, now):
    """How long something's been waiting while the device was actually connected (an off PC isn't late)."""
    e = book.setdefault(key, {"online": 0, "last": now})
    if online:
        e["online"] += min(120, max(0, now - e["last"]))
    e["last"] = now
    return e["online"]


def check_inbox(did, dc, link, dv):
    """Someone's own device: games sent that haven't finished arriving (or ones being brought back that haven't come),
    and Add to Steam requests its PC hasn't answered -- put on the problems list once they're late, with why if it's
    known. Nothing counts while the device is off."""
    name, owner, now = dc.get("name", did), dc.get("owner"), time.time()
    online = syncthing_online(dc.get("syncthing"))
    book = dv.setdefault("waitClock", {})
    try:
        allowed = link._sent(link._ignores())   # games only: the console folders' own "!/GBA" lines are always there
    except Exception:
        return
    for rel in allowed:
        late = online_clock(book, "in:" + rel, online, now)
        if late > INBOX_LATE:
            game = rel.rsplit("/", 1)[-1]
            if os.path.exists(link._local(rel)):
                msg = f"{game} still hasn't finished downloading to the {name} ({late / 3600:.0f} h while it was on)"
            else:
                msg = f"{game} still hasn't arrived from the {name} for its backup ({late / 3600:.0f} h while it was on)"
            problems.report(f"deliver:{did}:{rel}", msg, owner=owner, device=did,
                            hint="On that device, open Syncthing: the Retro Cloud ROMs folder may be paused, out of disk "
                                 "space, or showing an error. Leaving it on with Syncthing running lets it finish.")
    for k in [k for k in book if k.startswith("in:") and k[3:] not in allowed]:
        book.pop(k)
        problems.clear(f"deliver:{did}:{k[3:]}", "it arrived")
    note_saves_in_games(did, dc, link)
    hs = link.steam_status() if hasattr(link, "steam_status") else None
    waiting = {w.get("id"): w for w in (hs or {}).get("waiting") or []}
    steam = [x for x in list_transfers() if x.get("device") == did and x.get("kind") == "steam" and x.get("state") == "sending" and x.get("waiting")]
    for j in steam:
        w = waiting.get(j["id"])
        if w and j.get("waitingFor") != w.get("for"):   # shown on its card: what the helper on that PC is waiting for
            j["waitingFor"] = w.get("for")
            save_json(os.path.join(transfers_dir(), j["id"] + ".json"), j)
        late = online_clock(book, "steam:" + j["id"], online, now)
        if late <= STEAM_LATE:
            continue
        if not hs:
            why = "the Retro Cloud Steam setup hasn't been run on it"
            hint = f"Run the Retro Cloud Steam setup on the {name} (its device settings on the Saves tab)."
        elif now - (hs.get("at") or 0) > HELPER_QUIET:
            why = f"its Steam helper hasn't checked in for {(now - (hs.get('at') or 0)) / 60:.0f} min, so it probably isn't running"
            hint = f"Restart the {name}, or run the Retro Cloud Steam setup on it again (that starts the helper)."
        elif w and w.get("for") == "rom":
            why = "its helper is waiting for the game file to finish downloading"
            hint = "See the game's own transfer; Syncthing on that PC may be paused or out of space."
        elif w:
            why = f"its helper is waiting for the {w.get('for')}"
            hint = None
        else:
            why = "its helper hasn't picked the request up"
            hint = f"Check the helper's log on the {name}: %LOCALAPPDATA%\\RetroCloudSteam\\helper.log"
        problems.report(f"job:{j['id']}", f"{job_words(j)} hasn't happened after {late / 60:.0f} min: {why}",
                        owner=owner, device=did, hint=hint)
    live = {"steam:" + j["id"] for j in steam}
    for k in [k for k in book if k.startswith("steam:") and k not in live]:
        book.pop(k)


EMULATORS_FILE = os.path.join(HERE, "emulators.json")   # which emulator for which console and device (in git)
REQUESTS_FILE = os.path.join(DATA, "emulator-requests.json")   # people's suggestions, for the admin to decide on
REQUEST_STATES = {"new": "New", "planned": "Planned", "added": "Added", "declined": "Not for now"}
REQUESTS_LOCK = threading.Lock()


def emulators_page(u):
    """The Emulators tab: what to use where, and the suggestions (everyone's for the admin, your own otherwise)."""
    cat = load_json(EMULATORS_FILE, {"platforms": [], "consoles": []})
    reqs = load_json(REQUESTS_FILE, {"requests": []})["requests"]
    names = {p["id"]: p["name"] for p in people()}
    mine = reqs if is_admin(u) else [r for r in reqs if r["user"] == u["id"]]
    return {"platforms": cat["platforms"], "consoles": cat["consoles"], "states": REQUEST_STATES,
            # newest first; two at the same moment: the one added later first
            "requests": [dict(r, name=names.get(r["user"], r["user"])) for r in reversed(sorted(mine, key=lambda r: r["at"]))]}


def suggest_emulator(body):
    """Someone asks for an emulator that isn't supported yet: kept for the admin, who decides."""
    u = current_user()
    cat = load_json(EMULATORS_FILE, {"platforms": [], "consoles": []})
    console = next((c["name"] for c in cat["consoles"] if c["id"] == body.get("console")), None)
    if not console and body.get("console") != "other":
        raise ValueError("Pick which console it's for")
    platform = str(body.get("platform") or "")
    if platform not in {p["id"] for p in cat["platforms"]} | {"other"}:
        raise ValueError("Pick which device it's for")
    emulator = re.sub(r"\s+", " ", str(body.get("emulator") or "")).strip()[:60]
    why = str(body.get("why") or "").strip()[:1000]
    if not emulator:
        raise ValueError("Say which emulator")
    if len(why) < 5:
        raise ValueError("Say why you'd like it instead of the ones already supported")
    with REQUESTS_LOCK:
        data = load_json(REQUESTS_FILE, {"requests": []})
        if sum(1 for r in data["requests"] if r["user"] == u["id"] and r["status"] == "new") >= 10:
            raise ValueError("You have 10 suggestions waiting already: give the admin a chance to look at them")
        r = {"id": hashlib.md5(os.urandom(8)).hexdigest()[:10], "at": now_iso(), "user": u["id"],
             "console": console or (str(body.get("consoleOther") or "").strip()[:40] or "Another console"), "platform": platform,
             "emulator": emulator, "why": why, "status": "new", "reply": "", "seen": False}
        data["requests"].append(r)
        save_json(REQUESTS_FILE, data)
    return {"ok": True, "id": r["id"]}


def review_request(body):
    """The admin marks a suggestion (planned / added / not for now), with a short reply the person sees."""
    with REQUESTS_LOCK:
        data = load_json(REQUESTS_FILE, {"requests": []})
        r = next((x for x in data["requests"] if x["id"] == body.get("id")), None)
        if not r:
            raise ValueError("That suggestion is gone")
        if body.get("status") is not None:
            if body["status"] not in REQUEST_STATES:
                raise ValueError("unknown status")
            r["status"] = body["status"]
        if body.get("reply") is not None:
            r["reply"] = str(body["reply"]).strip()[:500]
        if body.get("delete"):
            data["requests"].remove(r)
        r["seen"] = True
        save_json(REQUESTS_FILE, data)
    return {"ok": True}


REPORTS_SEEN = os.path.join(DATA, "reports-seen.json")   # PC id -> the time of the report the admin last opened
REPORT_MAX = 512 * 1024


def report_file(lib):
    return os.path.join(lib["share"], ".retrocloud-steam", "report.txt")


def pc_reports():
    """The reports people's PCs sent (Toolbox > Send a report): each PC's latest, newest first, with whether the admin
    has opened it. Its Retro Cloud box (inside its ROMs folder) is where the script writes it; Syncthing brings it here."""
    names = {p["id"]: p["name"] for p in people()}
    seen = load_json(REPORTS_SEEN, {})
    out = []
    for lid, lib in (CFG.local.get("libDevices") or {}).items():
        if lib.get("via") != "inbox" or not lib.get("share"):
            continue
        try:
            st = os.stat(report_file(lib))
        except OSError:
            continue
        out.append({"device": lid, "name": lib.get("name") or lid, "owner": names.get(lib.get("owner"), lib.get("owner")),
                    "at": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(), "size": st.st_size,
                    "new": st.st_mtime > seen.get(lid, 0)})
    out.sort(key=lambda r: r["at"], reverse=True)
    return out


def pc_report_text(lid):
    """One PC's report, as text (marked as opened)."""
    lib = (CFG.local.get("libDevices") or {}).get(lid)
    if not lib or lib.get("via") != "inbox" or not lib.get("share"):
        raise ValueError("No such PC")
    try:
        with open(report_file(lib), "rb") as f:
            data = f.read(REPORT_MAX)
        mtime = os.path.getmtime(report_file(lib))
    except OSError:
        raise ValueError("That PC hasn't sent a report")
    seen = load_json(REPORTS_SEEN, {})
    if seen.get(lid) != mtime:
        seen[lid] = mtime
        save_json(REPORTS_SEEN, seen)
    return data.decode("utf-8", "replace")


def inbox_count():
    return (sum(1 for r in load_json(REQUESTS_FILE, {"requests": []})["requests"] if r["status"] == "new" and not r.get("seen"))
            + sum(1 for r in pc_reports() if r["new"]))


ACTIONS = {
    "/api/problems/dismiss": problems_dismiss,
    "/api/devices/link": set_link,
    "/api/library/mod": lib_mod, "/api/library/unmod": lib_unmod, "/api/library/mod-delete": lib_mod_delete, "/api/library/icon": lib_icon, "/api/library/rename-title": lib_rename_title, "/api/library/group-name": lib_group_name, "/api/steam/template": steam_template, "/api/library/device-system": device_system, "/api/library/artfill": lib_artfill, "/api/library/steam": lib_steam, "/api/guard/resolve": guard_resolve, "/api/save/import": save_import, "/api/library/role": lib_role, "/api/library/install": lib_install, "/api/library/repair": lib_repair, "/api/library/gm9": lib_gm9,
    "/api/library/send": lib_send, "/api/library/replace-on-device": lib_replace_on_device, "/api/library/remove": lib_remove, "/api/library/backup": lib_backup, "/api/library/cancel": lib_cancel,
    "/api/library/nas-delete": lib_nas_delete, "/api/library/nas-retire": lib_nas_retire, "/api/library/replace-push": lib_replace_push,
    "/api/library/replace-confirm": lib_replace_confirm,
    "/api/conflicts/choose": with_history(choose_conflict, _chosen_label),
    "/api/slots/store": with_history(slot_store, _slot_line("copied the save into")),
    "/api/slots/activate": with_history(slot_activate, _slot_line("switched to the save in")),
    "/api/slots/rename": slot_rename, "/api/slots/delete": slot_delete, "/api/slots/mark": slot_mark,
    "/api/conflicts/resolve": resolve_conflict, "/api/backups/restore": with_history(restore_backup, _restore_line),
    "/api/devices/add": add_device, "/api/devices/edit": edit_device, "/api/devices/edit-extra": edit_extra_device,
    "/api/devices/connect": connect_device, "/api/devices/remove": remove_device, "/api/devices/add-3ds": add_3ds,
    "/api/devices/dolphin": dolphin_setup, "/api/devices/roms": roms_place, "/api/devices/setup-root": setup_root, "/api/devices/setup-report": setup_report,
    "/api/emulators/suggest": suggest_emulator, "/api/emulators/review": review_request,
    "/api/platforms/add": add_platform, "/api/games/rename": rename_game, "/api/games/role": set_save_role, "/api/games/art": set_art, "/api/games/delete": delete_game,
    "/api/games/cover": game_cover, "/api/library/cover": game_cover,
    "/api/save/restore-version": restore_version,
}


# ---------------------------------------------------------------- http

def is_local_client(ip):
    try:
        a = ipaddress.ip_address(ip)
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        return a.is_private or a.is_loopback
    except ValueError:
        return False


def is_local_host(host):
    h = (host or "").rsplit(":", 1)[0].strip("[]").lower()
    if h in ("localhost",) or "." not in h or h.endswith((".local", ".lan", ".home", ".internal")):
        return True
    try:
        return is_local_client(h)
    except ValueError:
        return False


def is_loopback(ip):
    try:
        a = ipaddress.ip_address(ip)
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        return a.is_loopback
    except ValueError:
        return False


def public_cfg():
    """The public address (Tailscale Funnel): config.json's port, plus the address in data/local.json once it's set up."""
    return dict(CFG.get("public") or {}, **(CFG.local.get("public") or {}))


def public_host():
    return urllib.parse.urlparse(public_cfg().get("url") or "").hostname


def lan_moved():
    """Once the public address works, the home address only points people there: passwords never go over plain HTTP."""
    return bool(public_cfg().get("url")) and not public_cfg().get("lanSignIn")


# ---------------------------------------------------------------- who may do what
# Every button checks that what it touches is the signed-in person's own: their games, folders, devices and jobs.
# The admin has the same rule for people's things, plus a few jobs that are theirs alone (the shared pool, the Gaming
# PC's Steam, adding platforms).

ADMIN_ONLY = {"/api/devices/link", "/api/library/cover", "/api/devices/add", "/api/library/rename-title", "/api/library/group-name", "/api/steam/template", "/api/library/nas-delete", "/api/library/nas-retire", "/api/library/device-system",
              "/api/platforms/add", "/api/emulators/review", "/api/library/repair",
              "/api/library/replace-confirm", "/api/library/replace-push"}   # replacing a library game: the admin's, like deleting one
BY_DEVICE = {"/api/library/mod": "device", "/api/library/unmod": "device", "/api/library/icon": "device", "/api/library/role": "device",
             "/api/library/install": "device", "/api/library/gm9": "device", "/api/library/send": "device", "/api/library/replace-on-device": "device",
             "/api/library/remove": "device", "/api/library/backup": "device", "/api/library/artfill": "device",
             "/api/devices/edit": "deviceID", "/api/devices/edit-extra": "deviceID", "/api/devices/remove": "deviceID",
             "/api/devices/dolphin": "deviceID", "/api/devices/roms": "deviceID", "/api/devices/setup-root": "deviceID", "/api/devices/setup-report": "deviceID", "/api/library/steam": "device"}
BY_GAME = {"/api/conflicts/choose": "game", "/api/slots/store": "key", "/api/slots/activate": "key", "/api/slots/rename": "key",
           "/api/slots/delete": "key", "/api/slots/mark": "key", "/api/games/rename": "key", "/api/games/role": "key", "/api/games/art": "key", "/api/games/delete": "key", "/api/games/cover": "key", "/api/save/restore-version": "game",
           "/api/save/import": "game"}


PUBLIC_APP_FILES = {"/manifest.webmanifest", "/.well-known/assetlinks.json", "/app-icon-192.png", "/app-icon-512.png",
                    "/app-icon-maskable-512.png"}


class Refused(Exception):
    """Not this person's to touch (answered 403)."""


def accepts_gzip(header):
    """Accept-Encoding allows gzip (and doesn't say q=0 for it)."""
    for part in (header or "").lower().split(","):
        name, _, params = part.strip().partition(";")
        if name.strip() in ("gzip", "*"):
            q = re.search(r"q\s*=\s*([0-9.]+)", params)
            return not (q and float(q.group(1) or 0) == 0)
    return False


def strict_key_owner(k):
    """Whose game a key names, for the permission check: "<...>@<person>" is that person's only if they have an account
    (and aren't the admin, whose keys have no "@"); a key naming anyone else is nobody's, so it's refused for everyone."""
    if "@" not in k:
        return admin_id()
    uid = k.rsplit("@", 1)[1]
    return uid if uid != admin_id() and ACCOUNTS.get(uid) else None


def authorize(u, path, body):
    uid = u["id"]
    if path in ADMIN_ONLY and not is_admin(u):
        raise Refused("Only the admin can do that.")
    if path in BY_DEVICE and device_owner(body.get(BY_DEVICE[path])) != uid:
        raise Refused("That isn't one of your devices.")
    # The Hub keeps everyone's saves: only the admin renames or changes it, whoever it's credited to.
    if path in BY_DEVICE and not is_admin(u) and body.get(BY_DEVICE[path]) and body.get(BY_DEVICE[path]) == hub_id():
        raise Refused("Only the admin can change the Hub.")
    if path == "/api/library/role" and body.get("tid") and not is_admin(u):   # a title's role is for everyone's 3DS
        raise Refused("Only the admin can do that.")
    if path in BY_GAME:   # a game action names a game, and it must be the requester's (leaving it out doesn't skip this)
        k = body.get(BY_GAME[path])
        if (k or path != "/api/save/import") and (not isinstance(k, str) or strict_key_owner(k) != uid):
            raise Refused("That isn't one of your games.")
    if path == "/api/conflicts/resolve" and folder_owner(body.get("folder")) != uid:
        raise Refused("That isn't one of your saves.")
    if path == "/api/guard/resolve":
        inc = next((i for i in load_json(GUARD_FILE, {"incidents": []})["incidents"] if i["id"] == body.get("id")), None)
        if inc and folder_owner(inc.get("folder")) != uid:
            raise Refused("That isn't one of your saves.")
    if path == "/api/library/cancel":
        j = load_json(os.path.join(transfers_dir(), os.path.basename(str(body.get("id"))) + ".json"), None)
        if j and device_owner(j.get("device")) != uid:
            raise Refused("That isn't one of your transfers.")
    if path in ("/api/devices/add", "/api/devices/edit", "/api/devices/edit-extra", "/api/devices/connect"):
        fs = body.get("folders") or []
        if not isinstance(fs, list) or not all(isinstance(f, str) for f in fs) or any(folder_owner(f) != uid for f in fs):
            raise Refused("You can only share your own save folders.")
        # the Hub holds everyone's folders: nobody takes it off (or onto) a folder from here
        if body.get("folders") is not None and str(body.get("deviceID") or "").strip().upper() in {hub_id() or "-"}:
            raise Refused("The Hub keeps every save folder: its folders can't be changed.")


TOOLBOX_LOCK = threading.Lock()   # one zip made at a time
SCRIPT_EXTS = {".bat", ".cmd", ".ps1", ".reg", ".txt"}


def toolbox_root():
    return (CFG.get("toolbox") or {}).get("root") or ""


def toolbox_item(iid):
    it = next((x for x in (CFG.get("toolbox") or {}).get("items") or [] if x.get("id") == iid), None)
    if not it:
        raise ValueError("That isn't in the toolbox")
    return it


def toolbox_files(it):
    """[(file, its name in the download)] for one toolbox item: a folder's files ('include' globs, 'rename' and 'alias'
    names), or the one file. src is a folder or file inside the toolbox folder, or a full path."""
    src = it["src"] if os.path.isabs(it["src"]) or it["src"].startswith(("//", "\\\\")) else os.path.join(toolbox_root(), it["src"])
    if os.path.isfile(src):
        return [(src, os.path.basename(src))]
    inc, ren, alias = it.get("include") or ["*"], it.get("rename") or {}, it.get("alias") or {}
    out = []
    for fn in sorted(os.listdir(src)):
        p = os.path.join(src, fn)
        if not os.path.isfile(p) or not any(fnmatch.fnmatch(fn.lower(), g.lower()) for g in inc):
            continue
        out.append((p, ren.get(fn, fn)))
        if fn in alias:
            out.append((p, alias[fn]))
    return out


def toolbox_script_desc(path):
    """A script's description: the first ':: ' or 'REM ' line near its top (# for PowerShell)."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in [f.readline() for _ in range(8)]:
                m = re.match(r"\s*(?:::|rem\s|#)\s*(.+)", line, re.I)
                if m:
                    return m.group(1).strip()[:200]
    except OSError:
        pass
    return None


def toolbox_page(u):
    """The toolbox: Steam setups for the person's own PCs, then the BIOS files and keys, then the shared scripts."""
    items = []
    # The Steam setup: one file for every PC (it learns which PC from the ROMs folder it's pointed at).
    items.append({"section": "Steam setup", "kind": "steam", "id": "", "ok": True, "name": "Retro Cloud Steam setup",
                  "for": "Steam on any Windows PC with a Retro Cloud ROMs folder", "file": "Retro Cloud Steam setup.bat",
                  "how": "Run it on the PC: it asks where Steam, the Retro Cloud ROMs folder and each console's emulator are, "
                         "then Add to Steam on the dashboard adds games there with their artwork. Run it again any time to change an emulator."})
    for it in (CFG.get("toolbox") or {}).get("items") or []:
        try:
            fs = toolbox_files(it)
            size, ok = sum(os.path.getsize(p) for p, _ in fs), bool(fs)
        except OSError:
            size, ok = None, False
        one_zip = len(fs) == 1 and fs[0][1].lower().endswith(".zip") if ok else False
        items.append({"section": it.get("section", "Other"), "kind": "item", "id": it["id"], "name": it["name"], "for": it.get("for"),
                      "how": it.get("how"), "size": size, "ok": ok, "file": fs[0][1] if one_zip else it["id"] + ".zip",
                      # each file on its own too: some emulators want the file itself, not a zip (Eden's Keys: prod.keys)
                      "files": [n for _, n in fs] if ok and not one_zip and len(fs) > 1 else [],
                      "appOnly": bool(it.get("appOnly"))})   # only offered inside the Retro Cloud app (the page hides it elsewhere)
    apk, meta = app_apk()
    if apk:
        items.append({"section": "Apps", "kind": "app", "id": "android", "ok": True, "name": "Retro Cloud app for Android",
                      "for": "Android phones and handhelds", "file": "Retro Cloud.apk", "size": os.path.getsize(apk),
                      "version": meta.get("version"), "devices": android_devices(u),
                      "how": "This dashboard as an app, full screen, with its own icon."})
    sdir = os.path.join(toolbox_root(), "Scripts")
    try:
        names = sorted(fn for fn in os.listdir(sdir) if os.path.splitext(fn)[1].lower() in SCRIPT_EXTS)
    except OSError:
        names = []
    for fn in names:
        p = os.path.join(sdir, fn)
        items.append({"section": "Scripts", "kind": "script", "id": fn, "name": fn, "how": toolbox_script_desc(p),
                      "size": os.path.getsize(p), "ok": True, "file": fn})
    return {"items": items, "admin": is_admin(u), "root": toolbox_root() if is_admin(u) else None}


# A Toolbox script that has to find this hub (Retro Cloud folder check, Send a report, Sign in all my emulators) carries
# placeholders, filled in as it's downloaded: nothing about a particular hub is ever written into the scripts themselves.
SCRIPT_STAMPS = (b"__RC_HUB_ID__", b"__RC_HUB_URL__", b"__RC_HUB_SSH_KEY__")


def hub_lan_address():
    """This PC's address on the home network: its first private IPv4 address (not a link-local or loopback one, nor a
    Tailscale 100.x one). Read from the PC's own names; nothing is sent anywhere."""
    try:
        addrs = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        addrs = []
    for a in addrs:
        ip = ipaddress.ip_address(a)
        if ip.is_private and not ip.is_loopback and not ip.is_link_local and ip not in ipaddress.ip_network("100.64.0.0/10"):
            return a
    return "127.0.0.1"


def hub_url():
    """Where other devices reach this dashboard: the public address once there is one, else the home-network one."""
    return (public_cfg().get("url") or f"http://{hub_lan_address()}:{CFG.get('port') or 8790}").rstrip("/")


def hub_ssh_key():
    """The public half of the key this hub signs in to PCs with over SSH (the setup wizard makes it: ssh-keygen's
    default place for the account the dashboard runs as). Empty when there's none."""
    for name in ("id_ed25519.pub", "id_rsa.pub"):
        try:
            with open(os.path.join(os.path.expanduser("~"), ".ssh", name), encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            continue
    return ""


def stamped_script(path):
    """The script as it's downloaded: its placeholders filled in with this hub's Syncthing device ID, address and SSH
    key (a copy in data/toolbox-stamped). A script without placeholders is sent as it is."""
    with open(path, "rb") as f:
        data = f.read()
    if not any(s in data for s in SCRIPT_STAMPS):
        return path
    data = data.replace(b"__RC_HUB_ID__", (hub_id() or "").encode()).replace(b"__RC_HUB_URL__", hub_url().encode())
    data = data.replace(b"__RC_HUB_SSH_KEY__", hub_ssh_key().encode())
    out = os.path.join(DATA, "toolbox-stamped", os.path.basename(path))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as f:
        f.write(data)
    return out


def toolbox_download(q):
    """(file on disk, name to save it as) for ?item=, ?script= or ?app=android. A folder item is zipped into
    <root>/_zips once and made again only when its files change."""
    if (q.get("app") or [""])[0] == "android":
        apk, _ = app_apk()
        if not apk:
            raise ValueError("The Android app isn't on the hub yet")
        return apk, "Retro Cloud.apk"
    if (q.get("script") or [""])[0]:
        fn = os.path.basename((q.get("script") or [""])[0])
        p = os.path.join(toolbox_root(), "Scripts", fn)
        if os.path.splitext(fn)[1].lower() not in SCRIPT_EXTS or not os.path.isfile(p):
            raise ValueError("That script isn't in the toolbox any more")
        return stamped_script(p), fn
    it = toolbox_item((q.get("item") or [""])[0])
    fs = toolbox_files(it)
    if not fs:
        raise ValueError(f"The {it['name']} aren't on the hub right now")
    one = (q.get("file") or [""])[0]
    if one:   # just one of its files, under the name it has in the zip
        hit = next(((p, n) for p, n in fs if n == one), None)
        if not hit:
            raise ValueError(f"{one} isn't part of the {it['name']}")
        return hit
    if len(fs) == 1 and fs[0][1].lower().endswith(".zip"):
        return fs[0][0], fs[0][1]
    sig = hashlib.md5(repr([(n, os.path.getsize(p), int(os.path.getmtime(p))) for p, n in fs]).encode()).hexdigest()
    zdir = os.path.join(toolbox_root(), "_zips")
    zp, sp = os.path.join(zdir, it["id"] + ".zip"), os.path.join(zdir, it["id"] + ".sig")
    with TOOLBOX_LOCK:
        try:
            have = open(sp, encoding="utf-8").read().strip() if os.path.isfile(zp) else None
        except OSError:
            have = None
        if have != sig:
            os.makedirs(zdir, exist_ok=True)
            tmp = zp + ".rc-part"
            big = sum(os.path.getsize(p) for p, _ in fs) > 64 * 2 ** 20   # big ones (encrypted game data) don't squeeze
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED if big else zipfile.ZIP_DEFLATED) as z:
                for p, n in fs:
                    z.write(p, n)
            os.replace(tmp, zp)
            with open(sp, "w", encoding="utf-8") as f:
                f.write(sig)
    return zp, f"{it['name']}.zip"


# ---------------------------------------------------------------- the Retro Cloud app for Android
# The dashboard as an app (android/ in the repo: a Trusted Web Activity, so it's this site full screen and never needs
# rebuilding when the dashboard changes). Its APK sits in the toolbox (<root>/Android/Retro Cloud.apk, with a .json
# beside it saying its version). The Toolbox offers it to download, and sends it to anyone's own Android devices: one
# the hub reaches over ADB gets it installed there and then; one reached only through its Syncthing ROMs folder
# gets the APK in that folder, where its owner taps it to install (Android never lets another computer install an app
# by itself). The site names the app's signing key in /.well-known/assetlinks.json, so Chrome shows it without an
# address bar.
ANDROID_TYPES = {"phone", "fold", "duo", "tablet"}
APP_DEST = "/Retro Cloud app/Retro Cloud.apk"


def app_cfg():
    return CFG.get("androidApp") or {}


def app_apk():
    """(the APK on the hub, what its .json says about it), or (None, {}) while there isn't one."""
    p = os.path.join(toolbox_root(), *(app_cfg().get("apk") or "Android/Retro Cloud.apk").split("/"))
    if not os.path.isfile(p):
        return None, {}
    return p, load_json(os.path.splitext(p)[0] + ".json", {}) or {}


def assetlinks():
    """What Chrome checks before showing the app without an address bar: this site trusts the app with this key."""
    a = app_cfg()
    if not a.get("package") or not a.get("fingerprints"):
        return []
    return [{"relation": ["delegate_permission/common.handle_all_urls"],
             "target": {"namespace": "android_app", "package_name": a["package"], "sha256_cert_fingerprints": a["fingerprints"]}}]


def android_devices(u):
    """The Android devices this person can send the app to: their own only, the admin's included (nobody puts an app on
    someone else's device). How it gets there ("install" over ADB, "tap" for one reached through its ROMs folder) and
    how the last send to it went."""
    last = {}
    for j in list_transfers():
        if j.get("kind") == "app" and j.get("created", "") >= (last.get(j.get("device")) or {}).get("created", ""):
            last[j.get("device")] = j
    out = []
    for d in lib_devices():
        if d["type"] not in ANDROID_TYPES or d.get("via") not in ("adb", "inbox"):
            continue
        owner = device_owner(d["id"])
        if owner != u["id"]:
            continue
        j = last.get(d["id"])
        out.append({"id": d["id"], "name": d["name"], "type": d["type"], "how": "install" if d["via"] == "adb" else "tap",
                    "online": d["ready"], "reason": d["reason"], "owner": owner, "installed": installed_app(d),
                    "last": {k: j.get(k) for k in ("state", "error", "created", "updated", "version", "how")} if j else None})
    return sorted(out, key=lambda x: x["name"].lower())


APP_SEEN = {}   # device -> (when asked, the version installed or None)


def installed_app(d):
    """The app's version on a phone the hub reaches over ADB ("1.7.2"), asked at most every 2 minutes; None if it isn't
    installed there, or it can't be asked (a device reached through its ROMs folder: the page goes by the last send)."""
    if d.get("via") != "adb" or not d.get("ready"):
        return (APP_SEEN.get(d["id"]) or (0, None))[1]
    t, v = APP_SEEN.get(d["id"]) or (0, None)
    if time.time() - t > 120:
        try:
            link = link_for(d["id"])
            v = link.app_version(app_cfg().get("package") or "io.retrocloud.app") if hasattr(link, "app_version") else None
        except (IOError, OSError, ValueError, subprocess.SubprocessError):
            return v   # not answering just now: what it said last
        APP_SEEN[d["id"]] = (time.time(), v)
    return v


def app_send(body):
    """Send the app to one of this person's Android devices (see above). It waits in the queue while the device is
    off and goes when it's next reachable, like a game."""
    apk, meta = app_apk()
    if not apk:
        raise ValueError("The Android app isn't on the hub yet")
    d = next((x for x in android_devices(REQ.user) if x["id"] == body.get("device")), None)
    if not d:
        raise ValueError("That isn't one of your Android devices")
    j = new_job("app", d["id"], name="the Retro Cloud app", src=apk, dest=APP_DEST, size=os.path.getsize(apk),
                version=meta.get("version"), how=d["how"])
    LINK_WAKE.set()
    return {"ok": True, "job": j["id"], "how": d["how"], "name": d["name"], "online": d["online"]}


ACTIONS["/api/toolbox/app-send"] = app_send
BY_DEVICE["/api/toolbox/app-send"] = "device"   # only to your own device, the admin's included
BY_DEVICE["/api/ra/pc-signin"] = "device"     # only your own PC


# The app's own Android screen, "This device" (android/app/src/main/java/.../DeviceActivity.java): it finds the
# console folders on the device itself, lists the games already there, and downloads library games straight into them.
# The dashboard hands it a key (accounts.app_key) when it's opened from the app, so nobody signs in twice; that key
# only opens the /api/device/ answers below. DEVICE_FOLDERS are the folder names a console's games are kept under on
# Android (Daijishō, ES-DE, Retroid's own layout, RetroArch...), compared without case, spaces or punctuation. They're
# sent to the app, so adding a name here needs no new APK.
DEVICE_FOLDERS = {
    "nds": ["nds", "ds", "nintendods", "dslibrary"],
    "gba": ["gba", "gameboyadvance", "gameboyadvancelibrary"],
    "gbc": ["gbc", "gameboycolor", "gameboycolour", "gbclibrary"],
    "gb": ["gb", "gameboy", "gblibrary"],
    "3ds": ["3ds", "n3ds", "nintendo3ds", "3dslibrary"],
    "n64": ["n64", "nintendo64", "n64library"],
    "snes": ["snes", "sfc", "supernintendo", "supernes", "superfamicom", "sneslibrary"],
    "nes": ["nes", "famicom", "fc", "nintendo", "neslibrary"],
    "gc": ["gc", "gamecube", "ngc", "nintendogamecube"],
    "wii": ["wii", "nintendowii"],
    "ps1": ["ps1", "psx", "playstation", "playstation1", "ps1library"],
    "ps2": ["ps2", "playstation2"],
    "psp": ["psp", "playstationportable", "psplibrary"],
    "smd": ["megadrive", "genesis", "md", "smd", "segagenesis", "segamegadrive", "smdlibrary"],
    "sms": ["mastersystem", "sms", "segamastersystem", "smslibrary"],
    "gg": ["gamegear", "gg", "segagamegear", "gglibrary"],
    "switch": ["switch", "nintendoswitch", "nsw", "switchlibrary"],
}


def to_login(q):
    """Signing in first: the Android app's mark (its start address is /?android=1) goes along, so the dashboard still
    knows it's in the app afterwards (see index.html)."""
    return "/login?android=1" if (q.get("android") or [""])[0] == "1" else "/login"


def device_key(u, ip, agent):
    """POST /api/device/key: a key for this person's app to open its "This device" screen with (see above)."""
    token = ACCOUNTS.app_key(u["id"], ip=ip, agent=agent)
    ACCOUNTS.log("app-key", f"{u['name']} opened This device in the app · {accounts.describe_agent(agent)}", user=u["id"], ip=ip)
    return {"ok": True, "key": token}


def device_conflicts(u):
    """GET /api/device/conflicts (the app's key): this person's own games with two different saves waiting to be chosen
    between, for the app's notification (tapping it opens the game's page, where the choice is). Only their own: the
    games filter_snapshot gives their Saves page (saves never cross people). Light on the hub: each phone asks about
    every 15 minutes, and the answer is one pass over the scan already in memory (no disk, no NAS, no presence)."""
    with STATE.lock:
        games = list(STATE.snapshot.get("games", []))
    uid, admin = u["id"], admin_id()
    out = []
    for g in games:
        if g.get("owner", admin) != uid:
            continue
        for c in g.get("conflict", []):
            out.append({"key": g["key"], "name": g.get("name") or g["key"], "id": c["id"], "since": c.get("since")})
    return {"conflicts": out}


# A game to open next, per person: the app's save alert asks for one (with its key) as it opens the app, and the page
# opens it when it comes to the front. Chrome brings an app that's already open back as it was, and then reloads it
# at its start address, so the alert's own address (#game=...) never reaches the page; this does. It stays for 30
# seconds (the page that was showing and the reloaded one both open it); only the person's own games.
OPEN_NEXT = {}
OPEN_NEXT_FOR = 30


def device_open(u, body):
    """POST /api/device/open {key} (the app's key): this person's game to open when the page next looks."""
    key = str(body.get("key") or "")
    if not key or len(key) > 200 or game_owner(key) != u["id"]:
        raise Refused("Not one of your games.")
    OPEN_NEXT[u["id"]] = (key, time.time())
    return {"ok": True}


def open_next(u):
    """GET /api/open-next: the game the app asked to open in the last 30 seconds (and when, to tell one alert from
    the next), or nothing."""
    key, at = OPEN_NEXT.get(u["id"], (None, 0))
    if not key or time.time() - at >= OPEN_NEXT_FOR:
        OPEN_NEXT.pop(u["id"], None)
        return {"key": None}
    return {"key": key, "id": round(at, 3)}


def ask_answer(path, body, u, ip, agent):
    """POST /api/login/asks/approve {id, code} and /deny {id}: someone, signed in here, answering a request to sign in
    as them on another device (see Accounts.ask). Only their own requests: an admin can't answer for anyone else."""
    if path.endswith("/approve"):
        ACCOUNTS.approve_ask(body.get("id"), body.get("code"), u["id"], agent=agent, ip=ip)
    else:
        ACCOUNTS.deny_ask(body.get("id"), u["id"], agent=agent, ip=ip)
    return {"ok": True, "asks": ACCOUNTS.asks_for(u["id"])}


def rom_parts(sysc, it):
    """The files a library game is made of, in the order to download them: a .cue sheet's tracks first and the sheet
    last (a game list never finds a sheet whose tracks are still on their way), anything else on its own.
    [(file name, full path, size)]."""
    full = os.path.join(lib_cfg()["root"], sysc["folder"], *it["rel"].split("/"))
    if not it["file"].lower().endswith(".cue"):
        return [(it["file"], full, it.get("fileSize", it["size"]))]
    d = os.path.dirname(full)
    parts = []
    try:
        with open(full, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r'\s*FILE\s+"?(.+?)"?\s+\w+\s*$', line, re.I)
                name = os.path.basename(m.group(1).replace("\\", "/")) if m else None
                if name and name not in (p[0] for p in parts):
                    p = os.path.join(d, name)
                    if os.path.isfile(p):
                        parts.append((name, p, os.path.getsize(p)))
    except OSError:
        pass
    return parts + [(it["file"], full, os.path.getsize(full))]


def app_accepts(system):
    """The file types the Android app's devices play for a system, or None for anything: Azahar boots 3DS cartridge
    images but only installs a .cia (config androidApp.accepts can say otherwise)."""
    acc = (app_cfg().get("accepts") or {"3ds": [".3ds", ".cci", ".cxi"]}).get(system)
    return [e.lower() for e in acc] if acc else None


def app_ext_rank(it, acc):
    ext = os.path.splitext(it["file"])[1].lower()
    return acc.index(ext) if acc and ext in acc else 0


def device_game(it, files=None, convert=None):
    """One game as the app lists it: the file it downloads (and its parts), and every file name the game has on the hub
    (the app looks for any of them to tell it's already on the device)."""
    sysc = lib_system(it["system"])
    parts = rom_parts(sysc, it)
    g = {"id": it["id"], "gid": it.get("gid") or it["id"], "system": it["system"], "name": game_title(it), "file": it["file"],
         "label": it.get("label") or "", "size": sum(p[2] for p in parts), "parts": [{"name": p[0], "size": p[2]} for p in parts],
         "files": sorted(set(files or [it["file"]]))}
    if convert:
        g["convert"] = convert   # no copy it plays yet: the hub makes one first (device_prepare)
    cv = COVERS.info(it.get("key")) if it.get("key") else None
    if cv:   # the cover's version: the app keeps each cover until this changes (an upload, or one found later)
        g["cv"] = int(cv["s"].rsplit("=", 1)[1])
    return g


def app_game_items():
    """The hub games the app can offer, by game: {(system, gid): [its files]}. Updates and DLC aren't games to put in
    a console folder, and a 3DS file is only offered once it's been read (to know what it is)."""
    groups = {}
    for it in library_items():
        if it["system"] not in DEVICE_FOLDERS or it.get("folder") or it.get("part", "game") != "game" or it.get("pending") and it["system"] == "3ds":
            continue
        groups.setdefault((it["system"], it.get("gid") or it["id"]), []).append(it)
    return groups


def device_library():
    """GET /api/device/library: the consoles the app knows how to find on a device (with their folder names and file
    types), and every library game it can download, once each: a game kept in several file types (a .3ds and a .cia) is one
    game, offered as the file the device plays, or as one the hub will make for it (the 3DS conversions)."""
    systems = [{"id": s["id"], "name": s["name"], "short": s.get("short") or s["id"].upper(), "ext": s.get("ext") or [],
                "color": s.get("color"), "folders": DEVICE_FOLDERS[s["id"]]}
               for s in lib_cfg().get("systems", []) if s["id"] in DEVICE_FOLDERS and not s.get("folders")]
    known = {s["id"] for s in systems}
    games = []
    for (system, _), its in app_game_items().items():
        if system not in known:
            continue
        acc = app_accepts(system)
        files = [x["file"] for x in its]
        plays = [x for x in its if not acc or os.path.splitext(x["file"])[1].lower() in acc]
        if plays:
            use = min(plays, key=lambda x: (app_ext_rank(x, acc), bool(x.get("unverified")), bool(x.get("uploaded")), x["file"].lower()))
            if len(plays) > 1 and use.get("gid"):   # the same release, in a copy RetroAchievements unlocks achievements with
                sup, rel = ra().copies(use["gid"]), use.get("release")
                use = next((x for x in sorted(plays, key=lambda x: (app_ext_rank(x, acc), x["file"].lower()))
                            if sup.get(x["id"]) is True and x.get("release") == rel and sup.get(use["id"]) is not True), use)
            games.append(device_game(use, files))
            continue
        for x in sorted(its, key=lambda x: x["file"].lower()):
            try:
                _, conv = pick_format(x, APP_DEVICE, accepts=acc)
            except ValueError:
                continue   # nothing this device can play, and nothing the hub can make into one
            if conv:
                games.append(device_game(x, files, convert=conv["to"]))
                break
    games.sort(key=lambda g: (g["system"], g["name"].lower(), g["file"].lower()))
    return {"systems": systems, "games": games, "hub": public_cfg().get("url") or ""}


APP_DEVICE = "APP"   # conversions made for the app's downloads are queued as "APP-<person>" (see device_owner)


def device_prepare(item, u):
    """GET /api/device/prepare?item=: before the app downloads a game, the file it should get. {"ready": the game} when
    the hub has a copy the device plays (a 3DS game marked decrypted first, as emulators need); else the hub starts
    making one, kept on the hub like the dashboard's ({"converting": ".3ds", "state"}), and the app asks again until
    it's ready."""
    it = next((x for x in library_items() if x["id"] == item), None)
    if not it or it["system"] not in DEVICE_FOLDERS or it.get("folder"):
        raise ValueError("That game isn't in the library any more")
    acc = app_accepts(it["system"])
    try:
        use, conv = pick_format(it, APP_DEVICE, accepts=acc)
    except ValueError:
        raise ValueError(f"This device can't play {os.path.splitext(it['file'])[1]} files, and the hub can't make one it can")
    if conv:
        jobs = sorted((j for j in list_transfers() if j.get("kind") == "convert" and j.get("item") == it["id"] and j.get("to") == conv["to"]),
                      key=lambda j: j.get("updated") or j.get("created") or "", reverse=True)
        live = next((j for j in jobs if j.get("state") in ("queued", "sending")), None)
        if live:
            return {"converting": conv["to"], "state": live["state"]}
        if jobs and jobs[0].get("state") == "failed" and time.time() - _iso_ts(jobs[0].get("updated")) < 600:
            raise ValueError(f"Making a {conv['to']} copy didn't work: {jobs[0].get('error') or 'see the dashboard'}")
        if jobs and jobs[0].get("state") == "done" and os.path.exists(jobs[0].get("dest") or ""):
            library_items(force=True)   # made just now: the hub list picks it up in a moment
            return {"converting": conv["to"], "state": "listing"}
        queue_convert(it, {"id": f"{APP_DEVICE}-{u['id']}"}, conv, then={"kind": "app"})
        return {"converting": conv["to"], "state": "queued"}
    if use["system"] == "3ds" and acc and ".cia" not in acc:
        ready_for_emulators(use)
    its = app_game_items().get((use["system"], use.get("gid") or use["id"])) or [use]
    return {"ready": device_game(use, [x["file"] for x in its])}


def device_art(item):
    """GET /api/device/art?item=: the game's case art (boxart_for: the box scan by its official name, else its
    SteamGridDB cover), or None. The app shows it on the game and saves it beside a downloaded game for the game list."""
    it = next((x for x in library_items() if x["id"] == item), None)
    if not it or it["system"] not in DEVICE_FOLDERS:
        raise ValueError("That game isn't in the library any more")
    return boxart_for(it)


def device_toolbox(iid, name=None):
    """GET /api/device/toolbox-list?item= and /api/device/toolbox?item=&file= (the app's key): a toolbox item's files,
    for Set up my emulators to put where an emulator's first run asks for them (ARMSX2's PS2 BIOS, Eden's prod.keys
    and firmware: ANDROID_EMULATORS' "fetch"). With no name, {"files": [{name, size}]} (the app skips any it already
    has); with one, (that file on disk, its name). Only the item's own files, by the names they have in its zip; a
    one-file item (the Switch firmware zip) needs no name."""
    it = toolbox_item(iid)
    try:
        fs = toolbox_files(it)
    except OSError:   # the hub isn't answering
        fs = []
    if not fs:
        raise ValueError(f"The {it['name']} aren't on the hub right now")
    if name is None:
        return {"files": [{"name": n, "size": os.path.getsize(p)} for p, n in fs]}
    if not name:
        if len(fs) == 1:
            return fs[0]
        raise ValueError(f"Say which of the {it['name']} to get")
    hit = next(((p, n) for p, n in fs if n == name), None)
    if not hit:
        raise ValueError(f"{name} isn't part of the {it['name']}")
    return hit


THUMB_LOCK = threading.Lock()


IMAGE_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF")
BAD_ART = set()


def art_ok(art):
    """Is the cached cover really an image? A download that went wrong can leave something else under a .png name;
    that cover is treated as missing (and said once in the log), never sent to the app or crashed on."""
    try:
        with open(art, "rb") as f:
            ok = f.read(4).startswith(IMAGE_MAGIC)
    except OSError:
        return False
    if not ok and art not in BAD_ART:
        BAD_ART.add(art)
        problems.log.info("cover %s isn't an image: treated as missing", os.path.basename(art))
    return ok


def art_thumb(art):
    """A small copy of a cover for the app's grid (400 px tall, JPEG): made once and kept beside the covers, made again
    if the cover changes. The app keeps these, so after its first look every cover shows at once. None if the cover
    can't be read as an image."""
    d = os.path.join(BOXART_DIR, "thumbs")
    out = os.path.join(d, os.path.splitext(os.path.basename(art))[0] + ".jpg")
    with THUMB_LOCK:
        if os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(art):
            return out
        from PIL import Image, UnidentifiedImageError
        os.makedirs(d, exist_ok=True)
        try:
            img = Image.open(art)
            img.load()
        except (UnidentifiedImageError, OSError, ValueError):
            BAD_ART.add(art)
            problems.log.info("cover %s can't be read as an image: no small copy", os.path.basename(art))
            return None
        with img:
            img = img.convert("RGBA")
            bg = Image.new("RGBA", img.size, (28, 25, 38, 255))   # a see-through cover sits on the grid's own colour
            img = Image.alpha_composite(bg, img).convert("RGB")
            if img.height > 400:
                img = img.resize((max(1, round(img.width * 400 / img.height)), 400), Image.LANCZOS)
            img.save(out + ".tmp", "JPEG", quality=82, optimize=True)
        os.replace(out + ".tmp", out)
        return out


# ---------------------------------------------------------------- remote play: games in the browser (play.html)
# The game runs in the browser of whatever PC it's opened on (EmulatorJS: RetroArch's cores built for the web). The hub
# hands over the ROM and the person's newest save, and takes each new save back through the same safe path an upload
# uses (backed up first, the bridges told it was chosen, the guard's good copy). Switched on per person (Users page).
EJS_VERSION = "4.2.3"
EJS_CDN = f"https://cdn.emulatorjs.org/{EJS_VERSION}/data/"
EJS_DIR = os.path.join(DATA, "emulatorjs", EJS_VERSION)
EJS_LOCK = threading.Lock()
# library system -> the browser core, and the save formats it reads and writes as they are (RetroArch's own: the
# .srm twins on the hub are byte for byte what these cores keep). "new": the name a first save gets.
PLAY_SYSTEMS = {
    "gb": {"core": "gambatte", "formats": ["srm", "sav"], "new": "srm", "rtc": True},
    "gbc": {"core": "gambatte", "formats": ["srm", "sav"], "new": "srm", "rtc": True},
    "gba": {"core": "mgba", "formats": ["srm", "sav"], "new": "srm"},
    "nes": {"core": "fceumm", "formats": ["srm"], "new": "srm"},
    "snes": {"core": "snes9x", "formats": ["srm"], "new": "srm"},
    "smd": {"core": "genesis_plus_gx", "formats": ["srm"], "new": "srm"},
    "sms": {"core": "genesis_plus_gx", "formats": ["srm"], "new": "srm"},
    "gg": {"core": "genesis_plus_gx", "formats": ["srm"], "new": "srm"},
    "n64": {"core": "mupen64plus_next", "formats": ["srm"], "new": "srm"},
    "nds": {"core": "melonds", "formats": ["sav", "srm", "dsv"], "new": "sav"},
    "ps1": {"core": "pcsx_rearmed", "formats": ["srm", "mcd"], "new": "srm"},
    "psp": {"core": "ppsspp", "folder": True, "threads": True},
}
PLAY_SAVE_SIZES = {"n64": {0x48800}, "ps1": {0x20000}}   # what these cores' save files always are
BROWSER_BY = "BROWSER"   # who a save is credited to while it still holds exactly what a browser saved there
BROWSER_WRITES_FILE = os.path.join(DATA, "browser-writes.json")
BROWSER_WRITES = load_json(BROWSER_WRITES_FILE, {})   # "folder|file" (lower case) -> fingerprint of what a browser wrote
PLAY_TOKEN_DAYS = 2
PLAY_LAST_FILE = os.path.join(DATA, "browser-last.json")
PLAY_LAST = load_json(PLAY_LAST_FILE, {})   # "person|folder|file" -> {md5, norm} of what a browser last saved there (play_same_save)
PLAY_LIVE = {}   # (person, game key) -> when its player last said it's open (the "playing in the browser now" badge)
PLAY_LIVE_SECS = 90
PLAY_SETTINGS_FILE = os.path.join(DATA, "play-settings.json")
PLAY_SETTINGS = load_json(PLAY_SETTINGS_FILE, {})   # person -> {system: {controls, settings}, "_": {volume, muted}}
PLAY_SETTINGS_LOCK = threading.Lock()   # (two players saving settings at once: one at a time into the file)
# the player's own choices that saves depend on, and fast forward being on: never kept from (or for) a person
PLAY_FIXED = {"save-state-location", "rewindEnabled", "save-save-interval", "fastForward", "slowMotion"}   # (+ never opened sped up)


def play_secret():
    """The key play tokens are signed with (made once, kept in data/)."""
    p = os.path.join(DATA, "play-secret.bin")
    try:
        with open(p, "rb") as f:
            k = f.read()
        if len(k) >= 32:
            return k
    except OSError:
        pass
    k = os.urandom(32)
    write_private(p, k)
    return k


def play_token(claims):
    raw = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(play_secret(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{raw}.{sig}"


def play_claims(token, u):
    """What a play token says, checked: signed by this hub, for this person, not too old, remote play still on."""
    try:
        raw, sig = str(token or "").split(".", 1)
        ok = hmac.compare_digest(sig, hmac.new(play_secret(), raw.encode(), hashlib.sha256).hexdigest()[:32])
        c = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))) if ok else None
    except (ValueError, TypeError):
        c = None
    if not c or c.get("u") != u["id"] or time.time() - float(c.get("t") or 0) > PLAY_TOKEN_DAYS * 86400:
        raise Refused("That game session has ended: open the game's page and press Play again.")
    if not u.get("remotePlay"):
        raise Refused("Remote play is switched off for you.")
    return c


def play_system(system):
    sysc = lib_system(system)
    ps = PLAY_SYSTEMS.get(system)
    return (sysc, ps) if sysc and ps else (None, None)


def play_rom_item(gid, stems=()):
    """The game's file to play: its own game part (not an update or DLC). With several (regions, revisions), the one
    named like the person's save (a USA save with the USA ROM), else the first."""
    items = [it for it in library_items() if it.get("gid") == gid and (it.get("part") or "game") == "game"]
    want = {x.lower() for x in stems}
    items.sort(key=lambda it: (os.path.splitext(it["file"])[0].lower() not in want, it["file"].lower()))
    return items[0] if items else None


def play_save_game(gid, uid, plat_id):
    """The person's own save of a library game: their key, never anyone else's (the page's saveForGroup, on the hub)."""
    keys = {it.get("key") for it in library_items() if it.get("gid") == gid} - {None, ""}
    with STATE.lock:
        games = list(STATE.snapshot.get("games", []))
    for g in games:
        if g.get("owner", admin_id()) != uid or g.get("platform") != plat_id or strict_key_owner(g["key"]) != uid:
            continue
        if g["key"].split("@")[0] in keys or cover_alias(g["key"]) in keys:
            return g
    return None


def play_pick(g, ps, fpath):
    """Which file the browser plays from and saves to. -> (load path, load bytes, target rel). The newest of the files
    the core can read as they are (a .dsv loses its footer); saved back to the twin the core writes as it is."""
    files = [f for f in g.get("files") or [] if f.get("format") in ps["formats"]]
    if not files:
        return None, None, None
    newest = max(files, key=lambda f: (_iso_ts(f.get("modified")), f["rel"] == (g.get("latest") or {}).get("rel")))
    data = read_bytes(os.path.join(fpath, *newest["rel"].split("/")))
    if data is None:
        raise ValueError("The save can't be read right now (storage busy?): try again in a moment")
    if newest.get("format") == "dsv":
        data = savecheck.dsv_body(data)
    raw = [f for f in files if f.get("format") == ps["formats"][0]]
    if newest.get("format") == ps["formats"][0]:
        target = newest["rel"]
    elif raw:
        target = raw[0]["rel"]
    elif newest.get("format") == "dsv":
        target = os.path.splitext(os.path.basename(newest["rel"]))[0] + ".sav"
    else:
        target = newest["rel"]
    return newest["rel"], data, target


def play_pick_by_name(stem, ps, fpath):
    """No save matched to the game, but a file named after its ROM may still be there (one the saves list hasn't
    caught up with): played from, never started over. -> play_pick's (load rel, bytes, target rel)."""
    have = []
    for fmt in ps["formats"]:
        rel = f"{stem}.{fmt}"
        p = safe_join(fpath, rel)
        if os.path.isfile(p):
            have.append((os.path.getmtime(p), fmt, rel, p))
    if not have:
        return None, None, None
    _, fmt, rel, p = max(have)
    data = read_bytes(p)
    if data is None:
        raise ValueError("The save can't be read right now (storage busy?): try again in a moment")
    raw = next((h[2] for h in have if h[1] == ps["formats"][0]), None)
    return rel, savecheck.dsv_body(data) if fmt == "dsv" else data, raw or (f"{stem}.sav" if fmt == "dsv" else rel)


def play_md5(path):
    """A save file's md5 (lower case), "" for none: the play token's starting point (see play_save)."""
    data = read_bytes(path) if os.path.isfile(path) else None
    return hashlib.md5(data).hexdigest() if data is not None else ""


def play_folder_files(g, fpath):
    """A folder save's files (PSP): {rel: bytes} for the game's own save folders."""
    out = {}
    for f in g.get("files") or []:
        data = read_bytes(os.path.join(fpath, *f["rel"].split("/")))
        if data is not None:
            out[f["rel"]] = data
    return out


def folder_sig(files):
    return hashlib.md5("|".join(f"{r}:{hashlib.md5(d).hexdigest()}" for r, d in sorted(files.items())).encode()).hexdigest()


# Which copy of a game the browser plays, picked by the person on its Copies tab (a game with an old and a new version,
# or one RetroAchievements knows and one it doesn't): person -> {library game: item id}. Only ever their own.
PLAY_COPY_FILE = os.path.join(DATA, "play-copy.json")
PLAY_COPY = load_json(PLAY_COPY_FILE, {})
PLAY_COPY_LOCK = threading.Lock()


def play_copy_for(uid, gid):
    """(the library file the browser plays for this person, whether they picked it). Their pick while it's still one of
    the game's copies; else the one named like their save, when the game has more than one; else the first."""
    it = play_rom_item(gid)
    if not it:
        return None, False
    picked = (PLAY_COPY.get(uid) or {}).get(gid)
    mine = next((x for x in library_items() if x["id"] == picked and x.get("gid") == gid and (x.get("part") or "game") == "game"), None) if picked else None
    if mine:
        return mine, True
    sysc0 = lib_system(it["system"])
    g = play_save_game(gid, uid, (sysc0 or {}).get("platform") or it["system"])
    if g:   # the ROM named like their save, when the game has more than one
        it = play_rom_item(gid, [os.path.splitext(os.path.basename(f["rel"]))[0] for f in g.get("files") or []]) or it
    return it, False


def play_copy(body):
    """POST /api/play/copy {gid, item}: the copy the browser plays for the person asking ("" = Retro Cloud picks)."""
    gid, item = body.get("gid"), body.get("item")
    if not isinstance(gid, str) or not gid or len(gid) > 200 or not isinstance(item, str) or len(item) > 400:
        raise ValueError("That isn't a copy of a game")
    if item and not any(x["id"] == item and x.get("gid") == gid and (x.get("part") or "game") == "game" for x in library_items()):
        raise ValueError("That isn't one of this game's copies - refresh")
    uid = REQ.user["id"]
    with PLAY_COPY_LOCK:
        mine = dict(PLAY_COPY.get(uid) or {})
        if item:
            mine[gid] = item
        else:
            mine.pop(gid, None)
        PLAY_COPY[uid] = mine
        save_json(PLAY_COPY_FILE, PLAY_COPY)
    it, picked = play_copy_for(uid, gid)
    return {"ok": True, "item": it["id"] if it else None, "picked": picked}


def play_start(u, gid):
    """GET /api/play/start?gid=: what the player page needs. The ROM to fetch, the core, and the person's newest save
    (theirs only), or why it can't start (two different saves waiting to be chosen between)."""
    if not u.get("remotePlay"):
        raise Refused("Remote play is switched off for you.")
    it, _ = play_copy_for(u["id"], gid)
    if not it:
        raise ValueError("That game isn't in the library")
    sysc, ps = play_system(it["system"])
    if not ps:
        raise ValueError("This console can't be played in the browser")
    uid = u["id"]
    with STATE.lock:
        ready = bool(STATE.snapshot.get("generated"))
    if not ready:   # the saves list is still being read after a restart: a game started now could miss its save
        return {"blocked": "Retro Cloud is reading everyone's saves after a restart. The game starts by itself in a moment.", "wait": True}
    with in_space(uid):
        plat = next((p for p in plats(uid) if p["id"] == (sysc.get("platform") or sysc["id"])), None)
        if not plat or not plat.get("folder"):
            raise ValueError("There's no save folder for this console yet")
        fid, fpath = plat["folder"], folder_path(plat["folder"])
        g = play_save_game(gid, uid, plat["id"])
        if g and (g.get("conflict") or []):
            return {"blocked": "This game has two different saves. Choose which one to keep on its page first, then press Play."}
        stem = os.path.splitext(it["file"])[0]
        out = {"core": ps["core"], "system": it["system"], "threads": bool(ps.get("threads")), "title": (g or {}).get("name") or it.get("name") or stem,
               "gid": gid, "you": uid, "rom": {"url": f"/api/play/rom/{urllib.parse.quote(it['id'], safe='')}/" + urllib.parse.quote(play_rom_name(it))
                                          + "?v=" + "-".join(f"{int(float(d.get('mtime') or 0))}-{d.get('size') or 0}" for d in play_discs(it)),
                                   "name": play_rom_name(it), "size": sum(p[2] for p in play_rom_parts(sysc, it)),
                                   "discs": len(play_discs(it))},
               "cover": (cover_for(g["key"]) if g else None) or COVERS.info(it.get("key") or ""),
               "settings": play_settings_for(uid, it["system"]), "skin": skin_choice(uid, it["system"]),
               "ra": ra_web_play(uid, it["system"]), "cores": ra_web_cores(it["system"], RC_CORES_DIR, "/ejs-rc/")}
        claims = {"u": uid, "g": gid, "p": plat["id"], "f": fid, "t": int(time.time()), "s": it["system"],
                  "k": g["key"] if g else owned_key(f"{plat['id']}:{name_key(clean_name(stem))}", uid)}
        if ps.get("folder"):
            files = play_folder_files(g, fpath) if g else {}
            claims["d"] = sorted({r.split("/")[0] for r in files})
            out["saveFolder"] = [{"rel": r, "data": base64.b64encode(d).decode()} for r, d in sorted(files.items())]
            out["base"] = folder_sig(files) if files else ""
            out["saveFrom"] = (g.get("latest") or {}).get("modified") if g else None
        else:
            load_rel, data, target = play_pick(g, ps, fpath) if g else play_pick_by_name(stem, ps, fpath)
            claims["r"] = target or f"{stem}.{ps['new']}"
            out["save"] = {"data": base64.b64encode(data).decode(), "from": load_rel, "to": claims["r"],
                           "when": (g.get("latest") or {}).get("modified"), "by": (g.get("latest") or {}).get("by")} if data is not None else None
            out["base"] = play_md5(safe_join(fpath, claims["r"]))
            if ps.get("rtc") and out["save"]:   # the cartridge's clock (Pokemon Gold/Silver/Crystal), as Gambatte keeps it
                stem_rel = os.path.splitext(claims["r"])[0]   # (a .rtc of its own, else the clock on the save or its twin: the
                rtc = (read_bytes(safe_join(fpath, stem_rel + ".rtc")) or gb_clock_base(data)   # GBC bridge gives the .srm just
                       or gb_clock_base(read_bytes(safe_join(fpath, stem_rel + ".sav")) or b""))   # the RAM, the .sav keeps its clock)
                if rtc and len(rtc) <= 64:
                    out["save"]["rtc"] = base64.b64encode(rtc).decode()
        out["token"] = play_token(claims)
    problems.log.info("Remote play: %s started %s (%s, %s)", uid, gid, ps["core"], "save " + str(bool(g)))
    return out


PLAY_DISC_RE = re.compile(r"\s*[\(\[]\s*(?:disc|disk|cd)\s*(\d+)(?:\s*of\s*\d+)?\s*[\)\]]", re.I)


def play_discs(it):
    """A PlayStation game on more than one disc ("... (Disc 1).cue", "(Disc 2)"...): every disc of the set, in order,
    else just this one. They're one game in the library (the disc tag isn't part of a name)."""
    stem = os.path.splitext(it["file"])[0]
    if it["system"] != "ps1" or not PLAY_DISC_RE.search(stem):
        return [it]
    base, ext = PLAY_DISC_RE.sub("", stem).strip().lower(), os.path.splitext(it["file"])[1].lower()
    folder = os.path.dirname(it["rel"])
    by_no = {}
    for x in library_items():
        xs = os.path.splitext(x["file"])[0]
        m = PLAY_DISC_RE.search(xs)
        if (x["system"] == it["system"] and m and os.path.dirname(x["rel"]) == folder and (x.get("part") or "game") == "game"
                and PLAY_DISC_RE.sub("", xs).strip().lower() == base and os.path.splitext(x["file"])[1].lower() == ext):
            by_no.setdefault(int(m.group(1)), x)
    discs = [by_no[n] for n in sorted(by_no)]
    return discs if len(discs) > 1 else [it]


def play_rom_name(it):
    """The name the browser gets the game under: the file itself, a .zip of a disc's tracks with their .cue, or of
    every disc of a set with an .m3u listing them."""
    discs = play_discs(it)
    if len(discs) > 1:
        return PLAY_DISC_RE.sub("", os.path.splitext(it["file"])[0]).strip() + ".zip"
    return os.path.splitext(it["file"])[0] + ".zip" if it["file"].lower().endswith(".cue") else it["file"]


def play_rom_parts(sysc, it):
    """What goes in the game's .zip: [(name, path or the bytes themselves, size)]. A set of discs: each disc's files,
    then the .m3u (the disc list the PlayStation core reads, first disc first)."""
    discs = play_discs(it)
    if len(discs) == 1:
        return rom_parts(sysc, it)
    parts, seen = [], set()
    for d in discs:
        for part in rom_parts(sysc, d):
            if part[0] not in seen:
                seen.add(part[0])
                parts.append(part)
    m3u = "".join(d["file"] + "\n" for d in discs).encode("utf-8")
    return parts + [(os.path.splitext(play_rom_name(it))[0] + ".m3u", m3u, len(m3u))]


def play_trim(data, current):
    """A browser core can keep a save bigger than the one it was given: mGBA keeps 128 KB for a game whose save is
    32 KB, the rest left blank (0xFF). Back on the hub it's the size it was, so every other device's emulator gets the
    save it knows; only blank padding is ever cut, never data."""
    if current is None or len(data) <= len(current):
        return data
    tail = data[len(current):]
    return data[:len(current)] if tail.count(tail[:1]) == len(tail) and tail[:1] in (b"\x00", b"\xff") else data


def browser_writes_save():
    try:
        save_json(BROWSER_WRITES_FILE, BROWSER_WRITES)
    except OSError as e:
        problems.log.warning("couldn't keep the browser saves list: %s", e)


@one_at_a_time
def play_save(body):
    """POST /api/play/save {token, base, data | files}: a save the game made while playing in the browser. Written like
    an upload (backed up first, the bridges told it was chosen, the guard's good copy). If another device saved this
    game since the browser loaded its save (the file isn't what the browser started from), nothing is overwritten:
    the browser's copy is kept beside it as a conflict, to be chosen between on the game's page."""
    u = REQ.user
    c = play_claims(body.get("token"), u)
    uid = u["id"]
    with in_space(uid):
        plat = next((p for p in plats(uid) if p["id"] == c["p"]), None)
        if not plat or plat.get("folder") != c["f"] or folder_owner(c["f"]) != uid:
            raise Refused("That isn't one of your save folders.")
        fpath = folder_path(c["f"])
        if c.get("d") is not None:
            return play_save_folder(body, c, plat, fpath)
        data = base64.b64decode(body.get("data") or "")
        sizes = PLAY_SAVE_SIZES.get(c["p"])
        if not data or len(data) > 8 * 2 ** 20 or (sizes and len(data) not in sizes):
            raise ValueError("That save isn't the size this console's saves are")
        rel = c["r"]
        path = safe_join(fpath, rel)
        current = read_bytes(path) if os.path.isfile(path) else None
        data = play_trim(data, current)
        if current is None and data.count(data[:1]) == len(data) and data[:1] in (b"\x00", b"\xff"):
            raise ValueError("That save is empty (nothing has been saved in the game yet), so it wasn't kept")
        cur_md5 = hashlib.md5(current).hexdigest() if current is not None else ""
        new_md5 = hashlib.md5(data).hexdigest()
        if cur_md5 == new_md5 or (current is not None and play_norm(current) == play_norm(data)):
            play_rtc(body, c, plat, fpath, rel)   # (the same save: only its clock or padding differ)
            return {"ok": True, "base": cur_md5, "same": True}
        gkey = c["k"]
        if cur_md5 != str(body.get("base") or "") and not play_same_save(uid, c["f"], rel, current, body.get("base")):
            # another device saved it while this browser played: keep both, nothing overwritten
            stem, ext = os.path.splitext(rel)
            copy = f"{stem}.sync-conflict-{datetime.now():%Y%m%d-%H%M%S}-{BROWSER_BY}{ext}"
            write_save(safe_join(fpath, copy), data)
            scan_soon(c["f"])
            add_event(gkey, "conflict", "Saved in the browser while another device had saved too: both kept, choose on the game's page", BROWSER_BY, file=rel)
            problems.log.info("Remote play: %s saved %s in the browser over a newer save: kept as %s", uid, rel, copy)
            return {"ok": True, "conflict": True, "base": cur_md5}
        data = gb_clock_put(c, body, data, current)
        new_md5 = hashlib.md5(data).hexdigest()   # (what's written, clock and all: the browser's next save is measured from it)
        why = savecheck.problem(data, current, plat.get("progress")) if current is not None else savecheck.problem(data)
        if why:
            raise ValueError(f"That save looks broken ({why}), so it wasn't kept. Your last good save is still there.")
        if current is not None:
            backup_bytes(plat.get("backups") or plat.get("short") or plat["id"].upper(), os.path.basename(path), current, "before-browser")
        mark_chosen(plat, path, data)
        write_save(path, data)
        trust_save(c["f"], path, data)
        BROWSER_WRITES[f"{c['f']}|{rel}".lower()] = data_hash(path, "")
        browser_writes_save()
        play_last_keep(uid, c["f"], rel, data)
        play_rtc(body, c, plat, fpath, rel)
        pending = scan_soon(c["f"])
        add_event(gkey, "saved", "Saved in the browser", BROWSER_BY, file=rel)
        problems.log.info("Remote play: %s saved %s (%d bytes) in the browser", uid, rel, len(data))
        return {"ok": True, "base": new_md5, "syncPending": pending}


ACTIONS["/api/play/save"] = play_save   # (its permission check is the play token: the person, their own folder)


def play_norm(data):
    """A battery save without what only an emulator's bookkeeping changes: a Game Boy clock after the RAM (44 or 48
    bytes past a whole 512) and blank padding at the end."""
    if data and len(data) % 512 in (44, 48) and len(data) > 512:
        data = data[:len(data) - len(data) % 512]
    return data.rstrip(b"\xff").rstrip(b"\x00") if data else data


def play_last_keep(uid, fid, rel, data):
    PLAY_LAST[f"{uid}|{fid}|{rel}".lower()] = {"md5": hashlib.md5(data).hexdigest(), "norm": hashlib.md5(play_norm(data)).hexdigest()}
    try:
        save_json(PLAY_LAST_FILE, PLAY_LAST)
    except OSError as e:
        problems.log.warning("couldn't keep the browser's last saves: %s", e)


def play_same_save(uid, fid, rel, current, base):
    """The file isn't what the browser last saved, but only a converter on the hub changed it (the GBC bridge gives
    the .srm just the RAM, a clock or padding put on or taken off): the same save, not another device's."""
    last = PLAY_LAST.get(f"{uid}|{fid}|{rel}".lower())
    if not isinstance(last, dict) or current is None or last.get("md5") != str(base or ""):
        return False
    return hashlib.md5(play_norm(current)).hexdigest() == last.get("norm")


# A Game Boy cartridge's clock. VBA-M and mGBA keep it after the battery RAM: 5 registers (seconds, minutes, hours, day,
# day high bit + flags), the same 5 latched, each a 4-byte number, then the Unix time it was saved at (8 bytes; 4 in the
# 44-byte form). Gambatte (the browser's core) keeps one 8-byte number in a .rtc: the Unix time its clock read zero.
def gb_clock_base(data):
    """Gambatte's .rtc from a save with a VBA-M clock after it, None without one."""
    t = len(data or b"") % 512
    if t not in (44, 48) or len(data) <= t:
        return None
    regs = struct.unpack_from("<5I", data, len(data) - t)
    saved = struct.unpack_from("<Q" if t == 48 else "<I", data, len(data) - t + 40)[0]
    days = (regs[3] & 0xFF) | ((regs[4] & 1) << 8)
    return struct.pack("<Q", max(0, saved - (regs[0] % 60 + regs[1] % 60 * 60 + regs[2] % 24 * 3600 + days * 86400)))


def gb_clock_trailer(base, size, flags=0):
    """A VBA-M clock (size 44 or 48 bytes) reading now, from Gambatte's base time."""
    now = int(time.time())
    n = max(0, now - base)
    days = n // 86400
    hi = (flags & 0x40) | ((days >> 8) & 1) | (0x80 if days > 511 or flags & 0x80 else 0)
    regs = (n % 60, n // 60 % 60, n // 3600 % 24, days & 0xFF, hi)
    return struct.pack("<10I", *regs, *regs) + struct.pack("<Q" if size == 48 else "<I", now)


def gb_clock_put(c, body, data, current):
    """The browser's save with the cartridge's clock back on it: after the RAM in the VBA-M form when the save on the
    NAS has its clock there (what every other device reads), else nothing (a separate .rtc is play_rtc's)."""
    if not PLAY_SYSTEMS.get(c.get("s"), {}).get("rtc") or not body.get("rtc") or not current:
        return data
    t = len(current) % 512
    if t not in (44, 48) or len(current) <= t or len(data) != len(current) - t:
        return data
    try:
        base = struct.unpack("<Q", base64.b64decode(body["rtc"])[:8])[0]
    except (ValueError, TypeError, struct.error):
        return data
    return data + gb_clock_trailer(base, t, struct.unpack_from("<I", current, len(current) - t + 16)[0])


def play_rtc(body, c, plat, fpath, rel):
    """The Game Boys' clock as a .rtc file (Gambatte's) beside the save: kept up to date when one is there already."""
    if not PLAY_SYSTEMS.get(c.get("s"), {}).get("rtc") or not body.get("rtc"):
        return
    try:
        rtc = base64.b64decode(body["rtc"])
    except (ValueError, TypeError):
        return
    path = safe_join(fpath, os.path.splitext(rel)[0] + ".rtc")
    if not rtc or len(rtc) > 64 or not os.path.isfile(path):
        return
    if read_bytes(path) != rtc:
        write_save(path, rtc)


def play_alive(body):
    """POST /api/play/alive {token, done}: a player is open (every 30 s), or was closed. For the game page's and the
    Saves card's "Playing in the browser now"."""
    u = REQ.user
    c = play_claims(body.get("token"), u)
    key = (u["id"], c["k"])
    if body.get("done"):
        PLAY_LIVE.pop(key, None)
    else:
        PLAY_LIVE[key] = time.time()
    return {"ok": True}


def playing_now(uid):
    """The person's games open in a browser player right now (their keys)."""
    now = time.time()
    return sorted(k for (who, k), t in list(PLAY_LIVE.items()) if who == uid and now - t < PLAY_LIVE_SECS)


ACTIONS["/api/play/alive"] = play_alive


def play_settings_for(uid, system):
    """The person's player settings for a console (their controls, filter and core options) and their volume: they
    follow them to any computer they play on."""
    mine = PLAY_SETTINGS.get(uid) or {}
    return {"console": mine.get(system) or None, "sound": mine.get("_") or None, "touch": mine.get("_touch") or None}


def play_settings(body):
    """POST /api/play/settings {token, controls, settings, volume, muted}: the player's settings changed (EmulatorJS's
    own menu, the bar's volume). Kept for the person and the game's console."""
    u = REQ.user
    c = play_claims(body.get("token"), u)
    controls, settings = body.get("controls"), body.get("settings")
    if not isinstance(controls, dict) or not isinstance(settings, dict):
        raise ValueError("Those aren't the player's settings")
    settings = {str(k)[:80]: str(v)[:200] for k, v in list(settings.items())[:300] if str(k) not in PLAY_FIXED}
    if len(json.dumps(controls)) > 64 * 1024:
        raise ValueError("Those controls are too big to keep")
    vol = body.get("volume")
    with PLAY_SETTINGS_LOCK:
        mine = PLAY_SETTINGS.setdefault(u["id"], {})
        mine[c["s"]] = {"controls": controls, "settings": settings}
        if isinstance(vol, (int, float)) and not isinstance(vol, bool) and 0 <= vol <= 1:
            mine["_"] = {"volume": round(float(vol), 3), "muted": bool(body.get("muted"))}
        tb = body.get("touch") if isinstance(body.get("touch"), dict) else {}
        rec, op = dict(mine.get("_touch") or {}), tb.get("opacity")
        if isinstance(op, (int, float)) and not isinstance(op, bool) and 0.1 <= op <= 1:   # (phones: how see-through the buttons are)
            rec["opacity"] = round(float(op), 2)
        if isinstance(tb.get("layout"), dict):   # (and where they moved each button: upright and sideways, as screen fractions)
            num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 1
            rec["layout"] = {o: {k: [round(float(v[0]), 4), round(float(v[1]), 4)] for k, v in list(d.items())[:24]
                                 if re.fullmatch(r"[a-z0-9-]{1,24}", str(k)) and isinstance(v, (list, tuple)) and len(v) == 2 and all(num(x) for x in v)}
                             for o, d in tb["layout"].items() if o in ("land", "port") and isinstance(d, dict)}
        if isinstance(tb.get("dsSide"), bool):   # (a DS's two screens side by side when the phone is sideways)
            rec["dsSide"] = tb["dsSide"]
        if rec:
            mine["_touch"] = rec
        save_json(PLAY_SETTINGS_FILE, PLAY_SETTINGS)
    return {"ok": True}


ACTIONS["/api/play/settings"] = play_settings
ACTIONS["/api/favourites"] = favourite   # (see filter_library: each person's own list)
ACTIONS["/api/lists"] = game_list         # (the star tab's Backlog, Current Playthrough and Abandoned)
ACTIONS["/api/lists/custom"] = custom_list   # (lists of the person's own)
ACTIONS["/api/lists/order"] = list_order     # (a list's games in the person's own order)
ACTIONS["/api/play/copy"] = play_copy

# ---------------------------------------------------------------- phone skins (the Delta emulator's .deltaskin files)
# A person adds a skin file they have (the player's Menu, on a phone or a computer): a zip of info.json (where each
# button, thumbstick and the game's screen are, per phone and orientation) and its artwork (PNG, or PDF drawn by pdf.js
# in the player). Only the files info.json names are kept. Chosen per console in the player's settings ("_skins"); the
# Game Boy and Game Boy Color share Delta's GBC skins.
# The admin's skins are everyone's: kept once in data/skins-shared/<id>/, offered to every player, and the first one
# for a console (or the one the admin last picked) is what a player wears there until they pick for themselves.
# Anyone else's are their own, in data/skins/<person>/<id>/.
SKINS_DIR = os.path.join(DATA, "skins")
SHARED_SKINS_DIR = os.path.join(DATA, "skins-shared")
SHARED_SKIN_DEFAULTS = os.path.join(SHARED_SKINS_DIR, "defaults.json")   # console -> the skin everyone wears
SKIN_MAX = 30 * 2 ** 20            # the biggest skin file taken
SKIN_UNPACKED_MAX = 80 * 2 ** 20   # and the most it may unpack to (a zip that's mostly air is refused)
SKIN_TYPES = {"com.rileytestut.delta.game.gbc": "gbc", "com.rileytestut.delta.game.gba": "gba", "com.rileytestut.delta.game.n64": "n64",
              "com.rileytestut.delta.game.ds": "nds", "io.retrocloud.app.game.ps1": "ps1"}   # (Delta has no PlayStation: Retro Cloud's own name)
SKIN_FAMILY = {"gb": "gbc", "gbc": "gbc", "gba": "gba", "n64": "n64", "nds": "nds", "ps1": "ps1"}   # a console -> the skins it wears
SKIN_NAMES = {"gbc": "Game Boy Color", "gba": "GBA", "n64": "Nintendo 64", "nds": "Nintendo DS", "ps1": "PlayStation"}
SKIN_ASSET_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.@()+-]*\.(?:png|jpe?g|pdf)", re.I)
SKIN_LOCK = threading.Lock()


def skin_dir(uid):
    return os.path.join(SKINS_DIR, re.sub(r"[^A-Za-z0-9_-]", "_", uid))


def skin_path(uid, sid):
    """Where one of the skins a person can wear is kept (their own, or a shared one), or None."""
    if not re.fullmatch(r"[0-9a-f]{16}", sid or ""):
        return None
    for base in (skin_dir(uid), SHARED_SKINS_DIR):
        d = os.path.join(base, sid)
        if os.path.isfile(os.path.join(d, "skin.json")):
            return d
    return None


def skin_shared(d):
    return os.path.normcase(os.path.dirname(os.path.abspath(d))) == os.path.normcase(os.path.abspath(SHARED_SKINS_DIR))


def skins_of(uid):
    """The skins a person can wear: [{id, name, system, at, shared, removable}], everyone's first, then theirs, newest
    first. A shared one can only be taken away by the admin."""
    out, admin = [], is_admin(ACCOUNTS.get(uid))
    for base, shared in ((SHARED_SKINS_DIR, True), (skin_dir(uid), False)):
        found = []
        for sid in os.listdir(base) if os.path.isdir(base) else []:
            meta = load_json(os.path.join(base, sid, "skin.json"), None)
            if isinstance(meta, dict) and re.fullmatch(r"[0-9a-f]{16}", sid) and not any(x["id"] == sid for x in out):
                found.append({"id": sid, "name": meta.get("name") or "Skin", "system": meta.get("system"), "at": meta.get("at"),
                              "shared": shared, "removable": admin or not shared})
        out += sorted(found, key=lambda x: x.get("at") or "", reverse=True)
    return out


def skin_assets(info):
    """Every artwork file info.json names (all phones, both orientations, and the thumbsticks' own pictures)."""
    names = set()

    def walk(o):
        if isinstance(o, dict):
            a = o.get("assets")
            if isinstance(a, dict):
                names.update(v for v in a.values() if isinstance(v, str))
            t = o.get("thumbstick")
            if isinstance(t, dict) and isinstance(t.get("name"), str):
                names.add(t["name"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(info.get("representations") or {})
    return names


def skin_defaults():
    d = load_json(SHARED_SKIN_DEFAULTS, {})
    return d if isinstance(d, dict) else {}


def skin_add(uid, data):
    """A .deltaskin file -> kept (the admin's for everyone, anyone else's for them). Checked first: a zip, an info.json
    for a console phone play has, every artwork file it names there and small enough; nothing else is kept."""
    if not data or len(data) > SKIN_MAX:
        raise ValueError("That isn't a skin file, or it's too big (30 MB at most)")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        entries = {i.filename.replace("\\", "/").split("/")[-1]: i for i in z.infolist() if not i.is_dir()}
        if sum(i.file_size for i in z.infolist()) > SKIN_UNPACKED_MAX or len(entries) > 400:
            raise ValueError("That skin file is too big")
        info = json.loads(z.read(entries["info.json"]).decode("utf-8-sig"))
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("That isn't a Delta skin (.deltaskin): it needs its info.json")
    system = SKIN_TYPES.get(str(info.get("gameTypeIdentifier") or ""))
    if not system:
        raise ValueError(f"That skin isn't for a console phone play has skins for ({', '.join(SKIN_NAMES.values())})")
    if not isinstance(info.get("representations"), dict):
        raise ValueError("That skin has no layouts in it")
    names = skin_assets(info)
    bad = [n for n in names if not SKIN_ASSET_RE.fullmatch(n) or n not in entries]
    if not names or bad:
        raise ValueError(f"That skin is missing its artwork ({', '.join(sorted(bad)[:3]) or 'none named'})")
    sid = hashlib.sha1(data).hexdigest()[:16]
    shared = is_admin(ACCOUNTS.get(uid))
    d = os.path.join(SHARED_SKINS_DIR if shared else skin_dir(uid), sid)
    name = str(info.get("name") or "Skin")[:80]
    with SKIN_LOCK:
        os.makedirs(d, exist_ok=True)
        for n in names:
            with open(os.path.join(d, n), "wb") as f:
                f.write(z.read(entries[n]))
        save_json(os.path.join(d, "info.json"), info)
        save_json(os.path.join(d, "skin.json"), {"name": name, "system": system, "at": now_iso(), "by": uid})
        if shared:
            dfl = skin_defaults()
            if not skin_path(uid, dfl.get(system) or ""):   # (a console's first: what everyone wears there)
                dfl[system] = sid
                save_json(SHARED_SKIN_DEFAULTS, dfl)
    problems.log.info("Remote play: %s added the skin %s (%s)%s", uid, info.get("name"), system, ", for everyone" if shared else "")
    return {"ok": True, "id": sid, "name": name, "system": system, "shared": shared, "skins": skins_of(uid)}


def skin_choice(uid, system):
    """The skin the person wears on a console: {id, name, info}, or None (Retro Cloud's own). Their own pick ("" = Retro
    Cloud's own); none made, the console's shared one."""
    fam = SKIN_FAMILY.get(system)
    if not fam:
        return None
    picks = (PLAY_SETTINGS.get(uid) or {}).get("_skins") or {}
    sid = picks[fam] if fam in picks else skin_defaults().get(fam)
    d = skin_path(uid, sid) if sid else None
    info = load_json(os.path.join(d, "info.json"), None) if d else None
    if not isinstance(info, dict):
        return None
    meta = load_json(os.path.join(d, "skin.json"), {}) or {}
    return {"id": sid, "name": meta.get("name") or "Skin", "info": info}


def play_skins(body):
    """POST /api/play/skins {token, choose?: id or "", remove?: id}: the skins for the game's console, which one the
    person wears ("" = Retro Cloud's own), or one taken away (a shared one only by the admin: gone for everyone)."""
    u = REQ.user
    c = play_claims(body.get("token"), u)
    uid, fam = u["id"], SKIN_FAMILY.get(c["s"])
    if "remove" in body:
        sid = str(body.get("remove") or "")
        d = skin_path(uid, sid)
        if not d:
            raise ValueError("That skin isn't there any more")
        shared = skin_shared(d)
        if shared and not is_admin(u):
            raise Refused("That skin is everyone's: only the admin can take it away. Pick Retro Cloud to not wear it.")
        with SKIN_LOCK:
            shutil.rmtree(d, ignore_errors=True)
            if shared:
                dfl = skin_defaults()
                for k in [k for k, v in dfl.items() if v == sid]:
                    dfl.pop(k)
                save_json(SHARED_SKIN_DEFAULTS, dfl)
        with PLAY_SETTINGS_LOCK:
            for who in list(PLAY_SETTINGS) if shared else [uid]:
                picks = (PLAY_SETTINGS.get(who) or {}).get("_skins") or {}
                for k in [k for k, v in picks.items() if v == sid]:
                    picks.pop(k)
            save_json(PLAY_SETTINGS_FILE, PLAY_SETTINGS)
    if "choose" in body:
        sid = str(body.get("choose") or "")
        if not fam:
            raise ValueError("This console has no skins yet")
        d = skin_path(uid, sid) if sid else None
        if sid and not d:
            raise ValueError("That skin isn't there any more")
        if d and (load_json(os.path.join(d, "skin.json"), {}) or {}).get("system") != fam:
            raise ValueError("That skin is for another console")
        with PLAY_SETTINGS_LOCK:
            PLAY_SETTINGS.setdefault(uid, {}).setdefault("_skins", {})[fam] = sid   # ("": Retro Cloud's own, picked)
            save_json(PLAY_SETTINGS_FILE, PLAY_SETTINGS)
        if d and is_admin(u) and skin_shared(d):
            with SKIN_LOCK:   # (the admin's pick of a shared skin: what everyone who hasn't picked wears)
                dfl = skin_defaults()
                dfl[fam] = sid
                save_json(SHARED_SKIN_DEFAULTS, dfl)
    return {"ok": True, "skins": [s for s in skins_of(uid) if s["system"] == fam], "skin": skin_choice(uid, c["s"]),
            "admin": is_admin(u)}


ACTIONS["/api/play/skins"] = play_skins


def debug_pad(body):
    """POST /api/debug/pad: what a phone's browser reports about a controller (pad.html, the controller test page),
    written to the dashboard's log so it can be checked from the hub."""
    u = REQ.user
    text = json.dumps(body, separators=(",", ":"))[:1500]
    problems.log.info("Controller test from %s: %s", u["id"], text)
    return {"ok": True}


ACTIONS["/api/debug/pad"] = debug_pad
PLAYER_REPORTS = os.path.join(DATA, "player-reports")


def play_report(body):
    """POST /api/play/report {token, report}: Menu > Send a report in the player (a game that won't start, or shows
    nothing, on a phone): kept in data/player-reports/ for whoever looks into it, and a line in the log."""
    u = REQ.user
    c = play_claims(body.get("token"), u)
    text = json.dumps(body.get("report"), separators=(",", ":"), ensure_ascii=False)[:200000]
    os.makedirs(PLAYER_REPORTS, exist_ok=True)
    name = f"{datetime.now():%Y%m%d-%H%M%S}-{re.sub(r'[^A-Za-z0-9_-]', '_', u['id'])}.json"
    with open(os.path.join(PLAYER_REPORTS, name), "w", encoding="utf-8") as f:
        f.write(text)
    problems.log.info("Player report from %s (%s): data/player-reports/%s", u["id"], c.get("s"), name)
    return {"ok": True}


ACTIONS["/api/play/report"] = play_report

# pdf.js, for skins whose artwork is a PDF: kept on the hub after the first time it's asked for (like EmulatorJS)
PDFJS_VERSION = "3.11.174"
PDFJS_FILES = {"pdf.min.js", "pdf.worker.min.js"}


def pdfjs_file(name):
    if name not in PDFJS_FILES:
        return None
    path = os.path.join(DATA, "vendor", "pdfjs", PDFJS_VERSION, name)
    if os.path.isfile(path):
        return path
    with EJS_LOCK:
        if os.path.isfile(path):
            return path
        url = f"https://cdnjs.cloudflare.com/ajax/libs/pdf.js/{PDFJS_VERSION}/{name}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "RetroCloud"}), timeout=60) as r:
                data = r.read(8 * 2 ** 20 + 1)
        except (OSError, ValueError) as e:
            raise ValueError(f"pdf.js couldn't be fetched: {e}")
        if len(data) > 8 * 2 ** 20:
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "wb") as f:
            f.write(data)
        os.replace(path + ".part", path)
        return path



def play_save_folder(body, c, plat, fpath):
    """A folder save (PSP): the game's own save folders as the browser has them now. Only folders that look like a
    game's (ABCD12345...) are taken, and only this game's (the ones it had, or new ones it made in this session)."""
    files = {}
    for f in body.get("files") or []:
        rel = str(f.get("rel") or "").replace("\\", "/").strip("/")
        if not re.fullmatch(r"[A-Z]{4}\d{5}[A-Za-z0-9_]*(/[^/\\:*?\"<>|]+)+", rel) or ".." in rel.split("/"):
            continue
        files[rel] = base64.b64decode(f.get("data") or "")
    if not files or sum(len(d) for d in files.values()) > 64 * 2 ** 20:
        raise ValueError("That save isn't a PSP save")
    dirs = sorted({r.split("/")[0] for r in files})
    mine = set(c.get("d") or [])
    if mine and not set(dirs) & mine:
        raise ValueError("That save isn't this game's")
    current = {}
    for d in set(dirs) | mine:
        base = safe_join(fpath, d)
        for root, _, names in os.walk(base):
            for n in names:
                full = os.path.join(root, n)
                current[os.path.relpath(full, fpath).replace(os.sep, "/")] = read_bytes(full) or b""
    if current and folder_sig(current) == folder_sig(files):
        return {"ok": True, "base": folder_sig(files), "same": True}
    if current and folder_sig(current) != str(body.get("base") or ""):
        problems.log.info("Remote play: PSP save for %s changed elsewhere while playing in the browser: browser copy backed up", c["k"])
        for r, d in files.items():
            backup_bytes(plat.get("backups") or "PSP", r.replace("/", "_"), d, "browser-conflict")
        add_event(c["k"], "conflict", "Saved in the browser while another device had saved too: the browser's copy is in the backups", BROWSER_BY)
        return {"ok": True, "conflict": True, "base": folder_sig(current)}
    for r, d in current.items():
        backup_bytes(plat.get("backups") or "PSP", r.replace("/", "_"), d, "before-browser")
    for r, d in files.items():
        write_save(safe_join(fpath, r), d)
        BROWSER_WRITES[f"{c['f']}|{r}".lower()] = data_hash(safe_join(fpath, r), "")
    browser_writes_save()
    pending = scan_soon(c["f"])
    add_event(c["k"], "saved", "Saved in the browser", BROWSER_BY)
    problems.log.info("Remote play: %s saved %d PSP save file(s) in the browser", REQ.user["id"], len(files))
    return {"ok": True, "base": folder_sig(files), "syncPending": pending}


def ejs_file(rel):
    """One of EmulatorJS's own files (the loader, cores...), kept on the hub after the first time it's asked for, so
    playing never depends on anyone else's server (and a version is never changed under a game)."""
    if not re.fullmatch(r"[A-Za-z0-9_\-]+(/[A-Za-z0-9_\-]+)*\.[A-Za-z0-9.]+", rel or "") or ".." in rel:
        return None
    path = os.path.join(EJS_DIR, *rel.split("/"))
    if os.path.isfile(path):
        return path
    with EJS_LOCK:
        if os.path.isfile(path):
            return path
        try:
            req = urllib.request.Request(EJS_CDN + rel, headers={"User-Agent": "RetroCloud"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read(96 * 2 ** 20 + 1)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise ValueError(f"EmulatorJS's {rel} couldn't be fetched ({e.code})")
        except (OSError, ValueError) as e:
            raise ValueError(f"EmulatorJS's {rel} couldn't be fetched: {e}")
        if len(data) > 96 * 2 ** 20:
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        problems.log.info("Remote play: kept EmulatorJS %s %s (%d KB)", EJS_VERSION, rel, len(data) // 1024)
        return path


def device_rom_file(item, name):
    """The hub file for one part of a game the app is downloading (it must be one of that game's own parts)."""
    it = next((x for x in library_items() if x["id"] == item), None)
    sysc = lib_system(it["system"]) if it else None
    if not it or not sysc or it["system"] not in DEVICE_FOLDERS or it.get("folder"):
        raise ValueError("That game isn't in the library any more")
    part = next((p for p in rom_parts(sysc, it) if p[0] == name), None)
    if not part:
        raise ValueError("That file isn't part of the game")
    return part[1]


PRESENCE = {"at": 0.0, "by": {}}
PRESENCE_LOCK = threading.Lock()
PRESENCE_TTL = 5   # seconds: every tab asking within this gets the same answer


def iso_epoch(s):
    """An ISO time from Syncthing as seconds, 0 for none (it says 1970 for a device it has never seen)."""
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0
    return t if t > 86400 else 0


def device_presence():
    """Whether each device is on now, and when it was last seen: one answer for the Saves, ROMs, Friends and Users
    tabs, at most PRESENCE_TTL old, so no tab says a device is on while another says it's off. A device is on when
    anything reaches it now: its Syncthing is connected, its link answers (SSH, ADB, Samba, its ROMs inbox), or its
    bridge is in a session with it (a 3DS). The same record sits under every id the device has: its Syncthing ID,
    its ROMs-tab id and its bridge's id. Returns ({id: {"online", "lastSeen", "pid"}}, when it was worked out)."""
    with PRESENCE_LOCK:
        if time.time() - PRESENCE["at"] < PRESENCE_TTL:
            return PRESENCE["by"], PRESENCE["at"]
    now = time.time()
    try:
        conns = (ST.get("/rest/system/connections") or {}).get("connections") or {}
        dstats = ST.get("/rest/stats/device") or {}
    except Exception:   # Syncthing not answering: the links and bridges still say what they reach
        conns, dstats = {}, {}
    recs = {}

    def rec(*ids):
        ids = [i for i in ids if i]
        r = next((recs[i] for i in ids if i in recs), None) or {"online": False, "seen": 0, "pid": ids[0]}
        for i in ids:
            recs[i] = r
        return r

    def add(r, online, seen):
        r["online"] = r["online"] or bool(online)
        r["seen"] = max(r["seen"], seen or 0)

    for did in set(conns) | set(dstats):
        on = bool((conns.get(did) or {}).get("connected"))
        add(rec(did), on, now if on else iso_epoch((dstats.get(did) or {}).get("lastSeen")))
    for x in CFG.extra_devices():
        dv = load_json(os.path.normpath(os.path.join(HERE, x["state"])), {}).get(x.get("stateKey", "device")) or {}
        seen = dv.get("seen") or 0
        add(rec(x["id"]), dv.get("online") and now - seen < x.get("onlineSeconds", 90), seen)
    for lid, dc in lib_cfg().get("devices", {}).items():
        sid = dc.get("syncthing")
        sid = next((d for d in recs if sid and len(d) > 7 and d.startswith(sid)), sid)   # config gives the short form
        r = rec(sid, lid) if sid else rec(lid)
        if dc.get("via") and dc.get("state"):
            dv = load_json(state_path(dc["state"]), {}).get("device") or {}
            seen = dv.get("seen") or 0
            add(r, dv.get("online") and now - seen < dc.get("onlineSeconds", 150), seen)
    by = {i: {"online": r["online"], "pid": r["pid"],
              "lastSeen": datetime.fromtimestamp(r["seen"], timezone.utc).isoformat() if r["seen"] else None}
          for i, r in recs.items()}
    with PRESENCE_LOCK:
        PRESENCE.update(at=now, by=by)
    return by, now


def with_presence(devs):
    """Devices with whether they're on from device_presence (the hub is always on)."""
    by, _ = device_presence()
    out = []
    for d in devs:
        p = None if d.get("hub") else by.get(d["id"])
        if p:
            d = dict(d, online=p["online"], lastSeen=p["lastSeen"] or d.get("lastSeen"), pid=p["pid"])
            if not p["online"] and d.get("address") and not d.get("extra"):
                d["address"] = None
        out.append(d)
    return out


def filter_snapshot(snap, u):
    """What one person sees: their own devices, platforms, games, conflicts, backups and kept-back saves. The hub is
    shown to everyone (it keeps their saves too) but only with their own folders. Bridges are the admin's to watch."""
    uid = u["id"]
    out = dict(snap)
    mine_f = {p["folder"] for p in snap.get("platforms", []) if p.get("owner", admin_id()) == uid}
    devs = []
    for d in snap.get("devices", []):
        if d.get("owner", admin_id()) == uid or d.get("hub"):
            d = dict(d, folders=[f for f in d.get("folders", []) if f in mine_f], awaiting=[f for f in d.get("awaiting", []) if f in mine_f])
            if "canSync" in d:
                d["canSync"] = [f for f in d["canSync"] if f in mine_f]
            devs.append(d)
    mine_d = {d["id"] for d in devs}
    out["devices"] = with_presence(devs)
    out["presenceAt"] = device_presence()[1]
    out["platforms"] = [dict(p, devices=[x for x in p.get("devices", []) if x in mine_d]) for p in snap.get("platforms", [])
                        if p.get("owner", admin_id()) == uid]
    out["games"] = [g for g in snap.get("games", []) if g.get("owner", admin_id()) == uid]
    keys = {g["key"] for g in out["games"]}
    out["conflicts"] = [c for c in snap.get("conflicts", []) if c.get("game") in keys]
    out["backups"] = [b for b in snap.get("backups", []) if b.get("owner", admin_id()) == uid]
    out["guard"] = [i for i in snap.get("guard", []) if folder_owner(i.get("folder")) == uid]
    if not is_admin(u):
        out["bridges"] = []
    return out


def me(u):
    """The signed-in person, for the corner of the page."""
    p = accounts.Accounts.public(u)
    p["colours"] = accounts.COLOURS
    p["public"] = public_cfg().get("url")
    p["ra"] = dict(ra().me(u["id"]), feed=ra().feed_on(u["id"]))   # RetroAchievements points under their name (stored: no request)
    if is_admin(u):
        p["inbox"] = inbox_count()   # new emulator suggestions waiting
    return p


FRIEND_GAMES = 6          # recent games shown per friend: two full rows of three in their card
PLAYING_NOW = 3600        # a save this recent shows as "playing now"


def friends_page(u):
    """The Friends tab: everyone else with an account, whether they're on, and what they've played lately. Only the
    games' names, art and when they were last saved: never anyone's save files."""
    ra().refresh_friends(u["id"])   # their RetroAchievements numbers and status lines checked again (at most every 5 min)
    with STATE.lock:
        games = list(STATE.snapshot.get("games", []))
        devs = list(STATE.snapshot.get("devices", []))
    devs = with_presence(devs)
    plats = {p["id"]: p for p in CFG.platforms()}
    names = {d["id"]: d for d in devs}
    out = []
    for p in people():
        if p["id"] == u["id"]:
            continue
        theirs = [g for g in games if g.get("owner", admin_id()) == p["id"] and (g.get("latest") or {}).get("modified")]
        theirs.sort(key=lambda g: g["latest"]["modified"], reverse=True)
        recent = []
        for g in theirs[:FRIEND_GAMES]:
            lby = (g.get("latest") or {}).get("by")
            by = {"name": "Browser"} if lby == BROWSER_BY else names.get(lby) or {}
            pl = plats.get(g["platform"], {})
            recent.append({"name": g["name"], "platform": g["platform"], "short": pl.get("short", g["platform"].upper()),
                           "color": pl.get("color"), "when": g["latest"]["modified"], "art": g.get("art"), "cover": cover_for(g["key"]),
                           "device": None if by.get("hub") else by.get("name"), "deviceType": by.get("type")})
        finished = []   # games they've marked completed or 100% (any of their saves: the active one or a slot)
        for g in games:
            if g.get("owner", admin_id()) != p["id"]:
                continue
            saves = [(g.get("activeName") or "Current save", g.get("activeMarks") or {})] + \
                    [(x.get("name") or f"Slot {x.get('n')}", x.get("marks") or {}) for x in g.get("slots") or []]
            saves = [{"name": n, "mark": "full" if m.get("full") else "completed"} for n, m in saves if m.get("completed") or m.get("full")]
            if saves:
                pl = plats.get(g["platform"], {})
                finished.append({"name": g["name"], "platform": g["platform"], "short": pl.get("short", g["platform"].upper()),
                                 "color": pl.get("color"), "art": g.get("art"), "cover": cover_for(g["key"]), "saves": saves,
                                 "mark": "full" if any(x["mark"] == "full" for x in saves) else "completed"})
        finished.sort(key=lambda x: (x["mark"] != "full", x["name"].lower()))
        mine = [d for d in devs if d.get("owner", admin_id()) == p["id"] and not d.get("hub")]
        on = [d["name"] for d in mine if d.get("online")]
        try:
            now = recent and time.time() - datetime.fromisoformat(recent[0]["when"]).timestamp() < PLAYING_NOW
        except (TypeError, ValueError):
            now = False
        out.append({"id": p["id"], "name": p["name"], "colour": p.get("colour"), "picture": p.get("picture"), "role": p["role"],
                    "online": on, "devices": len(mine), "playingNow": recent[0]["name"] if now else None, "recent": recent,
                    "games": len(theirs), "finished": finished, "ra": ra().friend_card(p["id"])})
    out.sort(key=lambda f: (f["recent"][0]["when"] if f["recent"] else ""), reverse=True)
    return {"friends": out}


def users_page():
    """The admin's Users page: everyone, whether they're signed in, and how their devices are doing."""
    with STATE.lock:
        devs = list(STATE.snapshot.get("devices", []))
    devs = with_presence(devs)
    out = []
    for u in people():
        p = accounts.Accounts.public(u)
        p["signedInNow"] = ACCOUNTS.signed_in_now(u["id"])
        p["devices"] = [{k: d.get(k) for k in ("id", "name", "type", "online", "lastSeen", "hub")} for d in devs
                        if d.get("owner", admin_id()) == u["id"] and not d.get("hub")]
        p["poolAdded"] = sum(1 for v in load_json(POOL_ADDED_FILE, {}).values() if v == u["id"])
        a = ra().account(u["id"])   # linked or not, never the key
        p["ra"] = {"linked": bool(a), "user": a and a.get("user"), "status": a and a.get("status"), "share": bool(a and a.get("share", True)),
                   "checked": a and ra().store.user(u["id"]).get("checked")}
        out.append(p)
    names = {u["id"]: u["name"] for u in people()}
    hist = [dict(h, name=names.get(h.get("user"))) for h in ACCOUNTS.history(80)]
    return {"users": out, "history": hist, "colours": accounts.COLOURS}


# ---------------------------------------------------------------- RetroAchievements (see retroach.py)

RA_DIR = os.path.join(DATA, "ra")
RA_HOLD = {"ra": None, "lock": threading.Lock()}


class RAHost:
    """What retroach.RA needs from the dashboard."""
    load_json = staticmethod(load_json)
    save_json = staticmethod(save_json)

    @property
    def hasher(self):
        return (CFG.get("retroAchievements") or {}).get("hasher") or os.path.join(HERE, "..", "tools", "ra", "RAHasher.exe")

    def people(self):
        return people()

    def lib_items(self):
        return LIB.get("items") or []

    def lib_info(self, iid):
        rec = lib_ids().get(iid)
        return rec.get("info") if rec else None

    saved = 0.0

    def set_lib_info(self, iid, k, v):
        """Kept with what's known inside the file; written to disk at most every 20 s (the night pass hashes one file
        after another: not a rewrite of the whole list for each). An unsaved one is only hashed again after a restart."""
        ids = lib_ids()   # (takes the lock itself: not inside it)
        with IDS["lock"]:
            rec = ids.get(iid)
            if rec is not None:
                rec.setdefault("info", {})[k] = v
                if time.time() - RAHost.saved > 20:
                    RAHost.saved = time.time()
                    save_json(IDS_FILE, ids)

    def lib_path(self, it):
        sysc = next(s for s in lib_cfg().get("systems", []) if s["id"] == it["system"])
        return safe_join(os.path.join(lib_cfg()["root"], sysc["folder"]), it["rel"])

    def saves(self, uid):
        """That person's save games, each with the library game it's the same game as (romGid; the page's romGroupFor)."""
        with STATE.lock:
            games = list(STATE.snapshot.get("games", []))
        by_key = {}
        for it in self.lib_items():
            if (it.get("part") or "game") == "game" and it.get("key"):
                by_key.setdefault(it["key"], it.get("gid"))
        out = []
        for g in games:
            if g.get("owner", admin_id()) != uid or g.get("role") == "app":
                continue
            base = cover_alias(g["key"]) or str(g["key"]).split("@")[0]
            out.append({"key": g["key"], "name": g["name"], "platform": g["platform"], "romGid": by_key.get(base)})
        return out

    def save_platforms(self):
        return [p["id"] for p in CFG.platforms()]

    def report(self, key, message, **kw):
        problems.report(key, message, **kw)

    def clear(self, key):
        problems.clear(key)

    def add_event(self, gkey, kind, text, **kw):
        add_event(gkey, kind, text, **kw)

    def log(self, text):
        problems.log.info(text)


def ra():
    """The RetroAchievements feature (made on first use, so a test's data folder is the one it uses)."""
    with RA_HOLD["lock"]:
        if RA_HOLD["ra"] is None:
            RA_HOLD["ra"] = retroach.RA(RA_DIR, RAHost())
        return RA_HOLD["ra"]


# ---------------------------------------------------------------- RetroAchievements in the browser player
# The player's cores carry RetroArch's own achievement code (tools/ra-cores: EmulatorJS's build with HAVE_CHEEVOS on),
# so achievements work as they do in RetroArch: its rcheevos, its memory maps, its pop-ups. The page points RetroArch's
# achievement host (cheevos_custom_host) at /api/ra/web, so what RetroArch sends RetroAchievements comes here: each
# request is passed on as the person playing, with the emulator login they gave Retro Cloud once (Your account > Sign
# in once) in place of RA_WEB_TOKEN. The login never reaches the browser, only an emulator's calls are passed on, and
# play is casual (the page turns hardcore off: RetroAchievements takes hardcore from approved emulators only).
RA_CORES_DIR = os.path.join(DATA, "emulatorjs", "ra")   # <core>-legacy-wasm.data and reports/<core>.json, as built
RA_WEB_TOKEN = "retrocloud"   # what RetroArch in the browser holds in place of the login
RA_WEB_CALLS = {"login2", "gameid", "patch", "startsession", "ping", "awardachievement", "submitlbentry", "unlocks",
                "achievementwondata", "lbinfo"}   # (rcheevos 11.6's rc_client: everything an emulator asks)
RA_WEB_MEDIA = re.compile(r"(Badge|Images|UserPic)/[A-Za-z0-9_.-]{1,64}\.png")
RA_WEB_UA = "RetroCloud/1.0 (in-browser player: EmulatorJS 4.2.3 build of RetroArch) rcheevos/11.6"
RA_WEB_CORE_FILE = re.compile(r"/ejs-ra/(reports/[a-z0-9_]+\.json|[a-z0-9_]+(-legacy)?-wasm\.data)")
# Retro Cloud's own build of a core, played by everyone (with no achievements: those play RA_CORES_DIR's): EmulatorJS's
# core built as it is (tools/ra-cores/build.sh, CHEEVOS=0) with a fix of its own. melonDS: it reads a DS game itself and
# keeps it through a reset (melonds-memory.patch), so a phone's browser holds one copy of a game of up to 512 MB, not
# three. None there: EmulatorJS's own core, as before.
RC_CORES_DIR = os.path.join(DATA, "emulatorjs", "rc")
# a disc file's CRC once it's been sent in a .zip (path, size, mtime -> CRC): a download carried on part way through
# doesn't read the whole disc again just to work out the CRC that follows it
ZIP_CRCS = {}
RC_CORE_FILE = re.compile(r"/ejs-rc/(reports/[a-z0-9_]+\.json|[a-z0-9_]+(-legacy)?-wasm\.data)")


def ra_web_login(uid):
    """(username, token): the person's emulator login, or None (not signed in once, or RetroAchievements refused it)."""
    p = ra().prefs(uid)
    if not p.get("connect") or p.get("connectBad") or not p.get("connectUser"):
        return None
    token = retroach.unprotect(p["connect"])
    return (p["connectUser"], token) if token else None


def ra_web_cores(system, base=None, route="/ejs-ra/"):
    """EmulatorJS file name -> where the page gets it: this console's core with RetroArch's achievement code (or, with
    RC_CORES_DIR, Retro Cloud's own build of it), or None when none has been built (tools/ra-cores/build.sh) and put
    on the hub."""
    base = base or RA_CORES_DIR
    core = (PLAY_SYSTEMS.get(system) or {}).get("core")
    if not core or (PLAY_SYSTEMS.get(system) or {}).get("threads"):
        return None
    report = os.path.join(base, "reports", f"{core}.json")
    # built as EmulatorJS 4.2.3 plays it: the legacy (WebGL 1) build, or the WebGL 2 one (N64, PS1, DS)
    name = next((n for n in (f"{core}-legacy-wasm.data", f"{core}-wasm.data") if os.path.isfile(os.path.join(base, n))), None)
    if not name or not os.path.isfile(report):
        return None
    v = str(int(os.path.getmtime(os.path.join(base, name))))
    url = f"{route}{name}?v={v}"
    # (EmulatorJS keeps a downloaded core by its report's buildStart, so a new build is fetched again. A legacy build
    # also stands in for the WebGL 2 name, which it runs on too; a WebGL 2 build never for the legacy one, which
    # EmulatorJS asks for when the browser has no WebGL 2: that browser keeps EmulatorJS's own core.)
    out = {name: url, f"{core}.json": f"{route}reports/{core}.json?v={v}"}
    if name.endswith("-legacy-wasm.data"):
        out[f"{core}-wasm.data"] = url
    return out


def ra_web_play(uid, system):
    """What play_start tells the page about RetroAchievements: None plays with EmulatorJS's own core, as before."""
    if system not in retroach.CONSOLES:
        return None
    cores = ra_web_cores(system)
    login = ra_web_login(uid) if cores else None
    return {"user": login[0], "token": RA_WEB_TOKEN, "core": cores} if login else None


def ra_web_request(u, raw):
    """POST /api/ra/web/dorequest.php: one of RetroArch's requests, passed on as the person playing. Always answered
    with RetroAchievements' own JSON and a 200: RetroArch's web build drops the body of any other answer (its errors
    included), and rcheevos reads RetroAchievements' errors from the body."""
    form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
    r = (form.get("r") or [""])[0]
    if r not in RA_WEB_CALLS:
        return {"Success": False, "Error": "Retro Cloud doesn't pass that request on."}
    login = ra_web_login(u["id"])
    if not login:
        return {"Success": False, "Code": "invalid_credentials", "Error": "Sign in to RetroAchievements once in Your account on Retro Cloud."}
    user, token = login
    form.pop("p", None)   # (never a password: the login is the token)
    if r == "login2" or "u" in form:
        form["u"] = [user]
    if r == "login2" or "t" in form:
        form["t"] = [token]
    req = urllib.request.Request(os.environ.get("RC_RA_CONNECT") or retroach.CONNECT, data=urllib.parse.urlencode(form, doseq=True).encode(),
                                 headers={"User-Agent": RA_WEB_UA, "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with ra().client.opener(req, timeout=30) as resp:   # (the RetroAchievements client's own way out)
            body = resp.read(4 * 2 ** 20)
    except urllib.error.HTTPError as e:   # (RetroAchievements' refusals come with a JSON body: passed on as they are)
        body = e.read(64 * 1024)
    except (urllib.error.URLError, OSError, http.client.HTTPException):
        return {"Success": False, "Error": "Couldn't reach RetroAchievements just now."}
    try:
        out = json.loads(body.decode("utf-8"))
    except ValueError:
        return {"Success": False, "Error": "RetroAchievements sent something that isn't JSON."}
    if isinstance(out, dict) and "Token" in out:   # (login2: RetroArch keeps the stand-in, never the login)
        out["Token"] = RA_WEB_TOKEN
    if r == "awardachievement" and isinstance(out, dict):
        problems.log.info("RetroAchievements: %s unlocked achievement %s playing in the browser%s", u["id"], (form.get("a") or ["?"])[0],
                          "" if out.get("Success") else f" (RetroAchievements said: {out.get('Error')})")
    return out


def ra_web_media(path):
    """GET /api/ra/web/<Badge|Images|UserPic>/<name>.png: a picture RetroArch shows (a badge, the game's icon, the
    person's picture), from RetroAchievements' image server, kept on the hub (a badge never changes under its name; a
    person's picture is looked at again after a day). The file, or None."""
    if not RA_WEB_MEDIA.fullmatch(path):
        return None
    f = os.path.join(RA_DIR, "media", *path.split("/"))
    if os.path.isfile(f) and (not path.startswith("UserPic/") or time.time() - os.path.getmtime(f) < 86400):
        return f
    try:
        req = urllib.request.Request((os.environ.get("RC_RA_MEDIA") or "https://media.retroachievements.org/") + path, headers={"User-Agent": retroach.UA})
        with ra().client.opener(req, timeout=30) as r:
            data = r.read(2 * 2 ** 20 + 1)
    except (urllib.error.URLError, OSError, http.client.HTTPException):
        return f if os.path.isfile(f) else None
    if len(data) > 2 * 2 ** 20 or not data.startswith(b"\x89PNG"):
        return None
    os.makedirs(os.path.dirname(f), exist_ok=True)
    tmp = f + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, f)
    return f


def ra_game(u, q):
    """GET /api/ra/game: one game's achievements for the game page (gid = a library game, key = a save) or by
    RetroAchievements id (ra = the Achievements page, compare), with the signed-in person's unlocks, the match and
    friends playing it."""
    one = lambda k: (q.get(k) or [""])[0]
    R, uid = ra(), u["id"]
    gid, key, rid = one("gid"), one("key"), one("ra")
    m, system = None, None
    if gid:
        grp = R.group(gid)
        if not grp:
            raise ValueError("That game isn't in the library.")
        system = grp["system"]
        m = R.match_group(gid, grp["items"], system, grp["name"], grp["hack"])
    elif key:
        if strict_key_owner(key) != uid:
            raise Refused("That isn't one of your games.")
        s = next((x for x in RAHost().saves(uid) if x["key"] == key), None)
        if not s:
            raise ValueError("That save isn't here.")
        system = retroach.SAVE_SYSTEM.get(s["platform"], s["platform"])
        m = R.match_save(key, s["platform"], s["name"], s.get("romGid"))
        if s.get("romGid"):
            gid = s["romGid"]
    elif rid:   # by RetroAchievements id: yours, or a friend's who shares (their Achievements page)
        if not rid.isdigit() or int(rid) <= 0:
            raise ValueError("That isn't a RetroAchievements game.")
        who = one("person") or uid
        if who != uid and not R.shares(who):
            raise Refused("They don't share their achievements.")
        return dict(R.game_view(int(rid), who), playing=R.playing(uid, int(rid)) if who == uid else [])
    else:
        raise ValueError("Which game?")
    if m is None:
        return {"covered": False}
    m = R.explain(m, system)
    if gid:
        m["target"] = gid
    else:
        m["target"] = "save:" + key
    m["canFix"] = ra_can_fix(u, gid, key)
    if not m.get("raId"):
        return dict({"covered": True, "match": m, "game": None, "achievements": [], "linked": bool(R.account(uid)), "pending": False,
                     "noKey": not R.any_key()})
    out = R.game_view(m["raId"], uid, m)
    out["playing"] = R.playing(uid, m["raId"])
    return out


def ra_can_fix(u, gid, key):
    """Fix the match: the game's owner (whoever added it to the library, or whose save it is) and the admin."""
    if is_admin(u):
        return True
    if key:
        return strict_key_owner(key) == u["id"]
    added = load_json(POOL_ADDED_FILE, {})
    return any(added.get(it["id"]) == u["id"] for it in LIB.get("items") or [] if it.get("gid") == gid)


def ra_set_match(u, body):
    """POST /api/ra/map {target: gid | "save:<key>", ra: id | "none" | null}."""
    target = str(body.get("target") or "")
    key = target[5:] if target.startswith("save:") else None
    gid = None if key else target
    if not target or not ra_can_fix(u, gid, key):
        raise Refused("Only the game's owner or the admin can change its match.")
    rid = body.get("ra")
    if rid not in (None, "none"):
        rid = int(rid)
        if rid <= 0:
            raise ValueError("That isn't a RetroAchievements game.")
    m = ra().set_match(target, rid, u["id"])
    words = "back to automatic" if rid is None else "no achievements" if rid == "none" else f"RetroAchievements game {rid}"
    keys = [key] if key else [s["key"] for p in people() for s in RAHost().saves(p["id"]) if s.get("romGid") == gid]
    for k in keys or ["lib:" + target]:
        add_event(k, "ra-match", f"Achievements match set to {words}")
    return {"ok": True, "match": m}


def ra_person(u, who):
    """A friend's achievements page (only if they share), or your own."""
    try:
        out = ra().games(who or u["id"], viewer=u["id"])
    except PermissionError as e:
        raise Refused(str(e))
    return out


def ra_compare(u, other, game):
    if not other or other == u["id"] or not ACCOUNTS.get(other):
        raise ValueError("Compare with whom?")
    try:
        return ra().compare_game(u["id"], other, int(game)) if game else ra().compare(u["id"], other)
    except PermissionError as e:
        raise Refused(str(e))


def ra_post(path, body, u):
    """POST /api/ra/*: linking (everyone, for themselves), Check now, the friends switch and fixing a match."""
    R, uid = ra(), u["id"]
    if path == "/api/ra/link":
        return dict(R.link(uid, body.get("user"), body.get("key")), ok=True)
    if path == "/api/ra/unlink":
        return dict(R.unlink(uid), ok=True)
    if path == "/api/ra/check":
        if not R.account(uid):
            raise ValueError("Link your RetroAchievements account first.")
        R.want("check", uid, 0)
        return {"ok": True}
    if path == "/api/ra/sharing":
        return dict(R.set_share(uid, body.get("on")), ok=True)
    if path == "/api/ra/hardcore":   # one hardcore choice for every emulator
        return dict(R.set_hardcore(uid, {"on": True, "off": False, "leave": None}.get(body.get("value"), "bad")), ok=True)
    if path == "/api/ra/hasher":   # install RAHasher (disc games' matching), from Problems
        if not is_admin(u):
            raise Refused("Only the admin can install it.")
        return ra_install_hasher()
    if path == "/api/ra/pc-signin":   # a PC's emulators: your PC over SSH now, any other PC by a one-time code
        return ra_pc_signin(u, str(body.get("device") or ""))
    if path == "/api/ra/connect":   # your emulator login: from your password once (never kept), or forgotten
        if body.get("clear"):
            return dict(R.connect_clear(uid), ok=True)
        out = R.connect_login(uid, body.get("password"), body.get("user"))
        ra_resign(u)   # a new login (a password change): the PCs the hub signs in get it at once
        return dict(out, ok=True)
    if path == "/api/ra/feed":   # each person's own choice: the friends' achievement feed on their Friends tab, or not
        return dict(R.set_pref(uid, "feed", bool(body.get("on"))), ok=True)
    if path == "/api/ra/map":
        return ra_set_match(u, body)
    raise ValueError("Unknown RetroAchievements action")


RA_SIGNIN_BAT = os.path.join(HERE, "..", "toolbox", "Sign in all my emulators.bat")
RA_CHECK_BAT = os.path.join(HERE, "..", "toolbox", "RetroAchievements sign-in check.bat")
RA_CHECK_HOURS = 6   # PCs the hub reaches over SSH: which emulators are signed in, looked at this often
RA_HASHER_URL = "https://github.com/RetroAchievements/RALibretro/releases/download/1.8.5/RAHasher-x64-Windows-1.8.5.zip"
RA_HASHER_STATE = {"busy": False}


def toolbox_file(path):
    """A Toolbox script: beside the dashboard's folder, or in the repo copy."""
    return path if os.path.isfile(path) else os.path.join(HERE, "..", "repo", "toolbox", os.path.basename(path))


def ra_check_pcs(force=False):
    """Every PC the hub reaches over SSH that someone signed in: which emulators are still signed in (every
    RA_CHECK_HOURS), so its card stays right without pressing anything. In the background; quiet when it's off."""
    R = ra()
    for did, st in list((R.store.get("emustatus.json", {}) or {}).items()):
        if (st.get("working") and time.time() - st.get("at", 0) < 1800) or (not force and time.time() - (st.get("checked") or st.get("at") or 0) < RA_CHECK_HOURS * 3600):
            continue
        link = ra_ssh_link(did)
        if not link:
            continue

        def run(did=did, link=link, by=st.get("by")):
            try:
                rows = link.ra_check(toolbox_file(RA_CHECK_BAT))
            except Exception as e:   # asleep or off: tried again next time
                problems.log.info("RetroAchievements check on %s skipped: %s", did, e)
                return
            R.set_emu_status(did, by, rows)
            with R.store.lock:
                allst = dict(R.store.get("emustatus.json", {}))
                if did in allst:
                    allst[did] = dict(allst[did], checked=int(time.time()))
                    R.store.put("emustatus.json", allst)
        threading.Thread(target=run, daemon=True).start()


def ra_hasher_check():
    """No RAHasher but disc games RetroAchievements covers are in the library: a Problem with a button to install it."""
    R = ra()
    if os.path.isfile(RAHost().hasher):
        return problems.clear("ra:hasher")
    discs = sum(1 for it in RAHost().lib_items() if it["system"] in retroach.DISC and R.covered(it["system"]))
    if not discs or not R.any_key():
        return problems.clear("ra:hasher")
    problems.report("ra:hasher", f"{discs} disc games can't be matched to RetroAchievements yet", area="retroachievements",
                    hint="PS1, PS2, PSP and GameCube games are matched by RetroAchievements' own disc reader (RAHasher). "
                         "Install it: about 2 MB from RetroAchievements' GitHub page. Until then they're matched by name.",
                    action={"label": "Install the disc game matcher", "post": "/api/ra/hasher", "admin": True})


def ra_install_hasher(url=None):
    """Fetch RAHasher.exe (RetroAchievements' official release) into tools/ra, in the background. Disc games are
    hashed by the worker as soon as it's there."""
    if RA_HASHER_STATE["busy"]:
        return {"ok": True, "busy": True}
    RA_HASHER_STATE["busy"] = True
    url = url or os.environ.get("RC_RA_HASHER_URL") or RA_HASHER_URL

    def run():
        import io
        import zipfile
        dest = RAHost().hasher
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": retroach.UA}), timeout=60) as r:
                data = r.read(20 * 1024 * 1024 + 1)
            if len(data) > 20 * 1024 * 1024:
                raise ValueError("the download was far bigger than RAHasher is")
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                name = next((n for n in z.namelist() if n.replace("\\", "/").rsplit("/", 1)[-1].lower() == "rahasher.exe"), None)
                if not name:
                    raise ValueError("RAHasher.exe wasn't in the download")
                exe = z.read(name)
            if exe[:2] != b"MZ":
                raise ValueError("the RAHasher.exe in the download isn't a Windows program")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest + ".part", "wb") as f:
                f.write(exe)
            os.replace(dest + ".part", dest)
            problems.clear("ra:hasher", "RAHasher installed")
            problems.log.info("RAHasher installed: disc games are matched to RetroAchievements from now on")
            ra().wake.set()
        except Exception as e:
            problems.report("ra:hasher", "Couldn't install the disc game matcher", detail=str(e), area="retroachievements",
                            hint="Try again in a while (GitHub may have been busy).",
                            action={"label": "Try again", "post": "/api/ra/hasher", "admin": True})
        finally:
            RA_HASHER_STATE["busy"] = False
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


def ra_ssh_link(did):
    """The hub's SSH link to this Syncthing device (your PC), if it has one."""
    for lid, dc in (lib_cfg().get("devices") or {}).items():
        if dc.get("via") == "ssh" and dc.get("syncthing") and str(did).upper().startswith(dc["syncthing"].upper()):
            return link_for(lid)
    return None


def ra_resign(u):
    """After a new emulator login (a password change): every PC the hub reaches over SSH that was signed in before for
    this person is signed in again now. (The app does its own the next time it opens.)"""
    done = []
    for did, st in (ra().store.get("emustatus.json", {}) or {}).items():
        if st.get("by") == u["id"] and ra_ssh_link(did):
            try:
                ra_pc_signin(u, did)
                done.append(did)
            except ValueError:
                pass
    return done


def ra_pc_signin(u, did):
    """POST /api/ra/pc-signin {device}: a PC the hub reaches over SSH is signed in now (in the background; its card
    shows the result); any other PC gets a one-time code for the Toolbox script, so nobody types a password there."""
    R, uid = ra(), u["id"]
    login = R.connect_get(uid)
    if not login.get("token"):
        raise ValueError("Sign in once first: Your account, RetroAchievements, Your emulators' login.")
    link = ra_ssh_link(did)
    if not link:
        return dict(R.make_code(uid, did), ok=True, how="code")
    script = toolbox_file(RA_SIGNIN_BAT)

    def run():
        with R.store.lock:
            st = dict(R.store.get("emustatus.json", {}))
            st[did] = dict(st.get(did) or {"rows": []}, working=True, by=uid, at=int(time.time()))
            R.store.put("emustatus.json", st)
        try:
            rows = link.ra_signin(script, {"id": secrets.token_hex(6), "user": login["user"], "token": login["token"], "hardcore": login.get("hardcore")})
            R.set_emu_status(did, uid, rows)
        except Exception as e:   # unreachable, a script error: said on the card, never with the login in it
            problems.log.info("RetroAchievements sign-in on %s failed: %s", did, retroach.redact(str(e), login["token"]))
            R.set_emu_status(did, uid, [{"name": "This PC", "state": "failed", "user": None}])
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "how": "ssh"}


def ra_device_games(u):
    """The app's This device list: a trophy count per library game (gid)."""
    t = ra().tiles(u["id"])
    return {"linked": t["linked"], "games": {gid: {"got": v.get("got", 0), "total": v["total"], "mastered": v.get("mastered", False)}
                                              for gid, v in t["groups"].items() if v.get("covered") and v.get("total")}}


def account_action(path, body, u, token):
    """Signing out, passwords, pictures, colour (everyone, for themselves) and the Users page (the admin)."""
    uid = u["id"]
    if path == "/api/auth/signout":
        ACCOUNTS.sign_out(token)
        return {"ok": True}
    if path == "/api/auth/password":   # their own: the current one, except at the first sign-in
        cur = None if u.get("mustChange") else str(body.get("current") or "")
        ACCOUNTS.set_password(uid, str(body.get("new") or ""), current=cur, by=uid, keep_session=token)
        return {"ok": True, "me": me(ACCOUNTS.get(uid))}
    if path == "/api/account/edit":
        return {"ok": True, "me": me(ACCOUNTS.edit(uid, colour=body.get("colour"), by=uid))}
    who = str(body.get("id") or uid)
    if path in ("/api/account/picture", "/api/account/picture-clear"):
        if who != uid and not is_admin(u):
            raise Refused("You can only change your own picture.")
        if path.endswith("clear"):
            ACCOUNTS.clear_picture(who, by=uid)
        else:
            try:
                raw = base64.b64decode(str(body.get("data") or ""), validate=True)
            except ValueError:
                raise ValueError("That file isn't a picture we can read.")
            ACCOUNTS.set_picture(who, raw, body.get("crop"), by=uid)
        return {"ok": True, "me": me(ACCOUNTS.get(uid))}
    if not is_admin(u):
        raise Refused("Only the admin can do that.")
    if path == "/api/users/add":
        nu = ACCOUNTS.create(body.get("name"), body.get("email"), str(body.get("password") or ""), colour=body.get("colour"), by=uid)
        try:
            setup_person(nu["id"])
        except Exception as e:   # the account works; their folders are retried from the Users page
            print(f"setting up {nu['id']}: {type(e).__name__}: {e}")
        return {"ok": True, "id": nu["id"]}
    if path == "/api/users/edit":
        ACCOUNTS.edit(who, name=body.get("name"), email=body.get("email"), colour=body.get("colour"), by=uid)
        return {"ok": True}
    if path == "/api/users/reset":
        ACCOUNTS.set_password(who, str(body.get("password") or ""), temporary=True, by=uid)
        return {"ok": True}
    if path == "/api/users/lock":
        ACCOUNTS.set_locked(who, bool(body.get("locked")), by=uid)
        return {"ok": True}
    if path == "/api/users/setup":
        return setup_person(who)
    if path == "/api/users/remoteplay":
        ACCOUNTS.set_remote_play(who, bool(body.get("on")), by=uid)
        return {"ok": True}
        return {"ok": True}
    raise KeyError(path)


NO_BODY = open(os.devnull, "wb")   # where a HEAD answer's body goes (see do_HEAD)
SESSION_COOKIE = "rc_session"
OPEN_POSTS = {"/api/auth/signin"}
ASK_POSTS = {"/api/login/ask", "/api/login/ask/cancel"}   # a new device asking to be signed in from another one (no session yet)
WHILE_CHANGING = {"/api/auth/password", "/api/auth/signout"}   # all a person can do before choosing their own password
ACCOUNT_POSTS = {"/api/auth/signout", "/api/auth/password", "/api/account/edit", "/api/account/picture",
                 "/api/account/picture-clear", "/api/users/add", "/api/users/edit", "/api/users/reset", "/api/users/lock",
                 "/api/users/setup", "/api/users/remoteplay"}
ASK_ANSWERS = {"/api/login/asks/approve", "/api/login/asks/deny"}   # the signed-in person answering a request to sign in as them
BRIDGE_POSTS = {"/api/heartbeat", "/api/event"}
CTYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
          ".png": "image/png", ".webp": "image/webp", ".webmanifest": "application/manifest+json", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".ico": "image/x-icon",
          ".woff2": "font/woff2"}


class Handler(BaseHTTPRequestHandler):
    server_version = "RetroCloud/1"
    timeout = 60   # a connection that stops sending is dropped
    # Connections are kept for the next request (pages, pictures, data): a page full of box art asked for dozens at
    # once, each on a connection of its own, and past the few the hub took at a time Safari showed a broken picture.
    # Anything sent TO the hub (an upload, a save) still closes its connection after the answer (see end_headers).
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def handle_one_request(self):
        self.answered = False
        real = self.wfile
        try:
            super().handle_one_request()
        except ConnectionError:   # a browser let go of a connection kept for its next request: nothing went wrong
            self.close_connection = True
        finally:
            self.wfile = real

    def handle_expect_100(self):
        """ "Expect: 100-continue" (PowerShell asks before a big POST): the plain go-ahead, none of the answer's headers."""
        self.send_response_only(100)
        BaseHTTPRequestHandler.end_headers(self)
        return True

    def send_response(self, code, message=None):
        """One answer per request. A second (an error after part of the first went: a NAS read failing half way
        through a game) goes nowhere, and the connection is closed: the browser can't tell where one ended."""
        if self.answered:
            self.close_connection = True
            self.wfile = NO_BODY
        self.answered = True
        super().send_response(code, message)

    @property
    def public(self):
        return getattr(self.server, "public", False)

    def guard(self):
        if self.public:   # Tailscale Funnel hands requests over on this PC; nothing else should be talking to this port
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
            want = public_host()
            if not is_loopback(self.client_address[0]) or not (host == want if want else host.endswith(".ts.net")):
                self.send_error(403)
                return False
            return True
        if not is_local_client(self.client_address[0]) or not is_local_host(self.headers.get("Host")):
            self.send_error(403, "Retro Cloud is only available on the local network")
            return False
        return True

    def client_ip(self):
        if self.public:   # Tailscale adds the visitor's real address last; anything before it the visitor could have typed
            return (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip() or "unknown"
        return self.client_address[0]

    def do_HEAD(self):
        """A GET's answer without its body. EmulatorJS (remote play) asks this before using the copy of a game it kept:
        without an answer it stopped there, and a game never started a second time."""
        real, self.head_only = self.wfile, True
        try:
            self.do_GET()
        finally:
            self.wfile, self.head_only = real, False

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        # Nothing here may be shown inside another site (the player and the controller test open inside the dashboard).
        # (and the game player, shown over the dashboard by a game's Play button)
        self.send_header("X-Frame-Options", "SAMEORIGIN" if self.path.startswith(("/play.html", "/pad.html")) else "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        if self.path.split("?")[0] == "/play.html":
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        if self.public:
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        if self.command not in ("GET", "HEAD"):   # (a body not read to its end would be taken for the next request)
            self.send_header("Connection", "close")
        super().end_headers()
        if getattr(self, "head_only", False):   # a HEAD: the headers went, the body goes nowhere
            self.wfile = NO_BODY

    def send_body(self, b, ctype, cache, code=200, cookie=None, tag=True, etag=None):
        """Send an answer, as small as it can go: a page or data the browser already has is answered "not changed"
        (its ETag), and text is compressed when the browser accepts it. Downloads don't come through here. etag: one
        worked out by the caller (send_json's tag_of), else the body's own."""
        if tag and code == 200:
            etag = etag or '"' + hashlib.sha1(b).hexdigest()[:20] + '"'
            if self.not_changed(etag, cache):
                return
        else:
            etag = None
        zipped = len(b) > 1024 and accepts_gzip(self.headers.get("Accept-Encoding")) and ctype.startswith(("text/", "application/json", "image/svg"))
        if zipped:
            b = gzip.compress(b, 6)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Vary", "Accept-Encoding, Cookie")
        if etag:
            self.send_header("ETag", etag)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(b)))
        self.answer(b)

    def answer(self, b):
        """The headers, then the body: a connection the browser has dropped is ClientGone (only writing to it counts,
        so the hub's own connections, to Syncthing or the hub, still show up as problems)."""
        try:
            self.end_headers()
            if b is not None:
                self.wfile.write(b)
        except ConnectionError as e:
            raise ClientGone(f"{type(e).__name__}: {e}") from e

    def not_changed(self, etag, cache):
        """The browser already has this version (If-None-Match): answered 304, no body. -> whether it was."""
        if etag not in [x.strip() for x in (self.headers.get("If-None-Match") or "").split(",")]:
            return False
        self.send_response(304)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache)
        self.send_header("Vary", "Accept-Encoding, Cookie")
        self.answer(None)
        return True

    def drain(self, n, most=64 * 1024):
        """Read (and drop) a request's body before refusing it. Answered with it unread, Windows resets the connection
        when it closes and the browser can lose the answer ("signin" became a dropped connection). Nothing big is read
        for someone not signed in: past `most`, the connection is closed after the answer instead."""
        if not n:
            return
        if n > most:
            self.close_connection = True
            return
        try:
            self.rfile.read(n)
        except OSError:
            self.close_connection = True

    def send_json(self, obj, code=200, cookie=None, tag_of=None):
        """tag_of: what the answer's version is worked out from, when part of it changes all the time without
        mattering (the library's presence times: /api/state brings those). The browser's copy is then "not changed"
        until something that matters is, and a big answer isn't even made then."""
        # "private, no-cache": the browser may keep it, but always asks first (and gets "not changed" if it is)
        etag = None
        if tag_of is not None and code == 200 and cookie is None:
            etag = '"' + hashlib.sha1(json.dumps(tag_of).encode()).hexdigest()[:20] + '"'
            if self.not_changed(etag, "private, no-cache"):
                return
        self.send_body(json.dumps(obj).encode(), "application/json", "private, no-cache", code=code, cookie=cookie, tag=cookie is None, etag=etag)

    def send_file(self, f, cache="no-cache", replace=None):
        with open(f, "rb") as fh:
            b = fh.read()
        for k, v in (replace or {}).items():
            b = b.replace(k.encode(), v.encode())
        self.send_body(b, CTYPES.get(os.path.splitext(f)[1].lower(), "application/octet-stream"), cache)

    def send_download(self, f, name):
        """A file to save, sent a piece at a time (the Switch firmware is 350 MB)."""
        size = os.path.getsize(f)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(f, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, 1 << 20)

    def send_play_rom(self, item):
        """A game for the browser player: the file as it is, or a disc's .cue and its tracks in one .zip (stored, not
        packed, made as it's sent: nothing is written to disk)."""
        it = next((x for x in library_items() if x["id"] == item), None)
        sysc, ps = play_system(it["system"]) if it else (None, None)
        if not it or not ps:
            raise ValueError("That game isn't in the library any more")
        parts = play_rom_parts(sysc, it)
        if not play_rom_name(it).lower().endswith(".zip"):
            return self.send_rom(parts[0][1], it["file"])
        return self.send_zip(parts, play_rom_name(it))

    def send_zip(self, parts, name):
        """[(name, path or the bytes, size)] as one uncompressed .zip, written as it's read (CRCs follow each file).
        "Range: bytes=<n>-" carries on a download that was cut off: the same .zip, from byte n (the ETag names this
        version of the files: a resume that sends it back in If-Range only carries on if they're still the same, else
        the whole .zip comes again). A file wholly before n isn't sent, and isn't read either once its CRC is known."""
        entries, total, tag = [], 0, hashlib.sha1()
        for n, p, size in parts:
            nb = n.encode("utf-8")
            if isinstance(p, bytes):
                key = None
                tag.update(nb + hashlib.sha1(p).digest())
            else:
                st = os.stat(p)
                key = (os.path.normcase(os.path.abspath(p)), st.st_size, st.st_mtime_ns)
                tag.update(nb + repr(key[1:]).encode())
            entries.append((nb, p, size, key))
            total += 30 + len(nb) + size + 16 + 46 + len(nb)
        total += 22
        if total > 0xFFFFFFFF or len(entries) > 0xFFFF:
            raise ValueError("That game is too big to send as one file")
        etag = f'"zip-{tag.hexdigest()[:20]}"'
        m = re.match(r"bytes=(\d+)-$", (self.headers.get("Range") or "").strip())
        start = int(m.group(1)) if m else 0
        if start >= total or ((self.headers.get("If-Range") or "").strip() not in ("", etag)):
            start = 0   # (nothing sensible asked, or the files changed since the part on the phone came down: all of it)
        out = self.wfile
        left = [start]   # bytes still to skip: the .zip is made the same way, and sent from there

        def send(b):
            if left[0] >= len(b):
                left[0] -= len(b)
                return
            if left[0]:
                b, left[0] = b[left[0]:], 0
            out.write(b)
        try:
            self.send_response(206 if start else 200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)
            if start:
                self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
            self.send_header("Content-Length", str(total - start))
            self.end_headers()
            central, off = [], 0
            for nb, p, size, key in entries:
                send(struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0x0808, 0, 0, 0x21, 0, 0, 0, len(nb), 0) + nb)
                known = ZIP_CRCS.get(key) if key else None
                if known is not None and left[0] >= size:   # wholly before where it carries on: skipped, not read
                    left[0] -= size
                    crc = known
                else:
                    crc = 0
                    with (io.BytesIO(p) if isinstance(p, bytes) else open(p, "rb")) as fh:
                        while True:
                            chunk = fh.read(1 << 20)
                            if not chunk:
                                break
                            crc = zlib.crc32(chunk, crc)
                            send(chunk)
                    if key:
                        ZIP_CRCS[key] = crc
                send(struct.pack("<IIII", 0x08074B50, crc, size, size))
                central.append(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0x0808, 0, 0, 0x21, crc, size, size,
                                           len(nb), 0, 0, 0, 0, 0, off) + nb)
                off += 30 + len(nb) + size + 16
            cd = b"".join(central)
            send(cd + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries), len(cd), off, 0))
        except ConnectionError as e:
            raise ClientGone(f"{type(e).__name__}: {e}") from e

    def send_rom(self, f, name):
        """A game file for the app to download, a piece at a time; "Range: bytes=<n>-" carries on a download that
        was cut off from where it stopped, and "bytes=<a>-<b>" sends just that piece (the app checks the start and end
        of a finished download against the hub's). The ETag names this version of the file: a resume that sends it
        back in If-Range only carries on if the file is still the same, else the whole file comes again."""
        st = os.stat(f)
        size, etag = st.st_size, f'"{st.st_size:x}-{st.st_mtime_ns:x}"'
        m = re.match(r"bytes=(\d+)-(\d*)$", (self.headers.get("Range") or "").strip())
        start, end = (int(m.group(1)), min(int(m.group(2) or size - 1), size - 1)) if m else (0, size - 1)
        if start > end:   # nothing sensible asked: the whole file
            start, end = 0, size - 1
        if_range = (self.headers.get("If-Range") or "").strip()
        if if_range and if_range != etag:   # the hub file changed since the part on the device came down: all of it again
            start, end = 0, size - 1
        partial = start > 0 or end < size - 1
        try:
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:   # the file got shorter while it was sent: the answer can't be finished
                        self.close_connection = True
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except ConnectionError as e:
            raise ClientGone(f"{type(e).__name__}: {e}") from e

    def ra_get(self, path, q, u):
        """GET /api/ra/*: answers from what's stored (see retroach.py); the worker fetches anything missing."""
        one = lambda k: (q.get(k) or [""])[0]
        R = ra()
        if path == "/api/ra/me":
            return R.me(u["id"])
        if path == "/api/ra/games":
            return ra_person(u, one("person"))
        if path == "/api/ra/game":
            return ra_game(u, q)
        if path == "/api/ra/tiles":
            return R.tiles(u["id"])
        if path == "/api/ra/copies":
            return {"copies": R.copies(one("gid"))}
        if path == "/api/ra/search":
            return R.search(one("system"), one("q"), one("gid") or None)
        if path == "/api/ra/compare":
            return ra_compare(u, one("with"), one("game"))
        if path == "/api/ra/feed":
            R.refresh_friends(u["id"])
            return R.feed(u["id"])
        if path == "/api/ra/year":   # the year in review: only 30 December to 5 January, for everyone
            year = retroach.review_year()
            if not year:
                return {"open": False}
            return dict(R.year_review(u["id"], year), open=True)
        if path == "/api/ra/leaderboards":
            return R.leaderboards(u["id"], int(one("ra")) if one("ra").isdigit() else 0)
        if path == "/api/ra/versions":
            return R.versions(one("gid"))
        if path == "/api/ra/emustatus":
            return R.emu_status(u["id"], admin=is_admin(u))
        if path == "/api/ra/review":
            if not is_admin(u):
                raise Refused("Only the admin can check every game's match.")
            return R.review()
        raise ValueError("Unknown RetroAchievements request")

    def device_api(self, path, q):
        """GET /api/device/library and /api/device/file?item=&name= (and the rest below), for the app's screens: signed in
        with its app key ("Authorization: Bearer <key>", see device_key), which opens nothing else."""
        auth = self.headers.get("Authorization") or ""
        u = ACCOUNTS.session(auth[7:].strip(), app=True) if auth[:7].lower() == "bearer " else None
        if not u:
            return self.send_json({"error": "signin"}, 401)
        REQ.user, REQ.space = u, u["id"]
        one = lambda k: (q.get(k) or [""])[0]
        try:
            ra().touch(u["id"])
            if path == "/api/device/ra/me":   # the app shows one number: hardcore and softcore together, as the page does
                m = ra().me(u["id"])
                return self.send_json(dict(m, points=(m.get("points") or 0) + (m.get("softcore") or 0), hardcorePoints=m.get("points")) if m.get("linked") else m)
            if path == "/api/device/ra/games":
                return self.send_json(ra_device_games(u))
            if path == "/api/device/ra/game":
                return self.send_json(ra_game(u, {"gid": [one("gid")]}))
            if path == "/api/device/ra/connect":   # the app's Sign in my emulators: this person's own login, for their own emulators
                return self.send_json(ra().connect_get(u["id"]))
            if path == "/api/device/ra/unlocks":   # the app's achievement alerts
                return self.send_json(ra().unlocks(u["id"], int(one("since") or 0) if one("since").isdigit() else 0))
            if path == "/api/device/library":
                return self.send_json(device_library())
            if path == "/api/device/setup":
                return self.send_json(device_setup_get(u, one("device")))
            if path == "/api/device/prepare":
                return self.send_json(device_prepare(one("item"), u))
            if path == "/api/device/art":
                art = device_art(one("item"))
                if art and not art_ok(art):
                    art = None
                if one("size") == "thumb":
                    it = next((x for x in library_items() if x["id"] == one("item")), None)
                    small = COVERS.path(covers.cover_name(it["key"]) + "-s.webp") if it and it.get("key") and COVERS.has(it["key"]) else None
                    art = small or (art_thumb(art) if art else None)
                if not art:
                    return self.send_json({"error": "no art"}, 404)
                return self.send_file(art, cache="private, max-age=604800")
            if path == "/api/device/file":
                f = device_rom_file(one("item"), one("name"))
                problems.log.info("This device: %s downloading %s", u["id"], one("item"))
                return self.send_rom(f, one("name"))
            if path == "/api/device/toolbox-list":
                return self.send_json(device_toolbox(one("item")))
            if path == "/api/device/updates3ds":
                return self.send_json(device_updates3ds(u["id"]))
            if path == "/api/device/conflicts":
                return self.send_json(device_conflicts(u))
            if path == "/api/device/update3ds":   # streamed like a game, so a cut-off update carries on
                f = device_update3ds_file(u["id"], one("tid"), one("file"))
                problems.log.info("This device: %s getting 3DS update %s %s", u["id"], one("tid"), one("file"))
                return self.send_rom(f, one("file"))
            if path == "/api/device/toolbox":   # streamed like a game, so a cut-off firmware download carries on
                f, name = device_toolbox(one("item"), one("file"))
                problems.log.info("Set up my emulators: %s downloading %s %s", u["id"], one("item"), name)
                return self.send_rom(f, name)
            return self.send_json({"error": "not found"}, 404)
        except Refused as e:
            return self.send_json({"error": str(e)}, 403)
        except (ValueError, KeyError) as e:
            return self.send_json({"error": str(e).strip("'")}, 400)
        except CLIENT_GONE as e:   # the app stopped the download (it carries on from there next time)
            problems.log.info("%s by %s: the app left before the answer (%s)", path, u["id"], e)
        except Exception as e:
            return self.send_json({"error": api_failed(path, u, e)}, 500)

    def device_post(self, path, n):
        """POST /api/device/register and /api/device/report, for the app's own screens: its key, never a cookie."""
        auth = self.headers.get("Authorization") or ""
        u = ACCOUNTS.session(auth[7:].strip(), app=True) if auth[:7].lower() == "bearer " else None
        if not u:
            return self.send_json({"error": "signin"}, 401)
        body = self.read_body(n, 256 * 1024)
        if body is None:
            return self.send_json({"error": "bad JSON, or too big"}, 400)
        REQ.user, REQ.space = u, u["id"]
        try:
            if path == "/api/device/register":
                return self.send_json(device_register(u, body))
            if path == "/api/device/report":
                return self.send_json(device_report(u, body))
            if path == "/api/device/open":
                return self.send_json(device_open(u, body))
            if path == "/api/device/ra/status":   # which emulators the app signed in, for this device's card
                if device_owner(body.get("device")) != u["id"]:
                    raise Refused("That isn't one of your devices.")
                return self.send_json(ra().set_emu_status(body.get("device"), u["id"], body.get("emulators")))
            if path == "/api/device/ra/connect":   # a login the app got (signed in there, or read from an emulator)
                was = ra().connect_get(u["id"]).get("token")
                out = ra().connect_set(u["id"], body.get("user"), body.get("token"))
                if ra().connect_get(u["id"]).get("token") != was:   # a different login: the PCs the hub signs in get it too
                    ra_resign(u)
                return self.send_json(dict(out, ok=True))
            return self.send_json({"error": "not found"}, 404)
        except Refused as e:
            return self.send_json({"error": str(e)}, 403)
        except (ValueError, KeyError) as e:
            return self.send_json({"error": str(e).strip("'")}, 400)
        except Exception as e:
            return self.send_json({"error": api_failed(path, u, e)}, 500)

    def ask_poll(self, ask_id):
        """GET /api/login/ask?id=: how a sign-in request is doing. Once it's approved, this answer signs the new device
        in, exactly like a password would (the same cookie), once only. Like a POST, it needs the page's own header, so
        another site can't open it to sign someone's browser in to an account that isn't theirs."""
        if self.headers.get("X-RetroCloud") != "1":
            return self.send_error(403, "missing X-RetroCloud header")
        state, tok, u, remember = ACCOUNTS.ask_state(ask_id, self.client_ip(), self.headers.get("User-Agent") or "")
        if tok:
            return self.send_json({"state": state, "me": me(u)}, cookie=self.cookie(tok, remember=remember))
        return self.send_json({"state": state})

    def redirect(self, to):
        self.send_response(303)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def token(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie") or "")
        except Exception:
            return None
        m = c.get(SESSION_COOKIE)
        return m.value if m else None

    def cookie(self, token, remember=False):
        """The session cookie. Remembered: kept for 30 days. Otherwise it ends when the browser closes (and the session
        itself after 12 hours unused). An empty token clears it."""
        parts = [f"{SESSION_COOKIE}={token or ''}", "Path=/", "HttpOnly", "SameSite=Strict"]
        if not token:
            parts.append("Max-Age=0")
        elif remember:
            parts.append(f"Max-Age={accounts.REMEMBER_DAYS * 86400}")
        if self.public:
            parts.append("Secure")
        return "; ".join(parts)

    def moved_page(self):
        url = public_cfg().get("url") or ""
        safe = url.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")
        return self.send_file(os.path.join(STATIC, "moved.html"), replace={"{{URL}}": safe})

    def do_GET(self):
        if not self.guard():
            return
        REQ.user = REQ.space = REQ.laps = None
        u_parts = urllib.parse.urlparse(self.path)
        path, q = u_parts.path, urllib.parse.parse_qs(u_parts.query)
        if not self.public and lan_moved():
            return self.send_json({"error": "moved", "url": public_cfg().get("url")}, 403) if path.startswith("/api/") else self.moved_page()
        if path == "/login":
            return self.send_file(os.path.join(STATIC, "login.html"))
        if path.startswith("/fonts/") and re.fullmatch(r"/fonts/[a-z0-9-]+\.woff2", path):   # the page's own fonts: the sign-in page uses them too
            f = os.path.join(STATIC, "fonts", path[len("/fonts/"):])
            return self.send_file(f, cache="public, max-age=31536000, immutable") if os.path.isfile(f) else self.send_error(404)
        m = re.fullmatch(r"/login-art/(\d{1,2})\.webp", path)
        if m:   # the sign-in page's background: tiny blurred box art of library games (see login_art)
            tiles = login_art()
            i = int(m.group(1))
            return self.send_file(tiles[i], cache="public, max-age=86400") if i < len(tiles) else self.send_error(404)
        if path == "/login-art":
            return self.send_json({"n": len(login_art())})
        if path in PUBLIC_APP_FILES:   # what a browser and Android read to install the dashboard as an app, before anyone signs in
            if path == "/.well-known/assetlinks.json":
                return self.send_json(assetlinks())
            return self.send_file(os.path.join(STATIC, path.lstrip("/")), cache="public, max-age=86400")
        if path.startswith("/api/device/"):   # the app's "This device" screen, with its own key (never a cookie)
            return self.device_api(path, q)
        if path == "/api/ra/check-script":   # the sign-in check (reads only), for a PC that wants it at Windows sign-in
            f = toolbox_file(RA_CHECK_BAT)
            return self.send_file(f) if os.path.isfile(f) else self.send_error(404)
        if path == "/api/ra/code-login":   # the Toolbox script on a PC: a one-time code from the dashboard for the emulator login
            try:
                return self.send_json(ra().code_login((q.get("code") or [""])[0], self.client_ip()))
            except PermissionError as e:
                return self.send_json({"error": str(e)}, 429)
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        if path == "/api/login/ask":   # a new device waiting for its sign-in to be approved (login.html)
            return self.ask_poll((q.get("id") or [""])[0])
        u = ACCOUNTS.session(self.token())
        if path == "/api/auth/me":
            return self.send_json({"me": me(u) if u else None})
        if not u:
            return self.send_json({"error": "signin"}, 401) if path.startswith("/api/") else self.redirect(to_login(q))
        if u.get("mustChange") and not path.startswith("/avatar/"):   # their picture shows on the choose-a-password page
            return self.send_json({"error": "mustChange"}, 403) if path.startswith("/api/") else self.redirect(to_login(q))
        REQ.user, REQ.space = u, u["id"]
        try:
            return self.get_signed_in(path, q, u)
        except Refused as e:
            return self.send_json({"error": str(e)}, 403)
        except (ValueError, KeyError) as e:
            return self.send_json({"error": str(e).strip("'")}, 400)
        except CLIENT_GONE as e:   # the page was closed or reloaded before the answer arrived: nothing went wrong here
            problems.log.info("%s by %s: the browser left before the answer (%s)", path, (u or {}).get("id"), e)
        except Exception as e:   # an answer, never a dropped connection
            return self.send_json({"error": api_failed(path, u, e)}, 500)

    def get_signed_in(self, path, q, u):
        one = lambda k: (q.get(k) or [""])[0]
        ra().touch(u["id"])
        if path.startswith("/api/ra/web/"):   # a picture RetroArch shows in the player (see ra_web_media)
            f = ra_web_media(path[len("/api/ra/web/"):])
            return self.send_file(f, cache="private, max-age=86400") if f else self.send_error(404)
        if path.startswith("/api/ra/"):
            return self.send_json(self.ra_get(path, q, u))
        if path == "/api/login/asks":   # requests to sign in as this person on another device, waiting for their answer
            return self.send_json(asks_answer(u["id"], one("wait")))
        if path == "/api/problems":   # what's wrong now: everything for the admin, your own devices' for everyone else
            return self.send_json({"problems": problems.listing(u["id"], is_admin(u))})
        if path == "/api/log":   # the admin's: the end of the dashboard's log, to read or download
            if not is_admin(u):
                raise Refused("Only the admin can see the log.")
            lines = int(one("lines") or 400)
            p = problems.log_path()
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = "".join(f.readlines()[-max(10, min(lines, 20000)):])
            except (OSError, TypeError):
                text = "(no log yet)"
            body = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if "download" in q:
                self.send_header("Content-Disposition", f'attachment; filename="retro-cloud-dashboard-{datetime.now():%Y%m%d-%H%M}.log"')
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/open-next":
            return self.send_json(open_next(u))
        if path == "/api/play/start":   # remote play: the game, its core and the person's newest save
            return self.send_json(play_start(u, one("gid")))
        if path == "/api/play/copy":   # the copy the browser plays for the person (their pick, or the one Retro Cloud picks)
            it, picked = play_copy_for(u["id"], one("gid"))
            return self.send_json({"item": it["id"] if it else None, "picked": picked})
        if path.startswith("/api/play/rom/"):   # the game itself, for the player (EmulatorJS keeps it in the browser after)
            if not u.get("remotePlay"):
                raise Refused("Remote play is switched off for you.")
            item, _, name = path[len("/api/play/rom/"):].partition("/")
            return self.send_play_rom(urllib.parse.unquote(item))
        if path.startswith("/api/play/skin/"):   # a skin's artwork (the person's own skins and the shared ones only)
            sid, _, name = path[len("/api/play/skin/"):].partition("/")
            name = urllib.parse.unquote(name)
            d = skin_path(u["id"], sid)
            f = os.path.join(d, name) if d else ""
            if not d or not SKIN_ASSET_RE.fullmatch(name) or not os.path.isfile(f):
                return self.send_error(404)
            return self.send_file(f, cache="private, max-age=31536000, immutable")
        if path.startswith(f"/vendor/pdfjs/{PDFJS_VERSION}/"):   # pdf.js, for skins drawn as PDF
            f = pdfjs_file(path.rsplit("/", 1)[-1])
            return self.send_file(f, cache="public, max-age=31536000, immutable") if f else self.send_error(404)
        if RC_CORE_FILE.fullmatch(path):   # Retro Cloud's own build of a core (see RC_CORES_DIR)
            f = os.path.join(RC_CORES_DIR, *path[len("/ejs-rc/"):].split("/"))
            return self.send_file(f, cache="private, max-age=31536000, immutable") if os.path.isfile(f) else self.send_error(404)
        if RA_WEB_CORE_FILE.fullmatch(path):   # the cores with RetroArch's achievement code (see ra_web_cores)
            f = os.path.join(RA_CORES_DIR, *path[len("/ejs-ra/"):].split("/"))
            return self.send_file(f, cache="private, max-age=31536000, immutable") if os.path.isfile(f) else self.send_error(404)
        if path.startswith(f"/ejs/{EJS_VERSION}/data/"):   # EmulatorJS's own files, kept on the hub
            f = ejs_file(path[len(f"/ejs/{EJS_VERSION}/data/"):])
            return self.send_file(f, cache="private, max-age=31536000, immutable") if f else self.send_error(404)
        if path == "/api/state":
            snap = shown_snapshot()
            snap["bridges"] = bridge_status() if snap.get("generated") else []
            snap = filter_snapshot(snap, u)
            snap["games"] = [dict(g, cover=cover_for(g["key"]), romKey=cover_alias(g["key"])) for g in snap.get("games", [])]
            COVERS.want([g["romKey"] or g["key"] for g in snap["games"] if not g["cover"]])   # quick: only queues ones it hasn't got
            snap["app"] = page_version()
            snap["me"] = me(u)
            snap["browserPlaying"] = playing_now(u["id"])
            return self.send_json(snap)
        if path == "/api/users":
            if not is_admin(u):
                raise Refused("Only the admin can see this.")
            return self.send_json(users_page())
        if path == "/api/library":
            if "rescan" in q:
                ask_3ds_rescan()
            laps = REQ.laps = Laps()
            lib = filter_library(library_snapshot(force="rescan" in q), u)
            laps("filter")
            self.send_json(lib, tag_of=library_tag(lib))
            laps("send")
            return note_timing(f"/api/library {u['id']} {len(lib.get('items', []))} items", laps, always=True)
        if path == "/api/devices/setup":   # a device's setup check (its Retro Cloud folder, each console)
            if device_owner(one("id")) != u["id"]:
                raise Refused("That isn't one of your devices.")
            return self.send_json(setup_check(one("id")))
        if path == "/api/devices/setup-plan":   # a new PC's plan, for the page that sets it up
            if device_owner(one("id")) != u["id"]:
                raise Refused("That isn't one of your devices.")
            try:
                return self.send_json(setup_plan_pc(one("id")))
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        if path in ("/api/steam/setup", "/api/steam/helper"):
            # the setup is the same file for everyone (Toolbox); asked for with a device, that device must be theirs
            if (one("id") or path == "/api/steam/helper") and device_owner(one("id")) != u["id"] and not (path == "/api/steam/setup" and is_admin(u)):
                raise Refused("That isn't one of your devices.")
            if path == "/api/steam/helper":
                return self.send_json(steam_helper_state(one("id")))
            try:
                name, data = steam_setup(one("id"))
            except ValueError as e:
                return self.send_json({"error": str(e)}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/3ds/zip":
            if device_owner(one("id")) != u["id"]:
                raise Refused("That isn't one of your devices.")
            try:
                name, data = threeds_zip(one("id"))
            except ValueError as e:
                return self.send_json({"error": str(e)}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/friends":
            return self.send_json(friends_page(u))
        if path == "/api/toolbox":
            return self.send_json(toolbox_page(u))
        if path == "/api/toolbox/get":
            try:
                f, name = toolbox_download(q)
            except (ValueError, OSError) as e:
                return self.send_json({"error": str(e)}, 404)
            return self.send_download(f, name)
        if path == "/api/updates":
            return self.send_json(updates_page(u))
        if path in ("/api/reports", "/api/reports/text"):
            if not is_admin(u):
                raise Refused("Only the admin can see this.")
            if path == "/api/reports":
                return self.send_json({"reports": pc_reports()})
            try:
                text = pc_report_text(one("device"))
            except ValueError as e:
                return self.send_json({"error": str(e)}, 404)
            return self.send_body(text.encode("utf-8"), "text/plain; charset=utf-8", "no-store")
        if path == "/api/emulators":
            return self.send_json(emulators_page(u))
        if path == "/api/devices/pending":
            try:
                return self.send_json({"pending": pending_for(u), "hub": ST.get("/rest/system/status")["myID"]})
            except Exception as e:
                return self.send_json({"error": f"Syncthing isn't answering: {e}"}, 503)
        if path == "/api/transfers":
            return self.send_json({"transfers": recent_transfers([t for t in list_transfers() if device_owner(t.get("device")) == u["id"]])})
        if path == "/api/steam/emulators":
            if not is_admin(u):
                raise Refused("Only the admin can do that.")
            try:
                return self.send_json(steam_emulators({}))
            except (ValueError, IOError, OSError, subprocess.SubprocessError) as e:
                return self.send_json({"error": str(e)}, 400)
        if path == "/api/save/history":
            if game_owner(one("game")) != u["id"]:
                raise Refused("That isn't one of your games.")
            return self.send_json(save_history(q))
        if path == "/api/covers/search":
            return self.send_json(cover_search(one("q")))
        if path == "/api/save/versions":
            if game_owner(one("game")) != u["id"]:
                raise Refused("That isn't one of your games.")
            return self.send_json(save_versions(one("game")))
        if path == "/api/save/download":
            if one("guard"):
                inc = next((i for i in load_json(GUARD_FILE, {"incidents": []})["incidents"] if i["id"] == one("guard")), None)
                if inc and folder_owner(inc.get("folder")) != u["id"]:
                    raise Refused("That isn't one of your saves.")
            elif not one("backup") and folder_owner(one("folder")) != u["id"]:
                raise Refused("That isn't one of your saves.")
            try:
                name, data = save_download(q)
            except (ValueError, OSError) as e:
                return self.send_json({"error": str(e)}, 404)
            if data is None:
                return self.send_json({"error": "That save can't be read right now (or it's gone)"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.answer(data)   # (a browser that left mid-download is ClientGone, not a problem)
            return
        if path.startswith("/avatar/"):
            f = ACCOUNTS.picture_path(path[len("/avatar/"):])
            return self.send_file(f, cache="private, max-age=31536000, immutable") if f else self.send_error(404)
        if path in ("/", "/index.html"):
            path = "/index.html"
        if path.startswith("/cover/"):
            f = COVERS.path(urllib.parse.unquote(path[len("/cover/"):]))
            if not f:
                return self.send_error(404)
            return self.send_file(f, cache="private, max-age=31536000, immutable")
        if path.startswith("/art/"):
            base, rel = ART_DIR, path[len("/art/"):]
        else:
            base, rel = STATIC, path.lstrip("/")
        f = os.path.normpath(os.path.join(base, urllib.parse.unquote(rel)))
        if not f.startswith(os.path.normpath(base) + os.sep) or not os.path.isfile(f):
            return self.send_error(404)
        # art URLs carry ?v=<mtime>; the page is always checked for a newer copy after an update
        return self.send_file(f, cache="private, max-age=31536000, immutable" if base == ART_DIR else "no-cache")

    def do_POST(self):
        if not self.guard():
            return
        REQ.user = REQ.space = REQ.laps = None
        # Custom header: browsers can't send it cross-site without a CORS preflight we never answer.
        if self.headers.get("X-RetroCloud") != "1":
            return self.send_error(403, "missing X-RetroCloud header")
        path = urllib.parse.urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.send_error(400)
        if n < 0:
            return self.send_error(400)
        if path in BRIDGE_POSTS:   # the bridges, running on this PC: never from the network, never through Funnel
            if self.public or not is_loopback(self.client_address[0]):
                return self.send_error(403)
            return self.bridge_post(path, self.read_body(n, 2 ** 20))
        if not self.public and lan_moved():
            return self.send_json({"error": "moved", "url": public_cfg().get("url")}, 403)
        token = self.token()
        if path in ("/api/device/register", "/api/device/report", "/api/device/open", "/api/device/ra/connect", "/api/device/ra/status"):   # the app's own screens, with its key
            return self.device_post(path, n)
        if path == "/api/ra/check-status":   # the sign-in check on a PC, with the key it got when it was signed in by code
            body = self.read_body(n, 64 * 1024) or {}
            try:
                return self.send_json(ra().key_status(body.get("device"), body.get("key"), body.get("emulators")))
            except PermissionError as e:
                return self.send_json({"error": str(e)}, 403)
        if path == "/api/ra/code-status":   # the Toolbox script reporting which emulators it signed in (its code, once used)
            body = self.read_body(n, 64 * 1024)
            try:
                return self.send_json(ra().code_status((body or {}).get("code"), (body or {}).get("emulators")))
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        if path in OPEN_POSTS:
            body = self.read_body(n, 4096)   # nothing big is read before someone has signed in
            if body is None:
                return self.send_json({"error": "bad request"}, 400)
            try:
                tok, u = ACCOUNTS.sign_in(body.get("email"), body.get("password"), self.client_ip(), self.headers.get("User-Agent") or "",
                                          remember=bool(body.get("remember")))
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
            return self.send_json({"ok": True, "me": me(u)}, cookie=self.cookie(tok, remember=bool(body.get("remember"))))
        if path in ASK_POSTS:
            body = self.read_body(n, 4096)
            if body is None:
                return self.send_json({"error": "bad request"}, 400)
            try:
                if path == "/api/login/ask":
                    return self.send_json(dict(ACCOUNTS.ask(body.get("email"), self.client_ip(), self.headers.get("User-Agent") or "",
                                                            remember=bool(body.get("remember"))), ok=True))
                ACCOUNTS.cancel_ask(body.get("id"))
                return self.send_json({"ok": True})
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        u = ACCOUNTS.session(token)
        if not u:
            self.drain(n)
            return self.send_json({"error": "signin"}, 401)
        if u.get("mustChange") and path not in WHILE_CHANGING:
            self.drain(n)
            return self.send_json({"error": "mustChange"}, 403)
        if path == "/api/library/replace":
            REQ.user, REQ.space = u, u["id"]
            if not is_admin(u):
                return self.send_json({"error": "Only the admin can do that."}, 403)
            return self.replace_upload(u, n)
        if path == "/api/library/add":
            REQ.user, REQ.space = u, u["id"]
            return self.add_upload(u, n)
        if path == "/api/ra/web/dorequest.php":   # RetroArch in the player, for RetroAchievements (see ra_web_request)
            REQ.user, REQ.space = u, u["id"]
            if not u.get("remotePlay") or not n or n > 64 * 1024:
                self.drain(n, 0)
                return self.send_json({"Success": False, "Error": "Remote play is switched off for you." if not u.get("remotePlay") else "That isn't a RetroAchievements request."})
            return self.send_json(ra_web_request(u, self.rfile.read(n)))
        if path == "/api/play/skin-add":   # a phone skin (.deltaskin) the person adds, as the body
            REQ.user, REQ.space = u, u["id"]
            if not u.get("remotePlay"):
                self.drain(n, 0)
                return self.send_json({"error": "Remote play is switched off for you."}, 403)
            if not n or n > SKIN_MAX:
                self.close_connection = True
                return self.send_json({"error": "That isn't a skin file, or it's too big (30 MB at most)"}, 400)
            try:
                return self.send_json(skin_add(u["id"], self.rfile.read(n)))
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
        if path == "/api/library/mod-upload":
            REQ.user, REQ.space = u, u["id"]
            return self.mod_upload(u, n)
        body = self.read_body(n, 64 * 2 ** 20)
        if body is None:
            return self.send_json({"error": "bad JSON, or too big"}, 400)
        REQ.user, REQ.space = u, u["id"]
        try:
            if path in ACCOUNT_POSTS:
                result = account_action(path, body, u, token)
                if path == "/api/auth/signout":
                    return self.send_json(result, cookie=self.cookie(None))
                return self.send_json(result)
            if path == "/api/device/key":
                return self.send_json(device_key(u, self.client_ip(), self.headers.get("User-Agent") or ""))
            if path.startswith("/api/ra/"):
                return self.send_json(ra_post(path, body, u))
            if path in ASK_ANSWERS:
                return self.send_json(ask_answer(path, body, u, self.client_ip(), self.headers.get("User-Agent") or ""))
            if path == "/api/refresh":
                return self.send_json(dict(filter_snapshot(refresh_now(), u), me=me(u), app=page_version()))
            fn = ACTIONS.get(path)
            if not fn:
                return self.send_error(404)
            authorize(u, path, body)
            result = fn(body)
        except Refused as e:
            return self.send_json({"error": str(e)}, 403)
        except (ValueError, KeyError) as e:
            problems.log.info("%s by %s refused: %s", path, u.get("id"), str(e).strip("'"))
            return self.send_json({"error": str(e).strip("'")}, 400)
        except CLIENT_GONE as e:   # the page was closed or reloaded before the answer arrived: nothing went wrong here
            problems.log.info("%s by %s: the browser left before the answer (%s)", path, (u or {}).get("id"), e)
            return None
        except Exception as e:
            return self.send_json({"error": api_failed(path, u, e)}, 500)
        STATE.wake.set()
        return self.send_json(result)

    def replace_upload(self, u, n):
        """POST /api/library/replace?item=<id>&name=<file name>, the new version as the body (the admin only, like
        deleting from the hub; the old version is always kept)."""
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        item, name = (q.get("item") or [""])[0], (q.get("name") or [""])[0]
        it = next((x for x in library_items() if x["id"] == item), None)
        if not it or not n or n > REPLACE_MAX:
            self.close_connection = True   # the body isn't read: this connection can't be used again
            return self.send_json({"error": "That file isn't in the library any more - refresh" if not it
                                   else "No file, or it's too big"}, 400)
        path = safe_join(os.path.join(lib_cfg()["root"], lib_system(it["system"])["folder"]), it["rel"])
        tmp = f"{path}.{secrets.token_hex(6)}.rc-part"   # its own: two replaces at once never mix
        try:
            left = n
            with open(tmp, "wb") as f:
                while left:
                    chunk = self.rfile.read(min(2 ** 20, left))
                    if not chunk:
                        raise ValueError("The upload stopped part way: try again")
                    f.write(chunk)
                    left -= len(chunk)
            check = same_game(it["system"], path, tmp)
            if check["same"] is False and (q.get("force") or [""])[0] != "1":
                prune_pending_replaces()
                token = hashlib.sha256(os.urandom(16)).hexdigest()[:24]
                tmp_kept = f"{path}.{token}.rc-part"
                os.replace(tmp, tmp_kept)
                with PENDING_LOCK:
                    PENDING_REPLACE[token] = {"item": item, "tmp": tmp_kept, "name": name, "user": u["id"], "at": time.time()}
                return self.send_json({"error": "That looks like a different game", "different": check, "token": token}, 409)
            result = dict(lib_replace(item, tmp, name), checked=check["same"] is True)
        except (ValueError, OSError) as e:
            self.close_connection = left != 0   # stopped part way through the body: the rest can't be told from a request
            try:
                os.remove(tmp)
            except OSError:
                pass
            return self.send_json({"error": str(e)}, 400)
        STATE.wake.set()
        return self.send_json(result)

    def add_upload(self, u, n):
        """POST /api/library/add?system=<id>&name=<the game's name>&file=<the file's own name>, the game as the body
        (anyone signed in: the library is shared). Saved in that system's NAS folder as "<name><ext>", written beside
        first and renamed when complete, and marked as added by them."""
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        arg = lambda k: (q.get(k) or [""])[0]   # noqa: E731
        try:
            if not n or n > REPLACE_MAX:
                raise ValueError("No file, or it's too big")
            sysc, dest, fn = upload_target(arg("system"), arg("name"), arg("file"))
            if shutil.disk_usage(os.path.dirname(dest)).free < n + 2 ** 30:
                raise ValueError("The hub hasn't enough room for it")
        except (ValueError, OSError) as e:
            self.close_connection = True   # the body isn't read: this connection can't be used again
            return self.send_json({"error": str(e)}, 400)
        tmp = f"{dest}.{secrets.token_hex(6)}.rc-part"   # its own: two uploads of the same name at once never mix
        try:
            left = n
            with open(tmp, "wb") as f:
                while left:
                    chunk = self.rfile.read(min(2 ** 20, left))
                    if not chunk:
                        raise ValueError("The upload stopped part way: try again")
                    f.write(chunk)
                    left -= len(chunk)
            if os.path.exists(dest):   # someone else's upload took the name meanwhile
                raise ValueError("A file with that name has just appeared: try again")
            os.replace(tmp, dest)
        except (ValueError, OSError) as e:
            self.close_connection = left != 0   # stopped part way through the body: the rest can't be told from a request
            try:
                os.remove(tmp)
            except OSError:
                pass
            return self.send_json({"error": str(e)}, 400)
        iid = f"{sysc['id']}/{fn}"
        record_upload(iid, u, arg("name"))
        print(f"library: {fn} added to {sysc['folder']} by {u.get('name') or u['id']}")
        library_items(force=True)   # listed at once, identified straight after
        STATE.wake.set()
        return self.send_json({"ok": True, "id": iid, "file": fn, "system": sysc["id"]})

    def mod_upload(self, u, n):
        """POST /api/library/mod-upload?gid=<game>&name=&version=&about=, the mod's zip as the body (anyone signed in:
        the library is shared). Written beside the mods first, then unpacked by mod_upload()."""
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        arg = lambda k: (q.get(k) or [""])[0]   # noqa: E731
        root = lib_cfg().get("mods")
        if not n or n > MOD_MAX or not root:
            self.close_connection = True   # the body isn't read: this connection can't be used again
            return self.send_json({"error": "No file, or it's too big (4 GB at most)" if root else "The hub has no Mods folder set up"}, 400)
        os.makedirs(root, exist_ok=True)
        tmp = os.path.join(root, f".upload-{secrets.token_hex(6)}.zip")
        left = n
        try:
            with open(tmp, "wb") as f:
                while left:
                    chunk = self.rfile.read(min(2 ** 20, left))
                    if not chunk:
                        raise ValueError("The upload stopped part way: try again")
                    f.write(chunk)
                    left -= len(chunk)
            if not zipfile.is_zipfile(tmp):
                raise ValueError("Upload the mod as a .zip")
            mid = mod_upload(arg("gid"), arg("name"), arg("version"), arg("about"), tmp, u)
        except (ValueError, OSError, zipfile.BadZipFile) as e:
            self.close_connection = left != 0
            return self.send_json({"error": str(e)}, 400)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        STATE.wake.set()
        return self.send_json({"ok": True, "mod": mid})

    def read_body(self, n, limit):
        if n > limit:
            self.close_connection = True   # the body isn't read: this connection can't be used again
            return None
        try:
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            return None
        return body if isinstance(body, dict) else None   # always an object: anything else is a bad request

    def bridge_post(self, path, body):
        if body is None:
            return self.send_json({"error": "bad JSON"}, 400)
        if path == "/api/heartbeat":
            bid = str(body.get("id", ""))[:40]
            if bid:
                STATE.heartbeats[bid] = {"t": time.time(), "detail": str(body.get("detail", ""))[:200]}
                try:
                    with STATE.lock:
                        save_json(os.path.join(DATA, "heartbeats.json"), STATE.heartbeats)
                except OSError:
                    pass
            return self.send_json({"ok": True})
        try:
            bridge_event(body)
        except Exception:
            pass
        return self.send_json({"ok": True})


class ExclusiveServer(ThreadingHTTPServer):
    """Owns its port outright: on Windows, SO_REUSEADDR would let a second copy bind the same port."""
    allow_reuse_address = os.name != "nt"
    request_queue_size = 128   # connections waiting to be taken (Python's own 5 turned box art away on a full page)
    public = False   # True for the Funnel door (see main)
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main():
    problems.setup(DATA)   # first: from here on, anything printed or crashing ends up in the log
    host = os.environ.get("RC_BIND", CFG.get("bind", "0.0.0.0"))
    port = int(os.environ.get("RC_PORT", CFG.get("port", 8790)))
    # The port first, before any background work: a copy started while the dashboard is already running (the
    # scheduled task retries every few minutes, as a watchdog) leaves straight away instead of doubling up on jobs.
    # After an update the old copy is still letting go of the port for a moment, so keep trying for a little while.
    srv = None
    for _ in range(20):
        try:
            srv = ExclusiveServer((host, port), Handler)
            break
        except OSError:
            time.sleep(1)
    if srv is None:
        print(f"port {port} is in use: the dashboard is already running")
        sys.exit(0)
    pport = int(os.environ.get("RC_PUBLIC_PORT", public_cfg().get("port") or 0))
    if pport:   # the door Tailscale Funnel uses: this PC only, and every request needs a session
        pub = None
        for _ in range(20):
            try:
                pub = ExclusiveServer(("127.0.0.1", pport), Handler)
                break
            except OSError:
                time.sleep(1)
        if pub:
            pub.public = True
            threading.Thread(target=pub.serve_forever, daemon=True).start()
    threading.Thread(target=problems.guarded("save checker", refresher), daemon=True).start()
    threading.Thread(target=problems.guarded("box art fetcher", art_worker), daemon=True).start()
    COVERS.start()
    threading.Thread(target=problems.guarded("nightly cover look", cover_nights), daemon=True).start()
    threading.Thread(target=problems.guarded("transfer worker", link_worker), daemon=True).start()
    threading.Thread(target=problems.guarded("conversion worker", convert_worker), daemon=True).start()
    threading.Thread(target=problems.guarded("library loader", warm_library), daemon=True).start()
    threading.Thread(target=problems.guarded("RetroAchievements", ra().loop), daemon=True).start()
    print(f"Retro Cloud dashboard on http://{host}:{port}/" + (f" (public door on 127.0.0.1:{pport})" if pport else ""))
    srv.serve_forever()


if __name__ == "__main__":
    main()

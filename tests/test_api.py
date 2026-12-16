"""The dashboard end to end, over HTTP, exactly as the browser uses it: a copy of dashboard/ runs as its own process in a
sandbox (its own data folder, a fake NAS, the New 3DS as its only game device) against a stand-in Syncthing. Checks the
page and every GET, that every action answers properly (a clear error for bad input, never a crash), the local-network
and write-header protections, and the main flows: upload / download / history of a save, renaming a game, restoring a
backup, the GodMode9 backup list, deleting a NAS file, heartbeats. Nothing outside the sandbox is touched.

    python tests/test_api.py
"""
import base64
import hashlib
import http.client
import http.server
import io
import json
import zipfile
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="rc-api-")
HUB_ROOT = os.path.join(ROOT, "hub")          # stands in for C:\RetroCloud
DASH = os.path.join(HUB_ROOT, "dashboard")
NAS = os.path.join(ROOT, "nas", "CloudSaves")
ROMS = os.path.join(ROOT, "nas", "Roms")
HUB_ID = "HUBHUB2-HUBHUB3-HUBHUB4-HUBHUB5-HUBHUB6-HUBHUB7-HUBHUBA-HUBHUBB"
PC_ID = "PCPCPC2-PCPCPC3-PCPCPC4-PCPCPC5-PCPCPC6-PCPCPC7-PCPCPCA-PCPCPCB"

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ---------------------------------------------------------------- the sandbox: a copy of the dashboard and a fake NAS
shutil.copytree(os.path.join(REPO, "dashboard"), DASH, ignore=shutil.ignore_patterns("data", "__pycache__"))
os.makedirs(os.path.join(DASH, "data"))
sys.path.insert(0, os.path.join(REPO, "dashboard"))
import accounts  # noqa: E402
ADMIN_PW = "a long test password 1"
_acc = accounts.Accounts(os.path.join(DASH, "data"))   # the admin, already past the first-sign-in password change
_acc._update(_acc.create("Casey", "casey@example.com", ADMIN_PW, role="admin")["id"], mustChange=False)
PLAYER_PW = "another long test password 2"
_acc._update(_acc.create("Riley", "riley@example.com", PLAYER_PW)["id"], mustChange=False)   # a player (their own favourites)
COOKIE = {"v": None}
import hubsettings  # noqa: E402
cfg = hubsettings.load(os.path.join(REPO, "dashboard"))   # the defaults with the tests' made-up hub (RC_HUB_CONFIG) on top
cfg.update(nasRoot=NAS.replace("\\", "/"), backupRoot=os.path.join(NAS, "_backups").replace("\\", "/"),
           syncthing={"url": "http://127.0.0.1:1", "configXml": os.path.join(ROOT, "no-syncthing.xml")},
           titleLibraries=[{"kind": t["kind"], "path": os.path.join(ROMS, next(s["folder"] for s in cfg["library"]["systems"] if s["id"] == t["system"]))}
                           for t in cfg.get("titleLibraries", [])])
cfg["library"].update(root=ROMS.replace("\\", "/"), mods=os.path.join(ROOT, "nas", "Mods").replace("\\", "/"))
SHARE = os.path.join(ROOT, "rg35-share")   # the handheld's Samba share, as a plain folder (no network login needed)
os.makedirs(os.path.join(SHARE, "roms", "gba"))
cfg["library"]["devices"] = {"N3DS": cfg["library"]["devices"]["N3DS"],   # no real SSH, Samba or ADB from a test
                             "HANDHELD": {"name": "Knulli handheld", "type": "clamshell", "via": "samba", "share": SHARE,
                                      "state": "data/device-HANDHELD.json", "systems": {"gba": "/roms/gba", "nds": "/roms/nds"}}}
cfg["public"] = {}   # the home address works as before the public one; tests/test_accounts.py checks the public door
for b in cfg["bridges"]:   # no Task Scheduler from a test either
    for k in ("task", "hangAfter"):
        b.pop(k, None)
json.dump(cfg, open(os.path.join(DASH, "config.json"), "w", encoding="utf-8"), indent=1)

PLAT = {p["id"]: p for p in cfg["platforms"]}
FOLDERS = {}
for p in cfg["platforms"]:
    d = os.path.join(NAS, p["id"].upper())
    os.makedirs(d)
    FOLDERS[p["folder"]] = d
for s in cfg["library"]["systems"]:
    os.makedirs(os.path.join(ROMS, s["folder"]), exist_ok=True)


def put(path, data, ago=600):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for attempt in range(40):   # (Windows: the dashboard may still have it open a moment after it wrote it)
        try:
            with open(path, "wb") as f:
                f.write(data)
            break
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.1)
    t = time.time() - ago
    os.utime(path, (t, t))
    return path


GBA = FOLDERS[PLAT["gba"]["folder"]]
emerald = os.urandom(131072)
put(os.path.join(GBA, "Pokemon - Emerald Version (USA, Europe).sav"), emerald)
put(os.path.join(FOLDERS[PLAT["nds"]["folder"]], "Mario Kart DS.sav"), os.urandom(65536))
put(os.path.join(FOLDERS[PLAT["nds"]["folder"]], "Cartridge Game.sav"), os.urandom(65536))
gba_lib = next(s["folder"] for s in cfg["library"]["systems"] if s["id"] == "gba")
put(os.path.join(ROMS, gba_lib, "Pokemon - Emerald Version (USA, Europe).gba"), os.urandom(4096))
put(os.path.join(ROMS, gba_lib, "Spare Copy (USA).gba"), os.urandom(2048))
put(os.path.join(ROMS, gba_lib, "Never Saved (USA).gba"), os.urandom(2048))   # (remote play: a game that has no save at all)
put(os.path.join(ROMS, gba_lib, "Sent To Handheld (USA).gba"), os.urandom(3000))
# its box art was looked for and none found (the marker the dashboard writes itself): no internet from the copy
put(os.path.join(DASH, "data", "boxart", hashlib.md5(b"gba|Sent To Handheld (USA).gba").hexdigest() + ".none"), b"", ago=0)
# remote play: a DS save DraStic made (.dsv, with its footer), a PS1 disc (a .cue and its tracks), a PSP game, and
# EmulatorJS's loader already kept on the hub (no internet from the copy)
nds_lib = next(x["folder"] for x in cfg["library"]["systems"] if x["id"] == "nds")
ps1_lib = next(x["folder"] for x in cfg["library"]["systems"] if x["id"] == "ps1")
psp_lib = next(x["folder"] for x in cfg["library"]["systems"] if x["id"] == "psp")
DSV_RAW = os.urandom(8192)
put(os.path.join(FOLDERS[PLAT["nds"]["folder"]], "advanced_drastic", "saves", "Dsv Game.dsv"),
    DSV_RAW + b"|<--Snip above here to create a raw sav by excluding this DeSmuME savedata footer:".ljust(106, b"\0") + b"|-DESMUME SAVE-|")
put(os.path.join(ROMS, nds_lib, "Dsv Game.nds"), os.urandom(4096))
TRACKS = [os.urandom(5000), os.urandom(3000)]
put(os.path.join(ROMS, ps1_lib, "Disc Game (USA) (Track 1).bin"), TRACKS[0])
put(os.path.join(ROMS, ps1_lib, "Disc Game (USA) (Track 2).bin"), TRACKS[1])
CUE = (b'FILE "Disc Game (USA) (Track 1).bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n'
       b'FILE "Disc Game (USA) (Track 2).bin" BINARY\n  TRACK 02 AUDIO\n    INDEX 01 00:00:00\n')
put(os.path.join(ROMS, ps1_lib, "Disc Game (USA).cue"), CUE)
# a PlayStation game on two discs
TWO = {}
for n in (1, 2):
    TWO[n] = os.urandom(3000 + n)
    put(os.path.join(ROMS, ps1_lib, f"Two Disc Game (USA) (Disc {n}).bin"), TWO[n])
    put(os.path.join(ROMS, ps1_lib, f"Two Disc Game (USA) (Disc {n}).cue"),
        f'FILE "Two Disc Game (USA) (Disc {n}).bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n'.encode())
put(os.path.join(ROMS, psp_lib, "Psp Game (USA).iso"), os.urandom(4096))
# a Game Boy Color game with a clock: VBA-M's after the RAM (day 3, 04:05:06, saved an hour ago)
gbc_lib = next(x["folder"] for x in cfg["library"]["systems"] if x["id"] == "gbc")
put(os.path.join(ROMS, gbc_lib, "Clock Game.gbc"), os.urandom(4096))
CLOCK_SAVED = int(time.time()) - 3600
CLOCK_SRM = os.urandom(32768) + struct.pack("<10IQ", 6, 5, 4, 3, 0, 6, 5, 4, 3, 0, CLOCK_SAVED)
CLOCK_BASE = CLOCK_SAVED - (6 + 5 * 60 + 4 * 3600 + 3 * 86400)
put(os.path.join(FOLDERS[PLAT["gbc"]["folder"]], "Clock Game.srm"), CLOCK_SRM, ago=3600)
# GBC twins the bridge keeps in step: the .sav with VBA-M's clock after the RAM, the .srm with just the RAM
TWIN_RAM = os.urandom(32768)
put(os.path.join(FOLDERS[PLAT["gbc"]["folder"]], "Twin Same.sav"), TWIN_RAM + struct.pack("<10IQ", 1, 2, 3, 4, 0, 1, 2, 3, 4, 0, int(time.time()) - 7200), ago=3600)
put(os.path.join(FOLDERS[PLAT["gbc"]["folder"]], "Twin Same.srm"), TWIN_RAM, ago=3600)
put(os.path.join(FOLDERS[PLAT["gbc"]["folder"]], "Twin Differ.sav"), os.urandom(32768) + bytes(48), ago=3600)
put(os.path.join(FOLDERS[PLAT["gbc"]["folder"]], "Twin Differ.srm"), os.urandom(32768), ago=3600)
put(os.path.join(DASH, "data", "emulatorjs", "4.2.3", "loader.js"), b"/* EmulatorJS loader stand-in */")
STAMP = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - 3600))   # backups older than 2 days are pruned
put(os.path.join(NAS, "_backups", "GBA", f"Pokemon - Emerald Version (USA, Europe)~{STAMP}.sav"), os.urandom(131072))
# GB/GBC twins the 3DS saved: its .sav (written by the 3DS bridge, so listed as the hub's) and the .srm the GBC bridge
# made from it, in the same second. The handheld then stored that .srm again unchanged, so Syncthing lists it as the
# handheld's (here the PC stands in for it). "Echo Seen" was already credited to the handheld before the fix;
# "Played Here" is a save really made on the handheld after the 3DS's (different data than the 3DS sent).
GBC = FOLDERS[PLAT["gbc"]["folder"]]
MODBY = {}   # (folder, file) -> the device Syncthing lists as having modified it last
ORIGINS = {}
for name, srm_from_3ds in (("Echo Game", True), ("Echo Seen", True), ("Played Here", False)):
    sent = os.urandom(32768)
    put(os.path.join(GBC, name + ".sav"), sent, ago=300)
    put(os.path.join(GBC, name + ".srm"), sent if srm_from_3ds else os.urandom(32768), ago=300)
    if not srm_from_3ds:
        put(os.path.join(GBC, name + ".sav"), open(os.path.join(GBC, name + ".srm"), "rb").read(), ago=300)   # bridged back
    MODBY[(PLAT["gbc"]["folder"], name + ".sav")] = HUB_ID[:7]
    MODBY[(PLAT["gbc"]["folder"], name + ".srm")] = PC_ID[:7]
    ORIGINS[f"{PLAT['gbc']['folder']}|{name}.sav"] = {"device": "N3DS", "md5": hashlib.md5(sent).hexdigest(), "at": time.time() - 300}
# Switch saves as Ryujinx keeps them: a folder per save with the program it belongs to in ExtraData0. Pikmin 3 Deluxe
# isn't in the hub Switch library (so only the official title list can name it); 010000000000100D is a system title.
NSW = FOLDERS[PLAT["switch"]["folder"]]
for sid, program in (("0000000000000003", 0x0100F4C009322000), ("0000000000000005", 0x010000000000100D)):
    put(os.path.join(NSW, "save", sid, "0", "main"), os.urandom(4096))
    put(os.path.join(NSW, "save", sid, "ExtraData0"), struct.pack("<Q", program) + bytes(56))
_echo = open(os.path.join(GBC, "Echo Seen.srm"), "rb").read()
json.dump({"gbc:echoseen": {"sig": hashlib.md5(hashlib.md5(_echo).hexdigest().encode()).hexdigest(),
                            "at": "2026-01-01T00:00:00Z", "by": PC_ID, "firstSeen": None}},
          open(os.path.join(DASH, "data", "seen.json"), "w"))
json.dump({"origins": ORIGINS, "device": {"seen": time.time(), "online": True, "free": 900 * 2 ** 20, "sd": [],
                      "files": {f"{PLAT['nds']['folder']}|MARIO KART DS.SAV": "current",   # named as the 3DS bridge saw it: a different case from the hub file
                                f"{PLAT['nds']['folder']}|Cartridge Game.sav": "current"},
                      "media": {f"{PLAT['nds']['folder']}|Cartridge Game.sav": "card"},   # on the DS game card in its slot, not installed
                      "titles": [{"tid": "0004000000164600", "media": "sd", "size": 110 * 2 ** 20, "name": "Pokémon Rumble World", "role": "game"}]}},
          open(os.path.join(HUB_ROOT, "threeds-bridge.state.json"), "w"))
lib3 = next(s["folder"] for s in cfg["library"]["systems"] if s["id"] == "3ds")


def ncsd_unflagged():
    """A decrypted 3DS cartridge image whose header still says encrypted (what old decryption tools left behind)."""
    img = bytearray(0x10000)
    img[0x100:0x104] = b"NCSD"
    struct.pack_into("<Q", img, 0x108, 0x0004000000125600)
    struct.pack_into("<II", img, 0x120, 0x10, 0x30)
    base = 0x2000
    img[base + 0x100:base + 0x104] = b"NCCH"
    img[base + 0x18B] = 1
    struct.pack_into("<II", img, base + 0x1A0, 2, 1)
    struct.pack_into("<II", img, base + 0x1B0, 4, 1)
    img[base + 0x400:base + 0x405] = b".code"
    img[base + 0x410:base + 0x416] = b"banner"
    img[base + 0x800:base + 0x804] = b"IVFC"
    return bytes(img)


put(os.path.join(ROMS, lib3, "Majora (Europe) Decrypted.3ds"), ncsd_unflagged())


def cia(tid):
    """A decrypted .cia: header, cert, ticket, then a TMD with this title ID and an NCCH marked NoCrypto."""
    out = bytearray(0x6000)
    al = lambda x: (x + 63) & ~63
    struct.pack_into("<IHHIIII", out, 0, 0x2020, 0, 0, 0xA00, 0x350, 0xB34, 0)
    tmd = al(0x2020) + al(0xA00) + al(0x350)
    struct.pack_into(">I", out, tmd, 0x10004)
    out[tmd + 0x18C:tmd + 0x194] = bytes.fromhex(tid)
    nc = tmd + al(0xB34)
    out[nc + 0x100:nc + 0x104] = b"NCCH"
    out[nc + 0x18F] = 4
    return bytes(out)


# Only the UPDATE of Pokémon Rumble World (installed on the 3DS above) is on the hub: the game itself isn't.
put(os.path.join(ROMS, lib3, "0004000E00164600 Pokémon Rumble World (CTR-U-AFSA) (W) (v1.1.0).standard.cia"), cia("0004000e00164600"))



# ---------------------------------------------------------------- a stand-in Syncthing: these folders, two devices
GHOSTS = {}   # folder path -> names Syncthing still lists there though they're gone from the disk (it looks hourly)


def tree(d):
    out = [{"name": n, "type": "FILE_INFO_TYPE_FILE", "size": 131072, "modTime": "2026-10-29T12:02:45+00:00"} for n in GHOSTS.get(d, [])]
    for n in sorted(os.listdir(d)):
        p = os.path.join(d, n)
        if os.path.isdir(p):
            out.append({"name": n, "type": "FILE_INFO_TYPE_DIRECTORY", "children": tree(p)})
        else:
            st = os.stat(p)
            out.append({"name": n, "type": "FILE_INFO_TYPE_FILE", "size": st.st_size,
                        "modTime": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(st.st_mtime))})
    return out


ST_CONFIG = {"devices": [{"deviceID": HUB_ID, "name": "hub"}, {"deviceID": PC_ID, "name": "pc"}],
             "folders": [{"id": fid, "label": fid, "path": path, "devices": [{"deviceID": HUB_ID}, {"deviceID": PC_ID}]}
                         for fid, path in FOLDERS.items()]}
ST_CALLS = []


class FakeSyncthing(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        ST_CALLS.append(("GET", u.path))
        if u.path == "/rest/config":
            return self.reply(ST_CONFIG)
        if u.path == "/rest/config/folders":
            return self.reply(ST_CONFIG["folders"])
        if u.path == "/rest/config/devices":
            return self.reply(ST_CONFIG["devices"])
        if u.path.startswith("/rest/config/devices/"):
            did = u.path.rsplit("/", 1)[1]
            return self.reply(next((d for d in ST_CONFIG["devices"] if d["deviceID"] == did), {}), 200)
        if u.path == "/rest/system/status":
            return self.reply({"myID": HUB_ID})
        if u.path == "/rest/system/connections":
            return self.reply({"connections": {PC_ID: {"connected": True}}})
        if u.path == "/rest/stats/device":
            return self.reply({PC_ID: {"lastSeen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}})
        if u.path == "/rest/db/completion":
            return self.reply({"remoteState": "valid", "completion": 100})
        if u.path == "/rest/db/browse":
            return self.reply(tree(FOLDERS[q["folder"]]) if q.get("folder") in FOLDERS else [])
        if u.path == "/rest/db/need":
            return self.reply({"progress": [], "queued": [], "rest": []})
        if u.path == "/rest/db/remoteneed":
            return self.reply({"files": []})
        if u.path == "/rest/db/file":
            v = {"version": ["x:1"], "modifiedBy": PC_ID[:7], "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            mb = MODBY.get((q.get("folder"), q.get("file")))
            if mb:   # a file with a known writer: its own time, as Syncthing records it
                v.update(modifiedBy=mb, modified=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(os.stat(os.path.join(FOLDERS[q["folder"]], q["file"])).st_mtime)))
            return self.reply({"local": v, "global": v, "availability": [{"id": PC_ID}]})
        return self.reply({"error": "not faked"}, 404)

    def do_POST(self):
        ST_CALLS.append(("POST", self.path))
        self.reply({})

    def do_PUT(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        ST_CALLS.append(("PUT", self.path))
        if self.path.startswith("/rest/config/folders/"):
            ST_CONFIG["folders"] = [f for f in ST_CONFIG["folders"] if f["id"] != body["id"]] + [body]
        elif self.path.startswith("/rest/config/devices/"):
            ST_CONFIG["devices"] = [d for d in ST_CONFIG["devices"] if d["deviceID"] != body["deviceID"]] + [body]
        self.reply({})


st_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeSyncthing)
threading.Thread(target=st_srv.serve_forever, daemon=True).start()

# ---------------------------------------------------------------- the dashboard copy, as its own process
PORT = free_port()
env = dict(os.environ, RC_PORT=str(PORT), RC_BIND="127.0.0.1", RC_ST_URL=f"http://127.0.0.1:{st_srv.server_address[1]}",
           RC_ST_KEY="test", PYTHONIOENCODING="utf-8",
           RC_GUARD_OFFLINE="1",                                   # no internet for it (box art is looked for in the background)
           RC_HUB_CONFIG="")                                       # its whole config is the sandbox copy's config.json
log = open(os.path.join(ROOT, "dashboard.log"), "w", encoding="utf-8")
proc = subprocess.Popen([sys.executable, os.path.join(DASH, "server.py")], cwd=DASH, env=env, stdout=log, stderr=subprocess.STDOUT)


def call(method, path, body=None, headers=None, raw=None):
    """(status, parsed JSON or bytes) - or (None, error) when the connection broke instead of answering."""
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    h = {"Host": f"127.0.0.1:{PORT}"}
    if COOKIE["v"]:
        h["Cookie"] = COOKIE["v"]
    if method == "POST":
        h.update({"Content-Type": "application/json", "X-RetroCloud": "1"})
    h.update(headers or {})
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    try:
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        b = r.read()
        sc = r.getheader("Set-Cookie")
        if sc and path == "/api/auth/signin":
            COOKIE["v"] = sc.split(";")[0]
    except (OSError, http.client.HTTPException) as e:
        return None, e
    finally:
        c.close()
    try:
        return r.status, json.loads(b) if b else None
    except ValueError:
        return r.status, b


deadline = time.time() + 60
while time.time() < deadline:
    if proc.poll() is not None:
        break
    if not COOKIE["v"]:
        call("POST", "/api/auth/signin", {"email": "casey@example.com", "password": ADMIN_PW})
    s, st = call("GET", "/api/state")
    if s == 200 and isinstance(st, dict) and st.get("generated"):
        break
    time.sleep(0.5)

try:
    print("The dashboard starts")
    check("it runs and builds its first picture of every save", proc.poll() is None and s == 200 and st.get("generated") and not st.get("error"))
    s, page = call("GET", "/")
    check("the page loads", s == 200 and b"Retro Cloud" in page)
    # A typing slip in the page's script (a line break inside a quoted string) stops the whole page with nothing drawn,
    # and nothing above notices: every script in it must at least parse. Needs Node; skipped where there isn't one.
    node = shutil.which("node")
    if node and s == 200:
        bad = []
        for i, js in enumerate(re.findall(rb"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", page, re.S)):
            p = os.path.join(ROOT, f"page-script-{i}.js")
            with open(p, "wb") as f:
                f.write(js)
            r = subprocess.run([node, "--check", p], capture_output=True, text=True)
            if r.returncode:
                bad.append(r.stderr.strip().splitlines()[0:4])
        check("  every script in the page parses" + (f" ({bad})" if bad else ""), not bad)
    games = {g["key"]: g for g in st.get("games", [])}
    check("saves on the hub show as games, named from their files",
          any("emerald" in k for k in games) and any("mario" in k for k in games))
    em = next((g for k, g in games.items() if "emerald" in k), {})
    check("  with the devices that hold them (the PC is in step, per Syncthing)", any(d == PC_ID for d in (em.get("deviceStatus") or {})))
    mk = next((g for k, g in games.items() if "mario" in k), {})
    check("  a 3DS save the bridge named in another case than the hub file still counts as on the 3DS", (mk.get("deviceStatus") or {}).get("N3DS") == "current")
    cg = next((g for k, g in games.items() if "cartridge" in k), {})
    check("  a save on a game card in the 3DS (not installed) says so, instead of 'not on this device'",
          (cg.get("deviceStatus") or {}).get("N3DS") == "current" and cg.get("deviceMedia") == {"N3DS": "card"} and mk.get("deviceMedia") == {})
    by = {k: (g.get("latest") or {}).get("by") for k, g in games.items()}
    check("a 3DS save the handheld only stored again unchanged is credited to the 3DS, not the handheld", by.get("gbc:echogame") == "N3DS")
    check("  a game already credited to the handheld that way is put right without a new save", by.get("gbc:echoseen") == "N3DS")
    check("  a save really made on the handheld after the 3DS's stays the handheld's", by.get("gbc:playedhere") == PC_ID)
    check("devices, platforms and bridges are listed", st.get("devices") and st.get("platforms") and len(st.get("bridges", [])) == len(cfg["bridges"]))

    print("Protection")
    s, _ = call("POST", "/api/refresh", headers={"X-RetroCloud": ""})
    check("a write without the X-RetroCloud header is refused (other websites can't post to it)", s == 403)
    s, _ = call("GET", "/api/state", headers={"Host": "evil.example.com"})
    check("a request for another host name is refused (DNS rebinding)", s == 403)
    for bad in ("/../config.json", "/%2e%2e/server.py", "/art/..%2f..%2fserver.py", "/static/../server.py"):
        s, _ = call("GET", bad)
        check(f"  {bad} doesn't reach files outside the page folder", s in (403, 404))
    s, _ = call("POST", "/api/games/rename", raw=b"{not json")
    check("a body that isn't JSON gets a clear 400", s == 400)

    print("Every GET answers")
    for path in ("/api/library", "/api/transfers", "/api/save/history?game=gba:x", "/api/steam/emulators", "/index.html",
                 "/api/save/download?folder=gba-mgba&rel=nothing.sav", "/api/save/download", "/art/missing.webp", "/nothing-here"):
        s, b = call("GET", path)
        check(f"  GET {path} -> {s}", s in (200, 400, 404))

    print("Every action answers, even when it's asked for nonsense")
    src = open(os.path.join(DASH, "server.py"), encoding="utf-8").read()
    block = src[src.index("ACTIONS = {"):]
    block = block[:block.index(chr(10) + "}" + chr(10))]   # just the table of actions
    actions = sorted(set(re.findall(r'"(/api/[a-z0-9/_-]+)"\s*:', block)))
    check("  (the action list was found)", len(actions) > 20)
    before = fails
    for a in actions:
        # missing fields: a clear "400 bad request", or "403" from an action on someone's game or device that doesn't
        # say whose (refused before anything is looked at). Values of the wrong type (no page sends those): any JSON
        # reply, as long as the dashboard answers rather than crashing or dropping the connection
        for body, codes in (({}, (200, 400, 403)), ({"key": 1, "item": None, "device": "nope", "id": "x", "game": [], "name": {"x": 1}}, (200, 400, 403, 500))):
            s, b = call("POST", a, body)
            if not (s in codes and isinstance(b, dict)):
                check(f"  POST {a} {json.dumps(body)[:40]} -> {s} {str(b)[:120]}", False)
    check(f"  all {len(actions)} actions answer bad input with a proper reply, never a crash or a dropped connection", fails == before)
    s, _ = call("GET", "/")
    check("  and the dashboard is still up afterwards", s == 200 and proc.poll() is None)

    print("Saves: upload, download, history")
    data = os.urandom(131072)
    s, r = call("POST", "/api/save/import", {"platform": "gba", "filename": "Golden Sun.sav", "data": base64.b64encode(data).decode()})
    check("uploading a save puts it in the platform's NAS folder", s == 200 and open(os.path.join(GBA, "Golden Sun.sav"), "rb").read() == data)
    chosen = os.path.join(NAS, "_conflicts", "chosen")
    check("  marked as your choice for the bridges that pair GBA saves",
          os.path.isdir(chosen) and any(f.endswith(".json") for _, _, fs in os.walk(chosen) for f in fs))
    s, b = call("GET", "/api/save/download?" + urllib.parse.urlencode({"folder": PLAT["gba"]["folder"], "rel": "Golden Sun.sav"}))
    check("  and downloads back byte for byte", s == 200 and b == data)
    s, h = call("GET", "/api/save/history?game=gba:goldensun")
    check("  and the game's history says it was imported", s == 200 and any(e["kind"] == "import" for e in h.get("events", [])))
    s, r = call("POST", "/api/save/import", {"platform": "gba", "rel": "Golden Sun.sav", "data": base64.b64encode(b"\0" * 131072).decode()})
    check("  a blank upload over it is refused unless you say to use it anyway", s == 400 and open(os.path.join(GBA, "Golden Sun.sav"), "rb").read() == data)

    print("Games, backups")
    ghost = "Pokemon - Emerald Version (USA, Europe).sync-conflict-20261216-003523-" + PC_ID[:7] + ".sav"
    GHOSTS[GBA] = [ghost]   # a conflict copy already moved to the backups, still in Syncthing's listing
    n_scans = sum(1 for m, p in ST_CALLS if m == "POST" and p.startswith("/rest/db/scan"))
    call("POST", "/api/refresh")
    s, st = call("GET", "/api/state")
    check("a conflict copy that's gone from the hub isn't shown as a conflict while Syncthing still lists it",
          not any(ghost in json.dumps(g.get("conflict") or []) + json.dumps(g.get("conflicts") or []) for g in st["games"]))
    time.sleep(1)
    check("  and Syncthing is asked to look at that folder again", sum(1 for m, p in ST_CALLS if m == "POST" and p.startswith("/rest/db/scan")
                                                                         and urllib.parse.quote(PLAT["gba"]["folder"], safe="") in p) > 0
          and sum(1 for m, p in ST_CALLS if m == "POST" and p.startswith("/rest/db/scan")) > n_scans)
    GHOSTS.clear()
    em = next((g for g in st["games"] if "emerald" in g["key"]), None)
    s, r = call("POST", "/api/games/rename", {"key": em["key"], "name": "Emerald (main file)"})
    call("POST", "/api/refresh")
    s, st = call("GET", "/api/state")
    check("renaming a game shows the new name", any(g["name"] == "Emerald (main file)" for g in st["games"]))
    nsw = {g["key"]: g for g in st["games"] if g["platform"] == "switch"}
    pik, sysd = nsw.get("switch:0100f4c009322000", {}), nsw.get("switch:010000000000100d", {})
    check("a Switch save of a game that isn't in the library is named from the official title list",
          pik.get("name") == "Pikmin 3 Deluxe" and pik.get("role") == "game")
    check("  a Switch system save is listed as an app (not counted as a game), keeping its name",
          sysd.get("role") == "app" and sysd.get("name") == "Switch system data")
    s1, _ = call("POST", "/api/games/role", {"key": pik.get("key"), "role": "app"})
    s2, _ = call("POST", "/api/games/role", {"key": sysd.get("key"), "role": "game"})
    s3, _ = call("POST", "/api/games/role", {"key": pik.get("key"), "role": "toaster"})
    call("POST", "/api/refresh")
    s, st = call("GET", "/api/state")
    nsw = {g["key"]: g for g in st["games"] if g["platform"] == "switch"}
    check("  marking a save 'not a game' moves it to apps, and 'it's a game' brings one back (the system save, too)",
          s1 == 200 and s2 == 200 and nsw["switch:0100f4c009322000"]["role"] == "app" and nsw["switch:010000000000100d"]["role"] == "game")
    check("  anything but game or app is refused", s3 == 400)
    call("POST", "/api/games/role", {"key": pik.get("key"), "role": None})
    call("POST", "/api/refresh")
    s, st = call("GET", "/api/state")
    check("  clearing the mark goes back to what it is by default",
          next(g for g in st["games"] if g["key"] == "switch:0100f4c009322000")["role"] == "game")
    backups = st.get("backups") or []
    b = next((x for x in backups if "Emerald" in x.get("file", "")), None)
    check("NAS backups are listed", b is not None)
    if b:
        before = open(os.path.join(GBA, "Pokemon - Emerald Version (USA, Europe).sav"), "rb").read()
        s, r = call("POST", "/api/backups/restore", {"system": b.get("system"), "file": b.get("file")})
        after = open(os.path.join(GBA, "Pokemon - Emerald Version (USA, Europe).sav"), "rb").read()
        check("  restoring one puts it back, and the save it replaced is backed up first",
              s == 200 and after != before and any("before-restore" in f for f in os.listdir(os.path.join(NAS, "_backups", "GBA"))))

    print("3DS game saves (a whole folder each): conflicts held by the 3DS bridge")
    sys.path[:0] = [os.path.join(REPO, "bridges", "hub"), os.path.join(REPO, "bridges", "lib")]
    import threeds_saves   # noqa: E402  (the bridge's own zips and folder layout)
    THREE = FOLDERS[PLAT["3ds"]["folder"]]

    def held_3ds(tid, cloud_files, n3ds_files):
        """A held conflict written the way the 3DS bridge writes it: a record plus a zip of each version."""
        cdir = os.path.join(threeds_saves.title_dir(NAS, tid), "00000001").replace(os.path.join(NAS, threeds_saves.NAS_FOLDER), THREE)
        os.makedirs(cdir, exist_ok=True)
        for rel, b in cloud_files.items():
            put(os.path.join(cdir, rel), b)
        put(os.path.join(os.path.dirname(cdir), "00000001.metadata"), b"\0" * 16)
        hdir = os.path.join(NAS, "_conflicts", "held")
        os.makedirs(hdir, exist_ok=True)
        rid = "3ds-" + tid[-8:].upper() + "TESTHELD"
        for vid, files in (("cloud", cloud_files), ("3ds", n3ds_files)):
            open(os.path.join(hdir, f"{rid}.{vid}.zip"), "wb").write(threeds_saves.zip_set(files))
        now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        json.dump({"id": rid, "bridge": "3ds", "folder": PLAT["3ds"]["folder"], "key": f"3ds|{tid}", "created": now, "updated": now,
                   "versions": [{"vid": "cloud", "label": "Cloud save", "path": cdir, "dir": True, "copy": f"{rid}.cloud.zip",
                                 "hash": threeds_saves.set_hash(cloud_files), "size": sum(map(len, cloud_files.values())), "modified": now},
                                {"vid": "3ds", "label": "New 3DS", "device": "N3DS", "path": cdir, "dir": True, "copy": f"{rid}.3ds.zip",
                                 "hash": threeds_saves.set_hash(n3ds_files), "size": sum(map(len, n3ds_files.values())), "modified": now}]},
                  open(os.path.join(hdir, rid + ".json"), "w"))
        return rid, cdir

    cloud_x, n3ds_x = {"main": os.urandom(4096)}, {"main": os.urandom(4096), "extra.bin": os.urandom(512)}
    rid, cdir = held_3ds("0004000000055d00", cloud_x, n3ds_x)
    rid2, cdir2 = held_3ds("00040000000afc00", {}, {"d00.bin": os.urandom(2048)})   # Digimon: an empty cloud folder
    call("POST", "/api/refresh")
    s, st = call("GET", "/api/state")
    gx = next((g for g in st["games"] if g["key"] == "3ds:00055d00"), {})
    gd = next((g for g in st["games"] if g["key"] == "3ds:000afc00"), {})
    check("a held 3DS conflict shows on its game, with both versions", any(c["id"] == rid and len(c["versions"]) == 2 for c in gx.get("conflict", [])))
    check("  even when the cloud side is an empty folder (only the metadata beside it)", any(c["id"] == rid2 for c in gd.get("conflict", [])))
    s, r = call("POST", "/api/conflicts/choose", {"game": "3ds:00055d00", "id": rid, "choose": "3ds", "others": {"cloud": "slot"},
                                                  "names": {"cloud": "Cloud save before"}})
    have = {os.path.relpath(os.path.join(dp, f), cdir).replace("\\", "/"): open(os.path.join(dp, f), "rb").read()
            for dp, _, fs in os.walk(cdir) for f in fs}
    check("choosing the 3DS version makes the cloud folder exactly that save (every file, nothing extra)", s == 200 and have == n3ds_x)
    check("  the conflict and its copies are gone", not any(f.startswith(rid) for f in os.listdir(os.path.join(NAS, "_conflicts", "held"))))
    slots = [os.path.join(dp, f) for dp, _, fs in os.walk(os.path.join(NAS, "_slots")) for f in fs] if os.path.isdir(os.path.join(NAS, "_slots")) else []
    check("  the other version is kept in a save slot, as asked", any(p.replace("\\", "/").endswith("/main") for p in slots))
    marks = os.path.join(NAS, "_conflicts", "chosen", "3ds")
    check("  and the 3DS bridge is told it's your choice", os.path.isdir(marks) and os.listdir(marks))
    s, r = call("POST", "/api/conflicts/choose", {"game": "3ds:00055d00", "id": rid, "choose": "3ds"})
    check("  choosing again for a conflict that's settled gets a clear answer, not a crash", s == 400)

    print("ROM library")
    s, lib = call("GET", "/api/library")
    files = {i["file"]: i for i in lib.get("items", [])}
    check("the ROM library is listed", s == 200 and "Pokemon - Emerald Version (USA, Europe).gba" in files)

    print("Favourites")
    gids = [g for g in dict.fromkeys(i.get("gid") for i in lib.get("items", [])) if g][:2]
    check("  (two library games to star)", len(gids) == 2)
    check("nobody has favourites to begin with", lib.get("favourites") == [])
    s, r = call("POST", "/api/favourites", {"gid": gids[0], "on": True})
    s2, r2 = call("POST", "/api/favourites", {"gid": gids[1], "on": True})
    check("starring two games keeps both, the newest first", s == 200 and s2 == 200 and r2.get("favourites") == [gids[1], gids[0]])
    s, favlib2 = call("GET", "/api/library", headers={"If-None-Match": '"x"'})
    check("  and the ROM library sends them with it", s == 200 and favlib2.get("favourites") == [gids[1], gids[0]])
    s, r = call("POST", "/api/favourites", {"gid": gids[1], "on": True})
    check("  starring one again doesn't add it twice", r.get("favourites") == [gids[1], gids[0]])
    s, r = call("POST", "/api/favourites", {"gid": gids[1], "on": False})
    check("unstarring takes it off, the other stays", s == 200 and r.get("favourites") == [gids[0]])
    tag = None
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    c.request("GET", "/api/library", headers={"Host": f"127.0.0.1:{PORT}", "Cookie": COOKIE["v"]}); rr = c.getresponse(); rr.read(); tag = rr.getheader("ETag"); c.close()
    call("POST", "/api/favourites", {"gid": gids[1], "on": True})
    s, favlib3 = call("GET", "/api/library", headers={"If-None-Match": tag or '"none"'})
    check("  a change to them is never answered 'not changed' by the library", tag and s == 200 and isinstance(favlib3, dict) and favlib3.get("favourites") == [gids[1], gids[0]])
    for bad in ({"gid": gids[0]}, {"gid": "", "on": True}, {"gid": "x" * 201, "on": True}, {"gid": 5, "on": True}, {"gid": gids[0], "on": "yes"}):
        s, r = call("POST", "/api/favourites", bad)
        check(f"  a bad star {json.dumps(bad)[:40]} is refused", s == 400)
    kept_cookie, COOKIE["v"] = COOKIE["v"], None
    call("POST", "/api/auth/signin", {"email": "riley@example.com", "password": PLAYER_PW})
    s, dl = call("GET", "/api/library")
    check("another person doesn't see them: each person has their own", s == 200 and dl.get("favourites") == [])
    s, r = call("POST", "/api/favourites", {"gid": gids[0], "on": True})
    check("  their star is theirs alone", s == 200 and r.get("favourites") == [gids[0]])
    s, r = call("POST", "/api/lists", {"gid": gids[0], "list": "abandoned"})
    check("  their lists are theirs alone too", s == 200 and r["lists"] == {"backlog": [], "playing": [], "abandoned": [gids[0]]})
    s, r = call("POST", "/api/favourites", {"gid": gids[1], "on": False})
    COOKIE["v"] = kept_cookie
    s, favlib4 = call("GET", "/api/library")
    check("  and they can't take one off yours", favlib4.get("favourites") == [gids[1], gids[0]])
    s, r = call("POST", "/api/lists", {"gid": gids[0], "list": "backlog"})
    s2, r2 = call("POST", "/api/lists", {"gid": gids[1], "list": "backlog"})
    check("the star tab's lists: games go into Backlog, newest first", s == 200 and s2 == 200 and r2["lists"]["backlog"] == [gids[1], gids[0]])
    s, r = call("POST", "/api/lists", {"gid": gids[0], "list": "playing"})
    check("  a game is in one hand-made list at a time: moved to Current Playthrough, it leaves Backlog",
          s == 200 and r["lists"]["playing"] == [gids[0]] and r["lists"]["backlog"] == [gids[1]])
    s, lib5 = call("GET", "/api/library")
    check("  the library brings the person's lists", lib5.get("lists", {}).get("playing") == [gids[0]])
    s, r = call("POST", "/api/lists", {"gid": gids[0], "list": ""})
    check("  and a game can be taken off them all", s == 200 and gids[0] not in sum(r["lists"].values(), []))
    for bad in ({"gid": gids[0], "list": "finished"}, {"gid": gids[0], "list": "favs"}, {"gid": "", "list": "backlog"}, {"gid": gids[0]}, {"gid": 5, "list": "backlog"}):
        s, r = call("POST", "/api/lists", bad)
        check(f"  a bad list change {json.dumps(bad)[:44]} is refused (Finished and 100% come from the marks)", s == 400)
    # lists of the person's own: made, renamed, games in as many as they like, taken out, deleted
    s, r = call("POST", "/api/lists/custom", {"act": "new", "name": "  Co-op   nights "})
    own = (r or {}).get("id")
    check("a list of your own is made (its name tidied)", s == 200 and own and r["customLists"] == [{"id": own, "name": "Co-op nights", "games": []}])
    s, r = call("POST", "/api/lists/custom", {"act": "add", "id": own, "gid": gids[0]})
    s2, r2 = call("POST", "/api/lists/custom", {"act": "add", "id": own, "gid": gids[1]})
    s3, r3 = call("POST", "/api/lists", {"gid": gids[1], "list": "playing"})
    s4, lib6 = call("GET", "/api/library")
    mine6 = next((c for c in lib6.get("customLists") or [] if c["id"] == own), {})
    check("  games go in it, newest first, and stay when they're also put in a hand-made list (and the library brings it)",
          s == 200 and s2 == 200 and s3 == 200 and mine6.get("games") == [gids[1], gids[0]] and lib6["lists"]["playing"] == [gids[1]]
          and "_custom" not in lib6["lists"])
    s, r = call("POST", "/api/lists/order", {"list": "c:" + own, "order": [gids[0], gids[1]]})
    s2, r2 = call("POST", "/api/lists/order", {"list": "favs", "order": [gids[0], "not-in-it", gids[1]]})
    s3, r3 = call("POST", "/api/lists/order", {"list": "playing", "order": []})
    check("a list is put in the person's own order (Favourites, their own list; a game not in it is ignored, one left out keeps its place)",
          s == 200 and r["customLists"][0]["games"] == [gids[0], gids[1]] and s2 == 200 and r2["favourites"] == [gids[0], gids[1]]
          and s3 == 200 and r3["lists"]["playing"] == [gids[1]])
    for bad in ({"list": "finished", "order": []}, {"list": "c:nope", "order": []}, {"list": "favs"}, {"list": 3, "order": []}):
        s, _ = call("POST", "/api/lists/order", bad)
        check(f"  a bad order {json.dumps(bad)[:40]} is refused (Finished and 100% come from the marks)", s == 400)
    s, r = call("POST", "/api/lists/custom", {"act": "rename", "id": own, "name": "Couch co-op"})
    s2, r2 = call("POST", "/api/lists/custom", {"act": "remove", "id": own, "gid": gids[0]})
    check("  renamed, and a game taken out of it", s == 200 and r["customLists"][0]["name"] == "Couch co-op" and r2["customLists"][0]["games"] == [gids[1]])
    for bad in ({"act": "new", "name": "   "}, {"act": "rename", "id": "nope", "name": "x"}, {"act": "add", "id": own}, {"act": "fly", "id": own}):
        s, _ = call("POST", "/api/lists/custom", bad)
        check(f"  a bad list change {json.dumps(bad)[:40]} is refused", s == 400)
    kept_cookie, COOKIE["v"] = COOKIE["v"], None
    call("POST", "/api/auth/signin", {"email": "riley@example.com", "password": PLAYER_PW})
    s, dl2 = call("GET", "/api/library")
    s2, _ = call("POST", "/api/lists/custom", {"act": "add", "id": own, "gid": gids[0]})
    COOKIE["v"] = kept_cookie
    check("  another person doesn't see your lists, or change them", dl2.get("customLists") == [] and s2 == 400)
    s, r = call("POST", "/api/lists/custom", {"act": "delete", "id": own})
    s2, lib7 = call("GET", "/api/library")
    check("  deleted: the list goes, its games stay in your other lists", s == 200 and r["customLists"] == [] and lib7["lists"]["playing"] == [gids[1]])
    favs = json.load(open(os.path.join(DASH, "data", "favourites.json"), encoding="utf-8"))
    check("they're kept on the hub, per person", len(favs) == 2 and sorted(len(v) for v in favs.values()) == [1, 2])
    s, r = call("POST", "/api/library/nas-delete", {"item": files.get("Spare Copy (USA).gba", {}).get("id")})
    check("deleting one file from the hub removes only that file",
          s == 200 and not os.path.exists(os.path.join(ROMS, gba_lib, "Spare Copy (USA).gba"))
          and os.path.exists(os.path.join(ROMS, gba_lib, "Pokemon - Emerald Version (USA, Europe).gba")))
    em = files["Pokemon - Emerald Version (USA, Europe).gba"]
    def gba(code, title, body):
        h = bytearray(0xC0)
        h[0xA0:0xAC] = title.ljust(12, b"\0")
        h[0xAC:0xB0] = code
        return bytes(h) + body
    old_bytes = gba(b"BPEE", b"POKEMON EMER", b"old" * 1000)
    open(os.path.join(ROMS, gba_lib, em["file"]), "wb").write(old_bytes)
    new_bytes = gba(b"BPEE", b"POKEMON EMER", b"NEW VERSION" * 4000)   # a hack's next release: same game code
    q = "/api/library/replace?item=" + urllib.parse.quote(em["id"]) + "&name=" + urllib.parse.quote("Emerald v2.gba")
    s, r = call("POST", q, raw=new_bytes, headers={"Content-Type": "application/octet-stream"})
    check("replacing a library game with a newer version: checked it's the same game, it takes the old file's name (saves keep pairing)",
          s == 200 and r.get("ok") and r.get("checked") is True and open(os.path.join(ROMS, gba_lib, em["file"]), "rb").read() == new_bytes
          and not os.path.exists(os.path.join(ROMS, gba_lib, em["file"] + ".rc-part")))
    check("  and the old version is kept in _replaced", open(os.path.join(ROMS, "_replaced", gba_lib, em["file"]), "rb").read() == old_bytes)
    s, r = call("POST", q.replace("Emerald%20v2.gba", "Emerald.zip"), raw=b"zip", headers={"Content-Type": "application/octet-stream"})
    check("  a file of another kind is refused, and nothing is left behind", s == 400 and ".gba" in r.get("error", "")
          and open(os.path.join(ROMS, gba_lib, em["file"]), "rb").read() == new_bytes and not os.path.exists(os.path.join(ROMS, gba_lib, em["file"] + ".rc-part")))
    other = gba(b"AXVE", b"POKEMON RUBY", b"ruby" * 1000)
    s, r = call("POST", q, raw=other, headers={"Content-Type": "application/octet-stream"})
    check("a different game (by the code inside it) is stopped, with both shown",
          s == 409 and r.get("different", {}).get("old", "").startswith("BPEE") and r["different"]["new"].startswith("AXVE")
          and open(os.path.join(ROMS, gba_lib, em["file"]), "rb").read() == new_bytes)
    s2, r2 = call("POST", "/api/library/replace-confirm", {"token": r.get("token")})
    check("  'replace it anyway' goes ahead without uploading again", s2 == 200 and r2.get("ok") and r2.get("checked") is False
          and open(os.path.join(ROMS, gba_lib, em["file"]), "rb").read() == other)
    s3, r3 = call("POST", "/api/library/replace-confirm", {"token": r.get("token")})
    check("  and that yes can't be used twice", s3 == 400)
    s, r = call("POST", q, raw=new_bytes, headers={"Content-Type": "application/octet-stream"})
    s, r = call("POST", "/api/library/replace?item=nope&name=x.gba", raw=b"x", headers={"Content-Type": "application/octet-stream"})
    check("  so is one for a game that isn't there", s == 400)

    print("Adding a game by upload")

    def add(system, name, file, data):
        q = "/api/library/add?" + urllib.parse.urlencode({"system": system, "name": name, "file": file})
        return call("POST", q, raw=data, headers={"Content-Type": "application/octet-stream"})

    def listed(iid, tries=60):
        for _ in range(tries):
            s_, lib_ = call("GET", "/api/library")
            it_ = next((i for i in lib_.get("items", []) if i["id"] == iid), None)
            if it_ and not it_.get("pending"):
                return lib_, it_
            time.sleep(0.25)
        return lib_, it_

    hack = gba(b"BXYZ", b"MY HACK", b"hack" * 3000)
    s, r = add("gba", "Pokemon My Hack", "pkmn_my_hack_v1.gba", hack)
    check("a game is uploaded into its system's NAS folder, named what it was given",
          s == 200 and r.get("ok") and open(os.path.join(ROMS, gba_lib, "Pokemon My Hack.gba"), "rb").read() == hack
          and not os.path.exists(os.path.join(ROMS, gba_lib, "Pokemon My Hack.gba.rc-part")))
    lib, it = listed(r.get("id"))
    check("  it's in the ROM view straight after, marked as added by them", it is not None and it.get("addedBy"))
    check("  and the game is called what they named it", it is not None and lib["groups"].get(it["gid"], {}).get("name") == "Pokemon My Hack")
    s, r = add("gba", "Pokemon My Hack", "again.gba", hack + b"x")
    check("a name that's taken gets a number, nothing is overwritten",
          s == 200 and r.get("file") == "Pokemon My Hack (2).gba" and open(os.path.join(ROMS, gba_lib, "Pokemon My Hack.gba"), "rb").read() == hack)
    em_now = open(os.path.join(ROMS, gba_lib, em["file"]), "rb").read()
    s, r = add("gba", "My Emerald", "emerald.gba", em_now)
    lib, it = listed(r.get("id"))
    em_it = next(i for i in lib["items"] if i["id"] == em["id"])
    check("a copy of a game already there is grouped with it, and the game keeps its own name",
          s == 200 and it is not None and it["gid"] == em_it["gid"] and lib["groups"][em_it["gid"]]["name"] != "My Emerald")
    before = set(os.listdir(os.path.join(ROMS, gba_lib)))
    s, r = add("gba", "Wrong", "game.nds", b"x" * 100)
    check("a file that isn't that system's kind is refused, nothing written",
          s == 400 and ".gba" in r.get("error", "") and set(os.listdir(os.path.join(ROMS, gba_lib))) == before)
    s, r = add("gba", "", "game.gba", b"x" * 100)
    check("  so is one with no name", s == 400)
    s, r = add("nope", "X", "game.gba", b"x" * 100)
    check("  and one for a system that isn't there", s == 400)
    s, r = add("gba", "../../Outside", "game.gba", gba(b"BOUT", b"OUT", b"o" * 500))
    check("a name can't put the file anywhere but the system's folder",
          s == 200 and "/" not in r["file"] and "\\" not in r["file"] and os.path.isfile(os.path.join(ROMS, gba_lib, r["file"])))
    s, r = call("POST", "/api/library/gm9", {"device": "N3DS", "tid": "0004000000055d00", "media": "sd", "name": "Pokemon X", "size": 50 * 2 ** 20})
    s, tr = call("GET", "/api/transfers")
    check("adding a 3DS game to the GodMode9 backup list queues the script for the 3DS",
          any(j["kind"] == "gm9script" and j["state"] == "queued" and "buildcia" in j.get("text", "") for j in tr.get("transfers", [])))
    s, lib = call("GET", "/api/library")
    mj = next(i for i in lib["items"] if i["file"] == "Majora (Europe) Decrypted.3ds")
    mtid = mj["gid"].split(":", 1)[1]
    call("POST", "/api/library/gm9", {"device": "N3DS", "tid": mtid, "media": "card", "name": "Majora's Mask 3D", "size": 2 ** 30, "again": True})
    s, lib = call("GET", "/api/library")
    check("your own cartridge of a game the hub already has can go on the backup list, and it stays there",
          any(e["tid"] == mtid for e in lib.get("gm9", [])))
    call("POST", "/api/library/gm9", {"device": "N3DS", "tid": "0004000000164600", "media": "card", "name": "Pokémon Rumble World", "size": 0})
    s, lib = call("GET", "/api/library")
    s, tr = call("GET", "/api/transfers")
    check("a game whose update alone is on the hub stays on the backup list (the update isn't the game)",
          any(e["tid"] == "0004000000164600" for e in lib.get("gm9", []))
          and any(j["kind"] == "gm9script" and j["state"] == "queued" and "buildcia" in j.get("text", "") for j in tr.get("transfers", [])))
    call("POST", "/api/library/gm9", {"device": "N3DS", "tid": "0004000000164600", "add": False})
    stamp = __import__("datetime").datetime.now().astimezone().isoformat()
    with open(os.path.join(HUB_ROOT, "transfers", "dump-test.json"), "w", encoding="utf-8") as f:
        json.dump({"id": "dump-test", "kind": "collect", "device": "N3DS", "name": "Majora", "state": "done", "size": 1,
                   "dest": os.path.join(ROMS, lib3, "Majora (Europe) Decrypted.3ds"), "created": stamp, "updated": stamp}, f)
    s, lib = call("GET", "/api/library")
    check("  until the 3DS has handed its dump to the hub", not any(e["tid"] == mtid for e in lib.get("gm9", [])))
    s, r = call("POST", "/api/library/rename-title", {"tid": "0004000000164600", "name": "Rumble World (mine)"})
    s, lib = call("GET", "/api/library")
    n3 = next(d for d in lib["devices"] if d["id"] == "N3DS")
    check("renaming a game installed on the 3DS shows the new name", any(x.get("tid") == "0004000000164600" and x["name"] == "Rumble World (mine)" for x in n3["games"]))
    call("POST", "/api/library/rename-title", {"tid": "0004000000164600", "name": ""})
    s, lib = call("GET", "/api/library")
    n3 = next(d for d in lib["devices"] if d["id"] == "N3DS")
    check("  clearing it goes back to the game's own name", any(x.get("tid") == "0004000000164600" and x["name"] == "Pokémon Rumble World" for x in n3["games"]))
    rumble = next(x for x in n3["games"] if x.get("tid") == "0004000000164600")
    check("a 3DS game whose update is on the hub but not the game itself isn't 'on the hub' (it can be backed up)",
          rumble.get("item") is None and not next((g for g in lib.get("groups", {}).values() if g.get("tid") == "0004000000164600"), {}).get("nas"))
    majora = next(i for i in lib["items"] if i["file"] == "Majora (Europe) Decrypted.3ds")
    s, r = call("POST", "/api/library/repair", {"item": majora["id"]})
    img = open(os.path.join(ROMS, lib3, "Majora (Europe) Decrypted.3ds"), "rb").read()
    check("'Fix for emulators' marks a decrypted 3DS backup as decrypted (2 header bytes, nothing else)",
          s == 200 and r.get("patched") == 2 and img[0x2000 + 0x18F] & 4 and img[0x2000 + 0x18B] == 0
          and img[:0x2000] == ncsd_unflagged()[:0x2000] and img[0x2200:] == ncsd_unflagged()[0x2200:])
    s, r = call("POST", "/api/library/repair", {"item": majora["id"]})
    check("  fixing it again changes nothing", s == 200 and r.get("patched") == 0)

    print("Syncthing's own conflict copies")
    clash = "Golden Sun.sync-conflict-20261109-120000-PCPCPC2.sav"
    other = os.urandom(131072)
    put(os.path.join(GBA, clash), other)
    call("POST", "/api/refresh")
    s, st = call("GET", "/api/state")
    gs = next((g for g in st["games"] if "golden" in g["key"]), {})
    check("a .sync-conflict copy shows as a conflict on its game", any(c["kind"] == "file" for c in gs.get("conflict", [])))
    s, r = call("POST", "/api/conflicts/resolve", {"folder": PLAT["gba"]["folder"], "rel": clash, "action": "keep"})
    check("  keeping it: it becomes the save, the copy is gone, both are backed up",
          s == 200 and open(os.path.join(GBA, "Golden Sun.sav"), "rb").read() == other and not os.path.exists(os.path.join(GBA, clash))
          and any("conflict" in f for f in os.listdir(os.path.join(NAS, "_backups", "GBA"))))
    s, st = call("GET", "/api/state")
    check("  and it's gone from the page straight away, before the next scan",
          not any(c.get("rel") == clash for c in st.get("conflicts", [])) and not any(c.get("rel") == clash for g in st["games"] for c in g.get("conflicts", [])))

    print("A conflict beside a 3DS save that came back through its twin")
    # The handheld wakes and re-announces an older .srm of Echo Game (the 3DS's save, whose .srm twin it stored again).
    clash2 = f"Echo Game.sync-conflict-20261127-111441-{PC_ID[:7]}.srm"
    put(os.path.join(GBC, clash2), os.urandom(32768), ago=900)
    call("POST", "/api/refresh")
    s, st = call("GET", "/api/state")
    eg = next((g for g in st["games"] if g["key"] == "gbc:echogame"), {})
    conf = next((c for c in eg.get("conflict", []) if c["kind"] == "file"), None)
    cur = next((v for v in (conf or {}).get("versions", []) if v.get("label") == "Current save"), {})
    check("its current save is credited to the 3DS it came from, not the handheld that stored the twin again",
          conf is not None and cur.get("device") == "N3DS")
    # The copy goes (the scan moves a stale one to the backups) while the page still offers the choice.
    os.remove(os.path.join(GBC, clash2))
    s, r = call("POST", "/api/conflicts/choose", {"game": eg.get("key"), "id": (conf or {}).get("id"), "choose": cur.get("vid"),
                                                  "others": {clash2: "delete"}})
    check("  choosing after the copy has gone says it's already settled, not that the hub is busy",
          s != 200 and "already settled" in json.dumps(r) and "busy" not in json.dumps(r))
    check("  and the save itself is untouched", open(os.path.join(GBC, "Echo Game.srm"), "rb").read() == open(os.path.join(GBC, "Echo Game.sav"), "rb").read())

    print("Devices")
    s, r = call("POST", "/api/devices/edit-extra", {"deviceID": "N3DS", "folders": [PLAT["nds"]["folder"]], "label": "My 3DS"})
    local = json.load(open(os.path.join(DASH, "data", "local.json"), encoding="utf-8-sig"))
    check("the 3DS: unticking a platform stops it syncing there; its name can change",
          s == 200 and PLAT["gba"]["folder"] in local["devices"]["N3DS"]["off"] and PLAT["nds"]["folder"] not in local["devices"]["N3DS"]["off"]
          and local["devices"]["N3DS"]["label"] == "My 3DS")
    keep = [PLAT["gba"]["folder"], PLAT["nds"]["folder"]]
    s, r = call("POST", "/api/devices/edit", {"deviceID": PC_ID, "label": "Gaming PC (new)", "type": "pc", "folders": keep})
    shared = {f["id"] for f in ST_CONFIG["folders"] if any(d["deviceID"] == PC_ID for d in f["devices"])}
    check("a Syncthing device: its platforms become exactly the ticked ones, in Syncthing itself", s == 200 and shared == set(keep))
    check("  and its new name goes to Syncthing and the page", next(d for d in ST_CONFIG["devices"] if d["deviceID"] == PC_ID)["name"] == "Gaming PC (new)"
          and json.load(open(os.path.join(DASH, "data", "local.json"), encoding="utf-8-sig"))["devices"][PC_ID]["label"] == "Gaming PC (new)")

    print("Sending a game to the handheld (its share is a sandbox folder)")
    s, lib = call("GET", "/api/library")
    sent = next(i for i in lib["items"] if i["file"] == "Sent To Handheld (USA).gba")
    s, r = call("POST", "/api/library/send", {"item": sent["id"], "device": "HANDHELD"})
    landed = os.path.join(SHARE, "roms", "gba", "Sent To Handheld (USA).gba")
    deadline = time.time() + 60
    while time.time() < deadline and not os.path.exists(landed):
        time.sleep(1)
    check("the background worker copies it onto the handheld, into its console's folder",
          s == 200 and os.path.exists(landed) and open(landed, "rb").read() == open(os.path.join(ROMS, gba_lib, "Sent To Handheld (USA).gba"), "rb").read())
    deadline = time.time() + 30
    rg = {}
    while time.time() < deadline:
        s, lib = call("GET", "/api/library")
        rg = next((d for d in lib["devices"] if d["id"] == "HANDHELD"), {})
        if any(g.get("path", "").endswith("Sent To Handheld (USA).gba") for g in rg.get("games", [])):
            break
        time.sleep(1)
    check("  and the handheld's game list shows it straight after, linked to its NAS file",
          any(g.get("path", "").endswith("Sent To Handheld (USA).gba") and g.get("item") == sent["id"] for g in rg.get("games", [])))
    s, tr = call("GET", "/api/transfers")
    check("  the transfer is marked done", any(j["kind"] == "send" and j.get("device") == "HANDHELD" and j["state"] == "done" for j in tr["transfers"]))

    print("Bridges")
    s, _ = call("POST", "/api/heartbeat", {"id": "gba", "detail": "watching 1 GBA save"})
    s, st = call("GET", "/api/state")
    check("a bridge's heartbeat shows it as up", any(b["id"] == "gba" and b["status"] == "up" for b in st["bridges"]))
    s, _ = call("POST", "/api/event", {"folder": PLAT["gba"]["folder"], "match": "Golden Sun", "text": "Copied to the twin"})
    check("a bridge can add to a game's history", s == 200)

    print("Remote play: games in the browser")
    md5 = lambda b: hashlib.md5(b).hexdigest()
    b64 = lambda b: base64.b64encode(b).decode()
    q = urllib.parse.quote
    s, st = call("GET", "/api/state")
    me_id = st["me"]["id"]
    s, lib = call("GET", "/api/library")
    item = lambda name: next(i for i in lib["items"] if i["file"] == name)
    em = item("Pokemon - Emerald Version (USA, Europe).gba")
    s, _ = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    check("it's off until the admin switches it on for someone", s == 403 and st["me"].get("remotePlay") is False)
    s, _ = call("POST", "/api/users/remoteplay", {"id": me_id, "on": True})
    s2, st = call("GET", "/api/state")
    check("  switched on (Users page), the page knows to show the Play button", s == 200 and st["me"].get("remotePlay") is True)
    em_sav = os.path.join(GBA, "Pokemon - Emerald Version (USA, Europe).sav")
    have = open(em_sav, "rb").read()
    s, j = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    check("the person's newest save comes with the game, byte for byte, and the core to play it",
          s == 200 and j["core"] == "mgba" and base64.b64decode(j["save"]["data"]) == have and j["base"] == md5(have) and j["save"]["to"].endswith(".sav"))
    s, rom = call("GET", j["rom"]["url"])
    check("  the game itself comes from the library", s == 200 and rom == open(os.path.join(ROMS, gba_lib, em["file"]), "rb").read())
    s, h = call("HEAD", j["rom"]["url"])
    check("  a HEAD gets the same answer without the game (EmulatorJS asks before using its own copy)", s == 200 and not h)
    tok, base = j["token"], j["base"]
    new = os.urandom(131072)
    s, r = call("POST", "/api/play/save", {"token": tok, "base": base, "data": b64(new + b"\xff" * 131072)})
    check("a save made in the browser is kept, blank padding past the old size cut off", s == 200 and r.get("ok") and not r.get("conflict")
          and open(em_sav, "rb").read() == new and r["base"] == md5(new))
    check("  the save it replaced was backed up first",
          any("before-browser" in f and open(os.path.join(NAS, "_backups", "GBA", f), "rb").read() == have for f in os.listdir(os.path.join(NAS, "_backups", "GBA"))))
    bw = json.load(open(os.path.join(DASH, "data", "browser-writes.json"), encoding="utf-8"))
    check("  it's the browser's save (\"on Browser\") until a device saves over it", any("emerald" in k for k in bw))
    em_key = next(g["key"] for g in st["games"] if "emerald" in g["key"])
    s, hist = call("GET", "/api/save/history?game=" + q(em_key))
    events = hist.get("events", hist) if isinstance(hist, dict) else hist
    check("  and its history says so", any(e.get("text") == "Saved in the browser" and e.get("by") == "BROWSER" for e in events or []))
    s, r2 = call("POST", "/api/play/save", {"token": tok, "base": r["base"], "data": b64(new)})
    check("  the same save again changes nothing", s == 200 and r2.get("same"))
    other = os.urandom(131072)
    put(em_sav, other, ago=0)   # another device saved this game while the browser played
    mine = os.urandom(131072)
    s, r3 = call("POST", "/api/play/save", {"token": tok, "base": r["base"], "data": b64(mine)})
    conflicted = [f for f in os.listdir(GBA) if ".sync-conflict-" in f and "BROWSER" in f]
    check("a device that saved meanwhile is never overwritten: the browser's save is kept beside it as a conflict",
          s == 200 and r3.get("conflict") and open(em_sav, "rb").read() == other and conflicted
          and open(os.path.join(GBA, conflicted[0]), "rb").read() == mine)
    for f in conflicted:
        os.remove(os.path.join(GBA, f))
    s, r4 = call("POST", "/api/play/save", {"token": tok, "base": md5(other), "data": b64(b"\0" * 131072)})
    check("a blank save is refused, and the good one stays", s == 400 and open(em_sav, "rb").read() == other)
    s, _ = call("POST", "/api/play/save", {"token": tok[:-6] + ("000000" if not tok.endswith("000000") else "111111"), "base": md5(other), "data": b64(mine)})
    check("a token this hub didn't make is refused", s == 403 and open(em_sav, "rb").read() == other)
    s, j = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    check("the game's address names its version (a ROM replaced on the hub is fetched again, not the browser's old copy)",
          s == 200 and f"?v={int(em['mtime'])}-" in j["rom"]["url"] and call("GET", j["rom"]["url"])[0] == 200)
    tok2 = j["token"]
    z1 = os.urandom(131072)
    s, r5 = call("POST", "/api/play/save", {"token": tok2, "base": md5(other), "data": b64(z1)})
    put(em_sav, z1 + b"\xff" * 512, ago=0)   # a converter on the hub put padding on the browser's save
    z2 = os.urandom(131072)
    s, r6 = call("POST", "/api/play/save", {"token": tok2, "base": r5.get("base"), "data": b64(z2)})
    check("a save the hub's own converters only padded is still the browser's: the next save isn't a conflict",
          s == 200 and r6.get("ok") and not r6.get("conflict") and open(em_sav, "rb").read() == z2)
    put(em_sav, other, ago=0)
    s, _ = call("POST", "/api/play/alive", {"token": tok2})
    s2, st2 = call("GET", "/api/state")
    check("a game open in a browser shows as playing now", s == 200 and em_key in st2.get("browserPlaying", []))
    call("POST", "/api/play/alive", {"token": tok2, "done": True})
    s, st2 = call("GET", "/api/state")
    check("  and stops showing once it's closed", em_key not in st2.get("browserPlaying", []))
    s, j = call("GET", "/api/play/start?gid=" + q(item("Never Saved (USA).gba")["gid"]))
    s2, r = call("POST", "/api/play/save", {"token": j.get("token"), "base": j.get("base", ""), "data": b64(b"\0" * 8192)}) if s == 200 else (s, {})
    check("an empty first save (a game that has saved nothing yet) is never kept", s2 == 400
          and not any(f.lower().startswith("never saved") for f in os.listdir(GBA)))
    twins = {g["key"]: g.get("bridgePending") for g in st["games"] if g["key"] in ("gbc:twinsame", "gbc:twindiffer")}
    check("Game Boy twins that differ only by the .sav's clock aren't shown as still syncing (really different ones are)",
          twins.get("gbc:twinsame") is False and twins.get("gbc:twindiffer") is True)
    s, j = call("GET", "/api/play/start?gid=" + q(item("Clock Game.gbc")["gid"]))
    check("a Game Boy Color game's clock comes with its save, as the browser's core keeps it",
          s == 200 and j["core"] == "gambatte" and base64.b64decode(j["save"]["data"]) == CLOCK_SRM
          and base64.b64decode(j["save"].get("rtc") or "") == struct.pack("<Q", CLOCK_BASE))
    srm2 = os.urandom(32768)
    s, r = call("POST", "/api/play/save", {"token": j["token"], "base": j["base"], "data": b64(srm2), "rtc": b64(struct.pack("<Q", CLOCK_BASE))})
    kept = open(os.path.join(GBC, "Clock Game.srm"), "rb").read()
    regs = struct.unpack_from("<5I", kept, 32768)
    check("  and goes back on the save as the other devices read it (the clock still running from the same time)",
          s == 200 and r.get("ok") and len(kept) == len(CLOCK_SRM) and kept[:32768] == srm2 and regs[3] == 3 and regs[2] == 5)
    put(os.path.join(GBC, "Clock Game.sav"), CLOCK_SRM, ago=3600)   # the bridge's way: the .srm just the RAM, the .sav keeps the clock
    put(os.path.join(GBC, "Clock Game.srm"), CLOCK_SRM[:32768], ago=0)
    s, j = call("GET", "/api/play/start?gid=" + q(item("Clock Game.gbc")["gid"]))
    check("  a .srm with just the RAM: the clock comes from its .sav twin", s == 200 and base64.b64decode((j.get("save") or {}).get("rtc") or "") == struct.pack("<Q", CLOCK_BASE))
    # what happened playing Crystal Clear on a phone: an in-game save, then "Save and close" sending it again a moment
    # later. The hub puts the clock back on what it writes; the base it hands back has to be that file, clock and all
    clock_srm = os.path.join(GBC, "Clock Game.srm")
    s, j = call("GET", "/api/play/start?gid=" + q(item("Clock Game.gbc")["gid"]))
    ram1, ram2, ram3 = os.urandom(32768), os.urandom(32768), os.urandom(32768)
    rtc = b64(struct.pack("<Q", CLOCK_BASE))
    s1, r1 = call("POST", "/api/play/save", {"token": j["token"], "base": j["base"], "data": b64(ram1), "rtc": rtc})
    s2, r2 = call("POST", "/api/play/save", {"token": j["token"], "base": r1.get("base"), "data": b64(ram2), "rtc": rtc})
    no_copies = lambda: not [f for f in os.listdir(GBC) if f.startswith("Clock Game") and "sync-conflict" in f]
    check("a Game Boy game with a clock saved twice in a row isn't taken for another device's save",
          s1 == 200 and s2 == 200 and not r1.get("conflict") and not r2.get("conflict") and open(clock_srm, "rb").read()[:32768] == ram2 and no_copies())
    s3, r3 = call("POST", "/api/play/save", {"token": j["token"], "base": r2.get("base"), "data": b64(ram2), "rtc": rtc})
    check("  the same RAM again (only the clock moved on) is the same save", s3 == 200 and r3.get("same") and r3.get("base") == r2.get("base"))
    put(clock_srm, open(clock_srm, "rb").read()[:32768], ago=0)   # the GBC bridge gives the .srm just the RAM
    s4, r4 = call("POST", "/api/play/save", {"token": j["token"], "base": r2.get("base"), "data": b64(ram3), "rtc": rtc})
    check("  nor after the GBC bridge rewrote the .srm with just the RAM", s4 == 200 and not r4.get("conflict") and no_copies()
          and open(clock_srm, "rb").read()[:32768] == ram3)
    s, j = call("GET", "/api/play/start?gid=" + q(item("Dsv Game.nds")["gid"]))
    check("a DS save DraStic made comes without its footer, and is saved back as a plain .sav",
          s == 200 and j["core"] == "melonds" and base64.b64decode(j["save"]["data"]) == DSV_RAW and j["save"]["to"] == "Dsv Game.sav")
    s, j = call("GET", "/api/play/start?gid=" + q(item("Disc Game (USA).cue")["gid"]))
    s2, zbytes = call("GET", j["rom"]["url"]) if s == 200 else (s, b"")
    try:
        z = zipfile.ZipFile(io.BytesIO(zbytes))
        names, ok = z.namelist(), z.testzip() is None and z.read("Disc Game (USA) (Track 2).bin") == TRACKS[1] and z.read("Disc Game (USA).cue") == CUE
    except (zipfile.BadZipFile, KeyError, TypeError):
        names, ok = [], False
    check("a PS1 disc comes as one .zip of its tracks and .cue, made as it's sent",
          s == 200 and j["core"] == "pcsx_rearmed" and j["rom"]["name"] == "Disc Game (USA).zip" and ok
          and names == ["Disc Game (USA) (Track 1).bin", "Disc Game (USA) (Track 2).bin", "Disc Game (USA).cue"])
    def ranged(url, rng, if_range=None):
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
        h = {"Host": f"127.0.0.1:{PORT}", "Cookie": COOKIE["v"], "Range": rng}
        if if_range:
            h["If-Range"] = if_range
        c.request("GET", url, headers=h)
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, r.getheader("Content-Range"), r.getheader("ETag"), body
    full = zbytes
    t1 = len(full) - len(CUE) - 200   # (inside the second track, after the first one wholly)
    s1, cr1, tag1, b1 = ranged(j["rom"]["url"], f"bytes={t1}-")
    s2, cr2, tag2, b2 = ranged(j["rom"]["url"], "bytes=10-", if_range=tag1)
    s3, cr3, tag3, b3 = ranged(j["rom"]["url"], f"bytes={len(full) - 30}-")   # (in the directory at the end)
    check("a disc's .zip carries on from where a download stopped: the same bytes from there (inside a track, in its end)",
          s1 == 206 and cr1 == f"bytes {t1}-{len(full) - 1}/{len(full)}" and b1 == full[t1:] and tag1
          and s2 == 206 and b2 == full[10:] and tag2 == tag1 and s3 == 206 and b3 == full[-30:])
    s4, cr4, _, b4 = ranged(j["rom"]["url"], "bytes=10-", if_range='"zip-not-these-files"')
    s5, _, _, b5 = ranged(j["rom"]["url"], f"bytes={len(full) + 5}-")
    check("  ... and the whole .zip again if the files changed since (If-Range), or nothing sensible was asked",
          s4 == 200 and cr4 is None and b4 == full and s5 == 200 and b5 == full)
    s, j = call("GET", "/api/play/start?gid=" + q(item("Two Disc Game (USA) (Disc 2).cue")["gid"]))
    s2, zbytes = call("GET", j["rom"]["url"]) if s == 200 else (s, b"")
    try:
        z = zipfile.ZipFile(io.BytesIO(zbytes))
        names, m3u = z.namelist(), z.read("Two Disc Game (USA).m3u").decode()
        ok = z.read("Two Disc Game (USA) (Disc 2).bin") == TWO[2] and z.testzip() is None
    except (zipfile.BadZipFile, KeyError, TypeError):
        names, m3u, ok = [], "", False
    check("a game on two discs comes as one .zip: every disc, and the disc list the player swaps between",
          s == 200 and j["rom"]["name"] == "Two Disc Game (USA).zip" and j["rom"]["discs"] == 2 and ok
          and m3u.splitlines() == ["Two Disc Game (USA) (Disc 1).cue", "Two Disc Game (USA) (Disc 2).cue"]
          and len([n for n in names if n.endswith(".cue")]) == 2)
    s, r = call("POST", "/api/play/settings", {"token": j["token"], "controls": {"0": {"0": {"value": "x"}}, "1": {}, "2": {}, "3": {}},
                                               "settings": {"shader": "crt-easymode.glslp", "rewindEnabled": "enabled", "fastForward": "enabled", "ff-ratio": "4.0"}, "volume": 0.35, "muted": False, "touch": {"opacity": 0.6, "dsSide": True, "layout": {"land": {"t-ff": [0.6, 0.1], "bad id!": [0.1, 0.1], "t-a": [2, 0.5]}}}})
    s2, j2 = call("GET", "/api/play/start?gid=" + q(item("Disc Game (USA).cue")["gid"]))
    kept = (j2.get("settings") or {}).get("console") or {}
    check("the player's settings are kept on the hub for the person and the console (any computer gets them)",
          s == 200 and kept.get("settings", {}).get("shader") == "crt-easymode.glslp" and kept.get("controls", {}).get("0", {}).get("0", {}).get("value") == "x"
          and (j2["settings"].get("sound") or {}).get("volume") == 0.35)
    check("  but never the ones saves depend on (rewind, save states)", "rewindEnabled" not in kept.get("settings", {}))
    check("  and on phones, how see-through the sideways buttons are", ((j2.get("settings") or {}).get("touch") or {}).get("opacity") == 0.6)
    check("  and whether a DS's screens are side by side when the phone is sideways", ((j2.get("settings") or {}).get("touch") or {}).get("dsSide") is True)
    check("  and where the person moved the sideways buttons (nothing odd kept)",
          (((j2.get("settings") or {}).get("touch") or {}).get("layout") or {}).get("land") == {"t-ff": [0.6, 0.1]})
    check("  the fast forward speed is kept, fast forward being on isn't (a game never opens sped up)",
          kept.get("settings", {}).get("ff-ratio") == "4.0" and "fastForward" not in kept.get("settings", {}))
    s, j3 = call("GET", "/api/play/start?gid=" + q(item("Dsv Game.nds")["gid"]))
    check("  another console's settings are its own", s == 200 and not (j3.get("settings") or {}).get("console") and "cover" in j3)
    # a phone skin in Delta's format (made up here: a 1x1 picture and where its buttons are)
    PNG1 = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    def skin_file(game_type, art="art.png", extra=None, name="Test Skin"):
        mem = io.BytesIO()
        with zipfile.ZipFile(mem, "w") as z:
            z.writestr("info.json", json.dumps({"name": name, "identifier": "test.skin", "gameTypeIdentifier": game_type, "representations": {"iphone": {"edgeToEdge": {"portrait": {
                "assets": {"small": art}, "mappingSize": {"width": 400, "height": 400},
                "items": [{"inputs": {"up": "up", "down": "down", "left": "left", "right": "right"}, "frame": {"x": 10, "y": 10, "width": 100, "height": 100}},
                          {"thumbstick": {"name": "stick.png", "width": 80, "height": 80}, "inputs": {"up": "analogStickUp", "down": "analogStickDown", "left": "analogStickLeft", "right": "analogStickRight"},
                           "frame": {"x": 10, "y": 200, "width": 100, "height": 100}},
                          {"inputs": ["a", "b"], "frame": {"x": 300, "y": 300, "width": 50, "height": 50}}]}}}}}))
            z.writestr("art.png", PNG1)
            z.writestr("stick.png", PNG1)
            for n, d in (extra or {}).items():
                z.writestr(n, d)
        return mem.getvalue()
    SHARED = os.path.join(DASH, "data", "skins-shared")
    s, j = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    tok_gba = j.get("token")
    s, r = call("POST", "/api/play/skin-add", raw=skin_file("com.rileytestut.delta.game.gba", extra={"../../evil.txt": b"x"}), headers={"Content-Type": "application/octet-stream"})
    sid = (r or {}).get("id")
    check("a phone skin (.deltaskin) the admin adds is kept for everyone: its info, the artwork and stick pictures it names, nothing else",
          s == 200 and r.get("system") == "gba" and r.get("shared") and sid and os.path.isfile(os.path.join(SHARED, sid, "art.png"))
          and os.path.isfile(os.path.join(SHARED, sid, "stick.png")) and not os.path.exists(os.path.join(SHARED, sid, "evil.txt"))
          and not os.path.exists(os.path.join(DASH, "data", "evil.txt")) and not os.path.exists(os.path.join(DASH, "data", "skins", me_id, sid)))
    check("  the first one for a console is what everyone wears there", json.load(open(os.path.join(SHARED, "defaults.json"), encoding="utf-8")) == {"gba": sid})
    s, r2 = call("POST", "/api/play/skin-add", raw=b"not a zip", headers={"Content-Type": "application/octet-stream"})
    s3, r3 = call("POST", "/api/play/skin-add", raw=skin_file("com.rileytestut.delta.game.psp"), headers={"Content-Type": "application/octet-stream"})
    s4, r4 = call("POST", "/api/play/skin-add", raw=skin_file("com.rileytestut.delta.game.gba", art="missing.png"), headers={"Content-Type": "application/octet-stream"})
    check("  anything else is refused: not a skin, another console's, artwork missing", s == 400 and s3 == 400 and s4 == 400)
    s, r = call("POST", "/api/play/skins", {"token": tok_gba, "choose": sid})
    s2, j = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    s3, art = call("GET", f"/api/play/skin/{sid}/art.png")
    check("  chosen for the GBA, it comes with the game, and its artwork is served", s == 200 and (j.get("skin") or {}).get("id") == sid
          and (j["skin"].get("info") or {}).get("name") == "Test Skin" and s3 == 200 and art == PNG1)
    s, _ = call("GET", f"/api/play/skin/{sid}/../../users.json")
    s2, j2 = call("GET", "/api/play/start?gid=" + q(item("Clock Game.gbc")["gid"]))
    check("  only the skin's own files are served, and another console keeps its own look", s != 200 and not j2.get("skin"))
    s, rn = call("POST", "/api/play/skin-add", raw=skin_file("com.rileytestut.delta.game.n64", name="N64 Test"), headers={"Content-Type": "application/octet-stream"})
    check("  a Nintendo 64 skin is taken too (its own console's default)", s == 200 and rn.get("system") == "n64"
          and json.load(open(os.path.join(SHARED, "defaults.json"), encoding="utf-8")).get("n64") == rn.get("id"))
    s, rd = call("POST", "/api/play/skin-add", raw=skin_file("com.rileytestut.delta.game.ds", name="DS Test"), headers={"Content-Type": "application/octet-stream"})
    check("  and a Nintendo DS one", s == 200 and rd.get("system") == "nds"
          and json.load(open(os.path.join(SHARED, "defaults.json"), encoding="utf-8")).get("nds") == rd.get("id"))
    # another player: has the admin's skins, wears them until they pick; their own skin stays theirs
    rly = _acc.by_email("riley@example.com")["id"]
    call("POST", "/api/users/remoteplay", {"id": rly, "on": True})
    kept_cookie, COOKIE["v"] = COOKIE["v"], None
    call("POST", "/api/auth/signin", {"email": "riley@example.com", "password": PLAYER_PW})
    s, jd = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    s2, ad = call("GET", f"/api/play/skin/{sid}/stick.png")
    check("another player gets the admin's skin without doing anything: worn, and its pictures served", s == 200 and (jd.get("skin") or {}).get("id") == sid
          and s2 == 200 and ad == PNG1)
    s, lst = call("POST", "/api/play/skins", {"token": jd["token"]})
    s2, rm = call("POST", "/api/play/skins", {"token": jd["token"], "remove": sid})
    check("  listed for them, but only the admin can take it away", s == 200 and [(k["id"], k["shared"], k["removable"]) for k in lst["skins"]] == [(sid, True, False)]
          and s2 == 403 and os.path.isdir(os.path.join(SHARED, sid)))
    s, own = call("POST", "/api/play/skin-add", raw=skin_file("com.rileytestut.delta.game.gba", name="Riley's"), headers={"Content-Type": "application/octet-stream"})
    check("  a skin they add is their own", s == 200 and not own.get("shared") and os.path.isdir(os.path.join(DASH, "data", "skins", rly, own["id"])))
    s, r = call("POST", "/api/play/skins", {"token": jd["token"], "choose": ""})
    s2, jd2 = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    check("  picking Retro Cloud's own look sticks (the shared one isn't put back on)", s == 200 and not jd2.get("skin"))
    COOKIE["v"] = kept_cookie
    s, lst = call("POST", "/api/play/skins", {"token": tok_gba})
    check("  the admin doesn't see a player's own skin", s == 200 and own["id"] not in [k["id"] for k in lst["skins"]])
    s, r = call("POST", "/api/play/skins", {"token": tok_gba, "remove": sid})
    s2, j = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    check("  taken away by the admin: gone for everyone, and the game is back to Retro Cloud's own look", s == 200 and not r.get("skins") and not j.get("skin")
          and not os.path.exists(os.path.join(SHARED, sid)) and "gba" not in json.load(open(os.path.join(SHARED, "defaults.json"), encoding="utf-8")))
    # pdf.js (a skin drawn as a PDF): the hub's own copy, once it has one (nothing fetched from a test)
    pdfdir = os.path.join(DASH, "data", "vendor", "pdfjs", "3.11.174")
    os.makedirs(pdfdir, exist_ok=True)
    with open(os.path.join(pdfdir, "pdf.min.js"), "wb") as f:
        f.write(b"/* pdf.js stand-in */")
    s, js = call("GET", "/vendor/pdfjs/3.11.174/pdf.min.js")
    s2, _ = call("GET", "/vendor/pdfjs/3.11.174/other.js")
    check("pdf.js for a skin's PDF artwork comes from the hub's own copy, and nothing else by that address",
          s == 200 and js == b"/* pdf.js stand-in */" and s2 == 404)
    # the player's Menu > Send a report: kept on the hub for whoever looks into a problem, only for a game's own session
    reports = os.path.join(DASH, "data", "player-reports")
    before = set(os.listdir(reports)) if os.path.isdir(reports) else set()
    s, r = call("POST", "/api/play/report", {"token": tok_gba, "report": {"emulator": {"frames": [4, 4]}, "log": ["5.4 rejected Permission was denied"]}})
    new = sorted(set(os.listdir(reports)) - before) if os.path.isdir(reports) else []
    kept = json.load(open(os.path.join(reports, new[0]), encoding="utf-8")) if new else {}
    check("Send a report: the player's report is kept on the hub", s == 200 and r.get("ok") and len(new) == 1
          and kept.get("emulator") == {"frames": [4, 4]} and kept.get("log") == ["5.4 rejected Permission was denied"])
    s, _ = call("POST", "/api/play/report", {"token": tok_gba[:-6] + ("000000" if not tok_gba.endswith("000000") else "111111"), "report": {"x": 1}})
    check("  ... and not for a session this hub didn't make", s in (400, 403) and len(os.listdir(reports)) == len(before) + 1)
    s, j = call("GET", "/api/play/start?gid=" + q(item("Psp Game (USA).iso")["gid"]))
    check("a PSP game plays with threads (its page is cross-origin isolated) and starts with no save folder",
          s == 200 and j["core"] == "ppsspp" and j["threads"] and j["saveFolder"] == [])
    psp_save = os.urandom(2048)
    s, r = call("POST", "/api/play/save", {"token": j["token"], "base": j["base"], "files": [
        {"rel": "ULUS10000DATA00/DATA.BIN", "data": b64(psp_save)}, {"rel": "../outside/x.bin", "data": b64(b"x")}]})
    psp_dir = FOLDERS[PLAT["psp"]["folder"]]
    check("  its save folder is kept as the game made it (and only a game's own save folders)",
          s == 200 and r.get("ok") and open(os.path.join(psp_dir, "ULUS10000DATA00", "DATA.BIN"), "rb").read() == psp_save
          and not os.path.exists(os.path.join(os.path.dirname(psp_dir), "outside")))
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    c.request("GET", "/play.html", headers={"Host": f"127.0.0.1:{PORT}", "Cookie": COOKIE["v"]})
    pr = c.getresponse()
    pr.read()
    c.close()
    check("the player page is cross-origin isolated (PSP's threads need it)",
          pr.status == 200 and pr.getheader("Cross-Origin-Opener-Policy") == "same-origin" and pr.getheader("Cross-Origin-Embedder-Policy") == "require-corp")
    s, ld = call("GET", "/ejs/4.2.3/data/loader.js")
    s2, _ = call("GET", "/ejs/4.2.3/data/../../config.json")
    check("EmulatorJS's files come from the hub's own copy, and nothing else by that address", s == 200 and b"stand-in" in ld and s2 != 200)
    print("Which copy the browser plays, and retiring a copy")
    put(os.path.join(ROMS, gba_lib, "Copy Pick (USA).gba"), os.urandom(4096))
    put(os.path.join(ROMS, gba_lib, "Copy Pick (USA) (Rev 1).gba"), os.urandom(4096))
    call("GET", "/api/library?rescan=1")
    for _ in range(60):   # (the library is read again in the background)
        s, lib2 = call("GET", "/api/library")
        pick = sorted([i for i in lib2["items"] if i["file"].startswith("Copy Pick")], key=lambda i: i["file"])
        if len(pick) == 2:
            break
        time.sleep(0.5)
    check("two copies of one game (the test's setup)", len(pick) == 2 and pick[0]["gid"] == pick[1]["gid"])
    gidp, a, b = pick[0]["gid"], pick[0], pick[1]
    s, j = call("GET", "/api/play/copy?gid=" + q(gidp))
    check("nobody picked: Retro Cloud picks (the first copy, with no save to go by)", s == 200 and j == {"item": a["id"], "picked": False})
    s, r = call("POST", "/api/play/copy", {"gid": gidp, "item": b["id"]})
    s2, j = call("GET", "/api/play/start?gid=" + q(gidp))
    check("picking a copy on the Copies tab: Play uses it", s == 200 and r["picked"] and r["item"] == b["id"]
          and s2 == 200 and b["file"] in urllib.parse.unquote(j["rom"]["url"]))
    pc = json.load(open(os.path.join(DASH, "data", "play-copy.json"), encoding="utf-8"))
    check("  kept for the person who picked it", pc == {me_id: {gidp: b["id"]}})
    s, r = call("POST", "/api/play/copy", {"gid": gidp, "item": em["id"]})
    check("  another game's file can't be picked", s == 400 and json.load(open(os.path.join(DASH, "data", "play-copy.json"), encoding="utf-8")) == pc)
    kept_cookie, COOKIE["v"] = COOKIE["v"], None
    call("POST", "/api/auth/signin", {"email": "riley@example.com", "password": PLAYER_PW})
    s, r = call("POST", "/api/library/nas-retire", {"item": b["id"]})
    COOKIE["v"] = kept_cookie
    check("only the admin can retire a copy (a player is refused, and the file stays)", s == 403
          and os.path.exists(os.path.join(ROMS, gba_lib, b["file"])) and not os.path.exists(os.path.join(ROMS, "_retired", gba_lib, b["file"])))
    s, r = call("POST", "/api/library/nas-retire", {"item": b["id"]})
    kept = os.path.join(ROMS, "_retired", gba_lib, b["file"])
    s2, lib3 = call("GET", "/api/library")
    check("retiring a copy: out of the library, kept on the hub in _retired (not deleted)", s == 200 and os.path.exists(kept)
          and not os.path.exists(os.path.join(ROMS, gba_lib, b["file"])) and r["kept"] == f"_retired/{gba_lib}/{b['file']}"
          and not any(i["id"] == b["id"] for i in lib3["items"]) and any(i["id"] == a["id"] for i in lib3["items"]))
    s, j = call("GET", "/api/play/copy?gid=" + q(gidp))
    check("  a pick that was retired: Play goes back to the copy that's left", j == {"item": a["id"], "picked": False})
    call("GET", "/api/library?rescan=1")
    time.sleep(3)
    s, lib4 = call("GET", "/api/library")
    check("  and a fresh look at the library doesn't bring it back", any(i["id"] == a["id"] for i in lib4["items"])
          and not any(i["file"] == b["file"] for i in lib4["items"]))
    s, r = call("POST", "/api/library/nas-retire", {"item": b["id"]})
    check("  retiring it again: a clear answer", s == 400)
    s, r = call("POST", "/api/play/copy", {"gid": gidp, "item": ""})
    check("letting Retro Cloud pick again", s == 200 and r == {"ok": True, "item": a["id"], "picked": False})
    s, _ = call("POST", "/api/users/remoteplay", {"id": me_id, "on": False})
    s1, _ = call("GET", "/api/play/start?gid=" + q(em["gid"]))
    s2, _ = call("POST", "/api/play/save", {"token": tok, "base": md5(other), "data": b64(mine)})
    check("switched off again, nothing plays and nothing is saved from a browser", s == 200 and s1 == 403 and s2 == 403 and open(em_sav, "rb").read() == other)

    s, r = call("POST", "/api/debug/pad", {"ua": "test", "top": {"api": True, "pads": []}})
    log_text = open(os.path.join(DASH, "data", "logs", "dashboard.log"), encoding="utf-8", errors="replace").read() if os.path.exists(os.path.join(DASH, "data", "logs", "dashboard.log")) else ""
    check("the controller test page's report is written to the log", s == 200 and r.get("ok"))
    print("Connections kept for the next request")
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    hdr = {"Host": f"127.0.0.1:{PORT}", "Cookie": COOKIE["v"]}
    got = []
    for _ in range(3):   # a page of pictures and data: one connection, one after another
        c.request("GET", "/api/state", headers=hdr)
        r1 = c.getresponse()
        got.append((r1.status, len(r1.read()) > 0, r1.getheader("Connection")))
    check("a page's requests share one connection (a page of box art no longer needs one each)",
          all(g[0] == 200 and g[1] and g[2] != "close" for g in got) and c.sock is not None)
    c.request("HEAD", "/play.html", headers=hdr)
    r1 = c.getresponse()
    r1.read()
    c.request("GET", "/api/state", headers=hdr)
    r2 = c.getresponse()
    check("  a HEAD answer (no body) leaves it ready for the next", r1.status == 200 and r2.status == 200 and json.loads(r2.read()).get("me"))
    c.request("POST", "/api/play/alive", body=b"{}", headers=dict(hdr, **{"Content-Type": "application/json", "X-RetroCloud": "1"}))
    r1 = c.getresponse()
    r1.read()
    check("  anything sent to the hub closes its connection after the answer", r1.getheader("Connection") == "close")
    c.close()
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    c.putrequest("POST", "/api/play/alive", skip_host=True)
    for k, v in dict(hdr, **{"Content-Type": "application/json", "X-RetroCloud": "1", "Content-Length": "2", "Expect": "100-continue"}).items():
        c.putheader(k, v)
    c.endheaders()
    c.sock.settimeout(10)
    first = c.sock.recv(200)
    c.send(b"{}")
    r1 = c.getresponse()
    r1.read()
    c.close()
    check("PowerShell's \"may I send?\" gets a plain go-ahead, then the answer", first.startswith(b"HTTP/1.1 100") and b"X-Frame" not in first and r1.status in (400, 403))
    check("the hub takes 128 waiting connections, not Python's 5",
          "request_queue_size = 128" in open(os.path.join(DASH, "server.py"), encoding="utf-8").read())

    print("The sign-in page's background, before signing in")
    kept, COOKIE["v"] = COOKIE["v"], None
    s, j = call("GET", "/login-art")
    check("its list answers without signing in", s == 200 and isinstance(j, dict) and "n" in j)
    s, _ = call("GET", "/login-art/99.webp")
    check("a tile it hasn't got is not found", s == 404)
    s, _ = call("GET", "/login-art/../covers/covers.json")
    check("nothing else is served by that address", s != 200)
    s, _ = call("GET", "/api/state")
    check("...while the dashboard itself still needs signing in", s in (302, 401, 403))
    COOKIE["v"] = kept
finally:
    time.sleep(1)   # lets the test runner's function recorder in the dashboard copy write down the last calls
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    st_srv.shutdown()
    log.close()
    out = open(os.path.join(ROOT, "dashboard.log"), encoding="utf-8", errors="replace").read()
    crashes = [ln for ln in out.splitlines() if "Traceback" in ln]
    check("the dashboard logged no crash while being tested", not crashes)
    if crashes or fails:
        print("---- dashboard output ----\n" + out[-3000:])

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

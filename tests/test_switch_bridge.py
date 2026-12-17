"""Sandbox test for the Switch bridge (Ryujinx <-> Eden): temp folders stand in for the hub, a local web server for the
dashboard and Syncthing. The Ryujinx save folders carry ExtraData laid out as Ryujinx writes it (checked against the
real files: title ID at 0, user ID at 8, type at 0x20).

    python tests/test_switch_bridge.py
"""
import importlib
import io
import json
import os
import random
import shutil
import struct
import sys
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="rc-switch-test-")
NAS = os.path.join(ROOT, "CloudSaves")
RYU, EDEN = os.path.join(NAS, "Switch (Ryujinx)"), os.path.join(NAS, "Switch (Eden)")
RLY = os.path.join(ROOT, "CloudSaves-Users", "riley")
DRYU, DEDEN = os.path.join(RLY, "Switch (Ryujinx)"), os.path.join(RLY, "Switch (Eden)")
SPACES = os.path.join(ROOT, "spaces.json")
for d in (RYU, EDEN, DRYU, DEDEN):
    os.makedirs(d)
with open(SPACES, "w", encoding="utf-8") as f:
    json.dump({"spaces": [{"id": "riley", "root": RLY, "suffix": "@riley"}]}, f)

POSTS = []   # (path, body) the bridge sent to the dashboard and to Syncthing
FOLDER_STATE = {}   # Syncthing folder id -> the state /rest/db/status answers (idle when not set)


class Stub(BaseHTTPRequestHandler):
    def do_GET(self):
        fid = self.path.split("folder=")[-1] if self.path.startswith("/rest/db/status") else None
        body = json.dumps({"state": FOLDER_STATE.get(fid, "idle")}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        POSTS.append((self.path, json.loads(body) if body else None, self.headers.get("X-API-Key")))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
threading.Thread(target=stub.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{stub.server_address[1]}"
STCFG = os.path.join(ROOT, "config.xml")
with open(STCFG, "w", encoding="utf-8") as f:
    f.write("<configuration><gui><apikey>testkey</apikey></gui></configuration>")

os.environ.update(RCSW_NAS=NAS, RCSW_STATE=os.path.join(ROOT, "state.json"), RCSW_LOG=os.path.join(ROOT, "log.txt"),
                  RCSW_DASHBOARD=URL, RCSW_SPACES=SPACES, RCSW_SYNCTHING=URL, RCSW_SYNCTHING_CONFIG=STCFG,
                  RCSW_ONCE="1", RCSW_MISSING="0")
sys.path.insert(0, os.path.join(REPO, "bridges", "hub"))
bridge = importlib.import_module("switch_eden_bridge")

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def rnd(n, seed):
    r = random.Random(seed)
    return bytes(r.getrandbits(8) for _ in range(n))


def save(seed):
    """A Switch save: a couple of files, one in a sub-folder."""
    return {"SaveData.bin": rnd(3000, seed), "Backup.bin": rnd(500, seed + 1000), "sub/slot1.dat": rnd(200, seed + 2000)}


def put_tree(d, files, mins_ago=30):
    os.makedirs(d, exist_ok=True)
    for rel, b in files.items():
        p = os.path.join(d, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b)
        t = time.time() - mins_ago * 60
        os.utime(p, (t, t))


def clear_tree(d):
    for root, _, names in os.walk(d):
        for n in names:
            os.remove(os.path.join(root, n))


def tree(d):
    out = {}
    for root, _, names in os.walk(d) if os.path.isdir(d) else []:
        for n in names:
            out[os.path.relpath(os.path.join(root, n), d).replace("\\", "/")] = open(os.path.join(root, n), "rb").read()
    return out


RYU_USER = b"\x01" + b"\0" * 15   # Ryujinx's own default user, as its ExtraData has it


def extra(tid, typ, user=RYU_USER):
    b = bytearray(512)
    struct.pack_into("<Q", b, 0, int(tid, 16))
    b[8:24] = user if typ == 1 else b"\0" * 16
    b[0x20] = typ
    struct.pack_into("<Q", b, 0x40, int(tid, 16) if typ != 2 else 0x010000000000000C)   # owner, as the real files have it
    return bytes(b)


def ryu_folder(root, idx, tid, typ, files=None, user=RYU_USER):
    d = os.path.join(root, "save", idx)
    os.makedirs(d, exist_ok=True)
    for n in ("ExtraData0", "ExtraData1"):
        with open(os.path.join(d, n), "wb") as f:
            f.write(extra(tid, typ, user))
    open(os.path.join(d, ".lock"), "wb").close()
    for sub in ("0", "1"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
        if files:
            put_tree(os.path.join(d, sub), files)
    old = time.time() - 3600
    for n in ("ExtraData0", "ExtraData1", ".lock"):
        os.utime(os.path.join(d, n), (old, old))
    return d


def stamp_of(d):
    return {n: (open(os.path.join(d, n), "rb").read(), os.path.getmtime(os.path.join(d, n))) for n in ("ExtraData0", "ExtraData1", ".lock")}


def eden(root, player, tid):
    return os.path.join(root, "user", "save", "0000000000000000", player, tid)


def run(times=1):
    for i in range(times):
        bridge.main()


def state():
    return json.load(open(os.path.join(ROOT, "state.json"), encoding="utf-8"))


def backups(root, tag):
    d = os.path.join(root, "_backups", "Switch")
    return [os.path.join(d, n) for n in sorted(os.listdir(d)) if tag in n] if os.path.isdir(d) else []


def unzip(p):
    with zipfile.ZipFile(io.BytesIO(open(p, "rb").read())) as z:
        return {n: z.read(n) for n in z.namelist()}


def logged(text):
    return text in open(os.path.join(ROOT, "log.txt"), encoding="utf-8").read()


SWORD, MK8, ZELDA, ODYSSEY, SYSTEM = "0100ABF008968000", "0100152000022000", "01007EF00011E000", "0100000000010000", "010000000000100D"
P = "A1B2C3D4E5F60718293A4B5C6D7E8F90"   # the person's Eden player
Q = "0F0E0D0C0B0A09080706050403020100"   # another, barely used Eden player
ZERO = "0" * 32

print("Switch bridge (Ryujinx <-> Eden)")
check("ExtraData offsets as found in the real Ryujinx files: title ID at 0 (LE), user at 8, type at 0x20",
      bridge.read_extra(ryu_folder(os.path.join(ROOT, "probe"), "0000000000000001", SWORD, 1)) == (SWORD, RYU_USER.hex(), 1))

S1, S2, S3, S4, S5, E1, D1, S6, S7, S8 = (save(s) for s in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10))
ryu_folder(RYU, "0000000000000001", SYSTEM, 1, save(50))          # the HOME Menu's data: not a game
sword = ryu_folder(RYU, "0000000000000002", SWORD, 1, S1)
ryu_folder(RYU, "0000000000000003", SWORD, 2, save(51))           # BCAT data: not a save
mk8 = ryu_folder(RYU, "0000000000000004", MK8, 1)                 # made by Ryujinx when the game first started, never saved
mk8dev = ryu_folder(RYU, "0000000000000005", MK8, 3, D1)          # the game's device save
ryu_folder(RYU, "0000000000000006", ODYSSEY, 1, save(52))
ryu_folder(RYU, "0000000000000007", ODYSSEY, 1, save(53))         # two folders for one save
mk8_extra = stamp_of(mk8)
put_tree(eden(EDEN, P, MK8), E1)
put_tree(eden(EDEN, P, ZELDA), save(60))                          # played on Eden only
put_tree(eden(EDEN, Q, "0100AAAA00000000"), save(61))
run()
check("first pass: a save one side lacks isn't copied yet (the hub can briefly hide files)",
      not tree(os.path.join(mk8, "0")) and not os.path.exists(eden(EDEN, P, SWORD)))
run()
check("Eden-only save -> copied into Ryujinx's existing folder, committed copy (0/)", tree(os.path.join(mk8, "0")) == E1)
check("  ... and the working copy (1/)", tree(os.path.join(mk8, "1")) == E1)
check("  ExtraData and .lock left exactly as they were", stamp_of(mk8) == mk8_extra)
check("Ryujinx-only save -> copied to the person's Eden player (the one with the most saves)",
      tree(eden(EDEN, P, SWORD)) == S1 and not os.path.exists(eden(EDEN, Q, SWORD)))
check("Ryujinx device save -> Eden's all-zero player", tree(eden(EDEN, ZERO, MK8)) == D1)
check("system data and BCAT folders are left alone", not os.path.exists(eden(EDEN, P, SYSTEM)) and not os.path.exists(eden(EDEN, ZERO, SWORD)))
check("Eden save of a game Ryujinx never started -> nothing made on the PC side",
      sorted(os.listdir(os.path.join(RYU, "save"))) == [f"{i:016x}" for i in range(1, 8)])
check("  ... it's recorded as waiting for the game to be started on the PC", "start the game once on the PC" in (state().get(ZELDA) or {}).get("waiting", ""))
check("two Ryujinx folders for one save -> waiting, neither touched, nothing sent to Eden",
      "two save folders" in (state().get(ODYSSEY) or {}).get("waiting", "") and not os.path.exists(eden(EDEN, P, ODYSSEY)))
check("nothing was backed up: nothing had been overwritten", not backups(NAS, "~"))
ev = [b for p, b, _ in POSTS if p == "/api/event"]
check("dashboard told: the Ryujinx copy's history (its numbered folder)",
      any(b["folder"] == "switch-ryujinx" and b["match"] == "save/0000000000000004/" and b["kind"] == "bridge" for b in ev))
check("  and the Eden copy's (its title folder)",
      any(b["folder"] == "switch-eden" and b["match"] == f"user/save/0000000000000000/{P}/{SWORD}".lower() for b in ev))
check("heartbeat sent as the switch-eden bridge", any(p == "/api/heartbeat" and b["id"] == "switch-eden" for p, b, _ in POSTS))
check("Syncthing asked to rescan both folders (with its API key)",
      {p for p, _, k in POSTS if p.startswith("/rest/db/scan") and k == "testkey"} >= {"/rest/db/scan?folder=switch-eden", "/rest/db/scan?folder=switch-ryujinx"})
check("state keys: the admin's have no prefix", SWORD in state() and f"{MK8}/device" in state())

put_tree(os.path.join(sword, "1"), S2, 0.5); put_tree(os.path.join(sword, "0"), S2, 0.5); run()
check("Ryujinx saved -> Eden updated", tree(eden(EDEN, P, SWORD)) == S2)
bk = backups(NAS, f"{SWORD}~")
check("  the Eden save it replaced was zipped into _backups\\Switch first",
      len(bk) == 1 and "eden-replaced" in bk[0] and unzip(bk[0]) == S1)

clear_tree(eden(EDEN, P, SWORD)); put_tree(eden(EDEN, P, SWORD), S3, 0.4); run()
check("Eden saved -> Ryujinx 0/ and 1/ updated", tree(os.path.join(sword, "0")) == S3 and tree(os.path.join(sword, "1")) == S3)
bk = backups(NAS, "ryujinx-replaced")
check("  the Ryujinx save it replaced was backed up first", len(bk) == 1 and unzip(bk[0]) == S2)
check("  ExtraData still untouched", bridge.read_extra(sword) == (SWORD, RYU_USER.hex(), 1))

clear_tree(os.path.join(sword, "0")); put_tree(os.path.join(sword, "0"), S2, 0.3); run()
check("Ryujinx goes back to the save we moved past (a stale write-back) -> refused, Eden keeps the newest",
      tree(eden(EDEN, P, SWORD)) == S3)
check("  ... and the newest goes back over the stale copy", tree(os.path.join(sword, "0")) == S3 and tree(os.path.join(sword, "1")) == S3)
check("  the stale copy was backed up all the same", any(unzip(b) == S2 for b in backups(NAS, "ryujinx-stale")))

put_tree(os.path.join(sword, "0"), S4, 0.2); put_tree(os.path.join(sword, "1"), S4, 0.2)
clear_tree(eden(EDEN, P, SWORD)); put_tree(eden(EDEN, P, SWORD), S5, 0.2)
nbk = len([b for b in backups(NAS, "~") if "-player-" not in b])
run(2)
held = [n for n in os.listdir(os.path.join(NAS, "_conflicts", "held")) if n.endswith(".json")]
rec = json.load(open(os.path.join(NAS, "_conflicts", "held", held[0]), encoding="utf-8")) if held else {}
check("both changed -> held: nothing overwritten on either side", tree(os.path.join(sword, "0")) == S4 and tree(eden(EDEN, P, SWORD)) == S5)
check("  a held record for the dashboard, in the bridge's name", len(held) == 1 and held[0].startswith("switch-eden-")
      and rec.get("bridge") == "switch-eden" and rec.get("folder") == "switch-eden" and rec.get("key") == SWORD)
check("  both versions are whole folders with a kept zip of each",
      [v["vid"] for v in rec.get("versions", [])] == ["ryujinx", "eden"] and all(v["dir"] for v in rec["versions"])
      and unzip(os.path.join(NAS, "_conflicts", "held", rec["versions"][0]["copy"])) == S4
      and unzip(os.path.join(NAS, "_conflicts", "held", rec["versions"][1]["copy"])) == S5)
check("  nothing backed up (nothing was replaced; the other Eden player's copy is its own matter)",
      len([b for b in backups(NAS, "~") if "-player-" not in b]) == nbk)
check("  the PC's working copy wasn't touched either", tree(os.path.join(sword, "1")) == S4)

# The dashboard shows it and the user picks the Eden save: the dashboard's own code, against the same folders.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402
real_urlopen = bridge.urllib.request.urlopen
server = _sandbox.load_server(ROOT)
bridge.urllib.request.urlopen = real_urlopen   # the sandbox turns off the internet for the dashboard; the bridge still posts to the stand-in
real = server.load_json(os.path.join(REPO, "dashboard", "config.json"), {})
server.CFG.base = {"nasRoot": NAS.replace("\\", "/"), "backupRoot": os.path.join(NAS, "_backups").replace("\\", "/"), "backupRetentionDays": 2,
                   "bridges": [b for b in real["bridges"] if b["id"] == "switch-eden"],
                   "platforms": [p for p in real["platforms"] if p["id"] in ("switch", "switch-eden")]}
server.CFG.local = {}
server.folder_path = lambda fid: {"switch-eden": EDEN, "switch-ryujinx": RYU}[fid].replace("\\", "/")
server.scan = lambda fid: None
server.refresh_now = lambda: None
plat = next(p for p in server.plats() if p["id"] == "switch-eden")
rels = sorted(rel for rel in (f"user/save/0000000000000000/{P}/{SWORD}/{k}" for k in S5))
m = server.re.match(plat["files"][0]["re"], rels[0])
key, name = server.resolve_game(plat, plat["files"][0], m, rels[0], EDEN)
check("dashboard names an Eden save by its title ID (like the Ryujinx ones)", key == SWORD.lower() and name)
check("  Eden's system data is listed apart like Ryujinx's, and its saves count as multi-file for the bad-save guard",
      server.save_role(plat, SYSTEM.lower(), "x") == "app" and server.save_role(plat, SWORD.lower(), "y") == "game"
      and any(r.get("resolver") in server.GUARD_MULTI for r in plat["files"]))
g = {"key": f"switch-eden:{key}", "platform": "switch-eden", "name": name, "conflicts": [], "owner": server.admin_id(),
     "files": [{"rel": r, "devices": [], "by": None, "modified": "2026-12-01T10:00:00+00:00", "size": 1} for r in rels],
     "latest": {"by": None, "modified": "2026-12-01T10:00:00+00:00"}, "deviceStatus": {}}
server.attach_conflicts_and_slots([g], [{"id": "switch-eden", "folder": "switch-eden", "path": EDEN.replace("\\", "/")}], set())
server.STATE.snapshot = {"games": [g]}
c = (g.get("conflict") or [{}])[0]
check("  and shows the held conflict on that game, both versions", c.get("kind") == "held" and len(c.get("versions", [])) == 2)
server.choose_conflict({"game": g["key"], "id": c["id"], "choose": "eden", "others": {"ryujinx": "delete"}})
check("  choosing Eden: record gone, choice marked for this bridge",
      not [n for n in os.listdir(os.path.join(NAS, "_conflicts", "held")) if n.endswith(".json")]
      and os.listdir(os.path.join(NAS, "_conflicts", "chosen", "switch-eden")))
run()
check("the bridge carries the choice to Ryujinx (0/ and 1/)", tree(os.path.join(sword, "0")) == S5 and tree(os.path.join(sword, "1")) == S5)
check("  the Ryujinx save it replaced was backed up", any(unzip(b) == S4 for b in backups(NAS, "ryujinx-chosen")))
check("  the choice marker and held zips are cleared once both match",
      not os.listdir(os.path.join(NAS, "_conflicts", "chosen", "switch-eden")) and not os.listdir(os.path.join(NAS, "_conflicts", "held"))
      and not state()[SWORD].get("held"))

print("  -- Riley's space")
dsword = ryu_folder(DRYU, "0000000000000001", SWORD, 1, save(80))
os.makedirs(os.path.join(DEDEN, ".stfolder"))
run(2)
check("Riley has no Eden player folder yet -> waiting, nothing made in his Eden folder",
      "no player folder" in (state().get(f"riley|{SWORD}") or {}).get("waiting", "")
      and os.listdir(DEDEN) == [".stfolder"])
DP = "11112222333344445555666677778888"
put_tree(eden(DEDEN, DP, ZELDA), save(81))
run(2)
check("once his Eden has a player: his Ryujinx save goes to his Eden", tree(eden(DEDEN, DP, SWORD)) == save(80))
check("  the admin's same game is untouched on both sides", tree(eden(EDEN, P, SWORD)) == S5 and tree(os.path.join(sword, "0")) == S5)
check("  and the admin's save never reached Riley's folders", tree(os.path.join(dsword, "0")) == save(80))
check("  his pairs are remembered under 'riley|'", f"riley|{SWORD}" in state() and f"riley|{ZELDA}" in state())
print("  -- a second Eden device (its own random player), for Riley")
KIRBY_TID = "01004D300C5AE000"
DN = "99990000AAAA1111BBBB2222CCCC3333"
os.makedirs(eden(DEDEN, DN, SWORD))   # Eden makes an empty folder when the game starts and finds no save
run(2)
check("his new device's player gets his saves (an empty folder counts as none)",
      tree(eden(DEDEN, DN, SWORD)) == save(80) and tree(eden(DEDEN, DN, ZELDA)) == save(81))
check("  his main player stays the one he had", state()["_main_player"].get("riley") == DP)
check("  nothing of the admin's reached his new player", tree(eden(DEDEN, DN, SWORD)) != S5)
clear_tree(eden(DEDEN, DN, ZELDA)); put_tree(eden(DEDEN, DN, ZELDA), save(85), 0.2)
run(2)
dheld_dir = os.path.join(RLY, "_conflicts", "held")
def dheld(tid):
    return [json.load(open(os.path.join(dheld_dir, n), encoding="utf-8")) for n in (os.listdir(dheld_dir) if os.path.isdir(dheld_dir) else [])
            if n.endswith(".json") and json.load(open(os.path.join(dheld_dir, n), encoding="utf-8")).get("key", "").startswith(f"riley|{tid}@")]
check("a save changed on the new device never goes over his main save by itself (it could be a new game starting over it)",
      tree(eden(DEDEN, DP, ZELDA)) == save(81))
hz = dheld(ZELDA)
check("  it's held for him to choose on the dashboard: both versions, pointing at his main save's folder",
      len(hz) == 1 and [v["vid"] for v in hz[0]["versions"]] == ["main", "player"] and all(v["path"] == eden(DEDEN, DP, ZELDA) for v in hz[0]["versions"])
      and hz[0]["folder"] == "switch-eden@riley")
clear_tree(eden(DEDEN, DP, ZELDA)); put_tree(eden(DEDEN, DP, ZELDA), save(86), 0.2)
clear_tree(eden(DEDEN, DN, ZELDA)); put_tree(eden(DEDEN, DN, ZELDA), save(87), 0.2)
run(2)
check("both of his players changed the same game -> neither overwritten, still held", tree(eden(DEDEN, DP, ZELDA)) == save(86)
      and tree(eden(DEDEN, DN, ZELDA)) == save(87) and len(dheld(ZELDA)) == 1)
# he picks the new device's version on the dashboard: it's written into his main save with a 'chosen' marker
sp_d = bridge.space("riley", RLY)
clear_tree(eden(DEDEN, DP, ZELDA)); put_tree(eden(DEDEN, DP, ZELDA), save(87), 0.2)
os.makedirs(os.path.dirname(bridge.chosen_file(sp_d, eden(DEDEN, DP, ZELDA))), exist_ok=True)
with open(bridge.chosen_file(sp_d, eden(DEDEN, DP, ZELDA)), "w") as f:
    json.dump({"md5": bridge.set_hash(save(87))}, f)
run(2)
check("  once chosen: both of his Eden players hold that save and the held conflict is gone",
      tree(eden(DEDEN, DP, ZELDA)) == save(87) and tree(eden(DEDEN, DN, ZELDA)) == save(87) and not dheld(ZELDA))
os.makedirs(eden(DEDEN, DN, KIRBY_TID), exist_ok=True)
put_tree(eden(DEDEN, DN, KIRBY_TID), save(88), 0.2)
run(3)
check("a game only played on his new device (nothing of his to overwrite) -> his main save gets it",
      tree(eden(DEDEN, DP, KIRBY_TID)) == save(88))
check("the admin's players were never mixed with his", state()["_main_player"].get("admin") in (P, Q)
      and not any(k.startswith("riley|") and k.endswith(P) for k in state()))
check("  his events go to his own folders",
      any(b["folder"] == "switch-eden@riley" for p, b, _ in POSTS if p == "/api/event")
      and not any(b["folder"] == "switch-eden@riley" and P.lower() in b["match"] for p, b, _ in POSTS if p == "/api/event"))
put_tree(os.path.join(dsword, "0"), save(82), 0.2); put_tree(eden(DEDEN, DP, SWORD), save(83), 0.2)
run()
dheld = os.path.join(RLY, "_conflicts", "held")
check("his conflict is held in his own _conflicts, not the admin's",
      os.path.isdir(dheld) and any(n.endswith(".json") for n in os.listdir(dheld))
      and not [n for n in os.listdir(os.path.join(NAS, "_conflicts", "held")) if n.endswith(".json")]
      and json.load(open(os.path.join(dheld, next(n for n in os.listdir(dheld) if n.endswith(".json"))), encoding="utf-8"))["folder"] == "switch-eden@riley")
ryu_folder(DRYU, "0000000000000002", MK8, 1, save(84))   # would go to his Eden, were his folders being looked after
with open(SPACES, "w", encoding="utf-8") as f:
    f.write("{ not json")
before = tree(RLY)
run(2)
check("a broken spaces.json -> the admin's saves only: Riley's folders untouched", tree(RLY) == before)

print("  -- when the hub can't be read")
real_listdir, real_scandir = os.listdir, os.scandir


def offline(p="."):   # the share dropping out: the Eden folder can't be listed at all
    if os.path.normcase(str(p)).startswith(os.path.normcase(EDEN)):
        raise OSError(64, "The specified network name is no longer available")
    return real_listdir(p)


put_tree(os.path.join(sword, "0"), S6, 0.1); put_tree(os.path.join(sword, "1"), S6, 0.1)
st_before, eden_before = state()[SWORD], tree(EDEN)
os.listdir = offline
run(2)
os.listdir = real_listdir
check("Eden folder unreadable -> nothing done (not taken for 'empty')", tree(EDEN) == eden_before and state()[SWORD]["base"] == st_before["base"])
check("  and it says so", logged("can't read"))
os.rename(EDEN, EDEN + "-away")
run(2)
check("Eden folder gone while the hub answers (not set up) -> nothing made, nothing done",
      not os.path.exists(EDEN) and state()[SWORD]["base"] == st_before["base"])
os.rename(EDEN + "-away", EDEN)


def flaky(p="."):
    if os.path.normcase(str(p)).startswith(os.path.normcase(eden(EDEN, P, SWORD))):
        raise PermissionError("the network name is no longer available")
    return real_scandir(p)


os.scandir = flaky
run(2)
os.scandir = real_scandir
check("a save folder that can't be listed part-way -> that game is left alone", tree(eden(EDEN, P, SWORD)) == S5)
check("  and logged", logged("left alone this pass"))
run()
check("once it can be read again, the Ryujinx save goes over as usual", tree(eden(EDEN, P, SWORD)) == S6)

print("  -- settling, layouts")
put_tree(os.path.join(sword, "0"), S7, 0); put_tree(os.path.join(sword, "1"), S7, 0)
run()
check("a save written in the last 3 s is left until it settles", tree(eden(EDEN, P, SWORD)) == S6)
time.sleep(3.2)
run()
check("  then copied", tree(eden(EDEN, P, SWORD)) == S7)
os.makedirs(os.path.join(sword, "_"))
put_tree(os.path.join(sword, "0"), S8, 0.1)
run()
check("Ryujinx part-way through saving (its '_' folder) -> left alone", tree(eden(EDEN, P, SWORD)) == S7)
os.rmdir(os.path.join(sword, "_"))

lay_root = os.path.join(ROOT, "eden-new")
uuid_raw = bytes(range(16)).hex()   # the newer layout's name for a player
put_tree(os.path.join(lay_root, "user", "save", "account", uuid_raw, SWORD, "0"), save(90))
put_tree(os.path.join(lay_root, "user", "save", "account", uuid_raw, MK8, "0"), save(91))
put_tree(os.path.join(lay_root, "user", "save", "device", MK8, "0"), save(92))
lay = bridge.eden_layout(lay_root)
check("newer Eden layout (user/save/account/<uuid>/<TID>/0): the player is found, saves read from 0/",
      lay["player"] == bytes(range(16))[::-1].hex().upper() and bridge.eden_dir(lay, SWORD, "user").endswith(os.path.join(SWORD, "0"))
      and bridge.eden_dir(lay, MK8, "device").endswith(os.path.join("device", MK8, "0")))
check("  and a new save would go into that layout too", lay["new_user"](ZELDA) == os.path.join(lay_root, "user", "save", "account", uuid_raw, ZELDA, "0"))
check("ignored: .lock, ExtraData, Syncthing's temp files and conflict copies",
      all(bridge.ignored(x) for x in (".lock", "ExtraData0", "~syncthing~a.tmp", ".syncthing.a.tmp", "a.sync-conflict-1-2-X.bin", ".stversions/a", "a.bridge-tmp"))
      and not bridge.ignored("SaveData.bin"))

print("  -- saves still arriving, clocks, empty players, one copy at a time")
S9, S10, S11 = save(11), save(12), save(13)
put_tree(os.path.join(sword, "0"), S9, 0.2); put_tree(os.path.join(sword, "1"), S9, 0.2)
FOLDER_STATE["switch-ryujinx"] = "syncing"; bridge.SYNC_STATE.clear(); bridge.LAST_BEAT[0] = 0
run()
check("Syncthing still bringing files into the Ryujinx folder -> the save waits (a half-arrived save is never copied)",
      tree(eden(EDEN, P, SWORD)) != S9)
FOLDER_STATE.clear(); bridge.SYNC_STATE.clear()
tmpf = os.path.join(sword, "0", "~syncthing~SaveData.bin.tmp")
open(tmpf, "wb").write(b"part")
old = time.time() - 600
os.utime(tmpf, (old, old))
run()
check("  a Syncthing temp file in the save folder -> it waits too", tree(eden(EDEN, P, SWORD)) != S9)
os.remove(tmpf)
run()
check("  once it has all arrived, it goes over", tree(eden(EDEN, P, SWORD)) == S9)
check("  the heartbeat said saves were waiting", any(p == "/api/heartbeat" and "being written or arriving" in b["detail"] for p, b, _ in POSTS))
put_tree(os.path.join(sword, "0"), S10, -30); put_tree(os.path.join(sword, "1"), S10, -30)   # a PC clock 30 min fast
run()
check("a save dated in the future is re-dated to now (not 'still being written' for ever)",
      max(os.path.getmtime(os.path.join(sword, "0", r)) for r in S10) <= time.time() + 1 and logged("dated in the future"))
time.sleep(3.2)
run()
check("  and then synced", tree(eden(EDEN, P, SWORD)) == S10)
ek = f"{SWORD}@{Q}"
st0 = bridge.load_state()
st0.setdefault(ek, {})["empty"] = True   # a blip long ago, while the save was there on both
bridge.save_state(st0)
run()
check("a stale 'looked empty' mark is dropped once both players have the save", not state().get(ek, {}).get("empty"))
grab = threading.Event()
done = threading.Event()


def other_copy():   # another copy of the bridge, holding its lock
    import ctypes
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = ctypes.c_void_p
    h = k.CreateMutexW(None, False, bridge.hubsettings.lock_name("switch-eden", bridge.HERE))   # this copy's own lock
    k.WaitForSingleObject(ctypes.c_void_p(h), 5000)
    grab.set()
    done.wait(10)
    k.ReleaseMutex(ctypes.c_void_p(h))


threading.Thread(target=other_copy, daemon=True).start()
grab.wait(5)
try:
    bridge.single_instance(0.2)
    stopped = False
except SystemExit:
    stopped = True
done.set()
time.sleep(0.2)
check("a second copy of the bridge stops while one is running", stopped and logged("already running"))
check("  and runs once the first has let go", bridge.single_instance(2) is not None)
bdir = os.path.join(NAS, "_backups", "Switch")
for i in range(30):   # file times the wrong way round: oldest names carry the newest times
    p = os.path.join(bdir, f"ZZZZ~2020010{1 + i // 10}-0000{i % 10:02d}~x.zip")
    open(p, "wb").write(b"z")
    os.utime(p, (time.time() - i * 60, time.time() - i * 60))
bridge.backup_zip(bridge.space("", NAS), "ZZZZ", {"a": b"1"}, "y")
kept = sorted(n for n in os.listdir(bdir) if n.startswith("ZZZZ~"))
check("backups are pruned by the time in their names, not the file's own time (the oldest go)",
      len(kept) == bridge.KEEP_BACKUPS and kept[0] == "ZZZZ~20200101-000006~x.zip" and not any(n.endswith(".part") for n in os.listdir(bdir)))
wt = os.path.join(ROOT, "wt")
put_tree(wt, {"keep.bin": b"old", "gone.bin": b"x"})
real_replace = os.replace
calls = []


def busy_once(a, b):
    calls.append(b)
    if len(calls) == 1:
        raise PermissionError("in use")
    return real_replace(a, b)


bridge.os.replace = busy_once
try:
    bridge.write_tree(wt, {"keep.bin": b"new", "new.bin": b"n"}, {})
finally:
    bridge.os.replace = real_replace
check("writing a save: a file held open is tried again; new files go in before old ones are removed",
      tree(wt) == {"keep.bin": b"new", "new.bin": b"n"} and len(calls) == 3)

stamp = os.path.getmtime(bridge.__file__)
bridge.restart_if_updated(stamp)
started = []
import subprocess   # noqa: E402
real_popen = subprocess.Popen
subprocess.Popen = lambda *a, **k: started.append(a)
try:
    bridge.restart_if_updated(stamp - 1)
except SystemExit:
    pass
subprocess.Popen = real_popen
check("restarts itself when its file changes on disk", started and started[0][0][-1].endswith("switch_eden_bridge.py"))

print("state file survives a power cut")
bridge.save_state({"pairs": {"a": 1}})
bridge.save_state({"pairs": {"a": 2}})
with open(bridge.CFG["state"], "wb") as f:
    f.write(bytes(256))
check("a damaged state file is read from its .bak copy, nothing lost", bridge.load_state() == {"pairs": {"a": 2}})
with open(bridge.CFG["state"] + ".bak", "w") as f:
    f.write("{")
check("  damaged with no good copy: starts from nothing", bridge.load_state() == {})
os.remove(bridge.CFG["state"])
check("  no file: starts from nothing", bridge.load_state() == {})

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

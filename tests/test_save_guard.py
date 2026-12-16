"""The bad-save guard, save import/export and the save history (dashboard/server.py), in a sandbox.

    python tests/test_save_guard.py
"""
import base64
import hashlib
import importlib.util
import os
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="rc-guard-test-")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)   # its dashboard/data lives in ROOT/data, never the repo's

SAVES = os.path.join(ROOT, "gba")
os.makedirs(SAVES)
server.LASTGOOD_DIR = os.path.join(ROOT, "lastgood")
server.GUARD_FILE = os.path.join(ROOT, "guard.json")
server.GUARD_COPIES = os.path.join(ROOT, "guard")
server.EVENTS_FILE = os.path.join(ROOT, "events.jsonl")
server.folder_path = lambda fid: SAVES
server.backup_root = lambda: os.path.join(ROOT, "backups")
REAL_SCAN = server.scan   # tested on its own below
server.scan = lambda fid: None
server.conf_root = lambda: os.path.join(ROOT, "conflicts")   # "your choice" markers stay in the sandbox, never on the hub


def chosen(path):
    """The md5 the bridges' "user chose this" marker holds for this file (None if there's no marker)."""
    import json
    f = os.path.join(ROOT, "conflicts", "chosen", "gba", server.path_id(path) + ".json")
    return json.load(open(f))["md5"] if os.path.isfile(f) else None

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def put(rel, data, ago=60):
    p = os.path.join(SAVES, rel)
    with open(p, "wb") as f:
        f.write(data)
    put.n = getattr(put, "n", 0) + 1   # each write its own time: a clock that ticks every 16 ms gave two quick ones the same
    t = time.time() - ago + put.n * 0.05
    os.utime(p, (t, t))
    return p


plat = next(p for p in server.CFG.platforms() if p["id"] == "gba")
good = os.urandom(131072)
p = put("Emerald.sav", good)
f = {"rel": "Emerald.sav", "by": "PHONE"}
print("Bad-save guard")
server.guard_check(plat, "gba-mgba", SAVES, f, "gba:emerald")
check("a good save is remembered as the last good copy", open(server.lastgood_path("gba-mgba|Emerald.sav"), "rb").read() == good)

put("Emerald.sav", b"\xff" * 131072)
server.guard_check(plat, "gba-mgba", SAVES, f, "gba:emerald")
check("a blank copy is looked at twice before anything is done", open(p, "rb").read() == b"\xff" * 131072 and not server.guard_open())
server.guard_check(plat, "gba-mgba", SAVES, f, "gba:emerald")
inc = server.guard_open()
check("  then it's kept back: the good save goes back in place, and a warning is raised",
      open(p, "rb").read() == good and len(inc) == 1 and "blank" in inc[0]["why"] and inc[0]["by"] == "PHONE")
name, data = server.save_download({"guard": [inc[0]["id"]]})
check("  the broken copy can be downloaded", data == b"\xff" * 131072 and "broken copy" in name)
ev = server.game_events("gba:emerald")
check("  and the game's history says what happened", ev and ev[0]["kind"] == "guard" and "kept back" in ev[0]["text"])

put("Emerald.sav", good[:65536])
server.guard_check(plat, "gba-mgba", SAVES, f, "gba:emerald")
server.guard_check(plat, "gba-mgba", SAVES, f, "gba:emerald")
check("a copy cut short is kept back too", open(p, "rb").read() == good and "cut short" in server.guard_open()[-1]["why"])
gbc_good = os.urandom(32768) + os.urandom(48)   # a GBC save as mGBA writes it: the save, then 48 bytes of clock data
check("a save that only lost an emulator's clock data (RetroArch on the handheld drops it) isn't cut short",
      server.savecheck.problem(os.urandom(32768), gbc_good) is None and server.savecheck.problem(os.urandom(131072), os.urandom(131072 + 16)) is None)
check("  but losing more than that, or leaving an odd size, still is",
      "cut short" in (server.savecheck.problem(os.urandom(16384), gbc_good) or "") and "cut short" in (server.savecheck.problem(os.urandom(32700), gbc_good) or ""))
md_used = os.urandom(8188)   # Genesis Plus GX writes only the used part: the rest of its 64 KB save RAM is 0xFF
check("a save that only dropped its blank end (RetroArch's Genesis Plus GX trims it) isn't cut short",
      server.savecheck.problem(md_used, md_used + b"\xff" * (65536 - 8188)) is None
      and server.savecheck.problem(md_used, md_used + b"\x00" * 100) is None)
check("  but a shorter copy whose missing part held data still is",
      "cut short" in (server.savecheck.problem(md_used, md_used + os.urandom(100)) or ""))
ds = os.urandom(65536)
foot = os.urandom(106) + server.savecheck.DSV_COOKIE
check("a DS save is judged without DraStic's 122-byte footer: the .sav of a .dsv isn't cut short, and the other way round",
      server.savecheck.problem(ds, ds + foot) is None and server.savecheck.problem(ds + foot, ds) is None)
check("  a .dsv that's really cut short or wiped is still caught", "cut short" in (server.savecheck.problem(ds[:32000] + foot, ds + foot) or "")
      and "blank" in (server.savecheck.problem(b"\xff" * 65536 + foot, ds + foot) or ""))

newer = os.urandom(131072)
put("Emerald.sav", newer)
server.guard_check(plat, "gba-mgba", SAVES, f, "gba:emerald")
check("a normal new save goes through untouched", open(p, "rb").read() == newer)

blank_never_played = put("Unplayed.sav", b"\x00" * 65536)
for _ in range(2):
    server.guard_check(plat, "gba-mgba", SAVES, {"rel": "Unplayed.sav", "by": "PC"}, "gba:unplayed")
check("a game that's never been saved (blank from the start) isn't flagged", not any(i["game"] == "gba:unplayed" for i in server.guard_open()))

first = server.guard_open()[0]
server.guard_resolve({"id": first["id"], "action": "use"})
check("'use it anyway' puts the broken copy back and accepts it",
      open(p, "rb").read() == b"\xff" * 131072 and not any(i["id"] == first["id"] for i in server.guard_open()))
check("  and marks it as your choice, so the GBA bridge copies it to the twin instead of holding it again",
      chosen(p) == server.file_md5(p))

print("Saves made of several files (3DS, Wii, Switch)")
p3 = next(x for x in server.CFG.platforms() if x["id"] == "3ds")
rel3 = "Nintendo 3DS/" + "0" * 32 + "/" + "0" * 32 + "/title/00040000/00055d00/data/00000001/main"
os.makedirs(os.path.dirname(os.path.join(SAVES, rel3)), exist_ok=True)
main = os.urandom(0x80000)
m3 = put(rel3, main)
f3 = {"rel": rel3, "by": "N3DS"}
server.guard_check(p3, "3ds-citra", SAVES, f3, "3ds:pokemonx")
put(rel3, main[:0x40000])
server.guard_check(p3, "3ds-citra", SAVES, f3, "3ds:pokemonx")
server.guard_check(p3, "3ds-citra", SAVES, f3, "3ds:pokemonx")
check("a 3DS save file that shrinks is fine (their files can)", open(m3, "rb").read() == main[:0x40000])
put(rel3, b"\x00" * 0x40000)
server.guard_check(p3, "3ds-citra", SAVES, f3, "3ds:pokemonx")
server.guard_check(p3, "3ds-citra", SAVES, f3, "3ds:pokemonx")
check("  but one that turns blank is kept back like any other", open(m3, "rb").read() == main[:0x40000]
      and any(i["game"] == "3ds:pokemonx" for i in server.guard_open()))

print("An older save coming back (consoles no bridge looks after)")
server.GUARD_HIST_FILE = os.path.join(ROOT, "guard-history.json")
server.GUARD_HIST = None
pu = next(x for x in server.CFG.platforms() if x["id"] == "wiiu")
relu = "00050000/1019e600/user/80000001/save.dat"
os.makedirs(os.path.dirname(os.path.join(SAVES, relu)), exist_ok=True)
a, b = os.urandom(4096), os.urandom(4096)
mu = put(relu, a)
fu = {"rel": relu, "by": "PC"}
server.guard_check(pu, "wiiu-cemu", SAVES, fu, "wiiu:zelda")
put(relu, b, 50)
server.guard_check(pu, "wiiu-cemu", SAVES, fu, "wiiu:zelda")
check("a newer Wii U save from the PC goes through", open(mu, "rb").read() == b and not any(i["game"] == "wiiu:zelda" for i in server.guard_open()))
put(relu, a, 40)   # Cemu on Android copying its own older save folder back over the synced one
fu["by"] = "HANDHELD"
server.guard_check(pu, "wiiu-cemu", SAVES, fu, "wiiu:zelda")
check("  the older copy coming back is looked at twice first", open(mu, "rb").read() == a)
server.guard_check(pu, "wiiu-cemu", SAVES, fu, "wiiu:zelda")
inc = [i for i in server.guard_open() if i["game"] == "wiiu:zelda"]
check("  then it's kept back: the newest goes back everywhere, and the dashboard says why",
      open(mu, "rb").read() == b and len(inc) == 1 and "older copy" in inc[0]["why"] and inc[0]["by"] == "HANDHELD")
c = os.urandom(4096)
put(relu, c, 30)
server.guard_check(pu, "wiiu-cemu", SAVES, fu, "wiiu:zelda")
check("  a genuinely new save afterwards goes through as usual", open(mu, "rb").read() == c)
put("Emerald.sav", newer, 20)   # an older GBA save coming back is the GBA bridge's to judge, not the guard's
server.guard_check(plat, "gba-mgba", SAVES, f, "gba:emerald")
check("bridged consoles (GBA here) are left to their bridge: no history check", server.guard_history().get("gba-mgba|Emerald.sav") is None)

print("Tidying up")
g = server.load_json(server.GUARD_FILE, {"incidents": []})
old = g["incidents"][0]
old.update(state="settled", settled="2020-01-01T00:00:00+00:00")
server.save_json(server.GUARD_FILE, g)
stray = os.path.join(server.LASTGOOD_DIR, "0" * 32 + ".bin")
open(stray, "wb").write(b"x")
os.utime(stray, (time.time() - 30 * 86400, time.time() - 30 * 86400))
server.STARTED = time.time() - 7200
server.prune_save_data()
check("a broken copy settled over 30 days ago is deleted, with its record",
      not os.path.exists(os.path.join(server.GUARD_COPIES, old["id"] + ".bin"))
      and all(i["id"] != old["id"] for i in server.load_json(server.GUARD_FILE, {"incidents": []})["incidents"]))
check("  a last-good copy of a save that no longer exists goes; ones still in use stay",
      not os.path.exists(stray) and os.path.exists(server.lastgood_path("gba-mgba|Emerald.sav")))

print("Bridge activity")
server.STATE.snapshot = {"games": [{"key": "gba:emerald", "platform": "gba", "files": [{"rel": "Emerald.sav"}, {"rel": "Emerald.srm"}]},
                                   {"key": "3ds:pokemonx", "platform": "3ds", "files": [{"rel": rel3}]}]}
server.bridge_event({"folder": "gba-mgba", "path": SAVES.replace("/", chr(92)) + chr(92) + "Emerald.srm",
                     "text": "The RetroArch .srm copy was brought up to date from the PC .sav copy"})
server.bridge_event({"folder": "3ds-citra", "match": "/00040000/00055d00/", "text": "Sent to the 3DS", "by": "N3DS"})
server.bridge_event({"folder": "gba-mgba", "rel": "Unknown.sav", "text": "nothing"})
check("a bridge's copy between formats goes in that game's history (found by the file's path)",
      server.game_events("gba:emerald")[0]["text"].startswith("The RetroArch .srm copy"))
check("  a 3DS save sent to the 3DS is found by its title ID", server.game_events("3ds:pokemonx")[0]["text"] == "Sent to the 3DS")
check("  a file the dashboard doesn't know is skipped", not server.game_events("gba:unknown"))

print("Import and export")
imported = os.urandom(131072)
r = server.save_import({"platform": "gba", "filename": "Ruby.sav", "data": base64.b64encode(imported).decode()})
check("an uploaded save becomes the newest copy in the platform's folder", open(os.path.join(SAVES, "Ruby.sav"), "rb").read() == imported and not r["replaced"])
again = os.urandom(131072)
r = server.save_import({"platform": "gba", "rel": "Ruby.sav", "data": base64.b64encode(again).decode()})
backups = os.listdir(os.path.join(ROOT, "backups", plat.get("backups") or "GBA"))
check("  uploading over an existing save backs that one up first", r["replaced"] and any("before-import" in b for b in backups))
check("  an upload is marked as your choice, so an older save isn't reverted as stale by the bridges",
      chosen(os.path.join(SAVES, "Ruby.sav")) == server.file_md5(os.path.join(SAVES, "Ruby.sav")))
# restoring a smaller backup on purpose: the guard compares later copies with it, not with the bigger one before
big, small = os.urandom(131072), os.urandom(65536)
sp = put("Small.sav", big, 120)
for _ in range(2):
    server.guard_check(plat, "gba-mgba", SAVES, {"rel": "Small.sav", "by": "PC"}, "gba:small")
os.makedirs(os.path.join(ROOT, "backups", "GBA"), exist_ok=True)
open(os.path.join(ROOT, "backups", "GBA", "Small~20261101-120000.sav"), "wb").write(small)
try:
    server.restore_backup({"system": "GBA", "file": "Small~20261101-120000.sav"})
    said = ""
except ValueError as ex:
    said = str(ex)
check("restoring a backup that looks broken (cut short here) is refused first, with the reason, and nothing changes",
      "looks broken" in said and "cut short" in said and open(sp, "rb").read() == big)
r = server.restore_backup({"system": "GBA", "file": "Small~20261101-120000.sav", "force": True})
check("  restoring it anyway puts it in place, with no temporary copy left beside it",
      open(sp, "rb").read() == small and r["syncPending"] is False and not [x for x in os.listdir(SAVES) if "restore-tmp" in x])
t = time.time() - 120
os.utime(sp, (t, t))
for _ in range(2):
    server.guard_check(plat, "gba-mgba", SAVES, {"rel": "Small.sav", "by": "PC"}, "gba:small")
check("a restored backup that's smaller than the save it replaced isn't taken for one cut short and swapped back",
      open(sp, "rb").read() == small and not any(i["game"] == "gba:small" for i in server.guard_open()))
check("  and the restore is marked as your choice for the bridges", chosen(sp) == server.file_md5(sp))
# a backup of a save that lives in a subfolder goes back there, not into the top of the folder
os.makedirs(os.path.join(SAVES, "USA", "Card A"), exist_ok=True)
gci = put(os.path.join("USA", "Card A", "01-GM4E-MarioKart.gci"), os.urandom(8256), 120)
pgc = next(x for x in server.CFG.platforms() if x["id"] == "gc")
os.makedirs(os.path.join(ROOT, "backups", pgc.get("backups") or pgc.get("short")), exist_ok=True)
old = os.urandom(8256)
open(os.path.join(ROOT, "backups", pgc.get("backups") or pgc.get("short"), "01-GM4E-MarioKart~20261101-120000.gci"), "wb").write(old)
r = server.restore_backup({"system": pgc.get("backups") or pgc.get("short"), "file": "01-GM4E-MarioKart~20261101-120000.gci"})
check("a GameCube backup is restored into USA/Card A where the game looks, not the top of the folder",
      r["restoredTo"] == "USA/Card A/01-GM4E-MarioKart.gci" and open(gci, "rb").read() == old and not os.path.exists(os.path.join(SAVES, "01-GM4E-MarioKart.gci")))
open(os.path.join(ROOT, "backups", pgc.get("backups") or pgc.get("short"), "Gone~20261101-120000.gci"), "wb").write(old)
try:
    server.restore_backup({"system": pgc.get("backups") or pgc.get("short"), "file": "Gone~20261101-120000.gci"})
    refused = False
except ValueError as ex:
    refused = "Can't tell where" in str(ex)
check("  one it can't place is refused with the reason (never put somewhere the game won't look)", refused and not os.path.exists(os.path.join(SAVES, "Gone.gci")))
try:
    server.save_import({"platform": "gba", "rel": "Ruby.sav", "data": base64.b64encode(b"\x00" * 131072).decode()})
    refused = False
except ValueError:
    refused = True
check("  a broken upload is refused unless you say to use it anyway", refused and open(os.path.join(SAVES, "Ruby.sav"), "rb").read() == again)
name, data = server.save_download({"folder": ["gba-mgba"], "rel": ["Ruby.sav"]})
check("  and any save can be downloaded", name == "Ruby.sav" and data == again)
check("  the history records the import", any(e["kind"] == "import" for e in server.game_events("gba:ruby")))

print("data files survive a power cut")
_p = os.path.join(server.DATA, "power-test.json")
server.save_json(_p, {"n": 1})
server.save_json(_p, {"n": 2})
check("each save of a data file also writes it as .bak, and leaves no .tmp", server.load_json(_p + ".bak", {})["n"] == 2
      and server.load_json(_p, {})["n"] == 2 and not os.path.exists(_p + ".tmp"))
with open(_p, "wb") as f:
    f.write(bytes(512))   # what NTFS can leave after a power cut
check("  a damaged one is read from that copy, not taken as empty", server.load_json(_p, {}) == {"n": 2})
os.remove(_p)
check("  a missing one is still the default (a deleted file never comes back from its .bak)", server.load_json(_p, {"none": True}) == {"none": True})
_q = os.path.join(ROOT, "elsewhere", "job.json")
server.save_json(_q, {"n": 1})
server.save_json(_q, {"n": 2})
check("  files outside the data folder (jobs, slots on the hub) get no .bak beside them", not os.path.exists(_q + ".bak") and server.load_json(_q, {})["n"] == 2)

print("Saves are written safely")
ws = os.path.join(SAVES, "Written.sav")
server.write_save(ws, b"one")
check("a save is written beside itself first, under a name Syncthing and the bridges never pick up",
      os.path.basename(server.save_tmp(ws)) == "~syncthing~Written.sav.restore-tmp" and server.is_save_tmp(os.path.basename(server.save_tmp(ws)))
      and open(ws, "rb").read() == b"one" and not [x for x in os.listdir(SAVES) if server.is_save_tmp(x)])
_real_read = server.read_bytes
server.read_bytes = lambda path: b"something else" if path == ws else _real_read(path)
try:
    server.write_save(ws, b"two")
    said = ""
except OSError as ex:
    said = str(ex)
finally:
    server.read_bytes = _real_read
check("  a save that doesn't read back the same after it's written is an error, not a success", "didn't read back the same" in said)
os.makedirs(server.save_tmp(ws))   # the temporary copy can't be written (here: a folder is in its way)
try:
    server.write_save(ws, b"three")
    said = ""
except OSError as ex:
    said = str(ex) or "refused"
os.rmdir(server.save_tmp(ws))
check("  when the temporary copy can't be written, the save is left as it was and the error is raised", said and open(ws, "rb").read() == b"two")

_real_replace = os.replace
tries = {"n": 0}


def busy_replace(src, dst, *a, **k):
    if str(src).endswith(".tmp") and tries["n"] != 0:
        tries["n"] -= 1
        raise PermissionError(5, "Access is denied")
    return _real_replace(src, dst, *a, **k)


server.JSON_BUSY_WAIT = 0.01
_j = os.path.join(server.DATA, "device-PC.json")
os.replace, tries["n"] = busy_replace, 2
try:
    server.save_json(_j, {"n": 1})
finally:
    os.replace = _real_replace
check("a data file Windows won't let be replaced for a moment (Access is denied) is written once it lets go",
      server.load_json(_j, {}) == {"n": 1} and tries["n"] == 0)
os.replace, tries["n"] = busy_replace, -1
try:
    server.save_json(_j, {"n": 2})
    said = ""
except OSError as ex:
    said = str(ex)
finally:
    os.replace = _real_replace
check("  refused the whole time: the error is raised, the old file stays, and no .tmp is left",
      "denied" in said and server.load_json(_j, {}) == {"n": 1} and not os.path.exists(_j + ".tmp"))

bdir = os.path.join(ROOT, "backups", "GBA")
b1 = server.backup_bytes("GBA", "Taken.sav", b"backed up", "test")
check("a backup is written under a temporary name and renamed when complete",
      open(b1, "rb").read() == b"backed up" and not [x for x in os.listdir(bdir) if x.endswith(".rc-part")])
os.replace, tries["n"] = (lambda src, dst, *a, **k: (_ for _ in ()).throw(OSError("the hub dropped"))), 0
try:
    server.backup_bytes("GBA", "Torn.sav", b"x" * 1000, "test")
    said = ""
except OSError as ex:
    said = str(ex)
finally:
    os.replace = _real_replace
check("  a backup that can't be finished leaves nothing behind that looks like a good backup",
      said and not [x for x in os.listdir(bdir) if x.startswith("Torn")])
src = put("Copied.sav", b"copied save", 3600)
b2 = server.backup_file(src, "GBA", "test")
check("  a backup of a file keeps its contents and its time", open(b2, "rb").read() == b"copied save"
      and abs(os.path.getmtime(b2) - os.path.getmtime(src)) < 2)

mc = put("Marked.sav", b"what's there now", 60)
server.mark_chosen(plat, mc, b"what's about to go in")
check("your choice is marked for the bridges with the data about to go in, before it's put there",
      chosen(mc) == hashlib.md5(b"what's about to go in").hexdigest().upper())
server.trust_save("gba-mgba", mc, b"what's about to go in")
check("  and the guard's last good copy is that data too (written whole, no .tmp left)",
      open(server.lastgood_path("gba-mgba|Marked.sav"), "rb").read() == b"what's about to go in"
      and not [x for x in os.listdir(server.LASTGOOD_DIR) if x.endswith(".tmp")])

print("Syncthing conflict copies (keep or discard)")
orig = put("Kept.sav", b"original save " * 100, 600)
conf = put("Kept.sync-conflict-20261210-101010-PHONEPH.sav", b"the other copy " * 100, 300)
r = server.resolve_conflict({"folder": "gba-mgba", "rel": os.path.basename(conf), "action": "keep"})
bk = os.listdir(bdir)
check("keeping a conflict copy writes it over the save safely (no temporary copy left), and the copy goes",
      open(orig, "rb").read() == b"the other copy " * 100 and not os.path.exists(conf) and r["syncPending"] is False
      and not [x for x in os.listdir(SAVES) if server.is_save_tmp(x)])
check("  the save it replaced and the copy are both in the backups", any(x.startswith("Kept~") and "replaced" in x for x in bk)
      and any(x.startswith("Kept~") and "conflict" in x for x in bk))
check("  it's marked as your choice for the bridges, and the guard compares later copies with it",
      chosen(orig) == server.file_md5(orig) and open(server.lastgood_path("gba-mgba|Kept.sav"), "rb").read() == b"the other copy " * 100)
conf = put("Kept.sync-conflict-20261210-111111-PHONEPH.sav", b"another copy", 60)
server.resolve_conflict({"folder": "gba-mgba", "rel": os.path.basename(conf), "action": "discard"})
check("discarding one leaves the save alone and moves the copy to the backups",
      open(orig, "rb").read() == b"the other copy " * 100 and not os.path.exists(conf))
for bad, why in (({"rel": "Kept.sav", "action": "keep"}, "not a conflict"), ({"rel": os.path.basename(conf), "action": "maybe"}, "keep or discard")):
    try:
        server.resolve_conflict(dict(bad, folder="gba-mgba"))
        said = ""
    except ValueError as ex:
        said = str(ex)
    check(f"  refused: {why}", why in said)
try:
    server.resolve_conflict({"folder": "gba-mgba", "rel": "Gone.sync-conflict-20261210-111111-PHONEPH.sav", "action": "keep"})
    said = ""
except ValueError as ex:
    said = str(ex)
check("  a copy that's already gone is refused, nothing changed", "can't be read" in said)
try:
    server.restore_backup({"system": "GBA", "file": "Nothing~20261101-120000.sav"})
    said = ""
except ValueError as ex:
    said = str(ex)
check("restoring a backup that can't be read is refused", "can't be read" in said or "Can't tell where" in said)

print("The guard and an upload at the same moment")
gp = put("Racing.sav", good, 120)
server.guard_check(plat, "gba-mgba", SAVES, {"rel": "Racing.sav", "by": "PC"}, "gba:racing")
gp = put("Racing.sav", good[:4096], 120)
server.guard_check(plat, "gba-mgba", SAVES, {"rel": "Racing.sav", "by": "PC"}, "gba:racing")   # 1st look: broken
_real_problem = server.savecheck.problem


def upload_meanwhile(data, last=None, kind=None):
    # someone's upload lands while the guard is deciding (between its read and its write)
    with open(gp, "wb") as f:
        f.write(b"an upload " * 1000)
    return _real_problem(data, last, kind)


server.savecheck.problem = upload_meanwhile
try:
    inc = server.guard_check(plat, "gba-mgba", SAVES, {"rel": "Racing.sav", "by": "PC"}, "gba:racing")
finally:
    server.savecheck.problem = _real_problem
check("the guard doesn't put the last good copy over a save that changed while it was looking (an upload)",
      inc is None and open(gp, "rb").read() == b"an upload " * 1000 and not any(i["game"] == "gba:racing" for i in server.guard_open()))
try:
    server.guard_resolve({"id": "nope"})
    said = ""
except ValueError as ex:
    said = str(ex)
check("  settling a warning that's gone is refused", "gone" in said)
g0 = server.load_json(server.GUARD_FILE, {"incidents": []})
g0["incidents"].append({"id": "lostcopy", "game": "gba:lost", "platform": "gba", "folder": "gba-mgba", "rel": "Lost.sav", "state": "open"})
server.save_json(server.GUARD_FILE, g0)
try:
    server.guard_resolve({"id": "lostcopy", "action": "use"})
    said = ""
except ValueError as ex:
    said = str(ex)
check("  'use it anyway' when the kept-back copy can't be read is refused, nothing written",
      "can't be read" in said and not os.path.exists(os.path.join(SAVES, "Lost.sav")))

order = []


def slow(tag):
    order.append(("in", tag))
    time.sleep(0.2)
    order.append(("out", tag))
    return tag


locked = server.one_at_a_time(slow)
import threading   # noqa: E402
ths = [threading.Thread(target=locked, args=(t,)) for t in ("a", "b")]
[t.start() for t in ths]
[t.join() for t in ths]
check("two changes to the saves never run at the same moment (a double tap waits for the first)",
      [x[0] for x in order] == ["in", "out", "in", "out"] and locked.__name__ == "slow")

print("Whole-folder saves (3DS)")
fd = os.path.join(ROOT, "3ds-game")
os.makedirs(fd)
for n, b in (("main", b"old main"), ("extra", b"old extra"), ("~syncthing~main.restore-tmp", b"left over")):
    open(os.path.join(fd, n), "wb").write(b)
server.write_dir_files(fd, {"main": b"new main", "sub/new": b"new file"})
check("a folder save goes in whole: new files written, ones it doesn't have removed",
      server.read_dir_files(fd) == {"main": b"new main", "sub/new": b"new file"} and sorted(os.listdir(fd)) == ["main", "sub"])
_real_ws = server.write_save


def fail_on(name):
    def ws(path, data):
        if os.path.basename(path) == name:
            raise OSError("in use")
        return _real_ws(path, data)
    return ws


server.write_save = fail_on("third")
try:
    server.write_dir_files(fd, {"main": b"newer main", "third": b"x"})
    said = ""
except OSError as ex:
    said = str(ex)
finally:
    server.write_save = _real_ws
check("  a file that can't go in -> the folder is put back exactly as it was (never half old, half new)",
      said == "in use" and server.read_dir_files(fd) == {"main": b"new main", "sub/new": b"new file"})
_real_remove = os.remove


def stuck_remove(p):
    if os.path.basename(p) == "new":
        raise PermissionError(5, "Access is denied")
    return _real_remove(p)


os.remove = stuck_remove
try:
    server.write_dir_files(fd, {"main": b"newest main"})
    said = ""
except OSError as ex:
    said = str(ex)
finally:
    os.remove = _real_remove
check("  a file that can't be removed -> put back as it was too", "denied" in said
      and server.read_dir_files(fd) == {"main": b"new main", "sub/new": b"new file"})

print("Asking Syncthing to send a change")
answers = []


def fake_call(method, path, body=None, timeout=10):
    a = answers.pop(0)
    if isinstance(a, BaseException):
        raise a
    return a


_real_call = server.ST.call
server.ST.call = fake_call
import socket  # noqa: E402
import urllib.error  # noqa: E402
answers[:] = [None, socket.timeout("timed out"), urllib.error.URLError(socket.timeout("timed out")),
              urllib.error.URLError(ConnectionRefusedError(10061, "refused")), RuntimeError("odd")]
got = [REAL_SCAN("gba-mgba") for _ in range(5)]
server.ST.call = _real_call
check("Syncthing asked to scan: answered or timed out (it's scanning) counts as asked; unreachable doesn't",
      got == [True, True, True, False, False])
server.SCAN_RETRY = (0, 0)
server.scan = lambda fid: False
check("  still unreachable after the retries -> on the problems list, and the action hears it's pending",
      server.scan_retry("gba-mgba") is False and "scan:gba-mgba" in server.problems.open_keys())
calls = {"n": 0}


def later_ok(fid):
    calls["n"] += 1
    return calls["n"] > 1


server.scan = later_ok
check("  it gets through on a later try -> the problem clears by itself",
      server.scan_retry("gba-mgba") is True and "scan:gba-mgba" not in server.problems.open_keys())
done = threading.Event()
server.scan = lambda fid: False
pending = server.scan_soon("gba-mgba", done.set)
check("  an upload while Syncthing is down says the save reaches the devices later, not 'on every device now'",
      pending is True and done.wait(5))
server.scan = lambda fid: True
server.AFTER_CHANGE_WAIT = 0
server.refresh_now = lambda: done.set()
done.clear()
check("  and with Syncthing there, nothing's pending, and the page's list is refreshed after", server.after_change("gba-mgba") is False and done.wait(5))
server.scan = lambda fid: None

print("Backups: the newest of each save are always kept")
pb = os.path.join(ROOT, "prune")
server.backup_root = lambda: pb
os.makedirs(os.path.join(pb, "GBA"))
names = [f"Old~2026010{d}-120000~replaced.sav" for d in range(1, 6)] + ["Old~20991231-120000~replaced.sav",
         "Two~20260101-120000.sav", "Two~20260102-120000~x.sav", "notes.txt"]
for n in names:
    open(os.path.join(pb, "GBA", n), "wb").write(b"b")
for d in range(1, 5):
    os.makedirs(os.path.join(pb, "GBA", f"Gone~2026010{d}-120000~deleted"))
server.CFG.base["backupRetentionDays"] = 2
removed = server.prune_backups()
left = sorted(os.listdir(os.path.join(pb, "GBA")))
check("old backups go, but each save's newest 3 stay whatever their age (someone away for a weekend still has them)",
      removed == 4 and left == sorted(["Gone~20260102-120000~deleted", "Gone~20260103-120000~deleted", "Gone~20260104-120000~deleted",
                                       "Old~20260104-120000~replaced.sav", "Old~20260105-120000~replaced.sav", "Old~20991231-120000~replaced.sav",
                                       "Two~20260101-120000.sav", "Two~20260102-120000~x.sav", "notes.txt"]))
server.backup_root = lambda: os.path.join(ROOT, "backups")

print("The dashboard's log and its problems list, set up once at start")
import json  # noqa: E402
pr = server.problems
PD = os.path.join(ROOT, "pdata")   # stands in for dashboard/data
os.makedirs(PD)
with open(os.path.join(PD, "problems.json"), "w", encoding="utf-8") as f:
    json.dump({"problems": [{"key": "old:nas", "message": "The hub was away", "first": 1.0, "last": time.time(), "count": 3,
                             "cleared": None, "area": "old", "level": "warning"}]}, f)
log_before = pr.log_path()
saved = (sys.stdout, sys.stderr, sys.excepthook, threading.excepthook, pr._FILE, list(pr.log.handlers), pr.log.level)
try:   # nothing is checked (printed) in here: what's printed goes to the log now
    pr.setup(PD)
    print("a line printed under pythonw")
    try:
        raise RuntimeError("something nobody expected")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())
    count_after_main = (pr._PROBLEMS.get("crash") or {}).get("count")

    def worker_dies():
        raise KeyError("in a worker")

    def worker_exits():
        raise SystemExit(0)
    for fn in (worker_dies, worker_exits):
        t = threading.Thread(target=fn)
        t.start()
        t.join()
    log_file = pr.log_path()
    listed = {p["key"]: p for p in pr.listing(admin=True)}
    on_disk = {p["key"] for p in json.load(open(os.path.join(PD, "problems.json"), encoding="utf-8"))["problems"]}
finally:
    sys.stdout, sys.stderr, sys.excepthook, threading.excepthook = saved[:4]
    pr._FILE = saved[4]
    for h in [h for h in pr.log.handlers if h not in saved[5]]:
        pr.log.removeHandler(h)
        h.close()
    pr.log.setLevel(saved[6])
text = open(log_file, encoding="utf-8").read() if log_file and os.path.isfile(log_file) else ""
check("before it's set up there's no log file to read (the log page says so)", log_before is None)
check("the log goes to data/logs/dashboard.log, and says the dashboard is starting",
      log_file == os.path.abspath(os.path.join(PD, "logs", "dashboard.log")) and "---- dashboard starting ----" in text)
check("  anything printed (lost under pythonw otherwise) ends up in it", "INFO    a line printed under pythonw" in text)
check("problems from before a restart are still on the list", "old:nas" in listed and listed["old:nas"]["message"] == "The hub was away")
check("a crash: its whole traceback goes in the log, and it's on the problems list as an error",
      "CRASH: Traceback" in text and "RuntimeError: something nobody expected" in text and count_after_main == 1)
check("  a crash in another thread is the same problem again (counted, newest detail), its traceback logged too",
      listed.get("crash", {}).get("count") == 2 and listed["crash"]["level"] == "error" and listed["crash"]["detail"] == "KeyError: 'in a worker'"
      and "KeyError: 'in a worker'" in text)
check("  a thread that just exits isn't a crash", "SystemExit" not in text)
check("  and the list is kept on disk for the next start", {"old:nas", "crash"} <= on_disk)
pr.dismiss(["old:nas", "crash"])

print("Uploads refused before their body is read")


class FakeHandler:
    close_connection = False
    path = "/api/library/replace?item=nope&name=x.gba"

    def __init__(self):
        self.sent = []

    def send_json(self, obj, code=200):
        self.sent.append((code, obj))


fh_ = FakeHandler()
check("a body bigger than allowed isn't read, so the connection is closed (its bytes can't be taken for the next request)",
      server.Handler.read_body(fh_, 5000, 4096) is None and fh_.close_connection)
_real_items = server.library_items
server.library_items = lambda *a, **k: []
fh_ = FakeHandler()
try:
    server.Handler.replace_upload(fh_, {"id": "casey"}, 10)
finally:
    server.library_items = _real_items
check("  the same for a new version of a game that isn't in the library any more",
      fh_.close_connection and fh_.sent and fh_.sent[0][0] == 400 and "any more" in fh_.sent[0][1]["error"])

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

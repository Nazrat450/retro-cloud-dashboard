"""Older versions: a game's page lists every copy of its save still on the hub (the save itself, the dashboard's
backups, Syncthing's hidden older copies), newest first, one per distinct save; a Syncthing copy can be put back, with
the save that was there backed up first. Offline: the dashboard's Syncthing and NAS helpers are stood in for.

    python tests/test_versions.py
"""
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402

ROOT = tempfile.mkdtemp(prefix="rc-versions-test-")
server = _sandbox.load_server(ROOT)
fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def put(path, data, when):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.utime(path, (when, when))


FOLDER = os.path.join(ROOT, "GBA")
BACKUPS = os.path.join(ROOT, "_backups")
plat = {"id": "gba", "name": "Game Boy Advance", "folder": "gba-mgba", "short": "GBA", "backups": "GBA"}
game = {"key": "gba:emerald", "platform": "gba", "files": [{"rel": "Pokemon Emerald.sav"}]}
server.plats = lambda uid=None: [plat]
server.folder_path = lambda fid: FOLDER
server.backup_root = lambda: BACKUPS
server.STATE.snapshot = {"games": [game]}
events = []
server.add_event = lambda gkey, kind, text, by=None, **x: events.append((gkey, kind, text))
server.mark_chosen = lambda *a, **k: None
server.trust_save = lambda *a, **k: None
server.scan_soon = lambda *a, **k: False
server.active_replaced = lambda *a, **k: None

now = time.time()
live, old1, old2, same = b"L" * 1024, b"A" * 1024, b"B" * 1024, b"L" * 1024
put(os.path.join(FOLDER, "Pokemon Emerald.sav"), live, now)
put(os.path.join(FOLDER, ".stversions", "Pokemon Emerald~20261127-224600.sav"), old1, now - 86400 * 14)
put(os.path.join(FOLDER, ".stversions", "Pokemon Emerald~20261120-120000.sav"), old2, now - 86400 * 21)
put(os.path.join(FOLDER, ".stversions", "Pokemon Emerald~20261201-090000.sav"), same, now - 86400 * 10)   # same as the save now
put(os.path.join(FOLDER, ".stversions", "Other Game~20261201-090000.sav"), b"X" * 1024, now)
put(os.path.join(BACKUPS, "GBA", "Pokemon Emerald~20261204-002800~before-import.sav"), old2, now - 86400 * 7)   # same as a Syncthing copy
put(os.path.join(BACKUPS, "GBA", "Pokemon Emerald~20261205-002800~before-restore.sav"), b"C" * 1024, now - 86400 * 6)
put(os.path.join(BACKUPS, "GBA", "Pokemon Emerald~20261205-002800.zip"), b"PK", now)

try:
    print("Listing")
    v = server.save_versions("gba:emerald")["versions"]
    check("the save itself comes first", v[0]["src"] == "live")
    check("one entry per distinct save (copies of the same save are shown once)", len(v) == 4 and len({x["md5"] for x in v}) == 4)
    check("newest first after the save", [x["when"] for x in v[1:]] == sorted([x["when"] for x in v[1:]], reverse=True))
    check("the dashboard's backups are listed, with why they were kept",
          any(x["src"] == "backup" and x["tag"] == "before-restore" and x["system"] == "GBA" for x in v))
    check("Syncthing's hidden copies are listed", any(x["src"] == "syncthing" and x["id"] == "Pokemon Emerald~20261127-224600.sav" for x in v))
    check("a copy identical to the save now isn't listed again", not any(x["src"] != "live" and x["md5"] == v[0]["md5"] for x in v))
    check("another game's copies aren't listed", not any("Other" in (x.get("id") or "") for x in v))
    check("a whole-folder backup (.zip) isn't listed here", not any((x.get("id") or "").endswith(".zip") for x in v))
    try:
        server.save_versions("gba:nothing")
        check("an unknown game is refused", False)
    except ValueError:
        check("an unknown game is refused", True)

    print("Putting a Syncthing copy back")
    r = server.restore_version({"game": "gba:emerald", "id": "Pokemon Emerald~20261127-224600.sav"})
    check("the save is now that copy", open(os.path.join(FOLDER, "Pokemon Emerald.sav"), "rb").read() == old1 and r["ok"])
    kept = [f for f in os.listdir(os.path.join(BACKUPS, "GBA")) if "before-restore" in f]
    check("the save that was there was backed up first", any(open(os.path.join(BACKUPS, "GBA", f), "rb").read() == live for f in kept))
    check("the history says what happened", events and events[-1][1] == "restore" and "27 Nov 2026" in events[-1][2])
    v = server.save_versions("gba:emerald")["versions"]
    check("the save you had is in the list afterwards", any(x["md5"] == __import__("hashlib").md5(live).hexdigest() and x["src"] != "live" for x in v))
    for bad, why in (("../../escape.sav", "a path outside the folder"), ("Other Game~20261201-090000.sav", "another game's copy"), ("nonsense", "a name that isn't a copy")):
        try:
            server.restore_version({"game": "gba:emerald", "id": bad})
            check(f"refuses {why}", False)
        except (ValueError, OSError):
            check(f"refuses {why}", True)
    put(os.path.join(FOLDER, ".stversions", "Pokemon Emerald~20261101-010101.sav"), b"", now - 86400 * 40)
    try:
        server.restore_version({"game": "gba:emerald", "id": "Pokemon Emerald~20261101-010101.sav"})
        check("an empty (broken) copy is refused unless forced", False)
    except ValueError as e:
        check("an empty (broken) copy is refused unless forced", "looks broken" in str(e))
    check("who may do it: only the game's owner", server.BY_GAME.get("/api/save/restore-version") == "game")

    print("A save that's a folder of files")
    folder = {"key": "wii:mkw", "platform": "gba", "files": [{"rel": "RMCE/rksys.dat"}, {"rel": "RMCE/banner.bin"}, {"rel": "RMCE/wc24.bin"}]}
    server.STATE.snapshot = {"games": [game, folder]}
    put(os.path.join(FOLDER, "RMCE", "rksys.dat"), b"N" * 1024, now)
    put(os.path.join(FOLDER, ".stversions", "RMCE", "rksys~20261127-224600.dat"), b"O" * 1024, now - 86400)
    check("its copies are listed, marked as a folder save", server.save_versions("wii:mkw")["folderSave"] is True)
    try:
        server.restore_version({"game": "wii:mkw", "id": "RMCE/rksys~20261127-224600.dat"})
        check("one of its files can't be put back on its own", False)
    except ValueError:
        check("one of its files can't be put back on its own", open(os.path.join(FOLDER, "RMCE", "rksys.dat"), "rb").read() == b"N" * 1024)
    check("a one-file save isn't a folder save", server.save_versions("gba:emerald")["folderSave"] is False)
finally:
    shutil.rmtree(ROOT, ignore_errors=True)

print("\n" + ("All passed" if not fails else f"{fails} FAILED"))
print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

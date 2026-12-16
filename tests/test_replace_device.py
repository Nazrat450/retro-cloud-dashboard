"""Replacing the copy of a game on a device (POST /api/library/replace, lib_replace_on_device) with another of the hub's
copies: a newer version, or the one RetroAchievements accepts.

  - the new copy goes to the very place and name of the old one (so the device's save, a file of its own, stays paired
    with it, and a Steam shortcut or playlist still starts it), even when the game has a cloud save under another name;
  - a different file type goes beside it under the same name, and the answer says the old one stays;
  - only a file inside the device's folder for that console; never a 3DS install, a folder game, or a copy the device
    needs converted; a copy that isn't in the library any more is refused;
  - nothing on the device is removed by it;
  - the link's send (SambaLink) keeps the old file whole until the new one is complete.
"""
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "dashboard"))
sys.path.insert(0, HERE)
from _sandbox import load_server  # noqa: E402

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


ROOT = tempfile.mkdtemp(prefix="rc-repl-")
srv = load_server(os.path.join(ROOT, "dash"))


def item(system, file, gid, **kw):
    return dict({"id": f"{system}/{file}", "system": system, "file": file, "rel": file, "name": "Pokemon Lazarus", "gid": gid,
                 "part": "game", "size": 1000, "key": f"{system}:{gid}"}, **kw)


LIB = [
    item("gba", "Pokemon Lazarus.gba", "gba:lazarus"),
    item("gba", "Pokemon Lazarus (v2.0).gba", "gba:lazarus"),
    item("gc", "Pokemon XD (USA).nkit.iso", "gc:GXXE01"),
    item("gc", "Pokemon XD (USA).iso", "gc:GXXE01"),
    item("gc", "Pokemon XD (USA).rvz", "gc:GXXE01"),
    item("3ds", "Pokemon Y (0004000000055E00).cia", "3ds:y", tid="0004000000055e00"),
    item("3ds", "Pokemon Y (0004000000055E00).3ds", "3ds:y", tid="0004000000055e00"),
    item("wiiu", "Mario Kart 8", "wiiu:mk8", folder=True),
    item("gba", "Pokemon Lazarus (update).gba", "gba:lazarus", part="update"),
]
DEVICES = {
    "HANDHELD": {"name": "Knulli handheld", "free": 10 ** 9, "accepts": {}, "systems": {"gba": "/userdata/roms/gba", "gc": "/userdata/roms/gc"}},
    "PC": {"name": "Gaming PC", "free": 10 ** 9, "accepts": {"3ds": [".3ds"]},
           "systems": {"gba": "F:/Game Boy Advance", "gc": "F:/Gamecube", "3ds": "F:/3DS", "wiiu": "F:/WiiU"}},
    "N3DS": {"name": "New 3DS", "type": "n3ds", "free": 10 ** 9, "accepts": {"3ds": [".cia"]}, "systems": {"3ds": "install", "gba": "/gba"}},
}
srv.library_items = lambda force=False: LIB
srv.lib_device = lambda did: dict(DEVICES[did], id=did)
srv.lib_cfg = lambda: {"devices": DEVICES, "root": ROOT, "systems": []}
srv.lib_system = lambda sid: {"id": sid, "folder": sid}
srv.device_accepts = lambda did, sid: DEVICES[did]["accepts"].get(sid)
srv.vc_available = lambda: True
srv.gb_titles_available = lambda: True
JOBS, REMOVED = [], []
srv.new_job = lambda kind, did, **kw: (JOBS if kind == "send" else REMOVED).append(dict(kw, kind=kind, device=did, id=f"j{len(JOBS)}")) or (JOBS or REMOVED)[-1]
srv.drop_unplayable = lambda it, d: None
srv.icon_art = lambda it: None
with srv.STATE.lock:   # the game's cloud save has another name: a plain send would use it, a replace never does
    srv.STATE.snapshot["games"] = [{"key": srv.owners_game_key("gba:gba:lazarus", "HANDHELD"), "latest": {}, "files": [{"rel": "Lazarus save.sav"}]}]
by = {it["file"]: it for it in LIB}


def replace(did, path, file):
    JOBS.clear()
    try:
        r = srv.lib_replace_on_device({"device": did, "path": path, "item": by[file]["id"]})
    except ValueError as e:
        return None, str(e)
    return r, (JOBS[-1] if JOBS else None)


print("-- the same place and name")
r, j = replace("HANDHELD", "/userdata/roms/gba/Pokemon Lazarus.gba", "Pokemon Lazarus (v2.0).gba")
check("v2.0 goes to the handheld exactly where v1.0 is", j and j["dest"] == "/userdata/roms/gba/Pokemon Lazarus.gba" and j["item"] == "gba/Pokemon Lazarus (v2.0).gba")
check("... under the old name, not the cloud save's", r and r["dest"] == "/userdata/roms/gba/Pokemon Lazarus.gba" and not r["oldStays"])
r, j = replace("PC", "F:/Game Boy Advance/Pokemon Lazarus.gba", "Pokemon Lazarus (v2.0).gba")
check("the PC: same file, so its Steam shortcut still starts it", j and j["dest"] == "F:/Game Boy Advance/Pokemon Lazarus.gba" and not j.get("steam"))
r, j = replace("PC", "F:\\Game Boy Advance\\Pokemon Lazarus.gba", "Pokemon Lazarus (v2.0).gba")
check("a Windows path from the page works the same", j and j["dest"] == "F:/Game Boy Advance/Pokemon Lazarus.gba")

print("-- another file type")
r, j = replace("PC", "F:/Gamecube/Pokemon XD (USA).nkit.iso", "Pokemon XD (USA).iso")
check("the NKit's restored .iso goes beside it (an .nkit.iso isn't the same file)", j and j["dest"] == "F:/Gamecube/Pokemon XD (USA).iso" and r["oldStays"])
r, j = replace("PC", "F:/Gamecube/Pokemon XD (USA).iso", "Pokemon XD (USA).rvz")
check(".iso -> .rvz: beside it under the same name, the old one stays", j and j["dest"] == "F:/Gamecube/Pokemon XD (USA).rvz" and r["oldStays"])

print("-- refused")
check("a file outside the console's folder", "folder" in str(replace("PC", "F:/Other/Pokemon Lazarus.gba", "Pokemon Lazarus (v2.0).gba")[1]))
check("a path climbing out of it", replace("PC", "F:/Game Boy Advance/../Windows/x.gba", "Pokemon Lazarus (v2.0).gba")[0] is None)
check("a folder path", replace("PC", "F:/Game Boy Advance/", "Pokemon Lazarus (v2.0).gba")[0] is None)
check("a 3DS that installs games", "send it instead" in str(replace("N3DS", "install/x.cia", "Pokemon Y (0004000000055E00).cia")[1]))
check("a 3DS's GBA game (an installed title there, never a file replaced in place)", "send it instead" in str(replace("N3DS", "/gba/Pokemon Lazarus.gba", "Pokemon Lazarus (v2.0).gba")[1]))
check("a folder game (Wii U)", "send it instead" in str(replace("PC", "F:/WiiU/Mario Kart 8", "Mario Kart 8")[1]))
r, j = replace("PC", "F:/3DS/Pokemon Y.3ds", "Pokemon Y (0004000000055E00).cia")
check("a .cia picked for Azahar: its .3ds twin goes instead (the file Azahar plays)", j and j["item"] == "3ds/Pokemon Y (0004000000055E00).3ds" and j["dest"] == "F:/3DS/Pokemon Y.3ds")
LIB.remove(by["Pokemon Y (0004000000055E00).3ds"])
check("... with no twin, a copy the device would need converted is refused", "converted" in str(replace("PC", "F:/3DS/Pokemon Y.3ds", "Pokemon Y (0004000000055E00).cia")[1]))
check("an update, not a game", "any more" in str(replace("PC", "F:/Game Boy Advance/Pokemon Lazarus.gba", "Pokemon Lazarus (update).gba")[1]))
try:
    srv.lib_replace_on_device({"device": "PC", "path": "F:/Game Boy Advance/Pokemon Lazarus.gba", "item": "gba/gone.gba"})
    check("a copy no longer in the library", False)
except ValueError as e:
    check("a copy no longer in the library", "any more" in str(e))
check("nothing on a device was removed by any of it", not REMOVED)
check("routed: POST /api/library/replace-on-device, for the device's owner only", srv.ACTIONS.get("/api/library/replace-on-device") is srv.lib_replace_on_device
      and srv.BY_DEVICE.get("/api/library/replace-on-device") == "device")
# do_POST handles some paths itself before it looks in the action table (the admin's NAS upload is
# /api/library/replace: the first version of this route collided with it and never ran)
SRC = open(srv.__file__, encoding="utf-8").read()
POST = SRC[SRC.index("    def do_POST(self):"):SRC.index("fn = ACTIONS.get(path)")]
early = set(re.findall(r'\bpath == "(/api/[^"]+)"', POST))
check("do_POST takes nothing from the action table first (and the scan does see the hub upload)",
      "/api/library/replace" in early and not (early & set(srv.ACTIONS)))
check("the page posts to it", 'post("/api/library/replace-on-device"' in open(os.path.join(os.path.dirname(HERE), "dashboard", "static", "index.html"), encoding="utf-8").read())

print("-- the share link keeps the old copy whole until the new one is there")
import device_links  # noqa: E402
share = tempfile.mkdtemp(prefix="rc-share-")
os.makedirs(os.path.join(share, "roms", "gba"))
old = os.path.join(share, "roms", "gba", "Pokemon Lazarus.gba")
open(old, "wb").write(b"v1" * 100)
src = os.path.join(ROOT, "v2.gba")
open(src, "wb").write(b"v2" * 200)
link = device_links.SambaLink.__new__(device_links.SambaLink)
link._local = lambda p: os.path.join(share, *p.strip("/").split("/"))
seen = []
real_copy = device_links.copy_progress
device_links.copy_progress = lambda s, d, size, progress=None: (seen.append((d, open(old, "rb").read())), real_copy(s, d, size, progress))[1]
link.send(src, "/roms/gba/Pokemon Lazarus.gba", 400)
device_links.copy_progress = real_copy
check("while copying, the old file was untouched", seen and seen[0][1] == b"v1" * 100 and seen[0][0].endswith(".rc-part"))
check("then it's the new one, and no part file is left", open(old, "rb").read() == b"v2" * 200 and not os.path.exists(old + ".rc-part"))
shutil.rmtree(share, ignore_errors=True)

print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

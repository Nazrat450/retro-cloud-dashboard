"""Sandbox test for the dashboard's ROM library: NAS scan, what each device holds, and the jobs it queues.

    python tests/test_library.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="rc-lib-test-")
ROMS = os.path.join(ROOT, "Roms")
for d in ("Nintendo DS/_BIOS", "Nintendo DS/new", "Game Boy Advance"):
    os.makedirs(os.path.join(ROMS, d))


def put(rel, n=1024):
    with open(os.path.join(ROMS, rel), "wb") as f:
        f.write(os.urandom(n))


put("Nintendo DS/Pokemon Origin HeartGold.nds", 4096)
put("Nintendo DS/Kirby Super Star Ultra (USA).nds")
put("Nintendo DS/new/Harvest Moon DS (USA).nds")
put("Nintendo DS/_BIOS/bios7.bin")
put("Nintendo DS/readme.txt")
put("Game Boy Advance/Pokemon - Emerald Version (USA).gba")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)   # its dashboard/data lives in ROOT/data, never the repo's
state = os.path.join(ROOT, "3ds.state.json")
json.dump({"device": {"seen": __import__("time").time(), "free": 10000, "roms": {"nds": {"Kirby Super Star Ultra (USA).nds": 1024, "Homebrew Hack.nds": 2048}}}},
          open(state, "w"))
server.CFG.base = {"library": {
    "root": ROMS, "transfers": os.path.join(ROOT, "transfers"),
    "systems": [{"id": "nds", "name": "Nintendo DS", "folder": "Nintendo DS", "ext": [".nds"], "platform": "nds"},
                {"id": "gba", "name": "Game Boy Advance", "folder": "Game Boy Advance", "ext": [".gba"], "platform": "gba"}],
    "devices": {"N3DS": {"name": "New 3DS", "type": "n3ds", "state": state, "systems": {"nds": "/roms/nds", "gba": "/roms/gba"}},
                "HANDHELD": {"name": "Knulli handheld", "systems": {}, "notReady": "no login yet"}}}, "platforms": []}
server.CFG.local = {}
server.SENT_FILE = os.path.join(ROOT, "sent.json")
# the save page has this game, saved under a different file name than the hub ROM
server.STATE.snapshot = {"games": [{"key": "gba:pokemonemeraldversion", "files": [{"rel": "Pokemon Emerald.sav"}], "latest": {"modified": "2026-11-01", "by": "X"}}]}

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


print("ROM library")
lib = server.library_snapshot()
files = sorted(i["file"] for i in lib["items"])
check("NAS scan finds ROMs (incl. sub-folders), skips _BIOS and other files",
      files == ["Harvest Moon DS (USA).nds", "Kirby Super Star Ultra (USA).nds", "Pokemon - Emerald Version (USA).gba", "Pokemon Origin HeartGold.nds"])
check("  counts per platform", {x["id"]: x["count"] for x in lib["systems"]} == {"nds": 3, "gba": 1})
n3 = next(d for d in lib["devices"] if d["id"] == "N3DS")
kirby = next(i for i in lib["items"] if i["file"].startswith("Kirby"))
check("the 3DS's games are listed and matched to the library", kirby.get("on") == ["N3DS"]
      and next(g for g in n3["games"] if g["file"].startswith("Kirby"))["item"] == kirby["id"])
check("  a game only on the 3DS shows as not on the hub", next(g for g in n3["games"] if g["file"] == "Homebrew Hack.nds")["item"] is None)

em = next(i for i in lib["items"] if i["system"] == "gba")
server.lib_cfg()["devices"]["N3DS"]["state"] = state
json.dump({"device": {"seen": __import__("time").time(), "free": 10 ** 9, "roms": {}}}, open(state, "w"))
r = server.lib_send({"item": em["id"], "device": "N3DS"})
j = server.load_json(os.path.join(ROOT, "transfers", r["job"] + ".json"), {})
check("send: the ROM takes the save's file name on the 3DS so the save pairs with it", j.get("dest") == "/roms/gba/Pokemon Emerald.gba" and j.get("save"))
_owner = server.device_owner
server.device_owner = lambda did: "riley" if did == "RLYS-PHONE" else _owner(did)
rly_dev = dict(next(x for x in server.lib_devices() if x["id"] == "N3DS"), id="RLYS-PHONE", type="phone")
events_before = open(server.EVENTS_FILE, encoding="utf-8").read() if os.path.exists(server.EVENTS_FILE) else ""
dj = server.load_json(os.path.join(ROOT, "transfers", server.queue_send(em, rly_dev, {})["job"] + ".json"), {})
check("  sent to someone else's device, it's matched only with their saves: never named after the admin's save, nothing put in the admin's history",
      dj.get("dest", "").endswith("/" + em["file"]) and not dj.get("save")
      and events_before == (open(server.EVENTS_FILE, encoding="utf-8").read() if os.path.exists(server.EVENTS_FILE) else ""))
with server.STATE.lock:
    _snap2 = server.STATE.snapshot
    server.STATE.snapshot = dict(_snap2, games=_snap2["games"] + [{"key": "gba:pokemonemeraldversion@riley", "files": [{"rel": "Emerald Rly.sav"}],
                                                                    "latest": {"modified": "2026-11-02", "by": "Y"}}])
os.remove(os.path.join(ROOT, "transfers", dj["id"] + ".json"))
dj = server.load_json(os.path.join(ROOT, "transfers", server.queue_send(em, rly_dev, {})["job"] + ".json"), {})
check("  and when they have a save of their own, the ROM takes their save's name (and it's their game's history that says so)",
      dj.get("dest", "").endswith("/Emerald Rly.gba") and dj.get("save")
      and '"game": "gba:pokemonemeraldversion@riley"' in open(server.EVENTS_FILE, encoding="utf-8").read().replace('"game":"', '"game": "'))
os.remove(os.path.join(ROOT, "transfers", dj["id"] + ".json"))
with server.STATE.lock:
    server.STATE.snapshot = _snap2
server.device_owner = _owner
try:
    server.lib_send({"item": em["id"], "device": "N3DS"})
    dup = False
except ValueError:
    dup = True
check("  the same game can't be queued twice", dup)
hg = next(i for i in lib["items"] if "HeartGold" in i["file"])
json.dump({"device": {"seen": __import__("time").time(), "free": 10 ** 9, "roms": {"gba": {"Pokemon Emerald.gba": 1024}}}}, open(state, "w"))
lib2 = server.library_snapshot()
check("  once it's there under the save's name it's still linked to the hub game",
      next(g for g in next(d for d in lib2["devices"] if d["id"] == "N3DS")["games"] if g["system"] == "gba")["item"] == em["id"])
r2 = server.lib_send({"item": hg["id"], "device": "N3DS"})
check("  a game with no save keeps its NAS file name", server.load_json(os.path.join(ROOT, "transfers", r2["job"] + ".json"), {})["dest"] == "/roms/nds/Pokemon Origin HeartGold.nds")
json.dump({"device": {"seen": __import__("time").time(), "free": 100, "roms": {}}}, open(state, "w"))
try:
    server.lib_send({"item": kirby["id"], "device": "N3DS"})
    space = False
except ValueError as e:
    space = "Not enough space" in str(e)
check("  refused when the 3DS reported too little space", space)
try:
    server.lib_send({"item": kirby["id"], "device": "HANDHELD"})
    nr = False
except ValueError as e:
    nr = "can't receive games yet" in str(e)
check("  a device that isn't set up says why", nr)
server.lib_cancel({"id": r2["job"]})
check("cancel a queued send", not os.path.exists(os.path.join(ROOT, "transfers", r2["job"] + ".json")))
# the bridge's whole-SD search and the installed games list
import time as _t
json.dump({"device": {"seen": _t.time(), "free": 10 ** 9,
                      "sd": [{"path": "/3ds/Homebrew Hack.nds", "size": 2048, "system": "nds"},
                             {"path": "/roms/nds/Kirby Super Star Ultra (USA).nds", "size": 1024, "system": "nds"}],
                      "titles": [{"tid": "0004000000055d00", "media": "card", "size": 1 << 30, "name": "Pokémon X", "publisher": "Nintendo"},
                                 {"tid": "00048004484e4741", "media": "nand", "size": 1 << 20, "name": None}]}}, open(state, "w"))
lib3 = server.library_snapshot()
g3 = next(d for d in lib3["devices"] if d["id"] == "N3DS")["games"]
check("ROMs found anywhere on the SD card are listed with their folder", any(g.get("path") == "/3ds/Homebrew Hack.nds" for g in g3))
check("installed / cartridge games are listed by their own name", any(g["kind"] == "title" and g["name"] == "Pokémon X" and g["media"] == "card" for g in g3)
      and any(g["kind"] == "title" and g.get("dsiware") for g in g3))
r3 = server.lib_backup({"device": "N3DS", "path": "/3ds/Homebrew Hack.nds"})
j3 = server.load_json(os.path.join(ROOT, "transfers", r3["job"] + ".json"), {})
check("back up: goes to the right library folder", j3["dest"] == os.path.join(ROMS, "Nintendo DS", "Homebrew Hack.nds") and j3["src"] == "/3ds/Homebrew Hack.nds")
try:
    server.lib_backup({"device": "N3DS", "path": "/roms/nds/Kirby Super Star Ultra (USA).nds"})
    have = False
except ValueError:
    have = True
check("  refused when the hub already has it", have)
r4 = server.lib_remove({"device": "N3DS", "path": "/roms/nds/Kirby Super Star Ultra (USA).nds"})
check("remove: queued for the 3DS", server.load_json(os.path.join(ROOT, "transfers", r4["job"] + ".json"), {})["dest"] == "/roms/nds/Kirby Super Star Ultra (USA).nds")
try:
    server.lib_remove({"device": "N3DS", "path": "/luma/config.ini"})
    bad = False
except ValueError:
    bad = True
check("  only games the 3DS reported can be removed (not any file)", bad)

# ---- mods and the GodMode9 backup list
mods = os.path.join(ROOT, "Mods")
os.makedirs(os.path.join(mods, "PR", "standard", "v100", "3ds"))
for fn in ("code.bps", "code_faster_aim.bps", "exheader.bin"):
    open(os.path.join(mods, "PR", "standard", "v100", "3ds", fn), "wb").write(b"x")
json.dump({"name": "Project Restoration", "titleIds": ["0004000000125600"], "variants": [{"id": "standard", "name": "Standard"}],
           "gameVersions": [{"id": "v100", "name": "1.0"}], "options": [{"id": "faster-aim", "replaces": {"code.bps": "code_faster_aim.bps"}}],
           "targets": {"3ds": {"from": "{variant}/{gameVersion}/3ds", "files": ["code.bps", "exheader.bin"], "to": "/luma/titles/{tid}"}}},
          open(os.path.join(mods, "PR", "mod.json"), "w"))
server.lib_cfg()["mods"] = mods
check("mods on the hub are offered in the library", [m["name"] for m in server.library_snapshot()["mods"]] == ["Project Restoration"])
r = server.lib_mod({"device": "N3DS", "mod": "PR", "tid": "0004000000125600", "variant": "standard", "gameVersion": "v100", "options": ["faster-aim"]})
jm = server.load_json(os.path.join(ROOT, "transfers", r["job"] + ".json"), {})
check("installing a mod queues its files for /luma/titles/<title id>, with options swapped in",
      [os.path.basename(f["src"]) for f in jm["files"]] == ["code_faster_aim.bps", "exheader.bin"]
      and jm["files"][0]["dest"] == "/luma/titles/0004000000125600/code.bps")
try:
    server.lib_mod({"device": "N3DS", "mod": "PR", "tid": "0004000000055D00"})
    wrong = False
except ValueError:
    wrong = True
check("  a mod can't be put on a different game", wrong)
server.GM9_FILE = os.path.join(ROOT, "gm9.json")
r = server.lib_gm9({"device": "N3DS", "tid": "0004000000125600", "media": "card", "name": "Majora's Mask 3D", "size": 10})
r = server.lib_gm9({"device": "N3DS", "tid": "0004000000154d00", "media": "sd", "name": "Hometown Story", "size": 10})
scripts = [x for x in server.list_transfers() if x["kind"] == "gm9script" and x["state"] == "queued"]
txt = scripts[0]["text"] if scripts else ""
check("GodMode9 backup list -> one script; a cartridge (size unknown until read) runs on its own first",
      len(scripts) == 1 and "find C:/*.3ds CART0" in txt and "00154d00" not in txt.split("# Retro Cloud")[1].split("echo")[1]
      and txt.count("buildcia") == 1 and txt.rstrip().endswith("reboot"))
dump = {"system": "3ds", "gid": "3ds:0004000000177000", "name": "0004000000177000 v00.trim", "rel": "0004000000177000_v00.trim.standard.cia"}
check("a GodMode9 cartridge backup named only by its title ID goes to Steam (and its art search) under the game's real name",
      server.game_title(dump) == "The Legend of Zelda: Tri Force Heroes")
st_dev = json.load(open(state))
st_dev.setdefault("device", {})["dsCard"] = True
json.dump(st_dev, open(state, "w"))
ds_tile = [g for g in next(d for d in server.library_snapshot()["devices"] if d["id"] == "N3DS")["games"] if g.get("dscart")]
check("a DS cartridge in the 3DS shows as a 'DS game card' to click and back up", len(ds_tile) == 1 and ds_tile[0]["media"] == "card"
      and ds_tile[0]["system"] == "nds" and ds_tile[0]["tid"] == "dscart")
st_dev["device"]["dsCard"] = {"code": "ADAE", "title": "POKEMON D"}
json.dump(st_dev, open(state, "w"))
ds_tile = [g for g in next(d for d in server.library_snapshot()["devices"] if d["id"] == "N3DS")["games"] if g.get("dscart")]
check("  named as the official list names its game code", ds_tile[0]["name"] == "Pokemon - Diamond Version" and ds_tile[0]["code"] == "ADAE")
check("  and not on the hub until it's been backed up", ds_tile[0]["item"] is None)
put("Nintendo DS/Pokemon - Diamond Version (USA).nds")   # the backup lands on the hub under its official name
server.LIB.update(items=server.scan_library())
ds_tile = [g for g in next(d for d in server.library_snapshot()["devices"] if d["id"] == "N3DS")["games"] if g.get("dscart")]
nas = next((i for i in server.LIB["items"] if i["file"] == "Pokemon - Diamond Version (USA).nds"), None)
check("  once backed up, the cartridge shows as on the hub (the same game as the hub copy)", nas is not None and ds_tile[0]["item"] == nas["id"]
      and ds_tile[0]["gid"] == nas.get("gid"))
check("  else by the title in its header, else just 'DS game card'", server.ds_card_name({"code": "ZZZZ", "title": "HOMEBREW GAME"}) == "Homebrew Game"
      and server.ds_card_name({}) == "DS game card")
st_dev["device"]["dsCard"] = False
json.dump(st_dev, open(state, "w"))
r = server.lib_gm9({"device": "N3DS", "tid": "dscart"})
dse = next(e for e in r["entries"] if e["tid"] == "dscart")
txt = server.gm9_script([dse])
check("a DS cartridge on the backup list: the script copies its game (untrimmed, as the official lists know it) and its save, if it has one",
      dse["kind"] == "dscart" and "find -f C:/*.nds DSCART0" in txt and 'cp -w "$[DSCART0]" "0:/gm9/out/$[DSNAME0]"' in txt
      and "if find C:/*.sav DSSAV0" in txt and "end" in txt.split("DSSAV0")[-1] and "the DS cartridge" in txt and "buildcia" not in txt)
st_dev = json.load(open(state))
st_dev.setdefault("device", {})["lastDsDump"] = dse["added"] - 5
json.dump(st_dev, open(state, "w"))
devs3 = [{"id": "N3DS", "type": "n3ds", "state": state, "free": 10 ** 10}]
check("  it stays on the list until a DS dump reaches the hub...", any(e["tid"] == "dscart" for e in server.gm9_progress({}, devs3)))
st_dev["device"]["lastDsDump"] = dse["added"] + 5
json.dump(st_dev, open(state, "w"))
check("  ...then leaves it", not any(e["tid"] == "dscart" for e in server.gm9_progress({}, devs3)))
server.lib_gm9({"device": "N3DS", "clear": True})
txt = server.gm9_script([{"tid": "000480044b513956", "media": "nand", "name": "Four Swords Anniversary Edition", "size": 10}])
check("DSiWare is backed up from the DSi part of the NAND (2:/title/00030004/...), not the SD card",
      "find 2:/title/00030004/4b513956/content/*.tmd T0" in txt and "A:/title/00048004" not in txt)
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
big = {"tid": "000400000009f100", "media": "sd", "name": "Fire Emblem: Awakening", "size": 1153171456}
server.gm9_write([big], {"id": "N3DS", "free": 270467072})
q = [x for x in server.list_transfers() if x["state"] == "queued"]
check("nothing on the list fits the SD card: the script stays in GodMode9's menu and says why, instead of being removed",
      len(q) == 1 and q[0]["kind"] == "gm9script" and "not enough space" in q[0]["text"] and "buildcia" not in q[0]["text"]
      and all(len(ln) < 512 for ln in q[0]["text"].splitlines()))
server.gm9_write([], {"id": "N3DS", "free": 270467072})
q = [x for x in server.list_transfers() if x["state"] == "queued"]
check("  an empty list leaves a script that says how to add games", len(q) == 1 and "nothing to back up" in q[0]["text"])
# a game card reports no size, but an earlier backup of it says how big it is (its NAS copy may be deleted since)
server.DUMP_SIZES_FILE = os.path.join(ROOT, "dump-sizes.json")
done = server.new_job("collect", "N3DS", name="Smash", dest="//NAS/Roms/Nintendo 3DS/Super Smash Bros. (00040000000EE000).cia", size=1393173504)
done["state"] = "done"; json.dump(done, open(os.path.join(server.transfers_dir(), done["id"] + ".json"), "w"))
smash = {"tid": "00040000000ee000", "media": "card", "name": "Super Smash Bros. for Nintendo 3DS", "size": 0}
server.gm9_write([smash], {"id": "N3DS", "free": 1015 * 2 ** 20})
q = [x for x in server.list_transfers() if x["state"] == "queued"]
check("a game card too big for the SD card (size from its earlier backup) isn't attempted: the script says why",
      len(q) == 1 and "not enough space" in q[0]["text"] and "buildcia" not in q[0]["text"] and server.known_size("00040000000ee000") == 1393173504)
server.gm9_write([smash], {"id": "N3DS", "free": 1600 * 2 ** 20})
q = [x for x in server.list_transfers() if x["state"] == "queued"]
check("  with room it runs, and a failed backup explains itself on the 3DS (not just 'build CIA failed')",
      len(q) == 1 and "buildcia" in q[0]["text"] and "set ERRORMSG" in q[0]["text"] and "1329 MB" in q[0]["text"]
      and max(len(ln) for ln in q[0]["text"].splitlines()) < 200)
# a full, untrimmed cartridge image of the same game must not set the size: the .cia GodMode9 writes is what counts
big = server.new_job("collect", "N3DS", name="Smash", dest="//NAS/Roms/Nintendo 3DS/00040000000EE000 Smash (full).3ds", size=4 * 2 ** 30)
big["state"] = "done"; json.dump(big, open(os.path.join(server.transfers_dir(), big["id"] + ".json"), "w"))
check("  a bigger untrimmed .3ds of the same game doesn't change the planned size (the .cia's)",
      server.known_size("00040000000ee000") == 1393173504)
# a bridge that's running but silent for longer than its hangAfter is restarted; one that's reporting is left alone
ran, real_run = [], server.subprocess.run
server.subprocess.run = lambda args, **kw: ran.append(args)
server.CFG.base["bridges"] = [{"id": "3ds", "script": "threeds_bridge.py", "task": "RetroCloud 3DS Bridge", "hangAfter": 600, "log": "../x.log"}]
server.STARTED -= 3600
server.STATE.heartbeats["3ds"] = {"t": __import__("time").time() - 60}
server.restart_hung_bridges()
check("watchdog: a bridge that reported a minute ago is left alone", not ran)
server.STATE.heartbeats["3ds"] = {"t": __import__("time").time() - 1200}
server.restart_hung_bridges()
check("  one silent for 20 minutes is stopped and its task started again", len(ran) == 1 and "Stop-Process" in ran[0][-1]
      and "Start-ScheduledTask -TaskName 'RetroCloud 3DS Bridge'" in ran[0][-1])
check("  the stop only matches the bridge's own process, never the PowerShell doing the restart (it names the script too)",
      "$_.ProcessId -ne $PID" in ran[0][-1] and "-notlike '*Get-CimInstance*'" in ran[0][-1])
server.restart_hung_bridges()
check("  and not again straight away", len(ran) == 1)
T0 = __import__("time").time()
for i in range(3):   # it keeps hanging: two more restarts an hour apart from each other's wait, then it's left alone
    server.LAST_KICK["3ds"] = 0
    server.restart_hung_bridges()
check("  restarted 3 times in an hour, the 4th time it's left alone and raised as a Problem",
      len(ran) == 3 and any(k == "bridgeloop:3ds" for k in server.problems.open_keys()))
server.STATE.heartbeats["3ds"] = {"t": __import__("time").time() - 10}
server.restart_hung_bridges()
check("  once it reports again the Problem clears", "bridgeloop:3ds" not in server.problems.open_keys())
server.KICKS["3ds"] = [T0 - 4000] * 3
server.STATE.heartbeats["3ds"] = {"t": __import__("time").time() - 1200}
server.LAST_KICK["3ds"] = 0
server.restart_hung_bridges()
check("  restarts older than an hour don't count", len(ran) == 4)
server.subprocess.run = real_run
many = [{"tid": "00040000%08x" % (0x70000 + i * 0x100), "media": "sd", "name": f"Pokémon Game {i} With A Long Name", "size": 15 * 2 ** 20}
        for i in range(30)]
run = server.gm9_batch(many, 389 * 2 ** 20)
check("a long list is split into runs that fit the SD card's free space (with a margin)",
      0 < len(run) < 30 and sum(e["size"] for e in run) <= 389 * 2 ** 20 - server.GM9_MARGIN)
s30 = server.gm9_script(many)
check("  GodMode9 can read every line of the script (its limit is a few hundred characters)",
      max(len(ln) for ln in s30.splitlines()) < 200 and "back up 30 games (450 MB)" in s30)

server.LOCAL_FILE = os.path.join(ROOT, "local.json")
kpath = "/roms/nds/Kirby Super Star Ultra (USA).nds"
server.lib_role({"device": "N3DS", "path": kpath, "role": "app"})
kg = next(g for g in next(d for d in server.library_snapshot()["devices"] if d["id"] == "N3DS")["games"] if g.get("path") == kpath)
check("'not a game' moves a device's file to its apps list, and it's remembered", kg["role"] == "app" and kg["marked"]
      and server.load_json(server.LOCAL_FILE, {})["roles"].get("N3DS|" + kpath) == "app")
server.lib_role({"device": "N3DS", "path": kpath, "role": "game"})
kg = next(g for g in next(d for d in server.library_snapshot()["devices"] if d["id"] == "N3DS")["games"] if g.get("path") == kpath)
check("  and 'it's a game' brings it back", kg["role"] == "game")
try:
    server.lib_role({"device": "N3DS", "path": "/luma/config.ini", "role": "app"})
    bad = False
except ValueError:
    bad = True
check("  only files the device reported can be marked", bad)

import time as _t  # noqa: E402
began = _t.time()
server.LIB.update(items=server.scan_library(), built=began, scanning=False)
put("Nintendo DS/Landed During Scan (USA).nds")   # a backup that arrives while that scan was still running...
server.save_json(os.path.join(server.transfers_dir(), "landed.json"),
                 {"id": "landed", "kind": "collect", "device": "N3DS", "state": "done", "name": "x", "dest": "x",
                  "created": server.datetime.fromtimestamp(began + 1).astimezone().isoformat(),
                  "updated": server.datetime.fromtimestamp(began + 1).astimezone().isoformat()})
server.LIB["built"] = began   # ...stamped with when the scan began
check("a backup that lands while the hub is being read shows on the next request",
      any(i["file"] == "Landed During Scan (USA).nds" for i in server.library_items()))
os.remove(os.path.join(server.transfers_dir(), "landed.json"))
server.warm_library()
check("the library is read when the dashboard starts, so the first visit doesn't wait", server.LIB["built"] > 0 and server.LIB["items"])
cached = json.dumps(server.LIB["items"], sort_keys=True)
server.library_snapshot()
server.library_snapshot()
check("  working out what each device holds never changes the cached library (no stale 'on this device' left behind)",
      json.dumps(server.LIB["items"], sort_keys=True) == cached)
_lib_was = dict(server.LIB)
_real_scan = server.scan_library
server.scan_library = lambda identify=False: (_ for _ in ()).throw(RuntimeError("bad file"))
server.LIB.update(built=0.0, items=[], scanning=False)
server.LIB_READY.clear()
t0 = server.time.time()
got = server.library_items()
check("  a first read that fails doesn't leave the ROMs tab waiting: it answers at once and tries again next time",
      got == [] and not server.LIB["scanning"] and server.LIB_READY.is_set() and "bad file" in server.LIB["error"] and server.time.time() - t0 < 5)
server.scan_library = _real_scan
server.LIB.update(_lib_was)
# a restart: the last listing answers at once and the hub is read again behind it (the first listing used to take
# over a minute on the hub, and the ROMs tab and every game page waited for it)
_saved = server.load_json(server.LIB_SAVED_FILE, None)
check("each finished listing is kept for the next start", bool(_saved and _saved.get("items") and _saved.get("built")))
_lib_was2, _slow = dict(server.LIB), threading.Event()
server.scan_library = lambda identify=False: _slow.wait(10) and _real_scan(identify)
server.LIB.update(built=0.0, items=[], scanning=False, restoreTried=False, restored=False)
server.LIB_READY.clear()
t0 = server.time.time()
got = server.library_items()
check("  after a restart it answers at once, while the hub is read again",
      server.time.time() - t0 < 2 and len(got) == len(_saved["items"]) and server.LIB["scanning"] and server.LIB["restored"])
_slow.set()
for _ in range(100):
    if not server.LIB["scanning"]:
        break
    server.time.sleep(0.05)
check("  and the fresh listing then takes its place", not server.LIB["scanning"] and not server.LIB["restored"] and server.LIB["built"] >= t0 - 1)
server.scan_library = _real_scan
server.LIB.update(_lib_was2)
_real_items = server.library_items
server.library_items = lambda force=False: (_ for _ in ()).throw(OSError("NAS not there yet"))
server.warm_library()   # a NAS that isn't up yet doesn't stop the dashboard starting
server.library_items = _real_items

print("Formats: converting for a device, once")
import struct  # noqa: E402
sys.path.insert(0, os.path.join(REPO, "dashboard"))
import romid as romid_mod  # noqa: E402
os.makedirs(os.path.join(ROMS, "Nintendo 3DS"))
cia = bytearray(0x6000)   # a decrypted .cia: header, cert, ticket, TMD (one plain content), then an NCCH marked NoCrypto
al = lambda x: (x + 63) & ~63
struct.pack_into("<IHHIIII", cia, 0, 0x2020, 0, 0, 0xA00, 0x350, 0xB34, 0)
tmd_off = al(0x2020) + al(0xA00) + al(0x350)
struct.pack_into(">I", cia, tmd_off, 0x10004)
cia[tmd_off + 0x18C:tmd_off + 0x194] = bytes.fromhex("0004000000099c00")
nc = tmd_off + al(0xB34)
cia[nc + 0x100:nc + 0x104] = b"NCCH"; cia[nc + 0x18F] = 4
open(os.path.join(ROMS, "Nintendo 3DS", "0004000000099C00 Harvest Moon (CTR-N-QASP) (E) (v0.0.0).standard.cia"), "wb").write(bytes(cia))
fake = os.path.join(ROOT, "makerom.bat")   # stands in for makerom: copies the input to the -o file
open(fake, "w").write('@echo off\r\ncopy /y "%~2" "%~4" >nul\r\n')
server.CFG.base["library"]["systems"].append({"id": "3ds", "name": "Nintendo 3DS", "folder": "Nintendo 3DS", "ext": [".3ds", ".cia", ".cci", ".cxi"], "platform": "3ds"})
server.CFG.base["library"]["devices"]["PHONE"] = {"name": "Android Phone", "type": "phone", "systems": {"3ds": "/ROMs/3DS"}, "accepts": {"3ds": [".3ds", ".cci", ".cxi"]}}
server.CFG.base["library"]["makerom"] = fake
server.CONVERTED_FILE = os.path.join(ROOT, "converted.json")
server.IDS_FILE = os.path.join(ROOT, "ids.json")
server.IDS["map"] = None
server.LIB.update(items=server.scan_library(identify=True), built=__import__("time").time(), scanning=False)
cia_it = next(i for i in server.library_items() if i["file"].endswith(".cia"))
r = server.lib_send({"item": cia_it["id"], "device": "PHONE"})
check("a .cia for the phone (Azahar boots cartridge images) -> a conversion to .3ds is queued, not a send", r.get("converting") == ".3ds")
import threading  # noqa: E402
threading.Thread(target=server.convert_worker, daemon=True).start()
server.CONVERT_WAKE.set()
import time  # noqa: E402
for _ in range(50):
    jobs = {x["kind"]: x for x in server.list_transfers() if x.get("device") == "PHONE"}
    if jobs.get("convert", {}).get("state") in ("done", "failed"):
        break
    time.sleep(0.2)
made = os.path.join(ROMS, "Nintendo 3DS", "0004000000099C00 Harvest Moon (CTR-N-QASP) (E) (v0.0.0).standard.3ds")
check("  the hub converts it and keeps the copy on the hub next to the original",
      jobs.get("convert", {}).get("state") == "done" and os.path.exists(made), )
check("  then the converted copy is what's sent", jobs.get("send", {}).get("src") == made and jobs["send"]["dest"].endswith(".3ds"))
items = server.scan_library()
mi = next((i for i in items if i["file"].endswith(".3ds")), {})
check("  in the library it's another file of the same game, labelled as made from the .cia",
      mi.get("gid") == cia_it["gid"] and "made from the .cia" in mi.get("label", ""))
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
server.LIB.update(items=server.scan_library(), built=time.time(), scanning=False)
again = server.pick_format(cia_it, "PHONE")
check("next time the stored copy is used: no second conversion", again[1] is None and again[0]["file"].endswith(".3ds"))
check("a device that plays anything gets the file as it is", server.pick_format(cia_it, "N3DS") == (cia_it, None))


def make_cia(name, tid, contents=1):
    """A decrypted .cia with this title ID and number of contents (the first an NCCH marked NoCrypto)."""
    tmd_size = 0xB04 + contents * 0x30
    b = bytearray(al(0x2020) + al(0xA00) + al(0x350) + al(tmd_size) + 0x400 * contents)
    struct.pack_into("<IHHIIII", b, 0, 0x2020, 0, 0, 0xA00, 0x350, tmd_size, 0)
    t = al(0x2020) + al(0xA00) + al(0x350)
    struct.pack_into(">I", b, t, 0x10004)
    b[t + 0x18C:t + 0x194] = bytes.fromhex(tid)
    struct.pack_into(">H", b, t + 0x1DE, contents)
    for i in range(contents):
        struct.pack_into(">IHHQ", b, t + 0xB04 + i * 0x30, i, i, 0, 0x400)
    n = t + al(tmd_size)
    b[n + 0x100:n + 0x104] = b"NCCH"; b[n + 0x18F] = 4
    p = os.path.join(ROMS, "Nintendo 3DS", name)
    open(p, "wb").write(bytes(b))
    return p


def wait_jobs(device):
    for _ in range(50):
        jobs = {x["kind"]: x for x in server.list_transfers() if x.get("device") == device}
        if jobs.get("convert", {}).get("state") in ("done", "failed") or ("send" in jobs and "convert" not in jobs):
            return jobs
        time.sleep(0.2)
    return jobs


upd_p = make_cia("0004000E00099C00 Harvest Moon (CTR-U-QASP) (E) (v1.1.0).standard.cia", "0004000e00099c00")
big_p = make_cia("0004000000077700 Big Game (CTR-P-BIGP) (E) (v0.0.0).standard.cia", "0004000000077700", contents=9)
check("makerom's own rule: a game becomes a cartridge image, an update or a game with 9 contents doesn't",
      romid_mod.cia_can_be_cci(made.replace(".3ds", ".cia")) is True and romid_mod.cia_can_be_cci(upd_p) is False
      and romid_mod.cia_can_be_cci(big_p) is False and romid_mod.cia_can_be_cci(os.path.join(ROOT, "nope.cia")) is None)
server.LIB.update(items=server.scan_library(identify=True), built=time.time(), scanning=False)
upd_it = next(i for i in server.library_items() if i["file"] == os.path.basename(upd_p))
r = server.lib_send({"item": upd_it["id"], "device": "PHONE"})
jobs = wait_jobs("PHONE")
check("an update .cia for the phone isn't converted (makerom can't make a cartridge image of one): the .cia itself is sent",
      "converting" not in r and "convert" not in jobs and jobs.get("send", {}).get("src") == upd_p and jobs["send"]["dest"].endswith(".cia"))
st_p = os.path.join(ROOT, "phone-state.json")
server.save_json(st_p, {"device": {"sd": [{"path": jobs["send"]["dest"], "system": "3ds"}]}})
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
server.drop_unplayable(next(i for i in server.library_items() if i["file"].endswith(".3ds")), {"id": "PHONE", "state": st_p})
check("  sending the game later doesn't take its update off the phone", not server.list_transfers())
big_it = next(i for i in server.library_items() if i["file"] == os.path.basename(big_p))
r = server.lib_send({"item": big_it["id"], "device": "PHONE"})
server.CONVERT_WAKE.set()
jobs = wait_jobs("PHONE")
check("a game makerom refuses to convert goes as the .cia instead of failing",
      r.get("converting") == ".3ds" and jobs.get("convert", {}).get("state") == "done" and jobs.get("send", {}).get("src") == big_p
      and not os.path.exists(big_p[:-4] + ".3ds"))
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
for _ in range(300):   # the finished conversion started a library read in the background: let it end before moving on
    if not server.LIB["scanning"]:
        break
    time.sleep(0.1)
for p in (upd_p, big_p):
    os.remove(p)
server.LIB.update(items=server.scan_library(), built=time.time(), scanning=False)

# GBA games to a 3DS: a Virtual Console title, built once (gba2cia) and kept on the hub; any other device gets the ROM
GBA_CALLS = []
_real_run = server.subprocess.run
def fake_run(args, **kw):
    if args and args[0] == server.GBA2CIA:
        GBA_CALLS.append(args)
        out = args[args.index("-o") + 1]
        open(out, "wb").write(b"CIA:" + open(args[2], "rb").read()[:16])
        tid = args[args.index("--title-id") + 1] if "--title-id" in args else "0004000000F35100"
        return types.SimpleNamespace(returncode=0, stdout="Mode         Virtual Console" + chr(10) + f"Title ID     {tid.upper()}" + chr(10) + "Wrote x" + chr(10), stderr="")
    return _real_run(args, **kw)
import types  # noqa: E402
server.subprocess.run = fake_run
server.GBA2CIA = os.path.join(ROOT, "gba2cia.exe")
open(server.GBA2CIA, "wb").write(b"x")
server.VC_TITLES = os.path.join(ROOT, "vc-titles.json")
gdir = os.path.join(ROMS, "Game Boy Advance")
open(os.path.join(gdir, "Pokemon Water Blue.gba"), "wb").write(b"WATERBLUE-ROM-0123456789" * 8)
open(os.path.join(gdir, "Pokemon Sea Hack.gba"), "wb").write(b"SEAHACK-ROM-0123456789xx" * 8)
server.LIB.update(items=server.scan_library(), built=time.time(), scanning=False)
wb = next(i for i in server.library_items() if i["file"] == "Pokemon Water Blue.gba")
sh = next(i for i in server.library_items() if i["file"] == "Pokemon Sea Hack.gba")
def wait_jobs(device, kind, n=1):
    for _ in range(50):
        js = [x for x in server.list_transfers() if x.get("device") == device and x.get("kind") == kind]
        if len(js) >= n:
            return js
        time.sleep(0.2)
    return []
r = server.lib_send({"item": wb["id"], "device": "N3DS"})
conv = next(x for x in server.list_transfers() if x.get("kind") == "convert" and x.get("item") == wb["id"])
check("a GBA game for a 3DS with no 3DS version yet: one is built on the hub (the ROM isn't copied over)",
      r.get("vc") and conv["how"] == "gba2cia" and not any(x.get("kind") == "send" and x.get("item") == wb["id"] for x in server.list_transfers()))
inst = wait_jobs("N3DS", "install")
cia = os.path.join(gdir, "_3DS Virtual Console", "Pokemon Water Blue.cia")
meta = server.load_json(os.path.join(gdir, "_3DS Virtual Console", "Pokemon Water Blue.json"), {})
check("  built with the game's name, kept beside the ROM on the hub, then installed", inst and inst[0]["src"] == cia and os.path.exists(cia)
      and inst[0]["vc"]["tid"] == "0004000000f35100" and inst[0]["vc"]["base"] == "Pokemon Water Blue"
      and GBA_CALLS[0][GBA_CALLS[0].index("-t") + 1] == "Pokemon Water Blue" and meta.get("titleId") == "0004000000f35100")
check("  the converter is started for the build and has finished (nothing left running)", len(GBA_CALLS) == 1 and not os.path.exists(cia + ".rc-part"))
check("  the cached 3DS version isn't listed as a game of its own", not any("_3DS Virtual Console" in i["rel"] for i in server.scan_library()))
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
server.lib_send({"item": wb["id"], "device": "N3DS"})
check("sending it again (to any 3DS): the stored 3DS version is installed, nothing rebuilt",
      len(GBA_CALLS) == 1 and [x["kind"] for x in server.list_transfers()] == ["install"])
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
server.lib_send({"item": sh["id"], "device": "N3DS"})
inst = wait_jobs("N3DS", "install")
check("  another game whose built title ID is already taken gets the next free one",
      len(GBA_CALLS) == 3 and inst and inst[0]["vc"]["tid"] == "0004000000f00000")
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
other = dict(next(x for x in server.lib_devices() if x["id"] == "N3DS"), type="handheld")   # same folders, not a 3DS
server.queue_send(wb, other, {})
check("a GBA game for any other device: the ROM itself, as before", [x["kind"] for x in server.list_transfers()] == ["send"]
      and server.list_transfers()[0]["dest"].endswith(".gba"))
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
server.subprocess.run = _real_run

# GB / GBC games to a 3DS: their own 3DS title with the game built in, made once and kept on the hub
server.CFG.base["library"]["systems"].append({"id": "gb", "name": "Game Boy", "short": "GB", "folder": "Game Boy", "ext": [".gb"]})
os.makedirs(os.path.join(ROMS, "Game Boy"), exist_ok=True)
open(os.path.join(ROMS, "Game Boy", "Pokemon Yellow.gb"), "wb").write(b"YELLOW-ROM" * 40)
GB_CALLS = []
class FakeFwd:
    @staticmethod
    def gba_available():
        return True
    @staticmethod
    def build_gb(rom, rom_name, uid, name, art, system, saves):
        GB_CALLS.append((rom, rom_name, uid, name, system, saves))
        return b"GBCIA:" + rom_name.encode(), name
_real_fwd = server.gb_forwarder
server.gb_forwarder = lambda: FakeFwd
server.LIB.update(items=server.scan_library(), built=time.time(), scanning=False)
yel = next(i for i in server.library_items() if i["file"] == "Pokemon Yellow.gb")
r = server.lib_send({"item": yel["id"], "device": "N3DS"})
inst = wait_jobs("N3DS", "install")
ycia = os.path.join(ROMS, "Game Boy", "_3DS Virtual Console", "Pokemon Yellow.cia")
check("a GB game for a 3DS: its own 3DS title with the game built in is made and installed (no ROM copied over)",
      r.get("vc") and inst and inst[0]["src"] == ycia and open(ycia, "rb").read() == b"GBCIA:Pokemon Yellow.gb"
      and not any(x.get("kind") == "send" for x in server.list_transfers()))
check("  it carries the ROM under the save's name, saving into /roms/gb/saves (synced with the GB cloud save)",
      GB_CALLS and GB_CALLS[0][0] == b"YELLOW-ROM" * 40 and GB_CALLS[0][1] == "Pokemon Yellow.gb" and GB_CALLS[0][5] == "/roms/gb/saves"
      and inst[0]["vc"] == {"base": "Pokemon Yellow", "item": yel["id"], "name": "Pokemon Yellow", "system": "gb", "tid": "000400000fe00000"})
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
server.lib_send({"item": yel["id"], "device": "N3DS"})
check("  sent again: the stored 3DS title is installed, nothing made again", len(GB_CALLS) == 1 and [x["kind"] for x in server.list_transfers()] == ["install"])
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
server.queue_send(yel, dict(next(x for x in server.lib_devices() if x["id"] == "N3DS"), type="handheld", systems={"gb": "/roms/gb"}), {})
check("  to any other device it's the ROM, as before", [x["kind"] for x in server.list_transfers()] == ["send"]
      and server.list_transfers()[0]["dest"].endswith(".gb"))
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
check("  its window lists the 3DS title beside the ROM",
      next(i for i in server.library_snapshot()["items"] if i["id"] == yel["id"]).get("vc", {}).get("titleId") == "000400000fe00000")
server.gb_forwarder = _real_fwd

# 3DS game updates: the 3DS's newer update goes on the GodMode9 list; once on the hub it's unpacked into the owner's
# Azahar cloud folder (where Azahar keeps installed updates), so the PC and phone get the same version
def fake_cia(tid, version, content=b"UPDATE-CONTENT", encrypted=False):
    al = lambda x: (x + 63) & ~63
    hdr, cert, tik = 0x2020, 0xA00, 0x350
    tmd = bytearray(0xB04 + 0x30)
    tmd[0:4] = (0x10004).to_bytes(4, "big")
    tmd[0x18C:0x194] = bytes.fromhex(tid)
    tmd[0x1DC:0x1DE] = version.to_bytes(2, "big")
    tmd[0x1DE:0x1E0] = (1).to_bytes(2, "big")
    tmd[0xB04:0xB08] = (5).to_bytes(4, "big")
    tmd[0xB08:0xB0A] = (0).to_bytes(2, "big")
    tmd[0xB0A:0xB0C] = (1 if encrypted else 0).to_bytes(2, "big")
    tmd[0xB0C:0xB14] = len(content).to_bytes(8, "big")
    out = bytearray(al(hdr) + al(cert) + al(tik))
    out[0:4], out[8:12], out[0x0C:0x10], out[0x10:0x14] = (hdr.to_bytes(4, "little"), cert.to_bytes(4, "little"),
                                                           tik.to_bytes(4, "little"), len(tmd).to_bytes(4, "little"))
    out += tmd
    out += b"\0" * (al(len(out)) - len(out))
    return bytes(out + content)
UT = "0004000e001aa900"
V22 = (2 << 10) | (2 << 4)
cloud3 = os.path.join(ROOT, "cloud3ds")
_real_fp = server.folder_path
server.folder_path = lambda fid: cloud3 if fid.startswith("3ds-citra") else _real_fp(fid)
stj = json.load(open(state))
stj.setdefault("device", {})["updates"] = [{"tid": UT, "version": V22, "size": 4096}]
stj["device"]["titles"] = [{"tid": "00040000001aa900", "media": "sd", "size": 1, "name": "Dragon Ball Fusions"}]
json.dump(stj, open(state, "w"))
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
rows = server.update_rows()
check("an update on the 3DS that the hub doesn't have: shown with its versions, waiting for a GodMode9 backup",
      len(rows) == 1 and rows[0]["state"] == "backup" and rows[0]["name"] == "Dragon Ball Fusions" and rows[0]["ver3ds"] == "v2.2.0"
      and rows[0]["vNas"] is None)
server.updates_tick()
gm = server.load_json(server.gm9_file("N3DS"), {}).get("entries", [])
check("  it goes on that 3DS's GodMode9 backup list by itself, by version", any(e["tid"] == UT and e.get("kind") == "update" and e.get("version") == V22
                                                                              and "v2.2.0" in e["name"] for e in gm))
upd_dir = os.path.join(ROMS, "Nintendo 3DS")
open(os.path.join(upd_dir, "Fusions Update v1.cia"), "wb").write(fake_cia(UT, 1 << 4, b"OLD-UPDATE"))
server.LIB.update(items=server.scan_library(identify=True), built=time.time(), scanning=False)
check("  an older update on the hub doesn't count: still to be backed up", server.update_rows()[0]["state"] == "backup")
lib = server.library_snapshot()
check("  and it stays on the GodMode9 list until that version reaches the hub",
      any(e["tid"] == UT for e in server.load_json(server.gm9_file("N3DS"), {}).get("entries", [])))
open(os.path.join(upd_dir, "Fusions Update v2.cia"), "wb").write(fake_cia(UT, V22, b"NEW-UPDATE-DATA"))
server.LIB.update(items=server.scan_library(identify=True), built=time.time(), scanning=False)
check("the GodMode9 backup has landed on the hub: next it's copied to the cloud", server.update_rows()[0]["state"] == "copying")
server.library_snapshot()
check("  and it leaves the GodMode9 list", not any(e["tid"] == UT for e in server.load_json(server.gm9_file("N3DS"), {}).get("entries", [])))
server.updates_tick()   # no Syncthing here: the cloud folder's ignore for updates can't be checked
time.sleep(0.5)
check("  not unpacked into the cloud folder until its Syncthing ignores updates (or every device would get it)",
      server.update_rows()[0]["state"] == "copying")
st_ignores = {}


def fake_st_call(method, path, body=None, timeout=10):
    if path == "/rest/config/folders":
        return [{"id": "3ds-citra"}, {"id": "3ds-citra@riley"}, {"id": "gba-mgba"}]
    fid = server.urllib.parse.parse_qs(server.urllib.parse.urlparse(path).query)["folder"][0]
    if method == "POST":
        st_ignores[fid] = body["ignore"]
    return {"ignore": st_ignores.get(fid, ["(?i)*.tmp"])}


real_st_call = server.ST.call
server.ST.call = fake_st_call
server.updates_tick()
check("  the Azahar cloud folders' Syncthing ignores updates and DLC, keeping what it already ignored",
      set(st_ignores) == {"3ds-citra", "3ds-citra@riley"} and st_ignores["3ds-citra"][0] == "(?i)*.tmp"
      and "(?i)/Nintendo 3DS/*/*/title/0004000e" in st_ignores["3ds-citra"])
for _ in range(50):
    if server.update_rows()[0]["state"] == "done":
        break
    time.sleep(0.1)
cdir = os.path.join(cloud3, "Nintendo 3DS", "0" * 32, "0" * 32, "title", "0004000e", "001aa900", "content")
check("  unpacked into the owner's Azahar cloud folder as Azahar's Install CIA lays it out (TMD + content), ready for the devices that have the game",
      server.update_rows()[0]["state"] == "done" and sorted(os.listdir(cdir)) == ["00000000.tmd", "00000005.app"]
      and open(os.path.join(cdir, "00000005.app"), "rb").read() == b"NEW-UPDATE-DATA" and server.cloud_version(server.admin_id(), UT) == V22)
check("  nothing left half-written beside it", not any(x.endswith((".rc-part", ".rc-old")) for x in os.listdir(os.path.dirname(cdir))))
# the updates page (asked every 30 s) uses the last minute's look at the cloud; the background tick always looks afresh
_reads, _real_lst = [], server.os.listdir
server.os.listdir = lambda p: _reads.append(p) or _real_lst(p)
_page = server.update_rows(recent=True)[0]["vCloud"]
check("  the updates page reuses the last look at the cloud (under a minute old: the hub isn't read)",
      _page == V22 and not any("0004000e" in str(p) for p in _reads))
server.CLOUD_VERSIONS[(server.admin_id(), UT)] = (time.time() - server.CLOUD_VERSION_AGE - 1, None)
_old = server.cloud_version_recent(server.admin_id(), UT)
for _ in range(100):
    if server.CLOUD_VERSIONS[(server.admin_id(), UT)][1] == V22:
        break
    time.sleep(0.02)
server.os.listdir = _real_lst
check("  older: the last look answers at once and a new one is taken in the background",
      _old is None and server.CLOUD_VERSIONS[(server.admin_id(), UT)][1] == V22)
server.CLOUD_VERSIONS.pop((server.admin_id(), UT), None)
check("  never looked: looked at now", server.cloud_version_recent(server.admin_id(), UT) == V22)
server.ST.call = real_st_call
snap = server.library_snapshot()
v2 = next(i for i in snap["items"] if i["file"] == "Fusions Update v2.cia")
grp = snap["groups"].get(v2.get("gid")) or {}
check("an update on the hub shows its version, and with no game for it there it isn't counted as a game (it waits for the game)",
      v2.get("version") == "v2.2.0" and not server.has_game(grp) and server.has_game({"parts": {"game": 1, "update": 1}})
      and server.n3ds_item_version({"rel": "nope.cia"}) is None)
pg = server.updates_page({"id": server.admin_id()})
check("the dashboard's update notice: the owner sees their 3DS's updates; others don't",
      pg["updates"] and pg["updates"][0]["tid"] == UT and server.updates_page({"id": "someone-else"})["updates"] == [] and server.updates_page(None)["updates"] == [])
enc = os.path.join(ROOT, "enc.cia")
open(enc, "wb").write(fake_cia(UT, V22, encrypted=True))
try:
    server.put_update_in_cloud(server.admin_id(), UT, enc)
    refused = False
except ValueError:
    refused = True
check("an encrypted update isn't put in the cloud (Azahar couldn't use it)", refused)

# A device the hub reaches only through Syncthing (a ROMs inbox, like Riley's phone): its owner's Azahar save folder
# lets through the updates of the games on it, so Syncthing puts them where Azahar keeps installed updates
cloud3d = os.path.join(ROOT, "cloud3ds-riley")
server.folder_path = lambda fid: cloud3d if fid == "3ds-citra@riley" else cloud3 if fid.startswith("3ds-citra") else _real_fp(fid)
game_p = make_cia("Dragon Ball Fusions (00040000001AA900).cia", "00040000001aa900")
fold_state = os.path.join(ROOT, "fold-state.json")
server.save_json(fold_state, {"device": {"listed": time.time(), "sd": [{"path": "/3DS/" + os.path.basename(game_p), "system": "3ds", "size": 1}]}})
server.CFG.base["library"]["devices"]["INBOX-FOLD"] = {"name": "Fold", "type": "fold", "via": "inbox", "owner": "riley",
                                                       "systems": {"3ds": "/3DS"}, "accepts": {"3ds": [".3ds", ".cci", ".cxi"]}, "state": fold_state}
server.LIB.update(items=server.scan_library(identify=True), built=time.time(), scanning=False)
st_ignores.clear()
scans = []
server.CFG.base["platforms"].append({"id": "3ds", "name": "Nintendo 3DS", "folder": "3ds-citra", "keep": ["(?i)/Nintendo 3DS"]})




def fake_st_call2(method, path, body=None, timeout=10):
    if path.startswith("/rest/db/scan"):
        scans.append(server.urllib.parse.parse_qs(server.urllib.parse.urlparse(path).query)["folder"][0])
        return {}
    return fake_st_call(method, path, body, timeout)


server.ST.call = fake_st_call2
server.updates_tick()
time.sleep(0.3)
check("his folder not shown to be Azahar's yet (no save from it): no update goes through or into it",
      not any(x.startswith("!(?i)/Nintendo 3DS/*/*/title/") for x in st_ignores.get("3ds-citra@riley", []))
      and server.cloud_version("riley", UT) is None)
os.makedirs(os.path.join(cloud3d, "Nintendo 3DS", "0" * 32, "0" * 32, "title", "00040000", "001aa900", "data"))   # a save came over from Azahar
server.updates_tick()
rly = st_ignores.get("3ds-citra@riley") or []
let = "!(?i)/Nintendo 3DS/*/*/title/0004000e/001aa900"
check("the game on Riley's phone: his Azahar save folder lets its update through, ahead of the line keeping updates out",
      let in rly and rly.index(let) < rly.index("(?i)/Nintendo 3DS/*/*/title/0004000e") and "*" in rly
      and not any(x.startswith("!(?i)/Nintendo 3DS/*/*/title/") for x in st_ignores.get("3ds-citra", [])))
for _ in range(50):
    if server.cloud_version("riley", UT) == V22 and "3ds-citra@riley" in scans:
        break
    time.sleep(0.1)
ddir = os.path.join(cloud3d, "Nintendo 3DS", "0" * 32, "0" * 32, "title", "0004000e", "001aa900", "content")
check("  the hub's update is unpacked into his folder as Azahar lays it out, and Syncthing is asked to send it now",
      os.path.isdir(ddir) and sorted(os.listdir(ddir)) == ["00000000.tmd", "00000005.app"] and "3ds-citra@riley" in scans)
check("  save_only_ignores gives the same list (the hourly check never takes the update back out)",
      server.save_only_ignores(next(p for p in server.CFG.platforms() if p["id"] == "3ds"), "3ds-citra@riley") == rly)
upd_it = next(i for i in server.library_items() if i["file"] == "Fusions Update v2.cia")
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
check("  sending the update from the ROMs tab to his phone queues nothing: it gets there by itself",
      server.lib_send({"item": upd_it["id"], "device": "INBOX-FOLD"}) == {"ok": True, "auto": True} and not server.list_transfers())
server.save_json(fold_state, {"device": {"sd": []}})
server.updates_tick()
check("a phone whose game list isn't fresh leaves the list as it was", st_ignores.get("3ds-citra@riley") == rly)
server.save_json(fold_state, {"device": {"listed": time.time(), "sd": [{"path": "/GBA/Other.gba", "system": "gba", "size": 1}]}})
server.updates_tick()
check("the game gone from his phone: the update isn't let through any more",
      not any(x.startswith("!(?i)/Nintendo 3DS/*/*/title/") for x in st_ignores.get("3ds-citra@riley", [])))
server.ST.call = real_st_call
del server.CFG.base["library"]["devices"]["INBOX-FOLD"]
server.CFG.base["platforms"].pop()
os.remove(game_p)
server.LIB.update(items=server.scan_library(), built=time.time(), scanning=False)
server.folder_path = lambda fid: cloud3 if fid.startswith("3ds-citra") else _real_fp(fid)
# The Knulli handheld's Syncthing is told to leave .sav alone in its GBC and GBA save folders (it uses .srm)
rgshare = os.path.join(ROOT, "handheldshare")
os.makedirs(os.path.join(rgshare, "system", "configs", "syncthing")); os.makedirs(os.path.join(rgshare, "saves", "gbc"))
os.makedirs(os.path.join(rgshare, "saves", "gba"))
open(os.path.join(rgshare, "system", "configs", "syncthing", "config.xml"), "w").write(
    '<configuration><folder id="gbc-vbam" label="GBC" path="/userdata/saves/gbc" type="sendreceive"></folder>'
    '<folder path="/userdata/saves/gba" id="gba-mgba"></folder><folder id="n64-project64" path="/userdata/saves/n64"></folder></configuration>')
open(os.path.join(rgshare, "saves", "gba", ".stignore"), "w", newline="\n").write("// mine\nTemp")
class FakeRG:
    share = rgshare
    def _connect(self):
        return True
_real_link = server.link_for
server.link_for = lambda did: None
check("the handheld not reachable: nothing written, tried again later", server.handheld_ignores() == "away" and not server.CFG.local.get("handheldIgnores"))
server.link_for = lambda did: FakeRG()
r = server.handheld_ignores()
gbc_ign = open(os.path.join(rgshare, "saves", "gbc", ".stignore")).read()
gba_ign = open(os.path.join(rgshare, "saves", "gba", ".stignore")).read()
check("reachable: its GBC and GBA save folders ignore .sav (it uses .srm), anything already there kept; once only",
      r == "done" and "*.sav" in gbc_ign.splitlines() and gba_ign.startswith("// mine\nTemp\n") and "*.sav" in gba_ign.splitlines()
      and not os.path.exists(os.path.join(rgshare, "saves", "n64", ".stignore")) and server.CFG.local.get("handheldIgnores")
      and server.handheld_ignores() == "done")
server.CFG.local.pop("handheldIgnores", None)
os.remove(os.path.join(rgshare, "system", "configs", "syncthing", "config.xml"))
check("  (its Syncthing settings not found: says so, writes nothing)", server.handheld_ignores() == "no config")
server.link_for = _real_link
_ticks = []
_real_tick = server.updates_tick
server.updates_tick = lambda: (_ticks.append(1), time.sleep(0.3))
server.updates_in_background(); server.updates_in_background()   # the second finds one running: not started again
time.sleep(0.6)
check("the update check runs in the background, one at a time, never holding up the saves list",
      _ticks == [1] and not server.UPD_BUSY.get("tick"))
server.updates_tick = _real_tick
check("version numbers read as the 3DS shows them", server.fmt_version(V22) == "v2.2.0" and server.fmt_version(None) == "none"
      and server.romid.tmd_version(os.path.join(cdir, "00000000.tmd")) == V22 and server.romid.cia_tmd(os.path.join(ROOT, "nope.cia")) is None)
stj = json.load(open(state))
stj["device"].pop("updates", None)
json.dump(stj, open(state, "w"))
server.folder_path = _real_fp
for x in server.list_transfers():
    os.remove(os.path.join(server.transfers_dir(), x["id"] + ".json"))
check("the 3DS title builder is found next to the dashboard (on the hub) or in the repo",
      hasattr(server.gb_forwarder(), "build_gb") and server.gb_titles_available() in (True, False))
with server.STATE.lock:
    _snap = server.STATE.snapshot
    server.STATE.snapshot = dict(_snap or {}, games=[{"key": "3ds:00055d00"}])
check("installing a 3DS game knows whether it has a cloud save (to say: start it once to bring it over)",
      server.cloud_save_for({"tid": "0004000000055D00"}, "N3DS") is True and server.cloud_save_for({"tid": "0004000000099c00"}, "N3DS") is False
      and server.cloud_save_for({}, "N3DS") is False)
_owner = server.device_owner
server.device_owner = lambda did: "riley" if did == "RLYS-3DS" else _owner(did)
check("  only the 3DS owner's own saves count: someone else's 3DS is never told the admin's save is coming",
      server.cloud_save_for({"tid": "0004000000055D00"}, "RLYS-3DS") is False)
server.device_owner = _owner
with server.STATE.lock:
    server.STATE.snapshot = _snap

# a cartridge image -> .cia: the game, plus decrypted manual / Download Play parts; never update data or encrypted extras
img = bytearray(0x10000)
img[0x100:0x104] = b"NCSD"
for i, (off, flag) in {0: (0x10, 4), 1: (0x30, 0), 2: (0x40, 4), 7: (0x50, 4)}.items():
    struct.pack_into("<II", img, 0x120 + i * 8, off, 0x10)
    b = off * 0x200
    img[b + 0x100:b + 0x104] = b"NCCH"; img[b + 0x18F] = flag
    img[b + 0x1000:b + 0x1001] = bytes([0x40 + i])   # marks which partition a piece came from
cci = os.path.join(ROOT, "game.3ds"); open(cci, "wb").write(bytes(img))
mk = os.path.join(ROOT, "fakemk.py")
open(mk, "w").write("\n".join([
    "import sys, json",
    "a = sys.argv[1:]",
    "out = a[a.index('-o') + 1]",
    "c = [a[i + 1] for i, x in enumerate(a) if x == '-content']",
    "json.dump(c, open(out + '.args', 'w'))",
    "open(out, 'wb').write(b''.join(open(x.rsplit(':', 2)[0], 'rb').read() for x in c))"]) + "\n")
fake2 = os.path.join(ROOT, "makerom.cmd")
open(fake2, "w").write(f'@"{sys.executable}" "{mk}" %*\n')
out = os.path.join(ROOT, "game.cia")
server.cci_to_cia(cci, out, out + ".rc-part", fake2)
got = json.load(open(out + ".rc-part.args"))
check("cartridge -> .cia: the game and its decrypted Download Play part go in; the encrypted manual and update data don't",
      [g.rsplit(":", 2)[1] for g in got] == ["0", "2"] and os.path.exists(out) and not os.path.exists(out + ".rc-part"))
check("  the space an install needs counts those parts, not the padded cartridge size", romid_mod.n3ds_install_size(cci) == 2 * 0x10 * 0x200)

# a device listing installed titles followed by a device listing files (the order on the real dashboard): one device's
# titles must not upset the next device's files, and a cartridge whose icon data couldn't be read gets its listed name
st1, st2 = os.path.join(ROOT, "titles.state.json"), os.path.join(ROOT, "files.state.json")
json.dump({"device": {"seen": __import__("time").time(), "titles": [{"tid": "0004000000177000", "media": "card", "size": 1}]}}, open(st1, "w"))
json.dump({"device": {"seen": __import__("time").time(), "roms": {"nds": {"Homebrew Hack.nds": 2048}}}}, open(st2, "w"))
server.CFG.base["library"]["devices"] = {"T": {"name": "Titles", "type": "n3ds", "state": st1, "systems": {"nds": "/roms/nds"}},
                                         "F": {"name": "Files", "type": "n3ds", "state": st2, "systems": {"nds": "/roms/nds"}}}
try:
    lib = server.library_snapshot()
    t = next(x for d in lib["devices"] if d["id"] == "T" for x in d["games"])
    check("titles on one device, files on the next: the library still lists both", t["name"] == "The Legend of Zelda: Tri Force Heroes"
          and any(d["id"] == "F" and d["games"] for d in lib["devices"]))
except Exception as e:
    check(f"titles on one device, files on the next: the library still lists both ({type(e).__name__}: {e})", False)

# deleting one file of a game from the hub
put("Nintendo DS/Delete Me (USA).nds", 2048); put("Nintendo DS/Delete Me (Europe).nds", 2048)
items = server.scan_library()
server.LIB.update(items=items, built=__import__("time").time())
gone = next(i for i in items if i["file"] == "Delete Me (USA).nds")
keep = next(i for i in items if i["file"] == "Delete Me (Europe).nds")
json.dump({"PC|F:/DS/Delete Me (USA).nds": gone["id"], "PC|F:/DS/Other.nds": keep["id"]}, open(server.SENT_FILE, "w"))
server.CONVERTED_FILE = os.path.join(ROOT, "converted.json")
json.dump({keep["id"]: {"from": gone["id"], "for": "PC"}}, open(server.CONVERTED_FILE, "w"))
blocker = server.new_job("send", "PC", name="x", item=gone["id"], dest="F:/DS/x.nds")
try:
    server.lib_nas_delete({"item": gone["id"]}); refused = False
except ValueError:
    refused = True
check("deleting a NAS file that's being sent somewhere is refused", refused and os.path.exists(os.path.join(ROMS, "Nintendo DS", "Delete Me (USA).nds")))
os.remove(os.path.join(server.transfers_dir(), blocker["id"] + ".json"))
r = server.lib_nas_delete({"item": gone["id"]})
check("delete from the hub: only the chosen file goes, the game's other file stays",
      r["ok"] and not os.path.exists(os.path.join(ROMS, "Nintendo DS", "Delete Me (USA).nds"))
      and os.path.exists(os.path.join(ROMS, "Nintendo DS", "Delete Me (Europe).nds"))
      and all(i["id"] != gone["id"] for i in server.library_items()) and any(i["id"] == keep["id"] for i in server.library_items()))
check("  the dashboard stops linking devices' copies and conversions to it, and nothing else",
      json.load(open(server.SENT_FILE)) == {"PC|F:/DS/Other.nds": keep["id"]} and json.load(open(server.CONVERTED_FILE)) == {})

def _raises(fn, *a):
    try:
        fn(*a)
    except Exception as e:
        return e


print("Replacing a library game with a newer version")
put("Nintendo DS/Homebrew Hack.nds", 2048)
items = server.scan_library()
server.LIB.update(items=items, built=__import__("time").time())
hk = next(i for i in items if i["file"] == "Homebrew Hack.nds")
tmp = os.path.join(ROMS, "Nintendo DS", "Homebrew Hack.nds.rc-part")
open(tmp, "wb").write(b"v2" * 3000)
r = server.lib_replace(hk["id"], tmp, "Homebrew Hack v2.nds")
check("the new version takes the old one's place and name; the old one is kept in _replaced; devices with a copy are listed",
      open(os.path.join(ROMS, "Nintendo DS", "Homebrew Hack.nds"), "rb").read() == b"v2" * 3000
      and os.path.getsize(os.path.join(ROMS, "_replaced", "Nintendo DS", "Homebrew Hack.nds")) == 2048
      and {"device": "F", "path": "/roms/nds/Homebrew Hack.nds"} in [{k: d[k] for k in ("device", "path")} for d in r["devices"]])
open(tmp, "wb").write(b"v3")
server.lib_replace(hk["id"], tmp, "Homebrew Hack v3.NDS")
check("  replacing again keeps only the version before it", open(os.path.join(ROMS, "_replaced", "Nintendo DS", "Homebrew Hack.nds"), "rb").read() == b"v2" * 3000)
open(tmp, "wb").write(b"zip")
try:
    server.lib_replace(hk["id"], tmp, "Homebrew Hack.zip")
    wrong = ""
except ValueError as e:
    wrong = str(e)
check("  a file of another kind is refused", ".nds" in wrong and open(os.path.join(ROMS, "Nintendo DS", "Homebrew Hack.nds"), "rb").read() == b"v3")
os.remove(tmp)
q = server.lib_replace_push({"item": hk["id"], "devices": [{"device": "F", "path": "/roms/nds/Homebrew Hack.nds"}, {"device": "F", "path": "/roms/nds/Other.nds"}]})
jobs = [j for j in server.list_transfers() if j.get("item") == hk["id"] and j["kind"] == "send"]
check("updating the copies on devices: the new version goes over each one, same place and name; nothing anywhere else",
      q["queued"] == 1 and len(q["problems"]) == 1 and jobs and jobs[0]["dest"] == "/roms/nds/Homebrew Hack.nds" and jobs[0]["device"] == "F"
      and jobs[0]["src"].endswith("Homebrew Hack.nds") and jobs[0]["size"] == 2)
server.REQ.user = {"id": "riley", "role": "player"}
mine = server.replace_targets(hk["id"])
qd = server.lib_replace_push({"item": hk["id"], "devices": [{"device": "F", "path": "/roms/nds/Homebrew Hack.nds"}]})
server.REQ.user = None
check("someone else can replace a game too, but only their own devices' copies are offered and updated",
      mine == [] and qd["queued"] == 0 and qd["problems"])
q2 = server.lib_replace_push({"item": hk["id"], "devices": [{"device": "F", "path": "/roms/nds/Homebrew Hack.nds"}]})
check("  asking twice doesn't queue it twice", q2["queued"] == 0 and q2["problems"])
for j in jobs:
    os.remove(os.path.join(server.transfers_dir(), j["id"] + ".json"))
check("  a game that's gone gets a clear answer", "isn't in the library" in str(_raises(server.lib_replace_push, {"item": "nope"}))
      and "isn't in the library" in str(_raises(server.lib_replace, "nope", tmp, "x.nds")))

print("Wii U games kept as folders (code/, content/, meta/)")
WIIU = os.path.join(ROMS, "Wii U")


def wiiu_game(folder, tid, name, content=1000):
    base = os.path.join(WIIU, *folder.split("/"))
    for sub in ("code", "content", "meta"):
        os.makedirs(os.path.join(base, sub), exist_ok=True)
    open(os.path.join(base, "code", "game.rpx"), "wb").write(b"r" * 10)
    open(os.path.join(base, "content", "data.bin"), "wb").write(b"c" * content)
    open(os.path.join(base, "meta", "meta.xml"), "w", encoding="utf-8").write(
        f'<?xml version="1.0" encoding="utf-8"?><menu><title_id type="hexBinary" length="8">{tid}</title_id>'
        f'<longname_en type="string" length="512">{name}</longname_en></menu>')


wiiu_game("Smash [AXFP01]", "0005000010145000", "Super Smash Bros. for Wii U")
wiiu_game("Zelda/Update", "0005000E10143500", "THE LEGEND OF ZELDA\nThe Wind Waker HD")
wiiu_game("Zelda/DLC", "0005000C10143500", "Zelda extras")
os.makedirs(os.path.join(WIIU, "not a game"))
server.CFG.base["library"]["systems"].append({"id": "wiiu", "name": "Wii U", "folder": "Wii U", "ext": [], "folders": True, "short": "WIIU"})
first = [it for it in server.scan_library() if it["system"] == "wiiu"]
check("each game folder is one game on the ROMs tab (and a folder that isn't a game is left out)",
      sorted(it["rel"] for it in first) == ["Smash [AXFP01]", "Zelda/DLC", "Zelda/Update"] and all(it.get("pending") for it in first))
items = [it for it in server.scan_library(identify=True) if it["system"] == "wiiu"]
smash = next(it for it in items if it["rel"].startswith("Smash"))
check("  named, sized and identified from its meta.xml once read in the background",
      smash["name"] == "Super Smash Bros. for Wii U" and smash["gid"] == "wiiu:0005000010145000" and smash["size"] > 1010 and not smash.get("pending"))   # every file in the folder, meta.xml too
upd = next(it for it in items if it["rel"] == "Zelda/Update")
dlc = next(it for it in items if it["rel"] == "Zelda/DLC")
check("  an update and DLC join their game, and shouted names are tidied",
      upd["gid"] == dlc["gid"] == "wiiu:0005000010143500" and upd["part"] == "update" and dlc["part"] == "dlc"
      and upd["name"] == "The Legend of Zelda The Wind Waker HD")
plat = {"id": "wiiu", "short": "WIIU", "files": [{"re": "^00050000/(?P<id>[0-9a-f]{8})/", "resolver": "title:wiiu"}]}
import re as _re   # noqa: E402
rule = plat["files"][0]
m = _re.search(rule["re"], "00050000/10145000/user/80000001/save.dat")
check("a Cemu save (mlc01/usr/save/00050000/<id>/...) is named from the game's meta.xml in the Wii U library",
      server.resolve_game(plat, rule, m, "00050000/10145000/user/80000001/save.dat", ROOT) == ("10145000", "Super Smash Bros. for Wii U"))
m2 = _re.search(rule["re"], "00050000/1010ec00/user/common/x.bin")
check("  a game that isn't in the library still shows, by its ID", server.resolve_game(plat, rule, m2, "00050000/1010ec00/user/common/x.bin", ROOT)[1] == "WIIU title 1010EC00")
server.lib_group_name({"gid": "wiiu:0005000010145000", "name": "  Smash   (renamed) "})
check("  and a display name given on the ROMs tab wins (tidied; nothing on disk is renamed)",
      server.TITLES.lookup("wiiu", "10145000") == "Smash (renamed)" and server.CFG.local["groupNames"]["wiiu:0005000010145000"] == "Smash (renamed)")
gsnap = server.library_snapshot(True)["groups"]
some = next((gid for gid, g in gsnap.items() if g["files"]), None)
server.lib_group_name({"gid": some, "name": "My Name For It"})
g2 = server.library_snapshot(True)["groups"][some]
check("  the game shows under the display name, remembers its own, and a cleared name goes back to it",
      g2["name"] == "My Name For It" and g2["renamed"] and g2["ownName"] and g2["ownName"] != "My Name For It"
      and server.lib_group_name({"gid": some, "name": ""})["name"] is None and server.library_snapshot(True)["groups"][some]["name"] == g2["ownName"]
      and not server.library_snapshot(True)["groups"][some]["renamed"])
try:
    server.lib_group_name({"gid": "nonsense", "name": "x"}); bad_ok = False
except ValueError:
    bad_ok = True
check("  a made-up game id is refused", bad_ok)
server.lib_group_name({"gid": "wiiu:0005000010145000", "name": ""})
check("  a Wii U save is a folder of files: the save guard only flags an empty one", "title:wiiu" in server.GUARD_MULTI)
import romid   # noqa: E402
real_size = os.path.getsize
os.path.getsize = lambda p: 3 * 2 ** 30 if p.endswith("data.bin") else real_size(p)
check("  an update merged into its game's folder (how Cemu keeps them) counts as the game",
      romid.wiiu_meta(os.path.join(WIIU, "Zelda", "Update"))["kind"] == "game")
os.path.getsize = real_size
check("  something that isn't a Wii U game folder isn't one", romid.wiiu_meta(os.path.join(WIIU, "not a game")) is None
      and server.romgroups.identify("wiiu", os.path.join(WIIU, "not a game")) == {})
open(os.path.join(WIIU, "Smash [AXFP01]", "meta", "meta.xml"), "w").write("<menu><title_id>nonsense</title_id></menu>")
check("  nor one whose meta.xml has no proper title ID", romid.wiiu_meta(os.path.join(WIIU, "Smash [AXFP01]")) is None)
server.CFG.base["library"]["systems"][-1]["folder"] = "NO SUCH FOLDER"
check("  a missing Wii U folder just shows nothing", [it for it in server.scan_library() if it["system"] == "wiiu"] == [])
server.CFG.base["library"]["systems"][-1]["folder"] = "Wii U"
wiiu_game("Smash [AXFP01]", "0005000010145000", "Super Smash Bros. for Wii U")

print("Steam emulators (Gaming PC)")
import time   # noqa: E402


def raises(fn, body):
    """The message fn(body) is refused with ("" if it isn't)."""
    try:
        fn(body)
        return ""
    except ValueError as e:
        return str(e)


pcstate = os.path.join(ROOT, "pc.state.json")
server.CFG.base["library"]["devices"]["PC"] = {"name": "Gaming PC", "type": "pc", "via": "ssh", "host": "me@pc", "state": pcstate,
                                               "systems": {"nds": "F:/Nintendo DS"}}
smash_rpx = "F:/Wii U/Smash [AXFP01]/code/cross_f.rpx"
melon = {"exe": '"E:\\Emu\\melonDS.exe"', "launch": '-f "F:\\Nintendo DS\\Kirby.nds"'}
json.dump({"device": {"seen": time.time(), "online": True, "listed": time.time(), "free": 10 ** 12,
                      "sd": [{"path": smash_rpx, "size": 10, "system": "wiiu", "game": "Smash [AXFP01]", "title": "Super Smash Bros."},
                             {"path": "F:/Nintendo DS/Kirby.nds", "size": 1024, "system": "nds"}],
                      "steam": [dict(melon, appid=1, name="Kirby", roms=["f:\\nintendo ds\\kirby.nds"], tag="Nintendo DS"),
                                {"appid": 2, "name": "Smash", "roms": [smash_rpx.replace("/", "\\").lower()], "tag": "Wii U",
                                 "exe": '"E:\\Cemu\\Cemu.exe"', "launch": "-g \"" + smash_rpx.replace("/", "\\") + "\""}]}}, open(pcstate, "w"))
c = server.steam_consoles()
nds = next(x for x in c["on"] if x["id"] == "nds")
check("each console on your PC shows what its games already in Steam start with",
      nds["copied"] == {"exe": '"E:\\Emu\\melonDS.exe"', "launch": '-f "{rom}"', "tag": "Nintendo DS", "count": 1} and nds["chosen"] is None)
check("  and a console it has no folder for can be added", any(x["id"] == "wiiu" and x["libFolder"] == "Wii U" for x in c["off"]))
check("adding one needs a full path on the PC", "full path" in raises(server.device_system, {"system": "wiiu", "folder": "WII U"}))
check("  only on your PC", "only be added to your PC" in raises(server.device_system, {"device": "N3DS", "system": "wiiu", "folder": "F:/x"}))
check("  not a console it already has", "already has" in raises(server.device_system, {"system": "nds", "folder": "F:/DS2"}))
check("  and not an unknown one", "Unknown" in raises(server.device_system, {"system": "zzz", "folder": "F:/x"}))
server.device_system({"system": "wiiu", "folder": "F:\\Wii U\\"})
check("added: your PC gets a Wii U folder, and lists its games again soon",
      server.lib_cfg()["devices"]["PC"]["systems"]["wiiu"] == "F:/Wii U" and json.load(open(pcstate))["device"]["listed"] == 0)
check("  its listing is told which consoles keep games as folders", server.link_for("PC").cfg["folderGames"] == ["wiiu"])
w = next(x for x in server.steam_consoles()["on"] if x["id"] == "wiiu")
check("  Wii U shows with Cemu's usual options suggested", w["added"] and w["suggest"] == '-f -g "{rom}"' and w["copied"]["exe"] == '"E:\\Cemu\\Cemu.exe"')
server.steam_template({"system": "wiiu", "exe": "D:\\Emulators\\WiiU\\Cemu\\Cemu.exe", "launch": '-f -g "{rom}"', "tag": "Wii U"})
w = next(x for x in server.steam_consoles()["on"] if x["id"] == "wiiu")
check("picking an emulator for a console that already has games in Steam is kept as the choice",
      w["chosen"]["exe"] == '"D:\\Emulators\\WiiU\\Cemu\\Cemu.exe"' and w["chosen"]["startDir"] == "D:\\Emulators\\WiiU\\Cemu")
server.LIB.update(items=server.scan_library(identify=True), built=time.time(), scanning=False)
snap = server.library_snapshot()
check("every library game carries when it came to the hub (for the ROMs tab's Recent)", all(isinstance(it.get("added"), int) and it["added"] >= int(os.path.getmtime(os.path.join(server.lib_cfg()["root"], server.lib_system(it["system"])["folder"], it["rel"]))) for it in snap["items"]))
pcd = next(d for d in snap["devices"] if d["id"] == "PC")
sg = next((g for g in pcd["games"] if g["system"] == "wiiu"), {})
sm = next(it for it in snap["items"] if it["rel"] == "Smash [AXFP01]")
check("a Wii U game on the PC is one card, matched to the hub copy by its folder, named from its meta.xml",
      sg.get("item") == sm["id"] and sg.get("name") == "Super Smash Bros." and sg.get("file") == "Smash [AXFP01]")
check("  marked In Steam from its .rpx in the shortcut, with no Send button (a folder isn't sent as one file)",
      sg.get("inSteam", {}).get("tag") == "Wii U" and sg.get("canSend") is False and "wiiu" in pcd["steamReady"])
r = server.lib_send({"item": sm["id"], "device": "PC", "steam": True})
fjp = os.path.join(server.transfers_dir(), r["job"] + ".json")
fj = json.load(open(fjp))
check("  sending a Wii U game queues its whole folder, and Steam is set to start its .rpx",
      fj.get("folder") is True and fj["dest"].endswith("/Smash [AXFP01]") and (fj.get("steamRom") or "").endswith(".rpx"))
os.remove(fjp)   # not sent for real here: the later checks start with no jobs
check("  so is removing or backing one up from the PC (only its .rpx is listed)",
      "whole folders" in raises(server.lib_remove, {"device": "PC", "path": smash_rpx}))
r = server.lib_steam({"item": sm["id"], "device": "PC"})
sj = json.load(open(os.path.join(server.transfers_dir(), r["job"] + ".json")))
check("Add to Steam for a Wii U game starts Cemu on its .rpx, with the emulator chosen",
      sj["rom"] == smash_rpx and sj["template"]["exe"] == '"D:\\Emulators\\WiiU\\Cemu\\Cemu.exe"')
sent_job = []


class FakePC:
    def steam_shortcut(self, files, job):
        sent_job.append(job)
        return {"ok": True}


server.steam_art = lambda *a, **k: {}
server.steam_job(FakePC(), sj)
check("  the PC is told to use the choice over copying its other shortcuts", sent_job and sent_job[0]["forceTemplate"] is True)
server.lib_cancel({"id": r["job"]})
check("a Wii U game's folder name comes from its .rpx path", server.folder_game("F:\\Wii U\\Smash\\code\\cross_f.rpx") == "smash"
      and server.folder_game("F:/Nintendo DS/Kirby.nds") is None)
server.steam_template({"system": "wiiu", "clear": True})
check("forgetting the choice goes back to copying", next(x for x in server.steam_consoles()["on"] if x["id"] == "wiiu")["chosen"] is None)
check("a console that came with the setup can't be taken off", "came with the setup" in raises(server.device_system, {"system": "nds", "remove": True}))
server.steam_template({"system": "wiiu", "exe": "E:/Cemu/Cemu.exe", "launch": '"{rom}"'})
server.device_system({"system": "wiiu", "remove": True})
check("one added here can, and its emulator choice goes with it",
      "wiiu" not in server.lib_cfg()["devices"]["PC"]["systems"] and "wiiu" not in server.CFG.local.get("steamTemplates", {}))
del server.CFG.base["library"]["devices"]["PC"]

print("Heavy jobs give way to another program")
seen_flags = []
real_run = server.subprocess.run
server.subprocess.run = lambda *a, **k: (seen_flags.append(k.get("creationflags", 0)), real_run(*a, **k))[1]
try:
    server.run_makerom(fake, ["-o", os.path.join(ROOT, "x.tmp")], os.path.join(ROOT, "x.tmp"), os.path.join(ROOT, "x.out"))
except (IOError, OSError):
    pass
server.subprocess.run = real_run
check("converting a 3DS game runs below normal priority, so another program is always served first",
      seen_flags and seen_flags[0] & getattr(server.subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) == getattr(server.subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))

print("A 3DS game's own SD card data goes with it")
check("a 3DS game without an SD DATA folder has none", server.sd_data_for(cia_it) is None)
_st = json.load(open(state))
json.dump(dict(_st, device=dict(_st["device"], free=10 ** 10)), open(state, "w"))
server.CFG.base["library"]["devices"]["N3DS"] = {"name": "New 3DS", "type": "n3ds", "state": state, "systems": {"3ds": "/cias"}}
r = server.lib_install({"item": cia_it["id"], "device": "N3DS"})
_new = [x for x in server.list_transfers() if x.get("device") == "N3DS" and x.get("item") == cia_it["id"]]
check("  installing a game that has no SD data: just the install, as before", not r.get("sdData") and r.get("job")
      and [x["kind"] for x in _new] == ["install"])
_real_sd = server.sd_data_for
server.sd_data_for = lambda it: (_ for _ in ()).throw(OSError("NAS gone"))
check("  a problem looking for SD data never stops the game going over", server.queue_sd_data(cia_it, {"id": "N3DS", "type": "n3ds"}) is False)
server.sd_data_for = _real_sd
for x in _new:
    os.remove(os.path.join(server.lib_cfg()["transfers"], x["id"] + ".json"))
data = os.path.join(ROMS, "3DS SD DATA", "0004000000099C00", "3ds", "port")
os.makedirs(data)
open(os.path.join(data, "game.far"), "wb").write(b"x" * 100)
check("  with Roms/3DS SD DATA/<title id>/, that folder is found", server.sd_data_for(cia_it) == os.path.join(ROMS, "3DS SD DATA", "0004000000099C00"))
check("  (only for 3DS games)", server.sd_data_for(dict(cia_it, system="nds")) is None)
_st = json.load(open(state))
json.dump(dict(_st, device=dict(_st["device"], free=10 ** 10)), open(state, "w"))
server.CFG.base["library"]["devices"]["N3DS"] = {"name": "New 3DS", "type": "n3ds", "state": state, "systems": {"3ds": "/cias"}}
r = server.lib_send({"item": cia_it["id"], "device": "N3DS"})
sdj = [x for x in server.list_transfers() if x.get("kind") == "sdtree" and x.get("device") == "N3DS"]
check("  sending the game to a 3DS queues its data too, to the SD card's root", r.get("sdData") and len(sdj) == 1
      and sdj[0]["src"] == os.path.join(ROMS, "3DS SD DATA", "0004000000099C00") and sdj[0]["dest"] == "/")
check("  and the dashboard says what that job is", "game data" in server.job_words(sdj[0]))
for x in sdj:   # the job file goes, as if the bridge had finished it
    os.remove(os.path.join(server.lib_cfg()["transfers"], x["id"] + ".json"))
r = server.lib_install({"item": cia_it["id"], "device": "N3DS"})
sdj = [x for x in server.list_transfers() if x.get("kind") == "sdtree" and x.get("device") == "N3DS" and x.get("state") == "queued"]
check("  installing the game on a 3DS (straight in, no FBI) queues its data too", r.get("sdData") and len(sdj) == 1
      and any(x.get("kind") == "install" for x in server.list_transfers()))
server.LIB.update(items=server.scan_library(identify=True), built=__import__("time").time(), scanning=False)
_st = json.load(open(state))
json.dump(dict(_st, device=dict(_st["device"], titles=[{"tid": "0004000000099c00", "media": "sd", "size": 1}])), open(state, "w"))
_t0 = next(g for d in server.library_snapshot()["devices"] if d["id"] == "N3DS" for g in d["games"] if g.get("tid") == "0004000000099c00")
inst_it = next(i for i in server.library_items() if i["id"] == _t0["item"])   # the hub file the installed game is matched to
os.makedirs(server.transfers_dir(), exist_ok=True)
done_at = __import__("datetime").datetime.fromtimestamp(inst_it["mtime"] + 60).astimezone().isoformat()
server.save_json(os.path.join(server.transfers_dir(), "inst-1.json"), {"id": "inst-1", "kind": "install", "device": "N3DS", "item": inst_it["id"],
                 "state": "done", "created": done_at, "updated": done_at})
server.INSTALLED_SEEN["at"] = 0
t = next(g for d in server.library_snapshot()["devices"] if d["id"] == "N3DS" for g in d["games"] if g.get("tid") == "0004000000099c00")
check("Update: installed from this NAS file and the file hasn't changed since: no Update", t.get("newer") is False)
old_at = __import__("datetime").datetime.fromtimestamp(inst_it["mtime"] - 3600).astimezone().isoformat()
server.save_json(os.path.join(server.transfers_dir(), "inst-1.json"), {"id": "inst-1", "kind": "install", "device": "N3DS", "item": inst_it["id"],
                 "state": "done", "created": old_at, "updated": old_at})
server.INSTALLED_SEEN["at"] = 0
t = next(g for d in server.library_snapshot()["devices"] if d["id"] == "N3DS" for g in d["games"] if g.get("tid") == "0004000000099c00")
check("  the hub file changed after it was installed: offered as an Update", t.get("newer") is True)
os.remove(os.path.join(server.transfers_dir(), "inst-1.json"))
server.INSTALLED_SEEN["at"] = 0
t = next(g for d in server.library_snapshot()["devices"] if d["id"] == "N3DS" for g in d["games"] if g.get("tid") == "0004000000099c00")
check("  installed some other way (no install of ours to go by): no Update", t.get("newer") is False)
check("  the data's folders on the SD card are worked out from its layout", server.sd_data_roots("0004000000099C00") == ["/3ds/port"])
server.SD_DATA_SEEN["at"] = 0
_st = json.load(open(state))
json.dump(dict(_st, device=dict(_st["device"], titles=[{"tid": "0004000000099c00", "media": "sd", "size": 1},
                                                         {"tid": "0004000000055d00", "media": "sd", "size": 1}])), open(state, "w"))
lib = server.library_snapshot()
n3 = next(d for d in lib["devices"] if d["id"] == "N3DS")
tg = {g["tid"]: g for g in n3["games"] if g.get("kind") == "title"}
check("  an installed game with SD data offers Remove with its folders; others don't",
      tg["0004000000099c00"].get("dataFolders") == ["/3ds/port"] and not tg["0004000000055d00"].get("dataFolders"))
r = server.lib_remove({"device": "N3DS", "title": "0004000000099c00", "name": "Harvest Moon"})
rj = next((x for x in server.list_transfers() if x.get("dest") == "title:0004000000099c00"), {})
check("  Remove queues the game and its data folders for the 3DS", r.get("folders") == ["/3ds/port"] and rj.get("kind") == "remove"
      and rj.get("folders") == ["/3ds/port"] and rj.get("src", "").endswith("0004000000099C00"))
try:
    server.lib_remove({"device": "N3DS", "title": "0004000000055d00"})
    no_data = False
except ValueError:
    no_data = True
check("  a game without SD data isn't removed from here (its save lives with it)", no_data)
os.remove(os.path.join(server.lib_cfg()["transfers"], rj["id"] + ".json"))

print("tidying old jobs")
_old = time.time() - 3 * 86400
_jobs = {}
for _name, _fields in {"sent": dict(kind="send", state="done"), "broke": dict(kind="send", state="failed"),
                       "waiting": dict(kind="send", state="queued"), "simsdata": dict(kind="sdtree", state="done", folders=["/3ds/sims"]),
                       "simsgone": dict(kind="sdtree", state="done", removed=True), "simsfail": dict(kind="sdtree", state="failed")}.items():
    _p = os.path.join(server.transfers_dir(), f"prune-{_name}.json")
    server.save_json(_p, dict(_fields, id=f"prune-{_name}", device="N3DS"))
    os.utime(_p, (_old, _old))
    _jobs[_name] = _p
server.prune_transfers()
_left = {n for n, p in _jobs.items() if os.path.exists(p)}
check("finished and failed jobs are tidied away after 2 days; waiting ones stay", "sent" not in _left and "broke" not in _left and "waiting" in _left)
check("  a 3DS game's SD card data that's on it stays (the bridge skips its folders and backs up its saves by it)",
      "simsdata" in _left and "simsgone" not in _left and "simsfail" not in _left)
for _p in _jobs.values():
    if os.path.exists(_p):
        os.remove(_p)

# a game marked "not a game" on a device (JK's Save Manager on the 3DS): its NAS copy is listed with the apps too
_items = [{"id": "3ds/jksm.cia", "gid": "3ds:0004000002c23200", "system": "3ds", "name": "JK's Save Manager", "key": "3ds:jkssavemanager", "part": "game"},
          {"id": "3ds/sims.cia", "gid": "3ds:000400000f571300", "system": "3ds", "name": "The Sims", "key": "3ds:thesims", "part": "game"}]
_devs = [{"id": "N3DS", "games": [
    {"kind": "title", "role": "app", "marked": True, "gid": "3ds:0004000002c23200", "system": "3ds", "name": "JK's Save Manager", "item": "3ds/jksm.cia"},
    {"kind": "title", "role": "game", "marked": False, "gid": "3ds:000400000f571300", "system": "3ds", "name": "The Sims", "item": "3ds/sims.cia"}]}]
_g = server.library_groups(_items, _devs)
check("a game marked as an app on a device is an app in the library too; the others stay games",
      _g["3ds:0004000002c23200"]["app"] is True and _g["3ds:000400000f571300"]["app"] is False)
_devs[0]["games"][0]["marked"] = False   # a homebrew title ID alone (the Sims port has one) doesn't make it an app
check("  only a mark someone made counts, not a homebrew title ID", server.library_groups(_items, _devs)["3ds:0004000002c23200"]["app"] is False)

print("Disc games (a .cue and its tracks)")
os.makedirs(os.path.join(ROMS, "PlayStation"), exist_ok=True)
put("PlayStation/Disc Game (USA).bin", 6000)
with open(os.path.join(ROMS, "PlayStation", "Disc Game (USA).cue"), "w") as f:
    f.write('FILE "Disc Game (USA).bin" BINARY' + chr(10) + '  TRACK 01 MODE2/2352' + chr(10) + '    INDEX 01 00:00:00' + chr(10))
cue_len = os.path.getsize(os.path.join(ROMS, "PlayStation", "Disc Game (USA).cue"))
server.lib_cfg()["systems"].append({"id": "ps1", "name": "PlayStation", "folder": "PlayStation", "ext": [".cue"], "platform": "ps1"})
disc = next(i for i in server.scan_library() if i["system"] == "ps1")
check("a disc game's size is its tracks', and the sheet's own size is kept beside it", disc["size"] == 6000 and disc["fileSize"] == cue_len)
pc = {"id": "PS1BOX", "name": "Handheld", "type": "handheld", "systems": {"ps1": "/roms/ps1"}, "free": 10 ** 9}
_saved_snap = server.STATE.snapshot
server.STATE.snapshot = {"games": []}
pj = server.load_json(os.path.join(ROOT, "transfers", server.queue_send(disc, pc, {})["job"] + ".json"), {})
server.STATE.snapshot = _saved_snap


class FakeLink:
    def __init__(self):
        self.sent = []

    def send(self, src, dest, size, progress=None):
        got = os.path.getsize(src)
        if got != size:
            raise IOError("the copy came out the wrong size")
        self.sent.append((os.path.basename(src), dest, size))


fl = FakeLink()
server._run_link_job(fl, pj, {})
pj = server.load_json(os.path.join(ROOT, "transfers", pj["id"] + ".json"), {})
check("sending one: its track goes, then its sheet, each checked against its own size",
      fl.sent == [("Disc Game (USA).bin", "/roms/ps1/Disc Game (USA).bin", 6000), ("Disc Game (USA).cue", "/roms/ps1/Disc Game (USA).cue", cue_len)]
      and pj.get("state") == "done")

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

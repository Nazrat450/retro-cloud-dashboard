"""Sandbox test for conflicts and save slots, end to end: the real DS bridge (PowerShell) holds a conflict, the
dashboard's code settles it and switches save slots, and the bridge carries each choice across. Temp folders only.

    python tests/test_conflicts_slots.py
"""
import hashlib
import importlib.util
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="rc-slots-test-")
NAS = os.path.join(ROOT, "CloudSaves")
DS = os.path.join(NAS, "DS (melonDS)")
DSV = os.path.join(DS, "advanced_drastic", "saves")
os.makedirs(DSV)
os.makedirs(os.path.join(NAS, "_backups"))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)   # its dashboard/data lives in ROOT/data, never the repo's
real_cfg = server.load_json(os.path.join(REPO, "dashboard", "config.json"), {})
server.CFG.base = {"nasRoot": NAS.replace("\\", "/"), "backupRoot": os.path.join(NAS, "_backups").replace("\\", "/"), "backupRetentionDays": 2,
                   "bridges": [{"id": "ds", "covers": ["nds"]}, {"id": "3ds", "covers": ["nds", "gba"]}],
                   "platforms": [p for p in real_cfg["platforms"] if p["id"] in ("nds", "gba")]}
server.CFG.local = {}
server.folder_path = lambda fid: DS.replace("\\", "/")
server.scan = lambda fid: None
server.refresh_now = lambda: None

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def rnd(n, seed):
    r = random.Random(seed)
    return bytes(r.getrandbits(8) for _ in range(n))


def dsv_of(raw):
    snip = b"|<--Snip above here to create a raw sav by excluding this DeSmuME savedata footer:"
    return raw + snip + struct.pack("<6i", len(raw), len(raw), 0, 3, len(raw), 0) + b"|-DESMUME SAVE-|"


def put(path, data, mins_ago):
    with open(path, "wb") as f:
        f.write(data)
    t = time.time() - mins_ago * 60
    os.utime(path, (t, t))


def _refused(fn):
    try:
        fn()
    except Exception as e:
        return str(e)
    return None


def md5(b):
    return hashlib.md5(b).hexdigest()


def fh(path):
    with open(path, "rb") as f:
        return md5(f.read())


def dsv_data(path):
    with open(path, "rb") as f:
        return md5(f.read()[:-122])


# a one-pass copy of the real DS bridge pointed at the sandbox
src = open(os.path.join(REPO, "bridges", "hub", "DsSaveBridge.ps1"), encoding="utf-8").read()
for a, b in {"(Get-RcSaveDir 'nds')": f"'{DS}'",
             "(Get-RcBackupDir 'DS')": f"'{os.path.join(NAS, '_backups', 'DS')}'",
             "(Get-RcHubFile 'DsSaveBridge.log')": f"'{os.path.join(ROOT, 'ds.log')}'",
             "(Get-RcHubFile 'DsSaveBridge.state.json')": f"'{os.path.join(ROOT, 'ds.state.json')}'",
             "(Get-RcDashboardUrl)": "''", "Get-RcStKey": "$null", "while ($true) {": "foreach ($iter in 1) {",
             "Start-Sleep -Seconds 5": "", "Start-Sleep -Milliseconds 1500; ": ""}.items():
    assert a in src, a
    src = src.replace(a, b)
runner = os.path.join(ROOT, "run-ds.ps1")
open(runner, "w", encoding="utf-8-sig").write(src)
shutil.copy(os.path.join(REPO, "bridges", "lib", "BridgeCore.ps1"), ROOT)
shutil.copy(os.path.join(REPO, "bridges", "lib", "RcSettings.ps1"), ROOT)


def bridge():
    time.sleep(3.5)   # the bridge leaves files alone for 3 s after they change
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", runner], capture_output=True, timeout=120)


def game():
    """The game as the dashboard's snapshot would list it."""
    files = [{"rel": r, "devices": [{"device": "PCPCPCP", "status": "current"}], "by": "PCPCPCP",
              "modified": "2026-11-03T10:00:00+00:00", "size": os.path.getsize(os.path.join(DS, *r.split("/")))}
             for r in ("Clash.sav", "advanced_drastic/saves/Clash.dsv") if os.path.exists(os.path.join(DS, *r.split("/")))]
    g = {"key": "nds:Clash", "platform": "nds", "name": "Clash", "files": files, "conflicts": [],
         "latest": {"by": "PCPCPCP", "modified": "2026-11-03T10:00:00+00:00"}, "deviceStatus": {"PCPCPCP": "current", "KNULLI3": "current"}}
    server.attach_conflicts_and_slots([g], [{"id": "nds", "folder": "ds-melonds", "path": DS.replace("\\", "/")}], set())
    server.STATE.snapshot = {"games": [g]}
    return g


print("Conflicts and save slots")
pc, hh, later = rnd(8192, 1), rnd(8192, 2), rnd(8192, 3)
put(os.path.join(DS, "Clash.sav"), pc, 30); put(os.path.join(DSV, "Clash.dsv"), dsv_of(hh), 20)
bridge()
g = game()
check("bridge holds two different saves; the dashboard shows one conflict with both versions",
      len(g["conflict"]) == 1 and g["conflict"][0]["kind"] == "held" and len(g["conflict"][0]["versions"]) == 2)
check("  the versions map to the game's files", sorted(v["rel"] for v in g["conflict"][0]["versions"]) == ["Clash.sav", "advanced_drastic/saves/Clash.dsv"])
check("  devices with the game show 'held' or 'waits'", set(g["deviceStatus"].values()) <= {"held", "waits"})
check("  nothing was overwritten", fh(os.path.join(DS, "Clash.sav")) == md5(pc) and dsv_data(os.path.join(DSV, "Clash.dsv")) == md5(hh))

c = g["conflict"][0]
vid_hh = next(v["vid"] for v in c["versions"] if v["rel"].endswith(".dsv"))
vid_pc = next(v["vid"] for v in c["versions"] if v["rel"].endswith(".sav"))
server.choose_conflict({"game": g["key"], "id": c["id"], "choose": vid_hh, "others": {vid_pc: "slot"}, "names": {vid_pc: "PC run"}})
gdir = server.game_slot_dir({"id": "nds"}, "nds:Clash")
check("choose the handheld save, keep the PC one in a slot -> slot 1 'PC run' holds the PC save",
      os.path.exists(os.path.join(gdir, "slot1", "slot.json")) and fh(os.path.join(gdir, "slot1", "files", "Clash.sav")) == md5(pc)
      and server.load_json(os.path.join(gdir, "slot1", "slot.json"), {}).get("name") == "PC run")
check("  conflict record removed, choice marked for the DS and 3DS bridges",
      not os.listdir(os.path.join(NAS, "_conflicts", "held"))
      and all(os.listdir(os.path.join(NAS, "_conflicts", "chosen", b)) for b in ("ds", "3ds")))
bridge()
check("  the DS bridge carries the chosen save to the PC side", fh(os.path.join(DS, "Clash.sav")) == md5(hh))
bridge()
check("  then the choice is cleared for that bridge", not os.listdir(os.path.join(NAS, "_conflicts", "chosen", "ds")))

g = game()
check("dashboard lists the slot under the game", [x["name"] for x in g["slots"]] == ["PC run"])
server.slot_activate({"key": g["key"], "slot": 1})
check("make slot 1 active -> its save is put in place", fh(os.path.join(DS, "Clash.sav")) == md5(pc))
check("  and the slot's save was backed up first, so a failure half way can't lose it",
      any(f.endswith("~before-switch") and "-slot1~" in f for f in os.listdir(os.path.join(NAS, "_backups", "DS"))))
check("  the save that was active moved into slot 1 (both files)",
      fh(os.path.join(gdir, "slot1", "files", "Clash.sav")) == md5(hh) and os.path.exists(os.path.join(gdir, "slot1", "files", "advanced_drastic", "saves", "Clash.dsv")))
bridge()
check("  the bridge carries it to the handheld even though it's an older save (not rejected as stale)",
      dsv_data(os.path.join(DSV, "Clash.dsv")) == md5(pc))
bridge()

g = game()
server.ACTIONS["/api/slots/store"]({"key": g["key"], "name": "Before the gym"})   # as the page asks for it
g = game()
check("copy the active save into a slot -> slot 2, active save unchanged",
      [x["n"] for x in g["slots"]] == [1, 2] and fh(os.path.join(DS, "Clash.sav")) == md5(pc))
server.slot_rename({"key": g["key"], "slot": 2, "name": "Gym 3"})
check("rename a slot", [x["name"] for x in game()["slots"]][1] == "Gym 3")
ev = server.game_events(g["key"])
check("copying into a slot is in the game's history", any(e["kind"] == "slot" and "slot 2" in e["text"] for e in ev))
check("  and the page's request adds the line saying you did it, with the slot it went to",
      any(e["kind"] == "slot" and e["text"] == "You copied the save into slot 2." for e in ev))
server.REQ.user = {"id": "u7", "name": "Morgan"}
server.add_event(g["key"], "restore", "Restored")
server.REQ.user = None
check("  a history line someone made on a page says who", server.game_events(g["key"])[0].get("who") == {"id": "u7", "name": "Morgan"})
server.add_event(g["key"], "saved", "Saved", by="HANDHELD")
check("  one a device made doesn't", "who" not in server.game_events(g["key"])[0])
check("10 spare saves per game", server.MAX_SLOTS == 10)
server.MAX_SLOTS = 3   # the limit itself, tried with 3
server.slot_store({"key": g["key"], "name": "x"}); g = game()
try:
    server.slot_store({"key": g["key"], "name": "y"})
    full = False
except ValueError:
    full = True
check("a 4th spare save is refused (3 inactive slots max)", full and len(g["slots"]) == 3)
before = fh(os.path.join(gdir, "slot3", "files", "Clash.sav"))
server.slot_store({"key": g["key"], "name": "z", "slot": 3, "replace": True})
kept = os.path.join(NAS, "_backups", "slots")
check("replacing a full slot keeps the old one in the backups, never just deleted",
      os.path.isdir(kept) and any(d.endswith("~replaced") and "-slot3~" in d and fh(os.path.join(kept, d, "files", "Clash.sav")) == before
                                  for d in os.listdir(kept)))
g = game()
server.slot_delete({"key": g["key"], "slot": 3})
check("delete a slot -> gone, a backup folder kept (pruned after 2 days)",
      len(game()["slots"]) == 2 and any(f.endswith("~deleted") for f in os.listdir(os.path.join(NAS, "_backups", "DS"))))

g = game()
server.slot_mark({"key": g["key"], "slot": 2, "completed": True})
server.slot_mark({"key": g["key"], "slot": None, "full": True})
g = game()
check("mark a slot completed and the active save 100% (100% counts as completed too)",
      g["slots"][1]["marks"] == {"completed": True} and g["activeMarks"] == {"completed": True, "full": True} and g["slots"][0]["marks"] == {})
server.ACTIONS["/api/slots/activate"]({"key": g["key"], "slot": 2})   # as the page asks for it
g = game()
check("  switching from the page says so in the game's history, with the slot",
      any(e["kind"] == "slot" and e["text"] == "You switched to the save in slot 2." for e in server.game_events(g["key"])))
check("  each mark stays with its save when slots are swapped",
      g["activeMarks"] == {"completed": True} and g["slots"][1]["marks"] == {"completed": True, "full": True})
server.slot_mark({"key": g["key"], "slot": 2, "completed": False})
check("  taking off 'completed' takes off 100% too", game()["slots"][1]["marks"] == {})
server.slot_store({"key": g["key"], "name": "Done copy"})
check("  a copy of the active save is just as far along", game()["slots"][2]["marks"] == {"completed": True})
server.slot_delete({"key": g["key"], "slot": 3})
try:
    server.slot_mark({"key": g["key"], "slot": 3, "full": True})
    said = ""
except ValueError as e:
    said = str(e)
check("  an empty slot can't be marked", "empty" in said)

print("Switching saves while the save file is in use")
server.SAVE_BUSY_WAIT = 0.01
real_replace = os.replace
busy = {"left": 0}


def flaky_replace(src, dst, *a, **k):
    # The hub and Windows refuse to replace a file another program has open (Syncthing hashing it, a bridge reading it).
    if str(src).endswith(".restore-tmp") and busy["left"] != 0:
        busy["left"] -= 1
        raise PermissionError(32, "The process cannot access the file because it is being used by another process")
    return real_replace(src, dst, *a, **k)


def state():
    return (fh(os.path.join(DS, "Clash.sav")), fh(os.path.join(gdir, "slot1", "files", "Clash.sav")),
            server.load_json(os.path.join(gdir, "slot1", "slot.json"), {}).get("name"),
            server.load_json(os.path.join(gdir, "game.json"), {}).get("activeName"))


def leftovers():
    return [f for d, _, fs in os.walk(NAS) for f in fs if f.endswith(".restore-tmp")]


g = game()
before = state()
os.replace, busy["left"] = flaky_replace, -1   # in use the whole time
try:
    server.slot_activate({"key": g["key"], "slot": 1})
    said = ""
except ValueError as e:
    said = str(e)
finally:
    os.replace = real_replace
check("the save stays in use the whole time -> the switch says so and nothing changes (save, slot, names)",
      "nothing was changed" in said and state() == before)
check("  and no half-written copy is left beside the save", not leftovers())

os.replace, busy["left"] = flaky_replace, 2   # in use for a moment (just after a game saved)
try:
    server.slot_activate({"key": g["key"], "slot": 1})
    said = ""
except ValueError as e:
    said = str(e)
finally:
    os.replace = real_replace
after = state()
check("the save is in use for a moment -> the switch waits, then swaps both ways",
      not said and after[0] == before[1] and after[1] == before[0] and after[2] == before[3] and after[3] == before[2])
check("  and no half-written copy is left beside the save", not leftovers())

real_write_slot = server.write_slot


def failing_write_slot(*a, **k):
    raise OSError("the hub dropped the connection")


before = state()
server.write_slot = failing_write_slot
try:
    server.slot_activate({"key": g["key"], "slot": 1})
    said = ""
except ValueError as e:
    said = str(e)
finally:
    server.write_slot = real_write_slot
check("storing the old save in the slot fails -> the save that was active is put back, the slot is untouched",
      "nothing was changed" in said and state() == before and not leftovers())

# ... and if putting it back fails too, you're told so (never "nothing was changed" when something was)
real_write_save = server.write_save
writes = {"n": 0}


def put_back_fails(path, data):
    writes["n"] += 1
    if writes["n"] > len(server.read_slot(gdir, 1)[1]):   # the slot's files go in, then nothing more can be written
        raise OSError("the hub dropped the connection")
    return real_write_save(path, data)


active_before = {r: open(os.path.join(DS, *r.split("/")), "rb").read() for r in ("Clash.sav", "advanced_drastic/saves/Clash.dsv")}
server.write_slot, server.write_save = failing_write_slot, put_back_fails
try:
    server.slot_activate({"key": g["key"], "slot": 1})
    said = ""
except ValueError as e:
    said = str(e)
finally:
    server.write_slot, server.write_save = real_write_slot, real_write_save
check("  putting the active save back fails as well -> it says which files couldn't be put back and where yours is kept",
      "couldn't be put back" in said and "nothing was changed" not in said and "before-slot-switch" in said)
for r, b in active_before.items():   # as it was, for the tests below
    real_write_save(os.path.join(DS, *r.split("/")), b)
check("  (put back by hand for the tests below)", state() == before)

# replacing a slot: the new one is swapped in; if that swap fails the old slot stays where the page looks
real_replace2 = os.replace


def new_slot_refused(src, dst, *a, **k):
    if str(src).endswith(".new"):
        raise PermissionError(5, "Access is denied")
    return real_replace2(src, dst, *a, **k)


os.replace = new_slot_refused
try:
    server.write_slot({"id": "nds"}, g, 1, {"Clash.sav": b"never"}, "never", replace=True)
    said = ""
except OSError as e:
    said = str(e)
finally:
    os.replace = real_replace2
check("a slot whose new version can't be swapped in keeps its old one, in its place (not left as slot1.old)",
      "denied" in said and state() == before and not os.path.exists(os.path.join(gdir, "slot1.old")))

# a Syncthing conflict file goes through the same screen
put(os.path.join(DS, "Clash.sync-conflict-20261103-101010-KNULLI3.sav"), later, 1)
g = game()
g["conflicts"] = [{"folder": "ds-melonds", "rel": "Clash.sync-conflict-20261103-101010-KNULLI3.sav", "original": "Clash.sav",
                   "modified": "2026-11-03T10:10:10+00:00", "size": 8192, "by": "KNULLI3"}]
server.attach_conflicts_and_slots([g], [{"id": "nds", "folder": "ds-melonds", "path": DS.replace("\\", "/")}], set())
server.STATE.snapshot = {"games": [g]}
c = next(x for x in g["conflict"] if x["kind"] == "file")
server.choose_conflict({"game": g["key"], "id": c["id"], "choose": "Clash.sync-conflict-20261103-101010-KNULLI3.sav", "others": {"Clash.sav": "delete"}})
check("Syncthing conflict: choosing the other version puts it in place and removes the conflict file",
      fh(os.path.join(DS, "Clash.sav")) == md5(later) and not [f for f in os.listdir(DS) if "sync-conflict" in f])
check("  the one not chosen is in the backups (2 days)", any("not-chosen" in f for f in os.listdir(os.path.join(NAS, "_backups", "DS"))))

# a Completed / 100% mark stays with the save it was on when a conflict is settled
g = game()
server.slot_mark({"key": g["key"], "slot": None, "full": True})
newer = rnd(8192, 77)
put(os.path.join(DS, "Clash.sync-conflict-20261104-101010-KNULLI3.sav"), newer, 2)
g = game()
g["conflicts"] = [{"folder": "ds-melonds", "rel": "Clash.sync-conflict-20261104-101010-KNULLI3.sav", "original": "Clash.sav",
                   "modified": "2026-11-04T10:10:10+00:00", "size": 8192, "by": "KNULLI3"}]
server.attach_conflicts_and_slots([g], [{"id": "nds", "folder": "ds-melonds", "path": DS.replace("\\", "/")}], set())
server.STATE.snapshot = {"games": [g]}
c = next(x for x in g["conflict"] if x["kind"] == "file")
free = next(k for k in (1, 2, 3) if not os.path.exists(os.path.join(gdir, f"slot{k}", "slot.json")))
server.choose_conflict({"game": g["key"], "id": c["id"], "choose": "Clash.sync-conflict-20261104-101010-KNULLI3.sav", "others": {"Clash.sav": "slot"},
                        "names": {"Clash.sav": "The 100% one"}})
g = game()
kept = next(x for x in g["slots"] if x["name"] == "The 100% one")
check("choosing the other version of a 100% save: the new active save starts unmarked, the 100% mark goes with the old one into its slot",
      g.get("activeMarks") == {} and kept["marks"] == {"completed": True, "full": True})
server.slot_mark({"key": g["key"], "slot": None, "completed": True})
server.STATE.snapshot = {"games": [dict(game(), owner=server.admin_id())]}
server.active_replaced(next(p for p in server.plats() if p["id"] == "nds"), "Clash.sav")
check("  restoring or uploading over the active save takes its mark off (it was for the save that's gone)", game().get("activeMarks") == {})

# Pokemon GBA details for telling versions apart
b = bytearray(0x20000)
for i in range(14):
    o = i * 0x1000
    struct.pack_into("<HHII", b, o + 0xFF4, i, 0, 0x08012025, 9)
b[0:4] = bytes([0xBB, 0xCD, 0xC2, 0xFF]); struct.pack_into("<H", b, 0x0E, 41); b[0x10] = 12
check("Pokemon GBA save -> trainer, play time and save number read", server.gen3_details(bytes(b)) == {"trainer": "ASH", "playTime": "41 h 12 m", "saveNo": 9})

ps = subprocess.run(["powershell", "-NoProfile", "-Command", f". '{os.path.join(ROOT, 'BridgeCore.ps1')}'; Get-PathId '\\\\NAS\\Share\\CloudSaves\\DS (melonDS)\\Pokémon X.sav'"],
                    capture_output=True, text=True, encoding="utf-8").stdout.strip()
check("dashboard and bridges agree on marker names (incl. accents, / vs \\)", ps == server.path_id("//NAS/Share/CloudSaves/DS (melonDS)/Pokémon X.sav"))

# a Syncthing conflict on a setup where no bridge has held anything yet (no _conflicts/held folder): one history line
server.EVENTS_FILE = os.path.join(ROOT, "events.jsonl")
server.HELD_SEEN_FILE = os.path.join(ROOT, "conflicts-seen.json")
server.conf_root = lambda: os.path.join(ROOT, "no-conflicts-yet")
fresh = [{"key": "nds:fresh", "conflict": [{"id": "file|ds-melonds|Fresh.sav", "kind": "file", "versions": [{"label": "Other version"}]}]}]
for _ in range(3):
    server.note_new_conflicts(fresh)
check("a Syncthing conflict is announced once in the game's history, even before any bridge has held a conflict",
      sum(1 for e in server.game_events("nds:fresh") if e["kind"] == "conflict") == 1)

print("Someone else settles their own conflict (their folders only)")
A = server.ACCOUNTS
A.create("Casey", "c@example.com", "letmein1", role="admin")
A.create("Riley", "r@example.com", "letmein1")
RLY = os.path.join(ROOT, "CloudSaves-Users", "riley")
DDS = os.path.join(RLY, "DS (melonDS)")
os.makedirs(os.path.join(DDS, "advanced_drastic", "saves"))
os.makedirs(os.path.join(ROOT, "dashboard", "data"), exist_ok=True)
json.dump({"spaces": [{"id": "riley", "root": RLY, "suffix": "@riley"}]}, open(os.path.join(ROOT, "dashboard", "data", "spaces.json"), "w"))
server.conf_root = lambda: os.path.join(server.nas_root(), "_conflicts")   # as on the hub: each person's own
server.folder_path = lambda fid: (DDS if fid.endswith("@riley") else DS).replace("\\", "/")
mine_before = fh(os.path.join(DS, "Clash.sav"))
d1, d2 = rnd(8192, 21), rnd(8192, 22)
put(os.path.join(DDS, "Theirs.sav"), d1, 30); put(os.path.join(DDS, "advanced_drastic", "saves", "Theirs.dsv"), dsv_of(d2), 20)
bridge()
check("the bridge holds Riley's clash in his own conflicts folder", len(os.listdir(os.path.join(RLY, "_conflicts", "held"))) == 1)
server.REQ.user, server.REQ.space = A.get("riley"), "riley"
files = [{"rel": r, "devices": [{"device": "FOLDFLD", "status": "current"}], "by": "FOLDFLD", "modified": "2026-11-09T10:00:00+00:00",
          "size": os.path.getsize(os.path.join(DDS, *r.split("/")))} for r in ("Theirs.sav", "advanced_drastic/saves/Theirs.dsv")]
g = {"key": "nds:Theirs@riley", "platform": "nds", "name": "Theirs", "owner": "riley", "files": files, "conflicts": [],
     "latest": {"by": "FOLDFLD", "modified": "2026-11-09T10:00:00+00:00"}, "deviceStatus": {"FOLDFLD": "current"}}
server.attach_conflicts_and_slots([g], [{"id": "nds", "folder": "ds-melonds@riley", "path": DDS.replace("\\", "/")}], set())
server.STATE.snapshot = {"games": [g]}
check("  his dashboard shows it, with both versions", len(g["conflict"]) == 1 and len(g["conflict"][0]["versions"]) == 2)
c = g["conflict"][0]
pick = next(v["vid"] for v in c["versions"] if v["rel"].endswith(".dsv"))
check("  he's allowed to settle it (it's his game)", server.authorize(A.get("riley"), "/api/conflicts/choose", {"game": g["key"]}) is None)
server.choose_conflict({"game": g["key"], "id": c["id"], "choose": pick, "others": {}})
check("  choosing one marks it in his own area for his bridges", not os.listdir(os.path.join(RLY, "_conflicts", "held"))
      and os.listdir(os.path.join(RLY, "_conflicts", "chosen", "ds")))
bridge()
check("  and the bridge carries his choice across, in his folder", fh(os.path.join(DDS, "Theirs.sav")) == md5(d2))
check("  the admin's saves and conflicts weren't touched", fh(os.path.join(DS, "Clash.sav")) == mine_before
      and not os.path.exists(os.path.join(DS, "Theirs.sav")))
check("  and he can't settle the admin's", isinstance(_refused(lambda: server.authorize(A.get("riley"), "/api/conflicts/choose", {"game": "nds:Clash"})), str))
server.REQ.user = server.REQ.space = None

# A Syncthing conflict copy that's only an older, already backed-up save is moved to the backups, not shown as a choice
gbcf, bk = os.path.join(ROOT, "gbcsaves"), os.path.join(ROOT, "bk")
os.makedirs(gbcf); os.makedirs(os.path.join(bk, "GBC"))
_real_root = server.backup_root
server.backup_root = lambda: bk
old, cur, lone = os.urandom(32768), os.urandom(32768), os.urandom(32768)
put(os.path.join(bk, "GBC", "Crystal~20261111-195631~replaced.sav"), old, 20)
put(os.path.join(gbcf, "Crystal.sav"), cur, 1)
put(os.path.join(gbcf, "Crystal.sync-conflict-20261111-195815-HUBHUB2.sav"), old, 10)
plat = {"id": "gbc", "short": "GBC", "backups": "GBC"}
check("a conflict copy that's an older save already in the backups is cleared away (moved to the backups)",
      server.stale_conflict(plat, gbcf, "Crystal.sync-conflict-20261111-195815-HUBHUB2.sav", "Crystal.sav", server.admin_id())
      and not os.path.exists(os.path.join(gbcf, "Crystal.sync-conflict-20261111-195815-HUBHUB2.sav"))
      and os.path.exists(os.path.join(bk, "GBC", "Crystal~20261111-195815~stale-conflict.sav")))
put(os.path.join(gbcf, "Crystal.sync-conflict-20261111-200000-KNULLI2.sav"), lone, 5)
check("  but one holding a save that's nowhere else stays, for you to choose",
      not server.stale_conflict(plat, gbcf, "Crystal.sync-conflict-20261111-200000-KNULLI2.sav", "Crystal.sav", server.admin_id())
      and os.path.exists(os.path.join(gbcf, "Crystal.sync-conflict-20261111-200000-KNULLI2.sav")))
server.backup_root = _real_root

print("Deleting a game's save from every device")
DSB = os.path.join(NAS, "_backups", "DS")
nds = next(p for p in server.plats() if p["id"] == "nds")


def doomed_setup():
    """A second game beside Clash, with both its files and a mark on its save; the snapshot lists both, and a conflict of each."""
    put(os.path.join(DS, "Doomed.sav"), dz1, 5)
    put(os.path.join(DSV, "Doomed.dsv"), dsv_of(dz2), 5)
    server.save_json(os.path.join(server.game_slot_dir(nds, "nds:Doomed"), "game.json"), {"activeMarks": {"completed": True}})
    doomed = {"key": "nds:Doomed", "platform": "nds", "name": "Doomed Quest", "conflicts": [],
              "files": [{"rel": "Doomed.sav"}, {"rel": "advanced_drastic/saves/Doomed.dsv"}]}
    server.STATE.snapshot = {"games": [dict(game()), doomed], "conflicts": [{"game": "nds:Doomed", "id": "d"}, {"game": "nds:Clash", "id": "c"}]}


def doomed_files():
    return os.path.exists(os.path.join(DS, "Doomed.sav")), os.path.exists(os.path.join(DSV, "Doomed.dsv"))


dz1, dz2 = rnd(8192, 31), rnd(8192, 32)
doomed_setup()
said = _refused(lambda: server.delete_game({"key": "nds:Doomed", "confirm": "Doomed"}))
check("deleting needs the game's name typed exactly: anything else is refused, and nothing is touched",
      said is not None and "Doomed Quest" in said and doomed_files() == (True, True))
said = _refused(lambda: server.delete_game({"key": "nds:Gone", "confirm": "Gone"}))
check("  a game no longer in the list is refused (refresh and try again)", said is not None and "isn't in the current list" in said)
clash_before = fh(os.path.join(DS, "Clash.sav"))
r = server.delete_game({"key": "nds:Doomed", "confirm": "  doomed quest "})
check("typed right (case and spaces don't matter): both its files go from the hub cloud folder, and Syncthing is asked to carry it out",
      r == {"ok": True, "removed": 2, "syncPending": False} and doomed_files() == (False, False))
bk_sav = [f for f in os.listdir(DSB) if f.startswith("Doomed~") and f.endswith("~deleted.sav")]
bk_dsv = [f for f in os.listdir(DSB) if f.startswith("Doomed~") and f.endswith("~deleted.dsv")]
check("  each file was backed up first, as a normal restorable backup",
      len(bk_sav) == 1 and len(bk_dsv) == 1 and fh(os.path.join(DSB, bk_sav[0])) == md5(dz1) and fh(os.path.join(DSB, bk_dsv[0])) == md5(dsv_of(dz2)))
check("  the game's history says so", any(e["kind"] == "deleted" and "(2 files)" in e["text"] for e in server.game_events("nds:Doomed")))
check("  it's off the list straight away (and its conflict with it); the other game and its save are untouched",
      [g["key"] for g in server.STATE.snapshot["games"]] == ["nds:Clash"] and [c["game"] for c in server.STATE.snapshot["conflicts"]] == ["nds:Clash"]
      and fh(os.path.join(DS, "Clash.sav")) == clash_before)
check("  a new save of it later starts unmarked",
      server.load_json(os.path.join(server.game_slot_dir(nds, "nds:Doomed"), "game.json"), {}).get("activeMarks") == {})
real_plats = server.plats
server.plats = lambda *a, **k: [dict(p, restore=None) for p in real_plats(*a, **k)]   # a save of several files no backup restores (Switch, Wii...)
dz1, dz2 = rnd(8192, 33), rnd(8192, 34)
doomed_setup()
r = server.delete_game({"key": "nds:Doomed", "confirm": "Doomed Quest"})
server.plats = real_plats
bk = [d for d in os.listdir(DSB) if d.startswith("Doomed-Quest~") and d.endswith("~deleted") and os.path.isdir(os.path.join(DSB, d))]
check("a save of files in folders that can't be restored one by one goes into one backup folder, its layout kept",
      r["removed"] == 2 and doomed_files() == (False, False) and len(bk) == 1
      and fh(os.path.join(DSB, bk[0], "Doomed.sav")) == md5(dz1)
      and fh(os.path.join(DSB, bk[0], "advanced_drastic", "saves", "Doomed.dsv")) == md5(dsv_of(dz2)))

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

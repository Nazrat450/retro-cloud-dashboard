"""Adding a ROM to Steam (dashboard/pc/steam_add.py), against a made-up Steam folder.

    python tests/test_steam_add.py      (needs the 'vdf' package, as your PC has)
"""
import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "dashboard", "pc"))
sys.path.insert(0, os.path.join(REPO, "dashboard", "pc", "vendor"))   # the vdf the PC gets with it (as steam_helper.py does)
import steam_add  # noqa: E402
import vdf  # noqa: E402

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


T = tempfile.mkdtemp(prefix="rc-steam-test-")
cfg = os.path.join(T, "userdata", "123", "config")
os.makedirs(os.path.join(cfg, "cloudstorage"))


def sc(i, name, exe, launch, tag):
    return {"appid": -1000 - i, "AppName": name, "Exe": exe, "StartDir": "E:\\Emu", "icon": "", "ShortcutPath": "", "LaunchOptions": launch,
            "IsHidden": 0, "AllowDesktopConfig": 1, "AllowOverlay": 1, "OpenVR": 0, "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0,
            "LastPlayTime": 0, "FlatpakAppID": "", "sortas": "", "tags": {"0": tag}}


shortcuts = {"shortcuts": {
    "0": sc(0, "A", '"E:\\Emu\\melonDS.exe"', '-f "F:\\Nintendo DS\\A.nds"', "Nintendo DS"),
    "1": sc(1, "B", '"E:\\Emu\\melonDS.exe"', '-f "F:\\Nintendo DS\\B.nds"', "Nintendo DS"),
    "2": sc(2, "C", 'C:\\scripts\\launch-c.bat', "", "Nintendo DS"),   # a one-off wrapper: not the common pattern
    "3": sc(3, "N", '"E:\\Emu\\Project64.exe" "F:\\Nintendo 64\\N.z64"', "", "Nintendo 64"),
}}
with open(os.path.join(cfg, "shortcuts.vdf"), "wb") as f:
    vdf.binary_dump(shortcuts, f)
coll = [["user-collections.srm-x", {"key": "user-collections.srm-x", "timestamp": 1, "version": "4",
                                     "value": json.dumps({"id": "srm-x", "name": "Nintendo DS", "added": [], "removed": []})}]]
json.dump(coll, open(os.path.join(cfg, "cloudstorage", "cloud-storage-namespace-1.json"), "w"))
art = os.path.join(T, "poster.png")
open(art, "wb").write(b"png")
real_steam_running = steam_add.steam_running
steam_add.steam_running = lambda: False   # never touch a real Steam

job = {"rom": "F:/Nintendo DS/New Game.nds", "folder": "F:/Nintendo DS", "name": "New Game", "steam": T, "user": "123", "art": {"poster": art}}
dry = steam_add.run(dict(job, dryRun=True))
check("the emulator and options are copied from that console's most common shortcut",
      dry["entry"]["Exe"] == '"E:\\Emu\\melonDS.exe"' and dry["entry"]["LaunchOptions"] == '-f "F:\\Nintendo DS\\New Game.nds"')
check("  and its collection", dry["collection"] == "Nintendo DS")
r = steam_add.run(job)
got = vdf.binary_load(open(os.path.join(cfg, "shortcuts.vdf"), "rb"))["shortcuts"]
new = [v for v in got.values() if v["AppName"] == "New Game"]
check("the shortcut is written and Steam's file reads back", r.get("added") and len(got) == 5 and new and new[0]["tags"] == {"0": "Nintendo DS"})
check("  the art lands in the grid folder under the shortcut's id", os.path.exists(os.path.join(cfg, "grid", f"{r['appid']}p.png")))
c = json.load(open(os.path.join(cfg, "cloudstorage", "cloud-storage-namespace-1.json")))[0][1]
check("  it's added to the Nintendo DS collection", r["appid"] in json.loads(c["value"])["added"] and c["version"] == "5")
check("  and a backup of Steam's file is kept", any(n.startswith("shortcuts.vdf.bak-") for n in os.listdir(cfg)))
check("adding the same game again says it's already there", steam_add.run(job).get("already"))
none = steam_add.run({"rom": "F:/Super Nintendo/X.sfc", "folder": "F:/Super Nintendo", "name": "X", "steam": T, "user": "123"})
check("a console with no shortcuts yet stops and says why (no guessing an emulator)", not none["ok"] and "no emulator setup to copy" in none["error"])

lst = steam_add.list_shortcuts({"steam": T, "user": "123"})
check("listing finds each shortcut's ROM (the dashboard marks games 'In Steam' from it)",
      any(chr(92).join(["f:", "nintendo ds", "new game.nds"]) in x["roms"] for x in lst)
      and any(chr(92).join(["f:", "nintendo 64", "n.z64"]) in x["roms"] for x in lst))
tpl = {"exe": '"E:\Emu\snes9x.exe"', "launch": '-fullscreen "{rom}"', "tag": "Super Nintendo"}
r2 = steam_add.run({"rom": "F:/Super Nintendo/Zelda.sfc", "folder": "F:/Super Nintendo", "name": "Zelda", "steam": T, "user": "123", "template": tpl})
got = vdf.binary_load(open(os.path.join(cfg, "shortcuts.vdf"), "rb"))["shortcuts"]
z = next(v for v in got.values() if v["AppName"] == "Zelda")
check("a console with nothing in Steam uses the emulator chosen on the dashboard",
      r2.get("added") and z["Exe"] == '"E:\Emu\snes9x.exe"' and z["LaunchOptions"] == '-fullscreen "F:\Super Nintendo\Zelda.sfc"'
      and z["StartDir"] == "E:\Emu" and z["tags"] == {"0": "Super Nintendo"})
check("  each listed shortcut carries its command line (the dashboard shows what a console's games start with)",
      any(x["exe"] == '"E:\\Emu\\melonDS.exe"' and x["launch"] == '-f "F:\\Nintendo DS\\A.nds"' for x in lst))
ds_tpl = {"exe": '"E:\\Emu\\DeSmuME.exe"', "launch": '--fullscreen "{rom}"', "tag": "Nintendo DS"}
dry2 = steam_add.run({"rom": "F:/Nintendo DS/Other.nds", "folder": "F:/Nintendo DS", "name": "Other", "steam": T, "user": "123",
                      "template": ds_tpl, "forceTemplate": True, "dryRun": True})
check("an emulator chosen on the dashboard wins over copying that console's shortcuts (forceTemplate)",
      dry2["entry"]["Exe"] == '"E:\\Emu\\DeSmuME.exe"' and dry2["entry"]["LaunchOptions"] == '--fullscreen "F:\\Nintendo DS\\Other.nds"')
rm = steam_add.run({"action": "remove", "rom": "F:/Nintendo DS/New Game.nds", "steam": T, "user": "123"})
got = vdf.binary_load(open(os.path.join(cfg, "shortcuts.vdf"), "rb"))["shortcuts"]
c = json.load(open(os.path.join(cfg, "cloudstorage", "cloud-storage-namespace-1.json")))[0][1]
check("removing takes the shortcut, its art and its collection place away; the others stay",
      rm.get("removed") and not any(v["AppName"] == "New Game" for v in got.values()) and len(got) == 5
      and not any(fn.startswith(str(r["appid"])) for fn in os.listdir(os.path.join(cfg, "grid")))
      and r["appid"] not in json.loads(c["value"])["added"])
check("  the remaining shortcuts are renumbered 0..n (as Steam writes them)", sorted(got) == [str(i) for i in range(len(got))])
check("  removing one that isn't there says so", steam_add.run({"action": "remove", "rom": "F:/Nintendo DS/Nope.nds", "steam": T, "user": "123"}).get("notThere"))

print("Steam itself (stood in for: nothing is started or stopped)")
ran, started = [], []


class _Done:
    def __init__(self, out):
        self.stdout, self.returncode = out, 0


tasks = ["steam.exe   1234 Console   1   250,000 K"]
steam_add.subprocess.run = lambda args, **k: (ran.append(args), _Done(tasks[0] if args[0] == "tasklist" else ""))[1]
steam_add.subprocess.Popen = lambda args, **k: started.append(args)
check("Steam is seen running from the task list", real_steam_running() is True)
tasks[0] = "INFO: No tasks are running which match the specified criteria."
check("  and not running when it isn't", real_steam_running() is False)
steam_add.open_steam({"steam": T})
check("Steam is started again quietly after a change (-silent, from its own folder)",
      started and started[0][0] == os.path.join(T, "steam.exe") and started[0][1] == "-silent")
job_file = os.path.join(T, "job.json")
json.dump(dict(job, rom="F:/Nintendo DS/Run From Task.nds", name="Run From Task", art={}, result=os.path.join(T, "result.json")),
          open(job_file, "w"))
steam_add.main(job_file)
res = json.load(open(os.path.join(T, "result.json")))
check("run as the PC's scheduled task, it writes its result where the dashboard looks", res.get("ok") and res.get("added"))
json.dump({"rom": "F:/Nintendo DS/X.nds", "steam": os.path.join(T, "no-steam-here"), "result": os.path.join(T, "bad.json")}, open(job_file, "w"))
steam_add.main(job_file)
check("  a failure is written as a result too (the dashboard shows the reason), not lost", json.load(open(os.path.join(T, "bad.json"))).get("ok") is False)
import io, contextlib   # noqa: E401,E402
steam_add.list_shortcuts = lambda job: [{"appid": 1, "name": "A", "roms": ["f:\\a.nds"], "tag": "Nintendo DS"}]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    steam_add.main("--list")
check("--list prints the shortcuts as one JSON line for the dashboard", json.loads(buf.getvalue().strip().splitlines()[-1])[0]["name"] == "A")

shutil.rmtree(T, ignore_errors=True)
print("Collections that aren't there yet")
cs_path = os.path.join(cfg, "cloudstorage", "cloud-storage-namespace-1.json")
os.makedirs(os.path.dirname(cs_path), exist_ok=True)
cs = [["user-collections.srm-x", {"key": "user-collections.srm-x", "timestamp": 1, "version": "4",
                                  "value": json.dumps({"id": "srm-x", "name": "Nintendo DS", "added": []})}]]
cs.append(["user-collections.srm-R2FtZUN1YmU=", {"key": "user-collections.srm-R2FtZUN1YmU=", "timestamp": 1, "is_deleted": True, "version": "9"}])
json.dump(cs, open(cs_path, "w"))
check("a console with no collection gets a new one, made the way Steam makes them", steam_add.add_to_collection(cfg, "Mega Drive", 2289817511) == "Mega Drive")
cs = json.load(open(cs_path))
new = next(e for k, e in cs if k.startswith("user-collections.uc-"))
nv = json.loads(new["value"])
check("  listing the game, with the next version number", nv["name"] == "Mega Drive" and nv["added"] == [2289817511] and nv["removed"] == []
      and nv["id"] == new["key"][len("user-collections."):] and len(nv["id"]) == 15 and new["version"] == "10"
      and new["strMethodId"] == "union-collections")
steam_add.add_to_collection(cfg, "Mega Drive", 2289817512)
check("  and the next game joins that same one", [json.loads(e["value"])["added"] for k, e in json.load(open(cs_path)) if k.startswith("user-collections.uc-")]
      == [[2289817511, 2289817512]])
steam_add.add_to_collection(cfg, "GameCube", 2289817513)
gc = next(e for k, e in json.load(open(cs_path)) if k == "user-collections.srm-R2FtZUN1YmU=")
check("a deleted collection with that name (Steam ROM Manager's) is brought back instead of a second one",
      "is_deleted" not in gc and json.loads(gc["value"]) == {"id": "srm-R2FtZUN1YmU=", "name": "GameCube", "added": [2289817513], "removed": []})
fresh = os.path.join(T, "fresh-user", "config")
os.makedirs(fresh)
check("a Steam account that has never had a collection gets the file made", steam_add.add_to_collection(fresh, "Wii", 5) == "Wii"
      and json.loads(json.load(open(os.path.join(fresh, "cloudstorage", "cloud-storage-namespace-1.json")))[0][1]["value"])["added"] == [5])
check("  no console, no collection", steam_add.add_to_collection(fresh, "", 5) is None)

print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

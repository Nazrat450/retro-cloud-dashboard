"""The hub's settings and the setup wizard: config.json's defaults with a hub's own hub-config.json laid on top, the
values every bridge reads from them, the Toolbox scripts filled in with this hub's details as they're downloaded, and
the wizard's own checks (folders, the library's consoles, the settings it writes, the release zips it unpacks).
Everything in a temporary folder; nothing is installed.

    python tests/test_hubsettings.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "dashboard"))
sys.path.insert(0, HERE)
import hubsettings   # noqa: E402
import _sandbox      # noqa: E402

ROOT = tempfile.mkdtemp(prefix="rc-hubsettings-test-")
fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f) if not isinstance(obj, (str, bytes)) else f.write(obj)
    return path


print("Settings: the defaults with a hub's own answers on top")
DASH = os.path.join(ROOT, "dashboard")
write(os.path.join(DASH, "config.json"), {
    "port": 8790, "nasRoot": "", "syncthing": {"url": "http://127.0.0.1:8384", "configXml": ""},
    "library": {"root": "", "systems": [{"id": "gba", "folder": "Game Boy Advance"}, {"id": "nds", "folder": "Nintendo DS"},
                                        {"id": "snes", "folder": "Super Nintendo"}]},
    "platforms": [{"id": "gba", "nasFolder": "GBA (mGBA .srm)"}, {"id": "gc", "nasFolder": "GameCube (Dolphin)"}]})
env_before = os.environ.pop("RC_HUB_CONFIG", None)   # (run_all.py points every test at its made-up hub; this test makes its own)
bare = hubsettings.load(DASH)
check("before the wizard has run: the defaults alone, every path empty",
      hubsettings.saves_root(bare) == "" and hubsettings.backup_root(bare) == "" and hubsettings.library_root(bare) == ""
      and hubsettings.syncthing_config(bare) == "" and hubsettings.threeds_address(bare) == "")
check("  the dashboard and Syncthing addresses from the defaults", hubsettings.dashboard_url(bare) == "http://127.0.0.1:8790"
      and hubsettings.syncthing_url(bare) == "http://127.0.0.1:8384")
write(os.path.join(DASH, "data", hubsettings.HUB_FILE), {
    "port": 9000, "nasRoot": "D:/Saves", "syncthing": {"configXml": "C:/st/config.xml"},
    "library": {"root": "D:/Games"}, "libraryFolders": {"gba": "GBA roms", "snes": ""},
    "extraDevices": [{"id": "N3DS", "type": "n3ds", "address": "192.0.2.40"}],
    "adbPhone": {"device": "PHONEP2-PHONEP3-PHONEP4-PHONEP5-PHONEP6-PHONEP7-PHONEPA-PHONEPB", "serial": "0a1b2c3d"}})
cfg = hubsettings.load(DASH)
check("a hub's value replaces the default", cfg["port"] == 9000 and hubsettings.saves_root(cfg) == "D:/Saves")
check("  an object in both is merged one level deep (the default URL kept, the config file added)",
      hubsettings.syncthing_url(cfg) == "http://127.0.0.1:8384" and hubsettings.syncthing_config(cfg) == "C:/st/config.xml")
check("  the library's root set, every console kept, each renamed as the library has it, one left out",
      hubsettings.library_root(cfg) == "D:/Games"
      and [(s["id"], s["folder"]) for s in cfg["library"]["systems"]] == [("gba", "GBA roms"), ("nds", "Nintendo DS")])
check("  backups beside the saves unless said otherwise", hubsettings.backup_root(cfg) == os.path.join("D:/Saves", "_backups"))
check("  the 3DS's address and the dashboard's port from the hub's answers",
      hubsettings.threeds_address(cfg) == "192.0.2.40" and hubsettings.dashboard_url(cfg) == "http://127.0.0.1:9000")
gc = next(p for p in cfg["platforms"] if p["id"] == "gc")
check("the admin's phone carries the GameCube saves (the phone bridge's folder)",
      gc["adbDevice"]["device"].startswith("PHONEP2") and next(p for p in cfg["platforms"] if p["id"] == "gba").get("adbDevice") is None)
check("a damaged settings file is read as no settings (the defaults still work)",
      write(os.path.join(DASH, "data", hubsettings.HUB_FILE), "{ not json") and hubsettings.load(DASH)["port"] == 8790)
check("RC_HUB_CONFIG points at another settings file",
      (os.environ.__setitem__("RC_HUB_CONFIG", write(os.path.join(ROOT, "other.json"), {"port": 1234})), hubsettings.load(DASH)["port"])[1] == 1234)
os.environ.pop("RC_HUB_CONFIG", None)
check("the dashboard folder: beside a bridge on an installed hub, two folders up in the repo, or RC_DASHBOARD_DIR",
      hubsettings.dashboard_dir(ROOT) == os.path.normpath(DASH)
      and hubsettings.dashboard_dir(os.path.join(REPO, "bridges", "hub")) == os.path.normpath(os.path.join(REPO, "dashboard"))
      and (os.environ.__setitem__("RC_DASHBOARD_DIR", "X:/elsewhere"), hubsettings.dashboard_dir(ROOT))[1] == "X:/elsewhere")
os.environ.pop("RC_DASHBOARD_DIR", None)
check("  a folder with no dashboard near it: itself", hubsettings.dashboard_dir(os.path.join(ROOT, "a", "b", "c", "nowhere")) == os.path.normpath(os.path.join(ROOT, "a", "b", "c", "nowhere")))
if env_before:
    os.environ["RC_HUB_CONFIG"] = env_before

print("Toolbox scripts: this hub's details filled in as they're downloaded")
server = _sandbox.load_server(os.path.join(ROOT, "srv"))
script = write(os.path.join(ROOT, "tb", "Scripts", "Check.bat"), "hub '__RC_HUB_ID__' at '__RC_HUB_URL__' key '__RC_HUB_SSH_KEY__'")
plain = write(os.path.join(ROOT, "tb", "Scripts", "Plain.bat"), "@echo off")
server.hub_id = lambda: "HUBHUB2-HUBHUB3-HUBHUB4-HUBHUB5-HUBHUB6-HUBHUB7-HUBHUBA-HUBHUBB"
server.public_cfg = lambda: {"url": "https://retro.example.com/"}
home = os.path.join(ROOT, "home")
write(os.path.join(home, ".ssh", "id_ed25519.pub"), "ssh-ed25519 AAAATEST retro-cloud-hub\n")
real_expand = server.os.path.expanduser
server.os.path.expanduser = lambda p: home if p == "~" else real_expand(p)
got = server.stamped_script(script)
text = open(got, encoding="utf-8").read()
check("the hub's Syncthing ID, its public address and its SSH key go in; the original is left as it was",
      text == "hub 'HUBHUB2-HUBHUB3-HUBHUB4-HUBHUB5-HUBHUB6-HUBHUB7-HUBHUBA-HUBHUBB' at 'https://retro.example.com' key 'ssh-ed25519 AAAATEST retro-cloud-hub'"
      and got != script and "__RC_HUB_ID__" in open(script, encoding="utf-8").read())
check("  a script with nothing to fill in is sent as it is", server.stamped_script(plain) == plain)
server.public_cfg = lambda: {}
check("  no public address: the home-network one", server.hub_url().startswith("http://") and server.hub_url().endswith(":8790"))
check("  this PC's home-network address is an address", server.hub_lan_address().count(".") == 3)
os.remove(os.path.join(home, ".ssh", "id_ed25519.pub"))
check("  no SSH key made yet: nothing", server.hub_ssh_key() == "")
server.os.path.expanduser = real_expand
check("the dashboard restarts itself when its settings change (their time is part of what it watches)",
      os.path.join(server.HERE, "data", "hub-config.json") in server.CODE_FILES and len(server.code_stamp()) == len(server.CODE_FILES))

print("The setup wizard")
spec = importlib.util.spec_from_file_location("wizard", os.path.join(REPO, "install", "wizard.py"))
wizard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wizard)
lib = os.path.join(ROOT, "Games")
for name, f in (("Game Boy Advance", "a.gba"), ("NDS", "b.nds"), ("Mystery", "c.sfc"), ("Odd", "readme.txt")):
    write(os.path.join(lib, name, f), "x")
os.makedirs(os.path.join(lib, "_hidden"))
scan = wizard.scan_library(lib)
check("the library's folders and the console each holds: by name, else by what's in it, unknown left for the person",
      {r["name"]: r["guess"] for r in scan["folders"]} == {"Game Boy Advance": "gba", "NDS": "nds", "Mystery": "snes", "Odd": None}
      and scan["mapping"] == {"gba": "Game Boy Advance", "nds": "NDS", "snes": "Mystery"})
check("  longest name wins (Game Boy Advance isn't Game Boy)", wizard.guess_console("Gameboy Advance Collection", []) == "gba"
      and wizard.guess_console("Game Boy", []) == "gb")
check("a folder Retro Cloud can keep things in", wizard.check_folder(lib)["ok"])
check("  one that isn't there, and one made when asked", not wizard.check_folder(os.path.join(ROOT, "nope"))["ok"]
      and wizard.check_folder(os.path.join(ROOT, "made"), create=True)["ok"] and os.path.isdir(os.path.join(ROOT, "made")))
check("  a relative path or nothing is refused", not wizard.check_folder("Saves")["ok"] and not wizard.check_folder("")["ok"])
check("the folder picker lists folders, and drives at the top", "Game Boy Advance" in wizard.list_dirs(lib)["dirs"]
      and wizard.list_dirs("")["path"] == "" and any(d.startswith("C:") for d in wizard.list_dirs("")["dirs"]))
answers = {"saves": "D:\\Retro\\Saves\\", "library": "D:\\Games", "toolbox": "D:\\Retro\\Toolbox", "port": 8790,
           "publicUrl": "https://retro.example.com/", "libraryFolders": {"gba": "Game Boy Advance"},
           "pc": {"on": True, "name": "Desk PC", "address": "192.0.2.20", "user": "you", "gamesFolder": "E:/Games/", "syncthing": "pcpcpc2-xyz"},
           "phone": {"on": True, "name": "Phone", "serial": "0a1b2c3d", "syncthing": "PHONEP2-PHONEP3-PHONEP4-PHONEP5-PHONEP6-PHONEP7-PHONEPA-PHONEPB"},
           "handheld": {"on": True, "name": "Handheld", "address": "192.0.2.30", "syncthing": ""},
           "n3ds": {"on": True, "name": "3DS", "address": "192.0.2.40"}, "appFingerprints": "AA:BB, CC:DD"}
hc = wizard.hub_config(answers, "C:/st/config.xml", "http://127.0.0.1:8384", "HUBHUB2-HUBHUB3-HUBHUB4-HUBHUB5-HUBHUB6-HUBHUB7-HUBHUBA-HUBHUBB")
devs = hc["library"]["devices"]
check("the settings the wizard writes: the folders (without a trailing slash), the public address, the fingerprints",
      hc["nasRoot"] == "D:\\Retro\\Saves" and hc["public"]["url"] == "https://retro.example.com" and hc["androidApp"]["fingerprints"] == ["AA:BB", "CC:DD"]
      and hc["syncthing"] == {"configXml": "C:/st/config.xml", "url": "http://127.0.0.1:8384"})
check("  each device the hub reaches: a PC over SSH on its games drive, the phone over ADB, the handheld's share, the 3DS",
      devs["PC"]["host"] == "you@192.0.2.20" and devs["PC"]["drive"] == "E" and devs["PC"]["systems"]["gba"] == "E:/Games/Game Boy Advance"
      and devs["PC"]["syncthing"] == "PCPCPC2" and devs["PC"]["azahar"] == "C:/Users/you/AppData/Roaming/Azahar/sdmc" and devs["PHONE"]["via"] == "adb" and hc["adbPhone"]["serial"] == "0a1b2c3d"
      and devs["HANDHELD"]["share"] == "\\\\192.0.2.30\\share" and "syncthing" not in devs["HANDHELD"]
      and hc["extraDevices"][0]["address"] == "192.0.2.40" and devs["N3DS"]["type"] == "n3ds")
none = wizard.hub_config(dict(answers, pc={"on": False}, phone={"on": False}, handheld={"on": False}, n3ds={"on": False}, appFingerprints=""), "", "")
check("  the hub is named Retro Cloud hub on everyone's pages, not after the PC", hc["devices"]["HUBHUB2-HUBHUB3-HUBHUB4-HUBHUB5-HUBHUB6-HUBHUB7-HUBHUBA-HUBHUBB"] == {"label": "Retro Cloud hub", "type": "hub"})
check("  none ticked: no devices, no phone, no fingerprints", none["library"]["devices"] == {} and none["extraDevices"] == []
      and "adbPhone" not in none and "androidApp" not in none)
cores = os.path.join(ROOT, "retro-cloud-browser-cores.zip")
with zipfile.ZipFile(cores, "w") as z:
    z.writestr("ra/mgba-legacy-wasm.data", b"core")
    z.writestr("rc/reports/melonds.json", b"{}")
target = os.path.join(ROOT, "install")
check("the browser cores unpack into the dashboard's emulatorjs folder",
      wizard.install_cores(cores, target) == 2 and os.path.isfile(os.path.join(target, "dashboard", "data", "emulatorjs", "ra", "mgba-legacy-wasm.data")))
bad = os.path.join(ROOT, "bad.zip")
with zipfile.ZipFile(bad, "w") as z:
    z.writestr("ra/../../escape.txt", b"x")
try:
    wizard.install_cores(bad, target)
    refused = False
except ValueError:
    refused = True
check("  a zip reaching outside its folders is refused, nothing unpacked", refused and not os.path.exists(os.path.join(target, "dashboard", "escape.txt")))
check("a release zip is found beside Setup.bat, or the one chosen", wizard.find_zip("no-such-*.zip") == ""
      and wizard.find_cores_zip(cores) == cores and wizard.find_zip("x", os.path.join(ROOT, "missing.zip")) == "")
real_run = wizard.run
wizard.run = lambda cmd, timeout=120, **kw: (0, '"D:\\Retro Cloud\\dashboard\\server.py"')
check("running Setup again finds the install wherever it is (its Dashboard task says)", wizard.installed_target() == "D:\\Retro Cloud")
wizard.run = lambda cmd, timeout=120, **kw: (0, "")
check("  and nothing when Retro Cloud isn't installed", wizard.installed_target() == "")
wizard.run = real_run
wizard.DEMO["on"] = True
check("the demo stands in for this PC (for screenshots): nothing of the real one", wizard.status("")["syncthing"]["id"].startswith("ABCDEF2")
      and wizard.tailscale_funnel(8791)["url"].endswith("example-tailnet.ts.net"))
wizard.DEMO["on"] = False

check("two hubs on one PC get different bridge locks; the same hub always the same one, however its folder is written",
      hubsettings.lock_name("ds", "C:\\RetroCloud") != hubsettings.lock_name("ds", "D:\\RetroCloud Sandbox")
      and hubsettings.lock_name("ds", "C:\\RetroCloud") == hubsettings.lock_name("ds", "c:/retrocloud/")
      and hubsettings.lock_name("ds", "C:\\RetroCloud").startswith("Global\\RetroCloud-bridge-ds-"))

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

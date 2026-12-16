"""The Steam helper on someone else's PC (dashboard/pc/steam_helper.py), against a made-up Steam folder and ROMs folder.

    python tests/test_steam_helper.py
"""
import json
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "dashboard", "pc"))
import steam_helper  # noqa: E402
import steam_add  # noqa: E402
import vdf  # noqa: E402

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


steam_add.steam_running = lambda: False   # never touch a real Steam
T = tempfile.mkdtemp(prefix="rc-steamhelper-test-")
steam_helper.HOME = os.path.join(T, "home")
os.makedirs(steam_helper.HOME)
steam_helper.CONFIG = os.path.join(steam_helper.HOME, "config.json")
steam_helper.LOG = os.path.join(steam_helper.HOME, "helper.log")
STEAM = os.path.join(T, "Steam")
ucfg = os.path.join(STEAM, "userdata", "4242", "config")
os.makedirs(ucfg)
with open(os.path.join(ucfg, "shortcuts.vdf"), "wb") as f:
    vdf.binary_dump({"shortcuts": {}}, f)
ROMS = os.path.join(T, "Retro Cloud ROMs")
os.makedirs(os.path.join(ROMS, "GBA"))
open(os.path.join(ROMS, "GBA", "Emerald.gba"), "wb").write(b"rom")
EMU = os.path.join(T, "Emu", "mGBA.exe")
os.makedirs(os.path.dirname(EMU))
open(EMU, "wb").write(b"MZ")
cfg = {"device": "INBOX-RLYPC00", "steam": STEAM, "user": "4242", "roms": ROMS,
       "emulators": {"gba": {"exe": EMU, "launch": '-f "{rom}"', "tag": "Game Boy Advance"}, "nds": None}}
steam_helper.write_json(steam_helper.CONFIG, cfg)
REQ = os.path.join(ROMS, ".retrocloud-steam", "requests")
RES = os.path.join(ROMS, ".retrocloud-steam", "results")
os.makedirs(REQ)
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 40


def request(rid, **kw):
    r = dict({"id": rid, "action": "add", "rom": "/GBA/Emerald.gba", "folder": "/GBA", "system": "gba", "name": "Pokemon Emerald"}, **kw)
    for fn in (r.get("art") or {}).values():
        open(os.path.join(REQ, fn), "wb").write(PNG if "png" in fn else b"MZ<not a picture>")
    steam_helper.write_json(os.path.join(REQ, rid + ".json"), r)


def result(rid):
    with open(os.path.join(RES, rid + ".json"), encoding="utf-8") as f:
        return json.load(f)


def _err(fn):
    try:
        fn()
    except Exception as e:
        return e


def shortcuts():
    with open(os.path.join(ucfg, "shortcuts.vdf"), "rb") as f:
        return list(vdf.binary_load(f)["shortcuts"].values())


print("Adding a game the dashboard asked for")
request("j1", art={"poster": "j1-poster.png", "hero": "j1-hero.exe", "logo": "j1-logo.pngx"})
open(os.path.join(REQ, "notes.txt"), "w").write("not a request")
check("one pass handles the request", steam_helper.one_pass(steam_helper.load_config()) == 1)
r = result("j1")
sc = shortcuts()
check("the game is in Steam, started with the emulator typed into the setup on this PC",
      r["ok"] and r["added"] and len(sc) == 1 and sc[0]["Exe"] == '"' + EMU + '"'
      and sc[0]["LaunchOptions"] == '-f "' + os.path.join(ROMS, "GBA", "Emerald.gba") + '"' and sc[0]["tags"] == {"0": "Game Boy Advance"})
grid = os.listdir(os.path.join(ucfg, "grid"))
check("  with its art: only real pictures, named by what they really are (a picture called .pngx is a .png)",
      r["art"] == ["logo", "poster"] and any(f.endswith("p.png") for f in grid) and any(f.endswith("_logo.png") for f in grid)
      and not any(f.endswith((".exe", ".pngx")) for f in grid))
check("  the request and its art are tidied away", sorted(os.listdir(REQ)) == ["notes.txt"])
st = json.load(open(os.path.join(RES, "status.json"), encoding="utf-8"))
check("its status says which consoles are set up and what's in Steam, as paths inside the ROMs folder",
      st["systems"] == ["gba"] and st["shortcuts"][0]["roms"] == ["\\gba\\emerald.gba"] and st["device"] == "INBOX-RLYPC00" and st["error"] is None)
check("  and the log says what happened", "Pokemon Emerald" in open(steam_helper.LOG, encoding="utf-8").read())
before = os.path.getmtime(os.path.join(RES, "status.json"))
os.utime(os.path.join(RES, "status.json"), (before - 100, before - 100))
check("  a pass with nothing new doesn't rewrite the status (Syncthing would carry every write)",
      steam_helper.one_pass(steam_helper.load_config()) == 0 and os.path.getmtime(os.path.join(RES, "status.json")) == before - 100)

print("What a request can't do")
request("j2")
steam_helper.one_pass(steam_helper.load_config())
check("asking again for the same game: it's already there", result("j2").get("already") and len(shortcuts()) == 1)
request("j3", rom="/../../Windows/System32/calc.exe", folder="/GBA")
steam_helper.one_pass(steam_helper.load_config())
check("nothing outside the ROMs folder", not result("j3")["ok"] and "ROMs folder" in result("j3")["error"] and len(shortcuts()) == 1)
open(os.path.join(ROMS, "GBA", "x.nds"), "wb").write(b"rom")
request("j4", rom="/GBA/x.nds", system="nds")
steam_helper.one_pass(steam_helper.load_config())
check("a console with no emulator set up on this PC says to run the setup again", "setup again" in result("j4")["error"])
request("j5", rom="/GBA/Late.gba", name="Late")
steam_helper.one_pass(steam_helper.load_config())
check("a game sent with Add to Steam that's still downloading: the request waits for it (no answer yet)",
      not os.path.exists(os.path.join(RES, "j5.json")) and os.path.exists(os.path.join(REQ, "j5.json")))
open(os.path.join(ROMS, "GBA", "Late.gba"), "wb").write(b"rom")
steam_helper.one_pass(steam_helper.load_config())
check("  and is added as soon as it arrives", result("j5").get("added") and not os.path.exists(os.path.join(REQ, "j5.json")))
request("j5b", rom="/GBA/Never.gba", name="Never")
steam_helper.one_pass(steam_helper.load_config())
steam_helper.WAITING["j5b"] -= steam_helper.WAIT_ROM + 1
steam_helper.one_pass(steam_helper.load_config())
check("  one that never arrives says so after 6 hours", "didn't arrive" in result("j5b")["error"])
open(os.path.join(ROMS, "GBA", "Arty.gba"), "wb").write(b"rom")
steam_helper.write_json(os.path.join(REQ, "j5c.json"), {"id": "j5c", "rom": "/GBA/Arty.gba", "folder": "/GBA", "system": "gba", "name": "Arty",
                                                        "art": {"poster": "j5c-poster.png"}})
steam_helper.one_pass(steam_helper.load_config())
check("art still on its way: the request waits for it", not os.path.exists(os.path.join(RES, "j5c.json")))
steam_helper.WAITING["j5c"] -= steam_helper.WAIT_ART + 1
steam_helper.one_pass(steam_helper.load_config())
check("  but not for ever: after 10 minutes it's added without it", result("j5c").get("added") and result("j5c")["art"] == [])
old_art = os.path.join(REQ, "j5c-poster.png")
open(old_art, "wb").write(PNG)
os.utime(old_art, (1, 1))
steam_helper.one_pass(steam_helper.load_config())
check("  art that turns up a day after its request was done is tidied away", not os.path.exists(old_art))
cfg2 = dict(cfg, emulators={"gba": {"exe": os.path.join(T, "gone.exe"), "launch": '"{rom}"', "tag": "GBA"}})
steam_helper.write_json(steam_helper.CONFIG, cfg2)
open(os.path.join(ROMS, "GBA", "Ruby.gba"), "wb").write(b"rom")
request("j6", rom="/GBA/Ruby.gba", name="Ruby")
steam_helper.one_pass(steam_helper.load_config())
check("an emulator that's been uninstalled says so", "isn't there any more" in result("j6")["error"])
steam_helper.write_json(steam_helper.CONFIG, cfg)
steam_helper.write_json(os.path.join(REQ, "j7.json"), {"id": "j7", "rom": "/GBA/Ruby.gba", "folder": "/GBA", "system": "gba"})
real_run = steam_add.run
steam_add.run = lambda job: (_ for _ in ()).throw(RuntimeError("Steam didn't close"))
steam_helper.one_pass(steam_helper.load_config())
steam_add.run = real_run
check("anything that goes wrong is reported back, not lost", "Steam didn't close" in result("j7")["error"])
open(os.path.join(REQ, "half.json"), "w").write('{"id": "half", "ro')
check("  a request still arriving is left for next time", steam_helper.one_pass(steam_helper.load_config()) == 0 and os.path.exists(os.path.join(REQ, "half.json")))
os.remove(os.path.join(REQ, "half.json"))

print("The emulator is always the one chosen on this PC")
EMU2 = os.path.join(T, "Emu", "other.exe")
open(EMU2, "wb").write(b"MZ")
steam_helper.write_json(steam_helper.CONFIG, dict(cfg, emulators={"gba": {"exe": EMU2, "launch": '"{rom}"', "tag": "Game Boy Advance"}}))
open(os.path.join(ROMS, "GBA", "Sapphire.gba"), "wb").write(b"rom")
request("j9", rom="/GBA/Sapphire.gba", name="Sapphire")
steam_helper.one_pass(steam_helper.load_config())
sap = next(x for x in shortcuts() if x["AppName"] == "Sapphire")
check("after changing a console's emulator in the setup, new games use the new one (not copied from older shortcuts)", sap["Exe"] == '"' + EMU2 + '"')
steam_helper.write_json(steam_helper.CONFIG, cfg)
os.remove(os.path.join(ucfg, "shortcuts.vdf"))
check("a Steam account with no non-Steam games yet: nothing listed, no error", steam_helper.status(cfg)["shortcuts"] == [] and steam_helper.status(cfg)["error"] is None)
request("j10", rom="/GBA/Sapphire.gba", name="Sapphire")
steam_helper.one_pass(steam_helper.load_config())
check("  and the first game added makes Steam's shortcut file", result("j10").get("added") and [x["AppName"] for x in shortcuts()] == ["Sapphire"])
request("j8a", action="remove", rom="/GBA/Sapphire.gba", name="Sapphire")
steam_helper.one_pass(steam_helper.load_config())

check("a ROMs folder at the top of a drive works (D:\\), and the folder itself isn't a game",
      steam_helper.inside("D:\\", "/GBA/x.gba").lower() == "d:\\gba\\x.gba" and "ROMs folder" in str(_err(lambda: steam_helper.inside("D:\\", "/"))))
print("Taking a game back out")
request("j8", action="remove", rom="/GBA/Late.gba", name="Late")
request("j8b", action="remove", rom="/GBA/Arty.gba", name="Arty")
steam_helper.one_pass(steam_helper.load_config())
check("remove takes the shortcut out", result("j8a").get("removed") and result("j8").get("ok") and result("j8b").get("ok") and shortcuts() == [])
check("  and the status follows", json.load(open(os.path.join(RES, "status.json"), encoding="utf-8"))["shortcuts"] == [])

print("Pictures, Steam that can't be read, starting up")
w = os.path.join(T, "a.webp")
open(w, "wb").write(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
r2 = os.path.join(T, "b.wav")
open(r2, "wb").write(b"RIFF\x00\x00\x00\x00WAVEfmt ")
check("WebP is a picture, a WAV isn't, nor is a missing file", steam_helper.is_image(w) and not steam_helper.is_image(r2) and not steam_helper.is_image(os.path.join(T, "nope")))
real_max = steam_helper.MAX_ART
steam_helper.MAX_ART = 4
check("  nor anything huge", not steam_helper.is_image(w))
steam_helper.MAX_ART = real_max
st = steam_helper.status(dict(cfg, user="9999"))
check("a Steam account that isn't there: the status says so instead of stopping", st["shortcuts"] == [] and st["error"])
steam_helper.main(["--once"])
check("one pass from the command line", "started" in open(steam_helper.LOG, encoding="utf-8").read())
lock = steam_helper.single(os.path.join(steam_helper.HOME, "helper.lock"))
check("only one helper runs at a time", lock is not None and steam_helper.single(os.path.join(steam_helper.HOME, "helper.lock")) is None)
steam_helper.main(["--once"])   # a second one quietly leaves
lock.close()
os.remove(steam_helper.CONFIG)
steam_helper.main(["--once"])
check("no settings yet: logged, not a crash", "Traceback" in open(steam_helper.LOG, encoding="utf-8").read())
steam_helper.LOG = os.path.join(T, "no-such-dir", "x.log")
steam_helper.log("x")
check("  a log that can't be written doesn't stop it", True)
calls = []
steam_helper.time.sleep = lambda s: (_ for _ in ()).throw(KeyboardInterrupt())
steam_helper.write_json(steam_helper.CONFIG, cfg)
try:
    steam_helper.main([])
except KeyboardInterrupt:
    calls.append("loop")
check("without --once it keeps watching", calls == ["loop"])

print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

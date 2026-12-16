"""The toolbox's Retro Cloud folder check (toolbox/Retro Cloud folder check.bat) against a real Syncthing, in a sandbox.

    python tests/test_folder_check.py

A throwaway Syncthing (this PC's own syncthing.exe, its own settings folder, every network feature off: it never
leaves this machine) is set up like a PC with its Retro Cloud folders in a mess, the script is run, and Syncthing
itself is asked what its settings are now. Skipped where there's no syncthing.exe.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAT = os.path.join(REPO, "toolbox", "Retro Cloud folder check.bat")
EXE = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Syncthing", "syncthing.exe")
ROOT = tempfile.mkdtemp(prefix="rc-fix-test-")
fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        fails += 1


if not os.path.isfile(EXE):
    print("  (no syncthing.exe on this PC: skipped)")
    print("RESULT: 0 failure(s)")
    sys.exit(0)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def generate(home):
    env = dict(os.environ, STNODEFAULTFOLDER="1", STNOUPGRADE="1")
    subprocess.run([EXE, "generate", f"--home={home}"], env=env, capture_output=True, timeout=120, check=True)
    return re.search(r'<device id="([A-Z0-9-]{63})"', open(os.path.join(home, "config.xml"), encoding="utf-8").read()).group(1)


HOME = os.path.join(ROOT, "st")
ME = generate(HOME)
HUB = generate(os.path.join(ROOT, "hub"))          # a real device id for "the hub" (never started)
GUI, LISTEN, KEY = free_port(), free_port(), "test-api-key-1234567890"
cfg = open(os.path.join(HOME, "config.xml"), encoding="utf-8").read()
gui_at = cfg.index("<gui")
gui_end = cfg.index("</gui>", gui_at)
gui = re.sub(r"<address>[^<]*</address>", f"<address>127.0.0.1:{GUI}</address>", cfg[gui_at:gui_end], count=1)
gui = re.sub(r"<apikey>[^<]*</apikey>", f"<apikey>{KEY}</apikey>", gui) if "<apikey>" in gui else gui + f"<apikey>{KEY}</apikey>"
gui = re.sub(r'tls="true"', 'tls="false"', gui)
cfg = cfg[:gui_at] + gui + cfg[gui_end:]
for tag, val in {"globalAnnounceEnabled": "false", "localAnnounceEnabled": "false", "relaysEnabled": "false", "natEnabled": "false",
                 "urAccepted": "-1", "autoUpgradeIntervalH": "0", "crashReportingEnabled": "false", "startBrowser": "false"}.items():
    cfg = re.sub(f"<{tag}>[^<]*</{tag}>", f"<{tag}>{val}</{tag}>", cfg)
cfg = re.sub(r"<listenAddress>[^<]*</listenAddress>", f"<listenAddress>tcp://127.0.0.1:{LISTEN}</listenAddress>", cfg)
open(os.path.join(HOME, "config.xml"), "w", encoding="utf-8").write(cfg)

USER = os.path.join(ROOT, "user")
os.makedirs(USER)
proc = subprocess.Popen([EXE, "serve", f"--home={HOME}", "--no-browser", "--no-restart"], cwd=USER, env=dict(os.environ, STNOUPGRADE="1", STNODEFAULTFOLDER="1"),
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def st(method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{GUI}{path}", method=method, headers={"X-API-Key": KEY, "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=20) as r:
        t = r.read()
    return json.loads(t) if t else None


try:
    for _ in range(120):
        try:
            st("GET", "/rest/system/ping")
            break
        except Exception:
            time.sleep(0.5)

    # ---------------------------------------------------------------- the PC, in a mess
    EMU = os.path.join(ROOT, "pc")
    os.makedirs(os.path.join(EMU, "Azahar", "user", "sdmc", "Nintendo 3DS"))
    open(os.path.join(EMU, "Azahar", "azahar.exe"), "w").close()
    os.makedirs(os.path.join(EMU, "Dolphin", "User", "GC", "USA"))
    open(os.path.join(EMU, "Dolphin", "Dolphin.exe"), "w").close()
    open(os.path.join(EMU, "Dolphin", "portable.txt"), "w").close()
    os.makedirs(os.path.join(EMU, "Dolphin", "User", "Wii", "title"))
    open(os.path.join(EMU, "Dolphin", "User", "Wii", "title", "banner.bin"), "w").write("a Wii save")
    os.makedirs(os.path.join(EMU, "Ryujinx"))
    open(os.path.join(EMU, "Ryujinx", "Ryujinx.exe"), "w").close()   # installed, but it has never saved: no bis/user yet
    for d in ("Documents", "Roaming", "Local"):
        os.makedirs(os.path.join(USER, d))

    def folder(fid, label, path, devices, **more):
        os.makedirs(path, exist_ok=True)
        f = st("GET", "/rest/config/defaults/folder")
        f.update(id=fid, label=label, path=path, devices=[{"deviceID": d} for d in devices], **more)
        st("PUT", f"/rest/config/folders/{fid}", f)
        return path

    dev = st("GET", "/rest/config/defaults/device")
    dev.update(deviceID=HUB, name="Retro Cloud", addresses=["tcp://127.0.0.1:1"],
               ignoredFolders=[{"id": "gc-dolphin@morgan", "label": "GameCube (Dolphin)", "time": "2026-11-29T20:15:00Z"}])
    st("PUT", f"/rest/config/devices/{HUB}", dev)
    gba = folder("gba-mgba@morgan", "GBA (mGBA .srm)", os.path.join(ROOT, "saves", "gba"), [ME, HUB], paused=True, type="receiveonly")
    snes = folder("snes-retroarch@morgan", "SNES (RetroArch)", os.path.join(ROOT, "saves", "snes"), [ME])
    n64 = folder("n64-project64@morgan", "N64 (Project64)", os.path.join(ROOT, "saves", "n64"), [ME, HUB])
    ps1 = folder("ps1-duckstation@morgan", "PS1 (DuckStation)", os.path.join(ROOT, "saves", "ps1"), [ME, HUB])
    photos = folder("my-photos", "Photos", os.path.join(ROOT, "photos"), [ME], paused=True)
    wii = folder("wii-dolphin@morgan", "Wii (Dolphin)", os.path.join(ROOT, "saves", "wii"), [ME, HUB])
    open(os.path.join(wii, "something.bin"), "w").write("other files")
    time.sleep(2)
    shutil.rmtree(os.path.join(n64, ".stfolder"), ignore_errors=True)
    shutil.rmtree(ps1, ignore_errors=True)
    pending = {"3ds-citra@morgan": {"offeredBy": {HUB: {"label": "3DS (Citra-Azahar)", "time": "2026-11-29T20:15:00Z"}}},
               "md-retroarch@morgan": {"offeredBy": {HUB: {"label": "Mega Drive (RetroArch)", "time": "2026-11-29T20:15:00Z"}}},
               "switch-ryujinx@morgan": {"offeredBy": {HUB: {"label": "Switch (Ryujinx)", "time": "2026-11-29T20:15:00Z"}}},
               "someone-else": {"offeredBy": {"AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG-HHHHHHH": {"label": "Not ours"}}}}

    def run(roots=None, offered=None):
        report = os.path.join(ROOT, f"report-{time.time()}.json")
        env = dict(os.environ, RC_FIX_TEST="1", RC_FIX_TEST_NOWAIT="1", RC_FIX_ST_HOME=HOME, RC_FIX_HUB=HUB, RC_FIX_ROOTS=roots or EMU, RC_FIX_DOCS=os.path.join(USER, "Documents"),
                   RC_FIX_TEST_PENDING=json.dumps(pending if offered is None else offered), RC_FIX_REPORT=report, APPDATA=os.path.join(USER, "Roaming"),
                   LOCALAPPDATA=os.path.join(USER, "Local"), USERPROFILE=USER)
        p = subprocess.run(["cmd", "/c", BAT], env=env, capture_output=True, text=True, timeout=300)
        out = json.load(open(report, encoding="utf-8-sig")) if os.path.exists(report) else [{"What": "run", "Result": "no report", "Detail": p.stdout + p.stderr}]
        out = out if isinstance(out, list) else [out]
        return {r["What"]: r for r in out}, p.stdout + p.stderr

    print("A PC whose Retro Cloud folders are in a mess")
    res, out = run()
    if "run" in res:
        print("   ", res["run"]["Detail"][-600:])
    folders = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    shared = lambda f: sorted(d["deviceID"] for d in f["devices"]) == sorted([ME, HUB])   # noqa: E731
    t3 = folders.get("3ds-citra@morgan")
    check("the 3DS folder it was offered is added on Azahar's sdmc folder, shared with Retro Cloud, both ways",
          t3 is not None and os.path.normcase(t3["path"]) == os.path.normcase(os.path.join(EMU, "Azahar", "user", "sdmc"))
          and shared(t3) and t3["type"] == "sendreceive" and not t3["paused"] and res["3DS (Citra-Azahar)"]["Result"] == "Fixed")
    gc = folders.get("gc-dolphin@morgan")
    hubdev = st("GET", f"/rest/config/devices/{HUB}")
    check("  the GameCube folder once ignored is added on Dolphin's GC folder, and no longer ignored",
          gc is not None and os.path.normcase(gc["path"]) == os.path.normcase(os.path.join(EMU, "Dolphin", "User", "GC")) and shared(gc)
          and not hubdev.get("ignoredFolders") and "ignored before" in res["GameCube (Dolphin)"]["Detail"])
    md = folders.get("md-retroarch@morgan")
    check("  one with no emulator found goes on a new folder of its own, and says to point the emulator there",
          md is not None and os.path.normcase(md["path"]) == os.path.normcase(os.path.join(USER, "Retro Cloud", "Mega Drive (RetroArch)"))
          and os.path.isdir(md["path"]) and "point the emulator" in res["Mega Drive (RetroArch)"]["Detail"])
    check("  a folder someone else offered is left alone", "someone-else" not in folders)
    check("a paused, receive-only folder is unpaused and set to send and receive",
          not folders["gba-mgba@morgan"]["paused"] and folders["gba-mgba@morgan"]["type"] == "sendreceive" and res["GBA (mGBA .srm)"]["Result"] == "Fixed")
    check("  one no longer shared with Retro Cloud is shared again", shared(folders["snes-retroarch@morgan"]) and res["SNES (RetroArch)"]["Result"] == "Fixed")
    check("  one missing its Syncthing marker gets it back", os.path.isdir(os.path.join(n64, ".stfolder")) and "marker" in res["N64 (Project64)"]["Detail"])
    check("  one whose folder is gone is explained, not changed",
          res["PS1 (DuckStation)"]["Result"] == "Needs you" and "isn't there any more" in res["PS1 (DuckStation)"]["Detail"]
          and folders["ps1-duckstation@morgan"]["path"] == ps1 and not os.path.exists(ps1))
    check("  a folder that isn't Retro Cloud's is left exactly as it was", folders["my-photos"]["paused"] and "Photos" not in res)
    check("  and it says the hub can't be reached right now (it's checked anyway)", res["Retro Cloud"]["Result"] == "Not reachable now")
    check("one offered while its emulator hasn't made its save folder yet waits (a folder elsewhere would stay empty)",
          "switch-ryujinx@morgan" not in folders and res["Switch (Ryujinx)"]["Result"] == "Left for now"
          and "Ryujinx is on this PC but hasn't made its save folder yet" in res["Switch (Ryujinx)"]["Detail"])
    check("a folder that holds files somewhere other than where its emulator saves is explained, not moved",
          res["Wii (Dolphin)"]["Result"] == "Needs you" and "Dolphin keeps its saves in" in res["Wii (Dolphin)"]["Detail"]
          and folders["wii-dolphin@morgan"]["path"] == wii)

    print("Run again")
    res2, out = run()
    folders2 = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    check("nothing more to do: each folder is OK (the gone one still explained), none added twice",
          len(folders2) == len(folders) and all(r["Result"] in ("OK", "Needs you", "Not reachable now", "Left for now") for r in res2.values())
          and res2["3DS (Citra-Azahar)"]["Result"] == "OK" and res2["PS1 (DuckStation)"]["Result"] == "Needs you")

    print("Morgan's case: the 3DS folder made before Azahar had saved, so on an empty folder of its own")
    empty = os.path.join(USER, "Retro Cloud", "3DS (Citra-Azahar)")
    st("DELETE", "/rest/config/folders/3ds-citra@morgan")
    folder("3ds-citra@morgan", "3DS (Citra-Azahar)", empty, [ME, HUB])
    time.sleep(2)
    res3, out = run()
    t3 = {f["id"]: f for f in st("GET", "/rest/config/folders")}["3ds-citra@morgan"]
    check("it's moved to Azahar's sdmc folder (where the saves are), still shared with Retro Cloud, both ways",
          os.path.normcase(t3["path"]) == os.path.normcase(os.path.join(EMU, "Azahar", "user", "sdmc")) and shared(t3) and t3["type"] == "sendreceive"
          and res3["3DS (Citra-Azahar)"]["Result"] == "Fixed" and "Moved to where Azahar keeps its saves" in res3["3DS (Citra-Azahar)"]["Detail"])
    res4, out = run()
    check("  and the next run finds it right", res4["3DS (Citra-Azahar)"]["Result"] == "OK")

    print("Morgan's PC: Auto Accept added every folder by itself, with no proper place")
    os.makedirs(os.path.join(EMU, "GBA"))
    open(os.path.join(EMU, "GBA", "visualboyadvance-m.exe"), "w").close()
    vbam = os.path.join(USER, "Local", "visualboyadvance-m", "vbam.ini")
    os.makedirs(os.path.dirname(vbam))
    open(vbam, "w", newline="").write("[General]\r\nBatteryDir=\r\nRecentFile1=x\r\n[Joypad]\r\nDefault=1\r\n")
    os.makedirs(os.path.join(EMU, "DS"))
    open(os.path.join(EMU, "DS", "melonDS.exe"), "w").close()
    mtoml = os.path.join(EMU, "DS", "melonDS.toml")
    open(mtoml, "w", newline="").write("[Instance0]\r\nJoystickID = 0\r\n\r\n[Emu]\r\nConsoleType = 0\r\n")
    roms = os.path.join(ROOT, "Retro Cloud ROMs")
    for rel in ("GBA/Pokemon - FireRed Version (USA, Europe) (Rev 1).gba", "GBA/Pokemon - Emerald Version (USA, Europe).gba",
                "NDS/Pokemon - Black Version (USA, Europe) (NDSi Enhanced).nds"):
        os.makedirs(os.path.dirname(os.path.join(roms, rel)), exist_ok=True)
        open(os.path.join(roms, rel), "w").close()
    folder("roms-test123@morgan", "Retro Cloud ROMs", roms, [ME, HUB])
    for rel, files in (("gba-mgba morgan", {"Pokemon Fire Red.sav": "firered", "Pokemon Fire Red.srm": "firered"}),
                       ("ds-melonds morgan", {"Pokemon Black Version (DSi Enhanced).sav": "black"}), ("ps2-pcsx2 morgan", {})):
        os.makedirs(os.path.join(USER, rel), exist_ok=True)
        for n, data in files.items():
            open(os.path.join(USER, rel, n), "w").write(data)
    for fid, label, rel in (("gba-mgba@morgan", "GBA (mGBA .srm)", "gba-mgba morgan"), ("ds-melonds@morgan", "DS (melonDS)", "ds-melonds morgan"),
                            ("ps2-pcsx2@morgan", "PS2 (PCSX2)", "ps2-pcsx2 morgan")):
        st("DELETE", f"/rest/config/folders/{fid}") if fid in {f["id"] for f in st("GET", "/rest/config/folders")} else None
        f = st("GET", "/rest/config/defaults/folder")
        f.update(id=fid, label=label, path=rel, devices=[{"deviceID": ME}, {"deviceID": HUB}])
        st("PUT", f"/rest/config/folders/{fid}", f)
    d = st("GET", f"/rest/config/devices/{HUB}")
    d["autoAcceptFolders"] = True
    st("PUT", f"/rest/config/devices/{HUB}", d)
    time.sleep(3)
    res5, out = run()
    fs = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    check("Auto Accept is switched off (it was adding folders with no proper place)",
          st("GET", f"/rest/config/devices/{HUB}")["autoAcceptFolders"] is False and "Auto Accept switched off" in res5["Retro Cloud"]["Detail"])
    gsaves = os.path.join(EMU, "GBA", "Saves")
    check("GBA: moved to a Saves folder beside VBA-M, VBA-M told to save there, Fire Red's save renamed to its game's name",
          os.path.normcase(fs["gba-mgba@morgan"]["path"]) == os.path.normcase(gsaves)
          and sorted(os.listdir(gsaves)) == [".stfolder", "Pokemon - FireRed Version (USA, Europe) (Rev 1).sav"][:len(os.listdir(gsaves))] + [] or
          sorted(x for x in os.listdir(gsaves) if not x.startswith(".st")) == ["Pokemon - FireRed Version (USA, Europe) (Rev 1).sav"])
    check("  its save copied across with its contents, and VBA-M's other settings left as they were",
          open(os.path.join(gsaves, "Pokemon - FireRed Version (USA, Europe) (Rev 1).sav")).read() == "firered"
          and f"BatteryDir={gsaves}" in open(vbam).read() and "RecentFile1=x" in open(vbam).read() and "[Joypad]" in open(vbam).read()
          and "renamed" in res5["GBA (mGBA .srm)"]["Detail"].lower() and "VBA-M now saves there" in res5["GBA (mGBA .srm)"]["Detail"])
    dsaves = os.path.join(EMU, "DS", "Saves")
    check("DS: a Saves folder beside melonDS, melonDS told to save there, the save renamed to its game's name",
          os.path.normcase(fs["ds-melonds@morgan"]["path"]) == os.path.normcase(dsaves)
          and os.path.exists(os.path.join(dsaves, "Pokemon - Black Version (USA, Europe) (NDSi Enhanced).sav"))
          and 'SaveFilePath = "' + dsaves.replace(os.sep, "/") + '"' in open(mtoml).read() and "JoystickID = 0" in open(mtoml).read())
    check("PS2 with no PCSX2 here: a visible folder of its own under Retro Cloud",
          os.path.normcase(fs["ps2-pcsx2@morgan"]["path"]) == os.path.normcase(os.path.join(USER, "Retro Cloud", "PS2 (PCSX2)")))
    check("  nothing was deleted where they were (only renamed), and every one is still shared with Retro Cloud",
          os.path.exists(os.path.join(USER, "gba-mgba morgan", "Pokemon - FireRed Version (USA, Europe) (Rev 1).sav"))
          and all(shared(fs[i]) for i in ("gba-mgba@morgan", "ds-melonds@morgan", "ps2-pcsx2@morgan")))
    res6, out = run()
    check("  and the next run finds them right", all(res6[n]["Result"] == "OK" for n in ("GBA (mGBA .srm)", "DS (melonDS)", "PS2 (PCSX2)")))

    print("Folders already in place, but VBA-M and melonDS back to saving beside the games (they were open, say)")
    open(vbam, "w", newline="").write(open(vbam).read().replace(f"BatteryDir={gsaves}", "BatteryDir="))
    open(mtoml, "w", newline="").write(open(mtoml).read().replace('SaveFilePath = "' + dsaves.replace(os.sep, "/") + '"', 'SaveFilePath = ""'))
    res6b, out = run()
    check("each is told again where its saves are, and says so",
          f"BatteryDir={gsaves}" in open(vbam).read() and 'SaveFilePath = "' + dsaves.replace(os.sep, "/") + '"' in open(mtoml).read()
          and res6b["GBA (mGBA .srm)"]["Result"] == "Fixed" and "VBA-M told" in res6b["GBA (mGBA .srm)"]["Detail"]
          and res6b["DS (melonDS)"]["Result"] == "Fixed" and "melonDS told" in res6b["DS (melonDS)"]["Detail"])
    res6c, out = run()
    check("  and the run after finds nothing to do", all(res6c[n]["Result"] == "OK" for n in ("GBA (mGBA .srm)", "DS (melonDS)")))
    ign =lambda fid: st("GET", f"/rest/db/ignores?folder={fid}").get("ignore") or []   # noqa: E731
    check("each of the person's folders offers only its save files (Dolphin's own files beside them stay on the PC)",
          ign("gba-mgba@morgan")[1:] == ["!(?i)/*.sav", "!(?i)/*.srm", "!(?i)/*.rtc", "*"] and ign("gc-dolphin@morgan")[-1] == "*"
          and "!(?i)/title" in ign("wii-dolphin@morgan") and "Saves only" in res5 and ign("my-photos") == [])

    print("A Wii U folder put on Dolphin's Wii folder (two consoles on one place)")
    os.makedirs(os.path.join(EMU, "WiiU", "Cemu", "mlc01", "usr", "save"))
    open(os.path.join(EMU, "WiiU", "Cemu", "Cemu.exe"), "w").close()
    wii_dir = fs["wii-dolphin@morgan"]["path"]
    st("DELETE", "/rest/config/folders/wiiu-cemu@morgan") if "wiiu-cemu@morgan" in fs else None
    folder("wiiu-cemu@morgan", "Wii U (Cemu)", wii_dir, [ME, HUB])
    time.sleep(2)
    res7, out = run()
    fs7 = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    check("each moves to where its own emulator saves: Wii U to Cemu's save folder, Wii to Dolphin's Wii folder",
          os.path.normcase(fs7["wiiu-cemu@morgan"]["path"]) == os.path.normcase(os.path.join(EMU, "WiiU", "Cemu", "mlc01", "usr", "save"))
          and os.path.normcase(fs7["wii-dolphin@morgan"]["path"]) == os.path.normcase(os.path.join(EMU, "Dolphin", "User", "Wii"))
          and res7["Wii U (Cemu)"]["Result"] == "Fixed" and os.path.exists(os.path.join(wii_dir, "something.bin")))
    st("DELETE", "/rest/config/folders/wiiu-cemu@morgan")
    folder("wiiu-cemu@morgan", "Wii U (Cemu)", fs7["wii-dolphin@morgan"]["path"], [ME, HUB])
    time.sleep(2)
    res8, out = run()
    fs8 = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    check("  Morgan's case: Wii U on Dolphin's Wii folder (where Wii belongs): only Wii U moves",
          os.path.normcase(fs8["wiiu-cemu@morgan"]["path"]) == os.path.normcase(os.path.join(EMU, "WiiU", "Cemu", "mlc01", "usr", "save"))
          and os.path.normcase(fs8["wii-dolphin@morgan"]["path"]) == os.path.normcase(os.path.join(EMU, "Dolphin", "User", "Wii"))
          and res8["Wii (Dolphin)"]["Result"] == "OK")

    # ---------------------------------------------------------------- Game Boy folders (one save folder for all three)
    def offer(*ids):
        return {i: {"offeredBy": {HUB: {"label": lbl, "time": "2026-12-01T10:00:00Z"}}} for i, lbl in ids}

    def clear():
        for f in st("GET", "/rest/config/folders"):
            st("DELETE", f"/rest/config/folders/{f['id']}")
        time.sleep(1)

    def on_one_place():
        paths = [os.path.normcase(os.path.abspath(f["path"])) for f in st("GET", "/rest/config/folders")]
        return len(paths) != len(set(paths))

    print("GB and GBC offered on a PC whose GBA folder is on VBA-M's save folder")
    gb_offers = offer(("gb-vbam@morgan", "GB (VBA-M)"), ("gbc-vbam@morgan", "GBC (VBA-M)"))
    res9, out = run(offered=gb_offers)
    fs9 = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    check("neither goes on VBA-M's one save folder (GBA has it): each is explained, not left 'waiting for a save'",
          "gb-vbam@morgan" not in fs9 and "gbc-vbam@morgan" not in fs9 and not on_one_place()
          and all(res9[n]["Result"] == "Needs you" and "VBA-M keeps Game Boy, Game Boy Color and GBA saves in one folder" in res9[n]["Detail"]
                  and "save once" not in res9[n]["Detail"] for n in ("GB (VBA-M)", "GBC (VBA-M)")))
    check("  the GBA folder and VBA-M's setting are left as they were",
          os.path.normcase(fs9["gba-mgba@morgan"]["path"]) == os.path.normcase(gsaves) and f"BatteryDir={gsaves}" in open(vbam).read())

    print("A new PC with mGBA and RetroArch: GBA, GBC, GB, NES and SNES offered")
    clear()
    PC2 = os.path.join(ROOT, "pc2")
    os.makedirs(os.path.join(PC2, "mGBA"))
    for n in ("mGBA.exe", "portable.ini"):
        open(os.path.join(PC2, "mGBA", n), "w").close()
    mcfg = os.path.join(PC2, "mGBA", "config.ini")
    open(mcfg, "w", newline="").write("[ports.qt]\r\nsavegamePath=\r\nshowLibrary=1\r\n")
    os.makedirs(os.path.join(PC2, "RetroArch", "saves"))
    open(os.path.join(PC2, "RetroArch", "retroarch.exe"), "w").close()
    many = offer(("gba-mgba@sam", "GBA (mGBA .srm)"), ("gbc-vbam@sam", "GBC (VBA-M)"), ("gb-vbam@sam", "GB (VBA-M)"),
                 ("nes-retroarch@sam", "NES (RetroArch)"), ("snes-retroarch@sam", "SNES (RetroArch)"))
    res10, out = run(roots=PC2, offered=many)
    fs10 = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    msaves = os.path.join(PC2, "mGBA", "Saves")
    check("GBA with only mGBA here: on a Saves folder beside mGBA, and mGBA told to save there (its settings backed up first)",
          "gba-mgba@sam" in fs10 and os.path.normcase(fs10["gba-mgba@sam"]["path"]) == os.path.normcase(msaves)
          and f"savegamePath={msaves}" in open(mcfg).read() and "showLibrary=1" in open(mcfg).read()
          and any(n.startswith("config.ini.before-folder-check-") for n in os.listdir(os.path.join(PC2, "mGBA")))
          and res10["GBA (mGBA .srm)"]["Result"] == "Fixed")
    check("  GBC and GB: mGBA's one save folder is GBA's, so each is explained and not added",
          "gbc-vbam@sam" not in fs10 and "gb-vbam@sam" not in fs10
          and all(res10[n]["Result"] == "Needs you" and "mGBA keeps Game Boy, Game Boy Color and GBA saves in one folder" in res10[n]["Detail"]
                  for n in ("GBC (VBA-M)", "GB (VBA-M)")))
    check("  NES goes on RetroArch's saves folder; SNES would be a second folder there, so it isn't added",
          os.path.normcase(fs10["nes-retroarch@sam"]["path"]) == os.path.normcase(os.path.join(PC2, "RetroArch", "saves"))
          and "snes-retroarch@sam" not in fs10 and res10["SNES (RetroArch)"]["Result"] == "Needs you"
          and "two folders can't share one place" in res10["SNES (RetroArch)"]["Detail"] and not on_one_place())
    open(mcfg, "w", newline="").write(open(mcfg).read().replace(f"savegamePath={msaves}", "savegamePath="))
    res11, out = run(roots=PC2, offered=many)
    check("  the next run points mGBA at it again (it had gone back to saving beside the games)",
          f"savegamePath={msaves}" in open(mcfg).read() and res11["GBA (mGBA .srm)"]["Result"] == "Fixed" and "mGBA told" in res11["GBA (mGBA .srm)"]["Detail"]
          and len(st("GET", "/rest/config/folders")) == len(fs10))

    print("GB and GBC with only RetroArch here")
    clear()
    PC3 = os.path.join(ROOT, "pc3")
    os.makedirs(os.path.join(PC3, "RetroArch", "saves"))
    open(os.path.join(PC3, "RetroArch", "retroarch.exe"), "w").close()
    res12, out = run(roots=PC3, offered=offer(("gb-vbam@kim", "GB (VBA-M)"), ("gbc-vbam@kim", "GBC (VBA-M)")))
    fs12 = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    check("GBC goes on RetroArch's saves folder; GB is explained (RetroArch keeps every console's saves in one folder)",
          os.path.normcase(fs12["gbc-vbam@kim"]["path"]) == os.path.normcase(os.path.join(PC3, "RetroArch", "saves"))
          and "gb-vbam@kim" not in fs12 and "RetroArch keeps every console's saves in one folder" in res12["GB (VBA-M)"]["Detail"])

    print("GB with VBA-M saving to a folder of its own choosing")
    clear()
    PC4 = os.path.join(ROOT, "pc4")
    os.makedirs(os.path.join(PC4, "VBA"))
    os.makedirs(os.path.join(PC4, "my saves"))
    open(os.path.join(PC4, "VBA", "visualboyadvance-m.exe"), "w").close()
    v4 = os.path.join(PC4, "VBA", "vbam.ini")
    open(v4, "w", newline="").write(f"[General]\r\nBatteryDir={os.path.join(PC4, 'my saves')}\r\n")
    res13, out = run(roots=PC4, offered=offer(("gb-vbam@lee", "GB (VBA-M)")))
    fs13 = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    check("it goes on VBA-M's save folder (BatteryDir), and VBA-M's setting stays as it was",
          os.path.normcase(fs13["gb-vbam@lee"]["path"]) == os.path.normcase(os.path.join(PC4, "my saves"))
          and res13["GB (VBA-M)"]["Result"] == "Fixed" and f"BatteryDir={os.path.join(PC4, 'my saves')}" in open(v4).read())

    # ---------------------------------------------------------------- the ROMs folder and a save folder on one place
    print("A save folder inside the Retro Cloud ROMs folder")
    clear()
    romsL = os.path.join(ROOT, "romsL")
    folder("roms-abc@lee", "Retro Cloud ROMs", romsL, [ME, HUB])
    inside = folder("snes-retroarch@lee", "SNES (RetroArch)", os.path.join(romsL, "SNES"), [ME, HUB], paused=True)
    os.makedirs(os.path.join(romsL, "RetroArch", "saves"))
    open(os.path.join(romsL, "RetroArch", "retroarch.exe"), "w").close()
    time.sleep(2)
    res14, out = run(roots=romsL, offered=offer(("nes-retroarch@lee", "NES (RetroArch)")))
    fs14 = {f["id"]: f for f in st("GET", "/rest/config/folders")}
    check("it's explained in plain words and left exactly as it was (still paused, same place)",
          res14["SNES (RetroArch)"]["Result"] == "Needs you" and "Retro Cloud ROMs folder" in res14["SNES (RetroArch)"]["Detail"]
          and "send games into the saves" in res14["SNES (RetroArch)"]["Detail"]
          and fs14["snes-retroarch@lee"]["paused"] and fs14["snes-retroarch@lee"]["path"] == inside)
    check("  a new folder whose emulator saves inside the ROMs folder isn't added there",
          "nes-retroarch@lee" not in fs14 and res14["NES (RetroArch)"]["Result"] == "Needs you"
          and "inside your Retro Cloud ROMs folder" in res14["NES (RetroArch)"]["Detail"])
    st("DELETE", "/rest/config/folders/snes-retroarch@lee")
    folder("snes-retroarch@lee", "SNES (RetroArch)", romsL, [ME, HUB])
    time.sleep(2)
    res15, out = run(roots=romsL, offered={})
    check("  the same place as the ROMs folder is explained too",
          res15["SNES (RetroArch)"]["Result"] == "Needs you" and "same place" in res15["SNES (RetroArch)"]["Detail"])
finally:
    # Syncthing runs a second copy of itself under the first: stopping only the first leaves that one running, so
    # it's asked to shut down (both go).
    try:
        st("POST", "/rest/system/shutdown")
    except Exception:
        pass
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    time.sleep(1)
    shutil.rmtree(ROOT, ignore_errors=True)

print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

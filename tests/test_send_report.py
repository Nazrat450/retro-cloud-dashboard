"""The toolbox's Send a report (toolbox/Send a report.bat) against a real, throwaway Syncthing, in a sandbox.

    python tests/test_send_report.py

Its own Syncthing (no network) with a Retro Cloud ROMs folder and a save folder or two, stand-in emulators and a Steam
helper: the report lands in the ROMs folder's Retro Cloud box, says what's set up and what's wrong, and holds no
secret. With no ROMs folder it goes on the Desktop. Skipped where there's no syncthing.exe.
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
BAT = os.path.join(REPO, "toolbox", "Send a report.bat")
EXE = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Syncthing", "syncthing.exe")
ROOT = tempfile.mkdtemp(prefix="rc-report-test-")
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
HUB = generate(os.path.join(ROOT, "hub"))
GUI, LISTEN, KEY = free_port(), free_port(), "secret-api-key-ABCDEF123456"
cfg = open(os.path.join(HOME, "config.xml"), encoding="utf-8").read()
gui_at, gui_end = cfg.index("<gui"), cfg.index("</gui>")
gui = re.sub(r"<address>[^<]*</address>", f"<address>127.0.0.1:{GUI}</address>", cfg[gui_at:gui_end], count=1)
gui = re.sub(r"<apikey>[^<]*</apikey>", f"<apikey>{KEY}</apikey>", gui) if "<apikey>" in gui else gui + f"<apikey>{KEY}</apikey>"
cfg = cfg[:gui_at] + gui.replace('tls="true"', 'tls="false"') + cfg[gui_end:]
for tag, val in {"globalAnnounceEnabled": "false", "localAnnounceEnabled": "false", "relaysEnabled": "false", "natEnabled": "false",
                 "urAccepted": "-1", "autoUpgradeIntervalH": "0", "crashReportingEnabled": "false", "startBrowser": "false"}.items():
    cfg = re.sub(f"<{tag}>[^<]*</{tag}>", f"<{tag}>{val}</{tag}>", cfg)
cfg = re.sub(r"<listenAddress>[^<]*</listenAddress>", f"<listenAddress>tcp://127.0.0.1:{LISTEN}</listenAddress>", cfg)
open(os.path.join(HOME, "config.xml"), "w", encoding="utf-8").write(cfg)
proc = subprocess.Popen([EXE, "serve", f"--home={HOME}", "--no-browser", "--no-restart"], env=dict(os.environ, STNOUPGRADE="1", STNODEFAULTFOLDER="1"),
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
    EMU, USER = os.path.join(ROOT, "pc"), os.path.join(ROOT, "user")
    for d in ("Documents", "Roaming", "Local", "Desktop"):
        os.makedirs(os.path.join(USER, d))
    os.makedirs(os.path.join(EMU, "Azahar"))
    open(os.path.join(EMU, "Azahar", "azahar.exe"), "w").close()
    os.makedirs(os.path.join(EMU, "Dolphin"))
    open(os.path.join(EMU, "Dolphin", "Dolphin.exe"), "w").close()
    open(os.path.join(EMU, "Dolphin", "GCPadNew.ini.before-xbox-20261130-120000"), "w").close()
    helper = os.path.join(USER, "Local", "RetroCloudSteam")
    os.makedirs(helper)
    json.dump({"device": "INBOX-TEST", "steam": "C:\\Steam", "roms": "D:\\Roms", "emulators": {"gba": {"exe": "C:\\mGBA\\mGBA.exe", "launch": '-f "{rom}"'}, "nes": None}},
              open(os.path.join(helper, "config.json"), "w"))
    open(os.path.join(helper, "helper.log"), "w").write("2026-11-30 10:00:00 started (version 2)\n2026-11-30 10:01:00 request failed: password=hunter2 nope\n")

    def folder(fid, label, path, devices, **more):
        os.makedirs(path, exist_ok=True)
        f = st("GET", "/rest/config/defaults/folder")
        f.update(id=fid, label=label, path=path, devices=[{"deviceID": d} for d in devices], **more)
        st("PUT", f"/rest/config/folders/{fid}", f)

    dev = st("GET", "/rest/config/defaults/device")
    dev.update(deviceID=HUB, name="Retro Cloud", addresses=["tcp://127.0.0.1:1"], ignoredFolders=[{"id": "3ds-citra@morgan", "label": "3DS (Citra-Azahar)"}])
    st("PUT", f"/rest/config/devices/{HUB}", dev)
    roms = os.path.join(ROOT, "Retro Cloud ROMs")
    folder("roms-test123@morgan", "Retro Cloud ROMs", roms, [ME, HUB])
    folder("gba-mgba@morgan", "GBA (mGBA .srm)", os.path.join(ROOT, "saves", "gba"), [ME, HUB], paused=True)
    open(os.path.join(ROOT, "saves", "gba", "Pokemon Emerald.sav"), "wb").write(b"\x00" * 64)
    time.sleep(2)

    def run():
        out = os.path.join(ROOT, f"out-{time.time()}.json")
        env = dict(os.environ, RC_REP_TEST="1", RC_REP_ST_HOME=HOME, RC_REP_HUB=HUB, RC_REP_ROOTS=EMU, RC_REP_DOCS=os.path.join(USER, "Documents"),
                   RC_REP_OUT=out, APPDATA=os.path.join(USER, "Roaming"), LOCALAPPDATA=os.path.join(USER, "Local"), USERPROFILE=USER)
        p = subprocess.run(["cmd", "/c", BAT], env=env, capture_output=True, text=True, timeout=300)
        return json.load(open(out, encoding="utf-8-sig")) if os.path.exists(out) else {"error": p.stdout + p.stderr}

    print("A PC with a Retro Cloud ROMs folder")
    r = run()
    if r.get("error"):
        print("   ", r["error"][-600:])
    rep = os.path.join(roms, ".retrocloud-steam", "report.txt")
    text = open(rep, encoding="utf-8").read() if os.path.exists(rep) else ""
    check("the report goes into the ROMs folder's Retro Cloud box (what Syncthing carries to the hub)", r.get("sent") is True and os.path.normcase(r["file"]) == os.path.normcase(rep))
    check("  it names the PC and Syncthing's state: running, its id, the hub added but not connected, the folder it ignored",
          f"this PC's id {ME}" in text and "Retro Cloud (the hub): NOT connected" in text and "ignored folders: 3ds-citra@morgan" in text)
    check("  each folder with its place and what's wrong (the GBA folder paused)",
          re.search(r"GBA \(mGBA \.srm\) \(gba-mgba@morgan\): .*saves.gba \|.*PAUSED", text) is not None and "Retro Cloud ROMs (roms-test123@morgan)" in text)
    check("  the emulators found, a Toolbox script's earlier backup, and the Steam helper's settings and log",
          "Azahar" in text and "Dolphin" in text and "GCPadNew.ini.before-xbox-20261130-120000" in text
          and "gba: C:\\mGBA\\mGBA.exe" in text and "Helper running now: NO" in text and "started (version 2)" in text)
    check("  and nothing secret, and no save file: no API key, a password in a log hidden, the save only as a count",
          KEY not in text and "hunter2" not in text and "password=(hidden)" in text and "Pokemon Emerald" not in text)

    print("A PC with no Retro Cloud ROMs folder")
    st("DELETE", "/rest/config/folders/roms-test123@morgan")
    time.sleep(1)
    r = run()
    desk = os.path.join(USER, "Desktop", "Retro Cloud report.txt")
    check("it's saved on the Desktop to send by hand", r.get("sent") is False and os.path.normcase(r["file"]) == os.path.normcase(desk) and os.path.exists(desk))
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

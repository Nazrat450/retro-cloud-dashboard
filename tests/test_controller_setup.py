"""The toolbox's Xbox controller setup (toolbox/Xbox controller setup.bat) against stand-in emulator installs, in a sandbox.

    python tests/test_controller_setup.py

Each emulator gets a fresh install's settings (no controller), and the files the script writes are read back: the
Xbox bindings in each emulator's own format, keyboard keys kept where it allows both, a backup of every file changed.
Then copies of real, already set-up settings: left exactly as they were, unless asked to replace them.
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAT = os.path.join(REPO, "toolbox", "Xbox controller setup.bat")
ROOT = tempfile.mkdtemp(prefix="rc-pad-test-")
fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        fails += 1


def put(rel, text="", base=None):
    p = os.path.join(base or EMU, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return p


def read(p):
    with open(p, encoding="utf-8-sig", newline="") as f:
        return f.read()


def run(mode="leave"):
    report = os.path.join(ROOT, f"report-{mode}-{len(os.listdir(ROOT))}.json")
    env = dict(os.environ, RC_PAD_TEST="1", RC_PAD_MODE=mode, RC_PAD_ROOTS=EMU, RC_PAD_DOCS=os.path.join(HOME, "Documents"),
               APPDATA=os.path.join(HOME, "Roaming"), LOCALAPPDATA=os.path.join(HOME, "Local"), USERPROFILE=HOME, RC_PAD_REPORT=report)
    p = subprocess.run(["cmd", "/c", BAT], env=env, capture_output=True, text=True, timeout=300)
    text = open(report, encoding="utf-8-sig").read().strip() if os.path.exists(report) else ""
    out = json.loads(text) if text else []   # nothing found writes an empty report (a PC with none of the real files)
    out = out if isinstance(out, list) else [out]
    return {(r["Emulator"], os.path.normcase(r["Where"] or "")): r for r in out}, p.stdout + p.stderr


def result(res, emu, where=None):
    for (e, w), r in res.items():
        if e == emu and (where is None or w == os.path.normcase(where)):
            return r["Result"]
    return None


def lines(p, section):
    out, inside = [], False
    for ln in read(p).replace("\r\n", "\n").split("\n"):
        if ln.strip().startswith("["):
            inside = ln.strip() == f"[{section}]"
            continue
        if inside and "=" in ln:
            k, v = ln.split("=", 1)
            out.append((k.strip(), v.strip()))
    return out


# ---------------------------------------------------------------- a PC with every emulator freshly installed
HOME = os.path.join(ROOT, "home")
EMU = os.path.join(ROOT, "pc")
for d in ("Documents", "Roaming", "Local"):
    os.makedirs(os.path.join(HOME, d))

put("Emulators/DuckStation/duckstation-qt-x64-ReleaseLTCG.exe")
duck = put("Emulators/DuckStation/settings.ini", "[Main]\nSettingsVersion = 3\n\n[Pad1]\nType = AnalogController\nUp = Keyboard/Up\nCross = Keyboard/K\n\n[Pad2]\nType = None\n")
put("Emulators/PCSX2/pcsx2-qt.exe")
put("Emulators/PCSX2/portable.ini")
pcsx2 = put("Emulators/PCSX2/inis/PCSX2.ini", "[UI]\nStartFullscreen = false\r\n".replace("\n", "\r\n") + "[Pad1]\r\nType = DualShock2\r\nCross = Keyboard/K\r\n")
put("Emulators/Dolphin/Dolphin.exe")
put("Emulators/Dolphin/portable.txt")
gc = put("Emulators/Dolphin/User/Config/GCPadNew.ini", "[GCPad1]\r\nDevice = DInput/0/Keyboard Mouse\r\nButtons/A = X\r\n")
core = put("Emulators/Dolphin/User/Config/Dolphin.ini", "[Core]\r\nSIDevice0 = 0\r\nSIDevice1 = 0\r\n")
put("Emulators/Cemu/Cemu.exe")
os.makedirs(os.path.join(EMU, "Emulators", "Cemu", "portable"))
put("Emulators/melonDS/melonDS.exe")
melon = put("Emulators/melonDS/melonDS.toml", "[Instance0]\r\nJoystickID = 0\r\n\r\n[Instance0.Joystick]\r\nA = -1\r\nB = -1\r\n\r\n[Instance0.Keyboard]\r\nA = 75\r\n")
put("Emulators/mGBA/mGBA.exe")
put("Emulators/mGBA/portable.ini")
mgba = put("Emulators/mGBA/config.ini", "[ports.qt]\nvolume=100\n\n[gba.input-profile.Xbox Series X Controller]\nkeyA=-1\n\n[gba.input-profile.030056d05e040000130b000009057200]\ngyroSensitivity=2.2e+09\n")
put("Emulators/VBA/visualboyadvance-m.exe")
vbam = put("Emulators/VBA/vbam.ini", "[Joypad]\r\nSDLGameControllerMode=1\r\nDefault=1\r\n[Joypad/1]\r\nUp=W\r\nA=L\r\nB=K\r\n")
put("Emulators/RetroArch/retroarch.exe")
ra = put("Emulators/RetroArch/retroarch.cfg", 'video_fullscreen = "true"\ninput_autodetect_enable = "false"\ninput_joypad_driver = "xinput"\n')
put("Emulators/PPSSPP/PPSSPPWindows64.exe")
ppsspp = put("Emulators/PPSSPP/memstick/PSP/SYSTEM/controls.ini", "\ufeff[ControlMapping]\r\nUp = 1-19\r\nCross = 1-52\r\nStart = 1-62\r\n")
put("Emulators/Project64/Project64.exe")
put("Emulators/Project64/Plugin/Input/PJ64_NRage.dll")
pj = put("Emulators/Project64/Config/Project64.cfg", "[Plugin]\r\nController Dll=Input\\Project64-Input.dll\r\nGraphics Dll=GFX\\Project64-Video.dll\r\n")
put("Emulators/Azahar/azahar.exe")
aza = put("Emulators/Azahar/user/config/qt-config.ini", '[Controls]\nprofile=0\nprofiles\\1\\name=default\nprofiles\\1\\button_a="code:65,engine:keyboard"\nprofiles\\1\\button_a\\default=true\nprofiles\\size=1\n')
put("Emulators/Ryujinx/Ryujinx.exe")
put("Emulators/Xenia/xenia_canary.exe")
put("Emulators/Xenia/portable.txt")
xen = put("Emulators/Xenia/xenia-canary.config.toml", '[HID]\nhid = "nop"                                # Input system\n')
put("Junk/node_modules/retroarch.exe")   # not an emulator install: never looked in

print("A PC where nothing has a controller yet")
res, out = run()
check("every emulator found is reported (and one inside node_modules isn't)",
      {e for e, _ in res} == {"DuckStation", "PCSX2", "Dolphin (GameCube)", "Dolphin (Wii)", "Cemu", "melonDS", "mGBA", "VBA-M",
                              "RetroArch", "PPSSPP", "Project64", "Azahar", "Ryujinx", "Xenia"} and "Problem" not in out and "went wrong" not in out)

d = lines(duck, "Pad1")
check("DuckStation: player 1 gets the Xbox controller (SDL), its keyboard keys kept, other players untouched",
      result(res, "DuckStation") == "Set up" and ("Cross", "Keyboard/K") in d and ("Cross", "SDL-0/A") in d and ("Up", "Keyboard/Up") in d
      and ("LLeft", "SDL-0/-LeftX") in d and ("L2", "SDL-0/+LeftTrigger") in d and ("Type", "AnalogController") in d
      and ("SDL", "true") in lines(duck, "InputSources") and ("Type", "None") in lines(duck, "Pad2") and "\r\n" not in read(duck))
p2 = lines(pcsx2, "Pad1")
check("PCSX2: the same, as a DualShock 2, in its portable inis folder (Windows line endings kept)",
      result(res, "PCSX2") == "Set up" and ("Type", "DualShock2") in p2 and ("Cross", "SDL-0/A") in p2 and ("Cross", "Keyboard/K") in p2
      and ("RRight", "SDL-0/+RightX") in p2 and "\r\n" in read(pcsx2) and "\n" not in read(pcsx2).replace("\r\n", ""))
g = dict(lines(gc, "GCPad1"))
check("Dolphin: GameCube controller 1 on the Xbox controller (XInput), analog triggers too; an empty port 1 gets a controller",
      result(res, "Dolphin (GameCube)") == "Set up" and g["Device"] == "XInput/0/Gamepad" and g["Buttons/A"] == "`Button A`"
      and g["Main Stick/Left"] == "`Left X-`" and g["Triggers/R-Analog"] == "`Trigger R`" and g["D-Pad/Up"] == "`Pad N`"
      and ("SIDevice0", "6") in lines(core, "Core") and ("SIDevice1", "0") in lines(core, "Core"))
w = dict(lines(os.path.join(EMU, "Emulators", "Dolphin", "User", "Config", "WiimoteNew.ini"), "Wiimote1"))
check("  and Wii Remote 1 (emulated) with a Nunchuk, the pointer on the right stick",
      result(res, "Dolphin (Wii)") == "Set up" and w["Source"] == "1" and w["Extension"] == "Nunchuk" and w["IR/Left"] == "`Right X-`"
      and w["Nunchuk/Stick/Up"] == "`Left Y+`" and w["Buttons/B"] == "`Trigger R`")
cx = os.path.join(EMU, "Emulators", "Cemu", "portable", "controllerProfiles", "controller0.xml")
x = ET.parse(cx).getroot()
pairs = {int(e.find("mapping").text): int(e.find("button").text) for e in x.iter("entry")}
check("Cemu: controller 1 is a Wii U GamePad on XInput pad 0, every button mapped (Cemu's own Xbox layout)",
      result(res, "Cemu") == "Set up" and x.find("type").text == "Wii U GamePad" and x.find("controller/api").text == "XInput"
      and x.find("controller/uuid").text == "0" and len(pairs) == 24 and pairs[1] == 13 and pairs[7] == 42 and pairs[24] == 40)
m = dict(lines(melon, "Instance0.Joystick"))
check("melonDS: the DS buttons (LB/RB = L/R; the d-pad joined with the left stick), keyboard table untouched",
      result(res, "melonDS") == "Set up" and m["A"] == "0" and m["L"] == "4" and m["Up"] == "17891585" and m["Right"] == "65794"
      and ("A", "75") in lines(melon, "Instance0.Keyboard"))
g1, gp = dict(lines(mgba, "gba.input.SDLB")), dict(lines(mgba, "gba.input-profile.Xbox Series X Controller"))
check("mGBA: GBA buttons, hat and stick in the general pad section and the pad's own profile; its gyro profile untouched",
      result(res, "mGBA") == "Set up" and g1["keyA"] == "0" and g1["keyL"] == "4" and g1["hat0Up"] == "6" and g1["axisLeftAxis"] == "-0"
      and gp["keyA"] == "0" and lines(mgba, "gba.input-profile.030056d05e040000130b000009057200") == [("gyroSensitivity", "2.2e+09")])
v = dict(lines(vbam, "Joypad/1"))
check("VBA-M: the Xbox controller added after each keyboard key (A on Xbox B, as VBA-M's own default)",
      result(res, "VBA-M") == "Set up" and v["A"] == "L,Joy1-Button1" and v["Up"] == "W,Joy1-Button11,Joy1-Axis1-,Joy1-Hat0N"
      and v["Start"] == "Joy1-Button6")
check("RetroArch: controller auto-setup that was switched off is switched back on (nothing else touched)",
      result(res, "RetroArch") == "Set up" and read(ra) == 'video_fullscreen = "true"\ninput_autodetect_enable = "true"\ninput_joypad_driver = "xinput"\n')
pp = dict(lines(ppsspp, "ControlMapping"))
check("PPSSPP: a mapping saved with no controller gets the Xbox buttons added to each line",
      result(res, "PPSSPP") == "Set up" and pp["Cross"] == "1-52,20-96" and pp["Up"] == "1-19,20-19" and pp["An.Left"] == "20-4001")
nr = os.path.join(EMU, "Emulators", "Project64", "Config", "NRage.ini")
check("Project64: its N-Rage plugin in Xbox mode for controller 1 (other plugins untouched)",
      result(res, "Project64") == "Set up" and ("Controller Dll", "Input\\PJ64_NRage.dll") in lines(pj, "Plugin")
      and ("Graphics Dll", "GFX\\Project64-Video.dll") in lines(pj, "Plugin") and dict(lines(nr, "Controller 1")) == {"Plugged": "1", "xInput": "1"})
a = dict(lines(aza, "Controls"))
check("Azahar: the profile in use gets every 3DS button on the controller, each marked as not the default",
      result(res, "Azahar") == "Set up" and a["profiles\\1\\button_a"] == '"api:controller,button:1,engine:sdl,maptype:all"'
      and a["profiles\\1\\button_a\\default"] == "false" and a["profiles\\1\\c_stick"].startswith('"api:controller,axis_x:2')
      and a["profiles\\1\\button_zr\\default"] == "false" and a["profiles\\size"] == "1")
check("Ryujinx is only told how (each controller has its own id there); Xenia set to keyboard only goes back to controllers",
      result(res, "Ryujinx") == "Do it in Ryujinx" and result(res, "Xenia") == "Set up"
      and dict(lines(xen, "HID"))["hid"].startswith('"any"'))
backups = glob.glob(os.path.join(EMU, "**", "*.before-xbox-*"), recursive=True)
backed = sorted(os.path.relpath(b, EMU).split(".before-xbox-")[0].replace(os.sep, "/") for b in backups)
check("every file that was there before was backed up beside it, and only those (the new ones had nothing to keep)",
      backed == sorted(["Emulators/Azahar/user/config/qt-config.ini", "Emulators/Dolphin/User/Config/Dolphin.ini",
                        "Emulators/Dolphin/User/Config/GCPadNew.ini", "Emulators/DuckStation/settings.ini", "Emulators/PCSX2/inis/PCSX2.ini",
                        "Emulators/PPSSPP/memstick/PSP/SYSTEM/controls.ini", "Emulators/Project64/Config/Project64.cfg",
                        "Emulators/RetroArch/retroarch.cfg", "Emulators/VBA/vbam.ini", "Emulators/Xenia/xenia-canary.config.toml",
                        "Emulators/mGBA/config.ini", "Emulators/melonDS/melonDS.toml"]))
check("  each backup is the file as it was", read(duck + ".before-xbox-" + backups[0].split(".before-xbox-")[1]).startswith("[Main]\nSettingsVersion = 3"))

print("Run again: everything is set up now")
res2, out = run()
check("nothing is changed a second time: each is already set up (or works already)",
      all(r["Result"] in ("Already set up", "Works already", "Do it in Ryujinx") for r in res2.values())
      and len(glob.glob(os.path.join(EMU, "**", "*.before-xbox-*"), recursive=True)) == 12)

# ---------------------------------------------------------------- real settings that already have a controller
print("Real settings someone already set up")
REAL = {
    "DuckStation": os.path.join(os.path.expanduser("~"), "Documents", "DuckStation", "settings.ini"),
    "PCSX2": r"D:\Emulators\PS2\PCSX2\inis\PCSX2.ini",
    "melonDS": r"D:\Emulators\DS\melonDS.toml",
    "mGBA": r"D:\Emulators\Gameboy\mGBA-0.10.5-win32\config.ini",
    "VBA-M": os.path.join(os.environ.get("LOCALAPPDATA", ""), "visualboyadvance-m", "vbam.ini"),
    "GCPad": os.path.join(os.environ.get("APPDATA", ""), "Dolphin Emulator", "Config", "GCPadNew.ini"),
    "Cemu": r"D:\Emulators\WiiU\Cemu\portable\controllerProfiles\controller0.xml",
}
have = {k: v for k, v in REAL.items() if os.path.isfile(v)}
if len(have) < len(REAL):
    print(f"  (only {len(have)} of {len(REAL)} real files on this PC: those are checked)")
EMU = os.path.join(ROOT, "pc2")
HOME = os.path.join(ROOT, "home2")
for d in ("Documents", "Roaming", "Local"):
    os.makedirs(os.path.join(HOME, d))
copies = {}
if "DuckStation" in have:
    put("DuckStation/duckstation-qt-x64-ReleaseLTCG.exe"); put("DuckStation/portable.txt")
    copies["DuckStation"] = put("DuckStation/settings.ini", read(have["DuckStation"]))
if "PCSX2" in have:
    put("PCSX2/pcsx2-qt.exe"); put("PCSX2/portable.ini")
    copies["PCSX2"] = put("PCSX2/inis/PCSX2.ini", read(have["PCSX2"]))
if "melonDS" in have:
    put("melonDS/melonDS.exe"); copies["melonDS"] = put("melonDS/melonDS.toml", read(have["melonDS"]))
if "mGBA" in have:
    put("mGBA/mGBA.exe"); put("mGBA/portable.ini"); copies["mGBA"] = put("mGBA/config.ini", read(have["mGBA"]))
if "VBA-M" in have:
    put("VBA/visualboyadvance-m.exe"); copies["VBA-M"] = put("VBA/vbam.ini", read(have["VBA-M"]))
if "GCPad" in have:
    put("Dolphin/Dolphin.exe"); put("Dolphin/portable.txt")
    copies["Dolphin (GameCube)"] = put("Dolphin/User/Config/GCPadNew.ini", read(have["GCPad"]))
if "Cemu" in have:
    put("Cemu/Cemu.exe"); os.makedirs(os.path.join(EMU, "Cemu", "portable", "controllerProfiles"), exist_ok=True)
    copies["Cemu"] = put("Cemu/portable/controllerProfiles/controller0.xml", read(have["Cemu"]))
before = {k: read(p) for k, p in copies.items()}
res, out = run()
check(f"left exactly as they were ({', '.join(sorted(copies)) or 'none on this PC'})",
      all(read(p) == before[k] for k, p in copies.items())
      and all(result(res, k) in ("Already set up", "Works already") for k in copies))
res, out = run("replace")
dk = lines(copies["DuckStation"], "Pad1") if "DuckStation" in copies else []
check("asked to replace them, they get the Xbox layout (an old XInput binding swapped for SDL; keyboard kept)",
      all(result(res, k) in ("Set up", "Works already") for k in copies)
      and (not dk or (("Cross", "SDL-0/A") in dk and not any(v.startswith("XInput-") for _, v in dk)))
      and (not copies or len(glob.glob(os.path.join(EMU, "**", "*.before-xbox-*"), recursive=True)) >= 1))   # (none here: nothing to back up)

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

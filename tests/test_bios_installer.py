"""The toolbox's BIOS installer (toolbox/BIOS installer.bat) against stand-in emulator installs, in a sandbox.

    python tests/test_bios_installer.py

Zips laid out as the Toolbox gives them (same file names, stand-in contents) and fresh emulator settings: each file must
land where that emulator looks, the emulator's settings point at it where they need to, and nothing already there is
replaced. The Switch firmware's layout is also checked against this PC's own Ryujinx and the hub's firmware zip, when
both are here.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAT = os.path.join(REPO, "toolbox", "BIOS installer.bat")
ROOT = tempfile.mkdtemp(prefix="rc-bios-test-")
fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        fails += 1


def put(rel, text=""):
    p = os.path.join(EMU, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return p


def read(p):
    with open(p, encoding="utf-8-sig", newline="") as f:
        return f.read()


def make_zip(name, files):
    p = os.path.join(SRC, name)
    with zipfile.ZipFile(p, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    return p


def run():
    report = os.path.join(ROOT, f"report-{len(os.listdir(ROOT))}.json")
    env = dict(os.environ, RC_BIOS_TEST="1", RC_BIOS_SOURCES=SRC, RC_BIOS_ROOTS=EMU, RC_BIOS_DOCS=os.path.join(HOME, "Documents"),
               APPDATA=os.path.join(HOME, "Roaming"), LOCALAPPDATA=os.path.join(HOME, "Local"), USERPROFILE=HOME, RC_BIOS_REPORT=report)
    p = subprocess.run(["cmd", "/c", BAT], env=env, capture_output=True, text=True, timeout=300)
    out = json.load(open(report, encoding="utf-8-sig")) if os.path.exists(report) else [{"What": "run", "Result": "no report", "Detail": p.stdout + p.stderr}]
    return out if isinstance(out, list) else [out]


def results(out, what):
    return [r for r in out if r["What"] == what]


HOME, EMU, SRC = os.path.join(ROOT, "home"), os.path.join(ROOT, "pc"), os.path.join(ROOT, "Downloads")
for d in ("Documents", "Roaming", "Local"):
    os.makedirs(os.path.join(HOME, d))
os.makedirs(SRC)
make_zip("PlayStation BIOS.zip", {"ps-30a.bin": b"usa", "scph5501.bin": b"usa", "ps-30e.bin": b"eur", "scph5502.bin": b"eur", "ps-30j.bin": b"jp", "scph5500.bin": b"jp"})
make_zip("PlayStation 2 BIOS (1).zip", {"SCPH-70004_BIOS_V12_PAL_200.BIN": b"ps2", "SCPH-70004_BIOS_V12_PAL_200.EROM": b"erom", "SCPH-70004_BIOS_V12_PAL_200.NVM": b"nvm"})
make_zip("Nintendo DS and DSi BIOS and firmware.zip", {"bios7.bin": b"7", "bios9.bin": b"9", "firmware.bin": b"fw", "dsi_bios7.bin": b"d7",
                                                       "dsi_bios9.bin": b"d9", "dsi_firmware.bin": b"dfw", "dsi_nand.bin": b"nand"})
make_zip("Switch keys (prod.keys and title.keys).zip", {"prod.keys": b"prod", "title.keys": b"title"})
make_zip("Switch firmware 21.0.0.zip", {"aaaa.cnmt.nca": b"meta", "bbbb.nca": b"program", "cccc.nca": b"data"})

put("DuckStation/duckstation-qt-x64-ReleaseLTCG.exe")
duck = put("DuckStation/settings.ini", "[Main]\nSettingsVersion = 3\n\n[BIOS]\nSearchDirectory = bios\nPatchFastBoot = false\n")
put("DuckStation/bios/ps-30a.bin", "someone's own")          # already there, different: left as it is
put("PCSX2/pcsx2-qt.exe")
put("PCSX2/portable.ini")
pcsx2 = put("PCSX2/inis/PCSX2.ini", "[Folders]\r\nBios = bios\r\n\r\n[Filenames]\r\nBIOS = \r\n")
put("melonDS/melonDS.exe")
melon = put("melonDS/melonDS.toml", '[Instance0]\r\nJoystickID = 0\r\n\r\n[Emu]\r\nExternalBIOSEnable = false\r\nConsoleType = 0\r\n\r\n[DSi.SD]\r\nEnable = false\r\n')
put("RetroArch/retroarch.exe")
put("RetroArch/retroarch.cfg", 'system_directory = "default"\nvideo_fullscreen = "true"\n')
put("Ryujinx/Ryujinx.exe")
os.makedirs(os.path.join(EMU, "Ryujinx", "portable"))
put("Ryujinx2/Ryujinx.exe")
os.makedirs(os.path.join(EMU, "Ryujinx2", "portable", "bis", "system", "Contents", "registered", "older.nca"))
put("Ryujinx2/portable/system/prod.keys", "their own newer keys")

print("A PC with the zips downloaded and its emulators freshly installed")
out = run()
check("nothing went wrong", not [r for r in out if r["Result"] in ("Problem", "Stopped", "no report")] or print(out))
bios = os.path.join(EMU, "DuckStation", "bios")
check("DuckStation: every PlayStation BIOS in the folder it's set to use; one already there with other contents left as it was",
      sorted(os.listdir(bios)) == ["ps-30a.bin", "ps-30e.bin", "ps-30j.bin", "scph5500.bin", "scph5501.bin", "scph5502.bin"]
      and read(os.path.join(bios, "ps-30a.bin")) == "someone's own" and "ps-30a.bin" in results(out, "PlayStation BIOS -> DuckStation")[0]["Detail"]
      and read(duck) == "[Main]\nSettingsVersion = 3\n\n[BIOS]\nSearchDirectory = bios\nPatchFastBoot = false\n")
pb = os.path.join(EMU, "PCSX2", "bios")
check("PCSX2: its BIOS files in its BIOS folder, and picked as its BIOS (none was chosen)",
      sorted(os.listdir(pb)) == ["SCPH-70004_BIOS_V12_PAL_200.BIN", "SCPH-70004_BIOS_V12_PAL_200.EROM", "SCPH-70004_BIOS_V12_PAL_200.NVM"]
      and "BIOS = SCPH-70004_BIOS_V12_PAL_200.BIN\r\n" in read(pcsx2) and os.path.exists(pcsx2 + ".before-bios-" + [f for f in os.listdir(os.path.dirname(pcsx2)) if ".before-bios-" in f][0].split(".before-bios-")[1]))
mb = os.path.join(EMU, "melonDS", "bios").replace("\\", "/")
mt = read(melon)
check("melonDS: the DS and DSi files in a bios folder beside its settings, its paths set, and external BIOS switched on",
      len(os.listdir(mb)) == 7 and f'[DS]\r\nBIOS9Path = "{mb}/bios9.bin"\r\nBIOS7Path = "{mb}/bios7.bin"\r\nFirmwarePath = "{mb}/firmware.bin"' in mt
      and f'NANDPath = "{mb}/dsi_nand.bin"' in mt and "[Emu]\r\nExternalBIOSEnable = true\r\n" in mt and "[DSi.SD]\r\nEnable = false" in mt
      and mt.count("[DSi]") == 1)
rs = os.path.join(EMU, "RetroArch", "system")
check("RetroArch: the three PlayStation BIOS its cores look for, and the DS files, in its system folder",
      sorted(os.listdir(rs)) == sorted(["scph5500.bin", "scph5501.bin", "scph5502.bin", "bios7.bin", "bios9.bin", "firmware.bin",
                                        "dsi_bios7.bin", "dsi_bios9.bin", "dsi_firmware.bin", "dsi_nand.bin"]))
reg = os.path.join(EMU, "Ryujinx", "portable", "bis", "system", "Contents", "registered")
check("Ryujinx: keys in its system folder; firmware installed as Ryujinx does it (a folder per part, its file named 00, .cnmt dropped)",
      sorted(os.listdir(os.path.join(EMU, "Ryujinx", "portable", "system"))) == ["prod.keys", "title.keys"]
      and sorted(os.listdir(reg)) == ["aaaa.nca", "bbbb.nca", "cccc.nca"] and open(os.path.join(reg, "aaaa.nca", "00"), "rb").read() == b"meta"
      and not os.path.exists(reg + ".rc-part"))
r2 = os.path.join(EMU, "Ryujinx2", "portable")
check("  a Ryujinx with its own keys and firmware keeps them (they may be newer)",
      read(os.path.join(r2, "system", "prod.keys")) == "their own newer keys" and not os.path.exists(os.path.join(r2, "system", "title.keys"))
      and os.listdir(os.path.join(r2, "bis", "system", "Contents", "registered")) == ["older.nca"])

print("Run again")
out2 = run()
check("everything is already there: nothing added, nothing changed",
      all(r["Result"] in ("Already there", "Installed") for r in out2) and not [r for r in out2 if r["Result"] == "Installed" and "added" in r["Detail"]]
      and len([f for f in os.listdir(os.path.dirname(pcsx2)) if ".before-bios-" in f]) == 1)

print("No zips downloaded")
shutil.rmtree(SRC)
os.makedirs(SRC)
out3 = run()
check("it says which to download, and changes nothing", out3[0]["Result"] == "Stopped" and "download" in out3[0]["Detail"].lower())

# ---------------------------------------------------------------- the firmware layout, against a real Ryujinx
real_reg = os.path.join(os.environ.get("APPDATA", ""), "Ryujinx", "bis", "system", "Contents", "registered")
real_zip = r"\\NAS\Share\Toolbox\Switch\Switch firmware 21.0.0.zip"
if os.path.isdir(real_reg) and os.path.isfile(real_zip):
    with zipfile.ZipFile(real_zip) as z:
        want = {n.replace(".cnmt.nca", ".nca"): z.getinfo(n).file_size for n in z.namelist() if n.endswith(".nca")}
    have = {d: os.path.getsize(os.path.join(real_reg, d, "00")) for d in os.listdir(real_reg) if os.path.isfile(os.path.join(real_reg, d, "00"))}
    check(f"the layout matches what Ryujinx itself installed on this PC from the same firmware ({len(want)} parts, names and sizes)", want == have)
else:
    print("  (no Ryujinx firmware or NAS firmware zip here: the real-layout check is skipped)")

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

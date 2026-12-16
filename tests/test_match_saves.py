"""The toolbox's Match saves to games script (toolbox/Match saves to games.bat), in a sandbox.

    python tests/test_match_saves.py

Stand-in emulator installs and settings, games and saves for each kind of console, and a Syncthing settings file
naming the Retro Cloud folders. Saying no must change nothing; saying yes must put each right; a second run must find
nothing to do. The cases are the real ones: Morgan's GBA and DS (emulator saving beside the games, a save named a
little differently, a fresh empty save beside the game), a RetroArch save named differently, an N64 save made with
another copy of the game, and PS1 / GameCube / PS2 memory card settings that don't match the Retro Cloud cards.
"""
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAT = os.path.join(REPO, "toolbox", "Match saves to games.bat")
ROOT = tempfile.mkdtemp(prefix="rc-match-test-")
EMU, HOME, ST = (os.path.join(ROOT, n) for n in ("emu", "home", "syncthing"))
ROMS = os.path.join(HOME, "Retro Cloud ROMs")
fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        fails += 1


def put(path, data=b""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(data, bytes) else "w", **({} if isinstance(data, bytes) else {"encoding": "utf-8", "newline": ""})) as f:
        f.write(data)
    return path


def read(p):
    with open(p, encoding="utf-8-sig", newline="") as f:
        return f.read()


def n64_rom(name):
    z = bytearray(0x1000)
    z[0:4] = bytes.fromhex("80371240")
    z[0x20:0x34] = name.encode().ljust(20, b" ")
    for i in range(0x40, len(z)):
        z[i] = i * 7 & 0xFF
    return bytes(z)


def pj64_md5(z):   # Project64's: the ROM as it holds it, 32-bit words swapped
    return hashlib.md5(b"".join(z[i:i + 4][::-1] for i in range(0, len(z), 4))).hexdigest().upper()


def run(yes):
    report = os.path.join(ROOT, f"report-{len(glob.glob(os.path.join(ROOT, 'report-*')))}.json")
    env = dict(os.environ, RC_MSG_TEST="1", RC_MSG_ROOTS=f"{EMU};{ROMS}", RC_MSG_ST_HOME=ST, RC_MSG_DOCS=os.path.join(HOME, "Documents"),
               RC_MSG_YES="1" if yes else "0", RC_MSG_REPORT=report, APPDATA=os.path.join(HOME, "Roaming"),
               LOCALAPPDATA=os.path.join(HOME, "Local"), USERPROFILE=HOME)
    p = subprocess.run(["cmd", "/c", BAT], env=env, capture_output=True, text=True, timeout=300)
    out = json.load(open(report, encoding="utf-8-sig")) if os.path.exists(report) else [{"What": "run", "Result": "no report", "Detail": p.stdout + p.stderr}]
    return (out if isinstance(out, list) else [out]), p.stdout


def results(out, what):
    return [r for r in out if r["What"] == what]


def snapshot():
    return {p: open(p, "rb").read() for p in glob.glob(os.path.join(ROOT, "**", "*"), recursive=True) if os.path.isfile(p) and "report-" not in p}


# The script's PowerShell must parse (a broken one stops before it writes any results).
ps = open(BAT, encoding="utf-8").read()
ps = ps[ps.rindex("##PS##"):]
chk = subprocess.run(["powershell", "-NoProfile", "-Command", "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseInput([Console]::In.ReadToEnd(), [ref]$null, [ref]$e); "
                      "$e | ForEach-Object { $_.Message + ' @ line ' + $_.Extent.StartLineNumber }"], input=ps, capture_output=True, text=True)
check("the script parses" + (": " + chk.stdout.strip() if chk.stdout.strip() else ""), not chk.stdout.strip())

try:
    # GBA, as Morgan's PC had it: VBA-M saving beside the games, the Retro Cloud folder a Saves folder beside VBA-M
    vbam_dir = os.path.join(EMU, "GBA")
    put(os.path.join(vbam_dir, "visualboyadvance-m.exe"))
    vbam = put(os.path.join(HOME, "Local", "visualboyadvance-m", "vbam.ini"), "[General]\r\nBatteryDir=\r\nRecentFile1=x\r\n")
    gba = os.path.join(vbam_dir, "Saves")
    fr_rom = put(os.path.join(ROMS, "GBA", "Pokemon - FireRed Version (USA, Europe) (Rev 1).gba"), b"rom")
    em_rom = put(os.path.join(ROMS, "GBA", "Pokemon - Emerald Version (USA, Europe).gba"), b"rom")
    put(os.path.join(gba, "Pokemon Fire Red.sav"), b"FR" * 65536)   # imported from another device: named a little differently
    put(os.path.join(gba, "Pokemon Fire Red.srm"), b"FR" * 65536)   # the hub's twin
    em_beside = put(os.path.join(ROMS, "GBA", "Pokemon - Emerald Version (USA, Europe).sav"), b"EM" * 65536)   # played before, never synced

    # DS, as Morgan's PC had it: melonDS saving beside the game, which made an empty new save there
    mel_dir = os.path.join(EMU, "DS")
    put(os.path.join(mel_dir, "melonDS.exe"))
    mtoml = put(os.path.join(mel_dir, "melonDS.toml"), '[Instance0]\r\nSaveFilePath = ""\r\nJoystickID = 0\r\n')
    ds = os.path.join(mel_dir, "Saves")
    put(os.path.join(ROMS, "NDS", "Pokemon Black Version (DSi Enhanced).nds"), b"rom")
    black_cloud = put(os.path.join(ds, "Pokemon Black Version (DSi Enhanced).sav"), b"BLACK" * 1000)
    put(os.path.join(ROMS, "NDS", "Pokemon Black Version (DSi Enhanced).sav"), b"\xff" * 5000)   # melonDS's fresh empty one

    # NES in RetroArch: saves sorted into a folder per game folder (so already in the right place), one named differently
    ra = os.path.join(EMU, "RetroArch")
    put(os.path.join(ra, "retroarch.exe"))
    racfg = put(os.path.join(ra, "retroarch.cfg"), 'savefile_directory = ":\\saves"\r\nsavefiles_in_content_dir = "false"\r\nsort_savefiles_by_content_enable = "true"\r\nsort_savefiles_enable = "false"\r\n')
    nes = os.path.join(ra, "saves", "NES")
    put(os.path.join(ROMS, "NES", "The Legend of Zelda (USA).nes"), b"rom")
    put(os.path.join(nes, "Legend of Zelda, The (USA).srm"), b"Z" * 8192)

    # N64: a save made with another copy (dump) of the game
    pj = os.path.join(EMU, "N64", "Project64 3.0")
    put(os.path.join(pj, "Project64.exe"))
    pjcfg = put(os.path.join(pj, "Config", "Project64.cfg"), "[Settings]\r\nAuto Full Screen=0\r\n")
    n64 = os.path.join(pj, "Save")
    sm = n64_rom("SUPER MARIO 64")
    put(os.path.join(ROMS, "N64", "Super Mario 64 (USA).z64"), sm)
    want_n64 = "SUPER MARIO 64-" + pj64_md5(sm)
    put(os.path.join(n64, "SUPER MARIO 64-0123456789ABCDEF0123456789ABCDEF", "SUPER MARIO 64.eep"), b"M" * 512)
    put(os.path.join(ROMS, "N64", "Banjo-Kazooie (USA).z64"), n64_rom("Banjo-Kazooie"))   # no save of it: nothing to do

    # PS1: DuckStation on one shared card, the Retro Cloud folder full of per-game cards
    duck = os.path.join(EMU, "DuckStation")
    put(os.path.join(duck, "duckstation-qt-x64-ReleaseLTCG.exe")); put(os.path.join(duck, "portable.txt"))
    duckcfg = put(os.path.join(duck, "settings.ini"), "[MemoryCards]\r\nCard1Type = Shared\r\nCard2Type = None\r\nDirectory = memcards\r\n")
    ps1 = os.path.join(duck, "memcards")
    put(os.path.join(ps1, "Digimon World (USA)_1.mcd"), b"C" * 131072)

    # GameCube: Dolphin on a memory card file, the Retro Cloud folder holding .gci saves
    dol = os.path.join(EMU, "Dolphin")
    put(os.path.join(dol, "Dolphin.exe")); put(os.path.join(dol, "portable.txt"))
    dolcfg = put(os.path.join(dol, "User", "Config", "Dolphin.ini"), "[Core]\r\nSlotA = 1\r\nSlotB = 255\r\n")
    gc = os.path.join(dol, "User", "GC")
    put(os.path.join(gc, "USA", "Card A", "01-GC6E-pokemon_colosseum.gci"), b"G" * 8256)

    # PS2: PCSX2's slot 1 on a card that isn't in the Retro Cloud folder
    pcsx2 = os.path.join(EMU, "PCSX2")
    put(os.path.join(pcsx2, "pcsx2-qt.exe")); put(os.path.join(pcsx2, "portable.ini"))
    pscfg = put(os.path.join(pcsx2, "inis", "PCSX2.ini"), "[Folders]\r\nMemoryCards = memcards\r\n\r\n[MemoryCards]\r\nSlot1_Enable = true\r\nSlot1_Filename = Mine.ps2\r\n")
    ps2 = os.path.join(pcsx2, "memcards")
    put(os.path.join(ps2, "Mcd001.ps2"), b"P" * 8650752 if False else b"P" * 1024)

    put(os.path.join(ROMS, "GBC", "Tetris DX.gbc"), b"rom")   # a console with games but none played yet
    folders = {"gbc-vbam@morgan": os.path.join(HOME, "Retro Cloud", "GBC"), "gba-mgba@morgan": gba, "ds-melonds@morgan": ds, "nes-retroarch@morgan": nes, "n64-project64@morgan": n64, "ps1-duckstation@morgan": ps1,
               "gc-dolphin@morgan": gc, "ps2-pcsx2@morgan": ps2, "3ds-citra@morgan": os.path.join(HOME, "sdmc"), "roms-frnd2pc@morgan": ROMS}
    put(os.path.join(ST, "config.xml"), "<configuration version=\"37\">\n" + "".join(
        f'    <folder id="{i}" label="{i}" path="{p}" type="sendreceive"></folder>\n' for i, p in folders.items()) + "</configuration>\n")

    print("Saying no")
    before = snapshot()
    out, text = run(False)
    check("lists what it would fix, and changes nothing", snapshot() == before and len([r for r in out if r["Result"] == "Not changed"]) >= 7)

    print("Saying yes")
    out, text = run(True)
    fixed = [r["Detail"] for r in out if r["Result"] == "Fixed"]
    check("GBA: VBA-M told to save in the Retro Cloud folder; the save beside the game copied there",
          f"BatteryDir={gba}" in read(vbam) and "RecentFile1=x" in read(vbam)
          and open(os.path.join(gba, "Pokemon - Emerald Version (USA, Europe).sav"), "rb").read() == b"EM" * 65536 and os.path.exists(em_beside))
    check("  Fire Red's save (and its twin) renamed to its game's name",
          os.path.exists(os.path.join(gba, "Pokemon - FireRed Version (USA, Europe) (Rev 1).sav"))
          and os.path.exists(os.path.join(gba, "Pokemon - FireRed Version (USA, Europe) (Rev 1).srm"))
          and not glob.glob(os.path.join(gba, "Pokemon Fire Red.*")))
    check("DS: melonDS told to save in the Retro Cloud folder; the real save kept (the empty one beside the game not copied over it)",
          'SaveFilePath = "' + ds.replace(os.sep, "/") + '"' in read(mtoml) and "JoystickID = 0" in read(mtoml)
          and open(black_cloud, "rb").read() == b"BLACK" * 1000)
    check("NES: RetroArch's save folder left as it is (already right); Zelda's save renamed to its game's name",
          read(racfg).count("sort_savefiles_by_content_enable = \"true\"") == 1
          and os.path.exists(os.path.join(nes, "The Legend of Zelda (USA).srm")) and not os.path.exists(os.path.join(nes, "Legend of Zelda, The (USA).srm")))
    check("N64: the save from another copy of the game renamed to this copy's folder (Project64's MD5)",
          os.path.exists(os.path.join(n64, want_n64, "SUPER MARIO 64.eep")) and len(os.listdir(n64)) == 1)
    check("PS1: DuckStation's card set to one per game by title, as the Retro Cloud cards are",
          "Card1Type = PerGameTitle" in read(duckcfg) and "Directory = memcards" in read(duckcfg))
    check("GameCube: Dolphin's slot A set to a GCI folder", "SlotA = 8" in read(dolcfg) and "SlotB = 255" in read(dolcfg))
    check("PS2: PCSX2's slot 1 set to the Retro Cloud card", "Slot1_Filename = Mcd001.ps2" in read(pscfg))
    check("  3DS: nothing to match (saves go by the game's ID)", any(r["What"] == "Others" and "3DS" in r["Detail"] for r in out))
    check("  each settings file changed is backed up beside it",
          all(glob.glob(p + ".before-save-match-*") for p in (vbam, mtoml, duckcfg, dolcfg, pscfg)) and not glob.glob(racfg + ".before-save-match-*"))
    check("  nothing went wrong", not [r for r in out if r["Result"] in ("Problem", "Stopped", "no report")])

    print("Running again")
    out, text = run(True)
    check("nothing more to do", not [r for r in out if r["Result"] in ("Fixed", "Not changed", "Problem", "Stopped")])

    print("What the first run on your PC showed must be left alone")
    put(os.path.join(EMU, "N64 extra", "Super Mario 64 (Japan).z64"), n64_rom("SUPER MARIO 64")[:0x800] + b"\x01" * 0x800)   # another copy, same name
    dk = n64_rom("DONKEY KONG 64")
    put(os.path.join(ROMS, "N64", "Donkey Kong 64 (USA).z64"), dk)
    put(os.path.join(EMU, "N64 extra", "Donkey Kong 64 (Japan).z64"), dk[:0x800] + b"\x02" * 0x800)
    dk_save = put(os.path.join(n64, "DONKEY KONG 64-FEDCBA9876543210FEDCBA9876543210", "DONKEY KONG 64.eep"), b"D" * 512)
    pj2 = os.path.join(EMU, "N64", "Project64 Stadium")   # a second Project64 with saves of its own
    put(os.path.join(pj2, "Project64.exe"))
    pj2cfg = put(os.path.join(pj2, "Config", "Project64.cfg"), "[Settings]\r\nAuto Full Screen=0\r\n")
    put(os.path.join(pj2, "Save", "POKEMON STADIUM 2-4ABFA7D2758A1D3DDB852638CEDBA746", "POKEMON STADIUM 2.fla"), b"S" * 1024)
    put(os.path.join(ROMS, "GBA", "_PATCHES", "patch", "Pokemon - Ruby Version (USA).gba"), b"rom")   # a copy never played
    before = snapshot()
    out, text = run(True)
    n64n = [r["Detail"] for r in results(out, "N64")]
    check("an N64 game whose copy here already finds its save: the other copy here doesn't take it",
          os.path.exists(os.path.join(n64, want_n64)) and not any("SUPER MARIO 64" in d for d in n64n))
    check("  two copies here and a save from a third: asked, not guessed", os.path.exists(dk_save) and any("DONKEY KONG 64" in d and "ask your Retro Cloud admin" in d for d in n64n))
    check("  a second Project64 with saves of its own isn't moved onto the Retro Cloud folder (said instead)",
          read(pj2cfg) == before[pj2cfg].decode() and any("Project64 Stadium" in d and "keeps its own saves" in d for d in n64n))
    check("  a copy of a game never played (no save anywhere) isn't counted",
          not any("Ruby" in r["Detail"] for r in out) and snapshot() == before)

    print("One save folder can't suit two consoles")
    gb = os.path.join(EMU, "Game Boy")
    put(os.path.join(gb, "Pokemon Red (USA).gb"), b"rom")
    put(os.path.join(gb, "Pokemon Red (USA).sav"), b"R" * 32768)
    folders["gb-vbam@morgan"] = gb
    put(os.path.join(ST, "config.xml"), "<configuration version=\"37\">\n" + "".join(
        f'    <folder id="{i}" label="{i}" path="{p}" type="sendreceive"></folder>\n' for i, p in folders.items()) + "</configuration>\n")
    before = read(vbam)
    out, text = run(True)
    gbn = [r for r in out if r["What"].startswith("GB in VBA-M")]
    check("VBA-M (saving GBA games in the GBA folder) isn't moved; the GB game it would miss is said",
          read(vbam) == before and gbn and gbn[0]["Result"] == "Needs you" and "Pokemon Red (USA).gb" in gbn[0]["Detail"])
finally:
    shutil.rmtree(ROOT, ignore_errors=True)

print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

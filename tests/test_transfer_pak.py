"""The toolbox's Pokemon Stadium GB Transfer Pak script (toolbox/Pokemon Stadium GB Transfer Pak.bat), in a sandbox.

    python tests/test_transfer_pak.py

Two stand-in Project64 installs (one on the N-Rage controller plugin, one on Project64-Input), stand-in Stadium and
Game Boy ROMs (real header layouts, each N64 byte order), saves in the Retro Cloud folders and beside the games. Each
choice must put that game's ROM and save in that Stadium's own Transfer Pak settings and controller 1's pak on the
Transfer Pak; a game with no ROM or no save here must say so and change nothing. When this PC has the real Stadium ROMs
and Project64, their headers and Project64's own game database are used too, so the game names written are the ones
Project64 really looks up.
"""
import glob
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAT = os.path.join(REPO, "toolbox", "Pokemon Stadium GB Transfer Pak.bat")
ROOT = tempfile.mkdtemp(prefix="rc-tpak-test-")
EMU, HOME, ST = (os.path.join(ROOT, n) for n in ("emu", "home", "syncthing"))
fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        fails += 1


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(data, bytes) else "w", **({} if isinstance(data, bytes) else {"encoding": "utf-8", "newline": ""})) as f:
        f.write(data)
    return path


def read(p):
    with open(p, encoding="utf-8-sig", newline="") as f:
        return f.read()


def n64_rom(name, code, crc1, crc2, order="z64"):
    z = bytearray(0x1000)
    z[0:4] = bytes.fromhex("80371240")
    z[0x10:0x18] = struct.pack(">II", crc1, crc2)
    z[0x20:0x34] = name.encode().ljust(20, b" ")
    z[0x3B:0x3F] = code.encode()
    if order == "v64":
        z = bytearray(x for i in range(0, len(z), 2) for x in (z[i + 1], z[i]))
    elif order == "n64":
        z = bytearray(b"".join(bytes(z[i:i + 4])[::-1] for i in range(0, len(z), 4)))
    return bytes(z)


def gb_rom(title, cgb=False):
    b = bytearray(0x10000)
    b[0x134:0x144] = title.encode().ljust(16, b"\0")
    b[0x143] = 0x80 if cgb else 0
    b[0x147], b[0x148], b[0x149] = 0x10, 0x01, 0x03   # MBC3 + clock + RAM + battery, 64 KB, 32 KB of save
    return bytes(b)


def ini(path, section, key):
    sec = None
    for line in read(path).splitlines():
        if line.strip().startswith("["):
            sec = line.strip()[1:-1]
        elif sec == section and "=" in line and line.split("=", 1)[0].strip() == key:
            return line.split("=", 1)[1].strip()
    return None


def run(choices):
    report = os.path.join(ROOT, f"report-{len(glob.glob(os.path.join(ROOT, 'report-*')))}.json")
    env = dict(os.environ, RC_TP_TEST="1", RC_TP_ROOTS=EMU, RC_TP_ST_HOME=ST, RC_TP_CHOICES=choices, RC_TP_REPORT=report,
               APPDATA=os.path.join(HOME, "Roaming"), LOCALAPPDATA=os.path.join(HOME, "Local"), USERPROFILE=HOME)
    p = subprocess.run(["cmd", "/c", BAT], env=env, capture_output=True, text=True, timeout=300)
    out = json.load(open(report, encoding="utf-8-sig")) if os.path.exists(report) else [{"What": "run", "Result": "no report", "Detail": p.stdout + p.stderr}]
    out = out if isinstance(out, list) else [out]
    return {r["What"]: r for r in out}, out


try:
    # Project64 on N-Rage (as the Xbox controller setup leaves it), and one on Project64-Input
    pj = os.path.join(EMU, "N64", "Project64 3.0")
    put(os.path.join(pj, "Project64.exe"), b"")
    cfg = put(os.path.join(pj, "Config", "Project64.cfg"),
              "[Plugin]\r\nController Dll=Input\\PJ64_NRage.dll\r\n\r\n[Settings]\r\nAuto Full Screen=1\r\n\r\n[05BA5CCD-ABB97C1E-C:45]\r\nGood Name=SMASH REMIX\r\n")
    nrage = put(os.path.join(pj, "Config", "NRage.ini"), "[General]\r\nLanguage=0\r\n\r\n[Controller 1]\r\nPlugged=1\r\nxInput=1\r\nRawData=1\r\nPakType=1\r\nMemPakFile=Mempak1.mpk\r\nGBRomFile=\r\nGBRomSave=\r\n\r\n[Controller 2]\r\nPlugged=0\r\nPakType=1\r\n")
    real_rdb = "D:/Emulators/N64/Project64 3.0/Config/Project64.rdb"
    rdb = os.path.join(pj, "Config", "Project64.rdb")
    if os.path.exists(real_rdb):
        shutil.copy2(real_rdb, rdb)
    else:
        put(rdb, "[03571182-892FD06D-C:45]\r\nGood Name=Pokemon Stadium 2 (U)\r\nInternal Name=POKEMON STADIUM 2\r\n")
    with open(rdb, "a", encoding="utf-8", newline="") as f:   # a Stadium the database knows only by its other name
        f.write("\r\n[POKEMON STADIUM-C:45]\r\nAlt Identifier=90F43C55-6B3AB6D4-C:45\r\n")
    pj2 = os.path.join(EMU, "Other", "Project64")
    put(os.path.join(pj2, "Project64.exe"), b"")
    cfg2 = put(os.path.join(pj2, "Config", "Project64.cfg"), "[Plugin]\r\nController Dll=Input\\Project64-Input.dll\r\n\r\n[Input-Controller 1]\r\nButtonA=x\r\n")

    roms = os.path.join(HOME, "Retro Cloud ROMs")
    st1 = put(os.path.join(roms, "N64", "Pokemon Stadium (USA).n64"), n64_rom("POKEMON STADIUM", "NPOE", 0x11111111, 0x22222222, "n64"))
    st2 = put(os.path.join(roms, "N64", "Pokemon Stadium 2 (USA).v64"), n64_rom("POKEMON STADIUM 2", "NP3E", 0x03571182, 0x892FD06D, "v64"))
    put(os.path.join(roms, "N64", "Super Mario 64 (USA).z64"), n64_rom("SUPER MARIO 64", "NSME", 0x635A2BFF, 0x8B022326))
    red = put(os.path.join(EMU, "Game Boy", "Pokemon - Red Version (USA, Europe).gb"), gb_rom("POKEMON RED"))
    yellow = put(os.path.join(EMU, "Game Boy", "Pokemon Yellow.gb"), gb_rom("POKEMON YELLOW"))
    put(os.path.join(EMU, "Game Boy", "Pokemon Yellow.sav"), b"\0" * 100)   # not a real save: too small
    gold = put(os.path.join(roms, "GBC", "Pokemon - Gold Version (USA, Europe).gbc"), gb_rom("POKEMON_GLDAAUE", True))
    crystal = put(os.path.join(roms, "GBC", "Pokemon - Crystal Version (USA, Europe).gbc"), gb_rom("PM_CRYSTAL\0BYTE", True))
    clear = put(os.path.join(EMU, "Game Boy Color", "Pokemon Crystal Clear.gbc"), gb_rom("PM_CRYSTAL\0BYTE", True))
    clear_sav = put(os.path.join(EMU, "Game Boy Color", "Pokemon Crystal Clear.sav"), b"C" * 32816)
    put(os.path.join(EMU, "Game Boy Color", "Tetris DX.gbc"), gb_rom("TETRIS DX", True))

    # Retro Cloud's GB and GBC save folders, from this PC's Syncthing
    gbc_cloud, gb_cloud = os.path.join(HOME, "Retro Cloud", "GBC"), os.path.join(HOME, "Retro Cloud", "GB")
    gold_sav = put(os.path.join(gbc_cloud, "Pokemon - Gold Version (USA, Europe).sav"), b"G" * 32816)
    put(os.path.join(EMU, "Game Boy Color", "Pokemon - Gold Version (USA, Europe).sav"), b"old" * 11000)   # a stray copy beside a game: not used
    red_sav = put(os.path.join(gb_cloud, "Pokemon Red Version (USA, Europe).sav"), b"R" * 32768)   # named a little differently
    put(os.path.join(ST, "config.xml"), f"""<configuration version="37">
    <folder id="gbc-vbam@morgan" label="GBC (VBA-M)" path="{gbc_cloud}" type="sendreceive"></folder>
    <folder id="gb-vbam@morgan" label="GB (VBA-M)" path="{gb_cloud}" type="sendreceive"></folder>
    <folder id="roms-frnd2pc@morgan" label="Retro Cloud ROMs" path="{roms}" type="sendreceive"></folder>
    <folder id="my-photos" label="Photos" path="{os.path.join(HOME, 'Pictures')}" type="sendreceive"></folder>
</configuration>""")

    print("Stadium 2 with Gold: its ROM and its Retro Cloud save in Stadium 2's Transfer Pak")
    res, out = run("2,1")
    ident2 = "03571182-892FD06D-C:45"
    check("Stadium 2's own settings (by its CRCs, from a .v64) get Gold's ROM and the Retro Cloud save",
          ini(cfg, ident2, "Tpak-ROM-dir") == gold and ini(cfg, ident2, "Tpak-Sav-dir") == gold_sav)
    check("  the same in Project64.rdb.user (where newer Project64 builds look)",
          ini(os.path.join(pj, "Config", "Project64.rdb.user"), ident2, "Tpak-Sav-dir") == gold_sav)
    check("  N-Rage: controller 1 on the Transfer Pak with Raw Data off (Project64's own Transfer Pak), the rest as it was",
          ini(nrage, "Controller 1", "PakType") == "3" and ini(nrage, "Controller 1", "RawData") == "0"
          and ini(nrage, "Controller 1", "xInput") == "1" and ini(nrage, "Controller 2", "PakType") == "1")
    check("  Project64-Input: controller 1's pak is the Transfer Pak (4), its buttons left alone",
          ini(cfg2, "Input-Controller 1", "Plugin") == "4" and ini(cfg2, "Input-Controller 1", "ButtonA") == "x"
          and ini(cfg2, ident2, "Tpak-ROM-dir") == gold)
    check("  other games' settings untouched, and the settings files backed up beside them",
          ini(cfg, "05BA5CCD-ABB97C1E-C:45", "Good Name") == "SMASH REMIX" and glob.glob(cfg + ".before-transfer-pak-*")
          and glob.glob(nrage + ".before-transfer-pak-*"))
    backups = glob.glob(os.path.join(HOME, "Local", "Retro Cloud", "Transfer Pak backups", "*"))
    check("  the save is copied to a backup first, and itself unchanged",
          len(backups) == 1 and open(backups[0], "rb").read() == b"G" * 32816 and open(gold_sav, "rb").read() == b"G" * 32816
          and res["Project64"]["Result"] == "Set up" and res["Next"]["Result"] == "Play")

    print("Crystal Clear (a Crystal hack, told apart by its name): its save beside the game")
    res, out = run("2,4")
    check("its ROM and the save beside it go in, not Crystal's",
          ini(cfg, ident2, "Tpak-ROM-dir") == clear and ini(cfg, ident2, "Tpak-Sav-dir") == clear_sav)

    print("Stadium 1 with Red: a Stadium Project64 knows by another name; a save named a little differently")
    res, out = run("1,1")
    check("Red's ROM and its Retro Cloud save go under the name Project64's database gives that Stadium",
          ini(cfg, "90F43C55-6B3AB6D4-C:45", "Tpak-ROM-dir") == red and ini(cfg, "90F43C55-6B3AB6D4-C:45", "Tpak-Sav-dir") == red_sav
          and ini(cfg, ident2, "Tpak-ROM-dir") == clear)

    print("Games that can't go in")
    before = read(cfg)
    res, out = run("2,3")
    check("Crystal with no save here: says to play and save first, and changes nothing",
          res["run"]["Result"] == "Stopped" and "no save" in res["run"]["Detail"] and read(cfg) == before)
    res, out = run("2,2")
    check("Silver with no ROM here: says it isn't on this PC", res["run"]["Result"] == "Stopped" and "isn't on this PC" in res["run"]["Detail"])
    res, out = run("1,3")
    check("Yellow with only a file too small to be its save: says so", res["run"]["Result"] == "Stopped" and "too small" in res["run"]["Detail"])
    res, out = run("4")
    check("a choice that isn't on the list is refused", res["run"]["Result"] == "Stopped" and read(cfg) == before)

    print("Taking the Transfer Pak out")
    res, out = run("3")
    check("controller 1 has a Controller Pak again in both plugins; the Stadiums keep their game for next time",
          ini(nrage, "Controller 1", "PakType") == "1" and ini(cfg2, "Input-Controller 1", "Plugin") == "2"
          and ini(cfg, ident2, "Tpak-ROM-dir") == clear and res["Project64"]["Result"] == "Done")

    real = sorted(glob.glob("F:/Nintendo 64/Pokemon Stadium*.n64"))
    if real and os.path.exists(real_rdb):
        print("This PC's own Stadium ROMs, against Project64's own game database")
        n64 = os.path.join(roms, "N64")
        for p in glob.glob(os.path.join(n64, "*")):
            os.remove(p)
        for p in real:   # the header is all it reads
            put(os.path.join(n64, os.path.basename(p)), open(p, "rb").read(0x1000))
        db = read(real_rdb)
        for choice in ("1,1", "2,1"):
            res, out = run(choice)
            secs = [s for s in ("91C9E05D-AD3AAFB9-C:50", "2952369C-B6E4C3A8-C:50") if ini(cfg, s, "Tpak-ROM-dir")]
            check(f"  Stadium {choice[0]}: written under a game Project64's database lists ({', '.join(secs)})",
                  res.get("Project64", {}).get("Result") == "Set up" and secs and all(f"[{s}]" in db for s in secs))
finally:
    shutil.rmtree(ROOT, ignore_errors=True)

print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

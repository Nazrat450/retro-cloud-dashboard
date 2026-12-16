"""The parts that talk to real hardware, against stand-ins that behave like it, so every function runs in a test:

  * Gaming PC (SSH): the dashboard's own PowerShell commands run on this machine against sandbox folders, as the PC
    would run them (only the scheduled task that adds a Steam shortcut is stood in for)
  * Android Phone (ADB): the dashboard's own phone shell commands (ls, df, stat, dd, od, printf...) run in Git Bash against
    a sandbox "phone" folder
  * Knulli handheld (Samba): a sandbox folder as its share
  * HOME Menu icon builder: everything around makerom / bannertool (which only exist on the hub) for real, the two
    tools themselves stood in for
  * 3DS over ftpd: a local FTP server; the 3DS module: a socket pair

    python tests/test_devices.py      (needs Git for Windows' bash, and pyftpdlib)
"""
import base64
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ROOT = tempfile.mkdtemp(prefix="rc-devices-test-")
sys.path[:0] = [os.path.join(REPO, "dashboard"), os.path.join(REPO, "bridges", "hub"), os.path.join(REPO, "bridges", "lib")]
import device_links   # noqa: E402

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


real_run = device_links.run

# ---------------------------------------------------------------- your PC over SSH
print("Gaming PC (SSH)")
PC_HOME, PC_APPDATA, PC_F = (os.path.join(ROOT, "pc", x) for x in ("home", "appdata", "F"))
for d in (PC_HOME, PC_APPDATA):
    os.makedirs(d)
HOST = "player@gaming-pc"
STEAM_TASKS = []


def fake_pc(args, timeout=60, **kw):
    """ssh: the encoded PowerShell runs here, with the PC's profile folders in the sandbox. scp: a local copy."""
    if args[0] == "ssh":
        ps = base64.b64decode(args[-1]).decode("utf-16-le")
        if "Register-ScheduledTask" in ps:   # the one thing not run: Steam's task on the PC's desktop
            d = re.search(r"\$d = '([^']*)'", ps).group(1).replace("''", "'")
            job = json.load(open(os.path.join(d, "job.json"), encoding="utf-8"))
            STEAM_TASKS.append(job)
            json.dump({"ok": True, "added": True, "appName": job["name"]}, open(os.path.join(d, "result.json"), "w"))
            return subprocess.CompletedProcess(args, 0, b"", b"")
        env = dict(os.environ, USERPROFILE=PC_HOME, LOCALAPPDATA=PC_APPDATA)
        return real_run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", args[-1]], timeout=timeout, env=env)
    if args[0] == "scp":
        a, b = args[-2], args[-1]
        local = lambda p: (p[len(HOST) + 1:] if os.path.isabs(p[len(HOST) + 1:]) else os.path.join(PC_HOME, p[len(HOST) + 1:])) if p.startswith(HOST + ":") else p
        try:
            os.makedirs(os.path.dirname(local(b)) or ".", exist_ok=True)
            shutil.copyfile(local(a), local(b))
            return subprocess.CompletedProcess(args, 0, b"", b"")
        except OSError as e:
            return subprocess.CompletedProcess(args, 1, b"", f"scp: {e}".encode())
    raise AssertionError(f"unexpected command {args[0]}")


device_links.run = fake_pc
pc = device_links.SshLink({"host": HOST, "drive": os.path.splitdrive(ROOT)[0].rstrip(":") or "C",
                           "systems": {"gba": PC_F.replace("\\", "/") + "/GBA", "nds": PC_F.replace("\\", "/") + "/DS"}})
check("ready: the PC answers", pc.ready() == (True, None))
check("free space on its game drive is read", isinstance(pc.free(), int) and pc.free() > 0)
put(os.path.join(PC_F, "GBA", "Emerald.gba"), b"rom" * 100)
put(os.path.join(PC_F, "GBA", "sub", "Hack.gba"), b"hk" * 10)
games = {g["path"].rsplit("/", 1)[-1]: g for g in pc.list()}
check("listing finds the games in each console's folder (and below), with sizes and systems",
      games.get("Emerald.gba", {}).get("size") == 300 and games.get("Hack.gba", {}).get("system") == "gba" and len(games) == 2)
META = '<?xml version="1.0"?><menu><title_id type="hexBinary" length="8">{}</title_id><shortname_en type="string">{}</shortname_en></menu>'
for folder, tid, name in (("Zelda WW", "0005000010143500", "The Wind Waker HD"), ("Zelda WW Update", "0005000E10143500", "The Wind Waker HD"),
                          ("TP HD [AZAP01]", "0005000E1019C800", "Twilight Princess HD"), ("Smash DLC", "0005000C10110E00", "Smash DLC")):
    put(os.path.join(PC_F, "WIIU", folder, "meta", "meta.xml"), META.format(tid, name).encode())
    if "DLC" not in folder:
        put(os.path.join(PC_F, "WIIU", folder, "code", "game.rpx"), b"rpx")
    put(os.path.join(PC_F, "WIIU", folder, "content", "data.bin"), b"x")
pcw = device_links.SshLink(dict(pc.cfg, systems=dict(pc.cfg["systems"], wiiu=PC_F.replace("\\", "/") + "/WIIU"), folderGames=["wiiu"]))
wiiu = sorted((g["game"], g.get("title"), g["path"].rsplit("/", 2)[-2:]) for g in pcw.list() if g["system"] == "wiiu")
check("a console whose games are folders (Wii U): one entry per game, its code/*.rpx, named from meta.xml",
      wiiu == [("TP HD [AZAP01]", "Twilight Princess HD", ["code", "game.rpx"]), ("Zelda WW", "The Wind Waker HD", ["code", "game.rpx"])])
check("  DLC and an update beside its game are left out; an update folder holding the whole game is listed (above)",
      not any(g.get("game") in ("Zelda WW Update", "Smash DLC") for g in pcw.list()))
check("  other consoles are still listed file by file", len([g for g in pcw.list() if g["system"] == "gba"]) == 2)
src = put(os.path.join(ROOT, "nas", "Ruby.gba"), b"ruby" * 50)
dest = PC_F.replace("\\", "/") + "/GBA/New Folder/Ruby.gba"
got = []
pc.send(src, dest, 200, got.append)
check("sending a game: it lands in its folder (made if needed), and progress is reported",
      open(dest, "rb").read() == b"ruby" * 50 and got == [200] and not os.path.exists(dest + ".rc-part"))
back = os.path.join(ROOT, "nas", "back.gba")
pc.fetch(dest, back)
check("fetching a game back to the hub", open(back, "rb").read() == b"ruby" * 50)
pc.patch(dest, [(0, ord("r"), ord("R"))])
check("patching bytes in place on the PC", open(dest, "rb").read()[:4] == b"Ruby")
try:
    pc.patch(dest, [(1, 0x00, 0x01)])
    refused = False
except IOError:
    refused = True
check("  a byte that isn't what's expected stops the patch, file untouched", refused and open(dest, "rb").read()[:4] == b"Ruby")
pc.remove(dest)
check("removing a game", not os.path.exists(dest))
put(os.path.join(ROOT, "pc", "Emulation", "melonDS", "melonDS.exe"), b"MZ")
put(os.path.join(ROOT, "pc", "Emulation", "melonDS", "unins000.exe"), b"MZ")
progs = pc.find_programs([os.path.join(ROOT, "pc", "Emulation").replace("\\", "/"), "Z:/not/there"])
check("finding emulators: programs under the folders, installers and uninstallers left out",
      any(p.endswith("melonDS.exe") for p in progs) and not any("unins" in p for p in progs))
script = put(os.path.join(ROOT, "steam_list.py"), b"import json\nprint('noise')\nprint(json.dumps([{'appid': 7, 'name': 'X', 'roms': [], 'tag': 'GBA'}]))\n")
check("Steam's shortcut list is read by running the helper script on the PC", pc.steam_list(script) == [{"appid": 7, "name": "X", "roms": [], "tag": "GBA"}])
art = put(os.path.join(ROOT, "art", "poster.png"), b"png")
res = pc.steam_shortcut({"steam_add.py": script, "poster.png": art}, {"id": "job1", "name": "Ruby", "rom": dest, "art": {"poster": art}}, timeout=30)
base = os.path.join(PC_APPDATA, "RetroCloud", "steam", "job1")
check("adding to Steam: the helper and art go to a work folder, the PC's task runs it, its result comes back",
      res == {"ok": True, "added": True, "appName": "Ruby"} and STEAM_TASKS and STEAM_TASKS[0]["art"]["poster"].endswith("/job1/poster.png"))
check("  and the work folder is cleaned up afterwards", not os.path.exists(base))
device_links.run = lambda args, **k: subprocess.CompletedProcess(args, 255, b"", b"Permission denied (publickey).")
check("a PC that won't let the hub in says how to fix it", "allowed to log in" in pc.ready()[1])
device_links.run = lambda args, **k: subprocess.CompletedProcess(args, 255, b"", b"Connection timed out")
check("  an unreachable PC just says so", pc.ready() == (False, "not reachable over SSH right now") and pc.free() is None)

# ---------------------------------------------------------------- the phone over ADB
print("Android Phone (ADB)")
BASH = r"C:\Program Files\Git\bin\bash.exe"
PHONE = os.path.join(ROOT, "phone")
PHONE_ROOT = "/storage/emulated/0"


def bash_path(p):
    p = os.path.abspath(p).replace("\\", "/")
    return "/" + p[0].lower() + p[2:] if re.match(r"^[A-Za-z]:", p) else p


def on_phone(p):
    return os.path.join(PHONE, *p[len(PHONE_ROOT):].strip("/").split("/")) if p.startswith(PHONE_ROOT) else p


def fake_adb(args, timeout=60, **kw):
    a = list(args[1:])
    if a[:1] == ["-s"]:
        a = a[2:]
    ok = lambda out=b"": subprocess.CompletedProcess(args, 0, out, b"")
    if a == ["devices"]:
        return ok(b"List of devices attached\nPHONE123\tdevice\n")
    if a[0] == "push":
        shutil.copyfile(a[1], on_phone(a[2]))
        return ok()
    if a[0] == "pull":
        shutil.copyfile(on_phone(a[1]), a[2])
        return ok()
    if a[0] == "install":   # an app: "installed" as a copy in the phone's .installed folder, as adb words it
        if open(a[-1], "rb").read() == b"not an app":
            return ok(b"Performing Streamed Install\nadb: failed to install x.apk: Failure [INSTALL_PARSE_FAILED_NOT_APK]\n")
        os.makedirs(os.path.join(PHONE, ".installed"), exist_ok=True)
        shutil.copyfile(a[-1], os.path.join(PHONE, ".installed", os.path.basename(a[-1])))
        return ok(b"Performing Streamed Install\nSuccess\n")
    if a[0] == "shell" and a[1].startswith("df "):   # Android's df, as the phone prints it (Git Bash's own df can hang
        return ok(b"Filesystem 1K-blocks Used Available Use% Mounted on\n"   # for a minute checking every drive, the hub too)
                  b"/dev/fuse 115634772 61234560 54400212 53% /storage/emulated\n")
    if a[0] == "shell":
        cmd = a[1].replace(PHONE_ROOT, bash_path(PHONE))
        r = real_run([BASH, "-c", cmd], timeout=timeout)
        return subprocess.CompletedProcess(args, r.returncode, r.stdout.replace(bash_path(PHONE).encode(), PHONE_ROOT.encode()), r.stderr)
    raise AssertionError(f"unexpected adb {a}")


device_links.run = fake_adb
phone = device_links.make_link({"via": "adb", "adb": "../platform-tools/adb.exe", "root": PHONE_ROOT + "/ROMs",
                                "folders": {"gba": ["GBA", "Game Boy Advance"], "nds": ["NDS", "DS"]}}, {}, os.path.join(ROOT, "dash"))
check("the phone link uses the hub's own ADB", phone.adb.endswith(os.path.join("platform-tools", "adb.exe")))
check("ready: the phone is connected (and its serial is used from then on)", phone.ready() == (True, None) and phone.serial == "PHONE123")
put(os.path.join(PHONE, "ROMs", "Game Boy Advance", "Emerald.gba"), b"rom" * 10)
put(os.path.join(PHONE, "ROMs", "Game Boy Advance", "art", "Emerald.png"), b"png")
put(os.path.join(PHONE, "ROMs", "Game Boy Advance", "Emerald.png"), b"png")
os.makedirs(os.path.join(PHONE, "ROMs", "SNES"))
check("Daijisho's folders are matched to consoles by name", phone.folders() == {"gba": PHONE_ROOT + "/ROMs/Game Boy Advance"})
check("free space comes from df", isinstance(phone.free(), int) and phone.free() > 0)
check("listing: games with sizes; covers and the art folder left out",
      phone.list() == [{"path": PHONE_ROOT + "/ROMs/Game Boy Advance/Emerald.gba", "size": 30, "system": "gba"}])
dest = PHONE_ROOT + "/ROMs/NDS/Kirby.nds"
got = []
phone.send(src, dest, 200, got.append)
check("sending a game: folder made, pushed to a .rc-part name, then renamed", open(on_phone(dest), "rb").read() == b"ruby" * 50 and got == [200]
      and not os.path.exists(on_phone(dest) + ".rc-part"))
phone.fetch(dest, back)
check("fetching a game back", open(back, "rb").read() == b"ruby" * 50)
check("a folder's file names (for box art already there)", phone.list_dir(PHONE_ROOT + "/ROMs/Game Boy Advance/art") == {"Emerald.png"}
      and phone.list_dir(PHONE_ROOT + "/ROMs/None") == set())
phone.patch(dest, [(0, ord("r"), ord("R")), (2, ord("b"), ord("B"))])
check("patching bytes in place with dd", open(on_phone(dest), "rb").read()[:4] == b"RuBy")
try:
    phone.patch(dest, [(1, 0, 1)])
    refused = False
except IOError:
    refused = True
check("  a byte that isn't what's expected stops it, file untouched", refused and open(on_phone(dest), "rb").read()[:4] == b"RuBy")
apk = os.path.join(ROOT, "Retro Cloud.apk")
open(apk, "wb").write(b"PK app")
phone.install_apk(apk)
check("an app is installed over ADB (and updated in place, -r)", open(os.path.join(PHONE, ".installed", "Retro Cloud.apk"), "rb").read() == b"PK app")
open(apk, "wb").write(b"not an app")
try:
    phone.install_apk(apk)
    why = None
except IOError as e:
    why = str(e)
check("  one the phone won't install is an error, with adb's reason", why is not None and "INSTALL_PARSE_FAILED_NOT_APK" in why)
real_adb = phone._adb
phone._adb = lambda *a, **k: "    versionCode=35 minSdk=26 targetSdk=35\n    versionName=1.7.2\n"
check("the version of an installed app is read from Android", phone.app_version("io.retrocloud.app") == "1.7.2")
phone._adb = lambda *a, **k: ""
check("  an app that isn't installed has none", phone.app_version("io.retrocloud.app") is None)
phone._adb = real_adb
phone.remove(dest)
check("removing a game", not os.path.exists(on_phone(dest)))
device_links.run = lambda args, **k: subprocess.CompletedProcess(args, 0, b"List of devices attached\n", b"")
check("a phone that isn't connected says so", phone.ready()[0] is False)
device_links.run = lambda args, **k: subprocess.CompletedProcess(args, 1, b"", b"adb: no devices")
check("  and a broken ADB too", phone.ready() == (False, "ADB isn't working on the hub") and phone.free() is None
      and phone.list_dir("/x") == set())

# ---------------------------------------------------------------- the handheld's share
print("Knulli handheld (Samba)")
share = os.path.join(ROOT, "share")
put(os.path.join(share, "roms", "gba", "media", "images", "Emerald.png"), b"png")
rg = device_links.make_link({"via": "samba", "share": share, "systems": {"gba": "/roms/gba"}}, {}, ROOT)
check("a folder's file names on the share", rg.list_dir("/roms/gba/media/images") == {"Emerald.png"} and rg.list_dir("/nope") == set())
put(os.path.join(share, "roms", "gba", "x.gba"), b"abc")
rg.patch("/roms/gba/x.gba", [(1, ord("b"), ord("B"))])
check("patching bytes in place on the share", open(os.path.join(share, "roms", "gba", "x.gba"), "rb").read() == b"aBc")
f = put(os.path.join(ROOT, "p.bin"), b"\x00\x01\x02")
device_links.patch_file(f, [(1, 1, 9)])
device_links.patch_file(f, [(1, 1, 9)])   # done already: the new byte is accepted too
try:
    device_links.patch_file(f, [(2, 7, 8)])
    refused = False
except IOError:
    refused = True
check("patch_file: changes the byte, accepts one already changed, refuses anything else", open(f, "rb").read() == b"\x00\x09\x02" and refused)
device_links.run = real_run

# ---------------------------------------------------------------- HOME Menu icons (makerom / bannertool stood in for)
print("HOME Menu icon builder")
import forwarder   # noqa: E402
from PIL import Image   # noqa: E402
forwarder.TOOLS = os.path.join(ROOT, "yanbf")
check("not available until the tools are there", forwarder.available() is False)
for x in ("bannertool.exe", "makerom.exe", "data/forwarder.elf", "data/build-cia.rsf", "data/dsboot.wav"):
    put(os.path.join(forwarder.TOOLS, x), b"x")
check("  available once they are", forwarder.available() is True)
TOOL_CALLS = []


def fake_tool(args, cwd):
    TOOL_CALLS.append(([os.path.basename(args[0])] + args[1:], cwd))
    out = args[args.index("-o") + 1]
    target = out if os.path.isabs(out) else os.path.join(cwd, out)
    if "makesmdh" in args:
        assert Image.open(os.path.join(cwd, "icon.png")).size == (48, 48)
    if "makebanner" in args:
        assert Image.open(os.path.join(cwd, "banner.png")).size == (256, 128)
    body = b"CIA:" + (open(os.path.join(cwd, "romfs", "path.txt"), "rb").read() if "-elf" in args else b"x" * 0x3000)
    put(target, body)


banner = bytearray(0x840)
for i in range(16):
    banner[0x220 + i * 2:0x222 + i * 2] = (0x001F if i else 0).to_bytes(2, "little")   # palette 1+ = red
for i in range(512):
    banner[0x20 + i] = 0x11
t = "Pokémon HeartGold\nNintendo".encode("utf-16-le")
banner[0x340:0x340 + len(t)] = t
check("a DS banner's English title lines", forwarder.banner_titles(bytes(banner)) == ["Pokémon HeartGold", "Nintendo"]
      and forwarder.banner_titles(b"\0" * 0x840) == ["DS game"])
icon = forwarder.icon_image(bytes(banner))
check("the DS game's own icon, from its banner's tiles and palette, at the 3DS's 48x48", icon.size == (48, 48) and icon.getpixel((24, 24))[0] > 200)
check("the HOME Menu banner is 256x128 with the art centred", forwarder.banner_image(None, icon).size == (256, 128))
cover = io.BytesIO()
Image.new("RGB", (60, 90), (0, 0, 255)).save(cover, "PNG")
art_file = put(os.path.join(ROOT, "cover.png"), cover.getvalue())
check("box art is read from the dashboard's file (none when it's missing)", forwarder.read_art(art_file) == cover.getvalue() and forwarder.read_art(None) is None)
ci = forwarder.cover_icon(cover.getvalue())
check("a GBA icon is the whole cover, centred; without art a plain GBA tile", ci.size == (48, 48) and ci.getpixel((24, 24))[2] > 200
      and forwarder.cover_icon(None).size == (48, 48))
asked = []


def fake_gametdb(req, timeout=None):
    asked.append(req.full_url)
    if "/US/" in req.full_url:
        return _Reply(cover.getvalue())
    raise forwarder.urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)


class _Reply(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


forwarder.urllib.request.urlopen = fake_gametdb
check("DS box art from GameTDB: the game's region first, then English, then US", forwarder.box_art("IPKD") == cover.getvalue()
      and [u.split("/")[-2] for u in asked] == ["DE", "EN", "US"])
forwarder.run = fake_tool
header = bytearray(0x200)
header[0x0C:0x10] = b"IPKE"
cia, name = forwarder.build(bytes(header), bytes(banner), "/roms/nds/HeartGold.nds", 0xFF400)
smdh = next(c for c, _ in TOOL_CALLS if "makesmdh" in c)
check("a DS icon: name and publisher from its banner, the ROM path inside, built with the game's code and unique ID",
      cia == b"CIA:sd:/roms/nds/HeartGold.nds" and name == "Pokémon HeartGold" and smdh[smdh.index("-p") + 1] == "Nintendo"
      and any("-DAPP_PRODUCT_CODE=CTR-H-IPKE" in c and "-DAPP_UNIQUE_ID=1045504" in c for c, _ in TOOL_CALLS))
jp = bytearray(banner)
t = "ポケモン\nNintendo".encode("utf-16-le")
jp[0x340:0x440] = b"\0" * 0x100
jp[0x340:0x340 + len(t)] = t
forwarder.urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))
cia, name = forwarder.build(bytes(header), bytes(jp), "/roms/nds/Hack.nds", 0xFF401, art_file=art_file, name="My ROM Hack")
check("  a title that isn't in Latin letters (a ROM hack) uses the dashboard's name; no GameTDB art -> the dashboard's", name == "My ROM Hack")
gba = bytearray(0xC0)
gba[0xAC:0xB0] = b"BPEE"
cia, name = forwarder.build_gba(bytes(gba), "/roms/gba/Emerald.gba", 0xFF402, "Pokémon Emerald", art_file)
check("a GBA icon: mGBA's build and settings, the dashboard's name, its game code, the GBA boot sound",
      cia == b"CIA:sd:/roms/gba/Emerald.gba" and name == "Pokémon Emerald"
      and any("-DAPP_PRODUCT_CODE=CTR-P-BPEE" in c and "mgba-forwarder.elf" in " ".join(c) and "mgba-forwarder.rsf" in " ".join(c) for c, _ in TOOL_CALLS)
      and any("gba-boot.wav" in " ".join(c) for c, _ in TOOL_CALLS))
ROMFS_SEEN = {}
_fake_tool = forwarder.run
def tool_with_romfs(args, cwd):   # what the title carries, as makerom sees it
    rf = os.path.join(cwd, "romfs")
    if os.path.isdir(rf):
        ROMFS_SEEN.update({n: open(os.path.join(rf, n), "rb").read() for n in os.listdir(rf)})
    return _fake_tool(args, cwd)
forwarder.run = tool_with_romfs
cia, name = forwarder.build_gb(b"GBROM" * 10, "Pokemon Yellow.gb", 0xFE000, "Pokemon Yellow", art_file, "gb", "/roms/gb/saves")
check("a GB game's 3DS title carries the game and says where its save goes; named and drawn as the game",
      name == "Pokemon Yellow" and ROMFS_SEEN.get("Pokemon Yellow.gb") == b"GBROM" * 10
      and ROMFS_SEEN.get("path.txt") == b"romfs:/Pokemon Yellow.gb\nsaves=/roms/gb/saves"
      and any("mgba-forwarder.elf" in " ".join(c) for c, _ in TOOL_CALLS))
forwarder.run = _fake_tool
for src_name, flag in (("Game.cxi", "-content"), ("Game.3ds", "-ccitocia"), ("Game.cia", "-ciatocci")):
    s3 = put(os.path.join(ROOT, "conv", src_name), b"x")
    forwarder.to_cia(s3, os.path.join(ROOT, "conv", "out-" + src_name + ".cia"))
    check(f"converting a {src_name[-4:]} for the 3DS uses makerom {flag}", any(flag in c for c, _ in TOOL_CALLS[-1:]))
forwarder.run = lambda args, cwd: None   # makerom "works" but writes nothing
try:
    forwarder.to_cia(s3, os.path.join(ROOT, "conv", "none.cia"))
    refused = False
except RuntimeError:
    refused = True
check("  no usable .cia out of makerom is an error, not a broken install", refused)
import importlib   # noqa: E402
real_fwd = importlib.reload(forwarder)   # the real run(), not the stand-in
real_fwd.run([sys.executable, "-c", "print(1)"], ROOT)
try:
    real_fwd.run([sys.executable, "-c", "import sys; print('bad rsf'); sys.exit(3)"], ROOT)
    msg = ""
except RuntimeError as e:
    msg = str(e)
check("a tool that fails reports its own output", "failed" in msg and "bad rsf" in msg)

# ---------------------------------------------------------------- the 3DS over ftpd, and the module
print("3DS over ftpd (fallback) and the module")
from pyftpdlib.authorizers import DummyAuthorizer   # noqa: E402
from pyftpdlib.handlers import FTPHandler   # noqa: E402
from pyftpdlib.servers import FTPServer   # noqa: E402
import n3ds   # noqa: E402
SD = os.path.join(ROOT, "sd")
os.makedirs(SD)
auth = DummyAuthorizer()
auth.add_anonymous(SD, perm="elradfmwMT")
FTPHandler.authorizer = auth
ftp = FTPServer(("127.0.0.1", 0), FTPHandler)
threading.Thread(target=ftp.serve_forever, daemon=True).start()
data = os.urandom(300000)
with n3ds.N3DS("127.0.0.1", ftp.address[1]) as dev:
    seen = []
    dev.put_stream("/roms/big.bin", io.BytesIO(data), len(data), seen.append)
    check("a big file is streamed onto the SD card, with progress", open(os.path.join(SD, "roms", "big.bin"), "rb").read() == data and seen and seen[-1] == len(data))
    out, seen = io.BytesIO(), []
    dev.get_stream("/roms/big.bin", out, seen.append)
    check("  and streamed back", out.getvalue() == data and seen[-1] == len(data))
    check("part of a file, from an offset (reading headers without the whole ROM)", dev.read("/roms/big.bin", 1000, 64) == data[1000:1064])
    check("  a file that isn't there reads as nothing", dev.read("/roms/none.bin", 0, 10) is None)
ftp.close_all()
a, b = socket.socketpair()
heard = []


def module_side():
    f = b.makefile("rb")
    heard.append(f.readline().decode().strip())
    b.sendall(b"OK\n")


threading.Thread(target=module_side, daemon=True).start()
sess = n3ds.ModuleSession(a, "HELLO RC3DS 9 0004000000055d00 1")
sess.sdel("0004000000055d00", "sd", "/extra.bin")
check("the module: deleting a file from a game's save", heard == ["SDEL 0004000000055d00 sd /extra.bin"]
      and sess.version == 9 and sess.running_title == "0004000000055d00" and sess.woke)
a.close(), b.close()

# ---------------------------------------------------------------- the 3DS bridge restarting itself after an update
print("3DS bridge updates")
os.environ.update(RC3DS_STATE=os.path.join(ROOT, "st.json"), RC3DS_LOG=os.path.join(ROOT, "log.txt"), RC3DS_DASHBOARD="",
                  RC3DS_STATE_COPIES="")   # no NAS copy (never the real NAS)
import threeds_bridge   # noqa: E402
started = []
threeds_bridge.time.sleep = lambda s: None
real_popen = subprocess.Popen
subprocess.Popen = lambda args, **k: started.append(args)
try:
    stamp = [os.path.getmtime(f) for f in (threeds_bridge.__file__, os.path.join(os.path.dirname(threeds_bridge.__file__), "n3ds.py"),
                                         os.path.join(os.path.dirname(threeds_bridge.__file__), "threeds_saves.py")) if os.path.exists(f)]
    threeds_bridge.restart_if_updated(stamp)
    check("nothing changed on disk: it keeps running", started == [])
    try:
        threeds_bridge.restart_if_updated([0])
        exited = False
    except SystemExit:
        exited = True
    check("its script changed: it starts the new version and exits", exited and started and started[0][-1] == os.path.abspath(threeds_bridge.__file__))
finally:
    subprocess.Popen = real_popen

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

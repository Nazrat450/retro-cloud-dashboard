"""Box art that goes with a ROM to the phone (Daijisho) and the Knulli handheld (Knulli). Offline: libretro-thumbnails is
stood in for, and the test checks the dashboard asks it for the right file names.

    python tests/test_boxart.py
"""
import importlib.util
import io
import os
import urllib.error
import urllib.parse
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="rc-boxart-test-")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)   # its dashboard/data lives in ROOT/data, never the repo's
server.BOXART_DIR = os.path.join(ROOT, "boxart")
server.DATA = ROOT
server.sgdb_key = lambda: ""   # libretro-thumbnails only here

# libretro-thumbnails, stood in for: it has these covers, named exactly like the No-Intro / Redump file names
THUMBS = {("Nintendo_-_Game_Boy_Advance", "Advance Wars (Europe) (En,Fr,De,Es)"),
          ("Nintendo_-_GameCube", "Kirby Air Ride (USA)")}
REQUESTED = []


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def fake_urlopen(req, timeout=None):
    url = getattr(req, "full_url", req)
    REQUESTED.append(url)
    parts = urllib.parse.urlparse(url).path.split("/")
    if url.startswith("https://raw.githubusercontent.com/libretro-thumbnails/") and len(parts) >= 6 and \
            (parts[2], urllib.parse.unquote(parts[-1])[:-4]) in THUMBS:
        return _Reply(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


server.urllib.request.urlopen = fake_urlopen

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


print("Knulli gamelist")
existing = '<?xml version="1.0"?>\n<gameList>\n\t<game><path>./Other.gba</path><name>Other</name><desc>keep me</desc></game>\n</gameList>\n'
out = server.knulli_gamelist(existing, "Advance Wars (Europe).gba", "Advance Wars", "./media/images/Advance Wars (Europe).png")
root = ET.fromstring(out)
games = {g.findtext("path"): g for g in root.findall("game")}
check("the sent game gets an entry pointing at its image", games["./Advance Wars (Europe).gba"].findtext("image") == "./media/images/Advance Wars (Europe).png")
check("  other games' entries are left exactly as they were", games["./Other.gba"].findtext("desc") == "keep me")
again = server.knulli_gamelist(out, "Advance Wars (Europe).gba", "Advance Wars", "./media/images/Advance Wars (Europe).png")
check("  sending it again doesn't add a second entry", len(ET.fromstring(again).findall("game")) == 2)
check("  an empty or missing gamelist starts a new one", ET.fromstring(server.knulli_gamelist("", "A.gba", "A", "./media/images/A.png")).find("game") is not None)

print("Finding box art")
aw = {"system": "gba", "file": "Advance Wars (Europe) (En,Fr,De,Es).gba", "official": "Advance Wars (Europe) (En,Fr,De,Es)", "key": "gba:advance-wars", "name": "Advance Wars"}
a = server.boxart_for(aw)
check("an official game's box art comes from libretro-thumbnails by its No-Intro name", a and open(a, "rb").read(4) == b"\x89PNG")
check("  and is cached for next time", server.boxart_for(aw) == a)
hack = {"system": "gba", "file": "Pokemon Totally Made Up Hack.gba", "key": "gba:x", "name": "Pokemon Totally Made Up Hack"}
check("a game with no box art anywhere gets none (nothing wrong is sent)", server.boxart_for(hack) is None)
gc = {"system": "gc", "file": "Kirby Air Ride (USA).ciso", "key": "gc:kirby", "name": "Kirby Air Ride"}
check("a disc game is found by its Redump file name", server.boxart_for(gc) is not None)

print("Sending it with the game")


class FakeLink:
    def __init__(self, files=None):
        self.files = dict(files or {})

    def send(self, src, dest, size, progress=None):
        self.files[dest] = open(src, "rb").read()

    def fetch(self, src, dest, progress=None):
        if src not in self.files:
            raise IOError("no such file")
        open(dest, "wb").write(self.files[src])


server.library_items = lambda force=False: [dict(aw, id="gba/Advance Wars (Europe) (En,Fr,De,Es).gba")]
phone = FakeLink()
job = {"id": "j1", "item": "gba/Advance Wars (Europe) (En,Fr,De,Es).gba", "dest": "/storage/emulated/0/ROMs/GBA/Advance Wars (Europe) (En,Fr,De,Es).gba"}
server.push_boxart(phone, job, {"via": "adb"})
check("phone (Daijisho): art goes to <rom folder>/art/<rom name>.png", "/storage/emulated/0/ROMs/GBA/art/Advance Wars (Europe) (En,Fr,De,Es).png" in phone.files)
rg = FakeLink({"/roms/gba/gamelist.xml": existing.encode()})
server.push_boxart(rg, dict(job, dest="/roms/gba/Advance Wars (Europe) (En,Fr,De,Es).gba"), {"via": "samba"})
gl = ET.fromstring(rg.files["/roms/gba/gamelist.xml"].decode())
check("Knulli handheld (Knulli): art goes to media/images and gamelist.xml names it",
      "/roms/gba/media/images/Advance Wars (Europe) (En,Fr,De,Es).png" in rg.files
      and any(g.findtext("image") == "./media/images/Advance Wars (Europe) (En,Fr,De,Es).png" for g in gl.findall("game"))
      and any(g.findtext("desc") == "keep me" for g in gl.findall("game")))
check("  the handheld's old gamelist is kept on the hub too", os.listdir(os.path.join(ROOT, "gamelist-backups")))

print("Filling in missing box art")


class ListLink(FakeLink):
    def list_dir(self, path):
        return {k[len(path) + 1:] for k in self.files if k.startswith(path + "/") and "/" not in k[len(path) + 1:]}


st = os.path.join(ROOT, "phone-state.json")
server.save_json(st, {"device": {"sd": [
    {"path": "/ROMs/GBA/Advance Wars (Europe) (En,Fr,De,Es).gba", "size": 1, "system": "gba"},
    {"path": "/ROMs/GBA/Has Art Already.gba", "size": 1, "system": "gba"},
    {"path": "/ROMs/GBA/readme.txt", "size": 1, "system": "gba"}]}})
server.library_items = lambda force=False: [dict(aw, id="gba/aw"), {"id": "gba/h", "system": "gba", "file": "Has Art Already.gba", "key": "gba:has", "name": "Has"}]
server.HERE = ROOT
ph = ListLink({"/ROMs/GBA/art/Has Art Already.png": b"old"})
saves = []
res = server.art_fill(ph, {"id": "f1", "device": "PHONE"}, {"via": "adb", "state": st}, lambda **kw: saves.append(kw))
check("games without a cover get one; ones that have one are left alone; non-games are skipped",
      res == {"checked": 2, "added": 1, "noArt": 0} and "/ROMs/GBA/art/Advance Wars (Europe) (En,Fr,De,Es).png" in ph.files
      and ph.files["/ROMs/GBA/art/Has Art Already.png"] == b"old")
rgl = ListLink({"/ROMs/GBA/gamelist.xml": existing.encode()})
server.art_fill(rgl, {"id": "f2", "device": "HANDHELD"}, {"via": "samba", "state": st}, lambda **kw: None)
names = {g.findtext("path") for g in ET.fromstring(rgl.files["/ROMs/GBA/gamelist.xml"].decode()).findall("game")}
check("  on the Knulli handheld, media/images gets the covers and gamelist.xml their entries",
      "/ROMs/GBA/media/images/Advance Wars (Europe) (En,Fr,De,Es).png" in rgl.files and "./Advance Wars (Europe) (En,Fr,De,Es).gba" in names)

print("Add to Steam, ticked when sending to your PC")
queued = []
server.new_job = lambda kind, device, **f: queued.append(dict(f, kind=kind, device=device)) or dict(f, id="steam1", kind=kind)
server.lib_cfg = lambda: {"devices": {"PC": {"via": "ssh", "systems": {"gba": "F:/GBA LIBRARY"}}}}
server.transfers_dir = lambda: ROOT
server.CFG.local = {}
server.library_items = lambda force=False: [dict(aw, id="gba/Advance Wars (Europe) (En,Fr,De,Es).gba")]
src = os.path.join(ROOT, "aw.gba")
open(src, "wb").write(b"rom")
for ticked in (True, False):
    queued.clear()
    sj = {"id": "send1" if ticked else "send2", "kind": "send", "device": "PC", "item": "gba/Advance Wars (Europe) (En,Fr,De,Es).gba",
          "system": "gba", "name": "Advance Wars", "src": src, "dest": "F:/GBA LIBRARY/Advance Wars (Europe) (En,Fr,De,Es).gba", "size": 3, "steam": ticked}
    server.run_link_job(FakeLink(), sj, {})
    if ticked:
        st_job = next((q for q in queued if q["kind"] == "steam"), None)
        check("once the game is on the PC, a Steam job is queued for that file (shortcut, SteamGridDB art, collection)",
              st_job and st_job["rom"] == sj["dest"] and st_job["action"] == "add" and st_job["folder"] == "F:/GBA LIBRARY"
              and st_job["gkey"] == aw["key"] and sj.get("steamJob") == "steam1")
    else:
        check("  not ticked: no Steam job", not any(q["kind"] == "steam" for q in queued))

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

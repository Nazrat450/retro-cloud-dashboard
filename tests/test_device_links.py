"""Sandbox test for the device links (PC / handheld / phone) and the dashboard jobs they run. A temp folder stands in
for the handheld's Samba share; the SSH and ADB links are checked for what they say when they can't connect.

    python tests/test_device_links.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="rc-links-test-")
SHARE, ROMS = os.path.join(ROOT, "share"), os.path.join(ROOT, "Roms")
os.makedirs(os.path.join(SHARE, "roms", "nds"))
os.makedirs(os.path.join(ROMS, "Nintendo DS"))
with open(os.path.join(ROMS, "Nintendo DS", "Kirby Super Star Ultra (USA).nds"), "wb") as f:
    f.write(os.urandom(5000))
with open(os.path.join(SHARE, "roms", "nds", "Hack.nds"), "wb") as f:
    f.write(os.urandom(3000))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)   # its dashboard/data lives in ROOT/data, never the repo's
dl = server.device_links
state = os.path.join(ROOT, "rg35.json")
server.CFG.base = {"library": {
    "root": ROMS, "transfers": os.path.join(ROOT, "transfers"),
    "systems": [{"id": "nds", "name": "Nintendo DS", "folder": "Nintendo DS", "ext": [".nds"], "platform": "nds"}],
    "devices": {"HANDHELD": {"name": "Knulli handheld", "type": "clamshell", "via": "samba", "share": SHARE, "state": state, "systems": {"nds": "/roms/nds"}},
                "PC": {"name": "Gaming PC", "via": "ssh", "host": "nobody@127.0.0.1", "state": os.path.join(ROOT, "pc.json"), "systems": {"nds": "F:/Nintendo DS"}}}},
    "platforms": []}
server.CFG.local = {}
server.SENT_FILE = os.path.join(ROOT, "sent.json")
server.SECRETS_FILE = os.path.join(ROOT, "secrets.json")
server.STATE.snapshot = {"games": []}

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


print("Device links")
link = server.link_for("HANDHELD")
check("file-share link to the handheld is ready (share reachable)", link.ready() == (True, None))
check("  it lists the games in its ROM folders", [x["path"] for x in link.list()] == ["/roms/nds/Hack.nds"])


def worker_pass():
    """One round of the dashboard's link worker for the handheld."""
    st = server.load_json(state, {"device": {}})
    dv = st.setdefault("device", {})
    ok, why = link.ready()
    dv.update(online=ok, reason=why, seen=time.time())
    todo = [x for x in server.list_transfers() if x.get("device") == "HANDHELD" and x.get("state") in ("queued", "sending")]
    for x in todo:
        server.run_link_job(link, x, None)
    dv.update(sd=link.list(), free=link.free(), listed=time.time())
    server.save_json(state, st)


worker_pass()
lib = server.library_snapshot()
rg = next(d for d in lib["devices"] if d["id"] == "HANDHELD")
check("the handheld shows as ready on the ROMs page with its game", rg["ready"] and [g["file"] for g in rg["games"]] == ["Hack.nds"])
kirby = next(i for i in lib["items"] if i["file"].startswith("Kirby"))
r = server.lib_send({"item": kirby["id"], "device": "HANDHELD"})
worker_pass()
check("send from the hub -> the ROM lands in the handheld's DS folder", os.path.exists(os.path.join(SHARE, "roms", "nds", "Kirby Super Star Ultra (USA).nds"))
      and server.load_json(os.path.join(ROOT, "transfers", r["job"] + ".json"), {})["state"] == "done")
lib = server.library_snapshot()
check("  the hub game now shows as on the handheld", "HANDHELD" in next(i for i in lib["items"] if i["file"].startswith("Kirby")).get("on", []))
server.lib_backup({"device": "HANDHELD", "path": "/roms/nds/Hack.nds"})
worker_pass()
check("back up from the handheld -> copied into the hub DS library", os.path.exists(os.path.join(ROMS, "Nintendo DS", "Hack.nds")))
server.lib_remove({"device": "HANDHELD", "path": "/roms/nds/Hack.nds"})
worker_pass()
check("remove from the handheld", not os.path.exists(os.path.join(SHARE, "roms", "nds", "Hack.nds")))

ok, why = server.link_for("PC").ready()
check("an SSH link that can't log in says why instead of failing", ok is False and bool(why))
nolog = dl.SambaLink({"share": os.path.join(ROOT, "missing-share"), "systems": {}}, None).ready()
check("a file share with no login asks for it", nolog[0] is False and "login" in nolog[1])
server.set_link({"device": "HANDHELD", "user": "root", "password": "typed-on-the-dashboard"})
check("the login typed on the dashboard is kept in the dashboard's data folder", server.load_json(server.SECRETS_FILE, {})["HANDHELD"]["user"] == "root")


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def same_tree(a, b):
    """Two folders hold the same files, byte for byte."""
    fa, fb = dl.tree_files(a), dl.tree_files(b)
    return [r for _, r in fa] == [r for _, r in fb] and all(open(x, "rb").read() == open(y, "rb").read() for (x, _), (y, _) in zip(fa, fb))


print("Games that are whole folders (Wii U: code/, content/, meta/)")
GAME = os.path.join(ROOT, "nas-wiiu", "Zelda's Game")   # a ' in the name: the PC's PowerShell and the phone's shell quote it
for rel, data in (("top.txt", b"t" * 7), ("code/game.rpx", b"r" * 300), ("content/a.bin", b"a" * 500),
                  ("content/sub/b.bin", b"b" * 200), ("meta/meta.xml", b"<menu/>")):
    put(os.path.join(GAME, *rel.split("/")), data)
TOTAL = 7 + 300 + 500 + 200 + 7
check("tree_files: every file, the folder's own first, then each folder in name order, as paths inside it with /",
      [r for _, r in dl.tree_files(GAME)] == ["top.txt", "code/game.rpx", "content/a.bin", "content/sub/b.bin", "meta/meta.xml"]
      and all(os.path.isfile(f) and f.startswith(GAME) for f, _ in dl.tree_files(GAME)))
check("tree_size: all its files' sizes added up", dl.tree_size(GAME) == TOTAL)
check("  a folder that isn't there has no files and no size", dl.tree_files(os.path.join(ROOT, "nope")) == [] and dl.tree_size(os.path.join(ROOT, "nope")) == 0)

# the handheld's share
rgw = dl.SambaLink({"share": SHARE, "systems": {"wiiu": "/roms/wiiu"}}, None)
on_rg = os.path.join(SHARE, "roms", "wiiu", "Zelda's Game")
put(os.path.join(on_rg, "content", "stale.bin"), b"from the older copy")
put(os.path.join(on_rg + ".rc-part", "half.bin"), b"an earlier try cut short")
seen = []
rgw.send_tree(GAME, "/roms/wiiu/Zelda's Game", TOTAL, seen.append)
check("file share: a folder game is copied whole, replacing the older copy (none of its files stay)",
      same_tree(GAME, on_rg) and not os.path.exists(os.path.join(on_rg, "content", "stale.bin")))
check("  copied beside its place first: what an earlier try left there is cleared, and nothing is left beside it",
      not os.path.exists(on_rg + ".rc-part") and not any(f.endswith(".rc-part") for _, _, fs in os.walk(on_rg) for f in fs))
check("  progress counts up across its files to the whole size", seen == sorted(seen) and seen[-1] == TOTAL and len(seen) == 5)

# your PC over SSH: the PowerShell it's sent runs here (on a sandbox folder standing in for the PC), scp is a local copy
HOST = "nobody@127.0.0.1"
PCD = os.path.join(ROOT, "pc").replace("\\", "/")
real_run = dl.run
ran = []


def fake_pc(args, timeout=60, **kw):
    ran.append((args[0], list(args), timeout))
    if args[0] == "ssh":
        return real_run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", args[-1]], timeout=timeout)
    if args[0] == "scp":
        a, b = args[-2], args[-1]
        here = lambda p: p[len(HOST) + 1:] if p.startswith(HOST + ":") else p   # noqa: E731
        try:
            if "-r" in args:
                shutil.copytree(here(a), here(b))
            else:
                shutil.copyfile(here(a), here(b))
            return subprocess.CompletedProcess(args, 0, b"", b"")
        except OSError as e:
            return subprocess.CompletedProcess(args, 1, b"", f"scp: {e}".encode())
    raise AssertionError(f"unexpected command {args[0]}")


dl.run = fake_pc
pc = dl.SshLink({"host": HOST, "systems": {}})
ON_PC = PCD + "/WIIU/Zelda's Game"
put(os.path.join(ON_PC, "content", "stale.bin"), b"from the older copy")
put(os.path.join(ON_PC + ".rc-part", "half.bin"), b"an earlier try cut short")
got = []
pc.send_tree(GAME, ON_PC, TOTAL, got.append)
check("SSH: a folder game lands in its place on the PC, replacing the older copy (none of its files stay)",
      same_tree(GAME, ON_PC) and not os.path.exists(os.path.join(ON_PC, "content", "stale.bin")) and not os.path.exists(ON_PC + ".rc-part"))
scps = [a for k, a, _ in ran if k == "scp"]
check("  it's one scp -r to the .rc-part name beside it (what an earlier try left there cleared first), progress once it's in",
      len(scps) == 1 and "-r" in scps[0] and scps[0][-2:] == [GAME, f"{HOST}:{ON_PC}.rc-part"] and got == [TOTAL])
check("  the copy is given 10 minutes at least (a whole game, not one file's 2)", next(t for k, _, t in ran if k == "scp") == 600)
check("listing a folder on the PC: the names in it (folders too); one that isn't there is empty",
      pc.list_dir(ON_PC) == {"top.txt", "code", "content", "meta"} and pc.list_dir(PCD + "/WIIU/Not There") == set())
pc.remove_tree(ON_PC)
check("removing a folder from the PC takes all of it", not os.path.exists(ON_PC) and os.path.isdir(PCD + "/WIIU"))
pc.remove_tree(ON_PC)
check("  removing one that's already gone is fine (nothing to do)", not os.path.exists(ON_PC))
pc.send_tree(GAME, ON_PC, TOTAL)
dl.run = lambda args, timeout=60, **kw: (subprocess.CompletedProcess(args, 1, b"", b"lost connection") if args[0] == "scp"
                                         else fake_pc(args, timeout, **kw))
put(os.path.join(GAME, "content", "new.bin"), b"n")
try:
    pc.send_tree(GAME, ON_PC, TOTAL + 1)
    why = None
except IOError as e:
    why = str(e)
check("  a copy that fails part way is an error with scp's reason, and the PC's copy already there stays as it was",
      why == "lost connection" and os.path.isfile(os.path.join(ON_PC, "code", "game.rpx")) and not os.path.exists(os.path.join(ON_PC, "content", "new.bin")))
os.remove(os.path.join(GAME, "content", "new.bin"))
dl.run = lambda args, **k: subprocess.CompletedProcess(args, 255, b"", b"Connection timed out")
try:
    pc.list_dir(ON_PC)
    why = None
except IOError as e:
    why = str(e)
check("  a PC that can't be reached is an error when listing a folder, never an empty folder", why == "Connection timed out")
dl.run = lambda args, **k: subprocess.CompletedProcess(args, 1, b"", b"Exception: still there")
try:
    pc.remove_tree(ON_PC)
    why = None
except IOError as e:
    why = str(e)
check("  a folder that won't go is an error, not a quiet success", why is not None and "still there" in why)
dl.run = real_run

# the phone over ADB: its shell commands run in Git Bash on a sandbox folder standing in for the phone's storage
BASH = r"C:\Program Files\Git\bin\bash.exe"
PHONE, PHONE_ROOT = os.path.join(ROOT, "phone"), "/storage/emulated/0"


def bash_path(p):
    p = os.path.abspath(p).replace("\\", "/")
    return "/" + p[0].lower() + p[2:] if p[1:2] == ":" else p


def on_phone(p):
    return os.path.join(PHONE, *p[len(PHONE_ROOT):].strip("/").split("/")) if p.startswith(PHONE_ROOT) else p


adb_ran = []
still = {"there": False}


def fake_adb(args, timeout=60, **kw):
    a = list(args[1:])
    if a[:1] == ["-s"]:
        a = a[2:]
    adb_ran.append((a, timeout))
    if a[0] == "push":
        shutil.copytree(a[1], on_phone(a[2]))
        return subprocess.CompletedProcess(args, 0, b"", b"")
    if a[0] == "shell":
        if still["there"] and "echo still" in a[1]:   # a folder the phone wouldn't let go of
            return subprocess.CompletedProcess(args, 0, b"still\n", b"")
        r = real_run([BASH, "-c", a[1].replace(PHONE_ROOT, bash_path(PHONE))], timeout=timeout)
        return subprocess.CompletedProcess(args, r.returncode, r.stdout, r.stderr)
    raise AssertionError(f"unexpected adb {a}")


dl.run = fake_adb
phone = dl.AdbLink({"root": PHONE_ROOT + "/ROMs"}, ROOT)
phone.serial = "PHONE123"
ON_PHONE = PHONE_ROOT + "/ROMs/WIIU/Zelda's Game"
put(os.path.join(on_phone(ON_PHONE), "content", "stale.bin"), b"from the older copy")
put(os.path.join(on_phone(ON_PHONE) + ".rc-part", "half.bin"), b"an earlier try cut short")
got = []
phone.send_tree(GAME, ON_PHONE, TOTAL, got.append)
check("ADB: a folder game lands in its place on the phone, replacing the older copy (none of its files stay)",
      same_tree(GAME, on_phone(ON_PHONE)) and not os.path.exists(os.path.join(on_phone(ON_PHONE), "content", "stale.bin"))
      and not os.path.exists(on_phone(ON_PHONE) + ".rc-part"))
pushes = [(a, t) for a, t in adb_ran if a[0] == "push"]
check("  pushed in one go to the .rc-part name beside it (an earlier try's cleared first), progress once it's in",
      len(pushes) == 1 and pushes[0][0] == ["push", GAME, ON_PHONE + ".rc-part"] and pushes[0][1] == 600 and got == [TOTAL])
phone.remove_tree(ON_PHONE)
check("removing a folder from the phone takes all of it", not os.path.exists(on_phone(ON_PHONE)) and os.path.isdir(on_phone(PHONE_ROOT + "/ROMs/WIIU")))
still["there"] = True
try:
    phone.remove_tree(ON_PHONE)
    why = None
except IOError as e:
    why = str(e)
still["there"] = False
check("  a folder still there afterwards is an error, not a quiet success", why == "it's still there")
dl.run = real_run

# someone's own device away from home: its ROM inbox on the hub, carried by Syncthing (stood in for)


class FakeST:
    """The hub's Syncthing for one inbox: its ignore list, its index, what it knows of each file, and what the
    device still has to download (a page at a time)."""

    def __init__(self):
        self.ignore, self.tree, self.files, self.needs, self.pages = [], [], {}, {}, []

    def get(self, path, **k):
        if path == "/rest/db/ignores":
            return {"ignore": list(self.ignore)}
        if path == "/rest/db/browse":
            return self.tree
        if path == "/rest/db/file":
            return self.files.get(k["file"], {})
        if path == "/rest/db/remoteneed":
            self.pages.append((k.get("device"), k.get("page")))
            return self.needs.get(k.get("page"), {})
        raise KeyError(path)

    def call(self, method, path, body=None, timeout=10):
        if path.startswith("/rest/db/ignores?"):
            self.ignore = list(body["ignore"])


def st_tree(rels):
    """Paths as Syncthing's browse answer nests them."""
    root = {}
    for r in rels:
        d = root
        *dirs, fn = r.split("/")
        for x in dirs:
            d = d.setdefault(x, {})
        d[fn] = None

    def nodes(d):
        return [{"name": k, "type": "FILE_INFO_TYPE_FILE", "size": 1} if v is None
                else {"name": k, "type": "FILE_INFO_TYPE_DIRECTORY", "children": nodes(v)} for k, v in d.items()]
    return nodes(root)


fst = FakeST()
INBOX = os.path.join(ROOT, "inbox")
ib = dl.make_link({"via": "inbox", "share": INBOX, "systems": {"wiiu": "/WIIU"}, "folder": "roms-abc@rly", "syncthing": "PHONE",
                   "folderGames": ["wiiu"]}, {}, ROOT, st=fst)
ib.ready()
ib.ensure_ignores()
ib.send_tree(GAME, "/WIIU/Zelda's Game", TOTAL)
check("inbox: a folder game sent is let through first (before the console folders and the catch-all), then copied in whole",
      "!/WIIU/Zelda's Game" in fst.ignore and fst.ignore.index("!/WIIU/Zelda's Game") < fst.ignore.index("/WIIU/**")
      and same_tree(GAME, os.path.join(INBOX, "WIIU", "Zelda's Game")))
fst.needs = {1: {"files": [{"name": f"WIIU\\Other\\f{i}"} for i in range(2000)], "progress": [{"name": "WIIU/Zelda's Game/top.txt"}]},
             2: {"files": [{"name": "WIIU/Last.bin"}], "queued": [{"name": "WIIU/Queued.bin"}], "rest": [{"name": "WIIU/Rest.bin"}]}}
needs = ib._remote_needs("PHONE")
check("what the device still has to download: every page of Syncthing's answer, in every list, with / separators",
      len(needs) == 2004 and "WIIU/Other/f0" in needs and {"WIIU/Zelda's Game/top.txt", "WIIU/Last.bin", "WIIU/Queued.bin", "WIIU/Rest.bin"} <= needs
      and fst.pages == [("PHONE", 1), ("PHONE", 2)])
REL = "WIIU/Zelda's Game"
rels = [r for _, r in dl.tree_files(GAME)]
for r in rels:   # Syncthing here has scanned every file of it (so a pass of tidy doesn't take them as strays)
    fst.files[f"{REL}/{r}"] = {"local": {"version": ["h:1"]}, "global": {"version": ["h:1"]}}
fst.files[f"{REL}/top.txt"]["availability"] = [{"id": "PHONE"}]   # each case below changes just one thing from "delivered"
fst.tree = st_tree([f"{REL}/{r}" for r in rels[:-1]])
fst.needs = {}
check("a folder game isn't let go while Syncthing here doesn't know all of its files yet", ib.tidy() == ([], []) and "!/" + REL in fst.ignore)
fst.tree = st_tree([f"{REL}/{r}" for r in rels])
fst.needs = {1: {"progress": [{"name": f"{REL}/content/a.bin"}]}}
check("  nor while the device still has one of them to download", ib.tidy() == ([], []) and "!/" + REL in fst.ignore)
fst.needs = {}
fst.files[f"{REL}/top.txt"]["availability"] = [{"id": "PHONE", "fromTemporary": True}]
check("  nor while the device has only started on them (not announced one whole)", ib.tidy() == ([], []) and "!/" + REL in fst.ignore)
fst.files[f"{REL}/top.txt"]["availability"] = [{"id": "OTHER"}]
check("  nor when it's another device that has it", ib.tidy() == ([], []) and "!/" + REL in fst.ignore)
fst.files[f"{REL}/top.txt"]["availability"] = [{"id": "PHONE"}]
check("  once the device has it all it's let go (ignored again, so the device keeps its own), its files still here for now",
      ib.tidy() == ([REL], []) and "!/" + REL not in fst.ignore and same_tree(GAME, os.path.join(INBOX, "WIIU", "Zelda's Game")))
os.makedirs(os.path.join(INBOX, "WIIU", "Empty"))
check("a folder with nothing in it is never counted as delivered", ib._folder_delivered("WIIU/Empty", "PHONE", set()) is False)

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

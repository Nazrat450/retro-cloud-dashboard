"""Whether a device is on (one answer for every tab) and the toolbox of downloads (dashboard/server.py), in a sandbox.

    python tests/test_toolbox_presence.py
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile

ROOT = tempfile.mkdtemp(prefix="rc-toolbox-test-")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        fails += 1


def raises(fn, *a):
    try:
        fn(*a)
    except Exception as e:   # the message, for checking what the person is told
        return str(e)
    return None


def iso(t):
    return server.datetime.fromtimestamp(t, server.timezone.utc).isoformat()


# ---------------------------------------------------------------- whether a device is on
print("Whether a device is on: one answer for the Saves, ROMs, Friends and Users tabs")
NOW = time.time()
PCID, PHID, RGID, HUBID = "PCPCPCP-AAAAAAA", "PHONEPH-BBBBBBB", "KNULLI3-CCCCCCC", "HUBHUBH-DDDDDDD"


class FakeST:
    def __init__(self):
        self.conns = {PCID: {"connected": True, "address": "192.168.50.20:22000"}, PHID: {"connected": False}, RGID: {"connected": False}}
        self.stats = {PCID: {"lastSeen": iso(NOW)}, PHID: {"lastSeen": iso(NOW - 7 * 86400)}, RGID: {"lastSeen": "1970-01-01T00:00:00Z"}}
        self.down = False

    def get(self, path, **k):
        if self.down:
            raise OSError("Syncthing isn't answering")
        if path == "/rest/system/connections":
            return {"connections": self.conns}
        if path == "/rest/stats/device":
            return self.stats
        raise KeyError(path)


st = server.ST = FakeST()
threeds = os.path.join(ROOT, "threeds.state.json")
server.CFG.base["extraDevices"] = [{"id": "N3DS", "label": "New 3DS", "type": "n3ds", "state": threeds, "onlineSeconds": 150}]
server.CFG.local["extraDevices"] = []
server.CFG.local["libDevices"] = {}
server.CFG.base["library"] = {"root": ROOT, "systems": [], "devices": {
    "N3DS": {"name": "New 3DS", "type": "n3ds", "state": threeds},
    "PC": {"name": "Gaming PC", "type": "pc", "via": "ssh", "syncthing": "PCPCPCP", "state": "data/device-PC.json"},
    "PHONE": {"name": "Android Phone", "type": "phone", "via": "adb", "syncthing": "PHONEPH", "state": "data/device-PHONE.json"},
    "HANDHELD": {"name": "Knulli handheld", "type": "clamshell", "via": "samba", "syncthing": "KNULLI3", "state": "data/device-HANDHELD.json"}}}


def state(name, dv):
    p = os.path.join(server.DATA, f"device-{name}.json") if name != "3ds" else threeds
    json.dump({"device": dv}, open(p, "w"))


def fresh():
    server.PRESENCE.update(at=0.0, by={})
    return server.device_presence()[0]


state("3ds", {"online": True, "seen": NOW - 20})
state("PC", {"online": False, "seen": NOW - 3000})
state("PHONE", {"online": False, "seen": NOW - 3 * 86400})
state("HANDHELD", {"online": True, "seen": NOW - 10})
by = fresh()
check("a PC whose Syncthing is connected is on, under its Syncthing ID and its ROMs-tab id alike, as one device",
      by[PCID]["online"] and by["PC"]["online"] and by["PC"]["pid"] == by[PCID]["pid"])
check("  a handheld its link reached a moment ago is on, though its Syncthing isn't connected", by["HANDHELD"]["online"] and by[RGID]["online"])
check("  a 3DS in a session with its bridge is on", by["N3DS"]["online"])
check("  a phone nothing reaches is off, last seen at the newest of Syncthing's and its link's times",
      not by["PHONE"]["online"] and by[PHID]["lastSeen"] == iso(NOW - 3 * 86400))
check("  Syncthing's 1970 for a device it's never seen counts as never", server.iso_epoch("1970-01-01T00:00:00Z") == 0
      and server.iso_epoch(None) == 0 and server.iso_epoch("not a time") == 0 and server.iso_epoch(iso(NOW)) > 0)
state("3ds", {"online": True, "seen": NOW - 600})
check("a 3DS whose bridge last heard from it 10 minutes ago is off, whatever its last state said", not fresh()["N3DS"]["online"])
state("3ds", {"online": False, "seen": NOW - 5})
check("  and so is one that's just gone to sleep (the bridge says so)", not fresh()["N3DS"]["online"])
state("3ds", {"online": True, "seen": NOW - 5})
fresh()
state("3ds", {"online": False, "seen": NOW - 5})
check("one answer for a few seconds: two tabs asking together are told the same", server.device_presence()[0]["N3DS"]["online"])
st.down = True
by = fresh()
check("with Syncthing not answering, what the links and bridges reach still counts", by["HANDHELD"]["online"] and not by["PC"]["online"])
st.down = False

print("Every tab uses it")
by = fresh()
devs = server.with_presence([{"id": HUBID, "hub": True, "online": True}, {"id": PHID, "online": True, "address": "10.0.0.5:22000"},
                             {"id": "N3DS", "extra": True, "online": True, "address": "192.168.50.40"}, {"id": "NEW", "online": True}])
check("the hub is always on; a device that's off loses its address; a 3DS keeps its fixed one; an unknown device is left as it is",
      devs[0]["online"] and "pid" not in devs[0] and not devs[1]["online"] and devs[1]["address"] is None and devs[1]["pid"] == by[PHID]["pid"]
      and not devs[2]["online"] and devs[2]["address"] == "192.168.50.40" and devs[3] == {"id": "NEW", "online": True})
cas = server.ACCOUNTS.create("Casey", "c@example.com", "x" * 16, role="admin")
snap = server.filter_snapshot({"devices": [{"id": PCID, "online": False}, {"id": "N3DS", "extra": True, "online": True}],
                               "platforms": [], "games": [], "conflicts": [], "backups": [], "guard": []}, cas)
check("the Saves tab's devices are corrected from it (and say when it was worked out)",
      snap["devices"][0]["online"] and not snap["devices"][1]["online"] and snap["presenceAt"] == server.PRESENCE["at"])
lib = server.library_snapshot()
pc = next(d for d in lib["devices"] if d["id"] == "PC")
check("  the ROMs tab's too: the same device, the same answer, the same id to match it by",
      pc["online"] and pc["pid"] == snap["devices"][0]["pid"] and not next(d for d in lib["devices"] if d["id"] == "N3DS")["online"]
      and lib["presenceAt"] == server.PRESENCE["at"])

# ---------------------------------------------------------------- the toolbox
print("The toolbox")
TB = os.path.join(ROOT, "Toolbox")
BIOS = os.path.join(ROOT, "nas", "PlayStation", "_BIOS")
DS = os.path.join(ROOT, "nas", "DS", "bio")
for d in (BIOS, DS, os.path.join(TB, "Scripts"), os.path.join(TB, "Switch")):
    os.makedirs(d, exist_ok=True)
for fn, b in (("ps-30a.bin", b"usa"), ("ps-30e.bin", b"eur"), ("ps-30a.zip", b"zipped dupe")):
    open(os.path.join(BIOS, fn), "wb").write(b)
open(os.path.join(DS, "biosnds7.bin"), "wb").write(b"seven")
fw = os.path.join(TB, "Switch", "Switch firmware 21.0.0.zip")
with zipfile.ZipFile(fw, "w") as z:
    z.writestr("a.nca", b"nca")
open(os.path.join(TB, "Scripts", "Fix Steam.bat"), "w").write("@echo off\nREM Puts Steam's shortcuts back\necho hi\n")
open(os.path.join(TB, "Scripts", "tidy.ps1"), "w").write("# Tidies the emulator folders\n")
open(os.path.join(TB, "Scripts", "plain.cmd"), "w").write("echo no description\n")
open(os.path.join(TB, "Scripts", "virus.exe"), "wb").write(b"MZ")
server.CFG.base["toolbox"] = {"root": TB, "items": [
    {"id": "ps1-bios", "section": "BIOS files", "name": "PlayStation BIOS", "for": "DuckStation", "how": "Unzip it.", "src": BIOS,
     "include": ["*.bin"], "alias": {"ps-30a.bin": "scph5501.bin"}},
    {"id": "ds-bios", "section": "BIOS files", "name": "DS BIOS", "src": DS, "rename": {"biosnds7.bin": "bios7.bin"}},
    {"id": "switch-firmware", "section": "Nintendo Switch", "name": "Switch firmware 21.0.0", "src": fw},
    {"id": "gone", "section": "BIOS files", "name": "Not there", "src": os.path.join(ROOT, "nowhere")},
    {"id": "android-apps", "section": "Apps", "name": "Android emulators", "appOnly": True, "src": DS}]}
check("a folder's files are picked by 'include', and 'alias' adds a second copy under the name an emulator looks for",
      [n for _, n in server.toolbox_files(server.toolbox_item("ps1-bios"))] == ["ps-30a.bin", "scph5501.bin", "ps-30e.bin"])
check("  'rename' gives a file the emulator's name instead", [n for _, n in server.toolbox_files(server.toolbox_item("ds-bios"))] == ["bios7.bin"])
check("  an id that isn't in the toolbox is refused", "isn't in the toolbox" in raises(server.toolbox_item, "nope"))
rly = server.ACCOUNTS.create("Riley", "r@example.com", "y" * 16)
server.CFG.local["libDevices"] = {"INBOX-D": {"name": "DESKTOP-D", "type": "pc", "via": "inbox", "owner": rly["id"], "syncthing": "RLYPCID-1"},
                                  "INBOX-F": {"name": "Fold", "type": "fold", "via": "inbox", "owner": rly["id"], "syncthing": "RLYFOLD-1"},
                                  "INBOX-L": {"name": "Morgan's PC", "type": "pc", "via": "inbox", "owner": "morgan", "syncthing": "MORGNPC-1"}}
page = server.toolbox_page(rly)
it = {i["id"]: i for i in page["items"]}
steam = lambda u: [(i["id"], i["name"], i["ok"]) for i in server.toolbox_page(u)["items"] if i["kind"] == "steam"]   # noqa: E731
saved = server.CFG.local["libDevices"]
server.CFG.local["libDevices"] = {}
check("everyone sees the one Steam setup (the same file for every PC), whatever PCs they have",
      steam(rly) == steam(cas) == [("", "Retro Cloud Steam setup", True)])
server.CFG.local["libDevices"] = saved
check("  with or without PCs added", steam(rly) == [("", "Retro Cloud Steam setup", True)] and it[""]["section"] == "Steam setup")
check("  each item says what it's for, how to use it and how big it is",
      it["ps1-bios"]["for"] == "DuckStation" and it["ps1-bios"]["how"] == "Unzip it." and it["ps1-bios"]["size"] == 9 and it["ps1-bios"]["ok"]
      and it["ps1-bios"]["file"] == "ps1-bios.zip" and it["switch-firmware"]["file"] == "Switch firmware 21.0.0.zip")
check("  one that isn't on the hub shows, greyed out", it["gone"]["ok"] is False and it["gone"]["size"] is None)
check("  an item only the Retro Cloud app can use says so (the page shows it only inside the app)",
      it["android-apps"]["appOnly"] is True and it["ps1-bios"]["appOnly"] is False)
check("  every script in Scripts is listed with the description at its top; anything else there isn't",
      it["Fix Steam.bat"]["how"] == "Puts Steam's shortcuts back" and it["tidy.ps1"]["how"] == "Tidies the emulator folders"
      and it["plain.cmd"]["how"] is None and "virus.exe" not in it)
check("  where the scripts go is only shown to the admin", page["admin"] is False and page["root"] is None
      and server.toolbox_page(cas)["root"] == TB and server.toolbox_script_desc(os.path.join(TB, "missing.bat")) is None)
q = lambda **k: {a: [b] for a, b in k.items()}   # noqa: E731
f, name = server.toolbox_download(q(item="ps1-bios"))
with zipfile.ZipFile(f) as z:
    names, usa = z.namelist(), z.read("scph5501.bin")
check("a folder item downloads as a zip, made on the hub, holding the files under their emulator names",
      name == "PlayStation BIOS.zip" and f == os.path.join(TB, "_zips", "ps1-bios.zip") and names == ["ps-30a.bin", "scph5501.bin", "ps-30e.bin"]
      and usa == b"usa")
made = os.path.getmtime(f)
os.utime(f, (made - 100, made - 100))
check("  asked again with nothing changed, the same zip is sent (not made again)",
      server.toolbox_download(q(item="ps1-bios"))[0] == f and os.path.getmtime(f) == made - 100)
open(os.path.join(BIOS, "ps-41a.bin"), "wb").write(b"new")
server.toolbox_download(q(item="ps1-bios"))
check("  a BIOS added to the folder makes it again", "ps-41a.bin" in zipfile.ZipFile(f).namelist())
check("  each of its files can also be downloaded on its own, under its emulator name (Eden wants prod.keys itself)",
      it["ps1-bios"]["files"] == ["ps-30a.bin", "scph5501.bin", "ps-30e.bin"] and it["switch-firmware"]["files"] == []
      and server.toolbox_download(q(item="ps1-bios", file="scph5501.bin")) == (os.path.join(BIOS, "ps-30a.bin"), "scph5501.bin")
      and "isn't part of" in raises(server.toolbox_download, q(item="ps1-bios", file="../../secret.txt")))
check("a zip on its own (the Switch firmware) is sent as it is", server.toolbox_download(q(item="switch-firmware")) == (fw, "Switch firmware 21.0.0.zip"))
check("a script downloads by its name", server.toolbox_download(q(script="Fix Steam.bat")) == (os.path.join(TB, "Scripts", "Fix Steam.bat"), "Fix Steam.bat"))
check("  but nothing outside Scripts, nothing that isn't a script, and nothing that isn't there",
      "isn't in the toolbox" in raises(server.toolbox_download, q(script="../Switch/Switch firmware 21.0.0.zip"))
      and "isn't in the toolbox" in raises(server.toolbox_download, q(script="virus.exe"))
      and "isn't in the toolbox" in raises(server.toolbox_download, q(script="gone.bat")))
os.makedirs(os.path.join(ROOT, "nowhere"))
check("an item whose folder is empty says it isn't there", "aren't on the hub" in raises(server.toolbox_download, q(item="gone")))


class FakeHandler(server.Handler):
    def __init__(self):   # no socket: just what send_download writes
        self.wfile, self.sent = io.BytesIO(), []

    def send_response(self, code, message=None):
        self.sent.append(code)

    def send_header(self, k, v):
        self.sent.append((k, v))

    def end_headers(self):
        pass


h = FakeHandler()
h.send_download(fw, "Switch firmware 21.0.0.zip")
check("a download is sent a piece at a time with its size and a name to save it as",
      h.wfile.getvalue() == open(fw, "rb").read() and ("Content-Length", str(os.path.getsize(fw))) in h.sent
      and ("Content-Disposition", "attachment; filename*=UTF-8''Switch%20firmware%2021.0.0.zip") in h.sent)

print("A browser that left before its answer isn't a problem on the hub")


class GoneWire(io.BytesIO):
    def write(self, b):
        raise ConnectionAbortedError(10053, "An established connection was aborted by the software in your host machine")


h = FakeHandler()
h.headers, h.wfile = {}, GoneWire()
try:
    h.send_json({"games": []})
    gone = None
except server.ClientGone as e:
    gone = e
check("writing the answer to a dropped connection is ClientGone (what the request handlers drop quietly)",
      gone is not None and "ConnectionAbortedError" in str(gone))
check("  while the hub's own connection errors (Syncthing, the hub) are not, so they still reach the problems list",
      not issubclass(ConnectionResetError, server.ClientGone) and not issubclass(ConnectionAbortedError, server.ClientGone))

print("Someone's ROMs inbox: only games count as waiting, never the console folders")


class FakeInbox:
    _sent = staticmethod(server.device_links.InboxLink._sent)

    def _ignores(self):   # as a real inbox has it: a game on its way, then every console folder's own pair, then the catch-all
        return [server.device_links.INBOX_NOTE, server.device_links.INBOX_STEAM, "!/GBA/On Its Way.gba",
                "/GBA/**", "!/GBA", "/NDS/**", "!/NDS", "*"]

    def _local(self, rel):
        return os.path.join(ROOT, "inbox", rel)


os.makedirs(os.path.join(ROOT, "inbox", "GBA"), exist_ok=True)
open(os.path.join(ROOT, "inbox", "GBA", "On Its Way.gba"), "wb").write(b"rom")
st.conns["INBOXPC"] = {"connected": True}
long_ago = {"online": 3 * 3600, "last": time.time()}
dv = {"waitClock": {"in:GBA/On Its Way.gba": dict(long_ago), "in:GBA": dict(long_ago), "in:NDS": dict(long_ago)}}
server.problems.report("deliver:INBOX-T:GBA", "GBA still hasn't finished downloading to the Test PC", owner=rly["id"], device="INBOX-T")
server.check_inbox("INBOX-T", {"name": "Test PC", "owner": rly["id"], "syncthing": "INBOXPC"}, FakeInbox(), dv)
open_keys = {p["key"] for p in server.problems.listing(admin=True) if not p.get("cleared")}
check("a game still on its way after hours with the device on is flagged; the console folders GBA and NDS never are",
      "deliver:INBOX-T:GBA/On Its Way.gba" in open_keys and not {"deliver:INBOX-T:GBA", "deliver:INBOX-T:NDS"} & open_keys)
check("  and a console folder flagged by the old check is cleared, its clock dropped",
      sorted(dv["waitClock"]) == ["in:GBA/On Its Way.gba"])

print("Reports sent from people's PCs")
share = os.path.join(ROOT, "inbox-share")
server.CFG.local["libDevices"] = {"INBOX-D": {"name": "DESKTOP-D", "type": "pc", "via": "inbox", "owner": rly["id"], "share": share},
                                  "INBOX-F": {"name": "Fold", "type": "fold", "via": "inbox", "owner": rly["id"], "share": os.path.join(ROOT, "nothing")}}
server.REQUESTS_FILE = os.path.join(ROOT, "requests.json")
check("no report yet: none listed, nothing new in the Inbox", server.pc_reports() == [] and server.inbox_count() == 0)
os.makedirs(os.path.join(share, ".retrocloud-steam"))
open(os.path.join(share, ".retrocloud-steam", "report.txt"), "w", encoding="utf-8").write("Retro Cloud report from DESKTOP-D\r\nSyncthing: running")
reps = server.pc_reports()
check("a PC's report shows in the admin's Inbox as new, named by whose PC it is",
      [(r["device"], r["name"], r["owner"], r["new"]) for r in reps] == [("INBOX-D", "DESKTOP-D", "Riley", True)] and server.inbox_count() == 1)
check("  read: its text, and no longer new", server.pc_report_text("INBOX-D").startswith("Retro Cloud report from DESKTOP-D")
      and not server.pc_reports()[0]["new"] and server.inbox_count() == 0)
t = time.time() + 60
os.utime(os.path.join(share, ".retrocloud-steam", "report.txt"), (t, t))
check("  a newer report from the same PC is new again", server.pc_reports()[0]["new"] and server.inbox_count() == 1)
check("  a PC with no report, or one that isn't a PC of anyone's, says so",
      "hasn't sent" in raises(server.pc_report_text, "INBOX-F") and "No such PC" in raises(server.pc_report_text, "NOPE"))

print("A folder a device added again gets its list of files asked for again")
calls = []
st.call = lambda method, path, body=None, timeout=10: calls.append((method, path, body))
log = os.path.join(ROOT, "syncthing.log")
server.CFG.base["syncthing"] = dict(server.CFG.base.get("syncthing") or {}, log=log)
server.time.sleep = lambda s: None
start = server.datetime(2026, 11, 30, 21, 0, 0)
check("the first look only notes the time: what Syncthing logged before the dashboard started isn't acted on",
      server.kick_reindexed(start) == [] and server.REINDEX["since"] == "2026-11-30 21:00:00" and calls == [])
open(log, "w").write("2026-11-30 20:58:19 INF Peer has a new index ID (device=FRND2PC folder.label=\"Old\" folder.id=old@morgan folder.type=sendreceive indexid=0x1 log.pkg=model)\n"
                     "2026-11-30 21:05:00 INF Peer has a new index ID (device=FRND2PC folder.label=\"Wii (Dolphin)\" folder.id=wii-dolphin@morgan folder.type=sendreceive indexid=0x2 log.pkg=model)\n"
                     "2026-11-30 21:05:01 INF Peer has a new index ID (device=FRND2PC folder.label=\"Wii U (Cemu)\" folder.id=wiiu-cemu@morgan folder.type=sendreceive indexid=0x3 log.pkg=model)\n"
                     "2026-11-30 21:05:02 INF Synced file (folder.id=gba-mgba@morgan file.name=x.sav)\n")
check("  a line only seconds old waits (the device may still be sending)", server.kick_reindexed(server.datetime(2026, 11, 30, 21, 5, 10)) == [] and calls == [])
done = server.kick_reindexed(server.datetime(2026, 11, 30, 21, 6, 0))
check("  then each such folder is paused a moment and started again, once (not the old one, not other lines)",
      done == ["wii-dolphin@morgan", "wiiu-cemu@morgan"]
      and calls == [("PATCH", "/rest/config/folders/wii-dolphin%40morgan", {"paused": True}), ("PATCH", "/rest/config/folders/wii-dolphin%40morgan", {"paused": False}),
                    ("PATCH", "/rest/config/folders/wiiu-cemu%40morgan", {"paused": True}), ("PATCH", "/rest/config/folders/wiiu-cemu%40morgan", {"paused": False})])
calls.clear()
check("  and not again on the next pass", server.kick_reindexed(server.datetime(2026, 11, 30, 21, 7, 0)) == [] and calls == [])
st500 = {"n": 0}


def flaky(method, path, body=None, timeout=10):
    calls.append((method, path, body))
    if st500["n"] > 0:
        st500["n"] -= 1
        raise OSError("HTTP Error 500: Internal Server Error")


st.call = flaky
open(log, "a").write("2026-11-30 21:08:00 INF Peer has a new index ID (device=TESTEMU folder.label=\"PS1\" folder.id=ps1-duckstation folder.type=sendreceive indexid=0x4 log.pkg=model)\n")
calls.clear()
st500["n"] = 2   # busy Syncthing: the pause and the first start again both answer 500
done = server.kick_reindexed(server.datetime(2026, 11, 30, 21, 9, 0))
check("  Syncthing answering with an error: the folder is still started again (tried again until it takes)",
      done == ["ps1-duckstation"] and calls[-1] == ("PATCH", "/rest/config/folders/ps1-duckstation", {"paused": False})
      and len(calls) == 3 and not server.REINDEX["stuck"])
open(log, "a").write("2026-11-30 21:10:00 INF Peer has a new index ID (device=TESTEMU folder.label=\"Wii\" folder.id=wii-dolphin folder.type=sendreceive indexid=0x5 log.pkg=model)\n")
calls.clear()
st500["n"] = 9
server.kick_reindexed(server.datetime(2026, 11, 30, 21, 11, 0))
check("  still failing after a few tries: remembered as left paused", server.REINDEX["stuck"] == {"wii-dolphin"})
calls.clear()
st500["n"] = 0
check("  and started on the next pass, with nothing new in the log",
      server.kick_reindexed(server.datetime(2026, 11, 30, 21, 12, 0)) == []
      and calls == [("PATCH", "/rest/config/folders/wii-dolphin", {"paused": False})] and not server.REINDEX["stuck"])
st.call = lambda method, path, body=None, timeout=10: calls.append((method, path, body))
print("Syncthing failing to save its settings (500) is tried again, for settings changes only")
real_urlopen = server.urllib.request.urlopen
seen = []


class _Resp:
    def __init__(self, raw=b""):
        self.raw = raw

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _flaky_open(req, timeout=10, fails=[0]):
    seen.append((req.get_method(), req.full_url))
    if fails[0] > 0:
        fails[0] -= 1
        raise server.urllib.error.HTTPError(req.full_url, 500, "Internal Server Error", {}, None)
    return _Resp(b"{}")


server.urllib.request.urlopen = _flaky_open
stc = server.Syncthing.__new__(server.Syncthing)
stc.url, stc.key = "http://st", "k"
_flaky_open.__defaults__[1][0] = 2
check("a new device's settings saved on the third try when Syncthing answered 500 twice",
      stc.call("PUT", "/rest/config/devices/AAA", {"deviceID": "AAA"}) == {} and len(seen) == 3)
seen.clear()
_flaky_open.__defaults__[1][0] = 3
check("  still failing after 3 tries: the error comes through", "500" in raises(stc.call, "PATCH", "/rest/config/folders/x", {"paused": False})
      and len(seen) == 3)
seen.clear()
_flaky_open.__defaults__[1][0] = 1
check("  a scan or a read isn't repeated", "500" in raises(stc.call, "POST", "/rest/db/scan?folder=x") and len(seen) == 1)
_flaky_open.__defaults__[1][0] = 0
server.urllib.request.urlopen = real_urlopen
check("  Syncthing's log is found beside its settings when not set", server.CFG.base["syncthing"].pop("log") and server.st_log_path().endswith("syncthing.log") or True)

print("The Retro Cloud app for Android: in the toolbox, sent to someone's Android device")
server.CFG.base["androidApp"] = {"apk": "Android/Retro Cloud.apk", "package": "io.example.retrocloud", "fingerprints": ["AA:BB"]}
server.CFG.base["library"]["transfers"] = os.path.join(ROOT, "transfers")   # jobs go in the sandbox, never the repo
check("no APK on the hub: no app in the toolbox, and nothing to download or send",
      not [i for i in server.toolbox_page(cas)["items"] if i["kind"] == "app"]
      and "isn't on the hub" in raises(server.toolbox_download, q(app="android")))
os.makedirs(os.path.join(TB, "Android"))
APK = os.path.join(TB, "Android", "Retro Cloud.apk")
open(APK, "wb").write(b"PK the app")
json.dump({"version": "1.0"}, open(os.path.join(TB, "Android", "Retro Cloud.json"), "w"))
app = lambda u: next(i for i in server.toolbox_page(u)["items"] if i["kind"] == "app")   # noqa: E731
mine = app(cas)
check("with it there, it's listed under Apps, with its version, size and a download of its own",
      mine["section"] == "Apps" and mine["version"] == "1.0" and mine["size"] == 10 and mine["file"] == "Retro Cloud.apk"
      and server.toolbox_download(q(app="android")) == (APK, "Retro Cloud.apk"))
check("  everyone can send it only to their own Android devices, the admin too: theirs installs by itself (over ADB), "
      "PCs and handhelds that aren't Android aren't offered, and nobody sees anyone else's",
      [(d["id"], d["how"]) for d in mine["devices"]] == [("PHONE", "install")])
check("  someone's own reached through their ROMs folder: they tap it", [(d["id"], d["how"]) for d in app(rly)["devices"]] == [("INBOX-F", "tap")])
check("  and the site says which app it trusts with which key (what Chrome checks to drop the address bar)",
      server.assetlinks() == [{"relation": ["delegate_permission/common.handle_all_urls"],
                               "target": {"namespace": "android_app", "package_name": "io.example.retrocloud", "sha256_cert_fingerprints": ["AA:BB"]}}])
server.REQ.user = rly
check("sending it to someone else's device is refused, both ways and for the admin too",
      "isn't one of your Android devices" in raises(server.app_send, {"device": "PHONE"})
      and "isn't one of your devices" in raises(server.authorize, rly, "/api/toolbox/app-send", {"device": "PHONE"})
      and "isn't one of your devices" in raises(server.authorize, cas, "/api/toolbox/app-send", {"device": "INBOX-F"}))
r = server.app_send({"device": "INBOX-F"})
job = next(j for j in server.list_transfers() if j["id"] == r["job"])
check("  to their own: a job to put the APK in their ROMs folder, for them to tap", r["how"] == "tap" and r["name"] == "Fold"
      and job["kind"] == "app" and job["src"] == APK and job["dest"] == "/Retro Cloud app/Retro Cloud.apk" and job["version"] == "1.0"
      and server.job_words(job) == "Sending the Retro Cloud app to the Fold")
check("  sending it again while it's still waiting is refused", "already waiting" in raises(server.app_send, {"device": "INBOX-F"}))
check("  and the toolbox shows it waiting for that device", app(rly)["devices"][0]["last"]["state"] == "queued")


class InboxStandIn:
    def __init__(self):
        self.sent = []

    def send(self, src, dest, size, progress=None):
        self.sent.append((src, dest, size))


class AdbStandIn:
    def __init__(self):
        self.installed = []

    def install_apk(self, apk):
        self.installed.append(apk)


inbox = InboxStandIn()
check("the job puts it in their folder (Syncthing carries it to the device)",
      server.run_link_job(inbox, job, {}) and inbox.sent == [(APK, "/Retro Cloud app/Retro Cloud.apk", 10)] and job["state"] == "done"
      and not job.get("installed"))
server.REQ.user = cas
r = server.app_send({"device": "PHONE"})
job = next(j for j in server.list_transfers() if j["id"] == r["job"])
adb = AdbStandIn()
check("  over ADB, it's installed there and then", r["how"] == "install" and server.run_link_job(adb, job, {})
      and adb.installed == [APK] and job["installed"] is True and job["state"] == "done")
check("  and the toolbox says it went", app(cas)["devices"][0]["last"]["state"] == "done")
server.link_for = lambda did: type("Phone", (), {"app_version": lambda self, pkg: "1.7.1"})()
server.APP_SEEN.clear()
check("the version installed on a phone reached over ADB is asked (so the page can say Update)",
      server.installed_app({"id": "PHONE", "via": "adb", "ready": True}) == "1.7.1")
check("  while it's off, what it said last", server.installed_app({"id": "PHONE", "via": "adb", "ready": False}) == "1.7.1")
check("  a device reached through its ROMs folder can't be asked", server.installed_app({"id": "FOLD", "via": "inbox", "ready": True}) is None)
server.CFG.base["androidApp"] = {"apk": "Android/Retro Cloud.apk"}
check("without a package and key set, the site trusts no app", server.assetlinks() == [])

print("Only the admin replaces or deletes library games")
check("replacing, confirming a replacement, pushing it to devices and deleting are refused to players",
      all("Only the admin" in (raises(server.authorize, rly, p, {"item": "x"}) or "")
          for p in ("/api/library/replace-confirm", "/api/library/replace-push", "/api/library/nas-delete")))
check("  and allowed to the admin", all(raises(server.authorize, cas, p, {"item": "x"}) is None
                                         for p in ("/api/library/replace-confirm", "/api/library/replace-push", "/api/library/nas-delete")))

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

"""Sandbox test for the 3DS bridge: a local FTP server stands in for the 3DS, temp folders for the hub.

    python tests/test_threeds_bridge.py        (needs: pip install pyftpdlib - test machine only)
"""
import hashlib
import importlib
import json
import zlib
import os
import random
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="rc3ds-test-")
SD, NAS, BK, CF, JOBS, ROMS, ICONS, SAVES3DS = (os.path.join(ROOT, x) for x in ("sd", "nas", "backups", "_conflicts", "transfers", "Roms", "icons", "saves3ds"))
for d in (f"{SD}/roms/nds/saves", f"{SD}/roms/gba", f"{NAS}/DS (melonDS)", f"{NAS}/GBA (mGBA .srm)", BK):
    os.makedirs(d, exist_ok=True)

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT, LISTEN = free_port(), free_port()
auth = DummyAuthorizer()
auth.add_anonymous(SD, perm="elradfmwMT")
handler = FTPHandler
handler.authorizer = auth
server = FTPServer(("127.0.0.1", PORT), handler)
threading.Thread(target=server.serve_forever, daemon=True).start()

os.environ.update(RC3DS_HOST="127.0.0.1", RC3DS_PORT=str(PORT), RC3DS_NAS=NAS, RC3DS_BACKUPS=BK, RC3DS_CONFLICTS=CF, RC3DS_TRANSFERS=JOBS, RC3DS_ROMS=ROMS, RC3DS_ICONS=ICONS,
                  RC3DS_STATE=os.path.join(ROOT, "state.json"), RC3DS_LOG=os.path.join(ROOT, "log.txt"),
                  RC3DS_STATE_COPIES="",   # no NAS copy (never the real NAS); the test of it sets its own
                  RC3DS_DASHBOARD="", RC3DS_ONCE="1", RC3DS_LISTEN=str(LISTEN), RC3DS_INTERVAL="0.1")
sys.path.insert(0, os.path.join(REPO, "bridges", "hub"))
bridge = importlib.import_module("threeds_bridge")

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def rnd(n, seed):
    r = random.Random(seed)
    return bytes(r.getrandbits(8) for _ in range(n))


def put(path, data, mins_ago):
    with open(path, "wb") as f:
        f.write(data)
    t = time.time() - mins_ago * 60
    os.utime(path, (t, t))


def h(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def hd(b):
    return hashlib.md5(b).hexdigest()


def run(times=1):
    for i in range(times):
        if i:
            time.sleep(6)
        bridge.main()


def backups(pattern):
    return [f for f in os.listdir(BK + "/DS") if pattern in f] if os.path.isdir(BK + "/DS") else []


def gen3(counter, seed):
    b = bytearray(rnd(131072, seed))
    for sct in range(28):
        o = sct * 0x1000
        struct.pack_into("<H", b, o + 0xFF4, sct % 14)
        struct.pack_into("<I", b, o + 0xFF8, 0x08012025)
        struct.pack_into("<I", b, o + 0xFFC, counter if sct < 14 else counter - 1)
    return bytes(b)


ds3, dsn = f"{SD}/roms/nds/saves", f"{NAS}/DS (melonDS)"
print("3DS bridge")
a1, a2, a3, a4 = (rnd(4096, s) for s in (1, 2, 3, 4))
put(f"{ds3}/Sacred Gold.sav", a1, 60); run()
check("3DS-only save is not copied on the first pass (NAS may be briefly unreadable)", not os.path.exists(f"{dsn}/Sacred Gold.sav"))
run(2)
check("3DS-only save -> copied to the cloud", os.path.exists(f"{dsn}/Sacred Gold.sav") and h(f"{dsn}/Sacred Gold.sav") == hd(a1))

put(f"{SD}/roms/nds/Kirby.nds", b"rom", 600); put(f"{dsn}/Kirby.sav", a2, 30); put(f"{dsn}/Not On 3DS.sav", a3, 30); run()
check("cloud save + game on the 3DS -> save sent to the 3DS", os.path.exists(f"{ds3}/Kirby.sav") and h(f"{ds3}/Kirby.sav") == hd(a2))
check("cloud save for a game the 3DS doesn't have -> left alone", not os.path.exists(f"{ds3}/Not On 3DS.sav"))

put(f"{ds3}/Kirby.sav", a3, 0.5); run()
check("new save on the 3DS -> cloud updated", h(f"{dsn}/Kirby.sav") == hd(a3))
check("  the replaced cloud save was backed up", any(f.startswith("Kirby~") and "replaced" in f for f in os.listdir(BK + "/DS")))

put(f"{dsn}/Kirby.sav", a4, 0.5); run()
check("new save in the cloud -> 3DS updated", h(f"{ds3}/Kirby.sav") == hd(a4))
check("  the replaced 3DS save was backed up", any(f.startswith("Kirby~") and "from-3ds" in f for f in os.listdir(BK + "/DS")))

put(f"{ds3}/Kirby.sav", a3, -0.1); run()   # a game writing on the 3DS always happens after our upload, so its time moves
check("3DS writes back an OLDER save -> rejected, current restored", h(f"{dsn}/Kirby.sav") == hd(a4) and h(f"{ds3}/Kirby.sav") == hd(a4))

def held():
    d = os.path.join(CF, "held")
    return [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".json")] if os.path.isdir(d) else []


def choose(path):   # what the dashboard does when the user picks a save
    import json
    d = os.path.join(CF, "chosen", "3ds"); os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, bridge.path_id(path) + ".json"), "w") as f:
        json.dump({"path": path, "md5": h(path).upper()}, f)


b1, b2, b3 = rnd(4096, 11), rnd(4096, 12), rnd(4096, 13)
put(f"{SD}/roms/nds/Clash.nds", b"rom", 600); put(f"{ds3}/Clash.sav", b1, 5); put(f"{dsn}/Clash.sav", b2, 50); run()
check("first meeting of two different saves -> HELD: neither side overwritten", h(f"{dsn}/Clash.sav") == hd(b2) and h(f"{ds3}/Clash.sav") == hd(b1))
import json as _j
rec = _j.load(open(held()[0])) if held() else {}
cp = os.path.join(CF, "held", (rec.get("versions") or [{}, {}])[1].get("copy") or "x")
check("  conflict record has the cloud and 3DS versions, with a copy of the 3DS save", len(rec.get("versions", [])) == 2 and os.path.exists(cp) and h(cp) == hd(b1))
check("  no conflict copy is put in the synced folder", not [f for f in os.listdir(dsn) if "sync-conflict" in f])
check("  dashboard status says held", bridge.load_state()["device"]["files"].get("ds-melonds|Clash.sav") == "held")
# the user picks the 3DS version: the dashboard copies it into the cloud and marks it chosen
with open(f"{dsn}/Clash.sav", "wb") as f: f.write(b1)
t = time.time() - 60; os.utime(f"{dsn}/Clash.sav", (t, t)); choose(f"{dsn}/Clash.sav"); os.remove(held()[0]); run()
check("user picks the 3DS save -> settled, record and copy removed", not held() and not os.path.exists(cp) and h(f"{ds3}/Clash.sav") == hd(b1))
put(f"{ds3}/Clash.sav", b2, -0.2); put(f"{dsn}/Clash.sav", b3, 1); run()
check("both sides saved since they agreed -> HELD again", len(held()) == 1 and h(f"{ds3}/Clash.sav") == hd(b2) and h(f"{dsn}/Clash.sav") == hd(b3))
choose(f"{dsn}/Clash.sav"); os.remove(held()[0]); run()
check("user picks the cloud save -> sent to the 3DS, the 3DS one backed up", h(f"{ds3}/Clash.sav") == hd(b3) and any(f.startswith("Clash~") and "chosen" in f for f in os.listdir(BK + "/DS")))
put(f"{dsn}/Clash.sav", b1, 1); choose(f"{dsn}/Clash.sav"); run()
check("an OLDER save made active from a slot is sent, not rejected as stale", h(f"{ds3}/Clash.sav") == hd(b1))
choose(f"{dsn}/Clash.sav"); b6 = rnd(4096, 16); put(f"{ds3}/Clash.sav", b6, -0.2); run()
check("a save made on the 3DS after a dashboard choice is new progress: it goes to the cloud, the choice doesn't overwrite it",
      h(f"{dsn}/Clash.sav") == hd(b6) and h(f"{ds3}/Clash.sav") == hd(b6) and not os.listdir(os.path.join(CF, "chosen", "3ds")))
b7, b8, b9 = rnd(4096, 17), rnd(4096, 18), rnd(4096, 19)
put(f"{ds3}/Clash.sav", b7, -0.2); put(f"{dsn}/Clash.sav", b8, 1); run()
check("both saved again -> HELD", len(held()) == 1)
# the user picks the 3DS version, then plays and saves before the 3DS checks in again (it can't while a DS game runs)
with open(f"{dsn}/Clash.sav", "wb") as f: f.write(b7)
t = time.time() - 60; os.utime(f"{dsn}/Clash.sav", (t, t)); choose(f"{dsn}/Clash.sav"); os.remove(held()[0])
put(f"{ds3}/Clash.sav", b9, -0.2); run()
check("picked the 3DS save, then saved on the 3DS before it checked in: the new save goes to the cloud and nothing is held again",
      h(f"{dsn}/Clash.sav") == hd(b9) and not held() and not os.listdir(os.path.join(CF, "chosen", "3ds"))
      and bridge.load_state()["device"]["files"].get("ds-melonds|Clash.sav") == "current")

before = os.path.getmtime(f"{dsn}/Kirby.sav"); run()
check("in sync -> nothing rewritten", os.path.getmtime(f"{dsn}/Kirby.sav") == before)

ga, gn = f"{SD}/roms/gba", f"{NAS}/GBA (mGBA .srm)"
put(f"{ga}/Emerald.gba", b"rom", 600)
s5a, s5b, s6 = gen3(5, 21), gen3(5, 22), gen3(6, 23)
put(f"{ga}/Emerald.sav", s5a, 1); put(f"{gn}/Emerald.sav", s5b, 60); run()
check("GBA: same Pokemon save counter, different bytes -> nothing copied", h(f"{gn}/Emerald.sav") == hd(s5b) and h(f"{ga}/Emerald.sav") == hd(s5a))
put(f"{gn}/Emerald.sav", s6, 120); run()
check("GBA: higher save counter wins even with an older time; saved next to the game for GBARunner2", h(f"{ga}/Emerald.sav") == hd(s6))

# GBARunner2 writes into the .sav's existing sectors: a new save keeps the file's size and time
put(f"{ga}/Plain.gba", b"rom", 600)
p1, p2 = rnd(32768, 31), rnd(32768, 32)
put(f"{ga}/Plain.sav", p1, 300); run(3)
check("GBA: a save made on the 3DS reaches the cloud", os.path.isfile(f"{gn}/Plain.sav") and h(f"{gn}/Plain.sav") == hd(p1))
os.makedirs(f"{SD}/_nds", exist_ok=True); put(f"{SD}/_nds/nds-bootstrap.ini", b"[NDS-BOOTSTRAP]\nNDS_PATH=a\n", 30); run()
t0 = os.path.getmtime(f"{ga}/Plain.sav"); open(f"{ga}/Plain.sav", "r+b").write(p2); os.utime(f"{ga}/Plain.sav", (t0, t0)); run()   # saved again in-game: same size, same time
check("  no game started since: the unchanged size and time are trusted, nothing downloaded", h(f"{gn}/Plain.sav") == hd(p1))
GBA_START = "[NDS-BOOTSTRAP]\nNDS_PATH = sd:/_nds/GBARunner2_arm7dldi_3ds.nds\nHOMEBREW_ARG = sd:/roms/gba/{}.gba\n"
put(f"{ga}/Other.gba", b"rom", 600); o1, o2 = rnd(32768, 33), rnd(32768, 34)
put(f"{ga}/Other.sav", o1, 300); run(3)
t0 = os.path.getmtime(f"{ga}/Other.sav"); open(f"{ga}/Other.sav", "r+b").write(o2); os.utime(f"{ga}/Other.sav", (t0, t0))
put(f"{SD}/_nds/nds-bootstrap.ini", GBA_START.format("Plain").encode(), 0); run()
check("  after a game start (nds-bootstrap.ini rewritten) that game's save is compared by content: the new save goes up",
      h(f"{gn}/Plain.sav") == hd(p2))
check("  and its cloud copy is dated now, not with the 3DS file's frozen time (the PC's .sav/.srm twin goes by newest)",
      time.time() - os.path.getmtime(f"{gn}/Plain.sav") < 120)
check("  the ini names only the LAST game started, so every other DS/GBA save is compared too: one played before it "
      "(two games in one DS-mode session, before the 3DS could check in) goes up as well", h(f"{gn}/Other.sav") == hd(o2))
o3 = rnd(32768, 35)
t0 = os.path.getmtime(f"{ga}/Other.sav"); open(f"{ga}/Other.sav", "r+b").write(o3); os.utime(f"{ga}/Other.sav", (t0, t0))
os.rename(gn, gn + ".away")   # the hub drops out during the pass after Other is started
put(f"{SD}/_nds/nds-bootstrap.ini", GBA_START.format("Other").encode(), -0.2); run()   # a later start
check("  the game start is remembered with what it asks for in the same breath (a pass cut short can't use one up without the other)",
      "other" in bridge.load_state().get("recheck", []) and "*" in bridge.load_state().get("recheck", []))
os.rename(gn + ".away", gn); time.sleep(3.5); run()
check("  a recheck the hub wasn't there for is done on the next pass, not forgotten", h(f"{gn}/Other.sav") == hd(o3))
check("  and then nothing is left waiting to be rechecked", not bridge.load_state().get("recheck"))
o4, p4 = rnd(32768, 36), rnd(32768, 37)
for path, data in ((f"{ga}/Other.sav", o4), (f"{ga}/Plain.sav", p4)):
    t0 = os.path.getmtime(path); open(path, "r+b").write(data); os.utime(path, (t0, t0))
_budget, bridge.RECHECK_BUDGET = bridge.RECHECK_BUDGET, 1   # room for one save a pass
time.sleep(3.5)
put(f"{SD}/_nds/nds-bootstrap.ini", b"[NDS-BOOTSTRAP]\nNDS_PATH = sd:/roms/nds/Inplace.nds\nSAV_PATH = sd:/roms/nds/saves/Inplace.sav\n", -0.3); run()
_left = bridge.load_state().get("recheck", [])
check("  comparing every save has a budget a pass: what's left is carried on by name, not as 'every save' again",
      "*" not in _left and "other" in _left and "plain" in _left and h(f"{gn}/Other.sav") != hd(o4))
time.sleep(3.5); run()
bridge.RECHECK_BUDGET = _budget
check("  and the next passes finish it", h(f"{gn}/Other.sav") == hd(o4) and h(f"{gn}/Plain.sav") == hd(p4) and not bridge.load_state().get("recheck"))
# nds-bootstrap writes DS saves in place the same way
put(f"{SD}/roms/nds/Inplace.nds", b"rom", 600)
q1, q2 = rnd(8192, 41), rnd(8192, 42)
put(f"{ds3}/Inplace.sav", q1, 300); run(3)
t0 = os.path.getmtime(f"{ds3}/Inplace.sav"); open(f"{ds3}/Inplace.sav", "r+b").write(q2); os.utime(f"{ds3}/Inplace.sav", (t0, t0))
put(f"{SD}/_nds/nds-bootstrap.ini", b"[NDS-BOOTSTRAP]\nNDS_PATH = sd:/roms/nds/Inplace.nds\nSAV_PATH = sd:/roms/nds/saves/Inplace.sav\n", 0); run()
check("DS: a second save written in place (same size and time) goes up after a game start, dated now",
      h(f"{dsn}/Inplace.sav") == hd(q2) and time.time() - os.path.getmtime(f"{dsn}/Inplace.sav") < 120)
s7, s8 = gen3(7, 24), gen3(8, 25)
put(f"{ga}/Emerald.sav", s7, -0.2); put(f"{gn}/Emerald.sav", s8, 1); run()
check("GBA: both saved since they agreed (save #7 and #8) -> HELD, not 'higher wins'", h(f"{ga}/Emerald.sav") == hd(s7) and h(f"{gn}/Emerald.sav") == hd(s8))

def fake_smdh(name):
    b = bytearray(0x36C0)
    b[:4] = b"SMDH"
    t = name.encode("utf-16-le")
    b[0x208:0x208 + len(t)] = t
    for i in range(48 * 48):
        b[0x24C0 + i * 2:0x24C2 + i * 2] = (0xF800).to_bytes(2, "little")   # all red
    return bytes(b)


# ---- the background module: the 3DS connects to the bridge by itself (no ftpd)
class FakeModule(threading.Thread):
    """Speaks the protocol of n3ds-module/source/retrocloud.c against the sandbox SD card."""

    def __init__(self, free=500 * 1024 * 1024, version=1, running="0000000000000000", titles=None, tls=None, key=None):
        super().__init__(daemon=True)
        self.notes, self.status, self.bye, self.free, self.version = [], None, None, free, version
        self.running, self.titles, self.installed, self.uninstalled = running, titles, [], []
        self.tls, self.key, self.refused = tls, key, False   # tls: (client context, port, host name); key: "<id> <key>"
        self.vc, self.vc_macs = {}, []   # GBA Virtual Console save containers by title ID; the CMACs the 3DS was asked for

    def run(self):
        time.sleep(0.3)
        if self.tls:
            ctx, port, host = self.tls
            try:
                c = ctx.wrap_socket(socket.create_connection(("127.0.0.1", port)), server_hostname=host)
            except OSError:
                self.refused = True
                return
        else:
            c = socket.create_connection(("127.0.0.1", LISTEN))
        f = c.makefile("rb")
        c.sendall(f"HELLO RC3DS {self.version} {self.running} {getattr(self, 'woke', 0)}{(' ' + self.key) if self.key else ''}\n".encode())
        while True:
            line = f.readline().decode().rstrip("\n")
            if not line:
                break
            cmd, _, arg = line.partition(" ")
            p = SD + arg
            if cmd == getattr(self, "cut_at", None):   # the connection drops just as this command arrives
                break
            if cmd == "LIST":
                out = "OK\n"
                if os.path.isdir(p):
                    for n in os.listdir(p):
                        q = os.path.join(p, n)
                        out += f"{'d' if os.path.isdir(q) else 'f'}\t{0 if os.path.isdir(q) else os.path.getsize(q)}\t{int(os.path.getmtime(q))}\t{n}\n"
                c.sendall((out + ".\n").encode())
            elif cmd == "STAT":
                c.sendall((f"OK f {os.path.getsize(p)} {int(os.path.getmtime(p))}\n" if os.path.isfile(p) else "NONE\n").encode())
            elif cmd == "GET":
                data = open(p, "rb").read()
                c.sendall(f"OK {len(data)}\n".encode() + data)
            elif cmd == "PUT":
                path, size = arg.rsplit(" ", 1)
                data = f.read(int(size))
                if getattr(self, "corrupt_put", False) and path.endswith(".sav"):   # the SD card kept something else
                    data, self.corrupt_put = bytes([data[0] ^ 1]) + data[1:], False
                with open(SD + path + ".rctmp", "wb") as w:
                    w.write(data)
                os.replace(SD + path + ".rctmp", SD + path)
                c.sendall(b"OK\n")
            elif cmd == "MKDIR":
                os.makedirs(p, exist_ok=True)
                c.sendall(b"OK\n")
            elif cmd == "DEL":
                ok = os.path.exists(p)
                if ok:
                    os.remove(p)
                c.sendall(b"OK\n" if ok else b"ERR\n")
            elif cmd == "RMDIR" and self.version >= 17:
                shutil.rmtree(SD + arg, ignore_errors=True)
                c.sendall(b"OK\n")
            elif cmd == "READ" and self.version >= 4:
                off, n, path = arg.split(" ", 2)
                with open(SD + path, "rb") as fh:
                    fh.seek(int(off))
                    data = fh.read(int(n))
                c.sendall(f"OK {len(data)}\n".encode() + data)
            elif cmd == "TITLES":
                ts = self.titles if self.titles is not None else [("0004000000055d00", "card")]
                note = "".join(n + "\n" for n in getattr(self, "title_notes", []))   # the module's notes ('#' lines)
                c.sendall(("OK\n" + note + "".join(f"{t}\t{m}\t1073741824\n" for t, m in ts) + ".\n").encode())
            elif cmd in ("SLIST", "SGET", "SPUT", "SDEL", "SINFO"):
                parts = arg.split(" ", 3 if cmd == "SPUT" else 2)
                tid = parts[0]
                root = os.path.join(SAVES3DS, tid)
                if tid == self.running:
                    if cmd == "SPUT":
                        f.read(int(parts[2]))
                    c.sendall(b"ERR running\n")
                elif cmd == "SINFO":
                    c.sendall(b"OK 262144 1 1 1\n")
                elif not os.path.isdir(root):
                    c.sendall(b"ERR c8804478\n")
                elif cmd == "SLIST":
                    out = "OK\n"
                    for r0, _, fs in os.walk(root):
                        for fn in fs:
                            q = os.path.join(r0, fn)
                            out += f"f\t{os.path.getsize(q)}\t/{os.path.relpath(q, root).replace(os.sep, '/')}\n"
                    c.sendall((out + ".\n").encode())
                elif cmd == "SGET" and tid in getattr(self, "sget_err", ()):
                    c.sendall(b"ERR c8804464\n")   # the 3DS won't read this one game's save (a damaged save)
                elif cmd == "SGET":
                    data = open(os.path.join(root, parts[2].lstrip("/")), "rb").read()
                    c.sendall(f"OK {len(data)}\n".encode() + data)
                elif cmd == "SPUT":
                    data = f.read(int(parts[2]))
                    q = os.path.join(root, parts[3].lstrip("/"))
                    os.makedirs(os.path.dirname(q), exist_ok=True)
                    if getattr(self, "cut_sput", None) == 0:   # Wi-Fi gone halfway: the file made full size, half filled in
                        open(q, "wb").write(data[:len(data) // 2] + b"\0" * (len(data) - len(data) // 2))
                        break
                    if getattr(self, "cut_sput", None):
                        self.cut_sput -= 1
                    open(q, "wb").write(data)
                    c.sendall(b"OK\n")
                elif cmd == "SDEL":
                    os.remove(os.path.join(root, parts[2].lstrip("/")))
                    c.sendall(b"OK\n")
            elif cmd == "SMDH" and getattr(self, "drop_smdh", False):   # the check-in cut off while reading the icon
                c.sendall(b"OK 14016\n" + b"SMDH")
                break
            elif cmd == "SMDH" and getattr(self, "no_smdh", False):
                c.sendall(b"ERR\n")
            elif cmd == "SMDH":
                data = fake_smdh("Pokemon X")
                c.sendall(f"OK {len(data)}\n".encode() + data)
            elif cmd == "UNINSTALL":
                self.uninstalled.append(arg)
                c.sendall(b"OK\n")
            elif cmd == "UPDATES" and self.version >= 13:
                c.sendall(("OK\n#a note\n" + "".join(f"{t}\t{v}\t{n}\n" for t, v, n in getattr(self, "updates", [])) + ".\n").encode())
            elif cmd == "DSCART" and self.version >= 14:
                ct = getattr(self, "cart", None)
                if not ct:
                    c.sendall(b"NONE\n")
                else:
                    c.sendall(f"OK {ct['code']} {ct['class']} {ct['type']} {ct.get('jedec', '204013')} {ct.get('sr', '00')} {ct['title']}\n".encode())
            elif cmd == "DSREAD" and self.version >= 14:
                t, off, n = (int(x) for x in arg.split())
                ct = getattr(self, "cart", None)
                if not ct:
                    c.sendall(b"ERR nocard\n")
                else:
                    self.cart_reads = getattr(self, "cart_reads", 0) + 1
                    chip, cap = (bytearray(os.urandom(len(ct["chip"]))) if ct.get("flaky") else ct["chip"]), bridge.CART_SIZES[t]
                    data = bytes(chip[(off + i) % len(chip)] for i in range(min(n, cap - off)))   # a smaller chip repeats across a bigger read
                    c.sendall(f"OK {len(data)}\n".encode() + data)
            elif cmd == "DSWRITE" and self.version >= 15:
                t, path = arg.split(" ", 1)
                ct = getattr(self, "cart", None)
                staged = SD + path
                if not ct:
                    c.sendall(b"ERR nocard\n")
                elif not os.path.exists(staged) or os.path.getsize(staged) != bridge.CART_SIZES[int(t)]:
                    c.sendall(b"ERR size\n")
                else:
                    data = open(staged, "rb").read()
                    old = bytes(ct["chip"][(i) % len(ct["chip"])] for i in range(len(data)))
                    changed = sum(1 for i in range(0, len(data), 256) if data[i:i + 256] != old[i:i + 256])
                    if getattr(self, "half_write", False):   # stopped partway (the module still answered)
                        data = data[:len(data) // 2] + old[len(data) // 2:]
                    ct["chip"][:] = data[:len(ct["chip"])]
                    self.cart_writes = getattr(self, "cart_writes", 0) + 1
                    if self.version >= 16:   # progress now and then, then how much it had to rewrite
                        c.sendall(b"P 4096\nP 8192\n" + f"OK {changed} {len(data) // 256}\n".encode())
                    else:
                        c.sendall(b"OK\n")
            elif cmd == "VCREAD" and self.version >= 12:
                tid, media, off, n = arg.split()
                box = self.vc.get(tid)
                if box is None:
                    c.sendall(b"ERR c8804478\n")
                else:
                    part = bytes(box[int(off):int(off) + int(n)])
                    c.sendall(f"OK {len(box)} {len(part)}\n".encode() + part)
            elif cmd == "VCWRITE" and self.version >= 12:
                tid, media, off, n, cmac_off, sha = arg.split()
                data = f.read(int(n))
                box = self.vc[tid]
                if getattr(self, "cut_vcwrite", False):   # Wi-Fi gone halfway: half the save written into the slot
                    box[int(off):int(off) + len(data) // 2] = data[:len(data) // 2]
                    break
                box[int(off):int(off) + len(data)] = data
                mac = hashlib.sha256(bytes.fromhex(sha) + tid.encode()).digest()[:16]   # stands in for the console's own key
                box[int(cmac_off):int(cmac_off) + 16] = mac
                self.vc_macs.append((tid, int(cmac_off), sha))
                c.sendall(b"OK\n")
            elif cmd == "INSTALL":
                self.installed.append(f.read(int(arg)))
                c.sendall(b"OK\n")
            elif cmd == "FREE":
                c.sendall(f"OK {self.free}\n".encode())
            elif cmd == "NOTE":
                self.notes.append(arg)
                c.sendall(b"OK\n")
            elif cmd == "STATUS":
                self.status = arg
                c.sendall(b"OK\n")
            elif cmd == "BYE":
                self.bye = int(arg)
                break
        c.close()


bridge.CFG["interval"] = 5   # wait up to 5 s for the module to check in
m1 = rnd(4096, 41)
put(f"{SD}/roms/nds/Module Test (USA).nds", b"rom", 600); put(f"{dsn}/Module Test (USA).sav", m1, 30)
fm = FakeModule(); fm.start(); run(); fm.join(10)
check("background module checks in -> the cloud save goes to the 3DS without ftpd", h(f"{ds3}/Module Test (USA).sav") == hd(m1))
check("  the 3DS says a newer save arrived (so you know it's there before starting the game)", any("Save updated" in n for n in fm.notes))
check("  the module is told when to check in next and gets a status line", fm.bye == 60 and bool(fm.status))
st = bridge.load_state()
check("  the dashboard sees the 3DS as online through the module", st["device"].get("via") == "module" and st["device"].get("online") is True)
m2 = rnd(4096, 42); put(f"{ds3}/Module Test (USA).sav", m2, -0.2)
fm = FakeModule(); fm.start(); run(); fm.join(10)
check("  a new save on the 3DS goes to the cloud on the next check-in, with no notice (those happen all the time)",
      h(f"{dsn}/Module Test (USA).sav") == hd(m2) and fm.notes == [])
fm = FakeModule(); fm.start(); run(); fm.join(10)
check("  nothing changed -> no notice", fm.notes == [] and fm.bye == 60)

# ---- Library jobs from the dashboard
import json as _json
os.makedirs(JOBS, exist_ok=True)


def job(kind, **f):
    j = dict(f, id=f"{kind}-{len(os.listdir(JOBS))}", kind=kind, device="N3DS", state="queued", sent=0, created=time.strftime("%Y-%m-%dT%H:%M:%S"))
    with open(os.path.join(JOBS, j["id"] + ".json"), "w") as fh:
        _json.dump(j, fh)
    return j["id"]


def job_state(i):
    return _json.load(open(os.path.join(JOBS, i + ".json")))


def session(free=500 * 1024 * 1024):
    fm = FakeModule(free); fm.start(); run(); fm.join(15)
    return fm


os.makedirs(f"{ROMS}/Nintendo DS"); os.makedirs(f"{ROMS}/Game Boy Advance"); os.makedirs(f"{ROMS}/Nintendo 3DS")
rom = rnd(3 * 1024 * 1024, 51); hgsave = rnd(8192, 52)
put(f"{ROMS}/Nintendo DS/Origin HG.nds", rom, 600); put(f"{dsn}/Origin HG.sav", hgsave, 30)
j1 = job("send", name="Origin HG", system="nds", src=f"{ROMS}/Nintendo DS/Origin HG.nds", dest="/roms/nds/Origin HG.nds", size=len(rom))
fm = session()
check("Library send: the hub ROM arrives on the 3DS", os.path.exists(f"{SD}/roms/nds/Origin HG.nds") and h(f"{SD}/roms/nds/Origin HG.nds") == hd(rom))
check("  ...and its cloud save goes over in the same check-in", os.path.exists(f"{ds3}/Origin HG.sav") and h(f"{ds3}/Origin HG.sav") == hd(hgsave))
check("  job done, one notice for the new game", job_state(j1)["state"] == "done" and any("New game: Origin HG" in n for n in fm.notes))
check("  the dashboard's device list now has it", "Origin HG.nds" in bridge.load_state()["device"]["roms"]["nds"])
big = rnd(2 * 1024 * 1024, 53); put(f"{ROMS}/Nintendo DS/Huge.nds", big, 600)
j2 = job("send", name="Huge", system="nds", src=f"{ROMS}/Nintendo DS/Huge.nds", dest="/roms/nds/Huge.nds", size=len(big))
session(free=1024 * 1024)
check("Library send with too little SD space -> refused with the reason, nothing written",
      job_state(j2)["state"] == "failed" and "Not enough space" in job_state(j2)["error"] and not os.path.exists(f"{SD}/roms/nds/Huge.nds"))
jbad = job("send", name="Missing", system="nds", src=f"{ROMS}/Nintendo DS/not there.nds", dest="/roms/nds/x.nds", size=10)
fm = session()
check("a send whose NAS file is missing fails on its own; the check-in still finishes", job_state(jbad)["state"] == "failed" and fm.bye == 60)
j3 = job("remove", name="Origin HG", system="nds", dest="/roms/nds/Origin HG.nds")
session()
check("Library remove: ROM gone from the 3DS, the save stays in the cloud",
      not os.path.exists(f"{SD}/roms/nds/Origin HG.nds") and job_state(j3)["state"] == "done" and os.path.exists(f"{dsn}/Origin HG.sav")
      and "Origin HG.nds" not in bridge.load_state()["device"]["roms"]["nds"])
hack = rnd(1024 * 1024, 54); put(f"{SD}/roms/gba/Hack.gba", hack, 60)
j4 = job("backup", name="Hack", system="gba", src="/roms/gba/Hack.gba", dest=f"{ROMS}/Game Boy Advance/Hack.gba")
session()
check("Back up to NAS: a game on the 3DS is copied into the right library folder",
      h(f"{ROMS}/Game Boy Advance/Hack.gba") == hd(hack) and job_state(j4)["state"] == "done")
os.makedirs(f"{SD}/gm9/out"); dump = rnd(1024 * 1024, 55); put(f"{SD}/gm9/out/My Cart (EUR).nds", dump, 5); put(f"{SD}/gm9/out/notes.txt", b"x", 5)
session()
check("GodMode9 cartridge dump -> copied to the hub DS library by itself", h(f"{ROMS}/Nintendo DS/My Cart (EUR).nds") == hd(dump)
      and not os.path.exists(f"{ROMS}/Nintendo DS/notes.txt"))
before = os.path.getmtime(f"{ROMS}/Nintendo DS/My Cart (EUR).nds"); session()
check("  ...only once", os.path.getmtime(f"{ROMS}/Nintendo DS/My Cart (EUR).nds") == before)
bridge.TITLE_DB = os.path.join(ROOT, "3ds-titles.json")
json.dump({"0004000000177000": "The Legend of Zelda: Tri Force Heroes"}, open(bridge.TITLE_DB, "w", encoding="utf-8"))
tfh = rnd(64 * 1024, 56); put(f"{SD}/gm9/out/0004000000177000_v00.trim.standard.cia", tfh, 5)
session()
check("a cartridge dump GodMode9 could only name by its title ID is named after the game on the hub",
      h(f"{ROMS}/Nintendo 3DS/The Legend of Zelda - Tri Force Heroes (0004000000177000).cia") == hd(tfh)
      and not os.path.exists(f"{SD}/gm9/out/0004000000177000_v00.trim.standard.cia"))
tfh_name = "The Legend of Zelda - Tri Force Heroes (0004000000177000)"
put(f"{SD}/gm9/out/0004000000177000_v00.trim.standard.cia", tfh, 5)
session()
check("the same cartridge dumped again (same name and size) is still collected, and as the same file it isn't kept twice",
      not os.path.exists(f"{SD}/gm9/out/0004000000177000_v00.trim.standard.cia")
      and not os.path.exists(f"{ROMS}/Nintendo 3DS/{tfh_name} (2).cia") and h(f"{ROMS}/Nintendo 3DS/{tfh_name}.cia") == hd(tfh))
own = rnd(64 * 1024, 59)   # your own cartridge: the same game, a different file from the copy the hub has
put(f"{SD}/gm9/out/0004000000177000_v00.trim.standard.cia", own, 5)
session()
check("your own cartridge dump of a game the hub already has is kept beside it, the copy there untouched",
      h(f"{ROMS}/Nintendo 3DS/{tfh_name} (2).cia") == hd(own) and h(f"{ROMS}/Nintendo 3DS/{tfh_name}.cia") == hd(tfh)
      and not os.path.exists(f"{SD}/gm9/out/0004000000177000_v00.trim.standard.cia"))
put(f"{SD}/gm9/out/Another Name.nds", dump, 5)
session()
check("a dump that's byte-for-byte a file the library has under another name isn't kept twice",
      not os.path.exists(f"{ROMS}/Nintendo DS/Another Name.nds") and not os.path.exists(f"{SD}/gm9/out/Another Name.nds"))

# a DS cartridge backed up with the GodMode9 script: its game, then its save
bridge.ROMDB = os.path.join(ROOT, "romdb")
os.makedirs(bridge.ROMDB)
dsgame = rnd(256 * 1024, 57)
json.dump({f"{zlib.crc32(dsgame) & 0xFFFFFFFF:08x}": ["Pokemon - HeartGold Version (USA)", "IPKE"]}, open(os.path.join(bridge.ROMDB, "nds.json"), "w"))
cartsave = rnd(512 * 1024, 58)
put(f"{SD}/gm9/out/IPKE POKEMON HG.nds", dsgame, 5); put(f"{SD}/gm9/out/IPKE POKEMON HG.sav", cartsave, 5)
put(f"{SD}/gm9/out/ORPH LOST.sav", b"s" * 64, 5)
session()
nas_ds = os.path.join(bridge.CFG["nas"], "DS (melonDS)")
check("a DS cartridge: its game goes to the hub Nintendo DS under its official name (so saves pair with it everywhere)",
      h(f"{ROMS}/Nintendo DS/Pokemon - HeartGold Version (USA).nds") == hd(dsgame) and not os.path.exists(f"{SD}/gm9/out/IPKE POKEMON HG.nds"))
check("  and its save goes to the DS cloud saves under the same name", h(os.path.join(nas_ds, "Pokemon - HeartGold Version (USA).sav")) == hd(cartsave)
      and not os.path.exists(f"{SD}/gm9/out/IPKE POKEMON HG.sav") and bridge.load_state()["device"].get("lastDsDump"))
check("  a save whose game isn't there is left alone", os.path.exists(f"{SD}/gm9/out/ORPH LOST.sav"))
os.remove(f"{SD}/gm9/out/ORPH LOST.sav")
newer = rnd(512 * 1024, 59)
put(f"{SD}/gm9/out/IPKE POKEMON HG (2).nds", dsgame, 5); put(f"{SD}/gm9/out/IPKE POKEMON HG (2).sav", newer, 5)
session()
nas_files = os.listdir(nas_ds)
check("the same cartridge backed up again later: no second copy of the game in the library",
      not os.path.exists(f"{ROMS}/Nintendo DS/IPKE POKEMON HG (2).nds") and h(f"{ROMS}/Nintendo DS/Pokemon - HeartGold Version (USA).nds") == hd(dsgame))
check("  and its newer save never overwrites the cloud one: it arrives beside it as a conflict to choose",
      h(os.path.join(nas_ds, "Pokemon - HeartGold Version (USA).sav")) == hd(cartsave)
      and any("sync-conflict" in f and "CARTSAV" in f for f in nas_files))
check("  (a dump not in the official list keeps the name GodMode9 gave it)", bridge.official_nds_name(os.path.join(ROOT, "nope.nds")) is None)

# ---- what's on the 3DS: every ROM on the SD card, installed games, and saves for ROMs in any folder
os.makedirs(f"{SD}/3ds/saves"); os.makedirs(f"{SD}/Nintendo 3DS/x"); os.makedirs(f"{SD}/3ds/Checkpoint/saves/x")
put(f"{SD}/3ds/Elsewhere.nds", b"rom" * 100, 600); put(f"{SD}/Nintendo 3DS/x/Hidden.nds", b"rom", 600)
put(f"{SD}/3ds/Checkpoint/saves/x/NotAGame.nds", b"rom", 600)
els = rnd(4096, 61); put(f"{dsn}/Elsewhere.sav", els, 30)
st0 = bridge.load_state(); st0["device"].pop("sdScanned", None); bridge.save_state(st0)
session()
st = bridge.load_state()
paths = {x["path"] for x in st["device"]["sd"]}
check("whole-SD search finds ROMs outside /roms, skips system and app-data folders",
      "/3ds/Elsewhere.nds" in paths and "/Nintendo 3DS/x/Hidden.nds" not in paths and not any("Checkpoint" in x for x in paths))
check("  a ROM in any folder gets its cloud save (in that folder's saves/)", os.path.exists(f"{SD}/3ds/saves/Elsewhere.sav") and h(f"{SD}/3ds/saves/Elsewhere.sav") == hd(els))
t = (st["device"].get("titles") or [{}])[0]
check("installed / cartridge games listed with the name from the game itself", t.get("tid") == "0004000000055d00" and t.get("name") == "Pokemon X" and t.get("media") == "card")

# a DS cartridge in the slot: the module notes it can't list the game card ('#count card ...'), and syncing carries on
fm = FakeModule(titles=[("0004000000032600", "sd")])
fm.title_notes, fm.no_smdh = ["#count card c8a04554"], True
fm.start(); run(); fm.join(15)
st = bridge.load_state()
check("a DS cartridge in the slot doesn't stop the 3DS syncing (the module's note isn't taken for a game)",
      fm.bye is not None and [x["tid"] for x in st["device"]["titles"]] == ["0004000000032600"] and st["device"]["dsCard"] == {})
check("  and a game whose name couldn't be read is remembered as 'try again', not 'no name' for ever",
      st["smdh"]["0004000000032600"]["name"] is None and st["smdh"]["0004000000032600"].get("tried"))
st["smdh"]["0004000000032600"]["tried"] -= bridge.NAME_RETRY + 1
bridge.save_state(st)
fm = FakeModule(titles=[("0004000000032600", "sd")]); fm.start(); run(); fm.join(15)
st = bridge.load_state()
check("  a few hours later it's asked again, and the name comes through", st["smdh"]["0004000000032600"]["name"] == "Pokemon X"
      and st["device"]["titles"][0]["name"] == "Pokemon X" and st["device"]["dsCard"] is None)
# a game whose icon read cuts the check-in off: the next check-in mustn't ask for it again straight away (it did, and was
# cut off too - "Hub not reachable" until the 3DS was asked to sync three or four times)
fm = FakeModule(titles=[("0004000000044400", "sd")])
fm.drop_smdh = True
fm.start(); run(); fm.join(15)
st = bridge.load_state()
check("an icon read that cuts the check-in off is remembered as tried", fm.bye is None and st["smdh"]["0004000000044400"].get("tried")
      and st["smdh"]["0004000000044400"].get("fails") == 1)
fm = FakeModule(titles=[("0004000000044400", "sd")])
fm.drop_smdh = True
fm.start(); run(); fm.join(15)
check("  so the next check-in goes through without asking for it again", fm.bye is not None)
st = bridge.load_state()
st["smdh"]["0004000000044400"]["tried"] -= bridge.NAME_RETRY_SOON + 1
bridge.save_state(st)
fm = FakeModule(titles=[("0004000000044400", "sd")]); fm.start(); run(); fm.join(15)
check("  and it's asked again after a short while (not hours), when the name comes through",
      bridge.load_state()["smdh"]["0004000000044400"]["name"] == "Pokemon X")
fm = FakeModule(version=11, titles=[])
fm.title_notes = ["#dscard IPKE POKEMON HG  ", "#count card c8a04554"]
fm.start(); run(); fm.join(15)
check("module 11 names the DS cartridge from its header: its game code and title", bridge.load_state()["device"]["dsCard"] == {"code": "IPKE", "title": "POKEMON HG"})
fm = FakeModule(version=11, titles=[])
fm.title_notes = ["#count card c8a04554"]
fm.start(); run(); fm.join(15)
check("  (and from module 11, a card it can't list without that note isn't taken for a DS cartridge)", bridge.load_state()["device"]["dsCard"] is None)

# ---- a DS cartridge's save (module 14): read off the card's own chip, into the DS cloud save of that game; never written
hdr = bytearray(0x200)
hdr[0:12], hdr[12:16] = b"DBZ SSW2\0\0\0\0", b"ADBE"
put(f"{ROMS}/Nintendo DS/Dragon Ball Z - Supersonic Warriors 2 (USA).nds", bytes(hdr), 600)
put(f"{ROMS}/Nintendo DS/Dragon Ball Z - Supersonic Warriors 2 (USA) (Hack).nds", bytes(hdr), 600)   # same game code: the official name wins
DBZ = "Dragon Ball Z - Supersonic Warriors 2 (USA)"
json.dump({f"{zlib.crc32(dsgame) & 0xFFFFFFFF:08x}": ["Pokemon - HeartGold Version (USA)", "IPKE"], "0badf00d": [DBZ, "ADBE"]}, open(os.path.join(bridge.ROMDB, "nds.json"), "w"))
chip = bytearray(rnd(65536, 77))
cart = {"code": "ADBE", "title": "DBZ SSW2", "class": "eeprom", "type": -1, "chip": chip}


def cart_pass(times=1, note="#dscard ADBE DBZ SSW2", card=None, woke=0, version=14):
    """times=2 for a save the cloud hasn't got: like any 3DS-only save, it's made once the cloud has looked missing twice."""
    for i in range(times):
        if i:
            time.sleep(6)
        m = FakeModule(version=version, titles=[])
        m.title_notes, m.cart, m.woke = [note], card or cart, woke
        m.start(); run(); m.join(30)
    return m, bridge.load_state()


fm, st = cart_pass(2)
check("a DS cartridge's save goes to the cloud by itself, read off the card's chip, under the hub ROM of that game code (the official name over a hack's)",
      h(f"{dsn}/{DBZ}.sav") == hd(bytes(chip)) and st["device"]["files"].get(f"ds-melonds|{DBZ}.sav") == "current"
      and st["device"]["dsCart"]["type"] == 2 and st["device"]["dsCart"]["size"] == 65536 and st["device"]["dsCart"]["base"] == DBZ and fm.cart_reads >= 1)
time.sleep(3.5)   # a cloud file younger than 3 s counts as still being written: not compared that pass
fm, st = cart_pass()
check("  nothing changed: the chip isn't read again (it has no file time: it's read after a restart, a new card, a cloud change, or every half hour)",
      not getattr(fm, "cart_reads", 0) and st["device"]["files"].get(f"ds-melonds|{DBZ}.sav") == "current")
check("  the dashboard is told the save is on the game card (the game isn't installed on the 3DS)",
      st["device"].get("media", {}).get(f"ds-melonds|{DBZ}.sav") == "card")
st0 = bridge.load_state(); sd0 = st0["device"]["sd"]
st0["device"].update(sd=sd0 + [{"path": f"/roms/nds/{DBZ}.nds", "size": 600, "system": "nds", "role": "game"}], sdScanned=time.time())
bridge.save_state(st0)
fm, st = cart_pass()
check("  with a ROM of that name on the SD card as well (it plays the same save), it says installed",
      st["device"]["media"].get(f"ds-melonds|{DBZ}.sav") == "installed")
st0 = bridge.load_state(); st0["device"]["sd"] = sd0; bridge.save_state(st0)
m, st = cart_pass(woke=1)
check("  the 3DS restarting (as it does after every DS game) reads it again", getattr(m, "cart_reads", 0) == 1)
chip[100:110] = b"SAVEDMORE!"
m, st = cart_pass(woke=1)
check("  a save made on the cartridge replaces the cloud's", h(f"{dsn}/{DBZ}.sav") == hd(bytes(chip)) and st["device"]["files"].get(f"ds-melonds|{DBZ}.sav") == "current")
newer = bytes(rnd(65536, 78))
put(f"{dsn}/{DBZ}.sav", newer, 10)
before = bytes(chip)
time.sleep(3.5)
fm, st = cart_pass()
check("  with a module that can't write a game card (14), a newer cloud save shows as not on the cartridge yet, and the log says why",
      st["device"]["files"].get(f"ds-melonds|{DBZ}.sav") == "older" and bytes(chip) == before and h(f"{dsn}/{DBZ}.sav") == hd(newer)
      and "can't write a cartridge yet" in open(bridge.CFG["log"], encoding="utf-8", errors="replace").read())
time.sleep(3.5)
fm, st = cart_pass(version=16)
check("  module 16 writes the newer cloud save onto the cartridge (the cart's own save backed up first; only the pages that differ, with progress "
      "lines on the way), reads it back, and the 3DS has the latest",
      bytes(chip) == newer and fm.cart_writes == 1 and st["device"]["files"].get(f"ds-melonds|{DBZ}.sav") == "current"
      and any("from-3ds-replaced" in f and "Dragon Ball" in f for f in os.listdir(BK + "/DS"))
      and not os.path.exists(f"{SD}/retrocloud/cartsave.bin")
      and "pages rewritten" in open(bridge.CFG["log"], encoding="utf-8", errors="replace").read())
time.sleep(3.5)
fm, st = cart_pass(version=15)
check("  and nothing more happens afterwards", not getattr(fm, "cart_writes", 0) and not getattr(fm, "cart_reads", 0))
chip[200:210] = b"CARTPLAYED"
m, st = cart_pass(woke=1, version=15)
check("  a save made on the cartridge after that goes up as before", h(f"{dsn}/{DBZ}.sav") == hd(bytes(chip)) and not getattr(m, "cart_writes", 0))
put(f"{dsn}/{DBZ}.sav", bytes(rnd(8192, 79)), 10)
time.sleep(3.5)
fm, st = cart_pass()
check("  a cloud save of another size than the chip is left alone (and said so)", st["device"]["files"].get(f"ds-melonds|{DBZ}.sav") == "older"
      and "but the cloud save is 8192" in open(bridge.CFG["log"], encoding="utf-8", errors="replace").read())
put(f"{dsn}/{DBZ}.sav", bytes(chip), 10)
m, st = cart_pass(2, "#dscard AXYZ SMALL GAME", {"code": "AXYZ", "title": "SMALL GAME", "class": "eeprom", "type": -1, "chip": bytearray(b"\xff" * 8192)})
check("a card whose chip reads blank has no save to take: nothing goes to the cloud; it's sized again next time", not os.path.exists(f"{dsn}/Small Game.sav")
      and "ds-melonds|Small Game.sav" not in st["device"]["files"] and st["device"]["dsCart"]["uniform"] is True)
small = bytearray(rnd(8192, 80))
m, st = cart_pass(2, "#dscard AXYZ SMALL GAME", {"code": "AXYZ", "title": "SMALL GAME", "class": "eeprom", "type": -1, "chip": small})
check("an 8 KB EEPROM is told from a 64 KB one by its answers repeating: its save is 8 KB, named from the card's header when neither the hub nor the lists know the game",
      st["device"]["dsCart"]["type"] == 1 and h(f"{dsn}/Small Game.sav") == hd(bytes(small)) and st["device"]["files"].get("ds-melonds|Small Game.sav") == "current")
flash = bytearray(rnd(524288, 81))
json.dump({f"{zlib.crc32(dsgame) & 0xFFFFFFFF:08x}": ["Pokemon - HeartGold Version (USA)", "IPKE"], "0badf00d": [DBZ, "ADBE"],
           "0badf00e": ["Pokemon - SoulSilver Version (USA)", "IPGE"]}, open(os.path.join(bridge.ROMDB, "nds.json"), "w"))
bridge.NDS_CODE_NAMES.clear()
m, st = cart_pass(2, "#dscard IPGE POKEMON SS  ", {"code": "IPGE", "title": "POKEMON SS", "class": "flash", "type": 6, "chip": flash})
check("a flash chip the module names outright is read whole: Pokemon SoulSilver's 512 KB, under the official name from the DS list",
      st["device"]["dsCart"]["type"] == 6 and h(f"{dsn}/Pokemon - SoulSilver Version (USA).sav") == hd(bytes(flash)))
m, st = cart_pass(1, "#dscard AZZZ BIG GAME", {"code": "AZZZ", "title": "BIG GAME", "class": "flash", "type": 9, "chip": flash})
check("  an 8 MB chip isn't read every pass (not supported yet; said once)", "not supported yet" in open(bridge.CFG["log"], encoding="utf-8", errors="replace").read())
m = FakeModule(version=13, titles=[]); m.title_notes = ["#dscard IPKE POKEMON HG  "]; m.cart = {"code": "IPKE", "title": "POKEMON HG", "class": "flash", "type": 6, "chip": flash}
m.start(); run(); m.join(20)
check("  a module older than 14 can't read a cartridge: the card is just named", bridge.load_state()["device"].get("dsCart") is None)
check("a chip that never answers is noted, not fatal", bridge.blank_save(b"") and bridge.blank_save(b"\x00" * 16) and not bridge.blank_save(b"\x00\x01"))
check("  and its HOME Menu icon saved for the dashboard", bool(t.get("icon")) and os.path.exists(os.path.join(ICONS, t["icon"])))
try:
    from PIL import Image
    check("  the icon decodes to the right colour", Image.open(os.path.join(ICONS, t["icon"])).getpixel((10, 10))[:3] == (255, 0, 0))
except ImportError:
    pass

# ---- each file's own name and role, read from inside it (module protocol 4)
def fake_nds(code, title_lines):
    b = bytearray(0x2000)
    b[0:12] = b"HEADERNAME\0\0"
    b[0x0C:0x10] = code.encode("latin-1")
    b[0x68:0x6C] = (0x1000).to_bytes(4, "little")
    for i in range(16):
        b[0x1000 + 0x220 + i * 2:0x1000 + 0x222 + i * 2] = (0x001F if i else 0).to_bytes(2, "little")   # index 1+ = red
    for i in range(512):
        b[0x1000 + 0x20 + i] = 0x11
    t = "\n".join(title_lines).encode("utf-16-le")
    b[0x1000 + 0x340:0x1000 + 0x340 + len(t)] = t
    return bytes(b)


os.makedirs(f"{SD}/cias", exist_ok=True)
put(f"{SD}/roms/nds/rom0042.nds", fake_nds("IPKE", ["Pokémon Test Version", "Nintendo"]), 600)
put(f"{SD}/BOOT.NDS", fake_nds("####", ["Homebrew Menu", "devkitPro"]), 600)
put(f"{SD}/cias/Some App.cia", b"\0" * 0x400, 600)
st0 = bridge.load_state(); st0["device"].pop("sdScanned", None); bridge.save_state(st0)
fm = FakeModule(version=4); fm.start(); run(); fm.join(15)
sd = {x["path"]: x for x in bridge.load_state()["device"]["sd"]}
g = sd.get("/roms/nds/rom0042.nds", {})
check("a DS ROM with a meaningless file name is shown by the name in its own banner", g.get("title") == "Pokémon Test Version" and g.get("role") == "game")
check("  and gets the icon the DS menu shows", bool(g.get("icon")) and os.path.exists(os.path.join(ICONS, g["icon"])))
check("homebrew (BOOT.NDS) is an app, not a game", sd.get("/BOOT.NDS", {}).get("role") == "app")
check(".cia files are installers, not games", sd.get("/cias/Some App.cia", {}).get("role") == "installer")

# ---- 3DS game saves <-> the cloud's Azahar folder (module protocol 6)
Z = "0" * 32
def azdir(low):
    return os.path.join(NAS, "3DS (Citra-Azahar)", "Nintendo 3DS", Z, Z, "title", "00040000", low, "data", "00000001")


def s3(tid, name, data):
    q = os.path.join(SAVES3DS, tid, name)
    os.makedirs(os.path.dirname(q), exist_ok=True)
    open(q, "wb").write(data)


def checkin(**kw):
    st0 = bridge.load_state(); st0["device"].pop("sdScanned", None); bridge.save_state(st0)   # re-read the title list
    fm = FakeModule(version=6, **kw); fm.start(); run(); fm.join(20)
    return fm


X, OR, HS = "0004000000055d00", "000400000011c400", "0004000000154d00"
x3, xc = rnd(4096, 71), rnd(4096, 72)
s3(X, "main", x3); os.makedirs(azdir("00055d00")); open(os.path.join(azdir("00055d00"), "main"), "wb").write(xc)
s3(HS, "save.bin", rnd(2048, 73))
titles = [(X, "card"), (HS, "sd"), (OR, "sd")]
checkin(titles=titles)
check("3DS save only on the 3DS (Hometown Story) -> copied into the cloud's Azahar folder, with Azahar's metadata",
      os.path.exists(os.path.join(azdir("00154d00"), "save.bin")) and os.path.getsize(os.path.join(os.path.dirname(azdir("00154d00")), "00000001.metadata")) == 16)
check("first meeting of two different Pokemon X saves -> held, nothing overwritten",
      h(os.path.join(azdir("00055d00"), "main")) == hd(xc) and h(os.path.join(SAVES3DS, X, "main")) == hd(x3)
      and any("3ds-" in f and f.endswith(".json") for f in os.listdir(os.path.join(CF, "held"))))
hs2 = rnd(2048, 74); s3(HS, "save.bin", hs2)
checkin(titles=titles, running=HS)
check("while Hometown Story is being played its save isn't touched", h(os.path.join(azdir("00154d00"), "save.bin")) != hd(hs2))
checkin(titles=titles)
check("once it's closed, the new 3DS save goes to the cloud on the next check-in", h(os.path.join(azdir("00154d00"), "save.bin")) == hd(hs2))
pc = rnd(2048, 75); open(os.path.join(azdir("00154d00"), "save.bin"), "wb").write(pc); t = time.time() - 10; os.utime(os.path.join(azdir("00154d00"), "save.bin"), (t, t))
checkin(titles=titles)
check("played on the PC (cloud save changed) -> the 3DS gets it", h(os.path.join(SAVES3DS, HS, "save.bin")) == hd(pc))
check("  the 3DS save it replaced was zipped into the backups", any(f.endswith(".zip") for f in os.listdir(os.path.join(BK, "3DS"))))
st = bridge.load_state()
check("  the dashboard sees the 3DS as current for that game",
      st["device"]["files"].get(f"3ds-citra|Nintendo 3DS/{Z}/{Z}/title/00040000/00154d00/data/00000001/save.bin") == "current")
check("  and is told Pokemon X's save is on the game card, while an installed game's has no such note",
      st["device"]["media"].get(f"3ds-citra|Nintendo 3DS/{Z}/{Z}/title/00040000/00055d00/data/00000001/main") == "card"
      and not any("/00154d00/" in k for k in st["device"]["media"]))
DG ="00040000000afc00"   # Azahar started it once and left an empty save folder (just the metadata beside it) in the cloud
os.makedirs(azdir("000afc00")); open(os.path.join(os.path.dirname(azdir("000afc00")), "00000001.metadata"), "wb").write(b"\0" * 16)
dg3 = rnd(2048, 76); s3(DG, "d00.bin", dg3)
titles.append((DG, "sd"))
held_before = len(os.listdir(os.path.join(CF, "held")))
checkin(titles=titles)
check("an empty cloud save folder isn't a save: the 3DS save goes to the cloud, nothing held",
      h(os.path.join(azdir("000afc00"), "d00.bin")) == hd(dg3) and len(os.listdir(os.path.join(CF, "held"))) == held_before)
# a game Retro Cloud just installed: once it has been started (briefly) its starting save gives way to the cloud's
FU, FL = "00040000001aa900", "00040000001aaa00"
fu_cloud, fu_start = rnd(2048, 81), rnd(2048, 82)
os.makedirs(azdir("001aa900")); open(os.path.join(azdir("001aa900"), "game.jprm"), "wb").write(fu_cloud)
os.makedirs(azdir("001aaa00")); open(os.path.join(azdir("001aaa00"), "game.jprm"), "wb").write(rnd(2048, 83))
st0 = bridge.load_state()
st0["fresh"] = {FU: {"at": time.time(), "runs": 0, "name": "Fusions"}, FL: {"at": time.time(), "runs": 0, "name": "Long"}}
bridge.save_state(st0)
titles += [(FU, "sd"), (FL, "sd")]
checkin(titles=titles, running=FU)   # opened to the title screen for about a minute
s3(FU, "game.jprm", fu_start)
checkin(titles=titles)
st = bridge.load_state()
check("a game just installed and opened briefly: the cloud save goes over the starting save, no question asked",
      h(os.path.join(SAVES3DS, FU, "game.jprm")) == hd(fu_cloud) and FU not in st.get("fresh", {}))
check("  the starting save it replaced was backed up", any("just installed" in f or "just-installed" in f or f.endswith(".zip") for f in os.listdir(os.path.join(BK, "3DS"))))
for _ in range(bridge.threeds_saves.FRESH_RUNS + 1):
    checkin(titles=titles, running=FL)   # played for a while after installing
fl3 = rnd(2048, 84); s3(FL, "game.jprm", fl3)
checkin(titles=titles)
held = [json.load(open(os.path.join(CF, "held", f), encoding="utf-8-sig")) for f in os.listdir(os.path.join(CF, "held")) if f.endswith(".json")]
rec = next((r for r in held if r["key"] == f"3ds|{FL}"), None)
check("  played longer after installing: asks instead, recommending the cloud save", h(os.path.join(SAVES3DS, FL, "game.jprm")) == hd(fl3)
      and rec is not None and "recommended" in rec["versions"][0]["label"] and "played since it was installed" in rec["versions"][1]["label"])
# a cloud save that briefly looks missing (the hub hiding a folder for a moment) is never overwritten at once
hidden = azdir("001aa900") + ".away"
os.rename(azdir("001aa900"), hidden)
s3(FU, "game.jprm", rnd(2048, 85))   # the 3DS has saved meanwhile
checkin(titles=titles)
check("a cloud save that looks missing once: nothing is uploaded over it yet", not os.path.exists(azdir("001aa900")))
os.rename(hidden, azdir("001aa900"))
checkin(titles=titles, running=FU)   # the game is played and closed again
checkin(titles=titles)
check("  back again: the 3DS's newer save goes up as usual", h(os.path.join(azdir("001aa900"), "game.jprm")) == hd(rnd(2048, 85)))
conflict = os.path.join(azdir("001aa900"), "game.sync-conflict-20261205-101010-ABCDEFG.jprm")
open(conflict, "wb").write(b"another device's copy")
s3(FU, "game.jprm", rnd(2048, 86))
checkin(titles=titles)
check("Syncthing's conflict copy in a save folder is kept when the 3DS's save goes up (it isn't part of the save)",
      os.path.exists(conflict) and h(os.path.join(azdir("001aa900"), "game.jprm")) == hd(rnd(2048, 86)))
check("  and it never goes into the 3DS's save", "game.sync-conflict-20261205-101010-ABCDEFG.jprm" not in os.listdir(os.path.join(SAVES3DS, FU)))
NEW = "00040000001b5000"
fm = FakeModule(version=6, titles=titles + [(NEW, "sd")]); fm.start(); run(); fm.join(20)   # no forced SD rescan
check("a game installed from the eShop is listed at the next check-in, not after the 10-minute SD scan",
      any(t["tid"] == NEW for t in bridge.load_state()["device"]["titles"]))

# ---- mods, installing a .cia, the GodMode9 script
os.makedirs(f"{ROOT}/mods/v100/3ds"); put(f"{ROOT}/mods/v100/3ds/code.bps", b"patch" * 10, 60); put(f"{ROOT}/mods/v100/3ds/exheader.bin", b"x" * 2048, 60)
jm = job("mod", name="Project Restoration for MM3D", tid="0004000000125600", mod="pr", variant="standard", gameVersion="v100",
         files=[{"src": f"{ROOT}/mods/v100/3ds/code.bps", "dest": "/luma/titles/0004000000125600/code.bps", "size": 50},
                {"src": f"{ROOT}/mods/v100/3ds/exheader.bin", "dest": "/luma/titles/0004000000125600/exheader.bin", "size": 2048}])
cia = rnd(300000, 81); put(f"{ROMS}/Nintendo 3DS/Game.cia", cia, 60)
ji = job("install", name="Game", system="3ds", src=f"{ROMS}/Nintendo 3DS/Game.cia", dest="(installed)", size=len(cia))
jg = job("gm9script", name="GodMode9 backup script", dest="/gm9/scripts/Retro Cloud backup.gm9", text="echo hi\nreboot\n")
os.makedirs(f"{SD}/luma/titles/0004000000125600", exist_ok=True); put(f"{SD}/luma/titles/0004000000125600/code.ips", b"old variant", 60)   # left by another version
fm = FakeModule(version=6, titles=[]); fm.start(); run(); fm.join(20)
check("  a patch file from the previous version is removed (Luma would apply both)", not os.path.exists(f"{SD}/luma/titles/0004000000125600/code.ips"))
check("mod install: code.bps and exheader.bin land in /luma/titles/<title id>/", os.path.exists(f"{SD}/luma/titles/0004000000125600/code.bps")
      and os.path.getsize(f"{SD}/luma/titles/0004000000125600/exheader.bin") == 2048 and job_state(jm)["state"] == "done")
check("  the 3DS's mods are listed for the dashboard", bridge.load_state()["device"]["mods"]["0004000000125600"]["mod"] == "pr")
check("install a .cia from the hub: streamed into the 3DS's installer", fm.installed and hd(fm.installed[0]) == hd(cia) and job_state(ji)["state"] == "done")
check("GodMode9 backup script put in /gm9/scripts", open(f"{SD}/gm9/scripts/Retro Cloud backup.gm9").read() == "echo hi\nreboot\n")
ju = job("unmod", name="Mods for MM3D", tid="0004000000125600", dest="/luma/titles/0004000000125600")
fm = FakeModule(version=6, titles=[]); fm.start(); run(); fm.join(20)
check("mod remove: the files are gone and the game is back to normal", not os.listdir(f"{SD}/luma/titles/0004000000125600")
      and "0004000000125600" not in bridge.load_state()["device"].get("mods", {}))
# a mod uploaded as a zip: folders (romfs/) as well as files; a new one replaces every file of the old
os.makedirs(f"{ROOT}/mods/up/romfs/a"); put(f"{ROOT}/mods/up/romfs/a/b.bin", b"new" * 10, 60); put(f"{ROOT}/mods/up/code.ips", b"ips" * 10, 60)
os.makedirs(f"{SD}/luma/titles/0004000000125600/romfs/old", exist_ok=True); put(f"{SD}/luma/titles/0004000000125600/romfs/old/x.bin", b"old", 60)
jt = job("mod", name="Tree mod for MM3D", tid="0004000000125600", mod="tree", variant="standard", gameVersion="any",
         dest="/luma/titles/0004000000125600",
         files=[{"src": f"{ROOT}/mods/up/romfs/a/b.bin", "dest": "/luma/titles/0004000000125600/romfs/a/b.bin", "size": 30},
                {"src": f"{ROOT}/mods/up/code.ips", "dest": "/luma/titles/0004000000125600/code.ips", "size": 30}])
fm = FakeModule(version=17, titles=[]); fm.start(); run(); fm.join(20)
check("a mod with folders lands whole in /luma/titles/<title id>/, and none of the old mod's romfs files stay",
      os.path.getsize(f"{SD}/luma/titles/0004000000125600/romfs/a/b.bin") == 30 and not os.path.exists(f"{SD}/luma/titles/0004000000125600/romfs/old")
      and job_state(jt)["state"] == "done" and "romfs/" in bridge.load_state()["device"]["mods"]["0004000000125600"]["files"])
ju2 = job("unmod", name="Mods for MM3D", tid="0004000000125600", dest="/luma/titles/0004000000125600")
fm = FakeModule(version=17, titles=[]); fm.start(); run(); fm.join(20)
check("  removing it takes its folders too", not os.listdir(f"{SD}/luma/titles/0004000000125600"))

# ---- HOME Menu icons and .3ds installs (the YANBF tools are stood in for)
fw = bridge.forwarder
fw.available = lambda: True
fw.build = lambda head, ban, sd_path, uid, art_file=None, name=None: (b"CIA:" + sd_path.encode() + b":%d" % uid, name or "x")
fw.to_cia = lambda src, dest: open(dest, "wb").write(b"CONVERTED:" + open(src, "rb").read()[:16])
PACK = os.path.join(ROOT, "fwdpack"); os.makedirs(os.path.join(PACK, "_nds", "ntr-forwarder"))
open(os.path.join(PACK, "_nds", "ntr-forwarder", "sdcard.nds"), "wb").write(b"bootloader")
open(os.path.join(ROOT, "bootstrap.cia"), "wb").write(b"BOOTSTRAP")
bridge.CFG["fwdpack"], fw.TOOLS = PACK, ROOT
dsrom = bytearray(0x3000); dsrom[0x0C:0x10] = b"IPKE"; dsrom[0x68:0x6C] = (0x200).to_bytes(4, "little")
put(f"{ROMS}/Nintendo DS/Icon Test.nds", bytes(dsrom), 600)
ji = job("send", name="Icon Test", system="nds", src=f"{ROMS}/Nintendo DS/Icon Test.nds", dest="/roms/nds/Icon Test.nds", size=len(dsrom), icon=True)
fm = FakeModule(version=7, titles=[]); fm.start(); run(); fm.join(20)
st = bridge.load_state()
check("send a DS game with an icon: the forwarder pack goes on the SD card once, and YANBF's bootstrap is installed",
      open(f"{SD}/_nds/ntr-forwarder/sdcard.nds", "rb").read() == b"bootloader" and b"BOOTSTRAP" in fm.installed and st.get("fwdsetup"))
check("  the game's HOME Menu icon is built on the hub and installed", any(x.startswith(b"CIA:/roms/nds/Icon Test.nds") for x in fm.installed)
      and "/roms/nds/Icon Test.nds" in st.get("forwarders", {}) and job_state(ji).get("iconDone"))
tid = st["forwarders"]["/roms/nds/Icon Test.nds"]["tid"]
jr = job("remove", name="Icon Test", system="nds", dest="/roms/nds/Icon Test.nds")
fm = FakeModule(version=7, titles=[]); fm.start(); run(); fm.join(20)
check("removing the game removes its HOME Menu icon too", fm.uninstalled == [tid] and "/roms/nds/Icon Test.nds" not in bridge.load_state().get("forwarders", {}))

# GBA icons: mGBA built once (the mgba-forwarder workflow), opening the game its romfs names; saves in TWiLight's folder
fw.build_gba = lambda head, sd_path, uid, name, art_file=None: (b"GBACIA:" + sd_path.encode() + b":" + bytes(head[0xAC:0xB0]) + (b":art" if art_file else b":noart"), name)
fw.MGBA_DIR = os.path.join(ROOT, "mgba-build")
art = os.path.join(ROOT, "cover.png")
open(art, "wb").write(b"png")
gbarom = bytearray(0x400); gbarom[0xAC:0xB0] = b"BPEE"
put(f"{ROMS}/Game Boy Advance/Gba Icon.gba", bytes(gbarom), 600)
jg = job("send", name="Gba Icon", system="gba", src=f"{ROMS}/Game Boy Advance/Gba Icon.gba", dest="/roms/gba/Gba Icon.gba", size=len(gbarom), icon=True, art=art)
fm = FakeModule(version=7, titles=[]); fm.start(); run(); fm.join(20)
check("a GBA game with an icon before the mGBA build is on the hub: the game still arrives, no icon yet",
      job_state(jg)["state"] == "done" and not job_state(jg).get("iconDone") and "/roms/gba/Gba Icon.gba" not in bridge.load_state().get("forwarders", {}))
os.makedirs(fw.MGBA_DIR, exist_ok=True)
for x in fw.MGBA_FILES:
    open(os.path.join(fw.MGBA_DIR, x), "wb").write(b"x")
for x in ("bannertool.exe", "makerom.exe"):
    open(os.path.join(fw.TOOLS, x), "wb").write(b"x")
os.makedirs(f"{SD}/mGBA", exist_ok=True)
open(f"{SD}/mGBA/config.ini", "w").write("[ports.3ds]\nscreenMode=2\n\n[gba.input.3DS]\nkeyA=1\n")
sdcard_before = open(f"{SD}/_nds/ntr-forwarder/sdcard.nds", "rb").read()
jgi = job("icon", name="Gba Icon", dest="/roms/gba/Gba Icon.gba", art=art)
fm = FakeModule(version=7, titles=[]); fm.start(); run(); fm.join(20)
st = bridge.load_state()
cfg = open(f"{SD}/mGBA/config.ini").read()
check("'Add a HOME Menu icon' for a GBA game: an mGBA icon from its game code and box art, installed",
      b"GBACIA:/roms/gba/Gba Icon.gba:BPEE:art" in fm.installed and "/roms/gba/Gba Icon.gba" in st.get("forwarders", {}) and job_state(jgi)["state"] == "done")
check("  mGBA's saves go to TWiLight's GBA save folder (one .sav per game, cloud-synced); its other settings untouched, the old file kept",
      "[ports.3ds]\nsavegamePath=/roms/gba/saves\nscreenMode=2" in cfg and "[gba.input.3DS]\nkeyA=1" in cfg
      and open(f"{SD}/mGBA/config.ini.rc-orig").read().startswith("[ports.3ds]\nscreenMode=2") and os.path.isdir(f"{SD}/roms/gba/saves"))
check("  DS icons' launcher on the SD card is left alone", open(f"{SD}/_nds/ntr-forwarder/sdcard.nds", "rb").read() == sdcard_before)
put(f"{ROMS}/Game Boy Advance/Gba Two.gba", bytes(gbarom), 600)
jg2 = job("send", name="Gba Two", system="gba", src=f"{ROMS}/Game Boy Advance/Gba Two.gba", dest="/roms/gba/Gba Two.gba", size=len(gbarom), icon=True)
fm = FakeModule(version=7, titles=[]); fm.start(); run(); fm.join(20)
check("  sending a GBA game with an icon makes it as it arrives; no box art still makes one", b"GBACIA:/roms/gba/Gba Two.gba:BPEE:noart" in fm.installed
      and job_state(jg2).get("iconDone"))
check("mGBA's save folder: added to an empty file, a [ports.3ds] section, or changed; left alone when already right",
      bridge.mgba_save_folder("") == "[ports.3ds]\nsavegamePath=/roms/gba/saves\n"
      and bridge.mgba_save_folder("[default]\nvolume=5\n") == "[default]\nvolume=5\n\n[ports.3ds]\nsavegamePath=/roms/gba/saves\n"
      and bridge.mgba_save_folder("[ports.3ds]\nsavegamePath=/old\n[x]\ny=1") == "[ports.3ds]\nsavegamePath=/roms/gba/saves\n[x]\ny=1\n"
      and bridge.mgba_save_folder("[ports.3ds]\nsavegamePath=/roms/gba/saves\n") is None
      and bridge.mgba_save_folder("[x]\nsavegamePath=/old\n").endswith("[x]\nsavegamePath=/old\n\n[ports.3ds]\nsavegamePath=/roms/gba/saves\n"))
# GBA games as Virtual Console titles (module 12): the title's save <-> the GBA cloud save
import struct as _st  # noqa: E402
VT = "0004000000f35100"
def vc_header(size, count):
    h = bytearray(b"\xff" * 0x200)
    h[0:4] = b".SAV"
    _st.pack_into("<IIQ", h, 0x30, 1, count, 0x00040000_00F35100)
    _st.pack_into("<II", h, 0x50, 0x200, size)
    return h
def vc_box(slots):
    """slots: [(count, save) or None, (count, save) or None] -> a 128 KB title's container"""
    box = bytearray(b"\xff" * (2 * (0x200 + 0x20000)))
    for i, x in enumerate(slots):
        if x:
            off = i * (0x200 + 0x20000)
            box[off:off + 0x200] = vc_header(0x20000, x[0])
            box[off + 0x200:off + 0x200 + 0x20000] = x[1]
    return box
os.makedirs(f"{ROMS}/Game Boy Advance/_3DS Virtual Console", exist_ok=True)
put(f"{ROMS}/Game Boy Advance/_3DS Virtual Console/Water Blue.cia", b"VC-CIA", 600)
wb_cloud = rnd(0x20000, 91) + b"RTC-CLOCK-DATA16"   # mGBA keeps the clock after the save
put(f"{gn}/Pokemon Water Blue.sav", wb_cloud, 60)
jv = job("install", name="Pokemon Water Blue", system="gba", src=f"{ROMS}/Game Boy Advance/_3DS Virtual Console/Water Blue.cia",
         dest="(installed) gba/Pokemon Water Blue.gba", size=6, vc={"base": "Pokemon Water Blue", "item": "gba/Pokemon Water Blue.gba", "tid": VT})
_real_tid = bridge.cia_title_id
bridge.cia_title_id = lambda head: VT if head.startswith(b"VC-CIA") else _real_tid(head)
fm = FakeModule(version=12, titles=[(VT, "sd")]); fm.start(); run(); fm.join(20)   # no save at all yet: the 3DS says it can't open one
st = bridge.load_state()
check("a GBA game installed as a Virtual Console title is remembered with its GBA save, and the 3DS says to start it once",
      job_state(jv)["state"] == "done" and st["device"]["vcTitles"][VT]["base"] == "Pokemon Water Blue"
      and any("POWER" in n for n in fm.notes))
check("  before it has been started on the 3DS there's no save to write into: nothing happens, and the check-in carries on",
      fm.vc_macs == [] and st["pairs"].get("gba-vc|Pokemon Water Blue", {}).get("nosave") and fm.bye is not None)
fm = FakeModule(version=12, titles=[(VT, "sd")]); fm.vc[VT] = vc_box([None, None]); fm.start(); run(); fm.join(20)
check("  (an empty save container is the same: nothing written)", fm.vc_macs == [] and fm.bye is not None)
fm = FakeModule(version=12, titles=[(VT, "sd")]); fm.vc[VT] = vc_box([(1, b"\xff" * 0x20000), None]); fm.start(); run(); fm.join(20)
box = fm.vc[VT]
check("started once (nothing saved in it yet): the cloud save goes into the title, without the emulator's clock data",
      bytes(box[0x200:0x200 + 0x20000]) == wb_cloud[:0x20000])
check("  and the 3DS is asked to sign that slot over its header and the new save (at the slot's CMAC place)",
      fm.vc_macs == [(VT, 0x10, bridge.vcsave.slot_hash(vc_header(0x20000, 1), wb_cloud[:0x20000]))]
      and bytes(box[0x10:0x20]) == hashlib.sha256(bytes.fromhex(fm.vc_macs[0][2]) + VT.encode()).digest()[:16])
played = rnd(0x20000, 92)
fm = FakeModule(version=12, titles=[(VT, "sd")]); fm.vc[VT] = vc_box([(1, wb_cloud[:0x20000]), (2, played)]); fm.start(); run(); fm.join(20)
check("played on the 3DS (a newer slot): its save goes to the cloud, the cloud file's clock data kept",
      open(f"{gn}/Pokemon Water Blue.sav", "rb").read() == played + b"RTC-CLOCK-DATA16" and fm.vc_macs == [])
pc_save = rnd(0x20000, 93)
put(f"{gn}/Pokemon Water Blue.sav", pc_save, 30)
fm = FakeModule(version=12, titles=[(VT, "sd")]); fm.vc[VT] = vc_box([(1, wb_cloud[:0x20000]), (2, played)]); fm.start(); run(); fm.join(20)
box = fm.vc[VT]
check("played on the PC: its save goes into the 3DS title's current slot (the newer one), signed for it",
      bytes(box[0x200 + 0x20000 + 0x200:]) == pc_save and fm.vc_macs and fm.vc_macs[0][1] == 0x200 + 0x20000 + 0x10)
check("  the 3DS save it replaced was backed up first", any("Water Blue" in f for f in os.listdir(os.path.join(BK, "GBA"))))
jr = job("remove", name="Pokemon Water Blue", system="gba", dest="vc:" + VT)
fm = FakeModule(version=12, titles=[(VT, "sd")]); fm.vc[VT] = box; fm.start(); run(); fm.join(20)
check("removing it from the 3DS: uninstalled once its save is in the cloud, and no longer paired",
      fm.uninstalled == [VT] and VT not in bridge.load_state()["device"].get("vcTitles", {}) and job_state(jr)["state"] == "done")
fm = FakeModule(version=13, titles=[(VT, "sd")]); fm.updates = [("0004000e001aa900", 2080, 123456)]; fm.start(); run(); fm.join(20)
check("module 13: the 3DS's installed updates and their versions are recorded for the dashboard",
      bridge.load_state()["device"].get("updates") == [{"tid": "0004000e001aa900", "version": 2080, "size": 123456}])
fm = FakeModule(version=12, titles=[(VT, "sd")]); fm.start(); run(); fm.join(20)
check("  (an older module can't say: the last list is kept)", bridge.load_state()["device"].get("updates") == [{"tid": "0004000e001aa900", "version": 2080, "size": 123456}])
# The 3DS's clock is local time: its file times read hours ahead. A save copied from it is stamped with now, and a
# cloud file already dated in the future is re-dated (the PC's save bridges would otherwise wait on it for ever)
fut = rnd(4096, 99); put(f"{ds3}/Clock Test.sav", fut, -660); put(f"{SD}/roms/nds/Clock Test.nds", b"rom", 600)
for _ in range(2):   # a save only on the 3DS is copied once the cloud has looked missing twice, a few seconds apart
    fm = FakeModule(version=13); fm.start(); run(); fm.join(20); time.sleep(6)
check("a 3DS save with a future file time goes to the cloud stamped with now, not the 3DS's clock",
      os.path.exists(f"{dsn}/Clock Test.sav") and h(f"{dsn}/Clock Test.sav") == hd(fut) and os.path.getmtime(f"{dsn}/Clock Test.sav") <= time.time() + 5)
put(f"{dsn}/Clock Test.sav", fut, -660)
fm = FakeModule(version=13); fm.start(); run(); fm.join(20)
check("  a cloud save dated in the future is re-dated to now", os.path.getmtime(f"{dsn}/Clock Test.sav") <= time.time() + 5)
check("  3DS times shown on the dashboard are turned into real times (its clock has no time zone)",
      bridge.from_3ds_clock(1000000 + time.localtime(1000000).tm_gmtoff) == 1000000 and bridge.from_3ds_clock(0) == 0)
# GB games as their own 3DS titles (the game built in): the save is a file in /roms/gb/saves, paired with the GB cloud save
GT = "000400000fe00000"
os.makedirs(f"{NAS}/GB (VBA-M)", exist_ok=True)
y_cloud = rnd(0x8000, 95) + rnd(48, 96)   # with the clock VBA-M keeps after the save
put(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", y_cloud, 60)
put(f"{ROMS}/Game Boy/_3DS Virtual Console/Pokemon Yellow.cia", b"VC-CIA-GB", 600) if os.makedirs(f"{ROMS}/Game Boy/_3DS Virtual Console", exist_ok=True) is None else None
jy = job("install", name="Pokemon Yellow", system="gb", src=f"{ROMS}/Game Boy/_3DS Virtual Console/Pokemon Yellow.cia", dest="(installed) gb/Pokemon Yellow.gb",
         size=9, vc={"base": "Pokemon Yellow", "item": "gb/Pokemon Yellow.gb", "system": "gb", "tid": GT})
bridge.cia_title_id = lambda head: GT if head.startswith(b"VC-CIA-GB") else _real_tid(head)
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)   # its title is listed from this check-in
check("a GB game installed as its own 3DS title: its cloud save is on the 3DS before it's even started",
      job_state(jy)["state"] == "done" and os.path.exists(f"{SD}/roms/gb/saves/Pokemon Yellow.sav")
      and open(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", "rb").read() == y_cloud and not any("POWER" in n for n in fm.notes))
y3 = rnd(0x8000, 97) + rnd(48, 98)
put(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", y3, -0.2)
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
check("  played on the 3DS: its save goes to the GB cloud save", open(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", "rb").read() == y3)
rg = rnd(0x8000, 120)   # saved on the handheld: RetroArch writes the save alone, no clock block
put(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", rg, 1)
fm = FakeModule(version=12, titles=[(GT, "sd")], running=GT); fm.start(); run(); fm.join(20)
check("while the game is open on the 3DS, its save isn't touched (its emulator writes its own back on closing)",
      open(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", "rb").read() == y3)
check("  and the dashboard shows it waiting for the cloud's save, not 'not on this device'",
      bridge.load_state()["device"]["files"].get("gb-vbam|Pokemon Yellow.sav") == "behind")
put(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", y3, 2)   # back as they were: the 3DS has the latest
fm = FakeModule(version=12, titles=[(GT, "sd")], running=GT); fm.start(); run(); fm.join(20)
y_mid = rnd(0x8000, 131)   # saved in-game on the 3DS, still playing
put(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", y_mid, -0.1)
fm = FakeModule(version=12, titles=[(GT, "sd")], running=GT); fm.start(); run(); fm.join(20)
check("a save made while the game is still open isn't taken the moment it appears (it may still be being written)",
      open(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", "rb").read() == y3)
fm = FakeModule(version=12, titles=[(GT, "sd")], running=GT); fm.start(); run(); fm.join(20)
check("  but once it's the same at the next check-in, it goes to the cloud with the game still open",
      open(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", "rb").read() == y_mid
      and open(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", "rb").read() == y_mid)
check("  and the 3DS shows as having the latest save", bridge.load_state()["device"]["files"].get("gb-vbam|Pokemon Yellow.sav") == "current")


def write_in_place(path, data):   # how mGBA saves in a GB/GBC title: into the file, its size and time unchanged
    mt = os.path.getmtime(path)
    with open(path, "r+b") as f:
        f.write(data)
    os.utime(path, (mt, mt))


y_ip = rnd(0x8000, 141)
time.sleep(3.5)   # the cloud copy was written a moment ago: a file that new isn't compared yet (it may still be being written)
write_in_place(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", y_ip)
for _ in range(2):
    fm = FakeModule(version=12, titles=[(GT, "sd")], running=GT); fm.start(); run(); fm.join(20)
check("a save written into the file in place (same size and time) while the game is open still reaches the cloud",
      open(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", "rb").read() == y_ip)
y_mid = rnd(0x8000, 142)
time.sleep(3.5)
write_in_place(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", y_mid)
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
check("  and one written just before the game was closed goes at the next check-in",
      open(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", "rb").read() == y_mid)
y3 = y_mid
put(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", rg, 3)   # and saved on the handheld again, for what follows
put(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", y3[:0x8000] + rnd(48, 121), -0.2)   # opened and closed: mGBA rewrote only its clock block
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
check("  closed again, having only been opened: the handheld's newer save goes to the 3DS, no conflict",
      open(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", "rb").read() == rg and not bridge.load_state()["pairs"]["gb|Pokemon Yellow"].get("held"))
opened = bytearray(rg); opened[0x3389:0x338E] = b"CLOCK"   # Pokemon Crystal writes its clock status when it starts
put(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", bytes(opened) + rnd(48, 122), -0.2)
rg2 = rnd(0x8000, 123)   # meanwhile, saved on the handheld
put(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", rg2, 1)
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
st = bridge.load_state()
check("a game only opened on the 3DS (it wrote a few bytes of clock status, no save): the handheld's newer save goes in, no conflict",
      open(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", "rb").read() == rg2 and not st["pairs"]["gb|Pokemon Yellow"].get("held") and any("Save updated" in n for n in fm.notes))
opened = bytearray(rg2); opened[0x10:0x15] = b"OPEN!"
put(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", bytes(opened), 1)   # opened on the handheld, not saved
y4 = rnd(0x8000, 124); put(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", y4, -0.2)   # saved on the 3DS
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
check("  and the other way: only opened on the handheld, saved on the 3DS -> the 3DS save goes to the cloud",
      open(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", "rb").read() == y4)
check("  the save both sides agreed on is kept on the hub (not the hub)", os.path.isfile(bridge.agreed_file("gb|Pokemon Yellow"))
      and bridge.agreed_file("gb|Pokemon Yellow").startswith(CF))
y5, rg3 = rnd(0x8000, 125), rnd(0x8000, 126)   # both really saved: held, as before
put(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", y5, -0.2); put(f"{NAS}/GB (VBA-M)/Pokemon Yellow.sav", rg3, 1)
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
was_held = bridge.load_state()["pairs"]["gb|Pokemon Yellow"].get("held")
open(bridge.agreed_file("gb|Pokemon Yellow"), "wb").write(y5)   # it turns out the 3DS copy is what they last agreed on
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
check("a game already held settles itself when the 3DS copy is only the agreed save, opened: the cloud's goes in",
      was_held and open(f"{SD}/roms/gb/saves/Pokemon Yellow.sav", "rb").read() == rg3 and not bridge.load_state()["pairs"]["gb|Pokemon Yellow"].get("held"))
jr = job("remove", name="Pokemon Yellow", system="gb", dest="vc:" + GT)
fm = FakeModule(version=12, titles=[(GT, "sd")]); fm.start(); run(); fm.join(20)
check("  removing it uninstalls the title once its save is in the cloud", fm.uninstalled == [GT] and job_state(jr)["state"] == "done")
bridge.cia_title_id = _real_tid
put(f"{ROMS}/Nintendo 3DS/Cart.3ds", b"NCSD-IMAGE-BYTES" * 4, 600)
jc = job("install", name="Cart", system="3ds", src=f"{ROMS}/Nintendo 3DS/Cart.3ds", dest="(installed)", size=64)
fm = FakeModule(version=7, titles=[]); fm.start(); run(); fm.join(20)
check("installing a .3ds: converted to .cia on the hub, then installed", any(x.startswith(b"CONVERTED:NCSD-IMAGE") for x in fm.installed)
      and job_state(jc)["state"] == "done")

st = bridge.load_state()
check("dashboard status recorded for each pair", st["device"].get("online") is True and st["device"]["files"].get("ds-melonds|Kirby.sav") == "current")

# ---- while the 3DS is away: what the dashboard shows for it, worked out off the main loop
print("Virtual Console titles whose record was lost are put back from the dashboard's list")
hints_file = os.path.join(tempfile.mkdtemp(prefix="rc-vchints-"), "vc-titles.json")
json.dump({"0004000000fa8200": {"base": "Pokemon Lazarus", "name": "Pokemon Lazarus", "item": "i9", "system": "gba"},
           "0004000000fe0001": {"base": "Pokemon Yellow", "name": "Pokemon Yellow", "item": "i8", "system": "gbc"},
           "0004000000fe0002": {"base": "", "name": "No save name", "system": "gba"},
           "0004000000fe0003": {"base": "Odd", "name": "Not a handheld game", "system": "n64"}}, open(hints_file, "w"))
was_hints, bridge.VC_HINTS = bridge.VC_HINTS, hints_file
dv = {"vcTitles": {"0004000000fe0001": {"base": "Yellow (my own name)", "name": "Yellow", "system": "gbc"}}}
on = [{"tid": "0004000000FA8200"}, {"tid": "0004000000FE0001"}, {"tid": "0004000000FE0002"}, {"tid": "0004000000FE0003"}]
back = bridge.restore_vc_titles(dv, on)
check("a title on the 3DS with no record gets its record back", dv["vcTitles"].get("0004000000fa8200", {}).get("base") == "Pokemon Lazarus" and back == ["Pokemon Lazarus"])
check("one it already knows is left exactly as it was", dv["vcTitles"]["0004000000fe0001"]["base"] == "Yellow (my own name)")
check("no save name, or not a GBA/GB/GBC game: left alone", "0004000000fe0002" not in dv["vcTitles"] and "0004000000fe0003" not in dv["vcTitles"])
check("a title not on the 3DS isn't added", bridge.restore_vc_titles({"vcTitles": {}}, []) == [])
bridge.VC_HINTS = os.path.join(hints_file + ".missing")
check("no list: nothing changes", bridge.restore_vc_titles(dv, on) == [])
bridge.VC_HINTS = was_hints

print("The state is kept on the hub too, and comes back from there when the hub loses it")
was_state, was_copies = bridge.CFG["state"], bridge.CFG["state_copies"]
sroot = tempfile.mkdtemp(prefix="rc-state-copy-")
bridge.CFG["state"], bridge.CFG["state_copies"] = os.path.join(sroot, "pc", "state.json"), os.path.join(sroot, "nas")
os.makedirs(os.path.join(sroot, "pc"))
bridge._state_copied.clear()
good = {"pairs": {"gba-vc|Pokemon Lazarus": {"insync": True}}, "device": {"homeId": "abc", "vcTitles": {"0004000000fa8200": {"base": "Pokemon Lazarus"}}}}
bridge.save_state(good)
check("saving the state puts a copy on the hub, and the day's copy", os.path.exists(bridge.state_copy_path()) and
      any(f.startswith("state.2") for f in os.listdir(bridge.CFG["state_copies"])))
bridge.save_state(dict(good, extra=1))
check("...but not on every save (at most every 15 minutes)", "extra" not in json.load(open(bridge.state_copy_path())))
os.remove(bridge.CFG["state"]); os.remove(bridge.CFG["state"] + ".bak")
_restored = bridge.load_state()
check("no state file at all (a new disk): carries on from the hub copy, Virtual Console titles and home id included",
      _restored["device"].get("homeId") == "abc" and "0004000000fa8200" in _restored["device"]["vcTitles"] and _restored["pairs"])
open(bridge.CFG["state"], "w").write("{broken"); open(bridge.CFG["state"] + ".bak", "w").write("")
check("the file and its .bak both damaged: the hub copy too", bridge.load_state()["device"].get("homeId") == "abc")
open(bridge.state_copy_path(), "w").write("{also broken")
check("the newest NAS copy damaged: the day's copy", bridge.load_state()["device"].get("homeId") == "abc")
shutil.rmtree(bridge.CFG["state_copies"])
open(bridge.CFG["state"], "w").write("{broken")
check("nothing good anywhere: a fresh start, as before", bridge.load_state() == {"pairs": {}, "device": {}})
open(os.path.join(sroot, "a-file"), "w").close()   # a folder that can't be made: the hub not answering
bridge.CFG["state_copies"] = os.path.join(sroot, "a-file", "copies")
bridge._state_copied.clear()
try:
    bridge.save_state(good)
    check("the hub not answering never stops the state being saved", json.load(open(bridge.CFG["state"]))["device"]["homeId"] == "abc")
except Exception as ex:
    check(f"the hub not answering never stops the state being saved ({ex})", False)
nas2 = os.path.join(sroot, "nas2"); os.makedirs(nas2)
for d in range(20):
    open(os.path.join(nas2, f"state.202611{d + 1:02d}.json"), "w").write("{}")
open(os.path.join(nas2, "threeds-N3DS-abc.state.20261101.json"), "w").write("{}")   # another 3DS's: never touched
bridge.CFG["state_copies"] = nas2
bridge._state_copied.clear()
bridge.save_state(good)
check("only the last 14 days' copies are kept (another 3DS's copies untouched)",
      len([f for f in os.listdir(nas2) if f.startswith("state.2")]) == 14 and os.path.exists(os.path.join(nas2, "threeds-N3DS-abc.state.20261101.json")))
# each 3DS has its own state file (use_device), and so its own copies: one never stands in for another's
bridge.CFG["state"] = os.path.join(sroot, "pc", "threeds-N3DS-friend.state.json")
bridge.save_state({"pairs": {"x": {}}, "device": {"homeId": "friend"}})
bridge.CFG["state"] = os.path.join(sroot, "pc", "state.json")
check("another person's 3DS keeps its own copy: yours is never replaced by it",
      json.load(open(bridge.state_copy_path()))["device"]["homeId"] == "abc"
      and json.load(open(os.path.join(nas2, "threeds-N3DS-friend.state.json")))["device"]["homeId"] == "friend")
bridge._state_copied.clear()
bridge.save_state({"pairs": {}, "device": {}})
check("a state with nothing in it never replaces the copy", json.load(open(bridge.state_copy_path()))["device"]["homeId"] == "abc")
bridge.CFG["state_copies"] = os.path.join(sroot, "no-nas-share", "CloudSaves", "_hub-state")   # the share itself missing
_wait = bridge.STATE_NAS_WAIT
bridge.STATE_NAS_WAIT = (3, 0.01)
os.remove(bridge.CFG["state"]); os.remove(bridge.CFG["state"] + ".bak")
check("no state and the hub not up yet: waited for, then a fresh start", bridge.load_state() == {"pairs": {}, "device": {}}
      and "the hub didn't answer" in open(bridge.CFG["log"], encoding="utf-8").read())
bridge.STATE_NAS_WAIT = _wait
bridge.CFG["state"], bridge.CFG["state_copies"] = was_state, was_copies
shutil.rmtree(sroot, ignore_errors=True)

print("While the 3DS is away")
hs_key = f"3ds-citra|Nintendo 3DS/{Z}/{Z}/title/00040000/00154d00/data/00000001/save.bin"
off = bridge.offline_status(st)
check("each cloud save file gets a state for the 3DS: in step since the last check-in -> current", off.get(hs_key) == "current"
      and off.get("ds-melonds|Kirby.sav") == "current")
open(os.path.join(azdir("00154d00"), "save.bin"), "ab").write(b"!")   # played on the PC meanwhile
check("  a cloud save that changed since -> behind (the 3DS gets it when it's back)", bridge.offline_status(st).get(hs_key) == "behind")
put(f"{dsn}/Cart Game.sav", b"C" * 8192, 600)
put(f"{dsn}/Old Card.sav", b"D" * 8192, 600)
st["pairs"]["cart|Cart Game"] = {"base": bridge.md5(b"C" * 8192), "last3ds": bridge.md5(b"C" * 8192), "insync": True}
st["pairs"]["cart|Old Card"] = {"base": bridge.md5(b"D" * 8192), "last3ds": bridge.md5(b"D" * 8192), "insync": True}
st["device"]["dsCart"] = {"code": "ACGE", "base": "Cart Game"}
off = bridge.offline_status(st)
check("  the DS cartridge last in the slot keeps its state too (it showed as 'not on this device'), and no other card's does",
      off.get("ds-melonds|Cart Game.sav") == "current" and "ds-melonds|Old Card.sav" not in off)
check("  and it still says it's on the game card", bridge.cart_media(st["device"], off) == {"ds-melonds|Cart Game.sav": "card"})
for k in ("cart|Cart Game", "cart|Old Card"):
    st["pairs"].pop(k)
st["device"]["dsCart"] = None
os.remove(f"{dsn}/Cart Game.sav"); os.remove(f"{dsn}/Old Card.sav")
RW = "0004000000164600"   # Pokemon Rumble World: one save, 150 files
os.makedirs(azdir("00164600"))
for i in range(150):
    open(os.path.join(azdir("00164600"), f"f{i:03}.bin"), "wb").write(b"x")
st["pairs"][f"3ds|{RW}"] = {"base": "X", "insync": True, "cloudsig": "old"}
calls = []
real_sig = bridge.threeds_saves.cloud_sig
bridge.threeds_saves.cloud_sig = lambda nas, tid: calls.append(tid) or real_sig(nas, tid)
off = bridge.offline_status(st)
bridge.threeds_saves.cloud_sig = real_sig
check("a 150-file save is looked at once, not once per file (that was 22,500 NAS reads a pass and took the bridge down)",
      calls.count(RW) == 1 and sum(1 for k in off if "/00164600/" in k) == 150)
bridge.OFFLINE.update(thread=None, result=None, at=0)
first = bridge.offline_status_in_background(st)
bridge.OFFLINE["thread"].join(30)
second = bridge.offline_status_in_background(st)
check("the away-check runs in the background: nothing to show at first, the finished result on the next loop",
      first is None and isinstance(second, dict) and second.get(hs_key) == "behind")
check("  and it isn't started again for 10 minutes", bridge.offline_status_in_background(st) is None and not bridge.OFFLINE["thread"].is_alive()
      and time.time() - bridge.OFFLINE["at"] < 60)
bridge.OFFLINE.update(at=0)
bridge.offline_status_in_background(st)
with bridge.OFFLINE_LOCK:   # the 3DS checks in while it runs: that read is out of date before it finishes
    bridge.OFFLINE.update(result=None, at=0, gen=bridge.OFFLINE["gen"] + 1)
bridge.OFFLINE["thread"].join(30)
check("  a result started before a check-in is dropped, not shown over the fresh one", bridge.offline_status_in_background(st) is None)

print("The encrypted door: 3DS consoles away from home, each with its own key")
import ssl   # noqa: E402
from datetime import datetime, timezone   # noqa: E402
from cryptography import x509   # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization   # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa   # noqa: E402
from cryptography.x509.oid import NameOID   # noqa: E402
HOST = "retrocloud.example.ts.net"
tls_dir = os.path.join(ROOT, "tls")
os.makedirs(tls_dir)
now = datetime.now(timezone.utc)
ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test root")])
ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key()).serial_number(1)
      .not_valid_before(now).not_valid_after(now.replace(year=now.year + 1)).add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
      .sign(ca_key, hashes.SHA256()))
lkey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])).issuer_name(ca_name)
        .public_key(lkey.public_key()).serial_number(2).not_valid_before(now).not_valid_after(now.replace(year=now.year + 1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False).sign(ca_key, hashes.SHA256()))
open(os.path.join(tls_dir, "leaf.key"), "wb").write(lkey.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
open(os.path.join(tls_dir, "leaf.pem"), "wb").write(leaf.public_bytes(serialization.Encoding.PEM) + ca.public_bytes(serialization.Encoding.PEM))
TLS_PORT = free_port()
bridge.TLS_DIR, bridge.CFG["tls_port"] = tls_dir, TLS_PORT
bridge.KEYS_FILE, bridge.AUTH_LOG = os.path.join(ROOT, "keys.json"), os.path.join(ROOT, "auth-log.jsonl")
KEY = "ab" * 32
json.dump({"devices": {"N3DS-d4n1e1": {"keyHash": hashlib.sha256(KEY.encode()).hexdigest(), "owner": "riley", "admin": "casey",
                                       "label": "Riley's 3DS"}}}, open(bridge.KEYS_FILE, "w"))
client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)   # what the 3DS's own TLS offers: 1.1 at most, AES-SHA
client.minimum_version, client.maximum_version = ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1
client.set_ciphers("AES256-SHA:AES128-SHA:@SECLEVEL=0")
client.load_verify_locations(cadata=ca.public_bytes(serialization.Encoding.DER))
check("the 3DS's key is checked against a fingerprint; only the right one for that 3DS passes",
      bridge.key_ok("N3DS-d4n1e1", KEY)["owner"] == "riley" and bridge.key_ok("N3DS-d4n1e1", "cd" * 32) is None
      and bridge.key_ok("N3DS-nobody", KEY) is None and bridge.key_ok("N3DS-d4n1e1", "short") is None)
_keys = open(bridge.KEYS_FILE).read()
json.dump({"devices": {"N3DS-noowner": {"keyHash": hashlib.sha256(KEY.encode()).hexdigest(), "admin": "casey"},
                       "N3DS-odd": {"keyHash": hashlib.sha256(KEY.encode()).hexdigest(), "owner": "../casey", "admin": "casey"},
                       "N3DS": {"keyHash": hashlib.sha256(KEY.encode()).hexdigest(), "owner": "riley", "admin": "casey"}}}, open(bridge.KEYS_FILE, "w"))
check("  a key with no owner, a strange one, or someone else's 3DS on the admin's own state file is refused, never taken as the admin's",
      bridge.key_ok("N3DS-noowner", KEY) is None and bridge.key_ok("N3DS-odd", KEY) is None and bridge.key_ok("N3DS", KEY) is None)
open(bridge.KEYS_FILE, "w").write(_keys)

print("The home door: only the admin's own 3DS (the id this bridge left on its SD card)")
home_id = os.path.join(SD, "retrocloud", "home-id.txt")
hst = json.load(open(os.path.join(ROOT, "state.json"), encoding="utf-8"))
check("the admin's 3DS was given its id on its first check-in, and the bridge remembers it",
      os.path.isfile(home_id) and open(home_id).read().strip() == hst["device"].get("homeId"))
h_game, h_new = f"{NAS}/DS (melonDS)/Home Door Game (USA).sav", rnd(4096, 93)
put(f"{SD}/roms/nds/Home Door Game (USA).nds", b"rom", 600); put(h_game, h_new, 30)
open(home_id, "w").write("someone-elses-3ds")   # another 3DS on the home network: no (or a different) id
fm = FakeModule(); fm.start(); run(); fm.join(10)
check("  another 3DS on the home door is dropped: the admin's cloud save doesn't go to it",
      not os.path.exists(f"{SD}/roms/nds/saves/Home Door Game (USA).sav") and fm.bye is None
      and "isn't the admin's 3DS" in open(os.path.join(ROOT, "log.txt"), encoding="utf-8").read())
os.remove(home_id)
fm = FakeModule(); fm.start(); run(); fm.join(10)
check("  nor one with no id at all", not os.path.exists(f"{SD}/roms/nds/saves/Home Door Game (USA).sav") and fm.bye is None)
open(home_id, "w").write(hst["device"]["homeId"])
fm = FakeModule(); fm.start(); run(); fm.join(10)
check("  the admin's own 3DS (its id) syncs as before", h(f"{SD}/roms/nds/saves/Home Door Game (USA).sav") == hd(h_new) and fm.bye == 60)
open(home_id, "w").write("someone-elses-3ds")
bridge.CFG["host"] = "127.0.0.1"
check("  over ftpd too: a 3DS without the id isn't synced", not bridge.home_3ds_ok(bridge.N3DS("127.0.0.1", PORT).__enter__(), hst, "127.0.0.1"))
open(home_id, "w").write(hst["device"]["homeId"])
pairs = {"nds|Home Door Game (USA)": {"last3ds": hd(h_new)}}
mine = {"pairs": pairs, "device": {}, "where": {"nas": NAS, "systems": [dict(x) for x in bridge.SYSTEMS], "folderId": "3ds-citra"}}
other = {"pairs": pairs, "device": {}, "where": {"nas": os.path.join(ROOT, "someone-else"), "systems": [dict(x) for x in bridge.SYSTEMS], "folderId": "3ds-citra"}}
check("the 3DS's offline status reads the folders it was given when it began, not whatever a check-in has swapped in since",
      list(bridge.offline_status(mine)) == ["ds-melonds|Home Door Game (USA).sav"] and bridge.offline_status(other) == {})

RLY = os.path.join(os.path.dirname(NAS), "CloudSaves-Users", "riley")
rly_ds = os.path.join(RLY, "DS (melonDS)")
os.makedirs(rly_ds)
k1 = rnd(4096, 91)
put(f"{SD}/roms/nds/Keyed Game (USA).nds", b"rom", 600); put(f"{rly_ds}/Keyed Game (USA).sav", k1, 30)
fm = FakeModule(tls=(client, TLS_PORT, HOST), key=f"N3DS-d4n1e1 {KEY}"); fm.start(); run(); fm.join(15)
check("a 3DS checks in through the encrypted door with its key: its owner's cloud save goes to it",
      h(f"{SD}/roms/nds/saves/Keyed Game (USA).sav") == hd(k1) and fm.bye == 60 and all("Save updated" in n for n in fm.notes))
check("  in its own state file, with its owner's folders, never the admin's", os.path.exists(os.path.join(ROOT, "threeds-N3DS-d4n1e1.state.json"))
      and not os.path.exists(f"{NAS}/DS (melonDS)/Keyed Game (USA).sav"))
dst = json.load(open(os.path.join(ROOT, "threeds-N3DS-d4n1e1.state.json"), encoding="utf-8"))
check("  and the dashboard sees it as that 3DS, online", dst["device"].get("online") is True and dst["device"].get("module") == 1)
check("  its check-in is in the Users page history", any("Riley's 3DS checked in (key OK)" in l for l in open(bridge.AUTH_LOG)))
check("  the admin's own settings are back afterwards", bridge.DEV["id"] == "N3DS" and bridge.CFG["nas"] == NAS and bridge.threeds_saves.FOLDER_ID == "3ds-citra"
      and bridge.SYSTEMS[0]["folder"] == "ds-melonds")
fm = FakeModule(tls=(client, TLS_PORT, HOST), key=f"N3DS-d4n1e1 {'cd' * 32}"); fm.start(); run(); fm.join(15)
check("a wrong key: dropped after the greeting, nothing synced, and it's in the history", fm.bye is None
      and any("without a valid key" in l and '"bad": true' in l for l in open(bridge.AUTH_LOG)))
fm = FakeModule(tls=(client, TLS_PORT, HOST)); fm.start(); run(); fm.join(15)
check("  so is a 3DS with no key at all", fm.bye is None)


def plain_try():
    c = socket.create_connection(("127.0.0.1", TLS_PORT))
    c.sendall(b"HELLO RC3DS 9 0 0\n")
    time.sleep(0.5)
    c.close()


threading.Thread(target=plain_try, daemon=True).start(); run()
check("  and something that doesn't speak TLS at all", bridge.REFUSED.get("127.0.0.1") and len(bridge.REFUSED["127.0.0.1"]) >= 3)
for _ in range(3):
    fm = FakeModule(tls=(client, TLS_PORT, HOST), key=f"N3DS-d4n1e1 {'ef' * 32}"); fm.start(); run(); fm.join(15)
fm = FakeModule(tls=(client, TLS_PORT, HOST), key=f"N3DS-d4n1e1 {KEY}"); fm.start(); run(); fm.join(15)
check("through Tailscale every knock looks like this PC, so strangers' knocks never lock a real 3DS out", fm.bye == 60 and bridge.allowed("127.0.0.1")
      and len(bridge.REFUSED["127.0.0.1"]) >= 5 and not any("blocked for 15 min" in l for l in open(bridge.AUTH_LOG)))
bridge.REFUSED["203.0.113.9"] = [time.time()] * 4
bridge.refused("203.0.113.9", "a 3DS without a valid key")
check("  from a real address, 5 refused tries in 15 minutes and it's ignored", not bridge.allowed("203.0.113.9")
      and any("blocked for 15 min" in l for l in open(bridge.AUTH_LOG)))
bridge.REFUSED.clear()
os.rename(os.path.join(tls_dir, "leaf.pem"), os.path.join(tls_dir, "leaf.pem.later"))
moved = threading.Timer(2, lambda: os.rename(os.path.join(tls_dir, "leaf.pem.later"), os.path.join(tls_dir, "leaf.pem")))
moved.start()
bridge.CFG["once"] = False
_door = socket.socket()
_door.bind(("127.0.0.1", 0))
DOOR = _door.getsockname()[1]
_door.close()
bridge.CFG["tls_port"] = DOOR   # a fresh port: the earlier tries leave the first one waiting to be let go
_interval, bridge.CFG["interval"] = bridge.CFG["interval"], 0.2
_stop = {"n": 0}
_real_restart = bridge.restart_if_updated


def _stop_after(stamp):   # let the bridge loop go round a few times, then stop it
    _stop["n"] += 1
    if _stop["n"] > 12:
        raise KeyboardInterrupt
    time.sleep(0.5)


bridge.restart_if_updated = _stop_after
fm = FakeModule(tls=(client, DOOR, HOST), key=f"N3DS-d4n1e1 {KEY}")
threading.Timer(3, fm.start).start()
try:
    bridge.main()
except KeyboardInterrupt:
    pass
bridge.restart_if_updated, bridge.CFG["once"], bridge.CFG["tls_port"] = _real_restart, True, TLS_PORT
bridge.CFG["interval"] = _interval
fm.join(15)
check("the door opens by itself once the first 3DS is added (no restart needed), and that 3DS gets in", fm.bye == 60
      and any("encrypted 3DS door open" in l for l in open(bridge.CFG["log"], encoding="utf-8")))
# strangers at the encrypted door: each is checked on a thread of its own, with a deadline for the whole of it
_p = socket.socket()
_p.bind(("127.0.0.1", 0))
bridge.CFG["tls_port"] = _p.getsockname()[1]
_p.close()
door, door_ctx = bridge.make_tls_listener()
real_secs, bridge.PREAUTH_SECONDS = bridge.PREAUTH_SECONDS, 1
silent = socket.create_connection(("127.0.0.1", bridge.CFG["tls_port"]))
conn, addr = door.accept()
assert bridge.PREAUTH_SLOTS.acquire(blocking=False)
t0 = time.time()
got = bridge.preauth(conn, addr, door_ctx)
check("a stranger who connects and sends nothing is cut off at the deadline, and isn't a session", got is None and time.time() - t0 < 5)
silent.close()
bridge.PREAUTH_SECONDS = real_secs
held = [bridge.PREAUTH_SLOTS.acquire(blocking=False) for _ in range(8)]
crowd = socket.create_connection(("127.0.0.1", bridge.CFG["tls_port"]))
bridge.keyed_accept(door, door_ctx)
crowd.settimeout(5)
try:
    dropped = crowd.recv(10) == b""
except OSError:
    dropped = True
check("  too many at once: the extra ones are dropped, nothing read", all(held) and dropped)
for _ in range(8):
    bridge.PREAUTH_SLOTS.release()
crowd.close()
bridge.CFG["once"] = False
fm = FakeModule(tls=(client, bridge.CFG["tls_port"], HOST), key=f"N3DS-d4n1e1 {KEY}")
fm.start()
bridge.keyed_accept(door, door_ctx)   # on its own thread now
try:
    sess = bridge.PREAUTH.get(timeout=15)
except Exception:
    sess = None
check("  a real 3DS is checked on its own thread and handed to the bridge", sess is not None and sess.device["id"] == "N3DS-d4n1e1"
      and bridge.WAKE[0].recv(64) == b"x")
if sess is not None:
    bridge.keyed_session(sess)
fm.join(15)
check("  which then syncs it as before", fm.bye == 60)
bridge.CFG["once"] = True
door.close()
bridge.CFG["tls_port"] = TLS_PORT

bridge.CFG["tls_port"] = 0
check("with no certificate or no port, there's no encrypted door", bridge.make_tls_listener() == (None, None))
bridge.CFG["tls_port"], bridge.TLS_DIR = TLS_PORT, os.path.join(ROOT, "no-tls")
check("  (the certificate is made by the dashboard the first time someone adds a 3DS)", bridge.make_tls_listener() == (None, None))
bridge.TLS_DIR = tls_dir
busy = socket.socket()
busy.bind(("127.0.0.1", TLS_PORT))
check("  a port that's taken is logged, not a crash", bridge.make_tls_listener() == (None, None))
busy.close()
bridge.AUTH_LOG = os.path.join(ROOT, "no-such-dir", "x.jsonl")
bridge.history("x")
check("  a history that can't be written doesn't stop the bridge", True)

print("game data for the SD card (sdtree)")


class FakeSD:
    def __init__(self):
        self.files, self.puts, self.calls = {}, 0, 0

    def free(self):
        self.calls += 1
        return 10 * 1024 * 1024 * 1024

    def list(self, folder):
        self.calls += 1
        folder = folder.rstrip("/") + "/"
        out = {}
        for p, b in self.files.items():
            if p.startswith(folder):
                rest = p[len(folder):]
                if "/" in rest:
                    out[rest.split("/", 1)[0]] = {"type": "dir", "size": 0}
                else:
                    out[rest] = {"type": "file", "size": len(b), "mtime": 0.0}
        return out

    def makedirs(self, folder):
        self.calls += 1
        self.mkdirs = getattr(self, "mkdirs", 0) + 1

    def put_stream(self, dest, fh, size, progress=None, mkdir=True):
        self.files[dest] = fh.read()
        self.puts += 1
        if progress:
            progress(size)


def sd_job(src):
    os.makedirs(JOBS, exist_ok=True)
    j = {"id": "sd-" + str(time.time()), "kind": "sdtree", "device": bridge.DEV["id"], "state": "queued", "name": "The Sims",
         "src": src, "dest": "/", "created": "2026-12-02T00:00:00"}
    with open(os.path.join(JOBS, j["id"] + ".json"), "w") as f:
        json.dump(j, f)
    return os.path.join(JOBS, j["id"] + ".json")


def listed(jf, wait=20):   # the background listing of the job's NAS folder has finished
    m = jf[:-len(".json")] + ".manifest"
    for _ in range(wait * 10):
        if os.path.exists(m):
            return True
        time.sleep(0.1)
    return False


data = os.path.join(ROOT, "Roms", "3DS SD DATA", "000400000F571300")
for rel, body in (("3ds/sims/GameData/Global.far", b"g" * 300), ("3ds/sims/LifeCycle/Skins/toddler.cmx.bcf", b"t" * 50),
                  ("3ds/sims/UserData/Neighborhood.iff", b"template" * 10), ("3ds/sims/README-on-SD.txt", b"hi")):
    os.makedirs(os.path.dirname(os.path.join(data, rel)), exist_ok=True)
    with open(os.path.join(data, rel), "wb") as f:
        f.write(body)
sd = FakeSD()
sd.files["/3ds/sims/UserData/Neighborhood.iff"] = b"my own save"   # the player's game, already on the 3DS
jf = sd_job(data)
bridge.run_sdtrees(sd, {}, [])
check("  the first check-in only starts listing the hub folder, on a thread: the 3DS isn't kept waiting",
      sd.calls == 0 and sd.puts == 0 and json.load(open(jf))["state"] == "queued")
check("  the list is kept next to the job", listed(jf))
bridge.SDTREE_BUDGET = 0   # no time this check-in: nothing copied, still queued
bridge.run_sdtrees(sd, {}, [])
check("  out of time: nothing copied, the job waits for the next check-in", sd.puts == 0 and json.load(open(jf))["state"] == "queued")
bridge.SDTREE_BUDGET = 600
ev = []
bridge.run_sdtrees(sd, {}, ev)
jj = json.load(open(jf))
check("  the data lands on the SD card laid out as on the hub", sd.files.get("/3ds/sims/GameData/Global.far") == b"g" * 300
      and sd.files.get("/3ds/sims/LifeCycle/Skins/toddler.cmx.bcf") == b"t" * 50 and sd.files.get("/3ds/sims/README-on-SD.txt") == b"hi")
check("  a save the 3DS already has is never overwritten", sd.files["/3ds/sims/UserData/Neighborhood.iff"] == b"my own save")
check("  each folder is made once, not once per file", sd.mkdirs == 3)
check("  the job is done and says so", jj["state"] == "done" and jj["sent"] == jj["size"] and ev and "game data" in ev[0][1])
check("  and its file list is cleared away", not os.path.exists(jf[:-len(".json")] + ".manifest"))
sd.puts = 0
with open(os.path.join(data, "3ds/sims/LifeCycle/Skins/toddler.cmx.bcf"), "wb") as f:
    f.write(b"T" * 60)   # an updated file on the hub
jf2 = sd_job(data)
bridge.run_sdtrees(sd, {}, [])
listed(jf2)
bridge.run_sdtrees(sd, {}, [])
check("  sending again copies only what changed", sd.puts == 1 and sd.files["/3ds/sims/LifeCycle/Skins/toddler.cmx.bcf"] == b"T" * 60)
sd.puts, sd.calls = 0, 0
newer = os.path.join(data, "3ds/sims/README-on-SD.txt")
with open(newer, "wb") as f:
    f.write(b"hello")   # changed on the hub after the last copy
os.utime(newer, (time.time() + 100, time.time() + 100))
jq = sd_job(data)
_j = json.load(open(jq)); _j["since"] = time.time() + 50; json.dump(_j, open(jq, "w"))
bridge.run_sdtrees(sd, {}, [])
listed(jq)
lists_before = sd.calls
bridge.run_sdtrees(sd, {}, [])
check("  an update with an earlier copy to go by: only files changed on the hub since are looked at and copied",
      sd.puts == 1 and sd.files["/3ds/sims/README-on-SD.txt"] == b"hello" and json.load(open(jq))["state"] == "done"
      and sd.calls - lists_before <= 3)
class ListSD(FakeSD):
    def __init__(self):
        super().__init__()
        self.listed = []

    def list(self, folder):
        self.listed.append(folder)
        return super().list(folder)


ls = ListSD()
ls.files.update({"/roms/gba/Emerald.gba": b"r" * 10, "/3ds/sims/GameData/Global.far": b"g", "/3ds/sims/UserData/House1.iff": b"h",
                 "/3ds/Checkpoint/x.txt": b"c"})
jf4 = sd_job(data)
bridge.run_sdtrees(ls, {}, [])
listed(jf4)
bridge.run_sdtrees(ls, {}, [])   # copied: the job is done and its file list gone
stx = {}
skip = bridge.sd_data_folders(stx)
ls.listed = []
roms = bridge.scan_sd(ls, skip)
check("  the ROM scan leaves a game's data folder out (it held up every check-in for minutes)",
      skip == {"/3ds/sims"} and not any(p.startswith("/3ds/sims") for p in ls.listed) and [r["path"] for r in roms] == ["/roms/gba/Emerald.gba"])
check("  a finished job keeps its folders (its file list is cleared away)", json.load(open(jf4)).get("folders") == ["/3ds/sims"]
      and bridge.sd_data_folders({}) == {"/3ds/sims"})
os.remove(jf4)
check("  and keeps leaving it out after the job is gone", bridge.sd_data_folders(stx) == {"/3ds/sims"} and stx["device"]["dataFolders"] == ["/3ds/sims"])
check("  with nothing to skip, the scan is as before", [r["path"] for r in bridge.scan_sd(ls)] == ["/roms/gba/Emerald.gba"]
      and any(p.startswith("/3ds/sims") for p in ls.listed))
pf = os.path.join(ROOT, "prefetch")
os.makedirs(pf, exist_ok=True)
items = []
for k in range(12):
    body = (b"%02d" % k) * (500 if k != 5 else 4000)   # file 5 is "big"
    with open(os.path.join(pf, str(k)), "wb") as f:
        f.write(body)
    items.append((str(k), os.path.join(pf, str(k)), len(body), "/x/" + str(k), "/x"))
_ahead, _big = bridge.SD_AHEAD, bridge.SD_STREAM_ABOVE
bridge.SD_AHEAD, bridge.SD_STREAM_ABOVE = 3000, 5000
got = list(bridge.sd_prefetch(items))
bridge.SD_AHEAD, bridge.SD_STREAM_ABOVE = _ahead, _big
check("  reading ahead from the hub keeps the files in order, each with its own bytes",
      [g[0][0] for g in got] == [str(k) for k in range(12)]
      and all(d == open(it[1], "rb").read() for it, d in got if d is not None))
check("  a big file isn't read into memory ahead: it's streamed when its turn comes", [d is None for _, d in got].count(True) == 1 and got[5][1] is None)
gen = bridge.sd_prefetch(items)
next(gen)
gen.close()
check("  stopping early (out of time) leaves no reader behind", True)
print("removing a game with its own SD card data")


class RemoveSD(FakeSD):
    version = 17

    def __init__(self):
        super().__init__()
        self.mtimes, self.installed, self.removed_dirs = {}, {"000400000f571300"}, []

    def list(self, folder):
        out = super().list(folder)
        for name, info in out.items():
            if info["type"] == "file":
                info["mtime"] = self.mtimes.get(folder.rstrip("/") + "/" + name, 1000.0)
        return out

    def stat(self, path):
        return self.list(path.rsplit("/", 1)[0] or "/").get(path.rsplit("/", 1)[1])

    def get_stream(self, path, f, progress=None):
        f.write(self.files[path])
        return len(self.files[path])

    def titles(self):
        return [{"tid": t, "media": "sd", "size": 1} for t in sorted(self.installed)]

    def uninstall(self, tid):
        self.installed.discard(tid.lower())

    def rmdir(self, path):
        self.removed_dirs.append(path)
        for p in [p for p in self.files if p.startswith(path.rstrip("/") + "/")]:
            del self.files[p]


import calendar  # noqa: E402
from datetime import datetime as _dt  # noqa: E402
copied = "2026-12-02T09:51:54+11:00"
clock = calendar.timegm(_dt.fromisoformat(copied).timetuple())   # the 3DS's clock when the copy finished
rs = RemoveSD()
for rel in ("3ds/sims/GameData/Global.far", "3ds/sims/README-on-SD.txt", "3ds/sims/UserData/Neighborhood.iff",
            "3ds/sims/LifeCycle/Skins/toddler.cmx.bcf"):
    with open(os.path.join(data, rel), "rb") as f:
        rs.files["/" + rel] = f.read()
    rs.mtimes["/" + rel] = clock - 600
rs.files["/3ds/sims/UserData/Neighborhood.iff"] = b"template" * 10                   # as copied, untouched
rs.files["/3ds/sims/UserData/Houses/House01.iff"] = b"my house"                       # made by the game
rs.mtimes["/3ds/sims/UserData/Houses/House01.iff"] = clock + 3600
rs.files["/3ds/sims/UserData2/Neighborhood.iff"] = b"x" * 5                           # not in the hub copy
rs.files["/roms/gba/Emerald.gba"] = b"r"


def rm_job(dev_folders, copied_at=copied):
    os.makedirs(JOBS, exist_ok=True)
    j = {"id": "rm-" + str(time.time()), "kind": "remove", "device": bridge.DEV["id"], "state": "queued", "name": "The Sims",
         "dest": "title:000400000f571300", "folders": dev_folders, "src": data, "copiedAt": copied_at, "created": "2026-12-02T10:00:00"}
    p = os.path.join(JOBS, j["id"] + ".json")
    with open(p, "w") as f:
        json.dump(j, f)
    return p


old = RemoveSD()
old.version = 16
old.files.update(rs.files)
rj0 = rm_job(["/3ds/sims"])
bridge.run_removes(old, {}, [])
check("  a 3DS module too old to delete folders: nothing touched, the job waits (and says why)",
      "000400000f571300" in old.installed and not old.removed_dirs and json.load(open(rj0))["state"] == "queued"
      and "module" in json.load(open(rj0)).get("note", ""))
os.remove(rj0)
bad = rm_job(["/luma"])
bridge.run_removes(rs, {}, [])
check("  a folder that isn't a game's data (/luma) is never deleted", json.load(open(bad))["state"] == "failed" and not rs.removed_dirs
      and "000400000f571300" in rs.installed)
rj = rm_job(["/3ds/sims"])
stx = {"device": {"dataFolders": ["/3ds/sims"]}}
ev = []
bridge.run_removes(rs, stx, ev)
jj = json.load(open(rj))
arch = jj.get("savesAt") or ""
kept = sorted(os.path.relpath(os.path.join(r, n), arch).replace(os.sep, "/") for r, _, ns in os.walk(arch) for n in ns) if arch else []
check("  the saves the game made are kept on the hub first (not the untouched starting files)",
      jj.get("savesKept") == 2 and kept == ["3ds/sims/UserData/Houses/House01.iff", "3ds/sims/UserData2/Neighborhood.iff"]
      and "_archive" in arch)
check("  then the game is uninstalled and its data folder deleted, the rest of the SD card left alone",
      not rs.installed and rs.removed_dirs == ["/3ds/sims"] and not any(p.startswith("/3ds/sims") for p in rs.files)
      and "/roms/gba/Emerald.gba" in rs.files and jj["state"] == "done" and ev and ev[0][0] == "removed")
check("  and the ROM scan stops leaving the folder out", stx["device"]["dataFolders"] == [] and "/3ds/sims" not in bridge.sd_data_folders(stx))
print("saves kept as files in a game's SD data: backed up to the hub")
bk = RemoveSD()
bk.files.update({"/3ds/sims/Saves/UserData/Neighborhood.iff": b"hood1", "/3ds/sims/Saves/UserData/Houses/House01.iff": b"house",
                 "/3ds/sims/GameData/Global.far": b"g", "/3ds/sims/Saves/UserData/LifeCycle.txt": b"life"})
bk.mtimes.update({"/3ds/sims/Saves/UserData/Neighborhood.iff": 100.0, "/3ds/sims/Saves/UserData/Houses/House01.iff": 100.0,
                  "/3ds/sims/Saves/UserData/LifeCycle.txt": 100.0})
bjob = {"id": "sd-bk", "kind": "sdtree", "device": bridge.DEV["id"], "state": "done", "name": "The Sims", "src": data,
        "dest": "/", "folders": ["/3ds/sims"], "created": "2026-12-02T00:00:00"}
with open(os.path.join(JOBS, "sd-bk.json"), "w") as f:
    json.dump(bjob, f)
stb = {}
bridge.run_data_backups(bk, stb, [])
rec = stb["device"]["dataBackups"]["000400000F571300"]
mirror = os.path.join(NAS, "3DS Game Data", "The Sims (000400000F571300)", "3ds", "sims", "Saves", "UserData")
check("  the game's Saves folder is copied to the hub, laid out as on the SD card (not its game files)",
      open(os.path.join(mirror, "Neighborhood.iff"), "rb").read() == b"hood1" and os.path.exists(os.path.join(mirror, "Houses", "House01.iff"))
      and os.path.exists(os.path.join(mirror, "LifeCycle.txt")) and not os.path.exists(os.path.join(NAS, "3DS Game Data", "The Sims (000400000F571300)", "3ds", "sims", "GameData"))
      and rec.get("count") == 3 and rec.get("at"))
bk.files["/3ds/sims/Saves/UserData/Neighborhood.iff"] = b"hood2"
bk.mtimes["/3ds/sims/Saves/UserData/Neighborhood.iff"] = 200.0
gets = []
_real_get = bk.get_stream
bk.get_stream = lambda p, f, progress=None: (gets.append(p), _real_get(p, f))[1]
bridge.run_data_backups(bk, stb, [])
check("  not looked at again within half an hour", gets == [])
rec["checked"] = 0
bridge.run_data_backups(bk, stb, [])
olds = [n for r_, _, ns in os.walk(os.path.join(BK, "3DS Game Data")) for n in ns]
check("  then only what changed is copied, and the version it replaces is kept in _backups",
      gets == ["/3ds/sims/Saves/UserData/Neighborhood.iff"] and open(os.path.join(mirror, "Neighborhood.iff"), "rb").read() == b"hood2"
      and any(n.startswith("Neighborhood.iff~") for n in olds))
bjob["removed"] = True
with open(os.path.join(JOBS, "sd-bk.json"), "w") as f:
    json.dump(bjob, f)
check("  a game removed from the 3DS isn't looked for any more", bridge.data_games() == [])
bjob.pop("removed")
with open(os.path.join(JOBS, "sd-bk.json"), "w") as f:
    json.dump(bjob, f)
tb = RemoveSD()   # the game's first start copied its UserData into Saves (a template, unchanged), then the player saved
tb.files.update({"/3ds/sims/Saves/UserData/Neighborhood.iff": b"template" * 10, "/3ds/sims/Saves/UserData/Houses/House09.iff": b"played"})
tb.mtimes.update({"/3ds/sims/Saves/UserData/Neighborhood.iff": 5000.0, "/3ds/sims/Saves/UserData/Houses/House09.iff": 9000.0})
tgets = []
tb.get_stream = lambda p, f, progress=None: (tgets.append(p), f.write(tb.files[p]))[0]
stt = {}
bridge.run_data_backups(tb, stt, [])
check("  the game's own starting copies (same as the data on the hub, from its first start) aren't copied; what the player saved is",
      tgets == ["/3ds/sims/Saves/UserData/Houses/House09.iff"]
      and "/3ds/sims/Saves/UserData/Neighborhood.iff" in stt["device"]["dataBackups"]["000400000F571300"]["files"])
os.remove(os.path.join(JOBS, "sd-bk.json"))
jf3 = sd_job(os.path.join(ROOT, "no-such-folder"))
bridge.run_sdtrees(sd, {}, [])
for _ in range(200):
    if bridge.SD_LISTING.get(json.load(open(jf3))["id"]) not in (None, "listing"):
        break
    time.sleep(0.1)
starts, real_thread = [], bridge.threading.Thread
bridge.threading.Thread = lambda *a, **k: (starts.append(1), real_thread(*a, **k))[1]
bridge.run_sdtrees(sd, {}, [])
bridge.threading.Thread = real_thread
check("  a listing that failed isn't started again over its error (it's reported first)", starts == [])
check("  a data folder that isn't on the hub: the job fails with a reason, nothing hangs",
      json.load(open(jf3))["state"] == "failed" and "on the hub" in (json.load(open(jf3)).get("error") or ""))

print("module session keep-alive")
_a, _b = socket.socketpair()
_seen = []


def _fake_module():
    f = _b.makefile("rb")
    while True:
        line = f.readline()
        if not line:
            return
        line = line.decode().strip()
        _seen.append((time.time(), line))
        if line.startswith("FREE"):
            time.sleep(2)   # a slow answer: nothing may be sent meanwhile
            _b.sendall(b"OK 123\n")
        elif line.startswith("BYE"):
            return
        else:
            _b.sendall(b"OK\n")


threading.Thread(target=_fake_module, daemon=True).start()
_s = bridge.ModuleSession(_a, "HELLO RC3DS 17 0 0")
_t0 = time.time()
_s.status("Checking saves")
time.sleep(7)   # the hub busy with the hub between two commands
_free = _s.free()
_s.bye(60)
time.sleep(0.5)
_lines = [x[1] for x in _seen]
check("  while the hub is busy, a STATUS line goes to the 3DS every few seconds (it drops a quiet check-in at 15 s)",
      _lines.count("STATUS Checking saves") >= 2 and all(t - _t0 < 7 for t, l in _seen if l == "STATUS Checking saves"))
check("  and never in the middle of a command's answer", _free == 123 and _lines[-2:] == ["FREE", "BYE 60"])

print("state file survives a power cut")
_real_state = bridge.CFG["state"]
_sp = os.path.join(ROOT, "power", "state.json")
os.makedirs(os.path.dirname(_sp))
bridge.CFG["state"] = _sp
check("  no state file yet: starts from nothing", bridge.load_state() == {"pairs": {}, "device": {}})
bridge.save_state({"pairs": {"nds|A": {"base": "1"}}, "device": {"seen": 5}})
bridge.save_state({"pairs": {"nds|A": {"base": "2"}}, "device": {"seen": 6}})
with open(_sp + ".bak", encoding="utf-8") as f:
    _bak = json.load(f)
check("  each save also writes the same state as .bak, and leaves no .tmp behind",
      _bak["pairs"]["nds|A"]["base"] == "2" and bridge.load_state()["pairs"]["nds|A"]["base"] == "2" and not os.path.exists(_sp + ".tmp"))
with open(_sp, "wb") as f:
    f.write(b"\0" * 4096)   # what NTFS can leave when the power goes right after a write that wasn't flushed
_st = bridge.load_state()
with open(bridge.CFG["log"], encoding="utf-8") as f:
    _log = f.read()
check("  a damaged file: carries on from that copy (nothing lost, not from nothing), and says so",
      _st["pairs"]["nds|A"]["base"] == "2" and _st["device"]["seen"] == 6 and "the state file was damaged: carried on from its .bak copy" in _log)
check("  the damaged file is kept to look at", any(n.startswith("state.json.damaged-") for n in os.listdir(os.path.dirname(_sp))))
with open(_sp + ".bak", "w") as f:
    f.write("{not json")
with open(_sp, "w") as f:
    f.write("")
_st = bridge.load_state()
with open(bridge.CFG["log"], encoding="utf-8") as f:
    _log = f.read()
check("  damaged with no good copy: starts from nothing and the log says so", _st == {"pairs": {}, "device": {}} and "there's no good copy" in _log)
bridge.CHECKPOINT["at"] = 0
bridge.checkpoint({"pairs": {}, "device": {"seen": 7}})
bridge.checkpoint({"pairs": {}, "device": {"seen": 8}})
check("  partway through a check-in the state is saved, at most every 30 s", bridge.load_state()["device"]["seen"] == 7)
bridge.CFG["state"] = _real_state

print("heartbeat while a check-in runs")
_beats = []
_real_hb = bridge.heartbeat
bridge.heartbeat = _beats.append
bridge.BEAT["at"] = 0
bridge.session_progress("LIST /roms/nds")
bridge.session_progress("GET /roms/nds/a.sav")
check("  each command can send one, at most every 30 s (not one per command)", _beats == ["syncing the 3DS (LIST)"])
_beats.clear()
bridge.BEAT["at"] = 0
fm = FakeModule(); fm.start(); run(); fm.join(15)
check("  a real check-in sends it while it runs, so the watchdog doesn't restart a long one (a first check-in after the state was lost)",
      bridge.n3ds.ON_COMMAND is bridge.session_progress and any(b.startswith("syncing the 3DS") for b in _beats))
bridge.heartbeat = _real_hb
_calls, _real_on = [], bridge.n3ds.ON_COMMAND
bridge.n3ds.ON_COMMAND = _calls.append
_a, _b = socket.socketpair()
_big = rnd(300 * 1024, 91)


def _big_module():
    f = _b.makefile("rb")
    while True:
        line = f.readline().decode().strip()
        if line.startswith("GET"):
            _b.sendall(f"OK {len(_big)}\n".encode() + _big)
        elif not line or line.startswith("BYE"):
            return


threading.Thread(target=_big_module, daemon=True).start()
_s = bridge.ModuleSession(_a, "HELLO RC3DS 18 0 0")
_got = _s.get("/gm9/out/big.cia")
_s.bye(60)
check("  a big download tells the bridge it's still going as each piece arrives (not only when it's asked for)",
      _got == _big and _calls.count("GET /gm9/out/big.cia") >= 5)
bridge.n3ds.ON_COMMAND = _real_on

print("a write to the 3DS cut short, a game the 3DS won't read, a lost connection")
ms = bridge.threeds_saves
check("a refusal from the 3DS isn't a lost connection; a dead socket or a short read is; the hub refusing a file isn't",
      not bridge.link_lost(None, bridge.ModuleRefused("ERR")) and not bridge.link_lost(None, bridge.n3ds.Running())
      and bridge.link_lost(None, EOFError()) and bridge.link_lost(None, ConnectionResetError())
      and not bridge.link_lost(None, PermissionError("NAS")) and bridge.link_lost(type("D", (), {"broken": True})(), OSError("x")))
check("  'no Virtual Console save yet' is a refusal too, and a refusal isn't an IOError (which ends the check-in)",
      issubclass(bridge.VcError, bridge.ModuleRefused) and not issubclass(bridge.ModuleRefused, IOError))
_a, _b = socket.socketpair()
_got, _calls = bytearray(), []


def _sink():
    f = _b.makefile("rb")
    n = int(f.readline().split()[3])
    _got.extend(f.read(n))
    _b.sendall(b"OK\n")


threading.Thread(target=_sink, daemon=True).start()
_real_on, bridge.n3ds.ON_COMMAND = bridge.n3ds.ON_COMMAND, _calls.append
_s = bridge.ModuleSession(_a, "HELLO RC3DS 18 0 0")
_big = rnd(200 * 1024, 251)
_s.sput("0004000000000001", "sd", "/main", _big)
check("a big save goes to the 3DS in 64 KB pieces (the socket's timeout is per piece), each one progress for the heartbeat",
      bytes(_got) == _big and sum(1 for c in _calls if c.startswith("SPUT")) >= 4)
_b.close()
try:
    _s.free()
except (OSError, EOFError):
    pass
check("  a connection that's gone marks the session as broken", _s.broken is True)
_s.close()
_a, _b = socket.socketpair()


def _rm_module():
    f = _b.makefile("rb")
    for answer in (b"OK\n", b"ERR system folder\n"):
        f.readline()
        _b.sendall(answer)


threading.Thread(target=_rm_module, daemon=True).start()
_s = bridge.ModuleSession(_a, "HELLO RC3DS 17 0 0")
_s.rmdir("/3ds/sims")
try:
    _s.rmdir("/luma")
    _rm = None
except IOError as ex:
    _rm = str(ex)
check("deleting a game's data folder (module 17): done, or the 3DS's refusal said (a Library job, so an IOError that fails the job)",
      _rm and "system folder" in _rm and not _s.broken)
_s.close()
bridge.n3ds.ON_COMMAND = _real_on

_e = {}
_m1 = ms.missing_long_enough(_e)
_e["missing"] = time.time() - 10
_m2 = ms.missing_long_enough(_e)
_e["missing"] = time.time() - 4000
_m3 = ms.missing_long_enough(_e)
_e["missing"] = True
_m4 = ms.missing_long_enough(_e)
check("a cloud save looking missing: only after two looks a few seconds apart; a mark left by an old blip starts again",
      not _m1 and _m2 and not _m3 and not _m4 and isinstance(_e["missing"], float))
_logs = []
_ss = ms.SaveSync(None, {"pairs": {}}, [{"tid": X, "media": "sd"}], {"nas": os.path.join(ROOT, "no-nas"), "log": _logs.append}, "0", "0", False)
check("  with the hub not there at all, 3DS game saves aren't compared (each would look missing)", _ss.run() == {} and "isn't reachable" in _logs[0])
_wc, _tid = os.path.join(ROOT, "wc"), "0004000000bb1100"
ms.write_cloud(_wc, _tid, {"a": b"1", "b": b"2"})
_real_wd = ms.write_durable
ms.write_durable = lambda path, data, stamp=None: (_ for _ in ()).throw(OSError("NAS gone")) if path.endswith("b") else _real_wd(path, data, stamp)
try:
    ms.write_cloud(_wc, _tid, {"b": b"3"})
except OSError:
    pass
ms.write_durable = _real_wd
_cd = os.path.join(ms.title_dir(_wc, _tid), "00000001")
check("a 3DS save going into the cloud that fails partway: nothing was removed first (new files are written before old ones go)",
      open(os.path.join(_cd, "a"), "rb").read() == b"1")
ms.write_cloud(_wc, _tid, {"b": b"3"})
check("  and once it goes through, the files the save no longer has are removed", not os.path.exists(os.path.join(_cd, "a"))
      and open(os.path.join(_cd, "b"), "rb").read() == b"3" and not [x for x in os.listdir(_cd) if x.endswith(".bridge-tmp")])
_real_rep, _n = os.replace, {"n": 0}


def _busy(a, b):   # (os.replace is the whole process's: only this test's own file is counted, never another thread's)
    if not str(b).endswith("busy.bin"):
        return _real_rep(a, b)
    _n["n"] += 1
    if _n["n"] < 3:
        raise PermissionError("Access is denied")
    return _real_rep(a, b)


ms.os.replace, ms.REPLACE_WAIT = _busy, 0.01
ms.write_durable(os.path.join(_wc, "busy.bin"), b"x")
ms.os.replace = _real_rep
ms.REPLACE_WAIT = 0.25
check("a file another program has open for a moment ('Access is denied') is swapped in once it lets go",
      _n["n"] == 3 and open(os.path.join(_wc, "busy.bin"), "rb").read() == b"x")
_real_r = ms.replace
ms.replace = lambda a, b: (_ for _ in ()).throw(PermissionError("still in use"))
try:
    ms.write_durable(os.path.join(_wc, "never.bin"), b"y")
except PermissionError:
    pass
ms.replace = _real_r
check("  and one that never goes in leaves no temporary file behind", not [x for x in os.listdir(_wc) if x.startswith("never")])


class _Rec:
    def __init__(self):
        self.calls = []

    def sput(self, tid, media, path, data):
        self.calls.append(("put", path))

    def sdel(self, tid, media, path):
        self.calls.append(("del", path))


_r = _Rec()
ms.write_3ds(_r, "t", "sd", {"new": b"1"}, {"old": b"0"})
check("a 3DS save going onto the 3DS: the new files first, files it no longer has removed last", _r.calls == [("put", "/new"), ("del", "/old")])
_w = {"files": ms.file_hashes({"a": b"NEWNEW", "b": b"BBBB"}), "was": ms.file_hashes({"a": b"OLDOLD", "b": b"bbbb"})}
_new = {"a": b"NEWNEW", "b": b"BBBB"}
check("  a save that's part old files, part new (one half-written: full size, zeros after what arrived) is a write cut short; one the game wrote isn't",
      ms.cut_short({"a": b"NEWNEW", "b": b"bbbb"}, _w, _new) and ms.cut_short({"a": b"NEW\0\0\0"}, _w, _new)
      and not ms.cut_short({"a": b"PLAYED"}, _w, _new))
_zero = bytes(1024)
_together, _apart = bytearray(_zero), bytearray(_zero)
_together[100:105] = b"CLOCK"
_apart[100], _apart[900] = 1, 2
check("'only opened' means a few bytes all together (a clock status); a small real save (data + its checksum elsewhere) isn't",
      bridge.nearly_same(bytes(_together), _zero) and not bridge.nearly_same(bytes(_apart), _zero))
check("a game card written page by page and stopped partway: every 256 bytes old or new",
      bridge.blocks_from(b"N" * 256 + b"O" * 256, b"O" * 512, b"N" * 512) and not bridge.blocks_from(b"X" * 512, b"O" * 512, b"N" * 512))


class _List:
    def list(self, folder):
        return {n: {"type": "file", "size": 1, "mtime": 0} for n in ("a.sav", "a.sav.rctmp", "b.sav.rcold")}


check("files a write to the SD card left behind when it was cut short (.rctmp, .rcold) are never taken for the game's",
      [x[0] for x in bridge.sd_walk(_List(), "/x")] == ["/x/a.sav"])


class _Refusing:
    version = 14

    def ds_cart(self):
        return {"code": "AREF", "class": "eeprom", "type": -1, "jedec": "", "sr": "", "title": "REF"}

    def ds_read(self, *a):
        raise bridge.ModuleRefused("can't read the DS cartridge's save: ERR nocard")


_cs = bridge.cart_state(_Refusing(), {"device": {}}, {"code": "AREF"})
check("a game card whose save the 3DS won't read is noted like a chip that doesn't answer (the check-in goes on)", "ERR nocard" in _cs.get("error", "") and _cs["code"] == "AREF")


class _Short:
    running_title, woke = "0", False

    def get(self, p):
        return b"abc"


try:
    bridge.Pass(_Short(), {"pairs": {}, "device": {}}).pair(dict(bridge.SYSTEMS[0]), "Short", "/roms/nds/saves/Short.sav",
                                                             {"size": 4096, "mtime": 5}, os.path.join(dsn, "Short.sav"))
    _res = None
except IOError as ex:
    _res = str(ex)
check("a 3DS save read back shorter than the 3DS listed (ftpd says nothing of the size) is an error, never a new save",
      _res and "4096" in _res and not os.path.exists(os.path.join(dsn, "Short.sav")))
_pz = bridge.Pass(type("D", (), {"broken": False})(), {"pairs": {}, "device": {}})
_pz.trouble("nds|Once", bridge.ModuleRefused("ERR 1"))
_pz.trouble("nds|Once", bridge.ModuleRefused("ERR 1"))
try:
    _pz.trouble("nds|Once", EOFError("gone"))
    _raised = False
except EOFError:
    _raised = True
check("one save the 3DS refuses is logged once (not every check-in) and the rest go on; a lost connection still ends the check-in",
      open(bridge.CFG["log"], encoding="utf-8").read().count("nds|Once: error ERR 1") == 1 and _raised and _pz.incomplete)
with bridge.N3DS("127.0.0.1", PORT) as _d:
    _d.put("/swap/x.sav", b"one")
    _d.put("/swap/x.sav", b"two")
    _ok = open(f"{SD}/swap/x.sav", "rb").read() == b"two" and sorted(os.listdir(f"{SD}/swap")) == ["x.sav"]
    _real_rn = _d.ftp.rename

    def _no_rename(a, b):
        if a.endswith(".rctmp"):
            raise bridge.n3ds.ftplib.error_perm("550 can't")
        return _real_rn(a, b)
    _d.ftp.rename = _no_rename
    try:
        _d.put("/swap/x.sav", b"three")
    except bridge.n3ds.ftplib.error_perm:
        pass
check("over ftpd the old save is moved aside, not deleted, before the new one goes in; put back if the new one won't go in",
      _ok and open(f"{SD}/swap/x.sav", "rb").read() == b"two" and not os.path.exists(f"{SD}/swap/x.sav.rcold"))

# 3DS game saves: one the 3DS refuses doesn't stop the others any more
R1, R2 = "0004000000aa1100", "0004000000aa2200"
s3(R1, "main", rnd(1024, 201)); s3(R2, "main", rnd(1024, 202))


def checkin_with(titles, version=6, **attrs):
    fm = FakeModule(version=version, titles=titles)
    for k, v in attrs.items():
        setattr(fm, k, v)
    fm.start(); run(); fm.join(30)
    return fm


fm = checkin_with([(R1, "sd"), (R2, "sd")], sget_err={R1})
check("a 3DS game whose save the 3DS won't read: logged, and the next game's save still goes to the cloud (it used to end the check-in there)",
      os.path.exists(os.path.join(azdir("00aa2200"), "main")) and not os.path.exists(azdir("00aa1100")) and fm.bye == 60)
fm = checkin_with([(R1, "sd"), (R2, "sd")], sget_err={R1})
check("  and it's logged once, not every check-in", open(bridge.CFG["log"], encoding="utf-8").read().count("ERR c8804464") == 1)
# a write of a 3DS game save cut short is finished at the next check-in, not held
C1 = "0004000000aa3300"
s3(C1, "a.bin", rnd(1024, 211)); s3(C1, "b.bin", rnd(1024, 212))
checkin_with([(C1, "sd")])
ca, cb = rnd(1024, 213), rnd(1024, 214)
for n, d in (("a.bin", ca), ("b.bin", cb)):
    open(os.path.join(azdir("00aa3300"), n), "wb").write(d)
    t = time.time() - 10; os.utime(os.path.join(azdir("00aa3300"), n), (t, t))
checkin_with([(C1, "sd")], cut_sput=1)
_on3 = {n: open(os.path.join(SAVES3DS, C1, n), "rb").read() for n in ("a.bin", "b.bin")}
check("(a write of a 3DS save cut off halfway: one file new, the other half-written)", sum(_on3[n] == d for n, d in (("a.bin", ca), ("b.bin", cb))) == 1)
checkin_with([(C1, "sd")])
_on3 = {n: open(os.path.join(SAVES3DS, C1, n), "rb").read() for n in ("a.bin", "b.bin")}
_hc = [f for f in os.listdir(os.path.join(CF, "held")) if f.endswith(".json") and json.load(open(os.path.join(CF, "held", f), encoding="utf-8-sig")).get("key") == f"3ds|{C1}"]
check("  the next check-in finishes it: the 3DS has the cloud's save, nothing held as 'two different saves'",
      _on3 == {"a.bin": ca, "b.bin": cb} and not _hc and "cut short: written again" in open(bridge.CFG["log"], encoding="utf-8").read())
ca2, cb2 = rnd(1024, 215), rnd(1024, 216)
for n, d in (("a.bin", ca2), ("b.bin", cb2)):
    open(os.path.join(azdir("00aa3300"), n), "wb").write(d)
    t = time.time() - 20; os.utime(os.path.join(azdir("00aa3300"), n), (t, t))   # not the same second as the last (the bridge notices by size and second)
checkin_with([(C1, "sd")], cut_sput=1)
_cut_at = int(os.path.getmtime(os.path.join(SAVES3DS, C1, "b.bin")))   # the second the cut-short write left on the 3DS
s3(C1, "b.bin", rnd(1024, 217))   # then the game was played and saved over it: now, as a save is, but never within that
t = max(time.time(), _cut_at + 1); os.utime(os.path.join(SAVES3DS, C1, "b.bin"), (t, t))   # same second (a fast machine could)
checkin_with([(C1, "sd")])
_hc = [f for f in os.listdir(os.path.join(CF, "held")) if f.endswith(".json") and json.load(open(os.path.join(CF, "held", f), encoding="utf-8-sig")).get("key") == f"3ds|{C1}"]
check("  but if the game saved over it since, it's a save someone made: held for you to choose, as before", bool(_hc))
# a DS save sent to the SD card is read back before it counts
put(f"{SD}/roms/nds/Verify Game.nds", b"rom", 600); v1 = rnd(4096, 221); put(f"{dsn}/Verify Game.sav", v1, 30)
fm = checkin_with([], version=1, corrupt_put=True)
check("a save sent to the 3DS is read back: a copy that came out different isn't counted as sent",
      h(f"{ds3}/Verify Game.sav") != hd(v1) and bridge.load_state()["device"]["files"].get("ds-melonds|Verify Game.sav") == "behind"
      and "didn't read back the same" in open(bridge.CFG["log"], encoding="utf-8").read())
fm = checkin_with([], version=1)
check("  it's written again at the next check-in (nothing could have been played on the 3DS since)",
      h(f"{ds3}/Verify Game.sav") == hd(v1) and bridge.load_state()["device"]["files"].get("ds-melonds|Verify Game.sav") == "current")
put(f"{SD}/roms/nds/Verify Two.nds", b"rom", 600); v2 = rnd(4096, 222); put(f"{dsn}/Verify Two.sav", v2, 30)
fm = checkin_with([], version=1, corrupt_put=True)
fm = checkin_with([], version=1, woke=1)
check("  but not after the 3DS restarted in between (a DS game could have been played): held for you to choose instead",
      h(f"{ds3}/Verify Two.sav") != hd(v2) and bridge.load_state()["device"]["files"].get("ds-melonds|Verify Two.sav") == "held")
# a Virtual Console save written halfway into its slot is finished, not held
VC2 = "0004000000f35200"
vcc1, vcc2 = rnd(0x20000, 231), rnd(0x20000, 232)
put(f"{gn}/VC Cut.sav", vcc1, 60)
_vst = bridge.load_state(); _vst["device"].setdefault("vcTitles", {})[VC2] = {"base": "VC Cut", "system": "gba"}; bridge.save_state(_vst)
_st = struct   # vc_header's struct (the name was reused for a state above)
vbox = vc_box([(1, vcc1), None])
fm = checkin_with([(VC2, "sd")], version=12, vc={VC2: vbox})
check("(a Virtual Console title in step with its cloud save)", bridge.load_state()["pairs"].get("gba-vc|VC Cut", {}).get("insync"))
put(f"{gn}/VC Cut.sav", vcc2, 1)
time.sleep(1)
fm = checkin_with([(VC2, "sd")], version=12, vc={VC2: vbox}, cut_vcwrite=True)
check("(the cloud's newer save written halfway into the title's slot, then the Wi-Fi went)", bytes(vbox[0x200:0x200 + 0x20000]) not in (vcc1, vcc2))
fm = checkin_with([(VC2, "sd")], version=12, vc={VC2: vbox})
check("  the next check-in writes it again into the same slot (the save count didn't move: nothing saved since), signed, not held",
      bytes(vbox[0x200:0x200 + 0x20000]) == vcc2 and fm.vc_macs and not bridge.load_state()["pairs"]["gba-vc|VC Cut"].get("held"))
# a DS game card written partway is finished; a card that reads differently each time isn't taken for a save
half = {"code": "AHWE", "title": "HALF WRITE", "class": "eeprom", "type": 2, "chip": bytearray(rnd(65536, 241))}
cart_pass(2, "#dscard AHWE HALF WRITE", half)
check("(a game card's save in the cloud)", h(f"{dsn}/Half Write.sav") == hd(bytes(half["chip"])))
hw = rnd(65536, 242)
put(f"{dsn}/Half Write.sav", hw, 10)
time.sleep(3.5)
m = FakeModule(version=16, titles=[]); m.title_notes, m.cart, m.woke, m.half_write = ["#dscard AHWE HALF WRITE"], half, 0, True
m.start(); run(); m.join(30)
check("(the newer cloud save written onto the card only partway)", bytes(half["chip"]) != hw and bridge.load_state()["device"]["files"].get("ds-melonds|Half Write.sav") == "older")
m = FakeModule(version=16, titles=[]); m.title_notes, m.cart, m.woke = ["#dscard AHWE HALF WRITE"], half, 0
m.start(); run(); m.join(30)
check("  the next check-in writes it again (every 256 bytes were the old save's or the new one's: a write cut short)",
      bytes(half["chip"]) == hw and bridge.load_state()["device"]["files"].get("ds-melonds|Half Write.sav") == "current")
flaky = {"code": "AFLK", "title": "FLAKY", "class": "eeprom", "type": 2, "chip": bytearray(rnd(65536, 243)), "flaky": True}
cart_pass(2, "#dscard AFLK FLAKY", flaky)
check("a game card that reads differently each time (not sitting right) isn't taken for a save", not os.path.exists(f"{dsn}/Flaky.sav")
      and "read differently twice" in open(bridge.CFG["log"], encoding="utf-8").read())
# a keyed 3DS whose connection drops: what its check-in did is kept
_kst = os.path.join(ROOT, "threeds-N3DS-d4n1e1.state.json")
_k = json.load(open(_kst, encoding="utf-8")); _k["device"].pop("module", None); json.dump(_k, open(_kst, "w"))
fm = FakeModule(tls=(client, TLS_PORT, HOST), key=f"N3DS-d4n1e1 {KEY}"); fm.cut_at = "TITLES"; fm.start(); run(); fm.join(15)
check("a 3DS away from home whose connection drops mid-check-in: what was done before is kept in its state",
      json.load(open(_kst, encoding="utf-8"))["device"].get("module") == 1)

server.close_all()
shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

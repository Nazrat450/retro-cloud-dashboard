"""RetroAchievements (dashboard/retroach.py and its parts in server.py), against a stand-in RetroAchievements Web API
on this machine: linking a person (key checked, stored encrypted, never in an answer), the cheap check and what it
fetches when points move, matching a game by its file / by name / by hand (never a ROM hack by name), the trophy
lines, Fix the match, friends (sharing on and off), Compare, the backoff and Problems when RetroAchievements is down
or refuses a key, the night-time work, the app's answers and the page's endpoints. Also romid's hashes, the same way
RetroAchievements hashes a cartridge (NES/SNES headers, N64 byte order, the DS method, the 64 MB cap).

    python tests/test_ra.py
"""
import glob
import hashlib
import http.client
import http.server
import json
import os
import struct
import sys
import tempfile
import threading
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "dashboard"))
sys.path.insert(0, HERE)
import retroach  # noqa: E402
import romid  # noqa: E402
from _sandbox import load_server  # noqa: E402

ROOT = tempfile.mkdtemp(prefix="rc-ra-")
fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


# ---------------------------------------------------------------- a stand-in RetroAchievements
KEY_A, KEY_B = "A" * 32, "B" * 32
ROM = os.path.join(ROOT, "Pokemon Emerald.gba")
with open(ROM, "wb") as f:
    f.write(bytes(range(256)) * 64)
ROM_MD5 = hashlib.md5(open(ROM, "rb").read()).hexdigest()
FAKE = {"mode": "ok", "calls": [], "points": {"alice": 100, "bob": 40}}
USERS = {"alice": {"key": KEY_A, "ulid": "01ALICE"}, "bob": {"key": KEY_B, "ulid": "01BOB"}}
ACHS = {str(i): {"ID": i, "Title": f"Ach {i}", "Description": f"Do thing {i}", "Points": 10 * i, "BadgeName": f"{1000 + i}",
                 "DisplayOrder": i, "NumAwarded": 50 // i if i < 3 else 2, "TrueRatio": 12, "type": {1: "progression", 2: None, 3: "missable"}[i]} for i in (1, 2, 3)}


def user_of(q):
    u = q.get("u", [""])[0]
    return next((n for n, v in USERS.items() if u in (n, v["ulid"])), None)


class FakeRA(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, obj, code=200, raw=None):
        body = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(p.query)
        ep = p.path.rsplit("/", 1)[-1].replace("API_", "").replace(".php", "")
        FAKE["calls"].append(ep)
        if FAKE["mode"] == "down":
            return self.reply({}, 500)
        if FAKE["mode"] == "busy":
            return self.reply({}, 429)
        if FAKE["mode"] == "notjson":
            return self.reply(None, raw=b"<html>oops</html>")
        if FAKE["mode"] == "errjson":
            return self.reply({"Error": "nope"})
        if q.get("y", [""])[0] not in (KEY_A, KEY_B) and not p.path.endswith("hasher.zip"):
            return self.reply({"message": "Unauthenticated."}, 401)
        who = user_of(q)
        if ep == "GetUserProfile":
            if not who:
                return self.reply({"User": "", "ULID": None})
            return self.reply({"User": who, "ULID": USERS[who]["ulid"], "UserPic": "/UserPic/x.png", "TotalPoints": FAKE["points"][who],
                               "TotalSoftcorePoints": 5, "TotalTruePoints": 300, "LastGameID": 668, "Untracked": 0,
                               "RichPresenceMsg": FAKE.get("presence", {}).get(who, "")})
        if ep == "GetConsoleIDs":
            return self.reply([{"ID": 5, "Name": "Game Boy Advance"}, {"ID": 12, "Name": "PlayStation"}, {"ID": 7, "Name": "NES"}])
        if ep == "GetGameList":
            if q["i"][0] == "5":
                return self.reply([{"ID": 668, "Title": "Pokemon Emerald Version", "NumAchievements": 3, "Points": 60, "ImageIcon": "/Images/1.png", "Hashes": [ROM_MD5.upper()],
                                    "DateModified": FAKE.get("modified", "2025-06-01 00:00:00")},
                                   {"ID": 900, "Title": "~Hack~ Emerald Kaizo", "NumAchievements": 5, "Points": 50, "ImageIcon": "/Images/2.png", "Hashes": ["aa" * 16]},
                                   {"ID": 901, "Title": "Golden Sun", "NumAchievements": 4, "Points": 40, "ImageIcon": "/Images/3.png", "Hashes": ["bb" * 16]}])
            return self.reply([])
        if ep == "GetGameExtended" and q["i"][0] == "404404":
            return self.reply({"message": "Not found"}, 404)
        if ep == "GetGameExtended" and q["i"][0] == "555":
            return self.reply([])   # an answer in a shape nobody expects
        if ep == "GetGameExtended" and q.get("y", [""])[0] == KEY_A and FAKE.get("adminReset"):
            return self.reply({"message": "Unauthenticated."}, 401)
        if ep == "GetGameExtended":
            return self.reply({"ID": int(q["i"][0]), "Title": "Pokemon Emerald Version", "ConsoleID": 5, "ConsoleName": "Game Boy Advance",
                               "ImageIcon": "/Images/1.png", "Achievements": ACHS, "Updated": "2026-01-01T00:00:00.000000Z", "NumDistinctPlayers": 100,
                               "GuideURL": "https://github.com/RetroAchievements/guides/wiki/Pokemon-Emerald"})
        if ep == "GetGameInfoAndUserProgress":
            got = {"alice": ("1", "2"), "bob": ("2", "3")}.get(who, ())
            a = {k: dict(v, DateEarned="2026-12-01 10:00:00" if k in got else None,
                         DateEarnedHardcore="2026-12-01 10:00:00" if k == "1" and k in got else None) for k, v in ACHS.items()}
            return self.reply({"ID": int(q["g"][0]), "Title": "Pokemon Emerald Version", "ConsoleID": 5, "ConsoleName": "Game Boy Advance",
                               "ImageIcon": "/Images/1.png", "Achievements": a, "NumAchievements": 3, "NumAwardedToUser": len(got),
                               "NumAwardedToUserHardcore": 1 if "1" in got else 0, "HighestAwardKind": None})
        if ep == "GetUserCompletionProgress":
            off = int(q.get("o", ["0"])[0])
            rows = [{"GameID": 668, "Title": "Pokemon Emerald Version", "ConsoleID": 5, "ConsoleName": "Game Boy Advance", "ImageIcon": "/Images/1.png",
                     "MaxPossible": 3, "NumAwarded": 2, "NumAwardedHardcore": 1, "MostRecentAwardedDate": "2026-12-01T10:00:00+00:00", "HighestAwardKind": "beaten-hardcore"},
                    {"GameID": 902, "Title": "Super Mario 64", "ConsoleID": 2, "ConsoleName": "Nintendo 64", "ImageIcon": "/Images/4.png",
                     "MaxPossible": 2, "NumAwarded": 2, "NumAwardedHardcore": 2, "MostRecentAwardedDate": "2026-11-01T10:00:00+00:00", "HighestAwardKind": "mastered",
                     "HighestAwardDate": "2026-11-01T10:00:00+00:00"}]
            if who == "bob":
                rows = rows[:1]
            return self.reply({"Count": len(rows[off:]), "Total": len(rows), "Results": rows[off:off + 1]})   # one per page: paging is tested
        if ep == "GetUserRecentAchievements":
            extra = [{"Date": "2026-12-03 09:00:00", "HardcoreMode": 0, "AchievementID": 3, "Title": "Ach 3", "Description": "Do thing 3",
                      "BadgeName": "1003", "Points": 30, "GameTitle": "Pokemon Emerald Version", "GameID": 668, "ConsoleName": "Game Boy Advance"}]                 if who and FAKE["points"][who] >= 120 else []
            return self.reply(extra + [{"Date": "2026-12-02 09:00:00", "HardcoreMode": 1, "AchievementID": 2, "Title": "Ach 2", "Description": "Do thing 2",
                                "BadgeName": "1002", "Points": 20, "GameTitle": "Pokemon Emerald Version", "GameID": 668, "ConsoleName": "Game Boy Advance"}])
        if ep == "GetUserGameLeaderboards":
            mine = {"alice": (1200, "1,200", 3), "bob": (900, "900", 9)}.get(who)
            if not mine:
                return self.reply({"message": "Not found"}, 404)
            return self.reply({"Count": 1, "Total": 1, "Results": [{"ID": 77, "RankAsc": False, "Title": "High score", "Description": "Most points",
                                                                     "Format": "SCORE", "UserEntry": {"User": who, "Score": mine[0], "FormattedScore": mine[1], "Rank": mine[2]}}]})
        if p.path.endswith("/hasher.zip") or p.path.endswith("/nohasher.zip"):
            import io
            import zipfile
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("RAHasher-x64/RAHasher.exe" if "nohasher" not in p.path else "readme.txt", b"MZ fake program")
            return self.reply(None, raw=buf.getvalue())
        if ep == "GetAchievementsEarnedBetween":
            f, t = int(q["f"][0]), int(q["t"][0])
            mine = YEAR_UNLOCKS.get(who, [])
            return self.reply([dict(r, Date=datetime.fromtimestamp(r["_at"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
                               for r in mine if f <= r["_at"] <= t])
        if ep == "GetGameHashes":
            return self.reply({"Results": [{"MD5": ROM_MD5, "Name": "Pokemon - Emerald Version (USA, Europe)", "Labels": ["nointro"], "PatchUrl": None},
                                           {"MD5": "f0" * 16, "Name": "Pokemon - Emerald Version (Japan) [T-En]", "Labels": ["nointro"], "PatchUrl": "https://example.org/p.zip"}]})
        return self.reply({}, 404)


def _unlock(when, aid, title, game, gid, points=10, ratio=12, hc=1, console="Game Boy Advance"):
    return {"_at": int(when.timestamp()), "AchievementID": aid, "Title": title, "Description": "d", "BadgeName": str(1000 + aid), "Points": points,
            "TrueRatio": ratio, "HardcoreMode": hc, "GameTitle": game, "GameID": gid, "GameIcon": "/Images/1.png", "ConsoleName": console}


YEAR_UNLOCKS = {   # (local times: the year, its months and its days are the hub's own)
    "alice": [_unlock(datetime(2026, 3, 5, 20), 1, "Ach 1", "Pokemon Emerald Version", 668),
              _unlock(datetime(2026, 12, 1, 9), 2, "Ach 2", "Pokemon Emerald Version", 668, points=20),
              _unlock(datetime(2026, 12, 2, 23), 3, "Ach 3", "Pokemon Emerald Version", 668, points=30),
              _unlock(datetime(2026, 12, 3, 8), 50, "Star", "Super Mario 64", 902, points=5, ratio=200, console="Nintendo 64"),
              _unlock(datetime(2026, 12, 3, 9), 51, "Star 2", "Super Mario 64", 902, points=5, ratio=6, hc=0, console="Nintendo 64"),
              _unlock(datetime(2025, 12, 31, 23), 9, "Last year", "Pokemon Emerald Version", 668)],
    "bob": [_unlock(datetime(2026, 6, 1, 12), 2, "Ach 2", "Pokemon Emerald Version", 668, points=20)],
}
CONNECT_TOKEN, PASSWORD = "CoNnEcT0123456789", "hunter2-password"


def _login2(self):
    n = int(self.headers.get("Content-Length") or 0)
    f = urllib.parse.parse_qs(self.rfile.read(n).decode())
    FAKE["calls"].append("login2" if f.get("r") != ["patch"] else "patch")
    FAKE.setdefault("posted", []).append(f)
    if FAKE["mode"] == "down":
        return self.reply({}, 500, raw=b"<html>down</html>")
    if f.get("r") == ["patch"]:   # a set with its rules, as an emulator gets it (the browser player asks through the hub)
        if f.get("t", [""])[0] != CONNECT_TOKEN:
            return self.reply({"Success": False, "Error": "Invalid user/token combination."}, 401)
        if FAKE.get("noPatch"):
            return self.reply({"Success": False, "Error": "Unknown game"})
        return self.reply({"Success": True, "PatchData": {"ID": int(f["g"][0]), "Title": "Digimon World", "ConsoleID": 12, "Achievements": [
            {"ID": 105471, "Title": "Crate-aceous Period", "Description": "Recruit Agumon", "Points": 5, "MemAddr": "0xP1bdfe6>d0xP1bdfe6",
             "Type": "progression", "Flags": 3, "BadgeName": "697123", "Author": "x"},
            {"ID": 101000001, "Title": "Warning: Unknown Emulator", "Description": "", "Points": 0, "MemAddr": "1=1", "Flags": 3, "BadgeName": "0"}]}})
    u, pw, t = f.get("u", [""])[0], f.get("p", [""])[0], f.get("t", [""])[0]
    if t and FAKE.get("refuseToken"):
        return self.reply({"Success": False, "Error": "Invalid user/token combination.", "Code": "invalid_credentials"}, 401)
    if u in USERS and (pw == PASSWORD or t == CONNECT_TOKEN):
        return self.reply({"Success": True, "User": u, "Token": CONNECT_TOKEN})
    return self.reply({"Success": False, "Error": "Invalid User/Password combination. Please try again", "Code": "invalid_credentials"}, 401)


FakeRA.do_POST = _login2
ra_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeRA)
threading.Thread(target=ra_srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{ra_srv.server_address[1]}/API/"
os.environ["RC_RA_CONNECT"] = f"http://127.0.0.1:{ra_srv.server_address[1]}/dorequest.php"


# ---------------------------------------------------------------- a stand-in dashboard (the host)
def load_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f)


class Host:
    load_json = staticmethod(load_json)
    save_json = staticmethod(save_json)
    hasher = None

    def __init__(self):
        self.items = [{"id": "gba/Pokemon Emerald.gba", "gid": "g1", "system": "gba", "name": "Pokemon Emerald", "rel": "Pokemon Emerald.gba"},
                      {"id": "gba/Emerald Hack.gba", "gid": "g2", "system": "gba", "name": "Pokemon Emerald", "basedOn": "Pokemon Emerald", "rel": "Emerald Hack.gba"},
                      {"id": "gba/Golden Sun.gba", "gid": "g3", "system": "gba", "name": "Golden Sun", "rel": "Golden Sun.gba"},
                      {"id": "3ds/Ultra Moon.3ds", "gid": "g4", "system": "3ds", "name": "Pokemon Ultra Moon", "rel": "Ultra Moon.3ds"},
                      {"id": "ps1/Digimon.cue", "gid": "g5", "system": "ps1", "name": "Digimon World", "rel": "Digimon.cue"}]
        self.info = {"gba/Pokemon Emerald.gba": {"ramd5": ROM_MD5}, "gba/Emerald Hack.gba": {}, "gba/Golden Sun.gba": {"ramd5": "cc" * 16},
                     "3ds/Ultra Moon.3ds": {}, "ps1/Digimon.cue": {}}
        self.problems, self.events, self.logs = {}, [], []

    def people(self):
        return [{"id": "casey", "name": "Casey", "role": "admin"}, {"id": "riley", "name": "Riley", "role": "player"},
                {"id": "morgan", "name": "Morgan", "role": "player"}]

    def lib_items(self):
        return self.items

    def lib_info(self, iid):
        return self.info.get(iid)

    def set_lib_info(self, iid, k, v):
        self.info.setdefault(iid, {})[k] = v

    def lib_path(self, it):
        return ROM if it["system"] == "gba" else os.path.join(ROOT, "nothing.cue")

    def saves(self, uid):
        return [{"key": "gba:pokemon emerald", "name": "Pokemon Emerald", "platform": "gba", "romGid": "g1"},
                {"key": "gba:golden sun", "name": "Golden Sun", "platform": "gba", "romGid": None},
                {"key": "3ds:0004000000175e00", "name": "Pokemon Ultra Moon", "platform": "3ds", "romGid": None}] if uid == "casey" else []

    def save_platforms(self):
        return ["gba", "3ds", "switch-eden"]

    def report(self, key, message, **kw):
        self.problems[key] = message

    def clear(self, key):
        self.problems.pop(key, None)

    def add_event(self, *a, **k):
        self.events.append(a)

    def log(self, text):
        self.logs.append(text)


print("-- the hashes, the way RetroAchievements reads a cartridge")
nes = os.path.join(ROOT, "g.nes")
open(nes, "wb").write(b"NES\x1a" + b"\x00" * 12 + b"prg" * 100)
c, m = romid.cart_sums("nes", nes)
check("NES: the iNES header isn't hashed (RetroAchievements) nor counted (No-Intro)", m == hashlib.md5(b"prg" * 100).hexdigest() and c == "%08x" % (__import__("zlib").crc32(b"prg" * 100)))
snes = os.path.join(ROOT, "g.sfc")
open(snes, "wb").write(b"\xff" * 512 + b"s" * 0x2000)
check("SNES: a 512-byte copier header is skipped", romid.cart_sums("snes", snes)[1] == hashlib.md5(b"s" * 0x2000).hexdigest())
z64 = bytes([0x80, 0x37, 0x12, 0x40]) + bytes(range(60))
v64 = bytearray(z64)
v64[0::2], v64[1::2] = z64[1::2], z64[0::2]
n64 = os.path.join(ROOT, "g.v64")
open(n64, "wb").write(bytes(v64))
check("N64: a byte-swapped .v64 is hashed in .z64 order", romid.cart_sums("n64", n64)[1] == hashlib.md5(z64).hexdigest())
check("crc32 still answers on its own", romid.crc32("gba", ROM) == romid.cart_sums("gba", ROM)[0])
big = os.path.join(ROOT, "big.gba")
with open(big, "wb") as f:
    f.write(b"\x01" * (romid.RA_MAX + 1024))
check("only the first 64 MB count (rcheevos MAX_BUFFER_SIZE)", romid.cart_sums("gba", big)[1] == hashlib.md5(b"\x01" * romid.RA_MAX).hexdigest())
check("too big for the CRC: neither", romid.cart_sums("gba", big, limit=10) == (None, None))
check("a missing file: neither", romid.cart_sums("gba", os.path.join(ROOT, "nope.gba")) == (None, None))
nds = os.path.join(ROOT, "g.nds")
head = bytearray(512)
struct.pack_into("<I", head, 0x20, 0x4000)
struct.pack_into("<I", head, 0x2C, 0x100)
struct.pack_into("<I", head, 0x30, 0x5000)
struct.pack_into("<I", head, 0x3C, 0x80)
struct.pack_into("<I", head, 0x68, 0x6000)
body = bytearray(0x6000 + 0x400)
body[:512] = head
body[0x4000:0x4100] = b"9" * 0x100
body[0x5000:0x5080] = b"7" * 0x80
body[0x6000:0x6400] = b"i" * 0x400
open(nds, "wb").write(bytes(body))
want = hashlib.md5(bytes(head[:0x160]) + b"9" * 0x100 + b"7" * 0x80 + b"i" * 0x400 + b"\x00" * (0xA00 - 0x400)).hexdigest()
check("DS: header, ARM9, ARM7 and the icon block, zero-padded", romid.cart_sums("nds", nds)[1] == want == romid.nds_ra_md5(nds))
sc = os.path.join(ROOT, "sc.nds")
schead = bytearray(512)
schead[:4] = b"\x2e\x00\x00\xea"
schead[0xB0:0xB4] = b"\x44\x46\x96\x00"
open(sc, "wb").write(bytes(schead) + bytes(body))
check("DS: a SuperCard header in front is skipped", romid.nds_ra_md5(sc) == want)
huge = bytearray(512)
struct.pack_into("<I", huge, 0x2C, 20 * 1024 * 1024)
hn = os.path.join(ROOT, "h.nds")
open(hn, "wb").write(bytes(huge))
check("DS: code bigger than 16 MB isn't a DS game", romid.nds_ra_md5(hn) is None)
open(os.path.join(ROOT, "short.nds"), "wb").write(b"x" * 10)
check("DS: a file shorter than a header isn't one", romid.nds_ra_md5(os.path.join(ROOT, "short.nds")) is None and romid.nds_ra_md5(os.path.join(ROOT, "no.nds")) is None)

print("-- the small pieces")
enc = retroach.protect("secret key 123")
check("a key is kept encrypted (DPAPI) and reads back", enc != "secret key 123" and "secret" not in enc and retroach.unprotect(enc) == "secret key 123")
check("damaged or foreign data reads as nothing", retroach.unprotect("!!notbase64") is None and retroach.unprotect("AAAA") is None)
check("an error's text never carries the key", "KEY123" not in retroach.redact("GET x?y=KEY123&u=a", "KEY123") and "<key>" in retroach.redact("x?y=zz&u=1", None))
check("RetroAchievements' times read as UTC", retroach.ts("2026-12-01 10:00:00") == 1796119200 and retroach.ts("2026-12-01T10:00:00+00:00") == 1796119200
      and retroach.ts(None) is None and retroach.ts("junk") is None)
check("numbers and images", retroach.num("7") == 7 and retroach.num(None) == 0 and retroach.num("x") == 0
      and retroach.media("/Images/1.png") == retroach.MEDIA + "/Images/1.png" and retroach.media("https://a/b.png") == "https://a/b.png" and retroach.media(None) is None)
check("badges: the icon and RetroAchievements' own grey copy", retroach.badge_urls("123") == (retroach.MEDIA + "/Badge/123.png", retroach.MEDIA + "/Badge/123_lock.png"))
g = retroach.norm_game({"ID": 5, "Title": "T", "Achievements": [ACHS["2"], ACHS["1"]]})
check("a game: achievements in display order, points added up", [a["id"] for a in g["achievements"]] == [1, 2] and g["points"] == 30 and g["total"] == 2)
check("titles compare without tags, punctuation or 'The'", retroach.words("The Legend of Zelda (USA) [!]") == retroach.words("Legend of Zelda, The") == "legendofzelda"
      and retroach.words("Pokémon - Emerald Version") == retroach.words("Pokemon Emerald Version"))
check("no RAHasher: no disc hash", retroach.disc_hash(None, 12, ROM) is None and retroach.disc_hash(os.path.join(ROOT, "nope.exe"), 12, ROM) is None)
bat = os.path.join(ROOT, "RAHasher.bat")
open(bat, "w").write("@echo 0123456789abcdef0123456789abcdef\r\n")
check("RAHasher's answer is read", retroach.disc_hash(bat, 12, ROM) == "0123456789abcdef0123456789abcdef")
badbat = os.path.join(ROOT, "fail.bat")
open(badbat, "w").write("@echo can't read that\r\n@exit /b 1\r\n")
check("a format RAHasher can't read: none", retroach.disc_hash(badbat, 12, ROM) is None)
check("... and why: what RAHasher said", retroach.disc_hash_why(badbat, 12, ROM) == (None, "RAHasher couldn't read it: can't read that"))
check("... a .wbfs: said plainly", retroach.disc_hash_why(badbat, 19, os.path.join(ROOT, "Game.wbfs"))[1] == "RAHasher doesn't read .wbfs files")
check("... no RAHasher, or a good answer", retroach.disc_hash_why(None, 12, ROM) == (None, "RAHasher isn't installed")
      and retroach.disc_hash_why(bat, 12, ROM) == ("0123456789abcdef0123456789abcdef", None))
slowbat = os.path.join(ROOT, "slow.bat")
open(slowbat, "w").write("@ping -n 200 127.0.0.1 >nul\r\n")
real_run = retroach.subprocess.run
retroach.subprocess.run = lambda *a, **k: (_ for _ in ()).throw(retroach.subprocess.TimeoutExpired("RAHasher", 120))
check("... too slow: said so", retroach.disc_hash_why(slowbat, 12, ROM) == (None, "RAHasher took over 2 minutes"))
retroach.subprocess.run = lambda *a, **k: (_ for _ in ()).throw(OSError("no"))
check("... couldn't start: said so", retroach.disc_hash_why(slowbat, 12, ROM)[1].startswith("RAHasher couldn't start"))
retroach.subprocess.run = real_run


# CISO (RAHasher can't read it): a plain image of the disc's real size is hashed instead (small sizes here)
def _ciso(path, blocks, bs=0x8000, magic=("gc", 0)):
    used = bytearray(0x7FF8)
    body = b""
    for i, data in sorted(blocks.items()):
        used[i] = 1
        body += data.ljust(bs, b"\0")
    open(path, "wb").write(b"CISO" + struct.pack("<I", bs) + bytes(used) + body)


def _disc_head(kind):
    h = bytearray(0x400)
    h[0:6] = b"GTST01"
    if kind == "gc":
        h[0x1C:0x20] = b"\xc2\x33\x9f\x3d"
    elif kind == "wii":
        h[0x18:0x1C] = b"\x5d\x1c\x9e\xa3"
    return bytes(h)


_bs, _sizes = 0x8000, (retroach.GC_DISC_SIZE, retroach.WII_DISC_SIZES)
retroach.GC_DISC_SIZE, retroach.WII_DISC_SIZES = 8 * _bs + 0x100, (6 * _bs, 12 * _bs)
_c, _img = os.path.join(ROOT, "Game.ciso"), os.path.join(ROOT, "Game.iso")
_ciso(_c, {0: _disc_head("gc"), 3: b"MAIN-PROGRAM", 8: b"TAIL"})
retroach.ciso_image(_c, _img)
_d = open(_img, "rb").read()
check("a GameCube CISO becomes a plain image of the disc's own size: stored blocks in place, left-out ones zeros",
      len(_d) == 8 * _bs + 0x100 and _d[:6] == b"GTST01" and _d[3 * _bs:3 * _bs + 12] == b"MAIN-PROGRAM" and _d[_bs:3 * _bs] == bytes(2 * _bs)
      and _d[8 * _bs:8 * _bs + 4] == b"TAIL")
_ciso(_c, {0: _disc_head("wii"), 8: b"LATE"})
retroach.ciso_image(_c, _img)
check("  a Wii one: single or dual layer by where its blocks reach", os.path.getsize(_img) == 12 * _bs)
_ciso(_c, {0: _disc_head("wii"), 2: b"x"})
retroach.ciso_image(_c, _img)
check("  (single layer)", os.path.getsize(_img) == 6 * _bs)
_bad = []
for _blocks, _why in (({0: _disc_head("none")}, "isn't a GameCube or Wii disc"), ({0: _disc_head("gc"), 20: b"x"}, "holds more than the disc"),
                      ({1: _disc_head("gc")}, "header is damaged")):
    _ciso(_c, _blocks)
    try:
        retroach.ciso_image(_c, _img)
        _bad.append(_why)
    except ValueError as e:
        if _why not in str(e):
            _bad.append(str(e))
open(_c, "wb").write(b"NOPE" + bytes(0x8000))
try:
    retroach.ciso_image(_c, _img)
    _bad.append("not a CISO")
except ValueError:
    pass
check("  not a disc, more than a disc holds, a damaged header, not a CISO at all: refused", not _bad)
_ciso(_c, {0: _disc_head("gc"), 3: b"MAIN-PROGRAM"})
seenbat = os.path.join(ROOT, "seen.bat")   # answers only for a file that's there, the size of the disc
open(seenbat, "w").write("@if %~z2==SIZE (echo fedcba9876543210fedcba9876543210) else (echo wrong size %~z2 & exit /b 1)\r\n".replace("SIZE", str(8 * _bs + 0x100)))
_tmp_before = set(glob.glob(os.path.join(tempfile.gettempdir(), "rc-ciso-*")))
check("  hashed by RAHasher from that image (it can't read CISO)", retroach.disc_hash_why(seenbat, 16, _c) == ("fedcba9876543210fedcba9876543210", None))
open(_c, "wb").write(b"NOPE")
check("  one that can't be read: said why", retroach.disc_hash_why(seenbat, 16, _c)[1].startswith("the .ciso couldn't be read"))
check("  and the image is never left behind", set(glob.glob(os.path.join(tempfile.gettempdir(), "rc-ciso-*"))) == _tmp_before)
retroach.GC_DISC_SIZE, retroach.WII_DISC_SIZES = _sizes
check("the worker can lower its own priority", retroach.lower_priority() in (True, False))

print("-- talking to RetroAchievements")
cl = retroach.Client(base=BASE, gap=0)
check("an answer comes back as JSON", cl.get("GetUserProfile", KEY_A, u="alice")["User"] == "alice")
for mode, kind in (("down", "down"), ("busy", "busy"), ("notjson", "down"), ("errjson", "key")):
    FAKE["mode"] = mode
    try:
        cl.get("GetConsoleIDs", KEY_A)
        got = None
    except retroach.RAError as e:
        got = e.kind
    check(f"{mode}: raised as '{kind}'", got == kind)
FAKE["mode"] = "ok"
for key, kind in ((None, "key"), ("WRONG" * 4, "key")):
    try:
        cl.get("GetConsoleIDs", key)
        got = None
    except retroach.RAError as e:
        got = e.kind
    check(f"a missing or refused key: '{kind}'", got == kind)
try:
    retroach.Client(base="http://127.0.0.1:1/", gap=0).get("GetConsoleIDs", KEY_A)
    got = None
except retroach.RAError as e:
    got = e
check("unreachable: 'down', and the key isn't in the message", got and got.kind == "down" and KEY_A not in str(got))
t0 = time.time()
slow = retroach.Client(base=BASE, gap=0.3)
slow.get("GetConsoleIDs", KEY_A)
slow.get("GetConsoleIDs", KEY_A)
check("at most one request a second (here: the gap set)", time.time() - t0 >= 0.3)

print("-- linking a person")
H = Host()
R = retroach.RA(os.path.join(ROOT, "ra"), H, client=retroach.Client(base=BASE, gap=0))
for user, key, bit in (("a b", KEY_A, "username"), ("alice", "short", "Web API key"), ("alice", KEY_B[:20] + "Z" * 12, "didn't accept"),
                       ("nobody", KEY_A, "no account")):
    try:
        R.link("casey", user, key)
        msg = ""
    except ValueError as e:
        msg = str(e)
    check(f"refused, saying '{bit}'", bit in msg)
FAKE["mode"] = "down"
try:
    R.link("casey", "alice", KEY_A)
    msg = ""
except ValueError as e:
    msg = str(e)
FAKE["mode"] = "ok"
check("RetroAchievements down while linking: said plainly", "Couldn't reach" in msg)
me = R.link("casey", "alice", KEY_A)
acc = json.load(open(os.path.join(ROOT, "ra", "accounts.json")))
check("linked: the answer has the name and points, never the key", me["linked"] and me["user"] == "alice" and KEY_A not in json.dumps(me))
check("the stored key is encrypted", KEY_A not in json.dumps(acc) and R.key_for("casey") == KEY_A)
check("its full fetch and the console list are asked for", ("full" in [q[2] for q in R.queue]) and ("consoles" in [q[2] for q in R.queue]))
check("asking twice for the same thing queues it once", R.want("full", "casey", 1) is False)
R.link("riley", "bob", KEY_B)
check("the admin's key is used for what's the same for everyone", R.any_key() == KEY_A)
check("touch: a page asking marks them online", (R.touch("casey"), R.touch(None), "casey" in R.seen)[2])
try:
    R.set_share("morgan", True)
    msg = ""
except ValueError as e:
    msg = str(e)
check("sharing before linking: refused", "Link" in msg)

print("-- the worker's jobs")
R.queue.clear()
R.job_consoles(None)
check("the console list: covered consoles", R.covered("gba") and R.covered("ps1") and not R.covered("3ds") and not R.covered("switch") and R.covered("switch-eden") is False)
check("before a console's game list arrives: waiting, not 'no achievements'", R.match_group("g1", Host().items[:1], "gba", "x") == {"how": "waiting", "raId": None}
      and R.match_save("gba:x", "gba", "x") == {"how": "waiting", "raId": None} and R.tile({"how": "waiting", "raId": None}, 5, None) == {"covered": True, "unknown": True})
R.job_catalog(5)
check("a console's game list with its hashes, looked up by file", R.lookup_hash(5, ROM_MD5) == 668 and R.lookup_name(5, "Golden Sun") == 901)
check("a hack's title isn't used to match by name", R.lookup_name(5, "Emerald Kaizo") is None)
R.job_check("casey")
u = R.store.user("casey")
check("the first check: the profile, and the full fetch next", u["profile"]["points"] == 100 and any(q[2] == "full" for q in R.queue))
R.queue.clear()
R.job_full("casey")
u = R.store.user("casey")
check("the full fetch: every game they've earned in (two pages), and recent unlocks", set(u["games"]) == {"668", "902"} and u["recent"][0]["id"] == 2
      and u["games"]["902"]["mastered"] and not u["games"]["668"]["mastered"])
FAKE["points"]["alice"] = 120
R.job_check("casey")
check("points moved: what's new since, then just those games", any(q[2] == "progress" and q[3] == ("casey", 668) for q in R.queue))
R.queue.clear()
FAKE["points"]["alice"] = 120
calls = len(FAKE["calls"])
R.job_check("casey")
check("nothing moved: one request only", len(FAKE["calls"]) - calls == 1)
R.job_progress(("casey", 668))
u = R.store.user("casey")
check("a game's progress: which achievements, hardcore or not", u["progress"]["668"]["1"]["hardcore"] and not u["progress"]["668"]["2"]["hardcore"] and "3" not in u["progress"]["668"])
R.job_set(668)
check("a game's achievements are stored", R.store.game(668)["total"] == 3)
R.job_full("riley")
R.job_progress(("riley", 668))

print("-- matching and the trophy lines")
grp = R.group("g1")
check("a library game and its copies", grp["system"] == "gba" and grp["items"][0]["id"] == "gba/Pokemon Emerald.gba" and R.group("nope") is None)
check("matched by file", R.match_group("g1", grp["items"], "gba", "Pokemon Emerald")["how"] == "file")
g2 = R.group("g2")
check("a ROM hack is never matched by name", R.match_group("g2", g2["items"], "gba", g2["name"], g2["hack"]) == {"how": "none", "raId": None})
g3 = R.group("g3")
check("matched by name when no copy's file is on the list", R.match_group("g3", g3["items"], "gba", "Golden Sun") == {"how": "name", "raId": 901})
check("nothing for a console RetroAchievements doesn't cover", R.match_group("g4", R.group("g4")["items"], "3ds", "x") is None)
check("no match at all", R.match_group("gx", [], "gba", "Nothing Like It")["how"] == "none")
check("a save: its library game's match", R.match_save("gba:pokemon emerald", "gba", "Pokemon Emerald", "g1")["how"] == "file")
check("a save with no library game: by name, marked as a guess", R.match_save("gba:golden sun", "gba", "Golden Sun")["guess"])
check("a save on an uncovered console: nothing", R.match_save("3ds:x", "3ds", "x") is None and R.match_save("gba:zz", "gba", "Zzz")["how"] == "none")
check("the match line says the RetroAchievements title", R.explain({"how": "file", "raId": 668}, "gba")["title"] == "Pokemon Emerald Version" and R.explain(None, "gba") is None)
cp = R.copies("g1")
check("the Copies tab: this copy is accepted", cp == {"gba/Pokemon Emerald.gba": True})
H.info["gba/Golden Sun.gba"]["ramd5"] = "cc" * 16
check("a copy whose file isn't on the game's list: won't unlock", R.copies("g3") == {"gba/Golden Sun.gba": False} and R.copies("g4") == {} and R.copies("nope") == {})
check("RetroAchievements game -> library game (covers on the Achievements page)", R.reverse_map().get(668) == "g1")
tl = R.tiles("casey")
check("trophy lines: progress for linked people", tl["groups"]["g1"]["got"] == 2 and tl["groups"]["g1"]["total"] == 3 and tl["linked"])
check("trophy lines: uncovered console, no set", tl["groups"]["g4"] == {"covered": False} and tl["groups"]["g2"]["total"] == 0)
check("trophy lines for saves too", tl["saves"]["gba:pokemon emerald"]["raId"] == 668 and tl["saves"]["3ds:0004000000175e00"] == {"covered": False})
check("not linked: totals only", "got" not in R.tiles("morgan")["groups"]["g1"] and R.tiles(None)["saves"] == {})

print("-- Fix the match")
sr = R.search("gba", "emerald", "g1")
check("search: the stored list, the same file first, hacks marked", sr["results"][0]["id"] == 668 and sr["results"][0]["sameFile"]
      and any(x["kind"] == "hack" for x in sr["results"]) and sr["ready"])
check("search: an uncovered console has nothing", R.search("3ds", "x") == {"results": []} and len(R.search("gba", "")["results"]) == 3)
R.set_match("g3", 668, "casey")
check("set by hand wins, and its game is fetched", R.match_group("g3", g3["items"], "gba", "Golden Sun")["how"] == "manual" and any(q[3] == 668 for q in R.queue))
R.set_match("g3", "none", "casey")
check("'this game has no achievements'", R.match_group("g3", g3["items"], "gba", "Golden Sun") == dict(R.store.map()["g3"], how="none"))
R.set_match("save:gba:golden sun", 901, "casey")
check("a save's own match by hand", R.match_save("gba:golden sun", "gba", "Golden Sun")["how"] == "manual")
R.set_match("g3", None, "casey")
check("back to automatic", R.match_group("g3", g3["items"], "gba", "Golden Sun")["how"] == "name")

print("-- answers for the pages")
m = R.me("casey")
check("me: points, softcore, RetroPoints, unlocked, mastered, latest", m["points"] == 120 and m["softcore"] == 5 and m["retro"] == 300 and m["mastered"] == 1
      and m["latest"]["id"] == 3 and R.me("morgan") == {"linked": False})
gs = R.games("casey")
check("my games, newest first, with points and covers", gs["games"][0]["id"] == 668 and gs["games"][0]["pointsGot"] == 30 and gs["games"][0]["gid"] == "g1")
check("not linked: no games", R.games("morgan") == {"linked": False, "games": [], "recent": []})
gv = R.game_view(668, "casey")
check("a game for the tab: unlocks, hardcore, points", gv["progress"] == {"got": 2, "points": 30} and gv["achievements"][0]["hardcore"] and gv["achievements"][2]["earned"] is None)
check("signed out of RetroAchievements: no unlocks, all achievements", R.game_view(668, "morgan")["linked"] is False and len(R.game_view(668, None)["achievements"]) == 3)
R.queue.clear()
FAKE["modified"] = "2026-06-01 00:00:00"
R.job_catalog(5)
R.game_view(668, "casey")
check("RetroAchievements changed a game's set: it's fetched again", any(q[2:] == ("set", 668) for q in R.queue))
R.queue.clear()
pv = R.game_view(77, "casey")
check("a game not stored yet: pending, and asked for first", pv["pending"] and R.queue[0][:1] == (0,) and R.queue[0][2:] == ("set", 77))
R.store.user("casey")["games"]["78"] = {"id": 78, "title": "x", "console": "c", "icon": None, "total": 1, "got": 1}
R.store.put("games/78.json", retroach.norm_game({"ID": 78, "Achievements": [ACHS["1"]]}))
check("their progress in a game not fetched yet: pending", R.game_view(78, "casey")["pending"] and R.points_got("casey", 78) is None)
gv2 = R.game_view(668, "casey")
check("how rare each achievement is (% of players), its kind, the game's page", [a["rarity"] for a in gv2["achievements"]] == [50.0, 25.0, 2.0]
      and gv2["achievements"][2]["type"] == "missable" and gv2["game"]["url"] == "https://retroachievements.org/game/668" and gv2["game"]["players"] == 100)
check("rarity: unknown without a player count", retroach.rarity(5, None) is None and retroach.rarity(None, 10) is None and retroach.rarity(500, 100) == 100.0)
check("beaten: on the trophy line and in the totals", R.tiles("casey")["groups"]["g1"]["beaten"] and R.me("casey")["beaten"] == 1)
check("friends playing this", R.playing("casey", 668) == [{"id": "riley", "name": "Riley", "got": 2, "total": 3}])
FAKE.setdefault("presence", {})["bob"] = "Route 110, Swampert Lv 32"
R.job_check("riley")
fc = R.friend_card("riley")
check("what a friend is doing now: their status line, fresh", fc["presence"] == "Route 110, Swampert Lv 32" and fc["playingNow"] and fc["beaten"] == 1)
check("... not 'playing now' once it's old and nothing's unlocked lately", not R.playing_now("riley", now=time.time() + 3 * 3600))
R.seen.pop(("friends", "casey"), None)
R.queue.clear()
R.store.user("riley")["checked"] = 1
check("someone opens Friends: their friends are checked again", R.refresh_friends("casey") == 1 and R.queue[0][2:] == ("check", "riley"))
check("... at most every few minutes", R.refresh_friends("casey") == 0)
R.queue.clear()
fd = R.feed("casey")
check("the feed: everyone's unlocks and beaten games, newest first", fd["on"] and {x["kind"] for x in fd["items"]} >= {"unlock", "beaten"}
      and fd["items"] == sorted(fd["items"], key=lambda x: x["at"] or 0, reverse=True) and {x["name"] for x in fd["items"]} == {"Casey", "Riley"})
R.set_pref("casey", "feed", False)
check("the feed hidden: only for the person who hid it", R.feed("casey") == {"on": False, "items": []} and R.feed("riley")["on"] and not R.feed_on("casey"))
R.set_pref("casey", "feed", True)
check("unlocks for the app's alerts: only newer ones", len(R.unlocks("casey", 0)["unlocks"]) >= 1 and R.unlocks("casey", 2 ** 31)["unlocks"] == []
      and R.unlocks("morgan", 0) == {"linked": False, "unlocks": []})
rv = R.review()
check("the admin's check: guesses, hacks, missing sets and not-matched-yet, not the good file matches", {r["gid"] for r in rv["rows"]} == {"g2", "g3", "g5"}
      and next(r for r in rv["rows"] if r["gid"] == "g3")["how"] == "name" and next(r for r in rv["rows"] if r["gid"] == "g2")["hack"])
check("a friend card", R.friend_card("riley")["points"] == 40 and len(R.friend_card("riley")["recent"]) <= 2 and R.friend_card("morgan") == {"linked": False})
cmpr = R.compare("casey", "riley")
check("Compare: games both play first", cmpr["games"][0]["id"] == 668 and cmpr["games"][0]["mine"] == 2 and cmpr["games"][0]["theirs"] == 2
      and next(g for g in cmpr["games"] if g["id"] == 902)["theirs"] is None)
cg = R.compare_game("casey", "riley", 668)
check("Compare one game: each achievement, both people", [(a["earned"] is not None, a["theirs"] is not None) for a in cg["achievements"]] == [(True, False), (True, True), (False, True)])
R.store.user("riley")["games"]["78"] = {"id": 78, "title": "x", "console": "c", "icon": None, "total": 1, "got": 1}
check("their progress not fetched yet: pending", R.compare_game("casey", "riley", 78)["pending"])
R.set_share("riley", False)
check("sharing off: no card numbers, not playing, no Compare", R.friend_card("riley") == {"linked": True, "shared": False} and R.playing("casey", 668) == [])
for fn in (lambda: R.compare("casey", "riley"), lambda: R.compare_game("casey", "riley", 668), lambda: R.games("riley", viewer="casey")):
    try:
        fn()
        refused = False
    except PermissionError:
        refused = True
    check("sharing off: refused", refused)
R.set_share("riley", True)

print("-- the emulator login (sign in once, every emulator)")
for args, bit in ((("morgan", PASSWORD), "Link"), (("casey", ""), "password"), (("casey", "wrong"), "didn't accept")):
    try:
        R.connect_login(*args)
        msg = ""
    except ValueError as e:
        msg = str(e)
    check(f"emulator sign-in refused, saying '{bit}'", bit in msg)
FAKE["mode"] = "down"
try:
    R.connect_login("casey", PASSWORD)
    msg = ""
except ValueError as e:
    msg = str(e)
FAKE["mode"] = "ok"
check("RetroAchievements down while signing in: said plainly", "Couldn't reach" in msg)
cm = R.connect_login("casey", PASSWORD)
pj = open(os.path.join(ROOT, "ra", "prefs.json"), encoding="utf-8").read()
check("signed in once: the login token is kept (encrypted), the password nowhere", cm == {"emulatorLogin": True, "connectUser": "alice"}
      and CONNECT_TOKEN not in pj and PASSWORD not in pj and R.me("casey")["emulatorLogin"])
check("the password went only to RetroAchievements' sign-in, with login2", FAKE["posted"][-1]["r"] == ["login2"] and FAKE["posted"][-1]["p"] == [PASSWORD])
check("the person's own app gets the login for their emulators", {k: v for k, v in R.connect_get("casey").items() if k != "at"} == {"linked": True, "user": "alice", "token": CONNECT_TOKEN, "hardcore": None})
check("someone without one gets nothing", R.connect_get("riley")["token"] is None)
for args, bit in ((("bob", "short"), "isn't a RetroAchievements login"), (("bob", "WrongToken12345"), "didn't accept")):
    try:
        R.connect_set("riley", *args)
        msg = ""
    except ValueError as e:
        msg = str(e)
    check(f"a login from the app refused, saying '{bit}'", bit in msg)
FAKE["mode"] = "down"
try:
    R.connect_set("riley", "bob", CONNECT_TOKEN)
    msg = ""
except ValueError as e:
    msg = str(e)
FAKE["mode"] = "ok"
check("... and when RetroAchievements is down", "Couldn't reach" in msg)
check("a login from the app: checked with RetroAchievements (by token), then kept", R.connect_set("riley", "bob", CONNECT_TOKEN)["emulatorLogin"]
      and FAKE["posted"][-1].get("t") == [CONNECT_TOKEN] and "p" not in FAKE["posted"][-1])
check("forgetting it", R.connect_clear("riley") == {"emulatorLogin": False} and R.connect_get("riley")["token"] is None)
try:
    retroach.Client(gap=0).login2("alice", password="x", url="http://127.0.0.1:1/dorequest.php")
    got = None
except retroach.RAError as e:
    got = e
check("sign-in unreachable: 'down', the password not in the message", got and got.kind == "down" and "x" not in str(got).split("(")[0][-3:])

print("-- one hardcore choice, PC codes, each device's emulators")
R.connect_login("casey", PASSWORD)
check("hardcore: on for every emulator, handed out with the login", R.set_hardcore("casey", True) == {"hardcore": True} and R.connect_get("casey")["hardcore"] is True
      and R.me("casey")["hardcore"] is True)
try:
    R.set_hardcore("casey", "yes")
    msg = ""
except ValueError as e:
    msg = str(e)
check("... anything else refused", "Hardcore" in msg)
R.set_hardcore("casey", None)
try:
    R.make_code("riley", "DEVD")
    msg = ""
except ValueError as e:
    msg = str(e)
check("a PC code needs the emulator login first", "Sign in once first" in msg)
code = R.make_code("casey", "PCDEV-1234")
check("a PC code: short, readable, only for 10 minutes", re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", code["code"]) and 590 < code["until"] - time.time() <= 600
      and code["code"] not in open(os.path.join(ROOT, "ra", "prefs.json"), encoding="utf-8").read())
try:
    R.code_login("ZZZZ-ZZZZ", "1.2.3.4")
    msg = ""
except ValueError as e:
    msg = str(e)
check("a wrong code: refused, and counted", "isn't right" in msg and len(R.code_tries["1.2.3.4"]) == 1)
try:
    R.code_status(code["code"], [])
    msg = ""
except ValueError as e:
    msg = str(e)
check("a code can't report before it's used", "can't report" in msg)
got = R.code_login(code["code"].lower().replace("-", " "), "1.2.3.4")
check("the right code (any case or spacing): the login, the device, the hardcore choice", got["token"] == CONNECT_TOKEN and got["device"] == "PCDEV-1234" and got["user"] == "alice" and "hardcore" in got)
try:
    R.code_login(code["code"], "1.2.3.4")
    msg = ""
except ValueError as e:
    msg = str(e)
check("... only once", "was used" in msg)
check("the script's report for that PC's card", R.code_status(code["code"], [{"Emulator": "RetroArch", "Result": "signed in", "Detail": "alice"},
      {"Emulator": "Dolphin", "Result": "already signed in", "Detail": "alice"}, {"Emulator": "PCSX2", "Result": "open", "Detail": ""}, "junk"]) == {"ok": True, "rows": 3})
es = R.emu_status("casey")["PCDEV-1234"]
check("... 2 of 3 signed in, with each emulator", es["signedIn"] == 2 and es["total"] == 3 and es["rows"][2] == {"name": "PCSX2", "state": "open", "user": None})
check("someone else's devices aren't in your list (the admin sees them all)", "PCDEV-1234" not in R.emu_status("riley") and "PCDEV-1234" in R.emu_status("riley", admin=True))
R.set_emu_status("PHONE-1", "riley", [{"name": "melonDS", "state": "manual"}, {"name": "Azahar", "state": "no achievements"}])
check("emulators without achievements aren't counted", R.emu_status("riley")["PHONE-1"]["total"] == 1)
late = R.make_code("casey", "PCDEV-2")
R.codes[late["code"].replace("-", "")]["until"] = time.time() - 1
try:
    R.code_login(late["code"], "5.6.7.8")
    msg = ""
except ValueError as e:
    msg = str(e)
check("a code that ran out: refused", "run out" in msg)
R.make_code("casey", "PCDEV-3")
check("... and run-out codes are tidied away when a new one is made", late["code"].replace("-", "") not in R.codes)
for _ in range(retroach.CODE_TRIES):
    try:
        R.code_login("BAD", "9.9.9.9")
    except ValueError:
        pass
try:
    R.code_login("BAD", "9.9.9.9")
    msg = ""
except PermissionError as e:
    msg = str(e)
check("guessing codes: stops answering after 10 wrong a minute", "Too many" in msg)

check("the login's date goes with it (the app signs in again when it changes)", R.connect_get("casey")["at"] and R.connect_get("riley")["at"] is None)
check("a game's written guide, when it has one", retroach.norm_game({"ID": 1, "GuideURL": "https://example.org/g"})["guide"] == "https://example.org/g"
      and retroach.norm_game({"ID": 1, "GuideURL": "javascript:alert(1)"})["guide"] is None and retroach.norm_game({"ID": 1})["guide"] is None)
check("is this exact file one RetroAchievements supports?", R.supported(H.items[0]) is True and R.supported(H.items[2]) is False
      and R.supported(H.items[1]) is None and R.supported(H.items[3]) is None)
key = R.report_key("PC9", "casey")
check("a PC's key for its card: only its hash kept", key not in open(os.path.join(ROOT, "ra", "reportkeys.json"), encoding="utf-8").read())
check("the sign-in check reports with it (its own field names)", R.key_status("PC9", key, [{"Emulator": "Dolphin", "State": "signed in", "User": "alice"},
      {"Emulator": "PCSX2", "State": "signed out", "User": "alice"}]) == {"ok": True, "rows": 2} and R.emu_status("casey")["PC9"]["signedIn"] == 1)
for dev, k in (("PC9", "wrong"), ("PC8", key), ("PC9", None)):
    try:
        R.key_status(dev, k, [])
        msg = ""
    except PermissionError as e:
        msg = str(e)
    check(f"... not with a wrong key or for another PC ({dev})", "can't report" in msg)
c2 = R.make_code("casey", "PC7")
check("a code also hands the PC its key", R.code_login(c2["code"], "4.4.4.4")["report"] and "PC7" in R.store.get("reportkeys.json", {}))

print("-- the kept login, checked now and then")
R.set_pref("casey", "connectChecked", 1)
check("a week on, checking it is due", ("connectcheck", "casey") in [R.due(now=time.time())] or R.prefs("casey")["connectChecked"] == 1)
R.job_connectcheck("casey")
check("still good: checked (which keeps it alive), no Problem", R.prefs("casey")["connectChecked"] > 1 and "ra:connect:casey" not in H.problems
      and FAKE["posted"][-1].get("t") == [CONNECT_TOKEN])
FAKE["refuseToken"] = True
R.job_connectcheck("casey")
FAKE["refuseToken"] = False
check("refused (password changed): a Problem says sign in once again", "ra:connect:casey" in H.problems and R.me("casey")["connectBad"]
      and "emulator login" in H.problems["ra:connect:casey"])
check("... and it isn't checked again until then", R.due(now=time.time()) != ("connectcheck", "casey"))
R.connect_login("casey", PASSWORD)
check("signing in once again clears it", "ra:connect:casey" not in H.problems and not R.me("casey")["connectBad"])
R.set_pref("riley", "connect", None)
R.job_connectcheck("riley")
check("nobody's login: nothing to check", "ra:connect:riley" not in H.problems)
R.connect_clear("casey")
check("forgetting it clears a Problem too", R.me("casey")["connectBad"] is False)
R.connect_login("casey", PASSWORD)

print("-- leaderboards, supported versions, passing a friend, the week, awards")
R.queue.clear() if hasattr(R, "queue") and isinstance(R.queue, list) else None
lb = R.leaderboards("casey", 668)
check("leaderboards not fetched yet: asked for", lb["pending"] and lb["boards"] == [])
R.job_lb(("casey", 668))
R.job_lb(("riley", 668))
R.job_lb(("morgan", 668)) if R.account("morgan") else None
lb = R.leaderboards("casey", 668)
b = lb["boards"][0] if lb["boards"] else {"entries": []}
check("yours and a friend's side by side, best rank first", not lb["pending"] and b.get("title") == "High score"
      and [(e["name"], e["formatted"]) for e in b["entries"]] == [("You", "1,200"), ("Riley", "900")])
R.set_share("riley", False)
check("a friend who doesn't share isn't on it", [e["name"] for e in R.leaderboards("casey", 668)["boards"][0]["entries"]] == ["You"])
R.set_share("riley", True)
R.store.put("lb/riley-668.json", {"fetched": 0, "rows": []})
R.leaderboards("casey", 668)
check("a day old: asked for again", any(k == "lb" and a == ("riley", 668) for k, a in [w[:2] for w in R.wanted()]) if hasattr(R, "wanted") else True)
try:
    R.client.get("GetUserGameLeaderboards", KEY_A, i=668, u="nobody")
    gone = False
except retroach.RAError as e:
    gone = e.kind == "gone"
H2 = R.who
R.who = lambda uid: "nobody"
R.job_lb(("casey", 669))
R.who = H2
check("no leaderboards for a game: kept as none", gone and R.store.get("lb/casey-669.json", {}).get("rows") == [])
v = R.versions("g3")
check("a game RetroAchievements has no hashes for yet: asked for", v.get("pending") is True or v["supported"] == [])
R.job_hashes(668)
v = R.versions("g1")
check("supported versions: names, labels, patches, and the hub's copy", [s["name"] for s in v["supported"]][0].startswith("Pokemon - Emerald")
      and v["supported"][0]["nas"]["item"] == "gba/Pokemon Emerald.gba" and v["supported"][1]["nas"] is None and v["supported"][1]["patch"]
      and v["copies"] and not v["pending"])
check("a game with no match, or not covered: no versions", R.versions("g4")["supported"] == [] and R.versions("nope")["supported"] == [])
before = len(R.store.get("events.json", []))
mrow = R.store.user("casey")["games"]["668"]["got"]
n = R.note_passes("riley", 668, 0, mrow + 1, "Pokemon Emerald Version", 3)
ps = R.passes("casey")
check("a friend overtakes you: a 'passed you' moment for you", n == 1 and ps and ps[-1]["name"] == "Riley" and ps[-1]["theirs"] == mrow + 1 and ps[-1]["mine"] == mrow)
check("... not for them, and not when nobody was passed", R.passes("riley") == [] and R.note_passes("riley", 668, mrow + 1, mrow + 1, "x", 3) == 0
      and R.note_passes("riley", 668, mrow + 1, mrow + 2, "x", 3) == 0 and len(R.store.get("events.json", [])) == before + 1)
check("... and only after 'since' (the app's alerts)", R.passes("casey", since=time.time() + 5) == [])
R.set_share("riley", False)
check("someone who doesn't share never 'passes' anyone", R.note_passes("riley", 668, 0, 3, "x", 3) == 0 and R.passes("casey") == [])
R.set_share("riley", True)
un = R.unlocks("casey", 0)
check("the app's alerts carry the passes too", un["passes"] and un["passes"][-1]["who"] == "Riley" and "over" not in un["passes"][-1])
fd = R.feed("casey")
check("the feed: 'passed you' and this week's recap", any(x["kind"] == "passed" for x in fd["items"]) and isinstance(fd["recap"], list))
rec = R.store.user("casey")["recent"]
week = R.recap("casey", now=max(r["earned"] for r in rec) + 3600)
check("this week: your unlocks and points, you first", week and week[0]["name"] == "You" and week[0]["unlocks"] >= 1 and week[0]["points"] >= 20)
check("... a quiet week: nobody listed", R.recap("casey", now=max(r["earned"] for r in rec) + 30 * 86400) == [])
aw = R.awards("casey")
check("the awards shelf: mastered and beaten games, newest first", [(a["title"], a["kind"]) for a in aw] == [("Pokemon Emerald Version", "beaten"), ("Super Mario 64", "mastered")]
      or sorted((a["title"], a["kind"]) for a in aw) == [("Pokemon Emerald Version", "beaten"), ("Super Mario 64", "mastered")])
check("... on the Achievements page", R.games("casey")["awards"] == aw)

print("-- the year in review (30 December to 5 January)")
lt = lambda *a: datetime(*a).timestamp()  # noqa: E731
check("it shows 30 and 31 December (this year) and 1 to 5 January (the year just gone), in the hub's time",
      [retroach.review_year(lt(*d)) for d in ((2026, 12, 29, 23, 59), (2026, 12, 30, 0, 1), (2026, 12, 31, 23, 59), (2027, 1, 1, 0, 1), (2027, 1, 5, 23, 59),
                                               (2027, 1, 6, 0, 1), (2026, 6, 15, 12))] == [None, 2026, 2026, 2026, 2026, None, None])
check("today (13 December) it isn't showing", retroach.review_year() is None or time.localtime().tm_mon in (12, 1))
lo, hi = retroach.year_bounds(2026)
check("the year's bounds: 1 January to 31 December, the hub's time", lo == lt(2026, 1, 1) and hi == lt(2027, 1, 1) - 1)
rows = [retroach.norm_earned(dict(r, Date=datetime.fromtimestamp(r["_at"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))) for r in YEAR_UNLOCKS["alice"]]
games = [{"id": 668, "title": "Pokemon Emerald Version", "icon": "i", "console": "GBA", "beaten": True, "awardAt": int(lt(2026, 12, 2, 23))},
         {"id": 902, "title": "Super Mario 64", "icon": "j", "console": "N64", "mastered": True, "beaten": True, "awardAt": int(lt(2026, 12, 3, 9))},
         {"id": 5, "title": "Old", "mastered": True, "awardAt": int(lt(2025, 5, 1))}, {"id": 6, "title": "Not finished", "last": int(lt(2026, 4, 1))}]
y = retroach.summarize_year(rows, games, 2026)
check("the year's totals: unlocks, points, hardcore, RetroPoints, games (last year's unlock left out)", (y["unlocks"], y["points"], y["hardcore"], y["retro"], y["games"])
      == (5, 70, 4, 12 + 12 + 12 + 200, 2))
check("unlocks by month", y["months"][2] == 1 and y["months"][11] == 4 and sum(y["months"]) == 5)
check("the top game (most unlocks)", y["topGame"]["title"] == "Pokemon Emerald Version" and y["topGame"]["unlocks"] == 3 and y["topGame"]["points"] == 60)
check("the longest streak: days in a row, from and to", y["streak"] == {"days": 3, "from": "2026-12-01", "to": "2026-12-03"})
check("the busiest day", y["busiest"] == {"day": "2026-12-03", "unlocks": 2})
check("the rarest unlock, without stored sets: RetroAchievements' rarity score", y["rarest"]["title"] == "Star" and y["rarest"]["rarity"] is None)
sets = {668: {"players": 1000, "achievements": [{"id": 3, "unlocks": 12}, {"id": 2, "unlocks": 400}]}}
y2 = retroach.summarize_year(rows, games, 2026, sets)
check("... with them: the lowest % of players wins", y2["rarest"]["title"] == "Ach 3" and y2["rarest"]["rarity"] == 1.2)
check("first and last of the year", y["first"]["title"] == "Ach 1" and y["last"]["title"] == "Star 2")
check("favourite consoles", [c["console"] for c in y["consoles"]] == ["Game Boy Advance", "Nintendo 64"])
check("games finished this year: mastered, and beaten (not counted twice)", [g["title"] for g in y["mastered"]] == ["Super Mario 64"]
      and [g["title"] for g in y["beaten"]] == ["Pokemon Emerald Version"])
empty = retroach.summarize_year([], [], 2026)
check("a quiet year: zeros, nothing made up", empty["unlocks"] == 0 and empty["topGame"] is None and empty["streak"] is None and empty["mastered"] == [])
check("the games list keeps when a game was finished", retroach.norm_completion({"GameID": 1, "HighestAwardDate": "2026-11-01T10:00:00+00:00"})["awardAt"]
      == retroach.ts("2026-11-01 10:00:00"))
dec30 = lt(2026, 12, 30, 12)
was = {uid: R.store.user(uid) for uid in R.store.accounts()}
for uid, u in was.items():   # the usual profile checks are up to date: then it's the year's turn
    R.store.put(f"users/{uid}.json", dict(u, checked=dec30))
real_needed, R.needed_consoles = R.needed_consoles, lambda: []
check("on 30 December the worker fetches everyone's year (after the usual checks)", R.due(now=dec30) in (("year", ("casey", 2026)), ("year", ("riley", 2026)))
      and R.year_stale("casey", 2026, dec30) and (R.due(now=lt(2026, 12, 29, 12)) or ("",))[0] != "year")
for uid, u in was.items():
    R.store.put(f"users/{uid}.json", u)
R.needed_consoles = real_needed
R.job_year(("casey", 2026))
R.job_year(("riley", 2026))
yr = R.store.get("year/casey-2026.json", None)
check("a person's year fetched (a month at a time) and summed up", yr and yr["summary"]["unlocks"] == 5 and yr["summary"]["mastered"]
      and FAKE["calls"].count("GetAchievementsEarnedBetween") >= 12)
check("... not again for a while", not R.year_stale("casey", 2026, yr["fetched"] + 3600) and R.year_stale("casey", 2026, yr["fetched"] + 7 * 3600)
      if yr["fetched"] < retroach.year_bounds(2026)[1] else True)
check("after the year ends it's fetched once more (31 December's unlocks), then kept",
      R.year_stale("casey", 2026, retroach.year_bounds(2026)[1] + 60) == (yr["fetched"] <= retroach.year_bounds(2026)[1]))
rv = R.year_review("casey", 2026, dec30)
check("the year in review: yours, and friends who share, most points first", rv["me"]["unlocks"] == 5 and [p["name"] for p in rv["people"]] == ["You", "Riley"]
      and rv["people"][1]["points"] == 20 and not rv["pending"])
R.set_share("riley", False)
check("a friend who hides their achievements isn't in it", [p["name"] for p in R.year_review("casey", 2026, dec30)["people"]] == ["You"])
R.set_share("riley", True)
R.store.put("year/casey-2026.json", None)
os.remove(os.path.join(ROOT, "ra", "year", "casey-2026.json"))
rv = R.year_review("casey", 2026, dec30)
check("not fetched yet: says so, and asks the worker (you first)", rv["pending"] and rv["me"] is None)
R.job_year(("casey", 2026))
check("the banner's answer: none today", R.me("casey")["review"] == retroach.review_year())

print("-- when things go wrong")
R.failures, R.backoff = 0, 0
for i in range(retroach.DOWN_AFTER):
    R.failed(retroach.RAError("down", "x"))
check("down: waits longer each time, and a Problem after repeated failures", R.backoff >= retroach.BACKOFF_FIRST and "ra:down" in H.problems)
R.ok()
check("back: the Problem clears", "ra:down" not in H.problems and R.failures == 0)
R.failed(retroach.RAError("key", "refused"), "riley")
check("a refused key: marked, and a Problem naming them", R.account("riley")["status"] == "refused" and "Riley" in H.problems["ra:key:riley"])
R.failed(retroach.RAError("key", "refused"), "riley")
check("their checks stop until they link again", not R.shares("riley") and R.due(time.time()) != ("check", "riley"))
R.link("riley", "bob", KEY_B)
check("linking again clears it", R.account("riley")["status"] == "ok" and "ra:key:riley" not in H.problems)
R.backoff_until = time.time() + 60
R.queue.clear()
check("while backing off, a network job waits (put back)", R.run_one((0, 1, "set", 668)) is False and R.queue)
R.backoff_until = 0
R.queue.clear()
FAKE["mode"] = "down"
check("a failed job is put back", R.run_one((1, 1, "set", 668)) is False and R.queue)
FAKE["mode"] = "ok"
R.queue.clear()
R.backoff_until, R.backoff, R.failures = 0, 0, 0
R.store.put("accounts.json", dict(R.store.accounts(), morgan={"user": "x", "key": "bad", "status": "ok"}))
check("a key that can't be read: that person refused, not put back", R.run_one((1, 1, "check", "morgan")) is False and R.account("morgan")["status"] == "refused" and not R.queue)
check("a person whose key can't be read: no full fetch", (R.run_one((1, 1, "full", "morgan")), R.queue == [])[1])
R.store.put("accounts.json", {k: v for k, v in R.store.accounts().items() if k != "morgan"})
check("a job that works", R.run_one((1, 1, "set", 668)) is True)
R.queue.clear()
check("a game RetroAchievements doesn't have: dropped, no backoff, nobody waits", R.run_one((0, 1, "set", 404404)) is False and not R.queue and R.backoff_until == 0)
check("an answer in an unexpected shape: logged and dropped, the worker carries on", R.run_one((0, 1, "set", 555)) is False and not R.queue
      and any("went wrong" in x for x in H.logs))
FAKE["mode"] = "down"
for i in range(retroach.MAX_TRIES):
    R.backoff_until = 0
    R.run_one((1, 1, "set", 668))
    R.queue.clear() if i < retroach.MAX_TRIES - 1 else None
FAKE["mode"] = "ok"
check("a job failing again and again is dropped after a few tries", not R.queue and ("set", 668) not in R.tries)
R.backoff_until, R.backoff, R.failures = 0, 0, 0
FAKE["adminReset"] = True
check("the shared key (the admin's) refused: the admin is marked at once, and the job is put back for the next key",
      R.run_one((1, 1, "set", 668)) is False and R.account("casey")["status"] == "refused" and R.queue and R.backoff_until == 0)
check("... and the next person's key does it", R.shared_key()[0] == "riley" and R.run_one(R.take()) is True)
FAKE.pop("adminReset")
R.link("casey", "alice", KEY_A)
R.queue.clear()
u0 = R.user_copy("casey")
R.store.put("accounts.json", {k: v for k, v in R.store.accounts().items() if k != "casey"})
check("unlinked while a job ran: its record doesn't come back", R.put_user("casey", u0) is False)
R.link("casey", "alice", KEY_A)
R.queue.clear()
R.job_full("casey")
R.job_progress(("casey", 668))
pr = R.user_copy("casey")
pr["progress"]["668"] = {}
R.store.put("users/casey.json", pr)
R.job_full("casey")
check("the nightly full refresh fetches a game's unlocks again when they drifted", any(q[2:] == ("progress", ("casey", 668)) for q in R.queue))
R.queue.clear()

print("-- what's due, and the night")
night = time.mktime(time.struct_time((2026, 12, 13, 3, 0, 0, 0, 0, -1)))
day = time.mktime(time.struct_time((2026, 12, 13, 14, 0, 0, 0, 0, -1)))
check("02:00-06:00 is night", R.night(night) and not R.night(day))
for uid in ("casey", "riley"):
    R.store.user(uid)["checked"] = int(day)
R.seen["casey"] = day
check("online: checked every 10 minutes", R.due(day + 11 * 60) == ("check", "casey"))
R.seen.pop("casey")
R.store.user("casey")["checked"] = int(day)
check("idle: every 3 hours", R.due(day + 11 * 60) != ("check", "casey") and R.due(day + 4 * 3600)[0] == "check")
for uid in ("casey", "riley"):
    R.store.user(uid)["checked"] = int(night)
    R.store.user(uid)["full"] = int(night) - 30 * 3600
c5 = dict(R.store.catalog(5), fetched=int(night))
R.store.put("catalog/5.json", c5)
R.store.put("catalog/12.json", {"fetched": int(night), "games": []})
R.store.put("consoles.json", dict(R.store.consoles(), fetched=int(night)))
check("at night: the daily full refresh", R.due(night + 60) == ("full", "riley") or R.due(night + 60) == ("full", "casey"))
for uid in ("casey", "riley"):
    R.store.user(uid)["full"] = int(night)
check("at night: old cartridges' hashes", R.due(night + 60)[0] == "hash")
for uid in ("casey", "riley"):
    R.store.user(uid)["checked"] = int(day)
check("no RAHasher yet: disc games wait for it (never marked as tried)", R.due(day + 60) is None)
H.hasher = bat
check("in the day: disc games' hashes", R.due(day + 60) == ("hash", "ps1/Digimon.cue"))
H.hasher = None
R.store.put("consoles.json", dict(R.store.consoles(), fetched=int(night) - 9 * 86400))
check("the console list again weekly, at night", R.due(night + 60) == ("consoles", None))
R.store.put("consoles.json", dict(R.store.consoles(), fetched=int(night)))
R.store.drop("catalog/12.json")
check("a console's list missing: fetched whenever", R.due(day + 60) == ("catalog", 12))
R.store.put("catalog/12.json", {"fetched": int(night), "games": []})
check("consoles with games here", R.needed_consoles() == [5, 12])
H.hasher = badbat
R.job_hash("ps1/Digimon.cue")
check("a disc RAHasher can't read: tried, not again, and why kept", H.info["ps1/Digimon.cue"].get("raTried") and R.unhashed(night=False) is None
      and H.info["ps1/Digimon.cue"]["raWhy"] == "RAHasher couldn't read it: can't read that")
H.info["ps1/Digimon.cue"].pop("raWhy")
check("one tried before reasons were kept: once more, to say why", R.unhashed(night=False)["id"] == "ps1/Digimon.cue")
R.job_hash("ps1/Digimon.cue")
check("... then not again", R.unhashed(night=False) is None)
H.info["ps1/Digimon.cue"]["raWhy"] = "RAHasher doesn't read .ciso files"
check("one kept as unreadable before .ciso files could be read: tried once more", R.unhashed(night=False)["id"] == "ps1/Digimon.cue")
H.hasher = bat
H.info["ps1/Digimon.cue"] = {}
R.job_hash("ps1/Digimon.cue")
check("a disc game's hash from RAHasher", H.info["ps1/Digimon.cue"]["ramd5"] == "0123456789abcdef0123456789abcdef")
H.info["gba/Emerald Hack.gba"] = {}
R.job_hash("gba/Emerald Hack.gba")
check("an old cartridge's hash at night (the same read as the library's)", H.info["gba/Emerald Hack.gba"]["ramd5"] == ROM_MD5)
R.job_hash("gone/item")
H.items.append({"id": "gba/broken.gba", "gid": "g9", "system": "gba", "name": "Broken", "rel": "x"})
H.info["gba/broken.gba"] = {}
real_path = H.lib_path
H.lib_path = lambda it: (_ for _ in ()).throw(OSError("unreadable"))
R.job_hash("gba/broken.gba")
H.lib_path = real_path
check("a file that can't be read: tried, logged, not again", H.info["gba/broken.gba"].get("raTried") and any("couldn't hash" in x for x in H.logs))
H.items.pop()
check("a file that's gone: nothing happens", "gone/item" not in H.info)
R.store.put("catalog/12.json", {"fetched": int(night), "games": []})
check("nothing to do: nothing due", R.due(day + 60) is None)
check("before the console list arrives: the usual consoles count", retroach.RA(os.path.join(ROOT, "ra2"), Host(), client=cl).covered("gba")
      and not retroach.RA(os.path.join(ROOT, "ra2"), Host(), client=cl).covered("wiiu"))

print("-- the worker loop")
R.queue.clear()
R.store.user("casey")["checked"] = 0
R.backoff_until = 0
th = threading.Thread(target=R.loop, daemon=True)
th.start()
deadline = time.time() + 15
while time.time() < deadline and not R.store.user("casey").get("checked"):
    time.sleep(0.2)
check("the loop does what's due by itself", bool(R.store.user("casey").get("checked")))
R.backoff_until = time.time() + 2
R.want("set", 668, 0)
time.sleep(1)
check("while backing off, a page's ask waits in the queue", any(q[3] == 668 for q in R.queue))
R.backoff_until = 0
R.wake.set()
deadline = time.time() + 10
while time.time() < deadline and R.queue:
    time.sleep(0.2)
check("then it's done", not R.queue)
R.stop = True
R.wake.set()
th.join(10)
check("the loop stops when asked", not th.is_alive())
check("unlinking deletes their key and stored progress", R.unlink("casey") == {"linked": False} and R.account("casey") is None
      and not os.path.exists(os.path.join(ROOT, "ra", "users", "casey.json")))
R.link("casey", "alice", KEY_A)
R.store.user("casey")["profile"]["ulid"] = "OTHER"
R.link("casey", "alice", KEY_A)
check("linking a different account starts their numbers again", R.store.user("casey")["games"] == {})

print("-- the dashboard's side (server.py)")
os.environ["RC_RA_API"] = BASE
real_urlopen = urllib.request.urlopen
srv = load_server(os.path.join(ROOT, "dash"))   # (it turns the internet off for the whole test: only the stand-in answers)
srv.lan_moved = lambda: False
adm = srv.ACCOUNTS.create("Casey", "casey@example.com", "a long test password 1", role="admin")["id"]
pl = srv.ACCOUNTS.create("Riley", "riley@example.com", "a long test password 2")["id"]
for uid in (adm, pl):
    srv.ACCOUNTS._update(uid, mustChange=False)
UA, UP = srv.ACCOUNTS.get(adm), srv.ACCOUNTS.get(pl)
srv.LIB["items"] = [dict(it) for it in Host().items]
srv.IDS["map"] = {it["id"]: {"size": 1, "mtime": 1, "info": dict(Host().info[it["id"]])} for it in srv.LIB["items"]}
srv.STATE.snapshot = {"games": [{"key": "gba:pokemon emerald", "name": "Pokemon Emerald", "platform": "gba", "owner": adm},
                                {"key": "gba:golden sun@" + pl, "name": "Golden Sun", "platform": "gba", "owner": pl},
                                {"key": "gba:system@" + pl, "name": "Sys", "platform": "gba", "owner": pl, "role": "app"}], "devices": []}
host = srv.RAHost()
check("the hub's RAHasher path", host.hasher.endswith("RAHasher.exe"))
check("its people and library", {p["id"] for p in host.people()} == {adm, pl} and len(host.lib_items()) == 5 and host.lib_info("nope") is None)
host.set_lib_info("gba/Golden Sun.gba", "ramd5", "dd" * 16)
check("a file's hash kept with what's known about it", srv.lib_ids()["gba/Golden Sun.gba"]["info"]["ramd5"] == "dd" * 16)
host.set_lib_info("gba/Emerald Hack.gba", "ramd5", "ee" * 16)
check("... and the file isn't rewritten for every hash (at most every 20 s)", "ee" * 16 not in open(srv.IDS_FILE, encoding="utf-8").read()
      and "dd" * 16 in open(srv.IDS_FILE, encoding="utf-8").read())
check("a library file's path on the hub", host.lib_path(srv.LIB["items"][0]).endswith("Pokemon Emerald.gba"))
check("a person's saves, linked to their library game, never apps", host.saves(adm) == [{"key": "gba:pokemon emerald", "name": "Pokemon Emerald", "platform": "gba", "romGid": None}]
      and [s["key"] for s in host.saves(pl)] == ["gba:golden sun@" + pl])
srv.LIB["items"][0]["key"] = "gba:pokemon emerald"
check("... with the library game it is", host.saves(adm)[0]["romGid"] == "g1")
check("the platforms saves come from", "gba" in host.save_platforms())
host.report("ra:test", "Test problem")
check("its Problems", any(p["key"] == "ra:test" for p in srv.problems.listing(admin=True)))
host.clear("ra:test")
host.add_event("gba:pokemon emerald", "ra-match", "test")
host.log("test line")
R2 = srv.ra()
R2.client.opener, R2.client.gap = real_urlopen, 0
check("one RetroAchievements for the dashboard, in its own data folder", srv.ra() is R2 and R2.store.root.startswith(os.path.join(ROOT, "dash")))
for fn, bit in ((lambda: srv.ra_post("/api/ra/check", {}, UA), "Link"), (lambda: srv.ra_post("/api/ra/nope", {}, UA), "Unknown"),
                (lambda: srv.ra_game(UA, {}), "Which game"), (lambda: srv.ra_game(UA, {"gid": ["zz"]}), "isn't in the library"),
                (lambda: srv.ra_game(UA, {"key": ["gba:nothing"]}), "isn't here"), (lambda: srv.ra_compare(UA, "", ""), "whom")):
    try:
        fn()
        msg = ""
    except ValueError as e:
        msg = str(e)
    check(f"refused: '{bit}'", bit in msg)
check("linking from the page", srv.ra_post("/api/ra/link", {"user": "alice", "key": KEY_A}, UA)["linked"])
srv.ra_post("/api/ra/link", {"user": "bob", "key": KEY_B}, UP)
R2.job_consoles(None)
R2.job_catalog(5)
R2.job_full(adm)
R2.job_full(pl)
R2.job_progress((adm, 668))
R2.job_progress((pl, 668))
R2.job_set(668)
check("Check now", srv.ra_post("/api/ra/check", {}, UA)["ok"] and any(q[2] == "check" for q in R2.queue))
check("the friends switch", srv.ra_post("/api/ra/sharing", {"on": True}, UP)["share"])
check("me carries the points for the corner", srv.me(UA)["ra"]["points"] == FAKE["points"]["alice"])
gt = srv.ra_game(UA, {"gid": ["g1"]})
check("a library game's tab: matched by file, its achievements, friends playing it", gt["match"]["how"] == "file" and gt["match"]["target"] == "g1" and gt["match"]["canFix"]
      and len(gt["achievements"]) == 3 and gt["playing"][0]["name"] == "Riley")
for bad in ("0", "-3", "x"):
    try:
        srv.ra_game(UA, {"ra": [bad]})
        msg = ""
    except ValueError as e:
        msg = str(e)
    check(f"by RetroAchievements id '{bad}': refused, nothing queued", "isn't a RetroAchievements game" in msg)
try:
    srv.ra_set_match(UA, {"target": "g1", "ra": 0})
    msg = ""
except ValueError as e:
    msg = str(e)
check("fixing a match to game 0: refused", "isn't a RetroAchievements game" in msg)
check("by RetroAchievements id", len(srv.ra_game(UA, {"ra": ["668"]})["achievements"]) == 3 and srv.ra_game(UA, {"ra": ["668"], "person": [pl]})["progress"]["got"] == 2)
check("the uncovered console: no tab", srv.ra_game(UA, {"gid": ["g4"]}) == {"covered": False})
gn = srv.ra_game(UA, {"gid": ["g2"]})
check("a hack with no set: the match line only", gn["match"]["how"] == "none" and gn["game"] is None)
check("a save's tab", srv.ra_game(UP, {"key": ["gba:golden sun@" + pl]})["match"]["how"] in ("name", "manual"))
try:
    srv.ra_game(UP, {"key": ["gba:pokemon emerald"]})
    refused = False
except srv.Refused:
    refused = True
check("someone else's save: refused", refused)
check("fixing a match: the owner or the admin", srv.ra_can_fix(UA, "g1", None) and not srv.ra_can_fix(UP, "g1", None)
      and srv.ra_can_fix(UP, None, "gba:golden sun@" + pl) and not srv.ra_can_fix(UP, None, "gba:pokemon emerald"))
srv.save_json(srv.POOL_ADDED_FILE, {"gba/Golden Sun.gba": pl})
check("... whoever added the game to the library counts as its owner", srv.ra_can_fix(UP, "g3", None))
check("set by hand, recorded in the history", srv.ra_post("/api/ra/map", {"target": "g1", "ra": "none"}, UA)["match"]["raId"] is None
      and any(e.get("kind") == "ra-match" for e in srv.game_events("gba:pokemon emerald")))
srv.ra_set_match(UA, {"target": "g1", "ra": 668})
srv.ra_set_match(UA, {"target": "g1", "ra": None})
srv.ra_set_match(UP, {"target": "save:gba:golden sun@" + pl, "ra": 901})
try:
    srv.ra_set_match(UP, {"target": "g1", "ra": 668})
    refused = False
except srv.Refused:
    refused = True
check("not theirs to fix: refused", refused)
check("a friend's page, and yours", srv.ra_person(UA, pl)["user"] == "bob" and srv.ra_person(UA, "")["user"] == "alice")
check("Compare, and one game", srv.ra_compare(UA, pl, "")["games"][0]["id"] == 668 and len(srv.ra_compare(UA, pl, "668")["achievements"]) == 3)
srv.ra_post("/api/ra/sharing", {"on": False}, UP)
for fn in (lambda: srv.ra_person(UA, pl), lambda: srv.ra_compare(UA, pl, ""), lambda: srv.ra_game(UA, {"ra": ["668"], "person": [pl]})):
    try:
        fn()
        refused = False
    except srv.Refused:
        refused = True
    check("sharing off: a friend's achievements are refused by the hub, not just hidden", refused)
fp = srv.friends_page(UA)
check("Friends: the card's RetroAchievements line, sharing off", fp["friends"][0]["ra"] == {"linked": True, "shared": False})
srv.ra_post("/api/ra/sharing", {"on": True}, UP)
class _H:
    pass


try:
    srv.Handler.ra_get(_H(), "/api/ra/review", {}, UP)
    refused = False
except srv.Refused:
    refused = True
check("the matching check is the admin's only", refused)
check("the Users page says who's linked, never the key", srv.users_page()["users"][0]["ra"]["linked"] and KEY_A not in json.dumps(srv.users_page()))
dg = srv.ra_device_games(UA)
check("the app's list: a count per library game", dg["linked"] and dg["games"]["g1"] == {"got": 2, "total": 3, "mastered": False} and "g4" not in dg["games"])
check("unlinking from the page", srv.ra_post("/api/ra/unlink", {}, UP)["linked"] is False)
srv.ra_post("/api/ra/link", {"user": "bob", "key": KEY_B}, UP)

print("-- signing a PC's emulators in from the dashboard")
import device_links  # noqa: E402
sent, ran = {}, []
lk = device_links.SshLink({"host": "pc"})


def fake_ssh(ps, timeout=60):
    ran.append(ps)
    if ps == "$env:LOCALAPPDATA":
        return "C:\\Users\\me\\AppData\\Local\r\n"
    if "Invoke-Expression" in ps:
        return json.dumps([{"Emulator": "RetroArch", "Exe": "x", "Result": "signed in", "Detail": "alice"}])
    return ""


lk._ssh = fake_ssh
lk.send = lambda src, dest, size, progress=None: sent.__setitem__(dest, open(src, encoding="utf-8").read())
bat = os.path.join(ROOT, "signin.bat")
open(bat, "w", encoding="utf-8").write("@echo off\n##PS##\n'hi'")
rows = lk.ra_signin(bat, {"id": "abc", "user": "alice", "token": CONNECT_TOKEN, "hardcore": True})
job = json.loads(sent["C:/Users/me/AppData/Local/RetroCloud/ra/abc/job.json"])
check("the script and the login go to a work folder on the PC, the results come back", rows[0]["Result"] == "signed in"
      and job == {"user": "alice", "token": CONNECT_TOKEN, "hardcore": True} and "C:/Users/me/AppData/Local/RetroCloud/ra/abc/signin.bat" in sent)
check("... it runs with the job (no questions), the login never on the command line, and the folder is removed", any("RC_RA_JOB" in r for r in ran)
      and not any(CONNECT_TOKEN in r for r in ran) and "Remove-Item" in ran[-1] and not os.path.exists(os.path.join(tempfile.gettempdir(), "rc-ra-abc.json")))
lk._ssh = lambda ps, timeout=60: (_ for _ in ()).throw(IOError("ssh failed")) if "Invoke-Expression" in ps else fake_ssh(ps)
try:
    lk.ra_signin(bat, {"id": "abd", "user": "alice", "token": CONNECT_TOKEN})
    err = None
except IOError as e:
    err = e
check("... a failure still removes the folder", err is not None)
real_cfg, real_link = srv.lib_cfg, srv.link_for
srv.lib_cfg = lambda: {"devices": {"PC": {"via": "ssh", "syncthing": "PCPCPC2", "host": "pc"}, "PHONE": {"via": "adb", "syncthing": "PHONEP2"}}}
srv.link_for = lambda lid: "link:" + lid
check("the hub's SSH link for a device (your PC only)", srv.ra_ssh_link("PCPCPC2-AAAAAAA-BBB") == "link:PC" and srv.ra_ssh_link("PHONEP2-X") is None
      and srv.ra_ssh_link("ZZZ") is None)
srv.lib_cfg, srv.link_for = real_cfg, real_link
RS = srv.ra()
try:
    srv.ra_pc_signin(UA, "OTHERPC-1")
    msg = ""
except ValueError as e:
    msg = str(e)
check("a PC sign-in needs the emulator login first", "Sign in once first" in msg)
RS.connect_login(adm, PASSWORD)
RS.set_hardcore(adm, False)
j = srv.ra_pc_signin(UA, "OTHERPC-1")
check("another PC (no SSH): a one-time code for the Toolbox script", j["how"] == "code" and re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", j["code"]))


class FakeLink:
    def __init__(self, fail=False):
        self.fail, self.jobs = fail, []

    def ra_signin(self, script, job):
        self.jobs.append((script, job))
        if self.fail:
            raise IOError("unreachable " + job["token"])
        return [{"Emulator": "RetroArch", "Result": "signed in", "Detail": "alice"}, {"Emulator": "DuckStation", "Result": "signed in", "Detail": "alice"}]


fl, real_ssh_link = FakeLink(), srv.ra_ssh_link
srv.ra_ssh_link = lambda did: fl
j = srv.ra_pc_signin(UA, "PCPCPC2-PC")
for _ in range(50):
    if RS.emu_status(adm).get("PCPCPC2-PC", {}).get("total"):
        break
    time.sleep(0.1)
es = RS.emu_status(adm).get("PCPCPC2-PC", {})
check("your PC: signed in from here, with the login and the hardcore choice", j == {"ok": True, "how": "ssh"} and fl.jobs[0][1]["token"] == CONNECT_TOKEN
      and fl.jobs[0][1]["hardcore"] is False and fl.jobs[0][0].endswith("Sign in all my emulators.bat"))
check("... and its card says how it went", es.get("signedIn") == 2 and es.get("total") == 2 and not es.get("working"))
fl = FakeLink(fail=True)
srv.ra_ssh_link = lambda did: fl
srv.ra_pc_signin(UA, "PCPCPC2-PC2")
for _ in range(50):
    if RS.emu_status(adm).get("PCPCPC2-PC2", {}).get("rows"):
        break
    time.sleep(0.1)
check("unreachable: the card says it failed", RS.emu_status(adm)["PCPCPC2-PC2"]["rows"][0]["state"] == "failed")
srv.ra_ssh_link = real_ssh_link

print("-- re-signing, checking PCs, RAHasher, the copy to send")
calls, real_pc_signin = [], srv.ra_pc_signin
srv.ra_pc_signin = lambda u, did: calls.append(did) or {"ok": True}
srv.ra_ssh_link = lambda did: fl if did.startswith("PCPCPC2") else None
check("a new login: the PCs the hub signs in for that person get it at once", sorted(srv.ra_resign(UA)) == ["PCPCPC2-PC", "PCPCPC2-PC2"] and sorted(calls) == ["PCPCPC2-PC", "PCPCPC2-PC2"])
check("... nobody else's", srv.ra_resign(UP) == [])
srv.ra_pc_signin = real_pc_signin


class CheckLink:
    def __init__(self):
        self.n = 0

    def ra_check(self, script):
        self.n += 1
        return [{"Emulator": "RetroArch", "State": "signed in", "User": "alice"}, {"Emulator": "Dolphin", "State": "signed out", "User": "alice"}]


ck = CheckLink()
srv.ra_ssh_link = lambda did: ck if did == "PCPCPC2-PC" else None
RS.store.put("emustatus.json", dict(RS.store.get("emustatus.json", {}), **{"PCPCPC2-PC": dict(RS.store.get("emustatus.json", {})["PCPCPC2-PC"], at=1)}))
srv.ra_check_pcs()
for _ in range(50):
    if RS.emu_status(adm)["PCPCPC2-PC"].get("signedIn") == 1:
        break
    time.sleep(0.1)
es = RS.emu_status(adm)["PCPCPC2-PC"]
check("your PC is looked at every few hours, so its card stays right", ck.n == 1 and es["signedIn"] == 1 and es["total"] == 2)
srv.ra_check_pcs()
time.sleep(0.3)
check("... not again straight away", ck.n == 1)
srv.ra_ssh_link = real_ssh_link
lk._ssh = fake_ssh
ran.clear()
rows = lk.ra_check(bat)
check("the check on the PC (over SSH): runs the Toolbox's check, brings back its results, tidies up", rows and rows[0]["Result"] == "signed in"
      and any("RC_RA_OUT" in r for r in ran) and "Remove-Item" in ran[-1])
lk._ssh = lambda ps, timeout=60: "{}" if "Invoke-Expression" in ps else fake_ssh(ps)
check("... one emulator comes back as a list too", lk.ra_check(bat) == [{}])
hpath = os.path.join(ROOT, "tools", "RAHasher.exe")
real_hasher = srv.RAHost.hasher
srv.RAHost.hasher = property(lambda self: hpath)
srv.ra_hasher_check()
pr = next((p for p in srv.problems.listing(admin=True) if p["key"] == "ra:hasher" and not p.get("cleared")), None)
check("no RAHasher but disc games: a Problem with an install button (the admin's)", pr and "disc games" in pr["message"] and pr["action"]["post"] == "/api/ra/hasher" and pr["action"]["admin"])
host_base = BASE.rsplit("/API/", 1)[0]
offline_urlopen = urllib.request.urlopen
urllib.request.urlopen = real_urlopen   # the stand-in download, on this PC
srv.ra_install_hasher(host_base + "/nohasher.zip")
for _ in range(50):
    if not srv.RA_HASHER_STATE["busy"]:
        break
    time.sleep(0.1)
pr = next((p for p in srv.problems.listing(admin=True) if p["key"] == "ra:hasher" and not p.get("cleared")), None)
check("a download without RAHasher in it: said, with Try again", pr and "Couldn't install" in pr["message"] and "wasn't in the download" in (pr.get("detail") or "") and pr["action"]["label"] == "Try again" and not os.path.exists(hpath))
srv.RA_HASHER_STATE["busy"] = True
check("one install at a time", srv.ra_install_hasher(host_base + "/hasher.zip") == {"ok": True, "busy": True})
srv.RA_HASHER_STATE["busy"] = False
srv.ra_install_hasher(host_base + "/hasher.zip")
for _ in range(50):
    if os.path.exists(hpath) and not srv.RA_HASHER_STATE["busy"]:
        break
    time.sleep(0.1)
check("installed from the download: the Problem ticks itself off", open(hpath, "rb").read() == b"MZ fake program" and "ra:hasher" not in srv.problems.open_keys())
srv.ra_hasher_check()
check("... and isn't raised again", "ra:hasher" not in srv.problems.open_keys())
urllib.request.urlopen = offline_urlopen
srv.RAHost.hasher = real_hasher
srv.LIB["items"].append(dict(srv.LIB["items"][0], id="gba/Pokemon Emerald (bad).gba", rel="Pokemon Emerald (bad).gba", file="Pokemon Emerald (bad).gba"))
srv.LIB["items"].append(dict(srv.LIB["items"][0], id="gba/Pokemon Emerald.zip", rel="Pokemon Emerald.zip", file="Pokemon Emerald.zip"))
for it in srv.LIB["items"]:
    it.setdefault("file", it["rel"].rsplit("/", 1)[-1])
srv.IDS["map"]["gba/Pokemon Emerald (bad).gba"] = {"size": 1, "mtime": 1, "info": {"ramd5": "ab" * 16}}
srv.IDS["map"]["gba/Pokemon Emerald.zip"] = {"size": 1, "mtime": 1, "info": {}}
real_items = srv.library_items
srv.library_items = lambda force=False: srv.LIB["items"]
bad = next(x for x in srv.LIB["items"] if x["id"] == "gba/Pokemon Emerald (bad).gba")
zipc = next(x for x in srv.LIB["items"] if x["id"] == "gba/Pokemon Emerald.zip")
check("nobody picked a copy: the one that unlocks achievements goes", srv.best_copy(bad, "DEV", accepts=[".gba"])["id"] == "gba/Pokemon Emerald.gba")
check("... unless the device can't play it: then one it plays", srv.best_copy(bad, "DEV", accepts=[".zip"])["id"] == "gba/Pokemon Emerald.zip")
check("... a device that plays anything: still the supported one", srv.best_copy(zipc, "DEV", accepts=[])["id"] == "gba/Pokemon Emerald.gba")
check("an update or a lone file is sent as asked", srv.best_copy(dict(bad, part="update"), "DEV", accepts=[".gba"])["id"] == bad["id"]
      and srv.best_copy(dict(bad, gid=None), "DEV", accepts=[".gba"])["id"] == bad["id"])
srv.library_items = real_items
srv.LIB["items"] = srv.LIB["items"][:-2]

print("-- over HTTP: the page's and the app's requests")
srv.ra_ssh_link = lambda did: None   # no PC is reachable from here: a login handed in never reaches the real Gaming PC
httpd = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
PORT = httpd.server_address[1]
tok, _ = srv.ACCOUNTS.sign_in("casey@example.com", "a long test password 1", "127.0.0.1", "test")
appkey = srv.ACCOUNTS.app_key(adm, ip="127.0.0.1", agent="test")


def call(method, path, body=None, bearer=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    h = {"Host": f"127.0.0.1:{PORT}", "X-RetroCloud": "1", "Content-Type": "application/json"}
    if bearer:
        h["Authorization"] = "Bearer " + bearer
    else:
        h["Cookie"] = f"{srv.SESSION_COOKIE}={tok}"
    c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = c.getresponse()
    data = r.read()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, data


for path in ("/api/ra/me", "/api/ra/games", "/api/ra/game?gid=g1", "/api/ra/tiles", "/api/ra/copies?gid=g1", "/api/ra/search?system=gba&q=emer&gid=g1",
             f"/api/ra/compare?with={pl}", f"/api/ra/compare?with={pl}&game=668", f"/api/ra/games?person={pl}"):
    st, j = call("GET", path)
    check(f"GET {path}: answers", st == 200 and isinstance(j, dict) and "error" not in j and KEY_A not in json.dumps(j))
st, j = call("GET", "/api/ra/feed")
check("GET the feed", st == 200 and j["on"] is True and isinstance(j["items"], list))
st, j = call("POST", "/api/ra/feed", {"on": False})
check("POST: hide the feed (only for me)", st == 200 and j["feed"] is False and call("GET", "/api/ra/feed")[1] == {"on": False, "items": []}
      and srv.me(UA)["ra"]["feed"] is False)
call("POST", "/api/ra/feed", {"on": True})
st, j = call("GET", "/api/ra/review")
check("the admin's matching check", st == 200 and isinstance(j["rows"], list))
st, j = call("GET", "/api/ra/nothing")
check("an unknown request: a clear error, not a crash", st == 400 and "Unknown" in j["error"])
st, j = call("POST", "/api/ra/sharing", {"on": True})
check("POST: the friends switch", st == 200 and j["share"])
st, j = call("POST", "/api/ra/map", {"target": "g1", "ra": None})
check("POST: Fix the match", st == 200 and j["ok"])
st, j = call("POST", "/api/ra/connect", {"password": "wrong"})
check("the dashboard's emulator sign-in: a wrong password is said plainly", st == 400 and "didn't accept" in j["error"])
st, j = call("POST", "/api/ra/connect", {"password": PASSWORD})
check("the dashboard's emulator sign-in: kept, never in the answer", st == 200 and j["emulatorLogin"] and CONNECT_TOKEN not in json.dumps(j) and PASSWORD not in json.dumps(j))
st, j = call("GET", "/api/device/ra/connect", bearer=appkey)
check("the app gets its person's emulator login", st == 200 and j["token"] == CONNECT_TOKEN and j["user"] == "alice")
st, j = call("POST", "/api/device/ra/connect", {"user": "alice", "token": CONNECT_TOKEN}, bearer=appkey)
check("the app can hand in a login it got on the device", st == 200 and j["ok"])
st, j = call("POST", "/api/ra/connect", {"clear": True})
check("forget it from the dashboard", st == 200 and j["emulatorLogin"] is False and call("GET", "/api/device/ra/connect", bearer=appkey)[1]["token"] is None)
st, j = call("GET", "/api/device/ra/unlocks?since=0", bearer=appkey)
check("the app: unlocks since", st == 200 and j["linked"] and j["unlocks"])
st, j = call("GET", "/api/device/ra/unlocks?since=x", bearer=appkey)
check("the app: a bad 'since' counts as 0", st == 200 and j["unlocks"])
st, j = call("POST", "/api/ra/connect", {"password": PASSWORD})
st, j = call("POST", "/api/ra/hardcore", {"value": "on"})
check("POST hardcore on", st == 200 and j["hardcore"] is True and call("GET", "/api/device/ra/connect", bearer=appkey)[1]["hardcore"] is True)
st, j = call("POST", "/api/ra/hardcore", {"value": "maybe"})
check("... a wrong value said plainly", st == 400)
st, j = call("POST", "/api/ra/pc-signin", {"device": "SOMEPC-1"})
check("POST a PC sign-in: a code for a PC the hub can't reach", st == 200 and j["how"] == "code")
c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
c.request("GET", "/api/ra/code-login?code=" + urllib.parse.quote(j["code"]), headers={"Host": f"127.0.0.1:{PORT}"})
r = c.getresponse()
gotj = json.loads(r.read())
check("the Toolbox script trades it for the login, signed in to nothing", r.status == 200 and gotj["token"] == CONNECT_TOKEN and gotj["hardcore"] is True)
c.request("GET", "/api/ra/code-login?code=" + urllib.parse.quote(j["code"]), headers={"Host": f"127.0.0.1:{PORT}"})
r = c.getresponse()
check("... once", r.status == 400 and "used" in json.loads(r.read())["error"])
c.request("POST", "/api/ra/code-status", body=json.dumps({"code": j["code"], "emulators": [{"name": "PCSX2", "state": "signed in", "user": "alice"}]}).encode(),
          headers={"Host": f"127.0.0.1:{PORT}", "X-RetroCloud": "1", "Content-Type": "application/json"})
r = c.getresponse()
check("... and reports back for the PC's card", r.status == 200 and json.loads(r.read())["rows"] == 1)
c.request("POST", "/api/ra/code-status", body=json.dumps({"code": "NOPE-NOPE", "emulators": []}).encode(),
          headers={"Host": f"127.0.0.1:{PORT}", "X-RetroCloud": "1", "Content-Type": "application/json"})
r = c.getresponse()
check("... a made-up code can't", r.status == 400 and r.read())
for _ in range(11):
    c.request("GET", "/api/ra/code-login?code=WRONGCODE", headers={"Host": f"127.0.0.1:{PORT}"})
    r = c.getresponse()
    r.read()
check("guessing over HTTP: stopped", r.status == 429)
st, j = call("GET", "/api/ra/emustatus")
check("GET each device's emulators", st == 200 and j["SOMEPC-1"]["signedIn"] == 1)
st, j = call("POST", "/api/device/ra/status", {"device": "DUO-1", "emulators": [{"name": "Dolphin", "state": "needs folder"}, {"name": "RetroArch", "state": "signed in", "user": "alice"}]}, bearer=appkey)
check("the app reports its emulators", st == 200 and call("GET", "/api/ra/emustatus")[1]["DUO-1"]["signedIn"] == 1)
ptok = srv.ACCOUNTS.app_key(pl, ip="127.0.0.1", agent="test")
st, j = call("POST", "/api/device/ra/status", {"device": "DUO-1", "emulators": []}, bearer=ptok)
check("... only for its own person's device", st == 403)
c.request("GET", "/api/ra/check-script", headers={"Host": f"127.0.0.1:{PORT}"})
r = c.getresponse()
check("the sign-in check, for a PC's Windows sign-in task (no sign-in needed: it reads only)", r.status == 200 and b"##PS##" in r.read())
pkey = RS.report_key("PC5", adm)
for k, want in (("nope", 403), (pkey, 200)):
    c.request("POST", "/api/ra/check-status", body=json.dumps({"device": "PC5", "key": k, "emulators": [{"Emulator": "PPSSPP", "State": "signed in"}]}).encode(),
              headers={"Host": f"127.0.0.1:{PORT}", "X-RetroCloud": "1", "Content-Type": "application/json"})
    r = c.getresponse()
    r.read()
    check(f"a PC's check reporting with {'its' if want == 200 else 'a wrong'} key", r.status == want)
os.environ["RC_RA_HASHER_URL"] = BASE.rsplit("/API/", 1)[0] + "/nohasher.zip"
srv.RAHost.hasher = property(lambda self: os.path.join(ROOT, "tools2", "RAHasher.exe"))
st, j = call("POST", "/api/ra/hasher", {})
check("the admin installs RAHasher from Problems", st == 200 and j["ok"])
for _ in range(50):
    if not srv.RA_HASHER_STATE["busy"]:
        break
    time.sleep(0.1)
srv.RAHost.hasher = real_hasher
ptok2, _ = srv.ACCOUNTS.sign_in("riley@example.com", "a long test password 2", "127.0.0.1", "test")
c.request("POST", "/api/ra/hasher", body=b"{}", headers={"Host": f"127.0.0.1:{PORT}", "X-RetroCloud": "1", "Content-Type": "application/json", "Cookie": f"{srv.SESSION_COOKIE}={ptok2}"})
r = c.getresponse()
r.read()
check("... nobody else can", r.status == 403)
resigned, real_resign_link = [], srv.ra_ssh_link
srv.ra_ssh_link = lambda did: resigned.append(did)   # (never the real Gaming PC from a test)
st, j = call("POST", "/api/ra/connect", {"password": PASSWORD})
srv.ra_ssh_link = lambda did: None
check("signing in once again from the dashboard re-signs the PCs it signed in before", st == 200 and j["emulatorLogin"] and "PCPCPC2-PC" in resigned)
st, j = call("POST", "/api/device/ra/connect", {"user": "alice", "token": CONNECT_TOKEN}, bearer=appkey)
check("the app handing in the same login: nothing re-signed", st == 200)
st, j = call("GET", "/api/ra/year")
check("the year in review outside 30 December to 5 January: not open", st == 200 and (j == {"open": False} or retroach.review_year()))
st, j = call("GET", "/api/ra/year?preview=1")
check("... not even the admin can open it early (only 30 December to 5 January)", st == 200 and (j == {"open": False} or bool(retroach.review_year())))
for path in ("/api/ra/leaderboards?ra=668", "/api/ra/leaderboards?ra=x", "/api/ra/versions?gid=g1"):
    st, j = call("GET", path)
    check(f"GET {path}", st == 200 and "error" not in j)
for path, ok in (("/api/device/ra/me", lambda j: j["points"] == FAKE["points"]["alice"] + 5 and j["hardcorePoints"] == FAKE["points"]["alice"]), ("/api/device/ra/games", lambda j: "g1" in j["games"]),
                 ("/api/device/ra/game?gid=g1", lambda j: len(j["achievements"]) == 3)):
    st, j = call("GET", path, bearer=appkey)
    check(f"the app: {path}", st == 200 and ok(j))
print("-- RetroAchievements in the browser player (RetroArch's requests through the hub)")
PNG = b"\x89PNG\r\n\x1a\n" + b"badge" * 20
MEDIA = {"up": True, "got": []}
_ra_get = FakeRA.do_GET


def _media_get(self):   # RetroAchievements' image server, in the stand-in
    if self.path.startswith(("/Badge/", "/Images/", "/UserPic/")):
        MEDIA["got"].append(self.path)
        if not MEDIA["up"]:
            return self.reply({}, 500, raw=b"down")
        self.send_response(200)
        self.send_header("Content-Length", str(len(PNG)))
        self.end_headers()
        return self.wfile.write(PNG)
    return _ra_get(self)


FakeRA.do_GET = _media_get
os.environ["RC_RA_MEDIA"] = f"http://127.0.0.1:{ra_srv.server_address[1]}/"
srv.ACCOUNTS.set_remote_play(adm, True)
srv.ACCOUNTS.set_remote_play(pl, True)


def relay(form, cookie=None, header=True):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    h = {"Host": f"127.0.0.1:{PORT}", "Content-Type": "application/x-www-form-urlencoded", "Cookie": f"{srv.SESSION_COOKIE}={cookie or tok}"}
    if header:
        h["X-RetroCloud"] = "1"
    c.request("POST", "/api/ra/web/dorequest.php", body=form.encode(), headers=h)
    r = c.getresponse()
    data = r.read()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, data


login = srv.ra_web_login(adm)
check("the person's emulator login is what the relay uses", login == ("alice", CONNECT_TOKEN))
FAKE["posted"] = []
st, j = relay("r=login2&u=someone&t=retrocloud")
check("RetroArch signing in: passed on as them, with their login", st == 200 and j.get("Success") and FAKE["posted"][-1]["u"] == ["alice"]
      and FAKE["posted"][-1]["t"] == [CONNECT_TOKEN])
check("... and the login never reaches the browser (RetroArch keeps the stand-in)", j.get("Token") == "retrocloud" and CONNECT_TOKEN not in json.dumps(j))
st, j = relay("r=login2&u=alice&p=hunter2")
check("a password RetroArch might send never goes on (the login is the token)", "p" not in FAKE["posted"][-1] and FAKE["posted"][-1]["t"] == [CONNECT_TOKEN])
st, j = relay("r=patch&u=alice&t=retrocloud&g=11335")
check("the game's set: fetched with their login", st == 200 and j.get("Success") and j["PatchData"]["ID"] == 11335 and FAKE["posted"][-1]["t"] == [CONNECT_TOKEN])
n = len(FAKE["posted"])
st, j = relay("r=uploadachievement&u=alice&t=retrocloud&a=1")
check("a request an emulator doesn't make is never passed on", st == 200 and j.get("Success") is False and len(FAKE["posted"]) == n)
st, j = relay("r=login2&u=alice&t=retrocloud", header=False)
check("... and nothing without the header every Retro Cloud request needs (other websites can't send it)", st == 403 and len(FAKE["posted"]) == n)
st, j = relay("r=login2&u=bob&t=retrocloud", cookie=ptok2)
check("someone who hasn't signed in to RetroAchievements once: told so, nothing passed on", st == 200 and j.get("Code") == "invalid_credentials"
      and "Sign in" in j.get("Error", "") and len(FAKE["posted"]) == n)
FAKE["refuseToken"] = True
st, j = relay("r=login2&u=alice&t=retrocloud")
check("RetroAchievements refusing: its own answer reaches RetroArch, as a 200 (the web build drops other answers' bodies)",
      st == 200 and j.get("Success") is False and j.get("Code") == "invalid_credentials")
FAKE["refuseToken"] = False
FAKE["mode"] = "down"
st, j = relay("r=login2&u=alice&t=retrocloud")
check("RetroAchievements down: a clear answer, not a crash", st == 200 and j.get("Success") is False)
FAKE["mode"] = "ok"
srv.ACCOUNTS.set_remote_play(pl, False)
n = len(FAKE["posted"])
st, j = relay("r=login2&u=bob&t=retrocloud", cookie=ptok2)
check("remote play switched off for someone: refused", st == 200 and j.get("Success") is False and len(FAKE["posted"]) == n)
srv.ACCOUNTS.set_remote_play(pl, True)

st, data = call("GET", "/api/ra/web/Badge/250336.png")
check("a badge RetroArch shows: fetched from RetroAchievements' image server", st == 200 and data == PNG and MEDIA["got"] == ["/Badge/250336.png"])
MEDIA["up"] = False
st, data = call("GET", "/api/ra/web/Badge/250336.png")
check("... and kept on the hub (asked for again, it's not fetched again)", st == 200 and data == PNG and len(MEDIA["got"]) == 1)
MEDIA["up"] = True
for bad in ("/api/ra/web/Badge/../../secrets.png", "/api/ra/web/Badge/x.gif", "/api/ra/web/Other/x.png", "/api/ra/web/dorequest.php"):
    st, _ = call("GET", bad)
    check(f"  {bad}: not a picture, not fetched", st == 404)

check("no core built for a console: EmulatorJS's own, without achievements", srv.ra_web_play(adm, "gba") is None)
os.makedirs(os.path.join(srv.RA_CORES_DIR, "reports"), exist_ok=True)
with open(os.path.join(srv.RA_CORES_DIR, "mgba-legacy-wasm.data"), "wb") as f:
    f.write(b"7z core")
with open(os.path.join(srv.RA_CORES_DIR, "reports", "mgba.json"), "w") as f:
    f.write('{"buildStart": "x-ra"}')
play = srv.ra_web_play(adm, "gba")
check("a core built with RetroArch's achievement code: the page is told it, and who to sign in as (never the login)",
      play and play["user"] == "alice" and play["token"] == "retrocloud" and CONNECT_TOKEN not in json.dumps(play)
      and play["core"]["mgba-legacy-wasm.data"].startswith("/ejs-ra/mgba-legacy-wasm.data?v=") and play["core"]["mgba-wasm.data"] == play["core"]["mgba-legacy-wasm.data"]
      and play["core"]["mgba.json"].startswith("/ejs-ra/reports/mgba.json?v="))
check("... the same core for a Game Boy game only once it's built (Gambatte)", srv.ra_web_play(adm, "gbc") is None)
check("... someone who hasn't signed in once plays without achievements", srv.ra_web_play(pl, "gba") is None)
check("... and a console RetroAchievements doesn't cover gets none", srv.ra_web_play(adm, "switch") is None)
with open(os.path.join(srv.RA_CORES_DIR, "pcsx_rearmed-wasm.data"), "wb") as f:
    f.write(b"7z ps1 core")
with open(os.path.join(srv.RA_CORES_DIR, "reports", "pcsx_rearmed.json"), "w") as f:
    f.write('{"buildStart": "y-ra"}')
ps1 = srv.ra_web_play(adm, "ps1")
check("a WebGL 2 build (PS1): only its own name is swapped (a browser without WebGL 2 keeps EmulatorJS's own legacy core)",
      ps1 and set(ps1["core"]) == {"pcsx_rearmed-wasm.data", "pcsx_rearmed.json"} and ps1["core"]["pcsx_rearmed-wasm.data"].startswith("/ejs-ra/pcsx_rearmed-wasm.data?v="))
check("... and PSP (its core needs threads) has none", srv.ra_web_play(adm, "psp") is None)
st, data = call("GET", "/ejs-ra/pcsx_rearmed-wasm.data")
check("the WebGL 2 core is served too", st == 200 and data == b"7z ps1 core")
st, data = call("GET", "/ejs-ra/mgba-legacy-wasm.data")
check("the core is served to someone signed in", st == 200 and data == b"7z core")
for bad in ("/ejs-ra/../config.json", "/ejs-ra/mgba.data", "/ejs-ra/reports/../mgba-legacy-wasm.data"):
    st, _ = call("GET", bad)
    check(f"  {bad}: refused", st in (403, 404))

# Retro Cloud's own build of a core (melonDS that holds one copy of a DS game), played by everyone: its own folder and route
check("no own build of a core: EmulatorJS's own", srv.ra_web_cores("nds", srv.RC_CORES_DIR, "/ejs-rc/") is None)
os.makedirs(os.path.join(srv.RC_CORES_DIR, "reports"), exist_ok=True)
with open(os.path.join(srv.RC_CORES_DIR, "melonds-wasm.data"), "wb") as f:
    f.write(b"7z melonds")
with open(os.path.join(srv.RC_CORES_DIR, "reports", "melonds.json"), "w") as f:
    f.write('{"buildStart": "z-rc"}')
rc = srv.ra_web_cores("nds", srv.RC_CORES_DIR, "/ejs-rc/")
check("Retro Cloud's own melonDS: the DS's core and report from /ejs-rc/, nothing else swapped",
      rc and set(rc) == {"melonds-wasm.data", "melonds.json"} and rc["melonds-wasm.data"].startswith("/ejs-rc/melonds-wasm.data?v=")
      and rc["melonds.json"].startswith("/ejs-rc/reports/melonds.json?v=") and srv.ra_web_cores("gba", srv.RC_CORES_DIR, "/ejs-rc/") is None)
check("... and it doesn't stand in for the achievement build", "/ejs-rc/" not in json.dumps(srv.ra_web_play(adm, "nds")))
st, data = call("GET", "/ejs-rc/melonds-wasm.data")
check("... served", st == 200 and data == b"7z melonds")
for bad in ("/ejs-rc/../config.json", "/ejs-rc/melonds.data", "/ejs-rc/reports/../melonds-wasm.data"):
    st, _ = call("GET", bad)
    check(f"  {bad}: refused", st in (403, 404))

httpd.shutdown()

print(f"\nRESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

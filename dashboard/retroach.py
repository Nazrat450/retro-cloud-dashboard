"""RetroAchievements for Retro Cloud: each person links their own RetroAchievements account (username + Web API key),
and the dashboard and the app show their points, their games, every game's achievements and friends' progress.

How it stays light and consistent:
  - Pages never wait on RetroAchievements. Every /api/ra/* answer is read from what's stored in data/ra/; one background
    worker thread (Worker) keeps that fresh, one request at a time, at most one a second for everyone together, and
    backs off (1 min, doubling, up to 30 min) when RetroAchievements is slow, down or refuses.
  - RetroAchievements' answers are turned into one tidy shape here (norm_*): fixed field names, dates as unix seconds,
    achievements in RetroAchievements' display order. The page and the app never see RetroAchievements' own fields.
  - A game is matched by its file: the MD5 RetroAchievements uses (romid.cart_sums for cartridges, read in the same pass
    that reads the CRC; RAHasher.exe for disc games), looked up in each console's game list (API_GetGameList with its
    hashes, stored, refreshed weekly overnight). Names are only a fallback, never for a ROM hack, and a person can fix
    any match by hand (it's never replaced automatically after that).
  - Keys are encrypted with Windows' own data protection (DPAPI) and never leave the hub: never in an answer, a
    log line, a Problem or a test fixture.
  - Badge and icon images load straight from RetroAchievements' image server in the browser and the app.
"""
import base64
import copy
import ctypes
import hashlib
import http.client
import json
import os
import re
import secrets
import struct
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://retroachievements.org/API/"
CONNECT = "https://retroachievements.org/dorequest.php"   # what emulators sign in with (login2): gives the login token
MEDIA = "https://media.retroachievements.org"
UA = "RetroCloud/1.0 (self-hosted save sync for a family; one request a second at most)"
TIMEOUT = 10
MIN_GAP = 1.0                        # seconds between two requests, everyone together
BACKOFF_FIRST, BACKOFF_MAX = 60, 1800
DOWN_AFTER = 6                       # failures in a row before the Problems list hears about it
ACTIVE_FOR = 15 * 60                 # someone whose page or app asked for anything this recently is "online"
CHECK_ACTIVE, CHECK_IDLE = 10 * 60, 3 * 3600
GAME_SET_DAYS = 7
CATALOG_DAYS = 7
NIGHT = (2, 6)                       # 02:00-06:00: the weekly game lists, the daily full refresh, old ROMs' hashes
PAGE = 500                           # API_GetUserCompletionProgress page size (its maximum)
RECENT_KEEP = 100                    # recent unlocks kept per person (the feed, the weekly recap)
CODE_LIFE = 10 * 60                  # a PC sign-in code works this long, once
CODE_TRIES = 10                      # wrong codes a minute, per address, before it stops answering
CONNECT_CHECK = 7 * 86400            # the kept emulator login is checked (and kept alive) this often
LB_HOURS = 24                        # a person's leaderboard entries for a game are fetched again after this
EVENTS_KEEP = 200
YEAR_FRESH = 6 * 3600                # the year in review is fetched again after this while it's showing (unlocks keep coming)
RARE = 5.0                           # % of players: an achievement this rare gets a gold edge
PRESENCE_FRESH = 20 * 60             # a status line that changed this recently means they're playing now
FRIENDS_EVERY = 5 * 60               # someone looking at Friends: their friends checked again at most this often
FEED_KEEP = 40
SITE = "https://retroachievements.org"
MAX_TRIES = 3                        # a job failing this many times in a row is dropped (one bad id never blocks the rest)

# library / save platform id -> RetroAchievements console id (whether RetroAchievements covers it comes from its own
# console list, API_GetConsoleIDs, stored: a console that isn't active there gets no Achievements tab)
CONSOLES = {"gb": 4, "gbc": 6, "gba": 5, "nds": 18, "n64": 2, "snes": 3, "nes": 7, "smd": 1, "sms": 11, "gg": 15,
            "ps1": 12, "ps2": 21, "psp": 41, "gc": 16, "wii": 19, "3ds": 62, "wiiu": 20}
CART = {"gb", "gbc", "gba", "nds", "n64", "snes", "nes", "smd", "sms", "gg"}   # hashed in-process (romid.cart_sums)
DISC = {"ps1", "ps2", "psp", "gc", "wii"}                                       # hashed by RAHasher.exe
SAVE_SYSTEM = {"switch-eden": "switch"}                                          # save platforms named apart from their system


class RAError(Exception):
    """kind: "key" (RetroAchievements refused the key), "busy" (asked to slow down), "down" (unreachable or broken),
    "gone" (no such thing there: a game id it doesn't have; never asked again, and nobody waits for it)."""
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


# ---------------------------------------------------------------- the key, kept encrypted on the hub

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def protect(text):
    """The key encrypted with Windows DPAPI (this Windows account on this machine only), as base64."""
    src, keep = _blob(text.encode("utf-8"))
    out = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), "RetroCloud RA key", None, None, None, 0x1, ctypes.byref(out)):
        raise OSError("Windows couldn't encrypt the key")
    try:
        return base64.b64encode(ctypes.string_at(out.pbData, out.cbData)).decode()
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def unprotect(b64):
    """The key back from protect(); None if it can't be read (another machine, another account, damaged)."""
    try:
        src, keep = _blob(base64.b64decode(b64))
    except (ValueError, TypeError):
        return None
    out = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):
        return None
    try:
        return ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def redact(text, key):
    """A message with the key taken out (an error's URL carries it)."""
    text = str(text)
    return text.replace(key, "<key>") if key else re.sub(r"([?&]y=)[^&\s]+", r"\1<key>", text)


# ---------------------------------------------------------------- talking to RetroAchievements

class Client:
    """GET requests to the Web API, at most one a second for everyone together. Raises RAError."""

    def __init__(self, base=API, opener=None, gap=MIN_GAP):
        self.base = base
        self.opener = opener or urllib.request.urlopen
        self.gap = gap
        self.lock = threading.Lock()
        self.last = 0.0

    def get(self, endpoint, key, **params):
        if not key:
            raise RAError("key", "No RetroAchievements key to ask with")
        qs = urllib.parse.urlencode(dict({k: v for k, v in params.items() if v is not None}, y=key))
        req = urllib.request.Request(f"{self.base}API_{endpoint}.php?{qs}", headers={"User-Agent": UA, "Accept": "application/json"})
        with self.lock:
            wait = self.last + self.gap - time.time()
            if wait > 0:
                time.sleep(wait)
            try:
                with self.opener(req, timeout=TIMEOUT) as r:
                    data = r.read()
            except urllib.error.HTTPError as e:
                kind = "key" if e.code in (401, 403) else "busy" if e.code == 429 else "gone" if e.code in (400, 404, 410, 422) else "down"
                raise RAError(kind, f"RetroAchievements answered {e.code} to {endpoint}")
            except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:   # incl. a connection cut mid-answer
                raise RAError("down", redact(f"Couldn't reach RetroAchievements ({endpoint}): {e}", key))
            finally:
                self.last = time.time()
        try:
            out = json.loads(data.decode("utf-8"))
        except ValueError:
            raise RAError("down", f"RetroAchievements sent something that isn't JSON for {endpoint}")
        if isinstance(out, dict) and out.get("Error") and len(out) <= 3:
            raise RAError("key", f"RetroAchievements refused {endpoint}: {out.get('Error')}")
        return out


    def login2(self, user, password=None, token=None, url=None):
        """Sign in the way an emulator does (rcheevos rc_api_user.c: r=login2 with p= or t=), for the emulator login
        token. The password is only ever sent here, to RetroAchievements, and never kept or logged; RetroAchievements
        gives one token per account (RAWeb LoginAction), so this token works in every emulator. Raises RAError."""
        form = {"r": "login2", "u": user}
        form.update({"p": password} if password else {"t": token})
        req = urllib.request.Request(url or os.environ.get("RC_RA_CONNECT") or CONNECT, data=urllib.parse.urlencode(form).encode(),
                                     headers={"User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded"})
        with self.lock:
            try:
                with self.opener(req, timeout=TIMEOUT) as r:
                    out = json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                try:
                    out = json.loads(e.read().decode("utf-8"))
                except (ValueError, OSError):
                    raise RAError("key" if e.code in (401, 403) else "down", f"RetroAchievements answered {e.code} to the sign-in")
            except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
                raise RAError("down", "Couldn't reach RetroAchievements to sign in")
            finally:
                self.last = time.time()
        if not isinstance(out, dict) or not out.get("Success") or not out.get("Token"):
            raise RAError("key", str((out or {}).get("Error") or "RetroAchievements didn't accept that sign-in") if isinstance(out, dict) else "Sign-in refused")
        return out.get("User") or user, out["Token"]


# ---------------------------------------------------------------- one tidy shape

def ts(s):
    """RetroAchievements' "2023-05-01 12:00:00" (UTC) or ISO time as unix seconds; None for nothing."""
    if not s:
        return None
    try:
        s = str(s).replace("T", " ").replace("Z", "").split(".")[0].split("+")[0]
        return int(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        return None


def num(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def media(path):
    """A full image address from RetroAchievements' "/Images/012345.png" (or a full one already)."""
    if not path:
        return None
    return path if str(path).startswith("http") else MEDIA + "/" + str(path).lstrip("/")


def badge_urls(name):
    return f"{MEDIA}/Badge/{name}.png", f"{MEDIA}/Badge/{name}_lock.png"


def norm_achievement(a, earned=False):
    b, lock = badge_urls(a.get("BadgeName") or "00000")
    out = {"id": num(a.get("ID") or a.get("AchievementID")), "title": a.get("Title") or "", "description": a.get("Description") or "",
           "points": num(a.get("Points")), "trueRatio": num(a.get("TrueRatio")), "badge": b, "badgeLocked": lock,
           "type": a.get("type") or a.get("Type") or None, "order": num(a.get("DisplayOrder")),
           "unlocks": num(a.get("NumAwarded"))}
    if earned:
        hc = ts(a.get("DateEarnedHardcore"))
        out["earned"] = hc or ts(a.get("DateEarned"))
        out["hardcore"] = bool(hc)
    return out


def norm_game(g):
    """A game and its achievements, from API_GetGameExtended or API_GetGameInfoAndUserProgress."""
    achs = [norm_achievement(a) for a in (g.get("Achievements") or {}).values()] if isinstance(g.get("Achievements"), dict) \
        else [norm_achievement(a) for a in g.get("Achievements") or []]
    achs.sort(key=lambda a: (a["order"], a["id"]))
    gid = num(g.get("ID") or g.get("GameID"))
    guide = str(g.get("GuideURL") or "").strip()
    return {"id": gid, "url": f"{SITE}/game/{gid}", "guide": guide if guide.startswith(("https://", "http://")) else None, "players": num(g.get("NumDistinctPlayers") or g.get("NumDistinctPlayersCasual")) or None,
            "title": g.get("Title") or "", "consoleId": num(g.get("ConsoleID")),
            "console": g.get("ConsoleName") or "", "icon": media(g.get("ImageIcon")), "total": len(achs) or num(g.get("NumAchievements")),
            "points": sum(a["points"] for a in achs), "updated": g.get("Updated") or g.get("DateModified") or None,
            "achievements": achs, "fetched": int(time.time())}


def norm_progress(g):
    """A person's unlocks in one game (API_GetGameInfoAndUserProgress): {achievement id: {"earned", "hardcore"}}."""
    out = {}
    for a in (g.get("Achievements") or {}).values():
        e = norm_achievement(a, earned=True)
        if e["earned"]:
            out[str(e["id"])] = {"earned": e["earned"], "hardcore": e["hardcore"]}
    return out


def norm_profile(p):
    return {"user": p.get("User") or p.get("user") or "", "ulid": p.get("ULID") or p.get("ulid"),
            "pic": media(p.get("UserPic") or p.get("userPic")), "points": num(p.get("TotalPoints")),
            "softcore": num(p.get("TotalSoftcorePoints")), "retro": num(p.get("TotalTruePoints")),
            "lastGame": num(p.get("LastGameID") or p.get("lastGameId")), "untracked": bool(num(p.get("Untracked"))),
            "presence": (p.get("RichPresenceMsg") or p.get("richPresenceMsg") or "").strip()[:160]}


def norm_completion(r):
    total, got, hc = num(r.get("MaxPossible")), num(r.get("NumAwarded")), num(r.get("NumAwardedHardcore"))
    kind = r.get("HighestAwardKind") or ""
    return {"id": num(r.get("GameID")), "title": r.get("Title") or "", "consoleId": num(r.get("ConsoleID")),
            "console": r.get("ConsoleName") or "", "icon": media(r.get("ImageIcon")), "total": total, "got": max(got, hc),
            "gotHardcore": hc, "mastered": kind == "mastered" or (total > 0 and hc >= total),
            "beaten": kind.startswith("beaten"), "last": ts(r.get("MostRecentAwardedDate")), "awardAt": ts(r.get("HighestAwardDate"))}


def norm_recent(r):
    b, lock = badge_urls(r.get("BadgeName") or "00000")
    return {"id": num(r.get("AchievementID")), "title": r.get("Title") or "", "description": r.get("Description") or "",
            "points": num(r.get("Points")), "badge": b, "badgeLocked": lock, "gameId": num(r.get("GameID")),
            "game": r.get("GameTitle") or "", "console": r.get("ConsoleName") or "", "earned": ts(r.get("Date")),
            "hardcore": bool(num(r.get("HardcoreMode")))}


def norm_earned(r):
    """One unlock from API_GetAchievementsEarnedBetween."""
    return dict(norm_recent(r), trueRatio=num(r.get("TrueRatio")), icon=media(r.get("GameIcon")))


def review_year(now=None):
    """The year the year in review is about, while it shows: 30 and 31 December (the year that's ending) and 1 to 5
    January (the one just gone), in the hub's own time. None the rest of the year."""
    lt = time.localtime(now if now is not None else time.time())
    if lt.tm_mon == 12 and lt.tm_mday >= 30:
        return lt.tm_year
    if lt.tm_mon == 1 and lt.tm_mday <= 5:
        return lt.tm_year - 1
    return None


def year_bounds(year):
    """The year's first and last second, in the hub's own time."""
    return int(datetime(year, 1, 1).timestamp()), int(datetime(year + 1, 1, 1).timestamp()) - 1


def summarize_year(rows, games, year, sets=None):
    """A person's year from their unlocks (norm_earned) and games (norm_completion, with award dates): totals, top game,
    rarest unlock, longest streak of days in a row, the busiest day, unlocks by month and console, games beaten and
    mastered. sets: {game id: stored set} for how rare each unlock is (% of players); without it, RetroAchievements'
    own rarity score (RetroPoints per point) says which is rarest."""
    lo, hi = year_bounds(year)
    rows = sorted((r for r in rows if r.get("earned") and lo <= r["earned"] <= hi), key=lambda r: r["earned"])
    out = {"year": year, "unlocks": len(rows), "hardcore": sum(1 for r in rows if r["hardcore"]), "points": sum(r["points"] for r in rows),
           "retro": sum(r.get("trueRatio", 0) for r in rows if r["hardcore"]), "games": len({r["gameId"] for r in rows}),
           "months": [0] * 12, "consoles": [], "topGame": None, "rarest": None, "streak": None, "busiest": None, "first": None, "last": None}
    by_game, days, consoles = {}, {}, {}
    for r in rows:
        lt = time.localtime(r["earned"])
        out["months"][lt.tm_mon - 1] += 1
        day = time.strftime("%Y-%m-%d", lt)
        days[day] = days.get(day, 0) + 1
        consoles[r["console"]] = consoles.get(r["console"], 0) + 1
        g = by_game.setdefault(r["gameId"], {"id": r["gameId"], "title": r["game"], "console": r["console"], "icon": r.get("icon"), "unlocks": 0, "points": 0})
        g["unlocks"] += 1
        g["points"] += r["points"]
    if rows:
        short = lambda r: {k: r.get(k) for k in ("title", "description", "badge", "game", "gameId", "console", "points", "earned", "hardcore")}  # noqa: E731
        out["first"], out["last"] = short(rows[0]), short(rows[-1])
        out["topGame"] = max(by_game.values(), key=lambda g: (g["unlocks"], g["points"]))
        out["consoles"] = [{"console": c, "unlocks": n} for c, n in sorted(consoles.items(), key=lambda kv: -kv[1])[:3]]
        day, n = max(days.items(), key=lambda kv: (kv[1], kv[0]))
        out["busiest"] = {"day": day, "unlocks": n}

        def rare(r):
            s = (sets or {}).get(r["gameId"]) or {}
            a = next((x for x in s.get("achievements") or [] if x["id"] == r["id"]), None)
            pct = rarity(a.get("unlocks"), s.get("players")) if a else None
            return (0 if pct is not None else 1, pct if pct is not None else -(r.get("trueRatio", 0) / max(1, r["points"])), -r["earned"]), pct
        best = min(rows, key=lambda r: rare(r)[0])
        out["rarest"] = dict(short(best), rarity=rare(best)[1])
        run, start, best_run = 0, None, (0, None, None)
        prev = None
        for d in sorted(days):
            cur = datetime.strptime(d, "%Y-%m-%d")
            run, start = (run + 1, start) if prev and (cur - prev).days == 1 else (1, d)
            if run > best_run[0]:
                best_run = (run, start, d)
            prev = cur
        out["streak"] = {"days": best_run[0], "from": best_run[1], "to": best_run[2]}
    award = lambda g: g.get("awardAt") or g.get("last")  # noqa: E731
    pick = lambda kind: [{"id": g["id"], "title": g["title"], "icon": g.get("icon"), "console": g.get("console"), "at": award(g)}  # noqa: E731
                         for g in sorted(games, key=lambda g: award(g) or 0) if g.get(kind) and award(g) and lo <= award(g) <= hi
                         and (kind == "mastered" or not g.get("mastered"))]
    out["mastered"], out["beaten"] = pick("mastered"), pick("beaten")
    return out


def rarity(unlocks, players):
    """% of the game's players who have it (one decimal); None when RetroAchievements didn't say how many play."""
    if not players or unlocks is None:
        return None
    return round(min(100.0, 100.0 * unlocks / players), 1)


def words(n):
    """A title reduced for comparing: accents, region/revision tags, punctuation, "The" and "&" don't count."""
    n = unicodedata.normalize("NFKD", str(n or "")).encode("ascii", "ignore").decode().lower()
    n = re.sub(r"\(.*?\)|\[.*?\]|~.*?~", " ", n)
    n = re.sub(r"\b(the|a|an)\b", " ", n.replace("&", " and "))
    return re.sub(r"[^a-z0-9]+", "", n)


# ---------------------------------------------------------------- RAHasher (disc games)

UNREADABLE = {".wbfs": "RAHasher doesn't read .wbfs files",
              ".gcz": "RAHasher doesn't read .gcz files", ".wia": "RAHasher doesn't read .wia files"}
READ_NOW = {"RAHasher doesn't read .ciso files"}   # reasons kept before these could be read: tried once more (unhashed)
GC_DISC_SIZE = 1459978240
WII_DISC_SIZES = (4699979776, 8511160320)   # single and dual layer


def ciso_image(src, dst):
    """A GameCube/Wii CISO ("CISO", the block size, then a 0x7FF8-byte map of which blocks are stored, in order, after
    the 0x8000-byte header) written out as a plain disc image of the disc's real size, for RAHasher, which can't read
    CISO. The blocks it left out (empty, or filler a trimmed image dropped) stay zeros: RetroAchievements' hash reads
    only the disc header, apploader and main program, which are always stored. The map can't say where the disc ends
    (DolphinTool writes all 68 GB of it): the disc's own header says GameCube or Wii, and a Wii disc's blocks say
    single or dual layer."""
    with open(src, "rb") as f, open(dst, "wb") as o:
        head = f.read(0x8000)
        if head[:4] != b"CISO":
            raise ValueError("it isn't a CISO file")
        bs = struct.unpack_from("<I", head, 4)[0]
        used = head[8:0x8000]
        if not bs or bs & (bs - 1) or not used[:1] == b"\x01":
            raise ValueError("its header is damaged")
        disc = f.read(0x20)
        last = max(i for i, u in enumerate(used) if u)
        if disc[0x1C:0x20] == b"\xc2\x33\x9f\x3d":
            size = GC_DISC_SIZE
        elif disc[0x18:0x1C] == b"\x5d\x1c\x9e\xa3":
            size = next((n for n in WII_DISC_SIZES if (last + 1) * bs <= n + bs), WII_DISC_SIZES[-1])
        else:
            raise ValueError("it isn't a GameCube or Wii disc")
        if last * bs >= size:
            raise ValueError("it holds more than the disc does")
        f.seek(0x8000)
        for i in range(last + 1):
            if used[i]:
                o.seek(i * bs)
                o.write(f.read(bs)[:max(0, size - i * bs)])
        o.truncate(size)


def ciso_hash_why(hasher, console, path):
    """disc_hash_why for a .ciso: hashed from a plain image made from it in the temp folder, removed straight after."""
    fd, tmp = tempfile.mkstemp(prefix="rc-ciso-", suffix=".iso")
    os.close(fd)
    try:
        try:
            ciso_image(path, tmp)
        except (OSError, ValueError) as e:
            return None, f"the .ciso couldn't be read: {e}"
        return disc_hash_why(hasher, console, tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def disc_hash(hasher, console, path):
    return disc_hash_why(hasher, console, path)[0]


def disc_hash_why(hasher, console, path):
    """RetroAchievements' hash of a disc game by RetroAchievements' own RAHasher.exe, run at low priority with a
    time limit (it reads the parts it needs: SYSTEM.CNF and the boot program, the apploader and DOL...), and why not
    when there's none: the tool isn't there, a format it can't read (some compressed images), what it said, too slow."""
    if not hasher or not os.path.isfile(hasher):
        return None, "RAHasher isn't installed"
    if path.lower().endswith(".ciso"):   # RAHasher can't read CISO: a plain image of it is hashed instead
        return ciso_hash_why(hasher, console, path)
    try:
        p = subprocess.run([hasher, str(console), path], capture_output=True, text=True, timeout=120,
                           creationflags=0x4000 | 0x08000000)   # BELOW_NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW
    except subprocess.TimeoutExpired:
        return None, "RAHasher took over 2 minutes"
    except OSError as e:
        return None, f"RAHasher couldn't start: {e}"
    m = re.search(r"\b[0-9a-f]{32}\b", (p.stdout or "").lower())
    if p.returncode == 0 and m:
        return m.group(0), None
    said = " ".join(((p.stdout or "") + " " + (p.stderr or "")).split())[:200]
    ext = os.path.splitext(path)[1].lower()
    return None, UNREADABLE.get(ext) or (f"RAHasher couldn't read it: {said}" if said else "RAHasher couldn't read it")


def lower_priority():
    """This thread runs below normal priority (Windows), so hashing never competes with another program or the bridges."""
    try:
        k = ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), -1)
        return True
    except (AttributeError, OSError):
        return False


# ---------------------------------------------------------------- what's stored

class Store:
    """data/ra/: accounts.json (who's linked, keys encrypted), users/<id>.json (their progress), games/<id>.json (a
    game's achievements), catalog/<console>.json (a console's games with their hashes), consoles.json, map.json
    (matches set by hand). Written by the host's save_json (temp file, flush, swap, .bak copy)."""

    def __init__(self, root, load_json, save_json):
        self.root = root
        self.load, self.save = load_json, save_json
        self.lock = threading.RLock()
        self.cache = {}

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def get(self, rel, default):
        with self.lock:
            if rel not in self.cache:
                self.cache[rel] = self.load(self.path(*rel.split("/")), default)
            return self.cache[rel]

    def put(self, rel, obj):
        with self.lock:
            self.cache[rel] = obj
            self.save(self.path(*rel.split("/")), obj)

    def drop(self, rel):
        with self.lock:
            self.cache.pop(rel, None)
            for p in (self.path(*rel.split("/")), self.path(*rel.split("/")) + ".bak"):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def accounts(self):
        return self.get("accounts.json", {})

    def user(self, uid):
        return self.get(f"users/{uid}.json", {"profile": None, "games": {}, "progress": {}, "recent": []})

    def game(self, gid):
        return self.get(f"games/{int(gid)}.json", None)

    def catalog(self, console):
        return self.get(f"catalog/{int(console)}.json", None)

    def consoles(self):
        return self.get("consoles.json", None)

    def map(self):
        return self.get("map.json", {})


# ---------------------------------------------------------------- the whole feature

class RA:
    """Everything the dashboard asks: answers from what's stored, and the worker that keeps it fresh.

    host is the dashboard (server.py), giving: load_json, save_json, people() (accounts), is_admin(u), lib_items()
    (the library: items with gid/system/name/id and their ids' info), lib_info(item id) (what's known inside that
    file), set_lib_info(item id, key, value), saves(uid) (that person's save games: key/name/platform/romGid),
    report(key, message, ...)/clear(key) (the Problems list), add_event(game key, kind, text), log(text), hasher (path
    to RAHasher.exe), hidden_systems (library systems to ignore)."""

    def __init__(self, root, host, client=None):
        self.host = host
        self.store = Store(root, host.load_json, host.save_json)
        self.client = client or Client(base=os.environ.get("RC_RA_API") or API)
        self.queue = []          # (priority, seq, kind, arg): 0 = a page is waiting, 1 = someone's check, 2 = background
        self.qlock = threading.Lock()
        self.seq = 0
        self.wake = threading.Event()
        self.seen = {}           # person id -> when their page or app last asked for anything
        self.backoff_until = 0.0
        self.backoff = 0
        self.failures = 0
        self.index = {}          # console -> {md5: ra id}, built from the stored game lists
        self.titles = {}         # console -> {words(title): ra id}
        self.games_by_id = {}    # console -> {ra id: its row in the game list}
        self.tries = {}          # (kind, arg) -> failed tries so far: a job that keeps failing is dropped after MAX_TRIES
        self.shared_uid = None   # whose key the last shared job (game lists, a game's set) used
        self.codes = {}          # PC sign-in codes (memory only): code -> {uid, device, until, used}
        self.code_tries = {}     # address -> times of wrong codes
        self.stop = False

    # ------------------------------------------------ people and keys

    def account(self, uid):
        return self.store.accounts().get(uid)

    def key_for(self, uid):
        a = self.account(uid)
        return unprotect(a["key"]) if a and a.get("key") else None

    def any_key(self):
        """A key for what's the same for everyone (a game's achievements, the game lists)."""
        return self.shared_key()[1]

    def shared_key(self):
        """(whose, key): the admin's if they've linked, else anyone's who has. The worker notes whose it used, so a
        refused one marks that person at once (and the next person's is used) instead of looking like an outage."""
        accs = self.store.accounts()
        order = sorted(accs, key=lambda uid: (not any(p["id"] == uid and p.get("role") == "admin" for p in self.host.people()), uid))
        for uid in order:
            if accs[uid].get("status") != "refused":
                k = self.key_for(uid)
                if k:
                    self.shared_uid = uid
                    return uid, k
        self.shared_uid = None
        return None, None

    def link(self, uid, user, key):
        """Check the username and key with RetroAchievements (one request), then keep them. A key that works but a
        name that isn't an account is refused too."""
        user, key = str(user or "").strip(), str(key or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{2,32}", user):
            raise ValueError("Type your RetroAchievements username.")
        if not re.fullmatch(r"[A-Za-z0-9]{16,64}", key):
            raise ValueError("That doesn't look like a Web API key. Copy it from retroachievements.org: Settings, then Keys.")
        try:
            prof = norm_profile(self.client.get("GetUserProfile", key, u=user))
        except RAError as e:
            if e.kind == "key":
                raise ValueError("RetroAchievements didn't accept that username and key. Check both on retroachievements.org (Settings, then Keys).")
            raise ValueError("Couldn't reach RetroAchievements just now. Try again in a minute.")
        if not prof["user"]:
            raise ValueError("RetroAchievements has no account with that username.")
        with self.store.lock:
            accs = dict(self.store.accounts())
            old = accs.get(uid) or {}
            accs[uid] = {"user": prof["user"], "ulid": prof["ulid"], "key": protect(key), "linked": int(time.time()),
                         "share": old.get("share", True), "status": "ok"}
            self.store.put("accounts.json", accs)
            u = copy.deepcopy(self.store.user(uid))
            if u.get("profile") and (u["profile"].get("ulid") or u["profile"].get("user")) != (prof["ulid"] or prof["user"]):
                u = {"profile": None, "games": {}, "progress": {}, "recent": []}   # a different account: start again
            u["profile"] = prof
            u.setdefault("checked", 0)
            self.store.put(f"users/{uid}.json", u)
        self.host.clear(f"ra:key:{uid}")
        self.want("full", uid, 1)
        self.want("consoles", None, 1)
        return self.me(uid)

    def unlink(self, uid):
        with self.store.lock:
            accs = dict(self.store.accounts())
            accs.pop(uid, None)
            self.store.put("accounts.json", accs)
            self.store.drop(f"users/{uid}.json")
        self.host.clear(f"ra:key:{uid}")
        return {"linked": False}

    # ------------------------------------------------ the emulator login (EmuDeck-style: sign in once, every emulator)

    def connect_login(self, uid, password, user=None):
        """Your password, once, to RetroAchievements (never kept): its login token is kept, encrypted, so your devices
        can sign their emulators in (the app's Sign in my emulators, the Windows Toolbox script)."""
        a = self.account(uid)
        user = str(user or (a or {}).get("user") or "").strip()
        if not user:
            raise ValueError("Link your RetroAchievements account first (or type your username).")
        if not password:
            raise ValueError("Type your RetroAchievements password.")
        try:
            got_user, token = self.client.login2(user, password=str(password))
        except RAError as e:
            raise ValueError("RetroAchievements didn't accept that password." if e.kind == "key" else "Couldn't reach RetroAchievements just now. Try again in a minute.")
        return self.connect_set(uid, got_user, token, checked=True)

    def connect_set(self, uid, user, token, checked=False):
        """A login token from a device (the app signed in, or read it from an emulator): checked with RetroAchievements
        (which also keeps it alive for another year), then kept encrypted."""
        user, token = str(user or "").strip(), str(token or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{2,32}", user) or not re.fullmatch(r"[A-Za-z0-9]{8,64}", token):
            raise ValueError("That isn't a RetroAchievements login.")
        if not checked:
            try:
                user, token = self.client.login2(user, token=token)
            except RAError as e:
                raise ValueError("RetroAchievements didn't accept that login." if e.kind == "key" else "Couldn't reach RetroAchievements just now.")
        with self.store.lock:
            prefs = dict(self.store.get("prefs.json", {}))
            prefs[uid] = dict(prefs.get(uid) or {}, connect=protect(token), connectUser=user, connectAt=int(time.time()),
                              connectChecked=int(time.time()), connectBad=None)
            self.store.put("prefs.json", prefs)
        self.host.clear(f"ra:connect:{uid}")
        return {"emulatorLogin": True, "connectUser": user}

    def connect_get(self, uid):
        """For the person's OWN app only (its key): the login to write into their emulators."""
        p = self.prefs(uid)
        token = unprotect(p["connect"]) if p.get("connect") else None
        return {"linked": bool(self.account(uid)), "user": p.get("connectUser") or (self.account(uid) or {}).get("user"), "token": token,
                "hardcore": p.get("hardcore"), "at": p.get("connectAt") if token else None}

    def supported(self, it):
        """Does RetroAchievements unlock achievements with this exact file? None: not hashed yet, or not covered."""
        c = CONSOLES.get(it.get("system"))
        h = (self.host.lib_info(it["id"]) or {}).get("ramd5")
        if not c or not h or not self.covered(it["system"]):
            return None
        return bool(self.lookup_hash(c, h))

    def set_hardcore(self, uid, value):
        """One hardcore choice for every emulator: True, False, or None (leave each emulator as it is)."""
        if value not in (True, False, None):
            raise ValueError("Hardcore is on, off, or left as each emulator has it.")
        self.set_pref(uid, "hardcore", value)
        return {"hardcore": value}

    # ------------------------------------------------ PCs: a one-time code instead of the password

    def make_code(self, uid, device):
        """A short code that hands this person's emulator login to the Toolbox script on one of their PCs, once, for
        CODE_LIFE. Only kept in memory (a restart forgets it)."""
        if not self.prefs(uid).get("connect"):
            raise ValueError("Sign in once first: Your account, RetroAchievements, Your emulators' login.")
        now = time.time()
        for c in [c for c, v in self.codes.items() if v["until"] < now and v.get("statusUntil", 0) < now]:
            self.codes.pop(c)
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
        self.codes[code] = {"uid": uid, "device": device, "until": now + CODE_LIFE}
        return {"code": code[:4] + "-" + code[4:], "until": int(now + CODE_LIFE)}

    def code_login(self, code, ip):
        """The Toolbox script on a PC trades a code for the login (once). Wrong codes are counted per address."""
        now = time.time()
        tries = [t for t in self.code_tries.get(ip, []) if now - t < 60]
        if len(tries) >= CODE_TRIES:
            raise PermissionError("Too many wrong codes: wait a minute.")
        c = self.codes.get(re.sub(r"[^A-Z0-9]", "", str(code or "").upper()))
        if not c or c.get("used") or c["until"] < now:
            self.code_tries[ip] = tries + [now]
            raise ValueError("That code isn't right, or it was used or has run out. Make a new one on the dashboard.")
        c["used"], c["statusUntil"] = now, now + 1800
        return dict(self.connect_get(c["uid"]), device=c["device"], report=self.report_key(c["device"], c["uid"]))

    def report_key(self, device, uid):
        """A key that lets that one PC say which of its emulators are signed in, from then on (the sign-in check in the
        Toolbox, run by hand or at Windows sign-in). Only its hash is kept; a new one replaces the old."""
        key = secrets.token_urlsafe(24)
        with self.store.lock:
            ks = dict(self.store.get("reportkeys.json", {}))
            ks[str(device)] = {"hash": hashlib.sha256(key.encode()).hexdigest(), "by": uid, "at": int(time.time())}
            self.store.put("reportkeys.json", ks)
        return key

    def key_status(self, device, key, rows):
        """The sign-in check on a PC reporting with its key."""
        k = self.store.get("reportkeys.json", {}).get(str(device or ""))
        if not k or not key or not secrets.compare_digest(k["hash"], hashlib.sha256(str(key).encode()).hexdigest()):
            raise PermissionError("That PC can't report here.")
        return self.set_emu_status(device, k["by"], rows)

    def code_status(self, code, rows):
        c = self.codes.get(re.sub(r"[^A-Z0-9]", "", str(code or "").upper()))
        if not c or not c.get("used") or c.get("statusUntil", 0) < time.time():
            raise ValueError("That code can't report any more.")
        return self.set_emu_status(c["device"], c["uid"], rows)

    # ------------------------------------------------ which emulators each device has signed in

    def set_emu_status(self, device, uid, rows):
        clean = [{"name": str(r.get("name") or r.get("Emulator") or "")[:40], "state": str(r.get("state") or r.get("Result") or r.get("State") or "")[:40],
                  "user": (str(r.get("user") or r.get("Detail") or r.get("User") or "")[:40] or None)} for r in (rows or []) if isinstance(r, dict)][:30]
        with self.store.lock:
            allst = dict(self.store.get("emustatus.json", {}))
            allst[str(device)] = {"at": int(time.time()), "by": uid, "rows": clean}
            self.store.put("emustatus.json", allst)
        return {"ok": True, "rows": len(clean)}

    def emu_status(self, uid, admin=False):
        """Per device (Syncthing id): how many of its emulators are signed in. Your own devices (all for the admin)."""
        out = {}
        for dev, st in self.store.get("emustatus.json", {}).items():
            if not admin and st.get("by") != uid:
                continue
            rows = st.get("rows") or []
            counted = [r for r in rows if r["state"] not in ("no achievements",)]
            ok = [r for r in counted if r["state"] in ("signed in", "already signed in", "manual done")]
            out[dev] = {"at": st["at"], "signedIn": len(ok), "total": len(counted), "rows": rows, "working": st.get("working", False)}
        return out

    def connect_clear(self, uid):
        with self.store.lock:
            prefs = dict(self.store.get("prefs.json", {}))
            for k in ("connect", "connectUser", "connectAt", "connectChecked", "connectBad"):
                (prefs.get(uid) or {}).pop(k, None)
            self.store.put("prefs.json", prefs)
        self.host.clear(f"ra:connect:{uid}")
        return {"emulatorLogin": False}

    def set_share(self, uid, on):
        with self.store.lock:
            accs = dict(self.store.accounts())
            if uid not in accs:
                raise ValueError("Link your RetroAchievements account first.")
            accs[uid] = dict(accs[uid], share=bool(on))
            self.store.put("accounts.json", accs)
        return {"share": bool(on)}

    def shares(self, uid):
        a = self.account(uid)
        return bool(a and a.get("share", True) and a.get("status") != "refused")

    def touch(self, uid):
        """Someone's page or app asked for something: they count as online (checked every 10 min, not every 3 h)."""
        if uid:
            self.seen[uid] = time.time()

    # ------------------------------------------------ answers (stored data only, never a request)

    def me(self, uid):
        """The corner of the page (rides along with /api/auth/me) and the app's header."""
        a = self.account(uid)
        if not a:
            return {"linked": False}
        u = self.store.user(uid)
        p = u.get("profile") or {}
        rec = u.get("recent") or []
        games = u.get("games") or {}
        return {"linked": True, "user": a["user"], "pic": p.get("pic"), "points": p.get("points", 0), "softcore": p.get("softcore", 0),
                "retro": p.get("retro", 0), "unlocked": sum(g.get("got", 0) for g in games.values()),
                "mastered": sum(1 for g in games.values() if g.get("mastered")),
                "beaten": sum(1 for g in games.values() if g.get("beaten") and not g.get("mastered")), "games": len(games),
                "latest": rec[0] if rec else None, "share": a.get("share", True), "status": a.get("status", "ok"),
                "untracked": p.get("untracked", False), "checked": u.get("checked") or None,
                "emulatorLogin": bool(self.prefs(uid).get("connect")), "connectUser": self.prefs(uid).get("connectUser"),
                "connectBad": bool(self.prefs(uid).get("connectBad")), "hardcore": self.prefs(uid).get("hardcore"), "review": review_year()}

    def games(self, uid, viewer=None):
        """Someone's games with progress, most recent first, plus their recently unlocked (their Achievements page)."""
        if viewer and viewer != uid and not self.shares(uid):
            raise PermissionError("They don't share their achievements.")
        if not self.account(uid):
            return {"linked": False, "games": [], "recent": []}
        u = self.store.user(uid)
        gs = sorted((u.get("games") or {}).values(), key=lambda g: (g.get("last") or 0), reverse=True)
        back = self.reverse_map()
        out = [dict(g, pointsGot=self.points_got(uid, g["id"]), points=(self.store.game(g["id"]) or {}).get("points"),
                    gid=back.get(g["id"])) for g in gs]
        return {"linked": True, "user": self.account(uid)["user"], "me": self.me(uid), "games": out, "awards": self.awards(uid),
                "recent": (u.get("recent") or [])[:12], "checked": u.get("checked") or None}

    def points_got(self, uid, gid):
        g = self.store.game(gid)
        prog = (self.store.user(uid).get("progress") or {}).get(str(gid))
        if not g or prog is None:
            return None
        return sum(a["points"] for a in g["achievements"] if str(a["id"]) in prog)

    def game_view(self, ra_id, uid, match=None):
        """One game's achievements, with uid's unlocks (None when they haven't linked). Asks the worker for anything
        missing and says pending; the page shows placeholders of the same height and asks again."""
        g = self.store.game(ra_id)
        pending = False
        cat = self.catalog_game(g["consoleId"], g["id"]) if g and g.get("consoleId") else None
        moved = bool(cat and ts(cat.get("modified")) and ts(g.get("updated")) and ts(cat["modified"]) > ts(g["updated"]))
        if not g or moved or "guide" not in g or time.time() - g.get("fetched", 0) > GAME_SET_DAYS * 86400:   # its set changed, a week old, or from before guides
            self.want("set", int(ra_id), 0)
            pending = not g
        linked = bool(uid and self.account(uid))
        prog = None
        if linked:
            u = self.store.user(uid)
            prog = (u.get("progress") or {}).get(str(ra_id))
            if prog is None and str(ra_id) in (u.get("games") or {}):
                self.want("progress", (uid, int(ra_id)), 0)
                pending = True
        achs = []
        players = (g or {}).get("players")
        for a in (g or {}).get("achievements", []):
            e = (prog or {}).get(str(a["id"]))
            achs.append(dict(a, earned=e["earned"] if e else None, hardcore=bool(e and e["hardcore"]), rarity=rarity(a.get("unlocks"), players)))
        got = [a for a in achs if a["earned"]]
        return {"covered": True, "pending": pending, "linked": linked, "match": match,
                "game": dict({k: g[k] for k in ("id", "title", "console", "consoleId", "icon", "total", "points")},
                             players=g.get("players"), url=g.get("url") or f"{SITE}/game/{g['id']}") if g else None,
                "progress": {"got": len(got), "points": sum(a["points"] for a in got)} if linked and g else None,
                "achievements": achs, "fetched": (g or {}).get("fetched"), "noKey": not g and not self.any_key()}

    # ------------------------------------------------ matching

    def covered(self, system):
        """Does RetroAchievements cover this console (its own console list says it's an active game system)?"""
        c = CONSOLES.get(SAVE_SYSTEM.get(system, system))
        cons = self.store.consoles()
        if not c:
            return False
        if not cons:
            return system in CART or system in ("ps1", "ps2", "psp", "gc")   # until the list has been fetched once
        return str(c) in (cons.get("consoles") or {})

    def build_index(self, console):
        cat = self.store.catalog(console) or {}
        idx, names = {}, {}
        self.games_by_id[console] = {g["id"]: g for g in cat.get("games") or []}
        for g in cat.get("games") or []:
            for h in g.get("hashes") or []:
                idx[h.lower()] = g["id"]
            if "~" not in g["title"] and "[Subset" not in g["title"]:
                names.setdefault(words(g["title"]), g["id"])
        self.index[console], self.titles[console] = idx, names
        return idx

    def lookup_hash(self, console, md5):
        if console not in self.index:
            self.build_index(console)
        return self.index[console].get((md5 or "").lower())

    def lookup_name(self, console, name):
        if console not in self.titles:
            self.build_index(console)
        return self.titles[console].get(words(name))

    def catalog_game(self, console, ra_id):
        if console not in self.games_by_id:
            self.build_index(console)
        return self.games_by_id.get(console, {}).get(ra_id)

    def match_group(self, gid, items, system, name, hack=False):
        """Which RetroAchievements game a library game (all its copies) is: set by hand > a copy's file is on a game's
        list > the same name on the same console (never for a ROM hack). {"how", "raId", ...} or None."""
        if not self.covered(system):
            return None
        console = CONSOLES[system]
        manual = self.store.map().get(str(gid))
        if manual:
            return dict(manual, how="manual" if manual.get("raId") else "none")
        if not self.store.catalog(console):   # this console's game list hasn't been fetched yet (nobody linked so far)
            return {"how": "waiting", "raId": None}
        for it in items:
            h = (self.host.lib_info(it["id"]) or {}).get("ramd5")
            rid = self.lookup_hash(console, h) if h else None
            if rid:
                return {"how": "file", "raId": rid}
        if hack:
            return {"how": "none", "raId": None}
        rid = self.lookup_name(console, name)
        if rid:
            return {"how": "name", "raId": rid}
        return {"how": "none", "raId": None}

    def match_save(self, key, platform, name, rom_gid=None):
        """A save's game: its library game's match when it has one, else by name, marked as a guess."""
        system = SAVE_SYSTEM.get(platform, platform)
        if rom_gid:
            grp = self.group(rom_gid)
            if grp:
                return self.match_group(rom_gid, grp["items"], grp["system"], grp["name"], grp["hack"])
        if not self.covered(system):
            return None
        manual = self.store.map().get("save:" + key)
        if manual:
            return dict(manual, how="manual" if manual.get("raId") else "none")
        if not self.store.catalog(CONSOLES[system]):
            return {"how": "waiting", "raId": None}
        rid = self.lookup_name(CONSOLES[system], name)
        return {"how": "name", "raId": rid, "guess": True} if rid else {"how": "none", "raId": None}

    def group(self, gid, items=None):
        items = items if items is not None else [it for it in self.host.lib_items() if it.get("gid") == gid]
        if not items:
            return None
        main = next((it for it in items if (it.get("part") or "game") == "game"), items[0])
        return {"items": [it for it in items if (it.get("part") or "game") == "game"] or items, "system": main["system"],
                "name": main.get("groupName") or main["name"], "hack": bool(main.get("basedOn") or main.get("unlisted"))}

    def explain(self, m, system):
        """The match line's words and the version RetroAchievements supports (from its game list)."""
        if not m:
            return m
        out = dict(m)
        g = self.catalog_game(CONSOLES[system], m["raId"]) if m.get("raId") else None
        if g:
            out["title"] = g["title"]
        return out

    def copies(self, gid):
        """The Copies tab: whether RetroAchievements accepts each NAS copy of this game (None: not hashed yet)."""
        grp = self.group(gid)
        if not grp or not self.covered(grp["system"]):
            return {}
        m = self.match_group(gid, grp["items"], grp["system"], grp["name"], grp["hack"]) or {}
        g = self.catalog_game(CONSOLES[grp["system"]], m.get("raId")) if m.get("raId") else None
        ok = {h.lower() for h in (g or {}).get("hashes") or []}
        out = {}
        for it in grp["items"]:
            h = (self.host.lib_info(it["id"]) or {}).get("ramd5")
            out[it["id"]] = None if not h else (h.lower() in ok)
        return out

    def by_gid(self):
        """The library's games: gid -> its group (group()), in one pass over the library."""
        items = {}
        for it in self.host.lib_items():
            if it.get("gid"):
                items.setdefault(it["gid"], []).append(it)
        return {gid: self.group(gid, its) for gid, its in items.items()}

    def reverse_map(self):
        """RetroAchievements game id -> a library game id, for covers on the Achievements page."""
        out = {}
        for gid, grp in self.by_gid().items():
            if not self.covered(grp["system"]):
                continue
            m = self.match_group(gid, grp["items"], grp["system"], grp["name"], grp["hack"])
            if m and m.get("raId"):
                out.setdefault(m["raId"], gid)
        return out

    def tiles(self, uid):
        """Per library game and per save: what the trophy line under it says. Stored data only (a page draws the
        whole library from this), so it's quick."""
        mine = (self.store.user(uid).get("games") or {}) if uid and self.account(uid) else None
        out_g, out_s = {}, {}
        for gid, grp in self.by_gid().items():
            if not self.covered(grp["system"]):
                out_g[gid] = {"covered": False}
                continue
            m = self.match_group(gid, grp["items"], grp["system"], grp["name"], grp["hack"])
            out_g[gid] = self.tile(m, CONSOLES[grp["system"]], mine)
        for s in self.host.saves(uid) if uid else []:
            system = SAVE_SYSTEM.get(s["platform"], s["platform"])
            if not self.covered(system):
                out_s[s["key"]] = {"covered": False}
                continue
            m = self.match_save(s["key"], s["platform"], s["name"], s.get("romGid"))
            out_s[s["key"]] = self.tile(m, CONSOLES[system], mine)
        return {"linked": mine is not None, "groups": out_g, "saves": out_s}

    def tile(self, m, console, mine):
        if m and m.get("how") == "waiting":
            return {"covered": True, "unknown": True}
        if not m or not m.get("raId"):
            return {"covered": True, "total": 0}
        g = self.catalog_game(console, m["raId"])
        total = (g or {}).get("total") or (self.store.game(m["raId"]) or {}).get("total") or 0
        out = {"covered": True, "raId": m["raId"], "total": total, "how": m["how"]}
        if mine is not None:
            p = mine.get(str(m["raId"])) or {}
            out["got"] = p.get("got", 0)
            out["mastered"] = bool(p.get("mastered"))
            out["beaten"] = bool(p.get("beaten"))
        return out

    def search(self, system, q, gid=None):
        """Fix the match: the console's stored game list (no request), best matches first; sameFile marks the games
        whose list has one of this game's copies."""
        if not self.covered(system):
            return {"results": []}
        console = CONSOLES[system]
        mine = set()
        if gid:
            grp = self.group(gid) or {"items": []}
            mine = {(self.host.lib_info(it["id"]) or {}).get("ramd5", "").lower() for it in grp["items"]} - {""}
        w = words(q)
        out = []
        for g in (self.store.catalog(console) or {}).get("games") or []:
            t = words(g["title"])
            if w and w not in t:
                continue
            same = bool(mine & {h.lower() for h in g.get("hashes") or []})
            out.append({"id": g["id"], "title": g["title"], "total": g.get("total", 0), "icon": g.get("icon"), "sameFile": same,
                        "kind": "hack" if "~Hack~" in g["title"] else "subset" if "[Subset" in g["title"] else "game",
                        "score": (not same, t != w, not t.startswith(w), len(t))})
        out.sort(key=lambda x: x["score"])
        for x in out:
            x.pop("score")
        return {"results": out[:40], "console": console, "ready": bool(self.store.catalog(console))}

    def set_match(self, target, ra_id, who):
        """By hand: a RetroAchievements game id, "none" (this game has no achievements) or None (back to automatic).
        target is a library game id, or "save:<key>" for a save with no library game."""
        mp = dict(self.store.map())
        if ra_id is None:
            mp.pop(str(target), None)
        else:
            mp[str(target)] = {"raId": None if ra_id == "none" else int(ra_id), "by": who, "at": int(time.time())}
        self.store.put("map.json", mp)
        if ra_id not in (None, "none"):
            self.want("set", int(ra_id), 0)
        return mp.get(str(target))

    # ------------------------------------------------ friends

    def friend_card(self, uid):
        """A friend card's line: points, mastered, unlocked and their two latest unlocks (only if they share)."""
        if not self.account(uid):
            return {"linked": False}
        if not self.shares(uid):
            return {"linked": True, "shared": False}
        m, u = self.me(uid), self.store.user(uid)
        p = u.get("profile") or {}
        return {"linked": True, "shared": True, "user": m["user"], "points": m["points"], "softcore": m["softcore"],
                "mastered": m["mastered"], "beaten": m["beaten"],
                "unlocked": m["unlocked"], "recent": (u.get("recent") or [])[:2], "presence": p.get("presence") or None,
                "playingNow": self.playing_now(uid)}

    def playing_now(self, uid, now=None):
        """Are they playing right now? Their status line changed lately, or they unlocked something in the last hour."""
        now, u = now or time.time(), self.store.user(uid)
        rec = (u.get("recent") or [{}])[0]
        return bool((u.get("profile") or {}).get("presence") and (now - (u.get("presenceAt") or 0) < PRESENCE_FRESH
                                                                  or now - (rec.get("earned") or 0) < 3600))

    def refresh_friends(self, viewer, now=None):
        """Someone's looking at Friends: their friends' numbers and status lines are checked again (each one request),
        at most every FRIENDS_EVERY, so "playing now" and the feed are current without polling everyone all day."""
        now = now or time.time()
        if now - self.seen.get(("friends", viewer), 0) < FRIENDS_EVERY:
            return 0
        self.seen[("friends", viewer)] = now
        n = 0
        for uid in sorted(self.store.accounts()):
            if uid != viewer and self.shares(uid) and now - (self.store.user(uid).get("checked") or 0) >= FRIENDS_EVERY:
                n += self.want("check", uid, 2)
        return n

    def leaderboards(self, viewer, ra_id):
        """A game's leaderboards: your best and your friends' (who share and play it), side by side. Missing or a day
        old: asked for (pending)."""
        people = [p for p in self.host.people() if p["id"] == viewer or self.shares(p["id"])]
        boards, pending = {}, False
        for p in people:
            if not self.account(p["id"]) or (p["id"] != viewer and str(ra_id) not in (self.store.user(p["id"]).get("games") or {})):
                continue
            lb = self.store.get(f"lb/{p['id']}-{int(ra_id)}.json", None)
            if not lb or time.time() - lb.get("fetched", 0) > LB_HOURS * 3600:
                self.want("lb", (p["id"], int(ra_id)), 0 if p["id"] == viewer else 1)
                pending = pending or not lb
            for r in (lb or {}).get("rows") or []:
                b = boards.setdefault(r["id"], {"id": r["id"], "title": r["title"], "description": r["description"], "asc": r["asc"], "entries": []})
                b["entries"].append({"who": p["id"], "name": "You" if p["id"] == viewer else p["name"], "formatted": r["formatted"], "rank": r["rank"], "score": r["score"]})
        for b in boards.values():
            b["entries"].sort(key=lambda e: e["rank"] or 10 ** 9)
        return {"boards": sorted(boards.values(), key=lambda b: b["title"].lower()), "pending": pending}

    def versions(self, gid):
        """The game's ROM versions RetroAchievements supports, which of this game's copies are one, and where on the
        NAS a supported version is (in this game or another library game) so it can be sent."""
        grp = self.group(gid)
        if not grp or not self.covered(grp["system"]):
            return {"supported": [], "copies": {}}
        m = self.match_group(gid, grp["items"], grp["system"], grp["name"], grp["hack"]) or {}
        if not m.get("raId"):
            return {"supported": [], "copies": {}}
        hs = self.store.get(f"games/{int(m['raId'])}-hashes.json", None)
        if not hs or time.time() - hs.get("fetched", 0) > GAME_SET_DAYS * 86400:
            self.want("hashes", int(m["raId"]), 0)
        by_md5 = {}
        for it in self.host.lib_items():
            h = (self.host.lib_info(it["id"]) or {}).get("ramd5")
            if h and it["system"] == grp["system"]:
                by_md5.setdefault(h.lower(), it)
        sup = []
        for r in (hs or {}).get("rows") or []:
            nas = by_md5.get(r["md5"])
            sup.append(dict(r, nas={"item": nas["id"], "gid": nas.get("gid"), "name": nas["name"]} if nas else None))
        why = {it["id"]: (self.host.lib_info(it["id"]) or {}).get("raWhy") or ("not checked yet" if grp["system"] in DISC else "not read yet")
               for it in grp["items"] if "ramd5" not in (self.host.lib_info(it["id"]) or {})}
        return {"supported": sup, "copies": self.copies(gid), "why": why, "files": {it["id"]: it.get("file") or it["id"].rsplit("/", 1)[-1] for it in grp["items"]},
                "pending": not hs, "raId": m["raId"]}

    def note_passes(self, uid, gid, before, after, title, total):
        """`uid` went from `before` to `after` unlocked in a game: everyone they've just overtaken (who also plays it)
        gets a "passed you" moment, if `uid` shares."""
        if after <= before or not self.shares(uid):
            return 0
        n = 0
        with self.store.lock:
            ev = list(self.store.get("events.json", []))
            for other in self.store.accounts():
                if other == uid:
                    continue
                row = (self.store.user(other).get("games") or {}).get(str(gid))
                if row and before <= row.get("got", 0) < after:
                    ev.append({"kind": "passed", "who": uid, "over": other, "gameId": int(gid), "game": title, "theirs": after,
                               "mine": row.get("got", 0), "total": total, "at": int(time.time())})
                    n += 1
            if n:
                self.store.put("events.json", ev[-EVENTS_KEEP:])
        return n

    def passes(self, viewer, since=0):
        names = {p["id"]: p["name"] for p in self.host.people()}
        return [dict(e, name=names.get(e["who"], "?")) for e in self.store.get("events.json", [])
                if e["over"] == viewer and e["at"] > since and self.shares(e["who"])]

    def recap(self, viewer, now=None):
        """This week (7 days), per person who shares (and you): unlocks, points, games beaten and mastered."""
        now, names, out = now or time.time(), {p["id"]: p["name"] for p in self.host.people()}, []
        for uid in self.store.accounts():
            if uid not in names or not (uid == viewer or self.shares(uid)):
                continue
            u = self.store.user(uid)
            week = [r for r in u.get("recent") or [] if (r.get("earned") or 0) > now - 7 * 86400]
            games = [g for g in (u.get("games") or {}).values() if (g.get("last") or 0) > now - 7 * 86400]
            row = {"who": uid, "name": "You" if uid == viewer else names[uid], "unlocks": len(week), "more": len(week) >= RECENT_KEEP,
                   "points": sum(r.get("points", 0) for r in week), "beaten": sum(1 for g in games if g.get("beaten") and not g.get("mastered")),
                   "mastered": sum(1 for g in games if g.get("mastered"))}
            if row["unlocks"] or row["beaten"] or row["mastered"]:
                out.append(row)
        out.sort(key=lambda r: (r["who"] != viewer, -r["unlocks"]))
        return out

    def awards(self, uid):
        """The awards shelf: every game mastered or beaten, newest first."""
        gs = [g for g in (self.store.user(uid).get("games") or {}).values() if g.get("mastered") or g.get("beaten")]
        gs.sort(key=lambda g: g.get("last") or 0, reverse=True)
        return [{"id": g["id"], "title": g["title"], "console": g["console"], "icon": g.get("icon"), "kind": "mastered" if g.get("mastered") else "beaten",
                 "at": g.get("last")} for g in gs]

    # ------------------------------------------------ the feed, and each person's own settings

    def prefs(self, uid):
        return self.store.get("prefs.json", {}).get(uid) or {}

    def set_pref(self, uid, key, value):
        with self.store.lock:
            allp = dict(self.store.get("prefs.json", {}))
            allp[uid] = dict(allp.get(uid) or {}, **{key: value})
            self.store.put("prefs.json", allp)
        return allp[uid]

    def feed_on(self, uid):
        return self.prefs(uid).get("feed", True)

    def feed(self, viewer):
        """The Friends tab's feed: everyone's latest unlocks, masteries and beaten games, newest first (only people
        who share; your own too). Empty when the viewer has hidden it."""
        if not self.feed_on(viewer):
            return {"on": False, "items": []}
        names = {p["id"]: p["name"] for p in self.host.people()}
        items = []
        for uid in self.store.accounts():
            if uid not in names or not (uid == viewer or self.shares(uid)):
                continue
            u = self.store.user(uid)
            for r in (u.get("recent") or [])[:15]:
                items.append(dict(r, kind="unlock", who=uid, name=names[uid], at=r.get("earned")))
            for g in (u.get("games") or {}).values():
                if g.get("last") and (g.get("mastered") or g.get("beaten")):
                    items.append({"kind": "mastered" if g.get("mastered") else "beaten", "who": uid, "name": names[uid], "at": g["last"],
                                  "gameId": g["id"], "game": g["title"], "console": g["console"], "icon": g.get("icon")})
        items += [dict(e, kind="passed") for e in self.passes(viewer)]
        items.sort(key=lambda x: x.get("at") or 0, reverse=True)
        return {"on": True, "items": items[:FEED_KEEP], "recap": self.recap(viewer)}

    def unlocks(self, uid, since):
        """The app's achievement alerts: this person's unlocks after `since` (unix seconds), newest first."""
        if not self.account(uid):
            return {"linked": False, "unlocks": []}
        rec = self.store.user(uid).get("recent") or []
        return {"linked": True, "unlocks": [r for r in rec if (r.get("earned") or 0) > since][:30],
                "passes": [{k: e[k] for k in ("name", "game", "gameId", "theirs", "mine", "total", "at")} | {"who": e["name"]} for e in self.passes(uid, since)]}

    def review(self):
        """The admin's matching check: every library game RetroAchievements covers whose match is a guess (by name),
        missing (no set), a ROM hack, or set by hand, to go through in one sitting."""
        rows = []
        for gid, grp in self.by_gid().items():
            if not self.covered(grp["system"]):
                continue
            m = self.match_group(gid, grp["items"], grp["system"], grp["name"], grp["hack"]) or {}
            if m.get("how") == "file" and not grp["hack"]:
                continue
            g = self.catalog_game(CONSOLES[grp["system"]], m.get("raId")) if m.get("raId") else None
            rows.append({"gid": gid, "name": grp["name"], "system": grp["system"], "how": m.get("how"), "raId": m.get("raId"),
                         "title": (g or {}).get("title"), "total": (g or {}).get("total"), "icon": (g or {}).get("icon"),
                         "hack": grp["hack"], "copies": len(grp["items"])})
        order = {"name": 0, "none": 1, "manual": 2, "waiting": 3, "file": 4}
        rows.sort(key=lambda r: (order.get(r["how"], 5), r["system"], r["name"].lower()))
        return {"rows": rows}

    def compare(self, uid, other):
        """Every game either of you has earned in, games you both play first."""
        if not self.shares(other):
            raise PermissionError("They don't share their achievements.")
        a = self.store.user(uid).get("games") or {} if self.account(uid) else {}
        b = self.store.user(other).get("games") or {}
        back = self.reverse_map()
        rows = []
        for gid in set(a) | set(b):
            g = a.get(gid) or b.get(gid)
            rows.append({"id": g["id"], "title": g["title"], "console": g["console"], "icon": g["icon"], "total": g["total"],
                         "gid": back.get(g["id"]), "mine": (a.get(gid) or {}).get("got") if gid in a else None,
                         "theirs": (b.get(gid) or {}).get("got") if gid in b else None,
                         "last": max((a.get(gid) or {}).get("last") or 0, (b.get(gid) or {}).get("last") or 0)})
        rows.sort(key=lambda r: (r["mine"] is None or r["theirs"] is None, -(r["last"] or 0)))
        return {"me": self.me(uid), "them": self.me(other), "games": rows,
                "checked": {"me": self.store.user(uid).get("checked"), "them": self.store.user(other).get("checked")}}

    def compare_game(self, uid, other, ra_id):
        """One game, achievement by achievement, both people."""
        if not self.shares(other):
            raise PermissionError("They don't share their achievements.")
        mine = self.game_view(ra_id, uid)
        theirs = (self.store.user(other).get("progress") or {}).get(str(ra_id))
        if theirs is None and str(ra_id) in (self.store.user(other).get("games") or {}):
            self.want("progress", (other, int(ra_id)), 0)
            mine["pending"] = True
        for a in mine["achievements"]:
            e = (theirs or {}).get(str(a["id"]))
            a["theirs"] = e["earned"] if e else None
            a["theirsHardcore"] = bool(e and e["hardcore"])
        mine["them"] = self.me(other)
        mine["theirProgress"] = {"got": len(theirs or {}), "points": sum(a["points"] for a in mine["achievements"] if a["theirs"])}
        return mine

    def playing(self, uid, ra_id):
        """Friends playing this game (who share), for the game tab."""
        out = []
        for p in self.host.people():
            if p["id"] == uid or not self.shares(p["id"]):
                continue
            g = (self.store.user(p["id"]).get("games") or {}).get(str(ra_id))
            if g:
                out.append({"id": p["id"], "name": p["name"], "got": g.get("got", 0), "total": g.get("total", 0)})
        return out

    # ------------------------------------------------ the worker

    def want(self, kind, arg, prio):
        """Ask the worker for something (once: a second ask for the same thing is dropped)."""
        with self.qlock:
            if any(k == kind and a == arg for _, _, k, a in self.queue):
                return False
            self.seq += 1
            self.queue.append((prio, self.seq, kind, arg))
            self.queue.sort()
        self.wake.set()
        return True

    def take(self):
        with self.qlock:
            return self.queue.pop(0) if self.queue else None

    def ok(self):
        if self.failures >= DOWN_AFTER:
            self.host.clear("ra:down")
        self.failures, self.backoff = 0, 0

    def failed(self, e, uid=None):
        """A request failed: a refused key marks that person (and a Problem); anything else waits longer each time."""
        if e.kind == "key" and uid:
            with self.store.lock:
                accs = dict(self.store.accounts())
                fresh = uid in accs and accs[uid].get("status") != "refused"
                if fresh:
                    accs[uid] = dict(accs[uid], status="refused")
                    self.store.put("accounts.json", accs)
            if fresh:
                name = next((p["name"] for p in self.host.people() if p["id"] == uid), uid)
                self.host.report(f"ra:key:{uid}", f"RetroAchievements refused {name}'s key",
                                 hint=f"It may have been reset on retroachievements.org. {name}'s numbers stay as they were until they link again in Your account.",
                                 owner=uid, area="retroachievements")
            return
        self.failures += 1
        self.backoff = min(BACKOFF_MAX, max(BACKOFF_FIRST, self.backoff * 2))
        self.backoff_until = time.time() + self.backoff
        if self.failures == DOWN_AFTER:
            self.host.report("ra:down", "Can't reach RetroAchievements",
                             detail=str(e), hint="Showing the last numbers. It tries again by itself, waiting longer each time. Nothing for you to do.",
                             area="retroachievements")
        self.host.log(f"RetroAchievements: {e} (waiting {self.backoff} s)")

    def night(self, now=None):
        h = time.localtime(now or time.time()).tm_hour
        return NIGHT[0] <= h < NIGHT[1]

    def due(self, now=None):
        """What the worker should do next when nobody's waiting: checks that are due, then night-time work."""
        now = now or time.time()
        for uid, a in sorted(self.store.accounts().items()):
            if a.get("status") == "refused":
                continue
            u = self.store.user(uid)
            every = CHECK_ACTIVE if now - self.seen.get(uid, 0) < ACTIVE_FOR else CHECK_IDLE
            if now - (u.get("checked") or 0) >= every:
                return ("check", uid)
        cons = self.store.consoles()
        if self.any_key() and (not cons or now - cons.get("fetched", 0) > CATALOG_DAYS * 86400 and self.night(now)):
            return ("consoles", None)
        for c in self.needed_consoles():
            cat = self.store.catalog(c)
            if self.any_key() and (not cat or (now - cat.get("fetched", 0) > CATALOG_DAYS * 86400 and self.night(now))):
                return ("catalog", c)
        if self.night(now):
            for uid, a in sorted(self.store.accounts().items()):
                if a.get("status") != "refused" and now - (self.store.user(uid).get("full") or 0) > 20 * 3600:
                    return ("full", uid)
        year = review_year(now)
        if year:
            for uid in sorted(self.store.accounts()):
                if self.year_stale(uid, year, now):
                    return ("year", (uid, year))
        for uid, p in sorted(self.store.get("prefs.json", {}).items()):
            if p.get("connect") and not p.get("connectBad") and now - (p.get("connectChecked") or p.get("connectAt") or 0) > CONNECT_CHECK:
                return ("connectcheck", uid)
        it = self.unhashed(night=self.night(now))
        if it:
            return ("hash", it["id"])
        return None

    def needed_consoles(self):
        systems = {it["system"] for it in self.host.lib_items()} | {SAVE_SYSTEM.get(p, p) for p in self.host.save_platforms()}
        return sorted({CONSOLES[s] for s in systems if s in CONSOLES and self.covered(s)})

    def unhashed(self, night):
        """A library file whose RetroAchievements hash isn't known yet: disc games any time (RAHasher reads a few MB),
        cartridges read before this existed only at night (new ones get it in the library's own first read)."""
        discs = bool(self.host.hasher and os.path.isfile(self.host.hasher))   # no RAHasher yet: disc games wait for it
        for it in self.host.lib_items():
            s = it["system"]
            if ((s in DISC and discs) or (s in CART and night)) and self.covered(s) and (it.get("part") or "game") == "game":
                info = self.host.lib_info(it["id"])
                # tried before reasons were kept: once more, so the page can say why
                if info is not None and "ramd5" not in info and (not info.get("raTried") or s in DISC and discs
                                                                and ("raWhy" not in info or info.get("raWhy") in READ_NOW)):
                    return it
        return None

    def run_one(self, job):
        """Do one job. Network jobs are skipped (and put back) while backing off."""
        kind, arg = job[2], job[3]
        if kind != "hash" and time.time() < self.backoff_until:
            self.want(kind, arg, job[0])
            return False
        self.shared_uid = None
        try:
            getattr(self, "job_" + kind)(arg)
            self.tries.pop((kind, arg), None)
            if kind != "hash":
                self.ok()
            return True
        except RAError as e:
            uid = arg if kind in ("check", "full") else arg[0] if kind in ("progress", "lb", "year") else self.shared_uid
            n = self.tries[(kind, arg)] = self.tries.get((kind, arg), 0) + 1
            if e.kind == "gone":   # not there (a game id RetroAchievements doesn't have): dropped, nobody waits
                self.host.log(f"RetroAchievements: {kind} {arg}: {e} (dropped)")
                return False
            self.failed(e, uid)
            if e.kind == "key" and kind in ("consoles", "catalog", "set", "hashes") and uid:
                self.want(kind, arg, job[0])   # someone else's key next time
            elif e.kind != "key" and n < MAX_TRIES:
                self.want(kind, arg, job[0])
            elif n >= MAX_TRIES:
                self.tries.pop((kind, arg), None)
                self.host.log(f"RetroAchievements: {kind} {arg} failed {n} times: dropped")
            return False
        except Exception as e:   # an answer in a shape nobody expected: logged and dropped, the worker carries on
            self.host.log(f"RetroAchievements: {kind} {arg} went wrong: {e!r} (dropped)")
            return False

    def loop(self):
        """Pages' asks first, then what's due. While backing off, nothing goes to RetroAchievements (asks wait in the
        queue) and only hashing, which is local, carries on."""
        lower_priority()
        while not self.stop:
            backing = time.time() < self.backoff_until
            job = None if backing else self.take()
            if not job:
                nxt = self.due()
                if nxt and (nxt[0] == "hash" or not backing):
                    job = (2, 0, nxt[0], nxt[1])
            if not job:
                self.wake.wait(max(1, min(30, self.backoff_until - time.time())) if backing else 5)
                self.wake.clear()
                continue
            self.run_one(job)

    # ------------------------------------------------ the jobs (each one or a few requests)

    def job_consoles(self, _):
        rows = self.client.get("GetConsoleIDs", self.shared_key()[1], a=1, g=1)
        cons = {str(num(c.get("ID"))): {"name": c.get("Name"), "icon": c.get("IconURL")} for c in rows if num(c.get("ID"))}
        self.store.put("consoles.json", {"fetched": int(time.time()), "consoles": cons})

    def job_catalog(self, console):
        rows = self.client.get("GetGameList", self.shared_key()[1], i=console, f=1, h=1)
        games = [{"id": num(g.get("ID")), "title": g.get("Title") or "", "total": num(g.get("NumAchievements")),
                  "points": num(g.get("Points")), "icon": media(g.get("ImageIcon")), "modified": g.get("DateModified"),
                  "hashes": [h.lower() for h in g.get("Hashes") or []]}
                 for g in rows]
        self.store.put(f"catalog/{int(console)}.json", {"fetched": int(time.time()), "games": games})
        self.build_index(console)

    def job_set(self, ra_id):
        g = self.client.get("GetGameExtended", self.shared_key()[1], i=ra_id)
        self.store.put(f"games/{int(ra_id)}.json", norm_game(g))

    def job_progress(self, arg):
        uid, ra_id = arg
        g = self.client.get("GetGameInfoAndUserProgress", self.key_for(uid), u=self.who(uid), g=ra_id, a=1)
        ng, old = norm_game(g), self.store.game(ra_id)
        for k in ("updated", "players"):   # missing from this answer: keep what the set came with
            if not ng[k] and old:
                ng[k] = old.get(k)
        self.store.put(f"games/{int(ra_id)}.json", ng)
        u = self.user_copy(uid)
        u.setdefault("progress", {})[str(ra_id)] = norm_progress(g)
        total, got, hc = num(g.get("NumAchievements")), num(g.get("NumAwardedToUser")), num(g.get("NumAwardedToUserHardcore"))
        before = ((u.get("games") or {}).get(str(ra_id)) or {}).get("got", 0)
        self.note_passes(uid, ra_id, before, max(got, hc), g.get("Title") or "", total)
        if got or str(ra_id) in (u.get("games") or {}):
            row = (u.setdefault("games", {}).get(str(ra_id)) or {})
            row.update({"id": int(ra_id), "title": g.get("Title") or row.get("title", ""), "consoleId": num(g.get("ConsoleID")),
                        "console": g.get("ConsoleName") or row.get("console", ""), "icon": media(g.get("ImageIcon")),
                        "total": total, "got": max(got, hc), "gotHardcore": hc,
                        "mastered": g.get("HighestAwardKind") == "mastered" or (total > 0 and hc >= total),
                        "last": max([e["earned"] for e in u["progress"][str(ra_id)].values()] or [row.get("last") or 0]) or None})
            u["games"][str(ra_id)] = row
        self.put_user(uid, u)

    def user_copy(self, uid):
        return copy.deepcopy(self.store.user(uid))

    def put_user(self, uid, u):
        """Write a person's record from a job, unless they unlinked while it ran (then nothing comes back)."""
        with self.store.lock:
            if uid in self.store.accounts():
                self.store.put(f"users/{uid}.json", u)
                return True
        return False

    def who(self, uid):
        a = self.account(uid) or {}
        return a.get("ulid") or a.get("user")

    def job_check(self, uid):
        """The cheap check: one profile request. Only when the points (or the last game) moved: what's new since the
        last check, then just those games."""
        key = self.key_for(uid)
        if not key:
            raise RAError("key", "Can't read this person's key")
        u = self.user_copy(uid)
        old = u.get("profile") or {}
        prof = norm_profile(self.client.get("GetUserProfile", key, u=self.who(uid)))
        changed = (prof["points"], prof["softcore"]) != (old.get("points"), old.get("softcore"))
        since = u.get("checked") or 0
        if prof["presence"] and prof["presence"] != old.get("presence"):
            u["presenceAt"] = int(time.time())   # a new status line: they're playing
        u["profile"] = prof
        if changed and since:
            mins = max(5, min(60 * 24 * 7, int((time.time() - since) / 60) + 5))
            new = [norm_recent(r) for r in self.client.get("GetUserRecentAchievements", key, u=self.who(uid), m=mins) or []]
            have = {(r["id"], r["earned"]) for r in u.get("recent") or []}
            fresh = [r for r in new if (r["id"], r["earned"]) not in have]
            u["recent"] = sorted(fresh + (u.get("recent") or []), key=lambda r: r["earned"] or 0, reverse=True)[:RECENT_KEEP]
            for gid in dict.fromkeys(r["gameId"] for r in fresh):
                self.want("progress", (uid, gid), 1)
        if prof["lastGame"] and prof["lastGame"] != old.get("lastGame"):
            self.want("progress", (uid, prof["lastGame"]), 1)
        u["checked"] = int(time.time())
        self.put_user(uid, u)
        if not since:
            self.want("full", uid, 1)

    def job_full(self, uid):
        """Everything they've earned in (on linking, then once a night): their game list, and the latest unlocks."""
        key, who = self.key_for(uid), self.who(uid)
        if not key:
            raise RAError("key", "Can't read this person's key")
        games, off = {}, 0
        while True:
            page = self.client.get("GetUserCompletionProgress", key, u=who, c=PAGE, o=off) or {}
            rows = page.get("Results") or []
            for r in rows:
                c = norm_completion(r)
                if c["id"]:
                    games[str(c["id"])] = c
            off += len(rows)
            if not rows or off >= num(page.get("Total")):
                break
        u = self.user_copy(uid)
        for gid, row in games.items():
            self.note_passes(uid, gid, ((u.get("games") or {}).get(gid) or {}).get("got", 0) if u.get("games") else row["got"], row["got"], row["title"], row["total"])
        u["games"] = games
        for gid, row in games.items():   # which achievements are lit can drift (the hub off for a week, a reset): fetched again
            prog = (u.get("progress") or {}).get(gid)
            if prog is not None and len(prog) != row["got"]:
                self.want("progress", (uid, int(gid)), 2)
        if not u.get("recent"):
            u["recent"] = [norm_recent(r) for r in self.client.get("GetUserRecentAchievements", key, u=who, m=60 * 24 * 30) or []][:RECENT_KEEP]
        u["full"] = int(time.time())
        u["checked"] = u.get("checked") or int(time.time())
        self.put_user(uid, u)

    def year_stale(self, uid, year, now=None):
        """Does this person's year need fetching (again)? Never fetched, fetched more than YEAR_FRESH ago while the
        year is still going, or fetched before it ended."""
        now = now or time.time()
        y = self.store.get(f"year/{uid}-{year}.json", None)
        if not y:
            return True
        ended = year_bounds(year)[1]
        return (y["fetched"] <= ended and now > ended) or (now <= ended and now - y["fetched"] > YEAR_FRESH)

    def job_year(self, arg):
        """A person's year: every unlock (a month at a time) and when they beat or mastered each game, summed up."""
        uid, year = arg
        key, who = self.key_for(uid), self.who(uid)
        lo, hi = year_bounds(year)
        rows = []
        for m in range(1, 13):
            f = int(datetime(year, m, 1).timestamp())
            t = int(datetime(year + (m == 12), 1 if m == 12 else m + 1, 1).timestamp()) - 1
            if f > time.time():
                break
            rows += [norm_earned(r) for r in self.client.get("GetAchievementsEarnedBetween", key, u=who, f=f, t=min(t, hi)) or []]
        games, off = [], 0
        while True:
            page = self.client.get("GetUserCompletionProgress", key, u=who, c=PAGE, o=off) or {}
            res = page.get("Results") or []
            games += [norm_completion(r) for r in res]
            off += len(res)
            if not res or off >= num(page.get("Total")):
                break
        sets = {g: self.store.game(g) for g in {r["gameId"] for r in rows}}
        self.store.put(f"year/{uid}-{year}.json", {"fetched": int(time.time()), "summary": summarize_year(rows, games, year, sets)})

    def year_review(self, viewer, year, now=None):
        """The year in review: yours, and everyone who shares, side by side (most points first)."""
        names = {p["id"]: p["name"] for p in self.host.people()}
        people, pending, me = [], False, None
        for uid in self.store.accounts():
            if uid not in names or not (uid == viewer or self.shares(uid)):
                continue
            if self.year_stale(uid, year, now):
                self.want("year", (uid, year), 0 if uid == viewer else 1)
            y = self.store.get(f"year/{uid}-{year}.json", None)
            if not y:
                pending = pending or uid == viewer
                continue
            s = y["summary"]
            if uid == viewer:
                me = s
            people.append({"who": uid, "name": "You" if uid == viewer else names[uid], "points": s["points"], "unlocks": s["unlocks"],
                           "games": s["games"], "mastered": len(s["mastered"]), "beaten": len(s["beaten"]),
                           "streak": (s.get("streak") or {}).get("days", 0), "topGame": s.get("topGame")})
        people.sort(key=lambda p: (-p["points"], -p["unlocks"], p["name"]))
        return {"year": year, "linked": bool(self.account(viewer)), "me": me, "people": people, "pending": pending}

    def job_connectcheck(self, uid):
        """The kept emulator login: still good? (Signing in with it also keeps it alive for another year.) Refused: a
        Problem says to sign in once again, instead of emulators quietly failing."""
        p = self.prefs(uid)
        token = unprotect(p["connect"]) if p.get("connect") else None
        if not token:
            return
        try:
            self.client.login2(p.get("connectUser"), token=token)
        except RAError as e:
            if e.kind != "key":
                raise
            self.set_pref(uid, "connectBad", int(time.time()))
            name = next((x["name"] for x in self.host.people() if x["id"] == uid), uid)
            self.host.report(f"ra:connect:{uid}", f"{name}'s emulator login stopped working",
                             hint="The RetroAchievements password was probably changed. Sign in once again in Your account (RetroAchievements, Your emulators' login), then sign the emulators in again.",
                             owner=uid, area="retroachievements")
            return
        self.set_pref(uid, "connectChecked", int(time.time()))
        self.host.clear(f"ra:connect:{uid}")

    def job_lb(self, arg):
        """A person's leaderboard entries in one game (API_GetUserGameLeaderboards). None there: kept as none."""
        uid, gid = arg
        try:
            page = self.client.get("GetUserGameLeaderboards", self.key_for(uid), i=gid, u=self.who(uid), c=200) or {}
            rows = [{"id": num(r.get("ID")), "title": r.get("Title") or "", "description": r.get("Description") or "",
                     "asc": bool(r.get("RankAsc")), "format": r.get("Format"), "score": num((r.get("UserEntry") or {}).get("Score")),
                     "formatted": (r.get("UserEntry") or {}).get("FormattedScore") or "", "rank": num((r.get("UserEntry") or {}).get("Rank"))}
                    for r in page.get("Results") or []]
        except RAError as e:
            if e.kind != "gone":
                raise
            rows = []
        self.store.put(f"lb/{uid}-{int(gid)}.json", {"fetched": int(time.time()), "rows": rows})

    def job_hashes(self, gid):
        """Which ROM versions RetroAchievements supports for a game, with their names, labels and patches."""
        page = self.client.get("GetGameHashes", self.shared_key()[1], i=gid) or {}
        rows = [{"md5": str(r.get("MD5") or "").lower(), "name": r.get("Name") or "", "labels": list(r.get("Labels") or []),
                 "patch": r.get("PatchUrl") or None} for r in page.get("Results") or []]
        self.store.put(f"games/{int(gid)}-hashes.json", {"fetched": int(time.time()), "rows": rows})

    def job_hash(self, item_id):
        it = next((x for x in self.host.lib_items() if x["id"] == item_id), None)
        if not it:
            return
        try:
            path = self.host.lib_path(it)
            if it["system"] in DISC:
                h, why = disc_hash_why(self.host.hasher, CONSOLES[it["system"]], path)
                if why:
                    self.host.set_lib_info(item_id, "raWhy", why)
            else:
                import romid
                h = romid.nds_ra_md5(path) if it["system"] == "nds" else romid.cart_sums(it["system"], path)[1]
        except Exception as e:   # never the same file over and over: marked tried, like a format RAHasher can't read
            self.host.log(f"RetroAchievements: couldn't hash {item_id}: {e}")
            h = None
        if h:
            self.host.set_lib_info(item_id, "ramd5", h)
        else:
            self.host.set_lib_info(item_id, "raTried", int(time.time()))   # not again until the file changes

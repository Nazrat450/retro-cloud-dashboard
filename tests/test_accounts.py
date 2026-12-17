"""Accounts and who owns what, in a sandbox: passwords (scrypt, the rules, the leak check stood in for), sessions and
their limits, signing in and the pause after wrong tries, profile pictures re-drawn, the history; and on the dashboard
side, each person's own folders, devices and games, what each person is shown, and which buttons they may use.

    python tests/test_accounts.py
"""
import base64
import io
import json
import time
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ROOT = tempfile.mkdtemp(prefix="rc-accounts-test-")
sys.path.insert(0, HERE)
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)
accounts = server.accounts
accounts.SLOW = 0   # no waiting between wrong tries in a test
server.CFG.base.setdefault("library", {})["transfers"] = os.path.join(ROOT, "transfers")   # never the repo's own folder

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except Exception as e:
        return str(e) or type(e).__name__
    return None


A = server.ACCOUNTS
GOOD = "correct horse battery staple"

print("Passwords")
h = accounts.hash_password(GOOD)
check("only a scrypt fingerprint is kept, never the password", h.startswith("scrypt$") and GOOD not in h)
check("  the right password matches it, a wrong one doesn't", accounts.check_password(GOOD, h) and not accounts.check_password("nope", h))
check("  two fingerprints of the same password differ (salted)", accounts.hash_password(GOOD) != h)
check("  a damaged fingerprint never matches", not accounts.check_password(GOOD, "scrypt$x") and not accounts.check_password(GOOD, "md5$1$2$3$4$5"))
check("a password must be 12 characters", "12" in accounts.password_problem("short pass"))
check("  and not one character over and over", "easy" in accounts.password_problem("aaaaaaaaaaaaaaa", fetch=lambda p: ""))
check("  and not a famous one", "leaks" in accounts.password_problem("password1234", fetch=lambda p: ""))
check("  nor too long, nor empty", "long" in accounts.password_problem("x" * 300) and accounts.password_problem("") and accounts.password_problem(None))
check("a temporary password only needs 6", accounts.password_problem("Temp123", temporary=True) is None
      and accounts.password_problem("abc", temporary=True))
import hashlib   # noqa: E402
sha = hashlib.sha1(GOOD.encode()).hexdigest().upper()
asked = []
leaky = lambda prefix: (asked.append(prefix), f"0000000000000000000000000000000000A:3\n{sha[5:]}:12\n")[1]
check("a password found in known leaks is refused (only the first 5 characters of its SHA-1 are sent)",
      accounts.leaked(GOOD, leaky) and asked == [sha[:5]])
check("  one that isn't is fine", accounts.password_problem(GOOD, fetch=lambda p: "ABC:1\n") is None)
check("  with no internet the check can't tell, so it lets it through", accounts.leaked("a perfectly fine phrase") is False)
check("  a broken reply from the leak service doesn't stop anyone", accounts.leaked(GOOD, lambda p: 1 / 0) is False)

print("Making people")
m = A.create("Casey", " Casey@Example.com ", "Temp123", role="admin")
check("the first account is made with a temporary password to change", m["id"] == "casey" and m["mustChange"] and m["email"] == "casey@example.com")
check("  and is the admin who owns everything from before", A.admin_id() == "casey" and server.admin_id() == "casey")
d = A.create("Ríley!", "riley@example.com", "letmein1", colour="#nope")
check("names become short ids, colours are picked from the palette, each a different one",
      d["id"] == "riley" and d["colour"] in accounts.COLOURS and d["colour"] != m["colour"] and d["role"] == "player")
check("  a second person with the same name gets their own id", accounts.slug("Riley", {"riley"}) == "riley2" and accounts.slug("!!!", set()) == "user")
check("  someone else's email can't be used twice", "already" in raises(A.create, "X", "RILEY@example.com", "letmein1"))
check("  nor something that isn't an email, an empty name or an unknown role",
      raises(A.create, "X", "not-an-email", "letmein1") and raises(A.create, "", "x@y.z", "letmein1") and raises(A.create, "X", "x@y.z", "letmein1", role="boss"))
check("  nor a temporary password under 6", raises(A.create, "X", "x@y.zz", "abc"))
sam = A.create("Sam", "sam@example.com", "letmein1")
check("the page is never sent anyone's password fingerprint", "hash" not in accounts.Accounts.public(A.get("sam")) and accounts.Accounts.public(None) is None)
check("people are found by email whatever its case", A.by_email("SAM@example.com")["id"] == "sam")

print("Signing in")
check("a wrong password is refused, with the same words as an unknown email (nobody learns who has an account)",
      raises(A.sign_in, "casey@example.com", "wrong", "1.2.3.4") == raises(A.sign_in, "nobody@example.com", "wrong", "1.2.3.5"))
tok, u = A.sign_in("casey@example.com", "Temp123", "1.2.3.4", "Mozilla/5.0 (Windows NT 10.0) Chrome/130")
check("the right one gives a session, and the cookie itself is never stored", u["id"] == "casey" and tok not in open(A.sessions_file).read())
check("  the session finds its person", A.session(tok)["id"] == "casey" and A.session("made-up") is None and A.session(None) is None)
check("  the history says who signed in and with what", "Chrome on Windows" in A.history(5)[0]["text"])
for i in range(5):
    raises(A.sign_in, "sam@example.com", "wrong", f"9.9.9.{i}")
check("after 5 wrong tries for an account, it pauses, even with the right password", "paused" in raises(A.sign_in, "sam@example.com", "letmein1", "8.8.8.8"))
check("  and the history shows it, marked as a problem", A.history(1)[0]["bad"] and "paused" in A.history(1)[0]["text"])
for i in range(5):
    raises(A.sign_in, f"ghost{i}@example.com", "wrong", "6.6.6.6")
check("5 wrong tries from one address pause that address for every account",
      "paused" in raises(A.sign_in, "riley@example.com", "letmein1", "6.6.6.6") and A.paused("x@y.z", "6.6.6.6") > 0)
A.fails.clear()
tok_s, _ = A.sign_in("sam@example.com", "letmein1", "7.7.7.7")
A.set_locked("sam", True, by="casey")
check("locking someone ends their sessions and stops them signing in",
      A.session(tok_s) is None and "locked" in raises(A.sign_in, "sam@example.com", "letmein1", "7.7.7.7"))
A.set_locked("sam", False)
check("  unlocking lets them back", A.sign_in("sam@example.com", "letmein1", "7.7.7.7")[1]["id"] == "sam")
check("  the last admin can't be locked out", "last admin" in raises(A.set_locked, "casey", True) and raises(A.set_locked, "nobody", True))
import threading as _th   # noqa: E402
checked = []
_real_check = accounts.check_password


def _slow_check(pw, h):
    checked.append(pw)
    time.sleep(0.3)
    return False


accounts.check_password = _slow_check
burst = [_th.Thread(target=lambda: raises(A.sign_in, "casey@example.com", "guess", "6.6.6.6")) for _ in range(12)]
[t.start() for t in burst]
[t.join() for t in burst]
check("12 wrong guesses sent at the same moment: only 5 are ever checked, the rest are told it's paused", len(checked) == 5)
accounts.check_password = _real_check
A.fails.clear()
tok_home, _ = A.sign_in("casey@example.com", "Temp123", "10.0.0.5")
for _ in range(6):
    raises(A.sign_in, "casey@example.com", "wrong", "203.0.113.50")
check("a stranger's wrong guesses at your email pause signing in from elsewhere...",
      "paused" in raises(A.sign_in, "casey@example.com", "Temp123", "203.0.113.51"))
check("  ...but not from where you're already signed in", A.sign_in("casey@example.com", "Temp123", "10.0.0.5")[1]["id"] == "casey")
A.fails.clear()
_real_checks, accounts.CHECKS = accounts.CHECKS, _th.BoundedSemaphore(1)
accounts.CHECKS.acquire()
_real_wait, accounts.CHECK_WAIT = accounts.CHECK_WAIT, 0.1
check("when the hub is busy checking other sign-ins, it says to try again (and that try isn't counted as wrong)",
      "try again" in raises(A.sign_in, "casey@example.com", "Temp123", "10.0.0.7") and not A.fails.get("ip:10.0.0.7"))
accounts.CHECKS, accounts.CHECK_WAIT = _real_checks, _real_wait
s = A._sessions[A._key(tok)]
s["used"] -= accounts.SESSION_IDLE + 5
check("a session unused for 12 hours ends", A.session(tok) is None)
tok, _ = A.sign_in("casey@example.com", "Temp123", "1.2.3.4")
A._sessions[A._key(tok)]["created"] -= accounts.SESSION_DAYS * 86400 + 5
check("  and any session after 14 days", A.session(tok) is None)
tok, _ = A.sign_in("casey@example.com", "Temp123", "1.2.3.4")
A._sessions[A._key(tok)]["used"] -= 120
A.session(tok)
check("  using one keeps it going", accounts._now() - A._sessions[A._key(tok)]["used"] < 5 and A.signed_in_now("casey") and not A.signed_in_now("riley"))
rtok, _ = A.sign_in("casey@example.com", "Temp123", "1.2.3.4", remember=True)
A._sessions[A._key(rtok)]["used"] -= accounts.SESSION_IDLE + 5
A._sessions[A._key(rtok)]["created"] -= accounts.SESSION_DAYS * 86400 + 5
check("a remembered session outlasts 12 hours unused and 14 days", A.session(rtok)["id"] == "casey")
A._sessions[A._key(rtok)]["created"] -= accounts.REMEMBER_DAYS * 86400
check("  but not 30 days", A.session(rtok) is None)
other, _ = A.sign_in("casey@example.com", "Temp123", "1.2.3.9")
A.sign_out(other)
check("signing out ends that session only", A.session(other) is None and A.session(tok)["id"] == "casey" and not A.sign_out(other))
A.sessions_file_before = open(A.sessions_file).read()
A2 = accounts.Accounts(A.root)
check("sessions and people survive the dashboard restarting", A2.session(tok)["id"] == "casey" and len(A2.users()) == 3)

print("Changing passwords")
second, _ = A.sign_in("casey@example.com", "Temp123", "1.2.3.4")
check("your current password has to be right", "isn't right" in raises(A.set_password, "casey", GOOD, current="wrong", fetch=lambda p: ""))
check("  the new one follows the rules", "12" in raises(A.set_password, "casey", "short", current="Temp123"))
A.set_password("casey", GOOD, current="Temp123", keep_session=tok, fetch=lambda p: "")
check("changing it ends the first-sign-in step and signs you out everywhere else",
      not A.get("casey")["mustChange"] and A.session(tok) and A.session(second) is None)
check("  the old password stops working", raises(A.sign_in, "casey@example.com", "Temp123", "1.2.3.4") and A.sign_in("casey@example.com", GOOD, "1.2.3.4"))
check("  choosing the one you already have isn't a change", "different" in raises(A.set_password, "casey", GOOD, fetch=lambda p: ""))
A.set_password("riley", "newtemp1", temporary=True, by="casey")
check("the admin resetting someone's sets a temporary one they must replace", A.get("riley")["mustChange"] and raises(A.set_password, "nobody", "x"))

print("Details, pictures, removing")
A.edit("riley", name="Riley", email="rly@example.com", colour=accounts.COLOURS[3])
check("name, email and colour can be changed", A.get("riley")["name"] == "Riley" and A.by_email("rly@example.com") and A.get("riley")["colour"] == accounts.COLOURS[3])
check("  but not to someone else's email, a non-email, an empty name or a colour off the palette",
      raises(A.edit, "riley", email="sam@example.com") and raises(A.edit, "riley", email="x") and raises(A.edit, "riley", name=" ")
      and raises(A.edit, "riley", colour="#123456") and raises(A.edit, "ghost", name="x"))
from PIL import Image   # noqa: E402
img = Image.new("RGB", (800, 600), (200, 30, 30))
exif = Image.Exif()
exif[0x010E] = "taken at 51.5N 0.12W"   # hidden text riding along in the photo, like location data
buf = io.BytesIO()
img.save(buf, "JPEG", exif=exif)
raw = buf.getvalue()
check("  (the test photo carries hidden data)", b"Exif" in raw and b"51.5N" in raw)
out = accounts.redraw_picture(raw, {"x": 700, "y": -5, "size": 2000})
pic = Image.open(io.BytesIO(out))
check("a picture is re-drawn by us as a small square WebP, with nothing else from the upload (no location data)",
      pic.format == "WEBP" and pic.size == (256, 256) and b"Exif" not in out and b"51.5N" not in out and not pic.getexif())
check("  a crop outside the photo is kept inside it", accounts.redraw_picture(raw) and Image.open(io.BytesIO(accounts.redraw_picture(raw))).size == (256, 256))
gif = io.BytesIO()
img.save(gif, "GIF")
check("  only JPEG, PNG or WebP", "JPEG" in raises(accounts.redraw_picture, gif.getvalue()))
check("  not something that isn't a picture, nothing empty, nothing over 5 MB, no nonsense crop",
      raises(accounts.redraw_picture, b"not a picture") and raises(accounts.redraw_picture, b"")
      and raises(accounts.redraw_picture, b"x" * (5 * 2 ** 20 + 1)) and raises(accounts.redraw_picture, raw, {"x": "a"}))
A.set_picture("riley", raw, by="riley")
first_pic = A.get("riley")["picture"]
A.set_picture("riley", raw, by="riley")
pic2 = A.get("riley")["picture"]
check("a new picture replaces the old file", A.picture_path(pic2) and not A.picture_path(first_pic))
check("  only our own picture names are ever served", A.picture_path("../users.json") is None and A.picture_path("x.webp") is None)
A.clear_picture("riley")
check("  removing it removes the file", A.get("riley")["picture"] is None and not A.picture_path(pic2))
A.remove("sam", by="casey")
check("a player can be removed (their saves are kept on the hub); the admin can't",
      A.get("sam") is None and "admin" in raises(A.remove, "casey") and raises(A.remove, "nobody"))
check("the history can be read for one person, newest first", all(h["user"] == "riley" for h in A.history(50, user="riley")) and A.history(3, user="nobody") == [])
with open(A.log_file, "a") as f:
    f.write("not json\n")
check("  a damaged line in it is skipped", A.history(2)[0])
check("browsers are named plainly", accounts.describe_agent("Mozilla/5.0 (Linux; Android 14) SamsungBrowser/25 Chrome/121") == "Samsung Internet on Android"
      and accounts.describe_agent("") == "a browser")
empty = accounts.Accounts(os.path.join(ROOT, "nobody-here"))
check("with no accounts file, nobody exists yet", empty.users() == [] and empty.history() == [] and empty.admin_id() is None)

# ---------------------------------------------------------------- the dashboard side
print("Who owns what")
server.CFG.base["nasRoot"] = "//NAS/Share/CloudSaves"
server.CFG.base["public"] = {}
server.CFG.base.pop("usersRoot", None)
check("the admin keeps their folder ids; someone else's end in @their id",
      server.user_folder("gba-mgba", "casey") == "gba-mgba" and server.user_folder("gba-mgba", "riley") == "gba-mgba@riley")
check("  and a folder says whose it is", server.folder_owner("gba-mgba@riley") == "riley" and server.folder_owner("gba-mgba") == "casey")
check("the admin's saves stay in CloudSaves; everyone else's go in CloudSaves-Users\\<id>",
      server.nas_root("casey") == "//NAS/Share/CloudSaves" and server.nas_root("riley") == "//NAS/Share/CloudSaves-Users/riley")
check("  outside any request, work is in the admin's area", server.space() == "casey" and server.current_user() is None and not server.is_admin())
with server.in_space("riley"):
    check("  inside someone's, their backups, conflicts and slots go in their own tree",
          server.space() == "riley" and server.backup_root().replace(chr(92), "/").endswith("riley/_backups")
          and server.conf_root().replace(chr(92), "/").endswith("riley/_conflicts") and server.slots_root().replace(chr(92), "/").endswith("riley/_slots"))
check("  and back to the admin's afterwards", server.backup_root() == server.CFG.get("backupRoot"))
server.CFG.local.setdefault("devices", {})["FOLDDEV"] = {"label": "Galaxy Fold", "owner": "riley"}
server.CFG.local["extraDevices"] = [{"id": "N3DS-riley", "label": "Riley's 3DS", "type": "n3ds", "owner": "riley", "state": "x.json"}]
server.CFG.local["libDevices"] = {"INBOX-riley": {"name": "Riley's PC", "owner": "riley"}}
check("devices say whose they are; anything from before accounts is the admin's",
      server.device_owner("FOLDDEV") == "riley" and server.device_owner("N3DS-riley") == "riley" and server.device_owner("INBOX-riley") == "riley"
      and server.device_owner("PC") == "casey" and server.device_owner(None) == "casey")
check("games of other people carry their id; the shared art and names don't",
      server.game_owner("gba:emerald@riley") == "riley" and server.base_game_key("gba:emerald@riley") == "gba:emerald"
      and server.game_owner("gba:emerald") == "casey" and server.game_owner("gba:me@nobody") == "casey" and server.base_game_key("gba:x") == "gba:x")
mine = server.plats("riley")
gba = next(p for p in mine if p["id"] == "gba")
check("someone's platforms use their folders and their own 3DS, never the admin's phone-over-ADB",
      gba["folder"] == "gba-mgba@riley" and gba["extraDevices"] == ["N3DS-riley"]
      and not any(p.get("adbDevice") for p in mine) and next(p for p in server.plats("casey") if p["id"] == "gc").get("adbDevice"))
check("everyone's platforms, the admin's first", [o for _, o in server.all_plats()][0] == "casey" and {o for _, o in server.all_plats()} == {"casey", "riley"})

print("What each person is shown")
snap = {"devices": [{"id": "HUB", "hub": True, "folders": ["gba-mgba", "gba-mgba@riley"]},
                    {"id": "PC", "owner": "casey", "folders": ["gba-mgba"]},
                    {"id": "FOLDDEV", "owner": "riley", "folders": ["gba-mgba@riley"], "canSync": ["gba-mgba@riley", "gba-mgba"]}],
        "platforms": [{"id": "gba", "folder": "gba-mgba", "owner": "casey", "devices": ["HUB", "PC"]},
                      {"id": "gba", "folder": "gba-mgba@riley", "owner": "riley", "devices": ["HUB", "FOLDDEV"]}],
        "games": [{"key": "gba:emerald", "owner": "casey"}, {"key": "gba:emerald@riley", "owner": "riley"}],
        "conflicts": [{"game": "gba:emerald"}, {"game": "gba:emerald@riley"}],
        "backups": [{"file": "a", "owner": "casey"}, {"file": "b", "owner": "riley"}],
        "guard": [{"folder": "gba-mgba"}, {"folder": "gba-mgba@riley"}], "bridges": [{"id": "gba"}]}
dm = server.filter_snapshot(snap, A.get("riley"))
check("a player sees only their own devices, platforms, games, conflicts, backups and kept-back saves",
      [d["id"] for d in dm["devices"]] == ["HUB", "FOLDDEV"] and [g["key"] for g in dm["games"]] == ["gba:emerald@riley"]
      and [c["game"] for c in dm["conflicts"]] == ["gba:emerald@riley"] and [b["file"] for b in dm["backups"]] == ["b"]
      and [g["folder"] for g in dm["guard"]] == ["gba-mgba@riley"] and [p["folder"] for p in dm["platforms"]] == ["gba-mgba@riley"])
check("  the hub shows only their folders, and nobody else's devices appear anywhere",
      dm["devices"][0]["folders"] == ["gba-mgba@riley"] and dm["devices"][1]["canSync"] == ["gba-mgba@riley"]
      and dm["platforms"][0]["devices"] == ["HUB", "FOLDDEV"] and dm["bridges"] == [])
mm = server.filter_snapshot(snap, A.get("casey"))
check("the admin sees their own the same way, plus the bridges", [g["key"] for g in mm["games"]] == ["gba:emerald"]
      and [d["id"] for d in mm["devices"]] == ["HUB", "PC"] and mm["bridges"] == [{"id": "gba"}])
snap["games"] = [{"key": "gba:emerald", "owner": "casey", "name": "Emerald", "conflict": [{"id": "c1", "since": "t"}]},
                 {"key": "gba:emerald@riley", "owner": "riley", "name": "Emerald", "conflict": [{"id": "c2"}]},
                 {"key": "gba:ruby", "owner": "casey", "conflict": []}]
was = server.STATE.snapshot
server.STATE.snapshot = snap
try:
    dc, mc = server.device_conflicts(A.get("riley")), server.device_conflicts(A.get("casey"))
finally:
    server.STATE.snapshot = was
# after a restart: the last picture kept is shown (marked restored) until the first scan, and never acted on
_was, _saved = server.STATE.snapshot, dict(server.SNAP_SAVED)
try:
    server.STATE.snapshot = {"generated": None, "error": "starting up", "games": [], "platforms": [], "devices": []}
    server.SNAP_SAVED.update(live=False, old={"generated": "2026-12-15T10:00:00+00:00", "games": [{"key": "gba:emerald"}], "devices": []})
    shown = server.shown_snapshot()
    acted_on = server.STATE.snapshot["games"]
    server.publish_snapshot({"generated": "2026-12-15T10:01:00+00:00", "games": [{"key": "gba:ruby"}], "devices": []}, time.time())
    after = server.shown_snapshot()
finally:
    server.STATE.snapshot = _was
    server.SNAP_SAVED.clear(); server.SNAP_SAVED.update(_saved)
# a newer picture inside the 2 minutes between writes isn't skipped: it's written when they're up (and before a restart)
_was, _saved, _file = server.STATE.snapshot, dict(server.SNAP_SAVED), server.SNAP_SAVED_FILE
try:
    server.SNAP_SAVED_FILE = os.path.join(tempfile.mkdtemp(), "saves-snapshot.json")
    server.SNAP_SAVED.update(at=time.time(), later=None)
    server.STATE.snapshot = {"generated": "2026-12-15T16:15:06+00:00", "games": [{"key": "nds:browsersave"}], "devices": []}
    server.keep_snapshot(server.STATE.snapshot)
    waiting = server.SNAP_SAVED["later"] is not None and not os.path.exists(server.SNAP_SAVED_FILE)
    server.SNAP_SAVED["later"].cancel()
    server.keep_snapshot_later()   # (what the timer runs when the 2 minutes are up)
    kept = json.load(open(server.SNAP_SAVED_FILE, encoding="utf-8"))
finally:
    server.STATE.snapshot, server.SNAP_SAVED_FILE = _was, _file
    server.SNAP_SAVED.clear(); server.SNAP_SAVED.update(_saved)
check("a saves picture newer than the last one kept is written when the 2 minutes are up, not skipped",
      waiting and [g["key"] for g in kept["games"]] == ["nds:browsersave"])
check("straight after a restart the Saves page gets the last picture kept, marked restored, while the hub itself waits for its scan",
      shown.get("restored") and [g["key"] for g in shown["games"]] == ["gba:emerald"] and not shown.get("error") and acted_on == [])
check("  the first real scan replaces it", not after.get("restored") and [g["key"] for g in after["games"]] == ["gba:ruby"])
# remote play: a PSP save folder read for the player, and its fingerprint (what the browser started from)
_pd = tempfile.mkdtemp(prefix="rc-psp-")
os.makedirs(os.path.join(_pd, "ULUS10000DATA00"))
with open(os.path.join(_pd, "ULUS10000DATA00", "DATA.BIN"), "wb") as _f:
    _f.write(b"psp save")
_files = server.play_folder_files({"files": [{"rel": "ULUS10000DATA00/DATA.BIN"}, {"rel": "ULUS10000DATA00/GONE.BIN"}]}, _pd)
check("remote play reads a PSP save folder's files for the player (a file that's gone is left out)",
      _files == {"ULUS10000DATA00/DATA.BIN": b"psp save"}
      and server.folder_sig(_files) != server.folder_sig({"ULUS10000DATA00/DATA.BIN": b"other"}))
check("the app's conflict alerts: only the person's own games with two saves to choose between",
      [(c["key"], c["id"]) for c in dc["conflicts"]] == [("gba:emerald@riley", "c2")]
      and mc["conflicts"] == [{"key": "gba:emerald", "name": "Emerald", "id": "c1", "since": "t"}])
server.device_open(A.get("riley"), {"key": "gba:emerald@riley"})
_on = server.open_next(A.get("riley"))
server.OPEN_NEXT["riley"] = ("gba:emerald@riley", 0)   # long ago
check("a tapped save alert queues only the person's own game, for a short while",
      isinstance(raises(server.device_open, A.get("riley"), {"key": "gba:emerald"}), str)
      and server.open_next(A.get("casey"))["key"] is None and _on["key"] == "gba:emerald@riley" and _on["id"]
      and server.open_next(A.get("riley"))["key"] is None)
server.save_json(server.POOL_ADDED_FILE, {"it2": "riley"})
lib = {"devices": [{"id": "PC"}, {"id": "INBOX-riley"}], "items": [{"id": "it1", "on": ["PC"]}, {"id": "it2", "on": ["PC", "INBOX-riley"]}],
       "groups": {"g1": {"files": 1, "on": ["PC"]}, "g2": {"files": 0, "on": ["PC"]}, "g3": {"files": 0, "on": ["INBOX-riley"]}},
       "transfers": [{"device": "PC"}, {"device": "INBOX-riley"}], "gm9": [{"tid": "x"}]}
dl = server.filter_library(lib, A.get("riley"))
check("on the ROM tab, a player sees the whole pool but only their devices and transfers",
      [d["id"] for d in dl["devices"]] == ["INBOX-riley"] and [it["on"] for it in dl["items"]] == [[], ["INBOX-riley"]]
      and set(dl["groups"]) == {"g1", "g3"} and dl["transfers"] == [{"device": "INBOX-riley"}] and dl["gm9"] == [])
check("  and who added each pool game (one nobody uploaded says nothing)", [it["addedBy"] for it in dl["items"]] == ["", "Riley"])

print("Which buttons each person may use")
rly, cas = A.get("riley"), A.get("casey")
refused = lambda u, p, b: isinstance(raises(server.authorize, u, p, b), str)
check("pool deletes, renames, your PC's Steam and new platforms are the admin's",
      refused(rly, "/api/library/nas-delete", {}) and refused(rly, "/api/platforms/add", {}) and not refused(cas, "/api/library/nas-delete", {}))
check("someone else's device, game or save folder is refused, for the admin too",
      refused(rly, "/api/library/send", {"device": "PC"}) and refused(cas, "/api/library/send", {"device": "INBOX-riley"})
      and refused(rly, "/api/games/rename", {"key": "gba:emerald"}) and refused(cas, "/api/slots/store", {"key": "gba:emerald@riley"})
      and refused(rly, "/api/conflicts/resolve", {"folder": "gba-mgba"}))
check("  their own are fine", not refused(rly, "/api/library/send", {"device": "INBOX-riley"}) and not refused(rly, "/api/games/rename", {"key": "gba:emerald@riley"})
      and not refused(rly, "/api/conflicts/resolve", {"folder": "gba-mgba@riley"}) and not refused(rly, "/api/save/import", {}))
check("a device can only be given the person's own save folders",
      refused(rly, "/api/devices/connect", {"folders": ["gba-mgba"]}) and not refused(rly, "/api/devices/connect", {"folders": ["gba-mgba@riley"]}))
server.save_json(server.GUARD_FILE, {"incidents": [{"id": "inc1", "folder": "gba-mgba", "state": "open"}]})
os.makedirs(server.transfers_dir(), exist_ok=True)
server.save_json(os.path.join(server.transfers_dir(), "job1.json"), {"id": "job1", "device": "PC"})
check("kept-back saves and transfers are checked against their owner too",
      refused(rly, "/api/guard/resolve", {"id": "inc1"}) and not refused(cas, "/api/guard/resolve", {"id": "inc1"})
      and refused(rly, "/api/library/cancel", {"id": "job1"}) and not refused(cas, "/api/library/cancel", {"id": "job1"}))

print("Saves never cross people (the strict list)")
eve_key = "gba:emerald@eve"
check("every game action refuses a game that isn't the requester's: the admin's, a third person's, a missing or odd key",
      all(refused(rly, p, {f: k}) for p, f in server.BY_GAME.items() for k in ("gba:emerald", eve_key) + (() if p == "/api/save/import" else (None, "")))
      and all(refused(rly, p, {f: ["gba:emerald@riley"]}) for p, f in server.BY_GAME.items())
      and all(refused(cas, p, {f: k}) for p, f in server.BY_GAME.items() for k in ("gba:emerald@riley", eve_key)))
check("  and their own still works", all(not refused(rly, p, {f: "gba:emerald@riley"}) for p, f in server.BY_GAME.items()))
check("a device's folders must be a list of the person's own folder ids (a string, or anything else, is refused)",
      refused(rly, "/api/devices/connect", {"folders": "gba-mgba@riley"}) and refused(rly, "/api/devices/connect", {"folders": [1]})
      and refused(rly, "/api/devices/connect", {"folders": ["gba-mgba@riley", eve_key]}))
check("only the admin adds a device by its ID; everyone else claims theirs with the code from its own app",
      refused(rly, "/api/devices/add", {"folders": ["gba-mgba@riley"]}) and not refused(cas, "/api/devices/add", {"folders": ["gba-mgba"]}))
_hub = server.hub_id
server.hub_id = lambda: "HUBHUB1-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG"
check("nobody changes which save folders the Hub has, the admin included",
      refused(cas, "/api/devices/edit", {"deviceID": server.hub_id(), "folders": []}) and refused(rly, "/api/devices/edit", {"deviceID": server.hub_id(), "folders": ["gba-mgba@riley"]}))
server.hub_id = _hub
PID = "PIXEL77-QQQQQQQ-RRRRRRR-SSSSSSS-TTTTTTT-UUUUUUU-VVVVVVV-WWWWWWW"
_pending = server.pending_devices
server.pending_devices = lambda: [{"id": PID, "short": PID[:7], "name": "Pixel 7", "address": "203.0.113.5:22000"}]
pd, pm = server.pending_for(rly), server.pending_for(cas)
check("a player sees waiting devices by name only: never their ID, code or address",
      len(pd) == 1 and set(pd[0]) == {"ref", "name"} and PID[:7] not in json.dumps(pd) and pm[0]["id"] == PID)
check("  and claims one only with the first 7 characters of its ID (from that device's own app)",
      server.claimed_device({"pending": pd[0]["ref"], "code": PID[:7].lower()}) == PID
      and "doesn't match" in raises(server.claimed_device, {"pending": pd[0]["ref"], "code": "AAAAAAA"})
      and raises(server.claimed_device, {"pending": pd[0]["ref"]}) and raises(server.claimed_device, {"deviceID": PID})
      and raises(server.claimed_device, {"pending": "made-up", "code": PID[:7]}))
server.pending_devices = _pending
check("a game's save key always carries its owner (the admin's has none)",
      server.owned_key("gba:x", "riley") == "gba:x@riley" and server.owned_key("gba:x", "casey") == "gba:x" and server.owned_key("gba:x", None) == "gba:x")
_owner = server.device_owner
server.device_owner = lambda did: "riley" if did == "RLYS-PC" else _owner(did)
sj = server.queue_steam({"id": "gba/x.gba", "system": "gba", "key": "gba:x", "name": "X", "file": "x.gba", "rel": "x.gba"}, "/GBA/x.gba", "/GBA", device="RLYS-PC")
check("Add to Steam on someone's PC goes in their game's history, not the admin's", sj["gkey"] == "gba:x@riley")
os.remove(os.path.join(server.transfers_dir(), sj["id"] + ".json"))
server.device_owner = _owner
conf_dir = os.path.join(ROOT, "conf-iso")
os.makedirs(os.path.join(conf_dir, "held"), exist_ok=True)
_conf, _add = server.conf_root, server.add_event
server.conf_root = lambda: conf_dir
said = []
server.add_event = lambda key, kind, text, *a, **k: said.append((key, kind))
both = [{"key": "gba:emerald", "conflict": [{"id": "3ds-same"}]}, {"key": "gba:emerald@riley", "conflict": [{"id": "3ds-same"}]}]
server.note_new_conflicts(both)
check("two people's conflicts over a same-named game are each announced in their own game",
      sorted(said) == [("gba:emerald", "conflict"), ("gba:emerald@riley", "conflict")])
said.clear()
server.note_new_conflicts(both[:1])
check("  and settling one person's says so only in their game", said == [("gba:emerald@riley", "settled")])
said.clear()
server.save_json(server.HELD_SEEN_FILE, {"3ds-same": {"at": "x", "game": "gba:emerald"}})   # remembered the old way (by id only)
server.note_new_conflicts(both)
check("  an older record (by id alone) still counts for its own game, and never hides someone else's",
      said == [("gba:emerald@riley", "conflict")])
server.conf_root, server.add_event = _conf, _add
gdir = os.path.join(ROOT, "iso-saves", "riley", "GBA")
os.makedirs(gdir, exist_ok=True)
check("a held conflict pointing outside the game's own save folder is never read or written",
      raises(server.held_inside, {"versions": [{"path": os.path.join(ROOT, "iso-saves", "casey", "GBA", "Emerald.sav")}]}, gdir)
      and raises(server.held_inside, {"versions": [{"path": os.path.join(gdir, "..", "..", "casey", "GBA", "Emerald.sav")}]}, gdir)
      and raises(server.held_inside, {"versions": [{"copy": "..\\..\\casey\\x.json"}]}, gdir)
      and server.held_inside({"versions": [{"path": os.path.join(gdir, "Emerald.sav")}, {"copy": "3ds-1.sav"}]}, gdir) is None)
z1 = A.create("Zed", "zed@example.com", "letmein1")
A.remove(z1["id"])
z2 = A.create("Zed", "zed.again@example.com", "letmein1")
check("a removed person's id is never given out again (a new one never inherits their saves or folders)",
      z1["id"] == "zed" and z2["id"] != "zed" and "zed" in (A._users.get("retired") or []))
A.remove(z2["id"])

print("Accounts on the dashboard")
server.REQ.user = cas
calls = []


class FakeST:
    folders = [{"id": "gba-mgba", "label": "GBA", "path": r"\\NAS\Share\CloudSaves\GBA (mGBA .srm)", "devices": [{"deviceID": "HUB"}], "rescanIntervalS": 3600},
               {"id": "ds-melonds", "label": "DS", "path": "//NAS/Share/CloudSaves/DS", "devices": [{"deviceID": "HUB"}]}]

    ignores = {}   # folder id -> its ignore list on the hub

    def get(self, path, **k):
        if path == "/rest/db/ignores":
            return {"ignore": list(self.ignores.get(k.get("folder"), []))}
        return {"/rest/config/folders": [dict(f) for f in self.folders], "/rest/system/status": {"myID": "HUB"}}[path]

    def call(self, method, path, body=None, timeout=10):
        calls.append((method, path, body))
        if path.startswith("/rest/config/folders/"):
            self.folders = [f for f in self.folders if f["id"] != body["id"]] + [body]
        elif path.startswith("/rest/db/ignores?"):
            import urllib.parse
            self.ignores[urllib.parse.parse_qs(path.split("?", 1)[1])["folder"][0]] = list(body["ignore"])


server.ST = FakeST()
made_dirs = []
server.os.makedirs = (lambda real: lambda p, exist_ok=False: made_dirs.append(p) if p.startswith(("//NAS", "\\\\NAS")) else real(p, exist_ok=exist_ok))(server.os.makedirs)
r = server.account_action("/api/users/add", {"name": "Jo", "email": "jo@example.com", "password": "letmein1"}, cas, "t")
jo_folders = [b for m_, p, b in calls if p.startswith("/rest/config/folders/") and b["id"].endswith("@jo")]
check("adding a person makes their Syncthing folders (hub only until they add devices), like the admin's",
      r["ok"] and {f["id"] for f in jo_folders} == {"gba-mgba@jo", "ds-melonds@jo"}
      and all(f["devices"] == [{"deviceID": "HUB", "introducedBy": "", "encryptionPassword": ""}] for f in jo_folders)
      and next(f for f in jo_folders if f["id"] == "gba-mgba@jo")["rescanIntervalS"] == 3600)
check("  in their own NAS tree, with the same folder names",
      next(f for f in jo_folders if f["id"] == "gba-mgba@jo")["path"] == r"\\NAS\Share\CloudSaves-Users\jo\GBA (mGBA .srm)"
      and next(f for f in jo_folders if f["id"] == "ds-melonds@jo")["path"] == "//NAS/Share/CloudSaves-Users/jo/DS" and len(made_dirs) == 2)
ign = server.ST.ignores
check("the hub's side of their folders takes only save files (their device's folder may hold the games too); the admin's are as they were",
      ign.get("gba-mgba@jo") == [server.SAVE_ONLY_NOTE, "!(?i)/*.sav", "!(?i)/*.srm", "!(?i)/*.rtc", "*"]
      and ign.get("ds-melonds@jo") == [server.SAVE_ONLY_NOTE, "!(?i)/*.sav", "!(?i)/*.srm", "!(?i)/*.dsv", "!(?i)/*.rtc", "!(?i)/advanced_drastic/saves/*.dsv",
                                       "(?i)/advanced_drastic/saves/**", "!(?i)/advanced_drastic/saves", "(?i)/advanced_drastic/**", "!(?i)/advanced_drastic", "*"]
      and "gba-mgba" not in ign and "ds-melonds" not in ign)
check("  saves kept in folders let those folders through whole; the 3DS one still keeps updates and DLC out; a platform without rules is left alone",
      server.save_only_ignores({"id": "3ds", "keep": ["(?i)/Nintendo 3DS"]}) == [server.SAVE_ONLY_NOTE] + server.UPD_HUB_IGNORE + ["!(?i)/Nintendo 3DS", "*"]
      and server.save_only_ignores({"id": "x"}) is None
      and server.keep_lines(["/a/b/*.x", "/a/c/*.y"]) == ["!/a/b/*.x", "!/a/c/*.y", "/a/b/**", "!/a/b", "/a/c/**", "!/a/c", "/a/**", "!/a"])
server.ST.ignores["gba-mgba@jo"] = ["*"]
check("  a list changed by hand is put back; one that's right is left alone",
      server.save_only_folders("jo") == ["gba-mgba@jo"] and server.save_only_folders("jo") == [] and ign["gba-mgba@jo"][0] == server.SAVE_ONLY_NOTE)
n = len(calls)
check("  running it again makes nothing twice", server.setup_person("jo")["made"] == [] and len(calls) == n)
check("  and the admin needs nothing made; an unknown person is refused", server.setup_person("casey")["made"] == [] and raises(server.setup_person, "nobody"))
sp = json.load(open(server.SPACES_FILE))
check("the bridges are told whose folders to look after besides the admin's",
      {x["id"] for x in sp["spaces"]} == {"riley", "jo"} and next(x for x in sp["spaces"] if x["id"] == "jo")["suffix"] == "@jo"
      and "casey" not in json.dumps(sp))
server.setup_people()
made_now = {b["id"]: b for _, p, b in calls[n:] if p.startswith("/rest/config/folders/")}
check("  every hour, everyone's folders are checked: anyone missing theirs gets them", {"gba-mgba@riley", "ds-melonds@riley"} <= set(made_now))
check("  and a console added to the config (SNES, PSP...) gets its save folder on the hub, then everyone their own",
      {"snes-retroarch", "psp-ppsspp", "md-retroarch", "snes-retroarch@riley", "snes-retroarch@jo", "psp-ppsspp@jo"} <= set(made_now)
      and made_now["snes-retroarch"]["label"] == "Super Nintendo" and made_now["snes-retroarch"]["path"].endswith("/CloudSaves/SNES (RetroArch)")
      and [x["deviceID"] for x in made_now["snes-retroarch"]["devices"]] == ["HUB"]
      and made_now["psp-ppsspp@jo"]["path"].endswith("CloudSaves-Users/jo/PSP (PPSSPP)"))
n = len(calls)
server.setup_people()
check("  and nothing is made twice", len(calls) == n)
check("their folders have the plain platform names (what their phone or PC shows), not \"GBA · Jo\"",
      next(f for f in server.ST.folders if f["id"] == "gba-mgba@jo")["label"] == "Game Boy Advance")
was = [dict(f) for f in server.ST.folders]
server.ST.folders = [dict(f, label="DS (melonDS)") if f["id"] == "ds-melonds" else f for f in server.ST.folders]
server.ensure_platform_folders()
ds_now = next(f for f in server.ST.folders if f["id"] == "ds-melonds")
check("the hub's folders are labelled with their console, not the emulator in their NAS folder's name; only the label changes",
      ds_now["label"] == "Nintendo DS" and {k: v for k, v in ds_now.items() if k != "label"} == {k: v for k, v in next(f for f in was if f["id"] == "ds-melonds").items() if k != "label"})
server.ST.folders = was
server.ST.folders = [dict(f, label="GBA · Riley") if f["id"] == "gba-mgba@riley" else f for f in server.ST.folders]
server.setup_person("riley")
check("  folders made with the older names are tidied to the plain ones", next(f for f in server.ST.folders if f["id"] == "gba-mgba@riley")["label"] == "Game Boy Advance")
note = os.path.join(ROOT, "README.txt")
server.write_readme("riley", note)
text = open(note, encoding="utf-8").read()
check("each person's NAS folder gets a note saying what everything in it is",
      text.startswith("Riley's saves for Retro Cloud") and "  GBA" in text and "_rom-inbox" in text and "_backups" in text)
server.ST.get = lambda *a, **k: 1 / 0
server.setup_people()
check("  a Syncthing that isn't answering just waits for the next try", True)
server.ST = FakeST()
check("the admin edits someone's details, resets and locks them", server.account_action("/api/users/edit", {"id": "jo", "name": "Joanne"}, cas, "t")["ok"]
      and A.get("jo")["name"] == "Joanne" and server.account_action("/api/users/reset", {"id": "jo", "password": "another1"}, cas, "t")["ok"]
      and server.account_action("/api/users/lock", {"id": "jo", "locked": True}, cas, "t")["ok"] and A.get("jo")["locked"]
      and server.account_action("/api/users/setup", {"id": "jo"}, cas, "t")["ok"])
check("  a player can't do any of that", all(isinstance(raises(server.account_action, p, {"id": "jo"}, rly, "t"), str)
                                         for p in ("/api/users/add", "/api/users/edit", "/api/users/reset", "/api/users/lock")))
pic64 = base64.b64encode(raw).decode()
check("anyone sets their own picture and colour", server.account_action("/api/account/picture", {"data": pic64}, rly, "t")["me"]["picture"]
      and server.account_action("/api/account/edit", {"colour": accounts.COLOURS[5]}, rly, "t")["me"]["colour"] == accounts.COLOURS[5])
check("  the admin can set anyone's picture; a player can't set someone else's",
      server.account_action("/api/account/picture", {"id": "riley", "data": pic64}, cas, "t")["ok"]
      and "own picture" in raises(server.account_action, "/api/account/picture", {"id": "casey", "data": pic64}, rly, "t"))
check("  and remove it; a file that isn't base64 is refused", server.account_action("/api/account/picture-clear", {}, rly, "t")["ok"]
      and raises(server.account_action, "/api/account/picture", {"data": "%%%"}, rly, "t"))
A.set_password("riley", "first12345", temporary=True)
dtok, _ = A.sign_in("rly@example.com", "first12345", "1.1.1.1")
accounts.leaked = lambda pw, fetch=None: False
check("at the first sign-in a player picks their own password without the temporary one",
      server.account_action("/api/auth/password", {"new": "my own long password"}, A.get("riley"), dtok)["ok"] and not A.get("riley")["mustChange"])
check("  after that, changing it needs the current one", raises(server.account_action, "/api/auth/password", {"new": "another long password"}, A.get("riley"), dtok)
      and server.account_action("/api/auth/password", {"current": "my own long password", "new": "another long password"}, A.get("riley"), dtok)["ok"])
check("signing out through the page ends the session", server.account_action("/api/auth/signout", {}, rly, dtok)["ok"] and A.session(dtok) is None)
check("  an unknown account action is a clear error", raises(server.account_action, "/api/users/nope", {}, cas, "t"))
server.STATE.snapshot = {"devices": [{"id": "FOLDDEV", "owner": "riley", "name": "Galaxy Fold", "online": True}, {"id": "HUB", "hub": True}]}
up = server.users_page()
check("the Users page lists everyone with their devices (never the hub), what they added to the pool, and the history",
      [u["id"] for u in up["users"]][0] == "casey" and next(u for u in up["users"] if u["id"] == "riley")["devices"][0]["name"] == "Galaxy Fold"
      and next(u for u in up["users"] if u["id"] == "riley")["poolAdded"] == 1 and up["history"] and "hash" not in json.dumps(up))
from datetime import datetime as _dt, timezone as _tz, timedelta as _td   # noqa: E402
_now = _dt.now(_tz.utc)
server.STATE.snapshot = {"devices": [{"id": "FOLDDEV", "owner": "riley", "name": "Galaxy Fold", "type": "phone", "online": True},
                                     {"id": "HUBX", "hub": True, "name": "Hub"}, {"id": "PC", "owner": "casey", "name": "Gaming PC", "online": False}],
                         "games": [{"key": "gba:emerald@riley", "owner": "riley", "name": "Emerald", "platform": "gba",
                                    "latest": {"modified": (_now - _td(minutes=10)).isoformat(), "by": "FOLDDEV"}, "files": [{"rel": "secret.sav"}]},
                                   {"key": "nds:hg@riley", "owner": "riley", "name": "HeartGold", "platform": "nds",
                                    "latest": {"modified": (_now - _td(days=2)).isoformat(), "by": "HUBX"}},
                                   {"key": "gba:mine", "owner": "casey", "name": "Casey's game", "platform": "gba",
                                    "latest": {"modified": (_now - _td(days=1)).isoformat(), "by": "PC"}}]}
fr = server.friends_page(cas)["friends"]
dfr = next(f for f in fr if f["id"] == "riley")
check("the Friends tab shows everyone else, what they played last and where, and who's playing now",
      [x["name"] for x in dfr["recent"]] == ["Emerald", "HeartGold"] and dfr["recent"][0]["device"] == "Galaxy Fold"
      and dfr["recent"][1]["device"] is None and dfr["playingNow"] == "Emerald" and dfr["online"] == ["Galaxy Fold"]
      and not any(f["id"] == "casey" for f in fr))
server.STATE.snapshot["games"] += [{"key": f"gb:g{i}@riley", "owner": "riley", "name": f"Old game {i}", "platform": "gb",
                                     "latest": {"modified": (_now - _td(days=10 + i)).isoformat(), "by": "FOLDDEV"}} for i in range(6)]
check("  just their latest 6 games", [x["name"] for x in next(f for f in server.friends_page(cas)["friends"] if f["id"] == "riley")["recent"]]
      == ["Emerald", "HeartGold", "Old game 0", "Old game 1", "Old game 2", "Old game 3"])
check("  only names and times: never their save files", "secret.sav" not in json.dumps(fr) and "files" not in json.dumps(dfr))
check("  and they see the admin the same way", [x["name"] for x in next(f for f in server.friends_page(rly)["friends"] if f["id"] == "casey")["recent"]] == ["Casey's game"]
      and next(f for f in server.friends_page(rly)["friends"] if f["id"] == "casey")["playingNow"] is None)
em = next(g for g in server.STATE.snapshot["games"] if g["key"] == "gba:emerald@riley")
em.update(activeName="Main run", activeMarks={"completed": True},
          slots=[{"n": 1, "name": "Living Dex", "marks": {"completed": True, "full": True}}, {"n": 2, "name": "Nuzlocke", "marks": {}}])
next(g for g in server.STATE.snapshot["games"] if g["key"] == "nds:hg@riley")["activeMarks"] = {"completed": True}
fin = next(f for f in server.friends_page(cas)["friends"] if f["id"] == "riley")["finished"]
check("friends can see which games someone has finished, 100% first, and on which of their saves",
      [(x["name"], x["mark"]) for x in fin] == [("Emerald", "full"), ("HeartGold", "completed")]
      and fin[0]["saves"] == [{"name": "Main run", "mark": "completed"}, {"name": "Living Dex", "mark": "full"}]
      and fin[1]["saves"] == [{"name": "Current save", "mark": "completed"}]
      and "Nuzlocke" not in json.dumps(fin) and "secret.sav" not in json.dumps(fin))
check("  and nobody sees their own in Friends", not any(f["id"] == "riley" for f in server.friends_page(rly)["friends"]))
check("the corner of the page knows the palette and the public address", server.me(cas)["colours"] == accounts.COLOURS and "hash" not in server.me(cas))
server.CFG.local["public"] = {"url": "https://retrocloud.tail1234.ts.net"}
check("once the public address is set, the home address only points there", server.lan_moved() and server.public_host() == "retrocloud.tail1234.ts.net")
server.CFG.local["public"]["lanSignIn"] = True
check("  unless signing in at home is switched back on", not server.lan_moved())
del server.CFG.local["public"]

print("Over the web: the home address and the Funnel door")
import http.client   # noqa: E402
import threading   # noqa: E402
server.CFG.base["bridges"] = []   # no Task Scheduler from a test
server.CFG.base["public"] = {}   # the home address as before the public one is set up (set further down)
server.STATE.snapshot = {"generated": "now", "devices": snap["devices"], "platforms": snap["platforms"], "games": snap["games"],
                         "conflicts": [], "backups": [], "guard": []}
server.library_snapshot = lambda force=False: dict(lib, systems=[])
lan = server.ExclusiveServer(("127.0.0.1", 0), server.Handler)
pub = server.ExclusiveServer(("127.0.0.1", 0), server.Handler)
pub.public = True
for srv in (lan, pub):
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def web(method, path, body=None, cookie=None, door=lan, headers=None, raw=None):
    c = http.client.HTTPConnection("127.0.0.1", door.server_address[1], timeout=30)
    h = {"Host": "retrocloud.tail1234.ts.net" if door is pub else "192.168.50.10:8790"}
    if method == "POST":
        h.update({"Content-Type": "application/json", "X-RetroCloud": "1"})
    if cookie:
        h["Cookie"] = cookie
    h.update(headers or {})
    c.request(method, path, body=raw if raw is not None else (json.dumps(body).encode() if body is not None else None), headers=h)
    r = c.getresponse()
    b = r.read()
    try:
        b = json.loads(b)
    except ValueError:
        pass
    return r.status, b, r


st, _, r = web("GET", "/")
check("signed out, the page sends you to sign in", st == 303 and r.getheader("Location") == "/login")
st, page, r = web("GET", "/login")
check("  the sign-in page is the only page open to everyone", st == 200 and b"Sign in" in page and r.getheader("X-Frame-Options") == "DENY")
st, j, _ = web("GET", "/api/state")
check("  and nothing else answers without a session", st == 401 and web("GET", "/api/auth/me")[1] == {"me": None})
st, j, _ = web("POST", "/api/auth/signin", {"email": "rly@example.com", "password": "wrong"})
check("a wrong password gets a plain answer", st == 400 and "don't match" in j["error"])
check("  a sign-in that's too big is refused before it's read", web("POST", "/api/auth/signin", raw=b"x" * 5000)[0] == 400)
check("  and one that isn't a JSON object gets a clear answer (not a dropped connection)", web("POST", "/api/auth/signin", raw=b"[1, 2]")[0] == 400)
check("players can't mark shared library files as decrypted, or change how a title is listed on everyone's 3DS",
      refused(rly, "/api/library/repair", {"item": "x"}) and refused(rly, "/api/library/role", {"tid": "0004000000123400", "device": "INBOX-riley"}))
A.fails.clear()
A.set_password("riley", "temp-pass", temporary=True)
st, j, r = web("POST", "/api/auth/signin", {"email": "rly@example.com", "password": "temp-pass"})
ck = r.getheader("Set-Cookie")
dc = ck.split(";")[0]
check("signing in sets a cookie scripts can't read and other sites can't send", st == 200 and "HttpOnly" in ck and "SameSite=Strict" in ck and "Secure" not in ck)
check("  until they choose their own password, nothing but that works", web("GET", "/api/state", cookie=dc)[0] == 403
      and web("GET", "/", cookie=dc)[0] == 303 and web("POST", "/api/games/rename", {"key": "x"}, cookie=dc)[0] == 403)
A.set_picture("riley", raw)
check("  (their picture shows on that page)", web("GET", "/avatar/" + A.get("riley")["picture"], cookie=dc)[0] == 200)
st, j, _ = web("POST", "/api/auth/password", {"new": "riley's own long password"}, cookie=dc)
check("  choosing it lets them in", st == 200 and web("GET", "/", cookie=dc)[0] == 200)
st, j, _ = web("GET", "/api/state", cookie=dc)
check("a player's page has only their own things, and says who they are",
      st == 200 and [g["key"] for g in j["games"]] == ["gba:emerald@riley"] and j["me"]["id"] == "riley" and j["bridges"] == [])
check("  the Users page, someone else's game history or save, and admin jobs are refused",
      web("GET", "/api/users", cookie=dc)[0] == 403 and web("GET", "/api/save/history?game=gba:emerald", cookie=dc)[0] == 403
      and web("GET", "/api/save/download?folder=gba-mgba&rel=x.sav", cookie=dc)[0] == 403
      and web("GET", "/api/steam/emulators", cookie=dc)[0] == 403
      and web("POST", "/api/library/nas-delete", {"item": "x"}, cookie=dc)[0] == 403
      and web("POST", "/api/users/add", {"name": "x"}, cookie=dc)[0] == 403)
check("  their own history is fine; the ROM tab and transfers show only their devices",
      web("GET", "/api/save/history?game=gba:emerald@riley", cookie=dc)[0] == 200
      and [d["id"] for d in web("GET", "/api/library", cookie=dc)[1]["devices"]] == ["INBOX-riley"]
      and web("GET", "/api/transfers", cookie=dc)[1] == {"transfers": []})
check("  a kept-back save of someone else's can't be downloaded either", web("GET", "/api/save/download?guard=inc1", cookie=dc)[0] == 403)
check("  nor can they replace a library game with an upload (only the admin replaces or deletes them)",
      web("POST", "/api/library/replace?item=x&name=y.gba", cookie=dc, raw=b"rom", headers={"Content-Type": "application/octet-stream"})[0] == 403
      and web("POST", "/api/library/replace-push", {"item": "x", "devices": []}, cookie=dc)[0] == 403)
os.makedirs(os.path.join(ROOT, "toolbox", "Scripts"), exist_ok=True)
open(os.path.join(ROOT, "toolbox", "Scripts", "Hello.bat"), "w").write(":: Says hello\necho hello\n")
server.CFG.base["toolbox"] = {"root": os.path.join(ROOT, "toolbox"), "items": []}
st, j, _ = web("GET", "/api/toolbox", cookie=dc)
st2, b, r = web("GET", "/api/toolbox/get?script=Hello.bat", cookie=dc)
check("the Steam setup downloads for anyone (it's the same file for every PC); someone else's PC's settings aren't a player's",
      web("GET", "/api/steam/setup", cookie=dc)[0] == 200 and web("GET", "/api/steam/setup?id=SOMEONES-PC", cookie=dc)[0] == 403)
check("PC reports are the admin's to read", web("GET", "/api/reports", cookie=dc)[0] == 403 and web("GET", "/api/reports/text?device=x", cookie=dc)[0] == 403)
check("the toolbox opens for a player, and its files download", st == 200 and [i["id"] for i in j["items"] if i["kind"] == "script"] == ["Hello.bat"]
      and st2 == 200 and b == b":: Says hello\necho hello\n".replace(b"\n", os.linesep.encode()) and "Hello.bat" in r.getheader("Content-Disposition"))
check("  something not in it is a clear 404", web("GET", "/api/toolbox/get?item=nope", cookie=dc)[0] == 404
      and web("GET", "/api/toolbox", door=pub)[0] == 401)
check("  a write without the page's header is refused", web("POST", "/api/refresh", headers={"X-RetroCloud": ""}, cookie=dc)[0] == 403)
server.CFG.base["androidApp"] = {"package": "io.example.retrocloud", "fingerprints": ["AA:BB"]}
st, man, r = web("GET", "/manifest.webmanifest", door=pub)
st2, links, _ = web("GET", "/.well-known/assetlinks.json", door=pub)
st3, icon, r3 = web("GET", "/app-icon-192.png", door=pub)
check("installing the dashboard as an app: its manifest, icons and the app it trusts open before signing in",
      st == 200 and r.getheader("Content-Type") == "application/manifest+json" and man["start_url"] == "/" and man["display"] == "standalone"
      and st2 == 200 and links[0]["target"]["package_name"] == "io.example.retrocloud"
      and st3 == 200 and r3.getheader("Content-Type") == "image/png" and icon[:4] == b"\x89PNG")
check("  but the app itself (the APK) and sending it need signing in",
      web("GET", "/api/toolbox/get?app=android", door=pub)[0] == 401 and web("POST", "/api/toolbox/app-send", {"device": "x"}, door=pub)[0] == 401
      and web("GET", "/app-icon-9.png", door=pub)[0] in (303, 401))
mc = web("POST", "/api/auth/signin", {"email": "casey@example.com", "password": GOOD})[2].getheader("Set-Cookie").split(";")[0]
st, j, _ = web("GET", "/api/users", cookie=mc)
check("the admin gets the Users page", st == 200 and len(j["users"]) == 3)
check("  and an unknown button is a 404", web("POST", "/api/nothing", {}, cookie=mc)[0] == 404)
import gzip as _gz   # noqa: E402
st0, plain, r0 = web("GET", "/api/state", cookie=mc)
c = http.client.HTTPConnection("127.0.0.1", lan.server_address[1], timeout=30)
c.request("GET", "/people.js", headers={"Host": "192.168.50.10:8790", "Cookie": mc, "Accept-Encoding": "gzip, deflate, br"})
r1 = c.getresponse()
zipped = r1.read()
real_js = open(os.path.join(REPO, "dashboard", "static", "people.js"), "rb").read()
check("pages and data are sent compressed to a browser that accepts it, and unpack to exactly the same",
      r1.getheader("Content-Encoding") == "gzip" and len(zipped) < len(real_js) / 2 and _gz.decompress(zipped) == real_js)
check("  without that, they come plain (and anything under 1 KB always does)", web("GET", "/people.js", cookie=mc)[2].getheader("Content-Encoding") is None
      and r0.getheader("Content-Encoding") is None)
etag = r0.getheader("ETag")
st2, _, r2 = web("GET", "/api/state", cookie=mc, headers={"If-None-Match": etag})
check("  asked again with nothing changed, the answer is just \"not changed\" (no data sent)", etag and st2 == 304 and r2.getheader("Content-Length") is None)
st3, again, _ = web("GET", "/api/state", cookie=mc, headers={"If-None-Match": '"something older"'})
check("  if it has changed, the new data comes back in full", st3 == 200 and again == plain)
lt = web("GET", "/api/library", cookie=mc)[2].getheader("ETag")
check("  the library too: asked again unchanged, just \"not changed\"", lt and web("GET", "/api/library", cookie=mc, headers={"If-None-Match": lt})[0] == 304)
_t = lambda at, seen, on=True: server.library_tag({"items": [1], "presenceAt": at, "devices": [{"id": "PC", "online": on, "lastSeen": seen}]})
check("  its tag leaves out the presence times that move on every look, but not whether a device is on or what's in it",
      _t(1, "a") == _t(2, "b") and _t(1, "a") != _t(1, "a", on=False) and _t(1, "a") != dict(_t(1, "a"), items=[2]))
pe = web("GET", "/people.js", cookie=mc)[2].getheader("ETag")
check("  the page's own files work the same way", web("GET", "/people.js", cookie=mc, headers={"If-None-Match": pe})[0] == 304)
dtok2 = web("POST", "/api/auth/signin", {"email": "rly@example.com", "password": "riley's own long password"})[2].getheader("Set-Cookie")
check("without Remember me the cookie ends when the browser closes", "Max-Age" not in (dtok2 or "x") and "HttpOnly" in (dtok2 or ""))
rem = web("POST", "/api/auth/signin", {"email": "rly@example.com", "password": "riley's own long password", "remember": True})[2].getheader("Set-Cookie") or ""
check("  with it, the cookie is kept for 30 days", f"Max-Age={30 * 86400}" in rem and "HttpOnly" in rem and "SameSite=Strict" in rem)
dstate = web("GET", "/api/state", cookie=(dtok2 or "").split(";")[0])
check("  each person's data has its own tag: one person's \"not changed\" never shows them someone else's",
      dstate[0] == 200 and dstate[2].getheader("ETag") != etag
      and web("GET", "/api/state", cookie=(dtok2 or "").split(";")[0], headers={"If-None-Match": etag})[0] == 200)
check("the setup guide and its pictures open for anyone signed in, and only then",
      web("GET", "/guide.html", cookie=mc)[0] == 200 and web("GET", "/guide/pc.webp", cookie=mc)[0] == 200 and web("GET", "/guide.html")[0] == 303)
check("the bridges report from this PC with no session", web("POST", "/api/heartbeat", {"id": "gba"})[0] == 200
      and web("POST", "/api/event", {"folder": "x"})[0] == 200 and "gba" in server.STATE.heartbeats)
print("This device (the Android app's own screen), with the key the dashboard hands it")
import urllib.parse   # noqa: E402
LIBR = os.path.join(ROOT, "nas-library")
os.makedirs(os.path.join(LIBR, "GBA"), exist_ok=True)
os.makedirs(os.path.join(LIBR, "PS1", "Crash"), exist_ok=True)
open(os.path.join(LIBR, "GBA", "Emerald.gba"), "wb").write(b"E" * 3000)
open(os.path.join(LIBR, "PS1", "Crash", "Crash (Track 1).bin"), "wb").write(b"1" * 500)
open(os.path.join(LIBR, "PS1", "Crash", "Crash (Track 2).bin"), "wb").write(b"2" * 200)
open(os.path.join(LIBR, "PS1", "Crash", "Crash.cue"), "w").write('FILE "Crash (Track 1).bin" BINARY\n  TRACK 01 MODE2/2352\n'
                                                                    'FILE "Crash (Track 2).bin" BINARY\n  TRACK 02 AUDIO\n')
open(os.path.join(LIBR, "secret.txt"), "w").write("not a game")
from PIL import Image   # noqa: E402
cover = os.path.join(ROOT, "cover.png")
Image.new("RGBA", (600, 900), (200, 30, 30, 255)).save(cover)
server.BOXART_DIR = os.path.join(ROOT, "boxart")
was_lib, was_items, was_art = server.CFG.base.get("library"), server.library_items, server.boxart_for
server.CFG.base["library"] = {"root": LIBR, "systems": [
    {"id": "gba", "name": "Game Boy Advance", "folder": "GBA", "ext": [".gba"]},
    {"id": "ps1", "name": "PlayStation", "folder": "PS1", "ext": [".cue", ".chd"]},
    {"id": "wiiu", "name": "Wii U", "folder": "WIIU", "ext": [], "folders": True}], "devices": {}}
cue_size = os.path.getsize(os.path.join(LIBR, "PS1", "Crash", "Crash.cue"))
server.CFG.base["library"]["systems"].append({"id": "3ds", "name": "Nintendo 3DS", "folder": "3DS", "ext": [".3ds", ".cia"]})
server.CFG.base["library"]["transfers"] = os.path.join(ROOT, "transfers")
server.library_items = lambda force=False: [
    {"id": "gba/Emerald.gba", "system": "gba", "file": "Emerald.gba", "rel": "Emerald.gba", "name": "Emerald", "key": "gba:emerald", "size": 3000,
     "gid": "gba:emerald"},
    {"id": "gba/Emerald (Europe).gba", "system": "gba", "file": "Emerald (Europe).gba", "rel": "Emerald (Europe).gba", "name": "Emerald",
     "key": "gba:emerald", "size": 3000, "gid": "gba:emerald", "unverified": True},
    {"id": "gba/Emerald (Update).gba", "system": "gba", "file": "Emerald (Update).gba", "rel": "Emerald (Update).gba", "name": "Emerald",
     "key": "gba:emerald", "size": 10, "part": "update", "gid": "gba:emerald"},
    {"id": "ps1/Crash/Crash.cue", "system": "ps1", "file": "Crash.cue", "rel": "Crash/Crash.cue", "name": "Crash", "key": "ps1:crash", "size": cue_size,
     "gid": "ps1:crash"},
    {"id": "3ds/Mario.cia", "system": "3ds", "file": "Mario.cia", "rel": "Mario.cia", "name": "Mario", "key": "3ds:mario", "size": 50, "gid": "3ds:mario"},
    {"id": "3ds/Mario.3ds", "system": "3ds", "file": "Mario.3ds", "rel": "Mario.3ds", "name": "Mario", "key": "3ds:mario", "size": 60, "gid": "3ds:mario"},
    {"id": "3ds/Zelda.cia", "system": "3ds", "file": "Zelda.cia", "rel": "Zelda.cia", "name": "Zelda", "key": "3ds:zelda", "size": 70, "gid": "3ds:zelda"},
    {"id": "wiiu/Zelda", "system": "wiiu", "file": "Zelda", "rel": "Zelda", "name": "Zelda", "key": "wiiu:zelda", "size": 0, "folder": True, "gid": "wiiu:zelda"}]
server.boxart_for = lambda it: cover if it["system"] == "gba" else None
dc = web("POST", "/api/auth/signin", {"email": "rly@example.com", "password": "riley's own long password"})[2].getheader("Set-Cookie").split(";")[0]
check("its answers need the app's key: not nothing, and not a browser's cookie",
      web("GET", "/api/device/library")[0] == 401 and web("GET", "/api/device/library", cookie=dc)[0] == 401
      and web("GET", "/api/device/library", door=pub)[0] == 401)
st, j, _ = web("POST", "/api/device/key", {}, cookie=dc)
key = j.get("key", "")
check("the signed-in dashboard hands the app a key (no second password)", st == 200 and key.startswith("rca_")
      and web("POST", "/api/device/key", {})[0] == 401)
bearer = {"Authorization": "Bearer " + key}
check("  the key opens nothing else: not the dashboard, not as a cookie",
      web("GET", "/api/state", headers=bearer)[0] == 401 and web("GET", "/api/state", cookie=f"{server.SESSION_COOKIE}={key}")[0] == 401
      and web("GET", "/", cookie=f"{server.SESSION_COOKIE}={key}")[0] == 303)
st, j, _ = web("GET", "/api/device/library", headers=bearer)
crash = next((g for g in j.get("games", []) if g["system"] == "ps1"), {})
check("with it: the consoles (and the folder names to look for), and the hub games to download",
      st == 200 and [s["id"] for s in j["systems"]] == ["gba", "ps1", "3ds"] and "psx" in j["systems"][1]["folders"]
      and [g["id"] for g in j["games"]] == ["3ds/Mario.3ds", "3ds/Zelda.cia", "gba/Emerald.gba", "ps1/Crash/Crash.cue"])
games = {g["id"]: g for g in j.get("games", [])}
check("  each game once, however many copies or file types the hub has, as the file the device plays",
      games["gba/Emerald.gba"]["files"] == ["Emerald (Europe).gba", "Emerald.gba"] and games["3ds/Mario.3ds"]["files"] == ["Mario.3ds", "Mario.cia"]
      and "convert" not in games["3ds/Mario.3ds"])
check("  and a game with no copy it plays says the hub will make one", games["3ds/Zelda.cia"].get("convert") == ".3ds")
st, j, _ = web("GET", "/api/device/prepare?item=gba/Emerald.gba", headers=bearer)
check("before downloading, the app is told the file to get (here, the one it plays)",
      st == 200 and j["ready"]["id"] == "gba/Emerald.gba" and j["ready"]["files"] == ["Emerald (Europe).gba", "Emerald.gba"])
st, j, _ = web("GET", "/api/device/prepare?item=3ds/Zelda.cia", headers=bearer)
conv = [x for x in server.list_transfers() if x.get("kind") == "convert"]
check("  without one, the hub starts making it (kept on the hub, like the dashboard's), as the person's own job",
      st == 200 and j == {"converting": ".3ds", "state": "queued"} and len(conv) == 1 and conv[0]["device"] == "APP-riley"
      and conv[0]["then"] == {"kind": "app"} and conv[0]["rel"] == "Zelda.3ds" and server.device_owner("APP-riley") == "riley")
check("  asked again while it's being made, it says so (and doesn't start another)",
      web("GET", "/api/device/prepare?item=3ds/Zelda.cia", headers=bearer)[1] == {"converting": ".3ds", "state": "queued"}
      and len([x for x in server.list_transfers() if x.get("kind") == "convert"]) == 1)
check("  a .cue game comes with its tracks, tracks first (a game list never sees a sheet without them)",
      [p["name"] for p in crash.get("parts", [])] == ["Crash (Track 1).bin", "Crash (Track 2).bin", "Crash.cue"] and crash["size"] == 700 + cue_size)
st, b, r = web("GET", "/api/device/file?item=gba/Emerald.gba&name=Emerald.gba", headers=bearer)
st2, b2, r2 = web("GET", "/api/device/file?item=gba/Emerald.gba&name=Emerald.gba", headers=dict(bearer, Range="bytes=2500-"))
check("  a game downloads, and a cut-off download carries on from where it stopped",
      st == 200 and b == b"E" * 3000 and r.getheader("Accept-Ranges") == "bytes"
      and st2 == 206 and b2 == b"E" * 500 and r2.getheader("Content-Range") == "bytes 2500-2999/3000")
etag = r.getheader("ETag")
st3, b3, _ = web("GET", "/api/device/file?item=gba/Emerald.gba&name=Emerald.gba", headers=dict(bearer, Range="bytes=2500-", **{"If-Range": etag}))
st4, b4, _ = web("GET", "/api/device/file?item=gba/Emerald.gba&name=Emerald.gba", headers=dict(bearer, Range="bytes=2500-", **{"If-Range": '"0-0"'}))
check("  it carries on only while the hub file is the one it started with (If-Range), else it all comes again",
      bool(etag) and st3 == 206 and len(b3) == 500 and st4 == 200 and len(b4) == 3000)
st5, b5, r5 = web("GET", "/api/device/file?item=gba/Emerald.gba&name=Emerald.gba", headers=dict(bearer, Range="bytes=0-99"))
check("  a piece of it can be asked for, to check a finished download against the hub's",
      st5 == 206 and b5 == b"E" * 100 and r5.getheader("Content-Range") == "bytes 0-99/3000")
check("  a .cue game's tracks download as part of it",
      web("GET", "/api/device/file?item=ps1/Crash/Crash.cue&name=" + urllib.parse.quote("Crash (Track 2).bin"), headers=bearer)[2].getheader("Content-Length") == "200")
check("  but only a game's own files: nothing else on the hub, however it's asked for",
      web("GET", "/api/device/file?item=gba/Emerald.gba&name=../secret.txt", headers=bearer)[0] == 400
      and web("GET", "/api/device/file?item=ps1/Crash/Crash.cue&name=" + urllib.parse.quote("../../secret.txt"), headers=bearer)[0] == 400
      and web("GET", "/api/device/file?item=wiiu/Zelda&name=Zelda", headers=bearer)[0] == 400
      and web("GET", "/api/device/file?item=nope&name=x", headers=bearer)[0] == 400)
TBX = os.path.join(ROOT, "toolbox-app")
os.makedirs(os.path.join(TBX, "bio"), exist_ok=True)
open(os.path.join(TBX, "bio", "SCPH-70004.bin"), "wb").write(b"\x00PS2" * 100)
open(os.path.join(TBX, "bio", "SCPH-70004.MEC"), "wb").write(b"\x00MEC" * 4)
open(os.path.join(TBX, "notes.txt"), "w").write("not part of it")
open(os.path.join(TBX, "Switch firmware 21.0.0.zip"), "wb").write(b"PK\x03\x04" + b"\x00" * 996)
was_tb = server.CFG.base.get("toolbox")
server.CFG.base["toolbox"] = {"root": TBX, "items": [
    {"id": "ps2-bios", "name": "PlayStation 2 BIOS", "src": os.path.join(TBX, "bio")},
    {"id": "switch-firmware", "name": "Switch firmware 21.0.0", "src": os.path.join(TBX, "Switch firmware 21.0.0.zip")}]}
st, j, _ = web("GET", "/api/device/toolbox-list?item=ps2-bios", headers=bearer)
st2, b, r = web("GET", "/api/device/toolbox?item=ps2-bios&file=SCPH-70004.bin", headers=bearer)
check("Set up my emulators gets a toolbox item's files with the app's key (the PS2 BIOS for ARMSX2): their names and sizes, then each file",
      st == 200 and j == {"files": [{"name": "SCPH-70004.MEC", "size": 16}, {"name": "SCPH-70004.bin", "size": 400}]}
      and st2 == 200 and b == b"\x00PS2" * 100 and "SCPH-70004.bin" in r.getheader("Content-Disposition"))
st, b, r = web("GET", "/api/device/toolbox?item=switch-firmware", headers=dict(bearer, Range="bytes=600-"))
check("  a one-file item (the Switch firmware zip) needs no name, and a cut-off download carries on from where it stopped",
      st == 206 and len(b) == 400 and r.getheader("Content-Range") == "bytes 600-999/1000"
      and web("GET", "/api/device/toolbox?item=switch-firmware", headers=bearer)[2].getheader("Content-Length") == "1000")
st, j, _ = web("GET", "/api/device/toolbox?item=ps2-bios&file=" + urllib.parse.quote("../notes.txt"), headers=bearer)
check("  but only the item's own files: nothing else on the hub, and not a folder item without a name",
      st == 400 and "isn't part of the PlayStation 2 BIOS" in j["error"]
      and web("GET", "/api/device/toolbox?item=ps2-bios&file=notes.txt", headers=bearer)[0] == 400
      and web("GET", "/api/device/toolbox?item=ps2-bios", headers=bearer)[0] == 400
      and "isn't in the toolbox" in web("GET", "/api/device/toolbox?item=nope&file=x", headers=bearer)[1]["error"]
      and web("GET", "/api/device/toolbox-list?item=nope", headers=bearer)[0] == 400)
check("  and never without the app's key (not a browser's cookie either)",
      web("GET", "/api/device/toolbox?item=ps2-bios&file=SCPH-70004.bin")[0] == 401
      and web("GET", "/api/device/toolbox?item=ps2-bios&file=SCPH-70004.bin", cookie=dc)[0] == 401
      and web("GET", "/api/device/toolbox-list?item=ps2-bios", door=pub)[0] == 401)
server.CFG.base["toolbox"] = was_tb
st, b, r = web("GET", "/api/device/art?item=gba/Emerald.gba", headers=bearer)
st2, small, _ = web("GET", "/api/device/art?item=gba/Emerald.gba&size=thumb", headers=bearer)
check("  each game's case art comes too (a clear 404 when there isn't any)",
      st == 200 and b == open(cover, "rb").read() and web("GET", "/api/device/art?item=ps1/Crash/Crash.cue", headers=bearer)[0] == 404)
import io as _io   # noqa: E402
thumb = Image.open(_io.BytesIO(small)) if st2 == 200 else None
check("  and a small copy for the app's grid (made once, kept), so covers show at once",
      thumb is not None and thumb.format == "JPEG" and thumb.size == (267, 400)
      and len(os.listdir(os.path.join(server.BOXART_DIR, "thumbs"))) == 1)
broken = os.path.join(ROOT, "broken.png")
open(broken, "w").write("<html>not a picture</html>")
was_bf = server.boxart_for
server.boxart_for = lambda it: broken if it["system"] == "gba" else None
check("  a cached cover that isn't really a picture is 'no art' (small or full size), never an error",
      web("GET", "/api/device/art?item=gba/Emerald.gba&size=thumb", headers=bearer)[0] == 404
      and web("GET", "/api/device/art?item=gba/Emerald.gba", headers=bearer)[0] == 404)
server.boxart_for = was_bf
keys = [web("POST", "/api/device/key", {}, cookie=dc)[1]["key"] for _ in range(accounts.APP_KEEP)]
check("only someone's newest few keys work (every visit to This device makes one)",
      web("GET", "/api/device/library", headers=bearer)[0] == 401
      and web("GET", "/api/device/library", headers={"Authorization": "Bearer " + keys[-1]})[0] == 200)
A.end_sessions("riley", keep=dc.split("=", 1)[1])
check("  and signing out everywhere ends them too", web("GET", "/api/device/library", headers={"Authorization": "Bearer " + keys[-1]})[0] == 401)
server.CFG.base["library"], server.library_items, server.boxart_for = was_lib, was_items, was_art
if was_lib is None:
    del server.CFG.base["library"]

st, _, r = web("POST", "/api/auth/signout", {}, cookie=dc)
check("signing out clears the cookie and the session", st == 200 and "Max-Age=0" in r.getheader("Set-Cookie") and web("GET", "/api/state", cookie=dc)[0] == 401)

check("the Funnel door only answers for the public address", web("GET", "/login", door=pub)[0] == 200
      and web("GET", "/login", door=pub, headers={"Host": "evil.example.com"})[0] == 403)
check("  and never takes a bridge's report (those only come from this PC's home address)",
      web("POST", "/api/heartbeat", {"id": "x"}, door=pub)[0] == 403)
st, j, r = web("POST", "/api/auth/signin", {"email": "casey@example.com", "password": GOOD}, door=pub, headers={"X-Forwarded-For": "203.0.113.7"})
check("  its cookie only travels over HTTPS, and browsers are told to stay on HTTPS", st == 200 and "Secure" in r.getheader("Set-Cookie")
      and "max-age" in (r.getheader("Strict-Transport-Security") or ""))
raises(A.sign_in, "casey@example.com", "wrong", "x")
web("POST", "/api/auth/signin", {"email": "casey@example.com", "password": "wrong"}, door=pub, headers={"X-Forwarded-For": "203.0.113.7"})
check("  wrong tries are counted by the visitor's real address (from Funnel), not this PC's", A.history(1)[0]["ip"] == "203.0.113.7")
web("POST", "/api/auth/signin", {"email": "casey@example.com", "password": "wrong"}, door=pub, headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.7"})
check("  a visitor can't dodge that by sending a made-up address of their own (Tailscale's, added last, is the one used)",
      A.history(1)[0]["ip"] == "203.0.113.7")
server.CFG.local["public"] = {"url": "https://retrocloud.tail1234.ts.net"}
st, page, _ = web("GET", "/")
check("once the public address is on, the home address shows where to go instead", st == 200 and b"https://retrocloud.tail1234.ts.net" in page and b"new address" in page)
check("  and won't take a password over plain HTTP", web("POST", "/api/auth/signin", {"email": "casey@example.com", "password": GOOD})[0] == 403
      and web("GET", "/api/state", cookie=mc)[1]["error"] == "moved")
check("  the bridges still report there", web("POST", "/api/heartbeat", {"id": "gba"})[0] == 200)
check("  the Funnel door answers for that exact name only", web("GET", "/login", door=pub)[0] == 200
      and web("GET", "/login", door=pub, headers={"Host": "other.tail1234.ts.net"})[0] == 403)
del server.CFG.local["public"]
for srv in (lan, pub):
    srv.shutdown()

print("Adding someone's own phone or PC (Syncthing only)")
from datetime import datetime, timezone   # noqa: E402
NEW = "ABCDEFG-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
OLD = "QQQQQQQ-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"


class FakeST2(FakeST):
    devices = [{"deviceID": "HUB"}, {"deviceID": "PCX0000-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"}]
    folders = FakeST.folders + [{"id": "gba-mgba@riley", "label": "GBA", "path": "//NAS/Share/CloudSaves-Users/riley/GBA", "devices": [{"deviceID": "HUB"}]}]

    def get(self, path, **k):
        now = datetime.now(timezone.utc).isoformat()
        if path == "/rest/config/devices":
            return [dict(d) for d in self.devices]
        if path == "/rest/cluster/pending/devices":
            return {NEW: {"time": now, "name": "Galaxy Fold", "address": "1.2.3.4:22000"}, OLD: {"time": "2020-01-01T00:00:00Z", "name": "old"},
                    self.devices[1]["deviceID"]: {"time": now, "name": "already known"}, "not-an-id": {"time": now}}
        return super().get(path, **k)

    def call(self, method, path, body=None, timeout=10):
        if path.startswith("/rest/config/folders/"):
            calls.append((method, path, body))
            fid = path.rsplit("/", 1)[1]
            self.folders = [f for f in self.folders if f["id"] != fid] + ([body] if method == "PUT" else [])
        elif path.startswith("/rest/config/devices/"):
            calls.append((method, path, body))
            did = path.rsplit("/", 1)[1]
            self.devices = [d for d in self.devices if d["deviceID"] != did] + ([body] if method == "PUT" else [])
        else:
            super().call(method, path, body, timeout)


server.ST = FakeST2()
check("devices that just asked to connect are offered by name and code (old ones, known ones and nonsense aren't)",
      [p["id"] for p in server.pending_devices()] == [NEW] and server.pending_devices()[0]["name"] == "Galaxy Fold")
calls.clear()
claim = lambda did: {"pending": server.pending_ref(did), "code": did[:7].lower()}   # a player names theirs by the code its app shows
with server.in_space("riley"):
    r = server.connect_device(dict(claim(NEW), name="Galaxy <Fold>", type="phone", folders=["gba-mgba@riley", "gba-mgba"]))
dev = next(b for m_, p, b in calls if p == f"/rest/config/devices/{NEW}")
check("connecting it approves it on the hub, at full speed unless a cap is set, owned by them",
      r["ok"] and dev["maxSendKbps"] == int(server.CFG.get("uploadCapKbps", 0)) and not dev["autoAcceptFolders"] and server.device_owner(NEW) == "riley"
      and server.CFG.local["devices"][NEW]["label"] == "Galaxy Fold")
gba = next(f for f in server.ST.folders if f["id"] == "gba-mgba@riley")
check("  it gets their own save folders only, never someone else's", any(x["deviceID"] == NEW for x in gba["devices"])
      and not any(x["deviceID"] == NEW for x in next(f for f in server.ST.folders if f["id"] == "gba-mgba")["devices"]))
inbox = next(f for f in server.ST.folders if f["id"] == "roms-abcdefg@riley")
lib_dev = server.CFG.local["libDevices"]["INBOX-ABCDEFG"]
check("  and a ROM inbox of its own: a folder in their NAS tree that Syncthing carries to it",
      {x["deviceID"] for x in inbox["devices"]} == {"HUB", NEW} and inbox["path"].endswith(r"\_rom-inbox\Galaxy Fold-ABCDEFG")
      and r"CloudSaves-Users\riley" in inbox["path"] and lib_dev["via"] == "inbox" and lib_dev["owner"] == "riley"
      and server.device_owner("INBOX-ABCDEFG") == "riley" and lib_dev["systems"]["gba"] == "/GBA")
check("  the ROM tab can send to it like any device", "INBOX-ABCDEFG" in server.lib_cfg()["devices"])
with server.in_space("casey"):
    check("someone else can't claim a device that's already set up for another person",
          "someone else" in raises(server.connect_device, {"deviceID": NEW, "type": "pc"}))
inb = server.device_links.make_link(dict(lib_dev, share=os.path.join(ROOT, "inbox-test")), {}, ROOT)
os.makedirs(os.path.join(ROOT, "src"), exist_ok=True)
open(os.path.join(ROOT, "src", "g.gba"), "wb").write(b"rom")
inb.send(os.path.join(ROOT, "src", "g.gba"), "/GBA/g.gba", 3)
check("sending a game to it puts it in the inbox folder (nothing reaches into the device itself)",
      inb.ready() == (True, None) and os.path.isfile(os.path.join(ROOT, "inbox-test", "GBA", "g.gba"))
      and inb.list() == [{"path": "/GBA/g.gba", "size": 3, "system": "gba"}])
bad = server.device_links.InboxLink({"share": os.path.join(ROOT, "src", "g.gba", "x"), "systems": {}})
check("  a NAS that isn't there says so", bad.ready()[0] is False)


class FakeInboxST:
    """The hub's Syncthing as an inbox sees it: the folder's ignore list, its index (the device's files included),
    and what it knows of one file."""

    def __init__(self):
        self.ignore, self.files = [], {}
        F, D = "FILE_INFO_TYPE_FILE", "FILE_INFO_TYPE_DIRECTORY"
        self.tree = [{"name": "GBA", "type": D, "children": [
                         {"name": "Their Game.gba", "size": 10, "type": F}, {"name": "Their Game.sav", "size": 4, "type": F},
                         {"name": "notes.txt", "size": 4, "type": F}, {"name": "empty.gba", "size": 0, "type": F},
                         {"name": "art", "type": D, "children": [{"name": "x.png", "size": 1, "type": F}]},
                         {"name": "sub", "type": D, "children": [{"name": "Deep.gba", "size": 7, "type": F}]},
                         {"name": ".syncthing.Half.gba.tmp", "size": 3, "type": F}]},
                     {"name": "NDS", "type": D, "children": [{"name": "DS Game.nds", "size": 20, "type": F}]},
                     {"name": "Loose.gba", "size": 5, "type": F},
                     {"name": ".stfolder", "type": D, "children": []}]

    def get(self, path, **k):
        if path == "/rest/db/ignores":
            return {"ignore": list(self.ignore)}
        if path == "/rest/db/browse":
            return self.tree
        if path == "/rest/db/file":
            return self.files.get(k["file"], {})
        if path == "/rest/db/remoteneed":   # what the device still has to fetch: nothing here
            return {"files": [], "page": k.get("page", 1)}
        raise KeyError(path)

    def call(self, method, path, body=None, timeout=10):
        if path.startswith("/rest/db/ignores?"):
            self.ignore = list(body["ignore"])


fst = FakeInboxST()
SH = os.path.join(ROOT, "inbox-st")
li = server.device_links.make_link({"via": "inbox", "share": SH, "systems": {"gba": "/GBA", "nds": "/NDS"}, "folder": "roms-abcdefg@riley",
                                    "syncthing": "PHONE", "exts": {"gba": [".gba"], "nds": [".nds", ".dsi"]}}, {}, ROOT, st=fst)
li.ready()
check("with Syncthing at hand, their device's games are listed from the index its Syncthing sends, not from what's on the hub: "
      "games only, inside the console folders",
      sorted(x["path"] for x in li.list()) == ["/GBA/Their Game.gba", "/GBA/sub/Deep.gba", "/NDS/DS Game.nds"]
      and next(x for x in li.list() if x["path"] == "/NDS/DS Game.nds") == {"path": "/NDS/DS Game.nds", "size": 20, "system": "nds"})
sent_before = server.load_json(server.SENT_FILE, {})
server.save_json(server.SENT_FILE, {"INBOX-ABCDEFG|/GBA/Sent.gba": "it1", "OTHER|/GBA/x.gba": "it2"})
check("games sent to a device before its list existed are what the list starts with", server.inbox_sent("INBOX-ABCDEFG") == ["/GBA/Sent.gba"])
server.save_json(server.SENT_FILE, sent_before)
check("the hub's side of their ROMs folder lets through only what the dashboard put there (and the Steam helper's box): set once",
      li.ensure_ignores(["/GBA/Sent.gba"]) is True
      and fst.ignore == [server.device_links.INBOX_NOTE, "!/.retrocloud-steam", "!/GBA/Sent.gba", "/GBA/**", "!/GBA", "/NDS/**", "!/NDS", "*"]
      and li.ensure_ignores(["/GBA/Other.gba"]) is False and "!/GBA/Other.gba" not in fst.ignore)
li.send(os.path.join(ROOT, "src", "g.gba"), "/GBA/g.gba", 3)
check("  a game sent to it is let through first, then copied in (the scan that follows carries it to the device)",
      fst.ignore.index("!/GBA/g.gba") < fst.ignore.index("/GBA/**") and os.path.isfile(os.path.join(SH, "GBA", "g.gba")))
before = list(fst.ignore)
li.allow("/GBA/g.gba")
check("  letting it through twice changes nothing", fst.ignore == before)
dest = os.path.join(ROOT, "pool-Their Game.gba")
check("backing up one of their games: it's let through, and the job waits for Syncthing to bring it over",
      li.fetch("/GBA/Their Game.gba", dest) == {"pending": True, "have": 0} and "!/GBA/Their Game.gba" in fst.ignore and not os.path.exists(dest))
open(os.path.join(SH, "GBA", ".syncthing.Their Game.gba.tmp"), "wb").write(b"half!")
check("  how much has come over so far shows", li.fetch("/GBA/Their Game.gba", dest) == {"pending": True, "have": 5})
os.remove(os.path.join(SH, "GBA", ".syncthing.Their Game.gba.tmp"))
open(os.path.join(SH, "GBA", "Their Game.gba"), "wb").write(b"0123456789")
fst.files["GBA/Their Game.gba"] = {"global": {"version": ["a:1"], "size": 10}, "local": {"version": ["a:0"], "size": 10}}
check("  a copy here that isn't yet the version the device has still waits", li.fetch("/GBA/Their Game.gba", dest)["pending"])
fst.files["GBA/Their Game.gba"]["local"] = {"version": ["a:1"], "size": 10}
check("  once it's all here it goes to the library, is ignored again, and the inbox copy is removed (ignored: the device keeps its own)",
      li.fetch("/GBA/Their Game.gba", dest) == {"ok": True} and open(dest, "rb").read() == b"0123456789"
      and "!/GBA/Their Game.gba" not in fst.ignore and not os.path.exists(os.path.join(SH, "GBA", "Their Game.gba")))
jb = server.new_job("backup", "INBOX-ABCDEFG", name="Their Game", system="gba", src="/GBA/Their Game.gba", dest=os.path.join(ROOT, "pool2.gba"), size=10)
jpath = os.path.join(server.transfers_dir(), jb["id"] + ".json")
jnow = lambda: json.load(open(jpath))   # noqa: E731
check("  the backup job waits (it isn't a failed try) while Syncthing brings the game over",
      server.run_link_job(li, jb, None) is False and jnow()["waiting"] is True and jnow()["state"] == "sending" and "tries" not in jnow())
open(os.path.join(SH, "GBA", "Their Game.gba"), "wb").write(b"0123456789")
check("  and finishes once it's here", server.run_link_job(li, jnow(), None) is True and jnow()["state"] == "done" and "waiting" not in jnow()
      and os.path.exists(os.path.join(ROOT, "pool2.gba")))
os.remove(jpath)
g_gba, theirs = os.path.join(SH, "GBA", "g.gba"), os.path.join(SH, "NDS", "Theirs.nds")
fst.files["GBA/g.gba"] = {"global": {"version": ["h:1"], "size": 3}, "local": {"version": ["h:1"], "size": 3}, "availability": [{"id": "HUB"}]}
open(theirs, "wb").write(b"old copy")   # pulled from the phone before the list existed
fst.files["NDS/Theirs.nds"] = {"global": {"version": ["p:1"], "size": 8}, "local": {"version": ["p:1"], "size": 8, "ignored": False}, "availability": [{"id": "PHONE"}]}
check("the inbox keeps nothing for long: a game sent stays let through until the device has it; a copy the device pushed earlier "
      "isn't touched while Syncthing still tracks it; a line for a path nobody has is dropped",
      li.tidy() == (["GBA/Sent.gba"], []) and os.path.exists(g_gba) and os.path.exists(theirs) and "!/GBA/Sent.gba" not in fst.ignore)
fst.files["GBA/g.gba"]["availability"].append({"id": "PHONE"})
fst.files["NDS/Theirs.nds"]["local"] = {"version": ["p:1"], "ignored": True, "invalid": True}
check("  once the device has the sent game it's let go (ignored again) but not removed yet; a copy Syncthing reports as ignored is removed",
      li.tidy() == (["GBA/g.gba"], ["NDS/Theirs.nds"]) and "!/GBA/g.gba" not in fst.ignore and os.path.exists(g_gba) and not os.path.exists(theirs))
fst.files["GBA/g.gba"]["local"] = {"version": ["h:1"], "ignored": True}
check("  and the sent game's copy goes on a later pass, once Syncthing says it's ignored (so the removal can't reach the device)",
      li.tidy() == ([], ["GBA/g.gba"]) and not os.path.exists(g_gba))
again = os.path.join(SH, "GBA", "Again.gba")
open(again, "wb").write(b"0123456789")   # sent again after it was taken off the device: Syncthing here hasn't scanned it yet
li.allow("/GBA/Again.gba")
fst.files["GBA/Again.gba"] = {"global": {"version": ["r:2"], "deleted": True}, "local": {"version": ["r:2"], "deleted": True},
                              "availability": [{"id": "PHONE"}]}
check("  a game sent again after being removed isn't let go while the agreed version is still the removal (the device 'has' that)",
      "GBA/Again.gba" not in li.tidy()[0] and "!/GBA/Again.gba" in fst.ignore and os.path.exists(again))
fst.files["GBA/Again.gba"] = {"global": {"version": ["h:3"], "size": 10}, "local": {"version": ["h:3"], "size": 10}, "availability": [{"id": "PHONE"}]}
check("  and is let go once the device has this copy", "GBA/Again.gba" in li.tidy()[0] and "!/GBA/Again.gba" not in fst.ignore)
os.remove(again)
fst.files.pop("GBA/Again.gba")
busy = os.path.join(SH, "GBA", "busy.gba")
open(busy, "wb").write(b"x")
fst.files["GBA/busy.gba"] = {}
check("  a path with a job in flight is left alone", li.tidy(["/GBA/busy.gba"]) == ([], []) and os.path.exists(busy))
os.remove(busy)
os.makedirs(os.path.join(SH, ".stfolder"), exist_ok=True)
for fn in (".stignore", os.path.join(".stfolder", "marker"), os.path.join("GBA", "~syncthing~x.gba.tmp"), os.path.join("GBA", ".syncthing.y.gba.tmp")):
    open(os.path.join(SH, fn), "wb").write(b"st")
check("  Syncthing's own files are never touched (.stignore IS the ignore list; the folder marker; its temp files)",
      li.tidy() == ([], []) and all(os.path.exists(os.path.join(SH, fn)) for fn in (".stignore", os.path.join(".stfolder", "marker"),
                                                                                    os.path.join("GBA", "~syncthing~x.gba.tmp"), os.path.join("GBA", ".syncthing.y.gba.tmp"))))
for fn in (".stignore", os.path.join("GBA", "~syncthing~x.gba.tmp"), os.path.join("GBA", ".syncthing.y.gba.tmp")):
    os.remove(os.path.join(SH, fn))
li.allow("/NDS/Gone.nds")
fst.files["NDS/Gone.nds"] = {"global": {"deleted": True, "version": ["z:2"]}}
check("  a line for a path gone from both sides is dropped", li.tidy() == (["NDS/Gone.nds"], []) and "!/NDS/Gone.nds" not in fst.ignore)
check("taking a game off the device when its inbox copy was let go: it's brought back first (the job waits)",
      li.remove("/NDS/DS Game.nds") == {"pending": True} and "!/NDS/DS Game.nds" in fst.ignore)
open(os.path.join(SH, "NDS", "DS Game.nds"), "wb").write(b"0" * 20)
fst.files["NDS/DS Game.nds"] = {"global": {"version": ["p:1"], "size": 20}, "local": {"version": ["p:1"], "size": 20}, "availability": [{"id": "PHONE"}, {"id": "HUB"}]}
check("  then deleted while let through, so Syncthing carries the deletion to the device",
      li.remove("/NDS/DS Game.nds") == {"ok": True} and not os.path.exists(os.path.join(SH, "NDS", "DS Game.nds")) and "!/NDS/DS Game.nds" in fst.ignore)
jr = server.new_job("remove", "INBOX-ABCDEFG", name="Deep", system="gba", dest="/GBA/sub/Deep.gba")
jrp = os.path.join(server.transfers_dir(), jr["id"] + ".json")
check("  the remove job waits rather than failing", server.run_link_job(li, jr, None) is False and json.load(open(jrp))["waiting"] and "!/GBA/sub/Deep.gba" in fst.ignore)
real_link_for = server.link_for
server.link_for = lambda did: li if did == "INBOX-ABCDEFG" else real_link_for(did)
check("  cancelling it stops letting the game through", server.lib_cancel({"id": jr["id"]})["ok"] and "!/GBA/sub/Deep.gba" not in fst.ignore and not os.path.exists(jrp))
server.link_for = real_link_for
server.problems.report("link:INBOX-ABCDEFG", "Couldn't work with it")
server.problems.report("notsharing:gba-mgba@riley:" + NEW, "It hasn't accepted the GBA folder")
server.problems.report("link:INBOX-OTHERS", "Someone else's device")
with server.in_space("riley"):
    server.remove_device({"deviceID": NEW})
check("  and its own problems are cleared with it (someone else's stay)",
      "link:INBOX-ABCDEFG" not in server.problems.open_keys() and not any(k.endswith(NEW) for k in server.problems.open_keys())
      and "link:INBOX-OTHERS" in server.problems.open_keys())
check("removing a device takes it off the hub and its folders, and drops its inbox (the files stay on the hub)",
      NEW not in [d["deviceID"] for d in server.ST.devices] and not any(f["id"] == "roms-abcdefg@riley" for f in server.ST.folders)
      and "INBOX-ABCDEFG" not in server.CFG.local.get("libDevices", {}) and NEW not in server.CFG.local["devices"])
check("  the hub itself can't be removed", raises(server.remove_device, {"deviceID": "HUB"}))
check("only the owner can remove a device", isinstance(raises(server.authorize, cas, "/api/devices/remove", {"deviceID": "INBOX-riley"}), str))
_hub_owner = server.device_owner
server.device_owner = lambda did: "riley" if did == "HUB" else _hub_owner(did)   # even were the hub credited to someone else
check("the Hub is the admin's alone to rename or change",
      "Only the admin" in (raises(server.authorize, rly, "/api/devices/edit", {"deviceID": "HUB"}) or "")
      and "Only the admin" in (raises(server.authorize, rly, "/api/devices/remove", {"deviceID": "HUB"}) or ""))
server.device_owner = _hub_owner
check("  the admin still can", raises(server.authorize, cas, "/api/devices/edit", {"deviceID": "HUB"}) is None)

print("Only a device that's asking to connect can be claimed")
FAKE = "FAKEDEV-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
with server.in_space("riley"):
    check("a made-up device code is refused (it has to be asking to connect)", "isn't asking to connect" in raises(server.connect_device, dict(claim(FAKE), type="pc")))
_real_pending = server.pending_devices
TWIN = "ABCDEFG-ZZZZZZZ-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"   # starts the same as NEW, connected again below
server.pending_devices = lambda: [{"id": x, "short": x[:7], "name": "", "address": "1.2.3.4"} for x in (NEW, TWIN, FAKE)] + [
    {"id": x, "short": x[:7], "name": "", "address": None} for x in globals().get("PENDING_EXTRA", [])]
with server.in_space("riley"):
    server.connect_device(dict(claim(NEW), name="Fold", type="phone", folders=[]))
with server.in_space("jo"):
    check("  and one whose code starts like a connected device's can't take over its games folder",
          "starts the same" in raises(server.connect_device, dict(claim(TWIN), type="pc"))
          and server.CFG.local["libDevices"]["INBOX-ABCDEFG"]["syncthing"] == NEW)
with server.in_space("riley"):
    server.remove_device({"deviceID": NEW})
PENDING_EXTRA = []

print("GameCube and Wii on Android: RetroArch's Dolphin core")
DUO = "DUO0000-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
ADB_PHONE = next(p for p in server.CFG.platforms() if p["id"] == "gc")["adbDevice"]["device"]
server.ST.folders = server.ST.folders + [{"id": fid, "label": fid, "path": "//NAS/x/" + fid, "devices": [{"deviceID": "HUB"}]}
                                         for fid in ("gc-dolphin@riley", "wii-dolphin@riley", "gc-dolphin")]
offers = {}
_st_get = server.ST.get
server.ST.get = lambda path, **k: offers if path == "/rest/cluster/pending/folders" else _st_get(path, **k)
on = lambda fid, did: any(x["deviceID"] == did for x in next(f for f in server.ST.folders if f["id"] == fid)["devices"])   # noqa: E731
with server.in_space("riley"):
    r = server.dolphin_setup({"deviceID": DUO})
check("before the device offers them, its GameCube and Wii folders wait, with the folder IDs to type in",
      r["folders"]["gc"] == {"id": "gc-dolphin@riley", "state": "waiting"} and r["folders"]["wii"]["state"] == "waiting" and not on("gc-dolphin@riley", DUO))
offers = {"gc-dolphin@riley": {"offeredBy": {DUO: {"time": "now", "label": "GameCube"}}}, "gc-dolphin": {"offeredBy": {DUO: {}}}}
with server.in_space("riley"):
    r = server.dolphin_setup({"deviceID": DUO})
check("  once the device offers its GameCube folder, the hub shares it back (and only theirs)",
      r["folders"]["gc"]["state"] == "on" and r["folders"]["gc"].get("just") and on("gc-dolphin@riley", DUO)
      and not on("gc-dolphin", DUO) and r["folders"]["wii"]["state"] == "waiting")
with server.in_space("riley"):
    check("  asked again, it's simply on", server.dolphin_setup({"deviceID": DUO})["folders"]["gc"] == {"id": "gc-dolphin@riley", "state": "on"})
with server.in_space("jo"):
    check("  someone with no GameCube folder yet is told so", server.dolphin_setup({"deviceID": DUO})["folders"]["gc"]["state"] == "missing")
server.ST.get = lambda path, **k: (_ for _ in ()).throw(OSError("down")) if path == "/rest/cluster/pending/folders" else _st_get(path, **k)
with server.in_space("riley"):
    check("  Syncthing not answering just means still waiting", server.dolphin_setup({"deviceID": DUO})["folders"]["wii"]["state"] == "waiting")
server.ST.get = _st_get
check("  only the device's owner can set it up", isinstance(raises(server.authorize, cas, "/api/devices/dolphin", {"deviceID": "INBOX-riley"}), str))
server.set_device_folders(ADB_PHONE, ["gc-dolphin", "gba-mgba"])
check("the admin's phone keeps its GameCube on the phone bridge: saving its settings never adds it to Syncthing",
      not on("gc-dolphin", ADB_PHONE) and on("gba-mgba", ADB_PHONE))
server.set_device_folders(ADB_PHONE, [])
check("  (other folders still change as asked)", not on("gba-mgba", ADB_PHONE))

print("Where games go: the ROMs folder, wherever its owner wants it")
PC2 = "PCTWOAA-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
PENDING_EXTRA.append(PC2)
with server.in_space("riley"):
    r = server.connect_device(dict(claim(PC2), name="Big PC", type="pc", folders=["gba-mgba@riley"], romsLater=True))
check("'somewhere I choose': the PC gets its saves, but its ROMs folder waits so its app doesn't make it in the usual place",
      r["romsFolder"] == "roms-pctwoaa@riley" and on("gba-mgba@riley", PC2) and not on("roms-pctwoaa@riley", PC2))
with server.in_space("riley"):
    check("  until they add it themselves, it waits", server.roms_place({"deviceID": PC2}) == {"ok": True, "id": "roms-pctwoaa@riley", "state": "waiting"})
offers = {"roms-pctwoaa@riley": {"offeredBy": {PC2: {"time": "now"}}}}
server.ST.get = lambda path, **k: offers if path == "/rest/cluster/pending/folders" else _st_get(path, **k)
with server.in_space("riley"):
    r = server.roms_place({"deviceID": PC2})
check("  once their PC offers it (at the place they chose), the hub shares it back", r["state"] == "on" and r.get("just") and on("roms-pctwoaa@riley", PC2))
offers = {}
with server.in_space("riley"):
    r = server.roms_place({"deviceID": PC2, "move": True})
check("moving it later: the hub stops offering it first, so the app can't remake it in the old place", r["state"] == "old" and not on("roms-pctwoaa@riley", PC2))
online = {"v": True}
server.ST.get = lambda path, **k: offers if path == "/rest/cluster/pending/folders" else (
    {"connections": {PC2: {"connected": online["v"]}}} if path == "/rest/system/connections" else _st_get(path, **k))
offers = {"roms-pctwoaa@riley": {"offeredBy": {PC2: {"time": "now"}}}}
with server.in_space("riley"):
    r = server.roms_place({"deviceID": PC2})
check("  while the device still has the old folder, it isn't shared back (it says to take it out of Syncthing)", r["state"] == "old" and not on("roms-pctwoaa@riley", PC2))
offers, online["v"] = {}, False
with server.in_space("riley"):
    server.roms_place({"deviceID": PC2})
check("  a device that's just offline doesn't count as having taken it out", not server.CFG.local["libDevices"]["INBOX-PCTWOAA"]["romsMove"]["gone"])
online["v"] = True
with server.in_space("riley"):
    r = server.roms_place({"deviceID": PC2})
check("  once it's gone (device online), the hub waits for it in the new place", r["state"] == "waiting" and server.CFG.local["libDevices"]["INBOX-PCTWOAA"]["romsMove"]["gone"])
offers = {"roms-pctwoaa@riley": {"offeredBy": {PC2: {"time": "later"}}}}
with server.in_space("riley"):
    r = server.roms_place({"deviceID": PC2})
check("  and shares it back when it's added there", r["state"] == "on" and on("roms-pctwoaa@riley", PC2) and "romsMove" not in server.CFG.local["libDevices"]["INBOX-PCTWOAA"])
offers = {}
with server.in_space("riley"):
    server.roms_place({"deviceID": PC2, "move": True})
    r = server.roms_place({"deviceID": PC2, "now": True})
check("  'leave it where it was' shares it straight back", r["state"] == "on" and on("roms-pctwoaa@riley", PC2))
with server.in_space("riley"):
    check("  asking again just says it's on", server.roms_place({"deviceID": PC2, "move": False})["state"] == "on")
check("  a device with no ROMs folder gets a clear answer", "no ROMs folder" in raises(server.roms_place, {"deviceID": "NOPE"}))
server.ST.folders = [f for f in server.ST.folders if f["id"] != "roms-pctwoaa@riley"]
check("  and so does one whose folder has gone", "add it again" in raises(server.roms_place, {"deviceID": PC2}))
check("  only the device's owner can change it", isinstance(raises(server.authorize, cas, "/api/devices/roms", {"deviceID": "INBOX-riley"}), str))
server.ST.get = _st_get
with server.in_space("riley"):
    server.remove_device({"deviceID": PC2})

print("New devices: one Retro Cloud folder (the Android app sets itself up; a PC gets a setup made for it)")
lan2 = server.ExclusiveServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=lan2.serve_forever, daemon=True).start()
w = lambda *a, **k: web(*a, door=lan2, **k)   # noqa: E731
TEST_EMU = "TESTEMU-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
server.SETUP_FILE = os.path.join(ROOT, "device-setup.json")
server.ST.folders = server.ST.folders + [{"id": fid, "label": fid, "path": "//NAS/x/" + fid, "devices": [{"deviceID": "HUB"}]}
                                         for fid in ("ds-melonds@riley", "psp-ppsspp@riley", "x360-xenia@riley")]
dc = w("POST", "/api/auth/signin", {"email": "rly@example.com", "password": "riley's own long password"})[2].getheader("Set-Cookie").split(";")[0]
dkey = {"Authorization": "Bearer " + w("POST", "/api/device/key", {}, cookie=dc)[1]["key"]}
mc = w("POST", "/api/auth/signin", {"email": "casey@example.com", "password": GOOD})[2].getheader("Set-Cookie").split(";")[0]
mkey = {"Authorization": "Bearer " + w("POST", "/api/device/key", {}, cookie=mc)[1]["key"]}
reg = {"deviceID": TEST_EMU.lower(), "name": "TestEmu", "type": "duo", "root": "/storage/emulated/0/Retro Cloud"}
check("registering needs the app's key (a browser cookie or nothing is refused)",
      w("POST", "/api/device/register", reg)[0] == 401 and w("POST", "/api/device/register", reg, cookie=dc)[0] == 401)
check("  and a real device ID, a folder on the device, and not the hub itself",
      w("POST", "/api/device/register", dict(reg, deviceID="nope"), headers=dkey)[0] == 400
      and w("POST", "/api/device/register", dict(reg, root="C:\\x"), headers=dkey)[0] == 400
      and w("POST", "/api/device/register", dict(reg, deviceID="HUB0000-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"), headers=dkey)[0] in (400, 403))
st, plan, _ = w("POST", "/api/device/register", reg, headers=dkey)
check("the app registers the device as its signed-in person's, with no code to type",
      st == 200 and plan["ok"] and server.device_owner(TEST_EMU) == "riley" and server.CFG.local["devices"][TEST_EMU]["type"] == "duo")
ids = {f["id"] for f in plan["folders"]}
check("  its plan holds only their own save folders, each at a fixed place in the Retro Cloud folder",
      ids and all(i.endswith("@riley") for i in ids) and {f["platform"]: f["path"] for f in plan["folders"]}.get("nds") == "Saves/NDS"
      and {f["platform"]: f["path"] for f in plan["folders"]}.get("psp") == "Saves/PSP/PSP/SAVEDATA")
check("  GameCube and Wii go where RetroArch's Dolphin core really keeps them (from the device's storage, not the folder)",
      {f["platform"]: f["path"] for f in plan["folders"]}.get("gc") == "~/RetroArch/saves/dolphin-emu/User/GC"
      and {f["platform"]: f["path"] for f in plan["folders"]}.get("wii") in (None, "~/RetroArch/saves/dolphin-emu/User/Wii"))
check("  and their Dolphin console settings (SRAM.raw, Wii SYSCONF...) are left out on the device, never shared",
      {f["platform"]: f.get("ignore") for f in plan["folders"]}.get("gc") == ["/SRAM.raw"]
      and "/shared2/sys/SYSCONF" in ({f["platform"]: f.get("ignore") for f in plan["folders"]}.get("wii") or ["/shared2/sys/SYSCONF"])
      and not {f["platform"]: f.get("ignore") for f in plan["folders"]}.get("nds"))
check("  no folder for a console there's no Android emulator for (Xbox 360)", "x360-xenia@riley" not in ids)
check("  and the hub shares those folders and its games folder with it straight away (the app adds them at those places)",
      on("ds-melonds@riley", TEST_EMU) and not on("ds-melonds", TEST_EMU) and plan["games"]["id"] == "roms-testemu@riley"
      and on("roms-testemu@riley", TEST_EMU) and plan["games"]["path"] == "Games" and plan["hub"] == "HUB")
check("  the app also gets the emulator checklist: RetroArch plays DS too (its melonDS DS core), no separate DS app",
      any(e["id"] == "retroarch" and "nds" in e["consoles"] and any(c["name"] == "melonDS DS" and c["saveFolder"] == "NDS" for c in e["cores"])
          for e in plan["emulators"]) and not any(e["id"] == "melonds" for e in plan["emulators"]))
check("  and every emulator but RetroArch (set up by the app itself) has the step-by-step guide its setup card shows",
      all(e.get("auto") or (e.get("guide") and all(isinstance(x, str) and x.strip() for x in e["guide"])) for e in plan["emulators"])
      and all(0 < (e.get("guideCheck") or {"step": 1})["step"] <= len(e.get("guide") or [1]) for e in plan["emulators"]))
check("  and where Install my emulators gets each one: <id>.apk in the toolbox's Android emulators item",
      plan.get("apps") == "android-apps" and all(e.get("apk") == e["id"] + ".apk" for e in plan["emulators"])
      and any(i["id"] == "android-apps" for i in json.load(open(os.path.join(os.path.dirname(server.__file__), "config.json"), encoding="utf-8"))["toolbox"]["items"]))
fetch = {e["id"]: e.get("fetch") for e in plan["emulators"]}
check("  ARMSX2's PS2 BIOS and Eden's keys and firmware are fetched into the Retro Cloud folder first (items the toolbox has)",
      fetch["armsx2"] == [{"item": "ps2-bios", "to": "BIOS/PS2"}]
      and fetch["eden"] == [{"item": "switch-keys", "files": ["prod.keys"], "to": "BIOS/Switch"}, {"item": "switch-firmware", "to": "BIOS/Switch"}]
      and {f["item"] for e in plan["emulators"] for f in e.get("fetch") or []}
      <= {i["id"] for i in json.load(open(os.path.join(os.path.dirname(server.__file__), "config.json"), encoding="utf-8"))["toolbox"]["items"]})
st2, again, _ = w("POST", "/api/device/register", reg, headers=dkey)
check("asking again gives the same plan (the app can be re-run)", st2 == 200 and again["folders"] == plan["folders"])
HALF = "HALFEMU-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
server.ST.devices.append({"deviceID": HALF, "name": "HALFEMU"})   # added to Syncthing, then the first try broke
st3, half, _ = w("POST", "/api/device/register", dict(reg, deviceID=HALF, name="TestEmu3"), headers=dkey)
check("a device a first try added only halfway is finished on the next: theirs, its folders shared, its games folder made",
      st3 == 200 and server.device_owner(HALF) == "riley" and on("ds-melonds@riley", HALF)
      and half["games"]["id"] == "roms-halfemu@riley" and on("roms-halfemu@riley", HALF))
check("someone else's key can't register it, ask for its plan, or report on it",
      w("POST", "/api/device/register", reg, headers=mkey)[0] == 403
      and w("GET", "/api/device/setup?device=" + TEST_EMU, headers=mkey)[0] == 403
      and w("POST", "/api/device/report", {"deviceID": TEST_EMU, "consoles": {}}, headers=mkey)[0] == 403)
check("  nor can the admin's key ask about a device that was never set up (unknown devices count as the admin's)",
      w("GET", "/api/device/setup?device=" + NEW, headers=mkey)[0] == 403)
check("its owner gets the plan again", w("GET", "/api/device/setup?device=" + TEST_EMU, headers=dkey)[1]["folders"] == plan["folders"])
st, _, _ = w("POST", "/api/device/report", {"deviceID": TEST_EMU, "syncthing": "Syncthing-Fork 2.0",
                                               "consoles": {"nds": {"state": "saved", "path": "/storage/emulated/0/Retro Cloud/Saves/NDS", "emulator": "melonDS"},
                                                            "psp": {"state": "wrong", "note": "A save appeared next to the game in Games/PSP"}}}, headers=dkey)
chk = server.setup_check(TEST_EMU)["setup"]
rows = {c["platform"]: c for c in chk["consoles"]}
check("the app's report shows on the device's setup check: a tick, a warning, or still to do",
      st == 200 and chk["root"] == "/storage/emulated/0/Retro Cloud" and rows["nds"]["state"] == "saved" and rows["psp"]["state"] == "wrong"
      and rows["gba"]["state"] == "waiting" and chk["reported"])
check("  the dashboard's setup check is for its owner only", w("GET", "/api/devices/setup?id=" + TEST_EMU, cookie=mc)[0] == 403
      and w("GET", "/api/devices/setup?id=" + TEST_EMU, cookie=dc)[1]["setup"]["root"] == chk["root"])
check("  a device set up the old way has none (existing devices are left as they are)", server.setup_check(NEW) == {"setup": None})

print("  New Windows PCs: the Retro Cloud folder, set up by the dashboard page on that PC (nothing to download or run)")
PC3 = "PCTHREE-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
PENDING_EXTRA.append(PC3)
with server.in_space("riley"):
    server.connect_device(dict(claim(PC3), name="New PC", type="pc", folders=["gba-mgba@riley", "ds-melonds@riley"], romsLater=True, newSetup=True))
check("a PC added the new way has a setup check from the start (so its setup can be opened again)",
      server.setup_check(PC3)["setup"]["root"] is None and server.setup_check(PC3)["setup"]["kind"] == "pc")
check("  its plan waits until its folder is chosen", w("GET", "/api/devices/setup-plan?id=" + PC3, cookie=dc)[0] == 400)
with server.in_space("riley"):
    check("its Retro Cloud folder must be a folder on the PC", "D:\\Retro Cloud" in raises(server.setup_root, {"deviceID": PC3, "root": "/home/x"})
          and "Connect the PC first" in raises(server.setup_root, {"deviceID": "NOTYETA-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX", "root": "D:\\RC"}))
    check("  and is remembered for that PC", server.setup_root({"deviceID": PC3, "root": "D:\\Retro Cloud\\"})["root"] == "D:\\Retro Cloud"
          and server.setup_record(PC3)["root"] == "D:\\Retro Cloud")
check("only the PC's owner can set it", isinstance(raises(server.authorize, cas, "/api/devices/setup-root", {"deviceID": PC3}), str))
st, pc_plan, _ = w("GET", "/api/devices/setup-plan?id=" + PC3, cookie=dc)
pf = {f["platform"]: f for f in pc_plan["folders"]}
check("the page gets the PC's plan: Windows paths in its folder, which emulator, its own folders only",
      st == 200 and pc_plan["root"] == "D:\\Retro Cloud" and pc_plan["device"] == PC3 and pf["nds"]["path"] == "Saves\\NDS"
      and pf["gba"]["emulator"] == "retroarch" and pf["nds"]["emulator"] == "retroarch" and all(f["id"].endswith("@riley") for f in pc_plan["folders"])
      and pc_plan["games"]["id"] == "roms-pcthree@riley"
      and any(e["id"] == "retroarch" and {"gb", "gbc", "gba", "nds", "n64"} <= set(e["consoles"]) for e in pc_plan["emulators"])
      and not {e["id"] for e in pc_plan["emulators"]} & {"mgba", "melonds", "project64"})
check("  and anyone else's page doesn't", w("GET", "/api/devices/setup-plan?id=" + PC3, cookie=mc)[0] == 403)
st, _, _ = w("POST", "/api/devices/setup-report", {"deviceID": PC3, "consoles": {
    "gba": {"state": "saved", "path": "D:\\Retro Cloud\\Saves\\GBA", "emulator": "mgba"},
    "nds": {"state": "missing", "note": "not in Syncthing on this PC"}}}, cookie=dc)
rows = {c["platform"]: c for c in server.setup_check(PC3)["setup"]["consoles"]}
check("what the page finds fills the PC's setup check", st == 200 and rows["gba"]["state"] == "saved" and rows["nds"]["state"] == "missing")
check("  and only its owner can report on it", w("POST", "/api/devices/setup-report", {"deviceID": PC3, "consoles": {}}, cookie=mc)[0] == 403)
with server.in_space("riley"):
    check("  a PC that's been set up keeps its folder (it isn't chosen again over it)",
          "already set up" in raises(server.setup_root, {"deviceID": PC3, "root": "E:\\Other"}))
check("  a PC set up the old way has no setup check", server.setup_check(NEW) == {"setup": None})

print("  Mix-ups the hub points out (it changes nothing on the device)")
reported = []
was_rep, was_clr = server.problems.report, server.problems.clear
server.problems.report = lambda key, msg, **k: reported.append(("report", key, msg, k.get("owner")))
server.problems.clear = lambda key, note=None: reported.append(("clear", key))
lnk = type("L", (), {"_tree": lambda self: [("GBA/Pokemon FireRed.gba", 16 << 20), ("GBA/Pokemon FireRed.sav", 131072), ("GBA/.hidden.sav", 4),
                                             ("art/x.sav", 4), ("NDS/Black.dsv", 524288)]})()
server.note_saves_in_games(PC3, {"name": "New PC", "owner": "riley", "syncthing": PC3, "systems": {"gba": "/GBA", "nds": "/NDS"}}, lnk)
check("saves in a device's games folder go on its owner's problems list", reported and reported[-1][0] == "report"
      and reported[-1][1] == f"savesingames:{PC3}" and "2 saves" in reported[-1][2] and reported[-1][3] == "riley")
lnk2 = type("L", (), {"_tree": lambda self: [("GBA/Pokemon FireRed.gba", 16 << 20)]})()
server.note_saves_in_games(PC3, {"name": "New PC", "owner": "riley", "syncthing": PC3, "systems": {"gba": "/GBA"}}, lnk2)
check("  and come off it once they've gone", reported[-1] == ("clear", f"savesingames:{PC3}"))
w("POST", "/api/devices/setup-report", {"deviceID": PC3, "consoles": {
    "gba": {"state": "saved", "path": "D:\\Retro Cloud\\Saves\\GBA"}, "nds": {"state": "saved", "path": "D:\\Retro Cloud\\Saves\\NDS"}}}, cookie=dc)
reported.clear()
server.note_saves_in_games(PC3, {"name": "New PC", "owner": "riley", "syncthing": PC3, "systems": {"gba": "/GBA", "nds": "/NDS"}}, lnk)
check("  once every console on it has saved into Retro Cloud it's set up: the hub stops looking",
      reported == [("clear", f"savesingames:{PC3}")])
w("POST", "/api/devices/setup-report", {"deviceID": PC3, "finished": True, "consoles": {
    "gba": {"state": "saved", "path": "D:\\Retro Cloud\\Saves\\GBA"}, "nds": {"state": "waiting"}}}, cookie=dc)
reported.clear()
server.note_saves_in_games(PC3, {"name": "New PC", "owner": "riley", "syncthing": PC3, "systems": {"gba": "/GBA", "nds": "/NDS"}}, lnk)
check("  and so does saying it's finished, with consoles left unused (the page shows it finished)",
      reported == [("clear", f"savesingames:{PC3}")] and server.setup_check(PC3)["setup"]["finished"] is True)
server.note_games_in_saves("ds-melonds@riley", "riley", [{"rel": "Black.nds", "size": 256 << 20}, {"rel": "Black.sav", "size": 524288}], [PC3])
check("games in a save folder go on the problems list too", reported[-1][0] == "report" and reported[-1][1] == "gamesinsaves:ds-melonds@riley"
      and "1 game file" in reported[-1][2] and reported[-1][3] == "riley")
server.note_games_in_saves("ds-melonds@riley", "riley", [{"rel": "Black.sav", "size": 524288}, {"rel": "tiny.zip", "size": 10}], [PC3])
check("  a save folder with only saves (or a tiny zip) is fine", reported[-1] == ("clear", "gamesinsaves:ds-melonds@riley"))
reported.clear()
server.note_saves_in_games(NEW, {"name": "Galaxy Fold", "owner": "riley", "syncthing": NEW, "systems": {"gba": "/GBA"}}, lnk)
server.note_games_in_saves("ds-melonds@riley", "riley", [{"rel": "Black.nds", "size": 256 << 20}], [NEW, "HUB"])
check("devices set up before (no Retro Cloud folder) are never flagged: their setups keep working as they are",
      not any(r[0] == "report" for r in reported) and ("clear", f"savesingames:{NEW}") in reported)
server.problems.report, server.problems.clear = was_rep, was_clr

print("  Knulli and Batocera handhelds get their own lower-case game folders")
KN = "KNULLIA-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
PENDING_EXTRA.append(KN)
with server.in_space("riley"):
    server.connect_device(dict(claim(KN), name="RG35XX", type="clamshell", folders=[]))
kn = server.CFG.local["libDevices"]["INBOX-KNULLIA"]["systems"]
check("a new Linux handheld's games go to /gba, /nds, /psx… (Linux tells /GBA and /gba apart)",
      kn.get("gba") == "/gba" and kn.get("ps1", "/psx") == "/psx" and all(v == v.lower() for v in kn.values()))
check("  other devices keep the usual folder names", server.CFG.local["libDevices"]["INBOX-PCTHREE"]["systems"]["gba"] == "/GBA")
with server.in_space("riley"):
    for d in (TEST_EMU, PC3, KN):
        server.remove_device({"deviceID": d})
check("a removed device's setup record goes with it", server.setup_record(PC3) == {} and server.setup_record(TEST_EMU) == {})
server.save_setup("GONEAAA-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX", owner="riley", kind="android")
check("  and ones left from before that are tidied away", "GONEAAA-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX" in server.prune_setups()
      and server.setup_record("GONEAAA-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX") == {})
lan2.shutdown()

print("Add to Steam on someone's own PC: the Retro Cloud Steam setup and helper")
import base64 as _b64   # noqa: E402
import subprocess as _sp   # noqa: E402
PC3 = "PCTHREE-HIJKLMN-OPQRSTU-VWXYZ23-4567ABC-DEFGHIJ-KLMNOPQ-RSTUVWX"
PENDING_EXTRA.append(PC3)
with server.in_space("riley"):
    server.connect_device(dict(claim(PC3), name="Rly's PC", type="pc", folders=[]))
LID = "INBOX-PCTHREE"
SHARE = os.path.join(ROOT, "rly-pc-inbox")
os.makedirs(SHARE)
server.CFG.local["libDevices"][LID].update(share=SHARE, state=os.path.join(ROOT, "device-INBOX-PCTHREE.json"))
check("before the setup has run there, Add to Steam is off for that PC", server.steam_helper_state(PC3) == {"ok": True, "inbox": True, "ready": False,
      "at": None, "error": None, "systems": []} and server.steam_helper_state("NOPE")["inbox"] is False)
name, data = server.steam_setup()
bat = data.decode("utf-8")
ps = bat[bat.index("##PS##"):]
files = json.loads(ps.split("$Files = '", 1)[1].split("' | ConvertFrom-Json", 1)[0])
check("the download is one .bat for every PC: no PC's id or name in it (it reads them from the ROMs folder it's pointed at)",
      name == "Retro Cloud Steam setup.bat" and bat.startswith("@echo off\r\n") and "@@" not in bat and "$Device = $null" in ps
      and "INBOX-PCTHREE" not in bat and "Rly" not in bat and "device.json" in ps)
check("  asked for from one PC's settings, it's the same file", server.steam_setup(PC3) == (name, data))
check("  every console it has a folder for, and the pinned Python", '"id": "gba"' in ps and server.STEAM_PY[1] in ps)
check("  Windows line endings throughout (cmd needs them)", "\r\n" in ps and "\n" not in ps.replace("\r\n", ""))
check("  and the helper's files, exactly as in the repo", set(files) == set(server.STEAM_FILES)
      and _b64.b64decode(files["app/steam_helper.py"]) == open(os.path.join(REPO, "dashboard", "pc", "steam_helper.py"), "rb").read())
check("  and that PC's ROMs folder carries the note saying whose PC it is, and its name",
      json.load(open(os.path.join(SHARE, ".retrocloud-steam", "device.json"))) == {"device": LID, "name": "Rly's PC"})
lib3 = server.CFG.local["libDevices"][LID]
check("  the note is kept for every PC with a ROMs folder, written only when it's missing or out of date",
      server.mark_inbox(LID, lib3) is False and server.mark_inbox(LID, dict(lib3, name="Rly's New PC")) is True
      and json.load(open(os.path.join(SHARE, ".retrocloud-steam", "device.json")))["name"] == "Rly's New PC"
      and server.mark_inbox(LID, lib3) is True)
tmp_ps = os.path.join(ROOT, "setup-check.ps1")
open(tmp_ps, "w", encoding="utf-8-sig").write(ps)
parse = _sp.run(["powershell", "-NoProfile", "-Command", "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
                 f"'{tmp_ps}', [ref]$null, [ref]$e); $e.Count"], capture_output=True, text=True, timeout=120)
check("  its PowerShell reads without a single error", parse.stdout.strip() == "0")
check("  someone else's device, or one with no ROMs folder, gets no setup", "no Retro Cloud ROMs folder" in raises(server.steam_setup, "NOPE"))
link = server.device_links.InboxLink(server.CFG.local["libDevices"][LID])
check("the hub sees no helper until it reports in", link.steam_status() is None and link.steam_list() == [])
art_png = os.path.join(ROOT, "poster.png")
open(art_png, "wb").write(b"\x89PNG\r\n\x1a\nart")
real_art = server.steam_art
server.steam_art = lambda gkey, name, work: {"poster": art_png}
j = {"id": "sj1", "gkey": "gba:x@riley", "name": "X", "action": "add", "rom": "/GBA/x.gba", "folder": "/GBA", "system": "gba"}
res = server.steam_job(link, j)
req = json.load(open(os.path.join(SHARE, ".retrocloud-steam", "requests", "sj1.json")))
check("Add to Steam on their PC: the request and its art (fetched here, with your key) go into their ROMs folder",
      res == {"pending": True, "requested": True} and req["rom"] == "/GBA/x.gba" and req["art"] == {"poster": "sj1-poster.png"}
      and os.path.exists(os.path.join(SHARE, ".retrocloud-steam", "requests", "sj1-poster.png")))
check("  then it waits for their PC", server.steam_job(link, dict(j, requested=server.now_iso())) == {"pending": True})
os.makedirs(os.path.join(SHARE, ".retrocloud-steam", "results"))
json.dump({"ok": True, "added": True, "collection": "Game Boy Advance"}, open(os.path.join(SHARE, ".retrocloud-steam", "results", "sj1.json"), "w"))
check("  and picks up its answer (once)", server.steam_job(link, dict(j, requested=server.now_iso()))["added"]
      and not os.path.exists(os.path.join(SHARE, ".retrocloud-steam", "results", "sj1.json")))
res = server.steam_job(link, dict(j, requested="2020-01-01T00:00:00+00:00"))
check("  a request their PC never picks up is taken back after a week", not res["ok"] and "didn't pick it up" in res["error"]
      and not os.listdir(os.path.join(SHARE, ".retrocloud-steam", "requests")))
server.steam_art = real_art
json.dump({"version": 1, "at": 1.0, "systems": ["gba"], "error": None,
           "shortcuts": [{"appid": 1, "name": "X", "roms": ["\\gba\\x.gba"], "tag": "Game Boy Advance"}]},
          open(os.path.join(SHARE, ".retrocloud-steam", "results", "status.json"), "w"))
check("once the helper reports in, the hub sees what's set up and what's in Steam",
      link.steam_status()["systems"] == ["gba"] and link.steam_list()[0]["roms"] == ["\\gba\\x.gba"])
st_file = server.link_state_file(LID)
server.save_json(st_file, {"device": {"steamHelper": {"at": 1.0, "version": 1}, "steamSystems": ["gba"], "sd": [{"path": "/GBA/x.gba", "system": "gba"}]}})
check("  and the device's settings say it's on, with its consoles", server.steam_helper_state(PC3)["ready"] and server.steam_helper_state(PC3)["systems"] == ["Game Boy Advance"])
real_items = server.library_items
server.library_items = lambda force=False: [{"id": "it-x", "system": "gba", "key": "gba:x", "name": "X", "file": "x.gba", "rel": "x.gba"}]
real_dev = server.lib_device
server.lib_device = lambda did: {"id": did, "name": "Rly's PC", "ready": True}
with server.in_space("riley"):
    r = server.lib_steam({"item": "it-x", "device": LID})
jj = json.load(open(os.path.join(server.transfers_dir(), r["job"] + ".json")))
check("Add to Steam from the dashboard queues it for their PC (no emulator setup from here: that stays on their PC)",
      jj["device"] == LID and jj["rom"] == "/GBA/x.gba" and jj["template"] is None and jj["kind"] == "steam")
calls_saved = []
check("  the request is put in their folder (and their folder is rescanned at once); the job then waits, it isn't a failure",
      server.run_link_job(link, jj, None) is True and json.load(open(os.path.join(server.transfers_dir(), r["job"] + ".json")))["waiting"])
jj = json.load(open(os.path.join(server.transfers_dir(), r["job"] + ".json")))
check("  and while it waits, nothing more happens", server.run_link_job(link, jj, None) is False)
os.remove(os.path.join(server.transfers_dir(), r["job"] + ".json"))
server.link_for = (lambda real: lambda did: link if did == LID else real(did))(server.link_for)
with server.in_space("riley"):
    add = server.lib_steam({"item": "it-x", "device": LID})
jj = json.load(open(os.path.join(server.transfers_dir(), add["job"] + ".json")))
server.run_link_job(link, jj, None)
check("  a request waiting for their PC can be cancelled: it's taken back out of their folder",
      os.path.exists(os.path.join(SHARE, ".retrocloud-steam", "requests", add["job"] + ".json"))
      and server.lib_cancel({"id": add["job"]})["ok"] and not os.path.exists(os.path.join(SHARE, ".retrocloud-steam", "requests", add["job"] + ".json"))
      and not os.path.exists(os.path.join(server.transfers_dir(), add["job"] + ".json")))
with server.in_space("riley"):
    add = server.lib_steam({"item": "it-x", "device": LID})
    rm = server.lib_steam({"item": "it-x", "device": LID, "action": "remove"})
check("  and 'remove from Steam' while the add is still waiting just takes the add back", rm.get("cancelled") == add["job"]
      and not os.path.exists(os.path.join(server.transfers_dir(), add["job"] + ".json")))
with server.in_space("riley"):
    add = server.lib_steam({"item": "it-x", "device": LID})
server.drop_jobs({LID})
check("a removed device's waiting jobs are marked failed (they could never run)",
      json.load(open(os.path.join(server.transfers_dir(), add["job"] + ".json")))["state"] == "failed")
os.remove(os.path.join(server.transfers_dir(), add["job"] + ".json"))
server.save_json(st_file, {"device": {"steamHelper": {"at": 1.0, "version": 1}, "steamSystems": ["gba"], "sd": [{"path": "/GBA/x.gba", "system": "gba"}],
                                      "steam": [{"appid": 1, "name": "X", "roms": ["\\gba\\x.gba"]}]}})
with server.in_space("riley"):
    add = server.lib_steam({"item": "it-x", "device": LID})
    server.run_link_job(link, json.load(open(os.path.join(server.transfers_dir(), add["job"] + ".json"))), None)
    sid = server.steam_off(LID, "/GBA/x.gba", "gba")
    rm = json.load(open(os.path.join(server.transfers_dir(), sid + ".json")))
    check("a game taken off their PC comes out of their Steam too: an add still waiting for it is taken back, the shortcut removed",
          not os.path.exists(os.path.join(server.transfers_dir(), add["job"] + ".json"))
          and not os.path.exists(os.path.join(SHARE, ".retrocloud-steam", "requests", add["job"] + ".json"))
          and rm["kind"] == "steam" and rm["action"] == "remove" and rm["rom"] == "/GBA/x.gba" and rm["device"] == LID)
    check("  asked again, it's the same job (not queued twice)", server.steam_off(LID, "/GBA/x.gba", "gba") == sid)
    check("  and a game with no shortcut there leaves Steam alone", server.steam_off(LID, "/GBA/y.gba", "gba") is None)
    os.remove(os.path.join(server.transfers_dir(), sid + ".json"))
server.save_json(st_file, {"device": {}})
check("  without the setup run there, it's refused", "setup run on that PC first" in raises(server.lib_steam, {"item": "it-x", "device": LID}))
server.library_items, server.lib_device = real_items, real_dev
check("only that PC's owner can add to its Steam, and only the admin to your PC's",
      refused(cas, "/api/library/steam", {"device": LID}) and refused(rly, "/api/library/steam", {"device": "PC"})
      and not refused(rly, "/api/library/steam", {"device": LID}) and not refused(cas, "/api/library/steam", {"item": "x"}))
with server.in_space("riley"):
    server.remove_device({"deviceID": PC3})

print("Adding a 3DS: its own key, a download for its SD card")
import zipfile   # noqa: E402
server.CFG.local["public"] = {"url": "https://retrocloud.tail1234.ts.net"}
server.MODULE_BUILD = os.path.join(ROOT, "module-build")
with server.in_space("riley"):
    r1 = server.add_3ds({"name": "Riley's <3DS>"})
    r2 = server.add_3ds({})
check("someone can add a 3DS, and as many as they like, each its own device",
      r1["ok"] and r1["id"] != r2["id"] and r1["id"].startswith("N3DS-") and server.device_owner(r1["id"]) == "riley"
      and server.CFG.extra_meta(r1["id"])["label"] == "Riley's 3DS" and server.CFG.extra_meta(r2["id"])["label"] == "Riley's 3DS"
      and server.CFG.lib_device_meta(r1["id"])["accepts"] == {"3ds": [".cia"]} and r1["moduleReady"] is False)
check("  their 3DS uses their own folders (its platforms show only theirs)",
      {r1["id"], r2["id"]} <= set(next(p for p in server.plats("riley") if p["id"] == "gba")["extraDevices"])
      and "N3DS-" not in json.dumps(next(p for p in server.plats("casey") if p["id"] == "gba").get("extraDevices")))
name, data = server.threeds_zip(r1["id"])
z = zipfile.ZipFile(io.BytesIO(data))
hub = dict(line.split("=", 1) for line in z.read("retrocloud/hub.txt").decode().splitlines())
keys = json.load(open(server.THREEDS_KEYS))["devices"][r1["id"]]
check("its download has where to check in, its id and its own key; only the key's fingerprint is kept",
      name == "retrocloud-riley-s-3ds.zip" and hub["host"] == "retrocloud.tail1234.ts.net" and hub["port"] == "8443" and hub["id"] == r1["id"]
      and len(hub["key"]) == 64 and hub["tls"] == "1" and keys["keyHash"] == hashlib.sha256(hub["key"].encode()).hexdigest()
      and hub["key"] not in json.dumps(keys) and keys["owner"] == "riley" and keys["admin"] == "casey")
from cryptography import x509   # noqa: E402
ca = x509.load_der_x509_certificate(z.read("retrocloud/ca.der"))
leaf = x509.load_pem_x509_certificates(open(os.path.join(server.THREEDS_TLS, "leaf.pem"), "rb").read())[0]
check("  and the root the 3DS trusts (RSA 2048, SHA-256, signed for the public address only)",
      ca.public_key().key_size == 2048 and leaf.issuer == ca.subject and leaf.signature_hash_algorithm.name == "sha256"
      and leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName) == ["retrocloud.tail1234.ts.net"])
check("  no module in it until the one that connects from away is built (the old one would ignore the key)",
      "luma/sysmodules/rosalina.cxi" not in z.namelist())
os.makedirs(server.MODULE_BUILD)
open(os.path.join(server.MODULE_BUILD, "rosalina.cxi"), "wb").write(b"module")
name, data2 = server.threeds_zip(r1["id"])
hub2 = dict(line.split("=", 1) for line in zipfile.ZipFile(io.BytesIO(data2)).read("retrocloud/hub.txt").decode().splitlines())
check("  with the module once it's built", zipfile.ZipFile(io.BytesIO(data2)).read("luma/sysmodules/rosalina.cxi") == b"module")
check("  downloading again makes a new key: the older download stops working (a lost SD card)",
      hub2["key"] != hub["key"] and json.load(open(server.THREEDS_KEYS))["devices"][r1["id"]]["keyHash"] == hashlib.sha256(hub2["key"].encode()).hexdigest())
check("  and the hub's address at home, where the module checks in on the home network",
      zipfile.ZipFile(io.BytesIO(data2)).read("luma/retrocloud.txt").decode().startswith("hub=") and "port=5010" in zipfile.ZipFile(io.BytesIO(data2)).read("luma/retrocloud.txt").decode())
server.CFG.local["public"] = {}
home_only = zipfile.ZipFile(io.BytesIO(server.threeds_zip(r1["id"])[1]))
check("  with no public address: only the home one (no key or certificate to check in from away with)",
      "luma/retrocloud.txt" in home_only.namelist() and "retrocloud/hub.txt" not in home_only.namelist() and "retrocloud/ca.der" not in home_only.namelist())
server.CFG.local["public"] = {"url": "https://retrocloud.tail1234.ts.net"}
check("  the certificate is made once, not each time", leaf.serial_number == x509.load_pem_x509_certificates(open(os.path.join(server.THREEDS_TLS, "leaf.pem"), "rb").read())[0].serial_number)
check("  something that isn't a 3DS has no download", raises(server.threeds_zip, "PC") and raises(server.threeds_zip, "nope"))
check("only its owner can download a 3DS's files or remove it", isinstance(raises(server.authorize, cas, "/api/devices/remove", {"deviceID": r1["id"]}), str))
server.edit_extra_device({"deviceID": r1["id"], "folders": [], "label": "Rly's <New> 3DS"})
check("a 3DS can be renamed afterwards: the new name shows on the devices list and the ROMs tab",
      server.CFG.extra_meta(r1["id"])["label"] == "Rly's New 3DS" and server.CFG.lib_device_meta(r1["id"])["name"] == "Rly's New 3DS"
      and server.CFG.device_meta(r1["id"])["label"] == "Rly's New 3DS")
server.edit_extra_device({"deviceID": r1["id"], "folders": []})
check("  saving without a name keeps the one it has", server.CFG.extra_meta(r1["id"])["label"] == "Rly's New 3DS")
with server.in_space("riley"):
    server.remove_device({"deviceID": r2["id"]})
check("removing a 3DS drops it, its ROM-tab entry and its key at once",
      server.CFG.extra_meta(r2["id"]) is None and server.CFG.lib_device_meta(r2["id"]) is None
      and r2["id"] not in json.load(open(server.THREEDS_KEYS))["devices"] and server.CFG.extra_meta(r1["id"]))
del server.CFG.local["public"]

print("Everyone can add ROMs to the pool, from their own devices")
inbox_dev = {"via": "inbox", "share": os.path.join(ROOT, "rly-inbox"), "systems": {"gba": "/GBA", "nds": "/NDS"}}
inb2 = server.device_links.make_link(inbox_dev, {}, ROOT)
check("each ROM inbox has a folder per console, so it's clear where a ROM goes",
      inb2.ready()[0] and os.path.isdir(os.path.join(ROOT, "rly-inbox", "GBA")) and os.path.isdir(os.path.join(ROOT, "rly-inbox", "NDS")))
check("  a player backing up a ROM from their own device is allowed; from someone else's, not",
      not refused(rly, "/api/library/backup", {"device": "INBOX-riley"}) and refused(rly, "/api/library/backup", {"device": "PC"}))
lib_root = os.path.join(ROOT, "Roms")
server.CFG.base.setdefault("library", {})["root"] = lib_root
gba_folder = next(x["folder"] for x in server.lib_cfg()["systems"] if x["id"] == "gba")
dest = os.path.join(lib_root, gba_folder, "Rlys Game.gba")
os.makedirs(os.path.dirname(dest), exist_ok=True)
open(dest, "wb").write(b"rom")
server.save_json(os.path.join(server.transfers_dir(), "bk1.json"), {"id": "bk1", "kind": "backup", "device": "INBOX-riley", "state": "done", "dest": dest})
server.save_json(os.path.join(server.transfers_dir(), "bk2.json"), {"id": "bk2", "kind": "collect", "device": "N3DS", "state": "done",
                                                                     "dest": os.path.join(lib_root, "Nintendo 3DS", "Mine.3ds")})
items = [{"id": "gba/Rlys Game.gba", "system": "gba", "rel": "Rlys Game.gba"}, {"id": "gba/Old.gba", "system": "gba", "rel": "Old.gba"}]
server.note_pool_additions(items)
added = json.load(open(server.POOL_ADDED_FILE))
check("a game copied into the pool from someone's device is marked as added by them; games from before stay the admin's",
      added.get("gba/Rlys Game.gba") == "riley" and "gba/Old.gba" not in added)
os.remove(os.path.join(server.transfers_dir(), "bk1.json"))
server.note_pool_additions(items)
check("  and it's remembered after the copy job is cleared", json.load(open(server.POOL_ADDED_FILE)).get("gba/Rlys Game.gba") == "riley")
check("each 3DS has its own GodMode9 backup list", server.gm9_file("N3DS") == server.GM9_FILE and server.gm9_file("N3DS-abc").endswith("gm9-backup-N3DS-abc.json"))
calls_before = len(os.listdir(server.transfers_dir()))
d3 = {"id": "N3DS-abc", "type": "n3ds", "free": 900 * 2 ** 20}
server.lib_device = lambda did: d3 if did == "N3DS-abc" else {"id": "N3DS", "type": "n3ds", "free": 900 * 2 ** 20}
server.lib_gm9({"device": "N3DS-abc", "tid": "0004000000164600", "media": "card", "name": "Their Game", "size": 0})
server.lib_gm9({"device": "N3DS", "tid": "0004000000125600", "media": "card", "name": "Mine", "size": 0})
prog = server.gm9_progress({}, [d3, {"id": "N3DS", "type": "n3ds"}, {"id": "PC", "type": "pc"}])
check("  their dump goes on their 3DS's list and script, not the admin's",
      {(e["device"], e["name"]) for e in prog} == {("N3DS-abc", "Their Game"), ("N3DS", "Mine")}
      and json.load(open(server.gm9_file("N3DS-abc")))["entries"][0]["name"] == "Their Game"
      and any(j.get("device") == "N3DS-abc" and j.get("kind") == "gm9script" for j in server.list_transfers()))
lib = {"devices": [{"id": "N3DS-abc"}], "items": [], "groups": {}, "transfers": [], "gm9": prog}
server.CFG.local.setdefault("extraDevices", []).append({"id": "N3DS-abc", "owner": "riley", "type": "n3ds", "state": "x"})
check("  and each person sees only their own 3DS's list", [e["name"] for e in server.filter_library(lib, rly)["gm9"]] == ["Their Game"])
server.CFG.local["extraDevices"] = [x for x in server.CFG.local["extraDevices"] if x["id"] != "N3DS-abc"]

print("Emulators: what to use where, and suggestions for new ones")
cat = json.load(open(server.EMULATORS_FILE, encoding="utf-8"))
check("the list covers every platform the dashboard syncs, with the save folder each uses",
      {c["id"] for c in cat["consoles"]} >= {p["id"] for p in server.CFG.base["platforms"]}
      and all(c["folder"] for c in cat["consoles"]))
server.REQ.user = rly
check("a suggestion needs a console, a device, the emulator and why",
      raises(server.suggest_emulator, {"console": "nope", "platform": "phone", "emulator": "X", "why": "because"})
      and raises(server.suggest_emulator, {"console": "gba", "platform": "toaster", "emulator": "X", "why": "because"})
      and raises(server.suggest_emulator, {"console": "gba", "platform": "phone", "emulator": " ", "why": "because"})
      and raises(server.suggest_emulator, {"console": "gba", "platform": "phone", "emulator": "Lemuroid", "why": ""}))
r1 = server.suggest_emulator({"console": "gba", "platform": "phone", "emulator": "  Lemuroid  ", "why": "It runs better on my Fold"})
r2 = server.suggest_emulator({"console": "other", "consoleOther": "Neo Geo", "platform": "other", "emulator": "FinalBurn", "why": "Arcade games"})
check("a player's suggestion is kept for the admin, with who sent it", r1["ok"] and server.emulators_page(rly)["requests"][1]["emulator"] == "Lemuroid"
      and server.emulators_page(rly)["requests"][0]["console"] == "Neo Geo")
server.REQ.user = cas
check("the admin's envelope counts the new ones", server.inbox_count() == 2 and server.me(cas)["inbox"] == 2 and "inbox" not in server.me(rly))
check("  and the admin sees everyone's, a player only their own", len(server.emulators_page(cas)["requests"]) == 2
      and server.emulators_page(cas)["requests"][0]["name"] == "Riley" and server.emulators_page(A.get("jo"))["requests"] == [])
server.review_request({"id": r1["id"]})
check("opening them marks them seen", server.inbox_count() == 1)
server.review_request({"id": r1["id"], "status": "planned", "reply": "Good idea, coming soon"})
mine = next(r for r in server.emulators_page(rly)["requests"] if r["id"] == r1["id"])
check("the admin's decision and reply show on the player's Emulators tab", mine["status"] == "planned" and mine["reply"] == "Good idea, coming soon")
check("  a status that doesn't exist, or a suggestion that's gone, is a clear error",
      raises(server.review_request, {"id": r1["id"], "status": "maybe"}) and raises(server.review_request, {"id": "nope"}))
server.review_request({"id": r2["id"], "delete": True})
check("  and the admin can delete one", len(server.emulators_page(cas)["requests"]) == 1)
check("only the admin decides on suggestions", isinstance(raises(server.authorize, rly, "/api/emulators/review", {}), str))
server.REQ.user = rly
for i in range(10):
    server.suggest_emulator({"console": "nds", "platform": "pc", "emulator": f"E{i}", "why": "testing the limit"})
check("someone can't flood the admin: 10 waiting is the most", "10 suggestions" in raises(server.suggest_emulator, {"console": "nds", "platform": "pc", "emulator": "E", "why": "one more"}))
server.REQ.user = cas

print("Fixing an account from the hub (tools/people.py)")
sys.path.insert(0, os.path.join(REPO, "tools"))
import people as people_tool   # noqa: E402
tdata = os.path.join(ROOT, "tooldata")
sys.stdin = io.StringIO("Temp123" + chr(10))
check("the admin's account is made with a temporary password read from the keyboard, never the command line",
      people_tool.main(["add", "--name", "Casey", "--email", "c@example.com", "--admin", "--data", tdata]) == 0)
watch = accounts.Accounts(tdata)
sys.stdin = io.StringIO("Another1" + chr(10))
people_tool.main(["reset", "--email", "c@example.com", "--data", tdata])
check("  a reset made there is seen by the running dashboard at once", accounts.check_password("Another1", watch.get("casey")["hash"]))
watch._update("casey", locked=True)
check("  and it unlocks a locked account", people_tool.main(["unlock", "--email", "c@example.com", "--data", tdata]) == 0 and not watch.get("casey")["locked"])
watch._update("casey", locked=True)
_ns = os.stat(watch.users_file).st_mtime_ns
people_tool.main(["unlock", "--email", "c@example.com", "--data", tdata])
os.utime(watch.users_file, ns=(_ns, _ns))   # saved inside the same tick of the clock as the dashboard's own save
check("  even a change saved in the same tick of the clock as the dashboard's own is seen", not watch.get("casey")["locked"])
check("  an unknown email is a plain error", people_tool.main(["reset", "--email", "x@example.com", "--data", tdata]) == 1)
check("  and it lists who has an account", people_tool.main(["list", "--data", tdata]) == 0)
sys.stdin = sys.__stdin__

print("accounts survive a power cut")
pdata = os.path.join(ROOT, "powercut")
P = accounts.Accounts(pdata)
P._write(os.path.join(pdata, "x.json"), {"v": 1})
P._write(os.path.join(pdata, "x.json"), {"v": 2})
with open(os.path.join(pdata, "x.json"), "wb") as f:
    f.write(bytes(300))
check("a damaged accounts file is read from its .bak copy (nobody locked out, nothing lost)",
      accounts.Accounts._read(os.path.join(pdata, "x.json"), None) == {"v": 2})
check("  a missing one is still the default", accounts.Accounts._read(os.path.join(pdata, "missing.json"), "d") == "d")

import shutil   # noqa: E402
shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

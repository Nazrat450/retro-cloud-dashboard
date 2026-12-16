"""People who can sign in to the dashboard: accounts, passwords, sessions, pictures and the sign-in history.

Everything lives in dashboard/data (never in git):
    users.json      the people: name, email, role, colour, picture, and a scrypt fingerprint of the password
    sessions.json   signed-in browsers, by a SHA-256 of their session cookie (the cookie itself is never stored)
    auth-log.jsonl  sign-ins, password changes, refused attempts, 3DS check-ins: the Users page's history
    avatars/        profile pictures, re-drawn by us as small square images

People are data, never names in code: the first account made is the admin and owns everything that existed before
accounts (see server.owner_of); everyone after is a player. Two roles only.
"""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import threading
import time
import unicodedata
import urllib.request

ROLES = ("admin", "player")
COLOURS = ["#7d55c7", "#1f8a8a", "#c8333b", "#2f6fd6", "#c27a06", "#2f6e3b", "#b0408a", "#5b5f9e"]
MIN_PASSWORD = 12            # a password someone chooses
MIN_TEMPORARY = 6            # one the admin sets, replaced at the first sign-in
SESSION_DAYS = 14            # longest a session lasts
SESSION_IDLE = 12 * 3600     # ends after this long unused
REMEMBER_DAYS = 30           # "Remember me": signed in on that device this long, used or not
APP_IDLE_DAYS = 90           # an Android app's key (its "This device" screen) ends after this long unused
APP_KEEP = 4                 # each person's newest app keys kept (every visit to "This device" hands over a new one)
MAX_FAILS = 5                # wrong passwords before signing in pauses...
PAUSE = 15 * 60              # ...for this long (per account and per address)
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
SLOW = 0.3                   # seconds added to each wrong try, times how many in a row
CHECKS = threading.BoundedSemaphore(2)   # password checks at once (each takes 16 MB): a burst queues, it can't eat memory
CHECK_WAIT = 20              # a sign-in that can't get a turn by then is told to try again
ASK_LIFE = 5 * 60            # "Sign in with another device": a request waits this long to be approved...
ASK_OPEN = 3                 # ...with at most this many waiting for one email address at once
ASK_PER_IP = 6               # requests one address may make in 15 minutes (PAUSE)
ASK_WRONG = 3                # wrong codes before a request is turned down
PICTURE_MAX = 5 * 2 ** 20
PICTURE_SIZE = 256
COMMON = {"password1234", "123456789012", "qwertyuiop12", "passwordpassword", "iloveyou1234", "letmein12345",
          "1234567890123", "abcdefghijkl", "password12345", "qwerty123456", "111111111111", "000000000000"}


def _now():
    return time.time()


def _norm_email(e):
    return unicodedata.normalize("NFKC", str(e or "")).strip().lower()


def slug(name, taken):
    """A short id for a new person from their name ("Riley" -> "riley"), unique among taken."""
    base = re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower())[:20] or "user"
    s, n = base, 2
    while s in taken:
        s, n = f"{base}{n}", n + 1
    return s


def hash_password(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode("utf-8"), salt=salt, dklen=32, maxmem=64 * 2 ** 20, **SCRYPT)
    return "scrypt${n}${r}${p}${s}${h}".format(s=base64.b64encode(salt).decode(), h=base64.b64encode(h).decode(), **SCRYPT)


def check_password(pw, stored):
    try:
        kind, n, r, p, salt, h = str(stored).split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32,
                             maxmem=64 * 2 ** 20)
        return hmac.compare_digest(got, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


DUMMY_HASH = hash_password("not anyone's password")


def leaked(pw, fetch=None):
    """True if the password has turned up in a known breach. Asks Have I Been Pwned by k-anonymity: only the first 5
    characters of the password's SHA-1 leave this PC, never the password. Offline, it can't tell, so it says no."""
    if pw.lower() in COMMON:
        return True
    sha = hashlib.sha1(pw.encode("utf-8")).hexdigest().upper()
    try:
        if fetch is None:
            req = urllib.request.Request("https://api.pwnedpasswords.com/range/" + sha[:5], headers={"Add-Padding": "true",
                                         "User-Agent": "RetroCloud"})
            with urllib.request.urlopen(req, timeout=5) as r:
                text = r.read().decode("ascii", "replace")
        else:
            text = fetch(sha[:5])
    except Exception:
        return False
    for line in text.splitlines():
        suffix, _, count = line.strip().partition(":")
        if suffix == sha[5:] and count.strip() not in ("", "0"):
            return True
    return False


def password_problem(pw, temporary=False, fetch=None):
    """Why a new password can't be used, or None if it can."""
    if not isinstance(pw, str) or not pw:
        return "Type a password."
    if len(pw) > 256:
        return "That password is too long (256 characters at most)."
    if temporary:
        return None if len(pw) >= MIN_TEMPORARY else f"A temporary password needs at least {MIN_TEMPORARY} characters."
    if len(pw) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters. A few ordinary words together works well."
    if len(set(pw)) < 4:
        return "That password is too easy to guess."
    if leaked(pw, fetch):
        return "That password has turned up in known data leaks, so it isn't safe. Choose another."
    return None


def redraw_picture(raw, crop=None):
    """A profile picture as a small square WebP we drew ourselves: whatever else the upload carried (location data,
    other hidden content) doesn't survive. Only real JPEG, PNG or WebP images, up to 5 MB."""
    from PIL import Image, ImageOps
    if not raw or len(raw) > PICTURE_MAX:
        raise ValueError("Pictures can be up to 5 MB.")
    Image.MAX_IMAGE_PIXELS = 40_000_000
    try:
        img = Image.open(io.BytesIO(raw))
        if img.format not in ("JPEG", "PNG", "WEBP"):
            raise ValueError("Use a JPEG, PNG or WebP picture.")
        img.load()
    except ValueError:
        raise
    except Exception:
        raise ValueError("That file isn't a picture we can read.")
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    if crop:
        try:
            x, y, s = (int(crop[k]) for k in ("x", "y", "size"))
        except (KeyError, TypeError, ValueError):
            raise ValueError("bad crop")
        s = max(1, min(s, w, h))
        x, y = max(0, min(x, w - s)), max(0, min(y, h - s))
    else:
        s = min(w, h)
        x, y = (w - s) // 2, (h - s) // 2
    img = img.crop((x, y, x + s, y + s)).resize((PICTURE_SIZE, PICTURE_SIZE), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "WEBP", quality=86)
    return out.getvalue()


class Accounts:
    def __init__(self, root):
        self.lock = threading.RLock()
        self.fails = {}   # "user:<id>" / "ip:<addr>" -> [times of recent wrong passwords]; "ask:<addr>" -> [times of sign-in requests]
        self.asks = {}    # "Sign in with another device" requests by id, kept in memory only (they last 5 minutes)
        self.set_root(root)

    def set_root(self, root):
        self.root = root
        self.users_file = os.path.join(root, "users.json")
        self.sessions_file = os.path.join(root, "sessions.json")
        self.log_file = os.path.join(root, "auth-log.jsonl")
        self.avatars = os.path.join(root, "avatars")
        self._users = self._read(self.users_file, {"users": []})
        self._users_stamp = self._stamp()
        self._sessions = self._read(self.sessions_file, {})

    def _stamp(self):
        # the file's own ID too: every save puts a new file in its place, and two saves inside one tick of the clock
        # (about 16 ms on Windows) have the same time, so a change made outside could go unseen
        try:
            st = os.stat(self.users_file)
            return (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _fresh(self):
        """Pick up a change made outside the dashboard (tools/people.py run on the hub)."""
        if self._stamp() != self._users_stamp:
            self._users = self._read(self.users_file, {"users": []})
            self._users_stamp = self._stamp()

    # ------------------------------------------------------------ storage
    @staticmethod
    def _read(path, default):
        """A damaged file (a power cut in the middle of writing it) is read from the .bak copy _write writes with it; a
        missing one is the default."""
        for p in (path, path + ".bak"):
            try:
                with open(p, encoding="utf-8") as f:
                    return json.load(f)
            except FileNotFoundError:
                return default
            except (OSError, ValueError):
                continue
        return default

    @staticmethod
    def _write(path, obj):
        """Flushed to disk in full before it takes the file's place, then the same again as .bak (read if the file is
        ever damaged), so a power cut can't leave the accounts unreadable."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        text = json.dumps(obj, indent=1)
        for p in (path, path + ".bak"):
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(p + ".tmp", p)

    def _save_users(self):
        self._write(self.users_file, self._users)
        self._users_stamp = self._stamp()

    def _save_sessions(self):
        self._write(self.sessions_file, self._sessions)

    def log(self, kind, text, user=None, ip=None, bad=False, **extra):
        rec = dict({"at": _now(), "kind": kind, "text": text, "user": user, "ip": ip, "bad": bad}, **extra)
        try:
            os.makedirs(self.root, exist_ok=True)
            with self.lock, open(self.log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError:
            pass

    def history(self, limit=100, user=None):
        try:
            with open(self.log_file, encoding="utf-8") as f:
                lines = f.readlines()[-5000:]
        except OSError:
            return []
        out = []
        for line in reversed(lines):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if user is None or r.get("user") == user:
                out.append(r)
                if len(out) >= limit:
                    break
        return out

    # ------------------------------------------------------------ people
    def users(self):
        with self.lock:
            self._fresh()
            return [dict(u) for u in self._users["users"]]

    def get(self, uid):
        with self.lock:
            self._fresh()
            return next((dict(u) for u in self._users["users"] if u["id"] == uid), None)

    def by_email(self, email):
        e = _norm_email(email)
        with self.lock:
            return next((dict(u) for u in self._users["users"] if u["email"] == e), None)

    def admin_id(self):
        """The first admin: owner of everything made before accounts existed."""
        with self.lock:
            return next((u["id"] for u in self._users["users"] if u["role"] == "admin"), None)

    @staticmethod
    def public(u):
        """What the page may know about a person (never the password fingerprint)."""
        if not u:
            return None
        p = {k: u.get(k) for k in ("id", "name", "email", "role", "colour", "picture", "created", "locked", "mustChange",
                                   "lastLogin", "lastAgent")}
        p["remotePlay"] = bool(u.get("remotePlay"))
        return p

    def create(self, name, email, password, role="player", colour=None, by=None, temporary=True):
        """A new account. Its password is a temporary one the person replaces at their first sign-in, unless
        temporary=False: then it's their own (the setup wizard's first admin), held to the full password rules."""
        name = str(name or "").strip()[:40]
        email = _norm_email(email)
        if not name:
            raise ValueError("Give them a name.")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120:
            raise ValueError("That doesn't look like an email address.")
        if role not in ROLES:
            raise ValueError("unknown role")
        problem = password_problem(password, temporary=temporary)
        if problem:
            raise ValueError(problem)
        with self.lock:
            if any(u["email"] == email for u in self._users["users"]):
                raise ValueError("Someone already has that email address.")
            # never an id someone had before: a new "Riley" mustn't inherit a removed Riley's saves, folders or history
            taken = {u["id"] for u in self._users["users"]} | set(self._users.get("retired") or [])
            uid = slug(name, taken)
            used = [u.get("colour") for u in self._users["users"]]
            colour = colour if colour in COLOURS else next((c for c in COLOURS if c not in used), COLOURS[len(used) % len(COLOURS)])
            u = {"id": uid, "name": name, "email": email, "role": role, "hash": hash_password(password), "mustChange": bool(temporary),
                 "colour": colour, "picture": None, "created": _now(), "locked": False, "pwChanged": None,
                 "lastLogin": None, "lastAgent": None}
            self._users["users"].append(u)
            self._save_users()
        self.log("account", f"{name}'s account was made", user=uid, by=by)
        return dict(u)

    def _update(self, uid, **fields):
        with self.lock:
            u = next((x for x in self._users["users"] if x["id"] == uid), None)
            if not u:
                raise ValueError("No such person.")
            u.update(fields)
            self._save_users()
            return dict(u)

    def edit(self, uid, name=None, email=None, colour=None, by=None):
        fields = {}
        if name is not None:
            name = str(name).strip()[:40]
            if not name:
                raise ValueError("Give them a name.")
            fields["name"] = name
        if email is not None:
            e = _norm_email(email)
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e):
                raise ValueError("That doesn't look like an email address.")
            other = self.by_email(e)
            if other and other["id"] != uid:
                raise ValueError("Someone already has that email address.")
            fields["email"] = e
        if colour is not None:
            if colour not in COLOURS:
                raise ValueError("Pick one of the colours.")
            fields["colour"] = colour
        u = self._update(uid, **fields)
        if fields:
            self.log("account", f"{u['name']}'s details were changed", user=uid, by=by)
        return u

    def set_locked(self, uid, locked, by=None):
        u = self.get(uid)
        if not u:
            raise ValueError("No such person.")
        if locked and u["role"] == "admin" and sum(1 for x in self.users() if x["role"] == "admin" and not x["locked"]) <= 1:
            raise ValueError("The last admin can't be locked out.")
        u = self._update(uid, locked=bool(locked))
        if locked:
            self.end_sessions(uid)
        self.log("account", f"{u['name']}'s account was {'locked' if locked else 'unlocked'}", user=uid, by=by, bad=bool(locked))
        return u

    def set_remote_play(self, uid, on, by=None):
        """Remote play (games in the browser): off for everyone until the admin switches it on for them."""
        u = self.get(uid)
        if not u:
            raise ValueError("No such person.")
        u = self._update(uid, remotePlay=bool(on))
        self.log("account", f"Remote play was switched {'on' if on else 'off'} for {u['name']}", user=uid, by=by)
        return u

    def set_password(self, uid, new, current=None, temporary=False, by=None, keep_session=None, fetch=None):
        """Change a password. A person changing their own gives the current one (except at the forced first change,
        where the session proves it); the admin resetting someone's sets a temporary one they must replace."""
        u = self.get(uid)
        if not u:
            raise ValueError("No such person.")
        if current is not None and not check_password(current, u["hash"]):
            raise ValueError("Your current password isn't right.")
        problem = password_problem(new, temporary=temporary, fetch=fetch)
        if problem:
            raise ValueError(problem)
        if not temporary and check_password(new, u["hash"]):
            raise ValueError("Choose a different password from the one you have now.")
        u = self._update(uid, hash=hash_password(new), mustChange=bool(temporary), pwChanged=_now())
        self.end_sessions(uid, keep=keep_session)   # signs them out everywhere else
        self.log("password", f"{u['name']}'s password was " + ("reset to a temporary one" if temporary else "changed"),
                 user=uid, by=by)
        return u

    def remove(self, uid, by=None):
        u = self.get(uid)
        if not u:
            raise ValueError("No such person.")
        if u["role"] == "admin":
            raise ValueError("The admin account can't be removed.")
        with self.lock:
            self._users["users"] = [x for x in self._users["users"] if x["id"] != uid]
            self._users["retired"] = sorted(set(self._users.get("retired") or []) | {uid})   # never given out again
            self._save_users()
        self.end_sessions(uid)
        self.log("account", f"{u['name']}'s account was removed (their saves are kept)", user=uid, by=by, bad=True)
        return u

    # ------------------------------------------------------------ pictures
    def set_picture(self, uid, raw, crop=None, by=None):
        data = redraw_picture(raw, crop)
        name = f"{uid}-{secrets.token_hex(6)}.webp"
        os.makedirs(self.avatars, exist_ok=True)
        with open(os.path.join(self.avatars, name), "wb") as f:
            f.write(data)
        old = (self.get(uid) or {}).get("picture")
        u = self._update(uid, picture=name)
        if old:
            try:
                os.remove(os.path.join(self.avatars, old))
            except OSError:
                pass
        self.log("account", f"{u['name']}'s picture was changed", user=uid, by=by)
        return u

    def clear_picture(self, uid, by=None):
        old = (self.get(uid) or {}).get("picture")
        u = self._update(uid, picture=None)
        if old:
            try:
                os.remove(os.path.join(self.avatars, old))
            except OSError:
                pass
        return u

    def picture_path(self, name):
        if not re.fullmatch(r"[a-z0-9]+-[0-9a-f]{12}\.webp", str(name)):
            return None
        p = os.path.join(self.avatars, name)
        return p if os.path.isfile(p) else None

    # ------------------------------------------------------------ signing in
    def _recent_fails(self, key):
        cut = _now() - PAUSE
        times = [t for t in self.fails.get(key, []) if t > cut]
        self.fails[key] = times
        return times

    def known_ip(self, uid, ip):
        """Has this person signed in from this address (and is still signed in there)? Then strangers' wrong guesses
        at their email don't lock them out from it; the address's own limit still applies."""
        return any(s.get("user") == uid and s.get("ip") == ip for s in self._sessions.values())

    def paused(self, email, ip):
        """Seconds until signing in may be tried again for this account or address (0 = now)."""
        u = self.by_email(email)
        waits = []
        for key in ([f"user:{u['id']}"] if u and not self.known_ip(u["id"], ip) else []) + [f"ip:{ip}"]:
            t = self._recent_fails(key)
            if len(t) >= MAX_FAILS:
                waits.append(int(t[0] + PAUSE - _now()) + 1)
        return max(waits, default=0)

    def sign_in(self, email, password, ip, agent="", remember=False):
        """(session token, user) or raises ValueError with what to tell the person. Same message for an unknown
        email and a wrong password, so the page doesn't reveal who has an account."""
        u = self.by_email(email)
        keys = ([f"user:{u['id']}"] if u else []) + [f"ip:{ip}"]
        with self.lock:
            wait = self.paused(email, ip)
            if not wait:   # counted as a wrong try now, taken back if it's right: a burst sent at once can't all slip in
                stamp = _now()
                for key in keys:
                    self.fails.setdefault(key, []).append(stamp)
        if wait:
            raise ValueError(f"Too many wrong tries. Signing in is paused for {max(1, -(-wait // 60))} more minute{'s' if wait > 60 else ''}.")
        if not CHECKS.acquire(timeout=CHECK_WAIT):
            self._untry(keys, stamp)
            raise ValueError("Lots of sign-ins at once just now: try again in a moment.")
        try:
            ok = bool(u) and check_password(str(password or ""), u["hash"])
            if not u:
                check_password(str(password or ""), DUMMY_HASH)   # take as long as a real check
        finally:
            CHECKS.release()
        if not ok:
            with self.lock:
                n = max(len(self._recent_fails(f"user:{u['id']}")) if u else 0, len(self._recent_fails(f"ip:{ip}")))
            self.log("signin-failed", f"wrong password for {_norm_email(email)[:60]}" + (" · paused 15 min" if n >= MAX_FAILS else ""),
                     user=u["id"] if u else None, ip=ip, bad=True)
            time.sleep(SLOW * min(n, MAX_FAILS))   # each wrong try a little slower
            raise ValueError("That email and password don't match.")
        self._untry(keys, stamp)
        with self.lock:
            if u.get("locked"):
                self.log("signin-failed", f"{u['name']} tried to sign in to a locked account", user=u["id"], ip=ip, bad=True)
                raise ValueError("This account is locked. Ask the admin.")
            self.fails.pop(f"user:{u['id']}", None)
            token = self._start_session(u["id"], ip, agent, remember)
        self.log("signin", f"{u['name']} signed in · {describe_agent(agent)}", user=u["id"], ip=ip)
        return token, self.get(u["id"])

    def _start_session(self, uid, ip, agent, remember):
        """A new session for someone who has just proved who they are (their password, or an approval): its token."""
        agent = str(agent or "")[:160]
        token = secrets.token_urlsafe(32)
        with self.lock:
            self._sessions[self._key(token)] = {"user": uid, "created": _now(), "used": _now(), "ip": ip, "agent": agent,
                                                "remember": bool(remember)}
            self._prune()
            self._save_sessions()
            self._update(uid, lastLogin=_now(), lastAgent=agent)
        return token

    # ------------------------------------------------------------ signing in with another device
    # A new device (a handheld, a TV) asks with just an email and shows a 4-digit code; the person, signed in somewhere
    # else, sees the request on the dashboard, checks the code matches and approves it; the new device's next look then
    # gets an ordinary session, once. Unknown emails (and locked accounts) get a request that looks the same but can
    # never be approved, so nobody learns who has an account.
    def ask(self, email, ip, agent="", remember=False):
        """Start a request: {"ask": its id, "code": the 4 digits to show, "expires": seconds}, or ValueError."""
        e = _norm_email(email)
        if not e or len(e) > 120 or "@" not in e:
            raise ValueError("Type your email address.")
        agent = str(agent or "")[:160]
        with self.lock:
            self._prune_asks()
            wait = self.paused(e, ip)
            if wait:
                raise ValueError(f"Too many wrong tries. Signing in is paused for {max(1, -(-wait // 60))} more minute{'s' if wait > 60 else ''}.")
            tries = self._recent_fails(f"ask:{ip}")
            if len(tries) >= ASK_PER_IP:
                wait = int(tries[0] + PAUSE - _now()) + 1
                raise ValueError(f"Too many sign-in requests from here. Try again in {max(1, -(-wait // 60))} minute{'s' if wait > 60 else ''}.")
            if sum(1 for a in self.asks.values() if a["email"] == e and a["state"] == "waiting") >= ASK_OPEN:
                raise ValueError(f"There are already {ASK_OPEN} sign-in requests waiting for this email. Answer one, or wait a few minutes.")
            tries.append(_now())
            u = self.by_email(e)
            real = u if u and not u.get("locked") else None
            aid = secrets.token_urlsafe(24)   # 192 bits: the only thing that lets the new device collect its sign-in
            a = {"id": aid, "email": e, "user": real["id"] if real else None, "code": f"{secrets.randbelow(10000):04d}",
                 "created": _now(), "ip": ip, "agent": agent, "remember": bool(remember), "state": "waiting", "wrong": 0}
            self.asks[aid] = a
        device = describe_agent(agent)
        if real:
            self.log("signin-ask", f"{real['name']} asked to sign in on {device}, waiting for approval", user=real["id"], ip=ip)
        elif u:
            self.log("signin-failed", f"{u['name']} asked to sign in on {device} to a locked account", user=u["id"], ip=ip, bad=True)
        else:
            self.log("signin-ask", f"sign-in request for {e[:60]} on {device}, which isn't an account", ip=ip, bad=True)
        return {"ask": aid, "code": a["code"], "expires": ASK_LIFE}

    def _prune_asks(self):
        """Forget requests older than 5 minutes (the history says when a real one ran out unanswered)."""
        cut = _now() - ASK_LIFE
        with self.lock:
            old = [a for a in self.asks.values() if a["created"] < cut]
            for a in old:
                del self.asks[a["id"]]
        for a in old:
            if a["user"] and a["state"] in ("waiting", "approved"):
                u = self.get(a["user"]) or {"name": a["user"]}
                self.log("signin-ask-expired", f"{u['name']}'s sign-in request on {describe_agent(a['agent'])} ran out "
                         + ("before the device collected it" if a["state"] == "approved" else "unanswered"), user=a["user"], ip=a["ip"])

    def asks_for(self, uid):
        """The requests waiting for this person to approve, oldest first (never anyone else's)."""
        with self.lock:
            self._prune_asks()
            mine = sorted((a for a in self.asks.values() if a["user"] == uid and a["state"] == "waiting"), key=lambda a: a["created"])
            return [{"id": a["id"], "device": describe_agent(a["agent"]), "ip": a["ip"], "at": a["created"], "code": a["code"]} for a in mine]

    def _mine(self, ask_id, uid):
        """A waiting request of this person's, or ValueError (the same words whether it never existed, ended, or is
        someone else's: only its own account can answer it, not even the admin for someone else)."""
        a = self.asks.get(str(ask_id or ""))
        if not a or not uid or a["user"] != uid or a["state"] != "waiting" or a["created"] < _now() - ASK_LIFE:
            raise ValueError("That sign-in request has ended. Ask again on the new device.")
        return a

    def approve_ask(self, ask_id, code, uid, agent="", ip=None):
        """The person, signed in elsewhere, says yes: the code they confirm must be the one the new device shows."""
        with self.lock:
            self._prune_asks()
            a = self._mine(ask_id, uid)
            if not hmac.compare_digest(str(code or "").strip(), a["code"]):
                a["wrong"] += 1
                if a["wrong"] >= ASK_WRONG:
                    a["state"] = "denied"
                bad = a["state"] == "denied"
            else:
                bad = None
                a.update(state="approved", by=describe_agent(agent), approved=_now())
        u = self.get(uid) or {"name": uid}
        if bad is not None:
            self.log("signin-denied", f"wrong code given to approve {u['name']}'s sign-in on {describe_agent(a['agent'])}"
                     + (" · request turned down" if bad else ""), user=uid, ip=ip, bad=True)
            raise ValueError("That code doesn't match the one on the new device." + (" The request has been turned down." if bad else ""))
        self.log("signin-approved", f"{u['name']} approved a sign-in on {describe_agent(a['agent'])} from {a['by']}", user=uid, ip=ip)
        return True

    def deny_ask(self, ask_id, uid, agent="", ip=None):
        with self.lock:
            self._prune_asks()
            a = self._mine(ask_id, uid)
            a["state"] = "denied"
        u = self.get(uid) or {"name": uid}
        self.log("signin-denied", f"{u['name']} turned down a sign-in on {describe_agent(a['agent'])} from {describe_agent(agent)}",
                 user=uid, ip=a["ip"], bad=True)
        return True

    def cancel_ask(self, ask_id):
        """The new device gave up waiting (its Cancel button): the request stops showing on the person's dashboard."""
        with self.lock:
            a = self.asks.pop(str(ask_id or ""), None)
        if a and a["user"] and a["state"] == "waiting":
            self.log("signin-ask", f"sign-in request on {describe_agent(a['agent'])} was cancelled on that device", user=a["user"], ip=a["ip"])
        return bool(a)

    def ask_state(self, ask_id, ip, agent=""):
        """The new device looking: (state, token, user, remember). Once approved, the first look gets a new session
        (token and user), and the request is gone: a second look finds nothing ("expired")."""
        with self.lock:
            self._prune_asks()
            a = self.asks.get(str(ask_id or ""))
            if not a:
                return "expired", None, None, False
            if a["state"] != "approved":
                return a["state"], None, None, False
            del self.asks[a["id"]]   # redeemed once only
            u = self.get(a["user"])
            if not u or u.get("locked"):
                locked = True
            else:
                locked = False
                token = self._start_session(u["id"], ip, agent or a["agent"], a["remember"])
        if locked:
            self.log("signin-failed", f"an approved sign-in on {describe_agent(a['agent'])} was refused: the account is locked or gone",
                     user=a["user"], ip=ip, bad=True)
            return "denied", None, None, False
        self.log("signin", f"{u['name']} signed in by approval from {a['by']} · {describe_agent(agent or a['agent'])}", user=u["id"], ip=ip)
        return "approved", token, self.get(u["id"]), a["remember"]

    def _untry(self, keys, stamp):
        """Take back the wrong try counted for a sign-in that turned out right (or never got checked)."""
        with self.lock:
            for key in keys:
                if stamp in self.fails.get(key, []):
                    self.fails[key].remove(stamp)

    @staticmethod
    def _key(token):
        return hashlib.sha256(str(token).encode()).hexdigest()

    def _prune(self):
        t = _now()
        for k in [k for k, s in self._sessions.items() if self._expired(s, t)]:
            del self._sessions[k]

    def app_key(self, uid, ip=None, agent=""):
        """A key for the Android app's own screen ("This device"), handed over by the signed-in dashboard so nobody
        signs in twice. It only opens that screen's /api/device/ answers (session(key, app=True)), never the dashboard,
        and ends like any session when the person signs out everywhere or changes their password."""
        token = "rca_" + secrets.token_urlsafe(32)
        with self.lock:
            mine = sorted((s["created"], k) for k, s in self._sessions.items() if s["user"] == uid and s.get("app"))
            for _, k in mine[:max(0, len(mine) - APP_KEEP + 1)]:
                del self._sessions[k]
            self._sessions[self._key(token)] = {"user": uid, "created": _now(), "used": _now(), "ip": ip, "agent": str(agent)[:160], "app": True}
            self._prune()
            self._save_sessions()
        return token

    @staticmethod
    def _expired(s, t):
        """A remembered session lasts 30 days; any other ends after 12 hours unused (or 14 days at most). An app key
        lasts while it's used at least every 90 days."""
        if s.get("app"):
            return t - s["used"] > APP_IDLE_DAYS * 86400
        if s.get("remember"):
            return t - s["created"] > REMEMBER_DAYS * 86400
        return t - s["created"] > SESSION_DAYS * 86400 or t - s["used"] > SESSION_IDLE

    def session(self, token, app=False):
        """The signed-in person for a session cookie (or with app=True, an app key: see app_key), or None. Using a
        session keeps it alive (up to 14 days)."""
        if not token:
            return None
        with self.lock:
            s = self._sessions.get(self._key(token))
            if not s or bool(s.get("app")) != app:   # an app key is never a cookie, and a cookie never an app key
                return None
            t = _now()
            if self._expired(s, t):
                del self._sessions[self._key(token)]
                self._save_sessions()
                return None
            u = self.get(s["user"])
            if not u or u.get("locked"):
                return None
            if t - s["used"] > 60:   # write at most once a minute per session
                s["used"] = t
                self._save_sessions()
            return u

    def sign_out(self, token):
        with self.lock:
            s = self._sessions.pop(self._key(token), None)
            if s:
                self._save_sessions()
        return bool(s)

    def end_sessions(self, uid, keep=None):
        with self.lock:
            keep_key = self._key(keep) if keep else None
            for k in [k for k, s in self._sessions.items() if s["user"] == uid and k != keep_key]:
                del self._sessions[k]
            self._save_sessions()

    def signed_in_now(self, uid):
        t = _now()
        with self.lock:
            return any(s["user"] == uid and t - s["used"] < 15 * 60 for s in self._sessions.values())


def describe_agent(agent):
    """"Chrome on Windows" from a browser's User-Agent, for the history."""
    a = str(agent or "")
    browser = next((n for k, n in (("Edg/", "Edge"), ("SamsungBrowser", "Samsung Internet"), ("Firefox/", "Firefox"),
                                   ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in a), "a browser")
    system = next((n for k, n in (("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                                  ("Mac OS", "Mac"), ("Linux", "Linux")) if k in a), "")
    return browser + (" on " + system if system else "")

"""The dashboard's log and its list of problems.

The dashboard runs under pythonw, which throws away anything printed, so until now nothing it noticed going wrong was
kept anywhere. setup() gives it a log file (data/logs/dashboard.log, kept to a few MB): everything printed goes there,
and so does the full traceback of anything that crashes, in any thread.

The log is for digging in. What people actually see is the problems list: one line per thing that's wrong, in plain
words ("Couldn't copy Mario Kart 8 to your PC: the hub refused the login"), with the technical detail kept beside
it for whoever fixes it. A problem that keeps happening is one entry with a count, not a hundred. And a problem that
clears up (the device came back, the copy worked on the next try) is taken off the list by itself: the list is what's
wrong now, not everything that ever was.
"""
import errno
import json
import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
import traceback

log = logging.getLogger("retrocloud")
_LOCK = threading.Lock()
_FILE = None          # data/problems.json
_PROBLEMS = {}        # key -> problem
KEEP = 200            # the most kept (the oldest cleared ones go first)
CLEARED_FOR = 3 * 86400   # a fixed problem stays visible (greyed) this long, so you can see it came and went


class _Stream:
    """sys.stdout / sys.stderr for pythonw: each line printed goes to the log."""

    def __init__(self, level):
        self.level, self.buf = level, ""

    def write(self, s):
        self.buf += str(s)
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                log.log(self.level, line.rstrip())
        return len(s)

    def flush(self):
        if self.buf.strip():
            log.log(self.level, self.buf.rstrip())
        self.buf = ""


def setup(data_dir):
    """The log file and the problems list, once at start-up."""
    global _FILE
    logs = os.path.join(data_dir, "logs")
    os.makedirs(logs, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(os.path.join(logs, "dashboard.log"), maxBytes=5 * 2 ** 20, backupCount=5,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    sys.stdout, sys.stderr = _Stream(logging.INFO), _Stream(logging.ERROR)

    def crashed(kind, value, tb):
        log.error("CRASH: %s", "".join(traceback.format_exception(kind, value, tb)).rstrip())
        report("crash", "The dashboard hit an error it didn't expect", detail=f"{kind.__name__}: {value}", level="error")
    sys.excepthook = crashed
    threading.excepthook = lambda a: crashed(a.exc_type, a.exc_value, a.exc_traceback) if a.exc_type is not SystemExit else None
    _FILE = os.path.join(data_dir, "problems.json")
    try:
        with open(_FILE, encoding="utf-8") as f:
            for p in json.load(f).get("problems", []):
                _PROBLEMS[p["key"]] = p
    except (OSError, ValueError, KeyError):
        pass
    log.info("---- dashboard starting ----")


def log_path():
    for h in log.handlers:
        if isinstance(h, logging.handlers.RotatingFileHandler):
            return h.baseFilename
    return None


def _save():
    if not _FILE:
        return
    keep = sorted(_PROBLEMS.values(), key=lambda p: (p.get("cleared") is None, p["last"]), reverse=True)[:KEEP]
    tmp = _FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"problems": keep}, f, indent=1)
            f.flush()
            os.fsync(f.fileno())   # in full on disk before it takes the file's place: a power cut can't leave it damaged
        os.replace(tmp, _FILE)
    except OSError:
        pass


def report(key, message, detail=None, area=None, owner=None, device=None, level="warning", hint=None, action=None):
    """Something's wrong. `key` identifies the problem (the same key again is the same problem, counted); `message` is
    what anyone can read; `detail` the technical part (an exception, a command's output); `hint` what to do about it;
    `owner` whose it is (they see it too; the admin sees everything); `action` a button that fixes it
    ({"label", "post": the request it makes, "admin": only the admin sees it})."""
    now = time.time()
    with _LOCK:
        p = _PROBLEMS.get(key)
        new = p is None or p.get("cleared") is not None
        if new:
            p = {"key": key, "first": now, "count": 0}
            _PROBLEMS[key] = p
        p.update(message=message, detail=(str(detail)[-2000:] if detail else None), area=area or key.split(":", 1)[0],
                 owner=owner, device=device, level=level, hint=hint, action=action, last=now, cleared=None)
        p["count"] += 1
        _save()
    if new or p["count"] in (10, 100, 1000):   # the log gets the first, and then now and then, not every repeat
        log.log(logging.ERROR if level == "error" else logging.WARNING, "%s%s%s", message,
                f" | {detail}" if detail else "", f" (x{p['count']})" if p["count"] > 1 else "")


def clear(key, note=None):
    """It's working again: off the list (shown as fixed for a while)."""
    with _LOCK:
        p = _PROBLEMS.get(key)
        if not p or p.get("cleared") is not None:
            return
        p["cleared"] = time.time()
        _save()
    log.info("fixed: %s%s", p["message"], f" ({note})" if note else "")


def open_keys():
    """The keys of every problem still open."""
    with _LOCK:
        return [k for k, p in _PROBLEMS.items() if p.get("cleared") is None]


def clear_prefix(prefix, keep=()):
    """Clear every open problem whose key starts with `prefix`, apart from those in `keep` (still wrong)."""
    with _LOCK:
        keys = [k for k, p in _PROBLEMS.items() if k.startswith(prefix) and k not in keep and p.get("cleared") is None]
    for k in keys:
        clear(k)


def dismiss(keys=None):
    """Someone's seen it: gone from the list (it comes back if it happens again)."""
    with _LOCK:
        for k in list(_PROBLEMS) if keys is None else keys:
            _PROBLEMS.pop(k, None)
        _save()


def listing(owner=None, admin=False):
    """What one person sees: open problems first, newest first; fixed ones fade out after a few days."""
    now = time.time()
    with _LOCK:
        for k in [k for k, p in _PROBLEMS.items() if p.get("cleared") and now - p["cleared"] > CLEARED_FOR]:
            _PROBLEMS.pop(k)
        out = [dict(p) for p in _PROBLEMS.values() if admin or (owner and p.get("owner") == owner)]
    out.sort(key=lambda p: (p.get("cleared") is None, p["last"]), reverse=True)
    if not admin:
        for p in out:
            p.pop("detail", None) if p.get("area") == "crash" else None
    return out


def explain(e, what="it", where=None):
    """An exception as something anyone can follow: what went wrong, in words, for `what` (the thing being done) on
    `where` (a device or place). The technical text goes in the problem's detail, not here."""
    w = f" on the {where}" if where else ""
    win = getattr(e, "winerror", None)
    no = getattr(e, "errno", None)
    text = str(e)
    low = text.lower()
    if isinstance(e, subprocess.TimeoutExpired) or "timed out" in low or isinstance(e, TimeoutError):
        return f"{what}: it took too long and was stopped{w} (asleep, off the network, or very slow)"
    if isinstance(e, PermissionError) or no == errno.EACCES or win in (5, 1326, 86) or "access is denied" in low or "permission denied" in low:
        return f"{what}: access was refused{w} (a login or a file that's locked or in use)"
    if no == errno.ENOSPC or win in (39, 112) or "no space" in low or "not enough space" in low or "disk full" in low:
        return f"{what}: there isn't enough free space{w}"
    if isinstance(e, FileNotFoundError) or win in (2, 3) or "no such file" in low or "cannot find" in low:
        return f"{what}: a file or folder it needed wasn't there{w}"
    if win in (53, 64, 67, 121, 1231) or "network path" in low or "network name" in low or "unreachable" in low:
        return f"{what}: the network location couldn't be reached{w} (is the hub / device on?)"
    if "connection refused" in low or "connection reset" in low or "could not resolve" in low or "connect to host" in low:
        return f"{what}: couldn't connect{w} (is it on, and on the network?)"
    if "wrong size" in low:
        return f"{what}: the copy came out a different size to the original, so it was thrown away (it'll try again)"
    if isinstance(e, KeyError):
        return f"{what}: something it needed ({text.strip(chr(39))}) was missing - a setting or a record that's gone"
    if isinstance(e, ValueError):
        return f"{what}: {text}"
    return f"{what}: {text[:200] or type(e).__name__}"


def technical(e):
    """The detail kept with a problem: the exception and where it happened."""
    tb = traceback.extract_tb(e.__traceback__)[-3:] if e.__traceback__ else []
    at = " <- ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(tb))
    return f"{type(e).__name__}: {e}" + (f"  [at {at}]" if at else "")


def guarded(name, fn, restart_after=30):
    """A background worker that can't die silently: if it crashes, that's logged and reported, and it's started again."""
    def run():
        while True:
            try:
                fn()
                return
            except Exception as e:
                log.error("worker %s crashed:\n%s", name, traceback.format_exc().rstrip())
                report(f"worker:{name}", f"The dashboard's {name} stopped with an error and is being restarted",
                       detail=technical(e), level="error",
                       hint="If this keeps coming back, send the admin the log (Problems -> Download the log).")
                time.sleep(restart_after)
    return run

"""Loaded into every Python process tests/run_all.py starts (it puts this folder on PYTHONPATH), so a test can only
touch its own sandbox:

  * writing to an installed hub (C:\\RetroCloud, and the saves, games and toolbox folders its setup wizard chose, read
    from C:\\RetroCloud\\dashboard\\data\\hub-config.json), anything in RC_GUARD_PROTECT (;-separated), or this repo's
    own data and bridge folders is refused
  * network connections to anything but this machine are refused, and so is the real Syncthing GUI port (8384)
  * commands that reach other machines or change scheduled tasks (ssh, scp, adb, schtasks, net use, Stop-Process,
    Start-ScheduledTask, taskkill, steam.exe) are refused

Every refusal is also appended to RC_GUARD_LOG, so the runner reports it even when the test catches the error. A
process that is meant to have no internet (RC_GUARD_OFFLINE=1: test_api's whole dashboard copy, whose background work
looks for box art online) has its outside connections refused the same way, but not reported: that's its sandbox.

With RC_COVERAGE_DIR set, it also records which of the repo's functions ran (sys.monitoring, Python 3.12+), for the
runner's "never tested" list.
"""
import atexit
import builtins
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading

_REPO = os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
_LOG = os.environ.get("RC_GUARD_LOG")
_open = builtins.open


def _norm(p):
    try:
        p = os.fspath(p)
    except TypeError:
        return ""
    if isinstance(p, bytes):
        p = p.decode("utf-8", "replace")
    if isinstance(p, int):
        return ""
    if not re.match(r"^([A-Za-z]:|[\\/]{2})", p):
        p = os.path.abspath(p)
    return p.replace("\\", "/").lower()


def _installed_hub():
    """The folders an installed hub on this PC keeps things in (its wizard's answers): never written by a test."""
    try:
        with _open(os.path.join("C:\\RetroCloud", "dashboard", "data", "hub-config.json"), encoding="utf-8-sig") as f:
            c = json.load(f)
    except (OSError, ValueError):
        return []
    return [p for p in (c.get("nasRoot"), (c.get("library") or {}).get("root"), (c.get("toolbox") or {}).get("root")) if p]


_PROTECTED = [x for x in [_norm(p) for p in ["c:/retrocloud"] + _installed_hub() + [p for p in os.environ.get("RC_GUARD_PROTECT", "").split(";") if p]] if x] + [
    _norm(os.path.join(_REPO, "dashboard", "data")), _norm(os.path.join(_REPO, "dashboard", "romdb")),
    _norm(os.path.join(_REPO, "bridges"))]


def _refuse(what, quiet=False):
    if _LOG and not quiet:
        try:
            with _open(_LOG, "a", encoding="utf-8") as f:
                f.write(f"{os.path.basename(sys.argv[0] or '?')}: {what}\n")
        except OSError:
            pass
    raise PermissionError(f"test sandbox: refused {what}")


def _check_write(p, why):
    n = _norm(p)
    if n and any(n == x or n.startswith(x.rstrip("/") + "/") for x in _PROTECTED):
        _refuse(f"{why} {os.fspath(p)}")


def _guarded_open(file, mode="r", *a, **k):
    if isinstance(mode, str) and any(c in mode for c in "wax+"):
        _check_write(file, "writing")
    return _open(file, mode, *a, **k)


builtins.open = _guarded_open
io.open = _guarded_open

_os_open = os.open


def _guarded_os_open(path, flags, *a, **k):
    if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC):
        _check_write(path, "writing")
    return _os_open(path, flags, *a, **k)


os.open = _guarded_os_open


def _wrap(mod, name, why, which=(0,)):
    """Check the arguments at these positions (the paths that get changed) before the real call."""
    real = getattr(mod, name)

    def guarded(*a, **k):
        for i in which:
            if i < len(a):
                _check_write(a[i], why)
        return real(*a, **k)
    guarded.__wrapped__ = real
    setattr(mod, name, guarded)


for _name in ("makedirs", "mkdir", "remove", "unlink", "rmdir", "utime", "truncate"):
    _wrap(os, _name, _name)
for _name in ("rename", "replace"):
    _wrap(os, _name, _name, which=(0, 1))   # the old name goes too
_wrap(shutil, "rmtree", "deleting")
_wrap(shutil, "move", "moving", which=(0, 1))
for _name in ("copyfile", "copy", "copy2", "copytree"):
    _wrap(shutil, _name, _name + " into", which=(1,))   # copying out of a protected folder only reads it


# ---- network: this machine only, and never the real Syncthing
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_LOCAL = ("127.0.0.1", "::1", "localhost", "0.0.0.0")


def _check_addr(addr):
    if isinstance(addr, tuple) and len(addr) >= 2:
        host, port = str(addr[0]).lower(), addr[1]
        if host not in _LOCAL or port == 8384:
            _refuse(f"connecting to {host}:{port}", quiet=host not in _LOCAL and os.environ.get("RC_GUARD_OFFLINE") == "1")


def _guarded_connect(self, addr):
    _check_addr(addr)
    return _connect(self, addr)


def _guarded_connect_ex(self, addr):
    _check_addr(addr)
    return _connect_ex(self, addr)


socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex

# ---- commands that reach other machines or change the system
_DENY = re.compile(r"(^|[\s\\/\"'])(ssh|scp|adb|schtasks|taskkill|steam)(\.exe)?([\s\"']|$)"
                   r"|net\s+use|stop-process|start-scheduledtask|register-scheduledtask", re.I)
_Popen_init = subprocess.Popen.__init__


_SSH_HERE = re.compile(r"(^|[\s\\/\"'])(ssh|scp)(\.exe)?\s.*@(127\.0\.0\.1|localhost)[\s:]", re.I)


def _guarded_popen(self, args, *a, **k):
    text = args if isinstance(args, str) else " ".join(map(str, args)) if isinstance(args, (list, tuple)) else str(args)
    hits = {m.group(2).lower() if m.group(2) else m.group(0).lower() for m in _DENY.finditer(text)}
    if hits and not (hits <= {"ssh", "scp"} and _SSH_HERE.search(text + " ")):   # ssh to this machine only is fine
        _refuse(f"running {text[:200]}")
    return _Popen_init(self, args, *a, **k)


subprocess.Popen.__init__ = _guarded_popen


# ---- which repo functions ran
_COV = os.environ.get("RC_COVERAGE_DIR")
_RUN = os.urandom(4).hex()   # this process's own name for its coverage file
if _COV and hasattr(sys, "monitoring"):
    _mon = sys.monitoring
    _seen, _lock = set(), threading.Lock()
    # the repo itself (wherever it was cloned, whatever its folder is called), and the sandbox copies tests make of it
    # (test_api runs a copy of the dashboard in an rc-api-* folder)
    _MARK = re.compile(re.escape(_REPO) + r"[\\/]|[\\/]rc-api-[^\\/]+[\\/]", re.I)

    _dirty = [False]

    def _on_start(code, offset):
        f = os.path.normcase(code.co_filename)
        if _MARK.search(f) and "_guard" not in f and not os.path.basename(f).startswith("test"):
            with _lock:
                _seen.add((os.path.basename(f), code.co_qualname))
                _dirty[0] = True
        return _mon.DISABLE

    _write = threading.Lock()

    def _dump():
        # one write at a time, the list taken inside it: the background writer and the one at exit overlapped, and the
        # one that started first could finish last, putting back an older, shorter list (what ran last went uncounted)
        with _write:
            _dump_now()

    def _dump_now():
        with _lock:
            rows = sorted(_seen)
            _dirty[0] = False
        try:
            # pid plus a random part: Windows reuses process ids, and a later suite must never overwrite this one's record.
            # Written aside and swapped in whole: a process stopped mid-write (test_api's dashboard copy) would otherwise
            # leave half a file, and everything it ran would go uncounted.
            path = os.path.join(_COV, f"{os.getpid()}-{_RUN}.json")
            with _open(path + ".part", "w", encoding="utf-8") as fh:
                json.dump(rows, fh)
            os.replace(path + ".part", path)
        except OSError:
            pass

    def _every():   # a process the test stops (the dashboard copy) never runs atexit: write soon after each new one
        import time
        while True:
            time.sleep(0.2)
            if _dirty[0]:
                _dump()

    try:
        _mon.use_tool_id(_mon.COVERAGE_ID, "retro-cloud-tests")
        _mon.register_callback(_mon.COVERAGE_ID, _mon.events.PY_START, _on_start)
        _mon.set_events(_mon.COVERAGE_ID, _mon.events.PY_START)
        atexit.register(_dump)
        threading.Thread(target=_every, daemon=True).start()
    except ValueError:   # the id is taken (a debugger): no coverage, the tests still run
        pass

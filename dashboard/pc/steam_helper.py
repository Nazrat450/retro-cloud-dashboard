"""Retro Cloud's Steam helper, on someone else's PC: adds the games they pick on the dashboard to their Steam.

Set up by the "Retro Cloud Steam" setup the dashboard gives them (which writes config.json beside the app folder and
starts this at login with the portable Python it fetched). Nothing reaches into the PC: the dashboard puts a request,
and the SteamGridDB art it found, in a hidden folder inside their Retro Cloud ROMs folder, which Syncthing carries
here; this picks it up, adds or removes the shortcut (steam_add.py, as on your PC) and writes the result back
the same way.

What a request can't do: it only ever starts a game that's inside their Retro Cloud ROMs folder, with an emulator they
typed into the setup on this PC (config.json, never synced), and only real image files become Steam art.

    pythonw steam_helper.py            keep watching (started at login)
    pythonw steam_helper.py --once     one pass, then stop
"""
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)              # the portable Python only looks in its own folder
sys.path.insert(0, os.path.join(HERE, "vendor"))
import steam_add   # noqa: E402

VERSION = 2   # 2: tells the dashboard what each request is waiting for, and the last thing that went wrong
HOME = os.path.dirname(HERE)          # %LOCALAPPDATA%\RetroCloudSteam (config.json, the log); the app is in app\
CONFIG = os.path.join(HOME, "config.json")
LOG = os.path.join(HOME, "helper.log")
LAST = {}                             # the status last written, so it's only rewritten when something changed
BOX = ".retrocloud-steam"             # inside the ROMs folder: requests\ from the dashboard, results\ back to it
IMAGES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"RIFF", b"\x00\x00\x01\x00")   # PNG, JPEG, WebP, ICO
MAX_ART = 15 * 1024 * 1024


def log(msg):
    try:
        old = open(LOG, encoding="utf-8").read().splitlines()[-499:] if os.path.exists(LOG) else []
        with open(LOG, "w", encoding="utf-8") as f:
            f.write("\n".join(old + [time.strftime("%Y-%m-%d %H:%M:%S ") + msg]) + "\n")
    except OSError:
        pass


def load_config(path=None):
    with open(path or CONFIG, encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(path + ".tmp", path)


def inside(root, rel):
    """rel (like /GBA/Game.gba) as a path inside root, or ValueError: nothing outside the ROMs folder."""
    root = os.path.normpath(root)
    p = os.path.normpath(os.path.join(root, *str(rel).replace("\\", "/").strip("/").split("/")))
    if not p.lower().startswith(root.rstrip("\\/").lower() + os.sep) or p.lower() == root.lower():
        raise ValueError("That game isn't inside your Retro Cloud ROMs folder")
    return p


def image_ext(path):
    """".png", ".jpg", ".webp" or ".ico" from what the file really is (never its name), or None for anything else."""
    try:
        if os.path.getsize(path) > MAX_ART:
            return None
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return None
    for magic, ext in zip(IMAGES, (".png", ".jpg", ".webp", ".ico")):
        if head.startswith(magic) and (ext != ".webp" or head[8:12] == b"WEBP"):
            return ext
    return None


def is_image(path):
    return image_ext(path) is not None


WAITING = {}                          # request id -> when it was first seen waiting for its game or art to arrive
WAITING_FOR = {}                      # request id -> {"for": "rom"|"art", "name"}, reported in status.json
LAST_ERROR = {}                       # the last request that went wrong: {"at", "name", "error"}
WAIT_ROM = 6 * 3600                   # a game sent with "add to Steam" can take a while to download
WAIT_ART = 10 * 60                    # art that hasn't arrived by then isn't coming: added without it


def handle(cfg, req, reqdir, patient=True):
    """One request from the dashboard: {"id", "action": "add"|"remove", "rom": "/GBA/Game.gba", "system", "folder",
    "name", "art": {kind: file name beside the request}} -> steam_add's result, or {"wait": ...} while the game or its
    art is still on its way (Syncthing carries the small request first)."""
    system = str(req.get("system") or "")
    emu = (cfg.get("emulators") or {}).get(system)
    action = "remove" if req.get("action") == "remove" else "add"
    rom = inside(cfg["roms"], req.get("rom") or "")
    folder = inside(cfg["roms"], req.get("folder") or "")
    if action == "add":
        if not emu or not emu.get("exe"):
            return {"ok": False, "error": "No emulator is set up for these games on this PC yet: run the Retro Cloud Steam setup "
                                          "again and fill in that console."}
        if not os.path.isfile(rom):
            if patient:
                return {"wait": "rom"}
            return {"ok": False, "error": "The game didn't arrive in your Retro Cloud ROMs folder (it's been 6 hours)"}
        missing = [fn for fn in (req.get("art") or {}).values() if not os.path.exists(os.path.join(reqdir, os.path.basename(str(fn))))]
        if missing and patient is not False and patient != "rom":
            return {"wait": "art"}
        if not os.path.isfile(emu["exe"]):
            return {"ok": False, "error": f"The emulator set up for this console isn't there any more ({emu['exe']}): run the setup again"}
    art = {}
    for kind, fn in (req.get("art") or {}).items():
        src = os.path.join(reqdir, os.path.basename(str(fn)))
        ext = image_ext(src)
        if kind in steam_add.ART_NAMES and ext:
            if os.path.splitext(src)[1].lower() != ext:   # Steam's copy is named by what it really is
                fixed = os.path.join(reqdir, f"{os.path.basename(str(req.get('id')))}-{kind}{ext}")
                os.replace(src, fixed)
                src = fixed
            art[kind] = src
    job = {"action": action, "rom": rom, "folder": folder, "name": str(req.get("name") or os.path.basename(rom))[:100],
           "art": art, "steam": cfg.get("steam"), "user": cfg.get("user"), "dryRun": bool(cfg.get("dryRun")),
           "forceTemplate": True}   # always the emulator chosen on this PC, never one copied from other shortcuts
    if emu and emu.get("exe"):
        job["template"] = {"exe": '"' + emu["exe"] + '"', "startDir": os.path.dirname(emu["exe"]),
                           "launch": emu.get("launch") or '"{rom}"', "tag": emu.get("tag") or ""}
    return steam_add.run(job)


def status(cfg):
    """What the dashboard shows: which consoles are set up here, and which games are in Steam (paths inside the ROMs
    folder, like \\gba\\game.gba, so they match the dashboard's)."""
    root = os.path.normpath(cfg["roms"]).lower() + "\\"
    try:
        shortcuts = steam_add.list_shortcuts({"steam": cfg.get("steam"), "user": cfg.get("user")})
        error = None
    except Exception as e:   # Steam not set up yet, or its file can't be read just now
        shortcuts, error = [], f"{type(e).__name__}: {e}"
    mine = []
    for s in shortcuts:
        roms = ["\\" + r[len(root):] for r in (x.replace("/", "\\") for x in s["roms"]) if r.startswith(root)]
        if roms:
            mine.append(dict(s, roms=roms))
    return {"version": VERSION, "at": time.time(), "device": cfg.get("device"), "error": error,
            "systems": sorted(k for k, v in (cfg.get("emulators") or {}).items() if v and v.get("exe")), "shortcuts": mine,
            "waiting": [dict(w, id=rid, since=WAITING.get(rid)) for rid, w in WAITING_FOR.items()],
            "lastError": LAST_ERROR or None}


def one_pass(cfg):
    """Every request waiting, then a fresh status. Returns how many requests were handled."""
    box = os.path.join(cfg["roms"], BOX)
    reqdir, resdir = os.path.join(box, "requests"), os.path.join(box, "results")
    done = 0
    for fn in sorted(os.listdir(reqdir)) if os.path.isdir(reqdir) else []:
        if not fn.endswith(".json"):
            continue
        path = os.path.join(reqdir, fn)
        try:
            req = load_config(path)
        except (OSError, ValueError):
            continue   # still arriving
        rid = os.path.basename(str(req.get("id") or fn[:-5]))
        busy = os.path.join(HOME, "busy")
        try:
            open(busy, "w").close()   # the setup waits for this to go before it restarts the helper
        except OSError:
            pass
        try:
            waited = time.time() - WAITING.get(rid, time.time())
            res = handle(cfg, req, reqdir, patient=True if waited < WAIT_ART else "rom" if waited < WAIT_ROM else False)
        except Exception as e:   # reported on the dashboard rather than lost
            res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            log(traceback.format_exc())
        finally:
            try:
                os.remove(busy)
            except OSError:
                pass
        if res.get("wait"):   # still arriving: left for the next pass
            WAITING.setdefault(rid, time.time())
            if WAITING_FOR.get(rid, {}).get("for") != res["wait"]:
                log(f"waiting for the {'game file' if res['wait'] == 'rom' else res['wait']} before adding {req.get('name')}")
                WAITING_FOR[rid] = {"for": res["wait"], "name": str(req.get("name") or "")[:100]}
            continue
        WAITING.pop(rid, None)
        WAITING_FOR.pop(rid, None)
        if not res.get("ok"):
            LAST_ERROR.update(at=time.time(), name=str(req.get("name") or "")[:100], error=str(res.get("error"))[:300])
        write_json(os.path.join(resdir, os.path.basename(str(req.get("id") or fn[:-5])) + ".json"), res)
        log(f"{req.get('action') or 'add'} {req.get('name')}: {res}")
        leftovers = [path] + [os.path.join(reqdir, os.path.basename(str(a))) for a in (req.get("art") or {}).values()]
        leftovers += [os.path.join(reqdir, x) for x in os.listdir(reqdir) if x.startswith(rid + "-")]
        for f in leftovers:
            try:
                os.remove(f)
            except OSError:
                pass
        done += 1
    for fn in os.listdir(reqdir) if os.path.isdir(reqdir) else []:   # art that turned up after its request was done
        p = os.path.join(reqdir, fn)
        try:
            if not fn.endswith(".json") and time.time() - os.path.getmtime(p) > 86400:
                os.remove(p)
        except OSError:
            pass
    st = status(cfg)
    same = {k: v for k, v in st.items() if k != "at"} == LAST.get("status")
    if not same or done or time.time() - LAST.get("written", 0) > 600:   # not every 5 s: Syncthing carries each write
        write_json(os.path.join(resdir, "status.json"), st)
        LAST.update(status={k: v for k, v in st.items() if k != "at"}, written=time.time())
    return done


def single(path):
    """Only one helper at a time (the setup starts a fresh one; the login one may still be running): None if taken."""
    import msvcrt
    f = open(path, "a+")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    return f


def main(argv):
    once = "--once" in argv
    lock = single(os.path.join(HOME, "helper.lock"))
    if lock is None:
        return
    log(f"started (version {VERSION})")
    while True:
        try:
            one_pass(load_config())
        except Exception as e:   # a missing ROMs folder or config: keep trying, it may come back
            log(traceback.format_exc())
            LAST_ERROR.update(at=time.time(), name="", error=f"{type(e).__name__}: {e}"[:300])
        if once:
            return
        time.sleep(5)


if __name__ == "__main__":
    main(sys.argv[1:])

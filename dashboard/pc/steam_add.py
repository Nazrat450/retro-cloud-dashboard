"""Add a ROM to Steam on your PC as a non-Steam shortcut, set up the way that console's other games already are.

Run by the "RetroCloud Steam Shortcut" task in the signed-in user's session (Steam has to be closed while its
shortcut file changes, and reopened on the desktop afterwards), with a job file from the dashboard:

    python steam_add.py <job.json>        add (or, with "action": "remove", remove) a shortcut
    python steam_add.py --list            print the shortcuts as JSON (read-only; Steam can stay open)

job: {"rom": "D:\\Games\\Nintendo DS\\Game.nds", "folder": "D:\\Games\\Nintendo DS", "name": "Game", "art": {"poster": path, ...},
      "result": path, "dryRun": false, "steam": optional Steam folder, "user": optional userdata id}
The result file gets {"ok", "added" | "already", "appName", "collection", "error"}.

Nothing is guessed: the emulator, its options and the collection are copied from the shortcuts this console's games
already have in Steam (the most common pattern, with the ROM path swapped). With no such shortcut it stops and says so.
"""
import binascii
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import time

ART_NAMES = {"capsule": "{id}", "poster": "{id}p", "hero": "{id}_hero", "logo": "{id}_logo", "icon": "{id}_icon"}


def norm(p):
    return p.replace("/", "\\").rstrip("\\").lower()


def steam_dir(job):
    return job.get("steam") or r"C:\Program Files (x86)\Steam"


def user_dir(job):
    root = os.path.join(steam_dir(job), "userdata")
    if job.get("user"):
        return os.path.join(root, str(job["user"]))
    best = max((os.path.join(root, u) for u in os.listdir(root) if os.path.exists(os.path.join(root, u, "config", "shortcuts.vdf"))),
               key=lambda d: os.path.getmtime(os.path.join(d, "config", "shortcuts.vdf")))
    return best


def template(shortcuts, folder):
    """The launch pattern this console's games use: (Exe, StartDir, LaunchOptions) with {rom} for the ROM, and the tag."""
    rx = re.compile(re.escape(norm(folder) + "\\") + r'[^"]+', re.I)
    count = collections.Counter()
    for v in shortcuts.values():
        exe, launch = v.get("Exe", ""), v.get("LaunchOptions", "")
        if rx.search(exe) or rx.search(launch):
            tags = tuple(v.get("tags", {}).values())
            count[(rx.sub("{rom}", exe), v.get("StartDir", ""), rx.sub("{rom}", launch), tags[0] if tags else "")] += 1
    if not count:
        return None
    return count.most_common(1)[0][0]


def new_appid(exe, name, used):
    nonce = 0
    while True:
        crc = binascii.crc32((exe + name + (str(nonce) if nonce else "")).encode("utf-8")) & 0xFFFFFFFF
        top = crc | 0x80000000
        signed = top - 0x100000000
        if signed not in used:
            return signed, top
        nonce += 1


QUIET = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}   # no console window flashing up from pythonw


def steam_running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq steam.exe", "/NH"], capture_output=True, text=True, **QUIET).stdout
    return "steam.exe" in out.lower()


def close_steam(job):
    if not steam_running():
        return False
    subprocess.run([os.path.join(steam_dir(job), "steam.exe"), "-shutdown"], **QUIET)
    for _ in range(90):
        time.sleep(1)
        if not steam_running():
            time.sleep(2)   # let it finish writing its files
            return True
    raise RuntimeError("Steam didn't close within 90 seconds (is a game still running?)")


def open_steam(job):
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen([os.path.join(steam_dir(job), "steam.exe"), "-silent"], creationflags=flags | 0x01000000)   # break away from the task
    except OSError:
        subprocess.Popen([os.path.join(steam_dir(job), "steam.exe"), "-silent"], creationflags=flags)


def add_to_collection(cfg, tag, unsigned_id):
    """Steam's sidebar collections live in cloud-storage-namespace-1.json; a shortcut shows in one only if listed in its
    "added". The console's collection is used if there is one; a deleted one with that name is brought back; else a new
    one is made the way the Steam client makes one ("New Collection")."""
    import base64
    import random
    import string
    if not tag:
        return None
    path = os.path.join(cfg, "cloudstorage", "cloud-storage-namespace-1.json")
    data = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else []
    live = None
    for item in data:
        e = item[1]
        if not e.get("key", "").startswith("user-collections.") or e.get("is_deleted"):
            continue
        try:
            val = json.loads(e.get("value") or "{}")
        except ValueError:
            continue
        if val.get("name") == tag:
            live = (e, val)
            break
    versions = [int(i[1]["version"]) for i in data if str(i[1].get("version", "")).isdigit()]
    if live:
        e, val = live
        added = val.setdefault("added", [])
        if unsigned_id not in added:
            added.append(unsigned_id)
        if "version" in e:
            e["version"] = str(int(e["version"]) + 1)
    else:
        srm = "srm-" + base64.b64encode(tag.encode("utf-8")).decode()   # how Steam ROM Manager named them: bring that back
        e = next((i[1] for i in data if i[1].get("key") == "user-collections." + srm), None)
        cid = srm if e else "uc-" + "".join(random.choice(string.ascii_letters + string.digits) for _ in range(12))
        if not e:
            e = {"key": "user-collections." + cid}
            data.append(["user-collections." + cid, e])
        e.pop("is_deleted", None)
        val = {"id": cid, "name": tag, "added": [unsigned_id], "removed": []}
        e.update(version=str(max(versions, default=0) + 1), conflictResolutionMethod="custom", strMethodId="union-collections")
    e["value"] = json.dumps(val, separators=(",", ":"))
    e["timestamp"] = int(time.time())
    if os.path.exists(path):
        shutil.copy2(path, path + time.strftime(".bak-%Y%m%d-%H%M%S"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return tag


ROM_IN_CMD = re.compile(r'"([A-Za-z]:[\\/][^"]+)"')


def list_shortcuts(job):
    """Every shortcut's id, name and the ROM path(s) in its command line (lower case, backslashes)."""
    import vdf
    vpath = os.path.join(user_dir(job), "config", "shortcuts.vdf")
    if not os.path.isdir(user_dir(job)):
        raise FileNotFoundError("That Steam account isn't on this PC")
    if not os.path.exists(vpath):   # an account with no non-Steam games yet
        return []
    with open(vpath, "rb") as f:
        sc = vdf.binary_load(f)["shortcuts"]
    out = []
    for v in sc.values():
        cmd = v.get("Exe", "") + " " + v.get("LaunchOptions", "")
        roms = [m.lower() for m in ROM_IN_CMD.findall(cmd) if not m.lower().endswith(".exe")]
        if roms:
            out.append({"appid": v.get("appid", 0) & 0xFFFFFFFF, "name": v.get("AppName"), "roms": roms, "tag": next(iter(v.get("tags", {}).values()), None),
                        "exe": v.get("Exe", ""), "launch": v.get("LaunchOptions", "")})
    return out


def remove(job, sc, data, vpath, cfg):
    import vdf
    rom = norm(job["rom"])
    gone = {k: v for k, v in sc.items() if rom in (v.get("Exe", "") + " " + v.get("LaunchOptions", "")).replace("/", "\\").lower()}
    if not gone:
        return {"ok": True, "notThere": True}
    was_running = close_steam(job)
    try:
        shutil.copy2(vpath, vpath + time.strftime(".bak-%Y%m%d-%H%M%S"))
        kept = [v for k, v in sorted(sc.items(), key=lambda kv: int(kv[0])) if k not in gone]
        data["shortcuts"] = {str(i): v for i, v in enumerate(kept)}
        with open(vpath + ".tmp", "wb") as f:
            vdf.binary_dump(data, f)
        os.replace(vpath + ".tmp", vpath)
        ids = [v.get("appid", 0) & 0xFFFFFFFF for v in gone.values()]
        grid = os.path.join(cfg, "grid")
        for fn in os.listdir(grid) if os.path.isdir(grid) else []:
            if any(fn.startswith(str(i) + ".") or fn.startswith(str(i) + "p.") or fn.startswith(f"{i}_") for i in ids):
                os.remove(os.path.join(grid, fn))
        path = os.path.join(cfg, "cloudstorage", "cloud-storage-namespace-1.json")
        if os.path.exists(path):
            cs = json.load(open(path, encoding="utf-8"))
            changed = False
            for item in cs:
                e = item[1]
                if not e.get("key", "").startswith("user-collections.") or not e.get("value"):
                    continue
                try:
                    val = json.loads(e["value"])
                except ValueError:
                    continue
                if any(i in val.get("added", []) for i in ids):
                    val["added"] = [a for a in val["added"] if a not in ids]
                    e["value"] = json.dumps(val, separators=(",", ":"))
                    e["timestamp"] = int(time.time())
                    if "version" in e:
                        e["version"] = str(int(e["version"]) + 1)
                    changed = True
            if changed:
                shutil.copy2(path, path + time.strftime(".bak-%Y%m%d-%H%M%S"))
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(cs, f)
    finally:
        if was_running:
            open_steam(job)
    return {"ok": True, "removed": True, "appName": next(iter(gone.values())).get("AppName")}


def run(job):
    import vdf
    cfg = os.path.join(user_dir(job), "config")
    vpath = os.path.join(cfg, "shortcuts.vdf")
    if not os.path.isdir(user_dir(job)):
        raise FileNotFoundError("That Steam account isn't on this PC")
    if os.path.exists(vpath):
        with open(vpath, "rb") as f:
            data = vdf.binary_load(f)
    else:   # Steam only makes the file with the first non-Steam game
        os.makedirs(cfg, exist_ok=True)
        data = {"shortcuts": {}}
    sc = data["shortcuts"]
    if job.get("action") == "remove":
        return remove(job, sc, data, vpath, cfg)
    rom = job["rom"].replace("/", "\\")
    for v in sc.values():
        if norm(rom) in (v.get("Exe", "") + " " + v.get("LaunchOptions", "")).replace("/", "\\").lower():
            return {"ok": True, "already": True, "appName": v.get("AppName")}
    t = None if job.get("forceTemplate") else template(sc, job["folder"])
    if not t and job.get("template"):   # a console with nothing in Steam yet (or the helper's own choice): the setup given
        tp = job["template"]
        t = (tp["exe"], tp.get("startDir") or os.path.dirname(tp["exe"].strip('"')), tp.get("launch") or '"{rom}"', tp.get("tag") or "")
    if not t:
        return {"ok": False, "error": "None of this console's games are in Steam yet, so there's no emulator setup to copy. "
                                     "Add one by hand once (or with Steam ROM Manager) and the rest can follow."}
    exe, start, launch, tag = t
    exe, launch = exe.replace("{rom}", rom), launch.replace("{rom}", rom)
    name = job["name"]
    signed, unsigned = new_appid(exe, name, {v.get("appid") for v in sc.values()})
    grid = os.path.join(cfg, "grid")
    art = {}
    for kind, src in (job.get("art") or {}).items():
        if kind in ART_NAMES and src and os.path.exists(src):
            art[kind] = os.path.join(grid, ART_NAMES[kind].format(id=unsigned) + os.path.splitext(src)[1].lower())
    entry = {"appid": signed, "AppName": name, "Exe": exe, "StartDir": start, "icon": art.get("icon", ""), "ShortcutPath": "",
             "LaunchOptions": launch, "IsHidden": 0, "AllowDesktopConfig": 1, "AllowOverlay": 1, "OpenVR": 0, "Devkit": 0,
             "DevkitGameID": "", "DevkitOverrideAppID": 0, "LastPlayTime": 0, "FlatpakAppID": "", "sortas": "",
             "tags": {"0": tag} if tag else {}}
    if job.get("dryRun"):
        return {"ok": True, "dryRun": True, "entry": entry, "art": art, "collection": tag}
    was_running = close_steam(job)
    try:
        if os.path.exists(vpath):
            shutil.copy2(vpath, vpath + time.strftime(".bak-%Y%m%d-%H%M%S"))
        sc[str(max((int(k) for k in sc), default=-1) + 1)] = entry
        with open(vpath + ".tmp", "wb") as f:
            vdf.binary_dump(data, f)
        os.replace(vpath + ".tmp", vpath)
        os.makedirs(grid, exist_ok=True)
        for kind, dest in art.items():
            shutil.copy2(job["art"][kind], dest)
        collection = add_to_collection(cfg, tag, unsigned)
    finally:
        if was_running:
            open_steam(job)
    return {"ok": True, "added": True, "appName": name, "appid": unsigned, "collection": collection or tag, "art": sorted(art)}


def main(job_path):
    if job_path == "--list":
        print(json.dumps(list_shortcuts({})))
        return
    job = json.load(open(job_path, encoding="utf-8"))
    try:
        res = run(job)
    except Exception as e:   # reported to the dashboard rather than lost
        res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    out = job.get("result") or job_path + ".result"
    with open(out + ".tmp", "w", encoding="utf-8") as f:
        json.dump(res, f)
    os.replace(out + ".tmp", out)
    print(json.dumps(res))


if __name__ == "__main__":
    main(sys.argv[1])

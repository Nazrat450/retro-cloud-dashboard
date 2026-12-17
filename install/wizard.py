"""Retro Cloud setup wizard: installs the dashboard and the save bridges on this PC (the hub), step by step.

    Setup.bat                (in the repo's root: checks for Python, asks for administrator rights, runs this)
    python install\\wizard.py [--port 8799] [--no-browser]

It's a small web page served on this PC only (127.0.0.1), opened in the browser. It asks:

  1. Checks      Python, administrator rights, Syncthing (the one program the hub needs besides Python)
  2. Folders     where Retro Cloud is installed, where the saves live, where the ROM library is (and which folder in it
                 is which console), where the Toolbox downloads live. Local disks or network shares (\\\\server\\share).
  3. You         the admin account (name, email, password) - the first person, who owns everything at the start
  4. Away        optional: reaching the dashboard from outside the home through Tailscale Funnel or a Cloudflare Tunnel
  5. Devices     optional: devices the hub copies games to directly (a Windows PC over SSH, an Android phone over ADB,
                 a Knulli / Batocera handheld over its file share, a Nintendo 3DS on the home Wi-Fi)
  6. Extras      optional: a SteamGridDB key for cartridge art
  7. Install     copies everything into place (install-hub.ps1), writes this hub's settings to
                 <install>\\dashboard\\data\\hub-config.json, makes the admin, starts it all and opens the dashboard.

Running it again on an installed hub shows the answers it was given before, so it's also how a setting is changed.

--dry-run goes through every step but changes nothing: the Install step only checks the answers and writes the
settings it would use into the install folder's dashboard\\data\\hub-config.json (handy for seeing what it does). --demo
also stands in for this PC (Syncthing, Tailscale, the user name), for screenshots of the steps.

Nothing it asks for leaves this PC: the page is only reachable from this PC, every request needs the random key in the
address the wizard opened (so another website can't drive it), and the password only goes into the hub's own account
file (as a scrypt hash, see dashboard/accounts.py). Standard library only.
"""
import argparse
import ctypes
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DASH = os.path.join(REPO, "dashboard")
sys.path.insert(0, DASH)
import accounts      # noqa: E402  the dashboard's own accounts (the admin is made with it)
import hubsettings   # noqa: E402  the same settings files the dashboard and bridges read

TOKEN = secrets.token_urlsafe(24)   # in the page's address and on every request: only the page this wizard opened can use it
PAGE = os.path.join(HERE, "wizard.html")
DEFAULTS = hubsettings.load(DASH)   # the shipped defaults: consoles, their folders, ports
PLATFORM_TOOLS = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"   # Google's own ADB
TOOLBOX_DIRS = ["Scripts", "Android", "Android/Emulators", "BIOS/PlayStation", "BIOS/PlayStation 2", "BIOS/Nintendo DS",
                "Switch/Keys", "Switch/Firmware", "Mods/3DS"]
CREATE_NO_WINDOW = 0x08000000
# The browser player's cores with RetroAchievements built in (tools/ra-cores builds them): a zip from the project's
# Releases page, put beside Setup.bat or chosen in the Extras step. Without it, games play in the browser as usual,
# just without achievements there.
CORES_ZIP_GLOB = "retro-cloud-browser-cores*.zip"
# The 3DS extras from the Releases page: the Retro Cloud 3DS module (n3ds-module-build\\keyed\\rosalina.cxi, built from
# n3ds-module/) and gba2cia (tools\\gba2cia), unpacked into the install folder. Only needed for a homebrew 3DS.
TOOLS3DS_ZIP_GLOB = "retro-cloud-3ds-tools*.zip"


# ---------------------------------------------------------------- looking at this PC

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def run(cmd, timeout=120, **kw):
    """A command's (exit code, output), never raising: a missing program is code 127."""
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW, **kw)
        return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def find_syncthing_config(typed=""):
    """Syncthing's config.xml: the one typed, else where the running Syncthing says (--home / --config), else the usual
    places for a per-user install (Syncthing Windows Setup, SyncTrayzor, the plain download)."""
    cands = [typed] if typed else []
    code, out = run(["powershell", "-NoProfile", "-Command",
                     "Get-CimInstance Win32_Process -Filter \"Name like 'syncthing%'\" | ForEach-Object CommandLine"], timeout=30)
    for line in out.splitlines() if code == 0 else []:
        m = re.search(r'--(?:home|config)[= ]"?([^"]+?)"?(?:\s+--|\s*$)', line)
        if m:
            cands.append(os.path.join(m.group(1).strip(), "config.xml"))
    local = os.environ.get("LOCALAPPDATA", "")
    cands += [os.path.join(local, "Syncthing", "config.xml"), os.path.join(os.environ.get("APPDATA", ""), "Syncthing", "config.xml"),
              os.path.join(local, "SyncTrayzor", "syncthing", "config.xml")]
    for c in cands:
        if c and os.path.isfile(c):
            return os.path.normpath(c)
    return ""


def syncthing_info(config_xml):
    """{found, config, url, running, id, error}: reads the API key and the GUI address from config.xml and asks the
    running Syncthing who it is."""
    out = {"found": bool(config_xml), "config": config_xml, "url": "http://127.0.0.1:8384", "running": False, "id": None, "error": None}
    if not config_xml:
        return out
    try:
        root = ET.parse(config_xml).getroot()
        gui = root.find("gui")
        key = gui.find("apikey").text
        addr = (gui.find("address").text or "127.0.0.1:8384").strip()
        tls = gui.get("tls") == "true"
    except (OSError, ET.ParseError, AttributeError) as e:
        out["error"] = f"Couldn't read {config_xml}: {e}"
        return out
    host, _, port = addr.rpartition(":")
    host = "127.0.0.1" if host in ("", "0.0.0.0", "[::]") else host
    out["url"] = f"{'https' if tls else 'http'}://{host}:{port}"
    try:
        req = urllib.request.Request(out["url"] + "/rest/system/status", headers={"X-API-Key": key})
        ctx = None
        if tls:   # its own certificate on this PC
            import ssl
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        with urllib.request.urlopen(req, timeout=5, context=ctx) as r:
            out["id"] = json.loads(r.read())["myID"]
            out["running"] = True
    except (OSError, ValueError, KeyError) as e:
        out["error"] = f"Syncthing isn't answering at {out['url']} ({e}). Start it, then check again."
    return out


def find_program(name, *extra):
    p = shutil.which(name)
    if p:
        return p
    return next((x for x in extra if os.path.isfile(x)), "")


def tailscale_exe():
    return find_program("tailscale", r"C:\Program Files\Tailscale\tailscale.exe")


def tailscale_name():
    """This PC's Tailscale name (machine.tailnet.ts.net), or "" when Tailscale isn't signed in."""
    exe = tailscale_exe()
    if not exe:
        return ""
    code, out = run([exe, "status", "--json"], timeout=20)
    try:
        return (json.loads(out)["Self"]["DNSName"] or "").rstrip(".") if code == 0 else ""
    except (ValueError, KeyError, TypeError):
        return ""


DEMO = {"on": False, "dry": False}   # --demo / --dry-run (see the top)
INSTANCE = {"prefix": "RetroCloud"}   # --instance: the scheduled tasks' names (a second install on one PC gets its own)


def installed_target():
    """Where Retro Cloud is already installed on this PC (its Dashboard task says), or "" when it isn't: running Setup
    again picks up the earlier answers wherever the install folder is."""
    code, out = run(["powershell", "-NoProfile", "-Command",
                     f"(Get-ScheduledTask -TaskName '{INSTANCE['prefix']} Dashboard' -ErrorAction SilentlyContinue).Actions[0].Arguments"], timeout=30)
    m = re.search(r'"?([^"]+)\\dashboard\\server\.py', out or "") if code == 0 else None
    return m.group(1) if m else ""


def status(target):
    """Everything the first step shows."""
    if DEMO["on"]:   # a made-up PC, for screenshots: nothing of the real one shows
        return {"admin": True, "python": sys.version.split()[0], "pythonOk": True, "windows": True,
                "syncthing": {"found": True, "config": "", "url": "http://127.0.0.1:8384", "running": True,
                              "id": "ABCDEF2-GHIJKL3-MNOPQR4-STUVWX5-YZ23456-7ABCDEF-GHIJKLM-NOPQRS2", "error": None},
                "tailscale": {"installed": True, "name": "hub.example-tailnet.ts.net"}, "cloudflared": False, "sshKeygen": True,
                "previous": None, "hasAdmin": False, "user": "you",
                "consoles": [{"id": s["id"], "name": s["name"], "folder": s["folder"], "ext": s.get("ext") or [], "folders": bool(s.get("folders"))}
                             for s in DEFAULTS["library"]["systems"]]}
    if not os.path.isfile(os.path.join(target, "dashboard", "data", hubsettings.HUB_FILE)):
        target = installed_target() or target   # (installed somewhere else: that's the one to update)
    prev = hubsettings._read(os.path.join(target, "dashboard", "data", hubsettings.HUB_FILE), None)
    cfg = find_syncthing_config((prev or {}).get("syncthing", {}).get("configXml", "") if prev else "")
    users = []
    try:
        users = accounts.Accounts(os.path.join(target, "dashboard", "data")).users() if os.path.isdir(os.path.join(target, "dashboard", "data")) else []
    except Exception:   # a damaged or missing accounts file: the wizard just makes the admin
        users = []
    return {
        "admin": is_admin(),
        "python": sys.version.split()[0],
        "pythonOk": sys.version_info >= (3, 10),
        "windows": sys.platform == "win32",
        "syncthing": syncthing_info(cfg),
        "tailscale": {"installed": bool(tailscale_exe()), "name": tailscale_name()},
        "cloudflared": bool(find_program("cloudflared", r"C:\Program Files (x86)\cloudflared\cloudflared.exe", r"C:\Program Files\cloudflared\cloudflared.exe")),
        "sshKeygen": bool(find_program("ssh-keygen", r"C:\Windows\System32\OpenSSH\ssh-keygen.exe")),
        "previous": prev,
        "target": target,
        "coresZip": find_cores_zip(),
        "hasAdmin": any(u.get("role") == "admin" for u in users),
        "user": os.environ.get("USERNAME", ""),
        "consoles": [{"id": s["id"], "name": s["name"], "folder": s["folder"], "ext": s.get("ext") or [], "folders": bool(s.get("folders"))}
                     for s in DEFAULTS["library"]["systems"]],
    }


# ---------------------------------------------------------------- folders

def list_dirs(path):
    """The folder picker: drives when path is empty, else the folders inside path."""
    if not path:
        drives = [f"{d}:\\" for d in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(f"{d}:\\")]
        return {"path": "", "dirs": drives, "parent": None}
    path = os.path.normpath(path)
    try:
        dirs = sorted((e.name for e in os.scandir(path) if e.is_dir() and not e.name.startswith(("$", "."))), key=str.lower)
    except OSError as e:
        raise ValueError(f"Can't open {path}: {e.strerror or e}")
    parent = os.path.dirname(path.rstrip("\\/"))
    return {"path": path, "dirs": dirs, "parent": parent if parent and parent != path else ""}


def mapped_drive(path):
    """A drive letter that's a mapped network drive: those aren't seen by the scheduled tasks Retro Cloud runs in."""
    m = re.match(r"^([A-Za-z]):", path or "")
    if not m:
        return False
    try:
        return ctypes.windll.kernel32.GetDriveTypeW(f"{m.group(1)}:\\") == 4   # DRIVE_REMOTE
    except (AttributeError, OSError):
        return False


def check_folder(path, create=False):
    """{ok, exists, writable, network, problem}: can Retro Cloud keep things there?"""
    path = (path or "").strip().strip('"')
    if not path:
        return {"ok": False, "problem": "Choose a folder."}
    if not (os.path.isabs(path) or path.startswith(("\\\\", "//"))):
        return {"ok": False, "problem": "Give the whole path, like D:\\Retro Cloud\\Saves or \\\\nas\\share\\Retro Cloud."}
    if mapped_drive(path):
        return {"ok": False, "problem": "That's a mapped network drive letter, which Retro Cloud's background tasks can't see. "
                                         "Use the network path instead (\\\\server\\share\\...)."}
    network = path.startswith(("\\\\", "//"))
    if create:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as e:
            return {"ok": False, "network": network, "problem": f"Couldn't make it: {e.strerror or e}"}
    if not os.path.isdir(path):
        return {"ok": False, "exists": False, "network": network,
                "problem": "There's no folder there." + (" If it's on a NAS, open it once in File Explorer and tick "
                                                         "\u201cRemember my credentials\u201d, then try again." if network else "")}
    probe = os.path.join(path, f".retrocloud-write-test-{secrets.token_hex(4)}")
    try:
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
        writable = True
    except OSError:
        writable = False
    return {"ok": writable, "exists": True, "writable": writable, "network": network,
            "problem": None if writable else "Retro Cloud can't write there. Check the folder's permissions."}


# What each console's folder is usually called, to recognise a library laid out its own way.
FOLDER_WORDS = {
    "nds": ["nds", "nintendo ds", " ds ", "ds library", "ds"], "gba": ["gba", "game boy advance", "gameboy advance"],
    "gbc": ["gbc", "game boy color", "gameboy color"], "gb": ["gb", "game boy", "gameboy"], "3ds": ["3ds", "nintendo 3ds"],
    "n64": ["n64", "nintendo 64"], "snes": ["snes", "super nintendo", "super famicom", "sfc"], "nes": ["nes", "famicom"],
    "gc": ["gamecube", "gc", "ngc"], "wii": ["wii"], "ps1": ["ps1", "psx", "playstation", "playstation 1"],
    "ps2": ["ps2", "playstation 2"], "psp": ["psp"], "smd": ["mega drive", "megadrive", "genesis", "smd", "md"],
    "sms": ["master system", "mastersystem", "sms"], "gg": ["game gear", "gamegear", "gg"], "switch": ["switch", "nintendo switch"],
    "x360": ["xbox 360", "xbox360", "x360"], "wiiu": ["wii u", "wiiu"],
}


def guess_console(name, files):
    """Which console a library folder holds: by its name (longest match wins), else by the files in it."""
    low = " " + re.sub(r"[^a-z0-9]+", " ", name.lower()).strip() + " "
    best, size = None, 0
    for sid, words in FOLDER_WORDS.items():
        for w in words:
            w2 = " " + w.strip() + " "
            if w2 in low and len(w2) > size:
                best, size = sid, len(w2)
    if best:
        return best
    exts = {}
    for f in files:
        e = os.path.splitext(f)[1].lower()
        exts[e] = exts.get(e, 0) + 1
    for s in DEFAULTS["library"]["systems"]:
        if any(exts.get(e) for e in s.get("ext") or []) and s["id"] not in ("gc", "wii", "ps2", "x360", "smd"):   # (.iso and .bin say little)
            return s["id"]
    return None


def scan_library(root):
    """The library's folders and the console each one looks like: the step's table, ready to correct."""
    root = (root or "").strip().strip('"')
    if not os.path.isdir(root):
        raise ValueError("There's no folder there.")
    rows, mapping = [], {}
    for e in sorted(os.scandir(root), key=lambda e: e.name.lower()):
        if not e.is_dir() or e.name.startswith((".", "_", "$")):
            continue
        files = []
        try:
            for i, f in enumerate(os.scandir(e.path)):
                if i > 300:
                    break
                files.append(f.name)
        except OSError:
            pass
        g = guess_console(e.name, files)
        rows.append({"name": e.name, "guess": g, "count": len(files)})
        if g and g not in mapping:
            mapping[g] = e.name
    return {"folders": rows, "mapping": mapping}


# ---------------------------------------------------------------- remote access

def tailscale_funnel(port):
    """Turns Tailscale Funnel on for the dashboard's public door (127.0.0.1:<port>, see docs/remote-access.md) and
    returns the address people use from outside."""
    if DEMO["on"]:
        return {"url": "https://hub.example-tailnet.ts.net"}
    exe = tailscale_exe()
    if not exe:
        raise ValueError("Tailscale isn't installed on this PC yet: install it from tailscale.com and sign in first.")
    name = tailscale_name()
    if not name:
        raise ValueError("Tailscale is installed but not signed in: open it from the system tray and sign in first.")
    code, out = run([exe, "funnel", "--bg", f"http://127.0.0.1:{int(port)}"], timeout=60)
    if code != 0:
        raise ValueError("Tailscale didn't turn Funnel on: " + out.strip()[-400:] + " (Funnel may need switching on for "
                         "your tailnet first: login.tailscale.com, Access controls, or follow the link above.)")
    return {"url": f"https://{name}"}


# ---------------------------------------------------------------- installing

class Job:
    """The install's progress, read by the page every second."""

    def __init__(self):
        self.lines, self.done, self.error, self.url, self.lock = [], False, None, None, threading.Lock()

    def say(self, text):
        with self.lock:
            self.lines.append(text)

    def view(self):
        with self.lock:
            return {"lines": list(self.lines), "done": self.done, "error": self.error, "url": self.url}


JOB = Job()


def device_entries(a, cfg_systems):
    """hub-config.json's library.devices, extraDevices and adbPhone for the devices chosen in step 5."""
    devices, extra, adb_phone = {}, [], None
    pc = a.get("pc") or {}
    if pc.get("on"):
        base = pc["gamesFolder"].strip().rstrip("\\/").replace("\\", "/")
        folders = a.get("libraryFolders") or {}
        devices["PC"] = {
            "name": pc.get("name") or "Gaming PC", "type": "pc", "via": "ssh", "host": f"{pc['user'].strip()}@{pc['address'].strip()}",
            "drive": (base[:1] if re.match(r"^[A-Za-z]:", base) else "C").upper(), "state": "data/device-PC.json",
            "accepts": {"3ds": [".3ds", ".cci", ".cxi"]},
            "systems": {s["id"]: f"{base}/{folders.get(s['id']) or s['folder']}" for s in cfg_systems if folders.get(s["id"], s["folder"])},
            # Azahar's SD card for that Windows user (3DS mods, updates and DLC go into it)
            "azahar": f"C:/Users/{pc['user'].strip()}/AppData/Roaming/Azahar/sdmc",
        }
        if pc.get("syncthing"):
            devices["PC"]["syncthing"] = pc["syncthing"].strip().upper()[:7]
    phone = a.get("phone") or {}
    if phone.get("on"):
        devices["PHONE"] = {
            "name": phone.get("name") or "Phone", "type": "phone", "via": "adb", "adb": "../platform-tools/adb.exe",
            "root": "/storage/emulated/0/ROMs", "state": "data/device-PHONE.json", "azahar": "/storage/emulated/0/Azahar/sdmc",
            "accepts": {"3ds": [".3ds", ".cci", ".cxi"]},
            "folders": {"gba": ["GBA", "Game Boy Advance", "GameboyAdvance"], "gbc": ["GBC", "Game Boy Color"], "gb": ["GB", "Game Boy"],
                        "nds": ["NDS", "DS", "Nintendo DS"], "3ds": ["3DS", "Nintendo 3DS"], "gc": ["GameCube", "Gamecube", "GC"],
                        "wii": ["Wii"], "n64": ["N64", "Nintendo 64"], "ps1": ["PS1", "PSX", "PlayStation"], "ps2": ["PS2", "PlayStation 2"],
                        "psp": ["PSP"], "snes": ["SNES"], "nes": ["NES"]},
        }
        sid = (phone.get("syncthing") or "").strip().upper()
        if sid:
            devices["PHONE"]["syncthing"] = sid[:7]
            adb_phone = {"device": sid, "serial": (phone.get("serial") or "").strip()}
    hh = a.get("handheld") or {}
    if hh.get("on"):
        devices["HANDHELD"] = {
            "name": hh.get("name") or "Handheld", "type": "clamshell", "via": "samba",
            "share": "\\\\" + hh["address"].strip().strip("\\/") + "\\share", "state": "data/device-HANDHELD.json",
            "systems": {"nds": "/roms/nds", "gba": "/roms/gba", "gbc": "/roms/gbc", "gb": "/roms/gb", "n64": "/roms/n64", "ps1": "/roms/psx",
                        "snes": "/roms/snes", "nes": "/roms/nes", "smd": "/roms/megadrive", "gg": "/roms/gamegear",
                        "sms": "/roms/mastersystem", "psp": "/roms/psp"},
        }
        if hh.get("syncthing"):
            devices["HANDHELD"]["syncthing"] = hh["syncthing"].strip().upper()[:7]
    n3 = a.get("n3ds") or {}
    if n3.get("on"):
        label = n3.get("name") or "Nintendo 3DS"
        devices["N3DS"] = {"name": label, "type": "n3ds", "state": "../threeds-bridge.state.json",
                           "systems": {"nds": "/roms/nds", "gba": "/roms/gba", "3ds": "install"}, "accepts": {"3ds": [".cia"]}}
        extra.append({"id": "N3DS", "label": label, "type": "n3ds", "address": n3.get("address", "").strip(),
                      "state": "../threeds-bridge.state.json", "onlineSeconds": 150})
    return devices, extra, adb_phone


def find_zip(pattern, chosen=""):
    """A release zip: the one chosen, else one beside Setup.bat (the newest if there are several)."""
    if chosen:
        return chosen if os.path.isfile(chosen) else ""
    import glob
    found = sorted(glob.glob(os.path.join(REPO, pattern)), key=os.path.getmtime)
    return found[-1] if found else ""


def find_cores_zip(chosen=""):
    return find_zip(CORES_ZIP_GLOB, chosen)


def unpack(zp, dest, tops, what):
    """Unpacks a release zip into dest, refusing any entry outside the folders it's meant to hold (or outside dest)."""
    with zipfile.ZipFile(zp) as z:
        for n in z.namelist():
            top = n.replace("\\", "/").split("/")[0]
            out = os.path.normpath(os.path.join(dest, n))
            if top not in tops or not out.startswith(os.path.normpath(dest) + os.sep):
                raise ValueError(f"{os.path.basename(zp)} isn't a Retro Cloud {what} zip ({n})")
        z.extractall(dest)
        return len(z.namelist())


def install_cores(zp, target):
    """The browser cores (ra/... and rc/...) into the dashboard's data\\emulatorjs."""
    return unpack(zp, os.path.join(target, "dashboard", "data", "emulatorjs"), ("ra", "rc"), "browser cores")


def hub_config(a, st_cfg, st_url, hub_id=None):
    """data/hub-config.json from the answers: only what's this hub's own."""
    systems = DEFAULTS["library"]["systems"]
    devices, extra, adb_phone = device_entries(a, systems)
    saves = a["saves"].rstrip("\\/")
    out = {
        "_note": "This hub's own settings, from the setup wizard (install\\wizard.py). Run the wizard again to change them.",
        "port": int(a.get("port") or 8790),
        "nasRoot": saves,
        "backupRoot": os.path.join(saves, "_backups"),
        "syncthing": {"configXml": st_cfg, "url": st_url},
        "public": {"url": (a.get("publicUrl") or "").strip().rstrip("/")},
        "toolbox": {"root": a["toolbox"].rstrip("\\/")},
        "library": {"root": (a.get("library") or "").rstrip("\\/"), "mods": os.path.join(a["toolbox"].rstrip("\\/"), "Mods", "3DS"), "devices": devices},
        "libraryFolders": {sid: name for sid, name in (a.get("libraryFolders") or {}).items()},
        "extraDevices": extra,
    }
    if hub_id:   # the hub on everyone's pages: "Retro Cloud hub", not the PC's own name (Syncthing names it after the PC)
        out["devices"] = {hub_id: {"label": "Retro Cloud hub", "type": "hub"}}
    if adb_phone:
        out["adbPhone"] = adb_phone
    if INSTANCE["prefix"] != "RetroCloud":   # a second install: the dashboard looks after its own bridges' tasks, by their names
        out["bridges"] = [dict(b, task=b["task"].replace("RetroCloud ", INSTANCE["prefix"] + " ", 1)) if b.get("task") else b
                          for b in DEFAULTS.get("bridges") or []]
        out["public"]["port"] = int(a.get("publicPort") or 8791)
    fps = [x.strip() for x in (a.get("appFingerprints") or "").replace(",", "\n").splitlines() if x.strip()]
    if fps:
        out["androidApp"] = {"fingerprints": fps}
    return out


def install(a):
    """The Install step, in a thread: each line goes to the page as it happens."""
    try:
        target = a["target"].rstrip("\\/")
        JOB.say("Checking the folders")
        for key, create in (("saves", True), ("toolbox", True), ("library", False)):
            if key == "library" and not (a.get("library") or "").strip():
                continue   # (the ROM library is optional: the saves sync without one)
            c = check_folder(a[key], create=create)
            if not c["ok"]:
                raise ValueError(f"{key}: {c['problem']}")
        for d in TOOLBOX_DIRS:
            os.makedirs(os.path.join(a["toolbox"], *d.split("/")), exist_ok=True)

        st = status("")["syncthing"] if DEMO["on"] else syncthing_info(find_syncthing_config(a.get("syncthingConfig", "")))
        if not st["running"]:
            raise ValueError("Syncthing must be running on this PC: " + (st["error"] or "it wasn't found"))
        if DEMO["dry"]:
            return dry_run(a, st)

        network = any(str(a.get(k) or "").startswith(("\\\\", "//")) for k in ("saves", "library", "toolbox"))
        JOB.say(f"Copying Retro Cloud into {target} and registering its tasks (install-hub.ps1)")
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(HERE, "install-hub.ps1"),
               "-Target", target, "-Port", str(int(a.get("port") or 8790)), "-TaskPrefix", INSTANCE["prefix"], "-NoStart"] + (["-NetworkSaves"] if network else [])
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
        for line in p.stdout:
            JOB.say("   " + line.decode("utf-8", "replace").rstrip())
        if p.wait() != 0:
            raise ValueError("install-hub.ps1 stopped with an error (above)")

        data = os.path.join(target, "dashboard", "data")
        os.makedirs(data, exist_ok=True)
        JOB.say("Writing this hub's settings (dashboard\\data\\hub-config.json)")
        cfg = hub_config(a, st["config"], st["url"], st.get("id"))
        tmp = os.path.join(data, hubsettings.HUB_FILE + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, os.path.join(data, hubsettings.HUB_FILE))

        JOB.say("Putting the Toolbox scripts where the dashboard offers them")
        for fn in os.listdir(os.path.join(REPO, "toolbox")):
            shutil.copy2(os.path.join(REPO, "toolbox", fn), os.path.join(a["toolbox"], "Scripts", fn))

        acc = accounts.Accounts(data)
        if not any(u["role"] == "admin" for u in acc.users()):
            JOB.say(f"Making the admin account for {a['adminName']}")
            acc.create(a["adminName"], a["adminEmail"], a["adminPassword"], role="admin", by="setup wizard", temporary=False)
        else:
            JOB.say("The admin account is already there (kept as it is)")
        a["adminPassword"] = None   # (not kept in memory any longer than it's needed)

        if (a.get("steamGridDbKey") or "").strip():
            JOB.say("Saving the SteamGridDB key")
            with open(os.path.join(data, "steamgriddb.key"), "w", encoding="utf-8") as f:
                f.write(a["steamGridDbKey"].strip())

        if (a.get("pc") or {}).get("on"):
            key = os.path.join(os.path.expanduser("~"), ".ssh", "id_ed25519")
            if not os.path.isfile(key):
                JOB.say("Making this hub's SSH key (for copying games to your PC)")
                os.makedirs(os.path.dirname(key), exist_ok=True)
                code, out = run([find_program("ssh-keygen", r"C:\Windows\System32\OpenSSH\ssh-keygen.exe") or "ssh-keygen",
                                 "-t", "ed25519", "-N", "", "-C", "retro-cloud-hub", "-f", key], timeout=60)
                if code != 0:
                    JOB.say("   couldn't make it (" + out.strip()[-200:] + "): install Windows' OpenSSH Client and run the wizard again")

        zp = find_cores_zip(a.get("coresZip", "").strip().strip('"'))
        if zp:
            JOB.say(f"Installing the browser cores with RetroAchievements ({os.path.basename(zp)})")
            install_cores(zp, target)

        zp = find_zip(TOOLS3DS_ZIP_GLOB)
        if zp:
            JOB.say(f"Installing the 3DS extras ({os.path.basename(zp)})")
            unpack(zp, target, ("n3ds-module-build", "tools"), "3DS tools")

        if (a.get("phone") or {}).get("on") and not os.path.isfile(os.path.join(target, "platform-tools", "adb.exe")):
            JOB.say("Fetching Android's platform tools (ADB) from Google")
            zp = os.path.join(target, "platform-tools.zip")
            urllib.request.urlretrieve(PLATFORM_TOOLS, zp)
            with zipfile.ZipFile(zp) as z:
                z.extractall(target)
            os.remove(zp)

        JOB.say("Starting Retro Cloud")
        code, out = run(["powershell", "-NoProfile", "-Command",
                         f"Get-ScheduledTask -TaskName '{INSTANCE['prefix']} *' | Start-ScheduledTask"], timeout=60)
        port = int(a.get("port") or 8790)
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/login.html", timeout=3):
                    break
            except urllib.error.HTTPError:
                break   # it answered
            except OSError:
                time.sleep(1)
        else:
            raise ValueError("The dashboard didn't start: look in " + os.path.join(data, "logs", "dashboard.log"))
        JOB.url = f"http://127.0.0.1:{port}/"
        JOB.say("Done. Your dashboard is running.")
    except Exception as e:   # any failure goes to the page as it is, so the person sees what to fix
        JOB.error = str(e) or type(e).__name__
        JOB.say("Stopped: " + JOB.error)
    finally:
        JOB.done = True


def dry_run(a, st):
    """--dry-run: the answers checked, the settings written (and nothing else done), and what Install would do said."""
    target = a["target"].rstrip("\\/")
    data = os.path.join(target, "dashboard", "data")
    os.makedirs(data, exist_ok=True)
    cfg = hub_config(a, st["config"], st["url"])
    with open(os.path.join(data, hubsettings.HUB_FILE), "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    skip = "" if DEMO["on"] else "  - skipped: dry run"   # (the demo reads like a real install, for screenshots)
    for line in ("Checking the folders",
                 "Copying Retro Cloud into " + target + " and registering its tasks (install-hub.ps1)" + skip,
                 "Writing this hub's settings (dashboard\\data\\hub-config.json)",
                 "Putting the Toolbox scripts where the dashboard offers them" + skip,
                 "Making the admin account for " + (a.get("adminName") or "you") + skip,
                 "Starting Retro Cloud" + skip,
                 "Done. Your dashboard is running." if DEMO["on"] else "Done (dry run): nothing was installed."):
        JOB.say(line)
        time.sleep(0.15)
    a["adminPassword"] = None
    JOB.url = f"http://127.0.0.1:{int(a.get('port') or 8790)}/"


# ---------------------------------------------------------------- the page and its requests

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):   # quiet: the window only shows the address
        pass

    def send_json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        """Only this PC, only with the wizard's key (the page sends it on every request), only by its own address."""
        host = (self.headers.get("Host") or "").split(":")[0]
        return self.client_address[0] == "127.0.0.1" and host in ("127.0.0.1", "localhost") and \
            secrets.compare_digest(self.headers.get("X-Wizard-Key") or "", TOKEN)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(url.query)
        if url.path == "/":
            if (q.get("k") or [""])[0] != TOKEN or self.client_address[0] != "127.0.0.1":
                return self.send_error(403)
            with open(PAGE, "rb") as f:
                page = f.read().replace(b"__WIZARD_KEY__", TOKEN.encode())
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:")
            self.end_headers()
            return self.wfile.write(page)
        if url.path.startswith("/fonts/") or url.path in ("/app-icon-192.png",):   # the dashboard's own fonts and icon
            f = os.path.normpath(os.path.join(DASH, "static", url.path.lstrip("/")))
            if not f.startswith(os.path.join(DASH, "static")) or not os.path.isfile(f):
                return self.send_error(404)
            with open(f, "rb") as fh:
                data = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "font/woff2" if f.endswith(".woff2") else "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        if not self.allowed():
            return self.send_error(403)
        try:
            if url.path == "/api/status":
                return self.send_json(status((q.get("target") or [r"C:\RetroCloud"])[0]))
            if url.path == "/api/dirs":
                return self.send_json(list_dirs((q.get("path") or [""])[0]))
            if url.path == "/api/progress":
                return self.send_json(JOB.view())
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        self.send_error(404)

    def do_POST(self):
        if not self.allowed():
            return self.send_error(403)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(min(n, 1 << 20)) or b"{}")
        except ValueError:
            return self.send_json({"error": "bad request"}, 400)
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/check-folder":
                return self.send_json(check_folder(body.get("path"), create=bool(body.get("create"))))
            if path == "/api/scan-library":
                return self.send_json(scan_library(body.get("path")))
            if path == "/api/syncthing":
                return self.send_json(syncthing_info(find_syncthing_config(body.get("config") or "")))
            if path == "/api/tailscale":
                return self.send_json(tailscale_funnel(body.get("port") or 8791))
            if path == "/api/password":   # the same rules the dashboard uses (including the known-leaks check)
                return self.send_json({"problem": accounts.password_problem(body.get("password") or "")})
            if path == "/api/install":
                if JOB.lines and not JOB.done:
                    raise ValueError("It's already installing.")
                JOB.__init__()
                threading.Thread(target=install, args=(body,), daemon=True).start()
                return self.send_json({"ok": True})
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        self.send_error(404)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Retro Cloud setup wizard")
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--no-browser", action="store_true", help="don't open the page (print its address only)")
    ap.add_argument("--dry-run", action="store_true", help="go through every step but change nothing (only the settings file is written)")
    ap.add_argument("--demo", action="store_true", help="a made-up PC for screenshots (implies --dry-run)")
    ap.add_argument("--instance", default="", help="a second Retro Cloud on this PC (a test install): its scheduled tasks are "
                                                   "named 'RetroCloud <instance> ...' so the first one's are never touched")
    args = ap.parse_args(argv)
    DEMO["on"], DEMO["dry"] = args.demo, args.demo or args.dry_run
    if args.instance:
        INSTANCE["prefix"] = "RetroCloud " + re.sub(r"[^A-Za-z0-9 ]", "", args.instance).strip()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/?k={TOKEN}"
    print("Retro Cloud setup is open in your browser. If it didn't open, go to:\n\n  " + url + "\n\nLeave this window open until it's finished.")
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

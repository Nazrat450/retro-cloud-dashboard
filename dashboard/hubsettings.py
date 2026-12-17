"""Where this hub keeps things: the settings every part of Retro Cloud reads (the dashboard, the bridges, the wizard).

Two files, laid one over the other:

    dashboard/config.json              the defaults that ship with Retro Cloud: consoles, their save folder names,
                                       the ROM library's layout, ports. Updated with Retro Cloud itself.
    dashboard/data/hub-config.json     this hub's own answers, written by the setup wizard (install/wizard.py): where
                                       the saves and the games are, the public address, the devices the hub reaches
                                       directly. Never shipped and never overwritten by an update.

A value in hub-config.json replaces the default; a section that's an object in both (say "library" or "syncthing") is
merged one level deep, so the wizard can set library.root without repeating every console. A few keys are applied
more specifically: the wizard's "libraryFolders" renames each console's folder in the library, so a ROM collection
laid out its own way needs no renaming on disk (apply_library_folders), and "adbPhone" names the admin's phone for the
phone bridge (apply_adb_phone).

Standard library only, like the rest of the hub's Python.
"""
import hashlib
import json
import os

HUB_FILE = "hub-config.json"


def dashboard_dir(start=None):
    """The dashboard folder: RC_DASHBOARD_DIR, else the one beside `start` (an installed hub keeps the bridges in
    C:\\RetroCloud and the dashboard in C:\\RetroCloud\\dashboard), else the repo's (bridges/hub -> ../../dashboard)."""
    if os.environ.get("RC_DASHBOARD_DIR"):
        return os.environ["RC_DASHBOARD_DIR"]
    start = start or os.path.dirname(os.path.abspath(__file__))
    for d in (start, os.path.join(start, "dashboard"), os.path.join(start, "..", "..", "dashboard"), os.path.join(start, "..", "dashboard")):
        if os.path.isfile(os.path.join(d, "config.json")):
            return os.path.normpath(d)
    return os.path.normpath(start)


def _read(path, default):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def merge(base, over):
    """`over` laid on `base`: its values replace base's; an object in both is merged one level down."""
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = dict(out[k], **v)
        else:
            out[k] = v
    return out


def apply_library_folders(cfg):
    """hub-config.json "libraryFolders" {system id: folder name}: each console's folder inside the ROM library, as this
    hub's library is laid out (the wizard finds them). A system set to "" is left out of the library."""
    names = cfg.get("libraryFolders") or {}
    lib = cfg.get("library")
    if not names or not isinstance(lib, dict):
        return cfg
    systems = []
    for s in lib.get("systems") or []:
        if s.get("id") in names:
            if not names[s["id"]]:
                continue
            s = dict(s, folder=names[s["id"]])
        systems.append(s)
    cfg["library"] = dict(lib, systems=systems)
    return cfg


def apply_adb_phone(cfg):
    """hub-config.json "adbPhone" {device: its Syncthing device ID, serial: its ADB serial}: the admin's Android phone,
    which the phone bridge reaches over ADB for the saves Android hides from Syncthing (Dolphin's GameCube saves). Its
    GameCube folder is then carried by the bridge instead of by Syncthing (the platform's "adbDevice")."""
    phone = cfg.get("adbPhone") or {}
    if not phone.get("device"):
        return cfg
    cfg["platforms"] = [dict(p, adbDevice={"device": phone["device"], "state": "../dolphin-bridge.state.json"}) if p.get("id") == "gc" else p
                        for p in cfg.get("platforms") or []]
    return cfg


def lock_name(bridge, hub_dir):
    """The name of a bridge's one-copy lock: the bridge and its hub's folder (a short fingerprint of it), so two hubs
    on one PC (the setup wizard's --instance) each run their own bridges. Same as Get-RcLockName in RcSettings.ps1."""
    full = os.path.abspath(hub_dir).rstrip("\\/").lower()
    return f"Global\\RetroCloud-bridge-{bridge}-{hashlib.sha1(full.encode('utf-8')).hexdigest()[:8]}"


def load(dash=None):
    """The merged settings (a new dict each time: callers may keep or change their copy)."""
    dash = dash or dashboard_dir()
    base = _read(os.path.join(dash, "config.json"), {})
    # RC_HUB_CONFIG: another hub-config.json (the tests' made-up hub, tests/fixtures/hub-config.json)
    over = _read(os.environ.get("RC_HUB_CONFIG") or os.path.join(dash, "data", HUB_FILE), {})
    return apply_adb_phone(apply_library_folders(merge(base, over)))


# ---- the few values every bridge needs, with the same fallbacks everywhere

def saves_root(cfg):
    """The folder with one save folder per console (CloudSaves). Empty until the wizard has run."""
    return cfg.get("nasRoot") or ""


def backup_root(cfg):
    return cfg.get("backupRoot") or (os.path.join(saves_root(cfg), "_backups") if saves_root(cfg) else "")


def library_root(cfg):
    return (cfg.get("library") or {}).get("root") or ""


def dashboard_url(cfg):
    return f"http://127.0.0.1:{cfg.get('port') or 8790}"


def syncthing_url(cfg):
    return ((cfg.get("syncthing") or {}).get("url") or "http://127.0.0.1:8384").rstrip("/")


def syncthing_config(cfg):
    """Syncthing's config.xml (its API key is read from it). The wizard records where it found it; "" before then."""
    return (cfg.get("syncthing") or {}).get("configXml") or ""


def threeds_address(cfg):
    """The admin's 3DS's address on the home network (the setup wizard asks for it; optional)."""
    for x in cfg.get("extraDevices") or []:
        if x.get("type") == "n3ds" and x.get("address"):
            return x["address"]
    return ""

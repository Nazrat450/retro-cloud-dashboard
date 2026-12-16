"""A dry run of sending: every game in the real library to every real device, through the dashboard's own send code
(lib_send, lib_install, pick_format, queue_send and the 3DS title builders), stopped where the job would be queued. Then
each job is checked: the right device, the right game (same release), its console's folder on that device, and a file
that device's emulator opens (or a conversion to one, or the 3DS's own way: an installed .cia, a GBA or GB title).

It needs a copy of the hub's records in RC_HUB_DATA: config.json, local.json (devices added from the page),
data/device-*.json (each device's folders and free space) and data/library-ids.json + library-converted.json (the
library, rebuilt by tests/_hub_library.py). Nothing is sent, written to the hub or asked of a device. Without
RC_HUB_DATA it says so and passes.

The emulators' file types (EMULATOR_FILES) are what each one opens, from their own documentation (December 2026):
Azahar boots .3ds/.cci/.cxi (a .cia is installed, not booted); melonDS/DraStic .nds/.dsi; Dolphin .iso/.rvz/.gcz/
.ciso/.wbfs and boots a .wad; DuckStation/PCSX-ReARMed .cue/.chd/.pbp; PCSX2/NetherSX2 .iso/.chd; PPSSPP .iso/.cso;
Ryujinx/Eden .nsp/.xci/.nsz/.xcz; Xenia .iso; mupen64plus/Project64 .n64/.z64/.v64.
"""
import collections
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "dashboard"))
sys.path.insert(0, HERE)

HUB = os.environ.get("RC_HUB_DATA")
if not HUB or not os.path.isdir(HUB):
    print("-- (no dry run: set RC_HUB_DATA to a copy of the hub's records)")
    print("RESULT: 0 failure(s)")
    sys.exit(0)

from _sandbox import load_server  # noqa: E402
import _hub_library  # noqa: E402

fails = 0
problems_seen = collections.Counter()


def check(name, cond, quiet=False):
    global fails
    if not cond or not quiet:
        print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


EXT = lambda f: os.path.splitext(f or "")[1].lower()  # noqa: E731
CARTS = {"gb": [".gb"], "gbc": [".gbc"], "gba": [".gba"], "nes": [".nes"], "snes": [".sfc", ".smc"], "smd": [".md", ".gen", ".smd", ".bin"],
         "sms": [".sms"], "gg": [".gg"], "n64": [".n64", ".z64", ".v64"], "nds": [".nds", ".dsi"]}
DISCS = {"gc": [".iso", ".rvz", ".gcz", ".ciso"], "wii": [".iso", ".rvz", ".gcz", ".wbfs", ".wad"], "ps1": [".cue", ".chd", ".pbp"],
         "ps2": [".iso", ".chd"], "psp": [".iso", ".cso"], "switch": [".nsp", ".xci", ".nsz", ".xcz"], "x360": [".iso", ""],
         "3ds": [".3ds", ".cci", ".cxi"]}
EMULATOR_FILES = {   # by kind of device: what its emulators open, per console
    "windows": dict(CARTS, **DISCS),
    "android": dict(CARTS, **DISCS),
    "knulli": dict(CARTS, ps1=[".cue", ".chd", ".pbp"], psp=[".iso", ".cso"]),
    "3ds": {"nds": [".nds", ".dsi"]},   # TWiLight Menu++; 3DS games are installed, GBA/GB/GBC become their own titles
}
KIND = {"pc": "windows", "phone": "android", "fold": "android", "duo": "android", "tablet": "android", "clamshell": "knulli", "n3ds": "3ds"}

# ---------------------------------------------------------------- the dashboard, on a copy of the hub's records
ROOT = tempfile.mkdtemp(prefix="rc-dry-")
srv = load_server(os.path.join(ROOT, "dash"))
for f in os.listdir(HUB):
    if f.endswith(".json") and f not in ("config.json", "local.json"):
        shutil.copy(os.path.join(HUB, f), os.path.join(srv.DATA, f))
srv.CFG.base = json.load(open(os.path.join(HUB, "config.json"), encoding="utf-8-sig"))
srv.CFG.local = json.load(open(os.path.join(HUB, "local.json"), encoding="utf-8-sig"))
cfg, items, info = _hub_library.load(srv, HUB)
srv.library_items = lambda force=False: items
srv.vc_available = lambda: True          # the hub has gba2cia and the GB title tools (checked on the hub)
srv.gb_titles_available = lambda: True
JOBS = []


def new_job(kind, did, **kw):   # where the job would be queued: kept here instead
    j = dict(kw, kind=kind, device=did, id=f"j{len(JOBS)}")
    JOBS.append(j)
    return j


srv.new_job = new_job
srv.ready_for_emulators = lambda it, src=None: None   # (it can fix a 3DS file's header on the hub: not in a dry run)
srv.queue_sd_data = lambda it, d: False
srv.drop_unplayable = lambda it, d: None
srv.icon_art = lambda it: None
srv.rom_parts = lambda sysc, it: [(it["file"][:-4] + " (Track 1).bin", "x", 1), (it["file"], "x", 1)]
srv.cloud_save_for = lambda it, did: None
devices = {d["id"]: d for d in srv.lib_devices()}
for d in devices.values():
    d["free"] = None   # space on the card is checked live; here every game is tried
srv.lib_device = lambda did: devices[did]
byid = {it["id"]: it for it in items}
print(f"-- {len(items)} library files, {len(devices)} devices: " + ", ".join(f"{d['name']} ({d['id']}, {d['type']})" for d in devices.values()))


# ---------------------------------------------------------------- the page's choice per device (sendDialog's bestFor, nothing known about achievements)
def page_choice(cs, d, x0):
    acc = (d.get("accepts") or {}).get(x0["system"])
    same = sorted([c for c in cs if c["id"] == x0["id"] or c.get("release") == x0.get("release")], key=lambda c: c["file"].lower())
    sc = lambda c: (int(not acc or EXT(c["file"]) in acc), int(c["id"] == x0["id"]))  # noqa: E731
    best = next(c for c in same if c["id"] == x0["id"])
    for c in same:
        if sc(c) > sc(best):
            best = c
    return best


def judge(it, d, r, picked):
    """What went wrong with sending `it` (picked from `cs`) to device d, given the jobs it made; [] when it's right."""
    kind = KIND.get(d["type"], "windows")
    sysid = it["system"]
    jobs = [j for j in JOBS if j["device"] == d["id"]]
    bad = []
    if r.get("auto"):   # Azahar on a Syncthing device installs updates by itself
        if not (d.get("via") == "inbox" or srv.CFG.lib_device_meta(d["id"]).get("azahar")) or srv.makes_cci(it):
            bad.append("left to Azahar, but this isn't an update for an Azahar device")
        return bad
    if not jobs:
        return ["no job was made"]
    main = jobs[-1]
    out = byid.get(main.get("item"))
    if not out or out.get("gid") != it.get("gid") or (out.get("part") or "game") != (it.get("part") or "game"):
        bad.append(f"another game went: {main.get('item')}")
    elif out.get("release") != picked.get("release") and not out.get("convertedFrom") and not picked.get("convertedFrom"):
        bad.append(f"another release went: {out['file']} for {picked['file']}")
    if d["type"] == "n3ds":
        if sysid == "3ds":
            fin = [j for j in jobs if j["kind"] == "install"]
            conv = [j for j in jobs if j["kind"] == "convert"]
            if not fin and not (conv and EXT(conv[0]["dest"]) == ".cia"):
                bad.append(f"the 3DS got {main['kind']} {main.get('dest')}, not an installed .cia")
            if fin and EXT(byid[fin[0]["item"]]["file"]) != ".cia":
                bad.append(f"installing a {EXT(byid[fin[0]['item']]['file'])}")
        elif sysid in ("gba", "gb", "gbc"):
            if not any(j["kind"] in ("install", "convert") and (j.get("how") in ("gba2cia", "mgbatitle") or "(installed)" in str(j.get("dest"))) for j in jobs):
                bad.append(f"{sysid} to the 3DS wasn't made its own HOME Menu title ({main['kind']} {main.get('dest')})")
        else:
            if main["kind"] != "send" or EXT(main["dest"]) not in EMULATOR_FILES["3ds"].get(sysid, []):
                bad.append(f"the 3DS can't open {main.get('dest')}")
        return bad
    if main["kind"] == "convert":
        if EXT(main["dest"]) not in EMULATOR_FILES[kind].get(sysid, []):
            bad.append(f"converted to {EXT(main['dest'])}, which its emulator doesn't open")
        return bad
    if main["kind"] != "send":
        return bad + [f"a {main['kind']} job instead of a send"]
    folder = d["systems"].get(sysid)
    if not str(main["dest"]).startswith(str(folder) + "/"):
        bad.append(f"went to {main['dest']}, not the {sysid} folder {folder}")
    if not it.get("folder") and EXT(main["dest"]) not in EMULATOR_FILES[kind].get(sysid, []):
        bad.append(f"{os.path.basename(main['dest'])}: its emulator doesn't open {EXT(main['dest']) or 'that'}")
    if EXT(main["dest"]) == ".cue" and not any(EXT(p["name"]) == ".bin" for p in main.get("parts") or []):
        bad.append("a .cue sent without its track files")
    return bad


# ---------------------------------------------------------------- every game, every device: the page's way and each copy by hand
groups = collections.defaultdict(list)
for it in items:
    if it.get("gid"):
        groups[(it["gid"], it.get("part") or "game")].append(it)
tally = collections.Counter()
examples = {}
for (gid, part), cs in sorted(groups.items()):
    x0 = sorted(cs, key=lambda c: (c.get("label") or c["file"]).lower())[0]
    for did, d in devices.items():
        sysid = x0["system"]
        if not d.get("ready") or not d["systems"].get(sysid):
            continue
        tries = [("page", page_choice(cs, d, x0) if part == "game" else x0)] + [("by hand", c) for c in cs if len(cs) > 1]
        for how, it in tries:
            JOBS.clear()
            try:
                if d["systems"].get(sysid) == "install":
                    r = srv.lib_install({"item": it["id"], "device": did})
                else:
                    r = srv.lib_send({"item": it["id"], "device": did, "icon": True})
                bad = judge(it, d, r or {}, it)
            except ValueError as e:
                msg = str(e)
                # refusals that are right: nothing that device can play, and nothing the hub can make into one
                ok = "can't convert" in msg or "can't play" in msg or "still encrypted" in msg
                bad = [] if ok else [f"refused: {msg}"]
                tally["refused (correctly)" if ok else "refused"] += 1
            tally[f"{d['name']}: {sysid}"] += 1
            tally["sends"] += 1
            if bad:
                key = (did, sysid, bad[0].split(":")[0])
                problems_seen[key] += 1
                examples.setdefault(key, f"{d['name']} <- {it['file']} ({how}): " + "; ".join(bad))
            check(f"{d['name']} <- {it['file']} ({how})", not bad, quiet=True)

print(f"-- {tally['sends']} sends tried ({tally['refused (correctly)']} rightly refused: nothing that device plays)")
for d in devices.values():
    n = sum(v for k, v in tally.items() if k.startswith(d["name"] + ":"))
    print(f"   {d['name']}: {n} sends, " + ", ".join(f"{k.split(': ')[1]} {v}" for k, v in sorted(tally.items()) if k.startswith(d["name"] + ":")))
for key, n in sorted(problems_seen.items(), key=lambda kv: -kv[1]):
    print(f"   x{n} {examples[key]}")
check(f"every game to every device: the right game, in its folder, a file its emulator opens ({tally['sends']} sends)", not problems_seen)

# ---------------------------------------------------------------- the Android app: its list, and what it downloads
print("-- the Android app")
srv.app_game_items.__globals__["library_items"] = srv.library_items
lib = srv.device_library()
appbad = []
for g in lib["games"]:
    sysid = g["system"]
    files = EMULATOR_FILES["android"].get(sysid, [])
    ext = g.get("convert") or EXT(g["file"])
    if ext not in files:
        appbad.append(f"{g['file']} -> {ext}")
    it = byid[g["id"]]
    others = [x for x in items if x.get("gid") == it.get("gid") and (x.get("part") or "game") == "game"]
    base = min([x for x in others if not srv.app_accepts(sysid) or EXT(x["file"]) in srv.app_accepts(sysid)] or [it],
               key=lambda x: (srv.app_ext_rank(x, srv.app_accepts(sysid)), bool(x.get("unverified")), bool(x.get("uploaded")), x["file"].lower()))
    if it.get("release") != base.get("release"):
        appbad.append(f"{g['file']}: not the release the app always offered ({base['file']})")
print(f"   {len(lib['games'])} games listed for the app")
for b in appbad[:20]:
    print("   " + b)
check("every game the app lists is one its emulators open (or is made into one first), the usual release", not appbad)

print(f"\nRESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

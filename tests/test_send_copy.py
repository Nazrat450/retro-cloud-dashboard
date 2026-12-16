"""Which copy of a game goes to which device: the right game, in a file that device's emulator plays.

When nobody picks a copy, the dashboard sends each device "the best copy" (server best_copy, the page's bestFor in
the send window, the app's list in device_library). This checks, for every game with several copies, every kind of
device (the 3DS that installs .cia files, Azahar on a PC and a phone, a Syncthing PC, the RG35XX, the Android app) and
every mix of which copies RetroAchievements unlocks achievements with:

  - the copy is always the same release as the default one: never another region, language, title ID, hack, demo,
    prototype or trimmed dump, even when that's the only one with achievements;
  - the file that's finally sent (after pick_format: a twin in the right format, or a conversion) plays on the device;
  - a copy that plays there and unlocks achievements wins when there is one; with nothing known, nothing changes;
  - the page's send window picks exactly what the hub would (the real bestFor from index.html, run in node);
  - a copy someone picked by hand goes as it is (or its own format twin);
  - lib_send end to end: what's queued for each device, sent or converted.

A synthetic library always runs. With RC_HUB_DATA pointing at a copy of the hub's config.json, data/library-ids.json
and data/library-converted.json, the real library is checked the same way (tests/_hub_library.py rebuilds it).
"""
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "dashboard"))
sys.path.insert(0, HERE)
from _sandbox import load_server  # noqa: E402
import romgroups  # noqa: E402

fails = 0
counted = {"checks": 0}


def check(name, cond, quiet=False):
    global fails
    counted["checks"] += 1
    if not cond or not quiet:
        print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


ROOT = tempfile.mkdtemp(prefix="rc-send-")
srv = load_server(os.path.join(ROOT, "dash"))
EXT = lambda f: os.path.splitext(f)[1].lower()  # noqa: E731

# ---------------------------------------------------------------- the devices (as config.json describes them)
APP_3DS = [".3ds", ".cci", ".cxi"]
DEVICES = {
    "N3DS": {"name": "New 3DS (installs .cia)", "accepts": {"3ds": [".cia"]}, "systems": {"3ds": "install", "gba": "/gba", "nds": "/nds"}},
    "PC": {"name": "Gaming PC (Azahar)", "via": "ssh", "accepts": {"3ds": APP_3DS}, "systems": {s: f"F:/{s}" for s in ("3ds", "gba", "gbc", "gb", "nds", "n64", "snes", "nes", "ps1", "ps2", "psp", "gc", "wii", "switch", "smd")}},
    "PHONE": {"name": "Phone (Azahar)", "via": "adb", "accepts": {"3ds": APP_3DS}, "systems": {s: f"/roms/{s}" for s in ("3ds", "gba", "nds", "n64", "ps1", "psp")}},
    "INBOX-AB": {"name": "Friend's PC (Syncthing)", "via": "inbox", "accepts": {"3ds": APP_3DS}, "systems": {s: f"ROMs/{s}" for s in ("3ds", "gba", "nds", "n64", "switch")}},
    "HANDHELD": {"name": "RG35XX (anything)", "via": "samba", "accepts": {}, "systems": {s: f"/roms/{s}" for s in ("gba", "gb", "gbc", "nds", "n64", "snes", "nes", "ps1", "psp", "smd")}},
}


def item(system, file, gid, **kw):
    it = {"id": f"{system}/{file}", "system": system, "file": file, "rel": file, "name": romgroups.strip_tags(os.path.splitext(file)[0]),
          "gid": gid, "part": "game", "size": 1000, "key": f"{system}:{gid}"}
    it["label"] = romgroups.file_label(file)
    it.update(kw)
    return it


def synthetic():
    t = "0004000000055e00"
    lib = [
        # 3DS: the original .cia and the .3ds the hub made from it (same title ID), an update, a DLC
        item("3ds", "Pokemon Y (0004000000055E00).cia", "3ds:" + t, tid=t),
        item("3ds", "Pokemon Y (0004000000055E00).3ds", "3ds:" + t, tid=t, convertedFrom="3ds/Pokemon Y (0004000000055E00).cia"),
        item("3ds", "Pokemon Y Update (0004000E00055E00) (v1.5).cia", "3ds:" + t, tid="0004000e00055e00", part="update"),
        item("3ds", "Pokemon Y DLC (0004008C00055E00).cia", "3ds:" + t, tid="0004008c00055e00", part="dlc"),
        # 3DS: only a .cia (Azahar needs it converted), and only a .3ds (the 3DS needs it converted)
        item("3ds", "Harvest Moon (0004000000099C00).cia", "3ds:0004000000099c00", tid="0004000000099c00"),
        item("3ds", "Zelda (0004000000177000).3ds", "3ds:0004000000177000", tid="0004000000177000"),
        # GBA: two English releases, a second dump, a hack, an unlisted dump, a Japanese one, a translation
        item("gba", "Pokemon - FireRed Version (USA, Europe) (Rev 1).gba", "gba:firered"),
        item("gba", "Pokemon - FireRed Version (USA, Europe).gba", "gba:firered"),
        item("gba", "Pokemon - FireRed Version (USA).gba", "gba:firered"),
        item("gba", "Pocket Monsters - FireRed (Japan).gba", "gba:firered"),
        item("gba", "Pocket Monsters - FireRed (Japan) [T-En by Someone].gba", "gba:firered"),
        item("gba", "Pokemon FireRed Kaizo.gba", "gba:firered", basedOn={"game": "Pokemon - FireRed Version"}),
        item("gba", "Pokemon - FireRed Version (USA, Europe) (Rev 1) [b1].gba", "gba:firered"),
        # N64: regions, languages, revisions, a second dump, a beta, a kiosk demo, an unlisted dump
        item("n64", "Excitebike 64 (USA).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (USA) (Rev A).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (USA) (Rev A).z64", "n64:excitebike"),
        item("n64", "Excitebike 64 (Europe).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (Europe) (2).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (Japan).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (USA) (Demo) (Kiosk).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (Europe) (Beta).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (Germany).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (Europe) (En,Fr,De).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (Europe) (Proto 2).n64", "n64:excitebike"),
        item("n64", "Excitebike 64 (Europe) (Hi-Res Pack).n64", "n64:excitebike", label="Europe, Hi-Res Pack, not the No-Intro dump (trimmed or patched)"),
        # PS1: a .cue and a .chd of the same disc, and another region
        item("ps1", "Crash Bandicoot (Europe).cue", "ps1:crash"),
        item("ps1", "Crash Bandicoot (Europe).chd", "ps1:crash"),
        item("ps1", "Crash Bandicoot (USA).chd", "ps1:crash"),
        # Switch: an .nsp and an .xci of one game (same title ID), and another title ID in the group
        item("switch", "Pokemon Legends Arceus [01001F5010DFA000].nsp", "switch:arceus", tid="01001f5010dfa000"),
        item("switch", "Pokemon Legends Arceus [01001F5010DFA000].xci", "switch:arceus", tid="01001f5010dfa000"),
        item("switch", "Pokemon Legends Arceus (Korea) [0100E1A0127DA000].nsp", "switch:arceus", tid="0100e1a0127da000"),
        # NDS: plain file names (no tags at all)
        item("nds", "Pokemon HeartGold.nds", "nds:hg"),
        item("nds", "Pokemon HeartGold (USA).nds", "nds:hg"),
        item("nds", "Pokemon HeartGold copy.nds", "nds:hg"),
    ]
    for it in lib:
        it["release"] = romgroups.release(it)
    return lib


# ---------------------------------------------------------------- the release rule itself
print("-- which copies are the same release")
R = romgroups.release
same = lambda a, b: R({"file": a}) == R({"file": b})  # noqa: E731
for a, b, want in (
        ("Excitebike 64 (USA).n64", "Excitebike 64 (USA) (Rev A).z64", True),
        ("Excitebike 64 (Europe).n64", "Excitebike 64 (Europe) (2).n64", True),
        ("Excitebike 64 (USA).n64", "Excitebike 64 (Europe).n64", False),
        ("Excitebike 64 (Europe).n64", "Excitebike 64 (Germany).n64", False),
        ("Excitebike 64 (Europe).n64", "Excitebike 64 (Europe) (En,Fr,De).n64", False),
        ("Excitebike 64 (Europe) (En,Fr,De).n64", "Excitebike 64 (Europe) (De,En,Fr) (2).n64", True),
        ("Excitebike 64 (USA).n64", "Excitebike 64 (USA) (Demo) (Kiosk).n64", False),
        ("Excitebike 64 (Europe).n64", "Excitebike 64 (Europe) (Beta).n64", False),
        ("Excitebike 64 (Europe).n64", "Excitebike 64 (Europe) (Proto 2).n64", False),
        ("Pokemon (USA, Europe).gba", "Pokemon (Europe, USA).gba", True),
        ("Pokemon (USA, Europe).gba", "Pokemon (USA).gba", False),
        ("Pokemon (Japan).gba", "Pokemon (Japan) [T-En by X].gba", False),
        ("Pokemon (USA).gba", "Pokemon (USA) [!].gba", True),
        ("Pokemon (USA).gba", "Pokemon (USA) [b1].gba", False),
        ("Pokemon (USA).gba", "Pokemon (USA) [h1C].gba", False),
        ("Pokemon (USA).gba", "Pokemon (USA) [a1].gba", True),
        ("Harvest Moon (E) (v0.0.0).standard.cia", "Harvest Moon (Europe).3ds", True),
        ("Game (Hong Kong).nds", "Game (Hong Kong) (Rev 1).nds", True),
        ("Game.nds", "Game (USA).nds", False),
        ("Game.nds", "Game copy.nds", True),
        ("Game (Rev 1) (Virtual Console).n64", "Game.n64", True),   # other tags don't make it another game
        ("Pokemon (USA) [h2+C].gba", "Pokemon (USA).gba", False),
        ("Glover 2 (USA) (Proto).n64", "Glover 2 (USA) (Proto) (early).n64", False),   # two prototype builds
        ("Glover 2 (USA) (Proto).n64", "Glover 2 (USA) (Proto).z64", True),
        ("Glover 2 (USA) (Proto) (2).n64", "Glover 2 (USA) (Proto).n64", True),
        ("Story (JAP) [010017301007E000].nsp", "Story (Japan) [010017301007E000].nsz", True)):
    check(f"{'same' if want else 'different'}: {a} / {b}", same(a, b) == want)
check("a different title ID is a different release (another region's 3DS game: its saves live elsewhere)",
      R({"file": "Y.cia", "tid": "0004000000055E00"}) != R({"file": "Y.cia", "tid": "0004000000055D00"})
      and R({"file": "Y.cia", "tid": "0004000000055E00"}) == R({"file": "Y.3ds", "tid": "0004000000055e00"}))
check("a hack, or a dump that isn't the No-Intro one, is never the game itself",
      R({"file": "X.gba", "basedOn": {"game": "X"}}) != R({"file": "X.gba"}) and R({"file": "X.gba", "unverified": True}) != R({"file": "X.gba"})
      and R({"file": "X.gba", "label": "USA, not a No-Intro listed dump"}) != R({"file": "X.gba", "label": "USA"}))
check("unlisted dumps (hacks of unknown version) only stand in for the very same name",
      R({"file": "Smash Remix.z64", "unverified": True}) != R({"file": "Smash_Remix_1.5.2.z64", "unverified": True})
      and R({"file": "Smash Remix.z64", "unverified": True}) == R({"file": "Smash Remix.n64", "unverified": True}))
check("finish() gives every library file its release", all("release" in it for it in romgroups.finish([{"system": "gba", "file": "A (USA).gba", "gid": "g", "size": 1, "name": "A"}])))


# ---------------------------------------------------------------- the page's own bestFor, run in node
def page_best_for():
    html = open(os.path.join(os.path.dirname(HERE), "dashboard", "static", "index.html"), encoding="utf-8").read()
    ext = re.search(r"  const extOf = .*?;\n", html).group(0)
    m = re.search(r"  const bestFor = \(cs, d, x0\) => \{\n.*?\n  \};\n", html, re.S)
    return ext + m.group(0)


JS = page_best_for()


def run_page(cases):
    """cases: [{cs, d, x0, sup}] -> the id bestFor picks for each, in one node run."""
    src = os.path.join(ROOT, "cases.json")
    json.dump(cases, open(src, "w", encoding="utf-8"))
    prog = ("const fs = require('fs'); let sup = {};\n" + JS +
            "const cases = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));\n"
            "process.stdout.write(JSON.stringify(cases.map(k => { sup = k.sup; return bestFor(k.cs, k.d, k.x0).id; })));\n")
    js = os.path.join(ROOT, "page.js")
    open(js, "w", encoding="utf-8").write(prog)
    out = subprocess.run(["node", js, src], capture_output=True, encoding="utf-8", timeout=600)   # names like "Pokémon"
    if out.returncode:
        raise RuntimeError(out.stderr)
    return json.loads(out.stdout)


# ---------------------------------------------------------------- the hub's side, wired to a library and devices
class FakeRA:
    sup = {}

    def copies(self, gid):
        return dict(self.sup)


FAKE = FakeRA()


def wire(lib, devices):
    srv.library_items = lambda force=False: lib
    srv.ra = lambda: FAKE
    srv.lib_cfg = lambda: {"devices": devices, "systems": [], "root": ROOT}


def page_default(cs):
    """The send window's default copy (copies() sorted by label, else file name)."""
    return sorted(cs, key=lambda c: (c.get("label") or c["file"]).lower())[0]


def supported_sets(cs, cap):
    """Every mix of which copies unlock achievements (all of them for small games; a fair sample of big ones)."""
    ids = [c["id"] for c in cs]
    if len(ids) <= cap:
        for n in range(len(ids) + 1):
            for combo in itertools.combinations(ids, n):
                yield {i: (i in combo) for i in ids}
    else:
        yield {}
        yield {i: True for i in ids}
        for i in ids:
            yield {j: j == i for j in ids}
            yield {j: j != i for j in ids}
    yield {i: None for i in ids}   # nothing hashed yet


def final_file(it, did, acc):
    """What pick_format makes of it for this device: (the file that's sent, the format it's converted to or None)."""
    try:
        use, conv = srv.pick_format(it, did, accepts=acc)
    except ValueError:
        return None, None
    return use, conv and conv["to"]


def plays(f, acc):
    return not acc or EXT(f) in acc


def matrix(lib, devices, label, cap=6):
    wire(lib, devices)
    groups = {}
    for it in lib:
        if (it.get("part") or "game") == "game" and it.get("gid"):
            groups.setdefault(it["gid"], []).append(it)
    cases, expect = [], []
    for gid, cs in sorted(groups.items()):
        if len(cs) < 2:
            continue
        x0 = page_default(cs)
        for did, d in devices.items():
            if cs[0]["system"] not in d["systems"]:
                continue
            acc = srv.device_accepts(did, cs[0]["system"])
            for sup in supported_sets(cs, cap):
                FAKE.sup = sup
                py = srv.best_copy(x0, did)
                cases.append({"cs": cs, "d": {"accepts": d.get("accepts") or {}}, "x0": x0, "sup": {k: v for k, v in sup.items() if v is not None}})
                expect.append((gid, did, x0, py, sup, acc, cs))
    picks = run_page(cases)
    bad = {}
    for (gid, did, x0, py, sup, acc, cs), page in zip(expect, picks):
        FAKE.sup = sup
        why = []
        if page != py["id"]:
            why.append(f"page picks {page}, hub {py['id']}")
        if py.get("release") != x0.get("release") or py["gid"] != gid or py["system"] != x0["system"] or (py.get("part") or "game") != "game":
            why.append(f"another release: {py['file']} for {x0['file']}")
        same = [c for c in cs if c.get("release") == x0.get("release")]
        good_here = [c for c in same if plays(c["file"], acc) and sup.get(c["id"]) is True]
        if good_here and not (plays(py["file"], acc) and sup.get(py["id"]) is True):
            why.append(f"{py['file']} sent though {good_here[0]['file']} plays there and unlocks achievements")
        if not any(sup.get(c["id"]) for c in same) and plays(x0["file"], acc) and py["id"] != x0["id"]:
            why.append(f"nothing known about achievements, yet {py['file']} went instead of {x0['file']}")
        use, conv = final_file(py, did, acc)
        use0, _ = final_file(x0, did, acc)
        if use0 is not None and use is None:
            why.append(f"{py['file']} can't be sent there but {x0['file']} could")
        if use is not None:
            sent = conv or EXT(use["file"])
            if acc and sent not in acc and srv.makes_cci(use):
                why.append(f"{use['file']} ({sent}) doesn't play there (it plays {acc})")
            if use.get("release") != x0.get("release") or use["gid"] != gid:
                why.append(f"pick_format swapped to another release: {use['file']}")
        key = (gid, did)
        check(f"{label}: {gid} to {did} with {sum(1 for v in sup.values() if v)} supported", not why, quiet=True)
        if why:
            bad.setdefault(key, why)
    for (gid, did), why in sorted(bad.items())[:25]:
        print(f"    {gid} -> {did}: " + "; ".join(why))
    return len(cases), len(bad)


# ---------------------------------------------------------------- the synthetic library
print("-- every game, every device, every mix of supported copies (a made-up library with the awkward cases)")
LIB = synthetic()
n, bad = matrix(LIB, DEVICES, "synthetic", cap=7)
check(f"{n} sends checked: right release, plays there, prefers achievements, page == hub", bad == 0)

by = {it["file"]: it for it in LIB}
bare = [{k: v for k, v in it.items() if k != "release"} for it in LIB if it["gid"] == "gba:firered"]
got = run_page([{"cs": bare, "d": {"accepts": {}}, "x0": bare[2], "sup": {c["id"]: True for c in bare if c is not bare[2]}}])
check("the page before the library was rescanned (no release keys yet): the default copy, nothing swapped", got == [bare[2]["id"]])


def best(file, did, sup_files=(), acc=None):
    x0 = by[file]
    FAKE.sup = {by[f]["id"]: True for f in sup_files}
    wire(LIB, DEVICES)
    return srv.best_copy(x0, did, accepts=acc)["file"]


print("-- the cases by name")
check("3DS: Azahar (PC) gets the .3ds, the 3DS that installs gets the .cia",
      best("Pokemon Y (0004000000055E00).cia", "PC") == "Pokemon Y (0004000000055E00).3ds"
      and best("Pokemon Y (0004000000055E00).3ds", "N3DS") == "Pokemon Y (0004000000055E00).cia")
check("3DS: updates and DLC never stand in for the game", all(by[f]["part"] != "game" for f in by if "Update" in f or "DLC" in f)
      and best("Pokemon Y (0004000000055E00).cia", "PHONE") == "Pokemon Y (0004000000055E00).3ds")
wire(LIB, DEVICES)
FAKE.sup = {}
use, conv = srv.pick_format(by["Harvest Moon (0004000000099C00).cia"], "PC")
check("3DS: only a .cia, to Azahar: converted to .3ds on the hub", use["file"].endswith(".cia") and conv and conv["to"] == ".3ds")
use, conv = srv.pick_format(by["Zelda (0004000000177000).3ds"], "N3DS")
check("3DS: only a .3ds, to the 3DS: converted to .cia", conv and conv["to"] == ".cia")
check("GBA: the Rev 1 with achievements over the plain copy, same release only",
      best("Pokemon - FireRed Version (USA, Europe).gba", "HANDHELD", ["Pokemon - FireRed Version (USA, Europe) (Rev 1).gba"]) == "Pokemon - FireRed Version (USA, Europe) (Rev 1).gba")
check("GBA: never the Japanese one, even when it's the only one with achievements",
      best("Pokemon - FireRed Version (USA, Europe).gba", "HANDHELD", ["Pocket Monsters - FireRed (Japan).gba"]) == "Pokemon - FireRed Version (USA, Europe).gba")
check("GBA: never a translation, a hack or a bad dump", best("Pokemon - FireRed Version (USA, Europe).gba", "PC",
      ["Pocket Monsters - FireRed (Japan) [T-En by Someone].gba", "Pokemon FireRed Kaizo.gba", "Pokemon - FireRed Version (USA, Europe) (Rev 1) [b1].gba"]) == "Pokemon - FireRed Version (USA, Europe).gba")
check("GBA: (USA) and (USA, Europe) aren't swapped for each other", best("Pokemon - FireRed Version (USA).gba", "HANDHELD",
      ["Pokemon - FireRed Version (USA, Europe) (Rev 1).gba"]) == "Pokemon - FireRed Version (USA).gba")
check("N64: Europe stays Europe (a second dump with achievements is fine)",
      best("Excitebike 64 (Europe).n64", "HANDHELD", ["Excitebike 64 (Europe) (2).n64"]) == "Excitebike 64 (Europe) (2).n64"
      and best("Excitebike 64 (Europe).n64", "HANDHELD", ["Excitebike 64 (USA).n64", "Excitebike 64 (Japan).n64", "Excitebike 64 (Germany).n64"]) == "Excitebike 64 (Europe).n64")
check("N64: never the beta, the prototype, the kiosk demo, the other-language or the patched one",
      best("Excitebike 64 (Europe).n64", "PC", ["Excitebike 64 (Europe) (Beta).n64", "Excitebike 64 (Europe) (Proto 2).n64", "Excitebike 64 (Europe) (En,Fr,De).n64",
                                                 "Excitebike 64 (Europe) (Hi-Res Pack).n64"]) == "Excitebike 64 (Europe).n64"
      and best("Excitebike 64 (USA).n64", "PC", ["Excitebike 64 (USA) (Demo) (Kiosk).n64"]) == "Excitebike 64 (USA).n64")
check("N64: a revision of the same region with achievements (and a tie broken by file name)",
      best("Excitebike 64 (USA).n64", "HANDHELD", ["Excitebike 64 (USA) (Rev A).n64", "Excitebike 64 (USA) (Rev A).z64"]) == "Excitebike 64 (USA) (Rev A).n64")
check("PS1: the .chd of the same disc if it's the one with achievements, never the USA disc",
      best("Crash Bandicoot (Europe).cue", "PC", ["Crash Bandicoot (Europe).chd"]) == "Crash Bandicoot (Europe).chd"
      and best("Crash Bandicoot (Europe).cue", "PC", ["Crash Bandicoot (USA).chd"]) == "Crash Bandicoot (Europe).cue")
check("Switch: .nsp and .xci of one title ID are the same game; the Korean title ID never stands in",
      best("Pokemon Legends Arceus [01001F5010DFA000].nsp", "PC", ["Pokemon Legends Arceus [01001F5010DFA000].xci"]) == "Pokemon Legends Arceus [01001F5010DFA000].xci"
      and best("Pokemon Legends Arceus [01001F5010DFA000].nsp", "PC", ["Pokemon Legends Arceus (Korea) [0100E1A0127DA000].nsp"]) == "Pokemon Legends Arceus [01001F5010DFA000].nsp")
check("NDS: a plain-named copy never swaps to one marked (USA)", best("Pokemon HeartGold.nds", "HANDHELD", ["Pokemon HeartGold (USA).nds"]) == "Pokemon HeartGold.nds")
check("nothing known about achievements: the default copy goes, as before", best("Excitebike 64 (USA).n64", "HANDHELD") == "Excitebike 64 (USA).n64")

# ---------------------------------------------------------------- lib_send end to end
print("-- lib_send: what's queued for each device")
sent = []
srv.queue_send = lambda it, d, body: sent.append(("send", it["file"], d["id"])) or {"ok": True}
srv.queue_convert = lambda it, d, conv, then=None: sent.append(("convert", it["file"], d["id"], conv["to"])) or {"id": "j"}
srv.ready_for_emulators = lambda it, src=None: None
srv.lib_device = lambda did: dict(DEVICES[did], id=did)
srv.lib_system = lambda sid: {"id": sid, "name": sid}
wire(LIB, DEVICES)


def send(file, did, auto=False, sup_files=()):
    FAKE.sup = {by[f]["id"]: True for f in sup_files}
    sent.clear()
    r = srv.lib_send({"item": by[file]["id"], "device": did, "auto": auto})
    return (sent[0] if sent else None), r


s, _ = send("Pokemon Y (0004000000055E00).cia", "PC")
check("picked the .cia, to Azahar on the PC: its .3ds twin goes (no conversion)", s == ("send", "Pokemon Y (0004000000055E00).3ds", "PC"))
s, _ = send("Pokemon Y (0004000000055E00).3ds", "N3DS")
check("picked the .3ds, to the 3DS: the .cia twin goes", s == ("send", "Pokemon Y (0004000000055E00).cia", "N3DS"))
s, r = send("Pokemon Y (0004000000055E00).cia", "INBOX-AB")
check("a Syncthing PC with Azahar: the game as the .3ds it plays", s == ("send", "Pokemon Y (0004000000055E00).3ds", "INBOX-AB"))
s, r = send("Pokemon Y Update (0004000E00055E00) (v1.5).cia", "INBOX-AB")
check("... and an update goes Azahar's own way (updates_wanted): nothing queued here", s is None and r.get("auto"))
s, _ = send("Harvest Moon (0004000000099C00).cia", "PHONE")
check("only a .cia, to the phone's Azahar: converted to .3ds first", s == ("convert", "Harvest Moon (0004000000099C00).cia", "PHONE", ".3ds"))
s, _ = send("Pokemon - FireRed Version (USA).gba", "HANDHELD", sup_files=["Pocket Monsters - FireRed (Japan).gba"])
check("picked by hand: exactly that copy, whatever has achievements", s == ("send", "Pokemon - FireRed Version (USA).gba", "HANDHELD"))
s, _ = send("Pokemon - FireRed Version (USA, Europe).gba", "HANDHELD", auto=True, sup_files=["Pokemon - FireRed Version (USA, Europe) (Rev 1).gba"])
check("nobody picked: the same release with achievements", s == ("send", "Pokemon - FireRed Version (USA, Europe) (Rev 1).gba", "HANDHELD"))
s, _ = send("Pokemon - FireRed Version (USA, Europe).gba", "HANDHELD", auto=True, sup_files=["Pocket Monsters - FireRed (Japan).gba"])
check("nobody picked, only the Japanese copy has achievements: still the English one", s == ("send", "Pokemon - FireRed Version (USA, Europe).gba", "HANDHELD"))
s, _ = send("Pokemon Y (0004000000055E00).cia", "PHONE", auto=True)
check("nobody picked, a 3DS game to the phone: the .3ds", s == ("send", "Pokemon Y (0004000000055E00).3ds", "PHONE"))
for did in DEVICES:
    for f in by:
        it = by[f]
        if (it.get("part") or "game") != "game" or it["system"] not in DEVICES[did]["systems"]:
            continue
        for auto in (False, True):
            try:
                s, r = send(f, did, auto=auto)
            except ValueError as e:
                s, r = ("refused", str(e)), {}
            acc = srv.device_accepts(did, it["system"])
            if s and s[0] == "send":
                out = by[s[1]]
                ok = out["release"] == it["release"] and (plays(out["file"], acc) or not srv.makes_cci(out))
            elif s and s[0] == "convert":
                ok = by[s[1]]["release"] == it["release"] and s[3] in (acc or [s[3]])
            else:
                ok = bool(r.get("auto")) or s is not None and s[0] == "refused" and "can't" in s[1]
            check(f"lib_send {f} -> {did} ({'auto' if auto else 'picked'}): {s}", ok, quiet=True)
print(f"  lib_send: every copy to every device, picked and not: checked ({counted['checks']} checks so far)")

# ---------------------------------------------------------------- the app's list (device_library)
print("-- the Android app's list: one file per game")
srv.app_game_items = lambda: {(it["system"], it["gid"]): [x for x in LIB if x["gid"] == it["gid"] and (x.get("part") or "game") == "game"]
                              for it in LIB if (it.get("part") or "game") == "game"}
srv.lib_cfg = lambda: {"devices": DEVICES, "root": ROOT, "systems": [{"id": s, "name": s} for s in ("3ds", "gba", "n64", "ps1", "nds", "switch")]}
srv.public_cfg = lambda: {"url": ""}
srv.device_game = lambda it, files=None, convert=None: dict({"id": it["id"], "gid": it["gid"], "file": it["file"], "system": it["system"], "name": it["name"]},
                                                           **({"convert": convert} if convert else {}))


def app_pick(gid, sup_files=()):
    FAKE.sup = {by[f]["id"]: True for f in sup_files}
    for g in srv.device_library()["games"]:
        if g["gid"] == gid:
            return g["file"], g.get("convert")


FAKE.sup = {}
base = {g["gid"]: g["file"] for g in srv.device_library()["games"]}
check("3DS for the app (Azahar): the .3ds", app_pick("3ds:0004000000055e00")[0].endswith(".3ds"))
check("only a .cia: offered, made into a .3ds first", app_pick("3ds:0004000000099c00") == ("Harvest Moon (0004000000099C00).cia", ".3ds"))
for gid in sorted(base):
    rel0 = next(x for x in LIB if x["file"] == base[gid])["release"]
    others = [x["file"] for x in LIB if x["gid"] == gid and (x.get("part") or "game") == "game"]
    for f in others:
        got = app_pick(gid, [f])[0]
        g = next(x for x in LIB if x["file"] == got)
        want = f if by[f]["release"] == rel0 and plays(f, srv.app_accepts(by[f]["system"])) else base[gid]
        check(f"app list {gid}: {f} supported -> {got}", g["release"] == rel0 and got == want, quiet=True)
print("  the app: the same release as before, the copy with achievements when there is one")

# ---------------------------------------------------------------- the real library (a copy of the hub's records)
HUB = os.environ.get("RC_HUB_DATA")
if HUB and os.path.isdir(HUB):
    import _hub_library
    print(f"-- the real library ({HUB})")
    cfg, real, info = _hub_library.load(srv, HUB)
    devs = {}
    for did, dc in cfg["library"]["devices"].items():
        devs[did] = {"name": dc.get("name"), "via": dc.get("via"), "accepts": dc.get("accepts") or {},
                     "systems": dc.get("systems") or {s["id"]: s["id"] for s in cfg["library"]["systems"]}}
    devs["APP"] = {"name": "the Android app", "accepts": {"3ds": APP_3DS}, "systems": {s["id"]: s["id"] for s in cfg["library"]["systems"]}}
    n, bad = matrix(real, devs, "real", cap=5)
    multi = len({it["gid"] for it in real if sum(1 for x in real if x.get("gid") == it.get("gid") and (x.get("part") or "game") == "game") > 1})
    check(f"real library: {multi} games with several copies x {len(devs)} devices, {n} sends checked", bad == 0)
    splits = {}
    for it in real:
        if (it.get("part") or "game") == "game":
            splits.setdefault(it["gid"], set()).add(it["release"])
    print(f"  ({sum(1 for v in splits.values() if len(v) > 1)} real games have copies of more than one release: those never stand in for each other)")
else:
    print("-- (the real library isn't checked: set RC_HUB_DATA to a copy of the hub's records)")

print(f"\n{counted['checks']} checks")
print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

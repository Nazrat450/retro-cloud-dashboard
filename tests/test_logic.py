"""The dashboard's plain logic, piece by piece, in a sandbox: how games get their names (3DS title list, ROM headers,
GameCube / Wii / Switch save files), how cover art is matched on SteamGridDB (stood in for), what's read from inside ROM
files, and the helpers behind 3DS whole-folder saves.

    python tests/test_logic.py
"""
import io
import json
import os
import re
import struct
import sys
import tempfile
import shutil
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ROOT = tempfile.mkdtemp(prefix="rc-logic-test-")
sys.path.insert(0, HERE)
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)
server.conf_root = lambda: os.path.join(ROOT, "conflicts")
real_sgdb = server.sgdb   # stood in for further down; the real one is tested at the end
sys.path[:0] = [os.path.join(REPO, "bridges", "hub"), os.path.join(REPO, "bridges", "lib")]
import threeds_saves   # noqa: E402

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


print("3DS game names")
check("a 3DS game is named from the 3DS title list by its title ID", server.TITLES.lookup("3ds", "00171100") == "Pokémon Blue Version")
check("  'Legend of Zelda, The' style names are turned round", server.TITLES.lookup("3ds", "00125600") == "The Legend of Zelda: Majora's Mask 3D")
server.CFG.local.setdefault("groupNames", {})["3ds:0004000000171100"] = "Blue (my copy)"
check("  a rename on the ROMs tab wins", server.TITLES.lookup("3ds", "00171100") == "Blue (my copy)")
del server.CFG.local["groupNames"]["3ds:0004000000171100"]
lib3, libsw = os.path.join(ROOT, "Nintendo 3DS"), os.path.join(ROOT, "Nintendo Switch")
ncsd = bytearray(0x200)
ncsd[0x100:0x104] = b"NCSD"
struct.pack_into("<Q", ncsd, 0x108, 0x0004000000ABCD00)
put(os.path.join(lib3, "0004000000ABCD00 Made Up Game (CTR-P-XXXX) (E) (v0.0.0).standard.3ds"), bytes(ncsd))
put(os.path.join(libsw, "Some Switch Game [0100AAAA00001000][v0].nsp"), b"")
put(os.path.join(libsw, "Some Switch Game DLC [0100AAAA00002001][v0].nsp"), b"")
server.CFG.base["titleLibraries"] = [{"kind": "3ds-headers", "path": lib3}, {"kind": "switch-brackets", "path": libsw}]
server.TITLES.rebuild()
check("a game not in the list is named from its NAS file, without GodMode9's title ID and '.standard'",
      server.TITLES.lookup("3ds", "00abcd00") == "Made Up Game")
check("a Switch game is named from its NAS file's [title ID]; its DLC isn't taken for the game",
      server.TITLES.lookup("switch", "0100aaaa00001000") == "Some Switch Game")

print("Names read from inside save files")
gci = bytearray(0x40 + 0x200)
struct.pack_into(">I", gci, 0x3C, 0x100)
gci[0x40 + 0x100:0x40 + 0x100 + 15] = b"Wind Waker Save"
check("GameCube .gci: the game's own save comment", server.gci_title(put(os.path.join(ROOT, "gc", "x.gci"), bytes(gci))) == "Wind Waker Save")
check("  a .gci without a readable comment gives no name (the file name is used)", server.gci_title(put(os.path.join(ROOT, "gc", "y.gci"), b"\0" * 0x60)) is None)


def sfo(entries):
    """A PARAM.SFO: header, index, key table, data table (as PPSSPP and the PSP write them)."""
    keys, data, index = b"", b"", b""
    for k, v in entries:
        vb = v.encode() + b"\0"
        index += struct.pack("<HHIII", len(keys), 0x0204, len(vb), len(vb) + 3 & ~3, len(data))
        keys += k.encode() + b"\0"
        data += vb + b"\0" * ((len(vb) + 3 & ~3) - len(vb))
    kt = 20 + len(index)
    dt = kt + len(keys) + (-len(keys)) % 4
    return b"\0PSF" + struct.pack("<IIII", 0x0101, kt, dt, len(entries)) + index + keys + b"\0" * ((-len(keys)) % 4) + data


psp = put(os.path.join(ROOT, "psp", "ULUS10336DATA00", "PARAM.SFO"), sfo([("CATEGORY", "MS"), ("SAVEDATA_TITLE", "Chapter 3"), ("TITLE", "Crisis Core: Final Fantasy VII")]))
def _rom(name, data):
    return put(os.path.join(ROOT, "same", name), data)


def _cart(system, code, title):
    if system == "nds":
        h = bytearray(0x200); h[0:12] = title.ljust(12, b"\0"); h[0x0C:0x10] = code
    elif system == "gba":
        h = bytearray(0x200); h[0xA0:0xAC] = title.ljust(12, b"\0"); h[0xAC:0xB0] = code
    else:   # gb
        h = bytearray(0x200); h[0x134:0x143] = title.ljust(15, b"\0")
    return bytes(h)


sg = server.same_game
check("Replace checks it's the same game by what's inside: the cartridge's game code (a hack's update keeps it)",
      sg("gba", _rom("a.gba", _cart("gba", b"BPRE", b"POKEMON FIRE")), _rom("b.gba", _cart("gba", b"BPRE", b"WATER BLUE")))["same"] is True
      and sg("gba", _rom("c.gba", _cart("gba", b"BPRE", b"X")), _rom("d.gba", _cart("gba", b"AXVE", b"X")))["same"] is False
      and sg("nds", _rom("e.nds", _cart("nds", b"IPKE", b"POKEMON HG")), _rom("f.nds", _cart("nds", b"IPGE", b"POKEMON SS")))["same"] is False)
check("  Game Boy: by its title", sg("gb", _rom("g.gb", _cart("gb", b"", b"TETRIS")), _rom("h.gb", _cart("gb", b"", b"TETRIS")))["same"] is True
      and sg("gb", _rom("i.gb", _cart("gb", b"", b"TETRIS")), _rom("j.gb", _cart("gb", b"", b"KIRBY")))["same"] is False)
real_identify = server.romgroups.identify
fake = {}
server.romgroups.identify = lambda system, path: fake[path]
fake.update({"3a": {"tid": "0004000000055d00"}, "3b": {"tid": "0004000E00055D00"}, "3c": {"tid": "0004000000164800"},
             "ga": {"discId": "GZLE01"}, "gb": {"discId": "GZLP01"}, "gc": {"discId": "GALE01"},
             "sa": {"titles": [{"tid": "0100F43008C44000"}]}, "sb": {"titles": [{"tid": "0100F43008C44800"}]}, "sc": {"titles": [{"tid": "01006F8002326000"}]},
             "pa": {}, "pb": {}})
check("  3DS: by title ID (an update is the same game); GameCube/Wii: by disc ID, any region; Switch: by title",
      sg("3ds", "3a", "3b")["same"] is True and sg("3ds", "3a", "3c")["same"] is False
      and sg("gc", "ga", "gb")["same"] is True and sg("gc", "ga", "gc")["same"] is False
      and sg("switch", "sa", "sb")["same"] is True and sg("switch", "sa", "sc")["same"] is False
      and sg("switch", "sa", "sc")["old"] == "0100F43008C44000")
check("  a console it can't read says it couldn't tell (and lets it through)", sg("ps1", "pa", "pb") == {"old": "unknown", "new": "unknown", "same": None})
server.romgroups.identify = real_identify
check("compressed answers only for browsers that take gzip (q=0 means no)",
      server.accepts_gzip("gzip, deflate, br") and server.accepts_gzip("br;q=1, gzip;q=0.5") and server.accepts_gzip("*")
      and not server.accepts_gzip("gzip;q=0") and not server.accepts_gzip("br") and not server.accepts_gzip(None))
check("PSP: the game's name from its save's PARAM.SFO", server.sfo_title(psp) == "Crisis Core: Final Fantasy VII")
check("  something that isn't one, or has no title, gives no name", server.sfo_title(put(os.path.join(ROOT, "psp", "x.sfo"), b"nope" * 8)) is None
      and server.sfo_title(put(os.path.join(ROOT, "psp", "y.sfo"), sfo([("CATEGORY", "MS")]))) is None
      and server.sfo_title(os.path.join(ROOT, "psp", "missing.sfo")) is None
      and server.sfo_title(put(os.path.join(ROOT, "psp", "z.sfo"), b"\0PSF" + b"\xff" * 4)) is None)
pplat = next(x for x in server.CFG.platforms() if x["id"] == "psp")
prule = pplat["files"][0]
pm = server.re.search(prule["re"], "ULUS10336DATA00/DATA.BIN")
check("  every save folder of a game is one game, named by the game",
      server.resolve_game(pplat, prule, pm, "ULUS10336DATA00/DATA.BIN", os.path.join(ROOT, "psp")) == ("ulus10336", "Crisis Core: Final Fantasy VII"))
pm2 = server.re.search(prule["re"], "NPUH10000SAVE/DATA.BIN")
check("  one with no readable name still shows, by its game ID",
      server.resolve_game(pplat, prule, pm2, "NPUH10000SAVE/DATA.BIN", os.path.join(ROOT, "psp")) == ("npuh10000", "PSP game NPUH10000"))
gplat = next(x for x in server.CFG.platforms() if x["id"] == "gc")
grule = gplat["files"][0]
def gci_game(rel):
    return server.resolve_game(gplat, grule, server.re.search(grule["re"], rel), rel, os.path.join(ROOT, "gc"))
check("GameCube: a mod's own memory card files are the mod's game, keyed like its ROM (Melee ACE Build keeps GALE)",
      gci_game("USA/Card A/01-GALE-SuperSmashBrosAce.gci") == ("supersmashbrosmeleeacebuild", "Super Smash Bros. Melee - ACE Build")
      and gci_game("USA/Card A/01-GALE-aksave.gci")[0] == "supersmashbrosmeleeacebuild")
check("  the real game's file stays the real game's", gci_game("USA/Card A/01-GALE-SuperSmashBros0110290334.gci")[0] == "GALE")
tplat = next(x for x in server.CFG.platforms() if x["id"] == "3ds")
Z = "Nintendo 3DS/" + "0" * 32 + "/" + "0" * 32
for t in ("00055d00", "0011c400"):
    os.makedirs(os.path.join(ROOT, "3ds", *Z.split("/"), "title", "00040000", t, "data"), exist_ok=True)
def ext_game(rel):
    rule = next(r for r in tplat["files"] if server.re.search(r["re"], rel))
    return server.resolve_game(tplat, rule, server.re.search(rule["re"], rel), rel, os.path.join(ROOT, "3ds"))[0]
check("3DS extra data is part of its game's save (its ID is the middle of the title ID: Pokemon X/Y)",
      ext_game(Z + "/extdata/00000000/0000055D/user/main") == "00055d00" == ext_game(Z + "/title/00040000/00055d00/data/00000001/main"))
check("  extra data two games share goes with the one whose save is here (Omega Ruby, not Alpha Sapphire)",
      ext_game(Z + "/extdata/00000000/000011C5/icon") == "0011c400")
check("  with no save here, it's still listed under its own game", ext_game(Z + "/extdata/00000000/00001B50/icon") == "001b5000")
srm = next(x for x in server.CFG.platforms() if x["id"] == "snes")
check("SNES, NES, Mega Drive, Master System, Game Gear: RetroArch .srm saves, one per game",
      server.re.search(srm["files"][0]["re"], "Super Metroid (USA).srm").group("name") == "Super Metroid (USA)"
      and not server.re.search(srm["files"][0]["re"], "Super Metroid (USA).state"))
wii = bytearray(0xA0)
wii[:4] = b"WIBN"
t = "Mario Kart Wii".encode("utf-16-be")
wii[0x20:0x20 + len(t)] = t
put(os.path.join(ROOT, "wii", "title", "00010000", "524d4345", "data", "banner.bin"), bytes(wii))
check("Wii: the title in the save's banner.bin", server.wii_title(os.path.join(ROOT, "wii"), "00010000/524d4345") == "Mario Kart Wii")
put(os.path.join(ROOT, "sw", "save", "0000000000000001", "ExtraData0"), struct.pack("<Q", 0x0100ABF008968000))
check("Switch: the game's program ID from the save's ExtraData0", server.switch_program(os.path.join(ROOT, "sw"), "0000000000000001") == "0100abf008968000")
check("PS2: the game serial from a save folder's name", server.ps2_serial("BASLUS-21143DATA") == "SLUS-21143" and server.ps2_serial("notasave") is None)
check("PS2 card art is searched for the game saved on it most recently",
      server.art_query({"name": "Memory Card 1", "contents": [{"title": "Old", "modified": "2026-01-01"}, {"title": "Newer", "modified": "2026-06-01"}]}) == "Newer"
      and server.art_query({"name": "Mario Kart 64"}) == "Mario Kart 64")

print("PS2 memory cards (read like the PS2's own browser)")


def ps2_card(saves):
    """A small but real PCSX2 .ps2 card: superblock, indirect FAT, FAT, a root folder and one folder per save, each with
    an icon.sys holding its title. saves: [(folder name, icon.sys title, icon.sys size)]."""
    CS, clusters, fat, nxt = 1024, {}, {}, [0]

    def alloc(blob):
        n = max(1, -(-len(blob) // CS))
        rels = list(range(nxt[0], nxt[0] + n))
        nxt[0] += n
        for i, r in enumerate(rels):
            clusters[r] = blob[i * CS:(i + 1) * CS].ljust(CS, b"\0")
            fat[r] = rels[i + 1] if i + 1 < n else None
        return rels[0]

    def entry(name, mode, length, cl):
        e = bytearray(512)
        struct.pack_into("<HxxI", e, 0, mode, length)
        struct.pack_into("<I", e, 0x10, cl)
        struct.pack_into("<BBBBBH", e, 0x19, 0, 30, 12, 15, 6, 2005)
        e[0x40:0x40 + len(name)] = name.encode()
        return bytes(e)
    root_entries = []
    for folder, title, size in saves:
        icon = bytearray(size)
        icon[:4] = b"PS2D"
        t = title.encode("shift_jis")
        icon[0xC0:0xC0 + len(t)] = t
        ic = alloc(bytes(icon))
        d = alloc(entry(".", 0x8020, 3, 0) + entry("..", 0x8020, 0, 0) + entry("icon.sys", 0x8010, size, ic))
        root_entries.append(entry(folder, 0x8020, 3, d))
    root = alloc(entry(".", 0x8020, 2 + len(root_entries), 0) + entry("..", 0x8020, 0, 0) + b"".join(root_entries))
    sb = bytearray(CS)
    sb[:28] = b"Sony PS2 Memory Card Format "
    struct.pack_into("<HH", sb, 0x28, 512, 2)
    struct.pack_into("<I", sb, 0x30, 3 + nxt[0])
    struct.pack_into("<III", sb, 0x34, 3, 3 + nxt[0], root)
    struct.pack_into("<I", sb, 0x50, 1)                                    # indirect FAT cluster
    indirect = struct.pack("<I", 2).ljust(CS, b"\0")                         # -> the FAT itself
    fat_c = bytearray(CS)
    for r, n in fat.items():
        struct.pack_into("<I", fat_c, r * 4, 0x80000000 | (0x7FFFFFFF if n is None else n))
    return bytes(sb) + indirect + bytes(fat_c) + b"".join(clusters[r] for r in range(nxt[0]))


serial = next(iter(server.PS2_TITLES))
card = put(os.path.join(ROOT, "ps2", "Mcd001.ps2"),
           ps2_card([(f"BA{serial}GAME", "Some Save", 964), ("MYHOMEBREW", "My Homebrew Save", 964)]))
saves = {s["folder"]: s for s in server.ps2_card_saves(card) or []}
check("every save on the card is listed", set(saves) == {f"BA{serial}GAME", "MYHOMEBREW"})
check("  a game save is named from its serial (PCSX2's game list), its own name kept as a label",
      saves.get(f"BA{serial}GAME", {}).get("title") == server.PS2_TITLES[serial] and saves[f"BA{serial}GAME"]["serial"] == serial)
check("  a save with no known serial is named from its icon.sys, with its date and size",
      saves.get("MYHOMEBREW", {}).get("title") == "My Homebrew Save" and saves["MYHOMEBREW"]["modified"] == "2005-06-15"
      and saves["MYHOMEBREW"]["size"] == 964)
check("a file that isn't a memory card lists nothing", server.ps2_card_saves(put(os.path.join(ROOT, "ps2", "x.ps2"), b"\0" * 4096)) is None)

print("Cover art matching (SteamGridDB stood in for)")
check("search terms drop region tags and turn 'X, The' round",
      server.search_term("Legend of Zelda, The - Majora's Mask 3D (Europe)") == "The Legend of Zelda Majora's Mask 3D")
check("  squashed N64 / save names are also tried spaced out", "Pokemon Sea Glass" in server.query_variants("PokemonSeaGlass"))
check("names that only differ in spacing or accents match", server.similar("Mario Kart 64", "Mariokart64") == 1.0 and server.similar("Pokemon X", "Pokémon X") >= 0.75)
check("  a sequel is never matched to its first game (2 vs none, III vs none)",
      server.similar("Advance Wars 2", "Advance Wars") == 0 and server.similar("Fable III", "Fable") == 0)
HITS = {"Pokemon X": [{"id": 1, "name": "Pokémon X and Y Companion", "types": []},
                      {"id": 2, "name": "Pokémon X", "types": [], "release_date": 1381536000},
                      {"id": 3, "name": "Pokémon X", "types": ["steam"]}],
        "Advance Wars 2": [{"id": 5, "name": "Advance Wars"}]}
server.sgdb = lambda path: next((v for k, v in HITS.items() if path.endswith(server.urllib.parse.quote(k))), []) if "/search/" in path else \
    [{"style": "official", "url": "https://cdn.example/logo.png"}] if path.startswith("/logos/game/2") else []
check("the console release of the exact name is picked, not a companion app or a Steam PC game", server.sgdb_match("3ds:x", "Pokemon X") == (2, "Pokémon X"))
check("  no match is better than a wrong one (no sequel mix-ups)", server.sgdb_match("gba:aw2", "Advance Wars 2") == (None, None))
from PIL import Image   # noqa: E402
png = io.BytesIO()
Image.new("RGBA", (600, 300), (255, 0, 0, 255)).save(png, "PNG")


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


server.urllib.request.urlopen = lambda req, *a, **k: _Reply(png.getvalue())
server.sgdb_key = lambda: "test-key"
server.ART_DIR = os.path.join(ROOT, "art")
rec = server.fetch_art("3ds:00055d00", "Pokemon X")
f = os.path.join(server.ART_DIR, rec.get("file") or "missing")
check("the game's official logo is saved as a small thumbnail for its cartridge label",
      rec.get("status") == "ok" and rec.get("kind") == "logo" and rec.get("sgdb") == 2 and os.path.isfile(f)
      and max(Image.open(f).size) <= 280)
server.sgdb_key = lambda: ""
check("  no SteamGridDB key: nothing is looked up", server.fetch_art("x:y", "Pokemon X")["status"] == "none")

print("Read from inside ROM files")
romid = server.romid
ncch = bytearray(0x200)
ncch[0x100:0x104] = b"NCCH"
check("3DS: an NCCH without the NoCrypto flag is encrypted (emulators can't run it)", romid.n3ds_encrypted(put(os.path.join(ROOT, "e.cxi"), bytes(ncch))) is True)
ncch[0x18F] |= 4
check("  with the flag it's decrypted", romid.n3ds_encrypted(put(os.path.join(ROOT, "d.cxi"), bytes(ncch))) is False)
z64 = bytes(range(16))
v64 = bytearray(z64)
v64[0::2], v64[1::2] = z64[1::2], z64[0::2]
n64 = bytearray(16)
for i in range(4):
    n64[i::4] = z64[3 - i::4]
z = b"\x80\x37\x12\x40" + z64[4:]
check("N64: .v64 (byte-swapped) and .n64 (little-endian) are read in .z64 order",
      romid.n64_bigendian(b"\x37\x80\x40\x12" + bytes(v64[4:])) [:4] == b"\x80\x37\x12\x40"
      and romid.n64_bigendian(b"\x40\x12\x37\x80" + bytes(n64[4:]))[:4] == b"\x80\x37\x12\x40" and romid.n64_bigendian(z) == z)
gc = b"GZLE01" + b"\0" * 0x8060
check("GameCube/Wii: the game ID from a plain disc image", romid.disc_id(put(os.path.join(ROOT, "g.iso"), gc)) == "GZLE01")
wbfs = bytearray(0x8060)
wbfs[:4] = b"WBFS"
wbfs[0x200:0x206] = b"RMCP01"
check("  and from a .wbfs", romid.disc_id(put(os.path.join(ROOT, "w.wbfs"), bytes(wbfs))) == "RMCP01")
check("  a file that isn't a disc image has none", romid.disc_id(put(os.path.join(ROOT, "x.iso"), b"hello" * 100)) is None)
wad = bytearray(0x20)   # WAD header: size 0x20, type 'Is', certs 0xA00, ticket 0x2A4, TMD 0x208 (each section padded to 64)
wad[0:4], wad[4:6], wad[8:12], wad[16:20], wad[20:24] = (0x20).to_bytes(4, "big"), b"Is", (0xA00).to_bytes(4, "big"), (0x2A4).to_bytes(4, "big"), (0x208).to_bytes(4, "big")
wad += bytes(0x20) + bytes(0xA00) + bytes(0x2C0)   # header padding, certificates, ticket (0x2A4 padded to 0x2C0)
tmd = bytearray(0x208)
tmd[0x18C:0x194] = bytes.fromhex("0001000157424d50")   # My Pokemon Ranch (WBMP)
wad += tmd
check("WiiWare: the title ID from a .wad's TMD", romid.wad_tid(put(os.path.join(ROOT, "r.wad"), bytes(wad))) == "0001000157424d50")
check("  not a .wad (or cut short): none", romid.wad_tid(put(os.path.join(ROOT, "n.wad"), b"hello")) is None
      and romid.wad_tid(put(os.path.join(ROOT, "s.wad"), bytes(wad[:0x400]))) is None and romid.wad_tid(os.path.join(ROOT, "missing.wad")) is None)
check("  read as the game's title ID by the library", server.romgroups.identify("wii", os.path.join(ROOT, "r.wad")) == {"tid": "0001000157424d50"}
      and server.romgroups.identify("wii", os.path.join(ROOT, "n.wad")) == {"wad": True})
check("  kept on the library's entry for the game", server.romgroups.classify("wii", "My Pokemon Ranch (Europe) (WiiWare).wad", "My Pokemon Ranch (Europe) (WiiWare).wad",
      {"tid": "0001000157424d50"}).get("tid") == "0001000157424d50")
check("  and its save (filed under title/00010001/57424d50) links to the library game",
      server.cover_aliases([{"system": "wii", "key": "wii:mypokemonranch", "part": "game", "tid": "0001000157424d50"}]).get("wii:00010001/57424d50") == "wii:mypokemonranch")

print("A save and its library game: one game page")
lib_was = dict(server.LIB)
server.LIB.update(items=[{"system": "ps1", "key": "ps1:digimonworld15testbuild", "part": "game", "name": "Digimon World 1.5 - Test Build"},
                         {"system": "ps1", "key": "ps1:digimonworld", "part": "game", "name": "Digimon World"},
                         {"system": "gba", "key": "gba:pokemonemerald", "part": "game", "name": "Pokemon Emerald"},
                         {"system": "ps1", "key": "ps1:x-disc2", "part": "disc2"}], aliases={"3ds:0004000000055d00": "3ds:pokemonx"})
games = [{"key": "ps1:digimonworld15testbuild133", "name": "Digimon World", "autoName": "Digimon World",   # (a mod's card keeps the original's title)
          "files": [{"rel": "Digimon World 1.5 - Test Build 1.3.3.srm"}, {"rel": "Digimon World 1.5 - Test Build 1.3.3_1.mcd"}]},
         {"key": "ps1:digimonworldusa@riley", "name": "Riley's DW", "files": [{"rel": "Digimon World (USA).srm"}]},
         {"key": "ps1:digimonworld", "name": "Digimon World"},
         {"key": "gba:pokemonemeraldusa", "name": "Emerald", "autoName": "Pokemon Emerald (USA)"},
         {"key": "ps1:pokemonemeraldusa", "name": "Pokemon Emerald (USA)", "autoName": "Pokemon Emerald (USA)"},
         {"key": "ps1:digimonworld2", "name": "Digimon World 2", "files": [{"rel": "Digimon World 2.srm"}]},
         {"key": "3ds:0004000000055d00", "name": "Pokemon X"}]
na = server.name_aliases(games)
check("a save named with a version or a region tag links to its library game (every person's save of it)",
      na == {"ps1:digimonworld15testbuild133": "ps1:digimonworld15testbuild", "ps1:digimonworldusa": "ps1:digimonworld", "gba:pokemonemeraldusa": "gba:pokemonemerald"})
check("  by the save's file name, not the name it shows (a mod's card keeps the original's title; a rename is just a rename)",
      na["ps1:digimonworld15testbuild133"] == "ps1:digimonworld15testbuild")
check("  not another game whose name only starts the same, not across consoles, not one already linked or named like its game",
      "ps1:digimonworld2" not in na and "ps1:pokemonemeraldusa" not in na and "3ds:0004000000055d00" not in na and "ps1:digimonworld" not in na)
with server.STATE.lock:
    snap_was = (server.STATE.snapshot, server.STATE.snapshot_started)
server.publish_snapshot({"games": games}, server.time.time() + 10 ** 6)
check("  found after each scan, and used wherever a save's game is looked up",
      server.cover_alias("ps1:digimonworld15testbuild133") == "ps1:digimonworld15testbuild" and server.cover_alias("ps1:digimonworldusa@riley") == "ps1:digimonworld"
      and server.cover_alias("3ds:0004000000055d00") == "3ds:pokemonx" and server.cover_alias("ps1:digimonworld2") is None)
locked = {"ps1:digimonworld15testbuild133"}
real_cov = (server.COVERS.has, server.COVERS.locked, server.COVERS.info)
server.COVERS.has, server.COVERS.locked, server.COVERS.info = (lambda k: True), (lambda k: k in locked), (lambda k: {"for": k})
check("  the cover: the library game's, unless only the save has a picture someone chose and locked",
      server.cover_for("ps1:digimonworld15testbuild133") == {"for": "ps1:digimonworld15testbuild133"} and server.cover_for("ps1:digimonworldusa") == {"for": "ps1:digimonworld"})
locked.add("ps1:digimonworld15testbuild")
check("  (both locked: the library game's)", server.cover_for("ps1:digimonworld15testbuild133") == {"for": "ps1:digimonworld15testbuild"})
server.COVERS.has, server.COVERS.locked, server.COVERS.info = real_cov
server.SAVE_ALIASES.clear()
server.LIB.clear()
server.LIB.update(lib_was)
with server.STATE.lock:
    server.STATE.snapshot, server.STATE.snapshot_started = snap_was

print("3DS whole-folder saves")
files = {"main": os.urandom(100), "sub/extra.bin": os.urandom(50)}
check("the dashboard and the 3DS bridge hash a folder save the same way", server.set_hash(files) == threeds_saves.set_hash(files))
check("  the bridge's zips unpack to the same files", threeds_saves.unzip_set(threeds_saves.zip_set(files)) == files)
d = os.path.join(ROOT, "save3ds", "00000001")
put(os.path.join(d, "old-only.bin"), b"gone")
server.write_dir_files(d, files)
check("writing a folder save leaves exactly its files (one only the old save had is removed)", server.read_dir_files(d) == files)
put(os.path.join(d, "main.bridge-tmp"), b"half")
check("  half-written temporary files aren't part of the save", server.read_dir_files(d) == files)
server.mark_chosen_dir({"id": "3ds"}, d)
m = os.path.join(ROOT, "conflicts", "chosen", "3ds", server.path_id(d) + ".json")
check("  choosing it marks the whole folder for the 3DS bridge, by its hash",
      os.path.isfile(m) and json.load(open(m))["md5"] == server.set_hash(files))
server.STATE.snapshot = {"games": [{"key": "gba:emerald", "platform": "gba", "files": [{"rel": "Emerald.sav"}]}]}
check("a bridge's report about a file is filed under its game", server.game_of_file("gba", "Emerald.sav") == "gba:emerald"
      and server.game_of_file("gba", "Other.sav") is None)
if hasattr(threeds_saves, "CloudUnreadable"):
    nas = os.path.join(ROOT, "nas3ds")
    cd = os.path.join(threeds_saves.title_dir(nas, "0004000000055d00"), "00000001")
    put(os.path.join(cd, "main"), b"save")
    real_scandir = os.scandir

    def dropping(p="."):   # the hub goes away while the folder is being listed
        if os.fspath(p).replace("\\", "/").endswith("/00000001"):
            raise PermissionError(13, "the network name is no longer available", os.fspath(p))
        return real_scandir(p)
    os.scandir = dropping
    try:
        threeds_saves.read_cloud(nas, "0004000000055d00")
        raised = False
    except threeds_saves.CloudUnreadable:
        raised = True
    finally:
        os.scandir = real_scandir
    check("a 3DS cloud save folder that can't be read is an error, never taken for an empty save (which the 3DS's would replace)", raised)

server.STATE.snapshot_started = 0.0
server.publish_snapshot({"generated": "after the change"}, 200.0)
shown = server.publish_snapshot({"generated": "started before the change"}, 100.0)
check("a picture of the saves that started before a later one never replaces it (a slow background build after a refresh)",
      shown["generated"] == "after the change" and server.STATE.snapshot["generated"] == "after the change")
check("  a newer one does", server.publish_snapshot({"generated": "newer"}, 300.0)["generated"] == "newer")
import time as _time   # noqa: E402
server.STATE.snapshot = {"generated": "now", "games": [{"key": "gba:x", "conflicts": [{"folder": "f", "rel": "x.sync-conflict.sav", "original": "x.sav"}],
                                                       "conflict": [{"kind": "file", "id": "file|f|x.sav"}]}],
                         "conflicts": [{"game": "gba:x", "kind": "file"}]}
building_since = _time.time() - 1   # a background build that started just before the conflict was settled
server.drop_conflict("f", "x.sync-conflict.sav")
stale = {"generated": "stale build", "games": [{"key": "gba:x", "conflicts": [{"folder": "f", "rel": "x.sync-conflict.sav"}]}]}
check("a settled conflict leaves the page at once, and a build that started before can't put it back",
      server.STATE.snapshot["conflicts"] == [] and server.publish_snapshot(stale, building_since)["generated"] == "now")

print("SteamGridDB, Steam art and jobs, Task Scheduler")
asked = []


def fake_open(req, *a, **k):
    asked.append((req.full_url, dict(req.header_items())))
    if req.full_url.startswith("https://www.steamgriddb.com/api/v2/"):
        return _Reply(json.dumps({"success": True, "data": [{"id": 9}]}).encode())
    return _Reply(png.getvalue())


server.urllib.request.urlopen = fake_open
server.sgdb_key = lambda: "test-key"
check("a SteamGridDB request goes to its API with the key", real_sgdb("/search/autocomplete/x") == [{"id": 9}]
      and asked[-1][0] == "https://www.steamgriddb.com/api/v2/search/autocomplete/x" and asked[-1][1].get("Authorization") == "Bearer test-key")
server.sgdb = lambda path: ([{"url": "https://c/poster.png"}] if "600x900" in path else [{"url": "https://c/capsule.jpg"}] if "920x430" in path
                            else [{"url": "https://c/hero.webp"}] if path.startswith("/heroes")
                            else [{"url": "https://c/plain.png", "style": "white"}, {"url": "https://c/official.png", "style": "official"}] if path.startswith("/logos")
                            else [{"url": "https://c/icon.ico"}] if path.startswith("/icons") else [])
server.ART["3ds:00055d00"] = {"sgdb": 2}
work = os.path.join(ROOT, "steamwork")
os.makedirs(work)
asked.clear()
art = server.steam_art("3ds:00055d00", "Pokemon X", work)
check("Steam's art set: cover, wide cover, logo and icon; a format Steam can't show (.webp) is left out",
      set(art) == {"poster", "capsule", "logo", "icon"} and all(os.path.isfile(p) for p in art.values()))
check("  the official logo is picked over others", any(u.endswith("/official.png") for u, _ in asked) and not any(u.endswith("/plain.png") for u, _ in asked))
server.sgdb_key = lambda: ""
check("  no SteamGridDB key: no art, the shortcut is still added", server.steam_art("3ds:00055d00", "Pokemon X", work) == {})
server.sgdb_key = lambda: "test-key"


class PC:
    def __init__(self):
        self.calls = []

    def steam_shortcut(self, files, job):
        self.calls.append((sorted(files), job))
        return {"ok": True, "added": True}


pc = PC()
j = {"id": "j1", "gkey": "3ds:00055d00", "name": "Pokemon X", "rom": "F:/Nintendo 3DS/X.3ds", "folder": "F:/Nintendo 3DS", "action": "add"}
res = server.steam_job(pc, j)
files, job = pc.calls[0]
check("a Steam job sends the helper and the art to the PC, and passes the PC's answer back",
      res == {"ok": True, "added": True} and "steam_add.py" in files and "poster.png" in files and job["art"] and job["action"] == "add")
server.steam_job(pc, dict(j, action="remove"))
check("  removing one sends no art", pc.calls[1][0] == ["steam_add.py"] and pc.calls[1][1]["action"] == "remove")
check("  only your PC can add Steam shortcuts", server.steam_job(object(), j)["ok"] is False)


class _Ran:
    def __init__(self, out):
        self.stdout = out


real_run = server.subprocess.run
server.subprocess.run = lambda args, **k: _Ran('"\\RetroCloud 3DS Bridge","N/A","Running"\n')
check("a bridge's Task Scheduler state is read (Running, Ready...)", server.task_state_now("RetroCloud 3DS Bridge") == "Running")
server.subprocess.run = lambda args, **k: (_ for _ in ()).throw(OSError("schtasks missing"))
check("  and is simply unknown when it can't be", server.task_state_now("RetroCloud 3DS Bridge") is None and server.task_state(None) is None)
# looked at once a minute at most (each look starts schtasks: every page refresh waited for one per bridge)
_runs = []
server.subprocess.run = lambda args, **k: _runs.append(args) or _Ran('"\\RetroCloud GBA Bridge","N/A","%s"\n' % ("Ready" if len(_runs) == 1 else "Running"))
server.TASK_STATES.clear()
check("  the first look is waited for", server.task_state("RetroCloud GBA Bridge") == "Ready" and len(_runs) == 1)
check("  under a minute old: used as it is, schtasks isn't started", server.task_state("RetroCloud GBA Bridge") == "Ready" and len(_runs) == 1)
server.TASK_STATES["RetroCloud GBA Bridge"] = (_time.time() - server.TASK_STATE_AGE - 1, "Ready")
_old = server.task_state("RetroCloud GBA Bridge")
for _ in range(100):
    if server.TASK_STATES["RetroCloud GBA Bridge"][1] == "Running":
        break
    _time.sleep(0.02)
check("  older: the last look answers at once while a new one is taken in the background",
      _old == "Ready" and server.TASK_STATES["RetroCloud GBA Bridge"][1] == "Running" and len(_runs) == 2)
server.subprocess.run = real_run

print("-- a device that plays a console but hasn't got the game")
gbc = {"id": "gbc", "platform": "gbc"}
check("a save's game key matches the key of a ROM with the same name, wherever it sits",
      server.file_key(gbc, "/roms/gbc/Pokemon Crystal Clear.gbc") == "gbc:pokemoncrystalclear"
      and server.file_key(gbc, "F:\\Game Boy Color\\Pokemon Crystal Clear.gbc") == "gbc:pokemoncrystalclear")
on = {"nas": {"gbc:pokemoncrystalclear", "gbc:pokemonyellow"}, "KNULLI2": {"gbc": {"gbc:pokemoncrystalclear"}},
      "PCPCPC2": {}}
check("a game on the hub the device hasn't got: it doesn't have the game",
      server.lacks_game(on, "KNULLI2-AAAAAAA", "gbc", "gbc:pokemonyellow"))
check("  a game it has: judged as usual", not server.lacks_game(on, "KNULLI2-AAAAAAA", "gbc", "gbc:pokemoncrystalclear"))
check("  a save for a game the hub doesn't know: never judged (it could be one copied on by hand)",
      not server.lacks_game(on, "KNULLI2-AAAAAAA", "gbc", "gbc:somehack"))
check("  a device with no fresh ROM list, or not set up for the console: never judged",
      not server.lacks_game(on, "PHONEP2-AAAAAAA", "gbc", "gbc:pokemonyellow")
      and not server.lacks_game(on, "PCPCPC2-AAAAAAA", "gbc", "gbc:pokemonyellow"))
check("  a console whose saves aren't named after the ROM (memory cards, title IDs): never judged",
      not server.lacks_game({"nas": {"ps1:x"}, "KNULLI2": {"ps1": set()}}, "KNULLI2", "ps1", "ps1:x"))

print("-- the handheld joins a new save folder by itself, ignore rule first")
share = os.path.join(ROOT, "handheldshare")
os.makedirs(os.path.join(share, "system", "configs", "syncthing"))
os.makedirs(os.path.join(share, "saves", "gb"))
with open(os.path.join(share, "saves", "gb", ".stignore"), "w") as f:
    f.write("(?i)*.state")   # one it already had, without a newline at the end
RGID, HUBID = "KNULLI2-" + "A" * 55, "HUBHUB2-" + "B" * 55
with open(os.path.join(share, "system", "configs", "syncthing", "config.xml"), "w") as f:
    f.write(f'<configuration><folder id="gbc-vbam" path="/userdata/saves/gbc"></folder><device id="{RGID}" name="rg"></device>'
            f'<device id="{HUBID}" name="hub"></device><gui><apikey>k123</apikey></gui></configuration>')


class FakeShare:
    def __init__(self, up):
        self.share, self.up = share, up

    def _connect(self):
        return self.up


posted = []
real_link_for, real_urlopen, real_st_get = server.link_for, server.urllib.request.urlopen, server.ST.get
server.ST.get = lambda path, *a, **k: {"myID": HUBID}
server.urllib.request.urlopen = lambda req, timeout=0: (posted.append((req.full_url, req.headers, json.loads(req.data))), io.BytesIO(b"{}"))[1]
server.lib_cfg = (lambda real: lambda: dict(real(), devices=dict(real().get("devices") or {}, handheld={"syncthing": "KNULLI2", "via": "samba"})))(server.lib_cfg)
server.CFG.update_local(lambda l: l.pop("handheldJoined", None))
server.link_for = lambda did: FakeShare(False)
check("handheld asleep: tried again later, nothing written", server.handheld_join() == "away" and not posted)
server.link_for = lambda did: FakeShare(True)
r = server.handheld_join()
ign = open(os.path.join(share, "saves", "gb", ".stignore")).read()
check("handheld awake: the GB folder is added to its Syncthing, shared with the hub", r == "done" and len(posted) == 1
      and posted[0][0] == "http://" + share.strip("\\").split("\\")[0] + ":8384/rest/config/folders"
      and posted[0][2]["id"] == "gb-vbam" and posted[0][2]["path"] == "/userdata/saves/gb"
      and {d["deviceID"] for d in posted[0][2]["devices"]} == {RGID, HUBID})
check("  its ignore file keeps what it had and gains the .sav rule", ign.startswith("(?i)*.state\n") and "\n*.sav\n" in ign)
check("  done once: not added again", server.handheld_join() == "done" and len(posted) == 1)
server.link_for, server.urllib.request.urlopen, server.ST.get = real_link_for, real_urlopen, real_st_get

print("-- 3DS updates go only to the Azahar devices that have the game")
UPD, BASE = "0004000e00086400", "0004000000086400"   # an update, and its game
UPD2 = "0004000e000ee000"                           # an update for a game no device has
cloud = os.path.join(ROOT, "updcloud")


def fake_cloud_dir(owner, tid):
    return os.path.join(cloud, "title", tid[:8], tid[8:], "content")


def put_update(tid, version, apps):
    d = fake_cloud_dir("admin", tid)
    os.makedirs(d, exist_ok=True)
    tmd = bytearray(0x140 + 0x1E0)
    tmd[0:4] = b"\x00\x01\x00\x04"   # RSA-2048 signature: the TMD header starts at 0x140
    tmd[0x140 + 0x9C:0x140 + 0x9E] = version.to_bytes(2, "big")
    with open(os.path.join(d, "00000000.tmd"), "wb") as f:
        f.write(bytes(tmd))
    for name, data in apps.items():
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)


put_update(UPD, 1040, {"00000010.app": b"A" * 300, "00000011.app": b"B" * 200})
put_update(UPD2, 2064, {"00000020.app": b"C" * 100})
pc_sd = os.path.join(ROOT, "pcsdmc").replace("\\", "/")
ph_sd = os.path.join(ROOT, "phonesdmc").replace("\\", "/")
Z = "0" * 32
for sd, tid in ((pc_sd, UPD), (ph_sd, UPD), (ph_sd, UPD2)):   # what Syncthing had already handed out
    d = f"{sd}/Nintendo 3DS/{Z}/{Z}/title/{tid[:8]}/{tid[8:]}/content"
    os.makedirs(d, exist_ok=True)
    for f in os.listdir(fake_cloud_dir("admin", tid)):
        shutil.copy(os.path.join(fake_cloud_dir("admin", tid), f), d)
os.makedirs(f"{ph_sd}/Nintendo 3DS/{Z}/{Z}/title/00040000/00086400/data")   # the phone has a save for the game, not the game
now = server.time.time()
dstate = {"PC": {"device": {"listed": now, "sd": [{"path": "F:/Nintendo 3DS/Fire Emblem.3ds", "size": 1, "system": "3ds"}]}},
          "PHONE": {"device": {"listed": now, "sd": [{"path": "/x/3DS/Other.3ds", "size": 1, "system": "3ds"}]}},
          "OLD": {"device": {"listed": now - 3 * 86400, "sd": [{"path": "/x/3DS/Other.3ds", "size": 1, "system": "3ds"}]}}}
for k, v in dstate.items():
    server.save_json(os.path.join(ROOT, f"dev-{k}.json"), v)
devcfg = {"PC": {"name": "Gaming PC", "via": "ssh", "azahar": pc_sd, "state": os.path.join(ROOT, "dev-PC.json")},
          "PHONE": {"name": "Android Phone", "via": "adb", "azahar": ph_sd, "state": os.path.join(ROOT, "dev-PHONE.json")},
          "OLD": {"name": "Old phone", "via": "adb", "azahar": ph_sd + "x", "state": os.path.join(ROOT, "dev-OLD.json")}}
saved = (server.lib_cfg, server.cloud_title_dir, server.device_owner, dict(server.LIB), server.list_transfers, server.new_job)
server.lib_cfg = (lambda real: lambda: dict(real(), devices=devcfg))(server.lib_cfg)
server.cloud_title_dir = fake_cloud_dir
server.device_owner = lambda did: "admin"
server.LIB.update(built=True, items=[
    {"id": "fe", "system": "3ds", "file": "Fire Emblem.3ds", "key": "3ds:fireemblem", "tid": BASE, "rel": "Fire Emblem.3ds"},
    {"id": "ot", "system": "3ds", "file": "Other.3ds", "key": "3ds:other", "tid": "0004000000123400", "rel": "Other.3ds"}])
jobs = []
server.list_transfers = lambda: [j for j in jobs if j["state"] in ("queued", "sending")]
server.new_job = lambda kind, device, **f: jobs.append(dict(f, kind=kind, device=device, state="queued", id=str(len(jobs)))) or jobs[-1]
if os.path.exists(server.UPD_SENT_FILE):
    os.remove(server.UPD_SENT_FILE)
r = server.device_updates3ds("admin")
u1 = next((x for x in r["updates"] if x["tid"] == UPD), None)
check("an app-set-up device can ask for its updates: each with its game's file and its own files",
      u1 and u1["games"] == ["Fire Emblem.3ds"] and u1["version"] == 1040
      and {f["name"]: f["size"] for f in u1["files"]} == {n: os.path.getsize(os.path.join(fake_cloud_dir("admin", UPD), n)) for n in os.listdir(fake_cloud_dir("admin", UPD))})
check("  and only updates whose game is in the library", all(x["games"] for x in r["updates"]))
fpath = server.device_update3ds_file("admin", UPD, "00000010.app")
check("  one of its files can be downloaded", open(fpath, "rb").read() == b"A" * 300)
bad = []
for args in ((UPD, "../x"), ("0004000000086400", "00000010.app"), (UPD, ".stfolder"), (UPD, "nothere.app")):
    try:
        server.device_update3ds_file("admin", *args)
    except ValueError:
        bad.append(args)
check("  never anything else (no paths, no base games, no hidden files, nothing missing)", len(bad) == 4)
server.updates_to_devices()
by = {(j["device"], j["kind"], j["tid"]) for j in jobs}
check("the PC (has the game) is given its update", ("PC", "update3ds", UPD) in by)
check("the phone (hasn't the game) has its copies taken off", ("PHONE", "unupdate3ds", UPD) in by and ("PHONE", "unupdate3ds", UPD2) in by)
check("nothing is sent where the game isn't", not any(k == "update3ds" and d == "PHONE" for d, k, t in by)
      and ("PC", "update3ds", UPD2) not in by)
check("a device whose games list is days old is left as it is", not any(d == "OLD" for d, k, t in by))


class DirLink:   # a device folder on this PC, through the same calls the PC and phone links make
    def __init__(self):
        self.sent = []

    def list_dir(self, path):
        return set(os.listdir(path)) if os.path.isdir(path) else set()

    def send(self, src, dest, size, progress=None):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy(src, dest + ".rc-part")
        os.replace(dest + ".rc-part", dest)
        self.sent.append(os.path.basename(dest))

    def remove(self, path):
        os.remove(path)

    def remove_tree(self, path):
        shutil.rmtree(path, ignore_errors=True)   # like the real ones: a folder that isn't there is fine


server.transfers_dir = (lambda real: lambda: os.path.join(ROOT, "transfers"))(server.transfers_dir)
os.makedirs(os.path.join(ROOT, "transfers"), exist_ok=True)
lk = DirLink()
for j in list(jobs):
    server.run_link_job(lk, j, {})
sent = server.load_json(server.UPD_SENT_FILE, {})
check("  the PC already had exactly this copy (from Syncthing): kept, nothing re-sent", lk.sent == [] and sent["PC"][UPD] == 1040)
check("  the phone's copies are gone, its save folder for the game untouched",
      not os.path.exists(f"{ph_sd}/Nintendo 3DS/{Z}/{Z}/title/0004000e")
      or not os.listdir(f"{ph_sd}/Nintendo 3DS/{Z}/{Z}/title/0004000e"))
check("  and the save folder for its game is untouched", os.path.isdir(f"{ph_sd}/Nintendo 3DS/{Z}/{Z}/title/00040000/00086400/data"))
jobs.clear()
server.updates_to_devices()
check("once done, nothing more is queued", jobs == [])
put_update(UPD, 2080, {"00000012.app": b"N" * 250, "00000010.app": b"A" * 300})
os.remove(os.path.join(fake_cloud_dir("admin", UPD), "00000011.app"))
server.updates_to_devices()
check("a newer version on the hub goes to the PC", [(j["device"], j["kind"], j["version"]) for j in jobs] == [("PC", "update3ds", 2080)])
for j in list(jobs):
    server.run_link_job(lk, j, {})
pcd = f"{pc_sd}/Nintendo 3DS/{Z}/{Z}/title/0004000e/00086400/content"
check("  its content goes first and the .tmd last, and the old version's file goes",
      lk.sent[-1] == "00000000.tmd" and sorted(os.listdir(pcd)) == ["00000000.tmd", "00000010.app", "00000012.app"])
jobs.clear()
dstate["PC"]["device"]["sd"] = [{"path": "F:/Nintendo 3DS/Other.3ds", "size": 1, "system": "3ds"}]
server.save_json(os.path.join(ROOT, "dev-PC.json"), dstate["PC"])
os.makedirs(f"{pc_sd}/Nintendo 3DS/{Z}/{Z}/title/00040000/00086400/content")
open(f"{pc_sd}/Nintendo 3DS/{Z}/{Z}/title/00040000/00086400/content/00000000.tmd", "wb").close()
server.updates_to_devices()
for j in list(jobs):
    server.run_link_job(lk, j, {})
check("the ROM taken off the PC, but the game installed in Azahar there: its update stays",
      os.path.isdir(pcd) and server.load_json(server.UPD_SENT_FILE, {})["PC"][UPD] == "installed")
jobs.clear()
dstate["PHONE"]["device"]["sd"].append({"path": "/x/3DS/Fire Emblem.3ds", "size": 1, "system": "3ds"})
server.save_json(os.path.join(ROOT, "dev-PHONE.json"), dstate["PHONE"])
server.updates_to_devices()
check("the game put on the phone later: its update goes with it",
      [(j["device"], j["kind"], j["tid"]) for j in jobs] == [("PHONE", "update3ds", UPD)])
(server.lib_cfg, server.cloud_title_dir, server.device_owner, lib_saved, server.list_transfers, server.new_job) = saved
server.LIB.clear()
server.LIB.update(lib_saved)

# the dashboard restarts when its code changes on disk: every module of its own counts (retroach.py wasn't, so a
# deploy of it alone kept running the old code)
_own = {f for f in os.listdir(os.path.dirname(server.__file__)) if f.endswith(".py")}
_imported = {m + ".py" for m in re.findall(r"^import (\w+)", open(server.__file__, encoding="utf-8").read(), re.M)} & _own
check("a change to any of the dashboard's own modules restarts it",
      _imported and {os.path.basename(p) for p in server.CODE_FILES} >= _imported | {os.path.basename(server.__file__)})

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

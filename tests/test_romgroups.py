"""What a ROM really is (dashboard/romid.py) and which files are one game (dashboard/romgroups.py), on made-up files."""
import os
import struct
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "dashboard"))
import romgroups  # noqa: E402
import romid  # noqa: E402

FAILS = []


def check(name, ok):
    print(("  PASS " if ok else "  FAIL ") + name)
    if not ok:
        FAILS.append(name)


T = tempfile.mkdtemp(prefix="rc-romid-")


def put(name, data):
    p = os.path.join(T, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "wb").write(data)
    return p


# ---- Switch: title IDs from encrypted NCA headers inside an NSP (PFS0)
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402
KEY = bytes(range(32))
open(os.path.join(T, "prod.keys"), "w").write("header_key = " + KEY.hex() + "\n")
romid.load_keys(os.path.join(T, "prod.keys"))


def nca(tid, ctype):
    h = bytearray(0x400)
    h[0x200:0x204] = b"NCA3"
    h[0x205] = ctype
    struct.pack_into("<Q", h, 0x210, int(tid, 16))
    out = b""
    for i in range(2):
        e = Cipher(algorithms.AES(KEY), modes.XTS(i.to_bytes(16, "big"))).encryptor()
        out += e.update(bytes(h[i * 0x200:(i + 1) * 0x200])) + e.finalize()
    return out + b"\0" * 0x200


def nsp(entries):
    names = b"".join(n.encode() + b"\0" for n, _ in entries)
    hdr = b"PFS0" + struct.pack("<II", len(entries), len(names)) + b"\0" * 4
    off, ents = 0, b""
    for i, (n, data) in enumerate(entries):
        ents += struct.pack("<QQII", off, len(data), sum(len(x.encode()) + 1 for x, _ in entries[:i]), 0)
        off += len(data)
    return hdr + ents + names + b"".join(d for _, d in entries)


base = put("sw/Scarletv0-ducumon.nsp", nsp([("a.nca", nca("0100a3d008c5c000", 0)), ("b.cnmt.nca", nca("0100a3d008c5c000", 1))]))
upd = put("sw/Pokemon Scarlet [0100A3D008C5C800][v655360][Update].nsp", nsp([("p.nca", nca("0100a3d008c5c000", 0)), ("m.cnmt.nca", nca("0100a3d008c5c800", 1))]))
dlc = put("sw/Whatever DLC.nsp", nsp([("d.nca", nca("0100a3d008c5d001", 4)), ("m.cnmt.nca", nca("0100a3d008c5d001", 1))]))
ib, iu, idl = (romgroups.identify("switch", p) for p in (base, upd, dlc))
check("Switch base game: its title ID comes from inside the file, not its name", [t["tid"] for t in ib["titles"]] == ["0100a3d008c5c000"])
check("Switch update: the package is what its meta NCA says (not the program NCA's base ID)", [t["kind"] for t in iu["titles"]] == ["update"])
cb = romgroups.classify("switch", "Scarletv0-ducumon.nsp", "Scarletv0-ducumon.nsp", ib)
cu = romgroups.classify("switch", "x.nsp", os.path.basename(upd), iu)
cd = romgroups.classify("switch", "Whatever DLC.nsp", "Whatever DLC.nsp", idl)
check("Switch base, update and DLC land in one game", cb["gid"] == cu["gid"] == cd["gid"] == "switch:0100a3d008c5c000")
check("  each is labelled for what it is", (cb["part"], cu["part"], cd["part"]) == ("game", "update", "dlc") and cu["label"] == "update v10")
romgroups._DB["switch"] = {"0100a3d008c5c000": "Pokémon™ Scarlet"}
check("  the game takes its official name", romgroups.group_name("switch", cb["gid"], [dict(cb, name="Scarletv0-ducumon")]) == "Pokémon Scarlet")
check("Switch title ID rules: update +0x800, DLC in the next 0x1000 block",
      romid.switch_kind("01006a800016f039") == {"kind": "dlc", "base": "01006a800016e000"} and romid.switch_kind("01006a800016e800")["base"] == "01006a800016e000")

# ---- 3DS: NCSD / NCCH headers
ncsd = bytearray(0x4000); ncsd[0x100:0x104] = b"NCSD"; struct.pack_into("<Q", ncsd, 0x108, 0x00040000000AFC00)
ncch = bytearray(0x4000); ncch[0x100:0x104] = b"NCCH"; struct.pack_into("<Q", ncch, 0x118, 0x0004000E000AFC00)
p1 = put("3ds/Digimon World ReDigtize Decode (ENG Patched) Decrypted.cxi", bytes(ncsd))
p2 = put("3ds/upd.cxi", bytes(ncch))
c1 = romgroups.classify("3ds", "a", os.path.basename(p1), romgroups.identify("3ds", p1))
c2 = romgroups.classify("3ds", "b", "upd.cxi", romgroups.identify("3ds", p2))
check("3DS: a game and its update (0004000E) share one game by title ID", c1["gid"] == c2["gid"] == "3ds:00040000000afc00" and c2["part"] == "update")
check("  labelled from the file name's tags", c1["label"] == "ENG Patched, decrypted")

# ---- GameCube: a mod that keeps the game's disc ID
def disc(gid, title):
    h = bytearray(0x400); h[:6] = gid; h[0x20:0x20 + len(title)] = title
    return bytes(h)
melee = put("gc/Super Smash Bros. Melee (USA) (Rev 2).iso", disc(b"GALE01", b"Super Smash Bros Melee"))
ace = put("gc/Super Smash Bros. Melee - ACE Build v2.0.1.iso", disc(b"GALE01", b"Super Smash Bros. Melee: Akaneia 1.0.0"))
other = put("gc/Zelda.iso", disc(b"GZLE01", b"THE LEGEND OF ZELDA The Wind Waker"))
cm = romgroups.classify("gc", "m", os.path.basename(melee), romgroups.identify("gc", melee))
ca = romgroups.classify("gc", "a", os.path.basename(ace), romgroups.identify("gc", ace))
cz = romgroups.classify("gc", "z", os.path.basename(other), romgroups.identify("gc", other))
check("GameCube: the disc ID makes the game; a Melee mod with Melee's ID but its own title is its own game",
      cm["gid"] == "gc:GAL01" and ca["gid"] == "gc:super-smash-bros-melee-ace-build" and ca["basedOn"]["game"] == "Super Smash Bros. Melee"
      and cz["gid"] == "gc:GZL01" and "basedOn" not in cz)

# ---- cartridges: No-Intro checksums
rom = bytearray(0x1000); rom[0xA0:0xAC] = b"POKEMON FIRE"; rom[0xAC:0xB0] = b"BPRE"
official = put("gba/Pkmn FireRed v1.0 (Cleaned).gba", bytes(rom))
hack = bytearray(rom); hack[0x800] = 1
hackp = put("gba/Pokemon Red Chapters.gba", bytes(hack))
romgroups._DB["gba"] = {"%08x" % zlib.crc32(bytes(rom)): ["Pokemon - FireRed Version (USA)", "BPRE"]}
romgroups._DB["gba:serial"] = {"BPRE": {"Pokemon - FireRed Version (USA)"}}
co = romgroups.classify("gba", "a", os.path.basename(official), romgroups.identify("gba", official))
ch = romgroups.classify("gba", "b", os.path.basename(hackp), romgroups.identify("gba", hackp))
check("a ROM whose checksum matches No-Intro is that game, whatever the file is called", co["gid"] == "gba:pokemon-firered" and co["official"].startswith("Pokemon - FireRed"))
check("a ROM hack (no checksum match, another game's header code) stays its own game", ch["gid"] == "gba:pokemon-red-chapters" and ch["basedOn"]["game"] == "Pokemon - FireRed Version")
items = [dict(co, id="gba/a", system="gba", file="a.gba", name="Pkmn FireRed", size=4096),
         dict(romgroups.classify("gba", "c", "Pokemon FireRed (Europe).gba", {"crc": "deadbeef"}), id="gba/c", system="gba", file="Pokemon FireRed (Europe).gba", name="Pokemon FireRed", size=4096),
         dict(co, id="gba/a2", system="gba", file="a (2).gba", name="Pkmn FireRed", size=4096)]
romgroups.finish(items)
check("an unlisted dump named like the official game joins it", items[1]["gid"] == "gba:pokemon-firered")
check("byte-identical copies are marked", items[2].get("sameAs") == "gba/a")
check("'I & II' and 'III' stay different games", romgroups.gkey("Dragon Warrior I & II") != romgroups.gkey("Dragon Warrior III"))
check("a hack's version number doesn't split it", romgroups.gkey("Smash_Remix_1.5.2") == romgroups.gkey("Smash Remix"))

# ---- Xbox 360: STFS packages and a disc's default.xex
pkg = bytearray(0x1000); pkg[:4] = b"LIVE"; struct.pack_into(">I", pkg, 0x344, 2); struct.pack_into(">I", pkg, 0x360, 0x4D5308D6)
pkg[0x411:0x411 + 18] = "Fable III".encode("utf-16-be")
pp = put("x360/DLC/Fable III - Dog Breed Set (World) (DLC)/4D5308D6/00000002/23FFEE6BF75389EE3CFC645BB6234ECA1FC76A6D4D", bytes(pkg))
info = romgroups.identify("x360", pp)
rel = "DLC/Fable III - Dog Breed Set (World) (DLC)/4D5308D6/00000002/23FFEE6BF75389EE3CFC645BB6234ECA1FC76A6D4D"
cp = romgroups.classify("x360", rel, os.path.basename(pp), info)
check("Xbox 360 DLC package: grouped by its title ID, named by its folder", cp["gid"] == "x360:4D5308D6" and cp["part"] == "dlc" and cp["label"] == "Fable III - Dog Breed Set")
check("  its file (named by a hash) is recognised as a package", bool(romgroups.X360_PACKAGE.search(rel)))
xex = bytearray(0x100); xex[:4] = b"XEX2"; struct.pack_into(">I", xex, 0x14, 1); struct.pack_into(">II", xex, 0x18, 0x40006, 0x40)
struct.pack_into(">I", xex, 0x4C, 0x4D5308D6)
iso = bytearray(0x10000 + 0x2000 + 0x1000)
iso[0x10000:0x10014] = b"MICROSOFT*XBOX*MEDIA"; struct.pack_into("<II", iso, 0x10014, 33, 0x800)
ent = struct.pack("<HHIIBB", 0, 0, 34, len(xex), 0, 11) + b"default.xex"
iso[33 * 2048:33 * 2048 + len(ent)] = ent
iso[34 * 2048:34 * 2048 + len(xex)] = xex
ip = put("x360/Fable III (World).iso", bytes(iso))
check("Xbox 360 disc: title ID read from default.xex", romid.x360_iso_title(ip) == "4D5308D6")

# ---- 3DS "decrypted" dumps whose header still says encrypted
def ncsd(plain_game, flagged):
    img = bytearray(0x10000)
    img[0x100:0x104] = b"NCSD"
    struct.pack_into("<Q", img, 0x108, 0x0004000000125600)
    struct.pack_into("<II", img, 0x120, 0x10, 0x30)    # game at 0x2000
    struct.pack_into("<II", img, 0x128, 0x40, 0x30)    # manual at 0x8000
    for base, plain in ((0x2000, plain_game), (0x8000, False)):
        img[base + 0x100:base + 0x104] = b"NCCH"
        img[base + 0x18B] = 1                         # 7.x crypto
        img[base + 0x18F] = 4 if (flagged and base == 0x2000) else 0
        struct.pack_into("<II", img, base + 0x1A0, 2, 1)   # ExeFS at +0x400
        struct.pack_into("<II", img, base + 0x1B0, 4, 1)   # RomFS at +0x800
        if plain:
            img[base + 0x400:base + 0x405] = b".code"; img[base + 0x410:base + 0x416] = b"banner"
            img[base + 0x800:base + 0x804] = b"IVFC"
        else:
            img[base + 0x400:base + 0x410] = os.urandom(16); img[base + 0x800:base + 0x804] = b"\x8e\x66\x2e\x33"
    return bytes(img)


fp = put("3ds/Majora (Europe) Decrypted.3ds", ncsd(True, False))
check("3DS: decrypted game, header still says encrypted -> 'flag' (fixable), whatever the manual partition is", romid.n3ds_crypto(fp) == "flag")
ch = romid.n3ds_fix_flags(fp)
check("  the fix marks only the decrypted game partition: crypto method 0, NoCrypto set", ch == [(0x2000 + 0x18B, 1, 0), (0x2000 + 0x18F, 0, 4)]
      and romid.n3ds_crypto(fp) == "none")
check("  fixing again changes nothing", romid.n3ds_fix_flags(fp) == [])
check("a really encrypted game -> 'encrypted' (no fix offered)", romid.n3ds_crypto(put("3ds/enc.3ds", ncsd(False, False))) == "encrypted")
check("a properly flagged decrypted game -> 'none'", romid.n3ds_crypto(put("3ds/ok.3ds", ncsd(True, True))) == "none")

print(f"RESULT: {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)

"""What a ROM file really is, read from the file itself rather than its name.

  Switch (.nsp .nsz .xci .xcz)  the title ID of every NCA inside (base game, update or DLC), from the NCA headers
  3DS (.3ds .cci .cxi .cia)     the title ID from the NCSD/NCCH header or the CIA's TMD
  DS, GBA, GB/GBC, N64          the game code / internal title from the cartridge header
  everything small               a CRC32 of the whole file, to look it up in the No-Intro lists (romdb/*.json)

Nothing here guesses from the filename: a file whose contents can't be read just has no ID.
"""
import hashlib
import os
import re
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
_KEYS = {}


# ---------------------------------------------------------------- Switch

def load_keys(path):
    """prod.keys ('name = hex' lines); only header_key is needed to read title IDs."""
    global _KEYS
    keys = {}
    try:
        for line in open(path, encoding="utf-8", errors="replace"):
            m = re.match(r"\s*([a-z0-9_]+)\s*=\s*([0-9a-fA-F]+)", line)
            if m:
                keys[m.group(1)] = bytes.fromhex(m.group(2))
    except OSError:
        pass
    _KEYS = keys
    return bool(keys.get("header_key"))


def _xts_decrypt(key, data, sector, sector_size=0x200):
    """Nintendo's AES-XTS: the tweak is the sector number, big-endian."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    out = bytearray()
    for i in range(0, len(data), sector_size):
        d = Cipher(algorithms.AES(key), modes.XTS((sector + i // sector_size).to_bytes(16, "big"))).decryptor()
        out += d.update(data[i:i + sector_size]) + d.finalize()
    return bytes(out)


NCA_TYPES = {0: "program", 1: "meta", 2: "control", 3: "manual", 4: "data", 5: "publicdata"}


def nca_header(head):
    """(title id, content type) from the first 0x400 bytes of an NCA (or NCZ, whose header is kept as-is)."""
    hk = _KEYS.get("header_key")
    if not hk or len(head) < 0x400:
        return None
    h = _xts_decrypt(hk, head[:0x400], 0)
    if h[0x200:0x203] != b"NCA":
        return None
    return {"tid": "%016x" % struct.unpack_from("<Q", h, 0x210)[0], "type": NCA_TYPES.get(h[0x205], str(h[0x205]))}


def _pfs0(f, base):
    """Entries of a PFS0 (NSP/NSZ) or HFS0 (XCI partition) at offset base: [(name, offset, size)]."""
    f.seek(base)
    hdr = f.read(0x10)
    magic = hdr[:4]
    if magic not in (b"PFS0", b"HFS0"):
        return []
    n, strsize = struct.unpack_from("<II", hdr, 4)
    esz = 0x18 if magic == b"PFS0" else 0x40
    ents = f.read(n * esz)
    strs = f.read(strsize)
    data = base + 0x10 + n * esz + strsize
    out = []
    for i in range(n):
        off, size, noff = struct.unpack_from("<QQI", ents, i * esz)
        name = strs[noff:strs.index(b"\0", noff) if b"\0" in strs[noff:] else None].decode("utf-8", "replace")
        out.append((name, data + off, size))
    return out


def switch_titles(path):
    """The titles a Switch package holds: [{"tid", "kind": base|update|dlc, "base": base game's tid}]."""
    try:
        with open(path, "rb") as f:
            f.seek(0x100)
            if f.read(4) == b"HEAD":   # XCI: root HFS0, then its "secure" partition holds the NCAs
                f.seek(0x130)
                root = struct.unpack("<Q", f.read(8))[0]
                secure = [o for n, o, s in _pfs0(f, root) if n == "secure"]
                ents = _pfs0(f, secure[0]) if secure else []
            else:
                ents = _pfs0(f, 0)
            tids = {}
            for name, off, size in ents:
                if not name.lower().endswith((".nca", ".ncz")):
                    continue
                f.seek(off)
                h = nca_header(f.read(0x400))
                if h and (h["type"] == "meta" or h["tid"] not in tids):
                    tids[h["tid"]] = h["type"]
    except (OSError, ValueError, struct.error):
        return []
    # the package is what its meta NCAs say (an update's program NCAs carry the base game's ID)
    metas = sorted(t for t, k in tids.items() if k == "meta") or sorted(tids)
    return [dict(tid=t, **switch_kind(t)) for t in metas]


def switch_kind(tid):
    """Switch title ID rules: base games end in 000, their update is +0x800, DLC is in the next 0x1000 block."""
    v = int(tid, 16)
    if v & 0xFFF == 0 and not v & 0x1000:
        return {"kind": "base", "base": tid}
    if v & 0xFFF == 0x800:
        return {"kind": "update", "base": "%016x" % (v & ~0xFFF)}
    return {"kind": "dlc", "base": "%016x" % ((v - 0x1000) & ~0xFFF)}


# ---------------------------------------------------------------- 3DS

def n3ds_tid(path):
    """The title ID of a .3ds/.cci (NCSD), .cxi (NCCH) or .cia (TMD)."""
    try:
        with open(path, "rb") as f:
            head = f.read(0x4000)
    except OSError:
        return None
    if head[0x100:0x104] == b"NCSD":
        return "%016x" % struct.unpack_from("<Q", head, 0x108)[0]
    if head[0x100:0x104] == b"NCCH":
        return "%016x" % struct.unpack_from("<Q", head, 0x118)[0]
    if len(head) >= 0x20:
        al = lambda x: (x + 63) & ~63
        hdr, cert, tik = (int.from_bytes(head[o:o + 4], "little") for o in (0, 8, 0x0C))
        tmd = al(hdr) + al(cert) + al(tik)
        if tmd + 0x194 <= len(head) and int.from_bytes(head[tmd:tmd + 4], "big") == 0x10004:
            return head[tmd + 0x18C:tmd + 0x194].hex()
    return None


def cia_tmd(path):
    """A .cia's title ID, version and contents (from its TMD), and where each content is in the file:
    {"tid", "version", "tmd": (offset, size), "contents": [{"id", "index", "type", "size", "offset"}]}, or None."""
    al = lambda x: (x + 63) & ~63
    try:
        with open(path, "rb") as f:
            head = f.read(0x20)
            if len(head) < 0x20:
                return None
            hdr, cert, tik, tmd_size = (int.from_bytes(head[o:o + 4], "little") for o in (0, 8, 0x0C, 0x10))
            tmd_off = al(hdr) + al(cert) + al(tik)
            f.seek(tmd_off)
            tmd = f.read(tmd_size)
    except OSError:
        return None
    if len(tmd) < 0xB04 or int.from_bytes(tmd[:4], "big") != 0x10004:   # RSA-2048 signed, as GodMode9 and makerom make them
        return None
    count = int.from_bytes(tmd[0x1DE:0x1E0], "big")
    contents, off = [], al(tmd_off + tmd_size)
    for i in range(count):
        r = 0xB04 + i * 0x30
        if r + 0x30 > len(tmd):
            return None
        size = int.from_bytes(tmd[r + 8:r + 16], "big")
        contents.append({"id": int.from_bytes(tmd[r:r + 4], "big"), "index": int.from_bytes(tmd[r + 4:r + 6], "big"),
                         "type": int.from_bytes(tmd[r + 6:r + 8], "big"), "size": size, "offset": off})
        off = al(off + size)
    return {"tid": tmd[0x18C:0x194].hex(), "version": int.from_bytes(tmd[0x1DC:0x1DE], "big"), "tmd": (tmd_off, tmd_size), "contents": contents}


def cia_can_be_cci(path):
    """Whether makerom -ciatocci can turn this .cia into a cartridge image (its own check, CanCiaBeCci): only a game
    (category 0000, so never an update 0004000E or DLC 0004008C) with at most 8 contents, each at index 0-7. None if
    the .cia can't be read."""
    t = cia_tmd(path)
    if not t:
        return None
    return (int(t["tid"][4:8], 16) == 0 and len(t["contents"]) <= 8
            and all(c["index"] < 8 for c in t["contents"]))


def tmd_version(path):
    """The title version in a bare .tmd file (as Azahar keeps one per installed title), or None."""
    try:
        with open(path, "rb") as f:
            tmd = f.read(0x1E0)
    except OSError:
        return None
    return int.from_bytes(tmd[0x1DC:0x1DE], "big") if len(tmd) >= 0x1E0 and int.from_bytes(tmd[:4], "big") == 0x10004 else None


def n3ds_encrypted(path):
    """True if a .3ds/.cci/.cxi/.cia still has encrypted content (emulators then can't run it); False if decrypted;
    None if it can't be told."""
    try:
        with open(path, "rb") as f:
            head = f.read(0x4000)
            if head[0x100:0x104] == b"NCSD":
                f.seek(struct.unpack_from("<I", head, 0x120)[0] * 0x200)
                return not (f.read(0x200)[0x18F] & 4)
            if head[0x100:0x104] == b"NCCH":
                return not (head[0x18F] & 4)
            al = lambda x: (x + 63) & ~63
            hdr, cert, tik, tmd = (int.from_bytes(head[o:o + 4], "little") for o in (0, 8, 0x0C, 0x10))
            tmd_off = al(hdr) + al(cert) + al(tik)
            f.seek(tmd_off)
            t = f.read(tmd)
            sig = {0x10003: 0x23C, 0x10004: 0x13C, 0x10005: 0x7C}.get(int.from_bytes(t[:4], "big"))
            if not sig:
                return None
            body = t[4 + sig:]
            first = body[0xC4 + 64 * 0x24:]
            if int.from_bytes(first[6:8], "big") & 1:   # content type: encrypted with the title key
                return True
            f.seek(tmd_off + al(tmd))
            return not (f.read(0x200)[0x18F] & 4)
    except (OSError, struct.error, IndexError):
        return None


def ncsd_parts(path):
    """A cartridge image's partitions: [(index, offset, size, decrypted)]. 0 = the game, 1 = its manual,
    2 = the Download Play child, 6/7 = system update data."""
    with open(path, "rb") as f:
        h = f.read(0x200)
        if h[0x100:0x104] != b"NCSD":
            return []
        out = []
        for i in range(8):
            off, size = struct.unpack_from("<II", h, 0x120 + i * 8)
            if size:
                f.seek(off * 0x200)
                n = f.read(0x200)
                out.append((i, off * 0x200, size * 0x200, bool(n[0x18F] & 4)))
        return out


def cia_parts(path):
    """The partitions of a cartridge image that go into a .cia: the game, plus the manual and Download Play child
    when they're decrypted too (the system update partitions never do)."""
    return [p for p in ncsd_parts(path) if p[0] == 0 or (p[0] in (1, 2) and p[3])]


def n3ds_install_size(path):
    """Roughly what installing this takes on the 3DS: a cartridge image is padded to the card's size, the game isn't."""
    try:
        parts = cia_parts(path)
        return sum(p[2] for p in parts) if parts else os.path.getsize(path)
    except OSError:
        return None


def n3ds_base(tid):
    """Updates (0004000E) and DLC (0004008C) belong to the game with the same low half (00040000)."""
    tid = tid.lower()
    if tid[:8] in ("0004000e", "0004008c"):
        return "00040000" + tid[8:]
    return tid


def n3ds_kind(tid):
    return {"0004000e": "update", "0004008c": "dlc"}.get(tid.lower()[:8], "base")


# ---------------------------------------------------------------- cartridge headers

def _ascii(b):
    return b.split(b"\0")[0].decode("ascii", "replace").strip()


def cart_header(system, path):
    """Game code and internal title from a cartridge ROM's header (what the console itself reads)."""
    try:
        with open(path, "rb") as f:
            h = f.read(0x200)
    except OSError:
        return {}
    if system == "nds" and len(h) >= 0x10:
        return {"serial": _ascii(h[0x0C:0x10]), "internal": _ascii(h[0:0x0C])}
    if system == "gba" and len(h) >= 0xB0:
        return {"serial": _ascii(h[0xAC:0xB0]), "internal": _ascii(h[0xA0:0xAC])}
    if system in ("gb", "gbc") and len(h) >= 0x150:
        cgb = h[0x143] in (0x80, 0xC0)
        return {"internal": _ascii(h[0x134:0x143 if cgb else 0x144])}
    if system == "n64" and len(h) >= 0x40:
        if h[:4] == b"\x37\x80\x40\x12":     # .v64: byte-swapped
            h = bytes(b for i in range(0, 0x40, 2) for b in (h[i + 1], h[i]))
        elif h[:4] == b"\x40\x12\x37\x80":   # .n64: little-endian words
            h = b"".join(h[i:i + 4][::-1] for i in range(0, 0x40, 4))
        return {"serial": _ascii(h[0x3B:0x3F]), "internal": _ascii(h[0x20:0x34])}
    return {}


def n64_bigendian(data):
    """No-Intro lists N64 ROMs in big-endian (.z64) order."""
    if data[:4] == b"\x37\x80\x40\x12":
        a = bytearray(data)
        a[0::2], a[1::2] = data[1::2], data[0::2]
        return bytes(a)
    if data[:4] == b"\x40\x12\x37\x80":
        a = bytearray(len(data))
        for i in range(4):
            a[i::4] = data[3 - i::4]
        return bytes(a)
    return data


def crc32(system, path, limit=600 * 2 ** 20):
    """CRC32 of the ROM as No-Intro lists it (headerless NES/SNES, big-endian N64); None if too big."""
    return cart_sums(system, path, limit)[0]


RA_MAX = 64 * 1024 * 1024   # RetroAchievements hashes at most the first 64 MB of a cartridge (rcheevos MAX_BUFFER_SIZE)


def cart_sums(system, path, limit=600 * 2 ** 20):
    """(CRC32 as No-Intro lists it, MD5 as RetroAchievements hashes it), from ONE read of the file; (None, None) if it's
    too big or unreadable. The two skip headers by different rules: No-Intro's NES CRC skips an iNES header, RetroAchievements
    an iNES or FDS one; a SNES copier header is "size % 1024 == 512" for No-Intro and "size % 8 KB == 512" for
    RetroAchievements (rcheevos rc_hash_rom.c). N64 is hashed in big-endian (.z64) order by both. A DS game's
    RetroAchievements hash is its own method (nds_ra_md5: a few MB of the file, not the whole thing)."""
    try:
        size = os.path.getsize(path)
        if size > limit:
            return None, None
        with open(path, "rb") as f:
            if system == "n64":
                data = n64_bigendian(f.read())
                return "%08x" % zlib.crc32(data), hashlib.md5(data[:RA_MAX]).hexdigest()
            head = f.read(16)
            crc_skip = ra_skip = 0
            if system == "nes":
                crc_skip = 16 if head[:4] == b"NES\x1a" else 0
                ra_skip = 16 if head[:4] in (b"NES\x1a", b"FDS\x1a") and size > 16 else 0
            elif system == "snes":
                crc_skip = 512 if size % 1024 == 512 else 0
                ra_skip = 512 if size % 0x2000 == 512 else 0
            f.seek(0)
            c, m, pos = 0, hashlib.md5(), 0
            while True:
                b = f.read(4 << 20)
                if not b:
                    break
                if pos + len(b) > crc_skip:
                    c = zlib.crc32(b[max(0, crc_skip - pos):], c)
                if pos + len(b) > ra_skip and pos < ra_skip + RA_MAX:
                    m.update(b[max(0, ra_skip - pos):ra_skip + RA_MAX - pos])
                pos += len(b)
        md5 = nds_ra_md5(path) if system == "nds" else m.hexdigest()
        return "%08x" % c, md5
    except OSError:
        return None, None


def nds_ra_md5(path):
    """A DS game's RetroAchievements hash (rcheevos rc_hash_nintendo_ds): MD5 of the header's first 0x160 bytes, the
    ARM9 and ARM7 code and the 0xA00-byte icon/title block (zero-padded when the file ends first), past a 512-byte
    SuperCard header if there is one. None if it doesn't look like a DS game."""
    try:
        with open(path, "rb") as f:
            head = f.read(512)
            off = 0
            if head[:4] == b"\x2e\x00\x00\xea" and head[0xB0:0xB4] == b"\x44\x46\x96\x00":
                off = 512
                head = f.read(512)
            if len(head) < 512:
                return None
            arm9_addr, arm9_size = struct.unpack_from("<I", head, 0x20)[0], struct.unpack_from("<I", head, 0x2C)[0]
            arm7_addr, arm7_size = struct.unpack_from("<I", head, 0x30)[0], struct.unpack_from("<I", head, 0x3C)[0]
            icon_addr = struct.unpack_from("<I", head, 0x68)[0]
            if arm9_size + arm7_size > 16 * 1024 * 1024:
                return None
            m = hashlib.md5(head[:0x160])
            for addr, n in ((arm9_addr, arm9_size), (arm7_addr, arm7_size)):
                f.seek(addr + off)
                m.update(f.read(n))
            f.seek(icon_addr + off)
            icon = f.read(0xA00)
            m.update(icon + b"\x00" * (0xA00 - len(icon)))
            return m.hexdigest()
    except OSError:
        return None


# ---------------------------------------------------------------- Xbox 360

XDVDFS_OFFSETS = (0, 0xFD90000, 0x2080000, 0x18300000)   # plain xiso, XGD2, XGD3, XGD1 game partitions


def _xdvdfs_find(f, part, dir_sector, dir_size, want):
    """Find a file in an XDVDFS directory (a binary tree of entries): (sector, size) or None."""
    f.seek(part + dir_sector * 2048)
    table = f.read(min(dir_size, 1 << 20))
    seen = set()
    todo = [0]
    while todo:
        off = todo.pop()
        if off in seen or off + 14 > len(table):
            continue
        seen.add(off)
        left, right, sector, size, attr, nlen = struct.unpack_from("<HHIIBB", table, off)
        if left == 0xFFFF and right == 0xFFFF:
            continue
        name = table[off + 14:off + 14 + nlen].decode("latin-1")
        if name.lower() == want:
            return sector, size
        for nxt in (left, right):
            if nxt and nxt != 0xFFFF:
                todo.append(nxt * 4)
    return None


def xex_title_id(data):
    """Title ID from a XEX2 header (optional header 0x40006, execution info)."""
    if data[:4] != b"XEX2":
        return None
    count = struct.unpack_from(">I", data, 0x14)[0]
    for i in range(min(count, 64)):
        key, val = struct.unpack_from(">II", data, 0x18 + i * 8)
        if key == 0x40006 and val + 0x10 <= len(data):
            return "%08X" % struct.unpack_from(">I", data, val + 0x0C)[0]
    return None


def x360_iso_title(path):
    """An Xbox 360 disc image's title ID, from default.xex inside it."""
    try:
        with open(path, "rb") as f:
            for part in XDVDFS_OFFSETS:
                f.seek(part + 0x10000)
                vd = f.read(0x1C)
                if vd[:20] != b"MICROSOFT*XBOX*MEDIA":
                    continue
                root, rsize = struct.unpack_from("<II", vd, 20)
                hit = _xdvdfs_find(f, part, root, rsize, "default.xex")
                if not hit:
                    return None
                f.seek(part + hit[0] * 2048)
                return xex_title_id(f.read(min(hit[1], 0x10000)))
    except (OSError, struct.error):
        pass
    return None


def x360_package(path):
    """An Xbox 360 content package (STFS: CON/LIVE/PIRS): its title ID, name and content type."""
    try:
        with open(path, "rb") as f:
            h = f.read(0x1000)
    except OSError:
        return None
    if h[:4] not in (b"CON ", b"LIVE", b"PIRS") or len(h) < 0x500:
        return None
    ctype = struct.unpack_from(">I", h, 0x344)[0]
    name = h[0x411:0x411 + 0x80].decode("utf-16-be", "replace").split("\0")[0].strip()
    return {"tid": "%08X" % struct.unpack_from(">I", h, 0x360)[0], "name": name,
            "kind": {0x2: "dlc", 0xB0000: "update", 0x7000: "game", 0x80000: "demo"}.get(ctype, "content")}


# ---------------------------------------------------------------- GameCube / Wii discs

def disc_id(path):
    """The 6-character game ID (e.g. GZLE01) from a GameCube/Wii disc image's header."""
    try:
        with open(path, "rb") as f:
            h = f.read(0x8060)
    except OSError:
        return None
    off = 0x58 if h[:3] in (b"RVZ", b"WIA") else 0x200 if h[:4] == b"WBFS" else 0x8000 if h[:4] == b"CISO" else 0
    gid = h[off:off + 6]
    if len(gid) == 6 and all(48 <= c <= 57 or 65 <= c <= 90 for c in gid):
        return gid.decode()
    return None


def wad_tid(path):
    """A WiiWare / Virtual Console .wad's title ID (16 hex digits, e.g. 0001000157424d50 = WBMP), from its TMD: the WAD
    header (0x20) names the sizes of the certificate chain, ticket and TMD, each section padded to 64 bytes; the TMD
    holds the title ID at 0x18C. Its save is filed under that ID (title/00010001/57424d50), so it links to the game."""
    try:
        with open(path, "rb") as f:
            h = f.read(0x20)
            if len(h) < 0x20 or int.from_bytes(h[0:4], "big") != 0x20:
                return None
            cert, ticket = int.from_bytes(h[8:12], "big"), int.from_bytes(h[16:20], "big")
            pad = lambda n: (n + 0x3F) & ~0x3F  # noqa: E731
            f.seek(pad(0x20) + pad(cert) + pad(ticket) + 0x18C)
            t = f.read(8)
    except OSError:
        return None
    return t.hex() if len(t) == 8 and t[:4] in (b"\x00\x01\x00\x01", b"\x00\x01\x00\x02") else None


def disc_title(path):
    """A GameCube/Wii disc image's own title from its header ("Super Smash Bros Melee"), or None. A mod keeps the
    game's ID but often renames the disc ("Super Smash Bros. Melee: Akaneia 1.0.0")."""
    try:
        with open(path, "rb") as f:
            h = f.read(0x8400)
    except OSError:
        return None
    off = 0x58 if h[:3] in (b"RVZ", b"WIA") else 0x200 if h[:4] == b"WBFS" else 0x8000 if h[:4] == b"CISO" else 0
    raw = h[off + 0x20:off + 0x400].split(b"\0")[0]
    for enc in ("utf-8", "shift_jis", "latin-1"):
        try:
            t = raw.decode(enc).strip()
            return t or None
        except UnicodeDecodeError:
            continue
    return None


def _ncch_plain(f, base, n):
    """Is this NCCH's content readable (decrypted), whatever its header flags say?"""
    exefs, exefs_len = struct.unpack_from("<II", n, 0x1A0)
    romfs, romfs_len = struct.unpack_from("<II", n, 0x1B0)
    if exefs_len:
        f.seek(base + exefs * 0x200)
        e = f.read(0x50)
        names = [e[i * 16:i * 16 + 8].split(b"\0")[0] for i in range(5)]
        if not any(names) or not all(all(32 < c < 127 for c in x) for x in names if x):
            return False
        if b".code" not in names and b"icon" not in names and b"banner" not in names and b"logo" not in names:
            return False
    if romfs_len:
        f.seek(base + romfs * 0x200)
        if f.read(4) != b"IVFC":
            return False
    return bool(exefs_len or romfs_len)


def n3ds_partitions(f, head):
    """Byte offsets of the NCCH partitions in a .3ds/.cci (NCSD), .cxi (NCCH) or .cia."""
    if head[0x100:0x104] == b"NCSD":
        return [struct.unpack_from("<I", head, 0x120 + i * 8)[0] * 0x200 for i in range(8) if struct.unpack_from("<I", head, 0x124 + i * 8)[0]]
    if head[0x100:0x104] == b"NCCH":
        return [0]
    al = lambda x: (x + 63) & ~63
    hdr, cert, tik, tmd = (int.from_bytes(head[o:o + 4], "little") for o in (0, 8, 0x0C, 0x10))
    tmd_off = al(hdr) + al(cert) + al(tik)
    f.seek(tmd_off)
    t = f.read(tmd)
    sig = {0x10003: 0x23C, 0x10004: 0x13C, 0x10005: 0x7C}.get(int.from_bytes(t[:4], "big"))
    if not sig:
        return []
    body = t[4 + sig:]
    count = struct.unpack_from(">H", body, 0x9E)[0]
    off, out = tmd_off + al(tmd), []
    for i in range(count):
        rec = body[0xC4 + 64 * 0x24 + i * 0x30:]
        if int.from_bytes(rec[6:8], "big") & 1:   # encrypted with the title key: not something a flag fixes
            return None
        out.append(off)
        off += al(struct.unpack_from(">Q", rec, 8)[0])
    return out


def n3ds_crypto(path):
    """'none' (decrypted, flagged so), 'flag' (decrypted, but the header still says encrypted: an old decryption tool
    left the NoCrypto flag unset, and emulators then refuse it), 'encrypted', or None if it can't be read."""
    try:
        with open(path, "rb") as f:
            head = f.read(0x4000)
            parts = n3ds_partitions(f, head)
            if parts is None:
                return "encrypted"
            if not parts:
                return None
            # the game is the first partition; the others (manual, Download Play child, system update) aren't needed
            # to play it, and old decryption tools often left them encrypted
            f.seek(parts[0])
            n = f.read(0x200)
            if n[0x100:0x104] != b"NCCH":
                return None
            if n[0x18F] & 4:
                return "none"
            return "flag" if _ncch_plain(f, parts[0], n) else "encrypted"
    except (OSError, struct.error, IndexError):
        return None


def n3ds_fix_flags(path):
    """Mark a decrypted-but-unflagged game as decrypted: per NCCH, crypto method 0 (0x18B) and NoCrypto (0x18F bit 2).
    Only touches partitions whose contents really are plain. Returns [(offset, old byte, new byte)] for undoing."""
    changed = []
    with open(path, "r+b") as f:
        head = f.read(0x4000)
        for base in n3ds_partitions(f, head) or []:
            f.seek(base)
            n = f.read(0x200)
            if n[0x100:0x104] != b"NCCH" or n[0x18F] & 4 or not _ncch_plain(f, base, n):
                continue
            for off, new in ((0x18B, 0), (0x18F, (n[0x18F] & ~0x21) | 4)):   # 0x01 fixed key, 0x20 seed crypto
                if n[off] != new:
                    f.seek(base + off)
                    f.write(bytes([new]))
                    changed.append((base + off, n[off], new))
    return changed


def wiiu_meta(folder):
    """A Wii U game in the loadiine / Cemu folder layout (code/, content/, meta/): its title ID, kind and English name from
    meta/meta.xml, and the total size of the folder. None if it isn't one."""
    import xml.etree.ElementTree as ET
    meta = os.path.join(folder, "meta", "meta.xml")
    try:
        root = ET.parse(meta).getroot()
    except (OSError, ET.ParseError):
        return None
    tid = (root.findtext("title_id") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{16}", tid):
        return None
    name = (root.findtext("longname_en") or root.findtext("shortname_en") or "").strip()
    kind = {"00050000": "game", "0005000e": "update", "0005000c": "dlc"}.get(tid[:8], "game")
    size = 0
    for dirpath, _, files in os.walk(folder):
        for fn in files:
            try:
                size += os.path.getsize(os.path.join(dirpath, fn))
            except OSError:
                pass
    if kind == "update" and size >= 2 ** 30:   # an update merged into the game's folder (as Cemu / loadiine keep them): playable
        kind = "game"
    small = {"of", "the", "and", "a", "an", "in", "for", "to"}
    words = name.split()
    words = [w if not (w.isupper() and (len(w) > 2 or w.lower() in small)) else (w.lower() if i and w.lower() in small else w.capitalize())
             for i, w in enumerate(words)]   # "THE LEGEND OF ZELDA Twilight Princess HD" -> "The Legend of Zelda Twilight Princess HD"
    return {"tid": tid, "kind": kind, "name": " ".join(words), "size": size}

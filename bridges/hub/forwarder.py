r"""HOME Menu icons for DS and GBA games on the 3DS: 3DS-mode forwarders in the style of YANBF (MIT licensed generator).

Each icon is a small 3DS title that boots /_nds/ntr-forwarder/sdcard.nds, which starts nds-bootstrap with the ROM
named in its romfs/path.txt. Name and icon come from the ROM's own banner; the HOME Menu banner is the game's box
art from GameTDB when there is one, else the dashboard's cartridge art, else the icon itself. 3DS-mode forwarders
have no 40-title limit (that's DSiWare-style ones).

Needs, in RC3DS_TOOLS (<hub folder>\tools\yanbf): bannertool.exe, makerom.exe and data\ (forwarder.elf,
build-cia.rsf, dsboot.wav) from the YANBF Windows release. Unique IDs come from 0xFF400-0xFF7FF, as YANBF uses.
"""
import io
import os
import shutil
import subprocess
import tempfile
import urllib.request

TOOLS = os.environ.get("RC3DS_TOOLS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "yanbf"))
UID_FIRST, UID_LAST = 0xFF400, 0xFF7FF
GAMETDB_REGION = {"D": "DE", "E": "US", "F": "FR", "H": "NL", "I": "IT", "J": "JA", "K": "KO", "R": "RU", "S": "ES", "T": "US", "U": "AU"}


def available():
    return all(os.path.exists(os.path.join(TOOLS, x)) for x in ("bannertool.exe", "makerom.exe", r"data\forwarder.elf", r"data\build-cia.rsf"))


def banner_offset(header):
    return int.from_bytes(header[0x68:0x6C], "little")


def banner_titles(banner):
    """English title lines, e.g. ["Pokemon HeartGold", "Nintendo"]."""
    t = banner[0x340:0x440].decode("utf-16-le", "replace").split("\0")[0]
    lines = [x.strip() for x in t.split("\n") if x.strip()]
    return lines or ["DS game"]


def icon_image(banner):
    from PIL import Image
    pal = [int.from_bytes(banner[0x220 + i * 2:0x222 + i * 2], "little") for i in range(16)]
    pal = [(255, 255, 255) if i == 0 else ((v & 0x1F) * 255 // 31, ((v >> 5) & 0x1F) * 255 // 31, ((v >> 10) & 0x1F) * 255 // 31)
           for i, v in enumerate(pal)]
    img = Image.new("RGB", (32, 32))
    px = img.load()
    for t in range(16):
        for i in range(32):
            byte = banner[0x20 + t * 32 + i]
            y, x = (t // 4) * 8 + i // 4, (t % 4) * 8 + (i % 4) * 2
            px[x, y], px[x + 1, y] = pal[byte & 0xF], pal[byte >> 4]
    return img.resize((48, 48), Image.BILINEAR)


def box_art(gamecode):
    region = GAMETDB_REGION.get(gamecode[3:4], "EN")
    for reg in (region, "EN", "US"):
        try:
            req = urllib.request.Request(f"https://art.gametdb.com/ds/coverM/{reg}/{gamecode}.jpg", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                if r.status == 200:
                    return r.read()
        except OSError:
            continue
    return None


def banner_image(art_bytes, fallback):
    """256x128 with the art centred at full height (what bannertool's static banner wants)."""
    from PIL import Image
    img = Image.open(io.BytesIO(art_bytes)).convert("RGBA") if art_bytes else fallback.convert("RGBA")
    w, h = img.size
    img = img.resize((max(1, 128 * w // h), 128), Image.LANCZOS)
    out = Image.new("RGBA", (256, 128), (0, 0, 0, 0))
    out.paste(img, ((256 - img.size[0]) // 2, 0))
    return out


def run(args, cwd):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True,   # below normal priority: another program comes first
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    if r.returncode != 0:
        raise RuntimeError(f"{os.path.basename(args[0])} failed: {(r.stdout + r.stderr).strip()[-300:]}")


def build(header, banner, sd_path, unique_id, art_file=None, name=None):
    """The forwarder CIA's bytes. header = the ROM's first 0x200 bytes, banner = its banner (at least 0x840 bytes).
    name: the dashboard's name for the game, used when the banner's English line isn't in Latin letters (ROM hacks)."""
    code = header[0x0C:0x10].decode("latin-1")
    lines = banner_titles(banner)
    title, publisher = (" ".join(lines[:-1]), lines[-1]) if len(lines) > 1 else (lines[0], "")
    if name and not all(ord(ch) < 0x250 for ch in title):
        title = name
    icon = icon_image(banner)
    art = box_art(code) or read_art(art_file)
    return make_cia(icon, banner_image(art, icon), title, publisher, sd_path, unique_id, code)


# GBA games: a HOME Menu icon is mGBA itself (.github/workflows/mgba-forwarder.yml), built once, that opens the game
# named in the icon's romfs path.txt and closes with it. In RC3DS_TOOLS\mgba: mgba-forwarder.elf, mgba-forwarder.rsf
# and gba-boot.wav from that build. (GBARunner2, which TWiLight Menu++ uses, gets the colours and text of big ROM
# hacks wrong; mGBA runs them properly and has the HOME button, sleep and save states.)
MGBA_DIR = os.path.join(TOOLS, "mgba")
MGBA_FILES = ("mgba-forwarder.elf", "mgba-forwarder.rsf", "gba-boot.wav")


def gba_available():
    return all(os.path.exists(os.path.join(TOOLS, x)) for x in ("bannertool.exe", "makerom.exe")) \
        and all(os.path.exists(os.path.join(MGBA_DIR, x)) for x in MGBA_FILES)


def read_art(art_file):
    if art_file and os.path.exists(art_file):
        with open(art_file, "rb") as f:
            return f.read()
    return None


def cover_icon(art_bytes, label="GBA"):
    """A 48x48 icon from box art: the whole cover, centred on black. Without art, a plain tile saying what it is."""
    from PIL import Image, ImageDraw
    out = Image.new("RGB", (48, 48), (20, 20, 28))
    if art_bytes:
        img = Image.open(io.BytesIO(art_bytes)).convert("RGBA")
        img.thumbnail((48, 48), Image.LANCZOS)
        out.paste(img, ((48 - img.size[0]) // 2, (48 - img.size[1]) // 2), img)
    else:
        d = ImageDraw.Draw(out)
        d.rounded_rectangle((4, 12, 43, 35), radius=6, fill=(84, 63, 160))
        d.text((14 if len(label) == 3 else 18, 18), label, fill=(255, 255, 255))
    return out


def build_gba(header, sd_path, unique_id, name, art_file=None):
    """A GBA game's forwarder CIA. header = the ROM's first 0xC0 bytes (for its game code); name = the dashboard's name."""
    code = header[0xAC:0xB0].decode("latin-1") if len(header) >= 0xB0 else ""
    art = read_art(art_file)
    icon = cover_icon(art)
    return make_cia(icon, banner_image(art, icon), name, "Game Boy Advance", sd_path, unique_id, code,
                    elf=os.path.join(MGBA_DIR, "mgba-forwarder.elf"), rsf=os.path.join(MGBA_DIR, "mgba-forwarder.rsf"),
                    sound=os.path.join(MGBA_DIR, "gba-boot.wav"), code_prefix="CTR-P-")


def build_gb(rom, rom_name, unique_id, name, art_file, system, saves):
    """A Game Boy or Game Boy Color game's own 3DS title, the game built in: the 3DS has no Game Boy hardware, so like
    Nintendo's own Virtual Console titles it carries an emulator (mGBA's). rom_name is the game's name in the title
    (its save is <rom_name without extension>.sav in `saves`, where the 3DS bridge syncs it with the cloud)."""
    art = read_art(art_file)
    label = "GBC" if system == "gbc" else "GB"
    icon = cover_icon(art, label)
    return make_cia(icon, banner_image(art, icon), name, "Game Boy Color" if system == "gbc" else "Game Boy", None, unique_id, "",
                    elf=os.path.join(MGBA_DIR, "mgba-forwarder.elf"), rsf=os.path.join(MGBA_DIR, "mgba-forwarder.rsf"),
                    sound=os.path.join(MGBA_DIR, "gba-boot.wav"), code_prefix="CTR-P-",
                    path_text=f"romfs:/{rom_name}\nsaves={saves}", romfs_files={rom_name: rom})


def make_cia(icon, banner, title, publisher, sd_path, unique_id, code, elf=None, rsf=None, sound=None, code_prefix="CTR-H-",
             path_text=None, romfs_files=None):
    work = tempfile.mkdtemp(prefix="rc-fwd-")
    try:
        icon.save(os.path.join(work, "icon.png"))
        banner.save(os.path.join(work, "banner.png"))
        tools = TOOLS
        run([os.path.join(tools, "bannertool.exe"), "makesmdh", "-i", "icon.png", "-s", title[:64], "-l", title[:128],
             "-p", (publisher or "Retro Cloud")[:64], "-o", "icon.smdh"], work)
        run([os.path.join(tools, "bannertool.exe"), "makebanner", "-i", "banner.png", "-a", sound or os.path.join(tools, "data", "dsboot.wav"),
             "-o", "banner.bin"], work)
        os.makedirs(os.path.join(work, "romfs"))
        with open(os.path.join(work, "romfs", "path.txt"), "w", encoding="utf-8", newline="\n") as f:
            f.write(path_text or "sd:" + sd_path)
        for fn, data in (romfs_files or {}).items():   # a game carried in the title
            with open(os.path.join(work, "romfs", fn), "wb") as f:
                f.write(data)
        safe_title = "".join(ch for ch in title if ch.isalnum() or ch in " -")[:32] or "DS game"
        run([os.path.join(tools, "makerom.exe"), "-f", "cia", "-target", "t", "-exefslogo", "-rsf", rsf or os.path.join(tools, "data", "build-cia.rsf"),
             "-elf", elf or os.path.join(tools, "data", "forwarder.elf"), "-banner", "banner.bin", "-icon", "icon.smdh", "-DAPP_ROMFS=romfs",
             "-major", "1", "-minor", "6", "-micro", "3", "-DAPP_VERSION_MAJOR=1", "-o", "out.cia",
             f"-DAPP_PRODUCT_CODE={code_prefix}{code if code.isalnum() else 'RCFW'}", f"-DAPP_TITLE={safe_title}", f"-DAPP_UNIQUE_ID={unique_id}"], work)
        with open(os.path.join(work, "out.cia"), "rb") as f:
            return f.read(), title
    finally:
        shutil.rmtree(work, ignore_errors=True)


def to_cia(src, dest):
    """A .3ds (cartridge image) or .cxi converted to an installable .cia with makerom. Needs a decrypted file."""
    tools = TOOLS
    if src.lower().endswith(".cxi"):
        args = [os.path.join(tools, "makerom.exe"), "-f", "cia", "-content", f"{src}:0:0", "-ignoresign", "-target", "p", "-o", dest]
    else:
        args = [os.path.join(tools, "makerom.exe"), "-ciatocci" if src.lower().endswith(".cia") else "-ccitocia", src, "-o", dest]
    run(args, os.path.dirname(dest) or ".")
    if not os.path.exists(dest) or os.path.getsize(dest) < 0x2020:
        raise RuntimeError("makerom didn't produce a .cia")


def title_id(unique_id):
    return f"00040000{unique_id << 8:08x}"


def next_unique_id(used):
    for uid in range(UID_FIRST, UID_LAST + 1):
        if uid not in used:
            return uid
    raise RuntimeError("all 1024 HOME Menu icon slots are in use")

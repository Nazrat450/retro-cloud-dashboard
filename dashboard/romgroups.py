"""Which files are the same game: grouped by what's inside them (romid), named from official lists (romdb).

  Switch, 3DS, Xbox 360  the title ID: a game, its updates and its DLC share one group
  GameCube / Wii         the disc's game ID (any region)
  cartridges             the No-Intro entry the file's CRC32 matches; a file that matches nothing keeps its own
                         name and is its own game (a ROM hack), noted as based on the game its header names
  everything else        the file's name, without region / revision / dump tags

romdb/links.json holds the few links no ID can make (a Japanese and a US release of one game, a bonus app),
each with the reason.
"""
import json
import os
import functools
import re
import threading

import romid

HERE = os.path.dirname(os.path.abspath(__file__))
DB_DIR = os.path.join(HERE, "romdb")
_DB = {}
_LOCK = threading.Lock()

CART = ("nds", "gba", "gb", "gbc", "n64", "snes", "nes", "smd", "sms", "gg")
X360_PACKAGE = re.compile(r"(^|/)([0-9A-Fa-f]{8})/[0-9A-Fa-f]{8}/[0-9A-Fa-f]{20,}$")


def db(name):
    with _LOCK:
        if name not in _DB:
            try:
                _DB[name] = json.load(open(os.path.join(DB_DIR, name + ".json"), encoding="utf-8"))
            except (OSError, ValueError):
                _DB[name] = {}
            try:   # titles the downloaded lists don't have (taken off the eShop, say), added by hand
                _DB[name].update(json.load(open(os.path.join(DB_DIR, name + "-extra.json"), encoding="utf-8")))
            except (OSError, ValueError):
                pass
            if name in CART:   # serial -> official names, for telling a hack from a renamed copy
                ser = {}
                for crc, rec in _DB[name].items():
                    if len(rec) > 1 and rec[1]:
                        ser.setdefault(rec[1], set()).add(rec[0])
                _DB[name + ":serial"] = ser
        return _DB[name]


def links():
    return db("links")


# ---------------------------------------------------------------- names

TAGS = re.compile(r"\s*(\([^)]*\)|\[[^\]]*\])")
JUNK = re.compile(r"(?i)[\s_-]*\b(decrypted|encrypted|trimmed|cleaned)\b")


@functools.lru_cache(maxsize=1 << 16)   # names are cleaned again and again on every library answer: each only once
def strip_tags(n):
    n = TAGS.sub("", n)
    n = JUNK.sub("", n)
    n = re.sub(r"[\s_-]+[vVbB]?\d+(\.\d+){1,3}\w*$", "", n)   # a ROM hack's version: "Smash_Remix_1.5.2", "ashgray-b4.5.3"
    n = n.replace("_", " ") if " " not in n else n
    return re.sub(r"\s+", " ", n).strip(" -_.")


@functools.lru_cache(maxsize=1 << 16)
def nice(n):
    """'Legend of Zelda, The - Phantom Hourglass' -> 'The Legend of Zelda - Phantom Hourglass'; no ™ ®."""
    n = re.sub(r"[™®©]", "", n)
    n = re.sub(r"【([^】]*)】\s*", r"\1: ", n)
    n = re.sub(r"^(.+?), (The|A|An)( - |: |$)", r"\2 \1\3", n)
    n = n.replace("\n", " ")
    return re.sub(r"\s+", " ", n).strip()


def words(n):
    """A title's words, for matching: no tags, articles, 'Version', punctuation or accents ("I & II" stays apart from "III")."""
    return list(_words(n))   # a new list each time: callers may change theirs


@functools.lru_cache(maxsize=1 << 16)
def _words(n):
    import unicodedata
    n = unicodedata.normalize("NFKD", strip_tags(n)).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    n = re.sub(r"['’.]", "", n)
    return tuple(w for w in re.split(r"[^a-z0-9]+", n) if w and w not in ("the", "version", "edition", "a", "an"))


def gkey(n):
    return "-".join(words(n))


@functools.lru_cache(maxsize=1 << 16)
def loose(n):
    """Looser still, for a filename against an official title: spacing doesn't matter ("Bomber Man" = "Bomberman")."""
    return "".join(words(n))


def file_label(fn):
    """What sets this file apart from other copies of the same game: region, revision, languages, dump."""
    tags = [t.strip("()[]") for t in re.findall(r"\([^)]*\)|\[[^\]]*\]", fn)]
    keep = []
    region = {"E": "Europe", "U": "USA", "J": "Japan", "W": "World", "UE": "USA, Europe", "A": "Australia", "K": "Korea"}
    for t in tags:
        if re.fullmatch(r"[A-Z]{3}-[A-Z]-[A-Z0-9]{4}", t):   # a 3DS product code (GodMode9 dump names)
            continue
        t = region.get(t, t)
        if re.fullmatch(r"[0-9A-Fa-f]{16}", t) or re.fullmatch(r"v\d+", t) or re.search(r"(?i)nsw2u|\.(xyz|vip|com)$|GB\)?$|^\d+(\.\d+)? GB$", t):
            continue
        if re.fullmatch(r"(En|Ja|Fr|De|Es|It|Nl|Pt|Ru|Ko|Zh|Pl|Cs|Hu|Sk|Sv|No|Da|Fi)(,\w\w)*", t):
            continue
        keep.append(t)
    if re.search(r"(?i)decrypted", fn):
        keep.append("decrypted")
    return ", ".join(keep)


# ---------------------------------------------------------------- what a file is

def identify(system, path):
    """The IDs inside a file (see romid); cached by the caller on path + size + mtime."""
    if system == "switch":
        ts = romid.switch_titles(path)
        return {"titles": ts} if ts else {}
    if system == "3ds":
        t = romid.n3ds_tid(path)
        return {"tid": t, "crypto": romid.n3ds_crypto(path), "installSize": romid.n3ds_install_size(path)} if t else {}
    if system == "x360":
        if path.lower().endswith(".iso"):
            t = romid.x360_iso_title(path)
            return {"tid": t, "kind": "game"} if t else {}
        return romid.x360_package(path) or {}
    if system == "wii" and path.lower().endswith(".wad"):   # WiiWare / Virtual Console: no disc, a title ID
        t = romid.wad_tid(path)
        return {"tid": t} if t else {"wad": True}
    if system in ("gc", "wii"):
        g = romid.disc_id(path)
        return {"discId": g, "discTitle": romid.disc_title(path)} if g else {}
    if system == "wiiu":
        return romid.wiiu_meta(path) or {}
    if system in CART:
        out = romid.cart_header(system, path)
        c, md5 = romid.cart_sums(system, path)   # one read: No-Intro's CRC and RetroAchievements' hash
        if c:
            out["crc"] = c
        if md5:
            out["ramd5"] = md5
        return out
    return {}


def classify(system, rel, fn, info):
    """{gid, part (game|update|dlc|extra), official?, basedOn?, label, tid?} for one NAS file."""
    stem = os.path.splitext(fn)[0]
    stem = re.sub(r"(?i)\.nkit$", "", stem)
    stem = re.sub(r"^[0-9A-Fa-f]{16}\s+|\.(standard|legit|piratelegit)$", "", stem)   # GodMode9 dump names
    own = strip_tags(stem)
    out = {"label": file_label(fn), "part": "game"}
    L = links().get(system, {})
    if system == "switch" and info.get("titles"):
        metas = info["titles"]
        main = next((t for t in metas if t["kind"] == "base"), None) or next((t for t in metas if t["kind"] == "update"), None) or metas[0]
        base = main["base"]
        link = L.get(base) or {}
        out["part"] = {"base": "game", "update": "update", "dlc": "dlc"}[main["kind"]] if not link.get("partOf") else link.get("kind", "extra")
        base = link.get("partOf") or link.get("sameGameAs") or base
        out.update(gid=f"switch:{base}", tid=main["tid"], titles=[t["tid"] for t in metas])
        names = db("switch")
        nm = (L.get(main["tid"]) or {}).get("name") or names.get(main["tid"], "")
        if main["kind"] == "dlc" or out["part"] == "extra":
            m = re.search(r"\[DLC ([^\]]+)\]|\[([^\]\d][^\]]*(Outfit|Hat|Wig|Mask|Hood|Armou?r)[^\]]*)\]", fn)
            out["label"] = nice(nm) if nm and not nm.startswith("JP:") else (m.group(1) or m.group(2)) if m else own
        elif main["kind"] == "update":
            v = re.search(r"\[v(\d+)\]", fn) or re.search(r"(?i)update v?([\d.]+)", fn)
            out["label"] = ("update " + (f"v{int(v.group(1)) >> 16}" if v.group(1).isdigit() and int(v.group(1)) >= 65536 else v.group(1).strip("."))) if v else ""
        else:
            out["label"] = ", ".join(x for x in (link.get("region"), "base game") if x)
        return out
    if system == "3ds" and info.get("tid"):
        base = romid.n3ds_base(info["tid"])
        out.update(gid=f"3ds:{base}", tid=info["tid"], crypto=info.get("crypto"), installSize=info.get("installSize"), part={"base": "game", "update": "update", "dlc": "dlc"}[romid.n3ds_kind(info["tid"])])
        return out
    if system == "x360" and info.get("tid"):
        out.update(gid=f"x360:{info['tid'].upper()}", tid=info["tid"].upper(), part={"game": "game", "dlc": "dlc", "update": "update"}.get(info.get("kind"), "extra"))
        if out["part"] != "game":
            m = re.search(r"([^/]+)/" + info["tid"] + "/", rel, re.I)
            out["label"] = strip_tags(m.group(1)) if m else info.get("name") or fn
        return out
    if system == "wiiu" and info.get("tid"):   # updates (0005000E) and DLC (0005000C) join their game (00050000)
        out.update(gid=f"wiiu:00050000{info['tid'][8:]}", tid=info["tid"], part={"game": "game", "update": "update", "dlc": "dlc"}[info.get("kind", "game")])
        if out["part"] != "game":
            out["label"] = out["part"]
        return out
    if system == "wii" and info.get("tid"):   # WiiWare / Virtual Console (.wad): its save is filed under this title ID
        out["tid"] = info["tid"]
    if system in ("gc", "wii") and info.get("discId"):
        d = info["discId"]
        # a mod that keeps the game's ID (Melee's ACE Build, Akaneia: GALE01) but not its title is its own game, named
        # by its file and noted as based on the game; links.json holds the game's own title for the IDs mods reuse
        known = L.get(d) or {}
        if known.get("title") and info.get("discTitle") and loose(info["discTitle"]) != loose(known["title"]):
            out.update(gid=f"{system}:{gkey(own) or own.lower()}", discId=d, basedOn={"discId": d, "game": known.get("name") or known["title"]})
            return out
        out.update(gid=f"{system}:{d[:3]}{d[4:]}", discId=d)
        return out
    if system in CART and info.get("crc"):
        out["crc"] = info["crc"]
        rec = db(system).get(info["crc"])
        if rec:
            out.update(gid=f"{system}:{gkey(rec[0])}", official=rec[0])
            return out
        ser = info.get("serial")
        offs = db(system + ":serial").get(ser, set()) if ser else set()
        if offs and any(loose(o) == loose(own) for o in offs):
            o = next(o for o in offs if loose(o) == loose(own))
            out.update(gid=f"{system}:{gkey(o)}", official=o, label=", ".join(x for x in (out["label"], "not the No-Intro dump (trimmed or patched)") if x))
            return out
        if offs and system in ("nds", "gba"):   # N64 serials are reused (a kiosk demo shares one with a prototype)
            out["basedOn"] = {"serial": ser, "game": nice(strip_tags(sorted(offs, key=len)[0]))}
        out["gid"] = f"{system}:{gkey(own) or own.lower()}"
        out["unverified"] = True
        return out
    out["gid"] = f"{system}:{gkey(own) or own.lower()}"
    return out


def smdh_title(n):
    """A 3DS title's own two-line name as one: "Fire Emblem\\nThe Sacred Stones" -> "Fire Emblem: The Sacred Stones",
    "Mario vs.\\nDonkey Kong" -> "Mario vs. Donkey Kong", "Kirby & The\\nAMAZING MIRROR" -> "Kirby & The Amazing Mirror"."""
    lines = [x.strip() for x in n.split("\n") if x.strip()]
    if not lines:
        return n
    out = lines[0]
    for ln in lines[1:]:
        if ln.isupper() and len(ln) > 4:
            ln = " ".join(w.capitalize() if len(w) > 3 else w for w in ln.split())
        joiner = " " if re.search(r"(?i)(\b(the|of|and|vs\.?|a|an|in|&)|[-:,])$", out) or out.split()[-1].lower() in ("pokémon", "pokemon") else ": "
        out = out + joiner + ln
    return out


def group_name(system, gid, members, titles=None):
    """The game's name: the link table, then the official list for its ID, then its title's own name, then the files'."""
    tid = gid.split(":", 1)[1]
    L = links().get(system, {})
    if L.get(tid, {}).get("name"):
        return L[tid]["name"]
    if system == "switch":
        n = db("switch").get(tid)
        if n and not n.startswith("JP:"):
            return nice(n)
    if system == "3ds":
        n = db("3ds").get(tid)
        if n:
            return nice(n)
        if tid.startswith("00048004"):   # DSiWare: the low half is its DS game code, listed in the No-Intro DSi list
            n = db("dsiware").get(bytes.fromhex(tid[8:]).decode("ascii", "replace"))
            if n:
                return nice(strip_tags(n))
        for t in titles or []:
            if t.get("longName") or t.get("name"):
                return nice(smdh_title(t.get("longName") or t["name"]))
    games = [m for m in members if m.get("part") == "game"] or members
    off = [m["official"] for m in games if m.get("official")]
    if off:
        return nice(strip_tags(sorted(off, key=len)[0]))
    return nice(strip_tags(sorted((m["name"] for m in games), key=len)[0]))


REGIONS = {"USA", "Europe", "Japan", "World", "Germany", "France", "Italy", "Spain", "Australia", "Korea", "Asia", "Brazil",
           "Canada", "China", "Netherlands", "Sweden", "UK", "Scandinavia", "Taiwan", "Hong Kong", "Russia", "Latin America"}
REGION_CODES = {"E": "Europe", "U": "USA", "J": "Japan", "W": "World", "UE": "USA,Europe", "A": "Australia", "K": "Korea",
                "G": "Germany", "F": "France", "I": "Italy", "S": "Spain", "EUR": "Europe", "EU": "Europe", "US": "USA", "JPN": "Japan",
                "JAP": "Japan", "JP": "Japan", "KOR": "Korea", "AUS": "Australia"}
NOT_THE_GAME = re.compile(r"(?i)^(beta|proto|prototype|demo|kiosk|sample|preview|debug|pirate|unl|hack|trainer|translat|t[+-]|b\d*$|h\d.*$|o\d*$|p\d*$|t\d*$)")


def release(it):
    """Which release of a game a file is. Copies with the same release are the same game in another form or dump (a
    .cia and its .3ds, a revision, a second dump), so one can stand in for another when nobody picked; a different
    title ID, region, set of languages, hack, demo, prototype or trimmed/patched dump can't (another language, or saves
    that don't carry over)."""
    regions, langs, kinds = set(), "", set()
    tags = [t.strip("()[]").strip() for t in re.findall(r"\([^)]*\)|\[[^\]]*\]", it.get("file") or "")]
    for t in tags:
        t = REGION_CODES.get(t, t)
        bits = [b.strip() for b in t.split(",")]
        if bits and all(b in REGIONS for b in bits):
            regions.update(bits)
        elif re.fullmatch(r"(En|Ja|Fr|De|Es|It|Nl|Pt|Ru|Ko|Zh|Pl|Cs|Hu|Sk|Sv|No|Da|Fi)(,\w\w)*", t):
            langs = ",".join(sorted(t.split(",")))
        elif NOT_THE_GAME.match(t):
            kinds.add(re.sub(r"\d+$", "", t.split()[0].lower()))
    label = it.get("label") or ""
    if it.get("unverified") or "not the No-Intro dump" in label or "not a No-Intro listed dump" in label:
        kinds.add("unlisted")
    if kinds:   # a prototype, demo or unlisted dump: builds differ, so only the very same name stands in for it
        stem = re.sub(r"\.(nkit|standard)$", "", os.path.splitext(it.get("file") or "")[0], flags=re.I)
        kinds.add(re.sub(r"\s*\(\d+\)$", "", stem).lower())
    based = (it.get("basedOn") or {}).get("game") or ""
    return "|".join([(it.get("tid") or "").lower(), based, ",".join(sorted(regions)), langs, ",".join(sorted(kinds))])


def finish(items):
    """Library-wide pass: a dump No-Intro doesn't list joins the official game of the same name (e.g. "Bomber Man 64
    (Japan)" with Bomberman 64), and byte-identical copies are marked as such and grouped with the first (an
    uploaded copy is never the first, so a game that was already there stays what the group is)."""
    official = {}
    for it in items:
        if it.get("official"):
            official.setdefault((it["system"], loose(it["official"])), it["gid"])
    for it in items:
        if it.get("unverified") and not it.get("basedOn"):
            g = official.get((it["system"], loose(it["name"])))
            if g:
                it["gid"] = g
                it["label"] = ", ".join(x for x in (it.get("label"), "not a No-Intro listed dump") if x)
    seen = {}
    for it in sorted(items, key=lambda x: (bool(x.get("uploaded")), len(x["file"]), x["file"])):
        if it.get("crc"):
            first = seen.setdefault((it["system"], it["crc"], it["size"]), it)
            if first is not it:
                it["sameAs"] = first["id"]
                it["gid"] = first["gid"]
    for it in items:
        it["release"] = release(it)
    return items

"""Covers for the redesigned pages: made once from a game's box art into a small and a large WebP, a blurred backdrop and a
colour; one per game (its ROM and everyone's save of it); an uploaded picture locks the game's art until it's removed,
which unlocks it and looks again first. Also the hooks in the dashboard: where a cover comes from, the library and the
saves carrying it, /cover/ links cached for a year, the app's grid getting the small WebP, and who may upload.

    python tests/test_covers.py
"""
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "dashboard"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import covers   # noqa: E402
from PIL import Image   # noqa: E402

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def picture(path=None, size=(600, 900), colour=(200, 40, 60), fmt="PNG", alpha=False):
    img = Image.new("RGBA" if alpha else "RGB", size, colour + ((120,) if alpha else ()))
    for x in range(0, size[0], 7):   # a little detail so it isn't one flat colour
        img.putpixel((x, x % size[1]), (255, 255, 255) + ((255,) if alpha else ()))
    if path:
        img.save(path, fmt)
        return path
    b = io.BytesIO()
    img.save(b, fmt)
    return b.getvalue()


ROOT = tempfile.mkdtemp(prefix="rc-covers-test-")
try:
    print("Making covers")
    src = picture(os.path.join(ROOT, "box.png"))
    found = {}
    cv = covers.Covers(ROOT, find_source=lambda k, online: found.get((k, online)) or found.get(k))
    info = cv.make("gba/Pokemon Emerald", src, "found")
    n = covers.cover_name("gba/Pokemon Emerald")
    for suffix, width in (("-s", 360), ("-l", 600), ("-b", 48)):
        f = os.path.join(cv.dir, n + suffix + ".webp")
        with Image.open(f) as im:
            check(f"{suffix} copy is a WebP {width} px wide", im.format == "WEBP" and im.width == width)
    check("the small copy is small", os.path.getsize(os.path.join(cv.dir, n + "-s.webp")) < 60 * 1024)
    check("the link carries a version", info["s"].startswith(f"/cover/{n}-s.webp?v=") and info["l"].endswith(info["s"].split("?")[1]))
    check("a colour is picked from the cover", info["c"].startswith("#") and len(info["c"]) == 7)
    check("found art isn't locked", info["locked"] is False and info["src"] == "found")
    check("a see-through cover still converts", cv.make("gb/Clear", picture(os.path.join(ROOT, "a.png"), alpha=True), "found")["s"])
    check("the index survives a restart", covers.Covers(ROOT).info("gba/Pokemon Emerald")["s"] == info["s"])

    print("One cover per game: the ROM and everyone's save")
    check("someone else's save of the game has the same cover", cv.info("gba/Pokemon Emerald@u2")["s"] == info["s"])
    check("base key drops the person", covers.base_key("nds/Pokemon Black@abc") == "nds/Pokemon Black")

    print("The worker")
    found["gba/Golden Sun"] = src
    check("a game without a cover is queued", cv.want(["gba/Golden Sun", "gba/Pokemon Emerald"]) == 1)
    check("one already queued isn't queued twice", cv.want(["gba/Golden Sun"]) == 0 and cv.pending() == 1)
    cv.step()
    check("the worker made the queued cover", cv.has("gba/Golden Sun") and cv.pending() == 0)
    cv.want(["gba/Nothing Found"], online=True)
    cv.step()
    check("a game with no art found is left without a cover (it shows its cartridge)", not cv.has("gba/Nothing Found"))
    check("a game with nothing found isn't queued again straight away (the pages ask every 30 s)", cv.want(["gba/Nothing Found"]) == 0)
    check("...but the nightly online pass still looks for it", cv.want(["gba/Nothing Found"], online=True) == 1)
    cv.queue.clear()
    found["gba/Broken"] = os.path.join(ROOT, "not-a-picture.png")
    open(found["gba/Broken"], "wb").write(b"not an image")
    cv.want(["gba/Broken"])
    check("a picture that can't be read doesn't stop the worker", cv.step() is True and not cv.has("gba/Broken"))
    asked = []
    cv2 = covers.Covers(ROOT + "-2", find_source=lambda k, online: asked.append(online))
    cv2.want(["a/b"])
    cv2.want(["a/b"], online=True)
    cv2.step()
    check("queued again for online, it's looked up online", asked == [True])

    print("Uploading locks; removing unlocks and looks again first")
    up = cv.upload("gba/Golden Sun@u2", picture(colour=(20, 120, 220), fmt="JPEG"))
    check("an upload becomes the game's cover, locked", up["locked"] and up["src"] == "upload" and up["s"] != info["s"])
    check("the original is kept", any(f.startswith(covers.cover_name("gba/Golden Sun")) for f in os.listdir(cv.uploads)))
    check("it's the same for the ROM and every save", cv.info("gba/Golden Sun")["locked"])
    check("a locked game is never queued for the lookup", cv.want(["gba/Golden Sun"], online=True) == 0)
    cv.index[covers.base_key("gba/Golden Sun")]["v"] = 0   # as if it had no copies: still locked, still skipped
    check("not even when its copies are missing", cv.want(["gba/Golden Sun"]) == 0)
    cv.upload("gba/Golden Sun", picture(colour=(20, 220, 120)))
    cv.want(["gba/Other"])
    cv.remove("gba/Golden Sun")
    check("removing it unlocks the game and drops the copies", not cv.has("gba/Golden Sun") and not cv.locked("gba/Golden Sun")
          and not os.path.exists(os.path.join(cv.dir, covers.cover_name("gba/Golden Sun") + "-s.webp")))
    check("...and it's first in line for the lookup again", next(iter(cv.queue)) == "gba/Golden Sun" and cv.queue["gba/Golden Sun"] is True)
    cv.step()
    check("the lookup found art for it again", cv.has("gba/Golden Sun") and not cv.locked("gba/Golden Sun"))
    for bad, why in ((b"", "nothing"), (b"hello", "not a picture"), (b"x" * (covers.MAX_UPLOAD + 1), "too big")):
        try:
            cv.upload("gba/X", bad)
            check(f"refuses {why}", False)
        except ValueError:
            check(f"refuses {why}", True)
    kept = {}
    cv3 = covers.Covers(ROOT + "-3", keep_copy=lambda name, data: kept.setdefault(name, data))
    cv3.upload("nes/Zelda", picture())
    check("an upload is copied somewhere safe too (the hub)", list(kept) and list(kept)[0].startswith(covers.cover_name("nes/Zelda")))

    print("An upload that lands while the worker is looking keeps its lock")
    race = covers.Covers(ROOT + "-4")
    def slow_find(k, online):   # the worker's lookup: while it's out looking, the picture is uploaded
        race.upload("gba/Racing", picture(colour=(10, 200, 90)))
        return src
    race.find_source = slow_find
    race.want(["gba/Racing"])
    race.step()
    check("the worker's found art didn't replace the upload", race.locked("gba/Racing") and race.info("gba/Racing")["src"] == "upload")

    print("The worker saves the list in batches")
    batch = covers.Covers(ROOT + "-5", find_source=lambda k, online: src)
    writes = []
    real = batch._save
    batch._save = lambda: writes.append(1) or real()
    batch.want([f"gba/Game {i}" for i in range(5)])
    for _ in range(5):
        batch.step()
    check("five covers made, the list not written five times", batch.has("gba/Game 4") and len(writes) == 0)
    batch.flush(0)
    check("...and saved once when the queue empties", len(writes) == 1 and covers.Covers(ROOT + "-5").has("gba/Game 4"))
    batch.upload("gba/Game 9", picture())
    check("an upload is saved straight away", len(writes) == 2)

    print("Only the cover files are served")
    check("a cover file is found", cv.path(n + "-s.webp"))
    for bad in ("../covers.json", "covers.json", "uploads/x.png", n + "-s.png", ""):
        check(f"refuses {bad or 'nothing'}", cv.path(bad) is None)

    print("The sign-in page's background")
    mo = covers.Covers(ROOT + "-6", find_source=lambda k, online: src)
    mo.want([f"gba/Found {i}" for i in range(30)])
    while mo.step():
        pass
    mo.upload("gba/Mine", picture(colour=(200, 30, 30)))
    tiles = mo.mosaic([f"gba/Found {i}" for i in range(30)] + ["gba/Mine"])
    check("at most 24 tiles, all the tiny blurred copies", len(tiles) == 24 and all(t.endswith("-b.webp") for t in tiles))
    check("never a picture someone uploaded", covers.cover_name("gba/Mine") + "-b.webp" not in [os.path.basename(t) for t in tiles])
    check("nothing to show without covers", covers.Covers(ROOT + "-7").mosaic(["gba/Found 1"]) == [])
    check("only the games asked for (the library's, not ones known only from saves)", mo.mosaic(["gba/Found 3"]) and len(mo.mosaic(["gba/Found 3"])) == 1)

    print("The dashboard's hooks")
    import _sandbox   # noqa: E402
    SROOT = tempfile.mkdtemp(prefix="rc-covers-server-")
    server = _sandbox.load_server(SROOT)
    server.BOXART_DIR = os.path.join(SROOT, "boxart")
    os.makedirs(server.BOXART_DIR, exist_ok=True)
    it = {"id": "i1", "system": "gba", "file": "Pokemon Emerald (USA).gba", "official": "Pokemon - Emerald Version (USA, Europe)", "key": "gba/Pokemon Emerald", "part": "game"}
    import hashlib
    bk = hashlib.md5(f"{it['system']}|{it['official']}".encode()).hexdigest()
    picture(os.path.join(server.BOXART_DIR, bk + ".png"))
    server.LIB["items"] = [it, dict(it, id="i2", part="update", key="gba/Pokemon Emerald")]
    check("cached box art is found without going online", server.boxart_cached(it) and server.cover_source("gba/Pokemon Emerald", False))
    online = []
    server.boxart_for = lambda x: online.append(x["id"]) or None
    check("a game with no cached art isn't looked up unless online is allowed",
          server.cover_source("gba/Other", False) is None and not online)
    server.LIB["items"].append({"id": "i3", "system": "gba", "file": "Other.gba", "key": "gba/Other", "part": "game"})
    server.cover_source("gba/Other", True)
    check("...and is looked up when it is", online == ["i3"])
    check("a known game: one in the library", server.known_game("gba/Pokemon Emerald@u9"))
    check("an unknown game isn't", not server.known_game("gba/Made Up"))
    # an uploaded cover is also kept beside the ROM library (a sandbox folder standing in for the hub's)
    was_cfg = server.CFG.base, server.CFG.local
    lib_root = os.path.join(SROOT, "nas", "Roms")
    server.CFG.base, server.CFG.local = dict(was_cfg[0], library={"root": lib_root + os.sep}), {}
    server.COVERS = covers.Covers(os.path.join(SROOT, "kc"), keep_copy=server.keep_cover_copy)
    up = picture(colour=(10, 120, 30))
    server.game_cover({"key": "gba/Pokemon Emerald", "data": base64.b64encode(up).decode()})
    kept_dir = os.path.join(SROOT, "nas", "Retro Cloud covers")
    kept_files = os.listdir(kept_dir) if os.path.isdir(kept_dir) else []
    check("an uploaded cover is also kept on the hub, in Retro Cloud covers beside the ROM library (it survives the hub being rebuilt)",
          len(kept_files) == 1 and kept_files[0].startswith(covers.cover_name("gba/Pokemon Emerald"))
          and open(os.path.join(kept_dir, kept_files[0]), "rb").read() == up)
    up2 = picture(colour=(10, 30, 120))
    server.game_cover({"key": "gba/Pokemon Emerald", "data": base64.b64encode(up2).decode()})
    check("  a new upload replaces the kept copy whole (no half-written .tmp left beside it)",
          os.listdir(kept_dir) == kept_files and open(os.path.join(kept_dir, kept_files[0]), "rb").read() == up2)
    server.CFG.base = dict(was_cfg[0], library={})
    check("  with no ROM library set up there's nowhere to keep one, and nothing is written",
          server.keep_cover_copy("x.png", b"x") is None and os.listdir(kept_dir) == kept_files and not any("x.png" in fs for _, _, fs in os.walk(SROOT)))
    server.CFG.base, server.CFG.local = was_cfg
    server.COVERS = covers.Covers(SROOT)
    server.REQ.user = {"id": "u9"}
    r = server.game_cover({"key": "gba/Pokemon Emerald", "data": base64.b64encode(picture()).decode()})
    check("uploading through the dashboard locks the cover", r["ok"] and r["cover"]["locked"])
    r = server.game_cover({"key": "gba/Pokemon Emerald", "remove": True})
    check("removing it through the dashboard unlocks it", r["unlocked"] and not server.COVERS.locked("gba/Pokemon Emerald"))
    for body, why in (({"key": "gba/Made Up", "data": "AA=="}, "an unknown game"), ({"key": "gba/Pokemon Emerald", "data": "%%%"}, "a broken upload")):
        try:
            server.game_cover(body)
            check(f"refuses {why}", False)
        except ValueError:
            check(f"refuses {why}", True)
    check("players may only upload for their own game", server.BY_GAME.get("/api/games/cover") == "key")
    check("only the admin uploads for a library game", "/api/library/cover" in server.ADMIN_ONLY)
    for path in ("/api/games/cover", "/api/library/cover"):
        check(f"{path} is a route", path in server.POSTS if hasattr(server, "POSTS") else path in open(os.path.join(REPO, "dashboard", "server.py"), encoding="utf-8").read())
    print("Saves named by a title ID or a game code share their library game's cover")
    lib = [{"system": "3ds", "key": "3ds:mariokart7", "tid": "0004000000030700", "part": "game"},
           {"system": "3ds", "key": "3ds:mariokart7", "tid": "0004000E00030700", "part": "update"},
           {"system": "switch", "key": "switch:smash", "tid": "01006A800016E000", "part": "game"},
           {"system": "x360", "key": "x360:fable", "tid": "4D530A87", "part": "game"},
           {"system": "gc", "key": "gc:melee", "discId": "GALE01", "part": "game"},
           {"system": "wii", "key": "wii:harvestmoon", "discId": "RBIE01", "part": "game"},
           {"system": "gc", "key": "gc:supersmashbrosmeleeacebuild", "discId": "GALE01", "part": "game",
            "basedOn": {"discId": "GALE01", "game": "Super Smash Bros. Melee"}}]
    lib.insert(0, lib.pop())   # the mod listed before the real game: the code's saves still go to the real game
    server.LIB.update(items=lib, aliases=server.cover_aliases(lib))
    want = {"3ds:00030700@u9": "3ds:mariokart7", "switch:01006a800016e000": "switch:smash", "switch-eden:01006a800016e000": "switch:smash",
            "x360:4d530a87": "x360:fable", "gc:GALE": "gc:melee", "wii:00010000/52424945": "wii:harvestmoon", "gba/Other": None}
    for k, v in want.items():
        check(f"{k} -> {v}", server.cover_alias(k) == v)
    server.COVERS.make("3ds:mariokart7", picture(os.path.join(SROOT, "mk7.png")), "found")
    check("the 3DS save shows its ROM's cover", (server.cover_for("3ds:00030700@u9") or {}).get("s") == server.COVERS.info("3ds:mariokart7")["s"])
    server.STATE.snapshot = {"games": [{"key": "3ds:00030700@u9"}]}
    r = server.game_cover({"key": "3ds:00030700@u9", "data": base64.b64encode(picture()).decode()})
    check("a picture uploaded on the save's page goes on the library game", server.COVERS.locked("3ds:mariokart7") and not server.COVERS.has("3ds:00030700"))
    print("A ROM and its save show the same art (the art search on either page sets both)")
    server.fetch_art = lambda gkey, q, sid=None: {"status": "ok", "file": "a.png", "query": q, "kind": "grid"}
    server.STATE.snapshot = {"games": [{"key": "3ds:00030700@u9"}]}
    server.set_art({"key": "3ds:00030700@u9", "query": "Mario Kart 7"})
    check("art set on the save's page is kept on its ROM", server.ART.get("3ds:mariokart7", {}).get("query") == "Mario Kart 7" and "3ds:00030700@u9" not in server.ART)
    check("  a GameCube save by its code shares the real game's art, never a mod's with the same code", server.art_key("gc:GALE") == "gc:melee")

    print("Box art search: SteamGridDB's covers to pick from")
    calls = []
    def fake_sgdb(path):
        calls.append(path)
        if path.startswith("/search/autocomplete/"):
            return [{"id": 7, "name": "Pokemon Scarlet", "release_date": 1668729600}]
        return [{"url": "https://cdn2.steamgriddb.com/grid/a.png", "thumb": "https://cdn2.steamgriddb.com/thumb/a.jpg"},
                {"url": "https://example.com/elsewhere.png", "thumb": "https://example.com/t.png"},
                {"url": "https://cdn2.steamgriddb.com/grid/b.gif", "thumb": "https://cdn2.steamgriddb.com/thumb/b.jpg"}]
    server.sgdb, server.sgdb_key = fake_sgdb, (lambda: "k")
    r = server.cover_search("  pokemon   scarlet ")
    check("it searches by what was typed", calls[0] == "/search/autocomplete/pokemon%20scarlet")
    check("only SteamGridDB's own pictures, and only stills, are offered", [x["url"] for x in r["results"]] == ["https://cdn2.steamgriddb.com/grid/a.png"] and r["results"][0]["year"] == 2022)
    for bad, why in (("", "nothing typed"),):
        try:
            server.cover_search(bad)
            check(f"refuses {why}", False)
        except ValueError:
            check(f"refuses {why}", True)
    for bad in ("https://example.com/a.png", "http://cdn2.steamgriddb.com/a.png", "file:///C:/x.png", "https://cdn2.steamgriddb.com.evil.com/a.png"):
        try:
            server.picked_cover(bad)
            check(f"a picked cover isn't fetched from {bad}", False)
        except ValueError:
            check(f"a picked cover isn't fetched from {bad}", True)
    server.picked_cover = lambda url: picture()
    r = server.game_cover({"key": "x360:fable", "url": "https://cdn2.steamgriddb.com/grid/a.png"})
    check("picking one makes it the game's cover, locked like an upload", r["ok"] and r["cover"]["locked"])
    check("the search is a GET route", 'path == "/api/covers/search"' in open(os.path.join(REPO, "dashboard", "server.py"), encoding="utf-8").read())

    src_text = open(os.path.join(REPO, "dashboard", "server.py"), encoding="utf-8").read()
    check("/cover/ files are cached for a year", 'path.startswith("/cover/")' in src_text and src_text.count('cache="private, max-age=31536000, immutable")') >= 2)
    check("a game with no art is looked up again after 30 days, not 7", "< 30 * 86400" in src_text)
finally:
    for d in (ROOT, ROOT + "-2", ROOT + "-3", ROOT + "-4", ROOT + "-5", ROOT + "-6", ROOT + "-7"):
        shutil.rmtree(d, ignore_errors=True)

print("\n" + ("All passed" if not fails else f"{fails} FAILED"))
print(f"RESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

"""Mods for 3DS games: uploaded as a zip on a game's Mods & updates tab, unpacked beside the others on the hub with their
mod.json; installed on a 3DS (Luma3DS: /luma/titles/<title id>/) or on a PC or phone with Azahar (load/mods/<title id>/);
taken away by the admin or whoever added them, kept a week before they go.

    python tests/test_mods.py
"""
import io
import json
import os
import shutil
import sys
import tempfile
import urllib.parse
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def zipped(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return b.getvalue()


ROOT = tempfile.mkdtemp(prefix="rc-mods-test-")
try:
    server = _sandbox.load_server(ROOT)
    mods = os.path.join(ROOT, "Mods", "3DS")
    os.makedirs(mods)
    st3, stpc = os.path.join(ROOT, "3ds.json"), os.path.join(ROOT, "pc.json")
    json.dump({"device": {"listed": 9e9, "online": True, "seen": 9e9}}, open(st3, "w"))
    json.dump({"device": {"listed": 9e9, "seen": 9e9}}, open(stpc, "w"))
    server.CFG.base = {"library": {
        "root": os.path.join(ROOT, "Roms"), "transfers": os.path.join(ROOT, "transfers"), "mods": mods,
        "systems": [{"id": "3ds", "name": "Nintendo 3DS", "folder": "Nintendo 3DS", "ext": [".3ds", ".cia"], "platform": "3ds"}],
        "devices": {"N3DS": {"name": "New 3DS", "type": "n3ds", "state": st3, "systems": {"3ds": "install"}},
                    "PC": {"name": "Gaming PC", "type": "pc", "via": "ssh", "state": stpc, "systems": {"3ds": "F:/3DS"},
                           "azahar": "C:/Users/me/AppData/Roaming/Azahar/sdmc"},
                    "HANDHELD": {"name": "Knulli handheld", "via": "ssh", "state": stpc, "systems": {"gba": "/roms/gba"}}}}, "platforms": []}
    server.CFG.local = {}
    server.device_owner = lambda did: "admin"
    server.LIB.update(built=1, items=[
        {"id": "3ds/MM.3ds", "system": "3ds", "gid": "3ds:0004000000125600", "tid": "0004000000125600", "part": "game", "file": "MM.3ds", "name": "Majora"},
        {"id": "3ds/MMu.cia", "system": "3ds", "gid": "3ds:0004000000125600", "tid": "0004000E00125600", "part": "update", "file": "MMu.cia", "name": "Majora"},
        {"id": "3ds/Other.gba", "system": "gba", "gid": "gba:other", "part": "game", "file": "Other.gba", "name": "Other"}])
    server.romgroups.group_name = lambda system, gid, members: "The Legend of Zelda: Majora's Mask 3D"
    me = {"id": "u1", "name": "Morgan"}

    print("What a mod zip may hold")
    check("a zip wrapped in a folder, with luma/titles/<id>/ inside, is laid out from the game's own folder",
          server.mod_files(["MyMod/luma/titles/0004000000125600/romfs/a.bin", "MyMod/luma/titles/0004000000125600/code.ips"]) == ["romfs/a.bin", "code.ips"])
    check("  one laid out already is kept as it is", server.mod_files(["romfs/a.bin", "exheader.bin"]) == ["romfs/a.bin", "exheader.bin"])
    for bad, why in ((["readme.txt"], "a zip with no mod in it"), (["../evil/code.ips"], "a file outside the zip's folder")):
        try:
            server.mod_files(bad)
            check(f"  refuses {why}", False)
        except ValueError:
            check(f"  refuses {why}", True)

    print("Uploading one")
    zp = os.path.join(ROOT, "up.zip")
    open(zp, "wb").write(zipped({"Restored/luma/titles/0004000000125600/romfs/a.bin": b"a" * 10, "Restored/luma/titles/0004000000125600/code.ips": b"PATCH"}))
    mid = server.mod_upload("3ds:0004000000125600", "Restored", "1.0", "Better", zp, me)
    cat = {m["id"]: m for m in server.mod_catalog()}
    m = cat.get(mid) or {}
    check("it's on the hub beside the other mods, for the game's title ID, saying who added it",
          mid.startswith("Restored") and m.get("titleIds") == ["0004000000125600"] and m["uploaded"]["by"] == "Morgan" and m["system"] == "3ds")
    check("  its files unpacked under it", open(os.path.join(mods, mid, "standard", "any", "files", "romfs", "a.bin"), "rb").read() == b"a" * 10)
    try:
        server.mod_upload("gba:other", "X", "", "", zp, me)
        check("  a mod for a game that isn't a 3DS game is refused (for now)", False)
    except ValueError:
        check("  a mod for a game that isn't a 3DS game is refused (for now)", True)

    print("Uploading one through the page (POST /api/library/mod-upload, the zip as the body)")

    class Upload:
        """The request as the dashboard's handler reads it: the query, the body, and the answer sent back."""
        close_connection = False

        def __init__(self, query, body):
            self.path = "/api/library/mod-upload?" + urllib.parse.urlencode(query)
            self.rfile, self.sent = io.BytesIO(body), []

        def send_json(self, obj, code=200):
            self.sent.append((code, obj))

    def upload(query, body, n=None):
        h = Upload(query, body)
        server.Handler.mod_upload(h, me, len(body) if n is None else n)
        return h

    def stray():
        return [f for f in os.listdir(mods) if f.startswith(".upload-") or f.endswith(".part")]

    q = {"gid": "3ds:0004000000125600", "name": "Faster Text", "version": "2.1", "about": "Skips the slow text"}
    h = upload(q, zipped({"luma/titles/0004000000125600/romfs/text.bin": b"t" * 20}))
    m2 = {m["id"]: m for m in server.mod_catalog()}.get((h.sent[0][1] if h.sent else {}).get("mod")) or {}
    check("a zip uploaded on the page is unpacked beside the other mods, with what was typed for it, and the answer names it",
          h.sent and h.sent[0][0] == 200 and h.sent[0][1]["ok"] and m2.get("version") == "2.1" and m2.get("about") == "Skips the slow text"
          and m2["uploaded"]["by"] == "Morgan"
          and open(os.path.join(mods, m2["id"], "standard", "any", "files", "romfs", "text.bin"), "rb").read() == b"t" * 20)
    check("  the upload written beside the mods first is gone afterwards", not stray())
    h = upload(q, b"this is not a zip")
    check("something that isn't a zip is refused (the whole body was read, so the connection is fine to use again)",
          h.sent == [(400, {"error": "Upload the mod as a .zip"})] and not h.close_connection and not stray())
    h = upload(q, b"PK\x03\x04 cut", n=1000)
    check("an upload that stops part way is refused and its connection closed (the rest of it never came)",
          h.sent and h.sent[0][0] == 400 and "part way" in h.sent[0][1]["error"] and h.close_connection and not stray())
    h = upload(dict(q, gid="gba:other"), zipped({"luma/titles/0004000000125600/code.ips": b"P"}))
    check("a mod for a game that isn't a 3DS game is refused with the reason, nothing left behind",
          h.sent and h.sent[0][0] == 400 and "3DS games" in h.sent[0][1]["error"] and not stray())
    for n, why in ((0, "no file"), (server.MOD_MAX + 1, "one over 4 GB")):
        h = upload(q, b"", n=n)
        check(f"{why} is refused before any of it is read (so the connection is closed)",
              h.sent and h.sent[0][0] == 400 and "too big" in h.sent[0][1]["error"] and h.close_connection and h.rfile.tell() == 0)
    server.CFG.base["library"].pop("mods")
    h = upload(q, zipped({"luma/titles/0004000000125600/code.ips": b"P"}))
    server.CFG.base["library"]["mods"] = mods
    check("a hub with no Mods folder set up says so", h.sent == [(400, {"error": "The hub has no Mods folder set up"})] and h.close_connection)

    print("Installing it")
    r = server.lib_mod({"device": "N3DS", "mod": mid, "tid": "0004000000125600"})
    j = server.load_json(os.path.join(ROOT, "transfers", r["job"] + ".json"), {})
    check("on the 3DS: into /luma/titles/<title id>/, folders and all",
          sorted(f["dest"] for f in j["files"]) == ["/luma/titles/0004000000125600/code.ips", "/luma/titles/0004000000125600/romfs/a.bin"])
    r = server.lib_mod({"device": "PC", "mod": mid, "tid": "0004000000125600"})
    j = server.load_json(os.path.join(ROOT, "transfers", r["job"] + ".json"), {})
    check("on a PC with Azahar: into its load/mods/<title id>/ beside sdmc",
          j["dest"] == "C:/Users/me/AppData/Roaming/Azahar/load/mods/0004000000125600"
          and "C:/Users/me/AppData/Roaming/Azahar/load/mods/0004000000125600/romfs/a.bin" in [f["dest"] for f in j["files"]])

    class Link:
        def __init__(self):
            self.log = []

        def remove_tree(self, path):
            self.log.append(("rm", path))

        def send(self, src, dest, size, progress=None):
            self.log.append(("send", dest))
    lk = Link()
    server._run_link_job(lk, j, {})
    check("  the PC empties the mod's folder first (no file of an older mod stays), then copies it",
          lk.log[0] == ("rm", j["dest"]) and len([x for x in lk.log if x[0] == "send"]) == 2)
    check("  and the dashboard remembers it's there", server.mods_on("PC")["0004000000125600"]["mod"] == mid
          and server.mods_on("PC")["0004000000125600"]["files"] == ["code.ips", "romfs/"])
    try:
        server.lib_mod({"device": "HANDHELD", "mod": mid, "tid": "0004000000125600"})
        check("  a device with no Azahar can't take it", False)
    except ValueError:
        check("  a device with no Azahar can't take it", True)
    ju = server.lib_unmod({"device": "PC", "tid": "0004000000125600", "name": "Majora"})
    ju = server.load_json(os.path.join(ROOT, "transfers", ju["job"] + ".json"), {})
    server._run_link_job(lk, ju, {})
    check("removing it from the PC empties that folder and forgets it", lk.log[-1] == ("rm", "C:/Users/me/AppData/Roaming/Azahar/load/mods/0004000000125600")
          and not server.mods_on("PC"))
    bad = dict(ju, dest="C:/Users/me/AppData/Roaming/Azahar")
    server._run_link_job(lk, bad, {})
    check("  a job that doesn't point at a mod folder is refused (never empties anything else)", lk.log[-1] != ("rm", "C:/Users/me/AppData/Roaming/Azahar"))

    print("Taking it away")
    server.REQ.user = {"id": "u2", "name": "Riley", "role": "player"}
    try:
        server.lib_mod_delete({"mod": mid})
        check("someone else can't take it away", False)
    except server.Refused:
        check("someone else can't take it away", True)
    server.REQ.user = {"id": "u1", "name": "Morgan", "role": "player"}
    server.lib_mod_delete({"mod": mid})
    check("  whoever added it can: it's off the list, kept aside a week", mid not in {m["id"] for m in server.mod_catalog()}
          and any(x.startswith(mid + "~") for x in os.listdir(os.path.join(mods, "_removed"))))
    server.REQ.user = None
finally:
    shutil.rmtree(ROOT, ignore_errors=True)

print("RESULT:", fails, "failure(s)")
sys.exit(1 if fails else 0)

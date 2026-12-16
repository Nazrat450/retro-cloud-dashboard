r"""3DS game saves <-> the cloud's Azahar folder (CloudSaves\3DS (Citra-Azahar)), for the 3DS bridge.

A 3DS game's save is a small archive of files (e.g. Pokemon X: "main"). Azahar on the PC and phone keeps the same
files under Nintendo 3DS\<zeros>\<zeros>\title\00040000\<title id low>\data\00000001\, plus a 16-byte
00000001.metadata with the save's format. The module in Rosalina reads and writes the 3DS side (like Checkpoint),
and never touches the game that's running.

Same rules as every bridge: the whole save is compared by content (a hash over all its files); one side changed ->
copied; a side that went back to a save we moved past -> rejected; both changed or first meeting -> held for the
dashboard; the user's choice wins. Everything overwritten is zipped into CloudSaves\_backups\3DS first.

Reading every save over Wi-Fi every minute would be slow, so a game is looked at when it was just closed on the 3DS,
when its cloud save changed, right after the 3DS wakes or boots, and otherwise every 30 minutes.
"""
import hashlib
import io
import json
import os
import struct
import time
import zipfile
from datetime import datetime

Z = "0" * 32
NAS_FOLDER = "3DS (Citra-Azahar)"
FOLDER_ID = "3ds-citra"
DEVICE = {"id": "N3DS", "label": "New 3DS"}   # the 3DS being synced (the bridge swaps it per check-in)
SWEEP = 1800


from n3ds import Running, ModuleRefused, link_lost   # noqa: E402  (Running: the game whose save we asked for is being played)

REPLACE_TRIES = 12   # a file another program has open for a moment (antivirus, Syncthing hashing it) can't be replaced
REPLACE_WAIT = 0.25


def replace(tmp, path):
    """os.replace, tried again for a few seconds while Windows refuses it ("Access is denied" while something else has
    the file open for a moment: the hub logged that on its own job files). The last refusal is raised."""
    for n in range(REPLACE_TRIES):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if n == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_WAIT)


def write_durable(path, data, stamp=None):
    """A file written whole before it takes the old one's name: to a temporary name beside it, flushed to the disk
    (a power cut or the hub dropping out can't leave half a file under the real name), then swapped in."""
    tmp = path + ".bridge-tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if stamp is not None:
            os.utime(tmp, (stamp, stamp))
        replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def set_hash(files):
    h = hashlib.md5()
    for rel in sorted(files):
        h.update(rel.encode("utf-8") + b"\0" + hashlib.md5(files[rel]).hexdigest().encode() + b"\n")
    return h.hexdigest().upper()


def title_dir(nas, tid):
    return os.path.join(nas, NAS_FOLDER, "Nintendo 3DS", Z, Z, "title", "00040000", tid[-8:].lower(), "data")


def rel_prefix(tid):
    return f"Nintendo 3DS/{Z}/{Z}/title/00040000/{tid[-8:].lower()}/data/"


class CloudUnreadable(Exception):
    """The cloud save folder couldn't be listed (the hub dropping out): not the same as an empty one."""


def not_save(fn):
    """Syncthing's own files in a save folder: its conflict copies and its part-downloaded temp files."""
    return ".sync-conflict-" in fn or fn.startswith(("~syncthing~", ".syncthing."))


def read_cloud(nas, tid):
    d = os.path.join(title_dir(nas, tid), "00000001")
    if not os.path.isdir(d):
        return None
    out = {}

    def failed(err):
        # os.walk skips folders it can't read without a word; a save that only looks empty must never be overwritten
        raise CloudUnreadable(f"couldn't read the cloud save folder ({err}); trying again next pass")

    for root, _, files in os.walk(d, onerror=failed):
        for fn in files:
            if fn.endswith((".bridge-tmp", ".restore-tmp")) or not_save(fn):
                continue
            full = os.path.join(root, fn)
            with open(full, "rb") as f:
                out[os.path.relpath(full, d).replace("\\", "/")] = f.read()
    return out


def cloud_sig(nas, tid):
    """Cheap: names, sizes and times of the cloud files, to notice a change without reading them."""
    d = title_dir(nas, tid)
    parts = []
    for root, _, files in os.walk(d) if os.path.isdir(d) else []:
        for fn in sorted(files):
            st = os.stat(os.path.join(root, fn))
            parts.append(f"{fn}:{st.st_size}:{int(st.st_mtime)}")
    return "|".join(parts)


def read_3ds(dev, tid, media):
    lst = dev.slist(tid, media)
    if lst is None:
        return None
    return {p.lstrip("/"): dev.sget(tid, media, p) for p, size in lst.items()}


def zip_set(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in sorted(files):
            z.writestr(rel, files[rel])
    return buf.getvalue()


def unzip_set(b):
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def write_cloud(nas, tid, files, fmt=None):
    """The 3DS's save into the cloud folder: every new file is written in full first and only then are files the save
    no longer has removed, so the folder is never left with the old save partly gone (Syncthing could send that on)."""
    data = title_dir(nas, tid)
    d = os.path.join(data, "00000001")
    os.makedirs(d, exist_ok=True)
    for rel, b in files.items():
        full = os.path.join(d, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        write_durable(full, b)
    for root, _, names in os.walk(d):
        for fn in names:
            full = os.path.join(root, fn)
            if not_save(fn) or fn.endswith(".bridge-tmp"):
                continue   # Syncthing's conflict copies and part downloads stay: they aren't part of the save
            if os.path.relpath(full, d).replace("\\", "/") not in files:
                os.remove(full)
    meta = os.path.join(data, "00000001.metadata")
    if fmt and not os.path.exists(meta):   # Azahar treats a save without this as unformatted
        write_durable(meta, struct.pack("<IIIB3x", *fmt))


def write_3ds(dev, tid, media, files, old):
    """The cloud's save onto the 3DS: changed files first, files it no longer has last (a check-in cut short leaves
    every file either the old one or the new one, which the next pass recognises and finishes: see cut_short)."""
    for rel, b in files.items():
        if (old or {}).get(rel) != b:
            dev.sput(tid, media, "/" + rel, b)
    for rel in sorted(set(old or {}) - set(files)):
        dev.sdel(tid, media, "/" + rel)


def file_hashes(files):
    return {rel: hashlib.md5(b).hexdigest() for rel, b in (files or {}).items()}


def cut_short(now, w, new):
    """Whether the 3DS's save is what a write to it that was cut short leaves (and nothing the game wrote since): each
    file is the one it had before (w["was"]), the one being written (w["files"]), missing, or the one being written
    only partly there (the module makes the file at full size, zero-filled, then fills it in as the bytes arrive)."""
    was, to = w.get("was") or {}, w.get("files") or {}
    for rel in set(now) | set(was) | set(to):
        cur = now.get(rel)
        if cur is None:
            continue
        h = hashlib.md5(cur).hexdigest()
        if h in (was.get(rel), to.get(rel)):
            continue
        want = new.get(rel)
        if want is None or len(cur) != len(want) or not want.startswith(cur.rstrip(b"\0")):
            return False
    return True


FRESH_RUNS = 5   # check-ins (about a minute each) a just-installed game can have been open and still count as "first start"
FRESH_DAYS = 14
MISSING_WAIT = 5      # seconds a cloud save that had been there must look missing before the 3DS's is taken as new
MISSING_STALE = 600   # a "looked missing" mark older than this is from an earlier blip: it starts again
WRITE_TRIES = 3       # a write to the 3DS cut short is finished on the next passes this many times, then held


def missing_long_enough(e):
    """A cloud save that isn't there: True once it has looked missing for MISSING_WAIT seconds (on two looks), so a
    moment when the hub hides a file isn't taken for the save being gone. The first look (or one after a mark left by
    a blip long ago, or the old True mark) starts the clock and says False."""
    first = e.get("missing")
    now = time.time()
    if not isinstance(first, (int, float)) or isinstance(first, bool) or now - first > MISSING_STALE:
        e["missing"] = now
        return False
    return now - first >= MISSING_WAIT


class SaveSync:
    """One check-in's pass over the 3DS games' saves. Uses the bridge's helpers passed in `h`."""

    def __init__(self, dev, st, titles, h, running_before, running_now, woke):
        self.dev, self.st, self.titles, self.h = dev, st, titles, h
        self.running_before, self.running_now, self.woke = running_before, running_now, woke
        self.status, self.events, self.wrote, self.uploaded = {}, [], False, {}
        self.media = {}   # the saves of a game on a game card, for the dashboard: "card", or "installed" when it's installed too
        installed = {t["tid"] for t in titles if t["media"] == "sd"}
        self.where = {t["tid"]: "installed" if t["tid"] in installed else "card" for t in titles if t["media"] == "card"}

    def run(self):
        if not os.path.isdir(self.h["nas"]):
            # the hub itself isn't there (just after the hub starts, or it dropped out): every cloud save would look
            # missing, and the 3DS's would be taken for new ones. Nothing is compared until it's back.
            self.h["log"]("3ds saves: the cloud folder isn't reachable: skipped this check-in")
            return self.status
        refused = self.st.setdefault("refused", {})
        for t in self.titles:
            if not t["tid"].startswith("00040000") or t["media"] not in ("sd", "card"):
                continue
            try:
                self.title(t)
                refused.pop(t["tid"], None)
            except Running:
                self.mark(t["tid"], "current")   # it's being played: looked at again once it's closed
            except Exception as ex:
                if link_lost(self.dev, ex):
                    raise   # the connection to the 3DS is gone: end the check-in, carry on in the next
                # one game the 3DS won't read or write (a damaged save, a full save archive): logged once, and the
                # other games are still synced (it used to end the check-in at the same game every time)
                why = f"{type(ex).__name__}: {ex}" if not isinstance(ex, ModuleRefused) else str(ex)
                if refused.get(t["tid"]) != why:
                    refused[t["tid"]] = why
                    self.h["log"](f"3ds save {t.get('name') or t['tid']}: error {why}")
        return self.status

    def mark(self, tid, state):
        d = title_dir(self.h["nas"], tid)
        pre = rel_prefix(tid)
        for root, _, files in os.walk(d) if os.path.isdir(d) else []:
            for fn in files:
                rel = os.path.relpath(os.path.join(root, fn), d).replace("\\", "/")
                self.status[f"{FOLDER_ID}|{pre}{rel}"] = state
                if tid in self.where:
                    self.media[f"{FOLDER_ID}|{pre}{rel}"] = self.where[tid]

    def title(self, t):
        tid, media, name = t["tid"], t["media"], t.get("name") or t["tid"]
        # a game card keeps its own pair: the same game installed (or another card of it) is a different save, so
        # their first meeting is held instead of one being taken for the other's newer progress
        key = f"3ds|{tid}" + ("|card" if media == "card" else "")
        e = self.st["pairs"].setdefault(key, {})
        nas = self.h["nas"]
        csig = cloud_sig(nas, tid)
        due = (self.woke or tid == self.running_before and tid != self.running_now or csig != e.get("cloudsig")
               or time.time() - e.get("checked", 0) > SWEEP or os.path.exists(self.h["held_file"](key)) and not e.get("held"))
        if tid == self.running_now:
            raise Running()
        if not due:
            if e.get("base") or e.get("held"):
                self.mark(tid, "held" if e.get("held") else "current")
            return
        d3 = read_3ds(self.dev, tid, media)
        e["checked"] = time.time()
        if d3 is None:
            return   # the game has no save on the 3DS yet (it makes one the first time it's played)
        dn = read_cloud(nas, tid) or None   # an empty folder (Azahar makes one when a game starts, before it saves) is no save
        if not d3 and dn is None:
            return
        h3 = set_hash(d3)
        hn = set_hash(dn) if dn is not None else None
        cdir = os.path.join(title_dir(nas, tid), "00000001")
        backup = self.h["backup_zip"]

        fresh = self.st.get("fresh", {}).get(tid)
        brief = fresh is not None and fresh.get("runs", 0) <= FRESH_RUNS

        def done(hh):
            self.st.get("fresh", {}).pop(tid, None)   # in step once: from now on it's ordinary syncing
            self.h["set_base"](e, hh)
            e["insync"], e["cloudsig"] = True, cloud_sig(nas, tid)
            e.pop("missing", None)
            e.pop("writing", None)
            self.h["clear_chosen"](cdir)
            hf = self.h["held_file"](key)
            if e.get("held") or os.path.exists(hf):
                # only this 3DS's own held conflict: another 3DS of the same person may be holding one for this game
                try:
                    with open(hf, encoding="utf-8-sig") as f:
                        theirs = {v.get("device") for v in json.load(f).get("versions", [])} - {None}
                except (OSError, ValueError):
                    theirs = set()
                if not theirs or DEVICE["id"] in theirs:
                    self.h["clear_held"](key, e)
                else:
                    e["held"] = False
            self.mark(tid, "current")

        def to_3ds(why):
            backup(name, tid, d3, "from-3ds-" + why)
            # What's being written is noted (and the state saved) first: a write cut short leaves a mix of old and new
            # files, which the next pass then finishes instead of holding it as two different saves
            tries = (e.get("writing") or {}).get("tries", 0) if (e.get("writing") or {}).get("to") == hn else 0
            e["writing"] = {"to": hn, "from": h3, "files": file_hashes(dn), "was": file_hashes(d3), "tries": tries}
            if self.h.get("keep"):
                self.h["keep"]()
            write_3ds(self.dev, tid, media, dn, d3)
            self.h["log"](f"3ds save {name}: cloud -> 3DS ({why})")
            if self.h.get("event"):
                self.h["event"]({"folder": FOLDER_ID, "match": f"/{tid[:8].lower()}/{tid[8:].lower()}/", "text": "Sent to the 3DS"})
            self.events.append(("down", name))
            done(hn)

        def to_cloud(why):
            if dn is not None:
                backup(name, tid, dn, why)
            fmt = self.dev.sinfo(tid, media) if hasattr(self.dev, "sinfo") else None
            write_cloud(nas, tid, d3, fmt)
            self.wrote = True
            self.uploaded[tid] = d3
            self.h["log"](f"3ds save {name}: 3DS -> cloud ({why})")
            if self.h.get("event"):
                self.h["event"]({"folder": FOLDER_ID, "match": f"/{tid[:8].lower()}/{tid[8:].lower()}/", "text": "Copied from the 3DS to the cloud"})
            self.events.append(("up", name))
            done(h3)

        def hold(why):
            hf = self.h["held_file"](key)
            hsig = f"{hn}|{h3}"
            if e.get("heldsig") != hsig or not os.path.exists(hf):
                os.makedirs(os.path.dirname(hf), exist_ok=True)
                rid = os.path.splitext(os.path.basename(hf))[0]
                old = {}
                try:
                    with open(hf, encoding="utf-8-sig") as f:
                        old = json.load(f)
                except (OSError, ValueError):
                    pass
                for vid, files in (("cloud", dn), ("3ds", d3)):
                    with open(os.path.join(os.path.dirname(hf), f"{rid}.{vid}.zip"), "wb") as f:
                        f.write(zip_set(files))
                newest = max((os.path.getmtime(os.path.join(r, x)) for r, _, fs in os.walk(cdir) for x in fs), default=None)
                now = datetime.now().astimezone().isoformat()
                rec = {"id": rid, "bridge": "3ds", "folder": FOLDER_ID, "key": key, "created": old.get("created", now), "updated": now,
                       "versions": [
                           {"vid": "cloud", "label": "Cloud save" + (" (recommended: the game was just installed on the 3DS)" if fresh else ""),
                            "path": cdir, "dir": True, "copy": f"{rid}.cloud.zip", "hash": hn,
                            "size": sum(len(b) for b in dn.values()),
                            "modified": datetime.fromtimestamp(newest).astimezone().isoformat() if newest else None},
                           {"vid": "3ds", "label": DEVICE["label"] + (" (played since it was installed)" if fresh else ""), "device": DEVICE["id"],
                            "path": cdir, "dir": True, "copy": f"{rid}.3ds.zip",
                            "hash": h3, "size": sum(len(b) for b in d3.values()), "modified": now}]}
                with open(hf + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(rec, f, indent=1)
                replace(hf + ".tmp", hf)
                e["heldsig"] = hsig
            e["held"], e["insync"], e["cloudsig"] = True, False, csig
            if not e.get("heldlogged"):
                self.h["log"](f"3ds save {name}: {why} - held, nothing overwritten; choose on the dashboard")
                e["heldlogged"] = True
                self.events.append(("held", name))
            self.mark(tid, "held")

        if hn is not None and h3 == hn:
            return done(h3)
        if dn is None:
            # It had a cloud save: it must look missing on two passes in a row before the 3DS's is taken as new (the
            # NAS can briefly hide a folder). A mark left from a blip long ago doesn't count: the clock starts again.
            if e.get("base") and not missing_long_enough(e):
                return
            return to_cloud("new")
        e.pop("missing", None)   # seen again: a later blip starts from nothing
        w = e.get("writing")
        if w:
            if (hn == w.get("to") and w.get("tries", 0) < WRITE_TRIES and cut_short(d3, w, dn)):
                # a write to the 3DS was cut short (Wi-Fi gone, the 3DS asleep): its save is part old, part new. Finished
                # now, rather than held as two different saves (the part-written one isn't a save anyone made)
                w["tries"] = w.get("tries", 0) + 1
                self.h["log"](f"3ds save {name}: the last write to the 3DS was cut short: written again")
                return to_3ds("retry")
            e.pop("writing", None)
        if not d3:   # the 3DS has an empty save (the game started but never saved): the cloud's save goes over
            return to_3ds("new")
        if self.h["is_chosen"](cdir, hn):
            # the user's choice on the dashboard, unless the 3DS has saved since it was made (new progress)
            seen3 = {e.get("base"), (e.get("heldsig") or "|").split("|")[1] or None} - {None}
            if seen3 and h3 not in seen3:
                self.h["clear_chosen"](cdir)
                self.h["log"](f"3ds save {name}: the 3DS saved after your choice on the dashboard: that's new progress, the choice is done")
            else:
                return to_3ds("chosen")
        if brief and not e.get("base") and not os.path.exists(self.h["held_file"](key)):
            # Just installed, then opened briefly (to the title screen): its save is the one the game made on first start.
            # The cloud's save goes over it, the starting save backed up first (to_3ds).
            return to_3ds("just installed")
        if os.path.exists(self.h["held_file"](key)):
            return hold("still two different saves")
        base, hist = e.get("base"), e.get("hist", [])
        new3, newn = h3 != base, hn != base
        if new3 and not newn:
            return to_3ds("stale") if h3 in hist else to_cloud("replaced")
        if newn and not new3:
            return to_cloud("stale") if hn in hist else to_3ds("replaced")
        if new3 and h3 in hist and hn not in hist:
            return to_3ds("stale")
        if newn and hn in hist and h3 not in hist:
            return to_cloud("stale")
        return hold("two different saves met for the first time" if not base else "both sides changed since they last agreed")

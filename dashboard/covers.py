"""Covers: each game's box art made once, in the background, into the copies the pages show.

    small  360 px wide WebP (about 25 KB): grids, lists, the phone app
    large  720 px wide WebP: the game's window and the ROMs banner
    blur    48 px wide WebP, already blurred (about 1 KB): the soft backdrop behind a game
    colour  one colour picked from the cover: the glow behind its tile

They're served with a version in the link (/cover/<name>-s.webp?v=<version>), cached by every browser and phone for
a year, so each device downloads a cover once until it changes. Nothing is made while a page loads: the worker takes
one game at a time, with a pause between, and only looks a game up on the internet when it's new or in the nightly
pass (the cached box art is converted without going online).

A picture uploaded by hand is that game's cover from then on: it's locked, so the lookup never replaces it, until it's
removed (which unlocks the game and puts it back in the lookup queue straight away). One cover per game, shared by its
ROM and everyone's save of it (a picture, never save data): covers are keyed by the game's key without its "@person".
"""
import collections
import hashlib
import io
import json
import os
import threading
import time

SMALL_W, LARGE_W, BLUR_W = 360, 720, 48
MAX_UPLOAD = 15 * 1048576     # a picture, not a disc image
MAX_SIDE = 8000               # refuse absurd images before decoding them whole
BG = (28, 25, 38)             # see-through covers sit on the page's own panel colour
PAUSE = 0.4                   # between two covers in the worker: the hub stays free for everything else
RETRY = 6 * 3600              # a game with nothing to make a cover from isn't looked at again for this long (online: always)


def base_key(key):
    """A game's key without the person it belongs to: every person's save and the ROM share one cover."""
    return str(key or "").split("@", 1)[0]


def cover_name(key):
    return hashlib.sha1(base_key(key).encode("utf-8")).hexdigest()[:20]


def _open(src):
    from PIL import Image
    img = Image.open(src)
    if max(img.size) > MAX_SIDE:
        raise ValueError("That picture is too big (over 8000 pixels on a side)")
    img.load()
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, BG + (255,))
        img = Image.alpha_composite(bg, img)
    return img.convert("RGB")


def _colour(img):
    """The cover's most telling colour: of its main colours, the most vivid one that isn't nearly black or white."""
    import colorsys
    small = img.resize((32, 32))
    q = small.quantize(colors=6)
    pal = q.getpalette()[: 6 * 3]
    counts = sorted(q.getcolors() or [], reverse=True)
    best, score = (90, 70, 150), -1.0
    for n, i in counts:
        r, g, b = pal[i * 3: i * 3 + 3]
        h, light, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        if light < 0.12 or light > 0.8 or sat < 0.2:   # near black, near white or grey: no glow from those
            continue
        s = sat * 1.6 + n / 1024
        if s > score:
            best, score = (r, g, b), s
    return "#%02x%02x%02x" % best


def _write(img, path, width, blur=False):
    from PIL import Image, ImageFilter
    if img.width > width:
        img = img.resize((width, max(1, round(img.height * width / img.width))), Image.LANCZOS)
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(2.5))
    tmp = path + ".tmp"
    img.save(tmp, "WEBP", quality=60 if blur else 80, method=4)
    os.replace(tmp, path)


class Covers:
    def __init__(self, data_dir, find_source=None, log=None, keep_copy=None):
        """find_source(base_key, online) -> path of a picture for the game, or None. keep_copy(name, bytes): keeps an
        uploaded picture somewhere safe too (the hub), so rebuilding the hub doesn't lose it."""
        self.dir = os.path.join(data_dir, "covers")
        self.uploads = os.path.join(self.dir, "uploads")
        self.index_file = os.path.join(self.dir, "covers.json")
        self.find_source = find_source
        self.keep_copy = keep_copy
        self.log = log
        self.lock = threading.RLock()
        self.making = threading.Lock()   # one cover made at a time: an upload and the worker never write the same game at once
        self.dirty = 0.0   # when the worker last changed the index without saving it (0: saved)
        self.wake = threading.Event()
        self.queue = collections.OrderedDict()   # base key -> online lookup allowed
        self.missed = {}   # base key -> when it was last looked at and had no picture
        self.index = self._load()
        self.thread = None
        self.stopped = False

    # ------------------------------------------------------------------ the index
    def _load(self):
        try:
            with open(self.index_file, encoding="utf-8") as f:
                j = json.load(f)
            return j if isinstance(j, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.index_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.index, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.index_file)

    def info(self, key):
        """What a page needs to show a game's cover: {s, l, b, c, locked} or None (it then shows the cartridge)."""
        rec = self.index.get(base_key(key))
        if not rec or not rec.get("v"):
            return None
        n, v = cover_name(key), rec["v"]
        return {"s": f"/cover/{n}-s.webp?v={v}", "l": f"/cover/{n}-l.webp?v={v}", "b": f"/cover/{n}-b.webp?v={v}",
                "c": rec.get("color"), "locked": bool(rec.get("locked")), "src": rec.get("src")}

    def locked(self, key):
        return bool((self.index.get(base_key(key)) or {}).get("locked"))

    def has(self, key):
        return bool((self.index.get(base_key(key)) or {}).get("v"))

    def path(self, name):
        """The file behind a /cover/ link, or None (only the files this makes, never anything else in the folder)."""
        if not name or "/" in name or "\\" in name or not name.endswith(".webp"):
            return None
        p = os.path.join(self.dir, name)
        return p if os.path.isfile(p) else None

    def mosaic(self, keys, n=24):
        """The sign-in page's soft background: up to n of the 48 px blurred copies of found box art (never a picture
        someone uploaded), from the given games (the shared library's, never a game known only from someone's saves).
        Shown before anyone signs in, so only these tiny blurred copies."""
        want = {base_key(k) for k in keys}
        with self.lock:
            names = sorted(cover_name(k) for k, r in self.index.items() if k in want and r.get("v") and r.get("src") != "upload")
        step = max(1, len(names) // n) if names else 1
        out = []
        for name in names[::step][:n]:
            f = os.path.join(self.dir, name + "-b.webp")
            if os.path.isfile(f):
                out.append(f)
        return out

    # ------------------------------------------------------------------ making covers
    def make(self, key, src, origin, locked=False, save=True):
        """Turn a picture into the cover's copies and record it. Returns info(key). Found art never replaces a picture
        uploaded by hand: that's checked again here, under the lock an upload takes too, so one that lands while the
        worker was looking (up to a minute online) is never written over. save=False: the worker saves in batches."""
        with self.making:
            if origin != "upload" and self.locked(key):
                return self.info(key)
            img = _open(src)
            os.makedirs(self.dir, exist_ok=True)
            n = cover_name(key)
            with img:
                _write(img, os.path.join(self.dir, n + "-l.webp"), LARGE_W)
                _write(img, os.path.join(self.dir, n + "-s.webp"), SMALL_W)
                _write(img, os.path.join(self.dir, n + "-b.webp"), BLUR_W, blur=True)
                colour = _colour(img)
            with self.lock:
                prev = self.index.get(base_key(key)) or {}
                self.index[base_key(key)] = {"v": max(int(time.time()), prev.get("v", 0) + 1), "color": colour, "src": origin,
                                             "locked": bool(locked), "made": int(time.time())}
                if save:
                    self._save()
                    self.dirty = 0.0
                elif not self.dirty:
                    self.dirty = time.time()
        return self.info(key)

    def flush(self, every=30):
        """Save the index if the worker changed it more than `every` seconds ago (or now, with every=0)."""
        with self.lock:
            if self.dirty and time.time() - self.dirty >= every:
                self._save()
                self.dirty = 0.0

    def upload(self, key, data):
        """A picture uploaded by hand: it becomes the game's cover and locks it."""
        if not data:
            raise ValueError("Pick a picture first")
        if len(data) > MAX_UPLOAD:
            raise ValueError("That picture is too big (15 MB at most)")
        try:
            from PIL import Image, UnidentifiedImageError
            with Image.open(io.BytesIO(data)) as probe:
                fmt = (probe.format or "").upper()
        except (UnidentifiedImageError, OSError, ValueError):
            raise ValueError("That isn't a picture this can read (use PNG, JPG or WebP)")
        if fmt not in ("PNG", "JPEG", "WEBP", "GIF", "BMP"):
            raise ValueError("Use a PNG, JPG or WebP picture")
        os.makedirs(self.uploads, exist_ok=True)
        orig = os.path.join(self.uploads, cover_name(key) + "." + ("jpg" if fmt == "JPEG" else fmt.lower()))
        for old in os.listdir(self.uploads):
            if old.startswith(cover_name(key) + "."):
                try:
                    os.remove(os.path.join(self.uploads, old))
                except OSError:
                    pass
        with open(orig + ".tmp", "wb") as f:
            f.write(data)
        os.replace(orig + ".tmp", orig)
        info = self.make(key, orig, "upload", locked=True)
        with self.lock:
            self.queue.pop(base_key(key), None)
        if self.keep_copy:
            try:
                self.keep_copy(os.path.basename(orig), data)
            except OSError as e:
                if self.log:
                    self.log.warning("couldn't copy the uploaded cover to the hub: %s", e)
        return info

    def remove(self, key):
        """Take the uploaded picture off: the game is unlocked and goes back in the lookup queue straight away."""
        n, b = cover_name(key), base_key(key)
        for f in [n + "-s.webp", n + "-l.webp", n + "-b.webp"] + [x for x in (os.listdir(self.uploads) if os.path.isdir(self.uploads) else []) if x.startswith(n + ".")]:
            for d in (self.dir, self.uploads):
                try:
                    os.remove(os.path.join(d, f))
                except OSError:
                    pass
        with self.making, self.lock:
            self.index.pop(b, None)
            self._save()
            self.dirty = 0.0
            self.missed.pop(b, None)
            self.queue.pop(b, None)
            self.queue[b] = True
            self.queue.move_to_end(b, last=False)   # first in line
        self.wake.set()

    # ------------------------------------------------------------------ the background worker
    def want(self, keys, online=False):
        """Queue games that have no cover yet (and aren't locked). Already-queued games keep their place."""
        added = 0
        with self.lock:
            for k in keys:
                b = base_key(k)
                if not b or self.has(b) or self.locked(b):
                    continue
                if not online and time.time() - self.missed.get(b, 0) < RETRY:
                    continue   # looked at lately and nothing found: the pages ask every 30 s, the worker doesn't redo it
                if b in self.queue:
                    self.queue[b] = self.queue[b] or online
                    continue
                self.queue[b] = online
                added += 1
        if added:
            self.wake.set()
        return added

    def pending(self):
        with self.lock:
            return len(self.queue)

    def step(self):
        """Make one queued cover. Returns True if there was one to do."""
        with self.lock:
            if not self.queue:
                return False
            b, online = self.queue.popitem(last=False)
            if self.has(b) or self.locked(b):
                return True
        try:
            src = self.find_source(b, online) if self.find_source else None
            if src:
                self.make(b, src, "found", save=False)
            else:
                self.missed[b] = time.time()
        except Exception as e:   # one bad picture never stops the rest
            if self.log:
                self.log.info("cover for %s couldn't be made: %s", b, e)
        return True

    def start(self):
        if self.thread:
            return
        def run():
            while not self.stopped:
                if not self.step():
                    self.flush(0)   # the queue is empty: save what's waiting
                    self.wake.wait(600)
                    self.wake.clear()
                    continue
                self.flush()
                time.sleep(PAUSE)
        self.thread = threading.Thread(target=run, name="covers", daemon=True)
        self.thread.start()

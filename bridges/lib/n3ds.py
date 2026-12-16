"""Talking to the New 3DS over ftpd (port 5000, anonymous).

ftpd supports MLSD (sizes and modify times), SIZE, RETR, STOR, MKD, DELE, RNFR/RNTO. It does not support MDTM or
MFMT, so file times on the 3DS can be read but not set. Everything here is plain ftplib so the dashboard and the
3DS bridge share it.
"""
import ftplib
import functools
import io
import posixpath
import socket
import threading
import time
from datetime import datetime, timezone

DEFAULT_HOST = ""   # the 3DS's address comes from the hub's settings (the bridge passes it in)
DEFAULT_PORT = 5000
ON_COMMAND = None   # called with each command sent to the 3DS module (the bridge sends its heartbeat from it)


def reachable(host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=2.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def cia_title_id(head):
    """The title ID inside a CIA (from its TMD), given its first few KB; None if it can't be read."""
    if len(head) < 0x20:
        return None
    al = lambda x: (x + 63) & ~63
    hdr, cert, tik = (int.from_bytes(head[o:o + 4], "little") for o in (0, 8, 0x0C))
    tmd = al(hdr) + al(cert) + al(tik)
    if len(head) < tmd + 0x194 or int.from_bytes(head[tmd:tmd + 4], "big") != 0x10004:
        return None
    return head[tmd + 0x18C:tmd + 0x194].hex()


def cia_media(head):
    """'nand' for DS-mode (TWL) titles, which the 3DS keeps in system memory; 'sd' for everything else."""
    tid = cia_title_id(head)
    return "nand" if tid and (int(tid[:8], 16) & 0x8000) else "sd"


class ModuleRefused(Exception):
    """The 3DS answered, but wouldn't do it (an "ERR ..." reply: a damaged save, a full save archive, a game card
    pulled out). The connection is fine, so the check-in goes on with the next game. Deliberately not an IOError: the
    sync treats IOError and EOFError as the connection being gone, which ends the whole check-in."""


class VcError(ModuleRefused):
    """The 3DS answered, but couldn't open a GBA Virtual Console save (say, the game hasn't made one yet)."""


class Running(Exception):
    """The 3DS refused to touch a save because that game is being played right now."""


SEND_PIECE = 64 * 1024   # uploads go out in pieces this big, so the socket's timeout is per piece, not for a whole save


def link_lost(dev, ex):
    """Whether an error during a sync means the connection to the 3DS is gone (end the check-in) rather than trouble
    with one game (log it, carry on with the next): the module session knows when its own socket failed."""
    if isinstance(ex, (ModuleRefused, Running)):
        return False
    return bool(getattr(dev, "broken", False)) or isinstance(ex, (EOFError, ConnectionError, TimeoutError, socket.timeout))


class N3DS:
    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=20):
        self.host, self.port, self.timeout = host, port, timeout
        self.ftp = None

    def __enter__(self):
        self.ftp = ftplib.FTP()
        self.ftp.connect(self.host, self.port, timeout=self.timeout)
        self.ftp.login()
        self.ftp.voidcmd("TYPE I")
        return self

    def __exit__(self, *exc):
        try:
            self.ftp.quit()
        except Exception:
            try:
                self.ftp.close()
            except Exception:
                pass

    def list(self, path):
        """{name: {"type": "file"|"dir", "size": int, "mtime": float utc seconds}} for one folder; {} if missing."""
        out = {}
        try:
            entries = list(self.ftp.mlsd(path))
        except ftplib.error_perm:
            return out
        for name, facts in entries:
            name = posixpath.basename(name.rstrip("/"))
            t = facts.get("type", "")
            if t in ("cdir", "pdir") or name in (".", ".."):
                continue
            m = facts.get("modify", "")
            try:
                mtime = datetime.strptime(m[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                mtime = 0.0
            out[name] = {"type": "dir" if t == "dir" else "file", "size": int(facts.get("size", 0) or 0), "mtime": mtime}
        return out

    def get(self, path):
        buf = io.BytesIO()
        self.ftp.retrbinary(f"RETR {path}", buf.write)
        return buf.getvalue()

    def makedirs(self, path):
        cur = ""
        for part in [p for p in path.split("/") if p]:
            cur += "/" + part
            try:
                self.ftp.mkd(cur)
            except ftplib.error_perm:
                pass   # already there

    def put(self, path, data):
        """Upload via a temporary name, then rename over the target, so a dropped connection never leaves half a save."""
        self.makedirs(posixpath.dirname(path))
        tmp = path + ".rctmp"
        self.ftp.storbinary(f"STOR {tmp}", io.BytesIO(data))
        if self.ftp.size(tmp) != len(data):
            self.delete(tmp)
            raise IOError(f"upload of {path} came out the wrong size")
        self._swap(tmp, path)

    def _swap(self, tmp, path):
        """The uploaded file takes the old one's place with no moment where neither is on the SD card: the old one is
        moved aside first, and only removed once the new one is in (put back if the new one won't go in)."""
        old = path + ".rcold"
        self.delete(old)
        try:
            self.ftp.rename(path, old)
            moved = True
        except ftplib.error_perm:
            moved = False   # nothing there yet
        try:
            self.ftp.rename(tmp, path)
        except ftplib.all_errors:
            if moved:
                try:
                    self.ftp.rename(old, path)
                except ftplib.all_errors:
                    pass
            raise
        if moved:
            self.delete(old)

    def put_stream(self, path, fileobj, size, progress=None, mkdir=True):
        """Large uploads (ROMs) streamed from disk, with a progress callback(bytes_sent). mkdir=False: the caller has
        made the folder already."""
        if mkdir:
            self.makedirs(posixpath.dirname(path))
        tmp = path + ".rctmp"
        sent = [0]

        def cb(chunk):
            sent[0] += len(chunk)
            if progress:
                progress(sent[0])
        try:
            self.ftp.storbinary(f"STOR {tmp}", fileobj, blocksize=64 * 1024, callback=cb)
        except Exception:
            self.delete(tmp)
            raise
        if self.ftp.size(tmp) != size:
            self.delete(tmp)
            raise IOError(f"upload of {path} came out the wrong size (SD card full?)")
        self._swap(tmp, path)

    def get_stream(self, path, fileobj, progress=None):
        """Large downloads (cartridge dumps) straight into a file."""
        got = [0]

        def cb(chunk):
            fileobj.write(chunk)
            got[0] += len(chunk)
            if progress:
                progress(got[0])
        self.ftp.retrbinary(f"RETR {path}", cb, blocksize=64 * 1024)
        return got[0]

    can_read = True

    def read(self, path, offset, length):
        """Part of a file, using the FTP restart offset."""
        buf = io.BytesIO()
        try:
            conn = self.ftp.transfercmd(f"RETR {path}", rest=offset)
        except ftplib.error_perm:
            return None
        with conn:
            while buf.tell() < length:
                chunk = conn.recv(min(65536, length - buf.tell()))
                if not chunk:
                    break
                buf.write(chunk)
        try:
            self.ftp.voidresp()
        except ftplib.all_errors:
            pass
        return buf.getvalue()[:length]

    def free(self):
        return None   # ftpd can't tell

    def delete(self, path):
        try:
            self.ftp.delete(path)
            return True
        except ftplib.error_perm:
            return False

    def stat(self, path):
        return self.list(posixpath.dirname(path) or "/").get(posixpath.basename(path))


class ModuleSession:
    """The Retro Cloud module in Rosalina on the 3DS, which connects to the hub by itself (no ftpd needed).

    Same methods as N3DS, so a sync pass doesn't care which way the 3DS is reached. One instance is one check-in:
    the 3DS sent HELLO, we send commands, and bye() ends it.
    """

    # The module drops a check-in when nothing comes from the hub for 15 seconds (RC_IO_TIMEOUT in retrocloud.c) and
    # shows "Hub not reachable". A sync does slow work of its own between commands (reading the hub, comparing,
    # copying a backup), so while it does, a STATUS line goes to the 3DS every KEEPALIVE seconds. Every exchange with
    # the module holds the session's lock (see the wrapping below the class), so one is never sent in the middle of one.
    KEEPALIVE = 5

    def __init__(self, conn, hello):
        self.conn = conn
        self.rf = conn.makefile("rb")
        self._lock = threading.RLock()
        self._last_io = time.time()
        self._closed = False
        self.broken = False   # the socket itself failed: the connection is gone (see link_lost)
        self._status = "Syncing..."
        parts = hello.split()
        self.version = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
        self.can_read = self.version >= 4
        self.running_title = parts[3] if len(parts) > 3 else "0"
        self.woke = len(parts) > 4 and parts[4] == "1"
        threading.Thread(target=self._keepalive, daemon=True).start()

    def _keepalive(self):
        while not self._closed:
            time.sleep(1)
            if self._closed or time.time() - self._last_io < self.KEEPALIVE or not self._lock.acquire(blocking=False):
                continue
            try:
                if not self._closed:
                    self._cmd(f"STATUS {self._status[:60]}")
                    self._ok()
            except (OSError, EOFError, ValueError):
                return   # the connection is gone: the sync itself finds out at its next command
            finally:
                self._last_io = time.time()
                self._lock.release()

    @staticmethod
    def accept(listener, timeout=10, tls=None, check=None, gate=None, refused=None):
        """Wait for one check-in; returns a session, or None if what connected wasn't the module.

        With tls (an ssl.SSLContext) the connection is encrypted first, and the greeting must end with the 3DS's own id
        and key ("HELLO RC3DS <ver> <title> <woke> <id> <key>"): check(id, key) returns its record, or None to refuse.
        Before that check only one short greeting line is read, nothing else. gate(address) can turn an address away
        before anything is read; refused(address, why) hears about every refused attempt."""
        conn, addr = listener.accept()
        return ModuleSession.from_conn(conn, addr, timeout, tls, check, gate, refused)

    @staticmethod
    def from_conn(conn, addr, timeout=10, tls=None, check=None, gate=None, refused=None, holder=None):
        """accept's work on a connection already taken: encryption, greeting, key. holder (a dict) gets the socket in
        use as "s", so another thread can cut a connection that's taking too long."""
        if gate is not None and not gate(addr[0]):
            conn.close()
            return None
        conn.settimeout(timeout)
        try:
            if tls is not None:
                conn = tls.wrap_socket(conn, server_side=True, do_handshake_on_connect=False)
                if holder is not None:
                    holder["s"] = conn
                conn.do_handshake()
            line = conn.makefile("rb").readline(200).decode("utf-8", "replace").strip()
        except (OSError, ValueError):
            conn.close()
            if refused and tls is not None:
                refused(addr[0], "no encrypted greeting")
            return None
        if not line.startswith("HELLO RC3DS "):
            conn.close()
            if refused and tls is not None:
                refused(addr[0], "not a 3DS")
            return None
        device = None
        if tls is not None:
            parts = line.split()
            device = check(parts[5], parts[6]) if len(parts) >= 7 and check else None
            if device is None:
                conn.close()
                if refused:
                    refused(addr[0], "a 3DS without a valid key")
                return None
            line = " ".join(parts[:5])
        s = ModuleSession(conn, line)
        s.addr = addr[0]
        s.device = device
        return s

    def _cmd(self, line):
        self._last_io = time.time()
        if not line.startswith("STATUS "):
            self.last = line   # the command a dropped connection happened during (the bridge's log says)
        if ON_COMMAND:
            ON_COMMAND(line)
        self._send((line + "\n").encode("utf-8"))

    def _send(self, data):
        """Bytes to the 3DS, a piece at a time: the socket's timeout then applies to each piece, so a big save on slow
        Wi-Fi isn't cut off for taking longer than that in all. Each piece is progress for the bridge's heartbeat."""
        try:
            for i in range(0, len(data), SEND_PIECE):
                self.conn.sendall(data[i:i + SEND_PIECE])
                if ON_COMMAND and len(data) > SEND_PIECE:
                    ON_COMMAND(getattr(self, "last", ""))
        except (OSError, ValueError):
            self.broken = True
            raise

    def _reply(self):
        try:
            line = self.rf.readline(2000)
        except (OSError, ValueError):
            self.broken = True
            raise
        if not line.endswith(b"\n"):
            self.broken = True
            raise EOFError("3DS module closed the connection")
        return line.decode("utf-8", "replace").rstrip("\r\n")

    def _ok(self, refused=IOError):
        """refused: what an "ERR" answer raises (IOError for the Library jobs, which fail the job on it; ModuleRefused
        where a save is being written, so the check-in goes on with the next game)."""
        r = self._reply()
        if r != "OK":
            raise refused(f"3DS module said: {r}")

    def _body(self, n):
        """n bytes of an answer, read 64 KB at a time: a big file takes minutes, and each piece that arrives tells the
        bridge (ON_COMMAND) it's still going, so its heartbeat doesn't stop. Shorter if the connection ends first."""
        parts, got = [], 0
        while got < n:
            try:
                chunk = self.rf.read(min(64 * 1024, n - got))
            except (OSError, ValueError):
                self.broken = True
                raise
            if not chunk:
                self.broken = True
                break
            parts.append(chunk)
            got += len(chunk)
            if ON_COMMAND:
                ON_COMMAND(self.last)
        return b"".join(parts)

    def list(self, path):
        self._cmd(f"LIST {path}")
        if self._reply() != "OK":
            return {}
        out = {}
        while True:
            line = self._reply()
            if line == ".":
                return out
            if ON_COMMAND:
                ON_COMMAND(self.last)   # a folder of thousands of files takes minutes to list: still progress
            kind, size, mtime, name = line.split("\t", 3)
            out[name] = {"type": "dir" if kind == "d" else "file", "size": int(size), "mtime": float(mtime)}

    def stat(self, path):
        self._cmd(f"STAT {path}")
        r = self._reply().split()
        if r[0] != "OK":
            return None
        return {"type": "dir" if r[1] == "d" else "file", "size": int(r[2]), "mtime": float(r[3])}

    def get(self, path):
        self._cmd(f"GET {path}")
        r = self._reply().split()
        if r[0] != "OK":
            raise IOError(f"can't read {path} on the 3DS")
        size = int(r[1])
        data = self._body(size)
        if len(data) != size:
            raise EOFError(f"short read of {path}")
        return data

    def get_stream(self, path, fileobj, progress=None):
        self._cmd(f"GET {path}")
        r = self._reply().split()
        if r[0] != "OK":
            raise IOError(f"can't read {path} on the 3DS")
        size, got = int(r[1]), 0
        while got < size:
            chunk = self.rf.read(min(64 * 1024, size - got))
            if not chunk:
                self.broken = True
                raise EOFError(f"short read of {path}")
            fileobj.write(chunk)
            got += len(chunk)
            if ON_COMMAND:
                ON_COMMAND(self.last)   # a long download is still progress
            if progress:
                progress(got)
        return got

    def titles(self):
        """Installed and cartridge games: [{"tid", "media", "size"}], or None from a module too old to say."""
        self._cmd("TITLES")
        r = self._reply()
        if r != "OK":
            self.titles_error = r
            return None
        out, self.title_notes = [], []
        while True:
            line = self._reply()
            if line == ".":
                return out
            parts = line.split("\t")
            if line.startswith("#") or len(parts) != 3:   # a note from the module (say, a game card it couldn't list)
                self.title_notes.append(line.lstrip("#").strip())
                continue
            tid, media, size = parts
            out.append({"tid": tid, "media": media, "size": int(size)})

    def smdh(self, tid, media):
        self._cmd(f"SMDH {tid} {media}")
        r = self._reply().split()
        if r[0] != "OK":
            return None
        size = int(r[1])
        data = self._body(size)
        if len(data) != size:
            raise EOFError("short read of a title icon")
        return data

    def read(self, path, offset, length):
        """Part of a file (protocol 4+), or None. Asked for in pieces the module's buffer holds (4 KB from protocol 7)."""
        piece = 0x1000 if self.version >= 7 else 0x4000
        out = b""
        while len(out) < length:
            want = min(piece, length - len(out))
            self._cmd(f"READ {int(offset) + len(out)} {want} {path}")
            r = self._reply().split()
            if r[0] != "OK":
                return out or None
            n = int(r[1])
            data = self._body(n)
            if len(data) != n:
                raise EOFError(f"short read of {path}")
            out += data
            if n < want:
                break   # end of the file
        return out

    # ---- 3DS game saves (protocol 6+)
    def _save_reply(self):
        r = self._reply()
        if r == "ERR running":
            raise Running()
        return r

    def slist(self, tid, media):
        """{path: size} of the files in a game's save, or None if it has none (or the module can't say)."""
        if self.version < 6:
            return None
        self._cmd(f"SLIST {tid} {media}")
        if self._save_reply() != "OK":
            return None
        out = {}
        while True:
            line = self._reply()
            if line == ".":
                return out
            kind, size, path = line.split("\t", 2)
            if kind == "f":
                out[path] = int(size)

    def sget(self, tid, media, path):
        self._cmd(f"SGET {tid} {media} {path}")
        r = self._save_reply().split()
        if r[0] != "OK":
            raise ModuleRefused(f"can't read {path} from the 3DS save: {' '.join(r)}")
        n = int(r[1])
        data = self._body(n)
        if len(data) != n:
            raise EOFError("short read of a 3DS save")
        return data

    def sput(self, tid, media, path, data):
        self._cmd(f"SPUT {tid} {media} {len(data)} {path}")
        self._send(data)
        r = self._save_reply()
        if r != "OK":
            raise ModuleRefused(f"the 3DS wouldn't write {path} into the save: {r}")

    def sdel(self, tid, media, path):
        self._cmd(f"SDEL {tid} {media} {path}")
        self._save_reply()

    def updates(self):
        """Installed updates and DLC on the SD card with their versions (protocol 13), or None from an older module."""
        if self.version < 13:
            return None
        self._cmd("UPDATES")
        if self._reply() != "OK":
            return None
        out = []
        while True:
            line = self._reply()
            if line == ".":
                return out
            parts = line.split("\t")
            if line.startswith("#") or len(parts) != 3:
                continue
            out.append({"tid": parts[0].lower(), "version": int(parts[1]), "size": int(parts[2])})

    def vc_read(self, tid, media, offset, length):
        """Part of a GBA Virtual Console title's save container (protocol 12): (container size, bytes)."""
        if self.version < 12:
            raise ModuleRefused("the 3DS module is too old for GBA Virtual Console saves: restart the 3DS once to load the new one")
        self._cmd(f"VCREAD {tid} {media} {offset} {length}")
        r = self._reply().split()
        if r[0] != "OK":
            raise VcError(f"can't read the GBA save: {' '.join(r)}")
        size, n = int(r[1]), int(r[2])
        data = self._body(n)
        if len(data) != n:
            raise EOFError("short read of a GBA save")
        return size, data

    def ds_cart(self):
        """The DS game card in the slot and its save chip (protocol 14): {"code", "title", "class", "type", "jedec",
        "sr"}, None without a DS card, or {"error"} when the chip didn't answer. Nothing is written to the card."""
        if self.version < 14:
            return None
        self._cmd("DSCART")
        r = self._reply()
        if r == "NONE":
            return None
        parts = r.split(" ", 6)
        if parts[0] != "OK" or len(parts) < 6:
            return {"error": r}
        return {"code": parts[1], "class": parts[2], "type": int(parts[3]), "jedec": parts[4], "sr": parts[5],
                "title": parts[6].strip() if len(parts) > 6 else ""}

    def ds_read(self, chip_type, offset, length):
        """That much of the game card's save, read as that chip type (TWLSaveTool's numbering)."""
        self._cmd(f"DSREAD {chip_type} {offset} {length}")
        r = self._reply().split()
        if r[0] != "OK":
            raise ModuleRefused(f"can't read the DS cartridge's save: {' '.join(r)}")
        n = int(r[1])
        data = self._body(n)
        if len(data) != n:
            raise EOFError("short read of a DS cartridge save")
        return data

    CART_STAGE = "/retrocloud/cartsave.bin"   # a save on its way onto a game card waits here on the SD card

    def ds_write(self, chip_type, data):
        """A whole save onto the game card's chip (protocol 15): put on the SD card first, so the write needs no network
        once it starts, then written page by page while the console is kept awake. Raises ModuleRefused if the 3DS
        refused."""
        if self.version < 15:
            raise ModuleRefused("the 3DS module is too old to write a game card's save: restart the 3DS once to load the new one")
        self.put(self.CART_STAGE, data, refused=ModuleRefused)
        old = self.conn.gettimeout()
        self.conn.settimeout(180)   # between two progress lines (module 16: every 4 KB looked at); module 15 answers only at the end
        try:
            self._cmd(f"DSWRITE {chip_type} {self.CART_STAGE}")
            while True:
                r = self._reply()
                if not r.startswith("P "):
                    break
        finally:
            self.conn.settimeout(old)
            try:
                self.delete(self.CART_STAGE)
            except (IOError, OSError, EOFError):
                pass
        parts = r.split()
        if parts[0] != "OK":
            raise ModuleRefused(f"the 3DS wouldn't write the game card's save: {r}")
        return (int(parts[1]), int(parts[2])) if len(parts) >= 3 else None   # pages written, pages in all (module 16)

    def vc_write(self, tid, media, offset, data, cmac_offset, sha256_hex):
        """A save into a slot of the container; the 3DS then signs the slot (its CMAC) over sha256_hex."""
        self._cmd(f"VCWRITE {tid} {media} {offset} {len(data)} {cmac_offset} {sha256_hex}")
        self._send(data)
        r = self._reply()
        if r != "OK":
            raise ModuleRefused(f"the 3DS wouldn't write the GBA save: {r}")

    def sinfo(self, tid, media):
        """The save's format (total size, folders, files, duplicate data), for Azahar's .metadata."""
        self._cmd(f"SINFO {tid} {media}")
        r = self._reply().split()
        return tuple(int(x) for x in r[1:5]) if r[0] == "OK" and len(r) >= 5 else None

    def install_stream(self, fileobj, size, progress=None):
        """Install a CIA on the SD card through AM (protocol 5+)."""
        if self.version < 5:
            raise IOError("the 3DS module is too old to install games: restart the 3DS once to load the new one")
        head = fileobj.read(min(size, 0x4000))   # to see where this title belongs
        media = cia_media(head)
        if media == "nand" and self.version < 9:
            raise IOError("this is a DS-mode title, which the 3DS module can install from version 9: restart the 3DS once to load it")
        self._cmd(f"INSTALL {size}" + (" nand" if media == "nand" else ""))
        self._send(head)
        sent = len(head)
        if progress:
            progress(sent)
        while sent < size:
            chunk = fileobj.read(min(64 * 1024, size - sent))
            if not chunk:
                raise IOError("source file ended early")
            self._send(chunk)
            sent += len(chunk)
            if progress:
                progress(sent)
        r = self._reply()
        if r != "OK":
            raise IOError(f"the 3DS couldn't install it ({r})")

    def uninstall(self, tid):
        """Remove an SD title (only Retro Cloud's HOME Menu icons are ever asked for)."""
        self._cmd(f"UNINSTALL {tid}")
        r = self._reply()
        if r != "OK":
            raise IOError(f"the 3DS couldn't remove it ({r})")

    def rmdir(self, path):
        """A folder and everything in it (protocol 17). The module refuses the SD card's root and system folders."""
        if self.version < 17:
            raise IOError("the 3DS module is too old to delete folders (needs version 17)")
        self._cmd(f"RMDIR {path}")
        r = self._reply()
        if r != "OK":
            raise IOError(f"the 3DS couldn't delete {path} ({r})")

    def free(self):
        """Free bytes on the SD card, or None from a module too old to say."""
        self._cmd("FREE")
        r = self._reply().split()
        return int(r[1]) if r[0] == "OK" and len(r) > 1 else None

    def makedirs(self, path, refused=IOError):
        self._cmd(f"MKDIR {path}")
        self._ok(refused)

    def put(self, path, data, refused=IOError):
        """Written to a temporary name on the 3DS, then renamed over the target."""
        self.makedirs(posixpath.dirname(path), refused)
        self._cmd(f"PUT {path} {len(data)}")
        self._send(data)
        self._ok(refused)

    def put_stream(self, path, fileobj, size, progress=None, mkdir=True):
        if mkdir:   # False: the caller has made the folder already (one round trip less per file)
            self.makedirs(posixpath.dirname(path))
        self._cmd(f"PUT {path} {size}")
        sent = 0
        while sent < size:
            chunk = fileobj.read(min(64 * 1024, size - sent))
            if not chunk:
                raise IOError("source file ended early")
            self._send(chunk)
            sent += len(chunk)
            if progress:
                progress(sent)
        self._ok()

    def delete(self, path):
        self._cmd(f"DEL {path}")
        return self._reply() == "OK"

    def note(self, title, text):
        """A HOME Menu notification on the 3DS."""
        self._cmd(f"NOTE {title[:32]}\t{text[:250]}".replace("\n", " "))
        self._ok()

    def status(self, text):
        self._status = text
        self._cmd(f"STATUS {text[:60]}")
        self._ok()

    def bye(self, next_seconds=60):
        try:
            self._cmd(f"BYE {int(next_seconds)}")
        finally:
            self.close()

    def close(self):
        self._closed = True
        for x in (self.rf, self.conn):
            try:
                x.close()
            except OSError:
                pass


def _one_exchange(fn):
    """A ModuleSession method: one exchange with the 3DS, under the session's lock (see ModuleSession.KEEPALIVE)."""
    @functools.wraps(fn)
    def run(self, *args, **kwargs):
        with self._lock:
            try:
                return fn(self, *args, **kwargs)
            finally:
                self._last_io = time.time()
    return run


for _name, _fn in list(vars(ModuleSession).items()):
    if not _name.startswith("_") and callable(_fn) and not isinstance(_fn, (staticmethod, classmethod)) and _name != "close":
        setattr(ModuleSession, _name, _one_exchange(_fn))

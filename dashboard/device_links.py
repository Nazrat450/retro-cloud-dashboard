r"""How the dashboard reaches devices that don't have a bridge checking in (the 3DS does): your PC over SSH,
the Knulli handheld over its Samba share, the Android Phone over ADB. Each link lists the ROMs a device holds, copies a game
from the hub to it, copies one back to the hub, and removes one. The dashboard's transfer worker runs the jobs.

Every link is a small class with the same methods, so a new device only needs its own class:
    ready()            -> (True, None) or (False, "why not")
    free()             -> bytes free, or None
    list()             -> [{"path", "size", "system"}]
    send(src, dest, size, progress)    NAS file -> device path
    fetch(src, dest, progress)         device path -> NAS file
    remove(path)
"""
import json
import os
import shlex
import shutil
import subprocess

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run(args, timeout=60, **kw):
    """Run a tool and collect its output. Output goes to temp files, not pipes: Windows' ssh.exe hangs when its output
    is a pipe, and an empty stdin stops PowerShell over SSH waiting for keyboard input."""
    import tempfile
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        r = subprocess.run(args, input=b"", stdout=out, stderr=err, timeout=timeout, creationflags=NOWIN, **kw)
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(args, r.returncode, out.read(), err.read())


def tree_files(src):
    """Every file in a folder, as (path, path inside it with /), the folder's own files first."""
    out = []
    for root, dirs, files in os.walk(src):
        dirs.sort()
        for fn in sorted(files):
            full = os.path.join(root, fn)
            out.append((full, os.path.relpath(full, src).replace("\\", "/")))
    return out


def tree_size(src):
    return sum(os.path.getsize(f) for f, _ in tree_files(src))


def copy_progress(src, dst, size, progress):
    """Copy a file in chunks, to a .rc-part name first, reporting progress."""
    part = dst + ".rc-part"
    sent = 0
    with open(src, "rb") as fi, open(part, "wb") as fo:
        while True:
            b = fi.read(1024 * 1024)
            if not b:
                break
            fo.write(b)
            sent += len(b)
            if progress:
                progress(sent)
    if size is not None and sent != size:
        os.remove(part)
        raise IOError("the copy came out the wrong size")
    os.replace(part, dst)


class SshLink:
    """Your PC: OpenSSH from the hub, scp for the files (the PC's own F: library folders)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.host = cfg["host"]

    def _ssh(self, ps, timeout=60):
        # Encoded, because Windows' sshd hands the command line to cmd.exe, which mangles PowerShell's brackets and quotes
        import base64
        enc = base64.b64encode(ps.encode("utf-16-le")).decode()
        r = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=accept-new", self.host,
                 "powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc], timeout=timeout)
        if r.returncode != 0:
            raise IOError((r.stderr or r.stdout).decode("utf-8", "replace").strip()[-300:] or "ssh failed")
        return r.stdout.decode("utf-8", "replace")

    def ready(self):
        try:
            self._ssh("$true", timeout=15)
            return True, None
        except (IOError, subprocess.TimeoutExpired, OSError) as e:
            msg = str(e)
            if "Permission denied" in msg:
                return False, "the hub isn't allowed to log in to it yet (run the one-line setup on the PC)"
            return False, "not reachable over SSH right now"

    def free(self):
        drive = self.cfg.get("drive", "F")
        try:
            return int(self._ssh(f"(Get-PSDrive {drive}).Free").strip())
        except (IOError, ValueError):
            return None

    def list(self):
        """Every game file in the PC's console folders. A console whose games are folders (Wii U: code/, content/,
        meta/) gives one entry per game instead: its code/<name>.rpx (what Cemu starts), with the folder's name (g) and
        the name in its meta/meta.xml (t). DLC, and updates whose game is there too, are left out (by meta.xml's title ID)."""
        folder_games = set(self.cfg.get("folderGames") or [])
        pairs = ",".join("'" + f"{p}|{sid}|{int(sid in folder_games)}".replace("'", "''") + "'" for sid, p in self.cfg["systems"].items())
        ps = ("$o = foreach ($x in @(" + pairs + ")) { $p, $s, $fg = $x -split '\\|'; if (Test-Path -LiteralPath $p) { "
              "if ($fg -eq '1') { Get-ChildItem -LiteralPath $p -Filter *.rpx -File -Recurse -Depth 3 -ErrorAction SilentlyContinue | "
              "? { $_.Directory.Name -eq 'code' } | % { $g = $_.Directory.Parent; $t = $null; $id = ''; "
              "try { $m = ([xml](Get-Content -Raw -LiteralPath (Join-Path $g.FullName 'meta\\meta.xml'))).menu; "
              "$id = [string]$m.title_id.'#text'; $t = [string]$m.shortname_en.'#text' } catch {}; "
              "[pscustomobject]@{ s = $s; p = $_.FullName; n = $_.Length; g = $g.Name; t = $t; i = $id } } } "
              "else { Get-ChildItem -LiteralPath $p -File -Recurse -Depth 6 -ErrorAction SilentlyContinue | "
              "% { [pscustomobject]@{ s = $s; p = $_.FullName; n = $_.Length } } } } }; "
              "[IO.File]::WriteAllText(\"$env:USERPROFILE\\rc-games.json\", (@($o) | ConvertTo-Json -Compress))")
        # The list goes to a file and comes back by scp: a big answer over the SSH console takes minutes on Windows
        self._ssh(ps, timeout=120)
        import tempfile
        local = os.path.join(tempfile.gettempdir(), f"rc-games-{os.getpid()}.json")
        self._scp(f"{self.host}:rc-games.json", local, timeout=120)
        try:
            with open(local, encoding="utf-8-sig") as f:
                out = f.read().strip()
        finally:
            os.remove(local)
        rows = json.loads(out) if out else []
        if isinstance(rows, dict):
            rows = [rows]
        bases = {(r["s"], str(r.get("i") or "").lower()[8:]) for r in rows if str(r.get("i") or "").lower().startswith("00050000")}
        out = []
        for r in rows:
            tid = str(r.get("i") or "").lower()
            if r.get("g") and tid[:8] in ("0005000c", "0005000e") and (tid[:8] == "0005000c" or (r["s"], tid[8:]) in bases):
                continue   # DLC, or an update beside its game (an update folder holding the whole game is listed)
            f = {"path": r["p"].replace("\\", "/"), "size": r["n"], "system": r["s"]}
            if r.get("g"):
                f["game"] = r["g"]
                if r.get("t"):
                    f["title"] = r["t"]
            out.append(f)
        return out

    def _scp(self, a, b, timeout):
        r = run(["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", a, b], timeout=timeout)
        if r.returncode != 0:
            raise IOError((r.stderr or r.stdout).decode("utf-8", "replace").strip()[-300:] or "scp failed")

    def send(self, src, dest, size, progress=None):
        part = dest + ".rc-part"
        self._ssh(f"New-Item -ItemType Directory -Force -Path '{os.path.dirname(dest)}' | Out-Null")
        self._scp(src, f"{self.host}:{part}", timeout=max(120, size // (2 * 1024 * 1024)))
        self._ssh(f"Move-Item -LiteralPath '{part}' -Destination '{dest}' -Force")
        if progress:
            progress(size)

    def fetch(self, src, dest, progress=None):
        part = dest + ".rc-part"
        self._scp(f"{self.host}:{src}", part, timeout=3600)
        os.replace(part, dest)

    def send_tree(self, src, dest, size, progress=None):
        """A game that's a whole folder (Wii U: code/, content/, meta/): copied in one go beside its place, then moved
        in, replacing an older copy of it."""
        part = dest + ".rc-part"
        q, qp = dest.replace("'", "''"), part.replace("'", "''")
        self._ssh(f"New-Item -ItemType Directory -Force -Path '{os.path.dirname(dest)}' | Out-Null; "
                  f"if (Test-Path -LiteralPath '{qp}') {{ Remove-Item -LiteralPath '{qp}' -Recurse -Force }}")
        r = run(["scp", "-r", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", src, f"{self.host}:{part}"],
                timeout=max(600, size // (2 * 1024 * 1024)))
        if r.returncode != 0:
            raise IOError((r.stderr or r.stdout).decode("utf-8", "replace").strip()[-300:] or "scp failed")
        self._ssh(f"if (Test-Path -LiteralPath '{q}') {{ Remove-Item -LiteralPath '{q}' -Recurse -Force }}; "
                  f"Move-Item -LiteralPath '{qp}' -Destination '{q}'", timeout=120)
        if progress:
            progress(size)

    def steam_list(self, script):
        """The PC's Steam shortcuts that start a ROM: [{appid, name, roms, tag}] (read-only, Steam can stay open)."""
        base = self._ssh("$env:LOCALAPPDATA").strip().replace(chr(92), "/") + "/RetroCloud"
        self.send(script, f"{base}/steam_add.py", os.path.getsize(script))
        q = base.replace("'", "''")
        out = self._ssh(f"& python '{q}/steam_add.py' --list", timeout=60).strip()
        return json.loads(out.splitlines()[-1]) if out else []

    def find_programs(self, roots):
        """Programs (.exe) under the given folders on the PC, two levels down: for picking an emulator."""
        quoted = ",".join("'" + r.replace("'", "''") + "'" for r in roots)
        out = self._ssh(f"@({quoted}) | Where-Object {{ Test-Path -LiteralPath $_ }} | ForEach-Object {{ "
                        "Get-ChildItem -LiteralPath $_ -Filter *.exe -File -Recurse -Depth 3 -ErrorAction SilentlyContinue | "
                        "Where-Object { $_.Name -notmatch 'unins|setup|crash|update|redist|helper|room' } | ForEach-Object FullName }", timeout=60)
        return [x.strip() for x in out.splitlines() if x.strip()]

    def ra_check(self, script, timeout=300):
        """Which of the PC's emulators are signed in: the Toolbox's sign-in check (reads only), its results back."""
        base = self._ssh("$env:LOCALAPPDATA").strip().replace(os.sep, "/").replace(chr(92), "/") + "/RetroCloud/ra/check"
        q = base.replace("'", "''")
        try:
            self.send(script, f"{base}/check.bat", os.path.getsize(script))
            out = self._ssh(f"$env:RC_RA_OUT = '{q}/result.json'; $env:RC_RA_TEST = $null; $env:RC_RA_QUIET = '1'; "
                            f"$s = [IO.File]::ReadAllText('{q}/check.bat'); $i = $s.LastIndexOf('#' + '#PS#' + '#'); "
                            f"Invoke-Expression $s.Substring($i) | Out-Null; "
                            f"if (Test-Path -LiteralPath '{q}/result.json') {{ Get-Content -Raw -LiteralPath '{q}/result.json' }}", timeout=timeout).strip()
            rows = json.loads(out) if out else []
            return rows if isinstance(rows, list) else [rows]
        finally:
            try:
                self._ssh(f"Remove-Item -LiteralPath '{q}' -Recurse -Force -ErrorAction SilentlyContinue")
            except IOError:
                pass

    def ra_signin(self, script, job, timeout=900):
        """Sign the PC's emulators in to RetroAchievements: the Toolbox script ("Sign in all my emulators.bat") and the
        login (job: user, token, hardcore) go to a work folder, the script runs with RC_RA_JOB (it reads the job and
        deletes it at once, asks nothing) and its results come back. The folder is removed whatever happens."""
        import tempfile
        base = self._ssh("$env:LOCALAPPDATA").strip().replace(os.sep, "/").replace(chr(92), "/") + "/RetroCloud/ra/" + job["id"]
        q = base.replace("'", "''")
        tmp = os.path.join(tempfile.gettempdir(), f"rc-ra-{job['id']}.json")
        try:
            self.send(script, f"{base}/signin.bat", os.path.getsize(script))
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({k: job.get(k) for k in ("user", "token", "hardcore")}, f)
            self.send(tmp, f"{base}/job.json", os.path.getsize(tmp))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        try:
            out = self._ssh(f"$env:RC_RA_JOB = '{q}/job.json'; $env:RC_RA_OUT = '{q}/result.json'; $env:RC_RA_TEST = $null; "
                            f"$s = [IO.File]::ReadAllText('{q}/signin.bat'); $i = $s.LastIndexOf('#' + '#PS#' + '#'); "
                            f"Invoke-Expression $s.Substring($i) | Out-Null; "
                            f"if (Test-Path -LiteralPath '{q}/result.json') {{ Get-Content -Raw -LiteralPath '{q}/result.json' }}", timeout=timeout).strip()
            return json.loads(out) if out else []
        finally:
            try:
                self._ssh(f"Remove-Item -LiteralPath '{q}' -Recurse -Force -ErrorAction SilentlyContinue")
            except IOError:
                pass

    def steam_shortcut(self, files, job, timeout=240):
        """Add a Steam shortcut on the PC: files ({name: local path}: steam_add.py and the art) go to a work folder,
        and a task in the signed-in user's session runs it (Steam has to close and reopen on the desktop, which an
        SSH session can't do). Returns steam_add.py's result."""
        import tempfile
        import time as _time
        # forward slashes throughout: Windows, PowerShell and scp all take them
        base = self._ssh("$env:LOCALAPPDATA").strip().replace(os.sep, "/").replace(chr(92), "/") + "/RetroCloud/steam/" + job["id"]
        for name, path in files.items():
            self.send(path, f"{base}/{name}", os.path.getsize(path))
        job = dict(job, result=f"{base}/result.json",
                   art={k: f"{base}/{os.path.basename(v)}" for k, v in (job.get("art") or {}).items()})
        tmp = os.path.join(tempfile.gettempdir(), f"rc-steam-{job['id']}.json")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(job, f)
        try:
            self.send(tmp, f"{base}/job.json", os.path.getsize(tmp))
        finally:
            os.remove(tmp)
        q = base.replace("'", "''")
        # a Windows Python (pythonw.exe beside it): an MSYS/Cygwin python earlier on the PATH (devkitPro, Git) can't run it
        self._ssh(f"$d = '{q}'; " + r"""$py = Get-Command python -All -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object { Join-Path (Split-Path $_.Source) 'pythonw.exe' } | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $py) { $py = (Get-Command pyw -ErrorAction Stop).Source }
$a = New-ScheduledTaskAction -Execute $py -Argument ('"' + $d + '/steam_add.py" "' + $d + '/job.json"')
$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName 'RetroCloud Steam Shortcut' -Action $a -Principal $p -Settings $s -Force | Out-Null
Start-ScheduledTask -TaskName 'RetroCloud Steam Shortcut'""", timeout=60)
        end = _time.time() + timeout
        try:
            while _time.time() < end:
                _time.sleep(3)
                out = self._ssh(f"if (Test-Path -LiteralPath '{q}/result.json') {{ Get-Content -Raw -LiteralPath '{q}/result.json' }}").strip()
                if out:
                    return json.loads(out)
            return {"ok": False, "error": "the PC didn't finish in time: is someone signed in on it? (Steam shortcuts are added on the desktop)"}
        finally:
            try:
                self._ssh(f"Remove-Item -LiteralPath '{q}' -Recurse -Force -ErrorAction SilentlyContinue")
            except IOError:
                pass

    def remove(self, path):
        self._ssh(f"Remove-Item -LiteralPath '{path}' -Force")

    def list_dir(self, path):
        """File names in a folder on the PC (empty if it doesn't exist; a failed connection is an error)."""
        q = path.replace("'", "''")
        out = self._ssh(f"if (Test-Path -LiteralPath '{q}') {{ Get-ChildItem -LiteralPath '{q}' -Force -Name }}")
        return {x.strip() for x in out.splitlines() if x.strip()}

    def remove_tree(self, path):
        q = path.replace("'", "''")
        self._ssh(f"if (Test-Path -LiteralPath '{q}') {{ Remove-Item -LiteralPath '{q}' -Recurse -Force }}; "
                  f"if (Test-Path -LiteralPath '{q}') {{ throw 'still there' }}")

    def patch(self, path, patches):
        """Change single bytes in place: [(offset, old, new)]; a byte that's neither old nor new stops it untouched."""
        q = path.replace("'", "''")
        checks = "; ".join(f"$f.Seek({o}, 'Begin') | Out-Null; $b = $f.ReadByte(); if ($b -ne {a} -and $b -ne {b}) {{ throw 'byte {o} is ' + $b }}"
                           for o, a, b in patches)
        writes = "; ".join(f"$f.Seek({o}, 'Begin') | Out-Null; $f.WriteByte({b})" for o, a, b in patches)
        self._ssh(f"$f = [IO.File]::Open('{q}', 'Open', 'ReadWrite'); try {{ {checks}; {writes} }} finally {{ $f.Close() }}")


class SambaLink:
    """The Knulli handheld (Knulli): its 'share' Samba folder is /userdata. The login is the one typed on the dashboard."""

    def __init__(self, cfg, secret):
        self.cfg, self.secret = cfg, secret or {}
        self.share = cfg["share"]

    def _connect(self):
        if os.path.isdir(self.share):
            return True
        if not self.secret.get("user"):
            return False
        login = ["net", "use", self.share, f"/user:{self.secret['user']}", self.secret.get("password", ""), "/persistent:no"]
        r = run(login, timeout=20)
        if not os.path.isdir(self.share):
            # After the handheld sleeps, Windows can keep a dead connection to the share that blocks a new one:
            # drop it and log in again.
            run(["net", "use", self.share, "/delete", "/y"], timeout=20)
            r = run(login, timeout=20)
        self.last_error = None if os.path.isdir(self.share) else (r.stderr or r.stdout).decode("utf-8", "replace").strip()[-200:]
        return os.path.isdir(self.share)

    def ready(self):
        if not self.secret.get("user") and not os.path.isdir(self.share):
            return False, "needs the login for its file share: click it to set it up"
        try:
            if self._connect():
                return True, None
            why = getattr(self, "last_error", None)
            return False, "not reachable right now (asleep or off Wi-Fi?)" + (f" - Windows said: {why}" if why else "")
        except (OSError, subprocess.TimeoutExpired):
            return False, "not reachable right now (asleep or off Wi-Fi?)"

    def free(self):
        try:
            return shutil.disk_usage(self.share).free
        except OSError:
            return None

    def _local(self, path):
        return os.path.join(self.share, *path.strip("/").split("/"))

    def list(self):
        out = []
        for sid, rel in self.cfg["systems"].items():
            d = self._local(rel)
            for root, dirs, files in os.walk(d) if os.path.isdir(d) else []:
                dirs[:] = [x for x in dirs if x.lower() not in ("media", "images", "videos", "manuals")]
                for fn in files:
                    if fn.lower().endswith((".xml", ".txt", ".png", ".jpg", ".rc-part")):
                        continue
                    full = os.path.join(root, fn)
                    out.append({"path": "/" + os.path.relpath(full, self.share).replace("\\", "/"), "size": os.path.getsize(full), "system": sid})
        return out

    def send(self, src, dest, size, progress=None):
        d = self._local(dest)
        os.makedirs(os.path.dirname(d), exist_ok=True)
        copy_progress(src, d + ".rc-part", size, progress)   # beside it first: a copy already there stays whole until the new one has arrived
        os.replace(d + ".rc-part", d)

    def fetch(self, src, dest, progress=None):
        copy_progress(self._local(src), dest, None, progress)

    def send_tree(self, src, dest, size, progress=None):
        """A game that's a whole folder: copied file by file beside its place (dest.rc-part), then renamed in, so the
        device never sees half of one. An older copy of it there is replaced."""
        d = self._local(dest)
        part = d + ".rc-part"
        if os.path.isdir(part):
            shutil.rmtree(part)
        done = 0
        for full, rel in tree_files(src):
            out = os.path.join(part, *rel.split("/"))
            os.makedirs(os.path.dirname(out), exist_ok=True)
            n = os.path.getsize(full)
            copy_progress(full, out, n, (lambda x, base=done: progress(base + x)) if progress else None)
            done += n
        if os.path.isdir(d):
            shutil.rmtree(d)
        os.replace(part, d)

    def list_dir(self, path):
        """File names in a folder on the device (empty if it doesn't exist)."""
        try:
            return set(os.listdir(self._local(path)))
        except OSError:
            return set()

    def remove(self, path):
        os.remove(self._local(path))

    def patch(self, path, patches):
        patch_file(self._local(path), patches)


class AdbLink:
    """The Android Phone: Daijisho's ROM folders on the phone's storage, over the hub's ADB connection."""

    def __init__(self, cfg, here):
        self.cfg = cfg
        self.adb = os.path.normpath(os.path.join(here, cfg.get("adb", "../platform-tools/adb.exe")))
        self.root = cfg.get("root", "/storage/emulated/0/ROMs")
        self.serial = None

    def _adb(self, *args, timeout=60):
        r = run([self.adb] + (["-s", self.serial] if self.serial else []) + list(args), timeout=timeout)
        if r.returncode != 0:
            raise IOError((r.stderr or r.stdout).decode("utf-8", "replace").strip()[-300:] or "adb failed")
        return r.stdout.decode("utf-8", "replace")

    def ready(self):
        try:
            devs = [l.split("\t")[0] for l in self._adb("devices", timeout=15).splitlines()[1:] if l.endswith("\tdevice")]
        except (IOError, OSError, subprocess.TimeoutExpired):
            return False, "ADB isn't working on the hub"
        if not devs:
            return False, "not connected over ADB right now (the phone bridge connects it when it's on Wi-Fi)"
        self.serial = devs[0]
        return True, None

    def folders(self):
        """System -> the phone's folder for it, matched by name (Daijisho platform folders differ per setup)."""
        have = [x.strip() for x in self._adb("shell", f"ls {shlex.quote(self.root)}").splitlines() if x.strip()]
        out = {}
        for sid, names in self.cfg.get("folders", {}).items():
            hit = next((h for h in have if h.lower() in [n.lower() for n in names]), None)
            if hit:
                out[sid] = f"{self.root}/{hit}"
        return out

    def free(self):
        try:
            line = self._adb("shell", f"df -k {shlex.quote(self.root)}").splitlines()[-1].split()
            return int(line[3]) * 1024
        except (IOError, ValueError, IndexError):
            return None

    def list(self):
        out = []
        for sid, d in self.folders().items():
            for line in self._adb("shell", f"for f in {shlex.quote(d)}/*; do [ -f \"$f\" ] && stat -c '%s %n' \"$f\"; done; true").splitlines():
                size, _, path = line.partition(" ")
                if size.isdigit() and not path.lower().endswith((".png", ".jpg", ".xml", ".txt")):
                    out.append({"path": path, "size": int(size), "system": sid})
        return out

    def send(self, src, dest, size, progress=None):
        self._adb("shell", f"mkdir -p {shlex.quote(os.path.dirname(dest).replace(os.sep, '/'))}")
        self._adb("push", src, dest + ".rc-part", timeout=max(300, size // (1024 * 1024)))
        self._adb("shell", f"mv {shlex.quote(dest + '.rc-part')} {shlex.quote(dest)}")
        if progress:
            progress(size)

    def fetch(self, src, dest, progress=None):
        self._adb("pull", src, dest + ".rc-part", timeout=3600)
        os.replace(dest + ".rc-part", dest)

    def app_version(self, package):
        """The version of an app installed on the phone ("1.7.2"), or None if it isn't installed."""
        import re
        m = re.search(r"versionName=(\S+)", self._adb("shell", f"dumpsys package {shlex.quote(package)}", timeout=30))
        return m.group(1) if m else None

    def install_apk(self, apk):
        """Install an Android app from an APK on this PC, or update it in place (-r: its data, so its sign-in, stays)."""
        out = self._adb("install", "-r", apk, timeout=600)
        if "Success" not in out:
            raise IOError("the phone didn't install it: " + (out.strip()[-300:] or "no answer"))

    def send_tree(self, src, dest, size, progress=None):
        part = dest + ".rc-part"
        self._adb("shell", f"rm -rf {shlex.quote(part)}; mkdir -p {shlex.quote(os.path.dirname(dest).replace(os.sep, '/'))}")
        self._adb("push", src, part, timeout=max(600, size // (1024 * 1024)))
        self._adb("shell", f"rm -rf {shlex.quote(dest)}; mv {shlex.quote(part)} {shlex.quote(dest)}")
        if progress:
            progress(size)

    def list_dir(self, path):
        try:
            return {x.strip() for x in self._adb("shell", f"ls -1 {shlex.quote(path)} 2>/dev/null; true").splitlines() if x.strip()}
        except IOError:
            return set()

    def remove(self, path):
        self._adb("shell", f"rm -f {shlex.quote(path)}")

    def remove_tree(self, path):
        self._adb("shell", f"rm -rf {shlex.quote(path)}")
        if self._adb("shell", f"[ -e {shlex.quote(path)} ] && echo still; true").strip():
            raise IOError("it's still there")

    def patch(self, path, patches):
        q = shlex.quote(path)
        for o, a, b in patches:   # check every byte first, so a different file is left alone
            r = self._adb("shell", f"dd if={q} bs=1 skip={o} count=1 2>/dev/null | od -An -tu1")
            have = r.strip()
            if have not in (str(a), str(b)):
                raise IOError(f"byte {o} of {path} is {have or 'unreadable'}, not {a}")
        for o, a, b in patches:
            self._adb("shell", "printf '\\" + format(b, "03o") + f"' | dd of={q} bs=1 seek={o} conv=notrunc 2>/dev/null")


def patch_file(path, patches):
    with open(path, "r+b") as f:
        for o, a, b in patches:
            f.seek(o)
            have = f.read(1)[0]
            if have not in (a, b):
                raise IOError(f"byte {o} is {have}, not {a}")
        for o, a, b in patches:
            f.seek(o)
            f.write(bytes([b]))


INBOX_NOTE = "// Retro Cloud: games sent from the dashboard go out to the device through here. Games already on the device stay there (they're listed from the device's own index) until one is backed up from the dashboard"
INBOX_STEAM = "!/.retrocloud-steam"
SKIP_DIRS = ("media", "images", "videos", "manuals")
SKIP_EXTS = (".xml", ".txt", ".png", ".jpg", ".rc-part")


class InboxLink(SambaLink):
    """A device away from home (someone's own phone or PC): its ROM inbox is a folder on the hub that Syncthing carries
    to the device. People point it at their whole games folder, so the hub's side of it lets through only what the
    hub put there (games sent, the Steam helper's box) and ignores the rest: their games stay on the device, listed
    from the index Syncthing still receives for them, and one is copied to the hub only when it's backed up from the
    dashboard (let through, brought over, copied to the library, ignored again). Nothing reaches into the device itself.
    Without a Syncthing handle (st) it's just the hub folder, as before."""

    def __init__(self, cfg, st=None):
        super().__init__(cfg, {})
        self.st = st
        self.fid = cfg.get("folder")

    def _connect(self):
        os.makedirs(self.share, exist_ok=True)
        for rel in (self.cfg.get("systems") or {}).values():   # a folder per console, so it's clear where a ROM goes
            os.makedirs(self._local(rel), exist_ok=True)
        return os.path.isdir(self.share)

    def ready(self):
        try:
            return (True, None) if self._connect() else (False, "the hub isn't reachable right now")
        except OSError:
            return False, "the hub isn't reachable right now"

    # ---- the hub's ignore list for the inbox (its Syncthing folder)
    def _tracked(self):
        return bool(self.st and self.fid)

    def _ignores(self):
        return (self.st.get("/rest/db/ignores", folder=self.fid) or {}).get("ignore") or []

    def _set_ignores(self, lines):
        import urllib.parse
        self.st.call("POST", "/rest/db/ignores?" + urllib.parse.urlencode({"folder": self.fid}), {"ignore": lines})

    def ensure_ignores(self, allow=()):
        """Put the list in place once: the Steam box and `allow` (games sent before it existed) go through, the console
        folders exist but carry nothing of their own, everything else is ignored. True if it was just set."""
        if not self._tracked():
            return False
        cur = self._ignores()
        if cur and cur[0] == INBOX_NOTE:
            return False
        lines = [INBOX_NOTE, INBOX_STEAM] + ["!/" + r.strip("/") for r in sorted(set(allow))]
        for rel in sorted((self.cfg.get("systems") or {}).values()):
            d = rel.strip("/")
            lines += [f"/{d}/**", f"!/{d}"]
        self._set_ignores(lines + ["*"])
        return True

    @staticmethod
    def _sent(cur):
        """The paths let through for games (sent, or being fetched): the "!/" lines before the console folders'
        "/X/**" + "!/X" pairs and the catch-all. A console folder's own "!/X" is not a game."""
        i = next((k for k, x in enumerate(cur) if x.endswith("/**") or x == "*"), len(cur))
        return [x[2:] for x in cur[:i] if x.startswith("!/") and x != INBOX_STEAM]

    def allow(self, rel, on=True):
        """Let one path through (a game on its way to the device, or one being fetched from it), or stop letting it."""
        if not self._tracked():
            return
        line = "!/" + rel.strip("/")
        cur = self._ignores()
        if not cur or cur[0] != INBOX_NOTE:
            self.ensure_ignores([rel] if on else [])
            return
        if on and line not in cur:
            i = next((k for k, x in enumerate(cur) if x.endswith("/**") or x == "*"), len(cur))   # before the console folders and the catch-all
            self._set_ignores(cur[:i] + [line] + cur[i:])
        elif not on and line in cur:
            self._set_ignores([x for x in cur if x != line])

    def _tree(self):
        """Every file in the folder as the hub's Syncthing knows it, the device's included: [(path, size)]."""
        def walk(nodes, prefix):
            for n in nodes or []:
                name = prefix + n["name"]
                if n.get("type") == "FILE_INFO_TYPE_DIRECTORY":
                    yield from walk(n.get("children"), name + "/")
                else:
                    yield name, n.get("size") or 0
        return list(walk(self.st.get("/rest/db/browse", folder=self.fid), ""))

    def list(self):
        if not self._tracked():
            return super().list()
        systems = {rel.strip("/"): sid for sid, rel in (self.cfg.get("systems") or {}).items()}
        exts = self.cfg.get("exts")   # {system: [".nds", ...]} when the dashboard says what counts as a game
        folder_games = set(self.cfg.get("folderGames") or [])
        out = []
        for rel, size in self._tree():
            parts = rel.split("/")
            sid = systems.get(parts[0]) if len(parts) > 1 else None
            fn = parts[-1]
            if not sid or not size or any(p.startswith(".") or p.lower() in SKIP_DIRS for p in parts) or fn.lower().endswith(SKIP_EXTS):
                continue
            if sid in folder_games:   # a game that's a whole folder: one entry, its code/<name>.rpx
                if fn.lower().endswith(".rpx") and len(parts) >= 4 and parts[-2].lower() == "code":
                    out.append({"path": "/" + rel, "size": size, "system": sid, "game": parts[-3]})
                continue
            if exts is not None and not fn.lower().endswith(tuple(e.lower() for e in exts.get(sid) or [])):
                continue
            out.append({"path": "/" + rel, "size": size, "system": sid})
        return out

    def send(self, src, dest, size, progress=None):
        self.allow(dest)   # before the copy, so the scan that follows carries it to the device
        super().send(src, dest, size, progress)

    def send_tree(self, src, dest, size, progress=None):
        self.allow(dest)   # the folder and everything in it (Syncthing's patterns cover what's inside a folder too)
        super().send_tree(src, dest, size, progress)

    def _remote_needs(self, did):
        """What the device still has to download from this folder, by path (/ separators)."""
        out, page = set(), 1
        while True:
            r = self.st.get("/rest/db/remoteneed", folder=self.fid, device=did, page=page, perpage=2000) or {}
            files = [f.get("name", "") for k in ("files", "progress", "queued", "rest") for f in (r.get(k) or [])]
            out.update(n.replace("\\", "/") for n in files)
            if len(r.get("files") or []) < 2000:
                return out
            page += 1

    def _folder_delivered(self, rel, did, needs):
        """A game sent as a folder is on the device once Syncthing here knows every file in it and the device needs
        none of them -- and has announced at least one whole (not just started downloading it)."""
        local = [r for _, r in tree_files(self._local(rel))]
        if not local:
            return False
        known = {n.split("/", rel.count("/") + 1)[-1] for n, _ in self._tree() if n.startswith(rel + "/")}
        if any(r not in known for r in local) or any(n.startswith(rel + "/") for n in needs):
            return False
        info = self._file(f"{rel}/{local[0]}")
        return any(a.get("id") == did and not a.get("fromTemporary") for a in info.get("availability") or [])

    def _file(self, rel):
        try:
            return self.st.get("/rest/db/file", folder=self.fid, file=rel.strip("/")) or {}
        except (OSError, ValueError):
            return {}

    def tidy(self, busy=()):
        """The inbox holds nothing of its own for long. A game sent is let go once the device has it (ignored again,
        so the device keeps its own), and a line for a path gone from both sides is dropped. Then any file here that
        isn't let through is removed, but only once the hub's Syncthing itself reports it as ignored (or doesn't
        know it): that's what makes the removal unable to reach the device. `busy` = paths with jobs in flight.
        Returns (paths let go, files removed)."""
        if not self._tracked():
            return [], []
        cur = self._ignores()
        if not cur or cur[0] != INBOX_NOTE:
            return [], []
        busy = {b.strip("/") for b in busy}
        did = self.cfg.get("syncthing")
        let_go = []
        needs = None
        for rel in self._sent(cur):
            if rel in busy:
                continue
            if os.path.isdir(self._local(rel)):   # a game that's a whole folder (Wii U)
                if needs is None:
                    needs = self._remote_needs(did)
                if self._folder_delivered(rel, did, needs):
                    self.allow(rel, on=False)
                    let_go.append(rel)
                continue
            info = self._file(rel)
            g, lo = info.get("global") or {}, info.get("local") or {}
            # only once the device has announced the whole file: Syncthing also lists a device that has merely started
            # downloading it ("fromTemporary"), and letting go then cuts a big game off half way (it never arrives)
            on_device = any(a.get("id") == did and not a.get("fromTemporary") for a in info.get("availability") or [])
            # ... and of this copy: a game sent again after being removed still has the removal as the agreed version
            # (the device "has" that) until Syncthing here has scanned the new copy - letting go then loses the game
            here = os.path.getsize(self._local(rel)) if os.path.isfile(self._local(rel)) else -1
            if here >= 0 and on_device and lo.get("version") == g.get("version") and not g.get("deleted") and g.get("size") == here:
                self.allow(rel, on=False)
                let_go.append(rel)
            elif not os.path.exists(self._local(rel)) and (not g or g.get("deleted")):
                self.allow(rel, on=False)
                let_go.append(rel)
        cur = self._ignores()
        removed = []
        # a folder let through (a Wii U game on its way) or with a job in flight covers everything inside it
        kept = self._sent(cur) + list(busy)
        for root, dirs, files in os.walk(self.share):
            rel_dir = os.path.relpath(root, self.share).replace("\\", "/")
            # Syncthing's own files stay: .stignore IS the ignore list (removing it would let everything through again);
            # so does a folder game still being copied in (.rc-part)
            dirs[:] = [d for d in dirs if not d.startswith(".st") and not (rel_dir == "." and d == self.STEAM_BOX)
                       and not d.endswith(".rc-part")]
            for fn in files:
                rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
                if fn.startswith((".st", ".syncthing.", "~syncthing~")) or fn.endswith(".rc-part") or "!/" + rel in cur or rel in busy:
                    continue
                if any(rel.startswith(k + "/") for k in kept if k):
                    continue
                lo = self._file(rel).get("local") or {}
                if not lo or lo.get("ignored") or lo.get("invalid"):
                    try:
                        os.remove(os.path.join(root, fn))
                        removed.append(rel)
                    except OSError:
                        pass
        return let_go, removed

    def remove(self, path):
        """Take a game off the device. Syncthing only carries a deletion of something the hub had, so a game whose
        inbox copy was let go is first brought back ({"pending"} until it's here), then deleted while let through."""
        if not self._tracked():
            return super().remove(path)
        rel, local = path.strip("/"), self._local(path)
        if "!/" + rel not in self._ignores() or not self._arrived(rel, local):
            self.allow(path)
            return {"pending": True}
        os.remove(local)   # the scan that follows carries the deletion; tidy drops the line once both sides agree
        return {"ok": True}

    def _arrived(self, rel, local):
        """Has Syncthing brought the whole file to the hub?"""
        try:
            info = self.st.get("/rest/db/file", folder=self.fid, file=rel) or {}
        except (OSError, ValueError):
            return False
        g, lo = info.get("global") or {}, info.get("local") or {}
        return bool(g) and lo.get("version") == g.get("version") and not lo.get("invalid") and not lo.get("ignored") \
            and os.path.isfile(local) and os.path.getsize(local) == g.get("size", -1)

    def _partial(self, local):
        """How much of it Syncthing has so far (its temp file beside the final name)."""
        d, fn = os.path.split(local)
        try:
            return os.path.getsize(os.path.join(d, f".syncthing.{fn}.tmp"))
        except OSError:
            return 0

    def fetch(self, src, dest, progress=None):
        """Back a game up from the device: let it through, and {"pending"} until Syncthing has brought it all over;
        then it's copied to the library, ignored again and the inbox copy removed (ignored, so the device keeps its own)."""
        if not self._tracked():
            return super().fetch(src, dest, progress)
        local = self._local(src)
        if not self._arrived(src.strip("/"), local):
            self.allow(src)
            return {"pending": True, "have": self._partial(local)}
        copy_progress(local, dest, None, progress)
        self.allow(src, on=False)
        try:
            os.remove(local)
        except OSError:
            pass
        return {"ok": True}

    # Add to Steam on their PC, once they've run the Retro Cloud Steam setup there (pc/steam_helper.py): requests and
    # the art go into a hidden folder in the inbox, Syncthing carries them over, the helper's answers come back.
    STEAM_BOX = ".retrocloud-steam"

    def _box(self, *parts):
        return os.path.join(self.share, self.STEAM_BOX, *parts)

    def steam_status(self):
        """What the helper last reported ({systems, shortcuts, at, version}), or None if it never has."""
        try:
            with open(self._box("results", "status.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def steam_list(self, script=None):
        return (self.steam_status() or {}).get("shortcuts") or []

    def mark_device(self, did, name=None):
        """The note saying whose PC this ROMs folder is (and its name): the Steam setup reads it to know which PC it's on."""
        os.makedirs(self._box(), exist_ok=True)
        with open(self._box("device.json"), "w", encoding="utf-8") as f:
            json.dump({"device": did, "name": name or did}, f)

    def steam_request(self, files, req):
        """Hand a request to the helper: {name: local path} art files beside it, then the request itself (last, so it
        never arrives without its art)."""
        d = self._box("requests")
        os.makedirs(d, exist_ok=True)
        art = {}
        for kind, path in (files or {}).items():
            fn = f"{req['id']}-{kind}{os.path.splitext(path)[1].lower()}"
            shutil.copyfile(path, os.path.join(d, fn))
            art[kind] = fn
        p = os.path.join(d, req["id"] + ".json")
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(dict(req, art=art), f)
        os.replace(p + ".tmp", p)

    def steam_result(self, jid):
        """The helper's answer to a request (and it's tidied away), or None while it's still to come."""
        p = self._box("results", os.path.basename(jid) + ".json")
        try:
            with open(p, encoding="utf-8") as f:
                res = json.load(f)
        except (OSError, ValueError):
            return None
        os.remove(p)
        return res

    def steam_cancel(self, jid):
        """A request nobody picked up: take it (and its art) back."""
        d = self._box("requests")
        for fn in os.listdir(d) if os.path.isdir(d) else []:
            if fn == jid + ".json" or fn.startswith(jid + "-"):
                os.remove(os.path.join(d, fn))


def make_link(cfg, secrets, here, st=None):
    via = cfg.get("via")
    if via == "inbox":
        return InboxLink(cfg, st)
    if via == "ssh":
        return SshLink(cfg)
    if via == "samba":
        return SambaLink(cfg, secrets)
    if via == "adb":
        return AdbLink(cfg, here)
    return None

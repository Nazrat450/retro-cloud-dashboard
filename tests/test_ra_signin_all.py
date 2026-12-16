"""The toolbox's "Sign in all my emulators" (toolbox/Sign in all my emulators.bat) against stand-in emulator installs, in a
sandbox: the login of the one that's signed in goes into the others, in each one's own format (DuckStation's encrypted
token included, read back by the script itself), every changed file backed up first, an open emulator left alone, the
plan shown before anything changes, and the token never in what it says.

    python tests/test_ra_signin_all.py
"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAT = os.path.join(REPO, "toolbox", "Sign in all my emulators.bat")
CHECK = os.path.join(REPO, "toolbox", "RetroAchievements sign-in check.bat")
ROOT = tempfile.mkdtemp(prefix="rc-ra-all-")
TOKEN = "AbCdEf0123456789XyZ"
GUID = "6d1c3f1e-1111-2222-3333-444455556666"
fails = 0
POSTED = []
HUBPOSTS = []


class FakeLogin(http.server.BaseHTTPRequestHandler):   # RetroAchievements' sign-in (dorequest.php login2)
    def log_message(self, *a):
        pass

    def answer(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):   # Retro Cloud: a one-time code for the kept emulator login
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if q.get("code") == ["GOOD-CODE"]:
            return self.answer(200, {"linked": True, "user": "dave", "token": "DaveToken1234567", "hardcore": False, "device": "PC2", "report": "RepKey123"})
        if self.path.startswith("/api/ra/check-script"):
            body = b"@echo off\r\n##PS##\r\n'checked'\r\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        return self.answer(400, {"error": "That code isn't right, or it was used or has run out."})

    def do_POST(self):
        if self.path.startswith("/api/ra/code-status"):   # the script reporting back (never the login)
            HUBPOSTS.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))))
            return self.answer(200, {"ok": True})
        f = urllib.parse.parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
        POSTED.append(f)
        ok = f.get("r") == ["login2"] and f.get("u") == ["carol"] and f.get("p") == ["right password"]
        body = json.dumps({"Success": True, "User": "carol", "Token": "CarolToken123456"} if ok else
                          {"Success": False, "Error": "Invalid User/Password combination. Please try again"}).encode()
        self.send_response(200 if ok else 401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeLogin)
threading.Thread(target=srv.serve_forever, daemon=True).start()
CONNECT = f"http://127.0.0.1:{srv.server_address[1]}/dorequest.php"


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        fails += 1


def put(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return path


def read(path):
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


def setup(root):
    emu, docs, appdata = (os.path.join(root, x) for x in ("emus", "docs", "appdata"))
    # RetroArch, portable: signed in (the login to copy)
    put(os.path.join(emu, "RetroArch", "retroarch.exe"))
    put(os.path.join(emu, "RetroArch", "retroarch.cfg"), f'video_fullscreen = "true"\ncheevos_enable = "true"\ncheevos_username = "alice"\ncheevos_token = "{TOKEN}"\ncheevos_hardcore_mode_enable = "true"\n')
    # DuckStation, installed (its settings in Documents, encrypted with this PC's MachineGuid): never signed in
    put(os.path.join(emu, "DuckStation", "duckstation-qt-x64-ReleaseLTCG.exe"))
    put(os.path.join(docs, "DuckStation", "settings.ini"), "[Main]\nSettingsVersion = 3\n\n[Cheevos]\nEnabled = false\nChallengeMode = true\n")
    # DuckStation, portable (no MachineGuid in its key)
    put(os.path.join(emu, "DuckPortable", "duckstation-qt-x64-ReleaseLTCG.exe"))
    put(os.path.join(emu, "DuckPortable", "portable.txt"))
    put(os.path.join(emu, "DuckPortable", "settings.ini"), "[Main]\nSettingsVersion = 3\n")
    # PCSX2, portable: never signed in, no secrets.ini yet
    put(os.path.join(emu, "PCSX2", "pcsx2-qt.exe"))
    put(os.path.join(emu, "PCSX2", "portable.ini"))
    put(os.path.join(emu, "PCSX2", "inis", "PCSX2.ini"), "[UI]\nTheme = darkfusion\n")
    # Dolphin, installed: its user folder exists, RetroAchievements.ini doesn't yet
    put(os.path.join(emu, "Dolphin", "Dolphin.exe"))
    os.makedirs(os.path.join(appdata, "Dolphin Emulator", "Config"))
    # PPSSPP, portable
    put(os.path.join(emu, "PPSSPP", "PPSSPPWindows64.exe"))
    put(os.path.join(emu, "PPSSPP", "memstick", "PSP", "SYSTEM", "ppsspp.ini"), "[General]\nLanguage = en_US\n")
    # an emulator never opened (no settings at all): left alone
    put(os.path.join(emu, "PCSX2b", "pcsx2-qt.exe"))
    return emu, docs, appdata


def run(root, **extra):
    emu, docs, appdata = (os.path.join(root, x) for x in ("emus", "docs", "appdata"))
    out = os.path.join(root, "results.json")
    env = dict(os.environ, RC_RA_TEST="1", RC_RA_ROOTS=emu, RC_RA_DOCS=docs, RC_RA_APPDATA=appdata, LOCALAPPDATA=os.path.join(root, "local"),
               RC_RA_MACHINEGUID=GUID, RC_RA_OUT=out)
    env.pop("RC_RA_YES", None)
    env.pop("RC_RA_RUNNING", None)
    env.update(extra)
    p = subprocess.run(["cmd", "/c", BAT], env=env, capture_output=True, text=True, timeout=180)
    rows = json.load(open(out, encoding="utf-8-sig")) if os.path.exists(out) else []
    if os.path.exists(out):
        os.remove(out)
    return p.stdout + p.stderr, rows


emu, docs, appdata = setup(ROOT)
text, rows = run(ROOT)
print(text)
check("first the plan: nothing changes without a yes", "Nothing changed." in text and "cheevos_token" not in read(os.path.join(docs, "DuckStation", "settings.ini"))
      and "will be signed in as alice" in text)
text, rows = run(ROOT, RC_RA_YES="1", RC_RA_RUNNING="PPSSPP")
print(text)
res = {(r["Emulator"], os.path.basename(os.path.dirname(r["Exe"]))): r["Result"] for r in rows}
check("RetroArch (the source): already signed in", res[("RetroArch", "RetroArch")] == "already signed in")
check("the others signed in", all(res[k] == "signed in" for k in (("DuckStation", "DuckStation"), ("DuckStation", "DuckPortable"), ("PCSX2", "PCSX2"), ("Dolphin", "Dolphin"))))
check("an open emulator is left alone", res[("PPSSPP", "PPSSPP")] == "open" and "alice" not in read(os.path.join(emu, "PPSSPP", "memstick", "PSP", "SYSTEM", "ppsspp.ini")))
check("one never opened: left alone", res[("PCSX2", "PCSX2b")] == "not opened yet")
ds = read(os.path.join(docs, "DuckStation", "settings.ini"))
check("DuckStation: username, an encrypted token (not the plain one), enabled, hardcore as it was", "Username = alice" in ds and "Token = " in ds and TOKEN not in ds
      and "Enabled = true" in ds and "ChallengeMode = true" in ds and "LoginTimestamp = " in ds and "SettingsVersion = 3" in ds)
pc = read(os.path.join(emu, "PCSX2", "inis", "PCSX2.ini"))
check("PCSX2: login in PCSX2.ini and the token in secrets.ini", "Username = alice" in pc and "Enabled = true" in pc and "Theme = darkfusion" in pc
      and f"Token = {TOKEN}" in read(os.path.join(emu, "PCSX2", "inis", "secrets.ini")))
dol = read(os.path.join(appdata, "Dolphin Emulator", "Config", "RetroAchievements.ini"))
check("Dolphin: RetroAchievements.ini made with the login", "[Achievements]" in dol and "Username = alice" in dol and f"ApiToken = {TOKEN}" in dol and "Enabled = True" in dol)
check("every changed file was backed up first", any(f.startswith("settings.ini.before-ra-") for f in os.listdir(os.path.join(docs, "DuckStation")))
      and any(f.startswith("PCSX2.ini.before-ra-") for f in os.listdir(os.path.join(emu, "PCSX2", "inis"))))
check("the token is never in what it says", TOKEN not in text and all(TOKEN not in json.dumps(r) for r in rows))
text, rows = run(ROOT, RC_RA_YES="1")
print(text)
res = {(r["Emulator"], os.path.basename(os.path.dirname(r["Exe"]))): r["Result"] for r in rows}
check("run again: each one reads its new login back (DuckStation's encrypted token decrypts to the same login)",
      all(res[k] == "already signed in" for k in (("DuckStation", "DuckStation"), ("DuckStation", "DuckPortable"), ("PCSX2", "PCSX2"), ("Dolphin", "Dolphin"))))
check("... and the one that was open gets it now: PPSSPP's token file", res[("PPSSPP", "PPSSPP")] == "signed in"
      and read(os.path.join(emu, "PPSSPP", "memstick", "PSP", "SYSTEM", "ppsspp_retroachievements.dat")) == TOKEN)
text, rows = run(ROOT, RC_RA_YES="1", RC_RA_MACHINEGUID="00000000-0000-0000-0000-000000000000")
res = {(r["Emulator"], os.path.basename(os.path.dirname(r["Exe"]))): r["Result"] for r in rows}
check("DuckStation's token is tied to the PC (another MachineGuid can't read it), a portable one isn't",
      res[("DuckStation", "DuckStation")] == "signed in" and res[("DuckStation", "DuckPortable")] == "already signed in")
envc = dict(os.environ, RC_RA_TEST="1", RC_RA_ROOTS=emu, RC_RA_DOCS=docs, RC_RA_APPDATA=appdata, RC_RA_OUT="")
ctext = subprocess.run(["cmd", "/c", CHECK], env=envc, capture_output=True, text=True, timeout=180).stdout
check("the sign-in check sees newer PCSX2's token in secrets.ini", "OK   PCSX2: signed in as alice" in ctext)

# two accounts: the one asked for wins; none signed in: says how to start
two = tempfile.mkdtemp(prefix="rc-ra-two-")
setup(two)
put(os.path.join(two, "appdata", "Dolphin Emulator", "Config", "RetroAchievements.ini"), "[Achievements]\nEnabled = True\nUsername = bob\nApiToken = BobToken12345678\n")
text, rows = run(two, RC_RA_YES="1", RC_RA_USER="bob")
check("signed in to two accounts: says so, and uses the one picked", "different RetroAchievements accounts" in text and "Signed in as bob in Dolphin" in text
      and "Username = bob" in read(os.path.join(two, "emus", "PCSX2", "inis", "PCSX2.ini")))
none = tempfile.mkdtemp(prefix="rc-ra-none-")
setup(none)
put(os.path.join(none, "emus", "RetroArch", "retroarch.cfg"), 'cheevos_username = "alice"\ncheevos_token = ""\n')
text, rows = run(none, RC_RA_YES="1")
check("nobody signed in and no sign-in typed: nothing changed, and how else to start", "Sign in once here" in text and "Nothing changed." in text
      and all(r["Result"] == "nothing to copy" for r in rows))
text, rows = run(none, RC_RA_YES="1", RC_RA_TEST_USER="carol", RC_RA_TEST_PASS="wrong", RC_RA_CONNECT=CONNECT)
check("a wrong password: RetroAchievements' words, nothing changed", "didn't accept that: Invalid User/Password" in text and "Nothing changed." in text)
text, rows = run(none, RC_RA_YES="1", RC_RA_TEST_USER="carol", RC_RA_TEST_PASS="right password", RC_RA_CONNECT=CONNECT)
print(text)
check("signed in once (like EmuDeck): every emulator gets the login", "Signed in as carol in RetroAchievements: that login goes to every emulator." in text
      and "Username = carol" in read(os.path.join(none, "emus", "PCSX2", "inis", "PCSX2.ini")) and 'cheevos_token = "CarolToken123456"' in read(os.path.join(none, "emus", "RetroArch", "retroarch.cfg")))
check("the password went only to RetroAchievements' sign-in, and is never shown or kept", POSTED[-1]["p"] == ["right password"] and "right password" not in text
      and not any("right password" in open(os.path.join(d, f), encoding="utf-8", errors="ignore").read() for d, _, fs in os.walk(none) for f in fs)
      and "CarolToken123456" not in text)
HUB = f"http://127.0.0.1:{srv.server_address[1]}"
code = tempfile.mkdtemp(prefix="rc-ra-code-")
setup(code)
text, rows = run(code, RC_RA_YES="1", RC_RA_CODE="WRONG", RC_HUB=HUB)
check("a wrong code: Retro Cloud's words, then the usual way", "That code didn't work: That code isn't right" in text and "Signed in as alice in RetroArch" in text)
text, rows = run(code, RC_RA_YES="1", RC_RA_CODE="GOOD-CODE", RC_HUB=HUB)
print(text)
ra_cfg = read(os.path.join(code, "emus", "RetroArch", "retroarch.cfg"))
check("a code from the dashboard instead of a password: every emulator gets the kept login", "Signed in as dave in Retro Cloud: that login goes to every emulator." in text
      and 'cheevos_token = "DaveToken1234567"' in ra_cfg and "Username = dave" in read(os.path.join(code, "emus", "PCSX2", "inis", "PCSX2.ini")))
check("... and the hardcore choice from Your account, in every emulator", "Hardcore mode: off in every emulator" in text and 'cheevos_hardcore_mode_enable = "false"' in ra_cfg
      and "ChallengeMode = false" in read(os.path.join(code, "docs", "DuckStation", "settings.ini"))
      and "HardcoreEnabled = False" in read(os.path.join(code, "appdata", "Dolphin Emulator", "Config", "RetroAchievements.ini"))
      and "AchievementsChallengeMode = False" in read(os.path.join(code, "emus", "PPSSPP", "memstick", "PSP", "SYSTEM", "ppsspp.ini")))
check("... it told the dashboard which emulators are signed in, without the login", HUBPOSTS and HUBPOSTS[-1][1]["code"] == "GOOD-CODE"
      and HUBPOSTS[-1][0].get("X-RetroCloud") == "1" and {r["name"] for r in HUBPOSTS[-1][1]["emulators"]} >= {"RetroArch", "PCSX2"}
      and "DaveToken1234567" not in json.dumps(HUBPOSTS[-1][1]) and "DaveToken1234567" not in text)
rep = os.path.join(code, "local", "RetroCloud", "ra-report.json")
check("signed in by code: the PC keeps a key for its card (not the login)", os.path.exists(rep) and json.load(open(rep, encoding="utf-8-sig")) == {"hub": HUB, "device": "PC2", "key": "RepKey123"}
      and "DaveToken1234567" not in open(rep, encoding="utf-8-sig").read() and "run the RetroAchievements sign-in check" in text)
text, rows = run(code, RC_RA_YES="1", RC_RA_CODE="GOOD-CODE", RC_HUB=HUB, RC_RA_TASK="1")
chk = os.path.join(code, "local", "RetroCloud", "RetroAchievements sign-in check.bat")
check("... and, if you say yes, the check quietly at Windows sign-in (the check fetched from Retro Cloud)", "Would add the sign-in task" in text
      and os.path.exists(chk) and "##PS##" in open(chk, encoding="utf-8").read())
n = len(HUBPOSTS)
text, rows = run(code, RC_RA_YES="1", RC_RA_CODE="GOOD-CODE", RC_HUB=HUB)
check("run again with the same choice: everything already signed in", "Nothing to do" in text and all(r["Result"] in ("already signed in", "not opened yet") for r in rows)
      and len(HUBPOSTS) == n + 1)
job = put(os.path.join(code, "job.json"), json.dumps({"user": "erin", "token": "ErinToken12345678", "hardcore": True}))
text, rows = run(code, RC_RA_JOB=job)
check("from the hub (a job file): no questions, signed in, hardcore on", "Signed in as erin in Retro Cloud" in text and not os.path.exists(job)
      and 'cheevos_hardcore_mode_enable = "true"' in read(os.path.join(code, "emus", "RetroArch", "retroarch.cfg")) and any(r["Result"] == "signed in" for r in rows)
      and "ErinToken12345678" not in text)
empty = tempfile.mkdtemp(prefix="rc-ra-empty-")
os.makedirs(os.path.join(empty, "emus"))
text, rows = run(empty)
check("no emulators: says so", "No RetroArch, DuckStation, PCSX2, Dolphin or PPSSPP found" in text)
for d in (ROOT, two, none, empty, code):
    shutil.rmtree(d, ignore_errors=True)
print(f"\nRESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

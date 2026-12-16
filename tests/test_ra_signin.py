"""The toolbox's RetroAchievements sign-in check (toolbox/RetroAchievements sign-in check.bat) against stand-in emulator
installs, in a sandbox: who's signed in, achievements and hardcore on or off, how to sign in the rest; never a login token
in what it says, and nothing changed.

    python tests/test_ra_signin.py
"""
import hashlib
import json
import os
import subprocess
import sys
import http.server
import tempfile
import threading

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAT = os.path.join(REPO, "toolbox", "RetroAchievements sign-in check.bat")
ROOT = tempfile.mkdtemp(prefix="rc-ra-signin-")
EMU, DOCS, APPDATA, LOCAL = (os.path.join(ROOT, x) for x in ("emus", "docs", "appdata", "local"))
TOKEN = "SECRET-TOKEN-0123456789"
fails = 0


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


def digest():
    out = {}
    for d, _, fs in os.walk(ROOT):
        for f in fs:
            if not f.endswith(".json"):
                p = os.path.join(d, f)
                out[p] = hashlib.md5(open(p, "rb").read()).hexdigest()
    return out


# RetroArch, portable: signed in, hardcore on
put(os.path.join(EMU, "RetroArch", "retroarch.exe"))
put(os.path.join(EMU, "RetroArch", "retroarch.cfg"), f'cheevos_enable = "true"\ncheevos_username = "alice"\ncheevos_token = "{TOKEN}"\ncheevos_hardcore_mode_enable = "true"\n')
# DuckStation, portable: never signed in
put(os.path.join(EMU, "DuckStation", "duckstation-qt-x64-ReleaseLTCG.exe"))
put(os.path.join(EMU, "DuckStation", "portable.txt"))
put(os.path.join(EMU, "DuckStation", "settings.ini"), "[Cheevos]\nEnabled = true\nUsername = \nToken = \n")
# PCSX2, portable: signed in but achievements switched off
put(os.path.join(EMU, "PCSX2", "pcsx2-qt.exe"))
put(os.path.join(EMU, "PCSX2", "portable.ini"))
put(os.path.join(EMU, "PCSX2", "inis", "PCSX2.ini"), f"[Achievements]\nEnabled = false\nUsername = alice\nToken = {TOKEN}\nChallengeMode = false\n")
# Dolphin, installed: its settings in AppData, signed in, hardcore off
put(os.path.join(EMU, "Dolphin", "Dolphin.exe"))
put(os.path.join(APPDATA, "Dolphin Emulator", "Config", "RetroAchievements.ini"), f"[Achievements]\nEnabled = True\nUsername = alice\nApiToken = {TOKEN}\nHardcoreEnabled = False\n")
# PPSSPP: never opened (no settings yet)
put(os.path.join(EMU, "Dolphin2", "portable.txt"))
put(os.path.join(EMU, "Dolphin2", "Dolphin.exe"))
put(os.path.join(EMU, "Dolphin2", "User", "Config", "RetroAchievements.ini"), "[Achievements]\nEnabled = True\nUsername = bob\nApiToken = \n")
put(os.path.join(EMU, "PPSSPP", "PPSSPPWindows64.exe"))

before = digest()
out_file = os.path.join(ROOT, "results.json")
env = dict(os.environ, RC_RA_TEST="1", RC_RA_ROOTS=EMU, RC_RA_DOCS=DOCS, RC_RA_APPDATA=APPDATA, LOCALAPPDATA=LOCAL, RC_RA_OUT=out_file)
p = subprocess.run(["cmd", "/c", BAT], env=env, capture_output=True, text=True, timeout=120)
text = p.stdout + p.stderr
print(text)
rows = json.load(open(out_file, encoding="utf-8-sig"))
res = {r["Emulator"]: r for r in rows if "Dolphin2" not in (r["Settings"] or "")}
d2 = next(r for r in rows if "Dolphin2" in (r["Settings"] or ""))
check("a portable Dolphin that was signed out: says who it remembers, and to log in again", d2["State"] == "signed out" and d2["User"] == "bob"
      and "signed out (it remembers bob" in text)
check("every emulator found", set(res) == {"RetroArch", "DuckStation", "PCSX2", "Dolphin", "PPSSPP"})
check("RetroArch: signed in as alice, hardcore on", res["RetroArch"]["State"] == "signed in" and res["RetroArch"]["User"] == "alice" and res["RetroArch"]["Hardcore"])
check("DuckStation: not signed in, with how to", res["DuckStation"]["State"] == "not signed in" and "Login" in res["DuckStation"]["How"])
check("PCSX2: signed in but achievements off", res["PCSX2"]["State"] == "signed in, achievements off")
check("Dolphin (installed, settings in AppData): signed in, hardcore off", res["Dolphin"]["State"] == "signed in" and not res["Dolphin"]["Hardcore"])
check("PPSSPP never opened: no settings yet", res["PPSSPP"]["State"] == "no settings yet")
check("it says it plainly", "OK   RetroArch: signed in as alice (hardcore on)" in text and "--   DuckStation: not signed in." in text
      and "but achievements are switched off" in text and "PPSSPP: hasn't been opened yet" in text)
check("a login token is never shown", TOKEN not in text and TOKEN not in open(out_file, encoding="utf-8-sig").read())
check("nothing was changed", digest() == before)
empty = os.path.join(ROOT, "nothing")
os.makedirs(empty)
p2 = subprocess.run(["cmd", "/c", BAT], env=dict(env, RC_RA_ROOTS=empty, RC_RA_OUT=""), capture_output=True, text=True, timeout=120)
check("no emulators: says so", "No RetroArch, DuckStation, PCSX2, Dolphin or PPSSPP found" in p2.stdout)
GOT = []


class FakeHub(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        GOT.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


hub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHub)
threading.Thread(target=hub.serve_forever, daemon=True).start()
put(os.path.join(LOCAL, "RetroCloud", "ra-report.json"), json.dumps({"hub": f"http://127.0.0.1:{hub.server_address[1]}/", "device": "PC2-AAA", "key": "k3y"}))
p3 = subprocess.run(["cmd", "/c", BAT], env=dict(env, RC_RA_OUT=""), capture_output=True, text=True, timeout=120)
print(p3.stdout)
sent = GOT[-1] if GOT else ("", {}, {})
check("a PC signed in by code: the check tells the dashboard (with its key), never a login", sent[0] == "/api/ra/check-status" and sent[2]["device"] == "PC2-AAA"
      and sent[2]["key"] == "k3y" and sent[1].get("X-RetroCloud") == "1" and {r["name"] for r in sent[2]["emulators"]} >= {"RetroArch", "Dolphin"}
      and TOKEN not in json.dumps(sent[2]) and "card on the dashboard is up to date" in p3.stdout)
check("... and still changed nothing", digest() == before)
print(f"\nRESULT: {fails} failure(s)")
sys.exit(1 if fails else 0)

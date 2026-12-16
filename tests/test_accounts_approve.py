"""Signing in with another device, in a sandbox: a new device asks with just an email and shows a 4-digit code, the
person approves it where they're already signed in, and the new device's next look signs it in, once. Unknown emails
and locked accounts get a request that looks the same but can never be approved; only the account's own person can
answer (not even the admin for someone else); the code must match; requests end after 5 minutes; limits per email and
per address; everything in the history. Then the same over the web, through the home address and the Funnel door.

    python tests/test_accounts_approve.py
"""
import http.client
import json
import urllib.parse
import time
import os
import re
import shutil
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = tempfile.mkdtemp(prefix="rc-approve-test-")
sys.path.insert(0, HERE)
import _sandbox   # noqa: E402
server = _sandbox.load_server(ROOT)
accounts = server.accounts
accounts.SLOW = 0   # no waiting between wrong tries in a test

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except Exception as e:
        return str(e) or type(e).__name__
    return ""   # no error: "" so a check on its words simply fails


A = server.ACCOUNTS
PHONE = "Mozilla/5.0 (Linux; Android 14) Chrome/130 Mobile"
HANDHELD = "Mozilla/5.0 (Linux; Android 13; Retroid Pocket 5) SamsungBrowser/25 Chrome/121"
A.create("Casey", "casey@example.com", "Temp123", role="admin")
A.create("Riley", "riley@example.com", "Temp456")
A.create("Sam", "sam@example.com", "Temp789")
for uid in ("casey", "riley", "sam"):
    A._update(uid, mustChange=False)


def kinds(n=1):
    return [h["kind"] for h in A.history(n)]


print("Asking")
real = A.ask("Casey@Example.com ", "10.0.0.20", HANDHELD)
ghost = A.ask("nobody@example.com", "10.0.0.21", HANDHELD)
check("a request answers with its id, a 4-digit code and how long it lasts", set(real) == {"ask", "code", "expires"}
      and re.fullmatch(r"\d{4}", real["code"]) and real["expires"] == 300)
check("  its id is long, random and safe in an address (at least 128 bits)", re.fullmatch(r"[A-Za-z0-9_-]{32,}", real["ask"])
      and A.ask("casey@example.com", "10.0.0.22")["ask"] != real["ask"])
check("an unknown email gets the very same kind of answer (nobody learns who has an account)",
      set(ghost) == set(real) and re.fullmatch(r"\d{4}", ghost["code"]) and len(ghost["ask"]) == len(real["ask"]))
check("  and it just waits, like a real one", A.ask_state(ghost["ask"], "10.0.0.21")[0] == "waiting")
check("  the history notes it as a problem", A.history(3)[1]["bad"] and "isn't an account" in A.history(3)[1]["text"])
check("the real one is in the history, with the device asking", "Casey asked to sign in on Samsung Internet on Android" in A.history(3)[2]["text"]
      and A.history(3)[2]["kind"] == "signin-ask")
check("no email, no request", "email" in raises(A.ask, "", "10.0.0.20") and "email" in raises(A.ask, "not an email", "10.0.0.20"))

print("Who sees it, and who can answer")
mine = A.asks_for("casey")
check("the person sees their waiting requests: the device, where from, when, and the code",
      [a["id"] for a in mine][:1] == [real["ask"]] and mine[0]["device"] == "Samsung Internet on Android"
      and mine[0]["ip"] == "10.0.0.20" and mine[0]["code"] == real["code"] and mine[0]["at"] > 0)
check("  nobody else does, and nobody ever sees one made with an unknown email",
      A.asks_for("riley") == [] and all(a["id"] != ghost["ask"] for u in ("casey", "riley", "sam") for a in A.asks_for(u)))
check("nobody can approve a request made with an unknown email, even with its code",
      all("ended" in raises(A.approve_ask, ghost["ask"], ghost["code"], u) for u in ("casey", "riley", "sam", None))
      and A.ask_state(ghost["ask"], "10.0.0.21")[0] == "waiting")
rly = A.ask("riley@example.com", "10.0.0.30", HANDHELD)
check("someone else can't approve your request, not even the admin",
      "ended" in raises(A.approve_ask, rly["ask"], rly["code"], "casey") and "ended" in raises(A.approve_ask, real["ask"], real["code"], "riley")
      and "ended" in raises(A.deny_ask, rly["ask"], "casey") and A.ask_state(rly["ask"], "x")[0] == "waiting")
check("  nor anything made up", "ended" in raises(A.approve_ask, "made-up", "1234", "casey") and "ended" in raises(A.approve_ask, None, None, "casey"))
wrong = "0000" if real["code"] != "0000" else "1111"
check("the wrong code is refused, and the request keeps waiting", "doesn't match" in raises(A.approve_ask, real["ask"], wrong, "casey", PHONE)
      and A.ask_state(real["ask"], "10.0.0.20")[0] == "waiting" and A.history(1)[0]["kind"] == "signin-denied")
raises(A.approve_ask, real["ask"], "", "casey")
check("  3 wrong codes and it's turned down", "turned down" in raises(A.approve_ask, real["ask"], wrong, "casey")
      and A.ask_state(real["ask"], "10.0.0.20")[0] == "denied" and "ended" in raises(A.approve_ask, real["ask"], real["code"], "casey"))

print("Approving: signed in once")
r1 = A.ask("casey@example.com", "10.0.0.40", HANDHELD, remember=True)
check("approving with the code that's on the new device works", A.approve_ask(r1["ask"], r1["code"], "casey", PHONE, ip="10.0.0.2"))
check("  and is in the history, with both devices", "Casey approved a sign-in on Samsung Internet on Android from Chrome on Android" in A.history(1)[0]["text"]
      and kinds() == ["signin-approved"])
check("  it can't be answered twice", "ended" in raises(A.approve_ask, r1["ask"], r1["code"], "casey") and "ended" in raises(A.deny_ask, r1["ask"], "casey"))
state, tok, u, rem = A.ask_state(r1["ask"], "10.0.0.41", HANDHELD)
check("the new device's next look signs it in: an ordinary session for that person", state == "approved" and tok and u["id"] == "casey"
      and A.session(tok)["id"] == "casey" and tok not in open(A.sessions_file).read())
check("  Remember me, ticked on the new device, carries over", rem is True and A._sessions[A._key(tok)]["remember"] is True
      and A._sessions[A._key(tok)]["ip"] == "10.0.0.41" and A.get("casey")["lastAgent"] == HANDHELD)
check("  the history says it was signed in by approval", A.history(1)[0]["kind"] == "signin"
      and "Casey signed in by approval from Chrome on Android · Samsung Internet on Android" == A.history(1)[0]["text"])
check("  only once: looking again gets nothing", A.ask_state(r1["ask"], "10.0.0.41") == ("expired", None, None, False))
check("  and it no longer shows as waiting", all(a["id"] != r1["ask"] for a in A.asks_for("casey")))

print("Turning down, cancelling, running out")
r2 = A.ask("casey@example.com", "10.0.0.50", HANDHELD)
check("turning one down tells the new device so", A.deny_ask(r2["ask"], "casey", PHONE) and A.ask_state(r2["ask"], "x")[:2] == ("denied", None)
      and kinds() == ["signin-denied"] and A.history(1)[0]["bad"] and "turned down" in A.history(1)[0]["text"])
check("  and it can't be approved after", "ended" in raises(A.approve_ask, r2["ask"], r2["code"], "casey"))
r3 = A.ask("casey@example.com", "10.0.0.51", HANDHELD)
check("the new device's Cancel takes it off the person's dashboard", A.cancel_ask(r3["ask"]) and all(a["id"] != r3["ask"] for a in A.asks_for("casey"))
      and not A.cancel_ask(r3["ask"]) and "cancelled" in A.history(1)[0]["text"])
r4 = A.ask("casey@example.com", "10.0.0.52", HANDHELD)
r5 = A.ask("casey@example.com", "10.0.0.53", HANDHELD)
A.approve_ask(r5["ask"], r5["code"], "casey", PHONE)
A.asks[r4["ask"]]["created"] -= accounts.ASK_LIFE + 1
check("after 5 minutes a request ends: it can't be approved and the new device is told", "ended" in raises(A.approve_ask, r4["ask"], r4["code"], "casey")
      and A.ask_state(r4["ask"], "x")[0] == "expired")
check("  the history says it ran out unanswered", any(h["kind"] == "signin-ask-expired" and "unanswered" in h["text"] for h in A.history(3)))
A.asks[r5["ask"]]["created"] -= accounts.ASK_LIFE + 1
check("  an approved one the device never collected ends too", A.ask_state(r5["ask"], "x")[0] == "expired"
      and "before the device collected it" in A.history(1)[0]["text"])
A.asks[ghost["ask"]]["created"] -= accounts.ASK_LIFE + 1
n_before = len(A.history(500))
A.asks_for("casey")
check("  ones made with unknown emails just go, without filling the history", ghost["ask"] not in A.asks and len(A.history(500)) == n_before)

print("Limits")
A.asks.clear()
A.fails.clear()
for i in range(accounts.ASK_OPEN):
    A.ask("riley@example.com", f"10.1.0.{i}", HANDHELD)
too_many = raises(A.ask, "riley@example.com", "10.1.0.9", HANDHELD)
check("3 waiting for one email at most", "already 3" in too_many)
for i in range(accounts.ASK_OPEN):
    A.ask("ghost@example.com", f"10.2.0.{i}", HANDHELD)
check("  the same words for an email that isn't an account", raises(A.ask, "ghost@example.com", "10.2.0.9", HANDHELD) == too_many)
for a in A.asks_for("riley")[:1]:
    A.deny_ask(a["id"], "riley")
check("  answering one makes room", A.ask("riley@example.com", "10.1.0.9", HANDHELD))
A.asks.clear()
for i in range(accounts.ASK_PER_IP):
    A.ask(f"someone{i}@example.com", "10.3.0.1", HANDHELD)
check("one address can't keep asking: 6 in 15 minutes", "Too many sign-in requests" in raises(A.ask, "sam@example.com", "10.3.0.1")
      and A.ask("sam@example.com", "10.3.0.2"))
check("  and those don't count as wrong passwords", A.paused("sam@example.com", "10.3.0.1") == 0)
A.asks.clear()
A.fails.clear()
for i in range(accounts.MAX_FAILS):
    raises(A.sign_in, "sam@example.com", "wrong", f"10.4.0.{i}")
check("an account paused by wrong passwords can't be signed in this way either", "paused" in raises(A.ask, "sam@example.com", "10.4.0.99"))
for i in range(accounts.MAX_FAILS):
    raises(A.sign_in, f"g{i}@example.com", "wrong", "10.5.0.1")
check("  nor from a paused address", "paused" in raises(A.ask, "riley@example.com", "10.5.0.1"))
A.fails.clear()
A.set_locked("sam", True, by="casey")
lk = A.ask("sam@example.com", "10.6.0.1", HANDHELD)
check("a locked account gets a request that looks the same, but nobody can approve it",
      set(lk) == set(real) and A.asks_for("sam") == [] and "ended" in raises(A.approve_ask, lk["ask"], lk["code"], "sam")
      and A.history(1)[0]["bad"] and "locked" in A.history(1)[0]["text"])
A.set_locked("sam", False)
sk = A.ask("sam@example.com", "10.6.0.2", HANDHELD)
A.approve_ask(sk["ask"], sk["code"], "sam")
A.set_locked("sam", True, by="casey")
check("  locked after it was approved: the new device still isn't signed in", A.ask_state(sk["ask"], "10.6.0.2")[:2] == ("denied", None)
      and A.history(1)[0]["kind"] == "signin-failed")
A.set_locked("sam", False)

# ---------------------------------------------------------------- over the web
print("Over the web")
server.CFG.base["bridges"] = []
server.CFG.base["public"] = {}
A.asks.clear()
A.fails.clear()
lan = server.ExclusiveServer(("127.0.0.1", 0), server.Handler)
pub = server.ExclusiveServer(("127.0.0.1", 0), server.Handler)
pub.public = True
for srv in (lan, pub):
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def web(method, path, body=None, cookie=None, door=lan, headers=None, page=True):
    c = http.client.HTTPConnection("127.0.0.1", door.server_address[1], timeout=30)
    h = {"Host": "retrocloud.tail1234.ts.net" if door is pub else "192.168.50.10:8790", "User-Agent": HANDHELD}
    if method == "POST" or page:
        h["X-RetroCloud"] = "1"   # what the page's own fetches send
    if method == "POST":
        h["Content-Type"] = "application/json"
    if cookie:
        h["Cookie"] = cookie
    h.update(headers or {})
    c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = c.getresponse()
    b = r.read()
    try:
        b = json.loads(b)
    except ValueError:
        pass
    return r.status, b, r


mtok, _ = A.sign_in("casey@example.com", "Temp123", "127.0.0.1", PHONE)
dtok, _ = A.sign_in("riley@example.com", "Temp456", "127.0.0.1", PHONE)
mc, dc = f"{server.SESSION_COOKIE}={mtok}", f"{server.SESSION_COOKIE}={dtok}"
st, page, _ = web("GET", "/login")
check("the sign-in page offers signing in with another device", st == 200 and b"Sign in with another device" in page and b"/api/login/ask" in page)
st, j, _ = web("POST", "/api/login/ask", {"email": "casey@example.com"})
st2, j2, _ = web("POST", "/api/login/ask", {"email": "who@example.com"})
check("asking needs no session, and an unknown email gets the same answer", st == 200 and st2 == 200 and set(j) == set(j2) == {"ok", "ask", "code", "expires"})
check("  asking without the page's header is refused", web("POST", "/api/login/ask", {"email": "casey@example.com"}, headers={"X-RetroCloud": ""})[0] == 403)
check("  a big or broken request is refused before it's read", web("POST", "/api/login/ask", "x" * 5000)[0] == 400 and web("POST", "/api/login/ask", [1])[0] == 400)
check("  and a refused one says why", web("POST", "/api/login/ask", {"email": ""})[1]["error"] == "Type your email address.")
st, w, r = web("GET", "/api/login/ask?id=" + j["ask"])
check("the new device's look says it's waiting, and signs nobody in", st == 200 and w == {"state": "waiting"} and r.getheader("Set-Cookie") is None)
check("  looking needs the page's header too, so another site can't sign your browser in to its account",
      web("GET", "/api/login/ask?id=" + j["ask"], page=False)[0] == 403)
check("  an unknown request has simply ended", web("GET", "/api/login/ask?id=nope")[1] == {"state": "expired"} and web("GET", "/api/login/ask")[1] == {"state": "expired"})
check("the waiting list needs a session", web("GET", "/api/login/asks")[0] == 401 and web("POST", "/api/login/asks/approve", {"id": j["ask"]})[0] == 401)
st, lst, _ = web("GET", "/api/login/asks", cookie=mc)
check("  the person sees their own request with its code", st == 200 and [a["id"] for a in lst["asks"]] == [j["ask"]]
      and lst["asks"][0]["code"] == j["code"] and lst["asks"][0]["device"] == "Samsung Internet on Android")
check("  someone else doesn't", web("GET", "/api/login/asks", cookie=dc)[1].get("asks") == [])
_tag = web("GET", "/api/login/asks", cookie=mc)[1].get("tag")
_was_wait, server.ASKS_WAIT = server.ASKS_WAIT, 1
try:
    _t = time.time(); _same = web("GET", "/api/login/asks?wait=" + urllib.parse.quote(_tag or ""), cookie=mc); _held = time.time() - _t
    _t = time.time(); _new = web("GET", "/api/login/asks?wait=older", cookie=mc); _quick = time.time() - _t
finally:
    server.ASKS_WAIT = _was_wait
check("  a page that already has the list is answered when it changes, or after a while (held, not asked every 5 s)",
      _tag and _same[0] == 200 and _same[1].get("tag") == _tag and 0.9 <= _held < 5)
check("  and at once when its list is out of date", _new[0] == 200 and _new[1].get("tag") == _tag and _quick < 0.9)
check("  and can't approve or deny it", web("POST", "/api/login/asks/approve", {"id": j["ask"], "code": j["code"]}, cookie=dc)[0] == 400
      and web("POST", "/api/login/asks/deny", {"id": j["ask"]}, cookie=dc)[0] == 400)
dj = web("POST", "/api/login/ask", {"email": "riley@example.com"})[1]
check("  nor can the admin approve someone else's", web("POST", "/api/login/asks/approve", {"id": dj["ask"], "code": dj["code"]}, cookie=mc)[0] == 400
      and web("GET", "/api/login/ask?id=" + dj["ask"])[1] == {"state": "waiting"})
wrong = "0000" if j["code"] != "0000" else "1111"
st, e, _ = web("POST", "/api/login/asks/approve", {"id": j["ask"], "code": wrong}, cookie=mc)
check("a wrong code is refused with a plain answer", st == 400 and "doesn't match" in e["error"])
st, ok, _ = web("POST", "/api/login/asks/approve", {"id": j["ask"], "code": j["code"]}, cookie=mc, headers={"User-Agent": PHONE})
check("the right code approves it", st == 200 and ok["ok"] and ok["asks"] == [])
st, w, r = web("GET", "/api/login/ask?id=" + j["ask"])
ck = r.getheader("Set-Cookie") or ""
check("the new device's next look signs it in with the same cookie a password gives", st == 200 and w["state"] == "approved" and w["me"]["id"] == "casey"
      and "HttpOnly" in ck and "SameSite=Strict" in ck and "Max-Age" not in ck and "hash" not in w["me"])
check("  the cookie works", web("GET", "/api/auth/me", cookie=ck.split(";")[0])[1]["me"]["id"] == "casey"
      and web("GET", "/api/login/asks", cookie=ck.split(";")[0])[0] == 200)
st, w, r = web("GET", "/api/login/ask?id=" + j["ask"])
check("  once only: a second look gets no cookie", w == {"state": "expired"} and r.getheader("Set-Cookie") is None)
check("  the history has the approval and the sign-in", kinds(2) == ["signin", "signin-approved"])
dj2 = web("POST", "/api/login/ask", {"email": "riley@example.com", "remember": True})[1]
check("denying works over the web too", web("POST", "/api/login/asks/deny", {"id": dj2["ask"]}, cookie=dc)[0] == 200
      and web("GET", "/api/login/ask?id=" + dj2["ask"])[1] == {"state": "denied"})
dj3 = web("POST", "/api/login/ask", {"email": "riley@example.com"})[1]
check("the new device's Cancel works without a session", web("POST", "/api/login/ask/cancel", {"id": dj3["ask"]})[1] == {"ok": True}
      and all(a["id"] != dj3["ask"] for a in web("GET", "/api/login/asks", cookie=dc)[1]["asks"]))
check("  the dashboard page has the box for answering requests", b"askDlg" in web("GET", "/", cookie=mc)[1])
fwd = {"X-Forwarded-For": "203.0.113.9"}
pj = web("POST", "/api/login/ask", {"email": "casey@example.com", "remember": True}, door=pub, headers=fwd)[1]
check("through the Funnel door the request shows the visitor's real address", [a["ip"] for a in A.asks_for("casey")] == ["203.0.113.9"])
web("POST", "/api/login/asks/approve", {"id": pj["ask"], "code": pj["code"]}, cookie=mc)
st, w, r = web("GET", "/api/login/ask?id=" + pj["ask"], door=pub, headers=fwd)
ck = r.getheader("Set-Cookie") or ""
check("  its cookie is HTTPS-only, and Remember me keeps it 30 days", w["state"] == "approved" and "Secure" in ck and f"Max-Age={30 * 86400}" in ck)
for srv in (lan, pub):
    srv.shutdown()

shutil.rmtree(ROOT, ignore_errors=True)
print(f"RESULT: {fails} failure(s)")
sys.exit(fails)

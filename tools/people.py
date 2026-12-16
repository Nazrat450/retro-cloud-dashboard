"""Make or fix an account from the hub itself (the dashboard picks the change up straight away).

    python tools/people.py add --name Casey --email you@example.com --admin     (asks for a temporary password)
    python tools/people.py reset --email you@example.com                            (a new temporary password)
    python tools/people.py unlock --email you@example.com
    python tools/people.py list

The password is typed (or piped in), never put on the command line, and only its scrypt fingerprint is kept. A reset
or new account starts with a temporary password that must be replaced at the first sign-in. This is also the way back in
if the admin's password is forgotten. Run it on the hub, where the dashboard's data folder is.
"""
import argparse
import getpass
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
for d in (os.path.join(HERE, "..", "dashboard"), r"C:\RetroCloud\dashboard"):
    if os.path.exists(os.path.join(d, "accounts.py")):
        sys.path.insert(0, d)
        DASH = d
        break
import accounts  # noqa: E402


def password(prompt):
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    return getpass.getpass(prompt)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["add", "reset", "unlock", "list"])
    ap.add_argument("--name")
    ap.add_argument("--email")
    ap.add_argument("--admin", action="store_true")
    ap.add_argument("--data", default=None, help="the dashboard's data folder (default: next to the dashboard)")
    a = ap.parse_args(argv)
    acc = accounts.Accounts(a.data or os.path.join(DASH, "data"))
    if a.action == "list":
        for u in acc.users():
            print(f"{u['id']:12} {u['role']:7} {u['email']}" + ("  (locked)" if u["locked"] else "") + ("  (temporary password)" if u["mustChange"] else ""))
        return 0
    if a.action == "add":
        u = acc.create(a.name, a.email, password("Temporary password: "), role="admin" if a.admin else "player", by="tools/people.py")
        print(f"Made {u['name']} ({u['role']}). They choose their own password the first time they sign in.")
        return 0
    u = acc.by_email(a.email)
    if not u:
        print("Nobody has that email address.")
        return 1
    if a.action == "reset":
        acc.set_password(u["id"], password("New temporary password: "), temporary=True, by="tools/people.py")
        print(f"{u['name']}'s password is now temporary; they choose their own at the next sign-in.")
    else:
        acc.set_locked(u["id"], False, by="tools/people.py")
        acc.fails.clear()
        print(f"{u['name']} is unlocked.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as e:
        print(e)
        sys.exit(1)

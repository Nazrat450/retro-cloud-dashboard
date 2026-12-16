"""Nothing piles up, nothing is only on the hub: Syncthing's older copies on every save folder (and never a ROM
folder) kept the same week as the backups, and the hub's own records zipped to the hub each night, without passwords.

    python tests/test_housekeeping.py
"""
import json
import os
import shutil
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _sandbox   # noqa: E402

fails = 0


def check(name, cond):
    global fails
    print(("  PASS " if cond else "  FAIL ") + name)
    fails += 0 if cond else 1


ROOT = tempfile.mkdtemp(prefix="rc-housekeeping-test-")
try:
    server = _sandbox.load_server(ROOT)
    print("Older copies on the save folders")
    folders = {"gba-mgba": {"type": "staggered", "params": {"maxAge": "31536000", "cleanInterval": "3600"}},
               "nes-retroarch": {"type": "", "params": {}},
               "gba-mgba@riley": {"type": "staggered", "params": {"maxAge": "604800", "cleanInterval": "3600"}},
               "roms-u37gfye@riley": {"type": "", "params": {}}}
    calls = []

    class FakeST:
        def get(self, path, **k):
            return [{"id": fid, "versioning": v} for fid, v in folders.items()]

        def call(self, method, path, body=None, **k):
            calls.append((method, path, body))
    server.ST = FakeST()
    server.all_plats = lambda: iter([({"folder": "gba-mgba"}, "admin"), ({"folder": "nes-retroarch"}, "admin"), ({"folder": "gba-mgba@riley"}, "riley")])
    server.CFG.base["backupRetentionDays"] = 7
    changed = server.ensure_versioning()
    check("a save folder keeping a year, and one keeping none, are set to a week", sorted(changed) == ["gba-mgba", "nes-retroarch"])
    check("  with Syncthing's staggered copies, 7 days, cleaned hourly",
          all(m == "PATCH" and b["versioning"]["type"] == "staggered" and b["versioning"]["params"] == {"maxAge": "604800", "cleanInterval": "3600"}
              for m, _, b in calls))
    check("  one already right is left alone, and a ROM folder is never given copies (they'd be whole games)",
          not any("riley" in p for _, p, _ in calls))

    print("The hub's records, nightly, to the hub")
    data = server.DATA
    json.dump({"users": [{"id": "u1", "name": "Casey", "hash": "scrypt$secret"}], "retired": []}, open(os.path.join(data, "users.json"), "w"))
    json.dump({"s": 1}, open(os.path.join(data, "sessions.json"), "w"))
    open(os.path.join(data, "steamgriddb.key"), "w").write("k")
    json.dump({"x": 1}, open(os.path.join(data, "carries.json"), "w"))
    json.dump({"x": 1}, open(os.path.join(data, "carries.json.bak"), "w"))
    open(os.path.join(data, "save-events.jsonl"), "w").write("{}\n")
    hub = os.path.join(ROOT, "hub")
    os.makedirs(hub)
    json.dump({"pairs": {}}, open(os.path.join(hub, "GbaSaveBridge.state.json"), "w"))
    server.HUB_DIR = hub
    server.CFG.base["backupRoot"] = os.path.join(ROOT, "nas", "CloudSaves", "_backups")
    z = server.backup_hub_records()
    names = zipfile.ZipFile(z).namelist()
    check("the records and every bridge's memory are in it", {"data/users.json", "data/carries.json", "data/save-events.jsonl", "bridges/GbaSaveBridge.state.json"} <= set(names))
    check("  beside the backups on the hub, not in them (the Backups list stays saves only)",
          os.path.dirname(z) == os.path.join(ROOT, "nas", "CloudSaves", "_hub-records"))
    check("  never sign-ins, keys or the .bak copies", not {"data/sessions.json", "data/steamgriddb.key", "data/carries.json.bak"} & set(names))
    users = json.loads(zipfile.ZipFile(z).read("data/users.json"))
    check("  the people are there without their password fingerprints", users["users"][0]["name"] == "Casey" and "hash" not in users["users"][0])
    check("once a night: a second run the same day does nothing", server.backup_hub_records() is None)
    d = os.path.dirname(z)
    for i in range(10):
        open(os.path.join(d, f"hub-records-202611{10 + i:02d}-030000.zip"), "w").write("old")
    server.backup_hub_records(force=True)
    kept = sorted(f for f in os.listdir(d) if f.endswith(".zip"))
    check("  a week of them is kept, the oldest go", len(kept) == server.RECORDS_KEEP and kept[-1].startswith("hub-records-2026") and "hub-records-20261110-030000.zip" not in kept)
finally:
    shutil.rmtree(ROOT, ignore_errors=True)

print("RESULT:", fails, "failure(s)")
sys.exit(1 if fails else 0)

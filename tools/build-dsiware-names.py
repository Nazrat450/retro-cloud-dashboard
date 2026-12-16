"""Build dashboard/romdb/dsiware.json (DS game code -> No-Intro name) from the No-Intro DSi DAT in libretro-database.

    python tools/build-dsiware-names.py [path or URL of "Nintendo - Nintendo DSi.dat"]

A DSiWare title installed on the 3DS has no 3DS icon data to read its name from, but its title ID's low half is the
DS game code (000480044B513956 = KQ9V), which the DAT lists as each game's serial. Covers games the eShop title list
doesn't, like the free Four Swords Anniversary Edition. Re-run to pick up DAT updates.
"""
import json
import os
import re
import sys
import urllib.request

URL = "https://raw.githubusercontent.com/libretro/libretro-database/master/metadat/no-intro/Nintendo%20-%20Nintendo%20DSi.dat"
src = sys.argv[1] if len(sys.argv) > 1 else URL
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dashboard", "romdb", "dsiware.json")

if re.match(r"https?://", src):
    text = urllib.request.urlopen(src, timeout=60).read().decode("utf-8")
else:
    with open(src, encoding="utf-8") as f:
        text = f.read()

names = {}
for block in re.findall(r"^game \((.*?)^\)", text, re.S | re.M):
    name = re.search(r'^\s*name "(.*)"', block, re.M)
    serial = re.search(r'^\s*serial "([0-9A-Z]{4})"', block, re.M)
    if name and serial and "(Beta" not in name.group(1) and "(Proto" not in name.group(1):
        names.setdefault(serial.group(1), name.group(1))

with open(out, "w", encoding="utf-8") as f:
    json.dump(dict(sorted(names.items())), f, ensure_ascii=False, indent=0)
print(f"{len(names)} DSiWare names -> {os.path.normpath(out)}")

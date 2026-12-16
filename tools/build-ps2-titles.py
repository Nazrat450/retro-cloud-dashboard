"""Build dashboard/ps2-titles.json (serial -> game title) from PCSX2's GameIndex.yaml.

    python tools/build-ps2-titles.py "<PCSX2 folder>/resources/GameIndex.yaml"

Uses the English title (name-en) when the database has one, otherwise the main name. Re-run after
updating PCSX2 to pick up newly added games.
"""
import json
import os
import re
import sys

if len(sys.argv) < 2:
    sys.exit("usage: python tools/build-ps2-titles.py <PCSX2 folder>/resources/GameIndex.yaml")
src = sys.argv[1]
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dashboard", "ps2-titles.json")

titles, serial, name, name_en = {}, None, None, None


def flush():
    if serial and (name_en or name):
        titles[serial] = name_en or name


with open(src, encoding="utf-8") as f:
    for line in f:
        m = re.match(r"^([A-Z]{4}-\d{5}):\s*$", line)
        if m:
            flush()
            serial, name, name_en = m.group(1), None, None
            continue
        m = re.match(r'^\s+(name|name-en):\s*"(.*)"\s*$', line)
        if m and serial:
            val = m.group(2).replace('\\"', '"').strip()
            if m.group(1) == "name":
                name = val
            else:
                name_en = val
flush()

with open(out, "w", encoding="utf-8") as f:
    json.dump(titles, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
print(f"{len(titles)} titles -> {os.path.normpath(out)} ({os.path.getsize(out) // 1024} KB)")

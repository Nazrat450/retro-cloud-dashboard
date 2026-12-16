"""The real library, rebuilt from a copy of the hub's own records (config.json, data/library-ids.json and
data/library-converted.json) the same way scan_library builds it, without the hub: for checking which copy goes to
which device against real games. Used by test_send_copy.py when RC_HUB_DATA points at such a copy."""
import json
import os
import re


def load(srv, folder):
    cfg = json.load(open(os.path.join(folder, "config.json"), encoding="utf-8-sig"))
    ids = json.load(open(os.path.join(folder, "library-ids.json"), encoding="utf-8-sig"))
    ids = ids.get("map", ids)
    conv = json.load(open(os.path.join(folder, "library-converted.json"), encoding="utf-8-sig"))
    systems = {s["id"]: s for s in cfg["library"]["systems"]}
    items = []
    for iid, rec in ids.items():
        sid, rel = iid.split("/", 1)
        sysc = systems.get(sid)
        if not sysc or sysc.get("folders"):
            continue
        fn = rel.rsplit("/", 1)[-1]
        stem = re.sub(r"\.nkit$", "", os.path.splitext(fn)[0], flags=re.I)
        stem = re.sub(r"^[0-9A-Fa-f]{16}\s+|\.(standard|legit|piratelegit)$", "", stem)
        name = srv.clean_name(srv.romgroups.strip_tags(stem)) or srv.clean_name(stem)
        it = {"id": iid, "system": sid, "file": fn, "rel": rel, "name": name, "key": srv.lib_key(sysc, name), "size": rec.get("size", 0)}
        it.update(srv.romgroups.classify(sid, rel, fn, rec.get("info") or {}))
        items.append(it)
    srv.romgroups.finish(items)
    for it in items:
        c = conv.get(it["id"])
        if c:
            it["convertedFrom"] = c["from"]
    info = {iid: dict(rec.get("info") or {}) for iid, rec in ids.items()}
    return cfg, items, info

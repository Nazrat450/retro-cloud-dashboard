"""Shared by the tests that load the dashboard: dashboard/server.py with everything it keeps in dashboard/data
(history, last-good copies, box-art cache, library records...) redirected into a test's own temp folder."""
import importlib.util
import os
import urllib.error

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_server(root):
    spec = importlib.util.spec_from_file_location("server", os.path.join(REPO, "dashboard", "server.py"))
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    data = os.path.join(root, "data")
    os.makedirs(data, exist_ok=True)
    old = server.DATA
    for k, v in list(vars(server).items()):   # DATA itself and every path built from it at import (EVENTS_FILE, ART_DIR...)
        if isinstance(v, str) and (v == old or v.startswith(old + os.sep)):
            setattr(server, k, data + v[len(old):])
    server.ACCOUNTS.set_root(data)   # the people and their sessions too

    def offline(req, *a, **k):   # no internet in tests (box art, SteamGridDB): a test that needs replies fakes them
        raise urllib.error.URLError("offline in tests")
    server.urllib.request.urlopen = offline
    return server

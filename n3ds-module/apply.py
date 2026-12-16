"""Add Retro Cloud sync to a Luma3DS source tree's Rosalina.

    python3 n3ds-module/apply.py <path to Luma3DS checkout at the matching tag>

Copies retrocloud.c/.h in and makes four small hooks. Each hook must match exactly once, so a Luma release that
changed these lines stops the build here instead of producing a broken module.
"""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
luma = sys.argv[1]
ros = os.path.join(luma, "sysmodules", "rosalina")
shutil.copy(os.path.join(HERE, "source", "retrocloud.c"), os.path.join(ros, "source"))
shutil.copy(os.path.join(HERE, "include", "retrocloud.h"), os.path.join(ros, "include"))


def patch(rel, pairs):
    p = os.path.join(ros, rel)
    s = open(p, encoding="utf-8").read()
    for old, new in pairs:
        if s.count(old) != 1:
            sys.exit(f"{rel}: expected exactly one match for:\n{old}")
        s = s.replace(old, new)
    open(p, "w", encoding="utf-8", newline="\n").write(s)


patch("source/main.c", [
    ('#include "plugin.h"\n', '#include "plugin.h"\n#include "retrocloud.h"\n'),
    # Rosalina denies sleep while sockets are open; let it sleep when only Retro Cloud has one (the session is dropped)
    ("            PTMSYSM_ReplyToSleepQuery(miniSocEnabled); // deny sleep request if we have network stuff running",
     "            RetroCloud__OnSleepRequested();\n"
     "            PTMSYSM_ReplyToSleepQuery(miniSocEnabled && !RetroCloud__IsSoleSocketUser()); // deny sleep request if we have network stuff running"),
    ("    bootdiagCreateThread();\n", "    bootdiagCreateThread();\n    RetroCloud__CreateThread();\n"),
])
patch("source/sleep.c", [
    ('#include "plugin/plgloader.h"\n', '#include "plugin/plgloader.h"\n#include "retrocloud.h"\n'),
    ("        g_isSleeping = false;\n        LightEvent_Signal(&g_onWakeUpEvent);\n",
     "        g_isSleeping = false;\n        LightEvent_Signal(&g_onWakeUpEvent);\n        RetroCloud__OnWake();\n"),
])
patch("source/menus.c", [
    ('#include "luma_config.h"\n', '#include "luma_config.h"\n#include "retrocloud.h"\n'),
    ('        { "Save settings", METHOD, .method = &RosalinaMenu_SaveSettings },\n',
     '        { "Retro Cloud sync...", METHOD, .method = &RetroCloud__Menu },\n'
     '        { "Save settings", METHOD, .method = &RosalinaMenu_SaveSettings },\n'),
])
patch("source/minisoc.c", [
    # the encrypted connection needs the soc:U session too (name lookups, and handing its socket to the SSL service)
    ("static Handle miniSocHandle;", "Handle miniSocHandle;"),
])
print("Retro Cloud added to", ros)

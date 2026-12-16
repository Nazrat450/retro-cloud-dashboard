# Development

## The code

| Path | What it is |
|---|---|
| `Setup.bat`, `install/wizard.py`, `install/wizard.html` | The setup wizard (a local web page, standard library only) |
| `install/install-hub.ps1` | Copies Retro Cloud into place, registers its scheduled tasks, firewall rules |
| `dashboard/server.py` | The dashboard: one Python file, standard library only. Reads Syncthing's REST API and the saves folder |
| `dashboard/hubsettings.py` | The hub's settings: `config.json`'s defaults with the wizard's `data/hub-config.json` on top |
| `dashboard/accounts.py` | People, passwords (scrypt), sessions, sign-in approvals |
| `dashboard/retroach.py` | RetroAchievements |
| `dashboard/device_links.py` | Copying games to devices: a PC over SSH, a handheld over Samba, a phone over ADB, a Syncthing inbox |
| `dashboard/covers.py`, `romgroups.py`, `romid.py`, `savecheck.py`, `problems.py` | Box art, grouping the library, reading ROM headers, the bad-save guard, the Problems list and log |
| `dashboard/static/` | The pages (no build step): `index.html` the dashboard, `play.html` the browser player, `guide.html` the setup guide, `login.html` |
| `dashboard/pc/` | Helpers sent to PCs: Add to Steam, the Steam setup |
| `dashboard/romdb/` | Official game names and checksums (No-Intro / Redump via libretro), for naming and grouping |
| `bridges/lib/BridgeCore.ps1` | The pairing rules every twin-save bridge shares |
| `bridges/lib/RcSettings.ps1` | Where the PowerShell bridges read the hub's settings |
| `bridges/lib/n3ds.py` | Talking to a 3DS (ftpd and the Retro Cloud module) |
| `bridges/hub/` | The bridges (see [how-it-works.md](how-it-works.md#the-bridges)) |
| `toolbox/` | Scripts offered on the dashboard's Toolbox (`.bat` files carrying PowerShell). `__RC_HUB_ID__`, `__RC_HUB_URL__` and `__RC_HUB_SSH_KEY__` in them are filled in as the dashboard sends them |
| `n3ds-module/` | The 3DS module: Luma3DS's Rosalina with Retro Cloud sync added |
| `tools/` | Building the browser cores, 3DS forwarders, the title lists; `people.py` (accounts from the command line) |
| `android/` | The Android app ([android/README.md](../android/README.md)) |

Nothing about any particular hub is in the code: paths, addresses and devices come from the hub's settings. Write
actions on the dashboard need the `X-RetroCloud` header; every page needs a session; the public door
(`public.port`, 127.0.0.1 only) answers only the public address.

## Running the dashboard from the repo

```
python dashboard\server.py
```

It reads `dashboard\config.json` and `dashboard\data\hub-config.json` (make one with
`python install\wizard.py --dry-run` and an install folder of `<repo>`), and needs a running Syncthing.
`RC_PORT`, `RC_BIND`, `RC_ST_URL`, `RC_ST_KEY` and `RC_HUB_CONFIG` override the settings.

## Tests

```
python tests\run_all.py            # every suite, then the PowerShell bridge tests (needs pyftpdlib, Pillow, vdf, Git for Windows' bash)
python tests\run_all.py --quick    # the Python suites only
python tests\run_all.py -k api     # one suite by name
node tests\check_pages.js          # every page's script parses and runs its first draw
```

Every test runs in a sandbox: `tests\_guard` is loaded into each test process and refuses (and reports) any write to an
installed hub's folders or this repo's data, any network connection off this machine or to a real Syncthing, and ssh /
adb / schtasks and the like. Every test sees the same made-up hub, `tests\fixtures\hub-config.json`
(`RC_HUB_CONFIG`). **Every function is run by some test**: the runner records which ran (Python's `sys.monitoring`,
breakpoints in the PowerShell bridges) and fails if any isn't, so new code comes with its test.

| Suite | What it covers |
|---|---|
| `test-bridges.ps1` | Each twin-save bridge against sandbox folders: new saves both ways, stale write-backs, held conflicts, the user's choice, footers, backups. The phone bridge against `fake-adb.ps1` |
| `test_api.py` | A copy of the dashboard as its own process, over HTTP, against a stand-in Syncthing: every page and action, the local-network protections, uploads, restores, the ROM library |
| `test_accounts.py`, `test_accounts_approve.py` | People, sign-in, approvals, the public door, saves never crossing between people |
| `test_threeds_bridge.py`, `test_switch_bridge.py` | The 3DS and Switch bridges against stand-ins |
| `test_devices.py`, `test_device_links.py` | The device links against stand-ins (a PC's PowerShell run locally, the phone's shell in Git Bash) |
| `test_conflicts_slots.py`, `test_save_guard.py` | Conflicts, slots, the bad-save guard, import and export |
| `test_library.py`, `test_send_copy.py`, `test_romgroups.py`, `test_boxart.py`, `test_covers.py` | The ROM library, sending, grouping, box art |
| `test_ra.py`, `test_ra_signin*.py` | RetroAchievements, the emulator sign-in scripts |
| the rest | The Toolbox scripts, Add to Steam, housekeeping, version checks |

## The browser cores

The browser player uses EmulatorJS's cores, downloaded by the hub from EmulatorJS's CDN the first time they're needed.
For RetroAchievements in the browser it uses its own build of eight of them (`tools/ra-cores/build.sh`): EmulatorJS's
RetroArch fork with `HAVE_CHEEVOS`, at the same commits and with the same Emscripten (4.0.8) as EmulatorJS 4.2.3's own
cores, so the rest of each core is byte for byte the same. `melonds-memory.patch` lets melonDS read the game from its
file rather than keep a second copy in memory.

```
build.sh <work dir> mgba gambatte fceumm snes9x genesis_plus_gx pcsx_rearmed mupen64plus_next melonds
```

writes `<work dir>/out/*.data` and `out/reports/*.json`, which go in the hub's `dashboard\data\emulatorjs\ra\`
(`CHEEVOS=0` builds the plain melonDS for `emulatorjs\rc\`). The Releases page has them ready made.

## The 3DS pieces

The `.github/workflows` build what a 3DS needs (they only run when started from the Actions tab):

| Workflow | Builds | Goes in |
|---|---|---|
| *3DS module* | `rosalina.cxi` from `n3ds-module/` on Luma3DS 13.5 | `C:\RetroCloud\n3ds-module-build\keyed\` |
| *GBA Virtual Console builder* | `gba2cia.exe` | `C:\RetroCloud\tools\gba2cia\` |
| *mGBA HOME Menu icons* | mGBA for 3DS that opens the game its icon names | `C:\RetroCloud\tools\yanbf\mgba\` |
| *DS forwarder with GBA* | NTR Forwarder's `sdcard.nds` that can also start GBA games | `C:\RetroCloud\tools\yanbf\sdcard-gba.nds` |

`makerom.exe`, `bannertool.exe` and the forwarder pack come from their own projects' releases. The module and
gba2cia are ready made in `retro-cloud-3ds-tools.zip` on the Releases page.

## The Android app

See [android/README.md](../android/README.md). Each hub builds its own copy with its public address
(`-Pretrocloud.host=...`) and its own signing key.

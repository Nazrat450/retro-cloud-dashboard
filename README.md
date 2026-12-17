# Retro Cloud

**Your own cloud saves and game library for emulators, running on a PC in your home.**

Play a game on your PC, pick it up on your phone, your handheld or your 3DS, and the save is already there, even when
the two emulators store it differently. Retro Cloud keeps everyone's saves in step through
[Syncthing](https://syncthing.net), converts them between emulators, keeps every old copy, and gives you a dashboard to
see where every save is, sort out conflicts, send games to devices and play them in the browser.

![The Saves tab](docs/images/dashboard-saves.png)

- **Saves that follow you**: GB, GBC, GBA, DS, 3DS, N64, GameCube, Wii, Wii U, Switch, PS1, PS2, PSP, Xbox 360, NES,
  SNES, Mega Drive, Master System and Game Gear. Small "bridges" on the hub turn one emulator's save into another's
  (RetroArch `.srm` ↔ DraStic `.dsv` on handhelds and melonDS / VBA-M `.sav`, DuckStation ↔ RetroArch PS1, Ryujinx ↔
  Eden for Switch, Project64 ↔ RetroArch N64, and a homebrew 3DS's own saves).
- **Simple to set up**: RetroArch plays most consoles, on PCs and Android alike (GB, GBC, GBA, DS, N64, NES, SNES, Mega
  Drive, Master System and Game Gear; on Android also PS1, GameCube and Wii), so there's one emulator to set up and one
  RetroAchievements sign-in. The rest get the best emulator for them: Dolphin, DuckStation and PCSX2 on PCs, and Azahar,
  PPSSPP, Cemu, Ryujinx / Eden and ARMSX2 where RetroArch has nothing as good.
- **Never lose a save**: an emulator writing back a stale copy is caught and undone, two different saves are held side
  by side until you choose, everything replaced is backed up first, and every older copy can be restored.
- **Your game library**: one place for all your ROMs (on this PC or a NAS), with box art, grouping of versions and
  hacks, lists and favourites, and **Send to a device** (a PC over SSH, a phone over ADB or Syncthing, a Knulli handheld,
  a 3DS over the air, with Steam shortcuts on a PC).
- **Play in the browser**, on a computer or a phone, with your own saves (EmulatorJS), touch controls and Delta skins.
- **RetroAchievements**: link your account to see points, progress and achievements per game, compare with friends,
  sign every emulator in at once, and unlock achievements while playing in the browser.
- **For the whole family**: each person has their own account, devices and saves; nobody else sees them. Friends see
  each other's games and progress if they want to.
- **An Android app** (optional): the dashboard full screen, plus a native "This device" screen that downloads your games
  into the right folders and installs your emulators.
- **Reach it from anywhere** (optional) through Tailscale Funnel or a Cloudflare Tunnel.

| | |
|---|---|
| ![ROMs tab](docs/images/dashboard-roms.png) | ![A game's page](docs/images/dashboard-game.png) |
| ![Adding a device](docs/images/dashboard-add-device.png) | ![Toolbox](docs/images/dashboard-toolbox.png) |

## What you need

- **A Windows 10 or 11 PC that's always on**: the hub. It doesn't need to be powerful (a mini PC is perfect). It should
  sign in to Windows by itself after a restart (see [docs/install.md](docs/install.md#sign-in-by-itself)).
- **Somewhere for the saves and games**: a folder on that PC, or a NAS / network share.
- **[Syncthing](https://syncthing.net)** on the hub and on each device whose saves should sync (the setup and the
  dashboard tell you how; on Android the Retro Cloud app can install it).
- **Python 3.10 or newer** on the hub (Setup offers to install it).

## Install

1. Download this repository (**Code → Download ZIP**) and unzip it anywhere on the hub, or `git clone` it.
2. Install **Syncthing** on the hub: [Syncthing Windows Setup](https://github.com/Bill-Stewart/SyncthingWindowsSetup/releases)
   is the easiest (it starts with Windows).
3. Optional, from this repository's **Releases** page: put `retro-cloud-browser-cores.zip` (RetroAchievements while
   playing in the browser) and `retro-cloud-3ds-tools.zip` (only for a homebrew 3DS) beside `Setup.bat`.
4. Double-click **`Setup.bat`**. Say **Yes** when Windows asks for administrator rights. The setup wizard opens in your
   browser:

   | | |
   |---|---|
   | ![Checks](docs/images/wizard-1-checks.png) | ![Folders](docs/images/wizard-2-folders.png) |
   | **1. Checks**: Python, administrator rights and Syncthing. | **2. Folders**: where to install, where the saves live, your ROM library (it works out which folder is which console) and the Toolbox. |
   | ![Account](docs/images/wizard-3-account.png) | ![Away from home](docs/images/wizard-4-away.png) |
   | **3. You**: the admin account. | **4. Away from home** (optional): Tailscale Funnel or a Cloudflare Tunnel. |
   | ![Devices](docs/images/wizard-5-devices.png) | ![Done](docs/images/wizard-8-done.png) |
   | **5. Devices** (optional): devices the hub copies games to directly. | **Install**: copies everything into place, starts it and opens the dashboard. |

5. Sign in to the dashboard and press **Add a device** for each phone, PC, handheld or 3DS. Each kind has its own
   step-by-step guide (also at `/guide.html` on your dashboard).
6. Add the other people from the **Users** tab. They sign in from their own devices and add their own.

Run `Setup.bat` again any time to change a setting or update to a newer copy of Retro Cloud: your saves, accounts and
records are kept.

More detail: **[docs/install.md](docs/install.md)** (what Setup does, updating, signing in by itself, NAS tips, a
manual install, uninstalling).

## Reaching it from outside your home

At home, everyone opens `http://<the hub's address>:8790/`. To use the dashboard, play in the browser or sync a 3DS from
anywhere, give it a public address with **Tailscale Funnel** (free, no domain needed) or a **Cloudflare Tunnel** (free,
your own domain). Step by step, with what each one needs: **[docs/remote-access.md](docs/remote-access.md)**.

## Documentation

| | |
|---|---|
| [docs/install.md](docs/install.md) | Installing, updating, signing in by itself, NAS tips, uninstalling |
| [docs/remote-access.md](docs/remote-access.md) | Tailscale Funnel and Cloudflare Tunnel |
| [docs/devices.md](docs/devices.md) | Phones, PCs, handhelds, the 3DS, and the devices the hub copies games to directly |
| [docs/how-it-works.md](docs/how-it-works.md) | The bridges and how they decide, conflicts, slots, backups, per-console notes |
| [docs/retroachievements.md](docs/retroachievements.md) | Linking accounts, emulator sign-in, achievements in the browser |
| [docs/development.md](docs/development.md) | The code, the tests, building the Android app and the optional tools |
| [android/README.md](android/README.md) | The Android app |

## Security

- The dashboard answers only your home network and `localhost`; the firewall rule Setup adds is limited to the local
  subnet. From outside, it's reached only through the public door you set up (Tailscale or Cloudflare), and every page
  there needs a signed-in account.
- Passwords are stored as scrypt hashes; a sign-in from a new device can be approved from one that's already signed
  in; a new password is checked against known data leaks without sending it anywhere (k-anonymity).
- Each person only ever sees their own saves; their devices only receive their own folders.
- Write actions need a custom header, so other websites can't post to the dashboard.
- RetroAchievements keys are encrypted with Windows' own data protection (DPAPI) and never leave the hub.
- Nothing about your setup is in the code: every path, address and device lives in your hub's own
  `dashboard\data\hub-config.json`, which Setup writes and nothing ever uploads.

## Credits

Retro Cloud stands on the shoulders of [Syncthing](https://syncthing.net), [EmulatorJS](https://emulatorjs.org),
[RetroArch](https://www.retroarch.com) and its cores, [RetroAchievements](https://retroachievements.org),
[SteamGridDB](https://www.steamgriddb.com), [libretro-thumbnails](https://github.com/libretro-thumbnails),
[Luma3DS](https://github.com/LumaTeam/Luma3DS), [ftpd](https://github.com/mtheall/ftpd) and the emulator projects it
works with. Game names come from the No-Intro and Redump databases via libretro. Retro Cloud doesn't include or download
any games, BIOS files or keys: bring your own, dumped from consoles you own.

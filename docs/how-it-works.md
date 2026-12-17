# How Retro Cloud works

```
   Your PC              Phone / tablet           Knulli handheld           Nintendo 3DS
 (RetroArch, Dolphin,  (RetroArch, Azahar,      (DraStic, RetroArch)      (its own saves,
  DuckStation...)       PPSSPP, Eden...)                                    homebrew module)
        │                     │                         │                        │
        └──── Syncthing ──────┴────── Syncthing ────────┘                  Wi-Fi (ftpd + module)
                              │                                                  │
                     ┌────────▼──────────────────────────────────────────────────▼───┐
                     │  The hub (an always-on Windows PC)                             │
                     │   - Syncthing: one folder per console, per person             │
                     │   - the bridges: convert saves between emulators              │
                     │   - the dashboard: saves, conflicts, library, play, accounts  │
                     └────────┬───────────────────────────────────────────────────────┘
                              │
                     Saves folder (this PC or a NAS)  ← the source of truth for every save
                     ROM library (this PC or a NAS)
```

- **Syncthing** moves files. Each console has one folder on the hub (`<saves>\GBA (mGBA .srm)`, ...) shared with every
  device that plays it. Devices only ever carry their own format; the hub holds both.
- **The bridges** are small programs on the hub, one per pair of formats. When an emulator saves, the bridge makes the
  other emulator's twin of that save in the same folder, and Syncthing carries the twin to the devices that need it.
- **The dashboard** (`dashboard/server.py`, Python standard library only, one page in `dashboard/static`) reads
  Syncthing's REST API and the saves folder, and shows where every save is.

Every path comes from the hub's settings: `dashboard/config.json` (the defaults: consoles, folder names, ports) with
the setup wizard's `dashboard/data/hub-config.json` laid on top (see [hubsettings.py](../dashboard/hubsettings.py)
and, for the PowerShell bridges, [RcSettings.ps1](../bridges/lib/RcSettings.ps1)).

## The bridges

| Bridge | Converts |
|---|---|
| `DsSaveBridge.ps1` | DS: melonDS `.sav` ↔ RetroArch's melonDS DS `.srm` (the same raw save) ↔ DraStic `.dsv` (raw save + a 122-byte footer) |
| `GbaSaveBridge.ps1`, `GbcSaveBridge.ps1`, `GbSaveBridge.ps1` | VBA-M / mGBA `.sav` ↔ RetroArch `.srm` |
| `Ps1SaveBridge.ps1` | DuckStation memory cards `.mcd` ↔ RetroArch `.srm` |
| `N64SaveBridge.ps1` | Project64's per-type files (PCs set up with Project64) ↔ RetroArch's one `.srm` |
| `switch_eden_bridge.py` | Switch: Ryujinx ↔ Eden (Android) |
| `threeds_bridge.py` | A homebrew 3DS's own saves (DS, GBA, Virtual Console, 3DS), over its Wi-Fi |
| `DolphinPhoneBridge.ps1` | GameCube saves on Android (which Android hides from Syncthing), over ADB |

Each sends a heartbeat to the dashboard every minute (its card on the dashboard shows it), restarts itself when its
script changes on disk, and runs as a Windows scheduled task that's restarted if it ever stops.

## How the bridges decide

Timestamps aren't trusted: emulators rewrite the save they loaded when a game closes (new time, old data), network
shares round times, and Windows' SMB client can serve stale ones. Every twin bridge uses
[BridgeCore.ps1](../bridges/lib/BridgeCore.ps1):

- the same data on both sides → remembered as the pair's baseline;
- one side changed to **new** data → copied to the other side (so a real in-game save always wins);
- one side changed **back to an older save** already moved past → rejected, and the current save is put back over it
  (an emulator writing back a stale copy it loaded before the new save arrived);
- both sides changed, or two different saves meet for the first time → **held**: nothing is copied; a record in
  `<saves>\_conflicts\held\` puts both versions on the dashboard's conflict screen;
- a save picked on the dashboard (a conflict answer, a slot made active) has a marker in
  `<saves>\_conflicts\chosen\<bridge>\` → it wins, even if it looks older; the marker goes once both sides match
  (or after 2 days);
- Pokémon GBA saves compare by their in-game save counter against the last agreed one, the same way;
- whatever is overwritten is first copied to `<saves>\_backups\<console>\` (the last 25 per save are kept).

The 3DS and Switch bridges follow the same rules and use the same conflict files.

## Conflicts, slots, backups and history

- **Conflicts**: a game with two genuinely different saves gets a *conflict* badge. The conflict screen shows every
  version side by side (device, when its data last changed, size, and for Pokémon games the trainer, play time and save
  number). Pick the one every device should use; each other version is deleted (with a backup) or kept in a save slot.
  Syncthing's own `.sync-conflict-…` files come through the same screen.
- **Save slots**: one active save that syncs, plus up to 3 inactive ones (`<saves>\_slots\<console>\<game>\slot<n>\`)
  that no device syncs. *Make active* swaps a slot with the current save.
- **Backups and history**: everything a bridge or a choice replaced is kept and can be restored from the game's page
  (the restored copy becomes the newest save and syncs everywhere). Syncthing's own older copies are listed too.
  Backups older than `backupRetentionDays` (7) are tidied away; the newest 3 of each save are always kept.
- **The bad-save guard**: a save that suddenly turns empty or corrupt is noticed and the last good copy is offered back.
- **Delete a save**: at the bottom of a game's page, after typing the game's name. Every file is backed up first.

## Game names

From the save itself where possible (ROM file names, GameCube `.gci` comments, Wii `banner.bin`), from title IDs
matched against the ROM library (Switch `[TitleID]` file names, 3DS headers), from the official No-Intro / Redump lists
in `dashboard/romdb`, or from a rename on the dashboard.

## The ROM library

The library is one folder per console (you choose which folder is which in the setup wizard). The ROMs tab groups
versions and hacks of the same game by what's inside the files, shows box art (libretro-thumbnails, GameTDB,
SteamGridDB), and what each device already has. **Send to a device** picks the copy that device's emulator plays (and
that RetroAchievements supports), converting when needed, and puts its box art where the device's frontend looks.
People can add games too; a game on someone's own device reaches the shared library only when they press **Back up to
the library**.

## Playing in the browser

A game's **Play** button opens it in [EmulatorJS](https://emulatorjs.org) on any computer or phone, with the person's
own save: the save is loaded from the hub and written back as they play (kept in the browser if the connection drops,
and sent once it's back). Phones get touch controls, or any Delta skin. Game Boy, Color and Advance, NES, SNES, Mega
Drive, Master System, Game Gear, N64, DS, PlayStation and PSP. The admin turns it on per person on the Users tab.
With the browser cores from the Releases page, RetroAchievements unlock as you play
([retroachievements.md](retroachievements.md)).

## Per console notes

### N64

Project64 saves into `<internal name>-<MD5>\<internal name>.eep|.sra|.fla|_Cont_1.mpk` (the ROM header's name cleaned
the way Project64 does, and the MD5 of the ROM in Project64's byte order). RetroArch keeps all types in one
0x48800-byte `<rom file>.srm`: EEPROM `0x0`, four controller paks `0x800`, SRAM `0x20800`, FlashRAM `0x28800`. The bytes
are the same, so the bridge copies each type as its own twin. Games are matched through the ROM library's N64 folder:
put a ROM there under the same file name the handheld uses and its saves sync with no setup.

- Project64 truncates its files; comparisons ignore trailing `00`/`FF`.
- A controller pak only counts as a save when its note table lists a game.
- Replacing a ROM changes its MD5, so Project64 opens a new folder: the bridge copies the old folder's saves in.

### Switch (Ryujinx ↔ Eden)

Both keep a game's save as plain files in different places. Ryujinx: `save\<index>\0\` (committed) and `1\` (working
copy), with `ExtraData0/1` naming the title. Eden: `user\save\0000000000000000\<player id>\<TITLE ID>\` (or
`user\save\account\...` and `user\save\device\...` in newer builds).

- Ryujinx only opens save folders its own index knows, so a game played on Eden first waits until it's started once
  on the PC.
- Eden names its player folder at random, so a PC save only goes to Eden once Eden has one.
- Each game's folder is compared as a whole; a conflict is held on the Eden folder.

### DS on a Knulli handheld

DraStic keeps saves as `<rom>.dsv` in `advanced_drastic\saves` inside the DS folder; the hub's copy of the handheld's
DS folder ignores `.sav` and the PC's ignores `.dsv`, so each device carries only its own format and the bridge makes
the twins.

## Everyone's saves, kept apart

The admin's saves are in the saves folder; everyone else's in `CloudSaves-Users\<person>\` beside it, each with their
own Syncthing folders (`gba-mgba@<person>`). A device belongs to one person, receives only that person's folders, and
the hub's copy of each of their folders lets only save files through (their games and anything else beside the saves
stay on the device). Pages, downloads and the Android app only ever show a person their own saves.

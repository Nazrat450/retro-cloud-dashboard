# Devices

Every device's **saves** sync through [Syncthing](https://syncthing.net): install it on the device and add the device
from the dashboard (**your name → Add a device**). Each kind has its own step-by-step guide there, also at
`/guide.html` on your dashboard. Nothing but Syncthing runs on a PC, Mac or handheld; Android has the optional Retro
Cloud app that does the setting up for you.

![Add a device](images/dashboard-add-device.png)

Separately, the hub can **copy games** straight onto some devices (and fill in their box art), set up in the setup
wizard's **Devices** step. All of it is optional.

- [Android phones, tablets and handhelds](#android)
- [Windows PCs](#windows-pcs)
- [Mac, Linux and Steam Deck](#mac-linux-and-steam-deck)
- [Knulli, Batocera and ROCKNIX handhelds](#knulli-batocera-and-rocknix-handhelds)
- [Nintendo 3DS](#nintendo-3ds)
- [Other people's devices](#other-peoples-devices)

## Which emulators

RetroArch for every console it plays well, so most of a device's setup is one emulator, set up once. The dashboard's
**Emulators** tab has the full list per kind of device.

| | PC (Windows, Mac, Linux, Steam Deck) | Android |
|---|---|---|
| GB, GBC, GBA, DS, N64, NES, SNES, Mega Drive, Master System, Game Gear | RetroArch | RetroArch |
| PS1 | DuckStation | RetroArch |
| GameCube, Wii | Dolphin | RetroArch (its Dolphin core, which keeps saves where Syncthing can reach them) |
| 3DS, PSP, PS2, Wii U, Switch | Azahar, PPSSPP, PCSX2, Cemu, Ryujinx | Azahar, PPSSPP, ARMSX2, Cemu, Eden |

RetroArch's cores: Gambatte (GB, GBC), mGBA (GBA), melonDS DS (DS), Mupen64Plus-Next (N64), FCEUmm (NES), Snes9x (SNES),
Genesis Plus GX (Mega Drive, Master System, Game Gear), and on Android PCSX-ReARMed (PS1) and Dolphin. PCs set up before
with melonDS, mGBA, VBA-M or Project64 keep working: the bridges still turn their saves into RetroArch's.

## Android

1. Install **Syncthing-Fork** (GitHub or F-Droid) and open it once.
2. Install the **Retro Cloud app** from the dashboard's Toolbox and sign in (you build it once for your hub:
   [android/README.md](../android/README.md)). Without the app, use **Add a device → Android → Set it up by hand**.
3. In the app: **This device → Set up this device**. It installs your emulators (RetroArch with all its cores, then
   Azahar, PPSSPP, ARMSX2, Eden and Cemu), adds the save folders in Syncthing-Fork and ticks each console off once its
   first save arrives.

Use RetroArch from retroarch.com, not the Play Store: the Play Store copy keeps its saves where no other app can reach.

### Your own phone over ADB (optional)

Android hides some emulators' saves from every app, Syncthing included (the standalone Dolphin app's GameCube saves:
the app's setup uses RetroArch's Dolphin core instead, which doesn't have this problem). For a phone that already uses
the Dolphin app, the hub can carry those saves itself over Android's **Wireless debugging**, and copy games and box art
to the phone:

1. In the setup wizard, tick **Your Android phone (over ADB)** and give its ADB serial and Syncthing device ID. Setup
   fetches Google's ADB tools into `C:\RetroCloud\platform-tools`.
2. On the phone: Settings → Developer options → **Wireless debugging** → **Pair device with pairing code**.
3. On the hub: `C:\RetroCloud\platform-tools\adb.exe pair <phone address>:<pairing port>` and type the code.
   `adb devices` shows the phone's serial.

The phone bridge then finds the phone by itself whenever it's on your Wi-Fi with Wireless debugging on (it only ever
works with the serial you gave it).

## Windows PCs

1. Install [Syncthing Windows Setup](https://github.com/Bill-Stewart/SyncthingWindowsSetup/releases).
2. Open `http://127.0.0.1:8384`, **Add Remote Device**, paste the code from **Add a device → Windows PC**, name it
   *Retro Cloud*, leave **Auto Accept** off, Save.
3. On the dashboard, type the first 7 characters of its ID and press **This is mine**, pick its consoles, then download
   and run the setup made for that PC. It makes Games, Saves and Emulators folders, adds them in Syncthing, finds or
   downloads each emulator and points it at its folder.

The Toolbox has more for PCs: **Match saves to games** (renames saves so each emulator finds them), **Retro Cloud folder
check** (fixes folders added in the wrong place), **Xbox controller setup**, **BIOS installer**, **Sign in all my
emulators** (RetroAchievements), **Send a report** (to the admin) and **Pokemon Stadium GB Transfer Pak**.

### Copying games straight to a PC, with Steam shortcuts (optional)

For your own PC, the hub can copy games straight into its game folders over SSH and add them to Steam with their art:

1. In the setup wizard, tick **A Windows PC (over SSH)**: its address, your Windows user name on it, and its games
   folder (one folder per console inside, named like your library's). Setup makes the hub's SSH key.
2. On that PC, open the dashboard, **Toolbox → Scripts → Let the hub copy games to this PC.bat**, and run it. It
   turns on Windows' own OpenSSH Server and lets in only the hub's key.
3. Its card on the ROMs tab turns on within a minute. **Steam emulators** (on the PC's settings) chooses what each
   console's games start with.

## Mac, Linux and Steam Deck

Install Syncthing (macOS: the Syncthing app; Linux: your package manager, then
`systemctl --user enable --now syncthing`; Steam Deck: **SyncThingy** from Discover), open `http://127.0.0.1:8384`,
add Retro Cloud with the code from **Add a device**, Auto Accept off, **This is mine** on the dashboard, then add each
offered folder at that console's emulator save folder. With EmuDeck, saves are under `~/Emulation/saves` and games go
in `~/Emulation/roms`.

## Knulli, Batocera and ROCKNIX handhelds

Syncthing is built in: switch it on (Knulli / Batocera: System settings → Services → Syncthing; ROCKNIX: Settings →
Network → Syncthing), open `http://<handheld address>:8384` from a PC, add Retro Cloud with the code, Auto Accept off,
**This is mine** on the dashboard, and add each offered folder at `/userdata/saves/<console>`.

To have the hub copy games and box art straight into its `/roms` folders (and update its game lists), tick **A
Knulli / Batocera / ROCKNIX handheld** in the setup wizard. The first time, the dashboard asks for its file share's
login (Knulli shows it in its network settings).

## Nintendo 3DS

A 3DS running [Luma3DS](https://github.com/LumaTeam/Luma3DS) 13.5 syncs its own saves (DS, GBA and 3DS games, Virtual
Console titles too), and games install over the air. Nothing to install on the 3DS but a few files on its SD card:

1. Put `retro-cloud-3ds-tools.zip` from the Releases page beside `Setup.bat` and run Setup (it installs the Retro
   Cloud 3DS module), and tick **A Nintendo 3DS** with its address on your Wi-Fi (give it a fixed address in your
   router).
2. On the dashboard: **Add a device → Nintendo 3DS** and follow the list: check Luma's version, download the SD card
   files made for that 3DS (with its own key: don't share them), unzip them onto the SD card, turn on **Enable loading
   external FIRMs and modules** in Luma's settings.
3. Leave it on Wi-Fi on the HOME Menu for a minute. **L + Down + SELECT → Retro Cloud** shows *Connected*.

Away from home it checks in through your public address, with Tailscale Funnel only (see
[remote-access.md](remote-access.md#a-3ds-away-from-home)).

Sending GBA games as their own HOME Menu titles uses gba2cia (in the same zip). HOME Menu icons for DS games and the
mGBA forwarders need `makerom` and `bannertool` (from their official releases) in `C:\RetroCloud\tools\yanbf`, and the
builds from the repo's *mGBA HOME Menu icons* and *DS forwarder with GBA* workflows; the dashboard says what's missing.

## Other people's devices

Everyone you add on the **Users** tab signs in with their own account and adds their own devices the same way. They
only ever get their own folders: the hub keeps each person's saves in `CloudSaves-Users\<person>` beside your saves
folder, lets only save files through from their devices (their games stay on their device), and shows them only
their own games and saves. Games reach the shared library only when they press **Back up to the library**.

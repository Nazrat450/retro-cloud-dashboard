# Installing Retro Cloud

Retro Cloud runs on one always-on Windows PC, **the hub**. Everything else (phones, PCs, handhelds, a 3DS) only runs
Syncthing, or nothing at all, and is added from the dashboard.

- [Before you start](#before-you-start)
- [Run the setup wizard](#run-the-setup-wizard)
- [What Setup does](#what-setup-does)
- [Sign in by itself](#sign-in-by-itself)
- [Saves or games on a NAS](#saves-or-games-on-a-nas)
- [Updating](#updating)
- [Changing a setting](#changing-a-setting)
- [Where everything is](#where-everything-is)
- [Forgot the admin password](#forgot-the-admin-password)
- [Installing by hand](#installing-by-hand)
- [Uninstalling](#uninstalling)

## Before you start

| You need | Why |
|---|---|
| Windows 10 (1809 or later) or Windows 11, on all the time | The dashboard and the save bridges run here |
| [Syncthing](https://syncthing.net), running | It carries the saves between the hub and every device. [Syncthing Windows Setup](https://github.com/Bill-Stewart/SyncthingWindowsSetup/releases) installs it to start with Windows |
| Python 3.10 or newer | Setup offers to install it (winget) if it isn't there |
| A folder for the saves | On the hub or a NAS. Back it up |
| Your ROM library (optional) | One folder per console. On the hub or a NAS |

## Run the setup wizard

1. Download Retro Cloud (**Code → Download ZIP** on GitHub) and unzip it, or `git clone` it.
2. Optional: put `retro-cloud-browser-cores.zip` from the repository's **Releases** page beside `Setup.bat`, for
   RetroAchievements while playing in the browser.
3. Double-click **`Setup.bat`** and say **Yes** to Windows' administrator question.
4. Follow the wizard in your browser.

![The wizard's first step](images/wizard-1-checks.png)

**Folders.** Pick where Retro Cloud is installed (`C:\RetroCloud` is fine), where the saves are kept, your ROM
library and the Toolbox folder. Browse, or type a path, including a network share like `\\nas\retro\Saves`. The wizard
looks inside your library and works out which folder holds which console; correct any it got wrong, or set a console to
*None* to leave it out.

![Folders](images/wizard-2-folders.png)

![The folder picker](images/wizard-folder-picker.png)

**You.** The admin account. The admin adds people and devices, and owns everything from before anyone else joined.
Each person gets their own account later, from the dashboard's **Users** tab.

**Away from home.** Optional; see [remote-access.md](remote-access.md).

**Devices.** Optional: devices the hub copies games to *directly*. You can skip this; every device's saves sync
through Syncthing anyway, and you add those from the dashboard. See [devices.md](devices.md).

![Devices](images/wizard-5-devices.png)

**Extras.** A [SteamGridDB](https://www.steamgriddb.com/profile/preferences/api) key for cartridge art, the browser
cores zip, and the Android app's signing fingerprint if you build the app yourself.

![Extras](images/wizard-6-extras.png)

**Install.** Review, press **Install**, and watch it go. When it's done, **Open the dashboard** and sign in.

![Done](images/wizard-8-done.png)

Then, on the dashboard: **Add a device** for each of your phones, PCs and handhelds (each kind has a step-by-step
guide), and add the other people from **Users**.

> Want to look before changing anything? `python install\wizard.py --dry-run` goes through every step and only writes
> the settings file it would use.

## What Setup does

`Setup.bat` checks for Python, asks for administrator rights and starts `install\wizard.py`. The wizard's Install step:

1. Runs [`install\install-hub.ps1`](../install/install-hub.ps1), which
   - copies the dashboard, bridges, Toolbox scripts and tools into the install folder (never touching
     `dashboard\data`),
   - fetches RetroAchievements' official `RAHasher.exe` (for matching disc games),
   - registers the dashboard and the save bridges as Windows scheduled tasks that start when you sign in and restart
     themselves if they stop,
   - opens the dashboard's port (8790) and the 3DS check-in port (5010) to your **local network only**,
   - if your saves or games are on a network share, turns off Windows' SMB metadata cache (stale timestamps from it can
     fool the bridges; takes effect after a restart).
2. Writes your answers to `<install>\dashboard\data\hub-config.json`.
3. Puts the Toolbox scripts in `<Toolbox>\Scripts`, where the dashboard offers them for download.
4. Makes the admin account (its password is stored as an scrypt hash).
5. Saves the SteamGridDB key, unpacks the browser cores, makes the hub's SSH key (if a PC gets games over SSH) and
   fetches Google's ADB tools (if a phone does).
6. Starts everything and waits for the dashboard to answer.

The dashboard creates one save folder per console inside your saves folder, and a matching Syncthing folder on the hub,
the first time it runs.

## Sign in by itself

The dashboard and bridges run in your Windows session, so the hub has to be signed in after every restart (a power cut,
a Windows update). Make it sign in by itself:

1. Press **Win + R**, type `netplwiz`, press Enter.
2. Untick **Users must enter a user name and password to use this computer** and press OK. (If the box isn't there:
   Settings → Accounts → Sign-in options → turn off *For improved security, only allow Windows Hello sign-in*.)
3. Type your password twice.

Also set the PC to never sleep (Settings → System → Power) and, in its BIOS, to turn on after a power cut.

## Saves or games on a NAS

- Use the **network path** (`\\nas\share\...`), not a mapped drive letter: scheduled tasks don't see mapped drives.
- Windows has to remember the share's login for your account: open the share once in File Explorer and tick
  **Remember my credentials**, or run `cmdkey /add:nas /user:<user> /pass` in a terminal (it asks for the password).
- Setup turns off the SMB metadata cache for you when a folder is on a share; restart the hub once afterwards.
- If the hub can start before the NAS after a power cut, nothing breaks: the bridges wait and Syncthing's folders are
  re-checked every cycle.

## Updating

1. Download the newer Retro Cloud (or `git pull`).
2. Run `Setup.bat` again: your answers are filled in; press through to **Install**.

Or, without the wizard, from an administrator PowerShell in the repo:
`powershell -ExecutionPolicy Bypass -File install\install-hub.ps1 -Target C:\RetroCloud`.
Running bridges notice their new files and restart themselves; the dashboard does too.

## Changing a setting

Run `Setup.bat` again and change the answer. Or edit `<install>\dashboard\data\hub-config.json` (the dashboard
restarts itself when it changes). Everything in it overrides the defaults in `dashboard\config.json`; a section that's an
object in both (like `library`) is merged one level deep. See [hubsettings.py](../dashboard/hubsettings.py).

## Where everything is

| Where | What |
|---|---|
| `C:\RetroCloud\dashboard\data\hub-config.json` | Your hub's settings (from the wizard) |
| `C:\RetroCloud\dashboard\data\` | Accounts, sessions, history, box art cache, records. **Back this up** with your saves |
| `C:\RetroCloud\dashboard\data\logs\dashboard.log` | The dashboard's log (also shown on its Problems list) |
| `C:\RetroCloud\*.log`, `*.state.json` | Each bridge's log and memory |
| `<saves>\<console folder>\` | Each console's saves (one Syncthing folder each) |
| `<saves>\_backups\`, `_conflicts\`, `_slots\` | Replaced saves, held conflicts, save slots |
| `<saves>\..\CloudSaves-Users\<person>\` | Everyone else's saves (one folder each) |
| `<Toolbox>\` | Downloads offered on the dashboard's Toolbox |

## Forgot the admin password

On the hub, in a terminal in the install folder:

```
python tools\people.py reset --email you@example.com
```

It asks for a temporary password; sign in with it and choose a new one. `python tools\people.py list` shows everyone.

## Installing by hand

Everything the wizard does can be done by hand:

1. Write your hub's settings, `hub-config.json`, from this example:

   ```json
   {
     "nasRoot": "D:/Retro Cloud/Saves",
     "backupRoot": "D:/Retro Cloud/Saves/_backups",
     "syncthing": { "configXml": "C:/Users/you/AppData/Local/Syncthing/config.xml", "url": "http://127.0.0.1:8384" },
     "toolbox": { "root": "D:/Retro Cloud/Toolbox" },
     "library": { "root": "D:/Games" },
     "libraryFolders": { "gba": "Game Boy Advance", "nds": "Nintendo DS" },
     "public": { "url": "" }
   }
   ```
2. From an administrator PowerShell: `powershell -ExecutionPolicy Bypass -File install\install-hub.ps1 -NoStart`,
   then copy `hub-config.json` into `C:\RetroCloud\dashboard\data\`.
3. Make the admin: `python C:\RetroCloud\tools\people.py add --name You --email you@example.com --admin`.
4. Start it: `Get-ScheduledTask 'RetroCloud *' | Start-ScheduledTask`.

## Uninstalling

From an administrator PowerShell:

```powershell
Get-ScheduledTask 'RetroCloud *' | Unregister-ScheduledTask -Confirm:$false
Get-NetFirewallRule -DisplayName 'Retro Cloud*' | Remove-NetFirewallRule
```

Then delete the install folder. Your saves folder, library and Toolbox are left as they are; remove the Syncthing
folders from Syncthing's own page if you no longer want them.

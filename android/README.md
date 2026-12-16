# Retro Cloud app for Android

The dashboard as an Android app: a Trusted Web Activity (Google's androidbrowserhelper), so it's the site full screen
in Chrome with its own icon, or a web view inside the app where there's no Chrome. Nothing in it changes when the
dashboard changes, so it only needs building again for a new icon, name or address, or a change to This device.

**This device** (`src/main/java/.../DeviceActivity.java`, first in the app's menu, above Saves) is the one native
screen. It asks once for "All files access", finds the console folders on the device (internal storage and SD cards;
the folder names come from the dashboard's `DEVICE_FOLDERS`), shows the games in them and the hub's games with their case
art, and downloads the hub's games straight into the right folder (resuming a cut-off download, the cover saved to the
folder's `art/` for Daijishō). It signs in with a key the dashboard hands it when it's opened from the menu
(`/api/device/key`); that key only opens `/api/device/...`. Touch and controller both work: D-pad or stick to move,
A open, B back, L / R console (in an opened game, its tabs), Y what's shown, X search. Afterwards the game list app has
to look again (Daijishō: open the console and tap Sync); there's no way for another app to make it.

**RetroAchievements** (`Achievements.java`), from the hub's `/api/device/ra/me`, `/ra/games` and `/ra/game?gid=`
once the person has linked it on the dashboard (Your account): their points in the head, each case's "got/all" in
gold, and an opened game's Achievements tab (beside On this device; L / R) with every achievement and its badge. The
answers are kept in the app's files (`ra/`), the badges in `badges/` (fetched the first time a game's tab opens), so a
game opened once shows them offline. Each row tags a missable, progression or finishing achievement and says how
many of the game's players have it (a rare one, under 5%, has a gold edge); Order (tap it, A, left / right on it, or Y)
puts them in RetroAchievements' order, unlocked first, rarest or most points, kept for next time. Linked, with missable
ones not got yet, a gold line above the list says how many; tapping it (A, or X) puts those first. Under Order, Open on
RetroAchievements (the game's `url`) and, when the hub has one, Guide (its `guide`) open in the browser (the D-pad
reaches them like Order). On the Duo the game picked on This device fills the top screen with its achievements, over
the page; there, up from the top of the list rings the links, left / right moves between them and A opens one.

**Sign in my emulators** (`EmulatorLoginActivity`, `EmulatorLogin.java`; This device's round button, its points, or
a game's Achievements tab) signs every emulator here in to RetroAchievements with one login, EmuDeck-style. The login
is RetroAchievements' connect token, never the password: first the hub's (`GET /api/device/ra/connect`, left there by
any of the person's devices); without one, the person signs in once (the password goes straight to RetroAchievements'
`login2`, is never kept, logged or sent to the hub, and its field is emptied at once) or takes the login Dolphin
already has, and the token goes to the hub (`POST /api/device/ra/connect`) so no other device asks. The token is only
in memory in the app. Sign in all then merges it into each emulator's own files (only the login's lines change),
reached only the ways Android offers: Dolphin through its own shared folder (its DocumentsProvider, handed over once in
Android's folder picker); PPSSPP (`PSP/SYSTEM`), sideloaded RetroArch (a core override per core in
`RetroArch/config/<core>/`, to be checked in a game on each device) and ARMSX2 (its data folder) through All files
access, or a folder handed over when there's none. The folders handed over are kept, so after the first time it's one
button. What no app can reach without root (DuckStation, NetherSX2, melonDS, WatermelonDS, a Play Store RetroArch:
their settings are in Android/data) gets an Open it button, the one line to follow, and a Done tick. Close the
emulators first: one left open writes its old settings back as it closes. Hardcore comes with the login (the hub's
`hardcore`: true, false, or null to leave each emulator as it is) and is written beside it (RetroArch's
`cheevos_hardcore_mode_enable`, Dolphin's `HardcoreEnabled`, PPSSPP's `AchievementsChallengeMode`, ARMSX2's
`ChallengeMode`); DuckStation, NetherSX2 and melonDS's line says to set it. Each time the screen has looked (and after
Sign in all), how each emulator stands goes to the hub (`POST /api/device/ra/status`, with the Syncthing device id this
device registered with; never the token). A file that already has the login isn't written again.

**Signed in again by itself** (`EmulatorLogin.again`): each time This device or the Duo's screen comes to the front (at
most every 10 minutes, in the background, quiet when anything goes wrong), a device that was set up (`setup.device`)
asks the hub for the login. When its stamp (`<at>|<hardcore>`: when the login was kept on the hub, and Hardcore) isn't
the one noted after this device's emulators were last signed in (`cheevos.stamp`; a newly set-up device has none), it
does what Sign in all does, through the same code, for the emulators that need nobody: not the ones whose folder
hasn't been handed over yet, nor the ones signed in by hand. Then it notes the stamp, sends the status report, and when
any emulator changed, a toast says "Signed 4 emulators in to RetroAchievements". The ones still waiting on the person
aren't asked about: the dashboard shows them from the report.

**Alerts**: `ConflictJob` looks every 15 minutes or so (Android's JobScheduler, with the app's key) for saves to choose
between (`/api/device/conflicts`) and for achievements unlocked since its last look (`/api/device/ra/unlocks?since=`,
the newest time seen kept in the app's settings; the first look only notes it), and for friends who passed you in one
of your games (the same answer's `passes`). Each gets a notification, in its own
channel (Saves to choose between, Achievement alerts). The dashboard's More › Save alerts hands over the key
(`intent://notify`, `KeyActivity`) and Android asks once whether the app may show notifications; More › Achievement
alerts does the same with `S.achievements=on`, or `S.achievements=off` to stop them. Achievement alerts are on unless
switched off, while RetroAchievements is linked.

The dashboard offers it in the Toolbox (Apps): download it on the device, or send it to an Android device. A device the
hub reaches over ADB gets it installed there and then; one reached through its Syncthing ROMs folder gets the APK in
that folder (`Retro Cloud app/Retro Cloud.apk`) for its owner to tap.

## Building

- `python android/make_icons.py` draws the icons (here and in `dashboard/static/`).
- `android/local.properties`: `sdk.dir=C:/Users/<you>/AppData/Local/Android/Sdk`.
- `android/local.properties`: also `retrocloud.host=<your hub's public address>` (no `https://`), the address the
  setup wizard gave your hub (Tailscale Funnel or Cloudflare Tunnel, see `docs/remote-access.md`). The app opens that
  site, so each hub builds its own copy. (Or pass `-Pretrocloud.host=...` to Gradle.)
- Make a signing key once, kept somewhere safe outside the repo:
  `keytool -genkeypair -v -keystore retrocloud.jks -alias retrocloud -keyalg RSA -keysize 4096 -validity 10000`
- `android/keystore.properties` (never committed): `storeFile`, `storePassword`, `keyAlias`, `keyPassword`.
  **Every build must be signed with the same key**: Android won't update the app with another one.
- Tell the hub the key's fingerprint, so Chrome opens the app without an address bar: run
  `keytool -list -v -keystore retrocloud.jks -alias retrocloud`, copy the `SHA256:` line, and add it to
  `androidApp.fingerprints` in the hub's `dashboard/data/hub-config.json` (the wizard's "Android app" step does this).
  The hub serves it as `/.well-known/assetlinks.json`.
- Build with Gradle 9.6 and JDK 17+: `gradle assembleRelease` in `android/` (the Android Gradle plugin is 9.5.1).
- Put `app/build/outputs/apk/release/app-release.apk` in the hub's toolbox folder as `Android\Retro Cloud.apk`, with a
  `Retro Cloud.json` beside it: `{"version": "<versionName>"}`. Raise `versionCode`/`versionName` in `app/build.gradle`
  and the json's `version` together for each new build.

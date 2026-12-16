# RetroAchievements

Retro Cloud shows each person's [RetroAchievements](https://retroachievements.org) progress beside their games and
saves, and signs their emulators in for them. Everything goes through RetroAchievements' own website API and each
person's own account; nothing is ever unlocked or sent on anyone's behalf.

## Linking an account

Each person links their own account under **Your account → RetroAchievements**: their RetroAchievements username and
**Web API key** (retroachievements.org → Settings → Keys). The key is encrypted with Windows' own data protection
(DPAPI) in `dashboard\data\ra\accounts.json` and never leaves the hub.

Then:

- their points sit under their name, and the **Achievements** tab lists every game they've earned in, with an awards
  shelf and a yearly review;
- every ROM and save gets an **Achievements** tab: each achievement with its badge, how rare it is, missable and
  progression tags, beaten and mastered marks, leaderboards next to friends', and a link to the set's guide;
- Saves and ROMs show a trophy line per game; **Continue playing** shows progress and what's next;
- **Friends** shows each friend's progress, compares games achievement by achievement, and has a feed of unlocks
  (with "passed you" moments and a weekly recap). A *Friends can see my achievements* switch hides someone.

## How games are matched

By the hash RetroAchievements uses: cartridges are hashed by the dashboard itself; disc games by RetroAchievements'
`RAHasher.exe` (Setup fetches it into `C:\RetroCloud\tools\ra`; a Problem with an *Install* button appears if it's
missing). Each hash is looked up in that console's game list. By name only as a fallback (never for a ROM hack).
**Fix the match** on a game's tab sets it by hand, and when your copy isn't one RetroAchievements supports, the tab
lists the versions that are. **Send to a device** prefers a supported copy.

The admin's **Check every game's match** list shows guesses, hacks and missing sets.

One worker on the hub does all the talking to RetroAchievements: at most one request a second, a profile check every 10
minutes for people who are online (3 hours otherwise), game lists weekly, and old ROMs' hashes at night (02:00-06:00).
It backs off when RetroAchievements is down. Pages only read what's stored.

## Signing emulators in

Sign in once (**Your account → Your emulators' login**) and every device can sign its emulators in with it:

- **Android**: the Retro Cloud app's *This device → Sign in my emulators* writes the login into each emulator it can
  reach (RetroArch, Dolphin, PPSSPP, ARMSX2...) and says what to do for the ones Android won't let it reach.
- **Your PC over SSH**: from its device settings, the hub runs *Sign in all my emulators* on it.
- **Any other Windows PC**: run **Sign in all my emulators** from the Toolbox and type the one-time code the dashboard
  shows (10 minutes, once) instead of a password.

The login kept is RetroAchievements' connect token, never a password. One **Hardcore** choice goes to every emulator.
Each device's card shows how many of its emulators are signed in; the kept login is checked weekly (a Problem appears
if it stops working); after a password change, the new login reaches the PCs the hub can reach at once and the app's
devices the next time they open. The Toolbox's **RetroAchievements sign-in check** shows which emulators on a PC are
signed in (it only reads).

## Achievements while playing in the browser

The browser player can unlock achievements as you play, with RetroArch's own achievement code (rcheevos), its memory
maps and its pop-ups. It needs the browser cores built with achievements switched on:

1. Download `retro-cloud-browser-cores.zip` from the Releases page.
2. Put it beside `Setup.bat` and run Setup again (or choose it in the wizard's Extras step).

Without them, games still play in the browser, just without achievements there. The cores are built by
[tools/ra-cores/build.sh](../tools/ra-cores/build.sh) (emscripten, EmulatorJS's RetroArch with `HAVE_CHEEVOS`); see
[development.md](development.md#the-browser-cores) to build them yourself. The hub relays the player's requests to
RetroAchievements with the person's own login (`/api/ra/web`), so their token never reaches the browser.

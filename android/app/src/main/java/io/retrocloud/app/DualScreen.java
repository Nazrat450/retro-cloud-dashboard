package io.retrocloud.app;

import android.content.Context;
import android.hardware.display.DisplayManager;
import android.os.Build;
import android.view.Display;

import java.util.Locale;

/**
 * The one check for the two-screen layout: a second screen built into a known dual-screen console (the Retroid Pocket
 * Duo; the AYN Thor would be added the same way). Phones, tablets and one-screen handhelds keep the one-screen app, and
 * so does a phone with a TV, a monitor or a cast screen attached: the console has to be on the list as well as have a
 * second screen. "duo" in the app's setup isn't used for this: it covers every Retroid, AYN and Anbernic handheld, and
 * most of those have one screen.
 */
final class DualScreen {
    private DualScreen() {}

    /** A console with two screens of its own. The Android emulator counts too, so the layout can be tried on one with a
     *  second display added (no one runs Retro Cloud on the emulator otherwise). */
    static boolean console() {
        String m = (Build.MANUFACTURER + " " + Build.BRAND + " " + Build.MODEL + " " + Build.DEVICE).toLowerCase(Locale.ROOT);
        if (m.contains("retroid") && m.contains("duo")) return true;
        return "ranchu".equals(Build.HARDWARE) || "goldfish".equals(Build.HARDWARE);
    }

    /** The second screen to put the bottom half on, or null: the one-screen layout. */
    static Display second(Context c) {
        if (Build.VERSION.SDK_INT < 26 || !console()) return null;   // a window on another screen needs Android 8
        DisplayManager dm = c.getSystemService(DisplayManager.class);
        Display pick = null;
        for (Display d : dm.getDisplays()) {
            if (d.getDisplayId() == Display.DEFAULT_DISPLAY || !d.isValid() || d.getState() == Display.STATE_OFF) continue;
            if ((d.getFlags() & Display.FLAG_PRIVATE) != 0) continue;   // another app's own screen (screen recording, casting)
            // a built-in screen before anything plugged in
            boolean plugged = (d.getFlags() & Display.FLAG_PRESENTATION) != 0;
            if (pick == null || (pick.getFlags() & Display.FLAG_PRESENTATION) != 0 && !plugged) pick = d;
        }
        return pick;
    }
}

package io.retrocloud.app;

import android.app.Activity;
import android.os.Build;
import android.view.Display;

import androidx.webkit.JavaScriptReplyProxy;

import java.lang.ref.WeakReference;

/**
 * The two screens' pages talk through here: whatever one posts with rcDuo.postMessage arrives in the other's
 * rcDuo.onmessage ("the ROMs grid picked Fable II"). Only the hub's own pages get rcDuo at all (DuoScreen offers it to
 * the hub's address only), and only their top-level page, not a frame inside them. Called on the main thread.
 */
final class DuoBus {
    private DuoBus() {}

    private static JavaScriptReplyProxy top, bottom;
    private static WeakReference<DuoScreen> topScreen = new WeakReference<>(null), bottomScreen = new WeakReference<>(null);
    private static String lastToTop;   // what the top screen last showed, for a top page that loads (again) later
    private static WeakReference<Activity> ownBottom = new WeakReference<>(null);   // This device, Set up this device
    private static boolean onTop;   // the controller is on the top screen (L3 / R3, or the D-pad past the edge, swaps)

    static void screen(DuoScreen s) {
        if (s.top()) topScreen = new WeakReference<>(s); else bottomScreen = new WeakReference<>(s);
    }

    static DuoScreen other(DuoScreen s) { return (s.top() ? bottomScreen : topScreen).get(); }
    static DuoScreen topScreen() { return topScreen.get(); }
    static DuoScreen bottomScreen() { return bottomScreen.get(); }

    /** A message from one screen's page. "hello" is a page that has (re)loaded: its own way back. */
    static void from(DuoScreen s, String msg, JavaScriptReplyProxy reply) {
        if ("hello".equals(msg)) {
            if (s.top()) { top = reply; if (lastToTop != null) reply.postMessage(lastToTop); }
            else bottom = reply;
            tellFocus();
            return;
        }
        if (SWAP.equals(msg)) { swap(); return; }   // the D-pad went past the edge of a page
        if (s.top()) { if (bottom != null) bottom.postMessage(msg); }
        else toTop(msg);
    }

    /** Something for the top screen to show (the bottom page's picks, or the app's own "solo" switch). */
    static void toTop(String msg) {
        lastToTop = msg.startsWith("{\"t\":\"solo\"") ? lastToTop : msg;
        if (top != null) top.postMessage(msg);
    }

    /** One of the app's own screens (This device, Set up this device) shown on the bottom screen, or gone again. It
     *  isn't "another app on the bottom screen": the top screen doesn't stand in for the bottom one meanwhile (that
     *  showed the whole app twice), it follows what's picked there, and the controller's buttons go to it. */
    static void ownScreen(Activity a, boolean shown) {
        if (!onSecond(a)) return;
        if (shown) ownBottom = new WeakReference<>(a);
        else if (ownBottom.get() == a) ownBottom.clear();
        DuoScreen t = topScreen.get();
        if (t instanceof DuoActivity) ((DuoActivity) t).bottomShown(false);
        if (!shown) {
            toTop("{\"t\":\"home\"}");
            topAchievements(null, null, null);
        }
    }

    /** This device on the bottom screen has a game picked: its RetroAchievements fill the top screen (DuoActivity),
     *  over the page, while it has some. gid null: the page again. */
    static void topAchievements(String gid, String name, String console) {
        DuoScreen t = topScreen.get();
        if (t instanceof DuoActivity) ((DuoActivity) t).achievements(gid, name, console);
    }

    static Activity ownBottom() { return ownBottom.get(); }

    /** Where the bottom screen opens next (a notification's game page), or goes now if it's already open. */
    static String bottomHash = "";

    static void bottomGo(String hash) {
        DuoScreen b = bottomScreen();
        if (b != null && b.web != null) b.web.loadUrl(b.home() + hash);
        else bottomHash = hash;
    }

    static boolean onSecond(Activity a) {
        Display d = Build.VERSION.SDK_INT >= 30 ? a.getDisplay() : a.getWindowManager().getDefaultDisplay();
        return d != null && d.getDisplayId() != Display.DEFAULT_DISPLAY && topScreen.get() != null;
    }

    static final String SWAP = "{\"t\":\"swap\"}";

    static boolean onTop() { return onTop && topScreen.get() != null; }

    /** The controller moves to the other screen: L3 or R3, or the D-pad past the top or bottom edge of a page. The
     *  screen it's on shows the focus ring; the other one lets go of it. */
    static void swap() {
        onTop = !onTop && topScreen.get() != null;
        if (!onTop && topScreen.get() instanceof DuoActivity) ((DuoActivity) topScreen.get()).achievementsLeft();
        tellFocus();
    }

    private static void tellFocus() {
        String on = "{\"t\":\"focus\",\"on\":";
        if (top != null) top.postMessage(on + onTop + "}");
        if (bottom != null) bottom.postMessage(on + (!onTop) + "}");
    }

    /** A controller button, by its number in the standard layout: pressed in the page of the screen the controller is
     *  on (the bottom one to start with), or the top one while the bottom screen is busy (an emulator on it). */
    static void press(int button) {
        if (button == 10 || button == 11) { swap(); return; }
        DuoScreen t0 = topScreen.get();
        if (onTop && t0 instanceof DuoActivity && ((DuoActivity) t0).achievementsPress(button)) return;   // up and down its achievements, Y its order
        if (onTop && t0 != null) { t0.js("window.rcAppPress&&rcAppPress(" + button + ")"); return; }
        if (ownBottom.get() != null) return;   // the app's own screen on the bottom one takes the controller itself
        DuoScreen b = bottomScreen.get(), t = topScreen.get();
        DuoScreen to = b != null && b.isShown() ? b : t;
        if (to != null) to.js("window.rcAppPress&&rcAppPress(" + button + ")");
    }

    static void forget(DuoScreen s) {
        if (s.top()) { if (topScreen.get() == s) { topScreen.clear(); top = null; } }
        else if (bottomScreen.get() == s) { bottomScreen.clear(); bottom = null; }
    }
}

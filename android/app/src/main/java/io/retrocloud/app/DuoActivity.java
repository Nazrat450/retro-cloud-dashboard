package io.retrocloud.app;

import android.app.ActivityOptions;
import android.content.Intent;
import android.net.Uri;
import android.hardware.display.DisplayManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Display;
import android.view.View;
import android.view.ViewGroup;
import android.widget.FrameLayout;

/**
 * The Duo's top screen, and the app on a dual-screen console: it opens the bottom screen (DuoBottomActivity) on the
 * second display and keeps an eye on it. While the bottom screen is gone (switched off) or covered (an emulator using
 * it), this screen shows the ordinary one-screen app; it goes back to two screens when the bottom one is free again.
 * While This device is on the bottom screen, the game picked there that RetroAchievements has fills this one with its
 * achievements (Achievements.Panel, over the page).
 */
public class DuoActivity extends DuoScreen {
    private final Handler main = new Handler(Looper.getMainLooper());
    private DisplayManager displays;
    private Boolean solo;   // what the top page was last told (null: nothing yet)
    private Achievements.Panel cheevos;

    private final DisplayManager.DisplayListener watch = new DisplayManager.DisplayListener() {
        @Override public void onDisplayAdded(int id) { check(); }
        @Override public void onDisplayRemoved(int id) { check(); }
        @Override public void onDisplayChanged(int id) { check(); }
    };

    @Override
    boolean top() { return true; }

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        // the page, with room over it for a game's achievements
        FrameLayout f = new FrameLayout(this);
        ((ViewGroup) web.getParent()).removeView(web);
        f.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        cheevos = new Achievements.Panel(this);
        cheevos.setBackgroundColor(DeviceActivity.BG);
        float dp = getResources().getDisplayMetrics().density;
        cheevos.setPadding(Math.round(32 * dp), Math.round(24 * dp), Math.round(32 * dp), 0);
        cheevos.setVisibility(View.GONE);
        f.addView(cheevos, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(f);
        displays = getSystemService(DisplayManager.class);
        displays.registerDisplayListener(watch, main);
        follow(getIntent());
        openBottom();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        follow(intent);
    }

    /** Opened for a game (a save conflict's notification, #game=...): the bottom screen goes to its page. */
    private void follow(Intent i) {
        Uri d = i == null ? null : i.getData();
        String f = d == null ? null : d.getEncodedFragment();
        if (f != null && f.startsWith("game=")) DuoBus.bottomGo("#" + f);
    }

    /** The game picked on This device below: its achievements here while RetroAchievements has it (and while the hub
     *  is still finding them); the page underneath for any other game. gid null: the page. */
    void achievements(String gid, String name, String console) {
        if (gid == null) {
            cheevos.close();
            cheevos.setVisibility(View.GONE);
            return;
        }
        // a game not known to have any (a 3DS game, or not asked about yet): the page until the hub says
        if (Achievements.count(gid) == null) cheevos.setVisibility(View.GONE);
        cheevos.reveal();   // on show as soon as it has any: the badges come with it
        cheevos.open(gid, name, console, yes -> cheevos.setVisibility(yes ? View.VISIBLE : View.GONE));
    }

    /** The controller went back to the bottom screen: no link stays ringed here. */
    void achievementsLeft() {
        cheevos.unring();
    }

    /** The controller on this screen with achievements on it: up and down go through them, Y (or left / right) puts
     *  them in another order, X the missable ones not got first. Up from the top of the list rings the game's links
     *  (Open on RetroAchievements, Guide): left / right between them, A opens one, down back to the list. */
    boolean achievementsPress(int button) {
        if (cheevos.getVisibility() != View.VISIBLE) return false;
        if (cheevos.ringed()) {
            if (button == 0) return cheevos.openRinged();
            if (button == 14 || button == 15) cheevos.ring(button == 15 ? 1 : -1);
            else if (button == 13) cheevos.unring();
            else if (button != 12) return achievementsOther(button);
            return true;
        }
        if (button == 12 && cheevos.atTop() && cheevos.ring(0)) return true;
        return achievementsOther(button);
    }

    private boolean achievementsOther(int button) {
        if (button == 12 || button == 13) cheevos.step(button == 13 ? 1 : -1);
        else if (button == 3 || button == 14 || button == 15) cheevos.cycle(button == 14 ? -1 : 1);
        else if (button == 2) return cheevos.missableFirst();
        else return false;
        return true;
    }

    /** The bottom screen on the second display, unless it's already there. */
    private void openBottom() {
        Display d = DualScreen.second(this);
        if (d == null || DuoBus.bottomScreen() != null) return;
        Intent i = new Intent(this, DuoBottomActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_MULTIPLE_TASK);
        startActivity(i, ActivityOptions.makeBasic().setLaunchDisplayId(d.getDisplayId()).toBundle());
    }

    /** The second display came, went, or was switched on or off. */
    private void check() {
        if (DualScreen.second(this) == null) {
            DuoScreen b = DuoBus.bottomScreen();
            if (b != null) b.finish();
            solo(true);
        } else {
            openBottom();
            bottomShown(DuoBus.bottomScreen() != null && DuoBus.bottomScreen().isShown());
        }
    }

    /** Told by the bottom screen when it's on show or hidden (another app on it). Wait a moment before switching: the
     *  bottom screen is briefly hidden as it opens and when the app comes back from the home screen. */
    void bottomShown(boolean shown) {
        main.removeCallbacksAndMessages(null);
        main.postDelayed(() -> {
            DuoScreen b = DuoBus.bottomScreen();
            solo(!(b != null && b.isShown() || DuoBus.ownBottom() != null) && isShown());
        }, shown ? 0 : 700);
    }

    private void solo(boolean on) {
        if (solo != null && solo == on) return;
        solo = on;
        DuoBus.toTop("{\"t\":\"solo\",\"on\":" + on + "}");
    }

    @Override
    protected void onStart() {
        super.onStart();
        openBottom();   // closed while the app was away (Android reclaims it), or the app came back from the home screen
    }

    @Override
    protected void onResume() {
        super.onResume();
        EmulatorLogin.again(this);   // as This device does: the emulators signed in again when the login changed
    }

    @Override
    protected void onDestroy() {
        displays.unregisterDisplayListener(watch);
        main.removeCallbacksAndMessages(null);
        DuoScreen b = DuoBus.bottomScreen();
        if (isFinishing() && b != null) b.finish();   // the app closed: both screens go
        super.onDestroy();
    }
}

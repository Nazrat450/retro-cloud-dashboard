package io.retrocloud.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.graphics.PixelFormat;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Environment;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.WindowManager;
import android.widget.TextView;

import java.io.File;
import java.util.ArrayList;

/**
 * Hands RetroArch its cores one after another. Each hand-over opens RetroArch on top (its CoreSideloadActivity copies
 * the core in, then starts its game screen), which leaves this app in the background, where Android freezes it and
 * won't let it open the next one. A foreground service isn't frozen, and the small progress card it shows over other
 * apps ("Display over other apps", switched on once) is what lets it open RetroArch for each core. When it's done it
 * brings Set up this device back.
 */
public class CoreInstallService extends Service {
    static final String EXTRA_PKG = "pkg", EXTRA_CORES = "cores", EXTRA_THEN = "then";
    private static final long WARM_UP_MS = 15000, EACH_MS = 5000, READY_MS = 3 * 60 * 1000;

    private final Handler main = new Handler(Looper.getMainLooper());
    private TextView card;
    private ArrayList<String> cores;
    private String pkg;
    private Intent then;   // Set up my emulators: the guide for the other emulators, started once the cores are in
    private int done;
    private long started;

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null || card != null) return START_NOT_STICKY;
        pkg = intent.getStringExtra(EXTRA_PKG);
        cores = intent.getStringArrayListExtra(EXTRA_CORES);
        then = Build.VERSION.SDK_INT >= 33 ? intent.getParcelableExtra(EXTRA_THEN, Intent.class) : intent.getParcelableExtra(EXTRA_THEN);
        if (pkg == null || cores == null || cores.isEmpty()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel("setup", "Setting up", NotificationManager.IMPORTANCE_LOW));
        Notification n = new Notification.Builder(this, "setup").setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle("Installing RetroArch's cores").setOngoing(true).build();
        if (Build.VERSION.SDK_INT >= 34) startForeground(7, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        else startForeground(7, n);
        showCard("Getting RetroArch ready…");
        // a RetroArch never opened has no cores folder yet: it makes it on its first start
        Intent open = getPackageManager().getLaunchIntentForPackage(pkg);
        if (open != null) startActivity(open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        started = SystemClock.uptimeMillis();
        main.postDelayed(this::waitReady, open != null ? 2000 : 0);
        return START_NOT_STICKY;
    }

    /** A RetroArch opened for the first time asks for its storage ("You need to grant access…": OK, then Allow) and
     *  only makes its folders, cores included, once it has it. Cores handed over before then are lost ("Destination
     *  directory doesn't exist", seen on TestEmu3), so wait for that, and for its first start to settle. */
    private void waitReady() {
        PackageManager pm = getPackageManager();
        int target = 0;
        try {
            target = pm.getApplicationInfo(pkg, 0).targetSdkVersion;
        } catch (PackageManager.NameNotFoundException ignored) {
            // gone: it times out below and says so
        }
        // RetroArch's newer builds (made for Android 11 and up, the ones Play Protect doesn't stop) ask for All files
        // access instead of the old storage permission, which another app can't read: once it has it, it makes its own
        // folders (playlists, thumbnails…) in RetroArch/, which is the sign. Older builds still have the old permission.
        boolean modern = target >= 30;
        boolean allowed = modern ? new File(Environment.getExternalStorageDirectory(), "RetroArch/playlists").isDirectory()
                : pm.checkPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE, pkg) == PackageManager.PERMISSION_GRANTED
                || pm.checkPermission(android.Manifest.permission.READ_EXTERNAL_STORAGE, pkg) == PackageManager.PERMISSION_GRANTED;
        boolean made = new File(Environment.getExternalStorageDirectory(), "RetroArch").isDirectory();
        long waited = SystemClock.uptimeMillis() - started;
        if (allowed && made && waited >= WARM_UP_MS) {
            next();
            return;
        }
        if (waited > READY_MS) {
            finish("RetroArch hasn't been allowed its storage yet: open it, tap OK, then " + (modern ? "turn on All files access" : "Allow")
                    + ", and tap Set up RetroArch for me again.");
            return;
        }
        setCard(allowed ? "Getting RetroArch ready…" : modern ? "RetroArch is asking for its storage: tap OK, then turn on All files access and come back"
                : "RetroArch is asking for its storage: tap OK, then Allow");
        main.postDelayed(this::waitReady, 1000);
    }

    private void next() {
        if (done >= cores.size()) {
            GuideService.markDone(this, "retroarch");
            finish("RetroArch is set up: " + cores.size() + " cores installed, and its saves go in Retro Cloud/Saves. Play any game and save once.");
            return;
        }
        String core = cores.get(done++);
        setCard("Installing RetroArch's cores: " + done + " of " + cores.size());
        try {
            startActivity(new Intent().setComponent(new ComponentName(pkg, RetroArchSetup.SIDELOAD))
                    .putExtra("LIBRETRO", core).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        } catch (Exception ex) {
            finish("This RetroArch can't take cores from other apps: in it, Load Core → Install or Restore a Core, and tap each one.");
            return;
        }
        main.postDelayed(this::next, EACH_MS);
    }

    private void finish(String msg) {
        Hub.prefs(this).edit().putString("setup.ra", msg).apply();
        // the guide takes over while this card still shows (a card on screen is what lets it start from the background)
        if (then != null) startForegroundService(then);
        else startActivity(new Intent(this, SetupActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT));
        hideCard();
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    private void showCard(String text) {
        float dp = getResources().getDisplayMetrics().density;
        card = new TextView(this);
        card.setText(text);
        card.setTextSize(15);
        card.setTypeface(Typeface.DEFAULT_BOLD);
        card.setTextColor(0xffece8f6);
        card.setPadding(Math.round(18 * dp), Math.round(12 * dp), Math.round(18 * dp), Math.round(12 * dp));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xee1c1926);
        bg.setCornerRadius(16 * dp);
        bg.setStroke(Math.round(2 * dp), 0xff9b7be0);
        card.setBackground(bg);
        WindowManager.LayoutParams lp = new WindowManager.LayoutParams(WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.WRAP_CONTENT, WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE, PixelFormat.TRANSLUCENT);
        lp.gravity = Gravity.TOP | Gravity.CENTER_HORIZONTAL;
        lp.y = Math.round(24 * dp);
        ((WindowManager) getSystemService(Context.WINDOW_SERVICE)).addView(card, lp);
    }

    private void setCard(String text) {
        if (card != null) card.setText(text);
    }

    private void hideCard() {
        if (card == null) return;
        try {
            ((WindowManager) getSystemService(Context.WINDOW_SERVICE)).removeView(card);
        } catch (Exception ignored) {
            // already gone
        }
        card = null;
    }

    @Override
    public void onDestroy() {
        hideCard();
        super.onDestroy();
    }
}

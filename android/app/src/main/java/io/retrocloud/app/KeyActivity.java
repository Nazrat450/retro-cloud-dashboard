package io.retrocloud.app;

import android.Manifest;
import android.app.Activity;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;

/**
 * Save conflict alerts switched on from the dashboard in the app (More › Save alerts, or its one-time offer on Saves):
 * intent://notify#Intent;scheme=retrocloud;...;S.key=...;end hands over the app's key (the same kind This device is
 * opened with), Android is asked once whether the app may show notifications, and ConflictJob starts looking. Shows
 * nothing itself. More › Achievement alerts comes the same way, with S.achievements=on (the key too) or
 * S.achievements=off (no key needed): achievement alerts are on unless switched off here.
 */
public class KeyActivity extends Activity {
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        // the Android emulator only (test runs and the product video): an example alert for one of your games, made by
        // the same code as a real one ("adb shell am start -n .../.KeyActivity --es demoKey <game key> --es demoName <name>")
        String demo = getIntent().getStringExtra("demoKey");
        if (demo != null && "ranchu".equals(Build.HARDWARE)) {
            String name = getIntent().getStringExtra("demoName");
            ConflictJob.show(this, getSystemService(android.app.NotificationManager.class), demo, name == null ? demo : name);
            finish();
            return;
        }
        String ach = getIntent().getStringExtra("achievements");
        if ("on".equals(ach) || "off".equals(ach)) {
            // off forgets the last unlock seen, so turning them on again doesn't tell the ones from meanwhile
            Hub.prefs(this).edit().putBoolean("ra.alerts", ach.equals("on")).remove("ra.alerts.since").apply();
        }
        String k = getIntent().getStringExtra("key");
        if (k != null && k.startsWith("rca_")) {
            Hub.setKey(this, k);
            ConflictJob.schedule(this);
            new Thread(() -> {
                try { ConflictJob.check(getApplicationContext()); } catch (Exception ignored) { /* the job looks again */ }
            }).start();
        }
        if ("off".equals(ach)) {
            finish();
            return;
        }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
            return;
        }
        finish();
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        finish();
    }
}

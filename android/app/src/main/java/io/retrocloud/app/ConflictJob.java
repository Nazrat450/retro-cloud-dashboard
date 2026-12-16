package io.retrocloud.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.HashSet;
import java.util.Set;

/**
 * Two different saves of one of your games, waiting for you to choose: Android looks every 15 minutes or so (with the
 * app's key, see KeyActivity) and puts up a notification for each one it hasn't told you about. Tapping it opens the
 * game's page, where the choice is made; a conflict settled anywhere takes its notification away at the next look.
 * The same look also tells you about RetroAchievements unlocked since the last one (Achievements.alerts).
 */
public class ConflictJob extends JobService {
    private static final int ID = 7101;
    private static final String CHANNEL = "save-conflicts";   // high importance: it pops up over what you are doing

    /** Starts the looking (once: it carries on by itself, after a restart too). Nothing without the app's key. */
    static void schedule(Context c) {
        if (Hub.key(c) == null) return;
        JobScheduler js = c.getSystemService(JobScheduler.class);
        if (js == null || js.getPendingJob(ID) != null) return;
        js.schedule(new JobInfo.Builder(ID, new ComponentName(c, ConflictJob.class))
                .setPeriodic(15 * 60_000L)
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPersisted(true)
                .build());
    }

    @Override
    public boolean onStartJob(JobParameters p) {
        new Thread(() -> {
            boolean again = false;
            try {
                check(this);
            } catch (Hub.SignIn e) {
                // the key no longer works: nothing to look at until the app is given a new one
            } catch (Exception e) {
                again = true;   // the hub was out of reach: Android tries again
            }
            jobFinished(p, again);
        }).start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters p) { return true; }

    /** One look: a notification for each new conflict, and the ones settled since taken away (and each achievement
     *  unlocked since the last look). */
    static void check(Context c) throws Exception {
        Achievements.alerts(c);   // never throws: anything wrong is just no achievement alert
        JSONArray cs = Hub.get(c, "/api/device/conflicts").optJSONArray("conflicts");
        Set<String> told = new HashSet<>(Hub.prefs(c).getStringSet("conflicts.told", new HashSet<>()));
        Set<String> now = new HashSet<>();
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        for (int i = 0; cs != null && i < cs.length(); i++) {
            JSONObject x = cs.getJSONObject(i);
            String key = x.optString("key"), id = key + "|" + x.optString("id"), name = x.optString("name", "a game");
            now.add(id);
            if (told.contains(id)) continue;
            show(c, nm, key, name);
        }
        for (String id : told) if (!now.contains(id)) nm.cancel(id.substring(0, id.lastIndexOf('|')).hashCode());   // settled
        Hub.prefs(c).edit().putStringSet("conflicts.told", now).apply();
    }

    /** One game's notification. */
    static void show(Context c, NotificationManager nm, String key, String name) {
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Saves to choose between", NotificationManager.IMPORTANCE_HIGH));
        // the game's page in the app (on both screens of a dual-screen console): its Save tab has the choice
        Intent open = new Intent(Intent.ACTION_VIEW, Uri.parse(c.getString(R.string.launch_url) + "#game=" + Uri.encode(key)))
                .setClass(c, OpenGameActivity.class).putExtra("key", key).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        PendingIntent tap = PendingIntent.getActivity(c, key.hashCode(), open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification n = new Notification.Builder(c, CHANNEL)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle("Two different saves: " + name)
                .setContentText("Choose which one to keep. Nothing is overwritten until you do.")
                .setStyle(new Notification.BigTextStyle().bigText("Two devices saved " + name
                        + " differently. Both are kept: choose which one every device gets. Nothing is overwritten until you do."))
                .setContentIntent(tap)
                .setAutoCancel(true)
                .setColor(0xff8b5cf6)
                .build();
        nm.notify(key.hashCode(), n);
    }
}

package io.retrocloud.app;

import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Install my emulators (and Syncthing-Fork): gets each missing app's installer from the hub's toolbox ("Android
 * emulators", the official builds the admin keeps on the hub) and hands it to Android, one at a time, the way EmuDeck's
 * Android app does. Android asks the person to OK every app (and, the first time, to let Retro Cloud install apps at
 * all), so nothing is installed without that. The downloads go through the hub, so it works away from home too, and a
 * download that's cut off carries on from where it stopped.
 *
 * One at a time for the whole app (Android's Install question can outlive the screen that asked), so it's a single
 * instance the setup screen listens to.
 */
final class AppInstaller {
    /** One app to install: its name, its file in the toolbox item, and the packages that mean it's already there. */
    static final class Job {
        final String name, file;
        final List<String> packages;
        String note = "";   // what Android will show while it installs (RetroArch: Play Protect's warning)

        Job(String name, String file, List<String> packages) {
            this.name = name;
            this.file = file;
            this.packages = packages;
        }
    }

    interface Listener {
        void installing(String text, boolean busy);
    }

    private static AppInstaller current;
    private static final String ACTION = "io.retrocloud.app.INSTALLED";

    private final Context app;
    private final String item;
    private final List<Job> jobs;
    private List<JSONObject> bios = new ArrayList<>();   // every emulator's BIOS/keys/firmware, put in place after the installs
    private File root;
    private boolean biosOk;
    private final List<String> done = new ArrayList<>(), failed = new ArrayList<>();
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService bg = Executors.newSingleThreadExecutor();
    private Listener listener;
    private int at = -1;
    private boolean waitingForPermission, running;
    private java.util.Map<String, Long> onHub;   // name -> size   // the toolbox item's file names, to pick the build for this device's processor
    private String file;   // the installer being put on now
    private String text = "";
    private final BroadcastReceiver result = new BroadcastReceiver() {
        @Override
        public void onReceive(Context c, Intent i) {
            answered(i);
        }
    };

    private AppInstaller(Context c, String item, List<Job> jobs) {
        this.app = c.getApplicationContext();
        this.item = item;
        this.jobs = jobs;
    }

    /** Starts installing (unless it already is); the listener hears how it's going. */
    static void start(Context c, String item, List<Job> jobs, File root, List<JSONObject> bios, Listener l) {
        if (current != null && current.running) {
            current.listener = l;
            current.say(current.text, true);
            return;
        }
        current = new AppInstaller(c, item, jobs);
        current.root = root;
        current.bios = bios;
        current.listener = l;
        if (jobs.isEmpty()) {   // only the BIOS files left to put in place
            current.running = true;
            current.at = 0;
            current.next();
            return;
        }
        current.begin(c);
    }

    /** Did the last run put every BIOS file in place? */
    static boolean biosDone() {
        return current != null && !current.running && current.biosOk;
    }

    /** The setup screen is back in front: show how it's going, and carry on if it was waiting to be allowed. */
    static void resume(Context c, Listener l) {
        if (current == null) return;
        current.listener = l;
        current.say(current.text, current.running);
        if (current.waitingForPermission && current.allowed()) {
            current.waitingForPermission = false;
            current.next();
        }
    }

    static boolean busy() {
        return current != null && current.running;
    }

    private boolean allowed() {
        return Build.VERSION.SDK_INT < 26 || app.getPackageManager().canRequestPackageInstalls();
    }

    private void begin(Context c) {
        running = true;
        IntentFilter f = new IntentFilter(ACTION);
        if (Build.VERSION.SDK_INT >= 33) app.registerReceiver(result, f, Context.RECEIVER_NOT_EXPORTED);
        else app.registerReceiver(result, f);
        if (!allowed()) {   // once: Android's own switch for letting Retro Cloud install apps
            waitingForPermission = true;
            say("First let Retro Cloud install apps: turn on Allow from this source, then come back.", true);
            c.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + app.getPackageName()))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            return;
        }
        next();
    }

    private boolean installed(Job j) {
        for (String p : j.packages) {
            try {
                app.getPackageManager().getPackageInfo(p, 0);
                return true;
            } catch (PackageManager.NameNotFoundException ignored) {
                // not this one
            }
        }
        return false;
    }

    private void next() {
        at++;
        while (at < jobs.size() && installed(jobs.get(at))) at++;   // put on since (by hand, or from the Play Store)
        if (at >= jobs.size()) {
            bg.execute(this::putBios);   // then each emulator's BIOS, keys and firmware, where it looks for them
            return;
        }
        Job j = jobs.get(at);
        String count = jobs.size() > 1 ? " (" + (at + 1) + " of " + jobs.size() + ")" : "";
        bg.execute(() -> {
            try {
                file = fileFor(j);
                File apk = download(j, count);
                say("Installing " + j.name + count + ": Android asks you, tap Install" + (j.note.isEmpty() ? "" : ". " + j.note), true);
                commit(apk);
            } catch (Hub.SignIn e) {
                failed.add(j.name + " (sign in again)");
                main.post(this::next);
            } catch (Exception e) {
                failed.add(j.name + " (" + (e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage()) + ")");
                main.post(this::next);
            }
        });
    }

    /** Every emulator's BIOS, keys and firmware, from the hub to where the emulator looks (skipping what's there). */
    private void putBios() {
        List<String> missed = new ArrayList<>();
        for (int i = 0; i < bios.size(); i++) {
            JSONObject f = bios.get(i);
            String id = f.optString("item");
            String what = GuideService.ITEM_NAME.containsKey(id) ? GuideService.ITEM_NAME.get(id) : "the BIOS files";
            String count = bios.size() > 1 ? " (" + (i + 1) + " of " + bios.size() + ")" : "";
            try {
                Bios.get(app, root, f, "Putting " + what + " in place" + count + "…", new Bios.Progress() {
                    @Override
                    public void say(String t) {
                        AppInstaller.this.say(t, true);
                    }

                    @Override
                    public boolean stopped() {
                        return false;
                    }
                });
            } catch (Exception e) {
                missed.add(what + " (" + (e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage()) + ")");
            }
        }
        biosOk = missed.isEmpty();
        if (!missed.isEmpty()) failed.add("BIOS: " + String.join(", ", missed));
        main.post(this::finish);
    }

    /** The build for this device's processor when the hub has one ("eden-x86_64.apk" on a PC's Android emulator), else
     *  the usual one ("eden.apk", the ARM build real handhelds and phones need). */
    private String fileFor(Job j) {
        try {
            if (onHub == null) {
                java.util.Map<String, Long> names = new java.util.HashMap<>();
                org.json.JSONArray l = Hub.get(app, "/api/device/toolbox-list?item=" + Hub.enc(item)).getJSONArray("files");
                for (int i = 0; i < l.length(); i++) names.put(l.getJSONObject(i).getString("name"), l.getJSONObject(i).getLong("size"));
                onHub = names;
            }
        } catch (Exception e) {
            return j.file;   // the download says what's wrong
        }
        String base = j.file.endsWith(".apk") ? j.file.substring(0, j.file.length() - 4) : j.file;
        for (String abi : Build.SUPPORTED_ABIS) if (onHub.containsKey(base + "-" + abi + ".apk")) return base + "-" + abi + ".apk";
        return j.file;
    }

    /** The installer, from the hub into the app's own cache (a cut-off download carries on from where it stopped). */
    private File download(Job j, String count) throws IOException {
        File dir = new File(app.getCacheDir(), "installers");
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("no room for the installer");
        File out = new File(dir, file), sizeOf = new File(dir, file + ".size");
        // a part-done download carries on only if it was of this very file (the same size on the hub): an older
        // installer left behind (seen on TestEmu6: RetroArch's stable build, then its nightly) starts afresh
        Long want = onHub == null ? null : onHub.get(file);
        String had = sizeOf.isFile() ? readSmall(sizeOf) : "";
        if (out.isFile() && (want == null || !had.equals(String.valueOf(want)) || out.length() > want)) out.delete();
        if (want != null) {
            try (FileOutputStream w = new FileOutputStream(sizeOf)) {
                w.write(String.valueOf(want).getBytes());
            }
        }
        String path = "/api/device/toolbox?item=" + Hub.enc(item) + "&file=" + Hub.enc(file);
        for (int attempt = 0; ; attempt++) {
            long have = out.isFile() ? out.length() : 0;
            HttpURLConnection h = Hub.open(app, path, have);
            try {
                int code = h.getResponseCode();
                if (code == 401) throw new Hub.SignIn();
                if (code == 416 && want != null && out.length() == want) return out;   // asked from the end: it's all here
                if (code == 416) {   // not what the hub has: start again
                    out.delete();
                    continue;
                }
                if (code == 200) have = 0;
                else if (code != 206) throw new IOException(Hub.error(h));
                long size = have + Math.max(0, h.getContentLengthLong());
                try (InputStream in = h.getInputStream(); FileOutputStream fo = new FileOutputStream(out, have > 0)) {
                    byte[] buf = new byte[1 << 16];
                    int n, shown = -1;
                    long got = have;
                    while ((n = in.read(buf)) > 0) {
                        fo.write(buf, 0, n);
                        got += n;
                        int pct = (int) (got * 100 / Math.max(1, size));
                        if (pct != shown) {
                            shown = pct;
                            say("Getting " + j.name + count + "… " + pct + "%", true);
                        }
                    }
                }
                return out;
            } catch (IOException e) {
                if (e instanceof Hub.SignIn || attempt >= 4) throw e;   // a dropped connection: try again a few times
                say("Getting " + j.name + count + "… the connection dropped, carrying on", true);
                try {
                    Thread.sleep(3000L * (attempt + 1));
                } catch (InterruptedException ie) {
                    throw e;
                }
            } finally {
                h.disconnect();
            }
        }
    }

    private static String readSmall(File f) {
        try (FileInputStream in = new FileInputStream(f)) {
            byte[] b = new byte[32];
            int n = in.read(b);
            return n > 0 ? new String(b, 0, n).trim() : "";
        } catch (IOException e) {
            return "";
        }
    }

    /** Hands the installer to Android; its answer (Install tapped, or not) comes back to `answered`. */
    private void commit(File apk) throws IOException {
        PackageInstaller pi = app.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams p = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        p.setSize(apk.length());
        int id = pi.createSession(p);
        try (PackageInstaller.Session s = pi.openSession(id)) {
            try (InputStream in = new FileInputStream(apk); OutputStream o = s.openWrite("base.apk", 0, apk.length())) {
                byte[] buf = new byte[1 << 16];
                int n;
                while ((n = in.read(buf)) > 0) o.write(buf, 0, n);
                s.fsync(o);
            }
            Intent back = new Intent(ACTION).setPackage(app.getPackageName());
            PendingIntent pend = PendingIntent.getBroadcast(app, id, back,
                    PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0));
            s.commit(pend.getIntentSender());
        }
    }

    private void answered(Intent i) {
        int status = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (at < 0 || at >= jobs.size()) return;
        Job j = jobs.get(at);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {   // Android's own Install question
            Intent ask = i.getParcelableExtra(Intent.EXTRA_INTENT);
            if (ask != null) app.startActivity(ask.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            return;
        }
        if (status == PackageInstaller.STATUS_SUCCESS) {
            done.add(j.name);
        } else if (status == PackageInstaller.STATUS_FAILURE_ABORTED) {
            // Cancel tapped, or Google Play Protect stopped it (it says why on screen)
            failed.add(j.name + (j.note.isEmpty() ? " (not installed: Install wasn't tapped)" : " (not installed. " + j.note + ")"));
        } else {
            String why = i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
            failed.add(j.name + (why == null ? "" : " (" + why + ")"));
        }
        // whatever the answer, a fresh copy next time (never half of one installer joined to another)
        File dir = new File(app.getCacheDir(), "installers");
        new File(dir, file).delete();
        new File(dir, file + ".size").delete();
        next();
    }

    private void finish() {
        running = false;
        try {
            app.unregisterReceiver(result);
        } catch (Exception ignored) {
            // not registered
        }
        StringBuilder sb = new StringBuilder();
        if (!done.isEmpty()) sb.append("Installed: ").append(String.join(", ", done)).append(". ");
        if (!bios.isEmpty() && biosOk) sb.append("BIOS, keys and firmware are in place. ");
        if (!failed.isEmpty()) sb.append("Not installed: ").append(String.join(", ", failed)).append(". Tap the button again to try those again.");
        if (done.isEmpty() && failed.isEmpty() && bios.isEmpty()) sb.append("Everything's already installed.");
        say(sb.toString().trim(), false);
    }

    private void say(String t, boolean busy) {
        text = t;
        main.post(() -> {
            if (listener != null) listener.installing(t, busy);
        });
    }
}

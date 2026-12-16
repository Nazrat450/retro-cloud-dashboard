package io.retrocloud.app;

import android.content.Context;
import android.media.MediaScannerConnection;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.RandomAccessFile;
import java.net.HttpURLConnection;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * library games coming down to this device, one at a time, straight into the console's folder. Each file arrives as a
 * hidden ".<name>.rc-part" (no game list picks it up half done), carries on from where it stopped if it's cut off,
 * and takes its real name once it's whole. A .cue game's tracks come first and the sheet last. A download only carries
 * on while the hub file is the one it started with (its ETag, kept beside the part), and a finished one is checked
 * against the hub's (its first and last 64 KB). The queue is kept, so a download Android stopped (the app closed)
 * carries on the next time the app opens.
 */
final class Downloads {
    static final Downloads I = new Downloads();

    interface Listener {
        void changed();
    }

    static final class Job {
        String item, name, system;
        JSONObject game, asked;   // asked: the game as it was added (kept in the queue; game becomes the file to get)
        File folder;
        long size, done;
        volatile String state = "waiting";   // waiting, preparing (the hub making a copy it plays), downloading, retrying, done, failed, stopped
        volatile boolean stop;
        String error, making;

        boolean busy() {
            return state.equals("waiting") || state.equals("preparing") || state.equals("downloading") || state.equals("retrying");
        }
    }

    private final List<Job> jobs = new ArrayList<>();
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());
    private Listener listener;
    private long lastTick;
    private Context app;   // for keeping the queue

    /** Downloads that were going when Android closed the app: started again (each carries on from its part). */
    void resume(Context ctx) {
        app = ctx.getApplicationContext();
        synchronized (this) {
            if (!jobs.isEmpty()) return;
        }
        String q = app.getSharedPreferences("downloads", Context.MODE_PRIVATE).getString("queue", null);
        if (q == null) return;
        try {
            JSONArray a = new JSONArray(q);
            for (int i = 0; i < a.length(); i++) {
                JSONObject o = a.getJSONObject(i);
                add(app, o.getJSONObject("game"), new File(o.getString("folder")));
            }
        } catch (Exception e) {
            keep();   // a damaged list: start clean
        }
    }

    /** The downloads still to do, kept so they outlive the app being closed. */
    private void keep() {
        if (app == null) return;
        JSONArray a = new JSONArray();
        synchronized (this) {
            for (Job j : jobs) {
                if (!j.busy() || j.stop) continue;
                try {
                    a.put(new JSONObject().put("game", j.asked).put("folder", j.folder.getAbsolutePath()));
                } catch (Exception ignored) {
                    // a game that can't be written down just isn't carried over
                }
            }
        }
        app.getSharedPreferences("downloads", Context.MODE_PRIVATE).edit().putString("queue", a.toString()).apply();
    }

    void listen(Listener l) {
        listener = l;
    }

    synchronized Job find(String item) {
        for (int i = jobs.size() - 1; i >= 0; i--) if (jobs.get(i).item.equals(item)) return jobs.get(i);
        return null;
    }

    synchronized int active() {
        int n = 0;
        for (Job j : jobs) if (j.busy()) n++;
        return n;
    }

    synchronized List<Job> finished() {
        List<Job> out = new ArrayList<>();
        for (Job j : jobs) if (j.state.equals("done")) out.add(j);
        return out;
    }

    synchronized void forgetFinished() {
        jobs.removeIf(j -> !j.busy());
    }

    void add(Context ctx, JSONObject game, File folder) {
        Job j = new Job();
        j.game = game;
        j.asked = game;
        j.item = game.optString("id");
        j.name = game.optString("name");
        j.system = game.optString("system");
        j.size = game.optLong("size");
        j.folder = folder;
        synchronized (this) {
            jobs.add(j);
        }
        app = ctx.getApplicationContext();
        Context c = app;
        worker.execute(() -> run(c, j));
        keep();
        changed(true);
    }

    void stop(Job j) {
        j.stop = true;
        if (j.state.equals("waiting")) j.state = "stopped";
        keep();
        changed(true);
    }

    private void changed(boolean now) {
        long t = SystemClock.uptimeMillis();
        if (!now && t - lastTick < 250) return;
        lastTick = t;
        main.post(() -> {
            if (listener != null) listener.changed();
        });
    }

    /** Waits before trying a cut-off download again (the dashboard restarting, Wi-Fi dropping): about 4 minutes in all.
     *  What already came down is kept, so each try carries on from there. */
    private static final int[] RETRY_SECONDS = {5, 15, 30, 60, 120};

    private void run(Context ctx, Job j) {
        if (j.stop) return;
        List<String> made = new ArrayList<>();
        for (int attempt = 0; ; attempt++) {
            try {
                fetch(ctx, j, made);
                j.state = "done";
                break;
            } catch (Exception e) {
                j.error = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
                boolean again = !j.stop && e instanceof IOException && !(e instanceof Hub.SignIn) && attempt < RETRY_SECONDS.length;
                if (again) {
                    j.state = "retrying";
                    changed(true);
                    try {
                        for (int i = 0; i < RETRY_SECONDS[attempt] * 2 && !j.stop; i++) Thread.sleep(500);
                    } catch (InterruptedException ie) {
                        again = false;
                    }
                }
                if (!again || j.stop) {
                    j.state = j.stop ? "stopped" : "failed";
                    break;
                }
            }
        }
        if (!made.isEmpty()) MediaScannerConnection.scanFile(ctx, made.toArray(new String[0]), null, null);
        keep();
        changed(true);
    }

    private void fetch(Context ctx, Job j, List<String> made) throws Exception {
        j.done = 0;   // counted again from what's on the device
        {
            if (!j.folder.isDirectory() && !j.folder.mkdirs()) throw new IOException("Can't write to " + j.folder.getName());
            j.game = prepare(ctx, j);
            j.size = j.game.optLong("size", j.size);
            String get = j.game.optString("id", j.item);
            j.state = "downloading";
            changed(true);
            JSONArray parts = j.game.optJSONArray("parts");
            for (int i = 0; parts != null && i < parts.length(); i++) {
                JSONObject p = parts.getJSONObject(i);
                String name = p.getString("name");
                long size = p.getLong("size");
                File out = new File(j.folder, name);
                long base = j.done;
                if (out.isFile() && out.length() == size) {   // already here (a track two games share)
                    j.done = base + size;
                    continue;
                }
                File tmp = new File(j.folder, "." + name + ".rc-part");
                File tag = new File(j.folder, "." + name + ".rc-tag");   // the hub file's ETag when the part started
                String etag = tag.isFile() ? new String(Files.readAllBytes(tag.toPath()), StandardCharsets.UTF_8).trim() : "";
                long have = tmp.isFile() ? tmp.length() : 0;
                if (have > size || (have > 0 && etag.isEmpty())) {   // too long, or no way to tell it's the same file: again
                    tmp.delete();
                    have = 0;
                }
                if (have < size) {
                    HttpURLConnection h = Hub.open(ctx, "/api/device/file?item=" + Hub.enc(get) + "&name=" + Hub.enc(name), have);
                    if (have > 0) h.setRequestProperty("If-Range", etag);   // carries on only if the hub file is unchanged
                    try {
                        int code = h.getResponseCode();
                        if (code == 401) throw new Hub.SignIn();
                        if (code == 200) have = 0;   // started again from the beginning (or the hub file changed)
                        else if (code != 206) throw new IOException(Hub.error(h));
                        String et = h.getHeaderField("ETag");
                        if (et != null) Files.write(tag.toPath(), et.getBytes(StandardCharsets.UTF_8));
                        try (InputStream in = h.getInputStream(); FileOutputStream fo = new FileOutputStream(tmp, have > 0)) {
                            byte[] buf = new byte[1 << 16];
                            int n;
                            long got = have;
                            while ((n = in.read(buf)) > 0) {
                                if (j.stop) throw new IOException("Stopped");
                                fo.write(buf, 0, n);
                                got += n;
                                j.done = base + got;
                                changed(false);
                            }
                        }
                    } finally {
                        h.disconnect();
                    }
                }
                if (tmp.length() != size) throw new IOException("The download was cut off: try again to carry on");
                if (!sameAsNas(ctx, get, name, tmp, size)) {
                    tmp.delete();
                    tag.delete();
                    throw new IOException("The download didn't match the hub's copy: it starts again");
                }
                if (out.exists() && !out.delete() || !tmp.renameTo(out)) throw new IOException("Couldn't save " + name);
                tag.delete();
                made.add(out.getAbsolutePath());
                j.done = base + size;
            }
            saveArt(ctx, j, made);
        }
    }

    /** A finished download's first and last 64 KB, compared with the hub's. A dashboard too old to send a piece
     *  (it answers with the whole file) isn't asked again: the size check is all there is then. */
    private static boolean sameAsNas(Context ctx, String item, String name, File f, long size) throws IOException {
        long n = Math.min(65536, size);
        for (long from : size > n ? new long[]{0, size - n} : new long[]{0}) {
            if (n <= 0) return true;
            HttpURLConnection h = Hub.open(ctx, "/api/device/file?item=" + Hub.enc(item) + "&name=" + Hub.enc(name), 0);
            h.setRequestProperty("Range", "bytes=" + from + "-" + (from + n - 1));
            byte[] nas = new byte[(int) n], here = new byte[(int) n];
            try {
                int code = h.getResponseCode();
                if (code == 401) throw new Hub.SignIn();
                if (code == 200) return true;
                if (code != 206) throw new IOException(Hub.error(h));
                try (InputStream in = h.getInputStream()) {
                    int got = 0, r;
                    while (got < n && (r = in.read(nas, got, (int) n - got)) > 0) got += r;
                    if (got != n) throw new IOException("The check against the hub was cut off: try again");
                }
            } finally {
                h.disconnect();
            }
            try (RandomAccessFile raf = new RandomAccessFile(f, "r")) {
                raf.seek(from);
                raf.readFully(here);
            }
            if (!Arrays.equals(nas, here)) return false;
        }
        return true;
    }

    /** The file to download: the dashboard picks the copy this device plays, or has the hub make one (a .3ds
     *  from a .cia, as the dashboard does for its own sends), asked again every few seconds until it's ready. */
    private JSONObject prepare(Context ctx, Job j) throws Exception {
        long until = SystemClock.uptimeMillis() + 60L * 60 * 1000;
        while (true) {
            HttpURLConnection h = Hub.open(ctx, "/api/device/prepare?item=" + Hub.enc(j.item), 0);
            JSONObject r;
            try {
                int code = h.getResponseCode();
                if (code == 401) throw new Hub.SignIn();
                if (code != 200) throw new IOException(Hub.error(h));
                r = new JSONObject(Hub.read(h.getInputStream()));
            } finally {
                h.disconnect();
            }
            if (r.has("ready")) return r.getJSONObject("ready");
            j.making = r.optString("converting", "playable");
            j.state = "preparing";
            changed(true);
            for (int i = 0; i < 16; i++) {   // 8 seconds, stopping at once if asked
                if (j.stop) throw new IOException("Stopped");
                Thread.sleep(500);
            }
            if (SystemClock.uptimeMillis() > until) throw new IOException("The hub is taking too long to make it: try again later");
        }
    }

    /** The game's case art beside it where the game list looks (Daijishō: <console folder>/art/<game name>.png),
     *  unless it already has some. A game without art still arrived fine. */
    private static void saveArt(Context ctx, Job j, List<String> made) {
        String file = j.game.optString("file");
        int dot = file.lastIndexOf('.');
        String stem = dot > 0 ? file.substring(0, dot) : file;
        File dir = new File(j.folder, "art");
        for (String ext : new String[]{".png", ".jpg", ".jpeg"}) if (new File(dir, stem + ext).exists()) return;
        File art = Art.I.fetch(ctx, j.item, false);   // the full-size cover, not the grid's small one
        if (art == null || !dir.isDirectory() && !dir.mkdirs()) return;
        File out = new File(dir, stem + "." + Art.kind(art));
        try (InputStream in = new java.io.FileInputStream(art); FileOutputStream fo = new FileOutputStream(out)) {
            byte[] buf = new byte[1 << 14];
            int n;
            while ((n = in.read(buf)) > 0) fo.write(buf, 0, n);
            made.add(out.getAbsolutePath());
        } catch (IOException e) {
            out.delete();
        } finally {
            art.delete();
        }
    }
}

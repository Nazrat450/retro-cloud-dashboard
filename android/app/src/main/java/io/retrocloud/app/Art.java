package io.retrocloud.app;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.net.ConnectivityManager;
import android.os.Handler;
import android.os.Looper;
import android.util.LruCache;
import android.view.View;
import android.widget.ImageView;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.security.MessageDigest;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Game case art. A game already on this device shows the art its game list has beside it (art/, media/images/...);
 * otherwise the dashboard's cover (the box scan by the game's official name, else its SteamGridDB cover), as a small
 * copy the dashboard makes for the grid. Those are kept in the app's own files (Android never clears them), and after
 * the first look the rest are fetched in the background on Wi-Fi, so every cover shows at once from then on.
 */
final class Art {
    static final Art I = new Art();

    /** A cover and its blurred, darkened copy (drawn behind it, filling the case), both made once when it's read. */
    private static final class Pic {
        final Bitmap art, blur;

        Pic(Bitmap art, Bitmap blur) {
            this.art = art;
            this.blur = blur;
        }
    }

    private final LruCache<String, Pic> mem = new LruCache<String, Pic>((int) (Runtime.getRuntime().maxMemory() / 1024 / 8)) {
        @Override
        protected int sizeOf(String key, Pic p) {
            return (p.art.getByteCount() + p.blur.getByteCount()) / 1024;
        }
    };
    private final ExecutorService pool = Executors.newFixedThreadPool(3);
    private final ExecutorService ahead = Executors.newFixedThreadPool(2);   // fetching the rest before they're shown
    private volatile int round;   // a new list to fetch ahead replaces the old one
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Set<String> missing = Collections.synchronizedSet(new HashSet<>());

    /** Shows the art on the image, and its blurred copy on blur (placeholder until it arrives, and if there's none).
     *  local: the game's file here. */
    void show(Context ctx, ImageView v, ImageView blur, View placeholder, String item, File local) {
        String key = local != null ? "f:" + local.getAbsolutePath() : "n:" + item;
        v.setTag(key);
        Pic p = mem.get(key);
        v.setImageBitmap(p == null ? null : p.art);
        blur.setImageBitmap(p == null ? null : p.blur);
        placeholder.setVisibility(p == null ? View.VISIBLE : View.GONE);
        if (p != null || missing.contains(key) || item == null && local == null) return;
        Context app = ctx.getApplicationContext();
        pool.execute(() -> {
            File f = local != null ? localArt(local) : null;
            if (f == null && item != null) f = fetch(app, item, true);
            Bitmap bm = f == null ? null : decode(f, 360);
            if (bm == null) {
                missing.add(key);
                return;
            }
            Pic got = new Pic(bm, blurred(bm));
            mem.put(key, got);
            main.post(() -> {
                if (key.equals(v.getTag())) {
                    v.setImageBitmap(got.art);
                    blur.setImageBitmap(got.blur);
                    placeholder.setVisibility(View.GONE);
                }
            });
        });
    }

    /** Fetches the covers for these games in the background (the ones not kept yet), in this order, on Wi-Fi only. */
    void ahead(Context ctx, List<String> items) {
        Context app = ctx.getApplicationContext();
        ConnectivityManager cm = (ConnectivityManager) app.getSystemService(Context.CONNECTIVITY_SERVICE);
        try {
            if (cm == null || cm.isActiveNetworkMetered()) return;
        } catch (SecurityException e) {
            return;
        }
        int mine;
        synchronized (this) {
            mine = ++round;
        }
        for (String item : items) {
            ahead.execute(() -> {
                if (mine == round) fetch(app, item, true);
            });
        }
    }

    /** A library game's cover: the small one for the grid (kept), or the full one (fetched each time, for the game
     *  list's art folder). Null when there's none. */
    File fetch(Context ctx, String item, boolean thumb) {
        // "<item>#<cover version>": kept under that name, so a changed cover (your own picture, or one found later) is
        // fetched once more; the hub is asked for the item alone
        String id = item.contains("#") ? item.substring(0, item.indexOf('#')) : item;
        File dir = new File(ctx.getFilesDir(), thumb ? "covers" : "covers-full");
        File f = new File(dir, md5(item));
        File none = new File(new File(ctx.getFilesDir(), "covers"), md5(item) + ".none");
        if (thumb && f.isFile() && f.length() > 0) return f;
        if (none.isFile() && System.currentTimeMillis() - none.lastModified() < 86400000L) return null;
        dir.mkdirs();
        none.getParentFile().mkdirs();
        try {
            HttpURLConnection h = Hub.open(ctx, "/api/device/art?item=" + Hub.enc(id) + (thumb ? "&size=thumb" : ""), 0);
            try {
                int code = h.getResponseCode();
                if (code == 404) {
                    new FileOutputStream(none).close();
                    return null;
                }
                if (code != 200) return null;
                File tmp = new File(dir, md5(item) + "." + Thread.currentThread().getId() + ".tmp");
                try (InputStream in = h.getInputStream(); FileOutputStream out = new FileOutputStream(tmp)) {
                    byte[] buf = new byte[1 << 14];
                    int n;
                    while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                }
                return tmp.renameTo(f) ? f : null;
            } finally {
                h.disconnect();
            }
        } catch (IOException e) {
            return null;
        }
    }

    /** A library game's cover key: its item, with the cover's version when the hub sent one ("cv"). */
    static String key(org.json.JSONObject game) {
        String id = game.optString("id");
        return game.has("cv") ? id + "#" + game.optLong("cv") : id;
    }

    /** "png" or "jpg", from the file's first bytes. */
    static String kind(File f) {
        byte[] head = new byte[4];
        try (InputStream in = new java.io.FileInputStream(f)) {
            if (in.read(head) == 4 && (head[0] & 0xff) == 0x89 && head[1] == 'P') return "png";
        } catch (IOException ignored) {
        }
        return "jpg";
    }

    private static File localArt(File rom) {
        File dir = rom.getParentFile();
        String stem = rom.getName();
        int dot = stem.lastIndexOf('.');
        if (dot > 0) stem = stem.substring(0, dot);
        for (String sub : new String[]{"art", "media/images", "media/covers", "media/box2dfront"}) {
            for (String ext : new String[]{".png", ".jpg", ".jpeg", ".webp"}) {
                File f = new File(new File(dir, sub), stem + ext);
                if (f.isFile()) return f;
            }
        }
        return null;
    }

    private static Bitmap decode(File f, int want) {
        BitmapFactory.Options o = new BitmapFactory.Options();
        o.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(f.getAbsolutePath(), o);
        if (o.outWidth <= 0) return null;
        int s = 1;
        while (o.outWidth / (s * 2) >= want && o.outHeight / (s * 2) >= want) s *= 2;
        BitmapFactory.Options d = new BitmapFactory.Options();
        d.inSampleSize = s;
        return BitmapFactory.decodeFile(f.getAbsolutePath(), d);
    }

    /** A tiny soft, darkened copy (24 px across) for behind the cover: halved until small (each halving averages
     *  2 x 2 pixels), then box-blurred and dimmed. Scaled up to fill the case it reads as a heavy blur, at no cost
     *  when drawn. */
    static Bitmap blurred(Bitmap src) {
        Bitmap b = src;
        while (b.getWidth() > 48 && b.getHeight() > 48) b = Bitmap.createScaledBitmap(b, b.getWidth() / 2, b.getHeight() / 2, true);
        int w = 24, h = Math.max(1, Math.round(24f * src.getHeight() / Math.max(1, src.getWidth())));
        b = Bitmap.createScaledBitmap(b, w, h, true);
        int[] px = new int[w * h];
        b.getPixels(px, 0, w, 0, 0, w, h);
        for (int pass = 0; pass < 2; pass++) {
            px = box(px, w, h, 1, 0);
            px = box(px, w, h, 0, 1);
        }
        for (int i = 0; i < px.length; i++) {   // brightness .55
            int c = px[i];
            px[i] = 0xff000000 | (((c >> 16) & 0xff) * 55 / 100) << 16 | (((c >> 8) & 0xff) * 55 / 100) << 8 | (c & 0xff) * 55 / 100;
        }
        return Bitmap.createBitmap(px, w, h, Bitmap.Config.ARGB_8888);
    }

    /** One box-blur pass (5 wide) along x (dx 1) or y (dy 1), the edges held. */
    private static int[] box(int[] in, int w, int h, int dx, int dy) {
        int[] out = new int[in.length];
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                int r = 0, g = 0, b = 0;
                for (int k = -2; k <= 2; k++) {
                    int xx = Math.min(w - 1, Math.max(0, x + k * dx)), yy = Math.min(h - 1, Math.max(0, y + k * dy));
                    int c = in[yy * w + xx];
                    r += (c >> 16) & 0xff;
                    g += (c >> 8) & 0xff;
                    b += c & 0xff;
                }
                out[y * w + x] = 0xff000000 | (r / 5) << 16 | (g / 5) << 8 | b / 5;
            }
        }
        return out;
    }

    private static String md5(String s) {
        try {
            byte[] h = MessageDigest.getInstance("MD5").digest(s.getBytes("UTF-8"));
            StringBuilder b = new StringBuilder();
            for (byte x : h) b.append(String.format(Locale.ROOT, "%02x", x));
            return b.toString();
        } catch (Exception e) {
            return Integer.toHexString(s.hashCode());
        }
    }
}

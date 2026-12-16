package io.retrocloud.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.TextUtils;
import android.text.style.ForegroundColorSpan;
import android.util.LruCache;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewOutlineProvider;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.text.DateFormat;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import static io.retrocloud.app.DeviceActivity.*;

/**
 * RetroAchievements, through the hub (/api/device/ra/...): the person's points for This device's head, each game's
 * count for its case, and a game's achievements with their badges. The hub does the RetroAchievements side (the
 * person's link, which set each game is); the app only asks it. The answers are kept in the app's own files (ra/), and
 * the badges too (badges/<file name>), so a game opened once shows its achievements and icons without the hub or the
 * internet. Anything that goes wrong (an older hub without it, signed out, no network) is just no achievements.
 */
final class Achievements {
    private Achievements() {}

    /** The person: {"linked", "user", "points", ...}, or null (not asked yet, or the hub has nothing). */
    static volatile JSONObject me;
    /** Each game's count by its group id: {"got", "total", "mastered"}, or null. */
    private static volatile JSONObject games;
    private static volatile boolean gamesLinked;

    static final ExecutorService bg = Executors.newSingleThreadExecutor();
    private static final Handler main = new Handler(Looper.getMainLooper());
    // the hub's answer when it said no (404, signed out, not JSON): not the same as not reaching it (null)
    private static final JSONObject NONE = new JSONObject();

    private static File dir(Context c) {
        return new File(c.getFilesDir(), "ra");
    }

    /** A GET from the hub: the answer, NONE when the hub said no, or null when it couldn't be reached. */
    private static JSONObject ask(Context c, String path) {
        if (Hub.key(c) == null) return NONE;
        try {
            HttpURLConnection h = Hub.open(c, path, 0);
            h.setReadTimeout(30000);
            try {
                int code = h.getResponseCode();
                if (code >= 500) return null;   // the hub's trouble, for now: what was kept still shows
                if (code != 200) return NONE;
                return new JSONObject(Hub.read(h.getInputStream()));
            } finally {
                h.disconnect();
            }
        } catch (JSONException e) {
            return NONE;
        } catch (IOException e) {
            return null;
        }
    }

    private static JSONObject kept(File f) {
        try {
            return new JSONObject(new String(Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8));
        } catch (Exception none) {
            return null;
        }
    }

    private static void keep(File f, JSONObject o) {
        f.getParentFile().mkdirs();
        File tmp = new File(f.getPath() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(tmp)) {
            out.write(o.toString().getBytes(StandardCharsets.UTF_8));
        } catch (IOException e) {
            return;
        }
        if (!tmp.renameTo(f)) tmp.delete();
    }

    /** The answer for path, kept in f: asked again, the kept one when the hub can't be reached, null when it said no. */
    private static JSONObject fresh(Context c, String path, File f) {
        JSONObject a = ask(c, path);
        if (a == null) return kept(f);
        if (a == NONE) {
            f.delete();
            return null;
        }
        if (a.optBoolean("pending")) {   // the hub is finding them again: what was kept stays (and shows) meanwhile
            JSONObject k = kept(f);
            return k != null && !k.optBoolean("pending") ? k : a;
        }
        keep(f, a);
        return a;
    }

    /** What was kept from last time, at once (call off the main thread). */
    static void kept(Context c) {
        if (me == null) me = kept(new File(dir(c), "me.json"));
        if (games == null) setGames(kept(new File(dir(c), "games.json")));
    }

    /** The person's points and every game's count, asked again (call off the main thread). */
    static void refresh(Context c) {
        me = fresh(c, "/api/device/ra/me", new File(dir(c), "me.json"));
        setGames(fresh(c, "/api/device/ra/games", new File(dir(c), "games.json")));
    }

    private static void setGames(JSONObject a) {
        gamesLinked = a != null && a.optBoolean("linked");
        games = a == null ? null : a.optJSONObject("games");
    }

    /** Another account signed in here: nothing of the last one's is kept. */
    static void forget(Context c) {
        me = null;
        games = null;
        answers.clear();
        Hub.prefs(c).edit().remove("ra.alerts.since").apply();   // their unlocks aren't told as new ones
        File[] fs = dir(c).listFiles();
        for (File f : fs == null ? new File[0] : fs) f.delete();
    }

    static boolean linked() {
        return me != null && me.optBoolean("linked");
    }

    /** A game's count for its case ({"got", "total", "mastered"}), or null: nothing to show (not linked, or a game
     *  RetroAchievements doesn't have). */
    static JSONObject count(String gid) {
        JSONObject g = games;
        if (g == null || !gamesLinked || gid == null || gid.isEmpty()) return null;
        JSONObject n = g.optJSONObject(gid);
        return n == null || n.optInt("total") <= 0 ? null : n;
    }

    /** A game's achievements (call off the main thread), or null: none to show. */
    static JSONObject game(Context c, String gid) {
        return fresh(c, "/api/device/ra/game?gid=" + Hub.enc(gid), new File(dir(c), "game-" + safe(gid) + ".json"));
    }

    /** A game's achievements as last kept (call off the main thread), or null. */
    private static JSONObject keptGame(Context c, String gid) {
        return kept(new File(dir(c), "game-" + safe(gid) + ".json"));
    }

    private static String safe(String s) {
        return s.replaceAll("[^A-Za-z0-9._-]", "_");
    }

    static String number(long n) {
        return String.format(Locale.getDefault(), "%,d", n);
    }

    // ------------------------------------------------------------------ badges

    private static final LruCache<String, Bitmap> pics = new LruCache<String, Bitmap>((int) (Runtime.getRuntime().maxMemory() / 1024 / 16)) {
        @Override
        protected int sizeOf(String key, Bitmap b) {
            return b.getByteCount() / 1024;
        }
    };
    private static final ExecutorService pool = Executors.newFixedThreadPool(3);

    /** A badge (or a game's icon) on the image: from memory, the app's files, or RetroAchievements' own site the first
     *  time (kept from then on). */
    static void badge(Context ctx, ImageView v, String url) {
        v.setTag(url);
        Bitmap b = url == null ? null : pics.get(url);
        v.setImageBitmap(b);
        if (b != null || url == null || url.isEmpty()) return;
        Context app = ctx.getApplicationContext();
        pool.execute(() -> {
            File f = badgeFile(app, url);
            Bitmap bm = f == null ? null : BitmapFactory.decodeFile(f.getAbsolutePath());
            if (bm == null) return;
            pics.put(url, bm);
            main.post(() -> {
                if (url.equals(v.getTag())) v.setImageBitmap(bm);
            });
        });
    }

    /** badges/<file name> (a game's icon: <folder>-<file name>, as icons and badges share numbers), fetched once. */
    private static File badgeFile(Context c, String url) {
        String path = url.replaceFirst("[?#].*$", "");
        String[] parts = path.split("/");
        if (parts.length < 2) return null;
        String name = safe(parts[parts.length - 1]), folder = parts[parts.length - 2];
        if (!folder.equalsIgnoreCase("Badge")) name = safe(folder) + "-" + name;
        File dir = new File(c.getFilesDir(), "badges"), f = new File(dir, name);
        if (f.isFile() && f.length() > 0) return f;
        if (!path.startsWith("https://")) return null;
        dir.mkdirs();
        try {
            // RetroAchievements' site, public: the hub's key is never sent there
            HttpURLConnection h = (HttpURLConnection) new URL(url).openConnection();
            h.setConnectTimeout(15000);
            h.setReadTimeout(30000);
            try {
                if (h.getResponseCode() != 200) return null;
                File tmp = new File(dir, name + "." + Thread.currentThread().getId() + ".tmp");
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

    // ------------------------------------------------------------------ achievement alerts

    private static final String CHANNEL = "achievement-alerts";

    /**
     * Achievement alerts: a notification for each achievement unlocked since the last look (ConflictJob's, every 15
     * minutes or so, with save alerts), and for each time a friend passed you in one of your games. The first look only notes the newest, so the ones from before aren't all told
     * at once. On while RetroAchievements is linked; the dashboard's More › Achievement alerts turns them off and on
     * again (KeyActivity), and Android's settings for the channel do too. Anything that goes wrong is just no alert.
     */
    static void alerts(Context c) {
        SharedPreferences p = Hub.prefs(c);
        if (!p.getBoolean("ra.alerts", true)) return;
        long since = p.getLong("ra.alerts.since", -1);
        JSONObject a = ask(c, "/api/device/ra/unlocks?since=" + Math.max(0, since));
        if (a == null || a == NONE || !a.optBoolean("linked")) return;
        JSONArray us = a.optJSONArray("unlocks");
        long newest = since < 0 ? System.currentTimeMillis() / 1000 : since;
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        for (int i = us == null ? -1 : us.length() - 1; i >= 0; i--) {   // newest last, so it's at the top
            JSONObject x = us.optJSONObject(i);
            if (x == null || x.optLong("earned") <= since) continue;
            if (since >= 0) {
                try {
                    unlocked(c, nm, x);
                } catch (Exception e) {
                    // that one isn't shown: the rest still are
                }
            }
            newest = Math.max(newest, x.optLong("earned"));
        }
        JSONArray ps = a.optJSONArray("passes");   // a friend who got further than you in one of your games
        for (int i = ps == null ? -1 : ps.length() - 1; i >= 0; i--) {
            JSONObject x = ps.optJSONObject(i);
            if (x == null || x.optLong("at") <= since) continue;
            if (since >= 0) {
                try {
                    passed(c, nm, x);
                } catch (Exception e) {
                    // that one isn't shown: the rest still are
                }
            }
            newest = Math.max(newest, x.optLong("at"));
        }
        if (newest != since) p.edit().putLong("ra.alerts.since", newest).apply();
    }

    /** One achievement's notification: its badge, title, the game and its points. Tapping it opens This device. */
    static void unlocked(Context c, NotificationManager nm, JSONObject x) {
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Achievement alerts", NotificationManager.IMPORTANCE_DEFAULT));
        String game = str(x, "game"), url = str(x, "badge"), title = str(x, "title"), about = str(x, "description");
        String words = "Unlocked in " + (game.isEmpty() ? "a game" : game) + " · +" + x.optInt("points")
                + (x.optBoolean("hardcore") ? " · Hardcore" : "");
        Intent open = new Intent(c, DeviceActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        PendingIntent tap = PendingIntent.getActivity(c, CHANNEL.hashCode(), open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder n = new Notification.Builder(c, CHANNEL)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle(title.isEmpty() ? "Achievement unlocked" : title)
                .setContentText(words)
                .setStyle(new Notification.BigTextStyle().bigText(about.isEmpty() ? words : words + "\n" + about))
                .setContentIntent(tap)
                .setAutoCancel(true)
                .setColor(GOLD);
        if (x.optLong("earned") > 0) n.setWhen(x.optLong("earned") * 1000).setShowWhen(true);
        File f = url.isEmpty() ? null : badgeFile(c, url);   // the same badges the Achievements tab keeps
        Bitmap b = f == null ? null : BitmapFactory.decodeFile(f.getAbsolutePath());
        if (b != null) n.setLargeIcon(b);
        nm.notify(("ra|" + x.optLong("gameId") + "|" + x.optLong("id")).hashCode(), n.build());
    }

    /** Someone passed you in a game: "Riley passed you in Pokemon Emerald Version", "52 vs your 41 of 68". One per
     *  person and game (a later pass takes the earlier one's place). Tapping it opens This device. */
    static void passed(Context c, NotificationManager nm, JSONObject x) {
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Achievement alerts", NotificationManager.IMPORTANCE_DEFAULT));
        String who = str(x, "who"), game = str(x, "game");
        String title = (who.isEmpty() ? "Someone" : who) + " passed you in " + (game.isEmpty() ? "a game" : game);
        String words = x.optInt("theirs") + " vs your " + x.optInt("mine") + " of " + x.optInt("total");
        Intent open = new Intent(c, DeviceActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        PendingIntent tap = PendingIntent.getActivity(c, CHANNEL.hashCode(), open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder n = new Notification.Builder(c, CHANNEL)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle(title)
                .setContentText(words)
                .setContentIntent(tap)
                .setAutoCancel(true)
                .setColor(GOLD);
        if (x.optLong("at") > 0) n.setWhen(x.optLong("at") * 1000).setShowWhen(true);
        nm.notify(("ra-pass|" + x.optLong("gameId") + "|" + who).hashCode(), n.build());
    }

    /** A field's words, or "" (for a JSON null too, which optString makes "null"). */
    private static String str(JSONObject x, String k) {
        return x.isNull(k) ? "" : x.optString(k);
    }

    // ------------------------------------------------------------------ a game's achievements

    // the answers while the app runs, by group id, and when they came: going back to a game shows it at once
    private static final Map<String, JSONObject> answers = new HashMap<>();
    private static final Map<String, Long> answeredAt = new HashMap<>();
    private static final long FRESH = 2 * 60_000L;

    /** Told whether the game has achievements to show (or the hub is still finding them), on the main thread. */
    interface Covered {
        void is(boolean yes);
    }

    /**
     * A game's achievements: its title, console and how far you've got, then each one with its badge, title, what it
     * asks (or when you got it) and its points. Not got (or not linked) is the grey badge and muted words. While the
     * hub is still finding them: rows of the same height, and it asks again every 3 seconds (10 times at most). The
     * badges are only fetched once it's on show (reveal).
     */
    static final class Panel extends LinearLayout {
        private final float dp;
        private final Typeface semi, body;
        private final ImageView icon;
        private final TextView eyebrow, title, summary, note, status, order, miss, raLink, guideLink;
        private final LinearLayout links;
        private final DeviceActivity.Bar bar;
        private final ScrollView scroll;
        private final LinearLayout list;
        private final List<ImageView> badges = new ArrayList<>();
        private boolean revealed, missFirst;   // missFirst: the missable ones not got first (the warn line tapped)
        private String gid, name, console, drawn, raUrl, guideUrl;
        private TextView ringed;   // the Duo's top screen, where nothing takes the focus: the link the controller is on
        private JSONObject shown;   // the answer on show: drawn again in another order
        private volatile int round;
        private int tries;
        private Covered told;
        private final Runnable again = this::ask;

        Panel(Context c) {
            super(c);
            dp = c.getResources().getDisplayMetrics().density;
            semi = font(c, R.font.chakra_petch_semibold, Typeface.create("sans-serif-condensed", Typeface.BOLD));
            body = font(c, R.font.inter, Typeface.DEFAULT);
            setOrientation(VERTICAL);

            // the game: its icon, console, title, and how far you've got
            LinearLayout head = new LinearLayout(c);
            head.setGravity(Gravity.CENTER_VERTICAL);
            icon = rounded(c, 10);
            head.addView(icon, new LayoutParams(px(44), px(44)));
            LinearLayout words = new LinearLayout(c);
            words.setOrientation(VERTICAL);
            eyebrow = text(c, "", 11.5f, MUTED, 600);
            eyebrow.setSingleLine(true);
            words.addView(eyebrow);
            title = new TextView(c);
            title.setTypeface(semi);
            title.setTextSize(17);
            title.setTextColor(INK);
            title.setSingleLine(true);
            title.setEllipsize(TextUtils.TruncateAt.END);
            words.addView(title);
            summary = text(c, "", 12.5f, SOFT, 500);
            summary.setFontFeatureSettings("tnum");
            words.addView(summary);
            LayoutParams wl = new LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1);
            wl.leftMargin = px(12);
            head.addView(words, wl);
            addView(head, new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            bar = new DeviceActivity.Bar(c, GOLD);
            LayoutParams bl = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, px(3));
            bl.topMargin = px(10);
            addView(bar, bl);

            // the order they're in (tap or A for the next, left / right on it, or Y), kept for next time
            order = chip(c, "");
            order.setOnClickListener(v -> cycle(1));
            order.setOnKeyListener((v, k, e) -> {
                if (k != KeyEvent.KEYCODE_DPAD_LEFT && k != KeyEvent.KEYCODE_DPAD_RIGHT) return false;
                if (e.getAction() == KeyEvent.ACTION_DOWN) cycle(k == KeyEvent.KEYCODE_DPAD_RIGHT ? 1 : -1);
                return true;
            });
            order.setVisibility(GONE);
            // on This device: Sign in my emulators, beside the order (not on the Duo's top screen, which only follows the pick below)
            LinearLayout tools = new LinearLayout(c);
            tools.setGravity(Gravity.CENTER_VERTICAL);
            tools.addView(order, new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            if (c instanceof DeviceActivity) {
                TextView emus = chip(c, "Sign in my emulators");
                emus.setOnClickListener(v -> ((DeviceActivity) c).openEmulatorLogin());
                LayoutParams el = new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                el.leftMargin = px(8);
                tools.addView(emus, el);
            }
            LayoutParams ol = new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            ol.topMargin = px(10);
            if (tools.getChildCount() > 1) {
                addView(tools, ol);
            } else {
                tools.removeView(order);
                addView(order, ol);
            }

            // the game on RetroAchievements' site, and its guide when it has one: in the browser
            links = new LinearLayout(c);
            links.setGravity(Gravity.CENTER_VERTICAL);
            raLink = chip(c, "Open on RetroAchievements");
            raLink.setOnClickListener(v -> browse(raUrl));
            links.addView(raLink, new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            guideLink = chip(c, "Guide");
            guideLink.setContentDescription("Guide: opens this game's guide in the browser");
            guideLink.setOnClickListener(v -> browse(guideUrl));
            links.addView(guideLink, new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            links.setVisibility(GONE);
            LayoutParams kl = new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            kl.topMargin = px(8);
            addView(links, kl);

            // not linked: where to sign in
            note = text(c, "Sign in to RetroAchievements on the dashboard (Your account) to track this game.", 12.5f, 0xffb9b2cc, 400);
            note.setLineSpacing(0, 1.15f);
            note.setBackground(box(PANEL, LINE, 14));
            note.setPadding(px(12), px(10), px(12), px(10));
            LayoutParams nl = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            nl.topMargin = px(12);
            addView(note, nl);
            status = text(c, "", 12.5f, MUTED, 400);
            status.setLineSpacing(0, 1.15f);
            LayoutParams sl = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            sl.topMargin = px(12);
            addView(status, sl);

            // linked, with missable ones not got: a warn line; tapped (A, or X) they come first in the list
            miss = text(c, "", 12.5f, GOLD, 600);
            miss.setLineSpacing(0, 1.15f);
            miss.setPadding(px(12), px(8), px(12), px(8));
            StateListDrawable ms = new StateListDrawable();
            ms.addState(new int[]{android.R.attr.state_focused}, ring(0x24f0b95a, 11));
            ms.addState(new int[]{android.R.attr.state_pressed}, box(0x40f0b95a, 0x59f0b95a, 11));
            ms.addState(new int[]{}, box(0x24f0b95a, 0x59f0b95a, 11));
            miss.setBackground(ms);
            miss.setFocusable(true);
            miss.setClickable(true);
            miss.setOnClickListener(v -> missableFirst());
            miss.setVisibility(GONE);
            LayoutParams mlp = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            mlp.topMargin = px(10);
            addView(miss, mlp);

            scroll = new ScrollView(c);
            scroll.setVerticalScrollBarEnabled(false);
            scroll.setClipToPadding(false);
            scroll.setPadding(0, px(8), 0, px(16));
            list = new LinearLayout(c);
            list.setOrientation(VERTICAL);
            scroll.addView(list, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            LayoutParams ll = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1);
            ll.topMargin = px(4);
            addView(scroll, ll);
            blank();
        }

        private int px(float v) {
            return Math.round(v * dp);
        }

        /** Shows this game's achievements: the last answer at once if there is one, and the hub asked (again). */
        void open(String gid, String name, String console, Covered told) {
            round++;
            main.removeCallbacks(again);
            boolean same = gid.equals(this.gid);
            this.gid = gid;
            this.name = name;
            this.console = console;
            this.told = told;
            tries = 0;
            JSONObject a = answers.get(gid);
            if (!same) {
                drawn = null;
                missFirst = false;
                blank();
            }
            if (a != null) {
                got(a, false);
                Long at = answeredAt.get(gid);
                if (!a.optBoolean("pending") && at != null && System.currentTimeMillis() - at < FRESH) return;
            }
            ask();
        }

        /** Stops asking (the game was closed, or another picked). */
        void close() {
            round++;
            main.removeCallbacks(again);
        }

        /** On show: the badges are fetched now, the first time. */
        void reveal() {
            if (revealed) return;
            revealed = true;
            if (icon.getTag(R.id.badge_url) != null) badge(getContext(), icon, (String) icon.getTag(R.id.badge_url));
            for (ImageView v : badges) badge(getContext(), v, (String) v.getTag(R.id.badge_url));
        }

        /** The controller's first stop in the list. */
        View first() {
            return list.getChildCount() > 0 && list.getChildAt(0).isFocusable() ? list.getChildAt(0) : null;
        }

        /** The next order along (dir 1) or the one before (-1), for every game from now on. */
        void cycle(int dir) {
            if (order.getVisibility() != VISIBLE || shown == null) return;
            int how = (order(getContext()) + dir + ORDERS.length) % ORDERS.length;
            Hub.prefs(getContext()).edit().putInt("ra.order", how).apply();
            missFirst = false;   // the order picked, as it is
            draw(shown);
            scroll.scrollTo(0, 0);
        }

        /** The missable ones you haven't got, first in the list (in the order otherwise): the warn line tapped, or X.
         *  False: there are none to show. */
        boolean missableFirst() {
            if (miss.getVisibility() != VISIBLE || shown == null) return false;
            missFirst = true;
            draw(shown);
            scroll.scrollTo(0, 0);
            return true;
        }

        /** A step up or down the list (the controller on the Duo's top screen). */
        void step(int dir) {
            scroll.smoothScrollBy(0, dir * px(72));
        }

        /** The list scrolled to its top (the Duo's top screen: up from here goes to the links). */
        boolean atTop() {
            return scroll.getScrollY() == 0;
        }

        /** The game's links: Open on RetroAchievements, and Guide when the hub has one, each shown when it has a web
         *  address. g null: none. */
        private void showLinks(JSONObject g) {
            raUrl = web(g, "url");
            guideUrl = web(g, "guide");
            raLink.setVisibility(raUrl != null ? VISIBLE : GONE);
            guideLink.setVisibility(guideUrl != null ? VISIBLE : GONE);
            ((LayoutParams) guideLink.getLayoutParams()).leftMargin = raUrl != null ? px(8) : 0;
            links.setVisibility(raUrl != null || guideUrl != null ? VISIBLE : GONE);
            if (ringed != null && ringed.getVisibility() != VISIBLE) unring();
        }

        private static String web(JSONObject g, String k) {
            String u = g == null || g.isNull(k) ? "" : g.optString(k).trim();
            return u.startsWith("https://") || u.startsWith("http://") ? u : null;
        }

        private void browse(String url) {
            if (url == null) return;
            try {
                getContext().startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
            } catch (Exception e) {
                Toast.makeText(getContext(), "Nothing on this device can open that link.", Toast.LENGTH_SHORT).show();
            }
        }

        /** The Duo's top screen, where the controller doesn't move a focus: whether it's on one of the links. */
        boolean ringed() {
            return ringed != null;
        }

        /** Rings a link on the Duo's top screen: the first (dir 0), or the next (1) or previous (-1) one along.
         *  False: there's none to ring. */
        boolean ring(int dir) {
            List<TextView> on = new ArrayList<>();
            if (links.getVisibility() == VISIBLE) for (TextView t : new TextView[]{raLink, guideLink}) if (t.getVisibility() == VISIBLE) on.add(t);
            int at = ringed == null ? 0 : on.indexOf(ringed) + dir;
            unring();
            if (on.isEmpty()) return false;
            ringed = on.get(Math.max(0, Math.min(on.size() - 1, at)));
            ringed.setSelected(true);
            return true;
        }

        void unring() {
            if (ringed != null) ringed.setSelected(false);
            ringed = null;
        }

        /** A on the Duo's top screen: the ringed link opens. False: none is ringed. */
        boolean openRinged() {
            if (ringed == null) return false;
            ringed.performClick();
            return true;
        }

        private void ask() {
            int mine = round;
            String g = gid;
            Context app = getContext().getApplicationContext();
            boolean first = !answers.containsKey(g);
            bg.execute(() -> {
                if (mine != round) return;   // passed over already (the Duo's cursor moving on)
                JSONObject k = first ? keptGame(app, g) : null;
                if (k != null) main.post(() -> {   // last time's, at once, while the hub is asked
                    if (mine == round && !answers.containsKey(g)) got(k, false);
                });
                JSONObject a = game(app, g);
                main.post(() -> {
                    if (mine != round) return;
                    if (a != null) {
                        answers.put(g, a);
                        answeredAt.put(g, System.currentTimeMillis());
                    }
                    got(a, true);
                });
            });
        }

        private void got(JSONObject a, boolean asked) {
            boolean pending = a != null && a.optBoolean("pending");
            boolean yes = a != null && a.optBoolean("covered") && (pending || a.optJSONObject("game") != null);
            if (yes) draw(a);
            if (told != null) told.is(yes);
            if (!asked || !pending) return;
            if (++tries < 10) main.postDelayed(again, 3000);
            else status("RetroAchievements is taking a while with this game. Open it again in a minute.");
        }

        private void status(String s) {
            status.setText(s);
            status.setVisibility(s == null ? GONE : VISIBLE);
        }

        /** Nothing known yet: the game's own name, and rows of the same height as achievements. */
        private void blank() {
            eyebrow.setText(console == null ? "" : console);
            title.setText(name == null ? "" : name);
            summary.setText("RetroAchievements");
            icon.setImageDrawable(null);
            icon.setTag(null);
            icon.setTag(R.id.badge_url, null);
            bar.setVisibility(GONE);
            note.setVisibility(GONE);
            order.setVisibility(GONE);
            miss.setVisibility(GONE);
            showLinks(null);
            shown = null;
            status(null);
            list.removeAllViews();
            badges.clear();
            for (int i = 0; i < 6; i++) list.addView(placeholder(), rowLp());
        }

        private void draw(JSONObject a) {
            JSONObject g = a.optJSONObject("game"), got = a.optJSONObject("progress");
            JSONArray as = a.optJSONArray("achievements");
            boolean linked = a.optBoolean("linked"), pending = a.optBoolean("pending");
            int how = order(getContext());
            String sig = (g == null ? "" : g.toString()) + (got == null ? "" : got.toString()) + linked + how + missFirst + (as == null ? "" : as.toString());
            if (sig.equals(drawn)) return;
            drawn = sig;
            shown = a;
            eyebrow.setText(g != null && !g.optString("console").isEmpty() ? g.optString("console") : console == null ? "" : console);
            title.setText(g != null && !g.optString("title").isEmpty() ? g.optString("title") : name == null ? "" : name);
            int total = g == null ? 0 : g.optInt("total", as == null ? 0 : as.length());
            if (g != null && !g.optString("icon").isEmpty()) {
                icon.setTag(R.id.badge_url, g.optString("icon"));
                if (revealed) badge(getContext(), icon, g.optString("icon"));
            }
            showLinks(g);
            if (linked && got != null && total > 0) {
                int n = got.optInt("got");
                SpannableStringBuilder sb = new SpannableStringBuilder(n + " of " + total + " · ");
                int from = sb.length();
                sb.append(number(got.optLong("points"))).append(" pts");
                sb.setSpan(new ForegroundColorSpan(GOLD), from, sb.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                summary.setText(sb);
                bar.set((float) n / total);
                bar.setVisibility(VISIBLE);
            } else {
                summary.setText(total > 0 ? total + (total == 1 ? " achievement" : " achievements") : "RetroAchievements");
                bar.setVisibility(GONE);
            }
            note.setVisibility(linked ? GONE : VISIBLE);
            status(null);
            order.setVisibility(!pending && as != null && as.length() > 1 ? VISIBLE : GONE);
            SpannableStringBuilder ob = new SpannableStringBuilder("Order  ");
            ob.setSpan(new ForegroundColorSpan(MUTED), 0, ob.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            order.setText(ob.append(ORDERS[how]));
            order.setContentDescription("Order: " + ORDERS[how] + ". Tap for the next order.");
            list.removeAllViews();
            badges.clear();
            if (pending || as == null) {
                miss.setVisibility(GONE);
                for (int i = 0; i < 6; i++) list.addView(placeholder(), rowLp());
                return;
            }
            if (as.length() == 0) status("This game's set has no achievements yet.");
            List<JSONObject> xs = new ArrayList<>();
            for (int i = 0; i < as.length(); i++) if (as.optJSONObject(i) != null) xs.add(as.optJSONObject(i));
            sort(xs, how, linked);
            int missing = 0;
            for (JSONObject x : xs) if (missable(x, linked)) missing++;
            miss.setVisibility(missing > 0 ? VISIBLE : GONE);
            if (missing > 0) {
                miss.setText(missing == 1 ? "1 missable achievement you haven't got: get it before moving on"
                        : missing + " missable achievements you haven't got: get them before moving on");
                miss.setContentDescription(miss.getText() + ". Tap to put " + (missing == 1 ? "it" : "them") + " first.");
                if (missFirst) Collections.sort(xs, Comparator.comparingInt((JSONObject x) -> missable(x, linked) ? 0 : 1));   // stable: the order otherwise
            }
            for (JSONObject x : xs) list.addView(row(x, linked), rowLp());
        }

        private LayoutParams rowLp() {
            LayoutParams lp = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            lp.bottomMargin = px(2);
            return lp;
        }

        private static final float BADGE = 56;

        private LinearLayout rowBox() {
            LinearLayout r = new LinearLayout(getContext());
            r.setGravity(Gravity.CENTER_VERTICAL);
            r.setPadding(px(8), px(8), px(10), px(8));
            r.setMinimumHeight(px(BADGE + 16));
            return r;
        }

        /** One achievement (.ph-mi, as the sheets' rows): the badge, its title and words, the points on the right. */
        private View row(JSONObject x, boolean linked) {
            Context c = getContext();
            boolean have = linked && !x.isNull("earned") && x.optLong("earned") > 0;
            LinearLayout r = rowBox();
            StateListDrawable s = new StateListDrawable();
            s.addState(new int[]{android.R.attr.state_focused}, ring(RAISE, 11));
            s.addState(new int[]{}, box(Color.TRANSPARENT, 0, 11));
            r.setBackground(s);
            r.setFocusable(true);
            ImageView b = rounded(c, 10);
            double rare = rarity(x);
            if (rare < 5) {   // a rare one: a thin gold edge
                GradientDrawable edge = box(Color.TRANSPARENT, 0, 10);
                edge.setStroke(Math.max(1, px(1.5f)), have ? GOLD : GOLD_DIM);
                b.setForeground(edge);
            }
            String url = have ? x.optString("badge") : x.optString("badgeLocked", x.optString("badge"));
            b.setTag(R.id.badge_url, url);
            badges.add(b);
            if (revealed) badge(c, b, url);
            r.addView(b, new LayoutParams(px(BADGE), px(BADGE)));
            LinearLayout words = new LinearLayout(c);
            words.setOrientation(VERTICAL);
            TextView t = text(c, x.optString("title"), 13.5f, have ? INK : 0xffb9b2cc, 600);
            t.setSingleLine(true);
            t.setEllipsize(TextUtils.TruncateAt.END);
            String type = x.isNull("type") ? "" : x.optString("type");
            String kind = type.equals("missable") ? "Missable" : type.equals("progression") ? "Progression" : type.equals("win_condition") ? "Finish" : null;
            if (kind == null) {
                words.addView(t);
            } else {
                // the title, then its tag right after it (the title gives way when they don't both fit)
                LinearLayout line = new LinearLayout(c);
                line.setGravity(Gravity.CENTER_VERTICAL);
                line.addView(t, new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
                boolean warn = kind.equals("Missable");
                TextView tg = text(c, kind, 10.5f, warn ? GOLD : MUTED, 600);
                tg.setSingleLine(true);
                tg.setPadding(px(7), px(1), px(7), px(1));
                tg.setBackground(box(Color.TRANSPARENT, warn ? 0x59f0b95a : LINE2, 99));
                LayoutParams tl = new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                tl.leftMargin = px(7);
                line.addView(tg, tl);
                words.addView(line, new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            }
            String what = have ? "Unlocked " + DateFormat.getDateInstance(DateFormat.MEDIUM).format(new Date(x.optLong("earned") * 1000))
                    + (x.optBoolean("hardcore") ? " · hardcore" : "") : x.optString("description");
            TextView d = text(c, what, 12, have ? SOFT : MUTED, 400);
            d.setMaxLines(2);
            d.setEllipsize(TextUtils.TruncateAt.END);
            d.setLineSpacing(0, 1.1f);
            LayoutParams dl = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            dl.topMargin = px(2);
            words.addView(d, dl);
            if (rare != Double.MAX_VALUE) {   // how many of the game's players have it
                TextView rr = text(c, players(rare), 11.5f, MUTED, 400);
                rr.setSingleLine(true);
                rr.setFontFeatureSettings("tnum");
                LayoutParams rl = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                rl.topMargin = px(2);
                words.addView(rr, rl);
            }
            LayoutParams wl = new LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1);
            wl.leftMargin = px(12);
            r.addView(words, wl);
            TextView p = text(c, String.valueOf(x.optInt("points")), 13, have ? GOLD : GOLD_DIM, 700);
            p.setFontFeatureSettings("tnum");
            LayoutParams pl = new LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            pl.leftMargin = px(10);
            r.addView(p, pl);
            r.setContentDescription(x.optString("title") + (kind == null ? "" : ", " + kind) + ", " + x.optInt("points") + " points, "
                    + (have ? "unlocked" : "not unlocked") + (rare != Double.MAX_VALUE ? ", " + players(rare) : ""));
            return r;
        }

        /** A row while the hub is still finding them: the badge's place and two lines, in the panels' faint fill. */
        private View placeholder() {
            Context c = getContext();
            LinearLayout r = rowBox();
            View b = new View(c);
            b.setBackground(box(RAISE, 0, 10));
            r.addView(b, new LayoutParams(px(BADGE), px(BADGE)));
            LinearLayout words = new LinearLayout(c);
            words.setOrientation(VERTICAL);
            View l1 = new View(c), l2 = new View(c);
            l1.setBackground(box(0x14ffffff, 0, 99));
            l2.setBackground(box(RAISE, 0, 99));
            words.addView(l1, new LayoutParams(px(140), px(11)));
            LayoutParams l2p = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, px(9));
            l2p.topMargin = px(9);
            l2p.rightMargin = px(40);
            words.addView(l2, l2p);
            LayoutParams wl = new LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1);
            wl.leftMargin = px(12);
            r.addView(words, wl);
            return r;
        }

        // the look, as This device's

        /** A small round-ended button (Order, Sign in my emulators, the links): ringed when the controller is on it
         *  (focused, or selected on the Duo's top screen). */
        private TextView chip(Context c, String label) {
            TextView t = text(c, label, 12, SOFT, 600);
            t.setSingleLine(true);
            t.setPadding(px(11), px(5), px(11), px(5));
            StateListDrawable s = new StateListDrawable();
            s.addState(new int[]{android.R.attr.state_focused}, ring(RAISE, 99));
            s.addState(new int[]{android.R.attr.state_selected}, ring(RAISE, 99));
            s.addState(new int[]{android.R.attr.state_pressed}, box(0x1fffffff, LINE2, 99));
            s.addState(new int[]{}, box(RAISE, LINE, 99));
            t.setBackground(s);
            t.setFocusable(true);
            t.setClickable(true);
            return t;
        }

        private ImageView rounded(Context c, float radius) {
            ImageView v = new ImageView(c);
            v.setScaleType(ImageView.ScaleType.CENTER_CROP);
            v.setBackground(box(PANEL_SOLID, 0, radius));
            v.setOutlineProvider(ViewOutlineProvider.BACKGROUND);
            v.setClipToOutline(true);
            return v;
        }

        private TextView text(Context c, String s, float size, int color, int weight) {
            TextView t = new TextView(c);
            t.setText(s);
            t.setTextSize(size);
            t.setTextColor(color);
            t.setTypeface(body);
            if (Build.VERSION.SDK_INT >= 26) t.setFontVariationSettings("'wght' " + weight);
            else if (weight >= 600) t.setTypeface(Typeface.DEFAULT_BOLD);
            return t;
        }

        private GradientDrawable box(int fill, int stroke, float radius) {
            GradientDrawable g = new GradientDrawable();
            g.setColor(fill);
            g.setCornerRadius(px(radius));
            if (stroke != 0) g.setStroke(Math.max(1, px(1)), stroke);
            return g;
        }

        private GradientDrawable ring(int fill, float radius) {
            GradientDrawable g = box(fill, 0, radius);
            g.setStroke(px(2), ACCENT2);
            return g;
        }
    }

    // the orders a game's achievements can be in (the Order button), kept as ra.order
    private static final String[] ORDERS = {"RetroAchievements", "Unlocked first", "Rarest", "Most points"};

    private static int order(Context c) {
        int how = Hub.prefs(c).getInt("ra.order", 0);
        return how >= 0 && how < ORDERS.length ? how : 0;
    }

    /** RetroAchievements' own order, the newest unlocks first (then the rest in its order), the fewest players first,
     *  or the most points first (a tie keeps RetroAchievements' order). */
    private static void sort(List<JSONObject> xs, int how, boolean linked) {
        if (how == 1) Collections.sort(xs, Comparator.comparingLong((JSONObject x) -> linked && !x.isNull("earned") ? -x.optLong("earned") : 0));
        else if (how == 2) Collections.sort(xs, Comparator.comparingDouble(Achievements::rarity));
        else if (how == 3) Collections.sort(xs, Comparator.comparingInt((JSONObject x) -> -x.optInt("points")));
    }

    /** A missable achievement you haven't got (linked only: without the link there's no telling). */
    private static boolean missable(JSONObject x, boolean linked) {
        return linked && "missable".equals(x.isNull("type") ? "" : x.optString("type")) && (x.isNull("earned") || x.optLong("earned") <= 0);
    }

    /** The share of the game's players who have it, as a percentage, or MAX_VALUE when the hub doesn't say. */
    private static double rarity(JSONObject x) {
        if (x.isNull("rarity")) return Double.MAX_VALUE;
        double r = x.optDouble("rarity", Double.MAX_VALUE);
        return Double.isNaN(r) ? Double.MAX_VALUE : r;
    }

    /** "12% of players", with one decimal under 10% ("4.3% of players"). */
    private static String players(double r) {
        return (r < 10 ? String.format(Locale.getDefault(), "%.1f", r) : String.valueOf(Math.round(r))) + "% of players";
    }

    static Typeface font(Context c, int res, Typeface fallback) {
        if (Build.VERSION.SDK_INT >= 26) {
            try {
                return c.getResources().getFont(res);
            } catch (Exception ignored) {
            }
        }
        return fallback;
    }
}

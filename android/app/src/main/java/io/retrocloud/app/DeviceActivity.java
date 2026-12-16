package io.retrocloud.app;

import android.Manifest;
import android.app.Activity;
import android.view.animation.OvershootInterpolator;
import android.widget.AdapterView;
import android.widget.PopupWindow;
import android.app.Dialog;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Paint;

import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.Editable;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.TextPaint;
import android.text.TextUtils;
import android.text.TextWatcher;
import android.text.style.ForegroundColorSpan;
import android.text.style.MetricAffectingSpan;
import android.text.style.RelativeSizeSpan;
import android.view.Gravity;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewOutlineProvider;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.BaseAdapter;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.GridView;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * "This device": the consoles this Android device is set up for (the console folders found on it), the games already
 * in them, and the hub games to download straight into them, each with its case art. Opened from the dashboard's menu
 * in the app, which hands over a key so there's no second sign-in. Works by touch and with a controller: the D-pad or
 * stick moves, A opens a game, B goes back, L / R change console (in a game: its tabs), Y changes what's shown, X
 * searches. With RetroAchievements linked on the dashboard, the head shows your points, each case how many of its
 * achievements you have, and an opened game its achievements (Achievements).
 */
public class DeviceActivity extends Activity implements Downloads.Listener {
    // the dashboard's dark look (Achievements draws with it too); gold is the dashboard's warn ink, for RetroAchievements
    static final int BG = 0xff0e0c14, PANEL = 0xd11c1926, PANEL_SOLID = 0xff1c1926, RAISE = 0x0dffffff, INK = 0xffece8f6,
            SOFT = 0xffcfc8e2, MUTED = 0xff8d86a1, DIM = 0xff6e6782, LINE = 0x14ffffff, LINE2 = 0x21ffffff, ACCENT = 0xff9b7be0,
            ACCENT2 = 0xffc4a8ff, ACCENT_INK = 0xff120f19, ACCENT_SOFT = 0x339b7be0, OK = 0xff3cc47a, OK_INK = 0xff7fe0a8,
            BAD_INK = 0xffff9b9b, SHEET = 0xff1a1724, RAIL = 0xff17141f, GOLD = 0xfff0b95a, GOLD_DIM = 0x99f0b95a;
    /** Game list apps to open after downloading, in the order to look for them. */
    private static final String[] GAME_LISTS = {"com.magneticchen.daijishou", "org.es_de.frontend", "org.pegasus_frontend.android"};
    private static final int ASK_STORAGE = 7;

    private final ExecutorService bg = Executors.newSingleThreadExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());
    private List<RomScan.Console> consoles = new ArrayList<>();
    // the consoles down the rail: every one Retro Cloud has (the ones set up here first), or with Installed on, the
    // ones with games here
    private final List<RomScan.Console> ready = new ArrayList<>();
    private final Map<String, List<JSONObject>> nas = new HashMap<>();
    private final Set<Downloads.Job> applied = new HashSet<>();
    private int tab;
    private boolean installedOnly;   // the rail's Installed switch: only the games on this device
    private String lastConsole;      // the console last chosen: switching Installed back off returns to it
    private String query = "";
    private boolean loading, loaded, offline, pad;
    private float dp;
    private Typeface display, displaySemi, body;   // Chakra Petch for headings and consoles, Inter for the rest

    private LinearLayout tabs;
    private TextView status, empty, folderBtn, noticeText, gameListBtn, points;
    private View permPanel, signPanel, setupPanel, noticePanel, tabsScroll;
    private TextView setupOpen, setupHide;
    private LinearLayout installedRow;
    private View installedKnob, installedTrack;
    private EditText search;
    private GridView grid;
    private final Tiles adapter = new Tiles();

    // ------------------------------------------------------------------ set up

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        dp = getResources().getDisplayMetrics().density;
        display = font(R.font.chakra_petch_bold, Typeface.create("sans-serif-condensed", Typeface.BOLD));
        displaySemi = font(R.font.chakra_petch_semibold, display);
        body = font(R.font.inter, Typeface.DEFAULT);
        takeKey(getIntent());
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        setContentView(build());
        Downloads.I.resume(this);   // downloads Android stopped when it closed the app carry on
        Downloads.I.listen(this);
        bg.execute(() -> {   // RetroAchievements as it was last time, while the hub is asked (load)
            Achievements.kept(this);
            main.post(this::achievementsChanged);
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (takeKey(intent)) {   // another account's key: nothing kept from the last one
            loaded = false;
            lastCs = null;
            Achievements.forget(this);
            achievementsChanged();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        boolean access = hasAccess();
        permPanel.setVisibility(access ? View.GONE : View.VISIBLE);
        boolean key = Hub.key(this) != null;
        signPanel.setVisibility(access && !key ? View.VISIBLE : View.GONE);
        showSetup(access && key);
        if (access && key && !loaded && !loading) {
            if (lastCs != null) shown(lastCs, lastBy, false);   // the last look, straight away
            if (lastCs == null || System.currentTimeMillis() - lastAt > FRESH) load();
        }
        main.removeCallbacks(lookAgain);
        if (access && key) main.postDelayed(lookAgain, FRESH);
        updateGameListButton();
        changed();
        EmulatorLogin.again(this);   // the person's login changed since this device's emulators had it: signed in again
    }

    @Override
    protected void onPause() {
        main.removeCallbacks(lookAgain);   // only every ten minutes while it's open
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        Downloads.I.listen(null);
        super.onDestroy();
    }

    private long setupSeen = -1;

    /** Set up this device: offered until every console has a save syncing; after setting up, the console folders are looked for again. */
    private void showSetup(boolean can) {
        SharedPreferences sp = Hub.prefs(this);
        boolean done = sp.getString("setup.plan", null) != null;
        // all saved, finished, or put away with Hide (before setting up too: the dashboard's Add a device still opens Set up)
        boolean away = sp.getBoolean("setup.bannerHidden", false)
                || done && (sp.getBoolean("setup.allSaved", false) || sp.getBoolean("setup.finished", false));
        setupPanel.setVisibility(can && !away ? View.VISIBLE : View.GONE);
        setupHide.setVisibility(View.VISIBLE);
        LinearLayout p = (LinearLayout) setupPanel;
        ((TextView) p.getChildAt(0)).setText(done ? "Set up. Some consoles haven't had a save land in their folder yet: the checklist shows which."
                : "New here? Set up this device: a Retro Cloud folder for games and saves, Syncthing connected, and every emulator "
                + "checked, so saves sync from the first game.");
        setupOpen.setText(done ? "Open the checklist" : "Set up this device");
        long at = sp.getLong("setup.at", 0);
        if (setupSeen >= 0 && at != setupSeen) loaded = false;
        setupSeen = at;
    }

    private boolean takeKey(Intent intent) {
        String k = intent == null ? null : intent.getStringExtra("key");
        if (k == null || !k.startsWith("rca_")) return false;
        Hub.setKey(this, k);
        ConflictJob.schedule(this);
        return true;
    }

    private boolean hasAccess() {
        if (Build.VERSION.SDK_INT >= 30) return Environment.isExternalStorageManager();
        return checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED;
    }

    private void askAccess() {
        if (Build.VERSION.SDK_INT >= 30) {
            try {
                startActivity(new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:" + getPackageName())));
            } catch (Exception e) {
                startActivity(new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION));
            }
        } else {
            requestPermissions(new String[]{Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.WRITE_EXTERNAL_STORAGE}, ASK_STORAGE);
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        onResume();
    }

    // ------------------------------------------------------------------ loading

    /** The hub's games by console. */
    private static Map<String, List<JSONObject>> byConsole(JSONObject lib) {
        Map<String, List<JSONObject>> by = new HashMap<>();
        JSONArray games = lib.optJSONArray("games");
        for (int i = 0; games != null && i < games.length(); i++) {
            JSONObject g = games.optJSONObject(i);
            List<JSONObject> l = by.get(g.optString("system"));
            if (l == null) by.put(g.optString("system"), l = new ArrayList<>());
            l.add(g);
        }
        return by;
    }

    private File libraryCache() {
        return new File(getFilesDir(), "library.json");
    }

    /** The dashboard's consoles and games, then the folders on this device. Without the dashboard (no internet), the
     *  last list it sent is used, so the games already here still show. */
    private void load() {
        loading = true;
        status.setText("Looking for your game folders…");
        Map<String, String> preferred = new HashMap<>();
        for (Map.Entry<String, ?> e : Hub.prefs(this).getAll().entrySet())
            if (e.getKey().startsWith("dest.")) preferred.put(e.getKey().substring(5), String.valueOf(e.getValue()));
        bg.execute(() -> {
            JSONObject lib;
            boolean off = false;
            if (lastCs == null) {   // the app was closed: the hub's list kept on the device first, while the hub is asked
                try {
                    JSONObject kept = new JSONObject(new String(Files.readAllBytes(libraryCache().toPath()), StandardCharsets.UTF_8));
                    List<RomScan.Console> cs0 = RomScan.consoles(kept);
                    RomScan.scan(this, cs0, preferred);
                    Map<String, List<JSONObject>> by0 = byConsole(kept);
                    main.post(() -> { shown(cs0, by0, false); loading = true; });
                } catch (Exception none) { /* nothing kept yet */ }
            }
            try {
                lib = Hub.library(this);
                try (FileOutputStream out = new FileOutputStream(libraryCache())) {
                    out.write(lib.toString().getBytes(StandardCharsets.UTF_8));
                }
            } catch (Hub.SignIn e) {
                main.post(this::signedOut);
                return;
            } catch (Exception e) {
                try {
                    lib = new JSONObject(new String(Files.readAllBytes(libraryCache().toPath()), StandardCharsets.UTF_8));
                    off = true;
                } catch (Exception none) {
                    String why = e.getMessage();
                    main.post(() -> {
                        loading = false;
                        status.setText("Can't reach Retro Cloud: " + why);
                    });
                    return;
                }
            }
            List<RomScan.Console> cs = RomScan.consoles(lib);
            RomScan.scan(this, cs, preferred);
            Map<String, List<JSONObject>> by = byConsole(lib);
            if (!off) { lastCs = cs; lastBy = by; lastAt = System.currentTimeMillis(); }
            boolean wasOff = off;
            main.post(() -> shown(cs, by, wasOff));
            if (wasOff) return;
            Achievements.refresh(this);   // your points, and each game's count for its case
            main.post(this::achievementsChanged);
            for (RomScan.Console x : cs) {   // 3DS updates and DLC for the games here (the hub can't send them to this device)
                if (!"3ds".equals(x.id) || x.roms.isEmpty()) continue;
                try {
                    File root = new File(Hub.prefs(this).getString("setup.root", new File(android.os.Environment.getExternalStorageDirectory(), "Retro Cloud").getAbsolutePath()));
                    int got = Updates3ds.sync(this, root, x.roms, what -> main.post(() -> status.setText(what)));
                    if (got > 0) main.post(() -> Toast.makeText(this, got == 1 ? "A 3DS game update is ready in Azahar" : got + " 3DS game updates are ready in Azahar", Toast.LENGTH_LONG).show());
                } catch (Exception e) {
                    String why = e.getMessage();
                    main.post(() -> Toast.makeText(this, "3DS updates: " + why, Toast.LENGTH_LONG).show());
                }
                main.post(this::updateStatus);
            }
        });
    }

    // The last look (the hub's games and the folders found here), kept while the app runs: This device opens on it at
    // once and looks again in the background when it's over FRESH old, and every FRESH while it's open. After the app
    // was closed, the hub's list kept on the device (libraryCache) is shown first while the hub is asked again.
    private static final long FRESH = 10 * 60_000L;
    private static List<RomScan.Console> lastCs;
    private static Map<String, List<JSONObject>> lastBy;
    private static long lastAt;
    private final Runnable lookAgain = new Runnable() {
        @Override public void run() {
            if (!loading && hasAccess() && Hub.key(DeviceActivity.this) != null) load();
            main.postDelayed(this, FRESH);
        }
    };

    private void shown(List<RomScan.Console> cs, Map<String, List<JSONObject>> by, boolean off) {
        loading = false;
        loaded = true;
        offline = off;
        String was = tab < ready.size() ? ready.get(tab).id : null;
        consoles = cs;
        nas.clear();
        nas.putAll(by);
        fillRail();
        tab = 0;
        for (int i = 0; i < ready.size(); i++) if (ready.get(i).id.equals(was)) tab = i;
        applied.clear();
        applied.addAll(Downloads.I.finished());
        renderTabs();
        render();
        updateStatus();
        fetchAhead();
        topScreen();
        followGame();   // looked again (a console set up, a refresh): an opened game shows it
        fillHere();
    }

    private void fillRail() {
        ready.clear();
        for (RomScan.Console c : consoles) if (!c.places.isEmpty() && (!installedOnly || !c.roms.isEmpty())) ready.add(c);
        if (!installedOnly) for (RomScan.Console c : consoles) if (c.places.isEmpty()) ready.add(c);
    }

    /** Every cover not kept yet, the console on show first, so from now on they all show at once. */
    private void fetchAhead() {
        List<RomScan.Console> order = new ArrayList<>(ready);
        RomScan.Console c = current();
        if (c != null) {
            order.remove(c);
            order.add(0, c);
        }
        List<String> items = new ArrayList<>();
        for (RomScan.Console x : order) {
            Set<String> here = new HashSet<>();
            for (File f : x.roms) here.add(RomScan.stem(f.getName()));
            List<JSONObject> games = nas.get(x.id);
            for (JSONObject g : games == null ? new ArrayList<JSONObject>() : games)
                if (!here.contains(RomScan.stem(g.optString("file")))) items.add(Art.key(g));   // games here use their own art
        }
        Art.I.ahead(this, items);
    }

    private void updateStatus() {
        int games = 0, setUp = 0;
        for (RomScan.Console c : consoles) {
            games += c.roms.size();
            if (!c.places.isEmpty()) setUp++;
        }
        String s = setUp == 0 ? "No game folders found yet" :
                setUp + (setUp == 1 ? " console" : " consoles") + " set up · " + games + (games == 1 ? " game" : " games") + " here";
        status.setText(offline ? s + " · can't reach Retro Cloud, showing the last list" : s);
    }

    private void signedOut() {
        loading = false;
        Hub.setKey(this, null);
        signPanel.setVisibility(View.VISIBLE);
        status.setText("Not signed in");
    }

    // ------------------------------------------------------------------ the look

    private int px(float v) {
        return Math.round(v * dp);
    }

    private Typeface font(int res, Typeface fallback) {
        if (Build.VERSION.SDK_INT >= 26) {
            try {
                return getResources().getFont(res);
            } catch (Exception ignored) {
            }
        }
        return fallback;
    }

    /** Inter at a weight (400 to 700; Inter is one variable font). */
    private void face(TextView t, int weight) {
        t.setTypeface(body);
        if (Build.VERSION.SDK_INT >= 26) t.setFontVariationSettings("'wght' " + weight);
        else if (weight >= 600) t.setTypeface(Typeface.DEFAULT_BOLD);
    }

    private TextView text(String s, float size, int color, int weight) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(size);
        t.setTextColor(color);
        face(t, weight);
        return t;
    }

    /** A rounded box with a 1dp edge (none when stroke is 0). */
    private GradientDrawable box(int fill, int stroke, float radius) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(fill);
        g.setCornerRadius(px(radius));
        if (stroke != 0) g.setStroke(Math.max(1, px(1)), stroke);
        return g;
    }

    /** The controller's highlight: a 2dp ring in the light accent. */
    private GradientDrawable ring(int fill, float radius) {
        GradientDrawable g = box(fill, 0, radius);
        g.setStroke(px(2), ACCENT2);
        return g;
    }

    private static Drawable states(Drawable focusedOn, Drawable focused, Drawable pressed, Drawable on, Drawable normal) {
        StateListDrawable s = new StateListDrawable();
        s.addState(new int[]{android.R.attr.state_focused, android.R.attr.state_selected}, focusedOn);
        s.addState(new int[]{android.R.attr.state_focused}, focused);
        s.addState(new int[]{android.R.attr.state_pressed}, pressed);
        s.addState(new int[]{android.R.attr.state_selected}, on);
        s.addState(new int[]{}, normal);
        return s;
    }

    private static ColorStateList onOff(int on, int off) {
        return new ColorStateList(new int[][]{{android.R.attr.state_selected}, {}}, new int[]{on, off});
    }

    /** A pill: Game list, the filters, where downloads go, and the panels' buttons. Selected, it's the solid accent. */
    private TextView pill(String s) {
        TextView t = text(s, 12.5f, SOFT, 600);
        t.setTextColor(onOff(ACCENT_INK, SOFT));
        t.setGravity(Gravity.CENTER);
        t.setSingleLine(true);
        t.setEllipsize(TextUtils.TruncateAt.END);
        t.setPadding(px(11), px(6), px(11), px(6));
        t.setBackground(states(ring(ACCENT, 99), ring(RAISE, 99), box(0x1fffffff, LINE2, 99), box(ACCENT, ACCENT, 99), box(RAISE, LINE, 99)));
        t.setFocusable(true);
        t.setClickable(true);
        return t;
    }

    /** A square icon button (back, look again). */
    private ImageView iconButton(int icon, String what) {
        ImageView v = new ImageView(this);
        v.setImageResource(icon);
        v.setImageTintList(ColorStateList.valueOf(SOFT));
        v.setScaleType(ImageView.ScaleType.CENTER);
        v.setBackground(states(ring(RAISE, 10), ring(RAISE, 10), box(0x1fffffff, LINE2, 10), box(RAISE, LINE, 10), box(RAISE, LINE, 10)));
        v.setContentDescription(what);
        v.setFocusable(true);
        v.setClickable(true);
        return v;
    }

    /** Inter inside a line of Chakra Petch (a console's game count). */
    private final class Face extends MetricAffectingSpan {
        private final int weight;

        Face(int weight) {
            this.weight = weight;
        }

        private void apply(TextPaint p) {
            p.setTypeface(body);
            if (Build.VERSION.SDK_INT >= 26) p.setFontVariationSettings("'wght' " + weight);
        }

        @Override
        public void updateDrawState(TextPaint p) {
            apply(p);
        }

        @Override
        public void updateMeasureState(TextPaint p) {
            apply(p);
        }
    }

    /** A console's chip: its name, then how many of its games are here (count below 0: none shown). */
    private TextView consoleChip(String name, int count) {
        TextView t = new TextView(this);
        t.setTypeface(display);
        t.setTextSize(13);
        SpannableStringBuilder sb = new SpannableStringBuilder(name);
        if (count >= 0) {
            sb.append(" ");
            int from = sb.length();
            sb.append(String.valueOf(count));
            int to = sb.length();
            sb.setSpan(new Face(500), from, to, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            sb.setSpan(new RelativeSizeSpan(11.5f / 13), from, to, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            sb.setSpan(new ForegroundColorSpan(MUTED), from, to, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
        t.setText(sb);
        t.setTextColor(onOff(Color.WHITE, SOFT));
        t.setSingleLine(true);
        t.setGravity(Gravity.CENTER);
        t.setPadding(px(12), px(7), px(12), px(7));
        t.setBackground(states(ring(ACCENT_SOFT, 11), ring(PANEL, 11), box(RAISE, LINE2, 11), box(ACCENT_SOFT, 0x73c4a8ff, 11), box(PANEL, LINE, 11)));
        t.setFocusable(true);
        t.setClickable(true);
        return t;
    }

    private LinearLayout.LayoutParams gap(int w, int h, float right) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(w, h);
        lp.rightMargin = px(right);
        return lp;
    }

    /** A panel of words with a button (access, sign in, set up). */
    private View panel(String words, String button, View.OnClickListener go) {
        LinearLayout p = new LinearLayout(this);
        p.setOrientation(LinearLayout.VERTICAL);
        p.setBackground(box(PANEL, LINE, 14));
        p.setPadding(px(12), px(10), px(12), px(10));
        TextView t = text(words, 12.5f, 0xffb9b2cc, 400);
        t.setLineSpacing(0, 1.15f);
        p.addView(t);
        TextView b = pill(button);
        b.setSelected(true);
        b.setOnClickListener(go);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = px(8);
        p.addView(b, lp);
        return p;
    }

    private View line() {
        View v = new View(this);
        v.setBackgroundColor(LINE);
        return v;
    }

    // ------------------------------------------------------------------ the screen

    // The screen's pieces are made once (build) and laid out for the way the device is held (arrange): upright, rows
    // down the screen under the head; sideways (the Duo's usual way), the consoles down a rail on the left and
    // everything else on one slim row, the system bars hidden, so the most cases fit on screen.
    private FrameLayout frame;   // the screen, the round button over it, and an opened game over both
    private LinearLayout root, header, titleBlock, rail;
    private TextView menuBtn;
    private ImageView back, again;
    private View body0, headLine, railLine;
    private ScrollView tabsV;
    private HorizontalScrollView tabsH;
    private boolean land;

    private View build() {
        root = new LinearLayout(this);
        root.setBackgroundColor(BG);
        frame = new FrameLayout(this);
        frame.setBackgroundColor(BG);
        frame.addView(root, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        menuBtn = new TextView(this);
        menuBtn.setText("•••");
        menuBtn.setTextColor(ACCENT_INK);
        menuBtn.setTextSize(15);
        menuBtn.setTypeface(displaySemi);
        menuBtn.setGravity(Gravity.CENTER);
        GradientDrawable fab = new GradientDrawable();
        fab.setShape(GradientDrawable.OVAL);
        fab.setColor(ACCENT);
        menuBtn.setBackground(fab);
        menuBtn.setElevation(px(6));
        menuBtn.setContentDescription("Settings for this screen");
        menuBtn.setFocusable(true);
        menuBtn.setOnClickListener(v -> menu());
        FrameLayout.LayoutParams fl = new FrameLayout.LayoutParams(px(48), px(48), Gravity.BOTTOM | Gravity.END);
        fl.setMargins(0, 0, px(18), px(18));
        frame.addView(menuBtn, fl);
        // a pop as it appears (Android leaves it out when animations are switched off)
        menuBtn.setScaleX(.3f);
        menuBtn.setScaleY(.3f);
        menuBtn.setAlpha(0f);
        menuBtn.animate().scaleX(1f).scaleY(1f).alpha(1f).setStartDelay(150).setDuration(320).setInterpolator(new OvershootInterpolator(2.2f)).start();
        frame.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                Insets i = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                v.setPadding(i.left, i.top, i.right, i.bottom);
            } else {
                v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return insets;
        });

        back = iconButton(R.drawable.ic_back, "Back");
        back.setOnClickListener(v -> finish());
        titleBlock = new LinearLayout(this);
        titleBlock.setOrientation(LinearLayout.VERTICAL);
        TextView title = new TextView(this);
        title.setText("This device");
        title.setTextColor(INK);
        title.setTextSize(19);
        title.setTypeface(displaySemi);
        title.setSingleLine(true);
        titleBlock.addView(title);
        status = text("", 11.5f, MUTED, 400);
        status.setSingleLine(true);
        status.setEllipsize(TextUtils.TruncateAt.END);
        titleBlock.addView(status);
        gameListBtn = pill("Game list");
        gameListBtn.setOnClickListener(v -> openGameList());
        again = iconButton(R.drawable.ic_refresh, "Refresh");   // in the round button's sheet now (menu)
        again.setOnClickListener(v -> {
            if (!loading && hasAccess() && Hub.key(this) != null) load();
        });
        // your RetroAchievements points, when you've linked it on the dashboard: a gold trophy and the number
        points = text("", 13, GOLD, 600);
        points.setFontFeatureSettings("tnum");
        points.setSingleLine(true);
        points.setGravity(Gravity.CENTER_VERTICAL);
        points.setCompoundDrawablesRelativeWithIntrinsicBounds(R.drawable.ic_trophy, 0, 0, 0);
        points.setCompoundDrawableTintList(ColorStateList.valueOf(GOLD));
        points.setCompoundDrawablePadding(px(5));
        points.setPadding(px(10), px(5), px(11), px(5));
        points.setBackground(states(ring(RAISE, 99), ring(RAISE, 99), box(0x1fffffff, LINE2, 99), box(RAISE, LINE, 99), box(RAISE, LINE, 99)));
        points.setVisibility(View.GONE);
        // tapped (or A): Sign in my emulators, with the same RetroAchievements login
        points.setFocusable(true);
        points.setClickable(true);
        points.setOnClickListener(v -> openEmulatorLogin());
        header = new LinearLayout(this);
        header.setGravity(Gravity.CENTER_VERTICAL);
        headLine = line();
        railLine = new View(this);
        railLine.setBackgroundColor(LINE2);

        permPanel = panel("Retro Cloud needs \"All files access\" to see your game folders and put new games in them. "
                + "Turn it on for Retro Cloud on the next screen, then come back.", "Allow access", v -> askAccess());
        signPanel = panel("Open This device from the Retro Cloud app's menu once more to sign in here.", "Open Retro Cloud", v -> {
            startActivity(new Intent(this, StartActivity.class));   // both screens on a dual-screen console
            finish();
        });
        signPanel.setVisibility(View.GONE);
        // a device not set up yet: one Retro Cloud folder, Syncthing and every emulator, checked (SetupActivity)
        setupPanel = panel("New here? Set up this device: a Retro Cloud folder for games and saves, Syncthing connected, and every emulator "
                + "checked, so saves sync from the first game.", "Set up this device", v -> startActivity(new Intent(this, SetupActivity.class)));
        setupPanel.setVisibility(View.GONE);
        {   // Hide puts the reminder away for good (the checklist stays on the dashboard: the device › Set up this device)
            LinearLayout sp = (LinearLayout) setupPanel;
            setupOpen = (TextView) sp.getChildAt(1);
            ViewGroup.LayoutParams olp = setupOpen.getLayoutParams();
            sp.removeView(setupOpen);
            LinearLayout row = new LinearLayout(this);
            row.setGravity(Gravity.CENTER_VERTICAL);
            row.addView(setupOpen, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            setupHide = pill("Hide");
            setupHide.setOnClickListener(v -> {
                Hub.prefs(this).edit().putBoolean("setup.bannerHidden", true).apply();
                setupPanel.setVisibility(View.GONE);
            });
            LinearLayout.LayoutParams hl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            hl.leftMargin = px(6);
            row.addView(setupHide, hl);
            sp.addView(row, olp);
        }

        // the consoles set up here, then "More consoles": across the top, or down the rail
        tabs = new LinearLayout(this);
        tabsH = new HorizontalScrollView(this);
        tabsH.setHorizontalScrollBarEnabled(false);
        tabsV = new ScrollView(this);
        tabsV.setVerticalScrollBarEnabled(false);
        tabsScroll = tabsH;

        // Installed: on, only the games on this device (and the consoles they're for); off, every console and every
        // game Retro Cloud has, to go through and download (Y on a controller)
        installedOnly = Hub.prefs(this).getBoolean("device.installedOnly", false);
        installedRow = new LinearLayout(this);
        installedRow.setGravity(Gravity.CENTER_VERTICAL);
        installedRow.setPadding(px(12), px(7), px(10), px(7));
        installedRow.addView(text("Installed", 14, INK, 600), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        FrameLayout track = new FrameLayout(this);
        track.setPadding(px(2), 0, px(2), 0);
        installedKnob = new View(this);
        GradientDrawable knob = new GradientDrawable();
        knob.setShape(GradientDrawable.OVAL);
        knob.setColor(0xffffffff);
        installedKnob.setBackground(knob);
        track.addView(installedKnob, new FrameLayout.LayoutParams(px(16), px(16), Gravity.CENTER_VERTICAL | Gravity.START));
        installedTrack = track;
        LinearLayout.LayoutParams tl = new LinearLayout.LayoutParams(px(36), px(20));
        tl.leftMargin = px(10);
        installedRow.addView(track, tl);
        StateListDrawable ib0 = new StateListDrawable();
        ib0.addState(new int[]{android.R.attr.state_focused}, ring(0x22ffffff, 10));
        ib0.addState(new int[]{}, box(0x990e0c14, LINE2, 10));
        installedRow.setBackground(ib0);
        installedRow.setFocusable(true);
        installedRow.setClickable(true);
        installedRow.setOnClickListener(v -> setInstalled(!installedOnly));
        paintInstalled();
        folderBtn = pill("");
        folderBtn.setOnClickListener(v -> chooseFolder());
        search = new EditText(this);
        search.setHint("Search");
        search.setHintTextColor(MUTED);
        search.setTextColor(INK);
        search.setTextSize(13);
        face(search, 400);
        search.setSingleLine(true);
        search.setImeOptions(EditorInfo.IME_ACTION_SEARCH | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        StateListDrawable sb = new StateListDrawable();
        sb.addState(new int[]{android.R.attr.state_focused}, ring(0x990e0c14, 11));
        sb.addState(new int[]{}, box(0x990e0c14, LINE2, 11));
        search.setBackground(sb);
        search.setPadding(px(11), px(8), px(11), px(8));
        search.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence s, int a, int b, int c) {}
            public void onTextChanged(CharSequence s, int a, int b, int c) {}
            public void afterTextChanged(Editable s) {
                query = RomScan.norm(s.toString());
                render();
            }
        });
        search.setOnEditorActionListener((v, id, e) -> {
            hideKeyboard();
            grid.requestFocus();
            return true;
        });

        // after downloading: the game list has to look again
        LinearLayout notice = new LinearLayout(this);
        notice.setOrientation(LinearLayout.VERTICAL);
        notice.setBackground(box(0xff1d3326, 0x593cc47a, 14));
        notice.setPadding(px(12), px(10), px(12), px(10));
        noticeText = text("", 13, INK, 400);
        noticeText.setLineSpacing(0, 1.15f);
        notice.addView(noticeText);
        LinearLayout acts = new LinearLayout(this);
        TextView open = pill("Open game list");
        open.setOnClickListener(v -> openGameList());
        acts.addView(open, gap(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, 6));
        TextView done = pill("OK");
        done.setOnClickListener(v -> {
            Downloads.I.forgetFinished();
            noticePanel.setVisibility(View.GONE);
            grid.requestFocus();
        });
        acts.addView(done, gap(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, 0));
        LinearLayout.LayoutParams al = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        al.topMargin = px(8);
        notice.addView(acts, al);
        noticePanel = notice;
        notice.setVisibility(View.GONE);

        // the games, as their cases
        FrameLayout b = new FrameLayout(this);
        grid = new GridView(this);
        grid.setStretchMode(GridView.STRETCH_COLUMN_WIDTH);
        grid.setClipToPadding(false);
        grid.setClipChildren(false);   // the cases' shadows
        grid.setDrawSelectorOnTop(true);
        StateListDrawable sel = new StateListDrawable();
        sel.addState(new int[]{android.R.attr.state_pressed}, box(0x1fffffff, 0, 12));
        sel.addState(new int[]{}, ring(Color.TRANSPARENT, 12));
        grid.setSelector(sel);
        grid.setAdapter(adapter);
        grid.setOnItemClickListener((p, v, pos, id) -> { pick(adapter.get(pos)); openGame(adapter.get(pos)); });
        grid.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> p, View v, int pos, long id) { pick(adapter.get(pos)); }
            @Override public void onNothingSelected(AdapterView<?> p) {}
        });
        b.addView(grid);
        empty = text("", 13, MUTED, 400);
        empty.setGravity(Gravity.CENTER);
        empty.setPadding(px(32), px(32), px(32), px(32));
        b.addView(empty, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        body0 = b;

        rail = new LinearLayout(this);
        rail.setOrientation(LinearLayout.VERTICAL);
        rail.setBackgroundColor(RAIL);

        arrange(getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE);
        return (View) root.getParent();   // the frame: the screen and the round button over it
    }

    @Override
    public void onConfigurationChanged(Configuration c) {
        super.onConfigurationChanged(c);
        boolean l = c.orientation == Configuration.ORIENTATION_LANDSCAPE;
        if (l != land) arrange(l);
    }

    private static void detach(View v) {
        if (v != null && v.getParent() instanceof ViewGroup) ((ViewGroup) v.getParent()).removeView(v);
    }

    private LinearLayout.LayoutParams wrap(int h, float right) {
        return gap(ViewGroup.LayoutParams.WRAP_CONTENT, h, right);
    }

    private LinearLayout.LayoutParams fill(float l, float t, float r, float b) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(px(l), px(t), px(r), px(b));
        return lp;
    }

    private LinearLayout.LayoutParams hairline() {
        return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Math.max(1, px(1)));
    }

    /** Puts the pieces in place for upright (rows down the screen) or sideways (a rail on the left, one slim row). */
    private void arrange(boolean landscape) {
        land = landscape;
        for (View v : new View[]{back, titleBlock, status, gameListBtn, again, points, permPanel, signPanel, setupPanel, tabs, tabsH, tabsV, installedRow,
                folderBtn, search, noticePanel, body0, header, rail, headLine, railLine}) detach(v);
        root.removeAllViews();
        header.removeAllViews();
        rail.removeAllViews();
        hideBars(landscape);
        TextView title = (TextView) titleBlock.getChildAt(0);
        int ib = px(34);

        if (!landscape) {
            root.setOrientation(LinearLayout.VERTICAL);
            title.setTextSize(19);
            // fresh layout settings each time: a view keeps its last parent's otherwise (sideways, the status line's
            // made it zero wide here after turning back upright)
            titleBlock.addView(status, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            header.setPadding(px(14), px(8), px(14), px(10));
            header.addView(back, gap(ib, ib, 10));
            header.addView(titleBlock, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            header.addView(points, gap(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, 0));
            root.addView(header, fill(0, 0, 0, 0));
            root.addView(headLine, hairline());
            // then as the phone app's page: the reminder, the panels, the consoles, search, what to show, the cases
            root.addView(noticePanel, fill(14, 12, 14, 0));
            root.addView(permPanel, fill(14, 12, 14, 0));
            root.addView(signPanel, fill(14, 12, 14, 0));
            root.addView(setupPanel, fill(14, 12, 14, 0));
            tabs.setOrientation(LinearLayout.HORIZONTAL);
            tabsH.setPadding(px(14), 0, px(14), 0);
            tabsH.setClipToPadding(false);
            tabsH.addView(tabs, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            tabsScroll = tabsH;
            LinearLayout tr = new LinearLayout(this);
            tr.setGravity(Gravity.CENTER_VERTICAL);
            tr.addView(tabsH, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            tr.addView(installedRow, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, px(38)));
            root.addView(tr, fill(0, 12, 14, 0));
            root.addView(search, fill(14, 12, 14, 0));
            root.addView(body0, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
            grid.setNumColumns(3);
            grid.setHorizontalSpacing(px(10));
            grid.setVerticalSpacing(px(14));
            grid.setPadding(px(14), px(12), px(14), px(16));
        } else {
            root.setOrientation(LinearLayout.HORIZONTAL);
            // the rail: back and the title, the consoles, where downloads go, the controller's buttons
            rail.setPadding(px(10), px(10), px(10), px(10));
            LinearLayout top = new LinearLayout(this);
            top.setGravity(Gravity.CENTER_VERTICAL);
            top.addView(back, gap(ib, ib, 8));
            title.setTextSize(16);
            top.addView(titleBlock, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            rail.addView(top, fill(0, 0, 0, 10));
            rail.addView(installedRow, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, px(38)));
            View sep = new View(this);
            sep.setBackgroundColor(LINE2);
            LinearLayout.LayoutParams sl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Math.max(1, px(1)));
            sl.topMargin = px(10);
            sl.bottomMargin = px(10);
            rail.addView(sep, sl);
            tabs.setOrientation(LinearLayout.VERTICAL);
            tabsV.setPadding(0, 0, 0, 0);
            tabsV.addView(tabs, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
            tabsScroll = tabsV;
            rail.addView(tabsV, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
            root.addView(rail, new LinearLayout.LayoutParams(px(178), ViewGroup.LayoutParams.MATCH_PARENT));
            root.addView(railLine, new LinearLayout.LayoutParams(Math.max(1, px(1)), ViewGroup.LayoutParams.MATCH_PARENT));

            // everything else: one slim row (what was found, what to show, search, buttons), then the cases
            LinearLayout main = new LinearLayout(this);
            main.setOrientation(LinearLayout.VERTICAL);
            header.setPadding(px(12), px(6), px(12), px(6));
            header.addView(status, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            header.addView(points, gap(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, 10));
            header.addView(search, new LinearLayout.LayoutParams(px(190), ViewGroup.LayoutParams.WRAP_CONTENT));
            main.addView(header, fill(0, 0, 0, 0));
            main.addView(headLine, hairline());
            main.addView(noticePanel, fill(12, 8, 12, 0));
            main.addView(permPanel, fill(12, 8, 12, 0));
            main.addView(signPanel, fill(12, 8, 12, 0));
            main.addView(setupPanel, fill(12, 8, 12, 0));
            main.addView(body0, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
            root.addView(main, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1));
            grid.setNumColumns(6);
            grid.setHorizontalSpacing(px(10));
            grid.setVerticalSpacing(px(14));
            grid.setPadding(px(12), px(10), px(12), px(16));
        }
        render();
        renderTabs();
        adapter.notifyDataSetChanged();
    }

    /** Sideways, the status and navigation bars hide (a swipe from the edge brings them back), as in the app itself. */
    private void hideBars(boolean hide) {
        getWindow().getDecorView();   // the window's own view: made now if the screen isn't shown yet
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c == null) return;
            if (hide) {
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                c.hide(WindowInsets.Type.systemBars());
            } else {
                c.show(WindowInsets.Type.systemBars());
            }
        } else {
            getWindow().getDecorView().setSystemUiVisibility(hide ? View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_FULLSCREEN
                    | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_LAYOUT_STABLE : 0);
        }
    }

    /** The rail's consoles (see ready), by name only. */
    private void renderTabs() {
        if (tabs == null) return;
        tabs.removeAllViews();
        for (int i = 0; i < ready.size(); i++) {
            int t = i;
            TextView c = consoleChip(ready.get(i).shortName, -1);
            c.setContentDescription(ready.get(i).name);
            c.setSelected(i == tab);
            c.setOnClickListener(v -> selectTab(t));
            if (land) {
                c.setGravity(Gravity.CENTER_VERTICAL | Gravity.START);
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, px(38));
                lp.bottomMargin = px(6);
                tabs.addView(c, lp);
            } else {
                tabs.addView(c, wrap(ViewGroup.LayoutParams.WRAP_CONTENT, 6));
            }
        }
    }

    private void selectTab(int t) {
        int n = Math.max(1, ready.size());
        tab = ((t % n) + n) % n;
        for (int i = 0; i < ready.size() && i < tabs.getChildCount(); i++) tabs.getChildAt(i).setSelected(i == tab);
        View c = tabs.getChildAt(tab);
        if (c != null) tabsScroll.post(() -> {
            if (land) ((ScrollView) tabsScroll).smoothScrollTo(0, Math.max(0, c.getTop() - px(40)));
            else ((HorizontalScrollView) tabsScroll).smoothScrollTo(Math.max(0, c.getLeft() - px(40)), 0);
        });
        if (current() != null) lastConsole = current().id;
        render();
        grid.setSelection(0);
        topScreen();
    }

    private void setInstalled(boolean on) {
        installedOnly = on;
        Hub.prefs(this).edit().putBoolean("device.installedOnly", on).apply();
        paintInstalled();
        String was = current() == null ? lastConsole : current().id;
        fillRail();
        tab = 0;
        for (int i = 0; i < ready.size(); i++) if (ready.get(i).id.equals(was)) tab = i;
        renderTabs();
        render();
        grid.setSelection(0);
        topScreen();
    }

    private void paintInstalled() {
        installedTrack.setBackground(box(installedOnly ? ACCENT : 0x33ffffff, installedOnly ? ACCENT : LINE2, 99));
        FrameLayout.LayoutParams kl = (FrameLayout.LayoutParams) installedKnob.getLayoutParams();
        kl.gravity = Gravity.CENTER_VERTICAL | (installedOnly ? Gravity.END : Gravity.START);
        installedKnob.setLayoutParams(kl);
        installedRow.setContentDescription(installedOnly ? "Installed: on, only the games on this device" : "Installed: off, every game Retro Cloud has");
    }

    private RomScan.Console current() {
        return tab < ready.size() ? ready.get(tab) : null;
    }

    private static String nice(File f) {
        String p = f.getAbsolutePath();
        String in = Environment.getExternalStorageDirectory().getAbsolutePath();
        if (p.startsWith(in + "/")) return p.substring(in.length() + 1);
        if (p.startsWith("/storage/")) {
            int s = p.indexOf('/', 9);
            return "SD card: " + (s > 0 ? p.substring(s + 1) : p);
        }
        return p;
    }

    private static String size(long b) {
        if (b >= 1024L * 1024 * 1024) return String.format(Locale.ROOT, "%.1f GB", b / 1073741824.0);
        return Math.max(1, Math.round(b / 1048576.0)) + " MB";
    }

    /** One case on the grid: a library game (maybe already here), or a game only on this device. */
    private static final class Tile {
        JSONObject game;
        File local;
        RomScan.Console console;
        String name;
    }

    private void render() {
        if (grid == null) return;
        List<Tile> out = new ArrayList<>();
        RomScan.Console c = current();
        folderBtn.setVisibility(c != null && c.dest != null ? View.VISIBLE : View.GONE);
        search.setHint(c == null ? "Search (X)" : "Search " + c.shortName + " games (X)");
        if (c == null) {
            empty.setText(installedOnly ? "No games on this device yet. Turn Installed off to see everything Retro Cloud has."
                    : "Retro Cloud has no games yet.");
        } else {
            folderBtn.setText(c.dest == null ? "" : "Saves to " + nice(c.dest) + (c.places.size() > 1 ? " ▾" : ""));
            Map<String, File> here = new HashMap<>();
            for (File f : c.roms) here.put(RomScan.stem(f.getName()), f);
            Set<String> fromNas = new HashSet<>();
            List<JSONObject> games = nas.get(c.id);
            for (JSONObject g : games == null ? new ArrayList<JSONObject>() : games) {
                // one game, however many file types the hub keeps it in: here if any of them is
                Tile t = new Tile();
                JSONArray names = g.optJSONArray("files");
                for (int n = 0; n < (names == null ? 1 : names.length()); n++) {
                    String st = RomScan.stem(names == null ? g.optString("file") : names.optString(n));
                    fromNas.add(st);
                    if (t.local == null) t.local = here.get(st);
                }
                t.game = g;
                t.console = c;
                t.name = g.optString("name");
                out.add(t);
            }
            for (File f : c.roms) {
                if (fromNas.contains(RomScan.stem(f.getName()))) continue;
                Tile t = new Tile();
                t.local = f;
                t.console = c;
                t.name = f.getName().replaceFirst("\\.[^.]+$", "");
                out.add(t);
            }
            List<Tile> keep = new ArrayList<>();
            for (Tile t : out) {
                if (installedOnly && t.local == null) continue;
                if (!query.isEmpty() && !RomScan.norm(t.name).contains(query)
                        && (t.game == null || !RomScan.norm(t.game.optString("file")).contains(query))) continue;
                keep.add(t);
            }
            out = keep;
            out.sort(Comparator.comparing(t -> t.name.toLowerCase(Locale.ROOT)));
            empty.setText(installedOnly ? "No " + c.name + " games on this device yet." : "Retro Cloud has no " + c.name + " games yet.");
        }
        if (!loaded) empty.setText(loading ? "Looking…" : "");
        adapter.set(out);
        empty.setVisibility(out.isEmpty() ? View.VISIBLE : View.GONE);
    }

    /** A game's case: 3 wide by 4 high, whatever width the grid gives it. */
    private static final class Case extends FrameLayout {
        Case(Context c) {
            super(c);
        }

        @Override
        protected void onMeasure(int w, int h) {
            super.onMeasure(w, MeasureSpec.makeMeasureSpec(MeasureSpec.getSize(w) * 4 / 3, MeasureSpec.EXACTLY));
        }
    }

    /** A thin progress bar: a rounded track and how far it's got (a download's, or your achievements' in gold). */
    static final class Bar extends View {
        private final Paint track = new Paint(Paint.ANTI_ALIAS_FLAG), done = new Paint(Paint.ANTI_ALIAS_FLAG);
        private float part;

        Bar(Context c, int color) {
            super(c);
            track.setColor(0x14ffffff);
            done.setColor(color);
        }

        void set(float p) {
            if (p == part) return;
            part = p;
            invalidate();
        }

        @Override
        protected void onDraw(Canvas c) {
            float h = getHeight(), r = h / 2;
            c.drawRoundRect(0, 0, getWidth(), h, r, r, track);
            if (part > 0) c.drawRoundRect(0, 0, Math.max(h, getWidth() * Math.min(1, part)), h, r, r, done);
        }
    }

    private final class Tiles extends BaseAdapter {
        private List<Tile> tiles = new ArrayList<>();

        void set(List<Tile> t) {
            tiles = t;
            notifyDataSetChanged();
        }

        Tile get(int i) {
            return tiles.get(i);
        }

        public int getCount() {
            return tiles.size();
        }

        public Object getItem(int i) {
            return tiles.get(i);
        }

        public long getItemId(int i) {
            return i;
        }

        private final class Holder {
            ImageView cover, blur, badge;
            View placeholder;
            Cart cart;
            GradientDrawable badgeOn, badgeGet;
            TextView name, state, ra;
            Bar bar;
        }

        public View getView(int i, View v, ViewGroup parent) {
            Holder h;
            if (v == null) {
                Context ctx = DeviceActivity.this;
                LinearLayout l = new LinearLayout(ctx);
                l.setOrientation(LinearLayout.VERTICAL);
                l.setClipChildren(false);
                h = new Holder();
                // the case: the cover over a blurred, dimmed copy of itself, or the cartridge; the badge in its corner
                Case art = new Case(ctx);
                art.setBackground(box(PANEL_SOLID, 0, 10));
                art.setForeground(box(Color.TRANSPARENT, 0x12ffffff, 10));
                art.setOutlineProvider(ViewOutlineProvider.BACKGROUND);
                art.setClipToOutline(true);
                art.setElevation(px(6));
                h.blur = new ImageView(ctx);
                h.blur.setScaleType(ImageView.ScaleType.CENTER_CROP);
                h.blur.setScaleX(1.25f);
                h.blur.setScaleY(1.25f);
                art.addView(h.blur, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
                h.cover = new ImageView(ctx);
                h.cover.setScaleType(ImageView.ScaleType.FIT_CENTER);
                h.cover.setPadding(px(6), px(6), px(6), px(6));
                art.addView(h.cover, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
                h.placeholder = new View(ctx);
                h.cart = new Cart(display, body, dp);
                h.placeholder.setBackground(h.cart);
                art.addView(h.placeholder, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
                h.badge = new ImageView(ctx);
                h.badge.setScaleType(ImageView.ScaleType.CENTER);
                h.badgeOn = new GradientDrawable();
                h.badgeOn.setShape(GradientDrawable.OVAL);
                h.badgeOn.setColor(OK);
                h.badgeGet = new GradientDrawable();
                h.badgeGet.setShape(GradientDrawable.OVAL);
                h.badgeGet.setColor(0xd10e0c14);
                FrameLayout.LayoutParams bl = new FrameLayout.LayoutParams(px(20), px(20), Gravity.BOTTOM | Gravity.END);
                bl.setMargins(0, 0, px(5), px(5));
                art.addView(h.badge, bl);
                l.addView(art, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
                h.name = text("", 12, INK, 600);
                h.name.setSingleLine(true);
                h.name.setEllipsize(TextUtils.TruncateAt.END);
                l.addView(h.name, fill(0, 6, 0, 0));
                // what it is here, and on the right how many of its achievements you have ("41/68", gold)
                LinearLayout under = new LinearLayout(ctx);
                under.setGravity(Gravity.CENTER_VERTICAL);
                h.state = text("", 10.5f, MUTED, 400);
                h.state.setSingleLine(true);
                h.state.setEllipsize(TextUtils.TruncateAt.END);
                under.addView(h.state, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
                h.ra = text("", 10.5f, GOLD, 600);
                h.ra.setFontFeatureSettings("tnum");
                h.ra.setSingleLine(true);
                h.ra.setCompoundDrawableTintList(ColorStateList.valueOf(GOLD));
                h.ra.setCompoundDrawablePadding(px(2));
                LinearLayout.LayoutParams ral = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                ral.leftMargin = px(6);
                under.addView(h.ra, ral);
                l.addView(under, fill(0, 1, 0, 0));
                h.bar = new Bar(ctx, ACCENT);
                LinearLayout.LayoutParams barl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, px(3));
                barl.topMargin = px(4);
                l.addView(h.bar, barl);
                l.setTag(h);
                v = l;
            }
            h = (Holder) v.getTag();
            Tile t = tiles.get(i);
            h.name.setText(t.name);
            h.cart.set(t.console.color, t.console.shortName, t.name);
            h.bar.setVisibility(View.GONE);
            h.badge.setVisibility(View.GONE);
            Art.I.show(DeviceActivity.this, h.cover, h.blur, h.placeholder, t.game != null ? Art.key(t.game) : null, t.local);
            trophies(h.ra, t);
            Downloads.Job j = t.game == null ? null : Downloads.I.find(t.game.optString("id"));
            if (j != null && j.state.equals("preparing")) {
                h.bar.setVisibility(View.VISIBLE);
                h.bar.set(0);
                h.state.setText("Making a " + j.making + " copy…");
                h.state.setTextColor(ACCENT2);
            } else if (j != null && j.busy()) {
                h.bar.setVisibility(View.VISIBLE);
                h.bar.set(j.size > 0 ? (float) j.done / j.size : 0);
                h.state.setText(j.state.equals("waiting") ? "Waiting…" : j.state.equals("retrying") ? "Connection dropped · trying again…"
                        : (j.size > 0 ? 100 * j.done / j.size : 0) + "% · " + size(j.done) + " of " + size(j.size));
                h.state.setTextColor(ACCENT2);
            } else if (t.local != null) {
                h.state.setText(t.game == null ? "Only on this device" : "✓ On this device");
                h.state.setTextColor(t.game == null ? MUTED : OK_INK);
                badge(h, true);
            } else if (j != null && j.state.equals("failed")) {
                h.state.setText("Didn't finish · tap to retry");
                h.state.setTextColor(BAD_INK);
                badge(h, false);
            } else {
                h.state.setText("Get · " + size(t.game.optLong("size")) + (t.game.has("convert") ? " · as " + t.game.optString("convert") : ""));
                h.state.setTextColor(MUTED);
                badge(h, false);
            }
            return v;
        }

        /** The game's RetroAchievements count: got / all, gold once you have one, a trophy before it when mastered.
         *  Nothing for a game RetroAchievements doesn't have (or before it's linked). */
        private void trophies(TextView v, Tile t) {
            JSONObject n = Achievements.count(gid(t));
            v.setVisibility(n == null ? View.GONE : View.VISIBLE);
            if (n == null) return;
            int got = n.optInt("got"), all = n.optInt("total");
            boolean mastered = n.optBoolean("mastered") || got >= all;
            v.setText(got + "/" + all);
            v.setTextColor(got > 0 ? GOLD : MUTED);
            v.setCompoundDrawablesRelative(mastered ? smallTrophy() : null, null, null, null);
            v.setContentDescription(mastered ? "Mastered: all " + all + " achievements" : got + " of " + all + " achievements");
        }

        private Drawable trophy;

        private Drawable smallTrophy() {
            if (trophy == null) {
                trophy = getDrawable(R.drawable.ic_trophy).mutate();
                trophy.setBounds(0, 0, px(11), px(11));
            }
            return trophy;
        }

        /** The round badge: a tick on green when it's here, else a download arrow. */
        private void badge(Holder h, boolean here) {
            h.badge.setVisibility(View.VISIBLE);
            h.badge.setBackground(here ? h.badgeOn : h.badgeGet);
            h.badge.setImageResource(here ? R.drawable.ic_check : R.drawable.ic_download);
            h.badge.setImageTintList(ColorStateList.valueOf(here ? BG : ACCENT2));
        }
    }

    // ------------------------------------------------------------------ sheets

    private static final int PLAIN = 0, PRIMARY = 1, DANGER = 2;

    /** A sheet up from the bottom (the phone screens' own): a title, words, then rows or buttons, and Close. A
     *  controller moves through it, A picks and B closes it. */
    private final class Sheet {
        final Dialog d;
        final LinearLayout box;
        LinearLayout actions;
        View first;

        Sheet(String title, String words) {
            d = new Dialog(DeviceActivity.this, android.R.style.Theme_Material_Dialog_NoActionBar) {
                @Override
                public boolean dispatchKeyEvent(KeyEvent e) {
                    int k = e.getKeyCode();
                    boolean down = e.getAction() == KeyEvent.ACTION_DOWN && e.getRepeatCount() == 0;
                    if (k == KeyEvent.KEYCODE_BUTTON_B) {
                        if (down) dismiss();
                        return true;
                    }
                    if (k == KeyEvent.KEYCODE_BUTTON_A) {
                        View f = getCurrentFocus();
                        if (down && f != null) f.performClick();
                        return true;
                    }
                    return super.dispatchKeyEvent(e);
                }
            };
            box = new LinearLayout(DeviceActivity.this);
            box.setOrientation(LinearLayout.VERTICAL);
            box.setPadding(px(16), px(16), px(16), px(24));
            TextView t = new TextView(DeviceActivity.this);
            t.setText(title);
            t.setTypeface(displaySemi);
            t.setTextSize(18);
            t.setTextColor(INK);
            box.addView(t, fill(0, 0, 0, 8));
            if (words != null) words(words);
        }

        void words(String s) {
            TextView w = text(s, 13, SOFT, 400);
            w.setLineSpacing(0, 1.15f);
            box.addView(w, fill(0, 0, 0, 8));
        }

        /** A row (.ph-mi): an optional lead (a console's tag), the words, and a note on the right. Picking it closes
         *  the sheet first. */
        void row(View lead, String words, boolean mono, String note, int noteColor, Runnable go) {
            LinearLayout r = new LinearLayout(DeviceActivity.this);
            r.setGravity(Gravity.CENTER_VERTICAL);
            r.setPadding(px(8), px(11), px(8), px(11));
            r.setBackground(states(ring(RAISE, 11), ring(RAISE, 11), box(RAISE, 0, 11), box(Color.TRANSPARENT, 0, 11), box(Color.TRANSPARENT, 0, 11)));
            r.setFocusable(true);
            r.setClickable(true);
            if (lead != null) r.addView(lead, gap(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, 12));
            TextView w = text(words, mono ? 12.5f : 14, INK, 400);
            if (mono) w.setTypeface(Typeface.MONOSPACE);
            w.setSingleLine(true);
            w.setEllipsize(TextUtils.TruncateAt.MIDDLE);
            r.addView(w, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            if (note != null) {
                TextView n = text(note, 12.5f, noteColor, 400);
                LinearLayout.LayoutParams nl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
                nl.leftMargin = px(12);
                r.addView(n, nl);
            }
            r.setOnClickListener(v -> {
                d.dismiss();
                if (go != null) go.run();
            });
            box.addView(r, fill(0, 0, 0, 0));
            if (first == null) first = r;
        }

        /** A button (.btn sm): a row of them under the words. */
        void action(String label, int kind, Runnable go) {
            if (actions == null) {
                actions = new LinearLayout(DeviceActivity.this);
                box.addView(actions, fill(0, 2, 0, 0));
            }
            TextView b = button(label, kind);
            b.setOnClickListener(v -> {
                d.dismiss();
                if (go != null) go.run();
            });
            actions.addView(b, gap(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, 8));
            if (first == null) first = b;
        }

        /** Shows it, with a full-width button to close it (none when close is null). */
        void show(String close) {
            if (close != null) {
                TextView c = button(close, PLAIN);
                c.setOnClickListener(v -> d.dismiss());
                box.addView(c, fill(0, 10, 0, 0));
                if (first == null) first = c;
            }
            int most = Math.round(getResources().getDisplayMetrics().heightPixels * 0.78f);
            ScrollView sv = new ScrollView(DeviceActivity.this) {
                @Override
                protected void onMeasure(int w, int h) {
                    super.onMeasure(w, MeasureSpec.makeMeasureSpec(most, MeasureSpec.AT_MOST));
                }
            };
            GradientDrawable g = new GradientDrawable();
            float r = px(22);
            g.setCornerRadii(new float[]{r, r, r, r, 0, 0, 0, 0});
            g.setColor(SHEET);
            g.setStroke(Math.max(1, px(1)), LINE2);
            sv.setBackground(g);
            sv.addView(box);
            d.setContentView(sv);
            Window w = d.getWindow();
            if (w != null) {
                w.setBackgroundDrawable(new ColorDrawable(Color.TRANSPARENT));
                w.setGravity(Gravity.BOTTOM);
                w.setLayout(Math.min(getResources().getDisplayMetrics().widthPixels, px(560)), ViewGroup.LayoutParams.WRAP_CONTENT);
                w.addFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND);
                w.setDimAmount(0.55f);
                w.setWindowAnimations(android.R.style.Animation_InputMethod);
            }
            d.show();
            if (pad && first != null) first.requestFocus();
        }
    }

    private TextView button(String label, int kind) {
        TextView b = text(label, 13, kind == PRIMARY ? ACCENT_INK : kind == DANGER ? BAD_INK : INK, 600);
        b.setGravity(Gravity.CENTER);
        b.setMinHeight(px(36));
        b.setPadding(px(14), px(6), px(14), px(6));
        int fillC = kind == PRIMARY ? ACCENT : kind == DANGER ? 0x24ef6b6b : RAISE;
        int edge = kind == PRIMARY ? ACCENT : kind == DANGER ? 0x66ef6b6b : LINE2;
        b.setBackground(states(ring(fillC, 9), ring(fillC, 9), box(kind == PLAIN ? 0x17ffffff : fillC, 0x40ffffff, 9), box(fillC, edge, 9), box(fillC, edge, 9)));
        b.setFocusable(true);
        b.setClickable(true);
        return b;
    }

    /** A console's short name as a tag, in its colour. */
    private TextView tag(String s, int color) {
        TextView t = text(s, 12, color, 600);
        t.setPadding(px(9), px(2), px(9), px(2));
        t.setBackground(box(Color.TRANSPARENT, LINE2, 99));
        return t;
    }

    // ------------------------------------------------------------------ a game opened

    // A game opened (A, or a tap) fills the screen with two tabs: On this device (what the app always showed for a
    // game: where it is, or getting it) and Achievements (its RetroAchievements, when RetroAchievements has it; asked
    // as it opens, and the tab only shows once the hub says so). L / R change tab, B goes back.
    private LinearLayout game;
    private Tile gameTile;
    private TextView tabHere, tabAch, hereWords;
    private LinearLayout hereActs, gameTabs;
    private ScrollView herePane;
    private Achievements.Panel achPanel;
    private ImageView gameBack;
    private int gameTab;
    private boolean achCovered;
    private String hereKind;   // what On this device last showed (here, get, set up, downloading): its button changes with it

    private static String gid(Tile t) {
        String g = t == null || t.game == null ? "" : t.game.optString("gid", "");
        return g.isEmpty() ? null : g;
    }

    private void openGame(Tile t) {
        closeGame();
        gameTile = t;
        achCovered = false;
        LinearLayout d = new LinearLayout(this);
        d.setOrientation(LinearLayout.VERTICAL);
        d.setBackgroundColor(BG);
        d.setClickable(true);   // touches stay on the game, not the cases under it
        // the head: back, the game and its console
        LinearLayout head = new LinearLayout(this);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.setPadding(px(14), px(land ? 6 : 8), px(14), px(land ? 6 : 10));
        gameBack = iconButton(R.drawable.ic_back, "Back");
        gameBack.setOnClickListener(v -> closeGame());
        int ib = px(34);
        head.addView(gameBack, gap(ib, ib, 10));
        LinearLayout tb = new LinearLayout(this);
        tb.setOrientation(LinearLayout.VERTICAL);
        TextView name = new TextView(this);
        name.setText(t.name);
        name.setTextColor(INK);
        name.setTextSize(land ? 16 : 19);
        name.setTypeface(displaySemi);
        name.setSingleLine(true);
        name.setEllipsize(TextUtils.TruncateAt.END);
        tb.addView(name);
        TextView sub = text(t.console.name, 11.5f, MUTED, 400);
        sub.setSingleLine(true);
        tb.addView(sub);
        head.addView(tb, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        d.addView(head, fill(0, 0, 0, 0));
        d.addView(line(), hairline());
        // the tabs, once there are two
        gameTabs = new LinearLayout(this);
        gameTabs.setGravity(Gravity.CENTER_VERTICAL);
        tabHere = pill("On this device");
        tabHere.setOnClickListener(v -> gameTab(0));
        tabAch = pill("Achievements");
        tabAch.setOnClickListener(v -> gameTab(1));
        gameTabs.addView(tabHere, wrap(ViewGroup.LayoutParams.WRAP_CONTENT, 6));
        gameTabs.addView(tabAch, wrap(ViewGroup.LayoutParams.WRAP_CONTENT, 6));
        gameTabs.setVisibility(View.GONE);
        d.addView(gameTabs, fill(14, 10, 14, 0));
        FrameLayout pages = new FrameLayout(this);
        herePane = new ScrollView(this);
        LinearLayout hp = new LinearLayout(this);
        hp.setOrientation(LinearLayout.VERTICAL);
        hp.setPadding(px(14), px(12), px(14), px(16));
        hereWords = text("", 13, SOFT, 400);
        hereWords.setLineSpacing(0, 1.15f);
        hp.addView(hereWords, fill(0, 0, 0, 0));
        hereActs = new LinearLayout(this);
        hp.addView(hereActs, fill(0, 12, 0, 0));
        herePane.addView(hp, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        pages.addView(herePane, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        achPanel = new Achievements.Panel(this);
        achPanel.setPadding(px(14), px(12), px(14), 0);
        achPanel.setVisibility(View.GONE);
        pages.addView(achPanel, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        d.addView(pages, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        game = d;
        frame.addView(d, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        menuBtn.setVisibility(View.GONE);
        hideKeyboard();
        hereKind = null;
        fillHere();
        gameTab(0);
        String g = gid(t);
        if (g != null) achPanel.open(g, t.name, t.console.name, yes -> {
            if (game != d) return;
            achCovered = yes;
            gameTabs.setVisibility(yes ? View.VISIBLE : View.GONE);
            if (!yes && gameTab == 1) gameTab(0);
        });
    }

    /** The opened game's case as the list has it now (a new look makes new cases), when it's still there. */
    private void followGame() {
        Tile t = gameTile;
        for (int i = 0; t != null && i < adapter.getCount(); i++) {
            Tile x = adapter.get(i);
            if (t.game != null ? x.game != null && x.game.optString("id").equals(t.game.optString("id"))
                    : x.game == null && x.local != null && x.local.equals(t.local)) {
                gameTile = x;
                return;
            }
        }
    }

    private void closeGame() {
        if (game == null) return;
        achPanel.close();
        frame.removeView(game);
        game = null;
        gameTile = null;
        menuBtn.setVisibility(View.VISIBLE);
        if (pad) grid.requestFocus();
    }

    private void gameTab(int i) {
        if (game == null) return;
        if (i == 1 && !achCovered) i = 0;
        gameTab = i;
        tabHere.setSelected(i == 0);
        tabAch.setSelected(i == 1);
        herePane.setVisibility(i == 0 ? View.VISIBLE : View.GONE);
        achPanel.setVisibility(i == 1 ? View.VISIBLE : View.GONE);
        if (i == 1) achPanel.reveal();   // the badges, fetched the first time the tab is on show
        if (!pad) return;
        View f = i == 1 ? achPanel.first() : hereActs.getChildCount() > 0 ? hereActs.getChildAt(0) : null;
        (f != null ? f : gameTabs.getVisibility() == View.VISIBLE ? (i == 1 ? tabAch : tabHere) : gameBack).requestFocus();
    }

    /** On this device: what the case says, at more length, and its button (which does what tapping the case did). */
    private void fillHere() {
        Tile t = gameTile;
        if (t == null) return;
        RomScan.Console c = t.console;
        Downloads.Job j = t.game == null ? null : Downloads.I.find(t.game.optString("id"));
        String words, kind;
        if (j != null && j.state.equals("preparing")) {
            kind = "busy";
            words = "Making a " + j.making + " copy…";
        } else if (j != null && j.busy()) {
            kind = "busy";
            words = j.state.equals("waiting") ? "Waiting to download…" : j.state.equals("retrying") ? "Connection dropped · trying again…"
                    : "Downloading · " + (j.size > 0 ? 100 * j.done / j.size : 0) + "% · " + size(j.done) + " of " + size(j.size);
        } else if (t.local != null) {
            kind = "here";
            words = (t.game == null ? "Only on this device, not on the hub." : "✓ On this device.") + "\n\n" + nice(t.local) + "\n" + size(t.local.length());
        } else if (c.dest == null) {
            kind = "setup";
            words = "This device isn't set up for " + c.name + " games yet.";
        } else {
            boolean failed = j != null && j.state.equals("failed");
            kind = failed ? "failed" : "get";
            words = (failed ? "The download didn't finish.\n\n" : "On the hub, not on this device yet.\n\n") + size(t.game.optLong("size"))
                    + (t.game.has("convert") ? " · as " + t.game.optString("convert") : "") + " · downloads to " + nice(c.dest);
        }
        hereWords.setText(words);
        if (kind.equals(hereKind)) return;
        View focus = game == null ? null : game.findFocus();
        boolean had = focus != null && focus.getParent() == hereActs;
        hereKind = kind;
        hereActs.removeAllViews();
        String label = kind.equals("busy") ? "Stop download" : kind.equals("setup") ? "Set up " + c.name : kind.equals("failed") ? "Try again"
                : kind.equals("get") ? "Download" : null;
        if (label == null) {
            if (had) gameBack.requestFocus();
            return;
        }
        TextView b = button(label, kind.equals("busy") ? DANGER : PRIMARY);
        b.setOnClickListener(v -> tapped(gameTile));
        hereActs.addView(b, gap(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, 8));
        if (had) b.requestFocus();
    }

    /** RetroAchievements answered (or what was kept from last time): your points in the head, each case's count. */
    private void achievementsChanged() {
        if (points == null) return;
        JSONObject m = Achievements.me;
        boolean on = Achievements.linked();
        points.setVisibility(on ? View.VISIBLE : View.GONE);
        if (on) {
            points.setText(Achievements.number(m.optLong("points")));
            points.setContentDescription("RetroAchievements: " + m.optLong("points") + " points" + (m.optString("user").isEmpty() ? "" : ", " + m.optString("user"))
                    + ". Tap to sign in your emulators.");
        }
        adapter.notifyDataSetChanged();
    }

    // ------------------------------------------------------------------ doing things

    private void tapped(Tile t) {
        Downloads.Job j = t.game == null ? null : Downloads.I.find(t.game.optString("id"));
        if (j != null && j.busy()) {
            Sheet s = new Sheet(t.name, "Stop downloading it? What's come down so far is kept, so getting it again carries on.");
            s.action("Stop", DANGER, () -> Downloads.I.stop(j));
            s.action("Keep going", PRIMARY, null);
            s.show(null);
            return;
        }
        if (t.local != null) {
            String where = nice(t.local) + "\n" + size(t.local.length());
            new Sheet(t.name, (t.game == null ? "Only on this device, not on the hub.\n\n" : "On this device.\n\n") + where).show("OK");
            return;
        }
        RomScan.Console c = t.console;
        if (c.dest == null) {
            setUp(c);
            return;
        }
        long need = t.game.optLong("size");
        long free = c.dest.getUsableSpace();
        if (need + 64L * 1024 * 1024 > free) {
            new Sheet("Not enough space", t.name + " needs " + size(need) + ", and " + nice(c.dest) + " has " + size(free) + " free.").show("OK");
            return;
        }
        Downloads.I.add(this, t.game, c.dest);
        Toast.makeText(this, "Downloading " + t.name, Toast.LENGTH_SHORT).show();
    }

    /** A console not set up here: make its folder beside the others, then the game list needs pointing at it. */
    private void setUp(RomScan.Console c) {
        File dir = new File(RomScan.romsRoot(consoles), c.shortName);
        Sheet s = new Sheet("Set up " + c.name + "?", "This device isn't set up for " + c.name + " games yet. Makes the folder " + nice(dir) + " for " + c.name + " games, so you can download them here.\n\n"
                + "Your game list needs telling about it too (in Daijishō: add the " + c.name + " platform and give it this folder).");
        s.action("Make folder", PRIMARY, () -> {
            if (!dir.isDirectory() && !dir.mkdirs()) {
                Toast.makeText(this, "Couldn't make " + nice(dir), Toast.LENGTH_LONG).show();
                return;
            }
            Hub.prefs(this).edit().putString("dest." + c.id, dir.getAbsolutePath()).apply();
            load();
        });
        s.show("Cancel");
    }

    /** Where this console's downloads go: every folder found for it, the one in use ticked. */
    private PopupWindow menuPop;

    /** The round button's column, as the app's other round buttons have: the settings that don't need to be on
     *  screen all the time (what to show, where downloads go, the game list, look again, setting up), up the
     *  right-hand side over a dark layer. A tap outside it, B, or the button again closes it; Start opens it too. */
    private void menu() {
        if (menuPop != null && menuPop.isShowing()) { menuPop.dismiss(); return; }
        RomScan.Console c = current();
        FrameLayout layer = new FrameLayout(this);
        layer.setBackgroundColor(0x99050409);
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setGravity(Gravity.END);
        java.util.List<View> rows = new java.util.ArrayList<>();
        if (c != null && c.dest != null) rows.add(menuRow(c.name + " downloads: " + nice(c.dest), "↓", false, this::chooseFolder));
        if (gameListIntent() != null) rows.add(menuRow("Open the game list", "▶", false, this::openGameList));
        rows.add(menuRow("Look for games again", "⟳", false, () -> { if (!loading && hasAccess() && Hub.key(this) != null) load(); }));
        rows.add(menuRow("Sign in my emulators", "★", false, this::openEmulatorLogin));
        rows.add(menuRow("Set up this device", "⚙", false, () -> startActivity(new Intent(this, SetupActivity.class))));
        for (int i = 0; i < rows.size(); i++) {
            View r = rows.get(i);
            col.addView(r, fill(0, i == 0 ? 0 : 8, 0, 0));
            r.setAlpha(0f);   // each one slides up, quickly, the nearest the button first
            r.setTranslationY(px(10));
            r.animate().alpha(1f).translationY(0f).setStartDelay((rows.size() - 1 - i) * 12L).setDuration(110).start();
        }
        FrameLayout.LayoutParams cl = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM | Gravity.END);
        cl.setMargins(px(16), px(16), px(18), px(18 + 48 + 12));
        layer.addView(col, cl);
        layer.setOnClickListener(v -> menuPop.dismiss());
        menuPop = new PopupWindow(layer, ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT, true);
        menuPop.setAnimationStyle(0);
        menuPop.setOnDismissListener(() -> { menuBtn.setText("•••"); menuBtn.animate().rotation(0f).setDuration(120).start(); });
        menuBtn.setText("×");
        menuBtn.animate().rotation(90f).setDuration(120).start();
        menuPop.showAtLocation(root, Gravity.NO_GRAVITY, 0, 0);
        if (pad) rows.get(0).requestFocus();
    }

    /** One of the column's rows: its words on a plate, and a round icon by the button's side. */
    private View menuRow(String words, String icon, boolean on, Runnable go) {
        LinearLayout r = new LinearLayout(this);
        r.setGravity(Gravity.CENTER_VERTICAL | Gravity.END);
        TextView w = text(words, 14, INK, 600);
        w.setSingleLine(true);
        w.setEllipsize(TextUtils.TruncateAt.MIDDLE);
        w.setMaxWidth(px(320));
        w.setPadding(px(11), px(7), px(11), px(7));
        w.setBackground(box(PANEL_SOLID, on ? ACCENT2 : LINE2, 10));
        TextView i = text(icon, 17, on ? ACCENT2 : SOFT, 600);
        i.setGravity(Gravity.CENTER);
        GradientDrawable o = new GradientDrawable();
        o.setShape(GradientDrawable.OVAL);
        o.setColor(0xff221f2e);
        o.setStroke(Math.max(1, px(1)), on ? ACCENT2 : LINE2);
        i.setBackground(o);
        r.addView(w, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        LinearLayout.LayoutParams il = new LinearLayout.LayoutParams(px(40), px(40));
        il.leftMargin = px(10);
        r.addView(i, il);
        r.setFocusable(true);
        r.setClickable(true);
        r.setOnFocusChangeListener((v, has) -> w.setBackground(box(has ? 0xff2a2340 : PANEL_SOLID, has || on ? ACCENT2 : LINE2, 10)));
        r.setOnClickListener(v -> { menuPop.dismiss(); go.run(); });
        r.setOnKeyListener((v, k, e) -> {   // the controller: A picks, B closes
            if (e.getAction() != KeyEvent.ACTION_DOWN) return k == KeyEvent.KEYCODE_BUTTON_A || k == KeyEvent.KEYCODE_BUTTON_B;
            if (k == KeyEvent.KEYCODE_BUTTON_A) { v.performClick(); return true; }
            if (k == KeyEvent.KEYCODE_BUTTON_B) { menuPop.dismiss(); return true; }
            return false;
        });
        return r;
    }

    /** Sign in my emulators: every emulator here signed in to RetroAchievements with one login. */
    void openEmulatorLogin() {
        startActivity(new Intent(this, EmulatorLoginActivity.class));
    }

    /** On a dual-screen console's bottom screen: the top screen shows the game picked here (its cover and details,
     *  and whether it's on this device), or This device itself for a game only here. */
    private void pick(Tile t) {
        if (t == null || DuoBus.ownBottom() != this) return;
        String gid = t.game == null ? "" : t.game.optString("gid", "");
        if (gid.isEmpty()) { topScreen(); return; }
        DuoBus.toTop("{\"t\":\"game\",\"from\":\"device\",\"here\":" + (t.local != null) + ",\"gid\":" + JSONObject.quote(gid) + "}");
        // and its achievements fill the top screen, once the cursor has stopped on it for a moment (none: the page above)
        main.removeCallbacks(topAch);
        topPick = t;
        main.postDelayed(topAch, 200);
    }

    private Tile topPick;
    private final Runnable topAch = () -> {
        Tile t = topPick;
        if (t != null && DuoBus.ownBottom() == this) DuoBus.topAchievements(gid(t), t.name, t.console.name);
    };

    /** On a dual-screen console: This device on the top screen (what's set up and here, the space left, downloads). */
    private void topScreen() {
        if (DuoBus.ownBottom() != this) return;
        main.removeCallbacks(topAch);
        topPick = null;
        DuoBus.topAchievements(null, null, null);
        try {
            JSONObject m = new JSONObject().put("t", "device");
            String name = Settings.Global.getString(getContentResolver(), Settings.Global.DEVICE_NAME);
            m.put("name", name == null || name.isEmpty() ? Build.MODEL : name);
            JSONArray cs = new JSONArray();
            int games = 0;
            File where = null;
            for (RomScan.Console c : consoles) {
                games += c.roms.size();
                if (c.places.isEmpty()) continue;
                if (where == null) where = c.dest;
                cs.put(new JSONObject().put("id", c.id).put("short", c.shortName).put("name", c.name)
                        .put("color", String.format(Locale.ROOT, "#%06x", c.color & 0xffffff)).put("here", c.roms.size()));
            }
            m.put("consoles", cs).put("games", games).put("installed", installedOnly).put("loaded", loaded);
            if (current() != null) m.put("on", current().id);
            if (where != null) m.put("free", size(where.getUsableSpace()));
            m.put("downloading", Downloads.I.active());
            DuoBus.toTop(m.toString());
        } catch (Exception ignored) { /* nothing to show */ }
    }

    @Override
    protected void onStart() {
        super.onStart();
        DuoBus.ownScreen(this, true);
        topScreen();
    }

    @Override
    protected void onStop() {
        main.removeCallbacks(topAch);
        DuoBus.ownScreen(this, false);
        super.onStop();
    }

    private void chooseFolder() {
        RomScan.Console c = current();
        if (c == null || c.dest == null) return;
        Sheet s = new Sheet("Download " + c.name + " games to", c.places.size() < 2 ? c.dest.getAbsolutePath() : null);
        for (File f : c.places) {
            s.row(null, nice(f), true, f.equals(c.dest) ? "✓" : null, OK_INK, () -> {
                c.dest = f;
                Hub.prefs(this).edit().putString("dest." + c.id, c.dest.getAbsolutePath()).apply();
                render();
            });
        }
        s.show("Close");
    }

    private Intent gameListIntent() {
        PackageManager pm = getPackageManager();
        for (String p : GAME_LISTS) {
            Intent i = pm.getLaunchIntentForPackage(p);
            if (i != null) return i;
        }
        return null;
    }

    private void updateGameListButton() {
        gameListBtn.setVisibility(gameListIntent() == null ? View.GONE : View.VISIBLE);
    }

    private void openGameList() {
        Intent i = gameListIntent();
        if (i != null) startActivity(i);
    }

    /** Downloads moved on: the cases show it; finished games join the console's list, and the reminder shows. */
    @Override
    public void changed() {
        if (grid == null) return;
        boolean counts = false;
        for (Downloads.Job j : Downloads.I.finished()) {
            if (!applied.add(j)) continue;
            File f = new File(j.folder, j.game.optString("file"));
            for (RomScan.Console c : consoles) {
                if (c.id.equals(j.system) && f.isFile() && !c.roms.contains(f)) {
                    c.roms.add(f);
                    counts = true;
                }
            }
        }
        if (counts) {
            renderTabs();
            render();
            updateStatus();
            followGame();   // an opened game that has just come down: its case now has the file
        } else {
            adapter.notifyDataSetChanged();
        }
        fillHere();
        int active = Downloads.I.active();
        int done = Downloads.I.finished().size();
        if (active > 0) getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (active == 0 && done > 0) {
            noticeText.setText((done == 1 ? "1 new game is" : done + " new games are") + " on this device. Your game list shows "
                    + (done == 1 ? "it" : "them") + " once it looks again: in Daijishō, open the console and tap Sync.");
            noticePanel.setVisibility(View.VISIBLE);
        } else {
            noticePanel.setVisibility(View.GONE);
        }
    }

    private void hideKeyboard() {
        InputMethodManager im = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
        im.hideSoftInputFromWindow(search.getWindowToken(), 0);
    }

    // ------------------------------------------------------------------ controller

    private void padMode(boolean on) {
        if (pad == on) return;
        pad = on;
    }

    @Override
    public boolean dispatchTouchEvent(MotionEvent e) {
        padMode(false);
        return super.dispatchTouchEvent(e);
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        // a dual-screen console: L3 / R3 move the controller to the top screen and back; while it's there, its buttons
        // are the top screen's
        if (DuoBus.ownBottom() == this) {
            int b = DuoScreen.button(e.getKeyCode());
            boolean pad = (e.getSource() & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                    || (e.getSource() & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK;
            if (pad && (b == 10 || b == 11 || DuoBus.onTop() && b >= 0)) {
                if (e.getAction() == KeyEvent.ACTION_DOWN && (e.getRepeatCount() == 0 || b >= 12)) DuoBus.press(b);
                return true;
            }
        }
        int src = e.getSource();
        boolean fromPad = (src & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                || (src & InputDevice.SOURCE_DPAD) == InputDevice.SOURCE_DPAD || (src & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK;
        if (fromPad) padMode(true);
        int k = e.getKeyCode();
        boolean down = e.getAction() == KeyEvent.ACTION_DOWN;
        View f = getCurrentFocus();
        if (fromPad && f == null && down && (k >= KeyEvent.KEYCODE_DPAD_UP && k <= KeyEvent.KEYCODE_DPAD_RIGHT)) {
            if (game != null) gameTab(gameTab);   // its first stop
            else grid.requestFocus();
            return true;
        }
        if (game != null) return gameKey(e, k, down, f);
        switch (k) {
            case KeyEvent.KEYCODE_BUTTON_L1:
            case KeyEvent.KEYCODE_BUTTON_L2:
                if (down && e.getRepeatCount() == 0) selectTab(tab - 1);
                return true;
            case KeyEvent.KEYCODE_BUTTON_R1:
            case KeyEvent.KEYCODE_BUTTON_R2:
                if (down && e.getRepeatCount() == 0) selectTab(tab + 1);
                return true;
            case KeyEvent.KEYCODE_BUTTON_Y:
                if (down && e.getRepeatCount() == 0) setInstalled(!installedOnly);
                return true;
            case KeyEvent.KEYCODE_BUTTON_START:
                if (down && e.getRepeatCount() == 0) menu();
                return true;
            case KeyEvent.KEYCODE_BUTTON_X:
                if (down && e.getRepeatCount() == 0) {
                    search.requestFocus();
                    ((InputMethodManager) getSystemService(INPUT_METHOD_SERVICE)).showSoftInput(search, 0);
                }
                return true;
            case KeyEvent.KEYCODE_BUTTON_B:
                if (!down) return true;
                if (f == search && search.length() > 0) search.setText("");
                else if (f == search) grid.requestFocus();
                else finish();
                return true;
            case KeyEvent.KEYCODE_BUTTON_A:
                if (!down || e.getRepeatCount() > 0) return true;
                if (f == grid) {
                    int pos = grid.getSelectedItemPosition();
                    if (pos >= 0) grid.performItemClick(grid.getSelectedView(), pos, pos);
                } else if (f == search) {
                    ((InputMethodManager) getSystemService(INPUT_METHOD_SERVICE)).showSoftInput(search, 0);
                } else if (f != null) {
                    f.performClick();
                }
                return true;
            default:
                return super.dispatchKeyEvent(e);
        }
    }

    /** A game open: L / R change tab, B goes back to the cases, A presses what's ringed, Y puts the achievements in
     *  their next order, X the missable ones not got first; the D-pad moves as anywhere. */
    private boolean gameKey(KeyEvent e, int k, boolean down, View f) {
        boolean once = down && e.getRepeatCount() == 0;
        switch (k) {
            case KeyEvent.KEYCODE_BUTTON_L1:
            case KeyEvent.KEYCODE_BUTTON_L2:
            case KeyEvent.KEYCODE_BUTTON_R1:
            case KeyEvent.KEYCODE_BUTTON_R2:
                if (once) gameTab(gameTab == 0 ? 1 : 0);   // two tabs: either way is the other one
                return true;
            case KeyEvent.KEYCODE_BUTTON_B:
                if (once) closeGame();
                return true;
            case KeyEvent.KEYCODE_BUTTON_A:
                if (once && f != null) f.performClick();
                return true;
            case KeyEvent.KEYCODE_BUTTON_Y:
                if (once && gameTab == 1) achPanel.cycle(1);   // the achievements' next order
                return true;
            case KeyEvent.KEYCODE_BUTTON_X:
                if (once && gameTab == 1) achPanel.missableFirst();   // the missable ones not got, first
                return true;
            case KeyEvent.KEYCODE_BUTTON_START:
                return true;
            default:
                return super.dispatchKeyEvent(e);
        }
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() {
        if (game != null) closeGame();   // back from a game is to the cases
        else super.onBackPressed();
    }
}

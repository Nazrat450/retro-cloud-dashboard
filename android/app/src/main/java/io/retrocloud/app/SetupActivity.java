package io.retrocloud.app;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.storage.StorageManager;
import android.os.storage.StorageVolume;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Set up this device: one Retro Cloud folder (Games and Saves, a folder per console inside each), Syncthing-Fork
 * told about Retro Cloud and every folder at its exact place (never Auto Accept), the device added to the signed-in
 * person's account with no code to type, then a checklist that opens each emulator, shows the one setting to change,
 * and ticks the console off once a save lands in its folder. What it finds goes to the device's page on the dashboard.
 */
public class SetupActivity extends Activity {
    private static final int BG = 0xff13111a, PANEL = 0xff1c1926, PANEL2 = 0xff221f2e, INK = 0xffece8f6, MUTED = 0xff9a93ad,
            LINE = 0xff2f2a3d, ACCENT = 0xff9b7be0, ACCENT_INK = 0xff120f19, OK = 0xff3cc47a, BAD = 0xffef6b6b, WAIT = 0xffe0b44b;
    /** What a save file looks like when it turns up next to a game instead of in Saves. */
    private static final Set<String> SAVE_EXTS = new HashSet<>(Arrays.asList("sav", "srm", "dsv", "rtc", "mcd", "mcr", "mc", "ps2", "eep",
            "sra", "fla", "mpk", "gci"));
    private static final String[] KINDS = {"phone", "duo", "tablet"};
    private static final String[] KIND_NAMES = {"Phone", "Retroid / handheld", "Tablet"};

    private final ExecutorService bg = Executors.newSingleThreadExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());
    private float dp;
    private SharedPreferences prefs;
    private LinearLayout list;
    private TextView rootText, syncText, doneText;
    private EditText keyBox, nameBox;
    private String kind;
    private File chosenRoot;
    private final List<TextView> kindChips = new ArrayList<>();
    private LinearLayout checklist;
    private long lastReport;
    private TextView finishBtn, finishedText, installText, syncInstall;
    private List<File> pendingCores;   // downloaded, waiting for the overlay switch
    private String pendingPkg;
    private Intent pendingThen;        // Set up my emulators goes on with the others after RetroArch
    private boolean pendingGuide;      // Set up my emulators, waiting for the overlay switch
    private TextView raText, guideText;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        dp = getResources().getDisplayMetrics().density;
        prefs = Hub.prefs(this);
        takeKey(getIntent());
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        String r = prefs.getString("setup.root", null);
        chosenRoot = r != null ? new File(r) : new File(Environment.getExternalStorageDirectory(), "Retro Cloud");
        kind = prefs.getString("setup.kind", guessKind());
        setContentView(build());
    }

    /** Opened from the dashboard: it hands over a key for the signed-in person, as for This device. */
    private void takeKey(Intent intent) {
        String k = intent == null ? null : intent.getStringExtra("key");
        if (k != null && k.startsWith("rca_")) Hub.setKey(this, k);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        takeKey(intent);
    }

    @Override
    protected void onStart() {
        super.onStart();
        DuoBus.ownScreen(this, true);
    }

    @Override
    protected void onStop() {
        DuoBus.ownScreen(this, false);
        super.onStop();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (pendingCores != null && android.provider.Settings.canDrawOverlays(this)) {
            List<File> c = pendingCores;
            pendingCores = null;
            handOver(c, pendingPkg, pendingThen);
        }
        if (pendingGuide && android.provider.Settings.canDrawOverlays(this)) {
            pendingGuide = false;
            setUpEmulators();
        }
        if (raText != null) raText.setText(prefs.getString("setup.ra", ""));
        AppInstaller.resume(this, this::installing);   // back from Android's Install question (or its "allow" switch)
        if (syncInstall != null) showSyncthing();
        showGuide();
        if (plan() != null) {
            // Back from an emulator: did a save land? Once every console has one there's nothing left to look for, so
            // it stops looking (Check again still does), and only asks the hub for a changed plan once a day.
            boolean done = prefs.getBoolean("setup.allSaved", false) || prefs.getBoolean("setup.finished", false);
            if (!done) recheck();
            if (!done || System.currentTimeMillis() - prefs.getLong("setup.planAt", 0) > 24 * 3600_000L) refreshPlan();
        }
    }

    /** The checklist comes from the hub, so a change there (a new emulator, a new step) reaches devices already set up. */
    private void refreshPlan() {
        bg.execute(() -> {
            try {
                String me = prefs.getString("setup.device", null);
                if (me == null) me = new Syncthing(prefs.getString("setup.stkey", "")).myId();
                JSONObject fresh = Hub.get(this, "/api/device/setup?device=" + Hub.enc(me));
                prefs.edit().putLong("setup.planAt", System.currentTimeMillis()).apply();
                if (!fresh.toString().equals(prefs.getString("setup.plan", ""))) {
                    prefs.edit().putString("setup.plan", fresh.toString()).putString("setup.device", me).apply();
                    main.post(() -> renderChecklist(null));
                    recheck();
                }
            } catch (Exception ignored) {
                // offline: the plan from last time stands
            }
        });
    }

    private String guessKind() {
        String m = (Build.MANUFACTURER + " " + Build.MODEL).toLowerCase(Locale.ROOT);
        if (m.contains("retroid") || m.contains("ayn") || m.contains("anbernic") || m.contains("odin")) return "duo";
        return getResources().getConfiguration().smallestScreenWidthDp >= 600 ? "tablet" : "phone";
    }

    private JSONObject plan() {
        try {
            String p = prefs.getString("setup.plan", null);
            return p == null ? null : new JSONObject(p);
        } catch (JSONException e) {
            return null;
        }
    }

    // ------------------------------------------------------------------ looks (the same as This device)

    private int px(float v) {
        return Math.round(v * dp);
    }

    private GradientDrawable box(int fill, int stroke, float radius) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(fill);
        g.setCornerRadius(px(radius));
        if (stroke != 0) g.setStroke(px(3), stroke);
        return g;
    }

    private Drawable chipBg() {
        StateListDrawable s = new StateListDrawable();
        s.addState(new int[]{android.R.attr.state_focused, android.R.attr.state_selected}, box(ACCENT, INK, 22));
        s.addState(new int[]{android.R.attr.state_focused}, box(PANEL2, ACCENT, 22));
        s.addState(new int[]{android.R.attr.state_pressed}, box(LINE, 0, 22));
        s.addState(new int[]{android.R.attr.state_selected}, box(ACCENT, 0, 22));
        s.addState(new int[]{}, box(PANEL2, 0, 22));
        return s;
    }

    private TextView chip(String text, View.OnClickListener go) {
        TextView t = new TextView(this);
        t.setText(text);
        t.setTextSize(14);
        t.setTypeface(Typeface.DEFAULT_BOLD);
        t.setTextColor(new ColorStateList(new int[][]{{android.R.attr.state_selected}, {}}, new int[]{ACCENT_INK, INK}));
        t.setGravity(Gravity.CENTER);
        t.setMinHeight(px(44));
        t.setPadding(px(14), px(6), px(14), px(6));
        t.setBackground(chipBg());
        t.setFocusable(true);
        t.setClickable(true);
        t.setOnClickListener(go);
        return t;
    }

    private TextView text(String s, float size, int color) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(size);
        t.setTextColor(color);
        t.setLineSpacing(0, 1.15f);
        return t;
    }

    private LinearLayout row() {
        LinearLayout r = new LinearLayout(this);
        r.setGravity(Gravity.CENTER_VERTICAL);
        return r;
    }

    private LinearLayout.LayoutParams wrap(float right) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.rightMargin = px(right);
        lp.topMargin = px(8);
        return lp;
    }

    /** One numbered step: a card with a title, what it does, then its own controls. */
    private LinearLayout card(int n, String title, String what) {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setBackground(box(PANEL, 0, 14));
        c.setPadding(px(16), px(14), px(16), px(14));
        TextView t = text(n + "  " + title, 17, INK);
        t.setTypeface(Typeface.DEFAULT_BOLD);
        c.addView(t);
        if (what != null) {
            TextView w = text(what, 14, MUTED);
            w.setPadding(0, px(4), 0, 0);
            c.addView(w);
        }
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(px(12), px(6), px(12), px(8));
        list.addView(c, lp);
        return c;
    }

    private EditText input(String hint, String value) {
        EditText e = new EditText(this);
        e.setHint(hint);
        e.setText(value);
        e.setSingleLine(true);
        e.setTextColor(INK);
        e.setHintTextColor(MUTED);
        e.setTextSize(15);
        e.setBackground(box(PANEL2, 0, 10));
        e.setPadding(px(12), px(10), px(12), px(10));
        return e;
    }

    private View build() {
        ScrollView sv = new ScrollView(this);
        sv.setBackgroundColor(BG);
        sv.setFillViewport(true);
        sv.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets i = insets.getInsets(android.view.WindowInsets.Type.systemBars() | android.view.WindowInsets.Type.displayCutout());
                v.setPadding(i.left, i.top, i.right, i.bottom);
            }
            return insets;
        });
        list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        list.setPadding(0, px(8), 0, px(24));
        sv.addView(list);

        LinearLayout head = row();
        head.setPadding(px(10), px(4), px(10), px(4));
        head.addView(chip("‹", v -> finish()), wrap(10));
        TextView title = text("Set up this device", 20, INK);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        head.addView(title);
        list.addView(head);
        list.addView(padded(text("Saves sync when every emulator saves into Retro Cloud's own folders. This sets those up, connects "
                + "Syncthing, adds this device to your account, and checks each console.", 14, MUTED)));

        // 1. where Retro Cloud lives
        LinearLayout c1 = card(1, "Where Retro Cloud lives", "Internal storage is best. An SD card works too, but Android can stop some apps writing to it.");
        rootText = text("", 14, INK);
        rootText.setPadding(0, px(8), 0, 0);
        c1.addView(rootText);
        LinearLayout places = row();
        for (Map.Entry<String, File> v : volumes().entrySet()) {
            File at = new File(v.getValue(), "Retro Cloud");
            TextView c = chip(v.getKey(), x -> { chosenRoot = at; showRoot(); });
            c.setTag(at);   // shows as chosen when it's the Retro Cloud folder (showRoot)
            placeChips.add(c);
            places.addView(c, wrap(8));
        }
        c1.addView(places);
        showRoot();

        // 2. Syncthing-Fork
        LinearLayout c2 = card(2, "Connect Syncthing", null);
        syncText = text("", 14, MUTED);
        c2.addView(syncText);
        String known = prefs.getString("setup.stkey", null);
        if (known == null) known = Syncthing.keyFromExport();
        keyBox = input("Syncthing-Fork's API key", known == null ? "" : known);
        keyBox.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        LinearLayout.LayoutParams kl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        kl.topMargin = px(10);
        c2.addView(keyBox, kl);
        LinearLayout keys = row();
        keys.addView(chip("Paste", v -> paste()), wrap(8));
        keys.addView(chip("Open Syncthing-Fork", v -> openSyncthing()), wrap(8));
        c2.addView(keys);
        syncInstall = chip("Install Syncthing-Fork", v -> install(java.util.Collections.singletonList(new AppInstaller.Job("Syncthing-Fork",
                "syncthing-fork.apk", Arrays.asList("com.github.catfriend1.syncthingandroid", "com.github.catfriend1.syncthingfork",
                "com.nutomic.syncthingandroid")))));
        syncInstall.setSelected(true);
        c2.addView(syncInstall, wrap(0));
        showSyncthing();

        // 3. this device on the account
        LinearLayout c3 = card(3, "Add it to Retro Cloud", "Uses the account you're signed in with, so there's no code to type.");
        nameBox = input("Its name", prefs.getString("setup.name", Build.MODEL));
        c3.addView(nameBox, kl);
        LinearLayout kinds = row();
        for (int i = 0; i < KINDS.length; i++) {
            String k = KINDS[i];
            TextView t = chip(KIND_NAMES[i], v -> { kind = k; showKind(); });
            kindChips.add(t);
            kinds.addView(t, wrap(8));
        }
        c3.addView(kinds);
        showKind();
        TextView go = chip("Set it up", v -> setUp());
        go.setSelected(true);
        c3.addView(go, wrap(0));
        doneText = text("", 14, MUTED);
        doneText.setPadding(0, px(8), 0, 0);
        c3.addView(doneText);

        // 4. each emulator
        LinearLayout c4 = card(4, "Point each emulator at its folder", "Android won't let one app change another's settings, so this is the one hands-on part: "
                + "open each emulator, change the setting shown, then save once in any game. Its consoles tick off when the save lands.");
        checklist = new LinearLayout(this);
        checklist.setOrientation(LinearLayout.VERTICAL);
        c4.addView(checklist);
        TextView again = chip("Check again", v -> recheck(true));
        c4.addView(again, wrap(0));
        // Not everyone wants every emulator: saying it's finished stops all checking (Check again still looks once)
        finishBtn = chip("", v -> {
            prefs.edit().putBoolean("setup.finished", !prefs.getBoolean("setup.finished", false)).apply();
            showFinished();
            recheck(true);   // tells the dashboard
        });
        c4.addView(finishBtn, wrap(8));
        finishedText = text("", 14, MUTED);
        finishedText.setPadding(0, px(6), 0, 0);
        c4.addView(finishedText);
        showFinished();

        // 5. the game list
        card(5, "Point your game list at the games", "In Daijishō, ES-DE or the Retroid Launcher, give each console the folder "
                + "Retro Cloud/Games/<console> (for example Retro Cloud/Games/GBA). That only changes which games show: "
                + "saves are already handled above. Games you download in This device go there too.");

        if (plan() != null) {
            doneText.setText("Set up. Run it again any time: nothing is added twice.");
            renderChecklist(null);
        }
        return sv;
    }

    private View padded(View v) {
        v.setPadding(px(16), px(2), px(16), px(8));
        return v;
    }

    private Map<String, File> volumes() {
        Map<String, File> out = new LinkedHashMap<>();
        out.put("Internal storage", Environment.getExternalStorageDirectory());
        if (Build.VERSION.SDK_INT >= 30) {
            StorageManager sm = (StorageManager) getSystemService(Context.STORAGE_SERVICE);
            for (StorageVolume v : sm.getStorageVolumes()) {
                File d = v.getDirectory();
                if (d == null || v.isPrimary() || !Environment.MEDIA_MOUNTED.equals(v.getState())) continue;
                out.put(v.isRemovable() ? "SD card" : v.getDescription(this), d);
            }
        }
        return out;
    }

    private final List<TextView> placeChips = new ArrayList<>();

    private void showRoot() {
        rootText.setText("Retro Cloud folder: " + chosenRoot.getAbsolutePath());
        for (TextView c : placeChips) c.setSelected(chosenRoot.equals(c.getTag()));
    }

    private void showKind() {
        for (int i = 0; i < KINDS.length; i++) kindChips.get(i).setSelected(KINDS[i].equals(kind));
    }

    private void showSyncthing() {
        String pkg = Syncthing.installed(this);
        if (syncInstall != null) syncInstall.setVisibility(pkg == null ? View.VISIBLE : View.GONE);
        if (pkg == null) {
            syncText.setText("Syncthing-Fork isn't installed: tap Install Syncthing-Fork (Android asks you to OK it), open it once, then come back.");
            syncText.setTextColor(BAD);
            return;
        }
        String older = pkg.endsWith("syncthingandroid") ? " This is the older Play Store copy: it works, but the GitHub / F-Droid one is kept more up to date." : "";
        syncText.setText("Syncthing-Fork " + Syncthing.version(this, pkg) + " is installed." + older + " In it: Settings → Syncthing Options → "
                + "Syncthing API Key (tap it to copy), then Paste here.");
        syncText.setTextColor(MUTED);
    }

    private void paste() {
        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        ClipData d = cm.getPrimaryClip();
        if (d != null && d.getItemCount() > 0 && d.getItemAt(0).getText() != null) keyBox.setText(d.getItemAt(0).getText().toString().trim());
    }

    private void openSyncthing() {
        String pkg = Syncthing.installed(this);
        Intent i = pkg == null ? null : getPackageManager().getLaunchIntentForPackage(pkg);
        if (i != null) startActivity(i);
        else startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("https://github.com/Catfriend1/syncthing-android/releases/latest")));
    }

    // ------------------------------------------------------------------ the setup itself

    private void say(String s, int color) {
        main.post(() -> {
            doneText.setText(s);
            doneText.setTextColor(color);
        });
    }

    private void setUp() {
        if (Build.VERSION.SDK_INT >= 30 && !Environment.isExternalStorageManager()) {
            Toast.makeText(this, "Turn on All files access for Retro Cloud, then come back and tap Set it up again", Toast.LENGTH_LONG).show();
            try {
                startActivity(new Intent(android.provider.Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:" + getPackageName())));
            } catch (Exception e) {
                startActivity(new Intent(android.provider.Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION));
            }
            return;
        }
        String key = keyBox.getText().toString().trim();
        String name = nameBox.getText().toString().trim();
        if (key.length() < 16) {
            Toast.makeText(this, "Paste Syncthing-Fork's API key first", Toast.LENGTH_LONG).show();
            return;
        }
        if (name.isEmpty()) name = Build.MODEL;
        File root = chosenRoot;
        String devName = name;
        say("Setting up…", MUTED);
        bg.execute(() -> {
            try {
                if (!root.isDirectory() && !root.mkdirs()) throw new java.io.IOException("Couldn't make " + root + ": is All files access on for Retro Cloud?");
                Syncthing st = new Syncthing(key);
                String me = st.myId();
                prefs.edit().putString("setup.stkey", key).putString("setup.root", root.getAbsolutePath()).putString("setup.name", devName)
                        .putString("setup.kind", kind).apply();
                say("Adding it to your account…", MUTED);
                JSONObject plan = Hub.post(this, "/api/device/register", new JSONObject().put("deviceID", me).put("name", devName)
                        .put("type", kind).put("root", root.getAbsolutePath()));
                String hub = plan.getString("hub");
                st.addHub(hub, plan.optString("hubName", "Retro Cloud"));
                List<String> notes = new ArrayList<>();
                JSONObject games = plan.getJSONObject("games");
                File gamesDir = new File(root, games.optString("path", "Games"));
                JSONObject consoles = games.optJSONObject("consoles");
                SharedPreferences.Editor dest = prefs.edit();
                for (Iterator<String> it = consoles == null ? null : consoles.keys(); it != null && it.hasNext(); ) {
                    String sid = it.next();
                    File d = new File(gamesDir, consoles.getString(sid));
                    if (d.isDirectory() || d.mkdirs()) dest.putString("dest." + sid, d.getAbsolutePath());   // This device downloads there
                }
                dest.apply();
                if (!games.optString("id").isEmpty()) {
                    String r = st.addFolder(games.getString("id"), games.optString("label", "Retro Cloud ROMs"), gamesDir, hub);
                    if (r.startsWith("already")) notes.add("Games: " + r);
                }
                JSONArray folders = plan.getJSONArray("folders");
                int added = 0;
                for (int i = 0; i < folders.length(); i++) {
                    JSONObject f = folders.getJSONObject(i);
                    say("Adding " + f.optString("name") + "…", MUTED);
                    String r = st.addFolder(f.getString("id"), f.optString("label"), place(root, f.getString("path")), hub, f.optJSONArray("ignore"));
                    if (r.startsWith("already")) notes.add(f.optString("name") + ": " + r);
                    else added++;
                }
                prefs.edit().putString("setup.plan", plan.toString()).putString("setup.device", me).putLong("setup.at", System.currentTimeMillis() / 1000).apply();
                String version = st.syncthingVersion();
                prefs.edit().putString("setup.stversion", version).apply();
                StringBuilder msg = new StringBuilder("Done: " + added + " save folders and the Games folder are in Syncthing at "
                        + root.getAbsolutePath() + ". Now step 4.");
                for (String n : notes) msg.append("\n").append(n);
                say(msg.toString(), OK);
                main.post(() -> renderChecklist(null));
                main.post(this::recheck);
            } catch (Hub.SignIn e) {
                say("Open This device from the Retro Cloud menu again to sign in, then come back here.", BAD);
            } catch (Exception e) {
                say(e.getMessage() == null ? e.toString() : e.getMessage(), BAD);
            }
        });
    }

    // ------------------------------------------------------------------ the checklist

    static boolean has(Context c, String pkg) {
        try {
            c.getPackageManager().getPackageInfo(pkg, 0);
            return true;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    private String installer(String pkg) {
        try {
            if (Build.VERSION.SDK_INT >= 30) return getPackageManager().getInstallSourceInfo(pkg).getInstallingPackageName();
            return getPackageManager().getInstallerPackageName(pkg);
        } catch (Exception e) {
            return null;
        }
    }

    /** The emulator's installed package, or null. */
    static String installedOf(Context c, JSONObject emu) {
        JSONArray ps = emu.optJSONArray("packages");
        for (int i = 0; ps != null && i < ps.length(); i++) if (has(c, ps.optString(i))) return ps.optString(i);
        return null;
    }

    /** Where a plan's folder goes: inside the Retro Cloud folder, or from the device's own storage for "~/..." (RetroArch's
     *  Dolphin core keeps its saves in RetroArch/saves/dolphin-emu whatever it's told). */
    static File place(File root, String path) {
        return path.startsWith("~/") ? new File(Environment.getExternalStorageDirectory(), path.substring(2)) : new File(root, path);
    }

    /** How a console stands: "saved" (a save is in its folder), "wrong" (a save next to the game instead), or "waiting". */
    private String[] consoleState(JSONObject plan, JSONObject f) {
        File root = new File(prefs.getString("setup.root", chosenRoot.getAbsolutePath()));
        File dir = place(root, f.optString("path"));
        String pid = f.optString("platform");
        // saves from other devices arrive with their own (older) times: only one written here since setting up counts
        long since = prefs.getLong("setup.at", 0) * 1000 - 60_000;
        if (hasSave(dir, pid, since, 0)) return new String[]{"saved", dir.getAbsolutePath()};
        JSONObject consoles = plan.optJSONObject("games") == null ? null : plan.optJSONObject("games").optJSONObject("consoles");
        String sys = "switch-eden".equals(pid) ? "switch" : pid;
        String gd = consoles == null ? null : consoles.optString(sys, null);
        if (gd != null) {
            File[] in = new File(new File(root, "Games"), gd).listFiles();
            for (File x : in == null ? new File[0] : in) {
                String n = x.getName().toLowerCase(Locale.ROOT);
                int dot = n.lastIndexOf('.');
                if (x.isFile() && dot > 0 && SAVE_EXTS.contains(n.substring(dot + 1))) {
                    return new String[]{"wrong", null, "A save is next to the game (Games/" + gd + "/" + x.getName() + "): its save folder setting isn't changed yet"};
                }
            }
        }
        return new String[]{"waiting", null};
    }

    /** A real save inside a console's folder, written since `since` (not Syncthing's own files, nor what an emulator makes at start). */
    private boolean hasSave(File dir, String pid, long since, int depth) {
        File[] in = dir.listFiles();
        if (in == null || depth > 9) return false;
        for (File x : in) {
            String n = x.getName();
            if (n.startsWith(".") || n.startsWith("~syncthing~")) continue;
            if (x.isDirectory()) {
                if (hasSave(x, pid, since, depth + 1)) return true;
            } else if (x.length() > 0 && x.lastModified() >= since) {
                String p = x.getAbsolutePath().replace('\\', '/');
                if ("3ds".equals(pid) && !p.contains("/title/")) continue;   // Azahar makes its folders and system files at start
                if ("switch-eden".equals(pid) && !p.contains("/save/")) continue;
                return true;
            }
        }
        return false;
    }

    private void renderChecklist(Map<String, String[]> states) {
        JSONObject plan = plan();
        checklist.removeAllViews();
        if (plan == null) {
            checklist.addView(text("Do step 3 first.", 14, MUTED));
            return;
        }
        JSONArray emus = plan.optJSONArray("emulators");
        Map<String, JSONObject> folderOf = new LinkedHashMap<>();
        JSONArray fs = plan.optJSONArray("folders");
        for (int i = 0; fs != null && i < fs.length(); i++) folderOf.put(fs.optJSONObject(i).optString("platform"), fs.optJSONObject(i));
        // 1. Install my emulators: every emulator the plan has that isn't on the device yet, in one go
        List<AppInstaller.Job> need = new ArrayList<>();
        List<String> needNames = new ArrayList<>();
        for (int i = 0; emus != null && plan.has("apps") && i < emus.length(); i++) {
            JSONObject e = emus.optJSONObject(i);
            if (installedOf(this, e) != null || e.optString("apk").isEmpty()) continue;
            List<String> pk = new ArrayList<>();
            JSONArray ps = e.optJSONArray("packages");
            for (int k = 0; ps != null && k < ps.length(); k++) pk.add(ps.optString(k));
            AppInstaller.Job job = new AppInstaller.Job(e.optString("name"), e.optString("apk"), pk);
            job.note = e.optString("installNote");
            need.add(job);
            needNames.add(e.optString("name"));
        }
        boolean biosLeft = plan.has("apps") && !prefs.getBoolean("setup.biosDone", false);
        if (!need.isEmpty() || biosLeft || AppInstaller.busy()) {
            checklist.addView(text(AppInstaller.busy() ? "Installing your emulators…" : need.isEmpty()
                    ? "Your emulators are installed. One tap puts their BIOS, keys and firmware where each one looks for them."
                    : "Not on this device yet: " + String.join(", ", needNames) + ". Retro Cloud installs them all (Android asks "
                    + "you to OK each one), then puts their BIOS, keys and firmware where each one looks for them.", 14, MUTED));
            TextView ins = chip("Install my emulators", v -> install(need));
            ins.setSelected(true);
            checklist.addView(ins, wrap(0));
        }
        installText = text(prefs.getString("setup.install", ""), 14, MUTED);
        installText.setPadding(0, px(6), 0, 0);
        checklist.addView(installText);
        boolean left = false;
        for (JSONObject e : guided(plan)) left |= installedOf(this, e) != null && !GuideService.done(prefs, e.optString("id"));
        if (left) {
            checklist.addView(text("Or let Retro Cloud walk you through them: it opens each emulator in turn with a small card on top "
                    + "saying exactly what to tap, and moves on when it's done.", 14, MUTED));
            TextView go = chip("Set up my emulators", v -> setUpEmulators());
            go.setSelected(true);
            checklist.addView(go, wrap(0));
        }
        guideText = text("", 14, MUTED);
        guideText.setPadding(0, px(6), 0, 0);
        checklist.addView(guideText);
        showGuide();
        for (int i = 0; emus != null && i < emus.length(); i++) {
            JSONObject e = emus.optJSONObject(i);
            List<String> mine = new ArrayList<>();
            JSONArray cs = e.optJSONArray("consoles");
            for (int j = 0; cs != null && j < cs.length(); j++) if (folderOf.containsKey(cs.optString(j))) mine.add(cs.optString(j));
            if (mine.isEmpty()) continue;   // a console they have no saves folder for
            String pkg = installedOf(this, e);
            LinearLayout emuBox = new LinearLayout(this);
            emuBox.setOrientation(LinearLayout.VERTICAL);
            emuBox.setBackground(box(PANEL2, 0, 12));
            emuBox.setPadding(px(12), px(10), px(12), px(10));
            TextView name = text(e.optString("name") + (pkg == null ? "  ·  not installed" : ""), 16, pkg == null ? WAIT : INK);
            name.setTypeface(Typeface.DEFAULT_BOLD);
            emuBox.addView(name);
            if (pkg != null && e.optBoolean("notPlayStore") && "com.android.vending".equals(installer(pkg))) {
                emuBox.addView(text("This is the Play Store copy: it keeps saves where no other app can reach them. Uninstall it and install "
                        + "RetroArch from retroarch.com instead.", 14, BAD));
            }
            JSONArray steps = e.optJSONArray("steps");
            StringBuilder sb = new StringBuilder();
            for (int j = 0; steps != null && j < steps.length(); j++) sb.append("•  ").append(steps.optString(j)).append("\n");
            sb.append("•  Then save once in any game.");
            TextView how = text(sb.toString(), 14, MUTED);
            how.setPadding(0, px(4), 0, px(4));
            emuBox.addView(how);
            for (String pid : mine) {
                JSONObject f = folderOf.get(pid);
                String[] s = states != null && states.containsKey(pid) ? states.get(pid) : new String[]{"waiting", null};
                boolean ok = "saved".equals(s[0]), bad = "wrong".equals(s[0]);
                String line = (ok ? "✓  " : bad ? "!  " : "…  ") + f.optString("name") + ": "
                        + (ok ? "saves are syncing" : bad ? s[2] : "waiting for a save made here, in " + f.optString("path"));
                emuBox.addView(text(line, 14, ok ? OK : bad ? BAD : INK));
            }
            LinearLayout btns = row();
            if (pkg != null && e.optBoolean("auto")) {
                TextView auto = chip("Set up RetroArch for me", v -> autoSetUp(e, pkg, null));
                auto.setSelected(true);
                btns.addView(auto, wrap(8));
            }
            if (pkg != null) {
                Intent open = getPackageManager().getLaunchIntentForPackage(pkg);
                if (open != null) btns.addView(chip("Open it", v -> startActivity(open)), wrap(8));
            } else {
                btns.addView(chip("Get it", v -> startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(e.optString("get"))))), wrap(8));
            }
            emuBox.addView(btns);
            if (pkg != null && e.optBoolean("auto")) {
                raText = text(prefs.getString("setup.ra", ""), 14, MUTED);
                emuBox.addView(raText);
            }
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            lp.topMargin = px(10);
            checklist.addView(emuBox, lp);
        }
    }

    private void recheck() {
        recheck(false);
    }

    /** Installs the apps (one after another, Android asking about each), saying how it's going under the button. */
    private void install(List<AppInstaller.Job> jobs) {
        JSONObject plan = plan();
        List<JSONObject> bios = new ArrayList<>();
        JSONArray emus = plan == null ? null : plan.optJSONArray("emulators");
        for (int i = 0; emus != null && i < emus.length(); i++) {
            JSONArray fs = emus.optJSONObject(i).optJSONArray("fetch");
            for (int k = 0; fs != null && k < fs.length(); k++) bios.add(fs.optJSONObject(k));
        }
        if (jobs.size() == 1 && jobs.get(0).file.startsWith("syncthing")) bios.clear();   // just Syncthing-Fork
        File root = new File(prefs.getString("setup.root", chosenRoot.getAbsolutePath()));
        AppInstaller.start(this, plan != null ? plan.optString("apps", "android-apps") : "android-apps", jobs, root, bios, this::installing);
    }

    private void installing(String text, boolean busy) {
        prefs.edit().putString("setup.install", text).apply();
        if (installText != null) installText.setText(text);
        if (syncText != null && text.contains("Syncthing")) syncText.setText(text);
        if (!busy && AppInstaller.biosDone()) prefs.edit().putBoolean("setup.biosDone", true).apply();
        if (!busy) {   // all done: the list (and step 2) show what's installed now
            showSyncthing();
            renderChecklist(null);
        }
    }

    /** The finished button and what it means, from whether the person said they're done. */
    private void showFinished() {
        if (finishBtn == null) return;
        boolean done = prefs.getBoolean("setup.finished", false);
        finishBtn.setText(done ? "Set up more" : "I'm finished setting up");
        finishedText.setText(done ? "Finished. Retro Cloud has stopped checking this device's emulators: consoles with no save here yet "
                + "count as not used on it. Check again looks once; Set up more starts checking again."
                : "Not using every emulator? Tap this when you've set up the ones you want, and Retro Cloud stops checking.");
    }

    /** Looks at the consoles' folders (off the main thread), shows it, and tells the dashboard what changed. A console
     *  that has had a save is remembered and not looked at again; `full` (Check again) looks at every one and tells
     *  the dashboard even if nothing changed. */
    private void recheck(boolean full) {
        JSONObject plan = plan();
        if (plan == null) return;
        bg.execute(() -> {
            Set<String> known = new HashSet<>(full ? new ArrayList<>() : Arrays.asList(prefs.getString("setup.savedSet", "").split(",")));
            File root = new File(prefs.getString("setup.root", chosenRoot.getAbsolutePath()));
            Map<String, String[]> states = new LinkedHashMap<>();
            JSONObject consoles = new JSONObject();
            JSONObject emulators = new JSONObject();
            try {
                JSONArray emus = plan.optJSONArray("emulators");
                Map<String, String> emuOf = new LinkedHashMap<>();
                for (int i = 0; emus != null && i < emus.length(); i++) {
                    JSONObject e = emus.getJSONObject(i);
                    String pkg = installedOf(this, e);
                    String state = pkg == null ? "missing" : e.optBoolean("notPlayStore") && "com.android.vending".equals(installer(pkg)) ? "play-store" : "installed";
                    emulators.put(e.getString("id"), state);
                    JSONArray cs = e.optJSONArray("consoles");
                    for (int j = 0; cs != null && j < cs.length(); j++) emuOf.put(cs.getString(j), e.optString("name") + ("missing".equals(state) ? " (not installed)" : ""));
                }
                JSONArray fs = plan.getJSONArray("folders");
                for (int i = 0; i < fs.length(); i++) {
                    JSONObject f = fs.getJSONObject(i);
                    String pid = f.getString("platform");
                    String[] s = known.contains(pid) ? new String[]{"saved", place(root, f.optString("path")).getAbsolutePath()} : consoleState(plan, f);
                    states.put(f.getString("platform"), s);
                    JSONObject c = new JSONObject().put("state", s[0]).put("emulator", emuOf.get(f.getString("platform")));
                    if (s[1] != null) c.put("path", s[1]);
                    if (s.length > 2) c.put("note", s[2]);
                    else if ("waiting".equals(s[0])) c.put("note", "no save in " + f.getString("path") + " yet");
                    consoles.put(f.getString("platform"), c);
                }
            } catch (JSONException e) {
                return;
            }
            boolean all = !states.isEmpty();
            StringBuilder saved = new StringBuilder();
            for (Map.Entry<String, String[]> v : states.entrySet()) {
                all &= "saved".equals(v.getValue()[0]);
                if ("saved".equals(v.getValue()[0])) saved.append(saved.length() == 0 ? "" : ",").append(v.getKey());
            }
            prefs.edit().putBoolean("setup.allSaved", all).putString("setup.savedSet", saved.toString()).apply();
            main.post(() -> renderChecklist(states));
            long now = System.currentTimeMillis();
            if (now - lastReport < 5000) return;
            // the dashboard already has this: nothing to send (Check again always sends)
            boolean finished = prefs.getBoolean("setup.finished", false);
            String said = consoles.toString() + emulators + finished;
            if (!full && said.equals(prefs.getString("setup.reported", ""))) return;
            lastReport = now;
            try {
                String pkg = Syncthing.installed(this);
                Hub.post(this, "/api/device/report", new JSONObject().put("deviceID", new Syncthing(prefs.getString("setup.stkey", "")).myId())
                        .put("consoles", consoles).put("emulators", emulators).put("finished", finished)
                        .put("syncthing", (pkg == null ? "" : pkg + " ") + prefs.getString("setup.stversion", "")));
                prefs.edit().putString("setup.reported", said).apply();
            } catch (Exception ignored) {
                // offline or Syncthing closed: the next check sends it
            }
        });
    }

    // ------------------------------------------------------------------ RetroArch, set up for the person

    private void raSay(String msg) {
        main.post(() -> {
            prefs.edit().putString("setup.ra", msg).apply();
            if (raText != null) raText.setText(msg);
        });
    }

    /** Downloads its cores and system files, writes its save settings, then hands RetroArch each core in turn. `then`:
     *  what starts once it's done (Set up my emulators going on with the others), or null. */
    private void autoSetUp(JSONObject emu, String pkg, Intent then) {
        File root = new File(prefs.getString("setup.root", chosenRoot.getAbsolutePath()));
        raSay("Getting RetroArch's cores…");
        bg.execute(() -> {
            try {
                RetroArchSetup.writeOverrides(emu, new File(root, "Saves"));
                RetroArchSetup.fetchSystem(emu, this::raSay);
                List<File> cores = RetroArchSetup.fetchCores(emu, this::raSay);
                main.post(() -> handOver(cores, pkg, then));
            } catch (Exception ex) {
                raSay("Couldn't set RetroArch up: " + (ex.getMessage() == null ? ex.toString() : ex.getMessage()));
                if (then != null) main.post(() -> startForegroundService(then));   // the others can still be set up
            }
        });
    }

    /** Android 13 and later grey out "show over other apps" for an app installed from a downloaded file (not the Play
     *  Store) until it's allowed in the app's own App info: said wherever the app asks for it. */
    static final String RESTRICTED = " Greyed out, or \"App was denied access\"? Open Retro Cloud's App info, tap ⋮ (top right), "
            + "Allow restricted settings, then switch it on.";

    /** The cores are on the device: the install service hands them to RetroArch, if it may show its progress card. */
    private void handOver(List<File> cores, String pkg, Intent then) {
        if (!android.provider.Settings.canDrawOverlays(this)) {
            pendingCores = cores;
            pendingPkg = pkg;
            pendingThen = then;
            raSay("Last step: let Retro Cloud show over other apps (it shows its progress while RetroArch opens for each core). "
                    + "Switch it on for Retro Cloud, then come back." + RESTRICTED);
            startActivity(new Intent(android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + getPackageName())));
            return;
        }
        ArrayList<String> paths = new ArrayList<>();
        for (File f : cores) paths.add(f.getAbsolutePath());
        raSay("Installing RetroArch's " + cores.size() + " cores: RetroArch opens for a moment for each one…");
        Intent install = new Intent(this, CoreInstallService.class).putExtra(CoreInstallService.EXTRA_PKG, pkg)
                .putStringArrayListExtra(CoreInstallService.EXTRA_CORES, paths);
        if (then != null) install.putExtra(CoreInstallService.EXTRA_THEN, then);
        startForegroundService(install);
    }

    // ------------------------------------------------------------------ Set up my emulators

    private void showGuide() {
        if (guideText == null) return;
        String s = prefs.getString("setup.guide", "");
        guideText.setText(s);
        guideText.setVisibility(s.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private void guideSay(String s) {
        prefs.edit().putString("setup.guide", s).apply();
        showGuide();
    }

    /** Whether the plan has a save folder for any of the emulator's consoles (the checklist leaves the others out). */
    private static boolean forHere(JSONObject plan, JSONObject emu) {
        Set<String> here = new HashSet<>();
        JSONArray fs = plan.optJSONArray("folders");
        for (int i = 0; fs != null && i < fs.length(); i++) here.add(fs.optJSONObject(i).optString("platform"));
        JSONArray cs = emu.optJSONArray("consoles");
        for (int j = 0; cs != null && j < cs.length(); j++) if (here.contains(cs.optString(j))) return true;
        return false;
    }

    /** The emulators Set up my emulators walks through, in its order: all but RetroArch (which sets itself up). */
    private static List<JSONObject> guided(JSONObject plan) {
        List<JSONObject> out = new ArrayList<>();
        JSONArray emus = plan.optJSONArray("emulators");
        for (int i = 0; emus != null && i < emus.length(); i++) {
            JSONObject e = emus.optJSONObject(i);
            if (e != null && !e.optBoolean("auto") && forHere(plan, e)) out.add(e);
        }
        out.sort(Comparator.comparingInt(e -> {
            int at = GuideService.ORDER.indexOf(e.optString("id"));
            return at < 0 ? GuideService.ORDER.size() : at;
        }));
        return out;
    }

    /** RetroArch's own setup first if it's still to do, then each other installed emulator with the step card over it. */
    /** The latest plan first (the hub's step-by-step texts may have changed since this device was set up: a guide
     *  started from the copy saved here showed old steps on TestEmu4), then the guide. Offline: the saved copy. */
    private void setUpEmulators() {
        guideSay("Getting the latest steps…");
        bg.execute(() -> {
            try {
                String me = prefs.getString("setup.device", null);
                if (me != null) {
                    JSONObject fresh = Hub.get(this, "/api/device/setup?device=" + Hub.enc(me));
                    prefs.edit().putString("setup.plan", fresh.toString()).apply();
                }
            } catch (Exception ignored) {
                // offline: the plan from last time stands
            }
            main.post(this::startEmulatorGuide);
        });
    }

    private void startEmulatorGuide() {
        JSONObject plan = plan();
        if (plan == null) return;
        if (!android.provider.Settings.canDrawOverlays(this)) {
            pendingGuide = true;
            guideSay("First: let Retro Cloud show over other apps. It puts a small card over each emulator saying exactly what to tap. "
                    + "Switch it on for Retro Cloud, then come back." + RESTRICTED);
            startActivity(new Intent(android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + getPackageName())));
            return;
        }
        ArrayList<String> queue = new ArrayList<>(), missing = new ArrayList<>(), names = new ArrayList<>();
        for (JSONObject e : guided(plan)) {
            if (installedOf(this, e) == null) missing.add(e.optString("name"));
            else if (!GuideService.done(prefs, e.optString("id"))) {
                queue.add(e.optString("id"));
                names.add(e.optString("name"));
            }
        }
        String notHere = missing.isEmpty() ? "" : " Not installed, so skipped: " + TextUtils.join(", ", missing)
                + ". Install them and tap Set up my emulators again.";
        Intent guide = queue.isEmpty() ? null : new Intent(this, GuideService.class).putStringArrayListExtra(GuideService.EXTRA_QUEUE, queue)
                .putStringArrayListExtra(GuideService.EXTRA_MISSING, missing);
        JSONArray emus = plan.optJSONArray("emulators");
        for (int i = 0; emus != null && i < emus.length(); i++) {
            JSONObject ra = emus.optJSONObject(i);
            String pkg = ra == null || !ra.optBoolean("auto") || !forHere(plan, ra) ? null : installedOf(this, ra);
            if (pkg != null && !GuideService.done(prefs, ra.optString("id"))) {
                guideSay("RetroArch first: it sets itself up." + (guide == null ? "" : " Then " + TextUtils.join(", ", names)
                        + " open one by one, each with a card saying what to tap.") + notHere);
                autoSetUp(ra, pkg, guide);
                return;
            }
        }
        if (guide == null) {
            guideSay("Nothing left to set up." + notHere);
            return;
        }
        guideSay("Setting up " + TextUtils.join(", ", names) + ": follow the card over each one." + notHere);
        startForegroundService(guide);
    }

    @Override
    protected void onDestroy() {
        bg.shutdown();
        super.onDestroy();
    }
}

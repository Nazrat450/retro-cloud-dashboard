package io.retrocloud.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.content.res.Configuration;
import android.graphics.PixelFormat;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Set up my emulators. Android won't let one app choose another's folders (each emulator keeps them in its own
 * settings, picked with Android's own folder picker), so this opens each emulator in turn and floats a small card over
 * it that says exactly what to tap, one step at a time. Like CoreInstallService it's a foreground service with a card
 * over other apps, which is what lets it open the next emulator from the background. Where an emulator makes a folder
 * once its user folder is set, the card sees it (every 2 seconds) and moves on by itself. At the end it brings Set up
 * this device back.
 *
 * An emulator whose first run asks for files from the toolbox (ARMSX2's PS2 BIOS, Eden's keys and firmware: the plan's
 * "fetch") gets them first, straight into the Retro Cloud folder (BIOS/PS2, BIOS/Switch), so its card can say which
 * folder to pick. Each file arrives as a hidden ".<name>.rc-part" and carries on from there if it's cut off; one
 * that's already there at the right size is left alone.
 *
 * The card works by touch and with a controller: it takes the controls when it shows (D-pad moves, A presses), B or a
 * touch on the emulator hands them back to the emulator, and a touch on the card takes them again.
 */
public class GuideService extends Service {
    static final String EXTRA_QUEUE = "queue", EXTRA_MISSING = "missing", ACTION_STOP = "stop";
    /** The order it goes through them in; any other emulator the plan adds comes after. */
    static final List<String> ORDER = Arrays.asList("melonds", "azahar", "ppsspp", "eden", "armsx2", "cemu");
    private static final long POLL_MS = 2000;
    private static final int BG = 0xee1c1926, PANEL2 = 0xff221f2e, INK = 0xffece8f6, MUTED = 0xff9a93ad, LINE = 0xff2f2a3d,
            ACCENT = 0xff9b7be0, ACCENT_INK = 0xff120f19, OK = 0xff3cc47a;

    /** The card's words when the hub's plan has none (an older hub). The hub's copy is ANDROID_EMULATORS' "guide" in
     *  dashboard/server.py: change it there, and keep these the same. */
    private static final Map<String, String[]> BUILT_IN = new HashMap<>();
    /** The folder (from the Retro Cloud folder) an emulator makes once its user folder is set, and the step that does it. */
    private static final Map<String, Object[]> BUILT_IN_CHECK = new HashMap<>();
    /** What the card calls a toolbox item while it's getting it ("Getting the PS2 BIOS ready…"). */
    static final Map<String, String> ITEM_NAME = new HashMap<>();
    static {
        BUILT_IN.put("melonds", new String[]{
                "Tap SET ROM DIRECTORY",
                "Open Retro Cloud › Games › NDS, then tap USE THIS FOLDER and Allow",
                "Tap ⋮ (top right) › Settings › Save Files",
                "Turn OFF 'Save next to ROM file'",
                "Tap Save file directory, open Retro Cloud › Saves › NDS, tap USE THIS FOLDER and Allow"});
        BUILT_IN.put("azahar", new String[]{
                "Tap Get started, then Next",
                "Tap Select User Folder: open Retro Cloud › Saves › 3DS, tap USE THIS FOLDER, Allow, then OK",
                "Tap Applications: open Retro Cloud › Games › 3DS, USE THIS FOLDER, Allow",
                "Tap Next until Continue"});
        BUILT_IN_CHECK.put("azahar", new Object[]{"Saves/3DS/config", 2});
        BUILT_IN.put("ppsspp", new String[]{
                "Leave 'Create or Choose a PSP folder' ticked and tap OK",
                "Open Retro Cloud › Saves › PSP, USE THIS FOLDER, Allow",
                "Tap OK ('Already contains PSP data, no data will be changed' is fine)",
                "Tap the Games tab, then Browse…: open Retro Cloud › Games › PSP, USE THIS FOLDER, Allow"});
        BUILT_IN_CHECK.put("ppsspp", new Object[]{"Saves/PSP/PSP/SYSTEM", 3});
        BUILT_IN.put("eden", new String[]{
                "Tap Next (permissions)",
                "Tap Keys and pick Retro Cloud › BIOS › Switch › prod.keys (Retro Cloud put it there)",
                "Tap Firmware and pick Retro Cloud › BIOS › Switch › the Switch firmware .zip",
                "Tap Games: open Retro Cloud › Games › SWITCH, USE THIS FOLDER, Allow, OK",
                "Tap Next, then Get started",
                "Tap ⚙ (top right) › Advanced settings › Custom Paths (near the bottom) › Save Data Directory. It asks for All Files Access: tap Grant Permission and turn it on",
                "Come back (◁): the folder picker opens. Open Retro Cloud › Saves › SWITCH, USE THIS FOLDER, Allow"});
        BUILT_IN.put("armsx2", new String[]{
                "Tap Next",
                "App Data Folder: tap Custom folder (scroll down), turn on All files access if it asks, then open Retro Cloud › Saves › PS2, USE THIS FOLDER, Allow, and tap Next",
                "Select BIOS: open Retro Cloud › BIOS › PS2 (Retro Cloud put the BIOS there), USE THIS FOLDER, Allow, then Next",
                "Select ROMs folder: tap Pick ROMs Folder, open Retro Cloud › Games › PS2, USE THIS FOLDER, Allow, then Next and Let's Go"});
        ITEM_NAME.put("ps2-bios", "the PS2 BIOS");
        ITEM_NAME.put("ps1-bios", "the PS1 BIOS");
        ITEM_NAME.put("ds-bios", "the DS BIOS");
        ITEM_NAME.put("switch-keys", "the Switch keys");
        ITEM_NAME.put("switch-firmware", "the Switch firmware");
        BUILT_IN.put("cemu", new String[]{
                "Tap ⋮ (top right) › Settings › General settings › Data storage",
                "Scroll down, tap Choose custom root: open Retro Cloud › Saves › WIIU, USE THIS FOLDER, Allow (game saves then sync by themselves)"});
    }

    /** An emulator's steps: the hub's, or the built-in copy, or (an emulator this app doesn't know yet) its checklist. */
    static List<String> guideOf(JSONObject emu) {
        List<String> out = new ArrayList<>();
        JSONArray g = emu.optJSONArray("guide");
        if (g == null || g.length() == 0) {
            String[] b = BUILT_IN.get(emu.optString("id"));
            if (b != null) return new ArrayList<>(Arrays.asList(b));
            g = emu.optJSONArray("steps");
        }
        for (int i = 0; g != null && i < g.length(); i++) if (!g.optString(i).trim().isEmpty()) out.add(g.optString(i));
        return out;
    }

    /** Whether the guide (or RetroArch's own setup) has finished with this emulator on this device. */
    static boolean done(SharedPreferences prefs, String id) {
        if (prefs.getBoolean("guide.done." + id, false)) return true;
        return "retroarch".equals(id) && prefs.getString("setup.ra", "").startsWith("RetroArch is set up");   // set up before this
    }

    static void markDone(Context c, String id) {
        Hub.prefs(c).edit().putBoolean("guide.done." + id, true).apply();
    }

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable poll = this::poll;
    private float dp;
    private WindowManager wm;
    private WindowManager.LayoutParams lp;
    private Card card;
    private LinearLayout panel;   // the card's words and buttons; hidden while it's shrunk to the round button
    private TextView head, words, note, back, next, skip, fab;
    private boolean atBottom, ours, collapsed;
    private int fabX = -1, fabY = -1;   // where the round button was dragged to

    private JSONObject plan;
    private File root;
    private ArrayList<String> queue, missing;
    private final List<String> doneNames = new ArrayList<>(), skipped = new ArrayList<>();
    private int at = -1;   // which emulator in the queue
    private JSONObject emu;
    private List<String> steps;
    private int step;
    private File marker;   // the folder that shows its user folder is set, or null
    private int markerStep;
    private boolean markerSeen, folderSet;   // there (or showed up), and showed up during this run
    private final Set<String> fetched = new HashSet<>();   // emulators whose files it has got this run
    private boolean fetching;   // the card is getting an emulator's files (or says why it couldn't)
    private String fetchText, fetchError, fetchTo;
    private volatile int fetchRun;   // which try is the live one: anything else stops (skipped, stopped, tried again)

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            if (card != null) finishAll(true);
            else stopSelf();
            return START_NOT_STICKY;
        }
        if (intent == null) return START_NOT_STICKY;
        if (card != null) {   // already going (the person went back to Retro Cloud): bring the emulator it's on back
            reopen();
            return START_NOT_STICKY;
        }
        queue = intent.getStringArrayListExtra(EXTRA_QUEUE);
        missing = intent.getStringArrayListExtra(EXTRA_MISSING);
        SharedPreferences prefs = Hub.prefs(this);
        try {
            plan = new JSONObject(prefs.getString("setup.plan", "{}"));
        } catch (JSONException e) {
            plan = new JSONObject();
        }
        root = new File(prefs.getString("setup.root", new File(android.os.Environment.getExternalStorageDirectory(), "Retro Cloud").getAbsolutePath()));
        if (queue == null || queue.isEmpty()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel("setup", "Setting up", NotificationManager.IMPORTANCE_LOW));
        PendingIntent stop = PendingIntent.getService(this, 1, new Intent(this, GuideService.class).setAction(ACTION_STOP),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification n = new Notification.Builder(this, "setup").setSmallIcon(android.R.drawable.ic_menu_manage)
                .setContentTitle("Setting up your emulators").setContentText("Follow the card over each emulator")
                .addAction(new Notification.Action.Builder(null, "Stop", stop).build()).setOngoing(true).build();
        if (Build.VERSION.SDK_INT >= 34) startForeground(8, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        else startForeground(8, n);
        showCard();
        main.postDelayed(poll, POLL_MS);
        startEmu(0);
        return START_NOT_STICKY;
    }

    // ------------------------------------------------------------------ going through the emulators

    private JSONObject emuById(String id) {
        JSONArray emus = plan.optJSONArray("emulators");
        for (int i = 0; emus != null && i < emus.length(); i++) if (id.equals(emus.optJSONObject(i).optString("id"))) return emus.optJSONObject(i);
        return null;
    }

    /** The emulator the card is on, in front again (seen on TestEmu3: tapping Set up my emulators a second time left
     *  the card over Retro Cloud with nothing to tap). */
    private void reopen() {
        if (fetching) return;   // not open yet: the card is still getting its files
        String pkg = emu == null ? null : SetupActivity.installedOf(this, emu);
        Intent open = pkg == null ? null : getPackageManager().getLaunchIntentForPackage(pkg);
        if (open != null) startActivity(open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
    }

    /** Opens the i-th emulator (skipping any that's gone since) and shows its first step. */
    private void startEmu(int i) {
        for (at = i; at < queue.size(); at++) {
            JSONObject e = emuById(queue.get(at));
            String pkg = e == null ? null : SetupActivity.installedOf(this, e);
            Intent open = pkg == null ? null : getPackageManager().getLaunchIntentForPackage(pkg);
            List<String> s = e == null ? null : guideOf(e);
            if (open == null || s.isEmpty()) {
                if (e != null) skipped.add(e.optString("name"));
                continue;
            }
            JSONArray want = e.optJSONArray("fetch");
            if (want != null && want.length() > 0 && !fetched.contains(e.optString("id"))) {
                collapse(false);   // a new emulator: how its files are coming, then its first step, shown open
                fetch(e, s);   // opens it (back here) once its files are in
                return;
            }
            emu = e;
            steps = s;
            step = 0;
            marker = null;
            JSONObject check = e.optJSONObject("guideCheck");
            Object[] built = BUILT_IN_CHECK.get(e.optString("id"));
            String path = check != null ? check.optString("path", null) : built != null ? (String) built[0] : null;
            markerStep = check != null ? check.optInt("step", s.size()) : built != null ? (Integer) built[1] : 0;
            if (path != null) marker = SetupActivity.place(root, path);
            // already there (set up before): only a folder that shows up now counts, so then it goes by the steps alone
            markerSeen = marker != null && marker.exists();
            folderSet = false;
            collapse(false);
            show();
            try {
                startActivity(open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            } catch (Exception ex) {
                skipped.add(e.optString("name"));
                continue;
            }
            controls(true);
            return;
        }
        finishAll(false);
    }

    // ------------------------------------------------------------------ getting an emulator's files first

    /** Gets the emulator's toolbox files (in the background, the card saying how far it's got), then opens it. If it
     *  can't, the card says why: Try again carries on from where it stopped, or Skip this emulator. */
    private void fetch(JSONObject e, List<String> s) {
        emu = e;
        steps = s;
        step = 0;
        marker = null;
        markerSeen = folderSet = false;
        fetching = true;
        fetchError = null;
        JSONArray want = e.optJSONArray("fetch");
        JSONObject first = want.optJSONObject(0);
        fetchTo = first == null ? "" : first.optString("to");
        fetchText = "Getting " + itemName(first) + " ready…";
        final int run = ++fetchRun;
        show();
        controls(true);
        new Thread(() -> {
            String why = null;
            try {
                for (int i = 0; i < want.length(); i++) getItem(run, want.getJSONObject(i));
            } catch (Exception ex) {
                why = ex.getMessage() == null ? ex.getClass().getSimpleName() : ex.getMessage();
            }
            final String error = why;
            main.post(() -> {
                if (run != fetchRun || card == null) return;   // skipped or stopped meanwhile
                if (error != null) {
                    fetchError = error;
                    show();
                    controls(true);
                    return;
                }
                fetching = false;
                fetched.add(emu.optString("id"));
                startEmu(at);
            });
        }, "guide-fetch").start();
    }

    private String itemName(JSONObject f) {
        String n = f == null ? null : ITEM_NAME.get(f.optString("item"));
        return n != null ? n : emu.optString("name") + "'s files";
    }

    /** Says how far it's got, on the card (from the download's thread; only the live try's news counts). */
    private void progress(int run, String text) {
        main.post(() -> {
            if (run != fetchRun || card == null || !fetching) return;
            fetchText = text;
            show();
        });
    }

    /** One "fetch" item: its files (or just the "files" it names) into <Retro Cloud folder>/<to>. */
    private void getItem(int run, JSONObject f) throws Exception {
        Bios.get(this, root, f, "Getting " + itemName(f) + " ready…", new Bios.Progress() {
            @Override
            public void say(String text) {
                progress(run, text);
            }

            @Override
            public boolean stopped() {
                return run != fetchRun;
            }
        });
    }

    /** The folder showed up: its user folder is set, so it's done, and the card skips the steps that did it. */
    private void poll() {
        if (card == null) return;
        if (emu != null && marker != null && !markerSeen && marker.exists()) {
            markerSeen = folderSet = true;
            markDone(this, emu.optString("id"));
            if (step < markerStep) {
                if (markerStep >= steps.size()) {
                    emuDone();
                } else {
                    step = markerStep;
                    show();
                    controls(true);
                }
            } else {
                show();
            }
        }
        if (card != null) main.postDelayed(poll, POLL_MS);   // not once it's finished
    }

    private void emuDone() {
        markDone(this, emu.optString("id"));
        doneNames.add(emu.optString("name"));
        startEmu(at + 1);
    }

    private void skipEmu() {
        if (fetching) {   // stops getting its files (what came down is kept for next time)
            fetchRun++;
            fetching = false;
        }
        if (!folderSet) skipped.add(emu.optString("name"));
        else doneNames.add(emu.optString("name"));   // its folder is already set: only the rest was skipped
        startEmu(at + 1);
    }

    private static String join(List<String> names) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < names.size(); i++) sb.append(i == 0 ? "" : i == names.size() - 1 ? " and " : ", ").append(names.get(i));
        return sb.toString();
    }

    /** Says how it went on Set up this device, and brings that back. */
    private void finishAll(boolean stopped) {
        StringBuilder msg = new StringBuilder();
        if (stopped) msg.append("Stopped. ");
        if (!doneNames.isEmpty()) msg.append("Set up: ").append(join(doneNames)).append(". Play a game in each and save once: its console ticks off when the save lands. ");
        if (!skipped.isEmpty()) msg.append("Skipped: ").append(join(skipped)).append(". ");
        if (missing != null && !missing.isEmpty()) msg.append("Not installed: ").append(join(missing)).append(". Install them, then tap Set up my emulators again.");
        else if (!skipped.isEmpty() || stopped) msg.append("Tap Set up my emulators again any time: it only does what's left.");
        Hub.prefs(this).edit().putString("setup.guide", msg.toString().trim()).apply();
        main.removeCallbacks(poll);
        fetchRun++;
        fetching = false;
        // brought back while the card still shows (a card on screen is what lets it open an app from the background)
        startActivity(new Intent(this, SetupActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT));
        hideCard();
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    // ------------------------------------------------------------------ the card (the same looks as Set up this device)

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
        s.addState(new int[]{android.R.attr.state_focused, android.R.attr.state_selected}, box(ACCENT, INK, 20));
        s.addState(new int[]{android.R.attr.state_focused}, box(PANEL2, ACCENT, 20));
        s.addState(new int[]{android.R.attr.state_pressed}, box(LINE, 0, 20));
        s.addState(new int[]{android.R.attr.state_selected}, box(ACCENT, 0, 20));
        s.addState(new int[]{}, box(PANEL2, 0, 20));
        return s;
    }

    private TextView chip(String text, View.OnClickListener go) {
        TextView t = new TextView(this);
        t.setText(text);
        t.setTextSize(14);
        t.setTypeface(Typeface.DEFAULT_BOLD);
        t.setTextColor(new android.content.res.ColorStateList(new int[][]{{android.R.attr.state_selected}, {}}, new int[]{ACCENT_INK, INK}));
        t.setGravity(Gravity.CENTER);
        t.setMinHeight(px(42));
        t.setPadding(px(10), px(4), px(10), px(4));
        t.setBackground(chipBg());
        t.setFocusable(true);
        t.setClickable(true);
        t.setOnClickListener(go);
        return t;
    }

    private TextView text(float size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setTextSize(size);
        t.setTextColor(color);
        t.setLineSpacing(0, 1.1f);
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD);
        return t;
    }

    /** The card itself: B (or Back) hands the controls to the emulator, A presses the button it's on. */
    private final class Card extends LinearLayout {
        Card(Context c) {
            super(c);
        }

        @Override
        public boolean dispatchKeyEvent(KeyEvent e) {
            int k = e.getKeyCode();
            boolean handBack = k == KeyEvent.KEYCODE_BUTTON_B || k == KeyEvent.KEYCODE_BACK || k == KeyEvent.KEYCODE_ESCAPE;
            if (handBack || k == KeyEvent.KEYCODE_BUTTON_A) {
                if (e.getAction() == KeyEvent.ACTION_UP) {
                    if (handBack) controls(false);
                    else (findFocus() != null ? findFocus() : next).performClick();   // nothing chosen yet: Next step
                }
                return true;
            }
            return super.dispatchKeyEvent(e);
        }

        @Override
        public boolean dispatchTouchEvent(MotionEvent e) {
            if (e.getAction() == MotionEvent.ACTION_OUTSIDE) {   // a touch on the emulator: it gets the controls
                controls(false);
                return true;
            }
            if (e.getAction() == MotionEvent.ACTION_DOWN && !ours) controls(true);
            return super.dispatchTouchEvent(e);
        }
    }

    private void showCard() {
        dp = getResources().getDisplayMetrics().density;
        wm = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
        card = new Card(this);
        card.setOrientation(LinearLayout.VERTICAL);
        panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(BG);
        bg.setCornerRadius(16 * dp);
        bg.setStroke(Math.round(2 * dp), ACCENT);
        panel.setBackground(bg);
        panel.setPadding(px(14), px(8), px(14), px(10));

        LinearLayout top = new LinearLayout(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        head = text(13, MUTED, true);
        top.addView(head, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        // Hide shrinks it to a round button at the side, so the whole screen shows; tapping that opens it again
        TextView hide = chip("Hide", v -> collapse(true));
        LinearLayout.LayoutParams hl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, px(36));
        hl.rightMargin = px(6);
        top.addView(hide, hl);
        TextView move = chip("Move", v -> place(!atBottom));
        top.addView(move, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, px(36)));
        head.setOnTouchListener(new Drag());   // drag it by its title to anywhere
        panel.addView(top);

        words = text(19, INK, true);
        words.setPadding(0, px(6), 0, px(2));
        panel.addView(words);
        note = text(12, MUTED, false);
        panel.addView(note);

        LinearLayout btns = new LinearLayout(this);
        btns.setPadding(0, px(8), 0, 0);
        back = chip("Back", v -> {
            if (!fetching && step > 0) {
                step--;
                show();
            }
        });
        next = chip("Next step", v -> {
            if (fetching) {   // Try again, once it has said why it couldn't
                if (fetchError != null) fetch(emu, steps);
                return;
            }
            if (step < steps.size() - 1) {
                step++;
                show();
            } else {
                emuDone();
            }
        });
        next.setSelected(true);
        if (Build.VERSION.SDK_INT >= 26) next.setFocusedByDefault(true);   // the first D-pad press lands on it
        skip = chip("Skip this emulator", v -> skipEmu());
        btns.addView(back, weighted(0.8f, 6));
        btns.addView(next, weighted(1f, 6));
        btns.addView(skip, weighted(1.4f, 0));
        panel.addView(btns);
        back.setNextFocusLeftId(View.NO_ID);
        card.addView(panel, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        fab = text(12, ACCENT_INK, true);
        fab.setGravity(Gravity.CENTER);
        fab.setLineSpacing(0, 1f);
        fab.setVisibility(View.GONE);
        fab.setOnTouchListener(new FabTouch());
        fab.setContentDescription("Show the setup step");
        card.addView(fab, new LinearLayout.LayoutParams(px(64), px(64)));

        lp = new WindowManager.LayoutParams(width(), WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL | WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH
                        | WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE, PixelFormat.TRANSLUCENT);
        lp.gravity = Gravity.TOP | Gravity.LEFT;
        place(false, false);
        wm.addView(card, lp);
    }

    private LinearLayout.LayoutParams weighted(float w, float right) {
        LinearLayout.LayoutParams l = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, w);
        l.rightMargin = px(right);
        return l;
    }

    /** Narrow enough to leave the corners free (where the emulators keep ⋮ and ⚙), wide enough to read. */
    private int width() {
        int w = getResources().getDisplayMetrics().widthPixels;
        return Math.min(w - px(16), Math.max(px(300), Math.min(w - px(112), px(520))));
    }

    private void place(boolean bottom) {
        place(bottom, true);
    }

    /** At the top (just under the status bar) or the bottom (just above the buttons along the bottom edge). */
    private void place(boolean bottom, boolean update) {
        atBottom = bottom;
        if (collapsed) {   // shrunk: the round button stays at the side
            placeFab(update);
            return;
        }
        DisplayMetrics m = getResources().getDisplayMetrics();
        lp.width = width();
        lp.x = (m.widthPixels - lp.width) / 2;
        int h = panel.getHeight() > 0 ? panel.getHeight() : px(170);
        lp.y = bottom ? m.heightPixels - h - px(64) : px(24);
        if (update) wm.updateViewLayout(card, lp);
    }

    /** Shrinks the card to a round button at the side of the screen (true), or opens it again (false). */
    private void collapse(boolean c) {
        if (card == null || c == collapsed) {
            showFab();
            return;
        }
        collapsed = c;
        panel.setVisibility(c ? View.GONE : View.VISIBLE);
        fab.setVisibility(c ? View.VISIBLE : View.GONE);
        showFab();
        if (c) controls(false);   // the emulator gets the controls back
        place(atBottom);
    }

    /** The round button: at the right edge a bit above the middle (clear of the emulators' Next buttons along the
     *  bottom and their menus in the top corners), or wherever it was dragged. */
    private void placeFab(boolean update) {
        DisplayMetrics m = getResources().getDisplayMetrics();
        lp.width = px(64);
        lp.x = fabX >= 0 ? Math.min(fabX, m.widthPixels - px(64)) : m.widthPixels - px(64) - px(10);
        lp.y = fabY >= 0 ? Math.min(fabY, m.heightPixels - px(64)) : Math.round(m.heightPixels * 0.38f);
        if (update) {
            try {
                wm.updateViewLayout(card, lp);
            } catch (Exception ignored) {
                // gone already
            }
        }
    }

    /** Which step it's on, on the round button; green once the emulator's save folder is set. */
    private void showFab() {
        if (fab == null) return;
        fab.setText(fetching || steps == null ? "…" : "Step\n" + (step + 1) + "/" + steps.size());
        GradientDrawable g = new GradientDrawable();
        g.setShape(GradientDrawable.OVAL);
        g.setColor(folderSet ? OK : ACCENT);
        g.setStroke(px(2), INK);
        fab.setBackground(g);
    }

    /** A tap on the round button opens the card; a drag moves the button out of the way. */
    private final class FabTouch implements View.OnTouchListener {
        private float sx, sy;
        private int ox, oy;
        private boolean moved;

        @Override
        public boolean onTouch(View v, MotionEvent e) {
            switch (e.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    sx = e.getRawX();
                    sy = e.getRawY();
                    ox = lp.x;
                    oy = lp.y;
                    moved = false;
                    return true;
                case MotionEvent.ACTION_MOVE:
                    if (Math.abs(e.getRawX() - sx) + Math.abs(e.getRawY() - sy) > px(10)) moved = true;
                    if (moved) {
                        lp.x = Math.max(0, ox + Math.round(e.getRawX() - sx));
                        lp.y = Math.max(0, oy + Math.round(e.getRawY() - sy));
                        wm.updateViewLayout(card, lp);
                    }
                    return true;
                case MotionEvent.ACTION_UP:
                    if (moved) {
                        fabX = lp.x;
                        fabY = lp.y;
                    } else {
                        v.performClick();
                        collapse(false);
                    }
                    return true;
                default:
                    return true;
            }
        }
    }

    private final class Drag implements View.OnTouchListener {
        private float sx, sy;
        private int ox, oy;

        @Override
        public boolean onTouch(View v, MotionEvent e) {
            switch (e.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    sx = e.getRawX();
                    sy = e.getRawY();
                    ox = lp.x;
                    oy = lp.y;
                    return true;
                case MotionEvent.ACTION_MOVE:
                    lp.x = ox + Math.round(e.getRawX() - sx);
                    lp.y = Math.max(0, oy + Math.round(e.getRawY() - sy));
                    wm.updateViewLayout(card, lp);
                    return true;
                default:
                    return true;
            }
        }
    }

    /** Who the controller works: the card (so A presses Next step), or the emulator underneath. */
    private void controls(boolean toCard) {
        if (card == null) return;
        if (collapsed) toCard = false;   // shrunk: nothing on it to press, so the emulator keeps the controller
        ours = toCard;
        if (toCard) lp.flags &= ~WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE;
        else lp.flags |= WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE;
        try {
            wm.updateViewLayout(card, lp);
        } catch (Exception ignored) {
            // gone already
        }
        if (toCard) next.requestFocus();
        showNote();
        showFab();
    }

    private void show() {
        if (card == null || emu == null) return;
        String name = emu.optString("name");
        if (fetching) {
            head.setText(name + "  ·  getting it ready");
            words.setText(fetchError != null ? "Couldn't get its files: " + fetchError : fetchText);
            back.setEnabled(false);
            back.setFocusable(false);
            back.setAlpha(0.4f);
            next.setText(fetchError != null ? "Try again" : "Getting it…");
            next.setAlpha(fetchError != null ? 1f : 0.4f);
            showNote();
            return;
        }
        next.setAlpha(1f);
        head.setText(name + "  ·  step " + (step + 1) + " of " + steps.size());
        words.setText(steps.get(step));
        back.setEnabled(step > 0);
        back.setFocusable(step > 0);
        back.setAlpha(step > 0 ? 1f : 0.4f);
        next.setText(step == steps.size() - 1 ? "Done" : "Next step");
        showNote();
        showFab();
    }

    private void showNote() {
        if (card == null || emu == null) return;
        String name = emu.optString("name");
        String n;
        if (fetching) n = fetchError != null ? "Try again carries on from where it stopped. "
                : "Into Retro Cloud › " + fetchTo.replace("/", " › ") + ", then " + name + " opens. ";
        else if (folderSet) n = "✓ Its save folder is set. ";
        else if (marker != null && !markerSeen && step < markerStep) n = "Moves on by itself once the folder is picked. ";
        else n = "";
        n += ours ? "Controller: A presses, B gives the controls back to " + name + "." : "Tap this card to use it with a controller.";
        note.setText(n);
        note.setTextColor(n.startsWith("✓") ? OK : MUTED);
    }

    @Override
    public void onConfigurationChanged(Configuration c) {
        super.onConfigurationChanged(c);
        if (card != null) place(atBottom);   // turned the screen: back to the top or bottom, at the new width
    }

    private void hideCard() {
        if (card == null) return;
        try {
            wm.removeView(card);
        } catch (Exception ignored) {
            // already gone
        }
        card = null;
    }

    @Override
    public void onDestroy() {
        main.removeCallbacks(poll);
        fetchRun++;   // a download still going stops
        hideCard();
        super.onDestroy();
    }
}

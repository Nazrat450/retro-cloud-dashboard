package io.retrocloud.app;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.DocumentsContract;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import static io.retrocloud.app.DeviceActivity.*;

/**
 * Sign in my emulators (from This device's round button, its points, or a game's Achievements tab): one
 * RetroAchievements login for every emulator here, EmuDeck-style. The login comes from the hub (/api/device/ra/connect,
 * the one any of the person's devices got), or the person signs in to RetroAchievements once here (the password goes
 * to RetroAchievements only and is never kept), or from Dolphin when it's signed in already. Then Sign in all writes it
 * into each emulator Android lets the app reach (EmulatorLogin); the others get an Open it button and a tick.
 * The login itself (the token) is only ever in memory here: never written to the app's files, logged or shown.
 */
public class EmulatorLoginActivity extends Activity {
    private static final int PICK = 41;
    // the login while the app runs (asked of the hub again next time): never on disk here
    private static volatile String user, token;
    // Hardcore as the person set it on the dashboard (the hub's answer): written with the login; null leaves each as it is
    private static volatile Boolean hardcore;

    private final ExecutorService bg = Executors.newSingleThreadExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());
    private final List<EmulatorLogin.Emu> emus = new ArrayList<>();
    private final Map<String, String> failed = new java.util.concurrent.ConcurrentHashMap<>();   // the last write that didn't work, by emulator
    private SharedPreferences prefs;
    private float dp;
    private Typeface displaySemi, body;
    private boolean pad, asking, busy;
    private String hubUser, hubWhy, pending;
    private String[] dolphin;   // Dolphin's own login, when the hub has none

    private FrameLayout frame;
    private LinearLayout page, list, form;
    private TextView status, loginWords, signedAs, allBtn, allWords, signInBtn, dolphinBtn, formWords;
    private EditText userBox, passBox;
    private ImageView back;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        prefs = Hub.prefs(this);
        dp = getResources().getDisplayMetrics().density;
        displaySemi = Achievements.font(this, R.font.chakra_petch_semibold, Typeface.create("sans-serif-condensed", Typeface.BOLD));
        body = Achievements.font(this, R.font.inter, Typeface.DEFAULT);
        if (saved != null) pending = saved.getString("pending");
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        emus.addAll(EmulatorLogin.installed(this));
        setContentView(build());
        hideBars(getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE);
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putString("pending", pending);   // the emulator whose folder the picker is open for
    }

    @Override
    protected void onStart() {
        super.onStart();
        DuoBus.ownScreen(this, true);   // the Duo: on the bottom screen, as This device is
    }

    @Override
    protected void onStop() {
        DuoBus.ownScreen(this, false);
        super.onStop();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (token == null) askHub();
        else showLogin();
        look();   // back from an emulator or Android's settings: how each one stands now
    }

    @Override
    protected void onDestroy() {
        if (isFinishing()) {   // the screen closed: the login goes with it
            user = null;
            token = null;
            hardcore = null;
        }
        bg.shutdown();
        super.onDestroy();
    }

    @Override
    public void onConfigurationChanged(Configuration c) {
        super.onConfigurationChanged(c);
        hideBars(c.orientation == Configuration.ORIENTATION_LANDSCAPE);
        fitWidth();
    }

    // ------------------------------------------------------------------ the login

    /** The hub's copy of the person's login (any of their devices that signed in left it there). */
    private void askHub() {
        if (asking) return;
        asking = true;
        loginWords.setText("Asking Retro Cloud for your RetroAchievements login…");
        bg.execute(() -> {
            String why = null, u = null, t = null;
            Boolean hc = null;
            boolean asked = false;
            try {
                JSONObject a = Hub.get(this, "/api/device/ra/connect");
                u = a.isNull("user") ? null : a.optString("user", null);
                t = a.isNull("token") ? null : a.optString("token", null);
                hc = a.has("hardcore") && !a.isNull("hardcore") ? a.optBoolean("hardcore") : null;
                asked = true;
            } catch (Hub.SignIn e) {
                why = "Retro Cloud isn't signed in here (open This device from the app's menu once), so sign in to RetroAchievements below.";
            } catch (Exception e) {
                why = "Couldn't ask Retro Cloud for your login (" + e.getMessage() + "), so sign in to RetroAchievements below.";
            }
            String[] dl = null;
            for (EmulatorLogin.Emu e : emus) if (t == null && e.kind == EmulatorLogin.DOLPHIN) dl = EmulatorLogin.dolphinLogin(this, e);
            String fu = u, ft = t, fwhy = why;
            String[] fdl = dl;
            Boolean fhc = hc;
            boolean fasked = asked;
            main.post(() -> {
                asking = false;
                if (fasked && !java.util.Objects.equals(fhc, hardcore)) {   // the how-to lines say Hardcore on or off
                    hardcore = fhc;
                    look();
                }
                hubWhy = fwhy;
                hubUser = fu;
                dolphin = fdl;
                if (ft != null && !ft.isEmpty()) {
                    user = fu;
                    token = ft;
                }
                showLogin();
            });
        });
    }

    private void showLogin() {
        boolean have = token != null;
        signedAs.setVisibility(have ? View.VISIBLE : View.GONE);
        form.setVisibility(have ? View.GONE : View.VISIBLE);
        if (have) {
            signedAs.setText("RetroAchievements: " + user + (hardcore == null ? "" : hardcore ? " · Hardcore on" : " · Hardcore off"));
            loginWords.setText("Your RetroAchievements login is ready. Sign in all puts it in every emulator below that Retro Cloud can reach.");
        } else {
            loginWords.setText((hubWhy != null ? hubWhy + "\n\n" : "")
                    + "Sign in to RetroAchievements once. Your password goes straight to RetroAchievements and isn't kept: Retro Cloud "
                    + "keeps only the login RetroAchievements hands back, so your other devices won't ask again.");
            if (userBox.length() == 0 && hubUser != null) userBox.setText(hubUser);
            dolphinBtn.setVisibility(dolphin != null ? View.VISIBLE : View.GONE);
            if (dolphin != null) dolphinBtn.setText("Use the login Dolphin already has (" + dolphin[0] + ")");
        }
        allBtn.setEnabled(have);
        allBtn.setAlpha(have ? 1f : 0.45f);
    }

    /** Signs in to RetroAchievements with what's typed: the password field is emptied straight away. */
    private void signIn() {
        String u = userBox.getText().toString().trim(), p = passBox.getText().toString();
        passBox.setText("");
        if (u.isEmpty() || p.isEmpty()) {
            formSay(u.isEmpty() ? "Type your RetroAchievements username." : "Type your RetroAchievements password.", BAD_INK);
            (u.isEmpty() ? userBox : passBox).requestFocus();
            return;
        }
        hideKeyboard();
        formSay("Signing in to RetroAchievements…", MUTED);
        signInBtn.setEnabled(false);
        bg.execute(() -> {
            try {
                String[] got = EmulatorLogin.login(this, u, p);
                String kept = keepOnHub(got[0], got[1]);
                main.post(() -> {
                    signInBtn.setEnabled(true);
                    formSay(null, MUTED);
                    gotLogin(got[0], got[1], kept);
                });
            } catch (Exception e) {
                String why = e instanceof EmulatorLogin.Refused ? e.getMessage() : "Couldn't reach RetroAchievements: " + e.getMessage();
                main.post(() -> {
                    signInBtn.setEnabled(true);
                    formSay(why, BAD_INK);
                    if (pad) passBox.requestFocus();
                });
            }
        });
    }

    /** Dolphin's own login, checked by the hub (RetroAchievements has to still take it) and kept there for the rest. */
    private void useDolphin() {
        String[] d = dolphin;
        if (d == null) return;
        formSay("Checking Dolphin's login…", MUTED);
        bg.execute(() -> {
            String kept = keepOnHub(d[0], d[1]);
            main.post(() -> {
                if (kept != null && kept.contains("didn't accept")) {   // RetroAchievements turned it down: an old login
                    dolphin = null;
                    showLogin();
                    formSay("RetroAchievements doesn't take Dolphin's login any more. Sign in with your password instead.", BAD_INK);
                    return;
                }
                formSay(null, MUTED);
                gotLogin(d[0], d[1], kept);
            });
        });
    }

    /** Leaves the login with the hub, so the person's other devices don't ask. Null: kept; otherwise why not. */
    private String keepOnHub(String u, String t) {
        try {
            Hub.post(this, "/api/device/ra/connect", new JSONObject().put("user", u).put("token", t));
            return null;
        } catch (Hub.SignIn e) {
            return "Retro Cloud isn't signed in here, so your other devices will ask for it once too.";
        } catch (Exception e) {
            return "Retro Cloud couldn't keep it for your other devices (" + e.getMessage() + ").";
        }
    }

    private void gotLogin(String u, String t, String note) {
        user = u;
        token = t;
        dolphin = null;
        showLogin();
        signInAll(note);
    }

    // ------------------------------------------------------------------ each emulator

    /** Reads each emulator's files (never its login's token), shows how each one stands, and tells the hub. */
    private void look() {
        List<EmulatorLogin.Emu> es = new ArrayList<>(emus);
        Boolean hc = hardcore;
        bg.execute(() -> {
            Map<String, EmulatorLogin.Look> out = EmulatorLogin.looks(this, es, hc, failed);
            main.post(() -> render(es, out));
            EmulatorLogin.report(this, es, out);
        });
    }

    private void render(List<EmulatorLogin.Emu> es, Map<String, EmulatorLogin.Look> looks) {
        View had = getCurrentFocus();
        int at = had == null ? -1 : list.indexOfChild(rowOf(had));
        String which = had != null && had.getTag() instanceof String ? (String) had.getTag() : null;
        list.removeAllViews();
        if (es.isEmpty()) {
            TextView t = text("None of the emulators Retro Cloud knows are on this device yet.", 13, MUTED, 400);
            list.addView(t, fill(0, 4, 0, 0));
        }
        for (EmulatorLogin.Emu e : es) list.addView(row(e, looks.get(e.id)), fill(0, 0, 0, 8));
        if (at >= 0 && at < list.getChildCount()) {   // the controller stays where it was
            View r = list.getChildAt(at), f = which == null ? null : r.findViewWithTag(which);
            if (f == null) f = r.findFocus() != null ? r.findFocus() : firstFocusable(r);
            if (f != null) f.requestFocus();
        }
    }

    private View rowOf(View v) {
        View r = v;
        while (r != null && r.getParent() != list) r = r.getParent() instanceof View ? (View) r.getParent() : null;
        return r;
    }

    private View firstFocusable(View v) {
        if (v.isFocusable() && v.getVisibility() == View.VISIBLE) return v;
        if (!(v instanceof ViewGroup)) return null;
        for (int i = 0; i < ((ViewGroup) v).getChildCount(); i++) {
            View f = firstFocusable(((ViewGroup) v).getChildAt(i));
            if (f != null) return f;
        }
        return null;
    }

    /** One emulator: its name and how it stands, a line of how-to, and its buttons. */
    private View row(EmulatorLogin.Emu e, EmulatorLogin.Look l) {
        LinearLayout r = new LinearLayout(this);
        r.setOrientation(LinearLayout.VERTICAL);
        r.setBackground(box(PANEL, LINE, 14));
        r.setPadding(px(12), px(10), px(12), px(10));
        LinearLayout top = new LinearLayout(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        TextView n = new TextView(this);
        n.setText(e.name);
        n.setTypeface(displaySemi);
        n.setTextSize(15);
        n.setTextColor(INK);
        n.setSingleLine(true);
        top.addView(n, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        if (l.check) {
            TextView tg = text("Needs a check", 10.5f, GOLD, 600);
            tg.setPadding(px(7), px(1), px(7), px(1));
            tg.setBackground(box(Color.TRANSPARENT, 0x59f0b95a, 99));
            LinearLayout.LayoutParams tl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            tl.leftMargin = px(8);
            top.addView(tg, tl);
        }
        r.addView(top);
        TextView s = text(l.state, 12.5f, l.color, 600);
        r.addView(s, fill(0, 3, 0, 0));
        if (l.how != null) {
            TextView h = text(l.how, 12, MUTED, 400);
            h.setLineSpacing(0, 1.15f);
            r.addView(h, fill(0, 4, 0, 0));
        }
        LinearLayout acts = new LinearLayout(this);
        acts.setGravity(Gravity.CENTER_VERTICAL);
        if (l.grant) acts.addView(tagged(button("Allow folder", PRIMARY), e.id + ".grant", v -> pick(e)), gap(8));
        if (l.open) {
            Intent open = getPackageManager().getLaunchIntentForPackage(e.pkg);
            if (open != null) acts.addView(tagged(button("Open it", l.grant ? PLAIN : PRIMARY), e.id + ".open", v -> startActivity(open)), gap(8));
        }
        if (l.tick) {
            boolean done = EmulatorLogin.ticked(prefs, e);
            TextView t = pill(done ? "✓ Done" : "Done");
            t.setSelected(done);
            acts.addView(tagged(t, e.id + ".tick", v -> {
                prefs.edit().putBoolean("cheevos.done." + e.id, !EmulatorLogin.ticked(prefs, e)).apply();
                look();
            }), gap(8));
        }
        if (acts.getChildCount() > 0) r.addView(acts, fill(0, 8, 0, 0));
        return r;
    }

    private View tagged(View v, String tag, View.OnClickListener go) {
        v.setTag(tag);
        v.setOnClickListener(go);
        return v;
    }

    /** Android's folder picker, opening where the emulator's folder should be; it's kept for every time after. */
    private void pick(EmulatorLogin.Emu e) {
        Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                | Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION | Intent.FLAG_GRANT_PREFIX_URI_PERMISSION);
        if (Build.VERSION.SDK_INT >= 26) i.putExtra(DocumentsContract.EXTRA_INITIAL_URI, EmulatorLogin.pickerStart(this, e));
        pending = e.id;
        try {
            startActivityForResult(i, PICK);
        } catch (Exception x) {
            say("This device has no folder picker.", BAD_INK);
        }
    }

    @Override
    protected void onActivityResult(int code, int result, Intent data) {
        super.onActivityResult(code, result, data);
        if (code != PICK) return;
        EmulatorLogin.Emu e = null;
        for (EmulatorLogin.Emu x : emus) if (x.id.equals(pending)) e = x;
        pending = null;
        Uri u = data == null ? null : data.getData();
        if (e == null || result != RESULT_OK || u == null) return;
        if (e.kind == EmulatorLogin.DOLPHIN && !EmulatorLogin.DOLPHIN_FILES.equals(u.getAuthority())) {
            say("That's not Dolphin's folder: tap Allow folder again and pick Dolphin in the picker's list (☰).", BAD_INK);
            return;
        }
        try {
            EmulatorLogin.keepTree(this, e, u);
        } catch (Exception x) {
            say("Android wouldn't let Retro Cloud keep that folder: " + x.getMessage(), BAD_INK);
            return;
        }
        failed.remove(e.id);
        EmulatorLogin.Emu got = e;
        if (token != null) signIn(java.util.Collections.singletonList(got), null);
        else if (e.kind == EmulatorLogin.DOLPHIN) askHub();   // Dolphin may have a login to offer
        look();
    }

    private void signInAll(String note) {
        signIn(emus, note);
    }

    /** Writes the login into each of these emulators it can reach; says how it went. */
    private void signIn(List<EmulatorLogin.Emu> which, String note) {
        String u = user, t = token;
        Boolean hc = hardcore;
        if (t == null || busy) {
            if (t == null) {
                say("Sign in to RetroAchievements first.", GOLD);
                formSay("Sign in to RetroAchievements first.", GOLD);
                userBox.requestFocus();
            }
            return;
        }
        busy = true;
        say("Signing in your emulators…", MUTED);
        List<EmulatorLogin.Emu> es = new ArrayList<>(which);
        bg.execute(() -> {
            EmulatorLogin.Signed got = EmulatorLogin.signIn(this, es, u, t, hc, failed);
            main.post(() -> {
                busy = false;
                StringBuilder sb = new StringBuilder(got.ok == 0 ? "No emulator signed in yet." : "Signed in " + got.ok + (got.ok == 1 ? " emulator" : " emulators") + " as " + u + ".");
                if (got.waiting > 0) sb.append(" ").append(got.waiting == 1 ? "One needs" : got.waiting + " need").append(" your OK for a folder, or opening once first: see below.");
                if (got.ra) sb.append(" RetroArch: start any game and look for the RetroAchievements sign-in message.");
                if (note != null) sb.append("\n").append(note);
                say(sb.toString(), got.ok > 0 ? OK_INK : GOLD);
                look();
            });
        });
    }

    private void formSay(String s, int color) {
        formWords.setText(s);
        formWords.setTextColor(color);
        formWords.setVisibility(s == null ? View.GONE : View.VISIBLE);
    }

    private void say(String s, int color) {
        allWords.setText(s);
        allWords.setTextColor(color);
        allWords.setVisibility(s == null ? View.GONE : View.VISIBLE);
    }

    // ------------------------------------------------------------------ the look (This device's)

    private int px(float v) {
        return Math.round(v * dp);
    }

    private TextView text(String s, float size, int color, int weight) {
        TextView t = new TextView(this);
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

    private static Drawable states(Drawable focusedOn, Drawable focused, Drawable pressed, Drawable on, Drawable normal) {
        StateListDrawable s = new StateListDrawable();
        s.addState(new int[]{android.R.attr.state_focused, android.R.attr.state_selected}, focusedOn);
        s.addState(new int[]{android.R.attr.state_focused}, focused);
        s.addState(new int[]{android.R.attr.state_pressed}, pressed);
        s.addState(new int[]{android.R.attr.state_selected}, on);
        s.addState(new int[]{}, normal);
        return s;
    }

    private TextView pill(String s) {
        TextView t = text(s, 12.5f, SOFT, 600);
        t.setTextColor(new ColorStateList(new int[][]{{android.R.attr.state_selected}, {}}, new int[]{ACCENT_INK, SOFT}));
        t.setGravity(Gravity.CENTER);
        t.setSingleLine(true);
        t.setPadding(px(11), px(6), px(11), px(6));
        t.setBackground(states(ring(ACCENT, 99), ring(RAISE, 99), box(0x1fffffff, LINE2, 99), box(ACCENT, ACCENT, 99), box(RAISE, LINE, 99)));
        t.setFocusable(true);
        t.setClickable(true);
        return t;
    }

    private static final int PLAIN = 0, PRIMARY = 1;

    private TextView button(String label, int kind) {
        TextView b = text(label, 13, kind == PRIMARY ? ACCENT_INK : INK, 600);
        b.setGravity(Gravity.CENTER);
        b.setMinHeight(px(36));
        b.setSingleLine(true);
        b.setEllipsize(TextUtils.TruncateAt.END);
        b.setPadding(px(14), px(6), px(14), px(6));
        int fillC = kind == PRIMARY ? ACCENT : RAISE, edge = kind == PRIMARY ? ACCENT : LINE2;
        b.setBackground(states(ring(fillC, 9), ring(fillC, 9), box(kind == PLAIN ? 0x17ffffff : fillC, 0x40ffffff, 9), box(fillC, edge, 9), box(fillC, edge, 9)));
        b.setFocusable(true);
        b.setClickable(true);
        return b;
    }

    private EditText input(String hint) {
        EditText e = new EditText(this);
        e.setHint(hint);
        e.setHintTextColor(MUTED);
        e.setTextColor(INK);
        e.setTextSize(14);
        e.setTypeface(body);
        e.setSingleLine(true);
        StateListDrawable sb = new StateListDrawable();
        sb.addState(new int[]{android.R.attr.state_focused}, ring(0x990e0c14, 11));
        sb.addState(new int[]{}, box(0x990e0c14, LINE2, 11));
        e.setBackground(sb);
        e.setPadding(px(11), px(9), px(11), px(9));
        return e;
    }

    private LinearLayout.LayoutParams fill(float l, float t, float r, float b) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(px(l), px(t), px(r), px(b));
        return lp;
    }

    private LinearLayout.LayoutParams gap(float right) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.rightMargin = px(right);
        return lp;
    }

    private LinearLayout panel() {
        LinearLayout p = new LinearLayout(this);
        p.setOrientation(LinearLayout.VERTICAL);
        p.setBackground(box(PANEL, LINE, 14));
        p.setPadding(px(12), px(10), px(12), px(12));
        return p;
    }

    private View build() {
        frame = new FrameLayout(this);
        frame.setBackgroundColor(BG);
        frame.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                Insets i = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(i.left, i.top, i.right, i.bottom);
            } else {
                v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return insets;
        });
        ScrollView sv = new ScrollView(this);
        sv.setFillViewport(true);
        frame.addView(sv, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        FrameLayout centre = new FrameLayout(this);
        sv.addView(centre, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(px(14), px(8), px(14), px(24));
        centre.addView(page, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL));
        fitWidth();

        // the head: back, the title, and what this is
        LinearLayout head = new LinearLayout(this);
        head.setGravity(Gravity.CENTER_VERTICAL);
        back = new ImageView(this);
        back.setImageResource(R.drawable.ic_back);
        back.setImageTintList(ColorStateList.valueOf(SOFT));
        back.setScaleType(ImageView.ScaleType.CENTER);
        back.setBackground(states(ring(RAISE, 10), ring(RAISE, 10), box(0x1fffffff, LINE2, 10), box(RAISE, LINE, 10), box(RAISE, LINE, 10)));
        back.setContentDescription("Back");
        back.setFocusable(true);
        back.setClickable(true);
        back.setOnClickListener(v -> finish());
        LinearLayout.LayoutParams bl = new LinearLayout.LayoutParams(px(34), px(34));
        bl.rightMargin = px(10);
        head.addView(back, bl);
        LinearLayout tb = new LinearLayout(this);
        tb.setOrientation(LinearLayout.VERTICAL);
        TextView title = new TextView(this);
        title.setText("Sign in my emulators");
        title.setTextColor(INK);
        title.setTextSize(19);
        title.setTypeface(displaySemi);
        title.setSingleLine(true);
        tb.addView(title);
        status = text("One RetroAchievements login for every emulator here", 11.5f, MUTED, 400);
        status.setSingleLine(true);
        status.setEllipsize(TextUtils.TruncateAt.END);
        tb.addView(status);
        head.addView(tb, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        page.addView(head, fill(0, 0, 0, 10));
        View line = new View(this);
        line.setBackgroundColor(LINE);
        LinearLayout.LayoutParams ll = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Math.max(1, px(1)));
        ll.bottomMargin = px(12);
        page.addView(line, ll);

        // the login: from the hub, typed once, or Dolphin's
        LinearLayout login = panel();
        signedAs = text("", 14, GOLD, 600);
        signedAs.setCompoundDrawablesRelativeWithIntrinsicBounds(R.drawable.ic_trophy, 0, 0, 0);
        signedAs.setCompoundDrawableTintList(ColorStateList.valueOf(GOLD));
        signedAs.setCompoundDrawablePadding(px(6));
        signedAs.setGravity(Gravity.CENTER_VERTICAL);
        signedAs.setVisibility(View.GONE);
        login.addView(signedAs, fill(0, 0, 0, 6));
        loginWords = text("", 12.5f, 0xffb9b2cc, 400);
        loginWords.setLineSpacing(0, 1.15f);
        login.addView(loginWords);
        form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        TextView formTitle = text("Sign in to RetroAchievements once", 14, INK, 600);
        form.addView(formTitle, fill(0, 10, 0, 0));
        userBox = input("RetroAchievements username");
        userBox.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        userBox.setImeOptions(EditorInfo.IME_ACTION_NEXT | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        if (Build.VERSION.SDK_INT >= 26) userBox.setAutofillHints(View.AUTOFILL_HINT_USERNAME);
        form.addView(userBox, fill(0, 8, 0, 0));
        passBox = input("Password");
        passBox.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        passBox.setTypeface(body);   // a password field drops to monospace otherwise
        passBox.setImeOptions(EditorInfo.IME_ACTION_DONE | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        passBox.setSaveEnabled(false);   // never in the screen's saved state
        if (Build.VERSION.SDK_INT >= 26) passBox.setAutofillHints(View.AUTOFILL_HINT_PASSWORD);
        passBox.setOnEditorActionListener((v, id, ev) -> {
            signIn();
            return true;
        });
        form.addView(passBox, fill(0, 8, 0, 0));
        LinearLayout fb = new LinearLayout(this);
        fb.setGravity(Gravity.CENTER_VERTICAL);
        signInBtn = button("Sign in", PRIMARY);
        signInBtn.setOnClickListener(v -> signIn());
        fb.addView(signInBtn, gap(8));
        form.addView(fb, fill(0, 10, 0, 0));
        dolphinBtn = button("", PLAIN);
        dolphinBtn.setOnClickListener(v -> useDolphin());
        dolphinBtn.setVisibility(View.GONE);
        form.addView(dolphinBtn, fill(0, 8, 0, 0));
        formWords = text("", 12.5f, MUTED, 400);
        formWords.setLineSpacing(0, 1.15f);
        formWords.setVisibility(View.GONE);
        form.addView(formWords, fill(0, 8, 0, 0));
        login.addView(form);
        page.addView(login, fill(0, 0, 0, 10));

        // before writing: an emulator left open writes its old settings back as it closes
        TextView warn = text("Close the emulators first: one that's still open puts its old settings back when it closes.", 12.5f, INK, 500);
        warn.setLineSpacing(0, 1.15f);
        warn.setBackground(box(0x24f0b95a, 0x59f0b95a, 14));
        warn.setPadding(px(12), px(10), px(12), px(10));
        page.addView(warn, fill(0, 0, 0, 10));

        allBtn = button("Sign in all", PRIMARY);
        allBtn.setOnClickListener(v -> signInAll(null));
        page.addView(allBtn, fill(0, 0, 0, 0));
        allWords = text("", 12.5f, MUTED, 400);
        allWords.setLineSpacing(0, 1.15f);
        allWords.setVisibility(View.GONE);
        page.addView(allWords, fill(2, 8, 2, 0));

        TextView each = text("Your emulators", 14, INK, 600);
        page.addView(each, fill(0, 16, 0, 8));
        list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        page.addView(list, fill(0, 0, 0, 0));
        return frame;
    }

    /** At most a comfortable reading width, centred (the Duo and tablets sideways). */
    private void fitWidth() {
        if (page == null) return;
        int w = getResources().getDisplayMetrics().widthPixels, most = px(680);
        FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) page.getLayoutParams();
        if (lp == null) return;
        lp.width = w > most ? most : ViewGroup.LayoutParams.MATCH_PARENT;
        page.setLayoutParams(lp);
    }

    /** Sideways, the system bars hide, as on This device. */
    private void hideBars(boolean hide) {
        getWindow().getDecorView();
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c == null) return;
            if (hide) {
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                c.hide(WindowInsets.Type.systemBars());
            } else {
                c.show(WindowInsets.Type.systemBars());
            }
        }
    }

    private void hideKeyboard() {
        ((InputMethodManager) getSystemService(INPUT_METHOD_SERVICE)).hideSoftInputFromWindow(frame.getWindowToken(), 0);
    }

    // ------------------------------------------------------------------ controller

    /** D-pad or stick moves, A presses what's ringed (in a text box: the keyboard), B goes back (out of a text box
     *  first). The Duo: L3 / R3 move the controller to the top screen and back, as on This device. */
    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        int src = e.getSource();
        boolean fromPad = (src & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                || (src & InputDevice.SOURCE_DPAD) == InputDevice.SOURCE_DPAD || (src & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK;
        if (DuoBus.ownBottom() == this) {
            int b = DuoScreen.button(e.getKeyCode());
            boolean stick = (src & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD || (src & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK;
            if (stick && (b == 10 || b == 11 || DuoBus.onTop() && b >= 0)) {
                if (e.getAction() == KeyEvent.ACTION_DOWN && (e.getRepeatCount() == 0 || b >= 12)) DuoBus.press(b);
                return true;
            }
        }
        if (fromPad) pad = true;
        int k = e.getKeyCode();
        boolean down = e.getAction() == KeyEvent.ACTION_DOWN, once = down && e.getRepeatCount() == 0;
        View f = getCurrentFocus();
        if (fromPad && f == null && down && k >= KeyEvent.KEYCODE_DPAD_UP && k <= KeyEvent.KEYCODE_DPAD_RIGHT) {
            View first = token == null ? userBox : allBtn;
            (first.isShown() ? first : back).requestFocus();
            return true;
        }
        switch (k) {
            case KeyEvent.KEYCODE_BUTTON_A:
                if (!once) return true;
                if (f instanceof EditText) ((InputMethodManager) getSystemService(INPUT_METHOD_SERVICE)).showSoftInput(f, 0);
                else if (f != null) f.performClick();
                return true;
            case KeyEvent.KEYCODE_BUTTON_B:
                if (!once) return true;
                if (f instanceof EditText) {
                    hideKeyboard();
                    (f == userBox ? passBox : signInBtn).requestFocus();
                } else {
                    finish();
                }
                return true;
            case KeyEvent.KEYCODE_BUTTON_X:
            case KeyEvent.KEYCODE_BUTTON_Y:
            case KeyEvent.KEYCODE_BUTTON_START:
                return true;
            default:
                return super.dispatchKeyEvent(e);
        }
    }

    @Override
    public boolean dispatchTouchEvent(android.view.MotionEvent e) {
        pad = false;
        return super.dispatchTouchEvent(e);
    }
}

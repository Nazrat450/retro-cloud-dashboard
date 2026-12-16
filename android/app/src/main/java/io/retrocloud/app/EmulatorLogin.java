package io.retrocloud.app;

import android.app.Activity;
import android.content.ContentResolver;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.UriPermission;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.DocumentsContract;
import android.provider.DocumentsContract.Document;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import static io.retrocloud.app.DeviceActivity.*;

/**
 * Sign in my emulators: one RetroAchievements login (the token RetroAchievements hands back for a password, never the
 * password itself) written into each emulator's own settings, where that emulator keeps it. Only through what Android
 * itself offers: a folder the person hands over once in Android's folder picker (Dolphin shares its own folder that
 * way), or All files access for the folders in shared storage. What no app can reach without root (DuckStation,
 * NetherSX2, melonDS, a Play Store RetroArch: their settings are in Android/data) is left for the person to sign in
 * once, with a button that opens it. Every file is merged: only the login's own lines change, everything else stays.
 */
final class EmulatorLogin {
    private EmulatorLogin() {}

    static final String DOLPHIN_FILES = "org.dolphinemu.dolphinemu.user";   // Dolphin's own DocumentsProvider
    static final String STORAGE = "com.android.externalstorage.documents";

    static final int DOLPHIN = 1, PPSSPP = 2, RETROARCH = 3, ARMSX2 = 4, MANUAL = 5, NO_RA = 6;
    static final String HOW = "Settings, Achievements: sign in with your RetroAchievements username and password";

    /** An emulator the screen knows: how its login is written (kind), and the one-line how-to for doing it by hand
     *  (hard: it has a Hardcore switch to set there too). */
    static final class Emu {
        final String id, name, how;
        final int kind;
        final String[] packages;
        boolean hard;
        String pkg;   // the one installed here

        Emu(String id, String name, int kind, String how, String... packages) {
            this.id = id;
            this.name = name;
            this.kind = kind;
            this.how = how;
            this.packages = packages;
        }

        Emu hard() {
            hard = true;
            return this;
        }

        /** The how-to, with "and set Hardcore on / off" when the person has picked one (null: leave it as it is). */
        String how(Boolean hardcore) {
            return hard && hardcore != null ? how + ", and set Hardcore " + (hardcore ? "on" : "off") : how;
        }
    }

    static List<Emu> all() {
        return Arrays.asList(
                new Emu("dolphin", "Dolphin", DOLPHIN, HOW, "org.dolphinemu.dolphinemu"),
                new Emu("ppsspp", "PPSSPP", PPSSPP, "Settings, Tools, Achievements: sign in with your RetroAchievements username and password",
                        "org.ppsspp.ppsspp", "org.ppsspp.ppssppgold"),
                new Emu("retroarch", "RetroArch", RETROARCH, "Settings, Achievements: switch them on. Then Settings, User, Accounts, "
                        + "RetroAchievements: your username and password", "com.retroarch.aarch64", "com.retroarch", "com.retroarch.ra32"),
                new Emu("armsx2", "ARMSX2", ARMSX2, HOW, "com.armsx2"),
                new Emu("duckstation", "DuckStation", MANUAL, HOW, "com.github.stenzek.duckstation").hard(),
                new Emu("nethersx2", "NetherSX2", MANUAL, HOW, "xyz.aethersx2.android").hard(),
                new Emu("melonds", "melonDS", MANUAL, "Settings, RetroAchievements: sign in with your RetroAchievements username and password",
                        "me.magnum.melonds", "me.magnum.melonds.nightly").hard(),
                new Emu("watermelonds", "WatermelonDS", MANUAL, "Settings, RetroAchievements: sign in with your RetroAchievements username and password",
                        "me.magnum.melondualds", "me.magnum.melondualds.nightly"),
                new Emu("azahar", "Azahar", NO_RA, null, "org.azahar_emu.azahar", "io.github.lime3ds.android"));
    }

    static String installer(Context c, String pkg) {
        try {
            if (Build.VERSION.SDK_INT >= 30) return c.getPackageManager().getInstallSourceInfo(pkg).getInstallingPackageName();
            return c.getPackageManager().getInstallerPackageName(pkg);
        } catch (Exception e) {
            return null;
        }
    }

    /** A RetroArch from the Play Store: it keeps everything in Android/data, so it's signed in by hand. */
    static boolean playStore(Context c, String pkg) {
        return pkg.contains("play") || "com.android.vending".equals(installer(c, pkg));
    }

    /** Whether this Dolphin shares its folder (its DocumentsProvider came in 2022; an older one has none). */
    static boolean dolphinShares(Context c) {
        return c.getPackageManager().resolveContentProvider(DOLPHIN_FILES, 0) != null;
    }

    static boolean allFiles() {
        return Build.VERSION.SDK_INT >= 30 && Environment.isExternalStorageManager();
    }

    // ------------------------------------------------------------------ folders

    /** A folder: on the device's storage (All files access), or one handed over in Android's folder picker. */
    interface Dir {
        /** A folder in it, made if `make` (else null when it isn't there). */
        Dir sub(String name, boolean make) throws IOException;

        /** A file's words, or null when there's no such file. */
        String read(String name) throws IOException;

        void write(String name, byte[] data) throws IOException;

        /** The folders in it, by name. */
        List<String> dirs() throws IOException;
    }

    static final class FileDir implements Dir {
        final File f;

        FileDir(File f) {
            this.f = f;
        }

        public Dir sub(String name, boolean make) throws IOException {
            File d = new File(f, name);
            if (!d.isDirectory() && (!make || !d.mkdirs())) {
                if (make) throw new IOException("couldn't make " + name);
                return null;
            }
            return new FileDir(d);
        }

        public String read(String name) throws IOException {
            File x = new File(f, name);
            return x.isFile() ? new String(Files.readAllBytes(x.toPath()), StandardCharsets.UTF_8) : null;
        }

        public void write(String name, byte[] data) throws IOException {
            Files.write(new File(f, name).toPath(), data);
        }

        public List<String> dirs() {
            List<String> out = new ArrayList<>();
            File[] in = f.listFiles();
            for (File x : in == null ? new File[0] : in) if (x.isDirectory()) out.add(x.getName());
            return out;
        }
    }

    /** A folder in a tree the person handed over (Android's Storage Access Framework). */
    static final class DocDir implements Dir {
        final ContentResolver cr;
        final Uri tree;
        final String id;

        DocDir(ContentResolver cr, Uri tree, String id) {
            this.cr = cr;
            this.tree = tree;
            this.id = id;
        }

        static DocDir of(Context c, Uri tree) {
            return new DocDir(c.getContentResolver(), tree, DocumentsContract.getTreeDocumentId(tree));
        }

        /** {document id, mime type} of the child with this name (the exact name first, else any case), or null. */
        private String[] child(String name) throws IOException {
            Uri kids = DocumentsContract.buildChildDocumentsUriUsingTree(tree, id);
            String[] loose = null;
            try (Cursor q = cr.query(kids, new String[]{Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE}, null, null, null)) {
                if (q == null) throw new IOException("the folder can't be read");
                while (q.moveToNext()) {
                    String n = q.getString(1);
                    if (name.equals(n)) return new String[]{q.getString(0), q.getString(2)};
                    if (loose == null && name.equalsIgnoreCase(n)) loose = new String[]{q.getString(0), q.getString(2)};
                }
            } catch (SecurityException e) {
                throw new IOException("Android took back the folder: allow it again");
            } catch (RuntimeException e) {
                throw new IOException("the folder can't be read");
            }
            return loose;
        }

        private Uri doc(String docId) {
            return DocumentsContract.buildDocumentUriUsingTree(tree, docId);
        }

        public Dir sub(String name, boolean make) throws IOException {
            String[] c = child(name);
            if (c != null && Document.MIME_TYPE_DIR.equals(c[1])) return new DocDir(cr, tree, c[0]);
            if (c != null || !make) {
                if (make) throw new IOException(name + " is a file, not a folder");
                return null;
            }
            Uri made;
            try {
                made = DocumentsContract.createDocument(cr, doc(id), Document.MIME_TYPE_DIR, name);
            } catch (Exception e) {
                made = null;
            }
            if (made == null) throw new IOException("couldn't make " + name);
            return new DocDir(cr, tree, DocumentsContract.getDocumentId(made));
        }

        public String read(String name) throws IOException {
            String[] c = child(name);
            if (c == null || Document.MIME_TYPE_DIR.equals(c[1])) return null;
            try (InputStream in = cr.openInputStream(doc(c[0]))) {
                if (in == null) throw new IOException("couldn't read " + name);
                return Hub.read(in);
            } catch (SecurityException e) {
                throw new IOException("Android took back the folder: allow it again");
            }
        }

        public void write(String name, byte[] data) throws IOException {
            String[] c = child(name);
            if (c != null && Document.MIME_TYPE_DIR.equals(c[1])) throw new IOException(name + " is a folder");
            Uri to;
            if (c != null) {
                to = doc(c[0]);
            } else {
                try {
                    // octet-stream: the name stays exactly as given (a text type would get ".txt" added)
                    to = DocumentsContract.createDocument(cr, doc(id), "application/octet-stream", name);
                } catch (Exception e) {
                    to = null;
                }
                if (to == null) throw new IOException("couldn't make " + name);
            }
            try (OutputStream out = cr.openOutputStream(to, "wt")) {   // "wt": the old file's tail doesn't linger
                if (out == null) throw new IOException("couldn't write " + name);
                out.write(data);
            } catch (SecurityException e) {
                throw new IOException("Android took back the folder: allow it again");
            }
        }

        public List<String> dirs() throws IOException {
            List<String> out = new ArrayList<>();
            Uri kids = DocumentsContract.buildChildDocumentsUriUsingTree(tree, id);
            try (Cursor q = cr.query(kids, new String[]{Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE}, null, null, null)) {
                while (q != null && q.moveToNext()) if (Document.MIME_TYPE_DIR.equals(q.getString(1))) out.add(q.getString(0));
            } catch (RuntimeException e) {
                throw new IOException("the folder can't be read");
            }
            return out;
        }
    }

    // ------------------------------------------------------------------ the folders handed over

    private static String treeKey(Emu e) {
        return "cheevos.tree." + e.id;
    }

    /** The folder the person handed over for this emulator, while Android still lets the app use it. */
    static Uri tree(Context c, Emu e) {
        String s = Hub.prefs(c).getString(treeKey(e), null);
        if (s == null) return null;
        Uri u = Uri.parse(s);
        for (UriPermission p : c.getContentResolver().getPersistedUriPermissions())
            if (p.getUri().equals(u) && p.isReadPermission() && p.isWritePermission()) return u;
        return null;
    }

    /** Keeps a folder handed over (Android remembers it across restarts), letting go of the one before. */
    static void keepTree(Context c, Emu e, Uri u) {
        int rw = android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION | android.content.Intent.FLAG_GRANT_WRITE_URI_PERMISSION;
        c.getContentResolver().takePersistableUriPermission(u, rw);
        String was = Hub.prefs(c).getString(treeKey(e), null);
        if (was != null && !was.equals(u.toString())) {
            try {
                c.getContentResolver().releasePersistableUriPermission(Uri.parse(was), rw);
            } catch (Exception ignored) { /* already gone */ }
        }
        Hub.prefs(c).edit().putString(treeKey(e), u.toString()).apply();
    }

    /** Where the folder picker opens for this emulator. */
    static Uri pickerStart(Context c, Emu e) {
        if (e.kind == DOLPHIN) return DocumentsContract.buildRootUri(DOLPHIN_FILES, "root");
        String rel = e.kind == RETROARCH ? "RetroArch" : "PSP";
        if (e.kind == ARMSX2 || e.kind == PPSSPP) {   // where Set up this device put it, when it's there
            for (File f : candidates(c, e)) {
                String in = Environment.getExternalStorageDirectory().getAbsolutePath() + "/";
                if (f.isDirectory() && f.getAbsolutePath().startsWith(in)) {
                    rel = f.getAbsolutePath().substring(in.length());
                    break;
                }
            }
        }
        return DocumentsContract.buildDocumentUri(STORAGE, "primary:" + rel);
    }

    /** The folders in shared storage an emulator's settings may be in (Set up this device's place first). */
    private static List<File> candidates(Context c, Emu e) {
        File ext = Environment.getExternalStorageDirectory();
        File root = new File(Hub.prefs(c).getString("setup.root", new File(ext, "Retro Cloud").getAbsolutePath()));
        if (e.kind == PPSSPP) return Arrays.asList(new File(root, "Saves/PSP/PSP"), new File(ext, "PSP"));
        if (e.kind == ARMSX2) return Arrays.asList(new File(root, "Saves/PS2"), new File(ext, "ARMSX2"), new File(ext, "armsx2"));
        if (e.kind == RETROARCH) return Arrays.asList(RetroArchSetup.RA);
        return new ArrayList<>();
    }

    /** The place to write in a folder handed over (or found): Dolphin's user folder, the PSP folder (the one with
     *  SYSTEM in it, or its parent), the RetroArch folder, ARMSX2's data folder (with PCSX2-Android.ini). Null: the
     *  emulator's settings aren't in it. */
    static Dir resolve(Emu e, Dir top) throws IOException {
        if (top == null) return null;
        switch (e.kind) {
            case PPSSPP:
                if (top.sub("SYSTEM", false) != null) return top;
                Dir psp = top.sub("PSP", false);
                return psp != null && psp.sub("SYSTEM", false) != null ? psp : null;
            case ARMSX2:
                if (top.read("PCSX2-Android.ini") != null) return top;
                Dir inis = top.sub("inis", false);
                return inis != null && inis.read("PCSX2-Android.ini") != null ? top : null;
            default:
                return top;
        }
    }

    /** Where this emulator's login goes on this device, or null: not reachable yet (a folder to hand over, or the
     *  emulator not started once). All files access finds the shared-storage ones without asking. */
    static Dir place(Context c, Emu e) throws IOException {
        if (e.kind != DOLPHIN && allFiles()) {
            File best = null;
            for (File f : candidates(c, e)) {
                File mark = e.kind == PPSSPP ? new File(f, "SYSTEM/ppsspp.ini") : e.kind == ARMSX2 ? armsIni(f) : f;
                if (mark != null && mark.exists() && (best == null || mark.lastModified() > best.lastModified())) best = mark;
            }
            if (best != null) {
                File at = e.kind == PPSSPP ? best.getParentFile().getParentFile() : e.kind == ARMSX2 ? armsRoot(best) : best;
                return new FileDir(at);
            }
        }
        Uri t = tree(c, e);
        return t == null ? null : resolve(e, DocDir.of(c, t));
    }

    private static File armsIni(File root) {
        File top = new File(root, "PCSX2-Android.ini"), in = new File(root, "inis/PCSX2-Android.ini");
        return top.isFile() ? top : in.isFile() ? in : null;
    }

    private static File armsRoot(File ini) {
        File p = ini.getParentFile();
        return p.getName().equals("inis") ? p.getParentFile() : p;
    }

    // ------------------------------------------------------------------ ini files

    /** An ini file with keys set in one section: every other line as it was, each key replaced where it is (or added
     *  at the end of its section, or the section added at the end). Keys as "Key = Value". */
    static String ini(String old, String section, String[][] keys) {
        boolean bom = old != null && old.startsWith("﻿");
        String body = old == null ? "" : bom ? old.substring(1) : old;
        String nl = body.contains("\r\n") ? "\r\n" : "\n";
        List<String> lines = new ArrayList<>(body.isEmpty() ? new ArrayList<>() : Arrays.asList(body.split("\r?\n", -1)));
        if (!lines.isEmpty() && lines.get(lines.size() - 1).isEmpty()) lines.remove(lines.size() - 1);
        List<String> out = new ArrayList<>();
        Set<String> done = new HashSet<>();
        boolean in = false, seen = false;
        for (String line : lines) {
            String t = line.trim();
            if (t.startsWith("[") && t.endsWith("]")) {
                if (in) missing(out, keys, done);
                in = t.substring(1, t.length() - 1).trim().equalsIgnoreCase(section);
                seen |= in;
                out.add(line);
                continue;
            }
            int eq = t.indexOf('=');
            String[] mine = in && eq > 0 ? key(keys, t.substring(0, eq).trim()) : null;
            if (mine == null) {
                out.add(line);
            } else if (done.add(mine[0].toLowerCase(Locale.ROOT))) {
                out.add(mine[0] + " = " + mine[1]);
            }   // a second copy of one of ours goes
        }
        if (in) missing(out, keys, done);
        if (!seen) {
            if (!out.isEmpty() && !out.get(out.size() - 1).trim().isEmpty()) out.add("");
            out.add("[" + section + "]");
            missing(out, keys, done);
        }
        return (bom ? "﻿" : "") + String.join(nl, out) + nl;
    }

    private static String[] key(String[][] keys, String k) {
        for (String[] x : keys) if (x[0].equalsIgnoreCase(k)) return x;
        return null;
    }

    /** The keys not in the section yet, after its last line (before the blank lines ahead of the next one). */
    private static void missing(List<String> out, String[][] keys, Set<String> done) {
        int at = out.size();
        while (at > 0 && out.get(at - 1).trim().isEmpty()) at--;
        for (String[] x : keys) if (done.add(x[0].toLowerCase(Locale.ROOT))) out.add(at++, x[0] + " = " + x[1]);
    }

    /** A key's value in a section of an ini file, or "". */
    static String iniGet(String text, String section, String k) {
        if (text == null) return "";
        boolean in = false;
        for (String line : text.replace("﻿", "").split("\r?\n")) {
            String t = line.trim();
            if (t.startsWith("[") && t.endsWith("]")) in = t.substring(1, t.length() - 1).trim().equalsIgnoreCase(section);
            else if (in && t.indexOf('=') > 0 && t.substring(0, t.indexOf('=')).trim().equalsIgnoreCase(k))
                return t.substring(t.indexOf('=') + 1).trim();
        }
        return "";
    }

    /** A RetroArch .cfg with keys set: every other line kept, ours replaced (as RetroArchSetup writes them). */
    static String cfg(String old, String[][] keys) {
        StringBuilder sb = new StringBuilder();
        for (String line : old == null ? new String[0] : old.split("\r?\n")) {
            if (line.trim().isEmpty() || key(keys, line.split("=", 2)[0].trim()) != null) continue;
            sb.append(line.trim()).append("\n");
        }
        for (String[] x : keys) sb.append(x[0]).append(" = \"").append(x[1]).append("\"\n");
        return sb.toString();
    }

    static String cfgGet(String text, String k) {
        for (String line : text == null ? new String[0] : text.split("\r?\n")) {
            String[] kv = line.split("=", 2);
            if (kv.length == 2 && kv[0].trim().equals(k)) return kv[1].trim().replaceAll("^\"|\"$", "");
        }
        return "";
    }

    // ------------------------------------------------------------------ RetroArch's cores

    /** The cores that get the login even before RetroArch has made their folder (the library names RetroArch uses
     *  for config/<core>/; the Dolphin core's is "dolphin-emu"). */
    static final String[] CORES = {"mGBA", "melonDS", "melonDS DS", "Gambatte", "SameBoy", "Mupen64Plus-Next", "ParaLLEl N64",
            "PCSX-ReARMed", "SwanStation", "Beetle PSX HW", "Snes9x", "Mesen", "Nestopia", "FCEUmm", "Genesis Plus GX", "PicoDrive",
            "PPSSPP", "dolphin-emu", "Flycast", "DeSmuME", "VBA-M"};

    private static Set<String> cores(Dir config) throws IOException {
        Set<String> out = new LinkedHashSet<>(Arrays.asList(CORES));
        for (String d : config.dirs()) if (!d.startsWith(".") && !d.equalsIgnoreCase("remaps")) out.add(d);
        return out;
    }

    // ------------------------------------------------------------------ signed in?

    /** Who the emulator is signed in as, from its own files, or null. Never the token. */
    static String signedIn(Emu e, Dir d) throws IOException {
        switch (e.kind) {
            case DOLPHIN: {
                Dir cfg = d.sub("Config", false);
                String s = cfg == null ? null : cfg.read("RetroAchievements.ini");
                String u = iniGet(s, "Achievements", "Username");
                return !u.isEmpty() && !iniGet(s, "Achievements", "ApiToken").isEmpty() ? u : null;
            }
            case PPSSPP: {
                Dir sys = d.sub("SYSTEM", false);
                String u = sys == null ? "" : iniGet(sys.read("ppsspp.ini"), "Achievements", "AchievementsUserName");
                String t = u.isEmpty() ? null : sys.read("ppsspp_retroachievements.dat");
                return t != null && !t.trim().isEmpty() ? u : null;
            }
            case RETROARCH: {
                Dir config = d.sub("config", false);
                if (config == null) return null;
                String user = null;
                for (String core : config.dirs()) {   // every core folder there is: each one has to have it
                    if (core.startsWith(".") || core.equalsIgnoreCase("remaps")) continue;
                    Dir cd = config.sub(core, false);
                    String s = cd == null ? null : cd.read(core + ".cfg");
                    String u = cfgGet(s, "cheevos_username");
                    if (u.isEmpty() || cfgGet(s, "cheevos_token").isEmpty()) return null;
                    user = u;
                }
                return user;
            }
            case ARMSX2: {
                String s = d.read("achievements.ini");
                String u = iniGet(s, "Achievements", "Username");
                return !u.isEmpty() && !iniGet(s, "Achievements", "Token").isEmpty() ? u : null;
            }
            default:
                return null;
        }
    }

    /** Why the login can't go in yet even with the folder ("Open it once first"), or null. */
    static boolean notStarted(Emu e, Dir d) throws IOException {
        return e.kind == DOLPHIN && d.sub("Config", false) == null;
    }

    /** Dolphin's own login, when it's signed in there: {user, token}, or null. */
    static String[] dolphinLogin(Context c, Emu dolphin) {
        try {
            Uri t = tree(c, dolphin);
            Dir cfg = t == null ? null : DocDir.of(c, t).sub("Config", false);
            String s = cfg == null ? null : cfg.read("RetroAchievements.ini");
            String u = iniGet(s, "Achievements", "Username"), k = iniGet(s, "Achievements", "ApiToken");
            return u.isEmpty() || k.isEmpty() ? null : new String[]{u, k};
        } catch (IOException e) {
            return null;
        }
    }

    // ------------------------------------------------------------------ writing it

    private static byte[] utf8(String s) {
        return s.getBytes(StandardCharsets.UTF_8);
    }

    /** The keys, with one more on the end when it isn't null. */
    private static String[][] plus(String[][] keys, String k, String v) {
        if (v == null) return keys;
        String[][] out = Arrays.copyOf(keys, keys.length + 1);
        out[keys.length] = new String[]{k, v};
        return out;
    }

    /** Hardcore as an emulator writes it: "True" / "False" (or lower case), null to leave it as it is. */
    private static String hc(Boolean hardcore, boolean lower) {
        if (hardcore == null) return null;
        String v = hardcore ? "True" : "False";
        return lower ? v.toLowerCase(Locale.ROOT) : v;
    }

    /** A file written only when its words change. 1: written; 0: it had them already. */
    private static int put(Dir d, String name, String old, String now) throws IOException {
        if (now.equals(old)) return 0;
        d.write(name, utf8(now));
        return 1;
    }

    /** Writes the login into the emulator's own files, and Hardcore on or off unless it's null (left as it is). A file
     *  that has them already isn't touched. Returns how many files changed (0: it was signed in like that already). */
    static int write(Emu e, Dir d, String user, String token, Boolean hardcore) throws IOException {
        switch (e.kind) {
            case DOLPHIN: {
                Dir cfg = d.sub("Config", true);
                String old = cfg.read("RetroAchievements.ini");
                return put(cfg, "RetroAchievements.ini", old, ini(old, "Achievements",
                        plus(new String[][]{{"Enabled", "True"}, {"Username", user}, {"ApiToken", token}}, "HardcoreEnabled", hc(hardcore, false))));
            }
            case PPSSPP: {
                Dir sys = d.sub("SYSTEM", true);
                int n = put(sys, "ppsspp_retroachievements.dat", sys.read("ppsspp_retroachievements.dat"), token);   // the token alone, no newline
                String old = sys.read("ppsspp.ini");
                return n + put(sys, "ppsspp.ini", old, ini(old, "Achievements",
                        plus(new String[][]{{"AchievementsEnable", "True"}, {"AchievementsUserName", user}}, "AchievementsChallengeMode", hc(hardcore, false))));
            }
            case RETROARCH: {
                Dir config = d.sub("config", true);
                String[][] keys = plus(new String[][]{{"cheevos_enable", "true"}, {"cheevos_username", user}, {"cheevos_token", token}},
                        "cheevos_hardcore_mode_enable", hc(hardcore, true));
                int n = 0;
                for (String core : cores(config)) {
                    Dir cd = config.sub(core, true);
                    String old = cd.read(core + ".cfg");
                    n += put(cd, core + ".cfg", old, cfg(old, keys));
                }
                return n;
            }
            case ARMSX2: {
                // the login in <data folder>/achievements.ini (ARMSX2's secrets file), switched on in its settings
                String old = d.read("achievements.ini");
                int n = put(d, "achievements.ini", old, ini(old, "Achievements", new String[][]{{"Username", user}, {"Token", token}}));
                Dir at = d.read("PCSX2-Android.ini") != null ? d : d.sub("inis", false);
                if (at != null) {
                    String was = at.read("PCSX2-Android.ini");
                    n += put(at, "PCSX2-Android.ini", was, ini(was, "Achievements", plus(new String[][]{{"Enabled", "true"}}, "ChallengeMode", hc(hardcore, true))));
                }
                return n;
            }
            default:
                return 0;
        }
    }

    // ------------------------------------------------------------------ RetroAchievements itself

    static final class Refused extends IOException {
        Refused(String why) {
            super(why);
        }
    }

    /**
     * Signs in to RetroAchievements with the person's password, straight from the device (the hub never sees it), and
     * returns {user, token}. The password is only in this request: never kept, never logged.
     */
    static String[] login(Context c, String user, String password) throws IOException {
        String version;
        try {
            version = c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionName;
        } catch (Exception e) {
            version = "1";
        }
        HttpURLConnection h = (HttpURLConnection) new URL("https://retroachievements.org/dorequest.php").openConnection();
        try {
            h.setConnectTimeout(20000);
            h.setReadTimeout(30000);
            h.setRequestMethod("POST");
            h.setDoOutput(true);
            h.setRequestProperty("User-Agent", "RetroCloud/" + version + " (Android)");
            h.setRequestProperty("Content-Type", "application/x-www-form-urlencoded");
            String form = "r=login2&u=" + URLEncoder.encode(user, "UTF-8") + "&p=" + URLEncoder.encode(password, "UTF-8");
            try (OutputStream o = h.getOutputStream()) {
                o.write(utf8(form));
            }
            int code = h.getResponseCode();
            InputStream in = code < 400 ? h.getInputStream() : h.getErrorStream();
            if (in == null) throw new IOException("RetroAchievements isn't answering (" + code + ")");
            JSONObject a;
            try {
                a = new JSONObject(Hub.read(in));
            } catch (JSONException e) {
                throw new IOException("RetroAchievements isn't answering properly (" + code + ")");
            }
            if (!a.optBoolean("Success")) {
                String why = a.isNull("Error") ? "" : a.optString("Error");
                throw new Refused(why.isEmpty() ? "RetroAchievements didn't accept that username and password." : why);
            }
            String u = a.optString("User", user), t = a.isNull("Token") ? "" : a.optString("Token");
            if (t.isEmpty()) throw new IOException("RetroAchievements didn't send a login back");
            return new String[]{u, t};
        } finally {
            h.disconnect();
        }
    }

    /** "Done" ticks for the emulators signed in by hand. */
    static boolean ticked(SharedPreferences p, Emu e) {
        return p.getBoolean("cheevos.done." + e.id, false);
    }

    // ------------------------------------------------------------------ Sign in all (the screen's button, and by itself)

    /** The emulators Retro Cloud knows that are on this device, each with the package installed. */
    static List<Emu> installed(Context c) {
        List<Emu> out = new ArrayList<>();
        for (Emu e : all()) {
            for (String p : e.packages) if (e.pkg == null && SetupActivity.has(c, p)) e.pkg = p;
            if (e.pkg != null) out.add(e);
        }
        return out;
    }

    /** How Sign in all went: written (ok), of those how many had anything to change (changed), and how many wait on
     *  the person (a folder to hand over, or the emulator to open once). */
    static final class Signed {
        int ok, changed, waiting;
        boolean ra;   // RetroArch among them: worth a look in a game
    }

    /**
     * Sign in all (call off the main thread): the login written into each of these emulators that's reachable now,
     * without asking anything (a folder handed over before, or All files access). The ones signed in by hand, and the
     * ones whose folder isn't handed over yet, are left for the person. failed: why each one that went wrong didn't.
     */
    static Signed signIn(Context c, List<Emu> es, String user, String token, Boolean hardcore, Map<String, String> failed) {
        Signed s = new Signed();
        for (Emu e : es) {
            if (e.kind == MANUAL || e.kind == NO_RA) continue;
            if (e.kind == RETROARCH && playStore(c, e.pkg)) continue;
            if (e.kind == DOLPHIN && !dolphinShares(c)) continue;
            try {
                Dir d = place(c, e);
                if (d == null || notStarted(e, d)) {
                    s.waiting++;
                    continue;
                }
                if (write(e, d, user, token, hardcore) > 0) s.changed++;
                failed.remove(e.id);
                s.ok++;
                s.ra |= e.kind == RETROARCH;
            } catch (Exception x) {
                failed.put(e.id, x.getMessage() == null ? x.getClass().getSimpleName() : x.getMessage());
            }
        }
        return s;
    }

    /** How one emulator stands (code: the same for the hub's report), with the screen's words and buttons for it. */
    static final class Look {
        String state, how, code = "failed", who;
        int color = MUTED;
        boolean grant, open, tick, check;
    }

    /** How each emulator stands, from its own files (never its login's token). Call off the main thread. */
    static Map<String, Look> looks(Context c, List<Emu> es, Boolean hardcore, Map<String, String> failed) {
        Map<String, Look> out = new HashMap<>();
        for (Emu e : es) out.put(e.id, look(c, e, hardcore, failed));
        return out;
    }

    private static Look look(Context c, Emu e, Boolean hardcore, Map<String, String> failed) {
        Look l = new Look();
        int kind = e.kind;
        if (kind == RETROARCH && playStore(c, e.pkg)) kind = MANUAL;
        if (kind == DOLPHIN && !dolphinShares(c)) {
            kind = MANUAL;
            l.how = "This Dolphin is too old to share its folder (update it), or sign in by hand: " + e.how + ".";
        }
        if (kind == NO_RA) {
            l.state = "No RetroAchievements on 3DS";
            l.code = "no achievements";
            return l;
        }
        if (kind == MANUAL) return manual(c, e, l, hardcore);
        String why = failed.get(e.id);
        l.check = e.kind == RETROARCH;   // RetroArch takes it from per-core files: worth a look in a game
        try {
            Dir d = place(c, e);
            if (d == null) return reach(c, e, l);
            String who = signedIn(e, d);
            if (why != null) {
                l.state = "Couldn't write (" + why + ")";
                l.color = BAD_INK;
            } else if (who != null) {
                l.state = "✓ Signed in as " + who;
                l.color = OK_INK;
                l.code = "signed in";
                l.who = who;
                if (e.kind == RETROARCH) {
                    l.how = "Needs a check on this device: start any game in RetroArch and look for the RetroAchievements "
                            + "sign-in message at the bottom.";
                }
            } else if (notStarted(e, d)) {
                l.state = "Open it once first";
                l.code = "not opened yet";
                l.color = GOLD;
                l.open = true;
                l.how = "Start " + e.name + " once (it makes its settings folder), close it, then come back.";
            } else {
                l.state = "Ready: Sign in all signs it in";
                l.code = "ready";
                l.color = SOFT;
            }
        } catch (Exception x) {
            l.state = "Couldn't write (" + x.getMessage() + ")";
            l.color = BAD_INK;
            l.grant = true;
        }
        return l;
    }

    /** An emulator whose folder isn't reachable yet: what to hand over, or start it once. */
    private static Look reach(Context c, Emu e, Look l) {
        boolean granted = tree(c, e) != null;
        if (e.kind == RETROARCH && allFiles() && !RetroArchSetup.RA.isDirectory()) {
            l.state = "Open it once first";
            l.code = "not opened yet";
            l.color = GOLD;
            l.open = true;
            l.how = "Start RetroArch once (it makes its RetroArch folder), close it, then come back.";
            return l;
        }
        l.grant = true;
        l.color = GOLD;
        // a folder handed over that isn't the emulator's (PPSSPP, ARMSX2) is a failed write; otherwise a folder to hand over
        l.code = granted && e.kind != DOLPHIN && e.kind != RETROARCH ? "failed" : "needs folder";
        switch (e.kind) {
            case DOLPHIN:
                l.state = "Needs your OK for its folder";
                l.how = "Tap Allow folder: Dolphin shows up in the picker's list (☰). Pick it, then Use this folder and Allow.";
                break;
            case PPSSPP:
                l.state = granted ? "Couldn't write (no PSP/SYSTEM folder in the folder you picked)" : "Needs your OK for its folder";
                if (granted) l.color = BAD_INK;
                l.how = "Pick the PSP folder PPSSPP uses (the one with SYSTEM in it). If its memory stick is still inside Android/data: "
                        + "In PPSSPP: Settings, System, Memory Stick folder: pick a folder in normal storage, then come back.";
                break;
            case RETROARCH:
                l.state = "Needs your OK for its folder";
                l.how = "Pick the RetroArch folder in your internal storage.";
                break;
            default:   // ARMSX2: its data folder, or by hand when it can't be found
                l.state = granted ? "Couldn't write (no PCSX2-Android.ini in the folder you picked)" : "Needs your OK for its folder";
                if (granted) l.color = BAD_INK;
                l.how = "Pick the data folder you gave ARMSX2 (it has PCSX2-Android.ini in it). Its data still in Android/data? "
                        + "Then sign in by hand: " + e.how + ".";
                l.open = true;
                l.tick = granted;
                if (granted && ticked(Hub.prefs(c), e)) {
                    l.state = "✓ Signed in (you ticked it)";
                    l.color = OK_INK;
                    l.code = "manual done";
                }
        }
        return l;
    }

    private static Look manual(Context c, Emu e, Look l, Boolean hardcore) {
        boolean done = ticked(Hub.prefs(c), e);
        l.state = done ? "✓ Signed in (you ticked it)" : "Manual: open it";
        l.color = done ? OK_INK : MUTED;
        l.code = done ? "manual done" : "manual";
        if (l.how == null) l.how = "Android keeps its settings where no other app can reach them, so sign in there once: " + e.how(hardcore) + ".";
        l.open = true;
        l.tick = true;
        return l;
    }

    // the last report the hub took (each emulator's state), so the same one isn't sent again while the app runs
    private static volatile String reported;

    /** Tells the hub how each emulator here stands (for the dashboard): its name, state and who it's signed in as.
     *  Never the token. Quiet: anything wrong is just no report, and it's sent again the next time. */
    static void report(Context c, List<Emu> es, Map<String, Look> looks) {
        String device = deviceId(c);
        if (device == null) return;   // never set up with Set up this device: the hub doesn't know it
        try {
            JSONArray list = new JSONArray();
            for (Emu e : es) {
                Look l = looks.get(e.id);
                list.put(new JSONObject().put("name", e.name).put("state", l.code).put("user", l.who == null ? JSONObject.NULL : l.who));
            }
            JSONObject body = new JSONObject().put("device", device).put("emulators", list);
            String sig = body.toString();
            if (sig.equals(reported)) return;
            Hub.post(c, "/api/device/ra/status", body);
            reported = sig;
        } catch (Exception ignored) {
            // an older hub, signed out or offline: no report this time
        }
    }

    /** The id this device registered with (/api/device/register): its Syncthing device id, kept by Set up this
     *  device, else asked of Syncthing-Fork with the key it was set up with. Null: never set up. */
    private static String deviceId(Context c) {
        SharedPreferences p = Hub.prefs(c);
        String me = p.getString("setup.device", null);
        if (me != null) return me;
        String key = p.getString("setup.stkey", null);
        if (key == null || key.isEmpty()) return null;
        try {
            me = new Syncthing(key).myId();
            p.edit().putString("setup.device", me).apply();
            return me;
        } catch (Exception e) {
            return null;
        }
    }

    // ------------------------------------------------------------------ signed in again by itself

    private static final ExecutorService bg = Executors.newSingleThreadExecutor();
    private static final long AGAIN = 10 * 60_000L;
    private static long triedAt;   // the last look, on the main thread: at most one every AGAIN

    /**
     * This device or the Duo's screen came to the front: when the person's kept login (or its Hardcore) has changed
     * since this device's emulators were last signed in with it (a newly set-up device too), Sign in all again, by
     * itself, for the ones that need nobody. Then the hub hears how each stands (the ones still waiting on the person
     * show on the dashboard, so there's no asking here), and a line says how many changed. At most every 10 minutes;
     * anything wrong is quiet.
     */
    static void again(Activity a) {
        long now = System.currentTimeMillis();
        if (now - triedAt < AGAIN || Hub.key(a) == null || Hub.prefs(a).getString("setup.device", null) == null) return;
        triedAt = now;
        Context app = a.getApplicationContext();
        bg.execute(() -> {
            int n;
            try {
                n = resign(app);
            } catch (Exception quiet) {
                return;   // an older hub, signed out or offline: the next time
            }
            if (n > 0) new Handler(Looper.getMainLooper()).post(() -> {
                if (!a.isFinishing() && !a.isDestroyed())
                    Toast.makeText(a, "Signed " + n + (n == 1 ? " emulator" : " emulators") + " in to RetroAchievements", Toast.LENGTH_LONG).show();
            });
        });
    }

    /** The work of again: how many emulators changed. The stamp is when the login was kept on the hub and
     *  its Hardcore ("<at>|<hardcore>"), noted once they're signed in with it. */
    private static int resign(Context c) throws IOException, JSONException {
        JSONObject a = Hub.get(c, "/api/device/ra/connect");
        String user = a.isNull("user") ? "" : a.optString("user"), token = a.isNull("token") ? "" : a.optString("token");
        if (token.isEmpty() || user.isEmpty()) return 0;
        Boolean hardcore = a.has("hardcore") && !a.isNull("hardcore") ? a.optBoolean("hardcore") : null;
        String stamp = (a.isNull("at") ? "null" : String.valueOf(a.optLong("at"))) + "|" + hardcore;
        SharedPreferences p = Hub.prefs(c);
        if (stamp.equals(p.getString("cheevos.stamp", null))) return 0;
        List<Emu> es = installed(c);
        Map<String, String> failed = new HashMap<>();
        Signed s = signIn(c, es, user, token, hardcore, failed);
        p.edit().putString("cheevos.stamp", stamp).apply();
        report(c, es, looks(c, es, hardcore, failed));
        return s.changed;
    }
}

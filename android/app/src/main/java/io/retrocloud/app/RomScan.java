package io.retrocloud.app;

import android.content.Context;
import android.os.Build;
import android.os.Environment;
import android.os.storage.StorageManager;
import android.os.storage.StorageVolume;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Finds the console folders already on this device (internal storage and SD cards), by the folder names the
 * dashboard sends (ROMs/GBA, Roms/psx, Games/N64...), and the games in them. A folder counts when it has a game in it,
 * or when it sits in a folder named like ROMs or Games (so a new, empty ROMs/PS2 counts, but an emulator's own
 * dolphin-emu/GC folder of memory cards doesn't).
 */
final class RomScan {
    private RomScan() {}

    static final class Console {
        String id, name, shortName;
        int color;
        final Set<String> ext = new HashSet<>();
        final Set<String> folders = new HashSet<>();
        /** Every folder found for it, and the one downloads go to. */
        final List<File> places = new ArrayList<>();
        File dest;
        /** The games already on the device, in any of its folders. */
        final List<File> roms = new ArrayList<>();
    }

    /** Cartridge games are often kept zipped on Android; disc games never are. */
    private static final Set<String> CARTS = new HashSet<>(Arrays.asList("nds", "gba", "gbc", "gb", "n64", "snes", "nes", "smd", "sms", "gg"));
    private static final Set<String> SKIP = new HashSet<>(Arrays.asList("android", "dcim", "pictures", "movies", "music",
            "notifications", "alarms", "ringtones", "podcasts", "audiobooks", "recordings", "screenshots", "documents"));
    private static final Set<String> NOT_GAMES = new HashSet<>(Arrays.asList("art", "media", "images", "boxart", "covers",
            "snaps", "screenshots", "videos", "manuals", "downloaded_media", "saves", "states"));
    private static final int MAX_DIRS = 6000;

    static String norm(String s) {
        return s.toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9]", "");
    }

    static String stem(String fileName) {
        String n = fileName.toLowerCase(Locale.ROOT);
        int dot = n.lastIndexOf('.');
        return dot > 0 ? n.substring(0, dot) : n;
    }

    static List<Console> consoles(JSONObject lib) {
        List<Console> out = new ArrayList<>();
        JSONArray systems = lib.optJSONArray("systems");
        for (int i = 0; systems != null && i < systems.length(); i++) {
            JSONObject s = systems.optJSONObject(i);
            Console c = new Console();
            c.id = s.optString("id");
            c.name = s.optString("name", c.id);
            c.shortName = s.optString("short", c.id.toUpperCase(Locale.ROOT));
            try {
                c.color = android.graphics.Color.parseColor(s.optString("color", "#9b7be0"));
            } catch (IllegalArgumentException e) {
                c.color = 0xff9b7be0;
            }
            JSONArray ext = s.optJSONArray("ext");
            for (int j = 0; ext != null && j < ext.length(); j++) c.ext.add(ext.optString(j).toLowerCase(Locale.ROOT));
            if (CARTS.contains(c.id)) {
                c.ext.add(".zip");
                c.ext.add(".7z");
            }
            if (c.ext.contains(".cue")) c.ext.add(".m3u");
            JSONArray f = s.optJSONArray("folders");
            for (int j = 0; f != null && j < f.length(); j++) c.folders.add(norm(f.optString(j)));
            out.add(c);
        }
        return out;
    }

    /** Internal storage and any SD card. */
    static List<File> roots(Context ctx) {
        List<File> out = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= 30) {
            StorageManager sm = ctx.getSystemService(StorageManager.class);
            for (StorageVolume v : sm.getStorageVolumes()) {
                File d = v.getDirectory();
                if (d != null && d.canRead()) out.add(d);
            }
        }
        if (out.isEmpty()) {
            out.add(Environment.getExternalStorageDirectory());
            File[] st = new File("/storage").listFiles();
            for (File f : st == null ? new File[0] : st) {
                if (!f.getName().equals("emulated") && !f.getName().equals("self") && f.isDirectory() && f.canRead()) out.add(f);
            }
        }
        return out;
    }

    private static final class Found {
        final Console c;
        final File dir;
        final String parent;
        int games;

        Found(Console c, File dir, String parent) {
            this.c = c;
            this.dir = dir;
            this.parent = parent;
        }

        boolean inRomsFolder() {
            return parent.contains("rom") || parent.contains("game") || parent.equals("emulation");
        }
    }

    /** Fills in each console's places, download folder and games. preferred: console id -> a folder chosen before. */
    static void scan(Context ctx, List<Console> consoles, Map<String, String> preferred) {
        Map<String, Console> byFolder = new HashMap<>();
        for (Console c : consoles) {
            c.places.clear();
            c.roms.clear();
            c.dest = null;
            for (String f : c.folders) byFolder.put(f, c);
        }
        List<Found> found = new ArrayList<>();
        int[] budget = {MAX_DIRS};
        for (File root : roots(ctx)) walk(root, 1, "", byFolder, found, budget);
        for (Found f : found) {
            List<File> roms = new ArrayList<>();
            games(f.dir, f.c, 0, roms);
            f.games = roms.size();
            if (f.games == 0 && !f.inRomsFolder()) continue;
            f.c.places.add(f.dir);
            f.c.roms.addAll(roms);
        }
        for (Console c : consoles) {
            String want = preferred.get(c.id);
            Found best = null;
            for (Found f : found) {
                if (f.c != c || !c.places.contains(f.dir)) continue;
                if (want != null && want.equals(f.dir.getAbsolutePath())) {
                    best = f;
                    break;
                }
                if (best == null || f.games > best.games || f.games == best.games && f.inRomsFolder() && !best.inRomsFolder()) best = f;
            }
            c.dest = best == null ? null : best.dir;
        }
    }

    private static void walk(File dir, int depth, String parent, Map<String, Console> byFolder, List<Found> found, int[] budget) {
        File[] kids = dir.listFiles();
        if (kids == null) return;
        for (File k : kids) {
            if (!k.isDirectory() || k.getName().startsWith(".") || budget[0]-- <= 0) continue;
            String n = norm(k.getName());
            Console c = byFolder.get(n);
            if (c != null) {
                found.add(new Found(c, k, parent));
                continue;   // a console's folder holds its games, not other consoles
            }
            if (depth < 3 && !SKIP.contains(n)) walk(k, depth + 1, n, byFolder, found, budget);
        }
    }

    /** The games in a console's folder, and in folders inside it (one per game, or per letter) two deep. */
    private static void games(File dir, Console c, int depth, List<File> out) {
        File[] kids = dir.listFiles();
        if (kids == null) return;
        for (File k : kids) {
            String name = k.getName();
            if (name.startsWith(".")) continue;
            if (k.isDirectory()) {
                if (depth < 2 && !NOT_GAMES.contains(norm(name))) games(k, c, depth + 1, out);
                continue;
            }
            int dot = name.lastIndexOf('.');
            if (dot > 0 && c.ext.contains(name.substring(dot).toLowerCase(Locale.ROOT))) out.add(k);
        }
    }

    /** Where a new console folder goes: beside the others (the folder most of them are in), else ROMs on internal storage. */
    static File romsRoot(List<Console> consoles) {
        Map<String, Integer> count = new HashMap<>();
        File best = null;
        int most = 0;
        for (Console c : consoles) {
            for (File p : c.places) {
                File parent = p.getParentFile();
                if (parent == null) continue;
                int n = count.containsKey(parent.getAbsolutePath()) ? count.get(parent.getAbsolutePath()) + 1 : 1;
                count.put(parent.getAbsolutePath(), n);
                if (n > most) {
                    most = n;
                    best = parent;
                }
            }
        }
        return best != null ? best : new File(Environment.getExternalStorageDirectory(), "ROMs");
    }
}

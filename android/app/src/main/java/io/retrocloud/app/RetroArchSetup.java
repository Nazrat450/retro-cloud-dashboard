package io.retrocloud.app;

import android.os.Build;
import android.os.Environment;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * Set up RetroArch for me: its cores and its save settings, without the person going through its menus.
 *
 * Android keeps RetroArch's cores in its private folder, so no other app can put them there. RetroArch itself takes a
 * core file it's handed (its CoreSideloadActivity, in the official builds) and copies it in; so the cores are downloaded
 * here (the official libretro builds RetroArch's own Core Downloader uses) and handed over one at a time. Its main
 * settings file is in Android/data, out of every other app's reach, but per-core override files in RetroArch/config are
 * in shared storage and apply whenever that core runs, however the game was started: those carry the save settings.
 */
final class RetroArchSetup {
    private RetroArchSetup() {}

    interface Say {
        void say(String s);
    }

    static final String SIDELOAD = "com.retroarch.browser.debug.CoreSideloadActivity";
    static final File RA = new File(Environment.getExternalStorageDirectory(), "RetroArch");
    private static final List<String> ABIS = Arrays.asList("arm64-v8a", "armeabi-v7a", "x86_64", "x86");

    /** The libretro build folder for this device's processor. */
    static String abi() {
        for (String a : Build.SUPPORTED_ABIS) if (ABIS.contains(a)) return a;
        return "arm64-v8a";
    }

    private static void download(String url, File to) throws IOException {
        HttpURLConnection h = (HttpURLConnection) new URL(url).openConnection();
        h.setConnectTimeout(20000);
        h.setReadTimeout(120000);
        try {
            if (h.getResponseCode() != 200) throw new IOException("Couldn't download " + url + " (" + h.getResponseCode() + ")");
            try (InputStream in = h.getInputStream(); OutputStream out = new FileOutputStream(to)) {
                byte[] buf = new byte[1 << 16];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
        } finally {
            h.disconnect();
        }
    }

    /** Unpacks a zip under `into`, refusing any entry that would land outside it. Returns the files written. */
    private static List<File> unzip(File zip, File into) throws IOException {
        List<File> out = new ArrayList<>();
        String base = into.getCanonicalPath() + File.separator;
        try (ZipInputStream z = new ZipInputStream(Files.newInputStream(zip.toPath()))) {
            ZipEntry e;
            byte[] buf = new byte[1 << 16];
            while ((e = z.getNextEntry()) != null) {
                File f = new File(into, e.getName());
                if (!f.getCanonicalPath().startsWith(base)) throw new IOException("Bad path in " + zip.getName());
                if (e.isDirectory()) {
                    f.mkdirs();
                    continue;
                }
                File parent = f.getParentFile();
                if (parent != null) parent.mkdirs();
                try (OutputStream o = new FileOutputStream(f)) {
                    int n;
                    while ((n = z.read(buf)) > 0) o.write(buf, 0, n);
                }
                out.add(f);
            }
        }
        return out;
    }

    /** Each core RetroArch needs, downloaded and unpacked into RetroArch/downloads: the files to hand it. */
    static List<File> fetchCores(JSONObject emu, Say say) throws IOException, JSONException {
        File dl = new File(RA, "downloads");
        if (!dl.isDirectory() && !dl.mkdirs()) throw new IOException("Couldn't make " + dl);
        String base = emu.optString("coreBase", "https://buildbot.libretro.com/nightly/android/latest/") + abi() + "/";
        JSONArray cores = emu.getJSONArray("cores");
        List<File> out = new ArrayList<>();
        for (int i = 0; i < cores.length(); i++) {
            JSONObject c = cores.getJSONObject(i);
            String file = c.getString("file") + "_libretro_android.so";
            say.say("Downloading " + c.optString("name") + " (" + (i + 1) + " of " + cores.length() + ")…");
            File zip = new File(dl, file + ".zip");
            download(base + file + ".zip", zip);
            for (File f : unzip(zip, dl)) if (f.getName().equals(file)) out.add(f);
            zip.delete();
        }
        return out;
    }

    /** System files some cores need (Dolphin's Sys folder), into RetroArch/system. */
    static void fetchSystem(JSONObject emu, Say say) throws IOException {
        JSONArray sys = emu.optJSONArray("system");
        File into = new File(RA, "system");
        for (int i = 0; sys != null && i < sys.length(); i++) {
            String url = sys.optString(i);
            say.say("Downloading " + url.substring(url.lastIndexOf('/') + 1) + "…");
            if (!into.isDirectory() && !into.mkdirs()) throw new IOException("Couldn't make " + into);
            File zip = new File(into, ".rc-system.zip");
            download(url, zip);
            unzip(zip, into);
            zip.delete();
        }
    }

    static final String[][] SETTINGS = {
            {"savefiles_in_content_dir", "false"},
            {"sort_savefiles_enable", "false"},
            {"sort_savefiles_by_content_enable", "true"},
    };

    /** Writes RetroArch's save settings into one override file, keeping anything else the person set in it. */
    private static void writeSaveCfg(File cfg, String dir, boolean inSaves, boolean byCore, boolean byContent) throws IOException {
        StringBuilder sb = new StringBuilder();
        if (cfg.isFile()) {   // anything else the person overrode for that core stays
            for (String line : new String(Files.readAllBytes(cfg.toPath()), StandardCharsets.UTF_8).split("\n")) {
                String k = line.split("=", 2)[0].trim();
                boolean ours = k.equals("savefile_directory");
                for (String[] s : SETTINGS) ours |= k.equals(s[0]);
                if (!ours && !line.trim().isEmpty()) sb.append(line.trim()).append("\n");
            }
        }
        sb.append("savefile_directory = \"").append(dir).append("\"\n");
        sb.append("savefiles_in_content_dir = \"").append(!inSaves).append("\"\n");
        sb.append("sort_savefiles_enable = \"").append(byCore).append("\"\n");
        sb.append("sort_savefiles_by_content_enable = \"").append(byContent).append("\"\n");
        Files.write(cfg.toPath(), sb.toString().getBytes(StandardCharsets.UTF_8));
    }

    /**
     * One override per core: saves go in Retro Cloud/Saves. A core that plays one console ("saveFolder") always saves in
     * that console's folder, whatever its ROM folder is called; one that plays several sorts them by the ROM's folder
     * name, and each usual name for those consoles ("folderAliases": Genesis, Game Boy Advance...) gets a folder
     * override (config/<core>/<folder name>.cfg) pointing at the console's own folder. "moreCores" are cores the app
     * doesn't install but someone may pick in RetroArch: they get the same settings.
     */
    static void writeOverrides(JSONObject emu, File saves) throws IOException, JSONException {
        JSONArray cores = new JSONArray();
        for (String list : new String[]{"cores", "moreCores"}) {
            JSONArray a = emu.optJSONArray(list);
            for (int i = 0; a != null && i < a.length(); i++) cores.put(a.getJSONObject(i));
        }
        JSONObject aliases = emu.optJSONObject("folderAliases");
        for (int i = 0; i < cores.length(); i++) {
            JSONObject core = cores.getJSONObject(i);
            // RetroArch reads config/<the core's library name>/<library name>.cfg: usually its display name, but not
            // always (the Dolphin core calls itself "dolphin-emu")
            String name = core.optString("configName", core.getString("name"));
            File dir = new File(new File(RA, "config"), name);
            if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Couldn't make " + dir);
            File cfg = new File(dir, name + ".cfg");
            if (core.optBoolean("ownSaveFolder")) {
                // a core that keeps its saves its own way (Dolphin: <save folder>/dolphin-emu/User/GC|Wii): pinned to
                // where Retro Cloud syncs them, whatever RetroArch's own save settings are changed to
                writeSaveCfg(cfg, new File(RA, "saves").getAbsolutePath(), true, true, false);
            } else if (!core.optString("saveFolder").isEmpty()) {
                writeSaveCfg(cfg, new File(saves, core.getString("saveFolder")).getAbsolutePath(), true, false, false);
            } else {
                writeSaveCfg(cfg, saves.getAbsolutePath(), true, false, true);
                JSONArray to = core.optJSONArray("saves");
                for (int t = 0; to != null && aliases != null && t < to.length(); t++) {
                    String folder = to.getString(t);
                    JSONArray names = aliases.optJSONArray(folder);
                    for (int n = 0; names != null && n < names.length(); n++) {
                        String alias = names.getString(n).replaceAll("[\\\\/:*?\"<>|]", "");
                        if (alias.isEmpty() || alias.equalsIgnoreCase(name)) continue;
                        writeSaveCfg(new File(dir, alias + ".cfg"), new File(saves, folder).getAbsolutePath(), true, false, false);
                    }
                }
            }
        }
        JSONObject opts = emu.optJSONObject("coreOptions");   // per-core option files (config/<core>/<core>.opt)
        for (java.util.Iterator<String> it = opts == null ? null : opts.keys(); it != null && it.hasNext(); ) {
            String core = it.next();
            JSONObject want = opts.getJSONObject(core);
            File dir = new File(new File(RA, "config"), core);
            if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Couldn't make " + dir);
            File opt = new File(dir, core + ".opt");
            StringBuilder sb = new StringBuilder();
            if (opt.isFile()) {
                for (String line : new String(Files.readAllBytes(opt.toPath()), StandardCharsets.UTF_8).split("\n")) {
                    if (!line.trim().isEmpty() && !want.has(line.split("=", 2)[0].trim())) sb.append(line.trim()).append("\n");
                }
            }
            for (java.util.Iterator<String> k = want.keys(); k.hasNext(); ) {
                String key = k.next();
                sb.append(key).append(" = \"").append(want.getString(key)).append("\"\n");
            }
            Files.write(opt.toPath(), sb.toString().getBytes(StandardCharsets.UTF_8));
        }
    }
}

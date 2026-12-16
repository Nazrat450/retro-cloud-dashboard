package io.retrocloud.app;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.util.ArrayList;
import java.util.List;

/**
 * An emulator's BIOS, keys or firmware (ANDROID_EMULATORS' "fetch": a toolbox item, where it goes, and which of its
 * files), from the hub straight to where the emulator looks: Retro Cloud/BIOS/PS2, BIOS/Switch, BIOS/NDS, or RetroArch's
 * system folder ("~/RetroArch/system"). Files already there are skipped, and a cut-off download carries on from where
 * it stopped. Used by Install my emulators (every emulator's, straight after installing) and by Set up my emulators
 * (just before it opens one).
 */
final class Bios {
    interface Progress {
        void say(String text);

        boolean stopped();
    }

    private Bios() {
    }

    /** Gets one fetch item's files into place. `label` is how it's called on screen ("Getting the PS2 BIOS ready…"). */
    static void get(Context c, File root, JSONObject f, String label, Progress p) throws IOException, JSONException {
        String item = f.getString("item"), to = f.optString("to");
        p.say(label);
        File dir = SetupActivity.place(root, to);
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Can't write to " + to.replace("~/", "").replace("/", " › "));
        JSONArray list = Hub.get(c, "/api/device/toolbox-list?item=" + Hub.enc(item)).getJSONArray("files");
        JSONArray only = f.optJSONArray("files");
        List<String> names = new ArrayList<>();
        List<Long> sizes = new ArrayList<>();
        for (int i = 0; i < list.length(); i++) {
            JSONObject x = list.getJSONObject(i);
            String n = x.getString("name");
            boolean wanted = only == null;
            for (int k = 0; only != null && k < only.length(); k++) wanted |= n.equals(only.optString(k));
            if (wanted && !names.contains(n)) {
                names.add(n);
                sizes.add(x.getLong("size"));
            }
        }
        for (int k = 0; only != null && k < only.length(); k++) {
            if (!names.contains(only.optString(k))) throw new IOException(only.optString(k) + " isn't on the hub right now");
        }
        if (names.isEmpty()) throw new IOException("There's nothing on the hub for it right now");
        for (int i = 0; i < names.size(); i++) {
            String name = names.get(i);
            long size = sizes.get(i);
            if (name.contains("/") || name.startsWith(".")) throw new IOException("The hub gave an odd file name: " + name);
            File out = new File(dir, name);
            if (out.isFile() && out.length() == size) continue;   // already here (set up before, or an earlier try)
            String count = names.size() > 1 ? label + " " + (i + 1) + " of " + names.size() : null;
            if (count != null) p.say(count);
            File tmp = new File(dir, "." + name + ".rc-part");
            long have = tmp.isFile() ? tmp.length() : 0;
            if (have > size) {
                tmp.delete();
                have = 0;
            }
            if (have < size) {
                String path = "/api/device/toolbox?item=" + Hub.enc(item) + "&file=" + Hub.enc(name);
                HttpURLConnection h = Hub.open(c, path, have);
                try {
                    int code = h.getResponseCode();
                    if (code == 401) throw new Hub.SignIn();
                    if (code == 200) have = 0;   // started again from the beginning
                    else if (code != 206) throw new IOException(Hub.error(h));
                    try (InputStream in = h.getInputStream(); FileOutputStream fo = new FileOutputStream(tmp, have > 0)) {
                        byte[] buf = new byte[1 << 16];
                        int n, shown = -1;
                        long got = have;
                        while ((n = in.read(buf)) > 0) {
                            if (p.stopped()) throw new IOException("Stopped");
                            fo.write(buf, 0, n);
                            got += n;
                            int pct = (int) (got * 100 / Math.max(1, size));
                            if (count == null && pct != shown) {   // one file: how far through it is
                                shown = pct;
                                p.say(label + " " + pct + "%");
                            }
                        }
                    }
                } finally {
                    h.disconnect();
                }
            }
            if (tmp.length() != size) throw new IOException("The download was cut off: try again and it carries on from there");
            if (out.exists() && !out.delete() || !tmp.renameTo(out)) throw new IOException("Couldn't save " + name);
        }
    }
}

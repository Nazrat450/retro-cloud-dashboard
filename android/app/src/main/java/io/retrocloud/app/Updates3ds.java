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
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * 3DS game updates and DLC for a device set up by this app: the hub can't copy them over (it has no link to the
 * device) and the save folder never carries them, so the app gets the ones for the 3DS games on the device itself
 * and puts them in Azahar's folder the way Azahar's own Install CIA lays them out (the .tmd, which says the update
 * is there, last; then the files of an older version the new one doesn't use). Only once Azahar is set up here.
 */
final class Updates3ds {
    private Updates3ds() {
    }

    interface Progress {
        void say(String what);
    }

    /** Returns how many updates were put in place (0 when there was nothing to do). */
    static int sync(Context c, File root, List<File> roms, Progress p) throws IOException, JSONException {
        File user = new File(root, "Saves/3DS");
        if (roms.isEmpty() || !new File(user, "config").isDirectory()) return 0;   // Azahar isn't set up here yet
        Set<String> have = new HashSet<>();
        for (File f : roms) {
            have.add(f.getName().toLowerCase(Locale.ROOT));
            have.add(RomScan.stem(f.getName()));
        }
        JSONArray ups = Hub.get(c, "/api/device/updates3ds").optJSONArray("updates");
        String z = "00000000000000000000000000000000";
        int done = 0;
        for (int i = 0; ups != null && i < ups.length(); i++) {
            JSONObject u = ups.getJSONObject(i);
            String tid = u.getString("tid").toLowerCase(Locale.ROOT);
            if (!tid.matches("0004(000e|008c)[0-9a-f]{8}")) continue;
            boolean mine = false;
            JSONArray games = u.optJSONArray("games");
            for (int k = 0; games != null && k < games.length() && !mine; k++) {
                String g = games.optString(k);
                mine = have.contains(g.toLowerCase(Locale.ROOT)) || have.contains(RomScan.stem(g));
            }
            if (!mine) continue;
            File dir = new File(user, "sdmc/Nintendo 3DS/" + z + "/" + z + "/title/" + tid.substring(0, 8) + "/" + tid.substring(8) + "/content");
            JSONArray files = u.getJSONArray("files");
            List<String> names = new ArrayList<>();
            List<Long> sizes = new ArrayList<>();
            boolean all = true;
            for (int pass = 0; pass < 2; pass++) {   // the content first, the .tmd last
                for (int k = 0; k < files.length(); k++) {
                    JSONObject f = files.getJSONObject(k);
                    String n = f.getString("name");
                    if (n.contains("/") || n.contains("\\") || n.startsWith(".")) throw new IOException("The hub gave an odd file name: " + n);
                    if (n.toLowerCase(Locale.ROOT).endsWith(".tmd") != (pass == 1)) continue;
                    names.add(n);
                    sizes.add(f.getLong("size"));
                    File out = new File(dir, n);
                    all &= out.isFile() && out.length() == f.getLong("size");
                }
            }
            if (all) continue;   // already here
            if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Can't write to Azahar's folder");
            String label = u.optString("label", "3DS update");
            for (int k = 0; k < names.size(); k++) {
                String n = names.get(k);
                long size = sizes.get(k);
                File out = new File(dir, n);
                if (out.isFile() && out.length() == size && !n.toLowerCase(Locale.ROOT).endsWith(".tmd")) continue;
                p.say("Getting " + label + (names.size() > 1 ? " (" + (k + 1) + " of " + names.size() + ")" : "") + "…");
                File tmp = new File(dir, "." + n + ".rc-part");
                long got = tmp.isFile() ? tmp.length() : 0;
                if (got > size) {
                    tmp.delete();
                    got = 0;
                }
                if (got < size) {
                    HttpURLConnection h = Hub.open(c, "/api/device/update3ds?tid=" + Hub.enc(tid) + "&file=" + Hub.enc(n), got);
                    try {
                        int code = h.getResponseCode();
                        if (code == 401) throw new Hub.SignIn();
                        if (code == 200) got = 0;
                        else if (code != 206) throw new IOException(Hub.error(h));
                        try (InputStream in = h.getInputStream(); FileOutputStream fo = new FileOutputStream(tmp, got > 0)) {
                            byte[] buf = new byte[1 << 16];
                            int r;
                            while ((r = in.read(buf)) > 0) fo.write(buf, 0, r);
                        }
                    } finally {
                        h.disconnect();
                    }
                }
                if (tmp.length() != size) throw new IOException("The " + label + " download was cut off: it carries on next time");
                if (out.exists() && !out.delete() || !tmp.renameTo(out)) throw new IOException("Couldn't save " + n);
            }
            File[] old = dir.listFiles();   // an older version's files the new one doesn't use
            for (int k = 0; old != null && k < old.length; k++) {
                if (old[k].isFile() && !old[k].getName().startsWith(".") && !names.contains(old[k].getName())) old[k].delete();
            }
            done++;
        }
        return done;
    }
}

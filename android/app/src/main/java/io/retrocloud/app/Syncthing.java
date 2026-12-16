package io.retrocloud.app;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.os.Environment;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.cert.X509Certificate;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * Syncthing-Fork on this device, through its own REST API on 127.0.0.1:8384 with its API key. Android won't let one
 * app change another's settings, but Syncthing answers any app on the same device that has the key, so Set up this
 * device adds Retro Cloud and each folder itself, at exact paths, instead of leaving it to Auto Accept.
 */
final class Syncthing {
    /** The F-Droid / GitHub build first; the Play Store copy is older and has a different name. */
    static final String[] PACKAGES = {"com.github.catfriend1.syncthingfork", "com.github.catfriend1.syncthingandroid", "com.nutomic.syncthingandroid"};
    private static final Pattern API_KEY = Pattern.compile("<apikey>\\s*([A-Za-z0-9_-]{16,})\\s*</apikey>");

    final String key;
    private String base = "https://127.0.0.1:8384";

    Syncthing(String key) {
        this.key = key.trim();
    }

    /** Which Syncthing app is installed (its package), or null. */
    static String installed(Context c) {
        PackageManager pm = c.getPackageManager();
        for (String p : PACKAGES) {
            try {
                pm.getPackageInfo(p, 0);
                return p;
            } catch (PackageManager.NameNotFoundException ignored) {
                // try the next
            }
        }
        return null;
    }

    static String version(Context c, String pkg) {
        try {
            PackageInfo i = c.getPackageManager().getPackageInfo(pkg, 0);
            return i.versionName;
        } catch (PackageManager.NameNotFoundException e) {
            return null;
        }
    }

    /** The key from Syncthing-Fork's own exported settings (Settings → Import and export → Export), if it was exported. */
    static String keyFromExport() {
        File dir = new File(Environment.getExternalStorageDirectory(), "backups/syncthing");
        File xml = new File(dir, "config.xml");
        try {
            if (xml.isFile()) return find(new FileInputStream(xml));
            File zip = new File(dir, "config.zip");
            if (!zip.isFile()) return null;
            try (ZipInputStream z = new ZipInputStream(new FileInputStream(zip))) {
                ZipEntry e;
                while ((e = z.getNextEntry()) != null) {
                    if (e.getName().endsWith("config.xml")) return find(z);
                }
            }
        } catch (IOException ignored) {
            // no export, or unreadable: the person pastes the key instead
        }
        return null;
    }

    private static String find(InputStream in) throws IOException {
        Matcher m = API_KEY.matcher(Hub.read(in));
        return m.find() ? m.group(1) : null;
    }

    // Syncthing-Fork serves its API over TLS with a certificate it made itself. Only this connection, to this device's
    // own loopback address, accepts it: nothing else in the app trusts an unknown certificate.
    private static SSLContext loopbackTls() throws IOException {
        try {
            SSLContext tls = SSLContext.getInstance("TLS");
            tls.init(null, new TrustManager[]{new X509TrustManager() {
                @Override public void checkClientTrusted(X509Certificate[] chain, String auth) {}
                @Override public void checkServerTrusted(X509Certificate[] chain, String auth) {}
                @Override public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
            }}, null);
            return tls;
        } catch (Exception e) {
            throw new IOException(e);
        }
    }

    private HttpURLConnection open(String method, String path) throws IOException {
        HttpURLConnection h = (HttpURLConnection) new URL(base + path).openConnection();
        if (h instanceof HttpsURLConnection) {
            HttpsURLConnection s = (HttpsURLConnection) h;
            s.setSSLSocketFactory(loopbackTls().getSocketFactory());
            s.setHostnameVerifier((host, session) -> "127.0.0.1".equals(host));
        }
        h.setRequestMethod(method);
        h.setRequestProperty("X-API-Key", key);
        h.setConnectTimeout(5000);
        h.setReadTimeout(20000);
        return h;
    }

    private String call(String method, String path, String body) throws IOException {
        IOException last = null;
        for (int attempt = 0; attempt < 2; attempt++) {
            HttpURLConnection h = open(method, path);
            try {
                if (body != null) {
                    h.setDoOutput(true);
                    h.setRequestProperty("Content-Type", "application/json");
                    try (OutputStream o = h.getOutputStream()) {
                        o.write(body.getBytes(StandardCharsets.UTF_8));
                    }
                }
                int code = h.getResponseCode();
                if (code == 401 || code == 403) throw new IOException("Syncthing-Fork didn't take that key: copy it again");
                if (code / 100 != 2) {
                    InputStream e = h.getErrorStream();
                    throw new IOException("Syncthing-Fork said " + code + (e != null ? ": " + Hub.read(e).trim() : ""));
                }
                return Hub.read(h.getInputStream());
            } catch (javax.net.ssl.SSLException e) {
                // a Syncthing with its web page on plain http (the TLS option off): the same address without TLS
                last = e;
                base = "http://127.0.0.1:8384";
            } catch (java.net.ConnectException e) {
                throw new IOException("Syncthing-Fork isn't running: open it, then try again");
            } finally {
                h.disconnect();
            }
        }
        throw last;
    }

    JSONObject status() throws IOException, JSONException {
        return new JSONObject(call("GET", "/rest/system/status", null));
    }

    String myId() throws IOException, JSONException {
        return status().getString("myID");
    }

    String syncthingVersion() {
        try {
            return new JSONObject(call("GET", "/rest/system/version", null)).optString("version");
        } catch (Exception e) {
            return "";
        }
    }

    JSONArray folders() throws IOException, JSONException {
        return new JSONArray(call("GET", "/rest/config/folders", null));
    }

    JSONArray devices() throws IOException, JSONException {
        return new JSONArray(call("GET", "/rest/config/devices", null));
    }

    /** The hub as a device here, with Auto Accept off: folders go only where this app puts them. */
    void addHub(String id, String name) throws IOException, JSONException {
        JSONObject d = null;
        JSONArray all = devices();
        for (int i = 0; i < all.length(); i++) {
            if (id.equals(all.getJSONObject(i).optString("deviceID"))) d = all.getJSONObject(i);
        }
        if (d == null) {
            d = new JSONObject().put("deviceID", id).put("name", name).put("addresses", new JSONArray().put("dynamic"))
                    .put("compression", "metadata");
        }
        d.put("autoAcceptFolders", false);
        call("PUT", "/rest/config/devices/" + id, d.toString());
    }

    /** A folder shared with the hub at exactly this path. One that's already here somewhere else is left as it is. */
    String addFolder(String id, String label, File path, String hub) throws IOException, JSONException {
        return addFolder(id, label, path, hub, null);
    }

    /** The same, with files Syncthing here should leave out (an emulator's own console settings, see ANDROID_IGNORES on
     *  the hub). A new folder starts paused until they're set, so not one of them is sent or fetched first. */
    String addFolder(String id, String label, File path, String hub, JSONArray ignore) throws IOException, JSONException {
        JSONArray all = folders();
        for (int i = 0; i < all.length(); i++) {
            JSONObject f = all.getJSONObject(i);
            if (!id.equals(f.optString("id"))) continue;
            String at = f.optString("path");
            if (!new File(at).getAbsolutePath().equals(path.getAbsolutePath())) return "already here, at " + at + " (left as it is)";
            JSONArray devs = f.optJSONArray("devices");
            boolean shared = false;
            for (int j = 0; devs != null && j < devs.length(); j++) shared |= hub.equals(devs.getJSONObject(j).optString("deviceID"));
            if (!shared) {
                devs = devs == null ? new JSONArray() : devs;
                devs.put(new JSONObject().put("deviceID", hub));
                f.put("devices", devs);
                call("PUT", "/rest/config/folders/" + id, f.toString());
            }
            setIgnores(id, ignore);
            return "ok";
        }
        if (!path.isDirectory() && !path.mkdirs()) throw new IOException("Couldn't make " + path);
        boolean hold = ignore != null && ignore.length() > 0;
        JSONObject f = new JSONObject().put("id", id).put("label", label).put("path", path.getAbsolutePath()).put("type", "sendreceive")
                .put("devices", new JSONArray().put(new JSONObject().put("deviceID", hub))).put("paused", hold);
        call("PUT", "/rest/config/folders/" + id, f.toString());
        if (hold) {
            setIgnores(id, ignore);
            call("PUT", "/rest/config/folders/" + id, f.put("paused", false).toString());
        }
        return "added";
    }

    /** Adds these lines to the folder's ignore list here (keeping any already there). */
    void setIgnores(String id, JSONArray lines) throws IOException, JSONException {
        if (lines == null || lines.length() == 0) return;
        JSONObject cur = new JSONObject(call("GET", "/rest/db/ignores?folder=" + id, null));
        JSONArray have = cur.optJSONArray("ignore");
        java.util.LinkedHashSet<String> all = new java.util.LinkedHashSet<>();
        for (int i = 0; have != null && i < have.length(); i++) all.add(have.getString(i));
        int before = all.size();
        for (int i = 0; i < lines.length(); i++) all.add(lines.getString(i));
        if (all.size() == before) return;
        call("POST", "/rest/db/ignores?folder=" + id, new JSONObject().put("ignore", new JSONArray(all)).toString());
    }
}

package io.retrocloud.app;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;

/** The dashboard's /api/device/ answers, signed in with the key the dashboard handed over (never a password). */
final class Hub {
    private Hub() {}

    /** The key no longer works (signed out everywhere, password changed, or 90 days unused). */
    static final class SignIn extends IOException {
        SignIn() { super("Open This device from the Retro Cloud menu again to sign in."); }
    }

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("device", Context.MODE_PRIVATE);
    }

    static String key(Context c) {
        return prefs(c).getString("key", null);
    }

    static void setKey(Context c, String key) {
        prefs(c).edit().putString("key", key).apply();
    }

    /** The dashboard's address, from the build (the same site the app opens). */
    static String base(Context c) {
        android.net.Uri u = android.net.Uri.parse(c.getString(R.string.launch_url));
        return u.getScheme() + "://" + u.getAuthority();
    }

    static String enc(String s) {
        try {
            return URLEncoder.encode(s, "UTF-8").replace("+", "%20");
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }

    static HttpURLConnection open(Context c, String path, long from) throws IOException {
        HttpURLConnection h = (HttpURLConnection) new URL(base(c) + path).openConnection();
        h.setRequestProperty("Authorization", "Bearer " + key(c));
        h.setConnectTimeout(20000);
        h.setReadTimeout(90000);
        if (from > 0) h.setRequestProperty("Range", "bytes=" + from + "-");
        return h;
    }

    static String read(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[1 << 14];
        int n;
        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        return out.toString(StandardCharsets.UTF_8.name());
    }

    /** What went wrong, as the dashboard put it. */
    static String error(HttpURLConnection h) {
        try {
            InputStream e = h.getErrorStream();
            if (e != null) return new JSONObject(read(e)).optString("error", "The dashboard said no (" + h.getResponseCode() + ")");
            return "The dashboard said no (" + h.getResponseCode() + ")";
        } catch (IOException | JSONException e) {
            return "The dashboard isn't answering properly";
        }
    }

    /** A GET from the app's own part of the dashboard, as JSON. */
    static JSONObject get(Context c, String path) throws IOException, JSONException {
        if (key(c) == null) throw new SignIn();
        HttpURLConnection h = open(c, path, 0);
        try {
            int code = h.getResponseCode();
            if (code == 401) throw new SignIn();
            if (code != 200) throw new IOException(error(h));
            return new JSONObject(read(h.getInputStream()));
        } finally {
            h.disconnect();
        }
    }

    /** A POST to the app's own part of the dashboard (Set up this device): JSON both ways. */
    static JSONObject post(Context c, String path, JSONObject body) throws IOException, JSONException {
        if (key(c) == null) throw new SignIn();
        HttpURLConnection h = open(c, path, 0);
        try {
            h.setRequestMethod("POST");
            h.setDoOutput(true);
            h.setRequestProperty("Content-Type", "application/json");
            h.setRequestProperty("X-RetroCloud", "1");
            try (java.io.OutputStream o = h.getOutputStream()) {
                o.write(body.toString().getBytes(StandardCharsets.UTF_8));
            }
            int code = h.getResponseCode();
            if (code == 401) throw new SignIn();
            if (code != 200) throw new IOException(error(h));
            return new JSONObject(read(h.getInputStream()));
        } finally {
            h.disconnect();
        }
    }

    /** The consoles and every library game the app can download (see device_library in the dashboard). */
    static JSONObject library(Context c) throws IOException, JSONException {
        if (key(c) == null) throw new SignIn();
        HttpURLConnection h = open(c, "/api/device/library", 0);
        try {
            int code = h.getResponseCode();
            if (code == 401) throw new SignIn();
            if (code != 200) throw new IOException(error(h));
            return new JSONObject(read(h.getInputStream()));
        } finally {
            h.disconnect();
        }
    }
}

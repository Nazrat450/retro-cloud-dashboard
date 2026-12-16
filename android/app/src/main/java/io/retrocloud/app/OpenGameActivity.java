package io.retrocloud.app;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;

import org.json.JSONObject;

/**
 * A save alert tapped: tells the hub which game to open (POST /api/device/open, the app's key), then opens the app at
 * that game. The hub step is for an app that was already open: Chrome brings it back as it was and the address
 * (#game=...) doesn't reach the page, so the page asks the hub instead when it comes to the front. Shows nothing.
 */
public class OpenGameActivity extends Activity {
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        String key = getIntent().getStringExtra("key");
        Intent next = new Intent(getIntent()).setClass(this, StartActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        new Thread(() -> {
            try {
                if (key != null) Hub.post(this, "/api/device/open", new JSONObject().put("key", key));
            } catch (Exception e) {
                android.util.Log.w("RetroCloud", "save alert: couldn't tell the hub which game to open", e);   // the address still carries it
            }
            runOnUiThread(() -> {
                startActivity(next);
                finish();
                overridePendingTransition(0, 0);
            });
        }).start();
    }
}

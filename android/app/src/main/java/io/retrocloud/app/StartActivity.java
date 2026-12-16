package io.retrocloud.app;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;

/**
 * The app's icon: on a dual-screen console (DualScreen) the dashboard opens on both screens (DuoActivity); everywhere
 * else in Chrome, exactly as before (the Trusted Web Activity). Shows nothing itself.
 */
public class StartActivity extends Activity {
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        Intent next = new Intent(getIntent());
        next.setClass(this, DualScreen.second(this) != null ? DuoActivity.class : TwaActivity.class);
        startActivity(next);
        finish();
        overridePendingTransition(0, 0);
    }
}

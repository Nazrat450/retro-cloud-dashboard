package io.retrocloud.app;

/** The Duo's bottom screen: the dashboard you touch and steer, opened by the top screen (DuoActivity) on the second
 *  display. It tells the top screen when it's on show, so the top can stand in for it while an emulator has it. */
public class DuoBottomActivity extends DuoScreen {
    @Override
    boolean top() { return false; }

    @Override
    protected void onStart() {
        super.onStart();
        tellTop();
    }

    @Override
    protected void onStop() {
        super.onStop();
        tellTop();
    }

    private void tellTop() {
        DuoScreen t = DuoBus.topScreen();
        if (t instanceof DuoActivity) ((DuoActivity) t).bottomShown(isShown());
    }
}

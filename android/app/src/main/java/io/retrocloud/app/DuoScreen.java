package io.retrocloud.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import java.util.Collections;

/**
 * One of the Duo's two screens: the dashboard in a web view of the app's own (Chrome can't put a page on each screen and
 * link them). Both screens' web views share the app's cookies, so signing in once signs in both. They only ever show
 * the hub's own pages: any other link opens in the browser. The controller is the bottom screen's, whichever screen
 * Android hands its buttons to (DuoBus.press), and Back is the controller's B.
 */
public abstract class DuoScreen extends Activity {
    static final int PICK_FILE = 7;

    protected WebView web;
    private String hubOrigin, hubHost;
    private ValueCallback<Uri[]> picking;
    private boolean shown;
    private int stickX, stickY;   // the left stick and the hat, as a held direction (-1, 0, 1)

    /** true: the top screen (16:9, the one you look at); false: the bottom screen (4:3, touch, the one you steer). */
    abstract boolean top();

    boolean isShown() { return shown; }

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        // edge to edge: the page fills the whole screen whether Android's bars are showing or not. Touching one screen
        // moves the focus to it and the bars come and go on both; fitted inside them, the page (and its grid of games)
        // was resized every time.
        if (Build.VERSION.SDK_INT >= 30) getWindow().setDecorFitsSystemWindows(false);
        else getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        if (Build.VERSION.SDK_INT >= 28) getWindow().getAttributes().layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
        Uri launch = Uri.parse(getString(R.string.launch_url));
        hubHost = launch.getHost();
        hubOrigin = launch.getScheme() + "://" + hubHost;
        if ("ranchu".equals(Build.HARDWARE)) WebView.setWebContentsDebuggingEnabled(true);   // the Android emulator only: test runs can look inside
        web = new WebView(this);
        web.setBackgroundColor(0xff0e0c14);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setTextZoom(100);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) { return leaving(r.getUrl()); }

            @Override   // signed in on this screen: the other one, still on the sign-in page, follows (one sign-in for both)
            public void onPageFinished(WebView v, String url) {
                DuoScreen o = DuoBus.other(DuoScreen.this);
                if (o != null && o.web != null && !signIn(url) && signIn(o.web.getUrl())) o.web.loadUrl(o.home());
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override   // <input type=file>: your own box art, a save to upload
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (picking != null) picking.onReceiveValue(null);
                picking = cb;
                try {
                    startActivityForResult(p.createIntent(), PICK_FILE);
                } catch (Exception e) {
                    picking = null;
                    return false;
                }
                return true;
            }
        });
        web.setDownloadListener((url, agent, disposition, mime, length) -> download(url, disposition, mime));
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(web, "rcDuo", Collections.singleton(hubOrigin), (view, message, origin, mainFrame, reply) -> {
                if (mainFrame && message.getData() != null) DuoBus.from(this, message.getData(), reply);
            });
        }
        if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            // every hub page knows which screen it's on before it starts (the sign-in page: the form on the bottom one only)
            WebViewCompat.addDocumentStartJavaScript(web, "window.rcDuoSide=\"" + (top() ? "top" : "bottom") + "\";", Collections.singleton(hubOrigin));
        }
        setContentView(web);
        DuoBus.screen(this);
        if (Build.VERSION.SDK_INT >= 33) getOnBackInvokedDispatcher().registerOnBackInvokedCallback(0, () -> DuoBus.press(1));
        String hash = top() ? "" : DuoBus.bottomHash;
        if (!top()) DuoBus.bottomHash = "";
        web.loadUrl(home() + hash);
    }

    /** This screen's start page: the dashboard, told which screen it's on. */
    String home() { return getString(R.string.launch_url) + "&duo=" + (top() ? "top" : "bottom"); }

    private static boolean signIn(String url) {
        String path = url == null ? null : Uri.parse(url).getPath();
        return path != null && path.startsWith("/login");
    }

    /** Run a little script in this screen's page. */
    void js(String code) { if (web != null) web.evaluateJavascript(code, null); }

    /** A link to anywhere but the hub: Android's own screens (This device, Set up this device) or the browser. */
    private boolean leaving(Uri u) {
        String scheme = u.getScheme() == null ? "" : u.getScheme();
        if (scheme.equals("https") && hubHost.equals(u.getHost())) return false;
        try {
            if (scheme.equals("intent")) startActivity(Intent.parseUri(u.toString(), Intent.URI_INTENT_SCHEME));
            else startActivity(new Intent(Intent.ACTION_VIEW, u));
        } catch (Exception e) {
            Toast.makeText(this, "Nothing on this device can open that link.", Toast.LENGTH_SHORT).show();
        }
        return true;
    }

    /** A download from the dashboard (the Toolbox, a save): Android's downloads, signed in as this screen is. */
    private void download(String url, String disposition, String mime) {
        try {
            DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url));
            String cookies = CookieManager.getInstance().getCookie(url);
            if (cookies != null) r.addRequestHeader("Cookie", cookies);
            String name = URLUtil.guessFileName(url, disposition, mime);
            r.setTitle(name);
            r.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            r.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
            getSystemService(DownloadManager.class).enqueue(r);
            Toast.makeText(this, "Downloading " + name, Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            Toast.makeText(this, "That download couldn't start.", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == PICK_FILE && picking != null) {
            picking.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data));
            picking = null;
            return;
        }
        super.onActivityResult(request, result, data);
    }

    @Override
    protected void onStart() {
        super.onStart();
        shown = true;
    }

    @Override
    protected void onStop() {
        shown = false;
        CookieManager.getInstance().flush();   // signed in stays signed in when Android closes the app
        super.onStop();
    }

    @Override
    public void onWindowFocusChanged(boolean focus) {
        super.onWindowFocusChanged(focus);
        if (focus) hideBars();
    }

    @Override
    protected void onResume() {
        super.onResume();
        hideBars();   // the screen without the focus too (the top one, mostly): its bars would sit over the page
    }

    /** Android's status and navigation bars hidden (a swipe from the edge brings them back for a moment). */
    private void hideBars() {
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c != null) {
                c.hide(WindowInsets.Type.systemBars());
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        } else {
            getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_FULLSCREEN
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        }
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() { DuoBus.press(1); }   // Android 12 and older; newer ones use the callback above

    /** The controller's button by its number in the standard layout the dashboard reads (A 0, B 1, X 2, Y 3, L 4, R 5,
     *  ZL 6, ZR 7, Select 8, Start 9, L3 10, R3 11, up 12, down 13, left 14, right 15), or -1. */
    static int button(int keyCode) {
        switch (keyCode) {
            case KeyEvent.KEYCODE_BUTTON_A: return 0;
            case KeyEvent.KEYCODE_BUTTON_B: return 1;
            case KeyEvent.KEYCODE_BUTTON_X: return 2;
            case KeyEvent.KEYCODE_BUTTON_Y: return 3;
            case KeyEvent.KEYCODE_BUTTON_L1: return 4;
            case KeyEvent.KEYCODE_BUTTON_R1: return 5;
            case KeyEvent.KEYCODE_BUTTON_L2: return 6;
            case KeyEvent.KEYCODE_BUTTON_R2: return 7;
            case KeyEvent.KEYCODE_BUTTON_SELECT: return 8;
            case KeyEvent.KEYCODE_BUTTON_START: return 9;
            case KeyEvent.KEYCODE_BUTTON_THUMBL: return 10;
            case KeyEvent.KEYCODE_BUTTON_THUMBR: return 11;
            case KeyEvent.KEYCODE_DPAD_UP: return 12;
            case KeyEvent.KEYCODE_DPAD_DOWN: return 13;
            case KeyEvent.KEYCODE_DPAD_LEFT: return 14;
            case KeyEvent.KEYCODE_DPAD_RIGHT: return 15;
            default: return -1;
        }
    }

    /** A controller's button: the event's own source says so, or the device it came from is a controller. */
    private static boolean fromPad(InputDevice d, int source) {
        int pad = InputDevice.SOURCE_GAMEPAD, joy = InputDevice.SOURCE_JOYSTICK;
        if ((source & pad) == pad || (source & joy) == joy) return true;
        int s = d != null ? d.getSources() : 0;
        if ((s & pad) == pad || (s & joy) == joy) return true;
        return (source & InputDevice.SOURCE_DPAD) == InputDevice.SOURCE_DPAD && (source & InputDevice.SOURCE_KEYBOARD) != InputDevice.SOURCE_KEYBOARD;
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        Activity own = DuoBus.ownBottom();   // This device on the bottom screen: the controller is its, whichever screen Android gave it to
        int sw = button(e.getKeyCode());
        if (own != null && !DuoBus.onTop() && sw != 10 && sw != 11 && fromPad(e.getDevice(), e.getSource())) return own.dispatchKeyEvent(e);
        int b = sw;
        if (b < 0 || !fromPad(e.getDevice(), e.getSource())) return super.dispatchKeyEvent(e);
        // a held direction repeats; a held button is one press
        if (e.getAction() == KeyEvent.ACTION_DOWN && (e.getRepeatCount() == 0 || b >= 12)) DuoBus.press(b);
        return true;
    }

    @Override
    public boolean dispatchGenericMotionEvent(MotionEvent e) {
        if ((e.getSource() & InputDevice.SOURCE_JOYSTICK) != InputDevice.SOURCE_JOYSTICK || e.getAction() != MotionEvent.ACTION_MOVE) {
            return super.dispatchGenericMotionEvent(e);
        }
        float x = e.getAxisValue(MotionEvent.AXIS_HAT_X), y = e.getAxisValue(MotionEvent.AXIS_HAT_Y);
        if (Math.abs(x) < .5f) x = e.getAxisValue(MotionEvent.AXIS_X);
        if (Math.abs(y) < .5f) y = e.getAxisValue(MotionEvent.AXIS_Y);
        int nx = x > .6f ? 1 : x < -.6f ? -1 : 0, ny = y > .6f ? 1 : y < -.6f ? -1 : 0;
        if (nx != stickX && nx != 0) DuoBus.press(nx > 0 ? 15 : 14);
        if (ny != stickY && ny != 0) DuoBus.press(ny > 0 ? 13 : 12);
        stickX = nx;
        stickY = ny;
        return true;
    }

    @Override
    protected void onDestroy() {
        DuoBus.forget(this);
        if (web != null) {
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}

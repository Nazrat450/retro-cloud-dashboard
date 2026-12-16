package io.retrocloud.app;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.LinearGradient;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.RadialGradient;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.os.Build;
import android.text.Layout;
import android.text.StaticLayout;
import android.text.TextPaint;
import android.text.TextUtils;

/**
 * A cartridge in the console's colour, for a game with no case art: the console's name on the label's strip and the
 * game's name in the middle (the dashboard's own cart). Everything is worked out once after the name or size changes,
 * so drawing only replays it.
 */
final class Cart extends Drawable {
    private static final Path SHAPE = new Path();   // the cart's outline, on a 120 x 134 grid

    static {
        SHAPE.moveTo(6, 2);
        SHAPE.lineTo(102, 2);
        SHAPE.lineTo(118, 18);
        SHAPE.lineTo(118, 126);
        SHAPE.arcTo(new RectF(106, 120, 118, 132), 0, 90, false);
        SHAPE.lineTo(8, 132);
        SHAPE.arcTo(new RectF(2, 120, 14, 132), 90, 90, false);
        SHAPE.lineTo(2, 6);
        SHAPE.arcTo(new RectF(2, 2, 10, 10), 180, 90, false);
        SHAPE.close();
    }

    private final Typeface display, strong;
    private final float dp;
    private int color;
    private String sys = "", title = "";

    private final Paint bg = new Paint(Paint.ANTI_ALIAS_FLAG), fill = new Paint(Paint.ANTI_ALIAS_FLAG),
            edge = new Paint(Paint.ANTI_ALIAS_FLAG), shade = new Paint(Paint.ANTI_ALIAS_FLAG), plain = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path body = new Path(), shadow = new Path(), strip = new Path();
    private final RectF[] ridges = new RectF[11];
    private final RectF back = new RectF(), label = new RectF(), titleBox = new RectF();
    private final Path notch = new Path();
    private StaticLayout sysText, titleText;
    private float sysX, sysY, titleX, titleY;
    private int lo;
    private boolean dirty = true;

    Cart(Typeface display, Typeface strong, float dp) {
        this.display = display;
        this.strong = strong;
        this.dp = dp;
        edge.setStyle(Paint.Style.STROKE);
        for (int i = 0; i < ridges.length; i++) ridges[i] = new RectF();
    }

    /** The console's colour and short name, and the game's name. */
    void set(int color, String sys, String title) {
        if (color == this.color && sys.equals(this.sys) && title.equals(this.title)) return;
        this.color = color;
        this.sys = sys;
        this.title = title;
        dirty = true;
        invalidateSelf();
    }

    @Override
    protected void onBoundsChange(Rect b) {
        dirty = true;
    }

    private static int shadeOf(int c, float amt) {
        int r = (c >> 16) & 0xff, g = (c >> 8) & 0xff, b = c & 0xff;
        return 0xff000000 | tone(r, amt) << 16 | tone(g, amt) << 8 | tone(b, amt);
    }

    private static int tone(int v, float amt) {
        return Math.max(0, Math.min(255, Math.round(amt < 0 ? v * (1 + amt) : v + (255 - v) * amt)));
    }

    private static int mix(int a, int b, float t) {
        int r = Math.round(((a >> 16) & 0xff) * t + ((b >> 16) & 0xff) * (1 - t));
        int g = Math.round(((a >> 8) & 0xff) * t + ((b >> 8) & 0xff) * (1 - t));
        int bl = Math.round((a & 0xff) * t + (b & 0xff) * (1 - t));
        return 0xff000000 | r << 16 | g << 8 | bl;
    }

    private void prepare() {
        Rect b = getBounds();
        float w = b.width(), h = b.height();
        if (w <= 0 || h <= 0) return;
        // behind it: the console's colour glowing from above the middle
        float r = (float) Math.hypot(w / 2, h * 0.7f);
        bg.setShader(new RadialGradient(b.left + w / 2, b.top + h * 0.3f, Math.max(1, r),
                new int[]{mix(color, 0xff1c1926, 0.34f), 0xff141119}, new float[]{0, 0.78f}, Shader.TileMode.CLAMP));
        // the cart: 84% of the height, no wider than 90%, in the middle
        float ch = h * 0.84f, cw = ch * 120 / 134;
        if (cw > w * 0.9f) {
            cw = w * 0.9f;
            ch = cw * 134 / 120;
        }
        float x0 = b.left + (w - cw) / 2, y0 = b.top + (h - ch) / 2, s = cw / 120;
        Matrix m = new Matrix();
        m.setScale(s, s);
        m.postTranslate(x0, y0);
        SHAPE.transform(m, body);
        m.postTranslate(0, 4 * dp);
        SHAPE.transform(m, shadow);
        int hi = shadeOf(color, 0.28f);
        lo = shadeOf(color, -0.38f);
        fill.setShader(new LinearGradient(x0 + 2 * s, y0 + 2 * s, x0 + 118 * s, y0 + 132 * s,
                new int[]{hi, 0xff000000 | color, lo}, new float[]{0, 0.55f, 1}, Shader.TileMode.CLAMP));
        edge.setColor(lo);
        edge.setStrokeWidth(1.5f * s);
        for (int i = 0; i < ridges.length; i++) ridges[i].set(x0 + (14 + i * 7) * s, y0 + 9 * s, x0 + (17 + i * 7) * s, y0 + 29 * s);
        back.set(x0 + 16 * s, y0 + 39 * s, x0 + 104 * s, y0 + 119 * s);
        label.set(x0 + 18 * s, y0 + 41 * s, x0 + 102 * s, y0 + 117 * s);
        notch.reset();
        notch.moveTo(x0 + 56 * s, y0 + 125 * s);
        notch.lineTo(x0 + 60 * s, y0 + 120 * s);
        notch.lineTo(x0 + 64 * s, y0 + 125 * s);
        notch.close();

        // the label's words: sizes in hundredths of the cart's width, as the dashboard's
        float cq = cw / 100;
        float left = x0 + cw * 0.155f, right = x0 + cw * 0.845f, top = y0 + ch * 0.31f, bottom = y0 + ch * 0.87f;
        TextPaint sp = new TextPaint(Paint.ANTI_ALIAS_FLAG);
        sp.setTypeface(strong);
        if (Build.VERSION.SDK_INT >= 26) sp.setFontVariationSettings("'wght' 800");
        sp.setTextSize(6.5f * cq);
        sp.setLetterSpacing(0.1f);
        sp.setColor(0xffffffff);
        int inner = Math.max(1, Math.round(right - left - 6 * cq));
        sysText = layout(sys, sp, inner, 1, 1f);
        float stripH = 2.6f * cq + sysText.getHeight() + 2 * cq;
        strip.reset();
        float rr = 3 * cq;
        strip.addRoundRect(new RectF(left, top, right, top + stripH), new float[]{rr, rr, rr, rr, 0, 0, 0, 0}, Path.Direction.CW);
        sysX = left + 3 * cq;
        sysY = top + 2.6f * cq;

        TextPaint tp = new TextPaint(Paint.ANTI_ALIAS_FLAG);
        tp.setTypeface(display);
        tp.setColor(0xff1d1a22);
        tp.setTextSize((title.length() <= 12 ? 11.5f : title.length() <= 22 ? 9.6f : 8f) * cq);
        titleBox.set(left + 4 * cq, top + stripH + 3 * cq, right - 4 * cq, bottom - 3 * cq);
        Paint.FontMetrics fm = tp.getFontMetrics();
        titleText = layout(title, tp, Math.max(1, Math.round(titleBox.width())), 4, 1.12f * tp.getTextSize() - (fm.descent - fm.ascent));
        titleX = titleBox.left;
        titleY = titleBox.top + Math.max(0, (titleBox.height() - titleText.getHeight()) / 2);
    }

    private static StaticLayout layout(String text, TextPaint p, int width, int lines, float add) {
        StaticLayout.Builder sb = StaticLayout.Builder.obtain(text, 0, text.length(), p, width)
                .setAlignment(Layout.Alignment.ALIGN_CENTER)
                .setMaxLines(lines)
                .setEllipsize(TextUtils.TruncateAt.END)
                .setIncludePad(false)
                .setBreakStrategy(Layout.BREAK_STRATEGY_BALANCED);
        if (lines > 1) sb.setLineSpacing(add, 1f);
        return sb.build();
    }

    @Override
    public void draw(Canvas c) {
        if (dirty) {   // laid out the first time it's shown after a change, not for every case scrolled past
            prepare();
            dirty = false;
        }
        if (sysText == null) return;
        c.drawRect(getBounds(), bg);
        shade.setColor(0x38000000);   // a soft shadow under it
        c.drawPath(shadow, shade);
        c.drawPath(body, fill);
        c.drawPath(body, edge);
        plain.setColor(lo);
        plain.setAlpha(140);
        for (RectF r : ridges) c.drawRoundRect(r, r.width() / 2, r.width() / 2, plain);
        plain.setAlpha(115);
        float s = label.width() / 84;
        c.drawRoundRect(back, 5 * s, 5 * s, plain);
        plain.setAlpha(178);
        c.drawPath(notch, plain);
        plain.setColor(0xfff3efe6);
        c.drawRoundRect(label, 4 * s, 4 * s, plain);
        plain.setColor(lo);
        c.drawPath(strip, plain);
        c.save();
        c.translate(sysX, sysY);
        sysText.draw(c);
        c.restore();
        c.save();
        c.clipRect(titleBox);
        c.translate(titleX, titleY);
        titleText.draw(c);
        c.restore();
    }

    @Override
    public void setAlpha(int a) {}

    @Override
    public void setColorFilter(ColorFilter f) {}

    @Override
    public int getOpacity() {
        return PixelFormat.OPAQUE;
    }
}

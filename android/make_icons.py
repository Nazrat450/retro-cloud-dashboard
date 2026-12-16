"""Draws the Retro Cloud app icon (the dashboard's purple cartridge, with a cloud on its label) at every size the
web app and the Android app need. Run it again after changing the drawing:  python android/make_icons.py"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "..", "dashboard", "static")
RES = os.path.join(HERE, "app", "src", "main", "res")
PURPLE, CART, LABEL, CLOUD = (125, 85, 199), (239, 234, 248), (125, 85, 199), (255, 255, 255)
S = 1024   # drawn big, then scaled down


def draw(full_bleed, safe):
    """full_bleed: a purple square to the edges (maskable / Android adaptive); else a rounded tile. safe: the part of the
    canvas the cartridge may use (a maskable icon's launcher may crop to a circle of 80%)."""
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if full_bleed:
        d.rectangle([0, 0, S, S], fill=PURPLE)
    else:
        d.rounded_rectangle([0, 0, S - 1, S - 1], radius=S * 0.22, fill=PURPLE)
    m = S * (1 - safe) / 2   # margin around the cartridge
    w = (S - 2 * m) * 0.72
    h = (S - 2 * m) * 0.84
    x0, y0 = (S - w) / 2, (S - h) / 2
    notch = w * 0.2
    d.polygon([(x0, y0), (x0 + w - notch, y0), (x0 + w, y0 + notch), (x0 + w, y0 + h), (x0, y0 + h)], fill=CART)
    # ridges at the top, the label, and a cloud on it
    for i in range(4):
        rx = x0 + w * (0.14 + i * 0.13)
        d.rectangle([rx, y0 + h * 0.05, rx + w * 0.06, y0 + h * 0.15], fill=PURPLE)
    lx0, ly0, lx1, ly1 = x0 + w * 0.12, y0 + h * 0.28, x0 + w * 0.88, y0 + h * 0.78
    d.rounded_rectangle([lx0, ly0, lx1, ly1], radius=w * 0.06, fill=LABEL)
    cx, cy, cw = (lx0 + lx1) / 2, (ly0 + ly1) / 2 + h * 0.03, (lx1 - lx0) * 0.62
    r = cw * 0.2
    d.ellipse([cx - cw / 2, cy - r, cx - cw / 2 + 2 * r, cy + r], fill=CLOUD)
    d.ellipse([cx + cw / 2 - 2 * r, cy - r, cx + cw / 2, cy + r], fill=CLOUD)
    d.ellipse([cx - r * 1.45, cy - r * 2.0, cx + r * 1.45, cy + r * 0.9], fill=CLOUD)
    d.rectangle([cx - cw / 2 + r, cy - r * 0.2, cx + cw / 2 - r, cy + r], fill=CLOUD)
    return im


def save(im, path, size):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im.resize((size, size), Image.LANCZOS).save(path)


tile, bleed = draw(False, 0.86), draw(True, 0.62)
save(tile, os.path.join(STATIC, "app-icon-192.png"), 192)
save(tile, os.path.join(STATIC, "app-icon-512.png"), 512)
save(bleed, os.path.join(STATIC, "app-icon-maskable-512.png"), 512)
for dens, px in {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}.items():
    save(tile, os.path.join(RES, f"mipmap-{dens}", "ic_launcher.png"), px)
    save(bleed, os.path.join(RES, f"mipmap-{dens}", "ic_launcher_round.png"), px)
print("icons written")

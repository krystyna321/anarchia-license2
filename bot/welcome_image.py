# Rysuje obrazek powitalny: kosmos, księżyc, rakieta lądująca na księżycu,
# a na środku awatar osoby, która weszła na serwer.

import io
import math
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1100, 500
S = 2  # rysujemy 2x większe i zmniejszamy -> gładkie krawędzie

FONT_PATHS = [
    "C:/Windows/Fonts/seguibl.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def font(size):
    for p in FONT_PATHS:
        try:
            return ImageFont.truetype(p, size * S)
        except OSError:
            continue
    return ImageFont.load_default(size * S)


def sky(w, h):
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / h
        r = int(8 + 30 * t)
        g = int(6 + 12 * t)
        b = int(28 + 60 * t)
        for x in range(w):
            px[x, y] = (r, g, b)
    return img.convert("RGBA")


def draw_stars(d, w, h, rnd):
    for _ in range(260):
        x, y = rnd.randrange(w), rnd.randrange(int(h * 0.85))
        r = rnd.choice([1, 1, 1, 2, 2, 3]) * S / 2
        c = rnd.randint(170, 255)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(c, c, 255, 255))


def draw_moon(base, cx, cy, r, rnd):
    # poświata
    glow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([cx - r - 40 * S, cy - r - 40 * S, cx + r + 40 * S, cy + r + 40 * S], fill=(180, 190, 255, 90))
    glow = glow.filter(ImageFilter.GaussianBlur(30 * S))
    base.alpha_composite(glow)

    d = ImageDraw.Draw(base)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(196, 198, 210, 255))
    # kratery
    h = base.size[1]
    placed = 0
    while placed < 12:
        x = rnd.uniform(cx - r * 0.7, cx + r * 0.7)
        top = cy - math.sqrt(max(r * r - (x - cx) ** 2, 0))  # krawędź księżyca nad tym x
        if top > h - 30 * S:
            continue
        y = rnd.uniform(top + 25 * S, h)
        cr = rnd.uniform(10, 30) * S
        placed += 1
        d.ellipse([x - cr, y - cr * 0.55, x + cr, y + cr * 0.55], fill=(160, 162, 176, 255))
        d.ellipse([x - cr * 0.8, y - cr * 0.35, x + cr * 0.8, y + cr * 0.5], fill=(175, 177, 190, 255))


def draw_rocket(base, x, y, scale):
    """x, y = środek dolnej krawędzi korpusu."""
    s = scale * S
    d = ImageDraw.Draw(base)

    # płomień (rakieta hamuje nad księżycem)
    flame = Image.new("RGBA", base.size, (0, 0, 0, 0))
    fd = ImageDraw.Draw(flame)
    fd.polygon([(x - 22 * s, y), (x + 22 * s, y), (x, y + 95 * s)], fill=(255, 120, 20, 230))
    fd.polygon([(x - 13 * s, y), (x + 13 * s, y), (x, y + 60 * s)], fill=(255, 220, 80, 255))
    flame = flame.filter(ImageFilter.GaussianBlur(3 * S))
    base.alpha_composite(flame)

    # dysza
    d.polygon([(x - 18 * s, y), (x + 18 * s, y), (x + 12 * s, y - 14 * s), (x - 12 * s, y - 14 * s)],
              fill=(70, 74, 90, 255))
    # skrzydełka
    d.polygon([(x - 28 * s, y - 20 * s), (x - 58 * s, y + 12 * s), (x - 58 * s, y - 30 * s),
               (x - 28 * s, y - 75 * s)], fill=(220, 50, 60, 255))
    d.polygon([(x + 28 * s, y - 20 * s), (x + 58 * s, y + 12 * s), (x + 58 * s, y - 30 * s),
               (x + 28 * s, y - 75 * s)], fill=(220, 50, 60, 255))
    # korpus
    d.rounded_rectangle([x - 32 * s, y - 170 * s, x + 32 * s, y - 10 * s], radius=26 * s,
                        fill=(238, 240, 246, 255))
    d.rectangle([x - 32 * s, y - 40 * s, x + 32 * s, y - 28 * s], fill=(220, 50, 60, 255))
    # czubek
    d.chord([x - 32 * s, y - 230 * s, x + 32 * s, y - 100 * s], 180, 360, fill=(220, 50, 60, 255))
    # okienko
    d.ellipse([x - 17 * s, y - 135 * s, x + 17 * s, y - 101 * s], fill=(90, 95, 115, 255))
    d.ellipse([x - 12 * s, y - 130 * s, x + 12 * s, y - 106 * s], fill=(110, 200, 255, 255))
    d.ellipse([x - 7 * s, y - 126 * s, x - 1 * s, y - 120 * s], fill=(230, 250, 255, 255))


def circle_avatar(avatar_bytes, size):
    try:
        av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
    except Exception:
        av = Image.new("RGBA", (256, 256), (88, 101, 242, 255))
    av = av.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(av, (0, 0), mask)
    return out


def text_centered(d, cx, y, text, f, fill, shadow=(0, 0, 0, 180)):
    w = d.textlength(text, font=f)
    d.text((cx - w / 2 + 3 * S, y + 3 * S), text, font=f, fill=shadow)
    d.text((cx - w / 2, y), text, font=f, fill=fill)


def make_welcome_image(avatar_bytes: bytes, name: str, member_number: int, seed: int = 0) -> io.BytesIO:
    w, h = W * S, H * S
    rnd = random.Random(seed)
    base = sky(W, H).resize((w, h))
    d = ImageDraw.Draw(base)
    draw_stars(d, w, h, rnd)

    # mała Ziemia w rogu
    ex, ey, er = 110 * S, 95 * S, 45 * S
    d.ellipse([ex - er, ey - er, ex + er, ey + er], fill=(40, 110, 220, 255))
    d.ellipse([ex - er * 0.6, ey - er * 0.5, ex + er * 0.1, ey + er * 0.2], fill=(60, 170, 90, 255))
    d.ellipse([ex + er * 0.1, ey + er * 0.1, ex + er * 0.7, ey + er * 0.6], fill=(60, 170, 90, 255))

    # księżyc na dole
    draw_moon(base, w // 2, int(h + 470 * S), 600 * S, rnd)

    # rakieta lądująca po prawej
    draw_rocket(base, 900 * S, 330 * S, 0.85)

    # awatar na środku z poświatą i ramką
    av_size = 210 * S
    cx, cy = w // 2, 165 * S
    glow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([cx - av_size // 2 - 18 * S, cy - av_size // 2 - 18 * S,
                                  cx + av_size // 2 + 18 * S, cy + av_size // 2 + 18 * S],
                                 fill=(120, 140, 255, 160))
    base.alpha_composite(glow.filter(ImageFilter.GaussianBlur(14 * S)))
    d = ImageDraw.Draw(base)
    ring = 8 * S
    d.ellipse([cx - av_size // 2 - ring, cy - av_size // 2 - ring,
               cx + av_size // 2 + ring, cy + av_size // 2 + ring], fill=(255, 255, 255, 255))
    base.alpha_composite(circle_avatar(avatar_bytes, av_size), (cx - av_size // 2, cy - av_size // 2))

    # napisy
    d = ImageDraw.Draw(base)
    name = name if len(name) <= 22 else name[:21] + "…"
    text_centered(d, cx, 290 * S, f"Witaj, {name}!", font(46), (255, 255, 255, 255))
    text_centered(d, cx, 352 * S, f"Wylądowałeś na serwerze jako #{member_number}",
                  font(26), (225, 230, 255, 255))

    out = base.resize((W, H), Image.LANCZOS).convert("RGB")
    buf = io.BytesIO()
    out.save(buf, "PNG")
    buf.seek(0)
    return buf


if __name__ == "__main__":
    # podgląd: python welcome_image.py
    demo = Image.new("RGB", (256, 256), (88, 101, 242))
    ImageDraw.Draw(demo).ellipse([70, 50, 186, 166], fill=(255, 255, 255))
    b = io.BytesIO()
    demo.save(b, "PNG")
    with open("podglad_powitania.png", "wb") as f:
        f.write(make_welcome_image(b.getvalue(), "Krystian", 42).read())
    print("Zapisano podglad_powitania.png")

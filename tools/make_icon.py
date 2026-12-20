"""Genera l'icona Claqo (ciak) in .ico multi-risoluzione + PNG di anteprima.

Uso (dalla cartella del progetto): .venv\Scripts\python.exe tools\make_icon.py <cartella>
Scrive claqo.ico + anteprime PNG; copiare claqo.ico in tools/.
"""
import math
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

S = 1024  # tela di lavoro, poi ridotta
ORANGE_HI = (240, 122, 70)
ORANGE_LO = (196, 72, 34)
CREAM = (246, 236, 224)
INK = (24, 22, 21)


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(len(a)))


def vgradient(size, top, bottom):
    w, h = size
    g = Image.new("RGB", (1, h))
    for y in range(h):
        g.putpixel((0, y), lerp(top, bottom, y / max(1, h - 1)))
    return g.resize((w, h))


def diag_gradient(size, c1, c2):
    w, h = size
    small = Image.new("RGB", (64, 64))
    for y in range(64):
        for x in range(64):
            small.putpixel((x, y), lerp(c1, c2, (x + y) / 126))
    return small.resize((w, h), Image.BILINEAR)


def rounded_mask(size, box, r):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle(box, r, fill=255)
    return m


def poly_mask(size, pts):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).polygon(pts, fill=255)
    return m


def rotate_pts(pts, origin, deg):
    a = math.radians(deg)
    ox, oy = origin
    out = []
    for x, y in pts:
        dx, dy = x - ox, y - oy
        out.append((ox + dx * math.cos(a) - dy * math.sin(a),
                    oy + dx * math.sin(a) + dy * math.cos(a)))
    return out


def stripes_layer(size, period, angle_deg, c1, c2):
    """Strisce diagonali alternate su tutta la tela."""
    w, h = size
    big = Image.new("RGB", (w * 2, h * 2), c1)
    d = ImageDraw.Draw(big)
    for x in range(-w * 2, w * 4, period):
        d.polygon([(x, 0), (x + period / 2, 0), (x + period / 2, h * 2), (x, h * 2)], fill=c2)
    big = big.rotate(angle_deg, resample=Image.BICUBIC)
    return big.crop((w // 2, h // 2, w // 2 + w, h // 2 + h))


def render(detail=True):
    size = (S, S)
    img = Image.new("RGBA", size, (0, 0, 0, 0))

    # --- fondo: quadrato arrotondato, grafite con bagliore caldo ------------
    tile = (0, 0, S, S)
    radius = int(S * 0.225)
    bg = vgradient(size, (44, 42, 41), (16, 15, 15)).convert("RGBA")
    glow = Image.new("L", size, 0)
    ImageDraw.Draw(glow).ellipse((-S * 0.25, S * 0.45, S * 0.85, S * 1.45), fill=120)
    glow = glow.filter(ImageFilter.GaussianBlur(S * 0.14))
    warm = Image.new("RGBA", size, ORANGE_LO + (0,))
    warm.putalpha(glow.point(lambda v: int(v * 0.55)))
    bg = Image.alpha_composite(bg, warm)
    tile_mask = rounded_mask(size, tile, radius)
    img.paste(bg, (0, 0), tile_mask)

    # filo di luce sul bordo alto
    rim = Image.new("L", size, 0)
    rd = ImageDraw.Draw(rim)
    rd.rounded_rectangle((3, 3, S - 4, S - 4), radius - 3, outline=255, width=max(2, S // 170))
    fade = vgradient(size, (90, 90, 90), (0, 0, 0)).convert("L")
    rim = ImageChops.multiply(rim, fade)
    light = Image.new("RGBA", size, (255, 240, 225, 0))
    light.putalpha(rim)
    img = Image.alpha_composite(img, light)

    # --- geometria del ciak --------------------------------------------------
    bx0, bx1 = S * 0.20, S * 0.80          # corpo
    by0, by1 = S * 0.47, S * 0.80
    stick_h = S * 0.105                    # spessore asticelle
    gap = S * 0.018
    sy1 = by0 - gap                        # asticella fissa
    sy0 = sy1 - stick_h
    hinge = (bx0 + S * 0.01, sy0)          # cerniera in alto a sinistra
    arm_rect = [(bx0, sy0 - gap - stick_h), (bx1 + S * 0.01, sy0 - gap - stick_h),
                (bx1 + S * 0.01, sy0 - gap), (bx0, sy0 - gap)]
    arm = rotate_pts(arm_rect, hinge, -17)  # asticella aperta

    # ombra morbida sotto tutto il ciak
    sh = Image.new("L", size, 0)
    sd = ImageDraw.Draw(sh)
    sd.rounded_rectangle((bx0 + S * 0.02, by0 + S * 0.05, bx1 + S * 0.02, by1 + S * 0.06), S * 0.05, fill=170)
    sd.polygon([(x + S * 0.02, y + S * 0.05) for x, y in arm], fill=110)
    sh = sh.filter(ImageFilter.GaussianBlur(S * 0.035))
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    shadow.putalpha(ImageChops.multiply(sh, tile_mask))
    img = Image.alpha_composite(img, shadow)

    # corpo arancio con gradiente
    body_mask = rounded_mask(size, (bx0, by0, bx1, by1), int(S * 0.045))
    body = diag_gradient(size, ORANGE_HI, ORANGE_LO).convert("RGBA")
    img.paste(body, (0, 0), body_mask)
    # riflesso sul bordo alto del corpo
    hl = Image.new("L", size, 0)
    ImageDraw.Draw(hl).rounded_rectangle((bx0 + S * 0.01, by0 + S * 0.008, bx1 - S * 0.01, by0 + S * 0.05),
                                         int(S * 0.03), fill=70)
    hl = hl.filter(ImageFilter.GaussianBlur(S * 0.01))
    hil = Image.new("RGBA", size, (255, 255, 255, 0))
    hil.putalpha(ImageChops.multiply(hl, body_mask))
    img = Image.alpha_composite(img, hil)

    # asticelle a strisce (crema / inchiostro); da piccola: tinta unita
    fixed = [(bx0, sy0), (bx1, sy0), (bx1, sy1), (bx0, sy1)]
    if detail:
        stripes = stripes_layer(size, int(S * 0.15), -32, CREAM, INK).convert("RGBA")
    else:
        stripes = Image.new("RGBA", size, CREAM + (255,))
    for pts in (fixed, arm):
        m = poly_mask(size, pts)
        # angoli leggermente arrotondati
        m = m.filter(ImageFilter.GaussianBlur(S * 0.004)).point(lambda v: 255 if v > 127 else 0)
        img.paste(stripes, (0, 0), m)
        edge = Image.new("RGBA", size, (0, 0, 0, 0))
        ImageDraw.Draw(edge).polygon(pts, outline=INK + (255,), width=max(2, S // 110))
        img = Image.alpha_composite(img, edge)

    # perno della cerniera
    r = S * 0.03
    hx, hy = hinge[0] + S * 0.02, hinge[1] - gap / 2
    ImageDraw.Draw(img).ellipse((hx - r, hy - r, hx + r, hy + r), fill=INK + (255,),
                                outline=ORANGE_HI + (255,), width=max(2, S // 140))

    # monogramma Claqo sul corpo: disco a tre quarti (manca il quarto in
    # alto a destra) con il punto al vertice, come claqo-monogram.svg
    cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
    R = S * 0.112
    pm = Image.new("L", size, 0)
    ImageDraw.Draw(pm).pieslice((cx - R, cy - R, cx + R, cy + R), 0, 270, fill=255)
    mono = Image.new("RGBA", size, CREAM + (255,))
    img.paste(mono, (0, 0), pm)
    dr = S * 0.026
    ImageDraw.Draw(img).ellipse((cx - dr, cy - dr, cx + dr, cy + dr), fill=INK + (255,))

    # tutto dentro il quadrato arrotondato
    alpha = ImageChops.multiply(img.getchannel("A"), tile_mask)
    img.putalpha(alpha)
    return img


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    big = render(detail=True)
    small = render(detail=False)
    sizes = [256, 128, 64, 48, 32, 24, 16]
    frames = []
    for s in sizes:
        src = big if s >= 48 else small
        frames.append(src.resize((s, s), Image.LANCZOS))
    frames[0].save(out / "claqo.ico", format="ICO", sizes=[(s, s) for s in sizes],
                   append_images=frames[1:])
    big.resize((512, 512), Image.LANCZOS).save(out / "claqo-icon-512.png")
    # anteprima: le misure affiancate su sfondo chiaro e scuro
    prev = Image.new("RGBA", (900, 330), (238, 238, 238, 255))
    ImageDraw.Draw(prev).rectangle((0, 165, 900, 330), fill=(32, 34, 40, 255))
    x = 20
    for f in frames:
        prev.alpha_composite(f, (x, 140 - f.height // 2 - 0))
        prev.alpha_composite(f, (x, 305 - f.height))
        x += f.width + 20
    prev.save(out / "preview.png")
    print("ok", out)


if __name__ == "__main__":
    main()

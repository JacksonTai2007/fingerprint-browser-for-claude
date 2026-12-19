"""Draw the product icon and the installer images (needs Pillow). The results are committed, so building the installer
does not need this script; run it again only after changing the drawing:

    python packaging/make_assets.py

The fingerprint is our own drawing (nested loops on a blue tile), not a glyph of a Microsoft font. Small icon sizes use
fewer and thicker ridges so the mark stays readable at 16 px.

Writes packaging/assets/app.ico, packaging/assets/wizard-*.png, ui/img/logo.svg and ui/img/icon.png.
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
ASSETS = HERE / 'assets'
UI = HERE.parent / 'ui' / 'img'

# Tile and ridges on a 256 x 256 grid. A ridge is a list of drawing commands: ('arc', cx, cy, r, start, end) in degrees
# (0 = right, clockwise) or ('line', x0, y0, x1, y1). Consecutive commands that touch are joined by the round caps.
TILE = (12, 12, 244, 244, 54)
TOP, BOTTOM = (38, 139, 232), (0, 78, 160)
CX, CY = 128, 122


def loop(r, left, right, start=180, end=360):
    """An inverted U of radius r with legs down to y = left / right (None: no leg on that side)."""
    parts = [('arc', CX, CY, r, start, end)]
    if left:
        parts.append(('line', CX - r, CY, CX - r, left))
    if right:
        parts.append(('line', CX + r, CY, CX + r, right))
    return parts


FULL = {'width': 11.5, 'ridges': [
    loop(11, 168, 216),
    loop(32.5, 208, 196),
    loop(54, 192, 150) + [('line', CX + 54, 172, CX + 54, 184)],
    loop(75.5, 134, 162, 180, 262) + [('line', CX - 75.5, 156, CX - 75.5, 166)] + [('arc', CX, CY, 75.5, 284, 360)],
]}
MEDIUM = {'width': 17, 'ridges': [
    loop(15, 176, 212),
    loop(45, 200, 182),
    loop(75, 154, 154),
]}
SMALL = {'width': 23, 'ridges': [
    loop(21, 196, 204),
    loop(63, 176, 168),
]}


def drawing(size):
    return SMALL if size <= 20 else MEDIUM if size <= 40 else FULL


def tile(size, scale=8, margin=True):
    """One icon image of size x size pixels, drawn at `scale` times the size and reduced."""
    n = size * scale
    k = n / 256
    x0, y0, x1, y1, radius = TILE if margin and size > 24 else (4, 4, 252, 252, 56)
    mask = Image.new('L', (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle([x0 * k, y0 * k, x1 * k - 1, y1 * k - 1], radius * k, fill=255)
    column = Image.new('RGB', (1, n))
    for y in range(n):
        t = y / (n - 1)
        column.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM)))
    image = Image.new('RGBA', (n, n), (0, 0, 0, 0))
    image.paste(column.resize((n, n)), (0, 0), mask)
    image.alpha_composite(ridges(n, drawing(size), (255, 255, 255, 255)))
    return image.resize((size, size), Image.LANCZOS)


def ridges(n, spec, color):
    """The ridges alone on a transparent n x n image."""
    layer = Image.new('RGBA', (n, n), color[:3] + (0,))
    draw = ImageDraw.Draw(layer)
    k, w = n / 256, spec['width']

    def dot(x, y):
        r = w / 2
        draw.ellipse([(x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k], fill=color)
    for parts in spec['ridges']:
        for part in parts:
            if part[0] == 'line':
                _, ax, ay, bx, by = part
                draw.line([ax * k, ay * k, bx * k, by * k], fill=color, width=round(w * k))
                dot(ax, ay)
                dot(bx, by)
            else:
                _, cx, cy, r, start, end = part
                o = r + w / 2
                draw.arc([(cx - o) * k, (cy - o) * k, (cx + o) * k, (cy + o) * k], start, end, fill=color, width=round(w * k))
                for angle in (start, end):
                    a = math.radians(angle)
                    dot(cx + r * math.cos(a), cy + r * math.sin(a))
    return layer


def svg():
    """The same drawing as ui/img/logo.svg (title bar of the interface)."""
    def point(cx, cy, r, angle):
        a = math.radians(angle)
        return f'{cx + r * math.cos(a):.2f} {cy + r * math.sin(a):.2f}'
    d = []
    for parts in FULL['ridges']:
        for part in parts:
            if part[0] == 'line':
                d.append(f'M{part[1]:g} {part[2]:g}L{part[3]:g} {part[4]:g}')
            else:
                _, cx, cy, r, start, end = part
                d.append(f'M{point(cx, cy, r, start)}A{r:g} {r:g} 0 {int(end - start > 180)} 1 {point(cx, cy, r, end)}')
    x0, y0, x1, y1, radius = TILE
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256"><defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
            f'<stop stop-color="#{TOP[0]:02x}{TOP[1]:02x}{TOP[2]:02x}"/><stop offset="1" stop-color="#{BOTTOM[0]:02x}{BOTTOM[1]:02x}{BOTTOM[2]:02x}"/>'
            f'</linearGradient></defs><rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" rx="{radius}" fill="url(#g)"/>'
            f'<path d="{"".join(d)}" fill="none" stroke="#fff" stroke-width="{FULL["width"]:g}" stroke-linecap="round"/></svg>\n')


def wizard_side(width, height, dark):
    """The tall picture on the first and last wizard page: large faint ridges behind the icon, transparent around them."""
    s = 4
    w, h = width * s, height * s
    image = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    big = round(h * 0.92)
    tint = (120, 180, 245) if dark else (0, 95, 184)
    faint = ridges(big, FULL, tint + (255,))
    faint.putalpha(faint.getchannel('A').point(lambda a: a * (34 if dark else 26) // 255))
    image.alpha_composite(faint, (round(w * 0.5 - big * 0.5), round(h * 0.30)))
    icon = round(w * 0.56)
    mark = tile(icon, 2)
    shadow = Image.new('RGBA', image.size, (0, 0, 0, 0))
    at = (round((w - icon) / 2), round(h * 0.15))
    shadow.paste((0, 0, 0, 70 if dark else 46), (at[0], at[1] + round(icon * 0.05)), mark.getchannel('A'))
    image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(icon * 0.05)))
    image.alpha_composite(mark, at)
    return image.resize((width, height), Image.LANCZOS)


def main():
    ASSETS.mkdir(exist_ok=True)
    UI.mkdir(exist_ok=True)
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
    images = [tile(n) for n in sizes]
    images[-1].save(ASSETS / 'app.ico', format='ICO', sizes=[(n, n) for n in sizes], append_images=images[:-1])
    images[-1].save(UI / 'icon.png', optimize=True)
    (UI / 'logo.svg').write_text(svg(), encoding='utf-8', newline='\n')
    # Setup picks the size that fits the display scale (Inno Setup help, WizardImageFile): 100, 125, 150 and 200 %
    for n in (58, 77, 97, 124):
        tile(n).save(ASSETS / f'wizard-small-{n}.png', optimize=True)
    for width, height in ((202, 386), (269, 515), (336, 643), (430, 824)):
        for dark in (False, True):
            wizard_side(width, height, dark).save(ASSETS / f'wizard-side-{width}{"-dark" if dark else ""}.png', optimize=True)
    print('wrote', ', '.join(sorted(p.name for p in ASSETS.iterdir())), 'and ui/img/logo.svg, ui/img/icon.png')


if __name__ == '__main__':
    main()

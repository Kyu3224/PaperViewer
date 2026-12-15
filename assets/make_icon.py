"""Draw the app icon (original artwork) and build assets/PaperLibrary.icns.

Red-pink gradient rounded square, a paper sheet with a bookmark ribbon and a
sparkle. MuPDF's SVG renderer has no gradients, so the background gradient is
drawn as thin strips clipped to the rounded square by hand.

    .venv/bin/python assets/make_icon.py      (needs PyMuPDF; macOS sips/iconutil)
"""
import math
import os
import shutil
import subprocess
import tempfile

import fitz

HERE = os.path.dirname(os.path.abspath(__file__))
X, Y, S, R = 100, 100, 824, 185          # rounded square inside the 1024 canvas


def _mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(round(a[k] + (b[k] - a[k]) * t) for k in range(3))


def _extent(y):
    if y < Y or y > Y + S:
        return None
    dy = max(Y + R - y, y - (Y + S - R), 0)
    dx = R - math.sqrt(max(R * R - dy * dy, 0)) if dy else 0
    return X + dx, X + S - dx


def _strips(top, bottom, dy=0, opacity=None, step=1):
    op = f' fill-opacity="{opacity}"' if opacity else ""
    out = []
    for y in range(Y, Y + S, step):
        e = _extent(y + step / 2)
        if e:
            out.append(f'<rect x="{e[0]:.2f}" y="{y + dy}" width="{e[1] - e[0]:.2f}" '
                       f'height="{step + 0.5}" fill="{_mix(top, bottom, (y - Y) / S)}"{op}/>')
    return "\n".join(out)


def _sparkle(cx, cy, r):
    k1, k2 = 0.14 * r, 0.3 * r
    return (f"M {cx} {cy - r} C {cx + k1} {cy - k2} {cx + k2} {cy - k1} {cx + r} {cy} "
            f"C {cx + k2} {cy + k1} {cx + k1} {cy + k2} {cx} {cy + r} "
            f"C {cx - k1} {cy + k2} {cx - k2} {cy + k1} {cx - r} {cy} "
            f"C {cx - k2} {cy - k1} {cx - k1} {cy - k2} {cx} {cy - r} Z")


def svg():
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">
{_strips("#000000", "#000000", dy=14, opacity="0.10")}
{_strips("#FF7A93", "#EE1D3C")}
<g transform="rotate(-8 512 520)">
  <rect x="318" y="262" width="360" height="470" rx="34" fill="#FFFFFF" fill-opacity="0.38"/>
</g>
<path d="M 372 250 L 600 250 L 706 356 L 706 758 Q 706 786 678 786 L 372 786 Q 344 786 344 758 L 344 278 Q 344 250 372 250 Z" fill="#FFFFFF"/>
<path d="M 600 250 L 600 334 Q 600 356 622 356 L 706 356 Z" fill="#FFC9D2"/>
<rect x="396" y="436" width="250" height="28" rx="14" fill="#F2344F"/>
<rect x="396" y="500" width="250" height="20" rx="10" fill="#F9B5C1"/>
<rect x="396" y="550" width="214" height="20" rx="10" fill="#F9B5C1"/>
<rect x="396" y="600" width="236" height="20" rx="10" fill="#F9B5C1"/>
<rect x="396" y="650" width="140" height="20" rx="10" fill="#F9B5C1"/>
<path d="M 412 226 L 494 226 L 494 372 L 453 338 L 412 372 Z" fill="#B0102A"/>
<path d="{_sparkle(632, 712, 46)}" fill="#B0102A"/>
<path d="{_sparkle(672, 644, 18)}" fill="#F2344F"/>
</svg>'''


def main():
    tmp = tempfile.mkdtemp()
    try:
        src = os.path.join(tmp, "icon.svg")
        with open(src, "w") as f:
            f.write(svg())
        big = os.path.join(HERE, "icon_1024.png")
        fitz.open(src)[0].get_pixmap(alpha=True).save(big)
        iconset = os.path.join(tmp, "PaperLibrary.iconset")
        os.makedirs(iconset)
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                px = size * scale
                name = f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
                subprocess.run(["sips", "-z", str(px), str(px), big, "--out",
                                os.path.join(iconset, name)], check=True, capture_output=True)
        subprocess.run(["iconutil", "-c", "icns", iconset, "-o",
                        os.path.join(HERE, "PaperLibrary.icns")], check=True)
        print("wrote assets/icon_1024.png and assets/PaperLibrary.icns")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()

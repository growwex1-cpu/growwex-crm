"""
Small server-side chart renderer (Pillow only) used by the PDF and Word exports.

Why not matplotlib: it is a ~30 MB dependency and several hundred MB of RAM on the hosting plan. These charts
draw straight from the same report data the web charts use, with the same brand palette, and return PNG bytes.
Every function returns None when there is nothing to draw, so exports never contain empty charts.
"""
import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
PALETTE = ["#1D6BF3", "#12A150", "#F2A516", "#7C4DDB", "#E5484D", "#0EA5C6", "#64748B", "#D6409F"]
INK, MUTED, GRID, BG = "#0F1F4B", "#5B6B8C", "#E3E9F4", "#FFFFFF"
SCALE = 2                      # draw at 2x, saved as-is (crisp in PDF/Word)


def _font(size, bold=False):
    try:
        return ImageFont.truetype(str(FONT_DIR / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")), size * SCALE)
    except OSError:
        return ImageFont.load_default(size * SCALE)


def _canvas(w, h):
    img = Image.new("RGB", (w * SCALE, h * SCALE), BG)
    return img, ImageDraw.Draw(img)


def _png(img):
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def _text(d, xy, text, font, fill=INK, anchor="la"):
    d.text((xy[0] * SCALE, xy[1] * SCALE), str(text), font=font, fill=fill, anchor=anchor)


def _fit(d, text, font, max_px):
    text = str(text)
    if d.textlength(text, font=font) <= max_px * SCALE:
        return text
    while text and d.textlength(text + "…", font=font) > max_px * SCALE:
        text = text[:-1]
    return text + "…"


def _nice_max(v):
    if v <= 0:
        return 1
    exp = 10 ** int(math.floor(math.log10(v)))
    for m in (1, 2, 5, 10):
        if v <= m * exp:
            return m * exp
    return 10 * exp


def donut(rows, title=None, w=620, h=330, unit="leads"):
    """rows: [{'label','value'}]; zero rows are skipped. Legend shows count and percentage."""
    rows = [r for r in rows if r["value"] > 0]
    total = sum(r["value"] for r in rows)
    if not total:
        return None
    img, d = _canvas(w, h)
    if title:
        _text(d, (16, 12), title, _font(14, True))
    cx, cy, R, r = 150, 175 if title else 165, 112, 68
    box = [(cx - R) * SCALE, (cy - R) * SCALE, (cx + R) * SCALE, (cy + R) * SCALE]
    start = -90
    for i, row in enumerate(rows):
        sweep = 360 * row["value"] / total
        d.pieslice(box, start, start + sweep, fill=row.get('color') or PALETTE[i % len(PALETTE)], outline=BG, width=2 * SCALE)
        start += sweep
    d.ellipse([(cx - r) * SCALE, (cy - r) * SCALE, (cx + r) * SCALE, (cy + r) * SCALE], fill=BG)
    _text(d, (cx, cy - 8), f"{total:,}", _font(24, True), anchor="mm")
    _text(d, (cx, cy + 16), unit, _font(11), MUTED, anchor="mm")
    y, f = 62 if title else 40, _font(12)
    for i, row in enumerate(rows):
        d.rounded_rectangle([300 * SCALE, y * SCALE, 314 * SCALE, (y + 14) * SCALE], radius=3 * SCALE, fill=row.get('color') or PALETTE[i % len(PALETTE)])
        _text(d, (324, y - 1), _fit(d, row["label"], f, 170), f)
        _text(d, (w - 14, y - 1), f"{row['value']:,} · {row['value'] * 100 / total:.1f}%", f, MUTED, anchor="ra")
        y += 27
    return _png(img)


def hbar(rows, title=None, w=620, h=None, show_percent=False):
    """Horizontal bars. rows: [{'label','value','percent'?}]"""
    rows = [r for r in rows if r["value"] is not None]
    if not rows or not any(r["value"] for r in rows):
        return None
    h = h or (70 + 38 * len(rows))
    img, d = _canvas(w, h)
    if title:
        _text(d, (16, 12), title, _font(14, True))
    left, right, top = 225, 95, 50 if title else 20
    mx = max(r["value"] for r in rows)
    f = _font(12)
    for i, r in enumerate(rows):
        y = top + i * 38
        _text(d, (16, y + 11), _fit(d, r["label"], f, left - 24), f)
        bw = (w - left - right) * (r["value"] / mx if mx else 0)
        d.rounded_rectangle([left * SCALE, (y + 4) * SCALE, (left + max(bw, 2)) * SCALE, (y + 28) * SCALE], radius=4 * SCALE, fill=PALETTE[0] if i else PALETTE[0])
        label = f"{r['value']:,}" + (f" · {r['percent']}%" if show_percent and r.get("percent") is not None else "")
        _text(d, (left + bw + 8, y + 10), label, f, MUTED)
    return _png(img)


def line(labels, series, title=None, w=760, h=330):
    """series: [{'name','values'}] - None values are skipped (gaps)."""
    if not labels or not any(v for s in series for v in s["values"] if v):
        return None
    img, d = _canvas(w, h)
    if title:
        _text(d, (16, 12), title, _font(14, True))
    L, R, T, B = 52, 18, 52 if title else 24, 56
    pw, ph = w - L - R, h - T - B
    mx = _nice_max(max(v for s in series for v in s["values"] if v is not None))
    f = _font(11)
    for t in range(5):
        y = T + ph - ph * t / 4
        d.line([L * SCALE, y * SCALE, (L + pw) * SCALE, y * SCALE], fill=GRID, width=SCALE)
        _text(d, (L - 8, y), f"{mx * t / 4:g}", f, MUTED, anchor="rm")
    n = len(labels)
    step = max(1, math.ceil(n / 8))
    for i, lab in enumerate(labels):
        if i % step == 0:
            x = L + (pw * i / (n - 1) if n > 1 else pw / 2)
            _text(d, (x, T + ph + 10), lab, f, MUTED, anchor="ra" if (n > 1 and i / (n - 1) > 0.97) else "ma")
    for si, s in enumerate(series):
        pts = [(L + (pw * i / (n - 1) if n > 1 else pw / 2), T + ph - ph * (v / mx)) for i, v in enumerate(s["values"]) if v is not None]
        color = PALETTE[si % len(PALETTE)]
        if len(pts) > 1:
            d.line([(x * SCALE, y * SCALE) for x, y in pts], fill=color, width=3 * SCALE, joint="curve")
        for x, y in pts if n <= 40 else pts[::max(1, n // 20)]:
            d.ellipse([(x - 3) * SCALE, (y - 3) * SCALE, (x + 3) * SCALE, (y + 3) * SCALE], fill=BG, outline=color, width=2 * SCALE)
    if len(series) > 1:
        x = L
        for si, s in enumerate(series):
            d.rounded_rectangle([x * SCALE, (h - 22) * SCALE, (x + 12) * SCALE, (h - 10) * SCALE], radius=3 * SCALE, fill=PALETTE[si % len(PALETTE)])
            _text(d, (x + 18, h - 23), s["name"], f, INK)
            x += 40 + d.textlength(s["name"], font=f) / SCALE
    return _png(img)


def grouped_bars(labels, series, title=None, w=760, h=340):
    """Vertical grouped bars; series: [{'name','values'}]."""
    if not labels or not any(v for s in series for v in s["values"]):
        return None
    img, d = _canvas(w, h)
    if title:
        _text(d, (16, 12), title, _font(14, True))
    L, R, T, B = 48, 16, 52 if title else 24, 70
    pw, ph = w - L - R, h - T - B
    mx = _nice_max(max(v for s in series for v in s["values"]))
    f = _font(11)
    for t in range(5):
        y = T + ph - ph * t / 4
        d.line([L * SCALE, y * SCALE, (L + pw) * SCALE, y * SCALE], fill=GRID, width=SCALE)
        _text(d, (L - 8, y), f"{mx * t / 4:g}", f, MUTED, anchor="rm")
    n, k = len(labels), len(series)
    slot = pw / n
    bw = min(26, (slot * 0.78) / k)
    for i, lab in enumerate(labels):
        x0 = L + slot * i + (slot - bw * k) / 2
        for si, s in enumerate(series):
            v = s["values"][i]
            top = T + ph - ph * (v / mx)
            if v:
                d.rectangle([(x0 + si * bw) * SCALE, top * SCALE, (x0 + (si + 1) * bw - 2) * SCALE, (T + ph) * SCALE], fill=PALETTE[si % len(PALETTE)])
        _text(d, (L + slot * i + slot / 2, T + ph + 8), _fit(d, lab.split()[0], f, slot - 4), f, MUTED, anchor="ma")
    x = L
    for si, s in enumerate(series):
        d.rounded_rectangle([x * SCALE, (h - 24) * SCALE, (x + 12) * SCALE, (h - 12) * SCALE], radius=3 * SCALE, fill=PALETTE[si % len(PALETTE)])
        _text(d, (x + 18, h - 25), s["name"], f, INK)
        x += 40 + d.textlength(s["name"], font=f) / SCALE
    return _png(img)

"""Small server-side SVG charts (no JavaScript libraries, no CDN).

Every mark carries ``data-tip`` text; static/app.js shows it as a tooltip.
"""

from __future__ import annotations

import math
from html import escape
from typing import Iterable, Optional, Sequence

GRID = "#2a323c"
AXIS_TEXT = "#8592a0"
SURFACE = "#11161d"


def isk(value: Optional[float], digits: int = 2) -> str:
    """1340000000 -> '1.34 B'."""
    if value is None:
        return "—"
    v = float(value)
    sign = "-" if v < 0 else ""
    v = abs(v)
    for limit, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "k")):
        if v >= limit:
            return f"{sign}{v / limit:.{digits}f} {suffix}"
    return f"{sign}{v:.0f}"


def _tip(text: str) -> str:
    return f' data-tip="{escape(text, quote=True)}" tabindex="0"'


def donut(slices: Sequence, size: int = 240, thickness: int = 34,
          center_label: str = "TOTALE") -> str:
    """Donut of slices (objects with label, value, color)."""
    total = sum(s.value for s in slices)
    r = size / 2
    ro, ri = r - 2, r - 2 - thickness
    parts = [f'<svg class="donut" viewBox="0 0 {size} {size}" role="img" '
             f'aria-label="{escape(center_label)} {isk(total)} ISK">']
    if total <= 0:
        parts.append(f'<circle cx="{r}" cy="{r}" r="{(ro + ri) / 2}" fill="none" '
                     f'stroke="{GRID}" stroke-width="{thickness}"/>')
    elif len(slices) == 1:
        s = slices[0]
        parts.append(f'<circle cx="{r}" cy="{r}" r="{(ro + ri) / 2}" fill="none" '
                     f'stroke="{s.color}" stroke-width="{thickness}"'
                     f'{_tip(f"{s.label}: {isk(s.value)} ISK (100%)")}/>')
    else:
        angle = -math.pi / 2
        for s in slices:
            if s.value <= 0:
                continue
            sweep = 2 * math.pi * s.value / total
            a0, a1 = angle, angle + sweep
            large = 1 if sweep > math.pi else 0
            p = [
                (r + ro * math.cos(a0), r + ro * math.sin(a0)),
                (r + ro * math.cos(a1), r + ro * math.sin(a1)),
                (r + ri * math.cos(a1), r + ri * math.sin(a1)),
                (r + ri * math.cos(a0), r + ri * math.sin(a0)),
            ]
            d = (f"M{p[0][0]:.2f},{p[0][1]:.2f} A{ro},{ro} 0 {large} 1 {p[1][0]:.2f},{p[1][1]:.2f} "
                 f"L{p[2][0]:.2f},{p[2][1]:.2f} A{ri},{ri} 0 {large} 0 {p[3][0]:.2f},{p[3][1]:.2f} Z")
            pct = 100 * s.value / total
            parts.append(f'<path d="{d}" fill="{s.color}" stroke="{SURFACE}" stroke-width="2"'
                         f'{_tip(f"{s.label}: {isk(s.value)} ISK ({pct:.1f}%)")}/>')
            angle = a1
    parts.append(f'<text x="{r}" y="{r - 8}" class="donut-k">{escape(center_label)}</text>')
    parts.append(f'<text x="{r}" y="{r + 16}" class="donut-v">{isk(total)} ISK</text>')
    parts.append("</svg>")
    return "".join(parts)


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1.0
    exp = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * exp:
            return m * exp
    return 10 * exp


def _scale(vmin_raw: float, vmax_raw: float) -> tuple[float, float, list[float]]:
    """Axis range and ticks. Positive-only data keeps 0..nice max in 4 steps;
    data below zero gets a range that spans it, with 0 on a tick."""
    if vmin_raw >= 0:
        vmax = _nice_max(vmax_raw)
        return 0.0, vmax, [vmax * i / 4 for i in range(5)]
    step = _nice_max((max(vmax_raw, 0) - vmin_raw) / 4)
    vmax = math.ceil(max(vmax_raw, 0) / step) * step
    vmin = math.floor(vmin_raw / step) * step
    n = int(round((vmax - vmin) / step))
    return vmin, vmax, [vmin + step * i for i in range(n + 1)]


def _y_axis(height: int, top: int, bottom: int, left: int, width: int, vmax: float,
            vmin: float = 0.0, ticks: Optional[list[float]] = None) -> list[str]:
    out = []
    ph = height - top - bottom
    ticks = ticks if ticks is not None else [vmax * i / 4 for i in range(5)]
    for v in ticks:
        y = height - bottom - ph * (v - vmin) / ((vmax - vmin) or 1)
        dash = "" if abs(v) < 1e-9 else ' stroke-dasharray="2 4"'
        out.append(f'<line x1="{left}" x2="{width}" y1="{y:.1f}" y2="{y:.1f}" stroke="{GRID}" '
                   f'stroke-width="1"{dash}/>')
        out.append(f'<text x="{left - 8}" y="{y + 4:.1f}" class="axis" text-anchor="end">'
                   f'{isk(v, 1) if abs(v) > 1e-9 else "0"}</text>')
    return out


def _rounded_bar(x: float, y: float, w: float, h: float, color: str, tip: str) -> str:
    """Bar anchored to the baseline with a 4px rounded data-end (top)."""
    rad = min(4.0, w / 2, h)
    if h <= 0:
        return ""
    d = (f"M{x:.2f},{y + h:.2f} L{x:.2f},{y + rad:.2f} Q{x:.2f},{y:.2f} {x + rad:.2f},{y:.2f} "
         f"L{x + w - rad:.2f},{y:.2f} Q{x + w:.2f},{y:.2f} {x + w:.2f},{y + rad:.2f} "
         f"L{x + w:.2f},{y + h:.2f} Z")
    return f'<path d="{d}" fill="{color}"{_tip(tip)}/>'


def _rounded_bar_down(x: float, y: float, w: float, h: float, color: str, tip: str) -> str:
    """Negative bar hanging from the zero line, rounded data-end at the bottom."""
    rad = min(4.0, w / 2, h)
    if h <= 0:
        return ""
    yb = y + h
    d = (f"M{x:.2f},{y:.2f} L{x:.2f},{yb - rad:.2f} Q{x:.2f},{yb:.2f} {x + rad:.2f},{yb:.2f} "
         f"L{x + w - rad:.2f},{yb:.2f} Q{x + w:.2f},{yb:.2f} {x + w:.2f},{yb - rad:.2f} "
         f"L{x + w:.2f},{y:.2f} Z")
    return f'<path d="{d}" fill="{color}"{_tip(tip)}/>'


NEGATIVE = "#d0574b"  # same as --neg in style.css


def bars(points: Sequence[dict], color: str = "#338ced", height: int = 220,
         width: int = 900, label_key: str = "label", value_key: str = "value",
         tip_fn=None, label_every: int = 1, neg_color: str = NEGATIVE) -> str:
    """Single-series vertical bars; values below zero hang under the zero line."""
    left, bottom, top = 64, 26, 10
    n = max(len(points), 1)
    values = [p[value_key] for p in points]
    vmin, vmax, ticks = _scale(min(values, default=0), max(values, default=0))
    plot_w = width - left
    slot = plot_w / n
    bw = max(2.0, min(28.0, slot - 4))
    out = [f'<svg class="chart" viewBox="0 0 {width} {height}" preserveAspectRatio="none" '
           f'role="img">']
    out += _y_axis(height, top, bottom, left, width, vmax, vmin, ticks)
    ph = height - top - bottom
    y0 = height - bottom - ph * (0 - vmin) / ((vmax - vmin) or 1)
    for i, p in enumerate(points):
        v = p[value_key]
        h = ph * abs(v) / ((vmax - vmin) or 1)
        x = left + i * slot + (slot - bw) / 2
        if tip_fn:
            tip = tip_fn(p)
        else:
            tip = p.get("tip") or f"{p[label_key]}: {isk(v)} ISK"
        # Full-height transparent hit area, bigger than the mark.
        out.append(f'<rect x="{left + i * slot:.2f}" y="{top}" width="{slot:.2f}" '
                   f'height="{ph}" fill="transparent"{_tip(tip)}/>')
        if v >= 0:
            out.append(_rounded_bar(x, y0 - h, bw, h, color, tip))
        else:
            out.append(_rounded_bar_down(x, y0, bw, h, neg_color, tip))
        if i % label_every == 0:
            out.append(f'<text x="{x + bw / 2:.2f}" y="{height - 8}" class="axis" '
                       f'text-anchor="middle">{escape(str(p[label_key]))}</text>')
    out.append("</svg>")
    return "".join(out)


def grouped_bars(points: Sequence[dict], series: Sequence[tuple[str, str, str]],
                 height: int = 240, width: int = 900) -> str:
    """Bars grouped per point; series = [(key, label, color), ...]."""
    left, bottom, top = 64, 26, 10
    n = max(len(points), 1)
    vmax = _nice_max(max((p[k] for p in points for k, _, _ in series), default=0))
    slot = (width - left) / n
    group_w = min(slot - 10, 60.0)
    bw = (group_w - 2 * (len(series) - 1)) / len(series)
    ph = height - top - bottom
    out = [f'<svg class="chart" viewBox="0 0 {width} {height}" preserveAspectRatio="none" '
           f'role="img">']
    out += _y_axis(height, top, bottom, left, width, vmax)
    for i, p in enumerate(points):
        gx = left + i * slot + (slot - group_w) / 2
        for j, (key, label, color) in enumerate(series):
            v = p[key]
            h = ph * v / vmax if vmax else 0
            out.append(_rounded_bar(gx + j * (bw + 2), height - bottom - h, bw, h, color,
                                    f"{p['label']} · {label}: {isk(v)} ISK"))
        out.append(f'<text x="{gx + group_w / 2:.2f}" y="{height - 8}" class="axis" '
                   f'text-anchor="middle">{escape(p["label"])}</text>')
    out.append("</svg>")
    return "".join(out)


def lines(points: Sequence[dict], series: Sequence[tuple[str, str, str]],
          height: int = 240, width: int = 900, label_key: str = "date",
          tick_from: int = 5) -> str:
    """Line chart with shared hover columns; series = [(key, label, color), ...]."""
    left, bottom, top, right = 64, 26, 10, 8
    if not points:
        return '<p class="muted">Nessun dato ancora: il primo sync crea il punto di oggi.</p>'
    vmax = _nice_max(max((p[k] for p in points for k, _, _ in series), default=0))
    n = len(points)
    ph = height - top - bottom
    pw = width - left - right

    def xy(i: int, v: float) -> tuple[float, float]:
        x = left + (pw * i / (n - 1) if n > 1 else pw / 2)
        return x, height - bottom - ph * v / vmax

    out = [f'<svg class="chart" viewBox="0 0 {width} {height}" preserveAspectRatio="none" '
           f'role="img">']
    out += _y_axis(height, top, bottom, left, width, vmax)
    for key, label, color in series:
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (xy(i, p[key]) for i, p in enumerate(points)))
        out.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2" '
                   f'stroke-linejoin="round" vector-effect="non-scaling-stroke"/>')
        lx, ly = xy(n - 1, points[-1][key])
        out.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="4" fill="{color}" '
                   f'stroke="{SURFACE}" stroke-width="2"/>')
    step = max(1, n // 8)
    col_w = pw / max(n - 1, 1)
    for i, p in enumerate(points):
        x, _ = xy(i, 0)
        tip = p[label_key] + " · " + " · ".join(f"{lab}: {isk(p[k])}" for k, lab, _ in series)
        out.append(f'<rect x="{x - col_w / 2:.1f}" y="{top}" width="{col_w:.1f}" height="{ph}" '
                   f'fill="transparent" class="hover-col"{_tip(tip)}/>')
        if (i % step == 0 and n - 1 - i >= step / 2) or i == n - 1:
            out.append(f'<text x="{x:.1f}" y="{height - 8}" class="axis" text-anchor="middle">'
                       f'{escape(p[label_key][tick_from:])}</text>')
    out.append("</svg>")
    return "".join(out)


def legend(slices: Iterable, total: Optional[float] = None) -> str:
    slices = list(slices)
    total = total if total is not None else sum(s.value for s in slices)
    rows = []
    for s in slices:
        pct = f"{100 * s.value / total:.1f}%" if total else ""
        rows.append(f'<li><span class="sw" style="background:{s.color}"></span>'
                    f'<span class="lg-l">{escape(s.label)}</span>'
                    f'<span class="lg-v">{isk(s.value)} ISK</span><span class="lg-p">{pct}</span></li>')
    return f'<ul class="legend">{"".join(rows)}</ul>'

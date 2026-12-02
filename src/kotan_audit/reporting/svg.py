"""Dependency-free inline SVG charts for the HTML and PDF reports."""

from __future__ import annotations

from html import escape

from kotan_audit.analytics.models import LandscapeTable

__all__ = ["landscape_histogram"]

_SHORT = ["< -20%", "-20 to -10%", "-10 to 0%", "0 to +2%", "+2 to +10%", "+10 to +25%", "> +25%"]
_BELOW, _ABOVE, _AXIS, _TEXT = "#9aa5b1", "#2f5d8a", "#cbd2d9", "#323f4b"


def _nice_ceiling(value: float) -> float:
    """Smallest 1/2/2.5/5 x 10^k at or above ``value`` so gridlines land on round numbers."""
    magnitude = float(10 ** (len(str(int(value))) - 1))
    for step in (1, 2, 2.5, 5, 10):
        if step * magnitude >= value:
            return step * magnitude
    return 10 * magnitude  # pragma: no cover


def landscape_histogram(table: LandscapeTable, *, width: int = 720, height: int = 260) -> str:
    """Bid volume per relative-to-floor bucket, with the floor marked as a dashed line."""
    counts = [b.bids for b in table.buckets]
    peak = _nice_ceiling(max(counts) or 1)
    left, right, top, bottom = 56, 16, 24, 56
    plot_w, plot_h = width - left - right, height - top - bottom
    slot = plot_w / len(counts)
    bar_w = slot * 0.68
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="100%" role="img" aria-labelledby="lh-title lh-desc" class="chart">',
        '<title id="lh-title">Bid volume by distance from the applied floor</title>',
        f'<desc id="lh-desc">Histogram of {sum(counts):,} bids across seven buckets; '
        "the dashed line marks the floor.</desc>",
        f'<line x1="{left}" y1="{top + plot_h}" x2="{left + plot_w}" y2="{top + plot_h}" '
        f'stroke="{_AXIS}" stroke-width="1"/>',
    ]
    for tick in range(5):
        value = peak * tick / 4
        y = top + plot_h - plot_h * tick / 4
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" '
            f'stroke="{_AXIS}" stroke-width="0.5" stroke-dasharray="2 3"/>'
            f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11" '
            f'fill="{_TEXT}">{value:,.0f}</text>'
        )
    for i, count in enumerate(counts):
        h = plot_h * count / peak
        x = left + i * slot + (slot - bar_w) / 2
        y = top + plot_h - h
        colour = _BELOW if i < 3 else _ABOVE
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{h:.1f}" '
            f'fill="{colour}" rx="2"><title>{escape(_SHORT[i])}: {count:,} bids</title></rect>'
            f'<text x="{x + bar_w / 2:.1f}" y="{y - 5:.1f}" text-anchor="middle" font-size="11" '
            f'fill="{_TEXT}">{count:,}</text>'
            f'<text x="{left + i * slot + slot / 2:.1f}" y="{top + plot_h + 18}" '
            f'text-anchor="middle" font-size="11" fill="{_TEXT}">{escape(_SHORT[i])}</text>'
        )
    floor_x = left + 3 * slot
    parts.append(
        f'<line x1="{floor_x:.1f}" y1="{top - 8}" x2="{floor_x:.1f}" y2="{top + plot_h}" '
        f'stroke="#c0392b" stroke-width="1.5" stroke-dasharray="5 4"/>'
        f'<text x="{floor_x + 6:.1f}" y="{top + 2}" font-size="11" fill="#c0392b">'
        "Applied floor</text>"
        f'<text x="{left + plot_w / 2:.1f}" y="{height - 10}" text-anchor="middle" '
        f'font-size="11" fill="{_TEXT}">Bid position relative to floor</text>'
        "</svg>"
    )
    return "".join(parts)

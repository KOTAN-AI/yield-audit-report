"""Section 7: static floor pacing versus intraday demand."""

from __future__ import annotations

from kotan_audit.analytics._base import AnalysisContext, num, opt
from kotan_audit.analytics.models import PacingRow, PacingSection

__all__ = ["floor_pacing", "peak_hours"]


def peak_hours(ctx: AnalysisContext) -> list[int]:
    """The ``config.peak_hours`` UTC hours with the most leakage-eligible requests."""
    rows = ctx.rows(f"""
        SELECT hour_utc FROM a_n WHERE leakage_eligible
        GROUP BY hour_utc ORDER BY count(*) DESC, hour_utc LIMIT {int(ctx.config.peak_hours)}
    """)
    return sorted(int(r["hour_utc"]) for r in rows)


def floor_pacing(ctx: AnalysisContext) -> PacingSection:
    """Compare each segment's current static floor with peak and off-peak clearing prices.

    * Current static floor: the floor in force on the segment's most recent request.
    * Over-floored request: at least one price-rejected bid and no valid bid.
    * Under-floored request: the winning bid cleared at least
      ``under_floored_threshold_pct`` above the floor.
    """
    c = ctx.config
    hours = peak_hours(ctx)
    peak_list = ", ".join(str(h) for h in hours) or "-1"
    under = repr(1.0 + c.under_floored_threshold_pct / 100.0)
    rows = ctx.rows(f"""
        WITH base AS (
          SELECT *, hour_utc IN ({peak_list}) AS is_peak,
                 n_price_rej > 0 AND n_valid = 0 AS over,
                 coalesce(win_eval >= floor_usd * {under}, FALSE) AS under
          FROM af WHERE leakage_eligible AND floor_usd > 0
        )
        SELECT segment, bool_or(is_ctv) AS is_ctv, count(*) AS requests,
          arg_max(floor_usd, timestamp_utc) AS current_floor,
          avg(clearing_eval) FILTER (WHERE NOT is_peak AND programmatic_win_rendered)
            AS offpeak_clear,
          avg(clearing_eval) FILTER (WHERE is_peak AND programmatic_win_rendered) AS peak_clear,
          100.0 * avg(over::INTEGER) AS over_pct,
          100.0 * avg(under::INTEGER) AS under_pct,
          coalesce(100.0 * avg(over::INTEGER) FILTER (WHERE NOT is_peak), 0) AS offpeak_over,
          coalesce(100.0 * avg(under::INTEGER) FILTER (WHERE is_peak), 0) AS peak_under
        FROM base GROUP BY segment
        HAVING count(*) >= {int(c.min_segment_requests)}
        ORDER BY requests DESC, segment
    """)
    models = [
        PacingRow(
            segment=r["segment"],
            floor_basis="eCPM30" if r["is_ctv"] else "eCPM",
            requests=int(r["requests"]),
            current_floor_cpm=opt(r["current_floor"]),
            offpeak_clearing_cpm=opt(r["offpeak_clear"]),
            peak_clearing_cpm=opt(r["peak_clear"]),
            over_floored_pct=num(r["over_pct"], 4),
            under_floored_pct=num(r["under_pct"], 4),
            offpeak_over_floored_pct=num(r["offpeak_over"], 4),
            peak_under_floored_pct=num(r["peak_under"], 4),
        )
        for r in rows
    ]
    ctx.notes.assume(
        f"Peak hours are the {c.peak_hours} UTC hours with the most requests "
        f"({', '.join(f'{h:02d}:00' for h in hours) or 'none'}); all other hours are off-peak. "
        "A request is under-floored when the winning bid cleared "
        f"{c.under_floored_threshold_pct:g}% "
        "or more above the floor, and over-floored when the floor rejected every bid."
    )
    shown = models[: c.top_rows]
    return PacingSection(rows=shown, rows_omitted=len(models) - len(shown), peak_hours_utc=hours)

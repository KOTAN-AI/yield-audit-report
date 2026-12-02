"""Sections 2, 3, and 4: measured floor leakage, bid landscape, and bid shading."""

from __future__ import annotations

from typing import Any

from kotan_audit.analytics._base import AnalysisContext, num, opt, pct
from kotan_audit.analytics.models import (
    BidLandscapeSection,
    LandscapeBucket,
    LandscapeTable,
    MeasuredLeakageRow,
    MeasuredLeakageSection,
    ShadingRow,
    ShadingSection,
)

__all__ = ["LANDSCAPE_BUCKETS", "bid_landscape", "bid_shading", "measured_leakage"]


def _basis(is_ctv: Any) -> str:
    return "eCPM30" if is_ctv else "eCPM"


# ---------------------------------------------------------------------------
# Section 2
# ---------------------------------------------------------------------------
def measured_leakage(ctx: AnalysisContext) -> MeasuredLeakageSection:
    """Leakage = max(0, highest price-rejected net bid - net clearing) / 1000 per impression.

    For CTV slots the comparison is made in eCPM30 over the rejected spot's length:
    max(0, rejected eCPM30 - slot clearing eCPM30) x rejected seconds / 30 / 1000.

    Each impression or pod slot counts once, attributed to the SSP of its highest
    price-rejected bid. Only leakage-eligible auctions (OPEN/PMP with a floor) count.
    """
    rows = ctx.rows("""
        WITH imp AS (
          SELECT segment, rej_ssp AS bidder, is_ctv, deal_type, is_rendered, revenue_usd,
                 leak_usd
          FROM af WHERE leakage_eligible AND rej_net IS NOT NULL
        ), imp_agg AS (
          SELECT segment, bidder, bool_or(is_ctv) AS is_ctv, count(*) AS affected,
                 count(*) FILTER (WHERE NOT is_rendered) AS unfilled,
                 sum(revenue_usd) AS revenue, sum(leak_usd) AS leak
          FROM imp GROUP BY segment, bidder
        ), rej AS (
          SELECT segment, ssp_name AS bidder, bool_or(is_ctv) AS is_ctv, count(*) AS n_rej,
                 avg(eval_cpm) AS avg_rej, avg(floor_usd) AS avg_floor
          FROM b_n WHERE leakage_eligible AND bid_status = 'REJECTED_FLOOR'
          GROUP BY segment, bidder
        )
        SELECT coalesce(r.segment, i.segment) AS segment,
               coalesce(r.bidder, i.bidder) AS bidder,
               coalesce(r.is_ctv, i.is_ctv) AS is_ctv,
               r.avg_floor, coalesce(r.n_rej, 0) AS n_rej, r.avg_rej,
               coalesce(i.affected, 0) AS affected, coalesce(i.unfilled, 0) AS unfilled,
               coalesce(i.revenue, 0) AS revenue, coalesce(i.leak, 0) AS leak
        FROM rej r FULL OUTER JOIN imp_agg i ON r.segment = i.segment AND r.bidder = i.bidder
        ORDER BY leak DESC, n_rej DESC, segment, bidder
    """)
    pmp = ctx.value("""
        SELECT sum(leak_usd) FROM af
        WHERE leakage_eligible AND rej_net IS NOT NULL AND deal_type = 'PMP'
    """)
    models = [
        MeasuredLeakageRow(
            segment=r["segment"],
            bidder=r["bidder"],
            floor_basis=_basis(r["is_ctv"]),  # type: ignore[arg-type]
            floor_applied_cpm=opt(r["avg_floor"]),
            price_rejected_bids=int(r["n_rej"]),
            avg_rejected_bid_cpm=opt(r["avg_rej"]),
            impressions_affected=int(r["affected"]),
            unfilled_impressions=int(r["unfilled"]),
            net_revenue_earned_usd=num(r["revenue"]),
            measured_leakage_usd=num(r["leak"]),
        )
        for r in rows
    ]
    top = models[: ctx.config.top_rows]
    return MeasuredLeakageSection(
        rows=top,
        rows_omitted=len(models) - len(top),
        total_price_rejected_bids=sum(m.price_rejected_bids for m in models),
        total_impressions_affected=sum(m.impressions_affected for m in models),
        total_unfilled_impressions=sum(m.unfilled_impressions for m in models),
        total_net_revenue_earned_usd=num(sum(m.net_revenue_earned_usd for m in models)),
        total_measured_leakage_usd=num(sum(m.measured_leakage_usd for m in models)),
        pmp_leakage_usd=num(pmp),
    )


# ---------------------------------------------------------------------------
# Section 3
# ---------------------------------------------------------------------------
LANDSCAPE_BUCKETS: tuple[tuple[str, str], ...] = (
    ("<-20% below floor", "Rejected (price below floor)"),
    ("-20% to -10% below floor", "Rejected (near-miss floor)"),
    ("-10% to -0.1% below floor", "Rejected (tight floor friction)"),
    ("Floor to +2% above floor", "Floor-pegged / heavy shading"),
    ("+2% to +10% above floor", "Moderate bid shading zone"),
    ("+10% to +25% above floor", "Competitive clearing zone"),
    (">+25% above floor", "Unconstrained demand"),
)
_BUCKET_SQL = """
    CASE WHEN floor_variance < -0.20 THEN 0
         WHEN floor_variance < -0.10 THEN 1
         WHEN floor_variance < 0 THEN 2
         WHEN floor_variance < 0.02 THEN 3
         WHEN floor_variance < 0.10 THEN 4
         WHEN floor_variance <= 0.25 THEN 5
         ELSE 6 END
"""


def _segment_filter(alias: str, segment: str | None) -> str:
    if segment is None:
        return "TRUE"
    return f"{alias}segment = '" + segment.replace("'", "''") + "'"


def _landscape_table(ctx: AnalysisContext, segment: str | None) -> LandscapeTable:
    where = _segment_filter("", segment)
    head = ctx.one(f"""
        SELECT avg(floor_usd) AS floor, bool_and(is_ctv) AS all_ctv
        FROM a_n WHERE leakage_eligible AND floor_usd > 0 AND {where}
    """)
    data = {
        int(r["bucket"]): r
        for r in ctx.rows(f"""
            SELECT {_BUCKET_SQL} AS bucket,
              count(*) AS bids,
              avg(b.eval_cpm) AS avg_bid,
              count(*) FILTER (WHERE b.bid_status = 'VALID_WIN') AS wins,
              avg(b.eval_cpm) FILTER (WHERE b.bid_status = 'VALID_WIN') AS win_cpm,
              avg(f.clearing_eval) FILTER (
                WHERE b.bid_status = 'VALID_WIN' AND f.win_bid_id = b.bid_id
                  AND f.programmatic_win_rendered) AS close_cpm
            FROM b_n b JOIN af f USING (auction_id)
            WHERE b.leakage_eligible AND b.floor_usd > 0 AND b.eval_cpm IS NOT NULL
              AND b.bid_status IN ('VALID_WIN', 'VALID_LOSS', 'REJECTED_FLOOR')
              AND {_segment_filter("b.", segment)}
            GROUP BY 1
        """)
    }
    buckets = []
    for i, (label, signal) in enumerate(LANDSCAPE_BUCKETS):
        r = data.get(i, {})
        bids, wins = int(r.get("bids") or 0), int(r.get("wins") or 0)
        buckets.append(
            LandscapeBucket(
                label=label,
                bids=bids,
                avg_bid_cpm=opt(r.get("avg_bid")),
                wins=wins,
                winning_bid_cpm=opt(r.get("win_cpm")),
                net_close_cpm=opt(r.get("close_cpm")),
                win_rate_pct=pct(wins, bids),
                pricing_signal=signal,
            )
        )
    return LandscapeTable(
        segment=segment if segment is not None else "All inventory",
        floor_basis=_basis(head.get("all_ctv")),  # type: ignore[arg-type]
        current_floor_cpm=opt(head.get("floor")),
        buckets=buckets,
    )


def bid_landscape(ctx: AnalysisContext) -> BidLandscapeSection:
    """Distribution of bids by percentage distance from the applied floor."""
    top = ctx.rows(f"""
        SELECT segment, count(*) AS n FROM b_n
        WHERE leakage_eligible AND floor_usd > 0 AND eval_cpm IS NOT NULL
          AND bid_status IN ('VALID_WIN', 'VALID_LOSS', 'REJECTED_FLOOR')
        GROUP BY segment ORDER BY n DESC, segment LIMIT {ctx.config.landscape_segments}
    """)
    if not top:
        return BidLandscapeSection(tables=[], overall=None)
    tables = [_landscape_table(ctx, str(r["segment"])) for r in top]
    overall = _landscape_table(ctx, None)
    return BidLandscapeSection(tables=tables, overall=overall)


# ---------------------------------------------------------------------------
# Section 4
# ---------------------------------------------------------------------------
def bid_shading(ctx: AnalysisContext) -> ShadingSection:
    """Counterfactual estimate of revenue lost to first-price bid shading near floors.

    A shaded win is a rendered winning bid at 0% to +band% above the floor. Each is
    matched to the same DSP seat on the same placement, device, geo, and daypart at
    strictly higher floor levels. With ``fill = rendered wins / bids`` and
    ``clear = average clearing eCPM`` for the seat in a cell, the fill-rate-adjusted
    spread is ``(fill_high x clear_high) / (fill_low x clear_low) - 1``. Per segment,
    the 25th percentile (conservative) and median (likely) spreads over matched shaded
    wins, floored at zero, are applied to the segment's spend on shaded wins.
    """
    c = ctx.config
    band = repr(c.shading_band_pct / 100.0)
    db = ctx.backend
    db.execute("""
        CREATE OR REPLACE TEMP TABLE sh_base AS
        SELECT b.bid_id, b.dsp_seat_id AS seat, b.segment, b.placement_id, b.device_type,
               b.geo_country, b.daypart, b.is_ctv, round(b.floor_usd, 6) AS floor_level,
               b.floor_variance, f.clearing_eval, f.revenue_usd,
               b.bid_status = 'VALID_WIN' AND f.win_bid_id = b.bid_id
                 AND f.programmatic_win_rendered AS rendered_win
        FROM b_n b JOIN af f USING (auction_id)
        WHERE b.leakage_eligible AND b.floor_usd > 0 AND b.dsp_seat_id <> 'unknown'
          AND b.bid_status IN ('VALID_WIN', 'VALID_LOSS', 'REJECTED_FLOOR')
    """)
    db.execute("""
        CREATE OR REPLACE TEMP TABLE sh_cell AS
        SELECT seat, placement_id, device_type, geo_country, daypart, floor_level,
               count(*) AS bids,
               count(*) FILTER (WHERE rendered_win) AS wins,
               sum(clearing_eval) FILTER (WHERE rendered_win) AS clear_sum
        FROM sh_base GROUP BY ALL
    """)
    db.execute(f"""
        CREATE OR REPLACE TEMP TABLE sh_pairs AS
        WITH p AS (
          SELECT l.seat, l.placement_id, l.device_type, l.geo_country, l.daypart, l.floor_level,
                 any_value(l.bids) AS bids_l, any_value(l.wins) AS wins_l,
                 any_value(l.clear_sum) AS clear_sum_l,
                 sum(h.bids) AS bids_h, sum(h.wins) AS wins_h, sum(h.clear_sum) AS clear_sum_h
          FROM sh_cell l JOIN sh_cell h
            ON h.seat = l.seat AND h.placement_id = l.placement_id
           AND h.device_type = l.device_type AND h.geo_country = l.geo_country
           AND h.daypart = l.daypart AND h.floor_level > l.floor_level
          WHERE l.wins > 0 AND l.clear_sum > 0
          GROUP BY l.seat, l.placement_id, l.device_type, l.geo_country, l.daypart, l.floor_level
          HAVING sum(h.wins) >= {int(c.min_counterfactual_wins)}
        )
        SELECT *, clear_sum_h / wins_h AS clear_h,
          ((wins_h::DOUBLE / bids_h) * (clear_sum_h / wins_h))
            / ((wins_l::DOUBLE / bids_l) * (clear_sum_l / wins_l)) - 1 AS spread
        FROM p
    """)
    rows = ctx.rows(f"""
        WITH wins AS (
          SELECT segment, bool_or(is_ctv) AS is_ctv, count(*) AS total_wins
          FROM af WHERE leakage_eligible AND floor_usd > 0 AND programmatic_win_rendered
          GROUP BY segment
        ), shaded AS (
          SELECT s.*, p.spread, p.clear_h, p.wins_h,
                 p.seat || '|' || p.daypart || '|' || CAST(p.floor_level AS VARCHAR) AS pair_key
          FROM sh_base s
          LEFT JOIN sh_pairs p
            ON p.seat = s.seat AND p.placement_id = s.placement_id
           AND p.device_type = s.device_type AND p.geo_country = s.geo_country
           AND p.daypart = s.daypart AND p.floor_level = s.floor_level
          WHERE s.rendered_win AND s.floor_variance >= 0 AND s.floor_variance <= {band}
        ), seg AS (
          SELECT segment,
                 count(*) AS shaded_wins,
                 sum(revenue_usd) AS shaded_spend,
                 avg(floor_level) AS applied_floor,
                 count(spread) AS matched,
                 avg(clear_h) AS cf_cpm,
                 quantile_cont(spread, 0.25) AS p25,
                 quantile_cont(spread, 0.50) AS p50
          FROM shaded GROUP BY segment
        ), sample AS (
          SELECT segment, sum(wins_h) AS n FROM (
            SELECT DISTINCT segment, pair_key, wins_h FROM shaded WHERE spread IS NOT NULL)
          GROUP BY segment
        )
        SELECT w.segment, w.is_ctv, w.total_wins,
               coalesce(s.shaded_wins, 0) AS shaded_wins,
               coalesce(s.shaded_spend, 0) AS shaded_spend,
               s.applied_floor, coalesce(s.matched, 0) AS matched, s.cf_cpm, s.p25, s.p50,
               coalesce(sa.n, 0) AS sample,
               coalesce(s.shaded_spend, 0) * greatest(coalesce(s.p25, 0), 0) AS conservative,
               coalesce(s.shaded_spend, 0) * greatest(coalesce(s.p50, 0), 0) AS likely
        FROM wins w
        LEFT JOIN seg s USING (segment)
        LEFT JOIN sample sa USING (segment)
        ORDER BY likely DESC, shaded_spend DESC, w.segment
    """)
    models = [
        ShadingRow(
            segment=r["segment"],
            floor_basis=_basis(r["is_ctv"]),  # type: ignore[arg-type]
            applied_floor_cpm=opt(r["applied_floor"]),
            total_wins=int(r["total_wins"]),
            shaded_wins=int(r["shaded_wins"]),
            shaded_win_pct=pct(r["shaded_wins"], r["total_wins"]),
            shaded_spend_usd=num(r["shaded_spend"]),
            matched_wins=int(r["matched"]),
            counterfactual_cpm=opt(r["cf_cpm"]),
            comparable_sample=int(r["sample"]),
            spread_p25_pct=None if r["p25"] is None else round(100 * float(r["p25"]), 4),
            spread_p50_pct=None if r["p50"] is None else round(100 * float(r["p50"]), 4),
            conservative_usd=num(r["conservative"]),
            likely_usd=num(r["likely"]),
        )
        for r in rows
    ]
    shown = [m for m in models if m.shaded_wins > 0][: c.top_rows]
    total_wins = sum(m.total_wins for m in models)
    shaded_wins = sum(m.shaded_wins for m in models)
    matched = sum(m.matched_wins for m in models)
    sufficient = matched > 0
    if sufficient:
        note = (
            f"{matched:,} of {shaded_wins:,} shaded wins were matched to the same buyer seat on "
            "comparable inventory under higher floors. Segment-level spread percentiles are "
            "applied to all shaded spend in that segment; segments without a match "
            "contribute zero."
        )
    else:
        note = (
            "Insufficient counterfactual coverage: no shaded win could be matched to the same "
            "buyer seat on comparable inventory under a higher floor (minimum "
            f"{c.min_counterfactual_wins} higher-floor wins). Estimated bid-shading leakage is "
            "reported as $0. A controlled floor test is required to measure it."
        )
        ctx.notes.warn("Bid shading: insufficient counterfactual coverage; estimate set to $0.")
    ctx.notes.assume(
        f"Bid shading: wins within 0% to +{c.shading_band_pct:g}% of the floor are treated as "
        "shaded. Counterfactuals match the exact DSP seat, placement, device, country, and "
        "daypart (overnight 00-05, morning 06-11, afternoon 12-17, evening 18-23 UTC) at higher "
        f"floors, require at least {c.min_counterfactual_wins} higher-floor wins, and are "
        "adjusted for fill-rate differences."
    )
    return ShadingSection(
        rows=shown,
        rows_omitted=len([m for m in models if m.shaded_wins > 0]) - len(shown),
        total_wins=total_wins,
        total_shaded_wins=shaded_wins,
        total_shaded_win_pct=pct(shaded_wins, total_wins),
        total_shaded_spend_usd=num(sum(m.shaded_spend_usd for m in models)),
        total_matched_wins=matched,
        total_comparable_sample=sum(m.comparable_sample for m in models),
        total_conservative_usd=num(sum(m.conservative_usd for m in models)),
        total_likely_usd=num(sum(m.likely_usd for m in models)),
        sufficient_coverage=sufficient,
        coverage_note=note,
    )

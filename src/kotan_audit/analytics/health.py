"""Section 5: bidder (SSP) health and DSP seat supply-path arbitrage."""

from __future__ import annotations

from typing import Any

from kotan_audit.analytics._base import AnalysisContext, num, opt, pct
from kotan_audit.analytics.models import ArbitrageRow, SspHealthRow, SspHealthSection

__all__ = ["bidder_health"]

# Incremental revenue in eval basis (eCPM30 for CTV), scaled back to the spot's net CPM.
_INCREMENTAL = """
    CAST(CASE WHEN programmatic_win_rendered AND win_eval > 0 THEN
      greatest(win_eval - greatest(coalesce(second_valid_eval, 0), coalesce(floor_usd, 0)), 0)
        * (win_net / win_eval) / 1000.0
    ELSE 0 END AS DECIMAL(38, 12))
"""


def _row(ssp: str, r: dict[str, Any]) -> SspHealthRow:
    requests = int(r.get("requests") or 0)
    return SspHealthRow(
        ssp=ssp,
        bid_requests=requests,
        responses=int(r.get("responses") or 0),
        timeouts=int(r.get("timeouts") or 0),
        wins=int(r.get("wins") or 0),
        bid_rate_pct=pct(r.get("responses"), requests),
        timeout_rate_pct=pct(r.get("timeouts"), requests),
        avg_latency_ms=opt(r.get("latency"), 2),
        win_rate_pct=pct(r.get("wins"), r.get("valid")),
        avg_bid_cpm=opt(r.get("avg_bid")),
        net_win_cpm=opt(r.get("avg_win")),
        net_revenue_usd=num(r.get("revenue")),
        incremental_revenue_usd=num(r.get("incremental")),
        unique_revenue_usd=num(r.get("unique_rev")),
        post_auction_losses=int(r.get("post_loss") or 0),
    )


def bidder_health(ctx: AnalysisContext) -> SspHealthSection:
    """Table 5A (per-SSP performance) and Table 5B (DSP seat path arbitrage)."""
    per_ssp_sql = f"""
        WITH rq AS (SELECT ssp_name, count(*) AS requests FROM req GROUP BY 1),
        b AS (
          SELECT ssp_name,
            count(*) FILTER (WHERE bid_status <> 'TIMEOUT') AS responses,
            count(*) FILTER (WHERE bid_status = 'TIMEOUT') AS timeouts,
            avg(response_latency_ms) FILTER (WHERE bid_status <> 'TIMEOUT') AS latency,
            count(*) FILTER (WHERE is_valid) AS valid,
            count(*) FILTER (WHERE bid_status = 'VALID_WIN') AS wins,
            avg(net_cpm) FILTER (WHERE is_valid) AS avg_bid,
            avg(net_cpm) FILTER (WHERE bid_status = 'VALID_WIN') AS avg_win
          FROM b_n GROUP BY 1
        ), rev AS (
          SELECT winning_ssp AS ssp_name, sum(revenue_usd) AS revenue FROM af GROUP BY 1
        ), w AS (
          SELECT win_ssp AS ssp_name,
            sum({_INCREMENTAL}) AS incremental,
            sum(revenue_usd) FILTER (WHERE n_valid = 1 AND programmatic_win_rendered)
              AS unique_rev,
            count(*) FILTER (WHERE NOT programmatic_win_rendered) AS post_loss
          FROM af WHERE win_bid_id IS NOT NULL GROUP BY 1
        ), names AS (SELECT ssp_name FROM rq UNION SELECT ssp_name FROM b)
        SELECT n.ssp_name, rq.requests, b.*, rev.revenue, w.incremental, w.unique_rev,
               w.post_loss
        FROM names n
        LEFT JOIN rq USING (ssp_name) LEFT JOIN b USING (ssp_name)
        LEFT JOIN rev USING (ssp_name) LEFT JOIN w USING (ssp_name)
        ORDER BY coalesce(rev.revenue, 0) DESC, n.ssp_name
    """
    rows = [_row(str(r["ssp_name"]), r) for r in ctx.rows(per_ssp_sql)]

    total = ctx.one(f"""
        SELECT
          (SELECT count(*) FROM req) AS requests,
          (SELECT count(*) FILTER (WHERE bid_status <> 'TIMEOUT') FROM b_n) AS responses,
          (SELECT count(*) FILTER (WHERE bid_status = 'TIMEOUT') FROM b_n) AS timeouts,
          (SELECT avg(response_latency_ms) FILTER (WHERE bid_status <> 'TIMEOUT') FROM b_n)
            AS latency,
          (SELECT count(*) FILTER (WHERE is_valid) FROM b_n) AS valid,
          (SELECT count(*) FILTER (WHERE bid_status = 'VALID_WIN') FROM b_n) AS wins,
          (SELECT avg(net_cpm) FILTER (WHERE is_valid) FROM b_n) AS avg_bid,
          (SELECT avg(net_cpm) FILTER (WHERE bid_status = 'VALID_WIN') FROM b_n) AS avg_win,
          (SELECT sum(revenue_usd) FROM af WHERE winning_ssp IN (SELECT ssp_name FROM b_n))
            AS revenue,
          (SELECT sum({_INCREMENTAL}) FROM af WHERE win_bid_id IS NOT NULL) AS incremental,
          (SELECT sum(revenue_usd) FROM af WHERE n_valid = 1 AND programmatic_win_rendered)
            AS unique_rev,
          (SELECT count(*) FROM af WHERE win_bid_id IS NOT NULL
             AND NOT programmatic_win_rendered) AS post_loss
    """)
    all_bidders = _row("All bidders", total)

    single = ctx.one("""
        SELECT count(*) FILTER (WHERE n_valid = 1) AS n,
               count(*) AS total,
               sum(revenue_usd) FILTER (WHERE n_valid = 1) AS revenue
        FROM af WHERE deal_type <> 'DIRECT'
    """)

    arbitrage = [
        ArbitrageRow(
            dsp_seat=str(r["seat"]),
            inventory_class=str(r["cls"]),
            active_paths=int(r["n_paths"]),
            highest_path=str(r["hi_ssp"]),
            highest_cpm=num(r["hi"]),
            lowest_path=str(r["lo_ssp"]),
            lowest_cpm=num(r["lo"]),
            clearing_spread_pct=round(100.0 * (float(r["hi"]) / float(r["lo"]) - 1.0), 4),
            total_spend_usd=num(r["spend"]),
        )
        for r in ctx.rows(f"""
            WITH paths AS (
              SELECT win_seat AS seat,
                     CASE WHEN is_ctv THEN 'CTV/FAST' ELSE 'Open Web' END AS cls,
                     win_ssp AS ssp, count(*) AS wins, avg(clearing_eval) AS cpm,
                     sum(revenue_usd) AS spend
              FROM af
              WHERE programmatic_win_rendered AND win_seat IS NOT NULL AND win_seat <> 'unknown'
              GROUP BY ALL
            ), spend AS (SELECT seat, cls, sum(spend) AS spend FROM paths GROUP BY ALL),
            ok AS (
              SELECT * FROM paths WHERE wins >= {int(ctx.config.min_path_wins)} AND cpm > 0
            ),
            agg AS (
              SELECT seat, cls, count(*) AS n_paths,
                     arg_max(ssp, cpm) AS hi_ssp, max(cpm) AS hi,
                     arg_min(ssp, cpm) AS lo_ssp, min(cpm) AS lo
              FROM ok GROUP BY ALL HAVING count(*) >= 2
            )
            SELECT agg.*, spend.spend FROM agg JOIN spend USING (seat, cls)
            ORDER BY spend.spend DESC, seat, cls
            LIMIT {int(ctx.config.top_rows)}
        """)
    ]

    return SspHealthSection(
        rows=rows,
        all_bidders=all_bidders,
        requests_inferred=ctx.requests_inferred,
        single_bidder_auctions=int(single.get("n") or 0),
        single_bidder_auction_pct=pct(single.get("n"), single.get("total")),
        single_bidder_revenue_usd=num(single.get("revenue")),
        arbitrage=arbitrage,
    )

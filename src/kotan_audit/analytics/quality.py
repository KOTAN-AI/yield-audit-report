"""Section 9: data quality and revenue reconciliation audit."""

from __future__ import annotations

import datetime as dt

from kotan_audit.analytics._base import AnalysisContext, fmt_pct, fmt_usd, num, opt, pct
from kotan_audit.analytics.models import DataQualitySection, FloorChange, TruncationSummary

__all__ = ["data_quality"]

_MAX_FLOOR_CHANGES = 20
_MAX_GAP_DATES = 60


def _split(value: object) -> list[str]:
    return [v for v in str(value).split(",") if v] if value else []


def data_quality(ctx: AnalysisContext) -> DataQualitySection:
    c = ctx.config
    # -- coverage ------------------------------------------------------------------
    dates = ctx.one("""
        WITH d AS (
          SELECT log_date AS d FROM a_n
          UNION SELECT date FROM reported_revenue WHERE date IS NOT NULL
        )
        SELECT min(d) AS start, max(d) AS stop,
               (SELECT count(DISTINCT log_date) FROM a_n) AS covered
        FROM d
    """)
    start, stop = dates.get("start"), dates.get("stop")
    covered = int(dates.get("covered") or 0)
    gap_dates: list[dt.date] = []
    expected = 0
    if isinstance(start, dt.date) and isinstance(stop, dt.date):
        expected = (stop - start).days + 1
        present = {r["log_date"] for r in ctx.rows("SELECT DISTINCT log_date FROM a_n")}
        gap_dates = [
            start + dt.timedelta(days=i)
            for i in range(expected)
            if start + dt.timedelta(days=i) not in present
        ]
    if gap_dates:
        ctx.notes.warn(f"Log coverage gaps on {len(gap_dates)} day(s); see Section 9.")

    # -- revenue reconciliation ----------------------------------------------------
    rev = ctx.one("""
        SELECT (SELECT sum(revenue_usd) FROM af) AS pipeline,
               (SELECT sum(reported_net_revenue_usd) FROM reported_revenue) AS reported,
               (SELECT count(*) FROM reported_revenue) AS reported_days
    """)
    pipeline = num(rev.get("pipeline"))
    reported = opt(rev.get("reported")) if rev.get("reported_days") else None
    variance = round(100.0 * (pipeline - reported) / reported, 4) if reported else None
    if reported is None:
        recon = "No ad server revenue export was supplied; reconciliation was not performed."
    else:
        recon = (
            f"Pipeline net revenue from logs is {fmt_usd(pipeline)} versus ad server reported net "
            f"revenue of {fmt_usd(reported)} (variance {fmt_pct(variance, 2)})."
        )
        if variance is not None and abs(variance) > 5:
            recon += (
                " The variance exceeds 5%, which usually indicates missing log days, "
                "unlogged demand sources, or a gross/net basis mismatch."
            )
            ctx.notes.warn(f"Revenue reconciliation variance is {variance:.1f}%.")

    # -- gross to net --------------------------------------------------------------
    g = ctx.one("""
        SELECT count(*) AS bids,
               count(*) FILTER (WHERE is_gross_bid) AS gross,
               string_agg(DISTINCT ssp_name, ',' ORDER BY ssp_name)
                 FILTER (WHERE is_gross_bid AND net_bid_cpm IS NULL) AS gross_ssps,
               string_agg(DISTINCT ssp_name, ',' ORDER BY ssp_name)
                 FILTER (WHERE fee_defaulted) AS defaulted
        FROM b_n
    """)
    conflicts = _split(
        ctx.value("""
        SELECT string_agg(f.ssp_name, ',' ORDER BY f.ssp_name)
        FROM ssp_fees f
        JOIN (SELECT ssp_name, avg(is_gross_bid::INTEGER) AS g FROM b_n GROUP BY 1) o
          USING (ssp_name)
        WHERE (o.g >= 0.5) <> f.reports_gross
    """)
    )
    gross = int(g.get("gross") or 0)
    if gross:
        gross_note = (
            f"{gross:,} gross bid(s) from {', '.join(_split(g.get('gross_ssps'))) or 'n/a'} "
            "were adjusted by contractual rev-share rates to net publisher yield."
        )
    else:
        gross_note = "Bid logs were natively recorded in net; no gross-to-net adjustment applied."
    if conflicts:
        ctx.notes.warn(
            "ssp_fees.csv reporting basis disagrees with the bid logs for: "
            + ", ".join(conflicts)
            + ". The bid-level is_gross_bid flag was used."
        )

    # -- rejections, floors, deals -------------------------------------------------
    r = ctx.one("""
        SELECT
          count(*) FILTER (WHERE is_nonprice) AS nonprice,
          count(*) FILTER (WHERE bid_status = 'REJECTED_FLOOR') AS price,
          count(*) FILTER (WHERE bid_status = 'REJECTED_POD_DURATION') AS pod_duration,
          count(*) FILTER (WHERE bid_status = 'REJECTED_DEDUP') AS dedup,
          count(*) FILTER (WHERE bid_status = 'REJECTED_CREATIVE') AS creative,
          count(*) FILTER (WHERE floor_usd IS NULL) AS no_floor_bids,
          count(*) AS bids
        FROM b_n
    """)
    a = ctx.one("""
        SELECT count(*) AS auctions,
          count(*) FILTER (WHERE floor_usd IS NULL) AS no_floor,
          count(*) FILTER (WHERE deal_type = 'DIRECT') AS direct,
          count(*) FILTER (WHERE deal_type = 'PG') AS pg,
          count(*) FILTER (WHERE deal_type = 'PMP') AS pmp
        FROM a_n
    """)
    collisions = int(
        ctx.value("""
        SELECT count(*) FROM af
        WHERE deal_type = 'PMP' AND n_price_rej > 0 AND n_valid = 0 AND floor_usd IS NOT NULL
    """)
        or 0
    )
    nonprice = int(r.get("nonprice") or 0)
    price = int(r.get("price") or 0)

    # -- floor changes -------------------------------------------------------------
    changes_sql = """
        WITH d AS (
          SELECT segment, log_date, mode(coalesce(floor_rule_id, '')) AS rule,
                 median(floor_usd) AS floor
          FROM a_n WHERE leakage_eligible GROUP BY segment, log_date
        ), l AS (
          SELECT *, lag(rule) OVER w AS prev_rule, lag(floor) OVER w AS prev_floor
          FROM d WINDOW w AS (PARTITION BY segment ORDER BY log_date)
        )
        SELECT segment, log_date, rule, floor, prev_rule, prev_floor FROM l
        WHERE prev_rule IS NOT NULL AND (
          rule <> prev_rule
          OR (rule = '' AND abs(floor / nullif(prev_floor, 0) - 1) > 0.01))
        ORDER BY log_date, segment
    """
    change_rows = ctx.rows(changes_sql)
    floor_changes = [
        FloorChange(
            segment=x["segment"],
            change_date=x["log_date"],
            previous_rule=x["prev_rule"] or None,
            new_rule=x["rule"] or None,
            previous_floor_cpm=opt(x["prev_floor"]),
            new_floor_cpm=opt(x["floor"]),
        )
        for x in change_rows[:_MAX_FLOOR_CHANGES]
    ]

    # -- GAM price granularity truncation -------------------------------------------
    threshold = repr(c.truncation_threshold_pct / 100.0)
    t = ctx.one(f"""
        WITH t AS (
          SELECT property_id, clearing_recorded - gam_line_item_cpm AS gap,
                 clearing_recorded - gam_line_item_cpm > clearing_recorded * {threshold}
                   AS truncated
          FROM af
          WHERE gam_line_item_cpm IS NOT NULL AND programmatic_win_rendered
            AND clearing_recorded > 0
        )
        SELECT count(*) AS n, count(*) FILTER (WHERE truncated) AS truncated,
               avg(gap) FILTER (WHERE truncated) AS avg_gap,
               sum(gap) FILTER (WHERE truncated) / 1000.0 AS gap_usd,
               string_agg(DISTINCT property_id, ',' ORDER BY property_id)
                 FILTER (WHERE truncated) AS props
        FROM t
    """)
    truncation = TruncationSummary(
        impressions_with_line_item=int(t.get("n") or 0),
        truncated_impressions=int(t.get("truncated") or 0),
        truncated_pct=pct(t.get("truncated"), t.get("n")),
        avg_truncation_cpm=opt(t.get("avg_gap")),
        revenue_gap_usd=num(t.get("gap_usd")),
        properties=_split(t.get("props")),
    )

    # -- FX and other anomalies -----------------------------------------------------
    fx = ctx.one("""
        SELECT string_agg(DISTINCT upper(floor_currency), ',' ORDER BY upper(floor_currency))
                 FILTER (WHERE NOT fx_missing AND upper(floor_currency) <> 'USD') AS applied,
               string_agg(DISTINCT upper(floor_currency), ',' ORDER BY upper(floor_currency))
                 FILTER (WHERE fx_missing) AS missing
        FROM a_n
    """)
    o = ctx.one("""
        SELECT
          (SELECT count(*) FROM auctions) - (SELECT count(*) FROM a_n) AS dropped_auctions,
          (SELECT count(*) FROM bids) - (SELECT count(*) FROM b_n) AS dropped_bids,
          (SELECT count(*) FROM impressions i ANTI JOIN a_n USING (auction_id))
            AS orphan_impressions,
          (SELECT count(*) FROM a_n ANTI JOIN impressions USING (auction_id)) AS no_impression,
          (SELECT count(*) FROM (SELECT auction_id FROM b_n WHERE bid_status = 'VALID_WIN'
             GROUP BY 1 HAVING count(*) > 1)) AS multi_win
    """)
    anomalies: list[str] = []
    if truncation.truncated_impressions:
        anomalies.append(
            f"GAM line-item price granularity truncation: {truncation.truncated_impressions:,} "
            f"impression(s) ({truncation.truncated_pct:.1f}% of header-bidding wins tracked in "
            f"GAM) were booked more than {c.truncation_threshold_pct:g}% below the winning bid, "
            f"an average of {fmt_usd(truncation.avg_truncation_cpm or 0)} CPM "
            f"({', '.join(truncation.properties)})."
        )
    for key, text in (
        ("dropped_auctions", "duplicate or incomplete auction row(s) were dropped"),
        ("dropped_bids", "bid row(s) were dropped as duplicates or for missing auctions"),
        ("orphan_impressions", "impression row(s) reference unknown auctions and were ignored"),
        ("no_impression", "auction(s) had no ad server row and were treated as unfilled"),
        ("multi_win", "auction(s) reported more than one winning bid; the highest was used"),
    ):
        n = int(o.get(key) or 0)
        if n:
            anomalies.append(f"{n:,} {text}.")
    if conflicts:
        anomalies.append(
            "ssp_fees.csv reporting basis conflicts with bid-level gross flags for: "
            + ", ".join(conflicts)
            + "."
        )
    if fx.get("applied"):
        anomalies.append(f"Currency conversion applied to floors in {fx['applied']}.")

    return DataQualitySection(
        days_expected=expected,
        days_covered=covered,
        gap_dates=gap_dates[:_MAX_GAP_DATES],
        pipeline_net_revenue_usd=pipeline,
        reported_net_revenue_usd=reported,
        revenue_variance_pct=variance,
        reconciliation_note=recon,
        gross_to_net_note=gross_note,
        gross_bids=gross,
        gross_bid_pct=pct(gross, g.get("bids")),
        ssps_with_default_fee=_split(g.get("defaulted")),
        fee_basis_conflicts=conflicts,
        nonprice_rejections=nonprice,
        nonprice_rejection_pct=pct(nonprice, nonprice + price),
        nonprice_breakdown={
            "REJECTED_POD_DURATION": int(r.get("pod_duration") or 0),
            "REJECTED_DEDUP": int(r.get("dedup") or 0),
            "REJECTED_CREATIVE": int(r.get("creative") or 0),
        },
        price_rejections=price,
        bids_without_floor_pct=pct(r.get("no_floor_bids"), r.get("bids")),
        auctions_without_floor=int(a.get("no_floor") or 0),
        auctions_without_floor_pct=pct(a.get("no_floor"), a.get("auctions")),
        direct_auctions=int(a.get("direct") or 0),
        pg_auctions=int(a.get("pg") or 0),
        pmp_auctions=int(a.get("pmp") or 0),
        pmp_floor_collisions=collisions,
        floor_changes=floor_changes,
        floor_change_count=len(change_rows),
        truncation=truncation,
        fx_currencies_applied=_split(fx.get("applied")),
        fx_missing_currencies=_split(fx.get("missing")),
        other_anomalies=anomalies,
    )

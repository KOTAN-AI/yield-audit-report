"""Normalization: builds the analysis tables every report section reads.

Tables created (DuckDB dialect):

* ``a_n``  - auctions, de-duplicated, with ``floor_usd`` (FX-converted), segment,
  date, UTC hour, daypart, ``is_ctv``, and ``leakage_eligible``.
* ``b_n``  - bids joined to auctions with ``net_cpm`` (gross-to-net), ``eval_cpm``
  (eCPM30 for CTV, net CPM otherwise), ``floor_variance`` and status flags.
* ``req``  - one row per (auction, SSP) bid request.
* ``af``   - one row per auction: winner, second valid bid, highest price-rejected
  bid, ad-server outcome, net clearing, and revenue.

Key rules:

* Gross-to-net: ``net = net_bid_cpm`` when supplied; else ``raw x (1 - rev_share)``
  for gross bids (rev share from ssp_fees.csv, or the configured default); else ``raw``.
* eCPM30 = ``net / creative_duration_sec x 30`` for CTV bids with a positive duration.
* Leakage-eligible auctions: deal type OPEN or PMP with a non-null floor.
"""

from __future__ import annotations

from kotan_audit.analytics._base import AnalysisContext, pct

__all__ = ["prepare"]

VALID = "('VALID_WIN', 'VALID_LOSS')"
NON_PRICE = "('REJECTED_POD_DURATION', 'REJECTED_DEDUP', 'REJECTED_CREATIVE')"
EXACT = "DECIMAL(38, 12)"
"""Fixed-point type for money and CPM columns (exact, order-independent aggregation)."""


def prepare(ctx: AnalysisContext) -> None:
    """Create ``a_n``, ``b_n``, ``req``, and ``af`` and record normalization assumptions."""
    db = ctx.backend
    fee = repr(float(ctx.config.default_rev_share_pct))

    db.execute("""
        CREATE OR REPLACE TABLE a_n AS
        SELECT a.*,
          a.floor_price_cpm * coalesce(fx.usd_per_unit, 1.0) AS floor_usd,
          fx.usd_per_unit IS NULL AND a.floor_currency IS NOT NULL
            AND upper(a.floor_currency) <> 'USD' AS fx_missing,
          a.inventory_type IN ('CTV_POD', 'HYBRID') AS is_ctv,
          a.placement_id || ' · ' || a.device_type || ' · ' || a.geo_country AS segment,
          CAST(a.timestamp_utc AS DATE) AS log_date,
          CAST(hour(a.timestamp_utc) AS INTEGER) AS hour_utc,
          CASE WHEN hour(a.timestamp_utc) < 6 THEN 'overnight'
               WHEN hour(a.timestamp_utc) < 12 THEN 'morning'
               WHEN hour(a.timestamp_utc) < 18 THEN 'afternoon'
               ELSE 'evening' END AS daypart,
          a.deal_type IN ('OPEN', 'PMP') AND a.floor_price_cpm IS NOT NULL AS leakage_eligible
        FROM auctions a
        LEFT JOIN fx_rates fx ON fx.currency = upper(a.floor_currency)
        WHERE a.auction_id IS NOT NULL AND a.timestamp_utc IS NOT NULL
        QUALIFY row_number() OVER (
          PARTITION BY a.auction_id
          ORDER BY a.timestamp_utc, a.placement_id, a.floor_price_cpm NULLS LAST) = 1
    """)

    db.execute(f"""
        CREATE OR REPLACE TABLE b_n AS
        WITH base AS (
          SELECT b.*,
            a.is_ctv, a.floor_usd, a.segment, a.leakage_eligible, a.deal_type, a.daypart,
            a.hour_utc, a.placement_id, a.device_type, a.geo_country, a.log_date,
            CASE WHEN b.net_bid_cpm IS NOT NULL THEN b.net_bid_cpm
                 WHEN b.is_gross_bid THEN b.raw_bid_cpm * (1 - coalesce(f.rev_share_pct, {fee}))
                 ELSE b.raw_bid_cpm END AS net_cpm,
            b.is_gross_bid AND b.net_bid_cpm IS NULL AND f.rev_share_pct IS NULL
              AS fee_defaulted,
            b.bid_status IN {VALID} AS is_valid,
            b.bid_status IN {NON_PRICE} AS is_nonprice
          FROM bids b
          JOIN a_n a USING (auction_id)
          LEFT JOIN ssp_fees f ON f.ssp_name = b.ssp_name
          QUALIFY row_number() OVER (PARTITION BY b.bid_id ORDER BY b.auction_id) = 1
        ), ev AS (
          SELECT *,
            CASE WHEN is_ctv AND creative_duration_sec > 0
                 THEN net_cpm / creative_duration_sec * 30.0 ELSE net_cpm END AS eval_cpm
          FROM base
        )
        SELECT *,
          CASE WHEN floor_usd > 0 THEN eval_cpm / floor_usd - 1 END AS floor_variance
        FROM ev
    """)

    ctx.requests_inferred = not db.table_exists("bid_requests")
    if ctx.requests_inferred:
        db.execute("CREATE OR REPLACE TABLE req AS SELECT DISTINCT auction_id, ssp_name FROM b_n")
    else:
        db.execute("""
            CREATE OR REPLACE TABLE req AS
            SELECT DISTINCT r.auction_id, r.ssp_name FROM bid_requests r
            JOIN a_n USING (auction_id) WHERE r.ssp_name IS NOT NULL
            UNION
            SELECT DISTINCT auction_id, ssp_name FROM b_n
        """)

    db.execute(f"""
        CREATE OR REPLACE TABLE af AS
        WITH w AS (
          SELECT auction_id, bid_id AS win_bid_id, ssp_name AS win_ssp, dsp_seat_id AS win_seat,
                 net_cpm AS win_net, eval_cpm AS win_eval, creative_duration_sec AS win_duration
          FROM b_n WHERE bid_status = 'VALID_WIN' AND net_cpm IS NOT NULL
          QUALIFY row_number() OVER (
            PARTITION BY auction_id ORDER BY eval_cpm DESC, bid_id) = 1
        ), r AS (
          SELECT auction_id, bid_id AS rej_bid_id, ssp_name AS rej_ssp, net_cpm AS rej_net,
                 eval_cpm AS rej_eval, creative_duration_sec AS rej_duration
          FROM b_n WHERE bid_status = 'REJECTED_FLOOR' AND net_cpm IS NOT NULL
          QUALIFY row_number() OVER (PARTITION BY auction_id ORDER BY net_cpm DESC, bid_id) = 1
        ), agg AS (
          SELECT auction_id,
            count(*) AS n_bids,
            count(*) FILTER (WHERE is_valid) AS n_valid,
            count(*) FILTER (WHERE bid_status = 'REJECTED_FLOOR') AS n_price_rej,
            count(*) FILTER (WHERE is_nonprice) AS n_nonprice_rej,
            count(*) FILTER (WHERE bid_status = 'TIMEOUT') AS n_timeouts,
            list_sort(list(eval_cpm) FILTER (WHERE is_valid AND eval_cpm IS NOT NULL), 'DESC')
              AS valid_evals
          FROM b_n GROUP BY auction_id
        ), imp AS (
          SELECT i.auction_id, i.winning_ssp, i.is_rendered, i.gam_line_item_cpm,
            i.net_clearing_cpm AS clearing_recorded,
            CASE WHEN i.is_gross_clearing
                 THEN i.net_clearing_cpm * (1 - coalesce(f.rev_share_pct, {fee}))
                 ELSE i.net_clearing_cpm END AS clearing_all
          FROM impressions i
          LEFT JOIN ssp_fees f ON f.ssp_name = i.winning_ssp
          QUALIFY row_number() OVER (
            PARTITION BY i.auction_id
            ORDER BY i.is_rendered DESC, i.net_clearing_cpm DESC NULLS LAST, i.winning_ssp) = 1
        ), joined AS (
          SELECT a.*,
            coalesce(agg.n_bids, 0) AS n_bids,
            coalesce(agg.n_valid, 0) AS n_valid,
            coalesce(agg.n_price_rej, 0) AS n_price_rej,
            coalesce(agg.n_nonprice_rej, 0) AS n_nonprice_rej,
            coalesce(agg.n_timeouts, 0) AS n_timeouts,
            agg.valid_evals[2] AS second_valid_eval,
            w.* EXCLUDE (auction_id),
            r.* EXCLUDE (auction_id),
            coalesce(imp.winning_ssp, 'unfilled') AS winning_ssp,
            coalesce(imp.is_rendered, FALSE) AS is_rendered,
            imp.gam_line_item_cpm,
            imp.clearing_recorded,
            CASE WHEN coalesce(imp.is_rendered, FALSE) THEN coalesce(imp.clearing_all, 0.0)
                 ELSE 0.0 END AS clearing_net
          FROM a_n a
          LEFT JOIN agg USING (auction_id)
          LEFT JOIN w USING (auction_id)
          LEFT JOIN r USING (auction_id)
          LEFT JOIN imp USING (auction_id)
        ), derived AS (
          SELECT *,
            clearing_net / 1000.0 AS revenue_usd,
            CASE WHEN is_ctv AND win_duration > 0 AND winning_ssp = win_ssp
                 THEN clearing_net / win_duration * 30.0 ELSE clearing_net END AS clearing_eval,
            winning_ssp = win_ssp AND is_rendered AS programmatic_win_rendered,
            deal_type <> 'DIRECT' AND winning_ssp <> 'direct' AS is_programmatic
          FROM joined
        )
        SELECT *,
          -- Measured leakage (Section 2). CTV compares like-for-like eCPM30 over the
          -- rejected spot's seconds; Open Web compares net CPMs directly.
          CASE
            WHEN NOT leakage_eligible OR rej_net IS NULL THEN 0.0
            WHEN is_ctv AND rej_duration > 0 THEN
              greatest(rej_eval - clearing_eval, 0) * rej_duration / 30.0 / 1000.0
            ELSE greatest(rej_net - clearing_net, 0) / 1000.0
          END AS leak_usd
        FROM derived
    """)

    for table in ("a_n", "b_n", "af"):
        _exact_numerics(ctx, table)
    _record_assumptions(ctx)


def _exact_numerics(ctx: AnalysisContext, table: str) -> None:
    """Store floating-point columns as DECIMAL so aggregates are exact.

    Floating-point addition is not associative, and DuckDB aggregates in parallel,
    so SUM/AVG over DOUBLE can differ in the last digits between runs. Fixed-point
    DECIMAL sums are exact and order-independent, which keeps reports reproducible.
    """
    for row in ctx.rows(f"DESCRIBE {table}"):
        if str(row["column_type"]).upper() in ("DOUBLE", "FLOAT", "REAL"):
            col = '"' + str(row["column_name"]).replace('"', '""') + '"'
            ctx.backend.execute(
                f"ALTER TABLE {table} ALTER COLUMN {col} TYPE {EXACT} USING CAST({col} AS {EXACT})"
            )


def _record_assumptions(ctx: AnalysisContext) -> None:
    c = ctx.config
    s = ctx.one("""
        SELECT
          (SELECT count(*) FROM a_n) AS auctions,
          (SELECT count(*) FROM a_n WHERE is_ctv) AS ctv_auctions,
          (SELECT count(*) FROM a_n WHERE floor_usd IS NULL AND deal_type IN ('OPEN', 'PMP'))
            AS null_floor,
          (SELECT count(*) FROM b_n WHERE is_gross_bid AND net_bid_cpm IS NULL) AS gross_bids,
          (SELECT count(*) FROM ssp_fees) AS fee_rows,
          (SELECT string_agg(DISTINCT ssp_name, ', ' ORDER BY ssp_name) FROM b_n
             WHERE fee_defaulted) AS defaulted_ssps,
          (SELECT string_agg(DISTINCT upper(floor_currency), ', ' ORDER BY upper(floor_currency))
             FROM a_n WHERE fx_missing) AS fx_missing,
          (SELECT string_agg(currency || ' = ' || CAST(usd_per_unit AS VARCHAR), ', '
             ORDER BY currency) FROM fx_rates WHERE currency <> 'USD') AS fx_used
    """)
    ctx.has_ctv = bool(s["ctv_auctions"])
    ctx.notes.assume(
        "Scope: the audit analyzes historical log data only. It is not a revenue forecast."
    )
    ctx.notes.assume(
        "Direct-sold and programmatic guaranteed (PG) auctions are excluded from open-auction "
        "leakage totals; open auction and PMP auctions are included."
    )
    if s["null_floor"]:
        ctx.notes.assume(
            f"{s['null_floor']:,} open or PMP auction(s) "
            f"({pct(s['null_floor'], s['auctions']):.1f}% of all auctions) had no floor value "
            "and are excluded from floor-leakage calculations."
        )
    if s["gross_bids"]:
        basis = "ssp_fees.csv" if s["fee_rows"] else "the default rev share"
        ctx.notes.assume(
            f"{s['gross_bids']:,} gross bid(s) were converted to net publisher yield using "
            f"rev-share rates from {basis}."
        )
    if s["defaulted_ssps"]:
        ctx.notes.assume(
            f"A default rev share of {c.default_rev_share_pct * 100:.1f}% was applied to gross "
            f"bids from SSP(s) missing in ssp_fees.csv: {s['defaulted_ssps']}."
        )
    ctx.notes.assume(
        "Bid and clearing prices are assumed to be in USD; floors are converted to USD with the "
        f"configured FX rates ({s['fx_used'] or 'USD only'})."
    )
    if s["fx_missing"]:
        ctx.notes.assume(
            f"No FX rate was configured for floor currency {s['fx_missing']}; those floors were "
            "treated as USD."
        )
    if ctx.has_ctv:
        ctx.notes.assume(
            "CTV/FAST floors are interpreted as 30-second-equivalent CPMs (eCPM30), and CTV bids "
            "are compared to them as eCPM30 = net CPM / creative seconds x 30."
        )
        ctx.notes.assume(
            "CTV measured leakage compares the highest price-rejected bid with the slot's "
            "clearing price in eCPM30 terms, valued over the rejected spot's length, so a long "
            "rejected spot is not credited with more time than it would have filled."
        )
    if ctx.requests_inferred:
        ctx.notes.assume(
            "No bid request log was supplied, so bid requests were inferred from bid responses "
            "and timeouts. No-bids are not visible, which overstates bid rate."
        )

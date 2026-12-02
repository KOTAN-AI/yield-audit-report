"""``PrebidGAMAdapter``: Prebid analytics events + GAM Data Transfer NetworkImpressions.

Expected inputs
---------------
``prebid``: a flattened Prebid.js / Prebid Server analytics export with one row
per event. Recognized columns (case-insensitive; aliases in parentheses):

* ``eventType``: auctionInit, bidRequested, bidResponse, bidRejected, bidTimeout,
  setTargeting, bidWon, auctionEnd
* ``auctionId``, ``timestamp`` (epoch s/ms/us or ISO-8601), ``adUnitCode``
* ``domain`` (pageDomain, site), ``deviceType``, ``country``
* ``floorValue``, ``floorCurrency``, ``floorRule``, ``dealType``, ``dealId``
* ``bidder``, ``bidId`` (requestId, adId), ``cpm``, ``netRevenue``
* ``buyerId`` (meta.buyerId), ``advertiserDomain``, ``timeToRespond``,
  ``rejectionReason``, ``creativeDuration``

``gam``: GAM Data Transfer ``NetworkImpressions`` rows. The join to Prebid uses
key-values in ``CustomTargeting`` (``hb_auction_id``, plus ``hb_adunit`` when
one Prebid auction covers several ad units) together with ``hb_bidder``,
``hb_pb``, and ``hb_adid``. These can also be supplied as separate columns.
``EstimatedBackfillRevenue`` (USD per impression), ``Product``, and ``Rate``
(direct line-item CPM) are used when present.

Mapping rules
-------------
* Prebid auction winner: the bid named in ``setTargeting`` (``bidId``), or the
  highest-CPM ``bidResponse`` when targeting events are absent.
* Rendered: a GAM impression exists for the auction. A Prebid winner with no GAM
  impression is a post-auction loss.
* Clearing: the winning Prebid bid when GAM served the header-bidding line item;
  ``EstimatedBackfillRevenue x 1000`` for Ad Exchange; ``Rate`` for direct lines.
* ``netRevenue = false`` marks a gross bid; it is converted to net later using
  ``ssp_fees.csv``.
"""

from __future__ import annotations

from collections.abc import Mapping

from kotan_audit.context import ExecutionContext
from kotan_audit.errors import IngestionError
from kotan_audit.ingestion._sql import (
    bool_expr,
    materialize,
    register_source,
    resolve_columns,
    scalar,
)
from kotan_audit.ingestion.base import check_roles
from kotan_audit.ports import ExecutionBackend, IngestionResult
from kotan_audit.schema import AUCTIONS, BID_REQUESTS, BIDS, IMPRESSIONS, UNFILLED_SSP

__all__ = ["PrebidGAMAdapter"]

PREBID_COLUMNS: dict[str, tuple[str, ...]] = {
    "ev": ("eventType", "event_type", "event"),
    "auction": ("auctionId", "auction_id"),
    "ts": ("timestamp", "ts", "time", "event_time"),
    "ad_unit": ("adUnitCode", "ad_unit_code", "ad_unit", "placement_id"),
    "domain": ("domain", "pageDomain", "page_domain", "site", "property_id"),
    "device": ("deviceType", "device_type", "device"),
    "country": ("country", "geo", "geo_country"),
    "floor": ("floorValue", "floor_value", "floor", "floor_price_cpm"),
    "floor_currency": ("floorCurrency", "floor_currency"),
    "floor_rule": ("floorRule", "floorRuleValue", "floor_rule", "floor_rule_id"),
    "deal_type": ("dealType", "deal_type"),
    "deal_id": ("dealId", "deal_id"),
    "bidder": ("bidder", "bidderCode", "bidder_code", "ssp_name"),
    "bid_id": ("bidId", "requestId", "adId", "bid_id"),
    "cpm": ("cpm", "bid_cpm"),
    "net_revenue": ("netRevenue", "net_revenue"),
    "buyer": ("buyerId", "meta.buyerId", "meta_buyerId", "buyer_id", "dsp_seat_id"),
    "adomain": ("advertiserDomain", "meta.advertiserDomains", "adomain", "advertiser_domain"),
    "latency": ("timeToRespond", "time_to_respond", "latency_ms", "response_latency_ms"),
    "reason": ("rejectionReason", "rejection_reason"),
    "duration": ("creativeDuration", "creative_duration", "creative_duration_sec"),
}
PREBID_REQUIRED = ("ev", "auction", "ts", "ad_unit", "bidder")

GAM_COLUMNS: dict[str, tuple[str, ...]] = {
    "targeting": ("CustomTargeting", "custom_targeting"),
    "hb_auction_id": ("hb_auction_id",),
    "hb_adunit": ("hb_adunit",),
    "hb_bidder": ("hb_bidder",),
    "hb_pb": ("hb_pb",),
    "hb_adid": ("hb_adid",),
    "ebr": ("EstimatedBackfillRevenue", "estimated_backfill_revenue"),
    "product": ("Product", "product"),
    "rate": ("Rate", "LineItemRate", "line_item_rate"),
}

_TEXT = "NULLIF(trim(CAST({} AS VARCHAR)), '')"


def _text(expr: str) -> str:
    return _TEXT.format(expr)


def _kv(targeting: str, explicit: str, key: str) -> str:
    """Value of ``key`` from an explicit column, else parsed from CustomTargeting."""
    parsed = (
        "NULL"
        if targeting == "NULL"
        else f"NULLIF(regexp_extract(CAST({targeting} AS VARCHAR), "
        f"'(?:^|;)\\s*{key}=([^;]*)', 1), '')"
    )
    return f"coalesce({_text(explicit)}, {parsed})"


class PrebidGAMAdapter:
    """Open Web adapter for Prebid analytics logs joined to GAM Data Transfer files."""

    name = "prebid-gam"
    description = "Prebid analytics events joined to GAM Data Transfer NetworkImpressions."
    source_roles = ("prebid", "gam")
    required_roles = ("prebid", "gam")

    def ingest(
        self,
        sources: Mapping[str, str],
        backend: ExecutionBackend,
        context: ExecutionContext,
    ) -> IngestionResult:
        check_roles(self.name, sources, self.required_roles, self.source_roles)
        warnings: list[str] = []
        register_source(backend, "raw_prebid", sources["prebid"], role="prebid")
        # CustomTargeting values are full of ';' and '=', which confuse delimiter sniffing.
        register_source(backend, "raw_gam", sources["gam"], role="gam", pin_csv_delimiter=True)

        pb, pb_absent = resolve_columns(
            backend,
            "raw_prebid",
            PREBID_COLUMNS,
            required=PREBID_REQUIRED,
            source_label="prebid",
        )
        for logical, label in (
            ("device", "device type"),
            ("country", "country"),
            ("domain", "page domain"),
        ):
            if logical in pb_absent:
                warnings.append(f"prebid: no {label} column; segments use 'unknown'.")
        if "net_revenue" in pb_absent:
            warnings.append("prebid: no netRevenue column; all bids assumed to be net.")

        backend.execute(f"""
            CREATE OR REPLACE TEMP VIEW pb AS SELECT
              lower({_text(pb["ev"])}) AS ev,
              {_text(pb["auction"])} AS auction_raw,
              {pb["ts"]} AS ts,
              {_text(pb["ad_unit"])} AS ad_unit,
              {_text(pb["domain"])} AS domain,
              {_text(pb["device"])} AS device,
              {_text(pb["country"])} AS country,
              TRY_CAST({_text(pb["floor"])} AS DOUBLE) AS floor,
              upper({_text(pb["floor_currency"])}) AS floor_currency,
              {_text(pb["floor_rule"])} AS floor_rule,
              upper({_text(pb["deal_type"])}) AS deal_type,
              {_text(pb["deal_id"])} AS deal_id,
              lower({_text(pb["bidder"])}) AS bidder,
              {_text(pb["bid_id"])} AS bid_id,
              TRY_CAST({_text(pb["cpm"])} AS DOUBLE) AS cpm,
              {bool_expr(pb["net_revenue"])} AS net_revenue,
              {_text(pb["buyer"])} AS buyer,
              {_text(pb["adomain"])} AS adomain,
              TRY_CAST({_text(pb["latency"])} AS DOUBLE) AS latency,
              {_text(pb["reason"])} AS reason,
              TRY_CAST({_text(pb["duration"])} AS DOUBLE) AS duration
            FROM raw_prebid
        """)

        composite = (
            scalar(
                backend,
                "SELECT count(DISTINCT (auction_raw, ad_unit)) - count(DISTINCT auction_raw) "
                "FROM pb WHERE auction_raw IS NOT NULL AND ad_unit IS NOT NULL",
            )
            > 0
        )
        key_expr = "auction_raw || '::' || ad_unit" if composite else "auction_raw"
        if composite:
            warnings.append(
                "prebid: auctions span several ad units; auction_id is auctionId::adUnitCode "
                "and GAM rows must carry hb_adunit to join."
            )
        backend.execute(f"""
            CREATE OR REPLACE TEMP VIEW pbk AS
            SELECT {key_expr} AS key, * FROM pb
            WHERE auction_raw IS NOT NULL AND ad_unit IS NOT NULL
        """)
        dropped = scalar(
            backend, "SELECT count(*) FROM pb WHERE auction_raw IS NULL OR ad_unit IS NULL"
        )
        if dropped:
            warnings.append(
                f"prebid: {dropped:,} event(s) lacked auctionId or adUnitCode and were ignored."
            )

        # Prebid winner per auction: setTargeting first, else highest-CPM response.
        backend.execute("""
            CREATE OR REPLACE TEMP VIEW pb_winner AS
            WITH targeted AS (
              SELECT key, min(bid_id) AS bid_id FROM pbk
              WHERE ev = 'settargeting' AND bid_id IS NOT NULL GROUP BY key
            ), ranked AS (
              SELECT key, bid_id, row_number() OVER (
                PARTITION BY key ORDER BY cpm DESC NULLS LAST, bid_id) AS rn
              FROM pbk WHERE ev = 'bidresponse'
            ), chosen AS (
              SELECT coalesce(t.key, r.key) AS key, coalesce(t.bid_id, r.bid_id) AS bid_id
              FROM (SELECT * FROM ranked WHERE rn = 1) r FULL OUTER JOIN targeted t
                ON r.key = t.key
            )
            SELECT c.key, c.bid_id, min(b.bidder) AS bidder, max(b.cpm) AS cpm,
                   bool_and(coalesce(b.net_revenue, TRUE)) AS net_revenue
            FROM chosen c JOIN pbk b
              ON b.key = c.key AND b.bid_id = c.bid_id AND b.ev = 'bidresponse'
            GROUP BY c.key, c.bid_id
        """)

        backend.execute("""
            CREATE OR REPLACE TEMP VIEW stg_auctions AS SELECT
              key AS auction_id,
              min(ts) AS timestamp_utc,
              'OPEN_WEB' AS inventory_type,
              coalesce(min(domain), 'unknown') AS property_id,
              min(ad_unit) AS placement_id,
              coalesce(min(device), 'unknown') AS device_type,
              coalesce(min(country), 'unknown') AS geo_country,
              coalesce(min(floor) FILTER (WHERE ev = 'auctioninit'), min(floor))
                AS floor_price_cpm,
              coalesce(min(floor_currency), 'USD') AS floor_currency,
              min(floor_rule) AS floor_rule_id,
              coalesce(min(deal_type),
                       CASE WHEN min(deal_id) IS NOT NULL THEN 'PMP' ELSE 'OPEN' END)
                AS deal_type,
              min(deal_id) AS deal_id
            FROM pbk GROUP BY key
        """)

        backend.execute("""
            CREATE OR REPLACE TEMP VIEW stg_bids AS SELECT
              coalesce(b.bid_id, b.key || ':' || b.bidder || ':' || b.ev) AS bid_id,
              b.key AS auction_id,
              b.bidder AS ssp_name,
              coalesce(b.buyer, 'unknown') AS dsp_seat_id,
              CASE
                WHEN b.ev = 'bidtimeout' THEN 'TIMEOUT'
                WHEN b.ev = 'bidrejected' THEN CASE
                  WHEN lower(coalesce(b.reason, '')) LIKE '%floor%' THEN 'REJECTED_FLOOR'
                  WHEN lower(coalesce(b.reason, '')) LIKE '%duration%'
                    THEN 'REJECTED_POD_DURATION'
                  WHEN regexp_matches(lower(coalesce(b.reason, '')),
                                      'dedup|separation|duplicate')
                    THEN 'REJECTED_DEDUP'
                  ELSE 'REJECTED_CREATIVE' END
                WHEN w.bid_id IS NOT NULL THEN 'VALID_WIN'
                ELSE 'VALID_LOSS'
              END AS bid_status,
              coalesce(b.cpm, 0.0) AS raw_bid_cpm,
              NOT coalesce(b.net_revenue, TRUE) AS is_gross_bid,
              CASE WHEN coalesce(b.net_revenue, TRUE) THEN coalesce(b.cpm, 0.0) END
                AS net_bid_cpm,
              b.latency AS response_latency_ms,
              b.duration AS creative_duration_sec,
              b.adomain AS advertiser_domain
            FROM pbk b
            LEFT JOIN pb_winner w
              ON b.ev = 'bidresponse' AND w.key = b.key AND w.bid_id = b.bid_id
            WHERE b.ev IN ('bidresponse', 'bidrejected', 'bidtimeout')
        """)
        unmapped = scalar(
            backend,
            """
            SELECT count(*) FROM pbk WHERE ev = 'bidrejected'
              AND NOT regexp_matches(lower(coalesce(reason, '')),
                                     'floor|duration|dedup|separation|duplicate|creative')
        """,
        )
        if unmapped:
            warnings.append(
                f"prebid: {unmapped:,} rejection(s) had an unrecognized reason and were "
                "classified as non-price (REJECTED_CREATIVE)."
            )

        # --- GAM ---------------------------------------------------------------
        gm, gm_absent = resolve_columns(
            backend, "raw_gam", GAM_COLUMNS, required=(), source_label="gam"
        )
        if "targeting" in gm_absent and "hb_auction_id" in gm_absent:
            raise IngestionError(
                "gam: need a CustomTargeting column (with hb_auction_id=...) or an "
                "hb_auction_id column to join impressions to Prebid auctions."
            )
        t = gm["targeting"]
        gam_key = (
            f"{_kv(t, gm['hb_auction_id'], 'hb_auction_id')} || '::' || "
            f"{_kv(t, gm['hb_adunit'], 'hb_adunit')}"
            if composite
            else _kv(t, gm["hb_auction_id"], "hb_auction_id")
        )
        backend.execute(f"""
            CREATE OR REPLACE TEMP VIEW gam AS SELECT
              {gam_key} AS key,
              lower({_kv(t, gm["hb_bidder"], "hb_bidder")}) AS hb_bidder,
              TRY_CAST({_kv(t, gm["hb_pb"], "hb_pb")} AS DOUBLE) AS hb_pb,
              {_kv(t, gm["hb_adid"], "hb_adid")} AS hb_adid,
              TRY_CAST({_text(gm["ebr"])} AS DOUBLE) AS ebr,
              lower({_text(gm["product"])}) AS product,
              TRY_CAST({_text(gm["rate"])} AS DOUBLE) AS rate
            FROM raw_gam
        """)
        backend.execute("""
            CREATE OR REPLACE TEMP VIEW gam_k AS SELECT
              key, min(hb_bidder) AS hb_bidder, min(hb_pb) AS hb_pb,
              coalesce(sum(ebr), 0) AS ebr, min(product) AS product, min(rate) AS rate,
              count(*) AS n_rows
            FROM gam WHERE key IS NOT NULL GROUP BY key
        """)
        no_key = scalar(backend, "SELECT count(*) FROM gam WHERE key IS NULL")
        if no_key:
            warnings.append(
                f"gam: {no_key:,} impression row(s) had no hb_auction_id and could not be joined."
            )
        orphan = scalar(
            backend, "SELECT count(*) FROM gam_k WHERE key NOT IN (SELECT key FROM pbk)"
        )
        if orphan:
            warnings.append(
                f"gam: {orphan:,} impression(s) reference auctions absent from "
                "the Prebid log and were ignored."
            )
        dupes = scalar(backend, "SELECT count(*) FROM gam_k WHERE n_rows > 1")
        if dupes:
            warnings.append(
                f"gam: {dupes:,} auction(s) had more than one impression row; rows were combined."
            )

        is_adx = "(g.ebr > 0 OR coalesce(g.product, '') LIKE '%exchange%')"
        backend.execute(f"""
            CREATE OR REPLACE TEMP VIEW stg_impressions AS SELECT
              a.key AS auction_id,
              CASE
                WHEN g.key IS NOT NULL AND g.hb_bidder IS NOT NULL THEN g.hb_bidder
                WHEN g.key IS NOT NULL AND {is_adx} THEN 'google_adx'
                WHEN g.key IS NOT NULL THEN 'direct'
                WHEN w.bidder IS NOT NULL THEN w.bidder
                ELSE '{UNFILLED_SSP}'
              END AS winning_ssp,
              CASE
                WHEN g.key IS NOT NULL AND g.hb_bidder IS NOT NULL THEN
                  coalesce(CASE WHEN w.bidder = g.hb_bidder THEN w.cpm END, g.hb_pb, 0.0)
                WHEN g.key IS NOT NULL AND {is_adx} THEN g.ebr * 1000.0
                WHEN g.key IS NOT NULL THEN coalesce(g.rate, 0.0)
                ELSE 0.0
              END AS net_clearing_cpm,
              g.key IS NOT NULL AS is_rendered,
              CASE WHEN g.hb_bidder IS NOT NULL THEN g.hb_pb END AS gam_line_item_cpm,
              CASE WHEN g.hb_bidder IS NOT NULL AND w.bidder = g.hb_bidder
                   THEN NOT w.net_revenue ELSE FALSE END AS is_gross_clearing
            FROM (SELECT DISTINCT key FROM pbk) a
            LEFT JOIN gam_k g ON g.key = a.key
            LEFT JOIN pb_winner w ON w.key = a.key
        """)

        backend.execute("""
            CREATE OR REPLACE TEMP VIEW stg_bid_requests AS
            SELECT DISTINCT key AS auction_id, bidder AS ssp_name
            FROM pbk WHERE ev = 'bidrequested' AND bidder IS NOT NULL
        """)

        counts: dict[str, int] = {}
        for spec in (AUCTIONS, BIDS, IMPRESSIONS):
            res = materialize(backend, spec, f"stg_{spec.name}", source_label="prebid-gam")
            counts[spec.name] = res.row_count
            warnings.extend(res.warnings)
        if scalar(backend, "SELECT count(*) FROM stg_bid_requests"):
            res = materialize(backend, BID_REQUESTS, "stg_bid_requests", source_label="prebid-gam")
            counts[BID_REQUESTS.name] = res.row_count
        else:
            warnings.append(
                "prebid: no bidRequested events; bid requests will be inferred "
                "from bid responses and timeouts."
            )
        return IngestionResult(
            adapter=self.name,
            tables=tuple(counts),
            row_counts=counts,
            warnings=tuple(warnings),
        )

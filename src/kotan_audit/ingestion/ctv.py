"""``CTVLogAdapter``: single-table SpringServe / Publica-style CTV and FAST auction logs.

Expected input
--------------
``ctv_log``: one row per demand response (bid, no-bid, rejection, or timeout)
for each pod slot, with slot-level context repeated on every row. Recognized
columns (case-insensitive; first name preferred, aliases accepted):

* slot context: ``request_id`` (auction_id), ``timestamp``, ``channel``
  (app_bundle, property_id), ``supply_tag_id`` (placement_id), ``device_type``,
  ``country``, ``pod_id``, ``pod_position`` (slot_position), ``pod_duration``
  (pod_available_seconds), ``floor_cpm`` (30-second-equivalent), ``floor_currency``,
  ``floor_rule_id``, ``deal_type``, ``deal_id``
* demand: ``bid_id``, ``demand_partner`` (ssp_name), ``buyer_seat`` (dsp_seat_id),
  ``bid_cpm``, ``is_gross``, ``net_bid_cpm``, ``outcome`` (bid_status),
  ``rejection_reason``, ``creative_duration``, ``adomain``, ``latency_ms``
* delivery: ``is_stitched``, ``clearing_cpm`` (net CPM earned by the slot)

Outcomes are mapped to canonical statuses: won/win, lost/outbid, below_floor,
pod_duration_exceeded, competitive_separation / dedup, creative_rejected /
transcode, timeout, and no_bid (a request without a response). Canonical
status names are also accepted verbatim.

If ``request_id`` identifies a whole pod rather than a slot, the canonical
``auction_id`` becomes ``request_id#slot_position``.
"""

from __future__ import annotations

from collections.abc import Mapping

from kotan_audit.context import ExecutionContext
from kotan_audit.ingestion._sql import (
    bool_expr,
    materialize,
    register_source,
    resolve_columns,
    scalar,
)
from kotan_audit.ingestion.base import check_roles
from kotan_audit.ports import ExecutionBackend, IngestionResult
from kotan_audit.schema import (
    AUCTIONS,
    BID_REQUESTS,
    BIDS,
    IMPRESSIONS,
    UNFILLED_SSP,
    BidStatus,
)

__all__ = ["CTVLogAdapter"]

CTV_COLUMNS: dict[str, tuple[str, ...]] = {
    "auction": ("request_id", "auction_id", "ad_request_id"),
    "ts": ("timestamp", "event_time", "ts", "timestamp_utc"),
    "inventory_type": ("inventory_type",),
    "property": ("channel", "app_bundle", "property_id", "channel_id"),
    "placement": ("supply_tag_id", "placement_id", "supply_tag", "ad_unit"),
    "device": ("device_type", "device"),
    "country": ("country", "geo_country", "geo"),
    "pod_id": ("pod_id", "break_id"),
    "slot": ("pod_position", "slot_position", "slot"),
    "pod_seconds": ("pod_duration", "pod_available_seconds", "pod_max_duration"),
    "floor": ("floor_cpm", "floor_price_cpm", "floor"),
    "floor_currency": ("floor_currency",),
    "floor_rule": ("floor_rule_id", "floor_rule"),
    "deal_type": ("deal_type",),
    "deal_id": ("deal_id",),
    "bid_id": ("bid_id",),
    "ssp": ("demand_partner", "ssp_name", "ssp"),
    "seat": ("buyer_seat", "dsp_seat_id", "seat_id", "buyer_id"),
    "cpm": ("bid_cpm", "raw_bid_cpm", "cpm"),
    "is_gross": ("is_gross", "is_gross_bid"),
    "net_cpm": ("net_bid_cpm",),
    "outcome": ("outcome", "bid_status", "status"),
    "reason": ("rejection_reason", "reason"),
    "duration": ("creative_duration", "creative_duration_sec", "duration"),
    "adomain": ("adomain", "advertiser_domain"),
    "latency": ("latency_ms", "response_latency_ms"),
    "stitched": ("is_stitched", "stitched", "is_rendered"),
    "clearing": ("clearing_cpm", "net_clearing_cpm"),
}
CTV_REQUIRED = ("auction", "ts", "property", "placement", "pod_id", "slot", "floor", "ssp")

_CANONICAL = ", ".join(f"'{s.value}'" for s in BidStatus)


def _text(expr: str) -> str:
    return f"NULLIF(trim(CAST({expr} AS VARCHAR)), '')"


class CTVLogAdapter:
    """CTV/FAST adapter for single-table SSAI / ad-server auction logs."""

    name = "ctv"
    description = "Single-table SpringServe / Publica-style CTV and FAST pod auction logs."
    source_roles = ("ctv_log",)
    required_roles = ("ctv_log",)

    def ingest(
        self,
        sources: Mapping[str, str],
        backend: ExecutionBackend,
        context: ExecutionContext,
    ) -> IngestionResult:
        check_roles(self.name, sources, self.required_roles, self.source_roles)
        warnings: list[str] = []
        register_source(backend, "raw_ctv", sources["ctv_log"], role="ctv_log")
        c, absent = resolve_columns(
            backend, "raw_ctv", CTV_COLUMNS, required=CTV_REQUIRED, source_label="ctv_log"
        )
        if "is_gross" in absent and "net_cpm" in absent:
            warnings.append("ctv_log: no is_gross or net_bid_cpm column; bids assumed net.")
        if "stitched" in absent:
            warnings.append(
                "ctv_log: no is_stitched column; every winning slot is assumed "
                "stitched (post-auction loss cannot be measured)."
            )
        if "duration" in absent:
            warnings.append(
                "ctv_log: no creative_duration column; eCPM30 normalization and "
                "filled-seconds metrics are unavailable."
            )

        backend.execute(f"""
            CREATE OR REPLACE TEMP VIEW ctv AS SELECT
              {_text(c["auction"])} AS auction_raw,
              {c["ts"]} AS ts,
              upper({_text(c["inventory_type"])}) AS inventory_type,
              {_text(c["property"])} AS property,
              {_text(c["placement"])} AS placement,
              {_text(c["device"])} AS device,
              {_text(c["country"])} AS country,
              {_text(c["pod_id"])} AS pod_id,
              TRY_CAST({_text(c["slot"])} AS DOUBLE) AS slot,
              TRY_CAST({_text(c["pod_seconds"])} AS DOUBLE) AS pod_seconds,
              TRY_CAST({_text(c["floor"])} AS DOUBLE) AS floor,
              upper({_text(c["floor_currency"])}) AS floor_currency,
              {_text(c["floor_rule"])} AS floor_rule,
              upper({_text(c["deal_type"])}) AS deal_type,
              {_text(c["deal_id"])} AS deal_id,
              {_text(c["bid_id"])} AS bid_id,
              lower({_text(c["ssp"])}) AS ssp,
              {_text(c["seat"])} AS seat,
              TRY_CAST({_text(c["cpm"])} AS DOUBLE) AS cpm,
              {bool_expr(c["is_gross"])} AS is_gross,
              TRY_CAST({_text(c["net_cpm"])} AS DOUBLE) AS net_cpm,
              {_text(c["outcome"])} AS outcome,
              lower(coalesce({_text(c["outcome"])}, '')) AS o,
              lower(coalesce({_text(c["reason"])}, '')) AS r,
              TRY_CAST({_text(c["duration"])} AS DOUBLE) AS duration,
              {_text(c["adomain"])} AS adomain,
              TRY_CAST({_text(c["latency"])} AS DOUBLE) AS latency,
              {bool_expr(c["stitched"])} AS stitched,
              TRY_CAST({_text(c["clearing"])} AS DOUBLE) AS clearing
            FROM raw_ctv
        """)

        composite = (
            scalar(
                backend,
                "SELECT count(DISTINCT (auction_raw, pod_id, slot)) - count(DISTINCT auction_raw) "
                "FROM ctv WHERE auction_raw IS NOT NULL",
            )
            > 0
        )
        key_expr = (
            "auction_raw || '#' || CAST(CAST(slot AS BIGINT) AS VARCHAR)"
            if composite
            else "auction_raw"
        )
        if composite:
            warnings.append(
                "ctv_log: request_id is shared by several pod slots; auction_id "
                "is request_id#slot_position."
            )
        backend.execute(f"""
            CREATE OR REPLACE TEMP VIEW ctvk AS SELECT
              {key_expr} AS key,
              CASE
                WHEN upper(o) IN ({_CANONICAL}) THEN upper(o)
                WHEN o IN ('no_bid', 'nobid', 'no bid', 'no_fill', 'nofill') THEN 'NO_BID'
                WHEN o IN ('win', 'won', 'winner', 'served', 'filled') THEN 'VALID_WIN'
                WHEN o IN ('loss', 'lost', 'outbid', 'lose') THEN 'VALID_LOSS'
                WHEN regexp_matches(o || ' ' || r, 'timeout|timed out') THEN 'TIMEOUT'
                WHEN regexp_matches(o || ' ' || r, 'floor') THEN 'REJECTED_FLOOR'
                WHEN regexp_matches(o || ' ' || r, 'duration') THEN 'REJECTED_POD_DURATION'
                WHEN regexp_matches(o || ' ' || r, 'dedup|separation|duplicate|adomain')
                  THEN 'REJECTED_DEDUP'
                WHEN regexp_matches(o || ' ' || r, 'creative|transcod')
                  THEN 'REJECTED_CREATIVE'
                ELSE upper(outcome)
              END AS status,
              *
            FROM ctv WHERE auction_raw IS NOT NULL
        """)
        unmapped = scalar(
            backend,
            f"""
            SELECT count(*) FROM ctvk WHERE ssp IS NOT NULL
              AND (status IS NULL OR status NOT IN ({_CANONICAL}, 'NO_BID'))
        """,
        )
        if unmapped:
            warnings.append(
                f"ctv_log: {unmapped:,} row(s) have an unrecognized outcome; they "
                "are kept and flagged by validation."
            )

        backend.execute("""
            CREATE OR REPLACE TEMP VIEW ctvb AS SELECT
              *,
              coalesce(net_cpm, CASE WHEN NOT coalesce(is_gross, FALSE)
                                     THEN coalesce(cpm, 0.0) END) AS net_resolved
            FROM ctvk
            WHERE ssp IS NOT NULL AND coalesce(status, '') <> 'NO_BID'
        """)

        backend.execute("""
            CREATE OR REPLACE TEMP VIEW stg_auctions AS SELECT
              key AS auction_id,
              min(ts) AS timestamp_utc,
              coalesce(min(inventory_type), 'CTV_POD') AS inventory_type,
              min(property) AS property_id,
              min(placement) AS placement_id,
              coalesce(min(device), 'ctv') AS device_type,
              coalesce(min(country), 'unknown') AS geo_country,
              min(floor) AS floor_price_cpm,
              coalesce(min(floor_currency), 'USD') AS floor_currency,
              min(floor_rule) AS floor_rule_id,
              coalesce(min(deal_type),
                       CASE WHEN min(deal_id) IS NOT NULL THEN 'PMP' ELSE 'OPEN' END)
                AS deal_type,
              min(deal_id) AS deal_id,
              min(pod_id) AS pod_id,
              min(slot) AS slot_position,
              max(pod_seconds) AS pod_available_seconds
            FROM ctvk GROUP BY key
        """)

        backend.execute("""
            CREATE OR REPLACE TEMP VIEW stg_bids AS SELECT
              coalesce(bid_id, key || ':' || ssp || ':' || CAST(row_number() OVER (
                PARTITION BY key, ssp ORDER BY cpm, seat, status) AS VARCHAR)) AS bid_id,
              key AS auction_id,
              ssp AS ssp_name,
              coalesce(seat, 'unknown') AS dsp_seat_id,
              status AS bid_status,
              coalesce(cpm, 0.0) AS raw_bid_cpm,
              coalesce(is_gross, FALSE) AS is_gross_bid,
              net_resolved AS net_bid_cpm,
              latency AS response_latency_ms,
              duration AS creative_duration_sec,
              adomain AS advertiser_domain
            FROM ctvb
        """)

        stitched_default = "TRUE" if "stitched" in absent else "FALSE"
        backend.execute(f"""
            CREATE OR REPLACE TEMP VIEW stg_impressions AS
            WITH w AS (
              SELECT key, ssp, cpm, net_resolved, is_gross, stitched,
                     row_number() OVER (PARTITION BY key ORDER BY cpm DESC NULLS LAST,
                                        bid_id) AS rn
              FROM ctvb WHERE status = 'VALID_WIN'
            ), s AS (
              SELECT key, bool_or(stitched) AS stitched_any, max(clearing) AS clearing
              FROM ctvk GROUP BY key
            ), d AS (
              SELECT a.key, w.ssp, w.cpm, w.net_resolved, w.is_gross,
                     w.key IS NOT NULL AS has_winner,
                     coalesce(w.stitched, s.stitched_any, {stitched_default}) AS stitched,
                     s.clearing
              FROM (SELECT DISTINCT key FROM ctvk) a
              LEFT JOIN (SELECT * FROM w WHERE rn = 1) w ON w.key = a.key
              LEFT JOIN s ON s.key = a.key
            )
            SELECT
              key AS auction_id,
              CASE WHEN has_winner THEN ssp ELSE '{UNFILLED_SSP}' END AS winning_ssp,
              CASE
                WHEN NOT has_winner THEN 0.0
                WHEN clearing IS NOT NULL THEN clearing
                WHEN stitched THEN coalesce(net_resolved, cpm, 0.0)
                ELSE 0.0
              END AS net_clearing_cpm,
              has_winner AND stitched AS is_rendered,
              CAST(NULL AS DOUBLE) AS gam_line_item_cpm,
              has_winner AND stitched AND clearing IS NULL AND net_resolved IS NULL
                AND coalesce(is_gross, FALSE) AS is_gross_clearing
            FROM d
        """)

        backend.execute("""
            CREATE OR REPLACE TEMP VIEW stg_bid_requests AS
            SELECT DISTINCT key AS auction_id, ssp AS ssp_name FROM ctvk WHERE ssp IS NOT NULL
        """)

        counts: dict[str, int] = {}
        for spec in (AUCTIONS, BIDS, IMPRESSIONS, BID_REQUESTS):
            res = materialize(backend, spec, f"stg_{spec.name}", source_label="ctv_log")
            counts[spec.name] = res.row_count
            warnings.extend(res.warnings)
        return IngestionResult(
            adapter=self.name,
            tables=tuple(counts),
            row_counts=counts,
            warnings=tuple(warnings),
        )

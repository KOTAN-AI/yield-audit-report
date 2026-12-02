"""Build tiny canonical datasets directly in DuckDB for ground-truth analytics tests."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from kotan_audit.analytics._base import AnalysisContext
from kotan_audit.analytics.config import AnalysisConfig
from kotan_audit.analytics.prepare import prepare
from kotan_audit.backends import DuckDBExecutionBackend
from kotan_audit.ingestion import load_reference_data
from kotan_audit.schema import AUCTIONS, BID_REQUESTS, BIDS, IMPRESSIONS, FxRates, TableSpec

T0 = dt.datetime(2026, 9, 1, 10, 0)

AUCTION_DEFAULTS: dict[str, Any] = {
    "timestamp_utc": T0,
    "inventory_type": "OPEN_WEB",
    "property_id": "site.example",
    "placement_id": "p1",
    "device_type": "desktop",
    "geo_country": "US",
    "floor_price_cpm": 2.0,
    "floor_currency": "USD",
    "floor_rule_id": "r1",
    "deal_type": "OPEN",
}
BID_DEFAULTS: dict[str, Any] = {
    "ssp_name": "ssp_a",
    "dsp_seat_id": "seat1",
    "is_gross_bid": False,
    "response_latency_ms": 100,
}
IMPRESSION_DEFAULTS: dict[str, Any] = {
    "winning_ssp": "unfilled",
    "net_clearing_cpm": 0.0,
    "is_rendered": False,
    "is_gross_clearing": False,
}


def _create(
    db: DuckDBExecutionBackend,
    spec: TableSpec,
    rows: list[dict[str, Any]],
    defaults: dict[str, Any],
) -> None:
    cols = ", ".join(f"{c.name} {c.sql_type}" for c in spec.columns)
    db.execute(f"CREATE OR REPLACE TABLE {spec.name} ({cols})")
    if not rows:
        return
    names = spec.column_names
    unknown = {k for r in rows for k in r} - set(names)
    assert not unknown, unknown
    values = [tuple({**defaults, **r}.get(n) for n in names) for r in rows]
    placeholders = ", ".join("?" for _ in names)
    db.connection.executemany(f"INSERT INTO {spec.name} VALUES ({placeholders})", values)


def build(
    tmp_path: Path,
    *,
    auctions: list[dict[str, Any]],
    bids: list[dict[str, Any]] | None = None,
    impressions: list[dict[str, Any]] | None = None,
    requests: list[dict[str, Any]] | None = None,
    fees: str | None = None,
    reported: str | None = None,
    fx: dict[str, float] | None = None,
) -> DuckDBExecutionBackend:
    """Create canonical + reference tables. ``fees``/``reported`` are CSV bodies."""
    db = DuckDBExecutionBackend(threads=1)
    _create(db, AUCTIONS, auctions, AUCTION_DEFAULTS)
    _create(db, BIDS, bids or [], BID_DEFAULTS)
    _create(db, IMPRESSIONS, impressions or [], IMPRESSION_DEFAULTS)
    if requests is not None:
        _create(db, BID_REQUESTS, requests, {})
    fee_path = rev_path = None
    if fees is not None:
        fee_path = tmp_path / "fees.csv"
        fee_path.write_text(fees.strip() + "\n")
    if reported is not None:
        rev_path = tmp_path / "reported.csv"
        rev_path.write_text(reported.strip() + "\n")
    load_reference_data(
        db,
        ssp_fees=str(fee_path) if fee_path else None,
        reported_revenue=str(rev_path) if rev_path else None,
        fx_rates=FxRates(rates=fx or {}),
    )
    return db


def prepared(db: DuckDBExecutionBackend, **config: Any) -> AnalysisContext:
    ctx = AnalysisContext(backend=db, config=AnalysisConfig(**config))
    prepare(ctx)
    return ctx


def auction(auction_id: str, **kw: Any) -> dict[str, Any]:
    return {"auction_id": auction_id, **kw}


def bid(bid_id: str, auction_id: str, status: str, cpm: float, **kw: Any) -> dict[str, Any]:
    return {
        "bid_id": bid_id,
        "auction_id": auction_id,
        "bid_status": status,
        "raw_bid_cpm": cpm,
        **kw,
    }


def win_imp(auction_id: str, ssp: str, cpm: float, **kw: Any) -> dict[str, Any]:
    return {
        "auction_id": auction_id,
        "winning_ssp": ssp,
        "net_clearing_cpm": cpm,
        "is_rendered": True,
        **kw,
    }


def unfilled(auction_id: str) -> dict[str, Any]:
    return {"auction_id": auction_id}

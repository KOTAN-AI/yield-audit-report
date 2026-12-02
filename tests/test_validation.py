from __future__ import annotations

from collections.abc import Iterator

import pytest

from kotan_audit.backends import DuckDBExecutionBackend
from kotan_audit.ingestion import load_reference_data
from kotan_audit.validation import Severity, validate_canonical


@pytest.fixture
def db() -> Iterator[DuckDBExecutionBackend]:
    with DuckDBExecutionBackend(threads=1) as backend:
        backend.execute("""
            CREATE TABLE auctions AS SELECT * FROM (VALUES
              ('a1', TIMESTAMP '2026-09-01 10:00', 'OPEN_WEB', 'p', 'pl', 'desktop', 'US',
               2.0, 'USD', 'r1', 'OPEN', NULL, NULL, NULL, NULL),
              ('a1', TIMESTAMP '2026-09-01 10:00', 'OPEN_WEB', 'p', 'pl', 'desktop', 'US',
               NULL, 'EUR', 'r1', 'OPEN', NULL, NULL, NULL, NULL),
              ('c1', TIMESTAMP '2026-09-01 10:00', 'CTV_POD', 'p', 'pl', 'ctv', 'US',
               -1.0, 'USD', 'r1', 'SPONSORSHIP', NULL, NULL, NULL, NULL),
              ('x1', NULL, 'OPEN_WEB', 'p', 'pl', 'desktop', 'US',
               1.0, 'USD', 'r1', 'OPEN', NULL, NULL, NULL, NULL)
            ) t(auction_id, timestamp_utc, inventory_type, property_id, placement_id,
                device_type, geo_country, floor_price_cpm, floor_currency, floor_rule_id,
                deal_type, deal_id, pod_id, slot_position, pod_available_seconds)
        """)
        backend.execute("""
            CREATE TABLE bids AS SELECT * FROM (VALUES
              ('b1', 'a1', 'magnite', 's', 'VALID_WIN', 3.0, FALSE, 3.0, 100, NULL, NULL),
              ('b2', 'a1', 'sovrn', 's', 'VALID_WIN', 2.5, FALSE, 2.5, -5, NULL, NULL),
              ('b2', 'zz', 'magnite', 's', 'BOGUS', 1.0, FALSE, 1.0, 100, NULL, NULL),
              ('b3', 'c1', 'magnite', 's', 'VALID_LOSS', 9.0, FALSE, 9.0, 100, NULL, NULL)
            ) t(bid_id, auction_id, ssp_name, dsp_seat_id, bid_status, raw_bid_cpm,
                is_gross_bid, net_bid_cpm, response_latency_ms, creative_duration_sec,
                advertiser_domain)
        """)
        backend.execute("""
            CREATE TABLE impressions AS SELECT * FROM (VALUES
              ('a1', 'magnite', 3.0, TRUE, NULL, FALSE),
              ('orphan', 'magnite', 1.0, TRUE, NULL, FALSE)
            ) t(auction_id, winning_ssp, net_clearing_cpm, is_rendered, gam_line_item_cpm,
                is_gross_clearing)
        """)
        yield backend


def test_validation_flags_each_problem(db: DuckDBExecutionBackend) -> None:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        fees = Path(tmp) / "fees.csv"
        fees.write_text("ssp_name,rev_share_pct,reports_gross\nmagnite,0.15,true\n")
        load_reference_data(db, ssp_fees=str(fees))
        report = validate_canonical(db)

    codes = {i.code: i for i in report.issues}
    assert not report.ok
    assert codes["duplicate_auction_id"].count == 1
    assert codes["duplicate_auction_id"].severity is Severity.ERROR
    assert codes["null_required"].table == "auctions"
    assert (
        "BOGUS" in codes["invalid_enum"].message or "SPONSORSHIP" in codes["invalid_enum"].message
    )
    assert {i.table for i in report.issues if i.code == "invalid_enum"} == {"auctions", "bids"}
    assert codes["duplicate_bid_id"].count == 1
    assert codes["orphan_bids"].count == 1
    assert codes["orphan_impressions"].count == 1
    assert codes["auctions_without_impression"].count == 2
    assert codes["multiple_winners"].count == 1
    assert codes["negative_latency"].count == 1
    assert codes["null_floor"].severity is Severity.INFO
    assert codes["ctv_missing_pod_fields"].count == 1
    assert "negative_value" in codes
    assert "'EUR'" in codes["missing_fx_rate"].message
    assert "'sovrn'" in codes["ssp_missing_fees"].message
    assert codes["no_bid_requests"].severity is Severity.INFO


def test_validation_missing_tables() -> None:
    with DuckDBExecutionBackend() as db:
        report = validate_canonical(db)
    assert {i.code for i in report.errors} == {"missing_table"}
    assert len(report.errors) == 3

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path

import pytest

from kotan_audit.backends import DuckDBExecutionBackend
from kotan_audit.context import ExecutionContext
from kotan_audit.errors import ConfigurationError, IngestionError
from kotan_audit.ingestion import (
    CanonicalAdapter,
    CTVLogAdapter,
    PrebidGAMAdapter,
    ingest,
    load_reference_data,
)
from kotan_audit.inputs import AuditInputs
from kotan_audit.ports import IngestionAdapter
from kotan_audit.schema import FxRates

CTX = ExecutionContext()


@pytest.fixture
def db() -> Iterator[DuckDBExecutionBackend]:
    with DuckDBExecutionBackend(threads=1) as backend:
        yield backend


def _write(path: Path, text: str) -> str:
    path.write_text(text.strip() + "\n")
    return str(path)


def test_adapters_satisfy_protocol() -> None:
    for adapter in (CanonicalAdapter(), PrebidGAMAdapter(), CTVLogAdapter()):
        assert isinstance(adapter, IngestionAdapter)


# ---------------------------------------------------------------------------
# Canonical adapter
# ---------------------------------------------------------------------------
def test_canonical_aliases_casts_and_defaults(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    auctions = _write(
        tmp_path / "auctions.csv",
        """
AUCTION_ID,timestamp,inventory_type,app_bundle,ad_unit,device,country,floor_price_cpm
a1,2026-09-01T10:00:00Z,open web,site.example,top,desktop,US,2.5
a2,1788256800000,CTV-POD,app.example,mid,ctv,US,
""",
    )
    bids = _write(
        tmp_path / "bids.jsonl",
        """
{"bid_id": "b1", "auction_id": "a1", "bidder": " Magnite ", "buyer_id": "s1", "bid_status": "valid_win", "raw_bid_cpm": "3.0", "is_gross": "yes", "latency_ms": 120.4}
{"bid_id": "b2", "auction_id": "a1", "bidder": "Index", "buyer_id": "s2", "bid_status": "REJECTED_FLOOR", "raw_bid_cpm": "oops", "is_gross": "0", "latency_ms": 90}
""",
    )
    impressions = _write(
        tmp_path / "impressions.csv",
        """
auction_id,winning_ssp,clearing_cpm,is_stitched
a1,MAGNITE,3.0,true
a2,unfilled,0,false
""",
    )
    result = CanonicalAdapter().ingest(
        {"auctions": auctions, "bids": bids, "impressions": impressions}, db, CTX
    )
    assert result.row_counts == {"auctions": 2, "bids": 2, "impressions": 2}
    rows = db.fetch_all("SELECT * FROM auctions ORDER BY auction_id")
    assert rows[0]["inventory_type"] == "OPEN_WEB"
    assert rows[0]["timestamp_utc"] == dt.datetime(2026, 9, 1, 10, 0)
    assert rows[0]["property_id"] == "site.example"
    assert rows[0]["deal_type"] == "OPEN"  # defaulted
    assert rows[0]["floor_currency"] == "USD"
    assert rows[1]["inventory_type"] == "CTV_POD"
    assert rows[1]["timestamp_utc"] == dt.datetime(2026, 9, 1, 10, 0)  # epoch ms
    assert rows[1]["floor_price_cpm"] is None
    bids_rows = db.fetch_all("SELECT * FROM bids ORDER BY bid_id")
    assert bids_rows[0]["ssp_name"] == "magnite"
    assert bids_rows[0]["bid_status"] == "VALID_WIN"
    assert bids_rows[0]["is_gross_bid"] is True
    assert bids_rows[0]["response_latency_ms"] == 120
    assert bids_rows[1]["raw_bid_cpm"] is None
    assert bids_rows[1]["is_gross_bid"] is False
    imps = db.fetch_all("SELECT * FROM impressions ORDER BY auction_id")
    assert imps[0]["winning_ssp"] == "magnite"
    assert imps[0]["is_rendered"] is True
    assert imps[0]["is_gross_clearing"] is False
    joined = " ".join(result.warnings)
    assert "'deal_type' not provided" in joined
    assert "1 value(s) in 'raw_bid_cpm' could not be parsed" in joined


def test_canonical_missing_required_column(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    auctions = _write(tmp_path / "auctions.csv", "auction_id,timestamp_utc\na1,2026-09-01")
    bids = _write(tmp_path / "bids.csv", "bid_id\nb1")
    imps = _write(tmp_path / "impressions.csv", "auction_id\na1")
    with pytest.raises(IngestionError, match=r"missing required column\(s\) inventory_type"):
        CanonicalAdapter().ingest(
            {"auctions": auctions, "bids": bids, "impressions": imps}, db, CTX
        )


def test_canonical_role_checks(db: DuckDBExecutionBackend) -> None:
    with pytest.raises(IngestionError, match="missing input"):
        CanonicalAdapter().ingest({"auctions": "a.csv"}, db, CTX)
    with pytest.raises(IngestionError, match="unsupported input"):
        CanonicalAdapter().ingest(
            {"auctions": "a", "bids": "b", "impressions": "i", "prebid": "p"}, db, CTX
        )


def test_source_resolution_errors(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    for path, msg in (
        (str(tmp_path / "nope.csv"), "file not found"),
        (str(tmp_path / "*.parquet"), "no files match"),
        (str(empty), "contains no files"),
    ):
        with pytest.raises(IngestionError, match=msg):
            CanonicalAdapter().ingest(
                {"auctions": path, "bids": path, "impressions": path}, db, CTX
            )


# ---------------------------------------------------------------------------
# Prebid + GAM adapter
# ---------------------------------------------------------------------------
PREBID_HEADER = (
    "eventType,auctionId,timestamp,adUnitCode,domain,deviceType,country,floorValue,"
    "floorRule,dealType,dealId,bidder,bidId,cpm,netRevenue,buyerId,advertiserDomain,"
    "timeToRespond,rejectionReason"
)
T0 = 1788256800000  # 2026-09-01 10:00:00 UTC
PREBID_ROWS = f"""
auctionInit,A,{T0},top,site.example,mobile,US,2.0,r1,OPEN,,,,,,,,,
bidRequested,A,{T0},top,site.example,mobile,US,2.0,r1,OPEN,,magnite,,,,,,,
bidRequested,A,{T0},top,site.example,mobile,US,2.0,r1,OPEN,,index,,,,,,,
bidRequested,A,{T0},top,site.example,mobile,US,2.0,r1,OPEN,,openx,,,,,,,
bidResponse,A,{T0 + 150},top,site.example,mobile,US,2.0,r1,OPEN,,magnite,b1,2.4,false,seat1,x.example,150,
bidResponse,A,{T0 + 160},top,site.example,mobile,US,2.0,r1,OPEN,,index,b2,3.1,true,seat2,y.example,160,
bidRejected,A,{T0 + 170},top,site.example,mobile,US,2.0,r1,OPEN,,openx,b3,1.5,true,seat3,z.example,170,Bid does not meet price floor
setTargeting,A,{T0 + 1000},top,site.example,mobile,US,2.0,r1,OPEN,,index,b2,3.1,true,,,,
auctionInit,B,{T0 + 5000},side,site.example,desktop,GB,1.0,r2,OPEN,,,,,,,,,
bidRequested,B,{T0 + 5000},side,site.example,desktop,GB,1.0,r2,OPEN,,magnite,,,,,,,
bidResponse,B,{T0 + 5200},side,site.example,desktop,GB,1.0,r2,OPEN,,magnite,b4,1.8,false,seat1,x.example,200,
bidTimeout,B,{T0 + 6000},side,site.example,desktop,GB,1.0,r2,OPEN,,index,b5,,true,,,1000,
auctionInit,C,{T0 + 9000},side,site.example,desktop,US,1.0,r2,PMP,deal-9,,,,,,,,
bidRejected,C,{T0 + 9100},side,site.example,desktop,US,1.0,r2,PMP,deal-9,magnite,b6,0.9,true,seat4,w.example,100,weird reason
auctionInit,D,{T0 + 12000},top,site.example,mobile,US,2.0,r1,DIRECT,,,,,,,,,
"""
GAM_CSV = """
Time,CustomTargeting,LineItemId,Product,EstimatedBackfillRevenue,Rate
2026-09-01-10:00:01,hb_auction_id=A;hb_bidder=index;hb_pb=3.10;hb_adid=b2,li1,Ad Server,0,
2026-09-01-10:00:10,hb_auction_id=C,li-adx,Ad Exchange,0.0007,
2026-09-01-10:00:12,hb_auction_id=D,li-direct,Ad Server,0,12.5
2026-09-01-10:00:13,hb_auction_id=ZZZ,li-adx,Ad Exchange,0.0002,
"""


def _prebid_fixture(tmp_path: Path) -> dict[str, str]:
    return {
        "prebid": _write(tmp_path / "prebid.csv", PREBID_HEADER + PREBID_ROWS),
        "gam": _write(tmp_path / "gam.csv", GAM_CSV),
    }


def test_prebid_gam_mapping(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    result = PrebidGAMAdapter().ingest(_prebid_fixture(tmp_path), db, CTX)
    assert result.row_counts == {"auctions": 4, "bids": 6, "impressions": 4, "bid_requests": 4}

    auctions = {r["auction_id"]: r for r in db.fetch_all("SELECT * FROM auctions")}
    assert auctions["A"]["timestamp_utc"] == dt.datetime(2026, 9, 1, 10, 0)
    assert auctions["A"]["floor_price_cpm"] == 2.0
    assert auctions["C"]["deal_type"] == "PMP"
    assert auctions["C"]["deal_id"] == "deal-9"
    assert auctions["D"]["deal_type"] == "DIRECT"

    bids = {r["bid_id"]: r for r in db.fetch_all("SELECT * FROM bids")}
    assert bids["b2"]["bid_status"] == "VALID_WIN"  # from setTargeting
    assert bids["b1"]["bid_status"] == "VALID_LOSS"
    assert bids["b1"]["is_gross_bid"] is True
    assert bids["b1"]["net_bid_cpm"] is None
    assert bids["b2"]["net_bid_cpm"] == 3.1
    assert bids["b3"]["bid_status"] == "REJECTED_FLOOR"
    assert bids["b4"]["bid_status"] == "VALID_WIN"  # highest response, no setTargeting
    assert bids["b5"]["bid_status"] == "TIMEOUT"
    assert bids["b5"]["raw_bid_cpm"] == 0.0
    assert bids["b5"]["dsp_seat_id"] == "unknown"
    assert bids["b6"]["bid_status"] == "REJECTED_CREATIVE"

    imps = {r["auction_id"]: r for r in db.fetch_all("SELECT * FROM impressions")}
    assert imps["A"] == {
        "auction_id": "A", "winning_ssp": "index", "net_clearing_cpm": 3.1,
        "is_rendered": True, "gam_line_item_cpm": 3.1, "is_gross_clearing": False,
    }  # fmt: skip
    # B: Prebid winner (magnite) with no GAM impression = post-auction loss.
    assert imps["B"]["winning_ssp"] == "magnite"
    assert imps["B"]["is_rendered"] is False
    assert imps["B"]["net_clearing_cpm"] == 0.0
    assert imps["C"]["winning_ssp"] == "google_adx"
    assert imps["C"]["net_clearing_cpm"] == pytest.approx(0.7)
    assert imps["D"]["winning_ssp"] == "direct"
    assert imps["D"]["net_clearing_cpm"] == 12.5

    warnings = " ".join(result.warnings)
    assert "1 impression(s) reference auctions absent" in warnings
    assert "1 rejection(s) had an unrecognized reason" in warnings


def test_prebid_composite_key(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    prebid = _write(
        tmp_path / "pb.csv",
        f"""
eventType,auctionId,timestamp,adUnitCode,bidder,bidId,cpm
auctionInit,A,{T0},top,,,
auctionInit,A,{T0},side,,,
bidResponse,A,{T0},top,magnite,b1,2
bidResponse,A,{T0},side,index,b2,1
""",
    )
    gam = _write(
        tmp_path / "gam.csv",
        """
CustomTargeting
hb_auction_id=A;hb_adunit=side;hb_bidder=index;hb_pb=1.00
""",
    )
    result = PrebidGAMAdapter().ingest({"prebid": prebid, "gam": gam}, db, CTX)
    imps = {r["auction_id"]: r for r in db.fetch_all("SELECT * FROM impressions")}
    assert set(imps) == {"A::top", "A::side"}
    assert imps["A::side"]["is_rendered"] is True
    assert imps["A::top"]["is_rendered"] is False
    assert any("auctionId::adUnitCode" in w for w in result.warnings)
    assert any("no bidRequested events" in w for w in result.warnings)


def test_gam_requires_join_key(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    prebid = _write(
        tmp_path / "pb.csv",
        f"eventType,auctionId,timestamp,adUnitCode,bidder\nauctionInit,A,{T0},top,",
    )
    gam = _write(tmp_path / "gam.csv", "LineItemId\nli1")
    with pytest.raises(IngestionError, match="hb_auction_id"):
        PrebidGAMAdapter().ingest({"prebid": prebid, "gam": gam}, db, CTX)


# ---------------------------------------------------------------------------
# CTV adapter
# ---------------------------------------------------------------------------
CTV_CSV = """
request_id,timestamp,channel,supply_tag_id,country,pod_id,pod_position,pod_duration,floor_cpm,bid_id,demand_partner,buyer_seat,bid_cpm,is_gross,outcome,creative_duration,adomain,latency_ms,is_stitched,clearing_cpm
R1,2026-09-01T20:00:00Z,fast.example,midroll,US,P1,1,60,20,b1,magnite,s1,22,false,won,30,a.example,300,true,22
R1,2026-09-01T20:00:00Z,fast.example,midroll,US,P1,1,60,20,b2,freewheel,s2,18,false,below_floor,30,b.example,310,true,22
R1,2026-09-01T20:00:00Z,fast.example,midroll,US,P1,1,60,20,,index,,,,no_bid,,,,true,22
R1,2026-09-01T20:00:30Z,fast.example,midroll,US,P1,2,60,20,b3,magnite,s1,40,true,won,60,c.example,280,false,0
R1,2026-09-01T20:00:30Z,fast.example,midroll,US,P1,2,60,20,b4,freewheel,s3,25,false,competitive separation,30,a.example,250,false,0
R1,2026-09-01T20:00:30Z,fast.example,midroll,US,P1,2,60,20,b5,index,,,false,timeout,,,1000,false,0
"""


def test_ctv_mapping(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    log = _write(tmp_path / "ctv.csv", CTV_CSV)
    result = CTVLogAdapter().ingest({"ctv_log": log}, db, CTX)
    assert result.row_counts == {"auctions": 2, "bids": 5, "impressions": 2, "bid_requests": 6}
    assert any("request_id#slot_position" in w for w in result.warnings)

    auctions = {r["auction_id"]: r for r in db.fetch_all("SELECT * FROM auctions")}
    assert set(auctions) == {"R1#1", "R1#2"}
    a1 = auctions["R1#1"]
    assert a1["inventory_type"] == "CTV_POD"
    assert a1["device_type"] == "ctv"
    assert (a1["pod_id"], a1["slot_position"], a1["pod_available_seconds"]) == ("P1", 1, 60)

    bids = {r["bid_id"]: r for r in db.fetch_all("SELECT * FROM bids")}
    assert bids["b1"]["bid_status"] == "VALID_WIN"
    assert bids["b2"]["bid_status"] == "REJECTED_FLOOR"
    assert bids["b4"]["bid_status"] == "REJECTED_DEDUP"
    assert bids["b5"]["bid_status"] == "TIMEOUT"
    assert bids["b3"]["net_bid_cpm"] is None
    assert bids["b3"]["is_gross_bid"] is True
    assert bids["b1"]["creative_duration_sec"] == 30

    imps = {r["auction_id"]: r for r in db.fetch_all("SELECT * FROM impressions")}
    assert imps["R1#1"]["winning_ssp"] == "magnite"
    assert imps["R1#1"]["is_rendered"] is True
    assert imps["R1#1"]["net_clearing_cpm"] == 22.0
    assert imps["R1#2"]["winning_ssp"] == "magnite"  # won but the stitch failed
    assert imps["R1#2"]["is_rendered"] is False
    assert imps["R1#2"]["net_clearing_cpm"] == 0.0


def test_ctv_missing_required(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    log = _write(tmp_path / "ctv.csv", "request_id,timestamp\nR1,2026-09-01")
    with pytest.raises(IngestionError, match="pod_id"):
        CTVLogAdapter().ingest({"ctv_log": log}, db, CTX)


# ---------------------------------------------------------------------------
# Reference data and the ingest() entry point
# ---------------------------------------------------------------------------
def test_reference_data(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    fees = _write(
        tmp_path / "fees.csv",
        """
ssp_name,rev_share_pct,reports_gross
Magnite,15,true
PubMatic,0.12,false
broken,abc,true
""",
    )
    revenue = _write(
        tmp_path / "rev.csv",
        """
date,reported_net_revenue_usd
2026-09-01,100.5
2026-09-01,0.5
2026-09-02,90
""",
    )
    res = load_reference_data(
        db, ssp_fees=fees, reported_revenue=revenue, fx_rates=FxRates(rates={"eur": 1.08})
    )
    assert db.fetch_all("SELECT * FROM ssp_fees ORDER BY 1") == [
        {"ssp_name": "magnite", "rev_share_pct": 0.15, "reports_gross": True},
        {"ssp_name": "pubmatic", "rev_share_pct": 0.12, "reports_gross": False},
    ]
    assert db.fetch_all("SELECT * FROM reported_revenue") == [
        {"date": dt.date(2026, 9, 1), "reported_net_revenue_usd": 101.0},
        {"date": dt.date(2026, 9, 2), "reported_net_revenue_usd": 90.0},
    ]
    assert res.fx_currencies == ("EUR", "USD")
    assert any("read as percentages" in w for w in res.warnings)
    assert any("out-of-range" in w for w in res.warnings)


def test_reference_data_absent(db: DuckDBExecutionBackend) -> None:
    res = load_reference_data(db)
    assert not res.has_ssp_fees
    assert not res.has_reported_revenue
    assert db.fetch_all("SELECT count(*) AS n FROM ssp_fees") == [{"n": 0}]
    assert len(res.warnings) == 2


def test_fx_rates_validation() -> None:
    with pytest.raises(ValueError, match="ISO"):
        FxRates(rates={"EURO": 1.1})
    with pytest.raises(ValueError, match="positive"):
        FxRates(rates={"EUR": 0})
    with pytest.raises(ValueError, match=r"USD rate must be 1\.0"):
        FxRates(rates={"USD": 2})


def test_ingest_entry_point(tmp_path: Path, db: DuckDBExecutionBackend) -> None:
    inputs = AuditInputs.model_validate({"adapter": "prebid-gam", **_prebid_fixture(tmp_path)})
    summary = ingest(inputs, db)
    assert summary.result.adapter == "prebid-gam"
    assert db.table_exists("ssp_fees")
    assert db.table_exists("fx_rates")
    assert any("No ssp_fees.csv" in w for w in summary.warnings)


def test_ingest_unknown_adapter(db: DuckDBExecutionBackend) -> None:
    with pytest.raises(ConfigurationError, match="unknown ingestion_adapter"):
        ingest(AuditInputs(adapter="nope"), db)

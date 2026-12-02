from __future__ import annotations

import csv
import datetime as dt
import hashlib
import math
from pathlib import Path
from typing import Any

import pytest

from kotan_audit.backends import DuckDBExecutionBackend
from kotan_audit.ingestion import ingest
from kotan_audit.synthetic import SyntheticConfig, generate_sample
from kotan_audit.validation import validate_inputs

SMALL = {"days": 4, "web_auctions_per_day": 150, "ctv_pods_per_day": 40}


def _digest(directory: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.iterdir())
        if p.name != "manifest.json"
    }


def test_generation_is_deterministic(tmp_path: Path) -> None:
    cfg = SyntheticConfig(file_format="csv", **SMALL)  # type: ignore[arg-type]
    generate_sample(tmp_path / "a", cfg)
    generate_sample(tmp_path / "b", cfg)
    generate_sample(tmp_path / "c", cfg.model_copy(update={"seed": 7}))
    assert _digest(tmp_path / "a") == _digest(tmp_path / "b")
    assert _digest(tmp_path / "a")["bids.csv"] != _digest(tmp_path / "c")["bids.csv"]


@pytest.mark.parametrize("fmt", ["parquet", "csv", "jsonl"])
def test_canonical_hybrid_is_valid_and_realistic(tmp_path: Path, fmt: str) -> None:
    ds = generate_sample(tmp_path, SyntheticConfig(file_format=fmt, **SMALL))  # type: ignore[arg-type]
    assert ds.adapter == "canonical"
    assert (tmp_path / "manifest.json").exists()
    report = validate_inputs(ds.to_inputs())
    assert report.ok, [i.message for i in report.errors]
    assert {i.code for i in report.warnings} <= {"ssp_missing_fees"}

    with DuckDBExecutionBackend() as db:
        ingest(ds.to_inputs(), db)
        statuses = {r["bid_status"] for r in db.fetch_all("SELECT DISTINCT bid_status FROM bids")}
        assert statuses == {
            "VALID_WIN", "VALID_LOSS", "REJECTED_FLOOR", "REJECTED_POD_DURATION",
            "REJECTED_DEDUP", "REJECTED_CREATIVE", "TIMEOUT",
        }  # fmt: skip
        facts = db.fetch_all("""
            SELECT
              count(*) FILTER (WHERE inventory_type = 'CTV_POD') AS ctv,
              count(*) FILTER (WHERE inventory_type = 'OPEN_WEB') AS web,
              count(*) FILTER (WHERE floor_price_cpm IS NULL) AS null_floors,
              count(DISTINCT deal_type) AS deal_types,
              count(*) FILTER (WHERE floor_rule_id LIKE '%-v2') AS raised_floor_auctions
            FROM auctions
        """)[0]
        assert facts["ctv"] > 0
        assert facts["web"] > 0
        assert facts["null_floors"] > 0
        assert facts["deal_types"] == 4
        assert facts["raised_floor_auctions"] > 0
        imps = db.fetch_all("""
            SELECT
              count(*) FILTER (WHERE winning_ssp = 'unfilled') AS unfilled,
              count(*) FILTER (WHERE winning_ssp = 'google_adx') AS adx,
              count(*) FILTER (WHERE winning_ssp NOT IN ('unfilled') AND NOT is_rendered)
                AS post_auction_loss,
              count(*) FILTER (WHERE is_gross_clearing) AS gross_clearing,
              count(*) FILTER (WHERE gam_line_item_cpm < net_clearing_cpm - 0.40)
                AS coarse_truncation
            FROM impressions
        """)[0]
        assert all(v > 0 for v in imps.values()), imps
        seats_multi_ssp = db.fetch_all("""
            SELECT count(*) AS n FROM (
              SELECT dsp_seat_id FROM bids WHERE bid_status = 'VALID_WIN'
              GROUP BY 1 HAVING count(DISTINCT ssp_name) > 1)
        """)[0]["n"]
        assert seats_multi_ssp >= 3
        assert db.fetch_all("SELECT count(*) AS n FROM bids WHERE is_gross_bid")[0]["n"] > 0


def test_gap_days_and_reported_revenue(tmp_path: Path) -> None:
    cfg = SyntheticConfig(inventory="open-web", gap_days=(1,), **SMALL)  # type: ignore[arg-type]
    ds = generate_sample(tmp_path, cfg)
    with open(ds.reported_revenue, newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["date"] for r in rows] == [
        (cfg.start_date + dt.timedelta(days=i)).isoformat() for i in range(cfg.days)
    ]
    assert all(float(r["reported_net_revenue_usd"]) > 0 for r in rows)
    with DuckDBExecutionBackend() as db:
        ingest(ds.to_inputs(), db)
        days = db.fetch_all(
            "SELECT DISTINCT CAST(timestamp_utc AS DATE) AS d FROM auctions ORDER BY 1"
        )
    assert cfg.start_date + dt.timedelta(days=1) not in [r["d"] for r in days]
    fees = Path(ds.ssp_fees).read_text()
    assert "sovrn" not in fees
    assert "freewheel" not in fees
    assert "magnite" in fees


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"inventory": "hybrid", "layout": "native"}, "native layout"),
        ({"gap_days": (30,)}, "gap_days"),
        ({"days": 0}, "greater than or equal"),
    ],
)
def test_config_validation(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        SyntheticConfig(**kwargs)


# ---------------------------------------------------------------------------
# Native layouts must normalize to exactly the canonical layout.
# ---------------------------------------------------------------------------
_ORDER = {
    "auctions": "auction_id",
    "bids": "bid_id",
    "impressions": "auction_id",
    "bid_requests": "auction_id, ssp_name",
}


def _tables(path_inputs: Any) -> dict[str, list[dict[str, Any]]]:
    with DuckDBExecutionBackend() as db:
        ingest(path_inputs, db)
        return {t: db.fetch_all(f"SELECT * FROM {t} ORDER BY {o}") for t, o in _ORDER.items()}


def _assert_rows_equal(table: str, left: list[dict[str, Any]], right: list[dict[str, Any]]) -> None:
    assert len(left) == len(right), table
    for a, b in zip(left, right, strict=True):
        assert a.keys() == b.keys()
        for key in a:
            x, y = a[key], b[key]
            if isinstance(x, float) and isinstance(y, float):
                assert math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-9), (table, key, a, b)
            else:
                assert x == y, (table, key, a, b)


@pytest.mark.parametrize("inventory", ["open-web", "ctv"])
def test_native_roundtrip_matches_canonical(tmp_path: Path, inventory: str) -> None:
    base = SyntheticConfig(inventory=inventory, **SMALL)  # type: ignore[arg-type]
    canonical = generate_sample(tmp_path / "canonical", base)
    native = generate_sample(tmp_path / "native", base.model_copy(update={"layout": "native"}))
    assert native.adapter == ("prebid-gam" if inventory == "open-web" else "ctv")

    expected = _tables(canonical.to_inputs())
    actual = _tables(native.to_inputs())
    for table in _ORDER:
        _assert_rows_equal(table, expected[table], actual[table])

    report = validate_inputs(native.to_inputs())
    assert report.ok, [i.message for i in report.errors]

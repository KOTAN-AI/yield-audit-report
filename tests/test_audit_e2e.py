from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pytest

from kotan_audit import (
    AnalysisConfig,
    AuditInputs,
    ExecutionContext,
    IngestionError,
    SyntheticConfig,
    generate_sample,
    run_audit,
)

SMALL = {"days": 6, "web_auctions_per_day": 250, "ctv_pods_per_day": 60}
CFG = AnalysisConfig(
    report_date=dt.date(2026, 10, 1), min_counterfactual_wins=2, min_segment_requests=10
)
EMOJI = re.compile("[\U0001f000-\U0001faff☀-➿⬀-⯿️]")


def test_hybrid_audit_populates_every_section(tmp_path: Path) -> None:
    ds = generate_sample(tmp_path, SyntheticConfig(**SMALL))  # type: ignore[arg-type]
    ctx = ExecutionContext(tenant_id="acme", actor_id="test")
    r = run_audit(ds.to_inputs(), config=CFG, context=ctx)

    assert r.metadata.tenant_id == "acme"
    assert r.metadata.trace_id == ctx.trace_id
    assert r.metadata.log_period_days == 6
    assert set(r.metadata.inventory_types) == {"OPEN_WEB", "CTV_POD"}
    assert r.metadata.ad_pods > 0
    assert r.metadata.programmatic_revenue_usd > 0
    assert r.headline.measured_usd > 0
    assert r.headline.range_low_usd <= r.headline.range_high_usd
    assert r.measured_leakage.rows
    assert len(r.bid_landscape.tables) == CFG.landscape_segments
    assert r.bid_shading.total_shaded_wins > 0
    assert {h.ssp for h in r.bidder_health.rows} >= {"magnite", "openx", "freewheel"}
    assert r.bidder_health.arbitrage
    assert r.pod_efficiency is not None
    assert r.pod_efficiency.rows[-1].position == "Total / Pod Average"
    assert r.floor_pacing.rows
    assert r.opportunities.rows
    assert r.data_quality.days_covered == 6
    assert r.data_quality.reported_net_revenue_usd is not None
    assert abs(r.data_quality.revenue_variance_pct or 0) < 5
    assert r.data_quality.truncation.truncated_impressions > 0
    assert r.data_quality.floor_change_count > 0
    assert r.methodology.assumptions
    assert r.pilot is not None
    assert "pod hour" in r.pilot.primary_success_metric
    assert any("sovrn" in w for w in r.warnings)
    assert not EMOJI.search(r.model_dump_json())


def test_report_is_deterministic(tmp_path: Path) -> None:
    ds = generate_sample(tmp_path, SyntheticConfig(**SMALL))  # type: ignore[arg-type]
    ctx = ExecutionContext()
    first = run_audit(ds.to_inputs(), config=CFG, context=ctx).model_dump_json()
    second = run_audit(ds.to_inputs(), config=CFG, context=ctx).model_dump_json()
    assert first == second


def test_open_web_native_audit_has_no_pod_section(tmp_path: Path) -> None:
    ds = generate_sample(
        tmp_path,
        SyntheticConfig(inventory="open-web", layout="native", **SMALL),  # type: ignore[arg-type]
    )
    r = run_audit(ds.to_inputs(), config=CFG)
    assert r.metadata.adapter == "prebid-gam"
    assert r.pod_efficiency is None
    assert r.metadata.pricing_normalization.startswith("Not applicable")
    assert "pod hour" not in (r.pilot.primary_success_metric if r.pilot else "")
    assert any(o.leak_type == "SSP timeouts" for o in r.opportunities.rows)


def test_ctv_native_audit(tmp_path: Path) -> None:
    ds = generate_sample(
        tmp_path,
        SyntheticConfig(inventory="ctv", layout="native", **SMALL),  # type: ignore[arg-type]
    )
    r = run_audit(ds.to_inputs(), config=CFG)
    assert r.pod_efficiency is not None
    assert all(row.floor_basis == "eCPM30" for row in r.measured_leakage.rows)
    assert r.data_quality.nonprice_breakdown["REJECTED_DEDUP"] > 0


def test_empty_inputs_fail_fast(tmp_path: Path) -> None:
    for name, header in (
        (
            "auctions.csv",
            "auction_id,timestamp_utc,inventory_type,property_id,placement_id,"
            "device_type,geo_country,floor_price_cpm",
        ),
        ("bids.csv", "bid_id,auction_id,ssp_name,dsp_seat_id,bid_status,raw_bid_cpm"),
        ("impressions.csv", "auction_id,winning_ssp,net_clearing_cpm,is_rendered"),
    ):
        (tmp_path / name).write_text(header + "\n")
    inputs = AuditInputs(
        auctions=str(tmp_path / "auctions.csv"),
        bids=str(tmp_path / "bids.csv"),
        impressions=str(tmp_path / "impressions.csv"),
    )
    with pytest.raises(IngestionError, match="contains no rows"):
        run_audit(inputs)

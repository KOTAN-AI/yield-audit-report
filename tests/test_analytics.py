"""Ground-truth tests: each expected value is computed by hand in the comments."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pytest

from _builders import T0, auction, bid, build, prepared, unfilled, win_imp
from kotan_audit.analytics import AnalysisConfig, analyze
from kotan_audit.analytics.health import bidder_health
from kotan_audit.analytics.leakage import bid_landscape, bid_shading, measured_leakage
from kotan_audit.analytics.pacing import floor_pacing
from kotan_audit.analytics.pods import pod_efficiency
from kotan_audit.analytics.quality import data_quality

EMOJI = re.compile("[\U0001f000-\U0001faff☀-➿⬀-⯿️]")


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------
def test_gross_to_net_fx_and_ecpm30(tmp_path: Path) -> None:
    db = build(
        tmp_path,
        auctions=[
            auction("A", floor_price_cpm=2.0, floor_currency="EUR"),
            auction("C", inventory_type="CTV_POD", floor_price_cpm=20.0),
        ],
        bids=[
            bid("g_known", "A", "VALID_LOSS", 5.0, ssp_name="ssp_a", is_gross_bid=True),
            bid("g_default", "A", "VALID_LOSS", 5.0, ssp_name="ssp_x", is_gross_bid=True),
            bid("net", "A", "VALID_LOSS", 3.0, ssp_name="ssp_b"),
            bid(
                "given", "A", "VALID_WIN", 5.0, ssp_name="ssp_a", is_gross_bid=True, net_bid_cpm=2.5
            ),
            bid("ctv", "C", "VALID_WIN", 6.0, creative_duration_sec=15),
        ],
        fees="ssp_name,rev_share_pct,reports_gross\nssp_a,0.20,true",
        fx={"EUR": 1.1},
    )
    ctx = prepared(db, default_rev_share_pct=0.15)
    got = {
        r["bid_id"]: {
            k: float(v) if hasattr(v, "as_integer_ratio") and not isinstance(v, bool) else v
            for k, v in r.items()
        }
        for r in db.fetch_all("SELECT * FROM b_n")
    }
    assert got["g_known"]["net_cpm"] == pytest.approx(4.0)  # 5 x (1 - 0.20)
    assert got["g_default"]["net_cpm"] == pytest.approx(4.25)  # 5 x (1 - 0.15) default
    assert got["g_default"]["fee_defaulted"] is True
    assert got["net"]["net_cpm"] == pytest.approx(3.0)
    assert got["given"]["net_cpm"] == pytest.approx(2.5)  # supplied net wins
    assert got["ctv"]["eval_cpm"] == pytest.approx(12.0)  # 6 / 15 x 30
    assert got["ctv"]["floor_variance"] == pytest.approx(12.0 / 20.0 - 1)
    assert got["net"]["floor_usd"] == pytest.approx(2.2)  # 2 EUR x 1.1
    assert got["net"]["floor_variance"] == pytest.approx(3.0 / 2.2 - 1)
    text = " ".join(ctx.notes.assumptions)
    assert "default rev share of 15.0%" in text
    assert "ssp_x" in text
    assert "EUR = 1.1" in text
    assert "eCPM30" in text


# ---------------------------------------------------------------------------
# Section 2
# ---------------------------------------------------------------------------
def _measured_dataset(tmp_path: Path):  # type: ignore[no-untyped-def]
    return build(
        tmp_path,
        auctions=[
            auction("A1"),
            auction("A2"),
            auction("A3"),
            auction("A4", deal_type="DIRECT"),
            auction("A5", floor_price_cpm=None),
            auction("A6"),
            auction("A7", deal_type="PMP", deal_id="deal-1"),
        ],
        bids=[
            bid("a1a", "A1", "REJECTED_FLOOR", 1.8, ssp_name="ssp_a"),
            bid("a1b", "A1", "REJECTED_FLOOR", 1.5, ssp_name="ssp_b"),
            bid("a1c", "A1", "VALID_WIN", 2.2, ssp_name="ssp_c"),
            bid("a2a", "A2", "REJECTED_FLOOR", 1.9, ssp_name="ssp_a"),
            bid("a2b", "A2", "REJECTED_FLOOR", 1.95, ssp_name="ssp_b"),
            bid("a3a", "A3", "REJECTED_FLOOR", 1.6, ssp_name="ssp_a"),
            bid("a4a", "A4", "REJECTED_FLOOR", 5.0, ssp_name="ssp_a"),
            bid("a5a", "A5", "REJECTED_FLOOR", 1.0, ssp_name="ssp_a"),
            bid("a6a", "A6", "REJECTED_CREATIVE", 3.0, ssp_name="ssp_a"),
            bid("a7a", "A7", "REJECTED_FLOOR", 1.7, ssp_name="ssp_a"),
        ],
        impressions=[
            win_imp("A1", "ssp_c", 2.2),
            unfilled("A2"),
            win_imp("A3", "google_adx", 0.5),
            win_imp("A4", "direct", 9.0),
            unfilled("A5"),
            unfilled("A6"),
            unfilled("A7"),
        ],
    )


def test_measured_leakage_ground_truth(tmp_path: Path) -> None:
    ctx = prepared(_measured_dataset(tmp_path))
    s = measured_leakage(ctx)
    # A1: max(0, 1.8 - 2.2) = 0           -> ssp_a (highest rejected), filled
    # A2: max(0, 1.95 - 0)   = 1.95 / 1000 -> ssp_b, unfilled
    # A3: max(0, 1.6 - 0.5)  = 1.10 / 1000 -> ssp_a, filled by AdX
    # A4 direct, A5 no floor, A6 non-price: excluded
    # A7 PMP: 1.7 / 1000                   -> ssp_a, unfilled
    assert s.total_measured_leakage_usd == pytest.approx(0.00475)
    assert s.pmp_leakage_usd == pytest.approx(0.0017)
    assert s.total_price_rejected_bids == 6  # a1a a1b a2a a2b a3a a7a
    assert s.total_impressions_affected == 4
    assert s.total_unfilled_impressions == 2
    rows = {r.bidder: r for r in s.rows}
    a, b = rows["ssp_a"], rows["ssp_b"]
    assert a.price_rejected_bids == 4
    assert a.avg_rejected_bid_cpm == pytest.approx((1.8 + 1.9 + 1.6 + 1.7) / 4)
    assert a.impressions_affected == 3
    assert a.unfilled_impressions == 1
    assert a.net_revenue_earned_usd == pytest.approx((2.2 + 0.5) / 1000)
    assert a.measured_leakage_usd == pytest.approx(0.0028)
    assert a.floor_applied_cpm == pytest.approx(2.0)
    assert b.price_rejected_bids == 2
    assert b.avg_rejected_bid_cpm == pytest.approx((1.5 + 1.95) / 2)
    assert b.measured_leakage_usd == pytest.approx(0.00195)
    assert s.rows[0].bidder == "ssp_a"  # ordered by leakage


def test_ctv_leakage_uses_ecpm30_over_spot_length(tmp_path: Path) -> None:
    ctv = {
        "inventory_type": "CTV_POD",
        "floor_price_cpm": 20.0,
        "pod_id": "P",
        "pod_available_seconds": 60,
    }
    db = build(
        tmp_path,
        auctions=[auction("S1", slot_position=1, **ctv), auction("S2", slot_position=2, **ctv)],
        bids=[
            # S1: a 60s bid at $36 (eCPM30 18) is rejected; a 15s bid at $12 (eCPM30 24) wins.
            bid("r1", "S1", "REJECTED_FLOOR", 36.0, creative_duration_sec=60),
            bid("w1", "S1", "VALID_WIN", 12.0, creative_duration_sec=15),
            # S2: the same 60s rejection on a slot that stayed empty.
            bid("r2", "S2", "REJECTED_FLOOR", 36.0, creative_duration_sec=60),
        ],
        impressions=[win_imp("S1", "ssp_a", 12.0), unfilled("S2")],
    )
    s = measured_leakage(prepared(db))
    # S1: max(0, 18 - 24) = 0 (a per-spot comparison would wrongly give 36 - 12 = 24)
    # S2: (18 - 0) x 60 / 30 / 1000 = 0.036
    assert s.total_measured_leakage_usd == pytest.approx(0.036)
    assert s.rows[0].floor_basis == "eCPM30"


# ---------------------------------------------------------------------------
# Section 3
# ---------------------------------------------------------------------------
def test_bid_landscape_buckets(tmp_path: Path) -> None:
    prices = {
        "b0": 0.7,
        "b1": 0.85,
        "b2": 0.95,
        "b3a": 1.0,
        "b3b": 1.01,
        "b4": 1.05,
        "b5a": 1.2,
        "b5b": 1.25,
        "b6": 1.3,
    }
    wins = {"b3b", "b6"}
    auctions, bids, imps = [], [], []
    for bid_id, p in prices.items():
        aid = f"A_{bid_id}"
        auctions.append(auction(aid, floor_price_cpm=1.0))
        status = "REJECTED_FLOOR" if p < 1.0 else ("VALID_WIN" if bid_id in wins else "VALID_LOSS")
        bids.append(bid(bid_id, aid, status, p))
        imps.append(win_imp(aid, "ssp_a", p) if bid_id in wins else unfilled(aid))
    db = build(tmp_path, auctions=auctions, bids=bids, impressions=imps)
    section = bid_landscape(prepared(db))
    table = section.tables[0]
    assert table.segment == "p1 · desktop · US"
    assert table.current_floor_cpm == pytest.approx(1.0)
    assert [b.bids for b in table.buckets] == [1, 1, 1, 2, 1, 2, 1]
    assert [b.wins for b in table.buckets] == [0, 0, 0, 1, 0, 0, 1]
    floor_pegged = table.buckets[3]
    assert floor_pegged.avg_bid_cpm == pytest.approx(1.005)
    assert floor_pegged.win_rate_pct == pytest.approx(50.0)
    assert floor_pegged.net_close_cpm == pytest.approx(1.01)
    assert table.buckets[6].pricing_signal == "Unconstrained demand"
    assert section.overall is not None
    assert section.overall.buckets[3].bids == 2


# ---------------------------------------------------------------------------
# Section 4
# ---------------------------------------------------------------------------
def _shading_dataset(tmp_path: Path):  # type: ignore[no-untyped-def]
    auctions, bids, imps = [], [], []
    # Floor 2.0 (day 1): seat1 wins 3 of 4 bids at 2.04 (+2%, shaded) -> fill 0.75, clear 2.04
    for i in range(4):
        aid = f"L{i}"
        auctions.append(auction(aid, floor_price_cpm=2.0))
        if i < 3:
            bids.append(bid(f"l{i}", aid, "VALID_WIN", 2.04))
            imps.append(win_imp(aid, "ssp_a", 2.04))
        else:
            bids.append(bid(f"l{i}", aid, "REJECTED_FLOOR", 1.9))
            imps.append(unfilled(aid))
    # Floor 2.5 (day 2, same daypart): seat1 wins 4 of 5 at 2.7 (+8%) -> fill 0.8, clear 2.7
    for i in range(5):
        aid = f"H{i}"
        ts = T0 + dt.timedelta(days=1)
        auctions.append(auction(aid, floor_price_cpm=2.5, timestamp_utc=ts, floor_rule_id="r2"))
        if i < 4:
            bids.append(bid(f"h{i}", aid, "VALID_WIN", 2.7))
            imps.append(win_imp(aid, "ssp_a", 2.7))
        else:
            bids.append(bid(f"h{i}", aid, "REJECTED_FLOOR", 2.3))
            imps.append(unfilled(aid))
    return build(tmp_path, auctions=auctions, bids=bids, impressions=imps)


def test_bid_shading_counterfactual(tmp_path: Path) -> None:
    s = bid_shading(prepared(_shading_dataset(tmp_path), min_counterfactual_wins=4))
    spread = (0.8 * 2.7) / (0.75 * 2.04) - 1  # = 0.411765
    spend = 3 * 2.04 / 1000
    assert s.sufficient_coverage
    assert s.total_wins == 7
    assert s.total_shaded_wins == 3
    assert s.total_matched_wins == 3
    assert s.total_comparable_sample == 4
    row = s.rows[0]
    assert row.shaded_win_pct == pytest.approx(100 * 3 / 7, abs=1e-3)
    assert row.shaded_spend_usd == pytest.approx(spend)
    assert row.counterfactual_cpm == pytest.approx(2.7)
    assert row.spread_p25_pct == pytest.approx(100 * spread, abs=1e-3)
    assert row.spread_p50_pct == pytest.approx(100 * spread, abs=1e-3)
    assert s.total_conservative_usd == pytest.approx(spend * spread)
    assert s.total_likely_usd == pytest.approx(spend * spread)


def test_bid_shading_insufficient_coverage(tmp_path: Path) -> None:
    ctx = prepared(_shading_dataset(tmp_path), min_counterfactual_wins=5)
    s = bid_shading(ctx)
    assert not s.sufficient_coverage
    assert s.total_conservative_usd == 0
    assert s.total_likely_usd == 0
    assert "Insufficient counterfactual coverage" in s.coverage_note
    assert any("insufficient counterfactual" in w for w in ctx.notes.warnings)


# ---------------------------------------------------------------------------
# Section 5
# ---------------------------------------------------------------------------
def test_bidder_health(tmp_path: Path) -> None:
    db = build(
        tmp_path,
        auctions=[auction("X1", floor_price_cpm=1.5), auction("X2", floor_price_cpm=1.0)],
        bids=[
            bid("x1a", "X1", "VALID_WIN", 3.0, ssp_name="ssp_a", response_latency_ms=100),
            bid("x1b", "X1", "VALID_LOSS", 2.0, ssp_name="ssp_b", response_latency_ms=200),
            bid("x1c", "X1", "TIMEOUT", 0.0, ssp_name="ssp_c", response_latency_ms=1000),
            bid("x2a", "X2", "VALID_WIN", 2.0, ssp_name="ssp_a", response_latency_ms=150),
        ],
        impressions=[win_imp("X1", "ssp_a", 3.0), unfilled("X2")],
        requests=[{"auction_id": "X1", "ssp_name": s} for s in ("ssp_a", "ssp_b", "ssp_c")]
        + [{"auction_id": "X2", "ssp_name": s} for s in ("ssp_a", "ssp_b")],
    )
    h = bidder_health(prepared(db))
    rows = {r.ssp: r for r in h.rows}
    a, b, c = rows["ssp_a"], rows["ssp_b"], rows["ssp_c"]
    assert (a.bid_requests, a.responses, a.wins) == (2, 2, 2)
    assert a.bid_rate_pct == 100.0
    assert a.win_rate_pct == 100.0
    assert a.avg_latency_ms == pytest.approx(125.0)
    assert a.net_revenue_usd == pytest.approx(0.003)
    assert a.incremental_revenue_usd == pytest.approx(0.001)  # 3.0 - max(2.0, 1.5)
    assert a.unique_revenue_usd == 0.0  # X2 single bidder but never rendered
    assert a.post_auction_losses == 1  # X2 won but not rendered
    assert b.bid_rate_pct == 50.0
    assert b.win_rate_pct == 0.0
    assert c.timeout_rate_pct == 100.0
    assert c.avg_latency_ms is None
    t = h.all_bidders
    assert (t.bid_requests, t.responses, t.timeouts) == (5, 3, 1)
    assert t.bid_rate_pct == 60.0
    assert t.timeout_rate_pct == 20.0
    assert t.avg_latency_ms == pytest.approx(150.0)
    assert t.win_rate_pct == pytest.approx(100 * 2 / 3, abs=1e-3)
    assert h.single_bidder_auctions == 1
    assert h.single_bidder_auction_pct == 50.0
    assert not h.requests_inferred


def test_dsp_path_arbitrage(tmp_path: Path) -> None:
    auctions, bids, imps = [], [], []
    for i, (ssp, cpm) in enumerate(
        [("ssp_a", 3.0), ("ssp_a", 3.0), ("ssp_b", 2.0), ("ssp_b", 2.0), ("ssp_c", 9.0)]
    ):
        aid = f"Z{i}"
        auctions.append(auction(aid))
        bids.append(bid(f"z{i}", aid, "VALID_WIN", cpm, ssp_name=ssp, dsp_seat_id="seatS"))
        imps.append(win_imp(aid, ssp, cpm))
    db = build(tmp_path, auctions=auctions, bids=bids, impressions=imps)
    arb = bidder_health(prepared(db, min_path_wins=2)).arbitrage
    assert len(arb) == 1
    row = arb[0]
    assert (row.dsp_seat, row.active_paths) == ("seatS", 2)  # ssp_c has 1 win < min
    assert (row.highest_path, row.lowest_path) == ("ssp_a", "ssp_b")
    assert row.clearing_spread_pct == pytest.approx(50.0)
    assert row.total_spend_usd == pytest.approx((3 + 3 + 2 + 2 + 9) / 1000)
    assert row.inventory_class == "Open Web"


# ---------------------------------------------------------------------------
# Section 6
# ---------------------------------------------------------------------------
def test_pod_efficiency(tmp_path: Path) -> None:
    pod = {
        "inventory_type": "CTV_POD",
        "pod_id": "P1",
        "pod_available_seconds": 120,
        "floor_price_cpm": 20.0,
    }
    db = build(
        tmp_path,
        auctions=[auction(f"S{i}", slot_position=i, **pod) for i in range(1, 5)],
        bids=[
            bid("w1", "S1", "VALID_WIN", 30.0, creative_duration_sec=30),
            bid("w2", "S2", "VALID_WIN", 100.0, creative_duration_sec=60),
            bid("p3", "S3", "REJECTED_FLOOR", 10.0, creative_duration_sec=30),
            bid("d3", "S3", "REJECTED_DEDUP", 20.0, creative_duration_sec=15),
            bid("w4", "S4", "VALID_WIN", 15.0, creative_duration_sec=15),
        ],
        impressions=[
            win_imp("S1", "ssp_a", 30.0),
            win_imp("S2", "ssp_a", 100.0),
            unfilled("S3"),
            {"auction_id": "S4", "winning_ssp": "ssp_a", "is_rendered": False},  # stitch drop
        ],
    )
    pods = pod_efficiency(prepared(db))
    assert pods is not None
    assert (pods.pods, pods.slots, pods.avg_pod_seconds) == (1, 4, 120.0)
    first, mid, last, total = pods.rows
    assert (first.available_seconds, first.filled_seconds, first.fill_rate_pct) == (30, 30, 100)
    assert first.avg_net_ecpm30 == pytest.approx(30.0)
    assert (mid.slots, mid.available_seconds, mid.filled_seconds) == (2, 60, 60)
    assert mid.slate_rate_pct == 50.0
    assert mid.avg_net_ecpm30 == pytest.approx(50.0)  # 100 / 60 x 30
    assert (mid.price_rejected_seconds, mid.rule_blocked_seconds) == (30, 15)
    assert (last.filled_seconds, last.slate_rate_pct) == (0, 100.0)
    assert last.avg_net_ecpm30 is None
    assert total.fill_rate_pct == pytest.approx(75.0)  # 90 / 120
    assert total.slate_rate_pct == 50.0
    assert total.avg_net_ecpm30 == pytest.approx(40.0)  # mean(30, 50)


def test_pod_section_absent_for_open_web(tmp_path: Path) -> None:
    db = build(tmp_path, auctions=[auction("A")], impressions=[unfilled("A")])
    assert pod_efficiency(prepared(db)) is None


# ---------------------------------------------------------------------------
# Section 7
# ---------------------------------------------------------------------------
def test_floor_pacing(tmp_path: Path) -> None:
    peak = T0.replace(hour=20)
    off = (T0 + dt.timedelta(days=1)).replace(hour=3)
    db = build(
        tmp_path,
        auctions=[
            auction("Q1", timestamp_utc=peak),
            auction("Q2", timestamp_utc=peak + dt.timedelta(minutes=1)),
            auction("Q3", timestamp_utc=peak + dt.timedelta(minutes=2)),
            auction("Q4", timestamp_utc=off),
            auction("Q5", timestamp_utc=off + dt.timedelta(minutes=1), floor_price_cpm=1.8),
        ],
        bids=[
            bid("q1", "Q1", "VALID_WIN", 2.6),  # >= 1.25 x 2.0 -> under-floored
            bid("q2", "Q2", "VALID_WIN", 2.1),
            bid("q3", "Q3", "VALID_WIN", 3.0),  # under-floored
            bid("q4", "Q4", "REJECTED_FLOOR", 1.5),  # over-floored (no valid bid)
            bid("q5", "Q5", "VALID_WIN", 2.2),  # 2.2 < 1.25 x 1.8 = 2.25 -> not under-floored
        ],
        impressions=[
            win_imp("Q1", "ssp_a", 2.6),
            win_imp("Q2", "ssp_a", 2.1),
            win_imp("Q3", "ssp_a", 3.0),
            unfilled("Q4"),
            win_imp("Q5", "ssp_a", 2.2),
        ],
    )
    s = floor_pacing(prepared(db, peak_hours=1, min_segment_requests=1))
    assert s.peak_hours_utc == [20]
    row = s.rows[0]
    assert row.requests == 5
    assert row.current_floor_cpm == pytest.approx(1.8)  # most recent request's floor
    assert row.peak_clearing_cpm == pytest.approx((2.6 + 2.1 + 3.0) / 3)
    assert row.offpeak_clearing_cpm == pytest.approx(2.2)
    assert row.over_floored_pct == pytest.approx(20.0)
    assert row.under_floored_pct == pytest.approx(40.0)  # Q1, Q3
    assert row.offpeak_over_floored_pct == pytest.approx(50.0)
    assert row.peak_under_floored_pct == pytest.approx(100 * 2 / 3, abs=1e-3)


# ---------------------------------------------------------------------------
# Section 9
# ---------------------------------------------------------------------------
def test_data_quality(tmp_path: Path) -> None:
    d3 = T0 + dt.timedelta(days=2)
    db = build(
        tmp_path,
        auctions=[
            auction("A"),
            auction("B", timestamp_utc=d3, floor_rule_id="r2", floor_price_cpm=2.4),
            auction("M", deal_type="PMP"),
            auction("D", deal_type="DIRECT"),
            auction("N", floor_price_cpm=None),
        ],
        bids=[
            bid("a", "A", "VALID_WIN", 3.0, is_gross_bid=True, ssp_name="ssp_g"),
            bid("b", "B", "VALID_WIN", 3.0),
            bid("m", "M", "REJECTED_FLOOR", 1.0),
            bid("x", "M", "REJECTED_DEDUP", 4.0),
            bid("y", "N", "REJECTED_CREATIVE", 4.0),
        ],
        impressions=[
            win_imp(
                "A", "ssp_g", 3.0, gam_line_item_cpm=2.5, is_gross_clearing=True
            ),  # 0.5 gap = 16.7% -> truncated
            win_imp("B", "ssp_a", 3.0, gam_line_item_cpm=2.95),  # 1.7% -> not truncated
            unfilled("M"),
            win_imp("D", "direct", 0.0),
            unfilled("N"),
        ],
        fees="ssp_name,rev_share_pct,reports_gross\nssp_g,0.5,false",
        reported="date,reported_net_revenue_usd\n"
        + "\n".join(f"2026-09-0{d},{v}" for d, v in ((1, 0.003), (2, 0.0), (3, 0.003), (4, 0.002))),
    )
    ctx = prepared(db)
    q = data_quality(ctx)
    assert (q.days_expected, q.days_covered) == (4, 2)
    assert q.gap_dates == [dt.date(2026, 9, 2), dt.date(2026, 9, 4)]
    # Pipeline: A 3.0 gross x (1 - 0.5) = 1.5 CPM, B 3.0 -> (1.5 + 3.0) / 1000 = 0.0045
    assert q.pipeline_net_revenue_usd == pytest.approx(0.0045)
    assert q.reported_net_revenue_usd == pytest.approx(0.008)
    assert q.revenue_variance_pct == pytest.approx(100 * (0.0045 - 0.008) / 0.008)
    assert q.gross_bids == 1
    assert q.fee_basis_conflicts == ["ssp_g"]  # fee schedule says net, logs say gross
    assert (q.nonprice_rejections, q.price_rejections) == (2, 1)
    assert q.nonprice_rejection_pct == pytest.approx(100 * 2 / 3, abs=1e-3)
    assert q.nonprice_breakdown["REJECTED_DEDUP"] == 1
    assert q.auctions_without_floor == 1
    assert (q.direct_auctions, q.pmp_auctions, q.pmp_floor_collisions) == (1, 1, 1)
    assert q.floor_change_count == 1
    change = q.floor_changes[0]
    assert (change.previous_rule, change.new_rule) == ("r1", "r2")
    assert change.change_date == dt.date(2026, 9, 3)
    assert q.truncation.impressions_with_line_item == 2
    assert q.truncation.truncated_impressions == 1
    assert q.truncation.avg_truncation_cpm == pytest.approx(0.5)
    assert any("truncation" in a for a in q.other_anomalies)
    assert any("variance" in w for w in ctx.notes.warnings)


# ---------------------------------------------------------------------------
# Full report: Sections 1, 8, 10, 11
# ---------------------------------------------------------------------------
def test_full_report_from_ground_truth_data(tmp_path: Path) -> None:
    db = _measured_dataset(tmp_path)
    cfg = AnalysisConfig(
        report_date=dt.date(2026, 10, 1), company_name="Example Media", pilot_post_rev_share_pct=20
    )
    report = analyze(db, config=cfg)
    h = report.headline
    assert h.measured_usd == pytest.approx(0.00475)
    assert h.range_low_usd == pytest.approx(h.measured_usd + h.shading_conservative_usd)
    assert h.range_high_usd == pytest.approx(h.measured_usd + h.shading_likely_usd)
    # Programmatic revenue excludes direct: A1 2.2 + A3 0.5 = 0.0027
    assert h.period_revenue_usd == pytest.approx(0.0027)
    assert h.measured_share_pct == pytest.approx(100 * 0.00475 / 0.0027, abs=1e-3)
    assert report.metadata.company_name == "Example Media"
    assert report.metadata.bid_requests_inferred
    assert report.pod_efficiency is None

    opps = report.opportunities.rows
    assert [o.rank for o in opps] == list(range(1, len(opps) + 1))
    impacts = [o.impact_usd for o in opps if o.impact_usd > 0]
    assert impacts == sorted(impacts, reverse=True)
    types = {o.leak_type for o in opps}
    assert {"Floor too high", "PMP floor collision"} <= types
    pmp = next(o for o in opps if o.leak_type == "PMP floor collision")
    assert pmp.measured_usd == pytest.approx(0.0017)
    assert "deal-1" in pmp.recommended_action

    assert report.pilot is not None
    assert report.pilot.post_pilot_pricing.startswith("20%")
    assert any("historical" in a.lower() for a in report.methodology.assumptions)
    assert len(report.methodology.limitations) >= 4

    blob = report.model_dump_json()
    assert not EMOJI.search(blob)
    assert "Example Media" not in report.headline.executive_takeaway
    assert "floor too high" in report.headline.executive_takeaway


def test_pilot_can_be_disabled(tmp_path: Path) -> None:
    db = _measured_dataset(tmp_path)
    report = analyze(db, config=AnalysisConfig(include_pilot_proposal=False))
    assert report.pilot is None

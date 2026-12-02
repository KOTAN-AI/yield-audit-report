"""Pydantic models for the v3 Leakage Report.

``AuditReport`` is the single structured result of an audit. Renderers (JSON,
Markdown, HTML, PDF) only format it; they never compute figures. Monetary values
are USD; CPM values are net USD CPM (30-second equivalent for CTV where noted by
``floor_basis == "eCPM30"``). Percentages are 0 to 100.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "REPORT_SCHEMA_VERSION",
    "ArbitrageRow",
    "AuditMetadata",
    "AuditReport",
    "BidLandscapeSection",
    "DataQualitySection",
    "FloorChange",
    "Formula",
    "HeadlineSection",
    "LandscapeBucket",
    "LandscapeTable",
    "LeakType",
    "MeasuredLeakageRow",
    "MeasuredLeakageSection",
    "MethodologySection",
    "OpportunitiesSection",
    "Opportunity",
    "PacingRow",
    "PacingSection",
    "PilotSection",
    "PodEfficiencySection",
    "PodRow",
    "ShadingRow",
    "ShadingSection",
    "SspHealthRow",
    "SspHealthSection",
    "TruncationSummary",
]

REPORT_SCHEMA_VERSION = "1.0"

FloorBasis = Literal["eCPM", "eCPM30"]
LeakType = Literal[
    "Floor too high",
    "Floor too low",
    "Bid shading",
    "SSP timeouts",
    "Single-bidder auctions",
    "PMP floor collision",
]
Difficulty = Literal["Low", "Medium", "High"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True)


# -- Metadata and Section 1 --------------------------------------------------------
class AuditMetadata(_Model):
    company_name: str
    prepared_by: str = "kotan-audit"
    report_date: dt.date
    log_period_start: dt.date | None
    log_period_end: dt.date | None
    log_period_days: int
    properties: list[str]
    inventory_types: list[str]
    inventory_scope: str
    auctions: int
    ad_pods: int
    ad_slots: int
    bid_requests: int
    bid_requests_inferred: bool
    bids: int
    programmatic_revenue_usd: float
    normalization_basis: str
    pricing_normalization: str
    adapter: str
    tenant_id: str
    trace_id: str
    kotan_audit_version: str


class HeadlineSection(_Model):
    measured_usd: float
    shading_conservative_usd: float
    shading_likely_usd: float
    range_low_usd: float
    range_high_usd: float
    measured_share_pct: float
    shading_conservative_share_pct: float
    shading_likely_share_pct: float
    range_low_share_pct: float
    range_high_share_pct: float
    period_revenue_usd: float
    executive_takeaway: str


# -- Section 2 ---------------------------------------------------------------------
class MeasuredLeakageRow(_Model):
    segment: str
    bidder: str
    floor_basis: FloorBasis
    floor_applied_cpm: float | None
    price_rejected_bids: int
    avg_rejected_bid_cpm: float | None
    impressions_affected: int
    unfilled_impressions: int
    net_revenue_earned_usd: float
    measured_leakage_usd: float


class MeasuredLeakageSection(_Model):
    rows: list[MeasuredLeakageRow]
    rows_omitted: int
    total_price_rejected_bids: int
    total_impressions_affected: int
    total_unfilled_impressions: int
    total_net_revenue_earned_usd: float
    total_measured_leakage_usd: float
    pmp_leakage_usd: float


# -- Section 3 ---------------------------------------------------------------------
class LandscapeBucket(_Model):
    label: str
    bids: int
    avg_bid_cpm: float | None
    wins: int
    winning_bid_cpm: float | None
    net_close_cpm: float | None
    win_rate_pct: float
    pricing_signal: str


class LandscapeTable(_Model):
    segment: str
    floor_basis: FloorBasis
    current_floor_cpm: float | None
    buckets: list[LandscapeBucket]


class BidLandscapeSection(_Model):
    tables: list[LandscapeTable]
    overall: LandscapeTable | None


# -- Section 4 ---------------------------------------------------------------------
class ShadingRow(_Model):
    segment: str
    floor_basis: FloorBasis
    applied_floor_cpm: float | None
    total_wins: int
    shaded_wins: int
    shaded_win_pct: float
    shaded_spend_usd: float
    matched_wins: int
    counterfactual_cpm: float | None
    comparable_sample: int
    spread_p25_pct: float | None
    spread_p50_pct: float | None
    conservative_usd: float
    likely_usd: float


class ShadingSection(_Model):
    rows: list[ShadingRow]
    rows_omitted: int
    total_wins: int
    total_shaded_wins: int
    total_shaded_win_pct: float
    total_shaded_spend_usd: float
    total_matched_wins: int
    total_comparable_sample: int
    total_conservative_usd: float
    total_likely_usd: float
    sufficient_coverage: bool
    coverage_note: str


# -- Section 5 ---------------------------------------------------------------------
class SspHealthRow(_Model):
    ssp: str
    bid_requests: int
    responses: int
    timeouts: int
    wins: int
    bid_rate_pct: float
    timeout_rate_pct: float
    avg_latency_ms: float | None
    win_rate_pct: float
    avg_bid_cpm: float | None
    net_win_cpm: float | None
    net_revenue_usd: float
    incremental_revenue_usd: float
    unique_revenue_usd: float
    post_auction_losses: int


class ArbitrageRow(_Model):
    dsp_seat: str
    inventory_class: str
    active_paths: int
    highest_path: str
    highest_cpm: float
    lowest_path: str
    lowest_cpm: float
    clearing_spread_pct: float
    total_spend_usd: float


class SspHealthSection(_Model):
    rows: list[SspHealthRow]
    all_bidders: SspHealthRow
    requests_inferred: bool
    single_bidder_auctions: int
    single_bidder_auction_pct: float
    single_bidder_revenue_usd: float
    arbitrage: list[ArbitrageRow]


# -- Section 6 ---------------------------------------------------------------------
class PodRow(_Model):
    position: str
    slots: int
    available_seconds: float
    filled_seconds: float
    fill_rate_pct: float
    slate_rate_pct: float
    avg_net_ecpm30: float | None
    price_rejected_seconds: float
    rule_blocked_seconds: float


class PodEfficiencySection(_Model):
    rows: list[PodRow]
    pods: int
    slots: int
    avg_pod_seconds: float | None


# -- Section 7 ---------------------------------------------------------------------
class PacingRow(_Model):
    segment: str
    floor_basis: FloorBasis
    requests: int
    current_floor_cpm: float | None
    offpeak_clearing_cpm: float | None
    peak_clearing_cpm: float | None
    over_floored_pct: float
    under_floored_pct: float
    offpeak_over_floored_pct: float
    peak_under_floored_pct: float


class PacingSection(_Model):
    rows: list[PacingRow]
    rows_omitted: int
    peak_hours_utc: list[int]


# -- Section 8 ---------------------------------------------------------------------
class Opportunity(_Model):
    rank: int
    segment: str
    leak_type: LeakType
    measured_usd: float
    estimated_low_usd: float | None
    estimated_high_usd: float | None
    recommended_action: str
    difficulty: Difficulty

    @property
    def impact_usd(self) -> float:
        return self.measured_usd + (self.estimated_high_usd or 0.0)


class OpportunitiesSection(_Model):
    rows: list[Opportunity]
    total_measured_usd: float
    total_estimated_low_usd: float
    total_estimated_high_usd: float


# -- Section 9 ---------------------------------------------------------------------
class FloorChange(_Model):
    segment: str
    change_date: dt.date
    previous_rule: str | None
    new_rule: str | None
    previous_floor_cpm: float | None
    new_floor_cpm: float | None


class TruncationSummary(_Model):
    impressions_with_line_item: int
    truncated_impressions: int
    truncated_pct: float
    avg_truncation_cpm: float | None
    revenue_gap_usd: float
    properties: list[str]


class DataQualitySection(_Model):
    days_expected: int
    days_covered: int
    gap_dates: list[dt.date]
    pipeline_net_revenue_usd: float
    reported_net_revenue_usd: float | None
    revenue_variance_pct: float | None
    reconciliation_note: str
    gross_to_net_note: str
    gross_bids: int
    gross_bid_pct: float
    ssps_with_default_fee: list[str]
    fee_basis_conflicts: list[str]
    nonprice_rejections: int
    nonprice_rejection_pct: float
    nonprice_breakdown: dict[str, int]
    price_rejections: int
    bids_without_floor_pct: float
    auctions_without_floor: int
    auctions_without_floor_pct: float
    direct_auctions: int
    pg_auctions: int
    pmp_auctions: int
    pmp_floor_collisions: int
    floor_changes: list[FloorChange]
    floor_change_count: int
    truncation: TruncationSummary
    fx_currencies_applied: list[str]
    fx_missing_currencies: list[str]
    other_anomalies: list[str]


# -- Sections 10 and 11 ------------------------------------------------------------
class Formula(_Model):
    name: str
    definition: str


class MethodologySection(_Model):
    formulas: list[Formula]
    assumptions: list[str]
    limitations: list[str]


class PilotSection(_Model):
    scope: str
    prioritized_segments: list[str]
    experimental_design: str
    primary_success_metric: str
    commercial_terms_first_30_days: str
    post_pilot_pricing: str
    proposed_start_date: str


# -- Report ------------------------------------------------------------------------
class AuditReport(_Model):
    schema_version: str = REPORT_SCHEMA_VERSION
    metadata: AuditMetadata
    headline: HeadlineSection
    measured_leakage: MeasuredLeakageSection
    bid_landscape: BidLandscapeSection
    bid_shading: ShadingSection
    bidder_health: SspHealthSection
    pod_efficiency: PodEfficiencySection | None = Field(
        default=None, description="Present only when CTV_POD or HYBRID inventory exists."
    )
    floor_pacing: PacingSection
    opportunities: OpportunitiesSection
    data_quality: DataQualitySection
    methodology: MethodologySection
    pilot: PilotSection | None = None
    warnings: list[str] = Field(default_factory=list)

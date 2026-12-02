"""Tunable analysis parameters. Every value used is recorded in the report's assumptions."""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["AnalysisConfig"]


class AnalysisConfig(BaseModel):
    """Options for :func:`kotan_audit.run_audit`. Defaults suit a typical 30-day audit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    company_name: str = "Publisher"
    report_date: dt.date | None = Field(
        default=None, description="Date printed on the report; defaults to today (UTC)."
    )
    default_rev_share_pct: float = Field(
        default=0.15,
        ge=0,
        lt=1,
        description="Rev share applied to gross bids from SSPs missing in ssp_fees.csv.",
    )
    shading_band_pct: float = Field(
        default=5.0, gt=0, le=50, description="Wins within this % above floor are 'shaded'."
    )
    min_counterfactual_wins: int = Field(
        default=5, ge=1, description="Minimum higher-floor wins needed to match a shaded win."
    )
    peak_hours: int = Field(
        default=6, ge=1, le=23, description="Number of highest-traffic UTC hours treated as peak."
    )
    under_floored_threshold_pct: float = Field(
        default=25.0, gt=0, description="A win this % or more above floor is 'under-floored'."
    )
    under_floored_alert_pct: float = Field(
        default=30.0, ge=0, le=100, description="Flag 'Floor too low' above this share of requests."
    )
    timeout_rate_alert_pct: float = Field(default=5.0, ge=0, le=100)
    single_bidder_alert_pct: float = Field(default=30.0, ge=0, le=100)
    truncation_threshold_pct: float = Field(
        default=5.0, gt=0, description="GAM line item more than this % below the winning bid."
    )
    min_path_wins: int = Field(
        default=10, ge=1, description="Minimum wins for an SSP path to appear in Table 5B."
    )
    min_segment_requests: int = Field(
        default=50, ge=1, description="Minimum requests for a segment to appear in Section 7."
    )
    top_rows: int = Field(default=15, ge=1, description="Maximum rows per segment table.")
    landscape_segments: int = Field(default=3, ge=1, description="Bid landscape tables to show.")
    max_opportunities: int = Field(default=10, ge=1)
    include_pilot_proposal: bool = True
    pilot_post_rev_share_pct: float | None = Field(default=None, ge=0, le=100)
    pilot_start_date: dt.date | None = None

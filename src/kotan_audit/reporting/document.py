"""Presentation model: turns an ``AuditReport`` into ordered, formatted content blocks.

All report wording and number formatting lives here, so the Markdown, HTML, and
PDF outputs say exactly the same thing. Renderers only translate blocks to syntax.
Every string passes through :func:`strip_emoji`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from kotan_audit.analytics.models import AuditReport, LandscapeTable, PodRow, SspHealthRow
from kotan_audit.reporting._format import (
    DASH,
    fmt_cpm,
    fmt_date,
    fmt_int,
    fmt_pct,
    fmt_usd,
    strip_emoji,
)
from kotan_audit.reporting.svg import landscape_histogram

__all__ = [
    "Block",
    "Bullets",
    "Callout",
    "Chart",
    "Document",
    "Heading",
    "Paragraph",
    "Section",
    "Table",
    "build_document",
]


@dataclass(frozen=True, slots=True)
class Paragraph:
    text: str
    kind: Literal["paragraph"] = "paragraph"
    style: Literal["normal", "lead", "note"] = "normal"


@dataclass(frozen=True, slots=True)
class Heading:
    text: str
    kind: Literal["heading"] = "heading"


@dataclass(frozen=True, slots=True)
class Bullets:
    items: list[tuple[str | None, str]]  # (bold label or None, text)
    kind: Literal["bullets"] = "bullets"


@dataclass(frozen=True, slots=True)
class Table:
    headers: list[str]
    rows: list[list[str]]
    total: list[str] | None = None
    numeric: list[bool] = field(default_factory=list)  # right-align numeric columns
    badges: int | None = None  # column index rendered as a badge
    kind: Literal["table"] = "table"


@dataclass(frozen=True, slots=True)
class Chart:
    svg: str
    caption: str
    kind: Literal["chart"] = "chart"


@dataclass(frozen=True, slots=True)
class Callout:
    title: str
    blocks: list[Paragraph | Bullets]
    kind: Literal["callout"] = "callout"


Block = Paragraph | Heading | Bullets | Table | Chart | Callout


@dataclass(frozen=True, slots=True)
class Section:
    anchor: str
    title: str
    intro: str | None
    blocks: list[Block]


@dataclass(frozen=True, slots=True)
class Document:
    title: str
    subtitle: str
    metadata: list[tuple[str | None, str]]
    sections: list[Section]
    footer: str


def _t(text: str) -> str:
    return strip_emoji(text)


def _p(text: str, style: Literal["normal", "lead", "note"] = "normal") -> Paragraph:
    return Paragraph(_t(text), style=style)


def _bullets(items: list[tuple[str | None, str]]) -> Bullets:
    return Bullets([(None if k is None else _t(k), _t(v)) for k, v in items])


def _table(
    headers: list[str],
    rows: list[list[str]],
    *,
    total: list[str] | None = None,
    numeric: list[bool] | None = None,
    badges: int | None = None,
) -> Table:
    return Table(
        headers=[_t(h) for h in headers],
        rows=[[_t(c) for c in r] for r in rows],
        total=None if total is None else [_t(c) for c in total],
        numeric=numeric or [False] * len(headers),
        badges=badges,
    )


def _floor(value: float | None, basis: str) -> str:
    return DASH if value is None else f"{fmt_cpm(value)} ({basis})"


def _omitted(n: int, *, totals: bool = True) -> list[Block]:
    if not n:
        return []
    tail = "; totals include them." if totals else "."
    return [_p(f"{n:,} further rows are not shown{tail}", "note")]


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------
def _metadata(r: AuditReport) -> list[tuple[str | None, str]]:
    m = r.metadata
    volume = f"{fmt_int(m.auctions)} auctions"
    if m.ad_pods:
        volume += f" ({fmt_int(m.ad_pods)} ad pods / {fmt_int(m.ad_slots)} ad slots)"
    volume += (
        f", {fmt_int(m.bid_requests)} bid requests"
        f"{' (inferred)' if m.bid_requests_inferred else ''}, {fmt_int(m.bids)} bids"
    )
    props = ", ".join(m.properties[:8])
    if len(m.properties) > 8:
        props += f" and {len(m.properties) - 8} more"
    return [
        (
            "Log Period",
            f"{fmt_date(m.log_period_start)} to {fmt_date(m.log_period_end)} "
            f"({m.log_period_days} days)",
        ),
        ("Properties", props or DASH),
        ("Inventory Scope", m.inventory_scope),
        ("Volume Analysed", volume),
        (
            "Programmatic Revenue in Period",
            f"{fmt_usd(m.programmatic_revenue_usd)} USD (Net Publisher Yield)",
        ),
        ("Bid Log Normalization Basis", m.normalization_basis),
        ("Pricing Normalization (CTV/Video)", m.pricing_normalization),
    ]


def _headline(r: AuditReport) -> Section:
    h = r.headline
    days = r.metadata.log_period_days
    if abs(h.range_high_usd - h.range_low_usd) < 0.005:
        lead = f"You left an estimated {fmt_usd(h.range_low_usd)} USD on the table"
    else:
        lead = (
            f"You left an estimated {fmt_usd(h.range_low_usd)} to "
            f"{fmt_usd(h.range_high_usd)} USD on the table"
        )
    lead += f" in the last {days} days."
    table = _table(
        ["Component", "Amount (USD)", "Share of Period Revenue", "Type"],
        [
            [
                "Price-rejected bids turned away by floors",
                fmt_usd(h.measured_usd),
                fmt_pct(h.measured_share_pct, 2),
                "Measured",
            ],
            [
                "Bid shading just above floors (conservative)",
                fmt_usd(h.shading_conservative_usd),
                fmt_pct(h.shading_conservative_share_pct, 2),
                "Estimated",
            ],
            [
                "Bid shading just above floors (likely)",
                fmt_usd(h.shading_likely_usd),
                fmt_pct(h.shading_likely_share_pct, 2),
                "Estimated",
            ],
        ],
        total=[
            "Headline range (measured + conservative, to measured + likely)",
            f"{fmt_usd(h.range_low_usd)} to {fmt_usd(h.range_high_usd)}",
            f"{fmt_pct(h.range_low_share_pct, 2)} to {fmt_pct(h.range_high_share_pct, 2)}",
            "Measured and estimated",
        ],
        numeric=[False, True, True, False],
        badges=3,
    )
    return Section(
        "headline",
        "Section 1. Headline",
        None,
        [
            _p(lead, "lead"),
            table,
            Heading("Executive Takeaway"),
            _p(h.executive_takeaway),
        ],
    )


def _at_a_glance(r: AuditReport) -> Section:
    blocks: list[Paragraph | Bullets] = [
        _p("Read these before acting on any figure in this report."),
        _bullets([(None, text) for text in r.methodology.limitations]),
        _p(
            f"{len(r.methodology.assumptions)} analytical assumptions were applied in this run. "
            "Each is listed in Section 10."
        ),
    ]
    if r.warnings:
        blocks.append(_p("Data warnings raised during this run:"))
        blocks.append(_bullets([(None, w) for w in r.warnings]))
    return Section(
        "scope",
        "Scope, Assumptions, and Limitations",
        None,
        [Callout("Scope and limitations at a glance", blocks)],
    )


def _measured(r: AuditReport) -> Section:
    s = r.measured_leakage
    rows = [
        [
            x.segment,
            x.bidder,
            _floor(x.floor_applied_cpm, x.floor_basis),
            fmt_int(x.price_rejected_bids),
            fmt_cpm(x.avg_rejected_bid_cpm),
            fmt_int(x.unfilled_impressions),
            fmt_usd(x.net_revenue_earned_usd),
            fmt_usd(x.measured_leakage_usd),
        ]
        for x in s.rows
    ]
    blocks: list[Block] = []
    if rows:
        blocks.append(
            _table(
                [
                    "Segment (placement or pod slot · device · geo)",
                    "Bidder",
                    "Floor Applied (eCPM / eCPM30)",
                    "Price-Rejected Bids",
                    "Avg Rejected Bid CPM",
                    "Unfilled Impressions / Slate Slots",
                    "Net Revenue Earned",
                    "Measured Leakage (USD)",
                ],
                rows,
                total=[
                    "Total",
                    DASH,
                    DASH,
                    fmt_int(s.total_price_rejected_bids),
                    DASH,
                    fmt_int(s.total_unfilled_impressions),
                    fmt_usd(s.total_net_revenue_earned_usd),
                    fmt_usd(s.total_measured_leakage_usd),
                ],
                numeric=[False, False, True, True, True, True, True, True],
            )
        )
        blocks += _omitted(s.rows_omitted)
        if s.pmp_leakage_usd > 0:
            blocks.append(
                _p(
                    f"{fmt_usd(s.pmp_leakage_usd)} of this total comes from PMP auctions where the "
                    "open-auction floor blocked a deal bid; see Section 9.",
                    "note",
                )
            )
    else:
        blocks.append(_p("No bids were rejected solely on price in eligible auctions."))
    return Section(
        "measured",
        "Section 2. Price-Rejected Bids Turned Away by Floors (Measured)",
        "Bids that came in below your floor and were rejected solely on price, on impressions "
        "or pod slots that then went unfilled or sold for less. Non-price rejections (CTV pod "
        "duration overflow, competitive separation/deduplication, and creative blocks) are "
        "excluded. For multi-bidder rejections on the same impression, leakage is attributed "
        "strictly to the highest rejected bid minus actual earned net revenue.",
        blocks,
    )


def _landscape_table(t: LandscapeTable) -> Table:
    return _table(
        [
            "Bid Position vs. Floor",
            "Bids",
            "Avg Bid CPM",
            "Impressions Won",
            "Winning Bid CPM",
            "Net Close CPM",
            "Win %",
            "Pricing Signal",
        ],
        [
            [
                b.label,
                fmt_int(b.bids),
                fmt_cpm(b.avg_bid_cpm),
                fmt_int(b.wins),
                fmt_cpm(b.winning_bid_cpm),
                fmt_cpm(b.net_close_cpm),
                fmt_pct(b.win_rate_pct),
                b.pricing_signal,
            ]
            for b in t.buckets
        ],
        numeric=[False, True, True, True, True, True, True, False],
    )


def _landscape(r: AuditReport) -> Section:
    s = r.bid_landscape
    blocks: list[Block] = []
    for t in s.tables:
        blocks.append(
            Heading(
                _t(
                    f"Segment: {t.segment} · Current Floor: "
                    f"{_floor(t.current_floor_cpm, t.floor_basis)}"
                )
            )
        )
        blocks.append(_landscape_table(t))
    if s.overall is not None:
        blocks.append(
            Chart(
                landscape_histogram(s.overall),
                "Bid volume by distance from the applied floor across all audited inventory. "
                "Bars left of the dashed line were rejected on price.",
            )
        )
    if not blocks:
        blocks.append(_p("No floored bids were available to chart."))
    return Section(
        "landscape",
        "Section 3. Bid Landscape (Relative-to-Floor Distribution)",
        "Where bids land relative to your applied floor, one table per top segment. Grouping "
        "bids by percentage distance from the floor makes low-CPM display and high-CPM CTV pod "
        "inventory comparable (CTV uses eCPM30). Close CPM is what the winning buyer actually "
        "paid (net).",
        blocks,
    )


def _shading(r: AuditReport) -> Section:
    s = r.bid_shading
    rows = [
        [
            x.segment,
            _floor(x.applied_floor_cpm, x.floor_basis),
            f"{fmt_int(x.shaded_wins)} ({fmt_pct(x.shaded_win_pct)})",
            fmt_usd(x.shaded_spend_usd),
            fmt_cpm(x.counterfactual_cpm),
            fmt_int(x.comparable_sample),
            f"{fmt_usd(x.conservative_usd)} to {fmt_usd(x.likely_usd)}",
        ]
        for x in s.rows
    ]
    blocks: list[Block] = []
    if rows:
        blocks.append(
            _table(
                [
                    "Segment",
                    "Applied Floor",
                    "Wins Within 0-5% of Floor (% of Wins)",
                    "Spend on Shaded Wins (USD)",
                    "Matched Counterfactual CPM (Higher Floor)",
                    "Comparable Sample (n)",
                    "Estimated Leakage: Conservative to Likely (USD)",
                ],
                rows,
                total=[
                    "Total",
                    DASH,
                    f"{fmt_int(s.total_shaded_wins)} ({fmt_pct(s.total_shaded_win_pct)})",
                    fmt_usd(s.total_shaded_spend_usd),
                    DASH,
                    fmt_int(s.total_comparable_sample),
                    f"{fmt_usd(s.total_conservative_usd)} to {fmt_usd(s.total_likely_usd)}",
                ],
                numeric=[False, True, True, True, True, True, True],
            )
        )
        blocks += _omitted(s.rows_omitted)
    blocks.append(_p(s.coverage_note, "note"))
    return Section(
        "shading",
        "Section 4. Bid Shading Above Your Floors (Estimated)",
        "Winning bids that landed just above your floor. In first-price auctions, DSP shading "
        "algorithms compress bids toward predictable static floors, so the floor rather than "
        "buyer willingness to pay sets the clearing price. Estimates compare the exact same DSP "
        "seats on matched inventory (same placement or pod position, device, geo, and daypart) "
        "during periods when higher floors were active, adjusted for fill-rate differences.",
        blocks,
    )


def _health(r: AuditReport) -> Section:
    s = r.bidder_health

    def row(x: SspHealthRow) -> list[str]:
        return [
            x.ssp,
            fmt_int(x.bid_requests),
            fmt_pct(x.bid_rate_pct),
            fmt_pct(x.timeout_rate_pct),
            fmt_int(x.avg_latency_ms),
            fmt_pct(x.win_rate_pct),
            fmt_cpm(x.avg_bid_cpm),
            fmt_cpm(x.net_win_cpm),
            fmt_usd(x.net_revenue_usd),
            fmt_usd(x.incremental_revenue_usd),
            fmt_usd(x.unique_revenue_usd),
            fmt_int(x.post_auction_losses),
        ]

    blocks: list[Block] = [
        Heading("Table 5A: SSP Auction Performance"),
        _table(
            [
                "Bidder (SSP)",
                "Bid Requests",
                "Bid Rate %",
                "Timeout Rate %",
                "Avg Latency (ms)",
                "Win Rate %",
                "Avg Bid CPM",
                "Net Win CPM",
                "Net Revenue (USD)",
                "Incremental Bid Revenue (USD)",
                "Unique Bid Revenue (USD)",
                "Post-Auction Loss (Lost to Ad Server [Web] / SSAI Stitch Drop [CTV])",
            ],
            [row(x) for x in s.rows],
            total=row(s.all_bidders),
            numeric=[False] + [True] * 11,
        ),
        _p(
            f"Single-Bidder Auction Concentration: {fmt_pct(s.single_bidder_auction_pct)} of "
            f"auctions ({fmt_int(s.single_bidder_auctions)} auctions, "
            f"{fmt_usd(s.single_bidder_revenue_usd)} USD of revenue) had only one valid bidder "
            "above floor."
        ),
    ]
    if s.requests_inferred:
        blocks.append(
            _p(
                "Bid requests were inferred from bid responses and timeouts because no "
                "bid request log was supplied; bid rates are therefore overstated.",
                "note",
            )
        )
    blocks.append(Heading("Table 5B: DSP Seat Supply-Path Arbitrage (Top Buyers Across SSPs)"))
    if s.arbitrage:
        blocks.append(
            _table(
                [
                    "DSP / Buyer Seat",
                    "Inventory",
                    "Active SSP Paths",
                    "Highest Clearing Path & CPM",
                    "Lowest Clearing Path & CPM",
                    "Clearing Spread (%)",
                    "Total Spend (USD)",
                ],
                [
                    [
                        a.dsp_seat,
                        a.inventory_class,
                        fmt_int(a.active_paths),
                        f"{a.highest_path}: {fmt_cpm(a.highest_cpm)}",
                        f"{a.lowest_path}: {fmt_cpm(a.lowest_cpm)}",
                        fmt_pct(a.clearing_spread_pct),
                        fmt_usd(a.total_spend_usd),
                    ]
                    for a in s.arbitrage
                ],
                numeric=[False, False, True, False, False, True, True],
            )
        )
    else:
        blocks.append(
            _p(
                "No buyer seat cleared through two or more SSPs with enough wins per "
                "path to compare."
            )
        )
    return Section(
        "health",
        "Section 5. Bidder & Demand Path Health",
        "How each SSP performed in your auctions, alongside cross-SSP DSP arbitrage diagnostics. "
        "Incremental bid revenue is the winning bid minus the higher of the second valid bid and "
        "the applied floor. Unique bid revenue comes from single-bidder auctions where the floor "
        "alone set the clearing price.",
        blocks,
    )


def _pods(r: AuditReport) -> Section | None:
    s = r.pod_efficiency
    if s is None:
        return None

    def row(x: PodRow) -> list[str]:
        return [
            x.position,
            fmt_int(x.available_seconds),
            fmt_int(x.filled_seconds),
            fmt_pct(x.fill_rate_pct),
            fmt_pct(x.slate_rate_pct),
            fmt_cpm(x.avg_net_ecpm30),
            fmt_int(x.price_rejected_seconds),
            fmt_int(x.rule_blocked_seconds),
        ]

    return Section(
        "pods",
        "Section 6. CTV/FAST Ad Pod & Slot Efficiency",
        "Commercial break utilization and pod-position dynamics across server-side stitched pods.",
        [
            _table(
                [
                    "Pod Position / Break Type",
                    "Available Pod Seconds",
                    "Filled Seconds",
                    "Pod Fill Rate %",
                    "Unfilled Slate Rate %",
                    "Avg Net eCPM30",
                    "Price-Rejected Seconds",
                    "Rule-Blocked Seconds (Dedup / Duration)",
                ],
                [row(x) for x in s.rows[:-1]],
                total=row(s.rows[-1]),
                numeric=[False] + [True] * 7,
            ),
            _p(
                f"Based on {fmt_int(s.pods)} pods and {fmt_int(s.slots)} slots "
                f"(average pod length {fmt_int(s.avg_pod_seconds)} seconds). Price-rejected and "
                "rule-blocked seconds count the best rejected spot on slots that ended unfilled.",
                "note",
            ),
        ],
    )


def _pacing(r: AuditReport) -> Section:
    s = r.floor_pacing
    hours = ", ".join(f"{h:02d}:00" for h in s.peak_hours_utc) or DASH
    blocks: list[Block] = [_p(f"Peak hours (UTC): {hours}. All other hours are off-peak.", "note")]
    if s.rows:
        blocks.append(
            _table(
                [
                    "Segment",
                    "Current Static Floor",
                    "Off-Peak Clearing CPM",
                    "Peak Clearing CPM",
                    "% of Ad Requests Over-Floored",
                    "% of Ad Requests Under-Floored",
                ],
                [
                    [
                        x.segment,
                        _floor(x.current_floor_cpm, x.floor_basis),
                        fmt_cpm(x.offpeak_clearing_cpm),
                        fmt_cpm(x.peak_clearing_cpm),
                        fmt_pct(x.over_floored_pct),
                        fmt_pct(x.under_floored_pct),
                    ]
                    for x in s.rows
                ],
                numeric=[False, True, True, True, True, True],
            )
        )
        blocks += _omitted(s.rows_omitted, totals=False)
    else:
        blocks.append(_p("No segment had enough floored requests to assess pacing."))
    return Section(
        "pacing",
        "Section 7. Static Floor Pacing vs. Dynamic Demand",
        "Volume-weighted analysis of how static floors misalign with intraday demand swings. "
        "Over-floored requests had every bid rejected by the floor; under-floored requests "
        "cleared far above it.",
        blocks,
    )


def _opportunities(r: AuditReport) -> Section:
    s = r.opportunities
    rows = []
    for o in s.rows:
        if o.estimated_high_usd is not None:
            est = f"{fmt_usd(o.estimated_low_usd)} to {fmt_usd(o.estimated_high_usd)}"
        elif o.measured_usd > 0:
            est = DASH
        else:
            est = "Not quantified"
        rows.append(
            [
                str(o.rank),
                o.segment,
                o.leak_type,
                fmt_usd(o.measured_usd) if o.measured_usd else DASH,
                est,
                o.recommended_action,
                o.difficulty,
            ]
        )
    blocks: list[Block] = []
    if rows:
        blocks.append(
            _table(
                [
                    "Rank",
                    "Segment (Placement / Pod Slot · Device · Geo)",
                    "Leak Type",
                    "Measured (USD)",
                    "Estimated (USD)",
                    "Recommended Action",
                    "Difficulty",
                ],
                rows,
                numeric=[True, False, False, True, True, False, False],
                badges=6,
            )
        )
    else:
        blocks.append(_p("No yield opportunities met the reporting thresholds."))
    return Section(
        "opportunities",
        "Section 8. Ranked Yield Opportunities",
        "All identified leaks consolidated into a single prioritized action table, ranked by "
        "net dollar impact. Items that cannot be valued from logs alone are listed after the "
        "quantified ones.",
        blocks,
    )


def _quality(r: AuditReport) -> Section:
    q = r.data_quality
    gaps = ", ".join(d.isoformat() for d in q.gap_dates) or "None"
    gross = q.gross_to_net_note
    if q.ssps_with_default_fee:
        gross += " A default rev share was used for: " + ", ".join(q.ssps_with_default_fee) + "."
    b = q.nonprice_breakdown
    changes = "None"
    if q.floor_change_count:
        shown = "; ".join(
            f"{c.change_date.isoformat()} {c.segment} ({c.previous_rule or 'no rule'} to "
            f"{c.new_rule or 'no rule'}, {fmt_cpm(c.previous_floor_cpm)} to "
            f"{fmt_cpm(c.new_floor_cpm)})"
            for c in q.floor_changes[:5]
        )
        more = q.floor_change_count - min(5, len(q.floor_changes))
        changes = f"{fmt_int(q.floor_change_count)} detected: {shown}"
        if more > 0:
            changes += f"; and {more:,} more"
    items: list[tuple[str | None, str]] = [
        ("Days Covered", f"{q.days_covered} of {q.days_expected}; gaps: {gaps}"),
        ("Revenue Reconciliation", q.reconciliation_note),
        ("Gross-to-Net Normalization", gross),
        (
            "Non-Price Rejections Excluded",
            f"{fmt_int(q.nonprice_rejections)} bids ({fmt_pct(q.nonprice_rejection_pct)} of total "
            f"rejections) excluded due to pod duration overflow "
            f"({fmt_int(b.get('REJECTED_POD_DURATION', 0))}), competitive separation/deduplication "
            f"({fmt_int(b.get('REJECTED_DEDUP', 0))}), or unapproved creative "
            f"({fmt_int(b.get('REJECTED_CREATIVE', 0))})",
        ),
        (
            "Bids Without Floor Value",
            f"{fmt_pct(q.bids_without_floor_pct)} of bids ({fmt_int(q.auctions_without_floor)} "
            f"auctions, {fmt_pct(q.auctions_without_floor_pct)}); excluded from floor-leakage "
            "calculations",
        ),
        (
            "Excluded Inventory & Deal Collisions",
            f"{fmt_int(q.direct_auctions)} direct-sold and {fmt_int(q.pg_auctions)} PG auctions "
            f"excluded from open leakage totals; {fmt_int(q.pmp_floor_collisions)} of "
            f"{fmt_int(q.pmp_auctions)} PMP auctions had the open-auction floor block every deal "
            "bid (flagged separately)",
        ),
        ("Mid-Period Floor Changes", changes),
        ("Other Technical Anomalies", "; ".join(q.other_anomalies) or "None detected"),
    ]
    return Section(
        "quality",
        "Section 9. Data Quality & Reconciliation Audit",
        "Validation checks covering log completeness, currency and rev-share alignment, and "
        "clean separation of non-price auction rules.",
        [_bullets(items)],
    )


def _methodology(r: AuditReport) -> Section:
    m = r.methodology
    return Section(
        "methodology",
        "Section 10. Methodology, Assumptions, and Limitations",
        None,
        [
            Heading("Formulas"),
            _bullets([(f.name, f.definition) for f in m.formulas]),
            Heading("Analytical Assumptions"),
            _bullets([(None, a) for a in m.assumptions]),
            Heading("Limitations of This Audit"),
            _bullets([(None, x) for x in m.limitations]),
        ],
    )


def _pilot(r: AuditReport) -> Section | None:
    p = r.pilot
    if p is None:
        return None
    return Section(
        "pilot",
        "Section 11. Next Step: Proposed 30-Day A/B Pilot",
        None,
        [
            _bullets(
                [
                    ("Scope", p.scope),
                    ("Experimental Design", p.experimental_design),
                    ("Primary Success Metric", p.primary_success_metric),
                    ("Commercial Terms (First 30 Days)", p.commercial_terms_first_30_days),
                    ("Post-Pilot Pricing", p.post_pilot_pricing),
                    ("Proposed Start Date", p.proposed_start_date),
                ]
            )
        ],
    )


def build_document(report: AuditReport) -> Document:
    m = report.metadata
    sections = [
        _headline(report),
        _at_a_glance(report),
        _measured(report),
        _landscape(report),
        _shading(report),
        _health(report),
        _pods(report),
        _pacing(report),
        _opportunities(report),
        _quality(report),
        _methodology(report),
        _pilot(report),
    ]
    return Document(
        title="Free Yield Audit Report",
        subtitle=_t(
            f"{m.company_name} · Prepared by {m.prepared_by} · "
            f"{m.report_date.isoformat()} · Confidential"
        ),
        metadata=[(k, _t(v)) for k, v in _metadata(report)],
        sections=[s for s in sections if s is not None],
        footer=_t(
            f"Generated by kotan-audit {m.kotan_audit_version} from historical logs "
            f"(adapter: {m.adapter}; trace ID {m.trace_id}). Figures describe the log period "
            "only and are not a revenue forecast."
        ),
    )

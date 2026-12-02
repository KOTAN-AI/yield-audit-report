"""Metadata, Section 1 (headline), Section 8 (opportunities), Sections 10 and 11."""

from __future__ import annotations

import datetime as dt
from typing import Any

from kotan_audit.analytics._base import AnalysisContext, fmt_cpm, fmt_pct, fmt_usd, num, pct
from kotan_audit.analytics.models import (
    AuditMetadata,
    DataQualitySection,
    Formula,
    HeadlineSection,
    LeakType,
    MeasuredLeakageSection,
    MethodologySection,
    OpportunitiesSection,
    Opportunity,
    PacingSection,
    PilotSection,
    ShadingSection,
    SspHealthSection,
)
from kotan_audit.context import ExecutionContext

__all__ = ["executive_takeaway", "headline", "metadata", "methodology", "opportunities", "pilot"]


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------
def metadata(
    ctx: AnalysisContext,
    *,
    context: ExecutionContext,
    adapter: str,
    version: str,
    dq: DataQualitySection,
) -> AuditMetadata:
    m = ctx.one("""
        SELECT min(log_date) AS start, max(log_date) AS stop,
               count(*) AS auctions,
               count(DISTINCT pod_id) FILTER (WHERE is_ctv) AS pods,
               count(*) FILTER (WHERE is_ctv AND pod_id IS NOT NULL) AS slots,
               (SELECT count(*) FROM req) AS requests,
               (SELECT count(*) FROM b_n) AS bids,
               (SELECT sum(revenue_usd) FROM af WHERE is_programmatic) AS revenue,
               string_agg(DISTINCT property_id, '\n' ORDER BY property_id) AS props,
               string_agg(DISTINCT inventory_type, ',' ORDER BY inventory_type) AS types
        FROM a_n
    """)
    types = [t for t in str(m.get("types") or "").split(",") if t]
    scope_parts = []
    if "OPEN_WEB" in types:
        scope_parts.append("Open Web display and video")
    if "CTV_POD" in types or "HYBRID" in types:
        scope_parts.append("CTV/FAST ad pods")
    start, stop = m.get("start"), m.get("stop")
    days = (
        (stop - start).days + 1 if isinstance(start, dt.date) and isinstance(stop, dt.date) else 0
    )
    if dq.gross_bids:
        basis = (
            f"Mixed gross and net bid logs ({dq.gross_bid_pct:.1f}% of bids gross), converted to "
            "net publisher yield (SSP take-rate adjusted)"
        )
    else:
        basis = "Net bid logs (no take-rate adjustment required)"
    return AuditMetadata(
        company_name=ctx.config.company_name,
        report_date=ctx.config.report_date or dt.datetime.now(dt.timezone.utc).date(),
        log_period_start=start,
        log_period_end=stop,
        log_period_days=days,
        properties=[p for p in str(m.get("props") or "").split("\n") if p],
        inventory_types=types,
        inventory_scope=" and ".join(scope_parts) or "No inventory",
        auctions=int(m.get("auctions") or 0),
        ad_pods=int(m.get("pods") or 0),
        ad_slots=int(m.get("slots") or 0),
        bid_requests=int(m.get("requests") or 0),
        bid_requests_inferred=ctx.requests_inferred,
        bids=int(m.get("bids") or 0),
        programmatic_revenue_usd=num(m.get("revenue")),
        normalization_basis=basis,
        pricing_normalization=(
            "Variable-length video bids normalized to 30-second equivalent CPM (eCPM30)"
            if ctx.has_ctv
            else "Not applicable (no CTV or video pod inventory)"
        ),
        adapter=adapter,
        tenant_id=context.tenant_id,
        trace_id=context.trace_id,
        kotan_audit_version=version,
    )


# ---------------------------------------------------------------------------
# Section 8
# ---------------------------------------------------------------------------
def opportunities(
    ctx: AnalysisContext,
    *,
    shading: ShadingSection,
    health: SspHealthSection,
    pacing: PacingSection,
) -> OpportunitiesSection:
    c = ctx.config
    quantified: list[dict[str, Any]] = []
    unquantified: list[tuple[float, dict[str, Any]]] = []

    def add(
        segment: str,
        leak: LeakType,
        action: str,
        difficulty: str,
        *,
        measured: float = 0.0,
        low: float | None = None,
        high: float | None = None,
    ) -> None:
        quantified.append(
            {
                "segment": segment,
                "leak_type": leak,
                "measured_usd": num(measured),
                "estimated_low_usd": None if low is None else num(low),
                "estimated_high_usd": None if high is None else num(high),
                "recommended_action": action,
                "difficulty": difficulty,
            }
        )

    # Floor too high (open auction) and PMP floor collisions, from measured leakage.
    for r in ctx.rows("""
        SELECT segment, deal_type, bool_or(is_ctv) AS is_ctv,
               sum(leak_usd) AS leak,
               median(rej_eval) AS median_rej, arg_max(floor_usd, timestamp_utc) AS floor,
               count(*) FILTER (WHERE NOT is_rendered) AS unfilled,
               string_agg(DISTINCT deal_id, ', ' ORDER BY deal_id) AS deals
        FROM af WHERE leakage_eligible AND rej_net IS NOT NULL
        GROUP BY segment, deal_type
        HAVING sum(leak_usd) > 0
    """):
        basis = "eCPM30 " if r["is_ctv"] else ""
        if r["deal_type"] == "PMP":
            add(
                r["segment"],
                "PMP floor collision",
                f"Exempt PMP deal(s) {r['deals'] or 'n/a'} from the open-auction floor rule, or "
                "set deal-specific floors at the negotiated deal price.",
                "Low",
                measured=float(r["leak"]),
            )
        else:
            add(
                r["segment"],
                "Floor too high",
                f"Test lowering the {basis}floor from {fmt_cpm(r['floor'])} toward "
                f"{fmt_cpm(r['median_rej'])} (the median highest price-rejected bid), starting "
                f"with off-peak hours; {int(r['unfilled']):,} affected impressions went unfilled.",
                "Low",
                measured=float(r["leak"]),
            )

    for s in shading.rows:
        if s.likely_usd <= 0:
            continue
        add(
            s.segment,
            "Bid shading",
            f"Raise the {s.floor_basis} floor in small steps (about +{s.spread_p25_pct or 0:.0f}% "
            f"to +{s.spread_p50_pct or 0:.0f}%) where {s.shaded_win_pct:.0f}% of wins clear "
            f"within {c.shading_band_pct:g}% of the floor, and move toward dynamic, "
            "buyer-aware floors.",
            "Medium",
            low=s.conservative_usd,
            high=s.likely_usd,
        )

    for h in health.rows:
        if h.timeout_rate_pct < c.timeout_rate_alert_pct or not h.timeouts:
            continue
        valid = ctx.value(f"""
            SELECT count(*) FROM b_n WHERE is_valid AND ssp_name = '{h.ssp.replace("'", "''")}'
        """)
        win_rate = (h.wins / valid) if valid else 0.0
        share = (
            min(1.0, h.incremental_revenue_usd / h.net_revenue_usd) if h.net_revenue_usd else 0.0
        )
        lost = h.timeouts * win_rate * (h.net_win_cpm or 0.0) / 1000.0 * max(share, 0.0)
        latency = f"{h.avg_latency_ms:.0f} ms" if h.avg_latency_ms is not None else "n/a"
        action = (
            f"Reduce {h.ssp} timeouts ({h.timeout_rate_pct:.1f}% of requests, average response "
            f"{latency}): review its timeout budget, move it server-side, or trim its ad-unit "
            "configuration."
        )
        if lost > 0:
            add(
                f"All inventory · {h.ssp}", "SSP timeouts", action, "Low", low=lost * 0.5, high=lost
            )
        else:
            unquantified.append(
                (
                    h.timeout_rate_pct,
                    {
                        "segment": f"All inventory · {h.ssp}",
                        "leak_type": "SSP timeouts",
                        "recommended_action": action,
                        "difficulty": "Low",
                    },
                )
            )

    for p in pacing.rows:
        if p.peak_under_floored_pct < c.under_floored_alert_pct:
            continue
        unquantified.append(
            (
                p.peak_under_floored_pct,
                {
                    "segment": p.segment,
                    "leak_type": "Floor too low",
                    "recommended_action": (
                        f"Add a peak-hour floor: {p.peak_under_floored_pct:.0f}% of peak requests "
                        "clear "
                        f"{c.under_floored_threshold_pct:g}% or more above the static "
                        f"{fmt_cpm(p.current_floor_cpm)} floor (peak clearing "
                        f"{fmt_cpm(p.peak_clearing_cpm)})."
                    ),
                    "difficulty": "Medium",
                },
            )
        )

    for r in ctx.rows(f"""
        SELECT segment, 100.0 * avg((n_valid = 1)::INTEGER) AS share, count(*) AS n
        FROM af WHERE deal_type IN ('OPEN', 'PMP') AND n_valid >= 1
        GROUP BY segment
        HAVING count(*) >= {int(c.min_segment_requests)}
           AND 100.0 * avg((n_valid = 1)::INTEGER) >= {c.single_bidder_alert_pct!r}
    """):
        unquantified.append(
            (
                float(r["share"]),
                {
                    "segment": r["segment"],
                    "leak_type": "Single-bidder auctions",
                    "recommended_action": (
                        "Add demand partners or enable more bidders: "
                        f"{float(r['share']):.0f}% of auctions "
                        "had a single valid bidder, so the floor alone set the price."
                    ),
                    "difficulty": "Medium",
                },
            )
        )

    quantified.sort(
        key=lambda o: (
            -(o["measured_usd"] + (o["estimated_high_usd"] or 0.0)),
            o["segment"],
            o["leak_type"],
        )
    )
    unquantified.sort(key=lambda t: (-t[0], t[1]["segment"], t[1]["leak_type"]))
    ordered = [q for q in quantified if q["measured_usd"] + (q["estimated_high_usd"] or 0) > 0]
    ordered += [
        {**u, "measured_usd": 0.0, "estimated_low_usd": None, "estimated_high_usd": None}
        for _, u in unquantified
    ]
    rows = [Opportunity(rank=i + 1, **o) for i, o in enumerate(ordered[: c.max_opportunities])]
    return OpportunitiesSection(
        rows=rows,
        total_measured_usd=num(sum(o.measured_usd for o in rows)),
        total_estimated_low_usd=num(sum(o.estimated_low_usd or 0 for o in rows)),
        total_estimated_high_usd=num(sum(o.estimated_high_usd or 0 for o in rows)),
    )


# ---------------------------------------------------------------------------
# Section 1
# ---------------------------------------------------------------------------
def headline(
    meta: AuditMetadata,
    measured: MeasuredLeakageSection,
    shading: ShadingSection,
    opps: OpportunitiesSection,
) -> HeadlineSection:
    revenue = meta.programmatic_revenue_usd
    m = measured.total_measured_leakage_usd
    lo = num(m + shading.total_conservative_usd)
    hi = num(m + shading.total_likely_usd)
    section = HeadlineSection(
        measured_usd=m,
        shading_conservative_usd=shading.total_conservative_usd,
        shading_likely_usd=shading.total_likely_usd,
        range_low_usd=lo,
        range_high_usd=hi,
        measured_share_pct=pct(m, revenue),
        shading_conservative_share_pct=pct(shading.total_conservative_usd, revenue),
        shading_likely_share_pct=pct(shading.total_likely_usd, revenue),
        range_low_share_pct=pct(lo, revenue),
        range_high_share_pct=pct(hi, revenue),
        period_revenue_usd=revenue,
        executive_takeaway="",
    )
    return section.model_copy(
        update={"executive_takeaway": executive_takeaway(meta, section, shading, opps)}
    )


def executive_takeaway(
    meta: AuditMetadata,
    h: HeadlineSection,
    shading: ShadingSection,
    opps: OpportunitiesSection,
) -> str:
    """Deterministic plain-English summary built only from computed figures."""
    period = (
        f"{meta.log_period_start.isoformat()} to {meta.log_period_end.isoformat()}"
        if meta.log_period_start and meta.log_period_end
        else "the log period"
    )
    parts = [
        f"Over {meta.log_period_days} day{'' if meta.log_period_days == 1 else 's'} "
        f"({period}), floors turned away bids worth "
        f"{fmt_usd(h.measured_usd)} more than the affected impressions actually earned "
        f"({fmt_pct(h.measured_share_pct)} of {fmt_usd(h.period_revenue_usd)} programmatic net "
        "revenue)."
    ]
    if shading.sufficient_coverage and h.shading_likely_usd > 0:
        parts.append(
            f"Buyers shading their bids down to just above the floor cost an estimated further "
            f"{fmt_usd(h.shading_conservative_usd)} to {fmt_usd(h.shading_likely_usd)}, for a "
            f"combined range of {fmt_usd(h.range_low_usd)} to {fmt_usd(h.range_high_usd)} "
            f"({fmt_pct(h.range_low_share_pct)} to {fmt_pct(h.range_high_share_pct)} of period "
            "revenue)."
        )
    else:
        parts.append(
            "Bid-shading leakage could not be estimated from these logs, so the headline "
            "reflects measured leakage only."
        )
    quantified = [o for o in opps.rows if o.impact_usd > 0]
    if quantified:
        top = quantified[0]
        sentence = (
            f"The largest single opportunity is {top.leak_type.lower()} on {top.segment} "
            f"(about {fmt_usd(top.impact_usd)})"
        )
        if len(quantified) > 1:
            nxt = quantified[1]
            sentence += (
                f", followed by {nxt.leak_type.lower()} on {nxt.segment} "
                f"(about {fmt_usd(nxt.impact_usd)})"
            )
        parts.append(sentence + ".")
        low = sum(1 for o in opps.rows if o.difficulty == "Low")
        if low:
            parts.append(
                f"{low} of the {len(opps.rows)} ranked actions in Section 8 are low difficulty "
                "and can start immediately."
            )
    parts.append(
        "These figures describe the log period only; a controlled A/B test is needed to "
        "confirm the revenue lift."
    )
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Sections 10 and 11
# ---------------------------------------------------------------------------
def methodology(ctx: AnalysisContext) -> MethodologySection:
    c = ctx.config
    formulas = [
        Formula(
            name="Measured leakage",
            definition=(
                "For every impression or pod slot in an open or PMP auction with a floor where "
                "at least one bid was rejected strictly for price, leakage = max(0, highest "
                "price-rejected net bid CPM - net clearing CPM earned) / 1000. The clearing CPM "
                "is zero when the impression went unfilled or showed slate. For CTV slots the "
                "comparison uses eCPM30 over the rejected spot's length: max(0, rejected eCPM30 "
                "- slot clearing eCPM30) x spot seconds / 30 / 1000. Each impression is counted "
                "once, under the SSP of the highest rejected bid."
            ),
        ),
        Formula(
            name="Estimated bid-shading leakage",
            definition=(
                f"Winning bids clearing within 0% to +{c.shading_band_pct:g}% of the applied "
                "floor are matched to the same DSP seat on the same placement, device, country, "
                "and daypart under strictly higher floors. Fill-rate-adjusted spread = "
                "(higher-floor fill rate x higher-floor clearing CPM) / (current fill rate x "
                "current clearing CPM) - 1. Conservative = 25th percentile spread, likely = "
                "median spread, each floored at zero and applied to spend on shaded wins."
            ),
        ),
        Formula(
            name="CTV/FAST normalization (eCPM30)",
            definition=(
                "eCPM30 = net bid CPM / creative duration in seconds x 30, so 15, 30, and 60 "
                "second spots compare fairly against per-second floors."
            ),
        ),
        Formula(
            name="Gross-to-net",
            definition=(
                "net bid CPM = raw bid CPM x (1 - SSP rev share) for bids logged gross; bids "
                "logged net are used as recorded."
            ),
        ),
        Formula(
            name="Bidder health",
            definition=(
                "Bid rate = bid responses / bid requests; timeout rate = timeouts / bid requests; "
                "win rate = winning bids / valid bid responses; post-auction loss = auction wins "
                "that did not render (lost to the ad server, or SSAI stitch failure); "
                "incremental revenue = winning net bid - max(second valid net bid, applied floor)."
            ),
        ),
        Formula(
            name="Pod efficiency",
            definition=(
                "Available seconds per slot = pod seconds / slots in the pod; fill rate = filled "
                "seconds / available seconds; slate rate = slots without a rendered ad / slots."
            ),
        ),
    ]
    limitations = [
        "This is a historical log analysis, not a revenue forecast. Past bidder behaviour may "
        "change when floors change.",
        "Measured leakage assumes a price-rejected bidder would have paid its bid had the floor "
        "allowed it. Actual outcomes can differ (for example, if the bidder would then have "
        "shaded its bid).",
        "Bid-shading leakage is a counterfactual estimate from observational data. It is not "
        "proof of lost revenue; a live randomized A/B pilot is required to validate it.",
        "The open-source edition runs on a single machine with DuckDB. Very large logs may be "
        "slow or need more memory or disk spill space than is available.",
        "Results depend on the completeness and accuracy of the supplied logs and reference "
        "files. Gaps and inconsistencies are listed in Section 9.",
    ]
    return MethodologySection(
        formulas=formulas, assumptions=list(ctx.notes.assumptions), limitations=limitations
    )


def pilot(
    ctx: AnalysisContext, opps: OpportunitiesSection, meta: AuditMetadata
) -> PilotSection | None:
    c = ctx.config
    if not c.include_pilot_proposal:
        return None
    segments: list[str] = []
    for o in opps.rows:
        if o.segment not in segments and not o.segment.startswith("All inventory"):
            segments.append(o.segment)
        if len(segments) == 3:
            break
    props = ", ".join(meta.properties[:5]) + (" and others" if len(meta.properties) > 5 else "")
    scope = f"{meta.inventory_scope} on {props or 'the audited properties'}"
    if segments:
        scope += "; prioritized segments: " + "; ".join(segments)
    metric = "Net revenue per thousand ad requests (rCPM)"
    if ctx.has_ctv:
        metric += " and net revenue per pod hour (CTV)"
    post = (
        f"{c.pilot_post_rev_share_pct:g}% of verified net revenue uplift over the holdout "
        "control group"
        if c.pilot_post_rev_share_pct is not None
        else "To be agreed: a share of verified net revenue uplift over the holdout control group"
    )
    return PilotSection(
        scope=scope,
        prioritized_segments=segments,
        experimental_design=(
            "Dynamic floors on randomized treatment traffic versus a randomized holdout control "
            "group that keeps the existing static floors."
        ),
        primary_success_metric=metric + ", treatment versus control.",
        commercial_terms_first_30_days=(
            "0% revenue share on all pilot traffic during the 30-day validation window."
        ),
        post_pilot_pricing=post,
        proposed_start_date=c.pilot_start_date.isoformat()
        if c.pilot_start_date
        else "To be agreed",
    )

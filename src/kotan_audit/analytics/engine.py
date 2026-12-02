"""Audit orchestration: ``analyze`` (canonical tables to report) and ``run_audit`` (end to end)."""

from __future__ import annotations

from collections.abc import Iterable

from kotan_audit._version import __version__
from kotan_audit.analytics._base import AnalysisContext
from kotan_audit.analytics.config import AnalysisConfig
from kotan_audit.analytics.health import bidder_health
from kotan_audit.analytics.leakage import bid_landscape, bid_shading, measured_leakage
from kotan_audit.analytics.models import AuditReport
from kotan_audit.analytics.pacing import floor_pacing
from kotan_audit.analytics.pods import pod_efficiency
from kotan_audit.analytics.prepare import prepare
from kotan_audit.analytics.quality import data_quality
from kotan_audit.analytics.summary import headline, metadata, methodology, opportunities, pilot
from kotan_audit.context import ExecutionContext, resolve_context
from kotan_audit.errors import IngestionError
from kotan_audit.ingestion import ingest, load_reference_data
from kotan_audit.inputs import AuditInputs
from kotan_audit.ports import ExecutionBackend
from kotan_audit.services import AuditServices
from kotan_audit.validation import Severity, validate_canonical

__all__ = ["analyze", "run_audit"]

_FATAL_CODES = frozenset({"missing_table", "empty_table"})


def analyze(
    backend: ExecutionBackend,
    *,
    config: AnalysisConfig | None = None,
    context: ExecutionContext | None = None,
    adapter: str = "canonical",
    warnings: Iterable[str] = (),
) -> AuditReport:
    """Compute the full report from canonical tables already loaded in ``backend``.

    Reference tables (``ssp_fees``, ``reported_revenue``, ``fx_rates``) are created
    empty if absent. Deterministic: the same tables and config give the same report
    (apart from ``metadata.trace_id`` and the default ``report_date``).
    """
    ctx_exec = resolve_context(context)
    cfg = config or AnalysisConfig()
    if not all(backend.table_exists(t) for t in ("ssp_fees", "reported_revenue", "fx_rates")):
        load_reference_data(backend)
    ctx = AnalysisContext(backend=backend, config=cfg)
    for w in warnings:
        ctx.notes.warn(w)

    prepare(ctx)
    measured = measured_leakage(ctx)
    landscape = bid_landscape(ctx)
    shading = bid_shading(ctx)
    health = bidder_health(ctx)
    pods = pod_efficiency(ctx)
    pacing = floor_pacing(ctx)
    dq = data_quality(ctx)
    opps = opportunities(ctx, shading=shading, health=health, pacing=pacing)
    meta = metadata(ctx, context=ctx_exec, adapter=adapter, version=__version__, dq=dq)
    head = headline(meta, measured, shading, opps)
    method = methodology(ctx)
    return AuditReport(
        metadata=meta,
        headline=head,
        measured_leakage=measured,
        bid_landscape=landscape,
        bid_shading=shading,
        bidder_health=health,
        pod_efficiency=pods,
        floor_pacing=pacing,
        opportunities=opps,
        data_quality=dq,
        methodology=method,
        pilot=pilot(ctx, opps, meta),
        warnings=list(ctx.notes.warnings),
    )


def run_audit(
    inputs: AuditInputs,
    *,
    config: AnalysisConfig | None = None,
    context: ExecutionContext | None = None,
    services: AuditServices | None = None,
) -> AuditReport:
    """Ingest ``inputs``, validate them, and compute the full leakage report.

    Raises:
        IngestionError: when inputs cannot be read or required tables are missing or empty.
        AuthorizationError: when the configured auth provider denies ``audit.run``.
    """
    ctx = resolve_context(context)
    svc = services if services is not None else AuditServices.create()
    svc.auth.authorize(ctx, "audit.run", inputs.adapter)
    backend = svc.new_execution_backend()
    try:
        with svc.span(ctx, "audit.run", adapter=inputs.adapter) as attrs:
            summary = ingest(inputs, backend, context=ctx, services=svc)
            validation = validate_canonical(backend, adapter=inputs.adapter)
            fatal = [i for i in validation.errors if i.code in _FATAL_CODES]
            if fatal:
                raise IngestionError("; ".join(i.message for i in fatal))
            notes = list(summary.warnings)
            notes += [
                f"Data validation: {i.message}"
                for i in validation.issues
                if i.severity in (Severity.ERROR, Severity.WARNING)
            ]
            with svc.span(ctx, "audit.analyze"):
                report = analyze(
                    backend, config=config, context=ctx, adapter=inputs.adapter, warnings=notes
                )
            attrs["auctions"] = report.metadata.auctions
            attrs["bids"] = report.metadata.bids
    finally:
        backend.close()
    return report

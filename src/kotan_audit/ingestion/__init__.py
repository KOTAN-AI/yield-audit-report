"""Ingestion: normalize publisher logs into the canonical tables.

``ingest`` is the SDK entry point; adapters are resolved from the plugin
registry so third-party log formats plug in without core changes.
"""

from __future__ import annotations

from dataclasses import dataclass

from kotan_audit.context import ExecutionContext, resolve_context
from kotan_audit.ingestion.canonical import CanonicalAdapter
from kotan_audit.ingestion.ctv import CTVLogAdapter
from kotan_audit.ingestion.prebid_gam import PrebidGAMAdapter
from kotan_audit.ingestion.reference import ReferenceLoadResult, load_reference_data
from kotan_audit.inputs import AuditInputs
from kotan_audit.ports import ExecutionBackend, IngestionResult
from kotan_audit.services import AuditServices

__all__ = [
    "CTVLogAdapter",
    "CanonicalAdapter",
    "IngestionSummary",
    "PrebidGAMAdapter",
    "ReferenceLoadResult",
    "ingest",
    "load_reference_data",
]


@dataclass(frozen=True, slots=True)
class IngestionSummary:
    """Outcome of :func:`ingest`: canonical tables plus reference data."""

    result: IngestionResult
    reference: ReferenceLoadResult

    @property
    def warnings(self) -> tuple[str, ...]:
        return self.result.warnings + tuple(self.reference.warnings)


def ingest(
    inputs: AuditInputs,
    backend: ExecutionBackend,
    *,
    context: ExecutionContext | None = None,
    services: AuditServices | None = None,
) -> IngestionSummary:
    """Normalize ``inputs`` into canonical tables inside ``backend``.

    Resolves each path through the configured storage backend, runs the
    selected adapter, and loads the reference tables (``ssp_fees``,
    ``reported_revenue``, ``fx_rates``).
    """
    ctx = resolve_context(context)
    svc = services if services is not None else AuditServices.create()
    svc.auth.authorize(ctx, "audit.ingest", inputs.adapter)
    adapter = svc.registry.ingestion_adapters.create(inputs.adapter, svc.settings)

    def local(uri: str | None) -> str | None:
        return None if uri is None else svc.storage.local_path(ctx, uri)

    sources = {role: svc.storage.local_path(ctx, uri) for role, uri in inputs.sources().items()}
    with svc.span(ctx, "audit.ingest", adapter=adapter.name) as attrs:
        result = adapter.ingest(sources, backend, ctx)
        reference = load_reference_data(
            backend,
            ssp_fees=local(inputs.ssp_fees),
            reported_revenue=local(inputs.reported_revenue),
            fx_rates=inputs.fx_rates,
        )
        attrs.update({f"rows.{k}": v for k, v in result.row_counts.items()})
        attrs["warnings"] = len(result.warnings) + len(reference.warnings)
    return IngestionSummary(result=result, reference=reference)

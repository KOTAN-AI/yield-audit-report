"""``CanonicalAdapter``: ingest files that already follow the canonical schema."""

from __future__ import annotations

from collections.abc import Mapping

from kotan_audit.context import ExecutionContext
from kotan_audit.ingestion._sql import materialize, register_source
from kotan_audit.ingestion.base import check_roles
from kotan_audit.ports import ExecutionBackend, IngestionResult
from kotan_audit.schema import BID_REQUESTS, REQUIRED_TABLES

__all__ = ["CanonicalAdapter"]


class CanonicalAdapter:
    """Reads ``auctions``, ``bids``, ``impressions`` (and optional ``bid_requests``).

    Each source may be Parquet, CSV, or JSONL, given as a file, glob, or
    directory. Column names are matched case-insensitively and common aliases
    are accepted (for example ``app_bundle`` for ``property_id`` or
    ``is_stitched`` for ``is_rendered``).
    """

    name = "canonical"
    description = "Canonical auctions / bids / impressions tables (Parquet, CSV, or JSONL)."
    source_roles = ("auctions", "bids", "impressions", "bid_requests")
    required_roles = ("auctions", "bids", "impressions")

    def ingest(
        self,
        sources: Mapping[str, str],
        backend: ExecutionBackend,
        context: ExecutionContext,
    ) -> IngestionResult:
        check_roles(self.name, sources, self.required_roles, self.source_roles)
        warnings: list[str] = []
        counts: dict[str, int] = {}
        specs = list(REQUIRED_TABLES)
        if "bid_requests" in sources:
            specs.append(BID_REQUESTS)
        for spec in specs:
            raw = f"raw_{spec.name}"
            register_source(backend, raw, sources[spec.name], role=spec.name)
            result = materialize(backend, spec, raw, source_label=f"{spec.name} input")
            counts[spec.name] = result.row_count
            warnings.extend(result.warnings)
        return IngestionResult(
            adapter=self.name,
            tables=tuple(counts),
            row_counts=counts,
            warnings=tuple(warnings),
        )

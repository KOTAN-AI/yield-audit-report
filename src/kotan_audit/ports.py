"""Ports: the stable ``Protocol`` interfaces that define kotan-audit's plugin seams.

Core analytics depend only on these interfaces. The open-source edition ships
local defaults (DuckDB, local filesystem, no-op auth, no-op telemetry). Private
or enterprise packages can provide alternative implementations (Spark,
ClickHouse, S3, SSO/RBAC, OpenTelemetry, billing meters) and register them via
the ``kotan_audit.plugins`` entry-point group without modifying this package.

All protocols are ``runtime_checkable`` so the plugin registry can validate
third-party objects at load time. Note that runtime checks only verify that
members exist, not their signatures; static type checking covers the rest.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Protocol, runtime_checkable

from kotan_audit.context import ExecutionContext

__all__ = [
    "AuthProvider",
    "ExecutionBackend",
    "FileFormat",
    "IngestionAdapter",
    "IngestionResult",
    "StorageBackend",
    "TelemetryEvent",
    "TelemetryHook",
]

FileFormat = Literal["parquet", "csv", "jsonl", "json"]
"""Tabular file formats every execution backend must be able to load."""


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------
@runtime_checkable
class ExecutionBackend(Protocol):
    """A SQL engine that holds the canonical tables and runs the analytics.

    The default is an in-process DuckDB connection (out-of-core, single node).
    Analytical modules emit DuckDB-dialect SQL; alternative backends are
    responsible for executing (or transpiling) that dialect.

    One backend instance is created per audit run and closed when it ends.
    """

    @property
    def name(self) -> str:
        """Short, stable identifier, e.g. ``"duckdb"``."""
        ...

    def register_file(
        self,
        table: str,
        path: str,
        *,
        file_format: FileFormat | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> None:
        """Expose a file (or glob) as a queryable relation named ``table``.

        ``file_format`` is inferred from the extension when omitted. ``options``
        are passed through to the reader (e.g. CSV delimiter).
        """
        ...

    def execute(self, sql: str, parameters: Sequence[Any] | None = None) -> None:
        """Run a statement that returns no rows (DDL, CREATE TABLE AS, etc.)."""
        ...

    def fetch_all(self, sql: str, parameters: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        """Run a query and return every row as a column-name to value mapping."""
        ...

    def table_exists(self, table: str) -> bool:
        """Return True if a table or view named ``table`` exists."""
        ...

    def columns(self, table: str) -> list[str]:
        """Return the column names of ``table`` in declaration order."""
        ...

    def close(self) -> None:
        """Release all resources held by the backend."""
        ...


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
@runtime_checkable
class StorageBackend(Protocol):
    """Reads inputs and persists report artifacts.

    Every call receives the ``ExecutionContext`` so multi-tenant backends can
    enforce tenant-scoped prefixes, buckets, or encryption keys.
    """

    @property
    def name(self) -> str: ...

    def exists(self, context: ExecutionContext, uri: str) -> bool:
        """Return True if ``uri`` exists."""
        ...

    def read_bytes(self, context: ExecutionContext, uri: str) -> bytes:
        """Return the full contents of ``uri``."""
        ...

    def write_bytes(self, context: ExecutionContext, uri: str, data: bytes) -> str:
        """Write ``data`` to ``uri`` (creating parents) and return the final location."""
        ...

    def local_path(self, context: ExecutionContext, uri: str) -> str:
        """Return a local filesystem path for ``uri`` readable by the execution backend.

        Remote backends may download to a tenant-scoped temporary location.
        """
        ...


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------
@runtime_checkable
class AuthProvider(Protocol):
    """Authorizes SDK actions for an ``ExecutionContext``.

    Implementations raise ``kotan_audit.errors.AuthorizationError`` to deny.
    """

    @property
    def name(self) -> str: ...

    def authorize(
        self, context: ExecutionContext, action: str, resource: str | None = None
    ) -> None:
        """Allow ``action`` on ``resource`` or raise ``AuthorizationError``."""
        ...


# ---------------------------------------------------------------------------
# Telemetry
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TelemetryEvent:
    """A single structured telemetry record.

    Attributes:
        name: Dotted event name, e.g. ``"audit.run"`` or ``"ingest.canonical"``.
        context: The context the event was produced under.
        attributes: Low-cardinality, non-sensitive metadata (counts, durations,
            backend names). Never raw log rows or revenue line items.
        status: ``"ok"`` or ``"error"``.
        duration_ms: Elapsed wall-clock time for span-style events.
        timestamp: UTC time the event was emitted.
    """

    name: str
    context: ExecutionContext
    attributes: Mapping[str, Any] = field(default_factory=dict)
    status: Literal["ok", "error"] = "ok"
    duration_ms: float | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@runtime_checkable
class TelemetryHook(Protocol):
    """Receives telemetry events (audit logging, OpenTelemetry, billing meters).

    Hooks must not raise; the core isolates hook failures so telemetry can never
    break an audit run.
    """

    @property
    def name(self) -> str: ...

    def emit(self, event: TelemetryEvent) -> None:
        """Record ``event``."""
        ...


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class IngestionResult:
    """Outcome of normalizing raw logs into the canonical tables.

    Attributes:
        adapter: Name of the adapter that produced the tables.
        tables: Canonical table names now present in the execution backend.
        row_counts: Row count per canonical table.
        warnings: Human-readable, non-fatal data issues found during ingestion.
    """

    adapter: str
    tables: tuple[str, ...]
    row_counts: Mapping[str, int] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


@runtime_checkable
class IngestionAdapter(Protocol):
    """Normalizes a vendor-specific log layout into the canonical tables.

    Adapters materialize ``auctions``, ``bids``, and ``impressions`` inside the
    supplied execution backend so large inputs never need to fit in Python memory.
    """

    @property
    def name(self) -> str:
        """Short identifier used on the CLI, e.g. ``"canonical"`` or ``"ctv"``."""
        ...

    @property
    def description(self) -> str:
        """One-line human description of the expected input layout."""
        ...

    @property
    def source_roles(self) -> tuple[str, ...]:
        """Input roles this adapter accepts, e.g. ``("auctions", "bids", "impressions")``."""
        ...

    def ingest(
        self,
        sources: Mapping[str, str],
        backend: ExecutionBackend,
        context: ExecutionContext,
    ) -> IngestionResult:
        """Load ``sources`` (role to local path) and create the canonical tables."""
        ...

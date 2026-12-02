"""Built-in, open-source default implementations of the ports."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kotan_audit.backends.auth import NoOpAuthProvider
from kotan_audit.backends.duckdb_backend import DuckDBExecutionBackend
from kotan_audit.backends.local_storage import LocalFileStorageBackend
from kotan_audit.backends.telemetry import (
    CompositeTelemetryHook,
    LoggingTelemetryHook,
    NoOpTelemetryHook,
)

if TYPE_CHECKING:
    from kotan_audit.plugins import PluginRegistry

__all__ = [
    "BUILTIN_SOURCE",
    "CompositeTelemetryHook",
    "DuckDBExecutionBackend",
    "LocalFileStorageBackend",
    "LoggingTelemetryHook",
    "NoOpAuthProvider",
    "NoOpTelemetryHook",
    "register_builtins",
]

BUILTIN_SOURCE = "kotan-audit (built-in)"


def register_builtins(registry: PluginRegistry) -> None:
    """Register the open-source default implementations on ``registry``."""
    registry.execution_backends.register(
        "duckdb", DuckDBExecutionBackend.from_settings, source=BUILTIN_SOURCE
    )
    registry.storage_backends.register(
        "local", lambda _settings: LocalFileStorageBackend(), source=BUILTIN_SOURCE
    )
    registry.auth_providers.register(
        "noop", lambda _settings: NoOpAuthProvider(), source=BUILTIN_SOURCE
    )
    registry.telemetry_hooks.register(
        "noop", lambda _settings: NoOpTelemetryHook(), source=BUILTIN_SOURCE
    )
    registry.telemetry_hooks.register(
        "logging", lambda _settings: LoggingTelemetryHook(), source=BUILTIN_SOURCE
    )

    # Imported lazily: the ingestion package depends on the plugin registry.
    from kotan_audit.ingestion import CanonicalAdapter, CTVLogAdapter, PrebidGAMAdapter

    registry.ingestion_adapters.register(
        "canonical", lambda _settings: CanonicalAdapter(), source=BUILTIN_SOURCE
    )
    registry.ingestion_adapters.register(
        "prebid-gam", lambda _settings: PrebidGAMAdapter(), source=BUILTIN_SOURCE
    )
    registry.ingestion_adapters.register(
        "ctv", lambda _settings: CTVLogAdapter(), source=BUILTIN_SOURCE
    )

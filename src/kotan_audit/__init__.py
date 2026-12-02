"""kotan-audit: programmatic ad-tech yield leakage auditing for Open Web and CTV/FAST.

The SDK is the product; the ``kotan-audit`` CLI is a thin wrapper around it.
"""

from __future__ import annotations

from kotan_audit._version import __version__
from kotan_audit.analytics import AnalysisConfig, AuditReport, analyze, run_audit
from kotan_audit.context import ExecutionContext, resolve_context
from kotan_audit.errors import (
    AuthorizationError,
    ConfigurationError,
    IngestionError,
    KotanAuditError,
    PluginError,
    StorageError,
)
from kotan_audit.ingestion import IngestionSummary, ingest
from kotan_audit.inputs import AuditInputs
from kotan_audit.plugins import PLUGIN_GROUP, PluginRegistry, get_registry
from kotan_audit.ports import (
    AuthProvider,
    ExecutionBackend,
    IngestionAdapter,
    IngestionResult,
    StorageBackend,
    TelemetryEvent,
    TelemetryHook,
)
from kotan_audit.schema import BidStatus, DealType, FxRates, InventoryType
from kotan_audit.services import AuditServices
from kotan_audit.settings import Settings
from kotan_audit.synthetic import SyntheticConfig, SyntheticDataset, generate_sample
from kotan_audit.validation import ValidationReport, validate_inputs

__all__ = [
    "PLUGIN_GROUP",
    "AnalysisConfig",
    "AuditInputs",
    "AuditReport",
    "AuditServices",
    "AuthProvider",
    "AuthorizationError",
    "BidStatus",
    "ConfigurationError",
    "DealType",
    "ExecutionBackend",
    "ExecutionContext",
    "FxRates",
    "IngestionAdapter",
    "IngestionError",
    "IngestionResult",
    "IngestionSummary",
    "InventoryType",
    "KotanAuditError",
    "PluginError",
    "PluginRegistry",
    "Settings",
    "StorageBackend",
    "StorageError",
    "SyntheticConfig",
    "SyntheticDataset",
    "TelemetryEvent",
    "TelemetryHook",
    "ValidationReport",
    "__version__",
    "analyze",
    "generate_sample",
    "get_registry",
    "ingest",
    "resolve_context",
    "run_audit",
    "validate_inputs",
]

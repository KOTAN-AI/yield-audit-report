"""Resolves configured port implementations into a ready-to-use service bundle.

SDK entry points obtain storage, auth, telemetry, and execution backends from
an ``AuditServices`` instance rather than constructing them directly. This is
the single place where plugin selection happens.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from kotan_audit.backends.telemetry import CompositeTelemetryHook
from kotan_audit.context import ExecutionContext
from kotan_audit.plugins import PluginRegistry, get_registry
from kotan_audit.ports import (
    AuthProvider,
    ExecutionBackend,
    StorageBackend,
    TelemetryEvent,
    TelemetryHook,
)
from kotan_audit.settings import Settings

__all__ = ["AuditServices"]


@dataclass(frozen=True, slots=True)
class AuditServices:
    """The resolved set of port implementations for an SDK call."""

    settings: Settings
    registry: PluginRegistry
    storage: StorageBackend
    auth: AuthProvider
    telemetry: TelemetryHook

    @classmethod
    def create(
        cls,
        settings: Settings | None = None,
        *,
        registry: PluginRegistry | None = None,
    ) -> AuditServices:
        """Build services from ``settings`` (default: environment) and ``registry``."""
        active = settings if settings is not None else Settings.from_env()
        reg = registry if registry is not None else get_registry(active)
        hooks = [reg.telemetry_hooks.create(name, active) for name in active.telemetry_hooks]
        telemetry: TelemetryHook = hooks[0] if len(hooks) == 1 else CompositeTelemetryHook(hooks)
        return cls(
            settings=active,
            registry=reg,
            storage=reg.storage_backends.create(active.storage_backend, active),
            auth=reg.auth_providers.create(active.auth_provider, active),
            telemetry=telemetry,
        )

    def new_execution_backend(self) -> ExecutionBackend:
        """Create a fresh execution backend; the caller must ``close()`` it."""
        return self.registry.execution_backends.create(
            self.settings.execution_backend, self.settings
        )

    def emit(
        self, context: ExecutionContext, name: str, attributes: Mapping[str, Any] | None = None
    ) -> None:
        """Emit a point-in-time telemetry event (failures are isolated)."""
        self._safe_emit(TelemetryEvent(name=name, context=context, attributes=attributes or {}))

    @contextmanager
    def span(
        self, context: ExecutionContext, name: str, **attributes: Any
    ) -> Iterator[dict[str, Any]]:
        """Time a block and emit one event with its duration and outcome.

        Yields a mutable attribute dict so the block can attach result metadata
        (row counts, etc.) before the event is emitted.
        """
        attrs: dict[str, Any] = dict(attributes)
        start = time.perf_counter()
        status: str = "ok"
        try:
            yield attrs
        except BaseException as exc:
            status = "error"
            attrs.setdefault("error_type", type(exc).__name__)
            raise
        finally:
            self._safe_emit(
                TelemetryEvent(
                    name=name,
                    context=context,
                    attributes=attrs,
                    status="ok" if status == "ok" else "error",
                    duration_ms=(time.perf_counter() - start) * 1000.0,
                )
            )

    def _safe_emit(self, event: TelemetryEvent) -> None:
        # A single configured hook is not wrapped in CompositeTelemetryHook,
        # so isolate failures here as well.
        CompositeTelemetryHook([self.telemetry]).emit(event)

"""Default telemetry hooks and a fault-isolating fan-out hook."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from kotan_audit.ports import TelemetryEvent, TelemetryHook

__all__ = ["CompositeTelemetryHook", "LoggingTelemetryHook", "NoOpTelemetryHook"]

_log = logging.getLogger("kotan_audit.telemetry")


class NoOpTelemetryHook:
    """Discards every event. The open-source default: nothing leaves the machine."""

    @property
    def name(self) -> str:
        return "noop"

    def emit(self, event: TelemetryEvent) -> None:
        return None


class LoggingTelemetryHook:
    """Writes events to the ``kotan_audit.telemetry`` Python logger at DEBUG level."""

    @property
    def name(self) -> str:
        return "logging"

    def emit(self, event: TelemetryEvent) -> None:
        _log.debug(
            "event=%s status=%s tenant=%s trace=%s duration_ms=%s attributes=%s",
            event.name,
            event.status,
            event.context.tenant_id,
            event.context.trace_id,
            None if event.duration_ms is None else round(event.duration_ms, 3),
            dict(event.attributes),
        )


class CompositeTelemetryHook:
    """Forwards each event to several hooks, isolating failures.

    A misbehaving hook is logged and skipped; it can never abort an audit run.
    """

    def __init__(self, hooks: Sequence[TelemetryHook]) -> None:
        self._hooks = tuple(hooks)

    @property
    def name(self) -> str:
        return "composite(" + ",".join(h.name for h in self._hooks) + ")"

    @property
    def hooks(self) -> tuple[TelemetryHook, ...]:
        return self._hooks

    def emit(self, event: TelemetryEvent) -> None:
        for hook in self._hooks:
            try:
                hook.emit(event)
            except Exception:  # telemetry must never break the pipeline
                _log.warning(
                    "telemetry hook %r failed for event %s",
                    hook.name,
                    event.name,
                    exc_info=True,
                )

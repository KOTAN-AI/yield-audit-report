"""Plugin registry and ``entry_points`` discovery.

Third-party packages extend kotan-audit by declaring an entry point in the
``kotan_audit.plugins`` group that resolves to a ``register(registry)``
callable (or a module exposing one)::

    # pyproject.toml of a private package
    [project.entry-points."kotan_audit.plugins"]
    acme = "acme_kotan.plugin:register"

    # acme_kotan/plugin.py
    def register(registry: PluginRegistry) -> None:
        registry.execution_backends.register("clickhouse", ClickHouseBackend.from_settings)
        registry.auth_providers.register("okta", OktaAuthProvider.from_settings)

Plugins are loaded once per registry. A failing plugin is logged and skipped
(or raised when ``strict=True``) so a broken optional extension can never
prevent the open-source core from running.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from typing import Any, Generic, TypeVar

from kotan_audit.errors import ConfigurationError, PluginError
from kotan_audit.ports import (
    AuthProvider,
    ExecutionBackend,
    IngestionAdapter,
    StorageBackend,
    TelemetryHook,
)
from kotan_audit.settings import Settings

__all__ = [
    "PLUGIN_GROUP",
    "PluginLoadReport",
    "PluginRegistration",
    "PluginRegistry",
    "PluginSlot",
    "get_registry",
    "reset_registry",
]

PLUGIN_GROUP = "kotan_audit.plugins"

_log = logging.getLogger("kotan_audit.plugins")

T = TypeVar("T")
Factory = Callable[[Settings], T]


@dataclass(frozen=True, slots=True)
class PluginRegistration(Generic[T]):
    """A named factory registered in a slot."""

    name: str
    factory: Factory[T]
    source: str


class PluginSlot(Generic[T]):
    """A typed collection of named factories for one port.

    Factories take the active ``Settings`` and return an object satisfying the
    slot's protocol. Objects are validated against the protocol on creation.
    """

    def __init__(self, kind: str, protocol: type[Any]) -> None:
        self._kind = kind
        self._protocol = protocol
        self._entries: dict[str, PluginRegistration[T]] = {}
        self._lock = threading.Lock()

    @property
    def kind(self) -> str:
        return self._kind

    def register(
        self,
        name: str,
        factory: Factory[T],
        *,
        source: str = "runtime",
        replace: bool = False,
    ) -> None:
        """Register ``factory`` under ``name``.

        Raises:
            PluginError: if ``name`` is already registered and ``replace`` is False.
        """
        key = name.strip().lower()
        if not key:
            raise PluginError(f"{self._kind} name must be non-empty")
        if not callable(factory):
            raise PluginError(f"{self._kind} {key!r} factory is not callable")
        with self._lock:
            existing = self._entries.get(key)
            if existing is not None and not replace:
                raise PluginError(
                    f"{self._kind} {key!r} is already registered by {existing.source}; "
                    "pass replace=True to override it"
                )
            self._entries[key] = PluginRegistration(key, factory, source)

    def unregister(self, name: str) -> None:
        with self._lock:
            self._entries.pop(name.strip().lower(), None)

    def names(self) -> list[str]:
        return sorted(self._entries)

    def registrations(self) -> list[PluginRegistration[T]]:
        return [self._entries[n] for n in self.names()]

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name.strip().lower() in self._entries

    def create(self, name: str, settings: Settings) -> T:
        """Instantiate the implementation registered as ``name``.

        Raises:
            ConfigurationError: if ``name`` is not registered.
            PluginError: if the factory fails or returns an object that does
                not satisfy the slot's protocol.
        """
        key = name.strip().lower()
        entry = self._entries.get(key)
        if entry is None:
            available = ", ".join(self.names()) or "none"
            raise ConfigurationError(f"unknown {self._kind} {name!r}; available: {available}")
        try:
            obj = entry.factory(settings)
        except Exception as exc:
            raise PluginError(
                f"{self._kind} {key!r} (from {entry.source}) failed to initialize: {exc}"
            ) from exc
        if not isinstance(obj, self._protocol):
            raise PluginError(
                f"{self._kind} {key!r} (from {entry.source}) returned {type(obj).__name__}, "
                f"which does not implement {self._protocol.__name__}"
            )
        return obj


@dataclass(slots=True)
class PluginLoadReport:
    """Result of an entry-point discovery pass."""

    loaded: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


class PluginRegistry:
    """Holds one ``PluginSlot`` per port."""

    def __init__(self, *, include_builtins: bool = True) -> None:
        self.execution_backends: PluginSlot[ExecutionBackend] = PluginSlot(
            "execution_backend", ExecutionBackend
        )
        self.storage_backends: PluginSlot[StorageBackend] = PluginSlot(
            "storage_backend", StorageBackend
        )
        self.auth_providers: PluginSlot[AuthProvider] = PluginSlot("auth_provider", AuthProvider)
        self.telemetry_hooks: PluginSlot[TelemetryHook] = PluginSlot(
            "telemetry_hook", TelemetryHook
        )
        self.ingestion_adapters: PluginSlot[IngestionAdapter] = PluginSlot(
            "ingestion_adapter", IngestionAdapter
        )
        self._loaded_entry_points: set[str] = set()
        if include_builtins:
            from kotan_audit.backends import register_builtins

            register_builtins(self)

    def slots(self) -> dict[str, PluginSlot[Any]]:
        """Return every slot keyed by kind, for introspection and listing."""
        return {
            s.kind: s
            for s in (
                self.execution_backends,
                self.storage_backends,
                self.auth_providers,
                self.telemetry_hooks,
                self.ingestion_adapters,
            )
        }

    def load_entry_points(
        self,
        *,
        group: str = PLUGIN_GROUP,
        strict: bool = False,
        discovered: Iterable[EntryPoint] | None = None,
    ) -> PluginLoadReport:
        """Discover and run plugin ``register`` callables from installed packages.

        Args:
            group: Entry-point group to scan.
            strict: Raise ``PluginError`` on the first failure instead of logging it.
            discovered: Explicit entry points to load (primarily for testing);
                defaults to ``importlib.metadata.entry_points(group=group)``.
        """
        report = PluginLoadReport()
        eps = list(discovered) if discovered is not None else list(entry_points(group=group))
        for ep in sorted(eps, key=lambda e: e.name):
            ident = f"{ep.name} = {ep.value}"
            if ident in self._loaded_entry_points:
                report.skipped.append(ep.name)
                continue
            try:
                target = ep.load()
                register = getattr(target, "register", target)
                if not callable(register):
                    raise PluginError(
                        f"entry point {ep.name!r} must resolve to a callable "
                        "register(registry) or a module exposing one"
                    )
                register(self)
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                if strict:
                    raise PluginError(f"plugin {ep.name!r} failed to load: {message}") from exc
                _log.warning("skipping kotan-audit plugin %r: %s", ep.name, message)
                report.failed[ep.name] = message
                continue
            self._loaded_entry_points.add(ident)
            report.loaded.append(ep.name)
        return report


_default_registry: PluginRegistry | None = None
_default_lock = threading.Lock()


def get_registry(settings: Settings | None = None) -> PluginRegistry:
    """Return the process-wide registry, creating it on first use.

    The registry contains the built-in implementations plus, unless disabled
    via ``Settings.plugins_enabled`` / ``KOTAN_AUDIT_DISABLE_PLUGINS``, every
    plugin discovered through entry points.
    """
    global _default_registry
    with _default_lock:
        if _default_registry is None:
            registry = PluginRegistry()
            active = settings if settings is not None else Settings.from_env()
            if active.plugins_enabled:
                registry.load_entry_points()
            _default_registry = registry
        return _default_registry


def reset_registry() -> None:
    """Discard the process-wide registry (mainly for tests)."""
    global _default_registry
    with _default_lock:
        _default_registry = None

from __future__ import annotations

import logging
import sys
import types
from collections.abc import Iterator
from importlib.metadata import EntryPoint

import pytest

from kotan_audit.backends import NoOpTelemetryHook
from kotan_audit.context import ExecutionContext
from kotan_audit.errors import AuthorizationError, ConfigurationError, PluginError
from kotan_audit.plugins import PluginRegistry, get_registry
from kotan_audit.settings import Settings

PLUGIN_MODULE = "kotan_audit_test_plugin"


class DenyAllAuth:
    @property
    def name(self) -> str:
        return "deny"

    def authorize(
        self, context: ExecutionContext, action: str, resource: str | None = None
    ) -> None:
        raise AuthorizationError(f"{context.actor_id} may not {action}")


def _register(registry: PluginRegistry) -> None:
    registry.auth_providers.register("deny", lambda _s: DenyAllAuth(), source="test-plugin")


def _broken_register(registry: PluginRegistry) -> None:
    raise RuntimeError("boom")


@pytest.fixture
def plugin_module() -> Iterator[str]:
    module = types.ModuleType(PLUGIN_MODULE)
    module.register = _register  # type: ignore[attr-defined]
    module.broken = _broken_register  # type: ignore[attr-defined]
    module.not_callable = 42  # type: ignore[attr-defined]
    sys.modules[PLUGIN_MODULE] = module
    yield PLUGIN_MODULE
    del sys.modules[PLUGIN_MODULE]


def _ep(name: str, value: str) -> EntryPoint:
    return EntryPoint(name=name, value=value, group="kotan_audit.plugins")


def test_builtins_registered() -> None:
    reg = PluginRegistry()
    assert "duckdb" in reg.execution_backends
    assert reg.storage_backends.names() == ["local"]
    assert reg.auth_providers.names() == ["noop"]
    assert set(reg.telemetry_hooks.names()) == {"noop", "logging"}


def test_registry_without_builtins_is_empty() -> None:
    reg = PluginRegistry(include_builtins=False)
    assert all(not slot.names() for slot in reg.slots().values())


def test_duplicate_registration_requires_replace() -> None:
    reg = PluginRegistry()
    with pytest.raises(PluginError, match="already registered"):
        reg.telemetry_hooks.register("noop", lambda _s: NoOpTelemetryHook())
    reg.telemetry_hooks.register("noop", lambda _s: NoOpTelemetryHook(), replace=True)
    assert reg.telemetry_hooks.registrations()[1].source == "runtime"


def test_names_are_case_insensitive() -> None:
    reg = PluginRegistry()
    assert "DuckDB" in reg.execution_backends
    hook = reg.telemetry_hooks.create(" NOOP ", Settings())
    assert hook.name == "noop"


def test_unknown_name_lists_available() -> None:
    reg = PluginRegistry()
    with pytest.raises(ConfigurationError, match="available: noop"):
        reg.auth_providers.create("okta", Settings())


def test_factory_result_must_satisfy_protocol() -> None:
    reg = PluginRegistry()
    reg.auth_providers.register("bad", lambda _s: object())  # type: ignore[arg-type,return-value]
    with pytest.raises(PluginError, match="does not implement AuthProvider"):
        reg.auth_providers.create("bad", Settings())


def test_factory_exception_wrapped() -> None:
    reg = PluginRegistry()

    def explode(_s: Settings) -> DenyAllAuth:
        raise RuntimeError("no credentials")

    reg.auth_providers.register("explode", explode)
    with pytest.raises(PluginError, match="no credentials"):
        reg.auth_providers.create("explode", Settings())


def test_entry_point_discovery_registers_plugin(plugin_module: str) -> None:
    reg = PluginRegistry()
    report = reg.load_entry_points(discovered=[_ep("acme", f"{plugin_module}:register")])
    assert report.loaded == ["acme"]
    provider = reg.auth_providers.create("deny", Settings())
    with pytest.raises(AuthorizationError):
        provider.authorize(ExecutionContext(), "audit.run")


def test_entry_point_may_point_at_module(plugin_module: str) -> None:
    reg = PluginRegistry()
    report = reg.load_entry_points(discovered=[_ep("acme", plugin_module)])
    assert report.loaded == ["acme"]
    assert "deny" in reg.auth_providers


def test_entry_points_load_once(plugin_module: str) -> None:
    reg = PluginRegistry()
    ep = _ep("acme", f"{plugin_module}:register")
    reg.load_entry_points(discovered=[ep])
    report = reg.load_entry_points(discovered=[ep])
    assert report.skipped == ["acme"]


def test_broken_plugin_is_isolated(plugin_module: str, caplog: pytest.LogCaptureFixture) -> None:
    reg = PluginRegistry()
    with caplog.at_level(logging.WARNING, logger="kotan_audit.plugins"):
        report = reg.load_entry_points(
            discovered=[
                _ep("broken", f"{plugin_module}:broken"),
                _ep("missing", "no_such_module_xyz:register"),
                _ep("notcallable", f"{plugin_module}:not_callable"),
                _ep("ok", f"{plugin_module}:register"),
            ]
        )
    assert report.loaded == ["ok"]
    assert set(report.failed) == {"broken", "missing", "notcallable"}
    assert "boom" in report.failed["broken"]
    assert "skipping kotan-audit plugin" in caplog.text


def test_strict_mode_raises(plugin_module: str) -> None:
    reg = PluginRegistry()
    with pytest.raises(PluginError, match="broken"):
        reg.load_entry_points(discovered=[_ep("broken", f"{plugin_module}:broken")], strict=True)


def test_get_registry_is_cached_and_scans_real_entry_points() -> None:
    first = get_registry(Settings())
    assert get_registry() is first
    assert "duckdb" in first.execution_backends


def test_get_registry_respects_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def fake_load(self: PluginRegistry, **_: object) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(PluginRegistry, "load_entry_points", fake_load)
    get_registry(Settings(plugins_enabled=False))
    assert not called
